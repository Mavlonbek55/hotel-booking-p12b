"""Stable request hashing for idempotency keys."""
from __future__ import annotations

import hashlib


def hash_request(guest_name: str, guest_email: str, room: str, check_in: str, check_out: str) -> str:
    """MD5 of the five canonical request fields in the order specified by P11."""
    value = "|".join((guest_name, guest_email, room, check_in, check_out))
    return hashlib.md5(value.encode("utf-8"), usedforsecurity=False).hexdigest()
