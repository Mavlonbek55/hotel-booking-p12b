from __future__ import annotations

from decimal import Decimal
from threading import Lock
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from hotel_booking.payments import PaymentStatus, STARTING_BALANCES


class InMemoryPaymentService:
    """Small in-memory payments adapter used by demonstrations and unit tests."""
    def __init__(self, balances=None) -> None:
        self.balances = dict(balances or STARTING_BALANCES)
        self.taken: dict[str, Decimal] = {}
        self._lock = Lock()

    def take_deposit(self, reservation_id: str, guest_email: str, amount: Decimal) -> PaymentStatus:
        with self._lock:
            balance = self.balances.get(guest_email)
            if balance is None or balance < amount:
                return PaymentStatus.DECLINED
            self.balances[guest_email] = balance - amount
            self.taken[reservation_id] = amount
            return PaymentStatus.PAID


class PostgresPaymentService:
    """Takes deposits inside the request's payments transaction; the coordinator commits it."""
    def __init__(self, session: Session) -> None:
        self._session = session
        self.taken_for: str | None = None

    def take_deposit(self, reservation_id: str, guest_email: str, amount: Decimal) -> PaymentStatus:
        try:
            taken = self._session.execute(
                text("UPDATE accounts SET balance = balance - :amount "
                     "WHERE guest_email = :email AND balance >= :amount"),
                {"amount": amount, "email": guest_email},
            ).rowcount
            if taken == 0:
                return PaymentStatus.DECLINED
            self._session.execute(
                text("INSERT INTO payments (reservation_id, guest_email, amount) "
                     "VALUES (:id, :email, :amount)"),
                {"id": reservation_id, "email": guest_email, "amount": amount},
            )
        except OperationalError as error:
            state = getattr(error.orig, "sqlstate", None)
            if state is not None and state[:2] not in {"08", "57"}:
                raise
            return PaymentStatus.UNAVAILABLE
        self.taken_for = reservation_id
        return PaymentStatus.PAID
