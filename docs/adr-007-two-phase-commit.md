# ADR-007: a booking and its deposit commit together, with two-phase commit

## Status

Accepted — P12b.

## Context

A booking takes a deposit of 120 EUR per night from the guest's account. Guest accounts are held in a separate PostgreSQL database, while reservations are held in the hotel database. The databases commit independently. Committing one after the other creates a half-finished state: a crash after the hotel commit but before the payment commit leaves a booking without its payment. The manual R901 exercise in `docs/two-databases.md` demonstrates this failure.

## Decision

1. The app acts as coordinator. A deposit-taking booking opens a transaction in the hotel database and a transaction in payments.
2. The coordinator asks the hotel participant to run `PREPARE TRANSACTION 'booking-R<n>'`.
3. It asks payments to run `PREPARE TRANSACTION 'payment-R<n>'`.
4. If either participant cannot prepare, the coordinator records `abort` and rolls back every promise it asked for. The API returns `503 NotBooked`; an insufficient balance returns `402 DepositDeclined` before the reservation is saved.
5. When both have prepared, the coordinator writes `decision='commit'` to the hotel `decisions` table in its own committed transaction.
6. Only after that durable decision, it runs `COMMIT PREPARED` on both databases.
7. After the commit decision, the coordinator never changes its mind. A failed `COMMIT PREPARED` is completed later by an operator using the decision log and `pg_prepared_xacts`.
8. A cancellation or idempotency retry that takes no deposit uses only the hotel database.
9. The deposit is not refunded when a guest cancels.

`max_prepared_transactions` is set to 10 on the hotel primary, its replica and the payments database.

## Consequences

- A booking and its deposit are committed together, or neither is committed, including when the coordinator crashes between phases.
- Record the actual values from `docs/two-phase-cost.md` here after running `python tools/commit_cost.py`:
  - Sequential median: **[enter measured value] ms**
  - 2PC median: **[enter measured value] ms**
  - Additional median cost: **[enter measured value] ms**
- Every booking writes more durable state than the sequential approach. The coordinator holds locks while it waits for both participants.
- If the app dies after writing the decision but before sending commit messages, the prepared transactions remain and hold locks. There is no automatic recovery in this version: an operator checks the decision log and `pg_prepared_xacts`, then finishes every prepared transaction.
- Confirmation email is queued before the commit, so an aborted booking at its final step could still have sent an email. P12c's outbox addresses this.
- This works because both databases are under our control. An external card provider does not support PostgreSQL `PREPARE TRANSACTION`; an integration with that kind of provider needs a saga.

## Rejected

- **Sequential commits:** can leave the half-finished booking/payment demonstrated by R901.
- **One database for both:** simpler and cheaper if the hotel can keep the money in its own database, but this exercise models payments as a separate system.
- **Saga:** avoids holding database locks across systems, but intermediate states are visible and compensating actions can themselves fail.
