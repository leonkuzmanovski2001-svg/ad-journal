"""Statistics endpoints.

Thin. Every computation lives in `services.stats`, so it can be tested
without an HTTP client and so the same numbers cannot drift between two
endpoints that happen to compute the same thing differently.
"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi import Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ad_journal.api.deps import get_session
from ad_journal.api.guard import GuardedRouter
from ad_journal.api.schemas import (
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
from ad_journal.security.dependencies import settings_dependency
from ad_journal.services import stats

router = GuardedRouter(prefix="/api/stats", tags=["stats"])


def _zone(settings: Settings) -> ZoneInfo:
    return ZoneInfo(settings.display_timezone)


@router.get("/summary", response_model=SummaryOut)
async def summary(
    since: datetime | None = None,
    until: datetime | None = None,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(settings_dependency),
) -> SummaryOut:
    trades = await stats.closed_trades(session, since=since, until=until)
    return SummaryOut(**stats.summary(trades, _zone(settings)))


@router.get("/matrix", response_model=MatrixOut)
async def matrix(
    since: datetime | None = None,
    until: datetime | None = None,
    session: AsyncSession = Depends(get_session),
) -> MatrixOut:
    trades = await stats.closed_trades(session, since=since, until=until)
    return MatrixOut(**stats.matrix(trades))


@router.get("/daily", response_model=list[DailyPnl])
async def daily(
    since: datetime | None = None,
    until: datetime | None = None,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(settings_dependency),
) -> list[DailyPnl]:
    trades = await stats.closed_trades(session, since=since, until=until)
    return [DailyPnl(**row) for row in stats.daily(trades, _zone(settings))]


@router.get("/mistake-cost", response_model=list[MistakeCost])
async def mistake_cost(
    session: AsyncSession = Depends(get_session),
) -> list[MistakeCost]:
    trades = await stats.closed_trades(session)
    return [MistakeCost(**row) for row in stats.mistake_costs(trades)]


@router.get("/by-playbook", response_model=list[PlaybookPerformance])
async def by_playbook(
    session: AsyncSession = Depends(get_session),
) -> list[PlaybookPerformance]:
    trades = await stats.closed_trades(session)
    playbooks = list((await session.execute(select(Playbook))).scalars().all())
    return [PlaybookPerformance(**row) for row in stats.by_playbook(trades, playbooks)]


@router.get("/by-emotion", response_model=list[EmotionPerformance])
async def by_emotion(
    session: AsyncSession = Depends(get_session),
) -> list[EmotionPerformance]:
    trades = await stats.closed_trades(session)
    return [EmotionPerformance(**row) for row in stats.by_emotion(trades)]


@router.get("/by-hour", response_model=list[HourBucket])
async def by_hour(
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(settings_dependency),
) -> list[HourBucket]:
    trades = await stats.closed_trades(session)
    return [HourBucket(**row) for row in stats.by_hour(trades, _zone(settings))]


@router.get("/signal-split", response_model=SignalSplit)
async def signal_split(
    session: AsyncSession = Depends(get_session),
) -> SignalSplit:
    trades = await stats.closed_trades(session)
    return SignalSplit(**stats.signal_split(trades))
