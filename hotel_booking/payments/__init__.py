"""Payments contract: deposits and their outcome."""
from __future__ import annotations

from decimal import Decimal
from enum import Enum
from typing import Protocol


class PaymentStatus(Enum):
    PAID = "Paid"
    DECLINED = "Declined"
    UNAVAILABLE = "Unavailable"


class PaymentService(Protocol):
    def take_deposit(self, reservation_id: str, guest_email: str, amount: Decimal) -> PaymentStatus: ...


STARTING_BALANCES = {
    "maya@example.com": Decimal(500),
    "omar@example.com": Decimal(500),
    "nora@example.com": Decimal(500),
    "ali@example.com": Decimal(100),
}
