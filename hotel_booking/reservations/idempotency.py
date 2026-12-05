"""P11 idempotency-key contracts and storage implementations."""
from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Protocol

from sqlalchemy import DateTime, String, select
from sqlalchemy.orm import Mapped, Session, mapped_column
from sqlalchemy.exc import IntegrityError

from hotel_booking.reservations.internal import ReservationsTables

UNIQUE_VIOLATION = "23505"


@dataclass(frozen=True)
class KeyClaim:
    """The result of claiming a key: new request, or the request already stored."""
    claimed: bool
    stored_hash: str | None = None
    stored_reservation_id: str | None = None


class IdempotencyStore(Protocol):
    def claim(self, key: str, request_hash: str) -> KeyClaim: ...
    def complete(self, key: str, reservation_id: str) -> None: ...
    def release(self, key: str) -> None: ...


class IdempotencyKeyRow(ReservationsTables):
    """One persisted client intention; shares the reservations metadata/session."""
    __tablename__ = "idempotency_keys"

    key: Mapped[str] = mapped_column(String, primary_key=True)
    request_hash: Mapped[str] = mapped_column(String, nullable=False)
    reservation_id: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class InMemoryIdempotencyStore:
    """Thread-safe test implementation; one instance is shared by all requests in a test."""
    def __init__(self) -> None:
        self._keys: dict[str, tuple[str, str | None]] = {}
        self._lock = threading.Lock()

    def claim(self, key: str, request_hash: str) -> KeyClaim:
        with self._lock:
            if key in self._keys:
                stored_hash, reservation_id = self._keys[key]
                return KeyClaim(False, stored_hash, reservation_id)
            self._keys[key] = (request_hash, None)
            return KeyClaim(True)

    def complete(self, key: str, reservation_id: str) -> None:
        with self._lock:
            request_hash, _ = self._keys[key]
            self._keys[key] = (request_hash, reservation_id)

    def release(self, key: str) -> None:
        with self._lock:
            self._keys.pop(key, None)


class PostgresIdempotencyStore:
    """PostgreSQL implementation using the SAME SQLAlchemy Session as reservations."""
    def __init__(self, session: Session) -> None:
        self._session = session

    def claim(self, key: str, request_hash: str) -> KeyClaim:
        try:
            # The savepoint rolls back only the failed INSERT, leaving the outer request transaction usable.
            with self._session.begin_nested():
                self._session.add(IdempotencyKeyRow(key=key, request_hash=request_hash, reservation_id=None,
                                                    created_at=datetime.now(timezone.utc)))
                self._session.flush()
        except IntegrityError as error:
            if getattr(error.orig, "sqlstate", None) != UNIQUE_VIOLATION:
                raise
            stored = self._session.execute(
                select(IdempotencyKeyRow.request_hash, IdempotencyKeyRow.reservation_id)
                .where(IdempotencyKeyRow.key == key)
            ).one()
            return KeyClaim(False, stored.request_hash, stored.reservation_id)
        return KeyClaim(True)

    def complete(self, key: str, reservation_id: str) -> None:
        row = self._session.get(IdempotencyKeyRow, key)
        if row is None:
            raise RuntimeError(f"Idempotency key {key!r} disappeared before completion")
        row.reservation_id = reservation_id
        self._session.flush()

    def release(self, key: str) -> None:
        row = self._session.get(IdempotencyKeyRow, key)
        if row is not None:
            self._session.delete(row)
            self._session.flush()
