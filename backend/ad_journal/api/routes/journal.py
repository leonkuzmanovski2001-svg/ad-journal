"""The daily journal, market context, settings, and the fixed vocabularies."""

from __future__ import annotations

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

from fastapi import Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ad_journal.api.deps import (
    ListParams,
    RangeParams,
    get_session,
    list_params,
    range_params,
)
from ad_journal.api.guard import GuardedRouter
from ad_journal.api.routes import ranges as range_route
from ad_journal.api.schemas import (
    AppSettingsIn,
    AppSettingsOut,
    EnumsOut,
    JournalDayIn,
    JournalDayOut,
    MarketContextIn,
    MarketContextOut,
)
from ad_journal.config import Settings
from ad_journal.db import enums as vocab
from ad_journal.db.models import AppSettings, JournalDay, MarketContext
from ad_journal.errors import ApiError
from ad_journal.security.dependencies import settings_dependency
from ad_journal.services import ranges, stats

router = GuardedRouter(tags=["journal"])


def _zone(settings: Settings) -> ZoneInfo:
    return ZoneInfo(settings.display_timezone)


def _not_in_future(day: date, tz: ZoneInfo) -> None:
    """A day that has not happened cannot be closed out, or opened.

    Today is today in DISPLAY_TIMEZONE, by the same clock the range
    selector reads, so the picker's last day and this refusal agree
    (tests/test_journal_days.py::test_a_future_day_cannot_be_opened_or_written).
    """
    if day > ranges.today_in(tz, range_route.now()):
        raise ApiError(422, "journal_day_in_future", "That day has not happened yet.")


async def _day_out(
    session: AsyncSession,
    day: date,
    row: JournalDay | None,
    tz: ZoneInfo,
    trades: list | None = None,
) -> JournalDayOut:
    # Callers listing several days pass the trades in. Loading them per
    # day turned a nine-row list into six hundred statements: the work
    # is identical every time, and it is the whole table.
    if trades is None:
        trades = await stats.closed_trades(session)
    same_day = [
        t
        for t in trades
        if (t.closed_at or t.opened_at).astimezone(tz).date() == day
    ]
    unplanned = sum(1 for t in same_day if t.intent is None)

    return JournalDayOut(
        journal_date=day,
        adherence=row.adherence if row else None,
        # Prefilled from the data when the day has not been answered, so
        # the form does not ask for a number the database already knows.
        # Still overridable: the count of trades with no intent is a good
        # proxy for "unplanned" and not the same question.
        unplanned_trades=(row.unplanned_trades if row else None),
        sleep_hours=row.sleep_hours if row else None,
        energy=row.energy if row else None,
        physical_labour=row.physical_labour if row else None,
        overtraded=row.overtraded if row else None,
        lesson=row.lesson if row else None,
        net_pnl=round(sum(float(t.net_pnl or 0) for t in same_day), 2),
        trade_count=len(same_day),
        suggested_unplanned_trades=unplanned,
    )


@router.get("/api/journal", response_model=list[JournalDayOut])
async def list_journal_days(
    params: ListParams = Depends(list_params),
    rng: RangeParams = Depends(range_params),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(settings_dependency),
) -> list[JournalDayOut]:
    """Days with a trade or an answer, newest first.

    `since` and `until` select days: a day is listed when its date in
    `DISPLAY_TIMEZONE` lies between the dates the two bounds fall on.
    Its figures are always the whole day's, so a bound at noon does not
    report half a day's profit under that day's date. Enforced by
    tests/test_ranges.py::test_a_journal_row_reports_its_whole_day_under_a_mid_day_bound.
    """
    tz = _zone(settings)
    days_in = ranges.whole_days(rng.since, rng.until, tz)
    trades = await stats.closed_trades(
        session, since=days_in.since, until=days_in.until
    )
    days = {row["day"] for row in stats.daily(trades, tz)}

    query = select(JournalDay)
    if days_in.first is not None:
        query = query.where(JournalDay.journal_date >= days_in.first)
    if days_in.last is not None:
        query = query.where(JournalDay.journal_date <= days_in.last)
    answered = {
        row.journal_date: row
        for row in (await session.execute(query)).scalars().all()
    }
    days |= set(answered)

    ordered = sorted(days, reverse=True)[params.offset : params.offset + params.limit]
    return [
        await _day_out(session, day, answered.get(day), tz, trades)
        for day in ordered
    ]


@router.get("/api/journal/{day}", response_model=JournalDayOut)
async def get_journal_day(
    day: date,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(settings_dependency),
) -> JournalDayOut:
    _not_in_future(day, _zone(settings))
    row = await session.get(JournalDay, day)
    return await _day_out(session, day, row, _zone(settings))


@router.put("/api/journal/{day}", response_model=JournalDayOut)
async def upsert_journal_day(
    day: date,
    body: JournalDayIn,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(settings_dependency),
) -> JournalDayOut:
    _not_in_future(day, _zone(settings))
    row = await session.get(JournalDay, day)
    if row is None:
        row = JournalDay(journal_date=day)
        session.add(row)

    for field, value in body.model_dump().items():
        setattr(row, field, value)

    await session.commit()
    await session.refresh(row)
    return await _day_out(session, day, row, _zone(settings))


# ══════════════════════════════════════════════════════════════════════
#  Market context
# ══════════════════════════════════════════════════════════════════════


@router.get("/api/market-context/{day}", response_model=MarketContextOut)
async def get_market_context(
    day: date, session: AsyncSession = Depends(get_session)
) -> MarketContextOut:
    row = await session.get(MarketContext, day)
    if row is None:
        return MarketContextOut(context_date=day, regime=None, gamma_note=None, note=None)
    return MarketContextOut.model_validate(row)


@router.put("/api/market-context/{day}", response_model=MarketContextOut)
async def upsert_market_context(
    day: date,
    body: MarketContextIn,
    session: AsyncSession = Depends(get_session),
) -> MarketContextOut:
    """Filled once per morning.

    Every intent armed that day snapshots these onto itself, so a sealed
    record carries the conditions it was formed under without asking for
    the same two sentences before every trade. Editing this afterwards
    does not reach back into intents that already snapshotted it -- they
    are sealed.
    """
    row = await session.get(MarketContext, day)
    if row is None:
        row = MarketContext(context_date=day)
        session.add(row)
    for field, value in body.model_dump().items():
        setattr(row, field, value)
    await session.commit()
    await session.refresh(row)
    return MarketContextOut.model_validate(row)


# ══════════════════════════════════════════════════════════════════════
#  Settings
# ══════════════════════════════════════════════════════════════════════


@router.get("/api/settings", response_model=AppSettingsOut)
async def get_app_settings(
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(settings_dependency),
) -> AppSettingsOut:
    row = await session.get(AppSettings, 1)
    return AppSettingsOut(
        account_equity=float(row.account_equity)
        if row and row.account_equity is not None
        else None,
        equity_updated_at=row.equity_updated_at if row else None,
        display_timezone=settings.display_timezone,
    )


@router.put("/api/settings", response_model=AppSettingsOut)
async def update_app_settings(
    body: AppSettingsIn,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(settings_dependency),
) -> AppSettingsOut:
    """Account equity, entered by hand.

    Deliberately not parsed from a broker NAV section: keeping it manual
    keeps the Flex query as narrow as it can be, and the number only
    needs to be roughly right to size a position.
    """
    row = await session.get(AppSettings, 1)
    if row is None:
        row = AppSettings(id=1)
        session.add(row)

    row.account_equity = body.account_equity
    row.equity_updated_at = datetime.now(UTC)

    await session.commit()
    await session.refresh(row)
    return AppSettingsOut(
        account_equity=float(row.account_equity) if row.account_equity is not None else None,
        equity_updated_at=row.equity_updated_at,
        display_timezone=settings.display_timezone,
    )


# ══════════════════════════════════════════════════════════════════════
#  Vocabularies
# ══════════════════════════════════════════════════════════════════════


@router.get("/api/enums", response_model=EnumsOut)
async def get_enums() -> EnumsOut:
    """The fixed vocabularies, served so the interface never hard-codes them.

    A frontend with its own copy of the twelve mistake tags is a
    frontend that disagrees with the database the first time one is
    renamed.
    """
    return EnumsOut(
        mistakes=[m.value for m in vocab.Mistake],
        exit_reasons=[e.value for e in vocab.ExitReason],
        emotions=[e.value for e in vocab.Emotion],
        grades=[g.value for g in vocab.Grade],
        followed_plan=[f.value for f in vocab.FollowedPlan],
        moved_stop=[m.value for m in vocab.MovedStop],
        sizing=[s.value for s in vocab.Sizing],
        directions=[d.value for d in vocab.Direction],
    )
