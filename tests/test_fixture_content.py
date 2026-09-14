"""Fixtures contain nothing real, enforced rather than asserted.

`fixtures/README.md` states what may go in that directory. An audit
found that `tests/fixture_symbols.py` was imported by nothing at all: a
planted real ticker, a real-shaped broker account number and a realistic
execution id all passed, and the whole audit exited zero.

A documented guarantee that no code enforces is worse than no guarantee,
because it stops anyone from looking.

A second audit found the repair had the same shape one level down. The
tests were real, but the negative control that proved they could fail
re-implemented the predicates inline instead of calling them -- so
weakening the actual check left the control passing, and the control was
the only thing standing behind the rule. Every check here is now one
function, called by the test and by the control, and each control
asserts that the specific function it is proving actually fires.
"""

from __future__ import annotations

import re
from decimal import Decimal
from pathlib import Path

import pytest

from fixture_symbols import RESERVED_ACCOUNTS, RESERVED_SYMBOLS

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
XML_FIXTURES = sorted(FIXTURES.glob("*.xml"))

SYMBOL_ATTRIBUTES = ("symbol", "underlyingSymbol")
ACCOUNT_ATTRIBUTES = ("accountId",)

# Anything whose attribute name ends in `id` or `ref` is a broker
# identifier, whatever it is called.
#
# The previous version listed the six attribute names we had thought of,
# and IBKR's schema has more: `permID` was missing, which is the one
# that is unique and permanent. Naming the shape rather than the
# instances is what stops the list going stale silently.
IDENTIFIER_ATTRIBUTE = re.compile(r"(?i)(id|ref)$")

# Attributes that carry money or size.
PRICE_ATTRIBUTES = ("tradePrice", "markPrice", "strike")
QUANTITY_ATTRIBUTES = ("quantity",)

# Prices are round to a tenth. Round enough that no one could mistake
# them for the output of a matching engine.
PRICE_STEP = Decimal("0.10")
# Quantities are small. A size says something about an account.
MAX_QUANTITY = Decimal(100)
# Dates sit in a fixed synthetic window with no relation to real
# activity.
EARLIEST_YEAR = 2030


def attribute_values(text: str, attribute: str) -> list[str]:
    return re.findall(rf'\b{attribute}="([^"]*)"', text)


def all_attributes(text: str) -> list[tuple[str, str]]:
    return re.findall(r'\b([A-Za-z][A-Za-z0-9]*)="([^"]*)"', text)


# ══════════════════════════════════════════════════════════════════════
#  The checks themselves
#
#  One function per rule in fixtures/README.md, each returning what it
#  objected to. The tests below and the negative controls at the bottom
#  call these and nothing else, so there is no way to weaken a rule and
#  leave its control passing.
# ══════════════════════════════════════════════════════════════════════


def unreserved_symbols(text: str) -> list[str]:
    """Instruments outside the reserved set.

    A positive allowlist rather than a list of real tickers to avoid: a
    denylist of real symbols is unbounded and always incomplete, and
    committing a list of tickers to avoid is itself a statement about
    what someone trades.
    """
    found = []
    for attribute in SYMBOL_ATTRIBUTES:
        for value in attribute_values(text, attribute):
            # An option symbol is the underlying plus an OCC suffix.
            underlying = value.split()[0] if value.split() else value
            if underlying not in RESERVED_SYMBOLS:
                found.append(f"{attribute}={value}")
    return found


def unreserved_accounts(text: str) -> list[str]:
    found = []
    for attribute in ACCOUNT_ATTRIBUTES:
        for value in attribute_values(text, attribute):
            if value not in RESERVED_ACCOUNTS:
                found.append(f"{attribute}={value}")
    return found


def identifiers_without_a_marker(text: str) -> list[str]:
    """Broker identifiers that do not announce themselves as invented.

    A realistic execution id is indistinguishable from a real one to
    anyone reading the file, which makes it impossible to tell at a
    glance whether a fixture is safe.
    """
    found = []
    for name, value in all_attributes(text):
        if not IDENTIFIER_ATTRIBUTE.search(name):
            continue
        if "ZZ" not in value.upper():
            found.append(f"{name}={value}")
    return found


def account_number_shaped(text: str) -> list[str]:
    """The shape itself, wherever it appears.

    Broker account numbers are a letter followed by seven digits. The
    attribute checks only cover the attributes that exist today.
    """
    return re.findall(r"\b[A-Z]\d{7}\b", text)


def unround_prices(text: str) -> list[str]:
    found = []
    for attribute in PRICE_ATTRIBUTES:
        for value in attribute_values(text, attribute):
            try:
                number = Decimal(value)
            except Exception:
                found.append(f"{attribute}={value} (not a number)")
                continue
            if number % PRICE_STEP != 0 or -number.as_tuple().exponent > 2:
                found.append(f"{attribute}={value}")
    return found


def oversized_quantities(text: str) -> list[str]:
    found = []
    for attribute in QUANTITY_ATTRIBUTES:
        for value in attribute_values(text, attribute):
            try:
                number = abs(Decimal(value))
            except Exception:
                found.append(f"{attribute}={value} (not a number)")
                continue
            if number > MAX_QUANTITY:
                found.append(f"{attribute}={value}")
    return found


def dates_outside_the_window(text: str) -> list[str]:
    """A date near today is a date that says something about the author."""
    return [
        value
        for value in re.findall(r"\b(20\d{6})\b", text)
        if int(value[:4]) < EARLIEST_YEAR
    ]


CHECKS = {
    "symbols are from the reserved set": unreserved_symbols,
    "account references are placeholders": unreserved_accounts,
    "identifiers are visibly invented": identifiers_without_a_marker,
    "nothing is shaped like an account number": account_number_shaped,
    "prices are round": unround_prices,
    "quantities are small": oversized_quantities,
    "dates are in the synthetic window": dates_outside_the_window,
}


# ══════════════════════════════════════════════════════════════════════
#  Applied to every fixture
# ══════════════════════════════════════════════════════════════════════


def test_there_are_fixtures_to_check() -> None:
    """A check that examines nothing approves everything."""
    assert XML_FIXTURES, "no XML fixtures found"
    assert len(XML_FIXTURES) >= 5


@pytest.mark.parametrize("path", XML_FIXTURES, ids=lambda p: p.name)
@pytest.mark.parametrize("rule", sorted(CHECKS), ids=lambda r: r)
def test_every_fixture_obeys_every_rule(path: Path, rule: str) -> None:
    text = path.read_text(encoding="utf-8")
    offenders = CHECKS[rule](text)
    assert not offenders, (
        f"{path.name}: {rule} -- {offenders}. The rules are written out in "
        f"fixtures/README.md and enforced here."
    )


def test_the_reserved_sets_are_not_empty() -> None:
    assert len(RESERVED_SYMBOLS) >= 4
    assert len(RESERVED_ACCOUNTS) >= 1
    for symbol in RESERVED_SYMBOLS:
        assert symbol.startswith("ZZ"), f"{symbol} carries no reserved marker"


def test_every_rule_in_the_readme_is_enforced_here() -> None:
    """The README is the statement; this module is the enforcement.

    Each bullet in the fixtures README names the function that holds it
    up. A bullet with no function behind it is a claim nothing checks,
    which is the thing this whole file exists to stop.
    """
    readme = (FIXTURES / "README.md").read_text(encoding="utf-8")
    bullets = re.findall(r"^- \*\*(.+?)\*\*", readme, re.M)
    assert bullets, "the fixtures README has no marked rules"
    assert set(bullets) == set(CHECKS), (
        f"in the README but not enforced: {sorted(set(bullets) - set(CHECKS))}; "
        f"enforced but not stated: {sorted(set(CHECKS) - set(bullets))}"
    )


# ══════════════════════════════════════════════════════════════════════
#  The negative controls
#
#  Each one calls the same function the test above calls. An earlier
#  version re-implemented the predicates here, so weakening the real
#  check left these passing -- a control that cannot fail with the thing
#  it is controlling.
# ══════════════════════════════════════════════════════════════════════

# Assembled from pieces so this file contains no real symbol as a
# literal. The contamination scanner reads source files, and the test
# that proves it works must not itself be a match.
REAL_TICKER = "".join(["S", "P", "Y"])
REAL_ACCOUNT = "U" + "1234567"

PLANTED = (
    f'<Trades><Trade symbol="{REAL_TICKER}" '
    f'underlyingSymbol="{REAL_TICKER}" '
    f'accountId="{REAL_ACCOUNT}" '
    f'execID="0000e0d5.6789abcd.01.01" '
    f'permID="7146498205" '
    f'tradePrice="2.13" '
    f'quantity="4000" '
    f'dateTime="20240304;143000" />'
    f"</Trades>"
)


def test_the_planted_document_trips_every_single_rule() -> None:
    """One document that every check must object to.

    Written as one document rather than seven so that a rule which stops
    firing cannot hide behind a fixture tailored to it.
    """
    silent = [rule for rule, check in CHECKS.items() if not check(PLANTED)]
    assert not silent, f"these rules did not fire on the planted document: {silent}"


@pytest.mark.parametrize("rule", sorted(CHECKS), ids=lambda r: r)
def test_each_rule_is_quiet_on_a_real_fixture(rule: str) -> None:
    """The other half: the rules are not simply objecting to everything."""
    text = XML_FIXTURES[0].read_text(encoding="utf-8")
    assert not CHECKS[rule](text)


def test_the_planted_values_are_the_ones_that_would_matter() -> None:
    """That the plant is a plant.

    If the reserved sets ever grew to include these, the document above
    would be clean and every control would pass by testing nothing.
    """
    assert REAL_TICKER not in RESERVED_SYMBOLS
    assert REAL_ACCOUNT not in RESERVED_ACCOUNTS
    assert "ZZ" not in REAL_TICKER
