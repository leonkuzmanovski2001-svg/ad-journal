"""The statement's clock, and the rules that do not trust it.

Flex timestamps are bare wall-clock readings and the statement names no
zone. These tests pin three layers:

  * the parser reads them in FLEX_STATEMENT_TIMEZONE and converts, and
    refuses a reading that is not exactly one instant;
  * the sync checks that zone against `whenGenerated` and our own clock,
    and refuses -- ingesting nothing -- when they disagree;
  * the matcher refuses on our own clock alone, whatever the zone.

Fixture timestamps are synthetic and dated 2031; see fixtures/README.md.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import select

from ad_journal.config import ConfigurationError, validate
from ad_journal.db.enums import IntentStatus
from ad_journal.db.models import Intent
from ad_journal.flex.clock import (
    CLOCK_SKEW_MAX,
    no_fill_postdates_the_statement,
    verify_statement_clock,
)
from ad_journal.flex.client import FlexClient
from ad_journal.flex.ingest import ingest_executions, match_and_seal, rebuild_positions
from ad_journal.flex.parser import _flex_datetime, parse_executions
from ad_journal.flex.session import option_fills_inside_session, parse_session
from conftest import TEST_PASSWORD, TEST_SYNC_SECRET, make_settings
from test_ingest_and_matching import (  # noqa: F401 - `sessions` is a fixture
    ARM_TIME,
    EXPIRES,
    FILL_TIME,
    WINDOW,
    fixture_xml,
    make_intent,
    sessions,
)

NEW_YORK = ZoneInfo("America/New_York")
# flex_trades_basic.xml says whenGenerated="20310304;170000": 17:00 in
# New York before daylight time, which is 22:00 UTC.
GENERATED = datetime(2031, 3, 4, 22, 0, tzinfo=UTC)


# ══════════════════════════════════════════════════════════════════════
#  Parsing
# ══════════════════════════════════════════════════════════════════════


def test_a_statement_time_is_read_in_the_configured_zone() -> None:
    # Winter and summer, so a fixed offset cannot pass for a zone.
    assert _flex_datetime("20310304;143000", NEW_YORK) == datetime(2031, 3, 4, 19, 30, tzinfo=UTC)
    assert _flex_datetime("20310804;143000", NEW_YORK) == datetime(2031, 8, 4, 18, 30, tzinfo=UTC)
    # Not labelled: converted. The bug this replaces returned 14:30 UTC.
    assert _flex_datetime("20310304;143000", NEW_YORK).hour != 14


def test_every_parsed_fill_is_converted_not_labelled() -> None:
    parsed, _ = parse_executions(fixture_xml("flex_trades_basic.xml"), NEW_YORK, EXPIRES)
    assert parsed
    assert min(e.executed_at for e in parsed) == FILL_TIME
    assert all(e.executed_at.utcoffset() == timedelta(0) for e in parsed)


@pytest.mark.parametrize(
    "reading",
    [
        # 2031-03-09 02:30 does not exist in New York: the clocks skip it.
        "20310309;023000",
        # 2031-11-02 01:30 happens twice in New York.
        "20311102;013000",
    ],
)
def test_a_wall_clock_reading_that_is_not_one_instant_is_refused(reading: str) -> None:
    assert _flex_datetime(reading, NEW_YORK) is None


def test_the_hour_either_side_of_a_change_is_still_read() -> None:
    """The control for the test above: refusing everything near a
    change would also pass it."""
    assert _flex_datetime("20310309;013000", NEW_YORK) is not None
    assert _flex_datetime("20310309;033000", NEW_YORK) is not None


# ══════════════════════════════════════════════════════════════════════
#  The statement clock check
# ══════════════════════════════════════════════════════════════════════


# The one fresh statement observed against the live service: generated
# eight seconds after our SendRequest, received three seconds later.
REQUESTED = GENERATED - timedelta(seconds=8)
RECEIVED = GENERATED + timedelta(seconds=3)


def test_the_right_zone_passes_and_records_the_offset() -> None:
    clock = verify_statement_clock(fixture_xml("flex_trades_basic.xml"), NEW_YORK, REQUESTED, RECEIVED)
    assert clock.ok
    assert clock.offset_seconds == 8
    assert clock.generated_at == GENERATED


def test_a_cached_copy_is_refused() -> None:
    """What IBKR did: the same statement, served again an hour later.
    The zone is right; the statement predates our request."""
    hour = timedelta(hours=1)
    clock = verify_statement_clock(
        fixture_xml("flex_trades_basic.xml"), NEW_YORK, REQUESTED + hour, RECEIVED + hour
    )
    assert not clock.ok
    assert clock.offset_seconds == 8 - 3600


def test_a_zone_west_of_the_truth_is_refused() -> None:
    """The dangerous direction: every time reads later than it was."""
    clock = verify_statement_clock(
        fixture_xml("flex_trades_basic.xml"), ZoneInfo("America/Chicago"), REQUESTED, RECEIVED
    )
    assert not clock.ok
    assert clock.offset_seconds == 3600 + 8


def test_a_zone_east_of_the_truth_is_refused() -> None:
    # The exact mistake this module replaces: New York read as UTC.
    clock = verify_statement_clock(
        fixture_xml("flex_trades_basic.xml"), ZoneInfo("UTC"), REQUESTED, RECEIVED
    )
    assert not clock.ok
    assert clock.offset_seconds == 8 - 5 * 3600


def test_the_bracket_is_exactly_the_request_and_arrival_plus_skew() -> None:
    xml = fixture_xml("flex_trades_basic.xml")
    second = timedelta(seconds=1)
    # Requested as late as possible: generated exactly CLOCK_SKEW_MAX before it.
    late_request = GENERATED + CLOCK_SKEW_MAX
    assert verify_statement_clock(xml, NEW_YORK, late_request, late_request + second).ok
    assert not verify_statement_clock(xml, NEW_YORK, late_request + second, late_request + 2 * second).ok
    # Received as early as possible: generated exactly CLOCK_SKEW_MAX after it.
    early_arrival = GENERATED - CLOCK_SKEW_MAX
    assert verify_statement_clock(xml, NEW_YORK, early_arrival - second, early_arrival).ok
    assert not verify_statement_clock(xml, NEW_YORK, early_arrival - 2 * second, early_arrival - second).ok


def test_a_cached_copy_is_named_as_one() -> None:
    from ad_journal.db.enums import SyncErrorCode
    from ad_journal.flex.clock import explain_refusal, refusal_code

    hour = timedelta(hours=1)
    clock = verify_statement_clock(
        fixture_xml("flex_trades_basic.xml"), NEW_YORK, REQUESTED + hour, RECEIVED + hour
    )
    assert clock.predates_request is True
    assert refusal_code(clock, not_ready_polls=0) is SyncErrorCode.STATEMENT_CACHED
    text = explain_refusal(SyncErrorCode.STATEMENT_CACHED, clock.offset_seconds, 0)
    assert "generated 60 minutes before this request" in text
    assert "one fresh statement per query per day" in text


def test_a_fresh_statement_dated_before_the_request_is_not_called_cached() -> None:
    """Dated before the request, but IBKR made us wait for it: that is
    not a cached copy. A zone too far east looks exactly like this."""
    from ad_journal.db.enums import SyncErrorCode
    from ad_journal.flex.clock import explain_refusal, refusal_code

    clock = verify_statement_clock(
        fixture_xml("flex_trades_basic.xml"), ZoneInfo("UTC"), REQUESTED, RECEIVED
    )
    assert clock.predates_request is True
    assert refusal_code(clock, not_ready_polls=3) is SyncErrorCode.STATEMENT_CLOCK_UNVERIFIED
    assert "east of the zone" in explain_refusal(
        SyncErrorCode.STATEMENT_CLOCK_UNVERIFIED, clock.offset_seconds, 3
    )


def test_a_statement_from_the_future_is_never_called_cached() -> None:
    from ad_journal.db.enums import SyncErrorCode
    from ad_journal.flex.clock import refusal_code

    clock = verify_statement_clock(
        fixture_xml("flex_trades_basic.xml"), ZoneInfo("America/Chicago"), REQUESTED, RECEIVED
    )
    assert clock.predates_request is False
    assert refusal_code(clock, not_ready_polls=0) is SyncErrorCode.STATEMENT_CLOCK_UNVERIFIED


def test_a_statement_without_when_generated_is_refused() -> None:
    xml = fixture_xml("flex_trades_basic.xml").replace(
        'whenGenerated="20310304;170000"', ""
    )
    assert "whenGenerated" not in xml
    clock = verify_statement_clock(xml, NEW_YORK, REQUESTED, RECEIVED)
    assert not clock.ok
    assert clock.offset_seconds is None


def test_a_fill_after_the_statement_was_generated_is_refused() -> None:
    parsed, _ = parse_executions(fixture_xml("flex_trades_basic.xml"), NEW_YORK, EXPIRES)
    latest = max(e.executed_at for e in parsed)
    assert no_fill_postdates_the_statement(parsed, latest)
    assert not no_fill_postdates_the_statement(parsed, latest - timedelta(seconds=1))


# ══════════════════════════════════════════════════════════════════════
#  The matcher, on our own clock
# ══════════════════════════════════════════════════════════════════════


def _seal(session, observed_at: datetime) -> int:
    parsed, _ = parse_executions(fixture_xml("flex_trades_basic.xml"), NEW_YORK, EXPIRES)
    created, _ = ingest_executions(session, parsed)
    rebuild_positions(session, {(e.account_ref, e.conid) for e in created})
    sealed, _ = match_and_seal(
        session, created, window_minutes=WINDOW, observed_at=observed_at
    )
    session.commit()
    return sealed


def test_an_intent_written_after_the_statement_arrived_never_seals(sessions) -> None:
    """At the boundary, where only this rule can refuse: the intent, the
    fill and the arrival are the same instant, so the fill does not
    predate the intent and does not postdate the arrival."""
    with sessions() as session:
        make_intent(session, created_at=FILL_TIME)
        assert _seal(session, observed_at=FILL_TIME) == 0
        assert session.execute(select(Intent)).scalar_one().status is IntentStatus.ARMED


def test_a_fill_stamped_after_the_statement_arrived_never_seals(sessions) -> None:
    """A zone the clock check missed, in the dangerous direction: the
    fill reads later than the moment we received the statement listing
    it. The intent precedes both, so only this rule can refuse."""
    with sessions() as session:
        make_intent(session, created_at=ARM_TIME)
        observed = FILL_TIME - timedelta(minutes=5)
        assert ARM_TIME < observed < FILL_TIME
        assert _seal(session, observed_at=observed) == 0


def test_the_same_intent_seals_when_the_clocks_agree(sessions) -> None:
    """The control for both tests above."""
    with sessions() as session:
        make_intent(session, created_at=ARM_TIME)
        assert _seal(session, observed_at=GENERATED + timedelta(minutes=5)) == 1


# ══════════════════════════════════════════════════════════════════════
#  Configuration
# ══════════════════════════════════════════════════════════════════════

_FLEX = {
    "ibkr_flex_token": SecretStr("ZZTOKEN-[\"%\\n]-ü"),
    "ibkr_flex_query_id": SecretStr("ZZQUERY-1"),
}


@pytest.mark.parametrize(
    "present",
    [{"ibkr_flex_token": _FLEX["ibkr_flex_token"]}, {"ibkr_flex_query_id": _FLEX["ibkr_flex_query_id"]}, _FLEX],
    ids=["token-only", "query-only", "both"],
)
def test_flex_without_a_statement_timezone_refuses_to_start(present) -> None:
    with pytest.raises(ConfigurationError, match="FLEX_STATEMENT_TIMEZONE is not set"):
        validate(make_settings(**present))


def test_there_is_no_default_statement_timezone() -> None:
    """The default path: nothing set means nothing assumed."""
    assert make_settings().flex_statement_timezone == ""
    assert not make_settings(**_FLEX).sync_enabled


def test_an_unknown_statement_timezone_refuses_without_echoing_it() -> None:
    hostile = "Not/A[\"Zone%\\n]-ü"
    with pytest.raises(ConfigurationError) as caught:
        validate(make_settings(flex_statement_timezone=hostile, **_FLEX))
    assert "FLEX_STATEMENT_TIMEZONE is not a known IANA timezone" in str(caught.value)
    assert hostile not in str(caught.value)


def test_no_flex_configuration_needs_no_statement_timezone(settings) -> None:
    validate(settings)
    assert not settings.sync_enabled


# ══════════════════════════════════════════════════════════════════════
#  End to end: the sync refuses and ingests nothing
# ══════════════════════════════════════════════════════════════════════


def _broker(not_ready: int):
    """IBKR as observed: a fresh statement answers 1019 at least once
    before it is ready; a cached copy answers at once (not_ready=0)."""
    pending = [not_ready]

    def answer(request: httpx.Request) -> httpx.Response:
        name = request.url.path.rsplit("/", 1)[-1]
        if name == "SendRequest":
            return httpx.Response(200, text=fixture_xml("flex_send_request_success.xml"))
        if pending[0]:
            pending[0] -= 1
            return httpx.Response(200, text=fixture_xml("flex_statement_not_ready.xml"))
        return httpx.Response(200, text=fixture_xml("flex_trades_basic.xml"))

    return answer


def _sync(
    tmp_path: Path,
    zone: str,
    requested_at: datetime,
    received_at: datetime,
    not_ready: int = 1,
    **overrides,
) -> tuple[dict, list[tuple]]:
    from sqlalchemy import create_engine, text
    from starlette.testclient import TestClient

    from ad_journal.db import triggers
    from ad_journal.db.models import Base
    from ad_journal.main import create_app

    database = tmp_path / "sync.db"
    builder = create_engine(f"sqlite:///{database.as_posix()}", future=True)
    Base.metadata.create_all(builder)
    with builder.begin() as connection:
        for statement in triggers.create_statements("sqlite"):
            connection.execute(text(statement))
    builder.dispose()

    settings = make_settings(
        database_url=SecretStr(f"sqlite+aiosqlite:///{database.as_posix()}"),
        ibkr_flex_base_url="https://flex.example.invalid/svc",
        flex_statement_timezone=zone,
        **{**_FLEX, **overrides},
    )
    app = create_app(settings)
    with TestClient(app, base_url="https://testserver") as client:
        assert client.post("/api/auth/login", json={"password": TEST_PASSWORD}).status_code == 200
        app.state.flex_client = FlexClient(
            settings, transport=httpx.MockTransport(_broker(not_ready)), clock=iter([requested_at, received_at]).__next__
        )
        body = client.post("/api/sync/flex", headers={"X-Sync-Secret": TEST_SYNC_SECRET}).json()

    connection = sqlite3.connect(database, timeout=30)
    try:
        runs = connection.execute(
            "SELECT status, error_code, statement_clock_offset_seconds, executions_new, "
            "statement_cached, statement_not_ready_polls FROM sync_runs"
        ).fetchall()
        assert connection.execute("SELECT count(*) FROM executions").fetchone()[0] == body["executions_new"]
    finally:
        connection.close()
    return body, runs


def test_a_sync_in_the_wrong_zone_ingests_nothing_and_records_why(tmp_path: Path) -> None:
    body, runs = _sync(tmp_path, "UTC", REQUESTED, RECEIVED)
    assert body["status"] == "failed"
    assert body["error_code"] == "statement_clock_unverified"
    assert body["executions_new"] == 0
    assert body["statement_clock_offset_seconds"] == 8 - 5 * 3600
    assert runs == [("failed", "statement_clock_unverified", 8 - 5 * 3600, 0, 0, 1)]
    assert "east of the zone" in body["explanation"]


def test_a_sync_in_the_right_zone_ingests_and_records_the_offset(tmp_path: Path) -> None:
    body, runs = _sync(tmp_path, "America/New_York", REQUESTED, RECEIVED)
    assert body["status"] == "ok"
    assert body["executions_new"] == 4
    assert runs == [("ok", "none", 8, 4, 0, 1)]
    assert body["explanation"] is None


def test_a_sync_served_a_cached_copy_ingests_nothing(tmp_path: Path) -> None:
    hour = timedelta(hours=1)
    body, runs = _sync(
        tmp_path, "America/New_York", REQUESTED + hour, RECEIVED + hour, not_ready=0
    )
    assert body["error_code"] == "statement_cached"
    assert body["statement_cached"] is True
    assert body["statement_not_ready_polls"] == 0
    assert runs == [("failed", "statement_cached", 8 - 3600, 0, 1, 0)]
    assert "generated 60 minutes before this request" in body["explanation"]
    assert "today's fresh statement has already been used" in body["explanation"]


# ══════════════════════════════════════════════════════════════════════
#  The session check: what a cached statement cannot hide
# ══════════════════════════════════════════════════════════════════════
#
# flex_trades_basic.xml fills at 14:30, 14:30:45, 15:20 and 15:30 New
# York time on Tuesday 2031-03-04 (before daylight time).

DEFAULT_SESSION = parse_session(make_settings().flex_option_session)
DEFAULT_TOLERANCE = timedelta(minutes=make_settings().flex_option_session_tolerance_minutes)


def _fills(zone: str):
    parsed, _ = parse_executions(fixture_xml("flex_trades_basic.xml"), ZoneInfo(zone), EXPIRES)
    return parsed


def test_the_fixture_is_a_weekday_session() -> None:
    assert FILL_TIME.astimezone(NEW_YORK).weekday() == 1
    assert option_fills_inside_session(_fills("America/New_York"), DEFAULT_SESSION, DEFAULT_TOLERANCE)


def test_a_zone_west_of_the_truth_puts_fills_after_the_close() -> None:
    # Denver is two hours west: the 15:30 fill reads as 17:30 New York.
    assert not option_fills_inside_session(_fills("America/Denver"), DEFAULT_SESSION, DEFAULT_TOLERANCE)


def test_a_zone_east_of_the_truth_puts_fills_before_the_open() -> None:
    # Paris is six hours east in March: the 14:30 fill reads as 08:30.
    assert not option_fills_inside_session(_fills("Europe/Paris"), DEFAULT_SESSION, DEFAULT_TOLERANCE)


def test_a_one_hour_error_needs_a_fill_near_the_close() -> None:
    """The limit, pinned so nobody reads more into the check than it does.

    Chicago is one hour west. The last fixture fill, 15:30, reads as
    16:30: inside the default 16:15 close plus 15 minutes. Caught with
    no tolerance, missed with the default -- because this statement has
    no fill in the last 45 minutes of the session.
    """
    chicago = _fills("America/Chicago")
    assert option_fills_inside_session(chicago, DEFAULT_SESSION, DEFAULT_TOLERANCE)
    assert not option_fills_inside_session(chicago, DEFAULT_SESSION, timedelta(0))


def test_a_weekend_fill_is_refused_at_any_hour() -> None:
    saturday = [e for e in _fills("America/New_York")]
    moved = [
        type(e)(**{**e.__dict__, "executed_at": e.executed_at + timedelta(days=4)}) for e in saturday
    ]
    assert moved[0].executed_at.astimezone(NEW_YORK).weekday() == 5
    assert not option_fills_inside_session(moved, DEFAULT_SESSION, timedelta(hours=4))


def test_stock_fills_and_expirations_are_not_checked() -> None:
    fills = _fills("America/New_York")
    late = fills[0].executed_at + timedelta(hours=5)
    from ad_journal.db.enums import SecurityType

    stock = type(fills[0])(**{**fills[0].__dict__, "sec_type": SecurityType.STK, "executed_at": late})
    expiry = type(fills[0])(**{**fills[0].__dict__, "is_expiration": True, "executed_at": late})
    option = type(fills[0])(**{**fills[0].__dict__, "executed_at": late})
    assert option_fills_inside_session([stock, expiry], DEFAULT_SESSION, DEFAULT_TOLERANCE)
    assert not option_fills_inside_session([option], DEFAULT_SESSION, DEFAULT_TOLERANCE)


@pytest.mark.parametrize(
    "session",
    [
        "Not/A[\"Zone%\n]-ü 09:30-16:15",
        "America/New_York 16:15-09:30",
        "America/New_York 9:30-16:15",
        "America/New_York 09:30-25:00",
        "",
    ],
)
def test_a_malformed_session_refuses_to_start(session: str) -> None:
    with pytest.raises(ConfigurationError, match="FLEX_OPTION_SESSION is not") as caught:
        validate(make_settings(flex_option_session=session))
    if session.strip():
        assert session not in str(caught.value)


def test_a_cached_statement_in_the_wrong_zone_is_still_refused(tmp_path: Path) -> None:
    """The case the clock check cannot catch, on the default session.

    Denver is two hours west. Read in Denver, whenGenerated is 00:00
    UTC. A copy cached two hours earlier and served to a request at
    23:59:52 sits exactly inside the bracket, so the clock check passes
    it. The fills still land after the close.
    """
    requested = datetime(2031, 3, 4, 23, 59, 52, tzinfo=UTC)
    received = requested + timedelta(seconds=11)
    assert verify_statement_clock(
        fixture_xml("flex_trades_basic.xml"), ZoneInfo("America/Denver"), requested, received
    ).ok
    body, runs = _sync(tmp_path, "America/Denver", requested, received)
    assert body["error_code"] == "fill_outside_session"
    assert body["executions_new"] == 0
    assert runs == [("failed", "fill_outside_session", 8, 0, 0, 1)]


# ══════════════════════════════════════════════════════════════════════
#  A statement from an earlier request of ours: resumed, or named
# ══════════════════════════════════════════════════════════════════════
#
# Run 1 asks at 21:59 and gives up. IBKR finishes at 22:00 (the
# fixture's whenGenerated). Run 2 comes at 22:05. In the same process it
# resumes run 1's request and the statement is accepted, recorded as a
# resume. From a fresh process it sends its own request, is made to wait,
# and receives the 22:00 statement: that is run 1's, finished late, and
# is refused and named as such -- not blamed on the zone.

from contextlib import contextmanager  # noqa: E402

from ad_journal.flex.clock import EarlierRequest, explain_refusal, refusal_code  # noqa: E402

REFERENCE = "ZZ-REF-[\"%s\\]-ü-DISTINCTIVE"
RUN_1_ASKS = GENERATED - timedelta(minutes=1)
RUN_2_COMES = GENERATED + timedelta(minutes=5)
# Past ad_journal.flex.clock.RECOVERY_WINDOW of run 1's request, where a
# late statement is named rather than recovered.
RUN_2_TOO_LATE = RUN_1_ASKS + timedelta(minutes=50)


class _LateBroker:
    """Not ready until `ready`, then the 22:00 statement. A cached-copy
    broker would answer at once; this one makes every poll wait first."""

    def __init__(self) -> None:
        self.ready = False
        self.polled_since_request = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/SendRequest"):
            self.polled_since_request = 0
            text = fixture_xml("flex_send_request_success.xml").replace(
                "ZZ-REF-0000000001", REFERENCE
            )
            return httpx.Response(200, text=text)
        self.polled_since_request += 1
        if not self.ready or self.polled_since_request == 1:
            return httpx.Response(200, text=fixture_xml("flex_statement_not_ready.xml"))
        return httpx.Response(200, text=fixture_xml("flex_trades_basic.xml"))


@contextmanager
def _journal(tmp_path: Path, **overrides):
    from sqlalchemy import create_engine, text
    from starlette.testclient import TestClient

    from ad_journal.db import triggers
    from ad_journal.db.models import Base
    from ad_journal.main import create_app

    database = tmp_path / "resume.db"
    builder = create_engine(f"sqlite:///{database.as_posix()}", future=True)
    Base.metadata.create_all(builder)
    with builder.begin() as connection:
        for statement in triggers.create_statements("sqlite"):
            connection.execute(text(statement))
    builder.dispose()

    settings = make_settings(
        **{
            "database_url": SecretStr(f"sqlite+aiosqlite:///{database.as_posix()}"),
            "ibkr_flex_base_url": "https://flex.example.invalid/svc",
            "flex_statement_timezone": "America/New_York",
            "flex_backoff_max_seconds": 1,
            **_FLEX,
            **overrides,
        }
    )
    app = create_app(settings)
    with TestClient(app, base_url="https://testserver") as client:
        assert client.post("/api/auth/login", json={"password": TEST_PASSWORD}).status_code == 200
        client.database = database
        client.settings = settings
        client.app_ref = app
        yield client


def _flex(settings, broker, now) -> FlexClient:
    return FlexClient(settings, transport=httpx.MockTransport(broker), clock=lambda: now[0])


def _post_sync(client) -> dict:
    return client.post("/api/sync/flex", headers={"X-Sync-Secret": TEST_SYNC_SECRET}).json()


def _runs(database: Path) -> list[tuple]:
    connection = sqlite3.connect(database, timeout=30)
    try:
        return connection.execute(
            "SELECT id, status, error_code, requested_at, resumed_from_run_id, executions_new "
            "FROM sync_runs ORDER BY id"
        ).fetchall()
    finally:
        connection.close()


def test_a_timed_out_sync_is_resumed_and_recorded_as_a_resume(tmp_path: Path) -> None:
    broker, now = _LateBroker(), [RUN_1_ASKS]
    with _journal(tmp_path) as client:
        client.app_ref.state.flex_client = _flex(client.settings, broker, now)
        first = _post_sync(client)
        assert first["error_code"] == "timeout"

        broker.ready = True
        now[0] = RUN_2_COMES
        second = _post_sync(client)

    assert second["status"] == "ok"
    assert second["executions_new"] == 4
    runs = _runs(client.database)
    assert [r[0] for r in runs] == [1, 2]
    # Both rows carry run 1's request time; only run 2 is a resume, of run 1.
    assert runs[0][3] == runs[1][3]
    assert runs[0][3].startswith("2031-03-04 21:59")
    assert runs[1][4] == 1
    assert runs[0][4] is None


def test_a_late_statement_from_an_earlier_run_is_named_as_that_runs(tmp_path: Path) -> None:
    """The case once explained as a zone set east -- here past the
    recovery window, so it is refused and named rather than recovered."""
    broker, now = _LateBroker(), [RUN_1_ASKS]
    with _journal(tmp_path) as client:
        client.app_ref.state.flex_client = _flex(client.settings, broker, now)
        assert _post_sync(client)["error_code"] == "timeout"

        # A restart: a new client remembers nothing, so run 2 sends its own.
        broker.ready = True
        now[0] = RUN_2_TOO_LATE
        client.app_ref.state.flex_client = _flex(client.settings, broker, now)
        second = _post_sync(client)

    assert second["error_code"] == "statement_from_earlier_request"
    assert "sync run 1's request at 21:59 UTC" in second["explanation"]
    assert "east" not in second["explanation"]
    assert second["executions_new"] == 0

    # And the unit underneath it: without a recorded request it would fit,
    # the same statement is left unexplained -- not blamed on the zone.
    clock = verify_statement_clock(
        fixture_xml("flex_trades_basic.xml"), NEW_YORK, RUN_2_COMES, RUN_2_COMES
    )
    earlier = EarlierRequest(run_id=1, requested_at=RUN_1_ASKS)
    from ad_journal.db.enums import SyncErrorCode

    assert refusal_code(clock, 3, earlier) is SyncErrorCode.STATEMENT_FROM_EARLIER_REQUEST
    assert refusal_code(clock, 3, None) is SyncErrorCode.STATEMENT_CLOCK_UNVERIFIED
    unexplained = explain_refusal(SyncErrorCode.STATEMENT_CLOCK_UNVERIFIED, clock.offset_seconds, 3)
    assert "The cause is not known" in unexplained
    assert "probably" not in unexplained


def test_the_reference_code_reaches_no_response_log_or_database(tmp_path: Path, caplog) -> None:
    import logging

    broker, now = _LateBroker(), [RUN_1_ASKS]
    with caplog.at_level(logging.DEBUG), _journal(tmp_path) as client:
        client.app_ref.state.flex_client = _flex(client.settings, broker, now)
        first = client.post("/api/sync/flex", headers={"X-Sync-Secret": TEST_SYNC_SECRET})
        broker.ready = True
        now[0] = RUN_2_COMES
        second = client.post("/api/sync/flex", headers={"X-Sync-Secret": TEST_SYNC_SECRET})
        status = client.get("/api/sync/status")
        database = client.database
    assert second.json()["status"] == "ok"

    texts = [first.text, second.text, status.text]
    texts.append("\n".join(record.getMessage() for record in caplog.records))
    for text in texts:
        assert REFERENCE not in text
        assert "ZZ-REF" not in text
    stored = b"".join(path.read_bytes() for path in database.parent.glob("resume.db*"))
    assert REFERENCE.encode("utf-8") not in stored
    assert b"ZZ-REF" not in stored
