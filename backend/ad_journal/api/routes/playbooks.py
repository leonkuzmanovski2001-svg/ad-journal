"""Playbooks.

Ships empty. There is no seed anywhere in this application, and a new
install shows an empty state inviting the first one.

Deletion is a soft archive whenever a sealed intent refers to the
playbook. Hard-deleting would either orphan a sealed record or cascade
into rewriting one, and a sealed record that changes because something
else was deleted is not sealed.
"""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import Depends, Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ad_journal.api.deps import ListParams, get_session, list_params
from ad_journal.api.guard import GuardedRouter
from ad_journal.api.schemas import PlaybookCreate, PlaybookOut, PlaybookUpdate
from ad_journal.db import sanitise
from ad_journal.db.models import Intent, Playbook
from ad_journal.errors import ApiError

router = GuardedRouter(prefix="/api/playbooks", tags=["playbooks"])


async def _get_or_404(session: AsyncSession, playbook_id: int) -> Playbook:
    playbook = await session.get(Playbook, playbook_id)
    if playbook is None:
        raise ApiError(404, "playbook_not_found", "No such playbook.")
    return playbook


@router.get("", response_model=list[PlaybookOut])
async def list_playbooks(
    include_archived: bool = False,
    params: ListParams = Depends(list_params),
    session: AsyncSession = Depends(get_session),
) -> list[Playbook]:
    query = select(Playbook)
    if not include_archived:
        query = query.where(Playbook.archived_at.is_(None))
    query = (
        query.order_by(Playbook.sort_order, Playbook.name)
        .limit(params.limit)
        .offset(params.offset)
    )
    return list((await session.execute(query)).scalars().all())


async def _refuse_duplicate_name(
    session: AsyncSession, name: str, *, excluding: int | None = None
) -> None:
    """409 when the name is taken, with both sides folded by the database.

    Folding one side in Python and the other in SQL compares two
    different functions. They agree for ASCII and disagree for the
    first Turkish or German name anyone types.
    """
    query = select(Playbook).where(func.lower(Playbook.name) == func.lower(name))
    if excluding is not None:
        query = query.where(Playbook.id != excluding)
    if (await session.execute(query)).scalar_one_or_none() is not None:
        raise ApiError(409, "playbook_name_taken", "A playbook already has that name.")


async def _referencing_count(session: AsyncSession, playbook_id: int) -> int:
    """How many intents point at this playbook.

    A separate statement from the delete that follows it, so the answer
    is already stale by the time it is acted on. `_commit_or_conflict`
    is what makes the race survivable; this is only the fast path.
    """
    result = await session.execute(
        select(func.count())
        .select_from(Intent)
        .where(Intent.playbook_id == playbook_id)
    )
    return int(result.scalar_one())


async def _commit_or_conflict(session: AsyncSession) -> None:
    """Commit, and answer 409 rather than 500 when a constraint refuses.

    What makes the answer correct is this, not the pre-check above: the
    pre-check is a courtesy that two concurrent requests can both pass.
    The exception it catches has already been stripped of the row by
    `ad_journal.db.sanitise`, so nothing here has a value to leak.

    The rollback is explicitness rather than the guarantee. A mutation
    run removed it and nothing changed: each request has its own
    session, and SQLAlchemy rolls a failed transaction back on the next
    use or on close anyway. It stays because a function should not
    depend on its caller's cleanup, not because anything observable
    rests on it.

    Enforced by tests/test_api.py::test_the_catch_answers_409_when_the_pre_check_did_not_fire.
    """
    try:
        await session.commit()
    except Exception as problem:
        await session.rollback()
        if sanitise.is_integrity_error(problem):
            raise ApiError(
                409, "playbook_name_taken", "A playbook already has that name."
            ) from None
        raise


@router.post("", response_model=PlaybookOut, status_code=201)
async def create_playbook(
    body: PlaybookCreate,
    session: AsyncSession = Depends(get_session),
) -> Playbook:
    # Both sides lowered by the database.
    #
    # This compared `func.lower(Playbook.name)` against Python's
    # `.lower()`, and the two disagree: PostgreSQL's `lower('İ')` is
    # `'İ'` and Python's is `'i̇'`. A Turkish or German name slipped
    # past the check and hit the constraint, which was a 500 where a
    # 409 was intended -- and on PostgreSQL that 500 wrote the name to
    # the log six times.
    await _refuse_duplicate_name(session, body.name)

    playbook = Playbook(**body.model_dump())
    session.add(playbook)
    # The pre-check is a courtesy, not the guarantee. Two requests can
    # pass it at the same moment and one of them still loses at the
    # constraint; the catch is what makes the answer a 409 either way.
    #
    # Enforced by tests/test_api.py::test_a_duplicate_playbook_name_is_a_conflict_not_a_server_error.
    await _commit_or_conflict(session)
    await session.refresh(playbook)
    return playbook


@router.get("/{playbook_id}", response_model=PlaybookOut)
async def get_playbook(
    playbook_id: int, session: AsyncSession = Depends(get_session)
) -> Playbook:
    return await _get_or_404(session, playbook_id)


@router.patch("/{playbook_id}", response_model=PlaybookOut)
async def update_playbook(
    playbook_id: int,
    body: PlaybookUpdate,
    session: AsyncSession = Depends(get_session),
) -> Playbook:
    playbook = await _get_or_404(session, playbook_id)

    changes = body.model_dump(exclude_unset=True)
    if "name" in changes and changes["name"]:
        changes["name"] = changes["name"].strip()
        await _refuse_duplicate_name(session, changes["name"], excluding=playbook_id)

    for field, value in changes.items():
        setattr(playbook, field, value)

    await _commit_or_conflict(session)
    await session.refresh(playbook)
    return playbook


@router.delete("/{playbook_id}", status_code=204)
async def delete_playbook(
    playbook_id: int, session: AsyncSession = Depends(get_session)
) -> Response:
    """Archive if referenced, delete outright if never used.

    A playbook that has never been attached to anything is just a
    mistyped name, and keeping it forever would make the list a
    graveyard.
    """
    playbook = await _get_or_404(session, playbook_id)

    # Named so a test can stand it down, which is the only way to reach
    # the delete with a reference present -- the state a concurrent
    # request leaves this route in.
    if await _referencing_count(session, playbook_id):
        playbook.archived_at = datetime.now(UTC)
        playbook.is_active = False
    else:
        await session.delete(playbook)

    # Through the same commit as everything else.
    #
    # This called `session.commit()` directly, so the count above was
    # the only thing standing between a delete and a foreign key. The
    # count and the delete are two statements: a row referencing this
    # playbook can arrive between them, and on PostgreSQL the delete
    # then fails on the constraint and answered 500 -- the same
    # check-then-write shape as the duplicate name, in the one route
    # that had not been given the shared path.
    #
    # A conflict here is a conflict, not a server error: something else
    # now refers to this playbook, so archiving is the right answer and
    # the caller can retry to get it.
    #
    # Enforced by tests/test_api.py::test_deleting_a_playbook_that_becomes_referenced_is_not_a_server_error.
    try:
        await _commit_or_conflict(session)
    except ApiError as conflict:
        if conflict.code != "playbook_name_taken":
            raise
        raise ApiError(
            409,
            "playbook_in_use",
            "Something now refers to this playbook. Try again to archive it.",
        ) from None
    return Response(status_code=204)
