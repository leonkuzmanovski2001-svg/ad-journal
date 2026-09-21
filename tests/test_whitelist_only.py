"""A database failure carries whitelisted fields and nothing else.

Six audits found the same defect six times: let the driver build a
message containing the row, then take the row back out with patterns.
The patterns are a blacklist and the input is text a person typed, so
it lost every time -- a `]`, a `DETAIL:` line, a newline, a chained
cause, a crafted constraint name, a `[SQL:` block.

`ad_journal.db.sanitise` stopped removing anything. It builds a new
failure out of fields that cannot carry row content: a SQLSTATE, and a
constraint name read from the driver's own structured attribute and
then checked against the names this schema declares.

Two things in this module that the rest of the suite did not do:

* **Assert on a rendered traceback, not on the exception.** Every test
  of this code asserted on `str(error)` or `repr(error)`, which were
  clean the whole time. SQLAlchemy raises the replacement with
  `raise ... from original`, so the driver's message -- `DETAIL:` line
  and all -- was printed by every traceback renderer, by
  `sys.excepthook`, and by anything calling
  `traceback.format_exception`. A suite that asserts on the object
  cannot see that.

* **Reach the structured attribute.** asyncpg puts `constraint_name`
  on its own exception class, two levels below what SQLAlchemy raises;
  `.orig` alone does not reach it. So `describe` fell through to
  scraping the message on every PostgreSQL failure, and the scrape
  path was the only one any test exercised.
"""

from __future__ import annotations

import traceback

import pytest
import sqlalchemy

from ad_journal.db import sanitise
from ad_journal.db.sanitise import SanitisedDatabaseError
from ad_journal.db.session import create_engine
from dialects import every_dialect_async  # noqa: F401
from hostile import CANARY

# A value carrying every shape that has broken something here, plus a
# fragment shaped like the thing `describe` used to scrape.
POISON = f'x{CANARY} constraint "CANCON_LEAK" DETAIL:  Key (n)=(deeper)'

TABLE = "playbooks"


async def _provoke(url: str, *, statement: str, value: str) -> Exception:
    """Run a statement that fails, through the engine the application builds."""
    engine = create_engine(url)
    try:
        async with engine.begin() as connection:
            await connection.execute(
                sqlalchemy.text(f"DROP TABLE IF EXISTS {TABLE}")
            )
            await connection.execute(
                sqlalchemy.text(
                    f"CREATE TABLE {TABLE} ("
                    "id INTEGER PRIMARY KEY, "
                    "name VARCHAR(200) NOT NULL, "
                    "hue_index INTEGER, "
                    # The real constraint name, because the name a
                    # failure reports is checked against the schema.
                    # An anonymous UNIQUE makes PostgreSQL invent
                    # `playbooks_name_key`, which the schema does not
                    # declare and the whitelist therefore discards --
                    # correct, and the wrong fixture for this test.
                    "CONSTRAINT uq_playbooks_name UNIQUE (name))"
                )
            )
            await connection.execute(
                sqlalchemy.text(
                    f"INSERT INTO {TABLE} VALUES (1, :n, 3)"
                ),
                {"n": value},
            )
        async with engine.begin() as connection:
            await connection.execute(sqlalchemy.text(statement), {"n": value})
    except Exception as problem:  # noqa: BLE001 -- the failure is the subject
        return problem
    finally:
        await engine.dispose()
    raise AssertionError("the statement did not fail")


async def _provoke_raw(url: str, *, value: str) -> Exception:
    """The same failure on an engine with no listener on it.

    The sanitised failure deliberately carries nothing of the original,
    so the structured attribute cannot be inspected through it. This
    returns the driver's own exception, which is what `describe` is
    handed in production.
    """
    from sqlalchemy.ext.asyncio import create_async_engine

    engine = create_async_engine(url, future=True, hide_parameters=True)
    try:
        async with engine.begin() as connection:
            await connection.execute(
                sqlalchemy.text(f"DROP TABLE IF EXISTS {TABLE}")
            )
            await connection.execute(
                sqlalchemy.text(
                    f"CREATE TABLE {TABLE} ("
                    "id INTEGER PRIMARY KEY, "
                    "name VARCHAR(200) NOT NULL, "
                    "CONSTRAINT uq_playbooks_name UNIQUE (name))"
                )
            )
            await connection.execute(
                sqlalchemy.text(f"INSERT INTO {TABLE} VALUES (1, :n)"),
                {"n": value},
            )
        async with engine.begin() as connection:
            await connection.execute(
                sqlalchemy.text(f"INSERT INTO {TABLE} VALUES (2, :n)"),
                {"n": value},
            )
    except Exception as problem:  # noqa: BLE001 -- the failure is the subject
        return problem
    finally:
        await engine.dispose()
    raise AssertionError("the statement did not fail")


def _rendered(error: BaseException) -> str:
    """What `traceback.format_exception` shows, and only that.

    NOT what a terminal shows. This claimed to be "exactly what a
    terminal, a log file and sys.excepthook show" and it is none of
    those: `format_exception` asks for `__cause__` as an attribute, so
    the property refusing it works here -- while the interpreter's own
    printer reads the C struct field and prints the driver's message in
    full.

    Every assertion in this module goes through this function, which
    made the module structurally incapable of seeing that. What the
    interpreter prints is tests/test_excepthooks.py, which asserts
    against `sys.__excepthook__` instead.
    """
    return "".join(
        traceback.format_exception(type(error), error, error.__traceback__)
    )


# ══════════════════════════════════════════════════════════════════════
#  The chained cause
# ══════════════════════════════════════════════════════════════════════


async def test_a_chained_cause_cannot_be_attached(every_dialect_async) -> None:
    """The failure a whole suite missed by asserting on the object.

    `str()` was clean; the traceback was not. This asserts on the
    traceback.
    """
    error = await _provoke(
        every_dialect_async,
        statement=f"INSERT INTO {TABLE} VALUES (2, :n, 3)",
        value=POISON,
    )
    rendered = _rendered(error)

    assert error.__cause__ is None, (
        "a cause is attached, so every traceback renderer will print the "
        "driver's message under this one"
    )
    assert error.__context__ is None
    assert CANARY not in rendered, rendered[:800]
    assert "DETAIL" not in rendered, rendered[:800]


async def test_the_rendered_traceback_names_the_failure_at_all(
    every_dialect_async,
) -> None:
    """The control: it is not clean by rendering nothing."""
    error = await _provoke(
        every_dialect_async,
        statement=f"INSERT INTO {TABLE} VALUES (2, :n, 3)",
        value=POISON,
    )
    rendered = _rendered(error)
    assert "SanitisedDatabaseError" in rendered
    assert "database error" in rendered


def test_a_cause_assigned_directly_does_not_stick() -> None:
    """The mechanism, in isolation.

    SQLAlchemy sets `__cause__` after `_replace` has returned, so
    clearing the attribute where the object is built cannot work. The
    property swallows the assignment instead.
    """
    error = SanitisedDatabaseError("23505", "playbooks.name")
    try:
        raise error from ValueError(f"DETAIL:  Key (n)=({CANARY})")
    except SanitisedDatabaseError as caught:
        assert caught.__cause__ is None
        assert CANARY not in _rendered(caught)


# ══════════════════════════════════════════════════════════════════════
#  The constraint name, from the attribute rather than the text
# ══════════════════════════════════════════════════════════════════════


async def test_where_each_dialect_supplies_its_constraint_name(
    every_dialect_async,
) -> None:
    """The load-bearing path, asserted per dialect rather than skipped.

    A skip here would be the thing this suite refuses: half the
    guarantee, quietly. The two dialects genuinely differ, so the
    assertion differs rather than the coverage.

    PostgreSQL supplies `constraint_name` as an attribute on the
    asyncpg exception -- two levels below what SQLAlchemy raises,
    which is why `.orig` alone never found it and every PostgreSQL
    failure fell through to scraping. SQLite supplies no attributes at
    all; its message is the only channel, so there the name is read and
    then checked against the schema.
    """
    raw = await _provoke_raw(every_dialect_async, value=POISON)

    supplied = [
        getattr(node, "constraint_name", None) for node in sanitise._chain(raw)
    ]
    supplied = [name for name in supplied if name]

    if every_dialect_async.startswith("postgresql"):
        assert supplied == ["uq_playbooks_name"], (
            f"the driver supplied {supplied}; if it is empty, the structured "
            f"path this module is about is not being reached, which is how "
            f"scraping became the only path in use"
        )
        # Two levels below `.orig`: the reason nothing found it before.
        chain = list(sanitise._chain(raw))
        depth = next(
            index
            for index, node in enumerate(chain)
            if getattr(node, "constraint_name", None)
        )
        assert depth >= 2, (
            f"constraint_name is at depth {depth}; the structural miss was "
            f"that it sits below `.orig`, and if that changed this note is "
            f"stale"
        )
        assert sanitise.describe(raw) == ("23505", "uq_playbooks_name")
    else:
        assert not supplied, (
            "SQLite now supplies structured attributes, so the message "
            "fallback is no longer needed and this note is stale"
        )
        assert sanitise.describe(raw) == (None, "unique:playbooks.name")

    # Either way, nothing crafted reaches the field.
    assert "CANCON_LEAK" not in str(sanitise.SanitisedDatabaseError(*sanitise.describe(raw)))


async def test_a_crafted_constraint_name_is_not_reported(
    every_dialect_async,
) -> None:
    """C3, through the real driver on both dialects.

    A value containing `constraint "CANCON_LEAK"` used to end up in our
    own exception's primary message, where no rule could remove it --
    the field advertised as safe was carrying user text.
    """
    error = await _provoke(
        every_dialect_async,
        statement=f"INSERT INTO {TABLE} VALUES (2, :n, 3)",
        value=POISON,
    )
    assert "CANCON_LEAK" not in str(error), str(error)
    assert "CANCON_LEAK" not in _rendered(error)
    assert CANARY not in str(error)


def test_a_name_in_message_text_is_not_read() -> None:
    """Directly: the scrape path is gone, not merely narrowed."""
    class Driver(Exception):
        sqlstate = "23505"

        def __str__(self) -> str:
            return 'violates unique constraint "CANCON_LEAK"'

    sqlstate, constraint = sanitise.describe(Driver())
    assert sqlstate == "23505"
    assert constraint is None


def test_a_structured_name_this_schema_does_not_declare_is_dropped() -> None:
    """Structured is necessary, not sufficient.

    A driver could be wrong, or wrapped, or lying. The name still has
    to be one this application declares.
    """
    class Driver(Exception):
        sqlstate = "23505"
        constraint_name = "not_a_constraint_this_schema_has"

    _, constraint = sanitise.describe(Driver())
    assert constraint is None


def test_a_structured_name_this_schema_does_declare_is_kept() -> None:
    """The control, so the test above is not rejecting everything."""
    known = next(
        name for name in sorted(sanitise.known_identifiers()) if name.startswith("ck_")
    )

    class Driver(Exception):
        sqlstate = "23514"
        constraint_name = known

    _, constraint = sanitise.describe(Driver())
    assert constraint == known


def test_a_sqlite_name_is_kept_only_when_the_schema_declares_it() -> None:
    """SQLite's only channel is its message, so the output is whitelisted.

    The message is not copied; it selects from a set fixed at import.
    """
    # Real sqlite3 exception types.
    #
    # The message fallback is gated on the driver now, not on "no
    # structured fields arrived" -- a PostgreSQL connection failure has
    # no structured fields either, and reading PostgreSQL's message is
    # the one thing the whitelist exists to stop. So a stand-in has to
    # actually be a SQLite error, and these are.
    import sqlite3

    declared = sqlite3.IntegrityError("UNIQUE constraint failed: playbooks.name")
    invented = sqlite3.IntegrityError(
        f"UNIQUE constraint failed: {CANARY}.{CANARY}"
    )

    assert sanitise.describe(declared)[1] == "unique:playbooks.name"
    assert sanitise.describe(invented)[1] is None


def test_the_message_fallback_is_only_for_sqlite() -> None:
    """A driver with no structured fields is not automatically SQLite.

    The gate was `constraint is None and sqlstate is None`, which is
    also true of a PostgreSQL connection failure -- so a PostgreSQL
    error could reach the message reader. The whitelist exists to stop
    exactly that.
    """
    import sqlite3

    class LooksLikeSqliteButIsNot(Exception):
        """Any other driver, saying the same words."""

        def __str__(self) -> str:
            return "UNIQUE constraint failed: playbooks.name"

    assert sanitise.describe(LooksLikeSqliteButIsNot())[1] is None, (
        "a message from something that is not a SQLite driver was read, "
        "so the fallback is gated on the wrong thing"
    )

    # The control: the same words from a real SQLite error are read.
    real = sqlite3.IntegrityError("UNIQUE constraint failed: playbooks.name")
    assert sanitise.describe(real)[1] == "unique:playbooks.name"


def test_the_whitelist_is_built_from_the_models() -> None:
    """And is not empty, which would make every check above vacuous."""
    names = sanitise.known_identifiers()
    assert len(names) > 50, len(names)
    assert "playbooks" in names
    assert "playbooks.name" in names
    assert CANARY not in names


# ══════════════════════════════════════════════════════════════════════
#  What counts as a conflict
# ══════════════════════════════════════════════════════════════════════


def test_a_data_format_failure_is_not_a_conflict() -> None:
    """C3's knock-on.

    `is_integrity_error` ended with `return bool(constraint)`, and with
    names being scraped out of messages a class-`22` data-format
    failure carried one -- so a number that would not parse answered
    `409 playbook_name_taken` and told a caller a name was taken when
    nothing of the sort had happened.
    """
    data_error = SanitisedDatabaseError("22P02", "playbooks.name")
    assert sanitise.is_integrity_error(data_error) is False


def test_an_integrity_failure_still_is_one() -> None:
    """The control."""
    assert sanitise.is_integrity_error(SanitisedDatabaseError("23505", None)) is True
    assert sanitise.is_integrity_error(SanitisedDatabaseError("23514", None)) is True


def test_sqlite_has_no_sqlstate_so_a_name_is_the_only_signal() -> None:
    """The one case where a constraint name decides it."""
    assert sanitise.is_integrity_error(
        SanitisedDatabaseError(None, "unique:playbooks.name")
    ) is True
    assert sanitise.is_integrity_error(SanitisedDatabaseError(None, None)) is False


# ══════════════════════════════════════════════════════════════════════
#  Nothing derived from the message, at all
# ══════════════════════════════════════════════════════════════════════


async def test_no_part_of_the_value_appears_anywhere_on_the_failure(
    every_dialect_async,
) -> None:
    """Every attribute, the message, the args, and the traceback."""
    error = await _provoke(
        every_dialect_async,
        statement=f"INSERT INTO {TABLE} VALUES (2, :n, 3)",
        value=POISON,
    )
    surfaces = [str(error), repr(error), _rendered(error), str(error.args)]
    surfaces += [str(v) for v in vars(error).values()]
    for surface in surfaces:
        assert CANARY not in surface, surface[:400]


async def test_the_fields_method_is_the_whole_of_what_may_be_logged(
    every_dialect_async,
) -> None:
    """A caller logging `fields()` cannot log a row by accident."""
    error = await _provoke(
        every_dialect_async,
        statement=f"INSERT INTO {TABLE} VALUES (2, :n, 3)",
        value=POISON,
    )
    fields = error.fields()

    # `marker` belongs here too: it was added when the seal's signal had
    # to cross, and this assertion was not updated -- so a failure that
    # legitimately carried one failed this test rather than the field
    # being checked. Every key is named, so adding another without
    # thinking about what it can carry fails here.
    allowed = {"sqlstate", "constraint", "operation", "marker"}
    assert set(fields) <= allowed, (
        f"`fields()` returned {sorted(set(fields) - allowed)}, which nothing "
        f"here has decided is safe to log"
    )
    for name, value in fields.items():
        assert CANARY not in value, f"{name} carries the canary: {value!r}"
        assert "CANCON_LEAK" not in value, f"{name} carries a crafted name"


def test_a_marker_cannot_be_anything_but_one_of_ours() -> None:
    """Membership, not extraction.

    The seal's third layer is a trigger, and the whitelist meant its
    signal no longer survived -- so a token has to cross. A token is
    safe where text is not, because the only values it can take are
    fixed here: whatever a driver says, what comes out is a member of
    `RECOGNISED_MARKERS` or nothing.
    """
    # A marker embedded in text is NOT recognised.
    #
    # This asserted the opposite, and the opposite was the defect: the
    # decision was a substring search over the driver's message, which
    # on PostgreSQL contains the row. A playbook named "my intent_sealed
    # setup" made every failure look like the seal firing, so a genuine
    # 500-class failure answered a silent, misleading 409.
    class Crafted(Exception):
        def __str__(self) -> str:
            return f"something {CANARY} intent_sealed {CANARY} else"

    assert sanitise.recognise(Crafted()) is None, (
        "a marker found inside a driver message still decides the branch, "
        "so user data chooses whether the seal signal is produced"
    )

    class Unrelated(Exception):
        def __str__(self) -> str:
            return f"a failure mentioning {CANARY} and nothing of ours"

    assert sanitise.recognise(Unrelated()) is None

    # A structured attribute is recognised, which is the channel the
    # trigger now uses.
    class Structured(Exception):
        constraint_name = "intent_sealed"

    assert sanitise.recognise(Structured()) == "intent_sealed"

    # And a structured attribute carrying anything else is not.
    class Invented(Exception):
        constraint_name = f"{CANARY}"

    assert sanitise.recognise(Invented()) is None

    # SQLite's only channel is the message, so the whole message is
    # compared rather than searched -- and the fallback is gated on the
    # driver, so a stand-in has to be a real SQLite error.
    import sqlite3

    assert sanitise.recognise(sqlite3.IntegrityError("intent_sealed")) == (
        "intent_sealed"
    )

    # The same words from anything else are not read at all.
    class NotSqlite(Exception):
        def __str__(self) -> str:
            return "intent_sealed"

    assert sanitise.recognise(NotSqlite()) is None


def test_a_marker_that_is_not_ours_is_refused_on_the_way_in() -> None:
    """Even a caller passing one directly cannot invent a marker."""
    invented = SanitisedDatabaseError("P0001", None, marker=f"{CANARY}")
    assert invented.marker is None
    assert CANARY not in str(invented)

    real = SanitisedDatabaseError("P0001", None, marker="intent_sealed")
    assert real.marker == "intent_sealed"


def test_the_marker_set_is_small_and_fixed() -> None:
    """A growing set is the whitelist turning back into a blacklist."""
    assert sanitise.RECOGNISED_MARKERS == frozenset({"intent_sealed"})


# ══════════════════════════════════════════════════════════════════════
#  The SQLSTATE shape check
# ══════════════════════════════════════════════════════════════════════
#
# Every other field here is checked against a set: a constraint name
# must be one the schema declares, a marker must be one this
# application raises. `sqlstate` is checked against a *pattern*, over a
# value that arrives from a driver attribute -- and that pattern is the
# only reason the field is claimed incapable of carrying row content.
#
# Nothing tested it. A mutation run found the check removable with no
# test failing.


@pytest.mark.parametrize(
    "supplied",
    [
        "23505DETAIL:  Key (name)=(CANARYVALUE) already exists.",
        "Failing row contains (1, CANARYVALUE, 3)",
        "23505\nCANARYVALUE",
        "23505 ",
        "2350",
        "235055",
        "23505\n",
        "",
    ],
)
def test_a_sqlstate_carrying_row_content_is_refused(supplied: str) -> None:
    """Five characters of the SQLSTATE alphabet, or nothing at all.

    The value is kept whole when the pattern matches, so a pattern that
    matches a prefix keeps everything after it too.
    """
    class Driver(Exception):
        sqlstate = supplied

    reported, _ = sanitise.describe(Driver())
    assert reported is None, (
        f"{supplied!r} was accepted as a SQLSTATE and is now rendered into "
        f"the error message and written to the log: {reported!r}"
    )


@pytest.mark.parametrize("supplied", ["23505", "23514", "P0001", "XX000", "40001"])
def test_a_real_sqlstate_is_kept(supplied: str) -> None:
    """The control: it has not become a check that refuses everything."""
    class Driver(Exception):
        sqlstate = supplied

    assert sanitise.describe(Driver())[0] == supplied


def test_the_whole_value_is_what_gets_kept() -> None:
    """Why a prefix match would be a leak rather than a cosmetic bug.

    `describe` keeps `str(raw)`, not the matched span -- so a pattern
    that accepted a prefix would carry everything after it into the
    field advertised as safe.
    """
    class Driver(Exception):
        sqlstate = "23505"

    assert sanitise.describe(Driver())[0] == "23505"

    source = (
        __import__("pathlib").Path(sanitise.__file__).read_text(encoding="utf-8")
    )
    assert "sqlstate = str(raw)" in source, (
        "describe no longer keeps the whole value it matched against, so "
        "this note about why the anchoring matters is stale"
    )


def test_a_listener_that_cannot_describe_still_replaces(monkeypatch) -> None:
    """A listener that raises replaces the failure with its own.

    Read from `sqlalchemy/engine/base.py` rather than inferred: the
    dispatch loop catches `Exception` from a listener, assigns it to
    `newraise`, and the function ends `raise newraise ... from e`. The
    original -- the one carrying the row -- is attached as `__cause__`,
    where every traceback renderer follows it.

    An earlier version of this docstring said SQLAlchemy falls back to
    the original, and attributed an intermittent raw `IntegrityError`
    to this function raising. That cannot happen: a bare `IntegrityError`
    comes from the `elif should_wrap` branch, reached only when no
    listener returned anything. The symptom was real and its cause is
    unconfirmed; see the README.
    """
    def explode(exception):
        raise RuntimeError("describe failed")

    monkeypatch.setattr(sanitise, "describe", explode)

    class Context:
        original_exception = ValueError(f"DETAIL:  Key (n)=({CANARY})")

    replaced = sanitise._replace(Context())
    assert isinstance(replaced, SanitisedDatabaseError), (
        "the listener raised, so what escapes is its own exception with "
        "the row attached as __cause__"
    )
    assert CANARY not in str(replaced)


def test_install_refuses_when_the_listener_does_not_take(monkeypatch) -> None:
    """The postcondition, with the condition constructed rather than waited for.

    `install` used to call `event.contains`, conditionally
    `event.listen`, and return without checking. Measured on run 37 of
    40 full suite runs: it returned having attached nothing --
    `_has_events` False, dispatch empty, the real function, three lines
    after the call. An engine in that state hands back the driver's own
    error, and on PostgreSQL that carries the row.

    Constructed here by making `event.listen` a no-op, which is the
    observable shape of whatever happened: the call is made and nothing
    attaches.
    """
    from sqlalchemy import create_engine as _create_engine

    from ad_journal.db.sanitise import ListenerNotInstalled

    engine = _create_engine("sqlite://")
    monkeypatch.setattr(sanitise.event, "listen", lambda *a, **k: None)

    with pytest.raises(ListenerNotInstalled) as raised:
        sanitise.install(engine)

    message = str(raised.value)
    # The facts that split the remaining question.
    for name in ("contains_before", "contains_after", "listen_called",
                 "has_events", "attached", "registry_size", "gc_counts"):
        assert name in message, f"{name} is not in the report: {message}"


def _registration_key(engine):
    """The tuple SQLAlchemy files a registration under.

    `(id(target), identifier, id(fn))`, from
    `sqlalchemy/event/registry.py` -- memory addresses, both of them.
    Read out of the library rather than restated: the id is taken from
    the same object `install` passes to `event.listen`.
    """
    target = getattr(engine, "sync_engine", engine)
    return (id(target), "handle_error", id(sanitise._replace))


def test_a_registration_key_outlives_the_engine_until_a_cyclic_collection() -> None:
    """The window, measured rather than argued.

    This is the fact the whole four-round failure rests on. The key is
    removed by a weakref callback on the dispatch collection, and an
    engine holds reference cycles, so the callback waits for the cyclic
    collector. Between `dispose()` and the next collection the key of a
    dead engine is still in the registry, answering for its address.

    Both halves asserted, because "still present" alone would also be
    true of a key that is never removed at all.
    """
    import gc

    from sqlalchemy import create_engine as _create_engine

    engine = _create_engine("sqlite://")
    sanitise.install(engine)
    key = _registration_key(engine)
    assert key in sanitise.event.registry._key_to_collection

    engine.dispose()
    del engine

    assert key in sanitise.event.registry._key_to_collection, (
        "the key is cleared at dispose, so the window this module "
        "documents does not exist and the explanation is wrong"
    )

    gc.collect()
    assert key not in sanitise.event.registry._key_to_collection, (
        "the key outlives a cyclic collection, so it is leaked rather "
        "than merely delayed"
    )


def test_install_attaches_when_a_surviving_key_holds_a_reused_address() -> None:
    """The failure, constructed, and deterministic.

    An address collision cannot be forced on demand: with the collector
    disabled nothing is freed, so no address is ever reused -- measured
    at 20000 engines, registry growing 6 -> 40006, no collision. So the
    condition that collision *produces* is built directly instead: a
    live engine whose registration key is already in the registry while
    its dispatch is empty.

    That is exactly what the failing run recorded --
    `contains_before=True, listen_called=False, attached=0` -- and this
    fails on the old logic every time rather than one run in twenty.
    """
    from sqlalchemy import create_engine as _create_engine

    registry = sanitise.event.registry
    engine = _create_engine("sqlite://")
    target = engine
    dialect = engine.dialect
    key = _registration_key(engine)

    # The state an address collision leaves behind.
    planted = key not in registry._key_to_collection
    if planted:
        registry._key_to_collection[key] = {}
    try:
        # The old decision, evaluated here rather than described.
        old_logic_would_skip = sanitise.event.contains(
            target, "handle_error", sanitise._replace
        )
        assert old_logic_would_skip, (
            "the registry does not claim this engine, so the condition "
            "being reproduced is not present"
        )
        assert sanitise._replace not in list(dialect.dispatch.handle_error), (
            "the dispatch already holds the listener, so there is nothing "
            "for the stale claim to hide"
        )

        # The new decision reads the dispatch, so it attaches anyway.
        sanitise.install(engine)

        assert sanitise._replace in list(dialect.dispatch.handle_error)
        assert dialect._has_events
    finally:
        if planted:
            registry._key_to_collection.pop(key, None)


def test_install_ignores_a_registry_that_claims_a_listener_it_does_not_have() -> None:
    """The measured failure, constructed.

    `event.contains` answered True for a fresh engine whose dispatch
    was empty, so `install` skipped `listen` and returned having
    attached nothing. SQLAlchemy keys registrations by memory address
    and clears them through a weakref callback on the dispatch
    collection; an async engine's cycles delay that callback until the
    cyclic collector runs, so a dead engine's key answers for whatever
    is allocated at its address next.

    Here `contains` is made to lie outright, which is the same
    observable condition without waiting for an allocator to repeat
    itself.
    """
    from sqlalchemy import create_engine as _create_engine

    engine = _create_engine("sqlite://")
    dialect = engine.dialect
    assert sanitise._replace not in list(dialect.dispatch.handle_error)

    real_contains = sanitise.event.contains
    sanitise.event.contains = lambda *a, **k: True
    try:
        sanitise.install(engine)
    finally:
        sanitise.event.contains = real_contains

    assert sanitise._replace in list(dialect.dispatch.handle_error), (
        "install trusted the registry over the dispatch, which is the "
        "defect that ran an engine without the listener"
    )
    assert dialect._has_events


def test_install_does_not_retry(monkeypatch) -> None:
    """One attempt. A retry would hide the cause behind a success.

    Counted rather than asserted from the code: a second `listen` call
    would make the symptom intermittent-and-then-gone, which is the
    state this spent four rounds in.
    """
    from sqlalchemy import create_engine as _create_engine

    from ad_journal.db.sanitise import ListenerNotInstalled

    engine = _create_engine("sqlite://")
    calls = []
    monkeypatch.setattr(
        sanitise.event, "listen", lambda *a, **k: calls.append(a)
    )

    with pytest.raises(ListenerNotInstalled):
        sanitise.install(engine)

    assert len(calls) == 1, f"listen was called {len(calls)} times"


def test_install_attaches_and_is_idempotent() -> None:
    """The control: it has not become a function that always raises."""
    from sqlalchemy import create_engine as _create_engine

    engine = _create_engine("sqlite://")
    sanitise.install(engine)

    dialect = engine.dialect
    assert dialect._has_events
    assert sanitise._replace in list(dialect.dispatch.handle_error)

    # Twice is not an error, and does not attach twice.
    sanitise.install(engine)
    assert list(dialect.dispatch.handle_error).count(sanitise._replace) == 1


def test_the_installation_report_cannot_carry_a_row() -> None:
    """Primitives only, refused at the boundary rather than trusted.

    Every value in the report is read off an object that has just
    handled row data. The guard on this module's log output could not
    fire for two rounds because it compared a raw value against text
    that had already been escaped; this one does not compare values at
    all -- it refuses anything that is not a primitive.
    """
    from ad_journal.db.sanitise import _installation_report

    rendered = _installation_report(
        {"contains_before": False, "attached": 0, "gc_counts": (1, 2, 3)}
    )
    assert "contains_before=False" in rendered
    assert CANARY not in rendered

    # The control: a string value is refused, whatever it holds.
    with pytest.raises(AssertionError, match="primitives only"):
        _installation_report({"leaked": f"DETAIL: Key (n)=({CANARY})"})


def test_a_base_exception_does_not_escape_the_listener(monkeypatch) -> None:
    """`Exception` is the wrong boundary for a callback that must not raise.

    SQLAlchemy's dispatch loop catches `Exception` from a listener, so
    a listener raising one has its own exception raised with the
    original attached. It does not catch `BaseException` at all: that
    propagates straight out with the original as `__context__`.
    Measured against a real PostgreSQL server -- with `except
    Exception` here, a `KeyboardInterrupt` inside `describe` put the
    driver's `DETAIL:` line, the row, into the rendered traceback.

    `KeyboardInterrupt` is the demonstration and not the reason. The
    reason is `MemoryError`, `SystemExit`, and the `CancelledError` an
    async request is thrown when its client disconnects -- none of
    which anyone has to press a key to produce.
    """
    for failure in (KeyboardInterrupt, SystemExit, MemoryError, BaseException):
        def explode(exception, _failure=failure):
            raise _failure("outside Exception")

        monkeypatch.setattr(sanitise, "describe", explode)

        class Context:
            original_exception = ValueError(f"DETAIL:  Key (n)=({CANARY})")

        # Caught here rather than allowed to propagate. A `SystemExit`
        # or `KeyboardInterrupt` reaching pytest ends the session
        # instead of failing the test, and a session that ended is not
        # a result -- the mutation tool says so in as many words and
        # refuses to score it, which is how this was noticed.
        try:
            replaced = sanitise._replace(Context())
        except BaseException:  # noqa: BLE001 -- the escape is the defect
            raise AssertionError(
                f"{failure.__name__} escaped the listener, so what "
                f"SQLAlchemy raises carries the original and its row"
            ) from None

        assert isinstance(replaced, SanitisedDatabaseError), (
            f"{failure.__name__} did not produce a replacement"
        )
        assert CANARY not in str(replaced)


def test_a_context_whose_attribute_raises_still_replaces() -> None:
    """The read of `original_exception` is inside the block too.

    It was outside it. An exception context object whose attribute
    access fails is unlikely; being unlikely is not a property the
    defence can rely on, and the line costs nothing to move.
    """
    class Hostile:
        @property
        def original_exception(self):
            raise KeyboardInterrupt("even reading it fails")

    try:
        replaced = sanitise._replace(Hostile())
    except BaseException:  # noqa: BLE001 -- the escape is the defect
        raise AssertionError(
            "reading the context's attribute escaped the listener"
        ) from None

    assert isinstance(replaced, SanitisedDatabaseError)
    assert CANARY not in str(replaced)


def test_the_degraded_answer_is_not_built_on_the_degraded_path(monkeypatch) -> None:
    """The replacement exists before it is needed.

    The path this serves is one where something unanticipated has
    already failed, and `MemoryError` is in that set -- in which case
    building the replacement is what fails next, and a listener that
    raises hands SQLAlchemy the original to attach. So it is built at
    import and the handler allocates nothing.

    Checked by making construction itself fail, which is the condition
    a pre-built answer exists for.
    """
    def explode(exception):
        raise RuntimeError("describe failed")

    monkeypatch.setattr(sanitise, "describe", explode)

    class Unbuildable(SanitisedDatabaseError):
        def __init__(self, *args, **kwargs):
            raise MemoryError("cannot allocate the replacement")

    monkeypatch.setattr(sanitise, "SanitisedDatabaseError", Unbuildable)

    class Context:
        original_exception = ValueError(f"DETAIL:  Key (n)=({CANARY})")

    replaced = sanitise._replace(Context())
    assert isinstance(replaced, SanitisedDatabaseError), (
        "the handler had to allocate on the degraded path and could not"
    )
    assert CANARY not in str(replaced)


def test_the_shared_answer_does_not_accumulate_tracebacks() -> None:
    """One object handed back repeatedly keeps whatever was attached.

    Measured before the clear was added: the chain grew by one frame on
    every degraded failure, so frames from earlier failures -- and
    every local they hold alive -- stayed attached to a module-level
    object indefinitely.
    """
    def explode(exception):
        raise RuntimeError("describe failed")

    real = sanitise.describe
    sanitise.describe = explode

    class Context:
        original_exception = ValueError(f"DETAIL:  Key (n)=({CANARY})")

    try:
        depths = []
        for _ in range(4):
            error = sanitise._replace(Context())
            try:
                raise error
            except SanitisedDatabaseError as caught:
                depth, frame = 0, caught.__traceback__
                while frame is not None:
                    depth += 1
                    frame = frame.tb_next
                depths.append(depth)
    finally:
        sanitise.describe = real

    assert len(set(depths)) == 1, (
        f"the shared replacement accumulates traceback frames: {depths}"
    )


def test_a_listener_that_cannot_recognise_still_replaces(monkeypatch) -> None:
    """The other half of the same function."""
    def explode(exception):
        raise RuntimeError("recognise failed")

    monkeypatch.setattr(sanitise, "recognise", explode)

    class Context:
        original_exception = ValueError(f"DETAIL:  Key (n)=({CANARY})")

    replaced = sanitise._replace(Context())
    assert isinstance(replaced, SanitisedDatabaseError)
    assert CANARY not in str(replaced)


def test_the_replacement_still_carries_its_fields_when_nothing_fails() -> None:
    """The control: it has not become a function that always answers empty."""
    class Driver(Exception):
        sqlstate = "23505"

    class Context:
        original_exception = Driver()

    replaced = sanitise._replace(Context())
    assert replaced.sqlstate == "23505"
