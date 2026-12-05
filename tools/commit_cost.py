"""P12b Step 4: measure the cost of two-phase commit on this machine."""
from __future__ import annotations

import os
import time
import psycopg

ROUNDS = 200
WARM_UP = 20


def connect(port_variable: str, default_port: str, database: str) -> psycopg.Connection:
    return psycopg.connect(
        host="localhost", port=int(os.getenv(port_variable, default_port)),
        dbname=database, user="hotel", password="hotel", autocommit=True,
    )


def one_after_the_other(hotel, payments, job: int) -> None:
    hotel.execute("BEGIN")
    hotel.execute("INSERT INTO cost_bookings VALUES (%s)", (job,))
    hotel.execute("COMMIT")
    payments.execute("BEGIN")
    payments.execute("INSERT INTO cost_payments VALUES (%s)", (job,))
    payments.execute("COMMIT")


def two_phase(hotel, payments, job: int) -> None:
    hotel.execute("BEGIN")
    hotel.execute("INSERT INTO cost_bookings VALUES (%s)", (job,))
    hotel.execute(f"PREPARE TRANSACTION 'cost-booking-{job}'")
    payments.execute("BEGIN")
    payments.execute("INSERT INTO cost_payments VALUES (%s)", (job,))
    payments.execute(f"PREPARE TRANSACTION 'cost-payment-{job}'")
    hotel.execute("INSERT INTO cost_decisions VALUES (%s, 'commit')", (job,))
    hotel.execute(f"COMMIT PREPARED 'cost-booking-{job}'")
    payments.execute(f"COMMIT PREPARED 'cost-payment-{job}'")


def forget_old_runs(connection) -> None:
    for (gid,) in connection.execute(
        "SELECT gid FROM pg_prepared_xacts WHERE gid LIKE 'cost-%'"
    ).fetchall():
        connection.execute(f"ROLLBACK PREPARED '{gid}'")


def summary(milliseconds: list[float]) -> tuple[float, float]:
    ordered = sorted(milliseconds)
    middle = len(ordered) // 2
    return (ordered[middle - 1] + ordered[middle]) / 2, ordered[int(len(ordered) * .95) - 1]


def main() -> None:
    hotel = connect("HOTEL_DB_PORT", "5432", "hotel")
    payments = connect("HOTEL_PAYMENTS_PORT", "5434", "payments")
    try:
        forget_old_runs(hotel)
        forget_old_runs(payments)
        hotel.execute("DROP TABLE IF EXISTS cost_bookings, cost_decisions")
        hotel.execute("CREATE TABLE cost_bookings (id int PRIMARY KEY)")
        hotel.execute("CREATE TABLE cost_decisions (id int PRIMARY KEY, decision text NOT NULL)")
        payments.execute("DROP TABLE IF EXISTS cost_payments")
        payments.execute("CREATE TABLE cost_payments (id int PRIMARY KEY)")

        timings = {"one after the other": [], "two-phase commit": []}
        job = 0
        for turn in range(WARM_UP + ROUNDS):
            for name, run in (("one after the other", one_after_the_other), ("two-phase commit", two_phase)):
                job += 1
                started = time.perf_counter()
                run(hotel, payments, job)
                if turn >= WARM_UP:
                    timings[name].append((time.perf_counter() - started) * 1000)

        hotel.execute("DROP TABLE cost_bookings, cost_decisions")
        payments.execute("DROP TABLE cost_payments")
        print(f"Booking and deposit, {ROUNDS} times each way, after {WARM_UP} warm-ups:")
        medians = {}
        for name, values in timings.items():
            median, p95 = summary(values)
            medians[name] = median
            print(f"  {name:<20} median {median:.1f} ms   95th percentile {p95:.1f} ms")
        print(f"Two-phase commit adds {medians['two-phase commit'] - medians['one after the other']:.1f} ms "
              "to the median booking.")
    finally:
        hotel.close()
        payments.close()


if __name__ == "__main__":
    main()
