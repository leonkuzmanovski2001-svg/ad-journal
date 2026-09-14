"""The second credential on the sync endpoint.

A mutation run turned `secrets.compare_digest` into `!=` and turned the
fail-closed refusal into a `return`, and nothing failed. The README says
the secret is "compared in constant time" and the sync module's
docstring explains why; neither was held up by anything.

The fail-closed branch matters more than it looks. `ALLOW_INSECURE_LOCAL=1`
deliberately permits an empty `SYNC_SECRET`, so on such a deployment
that branch is the only thing between a browser session and an
unauthenticated broker fetch.
"""

from __future__ import annotations

import ast
import inspect
import textwrap
from pathlib import Path

import pytest
from pydantic import SecretStr
from starlette.testclient import TestClient

from ad_journal.security import dependencies
from conftest import TEST_PASSWORD, TEST_SYNC_SECRET, make_settings

REPO = Path(__file__).resolve().parent.parent


# ══════════════════════════════════════════════════════════════════════
#  Constant time, asserted structurally
#
#  Timing cannot be measured reliably in a test suite -- a threshold
#  that passes on a quiet machine fails on a loaded one, and a test that
#  is quarantined for flakiness enforces nothing. Which comparison the
#  code performs is a property of the code, so that is what is checked.
# ══════════════════════════════════════════════════════════════════════


def _comparison_calls(function) -> set[str]:
    """Every dotted call name in a function's body."""
    tree = ast.parse(textwrap.dedent(inspect.getsource(function)))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            target = node.func
            parts = []
            while isinstance(target, ast.Attribute):
                parts.append(target.attr)
                target = target.value
            if isinstance(target, ast.Name):
                parts.append(target.id)
                found.add(".".join(reversed(parts)))
    return found


def test_the_comparison_is_constant_time() -> None:
    calls = _comparison_calls(dependencies.require_sync_secret)
    assert "secrets.compare_digest" in calls, (
        "the sync secret is not compared with secrets.compare_digest. A plain "
        "== returns as soon as two bytes differ, which leaks the length of "
        "the shared prefix to anyone willing to time the responses."
    )


def test_the_reader_can_tell_the_difference() -> None:
    """The negative control: the reader above is not matching anything."""

    def leaky(a, b):
        return a == b

    def careful(a, b):
        import secrets

        return secrets.compare_digest(a, b)

    assert "secrets.compare_digest" not in _comparison_calls(leaky)
    assert "secrets.compare_digest" in _comparison_calls(careful)


def test_the_session_guard_is_not_compared_that_way_by_accident() -> None:
    """And that the session guard has its own verification path."""
    calls = _comparison_calls(dependencies.require_session)
    assert "tokens.verify" in calls


# ══════════════════════════════════════════════════════════════════════
#  Fail closed
# ══════════════════════════════════════════════════════════════════════


def _client(**overrides) -> TestClient:
    from ad_journal.main import create_app

    app = create_app(make_settings(**overrides))
    client = TestClient(app, base_url="https://testserver")
    assert client.post("/api/auth/login", json={"password": TEST_PASSWORD}).status_code == 200
    return client


def test_an_unconfigured_sync_secret_refuses_rather_than_opens() -> None:
    """ALLOW_INSECURE_LOCAL permits an empty secret. It must not permit a sync.

    A signed-in session plus no configured secret is exactly the state
    this branch exists for, and turning it into a `return` let that
    session trigger a broker fetch.
    """
    client = _client(allow_insecure_local=True, sync_secret=SecretStr(""))
    response = client.post("/api/sync/flex")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "sync_not_configured"


def test_an_unconfigured_secret_refuses_even_when_a_header_is_sent() -> None:
    """Presenting any value must not satisfy a comparison against nothing."""
    client = _client(allow_insecure_local=True, sync_secret=SecretStr(""))
    for presented in ("", "anything", TEST_SYNC_SECRET):
        response = client.post(
            "/api/sync/flex", headers={"X-Sync-Secret": presented}
        )
        assert response.status_code == 503, presented


# ══════════════════════════════════════════════════════════════════════
#  What a hostile header can and cannot do
# ══════════════════════════════════════════════════════════════════════


def test_a_non_ascii_header_is_refused_not_a_server_error(api) -> None:
    """`compare_digest` raises TypeError on a str with a byte above 0x7F.

    Starlette decodes headers as latin-1, so one such byte reached the
    comparison as a non-ASCII str and came back as an unhandled 500 --
    a response that is distinguishable from a wrong secret, on the
    comparison whose entire purpose is to be indistinguishable.
    """
    # Sent as raw bytes: this is a byte a client can put on the wire,
    # and the question is what the server does when it arrives.
    response = api.post(
        "/api/sync/flex",
        headers={b"X-Sync-Secret": bytes([0xFF]) + b"not-the-secret"},
    )
    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "bad_sync_secret"


def test_a_wrong_secret_of_the_right_length_is_refused(api) -> None:
    wrong = "z" * len(TEST_SYNC_SECRET)
    response = api.post("/api/sync/flex", headers={"X-Sync-Secret": wrong})
    assert response.status_code == 403


def test_a_prefix_of_the_secret_is_refused(api) -> None:
    response = api.post(
        "/api/sync/flex", headers={"X-Sync-Secret": TEST_SYNC_SECRET[:-1]}
    )
    assert response.status_code == 403


def test_a_missing_header_is_refused(api) -> None:
    assert api.post("/api/sync/flex").status_code == 403
