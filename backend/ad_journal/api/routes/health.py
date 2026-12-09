"""Liveness.

The only route in the application that is both unauthenticated and not a
sign-in attempt. It exists so a container orchestrator or an uptime
checker, neither of which can hold a session, can tell whether the
process is up.

It reports that and nothing else. No version string, no configuration,
no database connectivity, no build identifier. Health endpoints have a
way of accreting diagnostics, and every diagnostic on an
unauthenticated route is something an unauthenticated caller can read.

One exception, and it reads nothing out: the desktop launcher proves a
server on its port is this application, from this repository, before it
reuses it. At launch it writes a random nonce to data/ and sends it in
`X-Launch-Nonce`; the server echoes it in the same header only when it
equals the nonce in its own data/ folder. A caller without the nonce
gets the same answer as before, and learns nothing.
Enforced by tests/test_desktop.py.
"""

from __future__ import annotations

import hmac

from fastapi import APIRouter, Request, Response

from ad_journal import config

# The launcher's nonce, under data/; see ad_journal.desktop.launcher.
LAUNCH_NONCE_FILE = "desktop-launch.nonce"
LAUNCH_NONCE_HEADER = "X-Launch-Nonce"

# Deliberately a plain APIRouter. This route is listed in
# guard.PUBLIC_ROUTES, which is what makes the startup audit accept it.
router = APIRouter(tags=["health"])


def _launch_nonce() -> str:
    try:
        return (config.DATA_ROOT / LAUNCH_NONCE_FILE).read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        return ""


@router.get("/healthz")
async def healthz(request: Request, response: Response) -> dict[str, str]:
    asked = request.headers.get(LAUNCH_NONCE_HEADER, "")
    if asked:
        ours = _launch_nonce()
        if ours and hmac.compare_digest(asked.encode(), ours.encode()):
            response.headers[LAUNCH_NONCE_HEADER] = ours
    return {"status": "ok"}
