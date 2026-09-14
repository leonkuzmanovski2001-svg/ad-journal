"""Alembic environment.

The database URL comes from the application's own settings, never from
`alembic.ini`. A URL in a committed file is a URL that eventually has a
password in it.
"""

from __future__ import annotations

import asyncio
import sys
import traceback
from logging.config import fileConfig

from alembic import context
from sqlalchemy.ext.asyncio import async_engine_from_config
from sqlalchemy.pool import NullPool

from ad_journal.config import Settings
from ad_journal.db import sanitise
from ad_journal.db.models import Base
from ad_journal.errors import install_excepthooks, install_redaction

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)


def _guard_output() -> None:
    """Two things the application does at startup that this never did.

    A migration is run by the deployed command in the README, and until
    now it ran with neither defence the application installs.

    Which part closes the leak was measured, twice, and both earlier
    answers were too broad.

    **The excepthook closes it, and within the hook it is the renderer
    that does the work.** Alembic's command line does not log an
    unhandled failure; the interpreter prints it through
    `sys.excepthook`, which no logging filter ever sees. Removing the
    hook -- with the filter still installed -- puts the row back on
    stderr. But the hook renders through `traceback.format_exception`,
    which asks for `__cause__` as an attribute and therefore gets None,
    so the cause is never emitted in the first place: making the
    hook's redaction a no-op changes nothing observable.

    So of the three things here, one is load-bearing. The renderer.
    `install_redaction` covers a migration that *logs* rather than
    raises, and the redaction inside the hook covers what a driver puts
    in a primary message. Both are depth and neither is claimed as more.

    `install_redaction` has to come after `fileConfig`, which has just
    replaced the logging configuration -- a filter attached before it
    is attached to handlers `fileConfig` then discards.

    The row survives into the traceback at all because SQLAlchemy
    re-raises with `newraise.with_traceback(exc_info[2]) from e`: the
    replacement carries the original's traceback even though it refuses
    the original as a cause.

    Enforced by tests/test_migration_output.py.
    """
    install_redaction()

    # One implementation, shared with the application's startup.
    #
    # This had its own copy, which is how the two drifted: the
    # application had no excepthook at all while a migration did. It
    # also kept a `previous` reference that nothing ever used -- dead,
    # and misleading, because chaining to the previous hook would hand
    # it the original exception and undo the point.
    install_excepthooks()


_guard_output()

target_metadata = Base.metadata


def _database_url() -> str:
    override = config.get_main_option("sqlalchemy.url", None)
    if override:
        return override
    # `_env_file` is left at its default so a local .env is honoured;
    # migrations are run by hand against a configured environment.
    return Settings().database_url.get_secret_value()


def _sync_url(url: str) -> str:
    """Alembic's offline mode renders SQL, so the async driver is irrelevant."""
    return url.replace("+aiosqlite", "").replace("+asyncpg", "+psycopg2")


def run_migrations_offline() -> None:
    context.configure(
        url=_sync_url(_database_url()),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        render_as_batch=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def _run(connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
        # SQLite cannot ALTER most things in place; batch mode rebuilds
        # the table instead. Without it, the first migration that
        # changes a constraint fails only on the development database.
        render_as_batch=connection.dialect.name == "sqlite",
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    section = config.get_section(config.config_ini_section, {})
    section["sqlalchemy.url"] = _database_url()
    # Both of the application's defences against putting row content in
    # a log, because a migration is the one place most likely to hit a
    # constraint against data that is already there. Adding a UNIQUE
    # index over a column with duplicates in it fails with the
    # duplicated value in the message; on PostgreSQL that is the row.
    #
    # This engine had neither. It is built by Alembic rather than by
    # `ad_journal.db.session`, so `hide_parameters` was never set on it
    # and `sanitise.install` was never called for it.
    #
    # Enforced by tests/test_alembic_engine.py.
    engine = async_engine_from_config(
        section,
        prefix="sqlalchemy.",
        poolclass=NullPool,
        hide_parameters=True,
    )
    sanitise.install(engine)
    async with engine.connect() as connection:
        await connection.run_sync(_run)
    await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
