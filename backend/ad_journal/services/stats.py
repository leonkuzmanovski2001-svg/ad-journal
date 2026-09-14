"""Statistics.

Every figure here is computed from closed trades only. An open position
has no realised result, and including a paper gain in a net figure means
the headline number moves when the market moves rather than when you
trade -- which is the opposite of what a journal is for.

Day grouping and the hour histogram use `DISPLAY_TIMEZONE`, defaulting
to UTC. Storage stays UTC everywhere; this is the only place a local
wall clock enters, because "which day was that trade on" is a question
about a trading session rather than about an instant.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ad_journal.db.enums import Emotion, Grade, Mistake
from ad_journal.db.models import Intent, Playbook, Review, ReviewMistake, Trade

# Grades A and B count as having followed the plan. The interface says
# so in the panel note, and the matrix splits on grade rather than on
# the separate `followed_plan` field.
PLAN_GRADES = {Grade.A, Grade.B}


def _as_utc(moment: datetime | None) -> datetime | None:
    """A range bound with no offset is read as UTC."""
    if moment is None or moment.tzinfo is not None:
        return moment
    return moment.replace(tzinfo=UTC)


async def closed_trades(
    session: AsyncSession,
    *,
    since: datetime | None = None,
    until: datetime | None = None,
) -> list[Trade]:
    query = (
        select(Trade)
        .where(Trade.is_open.is_(False))
        .options(
            selectinload(Trade.review).selectinload(Review.mistakes),
            selectinload(Trade.intent).selectinload(Intent.playbook),
        )
        .order_by(Trade.closed_at)
    )
    # Naive input is assumed to be UTC rather than refused.
    #
    # `UtcDateTime` refuses a naive value on the way into storage, which
    # is right: a stored timestamp with no offset is a timestamp whose
    # meaning depends on where it is read. It was never meant to govern
    # a query parameter, and it did -- `?since=2025-01-01`, the most
    # natural thing a caller can send, reached the bind processor and
    # came back a 500.
    #
    # A range filter is not a stored value, the application is UTC
    # throughout, and a filter is inclusive at both ends here, so the
    # assumption cannot silently drop a row that a correct reading would
    # have kept.
    #
    # Enforced by tests/test_api.py::test_a_bare_date_is_an_acceptable_range_bound.
    since = _as_utc(since)
    until = _as_utc(until)

    if since is not None:
        query = query.where(Trade.closed_at >= since)
    if until is not None:
        query = query.where(Trade.closed_at <= until)
    return list((await session.execute(query)).scalars().all())


def _net(trade: Trade) -> float:
    return float(trade.net_pnl or 0)


def _r(trade: Trade) -> float | None:
    return float(trade.realized_r) if trade.realized_r is not None else None


def _expectancy(trades: list[Trade]) -> float | None:
    """Average R, over trades that have an R.

    A trade with no matching intent has no stop, so it has no R. It is
    excluded from this average rather than counted as zero -- counting
    it as zero would drag expectancy toward the middle in proportion to
    how much history predates the journal.
    """
    values = [r for r in (_r(t) for t in trades) if r is not None]
    if not values:
        return None
    return sum(values) / len(values)


def _mistakes(trade: Trade) -> list[Mistake]:
    if trade.review is None:
        return []
    return [m.mistake for m in trade.review.mistakes]


def _grade(trade: Trade) -> Grade | None:
    return trade.review.grade if trade.review else None


def summary(trades: list[Trade], tz: ZoneInfo) -> dict:
    wins = [t for t in trades if _net(t) > 0]
    losses = [t for t in trades if _net(t) <= 0]

    gross_win = sum(_net(t) for t in wins)
    gross_loss = abs(sum(_net(t) for t in losses))

    equity = 0.0
    peak = 0.0
    max_drawdown = 0.0
    curve: list[dict] = []
    for trade in sorted(trades, key=lambda t: t.closed_at or t.opened_at):
        equity += _net(trade)
        peak = max(peak, equity)
        max_drawdown = max(max_drawdown, peak - equity)
        moment = trade.closed_at or trade.opened_at
        curve.append({"d": moment.astimezone(tz).date().isoformat(), "eq": round(equity, 2)})

    return {
        "net": round(sum(_net(t) for t in trades), 2),
        "count": len(trades),
        "win_rate": (len(wins) / len(trades)) if trades else 0.0,
        # Undefined rather than infinite when nothing was lost. A profit
        # factor rendered as "inf" tells a reader less than a blank.
        "profit_factor": (gross_win / gross_loss) if gross_loss else None,
        "expectancy_r": _expectancy(trades),
        "max_drawdown": round(max_drawdown, 2),
        "mistake_cost": round(
            sum(min(0.0, _net(t)) for t in trades if _mistakes(t)), 2
        ),
        "curve": curve,
    }


def matrix(trades: list[Trade]) -> dict:
    """Process against outcome.

    Trades with no grade appear in no quadrant. They have not been
    reviewed, and placing them in "broke the plan" by default would
    turn an unreviewed backlog into an indictment.
    """
    buckets: dict[str, list[Trade]] = {
        "accept": [],
        "repeat": [],
        "fix": [],
        "lucky": [],
    }
    for trade in trades:
        grade = _grade(trade)
        if grade is None:
            continue
        followed = grade in PLAN_GRADES
        made_money = _net(trade) > 0
        if followed and made_money:
            buckets["repeat"].append(trade)
        elif followed:
            buckets["accept"].append(trade)
        elif made_money:
            buckets["lucky"].append(trade)
        else:
            buckets["fix"].append(trade)

    return {
        key: {
            "key": key,
            "count": len(rows),
            "net_pnl": round(sum(_net(t) for t in rows), 2),
        }
        for key, rows in buckets.items()
    }


def mistake_costs(trades: list[Trade]) -> list[dict]:
    totals: dict[Mistake, list[float]] = defaultdict(list)
    for trade in trades:
        for mistake in _mistakes(trade):
            totals[mistake].append(_net(trade))

    rows = [
        {
            "mistake": mistake,
            "count": len(values),
            "net_pnl": round(sum(values), 2),
        }
        for mistake, values in totals.items()
    ]
    rows.sort(key=lambda row: row["net_pnl"])
    return rows


def by_playbook(trades: list[Trade], playbooks: list[Playbook]) -> list[dict]:
    """Average R per playbook, flagged when the recent run lags.

    "Losing its edge" compares the last twenty against the whole
    history. Twenty is few enough to move and many enough not to move on
    one bad afternoon.
    """
    grouped: dict[int | None, list[Trade]] = defaultdict(list)
    names: dict[int | None, str] = {}

    for trade in trades:
        intent = trade.intent
        key = intent.playbook_id if intent else None
        grouped[key].append(trade)
        if intent is not None:
            names[key] = (
                intent.playbook.name
                if intent.playbook
                else (intent.playbook_name_at_seal or "Unknown")
            )

    for playbook in playbooks:
        names.setdefault(playbook.id, playbook.name)
        grouped.setdefault(playbook.id, [])

    rows: list[dict] = []
    for key, rows_for_key in grouped.items():
        if key is None:
            # Trades with no intent. Reported by the trades list, not
            # attributed to a setup that was never claimed.
            continue
        overall = _expectancy(rows_for_key)
        recent_slice = sorted(
            rows_for_key, key=lambda t: t.closed_at or t.opened_at, reverse=True
        )[:20]
        recent = _expectancy(recent_slice)
        rows.append(
            {
                "playbook_id": key,
                "name": names.get(key, "Unknown"),
                "count": len(rows_for_key),
                "expectancy_r": round(overall or 0.0, 2),
                "recent_expectancy_r": round(recent or 0.0, 2),
                "decaying": (
                    overall is not None
                    and recent is not None
                    and len(rows_for_key) >= 5
                    and recent < overall - 0.25
                ),
            }
        )
    rows.sort(key=lambda row: row["expectancy_r"], reverse=True)
    return rows


def by_emotion(trades: list[Trade]) -> list[dict]:
    grouped: dict[Emotion, list[Trade]] = defaultdict(list)
    for trade in trades:
        if trade.intent is not None:
            grouped[trade.intent.emotion].append(trade)

    rows = [
        {
            "emotion": emotion,
            "count": len(rows_for),
            "expectancy_r": round(_expectancy(rows_for) or 0.0, 2),
        }
        for emotion, rows_for in grouped.items()
        # Fewer than three is noise wearing the costume of a finding.
        if len(rows_for) > 2
    ]
    rows.sort(key=lambda row: row["expectancy_r"], reverse=True)
    return rows


def by_hour(trades: list[Trade], tz: ZoneInfo) -> list[dict]:
    """Profit by the hour the position was opened, in the display zone."""
    grouped: dict[int, list[Trade]] = defaultdict(list)
    for trade in trades:
        grouped[trade.opened_at.astimezone(tz).hour].append(trade)

    return [
        {
            "hour": hour,
            "label": f"{hour:02d}:00",
            "net_pnl": round(sum(_net(t) for t in grouped[hour]), 2),
            "count": len(grouped[hour]),
        }
        for hour in sorted(grouped)
    ]


def signal_split(trades: list[Trade]) -> dict:
    """Ideas that came from the feed against ideas taken on the fly.

    A reference being present is what "came from the feed" means. No
    system is named anywhere.
    """
    from_signal = [
        t for t in trades if t.intent is not None and t.intent.external_signal_ref
    ]
    discretionary = [
        t for t in trades if t.intent is not None and not t.intent.external_signal_ref
    ]
    return {
        "from_signal_count": len(from_signal),
        "from_signal_expectancy_r": round(_expectancy(from_signal) or 0.0, 2),
        "from_signal_net": round(sum(_net(t) for t in from_signal), 2),
        "discretionary_count": len(discretionary),
        "discretionary_expectancy_r": round(_expectancy(discretionary) or 0.0, 2),
        "discretionary_net": round(sum(_net(t) for t in discretionary), 2),
    }


def daily(trades: list[Trade], tz: ZoneInfo) -> list[dict]:
    grouped: dict[date, list[Trade]] = defaultdict(list)
    for trade in trades:
        moment = trade.closed_at or trade.opened_at
        grouped[moment.astimezone(tz).date()].append(trade)

    return [
        {
            "day": day,
            "net_pnl": round(sum(_net(t) for t in grouped[day]), 2),
            "trade_count": len(grouped[day]),
        }
        for day in sorted(grouped)
    ]


async def trades_without_intent_on(
    session: AsyncSession, day: date, tz: ZoneInfo
) -> int:
    """How many trades that day were never armed.

    Used to prefill the journal's "trades you hadn't planned", which the
    user can then override. Asking for a number the database already
    knows is how a two-minute form becomes a five-minute one.
    """
    rows = list(
        (
            await session.execute(
                select(Trade).options(selectinload(Trade.intent))
            )
        ).scalars().all()
    )
    return sum(
        1
        for trade in rows
        if (trade.closed_at or trade.opened_at).astimezone(tz).date() == day
        and trade.intent is None
    )
