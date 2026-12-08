"""The schema, and the guarantee that it ships empty.

The most important test in this file is the one asserting that every
string literal in every migration is accounted for. Reading a migration
and not noticing a stray symbol is easy; enumerating its literals and
requiring each to be a table name, a column name, a constraint name, a
fixed-vocabulary label or a listed SQL fragment is not.
"""

from __future__ import annotations

import ast
import re
import sqlite3
from datetime import UTC, datetime
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import Enum as sa_Enum
from sqlalchemy import create_engine, inspect

from ad_journal.db import enums
from ad_journal.db.models import Base

REPO = Path(__file__).resolve().parent.parent
MIGRATIONS = sorted((REPO / "backend" / "alembic" / "versions").glob("*.py"))


# ══════════════════════════════════════════════════════════════════════
#  Fixed vocabularies
# ══════════════════════════════════════════════════════════════════════


def test_there_are_exactly_twelve_mistakes() -> None:
    """Twelve, as the interface copy promises.

    The count is the point: a vocabulary that grows produces a hundred
    categories with one trade each, which answers no question.
    """
    assert len(enums.Mistake) == 12


def test_grades_are_a_to_f() -> None:
    assert [g.value for g in enums.Grade] == ["A", "B", "C", "D", "F"]


def test_vocabulary_sizes_are_pinned() -> None:
    """Changing one of these is a migration, so it should be deliberate."""
    assert len(enums.ExitReason) == 7
    assert len(enums.Emotion) == 6
    assert len(enums.FollowedPlan) == 3
    assert len(enums.MovedStop) == 3
    assert len(enums.Sizing) == 3


def test_every_enum_has_a_pinned_type_name() -> None:
    """A model and a migration must not disagree about what a type is called."""
    import enum as _enum

    declared = {
        obj
        for obj in vars(enums).values()
        if isinstance(obj, type) and issubclass(obj, _enum.Enum) and obj is not _enum.Enum
    }
    missing = {e.__name__ for e in declared} - {
        e.__name__ for e in enums.ENUM_TYPE_NAMES
    }
    assert not missing, f"enums without a pinned type name: {sorted(missing)}"


def test_enum_labels_are_unique_within_each_vocabulary() -> None:
    for enum_class in enums.ENUM_TYPE_NAMES:
        labels = [m.value for m in enum_class]
        assert len(labels) == len(set(labels)), enum_class.__name__


def test_sync_error_codes_are_a_closed_set_of_slugs() -> None:
    """No column anywhere can hold an exception string.

    Every failure has to be mapped onto one of these before it can be
    recorded, and the mapping is where a message carrying a token gets
    dropped instead of stored.
    """
    for code in enums.SyncErrorCode:
        assert re.fullmatch(r"[a-z_]+", code.value), code
        assert len(code.value) <= 30


# ══════════════════════════════════════════════════════════════════════
#  No seed data, anywhere, ever
# ══════════════════════════════════════════════════════════════════════


def test_there_is_at_least_one_migration() -> None:
    """A file that scans nothing reports nothing wrong."""
    assert MIGRATIONS, "found no migrations to check"


@pytest.mark.parametrize("path", MIGRATIONS, ids=lambda p: p.name)
def test_no_migration_inserts_a_row(path: Path) -> None:
    """Zero seed data. No playbook, no starter strategy, no example trade.

    A new install starts with an empty playbook list and an empty state
    inviting the first one. A journal pre-filled with someone else's
    setups is worse than an empty one: it invites filing your trades
    under a label that does not describe them.
    """
    source = path.read_text(encoding="utf-8")
    forbidden = [
        "bulk_insert",
        "INSERT INTO",
        "insert into",
        ".insert(",
        "executemany",
    ]
    found = [needle for needle in forbidden if needle in source]
    assert not found, f"{path.name} appears to seed data: {found}"


def test_the_schema_has_no_default_rows(tmp_path: Path) -> None:
    """Run the real migration and count. The structural check above can
    be fooled by a clever enough insert; this cannot."""
    database = tmp_path / "empty.db"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "alembic",
            "upgrade",
            "head",
        ],
        cwd=REPO,
        capture_output=True,
        text=True,
        env={
            "PATH": "",
            "SYSTEMROOT": "C:\\Windows",
            "ALLOW_INSECURE_LOCAL": "1",
            "DATABASE_URL": f"sqlite+aiosqlite:///{database.as_posix()}",
        },
    )
    assert result.returncode == 0, result.stderr

    connection = sqlite3.connect(database, timeout=30)
    try:
        tables = [
            name
            for (name,) in connection.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type='table' AND name <> 'alembic_version'"
            )
        ]
        assert tables, "the migration created no tables"
        for table in tables:
            count = connection.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
            assert count == 0, f"{table} contains {count} seeded row(s)"
    finally:
        connection.close()


# ══════════════════════════════════════════════════════════════════════
#  Every literal in a migration is accounted for
# ══════════════════════════════════════════════════════════════════════

# SQL fragments that appear in CHECK constraints and server defaults.
# Listed one by one rather than matched by a pattern, so that adding a
# constraint means adding a line here and having it read.
ALLOWED_SQL_FRAGMENTS = {
    "(CURRENT_TIMESTAMP)",
    "(sealed_at IS NULL) = (sealed_by_execution_id IS NULL)",
    "(status = 'sealed') = (sealed_at IS NOT NULL)",
    "adherence IS NULL OR adherence BETWEEN 1 AND 5",
    "closed_at IS NULL OR closed_at >= opened_at",
    "conviction BETWEEN 1 AND 5",
    "energy IS NULL OR energy BETWEEN 1 AND 5",
    "hue_index >= 0",
    "id = 1",
    "length(trim(name)) > 0",
    "length(trim(thesis)) > 0",
    "multiplier > 0",
    "price >= 0",
    "quantity > 0",
    "quantity_opened > 0",
    "sleep_hours IS NULL OR sleep_hours BETWEEN 0 AND 24",
    "unplanned_trades IS NULL OR unplanned_trades >= 0",
}

ALLOWED_KEYWORDS = {"CASCADE", "RESTRICT", "SET NULL", "NO ACTION"}


def _schema_vocabulary() -> set[str]:
    """Every name the schema legitimately mentions."""
    known: set[str] = set()
    for table in Base.metadata.tables.values():
        known.add(table.name)
        for column in table.columns:
            known.add(column.name)
            known.add(f"{table.name}.{column.name}")
        for constraint in table.constraints:
            if constraint.name:
                known.add(str(constraint.name))
        for index in table.indexes:
            if index.name:
                known.add(index.name)
    for enum_class, type_name in enums.ENUM_TYPE_NAMES.items():
        known.add(type_name)
        for member in enum_class:
            known.add(member.value)
    return known


def _literals_excluding_docstrings(source: str) -> set[str]:
    tree = ast.parse(source)
    docstrings: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            body = getattr(node, "body", [])
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)
            ):
                docstrings.add(id(body[0].value))
    return {
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstrings
    }


@pytest.mark.parametrize("path", MIGRATIONS, ids=lambda p: p.name)
def test_every_migration_literal_is_accounted_for(path: Path) -> None:
    """No stray symbol, strategy name, or prose can hide in a migration.

    Anything that is not a schema name, a fixed-vocabulary label, a
    listed SQL fragment, a foreign key target or the revision identifier
    fails this test by name.
    """
    literals = _literals_excluding_docstrings(path.read_text(encoding="utf-8"))
    known = _schema_vocabulary() | ALLOWED_SQL_FRAGMENTS | ALLOWED_KEYWORDS

    revision_id = re.compile(r"^[0-9a-f]{8,32}$")

    unaccounted = sorted(
        literal
        for literal in literals
        if literal not in known and not revision_id.match(literal)
    )
    assert not unaccounted, (
        f"{path.name} contains string literals that are not part of the schema: "
        f"{unaccounted}"
    )


@pytest.mark.parametrize("path", MIGRATIONS, ids=lambda p: p.name)
def test_the_literal_check_is_actually_examining_something(path: Path) -> None:
    """A check that inspects nothing approves everything.

    The initial schema names every table; a later, additive migration
    names a handful of columns, and is held to a floor in proportion.
    """
    floor = 50 if path.name.startswith("0001_") else 20
    assert len(_literals_excluding_docstrings(path.read_text(encoding="utf-8"))) > floor


def test_the_literal_check_would_catch_a_planted_string(tmp_path: Path) -> None:
    """The negative control.

    Without this, the check above passes on an empty file, on a parse
    failure, and on a vocabulary that accidentally contains everything.
    """
    planted = tmp_path / "0002_planted.py"
    planted.write_text(
        'def upgrade():\n    op.execute("INSERT INTO playbooks (name) VALUES (\'A Setup Name\')")\n',
        encoding="utf-8",
    )
    literals = _literals_excluding_docstrings(planted.read_text(encoding="utf-8"))
    known = _schema_vocabulary() | ALLOWED_SQL_FRAGMENTS | ALLOWED_KEYWORDS
    unaccounted = [literal for literal in literals if literal not in known]
    assert unaccounted, "the literal check failed to notice a planted string"


# ══════════════════════════════════════════════════════════════════════
#  The schema matches the models
# ══════════════════════════════════════════════════════════════════════


def test_the_migration_produces_the_model_schema(tmp_path: Path) -> None:
    """A migration that has drifted from the models is a migration that
    works until the first query against the column it forgot."""
    from_models = tmp_path / "models.db"
    engine = create_engine(f"sqlite:///{from_models.as_posix()}", future=True)
    Base.metadata.create_all(engine)

    inspector = inspect(engine)
    model_tables = set(inspector.get_table_names())
    engine.dispose()

    migrated = tmp_path / "migrated.db"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "alembic",
            "upgrade",
            "head",
        ],
        cwd=REPO,
        capture_output=True,
        text=True,
        env={
            "PATH": "",
            "SYSTEMROOT": "C:\\Windows",
            "ALLOW_INSECURE_LOCAL": "1",
            "DATABASE_URL": f"sqlite+aiosqlite:///{migrated.as_posix()}",
        },
    )
    assert result.returncode == 0, result.stderr

    connection = sqlite3.connect(migrated, timeout=30)
    try:
        migrated_tables = {
            name
            for (name,) in connection.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type='table' AND name <> 'alembic_version'"
            )
        }
    finally:
        connection.close()

    assert migrated_tables == model_tables


def test_the_seal_triggers_exist_after_migrating(tmp_path: Path) -> None:
    """The guarantee is only real if the migration actually installs it."""
    database = tmp_path / "triggers.db"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "alembic",
            "upgrade",
            "head",
        ],
        cwd=REPO,
        capture_output=True,
        text=True,
        env={
            "PATH": "",
            "SYSTEMROOT": "C:\\Windows",
            "ALLOW_INSECURE_LOCAL": "1",
            "DATABASE_URL": f"sqlite+aiosqlite:///{database.as_posix()}",
        },
    )
    assert result.returncode == 0, result.stderr

    connection = sqlite3.connect(database, timeout=30)
    try:
        found = {
            name
            for (name,) in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger'"
            )
        }
    finally:
        connection.close()

    assert "trg_intents_sealed_immutable" in found
    assert "trg_intents_sealed_no_delete" in found


# ══════════════════════════════════════════════════════════════════════
#  The vocabularies are enforced by the database, not only by Python
# ══════════════════════════════════════════════════════════════════════


def _migrate(tmp_path: Path, name: str) -> Path:
    database = tmp_path / name
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=REPO,
        capture_output=True,
        text=True,
        env={
            "PATH": "",
            "SYSTEMROOT": "C:\\Windows",
            "ALLOW_INSECURE_LOCAL": "1",
            "DATABASE_URL": f"sqlite+aiosqlite:///{database.as_posix()}",
        },
    )
    assert result.returncode == 0, result.stderr
    return database


def test_the_database_rejects_a_value_outside_a_vocabulary(tmp_path: Path) -> None:
    """SQLAlchemy's `create_constraint` defaults to False.

    Without it set explicitly, a dialect with no native enum type gets a
    bare VARCHAR: the development database accepts any string while
    production rejects it, and the vocabulary is fixed in only one of
    the two places it is supposed to be fixed. This is pinned because it
    fails silently and looks identical in the model either way.
    """
    connection = sqlite3.connect(_migrate(tmp_path, "vocab.db"), timeout=30)
    try:
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "INSERT INTO intents (symbol, side, sec_type, thesis, conviction, "
                "emotion, on_plan_preopen, status, created_at, updated_at) "
                "VALUES ('ZZALFA', 'LONG', 'OPT', 'x', 3, 'Euphoric', 1, 'armed', "
                "'2031-01-01', '2031-01-01')"
            )
            connection.commit()
    finally:
        connection.close()


def test_the_database_rejects_an_invented_direction(tmp_path: Path) -> None:
    connection = sqlite3.connect(_migrate(tmp_path, "direction.db"), timeout=30)
    try:
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "INSERT INTO intents (symbol, side, sec_type, thesis, conviction, "
                "emotion, on_plan_preopen, status, created_at, updated_at) "
                "VALUES ('ZZALFA', 'SIDEWAYS', 'OPT', 'x', 3, 'Calm', 1, 'armed', "
                "'2031-01-01', '2031-01-01')"
            )
            connection.commit()
    finally:
        connection.close()


def test_the_database_accepts_a_value_inside_the_vocabulary(tmp_path: Path) -> None:
    """The negative control: the constraint is not rejecting everything."""
    connection = sqlite3.connect(_migrate(tmp_path, "accepts.db"), timeout=30)
    try:
        connection.execute(
            "INSERT INTO intents (symbol, side, sec_type, thesis, conviction, "
            "emotion, on_plan_preopen, status, created_at, updated_at) "
            "VALUES ('ZZALFA', 'LONG', 'OPT', 'x', 3, 'Calm', 1, 'armed', "
            "'2031-01-01', '2031-01-01')"
        )
        connection.commit()
    finally:
        connection.close()


def test_every_enum_column_carries_a_check_on_sqlite(tmp_path: Path) -> None:
    """Enumerated, so a new enum column cannot arrive unconstrained."""
    connection = sqlite3.connect(_migrate(tmp_path, "allchecks.db"), timeout=30)
    try:
        schema = {
            name: sql
            for (name, sql) in connection.execute(
                "SELECT name, sql FROM sqlite_master WHERE type='table' AND sql IS NOT NULL"
            )
        }
    finally:
        connection.close()

    missing: list[str] = []
    for table in Base.metadata.tables.values():
        for column in table.columns:
            if not isinstance(column.type, sa_Enum):
                continue
            sql = schema.get(table.name, "")
            if f"{column.name} IN (" not in sql:
                missing.append(f"{table.name}.{column.name}")
    assert not missing, f"enum columns with no CHECK constraint: {missing}"


def test_enum_columns_carry_a_check_when_built_from_the_models(tmp_path: Path) -> None:
    """Built by `create_all`, not by the migration.

    The test above reads the schema the migration produces, which was
    generated once and committed -- so turning `create_constraint` off
    in the models leaves that file untouched and the test passing. A
    mutation run walked straight through it.

    `create_all` is what the test fixtures use and what any future
    autogenerated migration would be derived from, so this asserts the
    models' own metadata carries the constraints.
    """
    from sqlalchemy import create_engine as _create_engine

    database = tmp_path / "from-models.db"
    engine = _create_engine(f"sqlite:///{database.as_posix()}", future=True)
    Base.metadata.create_all(engine)
    engine.dispose()

    connection = sqlite3.connect(database, timeout=30)
    try:
        schema = {
            name: sql
            for (name, sql) in connection.execute(
                "SELECT name, sql FROM sqlite_master WHERE type='table' AND sql IS NOT NULL"
            )
        }
    finally:
        connection.close()

    checked = 0
    missing: list[str] = []
    for table in Base.metadata.tables.values():
        for column in table.columns:
            if not isinstance(column.type, sa_Enum):
                continue
            checked += 1
            if f"{column.name} IN (" not in schema.get(table.name, ""):
                missing.append(f"{table.name}.{column.name}")

    assert checked >= 10, f"only {checked} enum column(s) examined"
    assert not missing, (
        f"enum columns the models declare without a CHECK: {missing}. "
        f"SQLAlchemy's default is create_constraint=False, which leaves "
        f"the vocabularies fixed on Postgres and open on SQLite."
    )


def test_an_invalid_vocabulary_value_is_refused_by_a_model_built_schema(tmp_path: Path) -> None:
    """The behavioural half: the constraint actually rejects a write."""
    from sqlalchemy import create_engine as _create_engine

    database = tmp_path / "reject.db"
    engine = _create_engine(f"sqlite:///{database.as_posix()}", future=True)
    Base.metadata.create_all(engine)
    engine.dispose()

    connection = sqlite3.connect(database, timeout=30)
    try:
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "INSERT INTO intents (symbol, side, sec_type, thesis, conviction, "
                "emotion, on_plan_preopen, status, created_at, updated_at) "
                "VALUES ('ZZALFA', 'LONG', 'OPT', 'x', 3, 'Euphoric', 1, 'armed', "
                "'2031-01-01', '2031-01-01')"
            )
        # And the negative control: a value inside the vocabulary is fine.
        connection.execute(
            "INSERT INTO intents (symbol, side, sec_type, thesis, conviction, "
            "emotion, on_plan_preopen, status, created_at, updated_at) "
            "VALUES ('ZZALFA', 'LONG', 'OPT', 'x', 3, 'Calm', 1, 'armed', "
            "'2031-01-01', '2031-01-01')"
        )
        connection.commit()
    finally:
        connection.close()


# ══════════════════════════════════════════════════════════════════════
#  UtcDateTime refuses a naive value
#
#  Nine lines of docstring on why it matters and no test. It was also
#  the proximate cause of a 500 on `?since=2025-01-01`: the refusal is
#  right for storage and was governing a query parameter, which nobody
#  noticed because nothing exercised either side of it.
# ══════════════════════════════════════════════════════════════════════


def test_a_naive_datetime_is_refused_on_the_way_in() -> None:
    from sqlalchemy.dialects import sqlite

    from ad_journal.db.models import UtcDateTime

    processor = UtcDateTime().bind_processor(sqlite.dialect())
    with pytest.raises(ValueError, match="(?i)naive|timezone|tzinfo"):
        (processor or (lambda v: v))(datetime(2031, 3, 4, 14, 30))


def test_an_aware_datetime_is_accepted() -> None:
    """The negative control: it is not refusing every value."""
    from sqlalchemy.dialects import sqlite

    from ad_journal.db.models import UtcDateTime

    processor = UtcDateTime().bind_processor(sqlite.dialect())
    assert (processor or (lambda v: v))(datetime(2031, 3, 4, 14, 30, tzinfo=UTC)) is not None


def test_a_stored_value_comes_back_aware(tmp_path: Path) -> None:
    """The half SQLite drops on its own.

    SQLite has no timezone type, so a value written with an offset comes
    back without one unless something puts it back.
    """
    from sqlalchemy import create_engine as _create_engine
    from sqlalchemy import select
    from sqlalchemy.orm import Session as _Session

    from ad_journal.db.models import Intent

    engine = _create_engine(f"sqlite:///{(tmp_path / 'aware.db').as_posix()}", future=True)
    Base.metadata.create_all(engine)
    moment = datetime(2031, 3, 4, 14, 30, tzinfo=UTC)
    with _Session(engine) as session:
        session.add(
            Intent(
                symbol="ZZALFA", side="LONG", sec_type="OPT",
                thesis="A hand-authored thesis", conviction=3, emotion="Calm",
                on_plan_preopen=True, status="armed",
                created_at=moment, updated_at=moment,
            )
        )
        session.commit()
    with _Session(engine) as session:
        stored = session.execute(select(Intent)).scalars().one()
        assert stored.created_at.tzinfo is not None, "the offset was dropped"
        assert stored.created_at == moment
    engine.dispose()
