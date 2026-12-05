# P12: PostgreSQL replica lag and failure experiment

## Topology

`db` is the writable primary on `localhost:5432`. `replica` is a PostgreSQL 18 physical standby on `localhost:5433`. The primary retains WAL for the physical replication slot `replica` (up to the configured 1 GB cap). The standby is read-only. The app writes only to the primary; eligible reads use the standby and fall back to the primary if the standby connection is unavailable.

## Safe setup on an existing P11 database

Do **not** run `docker compose down -v`: that deletes `hotel-data` and all existing bookings. The `init.sql` slot statement is for a fresh volume only. For an existing P11 volume:

1. Ensure Docker Desktop is running and save any local work.
2. Run `docker compose up -d db cache`. Compose recreates the primary container to apply the mounted `pg_hba.conf` and command-line settings while preserving the named `hotel-data` volume.
3. Create the slot once, safely:

```powershell
Get-Content .\db\ensure-replication-slot.sql | docker compose exec -T db psql -U hotel -d hotel
```

4. Start the standby: `docker compose up -d replica`.
5. Verify streaming and read-only state:

```powershell
docker compose exec db psql -U hotel -d hotel -c "SELECT client_addr, state, sync_state FROM pg_stat_replication;"
docker compose exec replica psql -U hotel -d hotel -c "SELECT pg_is_in_recovery();"
docker compose exec replica psql -U hotel -d hotel -c "INSERT INTO rooms VALUES ('R9', 'Suite');"
```

Expected: `streaming | async`, then `t`, then a read-only transaction error. The failed INSERT must not add R9.

## Measure lag

Run these commands in a primary `psql` session. First sample during quiet operation:

```sql
SELECT application_name, state, sync_state, write_lag, flush_lag, replay_lag,
       pg_wal_lsn_diff(pg_current_wal_lsn(), replay_lsn) AS bytes_behind
FROM pg_stat_replication;
```

Create a temporary burst and sample again:

```sql
CREATE TABLE lag_test (id int, note text);
INSERT INTO lag_test SELECT g, repeat('x', 100) FROM generate_series(1, 200000) g;
SELECT application_name, state, replay_lag,
       pg_wal_lsn_diff(pg_current_wal_lsn(), replay_lsn) AS bytes_behind
FROM pg_stat_replication;
SELECT pg_sleep(1);
SELECT application_name, state, replay_lag,
       pg_wal_lsn_diff(pg_current_wal_lsn(), replay_lsn) AS bytes_behind
FROM pg_stat_replication;
DROP TABLE lag_test;
```

Record the actual values from your machine; they depend on disk, CPU, Docker resources and concurrent activity. Do not invent or copy sample measurements as if they were yours. The five-second cookie window should exceed the lag you observed under your workload.

## Reproduce the stale booking-page read

1. Pause replay on the standby: `docker compose exec replica psql -U hotel -d hotel -c "SELECT pg_wal_replay_pause();"`
2. Book through the API using a client that does not retain cookies, then request `GET /reservations/{id}` from a separate cookie-free client. The booking write is committed on the primary; the replica has not replayed it, so the read can answer 404 with `Hotel-Read-From: replica`.
3. Resume replay: `docker compose exec replica psql -U hotel -d hotel -c "SELECT pg_wal_replay_resume();"`

With the P12 cookie enabled, the same browser that made the booking is routed to the primary for five seconds and sees the booking. Another browser without that cookie can still see the stale replica answer until replay catches up.

## Replica failure and fallback

Stop only the standby with `docker compose stop replica`. A request that would read from the replica should fall back to the primary and return `Hotel-Read-From: primary`. Restart with `docker compose start replica` and wait for its health check. Do not remove either named volume.

## Synchronous replication experiment (optional, controlled)

Run on the primary:

```sql
ALTER SYSTEM SET synchronous_standby_names = '*';
ALTER SYSTEM SET synchronous_commit = 'remote_apply';
SELECT pg_reload_conf();
```

Confirm `sync_state = 'sync'` in `pg_stat_replication`. Stop the replica and submit a booking with a short client timeout. The primary may commit the booking but withhold the HTTP response while waiting for the standby. Inspect `pg_stat_activity` for a `SyncRep` wait. Restart the replica; the standby catches up and the request can finish. Reusing the same P11 `Idempotency-Key` is essential if the client retries after a timeout: it returns the original booking rather than creating another one.

Restore asynchronous mode afterwards:

```sql
ALTER SYSTEM RESET synchronous_standby_names;
ALTER SYSTEM RESET synchronous_commit;
SELECT pg_reload_conf();
```

Verify `sync_state = 'async'`. This is an experiment, not the default configuration: synchronous replication can block write responses when the standby is unavailable.
