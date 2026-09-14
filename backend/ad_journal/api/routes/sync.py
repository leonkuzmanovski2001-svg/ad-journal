"""The sync endpoint.

Two credentials, not one. A valid browser session is not on its own
sufficient to trigger a broker fetch: this route is called by a
scheduler holding `SYNC_SECRET` and by nothing else, and the session
guard stays on top of that rather than instead of it. Compared with
`secrets.compare_digest`, because a plain `==` on a secret leaks its
length and prefix to anyone willing to time the responses.

Nothing this endpoint returns or stores can carry a broker message. The
client gets counts and a code from a closed set; the `sync_runs` row has
no column that could hold anything else.
"""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ad_journal.api.deps import get_session
from ad_journal.api.guard import GuardedRouter
from ad_journal.api.schemas import SyncRunOut, SyncStatusOut
from ad_journal.config import Settings
from ad_journal.db.enums import SyncErrorCode, SyncStatus
from ad_journal.db.models import SyncRun
from ad_journal.flex.ingest import (
    expire_stale_intents,
    ingest_executions,
    match_and_seal,
    rebuild_positions,
)
from ad_journal.flex.parser import parse_executions
from ad_journal.security.dependencies import require_sync_secret, settings_dependency

router = GuardedRouter(prefix="/api/sync", tags=["sync"])


@router.get("/status", response_model=SyncStatusOut)
async def sync_status(
    request: Request,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(settings_dependency),
) -> SyncStatusOut:
    last = (
        await session.execute(
            select(SyncRun).order_by(SyncRun.started_at.desc()).limit(1)
        )
    ).scalar_one_or_none()

    client = getattr(request.app.state, "flex_client", None)

    return SyncStatusOut(
        configured=settings.sync_enabled,
        running=bool(client and client.busy),
        last_run_at=last.started_at if last else None,
        last_status=last.status.value if last else None,
        last_error_code=last.error_code.value if last else None,
        last_http_status=last.http_status if last else None,
        executions_new=last.executions_new if last else None,
        intents_sealed=last.intents_sealed if last else None,
    )


@router.post(
    "/flex",
    response_model=SyncRunOut,
    dependencies=[Depends(require_sync_secret)],
)
async def run_sync(
    request: Request,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(settings_dependency),
) -> SyncRunOut:
    client = request.app.state.flex_client

    run = SyncRun(started_at=datetime.now(UTC), status=SyncStatus.IN_PROGRESS)
    session.add(run)
    await session.commit()

    result = await client.fetch()
    run.attempts = result.attempts
    run.http_status = result.http_status

    if not result.ok:
        run.status = (
            SyncStatus.TIMEOUT
            if result.error_code is SyncErrorCode.TIMEOUT
            else SyncStatus.FAILED
        )
        run.error_code = result.error_code
        run.finished_at = datetime.now(UTC)
        await session.commit()
        return SyncRunOut(
            status=run.status.value,
            error_code=run.error_code.value,
            http_status=run.http_status,
            attempts=run.attempts,
            executions_seen=0,
            executions_new=0,
            intents_sealed=0,
            trades_rebuilt=0,
            ambiguous=0,
        )

    parsed, parse_error = parse_executions(result.xml or "")
    if parse_error is not SyncErrorCode.NONE:
        run.status = SyncStatus.FAILED
        run.error_code = parse_error
        run.finished_at = datetime.now(UTC)
        await session.commit()
        return SyncRunOut(
            status=run.status.value,
            error_code=run.error_code.value,
            http_status=run.http_status,
            attempts=run.attempts,
            executions_seen=0,
            executions_new=0,
            intents_sealed=0,
            trades_rebuilt=0,
            ambiguous=0,
        )

    # The ingest pipeline is synchronous SQLAlchemy against the async
    # session's underlying connection, run through `run_sync` so the
    # loop is never blocked by it.
    def pipeline(sync_session):
        created, seen = ingest_executions(sync_session, parsed)
        keys = {(e.account_ref, e.conid) for e in created}
        rebuilt = rebuild_positions(sync_session, keys)
        sealed, ambiguous = match_and_seal(
            sync_session, created, window_minutes=settings.intent_match_window_minutes
        )
        expire_stale_intents(
            sync_session,
            window_minutes=settings.intent_match_window_minutes,
            now=datetime.now(UTC),
        )
        return len(created), seen, rebuilt, sealed, ambiguous

    new_count, seen, rebuilt, sealed, ambiguous = await session.run_sync(pipeline)

    run.status = SyncStatus.OK
    run.error_code = SyncErrorCode.NONE
    run.executions_seen = seen
    run.executions_new = new_count
    run.intents_sealed = sealed
    run.finished_at = datetime.now(UTC)
    await session.commit()

    return SyncRunOut(
        status=run.status.value,
        error_code=run.error_code.value,
        http_status=run.http_status,
        attempts=run.attempts,
        executions_seen=seen,
        executions_new=new_count,
        intents_sealed=sealed,
        trades_rebuilt=rebuilt,
        ambiguous=ambiguous,
    )
