"""Two-phase commit coordinator for the hotel and payments PostgreSQL databases."""
from __future__ import annotations

import os
from enum import Enum
from typing import Callable, Protocol

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session
from sqlalchemy.engine import Engine


class Outcome(Enum):
    COMMITTED = "Committed"
    ABORTED = "Aborted"


class DecisionNotWritten(RuntimeError):
    pass


class DecisionLog(Protocol):
    def write(self, transaction: str, decision: str) -> bool: ...


class Participant(Protocol):
    name: str
    def prepare(self, gid: str) -> bool: ...
    def commit_prepared(self, gid: str) -> bool: ...
    def rollback_prepared(self, gid: str) -> None: ...


class TwoPhaseCommit:
    def __init__(self, log: DecisionLog,
                 between_phases: Callable[[str], None] | None = None) -> None:
        self._log = log
        self._between_phases = between_phases or self._crash_switch

    @staticmethod
    def _crash_switch(transaction: str) -> None:
        if os.getenv("HOTEL_CRASH_BETWEEN_PHASES") == "1":
            print(f"HOTEL_CRASH_BETWEEN_PHASES: booking-{transaction} and payment-{transaction} "
                  "are prepared and the decision is written; stopping before either database is told.",
                  flush=True)
            os._exit(1)

    def commit(self, transaction: str, participants: list[Participant]) -> Outcome:
        asked: list[Participant] = []
        for participant in participants:
            asked.append(participant)
            if not participant.prepare(f"{participant.name}-{transaction}"):
                self._abort(transaction, asked)
                return Outcome.ABORTED

        if not self._log.write(transaction, "commit"):
            names = " and ".join(f"{p.name}-{transaction}" for p in participants)
            print(f"Not finished: {names} are prepared and the decision for {transaction} may not be written; "
                  "read the decisions table and finish both by hand (docs/two-databases.md).")
            raise DecisionNotWritten(transaction)

        self._between_phases(transaction)

        # Once commit is durable, never roll back. A failed finish is recovered by an operator.
        for participant in participants:
            gid = f"{participant.name}-{transaction}"
            if not participant.commit_prepared(gid):
                print(f"Not finished: COMMIT PREPARED '{gid}' failed. Decision is commit; finish it by hand.")
        return Outcome.COMMITTED

    def _abort(self, transaction: str, asked: list[Participant]) -> None:
        self._log.write(transaction, "abort")
        for participant in asked:
            participant.rollback_prepared(f"{participant.name}-{transaction}")


class PostgresParticipant:
    """A participant's request transaction plus a separate connection for PREPARED commands."""
    def __init__(self, name: str, session: Session, commits: Engine) -> None:
        self.name = name
        self._session = session
        self._commits = commits
        self._answered_no = False

    def prepare(self, gid: str) -> bool:
        try:
            self._session.execute(text(f"PREPARE TRANSACTION '{gid}'"))
            return True
        except DBAPIError as error:
            state = getattr(error.orig, "sqlstate", None)
            self._answered_no = state is not None and state[:2] not in {"08", "57"}
            print(f"{gid} did not promise ({error}).")
            return False

    def _finish(self, statement: str) -> None:
        with self._commits.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.execute(text(statement))

    def commit_prepared(self, gid: str) -> bool:
        try:
            self._finish(f"COMMIT PREPARED '{gid}'")
            return True
        except DBAPIError as error:
            print(f"COMMIT PREPARED '{gid}' failed ({error}).")
            return False

    def rollback_prepared(self, gid: str) -> None:
        if self._answered_no:
            return
        try:
            self._finish(f"ROLLBACK PREPARED '{gid}'")
        except DBAPIError as error:
            if getattr(error.orig, "sqlstate", None) == "42704":
                return
            print(f"Not finished: ROLLBACK PREPARED '{gid}' failed ({error}); undo it by hand.")


class PostgresDecisionLog:
    """Writes the decision in its own committed transaction before either participant finishes."""
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def write(self, transaction: str, decision: str) -> bool:
        try:
            with self._engine.begin() as connection:
                connection.execute(
                    text("INSERT INTO decisions (reservation_id, decision) VALUES (:id, :decision)"),
                    {"id": transaction, "decision": decision},
                )
            return True
        except DBAPIError as error:
            print(f"The decision {decision} for {transaction} was not written ({error}).")
            return False
