"""Fills from TWS in the journal before the statement has them.

The desktop app captures the day's fills from TWS (ad_journal.desktop
.capture). Each is written to `executions` as PROVISIONAL, and trades
build from them like any other fill, so the calendar, the stats and
Trades show the day as it happens. Their commission is TWS's and their
P&L is built from TWS's prices: neither is final.

The Activity statement is the record. When a sync succeeds, every
provisional fill on a day the statement covers is retired -- voided,
so no trade is built from it, and stamped -- and the statement's fills
stand alone. Days after the statement's last day keep theirs. No
capture adds a fill on or before a day a statement covered. So a day is
built from TWS's fills or from the statement's, never both.

A retired fill is kept, not deleted: an intent sealed against it points
at it, and a seal's fill can never be removed or replaced
(intents.sealed_by_execution_id is sealed and RESTRICT). What was done
on a provisional trade is carried to the statement's fill it is matched
to -- by execution ID when the exec-ID check found TWS's and Flex's IDs
the SAME, otherwise by contract, side, quantity, price and a time
within MATCH_WITHIN -- and a fill with no match is flagged unconfirmed,
its review held, its seal left on it. Nothing is re-sealed.

Enforced by tests/test_provisional.py.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ad_journal.db.enums import ExecutionSide, OptionRight, SecurityType, SyncStatus
from ad_journal.db.models import Execution, SyncRun

PREFIX = "tws:"
MATCH_WITHIN = timedelta(seconds=60)
# Where a provisional fill's account comes from when no statement has
# named one yet. A statement's fills replace these anyway.
UNKNOWN_ACCOUNT = "TWS"


def tws_id(execution: Execution) -> str:
    return execution.exec_id[len(PREFIX):] if execution.exec_id.startswith(PREFIX) else execution.exec_id


def _day(moment: datetime, zone: ZoneInfo) -> date:
    return moment.astimezone(zone).date()


def covered_through(session: Session, zone: ZoneInfo) -> date | None:
    """The last day an Activity statement has covered: the latest toDate
    of a sync that succeeded, or the day of the latest statement fill."""
    to_date = session.execute(
        select(func.max(SyncRun.statement_to_date)).where(SyncRun.status == SyncStatus.OK)
    ).scalar()
    latest = session.execute(
        select(func.max(Execution.executed_at)).where(Execution.provisional.is_(False))
    ).scalar()
    days = [d for d in (to_date, _day(latest, zone) if latest else None) if d is not None]
    return max(days) if days else None


# ══════════════════════════════════════════════════════════════════════
#  From the capture
# ══════════════════════════════════════════════════════════════════════


# Why a captured fill was not written, for the Sync result.
COVERED = "covered"  # its day is covered by a statement, which holds it
NO_SIDE = "no_side"  # captured before the capture kept a side
NO_CONTRACT = "no_contract"  # TWS never described its contract
UNREADABLE = "unreadable"  # a time, quantity or price that could not be read


@dataclass(frozen=True)
class SkippedFill:
    reason: str
    at: datetime | None
    contract: str


@dataclass
class IngestReport:
    created: list[Execution] = field(default_factory=list)
    skipped_covered: int = 0
    skipped_incomplete: int = 0
    # Each fill not written, with its reason: the Sync result lists them.
    skipped: list[SkippedFill] = field(default_factory=list)
    covered_through: date | None = None


def _expiry(text: str) -> date | None:
    try:
        return datetime.strptime(text[:8], "%Y%m%d").date() if text else None
    except ValueError:
        return None


def ingest_capture(session: Session, fills: dict[str, dict], zone: ZoneInfo) -> IngestReport:
    """Write the captured fills that are new, provisional.

    Skips a fill on a day a statement has covered -- the statement's
    fill is the record of it -- and one the capture could not describe
    (no side, no symbol): a fill is never guessed at.
    """
    report = IngestReport()
    through = covered_through(session, zone)
    report.covered_through = through
    account = session.execute(
        select(Execution.account_ref)
        .where(Execution.provisional.is_(False))
        .order_by(Execution.executed_at.desc())
        .limit(1)
    ).scalar() or UNKNOWN_ACCOUNT
    known = set(
        session.execute(
            select(Execution.exec_id).where(
                Execution.exec_id.in_([PREFIX + i for i in fills] + list(fills))
            )
        ).scalars()
    )

    def skip(reason: str, at: datetime | None, contract: str) -> None:
        report.skipped.append(SkippedFill(reason, at, contract))
        if reason == COVERED:
            report.skipped_covered += 1
        else:
            report.skipped_incomplete += 1

    for raw, fill in sorted(fills.items(), key=lambda kv: str(kv[1].get("time"))):
        if PREFIX + raw in known or raw in known:
            continue
        contract = str(fill.get("local_symbol") or "") or str(fill.get("symbol") or "")

        try:
            at = datetime.fromisoformat(str(fill["time"]))
            at = at if at.tzinfo else at.replace(tzinfo=UTC)
        except (KeyError, TypeError, ValueError):
            skip(UNREADABLE, None, contract)
            continue
        # The statement is the record of a covered day, whatever the
        # capture knew of the fill.
        if through is not None and _day(at, zone) <= through:
            skip(COVERED, at, contract)
            continue
        try:
            side = ExecutionSide(str(fill.get("side") or ""))
        except ValueError:
            skip(NO_SIDE, at, contract)
            continue
        try:
            sec_type = SecurityType(str(fill.get("sec_type") or ""))
            underlying = str(fill.get("symbol") or "")
            symbol = str(fill.get("local_symbol") or "") or underlying
            quantity = abs(float(fill["shares"]))
            price = float(fill["price"])
        except (KeyError, TypeError, ValueError):
            skip(NO_CONTRACT if not contract else UNREADABLE, at, contract)
            continue
        if not symbol:
            skip(NO_CONTRACT, at, contract)
            continue
        if quantity <= 0:
            skip(UNREADABLE, at, contract)
            continue
        is_option = sec_type is SecurityType.OPT
        right = str(fill.get("right") or "")
        commission = fill.get("commission")
        row = Execution(
            exec_id=PREFIX + raw,
            account_ref=account,
            conid=str(fill["conid"]),
            symbol=symbol[:40],
            underlying_symbol=underlying[:20] if is_option else None,
            sec_type=sec_type,
            option_right=OptionRight(right) if is_option and right in ("C", "P") else None,
            strike=float(fill.get("strike") or 0) if is_option else None,
            expiry=_expiry(str(fill.get("expiry") or "")) if is_option else None,
            multiplier=float(fill.get("multiplier") or 1) or 1.0,
            side=side,
            quantity=quantity,
            price=price,
            proceeds=None,
            commission=abs(float(commission)) if commission is not None else 0.0,
            currency="USD",
            executed_at=at,
            provisional=True,
        )
        session.add(row)
        report.created.append(row)
        known.add(PREFIX + raw)
    session.flush()
    return report


# ══════════════════════════════════════════════════════════════════════
#  When the statement arrives
# ══════════════════════════════════════════════════════════════════════


@dataclass
class RetireReport:
    keys: set[tuple[str, str]] = field(default_factory=set)
    # A retired provisional fill's id -> the statement fill it matched.
    carry: dict[int, int] = field(default_factory=dict)
    retired: int = 0
    unconfirmed: int = 0


def _window(first: date, last: date, zone: ZoneInfo) -> tuple[datetime, datetime]:
    start = datetime.combine(first, time(0), tzinfo=zone).astimezone(UTC)
    end = datetime.combine(last + timedelta(days=1), time(0), tzinfo=zone).astimezone(UTC)
    return start, end


def _same_fill(p: Execution, f: Execution) -> bool:
    return (
        p.conid == f.conid
        and p.side is f.side
        and abs(float(p.quantity) - float(f.quantity)) < 1e-9
        and abs(float(p.price) - float(f.price)) < 1e-6
        and abs(p.executed_at - f.executed_at) <= MATCH_WITHIN
    )


def retire_covered(
    session: Session,
    first: date,
    last: date,
    zone: ZoneInfo,
    *,
    by_id: bool,
    now: datetime,
) -> RetireReport:
    """Retire the provisional fills on the statement's days, each matched
    to the statement fill that replaces it, or flagged unconfirmed."""
    report = RetireReport()
    start, end = _window(first, last, zone)
    provisional = list(
        session.execute(
            select(Execution)
            .where(Execution.provisional.is_(True))
            .where(Execution.superseded_at.is_(None))
            .where(Execution.executed_at >= start)
            .where(Execution.executed_at < end)
            .order_by(Execution.executed_at, Execution.id)
        ).scalars()
    )
    if not provisional:
        return report
    statement = list(
        session.execute(
            select(Execution)
            .where(Execution.provisional.is_(False))
            .where(Execution.is_void.is_(False))
            .where(Execution.executed_at >= start - MATCH_WITHIN)
            .where(Execution.executed_at < end + MATCH_WITHIN)
        ).scalars()
    )
    by_exec_id = {f.exec_id: f for f in statement}
    used: set[int] = set()

    for p in provisional:
        match = None
        if by_id:
            candidate = by_exec_id.get(tws_id(p))
            if candidate is not None and candidate.id not in used:
                match = candidate
        else:
            near = [f for f in statement if f.id not in used and _same_fill(p, f)]
            if near:
                match = min(near, key=lambda f: (abs(f.executed_at - p.executed_at), f.id))
        p.superseded_at = now
        p.is_void = True
        report.retired += 1
        report.keys.add((p.account_ref, p.conid))
        if match is None:
            p.unconfirmed = True
            report.unconfirmed += 1
            continue
        used.add(match.id)
        p.confirmed_by_execution_id = match.id
        report.carry[p.id] = match.id
        report.keys.add((match.account_ref, match.conid))
    session.flush()
    return report
