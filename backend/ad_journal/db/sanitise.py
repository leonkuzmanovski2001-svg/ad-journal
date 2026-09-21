"""Database failures, reduced to fields that cannot carry a row.

Six rounds of auditing found the same defect six times, in six
different disguises: a `]` that ended the parameter pattern early, a
PostgreSQL `DETAIL:` line no pattern matched, a `DETAIL` block a
newline in a value could truncate, an exception chained as `__cause__`
that every traceback renderer prints, a constraint name scraped out of
attacker-controlled text, and a `[SQL:` block that still ends at the
first `]` at end of line.

They are one defect. The strategy was: let the driver build a message
containing the row, then take the row back out with patterns. The
input is text a person typed and the patterns are a blacklist. A
blacklist over hostile input loses eventually, and it lost six times.

So this module no longer removes anything. It builds a new failure out
of a **whitelist** of fields that are structurally incapable of
carrying row content:

  * `sqlstate` -- five characters, `[0-9A-Z]{5}`, checked.
  * `constraint` -- read from the driver's own structured attribute,
    never from message text, and then only accepted if it is a name
    this application's own schema declares.
  * the operation and a request id, which the caller supplies and
    which never came from the database at all.

Nothing else. Not the driver message, not `detail`, not a chained
cause, not anything derived from any of them. There is no text here
for a pattern to have to get right, because the text is never copied.

`RedactSQL` in `ad_journal.errors` stays, as depth behind this. It is
no longer what the guarantee rests on.

Enforced by tests/test_driver_redaction.py and
tests/test_whitelist_only.py, which run against both dialects and
assert on `traceback.format_exception`, not on the exception object --
asserting on the object is why a chained cause survived a full suite.
"""

from __future__ import annotations

import re
from functools import lru_cache

from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError

# A SQLSTATE and nothing shaped like anything else.
#
# This shape check is the ONLY reason `sqlstate` is claimed incapable of
# carrying row content. Everything else here is checked against a set;
# this is checked against a pattern, over a value that comes from a
# driver attribute this application does not control. Nothing tested it.
#
# `\Z` rather than `$`, because `$` also matches just before a trailing
# newline -- so "23505\n" passed. Five characters means five.
#
# Enforced by tests/test_whitelist_only.py::test_a_sqlstate_carrying_row_content_is_refused.
_SQLSTATE = re.compile(r"^[0-9A-Z]{5}\Z")

# SQLite has no structured attributes at all: its driver exposes a
# message and nothing else. What is read out of that message is checked
# against this application's own schema before it is kept, so the value
# a person typed cannot become the value reported -- the output is
# drawn from a set fixed at import time, whatever the input says.
_SQLITE_CONSTRAINT = re.compile(
    r"(UNIQUE|CHECK|NOT NULL|FOREIGN KEY) constraint failed: ([A-Za-z0-9_.]+)"
)

# How far along `.orig` / `__cause__` / `__context__` to look for the
# driver's own exception. Bounded so a cycle or a deep wrapper cannot
# spin.
_MAX_DEPTH = 8

# SQLSTATE class 23 is integrity violation. Class 22 is data exception
# -- a bad number, a string too long -- which is a client error and not
# a conflict, and answering 409 for one told a caller a name was taken
# when it was not.
_INTEGRITY_CLASS = "23"

# Messages this application raises itself, from its own triggers.
#
# The whitelist forbids copying driver text. This does not copy it: it
# tests whether a fixed string of ours appears, and yields a member of
# this set or nothing. The output cannot be influenced by what anyone
# typed, which is the property that matters -- an extraction would
# return whatever was there, and a membership test returns one of these
# or None.
#
# Needed because the seal's third layer is a database trigger. It
# raises, the listener replaces the error with a whitelisted one, and
# with nothing carried across, the trigger firing became a 500 -- the
# seal is this product's core guarantee and its last layer stopped
# being recognisable.
#
# Enforced by tests/test_intent_seal.py::test_the_trigger_alone_answers_409.
RECOGNISED_MARKERS = frozenset({"intent_sealed"})


class SanitisedDatabaseError(Exception):
    """A database failure carrying only whitelisted fields.

    Refuses a cause and a context.

    `handle_error` returns this and SQLAlchemy raises it with
    `raise ... from original`, which sets `__cause__` *after* this
    object is built -- so clearing the attribute where the object is
    created cannot work, and did not. Every traceback renderer follows
    `__cause__`, so the driver's message, `DETAIL:` line and all, was
    printed by any unhandled error, by `sys.excepthook`, and by
    anything that called `traceback.format_exception`. `str()` of this
    object was clean the whole time, which is why a suite that asserted
    on the object never saw it.

    The properties below swallow the assignment. `raise ... from e`
    still runs; the cause simply does not stick.

    Enforced by tests/test_whitelist_only.py::test_a_chained_cause_cannot_be_attached.
    """

    def __init__(
        self,
        sqlstate: str | None,
        constraint: str | None,
        *,
        operation: str | None = None,
        marker: str | None = None,
    ) -> None:
        self.sqlstate = sqlstate
        self.constraint = constraint
        self.operation = operation
        # One of `RECOGNISED_MARKERS`, or nothing. Never free text.
        self.marker = marker if marker in RECOGNISED_MARKERS else None
        detail = ", ".join(
            part
            for part in (
                f"sqlstate {sqlstate}" if sqlstate else None,
                f"constraint {constraint}" if constraint else None,
                f"during {operation}" if operation else None,
            )
            if part
        )
        super().__init__(f"database error ({detail or 'no further detail'})")

    @property
    def __cause__(self):  # noqa: D105 -- the docstring is on the class
        return None

    @__cause__.setter
    def __cause__(self, value) -> None:
        return None

    @property
    def __context__(self):  # noqa: D105
        return None

    @__context__.setter
    def __context__(self, value) -> None:
        return None

    def fields(self) -> dict[str, str]:
        """Exactly what may be logged. Nothing here came from a message."""
        found = {}
        if self.sqlstate:
            found["sqlstate"] = self.sqlstate
        if self.constraint:
            found["constraint"] = self.constraint
        if self.operation:
            found["operation"] = self.operation
        if self.marker:
            found["marker"] = self.marker
        return found


@lru_cache(maxsize=1)
def known_identifiers() -> frozenset[str]:
    """Every name this application's own schema declares.

    Table names, constraint names, index names, and `table.column`.
    Read from the models rather than from a migration, because the
    models are what the running application uses.

    This is the whitelist a scraped name has to be a member of. An
    attacker can put `constraint "anything"` in a playbook name; they
    cannot put a name into this set, which is fixed when the process
    starts.

    Enforced by tests/test_whitelist_only.py::test_a_crafted_constraint_name_is_not_reported.
    """
    from ad_journal.db.models import Base

    names: set[str] = set()
    for table in Base.metadata.tables.values():
        names.add(table.name)
        for constraint in table.constraints:
            if constraint.name and isinstance(constraint.name, str):
                names.add(constraint.name)
        for index in table.indexes:
            if index.name:
                names.add(index.name)
        for column in table.columns:
            names.add(f"{table.name}.{column.name}")
    return frozenset(names)


def _chain(exception: BaseException):
    """The exception and what it wraps, driver-most last, bounded."""
    seen: set[int] = set()
    node: BaseException | None = exception
    depth = 0
    while node is not None and id(node) not in seen and depth < _MAX_DEPTH:
        seen.add(id(node))
        yield node
        nxt = getattr(node, "orig", None)
        if nxt is None:
            # `__cause__` on our own type answers None by design; on a
            # driver's wrapper it is how the real error is reached.
            nxt = node.__cause__ or node.__context__
        node = nxt if isinstance(nxt, BaseException) else None
        depth += 1


def _structured(exception: BaseException) -> tuple[str | None, str | None]:
    """(sqlstate, constraint) read from attributes, never from text.

    asyncpg puts `constraint_name` on its own exception class, which
    sits two levels under what SQLAlchemy raises -- `.orig` alone does
    not reach it, so a previous version of this module fell through to
    scraping on every PostgreSQL failure and the scrape path was the
    only one any test exercised.

    Enforced by tests/test_whitelist_only.py::test_where_each_dialect_supplies_its_constraint_name.
    """
    sqlstate: str | None = None
    constraint: str | None = None

    for node in _chain(exception):
        if sqlstate is None:
            raw = getattr(node, "sqlstate", None) or getattr(node, "pgcode", None)
            if raw is not None and _SQLSTATE.match(str(raw)):
                sqlstate = str(raw)
        if constraint is None:
            raw = getattr(node, "constraint_name", None)
            if raw is None:
                diagnostics = getattr(node, "diag", None)
                raw = getattr(diagnostics, "constraint_name", None)
            if raw:
                constraint = str(raw)

    return sqlstate, constraint


# Driver modules that expose no structured error fields at all.
_SQLITE_MODULES = ("sqlite3", "aiosqlite", "pysqlite")


def _is_sqlite(exception: BaseException) -> bool:
    """Whether this failure came from a SQLite driver.

    Read from the exception's own type rather than from what it says,
    so a message cannot claim to be from a dialect it is not.

    Enforced by tests/test_whitelist_only.py::test_the_message_fallback_is_only_for_sqlite.
    """
    for node in _chain(exception):
        module = type(node).__module__ or ""
        if module.split(".")[0] in _SQLITE_MODULES:
            return True
    return False


def _from_sqlite_message(exception: BaseException) -> str | None:
    """SQLite's only channel is its message, so read it -- then check it.

    Returns a name only when the name is one this schema declares. The
    message is never copied; it is used to *select* from a fixed set.
    """
    for node in _chain(exception):
        found = _SQLITE_CONSTRAINT.search(str(node))
        if not found:
            continue
        kind, target = found.group(1).lower(), found.group(2)
        if target in known_identifiers():
            return f"{kind}:{target}"
    return None


def describe(exception: BaseException) -> tuple[str | None, str | None]:
    """(sqlstate, constraint), both whitelisted.

    A constraint name is returned only when a driver supplied it as an
    attribute, or when a SQLite message named one this schema declares.
    Text a person typed cannot reach either answer.
    """
    sqlstate, constraint = _structured(exception)
    if constraint is not None:
        # Structured, but still checked: a name this schema does not
        # declare is not a name worth reporting, and the check costs a
        # set lookup.
        if constraint not in known_identifiers():
            constraint = None
    if constraint is None and _is_sqlite(exception):
        # Gated on the driver, not on "no structured fields arrived".
        #
        # The old condition was `constraint is None and sqlstate is
        # None`, which is true of a PostgreSQL *connection* failure as
        # well -- so a PostgreSQL error could fall through to reading
        # PostgreSQL's message, which is the one thing the whitelist
        # exists to stop. SQLite is the only driver with no structured
        # fields, so SQLite is what the fallback should be keyed on.
        constraint = _from_sqlite_message(exception)
    return sqlstate, constraint


def recognise(exception: BaseException) -> str | None:
    """A marker of ours, or nothing.

    Membership, not extraction. Whatever the driver says, the only
    things that can come out of this are members of
    `RECOGNISED_MARKERS`.

    Enforced by tests/test_whitelist_only.py::test_a_marker_cannot_be_anything_but_one_of_ours.
    """
    # Structured first, and on PostgreSQL that is the only channel.
    #
    # This substring-matched a marker against `str(node)`, and on
    # PostgreSQL that string includes the `DETAIL:` line carrying the
    # row. A playbook named "my intent_sealed setup" made every failure
    # look like the seal firing. The value could not be read out, but
    # the *decision* was entirely user-controlled -- and a genuine
    # 500-class failure answering a silent 409 is a worse outcome than
    # a leak of the name, because nothing records that it happened.
    #
    # The trigger now raises with `USING ERRCODE, CONSTRAINT`, so
    # PostgreSQL carries the marker in `constraint_name`, a field no
    # value can reach.
    for node in _chain(exception):
        named = getattr(node, "constraint_name", None)
        if named is None:
            diagnostics = getattr(node, "diag", None)
            named = getattr(diagnostics, "constraint_name", None)
        if named and str(named) in RECOGNISED_MARKERS:
            return str(named)

    # SQLite has no structured fields at all: `RAISE(ABORT, 'x')` gives
    # a message and nothing else. So the message is still read there --
    # but anchored to the whole message rather than searched within it,
    # so a value cannot contain the marker and decide the branch.
    #
    # Gated on the driver, for the same reason `describe` is: "no
    # structured field arrived" is also true of a PostgreSQL connection
    # failure, and reading PostgreSQL's message is what the whitelist
    # exists to stop. This half was left ungated when `describe` was
    # fixed.
    #
    # SQLite renders it as exactly the raised string, sometimes with a
    # driver prefix, so the comparison is against the stripped message
    # and each of its lines.
    if not _is_sqlite(exception):
        return None

    for node in _chain(exception):
        text = str(node).strip()
        candidates = {text, text.rsplit(":", 1)[-1].strip()}
        candidates |= {line.strip() for line in text.splitlines()}
        for marker in RECOGNISED_MARKERS:
            if marker in candidates:
                return marker
    return None


# The answer the degraded path gives, built once at import.
#
# The degraded path is reached when something has already failed in a
# way nothing anticipated, and `MemoryError` is squarely in that set --
# in which case constructing the replacement is precisely what fails
# next. A listener that raises does not decline quietly: SQLAlchemy
# raises an exception of its own with the original attached as
# `__cause__`, and the original is the one carrying the row. So the
# answer exists before it is needed and the handler allocates nothing.
#
# It is one shared object, which is the cost. Its traceback is cleared
# before it is handed back, so at most one failure's frames are ever
# attached to it, and its message is the same on every path that
# reaches it -- there is no per-failure state to confuse.
#
# Enforced by tests/test_whitelist_only.py::test_the_degraded_answer_is_not_built_on_the_degraded_path.
_EMPTY_REPLACEMENT = SanitisedDatabaseError(None, None)


def _replace(context) -> BaseException | None:
    """SQLAlchemy's `handle_error` hook.

    Returns a failure built from whitelisted fields. The original is
    not wrapped, not referenced and not quoted; it is dropped. The
    chaining SQLAlchemy performs afterwards does not stick, because
    `SanitisedDatabaseError` refuses a cause.

    Nothing in here may raise, and `BaseException` is the boundary
    rather than `Exception`. Measured against a real PostgreSQL server:
    with `except Exception`, a `KeyboardInterrupt` raised inside
    `describe` escapes this function and the driver's `DETAIL:` line --
    the row -- is in the rendered traceback. With `BaseException` it is
    not. `KeyboardInterrupt`, `SystemExit`, `MemoryError` and the
    `CancelledError` an async request gets on client disconnect all sit
    outside `Exception`, and the last two arrive by themselves rather
    than by someone pressing a key.

    Every line that can fail is inside the block, including the read of
    `context.original_exception` and the construction of the
    replacement. Both used to sit outside it: an attribute whose access
    raises, or a constructor that fails, would each have turned the
    defence off at the moment it was needed.

    A failure here still yields a sanitised error; it simply carries
    less. Empty is a safe answer and the original never is.

    Enforced by tests/test_whitelist_only.py::test_a_listener_that_cannot_describe_still_replaces
    and ::test_a_base_exception_does_not_escape_the_listener.
    """
    try:
        original = context.original_exception
        if original is None:
            return None
        sqlstate, constraint = describe(original)
        marker = recognise(original)
        return SanitisedDatabaseError(sqlstate, constraint, marker=marker)
    except BaseException:  # noqa: BLE001 -- see above; this may not propagate
        # One attribute store, no allocation. Without it the frames of
        # every previous degraded failure stay attached to the shared
        # object and accumulate.
        _EMPTY_REPLACEMENT.__traceback__ = None
        return _EMPTY_REPLACEMENT


class ListenerNotInstalled(RuntimeError):
    """`install` ran and the listener is not on the dispatch.

    Raised rather than worked around. An engine in this state answers a
    constraint violation with the driver's own exception, and on
    PostgreSQL that carries `DETAIL:  Key (name)=(<the value>)` -- the
    row this module exists to remove.

    The application builds one engine at startup, so this refuses to
    start rather than running a whole process lifetime with the primary
    defence absent. Fail-closed is the trade.

    Enforced by tests/test_whitelist_only.py::test_install_refuses_when_the_listener_does_not_take.
    """


def _installation_report(facts: dict) -> str:
    """The diagnostic, proven unable to carry a row.

    Every value here is read from objects that have just been handling
    row data, so "these are only booleans" is checked rather than
    assumed -- the type of each value is asserted before it can reach
    an exception message. A guard on the same module's log output could
    not fire for two rounds because it compared a raw value against
    escaped text; this one refuses anything that is not a primitive.

    Enforced by tests/test_whitelist_only.py::test_the_installation_report_cannot_carry_a_row.
    """
    for name, value in facts.items():
        assert isinstance(value, (bool, int, tuple)), (
            f"{name} is a {type(value).__name__}; the installation report "
            f"takes primitives only, so that it cannot carry row content"
        )
        if isinstance(value, tuple):
            assert all(isinstance(part, int) for part in value), name
    return ", ".join(f"{name}={value}" for name, value in facts.items())


def install(engine) -> None:
    """Attach the listener to one engine, and check that it took.

    Attached per engine rather than to the `Engine` class, so a test
    that wants the raw driver error can build an engine without it --
    and so nothing in this process is affected by an engine somebody
    else made.

    **The postcondition is the point.** This function used to call
    `event.contains` and, on a False answer, `event.listen`, and return
    without looking. Measured on run 37 of 40 full suite runs: it
    returned having attached nothing. `dialect._has_events` was False
    and the dispatch list was empty, three lines after the call, with
    the real function -- so the gate in `engine/base.py` skipped the
    dispatch entirely and the driver's error was raised with the row in
    it. Intermittent, PostgreSQL only, across three different tests and
    four rounds of wrong explanations.

    That makes this a defence that could silently decline, which is the
    round-eight rule applied to the one function the sweep missed: it
    trusted `event.contains` and never checked the thing it exists to
    do.

    It does not retry. A retry would make the symptom go away and take
    the cause with it.

    `_has_events` is private and is checked anyway, because it is the
    exact condition `Connection._handle_dbapi_exception` gates the
    dispatch on. Checking a public approximation of it would be
    checking something other than what decides.

    Enforced by tests/test_driver_redaction.py::test_a_driver_error_carries_no_row_content
    and tests/test_whitelist_only.py::test_install_refuses_when_the_listener_does_not_take.
    """
    import gc

    target = getattr(engine, "sync_engine", engine)

    dialect = target.dialect

    # The decision is made against the dispatch, never against
    # `event.contains`.
    #
    # Measured: `contains` answered True for a fresh engine that had
    # nothing attached, so `listen` was skipped and the engine ran
    # without the defence. SQLAlchemy keys registrations by
    # `(id(target), identifier, id(fn))` -- memory addresses -- and
    # removes them through a weakref callback on the dispatch
    # collection. An async engine holds greenlet and connection-pool
    # cycles, so that callback waits for the cyclic collector rather
    # than running at dispose; until it does, the key of a dead engine
    # answers for whatever the allocator puts at that address next.
    # Recorded at the moment of failure: contains_before=True,
    # listen_called=False, attached=0, registry_size=308,
    # gc_counts=(504, 0, 7).
    #
    # The dispatch list is the thing the dispatch loop reads, so it is
    # the thing to ask. `contains` is still recorded in the report
    # below, because which of the two disagreed is worth knowing.
    claimed_before = event.contains(target, "handle_error", _replace)
    listened = _replace not in list(dialect.dispatch.handle_error)
    if listened:
        event.listen(target, "handle_error", _replace, retval=True)
    claimed_after = event.contains(target, "handle_error", _replace)

    attached = list(dialect.dispatch.handle_error)
    if dialect._has_events and _replace in attached:
        return

    try:
        from sqlalchemy.event import registry as _registry

        registered = len(_registry._key_to_collection)
    except Exception:  # noqa: BLE001 -- a diagnostic, never the guarantee
        registered = -1

    raise ListenerNotInstalled(
        "the sanitising listener is not attached after install: "
        + _installation_report(
            {
                "contains_before": claimed_before,
                "contains_after": claimed_after,
                "listen_called": listened,
                "has_events": bool(dialect._has_events),
                "attached": len(attached),
                "target_id": id(target),
                "dialect_id": id(dialect),
                "registry_size": registered,
                "gc_counts": gc.get_count(),
            }
        )
    )


def is_integrity_error(exception: BaseException) -> bool:
    """Whether a sanitised failure was a constraint violation.

    The route layer catches this to answer 409 rather than 500.

    Class `23` only. This used to end with `return bool(constraint)`,
    so any failure that happened to carry a constraint name was read as
    a conflict -- and since the name was being scraped out of the
    message, a data-format failure (class `22`, a number that would not
    parse) answered `409 playbook_name_taken`. That told a caller a
    name was taken when nothing of the sort had happened.

    SQLite reports no SQLSTATE at all, so there a named constraint is
    the only signal there is.

    Enforced by tests/test_whitelist_only.py::test_a_data_format_failure_is_not_a_conflict.
    """
    if isinstance(exception, SanitisedDatabaseError):
        if exception.sqlstate:
            return exception.sqlstate.startswith(_INTEGRITY_CLASS)
        return exception.constraint is not None
    return isinstance(exception, DBAPIError) and "IntegrityError" in type(exception).__name__


__all__ = [
    "Engine",
    "RECOGNISED_MARKERS",
    "SanitisedDatabaseError",
    "describe",
    "install",
    "is_integrity_error",
    "known_identifiers",
    "recognise",
]
