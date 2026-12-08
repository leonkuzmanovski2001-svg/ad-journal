"""Parse Flex XML.

`defusedxml` rather than the standard library. A Flex response is
attacker-influenced in the sense that matters: it arrives over the
network. The standard `ElementTree` expands internal general entities,
so a document that declares a few nested ones expands to whatever size
its author chose, inside a process that also serves the interface --
and it accepts such a document without complaint. `defusedxml` refuses
an entity declaration outright.

That difference is the whole reason for the dependency, so it is
measured rather than stated: the same document is fed to both parsers
in tests/test_xml_safety.py, which asserts that the standard one
expands it and that this module rejects it. Swapping the import back
fails that test.

(The often-repeated claim that the standard `ElementTree` also follows
an external entity to a local file is not true of it -- expat resolves
no external entity by default, and the same test asserts that too, so
this note cannot quietly become wrong either.)

Nothing in this module raises on malformed input. A broker returning
something unexpected is an outcome to record, not an exception to
propagate -- and an XML parse error message quotes the document it
failed on.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

from defusedxml import ElementTree

from ad_journal.db.enums import (
    ExecutionSide,
    OptionRight,
    SecurityType,
    SyncErrorCode,
)


@dataclass(frozen=True)
class ParsedExecution:
    """One fill, as read from the statement. Not yet a database row."""

    exec_id: str
    order_id: str | None
    account_ref: str
    conid: str
    symbol: str
    underlying_symbol: str | None
    sec_type: SecurityType
    option_right: OptionRight | None
    strike: float | None
    expiry: date | None
    multiplier: float
    side: ExecutionSide
    quantity: float
    price: float
    proceeds: float | None
    commission: float
    currency: str
    executed_at: datetime
    open_close: str | None
    notes_codes: str | None
    is_expiration: bool = False
    # IBKR's fifoPnlRealized, when the row carries one.
    ibkr_realized_pnl: float | None = None

    @property
    def is_cancelled(self) -> bool:
        """The broker's own marker that this fill was withdrawn.

        `Ca` is a cancellation. A corrected fill arrives as a separate
        row with its own execution id, so the pair is kept rather than
        one overwriting the other.
        """
        return "Ca" in (self.notes_codes or "").split(";")


def _text(root, tag: str) -> str | None:
    found = root.find(f".//{tag}")
    return found.text.strip() if found is not None and found.text else None


def _parse_root(xml: str):
    try:
        return ElementTree.fromstring(xml)
    except Exception:  # noqa: BLE001 - see module docstring
        return None


def parse_reference_code(xml: str) -> tuple[str | None, SyncErrorCode]:
    """Read the reference code out of a SendRequest response."""
    root = _parse_root(xml)
    if root is None:
        return None, SyncErrorCode.MALFORMED_RESPONSE

    reference = _text(root, "ReferenceCode")
    if reference:
        return reference, SyncErrorCode.NONE

    return None, _classify_error(_text(root, "ErrorCode"))


def broker_error_number(xml: str) -> str | None:
    """IBKR's numeric `ErrorCode`, when it is exactly four digits.

    For the log, which is otherwise left knowing only the closed set this
    module maps codes onto -- 1013 and 1020 both arrive there as
    `unknown`, and which one it was is the first question when a sync
    fails. Anything that is not four digits is not a code and is not
    returned: the element is broker-supplied text, and this is the one
    piece of it that reaches a log.

    Enforced by tests/test_sync_logging.py::test_only_a_four_digit_broker_code_reaches_the_log.
    """
    root = _parse_root(xml)
    code = _text(root, "ErrorCode") if root is not None else None
    return code if code is not None and re.fullmatch(r"\d{4}", code) else None


def _classify_error(error_code: str | None) -> SyncErrorCode:
    from ad_journal.flex.client import (
        BUSY_CODES,
        QUERY_ERROR_CODES,
        RATE_LIMIT_CODES,
        REFERENCE_ERROR_CODES,
        STATEMENT_NOT_READY,
        TOKEN_ERROR_CODES,
    )

    if error_code is None:
        return SyncErrorCode.MALFORMED_RESPONSE
    if error_code == STATEMENT_NOT_READY:
        return SyncErrorCode.STATEMENT_NOT_READY
    for codes, outcome in (
        (TOKEN_ERROR_CODES, SyncErrorCode.AUTH_REJECTED),
        (RATE_LIMIT_CODES, SyncErrorCode.RATE_LIMITED),
        (REFERENCE_ERROR_CODES, SyncErrorCode.REFERENCE_INVALID),
        (BUSY_CODES, SyncErrorCode.BROKER_BUSY),
        (QUERY_ERROR_CODES, SyncErrorCode.QUERY_REJECTED),
    ):
        if error_code in codes:
            return outcome
    return SyncErrorCode.UNKNOWN


def classify_statement(xml: str) -> SyncErrorCode:
    """NONE when the document is a statement rather than an error."""
    root = _parse_root(xml)
    if root is None:
        return SyncErrorCode.MALFORMED_RESPONSE

    if root.tag == "FlexStatementResponse" or root.find(".//ErrorCode") is not None:
        return _classify_error(_text(root, "ErrorCode"))

    if root.find(".//FlexStatement") is None:
        return SyncErrorCode.MALFORMED_RESPONSE

    return SyncErrorCode.NONE


def _decimal(value: str | None) -> float | None:
    """A finite number, or nothing.

    `float("nan")` and `float("Infinity")` both succeed, and neither is
    a price. One such value in one row propagates through every
    aggregate that touches it -- `nan` compares false against
    everything and poisons a sum permanently -- and `json.dumps` emits
    a bare `NaN`, which is not JSON and stops the interface parsing the
    response at all.

    Treated as a missing value, which is what an unparseable one
    already becomes.

    Enforced by tests/test_ingest_and_matching.py::test_a_non_finite_number_is_read_as_missing.
    """
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def _flex_wall_clock(value: str | None) -> datetime | None:
    """`YYYYMMDD;HHMMSS`, and the several other shapes Flex emits, as a
    naive wall-clock reading. Naive on purpose: the statement does not
    say which clock it is, and this function does not guess.
    """
    if not value:
        return None
    cleaned = value.replace(";", " ").replace("-", "").replace(":", "").strip()
    for fmt in ("%Y%m%d %H%M%S", "%Y%m%d %H%M", "%Y%m%d"):
        try:
            return datetime.strptime(cleaned, fmt)
        except ValueError:
            continue
    return None


def _flex_datetime(value: str | None, zone: ZoneInfo) -> datetime | None:
    """A statement timestamp, read as wall-clock time in `zone`, in UTC.

    Flex timestamps carry no zone and nothing else in the statement
    names one. An earlier version attached UTC to the bare reading,
    which stored New York wall-clock time four or five hours early and
    defeated `UtcDateTime`'s refusal of naive values by handing it one
    that only looked aware. `zone` is FLEX_STATEMENT_TIMEZONE, and the
    sync refuses a statement whose own clock disagrees with it.

    A reading that names no instant -- inside the hour skipped when the
    clocks go forward -- or two -- inside the hour repeated when they go
    back -- is refused rather than resolved. `fold` would resolve it,
    by picking one; picking is guessing.

    Enforced by tests/test_statement_clock.py::test_a_statement_time_is_read_in_the_configured_zone
    and tests/test_statement_clock.py::test_a_wall_clock_reading_that_is_not_one_instant_is_refused.
    """
    wall = _flex_wall_clock(value)
    if wall is None:
        return None
    first = wall.replace(tzinfo=zone, fold=0)
    second = wall.replace(tzinfo=zone, fold=1)
    if first.utcoffset() != second.utcoffset():
        return None
    return first.astimezone(UTC)


def _flex_date(value: str | None) -> date | None:
    """A calendar date. Dates have no zone to get wrong."""
    wall = _flex_wall_clock(value)
    return wall.date() if wall else None


def _side(buy_sell: str | None, quantity: float) -> ExecutionSide:
    if buy_sell:
        return ExecutionSide.BOT if buy_sell.upper().startswith("B") else ExecutionSide.SLD
    return ExecutionSide.BOT if quantity >= 0 else ExecutionSide.SLD


def _security_type(asset_category: str | None) -> SecurityType:
    return SecurityType.OPT if (asset_category or "").upper() == "OPT" else SecurityType.STK


def _option_right(put_call: str | None) -> OptionRight | None:
    if not put_call:
        return None
    initial = put_call.strip().upper()[:1]
    if initial == "C":
        return OptionRight.CALL
    if initial == "P":
        return OptionRight.PUT
    return None


def _trade_element(element, zone: ZoneInfo) -> ParsedExecution | None:
    get = element.get
    exec_id = get("execID") or get("ibExecID") or get("tradeID")
    conid = get("conid")
    executed_at = _flex_datetime(get("dateTime") or get("tradeDate"), zone)
    quantity = _decimal(get("quantity"))
    price = _decimal(get("tradePrice"))

    if not exec_id or not conid or executed_at is None or quantity is None or price is None:
        return None

    commission = _decimal(get("ibCommission")) or 0.0

    return ParsedExecution(
        exec_id=exec_id,
        order_id=get("orderID") or get("ibOrderID"),
        account_ref=get("accountId") or "",
        conid=conid,
        symbol=(get("symbol") or "").strip(),
        underlying_symbol=(get("underlyingSymbol") or None),
        sec_type=_security_type(get("assetCategory")),
        option_right=_option_right(get("putCall")),
        strike=_decimal(get("strike")),
        expiry=_flex_date(get("expiry") or get("expirationDate")),
        multiplier=_decimal(get("multiplier")) or 1.0,
        side=_side(get("buySell"), quantity),
        # Sign lives in `side`. Storing it twice invites the two to
        # disagree.
        quantity=abs(quantity),
        price=price,
        proceeds=_decimal(get("proceeds")),
        # Flex reports commission as a negative number. Stored positive,
        # because "fees" that are sometimes negative and sometimes
        # positive is how a sum ends up adding them back.
        commission=abs(commission),
        currency=get("currency") or "USD",
        executed_at=executed_at,
        open_close=get("openCloseIndicator"),
        notes_codes=get("notes") or None,
        # IBKR reports an expiration in Trades too, as a closing row at
        # price zero carrying the notes code `Ep`, timed at the expiry.
        # That row is the expiration; see `parse_executions`.
        is_expiration="Ep" in (get("notes") or "").split(";"),
        ibkr_realized_pnl=_decimal(get("fifoPnlRealized")),
    )


def _expiration_element(
    element, expires_at: Callable[[date], datetime]
) -> ParsedExecution | None:
    """An OptionEAE row with transactionType Expiration: the fallback.

    IBKR reports each expiration twice: in OptionEAE, and in Trades as a
    closing row at price zero with the notes code `Ep`. The Trades row is
    the one ingested -- it carries IBKR's own time and its own side and
    quantity -- and an OptionEAE expiration is used only when Trades has
    no `Ep` row for that contract on that date. See `parse_executions`.

    The row carries a date and no time. It is stamped `expires_at(date)`:
    the option session's close plus its tolerance, after every fill the
    session check accepts on that date.

    A correction, kept because the reasoning it replaces was persuasive.
    Midnight stamping was once blamed for mispairing every expiring
    contract in the first real statement, on the evidence that each one
    "had a fill on its expiry date". Those fills were the `Ep` rows: the
    same expirations, reported in Trades. Moving the OptionEAE stamp to
    the close changed when the duplicate opened its phantom short, not
    whether it did. The duplicate was the defect.

    Enforced by tests/test_expirations.py::test_the_trades_row_is_the_expiration_and_optioneae_is_not_counted_twice
    and tests/test_expirations.py::test_optioneae_is_the_fallback_when_trades_has_no_ep_row.
    """
    get = element.get
    if (get("transactionType") or "").strip().lower() != "expiration":
        return None

    conid = get("conid")
    quantity = _decimal(get("quantity"))
    expiry_date = _flex_date(get("date") or get("expiry"))
    if not conid or quantity is None or expiry_date is None:
        return None

    trade_id = get("tradeID") or f"{conid}-{get('date')}"

    return ParsedExecution(
        exec_id=f"EXP-{trade_id}",
        order_id=None,
        account_ref=get("accountId") or "",
        conid=conid,
        symbol=(get("symbol") or "").strip(),
        underlying_symbol=get("underlyingSymbol") or None,
        sec_type=_security_type(get("assetCategory")),
        option_right=_option_right(get("putCall")),
        strike=_decimal(get("strike")),
        expiry=_flex_date(get("expiry")),
        multiplier=_decimal(get("multiplier")) or 1.0,
        # A long position expiring is a sale at zero; a short position
        # expiring is a purchase at zero.
        side=ExecutionSide.SLD if quantity < 0 else ExecutionSide.BOT,
        quantity=abs(quantity),
        price=0.0,
        proceeds=_decimal(get("proceeds")),
        commission=abs(_decimal(get("commisionsAndTax")) or 0.0),
        currency=get("currency") or "USD",
        executed_at=expires_at(expiry_date),
        open_close="C",
        notes_codes=None,
        is_expiration=True,
    )


# The sections of an Activity statement this application can name.
#
# APPEND-ONLY. A section's position is its bit in
# sync_runs.statement_sections; reordering or removing one silently
# rewrites every shape already recorded. A section not listed here is
# counted, not named, so a broker-supplied tag never reaches a column.
#
# Enforced by tests/test_statement_sections.py::test_the_known_sections_are_append_only.
KNOWN_SECTIONS = (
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

# What this application reads, with the name Client Portal shows for it.
# Absent means the query is configured differently, which is refused.
# Present and empty is a period with nothing in it, which is fine: IBKR
# writes an empty section as an empty element -- the first real
# statement had both, and a query lacking them had neither.
REQUIRED_SECTIONS = {
    "Trades": "Trades",
    "OptionEAE": "Option Exercises, Assignments and Expirations",
}


@dataclass(frozen=True)
class StatementShape:
    """Which sections every FlexStatement in a document has."""

    mask: int
    other: int

    @property
    def names(self) -> list[str]:
        return section_names(self.mask)

    @property
    def missing(self) -> list[str]:
        present = set(self.names)
        return [name for name in REQUIRED_SECTIONS if name not in present]


def section_names(mask: int | None) -> list[str]:
    if mask is None:
        return []
    return [name for bit, name in enumerate(KNOWN_SECTIONS) if mask & (1 << bit)]


# The fields each row type must carry for the parser to read it, with
# the label Client Portal shows for it as best known -- the attribute
# name in brackets is what the statement itself carries, and is exact.
#
# A query that leaves one out produces rows the parser skips, every one:
# the second real query lacked the identifiers and produced a valid
# statement, a successful sync and an empty journal. So a statement
# whose rows lack any of these is refused, naming them. Present on every
# row is the test, not non-empty: IBKR writes a selected field as an
# empty attribute when it has no value.
#
# APPEND-ONLY: a field's position is its bit in
# sync_runs.statement_fields_missing.
#
# Enforced by tests/test_statement_fields.py::test_missing_fields_are_refused_and_named.
REQUIRED_FIELDS = (
    ("Trade", "execID|ibExecID|tradeID", "Trade ID or IB Execution ID"),
    ("Trade", "conid", "Conid"),
    ("Trade", "accountId", "Account ID"),
    ("Trade", "dateTime", "Date/Time"),
    ("Trade", "quantity", "Quantity"),
    ("Trade", "tradePrice", "Trade Price"),
    # Without it a close of a position opened before the window opens a
    # short no invariant can see.
    ("Trade", "openCloseIndicator", "Open/Close Indicator"),
    # Without it the Trades row that is an expiration (`Ep`) is a fill,
    # and every expiration is counted twice.
    ("Trade", "notes", "Notes/Codes"),
    # On option rows: without it P&L is a hundredth of the truth.
    ("Trade", "multiplier", "Multiplier"),
    ("OptionEAE", "conid", "Conid"),
    ("OptionEAE", "accountId", "Account ID"),
    ("OptionEAE", "date", "Date"),
    ("OptionEAE", "transactionType", "Transaction Type"),
    ("OptionEAE", "quantity", "Quantity"),
)


def missing_fields(xml: str) -> int:
    """A bitmask over REQUIRED_FIELDS of those some row lacks.

    Only rows the parser reads are checked: Trades rows of an asset
    category it reads, and OptionEAE rows. Multiplier only on options.
    """
    root = _parse_root(xml)
    if root is None:
        return 0
    trades = [
        row
        for row in root.iter("Trade")
        if (row.get("assetCategory") or "").strip().upper() in READ_ASSET_CATEGORIES
    ]
    eae = [row for row in root.iter("OptionEAE") if not len(row) and row.attrib]
    mask = 0
    for bit, (kind, attribute, _label) in enumerate(REQUIRED_FIELDS):
        names = attribute.split("|")
        rows = trades if kind == "Trade" else eae
        if attribute == "multiplier":
            rows = [row for row in rows if (row.get("assetCategory") or "").upper() == "OPT"]
        if any(not any(name in row.attrib for name in names) for row in rows):
            mask |= 1 << bit
    return mask


def field_labels(mask: int | None) -> list[str]:
    """`Trade: Conid (conid)` for each field in the mask."""
    if not mask:
        return []
    return [
        f"{kind}: {label} ({attribute.replace('|', ' or ')})"
        for bit, (kind, attribute, label) in enumerate(REQUIRED_FIELDS)
        if mask & (1 << bit)
    ]


def statement_digest(xml: str) -> int:
    """The first 63 bits of the statement's SHA-256, as an integer."""
    import hashlib

    return int.from_bytes(hashlib.sha256(xml.encode("utf-8")).digest()[:8], "big") >> 1


def archive_label(xml: str) -> str:
    """The query's name, as a filename part: what the kept statement is
    filed under, one per query, so a run of one query never replaces
    another's. Broker-supplied, so reduced to letters, digits, `-` and
    `_`, and capped; `unnamed` when there is nothing left.

    Enforced by tests/test_statement_fields.py::test_each_query_keeps_its_own_statement.
    """
    root = _parse_root(xml)
    name = root.get("queryName") if root is not None else None
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "-", name or "").strip("-")[:40]
    return cleaned or "unnamed"


def statement_period(xml: str) -> tuple[date, date] | None:
    """The days the statement covers: the earliest fromDate and the
    latest toDate across its FlexStatements, as dates in the statement's
    own calendar. None when no statement says.

    Read for one purpose: the provisional fills on these days are
    retired by the sync (ad_journal.flex.provisional), because the
    statement is the record of them now.
    """
    root = _parse_root(xml)
    if root is None:
        return None
    firsts, lasts = [], []
    for statement in root.iter("FlexStatement"):
        try:
            firsts.append(datetime.strptime(statement.get("fromDate") or "", "%Y%m%d").date())
            lasts.append(datetime.strptime(statement.get("toDate") or "", "%Y%m%d").date())
        except ValueError:
            return None
    if not firsts:
        return None
    return min(firsts), max(lasts)


def statement_shape(xml: str) -> StatementShape | None:
    """The sections present in every FlexStatement, or None for a
    document with no statement in it.

    A section is a direct child of FlexStatement. Every statement must
    have it to count as present: a multi-account document whose second
    account lacks Trades is missing Trades.

    Enforced by tests/test_statement_sections.py::test_absent_sections_are_refused_and_named,
    tests/test_statement_sections.py::test_present_but_empty_sections_are_fine
    and tests/test_statement_sections.py::test_an_unknown_section_is_counted_not_named.
    """
    root = _parse_root(xml)
    statements = root.findall(".//FlexStatement") if root is not None else []
    if not statements:
        return None
    per_statement = [{child.tag for child in statement} for statement in statements]
    common = set.intersection(*per_statement)
    every = set.union(*per_statement)
    mask = sum(1 << bit for bit, name in enumerate(KNOWN_SECTIONS) if name in common)
    return StatementShape(mask=mask, other=len(every - set(KNOWN_SECTIONS)))


# Why a row in a statement was not ingested. Each is counted on the sync
# run, so a statement whose rows are dropped does not read as a quiet one.
#
#   unreadable            a Trade or expiration row missing an id, a
#                         contract, a time that is one instant, a quantity
#                         or a price
#   duplicate_expiration  an OptionEAE expiration whose Trades `Ep` row
#                         was ingested instead
#   eae_not_expiration    an OptionEAE exercise or assignment. NOT
#                         HANDLED, and untested against real data: the
#                         first real statement had expirations and no
#                         exercise or assignment, so whether those are
#                         also reported twice, and what their Trades rows
#                         look like, is unknown. They are counted so that
#                         one arriving is visible rather than guessed at.
#   unsupported_asset     a Trades row whose assetCategory is not OPT or
#                         STK: currency conversions (CASH) in the first
#                         real statement. These were once read as stock,
#                         and FX conversions became an open short.
SKIP_REASONS = ("unreadable", "duplicate_expiration", "eae_not_expiration", "unsupported_asset")

# The asset categories this application reads. Anything else is counted
# and not ingested, rather than guessed at.
#
# Enforced by tests/test_pre_window_closes.py::test_a_currency_conversion_is_counted_not_traded.
READ_ASSET_CATEGORIES = frozenset({"OPT", "STK"})


def parse_executions(
    xml: str,
    zone: ZoneInfo,
    expires_at: Callable[[date], datetime],
    skipped: Counter | None = None,
) -> tuple[list[ParsedExecution], SyncErrorCode]:
    """Every fill and expiration in a statement.

    Rows that cannot be read are skipped rather than failing the whole
    statement: one unparseable row should not discard the other four
    hundred. Each skip is counted by reason in `skipped`, if given; see
    SKIP_REASONS.

    An expiration is ingested once. Trades rows carrying `Ep` are the
    expiration; an OptionEAE expiration is ingested only for a contract
    and date that has no `Ep` row. Exercises and assignments are not
    deduplicated -- nothing has been measured about how IBKR reports
    them -- and OptionEAE rows for them are counted and skipped.

    Enforced by tests/test_expirations.py::test_skipped_rows_are_counted_by_reason.

    `zone` is the clock the statement's timestamps are read in. It has
    no default: see `_flex_datetime`. `expires_at` stamps an expiration,
    which has a date and no time: see `_expiration_element`.
    """
    root = _parse_root(xml)
    if root is None:
        return [], SyncErrorCode.MALFORMED_RESPONSE

    status = classify_statement(xml)
    if status is not SyncErrorCode.NONE:
        return [], status

    if skipped is None:
        skipped = Counter()

    found: list[ParsedExecution] = []
    for element in root.iter("Trade"):
        if (element.get("assetCategory") or "").strip().upper() not in READ_ASSET_CATEGORIES:
            skipped["unsupported_asset"] += 1
            continue
        parsed = _trade_element(element, zone)
        if parsed is None:
            skipped["unreadable"] += 1
            continue
        found.append(parsed)

    # (account, contract, date in the statement's zone) of every
    # expiration Trades already reported.
    reported = {
        (e.account_ref, e.conid, e.executed_at.astimezone(zone).date())
        for e in found
        if e.is_expiration
    }

    for element in root.iter("OptionEAE"):
        # The section element shares the rows' tag; it has children or,
        # when empty, no attributes.
        if len(element) or not element.attrib:
            continue
        if (element.get("transactionType") or "").strip().lower() != "expiration":
            skipped["eae_not_expiration"] += 1
            continue
        day = _flex_date(element.get("date") or element.get("expiry"))
        if (element.get("accountId") or "", element.get("conid"), day) in reported:
            skipped["duplicate_expiration"] += 1
            continue
        parsed = _expiration_element(element, expires_at)
        if parsed is None:
            skipped["unreadable"] += 1
            continue
        found.append(parsed)

    # An expiration after any fill at the same instant.
    found.sort(key=lambda e: (e.executed_at, e.is_expiration, e.exec_id))
    return found, SyncErrorCode.NONE
