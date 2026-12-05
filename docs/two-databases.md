# Two databases: both or neither (P12b)

For an existing P12 database volume, apply the decisions-table migration once from
PowerShell before starting the app:

```powershell
docker compose exec -T db psql -U hotel -d hotel < db/migrations/002_p12b_decisions.sql
```

The new payments volume is initialized from `db/payments.sql` on its first start.

## One after the other — the failure

Open two terminals from the project folder.

Terminal 1 — hotel database:

```sql
BEGIN;
INSERT INTO reservations
(id, guest_name, guest_email, room, check_in, check_out, status)
VALUES ('R901', 'Omar', 'omar@example.com', 'R8', '2026-12-24', '2026-12-26', 'Confirmed');
COMMIT;
```

Terminal 2 — payments database:

```sql
BEGIN;
UPDATE accounts SET balance = balance - 240
WHERE guest_email = 'omar@example.com' AND balance >= 240;
INSERT INTO payments (reservation_id, guest_email, amount)
VALUES ('R901', 'omar@example.com', 240);
-- Simulate the application dying before COMMIT: close this psql session.
```

The hotel has a booking, but the payment transaction rolls back when its session closes. Omar still has 500 EUR. This is the half-finished state that sequential commits cannot prevent.

Clean up the demonstration booking:

```sql
DELETE FROM reservations WHERE id = 'R901';
```

## Promises first — both databases prepare

Terminal 1 — hotel database:

```sql
BEGIN;
INSERT INTO reservations
(id, guest_name, guest_email, room, check_in, check_out, status)
VALUES ('R902', 'Omar', 'omar@example.com', 'R8', '2026-12-24', '2026-12-26', 'Confirmed');
PREPARE TRANSACTION 'booking-R902';
```

Terminal 2 — payments database:

```sql
BEGIN;
UPDATE accounts SET balance = balance - 240
WHERE guest_email = 'omar@example.com' AND balance >= 240;
INSERT INTO payments (reservation_id, guest_email, amount)
VALUES ('R902', 'omar@example.com', 240);
PREPARE TRANSACTION 'payment-R902';
```

The prepared rows are not visible as committed data yet, but PostgreSQL is holding the work and its locks. The sessions that prepared them can close; the promises remain.

Write the decision in the hotel database, in its own transaction:

```sql
INSERT INTO decisions (reservation_id, decision) VALUES ('R902', 'commit');
```

Only after that decision is committed, finish both promises:

```sql
-- Run against hotel:
COMMIT PREPARED 'booking-R902';

-- Run against payments:
COMMIT PREPARED 'payment-R902';
```

Verify the result:

```sql
-- hotel:
SELECT id, status FROM reservations WHERE id = 'R902';
SELECT reservation_id, decision FROM decisions WHERE reservation_id = 'R902';

-- payments:
SELECT reservation_id, guest_email, amount FROM payments WHERE reservation_id = 'R902';
SELECT guest_email, balance FROM accounts WHERE guest_email = 'omar@example.com';
```

Expected: R902 is confirmed, the decision is `commit`, the payment is 240 EUR, and Omar's balance is 260 EUR.

## Recovery rule

Read the `decisions` row before resolving any prepared transaction. If it says `commit`, run `COMMIT PREPARED` for every remaining GID. If it says `abort`, run `ROLLBACK PREPARED`. If there is no decision row, the coordinator never recorded permission to commit: roll back every remaining promise. Never roll back after a durable `commit` decision.

Prepared transactions are database-wide resources. Check both servers:

```sql
SELECT gid, database, prepared FROM pg_prepared_xacts;
```

Do not leave prepared transactions behind: they retain locks and can block later bookings or payments.


## Start the four working terminals

From PowerShell in the project folder:

```powershell
docker compose exec db psql -U hotel -d hotel
docker compose exec payments psql -U hotel -d payments
```

Start the API in a third terminal:

```powershell
python main.py
```

Use a fourth terminal for the `curl.exe` requests and tests.

## Crash the coordinator between the phases (Step 5)

Stop the normal API first. In the API terminal, enable the crash switch and restart:

```powershell
$env:HOTEL_CRASH_BETWEEN_PHASES = "1"
python main.py
```

Send a valid booking request. The app should print that both GIDs are prepared and the decision is written, then exit before sending either `COMMIT PREPARED` command. For example:

```powershell
curl.exe -i -X POST http://localhost:5080/reservations `
  -H "Content-Type: application/json" `
  --data "@docs/requests/maya-r7.json"
```

Inspect both databases:

```sql
-- On hotel:
SELECT gid, database, prepared FROM pg_prepared_xacts;
SELECT reservation_id, decision FROM decisions ORDER BY decided_at;

-- On payments:
SELECT gid, database, prepared FROM pg_prepared_xacts;
```

Restart the API without the switch:

```powershell
Remove-Item Env:HOTEL_CRASH_BETWEEN_PHASES
python main.py
```

A conflicting booking may wait because the prepared transaction still holds its room lock. Resolve the original booking by reading its decision row. For a `commit` decision:

```sql
-- hotel:
COMMIT PREPARED 'booking-R<n>';

-- payments:
COMMIT PREPARED 'payment-R<n>';
```

For an `abort` decision, use `ROLLBACK PREPARED` for both GIDs. If no decision row exists, no commit decision was made: roll back every remaining prepared transaction. Replace `<n>` with the actual reservation number printed by the crash message. Verify that both `pg_prepared_xacts` queries return zero rows before continuing.
