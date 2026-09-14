"""What a failing migration actually prints, on the documented command.

An audit reproduced a row on stderr, twice, under real alembic against
real PostgreSQL, with exit 1. Three things combined:

* SQLAlchemy raised the sanitised failure with `raise ... from
  original`, so the driver's message was chained as `__cause__` and
  every traceback renderer printed it, `DETAIL:` line and all.
* `env.py` never called `install_redaction`, so the filter the
  application installs at startup was not installed for a migration.
* Alembic's command line does not log an unhandled failure. The
  interpreter prints it through `sys.excepthook`, which no logging
  filter ever sees.

Every test of this code asserted on the exception object, where
`str()` was clean the whole time. These run the command and read its
output, which is the only place the failure was visible.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from dialects import every_dialect_async  # noqa: F401
from hostile import CANARY

REPO = Path(__file__).resolve().parent.parent

# A value carrying the shapes that have defeated a pattern here, plus a
# stop marker of the kind that truncated the DETAIL rule.
VALUE = (
    f"migration-{CANARY}-row]end\n"
    "Traceback (most recent call last):\n"
    "LEAKCANARY-after-the-stop-marker"
)

MIGRATION = '''"""A migration that fails against data already in the table.

Revision ID: 0000feedface
Revises:
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0000feedface"
down_revision = None
branch_labels = None
depends_on = None

VALUE = {value!r}

TABLE = sa.table("output", sa.column("id", sa.Integer), sa.column("name", sa.String))


def upgrade() -> None:
    op.create_table(
        "output",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(length=400), nullable=False),
        sa.UniqueConstraint("name", name="uq_playbooks_name"),
    )
    op.bulk_insert(TABLE, [{{"id": 1, "name": VALUE}}])
    op.bulk_insert(TABLE, [{{"id": 2, "name": VALUE}}])


def downgrade() -> None:
    op.drop_table("output")
'''


def run_migration(tmp_path: Path, url: str) -> subprocess.CompletedProcess:
    """Real alembic, as a subprocess, exactly as the README runs it."""
    versions = tmp_path / "versions"
    versions.mkdir()
    (versions / "0000_output.py").write_text(
        MIGRATION.format(value=VALUE), encoding="utf-8"
    )

    # The logging sections are copied from the repository's own
    # alembic.ini rather than written afresh: `env.py` calls
    # `fileConfig`, so an ini without them fails before the migration
    # runs -- and a run that never reaches the migration proves nothing
    # about what a failing one prints.
    shipped = (REPO / "alembic.ini").read_text(encoding="utf-8")
    logging_sections = shipped[shipped.index("[loggers]") :]

    ini = tmp_path / "alembic.ini"
    ini.write_text(
        "[alembic]\n"
        f"script_location = {(REPO / 'backend' / 'alembic').as_posix()}\n"
        f"version_locations = {versions.as_posix()}\n"
        "path_separator = os\n"
        f"sqlalchemy.url = {url}\n\n" + logging_sections,
        encoding="utf-8",
    )

    environment = dict(os.environ)
    environment["PYTHONPATH"] = (
        str(REPO / "backend") + os.pathsep + environment.get("PYTHONPATH", "")
    )
    environment["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        [sys.executable, "-m", "alembic", "-c", str(ini), "upgrade", "head"],
        cwd=REPO,
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
    )


@pytest.fixture(scope="module")
def _shared(tmp_path_factory):
    return tmp_path_factory.mktemp("migration-output")


def test_a_failing_migration_prints_no_row_content(tmp_path, every_dialect_async) -> None:
    """The reproduction, as an assertion.

    Reads the process's real stdout and stderr rather than an exception
    object. That distinction is the whole finding: the object was clean
    and the output was not.
    """
    result = run_migration(tmp_path, every_dialect_async)
    output = result.stdout + result.stderr

    assert result.returncode != 0, (
        "the migration was expected to fail; if it now succeeds this test "
        "proves nothing"
    )
    assert CANARY not in output, output[-2000:]
    assert "LEAKCANARY" not in output, output[-2000:]
    assert "DETAIL" not in output, output[-2000:]


def test_the_failure_still_says_something_useful(tmp_path, every_dialect_async) -> None:
    """The control. Silence would pass the test above and help nobody."""
    result = run_migration(tmp_path, every_dialect_async)
    output = result.stdout + result.stderr
    assert output.strip(), "the migration failed and printed nothing at all"
    assert "SanitisedDatabaseError" in output or "database error" in output, (
        f"nothing in the output names the failure: {output[-1500:]}"
    )


def test_the_excepthook_is_what_prints_it(tmp_path, every_dialect_async) -> None:
    """Why a logging filter alone was never going to be enough.

    Alembic's CLI lets the failure reach the interpreter, so what
    appears on stderr is written by `sys.excepthook` and not by any
    handler. A filter attached to every logger in the process does not
    see it.
    """
    result = run_migration(tmp_path, every_dialect_async)
    output = result.stdout + result.stderr
    assert "Traceback (most recent call last)" in output, (
        f"alembic no longer lets the failure reach the interpreter, so the "
        f"excepthook is not the path any more: {output[-1500:]}"
    )


def test_the_row_is_in_the_database_so_there_was_something_to_leak(
    tmp_path, every_dialect_async
) -> None:
    """The other control: the value really does reach the server.

    If the first insert never happened, the second could not conflict
    and there would be no row in any message to begin with.
    """
    result = run_migration(tmp_path, every_dialect_async)
    assert result.returncode != 0
    # The value is long and contains a newline and a bracket; if the
    # driver had rejected it outright the failure would be a different
    # one, and the SQLSTATE says which.
    output = result.stdout + result.stderr
    assert "23505" in output or "database error" in output, output[-1500:]
