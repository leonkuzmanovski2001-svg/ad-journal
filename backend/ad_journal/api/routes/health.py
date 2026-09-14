"""Liveness.

The only route in the application that is both unauthenticated and not a
sign-in attempt. It exists so a container orchestrator or an uptime
checker, neither of which can hold a session, can tell whether the
process is up.

It reports that and nothing else. No version string, no configuration,
no database connectivity, no build identifier. Health endpoints have a
way of accreting diagnostics, and every diagnostic on an
unauthenticated route is something an unauthenticated caller can read.
"""

from __future__ import annotations

from fastapi import APIRouter

# Deliberately a plain APIRouter. This route is listed in
# guard.PUBLIC_ROUTES, which is what makes the startup audit accept it.
router = APIRouter(tags=["health"])


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}
