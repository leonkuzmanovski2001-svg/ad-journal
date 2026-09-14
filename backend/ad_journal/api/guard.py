"""Auth by default, opt out explicitly, and prove it at startup.

A convention that every router should include an auth dependency is
worth very little: the failure mode is a router someone adds later
without it, which looks exactly like a working router until someone
notices. So this module does two things.

`GuardedRouter` attaches `require_session` to every route it carries, so
the safe thing is what you get by writing the ordinary thing.

`audit_routes` then walks the finished application and checks each route
individually, whatever kind of router produced it. A route that is
neither guarded nor on `PUBLIC_ROUTES` stops the process at startup. The
audit is the actual enforcement; `GuardedRouter` is the convenience that
keeps the audit quiet.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any, Callable

from fastapi import APIRouter, Depends, FastAPI
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute

from ad_journal.security.dependencies import require_session

# ══════════════════════════════════════════════════════════════════════
#  The opt-out list
#
#  Every entry needs a comment saying why the route is reachable without
#  a session. If a reason cannot be written down in one line, the route
#  should be authenticated.
# ══════════════════════════════════════════════════════════════════════

PUBLIC_ROUTES: frozenset[tuple[str, str]] = frozenset(
    {
        # Liveness probe. Reports that the process is up and nothing
        # else -- no version, no configuration, no database state -- so
        # it is safe to expose to a container orchestrator or an uptime
        # checker that cannot hold a session.
        ("GET", "/healthz"),
        # Sign-in. Cannot require a session; it is how you get one. Rate
        # limited, and it is the only unauthenticated route that accepts
        # a request body.
        ("POST", "/api/auth/login"),
    }
)

# The static catch-all that serves the built frontend.
#
# Not in PUBLIC_ROUTES, because it is not an API route and because it is
# registered conditionally -- a development checkout with no built
# frontend does not have it, and a PUBLIC_ROUTES entry that matches no
# route is treated as stale and refuses to start.
#
# It is unauthenticated because the bundle has to load before anyone can
# sign in. It carries no data; everything it displays comes from an
# authenticated API call. Its protection is realpath containment, in
# ad_journal.static.
STATIC_CATCH_ALL_PATH = "/{requested_path:path}"

# The documentation routes FastAPI mounts for itself. Unauthenticated by
# construction: they sit outside the dependency system, so no router
# guard can reach them, and they publish every path, schema and field
# name to anyone who can reach the port.
#
# Not on PUBLIC_ROUTES. They are permitted only while `docs_enabled` is
# true, and the audit refuses to start the application if they are
# present when it is not.
#
# Enforced by tests/test_auth_guard.py::test_startup_refuses_if_documentation_is_mounted_while_disabled,
# with tests/test_auth_guard.py::test_the_same_application_starts_when_documentation_is_asked_for
# so that the refusal is of the mismatch and not of the routes.
DOCS_PATHS = frozenset(
    {"/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"}
)

# The floor under the route audit.
#
# It was `len(PUBLIC_ROUTES)`, which is two, against an application that
# has thirty-six. A traversal that found five routes and approved the
# other thirty-one would have cleared a threshold of two. The
# pre-publication tool already used thirty; a runtime guard that refuses
# to start has no reason to be laxer than a tool that only prints.
#
# Enforced by tests/test_auth_guard.py::test_the_audit_refuses_when_the_walker_finds_nothing
# and ::test_the_route_floor_is_not_a_token_threshold.
MINIMUM_AUDITABLE_ROUTES = 30


class GuardedRouter(APIRouter):
    """An APIRouter whose every route requires a valid session."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        dependencies = list(kwargs.pop("dependencies", []) or [])
        dependencies.insert(0, Depends(require_session))
        super().__init__(*args, dependencies=dependencies, **kwargs)


def _dependency_calls(dependant: Dependant) -> Iterator[Callable[..., Any] | None]:
    """Every callable in a route's dependency tree, at any depth."""
    for sub in dependant.dependencies:
        yield sub.call
        yield from _dependency_calls(sub)


def _walk(node: Any, seen: set[int] | None = None, depth: int = 0) -> Iterator[Any]:
    """Yield every route-like object reachable from `node`.

    Deliberately duck-typed rather than written against FastAPI's route
    classes. Recent FastAPI versions do not flatten included routers
    into `app.routes`; they store wrapper objects that expand lazily
    into per-route context objects. Those context objects are not
    `APIRoute` instances, so an audit that filters on `isinstance(...,
    APIRoute)` finds nothing at all and passes every route in the
    application without examining one.

    Anything exposing `path`, `methods` and `dependant` is a route we
    can audit. Anything exposing a way to enumerate children is a
    container we recurse into. That holds across the flattened and the
    nested layouts, and does not name a private class.
    """
    if seen is None:
        seen = set()
    if depth > 32 or id(node) in seen:
        return
    seen.add(id(node))

    # Containers first, then anything with a path.
    expand = getattr(node, "effective_candidates", None)
    if callable(expand):
        for child in expand():
            yield from _walk(child, seen, depth + 1)
        return

    children = getattr(node, "routes", None)
    if isinstance(children, (list, tuple)) and children:
        for child in children:
            yield from _walk(child, seen, depth + 1)
        return

    # `dependant` is deliberately NOT required. FastAPI mounts /docs,
    # /redoc and /openapi.json as plain Starlette routes with no
    # dependency tree at all, so a walker that insisted on one could not
    # see them -- and an audit that cannot see a route cannot report it
    # as unauthenticated. It reported "unguarded: none" while three
    # unauthenticated routes published the entire API surface.
    #
    # `methods` is not required either, for the same reason one step
    # further out. A WebSocket route has a path and no methods; a Mount
    # wrapping a bare ASGI application has a path and an empty route
    # list. Neither is used here today and both are the natural next
    # addition, and a walker that cannot see a route cannot report it.
    # They are yielded and reported under `UNKNOWN_METHOD`, which is on
    # no opt-out list, so an unguarded one fails the audit rather than
    # being invisible to it.
    if hasattr(node, "path"):
        yield node


def route_is_guarded(route: Any) -> bool:
    dependant = getattr(route, "dependant", None)
    if dependant is None:
        # No dependency tree means nothing can have been attached to it.
        return False
    return any(call is require_session for call in _dependency_calls(dependant))


# For a route that declares no methods. Deliberately not a real verb:
# it matches no PUBLIC_ROUTES entry, so such a route can only pass the
# audit by being guarded, never by being on a list.
UNKNOWN_METHOD = "*"


def _pairs(route: Any) -> list[tuple[str, str]]:
    methods = getattr(route, "methods", None)
    if not methods:
        return [(UNKNOWN_METHOD, route.path)]
    return [(method, route.path) for method in sorted(methods)]


def auditable_routes(app: FastAPI) -> list[Any]:
    return list(_walk(app))


def unguarded_routes(app: FastAPI) -> list[tuple[str, str]]:
    """Routes that require no session and are not on the opt-out list."""
    offenders: list[tuple[str, str]] = []
    static_route = getattr(app.state, "static_route", None)
    for route in auditable_routes(app):
        # Identity, not a path string. A path comparison is a comparison
        # against something a caller-supplied route can simply be named
        # after: registering an unauthenticated route at the catch-all's
        # path was enough to be waved through.
        #
        # Enforced by tests/test_auth_guard.py::test_a_second_route_at_the_catch_all_path_is_not_waved_through,
        # with tests/test_auth_guard.py::test_the_real_catch_all_is_still_exempt_alongside_it
        # for the other direction.
        if static_route is not None and route is static_route:
            continue
        # The documentation routes, by identity as well.
        #
        # Two lines above, the catch-all exemption was moved off a path
        # comparison because a path is a name a caller-supplied route
        # can also be given. This was the same shape, left in place:
        # registering an unauthenticated route at `/openapi.json` was
        # enough to be waved through. In production it was backstopped
        # by the refusal below, which is not the same as being right.
        #
        # `app.state.docs_routes` is captured when the application is
        # built, before any router of ours is included, so it holds
        # FastAPI's own routes and nothing else.
        if any(route is known for known in getattr(app.state, "docs_routes", ())):
            continue
        if route_is_guarded(route):
            continue
        for pair in _pairs(route):
            if pair not in PUBLIC_ROUTES:
                offenders.append(pair)
    return sorted(set(offenders))


def stale_public_entries(app: FastAPI) -> list[tuple[str, str]]:
    """Opt-out entries that no longer match a route.

    A stale entry is not dangerous today, but it is a pre-approved hole
    waiting for someone to add a route at that path.
    """
    existing: set[tuple[str, str]] = set()
    for route in auditable_routes(app):
        existing.update(_pairs(route))
    return sorted(PUBLIC_ROUTES - existing)


def docs_routes(app: FastAPI) -> list[tuple[str, str]]:
    """The documentation routes currently mounted, if any."""
    found: list[tuple[str, str]] = []
    for route in auditable_routes(app):
        if route.path in DOCS_PATHS:
            found.extend(_pairs(route))
    return sorted(set(found))


def audit_routes(app: FastAPI) -> None:
    """Refuse to start if any route is unintentionally unauthenticated."""
    from ad_journal.config import ConfigurationError

    problems: list[str] = []

    # An audit that examines nothing reports nothing wrong. This is not
    # hypothetical: the first version of this module filtered on a route
    # class that a newer FastAPI no longer puts in `app.routes`, so it
    # inspected an empty list and approved the entire application.
    # Anything that can pass without doing work needs a floor.
    #
    # Enforced by tests/test_auth_guard.py::test_the_route_walker_sees_the_documentation_routes,
    # which compares what the walker finds in the two environments: a
    # walker that has gone blind again finds the same number in both.
    found = auditable_routes(app)
    if len(found) < MINIMUM_AUDITABLE_ROUTES:
        problems.append(
            f"The route audit found only {len(found)} route(s), fewer than the "
            f"{MINIMUM_AUDITABLE_ROUTES} this application is known to have. The "
            f"traversal is not seeing this application's routes, so it is not "
            f"proving anything. Fix the traversal before trusting this check."
        )

    settings = getattr(app.state, "settings", None)
    docs = docs_routes(app)
    if docs and not (settings and settings.docs_enabled):
        listed = "\n".join(f"    {method} {path}" for method, path in docs)
        problems.append(
            "Interactive API documentation is mounted while it is not "
            f"enabled:\n{listed}\n"
            "    These routes are unauthenticated and publish the whole API "
            "surface. They must not exist unless APP_ENV=development."
        )

    offenders = unguarded_routes(app)
    if offenders:
        listed = "\n".join(f"    {method} {path}" for method, path in offenders)
        problems.append(
            "These routes require no session and are not on PUBLIC_ROUTES:\n"
            f"{listed}\n"
            "    Either serve them from a GuardedRouter, or add them to "
            "PUBLIC_ROUTES with a comment saying why."
        )

    stale = stale_public_entries(app)
    if stale:
        listed = "\n".join(f"    {method} {path}" for method, path in stale)
        problems.append(
            "These PUBLIC_ROUTES entries match no route in the application:\n"
            f"{listed}\n"
            "    Remove them. A stale exemption is a hole waiting for a route."
        )

    if problems:
        raise ConfigurationError(
            "Refusing to start. Route authentication audit failed:\n"
            + "\n".join(problems)
        )
