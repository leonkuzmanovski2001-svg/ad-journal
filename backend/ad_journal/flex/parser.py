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
from dataclasses import dataclass
from datetime import UTC, date, datetime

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


def _classify_error(error_code: str | None) -> SyncErrorCode:
    from ad_journal.flex.client import AUTH_ERROR_CODES, STATEMENT_NOT_READY

    if error_code is None:
        return SyncErrorCode.MALFORMED_RESPONSE
    if error_code == STATEMENT_NOT_READY:
        return SyncErrorCode.STATEMENT_NOT_READY
    if error_code in AUTH_ERROR_CODES:
        return SyncErrorCode.AUTH_REJECTED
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


def _flex_datetime(value: str | None) -> datetime | None:
    """`YYYYMMDD;HHMMSS`, and the several other shapes Flex emits.

    Stored as UTC. The broker reports in the account's configured
    timezone; converting to a session-local wall clock is a display
    concern and happens nowhere near storage.
    """
    if not value:
        return None
    cleaned = value.replace(";", " ").replace("-", "").replace(":", "").strip()
    for fmt in ("%Y%m%d %H%M%S", "%Y%m%d %H%M", "%Y%m%d"):
        try:
            return datetime.strptime(cleaned, fmt).replace(tzinfo=UTC)
        except ValueError:
            continue
    return None


def _flex_date(value: str | None) -> date | None:
    parsed = _flex_datetime(value)
    return parsed.date() if parsed else None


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


def _trade_element(element) -> ParsedExecution | None:
    get = element.get
    exec_id = get("execID") or get("ibExecID") or get("tradeID")
    conid = get("conid")
    executed_at = _flex_datetime(get("dateTime") or get("tradeDate"))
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
    )


def _expiration_element(element) -> ParsedExecution | None:
    """An OptionEAE row with transactionType Expiration.

    Ingested as a real event rather than inferred from a position that
    closed with no closing fill, so an expiry is distinguishable from a
    statement that is simply incomplete.
    """
    get = element.get
    if (get("transactionType") or "").strip().lower() != "expiration":
        return None

    conid = get("conid")
    quantity = _decimal(get("quantity"))
    expiry_date = _flex_datetime(get("date") or get("expiry"))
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
        executed_at=expiry_date,
        open_close="C",
        notes_codes=None,
        is_expiration=True,
    )


def parse_executions(xml: str) -> tuple[list[ParsedExecution], SyncErrorCode]:
    """Every fill and expiration in a statement.

    Rows that cannot be read are skipped rather than failing the whole
    statement: one unparseable row should not discard the other four
    hundred. The count of what was skipped is the caller's to notice.
    """
    root = _parse_root(xml)
    if root is None:
        return [], SyncErrorCode.MALFORMED_RESPONSE

    status = classify_statement(xml)
    if status is not SyncErrorCode.NONE:
        return [], status

    found: list[ParsedExecution] = []
    for element in root.findall(".//Trade"):
        parsed = _trade_element(element)
        if parsed is not None:
            found.append(parsed)

    for element in root.findall(".//OptionEAE"):
        parsed = _expiration_element(element)
        if parsed is not None:
            found.append(parsed)

    found.sort(key=lambda e: (e.executed_at, e.exec_id))
    return found, SyncErrorCode.NONE
