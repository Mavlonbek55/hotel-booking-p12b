"""P11 bounded retry with exponential backoff, full jitter and a monotonic deadline."""
from __future__ import annotations

import random
import time
from typing import Callable, TypeVar

BASE_MS = 100
CEILING_MS = 3200
T = TypeVar("T")


def _is_transient(error: Exception) -> bool:
    """Retry timeouts, connection failures and HTTP 503; never retry ordinary 4xx errors."""
    import httpx
    if isinstance(error, (TimeoutError, ConnectionError, httpx.TimeoutException, httpx.TransportError)):
        return True
    status = getattr(error, "status_code", None)
    response = getattr(error, "response", None)
    if status is None and response is not None:
        status = getattr(response, "status_code", None)
    return status == 503


def with_backoff(operation: Callable[[], T], deadline_ms: int,
                 wait: Callable[[int], int] | None = None,
                 sleep: Callable[[int], None] | None = None,
                 now: Callable[[], float] | None = None,
                 should_retry: Callable[[Exception], bool] | None = None) -> T:
    """Run until success or deadline; re-raise the last transient failure unchanged."""
    if deadline_ms < 0:
        raise ValueError("deadline_ms must be non-negative")
    wait = wait or (lambda ceiling: random.randint(0, ceiling))
    sleep = sleep or (lambda ms: time.sleep(ms / 1000))
    now = now or (lambda: time.monotonic() * 1000)
    should_retry = should_retry or _is_transient
    start = now()
    ceiling = BASE_MS
    while True:
        try:
            return operation()
        except Exception as error:
            if not should_retry(error):
                raise
            pause = wait(ceiling)
            if not 0 <= pause <= ceiling:
                raise ValueError("wait must return a value between zero and the current ceiling") from error
            if now() - start + pause > deadline_ms:
                raise
            sleep(pause)
            ceiling = min(ceiling * 2, CEILING_MS)
