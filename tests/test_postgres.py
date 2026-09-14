"""The things that only exist on Postgres.

Three parts of this application are written for Postgres and cannot be
exercised by SQLite: the PL/pgSQL trigger that makes a sealed intent
immutable, the native enum types that make the fixed vocabularies fixed,
and the seal race under real multi-version concurrency rather than
SQLite's single writer lock.

Generating that SQL and asserting it as text is not verification. It
says the string was built correctly, not that Postgres accepts it, and
a syntax error or a wrong `TG_OP` would pass every check in the rest of
the suite.

This module runs against a real server. It finds one by:

  1. `AD_JOURNAL_TEST_POSTGRES_URL`, if set -- for CI, or any machine
     with a server already running.
  2. `pgserver`, if installed, which ships a real PostgreSQL binary and
     runs it out of a temporary directory outside this repository, which
     is removed when the session ends.

If neither is available every test here **skips loudly** rather than
passing. A suite that silently reports success on the dialect it never
ran against is the exact failure this file exists to prevent.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from ad_journal.errors import redact_sql_from

REPO = Path(__file__).resolve().parent.parent

pytestmark = pytest.mark.postgres


# ══════════════════════════════════════════════════════════════════════
#  Finding a server
# ══════════════════════════════════════════════════════════════════════


def _from_environment() -> str | None:
    return os.environ.get("AD_JOURNAL_TEST_POSTGRES_URL") or None


@pytest.fixture(scope="session")
def postgres_url() -> str:
    explicit = _from_environment()
    if explicit:
        return explicit

    try:
        import pgserver
    except ImportError:
        pytest.skip(
            "No PostgreSQL available. Set AD_JOURNAL_TEST_POSTGRES_URL, or "
            "install a server. The PL/pgSQL trigger, the native enum types "
            "and the seal race under MVCC are NOT being verified."
        )

    # A temporary directory, not `data/` inside the repository.
    #
    # A cluster is roughly two hundred megabytes and this fixture made a
    # new one per run, under the same directory a Compose deployment
    # mounts for the operator's real database. An audit found a gigabyte
    # of abandoned clusters sitting in a live data directory. A test
    # suite may not write there, and what it does write it removes.
    directory = Path(tempfile.mkdtemp(prefix="ad-journal-pgtest-"))
    server = pgserver.get_server(str(directory))
    try:
        # Held for the whole session: the server picks a new port each
        # time it is acquired, so letting it go between tests changes
        # the target.
        yield server.get_uri()
    finally:
        try:
            server.cleanup()
        except Exception:  # noqa: BLE001 -- teardown must not mask a failure
            pass
        shutil.rmtree(directory, ignore_errors=True)


@pytest.fixture(scope="session")
def async_url(postgres_url: str) -> str:
    return postgres_url.replace("postgresql://", "postgresql+asyncpg://", 1)


@pytest.fixture(scope="session")
def migrated(async_url: str) -> str:
    """The real migration, run by Alembic, against a real server."""
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=REPO,
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "ALLOW_INSECURE_LOCAL": "1",
            "DATABASE_URL": async_url,
        },
    )
    # Redacted before it becomes an assertion message.
    #
    # `result.stderr` is whatever the migration printed. Putting it
    # straight into an assertion writes it to the test report, to CI's
    # log, and to any artefact that captures either -- so a failing
    # migration leaked the row through the test suite even once the
    # migration itself had stopped leaking it. The defence a subprocess
    # installs does not extend to what this process does with its
    # output.
    #
    # Enforced by tests/test_migration_output.py::test_a_failing_migration_prints_no_row_content,
    # which asserts on the subprocess output directly rather than
    # through an assertion message.
    assert result.returncode == 0, redact_sql_from(result.stderr[-3000:])
    return async_url


# ══════════════════════════════════════════════════════════════════════
#  Helpers
# ══════════════════════════════════════════════════════════════════════


async def _fetch(url: str, sql: str, *args):
    import asyncpg

    plain = url.replace("postgresql+asyncpg://", "postgresql://", 1)
    connection = await asyncpg.connect(plain)
    try:
        return await connection.fetch(sql, *args)
    finally:
        await connection.close()


async def _execute(url: str, sql: str, *args):
    import asyncpg

    plain = url.replace("postgresql+asyncpg://", "postgresql://", 1)
    connection = await asyncpg.connect(plain)
    try:
        return await connection.execute(sql, *args)
    finally:
        await connection.close()


# `regime` is populated deliberately. A sealed column that is already
# NULL cannot be "set to NULL", so a null-safety test against it would
# pass without the trigger doing anything.
# The trigger raises with a SQLSTATE of its own.
#
# `RAISE EXCEPTION 'x'` alone gives `P0001`, which says only that
# somebody called RAISE -- and the application used to recognise the
# seal by searching the driver's message for the word, a decision any
# playbook name could make for it. The trigger now raises
# `USING ERRCODE = '23514', CONSTRAINT = 'intent_sealed'`, so asyncpg
# surfaces it as CheckViolationError with a real `constraint_name`.
#
# These assert the type because the type is the evidence that the
# SQLSTATE arrived.

ARM = """
INSERT INTO intents (symbol, side, sec_type, thesis, conviction, emotion,
                     on_plan_preopen, status, created_at, updated_at, regime)
VALUES ('ZZALFA', 'LONG', 'OPT', $1, 3, 'Calm', true, 'armed', $2, $2,
        'An invented, neutral market description')
RETURNING id
"""

FILL = """
INSERT INTO executions (exec_id, account_ref, conid, symbol, sec_type, side,
                        quantity, price, multiplier, commission, currency,
                        executed_at, is_expiration, is_void, ingested_at)
VALUES ($1, 'ZZ-TEST-ACCOUNT-1', 'ZZ-CONID-1', 'ZZALFA', 'OPT', 'BOT',
        1, 1, 100, 0, 'USD', $2, false, false, $2)
RETURNING id
"""

NOW = datetime(2031, 3, 4, 14, 30, tzinfo=UTC)


async def _make_sealed(url: str, suffix: str) -> int:
    intent = (await _fetch(url, ARM, f"A hand-authored thesis {suffix}", NOW - timedelta(minutes=20)))[0]["id"]
    execution = (await _fetch(url, FILL, f"ZZ-PG-{suffix}", NOW))[0]["id"]
    await _execute(
        url,
        "UPDATE intents SET sealed_at=$1, sealed_by_execution_id=$2, status='sealed' "
        "WHERE id=$3",
        NOW,
        execution,
        intent,
    )
    return intent


# ══════════════════════════════════════════════════════════════════════
#  The migration, and native enum types
# ══════════════════════════════════════════════════════════════════════


def test_the_migration_runs_on_postgres(migrated) -> None:
    """It has only ever been run on SQLite before now."""
    rows = asyncio.run(
        _fetch(migrated, "SELECT tablename FROM pg_tables WHERE schemaname='public'")
    )
    names = {row["tablename"] for row in rows}
    assert "intents" in names
    assert "executions" in names
    assert len(names) >= 11


def test_the_vocabularies_are_native_enum_types(migrated) -> None:
    """On Postgres these are real types, not check constraints."""
    rows = asyncio.run(
        _fetch(migrated, "SELECT typname FROM pg_type WHERE typtype='e'")
    )
    names = {row["typname"] for row in rows}
    for expected in ("mistake", "emotion", "grade", "exit_reason", "intent_status"):
        assert expected in names, f"{expected} is not a native enum type"


def test_a_native_enum_refuses_a_value_outside_the_vocabulary(migrated) -> None:
    import asyncpg

    with pytest.raises(asyncpg.exceptions.PostgresError):
        asyncio.run(
            _fetch(migrated, ARM.replace("'Calm'", "'Euphoric'"), "x", NOW)
        )


def test_the_twelve_mistakes_are_the_twelve(migrated) -> None:
    rows = asyncio.run(
        _fetch(
            migrated,
            "SELECT enumlabel FROM pg_enum e JOIN pg_type t ON t.oid=e.enumtypid "
            "WHERE t.typname='mistake'",
        )
    )
    from ad_journal.db.enums import Mistake

    assert {r["enumlabel"] for r in rows} == {m.value for m in Mistake}


# ══════════════════════════════════════════════════════════════════════
#  The PL/pgSQL trigger
# ══════════════════════════════════════════════════════════════════════


def test_the_trigger_function_exists(migrated) -> None:
    rows = asyncio.run(
        _fetch(
            migrated,
            "SELECT tgname FROM pg_trigger WHERE NOT tgisinternal "
            "AND tgrelid = 'intents'::regclass",
        )
    )
    names = {row["tgname"] for row in rows}
    assert "trg_intents_sealed_immutable" in names
    assert "trg_intents_sealed_no_delete" in names


def test_the_trigger_refuses_an_update_to_a_sealed_intent(migrated) -> None:
    import asyncpg

    intent = asyncio.run(_make_sealed(migrated, "upd"))
    with pytest.raises(asyncpg.exceptions.CheckViolationError, match="intent_sealed"):
        asyncio.run(
            _execute(migrated, "UPDATE intents SET thesis='rewritten' WHERE id=$1", intent)
        )


def test_the_trigger_refuses_a_delete_of_a_sealed_intent(migrated) -> None:
    import asyncpg

    intent = asyncio.run(_make_sealed(migrated, "del"))
    with pytest.raises(asyncpg.exceptions.CheckViolationError, match="intent_sealed"):
        asyncio.run(_execute(migrated, "DELETE FROM intents WHERE id=$1", intent))


def test_the_trigger_permits_the_mutable_columns(migrated) -> None:
    """A blanket refusal would block the matcher re-pointing a rebuilt trade."""
    intent = asyncio.run(_make_sealed(migrated, "mut"))
    asyncio.run(_execute(migrated, "UPDATE intents SET trade_id=NULL WHERE id=$1", intent))


def test_the_trigger_catches_a_sealed_value_set_to_null(migrated) -> None:
    """`IS DISTINCT FROM` rather than `<>`.

    A trigger written with `<>` compares NULL to a value as NULL, which
    is not true, so clearing a sealed column would pass straight
    through.
    """
    import asyncpg

    intent = asyncio.run(_make_sealed(migrated, "null"))
    # The row carries a regime, so clearing it is a real change.
    assert asyncio.run(
        _fetch(migrated, "SELECT regime FROM intents WHERE id=$1", intent)
    )[0]["regime"] is not None
    with pytest.raises(asyncpg.exceptions.CheckViolationError, match="intent_sealed"):
        asyncio.run(
            _execute(migrated, "UPDATE intents SET regime=NULL WHERE id=$1", intent)
        )


def test_an_armed_intent_is_still_editable_on_postgres(migrated) -> None:
    """The negative control: the trigger is not refusing everything."""
    intent = asyncio.run(
        _fetch(migrated, ARM, "A hand-authored thesis, still armed", NOW)
    )[0]["id"]
    asyncio.run(
        _execute(migrated, "UPDATE intents SET thesis='revised' WHERE id=$1", intent)
    )


# ══════════════════════════════════════════════════════════════════════
#  The race, under real MVCC
# ══════════════════════════════════════════════════════════════════════


def test_two_concurrent_transactions_race_under_mvcc(migrated) -> None:
    """The seal race on the dialect where it actually matters.

    SQLite serialises writers with a single lock, so a race there says
    little about a database that lets both transactions proceed and
    resolves the conflict at row level. Here both transactions are open
    and inside the conditional update at the same time; Postgres blocks
    the second on the row lock, and when it is released the second
    re-evaluates its WHERE clause against the committed row and matches
    nothing.
    """
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from ad_journal.db.seal import seal_intent

    async def run() -> list[bool]:
        engine = create_async_engine(migrated)
        factory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)

        async with factory() as setup:
            intent = (await setup.execute(
                __import__("sqlalchemy").text(
                    "INSERT INTO intents (symbol, side, sec_type, thesis, conviction, "
                    "emotion, on_plan_preopen, status, created_at, updated_at) "
                    "VALUES ('ZZALFA','LONG','OPT','A hand-authored thesis, racing',3,"
                    "'Calm',true,'armed',:t,:t) RETURNING id"
                ),
                {"t": NOW - timedelta(minutes=20)},
            )).scalar_one()
            execution = (await setup.execute(
                __import__("sqlalchemy").text(
                    "INSERT INTO executions (exec_id, account_ref, conid, symbol, "
                    "sec_type, side, quantity, price, multiplier, commission, currency, "
                    "executed_at, is_expiration, is_void, ingested_at) VALUES "
                    "('ZZ-PG-RACE','ZZ-TEST-ACCOUNT-1','ZZ-CONID-1','ZZALFA','OPT','BOT',"
                    "1,1,100,0,'USD',:t,false,false,:t) RETURNING id"
                ),
                {"t": NOW},
            )).scalar_one()
            await setup.commit()

        ready = asyncio.Event()
        arrived = 0
        lock = asyncio.Lock()

        async def contender() -> bool:
            nonlocal arrived
            async with factory() as session:
                # Open the transaction before waiting, so both are
                # genuinely inside one when released.
                await session.execute(__import__("sqlalchemy").text("SELECT 1"))
                async with lock:
                    arrived += 1
                    if arrived == 2:
                        ready.set()
                await ready.wait()
                sealed = await session.run_sync(
                    lambda s: seal_intent(
                        s,
                        intent,
                        execution_id=execution,
                        sealed_at=NOW,
                        playbook_name=None,
                    )
                )
                await session.commit()
                return sealed

        results = await asyncio.gather(contender(), contender())
        await engine.dispose()
        return list(results)

    outcome = asyncio.run(run())
    assert len(outcome) == 2
    assert sum(outcome) == 1, (
        f"exactly one transaction must seal the intent, got {outcome}. "
        "Two Trues under MVCC means the conditional update is not the "
        "thing deciding the winner."
    )
