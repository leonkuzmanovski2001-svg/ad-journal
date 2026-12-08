"""Expirations, as IBKR actually reports them.

The first real statement reported each of its expirations twice: in
Trades, as a closing row at price zero with the notes code `Ep`, and in
OptionEAE. Both were ingested. The Trades row closed each position and
the OptionEAE row opened a phantom short behind it -- trades opened
by an expiration, and none marked expired.

Three layers here. The parser takes the Trades row as the expiration and
OptionEAE only as a fallback. The sync refuses any ingest that leaves a
trade opened by an expiration, whatever the cause. And the statement is
kept, so the next parser fix can be checked against it without IBKR.

Exercises and assignments are not covered: the real statement had none,
and nothing here guesses at how IBKR reports them.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from sqlalchemy import select

from ad_journal.db.enums import Direction
from ad_journal.db.models import Execution, Trade
from ad_journal.flex.ingest import ingest_executions, rebuild_positions, trades_opened_by_an_expiration
from ad_journal.flex.parser import parse_executions
from test_ingest_and_matching import EXPIRES, ZONE, fixture_xml, sessions  # noqa: F401
from test_statement_clock import _flex, _journal, _post_sync

PLAIN = fixture_xml("flex_trades_expiration.xml")

# The real shape: the same expiration, also reported in Trades as `Ep`.
EP_ROW = '''        <Trade accountId="ZZ-TEST-ACCOUNT-1"
               currency="USD"
               assetCategory="OPT"
               symbol="ZZCHLI  310314C00200000"
               underlyingSymbol="ZZCHLI"
               conid="ZZ-CONID-00000003"
               strike="200"
               expiry="20310314"
               putCall="C"
               multiplier="100"
               tradeID="ZZ-TRD-000000012"
               execID="ZZ-EXEC-EP-0000000012"
               dateTime="20310314;162000"
               quantity="-2"
               tradePrice="0"
               proceeds="0"
               ibCommission="0"
               buySell="SELL"
               openCloseIndicator="C"
               notes="Ep" />
'''
WITH_EP = PLAIN.replace("      </Trades>\n", EP_ROW + "      </Trades>\n")
# Only the OptionEAE row: an expiration with no position to close.
ORPHAN = re.sub(r"<Trades>.*?</Trades>", "<Trades />", PLAIN, flags=re.S)

# The fixture's whenGenerated, 20310314;170000 in New York after the
# switch to daylight time, is 21:00 UTC.
GENERATED = datetime(2031, 3, 14, 21, 0, tzinfo=UTC)
ASKED = GENERATED - timedelta(seconds=8)


def test_the_fixtures_are_what_they_claim() -> None:
    assert WITH_EP.count("<Trade ") == 2 and 'notes="Ep"' in WITH_EP
    assert ORPHAN.count("<Trade ") == 0 and 'transactionType="Expiration"' in ORPHAN


def _ingest(session, statement: str) -> Counter:
    skipped: Counter = Counter()
    parsed, error = parse_executions(statement, ZONE, EXPIRES, skipped)
    assert error.value == "none"
    created, _ = ingest_executions(session, parsed)
    rebuild_positions(session, {(e.account_ref, e.conid) for e in created})
    session.commit()
    return skipped


def test_the_trades_row_is_the_expiration_and_optioneae_is_not_counted_twice(sessions) -> None:
    with sessions() as session:
        skipped = _ingest(session, WITH_EP)
        assert skipped["duplicate_expiration"] == 1

        executions = session.execute(select(Execution)).scalars().all()
        assert len(executions) == 2
        assert [e.is_expiration for e in sorted(executions, key=lambda e: e.executed_at)] == [False, True]

        trade = session.execute(select(Trade)).scalar_one()
        assert trade.direction is Direction.LONG
        assert trade.expired_worthless is True
        assert trade.is_open is False
        # IBKR's own time for it: 16:20 New York, daylight time.
        assert trade.closed_at.replace(tzinfo=UTC) == datetime(2031, 3, 14, 20, 20, tzinfo=UTC)
        assert trades_opened_by_an_expiration(session) == 0


def test_optioneae_is_the_fallback_when_trades_has_no_ep_row(sessions) -> None:
    with sessions() as session:
        skipped = _ingest(session, PLAIN)
        assert skipped["duplicate_expiration"] == 0
        trade = session.execute(select(Trade)).scalar_one()
        assert trade.expired_worthless is True
        # Stamped at the session close plus tolerance: 16:30 New York.
        assert trade.closed_at.replace(tzinfo=UTC) == datetime(2031, 3, 14, 20, 30, tzinfo=UTC)
        assert trades_opened_by_an_expiration(session) == 0


def test_the_invariant_counts_a_trade_an_expiration_opened(sessions) -> None:
    with sessions() as session:
        _ingest(session, ORPHAN)
        assert trades_opened_by_an_expiration(session) == 1


def test_skipped_rows_are_counted_by_reason() -> None:
    unreadable = WITH_EP.replace('conid="ZZ-CONID-00000003"\n               strike="200"\n               expiry="20310314"\n               putCall="C"\n               multiplier="100"\n               tradeID="ZZ-TRD-000000010"',
                                 'strike="200"\n               expiry="20310314"\n               putCall="C"\n               multiplier="100"\n               tradeID="ZZ-TRD-000000010"', 1)
    assert unreadable != WITH_EP
    assignment = unreadable.replace(
        "      </OptionEAE>\n",
        '        <OptionEAE accountId="ZZ-TEST-ACCOUNT-1" conid="ZZ-CONID-00000004" '
        'date="20310314" transactionType="Assignment" quantity="1" tradeID="ZZ-TRD-000000013" />\n'
        "      </OptionEAE>\n",
    )
    skipped: Counter = Counter()
    parse_executions(assignment, ZONE, EXPIRES, skipped)
    assert skipped == Counter(unreadable=1, duplicate_expiration=1, eae_not_expiration=1)


# ══════════════════════════════════════════════════════════════════════
#  Through the sync
# ══════════════════════════════════════════════════════════════════════


class _Serves:
    def __init__(self, statement: str) -> None:
        self.statement = statement

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/SendRequest"):
            return httpx.Response(200, text=fixture_xml("flex_send_request_success.xml"))
        return httpx.Response(200, text=self.statement)


def _sync(client, statement: str) -> dict:
    client.app_ref.state.flex_client = _flex(client.settings, _Serves(statement), [ASKED])
    return _post_sync(client)


def _db(database: Path, sql: str):
    connection = sqlite3.connect(database, timeout=30)
    try:
        return connection.execute(sql).fetchall()
    finally:
        connection.close()


def test_an_expiration_that_would_open_a_position_refuses_the_sync(tmp_path: Path) -> None:
    with _journal(tmp_path) as client:
        body = _sync(client, ORPHAN)
        database = client.database

    assert body["status"] == "failed"
    assert body["error_code"] == "expiration_opens_position"
    assert body["trades_opened_by_expiration"] == 1
    assert "can only close a position" in body["explanation"]
    # Rolled back whole: nothing from the statement stayed.
    assert _db(database, "SELECT count(*) FROM executions") == [(0,)]
    assert _db(database, "SELECT count(*) FROM trades") == [(0,)]
    # And what the run recorded before the rollback is still on it.
    assert _db(
        database,
        "SELECT error_code, trades_opened_by_expiration, statement_sections IS NOT NULL, "
        "requested_at IS NOT NULL FROM sync_runs",
    ) == [("expiration_opens_position", 1, 1, 1)]


def test_the_real_shape_syncs_with_no_phantom(tmp_path: Path) -> None:
    with _journal(tmp_path) as client:
        body = _sync(client, WITH_EP)
        database = client.database
    assert body["status"] == "ok"
    assert body["skipped_duplicate_expiration"] == 1
    assert body["trades_opened_by_expiration"] is None
    assert _db(database, "SELECT count(*), sum(expired_worthless), sum(is_open) FROM trades") == [(1, 1, 0)]


def test_executions_carry_their_sync_run(tmp_path: Path) -> None:
    with _journal(tmp_path) as client:
        assert _sync(client, WITH_EP)["status"] == "ok"
        database = client.database
    assert _db(database, "SELECT DISTINCT sync_run_id FROM executions") == [(1,)]


def test_the_last_statement_is_kept_and_replaced(tmp_path: Path) -> None:
    setting = tmp_path / "kept" / "last_statement.xml"
    # Filed under the query's name, from the statement's queryName.
    archive = setting.with_name("last_statement.ad-journal-fixture.xml")
    with _journal(tmp_path, flex_statement_archive=str(setting)) as client:
        _sync(client, ORPHAN)  # refused, and still kept
        assert archive.read_text(encoding="utf-8") == ORPHAN
        _sync(client, WITH_EP)
    assert archive.read_text(encoding="utf-8") == WITH_EP
    facts = json.loads(archive.with_suffix(".json").read_text(encoding="utf-8"))
    assert facts["label"] == "ad-journal-fixture"
    assert facts["sync_run_id"] == 2
    assert facts["requested_at"].startswith("2031-03-14T20:59:52")
    assert sorted(p.name for p in archive.parent.iterdir()) == [
        "last_statement.ad-journal-fixture.json",
        "last_statement.ad-journal-fixture.xml",
    ]
    # The reference code and the token are not in either file.
    for path in archive.parent.iterdir():
        text = path.read_text(encoding="utf-8")
        assert "ZZ-REF-" not in text and "ZZTOKEN" not in text


def test_nothing_is_kept_when_the_archive_is_off(tmp_path: Path) -> None:
    with _journal(tmp_path) as client:
        assert client.settings.flex_statement_archive == ""
        _sync(client, WITH_EP)
    assert not list(tmp_path.rglob("last_statement*"))


def test_the_archive_defaults_to_the_data_directory() -> None:
    from ad_journal.config import Settings

    assert Settings.model_fields["flex_statement_archive"].default == "./data/last_statement.xml"


def test_the_replay_reports_counts_from_the_kept_statement(tmp_path: Path) -> None:
    from ad_journal.tools.replay_statement import replay

    archive = tmp_path / "last_statement.xml"
    with _journal(tmp_path, flex_statement_archive=str(archive)) as client:
        _sync(client, WITH_EP)
        settings = client.settings
    out = replay(settings, "ad-journal-fixture")
    assert out["clock_ok"] is True
    assert out["sections_missing"] == []
    assert out["skipped"] == {
        "unreadable": 0,
        "duplicate_expiration": 1,
        "eae_not_expiration": 0,
        "unsupported_asset": 0,
    }
    assert (out["closes_before_window"], out["trades_opened_by_a_closing_fill"]) == (0, 0)
    assert (out["executions"], out["fills"], out["expirations"]) == (2, 1, 1)
    assert (out["trades"], out["trades_expired_worthless"], out["trades_opened_by_an_expiration"]) == (1, 1, 0)
    # Counts only: nothing from a row.
    assert "ZZCHLI" not in json.dumps(out) and "ZZ-TEST-ACCOUNT" not in json.dumps(out)
