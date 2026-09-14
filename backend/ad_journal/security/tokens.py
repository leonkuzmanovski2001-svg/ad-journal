"""Signed session tokens.

Stdlib only. A signed cookie needs an HMAC, a timestamp and a constant
time comparison, all of which the standard library provides; pulling in
a signing library for this would add a dependency whose failure modes we
would then have to learn.

The token carries no identity claim beyond "this session was issued by
this process". There is exactly one user.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass

_SEPARATOR = "."


@dataclass(frozen=True)
class SessionClaims:
    sid: str
    issued_at: int
    expires_at: int


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


def _sign(secret: str, payload: bytes) -> bytes:
    return hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).digest()


def issue(secret: str, ttl_hours: int, *, now: int | None = None) -> str:
    """Mint a session token valid for `ttl_hours`."""
    if not secret:
        raise ValueError("refusing to sign a session token with an empty secret")
    issued_at = int(time.time()) if now is None else now
    claims = {
        "sid": secrets.token_urlsafe(16),
        "iat": issued_at,
        "exp": issued_at + ttl_hours * 3600,
    }
    payload = json.dumps(claims, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return f"{_b64encode(payload)}{_SEPARATOR}{_b64encode(_sign(secret, payload))}"


def verify(secret: str, token: str, *, now: int | None = None) -> SessionClaims | None:
    """Return the claims, or None for any token that is not currently valid.

    Every failure returns None rather than raising or distinguishing
    itself. A caller cannot tell a malformed token from a well-formed
    token with a bad signature from an expired one, because the
    difference is only ever useful to someone probing.
    """
    if not secret or not token:
        return None

    raw_payload, separator, raw_signature = token.partition(_SEPARATOR)
    if not separator or not raw_payload or not raw_signature:
        return None

    try:
        payload = _b64decode(raw_payload)
        signature = _b64decode(raw_signature)
    except (ValueError, base64.binascii.Error):  # type: ignore[attr-defined]
        return None

    # Signature first. Nothing inside the payload is trusted until the
    # HMAC says the payload came from us.
    if not hmac.compare_digest(signature, _sign(secret, payload)):
        return None

    try:
        claims = json.loads(payload)
        sid = claims["sid"]
        issued_at = int(claims["iat"])
        expires_at = int(claims["exp"])
    except (ValueError, KeyError, TypeError):
        return None

    if not isinstance(sid, str):
        return None

    current = int(time.time()) if now is None else now
    if current >= expires_at:
        return None
    # A token issued in the future means a clock problem or a forgery
    # against an old secret. Either way it is not usable.
    if issued_at > current + 60:
        return None

    return SessionClaims(sid=sid, issued_at=issued_at, expires_at=expires_at)
