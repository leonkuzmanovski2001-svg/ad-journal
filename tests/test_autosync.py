"""When the Activity sync runs: from the Sync button and on opening, one rule.

It runs unless, today, a sync succeeded and covered through the last
trading day, or today's statement was already refused as a cached copy
(IBKR sends one fresh statement per query per day; every later request
gets that copy, so nothing can succeed until tomorrow). Any other
failure -- a rejected token or IP address, a timeout, a rate limit, any
other refusal -- never blocks a retry.

Found in use: the sync on opening was refused for the token's IP
restriction, and the window opened again minutes later said
"auto-sync not due: ran_today". A failed run had counted as the day's.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest
from pydantic import SecretStr

from ad_journal.db.enums import SyncErrorCode, SyncStatus
from ad_journal.db.models import SyncRun
from ad_journal.desktop.bridge import Bridge
from ad_journal.services.autosync import (
    CACHED,
    COVERED,
    NONE_TODAY,
    NOT_COVERED,
    RETRY,
    Decision,
    Run,
    decide,
    flex_decision,
    last_trading_day,
    todays,
)
from conftest import TEST_SYNC_SECRET, AppWindow
from dialects import every_dialect_async  # noqa: F401 -- a fixture
from test_capture import Recorder
from test_expirations import _Serves
from test_ingest_and_matching import fixture_xml
from test_ranges import journal_on
from test_statement_clock import _flex, _journal

BERLIN = ZoneInfo("Europe/Berlin")
DAY = date(2031, 11, 18)  # a Tuesday
MONDAY = date(2031, 11, 17)
FLEX = {
    "ibkr_flex_token": SecretStr("ZZ-TEST-TOKEN"),
    "ibkr_flex_query_id": SecretStr("ZZ-TEST-QUERY"),
    "flex_statement_timezone": "America/New_York",
}


def at(hour: int, minute: int = 0, day: date = DAY) -> datetime:
    return datetime.combine(day, time(hour, minute), tzinfo=BERLIN)


def run(hour: int, status=SyncStatus.FAILED, code=SyncErrorCode.AUTH_REJECTED, to=None, day=DAY) -> Run:
    return Run(at(hour, day=day), status, code, to)


OK = dict(status=SyncStatus.OK, code=SyncErrorCode.NONE)


def rule(*runs: Run, now: datetime = at(14)) -> tuple[bool, str]:
    decision, _ = flex_decision(todays(list(runs), now, BERLIN), now.astimezone(BERLIN).date())
    return decision.due, decision.reason


# ══════════════════════════════════════════════════════════════════════
#  The rule
# ══════════════════════════════════════════════════════════════════════


def test_the_last_trading_day_is_the_last_weekday_before_today() -> None:
    assert last_trading_day(DAY) == MONDAY
    assert last_trading_day(date(2031, 11, 24)) == date(2031, 11, 21)  # Monday -> Friday
    assert last_trading_day(date(2031, 11, 23)) == date(2031, 11, 21)  # Sunday -> Friday


def test_nothing_run_today_runs() -> None:
    assert rule() == (True, NONE_TODAY)
    assert rule(run(9, day=DAY - timedelta(days=1), **OK, to=MONDAY)) == (True, NONE_TODAY)


@pytest.mark.parametrize(
    "status,code",
    [
        (SyncStatus.FAILED, SyncErrorCode.AUTH_REJECTED),
        (SyncStatus.TIMEOUT, SyncErrorCode.TIMEOUT),
        (SyncStatus.FAILED, SyncErrorCode.RATE_LIMITED),
        (SyncStatus.FAILED, SyncErrorCode.NETWORK_ERROR),
        (SyncStatus.FAILED, SyncErrorCode.STATEMENT_CLOCK_UNVERIFIED),
        (SyncStatus.FAILED, SyncErrorCode.QUERY_REJECTED),
    ],
)
def test_a_failure_never_blocks_a_retry(status, code) -> None:
    assert rule(run(9, status=status, code=code)) == (True, RETRY)
    assert rule(run(9, status=status, code=code), run(10, status=status, code=code)) == (True, RETRY)


def test_a_cached_refusal_blocks_until_tomorrow() -> None:
    assert rule(run(9, code=SyncErrorCode.STATEMENT_CACHED)) == (False, CACHED)
    # ...and only the latest run counts: a cached refusal followed by a
    # failure of another kind is retried.
    assert rule(run(9, code=SyncErrorCode.STATEMENT_CACHED), run(10)) == (True, RETRY)
    assert rule(run(9, code=SyncErrorCode.STATEMENT_CACHED), now=at(9, day=DAY + timedelta(days=1))) == (
        True,
        NONE_TODAY,
    )


def test_a_success_covering_the_last_trading_day_blocks() -> None:
    assert rule(run(9, **OK, to=MONDAY)) == (False, COVERED)
    # A later failure does not undo it.
    assert rule(run(9, **OK, to=MONDAY), run(10)) == (False, COVERED)
    # One that named no days is taken as covering: asking again could
    # only be refused as cached.
    assert rule(run(9, **OK, to=None)) == (False, COVERED)


def test_a_success_that_ends_before_the_last_trading_day_runs_again() -> None:
    assert rule(run(9, **OK, to=MONDAY - timedelta(days=3))) == (True, NOT_COVERED)


def test_today_is_the_display_zones_today() -> None:
    """21:30 UTC on the 17th is 22:30 on the 17th in Berlin: yesterday.
    And 23:30 UTC on the 17th is already the 18th there: today."""
    yesterday = Run(datetime(2031, 11, 17, 21, 30, tzinfo=UTC), SyncStatus.OK, SyncErrorCode.NONE, MONDAY)
    today = Run(datetime(2031, 11, 17, 23, 30, tzinfo=UTC), SyncStatus.OK, SyncErrorCode.NONE, MONDAY)
    assert rule(yesterday, now=at(12)) == (True, NONE_TODAY)
    assert rule(today, now=at(12)) == (False, COVERED)


def opening(now: datetime, flex: Decision, **kw) -> tuple[bool, str]:
    kw = {"configured": True, "running": False, **kw}
    decision = decide(now=now, tz=BERLIN, flex=flex, **kw)
    return decision.due, decision.reason


def test_on_opening_the_same_rule_and_not_before_eleven() -> None:
    assert opening(at(10, 59), Decision(True, NONE_TODAY)) == (False, "before_11")
    assert opening(at(11, 0), Decision(True, NONE_TODAY)) == (True, "due")
    assert opening(at(14), Decision(True, RETRY)) == (True, "due")
    assert opening(at(14), Decision(False, COVERED)) == (False, COVERED)
    assert opening(at(14), Decision(False, CACHED)) == (False, CACHED)


def test_not_when_unconfigured_or_already_running() -> None:
    assert opening(at(14), Decision(True, NONE_TODAY), configured=False) == (False, "not_configured")
    assert opening(at(14), Decision(True, NONE_TODAY), running=True) == (False, "running")


# ══════════════════════════════════════════════════════════════════════
#  Through the status the window reads
# ══════════════════════════════════════════════════════════════════════


@pytest.mark.parametrize(
    "status,code,to,due,reason",
    [
        (SyncStatus.OK, SyncErrorCode.NONE, MONDAY, False, COVERED),
        (SyncStatus.OK, SyncErrorCode.NONE, MONDAY - timedelta(days=4), True, NOT_COVERED),
        (SyncStatus.FAILED, SyncErrorCode.STATEMENT_CACHED, None, False, CACHED),
        (SyncStatus.FAILED, SyncErrorCode.AUTH_REJECTED, None, True, RETRY),
        (SyncStatus.TIMEOUT, SyncErrorCode.TIMEOUT, None, True, RETRY),
        (SyncStatus.FAILED, SyncErrorCode.RATE_LIMITED, None, True, RETRY),
    ],
    ids=["covered", "not_covered", "cached", "auth_rejected", "timeout", "rate_limited"],
)
def test_the_status_applies_the_rule_to_a_morning_run(every_dialect_async, status, code, to, due, reason) -> None:
    morning = SyncRun(started_at=at(9).astimezone(UTC), status=status, error_code=code, statement_to_date=to)
    with journal_on(every_dialect_async, [morning], zone="Europe/Berlin", at=at(12), **FLEX) as client:
        body = client.get("/api/sync/status").json()
    assert (body["flex_due"], body["flex_reason"]) == (due, reason)
    assert (body["auto_sync_due"], body["auto_sync_reason"]) == (due, "due" if due else reason)
    assert body["last_trading_day"] == str(MONDAY)
    assert body["today_run"]["time"] == "09:00"


def test_the_status_says_yes_after_eleven_with_nothing_run_today(every_dialect_async) -> None:
    yesterday = SyncRun(
        started_at=at(9, day=DAY - timedelta(days=1)).astimezone(UTC),
        status=SyncStatus.OK,
        error_code=SyncErrorCode.NONE,
    )
    with journal_on(every_dialect_async, [yesterday], zone="Europe/Berlin", at=at(12), **FLEX) as client:
        body = client.get("/api/sync/status").json()
    assert (body["auto_sync_due"], body["auto_sync_reason"]) == (True, "due")
    assert (body["flex_due"], body["today_run"]) == (True, None)


# ══════════════════════════════════════════════════════════════════════
#  The bug as found: a failed morning sync, then Sync
# ══════════════════════════════════════════════════════════════════════


def window_over(client, tmp_path: Path) -> tuple[Bridge, list[str]]:
    """The desktop bridge, talking to the real server through its client."""
    import logging

    asked: list[str] = []

    def forward(request: httpx.Request) -> httpx.Response:
        asked.append(f"{request.method} {request.url.path}")
        headers = {k: v for k, v in request.headers.items() if k.lower() == "x-sync-secret"}
        answer = client.request(request.method, request.url.path, headers=headers, content=request.content)
        return httpx.Response(answer.status_code, content=answer.content, headers={"content-type": "application/json"})

    log = logging.getLogger("test_autosync")
    log.handlers[:] = [Recorder()]
    log.propagate = False
    bridge = Bridge("http://127.0.0.1:9", lambda: TEST_SYNC_SECRET, 1, log, result_path=tmp_path / "r.json")
    bridge._attach(AppWindow())
    bridge._transport = httpx.MockTransport(forward)
    return bridge, asked


def test_a_failed_morning_sync_followed_by_a_sync_press_runs_flex_again(tmp_path: Path) -> None:
    rejected = fixture_xml("flex_auth_rejected.xml")
    basic = fixture_xml("flex_trades_basic.xml")
    with _journal(tmp_path) as client:
        bridge, asked = window_over(client, tmp_path)

        # The morning: refused for the token's IP restriction.
        client.app_ref.state.flex_client = _flex(
            client.settings, lambda request: httpx.Response(200, text=rejected), [datetime.now(UTC)]
        )
        morning = bridge.sync()
        assert asked.count("POST /api/sync/flex") == 1
        assert morning["sections"][1]["lines"][-1]["text"] == "Refused: IBKR refused the Flex token."
        status = client.get("/api/sync/status").json()
        assert (status["flex_due"], status["flex_reason"]) == (True, RETRY)

        # The IP address added in Client Portal; Sync pressed.
        # Asked just before the fixture statement's whenGenerated (17:00 in
        # New York on 4 March 2031), as the other statement tests ask.
        requested = datetime(2031, 3, 4, 22, 0, tzinfo=UTC) - timedelta(seconds=8)
        client.app_ref.state.flex_client = _flex(client.settings, _Serves(basic), [requested])
        pressed = bridge.sync()
        assert asked.count("POST /api/sync/flex") == 2
        flex = [line["text"] for line in pressed["sections"][1]["lines"]]
        assert flex[0].startswith("Ran again: today's run at ") and "IBKR refused the Flex token." in flex[0]
        assert any(text.startswith("Ran: ") for text in flex), flex
