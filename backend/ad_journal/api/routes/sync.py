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

import asyncio
import logging
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import Depends, Request, Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ad_journal.api.deps import get_session
from ad_journal.api.guard import GuardedRouter
from ad_journal.api.routes import ranges as range_route
from ad_journal.api.schemas import (
    ConfirmationOut,
    ExecIdCheckOut,
    FillLineOut,
    HeldReviewLineOut,
    SkippedFillOut,
    SyncRunOut,
    SyncStatusOut,
    TodayRunOut,
    TwsIngestOut,
)
from ad_journal.config import Settings
from ad_journal.db.enums import SyncErrorCode, SyncStatus
from ad_journal.db.models import Execution, HeldReview, SyncRun
from ad_journal.services import autosync, exec_ids
from ad_journal.flex.clock import (
    CLOCK_SKEW_MAX,
    EarlierRequest,
    explain_refusal,
    recover_from_earlier,
    no_fill_postdates_the_statement,
    refusal_code,
    verify_statement_clock,
)
from ad_journal.flex.ingest import (
    PositionInvariantBroken,
    trades_opened_by_a_closing_fill,
    trades_opened_by_an_expiration,
    expire_stale_intents,
    ingest_executions,
    match_and_seal,
    rebuild_positions,
)
from ad_journal.flex.parser import (
    REQUIRED_SECTIONS,
    statement_digest,
    statement_period,
    archive_label,
    field_labels,
    missing_fields,
    parse_executions,
    section_names,
    statement_shape,
)
from ad_journal.flex.provisional import covered_through, ingest_capture, retire_covered
from ad_journal.flex.session import expiration_moment, option_fills_inside_session, parse_session
from ad_journal.security.dependencies import require_sync_secret, settings_dependency

router = GuardedRouter(prefix="/api/sync", tags=["sync"])

# The application logger, which install_redaction filters by name.
log = logging.getLogger("ad_journal")


def _log_outcome(run: SyncRun, earlier: EarlierRequest | None = None) -> None:
    """One line per sync, from the run row and nothing else.

    Every field is a closed-set code or an integer: the same reason the
    row has no column that could hold a message is the reason this line
    has no slot for one.

    Enforced by tests/test_sync_logging.py::test_a_sync_logs_its_outcome.
    """
    elapsed = (run.finished_at - run.started_at).total_seconds() if run.finished_at else None
    log.info(
        "sync finished: status=%s error_code=%s http=%s attempts=%d seen=%d new=%d "
        "sealed=%d unreadable=%s clock_offset_s=%s cached=%s not_ready_polls=%s elapsed_s=%s",
        run.status.value,
        run.error_code.value,
        run.http_status,
        run.attempts or 0,
        run.executions_seen or 0,
        run.executions_new or 0,
        run.intents_sealed or 0,
        run.skipped_unreadable,
        run.statement_clock_offset_seconds,
        run.statement_cached,
        run.statement_not_ready_polls,
        None if elapsed is None else round(elapsed, 1),
    )
    explanation = _explanation(run, earlier)
    if explanation:
        log.warning("sync refused: %s", explanation)


def _explanation(run: SyncRun, earlier: EarlierRequest | None = None) -> str | None:
    return explain_refusal(
        run.error_code,
        run.statement_clock_offset_seconds,
        run.statement_not_ready_polls,
        earlier,
        missing_sections=[
            tag
            for tag in REQUIRED_SECTIONS
            if tag not in section_names(run.statement_sections)
        ],
        fields_missing=field_labels(run.statement_fields_missing),
        unreadable=run.skipped_unreadable,
        opened_by_expiration=(
            run.trades_opened_by_expiration
            if run.trades_opened_by_expiration is not None
            else run.trades_opened_by_closing_fill
        ),
    )


def _response(
    run: SyncRun,
    earlier: EarlierRequest | None,
    *,
    trades_rebuilt: int = 0,
    ambiguous: int = 0,
    provisional: dict | None = None,
) -> SyncRunOut:
    """What a sync reports, from the run row and nothing else."""
    return SyncRunOut(
        status=run.status.value,
        error_code=run.error_code.value,
        http_status=run.http_status,
        attempts=run.attempts or 0,
        executions_seen=run.executions_seen or 0,
        executions_new=run.executions_new or 0,
        intents_sealed=run.intents_sealed or 0,
        trades_rebuilt=trades_rebuilt,
        statement_clock_offset_seconds=run.statement_clock_offset_seconds,
        statement_cached=run.statement_cached,
        statement_sections=(
            section_names(run.statement_sections)
            if run.statement_sections is not None
            else None
        ),
        statement_other_sections=run.statement_other_sections,
        statement_not_ready_polls=run.statement_not_ready_polls,
        skipped_unreadable=run.skipped_unreadable,
        statement_fields_missing=field_labels(run.statement_fields_missing)
        if run.statement_fields_missing is not None
        else None,
        skipped_duplicate_expiration=run.skipped_duplicate_expiration,
        skipped_eae_not_expiration=run.skipped_eae_not_expiration,
        trades_opened_by_expiration=run.trades_opened_by_expiration,
        trades_opened_by_closing_fill=run.trades_opened_by_closing_fill,
        closes_before_window=run.closes_before_window,
        skipped_unsupported_asset=run.skipped_unsupported_asset,
        statement_wait_seconds=run.statement_wait_seconds,
        requested_new_york_minute=run.requested_new_york_minute,
        explanation=_explanation(run, earlier),
        ambiguous=ambiguous,
        provisional_retired=(provisional or {}).get("retired", 0),
        provisional_unconfirmed=(provisional or {}).get("unconfirmed", 0),
        reviews_held=(provisional or {}).get("held_reviews", 0),
        statement_from_date=run.statement_from_date,
        statement_to_date=run.statement_to_date,
    )


def kept_statement_path(path: str, label: str):
    """`data/last_statement.xml` and `Q1` give `data/last_statement.Q1.xml`."""
    from pathlib import Path

    base = Path(path)
    return base.with_name(f"{base.stem}.{label}{base.suffix}")


def _keep_statement(path: str, xml: str, facts: dict) -> None:
    """The last fetched statement of each query, and when it was asked
    for and arrived.

    One per query, filed under the query's name: a run of one query
    never replaces another's, which is how the only copy of the main
    query's statement was once lost to a test of a second one. Each is
    overwritten by the next fetch of its own query, so a parser change
    can be replayed against it without asking IBKR, which generates one
    fresh statement per query per day. It holds what the
    database holds -- trades and the account reference -- and nothing
    the database does not: no token, no query id, no reference code.
    Written beside the database, which is ignored by git; a failure to
    write is logged and does not fail the sync.

    Enforced by tests/test_expirations.py::test_the_last_statement_is_kept_and_replaced.
    """
    import json
    import os
    from pathlib import Path

    target = kept_statement_path(path, archive_label(xml))
    facts = {**facts, "label": archive_label(xml)}
    # The same statement again -- a cached copy, a resume, a recovery --
    # keeps the facts of its first fetch. A later copy's request time
    # would make the kept statement look cached to the one command that
    # replays the bracket from those facts.
    #
    # Enforced by tests/test_kept_ingest.py::test_a_cached_copy_does_not_overwrite_the_first_fetchs_facts.
    if target.exists() and target.read_text(encoding="utf-8") == xml:
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    for name, content in (
        (target, xml),
        (target.with_suffix(".json"), json.dumps(facts, indent=2)),
    ):
        partial = name.with_name(name.name + ".partial")
        partial.write_text(content, encoding="utf-8")
        os.replace(partial, name)


async def _earlier_request(
    session: AsyncSession, run: SyncRun, generated_at, requested_at
) -> EarlierRequest | None:
    """The latest earlier run of ours whose request this statement could
    answer: sent before it was generated, within a day of this one."""
    found = (
        await session.execute(
            select(SyncRun.id, SyncRun.requested_at, SyncRun.status, SyncRun.error_code)
            .where(SyncRun.id != run.id)
            .where(SyncRun.requested_at.is_not(None))
            .where(SyncRun.requested_at <= generated_at + CLOCK_SKEW_MAX)
            .where(SyncRun.requested_at >= requested_at - timedelta(days=1))
            .where(SyncRun.requested_at < requested_at)
            .order_by(SyncRun.requested_at.desc(), SyncRun.id.desc())
            .limit(1)
        )
    ).first()
    if found is None:
        return None
    run_id, requested, status, code = found
    return EarlierRequest(
        run_id=run_id,
        requested_at=requested,
        unanswered=status is SyncStatus.TIMEOUT
        or code in (SyncErrorCode.RATE_LIMITED, SyncErrorCode.BROKER_BUSY),
    )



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
    display = ZoneInfo(settings.display_timezone)
    now = range_route.now()
    today = now.astimezone(display).date()
    # Today's runs, in DISPLAY_TIMEZONE: the rule reads all of them, since
    # a success earlier today counts however later runs ended.
    since = datetime.combine(today, datetime.min.time(), tzinfo=display).astimezone(UTC)
    runs_today = list(
        (
            await session.execute(
                select(SyncRun).where(SyncRun.started_at >= since).order_by(SyncRun.started_at)
            )
        ).scalars()
    )
    rule_runs = [autosync.Run(r.started_at, r.status, r.error_code, r.statement_to_date) for r in runs_today]
    flex, deciding = autosync.flex_decision(autosync.todays(rule_runs, now, display), today)
    decision = autosync.decide(
        configured=settings.sync_enabled,
        running=bool(client and client.busy),
        now=now,
        tz=display,
        flex=flex,
    )

    ran_today = bool(runs_today)
    today_run = None
    if deciding is not None:
        row = runs_today[rule_runs.index(deciding)]
        today_run = TodayRunOut(
            started_at=row.started_at,
            time=row.started_at.astimezone(display).strftime("%H:%M"),
            status=row.status.value,
            error_code=row.error_code.value,
            # A statement arrived when its digest was taken; a run refused
            # before that -- a rejected token, a timeout -- received none.
            statement_received=row.statement_digest is not None,
            explanation=_explanation(row) if row.status is not SyncStatus.OK else None,
            statement_from_date=row.statement_from_date,
            statement_to_date=row.statement_to_date,
        )

    return SyncStatusOut(
        configured=settings.sync_enabled,
        running=bool(client and client.busy),
        last_run_at=last.started_at if last else None,
        last_status=last.status.value if last else None,
        last_error_code=last.error_code.value if last else None,
        last_http_status=last.http_status if last else None,
        executions_new=last.executions_new if last else None,
        intents_sealed=last.intents_sealed if last else None,
        last_skipped_unreadable=last.skipped_unreadable if last else None,
        auto_sync_due=decision.due,
        auto_sync_reason=decision.reason,
        exec_id_check=_exec_id_check(settings),
        flex_ran_today=ran_today,
        today_run=today_run,
        flex_due=flex.due,
        flex_reason=flex.reason,
        last_trading_day=autosync.last_trading_day(today),
        unconfirmed_fills=(
            await session.execute(
                select(func.count()).select_from(Execution).where(Execution.unconfirmed.is_(True))
            )
        ).scalar_one(),
        held_reviews=(
            await session.execute(select(func.count()).select_from(HeldReview))
        ).scalar_one(),
    )


@router.post(
    "/tws",
    response_model=TwsIngestOut,
    dependencies=[Depends(require_sync_secret)],
)
async def ingest_tws(
    request: Request,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(settings_dependency),
) -> TwsIngestOut:
    """The desktop app's TWS capture, into the journal as provisional
    fills (flex.provisional). Called by the launcher after each capture;
    the same two credentials as the Flex sync."""
    if not settings.exec_id_capture_path:
        return TwsIngestOut(status="off")
    client = getattr(request.app.state, "flex_client", None)
    if client is not None and client.busy:
        # The Flex sync is retiring and rebuilding; the next capture
        # brings these again.
        return TwsIngestOut(status="busy")
    fills = exec_ids.capture_fills(exec_ids.read_json(Path(settings.exec_id_capture_path)))
    zone = ZoneInfo(settings.flex_statement_timezone or settings.display_timezone)
    display = ZoneInfo(settings.display_timezone)
    now = datetime.now(UTC)

    def work(sync_session):
        report = ingest_capture(sync_session, fills, zone)
        keys = {(e.account_ref, e.conid) for e in report.created}
        rebuild_positions(sync_session, keys)
        sealed, _ambiguous = match_and_seal(
            sync_session,
            report.created,
            window_minutes=settings.intent_match_window_minutes,
            observed_at=now,
        )
        today = range_route.now().astimezone(display).date()
        provisional_today = sum(
            1
            for (at,) in sync_session.execute(
                select(Execution.executed_at)
                .where(Execution.provisional.is_(True))
                .where(Execution.superseded_at.is_(None))
            )
            if at.astimezone(display).date() == today
        )
        return report, sealed, provisional_today

    report, sealed, provisional_today = await session.run_sync(work)
    await session.commit()
    log.info(
        "tws ingest: new=%d skipped_covered=%d skipped_incomplete=%d sealed=%d",
        len(report.created),
        report.skipped_covered,
        report.skipped_incomplete,
        sealed,
    )
    return TwsIngestOut(
        status="ok",
        new=len(report.created),
        skipped_covered=report.skipped_covered,
        skipped_incomplete=report.skipped_incomplete,
        intents_sealed=sealed,
        provisional_today=provisional_today,
        skipped=[
            SkippedFillOut(reason=skipped.reason, contract=skipped.contract, **_when(skipped.at, display))
            for skipped in report.skipped
        ],
        covered_through=report.covered_through,
    )


def _when(at: datetime | None, display: ZoneInfo) -> dict:
    if at is None:
        return {"day": None, "time": None}
    local = at.astimezone(display)
    return {"day": local.date(), "time": local.strftime("%H:%M:%S")}


def _fill_line(execution: Execution, display: ZoneInfo) -> FillLineOut:
    return FillLineOut(
        contract=execution.symbol,
        side=execution.side.value,
        quantity=float(execution.quantity),
        **_when(execution.executed_at, display),
    )


@router.get("/confirmation", response_model=ConfirmationOut)
async def sync_confirmation(
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(settings_dependency),
) -> ConfirmationOut:
    """The TWS fills against the statements, one line each: those the
    last statement confirmed, those no statement fill matched and the
    reviews held from them, and those still waiting for a statement."""
    display = ZoneInfo(settings.display_timezone)
    zone = ZoneInfo(settings.flex_statement_timezone or settings.display_timezone)

    def work(sync_session):
        def provisional(*where) -> list[Execution]:
            return list(
                sync_session.execute(
                    select(Execution)
                    .where(Execution.provisional.is_(True), *where)
                    .order_by(Execution.executed_at, Execution.id)
                ).scalars()
            )

        last_ok = sync_session.execute(
            select(SyncRun)
            .where(SyncRun.status == SyncStatus.OK)
            .order_by(SyncRun.started_at.desc())
            .limit(1)
        ).scalar_one_or_none()
        confirmed = (
            provisional(
                Execution.confirmed_by_execution_id.is_not(None),
                Execution.superseded_at >= last_ok.started_at,
            )
            if last_ok is not None
            else []
        )
        held = list(sync_session.execute(select(HeldReview).order_by(HeldReview.opened_at)).scalars())
        return ConfirmationOut(
            covered_through=covered_through(sync_session, zone),
            statement_from=last_ok.statement_from_date if last_ok else None,
            statement_to=last_ok.statement_to_date if last_ok else None,
            confirmed=[_fill_line(e, display) for e in confirmed],
            unconfirmed=[_fill_line(e, display) for e in provisional(Execution.unconfirmed.is_(True))],
            held_reviews=[
                HeldReviewLineOut(contract=h.symbol, **_when(h.opened_at, display)) for h in held
            ],
            awaiting=[_fill_line(e, display) for e in provisional(Execution.superseded_at.is_(None))],
        )

    return await session.run_sync(work)


def _exec_id_check(settings: Settings) -> ExecIdCheckOut | None:
    if not (settings.exec_id_capture_path and settings.exec_id_verdict_path):
        return None
    said = exec_ids.describe(
        exec_ids.read_json(Path(settings.exec_id_verdict_path)),
        exec_ids.read_json(Path(settings.exec_id_capture_path)),
    )
    return ExecIdCheckOut(**said) if said else None


@router.post("/exec-ids/seen", status_code=204)
async def exec_id_check_seen(settings: Settings = Depends(settings_dependency)) -> Response:
    """The verdict has been shown once; from now on only its line is."""
    if settings.exec_id_verdict_path:
        exec_ids.mark_seen(Path(settings.exec_id_verdict_path))
    return Response(status_code=204)


async def _compare_exec_ids(session: AsyncSession, settings: Settings, run_id: int | None) -> None:
    """After an Activity sync that succeeded: the execution-ID compare.

    Never fails the sync it follows -- the sync has already committed --
    and logs the class of anything that went wrong, never its message,
    which could carry a path or a value.
    """
    if not (settings.exec_id_capture_path and settings.exec_id_verdict_path):
        return
    try:
        recorded = await exec_ids.after_sync(
            session,
            Path(settings.exec_id_capture_path),
            Path(settings.exec_id_verdict_path),
            ZoneInfo(settings.flex_statement_timezone),
            range_route.now(),
            run_id,
        )
    except Exception as exc:  # noqa: BLE001 -- the sync stands regardless
        log.warning("exec-id compare failed: %s", type(exc).__name__)
        return
    if recorded is not None:
        log.info(
            "exec-id compare: verdict=%s covered=%d same_id=%d by_attributes=%d neither=%d",
            recorded["verdict"],
            recorded["covered"],
            recorded["same_id"],
            recorded["by_attributes"],
            recorded["neither"],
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
    log.info("sync started")
    session.add(run)
    await session.commit()

    earlier: EarlierRequest | None = None
    result = await client.fetch(run_id=run.id)
    run.attempts = result.attempts
    run.requested_at = result.requested_at
    run.resumed_from_run_id = result.resumed_from_run_id
    run.statement_not_ready_polls = result.not_ready_polls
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
        _log_outcome(run, earlier)
        return _response(run, earlier)

    if settings.flex_statement_archive:
        try:
            await asyncio.to_thread(
                _keep_statement,
                settings.flex_statement_archive,
                result.xml or "",
                {
                    "sync_run_id": run.id,
                    "requested_at": result.requested_at.isoformat()
                    if result.requested_at
                    else None,
                    "received_at": result.received_at.isoformat()
                    if result.received_at
                    else None,
                    "not_ready_polls": result.not_ready_polls,
                    "resumed_from_run_id": result.resumed_from_run_id,
                },
            )
        except OSError:
            # The class only: an OSError's text carries the path.
            log.warning("could not keep the fetched statement")

    run_id = run.id
    out = await process_statement(session, settings, run, result)
    if out.status == SyncStatus.OK.value:
        await _compare_exec_ids(session, settings, run_id)
    return out


async def process_statement(
    session: AsyncSession,
    settings: Settings,
    run: SyncRun,
    result,
) -> SyncRunOut:
    """Every check, and the ingest, for a statement in hand.

    One function for both ways a statement arrives -- fetched by a live
    sync, or replayed from a kept statement by
    ad_journal.tools.ingest_kept_statement -- so the two cannot differ.
    `result` carries the statement and the request and arrival times the
    clock bracket is measured from: our clock at fetch, either way.
    """
    earlier: EarlierRequest | None = None
    run.statement_digest = statement_digest(result.xml or "")

    # Before a single row is read: is the statement's clock the one
    # FLEX_STATEMENT_TIMEZONE says it is? If not, every timestamp in it
    # is wrong by the same amount and nothing is ingested.
    zone = ZoneInfo(settings.flex_statement_timezone)
    clock = verify_statement_clock(
        result.xml or "", zone, result.requested_at, result.received_at
    )
    run.statement_clock_offset_seconds = clock.offset_seconds
    if clock.predates_request:
        earlier = await _earlier_request(
            session, run, clock.generated_at, result.requested_at
        )
    if clock.predates_request is not None:
        run.statement_cached = (
            refusal_code(clock, result.not_ready_polls, earlier)
            is SyncErrorCode.STATEMENT_CACHED
        )

    # A statement an earlier run of ours asked for and never received,
    # collected by this run's new request after the in-memory resume was
    # lost. Accepted within RECOVERY_WINDOW of that run's request, with
    # the bracket measured from it; recorded as answering that run.
    checked = clock
    if not clock.ok and clock.predates_request:
        recovered = recover_from_earlier(
            result.xml or "", zone, earlier, result.received_at
        )
        if recovered is not None:
            checked = recovered
            run.resumed_from_run_id = earlier.run_id
            log.info(
                "flex statement recovered: generated after sync run %s's request, "
                "which never received it",
                earlier.run_id,
            )

    session_hours = parse_session(settings.flex_option_session)
    tolerance = timedelta(minutes=settings.flex_option_session_tolerance_minutes)
    skipped: Counter = Counter()
    parsed, parse_error = parse_executions(
        result.xml or "", zone, expiration_moment(session_hours, tolerance), skipped
    )
    run.skipped_unreadable = skipped["unreadable"]
    run.skipped_duplicate_expiration = skipped["duplicate_expiration"]
    run.skipped_eae_not_expiration = skipped["eae_not_expiration"]
    run.skipped_unsupported_asset = skipped["unsupported_asset"]
    # How long a statement generated for our request took, and when in
    # the New York day we asked. Not for a cached copy, which says
    # nothing about generation.
    if clock.predates_request is False and result.requested_at and result.received_at:
        run.statement_wait_seconds = round(
            (result.received_at - result.requested_at).total_seconds()
        )
        asked = result.requested_at.astimezone(ZoneInfo("America/New_York"))
        run.requested_new_york_minute = asked.hour * 60 + asked.minute
    if parse_error is SyncErrorCode.NONE and not checked.ok:
        parse_error = refusal_code(clock, result.not_ready_polls, earlier)

    # The query's shape. Recorded whatever else happens, so a later
    # reader can see it change; refused when a section this application
    # reads is absent, because the alternative is a successful sync of
    # nothing, every time.
    shape = statement_shape(result.xml or "")
    if shape is not None:
        run.statement_sections = shape.mask
        run.statement_other_sections = shape.other
    if parse_error is SyncErrorCode.NONE and (shape is None or shape.missing):
        parse_error = SyncErrorCode.STATEMENT_SECTIONS_MISSING
    # The sections are there; are the fields? Recorded either way.
    run.statement_fields_missing = missing_fields(result.xml or "")
    if parse_error is SyncErrorCode.NONE and run.statement_fields_missing:
        parse_error = SyncErrorCode.STATEMENT_FIELDS_MISSING
    # The backstop, which no list of fields can drift away from: rows
    # present and none readable is a misconfigured query, never a quiet
    # day. Partly unreadable stays a count on the run.
    #
    # Enforced by tests/test_statement_fields.py::test_rows_with_none_readable_are_refused.
    if parse_error is SyncErrorCode.NONE and skipped["unreadable"] and not parsed:
        parse_error = SyncErrorCode.STATEMENT_UNREADABLE
    if parse_error is SyncErrorCode.NONE and not no_fill_postdates_the_statement(
        parsed, checked.generated_at
    ):
        parse_error = SyncErrorCode.STATEMENT_CLOCK_UNVERIFIED
    # The same zone, checked a way a cached statement cannot defeat.
    # See ad_journal.flex.session for what it assumes about the account.
    if parse_error is SyncErrorCode.NONE and not option_fills_inside_session(
        parsed, session_hours, tolerance
    ):
        parse_error = SyncErrorCode.FILL_OUTSIDE_SESSION
    if parse_error is not SyncErrorCode.NONE:
        run.status = SyncStatus.FAILED
        run.error_code = parse_error
        run.finished_at = datetime.now(UTC)
        await session.commit()
        _log_outcome(run, earlier)
        return _response(run, earlier)

    # The ingest pipeline is synchronous SQLAlchemy against the async
    # session's underlying connection, run through `run_sync` so the
    # loop is never blocked by it.
    # The days this statement is the record of. Its fromDate and toDate;
    # failing those, the days its fills fall on.
    period = statement_period(result.xml or "")
    if period is None and parsed:
        fill_days = sorted(p.executed_at.astimezone(zone).date() for p in parsed)
        period = (fill_days[0], fill_days[-1])
    if period is not None:
        run.statement_from_date, run.statement_to_date = period
    by_id = _exec_ids_are_the_same(settings)
    provisional_report: dict = {}

    def pipeline(sync_session):
        created, seen = ingest_executions(sync_session, parsed, run_id)
        keys = {(e.account_ref, e.conid) for e in created}
        # The provisional fills on these days give way to the statement's,
        # carrying what was done on them across.
        carry: dict[int, int] = {}
        if period is not None:
            retired = retire_covered(
                sync_session, period[0], period[1], zone, by_id=by_id, now=datetime.now(UTC)
            )
            keys |= retired.keys
            carry = retired.carry
            provisional_report.update(retired=retired.retired, unconfirmed=retired.unconfirmed)
        rebuilt = rebuild_positions(sync_session, keys, carry, provisional_report)
        # The invariant, checked over every trade, not only the rebuilt:
        # an expiration never opens a position. Raising rolls the whole
        # ingest back.
        opened = trades_opened_by_an_expiration(sync_session)
        if opened:
            raise PositionInvariantBroken(SyncErrorCode.EXPIRATION_OPENS_POSITION, opened)
        opened = trades_opened_by_a_closing_fill(sync_session)
        if opened:
            raise PositionInvariantBroken(SyncErrorCode.CLOSING_FILL_OPENS_POSITION, opened)
        closed_before = sum(1 for e in created if e.closes_before_window)
        sealed, ambiguous = match_and_seal(
            sync_session,
            created,
            window_minutes=settings.intent_match_window_minutes,
            observed_at=result.received_at,
        )
        expire_stale_intents(
            sync_session,
            window_minutes=settings.intent_match_window_minutes,
            now=datetime.now(UTC),
        )
        return len(created), seen, rebuilt, sealed, ambiguous, closed_before

    run_id = run.id
    # What this run has recorded so far, to put back after a rollback,
    # which expires the row.
    recorded = {
        column: getattr(run, column)
        for column in (
            "attempts",
            "http_status",
            "requested_at",
            "resumed_from_run_id",
            "statement_clock_offset_seconds",
            "statement_cached",
            "statement_not_ready_polls",
            "statement_sections",
            "statement_other_sections",
            "skipped_unreadable",
            "skipped_duplicate_expiration",
            "skipped_eae_not_expiration",
            "skipped_unsupported_asset",
            "statement_wait_seconds",
            "requested_new_york_minute",
            "statement_from_date",
            "statement_to_date",
        )
    }
    try:
        new_count, seen, rebuilt, sealed, ambiguous, closed_before = await session.run_sync(
            pipeline
        )
    except PositionInvariantBroken as violation:
        await session.rollback()
        await session.refresh(run)
        for column, value in recorded.items():
            setattr(run, column, value)
        run.status = SyncStatus.FAILED
        run.error_code = violation.code
        if violation.code is SyncErrorCode.EXPIRATION_OPENS_POSITION:
            run.trades_opened_by_expiration = violation.count
        else:
            run.trades_opened_by_closing_fill = violation.count
        run.finished_at = datetime.now(UTC)
        await session.commit()
        _log_outcome(run, earlier)
        return _response(run, earlier)

    run.status = SyncStatus.OK
    run.error_code = SyncErrorCode.NONE
    run.closes_before_window = closed_before
    run.executions_seen = seen
    run.executions_new = new_count
    run.intents_sealed = sealed
    run.finished_at = datetime.now(UTC)
    await session.commit()

    _log_outcome(run, earlier)

    if provisional_report.get("retired"):
        log.info(
            "provisional fills retired: retired=%d unconfirmed=%d reviews_held=%d by_id=%s",
            provisional_report.get("retired", 0),
            provisional_report.get("unconfirmed", 0),
            provisional_report.get("held_reviews", 0),
            by_id,
        )
    return _response(
        run, earlier, trades_rebuilt=rebuilt, ambiguous=ambiguous, provisional=provisional_report
    )


def _exec_ids_are_the_same(settings: Settings) -> bool:
    """Whether provisional work is carried over by execution ID: only
    when the exec-ID check recorded a final SAME."""
    if not settings.exec_id_verdict_path:
        return False
    verdict = exec_ids.read_json(Path(settings.exec_id_verdict_path))
    return exec_ids.is_final(verdict) and verdict.get("verdict") == exec_ids.SAME
