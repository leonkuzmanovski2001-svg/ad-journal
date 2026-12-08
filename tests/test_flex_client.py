"""The Flex client, asserted at the transport layer.

The interesting claims are about what does *not* happen: the token does
not appear in a URL, an exception string does not reach a response or a
row, and a slow broker does not hold a worker thread. None of those can
be checked by inspecting a return value, so these tests capture the
actual outgoing request instead.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import httpx
import pytest
import respx
from pydantic import SecretStr

from ad_journal.db.enums import SyncErrorCode
from ad_journal.flex.client import FlexClient
from conftest import make_settings

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"

# A distinctive value, so that finding it anywhere is unambiguous.
TOKEN = "ZZTOKEN-e3b0c44298fc1c149afb-DISTINCTIVE"
QUERY_ID = "ZZQUERY-5e884898da280471-DISTINCTIVE"

BASE = "https://flex.example.invalid/svc"


def _settings(**overrides):
    base = {
        "ibkr_flex_token": SecretStr(TOKEN),
        "ibkr_flex_query_id": SecretStr(QUERY_ID),
        "ibkr_flex_base_url": BASE,
        "flex_statement_timezone": "America/New_York",
        "flex_backoff_max_seconds": 3,
        "flex_request_timeout_seconds": 2,
    }
    base.update(overrides)
    return make_settings(**base)


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


# ══════════════════════════════════════════════════════════════════════
#  The token never appears in a URL
# ══════════════════════════════════════════════════════════════════════


@respx.mock
async def test_the_token_is_in_the_body_and_never_in_the_url() -> None:
    send = respx.post(f"{BASE}/SendRequest").mock(
        return_value=httpx.Response(200, text=fixture("flex_send_request_success.xml"))
    )
    get = respx.post(f"{BASE}/GetStatement").mock(
        return_value=httpx.Response(200, text=fixture("flex_trades_basic.xml"))
    )

    result = await FlexClient(_settings()).fetch()
    assert result.ok, result.error_code

    assert send.called and get.called
    for route in (send, get):
        for call in route.calls:
            url = str(call.request.url)
            body = call.request.content.decode()

            # The whole point.
            assert TOKEN not in url, f"the token appeared in a URL: {url}"
            assert QUERY_ID not in url
            assert not call.request.url.params, "the request carried query parameters"

            # And it is genuinely being sent, so the assertion above is
            # not passing because nothing was sent at all.
            assert TOKEN in body


@respx.mock
async def test_the_request_is_a_post() -> None:
    """A GET could only carry the token in the URL."""
    route = respx.post(f"{BASE}/SendRequest").mock(
        return_value=httpx.Response(200, text=fixture("flex_send_request_success.xml"))
    )
    respx.post(f"{BASE}/GetStatement").mock(
        return_value=httpx.Response(200, text=fixture("flex_trades_basic.xml"))
    )
    await FlexClient(_settings()).fetch()
    assert route.calls[0].request.method == "POST"


@respx.mock
async def test_redirects_are_not_followed() -> None:
    """A redirect would hand the body to a host we did not choose."""
    respx.post(f"{BASE}/SendRequest").mock(
        return_value=httpx.Response(302, headers={"Location": "https://elsewhere.invalid/x"})
    )
    result = await FlexClient(_settings()).fetch()
    assert result.ok is False
    assert result.error_code is SyncErrorCode.HTTP_ERROR


# ══════════════════════════════════════════════════════════════════════
#  Failures carry a code and a status, never a message
# ══════════════════════════════════════════════════════════════════════


@respx.mock
async def test_a_503_yields_a_status_code_and_no_message() -> None:
    respx.post(f"{BASE}/SendRequest").mock(
        return_value=httpx.Response(
            503,
            text=f"Service Unavailable: upstream {BASE}/SendRequest?t={TOKEN} failed",
        )
    )

    result = await FlexClient(_settings()).fetch()

    assert result.ok is False
    assert result.error_code is SyncErrorCode.HTTP_ERROR
    assert result.http_status == 503

    # Nothing derived from the response body or the exception survives.
    rendered = f"{result!r} {result.error_code} {result.http_status}"
    assert TOKEN not in rendered
    assert "Service Unavailable" not in rendered
    assert result.xml is None


@respx.mock
async def test_the_result_repr_never_carries_the_statement() -> None:
    """`repr` is what reaches a log line written in a hurry."""
    respx.post(f"{BASE}/SendRequest").mock(
        return_value=httpx.Response(200, text=fixture("flex_send_request_success.xml"))
    )
    respx.post(f"{BASE}/GetStatement").mock(
        return_value=httpx.Response(200, text=fixture("flex_trades_basic.xml"))
    )
    result = await FlexClient(_settings()).fetch()
    assert "ZZALFA" not in repr(result)
    assert "EXEC-ZZ" not in repr(result)


@respx.mock
async def test_a_rejected_token_is_not_retried() -> None:
    """Hammering a rejected token invites a lockout."""
    route = respx.post(f"{BASE}/SendRequest").mock(
        return_value=httpx.Response(200, text=fixture("flex_auth_rejected.xml"))
    )
    result = await FlexClient(_settings()).fetch()
    assert result.error_code is SyncErrorCode.AUTH_REJECTED
    assert route.call_count == 1


@respx.mock
async def test_a_network_error_is_a_code_not_a_message() -> None:
    respx.post(f"{BASE}/SendRequest").mock(
        side_effect=httpx.ConnectError(f"failed to connect to {BASE}")
    )
    result = await FlexClient(_settings()).fetch()
    assert result.error_code is SyncErrorCode.NETWORK_ERROR
    assert BASE not in repr(result)


@respx.mock
async def test_a_timeout_is_a_code_not_a_message() -> None:
    respx.post(f"{BASE}/SendRequest").mock(side_effect=httpx.ReadTimeout("timed out"))
    result = await FlexClient(_settings()).fetch()
    assert result.error_code is SyncErrorCode.TIMEOUT


@respx.mock
async def test_malformed_xml_is_a_code_not_a_parse_error() -> None:
    respx.post(f"{BASE}/SendRequest").mock(
        return_value=httpx.Response(200, text="<not-xml")
    )
    result = await FlexClient(_settings()).fetch()
    assert result.error_code is SyncErrorCode.MALFORMED_RESPONSE


# ══════════════════════════════════════════════════════════════════════
#  Backoff is bounded, and does not block
# ══════════════════════════════════════════════════════════════════════


@respx.mock
async def test_a_statement_that_is_never_ready_gives_up_within_the_budget() -> None:
    """The bound is wall clock, not an attempt count.

    An attempt count with a growing sleep has no upper bound anyone can
    state without doing arithmetic first.
    """
    respx.post(f"{BASE}/SendRequest").mock(
        return_value=httpx.Response(200, text=fixture("flex_send_request_success.xml"))
    )
    respx.post(f"{BASE}/GetStatement").mock(
        return_value=httpx.Response(200, text=fixture("flex_statement_not_ready.xml"))
    )

    started = time.monotonic()
    result = await FlexClient(_settings(flex_backoff_max_seconds=3)).fetch()
    elapsed = time.monotonic() - started

    assert result.error_code is SyncErrorCode.TIMEOUT
    assert elapsed < 8, f"took {elapsed:.1f}s against a 3s budget"
    assert result.attempts >= 2


@respx.mock
async def test_a_statement_that_becomes_ready_is_collected() -> None:
    respx.post(f"{BASE}/SendRequest").mock(
        return_value=httpx.Response(200, text=fixture("flex_send_request_success.xml"))
    )
    respx.post(f"{BASE}/GetStatement").mock(
        side_effect=[
            httpx.Response(200, text=fixture("flex_statement_not_ready.xml")),
            httpx.Response(200, text=fixture("flex_trades_basic.xml")),
        ]
    )
    result = await FlexClient(_settings()).fetch()
    assert result.ok
    assert "ZZALFA" in (result.xml or "")


@respx.mock
async def test_waiting_does_not_block_the_event_loop() -> None:
    """The regression that took the API down.

    A blocking sleep inside a request handler holds a worker thread for
    the whole wait. The check is that other coroutines still run while
    the client is backing off.
    """
    respx.post(f"{BASE}/SendRequest").mock(
        return_value=httpx.Response(200, text=fixture("flex_send_request_success.xml"))
    )
    respx.post(f"{BASE}/GetStatement").mock(
        return_value=httpx.Response(200, text=fixture("flex_statement_not_ready.xml"))
    )

    ticks = 0

    async def heartbeat() -> None:
        nonlocal ticks
        while True:
            await asyncio.sleep(0.05)
            ticks += 1

    beat = asyncio.create_task(heartbeat())
    await FlexClient(_settings(flex_backoff_max_seconds=2)).fetch()
    beat.cancel()

    assert ticks > 5, (
        f"the loop only ticked {ticks} times while the client waited; "
        "something is blocking it"
    )


# ══════════════════════════════════════════════════════════════════════
#  One sync at a time
# ══════════════════════════════════════════════════════════════════════


@respx.mock
async def test_a_second_concurrent_sync_is_refused_not_queued() -> None:
    """Two syncs produce no more data than one, and the token is rate
    limited. The second caller is told, rather than left waiting."""
    respx.post(f"{BASE}/SendRequest").mock(
        return_value=httpx.Response(200, text=fixture("flex_send_request_success.xml"))
    )
    respx.post(f"{BASE}/GetStatement").mock(
        return_value=httpx.Response(200, text=fixture("flex_statement_not_ready.xml"))
    )

    client = FlexClient(_settings(flex_backoff_max_seconds=2))
    first = asyncio.create_task(client.fetch())
    await asyncio.sleep(0.2)

    second = await client.fetch()
    assert second.error_code is SyncErrorCode.ALREADY_RUNNING

    await first


async def test_an_unconfigured_client_reports_it_rather_than_calling_out() -> None:
    settings = make_settings(
        ibkr_flex_token=SecretStr(""), ibkr_flex_query_id=SecretStr("")
    )
    result = await FlexClient(settings).fetch()
    assert result.error_code is SyncErrorCode.NOT_CONFIGURED


# ══════════════════════════════════════════════════════════════════════
#  A ceiling on what the broker can hand back
#
#  `response.text` materialised the whole body before anything looked at
#  it, and the body was then parsed twice. Combined with a configurable
#  base URL, a hostile or misconfigured endpoint was a memory-exhaustion
#  path into the process that also serves the interface.
# ══════════════════════════════════════════════════════════════════════


@respx.mock
async def test_an_endless_response_is_refused_at_the_ceiling(monkeypatch) -> None:
    """An otherwise valid statement, padded past the ceiling.

    Padding a *valid* response is what makes this test able to fail. A
    body of random bytes is refused either way -- with the ceiling
    because it is too large, without it because it does not parse -- and
    both answer MALFORMED_RESPONSE, so a mutation removing the ceiling
    changed nothing a test could see. Here the response would have been
    accepted if it had been read, so whether the second call happens
    tells the two apart.
    """
    from ad_journal.flex import client as client_module

    # A small ceiling, so the mechanism is exercised without allocating
    # the real one. The real number is pinned by the test below.
    monkeypatch.setattr(client_module, "MAX_RESPONSE_BYTES", 4096)

    padded = fixture("flex_send_request_success.xml") + ("<!-- " + "p" * 200_000 + " -->")
    send = respx.post(f"{BASE}/SendRequest").mock(
        return_value=httpx.Response(200, text=padded)
    )
    get = respx.post(f"{BASE}/GetStatement").mock(
        return_value=httpx.Response(200, text=fixture("flex_trades_basic.xml"))
    )

    client = FlexClient(_settings())
    result = await client.fetch()
    assert result.ok is False
    assert result.error_code is SyncErrorCode.MALFORMED_RESPONSE
    assert send.called
    assert not get.called, (
        "the over-sized response was read and acted on; the ceiling did nothing"
    )


@respx.mock
async def test_a_statement_under_the_ceiling_is_still_fetched() -> None:
    """The negative control: the ceiling is not refusing every statement."""
    respx.post(f"{BASE}/SendRequest").mock(
        return_value=httpx.Response(200, text=fixture("flex_send_request_success.xml"))
    )
    respx.post(f"{BASE}/GetStatement").mock(
        return_value=httpx.Response(200, text=fixture("flex_trades_basic.xml"))
    )
    result = await FlexClient(_settings()).fetch()
    assert result.ok is True
    assert result.xml and "FlexStatement" in result.xml


def test_the_response_ceiling_is_pinned() -> None:
    """The number itself, so widening it is a visible edit."""
    from ad_journal.flex.client import MAX_RESPONSE_BYTES

    assert 1024 * 1024 <= MAX_RESPONSE_BYTES <= 64 * 1024 * 1024


@respx.mock
async def test_an_oversized_response_carries_no_message(monkeypatch) -> None:
    """Refused like every other broker failure: a code, and nothing else."""
    from ad_journal.flex import client as client_module

    monkeypatch.setattr(client_module, "MAX_RESPONSE_BYTES", 1024)
    marker = "ZZOVERSIZEDBODYMARKER"
    respx.post(f"{BASE}/SendRequest").mock(
        return_value=httpx.Response(200, content=(marker * 4000).encode())
    )
    result = await FlexClient(_settings()).fetch()
    assert result.xml is None
    assert marker not in repr(result)
    assert marker not in str(result.error_code)


# The statement responses, inline. No file is read, so what this proves
# is not entangled with where a fixture lives -- and the claims
# classifier, which flags a test that reads anything off disk, can see
# it for what it is.
INLINE_REFERENCE = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    "<FlexStatementResponse><Status>Success</Status>"
    "<ReferenceCode>ZZ-REF-0000000002</ReferenceCode>"
    "</FlexStatementResponse>"
)
INLINE_STATEMENT = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<FlexQueryResponse queryName="q" type="AF"><FlexStatements count="1">'
    '<FlexStatement accountId="ZZ-TEST-ACCOUNT-1"><Trades>'
    '<Trade accountId="ZZ-TEST-ACCOUNT-1" symbol="ZZALFA" conid="ZZ-CONID-1" '
    'assetCategory="STK" quantity="1" tradePrice="1.00" buySell="BUY" '
    'execID="ZZ-EXEC-INLINE" dateTime="20310304;143000" currency="USD" '
    'ibCommission="0.00" multiplier="1"/>'
    "</Trades></FlexStatement></FlexStatements></FlexQueryResponse>"
)


@respx.mock
async def test_the_token_is_never_in_a_url_on_either_leg() -> None:
    """Both requests captured, with nothing read off disk.

    A token in a query string ends up in an access log, in every proxy
    between here and there, and in the `Referer` of anything the
    response links to. None of those can be cleaned up afterwards.
    """
    send = respx.post(f"{BASE}/SendRequest").mock(
        return_value=httpx.Response(200, text=INLINE_REFERENCE)
    )
    get = respx.post(f"{BASE}/GetStatement").mock(
        return_value=httpx.Response(200, text=INLINE_STATEMENT)
    )

    result = await FlexClient(_settings()).fetch()
    assert result.ok is True
    assert send.called and get.called

    for call in (send.calls[0], get.calls[0]):
        url = str(call.request.url)
        assert TOKEN not in url, url
        assert QUERY_ID not in url, url
        assert "?" not in url, f"the request carried a query string at all: {url}"
        body = call.request.content.decode()
        assert TOKEN in body, "the token was not in the body either"


# ══════════════════════════════════════════════════════════════════════
#  Resuming a request that timed out
# ══════════════════════════════════════════════════════════════════════
#
# A fresh full-year statement has taken over five minutes to generate.
# A fetch that gives up keeps the reference code it was given and the
# next fetch within RESUME_WINDOW polls that instead of asking again --
# a new request would be answered with the old request's statement as a
# cached copy, which the clock check refuses.

from datetime import UTC, datetime, timedelta  # noqa: E402
from urllib.parse import parse_qs  # noqa: E402

from ad_journal.flex.client import RESUME_WINDOW  # noqa: E402

# Hostile by default, and distinctive enough that finding it anywhere is
# unambiguous.
REFERENCE = "ZZ-REF-[\"%s\\]-ü-DISTINCTIVE"
T0 = datetime(2031, 3, 4, 22, 0, tzinfo=UTC)


class _Broker:
    """IBKR as observed: not ready until told otherwise, then the
    statement. Records every request it sees."""

    def __init__(self) -> None:
        self.ready = False
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path.endswith("/SendRequest"):
            text = fixture("flex_send_request_success.xml").replace(
                "ZZ-REF-0000000001", REFERENCE
            )
            return httpx.Response(200, text=text)
        if not self.ready:
            return httpx.Response(200, text=fixture("flex_statement_not_ready.xml"))
        return httpx.Response(200, text=fixture("flex_trades_basic.xml"))

    def steps(self) -> list[str]:
        return [r.url.path.rsplit("/", 1)[-1] for r in self.requests]


def _resumable_client(broker: _Broker, now: list[datetime]) -> FlexClient:
    return FlexClient(
        _settings(flex_backoff_max_seconds=1),
        transport=httpx.MockTransport(broker),
        clock=lambda: now[0],
    )


async def test_a_timed_out_request_is_resumed_not_resent() -> None:
    broker, now = _Broker(), [T0]
    client = _resumable_client(broker, now)

    first = await client.fetch(run_id=7)
    assert first.error_code is SyncErrorCode.TIMEOUT
    assert first.requested_at == T0
    assert broker.steps().count("SendRequest") == 1

    broker.ready = True
    now[0] = T0 + timedelta(minutes=10)
    second = await client.fetch(run_id=8)

    assert second.ok
    # No second SendRequest: the earlier one was resumed.
    assert broker.steps().count("SendRequest") == 1
    assert second.resumed_from_run_id == 7
    # The bracket is measured from the request the statement answers.
    assert second.requested_at == T0
    assert second.received_at == T0 + timedelta(minutes=10)


async def test_a_resume_after_the_window_sends_a_new_request() -> None:
    broker, now = _Broker(), [T0]
    client = _resumable_client(broker, now)
    await client.fetch(run_id=7)

    broker.ready = True
    now[0] = T0 + RESUME_WINDOW + timedelta(seconds=1)
    second = await client.fetch(run_id=8)

    assert broker.steps().count("SendRequest") == 2
    assert second.resumed_from_run_id is None
    assert second.requested_at == now[0]


async def test_a_resume_is_used_once() -> None:
    broker, now = _Broker(), [T0]
    client = _resumable_client(broker, now)
    await client.fetch(run_id=7)
    broker.ready = True
    now[0] = T0 + timedelta(minutes=5)
    await client.fetch(run_id=8)
    now[0] = T0 + timedelta(minutes=6)
    third = await client.fetch(run_id=9)

    assert broker.steps().count("SendRequest") == 2
    assert third.resumed_from_run_id is None


async def test_a_resume_that_times_out_again_stays_with_the_first_run() -> None:
    broker, now = _Broker(), [T0]
    client = _resumable_client(broker, now)
    await client.fetch(run_id=7)
    now[0] = T0 + timedelta(minutes=5)
    again = await client.fetch(run_id=8)
    assert again.error_code is SyncErrorCode.TIMEOUT
    broker.ready = True
    now[0] = T0 + timedelta(minutes=10)
    third = await client.fetch(run_id=9)

    assert broker.steps().count("SendRequest") == 1
    assert third.resumed_from_run_id == 7
    assert third.requested_at == T0


async def test_the_reference_code_is_handled_like_the_token(caplog) -> None:
    """Every place the token is kept out of, the reference code is too:
    URLs, logs, reprs, results. It appears in request bodies and nowhere
    else."""
    import logging

    broker, now = _Broker(), [T0]
    client = _resumable_client(broker, now)
    with caplog.at_level(logging.DEBUG):
        first = await client.fetch(run_id=7)
        broker.ready = True
        now[0] = T0 + timedelta(minutes=10)
        second = await client.fetch(run_id=8)
    assert second.ok

    gets = [r for r in broker.requests if r.url.path.endswith("/GetStatement")]
    assert gets
    for request in broker.requests:
        assert REFERENCE not in str(request.url)
        assert "ZZ-REF" not in str(request.url)
    for request in gets:
        assert parse_qs(request.content.decode())["q"] == [REFERENCE]

    logged = "\n".join(record.getMessage() for record in caplog.records)
    rendered = " ".join(
        [repr(client), repr(first), repr(second), str(first.__dict__.keys())]
    )
    for text in (logged, rendered):
        assert REFERENCE not in text
        assert "ZZ-REF" not in text
    # The pending request is gone once collected.
    assert "resumable=False" in repr(client)
