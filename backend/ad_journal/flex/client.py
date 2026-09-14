"""IBKR Flex Web Service client.

Three properties this module exists to hold:

**The token is never in a URL.** It goes in the POST body. A token in a
query string ends up in the server's access log, in any proxy between
here and there, in exception strings, and in the `Referer` header of
anything the response links to. None of those places are ones you can
go back and clean.

**No exception string escapes.** `httpx.HTTPStatusError` carries the
request URL in its message, so re-raising it or storing `str(exc)`
would defeat the paragraph above by a different route. Every failure is
translated into a `SyncErrorCode` and a status code before it leaves
this module.

**Nothing blocks the event loop, and only one sync runs at a time.** An
earlier version slept inside a synchronous function, so every request
held an anyio worker thread for as long as the broker took to generate a
statement. Forty of those took the API down. Here the wait is
`asyncio.sleep`, the total is bounded, and a second caller is turned
away immediately rather than queueing behind the first.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field

import httpx

from ad_journal.config import Settings
from ad_journal.db.enums import SyncErrorCode

# Flex reports "still generating" with this code. It is the one failure
# worth waiting on; everything else is final.
STATEMENT_NOT_READY = "1019"

# Codes that mean the token or the query is wrong. Retrying cannot help
# and repeated attempts against a rejected token invite a lockout.
AUTH_ERROR_CODES = {"1003", "1015", "1016", "1017", "1018", "1020", "1021"}

# The most a statement may be.
#
# `response.text` materialises the whole body before anything looks at
# it, and the body then gets parsed twice. A statement of a year of
# executions is a few megabytes; sixteen is generous for this
# application and small enough that a hostile or misconfigured
# `IBKR_FLEX_BASE_URL` cannot spend the process's memory by answering
# with an endless stream.
#
# There is no code for "too large" and adding one would mean a database
# migration for a value the interface would show once. A response that
# does not fit a statement is not a statement, which is what
# MALFORMED_RESPONSE already means.
#
# Enforced by tests/test_flex_client.py::test_an_endless_response_is_refused_at_the_ceiling.
MAX_RESPONSE_BYTES = 16 * 1024 * 1024

_INITIAL_BACKOFF_SECONDS = 2.0
_BACKOFF_MULTIPLIER = 1.6
_MAX_SINGLE_BACKOFF_SECONDS = 15.0


@dataclass
class FlexResult:
    """The outcome of one fetch. Carries no message and no credential."""

    ok: bool
    error_code: SyncErrorCode = SyncErrorCode.NONE
    http_status: int | None = None
    attempts: int = 0
    xml: str | None = field(default=None, repr=False)


class FlexBusy(Exception):
    """A sync is already running."""


class FlexClient:
    """One instance per application. Holds the concurrency lock."""

    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._settings = settings
        self._transport = transport
        # Caps concurrent syncs at one. Not a queue: a second caller is
        # refused, because two syncs produce no more data than one and
        # the broker rate-limits the token.
        self._lock = asyncio.Lock()

    @property
    def busy(self) -> bool:
        return self._lock.locked()

    async def fetch(self) -> FlexResult:
        """Run the two-step exchange. Never raises for a broker failure."""
        if not self._settings.sync_enabled:
            return FlexResult(ok=False, error_code=SyncErrorCode.NOT_CONFIGURED)

        if self._lock.locked():
            return FlexResult(ok=False, error_code=SyncErrorCode.ALREADY_RUNNING)

        async with self._lock:
            return await self._fetch_locked()

    # ── internals ─────────────────────────────────────────────────────

    def _build_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self._settings.ibkr_flex_base_url,
            timeout=httpx.Timeout(self._settings.flex_request_timeout_seconds),
            transport=self._transport,
            # A redirect could carry the body to a host we did not choose.
            follow_redirects=False,
            headers={"User-Agent": "ad-journal"},
        )

    async def _fetch_locked(self) -> FlexResult:
        deadline = time.monotonic() + self._settings.flex_backoff_max_seconds
        attempts = 0

        async with self._build_client() as client:
            reference = await self._send_request(client)
            attempts += 1
            if not reference.ok:
                reference.attempts = attempts
                return reference

            backoff = _INITIAL_BACKOFF_SECONDS
            while True:
                attempts += 1
                statement = await self._get_statement(client, reference.xml or "")
                if statement.ok or statement.error_code is not SyncErrorCode.STATEMENT_NOT_READY:
                    statement.attempts = attempts
                    return statement

                # Bounded by wall clock, not by attempt count. An attempt
                # count with a growing sleep has no upper bound anyone
                # can state without doing arithmetic.
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return FlexResult(
                        ok=False,
                        error_code=SyncErrorCode.TIMEOUT,
                        attempts=attempts,
                    )
                await asyncio.sleep(min(backoff, remaining))
                backoff = min(backoff * _BACKOFF_MULTIPLIER, _MAX_SINGLE_BACKOFF_SECONDS)

    async def _send_request(self, client: httpx.AsyncClient) -> FlexResult:
        """Step one: ask for a statement, receive a reference code."""
        result = await self._post(
            client,
            "/SendRequest",
            {
                # In the body. Never a query parameter.
                "t": self._settings.ibkr_flex_token.get_secret_value(),
                "q": self._settings.ibkr_flex_query_id.get_secret_value(),
                "v": "3",
            },
        )
        if not result.ok:
            return result

        from ad_journal.flex.parser import parse_reference_code

        reference, error_code = parse_reference_code(result.xml or "")
        if reference is None:
            return FlexResult(
                ok=False, error_code=error_code, http_status=result.http_status
            )
        return FlexResult(ok=True, xml=reference, http_status=result.http_status)

    async def _get_statement(
        self, client: httpx.AsyncClient, reference: str
    ) -> FlexResult:
        """Step two: collect the statement for a reference code."""
        result = await self._post(
            client,
            "/GetStatement",
            {
                "t": self._settings.ibkr_flex_token.get_secret_value(),
                "q": reference,
                "v": "3",
            },
        )
        if not result.ok:
            return result

        from ad_journal.flex.parser import classify_statement

        error_code = classify_statement(result.xml or "")
        if error_code is not SyncErrorCode.NONE:
            return FlexResult(
                ok=False, error_code=error_code, http_status=result.http_status
            )
        return result

    async def _post(
        self, client: httpx.AsyncClient, path: str, form: dict[str, str]
    ) -> FlexResult:
        """One POST, with every failure mapped to a code.

        The `except` clauses below are deliberately specific and
        deliberately silent about their arguments. `str(exc)` on an
        httpx error contains the request URL; on a connection error it
        can contain the resolved host. Neither is written down.
        """
        try:
            # Streamed, with a running count, rather than `response.text`
            # on a body of whatever size arrives. The count is the check:
            # a `Content-Length` is the other end's claim, and a chunked
            # response does not carry one at all.
            async with client.stream("POST", path, data=form) as response:
                response.raise_for_status()
                chunks: list[bytes] = []
                received = 0
                async for chunk in response.aiter_bytes():
                    received += len(chunk)
                    if received > MAX_RESPONSE_BYTES:
                        return FlexResult(
                            ok=False,
                            error_code=SyncErrorCode.MALFORMED_RESPONSE,
                            http_status=response.status_code,
                        )
                    chunks.append(chunk)
                body = b"".join(chunks)
                status = response.status_code
        except httpx.HTTPStatusError as exc:
            # The status code, and nothing else from the exception.
            return FlexResult(
                ok=False,
                error_code=SyncErrorCode.HTTP_ERROR,
                http_status=exc.response.status_code,
            )
        except httpx.TimeoutException:
            return FlexResult(ok=False, error_code=SyncErrorCode.TIMEOUT)
        except httpx.TransportError:
            return FlexResult(ok=False, error_code=SyncErrorCode.NETWORK_ERROR)
        except httpx.HTTPError:
            return FlexResult(ok=False, error_code=SyncErrorCode.UNKNOWN)

        return FlexResult(
            ok=True,
            # Decoded here rather than by httpx, which would have needed
            # the whole response object to still be open.
            xml=body.decode("utf-8", errors="replace"),
            http_status=status,
        )
