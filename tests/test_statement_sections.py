"""A statement must have the sections this application reads.

The second real Flex query this application met returned a valid
statement with no Trades and no OptionEAE section. It synced: status ok,
zero executions. Had it been the only query, the journal would have
stayed empty, successfully, forever, with nothing anywhere saying why.

Absent sections are now a refusal that names them; present-but-empty
sections are a quiet period and are fine. Every run records the shape,
so a query that changes between syncs shows up as rows that differ.
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

import httpx

from ad_journal.flex.parser import KNOWN_SECTIONS, statement_shape
from test_ingest_and_matching import fixture_xml
from test_statement_clock import REQUESTED, _flex, _journal, _post_sync

FULL = fixture_xml("flex_trades_basic.xml")
NO_EAE = FULL.replace("      <OptionEAE />\n", "")
NO_TRADES = re.sub(r"\s*<Trades>.*?</Trades>", "", FULL, flags=re.S)
EMPTY = re.sub(r"<Trades>.*?</Trades>", "<Trades />", FULL, flags=re.S)
# Hostile, and a name no IBKR section has.
UNKNOWN = FULL.replace("      <OptionEAE />\n", "      <OptionEAE />\n      <ZZNotASection-x />\n")


class _Serves:
    """A broker answering every GetStatement with the document it holds."""

    def __init__(self, statement: str) -> None:
        self.statement = statement

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/SendRequest"):
            return httpx.Response(200, text=fixture_xml("flex_send_request_success.xml"))
        return httpx.Response(200, text=self.statement)


def _sync(tmp_path: Path, *statements: str) -> tuple[list[dict], Path]:
    bodies = []
    with _journal(tmp_path) as client:
        for statement in statements:
            broker, now = _Serves(statement), [REQUESTED]
            client.app_ref.state.flex_client = _flex(client.settings, broker, now)
            bodies.append(_post_sync(client))
        return bodies, client.database


def _rows(database: Path) -> list[tuple]:
    connection = sqlite3.connect(database, timeout=30)
    try:
        return connection.execute(
            "SELECT error_code, statement_sections, statement_other_sections, executions_new "
            "FROM sync_runs ORDER BY id"
        ).fetchall()
    finally:
        connection.close()


def test_the_fixtures_are_shaped_like_a_real_statement() -> None:
    assert NO_EAE != FULL and NO_TRADES != FULL and EMPTY != FULL and UNKNOWN != FULL
    assert statement_shape(FULL).missing == []
    assert statement_shape(NO_EAE).missing == ["OptionEAE"]
    assert statement_shape(NO_TRADES).missing == ["Trades"]


def test_absent_sections_are_refused_and_named(tmp_path: Path) -> None:
    (no_eae, no_trades), database = _sync(tmp_path, NO_EAE, NO_TRADES)

    assert no_eae["error_code"] == "statement_sections_missing"
    assert "Option Exercises, Assignments and Expirations (OptionEAE)" in no_eae["explanation"]
    assert "Trades (Trades)" not in no_eae["explanation"]
    assert "Client Portal" in no_eae["explanation"]

    assert no_trades["error_code"] == "statement_sections_missing"
    assert "Trades (Trades)" in no_trades["explanation"]
    assert no_trades["statement_sections"] == ["OptionEAE"]

    assert [row[3] for row in _rows(database)] == [0, 0]
    connection = sqlite3.connect(database, timeout=30)
    try:
        assert connection.execute("SELECT count(*) FROM executions").fetchone()[0] == 0
    finally:
        connection.close()


def test_present_but_empty_sections_are_fine(tmp_path: Path) -> None:
    (body,), _ = _sync(tmp_path, EMPTY)
    assert body["status"] == "ok"
    assert body["executions_new"] == 0
    assert body["statement_sections"] == ["Trades", "OptionEAE"]


def test_the_shape_is_recorded_and_a_change_is_visible(tmp_path: Path) -> None:
    (first, second), database = _sync(tmp_path, FULL, NO_EAE)
    assert first["status"] == "ok"
    assert first["statement_sections"] == ["Trades", "OptionEAE"]
    assert second["statement_sections"] == ["Trades"]

    rows = _rows(database)
    assert rows[0][1] != rows[1][1], "two shapes recorded as one"
    trades, eae = KNOWN_SECTIONS.index("Trades"), KNOWN_SECTIONS.index("OptionEAE")
    assert rows[0][1] == (1 << trades) | (1 << eae)
    assert rows[1][1] == 1 << trades


def test_an_unknown_section_is_counted_not_named(tmp_path: Path) -> None:
    (body,), database = _sync(tmp_path, UNKNOWN)
    assert body["status"] == "ok"
    assert body["statement_other_sections"] == 1
    assert "ZZNotASection" not in str(body)
    stored = b"".join(path.read_bytes() for path in database.parent.glob(database.name + "*"))
    assert b"ZZNotASection" not in stored


def test_a_section_one_account_lacks_is_missing() -> None:
    second_account = re.search(r"<FlexStatement .*?</FlexStatement>", NO_TRADES, flags=re.S).group(0)
    two = FULL.replace("</FlexStatements>", second_account + "\n</FlexStatements>")
    assert two.count("<FlexStatement ") == 2
    assert statement_shape(two).missing == ["Trades"]


def test_the_known_sections_are_append_only() -> None:
    """A section's position is its bit in every recorded row. This list
    may grow at the end; anything else rewrites history."""
    assert KNOWN_SECTIONS[:25] == (
        "AccountInformation",
        "ChangeInNAV",
        "EquitySummaryInBase",
        "CashReport",
        "OpenPositions",
        "Trades",
        "OptionEAE",
        "Transfers",
        "CashTransactions",
        "CorporateActions",
        "SecuritiesInfo",
        "ConversionRates",
        "FxTransactions",
        "UnbundledCommissionDetails",
        "TradeConfirms",
        "InterestAccruals",
        "ChangeInDividendAccruals",
        "OpenDividendAccruals",
        "MTMPerformanceSummaryInBase",
        "FIFOPerformanceSummaryInBase",
        "PriorPeriodPositions",
        "StmtFunds",
        "TransactionTaxes",
        "SLBActivities",
        "NetStockPositionSummary",
    )
    assert len(set(KNOWN_SECTIONS)) == len(KNOWN_SECTIONS)
