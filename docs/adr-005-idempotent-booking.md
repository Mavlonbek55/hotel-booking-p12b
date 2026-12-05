# ADR-005: a booking can be retried safely

## Status
Accepted (P11)

## Context
A client that does not receive a reply cannot tell whether its booking request was lost, the server crashed before commit, or the booking committed and only the reply was lost. Blindly retrying the third case makes the guest receive 409 Unavailable for a room already held for that same guest.

## Decision
A client may send an `Idempotency-Key` header with `POST /reservations`. The client generates the key once when the guest starts one booking intention and reuses it unchanged for every retry of that intention.

The server claims the key and creates the reservation in one PostgreSQL transaction, using the same session. The key is the primary key in `idempotency_keys`, so concurrent requests using the same key wait for the first transaction and then detect the duplicate.

The server hashes `guestName|guestEmail|room|checkIn|checkOut` in that order. On a duplicate key, a matching hash returns 201 with the stored reservation id; a different hash returns 422 `IdempotencyKeyReused`. A refused booking releases the key. Requests without the header retain P10 behaviour.

Clients use exponential backoff starting at 100 ms, doubling to a 3200 ms ceiling, with full jitter and a monotonic deadline. Only transient failures are retried.

## Consequences
A retry after a lost reply returns the booking already created, instead of telling the guest that her own room is unavailable.

The design costs a table, one row per keyed booking attempt, and a cleanup job. Keys are retained for 24 hours, comfortably longer than the intended client retry window. Deleting a key too early makes a later retry look like a new booking.

The guarantee covers writes in one database transaction only. It does not make a future payment-provider call atomic with the booking; that will need its own recorded workflow.

The P09 exclusion constraint is still required. It protects against two different requests booking the same room and nights; idempotency protects against repeating one request.

## Rejected
Checking whether a similar booking already exists is ambiguous because a guest may genuinely want two similar bookings, and the query itself can be affected by the same network failure. Asking the guest to decide whether to retry does not help when the client has no answer to show them.
