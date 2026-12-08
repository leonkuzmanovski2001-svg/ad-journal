"""A statement whose rows the parser cannot read is a misconfigured query.

The second real Flex query returned a statement with both sections
present and rows, none carrying an execution ID or a contract ID.
Every row was skipped as unreadable, and the sync reported ok -- the
second time a misconfigured query produced a successful sync and an
empty journal, after a statement missing a section. One class, so two
checks: the fields the parser needs, named the way Client Portal names
them; and a backstop that knows no field names -- rows present and none
readable is never ok.

Also here: each query keeps its own last statement, so testing one
query no longer destroys the only copy of another's.
"""

from __future__ import annotations

import re
import sqlite3
from datetime import timedelta
from pathlib import Path

import httpx
import pytest

from ad_journal.flex.parser import REQUIRED_FIELDS, archive_label, field_labels, missing_fields
from test_ingest_and_matching import fixture_xml
from test_statement_clock import REQUESTED, _flex, _journal, _post_sync

BASIC = fixture_xml("flex_trades_basic.xml")
EXPIRATION = fixture_xml("flex_trades_expiration.xml")

# The fields the second real query's Trades rows carried, and no others.
QUERY_2_FIELDS = {
    "accountId", "assetCategory", "buySell", "cost", "currency", "dateTime", "fifoPnlRealized",
    "ibCommission", "netCash", "proceeds", "quantity", "symbol", "tradeDate", "tradePrice",
}


def _keep_only(xml: str, tag: str, keep: set[str]) -> str:
    """Every `tag` row reduced to the attributes in `keep`."""

    def reduce(row: re.Match) -> str:
        attributes = re.findall(r'(\w+)="([^"]*)"', row.group(1))
        kept = " ".join(f'{name}="{value}"' for name, value in attributes if name in keep)
        return f"<{tag} {kept} />"

    return re.sub(rf"<{tag}\b(?=\s)([^>]*?)/>", reduce, xml, flags=re.S)


def _without(xml: str, tag: str, attribute: str) -> str:
    """Every `tag` row with `attribute` removed."""

    def drop(row: re.Match) -> str:
        return re.sub(rf'\s{attribute}="[^"]*"', "", row.group(0))

    return re.sub(rf"<{tag}\b(?=\s)[^>]*?/>", drop, xml, flags=re.S)


QUERY_2_SHAPED = _keep_only(BASIC, "Trade", QUERY_2_FIELDS)


def test_the_query_2_shape_is_what_it_claims() -> None:
    assert "conid=" not in QUERY_2_SHAPED.split("<Trades>")[1].split("</Trades>")[0]
    assert QUERY_2_SHAPED.count("<Trade ") == BASIC.count("<Trade ")


# ══════════════════════════════════════════════════════════════════════
#  The field check
# ══════════════════════════════════════════════════════════════════════


def test_a_complete_statement_lacks_nothing() -> None:
    assert missing_fields(BASIC) == 0
    assert missing_fields(EXPIRATION) == 0


@pytest.mark.parametrize(
    "bit", range(len(REQUIRED_FIELDS)), ids=[f"{k}.{a}" for k, a, _ in REQUIRED_FIELDS]
)
def test_each_required_field_is_checked(bit: int) -> None:
    kind, attribute, label = REQUIRED_FIELDS[bit]
    xml = EXPIRATION if kind == "OptionEAE" else BASIC
    for name in attribute.split("|"):
        xml = _without(xml, kind, name)
    assert missing_fields(xml) & (1 << bit), f"{kind}.{attribute} removed and not noticed"
    assert any(label in text for text in field_labels(missing_fields(xml)))


def test_a_field_missing_from_one_row_is_missing() -> None:
    """IBKR writes the same fields on every row of a query, so a mixed
    statement is not one it should produce -- which is why one row
    lacking a field must not hide behind the rows that have it."""
    one_row = BASIC.replace('conid="ZZ-CONID-', 'kept="ZZ-CONID-', 1)
    assert one_row.count('conid="') == BASIC.count('conid="') - 1
    assert any("Conid" in name for name in field_labels(missing_fields(one_row)))


def test_one_identifier_of_three_is_enough() -> None:
    only_trade_id = _without(_without(BASIC, "Trade", "execID"), "Trade", "ibExecID")
    assert 'tradeID="' in only_trade_id
    assert missing_fields(only_trade_id) == 0


def test_an_empty_attribute_is_present_not_missing() -> None:
    """IBKR writes a selected field with no value as an empty attribute."""
    assert 'notes=""' in EXPIRATION
    assert missing_fields(EXPIRATION) == 0


def test_the_multiplier_is_required_on_options_only() -> None:
    stock = BASIC.replace('assetCategory="OPT"', 'assetCategory="STK"')
    assert missing_fields(_without(stock, "Trade", "multiplier")) == 0


def test_the_query_2_shape_names_what_to_add() -> None:
    names = field_labels(missing_fields(QUERY_2_SHAPED))
    for expected in ("Trade ID or IB Execution ID", "Conid", "Open/Close Indicator", "Notes/Codes", "Multiplier"):
        assert any(expected in name for name in names), (expected, names)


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


def _sync(tmp_path: Path, *statements: str, **overrides) -> tuple[list[dict], object]:
    with _journal(tmp_path, **overrides) as client:
        bodies = []
        for statement in statements:
            client.app_ref.state.flex_client = _flex(client.settings, _Serves(statement), [REQUESTED])
            bodies.append(_post_sync(client))
        status = client.get("/api/sync/status").json()
        return bodies, (client.database, status)


def _count(database: Path, table: str) -> int:
    connection = sqlite3.connect(database, timeout=30)
    try:
        return connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
    finally:
        connection.close()


def test_missing_fields_are_refused_and_named(tmp_path: Path) -> None:
    (body,), (database, _) = _sync(tmp_path, QUERY_2_SHAPED)
    assert body["status"] == "failed"
    assert body["error_code"] == "statement_fields_missing"
    assert any("Conid (conid)" in name for name in body["statement_fields_missing"])
    assert "Client Portal" in body["explanation"] and "Conid" in body["explanation"]
    assert _count(database, "executions") == 0


def test_rows_with_none_readable_are_refused(tmp_path: Path) -> None:
    """The backstop. Every field present, every row unreadable for a
    reason the field list cannot know: a price that is not a number."""
    unreadable = re.sub(r'tradePrice="[^"]*"', 'tradePrice="n/a [%s]"', BASIC)
    assert missing_fields(unreadable) == 0, "the field check must not be what catches this"
    (body,), (database, _) = _sync(tmp_path, unreadable)
    assert body["error_code"] == "statement_unreadable"
    assert body["skipped_unreadable"] == 4
    assert "not one could be read" in body["explanation"]
    assert _count(database, "executions") == 0


def test_partly_unreadable_is_ingested_and_counted(tmp_path: Path) -> None:
    """One bad row in four: ingested, and the count shows -- in the
    response, in the log line, and in the status the interface reads."""
    one_bad = re.sub(r'tradePrice="[^"]*"', 'tradePrice="n/a"', BASIC, count=1)
    (body,), (database, status) = _sync(tmp_path, one_bad)
    assert body["status"] == "ok"
    assert body["skipped_unreadable"] == 1
    assert status["last_skipped_unreadable"] == 1
    assert _count(database, "executions") == 3


# ══════════════════════════════════════════════════════════════════════
#  One kept statement per query
# ══════════════════════════════════════════════════════════════════════


def _named(xml: str, name: str) -> str:
    return xml.replace('queryName="ad-journal-fixture"', f'queryName="{name}"')


def test_each_query_keeps_its_own_statement(tmp_path: Path) -> None:
    setting = tmp_path / "kept" / "last_statement.xml"
    main, second = _named(BASIC, "Main query"), _named(QUERY_2_SHAPED, "Second query")
    _sync(tmp_path, main, second, flex_statement_archive=str(setting))
    kept = sorted(p.name for p in setting.parent.iterdir())
    assert kept == [
        "last_statement.Main-query.json",
        "last_statement.Main-query.xml",
        "last_statement.Second-query.json",
        "last_statement.Second-query.xml",
    ]
    # The second query's run did not touch the first's.
    assert setting.with_name("last_statement.Main-query.xml").read_text(encoding="utf-8") == main


def test_a_hostile_query_name_cannot_leave_the_directory() -> None:
    hostile = _named(BASIC, '../../.ssh [\\"%s\\] ü')
    label = archive_label(hostile)
    assert re.fullmatch(r"[A-Za-z0-9_-]{1,40}", label), label
    assert archive_label(_named(BASIC, "  ../  ")) == "unnamed"
    assert archive_label("not xml") == "unnamed"


def test_the_replay_names_each_kept_statement(tmp_path: Path) -> None:
    from ad_journal.tools.replay_statement import kept_statements, replay

    setting = tmp_path / "last_statement.xml"
    (_, _), (_, _) = _sync(
        tmp_path, _named(BASIC, "Main"), _named(QUERY_2_SHAPED, "Second"), flex_statement_archive=str(setting)
    )
    from conftest import make_settings

    settings = make_settings(
        flex_statement_archive=str(setting),
        flex_statement_timezone="America/New_York",
    )
    assert sorted(kept_statements(settings)) == ["Main", "Second"]
    assert replay(settings, "Main")["fields_missing"] == []
    assert any("Conid" in name for name in replay(settings, "Second")["fields_missing"])
