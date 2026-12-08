"""Statistics endpoints.

Thin. Every computation lives in `services.stats`, so it can be tested
without an HTTP client and so the same numbers cannot drift between two
endpoints that happen to compute the same thing differently.

Every endpoint here takes `since` and `until`, through one dependency.
The Insights panels used to ignore them, so a range selector would have
filtered the desk and left Insights describing all time beneath the
same label. Enforced by tests/test_ranges.py::test_every_ranged_endpoint_applies_the_range.
"""

from __future__ import annotations

import re
from datetime import date
from zoneinfo import ZoneInfo

from fastapi import Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ad_journal.api.deps import RangeParams, get_session, range_params
from ad_journal.api.guard import GuardedRouter
from ad_journal.api.schemas import (
    CalendarMonth,
    CalendarMonths,
    DailyPnl,
    EmotionPerformance,
    HourBucket,
    MatrixOut,
    MistakeCost,
    PlaybookPerformance,
    SignalSplit,
    SummaryOut,
)
from ad_journal.config import Settings
from ad_journal.db.models import Playbook
from ad_journal.errors import ApiError
from ad_journal.security.dependencies import settings_dependency
from ad_journal.services import ranges, stats

router = GuardedRouter(prefix="/api/stats", tags=["stats"])


def _zone(settings: Settings) -> ZoneInfo:
    return ZoneInfo(settings.display_timezone)


@router.get("/summary", response_model=SummaryOut)
async def summary(
    rng: RangeParams = Depends(range_params),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(settings_dependency),
) -> SummaryOut:
    trades = await stats.closed_trades(session, since=rng.since, until=rng.until)
    return SummaryOut(**stats.summary(trades, _zone(settings)))


@router.get("/matrix", response_model=MatrixOut)
async def matrix(
    rng: RangeParams = Depends(range_params),
    session: AsyncSession = Depends(get_session),
) -> MatrixOut:
    trades = await stats.closed_trades(session, since=rng.since, until=rng.until)
    return MatrixOut(**stats.matrix(trades))


@router.get("/daily", response_model=list[DailyPnl])
async def daily(
    rng: RangeParams = Depends(range_params),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(settings_dependency),
) -> list[DailyPnl]:
    trades = await stats.closed_trades(session, since=rng.since, until=rng.until)
    return [DailyPnl(**row) for row in stats.daily(trades, _zone(settings))]


@router.get("/calendar", response_model=CalendarMonth)
async def calendar(
    month: str | None = None,
    week: date | None = None,
    rng: RangeParams = Depends(range_params),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(settings_dependency),
) -> CalendarMonth:
    """One block of the P&L calendar: `month` as YYYY-MM, or the week
    containing `week`, a day. Exactly one of the two.

    Days within the range carry their whole day's figures, the way the
    journal's do, so a bound in the middle of a day selects that day
    rather than half of it.
    """
    if (month is None) == (week is None):
        raise ApiError(422, "invalid_calendar", "Give exactly one of month or week.")
    if week is not None and week > date(9999, 12, 24):
        # The arithmetic steps back to a Monday and on to a Sunday.
        raise ApiError(422, "invalid_week", "week is outside the calendar.")

    tz = _zone(settings)
    days_in = ranges.whole_days(rng.since, rng.until, tz)
    trades = await stats.closed_trades(session, since=days_in.since, until=days_in.until)
    if week is not None:
        return CalendarMonth(
            **stats.week_calendar(trades, tz, week, days_in.first, days_in.last)
        )
    return CalendarMonth(
        **stats.month_calendar(trades, tz, _month(month), days_in.first, days_in.last)
    )


# What one request may lay out. Fifty years of months is more than any
# account in this journal has, and a bound keeps a typo from asking for
# ten thousand.
MAX_MONTHS = 600


@router.get("/calendar/months", response_model=CalendarMonths)
async def calendar_months(
    first: str,
    last: str,
    rng: RangeParams = Depends(range_params),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(settings_dependency),
) -> CalendarMonths:
    """Every month from `first` to `last` (YYYY-MM), newest first.

    What the calendar draws for a Quarter, a Year or All time: one query
    for the trades, one block per month, each by the rules of
    `/calendar?month=`.
    """
    start, end = _month(first), _month(last)
    if start > end:
        raise ApiError(422, "invalid_month", "first must not be after last.")
    months = stats.months_between(start, end)
    if len(months) > MAX_MONTHS:
        raise ApiError(422, "too_many_months", f"At most {MAX_MONTHS} months at once.")

    tz = _zone(settings)
    days_in = ranges.whole_days(rng.since, rng.until, tz)
    trades = await stats.closed_trades(session, since=days_in.since, until=days_in.until)
    return CalendarMonths(
        months=[
            CalendarMonth(
                **stats.month_calendar(trades, tz, month, days_in.first, days_in.last)
            )
            for month in months
        ]
    )


_MONTH = re.compile(r"(\d{4})-(\d{2})")


def _month(text: str) -> date:
    match = _MONTH.fullmatch(text)
    # Year 9999 is refused because its December's last week runs past
    # the last date a `date` holds, and year 0 is not a year at all:
    # both reached the arithmetic as a 500 before.
    if match is None or not 1 <= int(match[2]) <= 12 or not 1 <= int(match[1]) <= 9998:
        raise ApiError(422, "invalid_month", "month must be YYYY-MM.")
    return date(int(match[1]), int(match[2]), 1)


@router.get("/mistake-cost", response_model=list[MistakeCost])
async def mistake_cost(
    rng: RangeParams = Depends(range_params),
    session: AsyncSession = Depends(get_session),
) -> list[MistakeCost]:
    trades = await stats.closed_trades(session, since=rng.since, until=rng.until)
    return [MistakeCost(**row) for row in stats.mistake_costs(trades)]


@router.get("/by-playbook", response_model=list[PlaybookPerformance])
async def by_playbook(
    rng: RangeParams = Depends(range_params),
    session: AsyncSession = Depends(get_session),
) -> list[PlaybookPerformance]:
    trades = await stats.closed_trades(session, since=rng.since, until=rng.until)
    playbooks = list((await session.execute(select(Playbook))).scalars().all())
    return [PlaybookPerformance(**row) for row in stats.by_playbook(trades, playbooks)]


@router.get("/by-emotion", response_model=list[EmotionPerformance])
async def by_emotion(
    rng: RangeParams = Depends(range_params),
    session: AsyncSession = Depends(get_session),
) -> list[EmotionPerformance]:
    trades = await stats.closed_trades(session, since=rng.since, until=rng.until)
    return [EmotionPerformance(**row) for row in stats.by_emotion(trades)]


@router.get("/by-hour", response_model=list[HourBucket])
async def by_hour(
    rng: RangeParams = Depends(range_params),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(settings_dependency),
) -> list[HourBucket]:
    trades = await stats.closed_trades(session, since=rng.since, until=rng.until)
    return [HourBucket(**row) for row in stats.by_hour(trades, _zone(settings))]


@router.get("/signal-split", response_model=SignalSplit)
async def signal_split(
    rng: RangeParams = Depends(range_params),
    session: AsyncSession = Depends(get_session),
) -> SignalSplit:
    trades = await stats.closed_trades(session, since=rng.since, until=rng.until)
    return SignalSplit(**stats.signal_split(trades))
