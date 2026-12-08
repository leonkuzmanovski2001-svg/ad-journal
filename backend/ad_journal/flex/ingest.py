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
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, select, update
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
    session: Session, parsed: list[ParsedExecution], run_id: int | None = None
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
            # The sync run that brought it in.
            sync_run_id=run_id,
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
            ibkr_realized_pnl=item.ibkr_realized_pnl,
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


def closes_without_opening(execution) -> bool:
    """IBKR marks the fill closing (`C`), and not also opening (`O`).

    Expirations are excluded on purpose: an expiration opening a
    position is the double-reporting defect, and must stay visible to
    `trades_opened_by_an_expiration` rather than be absorbed here.

    Enforced by tests/test_pre_window_closes.py::test_a_closing_sale_with_nothing_open_is_a_close_before_the_window.
    """
    if execution.is_expiration:
        return False
    codes = set((execution.open_close or "").replace(";", " ").split())
    return "C" in codes and "O" not in codes


def expires_a_position_opened_before_the_window(execution, opened: bool) -> bool:
    """An expiration that closes a position opened before the window.

    An option bought before the statement's window and expired inside it
    appears only as its expiration -- first met on real data -- and
    lands on a flat position. That is a close before the window, like a stock sold
    inside it, but expirations are also where the double-reporting
    defect showed, so the rule is narrow:

      * IBKR's own Trades row for the expiration (`Ep`, marked `C`), not
        an OptionEAE expiration, which is only ever a fallback; and
      * no execution for this contract has opened a position -- every
        earlier one, if any, was itself a close before the window. That
        reads all the executions stored for the contract, so an opening
        fill from an earlier sync counts even after the window has moved
        past it.

    The double-reporting defect always had a real opening fill before
    the duplicate, so `trades_opened_by_an_expiration` still catches it.

    Enforced by tests/test_window_edge.py::test_an_option_bought_before_the_window_expiring_inside_it_closes_before_the_window,
    tests/test_window_edge.py::test_a_partial_position_sold_and_expired_inside_the_window
    and tests/test_window_edge.py::test_a_duplicate_expiration_after_a_real_position_is_still_refused.
    """
    if opened or not execution.is_expiration:
        return False
    if (execution.exec_id or "").startswith("EXP-"):
        return False
    codes = set((execution.open_close or "").replace(";", " ").split())
    return "C" in codes and "O" not in codes


# What the rebuild consults. A separate name from the one the invariant
# below consults, so a test can break the rebuild alone and watch the
# invariant catch it.
_rebuild_skips = closes_without_opening


def trades_opened_by_a_closing_fill(session: Session) -> int:
    """Trades whose opening execution IBKR marks closing. Always zero.

    The rebuild never builds one: a closing fill on a flat position is a
    close before the window. This counts them anyway, so a change to the
    rebuild that starts building them is refused rather than shipped.

    Enforced by tests/test_pre_window_closes.py::test_a_trade_opened_by_a_closing_fill_refuses_the_sync.
    """
    trades = session.execute(select(Trade)).scalars()
    count = 0
    for trade in trades:
        first = session.execute(
            select(Execution)
            .where(Execution.trade_id == trade.id)
            .order_by(Execution.executed_at, Execution.is_expiration, Execution.id)
            .limit(1)
        ).scalar_one_or_none()
        if first is not None and closes_without_opening(first):
            count += 1
    return count


def trades_opened_by_an_expiration(session: Session) -> int:
    """Trades whose opening execution is an expiration. Always zero.

    An expiration can only close a position. A trade it opens is a
    statement read wrongly -- the first real one produced ten, because
    IBKR reports each expiration twice -- whichever section the duplicate
    or the gap arrives in next. This is the invariant; the dedupe in the
    parser is one fix for one instance of breaking it.

    Enforced by tests/test_expirations.py::test_an_expiration_that_would_open_a_position_refuses_the_sync.
    """
    return session.execute(
        select(func.count())
        .select_from(Trade)
        .where(
            select(Execution.id)
            .where(Execution.trade_id == Trade.id)
            .where(Execution.is_expiration.is_(True))
            .where(Execution.executed_at == Trade.opened_at)
            .exists()
        )
    ).scalar_one()


class PositionInvariantBroken(Exception):
    """Raised inside the ingest so its transaction is rolled back."""

    def __init__(self, code, count: int) -> None:
        super().__init__(code, count)
        self.code = code
        self.count = count


def rebuild_positions(
    session: Session,
    keys: set[tuple[str, str]],
    carry: dict[int, int] | None = None,
    report: dict | None = None,
) -> int:
    """Rebuild every trade for the given (account, contract) pairs.

    FIFO. A trade opens when the position leaves flat and closes when it
    returns to flat, so scaling in and out of one idea is one trade
    rather than four.

    What a person wrote on the old trades goes to the new ones: the
    intent sealed against a trade, and its review. Each follows a fill
    -- the intent its sealing fill, the review the fill that opened its
    trade -- to whichever rebuilt trade now holds that fill. `carry`
    maps a fill that is gone (a provisional one an Activity sync
    retired) to the statement's fill it was matched to. A review with
    nowhere to go, or whose trade another review already took, is held
    (HeldReview), never dropped; `report["held_reviews"]` counts them.

    Enforced by tests/test_provisional.py.
    """
    carry = carry or {}
    saved = _save_work(session, keys)
    rebuilt = 0
    for account_ref, conid in sorted(keys):
        rebuilt += _rebuild_one(session, account_ref, conid)
    held = _restore_work(session, saved, carry)
    if report is not None:
        report["held_reviews"] = report.get("held_reviews", 0) + held
    return rebuilt


_REVIEW_FIELDS = (
    "followed_plan", "exit_reason", "moved_stop", "sizing", "grade", "lesson", "mfe_r", "mae_r",
)


def _opening_fill(session: Session, trade: Trade) -> Execution | None:
    return session.execute(
        select(Execution)
        .where(Execution.trade_id == trade.id)
        .order_by(Execution.executed_at, Execution.is_expiration, Execution.id)
        .limit(1)
    ).scalar_one_or_none()


def _save_work(session: Session, keys: set[tuple[str, str]]) -> dict:
    """The intents and reviews on the trades about to be rebuilt.

    Reviews are copied out and deleted here, before their trades are:
    a review's row is keyed by its trade and goes with it.
    """
    intents, reviews = [], []
    for account_ref, conid in sorted(keys):
        for trade in session.execute(
            select(Trade).where(Trade.account_ref == account_ref).where(Trade.conid == conid)
        ).scalars():
            if trade.intent is not None:
                intents.append((trade.intent, trade.opened_at, account_ref, conid))
            review = trade.review
            if review is None:
                continue
            opening = _opening_fill(session, trade)
            reviews.append(
                {
                    "fields": {name: getattr(review, name) for name in _REVIEW_FIELDS},
                    "mistakes": [m.mistake for m in review.mistakes],
                    "created_at": review.created_at,
                    "updated_at": review.updated_at,
                    "opening_id": opening.id if opening is not None else None,
                    "trade_ref": trade.public_ref,
                    "symbol": trade.symbol,
                    "opened_at": trade.opened_at,
                }
            )
            session.delete(review)
    session.flush()
    return {"intents": intents, "reviews": reviews}


def _restore_work(session: Session, saved: dict, carry: dict[int, int]) -> int:
    from ad_journal.db.models import HeldReview, HeldReviewMistake, Review, ReviewMistake

    def home(execution_id: int | None) -> int | None:
        """The rebuilt trade now holding this fill, or its confirmation."""
        if execution_id is None:
            return None
        fill = session.get(Execution, carry.get(execution_id, execution_id))
        if fill is None or fill.is_void:
            return None
        return fill.trade_id

    for intent, opened_at, account_ref, conid in saved["intents"]:
        sealing = (
            session.get(Execution, intent.sealed_by_execution_id)
            if intent.sealed_by_execution_id
            else None
        )
        target = home(intent.sealed_by_execution_id)
        if target is not None:
            intent.trade_id = target
        elif sealing is None or not sealing.provisional:
            # The sealing fill is in no trade (a close before the
            # window): the rebuilt trade covering the seal's moment.
            _reattach(session, account_ref, conid, [(opened_at, intent)])
        # A provisional sealing fill the statement did not confirm: the
        # intent stays sealed against it and on no trade. The fill is
        # flagged unconfirmed; nothing is guessed.

    taken: set[int] = set()
    held = 0
    for saved_review in saved["reviews"]:
        target = home(saved_review["opening_id"])
        if target is not None and target not in taken and session.get(Review, target) is None:
            taken.add(target)
            review = Review(trade_id=target, **saved_review["fields"])
            review.created_at = saved_review["created_at"]
            review.updated_at = saved_review["updated_at"]
            review.mistakes = [ReviewMistake(mistake=m) for m in saved_review["mistakes"]]
            session.add(review)
            continue
        held_review = HeldReview(
            held_at=datetime.now(UTC),
            trade_ref=saved_review["trade_ref"],
            symbol=saved_review["symbol"],
            opened_at=saved_review["opened_at"],
            opening_execution_id=saved_review["opening_id"],
            **saved_review["fields"],
        )
        held_review.mistakes = [HeldReviewMistake(mistake=m) for m in saved_review["mistakes"]]
        session.add(held_review)
        held += 1
    session.flush()
    return held


def _rebuild_one(session: Session, account_ref: str, conid: str) -> int:
    executions = list(
        session.execute(
            select(Execution)
            .where(Execution.account_ref == account_ref)
            .where(Execution.conid == conid)
            .where(Execution.is_void.is_(False))
            # An expiration after any fill at the same instant; see
            # ad_journal.flex.parser._expiration_element.
            .order_by(Execution.executed_at, Execution.is_expiration, Execution.id)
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
    # ORM updates, which bring the objects already in the session into
    # step. A Core update left them holding the old trade id while the
    # row held NULL; SQLite reuses a deleted trade's id, so a rebuilt
    # trade could get the same one, setting it back read as no change,
    # and the row was never written -- a fill, or an intent, quietly on
    # no trade. Enforced by tests/test_provisional.py.
    for trade in previous:
        session.execute(
            update(Execution)
            .where(Execution.trade_id == trade.id)
            .values(trade_id=None)
            .execution_options(synchronize_session="fetch")
        )
        session.execute(
            update(Intent)
            .where(Intent.trade_id == trade.id)
            .values(trade_id=None)
            .execution_options(synchronize_session="fetch")
        )
    if previous:
        session.execute(delete(Trade).where(Trade.id.in_([t.id for t in previous])))
        session.flush()

    built = 0
    position = 0.0
    group: list[Execution] = []

    # Whether any execution for this contract has opened a position yet.
    opened = False
    for execution in executions:
        execution.closes_before_window = False
        if position == 0 and (
            _rebuild_skips(execution)
            or expires_a_position_opened_before_the_window(execution, opened)
        ):
            # A fill IBKR marks closing, with nothing open to close: the
            # position was opened before the statement's window. It is
            # recorded as that, with IBKR's realised P&L, and opens no
            # trade -- inventing the entry it closed is not an option.
            execution.closes_before_window = True
            continue
        opened = True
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
        is_provisional=any(e.provisional for e in group),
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


def _compatible(
    intent: Intent, execution: Execution, window_minutes: int, observed_at: datetime
) -> bool:
    # Our clock against our clock. `observed_at` is when this sync
    # received the statement and `intent.created_at` is when this server
    # stored the intent; neither passes through FLEX_STATEMENT_TIMEZONE,
    # so these two hold when the zone is wrong in a way the statement
    # clock check did not catch.
    #
    # A fill listed in a statement we hold happened before we received
    # it. An intent stored at or after that moment therefore came after
    # the fill, whatever the fill's timestamp says.
    #
    # Enforced by tests/test_statement_clock.py::test_an_intent_written_after_the_statement_arrived_never_seals.
    if intent.created_at >= observed_at:
        return False
    # And a fill stamped later than the moment we received the statement
    # listing it is a timestamp that is wrong, by however much.
    #
    # Enforced by tests/test_statement_clock.py::test_a_fill_stamped_after_the_statement_arrived_never_seals.
    if execution.executed_at > observed_at:
        return False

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
    session: Session,
    executions: list[Execution],
    *,
    window_minutes: int,
    observed_at: datetime,
) -> tuple[int, int]:
    """Seal armed intents against opening fills.

    Returns (sealed, ambiguous).

    When two armed intents are equally good candidates for one fill, the
    result is neither. Attaching the wrong intent to a trade is worse
    than leaving the link empty: an unmatched trade is visibly
    unmatched, whereas a wrongly matched one reads as evidence and is
    wrong. The trade is flagged instead, and resolved by hand.

    `observed_at` is our clock when the statement arrived. No default:
    a matcher that cannot say when it saw the fills cannot apply the
    rules in `_compatible` that do not depend on the statement's zone.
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
            if _compatible(intent, execution, window_minutes, observed_at)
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
