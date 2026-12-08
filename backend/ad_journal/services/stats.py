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
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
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


def trade_moment():
    """The instant that places a trade on a day: closed, else opened.

    The same rule `daily` and `summary` apply in Python, as SQL, so a
    list filtered by it agrees with the calendar beside it.
    """
    return func.coalesce(Trade.closed_at, Trade.opened_at)


def within(query, column, since: datetime | None, until: datetime | None):
    """Both bounds inclusive, either absent."""
    since = _as_utc(since)
    until = _as_utc(until)
    if since is not None:
        query = query.where(column >= since)
    if until is not None:
        query = query.where(column <= until)
    return query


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


QUADRANTS = ("accept", "repeat", "fix", "lucky")


def quadrant(trade: Trade) -> str | None:
    """Which cell of the process-against-outcome matrix a trade is in.

    One definition, used by the matrix and by the trades list it opens,
    so a quadrant and the trades listed under it cannot disagree
    (tests/test_drilldown.py::test_each_panel_opens_exactly_the_trades_it_counted).
    """
    grade = _grade(trade)
    if grade is None:
        return None
    followed = grade in PLAN_GRADES
    made_money = _net(trade) > 0
    if followed:
        return "repeat" if made_money else "accept"
    return "lucky" if made_money else "fix"


def opened_hour(trade: Trade, tz: ZoneInfo) -> int:
    """The hour, in the display zone, the position was opened."""
    return trade.opened_at.astimezone(tz).hour


def source(trade: Trade) -> str | None:
    """"signal" or "discretionary"; None for a trade with no intent."""
    if trade.intent is None:
        return None
    return "signal" if trade.intent.external_signal_ref else "discretionary"


def local_day(trade: Trade, tz: ZoneInfo) -> date:
    """The day a trade is placed on: when it closed, else when it opened."""
    return (trade.closed_at or trade.opened_at).astimezone(tz).date()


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
        key = quadrant(trade)
        if key is not None:
            buckets[key].append(trade)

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
        grouped[opened_hour(trade, tz)].append(trade)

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
    from_signal = [t for t in trades if source(t) == "signal"]
    discretionary = [t for t in trades if source(t) == "discretionary"]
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
        grouped[local_day(trade, tz)].append(trade)

    return [
        {
            "day": day,
            "net_pnl": round(sum(_net(t) for t in grouped[day]), 2),
            "trade_count": len(grouped[day]),
        }
        for day in sorted(grouped)
    ]


def day_groups(trades: list[Trade], tz: ZoneInfo) -> list[dict]:
    """The trades list's day headers, newest first.

    Over every trade the caller passes -- the whole filtered set, not a
    page of it -- so a day cut by the page still shows its whole day.
    A win is a trade that made money, as in `summary`. R is the sum over
    the day's trades that have one; a trade with no intent has no stop
    and so no R, and `r_count` says how many were summed.
    """
    grouped: dict[date, list[Trade]] = defaultdict(list)
    for trade in trades:
        grouped[local_day(trade, tz)].append(trade)

    rows = []
    for day in sorted(grouped, reverse=True):
        members = grouped[day]
        rs = [r for r in (_r(t) for t in members) if r is not None]
        rows.append(
            {
                "day": day,
                "net_pnl": round(sum(_net(t) for t in members), 2),
                "trade_count": len(members),
                "win_rate": sum(1 for t in members if _net(t) > 0) / len(members),
                "r_total": round(sum(rs), 2) if rs else None,
                "r_count": len(rs),
            }
        )
    return rows


def day_overview(days: list[dict]) -> dict:
    """Best, worst and average day, and how many were green and red.

    The average is over days that traded: a day with nothing closed is
    not a flat day, the same rule the calendar draws by.
    """
    if not days:
        return {"days": 0, "best": None, "worst": None, "average": None,
                "green": 0, "red": 0, "flat": 0}
    best = max(days, key=lambda d: (d["net_pnl"], d["day"]))
    worst = min(days, key=lambda d: (d["net_pnl"], d["day"]))
    return {
        "days": len(days),
        "best": {"day": best["day"], "net_pnl": best["net_pnl"]},
        "worst": {"day": worst["day"], "net_pnl": worst["net_pnl"]},
        "average": round(sum(d["net_pnl"] for d in days) / len(days), 2),
        "green": sum(1 for d in days if d["net_pnl"] > 0),
        "red": sum(1 for d in days if d["net_pnl"] < 0),
        "flat": sum(1 for d in days if d["net_pnl"] == 0),
    }


def month_calendar(
    trades: list[Trade],
    tz: ZoneInfo,
    month: date,
    first: date | None,
    last: date | None,
) -> dict:
    """One month of the P&L calendar, laid out in Monday-first weeks.

    Built from `daily`, so a day here is the day the rest of the
    application puts the trade on. `first` and `last` are the local days
    the range covers (None for unbounded); a day outside them, or
    outside the month, is drawn but carries no figures, and counts in no
    total. Every total is the sum of the days drawn under it:
    tests/test_calendar.py::test_week_and_month_totals_are_the_sum_of_their_days.

    A day with no trades has `net_pnl` None -- "nothing happened" -- and
    never 0, which is a day that traded and broke even.

    Weekends are left out of the drawing unless one in this month holds
    a trade, which a display zone far from the exchange can produce:
    hiding it would hide money the totals include.
    tests/test_calendar.py::test_a_weekend_with_trades_is_shown_rather_than_hidden.
    """
    month = month.replace(day=1)
    following = (month + timedelta(days=32)).replace(day=1)
    return _calendar_block(
        trades, tz, month, following - timedelta(days=1), first, last, kind="month"
    )


def week_calendar(
    trades: list[Trade],
    tz: ZoneInfo,
    day: date,
    first: date | None,
    last: date | None,
) -> dict:
    """The Monday-to-Sunday week containing `day`, by the month's rules.

    What the calendar draws for a Day or a Week range. The week may
    straddle two months; it is one block either way, and every day of
    it counts as "in" the block
    (tests/test_calendar.py::test_a_week_across_two_months_is_one_block).
    """
    monday = day - timedelta(days=day.weekday())
    return _calendar_block(
        trades, tz, monday, monday + timedelta(days=6), first, last, kind="week"
    )


def months_between(first: date, last: date) -> list[date]:
    """The first day of every month from `first`'s to `last`'s, newest first."""
    months = []
    month = last.replace(day=1)
    floor = first.replace(day=1)
    while month >= floor:
        months.append(month)
        month = (month - timedelta(days=1)).replace(day=1)
    return months


def _calendar_block(
    trades: list[Trade],
    tz: ZoneInfo,
    start: date,
    end: date,
    first: date | None,
    last: date | None,
    *,
    kind: str,
) -> dict:
    by_day = {row["day"]: row for row in daily(trades, tz)}

    def total(days: list[dict]) -> dict:
        counted = [d for d in days if d["net_pnl"] is not None]
        return {
            "net_pnl": round(sum(d["net_pnl"] for d in counted), 2),
            "trade_count": sum(d["trade_count"] for d in counted),
        }

    weeks = []
    monday = start - timedelta(days=start.weekday())
    while monday <= end:
        days = []
        for offset in range(7):
            day = monday + timedelta(days=offset)
            in_month = start <= day <= end
            in_range = (first is None or day >= first) and (last is None or day <= last)
            row = by_day.get(day) if in_month and in_range else None
            days.append(
                {
                    "day": day,
                    "in_month": in_month,
                    "in_range": in_range,
                    "net_pnl": row["net_pnl"] if row else None,
                    "trade_count": row["trade_count"] if row else 0,
                }
            )
        weeks.append({"start": monday, "days": days, **total(days)})
        monday += timedelta(days=7)

    drawn = [d for week in weeks for d in week["days"]]
    return {
        "kind": kind,
        "month": start.replace(day=1),
        "start": start,
        "end": end,
        "weeks": weeks,
        "show_weekends": any(
            d["net_pnl"] is not None and d["day"].weekday() >= 5 for d in drawn
        ),
        **total(drawn),
    }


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
