"""Is TWS's execId Flex's execID? The verdict, and when it is reached.

services.exec_ids judges the fills the desktop app captured from TWS
against the stored executions after every Activity sync that succeeds.
These hold what the verdict means -- SAME only when every covered fill
is under its own ID, DIFFERENT on any fill under another -- which fills
count, that a verdict is final only on enough fills across enough days,
that a final verdict stops being recomputed, that it is shown once, and
that no ID, contract or price leaves the capture file.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from ad_journal.api.routes import ranges as range_route
from ad_journal.db import sanitise
from ad_journal.db.enums import ExecutionSide, SecurityType
from ad_journal.db.models import Execution
from ad_journal.flex.parser import parse_executions
from ad_journal.services import exec_ids
from ad_journal.services.exec_ids import DIFFERENT, INCONCLUSIVE, SAME, Fill, Stored, judge
from dialects import every_dialect_async  # noqa: F401 -- a fixture
from test_expirations import WITH_EP, ORPHAN, _sync
from test_ingest_and_matching import EXPIRES, ZONE
from test_ranges import _seed
from test_statement_clock import _journal

NY = ZoneInfo("America/New_York")
TODAY = date(2031, 3, 20)
AT = datetime(2031, 3, 17, 15, 0, tzinfo=UTC)  # 11:00 in New York


def fill(exec_id: str, at: datetime = AT, conid: str = "C1", shares: float = 2, price: float = 1.5) -> Fill:
    return Fill(exec_id=exec_id, at=at, conid=conid, shares=shares, price=price)


def row(exec_id: str, at: datetime = AT, conid: str = "C1", quantity: float = 2, price: float = 1.5) -> Stored:
    return Stored(exec_id=exec_id, at=at, conid=conid, quantity=quantity, price=price)


def evidence(count: int = exec_ids.MIN_FINAL_FILLS, days: int = exec_ids.MIN_FINAL_DAYS):
    """`count` matching fills spread over `days` days before TODAY: the
    captured fills, and the stored rows that carry their IDs."""
    fills = [
        fill(f"ZZ-EXEC-E{i:03d}", at=AT + timedelta(days=i % days), conid=f"ZZ-CONID-E{i}")
        for i in range(count)
    ]
    return fills, [row(f.exec_id, at=f.at, conid=f.conid) for f in fills]


# ══════════════════════════════════════════════════════════════════════
#  The judgement
# ══════════════════════════════════════════════════════════════════════


def test_the_same_ids_naming_the_same_fills_are_the_same() -> None:
    verdict = judge([fill("A"), fill("B", conid="C2")], [row("A"), row("B", conid="C2")], NY, TODAY)
    assert verdict["verdict"] == SAME
    assert (verdict["covered"], verdict["same_id"], verdict["neither"]) == (2, 2, 0)
    assert verdict["offsets"] == {"0": 2}


def test_a_fill_under_another_id_is_different() -> None:
    """The same contract, quantity and price a few seconds apart, under
    another ID: the same fill named twice."""
    verdict = judge([fill("A")], [row("flex-A", at=AT + timedelta(seconds=3))], NY, TODAY)
    assert verdict["verdict"] == DIFFERENT
    assert verdict["by_attributes"] == 1 and verdict["same_id"] == 0


def test_an_id_naming_another_fill_is_different() -> None:
    verdict = judge([fill("A", price=1.5)], [row("A", price=2.5)], NY, TODAY)
    assert verdict["verdict"] == DIFFERENT
    assert verdict["disagree"] == 1


def test_one_fill_under_another_id_outweighs_many_that_match() -> None:
    fills = [fill(f"A{i}", conid=f"C{i}") for i in range(5)] + [fill("X", conid="CX")]
    stored = [row(f"A{i}", conid=f"C{i}") for i in range(5)] + [row("flex-X", conid="CX")]
    assert judge(fills, stored, NY, TODAY)["verdict"] == DIFFERENT


def test_a_covered_fill_found_nowhere_leaves_it_undecided() -> None:
    verdict = judge([fill("A"), fill("B", conid="C9")], [row("A")], NY, TODAY)
    assert verdict["verdict"] == INCONCLUSIVE
    assert (verdict["same_id"], verdict["neither"]) == (1, 1)


def test_todays_fills_are_not_judged() -> None:
    """Today's fills are in no statement yet."""
    today_fill = fill("A", at=datetime(2031, 3, 20, 15, 0, tzinfo=UTC))
    verdict = judge([today_fill], [row("A", at=today_fill.at)], NY, TODAY)
    assert verdict["verdict"] == INCONCLUSIVE
    assert (verdict["earlier"], verdict["covered"]) == (0, 0)
    assert not exec_ids.due([today_fill], NY, TODAY)
    assert exec_ids.due([fill("B")], NY, TODAY)


def test_a_day_no_statement_covered_says_nothing() -> None:
    """A missed sync leaves a day with no stored fill. Its captured fills
    are left out, not counted as missing."""
    uncovered = fill("U", at=AT - timedelta(days=1), conid="C7")
    verdict = judge([fill("A"), uncovered], [row("A")], NY, TODAY)
    assert verdict["verdict"] == SAME
    assert (verdict["earlier"], verdict["covered"]) == (2, 1)


def test_nothing_covered_is_undecided_not_the_same() -> None:
    verdict = judge([fill("A")], [], NY, TODAY)
    assert verdict["verdict"] == INCONCLUSIVE and verdict["covered"] == 0


def test_days_are_read_in_the_statement_zone() -> None:
    """22:00 in New York on the 19th is the 20th in UTC: a fill from
    yesterday there, on a day the statement covers."""
    late = datetime(2031, 3, 20, 2, 0, tzinfo=UTC)
    verdict = judge([fill("A", at=late)], [row("A", at=late)], NY, TODAY)
    assert verdict["verdict"] == SAME and verdict["covered"] == 1


def test_a_row_another_fill_claimed_by_its_id_is_not_this_ones() -> None:
    """Two identical fills a second apart; the statement holds one. It is
    the one whose ID it carries -- not the other under another name."""
    fills = [fill("A"), fill("B", at=AT + timedelta(seconds=1))]
    verdict = judge(fills, [row("A")], NY, TODAY)
    assert verdict["verdict"] == INCONCLUSIVE
    assert (verdict["same_id"], verdict["by_attributes"], verdict["neither"]) == (1, 0, 1)


def test_a_fill_minutes_away_is_not_found_by_its_attributes() -> None:
    verdict = judge([fill("A")], [row("flex-A", at=AT + timedelta(minutes=3))], NY, TODAY)
    assert verdict["verdict"] == INCONCLUSIVE and verdict["neither"] == 1


def test_the_offsets_are_tws_minus_the_statement() -> None:
    verdict = judge([fill("A", at=AT + timedelta(hours=1))], [row("A")], NY, TODAY)
    assert verdict["offsets"] == {"3600": 1}
    assert verdict["verdict"] == SAME


def test_the_first_capture_format_is_read_too() -> None:
    flat = {"A": {"time": AT.isoformat(), "conid": "C1", "shares": 2, "price": 1.5}}
    assert [f.exec_id for f in exec_ids.fills_from(flat)] == ["A"]
    assert [f.exec_id for f in exec_ids.fills_from({"fills": flat, "captures": []})] == ["A"]


# ══════════════════════════════════════════════════════════════════════
#  In words, and only counts
# ══════════════════════════════════════════════════════════════════════

SECRET_LOOKING = ("ZZ-EXEC-0001.01", "ZZ-CONID-777", "123.4567")


def _capture_of(*fills: Fill) -> dict:
    return {
        "fills": {
            f.exec_id: {"time": f.at.isoformat(), "conid": f.conid, "shares": f.shares, "price": f.price}
            for f in fills
        },
        "captures": [{"tws_zone": "US/Eastern", "tws_clock_minus_local_s": -2}],
    }


@pytest.mark.parametrize(
    "stored,word",
    [
        ([row(SECRET_LOOKING[0], conid=SECRET_LOOKING[1], price=123.4567)], SAME),
        ([row("other", conid=SECRET_LOOKING[1], price=123.4567)], DIFFERENT),
        ([], INCONCLUSIVE),
    ],
)
@pytest.mark.parametrize("enough", [True, False], ids=["final", "so-far"])
def test_the_words_carry_no_id_contract_or_price(stored, word, enough) -> None:
    captured = fill(SECRET_LOOKING[0], conid=SECRET_LOOKING[1], price=123.4567)
    padding, padding_rows = evidence() if enough and stored else ([], [])
    verdict = judge([captured, *padding], stored + padding_rows, NY, TODAY)
    assert verdict["verdict"] == word
    said = exec_ids.describe(verdict, _capture_of(captured, *padding))
    text = json.dumps([said, verdict])
    for value in SECRET_LOOKING:
        assert value not in text
    assert said["line"].startswith("Exec-ID check:")
    assert said["final"] is (enough and word != INCONCLUSIVE)


def test_the_words_say_which_way_it_went() -> None:
    fills, stored = evidence()
    same = exec_ids.describe(judge(fills, stored, NY, TODAY), None)
    assert "name fills the same way" in same["title"] and "SAME" in same["line"]
    assert "agreed with the statement's to the second" in same["detail"]
    different = exec_ids.describe(judge([*fills, fill("A")], [*stored, row("B")], NY, TODAY), None)
    assert "do not name fills the same way" in different["title"]
    assert "would be guessing" in different["detail"]


# ══════════════════════════════════════════════════════════════════════
#  Final only on enough evidence
# ══════════════════════════════════════════════════════════════════════


@pytest.mark.parametrize(
    "count,days,final",
    [
        (exec_ids.MIN_FINAL_FILLS, exec_ids.MIN_FINAL_DAYS, True),
        (exec_ids.MIN_FINAL_FILLS - 1, exec_ids.MIN_FINAL_DAYS, False),
        (exec_ids.MIN_FINAL_FILLS, exec_ids.MIN_FINAL_DAYS - 1, False),
        (exec_ids.MIN_FINAL_FILLS * 3, 1, False),
        (1, 1, False),
    ],
)
@pytest.mark.parametrize("word", [SAME, DIFFERENT])
def test_a_verdict_is_final_only_on_enough_fills_across_enough_days(count, days, final, word) -> None:
    fills, stored = evidence(count, days)
    if word == DIFFERENT:
        # The first fill is in the statement under another ID.
        stored[0] = row("ZZ-EXEC-OTHER", at=fills[0].at, conid=fills[0].conid)
    verdict = judge(fills, stored, NY, TODAY)
    assert verdict["verdict"] == word
    assert (verdict["covered"], verdict["days"]) == (count, days)
    assert exec_ids.is_final(verdict) is final
    said = exec_ids.describe(verdict, None)
    assert said["final"] is final
    if not final:
        assert said["title"] == "Exec-ID check: not decided yet."
        assert said["line"].startswith(f"Exec-ID check: {word} so far")
        assert "runs again after the next sync" in said["detail"]
        assert "has stopped" not in said["detail"]


def test_a_stored_final_flag_without_the_evidence_is_not_final() -> None:
    """A verdict file recorded under the old rule -- final on one fill --
    is held to the new one: the flag is never read, the counts are."""
    recorded = {"verdict": SAME, "covered": 1, "days": 1, "final": True}
    assert not exec_ids.is_final(recorded)


def test_an_inconclusive_verdict_is_never_final_however_much_evidence() -> None:
    """Enough fills over enough days, but one found neither way: the
    question is still open, so the comparison keeps running."""
    fills, stored = evidence(exec_ids.MIN_FINAL_FILLS * 3, exec_ids.MIN_FINAL_DAYS + 1)
    verdict = judge([*fills, fill("ZZ-EXEC-LOST", conid="ZZ-CONID-LOST")], stored, NY, TODAY)
    assert verdict["verdict"] == INCONCLUSIVE
    assert exec_ids.enough_evidence(verdict)
    assert not exec_ids.is_final(verdict)
    assert not exec_ids.is_final({"verdict": INCONCLUSIVE, "covered": 99, "days": 9, "final": True})


def test_a_capture_with_no_verdict_yet_is_a_line_and_no_message() -> None:
    said = exec_ids.describe(None, _capture_of(fill("A"), fill("B")))
    assert said["verdict"] is None and said["seen"] is True
    assert "2 fills captured" in said["line"]
    assert exec_ids.describe(None, None) is None


# ══════════════════════════════════════════════════════════════════════
#  After a sync, against a real database
# ══════════════════════════════════════════════════════════════════════


def _execution(exec_id: str, at: datetime, conid: str = "C1", quantity: float = 2, price: float = 1.5) -> Execution:
    return Execution(
        exec_id=exec_id,
        account_ref="ZZ-TEST-ACCOUNT-1",
        conid=conid,
        symbol="ZZTEST",
        sec_type=SecurityType.STK,
        side=ExecutionSide.BOT,
        quantity=quantity,
        price=price,
        executed_at=at,
    )


def _after(url: str, capture: Path, verdict: Path, now: datetime = datetime(2031, 3, 20, 16, tzinfo=UTC)):
    async def run():
        engine = create_async_engine(url)
        # The driver's errors, redacted, as the application's engine has them.
        sanitise.install(engine)
        try:
            async with async_sessionmaker(engine, expire_on_commit=False)() as session:
                return await exec_ids.after_sync(session, capture, verdict, NY, now, 7)
        finally:
            await engine.dispose()

    return asyncio.run(run())


def test_the_compare_finds_fills_by_id_and_by_day_on_each_database(
    every_dialect_async, tmp_path: Path
) -> None:
    # Far from the captured day, and one beside it: only the window and
    # the ID lookup bring rows back.
    asyncio.run(
        _seed(
            every_dialect_async,
            [
                _execution("A", AT),
                _execution("flex-B", AT + timedelta(seconds=5), conid="C2"),
                _execution("old", AT - timedelta(days=40), conid="C3"),
            ],
        )
    )
    capture, verdict = tmp_path / "capture.json", tmp_path / "verdict.json"
    exec_ids.write_json(capture, _capture_of(fill("A")))
    recorded = _after(every_dialect_async, capture, verdict)
    assert recorded["verdict"] == SAME and recorded["sync_run_id"] == 7
    assert json.loads(verdict.read_text(encoding="utf-8"))["verdict"] == SAME

    verdict.unlink()
    exec_ids.write_json(capture, _capture_of(fill("A"), fill("B", conid="C2")))
    assert _after(every_dialect_async, capture, verdict)["verdict"] == DIFFERENT


def _seed_evidence(url: str) -> list[Fill]:
    fills, _ = evidence()
    asyncio.run(_seed(url, [_execution(f.exec_id, f.at, conid=f.conid) for f in fills]))
    return fills


def test_a_verdict_short_of_the_evidence_is_recomputed(tmp_path: Path) -> None:
    """SAME on one fill is recorded, not final, and compared again."""
    capture, verdict = tmp_path / "capture.json", tmp_path / "verdict.json"
    url = f"sqlite+aiosqlite:///{(tmp_path / 'j.db').as_posix()}"
    asyncio.run(_seed(url, [_execution("A", AT)]))
    exec_ids.write_json(capture, _capture_of(fill("A")))
    first = _after(url, capture, verdict)
    assert first["verdict"] == SAME and first["final"] is False
    fills, _ = evidence()
    asyncio.run(_seed(url, [_execution("A", AT), *(_execution(f.exec_id, f.at, conid=f.conid) for f in fills)]))
    exec_ids.write_json(capture, _capture_of(fill("A"), *fills))
    again = _after(url, capture, verdict)
    assert again["verdict"] == SAME and again["final"] is True


def test_a_final_verdict_is_not_recomputed(tmp_path: Path) -> None:
    capture, verdict = tmp_path / "capture.json", tmp_path / "verdict.json"
    url = f"sqlite+aiosqlite:///{(tmp_path / 'j.db').as_posix()}"
    fills = _seed_evidence(url)
    exec_ids.write_json(capture, _capture_of(*fills))
    assert _after(url, capture, verdict)["final"] is True
    before = verdict.read_bytes()

    # A later capture that would say otherwise changes nothing.
    exec_ids.write_json(capture, _capture_of(*fills, fill("Z", conid="C9")))
    assert _after(url, capture, verdict) is None
    assert verdict.read_bytes() == before


def test_a_final_verdict_stops_the_compare_but_not_the_capture(tmp_path: Path) -> None:
    """Once SAME is recorded: a later sync does not recompute it, and the
    desktop capture still runs and still adds today's fills, for the
    live panel."""
    import logging as _logging

    from ad_journal.desktop.capture import Capturer, TwsAnswer, TwsFill

    capture, verdict = tmp_path / "capture.json", tmp_path / "verdict.json"
    url = f"sqlite+aiosqlite:///{(tmp_path / 'j.db').as_posix()}"
    fills = _seed_evidence(url)
    exec_ids.write_json(capture, _capture_of(*fills))
    assert _after(url, capture, verdict)["verdict"] == SAME
    assert exec_ids.is_final(exec_ids.read_json(verdict))
    recorded = verdict.read_bytes()

    later = datetime(2031, 3, 20, 15, tzinfo=UTC)

    async def tws(port, describe):
        return TwsAnswer(later, "US/Eastern", [
            TwsFill(exec_id="T", at=later, conid="C5", shares=1.0, price=2.0, account="ZZ-LIVE", side="BOT")
        ])

    quiet = _logging.getLogger("test_exec_ids.capture")
    quiet.addHandler(_logging.NullHandler())
    quiet.propagate = False
    taker = Capturer(capture, quiet, fetch=tws, probe=lambda port: True, clock=lambda: later)
    assert taker.run_once() == "captured"
    assert "T" in exec_ids.read_json(capture)["fills"]

    # The next day's sync: the comparison does not run again.
    assert _after(url, capture, verdict, now=datetime(2031, 3, 21, 16, tzinfo=UTC)) is None
    assert verdict.read_bytes() == recorded


def test_an_undecided_verdict_is_recomputed_after_the_next_sync(tmp_path: Path) -> None:
    capture, verdict = tmp_path / "capture.json", tmp_path / "verdict.json"
    url = f"sqlite+aiosqlite:///{(tmp_path / 'j.db').as_posix()}"
    asyncio.run(_seed(url, [_execution("A", AT)]))
    exec_ids.write_json(capture, _capture_of(fill("A"), fill("B", conid="C9")))
    assert _after(url, capture, verdict)["verdict"] == INCONCLUSIVE
    assert not exec_ids.is_final(exec_ids.read_json(verdict))

    asyncio.run(_seed(url, [_execution("A", AT), _execution("B", AT, conid="C9")]))
    assert _after(url, capture, verdict)["verdict"] == SAME


def test_nothing_is_recorded_without_a_capture_from_an_earlier_day(tmp_path: Path) -> None:
    capture, verdict = tmp_path / "capture.json", tmp_path / "verdict.json"
    url = f"sqlite+aiosqlite:///{(tmp_path / 'j.db').as_posix()}"
    asyncio.run(_seed(url, [_execution("A", AT)]))
    assert _after(url, capture, verdict) is None
    exec_ids.write_json(capture, _capture_of(fill("A", at=datetime(2031, 3, 20, 14, tzinfo=UTC))))
    assert _after(url, capture, verdict) is None
    assert not verdict.exists()


def test_a_verdict_is_shown_once_and_again_only_when_it_changes(tmp_path: Path) -> None:
    capture, verdict = tmp_path / "capture.json", tmp_path / "verdict.json"
    url = f"sqlite+aiosqlite:///{(tmp_path / 'j.db').as_posix()}"
    asyncio.run(_seed(url, [_execution("A", AT)]))
    exec_ids.write_json(capture, _capture_of(fill("A"), fill("B", conid="C9")))
    assert _after(url, capture, verdict)["seen"] is False
    assert exec_ids.mark_seen(verdict)
    # The same word again: still seen.
    assert _after(url, capture, verdict)["seen"] is True
    # Another word: shown again.
    asyncio.run(_seed(url, [_execution("A", AT), _execution("B", AT, conid="C9")]))
    assert _after(url, capture, verdict)["seen"] is False


# ══════════════════════════════════════════════════════════════════════
#  Through the sync endpoint
# ══════════════════════════════════════════════════════════════════════


def _statement_fills(statement: str) -> list[Fill]:
    parsed, error = parse_executions(statement, ZONE, EXPIRES, Counter())
    assert error.value == "none" and parsed
    return [
        Fill(exec_id=p.exec_id, at=p.executed_at, conid=p.conid, shares=p.quantity, price=p.price)
        for p in parsed
    ]


@pytest.fixture
def after_the_statement(monkeypatch):
    """The clock a few days after the fixture statement's fills."""
    monkeypatch.setattr(range_route, "now", lambda: datetime(2031, 3, 20, 16, tzinfo=UTC))


def _paths(tmp_path: Path) -> dict:
    return {
        "exec_id_capture_path": str(tmp_path / "data" / "tws_fills_capture.json"),
        "exec_id_verdict_path": str(tmp_path / "data" / "exec_id_verdict.json"),
    }


def test_a_sync_that_succeeds_records_the_verdict_and_the_app_shows_it_once(
    tmp_path: Path, after_the_statement
) -> None:
    paths = _paths(tmp_path)
    fills = _statement_fills(WITH_EP)
    exec_ids.write_json(Path(paths["exec_id_capture_path"]), _capture_of(*fills))
    with _journal(tmp_path, **paths) as client:
        assert _sync(client, WITH_EP)["status"] == "ok"
        check = client.get("/api/sync/status").json()["exec_id_check"]
        # One statement's fills: SAME, and short of the evidence to be final.
        assert check["verdict"] == SAME and check["final"] is False and check["seen"] is False
        assert client.post("/api/sync/exec-ids/seen").status_code == 204
        check = client.get("/api/sync/status").json()["exec_id_check"]
        assert check["seen"] is True and check["line"].startswith("Exec-ID check: SAME so far")

    written = Path(paths["exec_id_verdict_path"]).read_text(encoding="utf-8")
    for f in fills:
        assert f.exec_id not in written and f.conid not in written


def test_a_statement_under_other_ids_is_found_different(tmp_path: Path, after_the_statement) -> None:
    paths = _paths(tmp_path)
    renamed = [
        Fill(exec_id=f"tws-{i}", at=f.at, conid=f.conid, shares=f.shares, price=f.price)
        for i, f in enumerate(_statement_fills(WITH_EP))
    ]
    exec_ids.write_json(Path(paths["exec_id_capture_path"]), _capture_of(*renamed))
    with _journal(tmp_path, **paths) as client:
        assert _sync(client, WITH_EP)["status"] == "ok"
        assert client.get("/api/sync/status").json()["exec_id_check"]["verdict"] == DIFFERENT


def test_a_refused_sync_compares_nothing(tmp_path: Path, after_the_statement) -> None:
    paths = _paths(tmp_path)
    exec_ids.write_json(Path(paths["exec_id_capture_path"]), _capture_of(*_statement_fills(WITH_EP)))
    with _journal(tmp_path, **paths) as client:
        assert _sync(client, ORPHAN)["status"] == "failed"
    assert not Path(paths["exec_id_verdict_path"]).exists()


def test_a_compare_that_fails_does_not_fail_the_sync(
    tmp_path: Path, after_the_statement, monkeypatch, caplog
) -> None:
    paths = _paths(tmp_path)

    async def broken(*args, **kwargs):
        raise RuntimeError("ZZ-SECRET-IN-A-MESSAGE")

    monkeypatch.setattr(exec_ids, "after_sync", broken)
    with caplog.at_level(logging.INFO, logger="ad_journal"):
        with _journal(tmp_path, **paths) as client:
            assert _sync(client, WITH_EP)["status"] == "ok"
    assert "exec-id compare failed: RuntimeError" in caplog.text
    assert "ZZ-SECRET-IN-A-MESSAGE" not in caplog.text


def test_the_compare_logs_counts_and_no_id(tmp_path: Path, after_the_statement, caplog) -> None:
    paths = _paths(tmp_path)
    fills = _statement_fills(WITH_EP)
    exec_ids.write_json(Path(paths["exec_id_capture_path"]), _capture_of(*fills))
    with caplog.at_level(logging.INFO, logger="ad_journal"):
        with _journal(tmp_path, **paths) as client:
            _sync(client, WITH_EP)
    assert "exec-id compare: verdict=SAME" in caplog.text
    for f in fills:
        assert f.exec_id not in caplog.text


def test_the_status_says_nothing_with_the_measurement_off(tmp_path: Path) -> None:
    with _journal(tmp_path) as client:
        assert client.get("/api/sync/status").json()["exec_id_check"] is None
        assert client.post("/api/sync/exec-ids/seen").status_code == 204


def test_the_files_default_to_the_data_directory() -> None:
    from ad_journal.config import Settings

    fields = Settings.model_fields
    assert fields["exec_id_capture_path"].default == "./data/tws_fills_capture.json"
    assert fields["exec_id_verdict_path"].default == "./data/exec_id_verdict.json"
