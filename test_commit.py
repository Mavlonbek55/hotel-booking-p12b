"""P12b tests: deposits and the two-phase commit protocol."""
import unittest
from decimal import Decimal
from datetime import date

from fastapi.testclient import TestClient

from hotel_booking.api import create_app
from hotel_booking.api_commit import TwoPhaseCommit, Outcome
from hotel_booking.notifications.internal import EmailNotificationSender
from hotel_booking.payments import STARTING_BALANCES
from hotel_booking.payments.internal import InMemoryPaymentService
from hotel_booking.reservations import BookingService, DateRange, Guest
from hotel_booking.reservations.idempotency import InMemoryIdempotencyStore
from hotel_booking.reservations.internal import InMemoryReservationStore
from hotel_booking.rooms import Room


class RecordingDatabase:
    def __init__(self, name, events, votes_yes=True):
        self.name = name
        self.events = events
        self.votes_yes = votes_yes

    def prepare(self, gid):
        self.events.append(f"PREPARE TRANSACTION '{gid}'")
        return self.votes_yes

    def commit_prepared(self, gid):
        self.events.append(f"COMMIT PREPARED '{gid}'")
        return True

    def rollback_prepared(self, gid):
        self.events.append(f"ROLLBACK PREPARED '{gid}'")


class RecordingLog:
    def __init__(self, events):
        self.events = events

    def write(self, transaction, decision):
        self.events.append(f"decisions: {transaction} {decision}")
        return True


class P12bTests(unittest.TestCase):
    def test_decision_is_written_before_both_prepared_transactions_commit(self):
        events = []
        coordinator = TwoPhaseCommit(RecordingLog(events), between_phases=lambda _: None)
        outcome = coordinator.commit("R101", [
            RecordingDatabase("booking", events),
            RecordingDatabase("payment", events),
        ])
        self.assertEqual(Outcome.COMMITTED, outcome)
        self.assertEqual([
            "PREPARE TRANSACTION 'booking-R101'",
            "PREPARE TRANSACTION 'payment-R101'",
            "decisions: R101 commit",
            "COMMIT PREPARED 'booking-R101'",
            "COMMIT PREPARED 'payment-R101'",
        ], events)

    def test_a_no_from_payments_rolls_back_every_participant_asked(self):
        events = []
        coordinator = TwoPhaseCommit(RecordingLog(events), between_phases=lambda _: None)
        outcome = coordinator.commit("R101", [
            RecordingDatabase("booking", events),
            RecordingDatabase("payment", events, votes_yes=False),
        ])
        self.assertEqual(Outcome.ABORTED, outcome)
        self.assertEqual([
            "PREPARE TRANSACTION 'booking-R101'",
            "PREPARE TRANSACTION 'payment-R101'",
            "decisions: R101 abort",
            "ROLLBACK PREPARED 'booking-R101'",
            "ROLLBACK PREPARED 'payment-R101'",
        ], events)

    def _client(self, payments):
        room = Room("R7", "Standard")
        store = InMemoryReservationStore()
        keys = InMemoryIdempotencyStore()
        sender = EmailNotificationSender()
        def unit_of_work(work):
            service = BookingService([room], store, sender, payments=payments)
            return work(service, keys)
        app = create_app([room], unit_of_work)
        return TestClient(app), store

    def test_booking_takes_240_euros_for_two_nights(self):
        payments = InMemoryPaymentService(STARTING_BALANCES)
        client, _ = self._client(payments)
        response = client.post("/reservations", json={
            "guestName": "Maya", "guestEmail": "maya@example.com", "room": "R7",
            "checkIn": "2026-11-12", "checkOut": "2026-11-14",
        })
        self.assertEqual(201, response.status_code)
        self.assertEqual({"R101": Decimal(240)}, payments.taken)
        self.assertEqual(Decimal(260), payments.balances["maya@example.com"])

    def test_declined_deposit_does_not_create_a_reservation_or_take_money(self):
        payments = InMemoryPaymentService(STARTING_BALANCES)
        client, store = self._client(payments)
        response = client.post("/reservations", json={
            "guestName": "Ali", "guestEmail": "ali@example.com", "room": "R7",
            "checkIn": "2026-11-12", "checkOut": "2026-11-14",
        })
        self.assertEqual(402, response.status_code)
        self.assertEqual("DepositDeclined", response.json()["title"])
        self.assertEqual(0, store.count())
        self.assertEqual(Decimal(100), payments.balances["ali@example.com"])


if __name__ == "__main__":
    unittest.main()
