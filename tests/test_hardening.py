"""Hardening that nothing else was watching.

An audit ran fourteen mutations against this application. Two survived
with no test failing: removing all three security response headers, and
replacing the configured CORS origin list with a wildcard directly in
the application factory, bypassing the validation that rejects one.

Both are one-line changes, both are invisible in behaviour, and neither
had a test. These are those tests, plus the body-size ceiling and the
redaction of statements from logs -- the other two findings whose
absence nothing would have reported.
"""

from __future__ import annotations

import io
import json
import logging

import pytest
import sqlalchemy
from starlette.testclient import TestClient

from ad_journal.api.limits import MAX_BODY_BYTES
from ad_journal.errors import RedactSQL, handle_unexpected_error, redact_sql_from
from ad_journal.main import create_app
from pydantic import SecretStr

from conftest import TEST_PASSWORD, TEST_PASSWORD_HASH, make_settings

EXPECTED_HEADERS = {
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "no-referrer",
}


@pytest.fixture
def client(settings) -> TestClient:
    return TestClient(create_app(settings), base_url="https://testserver")


# ══════════════════════════════════════════════════════════════════════
#  Security response headers
# ══════════════════════════════════════════════════════════════════════


@pytest.mark.parametrize("header,value", sorted(EXPECTED_HEADERS.items()))
def test_security_headers_are_present(client, header, value) -> None:
    response = client.get("/healthz")
    assert response.headers.get(header) == value, (
        f"{header} is missing or wrong. Removing these was one of two "
        f"mutations that no test noticed."
    )


@pytest.mark.parametrize("path", ["/healthz", "/api/auth/me", "/api/playbooks"])
def test_security_headers_are_on_every_response(client, path) -> None:
    """Including the unauthenticated ones and the failures."""
    response = client.get(path)
    for header, value in EXPECTED_HEADERS.items():
        assert response.headers.get(header) == value, f"{path} is missing {header}"


def test_security_headers_survive_an_error_response(client) -> None:
    response = client.get("/api/playbooks/99999")
    # Unauthenticated, so this is a 401 rather than a 404. Either way it
    # is an error response, which is the point.
    assert response.status_code == 401
    for header, value in EXPECTED_HEADERS.items():
        assert response.headers.get(header) == value


# ══════════════════════════════════════════════════════════════════════
#  CORS
# ══════════════════════════════════════════════════════════════════════


def _cors_options(app) -> dict:
    for middleware in app.user_middleware:
        name = getattr(middleware.cls, "__name__", "")
        if name == "CORSMiddleware":
            return dict(middleware.kwargs)
    raise AssertionError("no CORS middleware is installed")


def test_cors_uses_the_configured_origins(settings) -> None:
    """The application must serve the list it was configured with.

    Configuration validation rejects a wildcard, but a wildcard written
    directly into the factory never passes through validation. This
    inspects what the middleware actually received.
    """
    app = create_app(settings)
    options = _cors_options(app)
    assert options["allow_origins"] == settings.cors_origins
    assert options["allow_origins"] == ["https://journal.example"]


def test_cors_never_allows_a_wildcard_origin(settings) -> None:
    app = create_app(settings)
    options = _cors_options(app)
    assert "*" not in options["allow_origins"], (
        "a wildcard origin with credentials is rejected by every browser "
        "and would silently break authentication"
    )
    assert options["allow_credentials"] is True


def test_a_foreign_origin_is_not_reflected(client) -> None:
    response = client.get(
        "/healthz", headers={"Origin": "https://evil.example"}
    )
    allowed = response.headers.get("access-control-allow-origin")
    assert allowed != "https://evil.example"
    assert allowed != "*"


def test_the_configured_origin_is_allowed(client) -> None:
    """The negative control: CORS is not refusing everything."""
    response = client.get(
        "/healthz", headers={"Origin": "https://journal.example"}
    )
    assert response.headers.get("access-control-allow-origin") == (
        "https://journal.example"
    )


# ══════════════════════════════════════════════════════════════════════
#  Request body ceiling
# ══════════════════════════════════════════════════════════════════════


def test_an_oversized_login_body_is_refused_before_parsing(client) -> None:
    """Unauthenticated, and the largest thing an anonymous caller can send.

    A body of this size previously reached the JSON parser and a
    multiple of it reached the process's memory. The rate limiter never
    fired, because a body that fails validation never reaches the login
    handler.
    """
    payload = json.dumps({"password": "x" * (MAX_BODY_BYTES + 10_000)})
    response = client.post(
        "/api/auth/login",
        content=payload,
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "request_too_large"


def test_an_oversized_body_is_refused_on_an_authenticated_route(client) -> None:
    client.post("/api/auth/login", json={"password": TEST_PASSWORD})
    response = client.post(
        "/api/playbooks",
        content=json.dumps({"name": "x" * (MAX_BODY_BYTES + 10_000)}),
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 413


def test_a_lying_content_length_is_refused(client) -> None:
    """A declared length far larger than the body is refused on the header.

    This exercises the header branch, not the running count -- it sends
    two bytes. It was docstringed as though it covered the counter,
    which is how the counter came to be the half nothing tested. The
    chunked test further down is the one that streams.
    """
    response = client.post(
        "/api/auth/login",
        content=b"{}",
        headers={
            "Content-Type": "application/json",
            "Content-Length": str(MAX_BODY_BYTES * 10),
        },
    )
    assert response.status_code == 413


def test_an_ordinary_body_still_works(client) -> None:
    """The negative control: the ceiling is not refusing everything."""
    response = client.post("/api/auth/login", json={"password": TEST_PASSWORD})
    assert response.status_code == 200


def test_the_ceiling_admits_a_realistic_playbook(api) -> None:
    """A database-backed write, so the ceiling is not the only thing it
    has to get past."""
    response = api.post(
        "/api/playbooks",
        json={"name": "A setup", "entry_criteria": "condition\n" * 300},
    )
    assert response.status_code == 201


# ══════════════════════════════════════════════════════════════════════
#  Statements and bound parameters never reach a log
# ══════════════════════════════════════════════════════════════════════

SAMPLE = (
    "(sqlite3.IntegrityError) UNIQUE constraint failed: intents.id\n"
    "[SQL: INSERT INTO intents (symbol, thesis) VALUES (?, ?)]\n"
    "[parameters: ('ZZALFA', 'A private thesis that must not reach a log')]"
)


def test_statements_and_parameters_are_redacted() -> None:
    cleaned = redact_sql_from(SAMPLE)
    assert "private thesis" not in cleaned
    assert "INSERT INTO" not in cleaned
    assert "ZZALFA" not in cleaned
    # The useful part survives.
    assert "IntegrityError" in cleaned
    assert "UNIQUE constraint failed" in cleaned


def test_the_filter_redacts_a_log_record() -> None:
    record = logging.LogRecord(
        name="ad_journal", level=logging.ERROR, pathname=__file__, lineno=1,
        msg=SAMPLE, args=(), exc_info=None,
    )
    assert RedactSQL().filter(record) is True
    assert "private thesis" not in record.getMessage()


def test_the_filter_leaves_ordinary_messages_alone() -> None:
    """The negative control: it is not blanking every log line."""
    record = logging.LogRecord(
        name="ad_journal", level=logging.INFO, pathname=__file__, lineno=1,
        msg="sync finished: 4 executions, 1 intent sealed", args=(), exc_info=None,
    )
    RedactSQL().filter(record)
    assert record.getMessage() == "sync finished: 4 executions, 1 intent sealed"


def test_the_application_attaches_the_filter(settings) -> None:
    create_app(settings)
    handlers = logging.getLogger().handlers
    assert handlers, "no logging handlers are configured"
    assert any(
        any(isinstance(f, RedactSQL) for f in handler.filters)
        for handler in handlers
    ), "the redaction filter is not attached to any handler"


def test_stack_info_is_redacted() -> None:
    record = logging.LogRecord(
        name="ad_journal", level=logging.ERROR, pathname=__file__, lineno=1,
        msg="stack", args=(), exc_info=None,
    )
    record.stack_info = SAMPLE
    RedactSQL().filter(record)
    assert "private thesis" not in record.stack_info


# ══════════════════════════════════════════════════════════════════════
#  The redaction section moved out
# ══════════════════════════════════════════════════════════════════════
#
# It built a real engine, provoked a real integrity error and
# asserted on what a handler writes -- a redaction test, on SQLite
# only, in a module whose dialect-coverage entry said the dialect
# does not matter. It does: that is the shape of the leak round five
# was about.
#
# It is tests/test_redaction_on_both_dialects.py now, parametrised.
# Rewriting the reason here to be accurate would have left the test
# single-dialect, which is the thing worth fixing.

# ══════════════════════════════════════════════════════════════════════
#  The half of the ceiling that Content-Length cannot do
#
#  A mutation run removed the running byte count and every test still
#  passed: they all send a `Content-Length`, so the header check alone
#  answered each one. A request with no declared length is exactly the
#  case the counter exists for.
# ══════════════════════════════════════════════════════════════════════


def test_a_chunked_body_with_no_declared_length_is_refused(client) -> None:
    def oversized():
        # Sent in pieces, so nothing tells the server the total in
        # advance. Refused once the count passes the ceiling, not after
        # the whole thing has arrived.
        chunk = b"x" * 32_768
        for _ in range((MAX_BODY_BYTES // len(chunk)) + 4):
            yield chunk

    response = client.post(
        "/api/auth/login",
        content=oversized(),
        headers={"Content-Type": "application/json"},
    )
    assert "content-length" not in {k.lower() for k in response.request.headers}, (
        "the client declared a length, so this is not testing the counter"
    )
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "request_too_large"


def test_a_chunked_body_under_the_ceiling_still_works(client) -> None:
    """The negative control: chunked requests are not simply refused."""
    def small():
        yield json.dumps({"password": TEST_PASSWORD}).encode()

    response = client.post(
        "/api/auth/login",
        content=small(),
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 200


def test_the_ceiling_is_pinned_to_a_sane_size() -> None:
    """The number itself, not a multiple of it.

    Every other test here builds its payload from `MAX_BODY_BYTES`, so
    raising the constant raises the payload with it and nothing
    notices. An audit measured a 128 MiB body reaching roughly 640 MiB
    of process memory; widening this back to that is a one-line change
    that has to be visible.
    """
    assert 64 * 1024 <= MAX_BODY_BYTES <= 1024 * 1024, (
        f"the request body ceiling is {MAX_BODY_BYTES} bytes. Changing it "
        f"should be a deliberate edit to this test as well."
    )


# ══════════════════════════════════════════════════════════════════════
#  Where the body ceiling actually sits
#
#  Its docstring said "outermost: added last, so it wraps everything
#  else". It was added first, and `add_middleware` inserts at the front
#  of the list, which is the outside of the stack -- so it was
#  innermost, and the comment told the next maintainer the opposite of
#  where a security control was. No live consequence, because neither
#  middleware outside it read the body. That is the kind of comment
#  someone adds a body-reading logging middleware on top of.
# ══════════════════════════════════════════════════════════════════════


def _stack(app) -> list[str]:
    """Middleware names, outermost first."""
    return [
        getattr(m.cls, "__name__", repr(m.cls)) or repr(m.cls)
        for m in app.user_middleware
    ]


def test_the_body_ceiling_is_the_outermost_middleware(settings) -> None:
    app = create_app(settings)
    order = _stack(app)
    assert order, "no middleware is installed at all"
    assert order[0] == "BodySizeLimitMiddleware", (
        f"the body ceiling is not outermost. Order, outermost first: {order}"
    )


def test_the_rest_of_the_stack_is_still_there(settings) -> None:
    """The negative control: nothing was reordered away."""
    order = _stack(create_app(settings))
    assert "CORSMiddleware" in order
    assert len(order) >= 3


def test_the_refusal_carries_the_security_headers(client) -> None:
    """413 comes from outside the middleware that adds them.

    Moving the ceiling outermost put its response beyond the reach of
    the header middleware, so it has to add them itself. Otherwise the
    one response an unauthenticated caller can most easily provoke is
    the one with no headers on it.
    """
    payload = json.dumps({"password": "x" * (MAX_BODY_BYTES + 10_000)})
    response = client.post(
        "/api/auth/login",
        content=payload,
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 413
    for header, value in EXPECTED_HEADERS.items():
        assert response.headers.get(header) == value, f"413 is missing {header}"


# ══════════════════════════════════════════════════════════════════════
#  Content-Security-Policy
# ══════════════════════════════════════════════════════════════════════


def test_a_content_security_policy_is_sent(client) -> None:
    policy = client.get("/healthz").headers.get("content-security-policy")
    assert policy, "no Content-Security-Policy header"
    assert "default-src 'self'" in policy
    assert "frame-ancestors 'none'" in policy
    assert "object-src 'none'" in policy


def test_the_policy_does_not_allow_inline_script(client) -> None:
    """Inline styles yes -- the themes are a runtime <style> element.
    Inline scripts no, which is the half that matters for injected
    markup."""
    policy = client.get("/healthz").headers["content-security-policy"]
    script = [d for d in policy.split(";") if d.strip().startswith("script-src")]
    assert script, "the policy names no script-src"
    assert "unsafe-inline" not in script[0]
    assert "unsafe-eval" not in script[0]


# ══════════════════════════════════════════════════════════════════════
#  The policy, directive by directive
#
#  Both tests above read the header back and look for two substrings, so
#  three directives could be widened to `*` with a green suite. Each one
#  is pinned here, and the interface's own needs are tested in
#  tests/test_frontend_assets.py rather than asserted in prose.
# ══════════════════════════════════════════════════════════════════════

EXPECTED_POLICY = {
    "default-src": "'self'",
    "script-src": "'self'",
    "style-src": "'self' 'unsafe-inline'",
    "img-src": "'self' data:",
    "font-src": "'self'",
    "connect-src": "'self'",
    "object-src": "'none'",
    "base-uri": "'self'",
    "form-action": "'self'",
    "frame-ancestors": "'none'",
}


def _policy(client) -> dict[str, str]:
    header = client.get("/healthz").headers.get("content-security-policy", "")
    parsed = {}
    for directive in header.split(";"):
        directive = directive.strip()
        if not directive:
            continue
        name, _, value = directive.partition(" ")
        parsed[name] = value.strip()
    return parsed


def test_the_policy_names_every_directive_we_expect(client) -> None:
    parsed = _policy(client)
    assert parsed, "the policy header is empty or missing"
    missing = sorted(set(EXPECTED_POLICY) - set(parsed))
    assert not missing, f"the policy leaves these unset, so they fall back: {missing}"


@pytest.mark.parametrize("directive,value", sorted(EXPECTED_POLICY.items()))
def test_each_directive_is_exactly_what_it_should_be(client, directive, value) -> None:
    """Pinned, so widening one is an edit to this list and not a quiet one."""
    assert _policy(client)[directive] == value


def test_no_directive_is_a_wildcard(client) -> None:
    offenders = {
        name: value
        for name, value in _policy(client).items()
        if "*" in value or "unsafe-eval" in value
    }
    # `style-src` carries 'unsafe-inline' deliberately: the five themes
    # are a <style> element built at runtime. Nothing else may.
    assert offenders == {}, offenders
    inline = [
        name
        for name, value in _policy(client).items()
        if "unsafe-inline" in value and name != "style-src"
    ]
    assert inline == [], f"these allow inline content: {inline}"


def test_the_policy_reader_can_see_a_widened_directive() -> None:
    """The negative control for the three tests above."""
    header = "default-src 'self'; script-src *; object-src 'none'"
    parsed = {}
    for directive in header.split(";"):
        name, _, value = directive.strip().partition(" ")
        parsed[name] = value.strip()
    assert parsed["script-src"] == "*"
    assert parsed != {k: v for k, v in EXPECTED_POLICY.items() if k in parsed}


# ══════════════════════════════════════════════════════════════════════
#  CORS, as shipped
#
#  Every CORS test built settings with an explicit origin, so the value
#  an operator actually gets from `.env.example` was exercised by
#  nothing -- and it is a credentialed origin, which is the combination
#  that has to be right.
# ══════════════════════════════════════════════════════════════════════


@pytest.fixture
def shipped_data_root(monkeypatch):
    """The repository's own data/ as the confinement root, as shipped.
    The suite points it at a temporary directory, which the shipped
    `./data/...` defaults are rightly outside of. These tests validate
    and build the app; they write nothing there."""
    import ad_journal.config as config

    monkeypatch.setattr(config, "DATA_ROOT", config.REPO_ROOT / "data")


def test_the_shipped_default_origin_is_a_single_explicit_loopback_origin() -> None:
    from ad_journal.config import Settings

    shipped = Settings(
        _env_file=None,
        session_secret=SecretStr("s" * 64),
        app_password_hash=SecretStr(TEST_PASSWORD_HASH),
        sync_secret=SecretStr("y" * 64),
    )
    origins = shipped.cors_origins
    assert len(origins) == 1, f"the default names {len(origins)} origins: {origins}"
    assert origins[0].startswith("http://localhost:"), origins
    assert "*" not in origins


def test_the_shipped_default_is_accepted_by_validation_and_by_the_app(shipped_data_root) -> None:
    from ad_journal.config import Settings, validate

    shipped = Settings(
        _env_file=None,
        session_secret=SecretStr("s" * 64),
        app_password_hash=SecretStr(TEST_PASSWORD_HASH),
        sync_secret=SecretStr("y" * 64),
    )
    validate(shipped)
    app = create_app(shipped)
    options = _cors_options(app)
    assert options["allow_origins"] == shipped.cors_origins
    assert options["allow_credentials"] is True


def test_the_shipped_default_origin_is_reflected_and_others_are_not(shipped_data_root) -> None:
    """Behaviour, not configuration: the header a browser would receive."""
    from ad_journal.config import Settings

    shipped = Settings(
        _env_file=None,
        session_secret=SecretStr("s" * 64),
        app_password_hash=SecretStr(TEST_PASSWORD_HASH),
        sync_secret=SecretStr("y" * 64),
    )
    client = TestClient(create_app(shipped), base_url="https://testserver")
    allowed = shipped.cors_origins[0]

    good = client.get("/healthz", headers={"Origin": allowed})
    assert good.headers.get("access-control-allow-origin") == allowed
    assert good.headers.get("access-control-allow-credentials") == "true"

    bad = client.get("/healthz", headers={"Origin": "https://evil.example"})
    assert bad.headers.get("access-control-allow-origin") is None
