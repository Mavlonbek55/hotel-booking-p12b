"""P09 hotel booking API and concurrency demonstrations."""
from __future__ import annotations
import os, sys, threading, time
from datetime import date
import redis
import uvicorn
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from hotel_booking.api_reads import ReadFrom, ReadWork
from hotel_booking.read_your_writes import ReadYourWrites
from hotel_booking.api import SearchStats, create_app, problem
from hotel_booking.api_commit import TwoPhaseCommit, PostgresParticipant, PostgresDecisionLog, Outcome
from hotel_booking.payments.internal import PostgresPaymentService
from hotel_booking.api_cache import AvailabilityCache
from hotel_booking.notifications.internal import EmailNotificationSender, QueuedNotificationSender
from hotel_booking.reservations import BookingService, DateRange, Guest
from hotel_booking.reservations.internal import InMemoryReservationStore, PostgresReservationStore
from hotel_booking.reservations.idempotency import PostgresIdempotencyStore
from hotel_booking.rooms import Room
from hotel_booking.rooms.internal import InMemoryRoomCatalog, PostgresRoomCatalog

R7, R8 = Room("R7", "Standard"), Room("R8", "Deluxe")
MAYA, OMAR = Guest("Maya", "maya@example.com"), Guest("Omar", "omar@example.com")
CATALOG = InMemoryRoomCatalog([R7, R8])

def nov(a=12,b=14): return DateRange(date(2026,11,a), date(2026,11,b))

def run_race():
    store=InMemoryReservationStore(); delay=float(os.getenv("HOTEL_SLOW_STEP","0.5"))
    service=BookingService(CATALOG.all(),store,EmailNotificationSender(),slow_step_seconds=delay)
    results={}
    def book(name,guest): results[name]=service.reserve(guest,R7,nov())
    t1=threading.Thread(target=book,args=("Maya",MAYA)); t2=threading.Thread(target=book,args=("Omar",OMAR))
    t1.start(); time.sleep(0.1); t2.start(); t1.join(); t2.join()
    print(f"Maya: {results['Maya']}"); print(f"Omar: {results['Omar']}")
    print(f"Confirmed overlapping reservations: {store.count_confirmed(R7,nov())}")
    print("Double booking reproduced." if store.count_confirmed(R7,nov())>1 else "Only one guest has R7.")

def run_api():
    db_port = os.getenv("HOTEL_DB_PORT", "5432")
    port = int(os.getenv("HOTEL_PORT", "5080"))
    hotel_url = f"postgresql+psycopg://hotel:hotel@localhost:{db_port}/hotel"
    engine = create_engine(hotel_url, pool_pre_ping=True)
    rooms = PostgresRoomCatalog(engine).all()
    email = EmailNotificationSender(send_seconds=float(os.getenv("HOTEL_EMAIL_SECONDS", "0")))
    notifications = QueuedNotificationSender(email, capacity=10)
    replica_port = os.getenv("HOTEL_REPLICA_PORT", "5433")
    replica = create_engine(
        f"postgresql+psycopg://hotel:hotel@localhost:{replica_port}/hotel?connect_timeout=1",
        pool_pre_ping=True, pool_size=5, max_overflow=0,
    )
    payments_url = f"postgresql+psycopg://hotel:hotel@localhost:{os.getenv('HOTEL_PAYMENTS_PORT', '5434')}/payments"
    payments_engine = create_engine(payments_url, pool_pre_ping=True,
                                    connect_args={"connect_timeout": 2})
    hotel_commits = create_engine(hotel_url, pool_size=2, max_overflow=0, pool_pre_ping=True)
    payments_commits = create_engine(payments_url, pool_size=2, max_overflow=0, pool_pre_ping=True,
                                     connect_args={"connect_timeout": 2})
    coordinator = TwoPhaseCommit(PostgresDecisionLog(hotel_commits))
    cache_enabled = os.getenv("HOTEL_CACHE_ENABLED", "1") != "0"
    cache = AvailabilityCache(redis.Redis(host="localhost", port=int(os.getenv("HOTEL_REDIS_PORT", "6379")),
                                          decode_responses=True)) if cache_enabled else None
    stats = SearchStats()

    def unit_of_work(work):
        # The reservation and idempotency key share the hotel transaction. A deposit,
        # when needed, starts a second transaction in the payments database.
        with Session(engine) as session, Session(payments_engine) as payments_session:
            transaction = session.begin()
            store = PostgresReservationStore(session, rooms)
            keys = PostgresIdempotencyStore(session)
            deposits = PostgresPaymentService(payments_session)
            try:
                answer = work(BookingService(
                    rooms, store, notifications,
                    slow_step_seconds=float(os.getenv("HOTEL_SLOW_STEP", "0")),
                    payments=deposits,
                ), keys)
                store.save_changes()
                status_code = getattr(answer, "status_code", 200)
                if not 200 <= status_code < 300:
                    transaction.rollback()
                    payments_session.rollback()
                    return answer
                if deposits.taken_for is None:
                    # A cancel or idempotent retry changes only the hotel database.
                    transaction.commit()
                    return answer

                outcome = coordinator.commit(deposits.taken_for, [
                    PostgresParticipant("booking", session, hotel_commits),
                    PostgresParticipant("payment", payments_session, payments_commits),
                ])
                if outcome == Outcome.ABORTED:
                    return problem(503, "NotBooked",
                                   "The two databases could not both promise to commit, so nothing was booked.")
                # PREPARE TRANSACTION ended both request transactions. The decision is durable
                # and COMMIT PREPARED has completed (or is left for operator recovery).
                return answer
            except Exception:
                # If the sessions still own ordinary transactions, undo them. A prepared
                # transaction is not undone by this rollback and must follow the decision log.
                try:
                    transaction.rollback()
                except Exception:
                    pass
                try:
                    payments_session.rollback()
                except Exception:
                    pass
                raise

    def read_on(database, work):
        with Session(database) as session:
            store = PostgresReservationStore(session, rooms)
            service = BookingService(rooms, store, notifications)
            return work(service)

    reads = ReadWork(engine, replica, read_on)
    own_writes = ReadYourWrites(seconds=int(os.getenv("HOTEL_READ_YOUR_WRITES_SECONDS", "5")))
    try:
        uvicorn.run(create_app(rooms, unit_of_work, cache, stats, notifications, reads, own_writes),
                    host="127.0.0.1", port=port)
    finally:
        replica.dispose()
        engine.dispose()
        payments_engine.dispose()
        hotel_commits.dispose()
        payments_commits.dispose()

if __name__=="__main__":
    if "--race" in sys.argv: run_race()
    else: run_api()
