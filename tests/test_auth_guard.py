"""Auth is on by default, and the application proves it at startup."""

from __future__ import annotations

import pytest
from fastapi import APIRouter, FastAPI
from starlette.testclient import TestClient

from ad_journal.api.guard import (
    PUBLIC_ROUTES,
    STATIC_CATCH_ALL_PATH,
    GuardedRouter,
    audit_routes,
    auditable_routes,
    docs_routes,
    route_is_guarded,
    stale_public_entries,
    unguarded_routes,
)
from ad_journal.config import ConfigurationError
from ad_journal.main import create_app
from ad_journal.security import tokens
from ad_journal.security.dependencies import SESSION_COOKIE_NAME
from ad_journal.security.ratelimit import login_limiter
from conftest import TEST_PASSWORD, TEST_SESSION_SECRET, make_settings


@pytest.fixture(autouse=True)
def _clear_rate_limiter():
    login_limiter._hits.clear()
    yield
    login_limiter._hits.clear()


@pytest.fixture
def app(settings) -> FastAPI:
    return create_app(settings)


@pytest.fixture
def client(app) -> TestClient:
    # https, because the session cookie is marked Secure and a client
    # will not return a Secure cookie over a plain connection. Using
    # http here would make every authenticated test fail for a reason
    # that has nothing to do with what it is testing.
    return TestClient(app, base_url="https://testserver")


# ══════════════════════════════════════════════════════════════════════
#  The audit
# ══════════════════════════════════════════════════════════════════════


def test_no_route_is_unintentionally_unauthenticated(app) -> None:
    assert unguarded_routes(app) == []


def test_no_public_route_entry_is_stale(app) -> None:
    assert stale_public_entries(app) == []


def test_the_opt_out_list_is_exactly_what_we_expect() -> None:
    """Pinned deliberately.

    Widening this list should require editing this test, so that adding
    an unauthenticated route is a visible decision in a diff rather than
    a one-line addition to a set.
    """
    assert PUBLIC_ROUTES == frozenset(
        {("GET", "/healthz"), ("POST", "/api/auth/login")}
    )


def test_health_is_the_only_unauthenticated_route_that_reads_anything() -> None:
    readers = {pair for pair in PUBLIC_ROUTES if pair[0] == "GET"}
    assert readers == {("GET", "/healthz")}


def test_an_unguarded_router_stops_the_application_from_starting(settings) -> None:
    """The audit is the enforcement, not the base class."""
    app = create_app(settings)

    leaky = APIRouter()

    @leaky.get("/api/trades")
    async def list_trades() -> dict[str, str]:
        return {"oops": "this would have been public"}

    app.include_router(leaky)

    assert unguarded_routes(app) == [("GET", "/api/trades")]
    with pytest.raises(ConfigurationError) as caught:
        audit_routes(app)
    assert "/api/trades" in str(caught.value)
    assert "PUBLIC_ROUTES" in str(caught.value)


def test_a_guarded_router_passes_the_audit(settings) -> None:
    app = create_app(settings)

    safe = GuardedRouter()

    @safe.get("/api/trades")
    async def list_trades() -> dict[str, str]:
        return {"ok": "guarded"}

    app.include_router(safe)
    assert unguarded_routes(app) == []
    audit_routes(app)


def test_a_stale_opt_out_entry_stops_the_application(settings, monkeypatch) -> None:
    import ad_journal.api.guard as guard

    monkeypatch.setattr(
        guard,
        "PUBLIC_ROUTES",
        frozenset({("GET", "/healthz"), ("POST", "/api/auth/login"), ("GET", "/api/gone")}),
    )
    # create_app runs the audit itself, so a stale entry stops the
    # application from being constructed at all.
    with pytest.raises(ConfigurationError) as caught:
        create_app(settings)
    assert "/api/gone" in str(caught.value)
    assert "stale" in str(caught.value).lower()


# ══════════════════════════════════════════════════════════════════════
#  Behaviour over HTTP
# ══════════════════════════════════════════════════════════════════════


def test_health_needs_no_session(client) -> None:
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_health_reports_nothing_but_liveness(client) -> None:
    """No version, no configuration, no database state."""
    assert set(client.get("/healthz").json()) == {"status"}


def test_a_guarded_route_rejects_a_missing_cookie(client) -> None:
    response = client.get("/api/auth/me")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "not_authenticated"


def test_a_guarded_route_rejects_a_tampered_cookie(client) -> None:
    good = tokens.issue(TEST_SESSION_SECRET, 1)
    payload, _, signature = good.partition(".")
    forged = f"{payload}.{'A' * len(signature)}"
    client.cookies.set(SESSION_COOKIE_NAME, forged)
    assert client.get("/api/auth/me").status_code == 401


def test_a_guarded_route_rejects_a_cookie_signed_with_another_secret(client) -> None:
    client.cookies.set(SESSION_COOKIE_NAME, tokens.issue("d" * 64, 1))
    assert client.get("/api/auth/me").status_code == 401


def test_login_with_the_wrong_password_is_rejected(client) -> None:
    response = client.post("/api/auth/login", json={"password": "not-the-password"})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "bad_credentials"
    assert SESSION_COOKIE_NAME not in response.cookies


def test_login_succeeds_and_the_session_then_works(client) -> None:
    response = client.post("/api/auth/login", json={"password": TEST_PASSWORD})
    assert response.status_code == 200
    assert response.json()["authenticated"] is True

    me = client.get("/api/auth/me")
    assert me.status_code == 200
    assert me.json()["authenticated"] is True


def test_the_session_cookie_is_httponly_lax_and_secure(client) -> None:
    response = client.post("/api/auth/login", json={"password": TEST_PASSWORD})
    header = response.headers["set-cookie"].lower()
    assert "httponly" in header
    assert "samesite=lax" in header
    assert "secure" in header


def test_allow_insecure_local_drops_the_secure_flag() -> None:
    """One switch governs the secret rule and the cookie flag together."""
    app = create_app(make_settings(allow_insecure_local=True))
    # Plain http on purpose: this is the configuration where that is
    # allowed, and the cookie must come back anyway.
    client = TestClient(app, base_url="http://testserver")
    response = client.post("/api/auth/login", json={"password": TEST_PASSWORD})
    assert response.status_code == 200
    assert "secure" not in response.headers["set-cookie"].lower()
    assert client.get("/api/auth/me").status_code == 200


def test_logout_clears_the_cookie(client) -> None:
    client.post("/api/auth/login", json={"password": TEST_PASSWORD})
    response = client.post("/api/auth/logout")
    assert response.status_code == 200
    assert client.get("/api/auth/me").status_code == 401


def test_repeated_failures_are_rate_limited(client) -> None:
    codes = [
        client.post("/api/auth/login", json={"password": f"wrong-{i}"}).status_code
        for i in range(12)
    ]
    assert 429 in codes
    assert codes[-1] == 429


def test_a_successful_login_clears_the_failure_count(client) -> None:
    for i in range(4):
        client.post("/api/auth/login", json={"password": f"wrong-{i}"})
    assert client.post("/api/auth/login", json={"password": TEST_PASSWORD}).status_code == 200
    for i in range(6):
        assert (
            client.post("/api/auth/login", json={"password": f"wrong-again-{i}"}).status_code
            == 401
        )


# ══════════════════════════════════════════════════════════════════════
#  Docs
# ══════════════════════════════════════════════════════════════════════


def test_docs_are_absent_in_production(client) -> None:
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404, path


def test_docs_stay_absent_when_secrets_are_missing() -> None:
    app = create_app(
        make_settings(
            app_env="production",
            allow_insecure_local=True,
            session_secret=__import__("pydantic").SecretStr(""),
            app_password_hash=__import__("pydantic").SecretStr(""),
            sync_secret=__import__("pydantic").SecretStr(""),
        )
    )
    client = TestClient(app, base_url="https://testserver")
    for path in ("/docs", "/openapi.json"):
        assert client.get(path).status_code == 404, path


# ══════════════════════════════════════════════════════════════════════
#  Errors never carry exception text
# ══════════════════════════════════════════════════════════════════════


def test_an_unexpected_error_returns_no_exception_text(settings) -> None:
    app = create_app(settings)

    boom = GuardedRouter()

    @boom.get("/api/boom")
    async def explode() -> None:
        raise RuntimeError("connection string postgres://u:hunter2@host/db failed")

    app.include_router(boom)
    client = TestClient(app, base_url="https://testserver", raise_server_exceptions=False)
    client.post("/api/auth/login", json={"password": TEST_PASSWORD})

    response = client.get("/api/boom")
    assert response.status_code == 500
    body = response.text
    assert "hunter2" not in body
    assert "postgres://" not in body
    assert "RuntimeError" not in body
    assert response.json()["error"]["code"] == "internal_error"


# ══════════════════════════════════════════════════════════════════════
#  The application must serve the configuration it validated
# ══════════════════════════════════════════════════════════════════════


def test_the_dependency_resolves_the_very_same_settings_object(settings) -> None:
    """Identity through a real request, not equality at startup.

    The original bug here resolved settings from the process
    environment at request time, so the application validated one
    object and served another. Equality would not have caught it: the
    two objects were equal on a correctly configured machine and
    diverged only where it mattered.
    """
    from fastapi import Depends

    from ad_journal.config import Settings
    from ad_journal.security.dependencies import settings_dependency

    app = create_app(settings)
    probe = GuardedRouter()

    @probe.get("/api/probe")
    async def probe_route(
        resolved: Settings = Depends(settings_dependency),
    ) -> dict[str, bool]:
        return {"is_same_object": resolved is settings}

    app.include_router(probe)
    audit_routes(app)

    client = TestClient(app, base_url="https://testserver")
    client.post("/api/auth/login", json={"password": TEST_PASSWORD})
    assert client.get("/api/probe").json() == {"is_same_object": True}


def test_startup_refuses_when_the_app_is_bound_to_another_settings_object(
    settings, monkeypatch
) -> None:
    import ad_journal.main as main_module

    original_build = main_module._build_app

    def rebind(s):
        app = original_build(s)
        app.state.settings = make_settings()  # equal in shape, a different object
        return app

    monkeypatch.setattr(main_module, "_build_app", rebind)
    with pytest.raises(ConfigurationError) as caught:
        main_module.create_app(settings)
    assert "different Settings object" in str(caught.value)


# ══════════════════════════════════════════════════════════════════════
#  The application that actually ships: one with a frontend on it
#
#  Every audit test above builds an application whose STATIC_ROOT does
#  not exist, so the catch-all is never registered and the branch that
#  handles it is never taken. The deployed application always has it.
#
#  The catch-all used to be recognised by its path string, which meant
#  anything registered at that path was waved through -- an
#  unauthenticated route named `/{requested_path:path}` was enough. It
#  is now recognised by identity, and identity was tested by nothing.
# ══════════════════════════════════════════════════════════════════════


@pytest.fixture
def bundle(tmp_path):
    """A built frontend, so the static catch-all is really registered."""
    root = tmp_path / "dist"
    root.mkdir()
    (root / "index.html").write_text("<!doctype html><title>app</title>", encoding="utf-8")
    return root


def test_an_application_with_a_frontend_passes_the_audit(settings, bundle) -> None:
    app = create_app(make_settings(static_root=str(bundle)))
    assert unguarded_routes(app) == []
    audit_routes(app)


def test_the_static_route_is_recorded_by_identity(settings, bundle) -> None:
    app = create_app(make_settings(static_root=str(bundle)))
    recorded = getattr(app.state, "static_route", None)
    assert recorded is not None, (
        "the catch-all was registered but not recorded, so the audit can only "
        "recognise it by its path string"
    )
    assert recorded.path == STATIC_CATCH_ALL_PATH
    assert recorded in auditable_routes(app)


def test_a_missing_bundle_records_no_static_route(settings) -> None:
    """The negative control: the attribute is not simply always set."""
    app = create_app(make_settings(static_root=str("./does-not-exist")))
    assert getattr(app.state, "static_route", None) is None
    assert not [r for r in auditable_routes(app) if r.path == STATIC_CATCH_ALL_PATH]


def test_a_second_route_at_the_catch_all_path_is_not_waved_through(
    settings, bundle
) -> None:
    """The mutation the identity check exists to stop.

    An unauthenticated route registered at the same path as the static
    catch-all passed the audit for as long as the audit compared path
    strings. A path is a name a caller can also choose.
    """
    app = create_app(make_settings(static_root=str(bundle)))

    impostor = APIRouter()

    @impostor.post(STATIC_CATCH_ALL_PATH)
    async def anything(requested_path: str) -> dict[str, str]:
        return {"oops": "unauthenticated, and named after the catch-all"}

    app.include_router(impostor)

    assert ("POST", STATIC_CATCH_ALL_PATH) in unguarded_routes(app)
    with pytest.raises(ConfigurationError):
        audit_routes(app)


def test_the_real_catch_all_is_still_exempt_alongside_it(settings, bundle) -> None:
    """And the exemption still applies to the route it was written for.

    Without this, refusing the impostor could equally have been the
    audit refusing the catch-all itself, which would stop the
    application from ever starting with a frontend.
    """
    app = create_app(make_settings(static_root=str(bundle)))
    offenders = unguarded_routes(app)
    assert ("GET", STATIC_CATCH_ALL_PATH) not in offenders


def test_startup_refuses_if_documentation_is_mounted_while_disabled(settings) -> None:
    """The second half of the docs defence, which nothing was testing.

    `docs_enabled` decides whether FastAPI mounts them, and a test
    asserts that. Nothing asserted the other half: that an application
    which somehow has them mounted anyway -- a hand-built factory, a
    later edit, an argument passed by an embedder -- refuses to start
    rather than serving the whole API surface unauthenticated.
    """
    app = create_app(settings)
    assert not docs_routes(app)

    exposed = APIRouter()

    @exposed.get("/openapi.json", include_in_schema=False)
    async def schema() -> dict[str, str]:
        return {"openapi": "3.1.0"}

    app.include_router(exposed)
    assert docs_routes(app) == [("GET", "/openapi.json")]

    with pytest.raises(ConfigurationError) as caught:
        audit_routes(app)
    assert "documentation" in str(caught.value).lower()
    assert "APP_ENV" in str(caught.value)


def test_the_same_application_starts_when_documentation_is_asked_for() -> None:
    """The negative control: it is the mismatch that is refused, not the routes."""
    app = create_app(make_settings(app_env="development"))
    assert docs_routes(app), "development mounted no documentation at all"
    audit_routes(app)


def test_the_route_walker_sees_the_documentation_routes() -> None:
    """The walker was structurally blind to them once already.

    Documentation routes carry no dependency tree, and the first version
    of the walker required one, so it reported "unguarded: none" while
    three unauthenticated routes published every path and schema.
    """
    production = create_app(make_settings())
    development = create_app(make_settings(app_env="development"))
    assert len(auditable_routes(development)) > len(auditable_routes(production))


# ══════════════════════════════════════════════════════════════════════
#  Two guards that a mutation run walked straight past
#
#  `route_is_guarded` returns False for a route with no dependency tree,
#  and the audit refuses to run if it found fewer routes than there are
#  exemptions. Flipping either one changed nothing that any test looked
#  at: the first because every route in this application has a
#  dependency tree, and the second because nothing ever made the walker
#  come back empty.
#
#  Both are there for the case that is not this application as it stands
#  today, which is exactly the case a test has to construct.
# ══════════════════════════════════════════════════════════════════════


def test_a_route_with_no_dependency_tree_is_reported_as_unguarded(settings) -> None:
    """A plain Starlette route, which is what FastAPI's own docs routes are.

    Nothing can have been attached to a route that has no dependency
    tree, so "no tree" must read as unauthenticated. Reading it as
    authenticated is a one-word change and was invisible.
    """
    from starlette.routing import Route

    app = create_app(settings)

    async def raw(request):  # pragma: no cover - never called
        from starlette.responses import JSONResponse

        return JSONResponse({"oops": "no session was required"})

    plain = Route("/api/raw", raw, methods=["GET"])
    assert not hasattr(plain, "dependant")
    app.router.routes.append(plain)

    assert plain in auditable_routes(app), "the walker cannot see a plain route"
    assert route_is_guarded(plain) is False
    assert ("GET", "/api/raw") in unguarded_routes(app)
    with pytest.raises(ConfigurationError):
        audit_routes(app)


def test_a_route_with_the_session_dependency_is_still_recognised(settings) -> None:
    """The negative control: it is not calling everything unguarded."""
    app = create_app(settings)
    guarded = [r for r in auditable_routes(app) if r.path == "/api/intents"]
    assert guarded, "no /api/intents route was found"
    assert all(route_is_guarded(route) for route in guarded)


def test_the_audit_refuses_when_the_walker_finds_nothing(settings, monkeypatch) -> None:
    """The floor, which nothing was exercising.

    An audit over an empty list approves every route in the application.
    That has happened here once already, when a FastAPI upgrade changed
    what `app.routes` contains.
    """
    import ad_journal.api.guard as guard

    app = create_app(settings)
    monkeypatch.setattr(guard, "auditable_routes", lambda _app: [])

    with pytest.raises(ConfigurationError) as caught:
        guard.audit_routes(app)
    message = str(caught.value)
    assert "0 route" in message
    assert "not proving anything" in message


def test_the_rate_limiter_uses_a_single_key() -> None:
    """One password, one user, one counter.

    Keying on `request.client.host` read as per-caller fairness and was
    not: the documented deployment is behind a reverse proxy and the
    container does not pass `--proxy-headers`, so every request already
    presented the same address. It also grew the dictionary by one entry
    per address it was told about.
    """
    from starlette.requests import Request

    from ad_journal.api.routes.auth import LOGIN_LIMIT_KEY, _client_key

    def fake(host: str) -> Request:
        return Request(
            {"type": "http", "method": "POST", "path": "/api/auth/login",
             "headers": [(b"x-forwarded-for", host.encode())], "query_string": b"",
             "scheme": "https", "server": ("testserver", 443), "root_path": "",
             "client": (host, 50000)}
        )

    keys = {_client_key(fake(host)) for host in ("10.0.0.1", "10.0.0.2", "::1")}
    assert keys == {LOGIN_LIMIT_KEY}, (
        f"the limiter keys on something a caller controls: {sorted(keys)}"
    )


def test_the_limiter_dictionary_cannot_grow_with_callers(client) -> None:
    """The other half of the same finding: unbounded growth."""
    for index in range(5):
        client.post("/api/auth/login", json={"password": f"wrong-{index}"})
    assert len(login_limiter._hits) <= 1, (
        f"the limiter is holding {len(login_limiter._hits)} keys"
    )


def test_the_route_floor_is_not_a_token_threshold() -> None:
    """Two was not a floor under thirty-six routes.

    The audit refused to run when it found fewer routes than there are
    entries on the opt-out list -- two. A traversal that found five and
    approved the other thirty-one cleared that comfortably. The
    pre-publication tool already used thirty; a guard that refuses to
    start has no reason to be laxer than a tool that only prints.
    """
    from ad_journal.api.guard import MINIMUM_AUDITABLE_ROUTES

    assert MINIMUM_AUDITABLE_ROUTES >= 30
    assert MINIMUM_AUDITABLE_ROUTES > len(PUBLIC_ROUTES) * 5


def test_the_floor_is_below_what_the_application_actually_has(settings) -> None:
    """The negative control: the floor does not refuse the real application."""
    from ad_journal.api.guard import MINIMUM_AUDITABLE_ROUTES

    found = len(auditable_routes(create_app(settings)))
    assert found >= MINIMUM_AUDITABLE_ROUTES, (
        f"the application has {found} routes and the floor is "
        f"{MINIMUM_AUDITABLE_ROUTES}; it would refuse to start"
    )


# ══════════════════════════════════════════════════════════════════════
#  The shapes the walker and the exemptions have to handle
#
#  Three mutations of this module survived a run: the documentation
#  exemption reverted to a path comparison, the walker reverted to
#  requiring `methods`, and the placeholder for a route that declares no
#  methods became a real verb. Each survived for the same reason -- the
#  application as it stands has no route of the shape the defence is
#  for, so no test had ever built one.
# ══════════════════════════════════════════════════════════════════════


def _websocket_route(path: str):
    """A route with a path and no methods, like a WebSocket endpoint.

    Not used by this application today, and the natural next addition.
    A walker that cannot see it cannot report it, and a route it cannot
    report is a route that is unauthenticated without anything saying
    so.
    """
    from starlette.routing import WebSocketRoute

    async def endpoint(websocket):  # pragma: no cover - never connected
        await websocket.close()

    return WebSocketRoute(path, endpoint)


def test_a_route_with_no_methods_is_seen_and_reported(settings) -> None:
    app = create_app(settings)
    route = _websocket_route("/api/stream")
    assert not getattr(route, "methods", None)

    app.router.routes.append(route)
    assert route in auditable_routes(app), "the walker cannot see a methodless route"
    assert ("*", "/api/stream") in unguarded_routes(app)
    with pytest.raises(ConfigurationError):
        audit_routes(app)


def test_a_methodless_route_cannot_borrow_an_opt_out_entry(settings) -> None:
    """`/healthz` is on the opt-out list for GET, and for GET only.

    If the placeholder for "declares no methods" were a real verb, a
    route of any other kind sharing that path would be matched by the
    exemption written for the health check.
    """
    app = create_app(settings)
    app.router.routes.append(_websocket_route("/healthz"))
    assert ("*", "/healthz") in unguarded_routes(app), (
        "a methodless route at an exempted path was waved through"
    )


def test_the_real_health_route_is_still_exempt(settings) -> None:
    """The negative control for the two above."""
    app = create_app(settings)
    assert ("GET", "/healthz") not in unguarded_routes(app)
    assert unguarded_routes(app) == []


def test_an_impostor_at_a_documentation_path_is_reported() -> None:
    """The docs exemption by identity, in the environment that has docs.

    In production there are no documentation routes, so the exemption
    never fires and a path comparison looks the same as an identity
    one. In development FastAPI mounts its own, and anything else
    registered at those paths used to be skipped along with them.
    """
    app = create_app(make_settings(app_env="development"))
    assert docs_routes(app), "development mounted no documentation"

    impostor = APIRouter()

    @impostor.post("/openapi.json")
    async def anything() -> dict[str, str]:
        return {"oops": "unauthenticated, and named after the schema route"}

    app.include_router(impostor)

    assert ("POST", "/openapi.json") in unguarded_routes(app), (
        "a route named after the schema endpoint was exempted with it"
    )
    with pytest.raises(ConfigurationError):
        audit_routes(app)


def test_the_real_documentation_routes_are_still_exempt() -> None:
    """The other half: FastAPI's own routes do not fail the audit."""
    app = create_app(make_settings(app_env="development"))
    assert unguarded_routes(app) == []
    audit_routes(app)
