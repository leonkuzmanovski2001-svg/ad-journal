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
import logging
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import httpx
from pydantic import SecretStr

from ad_journal.config import Settings
from ad_journal.db.enums import SyncErrorCode

# The application logger, which install_redaction filters by name.
log = logging.getLogger("ad_journal")

# IBKR's Flex error codes, grouped by what an operator does about them.
# From IBKR's published list (ibkrguides.com/clientportal/flex3.htm).
# These were once a single "auth" set, so a rate limit
# was reported as a rejected token and sent its reader to check the
# token.
#
# Enforced by tests/test_flex_pacing.py::test_every_documented_code_has_one_group.

# Still generating. The one code a fetch keeps polling through.
STATEMENT_NOT_READY = "1019"

# The token, its IP restriction, or the account: fix configuration.
TOKEN_ERROR_CODES = frozenset({"1011", "1012", "1013", "1015", "1016"})

# "Too many requests have been made from this token. Please try again
# shortly." Limited, per IBKR, to one request a second and ten a minute
# per token. Wait; a parked request stays parked.
RATE_LIMIT_CODES = frozenset({"1018"})

# "Reference code is invalid." The parked request is dead; the next sync
# sends a new one.
REFERENCE_ERROR_CODES = frozenset({"1017"})

# IBKR's "please try again shortly" family: not generated yet, incomplete,
# data not ready, heavy load, not retrievable. Not polled through -- that
# is how a fetch ends up hammering a busy service -- but a parked request
# stays parked.
BUSY_CODES = frozenset({"1001", "1004", "1005", "1006", "1007", "1008", "1009", "1021"})

# The query or the request is not accepted: fix the query in Client
# Portal, or this application's request.
QUERY_ERROR_CODES = frozenset({"1003", "1010", "1014", "1020"})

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
# Past the first few polls a slow generation is waited on in long steps;
# FLEX_BACKOFF_MAX_SECONDS, not the number of polls, bounds the total.
# A 15-second cap made a cold five-minute generation cost twenty-five
# requests.
_MAX_SINGLE_BACKOFF_SECONDS = 60.0

# Request pacing, held across fetches by the client, with margin under
# IBKR's documented limit of one request a second and ten a minute per
# token. The 1018 this replaces came from a resume's first poll 0.2 s
# after the previous run's last one.
#
# Enforced by tests/test_flex_pacing.py::test_no_two_requests_are_closer_than_the_gap
# and tests/test_flex_pacing.py::test_no_minute_holds_more_than_the_budget.
MIN_REQUEST_GAP_SECONDS = 2.0
MAX_REQUESTS_PER_MINUTE = 6

# A resume waits this long before its first poll, whatever the pacer
# would allow: it follows a fetch that has just been polling.
#
# Enforced by tests/test_flex_pacing.py::test_a_resume_waits_before_its_first_poll.
RESUME_FIRST_POLL_DELAY_SECONDS = 15.0


class _Pacer:
    """Spaces every request this client sends. Reads the module's limits
    when it runs, so they are one constant each, not a copy per client."""

    def __init__(self, monotonic: Callable[[], float], sleep) -> None:
        self._monotonic = monotonic
        self._sleep = sleep
        self._sent: deque[float] = deque()

    async def wait_turn(self) -> None:
        now = self._monotonic()
        earliest = now
        if self._sent:
            earliest = max(earliest, self._sent[-1] + MIN_REQUEST_GAP_SECONDS)
        while self._sent and self._sent[0] <= now - 60:
            self._sent.popleft()
        if len(self._sent) >= MAX_REQUESTS_PER_MINUTE:
            earliest = max(earliest, self._sent[-MAX_REQUESTS_PER_MINUTE] + 60)
        if earliest > now:
            await self._sleep(earliest - now)
        self._sent.append(self._monotonic())

# How long after our SendRequest a timed-out request may be resumed.
#
# A resume polls the reference code an earlier run was given instead of
# sending a new request, so the statement it collects was generated for
# that earlier request, and the clock bracket is measured from it. The
# bracket is therefore up to this much wider than a fresh request's, and
# a zone error smaller than the width could hide inside it. That is
# affordable because the zone has a second, independent check:
# ad_journal.flex.session puts every option fill inside the trading
# session, which no statement age or bracket width can move. Thirty
# minutes keeps the bracket narrow enough that a whole-hour zone error
# still falls outside it on its own.
#
# Enforced by tests/test_flex_client.py::test_a_resume_after_the_window_sends_a_new_request.
RESUME_WINDOW = timedelta(minutes=30)


@dataclass(frozen=True)
class _Pending:
    """A request IBKR accepted and we gave up waiting on.

    The reference code is a credential: with the token it fetches the
    statement. It is held the way the token is held -- a SecretStr, in
    this process's memory, never logged, never stored, never returned.
    Nothing else about this object leaves the client except the run id
    and the request time, which are ours.

    Enforced by tests/test_flex_client.py::test_the_reference_code_is_handled_like_the_token.
    """

    reference: SecretStr
    requested_at: datetime
    run_id: int | None


@dataclass
class FlexResult:
    """The outcome of one fetch. Carries no message and no credential."""

    ok: bool
    error_code: SyncErrorCode = SyncErrorCode.NONE
    http_status: int | None = None
    attempts: int = 0
    xml: str | None = field(default=None, repr=False)
    # SendRequest's answer, for the client's own use between its two
    # steps. A credential; see `_Pending`. Never set on a result that
    # leaves the client.
    reference: SecretStr | None = field(default=None, repr=False)
    # Set when this fetch resumed an earlier run's request rather than
    # sending its own: that run's id. `requested_at` is then that run's.
    resumed_from_run_id: int | None = None
    # Our clock when SendRequest went out and when the statement
    # arrived. A statement generated for this request has its
    # `whenGenerated` between the two; see ad_journal.flex.clock.
    requested_at: datetime | None = None
    received_at: datetime | None = None
    # 1019 answers before the statement. None for a run that never asked.
    not_ready_polls: int | None = None


class FlexBusy(Exception):
    """A sync is already running."""


class FlexClient:
    """One instance per application. Holds the concurrency lock."""

    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        monotonic: Callable[[], float] = time.monotonic,
        sleep=asyncio.sleep,
    ) -> None:
        self._settings = settings
        self._transport = transport
        self._clock = clock
        self._monotonic = monotonic
        self._sleep = sleep
        self._pacer = _Pacer(monotonic, sleep)
        # Caps concurrent syncs at one. Not a queue: a second caller is
        # refused, because two syncs produce no more data than one and
        # the broker rate-limits the token.
        self._lock = asyncio.Lock()
        # A timed-out request to resume, if one is young enough. Memory
        # only: it does not survive a restart, and is not meant to.
        self._pending: _Pending | None = None

    @property
    def busy(self) -> bool:
        return self._lock.locked()

    def __repr__(self) -> str:
        # Explicit, so the pending reference cannot reach a repr by way
        # of a default one somebody adds later.
        return f"FlexClient(busy={self.busy}, resumable={self._pending is not None})"

    async def fetch(self, *, run_id: int | None = None) -> FlexResult:
        """Run the two-step exchange. Never raises for a broker failure.

        `run_id` is the sync run this fetch belongs to, remembered if the
        request times out so a later resume can say whose it was.
        """
        if not self._settings.sync_enabled:
            return FlexResult(ok=False, error_code=SyncErrorCode.NOT_CONFIGURED)

        if self._lock.locked():
            return FlexResult(ok=False, error_code=SyncErrorCode.ALREADY_RUNNING)

        async with self._lock:
            return await self._fetch_locked(run_id)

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

    def _take_resumable(self) -> _Pending | None:
        """The pending request, if it is still young enough to resume."""
        pending, self._pending = self._pending, None
        if pending is None:
            return None
        if self._clock() - pending.requested_at > RESUME_WINDOW:
            log.info("flex not resuming: the timed-out request is older than the window")
            return None
        return pending

    async def _fetch_locked(self, run_id: int | None) -> FlexResult:
        deadline = self._monotonic() + self._settings.flex_backoff_max_seconds
        attempts = 0
        resumed = self._take_resumable()

        async with self._build_client() as client:
            if resumed is not None:
                # No new SendRequest: a new one would be answered with a
                # copy generated for the old one, which the clock check
                # rightly refuses as predating it.
                reference = resumed.reference
                requested_at = resumed.requested_at
                log.info(
                    "flex resuming the request of sync run %s, %d s old; waiting %.0fs first",
                    resumed.run_id,
                    round((self._clock() - requested_at).total_seconds()),
                    RESUME_FIRST_POLL_DELAY_SECONDS,
                )
                await self._sleep(RESUME_FIRST_POLL_DELAY_SECONDS)
            else:
                requested_at = self._clock()
                sent = await self._send_request(client)
                attempts += 1
                if not sent.ok:
                    sent.attempts = attempts
                    return sent
                reference = sent.reference

            backoff = _INITIAL_BACKOFF_SECONDS
            not_ready = 0
            while True:
                attempts += 1
                statement = await self._get_statement(client, reference)
                if statement.error_code in (
                    SyncErrorCode.RATE_LIMITED,
                    SyncErrorCode.BROKER_BUSY,
                ):
                    # Exactly when a later retry is right: keep the
                    # request IBKR already accepted.
                    self._park(reference, requested_at, resumed, run_id)
                if statement.ok or statement.error_code is not SyncErrorCode.STATEMENT_NOT_READY:
                    statement.attempts = attempts
                    statement.requested_at = requested_at
                    statement.not_ready_polls = not_ready
                    statement.resumed_from_run_id = resumed.run_id if resumed else None
                    return statement
                not_ready += 1

                # Bounded by wall clock, not by attempt count. An attempt
                # count with a growing sleep has no upper bound anyone
                # can state without doing arithmetic.
                remaining = deadline - self._monotonic()
                if remaining <= 0:
                    # Parked, not abandoned: the next fetch within
                    # RESUME_WINDOW of the original request collects it.
                    self._park(reference, requested_at, resumed, run_id)
                    return FlexResult(
                        ok=False,
                        error_code=SyncErrorCode.TIMEOUT,
                        attempts=attempts,
                        not_ready_polls=not_ready,
                        requested_at=requested_at,
                        resumed_from_run_id=resumed.run_id if resumed else None,
                    )
                wait = min(backoff, remaining)
                log.info("flex statement not ready; waiting %.1fs", wait)
                await self._sleep(wait)
                backoff = min(backoff * _BACKOFF_MULTIPLIER, _MAX_SINGLE_BACKOFF_SECONDS)

    def _park(self, reference, requested_at, resumed, run_id) -> None:
        self._pending = _Pending(
            reference=reference,
            requested_at=requested_at,
            run_id=resumed.run_id if resumed else run_id,
        )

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
        return FlexResult(
            ok=True, reference=SecretStr(reference), http_status=result.http_status
        )

    async def _get_statement(
        self, client: httpx.AsyncClient, reference: SecretStr
    ) -> FlexResult:
        """Step two: collect the statement for a reference code."""
        result = await self._post(
            client,
            "/GetStatement",
            {
                "t": self._settings.ibkr_flex_token.get_secret_value(),
                # In the body, like the token. Never a query parameter.
                "q": reference.get_secret_value(),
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
        result.received_at = self._clock()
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
        step = path.lstrip("/")
        await self._pacer.wait_turn()
        started = time.monotonic()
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
                        log.warning("flex %s: response over the size ceiling", step)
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
            log.warning("flex %s: http=%d", step, exc.response.status_code)
            return FlexResult(
                ok=False,
                error_code=SyncErrorCode.HTTP_ERROR,
                http_status=exc.response.status_code,
            )
        except httpx.TimeoutException:
            log.warning("flex %s: timeout", step)
            return FlexResult(ok=False, error_code=SyncErrorCode.TIMEOUT)
        except httpx.TransportError:
            # The exception's class name, never its text: see above.
            log.warning("flex %s: network error", step)
            return FlexResult(ok=False, error_code=SyncErrorCode.NETWORK_ERROR)
        except httpx.HTTPError:
            log.warning("flex %s: unknown transport failure", step)
            return FlexResult(ok=False, error_code=SyncErrorCode.UNKNOWN)

        # Step, status, size, time, and IBKR's four-digit code when the
        # body is small enough to be an error. Never the body, the URL,
        # or anything sent.
        #
        # Enforced by tests/test_sync_logging.py::test_a_sync_logs_each_broker_step.
        from ad_journal.flex.parser import broker_error_number

        log.info(
            "flex %s: http=%d bytes=%d elapsed_ms=%d broker_code=%s",
            step,
            status,
            len(body),
            round((time.monotonic() - started) * 1000),
            broker_error_number(body.decode("utf-8", errors="replace"))
            if len(body) < 4096
            else None,
        )

        return FlexResult(
            ok=True,
            # Decoded here rather than by httpx, which would have needed
            # the whole response object to still be open.
            xml=body.decode("utf-8", errors="replace"),
            http_status=status,
        )
