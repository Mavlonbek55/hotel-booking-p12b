# P08 · Hotel booking web app with PostgreSQL and Redis (Python)

This project extends the P06 modular monolith. It keeps the four modules (Rooms, Reservations,
Payments and Notifications), adds a FastAPI HTTP API, and stores rooms and reservations in
PostgreSQL. The API listens on `http://localhost:5080`.

## Requirements

- Python 3.12 or another supported Python 3 version.
- Docker Desktop running.
- Windows PowerShell, VS Code, and a terminal opened in this folder.

## Install once

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

If PowerShell blocks activation, use the interpreter directly instead:

```powershell
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

## Start PostgreSQL

```powershell
docker compose up -d
docker compose ps
docker compose exec db psql -U hotel -d hotel -c "SELECT * FROM rooms;"
```

The first command downloads the PostgreSQL image if it is not already on the computer. The
rooms query should show R7 (Standard) and R8 (Deluxe). Docker keeps database data in the
`hotel-data` volume. Do not use `docker compose down -v` unless you intentionally want to
delete that database volume.

## Run checks

```powershell
python -m unittest -v
lint-imports
```

Expected for the P12 package: 27 Python tests pass and Import Linter reports `Contracts: 3 kept, 0 broken.`

## Start the API

Start PostgreSQL first, then run:

```powershell
python main.py
```

Open `http://localhost:5080/openapi.yaml` to view the API contract. Use `Ctrl+C` in the
server terminal to stop the app.

## Check the API manually

The seven HTTP requests and the restart check are documented in `docs/api-check.md`. The JSON
request bodies are in `docs/requests/` and can be sent using Windows `curl.exe`.

## Keep the P06 demonstrations

```powershell
python main.py --demo
python main.py --race
```

These two modes still use in-memory stores. The normal `python main.py` command starts the
web API with PostgreSQL-backed stores.

## P08 measurement

With the API running, open a second terminal and run:

```powershell
python tools/measure.py
```

`GET /stats` reports the process counters. To run the uncached baseline, stop the API,
set `$env:HOTEL_CACHE_ENABLED = "0"` and restart it. For the cached run, stop it,
run `Remove-Item Env:HOTEL_CACHE_ENABLED -ErrorAction SilentlyContinue`, clear Redis
with `docker compose exec cache redis-cli FLUSHDB`, restart the API, and run the tool
again. Record your actual average and p95 in `docs/cache-experiment.md`.


## P09 — Prevent double booking

P09 adds a PostgreSQL exclusion constraint as the final protection against concurrent overlapping bookings. The constraint is created by `db/init.sql` only for a fresh database volume. For an existing P08 database, apply the migration in `docs/p09-migration.sql` after checking and resolving any overlapping confirmed reservations. Do not delete the Docker volume to force initialization: that destroys stored data.

Start one API instance with `python main.py` (port 5080). A second PowerShell terminal can start another instance with `$env:HOTEL_PORT = "5081"; python main.py`. Run the HTTP race test with `python tools/race_http.py`; to target both instances use `$env:HOTEL_PORTS = "5080,5081"` first. The expected database-enforced result is one 201 and one 409.

`python main.py --race` is the original in-memory race demonstration; it is not the final PostgreSQL protection. See `docs/interleaving.md` and `docs/adr-003-booking-concurrency.md`.


## P10 — Background notification queue

P10 keeps the P09 PostgreSQL overlap constraint and moves confirmation delivery
to a background worker. The in-process queue has a maximum of 10 waiting
messages. A full queue rejects the notification, not the already-saved booking;
the response reports `notificationFailed: true`.

Start the API with a one-second simulated email delay:

```powershell
$env:HOTEL_EMAIL_SECONDS = "1"
python main.py
```

In a second PowerShell terminal, run the 30-booking burst:

```powershell
python tools/burst.py
```

Check `http://localhost:5080/stats` for `notifications.accepted`,
`notifications.rejected`, `notifications.completed` and `notifications.queued`.
Stop the API with Ctrl+C; graceful shutdown drains accepted notifications.

P10 documents the experiment in `docs/queue-trace.md` and the decision in
`docs/adr-004-notification-concurrency.md`. The queue is process-local and
non-durable; see ADR-004 for the trade-offs.


## P11: safe booking retries

P11 adds optional `Idempotency-Key` support to `POST /reservations`, request-hash checking, a bounded retry helper, and ADR-005. The key and reservation are written in one PostgreSQL transaction. The P09 exclusion constraint remains in place.

### Existing P10 database

The Docker database volume is persistent. Do **not** run `docker compose down -v` just to apply P11. Start the services and apply the safe migration once:

```powershell
docker compose up -d
Get-Content -Raw .\db\migrations\001_idempotency_keys.sql | docker compose exec -T db psql -U hotel -d hotel
```

For a fresh database, `db/init.sql` already includes the table.

### Checks

```powershell
.\.venv\Scripts\python.exe -m unittest -v
.\.venv\Scripts\lint-imports.exe
```

The retry helper is in `hotel_booking/retry.py`. It uses a 100 ms initial ceiling, doubles to 3200 ms, selects a random wait from zero through the ceiling, counts attempt time against a monotonic deadline, and does not retry 4xx client errors such as 422. The daily cleanup statement is in `db/maintenance/cleanup_expired_idempotency_keys.sql`; schedule it with Windows Task Scheduler or your database scheduler so keys expire after 24 hours.


## P12 — PostgreSQL read replica and read-your-writes

P12 adds a PostgreSQL 18 physical standby (`replica`, host port 5433). All booking and cancellation writes, including P11 idempotency keys, stay on the primary (`db`, port 5432). Availability cache misses and booking-page reads can use the standby. A replica connection failure falls back to the primary.

After a successful booking or cancellation, the API sets the HTTP-only `hotel-wrote-at` cookie. For five seconds, reads from that browser use the primary; other clients continue to use the replica. `GET /reservations/{id}` returns `Hotel-Read-From: primary` or `replica` so the routing is visible.

### Safe upgrade from P11

Do not run `docker compose down -v`: it deletes the primary database volume. See [`docs/replica-lag.md`](docs/replica-lag.md) for the safe upgrade procedure. In short, recreate only the primary container with `docker compose up -d db cache`, create the replication slot with `db/ensure-replication-slot.sql` if it does not exist, then start the replica with `docker compose up -d replica`. The named `hotel-data` volume is preserved.

### P12 checks

```powershell
python -m unittest -v
lint-imports
docker compose ps
docker compose exec db psql -U hotel -d hotel -c "SELECT client_addr, state, sync_state FROM pg_stat_replication;"
docker compose exec replica psql -U hotel -d hotel -c "SELECT pg_is_in_recovery();"
```

The Python suite contains 27 tests (23 existing plus four P12 API tests). Import Linter should report `Contracts: 3 kept, 0 broken.` The live database checks should show `streaming | async` and `t`. Follow `docs/replica-lag.md` to record actual quiet/burst lag and run the optional synchronous-replication experiment.

Start the API only after both PostgreSQL services are healthy:

```powershell
$env:HOTEL_READ_YOUR_WRITES_SECONDS = "5"
python main.py
```

The API still listens on `http://localhost:5080`. The OpenAPI contract is version 1.4.0.


## P12b — Two-phase commit across hotel and payments

P12b adds a separate PostgreSQL `payments` database on port 5434. Each booking takes a
120 EUR deposit per night. The hotel reservation and the deposit are coordinated with
PostgreSQL two-phase commit. The coordinator records its durable decision in the hotel's
`decisions` table before issuing `COMMIT PREPARED` to either database.

Start the services:

```powershell
docker compose up -d --wait
```

The payments schema is in `db/payments.sql`; the hotel decision log is appended to
`db/init.sql`. Initialization scripts run only when a database volume is first created.
For an existing P12 hotel volume, apply the safe migration without deleting reservations:

```powershell
docker compose exec -T db psql -U hotel -d hotel < db/migrations/002_p12b_decisions.sql
```

The new `payments-data` volume is initialized from `db/payments.sql`. The primary,
replica and payments server all allow 10 prepared transactions. Do not use
`docker compose down -v` as a routine setup command: it deletes all database volumes
and stored data.

Run tests:

```powershell
python -m pytest -q
lint-imports
```

Run the API:

```powershell
python main.py
```

Run the 200-iteration benchmark:

```powershell
python tools/commit_cost.py
```

See `docs/two-databases.md` for the manual both-or-neither exercise and crash recovery,
`docs/two-phase-cost.md` for measured latency, and `docs/adr-007-two-phase-commit.md`
for the architecture decision.
