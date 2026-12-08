"""Trades, the trade drawer, and reviews."""

from __future__ import annotations

from zoneinfo import ZoneInfo

from fastapi import Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ad_journal.api.deps import (
    ListParams,
    RangeParams,
    get_session,
    list_params,
    range_params,
)
from ad_journal.api.guard import GuardedRouter
from ad_journal.api.schemas import (
    ReviewIn,
    ReviewOut,
    DayOverview,
    TradeDay,
    TradeDetail,
    TradeList,
    TradeListAggregate,
    TradeOut,
    TradeRow,
)
from ad_journal.config import Settings
from ad_journal.db.enums import Emotion, Grade, Mistake
from ad_journal.db.models import Execution, Intent, Review, ReviewMistake, Trade
from ad_journal.errors import ApiError
from ad_journal.security.dependencies import settings_dependency
from ad_journal.services import stats

router = GuardedRouter(prefix="/api/trades", tags=["trades"])


def _review_out(review: Review | None, trade_id: int) -> ReviewOut | None:
    if review is None:
        return None
    return ReviewOut(
        trade_id=trade_id,
        followed_plan=review.followed_plan,
        exit_reason=review.exit_reason,
        moved_stop=review.moved_stop,
        sizing=review.sizing,
        grade=review.grade,
        lesson=review.lesson,
        mfe_r=float(review.mfe_r) if review.mfe_r is not None else None,
        mae_r=float(review.mae_r) if review.mae_r is not None else None,
        mistakes=[m.mistake for m in review.mistakes],
    )


@router.get("", response_model=TradeList)
async def list_trades(
    playbook_id: int | None = None,
    grade: Grade | None = None,
    result: str | None = None,
    mistake: Mistake | None = None,
    needs_attention: bool | None = None,
    include_open: bool = False,
    quadrant: str | None = None,
    hour: int | None = Query(None, ge=0, le=23),
    emotion: Emotion | None = None,
    source: str | None = None,
    params: ListParams = Depends(list_params),
    rng: RangeParams = Depends(range_params),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(settings_dependency),
) -> TradeList:
    """Filtered trades, with an aggregate over the whole filtered set.

    The aggregate is computed over everything the filter selects, not
    over the returned page. A footer reading "12 trades, $400" while the
    filter selects 300 is worse than no footer.

    `since` and `until` select on the moment a trade is placed on a day
    everywhere else -- when it closed, or when it opened if it has not --
    so a trade listed under a range is a trade the calendar and the
    totals count under the same range. Enforced by
    tests/test_ranges.py::test_every_ranged_endpoint_applies_the_range.
    """
    if result not in (None, "winners", "losers"):
        raise ApiError(
            422, "invalid_result_filter", "result must be 'winners' or 'losers'."
        )
    if quadrant not in (None, *stats.QUADRANTS):
        raise ApiError(
            422,
            "invalid_quadrant",
            "quadrant must be one of: " + ", ".join(stats.QUADRANTS),
        )
    if source not in (None, "signal", "discretionary"):
        raise ApiError(
            422, "invalid_source", "source must be 'signal' or 'discretionary'."
        )
    tz = ZoneInfo(settings.display_timezone)

    query = select(Trade).options(
        selectinload(Trade.review).selectinload(Review.mistakes),
        selectinload(Trade.intent).selectinload(Intent.playbook),
    )
    if not include_open:
        query = query.where(Trade.is_open.is_(False))
    if needs_attention is not None:
        query = query.where(Trade.needs_attention.is_(needs_attention))
    query = stats.within(query, stats.trade_moment(), rng.since, rng.until)

    all_trades = list((await session.execute(query)).scalars().all())

    # Filters that depend on the review or the intent are applied in
    # Python rather than as joins. The data set is one person's trading
    # history, and a correct filter that is easy to read beats a clever
    # one that is not.
    def keep(trade: Trade) -> bool:
        if playbook_id is not None:
            intent = trade.intent
            if intent is None or intent.playbook_id != playbook_id:
                return False
        if grade is not None:
            if trade.review is None or trade.review.grade is not grade:
                return False
        if mistake is not None:
            if trade.review is None or mistake not in {
                m.mistake for m in trade.review.mistakes
            }:
                return False
        if result == "winners" and float(trade.net_pnl or 0) <= 0:
            return False
        if result == "losers" and float(trade.net_pnl or 0) > 0:
            return False
        # The panels' own definitions, from `services.stats`, so the
        # trades a panel opens are the trades it counted
        # (tests/test_drilldown.py::test_each_panel_opens_exactly_the_trades_it_counted).
        if quadrant is not None and stats.quadrant(trade) != quadrant:
            return False
        if hour is not None and stats.opened_hour(trade, tz) != hour:
            return False
        if emotion is not None and (trade.intent is None or trade.intent.emotion is not emotion):
            return False
        if source is not None and stats.source(trade) != source:
            return False
        return True

    filtered = [t for t in all_trades if keep(t)]
    filtered.sort(key=lambda t: t.closed_at or t.opened_at, reverse=True)

    page = filtered[params.offset : params.offset + params.limit]

    rows: list[TradeRow] = []
    for trade in page:
        review = trade.review
        intent = trade.intent
        playbook = intent.playbook if intent else None
        rows.append(
            TradeRow(
                **TradeOut.model_validate(trade).model_dump(),
                grade=review.grade if review else None,
                followed_plan=review.followed_plan if review else None,
                mistakes=[m.mistake for m in review.mistakes] if review else [],
                # The snapshot, not a live lookup: renaming a playbook
                # must not rewrite what a sealed record says.
                playbook_name=(
                    intent.playbook_name_at_seal
                    or (playbook.name if playbook else None)
                )
                if intent
                else None,
                playbook_hue_index=playbook.hue_index if playbook else None,
                has_intent=intent is not None,
                day=stats.local_day(trade, tz),
            )
        )

    days = stats.day_groups(filtered, tz)

    return TradeList(
        items=rows,
        total=len(filtered),
        limit=params.limit,
        offset=params.offset,
        aggregate=TradeListAggregate(
            count=len(filtered),
            net_pnl=round(sum(float(t.net_pnl or 0) for t in filtered), 2),
            expectancy_r=stats._expectancy(filtered),
        ),
        days=[TradeDay(**row) for row in days],
        overview=DayOverview(**stats.day_overview(days)),
    )


@router.get("/{trade_id}", response_model=TradeDetail)
async def get_trade(
    trade_id: int, session: AsyncSession = Depends(get_session)
) -> TradeDetail:
    trade = await session.get(
        Trade,
        trade_id,
        options=[
            selectinload(Trade.review).selectinload(Review.mistakes),
            selectinload(Trade.intent).selectinload(Intent.playbook),
            selectinload(Trade.executions),
        ],
    )
    if trade is None:
        raise ApiError(404, "trade_not_found", "No such trade.")

    executions = sorted(trade.executions, key=lambda e: e.executed_at)

    return TradeDetail(
        trade=trade,
        intent=trade.intent,
        review=_review_out(trade.review, trade.id),
        executions=executions,
    )


@router.put("/{trade_id}/review", response_model=ReviewOut)
async def upsert_review(
    trade_id: int,
    body: ReviewIn,
    session: AsyncSession = Depends(get_session),
) -> ReviewOut:
    """Write or rewrite the review.

    Editable forever, on purpose. The asymmetry with intents is the
    whole design: a claim you can revise once you know the outcome is
    not evidence, but a conclusion is supposed to change as you learn
    more.
    """
    trade = await session.get(
        Trade, trade_id, options=[selectinload(Trade.review).selectinload(Review.mistakes)]
    )
    if trade is None:
        raise ApiError(404, "trade_not_found", "No such trade.")

    review = trade.review
    if review is None:
        review = Review(trade_id=trade_id)
        # The collection is set explicitly rather than left unloaded.
        # A freshly constructed object has no loaded `mistakes`, and
        # reading one inside an async session triggers a lazy load with
        # no greenlet to run it -- so writing the first review of a
        # trade raised MissingGreenlet and answered 500. This endpoint
        # had no tests at all; the first one it was given found it.
        #
        # Enforced by tests/test_api.py::test_a_review_round_trips.
        review.mistakes = []
        session.add(review)

    review.followed_plan = body.followed_plan
    review.exit_reason = body.exit_reason
    review.moved_stop = body.moved_stop
    review.sizing = body.sizing
    review.grade = body.grade
    review.lesson = body.lesson
    review.mfe_r = body.mfe_r
    review.mae_r = body.mae_r

    await session.flush()

    existing = {m.mistake for m in review.mistakes}
    wanted = set(body.mistakes)
    for mistake in existing - wanted:
        for row in list(review.mistakes):
            if row.mistake is mistake:
                review.mistakes.remove(row)
    for mistake in wanted - existing:
        review.mistakes.append(ReviewMistake(mistake=mistake))

    await session.commit()
    await session.refresh(review, ["mistakes"])
    return _review_out(review, trade_id)
