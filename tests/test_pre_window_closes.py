"""Fills that close a position the statement never saw opened.

An Activity statement covers a rolling window -- "Last 365 Calendar
Days" for the account this was measured on. A stock bought before the
window and sold inside it appears only as its sale, which IBKR marks
closing (`C`) and reports with its realised P&L. The rebuild read those
sales as opening shorts: open short trades that were not positions.
In the same statement, currency conversions (assetCategory CASH)
were read as stock and became a third.

A closing fill on a flat position is now recorded as what it is -- a
close of a position opened before the window, IBKR's realised P&L kept,
no entry invented, part of no trade and so outside R and expectancy --
and counted on the run. Asset categories the application does not read
are counted and skipped. And no trade may be opened by a closing fill:
that is checked after every ingest, as for expirations.
"""

from __future__ import annotations

import re
import sqlite3
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from sqlalchemy import select

from ad_journal.db.models import Execution, Trade
from ad_journal.flex import ingest
from ad_journal.flex.client import FlexClient
from ad_journal.flex.ingest import (
    closes_without_opening,
    ingest_executions,
    rebuild_positions,
    trades_opened_by_a_closing_fill,
)
from ad_journal.flex.parser import parse_executions
from test_ingest_and_matching import EXPIRES, ZONE, fixture_xml, sessions  # noqa: F401
from test_statement_clock import GENERATED, _journal, _post_sync


def _row(exec_id: str, at: str, side: str, quantity: int, price: str, open_close: str, *, asset: str = "STK", pnl: str = "0") -> str:
    signed = quantity if side == "BUY" else -quantity
    return (
        f'        <Trade accountId="ZZ-TEST-ACCOUNT-1" currency="USD" assetCategory="{asset}" '
        f'symbol="ZZDELT" conid="ZZ-CONID-00000009" multiplier="1" '
        f'tradeID="ZZ-TRD-{exec_id}" execID="ZZ-EXEC-{exec_id}" dateTime="20310304;{at}" '
        f'quantity="{signed}" tradePrice="{price}" ibCommission="-1.00" buySell="{side}" '
        f'openCloseIndicator="{open_close}" notes="P" fifoPnlRealized="{pnl}" />\n'
    )


ROWS = (
    # Bought before the window: only the sales are here, marked closing.
    _row("PW-0001", "100000", "SELL", 10, "50.00", "C", pnl="123.45")
    + _row("PW-0002", "100500", "SELL", 5, "51.00", "C", pnl="-20.00")
    # A round trip entirely inside the window.
    + _row("RT-0003", "110000", "BUY", 3, "52.00", "O")
    + _row("RT-0004", "120000", "SELL", 3, "53.00", "C", pnl="3.00")
    # A currency conversion, the way the real statement had them.
    + _row("FX-0005", "130000", "SELL", 1000, "1.08", "", asset="CASH")
)
STATEMENT = re.sub(
    r"<Trades>.*?</Trades>", "<Trades>\n" + ROWS + "      </Trades>", fixture_xml("flex_trades_basic.xml"), flags=re.S
)


def test_the_statement_is_shaped_like_the_real_one() -> None:
    assert STATEMENT.count("<Trade ") == 5
    assert 'assetCategory="CASH"' in STATEMENT and 'openCloseIndicator="C"' in STATEMENT


def test_closing_and_opening_codes_are_read_as_ibkr_writes_them() -> None:
    def fill(code, expiration=False):
        return Execution(open_close=code, is_expiration=expiration)

    assert closes_without_opening(fill("C"))
    assert closes_without_opening(fill("C;P"))
    assert not closes_without_opening(fill("O"))
    assert not closes_without_opening(fill("C;O")), "a reversal opens as well as closes"
    assert not closes_without_opening(fill(""))
    assert not closes_without_opening(fill(None))
    # An expiration is the expiration invariant's business, never this.
    assert not closes_without_opening(fill("C", expiration=True))


def test_a_closing_sale_with_nothing_open_is_a_close_before_the_window(sessions) -> None:
    skipped: Counter = Counter()
    parsed, _ = parse_executions(STATEMENT, ZONE, EXPIRES, skipped)
    with sessions() as session:
        created, _ = ingest_executions(session, parsed)
        rebuild_positions(session, {(e.account_ref, e.conid) for e in created})
        session.commit()

        trades = session.execute(select(Trade)).scalars().all()
        assert len(trades) == 1, "only the round trip is a trade"
        assert trades[0].is_open is False

        before = session.execute(
            select(Execution).where(Execution.closes_before_window.is_(True))
        ).scalars().all()
        assert len(before) == 2
        assert all(e.trade_id is None for e in before)
        assert sum(float(e.ibkr_realized_pnl) for e in before) == 103.45
        assert trades_opened_by_a_closing_fill(session) == 0


def test_a_currency_conversion_is_counted_not_traded() -> None:
    skipped: Counter = Counter()
    parsed, _ = parse_executions(STATEMENT, ZONE, EXPIRES, skipped)
    assert skipped["unsupported_asset"] == 1
    assert all("FX-" not in e.exec_id for e in parsed)
    assert len(parsed) == 4


# ══════════════════════════════════════════════════════════════════════
#  Through the sync
# ══════════════════════════════════════════════════════════════════════


class _Serves:
    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/SendRequest"):
            return httpx.Response(200, text=fixture_xml("flex_send_request_success.xml"))
        return httpx.Response(200, text=STATEMENT)


def _sync(client, requested: datetime, received: datetime) -> dict:
    client.app_ref.state.flex_client = FlexClient(
        client.settings,
        transport=httpx.MockTransport(_Serves()),
        clock=iter([requested, received]).__next__,
    )
    return _post_sync(client)


REQUESTED = GENERATED - timedelta(seconds=8)
RECEIVED = GENERATED + timedelta(seconds=3)


def test_the_sync_counts_closes_before_the_window_and_unread_assets(tmp_path: Path) -> None:
    with _journal(tmp_path) as client:
        body = _sync(client, REQUESTED, RECEIVED)
        database = client.database
    assert body["status"] == "ok"
    assert body["closes_before_window"] == 2
    assert body["skipped_unsupported_asset"] == 1
    connection = sqlite3.connect(database, timeout=30)
    try:
        assert connection.execute(
            "SELECT closes_before_window, skipped_unsupported_asset FROM sync_runs"
        ).fetchall() == [(2, 1)]
        assert connection.execute("SELECT count(*) FROM trades").fetchone()[0] == 1
    finally:
        connection.close()


def test_a_fresh_statement_records_how_long_it_took_and_when(tmp_path: Path) -> None:
    with _journal(tmp_path) as client:
        body = _sync(client, REQUESTED, RECEIVED)
    assert body["statement_wait_seconds"] == 11
    # 21:59:52 UTC on 4 March 2031 is 16:59 in New York.
    assert body["requested_new_york_minute"] == 16 * 60 + 59


def test_a_cached_copy_records_no_generation_time(tmp_path: Path) -> None:
    hour = timedelta(hours=1)
    with _journal(tmp_path) as client:
        body = _sync(client, REQUESTED + hour, RECEIVED + hour)
    assert body["error_code"] == "statement_cached"
    assert body["statement_wait_seconds"] is None
    assert body["requested_new_york_minute"] is None


def test_a_trade_opened_by_a_closing_fill_refuses_the_sync(tmp_path: Path, monkeypatch) -> None:
    """Break the rebuild alone -- it stops recognising closes before the
    window -- and the invariant, which reads the fills itself, refuses."""
    monkeypatch.setattr(ingest, "_rebuild_skips", lambda execution: False)
    with _journal(tmp_path) as client:
        body = _sync(client, REQUESTED, RECEIVED)
        database = client.database
    assert body["error_code"] == "closing_fill_opens_position"
    assert body["trades_opened_by_closing_fill"] >= 1
    assert "marks closing" in body["explanation"]
    connection = sqlite3.connect(database, timeout=30)
    try:
        assert connection.execute("SELECT count(*) FROM executions").fetchone()[0] == 0
    finally:
        connection.close()
