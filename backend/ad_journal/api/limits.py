"""A ceiling on request bodies.

Sign-in is unauthenticated and accepts a body. Without a limit, that
body is read into memory in full and handed to a JSON parser before any
handler sees it, so an unauthenticated caller can spend the process's
memory in a single request -- and the rate limiter never fires, because
a body that fails validation is rejected before the login handler runs.
An audit measured a 128 MiB body reaching roughly 640 MiB of peak
process memory.

The limit is enforced in two places, because either alone is a hole:

  `Content-Length`, when the client sends one, so the body is refused
  before it is read at all.

  A running count while the body streams in, because `Content-Length`
  is a claim by the client and a chunked request does not carry one.

Enforced by tests/test_hardening.py::test_an_oversized_login_body_is_refused_before_parsing
and tests/test_hardening.py::test_a_lying_content_length_is_refused, which
sends a header claiming ten times the ceiling over a two-byte body -- the
case the header check alone gets wrong in both directions.
"""

from __future__ import annotations

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# Generous for this application's largest legitimate request -- a
# playbook with several thousand characters of entry criteria -- and
# nowhere near enough to be worth aiming at the process.
MAX_BODY_BYTES = 256 * 1024

_TOO_LARGE = (
    b'{"error":{"code":"request_too_large",'
    b'"message":"Request body is too large."}}'
)

# This middleware sits outside the one that adds the security headers,
# so its own response has to carry them. Imported rather than repeated,
# so there is one list.
#
# Enforced by tests/test_hardening.py::test_the_refusal_carries_the_security_headers.
from ad_journal.security.headers import SECURITY_HEADERS  # noqa: E402


class BodySizeLimitMiddleware:
    """Refuse an over-sized body before anything parses it.

    Written at the ASGI level rather than as an HTTP middleware because
    the limit has to apply while the body is being received, and a
    `BaseHTTPMiddleware` only sees the request once the body is already
    in memory.

    Installed outermost. It was installed innermost for a while with a
    comment saying the opposite -- no live consequence, because neither
    middleware outside it reads the body, but a comment that puts a
    security control somewhere it is not is how the next person adds a
    logging middleware that awaits `request.body()`, lands it further
    out, and buffers an unbounded body ahead of the ceiling.

    Enforced by tests/test_hardening.py::test_the_body_ceiling_is_the_outermost_middleware.
    """

    def __init__(self, app: ASGIApp, max_bytes: int = MAX_BODY_BYTES) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        declared = headers.get("content-length")
        if declared is not None:
            try:
                if int(declared) > self.max_bytes:
                    await self._refuse(send)
                    return
            except ValueError:
                await self._refuse(send)
                return

        received = 0
        exceeded = False

        async def counting_receive() -> Message:
            nonlocal received, exceeded
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    exceeded = True
                    # Stop the body arriving; the handler will see a
                    # truncated request and the response below wins.
                    return {"type": "http.disconnect"}
            return message

        async def guarded_send(message: Message) -> None:
            if exceeded:
                return
            await send(message)

        await self.app(scope, counting_receive, guarded_send)

        if exceeded:
            await self._refuse(send)

    async def _refuse(self, send: Send) -> None:
        headers = [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(_TOO_LARGE)).encode()),
        ]
        headers += [
            (name.encode("ascii"), value.encode("ascii"))
            for name, value in SECURITY_HEADERS.items()
        ]
        await send(
            {
                "type": "http.response.start",
                "status": 413,
                "headers": headers,
            }
        )
        await send({"type": "http.response.body", "body": _TOO_LARGE})
