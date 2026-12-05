"""Per-client read-your-writes routing, carried in a short-lived HTTP cookie."""
from __future__ import annotations
from datetime import datetime, timedelta, timezone
from fastapi import Request, Response
from .api_reads import ReadFrom

COOKIE_NAME = "hotel-wrote-at"

class ReadYourWrites:
    def __init__(self, seconds: int = 5, now=None):
        if seconds < 0: raise ValueError("seconds must not be negative")
        self.window = timedelta(seconds=seconds)
        self.now = now or (lambda: datetime.now(timezone.utc))

    def remember(self, response: Response) -> None:
        response.set_cookie(COOKIE_NAME, str(int(self.now().timestamp() * 1000)),
                            max_age=int(self.window.total_seconds()), path="/",
                            httponly=True, samesite="lax")

    def choose(self, request: Request) -> ReadFrom:
        raw = request.cookies.get(COOKIE_NAME)
        if not raw or not raw.isascii() or not raw.isdigit():
            return ReadFrom.REPLICA
        try: wrote_at = datetime.fromtimestamp(int(raw) / 1000, timezone.utc)
        except (ValueError, OverflowError, OSError): return ReadFrom.REPLICA
        age = self.now() - wrote_at
        return ReadFrom.PRIMARY if timedelta(0) <= age < self.window else ReadFrom.REPLICA
