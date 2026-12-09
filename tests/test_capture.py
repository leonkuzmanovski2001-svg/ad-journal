"""The desktop app's TWS capture, for the live panel and the exec-ID check.

What it may ask TWS (read-only connect, the time, the executions,
nothing else), that no TWS means no file and no word, that paper fills
are dropped, that it goes on whatever the execution-ID verdict says,
and that its log carries counts and never an ID, a contract or an
account.
"""

from __future__ import annotations

import asyncio
import logging
import socket
import sys
import threading
import types
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from conftest import AppWindow
from ad_journal.desktop import capture as capture_module
from ad_journal.desktop.bridge import Bridge
from ad_journal.desktop.capture import Capturer, TwsAnswer, TwsFill
from ad_journal.services import exec_ids

NOW = datetime(2031, 3, 17, 20, 0, tzinfo=UTC)
LIVE = "ZZ-LIVE-ACCOUNT"


def tws_fill(exec_id: str, account: str = LIVE, conid: str = "ZZ-CONID-55") -> TwsFill:
    return TwsFill(
        exec_id=exec_id,
        at=NOW - timedelta(hours=4),
        conid=conid,
        shares=2.0,
        price=1.25,
        account=account,
    )


class Recorder(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(record.getMessage())


@pytest.fixture
def logged():
    log = logging.getLogger("test_capture")
    recorder = Recorder()
    log.handlers[:] = [recorder]
    log.setLevel(logging.INFO)
    log.propagate = False
    return log, recorder


def capturer(
    tmp_path: Path, log, *, answer=None, listening=(7496,), fetched=None, described=None
) -> Capturer:
    async def fetch(port: int, describe: list[str]) -> TwsAnswer:
        if fetched is not None:
            fetched.append(port)
        if described is not None:
            described.append(list(describe))
        return answer or TwsAnswer(server_time=NOW - timedelta(seconds=2), zone="US/Eastern", fills=[])

    return Capturer(
        tmp_path / "data" / "capture.json",
        log,
        fetch=fetch,
        probe=lambda port: port in listening,
        clock=lambda: NOW,
    )


# ══════════════════════════════════════════════════════════════════════
#  Quiet, and only when TWS is there
# ══════════════════════════════════════════════════════════════════════


def test_no_tws_means_nothing_done_and_nothing_said(tmp_path: Path, logged) -> None:
    """No connection, no file, no log line, and nothing passed on."""
    log, recorder = logged
    fetched: list[int] = []
    passed_on: list[bool] = []
    taker = capturer(tmp_path, log, listening=(), fetched=fetched)
    taker.on_captured(lambda: passed_on.append(True))
    assert taker.run_once() == "no_tws"
    assert fetched == [] and passed_on == []
    assert recorder.lines == []
    assert not (tmp_path / "data").exists()


def test_a_capture_is_passed_on_to_the_journal(tmp_path: Path, logged) -> None:
    """The launcher's hook has the server ingest it, provisional."""
    log, _ = logged
    passed_on: list[bool] = []
    taker = capturer(tmp_path, log, answer=TwsAnswer(NOW, None, [tws_fill("A")]))
    taker.on_captured(lambda: passed_on.append(True))
    assert taker.run_once() == "captured"
    assert passed_on == [True]


def test_a_window_that_cannot_be_told_does_not_stop_the_capture(tmp_path: Path, logged) -> None:
    log, recorder = logged
    taker = capturer(tmp_path, log)

    def closed():
        raise RuntimeError("ZZ-WINDOW-GONE")

    taker.on_captured(closed)
    assert taker.run_once() == "captured"
    assert not any("ZZ-WINDOW-GONE" in line for line in recorder.lines)


def test_a_capture_keeps_what_a_provisional_fill_needs(tmp_path: Path, logged) -> None:
    log, _ = logged
    fill = TwsFill(
        exec_id="E9", at=NOW, conid="55", shares=2.0, price=1.25, account=LIVE,
        side="SLD", symbol="ZZLIVE", local_symbol="ZZLIVE 310321C00590000", commission=1.3,
        sec_type="OPT", right="C", strike=590.0, expiry="20310321", multiplier=100.0,
    )
    capturer(tmp_path, log, answer=TwsAnswer(NOW, None, [fill])).run_once()
    kept = exec_ids.read_json(tmp_path / "data" / "capture.json")["fills"]["E9"]
    assert (kept["side"], kept["symbol"], kept["local_symbol"], kept["sec_type"]) == (
        "SLD", "ZZLIVE", "ZZLIVE 310321C00590000", "OPT",
    )
    assert (kept["right"], kept["strike"], kept["expiry"], kept["multiplier"]) == ("C", 590.0, "20310321", 100.0)
    assert kept["commission"] == 1.3


def test_a_commission_seen_once_is_kept_when_a_later_capture_lacks_it(tmp_path: Path, logged) -> None:
    log, _ = logged
    with_fee = TwsFill(exec_id="E1", at=NOW, conid="55", shares=1.0, price=1.0, account=LIVE, commission=0.65)
    without = TwsFill(exec_id="E1", at=NOW, conid="55", shares=1.0, price=1.0, account=LIVE, commission=None)
    capturer(tmp_path, log, answer=TwsAnswer(NOW, None, [with_fee])).run_once()
    capturer(tmp_path, log, answer=TwsAnswer(NOW, None, [without])).run_once()
    assert exec_ids.read_json(tmp_path / "data" / "capture.json")["fills"]["E1"]["commission"] == 0.65


def test_fills_captured_without_a_contract_are_described_by_conid(tmp_path: Path, logged) -> None:
    """The first captures kept no symbol. TWS is asked for those conids,
    and only those, and the description is written into the fill."""
    log, recorder = logged
    exec_ids.write_json(
        tmp_path / "data" / "capture.json",
        {"format": 1, "captures": [], "fills": {
            "OLD": {"time": NOW.isoformat(), "conid": "77", "shares": 1, "price": 2.0},
            "NEW": {"time": NOW.isoformat(), "conid": "88", "shares": 1, "price": 2.0, "symbol": "ZZDONE"},
        }},
    )
    described: list[list[str]] = []
    contract = {"symbol": "ZZOLD", "local_symbol": "ZZOLD 310321P00100000", "sec_type": "OPT",
                "right": "P", "strike": 100.0, "expiry": "20310321", "multiplier": 100.0}
    answer = TwsAnswer(NOW, None, [], contracts={"77": contract})
    capturer(tmp_path, log, answer=answer, described=described).run_once()
    assert described == [["77"]]
    old = exec_ids.read_json(tmp_path / "data" / "capture.json")["fills"]["OLD"]
    assert old["symbol"] == "ZZOLD" and old["local_symbol"] == "ZZOLD 310321P00100000"
    assert "side" not in old  # a side cannot be looked up, and is not guessed
    assert recorder.lines[-1].endswith("described=1")


def test_the_usual_ports_are_tried_live_first() -> None:
    assert capture_module.PORTS == (7496, 4001, 7497, 4002)


def test_the_first_port_that_answers_is_the_one_asked(tmp_path: Path, logged) -> None:
    log, _ = logged
    fetched: list[int] = []
    capturer(tmp_path, log, listening=(4002, 4001), fetched=fetched).run_once()
    assert fetched == [4001]


def test_the_probe_only_knocks_on_this_machine() -> None:
    """A closed loopback port answers no; nothing else is ever probed."""
    with socket.socket() as held:
        held.bind(("127.0.0.1", 0))
        port = held.getsockname()[1]
    assert capture_module.listening(port) is False
    assert capture_module.HOST == "127.0.0.1"


def test_a_capture_keeps_the_fills_and_what_tws_said_of_its_clock(tmp_path: Path, logged) -> None:
    log, recorder = logged
    answer = TwsAnswer(
        server_time=NOW - timedelta(seconds=2),
        zone="US/Eastern",
        fills=[tws_fill("ZZ-EXEC-0001.01"), tws_fill("ZZ-EXEC-0001.02")],
    )
    assert capturer(tmp_path, log, answer=answer).run_once() == "captured"
    kept = exec_ids.read_json(tmp_path / "data" / "capture.json")
    assert sorted(kept["fills"]) == ["ZZ-EXEC-0001.01", "ZZ-EXEC-0001.02"]
    first = kept["fills"]["ZZ-EXEC-0001.01"]
    assert first["time"] == (NOW - timedelta(hours=4)).isoformat()
    assert (first["conid"], first["shares"], first["price"]) == ("ZZ-CONID-55", 2.0, 1.25)
    assert kept["captures"][-1]["tws_zone"] == "US/Eastern"
    assert kept["captures"][-1]["tws_clock_minus_local_s"] == -2
    assert [f.exec_id for f in exec_ids.fills_from(kept)] == sorted(kept["fills"])
    assert recorder.lines == ["tws capture on port 7496: fills=2 new=2 paper_skipped=0 described=0"]


def test_captures_accumulate(tmp_path: Path, logged) -> None:
    log, recorder = logged
    capturer(tmp_path, log, answer=TwsAnswer(NOW, None, [tws_fill("A")])).run_once()
    capturer(tmp_path, log, answer=TwsAnswer(NOW, None, [tws_fill("A"), tws_fill("B")])).run_once()
    kept = exec_ids.read_json(tmp_path / "data" / "capture.json")
    assert sorted(kept["fills"]) == ["A", "B"] and len(kept["captures"]) == 2
    assert recorder.lines[-1].endswith("fills=2 new=1 paper_skipped=0 described=0")


def test_paper_fills_are_dropped(tmp_path: Path, logged) -> None:
    """In no statement of the live account: they could only ever leave
    the verdict undecided."""
    log, recorder = logged
    answer = TwsAnswer(NOW, None, [tws_fill("L"), tws_fill("P1", account="DZZ-PAPER-1"), tws_fill("P2", account="DFZZ-PAPER-2")])
    capturer(tmp_path, log, answer=answer).run_once()
    assert list(exec_ids.read_json(tmp_path / "data" / "capture.json")["fills"]) == ["L"]
    assert recorder.lines == ["tws capture on port 7496: fills=1 new=1 paper_skipped=2 described=0"]


def test_the_log_carries_no_id_contract_or_account(tmp_path: Path, logged) -> None:
    log, recorder = logged
    answer = TwsAnswer(NOW, "US/Eastern", [tws_fill("ZZ-EXEC-0001.01")])
    capturer(tmp_path, log, answer=answer).run_once()
    text = "\n".join(recorder.lines)
    for value in ("0000e0d5", "ZZ-CONID-55", LIVE, "1.25"):
        assert value not in text


def test_a_tws_that_fails_is_logged_by_class_only(tmp_path: Path, logged) -> None:
    log, recorder = logged

    async def fetch(port, describe):
        raise ConnectionError("ZZ-ACCOUNT ZZ-LIVE-ACCOUNT said no")

    outcome = Capturer(
        tmp_path / "c.json", log, fetch=fetch, probe=lambda p: True, clock=lambda: NOW
    ).run_once()
    assert outcome == "failed"
    assert recorder.lines == ["tws capture on port 7496 did not complete: ConnectionError"]
    assert not (tmp_path / "c.json").exists()


# ══════════════════════════════════════════════════════════════════════
#  It goes on, whatever the verdict says
# ══════════════════════════════════════════════════════════════════════


@pytest.mark.parametrize("word", ["SAME", "DIFFERENT", "inconclusive"])
def test_any_verdict_leaves_the_capture_running(tmp_path: Path, logged, word) -> None:
    """The journal's provisional fills come from it every day; only the
    comparison stops at a final verdict (tests/test_exec_ids.py)."""
    log, _ = logged
    fetched: list[int] = []
    exec_ids.write_json(tmp_path / "data" / "verdict.json", {"verdict": word, "covered": 3})
    taker = capturer(tmp_path, log, fetched=fetched)
    assert taker.run_once() == "captured"
    assert taker.run_once() == "captured"
    assert fetched == [7496, 7496]


def test_the_timer_captures_until_the_window_closes(tmp_path: Path, logged) -> None:
    log, _ = logged
    fetched: list[int] = []
    taker = capturer(tmp_path, log, fetched=fetched)
    closing = threading.Event()
    taker.every(0.01, closing)
    deadline = datetime.now() + timedelta(seconds=5)
    while len(fetched) < 3 and datetime.now() < deadline:
        threading.Event().wait(0.01)
    closing.set()
    assert len(fetched) >= 3


def _server(flex_ran_today: bool, seen: list[str]):
    import httpx

    def answer(request):
        seen.append(f"{request.method} {request.url.path}")
        if request.url.path == "/api/sync/status":
            # Today's success covered through the last trading day, or
            # nothing has run today (services.autosync.flex_decision).
            return httpx.Response(200, json={
                "flex_ran_today": flex_ran_today,
                "flex_due": not flex_ran_today,
                "flex_reason": "covered" if flex_ran_today else "none_today",
                "today_run": {"status": "ok", "time": "11:02", "statement_to_date": "2031-03-14"}
                if flex_ran_today else None,
                "last_trading_day": "2031-03-14",
            })
        if request.url.path == "/api/sync/tws":
            return httpx.Response(200, json={"status": "ok", "new": 3, "provisional_today": 9})
        if request.url.path == "/api/sync/confirmation":
            return httpx.Response(200, json={"confirmed": [], "unconfirmed": [], "held_reviews": [], "awaiting": []})
        return httpx.Response(200, json={"status": "ok", "executions_new": 4, "trades_rebuilt": 2})

    return httpx.MockTransport(answer)


def test_sync_captures_first_then_runs_todays_flex_sync(tmp_path: Path, logged) -> None:
    log, _ = logged
    seen: list[str] = []
    bridge = Bridge("http://127.0.0.1:9", lambda: "s", 1, log, capture=lambda: (bridge._ingest_capture(), "captured")[1])
    bridge._attach(AppWindow())
    bridge._transport = _server(False, seen)
    said = bridge.sync()
    assert seen == [
        "POST /api/sync/tws", "GET /api/sync/status", "POST /api/sync/flex", "GET /api/sync/confirmation",
    ]
    assert said["ok"] is True
    tws = " ".join(line["text"] for line in said["sections"][0]["lines"])
    assert "3 fills ingested as provisional" in tws and "9 fills are in the journal" in tws
    assert "Ran: 4 executions added" in said["sections"][1]["lines"][0]["text"]
    assert not any(name for name in dir(bridge) if "capture" in name and not name.startswith("_"))


def test_sync_skips_the_flex_sync_when_todays_has_run(tmp_path: Path, logged) -> None:
    """End of day: today's trades go in from TWS; today's statement
    succeeded and covered the week."""
    log, _ = logged
    seen: list[str] = []
    bridge = Bridge("http://127.0.0.1:9", lambda: "s", 1, log, capture=lambda: (bridge._ingest_capture(), "captured")[1])
    bridge._attach(AppWindow())
    bridge._transport = _server(True, seen)
    said = bridge.sync()
    assert "POST /api/sync/flex" not in seen
    flex = said["sections"][1]["lines"][0]["text"]
    assert said["ok"] is True and flex.startswith("Skipped: today's Activity sync at 11:02 succeeded and covered through 2031-03-14")
    assert "9 fills are in the journal" in said["sections"][0]["lines"][-1]["text"]


def test_sync_with_tws_closed_says_so_and_still_syncs(tmp_path: Path, logged) -> None:
    log, _ = logged
    seen: list[str] = []
    bridge = Bridge("http://127.0.0.1:9", lambda: "s", 1, log, capture=lambda: "no_tws")
    bridge._attach(AppWindow())
    bridge._transport = _server(False, seen)
    said = bridge.sync()
    # The journal is still asked what the capture file holds.
    assert seen == [
        "POST /api/sync/tws", "GET /api/sync/status", "POST /api/sync/flex", "GET /api/sync/confirmation",
    ]
    assert said["sections"][0]["lines"][0]["text"].startswith("Not connected")
    assert "Ran:" in said["sections"][1]["lines"][0]["text"]


def test_the_launcher_captures_whenever_the_capture_path_is_set(tmp_path: Path) -> None:
    """The verdict's path is the comparison's business, not the capture's."""
    from ad_journal.desktop import launcher
    from conftest import make_settings

    assert launcher.make_capturer(make_settings()) is None
    on = make_settings(exec_id_capture_path=str(tmp_path / "c.json"), exec_id_verdict_path="")
    assert isinstance(launcher.make_capturer(on), Capturer)


# ══════════════════════════════════════════════════════════════════════
#  What it asks TWS: read-only, the time, the executions, nothing else
# ══════════════════════════════════════════════════════════════════════


class FakeIB:
    """ib_async's IB, answering the three calls the capture may make
    and failing the test on any other attribute."""

    instances: list["FakeIB"] = []
    ALLOWED = {
        "connectAsync", "reqCurrentTimeAsync", "reqExecutionsAsync", "reqContractDetailsAsync",
        "disconnect", "TimezoneTWS",
    }

    def __init__(self) -> None:
        object.__setattr__(self, "calls", [])
        FakeIB.instances.append(self)

    def __getattribute__(self, name):
        if name in ("calls", "ALLOWED", "instances") or name.startswith("__"):
            return object.__getattribute__(self, name)
        if name not in FakeIB.ALLOWED:
            raise AssertionError(f"the capture asked ib_async for {name}")
        return object.__getattribute__(self, name)

    async def connectAsync(self, host, port, **kwargs):
        self.calls.append(("connect", host, port, kwargs))
        # TWS's own words for an execution's time, as measured.
        sys.modules["ib_async"].decoder.parseIBDatetime("20310317 11:00:00 US/Eastern")

    async def reqCurrentTimeAsync(self):
        self.calls.append(("time",))
        return NOW

    async def reqExecutionsAsync(self):
        self.calls.append(("executions",))
        execution = types.SimpleNamespace(
            execId="E1", time=NOW, shares=2, price=1.25, acctNumber=LIVE, side="BOT"
        )
        contract = types.SimpleNamespace(
            conId=55, symbol="ZZLIVE", localSymbol="ZZLIVE 310321P00580000", secType="OPT",
            right="P", strike=580.0, lastTradeDateOrContractMonth="20310321", multiplier="100",
        )
        report = types.SimpleNamespace(commission=0.7)
        return [types.SimpleNamespace(execution=execution, contract=contract, commissionReport=report)]

    async def reqContractDetailsAsync(self, contract):
        self.calls.append(("details", contract.conId))
        described = types.SimpleNamespace(
            conId=contract.conId, symbol="ZZOLD", localSymbol="ZZOLD", secType="STK",
            right="", strike=0.0, lastTradeDateOrContractMonth="", multiplier="",
        )
        return [types.SimpleNamespace(contract=described)]

    def disconnect(self):
        self.calls.append(("disconnect",))

    TimezoneTWS = ""


@pytest.fixture
def fake_ib(monkeypatch):
    decoder = types.SimpleNamespace(parseIBDatetime=lambda text: text)
    module = types.SimpleNamespace(
        IB=FakeIB, StartupFetchNONE="NONE", decoder=decoder,
        Contract=lambda conId: types.SimpleNamespace(conId=conId),
    )
    monkeypatch.setitem(sys.modules, "ib_async", module)
    monkeypatch.setitem(sys.modules, "ib_async.decoder", decoder)
    FakeIB.instances.clear()
    return module


def test_the_capture_connects_read_only_and_asks_for_nothing_else(fake_ib) -> None:
    answer = asyncio.run(capture_module.fetch_from_tws(7496))
    (ib,) = FakeIB.instances
    connect, *rest = ib.calls
    assert connect[:3] == ("connect", "127.0.0.1", 7496)
    options = connect[3]
    assert options["readonly"] is True
    assert options["fetchFields"] == "NONE"
    # Client 0 binds TWS's manual orders; this is never client 0.
    assert options["clientId"] != 0
    assert rest == [("time",), ("executions",), ("disconnect",)]
    assert [f.exec_id for f in answer.fills] == ["E1"]
    assert answer.fills[0].conid == "55" and answer.fills[0].account == LIVE
    first = answer.fills[0]
    assert (first.side, first.symbol, first.right, first.strike, first.multiplier) == ("BOT", "ZZLIVE", "P", 580.0, 100.0)
    assert first.local_symbol == "ZZLIVE 310321P00580000" and first.commission == 0.7


def test_a_contract_is_described_only_when_asked_for(fake_ib) -> None:
    answer = asyncio.run(capture_module.fetch_from_tws(7496, ["123"]))
    (ib,) = FakeIB.instances
    assert ("details", 123) in ib.calls
    assert answer.contracts["123"]["symbol"] == "ZZOLD"
    assert ib.calls[-1] == ("disconnect",)


def test_an_unreported_commission_is_none_not_a_huge_number() -> None:
    unset = types.SimpleNamespace(commissionReport=types.SimpleNamespace(commission=1.7976931348623157e308))
    assert capture_module._commission(unset) is None
    assert capture_module._commission(types.SimpleNamespace()) is None


def test_the_zone_tws_names_is_recorded_and_the_parser_put_back(fake_ib) -> None:
    original = fake_ib.decoder.parseIBDatetime
    answer = asyncio.run(capture_module.fetch_from_tws(7496))
    assert answer.zone == "US/Eastern"
    assert fake_ib.decoder.parseIBDatetime is original


def test_ib_async_is_given_nowhere_to_write() -> None:
    capture_module._quiet_ib_async()
    quiet = logging.getLogger("ib_async")
    assert quiet.propagate is False
    assert all(isinstance(h, logging.NullHandler) for h in quiet.handlers)
    assert not quiet.isEnabledFor(logging.ERROR)


def test_the_real_library_against_something_that_is_not_tws(tmp_path: Path, logged) -> None:
    """ib_async itself, on a port that accepts and says nothing: the
    capture gives up within its timeout, quietly, and keeps nothing."""
    log, recorder = logged
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen()
    port = server.getsockname()[1]
    accepted = []
    threading.Thread(target=lambda: accepted.append(server.accept()), daemon=True).start()
    try:
        original = capture_module.CONNECT_TIMEOUT_SECONDS
        capture_module.CONNECT_TIMEOUT_SECONDS = 1.0
        taker = Capturer(tmp_path / "c.json", log, ports=(port,))
        assert taker.run_once() == "failed"
    finally:
        capture_module.CONNECT_TIMEOUT_SECONDS = original
        server.close()
    assert not (tmp_path / "c.json").exists()
    assert len(recorder.lines) == 1 and "did not complete" in recorder.lines[0]


def test_every_capture_in_a_process_gets_its_own_event_loop() -> None:
    """ib_async 2.0.1 caches its event loop (util.getLoop is
    functools.cache'd), and asyncio.run closes the loop it ran on. So
    every capture after a process's first was handed a closed loop and
    failed with AttributeError before it reached TWS -- the Sync button's
    capture, and every fifteen-minute one.
    Each capture must reach the port, here a closed one, and be refused
    by it."""
    closed = socket.socket()
    closed.bind(("127.0.0.1", 0))
    port = closed.getsockname()[1]
    closed.close()
    capture_module._quiet_ib_async()
    for _ in range(3):
        with pytest.raises(OSError):
            asyncio.run(capture_module.fetch_from_tws(port))
