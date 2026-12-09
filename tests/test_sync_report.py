"""The Sync result: what each source did, and everything that did not sync.

Reproduced first from the app's own records of one Sync, before any of
this was written. The sync on opening was refused (a rejected token,
before any statement arrived); pressing Sync then said only that
today's Activity sync "has already run", so the refusal disappeared.
Every capture after the window's first failed with AttributeError and
the message said nothing of it. And captured fills with no side sat
in the capture file, never ingested, with no word about them.

So: every way the TWS capture, the journal's ingest, the Activity sync
and the confirmation can skip or refuse produces a line in its source's
section, and everything not synced is listed with what, why and what to
do. Fills are listed by date, time and contract, not counted.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import select

from ad_journal.db.enums import SyncErrorCode
from ad_journal.db.models import Execution
from ad_journal.desktop.bridge import Bridge
from ad_journal.desktop.words import SKIP_WORDS, build_report
from ad_journal.flex.provisional import COVERED, NO_CONTRACT, NO_SIDE, UNREADABLE, ingest_capture
from conftest import TEST_SYNC_SECRET, AppWindow
from dialects import every_dialect_async  # noqa: F401 -- a fixture
from test_capture import Recorder
from test_expirations import _Serves
from test_ingest_and_matching import fixture_xml
from test_provisional import DAY, NY, OPEN, captured, flex, from_statement, journal  # noqa: F401
from test_statement_clock import _flex, _journal, _post_sync

FILL = {"day": "2031-03-13", "time": "10:31:05", "contract": "ZZALFA 310314C00200000", "side": "BOT", "quantity": 2.0}
NONE_CONFIRMED = {"confirmed": [], "unconfirmed": [], "held_reviews": [], "awaiting": []}
OK_INGEST = {"status": "ok", "new": 0, "provisional_today": 0, "skipped": []}
OK_FLEX = (200, {"status": "ok", "executions_new": 4, "executions_seen": 9, "trades_rebuilt": 2,
                 "statement_from_date": "2031-03-12", "statement_to_date": "2031-03-13"})


def report(**given) -> dict:
    parts = {
        "capture": {"outcome": "captured", "port": 7496, "fills": 0, "new": 0, "paper_skipped": 0},
        "ingest": OK_INGEST,
        "today_run": None,
        "flex_answer": OK_FLEX,
        "confirmation": NONE_CONFIRMED,
        "at": "2031-03-13T16:00:00-04:00",
    }
    parts.update(given)
    return build_report(**parts)


def section(said: dict, index: int) -> list[dict]:
    return said["sections"][index]["lines"]


def text(lines: list[dict]) -> str:
    return " | ".join(line["text"] + " " + " ".join(line["items"]) for line in lines)


def assert_actionable(said: dict) -> None:
    """Everything not synced says what, why and what to do."""
    for undone in said["not_synced"]:
        assert undone["what"] and undone["why"] and undone["todo"], undone


# ══════════════════════════════════════════════════════════════════════
#  TWS capture
# ══════════════════════════════════════════════════════════════════════


@pytest.mark.parametrize(
    ("capture", "expected"),
    [
        (None, "Not captured: this app has no capture file configured."),
        ({"outcome": "no_tws"}, "Not connected: nothing answered on 127.0.0.1 at ports 7496, 4001, 7497 and 4002."),
        ({"outcome": "failed", "port": 7496, "error": "AttributeError"},
         "Connected to port 7496, but the capture did not complete (AttributeError)."),
        ({"outcome": "busy"}, "Skipped: a capture was already running"),
    ],
)
def test_a_capture_that_did_not_happen_says_so(capture, expected) -> None:
    said = report(capture=capture)
    assert section(said, 0)[0]["text"].startswith(expected)
    assert_actionable(said)
    if capture is None or capture["outcome"] in ("no_tws", "failed"):
        assert said["not_synced"] and said["not_synced"][0]["what"] == (
            "Today's fills from TWS" if capture is None else "Any fills since the last capture"
        )


def test_a_capture_says_connected_captured_and_paper_skipped() -> None:
    said = report(capture={"outcome": "captured", "port": 7496, "fills": 5, "new": 2, "paper_skipped": 3})
    lines = section(said, 0)
    assert lines[0]["text"] == "Connected on port 7496: 5 fills captured, 2 of them new."
    assert lines[1]["text"].startswith("3 fills skipped: from a paper account")


@pytest.mark.parametrize(
    ("ingest", "expected", "undone"),
    [
        (None, "The journal did not take in the capture: the server did not answer.", True),
        ({"status": "off"}, "Not ingested: the server has no capture file configured.", False),
        ({"status": "busy"}, "Not ingested this time: an Activity sync was running.", True),
    ],
)
def test_an_ingest_that_did_not_happen_says_so(ingest, expected, undone) -> None:
    said = report(ingest=ingest)
    assert any(line["text"].startswith(expected) for line in section(said, 0))
    assert bool(said["not_synced"]) is undone
    assert_actionable(said)


@pytest.mark.parametrize("reason", [COVERED, NO_SIDE, NO_CONTRACT, UNREADABLE, "a_reason_added_later"])
def test_every_skipped_fill_is_listed_with_its_reason(reason) -> None:
    skipped = {**FILL, "reason": reason}
    said = report(ingest={**OK_INGEST, "skipped": [skipped]})
    line = section(said, 0)[-1]
    assert line["items"] == ["2031-03-13 10:31:05  ZZALFA 310314C00200000  BOT 2"]
    if reason in SKIP_WORDS:
        assert line["text"] == f"1 fill {SKIP_WORDS[reason][0]} (2031-03-13)."
    else:
        assert "a reason this app does not name" in line["text"]
    # A covered day is synced, by the statement; anything else is not.
    if reason == COVERED:
        assert said["not_synced"] == [] and said["tone"] == "good"
    else:
        (undone,) = said["not_synced"]
        assert undone["items"] == line["items"]
        assert undone["what"].startswith("1 TWS fill")
    assert_actionable(said)


def test_ingested_fills_are_counted_as_provisional() -> None:
    said = report(ingest={**OK_INGEST, "new": 3, "provisional_today": 9})
    assert section(said, 0)[1]["text"] == (
        "3 fills ingested as provisional; today's 9 fills are in the journal, "
        "provisional until the statement confirms them."
    )


# ══════════════════════════════════════════════════════════════════════
#  Activity sync
# ══════════════════════════════════════════════════════════════════════


def test_a_sync_that_ran_says_what_it_added_and_which_days() -> None:
    said = report()
    lines = section(said, 1)
    assert lines[0]["text"] == (
        "Ran: 4 executions added covering 2031-03-12 to 2031-03-13 (of 9 in the "
        "statement), 2 trades rebuilt."
    )
    assert said["title"] == "Everything synced." and said["ok"] is True


def test_a_statement_that_names_no_days_says_so() -> None:
    said = report(flex_answer=(200, {"status": "ok"}))
    assert section(said, 1)[1]["text"] == "The statement did not say which days it covered."


def test_a_statement_that_ends_before_the_last_trading_day_says_so() -> None:
    said = report(today_run={"reason": "none_today", "last_trading_day": "2031-03-14"})
    assert section(said, 1)[1]["text"] == (
        "The statement ends on 2031-03-13, before the last trading day (2031-03-14)."
    )
    (undone,) = said["not_synced"]
    assert undone["what"] == "Trades after 2031-03-13"
    assert_actionable(said)


@pytest.mark.parametrize(
    ("field", "expected"),
    [
        ("ambiguous", "more than one intent that could match"),
        ("skipped_unreadable", "of the statement could not be read"),
        ("skipped_unsupported_asset", "of an asset class this journal does not hold"),
    ],
)
def test_what_a_successful_sync_left_out_is_named(field, expected) -> None:
    said = report(flex_answer=(200, {**OK_FLEX[1], field: 2}))
    assert expected in text(section(said, 1))
    assert len(said["not_synced"]) == 1
    assert_actionable(said)


def test_skipped_because_todays_success_covered_the_week() -> None:
    said = report(
        today_run={"status": "ok", "time": "11:02", "statement_to_date": "2031-03-13",
                   "reason": "covered", "last_trading_day": "2031-03-13"},
        flex_answer=None,
    )
    assert section(said, 1)[0]["text"] == (
        "Skipped: today's Activity sync at 11:02 succeeded and covered through "
        "2031-03-13, the last trading day (2031-03-13). IBKR sends one fresh statement "
        "a day; the next is tomorrow's."
    )
    assert said["not_synced"] == []


def test_skipped_because_cached_says_it_cannot_succeed_until_tomorrow() -> None:
    said = report(
        today_run={"status": "failed", "error_code": "statement_cached", "time": "10:00",
                   "reason": "cached", "last_trading_day": "2031-03-13"},
        flex_answer=None,
    )
    line = section(said, 1)[0]
    assert line["text"].startswith("Skipped: today's statement was already fetched, and the run at 10:00")
    assert "cannot succeed until tomorrow" in line["text"] and line["tone"] == "bad"
    (undone,) = said["not_synced"]
    assert undone["what"] == "The Activity statement through 2031-03-13"
    assert undone["todo"] == "Nothing today. Open the app or press Sync tomorrow after 11:00."
    assert said["ok"] is False and said["title"].startswith("The Activity sync was refused")


def test_a_skip_for_a_reason_without_words_is_still_said() -> None:
    said = report(today_run={"reason": "a_reason_added_later"}, flex_answer=None)
    assert section(said, 1)[0]["text"] == (
        "Skipped: the server said not to run it today (a_reason_added_later)."
    )
    assert_actionable(said)


def test_a_failed_run_today_is_run_again_and_said() -> None:
    said = report(
        today_run={"status": "failed", "error_code": "auth_rejected", "time": "10:00", "reason": "retry"},
        flex_answer=OK_FLEX,
    )
    lines = section(said, 1)
    assert lines[0]["text"] == (
        "Ran again: today's run at 10:00 failed (IBKR refused the Flex token.), and a "
        "failure does not stop a retry."
    )
    assert lines[1]["text"].startswith("Ran:")


def test_a_success_that_did_not_cover_is_run_again_and_said() -> None:
    said = report(
        today_run={"status": "ok", "time": "09:00", "reason": "not_covered", "last_trading_day": "2031-03-13"},
        flex_answer=OK_FLEX,
    )
    assert section(said, 1)[0]["text"] == (
        "Ran again: today's success at 09:00 ended before the last trading day (2031-03-13)."
    )


@pytest.mark.parametrize("code", [c.value for c in SyncErrorCode if c is not SyncErrorCode.NONE])
def test_every_refusal_has_a_line_and_something_to_do(code) -> None:
    said = report(flex_answer=(200, {"status": "failed", "error_code": code, "explanation": None}))
    line = section(said, 1)[0]
    assert line["text"].startswith("Refused: ") and line["tone"] == "bad"
    assert said["code"] == code and said["ok"] is False
    (undone,) = said["not_synced"]
    assert undone["what"] == "The Activity statement"
    assert_actionable(said)


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ((0, None), "Refused: The app's server did not answer."),
        ((401, None), "Refused: You are signed out."),
        ((403, {"error": {"code": "forbidden"}}), "Refused: The server refused this app's sync secret."),
        ((503, {"error": {"code": "sync_not_configured"}}), "Refused: The sync is not configured on this server."),
        ((500, None), "Refused: The sync answered HTTP 500 with nothing to read."),
    ],
)
def test_a_sync_the_server_would_not_run_says_why(answer, expected) -> None:
    said = report(flex_answer=answer)
    assert section(said, 1)[0]["text"] == expected
    assert_actionable(said)


# ══════════════════════════════════════════════════════════════════════
#  Confirmation
# ══════════════════════════════════════════════════════════════════════


def test_confirmed_fills_are_listed() -> None:
    said = report(
        flex_answer=(200, {**OK_FLEX[1], "provisional_unconfirmed": 1}),
        confirmation={**NONE_CONFIRMED, "confirmed": [FILL]},
    )
    line = section(said, 2)[0]
    assert line["text"] == "1 TWS fill confirmed by this statement; 1 left unconfirmed."
    assert line["items"] == ["2031-03-13 10:31:05  ZZALFA 310314C00200000  BOT 2"]


def test_no_statement_means_nothing_confirmed() -> None:
    said = report(today_run={"status": "ok", "time": "11:00"}, flex_answer=None)
    assert section(said, 2)[0]["text"] == "No statement this time, so no TWS fill was confirmed."


@pytest.mark.parametrize(
    ("key", "line", "what"),
    [
        ("unconfirmed", "1 fill left unconfirmed:", "1 TWS fill the statement did not confirm"),
        ("held_reviews", "1 review held:", "1 review not carried to the statement's trades"),
        ("awaiting", "1 fill still provisional, waiting for a statement that covers 2031-03-13:",
         "1 TWS fill not yet confirmed by a statement"),
    ],
)
def test_unconfirmed_held_and_waiting_are_listed_by_date_time_and_contract(key, line, what) -> None:
    entry = FILL if key != "held_reviews" else {k: FILL[k] for k in ("day", "time", "contract")}
    said = report(confirmation={**NONE_CONFIRMED, key: [entry]})
    found = [x for x in section(said, 2) if x["text"] == line]
    assert found and found[0]["items"][0].startswith("2031-03-13 10:31:05  ZZALFA 310314C00200000")
    (undone,) = said["not_synced"]
    assert undone["what"] == what and undone["items"] == found[0]["items"]
    assert_actionable(said)


def test_waiting_fills_point_at_the_refused_sync_when_it_was_refused() -> None:
    refused = (200, {"status": "failed", "error_code": "auth_rejected"})
    said = report(flex_answer=refused, confirmation={**NONE_CONFIRMED, "awaiting": [FILL]})
    waiting = said["not_synced"][-1]
    assert waiting["todo"] == "Fix the Activity sync, above, and press Sync again."
    assert waiting["tone"] == "bad"


def test_a_confirmation_that_could_not_be_read_says_so() -> None:
    said = report(confirmation=None)
    assert section(said, 2)[0]["text"].startswith("Could not read which TWS fills are confirmed")
    assert_actionable(said)


# ══════════════════════════════════════════════════════════════════════
#  The bridge: a refused Sync, replayed
# ══════════════════════════════════════════════════════════════════════


class Server:
    """The server's answers to one Sync press, recorded as asked."""

    def __init__(self, today_run: dict | None, flex: tuple[int, dict], ingest: dict, confirmation: dict) -> None:
        self.today_run, self.flex, self.ingest, self.confirmation = today_run, flex, ingest, confirmation
        self.seen: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(f"{request.method} {request.url.path}")
        path = request.url.path
        if path == "/api/sync/status":
            reason = (self.today_run or {}).get("reason", "none_today")
            return httpx.Response(200, json={
                "flex_ran_today": self.today_run is not None,
                "today_run": self.today_run,
                "flex_due": reason not in ("covered", "cached"),
                "flex_reason": reason,
                "last_trading_day": "2031-03-13",
            })
        if path == "/api/sync/tws":
            return httpx.Response(200, json=self.ingest)
        if path == "/api/sync/confirmation":
            return httpx.Response(200, json=self.confirmation)
        return httpx.Response(self.flex[0], json=self.flex[1])


def bridge(tmp_path: Path, server: Server, capture) -> tuple[Bridge, Recorder]:
    import logging

    log = logging.getLogger("test_sync_report")
    recorder = Recorder()
    log.handlers[:] = [recorder]
    log.setLevel(logging.INFO)
    log.propagate = False
    made = Bridge("http://127.0.0.1:9", lambda: "s", 1, log, capture=capture,
                  result_path=tmp_path / "data" / "last_sync_result.json")
    made._attach(AppWindow())
    made._transport = httpx.MockTransport(server)
    return made, recorder


def test_a_refused_sync_says_what_did_not_sync(tmp_path: Path) -> None:
    """Today's run refused the token before any statement came; the
    capture failed; five fills of the 12th have no side and their day is
    covered; two of the 13th wait for a statement."""
    no_side = [{**FILL, "day": "2031-03-12", "reason": COVERED} for _ in range(5)]
    waiting = [{**FILL, "day": "2031-03-13"} for _ in range(2)]
    server = Server(
        today_run={"status": "failed", "error_code": "auth_rejected", "time": "10:00", "reason": "retry"},
        flex=(200, {"status": "failed", "error_code": "auth_rejected", "explanation": None}),
        ingest={**OK_INGEST, "skipped": no_side},
        confirmation={**NONE_CONFIRMED, "awaiting": waiting},
    )
    made, recorder = bridge(tmp_path, server, lambda: {"outcome": "failed", "port": 7496, "error": "AttributeError"})
    said = made.sync()

    # The refusal is run again, not hidden behind "already ran".
    assert "POST /api/sync/flex" in server.seen
    assert said["title"] == "The Activity sync was refused; 3 things did not sync."
    assert "(AttributeError)" in section(said, 0)[0]["text"]
    assert "5 fills skipped: their day is already covered" in section(said, 0)[-1]["text"]
    assert section(said, 1)[-1]["text"] == "Refused: IBKR refused the Flex token."
    assert [u["what"] for u in said["not_synced"]] == [
        "Any fills since the last capture",
        "The Activity statement",
        "2 TWS fills not yet confirmed by a statement",
    ]
    assert "Client Portal" in said["not_synced"][1]["todo"]
    assert_actionable(said)
    # Shown on screen, never in the launcher's log: no contract there.
    assert not any("ZZALFA" in line for line in recorder.lines)


def test_a_cached_statement_is_not_asked_for_again(tmp_path: Path) -> None:
    server = Server(
        today_run={"status": "failed", "error_code": "statement_cached", "time": "09:00", "reason": "cached"},
        flex=(500, {}), ingest=OK_INGEST, confirmation=NONE_CONFIRMED,
    )
    said = bridge(tmp_path, server, lambda: "no_tws")[0].sync()
    assert "POST /api/sync/flex" not in server.seen
    assert section(said, 1)[0]["text"].startswith("Skipped: today's statement was already fetched, and the run at 09:00")


def test_the_last_result_is_kept_and_reopened_after_a_restart(tmp_path: Path) -> None:
    server = Server(None, OK_FLEX, OK_INGEST, NONE_CONFIRMED)
    first, _ = bridge(tmp_path, server, lambda: "no_tws")
    assert first.last_result() is None
    said = first.sync()
    assert first.last_result() == said
    reopened, _ = bridge(tmp_path, server, lambda: "no_tws")
    assert reopened.last_result() == json.loads(json.dumps(said))


def test_the_sync_on_opening_is_kept_too(tmp_path: Path) -> None:
    server = Server(None, OK_FLEX, OK_INGEST, NONE_CONFIRMED)
    made, _ = bridge(tmp_path, server, lambda: "no_tws")
    original = server.__call__

    def due(request):
        if request.url.path == "/api/sync/status" and "auto" not in server.seen:
            server.seen.append("auto")
            return httpx.Response(200, json={"auto_sync_due": True})
        return original(request)

    made._transport = httpx.MockTransport(due)
    said = made.auto_sync()
    assert made.last_result()["title"] == said["title"]
    assert said["title"] == "On opening: Synced, but 1 thing did not sync."


# ══════════════════════════════════════════════════════════════════════
#  The server: each skipped fill with its reason; the fills, listed
# ══════════════════════════════════════════════════════════════════════


def test_the_ingest_names_each_fill_it_skipped_and_why(journal) -> None:  # noqa: F811
    _, good = captured("T0", OPEN, "BOT")
    covered = {**good, "time": (OPEN - timedelta(days=1)).isoformat(), "side": ""}
    no_side = {k: v for k, v in good.items() if k != "side"}
    no_contract = {k: v for k, v in good.items() if k not in ("symbol", "local_symbol", "sec_type")}
    unreadable = {**good, "price": "not a price"}

    def work(session):
        from_statement(session, [flex("F0", OPEN - timedelta(days=1), "BOT", conid="ZZ-CONID-EARLIER")],
                       DAY - timedelta(days=1), DAY - timedelta(days=1))
        report_ = ingest_capture(
            session, {"A": covered, "B": no_side, "C": no_contract, "D": unreadable, "E": good}, NY
        )
        return report_

    done = journal(work)
    assert [(s.reason, s.contract) for s in done.skipped] == [
        (COVERED, "ZZALFA 310314C00200000"),
        (NO_SIDE, "ZZALFA 310314C00200000"),
        (NO_CONTRACT, ""),
        (UNREADABLE, "ZZALFA 310314C00200000"),
    ]
    assert len(done.created) == 1 and done.covered_through == DAY - timedelta(days=1)
    assert (done.skipped_covered, done.skipped_incomplete) == (1, 3)


def test_status_says_whether_todays_run_received_a_statement(tmp_path: Path) -> None:
    """A rejected token receives no statement, so Sync may try again; a
    statement received, refused or not, is the day's."""
    basic = fixture_xml("flex_trades_basic.xml")
    rejected = fixture_xml("flex_auth_rejected.xml")
    with _journal(tmp_path) as client:
        client.app_ref.state.flex_client = _flex(
            client.settings, lambda request: httpx.Response(200, text=rejected), [datetime.now(UTC)]
        )
        assert _post_sync(client)["error_code"] == "auth_rejected"
        run = client.get("/api/sync/status").json()["today_run"]
        assert (run["status"], run["error_code"], run["statement_received"]) == ("failed", "auth_rejected", False)
        assert len(run["time"]) == 5

        client.app_ref.state.flex_client = _flex(client.settings, _Serves(basic), [datetime.now(UTC)])
        _post_sync(client)
        run = client.get("/api/sync/status").json()["today_run"]
        assert run["statement_received"] is True


def test_the_confirmation_lists_fills_by_day_time_and_contract(tmp_path: Path) -> None:
    capture = tmp_path / "data" / "tws_fills_capture.json"
    _, fill = captured("T1", OPEN, "BOT")
    capture.parent.mkdir(parents=True)
    capture.write_text(json.dumps({"fills": {"T1": fill, "T2": {**fill, "side": ""}}}), encoding="utf-8")
    with _journal(tmp_path, exec_id_capture_path=str(capture)) as client:
        secret = {"X-Sync-Secret": TEST_SYNC_SECRET}
        ingested = client.post("/api/sync/tws", headers=secret).json()
        assert ingested["new"] == 1
        (skipped,) = ingested["skipped"]
        assert skipped["reason"] == NO_SIDE and skipped["contract"] == "ZZALFA 310314C00200000"
        shown = OPEN.astimezone(ZoneInfo(client.settings.display_timezone))
        assert skipped["day"] == str(shown.date()) and skipped["time"] == shown.strftime("%H:%M:%S")

        listed = client.get("/api/sync/confirmation").json()
        (waiting,) = listed["awaiting"]
        assert (waiting["day"], waiting["contract"], waiting["side"], waiting["quantity"]) == (
            str(shown.date()), "ZZALFA 310314C00200000", "BOT", 2.0
        )
        assert listed["confirmed"] == listed["unconfirmed"] == listed["held_reviews"] == []


def test_the_confirmation_needs_a_session(tmp_path: Path) -> None:
    with _journal(tmp_path) as client:
        client.cookies.clear()
        assert client.get("/api/sync/confirmation").status_code == 401


def test_the_unconfirmed_list_is_the_flagged_fills(journal) -> None:  # noqa: F811
    from ad_journal.api.routes.sync import _fill_line

    def work(session):
        ingest_capture(session, dict([captured("T1", OPEN, "BOT")]), NY)
        from_statement(session, [flex("F1", OPEN, "BOT", price=9.9)], DAY, DAY)
        flagged = session.execute(select(Execution).where(Execution.unconfirmed.is_(True))).scalars().all()
        return [_fill_line(e, NY).model_dump() for e in flagged]

    (line,) = journal(work)
    assert line["day"] == DAY and line["contract"] == "ZZALFA 310314C00200000" and line["side"] == "BOT"
