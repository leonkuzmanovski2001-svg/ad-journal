"""What a range selection means, decided in one place.

The interface sends a preset -- or two days, for a custom range -- and
gets back the days, the instants to filter by, and the text to show. It
then hands `since` and `until` to every view unchanged.

The arithmetic lives on the server because the boundaries are local
midnights in `DISPLAY_TIMEZONE`, which is a setting the browser does not
share: a laptop in another zone would otherwise draw a month that starts
at a different instant from the one the day-grouping uses. See
`services.ranges` for the decisions and the tests that hold them.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

from fastapi import Depends
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ad_journal.api.deps import get_session
from ad_journal.api.guard import GuardedRouter
from ad_journal.api.schemas import RangeOut
from ad_journal.config import Settings
from ad_journal.db.models import Trade
from ad_journal.security.dependencies import settings_dependency
from ad_journal.services import ranges

router = GuardedRouter(prefix="/api/range", tags=["range"])


def now() -> datetime:
    """The clock. A function so a test can stand on a chosen day."""
    return datetime.now(UTC)


@router.get("", response_model=RangeOut)
async def resolve_range(
    preset: str = ranges.DEFAULT_PRESET,
    start: date | None = None,
    end: date | None = None,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(settings_dependency),
) -> RangeOut:
    tz = ZoneInfo(settings.display_timezone)

    # Closed trades only, as every statistic is: the first day All time
    # covers is the first day it has a figure for.
    first_close = (
        await session.execute(
            select(func.min(Trade.closed_at)).where(Trade.is_open.is_(False))
        )
    ).scalar_one_or_none()
    first_trade_day = first_close.astimezone(tz).date() if first_close else None

    resolved = ranges.resolve(
        preset,
        tz,
        ranges.today_in(tz, now()),
        start=start,
        end=end,
        first_trade_day=first_trade_day,
    )
    return RangeOut(
        preset=resolved.preset,
        start=resolved.start,
        end=resolved.end,
        since=resolved.since,
        until=resolved.until,
        label=resolved.label,
        today=resolved.today,
        first_trade_day=first_trade_day,
        timezone=settings.display_timezone,
    )
