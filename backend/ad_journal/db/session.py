"""Engine and session construction.

Async throughout. Sync SQLAlchemy under async FastAPI routes every query
through the anyio worker threadpool, which is the same failure class as
a blocking sleep inside a request: the pool is finite, and once it is
exhausted the process stops answering anything.

The `before_flush` seal guard is attached to the sessionmaker here, so
every session in the application carries it. Attaching it per-session at
the call site would mean a session created somewhere new silently has no
guard.
"""

from __future__ import annotations


from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import Session

from ad_journal.db import sanitise
from ad_journal.db.seal import guard_sealed_intents


def _register_sqlite_pragmas(engine: AsyncEngine) -> None:
    """SQLite needs telling to behave.

    Foreign keys are off by default, which would make every `ON DELETE
    RESTRICT` in the schema decorative. WAL and a busy timeout matter
    because two concurrent syncs writing at once is a case this
    application deliberately allows to happen.
    """

    @event.listens_for(engine.sync_engine, "connect")
    def _set_pragmas(dbapi_connection, _record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=5000")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.close()


def create_engine(database_url: str, *, echo: bool = False) -> AsyncEngine:
    """The engine, with bound parameters kept out of exception text.

    `hide_parameters=True` is the primary defence and the redaction
    filter is depth behind it. The filter alone was not enough: it
    matched `[parameters: ... ]` non-greedily, so a single `]` inside a
    value -- a playbook named `Breakout [tight]`, ordinary user data,
    no attacker anywhere -- ended the substitution inside the value and
    sent every remaining parameter to the log verbatim.

    Fixing the pattern fixes that instance. Not putting the values in
    the string at all fixes the class: there is then nothing in the
    exception for a pattern to get wrong.

    Enforced by tests/test_log_redaction.py::test_a_bracket_in_a_value_does_not_reach_the_log.
    """
    engine = create_async_engine(
        database_url, echo=echo, future=True, hide_parameters=True
    )

    # The driver's own message, replaced before it becomes an
    # exception. `hide_parameters` covers what SQLAlchemy attaches;
    # PostgreSQL puts the row in what the driver says -- `DETAIL: Key
    # (name)=(...) already exists`, and `DETAIL: Failing row contains
    # (...)` -- which neither of the other two defences touches.
    sanitise.install(engine)
    if engine.dialect.name == "sqlite":
        _register_sqlite_pragmas(engine)
    return engine


def create_sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    factory = async_sessionmaker(
        engine,
        expire_on_commit=False,
        autoflush=False,
    )
    # Registered once for the process, not once per call.
    #
    # `event.listen(Session, ...)` targets the class, so it applies to
    # every session in the process no matter which factory made it --
    # and calling this function twice registered the same listener
    # twice, so the guard ran N times over on every flush. Harmless in
    # behaviour, because the guard is idempotent, and wrong in a way
    # that grows: a test suite that builds an application per test was
    # adding a listener per test.
    #
    # Enforced by tests/test_intent_seal.py::test_the_flush_guard_is_registered_exactly_once.
    if not event.contains(Session, "before_flush", guard_sealed_intents):
        event.listen(Session, "before_flush", guard_sealed_intents)
    return factory


# `session_scope` and `ping` were here and nothing called either of
# them. A line trace of the whole suite over this package found them
# unexecuted, and a search of the repository found no caller at all --
# so they were not untested code, they were code. `get_session` in
# `ad_journal.api.deps` is the session dependency the application
# actually uses.
