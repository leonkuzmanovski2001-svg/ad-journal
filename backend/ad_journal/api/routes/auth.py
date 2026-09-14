"""Sign in and out.

Two routers on purpose. `public_router` carries the one route that
cannot require a session, and it is the only plain `APIRouter` in the
application. Everything else is a `GuardedRouter`.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field

from ad_journal.api.guard import GuardedRouter
from ad_journal.config import Settings
from ad_journal.errors import ApiError
from ad_journal.security import passwords, tokens
from ad_journal.security.dependencies import (
    SESSION_COOKIE_NAME,
    require_session,
    settings_dependency,
)
from ad_journal.security.ratelimit import login_limiter

public_router = APIRouter(prefix="/api/auth", tags=["auth"])
router = GuardedRouter(prefix="/api/auth", tags=["auth"])


class LoginRequest(BaseModel):
    password: str = Field(min_length=1, max_length=1024)


class SessionResponse(BaseModel):
    authenticated: bool
    expires_at: int | None = None


# One key for the whole application, deliberately.
#
# The limiter used `request.client.host`, which reads as per-caller
# fairness and is not. The documented deployment puts a reverse proxy in
# front of this process and the container does not run with
# `--proxy-headers`, so every request already arrived carrying the
# proxy's address: the limit was global in effect while looking
# per-address, and the dictionary grew a key per address it was told
# about.
#
# The alternative is to trust `X-Forwarded-For`, which is a header any
# client can set unless the proxy is known to overwrite it -- and
# whether it does is a property of a deployment this repository does not
# control. Choosing a value that can be spoofed would make the limit
# avoidable rather than merely global.
#
# So: one password, one user, one counter -- and nothing it can refuse
# except a wrong password. The limit is checked after verification, so
# failures from anyone else never stand between the owner and their own
# password, and there is no longer a second ceiling in front of the
# door for a steady stream of guesses to hold shut.
#
# Enforced by tests/test_auth_guard.py::test_the_rate_limiter_uses_a_single_key.
LOGIN_LIMIT_KEY = "login"


def _client_key(request: Request) -> str:
    return LOGIN_LIMIT_KEY


def _set_session_cookie(response: Response, settings: Settings, token: str) -> None:
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=settings.session_ttl_hours * 3600,
        httponly=True,
        # Lax rather than Strict: the application is served from the same
        # origin as the API, so Lax is sufficient, and Strict would drop
        # the cookie when arriving from an external link.
        samesite="lax",
        secure=settings.cookie_secure,
        path="/",
    )


@public_router.post("/login", response_model=SessionResponse)
async def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    settings: Settings = Depends(settings_dependency),
) -> SessionResponse:
    key = _client_key(request)

    # Nothing is refused before the password is looked at.
    #
    # A pre-verification ceiling is structurally capable of refusing a
    # correct one, and a refusal costs the caller nothing, so a steady
    # stream of wrong guesses held the owner out indefinitely. The cost
    # of guessing is bounded in `verify_password` instead, by a
    # semaphore on how many verifications run at once.
    stored = settings.app_password_hash.get_secret_value()
    if not await passwords.verify_password_async(body.password, stored):
        login_limiter.record(key)
        if not login_limiter.check(key):
            raise ApiError(
                status_code=429,
                code="too_many_attempts",
                message="Too many sign-in attempts. Wait and try again.",
                extra={"retry_after_seconds": login_limiter.retry_after(key)},
            )
        # Deliberately identical to every other failure: no distinction
        # between an unconfigured hash and a wrong password.
        raise ApiError(
            status_code=401,
            code="bad_credentials",
            message="Incorrect password.",
        )

    # The soft limit is deliberately not consulted above this line. A
    # correct password is not an attempt to be counted, and a gate the
    # owner's own password cannot open is not a rate limit.
    login_limiter.reset(key)
    token = tokens.issue(
        settings.session_secret.get_secret_value(), settings.session_ttl_hours
    )
    _set_session_cookie(response, settings, token)
    claims = tokens.verify(settings.session_secret.get_secret_value(), token)
    return SessionResponse(
        authenticated=True, expires_at=claims.expires_at if claims else None
    )


@router.post("/logout", response_model=SessionResponse)
async def logout(
    response: Response,
    settings: Settings = Depends(settings_dependency),
) -> SessionResponse:
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
        path="/",
    )
    return SessionResponse(authenticated=False)


@router.get("/me", response_model=SessionResponse)
async def me(claims: tokens.SessionClaims = Depends(require_session)) -> SessionResponse:
    return SessionResponse(authenticated=True, expires_at=claims.expires_at)
