"""The API surface.

Three claims get most of the attention here: a sealed intent cannot be
edited through any route, list endpoints refuse rather than silently
truncate, and the sync endpoint needs its own secret on top of a
session.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, date, datetime, timedelta

import pytest

from ad_journal.db.enums import Emotion, Grade, Mistake
from conftest import TEST_SYNC_SECRET

ARMED = {
    "symbol": "zzalfa",
    "side": "LONG",
    "sec_type": "OPT",
    "thesis": "A hand-authored thesis belonging to no real strategy",
    "conviction": 3,
    "emotion": "Calm",
    "on_plan_preopen": True,
}


def arm(api, **overrides) -> dict:
    body = {**ARMED, **overrides}
    response = api.post("/api/intents", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def seal_directly(api, intent_id: int) -> None:
    """Seal by writing the database, as the matcher does.

    Deliberately not through an API route: there is no route that seals,
    because sealing is something a broker fill causes and not something
    a client asserts.
    """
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
            "INSERT INTO executions (exec_id, account_ref, conid, symbol, sec_type, "
            "side, quantity, price, multiplier, commission, currency, executed_at, "
            "is_expiration, is_void, ingested_at) VALUES "
            "('ZZ-SEAL-1','ZZ-TEST-ACCOUNT-1','ZZ-CONID-1','ZZALFA','OPT','BOT',1,1,100,0,"
            "'USD','2031-03-04 14:30:00',0,0,'2031-03-04 14:30:00')"
        )
        execution_id = connection.execute(
            "SELECT id FROM executions WHERE exec_id='ZZ-SEAL-1'"
        ).fetchone()[0]
        connection.execute(
            "UPDATE intents SET sealed_at='2031-03-04 14:30:00', "
            "sealed_by_execution_id=?, status='sealed' WHERE id=?",
            (execution_id, intent_id),
        )
        connection.commit()
    finally:
        connection.close()


# ══════════════════════════════════════════════════════════════════════
#  Nothing is seeded
# ══════════════════════════════════════════════════════════════════════


def test_a_new_install_has_no_playbooks(api) -> None:
    """The empty state the interface is supposed to show."""
    assert api.get("/api/playbooks").json() == []


def test_a_new_install_has_no_trades_or_intents(api) -> None:
    assert api.get("/api/intents").json() == []
    assert api.get("/api/trades").json()["items"] == []


# ══════════════════════════════════════════════════════════════════════
#  Fixed vocabularies
# ══════════════════════════════════════════════════════════════════════


def test_the_enums_endpoint_serves_the_vocabularies(api) -> None:
    """So the frontend never keeps its own copy and disagrees."""
    body = api.get("/api/enums").json()
    assert len(body["mistakes"]) == 12
    assert body["grades"] == ["A", "B", "C", "D", "F"]
    assert set(body["mistakes"]) == {m.value for m in Mistake}
    assert set(body["emotions"]) == {e.value for e in Emotion}


# ══════════════════════════════════════════════════════════════════════
#  Playbooks
# ══════════════════════════════════════════════════════════════════════


def test_a_playbook_round_trips(api) -> None:
    created = api.post(
        "/api/playbooks",
        json={"name": "  A Setup  ", "entry_criteria": "invented criteria", "hue_index": 2},
    ).json()
    assert created["name"] == "A Setup"

    fetched = api.get(f"/api/playbooks/{created['id']}").json()
    assert fetched == created

    updated = api.patch(
        f"/api/playbooks/{created['id']}", json={"hue_index": 4}
    ).json()
    assert updated["hue_index"] == 4


def test_duplicate_playbook_names_are_refused(api) -> None:
    api.post("/api/playbooks", json={"name": "A Setup"})
    clash = api.post("/api/playbooks", json={"name": "a setup"})
    assert clash.status_code == 409
    assert clash.json()["error"]["code"] == "playbook_name_taken"


def test_a_blank_playbook_name_is_refused(api) -> None:
    assert api.post("/api/playbooks", json={"name": "   "}).status_code == 422


def test_an_unused_playbook_is_deleted_outright(api) -> None:
    created = api.post("/api/playbooks", json={"name": "A Setup"}).json()
    assert api.delete(f"/api/playbooks/{created['id']}").status_code == 204
    assert api.get(f"/api/playbooks/{created['id']}").status_code == 404


def test_a_referenced_playbook_is_archived_not_deleted(api) -> None:
    """Deleting it would orphan a sealed record or cascade into rewriting one."""
    playbook = api.post("/api/playbooks", json={"name": "A Setup"}).json()
    arm(api, playbook_id=playbook["id"])

    assert api.delete(f"/api/playbooks/{playbook['id']}").status_code == 204

    still_there = api.get(f"/api/playbooks/{playbook['id']}").json()
    assert still_there["archived_at"] is not None
    assert still_there["is_active"] is False
    assert api.get("/api/playbooks").json() == []
    assert len(api.get("/api/playbooks?include_archived=true").json()) == 1


# ══════════════════════════════════════════════════════════════════════
#  Intents, armed
# ══════════════════════════════════════════════════════════════════════


def test_arming_an_intent_normalises_and_derives(api) -> None:
    intent = arm(api, entry_px=2.0, stop_px=1.0, target_px=4.0)
    assert intent["symbol"] == "ZZALFA"
    assert intent["status"] == "armed"
    assert intent["sealed_at"] is None
    # |4 - 2| / |2 - 1|
    assert intent["planned_r"] == pytest.approx(2.0)


def test_an_armed_intent_can_be_edited(api) -> None:
    intent = arm(api)
    updated = api.patch(
        f"/api/intents/{intent['id']}",
        json={"thesis": "Revised before any fill arrived", "conviction": 5},
    )
    assert updated.status_code == 200
    assert updated.json()["conviction"] == 5


def test_an_armed_intent_can_be_deleted(api) -> None:
    intent = arm(api)
    assert api.delete(f"/api/intents/{intent['id']}").status_code == 204
    assert api.get(f"/api/intents/{intent['id']}").status_code == 404


def test_the_request_body_cannot_assert_a_seal(api) -> None:
    """There is no field a client can send that sets `sealed_at`.

    Sealing is caused by a broker fill. A field the client can write is
    a field the client can lie about.
    """
    response = api.post(
        "/api/intents",
        json={
            **ARMED,
            "sealed_at": "2020-01-01T00:00:00Z",
            "status": "sealed",
            "trade_id": 99,
        },
    )
    assert response.status_code == 201
    body = response.json()
    assert body["sealed_at"] is None
    assert body["status"] == "armed"
    assert body["trade_id"] is None


def test_an_intent_snapshots_the_days_context(api) -> None:
    today = datetime.now(UTC).date().isoformat()
    api.put(
        f"/api/market-context/{today}",
        json={"regime": "an invented regime label", "gamma_note": "an invented note"},
    )
    intent = arm(api)
    assert intent["regime"] == "an invented regime label"
    assert intent["gamma_note"] == "an invented note"


def test_editing_the_context_afterwards_does_not_reach_sealed_intents(api) -> None:
    today = datetime.now(UTC).date().isoformat()
    api.put(f"/api/market-context/{today}", json={"regime": "first"})
    intent = arm(api)
    seal_directly(api, intent["id"])

    api.put(f"/api/market-context/{today}", json={"regime": "second"})
    assert api.get(f"/api/intents/{intent['id']}").json()["regime"] == "first"


def test_risk_usd_is_derived_from_account_equity(api) -> None:
    api.put("/api/settings", json={"account_equity": 50000})
    intent = arm(api, risk_pct=1.0)
    assert intent["risk_usd"] == pytest.approx(500.0)


# ══════════════════════════════════════════════════════════════════════
#  Intents, sealed: layer one of three
# ══════════════════════════════════════════════════════════════════════


def test_a_sealed_intent_refuses_a_patch_with_409(api) -> None:
    intent = arm(api)
    seal_directly(api, intent["id"])

    response = api.patch(f"/api/intents/{intent['id']}", json={"thesis": "rewritten"})
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "intent_sealed"


def test_a_sealed_intent_refuses_a_delete_with_409(api) -> None:
    intent = arm(api)
    seal_directly(api, intent["id"])
    response = api.delete(f"/api/intents/{intent['id']}")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "intent_sealed"


def test_a_sealed_intent_refuses_a_cancel_with_409(api) -> None:
    intent = arm(api)
    seal_directly(api, intent["id"])
    assert api.post(f"/api/intents/{intent['id']}/cancel").status_code == 409


def test_the_seal_check_runs_before_body_validation(api) -> None:
    """A sealed record answers 409 whatever was sent.

    Answering 422 for a malformed body would imply a well-formed one
    might have been accepted.
    """
    intent = arm(api)
    seal_directly(api, intent["id"])

    response = api.patch(
        f"/api/intents/{intent['id']}",
        json={"conviction": 99, "emotion": "Euphoric", "nonsense": True},
    )
    assert response.status_code == 409, "validation ran before the seal check"
    assert response.json()["error"]["code"] == "intent_sealed"


def test_nothing_changes_after_a_refused_edit(api) -> None:
    intent = arm(api)
    seal_directly(api, intent["id"])
    api.patch(f"/api/intents/{intent['id']}", json={"thesis": "rewritten"})
    assert api.get(f"/api/intents/{intent['id']}").json()["thesis"] == ARMED["thesis"]


def test_a_refused_edit_is_recorded_in_the_audit(api) -> None:
    """The claim becomes something with evidence behind it."""
    intent = arm(api)
    seal_directly(api, intent["id"])
    api.patch(f"/api/intents/{intent['id']}", json={"thesis": "rewritten"})
    api.delete(f"/api/intents/{intent['id']}")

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
        rows = connection.execute(
            "SELECT action, http_status FROM intent_audit WHERE intent_id=? ORDER BY id",
            (intent["id"],),
        ).fetchall()
    finally:
        connection.close()

    assert rows == [("update_rejected", 409), ("delete_rejected", 409)]


def test_the_audit_records_no_content(api) -> None:
    """It records that an attempt happened, never what it tried to write."""
    intent = arm(api)
    seal_directly(api, intent["id"])
    api.patch(
        f"/api/intents/{intent['id']}", json={"thesis": "A-DISTINCTIVE-REWRITE-ATTEMPT"}
    )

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
        dump = " ".join(
            str(value)
            for row in connection.execute("SELECT * FROM intent_audit")
            for value in row
        )
    finally:
        connection.close()
    assert "A-DISTINCTIVE-REWRITE-ATTEMPT" not in dump


# ══════════════════════════════════════════════════════════════════════
#  List bounds
# ══════════════════════════════════════════════════════════════════════

LIST_ENDPOINTS = [
    "/api/playbooks",
    "/api/intents",
    "/api/trades",
    "/api/journal",
]


@pytest.mark.parametrize("path", LIST_ENDPOINTS)
@pytest.mark.parametrize("limit", [0, -1, -100])
def test_a_non_positive_limit_is_refused(api, path, limit) -> None:
    response = api.get(f"{path}?limit={limit}")
    assert response.status_code == 422, path
    assert response.json()["error"]["code"] == "invalid_limit"


@pytest.mark.parametrize("path", LIST_ENDPOINTS)
def test_a_limit_above_the_cap_is_refused_not_clamped(api, path) -> None:
    """Silently clamping hands back a page that looks complete and is not."""
    response = api.get(f"{path}?limit=100000")
    assert response.status_code == 422, path
    assert response.json()["error"]["code"] == "limit_too_large"
    assert response.json()["error"]["detail"]["maximum"] == 200


@pytest.mark.parametrize("path", LIST_ENDPOINTS)
def test_a_negative_offset_is_refused(api, path) -> None:
    response = api.get(f"{path}?offset=-1")
    assert response.status_code == 422, path
    assert response.json()["error"]["code"] == "invalid_offset"


@pytest.mark.parametrize("path", LIST_ENDPOINTS)
def test_the_maximum_limit_is_accepted(api, path) -> None:
    """The negative control: the bound is not rejecting everything."""
    assert api.get(f"{path}?limit=200").status_code == 200, path


def test_the_limit_actually_limits(api) -> None:
    for index in range(5):
        api.post("/api/playbooks", json={"name": f"Setup {index}"})
    assert len(api.get("/api/playbooks?limit=2").json()) == 2
    assert len(api.get("/api/playbooks?limit=2&offset=4").json()) == 1


# ══════════════════════════════════════════════════════════════════════
#  Sync
# ══════════════════════════════════════════════════════════════════════


def test_sync_needs_its_own_secret_on_top_of_a_session(api) -> None:
    """A valid browser session is not sufficient to trigger a fetch."""
    response = api.post("/api/sync/flex")
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "bad_sync_secret"


def test_a_wrong_sync_secret_is_refused(api) -> None:
    response = api.post("/api/sync/flex", headers={"X-Sync-Secret": "y" * 63 + "z"})
    assert response.status_code == 403


def test_the_sync_secret_alone_is_not_enough_without_a_session(api) -> None:
    """Both guards, not either."""
    api.cookies.clear()
    response = api.post("/api/sync/flex", headers={"X-Sync-Secret": TEST_SYNC_SECRET})
    assert response.status_code == 401


def test_sync_with_both_credentials_reaches_the_client(api) -> None:
    """Unconfigured here, so it reports that rather than calling out."""
    response = api.post("/api/sync/flex", headers={"X-Sync-Secret": TEST_SYNC_SECRET})
    assert response.status_code == 200
    body = response.json()
    assert body["error_code"] == "not_configured"
    assert body["executions_new"] == 0


def test_sync_status_is_readable_without_the_sync_secret(api) -> None:
    """Reading the last result is a normal authenticated request."""
    body = api.get("/api/sync/status").json()
    assert body["configured"] is False
    assert body["running"] is False


def test_a_failed_sync_records_a_code_and_no_message(api) -> None:
    api.post("/api/sync/flex", headers={"X-Sync-Secret": TEST_SYNC_SECRET})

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
        rows = connection.execute("SELECT * FROM sync_runs").fetchall()
        columns = [d[0] for d in connection.execute("SELECT * FROM sync_runs").description]
    finally:
        connection.close()

    assert rows
    # There is no column here that could hold a broker message.
    assert "error_message" not in columns
    assert "detail" not in columns
    assert dict(zip(columns, rows[0]))["error_code"] == "not_configured"


# ══════════════════════════════════════════════════════════════════════
#  Journal and settings
# ══════════════════════════════════════════════════════════════════════


def test_a_journal_day_round_trips(api) -> None:
    today = datetime.now(UTC).date().isoformat()
    saved = api.put(
        f"/api/journal/{today}",
        json={"adherence": 4, "sleep_hours": 7, "energy": 3, "lesson": "One line"},
    )
    assert saved.status_code == 200
    assert saved.json()["adherence"] == 4
    assert api.get(f"/api/journal/{today}").json()["lesson"] == "One line"


def test_a_journal_day_reports_a_suggested_unplanned_count(api) -> None:
    """Prefilled from the data, so a two-minute form stays two minutes."""
    today = datetime.now(UTC).date().isoformat()
    body = api.get(f"/api/journal/{today}").json()
    assert body["suggested_unplanned_trades"] == 0
    assert body["trade_count"] == 0


def test_out_of_range_journal_answers_are_refused(api) -> None:
    today = datetime.now(UTC).date().isoformat()
    assert api.put(f"/api/journal/{today}", json={"adherence": 9}).status_code == 422
    assert api.put(f"/api/journal/{today}", json={"sleep_hours": 99}).status_code == 422


def test_settings_round_trip(api) -> None:
    updated = api.put("/api/settings", json={"account_equity": 25000}).json()
    assert updated["account_equity"] == pytest.approx(25000)
    assert updated["display_timezone"] == "UTC"
    assert api.get("/api/settings").json()["account_equity"] == pytest.approx(25000)


# ══════════════════════════════════════════════════════════════════════
#  Statistics
# ══════════════════════════════════════════════════════════════════════


def test_every_stats_endpoint_answers_on_an_empty_install(api) -> None:
    """An empty journal must render, not error."""
    for path in (
        "/api/stats/summary",
        "/api/stats/matrix",
        "/api/stats/daily",
        "/api/stats/mistake-cost",
        "/api/stats/by-playbook",
        "/api/stats/by-emotion",
        "/api/stats/by-hour",
        "/api/stats/signal-split",
    ):
        response = api.get(path)
        assert response.status_code == 200, f"{path}: {response.text}"


def test_summary_on_an_empty_install_is_zeroed_not_undefined(api) -> None:
    body = api.get("/api/stats/summary").json()
    assert body["net"] == 0
    assert body["count"] == 0
    assert body["win_rate"] == 0
    # Undefined rather than infinite when nothing was lost.
    assert body["profit_factor"] is None
    assert body["curve"] == []


def test_the_matrix_has_four_named_quadrants(api) -> None:
    body = api.get("/api/stats/matrix").json()
    assert set(body) == {"accept", "repeat", "fix", "lucky"}
    assert all(cell["count"] == 0 for cell in body.values())


# ══════════════════════════════════════════════════════════════════════
#  Error envelope
# ══════════════════════════════════════════════════════════════════════


def test_errors_carry_a_code_and_a_sentence_we_wrote(api) -> None:
    body = api.get("/api/playbooks/99999").json()
    assert set(body) == {"error"}
    assert body["error"]["code"] == "playbook_not_found"
    assert body["error"]["message"] == "No such playbook."


def test_a_validation_error_does_not_leak_internals(api) -> None:
    response = api.post("/api/intents", json={"symbol": "ZZALFA"})
    assert response.status_code == 422
    assert "Traceback" not in response.text
    assert "ad_journal" not in response.text


# ══════════════════════════════════════════════════════════════════════
#  A bad request is a client error, not a server error
#
#  PATCH on an intent reads its body by hand, because the seal check has
#  to answer 409 before validation runs. Doing that discarded FastAPI's
#  error handling with it: malformed JSON and an out-of-range field both
#  became a 500, and the catch-all logs the exception -- so every
#  rejected body was written to the log with the submitted values in it,
#  on the one endpoint that carries a thesis.
# ══════════════════════════════════════════════════════════════════════


def test_a_malformed_intent_body_is_a_client_error(api) -> None:
    intent = arm(api)
    response = api.patch(
        f"/api/intents/{intent['id']}",
        content=b"{not json at all",
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 400, response.text
    assert response.json()["error"]["code"] == "invalid_json"


def test_an_invalid_intent_field_is_a_client_error(api) -> None:
    intent = arm(api)
    response = api.patch(f"/api/intents/{intent['id']}", json={"conviction": 99})
    assert response.status_code == 422, response.text
    body = response.json()["error"]
    assert body["code"] == "invalid_body"
    assert body["detail"]["fields"] == ["conviction"]


def test_a_rejected_intent_body_does_not_echo_what_was_sent(api) -> None:
    """The report names the field, never the value.

    This endpoint carries a thesis. An error that quotes the submitted
    body puts it in the response, and -- through the catch-all -- in the
    log as well.
    """
    intent = arm(api)
    secret = "a private thesis that must not come back"
    response = api.patch(
        f"/api/intents/{intent['id']}",
        json={"conviction": 99, "thesis": secret},
    )
    assert response.status_code == 422
    assert secret not in response.text
    assert "Traceback" not in response.text


def test_a_sealed_intent_still_answers_409_for_a_malformed_body(api) -> None:
    """The order the hand-rolled read exists for, still holding.

    A sealed intent must answer 409 whatever was sent, including
    something that is not JSON at all. Answering 400 would say the seal
    might have been negotiable with a better-formed request.
    """
    intent = arm(api)
    seal_directly(api, intent["id"])
    response = api.patch(
        f"/api/intents/{intent['id']}",
        content=b"{not json at all",
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "intent_sealed"


def test_a_well_formed_patch_still_succeeds(api) -> None:
    """The negative control: the new refusals are not refusing everything."""
    intent = arm(api)
    response = api.patch(f"/api/intents/{intent['id']}", json={"conviction": 4})
    assert response.status_code == 200
    assert response.json()["conviction"] == 4


# ══════════════════════════════════════════════════════════════════════
#  Range bounds
#
#  `?since=2025-01-01` is the most natural thing a caller can send and
#  it was a 500: the naive value reached `UtcDateTime`, which refuses
#  one. That refusal is right for storage and was never meant to govern
#  a query parameter.
# ══════════════════════════════════════════════════════════════════════

RANGE_ENDPOINTS = ["/api/stats/summary", "/api/stats/daily", "/api/stats/matrix"]


def insert_closed_trade(api, *, closed_at: str = "2031-03-04 20:00:00") -> None:
    """A closed trade written straight to the table.

    Trades are derived rows -- nothing authors one through a route --
    so this is how a test gets one without running an ingest.
    """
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
            "INSERT INTO trades (public_ref, account_ref, conid, symbol, sec_type, "
            "direction, opened_at, closed_at, quantity_opened, avg_entry_px, "
            "avg_exit_px, gross_pnl, fees, net_pnl, is_open, expired_worthless, "
            "needs_attention, created_at, updated_at) VALUES "
            "('ZZ-TRD-RANGE','ZZ-TEST-ACCOUNT-1','ZZ-CONID-1','ZZALFA','OPT','LONG',"
            "'2031-03-04 14:30:00', ?, 1, 2, 3, 100, 0, 100, 0, 0, 0,"
            "'2031-03-04 14:30:00','2031-03-04 14:30:00')",
            (closed_at,),
        )
        connection.commit()
    finally:
        connection.close()


@pytest.mark.parametrize("path", RANGE_ENDPOINTS)
def test_a_bare_date_is_an_acceptable_range_bound(api, path) -> None:
    response = api.get(f"{path}?since=2025-01-01&until=2025-12-31")
    assert response.status_code == 200, response.text


@pytest.mark.parametrize("path", RANGE_ENDPOINTS)
def test_an_offset_aware_bound_is_still_accepted(api, path) -> None:
    response = api.get(
        f"{path}?since=2025-01-01T00:00:00%2B00:00&until=2025-12-31T23:59:59%2B00:00"
    )
    assert response.status_code == 200, response.text


def test_a_naive_bound_is_read_as_utc() -> None:
    from ad_journal.services.stats import _as_utc

    assert _as_utc(datetime(2025, 1, 1)) == datetime(2025, 1, 1, tzinfo=UTC)
    aware = datetime(2025, 1, 1, tzinfo=UTC)
    assert _as_utc(aware) is aware
    assert _as_utc(None) is None


def test_a_bare_date_bound_actually_filters(api) -> None:
    """The bound is applied, not merely accepted.

    A 200 alone is also what "the parameter was ignored" looks like.
    """
    insert_closed_trade(api)
    inside = api.get("/api/stats/summary?since=2031-01-01").json()
    outside = api.get("/api/stats/summary?since=2031-06-01").json()
    assert inside["count"] == 1
    assert outside["count"] == 0


# ══════════════════════════════════════════════════════════════════════
#  Schema validation answers in the same envelope as everything else
#
#  `errors.py` promises {"error": {"code", "message"}}. FastAPI's own
#  RequestValidationError answered {"detail": [...]} with the submitted
#  value echoed back in it, and the interface -- which reads
#  payload.error -- rendered "HTTP 422" and nothing else.
# ══════════════════════════════════════════════════════════════════════


def test_a_schema_validation_error_uses_the_error_envelope(api) -> None:
    response = api.post("/api/intents", json={"symbol": "ZZALFA"})
    assert response.status_code == 422
    body = response.json()
    assert set(body) == {"error"}, f"not the documented envelope: {sorted(body)}"
    assert body["error"]["code"] == "invalid_body"
    assert body["error"]["message"]
    assert "thesis" in body["error"]["detail"]["fields"]


def test_a_schema_validation_error_does_not_echo_the_submitted_value(api) -> None:
    """FastAPI's default includes an `input` key. Here that is a thesis."""
    secret = "a private thesis that must not come back"
    response = api.post(
        "/api/intents",
        json={"symbol": "ZZALFA", "thesis": secret, "conviction": 99},
    )
    assert response.status_code == 422
    assert secret not in response.text
    assert "input" not in response.text


def test_a_valid_body_is_still_accepted(api) -> None:
    """The negative control: the handler is not rejecting everything."""
    assert arm(api)["symbol"] == "ZZALFA"


def test_a_query_parameter_error_uses_the_envelope_too(api) -> None:
    response = api.get("/api/intents?limit=not-a-number")
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_body"


# ══════════════════════════════════════════════════════════════════════
#  The review endpoint
#
#  Twelve fixed mistake tags, a grade, and a lesson -- half of what the
#  application claims to be for -- and an audit found it had no tests at
#  all. Reviews are the asymmetric half of the design: editable forever,
#  where an intent is sealed. Nothing exercised either property.
# ══════════════════════════════════════════════════════════════════════

REVIEW = {
    "followed_plan": "Mostly",
    "exit_reason": "Target hit",
    "moved_stop": "No",
    "sizing": "As planned",
    "grade": "B",
    "lesson": "Waited for the retest instead of chasing",
    "mfe_r": 2.5,
    "mae_r": -0.4,
    "mistakes": ["Chased entry", "Oversized"],
}


def review_trade(api, body: dict | None = None, trade_id: int = 1):
    return api.put(f"/api/trades/{trade_id}/review", json={**REVIEW, **(body or {})})


def test_a_review_round_trips(api) -> None:
    insert_closed_trade(api)
    response = review_trade(api)
    assert response.status_code == 200, response.text

    stored = response.json()
    assert stored["grade"] == "B"
    assert stored["lesson"] == REVIEW["lesson"]
    assert sorted(stored["mistakes"]) == sorted(REVIEW["mistakes"])
    assert stored["mfe_r"] == pytest.approx(2.5)


def test_a_review_is_returned_with_its_trade(api) -> None:
    insert_closed_trade(api)
    review_trade(api)
    trade = api.get("/api/trades/1").json()
    assert trade["review"]["grade"] == "B"
    assert sorted(trade["review"]["mistakes"]) == sorted(REVIEW["mistakes"])


def test_a_review_can_be_rewritten_forever(api) -> None:
    """The asymmetry with intents, which is the design.

    An intent is sealed at the first fill and refuses every later
    change. A review is a conclusion and is supposed to change as you
    learn more.
    """
    insert_closed_trade(api)
    review_trade(api)
    again = review_trade(api, {"grade": "D", "lesson": "Read it wrong", "mistakes": []})
    assert again.status_code == 200
    assert again.json()["grade"] == "D"
    assert again.json()["mistakes"] == []

    third = review_trade(api, {"grade": "A", "mistakes": ["Chased entry"]})
    assert third.json()["grade"] == "A"
    assert third.json()["mistakes"] == ["Chased entry"]


def test_rewriting_a_review_does_not_accumulate_mistake_rows(api) -> None:
    """The join table is a set, not a log."""
    insert_closed_trade(api)
    for _ in range(3):
        review_trade(api, {"mistakes": ["Chased entry", "Oversized"]})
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
        rows = connection.execute("SELECT COUNT(*) FROM review_mistakes").fetchone()[0]
    finally:
        connection.close()
    assert rows == 2, f"{rows} mistake rows after three identical writes"


def test_a_repeated_mistake_in_one_body_is_stored_once(api) -> None:
    insert_closed_trade(api)
    response = review_trade(api, {"mistakes": ["Chased entry", "Chased entry", "Oversized"]})
    assert sorted(response.json()["mistakes"]) == ["Chased entry", "Oversized"]


def test_a_review_against_a_missing_trade_is_404(api) -> None:
    response = review_trade(api, trade_id=99999)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "trade_not_found"


def test_a_mistake_outside_the_vocabulary_is_refused(api) -> None:
    """The twelve are fixed. A thirteenth is not a new category."""
    insert_closed_trade(api)
    response = review_trade(api, {"mistakes": ["Impatience"]})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_body"


def test_a_grade_outside_the_scale_is_refused(api) -> None:
    insert_closed_trade(api)
    assert review_trade(api, {"grade": "A+"}).status_code == 422


def test_an_over_long_lesson_is_refused(api) -> None:
    """One line, by design: ninety characters."""
    insert_closed_trade(api)
    assert review_trade(api, {"lesson": "x" * 200}).status_code == 422


def test_an_empty_review_is_allowed(api) -> None:
    """Every field optional: a trade can be reviewed a bit and finished later."""
    insert_closed_trade(api)
    response = api.put("/api/trades/1/review", json={})
    assert response.status_code == 200
    assert response.json()["grade"] is None
    assert response.json()["mistakes"] == []


def test_a_review_requires_a_session(api) -> None:
    insert_closed_trade(api)
    api.cookies.clear()
    assert api.put("/api/trades/1/review", json=REVIEW).status_code == 401


def test_a_duplicate_playbook_name_is_a_conflict_not_a_server_error(api) -> None:
    """The pre-check is a courtesy; the catch is what makes it a 409.

    The pre-check compared `func.lower(name)` in SQL against Python's
    `.lower()`, and the two disagree -- PostgreSQL's `lower('I')` for a
    Turkish dotted capital is not Python's. A name that slipped past it
    hit the constraint and answered 500, and on PostgreSQL that 500
    wrote the name to the log. Two concurrent requests reach the same
    place with no unicode at all.
    """
    first = api.post("/api/playbooks", json={"name": "Opening range"})
    assert first.status_code == 201

    same = api.post("/api/playbooks", json={"name": "Opening range"})
    assert same.status_code == 409
    assert same.json()["error"]["code"] == "playbook_name_taken"

    # Different case, same name: the check folds both sides in the
    # database rather than one in each language.
    cased = api.post("/api/playbooks", json={"name": "OPENING RANGE"})
    assert cased.status_code == 409


def test_a_duplicate_name_never_answers_with_a_server_error(api) -> None:
    """Including names the two lowercasings disagree about."""
    for name in ("İstanbul breakout", "Straße reversal", "ǰoker fade"):
        first = api.post("/api/playbooks", json={"name": name})
        assert first.status_code == 201, first.text
        again = api.post("/api/playbooks", json={"name": name})
        assert again.status_code == 409, (
            f"{name!r} answered {again.status_code}; a 500 here writes the "
            f"name to the log on PostgreSQL"
        )
        assert "Traceback" not in again.text


def test_renaming_onto_an_existing_name_is_a_conflict(api) -> None:
    first = api.post("/api/playbooks", json={"name": "First"}).json()
    api.post("/api/playbooks", json={"name": "Second"})
    response = api.patch(f"/api/playbooks/{first['id']}", json={"name": "Second"})
    assert response.status_code == 409


def test_renaming_a_playbook_to_its_own_name_still_works(api) -> None:
    """The negative control: the exclusion in the pre-check still applies."""
    playbook = api.post("/api/playbooks", json={"name": "Only one"}).json()
    response = api.patch(
        f"/api/playbooks/{playbook['id']}", json={"name": "Only one", "conviction": 4}
    )
    assert response.status_code == 200


def test_the_catch_answers_409_when_the_pre_check_did_not_fire(api, monkeypatch) -> None:
    """The defence, reached by the path that actually reaches it.

    Every test above gets its 409 from the pre-check, so none of them
    touches the catch that the pre-check exists to be a courtesy in
    front of. Two concurrent requests both pass the pre-check and one
    loses at the constraint; there is no deterministic way to schedule
    that through a test client, so the pre-check is stood down to put
    the request in exactly the state the loser is in.

    What is observed is behaviour: the status, the error code, and the
    absence of the name from the response.
    """
    from ad_journal.api.routes import playbooks as route

    name = "Racing name"
    assert api.post("/api/playbooks", json={"name": name}).status_code == 201

    async def _no_pre_check(session, name, *, excluding=None):
        return None

    monkeypatch.setattr(route, "_refuse_duplicate_name", _no_pre_check)

    response = api.post("/api/playbooks", json={"name": name})
    assert response.status_code == 409, (
        f"the constraint answered {response.status_code}; a 500 here is the "
        f"leak, because on PostgreSQL that 500 writes the row to the log"
    )
    assert response.json()["error"]["code"] == "playbook_name_taken"
    assert name not in response.text


def test_the_catch_does_not_swallow_an_unrelated_failure(api, monkeypatch) -> None:
    """The negative control: only a constraint becomes a 409."""
    from ad_journal.api.routes import playbooks as route

    class NotAConstraint(RuntimeError):
        pass

    async def _fail(session):
        raise NotAConstraint("something else went wrong")

    monkeypatch.setattr(route, "_commit_or_conflict", _fail)
    with pytest.raises(NotAConstraint):
        api.post("/api/playbooks", json={"name": "Anything"})


def test_a_conflict_leaves_the_session_usable(api, monkeypatch) -> None:
    """A conflict does not take the next request down with it.

    The claim this docstring used to make -- that without the explicit
    rollback the transaction stays open and the next request on that
    session fails -- is not true, and a mutation run said so: removing
    the rollback changed nothing observable. Two reasons. Every request
    gets its own session, and SQLAlchemy rolls a failed transaction
    back on the next use or on close regardless.

    So the rollback in `_commit_or_conflict` is explicitness, not the
    guarantee. What this test holds is the property itself, which is
    worth holding whichever layer happens to provide it.
    """
    from ad_journal.api.routes import playbooks as route

    api.post("/api/playbooks", json={"name": "First name"})

    async def _no_pre_check(session, name, *, excluding=None):
        return None

    monkeypatch.setattr(route, "_refuse_duplicate_name", _no_pre_check)
    assert api.post("/api/playbooks", json={"name": "First name"}).status_code == 409

    monkeypatch.undo()
    later = api.post("/api/playbooks", json={"name": "A different name"})
    assert later.status_code == 201, later.text
    assert api.get("/api/playbooks").status_code == 200


def test_the_pre_check_folds_both_sides_in_the_database(api, monkeypatch) -> None:
    """The mirror of the catch test: the pre-check, on its own.

    With the catch standing, this is invisible -- a name the pre-check
    misses reaches the constraint and still answers 409. That is the
    catch doing its job, and it is why the pre-check's bug survived.
    So the catch is stood down here, leaving the pre-check as the only
    thing between the request and a failed transaction.

    The bug: `func.lower(name)` ran in SQL on one side and `.lower()`
    ran in Python on the other. SQLite's `lower()` is ASCII-only and
    leaves a Turkish dotted capital alone; Python's turns it into two
    code points. PostgreSQL's disagrees with Python differently. Any of
    those differences means the pre-check silently stops matching.
    """
    from ad_journal.api.routes import playbooks as route

    async def _commit_only(session):
        await session.commit()

    for name in ("İstanbul breakout", "Straße reversal"):
        assert api.post("/api/playbooks", json={"name": name}).status_code == 201

    monkeypatch.setattr(route, "_commit_or_conflict", _commit_only)

    for name in ("İstanbul breakout", "Straße reversal"):
        response = api.post("/api/playbooks", json={"name": name})
        assert response.status_code == 409, (
            f"the pre-check did not match {name!r}, so the request reached "
            f"the constraint with nothing to catch it"
        )


def test_deleting_a_playbook_that_becomes_referenced_is_not_a_server_error(
    api, monkeypatch
) -> None:
    """The check-then-write window in the one route that lacked the shared path.

    `delete_playbook` counted referencing intents and then deleted,
    with a plain `session.commit()` between it and the constraint. The
    count and the delete are two statements; a reference arriving
    between them made the delete fail on a foreign key, which answered
    500. Every other route had been moved onto `_commit_or_conflict`
    and this one had not.

    The count is stood down here, which is the state a concurrent
    request leaves it in.
    """
    from ad_journal.api.routes import playbooks as route

    playbook = api.post("/api/playbooks", json={"name": "About to be used"}).json()
    created = api.post(
        "/api/intents",
        json={
            "symbol": "ZZALFA",
            "side": "LONG",
            "sec_type": "OPT",
            "thesis": "A hand-authored thesis referencing the playbook",
            "conviction": 3,
            "emotion": "Calm",
            "on_plan_preopen": True,
            "playbook_id": playbook["id"],
        },
    )
    assert created.status_code == 201, created.text

    # The reference exists, so the route would archive. Standing the
    # count down makes it attempt the delete instead -- which is
    # exactly the state a reference arriving after the count leaves it
    # in.
    async def _sees_nothing(session, playbook_id):
        return 0

    monkeypatch.setattr(route, "_referencing_count", _sees_nothing)

    response = api.delete(f"/api/playbooks/{playbook['id']}")
    assert response.status_code != 500, (
        f"deleting a referenced playbook answered {response.status_code}; a "
        f"foreign key failure is a conflict, not a server error"
    )
    assert response.status_code in (204, 409), response.text


def test_deleting_an_unused_playbook_still_works(api) -> None:
    """The control: the route has not simply stopped deleting."""
    playbook = api.post("/api/playbooks", json={"name": "Never used"}).json()
    assert api.delete(f"/api/playbooks/{playbook['id']}").status_code == 204
    assert api.get(f"/api/playbooks/{playbook['id']}").status_code == 404


def test_deleting_a_referenced_playbook_archives_it(api) -> None:
    """The other control: a reference means archive, not delete."""
    playbook = api.post("/api/playbooks", json={"name": "Referenced"}).json()
    api.post(
        "/api/intents",
        json={
            "symbol": "ZZALFA",
            "side": "LONG",
            "sec_type": "OPT",
            "thesis": "A hand-authored thesis holding the playbook",
            "conviction": 3,
            "emotion": "Calm",
            "on_plan_preopen": True,
            "playbook_id": playbook["id"],
        },
    )
    assert api.delete(f"/api/playbooks/{playbook['id']}").status_code == 204
    again = api.get(f"/api/playbooks/{playbook['id']}")
    assert again.status_code == 200
    assert again.json()["is_active"] is False


def test_a_foreign_key_refusing_a_delete_is_a_conflict_not_a_server_error(
    api, monkeypatch
) -> None:
    """The branch the ORM normally prevents anyone from reaching.

    `delete_playbook` goes through `_commit_or_conflict` so a constraint
    refusing the delete answers 409. Nothing reached it: SQLAlchemy sets
    the referencing `playbook_id` to NULL before the database is asked,
    so a real foreign-key refusal never happens through the ORM, and
    the seal trigger -- the other way a delete fails -- is SQLSTATE
    `P0001`, which the global handler answers rather than this catch.

    So the condition is constructed: the commit refuses with the
    SQLSTATE PostgreSQL uses for a foreign-key violation. Without the
    shared path this is a 500, which tells a caller to retry a delete
    that will never succeed while the reference exists.
    """
    from ad_journal.db.sanitise import SanitisedDatabaseError

    playbook = api.post("/api/playbooks", json={"name": "Held elsewhere"}).json()

    async def _refused(session):
        raise SanitisedDatabaseError("23503", "intents.playbook_id")

    monkeypatch.setattr(
        "ad_journal.api.routes.playbooks.AsyncSession.commit",
        _refused,
        raising=False,
    )

    response = api.delete(f"/api/playbooks/{playbook['id']}")
    assert response.status_code == 409, (
        f"a foreign key refused the delete and the route answered "
        f"{response.status_code}; a 500 tells the caller to retry "
        f"something that cannot succeed"
    )
    assert response.json()["error"]["code"] == "playbook_in_use"
    assert "Held elsewhere" not in response.text
