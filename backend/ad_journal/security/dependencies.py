"""Auth dependencies.

`require_session` is the guard every route gets unless it is on the
opt-out list in `ad_journal.api.guard`. It is a module-level function
rather than a closure so that the route audit can find it by identity in
a route's dependency tree.
"""

from __future__ import annotations

import secrets

from fastapi import Depends, Request

from ad_journal.config import Settings, get_settings
from ad_journal.errors import ApiError
from ad_journal.security import tokens

SESSION_COOKIE_NAME = "ad_journal_session"
SYNC_SECRET_HEADER = "X-Sync-Secret"


def settings_dependency(request: Request) -> Settings:
    """The settings this application was built and validated with.

    Read off the app instance rather than from the process environment.
    Resolving configuration independently at request time means a
    process can validate one configuration at startup and then serve
    requests under a different one -- the checks in `config.validate`
    would be describing an object nothing actually uses.

    Enforced by tests/test_auth_guard.py::test_the_dependency_resolves_the_very_same_settings_object,
    which asserts identity rather than equality: an equal-but-distinct
    object is exactly what independently resolved configuration looks
    like.
    """
    settings: Settings | None = getattr(request.app.state, "settings", None)
    if settings is None:  # pragma: no cover - only reachable if create_app changes
        settings = get_settings()
    return settings


async def require_session(
    request: Request,
    settings: Settings = Depends(settings_dependency),
) -> tokens.SessionClaims:
    """Reject the request unless it carries a valid session cookie."""
    raw = request.cookies.get(SESSION_COOKIE_NAME)
    claims = tokens.verify(settings.session_secret.get_secret_value(), raw or "")
    if claims is None:
        raise ApiError(
            status_code=401,
            code="not_authenticated",
            message="Sign in to continue.",
        )
    return claims


async def require_sync_secret(
    request: Request,
    settings: Settings = Depends(settings_dependency),
) -> None:
    """Guard the sync endpoint with its own secret.

    This is checked in addition to the session guard, never instead of
    it. The sync endpoint is called by a scheduler that holds the sync
    secret and by nothing else; a valid browser session is not on its
    own sufficient to trigger a broker fetch.

    Enforced by tests/test_api.py::test_sync_needs_its_own_secret_on_top_of_a_session
    and tests/test_sync_secret.py::test_an_unconfigured_sync_secret_refuses_rather_than_opens.

    The constant-time property is *asserted structurally* in
    tests/test_sync_secret.py::test_the_comparison_is_constant_time --
    which is not enforcement, and saying so here would be the exact
    thing the rule condemns. Timing cannot be measured reliably in a
    suite; what the code performs is checked, how long it takes is not.
    """
    configured = settings.sync_secret.get_secret_value()
    if not configured:
        # Reaching here means validation was bypassed -- which
        # ALLOW_INSECURE_LOCAL=1 does, deliberately, for a local
        # checkout. That makes this branch the only thing between such a
        # deployment and an unauthenticated broker fetch, so it refuses
        # rather than treating an absent secret as an open door.
        raise ApiError(
            status_code=503,
            code="sync_not_configured",
            message="Sync is not configured.",
        )

    # The raw header bytes, not the decoded string.
    #
    # `compare_digest` raises TypeError on a str containing a character
    # above U+007F, and Starlette decodes headers as latin-1, so a
    # single byte over 0x7F in the header arrived here as a non-ASCII
    # str and became an unhandled 500 -- a distinguishable response, on
    # the comparison that exists to be indistinguishable.
    presented = b""
    wanted = SYNC_SECRET_HEADER.lower().encode("ascii")
    for name, value in request.headers.raw:
        if name.lower() == wanted:
            presented = value
            break

    # Constant time. A plain `==` returns as soon as two bytes differ,
    # which leaks the length of the shared prefix to anyone willing to
    # time the responses.
    if not secrets.compare_digest(presented, configured.encode("utf-8")):
        raise ApiError(
            status_code=403,
            code="bad_sync_secret",
            message="Invalid sync credentials.",
        )
