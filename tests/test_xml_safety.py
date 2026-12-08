"""The XML parser is the hardened one, measured rather than asserted.

`defusedxml` is a dependency, and the module that uses it explains why.
An audit swapped the import back to the standard library and no test
noticed -- so the reason for the dependency was written down in three
places and held up by nothing.

The difference is measured here: the same document goes to both
parsers, and the tests assert what each one does with it. Swapping the
import back fails these.
"""

from __future__ import annotations

import xml.etree.ElementTree as standard_library

import pytest

from ad_journal.db.enums import SyncErrorCode
from ad_journal.flex import parser
from zoneinfo import ZoneInfo

from test_ingest_and_matching import EXPIRES

from ad_journal.flex.parser import parse_executions, parse_reference_code

# A valid Flex statement whose symbol comes from a declared entity. It
# has to be otherwise well-formed and complete: a document that is
# rejected for being malformed anyway would prove nothing about which
# parser rejected it.
ENTITY_DOCUMENT = """<?xml version="1.0"?>
<!DOCTYPE FlexQueryResponse [ <!ENTITY expanded "ZZALFA"> ]>
<FlexQueryResponse queryName="q" type="AF"><FlexStatements count="1">
<FlexStatement accountId="ZZ-TEST-ACCOUNT-1"><Trades>
<Trade accountId="ZZ-TEST-ACCOUNT-1" symbol="&expanded;" conid="ZZ-CONID-1"
 assetCategory="STK" quantity="1" tradePrice="1.00" buySell="BUY"
 execID="ZZ-EXEC-1" dateTime="20310304;143000" currency="USD"
 ibCommission="0.00" multiplier="1"/>
</Trades></FlexStatement></FlexStatements></FlexQueryResponse>"""

# Three nested entities. Twenty-five times the source text, which is
# harmless here and is the same construction that reaches gigabytes at
# ten levels. The point is that expansion happens at all.
EXPANSION_DOCUMENT = (
    '<?xml version="1.0"?>'
    '<!DOCTYPE r ['
    '<!ENTITY a "aaaaaaaaaa">'
    '<!ENTITY b "&a;&a;&a;&a;&a;">'
    '<!ENTITY c "&b;&b;&b;&b;&b;">'
    "]><r>&c;</r>"
)


# ══════════════════════════════════════════════════════════════════════
#  What the standard library does with these
#
#  The control for everything below. If the standard parser ever starts
#  refusing them too, the tests that follow would pass without
#  `defusedxml` doing anything, and this is where that shows up.
# ══════════════════════════════════════════════════════════════════════


def test_the_standard_parser_accepts_a_declared_entity() -> None:
    root = standard_library.fromstring(ENTITY_DOCUMENT)
    trade = root.find(".//Trade")
    assert trade is not None
    assert trade.get("symbol") == "ZZALFA", (
        "the standard parser expanded nothing, so these tests would be "
        "measuring an already-safe parser against a document it does not "
        "object to"
    )


def test_the_standard_parser_expands_nested_entities() -> None:
    root = standard_library.fromstring(EXPANSION_DOCUMENT)
    assert len(root.text) == 250


def test_the_standard_parser_does_not_fetch_an_external_entity(tmp_path) -> None:
    """The claim that it does is repeated widely and is not true of it.

    Recorded here because the module docstring says so, and a note about
    what something does not do is exactly the kind of claim that goes
    stale unnoticed.
    """
    secret = tmp_path / "local-file.txt"
    secret.write_text("A-LOCAL-FILE-MARKER", encoding="utf-8")
    document = (
        '<?xml version="1.0"?>'
        f'<!DOCTYPE r [ <!ENTITY xxe SYSTEM "file:///{secret.as_posix()}"> ]>'
        "<r><a>&xxe;</a></r>"
    )
    with pytest.raises(standard_library.ParseError):
        standard_library.fromstring(document)


# ══════════════════════════════════════════════════════════════════════
#  What this application does with them
# ══════════════════════════════════════════════════════════════════════


def test_the_parser_module_uses_defusedxml() -> None:
    assert parser.ElementTree.__name__.startswith("defusedxml"), (
        "the XML parser is the standard library one"
    )


def test_a_declared_entity_makes_the_statement_malformed() -> None:
    """The behavioural half, which the import check is not.

    A document carrying an entity declaration is refused, and refused
    the way every other broker failure is: a code, with no exception
    text anywhere near it.
    """
    executions, status = parse_executions(ENTITY_DOCUMENT, ZoneInfo("America/New_York"), EXPIRES)
    assert executions == []
    assert status is SyncErrorCode.MALFORMED_RESPONSE


def test_an_expansion_document_is_refused_as_well() -> None:
    reference, status = parse_reference_code(EXPANSION_DOCUMENT)
    assert reference is None
    assert status is SyncErrorCode.MALFORMED_RESPONSE


def test_an_external_entity_never_reaches_a_parsed_value(tmp_path) -> None:
    secret = tmp_path / "local-file.txt"
    secret.write_text("A-LOCAL-FILE-MARKER", encoding="utf-8")
    document = (
        '<?xml version="1.0"?>'
        f'<!DOCTYPE FlexQueryResponse [ <!ENTITY xxe SYSTEM "file:///{secret.as_posix()}"> ]>'
        '<FlexQueryResponse><FlexStatements><FlexStatement accountId="&xxe;">'
        "</FlexStatement></FlexStatements></FlexQueryResponse>"
    )
    executions, status = parse_executions(document, ZoneInfo("America/New_York"), EXPIRES)
    assert executions == []
    assert status is SyncErrorCode.MALFORMED_RESPONSE


def test_an_ordinary_statement_still_parses() -> None:
    """The negative control: the parser is not refusing every document."""
    from pathlib import Path

    fixture = Path(__file__).resolve().parent.parent / "fixtures" / "flex_trades_basic.xml"
    executions, status = parse_executions(fixture.read_text(encoding="utf-8"), ZoneInfo("America/New_York"), EXPIRES)
    assert status is SyncErrorCode.NONE
    assert executions, "the fixture parsed to nothing"
