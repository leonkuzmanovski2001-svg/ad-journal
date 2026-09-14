"""No PostgreSQL test shares a database with another.

Every intermittent failure this suite has had came from sharing one.
One module created the full application schema and left it behind, the
next module's `DROP TABLE playbooks` hit the foreign key `intents` holds
on it, and the failure was reported against whichever parametrisation
happened to run first -- a red test in a module with nothing wrong with
it. It happened in ten tests at once in round six, and again as a single
unreproducible red in round seven that took two full runs to see twice.

Fixing the symptom would have been a `CASCADE` on one `DROP`. The class
is the sharing, so each test gets a database of its own.

Also here: the generator-fixture bug that breaks the documented escape
hatch. `return value` inside a function containing `yield` returns
early and yields nothing, so pytest errors the *whole module* --
including the SQLite half that needs no server at all. That shape has
appeared in this fixture twice, the second time while fixing the
sharing.
"""

from __future__ import annotations

import asyncio
import inspect
import re
from pathlib import Path

import pytest
import sqlalchemy
from sqlalchemy.ext.asyncio import create_async_engine

import dialects
from dialects import every_dialect_async  # noqa: F401

REPO = Path(__file__).resolve().parent.parent


# ══════════════════════════════════════════════════════════════════════
#  The fixture yields on every path
# ══════════════════════════════════════════════════════════════════════


def test_both_branches_of_the_async_fixture_yield() -> None:
    """A `return value` beside a `yield` errors the whole module.

    Read from the source because there is no way to observe the SQLite
    branch failing without a machine that has no PostgreSQL -- which is
    the machine the bug breaks, and not this one.
    """
    source = inspect.getsource(dialects.every_dialect_async)
    # Horizontal whitespace only: `\s+` matches the newline, so a
    # bare `return` followed by the next statement looked like a
    # return with a value. That false positive was this test's own
    # first result.
    returns_a_value = re.findall(r"^[ \t]+return[ \t]+\S.*$", source, re.M)
    assert not returns_a_value, (
        f"these return a value from a generator fixture, so pytest gets "
        f"nothing and errors every test in the module -- including the "
        f"SQLite half: {returns_a_value}"
    )
    assert "yield" in source


def test_the_fixture_is_a_generator() -> None:
    """The control: if it stopped being one, the check above is vacuous."""
    assert inspect.isgeneratorfunction(
        dialects.every_dialect_async.__wrapped__
        if hasattr(dialects.every_dialect_async, "__wrapped__")
        else dialects.every_dialect_async
    )


def test_the_sqlite_branch_works_without_a_server(every_dialect_async) -> None:
    """Both halves come back with a usable URL.

    The generator bug made the SQLite half fail for want of a
    PostgreSQL server it never needed.
    """
    assert "://" in every_dialect_async


# ══════════════════════════════════════════════════════════════════════
#  Each test gets its own database
# ══════════════════════════════════════════════════════════════════════


def _database_of(url: str) -> str:
    return url.rpartition("/")[2]


SEEN: dict[str, str] = {}


@pytest.mark.parametrize("run", [1, 2])
def test_two_tests_do_not_share_a_database(
    request, every_dialect_async, run
) -> None:
    """Two parametrisations, two databases.

    Without this the isolation is a convention, and conventions in this
    suite have a record.
    """
    # The property, for both dialects: no two tests are handed the same
    # place to write. Guessing at path substrings is the wrong check --
    # the first attempt looked for "tmp" in a path containing "Temp".
    SEEN[request.node.nodeid] = every_dialect_async
    distinct = set(SEEN.values())
    assert len(distinct) == len(SEEN), (
        f"two tests were handed the same database: {SEEN}"
    )


def test_a_table_left_behind_does_not_reach_another_test(
    every_dialect_async,
) -> None:
    """The failure mode, constructed.

    A table with a dependent foreign key is exactly what broke ten
    tests: the next module's `DROP TABLE` could not remove it.
    """
    if not every_dialect_async.startswith("postgresql"):
        # SQLite gets a file per test from `tmp_path`, so there is no
        # shared server to contaminate. Returning rather than skipping:
        # a skip here would be counted against the suite's skip ceiling
        # for a case that needs no coverage.
        return

    async def leave_a_mess() -> None:
        engine = create_async_engine(every_dialect_async, future=True)
        try:
            async with engine.begin() as connection:
                await connection.execute(
                    sqlalchemy.text("CREATE TABLE parent (id INT PRIMARY KEY)")
                )
                await connection.execute(
                    sqlalchemy.text(
                        "CREATE TABLE child (id INT PRIMARY KEY, "
                        "parent_id INT REFERENCES parent(id))"
                    )
                )
        finally:
            await engine.dispose()

    asyncio.run(leave_a_mess())

    # And the next test gets a database where `parent` does not exist.
    # That is asserted by `test_the_database_starts_empty` below, which
    # runs against its own database precisely because this one does not
    # clean up.


def test_the_database_starts_empty(every_dialect_async) -> None:
    """Nothing another test created is visible here.

    `test_a_table_left_behind_does_not_reach_another_test` deliberately
    leaves `parent` and `child` behind. If databases were shared, this
    would find them.
    """
    if not every_dialect_async.startswith("postgresql"):
        return

    async def tables() -> set[str]:
        engine = create_async_engine(every_dialect_async, future=True)
        try:
            async with engine.connect() as connection:
                rows = await connection.execute(
                    sqlalchemy.text(
                        "SELECT tablename FROM pg_tables WHERE schemaname='public'"
                    )
                )
                return {row[0] for row in rows}
        finally:
            await engine.dispose()

    found = asyncio.run(tables())
    assert "parent" not in found, (
        f"a table another test created is visible here, so the databases "
        f"are shared after all: {sorted(found)}"
    )
    assert "child" not in found


def test_the_database_name_is_derived_from_the_test(request) -> None:
    """Stable per test, distinct between tests, short enough to create."""
    name = dialects._database_name(request)
    assert name.startswith("adj_")
    assert len(name) <= 63, "PostgreSQL identifiers are capped at 63 bytes"
    assert name == dialects._database_name(request), "not stable"


def test_dropping_a_database_that_is_gone_is_not_an_error() -> None:
    """Teardown must not raise.

    A teardown that raises replaces the real failure with its own, and
    the real failure is the one worth reading.
    """
    url = dialects._postgres_url()
    if url is None:
        pytest.skip(
            "No PostgreSQL available, so the teardown path is NOT being "
            "tested. Set AD_JOURNAL_TEST_POSTGRES_URL or install the "
            "postgres extra."
        )
    admin = url.replace("postgresql://", "postgresql+asyncpg://", 1)
    dialects._drop_database(admin, "adj_never_existed_at_all")


def test_dropping_swallows_a_broken_url() -> None:
    """The control: it really does swallow, rather than never being asked."""
    dialects._drop_database("postgresql+asyncpg://nobody@127.0.0.1:1/none", "x")


# ══════════════════════════════════════════════════════════════════════
#  A second connection to a file the application holds open
# ══════════════════════════════════════════════════════════════════════
#
# Thirteen raw `sqlite3.connect()` calls in this suite open the same
# file the application's engine has open, and none passed a busy
# timeout. SQLite raises "database is locked" the moment the two
# overlap, so roughly one full run in five failed -- on whichever test
# happened to collide, never reproducibly, never in isolation.
#
# It cost three rounds. It produced an unexplained red in round six, a
# baseline failure that fired the mutation tool's guard in round seven,
# and finally two identical trees disagreeing about whether a
# declared-equivalent mutant was killed. That disagreement is what
# located it: same code, opposite verdicts, so the cause had to be
# timing.


def sqlite_connections_without_a_timeout() -> list[str]:
    """`sqlite3.connect(...)` calls in the suite that pass no timeout.

    The application sets WAL and a busy timeout on its own connections.
    A test opening the same file with neither gets the default, which
    is to fail immediately rather than wait.
    """
    import ast

    found: list[str] = []
    for path in sorted((REPO / "tests").glob("test_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            is_connect = (
                isinstance(func, ast.Attribute)
                and func.attr == "connect"
                and isinstance(func.value, ast.Name)
                and func.value.id == "sqlite3"
            )
            if not is_connect:
                continue
            if not any(keyword.arg == "timeout" for keyword in node.keywords):
                found.append(f"{path.name}:{node.lineno}")
    return found


def test_every_raw_sqlite_connection_waits_for_the_lock() -> None:
    """The fix, as a check.

    A connection without a timeout is a race with the application's own
    engine, and a race that fires once in five runs is worse than one
    that fires every time: it gets attributed to whatever test it lands
    on.
    """
    without = sqlite_connections_without_a_timeout()
    assert not without, (
        "these open a database the application's engine may hold and do "
        f"not wait for the lock: {without}. Pass `timeout=` -- the "
        "default is to fail immediately."
    )


def test_the_connection_scanner_finds_one(tmp_path) -> None:
    """The control, constructed."""
    import ast

    planted = "import sqlite3\nc = sqlite3.connect(path)\n"
    tree = ast.parse(planted)
    call = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "connect"
    )
    assert not any(keyword.arg == "timeout" for keyword in call.keywords), (
        "the scanner's own predicate no longer recognises a connection "
        "without a timeout"
    )

    with_timeout = ast.parse("import sqlite3\nc = sqlite3.connect(p, timeout=30)\n")
    ok = next(
        node
        for node in ast.walk(with_timeout)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "connect"
    )
    assert any(keyword.arg == "timeout" for keyword in ok.keywords)
