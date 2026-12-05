# ADR-006: PostgreSQL read replica and read-your-writes

- **Status:** Accepted
- **Date:** 2026-12-05

## Context

P11 made booking writes safe with one PostgreSQL transaction and an idempotency key. Search traffic and booking-page refreshes still compete with writes on the same database. A physical standby can serve reads, but asynchronous replication means it can briefly be behind the primary. A guest could book successfully and immediately receive a misleading 404 when refreshing the booking page.

## Decision

- The primary remains the only write target. Booking and cancellation transactions, including the P11 idempotency-key row, use the primary.
- PostgreSQL 18 streams WAL to a physical standby named `replica`. The standby is read-only and is exposed on host port 5433.
- A cache miss for `GET /rooms/availability` and a booking-page `GET /reservations/{id}` may use the replica.
- Every successful booking (201) and cancellation (204) sets an HTTP-only, SameSite=Lax `hotel-wrote-at` cookie. For five seconds after that timestamp, requests from that browser are routed to the primary. The cookie is client-held, so another device or browser has no such preference.
- Replica connection failures fall back to the primary. `Hotel-Read-From` reports `primary` or `replica` for booking-page reads (and cache misses report the database that answered).
- Availability results remain in Redis for 30 seconds. The PostgreSQL exclusion constraint remains the final protection against overlapping bookings; a stale availability answer cannot create a double booking.

## Consequences

The replica removes eligible read load from the primary, at the cost of eventual consistency for readers without a fresh write cookie. The five-second window must be longer than the measured normal replication lag. Replica failure does not make the application unavailable for reads, provided the primary is healthy. The cookie is a routing hint, not authentication or authorization.

## Alternatives considered

- **Read everything from the primary:** strongest read-after-write behaviour, but does not offload reads.
- **Read every request from the replica:** simpler, but reproduces the guest's empty booking refresh.
- **Synchronous replication for every write:** waits for a standby acknowledgement and can block writes during replica failure. It is retained as a controlled experiment, not the default.
