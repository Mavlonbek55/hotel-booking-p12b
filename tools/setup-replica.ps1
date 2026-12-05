$ErrorActionPreference = 'Stop'

Write-Host 'P12: applying replica configuration without deleting database volumes...' -ForegroundColor Cyan

docker compose up -d db cache
if ($LASTEXITCODE -ne 0) { throw 'Could not start/recreate the primary and Redis.' }

Write-Host 'Creating the replication slot only if it does not already exist...'
Get-Content .\db\ensure-replication-slot.sql | docker compose exec -T db psql -U hotel -d hotel
if ($LASTEXITCODE -ne 0) { throw 'Could not create/check the replication slot.' }

Write-Host 'Starting the PostgreSQL standby...'
docker compose up -d --wait replica
if ($LASTEXITCODE -ne 0) { throw 'Replica did not become healthy. Check: docker compose logs replica' }

Write-Host 'Replication status:'
docker compose exec db psql -U hotel -d hotel -c "SELECT client_addr, state, sync_state FROM pg_stat_replication;"
if ($LASTEXITCODE -ne 0) { throw 'Could not query primary replication status.' }

Write-Host 'Standby recovery status (t means read-only standby):'
docker compose exec replica psql -U hotel -d hotel -c "SELECT pg_is_in_recovery();"
if ($LASTEXITCODE -ne 0) { throw 'Could not query the replica.' }

Write-Host 'P12 replica setup finished. Existing hotel-data volume was preserved.' -ForegroundColor Green
