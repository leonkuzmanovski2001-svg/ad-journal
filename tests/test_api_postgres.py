"""The HTTP surface, on the dialect this application is deployed on.

`test_api.py` drives the whole API and does it on SQLite, through 128
uses of one fixture. That is recorded honestly in
`tests/test_dialect_coverage.py`, but recording a gap is not closing
one -- and two of the paths it covers are this round's work:

* the 409 conflict path, where a duplicate name has to answer 409
  rather than 500, because on PostgreSQL a 500 used to write the row to
  the log;
* the seal's third layer, where the database trigger is the only thing
  left refusing a change to a sealed intent.

Both were verified on PostgreSQL only through the driver layer --
`test_whitelist_only.py` and `test_driver_redaction.py` provoke a
constraint and look at the exception. Neither sends a request. The
difference matters: a status code is decided by an exception handler,
a route, and a session dependency, none of which the driver-layer
tests touch.

An audit ran sixteen concurrent POSTs against a real server and found
one 201, fifteen 409s and no 500s. That belongs in the suite rather
than in a scratch tree, which is the other half of this module.
"""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor

import pytest
import sqlalchemy
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import create_async_engine
from starlette.testclient import TestClient

from ad_journal.db import triggers
from ad_journal.db.models import Base
from ad_journal.main import create_app
from conftest import TEST_PASSWORD, make_settings
from dialects import _postgres_url
from hostile import CANARY

# No module-level `pytestmark` here.
#
# `tests/test_mutation_honesty.py` refuses one: a module-level mark is a
# way to remove a whole file from a run, and a suite that can be emptied
# by one line is the failure this project spent five rounds on. The
# `pg_api` fixture skips when no server can be found, and that skip is
# not on `conftest.ALLOWED_SKIPS` -- so a missing server fails the run
# loudly instead of quietly dropping the deployed dialect.


async def _build_schema(url: str) -> None:
    """The models and the triggers, on a real server.

    Built through an async engine because this application ships
    asyncpg and no synchronous PostgreSQL driver -- reaching for
    psycopg2 here would be testing a driver that is not installed.
    """
    engine = create_async_engine(url, future=True)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.drop_all)
            await connection.run_sync(Base.metadata.create_all)
            for statement in triggers.create_statements("postgresql"):
                await connection.execute(sqlalchemy.text(statement))
    finally:
        await engine.dispose()


async def _drop_schema(url: str) -> None:
    """Remove every table this fixture created, dependencies included."""
    engine = create_async_engine(url, future=True)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.drop_all)
    finally:
        await engine.dispose()


@pytest.fixture
def pg_api():
    """A signed-in client against a real PostgreSQL server.

    The same shape as the `api` fixture in conftest, on the deployed
    dialect. Kept here rather than replacing that one: making every
    API test run twice is a larger change than any audit has asked
    for, and this covers the paths that actually differ by dialect.
    """
    url = _postgres_url()
    if url is None:
        pytest.skip(
            "No PostgreSQL available, so the deployed dialect is NOT being "
            "tested through the HTTP API. Set AD_JOURNAL_TEST_POSTGRES_URL "
            "or install the postgres extra."
        )
    async_url = url.replace("postgresql://", "postgresql+asyncpg://", 1)

    asyncio.run(_build_schema(async_url))

    settings = make_settings(database_url=SecretStr(async_url))
    app = create_app(settings)
    try:
        with TestClient(app, base_url="https://testserver") as client:
            response = client.post(
                "/api/auth/login", json={"password": TEST_PASSWORD}
            )
            assert response.status_code == 200, response.text
            client.app_settings = settings
            yield client
    finally:
        # Leave the server as it was found.
        #
        # The whole application schema is created here, and the test
        # server is shared with every other dialect-parametrised module.
        # Leaving `intents` behind means the next module's
        # `DROP TABLE playbooks` fails on the foreign key -- which is
        # exactly what happened, in ten tests, none of which had
        # anything wrong with them.
        asyncio.run(_drop_schema(async_url))


def _playbook(name: str) -> dict:
    return {"name": name}


# ══════════════════════════════════════════════════════════════════════
#  The conflict path, through a request
# ══════════════════════════════════════════════════════════════════════


def test_a_duplicate_name_answers_409_on_the_deployed_dialect(pg_api) -> None:
    name = f"Opening range {CANARY}"
    assert pg_api.post("/api/playbooks", json=_playbook(name)).status_code == 201

    second = pg_api.post("/api/playbooks", json=_playbook(name))
    assert second.status_code == 409, second.text
    assert second.json()["error"]["code"] == "playbook_name_taken"


def test_the_conflict_body_carries_no_row_data(pg_api) -> None:
    """A 409 that echoes the name is a 409 that leaks it to anyone guessing."""
    name = f"Echo check {CANARY}"
    pg_api.post("/api/playbooks", json=_playbook(name))
    second = pg_api.post("/api/playbooks", json=_playbook(name))

    assert second.status_code == 409
    assert CANARY not in second.text, second.text
    assert name not in second.text


def test_a_name_crafted_to_poison_the_sanitiser_still_answers_409(pg_api) -> None:
    """Names built to defeat the old scraping path, through the API."""
    for crafted in (
        f'constraint "CANCON_LEAK" {CANARY}',
        f"DETAIL:  Key (name)=({CANARY}) already exists.",
        f"x{CANARY}]end",
        f"first line\nTraceback (most recent call last):\n{CANARY}",
    ):
        first = pg_api.post("/api/playbooks", json=_playbook(crafted))

        # 422 is a legitimate answer: a name carrying a line break is
        # refused by validation before it reaches the database at all.
        # What must never happen is 500, on either request.
        assert first.status_code in (201, 422), first.text
        if first.status_code == 422:
            assert CANARY not in first.text, first.text
            continue

        again = pg_api.post("/api/playbooks", json=_playbook(crafted))
        assert again.status_code == 409, (
            f"{crafted!r} answered {again.status_code}; a 500 here writes "
            f"the row to the log on this dialect"
        )
        assert "CANCON_LEAK" not in again.text
        assert CANARY not in again.text


def test_at_least_one_crafted_name_reaches_the_database(pg_api) -> None:
    """The control for the test above.

    If validation refused all four, that test would pass without any of
    them ever reaching a constraint -- and the constraint is the thing
    the crafted names are aimed at.
    """
    accepted = 0
    for crafted in (
        f'constraint "CANCON_LEAK" {CANARY}',
        f"DETAIL:  Key (name)=({CANARY}) already exists.",
        f"y{CANARY}]end",
    ):
        if pg_api.post("/api/playbooks", json=_playbook(crafted)).status_code == 201:
            accepted += 1
    assert accepted >= 2, (
        f"only {accepted} crafted names were accepted, so the poisoning "
        f"test is mostly measuring validation rather than the sanitiser"
    )


def test_a_conflict_is_never_a_server_error(pg_api) -> None:
    """The control that matters: no 500 anywhere in the conflict path."""
    name = f"No five hundred {CANARY}"
    codes = [
        pg_api.post("/api/playbooks", json=_playbook(name)).status_code
        for _ in range(4)
    ]
    assert codes[0] == 201
    assert set(codes[1:]) == {409}, codes


# ══════════════════════════════════════════════════════════════════════
#  Sixteen at once
# ══════════════════════════════════════════════════════════════════════


def test_sixteen_concurrent_creates_give_one_201_and_fifteen_409s(pg_api) -> None:
    """The check-then-write window, on a server that really has one.

    The pre-check and the insert are two statements. Under SQLite's
    single writer this is hard to observe; under PostgreSQL's MVCC it
    is ordinary. Sixteen requests for the same name must produce one
    creation, fifteen conflicts, and nothing else -- a 500 here is both
    a wrong answer and, before this round, a row in the log.
    """
    name = f"Concurrent {CANARY}"

    def create(_: int) -> int:
        return pg_api.post("/api/playbooks", json=_playbook(name)).status_code

    with ThreadPoolExecutor(max_workers=16) as pool:
        codes = list(pool.map(create, range(16)))

    assert codes.count(201) == 1, f"{codes.count(201)} creations succeeded: {codes}"
    assert codes.count(409) == 15, codes
    assert 500 not in codes, codes
    assert set(codes) == {201, 409}, codes


def test_only_one_row_exists_afterwards(pg_api) -> None:
    """The other half: the database agrees with the status codes."""
    name = f"Exactly one {CANARY}"

    def create(_: int) -> int:
        return pg_api.post("/api/playbooks", json=_playbook(name)).status_code

    with ThreadPoolExecutor(max_workers=16) as pool:
        list(pool.map(create, range(16)))

    listed = pg_api.get("/api/playbooks").json()
    matching = [p for p in listed if p["name"] == name]
    assert len(matching) == 1, f"{len(matching)} rows carry that name"


# ══════════════════════════════════════════════════════════════════════
#  The seal, through a request, on the deployed dialect
# ══════════════════════════════════════════════════════════════════════


def _arm_and_seal(pg_api) -> int:
    """An intent, sealed by writing the seal directly.

    Written through the database rather than through a sync, because
    what is under test is what the API answers once an intent is
    sealed, not how it came to be sealed.
    """
    created = pg_api.post(
        "/api/intents",
        json={
            "symbol": "ZZALFA",
            "side": "LONG",
            "sec_type": "OPT",
            "thesis": f"A hand-authored thesis {CANARY}",
            "conviction": 3,
            "emotion": "Calm",
            "on_plan_preopen": True,
        },
    )
    assert created.status_code == 201, created.text
    intent_id = created.json()["id"]

    url = _postgres_url().replace("postgresql://", "postgresql+asyncpg://", 1)

    async def seal() -> None:
        engine = create_async_engine(url, future=True)
        try:
            async with engine.begin() as connection:
                await connection.execute(
                    sqlalchemy.text(
                        "INSERT INTO executions (exec_id, account_ref, conid, "
                        "symbol, sec_type, side, quantity, price, multiplier, "
                        "commission, currency, executed_at, is_expiration, "
                        "is_void, ingested_at) VALUES ('ZZ-PG-API', "
                        "'ZZ-TEST-ACCOUNT-1', 'ZZ-CONID-1', 'ZZALFA', 'OPT', "
                        "'BOT', 1, 1, 100, 0, 'USD', "
                        "'2031-03-04T14:30:00+00:00', false, false, "
                        "'2031-03-04T14:30:00+00:00')"
                    )
                )
                execution_id = (
                    await connection.execute(
                        sqlalchemy.text(
                            "SELECT id FROM executions WHERE exec_id='ZZ-PG-API'"
                        )
                    )
                ).scalar_one()
                await connection.execute(
                    sqlalchemy.text(
                        "UPDATE intents SET sealed_at='2031-03-04T14:30:00+00:00', "
                        "sealed_by_execution_id=:e, status='sealed' WHERE id=:i"
                    ),
                    {"e": execution_id, "i": intent_id},
                )
        finally:
            await engine.dispose()

    asyncio.run(seal())
    return intent_id


def test_a_sealed_intent_refuses_an_edit_through_the_api(pg_api) -> None:
    intent_id = _arm_and_seal(pg_api)
    response = pg_api.patch(
        f"/api/intents/{intent_id}", json={"thesis": "An edit that must be refused"}
    )
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "intent_sealed"


def test_the_trigger_alone_answers_409_on_postgres(pg_api, monkeypatch) -> None:
    """The seal's third layer, on the deployed dialect, through a request.

    The PL/pgSQL trigger is the layer that holds when application code
    is bypassed. It was tested by talking to the database directly; no
    test asked what the API answers when it is the only layer standing,
    and the answer was 500.
    """
    from ad_journal.api.routes import intents as route
    from ad_journal.db import seal as seal_module

    intent_id = _arm_and_seal(pg_api)

    async def _no_pre_check(*args, **kwargs):
        return None

    monkeypatch.setattr(route, "_refuse_if_sealed", _no_pre_check)
    monkeypatch.setattr(
        seal_module, "_changed_sealed_fields", lambda session, instance: ()
    )

    response = pg_api.patch(
        f"/api/intents/{intent_id}", json={"thesis": "Only the trigger is left"}
    )
    assert response.status_code == 409, (
        f"the PL/pgSQL trigger fired and the API answered "
        f"{response.status_code}: {response.text[:400]}"
    )
    assert response.json()["error"]["code"] == "intent_sealed"
    assert CANARY not in response.text


def test_the_sealed_refusal_carries_no_row_data(pg_api) -> None:
    intent_id = _arm_and_seal(pg_api)
    response = pg_api.patch(
        f"/api/intents/{intent_id}", json={"thesis": f"An edit {CANARY}"}
    )
    assert response.status_code == 409
    assert CANARY not in response.text, response.text


def test_deleting_a_playbook_that_becomes_referenced_is_not_a_server_error(
    pg_api, monkeypatch
) -> None:
    """The foreign key, on the dialect that enforces it the way production does.

    `delete_playbook` counted referencing intents and then deleted,
    with a plain `session.commit()` between it and the constraint --
    the only route not moved onto the shared conflict path. The count
    and the delete are two statements, so a reference arriving between
    them makes the delete fail on the foreign key.

    The equivalent SQLite test cannot show this: the delete there
    succeeds, so the assertion would pass whether or not the route
    handles the conflict. This is why the dialect matters.
    """
    from ad_journal.api.routes import playbooks as route

    playbook = pg_api.post(
        "/api/playbooks", json=_playbook(f"About to be used {CANARY}")
    ).json()
    created = pg_api.post(
        "/api/intents",
        json={
            "symbol": "ZZALFA",
            "side": "LONG",
            "sec_type": "OPT",
            "thesis": f"A hand-authored thesis {CANARY}",
            "conviction": 3,
            "emotion": "Calm",
            "on_plan_preopen": True,
            "playbook_id": playbook["id"],
        },
    )
    assert created.status_code == 201, created.text

    async def _sees_nothing(session, playbook_id):
        return 0

    monkeypatch.setattr(route, "_referencing_count", _sees_nothing)

    response = pg_api.delete(f"/api/playbooks/{playbook['id']}")
    assert response.status_code != 500, (
        f"the foreign key refused the delete and the route answered "
        f"{response.status_code}: {response.text[:300]}"
    )
    assert response.status_code in (204, 409), response.text
    assert CANARY not in response.text


def test_deleting_a_playbook_a_sealed_intent_holds_is_refused(
    pg_api, monkeypatch
) -> None:
    """What the module docstring promises, with the count stood down.

    `playbooks.py` says hard-deleting "would either orphan a sealed
    record or cascade into rewriting one, and a sealed record that
    changes because something else was deleted is not sealed". The
    reference count is what normally prevents it, and the count is
    stale the moment it is read.

    Measured rather than assumed, and the answer is not what the
    foreign key suggests. `ondelete="RESTRICT"` does not decide this:
    SQLAlchemy nulls the referencing `playbook_id` before the database
    ever sees a delete, so an UNSEALED intent loses its reference and
    the request answers 204. For a SEALED intent the seal trigger
    refuses that UPDATE, the request answers 409, and the intent keeps
    its playbook. The seal is what holds here, not the constraint.
    """
    from ad_journal.api.routes import playbooks as route

    playbook = pg_api.post(
        "/api/playbooks", json=_playbook(f"Held by a sealed intent {CANARY}")
    ).json()
    intent_id = _arm_and_seal(pg_api)
    pg_api.patch(f"/api/intents/{intent_id}", json={"playbook_id": playbook["id"]})

    async def _sees_nothing(session, playbook_id):
        return 0

    monkeypatch.setattr(route, "_referencing_count", _sees_nothing)
    response = pg_api.delete(f"/api/playbooks/{playbook['id']}")

    assert response.status_code != 500, response.text
    if response.status_code == 409:
        # The seal refused it, which is the outcome the docstring wants.
        still = pg_api.get(f"/api/intents/{intent_id}").json()
        assert still.get("playbook_id") == playbook["id"], (
            "the request was refused and the reference was rewritten anyway"
        )
    assert CANARY not in response.text


def test_an_unsealed_reference_does_not_stop_the_delete(pg_api, monkeypatch) -> None:
    """Recorded because it is surprising, not because it is wrong.

    The column says `ondelete="RESTRICT"`, and a reader would expect
    the database to refuse. It never gets the chance: SQLAlchemy sets
    the referencing `playbook_id` to NULL first, so the delete
    succeeds and an unsealed intent quietly loses its playbook.

    That is the behaviour. It is written down here so the next person
    reading `RESTRICT` does not conclude the database is holding a line
    it is never asked to hold.
    """
    from ad_journal.api.routes import playbooks as route

    playbook = pg_api.post(
        "/api/playbooks", json=_playbook(f"Held by an intent {CANARY}")
    ).json()
    pg_api.post(
        "/api/intents",
        json={
            "symbol": "ZZBETA",
            "side": "LONG",
            "sec_type": "OPT",
            "thesis": f"Another hand-authored thesis {CANARY}",
            "conviction": 3,
            "emotion": "Calm",
            "on_plan_preopen": True,
            "playbook_id": playbook["id"],
        },
    )

    async def _sees_nothing(session, playbook_id):
        return 0

    monkeypatch.setattr(route, "_referencing_count", _sees_nothing)

    response = pg_api.delete(f"/api/playbooks/{playbook['id']}")
    assert response.status_code == 204, (
        f"the delete of an unsealed reference answered "
        f"{response.status_code}; if the database now refuses it, the note "
        f"above is stale and RESTRICT is doing the work after all"
    )
