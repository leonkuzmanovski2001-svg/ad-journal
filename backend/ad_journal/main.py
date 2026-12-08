"""Application factory.

The order in `create_app` matters. Configuration is validated before
anything is constructed, and the route audit runs before the app is
returned, so a misconfiguration or an unguarded route stops the process
rather than serving one request in a weaker state.
"""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response

from contextlib import asynccontextmanager

from ad_journal.api.guard import audit_routes
from ad_journal.api.limits import BodySizeLimitMiddleware
from ad_journal.api.routes import (
    auth,
    health,
    intents,
    journal,
    playbooks,
    ranges,
    stats,
    sync,
    trades,
)
from ad_journal.db.session import create_engine, create_sessionmaker
from ad_journal.flex.client import FlexClient
from ad_journal.config import ConfigurationError, Settings, get_settings, validate
from ad_journal.errors import (
    ApiError,
    handle_api_error,
    handle_unexpected_error,
    handle_validation_error,
    install_excepthooks,
    install_redaction,
)
from ad_journal.errors import SealedIntentError
from ad_journal.db.sanitise import SanitisedDatabaseError
from ad_journal.db.seal import SealedIntentMutation, is_sealed_violation
from ad_journal.security.headers import SECURITY_HEADERS
from ad_journal.static import is_servable, resolve_static_path

log = logging.getLogger("ad_journal")


# Loggers that print row contents when asked for debug output, and the
# level they are held at whatever LOG_LEVEL says.
#
# `aiosqlite` logs each statement with its bound parameters; SQLAlchemy
# does the same under `sqlalchemy.engine`; asyncpg and httpx are here
# for the same reason one step removed. None of this involves an error,
# so three rounds of hardening the error path did nothing about it --
# and `debug` is the first thing an operator sets when a sync
# misbehaves.
NOISY_LOGGERS = (
    "aiosqlite",
    "sqlalchemy",
    "sqlalchemy.engine",
    "sqlalchemy.pool",
    "sqlalchemy.dialects",
    "asyncpg",
    "httpx",
    "httpcore",
)
# WARNING, not INFO.
#
# Setting these to INFO does not quieten them, it switches them on:
# SQLAlchemy emits every statement and its parameters at INFO on
# `sqlalchemy.engine`, and with the level unset that logger inherits
# root's WARNING and says nothing. Pinning it to INFO turned statement
# logging on for every deployment -- caught immediately, by a test
# written for the finding this pinning is the fix for.
NOISY_LOGGER_FLOOR = logging.WARNING


def _configure_logging(settings: Settings) -> None:
    logging.basicConfig(
        level=settings.log_level.upper(),
        format="%(asctime)s %(levelname)-8s %(name)s %(message)s",
    )
    # Explicitly, because `basicConfig` does nothing at all when the
    # root logger already has a handler -- which it does whenever a
    # server, a harness or an embedder configured logging first. LOG_LEVEL
    # was silently ignored on every one of those paths.
    logging.getLogger().setLevel(settings.log_level.upper())

    # Pinned regardless of LOG_LEVEL. Raising this application's
    # verbosity must not raise a driver's, because a driver's debug
    # output is the row.
    #
    # Enforced by tests/test_log_redaction.py::test_debug_logging_does_not_write_row_contents.
    for name in NOISY_LOGGERS:
        logging.getLogger(name).setLevel(NOISY_LOGGER_FLOOR)
    # Everywhere, not just on the root logger's handlers.
    #
    # That is what this used to do, and uvicorn's handler is not one of
    # them: it hangs off the `uvicorn` logger with `propagate: false`.
    # Starlette re-raises after our exception handler answers, so every
    # unhandled database error was written twice -- once redacted, once
    # in full, in the same file.
    # `install_redaction` refuses rather than reports: it raises if any
    # logger or handler in the process would receive a record unfiltered.
    #
    # This used to compare its return value against two, which was a
    # threshold of two against sixteen real attachment points, on a
    # number the function only returns once it has already refused every
    # gap. A dead guard standing in front of a live one.
    #
    # Enforced by tests/test_log_redaction.py::test_startup_refuses_when_redaction_cannot_be_installed.
    # The interpreter's own printer, which no logging filter reaches.
    #
    # `sys.excepthook` and `threading.excepthook` are C builtins that
    # read an exception's cause out of the struct field directly, so a
    # Python property refusing `__cause__` does not affect them. A
    # migration got this in round six through `env.py`; the application
    # did not.
    #
    # Enforced by tests/test_excepthooks.py.
    install_excepthooks()

    try:
        install_redaction()
    except RuntimeError as problem:
        raise ConfigurationError(
            f"Refusing to start. {problem}. Bound parameters are row "
            f"contents; they must not reach a log."
        ) from None


def _register_static(app: FastAPI, settings: Settings) -> None:
    """Serve the built frontend from the same origin as the API.

    There is no second container and no split-origin deployment path,
    because splitting the origin means the session cookie becomes
    cross-site and SameSite drops it.

    This is not authenticated. The frontend bundle has to load before
    anyone can sign in, and it contains no data -- every byte of data it
    displays comes from an authenticated API call. The protection here is
    containment, so that this route cannot be talked into serving
    something that is not part of the bundle.
    """
    static_root = Path(settings.static_root)
    if not static_root.is_dir():
        log.warning(
            "STATIC_ROOT %s does not exist; serving the API without a frontend",
            settings.static_root,
        )
        return

    index = static_root / "index.html"

    @app.get("/{requested_path:path}", include_in_schema=False)
    async def serve_static(requested_path: str) -> Response:
        resolved = resolve_static_path(static_root, requested_path)
        if resolved is None:
            # 404 rather than 403. A 403 confirms that the containment
            # check fired, which tells a prober their traversal syntax
            # reached the application.
            return JSONResponse(status_code=404, content={"error": {"code": "not_found"}})

        if is_servable(resolved):
            return FileResponse(resolved)

        # Client-side routing: an in-root path that is not a file is a
        # frontend route, and gets the bundle. Only paths that already
        # passed containment reach this line.
        #
        # A path with a file extension is excluded. A request for a
        # stylesheet or a script that does not exist is a missing asset,
        # not a route, and answering it with HTML produces a console
        # full of MIME type errors instead of the 404 that says what
        # actually happened. It also means a missing asset and a
        # rejected traversal answer the same way, so the containment
        # check does not announce itself.
        if not resolved.suffix and index.is_file():
            return FileResponse(index)

        return JSONResponse(status_code=404, content={"error": {"code": "not_found"}})

    # Recorded so the route audit can recognise this route by identity.
    # Matching it by its path string meant anything registered at the
    # same path was waved through, authenticated or not.
    app.state.static_route = _find_registered(app, serve_static)


def _find_registered(app: FastAPI, endpoint) -> object | None:
    from ad_journal.api.guard import auditable_routes

    for route in auditable_routes(app):
        if getattr(route, "endpoint", None) is endpoint:
            return route
    return None


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    # Unconditionally, including the settings-were-passed-in path.
    # `get_settings` validates what it reads from the environment, so
    # for a while this factory validated nothing when handed an object
    # directly -- and this factory is the public entry point. A
    # `Settings` with a wildcard CORS origin and cookie authentication
    # started and served requests, while the module docstring said
    # configuration is validated before anything is constructed.
    #
    # Validation is a pure function of the object and reports every
    # problem in one pass, so running it twice on the environment path
    # costs nothing.
    #
    # Enforced by tests/test_config_fail_closed.py::test_create_app_validates_what_it_is_handed.
    validate(settings)

    _configure_logging(settings)

    if settings.allow_insecure_local:
        log.warning(
            "ALLOW_INSECURE_LOCAL=1: the session cookie is not marked Secure "
            "and an unset SESSION_SECRET is tolerated. Do not run this way "
            "anywhere reachable from a network."
        )

    app = _build_app(settings)
    _assert_settings_identity(app, settings)
    return app


def _assert_settings_identity(app: FastAPI, settings: Settings) -> None:
    """The application must serve the object it was validated with.

    Identity, not equality. An equal-but-distinct object means something
    reconstructed the configuration independently -- from the
    environment, from a cache, from a default -- and the checks in
    `config.validate` were then describing an object nothing uses.

    This is a standing guard against a bug class, not against one bug:
    a check that describes an object nothing uses passes while proving
    nothing, in the same way an audit over an empty list does.
    """
    bound = getattr(app.state, "settings", None)
    if bound is not settings:
        raise ConfigurationError(
            "Refusing to start. The application is bound to a different "
            "Settings object than the one that was validated, so the "
            "startup checks describe configuration that will not be used."
        )


@asynccontextmanager
async def _lifespan(app: FastAPI):
    """Own the engine and the broker client for the process lifetime.

    The Flex client is a single instance on purpose: it holds the lock
    that caps concurrent syncs at one. A client constructed per request
    would hold a lock nobody else could see.
    """
    settings: Settings = app.state.settings

    # Again at startup. The application factory runs before the server
    # finishes wiring its own logging in some deployments, and a handler
    # installed after we looked would otherwise be unfiltered.
    install_redaction()

    engine = create_engine(settings.database_url.get_secret_value())
    app.state.engine = engine
    app.state.sessionmaker = create_sessionmaker(engine)
    app.state.flex_client = FlexClient(settings)
    try:
        yield
    finally:
        await engine.dispose()


def _build_app(settings: Settings) -> FastAPI:
    app = FastAPI(
        lifespan=_lifespan,
        title="ad-journal",
        # Keyed to the environment and to nothing else. Never to the
        # absence of a secret.
        docs_url="/docs" if settings.docs_enabled else None,
        redoc_url="/redoc" if settings.docs_enabled else None,
        openapi_url="/openapi.json" if settings.docs_enabled else None,
    )
    app.state.settings = settings

    # Captured here, before a single router of ours is included, so this
    # holds FastAPI's own documentation routes and cannot hold anything
    # registered later at the same path.
    from ad_journal.api.guard import DOCS_PATHS

    app.state.docs_routes = tuple(
        route for route in app.routes if getattr(route, "path", None) in DOCS_PATHS
    )

    app.add_middleware(
        CORSMiddleware,
        # Explicit list from configuration. Validation has already
        # rejected "*" and anything that is not a bare origin.
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "X-Sync-Secret"],
    )

    app.add_exception_handler(ApiError, handle_api_error)
    app.add_exception_handler(RequestValidationError, handle_validation_error)

    # The seal's third layer, answered the way the other two are.
    #
    # Layer one is the route's pre-check, layer two is the ORM flush
    # guard, layer three is the database trigger -- the one that holds
    # when application code is bypassed. All three mean the same thing
    # and only the first two said so: the trigger raised, the listener
    # replaced it with a whitelisted failure, nothing recognised it and
    # the caller got a 500. A 500 tells a client to retry, and there is
    # nothing to retry: the intent is sealed and always will be.
    #
    # Registered before the catch-all, which is what would otherwise
    # take it.
    #
    # Enforced by tests/test_intent_seal.py::test_the_trigger_alone_answers_409.
    # The recognition must not be able to stop the response. A handler
    # that raises makes Starlette re-raise the original and render it
    # through its own middleware -- the caller's fallback doing less.
    # Failing here means answering 500 rather than 409, which is the
    # safe direction: it refuses the write either way.
    #
    # Enforced by tests/test_callbacks_never_decline.py::test_the_database_handler_answers_when_recognition_fails.
    async def handle_database_error(request, exc):
        try:
            sealed = is_sealed_violation(exc)
        except Exception:  # noqa: BLE001 -- see above
            sealed = False
        if sealed:
            return await handle_api_error(request, SealedIntentError())
        return await handle_unexpected_error(request, exc)

    app.add_exception_handler(SanitisedDatabaseError, handle_database_error)
    app.add_exception_handler(SealedIntentMutation, handle_database_error)
    app.add_exception_handler(Exception, handle_unexpected_error)

    app.include_router(health.router)
    app.include_router(auth.public_router)
    app.include_router(auth.router)
    app.include_router(playbooks.router)
    app.include_router(intents.router)
    app.include_router(trades.router)
    app.include_router(journal.router)
    app.include_router(stats.router)
    app.include_router(ranges.router)
    app.include_router(sync.router)

    _register_static(app, settings)

    # Last, so that every route the application will ever serve has been
    # registered by the time it runs. An audit that runs earlier only
    # proves something about the routes that existed when it ran.
    audit_routes(app)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):  # type: ignore[no-untyped-def]
        response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        return response

    # Outermost, and last for that reason.
    #
    # `add_middleware` inserts at the front of the list and the front of
    # the list is the outside of the stack, so the last one added is the
    # one a request meets first. This used to be added before everything
    # else, with a comment claiming it was outermost; it was innermost.
    # It refuses an over-sized body before any other middleware, parser
    # or handler can touch it, which is the only position that means
    # what the docstring says.
    app.add_middleware(BodySizeLimitMiddleware)

    return app
