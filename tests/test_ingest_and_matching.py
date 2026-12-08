"""Ingest, trade building, and matching intent to fills.

The matcher is the part of this application most likely to be quietly
"improved" into guessing. It is given a fill and a set of armed intents
and asked which one the fill belongs to, and the tempting answer when
two are equally plausible is to pick the closer one. That is wrong: a
wrongly matched intent reads as evidence and is false, whereas an
unmatched trade is visibly unmatched. The ambiguity tests below exist to
make that behaviour expensive to change.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo
from pathlib import Path

import pytest
from sqlalchemy import create_engine, event, func, select, text
from sqlalchemy.orm import Session, sessionmaker

from ad_journal.db import triggers
from ad_journal.db.enums import Direction, Emotion, IntentStatus, OptionRight, SecurityType
from ad_journal.db.models import Base, Execution, Intent, Trade
from ad_journal.db.seal import guard_sealed_intents
from ad_journal.flex.ingest import (
    expire_stale_intents,
    ingest_executions,
    match_and_seal,
    rebuild_positions,
)
from ad_journal.flex.parser import parse_executions
from ad_journal.flex.session import expiration_moment, parse_session
from conftest import make_settings

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
WINDOW = 240

# The fixtures' timestamps are bare wall-clock readings, as Flex writes
# them, and are read in this zone -- the real conversion, not a UTC
# pass-through that would hide a missing one. They open at 14:30 on
# 2031-03-04, which is before that year's switch to daylight time, so
# 14:30 in New York is 19:30 UTC.
ZONE = ZoneInfo("America/New_York")
# Expirations are stamped at the default option session's close plus
# its tolerance, as the sync stamps them.
_DEFAULT = make_settings()
EXPIRES = expiration_moment(
    parse_session(_DEFAULT.flex_option_session),
    timedelta(minutes=_DEFAULT.flex_option_session_tolerance_minutes),
)
FILL_TIME = datetime(2031, 3, 4, 19, 30, tzinfo=UTC)
# When the sync received the statement: after every fixture fill and
# after every intent the tests arm.
OBSERVED_AT = datetime(2031, 3, 20, 12, 0, tzinfo=UTC)
ARM_TIME = FILL_TIME - timedelta(minutes=20)


@pytest.fixture
def sessions(tmp_path: Path):
    engine = create_engine(f"sqlite:///{(tmp_path / 'ingest.db').as_posix()}", future=True)

    @event.listens_for(engine, "connect")
    def _pragmas(dbapi_connection, _record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    with engine.begin() as connection:
        for statement in triggers.create_statements("sqlite"):
            connection.execute(text(statement))

    factory = sessionmaker(engine, expire_on_commit=False, autoflush=False)
    event.listen(Session, "before_flush", guard_sealed_intents)
    yield factory
    event.remove(Session, "before_flush", guard_sealed_intents)
    engine.dispose()


def fixture_xml(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def run_sync(session: Session, name: str) -> tuple[int, int, int]:
    """The whole pipeline for one statement, as the sync endpoint runs it."""
    parsed, error = parse_executions(fixture_xml(name), ZONE, EXPIRES)
    assert error.value == "none", error
    created, seen = ingest_executions(session, parsed)
    keys = {(e.account_ref, e.conid) for e in created}
    rebuild_positions(session, keys)
    sealed, ambiguous = match_and_seal(
        session, created, window_minutes=WINDOW, observed_at=OBSERVED_AT
    )
    session.commit()
    return len(created), sealed, ambiguous


def make_intent(session: Session, **overrides) -> Intent:
    values = {
        "symbol": "ZZALFA",
        "side": Direction.LONG,
        "sec_type": SecurityType.OPT,
        "thesis": "A hand-authored thesis belonging to no real strategy",
        "conviction": 3,
        "emotion": Emotion.CALM,
        "on_plan_preopen": True,
        "status": IntentStatus.ARMED,
        "created_at": ARM_TIME,
        "updated_at": ARM_TIME,
    }
    values.update(overrides)
    intent = Intent(**values)
    session.add(intent)
    session.commit()
    return intent


# ══════════════════════════════════════════════════════════════════════
#  Idempotency, proven by running the same statement twice
# ══════════════════════════════════════════════════════════════════════


def test_ingesting_the_same_statement_twice_changes_nothing(sessions) -> None:
    """Flex reports overlap between runs by design.

    A query for "last week" run daily returns the same fills six more
    times. If re-ingesting were not a no-op, every position would be
    counted seven times. Asserted by running it and comparing the whole
    database, not by asserting that a unique constraint exists.
    """
    with sessions() as session:
        created_first, _, _ = run_sync(session, "flex_trades_basic.xml")
        assert created_first == 4

        def snapshot() -> dict:
            return {
                "executions": session.execute(
                    select(Execution.exec_id).order_by(Execution.exec_id)
                ).scalars().all(),
                "trades": session.execute(
                    select(
                        Trade.public_ref,
                        Trade.avg_entry_px,
                        Trade.avg_exit_px,
                        Trade.net_pnl,
                        Trade.quantity_opened,
                    ).order_by(Trade.public_ref)
                ).all(),
                "execution_count": session.execute(
                    select(func.count()).select_from(Execution)
                ).scalar(),
                "trade_count": session.execute(
                    select(func.count()).select_from(Trade)
                ).scalar(),
            }

        before = snapshot()

        created_second, sealed, ambiguous = run_sync(session, "flex_trades_basic.xml")

        assert created_second == 0, "the second run inserted rows"
        assert sealed == 0
        assert ambiguous == 0
        assert snapshot() == before, "the second run changed the database"


def test_a_third_run_still_changes_nothing(sessions) -> None:
    with sessions() as session:
        run_sync(session, "flex_trades_basic.xml")
        run_sync(session, "flex_trades_basic.xml")
        counts = (
            session.execute(select(func.count()).select_from(Execution)).scalar(),
            session.execute(select(func.count()).select_from(Trade)).scalar(),
        )
        run_sync(session, "flex_trades_basic.xml")
        assert (
            session.execute(select(func.count()).select_from(Execution)).scalar(),
            session.execute(select(func.count()).select_from(Trade)).scalar(),
        ) == counts


def test_a_statement_listing_one_execution_twice_inserts_it_once(sessions) -> None:
    with sessions() as session:
        parsed, _ = parse_executions(fixture_xml("flex_trades_basic.xml"), ZONE, EXPIRES)
        created, seen = ingest_executions(session, parsed + parsed)
        session.commit()
        assert seen == 8
        assert len(created) == 4


# ══════════════════════════════════════════════════════════════════════
#  Trade building
# ══════════════════════════════════════════════════════════════════════


def test_scaling_in_then_out_is_one_trade(sessions) -> None:
    """Three fills, one idea, one row."""
    with sessions() as session:
        run_sync(session, "flex_trades_basic.xml")
        closed = session.execute(
            select(Trade).where(Trade.is_open.is_(False))
        ).scalars().all()
        assert len(closed) == 1

        trade = closed[0]
        assert float(trade.quantity_opened) == 5
        # (3 x 2.00 + 2 x 2.50) / 5
        assert float(trade.avg_entry_px) == pytest.approx(2.20)
        assert float(trade.avg_exit_px) == pytest.approx(4.00)
        # (4.00 - 2.20) x 5 x 100
        assert float(trade.gross_pnl) == pytest.approx(900.0)
        assert float(trade.fees) == pytest.approx(5.0)
        assert float(trade.net_pnl) == pytest.approx(895.0)
        assert trade.held_minutes == 50


def test_an_unclosed_position_is_an_open_trade(sessions) -> None:
    with sessions() as session:
        run_sync(session, "flex_trades_basic.xml")
        open_trades = session.execute(
            select(Trade).where(Trade.is_open.is_(True))
        ).scalars().all()
        assert len(open_trades) == 1
        assert open_trades[0].underlying_symbol == "ZZBRVO"
        assert open_trades[0].net_pnl is None


def test_an_expiration_closes_the_trade_as_worthless(sessions) -> None:
    """Ingested as the broker's own event, not inferred from silence."""
    with sessions() as session:
        run_sync(session, "flex_trades_expiration.xml")
        trade = session.execute(
            select(Trade).where(Trade.underlying_symbol == "ZZCHLI")
        ).scalar_one()
        assert trade.expired_worthless is True
        assert trade.is_open is False
        assert float(trade.avg_exit_px) == 0.0
        assert float(trade.net_pnl) < 0


def test_a_position_opened_on_its_expiry_date_is_one_long_trade(sessions) -> None:
    """Bought on the expiry date and held to expiry: the shape of every
    expiring contract in the first real statement. With expirations at
    midnight this built a SHORT trade opened by the expiration, closing
    before it opened, whose real opening fill could never seal an intent.
    """
    opened_same_day = fixture_xml("flex_trades_expiration.xml").replace(
        'dateTime="20310310;100000"', 'dateTime="20310314;100000"'
    )
    assert 'dateTime="20310314;100000"' in opened_same_day
    parsed, error = parse_executions(opened_same_day, ZONE, EXPIRES)
    assert error.value == "none"

    with sessions() as session:
        make_intent(
            session,
            symbol="ZZCHLI",
            created_at=datetime(2031, 3, 14, 13, 50, tzinfo=UTC),
            updated_at=datetime(2031, 3, 14, 13, 50, tzinfo=UTC),
        )
        created, _ = ingest_executions(session, parsed)
        rebuild_positions(session, {(e.account_ref, e.conid) for e in created})
        sealed, _ = match_and_seal(
            session, created, window_minutes=WINDOW, observed_at=OBSERVED_AT
        )
        session.commit()

        trade = session.execute(select(Trade)).scalar_one()
        assert trade.direction is Direction.LONG
        assert trade.expired_worthless is True
        # 10:00 New York in daylight time; the expiration at the 16:15
        # close plus the 15-minute tolerance, 16:30 New York.
        assert trade.opened_at.replace(tzinfo=UTC) == datetime(2031, 3, 14, 14, 0, tzinfo=UTC)
        assert trade.closed_at.replace(tzinfo=UTC) == datetime(2031, 3, 14, 20, 30, tzinfo=UTC)
        assert trade.held_minutes > 0
        assert sealed == 1


def test_a_fill_at_the_expiration_moment_still_sorts_before_it(sessions) -> None:
    """16:30 New York is both the last moment a fill is accepted and the
    moment the expiration is stamped. The fill goes first."""
    at_the_bell = (
        fixture_xml("flex_trades_expiration.xml")
        .replace('dateTime="20310310;100000"', 'dateTime="20310314;163000"')
        # An id that sorts after the expiration's `EXP-`, so ordering by
        # id alone would put the expiration first. The fixture's own id
        # sorts before it, and passed this test without a tie-break.
        .replace('execID="EXEC-ZZ-0000000010"', 'execID="ZZ-EXEC-0000000010"')
    )
    assert 'execID="ZZ-EXEC-0000000010"' in at_the_bell
    parsed, _ = parse_executions(at_the_bell, ZONE, EXPIRES)
    assert parsed[0].executed_at == parsed[-1].executed_at
    assert [e.is_expiration for e in parsed] == [False, True]

    with sessions() as session:
        created, _ = ingest_executions(session, parsed)
        rebuild_positions(session, {(e.account_ref, e.conid) for e in created})
        session.commit()
        trade = session.execute(select(Trade)).scalar_one()
        assert trade.direction is Direction.LONG
        assert trade.expired_worthless is True


def test_a_correction_rebuilds_the_trade(sessions) -> None:
    with sessions() as session:
        run_sync(session, "flex_trades_basic.xml")
        run_sync(session, "flex_trades_amended.xml")

        trade = session.execute(
            select(Trade)
            .where(Trade.conid == "ZZ-CONID-00000001")
            .where(Trade.is_open.is_(False))
        ).scalar_one()
        # The cancelled 3 @ 2.00 is replaced by 3 @ 2.20:
        # (3 x 2.20 + 2 x 2.50) / 5
        assert float(trade.avg_entry_px) == pytest.approx(2.32)


def test_a_correction_never_unseals_an_intent(sessions) -> None:
    """A corrected fill changes where the intent ended up, never what it
    claimed. Unsealing on a correction would be an edit path around the
    whole design."""
    with sessions() as session:
        make_intent(session)
        run_sync(session, "flex_trades_basic.xml")

        intent = session.execute(select(Intent)).scalar_one()
        assert intent.sealed_at is not None
        original_seal = intent.sealed_at
        original_execution = intent.sealed_by_execution_id

        run_sync(session, "flex_trades_amended.xml")

        session.expire_all()
        intent = session.execute(select(Intent)).scalar_one()
        assert intent.sealed_at == original_seal
        assert intent.sealed_by_execution_id == original_execution
        assert intent.status is IntentStatus.SEALED


# ══════════════════════════════════════════════════════════════════════
#  Matching
# ══════════════════════════════════════════════════════════════════════


def test_an_armed_intent_is_sealed_by_the_opening_fill(sessions) -> None:
    with sessions() as session:
        make_intent(session)
        _, sealed, ambiguous = run_sync(session, "flex_trades_basic.xml")
        assert (sealed, ambiguous) == (1, 0)

        intent = session.execute(select(Intent)).scalar_one()
        assert intent.status is IntentStatus.SEALED
        # The broker's fill time, not the server clock.
        assert intent.sealed_at.replace(tzinfo=UTC) == FILL_TIME
        assert intent.trade_id is not None


def test_a_fill_that_predates_the_intent_never_seals_it(sessions) -> None:
    """The rule the whole design rests on.

    Without it, an intent written after the fact attaches itself to a
    trade that already happened, and every claim the application makes
    becomes decoration.
    """
    with sessions() as session:
        make_intent(session, created_at=FILL_TIME + timedelta(minutes=1))
        _, sealed, ambiguous = run_sync(session, "flex_trades_basic.xml")
        assert (sealed, ambiguous) == (0, 0)
        assert session.execute(select(Intent)).scalar_one().status is IntentStatus.ARMED


def test_a_fill_outside_the_window_never_seals(sessions) -> None:
    with sessions() as session:
        make_intent(session, created_at=FILL_TIME - timedelta(minutes=WINDOW + 30))
        _, sealed, _ = run_sync(session, "flex_trades_basic.xml")
        assert sealed == 0


def test_the_wrong_side_never_seals(sessions) -> None:
    with sessions() as session:
        make_intent(session, side=Direction.SHORT)
        _, sealed, _ = run_sync(session, "flex_trades_basic.xml")
        assert sealed == 0


def test_the_wrong_symbol_never_seals(sessions) -> None:
    with sessions() as session:
        make_intent(session, symbol="ZZGOLF")
        _, sealed, _ = run_sync(session, "flex_trades_basic.xml")
        assert sealed == 0


def test_a_named_contract_that_disagrees_never_seals(sessions) -> None:
    with sessions() as session:
        make_intent(session, option_right=OptionRight.PUT, strike=100)
        _, sealed, _ = run_sync(session, "flex_trades_basic.xml")
        assert sealed == 0


# ══════════════════════════════════════════════════════════════════════
#  Ambiguity: the rule most likely to be "improved" into a guess
# ══════════════════════════════════════════════════════════════════════


def test_two_indistinguishable_intents_match_neither_and_flag(sessions) -> None:
    """Two armed intents, same symbol, same side, both inside the window,
    one fill.

    The tempting answer is the closer one in time. That is a guess, and a
    wrongly matched intent reads as evidence while being false. The
    correct behaviour is to match neither and say so.
    """
    with sessions() as session:
        first = make_intent(session, created_at=FILL_TIME - timedelta(minutes=30))
        second = make_intent(session, created_at=FILL_TIME - timedelta(minutes=5))

        _, sealed, ambiguous = run_sync(session, "flex_trades_basic.xml")

        assert sealed == 0, "the matcher guessed"
        assert ambiguous == 1

        session.expire_all()
        for intent_id in (first.id, second.id):
            intent = session.get(Intent, intent_id)
            assert intent.status is IntentStatus.ARMED
            assert intent.sealed_at is None

        flagged = session.execute(
            select(Trade).where(Trade.needs_attention.is_(True))
        ).scalars().all()
        assert len(flagged) == 1
        assert flagged[0].conid == "ZZ-CONID-00000001"


def test_the_nearer_intent_does_not_win(sessions) -> None:
    """Stated separately, because 'nearest in time' is the specific
    improvement someone would reach for."""
    with sessions() as session:
        make_intent(session, created_at=FILL_TIME - timedelta(hours=3))
        make_intent(session, created_at=FILL_TIME - timedelta(seconds=30))
        _, sealed, ambiguous = run_sync(session, "flex_trades_basic.xml")
        assert (sealed, ambiguous) == (0, 1)


def test_a_more_specific_contract_does_win(sessions) -> None:
    """Ambiguity means indistinguishable, not merely several.

    An intent naming the exact contract is a better answer than one
    naming only the underlying, and preferring it is not a guess.
    """
    with sessions() as session:
        vague = make_intent(session)
        precise = make_intent(
            session,
            option_right=OptionRight.CALL,
            strike=100,
            expiry=datetime(2031, 3, 7).date(),
        )

        _, sealed, ambiguous = run_sync(session, "flex_trades_basic.xml")
        assert (sealed, ambiguous) == (1, 0)

        session.expire_all()
        assert session.get(Intent, precise.id).status is IntentStatus.SEALED
        assert session.get(Intent, vague.id).status is IntentStatus.ARMED


def test_two_equally_specific_contracts_are_ambiguous_again(sessions) -> None:
    with sessions() as session:
        for _ in range(2):
            make_intent(
                session,
                option_right=OptionRight.CALL,
                strike=100,
                expiry=datetime(2031, 3, 7).date(),
            )
        _, sealed, ambiguous = run_sync(session, "flex_trades_basic.xml")
        assert (sealed, ambiguous) == (0, 1)


def test_two_intents_on_different_symbols_are_not_ambiguous(sessions) -> None:
    """The flag must mean something. Firing on every pair would make it
    noise, and noise gets switched off."""
    with sessions() as session:
        make_intent(session, symbol="ZZALFA")
        make_intent(session, symbol="ZZBRVO")
        _, sealed, ambiguous = run_sync(session, "flex_trades_basic.xml")
        assert ambiguous == 0
        assert sealed == 2


def test_an_ambiguous_trade_can_still_be_resolved_by_hand(sessions) -> None:
    """The flag is a prompt, not a dead end."""
    with sessions() as session:
        first = make_intent(session, created_at=FILL_TIME - timedelta(minutes=30))
        make_intent(session, created_at=FILL_TIME - timedelta(minutes=5))
        run_sync(session, "flex_trades_basic.xml")

        trade = session.execute(
            select(Trade).where(Trade.needs_attention.is_(True))
        ).scalar_one()
        opening = session.execute(
            select(Execution)
            .where(Execution.trade_id == trade.id)
            .order_by(Execution.executed_at)
        ).scalars().first()

        from ad_journal.db.seal import seal_intent

        assert seal_intent(
            session,
            first.id,
            execution_id=opening.id,
            sealed_at=opening.executed_at,
            playbook_name=None,
            trade_id=trade.id,
        )
        trade.needs_attention = False
        session.commit()

        assert session.get(Intent, first.id).status is IntentStatus.SEALED


# ══════════════════════════════════════════════════════════════════════
#  Expiry of intents that were never taken
# ══════════════════════════════════════════════════════════════════════


def test_an_intent_that_never_filled_expires_and_stays_editable(sessions) -> None:
    with sessions() as session:
        intent = make_intent(session, created_at=FILL_TIME - timedelta(days=2))
        expired = expire_stale_intents(
            session, window_minutes=WINDOW, now=FILL_TIME
        )
        session.commit()
        assert expired == 1

        stored = session.get(Intent, intent.id)
        assert stored.status is IntentStatus.EXPIRED
        assert stored.sealed_at is None

        # Never sealed, so still editable.
        stored.thesis = "Revised, which is allowed because it never filled"
        session.commit()


def test_expiry_leaves_a_recent_intent_alone(sessions) -> None:
    with sessions() as session:
        make_intent(session, created_at=FILL_TIME - timedelta(minutes=10))
        assert expire_stale_intents(session, window_minutes=WINDOW, now=FILL_TIME) == 0


def test_a_cancellation_voids_only_the_named_execution(sessions) -> None:
    """Cancelling by order id would void innocent partial fills.

    One order can fill in several parts. The amended statement withdraws
    exactly one of them; the other was never withdrawn and must survive.
    An earlier version voided by order id, which silently changed the
    trade's average entry price and left the position looking unclosed.
    """
    with sessions() as session:
        run_sync(session, "flex_trades_basic.xml")
        run_sync(session, "flex_trades_amended.xml")

        rows = {
            e.exec_id: e.is_void
            for e in session.execute(select(Execution)).scalars()
        }

        # Withdrawn by the broker.
        assert rows["EXEC-ZZ-0000000001"] is True
        # The other partial fill on the same order. Never withdrawn.
        assert rows["EXEC-ZZ-0000000002"] is False
        # The correction, and the unrelated fills.
        assert rows["EXEC-ZZ-0000000005"] is False
        assert rows["EXEC-ZZ-0000000003"] is False
        assert rows["EXEC-ZZ-0000000004"] is False


def test_the_corrected_position_still_closes(sessions) -> None:
    """The consequence of the bug above, stated as a property.

    Voiding a fill that was not cancelled leaves the position unbalanced,
    and the trade reads as still open long after it was closed.
    """
    with sessions() as session:
        run_sync(session, "flex_trades_basic.xml")
        run_sync(session, "flex_trades_amended.xml")

        trade = session.execute(
            select(Trade).where(Trade.conid == "ZZ-CONID-00000001")
        ).scalar_one()
        assert trade.is_open is False
        assert trade.closed_at is not None
        assert float(trade.quantity_opened) == 5


def test_a_voided_execution_is_kept_not_deleted(sessions) -> None:
    """What the broker said at the time stays recoverable."""
    with sessions() as session:
        run_sync(session, "flex_trades_basic.xml")
        run_sync(session, "flex_trades_amended.xml")
        voided = session.execute(
            select(Execution).where(Execution.exec_id == "EXEC-ZZ-0000000001")
        ).scalar_one()
        assert voided.is_void is True
        assert float(voided.price) == 2.0


def test_a_non_finite_number_is_read_as_missing() -> None:
    """`float("nan")` succeeds and is not a price.

    One such value propagates through every aggregate that touches it --
    `nan` compares false against everything, so a sum containing one is
    permanently `nan` -- and `json.dumps` emits a bare `NaN`, which is
    not JSON and stops the interface parsing the response at all.
    """
    from ad_journal.flex.parser import _decimal

    for hostile in ("nan", "NaN", "inf", "-inf", "Infinity", "-Infinity"):
        assert _decimal(hostile) is None, hostile

    # The negative control: ordinary numbers still parse.
    assert _decimal("2.50") == 2.5
    assert _decimal("-600.00") == -600.0
    assert _decimal("0") == 0.0
    assert _decimal(None) is None
    assert _decimal("") is None
    assert _decimal("not a number") is None


def test_a_statement_carrying_nan_parses_without_poisoning_a_price() -> None:
    """End to end, through the real parser."""
    import json

    from ad_journal.flex.parser import parse_executions

    document = (
        '<?xml version="1.0"?>'
        '<FlexQueryResponse queryName="q" type="AF"><FlexStatements count="1">'
        '<FlexStatement accountId="ZZ-TEST-ACCOUNT-1"><Trades>'
        '<Trade accountId="ZZ-TEST-ACCOUNT-1" symbol="ZZALFA" conid="ZZ-CONID-1" '
        'assetCategory="STK" quantity="1" tradePrice="NaN" buySell="BUY" '
        'execID="ZZ-EXEC-NAN" dateTime="20310304;143000" currency="USD" '
        'ibCommission="0.00" multiplier="1"/>'
        '</Trades></FlexStatement></FlexStatements></FlexQueryResponse>'
    )
    executions, _ = parse_executions(document, ZONE, EXPIRES)
    for execution in executions:
        assert execution.price is None or execution.price == execution.price
    # And whatever came back is serialisable, which a NaN would not be.
    json.dumps([e.price for e in executions])
