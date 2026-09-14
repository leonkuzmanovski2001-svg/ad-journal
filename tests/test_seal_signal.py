"""Whether the seal fired is decided by the database, not by a name.

The seal's third layer is a trigger. When it fires, the route layer has
to recognise it and answer 409; when anything else fails, the route has
to not. That decision used to be a substring search:

    if "intent_sealed" in str(node): ...

and on PostgreSQL `str(node)` includes the `DETAIL:` line carrying the
row. So a playbook named `my intent_sealed setup` -- or any column of
any failing row, since `DETAIL: Failing row contains (...)` prints all
of them -- made every database failure look like the seal firing.

The value could not be read out of that. The *decision* was entirely
user-controlled, which is worse than it sounds: `handle_api_error` does
not log, so a genuine 500-class failure became a silent 409 saying the
intent was sealed. Nothing anywhere recorded that something else had
gone wrong.

That is round six's lesson one layer over. We stopped reading driver
text for the constraint name and left a substring test on driver text
deciding a branch.

The trigger now raises with `USING ERRCODE, CONSTRAINT`, so PostgreSQL
carries the marker in `constraint_name` -- a field no value can reach.
SQLite has no structured fields, so its message is still read, but
compared whole rather than searched.
"""

from __future__ import annotations

import asyncio

import pytest
import sqlalchemy
from sqlalchemy.ext.asyncio import create_async_engine

from ad_journal.db import sanitise, seal
from ad_journal.db.seal import TRIGGER_MESSAGE, TRIGGER_SQLSTATE
from dialects import every_dialect_async  # noqa: F401
from hostile import CANARY

# A name chosen to make a failure look like the seal firing.
POISON_NAME = f"my {TRIGGER_MESSAGE} setup {CANARY}"


# ══════════════════════════════════════════════════════════════════════
#  User data does not decide it
# ══════════════════════════════════════════════════════════════════════


def test_a_marker_in_a_driver_message_does_not_produce_the_token() -> None:
    """The finding, directly.

    Anything that reaches `str(exception)` is text somebody typed, one
    way or another.
    """
    class Crafted(Exception):
        def __str__(self) -> str:
            return (
                'duplicate key value violates unique constraint "uq_x"\n'
                f"DETAIL:  Key (name)=({POISON_NAME}) already exists."
            )

    assert sanitise.recognise(Crafted()) is None, (
        "a name containing the marker still decides that the seal fired"
    )
    assert seal.is_sealed_violation(
        sanitise.SanitisedDatabaseError("23505", None, marker=None)
    ) is False


def test_a_failing_row_line_does_not_produce_the_token() -> None:
    """`DETAIL: Failing row contains (...)` prints every column.

    So it is not only the name: any column of any failing row could
    carry the marker.
    """
    class Crafted(Exception):
        def __str__(self) -> str:
            return (
                "new row violates check constraint \"ck_x\"\n"
                f"DETAIL:  Failing row contains (1, {TRIGGER_MESSAGE}, 3)."
            )

    assert sanitise.recognise(Crafted()) is None


def test_the_structured_field_does_produce_it() -> None:
    """The control: the real channel still works."""
    class Structured(Exception):
        constraint_name = TRIGGER_MESSAGE
        sqlstate = TRIGGER_SQLSTATE

    assert sanitise.recognise(Structured()) == TRIGGER_MESSAGE


def test_a_structured_field_carrying_something_else_does_not() -> None:
    """The whitelist still applies to the structured channel."""
    class Structured(Exception):
        constraint_name = f"{CANARY}"

    assert sanitise.recognise(Structured()) is None


def test_the_sqlite_message_is_compared_whole() -> None:
    """SQLite has no structured field, so the message is the channel.

    Compared whole rather than searched, so a value cannot contain the
    marker and decide the branch.
    """
    # Real SQLite exception types: the fallback is gated on the driver,
    # because "no structured field arrived" is also true of a PostgreSQL
    # connection failure and reading PostgreSQL's message is what the
    # whitelist exists to stop.
    import sqlite3

    exact = sqlite3.IntegrityError(TRIGGER_MESSAGE)
    prefixed = sqlite3.IntegrityError(f"sqlite3.IntegrityError: {TRIGGER_MESSAGE}")
    embedded = sqlite3.IntegrityError(
        f"UNIQUE constraint failed: playbooks.name ({POISON_NAME})"
    )

    assert sanitise.recognise(exact) == TRIGGER_MESSAGE
    assert sanitise.recognise(prefixed) == TRIGGER_MESSAGE
    assert sanitise.recognise(embedded) is None

    # And the same words from a driver that is not SQLite are ignored.
    class NotSqlite(Exception):
        def __str__(self) -> str:
            return TRIGGER_MESSAGE

    assert sanitise.recognise(NotSqlite()) is None


# ══════════════════════════════════════════════════════════════════════
#  Through a real trigger, on both dialects
# ══════════════════════════════════════════════════════════════════════


async def _seal_breach(url: str) -> Exception:
    """Provoke the real trigger and return what the application sees.

    Built through the ORM rather than raw SQL: the schema has check
    constraints a hand-written INSERT trips before the trigger is ever
    reached, and a failure that is not the one under test proves
    nothing.
    """
    from datetime import UTC, datetime

    from sqlalchemy.ext.asyncio import async_sessionmaker

    from ad_journal.db import triggers
    from ad_journal.db.models import Base, Execution, Intent
    from ad_journal.db.session import create_engine

    dialect = "postgresql" if url.startswith("postgresql") else "sqlite"
    moment = datetime(2031, 3, 4, 14, 30, tzinfo=UTC)
    engine = create_engine(url)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.drop_all)
            await connection.run_sync(Base.metadata.create_all)
            for statement in triggers.create_statements(dialect):
                await connection.execute(sqlalchemy.text(statement))

        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as session:
            fill = Execution(
                exec_id="ZZ-SEAL-SIGNAL",
                account_ref="ZZ-TEST-ACCOUNT-1",
                conid="ZZ-CONID-1",
                symbol="ZZALFA",
                sec_type="OPT",
                side="BOT",
                quantity=1,
                price=1,
                executed_at=moment,
            )
            intent = Intent(
                symbol="ZZALFA",
                side="LONG",
                sec_type="OPT",
                thesis=POISON_NAME[:140],
                conviction=3,
                emotion="Calm",
                on_plan_preopen=True,
            )
            session.add_all([fill, intent])
            await session.commit()

            # Seal it the way a fill does, which the guard allows once.
            intent.sealed_at = moment
            intent.sealed_by_execution_id = fill.id
            intent.status = "sealed"
            await session.commit()

        # Now edit it, with the ORM guard stood down so the trigger is
        # the layer that answers.
        async with engine.begin() as connection:
            try:
                await connection.execute(
                    sqlalchemy.text(
                        "UPDATE intents SET thesis = :t WHERE symbol = 'ZZALFA'"
                    ),
                    {"t": "an edit the seal must refuse"},
                )
            except Exception as problem:  # noqa: BLE001 -- the point
                return problem
    finally:
        await engine.dispose()
    raise AssertionError("the trigger did not fire")


async def test_the_real_trigger_is_recognised(every_dialect_async) -> None:
    """End to end, with a thesis crafted to poison the old decision."""
    error = await _seal_breach(every_dialect_async)
    assert seal.is_sealed_violation(error), (
        f"the trigger fired and was not recognised: {error!r}"
    )


async def test_the_recognition_survives_a_poisoned_row(
    every_dialect_async,
) -> None:
    """The row carries the marker, and it is not what decided it.

    On PostgreSQL the marker comes from `constraint_name`; the thesis
    containing the same text is incidental and must stay incidental.
    """
    error = await _seal_breach(every_dialect_async)
    assert getattr(error, "marker", None) == TRIGGER_MESSAGE

    if every_dialect_async.startswith("postgresql"):
        assert error.sqlstate == TRIGGER_SQLSTATE, (
            f"the trigger no longer raises with its own SQLSTATE: "
            f"{error.sqlstate!r}"
        )


async def test_an_ordinary_violation_is_not_read_as_the_seal(
    every_dialect_async,
) -> None:
    """The control that matters.

    A unique-constraint failure on a row whose value contains the
    marker must not be read as the seal firing.
    """
    from ad_journal.db.models import Base
    from ad_journal.db.session import create_engine

    engine = create_engine(every_dialect_async)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.drop_all)
            await connection.run_sync(Base.metadata.create_all)
            for _ in range(2):
                try:
                    await connection.execute(
                        sqlalchemy.text(
                            "INSERT INTO playbooks (name, created_at, "
                            "updated_at, is_active, sort_order, hue_index) "
                            "VALUES (:n, :d, :d, :a, 0, 1)"
                        ),
                        {
                            "n": POISON_NAME[:80],
                            "d": "2031-03-04T14:30:00+00:00",
                            "a": True if every_dialect_async.startswith(
                                "postgresql"
                            ) else 1,
                        },
                    )
                except Exception as problem:  # noqa: BLE001
                    assert not seal.is_sealed_violation(problem), (
                        f"a duplicate name containing {TRIGGER_MESSAGE!r} was "
                        f"read as the seal firing, so a 500-class failure "
                        f"answers a silent 409: {problem!r}"
                    )
                    return
    finally:
        await engine.dispose()
    pytest.fail("the duplicate name did not fail")


def test_the_sqlstate_is_not_the_raise_default() -> None:
    """`P0001` says only that somebody called RAISE.

    Anything in the application could produce it. A SQLSTATE of our own
    is what makes the signal specific.
    """
    assert TRIGGER_SQLSTATE != "P0001"
    assert TRIGGER_SQLSTATE.startswith("23"), (
        "a seal breach is an integrity violation; class 23 is where a "
        "caller will look for it"
    )
