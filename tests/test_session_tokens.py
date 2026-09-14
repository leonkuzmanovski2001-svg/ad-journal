"""Session tokens: signed, time-bounded, and silent about why they fail."""

from __future__ import annotations

import base64
import json

import pytest
from pydantic import SecretStr
from starlette.testclient import TestClient

from ad_journal.security import passwords, tokens
from ad_journal.security.dependencies import SESSION_COOKIE_NAME

SECRET = "s" * 64
OTHER_SECRET = "d" * 64


def test_a_fresh_token_verifies() -> None:
    claims = tokens.verify(SECRET, tokens.issue(SECRET, 1))
    assert claims is not None
    assert claims.expires_at > claims.issued_at


def test_each_token_is_distinct() -> None:
    """Two sessions issued in the same second must not collide."""
    assert tokens.issue(SECRET, 1) != tokens.issue(SECRET, 1)


def test_a_token_signed_with_another_secret_is_rejected() -> None:
    assert tokens.verify(SECRET, tokens.issue(OTHER_SECRET, 1)) is None


def test_an_expired_token_is_rejected() -> None:
    issued = tokens.issue(SECRET, ttl_hours=1, now=1_000_000)
    assert tokens.verify(SECRET, issued, now=1_000_000 + 3599) is not None
    assert tokens.verify(SECRET, issued, now=1_000_000 + 3601) is None


def test_a_token_from_the_future_is_rejected() -> None:
    issued = tokens.issue(SECRET, ttl_hours=100, now=2_000_000)
    assert tokens.verify(SECRET, issued, now=1_000_000) is None


def test_the_payload_cannot_be_edited_without_resigning() -> None:
    """The obvious attack: extend your own expiry."""
    issued = tokens.issue(SECRET, ttl_hours=1, now=1_000_000)
    raw_payload, _, signature = issued.partition(".")

    padding = "=" * (-len(raw_payload) % 4)
    claims = json.loads(base64.urlsafe_b64decode(raw_payload + padding))
    claims["exp"] = 9_999_999_999

    forged_payload = (
        base64.urlsafe_b64encode(
            json.dumps(claims, separators=(",", ":"), sort_keys=True).encode()
        )
        .rstrip(b"=")
        .decode()
    )
    assert tokens.verify(SECRET, f"{forged_payload}.{signature}") is None


@pytest.mark.parametrize(
    "malformed",
    [
        "",
        ".",
        "..",
        "not-a-token",
        "onlyonepart",
        "a.b",
        "!!!.???",
        "e30.",
        ".c2ln",
        "a" * 5000,
    ],
)
def test_malformed_tokens_are_rejected_without_raising(malformed) -> None:
    """Every failure is None. None of them is an exception."""
    assert tokens.verify(SECRET, malformed) is None


def test_an_empty_secret_never_verifies() -> None:
    assert tokens.verify("", tokens.issue(SECRET, 1)) is None


def test_refusing_to_sign_with_an_empty_secret() -> None:
    with pytest.raises(ValueError):
        tokens.issue("", 1)


# ══════════════════════════════════════════════════════════════════════
#  Passwords
# ══════════════════════════════════════════════════════════════════════


def test_a_password_verifies_against_its_own_hash() -> None:
    encoded = passwords.hash_password("a-password")
    assert passwords.verify_password("a-password", encoded) is True
    assert passwords.verify_password("another-password", encoded) is False


def test_hashing_is_salted() -> None:
    assert passwords.hash_password("same") != passwords.hash_password("same")


def test_a_hash_never_contains_the_password() -> None:
    assert "a-distinctive-password" not in passwords.hash_password("a-distinctive-password")


@pytest.mark.parametrize("stored", ["", "not-a-hash", "$argon2id$broken", "$2b$12$whatever"])
def test_a_malformed_stored_hash_verifies_nothing(stored) -> None:
    """An unconfigured or corrupted hash must reject, never accept."""
    assert passwords.verify_password("anything", stored) is False
    assert passwords.verify_password("", stored) is False


# ══════════════════════════════════════════════════════════════════════
#  What signing out does, and what it does not
#
#  The session token is stateless and signed, with a fourteen-day
#  default. Signing out clears the cookie and nothing else, so a token
#  copied off a machine keeps working until it expires. That is a real
#  limit of the design and was written down nowhere; these assert it, so
#  the README's statement of it stays true.
# ══════════════════════════════════════════════════════════════════════


def test_a_token_issued_before_signing_out_still_verifies() -> None:
    from conftest import TEST_PASSWORD, make_settings

    from ad_journal.main import create_app

    settings = make_settings()
    client = TestClient(create_app(settings), base_url="https://testserver")
    assert client.post("/api/auth/login", json={"password": TEST_PASSWORD}).status_code == 200

    stolen = client.cookies.get(SESSION_COOKIE_NAME)
    assert stolen

    assert client.post("/api/auth/logout").status_code == 200
    assert client.get("/api/auth/me").status_code == 401, "the cookie was not cleared"

    # The token itself is still valid, because nothing recorded that it
    # was signed out. Presenting it again works.
    client.cookies.set(SESSION_COOKIE_NAME, stolen)
    assert client.get("/api/auth/me").status_code == 200, (
        "a token survived sign-out in the verifier but not in this test -- if "
        "revocation has been added, the README bullet saying there is none "
        "needs deleting"
    )


def test_changing_the_secret_invalidates_every_session() -> None:
    """The revocation that does exist, which is the documented answer."""
    from conftest import TEST_PASSWORD, TEST_SESSION_SECRET, make_settings

    from ad_journal.main import create_app

    issued = tokens.issue(TEST_SESSION_SECRET, 1)
    assert tokens.verify(TEST_SESSION_SECRET, issued) is not None

    rotated = "r" * 64
    assert tokens.verify(rotated, issued) is None

    client = TestClient(
        create_app(make_settings(session_secret=SecretStr(rotated))),
        base_url="https://testserver",
    )
    client.cookies.set(SESSION_COOKIE_NAME, issued)
    assert client.get("/api/auth/me").status_code == 401
