"""The row must not reach a log on either dialect.

An audit reproduced this against a real PostgreSQL server under the
Dockerfile's own command: a playbook named `İstanbul…` created twice
answered 500 and wrote the name to stderr six times. On SQLite the same
request says `UNIQUE constraint failed: playbooks.name` and carries no
value at all.

Both of this application's earlier defences operate on SQLAlchemy's
bound-parameter block. PostgreSQL puts the row in the *driver's*
message:

    duplicate key value violates unique constraint "uq_playbooks_name"
    DETAIL:  Key (name)=(<the value>) already exists.
    DETAIL:  Failing row contains (<every column>).

Neither `hide_parameters` nor the `[parameters: ...]` pattern touches
that. Every redaction test in this suite ran on SQLite, which is why
five rounds of work on this exact code path never saw it.

Every test here runs on both dialects. The PostgreSQL half skips loudly
when no server can be found, and CI fails on the extra skip.
"""

from __future__ import annotations

import io
import logging

import pytest
import sqlalchemy
from sqlalchemy.ext.asyncio import create_async_engine

from ad_journal.db import sanitise
from ad_journal.db.sanitise import SanitisedDatabaseError
from ad_journal.errors import RedactSQL, redact_sql_from
from dialects import DEPLOYED_DIALECT, DIALECTS, every_dialect_async  # noqa: F401
from hostile import CANARY

# Distinct canaries, so a failure says which column leaked.
NAME = f"İstanbul-{CANARY}-name"
THESIS = f"İstanbul-{CANARY}-thesis"

# Real column names AND a real constraint name.
#
# The UNIQUE was anonymous, so PostgreSQL invented `playbooks_name_key`,
# which the schema does not declare -- the whitelist discarded it and
# `test_the_sanitised_error_keeps_what_an_operator_needs` passed on the
# SQLSTATE alone, while its own comment said an operator gets a
# constraint name. The fixture has to declare what the real schema
# declares or it is testing the discard path.
#
# Real column names, because the constraint a failure reports is now
# checked against `Base.metadata`. A table of invented columns yields
# no constraint name at all -- correctly, and by design -- so a fixture
# that invents them is testing the discard path rather than the one
# the application uses.
SCHEMA = """
CREATE TABLE playbooks (
    id INTEGER PRIMARY KEY,
    name VARCHAR(80) NOT NULL CONSTRAINT uq_playbooks_name UNIQUE,
    entry_criteria VARCHAR(400) NOT NULL,
    hue_index INTEGER NOT NULL CONSTRAINT ck_playbooks_hue_index_non_negative
        CHECK (hue_index BETWEEN 1 AND 5)
)
"""
# The check is NAMED, as it is in the real schema. SQLite reports an
# unnamed check by its expression -- `CHECK constraint failed:
# hue_index BETWEEN 1 AND 5` -- which names no identifier this schema
# declares, so the whitelist discards it and an operator gets nothing.
# That is the correct outcome for an anonymous constraint and the wrong
# fixture for testing the path the application uses.


# The async drivers, because they are the ones the application uses:
# aiosqlite and asyncpg. A synchronous PostgreSQL URL would need
# psycopg2, which this application does not ship -- and testing a
# driver it does not use would be the same mistake one step sideways.


# ══════════════════════════════════════════════════════════════════════
#  What was true when the listener did not replace
# ══════════════════════════════════════════════════════════════════════
#
# Three different tests in this module have failed with a raw
# `IntegrityError`, intermittently, always on PostgreSQL, never on
# SQLite, across four rounds. Every explanation offered so far has been
# wrong, and the one occurrence that was instrumented was not the one
# that fired.
#
# `sqlalchemy.exc.IntegrityError` means SQLAlchemy's own wrapping ran,
# so the question is not whether the error was caught. Read out of
# `engine/base.py` rather than assumed, there are two dispatch sites
# and they gate differently:
#
#   _handle_dbapi_exception .......... `dialect._has_events` and not
#                                      `skip_user_error_events`
#   _handle_dbapi_exception_noconnection ... `dialect._has_events` alone
#
# Both end `if newraise: raise newraise ... elif should_wrap: raise
# sqlalchemy_exception`, so a wrapped error arriving unreplaced means
# no listener returned one -- either the gate was shut or the dispatch
# list was empty. The function names in the exception's own traceback
# say which site it came through, and whether it arrived via execute or
# via commit. The other facts cannot distinguish that.
#
# Recorded at failure time, not at build time: the earlier version
# recorded when the engine was made, which cannot show a gate that
# closed afterwards.

_BUILD_STATE: dict[int, dict] = {}


def _dispatch_facts(engine) -> dict:
    """What the dispatch looks like from here, right now."""
    sync = getattr(engine, "sync_engine", engine)
    dialect = sync.dialect
    listeners = list(dialect.dispatch.handle_error)
    return {
        "_has_events": dialect._has_events,
        "listeners": len(listeners),
        "_replace present": sanitise._replace in listeners,
        "install is": getattr(sanitise.install, "__qualname__", "not a function"),
        "skip_user_error_events (engine)": dict(
            getattr(sync, "_execution_options", {})
        ).get("skip_user_error_events", False),
        "dialect": hex(id(dialect)),
    }


def _traceback_names(error) -> list[str]:
    """`file:function` for each frame, and nothing else.

    Names and filenames only. `extract_tb` also carries the source line
    of each frame, and a source line from a test that builds an INSERT
    could carry the canary into an assertion message -- which would put
    the row in the output of the test whose whole subject is keeping it
    out. Dropped here rather than trusted not to matter.
    """
    import os
    import traceback

    return [
        f"{os.path.basename(frame.filename)}:{frame.name}"
        for frame in traceback.extract_tb(error.__traceback__)
    ]


def listener_state(engine, error=None) -> dict:
    """Everything worth knowing, safe to put in a failure message."""
    state = {"at build": _BUILD_STATE.get(id(engine), "not recorded")}
    state["at failure"] = _dispatch_facts(engine)
    if error is not None:
        state["type"] = type(error).__name__
        state["through"] = _traceback_names(error)
    _refuse_row_content(state)
    return state


def _refuse_row_content(state) -> None:
    """None of this may carry a row.

    Asserted rather than assumed, because every one of these values is
    read off an object that has just been handling row data, and a
    diagnostic that leaks is worse than no diagnostic.

    Enforced by tests/test_driver_redaction.py::test_the_diagnostic_carries_no_row_content.
    """
    rendered = repr(state)
    for secret in (NAME, THESIS, CANARY):
        # Both forms. `CANARY` contains a backslash, a quote and a
        # newline, so `repr` escapes them and the raw value never
        # appears in repr'd output -- the first version of this guard
        # compared the unescaped secret against escaped text and could
        # not fire at all. Its own control found that, which is the
        # argument for controls on instruments.
        for form in (secret, repr(secret)[1:-1]):
            assert form not in rendered, (
                "the listener diagnostic carries row content, which is "
                "the thing this module exists to keep out of output"
            )


async def _engine(url: str, *, sanitised: bool):
    engine = create_async_engine(url, future=True, hide_parameters=True)
    if sanitised:
        sanitise.install(engine)
    async with engine.begin() as connection:
        await connection.execute(sqlalchemy.text("DROP TABLE IF EXISTS playbooks"))
        await connection.execute(sqlalchemy.text(SCHEMA))
    # Every engine this module builds carries it, so whichever test
    # fires next has the record rather than the one that was guessed.
    _BUILD_STATE[id(engine)] = _dispatch_facts(engine) | {
        "install called by the test": sanitised
    }
    return engine


async def _violate(engine, kind: str) -> Exception:
    """Provoke one kind of constraint failure, with a canary in the row."""
    statements = {
        "unique": (
            "INSERT INTO playbooks (id, name, entry_criteria, hue_index) "
            "VALUES (:id, :name, :thesis, 3)"
        ),
        "check": (
            "INSERT INTO playbooks (id, name, entry_criteria, hue_index) "
            "VALUES (:id, :name, :thesis, 99)"
        ),
        "not null": (
            "INSERT INTO playbooks (id, name, entry_criteria, hue_index) "
            "VALUES (:id, :name, NULL, 3)"
        ),
    }
    statement = sqlalchemy.text(statements[kind])
    try:
        async with engine.begin() as connection:
            if kind == "unique":
                await connection.execute(
                    statement, {"id": 1, "name": NAME, "thesis": THESIS}
                )
            await connection.execute(
                statement, {"id": 2, "name": NAME, "thesis": THESIS}
            )
    except Exception as error:  # noqa: BLE001 -- the error is the subject
        return error
    raise AssertionError(f"the {kind} violation did not fail")


VIOLATIONS = ["unique", "check", "not null"]


# ══════════════════════════════════════════════════════════════════════
#  The raw driver message, which is the thing being defended against
# ══════════════════════════════════════════════════════════════════════


async def test_the_deployed_dialect_really_does_carry_the_row(
    every_dialect_async,
) -> None:
    """The control for everything below.

    Without this, the tests would pass on a dialect that never had the
    value in the message -- which is exactly how the leak survived.
    """
    engine = await _engine(every_dialect_async, sanitised=False)
    try:
        text = str(await _violate(engine, "unique"))
    finally:
        await engine.dispose()

    if every_dialect_async.startswith("postgresql"):
        assert NAME in text, (
            "PostgreSQL did not put the value in the driver message, so this "
            "module is not testing what it was written for"
        )
        assert "DETAIL" in text
    else:
        # Recorded rather than assumed: SQLite is the dialect on which
        # this leak is invisible.
        assert NAME not in text


# ══════════════════════════════════════════════════════════════════════
#  The source defence
# ══════════════════════════════════════════════════════════════════════


@pytest.mark.parametrize("kind", VIOLATIONS)
async def test_a_driver_error_carries_no_row_content(
    every_dialect_async, kind
) -> None:
    engine = await _engine(every_dialect_async, sanitised=True)
    try:
        error = await _violate(engine, kind)
    finally:
        await engine.dispose()

    rendered = f"{error!r} {error}"

    # Enough detail to diagnose an intermittent failure.
    #
    # This failed once in three full runs and passed in isolation both
    # times after. A transient connection to the temporary server
    # produces a failure that is not the violation this test provoked,
    # and the message said nothing about which it had got -- so the
    # single observation could not be explained afterwards.
    described = (
        f"kind={kind} type={type(error).__name__} "
        f"sqlstate={getattr(error, 'sqlstate', None)!r} "
        f"constraint={getattr(error, 'constraint', None)!r} "
        f"{listener_state(engine, error)}"
    )
    assert NAME not in rendered, (
        f"the name reached the {kind} error. {described}\n{rendered[:600]}"
    )
    assert THESIS not in rendered, (
        f"the thesis reached the {kind} error. {described}\n{rendered[:600]}"
    )
    assert "DETAIL" not in rendered, f"{described}\n{rendered[:600]}"


async def test_the_diagnostic_carries_no_row_content(every_dialect_async) -> None:
    """The instrument gets the treatment everything else here gets.

    Every value in it is read off an object that has just handled row
    data, so "it should be fine" is not an answer. `extract_tb` carries
    the source line of each frame as well as the name, and a frame
    inside a test that builds an INSERT would put the canary in the
    message of the test whose subject is keeping it out.

    Both halves: the real state from a real failure carries nothing,
    and the guard that asserts so can actually fire.
    """
    engine = await _engine(every_dialect_async, sanitised=True)
    try:
        error = await _violate(engine, "unique")
    finally:
        await engine.dispose()

    rendered = repr(listener_state(engine, error))
    assert NAME not in rendered, rendered[:400]
    assert THESIS not in rendered, rendered[:400]
    assert CANARY not in rendered, rendered[:400]

    # It reports something, rather than being empty and safe.
    assert "at failure" in rendered and "through" in rendered

    # The control: the refusal is reachable, in both forms. Without
    # this, a guard that never fires and a guard that cannot fire look
    # identical -- and this one could not fire, because `CANARY` holds
    # characters `repr` escapes.
    with pytest.raises(AssertionError, match="carries row content"):
        _refuse_row_content({"planted": NAME})

    # Nested, which is the shape a real leak would take: `through` is
    # a list, and a frame's source line landing in it is the failure
    # this guard is for.
    with pytest.raises(AssertionError, match="carries row content"):
        _refuse_row_content({"through": ["base.py:execute", THESIS]})


@pytest.mark.parametrize("kind", VIOLATIONS)
async def test_the_sanitised_error_keeps_what_an_operator_needs(
    every_dialect_async, kind
) -> None:
    """A code and a constraint name. Enough to act on, nothing to leak."""
    engine = await _engine(every_dialect_async, sanitised=True)
    try:
        error = await _violate(engine, kind)
    finally:
        await engine.dispose()

    assert isinstance(error, SanitisedDatabaseError), (
        f"{type(error).__name__} arrived unreplaced. "
        f"{listener_state(engine, error)}"
    )

    # That it is the violation this test provoked, not something else
    # that also failed. A dropped connection to the test server also
    # arrives here as a SanitisedDatabaseError carrying nothing, and
    # without this it is indistinguishable from the defence having
    # thrown away a constraint name it should have kept.
    assert sanitise.is_integrity_error(error), (
        f"the {kind} violation did not come back as a constraint failure, "
        f"so this test did not exercise what it is for: {error!r}"
    )
    if error.sqlstate is not None:
        assert error.sqlstate.startswith("23"), (
            f"SQLSTATE {error.sqlstate} is not an integrity violation: {error!r}"
        )

    assert error.sqlstate or error.constraint, (
        f"the error carries neither a code nor a constraint, so an operator "
        f"has nothing at all: {error!r}"
    )


async def test_a_constraint_violation_is_recognisable_as_one(
    every_dialect_async,
) -> None:
    """What lets the route answer 409 rather than 500."""
    engine = await _engine(every_dialect_async, sanitised=True)
    try:
        assert sanitise.is_integrity_error(await _violate(engine, "unique"))
    finally:
        await engine.dispose()


async def test_an_unrelated_failure_is_not_read_as_a_conflict(
    every_dialect_async,
) -> None:
    """The control: not everything is an integrity error."""
    engine = await _engine(every_dialect_async, sanitised=True)
    try:
        with pytest.raises(Exception) as caught:  # noqa: PT011
            async with engine.begin() as connection:
                await connection.execute(
                    sqlalchemy.text("SELECT * FROM no_such_table")
                )
        assert not sanitise.is_integrity_error(caught.value)
    finally:
        await engine.dispose()


async def test_nothing_of_the_row_reaches_a_log(every_dialect_async) -> None:
    """End to end: the error, logged through a handler carrying the filter."""
    engine = await _engine(every_dialect_async, sanitised=True)
    try:
        error = await _violate(engine, "unique")
    finally:
        await engine.dispose()

    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.addFilter(RedactSQL())
    logger = logging.getLogger("ad_journal.test.driver")
    logger.handlers[:] = [handler]
    logger.propagate = False
    try:
        logger.error("unhandled error serving %s %s", "POST", "/api/playbooks",
                     exc_info=error)
    finally:
        logger.handlers[:] = []

    written = stream.getvalue()
    assert written
    assert NAME not in written, written[:800]
    assert THESIS not in written


# ══════════════════════════════════════════════════════════════════════
#  The depth defence, for an engine this application did not build
# ══════════════════════════════════════════════════════════════════════


def test_driver_detail_lines_are_removed() -> None:
    """Alembic's engine, a script's, a future one: no listener on those."""
    raw = (
        'duplicate key value violates unique constraint "uq_playbooks_name"\n'
        f"DETAIL:  Key (name)=({NAME}) already exists.\n"
        f"DETAIL:  Failing row contains (1, {NAME}, {THESIS}, 3).\n"
        "CONTEXT:  while inserting index tuple\n"
        "HINT:  Perhaps you meant to update.\n"
    )
    cleaned = redact_sql_from(raw)
    assert NAME not in cleaned
    assert THESIS not in cleaned
    # The primary line names the constraint and is kept.
    assert "uq_playbooks_name" in cleaned


def test_a_value_containing_the_word_detail_does_not_truncate_the_match() -> None:
    """A value cannot end the redaction early by carrying the marker."""
    sneaky = "a playbook named DETAIL: not really"
    raw = (
        'duplicate key value violates unique constraint "uq_playbooks_name"\n'
        f"DETAIL:  Key (name)=({sneaky} {NAME}) already exists.\n"
        "Traceback (most recent call last):\n"
    )
    cleaned = redact_sql_from(raw)
    assert NAME not in cleaned
    assert "uq_playbooks_name" in cleaned
    assert "Traceback (most recent call last):" in cleaned


def test_the_rule_over_redacts_rather_than_under_redacts() -> None:
    """Deliberate, and worth stating.

    A value can contain a newline -- the canary in this module does --
    so where a `DETAIL` block ends is genuinely ambiguous. The rule
    runs to the next thing recognisably not part of it: another driver
    line, the statement block, or a traceback. Anything else following
    goes with it.

    Over-redacting loses a line of context. Under-redacting writes the
    row to disk, which is the failure this exists for.
    """
    raw = f"DETAIL:  Key (name)=({NAME}) already exists.\nan unmarked line\n"
    cleaned = redact_sql_from(raw)
    assert NAME not in cleaned
    assert "an unmarked line" not in cleaned


def test_the_narrower_rule_would_not_have_been_enough() -> None:
    """`^(DETAIL|HINT|CONTEXT):.*$` under-redacts on a value with a newline.

    That was the rule an audit verified against a captured log, and it
    is correct for every value in that capture. A playbook name with a
    line break in it is enough to get past it -- the same shape as the
    `]` that started this.
    """
    import re as _re

    narrow = _re.compile(r"^(DETAIL|HINT|CONTEXT):.*$", _re.M)
    split_value = f"DETAIL:  Key (name)=(first\n{NAME}) already exists.\n"
    assert NAME in narrow.sub("[x]", split_value), (
        "the narrow rule handles a newline in a value now, so this note is stale"
    )
    assert NAME not in redact_sql_from(split_value)


def test_an_ordinary_message_is_untouched() -> None:
    """The negative control: it is not eating every log line."""
    ordinary = "sync finished: 4 executions, 1 intent sealed\n"
    assert redact_sql_from(ordinary) == ordinary


# ══════════════════════════════════════════════════════════════════════
#  The parametrisation itself
# ══════════════════════════════════════════════════════════════════════


def test_both_dialects_are_named() -> None:
    assert set(DIALECTS) == {"sqlite", "postgresql"}
    assert DEPLOYED_DIALECT == "postgresql"


def test_the_compose_file_deploys_the_dialect_these_tests_cover() -> None:
    """If the shipped database changes, this module has to follow it."""
    from pathlib import Path

    compose = (Path(__file__).resolve().parent.parent / "docker-compose.yml").read_text(
        encoding="utf-8"
    )
    assert "postgres" in compose.lower(), (
        "the compose file no longer ships PostgreSQL; DEPLOYED_DIALECT is "
        "describing something that is not deployed"
    )


# ══════════════════════════════════════════════════════════════════════
#  The shape the application's own engine produces now
# ══════════════════════════════════════════════════════════════════════
#
# Every test of the redaction filter feeds it a hand-written
# `[SQL: ...] [parameters: ...]` string. That was the shape SQLAlchemy
# produced before any of this. It is not the shape the application
# produces now: the listener replaces the exception, so an error from
# an engine this application built carries a SQLSTATE and a constraint
# name and no statement at all.
#
# That matters because the three layers mask each other. Remove the
# listener and `hide_parameters` plus the filter still keep the value
# out of the log, so every existing test passes while the application
# quietly goes back to putting statements in exceptions. These pin the
# shape itself.


async def test_the_engine_this_application_builds_produces_a_sanitised_error(
    every_dialect_async,
) -> None:
    """By the default path: `create_engine`, with nothing added by the test."""
    from ad_journal.db.session import create_engine

    engine = create_engine(every_dialect_async)

    try:
        async with engine.begin() as connection:
            await connection.execute(sqlalchemy.text("DROP TABLE IF EXISTS shapes"))
            await connection.execute(
                sqlalchemy.text("CREATE TABLE shapes (name VARCHAR(80) UNIQUE)")
            )
            await connection.execute(
                sqlalchemy.text("INSERT INTO shapes VALUES (:n)"), {"n": NAME}
            )
        caught: Exception | None = None
        try:
            async with engine.begin() as connection:
                await connection.execute(
                    sqlalchemy.text("INSERT INTO shapes VALUES (:n)"), {"n": NAME}
                )
        except Exception as problem:  # noqa: BLE001 -- the error is the subject
            caught = problem
    finally:
        await engine.dispose()

    assert isinstance(caught, SanitisedDatabaseError), (
        f"the application's own engine raised {type(caught).__name__}, so "
        f"nothing the dispatch consulted replaced it and the only thing "
        f"standing between a row and a log is a regular expression. "
        f"{listener_state(engine, caught)}"
    )

    rendered = f"{caught!r} {caught}"
    assert "[SQL:" not in rendered, (
        f"the exception carries a statement again: {rendered[:300]}"
    )
    assert "parameters" not in rendered, rendered[:300]
    assert NAME not in rendered


async def test_that_shape_needs_no_redaction_at_all(every_dialect_async) -> None:
    """The point of the source layer, stated as a test.

    The filter is depth. If the exception never carries the statement,
    there is nothing for a pattern to get wrong -- which is what the
    `]`-in-a-value failure was.
    """
    from ad_journal.db.session import create_engine

    engine = create_engine(every_dialect_async)
    try:
        async with engine.begin() as connection:
            await connection.execute(sqlalchemy.text("DROP TABLE IF EXISTS shapes2"))
            await connection.execute(
                sqlalchemy.text("CREATE TABLE shapes2 (name VARCHAR(80) UNIQUE)")
            )
            await connection.execute(
                sqlalchemy.text("INSERT INTO shapes2 VALUES (:n)"), {"n": NAME}
            )
        try:
            async with engine.begin() as connection:
                await connection.execute(
                    sqlalchemy.text("INSERT INTO shapes2 VALUES (:n)"), {"n": NAME}
                )
        except Exception as problem:  # noqa: BLE001
            text = str(problem)
    finally:
        await engine.dispose()

    assert redact_sql_from(text) == text, (
        "the redaction filter had something to remove from an exception this "
        "application's own engine raised, which means the source layer let a "
        "statement through"
    )
