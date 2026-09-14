"""Sealing, and the three layers that enforce it.

An intent is sealed when the first matching fill arrives, and from that
moment none of the columns describing what was intended may change
again. The enforcement is deliberately redundant:

  1. The route rejects the mutation with 409 before validation runs.
     Catches the ordinary case and gives the client a usable answer.

  2. `guard_sealed_intents`, below, inspects the session before every
     flush and raises. Catches service code that never went near a
     route -- a background job, a migration script, a REPL.

  3. A database trigger raises. Catches everything, including a client
     that is not this application at all.

Each layer alone is enough for the case it covers and useless for the
cases the others cover. The trigger is the only one that holds when
someone opens the database file directly, which is exactly the person
the guarantee is supposed to be aimed at.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import inspect, update
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from ad_journal.db.enums import IntentStatus
from ad_journal.db.models import MUTABLE_AFTER_SEAL, SEALED_COLUMNS, Intent

# The message the database trigger raises. Recognised when translating a
# driver error back into an application error.
TRIGGER_MESSAGE = "intent_sealed"

# A SQLSTATE of our own, so PostgreSQL carries the signal as a
# structured field rather than as text.
#
# `recognise()` used to substring-match TRIGGER_MESSAGE against the
# driver's message, and on PostgreSQL that message includes the
# `DETAIL:` line carrying the row. A playbook named "my intent_sealed
# setup" was enough to make any failure look like the seal firing --
# the value could not be read out, but the *decision* was entirely
# user-controlled, and a genuine 500-class failure became a silent,
# misleading 409.
#
# This is round six's lesson one layer over: we stopped reading driver
# text for the constraint name and left a substring test on driver text
# deciding a branch.
#
# Class 23 is integrity violation and `23514` is check_violation, which
# is what a seal breach is. PostgreSQL allows an application to raise
# with any SQLSTATE; `P0001` is the default for RAISE and says only
# "somebody called RAISE".
#
# Enforced by tests/test_seal_signal.py.
TRIGGER_SQLSTATE = "23514"


class SealedIntentMutation(Exception):
    """An attempt to change a sealed intent, caught before it reached the database."""

    def __init__(self, intent_id: int | None, fields: tuple[str, ...]) -> None:
        super().__init__(TRIGGER_MESSAGE)
        self.intent_id = intent_id
        self.fields = fields


def _changed_sealed_fields(session: Session, instance: Intent) -> tuple[str, ...]:
    """Which sealed columns this instance has pending changes on."""
    state = inspect(instance)
    changed: list[str] = []
    for name in SEALED_COLUMNS:
        attribute = state.attrs.get(name)
        if attribute is None:
            continue
        history = attribute.load_history()
        if history.has_changes():
            changed.append(name)
    return tuple(changed)


def guard_sealed_intents(session: Session, flush_context, instances) -> None:
    """`before_flush` listener. Refuses to write a change to a sealed intent.

    Reads the same `SEALED_COLUMNS` tuple the trigger is generated from,
    so the two layers cannot drift apart by one column.
    """
    for instance in session.dirty:
        if not isinstance(instance, Intent):
            continue
        if not session.is_modified(instance, include_collections=False):
            continue

        state = inspect(instance)
        sealed_at_history = state.attrs["sealed_at"].load_history()

        # The seal itself is an update from NULL to a timestamp. Allow it
        # exactly once, by looking at what the column held before.
        was_sealed = sealed_at_history.deleted or (
            not sealed_at_history.has_changes() and instance.sealed_at is not None
        )
        if not was_sealed:
            continue

        changed = _changed_sealed_fields(session, instance)
        if changed:
            raise SealedIntentMutation(instance.id, changed)

    for instance in session.deleted:
        if isinstance(instance, Intent) and instance.sealed_at is not None:
            raise SealedIntentMutation(instance.id, ("<delete>",))


def is_sealed_violation(error: Exception) -> bool:
    """True when the failure is the seal trigger firing.

    This had no caller and no longer worked. It tested for a
    `DBAPIError` and read `.orig`, and the listener in
    `ad_journal.db.sanitise` now replaces every driver error with a
    `SanitisedDatabaseError`, which is neither. So the seal's third
    layer -- the database trigger, the one that holds when application
    code is bypassed entirely -- fired, was not recognised, and became
    a 500.

    The marker is a token from a fixed set, decided by
    `sanitise.recognise`. No driver text is copied: the only values it
    can take are ones this application raises itself.

    Enforced by tests/test_intent_seal.py::test_the_trigger_alone_answers_409.
    """
    if isinstance(error, SealedIntentMutation):
        return True
    if getattr(error, "marker", None) == TRIGGER_MESSAGE:
        return True
    # Anything built without the listener -- a script, an embedder.
    if isinstance(error, (DBAPIError, IntegrityError)):
        return TRIGGER_MESSAGE in str(getattr(error, "orig", "")).lower()
    return False


def seal_intent(
    session: Session,
    intent_id: int,
    *,
    execution_id: int,
    sealed_at: datetime,
    playbook_name: str | None,
    trade_id: int | None = None,
) -> bool:
    """Seal an intent. Returns True if this call is the one that sealed it.

    A single conditional UPDATE carrying `sealed_at IS NULL` in its WHERE
    clause. Two concurrent syncs can both reach this line; the database
    decides which one wins, and the loser is told it lost by a row count
    of zero rather than by an error.

    Read-then-write would be a race. `SELECT ... WHERE sealed_at IS NULL`
    followed by `UPDATE` leaves a window between the two in which the
    other transaction commits, and both callers then believe they sealed
    it -- one of them silently overwriting the other's seal time and
    execution reference.
    """
    result = session.execute(
        update(Intent)
        .where(Intent.id == intent_id)
        .where(Intent.sealed_at.is_(None))
        .values(
            sealed_at=sealed_at,
            sealed_by_execution_id=execution_id,
            playbook_name_at_seal=playbook_name,
            status=IntentStatus.SEALED,
            trade_id=trade_id,
        )
    )
    return bool(result.rowcount)
