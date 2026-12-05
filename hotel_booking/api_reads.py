"""Read routing for PostgreSQL primary/replica deployments."""
from __future__ import annotations
from dataclasses import dataclass
from enum import Enum
from typing import Callable, TypeVar
from sqlalchemy.exc import OperationalError

T = TypeVar("T")

class ReadFrom(str, Enum):
    PRIMARY = "primary"
    REPLICA = "replica"

@dataclass(frozen=True)
class ReadAnswer:
    answer: T
    source: ReadFrom

ReadOn = Callable[[object, Callable], T]

class ReadWork:
    """Run a read on the requested database; retry it on primary if replica is unavailable."""
    def __init__(self, primary, replica, read_on: ReadOn):
        self.primary, self.replica, self.read_on = primary, replica, read_on

    def __call__(self, wanted: ReadFrom, work: Callable) -> ReadAnswer:
        if wanted == ReadFrom.REPLICA:
            try:
                return ReadAnswer(self.read_on(self.replica, work), ReadFrom.REPLICA)
            except OperationalError as exc:
                # Only connectivity/database operational failures trigger fallback. Programming
                # errors must remain visible instead of being disguised as a successful read.
                print(f"The replica did not answer ({' '.join(str(exc.orig).split())}); reading from the primary.")
        return ReadAnswer(self.read_on(self.primary, work), ReadFrom.PRIMARY)

class DirectReads:
    """Default for unit tests and single-database use: both routes see the same store."""
    def __init__(self, read_on: ReadOn): self.read_on = read_on
    def __call__(self, wanted: ReadFrom, work: Callable) -> ReadAnswer:
        return ReadAnswer(self.read_on(None, work), wanted)
