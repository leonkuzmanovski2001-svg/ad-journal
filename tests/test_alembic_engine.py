"""The engine Alembic builds is not the engine the application builds.

`ad_journal.db.session` sets `hide_parameters=True` and installs the
`handle_error` listener. Alembic builds its own engine from
`alembic.ini`, through `async_engine_from_config`, and had neither --
so the one place most likely to hit a constraint against data that is
already in the database was the one place with no defence at all.

Adding a UNIQUE index to a column that has duplicates in it fails with
the duplicated value in the driver's message. That is a row, and a
migration failure is written to a terminal and usually to a file.

Every test here runs a real migration through the repository's own
`env.py`, on both dialects.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
import sqlalchemy
from sqlalchemy.ext.asyncio import create_async_engine
from alembic import command
from alembic.config import Config

from ad_journal.errors import redact_sql_from
from dialects import every_dialect_async  # noqa: F401
from hostile import CANARY

REPO = Path(__file__).resolve().parent.parent

# A value that would be in the failure message if nothing removed it.
DUPLICATE = f"İstanbul-{CANARY}-migration"

MIGRATION = '''"""A migration that fails against data already in the table.

Revision ID: 0000deadbeef
Revises:
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0000deadbeef"
down_revision = None
branch_labels = None
depends_on = None

VALUE = {value!r}


def upgrade() -> None:
    op.create_table(
        "leaky",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(length=80), nullable=False),
    )
    op.bulk_insert(
        sa.table("leaky", sa.column("id", sa.Integer), sa.column("name", sa.String)),
        [{{"id": 1, "name": VALUE}}, {{"id": 2, "name": VALUE}}],
    )
    # Fails: the column has duplicates. PostgreSQL names the duplicated
    # value in DETAIL, which is the row.
    op.create_index("uq_leaky_name", "leaky", ["name"], unique=True)


def downgrade() -> None:
    op.drop_table("leaky")
'''


# A migration whose FAILING statement carries bound parameters.
#
# The one above fails on `CREATE UNIQUE INDEX`, which has no parameters
# at all -- so `hide_parameters` has nothing to hide there, and a
# mutation run correctly reported removing it as changing nothing. Here
# the constraint exists before the insert, so the statement that fails
# is the insert, with the row bound to it.
MIGRATION_WITH_PARAMETERS = '''"""A migration whose failing statement carries the row.

Revision ID: 0000cafebabe
Revises:
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0000cafebabe"
down_revision = None
branch_labels = None
depends_on = None

VALUE = {value!r}

TABLE = sa.table("bound", sa.column("id", sa.Integer), sa.column("name", sa.String))


def upgrade() -> None:
    op.create_table(
        "bound",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(length=80), nullable=False, unique=True),
    )
    op.bulk_insert(TABLE, [{{"id": 1, "name": VALUE}}])
    # The constraint is already there, so this insert is the statement
    # that fails, and the row is bound to it.
    op.bulk_insert(TABLE, [{{"id": 2, "name": VALUE}}])


def downgrade() -> None:
    op.drop_table("bound")
'''


def _config(tmp_path: Path, url: str, migration: str = "") -> Config:
    """Alembic pointed at the repository's real env.py and a made-up migration.

    `script_location` stays on the repository so the `env.py` under
    test is the one that ships. Only the versions directory is
    replaced.
    """
    versions = tmp_path / "versions"
    versions.mkdir()
    (versions / "0000_failing.py").write_text(
        (migration or MIGRATION).format(value=DUPLICATE), encoding="utf-8"
    )

    config = Config()
    config.set_main_option("script_location", str(REPO / "backend" / "alembic"))
    config.set_main_option("version_locations", str(versions))
    config.set_main_option("sqlalchemy.url", url)
    config.set_main_option("path_separator", "os")
    return config


def _failure(tmp_path: Path, url: str, migration: str = "") -> Exception:
    with pytest.raises(Exception) as caught:  # noqa: PT011 -- the error is the subject
        command.upgrade(_config(tmp_path, url, migration), "head")
    return caught.value


def test_a_failing_migration_carries_no_row_content(
    tmp_path, every_dialect_async
) -> None:
    error = _failure(tmp_path, every_dialect_async)
    rendered = f"{error!r} {error}"
    assert DUPLICATE not in rendered, rendered[:600]
    assert "DETAIL" not in rendered


def test_the_migration_really_does_fail(tmp_path, every_dialect_async) -> None:
    """The control: a migration that succeeded would leak nothing either."""
    error = _failure(tmp_path, every_dialect_async)
    assert error is not None

    described = f"{error}"

    # What an operator gets, under the whitelist.
    #
    # This used to assert the index name `uq_leaky_name` appears, which
    # it did -- scraped out of the driver's message. Nothing is scraped
    # now, and `leaky` is a table invented by this test rather than one
    # `Base.metadata` declares, so no name is reported for it. That is
    # the trade the whitelist makes and it is deliberate: a name that
    # cannot be checked against the schema is a name that might be a
    # value.
    #
    # On PostgreSQL the SQLSTATE still arrives, which is enough to say
    # what kind of failure it was. On SQLite there is no SQLSTATE at
    # all, so a migration against a table outside the schema reports
    # only that a database error occurred.
    assert "database error" in described
    if every_dialect_async.startswith("postgresql"):
        assert getattr(error, "sqlstate", None), (
            f"not even a SQLSTATE survived: {described}"
        )
    assert DUPLICATE not in described


def test_the_deployed_dialect_would_have_leaked_it(
    tmp_path, every_dialect_async
) -> None:
    """Without a defence, the value is in the message. Observed, not assumed.

    The same statements, on a plain engine with nothing installed. If
    this stops finding the value on PostgreSQL, the defence above is no
    longer being tested for anything.
    """
    # The async driver, because it is the one that ships. A sync
    # PostgreSQL URL would need psycopg2, which this application does
    # not install, and testing a driver it does not use would be the
    # same mistake this module exists to correct.
    async def provoke() -> Exception:
        engine = create_async_engine(every_dialect_async, future=True)
        try:
            async with engine.begin() as connection:
                await connection.execute(
                    sqlalchemy.text("DROP TABLE IF EXISTS leaky")
                )
                await connection.execute(
                    sqlalchemy.text(
                        "CREATE TABLE leaky (id INTEGER PRIMARY KEY, "
                        "name VARCHAR(80) NOT NULL)"
                    )
                )
                for identifier in (1, 2):
                    await connection.execute(
                        sqlalchemy.text("INSERT INTO leaky VALUES (:id, :name)"),
                        {"id": identifier, "name": DUPLICATE},
                    )
            try:
                async with engine.begin() as connection:
                    await connection.execute(
                        sqlalchemy.text(
                            "CREATE UNIQUE INDEX uq_leaky_name ON leaky (name)"
                        )
                    )
            except Exception as problem:  # noqa: BLE001 -- it is the subject
                return problem
            raise AssertionError("the index was created despite duplicates")
        finally:
            await engine.dispose()

    raw = str(asyncio.run(provoke()))
    if every_dialect_async.startswith("postgresql"):
        assert DUPLICATE in raw, (
            "PostgreSQL no longer names the duplicated value, so the "
            "migration test above is not proving anything"
        )
    else:
        assert DUPLICATE not in raw


def test_offline_mode_is_not_covered_by_this(tmp_path) -> None:
    """Stated rather than left for someone to discover.

    `--sql` renders a migration script with `literal_binds=True`, which
    writes values into the SQL text on purpose -- that is what an
    offline migration is. Nothing here defends that, and nothing can:
    the values are the output.
    """
    source = (REPO / "backend" / "alembic" / "env.py").read_text(encoding="utf-8")
    assert "literal_binds=True" in source, (
        "offline mode no longer renders literal values, so this warning is "
        "stale and the docstring above should go"
    )


# ══════════════════════════════════════════════════════════════════════
#  Each layer on its own
# ══════════════════════════════════════════════════════════════════════
#
# The engine carries two defences and they hide each other. Removing
# `hide_parameters=True` changed nothing observable, because the
# listener had already replaced the exception before SQLAlchemy could
# attach a parameter block -- so a full mutation run reported it as a
# defence with no test behind it, correctly.
#
# The listener is stood down here so the other layer is the only thing
# left. That is also the real configuration for anything that builds an
# engine from `alembic.ini` without importing this application.


def test_the_migration_engine_hides_parameters_without_the_listener(
    tmp_path, every_dialect_async, monkeypatch
) -> None:
    """`hide_parameters=True`, measured with nothing in front of it."""
    from ad_journal.db import sanitise as sanitise_module

    monkeypatch.setattr(sanitise_module, "install", lambda engine: None)

    error = _failure(tmp_path, every_dialect_async, MIGRATION_WITH_PARAMETERS)
    rendered = f"{error!r} {error}"

    # What this layer can and cannot do, stated exactly.
    #
    # `hide_parameters` governs the block SQLAlchemy attaches. It has
    # no reach into what the driver itself said, and on PostgreSQL the
    # driver names the value in `DETAIL:` -- which is the whole reason
    # the listener exists and why the filter keeps a rule for those
    # lines. So the driver's own lines are removed here before looking,
    # and what is left is SQLAlchemy's contribution alone.
    without_driver_lines = "".join(
        line
        for line in rendered.splitlines(keepends=True)
        if not line.lstrip().startswith(("DETAIL:", "HINT:", "CONTEXT:"))
    )
    assert DUPLICATE not in without_driver_lines, (
        f"SQLAlchemy attached the bound parameters: {without_driver_lines[:500]}"
    )
    assert "[parameters:" not in rendered or "hidden" in rendered, (
        f"a parameter block was attached in full: {rendered[:500]}"
    )

    # And the layer above does reach the driver's lines, so the two
    # together leave nothing.
    assert DUPLICATE not in redact_sql_from(rendered), (
        "the driver's own lines survived redaction as well, so nothing is "
        "keeping this row out of a log"
    )


def test_standing_the_listener_down_really_does_stand_it_down(
    tmp_path, every_dialect_async, monkeypatch
) -> None:
    """The control for the test above.

    If the patch did not take, that test would be measuring the
    listener again and would pass for the wrong reason.
    """
    from ad_journal.db import sanitise as sanitise_module

    monkeypatch.setattr(sanitise_module, "install", lambda engine: None)
    error = _failure(tmp_path, every_dialect_async, MIGRATION_WITH_PARAMETERS)
    assert not isinstance(error, sanitise_module.SanitisedDatabaseError), (
        "the listener was still installed, so the layer under test was "
        "never the only one standing"
    )
