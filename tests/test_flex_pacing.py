"""How the Flex client spends IBKR's rate limit, and what it does when hit.

Once, a resume polled 0.2 s after the previous run's last poll
and IBKR answered 1018 -- "Too many requests have been made from this
token" -- which the client reported as a rejected token and answered by
dropping the request it had parked. IBKR's documented limit is one
request a second and ten a minute per token.

These run the client's real limits (marked `real_pacing`) on a fake
clock that only moves when the client sleeps, so the timing is exact
and nothing actually waits.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from ad_journal.db.enums import SyncErrorCode
from ad_journal.flex import client as flex_client
from ad_journal.flex.client import (
    BUSY_CODES,
    MAX_REQUESTS_PER_MINUTE,
    MIN_REQUEST_GAP_SECONDS,
    QUERY_ERROR_CODES,
    RATE_LIMIT_CODES,
    REFERENCE_ERROR_CODES,
    RESUME_FIRST_POLL_DELAY_SECONDS,
    STATEMENT_NOT_READY,
    TOKEN_ERROR_CODES,
    FlexClient,
)
from ad_journal.flex.clock import explain_refusal
from ad_journal.flex.parser import _classify_error
from test_flex_client import _settings, fixture

T0 = datetime(2031, 3, 4, 22, 0, tzinfo=UTC)


def _error(code: str) -> str:
    return (
        '<FlexStatementResponse timestamp="04 March, 2031 05:00 PM EST">'
        f"<Status>Fail</Status><ErrorCode>{code}</ErrorCode>"
        "<ErrorMessage>[\"%s\\] ü</ErrorMessage></FlexStatementResponse>"
    )


class _FakeTime:
    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += max(0.0, seconds)

    def clock(self) -> datetime:
        return T0 + timedelta(seconds=self.now)


class _Broker:
    """Answers GetStatement from a script; records when each request came."""

    def __init__(self, time: _FakeTime, polls: list[str]) -> None:
        self.time = time
        self.polls = list(polls)
        self.at: list[tuple[str, float]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        step = request.url.path.rsplit("/", 1)[-1]
        self.at.append((step, self.time.now))
        if step == "SendRequest":
            return httpx.Response(200, text=fixture("flex_send_request_success.xml"))
        answer = self.polls.pop(0) if self.polls else "ready"
        if answer == "ready":
            return httpx.Response(200, text=fixture("flex_trades_basic.xml"))
        return httpx.Response(200, text=_error(answer))


def _client(time: _FakeTime, broker: _Broker, **settings) -> FlexClient:
    return FlexClient(
        _settings(**settings),
        transport=httpx.MockTransport(broker),
        clock=time.clock,
        monotonic=time.monotonic,
        sleep=time.sleep,
    )


# ══════════════════════════════════════════════════════════════════════
#  The codes
# ══════════════════════════════════════════════════════════════════════

DOCUMENTED = {str(code) for code in range(1001, 1022)} - {"1002"}
GROUPS = {
    SyncErrorCode.AUTH_REJECTED: TOKEN_ERROR_CODES,
    SyncErrorCode.RATE_LIMITED: RATE_LIMIT_CODES,
    SyncErrorCode.REFERENCE_INVALID: REFERENCE_ERROR_CODES,
    SyncErrorCode.BROKER_BUSY: BUSY_CODES,
    SyncErrorCode.QUERY_REJECTED: QUERY_ERROR_CODES,
    SyncErrorCode.STATEMENT_NOT_READY: frozenset({STATEMENT_NOT_READY}),
}


def test_every_documented_code_has_one_group() -> None:
    """IBKR documents 1001 and 1003 to 1021. Each in exactly one group."""
    for code in DOCUMENTED:
        owners = [outcome for outcome, codes in GROUPS.items() if code in codes]
        assert len(owners) == 1, (code, owners)
    assert set().union(*GROUPS.values()) == DOCUMENTED


@pytest.mark.parametrize("outcome", list(GROUPS), ids=lambda o: o.value)
def test_each_group_is_reported_as_itself(outcome) -> None:
    for code in GROUPS[outcome]:
        assert _classify_error(code) is outcome, code


def test_a_rate_limit_is_not_reported_as_the_token() -> None:
    assert _classify_error("1018") is SyncErrorCode.RATE_LIMITED
    text = explain_refusal(SyncErrorCode.RATE_LIMITED, None, None)
    assert "not a problem with the token" in text
    assert "stays parked" in text


# ══════════════════════════════════════════════════════════════════════
#  Pacing
# ══════════════════════════════════════════════════════════════════════


@pytest.mark.real_pacing
async def test_no_two_requests_are_closer_than_the_gap() -> None:
    time = _FakeTime()
    broker = _Broker(time, [STATEMENT_NOT_READY] * 8)
    result = await _client(time, broker, flex_backoff_max_seconds=300).fetch()
    assert result.ok
    moments = [at for _, at in broker.at]
    gaps = [b - a for a, b in zip(moments, moments[1:])]
    assert min(gaps) >= MIN_REQUEST_GAP_SECONDS
    assert MIN_REQUEST_GAP_SECONDS >= 2 * 1.0, "IBKR allows one a second; keep double the margin"


@pytest.mark.real_pacing
async def test_no_minute_holds_more_than_the_budget() -> None:
    time = _FakeTime()
    broker = _Broker(time, [STATEMENT_NOT_READY] * 30)
    await _client(time, broker, flex_backoff_max_seconds=600).fetch()
    moments = [at for _, at in broker.at]
    busiest = max(sum(1 for m in moments if t - 60 < m <= t) for t in moments)
    assert busiest <= MAX_REQUESTS_PER_MINUTE
    assert MAX_REQUESTS_PER_MINUTE <= 6, "IBKR allows ten a minute; keep a margin"


@pytest.mark.real_pacing
async def test_the_backoff_grows_past_the_old_cap_and_the_ceiling_governs() -> None:
    time = _FakeTime()
    broker = _Broker(time, [STATEMENT_NOT_READY] * 1000)
    result = await _client(time, broker, flex_backoff_max_seconds=300).fetch()
    assert result.error_code is SyncErrorCode.TIMEOUT
    moments = [at for _, at in broker.at]
    gaps = [b - a for a, b in zip(moments, moments[1:])]
    assert max(gaps) > 15, "the backoff never grew past the old 15 s cap"
    assert moments[-1] <= 300 + 60
    # Five minutes of a slow generation now costs thirteen requests, not
    # the twenty-five that tripped the limit.
    assert len(broker.at) <= 13


@pytest.mark.real_pacing
async def test_a_resume_waits_before_its_first_poll() -> None:
    time = _FakeTime()
    broker = _Broker(time, [STATEMENT_NOT_READY] * 1000)
    client = _client(time, broker, flex_backoff_max_seconds=30)
    assert (await client.fetch(run_id=2)).error_code is SyncErrorCode.TIMEOUT
    last = broker.at[-1][1]
    broker.polls = []  # ready now
    resumed = await client.fetch(run_id=3)
    assert resumed.ok and resumed.resumed_from_run_id == 2
    assert [step for step, _ in broker.at].count("SendRequest") == 1
    assert broker.at[-1][1] - last >= RESUME_FIRST_POLL_DELAY_SECONDS


# ══════════════════════════════════════════════════════════════════════
#  What happens to a parked request
# ══════════════════════════════════════════════════════════════════════


async def _parked(code: str):
    time = _FakeTime()
    broker = _Broker(time, [STATEMENT_NOT_READY] * 3)
    client = _client(time, broker, flex_backoff_max_seconds=3)
    assert (await client.fetch(run_id=2)).error_code is SyncErrorCode.TIMEOUT
    broker.polls = [code]
    answered = await client.fetch(run_id=3)
    broker.polls = []
    after = await client.fetch(run_id=4)
    sends = [step for step, _ in broker.at].count("SendRequest")
    return answered, after, sends


@pytest.mark.parametrize("code, outcome", [("1018", SyncErrorCode.RATE_LIMITED), ("1009", SyncErrorCode.BROKER_BUSY)])
async def test_a_rate_limit_or_a_busy_broker_keeps_the_parked_request(code, outcome) -> None:
    answered, after, sends = await _parked(code)
    assert answered.error_code is outcome
    # Still parked: the next fetch resumed it rather than asking again.
    assert after.ok and after.resumed_from_run_id == 2
    assert sends == 1


async def test_an_invalid_reference_drops_the_parked_request() -> None:
    answered, after, sends = await _parked("1017")
    assert answered.error_code is SyncErrorCode.REFERENCE_INVALID
    assert after.resumed_from_run_id is None
    assert sends == 2


@pytest.mark.real_pacing
def test_the_pacing_constants_are_the_ones_documented() -> None:
    """The values the README and the docstrings state."""
    assert flex_client.MIN_REQUEST_GAP_SECONDS == 2.0
    assert flex_client.MAX_REQUESTS_PER_MINUTE == 6
    assert flex_client.RESUME_FIRST_POLL_DELAY_SECONDS == 15.0
    assert flex_client._MAX_SINGLE_BACKOFF_SECONDS == 60.0
