"""The four API tests: HTTP in, HTTP out, with the reservations in a list.

Run them with the other tests from the hotel-booking folder: python -m unittest -v
"""
import unittest
import queue
import threading
import time
from datetime import datetime, timezone, timedelta

from fastapi.testclient import TestClient

from hotel_booking.api import create_app
from hotel_booking.api_reads import ReadAnswer, ReadFrom
from hotel_booking.read_your_writes import ReadYourWrites
from hotel_booking.notifications.internal import EmailNotificationSender, QueuedNotificationSender
from hotel_booking.reservations import BookingService
from hotel_booking.reservations.internal import InMemoryReservationStore
from hotel_booking.reservations.idempotency import InMemoryIdempotencyStore
from hotel_booking.retry import with_backoff
from hotel_booking.rooms import Room

R7 = Room("R7", "Standard")
R8 = Room("R8", "Deluxe")
SEARCH = "/rooms/availability?checkIn=2026-11-12&checkOut=2026-11-14"
MAYA = {
    "guestName": "Maya",
    "guestEmail": "maya@example.com",
    "room": "R7",
    "checkIn": "2026-11-12",
    "checkOut": "2026-11-14",
}
OMAR = {
    "guestName": "Omar",
    "guestEmail": "omar@example.com",
    "room": "R7",
    "checkIn": "2026-11-13",
    "checkOut": "2026-11-15",
}


class FakeCache:
    def __init__(self):
        self.version = 1
        self.values = {}
        self.invalidations = 0

    def key(self, check_in, check_out):
        return f"availability:v{self.version}:{check_in}:{check_out}"

    def get(self, key):
        return self.values.get(key)

    def set(self, key, value):
        self.values[key] = value

    def invalidate(self):
        self.version += 1
        self.values.clear()
        self.invalidations += 1


def new_client(cache=None, notifications=None, replica_is_behind=False, clock=None) -> TestClient:
    """One app with a primary list store and an optionally paused replica store."""
    store = InMemoryReservationStore()
    replica = InMemoryReservationStore() if replica_is_behind else store
    keys = InMemoryIdempotencyStore()

    def unit_of_work(work):
        service = BookingService([R7, R8], store, notifications or EmailNotificationSender())
        return work(service, keys)

    def read_on(database, work):
        selected = replica if database == ReadFrom.REPLICA else store
        service = BookingService([R7, R8], selected, notifications or EmailNotificationSender())
        return work(service)

    def reads(wanted, work):
        return ReadAnswer(read_on(wanted, work), wanted)

    own_writes = ReadYourWrites(seconds=5, now=clock)
    return TestClient(create_app([R7, R8], unit_of_work, cache,
                                 notification_sender=notifications, reads=reads,
                                 own_writes=own_writes))

class BlockingSender:
    def __init__(self):
        self.started = threading.Event()
        self.release = threading.Event()
        self.sent = 0

    def send_confirmation(self, confirmation):
        self.started.set()
        self.release.wait(timeout=3)
        self.sent += 1


class ApiTests(unittest.TestCase):
    def test_search_answers_200_with_the_free_rooms(self):
        response = new_client().get(SEARCH)
        self.assertEqual(200, response.status_code)
        self.assertEqual(
            '{"checkIn":"2026-11-12","checkOut":"2026-11-14","rooms":[{"number":"R7","type":"Standard"},'
            '{"number":"R8","type":"Deluxe"}],"next":null}',
            response.text,
        )

    def test_booking_answers_201_then_409_for_a_shared_night(self):
        client = new_client()
        first = client.post("/reservations", json=MAYA)
        self.assertEqual(201, first.status_code)
        self.assertEqual(
            '{"id":"R101","status":"Confirmed","notificationFailed":false}', first.text
        )
        second = client.post("/reservations", json=OMAR)
        self.assertEqual(409, second.status_code)
        self.assertEqual("Unavailable", second.json()["title"])

    def test_wrong_dates_answer_400_with_problem_details(self):
        response = new_client().post(
            "/reservations",
            json={
                **OMAR,
                "room": "R8",
                "checkIn": "2026-11-15",
                "checkOut": "2026-11-15",
            },
        )
        self.assertEqual(400, response.status_code)
        self.assertEqual("application/problem+json", response.headers["content-type"])
        self.assertEqual(
            '{"title":"InvalidDates","status":400,"detail":"checkOut must be after checkIn."}',
            response.text,
        )

    def test_successful_booking_invalidates_availability_cache(self):
        cache = FakeCache()
        client = new_client(cache)
        client.get(SEARCH)
        self.assertEqual(0, cache.invalidations)
        response = client.post("/reservations", json=MAYA)
        self.assertEqual(201, response.status_code)
        self.assertEqual(1, cache.invalidations)
        self.assertEqual(2, cache.version)

    def test_successful_cancellation_invalidates_availability_cache(self):
        cache = FakeCache()
        client = new_client(cache)
        client.post("/reservations", json=MAYA)
        self.assertEqual(204, client.delete("/reservations/R101").status_code)
        self.assertEqual(2, cache.invalidations)
        self.assertEqual(3, cache.version)

    def test_cancel_answers_204_then_404(self):
        client = new_client()
        client.post("/reservations", json=MAYA)
        self.assertEqual(204, client.delete("/reservations/R101").status_code)
        second = client.delete("/reservations/R101")
        self.assertEqual(404, second.status_code)
        self.assertEqual("NotFound", second.json()["title"])


    def test_notification_queue_counts_and_graceful_drain(self):
        sender = QueuedNotificationSender(EmailNotificationSender(send_seconds=0.01), capacity=10)
        client = new_client(notifications=sender)
        response = client.post("/reservations", json=MAYA)
        self.assertEqual(201, response.status_code)
        self.assertFalse(response.json()["notificationFailed"])
        sender.shutdown()
        counts = sender.snapshot()
        self.assertEqual((1, 0, 1, 0), (counts["accepted"], counts["rejected"], counts["completed"], counts["queued"]))

    def test_full_queue_rejects_notification_only(self):
        slow = BlockingSender()
        sender = QueuedNotificationSender(slow, capacity=1)
        from hotel_booking.notifications import Confirmation
        from datetime import date
        def message(n):
            return Confirmation(f"R{n}", f"{n}@example.com", "R7", date(2027, 1, n), date(2027, 1, n+1))
        sender.send_confirmation(message(1))
        self.assertTrue(slow.started.wait(timeout=1))
        sender.send_confirmation(message(2))
        with self.assertRaises(queue.Full):
            sender.send_confirmation(message(3))
        self.assertEqual(1, sender.snapshot()["rejected"])
        slow.release.set()
        sender.shutdown()
        self.assertEqual(2, sender.snapshot()["completed"])

    def test_stats_exposes_queue_metrics(self):
        slow = BlockingSender()
        sender = QueuedNotificationSender(slow, capacity=10)
        client = new_client(notifications=sender)
        client.post("/reservations", json=MAYA)
        self.assertTrue(slow.started.wait(timeout=1))
        second = {**MAYA, "guestName": "Nora", "guestEmail": "nora@example.com",
                  "checkIn": "2026-12-01", "checkOut": "2026-12-02"}
        client.post("/reservations", json=second)
        counts = client.get("/stats").json()["notifications"]
        self.assertEqual(2, counts["accepted"])
        self.assertEqual(0, counts["rejected"])
        self.assertEqual(1, counts["queued"])
        slow.release.set()
        sender.shutdown()


class ReadReplicaApiTests(unittest.TestCase):
    def test_booking_can_be_read_back(self):
        client = new_client()
        booked = client.post("/reservations", json=MAYA)
        self.assertEqual(201, booked.status_code)
        found = client.get("/reservations/R101")
        self.assertEqual(200, found.status_code)
        self.assertEqual("R101", found.json()["id"])
        self.assertEqual("primary", found.headers["hotel-read-from"])

    def test_missing_booking_answers_404(self):
        response = new_client().get("/reservations/R999")
        self.assertEqual(404, response.status_code)
        self.assertEqual("NotFound", response.json()["title"])
        self.assertEqual("replica", response.headers["hotel-read-from"])

    def test_paused_replica_reproduces_empty_booking_refresh(self):
        client = new_client(replica_is_behind=True)
        booked = client.post("/reservations", json=MAYA)
        self.assertEqual(201, booked.status_code)
        # A separate browser has no write cookie and reads the stale replica.
        stranger = TestClient(client.app)
        missing = stranger.get("/reservations/R101")
        self.assertEqual(404, missing.status_code)
        self.assertEqual("replica", missing.headers["hotel-read-from"])

    def test_guest_cookie_routes_own_read_to_primary_for_five_seconds(self):
        now = [datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)]
        clock = lambda: now[0]
        client = new_client(replica_is_behind=True, clock=clock)
        booked = client.post("/reservations", json=MAYA)
        self.assertEqual(201, booked.status_code)
        self.assertIn("hotel-wrote-at", booked.cookies)
        own = client.get("/reservations/R101")
        self.assertEqual(200, own.status_code)
        self.assertEqual("primary", own.headers["hotel-read-from"])
        stranger = TestClient(client.app)
        other = stranger.get("/reservations/R101")
        self.assertEqual(404, other.status_code)
        now[0] += timedelta(seconds=6)
        expired = client.get("/reservations/R101")
        self.assertEqual(404, expired.status_code)
        self.assertEqual("replica", expired.headers["hotel-read-from"])


class SafeRetryTests(unittest.TestCase):
    """P11: a booking sent twice is made once, and a retry loop knows when to stop."""

    @staticmethod
    def _book(client: TestClient, key: str, body: dict):
        return client.post("/reservations", json=body, headers={"Idempotency-Key": key})

    def test_the_same_key_twice_makes_one_booking_and_returns_the_same_id(self) -> None:
        client = new_client()
        first = self._book(client, "k-7f3a", MAYA)
        retry = self._book(client, "k-7f3a", MAYA)
        self.assertEqual(201, first.status_code)
        self.assertEqual(201, retry.status_code)
        self.assertEqual(first.content, retry.content)
        self.assertEqual("R101", retry.json()["id"])

    def test_reusing_a_key_for_a_different_request_answers_422(self) -> None:
        client = new_client()
        first = self._book(client, "k-7f3a", MAYA)
        second = self._book(client, "k-7f3a", {**MAYA, "room": "R8"})
        self.assertEqual(201, first.status_code)
        self.assertEqual(422, second.status_code)
        self.assertEqual({
            "title": "IdempotencyKeyReused", "status": 422,
            "detail": "This key was used for a different request.",
        }, second.json())

    def test_retry_helper_counts_attempt_time_and_stops_at_deadline(self) -> None:
        attempts = slept = clock = 0
        attempt_ms = 0

        def operation():
            nonlocal attempts, clock
            attempts += 1
            clock += attempt_ms
            raise TimeoutError("the server never answered")

        def sleep(ms):
            nonlocal slept, clock
            slept += ms
            clock += ms

        with self.assertRaises(TimeoutError) as failure:
            with_backoff(operation, 1000, wait=lambda ceiling: ceiling, sleep=sleep, now=lambda: clock)
        self.assertEqual("the server never answered", str(failure.exception))
        self.assertEqual(4, attempts)
        self.assertEqual(700, slept)

        attempts, slept, clock, attempt_ms = 0, 0, 0, 300
        with self.assertRaises(TimeoutError):
            with_backoff(operation, 1000, wait=lambda ceiling: ceiling, sleep=sleep, now=lambda: clock)
        self.assertEqual(3, attempts)
        self.assertEqual(300, slept)

    def test_retry_helper_does_not_retry_client_errors(self) -> None:
        class ClientError(Exception):
            status_code = 422

        attempts = 0
        def operation():
            nonlocal attempts
            attempts += 1
            raise ClientError("do not retry a 422")
        with self.assertRaises(ClientError):
            with_backoff(operation, 1000, wait=lambda ceiling: ceiling, sleep=lambda ms: None, now=lambda: 0)
        self.assertEqual(1, attempts)


if __name__ == "__main__":
    unittest.main()
