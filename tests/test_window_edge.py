"""Positions opened before the statement window, closed inside it.

The second case of this class in a week. A fresh statement was
refused because an option bought before the window and expired
inside it appeared only as its expiration, which landed on a flat
position and would have opened a short. The expiration invariant did
what it was built to; the rule beneath it did not know the case.

Measured on real data: closing exchange fills of stock and
an `Ep` expiration. The rest of the class -- a buy-to-cover
of a short opened before the window, exercises, assignments, a
cancellation of a pre-window fill -- has not appeared in a real
statement; the buy-to-cover is tested here, the others are untested and
the README says so.
"""

from __future__ import annotations

import re
from pathlib import Path

from test_expirations import PLAIN, _db, _sync
from test_statement_clock import _journal


def _row(exec_id: str, at: str, side: str, quantity: int, price: str, open_close: str, notes: str, kind: str = "ExchTrade", asset: str = "OPT") -> str:
    signed = quantity if side == "BUY" else -quantity
    return (
        f'        <Trade accountId="ZZ-TEST-ACCOUNT-1" currency="USD" assetCategory="{asset}" '
        'symbol="ZZCHLI  310314C00200000" underlyingSymbol="ZZCHLI" conid="ZZ-CONID-00000003" '
        'strike="200" expiry="20310314" putCall="C" multiplier="100" '
        f'tradeID="ZZ-TRD-{exec_id}" execID="ZZ-EXEC-{exec_id}" dateTime="2031031{at}" '
        f'quantity="{signed}" tradePrice="{price}" proceeds="0" ibCommission="0" buySell="{side}" '
        f'openCloseIndicator="{open_close}" notes="{notes}" transactionType="{kind}" />\n'
    )


EP = lambda exec_id, quantity: _row(exec_id, "4;162000", "SELL", quantity, "0", "C", "Ep", "BookTrade")  # noqa: E731


def _statement(rows: str, eae_quantity: int = -2) -> str:
    xml = re.sub(r"<Trades>.*?</Trades>", "<Trades>\n" + rows + "      </Trades>", PLAIN, flags=re.S)
    return xml.replace('quantity="-2"\n                   tradePrice="0.00"', f'quantity="{eae_quantity}"\n                   tradePrice="0.00"')


# Bought before the window: only the expiration is in the statement.
PRE_WINDOW_EXPIRY = _statement(EP("EP-0001", 2))
# Bought 2 before the window; 1 sold inside it; 1 expires inside it.
PARTIAL = _statement(_row("SL-0002", "2;100000", "SELL", 1, "1.10", "C", "P") + EP("EP-0003", 1), eae_quantity=-1)
# Opened inside the window, expired -- and the expiration reported twice
# in Trades: the double-reporting shape, which must still be refused.
DUPLICATE = _statement(_row("BY-0004", "0;100000", "BUY", 1, "1.50", "O", "") + EP("EP-0005", 1) + EP("EP-0006", 1), eae_quantity=-1)


def test_the_statements_are_what_they_claim() -> None:
    assert PRE_WINDOW_EXPIRY.count("<Trade ") == 1 and 'notes="Ep"' in PRE_WINDOW_EXPIRY
    assert PARTIAL.count("<Trade ") == 2 and PARTIAL.count('notes="Ep"') == 1
    assert DUPLICATE.count('notes="Ep"') == 2 and 'openCloseIndicator="O"' in DUPLICATE


def test_an_option_bought_before_the_window_expiring_inside_it_closes_before_the_window(tmp_path: Path) -> None:
    with _journal(tmp_path) as client:
        body = _sync(client, PRE_WINDOW_EXPIRY)
        database = client.database
    assert body["status"] == "ok", body.get("explanation")
    assert body["closes_before_window"] == 1
    assert _db(database, "SELECT count(*) FROM trades") == [(0,)]
    assert _db(database, "SELECT count(*), sum(closes_before_window) FROM executions") == [(1, 1)]


def test_a_partial_position_sold_and_expired_inside_the_window(tmp_path: Path) -> None:
    """Every earlier fill for the contract is itself a close before the
    window, so the expiration is one too -- not a refusal."""
    with _journal(tmp_path) as client:
        body = _sync(client, PARTIAL)
        database = client.database
    assert body["status"] == "ok", body.get("explanation")
    assert body["closes_before_window"] == 2
    assert _db(database, "SELECT count(*) FROM trades") == [(0,)]


def test_a_duplicate_expiration_after_a_real_position_is_still_refused(tmp_path: Path) -> None:
    with _journal(tmp_path) as client:
        body = _sync(client, DUPLICATE)
        database = client.database
    assert body["error_code"] == "expiration_opens_position"
    assert _db(database, "SELECT count(*) FROM executions") == [(0,)]


def test_an_opening_fill_from_an_earlier_sync_counts_as_opened(tmp_path: Path) -> None:
    """The window moves; the opening fill an earlier sync stored stays in
    the database, and the expiration closes that position normally."""
    bought = _statement(_row("BY-0007", "0;100000", "BUY", 2, "1.50", "O", ""), eae_quantity=0)
    bought = re.sub(r"<OptionEAE>.*?</OptionEAE>", "<OptionEAE />", bought, flags=re.S)
    with _journal(tmp_path) as client:
        assert _sync(client, bought)["status"] == "ok"
        later = _sync(client, PRE_WINDOW_EXPIRY)
        database = client.database
    assert later["status"] == "ok"
    assert later["closes_before_window"] == 0
    assert _db(database, "SELECT count(*), sum(expired_worthless), sum(is_open) FROM trades") == [(1, 1, 0)]


def test_a_short_opened_before_the_window_and_covered_inside_it(tmp_path: Path) -> None:
    """The buy-to-cover twin of the stock sales measured on real data.
    Not yet seen in a real statement; the rule is side-agnostic."""
    covered = _statement(_row("BC-0008", "2;100000", "BUY", 3, "50.00", "C", "", asset="STK"), eae_quantity=0)
    covered = re.sub(r"<OptionEAE>.*?</OptionEAE>", "<OptionEAE />", covered, flags=re.S)
    with _journal(tmp_path) as client:
        body = _sync(client, covered)
        database = client.database
    assert body["status"] == "ok"
    assert body["closes_before_window"] == 1
    assert _db(database, "SELECT count(*) FROM trades") == [(0,)]


def test_an_expiration_not_marked_closing_is_not_assumed_to_close(tmp_path: Path) -> None:
    """The `C` is IBKR saying the row closes something. Without it the
    rule does not guess, and the invariant refuses."""
    unmarked = PRE_WINDOW_EXPIRY.replace('openCloseIndicator="C" notes="Ep"', 'openCloseIndicator="" notes="Ep"')
    assert unmarked != PRE_WINDOW_EXPIRY
    with _journal(tmp_path) as client:
        body = _sync(client, unmarked)
    assert body["error_code"] == "expiration_opens_position"
