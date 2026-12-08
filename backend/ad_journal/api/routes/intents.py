"""Intents, and the first of the three layers that seal them.

This module contains layer one: the route refuses any mutation of a
sealed intent with 409, before validation runs and before anything
touches the session. Layers two and three are the ORM listener and the
database triggers, and each catches a case this one cannot -- service
code that never went near a route, and a client that is not this
application at all.

The check happens before body validation deliberately. A sealed intent
answering "422, your `conviction` must be between 1 and 5" would imply
that a well-formed body might have been accepted.
"""

from __future__ import annotations

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from fastapi import Depends, Request, Response
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ad_journal.api.deps import ListParams, get_session, list_params
from ad_journal.api.guard import GuardedRouter
from ad_journal.api.schemas import IntentCreate, IntentOut, IntentUpdate
from ad_journal.config import Settings
from ad_journal.db.enums import IntentAuditAction, IntentStatus
from ad_journal.db.models import AppSettings, Intent, IntentAudit, MarketContext, Playbook
from ad_journal.errors import ApiError, SealedIntentError
from ad_journal.security.dependencies import settings_dependency
from ad_journal.services import ranges

router = GuardedRouter(prefix="/api/intents", tags=["intents"])


async def _get_or_404(session: AsyncSession, intent_id: int) -> Intent:
    intent = await session.get(
        Intent, intent_id, options=[selectinload(Intent.playbook)]
    )
    if intent is None:
        raise ApiError(404, "intent_not_found", "No such intent.")
    return intent


async def _refuse_if_sealed(
    session: AsyncSession, intent: Intent, action: IntentAuditAction
) -> None:
    """409, and an audit row.

    The audit row is what turns "sealed intents cannot be edited" from a
    claim into something with evidence behind it. It records that an
    attempt happened and what kind; never what it tried to write.
    """
    if intent.sealed_at is None:
        return

    session.add(
        IntentAudit(intent_id=intent.id, action=action, http_status=409)
    )
    await session.commit()
    raise SealedIntentError()


async def _validated_update(request: Request) -> IntentUpdate:
    """Read and validate the body by hand, without losing the error handling.

    The body is read here rather than declared as a parameter because
    the seal check has to run first (see the module docstring). Doing
    that by hand also discarded FastAPI's error handling: malformed JSON
    raised `ValueError` and an invalid field raised `ValidationError`,
    both of which fell through to the catch-all as a 500 -- and the
    catch-all logs the exception, so every rejected body was written to
    the log with the submitted values in it.

    The reported detail is field locations and error types only. Never
    the submitted value: this endpoint carries a thesis.

    Enforced by tests/test_api.py::test_a_malformed_intent_body_is_a_client_error
    and ::test_an_invalid_intent_field_is_a_client_error.
    """
    try:
        payload = await request.json()
    except ValueError:
        raise ApiError(400, "invalid_json", "The request body is not valid JSON.")

    try:
        return IntentUpdate.model_validate(payload)
    except ValidationError as problem:
        raise ApiError(
            422,
            "invalid_body",
            "The request body did not validate.",
            extra={
                "fields": sorted(
                    {
                        ".".join(str(part) for part in error["loc"]) or "(body)"
                        for error in problem.errors()
                    }
                )
            },
        )


def _planned_r(entry: float | None, stop: float | None, target: float | None) -> float | None:
    if entry is None or stop is None or target is None:
        return None
    risk = abs(entry - stop)
    if risk == 0:
        return None
    return round(abs(target - entry) / risk, 4)


@router.get("", response_model=list[IntentOut])
async def list_intents(
    status: IntentStatus | None = None,
    params: ListParams = Depends(list_params),
    session: AsyncSession = Depends(get_session),
) -> list[Intent]:
    query = select(Intent).options(selectinload(Intent.playbook))
    if status is not None:
        query = query.where(Intent.status == status)
    query = query.order_by(Intent.created_at.desc()).limit(params.limit).offset(params.offset)
    return list((await session.execute(query)).scalars().all())


def now() -> datetime:
    """The clock. A function so a test can stand at a chosen instant."""
    return datetime.now(UTC)


@router.post("", response_model=IntentOut, status_code=201)
async def create_intent(
    body: IntentCreate,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(settings_dependency),
) -> Intent:
    if body.playbook_id is not None:
        playbook = await session.get(Playbook, body.playbook_id)
        if playbook is None:
            raise ApiError(404, "playbook_not_found", "No such playbook.")
        if playbook.archived_at is not None:
            raise ApiError(
                409, "playbook_archived", "That playbook has been archived."
            )

    moment = now()
    values = body.model_dump()

    # Snapshot the day's context onto the intent, so the sealed record
    # carries the conditions it was formed under without asking for the
    # same two sentences before every trade.
    #
    # "The day" in DISPLAY_TIMEZONE, the day the journal and the trades
    # are grouped by. It was the UTC date, which the form agreed with
    # only because the form read the UTC date too: after midnight in
    # Berlin, both showed and sealed yesterday's context. Moving one
    # without the other would have had the form show one day's context
    # and the intent seal another's.
    #
    # Enforced by tests/test_ranges.py::test_an_intent_seals_the_context_of_the_local_day.
    today = ranges.today_in(ZoneInfo(settings.display_timezone), moment)
    context = await session.get(MarketContext, today)
    regime = context.regime if context else None
    gamma_note = context.gamma_note if context else None

    risk_usd = None
    if body.risk_pct is not None:
        app_settings = await session.get(AppSettings, 1)
        if app_settings and app_settings.account_equity:
            risk_usd = round(
                float(app_settings.account_equity) * body.risk_pct / 100.0, 2
            )

    intent = Intent(
        **values,
        regime=regime,
        gamma_note=gamma_note,
        risk_usd=risk_usd,
        planned_r=_planned_r(body.entry_px, body.stop_px, body.target_px),
        status=IntentStatus.ARMED,
        created_at=moment,
        updated_at=moment,
    )
    session.add(intent)
    await session.commit()
    await session.refresh(intent, ["playbook"])
    return intent


@router.get("/{intent_id}", response_model=IntentOut)
async def get_intent(
    intent_id: int, session: AsyncSession = Depends(get_session)
) -> Intent:
    return await _get_or_404(session, intent_id)


@router.patch("/{intent_id}", response_model=IntentOut)
async def update_intent(
    intent_id: int,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> Intent:
    """Edit an intent that has not been sealed.

    The body is read and validated only after the seal check, so a
    sealed record answers 409 regardless of what was sent. Validating
    first would answer 422 for a malformed body, which implies a
    well-formed one might have worked.
    """
    intent = await _get_or_404(session, intent_id)
    await _refuse_if_sealed(session, intent, IntentAuditAction.UPDATE_REJECTED)

    body = await _validated_update(request)
    changes = body.model_dump(exclude_unset=True)

    if "playbook_id" in changes and changes["playbook_id"] is not None:
        if await session.get(Playbook, changes["playbook_id"]) is None:
            raise ApiError(404, "playbook_not_found", "No such playbook.")

    for field, value in changes.items():
        setattr(intent, field, value)

    intent.planned_r = _planned_r(intent.entry_px, intent.stop_px, intent.target_px)
    intent.updated_at = datetime.now(UTC)

    await session.commit()
    await session.refresh(intent, ["playbook"])
    return intent


@router.delete("/{intent_id}", status_code=204)
async def delete_intent(
    intent_id: int, session: AsyncSession = Depends(get_session)
) -> Response:
    """Withdraw an intent that never filled.

    Permitted precisely because it was never sealed. An intent you armed
    and did not take is not evidence of anything, so there is no reason
    to keep it.
    """
    intent = await _get_or_404(session, intent_id)
    await _refuse_if_sealed(session, intent, IntentAuditAction.DELETE_REJECTED)

    await session.delete(intent)
    await session.commit()
    return Response(status_code=204)


@router.post("/{intent_id}/cancel", response_model=IntentOut)
async def cancel_intent(
    intent_id: int, session: AsyncSession = Depends(get_session)
) -> Intent:
    """Mark an armed intent as withdrawn without deleting it."""
    intent = await _get_or_404(session, intent_id)
    await _refuse_if_sealed(session, intent, IntentAuditAction.UPDATE_REJECTED)

    intent.status = IntentStatus.CANCELLED
    await session.commit()
    await session.refresh(intent, ["playbook"])
    return intent
