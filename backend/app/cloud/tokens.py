"""Bearer tokens: random, stored only as SHA-256, compared in constant time."""

from __future__ import annotations

import hashlib
import hmac
import secrets

TRANSFER_PREFIX = "nct_"


def new_transfer_token() -> tuple[str, bytes]:
    raw = TRANSFER_PREFIX + secrets.token_urlsafe(32)
    return raw, hashlib.sha256(raw.encode("ascii")).digest()


def token_digest(raw: str) -> bytes:
    return hashlib.sha256(raw.encode("utf-8")).digest()


def token_hex(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def matches_any(raw: str, hex_digests: list[str]) -> bool:
    candidate = token_hex(raw)
    result = False
    for expected in hex_digests:
        result |= hmac.compare_digest(candidate, expected)
    return result
