"""Turn parsed fills into executions, trades, and sealed intents.

The order matters and is the same every time:

    1. Insert executions, keyed on the broker's execution id.
    2. Rebuild every affected position from scratch.
    3. Offer each opening fill to the matcher.

Step 2 is a rebuild rather than an update because a correction can
change a fill that a trade was already built from. Recomputing from the
surviving executions is the only way to get an answer that does not
depend on the order corrections happened to arrive in.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ad_journal.db.enums import Direction, ExecutionSide, IntentStatus
from ad_journal.db.models import Execution, Intent, Trade
from ad_journal.db.seal import seal_intent
from ad_journal.flex.parser import ParsedExecution


@dataclass
class IngestReport:
    executions_seen: int = 0
    executions_new: int = 0
    trades_rebuilt: int = 0
    intents_sealed: int = 0
    ambiguous: int = 0


# ══════════════════════════════════════════════════════════════════════
#  Executions
# ══════════════════════════════════════════════════════════════════════


def ingest_executions(
    session: Session, parsed: list[ParsedExecution]
) -> tuple[list[Execution], int]:
    """Insert what is new. Returns the new rows and how many were seen.

    Idempotent on `exec_id`. Flex reports overlap between runs by
    design -- a query for "last week" run daily returns the same fills
    six more times -- so re-ingesting a statement has to be a no-op or
    every position would be counted seven times.
    """
    if not parsed:
        return [], 0

    incoming = {p.exec_id for p in parsed}
    existing = set(
        session.execute(
            select(Execution.exec_id).where(Execution.exec_id.in_(incoming))
        ).scalars()
    )

    created: list[Execution] = []
    for item in parsed:
        if item.exec_id in existing:
            continue
        row = Execution(
            exec_id=item.exec_id,
            order_id=item.order_id,
            account_ref=item.account_ref,
            conid=item.conid,
            symbol=item.symbol,
            underlying_symbol=item.underlying_symbol,
            sec_type=item.sec_type,
            option_right=item.option_right,
            strike=item.strike,
            expiry=item.expiry,
            multiplier=item.multiplier,
            side=item.side,
            quantity=item.quantity,
            price=item.price,
            proceeds=item.proceeds,
            commission=item.commission,
            currency=item.currency,
            executed_at=item.executed_at,
            open_close=item.open_close,
            notes_codes=item.notes_codes,
            is_expiration=item.is_expiration,
            is_void=item.is_cancelled,
        )
        session.add(row)
        created.append(row)
        # Guards against a statement that lists the same execution id
        # twice, which would otherwise hit the unique constraint.
        existing.add(item.exec_id)

    session.flush()
    _apply_cancellations(session, parsed)
    return created, len(parsed)


def _apply_cancellations(session: Session, parsed: list[ParsedExecution]) -> None:
    """Void exactly the executions the broker marked cancelled.

    Keyed on execution id, never on order id. One order can fill in
    several parts, and cancelling by order would void the partial fills
    that were never withdrawn -- which then silently changes the average
    entry price of a trade that was reported correctly.

    A correction arrives as a re-report of the original execution
    carrying a cancellation flag, plus a new execution with its own id.
    The re-report is skipped by the idempotency check on insert, so the
    flag has to be applied here to the row that already exists. That is
    not rewriting history: the broker is telling us this fill did not
    happen, and both rows stay so that what it said at the time remains
    recoverable.
    """
    cancelled = {p.exec_id for p in parsed if p.is_cancelled}
    if not cancelled:
        return

    for row in session.execute(
        select(Execution).where(Execution.exec_id.in_(cancelled))
    ).scalars():
        row.is_void = True
    session.flush()


# ══════════════════════════════════════════════════════════════════════
#  Trades
# ══════════════════════════════════════════════════════════════════════


def _signed(execution: Execution) -> float:
    quantity = float(execution.quantity)
    return quantity if execution.side is ExecutionSide.BOT else -quantity


def rebuild_positions(session: Session, keys: set[tuple[str, str]]) -> int:
    """Rebuild every trade for the given (account, contract) pairs.

    FIFO. A trade opens when the position leaves flat and closes when it
    returns to flat, so scaling in and out of one idea is one trade
    rather than four.
    """
    rebuilt = 0
    for account_ref, conid in sorted(keys):
        rebuilt += _rebuild_one(session, account_ref, conid)
    return rebuilt


def _rebuild_one(session: Session, account_ref: str, conid: str) -> int:
    executions = list(
        session.execute(
            select(Execution)
            .where(Execution.account_ref == account_ref)
            .where(Execution.conid == conid)
            .where(Execution.is_void.is_(False))
            .order_by(Execution.executed_at, Execution.id)
        ).scalars()
    )

    previous = list(
        session.execute(
            select(Trade)
            .where(Trade.account_ref == account_ref)
            .where(Trade.conid == conid)
            .order_by(Trade.opened_at)
        ).scalars()
    )
    # Intents keep their link across a rebuild: the intent's claim did
    # not change, only the row describing where it ended up. Recorded
    # before the old trades are removed, then re-attached by position.
    preserved = [(trade.opened_at, trade.intent) for trade in previous if trade.intent]

    for trade in previous:
        session.execute(
            Execution.__table__.update()
            .where(Execution.trade_id == trade.id)
            .values(trade_id=None)
        )
        session.execute(
            Intent.__table__.update()
            .where(Intent.trade_id == trade.id)
            .values(trade_id=None)
        )
    if previous:
        session.execute(delete(Trade).where(Trade.id.in_([t.id for t in previous])))
        session.flush()

    built = 0
    position = 0.0
    group: list[Execution] = []

    for execution in executions:
        was_flat = position == 0
        group.append(execution)
        position += _signed(execution)

        if was_flat and position == 0:
            # An opening and closing fill of equal size at the same
            # instant. Still one trade.
            _create_trade(session, account_ref, conid, group)
            built += 1
            group = []
        elif position == 0:
            _create_trade(session, account_ref, conid, group)
            built += 1
            group = []

    if group:
        _create_trade(session, account_ref, conid, group, is_open=True)
        built += 1

    session.flush()
    _reattach(session, account_ref, conid, preserved)
    return built


def _reattach(session: Session, account_ref: str, conid: str, preserved) -> None:
    if not preserved:
        return
    trades = list(
        session.execute(
            select(Trade)
            .where(Trade.account_ref == account_ref)
            .where(Trade.conid == conid)
            .order_by(Trade.opened_at)
        ).scalars()
    )
    for opened_at, intent in preserved:
        # The rebuilt trade covering the moment the intent was sealed.
        for trade in trades:
            if trade.opened_at <= (intent.sealed_at or opened_at) and (
                trade.closed_at is None or trade.closed_at >= (intent.sealed_at or opened_at)
            ):
                intent.trade_id = trade.id
                break


def _create_trade(
    session: Session,
    account_ref: str,
    conid: str,
    group: list[Execution],
    *,
    is_open: bool = False,
) -> Trade:
    first = group[0]
    direction = Direction.LONG if first.side is ExecutionSide.BOT else Direction.SHORT

    opening = [e for e in group if e.side is first.side]
    closing = [e for e in group if e.side is not first.side]

    opened_quantity = sum(float(e.quantity) for e in opening)
    avg_entry = (
        sum(float(e.price) * float(e.quantity) for e in opening) / opened_quantity
        if opened_quantity
        else 0.0
    )
    closed_quantity = sum(float(e.quantity) for e in closing)
    avg_exit = (
        sum(float(e.price) * float(e.quantity) for e in closing) / closed_quantity
        if closed_quantity
        else None
    )

    fees = sum(float(e.commission) for e in group)
    multiplier = float(first.multiplier or 1)

    gross = None
    if avg_exit is not None and closed_quantity:
        per_unit = (avg_exit - avg_entry) if direction is Direction.LONG else (avg_entry - avg_exit)
        gross = per_unit * closed_quantity * multiplier

    closed_at = max((e.executed_at for e in closing), default=None) if closing else None
    opened_at = min(e.executed_at for e in opening) if opening else first.executed_at

    held = None
    if closed_at is not None:
        held = int((closed_at - opened_at) / timedelta(minutes=1))

    trade = Trade(
        public_ref=_next_public_ref(session),
        account_ref=account_ref,
        conid=conid,
        symbol=first.symbol,
        underlying_symbol=first.underlying_symbol,
        sec_type=first.sec_type,
        option_right=first.option_right,
        strike=first.strike,
        expiry=first.expiry,
        direction=direction,
        opened_at=opened_at,
        closed_at=closed_at,
        held_minutes=held,
        quantity_opened=opened_quantity or float(first.quantity),
        avg_entry_px=avg_entry,
        avg_exit_px=avg_exit,
        gross_pnl=gross,
        fees=fees,
        net_pnl=(gross - fees) if gross is not None else None,
        is_open=is_open or closed_at is None,
        expired_worthless=any(e.is_expiration for e in closing),
    )
    session.add(trade)
    session.flush()

    for execution in group:
        execution.trade_id = trade.id
    session.flush()
    return trade


def _next_public_ref(session: Session) -> str:
    highest = session.execute(select(Trade.id).order_by(Trade.id.desc()).limit(1)).scalar()
    return f"AD-{1000 + (highest or 0) + 1}"


# ══════════════════════════════════════════════════════════════════════
#  Matching
# ══════════════════════════════════════════════════════════════════════


def _contract_specificity(intent: Intent) -> int:
    """How precisely an intent names its contract. Higher wins."""
    return sum(
        1
        for value in (intent.option_right, intent.strike, intent.expiry)
        if value is not None
    )


def _compatible(intent: Intent, execution: Execution, window_minutes: int) -> bool:
    # Never seal on a fill that predates the intent. This is the rule
    # the entire design rests on: without it, an intent written after
    # the fact could attach itself to a trade that already happened,
    # and every claim the application makes becomes decoration.
    if execution.executed_at < intent.created_at:
        return False

    if execution.executed_at > intent.created_at + timedelta(minutes=window_minutes):
        return False

    if intent.side is Direction.LONG and execution.side is not ExecutionSide.BOT:
        return False
    if intent.side is Direction.SHORT and execution.side is not ExecutionSide.SLD:
        return False

    underlying = (execution.underlying_symbol or execution.symbol or "").upper()
    if intent.symbol.upper() not in (underlying, (execution.symbol or "").upper()):
        return False

    if intent.option_right is not None and intent.option_right is not execution.option_right:
        return False
    if intent.strike is not None and execution.strike is not None:
        if abs(float(intent.strike) - float(execution.strike)) > 1e-6:
            return False
    if intent.expiry is not None and execution.expiry is not None:
        if intent.expiry != execution.expiry:
            return False

    return True


def match_and_seal(
    session: Session, executions: list[Execution], *, window_minutes: int
) -> tuple[int, int]:
    """Seal armed intents against opening fills.

    Returns (sealed, ambiguous).

    When two armed intents are equally good candidates for one fill, the
    result is neither. Attaching the wrong intent to a trade is worse
    than leaving the link empty: an unmatched trade is visibly
    unmatched, whereas a wrongly matched one reads as evidence and is
    wrong. The trade is flagged instead, and resolved by hand.
    """
    sealed = 0
    ambiguous = 0

    for execution in executions:
        if execution.is_void or execution.trade_id is None:
            continue

        trade = session.get(Trade, execution.trade_id)
        if trade is None or trade.intent is not None:
            continue
        # Only the fill that opened the position can seal.
        if execution.executed_at != trade.opened_at:
            continue

        candidates = [
            intent
            for intent in session.execute(
                select(Intent).where(Intent.status == IntentStatus.ARMED)
            ).scalars()
            if _compatible(intent, execution, window_minutes)
        ]

        if not candidates:
            continue

        if len(candidates) > 1:
            best = max(_contract_specificity(i) for i in candidates)
            most_specific = [i for i in candidates if _contract_specificity(i) == best]
            if len(most_specific) > 1:
                # Genuinely indistinguishable. Refuse.
                trade.needs_attention = True
                ambiguous += 1
                session.flush()
                continue
            candidates = most_specific

        intent = candidates[0]
        if seal_intent(
            session,
            intent.id,
            execution_id=execution.id,
            sealed_at=execution.executed_at,
            playbook_name=intent.playbook.name if intent.playbook else None,
            trade_id=trade.id,
        ):
            sealed += 1
        session.flush()

    return sealed, ambiguous


def expire_stale_intents(session: Session, *, window_minutes: int, now) -> int:
    """Armed intents whose window passed with no fill.

    They were never sealed, so they stay editable and deletable. An
    intent you armed and did not take is not evidence of anything.
    """
    cutoff = now - timedelta(minutes=window_minutes)
    stale = list(
        session.execute(
            select(Intent)
            .where(Intent.status == IntentStatus.ARMED)
            .where(Intent.created_at < cutoff)
        ).scalars()
    )
    for intent in stale:
        intent.status = IntentStatus.EXPIRED
    session.flush()
    return len(stale)
