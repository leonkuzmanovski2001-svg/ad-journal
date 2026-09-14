"""Every database test runs on every dialect this application ships on.

A leak survived five rounds of hardening because every redaction test
ran on `sqlite:///:memory:` -- the one dialect whose integrity errors
carry no row content -- while `docker-compose.yml` ships PostgreSQL,
whose driver puts the row in `DETAIL: Key (name)=(<the value>) already
exists`. The tests were real, the code path was the right one, and the
dialect was the wrong one.

So: a test that stands in for the deployed environment runs against the
deployed dialect. `every_dialect` parametrises over both, and
`test_dialect_coverage.py` fails if a module that touches a database
takes a single-dialect fixture instead.

When no PostgreSQL server can be found, the PostgreSQL half **skips
loudly** and the skip is counted -- CI fails on a third skip, so a
missing server shows up as a failure there rather than as quiet
half-coverage.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

import pytest

# Every dialect the application supports, and the one the compose file
# actually deploys. Named rather than discovered, so dropping one is an
# edit here.
DIALECTS = ("sqlite", "postgresql")
DEPLOYED_DIALECT = "postgresql"


def _postgres_url() -> str | None:
    """A server from the environment, or one `pgserver` starts.

    **`AD_JOURNAL_TEST_POSTGRES_URL` is destructive.** Tests against it
    drop and recreate tables -- `playbooks`, `intents`, `executions`
    and the rest -- without asking. That is fine for a container
    started for the purpose and ruinous for anything else, and nothing
    said so anywhere. Point it at a database you are willing to lose.

    `pgserver` is the safe path: it starts a server in a temporary
    directory outside this repository and removes it when the session
    ends.
    """
    explicit = os.environ.get("AD_JOURNAL_TEST_POSTGRES_URL")
    if explicit:
        return explicit
    try:
        import pgserver
    except ImportError:
        return None

    global _SERVER, _SERVER_DIRECTORY
    if _SERVER is None:
        _SERVER_DIRECTORY = Path(tempfile.mkdtemp(prefix="ad-journal-dialect-"))
        _SERVER = pgserver.get_server(str(_SERVER_DIRECTORY))
    return _SERVER.get_uri()


_SERVER = None
_SERVER_DIRECTORY: Path | None = None


def shutdown() -> None:
    """Stop the server this module started, if it started one."""
    global _SERVER, _SERVER_DIRECTORY
    if _SERVER is not None:
        try:
            _SERVER.cleanup()
        except Exception:  # noqa: BLE001 -- teardown must not mask a failure
            pass
        _SERVER = None
    if _SERVER_DIRECTORY is not None:
        shutil.rmtree(_SERVER_DIRECTORY, ignore_errors=True)
        _SERVER_DIRECTORY = None


def _database_name(request) -> str:
    """A name unique to this test, short enough for PostgreSQL."""
    import hashlib

    digest = hashlib.sha256(request.node.nodeid.encode("utf-8")).hexdigest()[:16]
    return f"adj_{digest}"


def _isolated_database(admin_url: str, name: str) -> str:
    """A database of this test's own on the same server.

    Every PostgreSQL test shared one database, so one module's leftover
    schema broke another module's `DROP TABLE` -- producing a failure
    reported against whichever parametrisation ran first, in a module
    with nothing wrong with it. Twice.

    A separate database rather than a schema: `Base.metadata` names no
    schema, so `search_path` would have to be set on every connection a
    test makes, including the ones the application opens for itself.

    Enforced by tests/test_database_isolation.py.
    """
    import asyncio

    import sqlalchemy
    from sqlalchemy.ext.asyncio import create_async_engine

    async def create() -> None:
        # AUTOCOMMIT, because CREATE DATABASE cannot run in a
        # transaction block.
        engine = create_async_engine(
            admin_url, future=True, isolation_level="AUTOCOMMIT"
        )
        try:
            async with engine.connect() as connection:
                await connection.execute(
                    sqlalchemy.text("SET lock_timeout = '10s'")
                )
                await connection.execute(
                    sqlalchemy.text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
                )
                await connection.execute(
                    sqlalchemy.text(f'CREATE DATABASE "{name}"')
                )
        finally:
            await engine.dispose()

    asyncio.run(create())
    base, _, _ = admin_url.rpartition("/")
    return f"{base}/{name}"


def _drop_database(admin_url: str, name: str) -> None:
    """Remove a test's database, whatever happened to it.

    Failures are swallowed: a teardown that raises replaces the real
    failure with its own, and a leftover database on a temporary server
    goes when the server does. `WITH (FORCE)` because a connection left
    open by a failing test would otherwise block the drop, and
    `lock_timeout` so a blocked drop fails fast rather than hanging the
    suite.
    """
    import asyncio

    import sqlalchemy
    from sqlalchemy.ext.asyncio import create_async_engine

    async def drop() -> None:
        engine = create_async_engine(
            admin_url, future=True, isolation_level="AUTOCOMMIT"
        )
        try:
            async with engine.connect() as connection:
                await connection.execute(
                    sqlalchemy.text("SET lock_timeout = '10s'")
                )
                await connection.execute(
                    sqlalchemy.text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
                )
        finally:
            await engine.dispose()

    try:
        asyncio.run(drop())
    except Exception:  # noqa: BLE001 -- teardown must not mask a failure
        pass


@pytest.fixture(params=DIALECTS, ids=DIALECTS)
def every_dialect(request, tmp_path) -> str:
    """A synchronous URL for each supported dialect, one test per dialect.

    Parametrised rather than chosen, so a test cannot quietly run on
    one: asking for this fixture means running twice.
    """
    if request.param == "sqlite":
        return f"sqlite:///{(tmp_path / 'dialect.db').as_posix()}"

    url = _postgres_url()
    if url is None:
        pytest.skip(
            "No PostgreSQL available, so the dialect this application is "
            "deployed on is NOT being tested. Set "
            "AD_JOURNAL_TEST_POSTGRES_URL or install the postgres extra. "
            "The leak this parametrisation exists for is invisible on "
            "SQLite."
        )
    return url.replace("postgresql+asyncpg://", "postgresql://", 1)


@pytest.fixture(params=DIALECTS, ids=DIALECTS)
def every_dialect_async(request, tmp_path) -> str:
    """The same, as an async URL.

    On PostgreSQL each test gets a database of its own, created here
    and dropped afterwards. Sharing one database is the cause of every
    intermittent failure this suite has had: one module's leftover
    schema breaks another module's `DROP TABLE`, and the failure is
    reported against whichever parametrisation ran first. This module's
    own history records that happening "in ten tests, none of which had
    anything wrong with them".
    """
    # Every branch yields.
    #
    # A `return value` in a function that also contains `yield` is a
    # generator returning early: pytest gets nothing and errors the
    # whole module, including the SQLite half that has no server to
    # need. An audit found exactly this shape here before, and it is
    # the documented escape hatch for a platform where `pgserver`
    # publishes no wheel -- so the failure mode is "the one machine
    # that needs the fallback cannot run the suite at all".
    #
    # Enforced by tests/test_database_isolation.py::test_both_branches_of_the_async_fixture_yield.
    if request.param == "sqlite":
        yield f"sqlite+aiosqlite:///{(tmp_path / 'dialect.db').as_posix()}"
        return

    url = _postgres_url()
    if url is None:
        pytest.skip(
            "No PostgreSQL available, so the dialect this application is "
            "deployed on is NOT being tested. Set "
            "AD_JOURNAL_TEST_POSTGRES_URL or install the postgres extra. "
            "This skip is not on conftest's allowed list, so it fails the "
            "run rather than quietly halving what these tests cover -- "
            "including on a platform where `pgserver` publishes no wheel, "
            "where the environment variable is the way through."
        )
    admin = url.replace("postgresql://", "postgresql+asyncpg://", 1)
    name = _database_name(request)
    try:
        yield _isolated_database(admin, name)
    finally:
        _drop_database(admin, name)
