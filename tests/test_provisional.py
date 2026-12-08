"""Fills from TWS in the journal, provisional, until the statement replaces them.

A captured fill is written as a provisional execution and trades build
from it like any other. When an Activity sync succeeds, every
provisional fill on a day its statement covers is retired and the
statement's fills stand alone; days after the statement's last keep
theirs. What was done on a provisional trade -- the intent sealed
against it, its review -- is carried to the statement's fill it is
matched to, or flagged; never dropped, never re-sealed.

Each test runs the same functions, in the same order, as
POST /api/sync/tws and POST /api/sync/flex do, inside an async session's
`run_sync` as they do, with the seal's flush guard and its database
trigger in place -- on SQLite and on PostgreSQL. The last tests go
through the endpoints themselves.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session

from ad_journal.api.routes import ranges as range_route
from ad_journal.db import sanitise
from ad_journal.db.enums import (
    Direction,
    Emotion,
    ExecutionSide,
    Grade,
    IntentStatus,
    Mistake,
    OptionRight,
    SecurityType,
)
from ad_journal.db.models import Execution, HeldReview, Intent, Review, ReviewMistake, Trade
from ad_journal.db.seal import guard_sealed_intents
from ad_journal.flex.ingest import ingest_executions, match_and_seal, rebuild_positions
from ad_journal.flex.parser import ParsedExecution, parse_executions
from ad_journal.flex.provisional import PREFIX, ingest_capture, retire_covered
from ad_journal.services import exec_ids
from dialects import every_dialect_async  # noqa: F401 -- a fixture
from test_expirations import _Serves
from test_ingest_and_matching import EXPIRES, fixture_xml
from test_ranges import _seed
from test_statement_clock import _flex, _journal, _post_sync

NY = ZoneInfo("America/New_York")
DAY = date(2031, 3, 13)  # a Thursday
NEXT = date(2031, 3, 14)
ARMED_AT = datetime(2031, 3, 13, 13, 0, tzinfo=UTC)  # 09:00 in New York
OPEN = datetime(2031, 3, 13, 14, 31, 5, tzinfo=UTC)
CLOSE = datetime(2031, 3, 13, 15, 2, 40, tzinfo=UTC)
CONID = "ZZ-CONID-PROV-1"
ACCOUNT = "ZZ-TEST-ACCOUNT-1"


# ══════════════════════════════════════════════════════════════════════
#  The same steps the endpoints take
# ══════════════════════════════════════════════════════════════════════


def captured(raw: str, at: datetime, side: str, qty: float = 2, price: float = 1.5, conid: str = CONID) -> tuple:
    return raw, {
        "time": at.isoformat(),
        "conid": conid,
        "shares": qty,
        "price": price,
        "side": side,
        "symbol": "ZZALFA",
        "local_symbol": "ZZALFA 310314C00200000",
        "sec_type": "OPT",
        "right": "C",
        "strike": 200.0,
        "expiry": "20310314",
        "multiplier": 100.0,
        "commission": 0.65,
    }


def flex(exec_id: str, at: datetime, side: str, qty: float = 2, price: float = 1.5, conid: str = CONID) -> ParsedExecution:
    return ParsedExecution(
        exec_id=exec_id,
        order_id=None,
        account_ref=ACCOUNT,
        conid=conid,
        symbol="ZZALFA 310314C00200000",
        underlying_symbol="ZZALFA",
        sec_type=SecurityType.OPT,
        option_right=OptionRight.CALL,
        strike=200.0,
        expiry=date(2031, 3, 14),
        multiplier=100.0,
        side=ExecutionSide(side),
        quantity=qty,
        price=price,
        proceeds=None,
        commission=0.71,
        currency="USD",
        executed_at=at,
        open_close="O" if side == "BOT" else "C",
        notes_codes=None,
    )


def from_tws(session: Session, *fills: tuple) -> dict:
    """POST /api/sync/tws's work."""
    report = ingest_capture(session, dict(fills), NY)
    rebuild_positions(session, {(e.account_ref, e.conid) for e in report.created})
    sealed, _ = match_and_seal(
        session, report.created, window_minutes=240, observed_at=datetime(2031, 3, 20, tzinfo=UTC)
    )
    return {"new": len(report.created), "covered": report.skipped_covered, "sealed": sealed}


def from_statement(session: Session, parsed: list, first: date, last: date, *, by_id: bool = False) -> dict:
    """POST /api/sync/flex's pipeline, from its ingest to its seal."""
    created, _ = ingest_executions(session, parsed)
    keys = {(e.account_ref, e.conid) for e in created}
    retired = retire_covered(session, first, last, NY, by_id=by_id, now=datetime(2031, 3, 20, tzinfo=UTC))
    keys |= retired.keys
    report: dict = {}
    rebuild_positions(session, keys, retired.carry, report)
    match_and_seal(session, created, window_minutes=240, observed_at=datetime(2031, 3, 20, tzinfo=UTC))
    return {"retired": retired.retired, "unconfirmed": retired.unconfirmed, **report}


@pytest.fixture
def journal(every_dialect_async):
    """run(fn) runs fn(session) in one committed transaction."""
    asyncio.run(_seed(every_dialect_async, []))
    if not event.contains(Session, "before_flush", guard_sealed_intents):
        event.listen(Session, "before_flush", guard_sealed_intents)

    def run(fn):
        async def go():
            engine = create_async_engine(every_dialect_async)
            sanitise.install(engine)
            try:
                async with async_sessionmaker(engine, expire_on_commit=False)() as session:
                    result = await session.run_sync(fn)
                    await session.commit()
                    return result
            finally:
                await engine.dispose()

        return asyncio.run(go())

    return run


def live_fills(session: Session) -> list[Execution]:
    return list(session.execute(select(Execution).where(Execution.is_void.is_(False))).scalars())


def arm(session: Session) -> int:
    intent = Intent(
        symbol="ZZALFA",
        side=Direction.LONG,
        sec_type=SecurityType.OPT,
        thesis="A hand-authored thesis belonging to no real strategy",
        conviction=3,
        emotion=Emotion.CALM,
        on_plan_preopen=True,
        status=IntentStatus.ARMED,
        created_at=ARMED_AT,
        updated_at=ARMED_AT,
    )
    session.add(intent)
    session.flush()
    return intent.id


def review(session: Session, trade_id: int) -> None:
    written = Review(trade_id=trade_id, grade=Grade.B, lesson="Waited for the level")
    written.mistakes = [ReviewMistake(mistake=Mistake.EXITED_EARLY)]
    session.add(written)
    session.flush()


def only_trade(session: Session) -> Trade:
    (trade,) = session.execute(select(Trade)).scalars()
    return trade


# ══════════════════════════════════════════════════════════════════════
#  In the journal at once
# ══════════════════════════════════════════════════════════════════════


def test_captured_fills_build_a_provisional_trade(journal) -> None:
    def work(session):
        done = from_tws(session, captured("T1", OPEN, "BOT"), captured("T2", CLOSE, "SLD", price=1.8))
        trade = only_trade(session)
        fills = live_fills(session)
        return done, trade.is_provisional, float(trade.net_pnl), [f.exec_id for f in fills], [f.provisional for f in fills]

    done, provisional, net, ids, flags = journal(work)
    assert done["new"] == 2
    assert provisional is True
    # (1.80 - 1.50) x 2 x 100, less TWS's 0.65 a fill: not final.
    assert net == pytest.approx(58.7)
    assert sorted(ids) == [PREFIX + "T1", PREFIX + "T2"] and flags == [True, True]


def test_a_fill_without_a_side_or_symbol_is_not_guessed_at(journal) -> None:
    raw, fill = captured("T1", OPEN, "BOT")
    no_side = {k: v for k, v in fill.items() if k != "side"}
    no_symbol = {k: v for k, v in fill.items() if k not in ("symbol", "local_symbol")}

    def work(session):
        report = ingest_capture(session, {"A": no_side, "B": no_symbol}, NY)
        return len(report.created), report.skipped_incomplete

    assert journal(work) == (0, 2)


# ══════════════════════════════════════════════════════════════════════
#  Replaced, day by day, by the statement
# ══════════════════════════════════════════════════════════════════════


def test_the_statement_replaces_the_day_and_nothing_is_counted_twice(journal) -> None:
    def work(session):
        from_tws(session, captured("T1", OPEN, "BOT"), captured("T2", CLOSE, "SLD", price=1.8))
        done = from_statement(
            session,
            [flex("F1", OPEN + timedelta(seconds=2), "BOT"), flex("F2", CLOSE + timedelta(seconds=1), "SLD", price=1.8)],
            DAY,
            DAY,
        )
        # TWS still holds the day's fills, and one more it never sent before:
        # none comes back, because the statement covers the day.
        again = from_tws(
            session,
            captured("T1", OPEN, "BOT"),
            captured("T2", CLOSE, "SLD", price=1.8),
            captured("T3", CLOSE + timedelta(minutes=5), "BOT"),
        )
        trades = list(session.execute(select(Trade)).scalars())
        retired = list(session.execute(select(Execution).where(Execution.superseded_at.is_not(None))).scalars())
        return done, again, sorted(f.exec_id for f in live_fills(session)), trades, retired

    done, again, live, trades, retired = journal(work)
    assert (done["retired"], done["unconfirmed"]) == (2, 0)
    assert live == ["F1", "F2"]
    assert len(trades) == 1 and trades[0].is_provisional is False
    # The statement's figures now: its commission, not TWS's.
    assert float(trades[0].net_pnl) == pytest.approx(60 - 1.42)
    assert all(r.is_void and r.confirmed_by_execution_id is not None and not r.unconfirmed for r in retired)
    assert (again["new"], again["covered"]) == (0, 1)


def test_days_after_the_statements_end_keep_their_provisional_fills(journal) -> None:
    later = OPEN + timedelta(days=1)

    def work(session):
        from_tws(
            session,
            captured("T1", OPEN, "BOT"),
            captured("T2", CLOSE, "SLD", price=1.8),
            captured("N1", later, "BOT", conid="ZZ-CONID-PROV-2"),
        )
        done = from_statement(
            session,
            [flex("F1", OPEN, "BOT"), flex("F2", CLOSE, "SLD", price=1.8)],
            DAY,
            DAY,
        )
        survivors = [f.exec_id for f in live_fills(session) if f.provisional]
        open_trade = session.execute(select(Trade).where(Trade.conid == "ZZ-CONID-PROV-2")).scalar_one()
        return done, survivors, open_trade.is_provisional

    done, survivors, provisional = journal(work)
    assert done["retired"] == 2
    assert survivors == [PREFIX + "N1"]
    assert provisional is True


def test_the_statements_days_are_read_in_its_zone(journal) -> None:
    """21:30 in New York on the 13th is the 14th in UTC: still the 13th's
    fill, retired with the 13th."""
    evening = datetime(2031, 3, 14, 1, 30, tzinfo=UTC)

    def work(session):
        from_tws(session, captured("T1", evening, "BOT"))
        return from_statement(session, [flex("F1", evening, "BOT")], DAY, DAY)

    assert journal(work)["retired"] == 1


# ══════════════════════════════════════════════════════════════════════
#  What was done on a provisional trade goes with it
# ══════════════════════════════════════════════════════════════════════


def test_a_seal_on_a_provisional_fill_survives_with_its_original_sealed_at(journal) -> None:
    def work(session):
        intent_id = arm(session)
        sealed = from_tws(session, captured("T1", OPEN, "BOT"), captured("T2", CLOSE, "SLD", price=1.8))["sealed"]
        intent = session.get(Intent, intent_id)
        before = (intent.sealed_at, intent.sealed_by_execution_id)
        provisional_trade = only_trade(session).id
        from_statement(
            session,
            [flex("F1", OPEN + timedelta(seconds=3), "BOT"), flex("F2", CLOSE, "SLD", price=1.8)],
            DAY,
            DAY,
        )
        session.expire_all()
        intent = session.get(Intent, intent_id)
        trade = only_trade(session)
        holding = session.execute(
            select(Execution.trade_id).where(Execution.exec_id == "F1")
        ).scalar_one()
        return sealed, before, intent, trade, holding, provisional_trade

    sealed, before, intent, trade, holding, provisional_trade = journal(work)
    assert sealed == 1
    assert intent.status is IntentStatus.SEALED
    # The seal is untouched: the same moment, the same (now retired) fill.
    assert (intent.sealed_at, intent.sealed_by_execution_id) == before
    assert intent.sealed_at == OPEN
    # And it sits on the statement's trade, the one holding the matched fill.
    assert intent.trade_id == trade.id == holding
    assert trade.is_provisional is False


def test_a_review_carries_over_whole(journal) -> None:
    def work(session):
        from_tws(session, captured("T1", OPEN, "BOT"), captured("T2", CLOSE, "SLD", price=1.8))
        review(session, only_trade(session).id)
        written_at = session.get(Review, only_trade(session).id).created_at
        from_statement(
            session,
            [flex("F1", OPEN + timedelta(seconds=40), "BOT"), flex("F2", CLOSE, "SLD", price=1.8)],
            DAY,
            DAY,
        )
        session.expire_all()
        trade = only_trade(session)
        carried = session.get(Review, trade.id)
        held = session.execute(select(func.count()).select_from(HeldReview)).scalar_one()
        return written_at, carried, [m.mistake for m in carried.mistakes], held

    written_at, carried, mistakes, held = journal(work)
    assert (carried.grade, carried.lesson) == (Grade.B, "Waited for the level")
    assert mistakes == [Mistake.EXITED_EARLY]
    assert carried.created_at == written_at
    assert held == 0


def test_a_review_survives_an_ordinary_rebuild(journal) -> None:
    """A later fill on the same contract rebuilds its trades; the review
    stays on the trade its opening fill is in."""

    def work(session):
        from_statement(session, [flex("F1", OPEN, "BOT"), flex("F2", CLOSE, "SLD", price=1.8)], DAY, DAY)
        review(session, only_trade(session).id)
        from_statement(session, [flex("F3", OPEN + timedelta(days=1), "BOT")], NEXT, NEXT)
        session.expire_all()
        holding = session.execute(select(Execution.trade_id).where(Execution.exec_id == "F1")).scalar_one()
        return session.get(Review, holding)

    kept = journal(work)
    assert kept is not None and kept.grade is Grade.B


def test_with_a_same_verdict_work_carries_over_by_execution_id(journal) -> None:
    """Five minutes apart -- too far for the attributes -- but the same ID."""

    def work(by_id):
        def inner(session):
            intent_id = arm(session)
            from_tws(session, captured("0000e0d5.65a1b2c3.01.01", OPEN, "BOT"))
            done = from_statement(
                session, [flex("0000e0d5.65a1b2c3.01.01", OPEN + timedelta(minutes=5), "BOT")], DAY, DAY, by_id=by_id
            )
            session.expire_all()
            return done, session.get(Intent, intent_id).trade_id

        return inner

    done, trade_id = journal(work(True))
    assert done["unconfirmed"] == 0 and trade_id is not None


def test_without_a_same_verdict_the_id_alone_matches_nothing(journal) -> None:
    def work(session):
        from_tws(session, captured("0000e0d5.65a1b2c3.01.01", OPEN, "BOT"))
        return from_statement(
            session, [flex("0000e0d5.65a1b2c3.01.01", OPEN + timedelta(minutes=5), "BOT")], DAY, DAY, by_id=False
        )

    assert journal(work)["unconfirmed"] == 1


def test_unmatched_work_is_flagged_never_dropped_and_never_resealed(journal) -> None:
    """The statement's fill is at another price: no match. The fill is
    flagged, its review held, its seal left exactly where it was."""

    def work(session):
        # An earlier statement, as there always is in use: the provisional
        # fills then carry the account it named, and share their
        # contract's key with the statement's -- where a guess by time
        # would find the statement's trade.
        from_statement(
            session, [flex("F0", OPEN - timedelta(days=1), "BOT", conid="ZZ-CONID-EARLIER")], DAY - timedelta(days=1), DAY - timedelta(days=1)
        )
        intent_id = arm(session)
        from_tws(session, captured("T1", OPEN, "BOT"), captured("T2", CLOSE, "SLD", price=1.8))
        review(session, session.execute(select(Trade).where(Trade.conid == CONID)).scalar_one().id)
        intent = session.get(Intent, intent_id)
        before = (intent.sealed_at, intent.sealed_by_execution_id)
        done = from_statement(
            session,
            [flex("F1", OPEN, "BOT", price=1.55), flex("F2", CLOSE, "SLD", price=1.8)],
            DAY,
            DAY,
        )
        session.expire_all()
        intent = session.get(Intent, intent_id)
        trade = session.execute(select(Trade).where(Trade.conid == CONID)).scalar_one()
        opening = session.get(Execution, before[1])
        assert opening.account_ref == trade.account_ref == ACCOUNT
        held = list(session.execute(select(HeldReview)).scalars())
        on_trade = (trade.intent, trade.review)
        return done, before, intent, on_trade, opening, held, [m.mistake for m in held[0].mistakes]

    done, before, intent, on_trade, opening, held, mistakes = journal(work)
    assert done["unconfirmed"] == 1 and done["held_reviews"] == 1
    assert opening.unconfirmed is True and opening.is_void is True
    # Sealed as before, against the provisional fill, on no trade...
    assert (intent.sealed_at, intent.sealed_by_execution_id) == before
    assert intent.status is IntentStatus.SEALED and intent.trade_id is None
    # ...and the statement's trade carries neither the intent nor the review.
    assert on_trade == (None, None)
    (kept,) = held
    assert (kept.grade, kept.lesson, kept.symbol) == (Grade.B, "Waited for the level", "ZZALFA 310314C00200000")
    assert mistakes == [Mistake.EXITED_EARLY]


def test_the_exec_id_check_ignores_provisional_fills(every_dialect_async, journal, tmp_path: Path) -> None:
    """A provisional fill carries TWS's own ID: a check that read it would
    find every captured fill under it and call the IDs the SAME."""
    capture, verdict = tmp_path / "capture.json", tmp_path / "verdict.json"
    raw, fill = captured("0000e0d5.65a1b2c3.01.01", OPEN, "BOT")
    exec_ids.write_json(capture, {"fills": {raw: fill}})
    journal(lambda session: from_tws(session, (raw, fill)))

    async def compare():
        engine = create_async_engine(every_dialect_async)
        sanitise.install(engine)
        try:
            async with async_sessionmaker(engine, expire_on_commit=False)() as session:
                return await exec_ids.after_sync(
                    session, capture, verdict, NY, datetime(2031, 3, 20, 16, tzinfo=UTC), 1
                )
        finally:
            await engine.dispose()

    recorded = asyncio.run(compare())
    assert recorded["verdict"] == exec_ids.INCONCLUSIVE
    assert (recorded["covered"], recorded["same_id"]) == (0, 0)


# ══════════════════════════════════════════════════════════════════════
#  Through the endpoints
# ══════════════════════════════════════════════════════════════════════


def test_through_the_endpoints_a_provisional_day_shows_and_then_gives_way(
    tmp_path: Path, monkeypatch
) -> None:
    basic = fixture_xml("flex_trades_basic.xml")
    parsed, error = parse_executions(basic, NY, EXPIRES, Counter())
    assert error.value == "none" and parsed
    capture = tmp_path / "data" / "tws_fills_capture.json"
    exec_ids.write_json(
        capture,
        {
            "fills": {
                f"T{i}": {
                    "time": p.executed_at.isoformat(),
                    "conid": p.conid,
                    "shares": p.quantity,
                    "price": p.price,
                    "side": p.side.value,
                    "symbol": p.underlying_symbol or p.symbol,
                    "local_symbol": p.symbol,
                    "sec_type": p.sec_type.value,
                    "right": p.option_right.value if p.option_right else "",
                    "strike": p.strike or 0,
                    "expiry": p.expiry.strftime("%Y%m%d") if p.expiry else "",
                    "multiplier": p.multiplier,
                }
                for i, p in enumerate(parsed)
                if not p.is_expiration
            }
        },
    )
    monkeypatch.setattr(range_route, "now", lambda: datetime(2031, 3, 4, 21, 30, tzinfo=UTC))
    with _journal(tmp_path, exec_id_capture_path=str(capture)) as client:
        secret = {"X-Sync-Secret": "y" * 64}
        ingested = client.post("/api/sync/tws", headers=secret).json()
        assert ingested["status"] == "ok" and ingested["new"] > 0
        listed = client.get("/api/trades", params={"limit": 200}).json()["items"]
        assert listed and all(t["is_provisional"] for t in listed)
        before = client.get("/api/stats/summary").json()["count"]
        assert before == sum(1 for t in listed if not t["is_open"])

        # The statement, asked for just before its whenGenerated (17:00
        # in New York on the 4th).
        asked = datetime(2031, 3, 4, 22, 0, tzinfo=UTC) - timedelta(seconds=8)
        client.app_ref.state.flex_client = _flex(client.settings, _Serves(basic), [asked])
        synced = _post_sync(client)
        assert synced["status"] == "ok"
        assert synced["provisional_retired"] == ingested["new"]
        after = client.get("/api/trades", params={"limit": 200}).json()["items"]
        assert after and not any(t["is_provisional"] for t in after)
        status = client.get("/api/sync/status").json()
        assert status["unconfirmed_fills"] == synced["provisional_unconfirmed"]
        # The Sync result lists them: confirmed by this statement, its days,
        # and none left waiting.
        listed = client.get("/api/sync/confirmation").json()
        assert len(listed["confirmed"]) == synced["provisional_retired"] - synced["provisional_unconfirmed"]
        assert len(listed["unconfirmed"]) == synced["provisional_unconfirmed"]
        assert listed["awaiting"] == []
        assert synced["statement_from_date"] and synced["statement_to_date"]
        assert (listed["statement_from"], listed["statement_to"]) == (
            synced["statement_from_date"], synced["statement_to_date"]
        )

        # A later capture of the same fills brings nothing back.
        again = client.post("/api/sync/tws", headers=secret).json()
        assert again["new"] == 0


def test_the_tws_endpoint_needs_the_sync_secret(tmp_path: Path) -> None:
    with _journal(tmp_path, exec_id_capture_path=str(tmp_path / "c.json")) as client:
        assert client.post("/api/sync/tws").status_code in (401, 403)
        assert client.post("/api/sync/tws", headers={"X-Sync-Secret": "wrong"}).status_code == 403
