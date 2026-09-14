"""A sealed intent cannot be changed. Three layers, tested separately.

Each layer is tested on its own, because each covers a case the others
do not. The ORM guard is what stops a background job; the trigger is
what stops a client that is not this application at all. A test that
only exercised the top layer would pass on a build where the trigger had
been dropped.
"""

from __future__ import annotations

import sqlite3
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine, event, insert, select, text, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session, sessionmaker

from ad_journal.db import triggers
from ad_journal.db.enums import Direction, Emotion, IntentStatus, SecurityType
from ad_journal.db.models import (
    MUTABLE_AFTER_SEAL,
    SEALED_COLUMNS,
    Base,
    Execution,
    Intent,
)
from ad_journal.db.seal import SealedIntentMutation, guard_sealed_intents, seal_intent

FILL_TIME = datetime(2031, 3, 4, 14, 30, tzinfo=UTC)
ARM_TIME = datetime(2031, 3, 4, 14, 0, tzinfo=UTC)


# ══════════════════════════════════════════════════════════════════════
#  A synchronous engine, so the racing test can use real threads
# ══════════════════════════════════════════════════════════════════════


def _build_database(path: Path) -> str:
    """Create the schema and the triggers on a file-backed SQLite database.

    A file rather than `:memory:`, because two connections to an
    in-memory database are two different databases and the racing test
    would then be racing nothing.
    """
    url = f"sqlite:///{path.as_posix()}"
    engine = create_engine(url, future=True)

    @event.listens_for(engine, "connect")
    def _pragmas(dbapi_connection, _record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=10000")
        cursor.close()

    Base.metadata.create_all(engine)
    with engine.begin() as connection:
        for statement in triggers.create_statements("sqlite"):
            connection.execute(text(statement))
    engine.dispose()
    return url


@pytest.fixture
def db_url(tmp_path: Path) -> str:
    return _build_database(tmp_path / "seal.db")


@pytest.fixture
def engine(db_url):
    engine = create_engine(db_url, future=True)

    @event.listens_for(engine, "connect")
    def _pragmas(dbapi_connection, _record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA busy_timeout=10000")
        cursor.close()

    yield engine
    engine.dispose()


@pytest.fixture
def guarded_sessions(engine):
    """Sessions with the ORM guard attached, as the application has."""
    factory = sessionmaker(engine, expire_on_commit=False, autoflush=False)
    event.listen(Session, "before_flush", guard_sealed_intents)
    yield factory
    event.remove(Session, "before_flush", guard_sealed_intents)


@pytest.fixture
def unguarded_sessions(engine):
    """Sessions without the ORM guard, to reach the trigger underneath."""
    return sessionmaker(engine, expire_on_commit=False, autoflush=False)


def _make_intent(session: Session, **overrides) -> int:
    values = {
        "symbol": "ZZALFA",
        "side": Direction.LONG,
        "sec_type": SecurityType.OPT,
        "thesis": "A hand-authored thesis that belongs to no real strategy",
        "conviction": 3,
        "emotion": Emotion.CALM,
        "on_plan_preopen": True,
        "status": IntentStatus.ARMED,
        "created_at": ARM_TIME,
        "updated_at": ARM_TIME,
    }
    values.update(overrides)
    result = session.execute(insert(Intent).values(**values))
    session.commit()
    return int(result.inserted_primary_key[0])


def _make_execution(session: Session, exec_id: str = "ZZ-EXEC-0001") -> int:
    result = session.execute(
        insert(Execution).values(
            exec_id=exec_id,
            account_ref="ZZ-TEST-ACCOUNT-1",
            conid="ZZ-CONID-1",
            symbol="ZZALFA",
            sec_type=SecurityType.OPT,
            side="BOT",
            quantity=1,
            price=100,
            multiplier=100,
            commission=0,
            currency="USD",
            executed_at=FILL_TIME,
        )
    )
    session.commit()
    return int(result.inserted_primary_key[0])


@pytest.fixture
def sealed_intent(guarded_sessions) -> int:
    with guarded_sessions() as session:
        execution_id = _make_execution(session)
        intent_id = _make_intent(session)
        assert seal_intent(
            session,
            intent_id,
            execution_id=execution_id,
            sealed_at=FILL_TIME,
            playbook_name=None,
        )
        session.commit()
    return intent_id


# ══════════════════════════════════════════════════════════════════════
#  The column set is complete
# ══════════════════════════════════════════════════════════════════════


def test_every_intent_column_is_classified() -> None:
    """A column added later cannot land outside the guard unnoticed.

    The ORM guard and both triggers are generated from SEALED_COLUMNS.
    A new column that appears in neither list would be silently mutable
    after sealing, and nothing else in the suite would notice.
    """
    actual = {column.name for column in Intent.__table__.columns}
    classified = set(SEALED_COLUMNS) | set(MUTABLE_AFTER_SEAL)
    assert actual == classified, (
        f"unclassified: {sorted(actual - classified)}, "
        f"listed but absent from the table: {sorted(classified - actual)}"
    )


def test_the_two_classifications_do_not_overlap() -> None:
    assert not set(SEALED_COLUMNS) & set(MUTABLE_AFTER_SEAL)


def test_the_trigger_body_covers_every_sealed_column() -> None:
    """The trigger is generated, but assert it anyway.

    Generation is the mechanism; this is the check that the mechanism
    produced what it claimed.
    """
    body = "\n".join(triggers.sqlite_create())
    for column in SEALED_COLUMNS:
        assert f"NEW.{column} IS NOT OLD.{column}" in body, column

    postgres_body = "\n".join(triggers.postgres_create())
    for column in SEALED_COLUMNS:
        assert f"NEW.{column} IS DISTINCT FROM OLD.{column}" in postgres_body, column


def test_the_trigger_uses_null_safe_comparison() -> None:
    """`<>` is NULL when either side is NULL, and a NULL predicate is not true.

    A sealed column being set from a value to NULL would pass straight
    through a trigger written with `<>`.
    """
    body = "\n".join(triggers.sqlite_create())
    assert " <> " not in body
    assert "!=" not in body


def test_an_unknown_dialect_refuses_to_build_a_schema() -> None:
    with pytest.raises(RuntimeError, match="No seal trigger"):
        triggers.create_statements("mysql")


# ══════════════════════════════════════════════════════════════════════
#  Layer 2: the ORM guard
# ══════════════════════════════════════════════════════════════════════


def test_an_armed_intent_can_be_edited(guarded_sessions) -> None:
    """The guard must not be a blanket refusal."""
    with guarded_sessions() as session:
        intent_id = _make_intent(session)
        intent = session.get(Intent, intent_id)
        intent.thesis = "Revised before any fill arrived, which is allowed"
        intent.conviction = 5
        session.commit()

        assert session.get(Intent, intent_id).conviction == 5


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("thesis", "Rewritten after the fact, which is the whole problem"),
        ("conviction", 5),
        ("emotion", Emotion.REVENGE),
        ("entry_px", 1),
        ("stop_px", 2),
        ("target_px", 3),
        ("symbol", "ZZBRVO"),
        ("side", Direction.SHORT),
        ("risk_pct", 9),
        ("on_plan_preopen", False),
        ("external_signal_ref", "invented-after-the-fact"),
        ("regime", "something else"),
    ],
)
def test_the_orm_guard_refuses_a_sealed_edit(guarded_sessions, sealed_intent, field, value) -> None:
    with guarded_sessions() as session:
        intent = session.get(Intent, sealed_intent)
        setattr(intent, field, value)
        with pytest.raises(SealedIntentMutation) as caught:
            session.commit()
        assert field in caught.value.fields


def test_the_orm_guard_refuses_a_sealed_delete(guarded_sessions, sealed_intent) -> None:
    with guarded_sessions() as session:
        session.delete(session.get(Intent, sealed_intent))
        with pytest.raises(SealedIntentMutation):
            session.commit()


def test_the_orm_guard_permits_the_link_to_move(guarded_sessions, sealed_intent) -> None:
    """A trade rebuilt from corrected fills gets a new row.

    The intent has to follow it. What it claimed does not change; where
    it ended up does.
    """
    with guarded_sessions() as session:
        intent = session.get(Intent, sealed_intent)
        intent.trade_id = None
        session.commit()
        assert session.get(Intent, sealed_intent).sealed_at is not None


def test_nothing_survives_a_refused_edit(guarded_sessions, sealed_intent) -> None:
    original = "A hand-authored thesis that belongs to no real strategy"
    with guarded_sessions() as session:
        intent = session.get(Intent, sealed_intent)
        intent.thesis = "overwritten"
        with pytest.raises(SealedIntentMutation):
            session.commit()
        session.rollback()

    with guarded_sessions() as session:
        assert session.get(Intent, sealed_intent).thesis == original


# ══════════════════════════════════════════════════════════════════════
#  Layer 3: the database trigger, reached with the ORM guard removed
# ══════════════════════════════════════════════════════════════════════


def test_the_trigger_refuses_an_update_that_bypassed_the_orm(
    unguarded_sessions, guarded_sessions, sealed_intent
) -> None:
    """A bulk UPDATE never loads an instance, so no ORM listener sees it.

    This is the shape a migration script or a hand-written fix takes.
    """
    with unguarded_sessions() as session:
        with pytest.raises((IntegrityError, OperationalError)) as caught:
            session.execute(
                update(Intent)
                .where(Intent.id == sealed_intent)
                .values(thesis="rewritten by a bulk update")
            )
            session.commit()
        assert "intent_sealed" in str(caught.value.orig).lower()


def test_the_trigger_refuses_a_raw_sql_update(db_url, sealed_intent) -> None:
    """The layer that holds when the client is not this application.

    A direct sqlite3 connection: no SQLAlchemy, no models, no listeners.
    This is the person the guarantee is actually aimed at.
    """
    path = db_url.replace("sqlite:///", "")
    connection = sqlite3.connect(
        path,
        # A busy timeout, because the application's engine holds this
        # same file open. Without one, SQLite raises "database is
        # locked" the instant the two overlap -- which is the flake
        # that made a declared-equivalent mutant look killed in one
        # tree and not another, and took three rounds to localise.
        timeout=30,
    )
    try:
        with pytest.raises(sqlite3.IntegrityError, match="intent_sealed"):
            connection.execute(
                "UPDATE intents SET thesis = 'edited by hand' WHERE id = ?",
                (sealed_intent,),
            )
            connection.commit()
    finally:
        connection.close()


def test_the_trigger_refuses_a_raw_sql_delete(db_url, sealed_intent) -> None:
    path = db_url.replace("sqlite:///", "")
    connection = sqlite3.connect(
        path,
        # A busy timeout, because the application's engine holds this
        # same file open. Without one, SQLite raises "database is
        # locked" the instant the two overlap -- which is the flake
        # that made a declared-equivalent mutant look killed in one
        # tree and not another, and took three rounds to localise.
        timeout=30,
    )
    try:
        with pytest.raises(sqlite3.IntegrityError, match="intent_sealed"):
            connection.execute("DELETE FROM intents WHERE id = ?", (sealed_intent,))
            connection.commit()
    finally:
        connection.close()


def test_the_trigger_catches_a_value_set_to_null(db_url, guarded_sessions) -> None:
    """The case a `<>` comparison would let through.

    Requires a sealed column that actually holds a value, so that
    setting it to NULL is a real change. Clearing a column that was
    already NULL changes nothing and correctly triggers nothing.
    """
    with guarded_sessions() as session:
        execution_id = _make_execution(session, "ZZ-EXEC-NULL-1")
        intent_id = _make_intent(session, external_signal_ref="ZZ-SIGNAL-REF")
        assert seal_intent(
            session,
            intent_id,
            execution_id=execution_id,
            sealed_at=FILL_TIME,
            playbook_name=None,
        )
        session.commit()

    path = db_url.replace("sqlite:///", "")
    connection = sqlite3.connect(
        path,
        # A busy timeout, because the application's engine holds this
        # same file open. Without one, SQLite raises "database is
        # locked" the instant the two overlap -- which is the flake
        # that made a declared-equivalent mutant look killed in one
        # tree and not another, and took three rounds to localise.
        timeout=30,
    )
    try:
        with pytest.raises(sqlite3.IntegrityError, match="intent_sealed"):
            connection.execute(
                "UPDATE intents SET external_signal_ref = NULL WHERE id = ?",
                (intent_id,),
            )
            connection.commit()
    finally:
        connection.close()


def test_clearing_a_column_that_was_already_null_is_not_a_change(
    db_url, sealed_intent
) -> None:
    """The guard fires on changes, not on statements.

    Worth pinning: a trigger that fired on every UPDATE touching a
    sealed column would block the seal itself and every no-op write.
    """
    path = db_url.replace("sqlite:///", "")
    connection = sqlite3.connect(
        path,
        # A busy timeout, because the application's engine holds this
        # same file open. Without one, SQLite raises "database is
        # locked" the instant the two overlap -- which is the flake
        # that made a declared-equivalent mutant look killed in one
        # tree and not another, and took three rounds to localise.
        timeout=30,
    )
    try:
        connection.execute(
            "UPDATE intents SET external_signal_ref = NULL WHERE id = ?", (sealed_intent,)
        )
        connection.commit()
    finally:
        connection.close()


def test_the_trigger_permits_the_mutable_columns(db_url, sealed_intent) -> None:
    path = db_url.replace("sqlite:///", "")
    connection = sqlite3.connect(
        path,
        # A busy timeout, because the application's engine holds this
        # same file open. Without one, SQLite raises "database is
        # locked" the instant the two overlap -- which is the flake
        # that made a declared-equivalent mutant look killed in one
        # tree and not another, and took three rounds to localise.
        timeout=30,
    )
    try:
        connection.execute("UPDATE intents SET trade_id = NULL WHERE id = ?", (sealed_intent,))
        connection.commit()
    finally:
        connection.close()


# ══════════════════════════════════════════════════════════════════════
#  The race
# ══════════════════════════════════════════════════════════════════════


def test_two_concurrent_transactions_race_and_exactly_one_seals(db_url) -> None:
    """A real race, not two sequential calls.

    Two threads, two connections, two transactions, released together by
    a barrier so that both are inside the conditional UPDATE at the same
    time. Calling `seal_intent` twice in sequence proves the WHERE clause
    filters; it does not prove anything about what happens when both
    callers read the same NULL.

    The property under test is that exactly one call reports having
    sealed it. If `seal_intent` were a read-then-write, both would.
    """
    engine = create_engine(db_url, future=True, poolclass=None)

    @event.listens_for(engine, "connect")
    def _pragmas(dbapi_connection, _record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA busy_timeout=15000")
        cursor.close()

    factory = sessionmaker(engine, expire_on_commit=False, autoflush=False)

    with factory() as setup:
        execution_a = _make_execution(setup, "ZZ-EXEC-RACE-A")
        _make_execution(setup, "ZZ-EXEC-RACE-B")
        intent_id = _make_intent(setup)

    barrier = threading.Barrier(2)
    results: list[bool] = []
    errors: list[Exception] = []
    lock = threading.Lock()

    def contender(execution_id: int) -> None:
        try:
            with factory() as session:
                # Open the transaction before the barrier, so both
                # threads are genuinely inside one when released.
                session.execute(select(Intent).where(Intent.id == intent_id)).all()
                barrier.wait(timeout=20)
                sealed = seal_intent(
                    session,
                    intent_id,
                    execution_id=execution_id,
                    sealed_at=FILL_TIME,
                    playbook_name=None,
                )
                session.commit()
            with lock:
                results.append(sealed)
        except Exception as exc:  # noqa: BLE001 - recorded and asserted on below
            with lock:
                errors.append(exc)

    # Both contenders name the same execution, so that a double seal
    # cannot be masked by the unique constraint on sealed_by_execution_id
    # rejecting the second one for an unrelated reason. The conditional
    # UPDATE has to be what decides this.
    threads = [
        threading.Thread(target=contender, args=(execution_a,)),
        threading.Thread(target=contender, args=(execution_a,)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
        assert not thread.is_alive(), "a contender deadlocked"

    assert not errors, f"a contender raised: {errors}"
    assert len(results) == 2, "both contenders must have completed"
    assert sum(results) == 1, (
        f"exactly one transaction must seal the intent, got {results}. "
        "Two Trues means the seal is a read-then-write with a window "
        "between the check and the update."
    )

    with factory() as session:
        intent = session.get(Intent, intent_id)
        assert intent.sealed_at is not None
        assert intent.status is IntentStatus.SEALED

    engine.dispose()


def test_sealing_an_already_sealed_intent_reports_false(guarded_sessions, sealed_intent) -> None:
    """The sequential case too, since it is the common one on a replayed sync."""
    with guarded_sessions() as session:
        execution_id = _make_execution(session, "ZZ-EXEC-0002")
        assert (
            seal_intent(
                session,
                sealed_intent,
                execution_id=execution_id,
                sealed_at=FILL_TIME + timedelta(minutes=5),
                playbook_name=None,
            )
            is False
        )
        session.commit()


def test_the_original_seal_time_and_execution_survive(guarded_sessions, sealed_intent) -> None:
    with guarded_sessions() as session:
        execution_id = _make_execution(session, "ZZ-EXEC-0003")
        seal_intent(
            session,
            sealed_intent,
            execution_id=execution_id,
            sealed_at=FILL_TIME + timedelta(hours=3),
            playbook_name=None,
        )
        session.commit()

        intent = session.get(Intent, sealed_intent)
        assert intent.sealed_at.replace(tzinfo=UTC) == FILL_TIME
        assert intent.sealed_by_execution_id != execution_id


def test_the_flush_guard_is_registered_exactly_once() -> None:
    """`event.listen(Session, ...)` targets the class, not the factory.

    Every call to `create_sessionmaker` registered the same listener
    again, so the guard ran once per call on every flush -- and a suite
    that builds an application per test was adding one per test. The
    docstring said the listener was "attached to the sessionmaker
    here"; it was attached to every session in the process, N times
    over.
    """
    from sqlalchemy.orm import Session

    from ad_journal.db.seal import guard_sealed_intents
    from ad_journal.db.session import create_engine, create_sessionmaker

    def registrations() -> int:
        # Class-level listeners live in the dispatch's own per-class map.
        return sum(
            1
            for listener in Session.dispatch.before_flush._clslevel.get(Session, ())
            if listener is guard_sealed_intents
        )

    # A delta rather than an absolute count: fixtures elsewhere in this
    # file register the guard themselves, and the property under test is
    # what repeated calls to the factory add, not what the process
    # happens to be holding.
    before = registrations()
    engine = create_engine("sqlite+aiosqlite:///:memory:")
    for _ in range(3):
        create_sessionmaker(engine)
    after = registrations()

    assert after - before <= 1, (
        f"three calls added {after - before} registrations of the same listener"
    )
    assert after >= 1, "the flush guard ended up registered nowhere"


# ══════════════════════════════════════════════════════════════════════
#  The third layer, on its own
# ══════════════════════════════════════════════════════════════════════
#
# The seal has three layers: the route's pre-check, the ORM flush
# guard, and the database trigger. Every test of the trigger reached it
# by talking to the database directly, so no test ever asked what the
# API answers when the trigger is the only layer standing.
#
# It answered 500. The listener in `ad_journal.db.sanitise` replaces
# every driver error with a whitelisted failure, and the helper written
# to recognise the trigger tested for a `DBAPIError` and read `.orig` --
# neither of which a whitelisted failure is or has. The helper also had
# no caller. So the layer that holds when application code is bypassed
# entirely stopped being recognisable, and a client was told to retry
# something that can never succeed.


def test_the_trigger_alone_answers_409(api, monkeypatch) -> None:
    """Layers one and two stood down, so only the database can refuse.

    Standing them down is how a request that bypassed application code
    arrives -- a script, a future route, a bug. That is the case the
    trigger exists for, and it had never been asked what the API says.
    """
    from ad_journal.api.routes import intents as route
    from ad_journal.db import seal as seal_module

    created = api.post(
        "/api/intents",
        json={
            "symbol": "ZZALFA",
            "side": "LONG",
            "sec_type": "OPT",
            "thesis": "A hand-authored thesis for the seal's third layer",
            "conviction": 3,
            "emotion": "Calm",
            "on_plan_preopen": True,
        },
    )
    assert created.status_code == 201, created.text
    intent_id = created.json()["id"]

    # Seal it through the database, which is what a fill does.
    import sqlite3

    connection = sqlite3.connect(
        api.database_path,
        # A busy timeout, because the application's engine holds this
        # same file open. Without one, SQLite raises "database is
        # locked" the instant the two overlap -- which is the flake
        # that made a declared-equivalent mutant look killed in one
        # tree and not another, and took three rounds to localise.
        timeout=30,
    )
    try:
        connection.execute(
            "INSERT INTO executions (exec_id, account_ref, conid, symbol, "
            "sec_type, side, quantity, price, multiplier, commission, "
            "currency, executed_at, is_expiration, is_void, ingested_at) "
            "VALUES ('ZZ-SEAL-3', 'ZZ-TEST-ACCOUNT-1', 'ZZ-CONID-1', "
            "'ZZALFA', 'OPT', 'BOT', 1, 1, 100, 0, 'USD', "
            "'2031-03-04 14:30:00+00:00', 0, 0, '2031-03-04 14:30:00+00:00')"
        )
        execution_id = connection.execute(
            "SELECT id FROM executions WHERE exec_id='ZZ-SEAL-3'"
        ).fetchone()[0]
        connection.execute(
            "UPDATE intents SET sealed_at=?, sealed_by_execution_id=?, "
            "status='sealed' WHERE id=?",
            ("2031-03-04 14:30:00+00:00", execution_id, intent_id),
        )
        connection.commit()
    finally:
        connection.close()

    # Layer one: the route's pre-check.
    async def _no_pre_check(*args, **kwargs):
        return None

    monkeypatch.setattr(route, "_refuse_if_sealed", _no_pre_check)

    # Layer two: the ORM flush guard.
    monkeypatch.setattr(
        seal_module, "_changed_sealed_fields", lambda session, instance: ()
    )

    response = api.patch(
        f"/api/intents/{intent_id}",
        json={"thesis": "An edit that must not be accepted"},
    )

    assert response.status_code == 409, (
        f"the trigger fired and the API answered {response.status_code}. "
        f"A 500 tells a client to retry something that can never succeed, "
        f"and the seal is this product's core guarantee."
    )
    assert response.json()["error"]["code"] == "intent_sealed"


def test_the_trigger_is_what_refused_it(api, monkeypatch) -> None:
    """The control: with the trigger dropped, the edit goes through.

    Without this, the test above could be passing because one of the
    layers it stood down is still standing.
    """
    import sqlite3

    from ad_journal.api.routes import intents as route
    from ad_journal.db import seal as seal_module

    created = api.post(
        "/api/intents",
        json={
            "symbol": "ZZBETA",
            "side": "LONG",
            "sec_type": "OPT",
            "thesis": "A hand-authored thesis for the negative control",
            "conviction": 3,
            "emotion": "Calm",
            "on_plan_preopen": True,
        },
    )
    intent_id = created.json()["id"]

    connection = sqlite3.connect(
        api.database_path,
        # A busy timeout, because the application's engine holds this
        # same file open. Without one, SQLite raises "database is
        # locked" the instant the two overlap -- which is the flake
        # that made a declared-equivalent mutant look killed in one
        # tree and not another, and took three rounds to localise.
        timeout=30,
    )
    try:
        names = [
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger'"
            )
        ]
        assert names, "no triggers are installed, so this control proves nothing"
        for name in names:
            connection.execute(f"DROP TRIGGER {name}")
        # A complete seal: `ck_intents_seal_is_complete` requires the
        # timestamp and the execution together, so half a seal is
        # refused by a constraint and this control would never reach
        # the edit it is about.
        connection.execute(
            "INSERT INTO executions (exec_id, account_ref, conid, symbol, "
            "sec_type, side, quantity, price, multiplier, commission, "
            "currency, executed_at, is_expiration, is_void, ingested_at) "
            "VALUES ('ZZ-SEAL-4', 'ZZ-TEST-ACCOUNT-1', 'ZZ-CONID-1', "
            "'ZZBETA', 'OPT', 'BOT', 1, 1, 100, 0, 'USD', "
            "'2031-03-04 14:30:00+00:00', 0, 0, '2031-03-04 14:30:00+00:00')"
        )
        execution_id = connection.execute(
            "SELECT id FROM executions WHERE exec_id='ZZ-SEAL-4'"
        ).fetchone()[0]
        connection.execute(
            "UPDATE intents SET sealed_at=?, sealed_by_execution_id=?, "
            "status='sealed' WHERE id=?",
            ("2031-03-04 14:30:00+00:00", execution_id, intent_id),
        )
        connection.commit()
    finally:
        connection.close()

    async def _no_pre_check(*args, **kwargs):
        return None

    monkeypatch.setattr(route, "_refuse_if_sealed", _no_pre_check)
    monkeypatch.setattr(
        seal_module, "_changed_sealed_fields", lambda session, instance: ()
    )

    response = api.patch(
        f"/api/intents/{intent_id}",
        json={"thesis": "An edit nothing is left to refuse"},
    )
    assert response.status_code != 409, (
        "something other than the trigger is refusing this, so the test "
        "above is not measuring the trigger"
    )
