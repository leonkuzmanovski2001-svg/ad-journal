"""Recovering a statement an earlier run asked for and never received.

Once, run 2 asked for a statement and gave up after 300 s; its
resume was rate-limited, and the day's statement was lost: any new
request would be answered with the statement run 2 started, dated before
the new request, and refused as cached. Run 2's request time was on its
row the whole time. A statement generated after it and received now is
bracketed by our own clock as surely as a fresh one -- just more widely
-- so within ad_journal.flex.clock.RECOVERY_WINDOW it is accepted, and
recorded as answering run 2. The reference code is never stored.
"""

from __future__ import annotations

import sqlite3
from datetime import timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx

from ad_journal.flex.clock import CLOCK_SKEW_MAX, RECOVERY_WINDOW, EarlierRequest, recover_from_earlier
from test_ingest_and_matching import fixture_xml
from test_statement_clock import GENERATED, NEW_YORK, _flex, _journal, _post_sync

RATE_LIMIT = (
    '<FlexStatementResponse timestamp="04 March, 2031 05:00 PM EST"><Status>Fail</Status>'
    "<ErrorCode>1018</ErrorCode><ErrorMessage>Too many requests [\"%s\\] ü</ErrorMessage>"
    "</FlexStatementResponse>"
)

# Run 1 asks a minute before the fixture's statement is generated (22:00
# UTC) and gives up.
RUN_1_ASKS = GENERATED - timedelta(minutes=1)


class _Broker:
    """Never ready while `ready` is False. Once ready, the statement --
    after `waits` not-ready answers per request (0: a cached copy)."""

    def __init__(self, statement: str | None = None) -> None:
        self.ready = False
        self.waits = 0
        self._left = 0
        self.statement = statement or fixture_xml("flex_trades_basic.xml")
        self.rate_limited = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/SendRequest"):
            self._left = self.waits
            return httpx.Response(200, text=fixture_xml("flex_send_request_success.xml"))
        if self.rate_limited:
            return httpx.Response(200, text=RATE_LIMIT)
        if not self.ready or self._left:
            self._left = max(0, self._left - 1)
            return httpx.Response(200, text=fixture_xml("flex_statement_not_ready.xml"))
        return httpx.Response(200, text=self.statement)


def _restart_then_ask(tmp_path: Path, after: timedelta, *, waits: int = 0, first_ok: bool = False, statement: str | None = None):
    """Run 1 times out (or, with first_ok, succeeds); the process
    restarts; run 2 sends its own request `after` run 1's."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    broker, now = _Broker(statement), [RUN_1_ASKS]
    with _journal(tmp_path) as client:
        broker.ready = first_ok
        client.app_ref.state.flex_client = _flex(client.settings, broker, now)
        first = _post_sync(client)
        broker.ready, broker.waits = True, waits
        now[0] = RUN_1_ASKS + after
        client.app_ref.state.flex_client = _flex(client.settings, broker, now)
        second = _post_sync(client)
        database = client.database
    return first, second, database


def _rows(database: Path):
    connection = sqlite3.connect(database, timeout=30)
    try:
        return connection.execute(
            "SELECT id, status, error_code, resumed_from_run_id, statement_cached, executions_new "
            "FROM sync_runs ORDER BY id"
        ).fetchall()
    finally:
        connection.close()


def test_a_statement_an_earlier_run_never_received_is_recovered_after_a_restart(tmp_path: Path) -> None:
    """The cached-copy signature: IBKR answers the new request at once."""
    first, second, database = _restart_then_ask(tmp_path, timedelta(minutes=20))
    assert first["error_code"] == "timeout"
    assert second["status"] == "ok"
    assert second["executions_new"] == 4
    # Recorded as answering run 1's request, and as the cached copy it is.
    assert _rows(database)[1] == (2, "ok", "none", 1, 1, 4)


def test_a_statement_finishing_late_is_recovered_too(tmp_path: Path) -> None:
    """The other signature: IBKR still makes the new request wait."""
    _, second, database = _restart_then_ask(tmp_path, timedelta(minutes=20), waits=1)
    assert second["status"] == "ok"
    assert _rows(database)[1][:4] == (2, "ok", "none", 1)


def test_recovery_ends_at_the_window(tmp_path: Path) -> None:
    _, inside, _ = _restart_then_ask(tmp_path / "in", RECOVERY_WINDOW - timedelta(seconds=1))
    _, outside, database = _restart_then_ask(tmp_path / "out", RECOVERY_WINDOW + timedelta(seconds=1))
    assert inside["status"] == "ok"
    assert outside["error_code"] == "statement_cached"
    assert _rows(database)[1][3] is None, "a refused run answers no one's request"


def test_a_statement_an_earlier_run_already_received_is_not_recovered(tmp_path: Path) -> None:
    """Run 1 got its statement. A copy of it later is nothing to recover."""
    first, second, _ = _restart_then_ask(tmp_path, timedelta(minutes=20), first_ok=True)
    assert first["status"] == "ok"
    assert second["error_code"] == "statement_cached"


def test_a_recovered_statement_still_meets_the_session_check(tmp_path: Path) -> None:
    """Recovery widens the bracket and nothing else. A recovered
    statement whose option fill falls outside the session -- what a zone
    error the wider bracket admitted would look like -- is still refused,
    by the check that no bracket width moves."""
    early = fixture_xml("flex_trades_basic.xml").replace(
        'dateTime="20310304;143000"', 'dateTime="20310304;070000"', 1
    )
    assert early != fixture_xml("flex_trades_basic.xml")
    _, second, database = _restart_then_ask(tmp_path, timedelta(minutes=20), statement=early)
    assert second["error_code"] == "fill_outside_session"
    assert second["executions_new"] == 0


def test_a_whole_hour_zone_error_cannot_hide_inside_the_window() -> None:
    """The arithmetic the 45 minutes was chosen from.

    A zone one hour west reads a statement generated just after the
    earlier request about an hour late. To be recovered that reading
    must fall before arrival plus the skew; the latest arrival the
    window allows is RECOVERY_WINDOW after the request. So the window
    must be shorter than an hour minus the skew -- and is.
    """
    assert RECOVERY_WINDOW < timedelta(hours=1) - CLOCK_SKEW_MAX
    # And by measurement: the fixture's statement, generated at 22:00 UTC
    # in truth, read in Chicago, an hour west.
    requested = GENERATED - timedelta(seconds=1)
    earlier = EarlierRequest(run_id=1, requested_at=requested, unanswered=True)
    xml = fixture_xml("flex_trades_basic.xml")
    for minutes in range(0, int(RECOVERY_WINDOW.total_seconds() // 60) + 1):
        arrival = requested + timedelta(minutes=minutes)
        assert recover_from_earlier(xml, ZoneInfo("America/Chicago"), earlier, arrival) is None, minutes
    # The control: the right zone is recovered at every one of them past
    # the statement's generation.
    for minutes in range(1, int(RECOVERY_WINDOW.total_seconds() // 60) + 1):
        arrival = requested + timedelta(minutes=minutes)
        assert recover_from_earlier(xml, NEW_YORK, earlier, arrival) is not None, minutes


def test_a_rate_limited_run_counts_as_unanswered(tmp_path: Path) -> None:
    """The morning this was built for: the request was answered 1018,
    never with a statement. Its statement is recoverable too."""
    broker, now = _Broker(), [RUN_1_ASKS]
    with _journal(tmp_path) as client:
        broker.rate_limited = True
        client.app_ref.state.flex_client = _flex(client.settings, broker, now)
        first = _post_sync(client)
        broker.rate_limited, broker.ready = False, True
        now[0] = RUN_1_ASKS + timedelta(minutes=20)
        client.app_ref.state.flex_client = _flex(client.settings, broker, now)
        second = _post_sync(client)
        database = client.database
    assert first["error_code"] == "rate_limited"
    assert second["status"] == "ok"
    assert _rows(database)[1][3] == 1
