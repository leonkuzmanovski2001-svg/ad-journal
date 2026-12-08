"""The global time range: what a preset means, and that every view obeys it.

Three kinds of test here.

The arithmetic, as pure functions over a chosen "today" -- which days a
preset covers, which instants those days are in `DISPLAY_TIMEZONE`, and
what happens at the edges of what a `datetime` can hold.

The boundary, through the HTTP API on both dialects. A trade at 23:59
local on the last day of a month is in that month and one at 00:00 on
the 1st is in the next, in a zone behind UTC and in one ahead of it --
chosen so that computing the boundary in UTC instead misplaces a trade
in each direction.

The reach: every endpoint that takes `since` and `until` applies them,
the list of those endpoints is complete, and they all refuse the same
bad input the same way.
"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
import sqlalchemy
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import create_async_engine
from starlette.testclient import TestClient

from ad_journal.api.guard import auditable_routes
from ad_journal.api.routes import intents as intent_route
from ad_journal.api.routes import ranges as range_route
from ad_journal.db import sanitise, triggers
from ad_journal.db.enums import (
    Direction,
    Emotion,
    Grade,
    IntentStatus,
    Mistake,
    SecurityType,
)
from ad_journal.db.models import (
    Base,
    Intent,
    JournalDay,
    MarketContext,
    Playbook,
    Review,
    ReviewMistake,
    Trade,
)
from ad_journal.errors import ApiError
from ad_journal.main import create_app
from ad_journal.services import ranges
from conftest import TEST_PASSWORD, make_settings
from dialects import every_dialect_async  # noqa: F401 -- a fixture
from hostile import HOSTILE, HOSTILE_SHORT, hostile_variants

UTC_ZONE = ZoneInfo("UTC")
NEW_YORK = ZoneInfo("America/New_York")  # behind UTC
AUCKLAND = ZoneInfo("Pacific/Auckland")  # ahead of it

# A Tuesday. Chosen so that Week, Month and Quarter start on three
# different days and none of them is today.
TUESDAY = date(2026, 10, 6)


def local(zone: ZoneInfo, *args: int) -> datetime:
    """A wall-clock moment in `zone`, as the UTC instant it is."""
    return datetime(*args, tzinfo=zone).astimezone(UTC)


# ══════════════════════════════════════════════════════════════════════
#  The arithmetic
# ══════════════════════════════════════════════════════════════════════


@pytest.mark.parametrize(
    ("preset", "today", "first"),
    [
        ("day", TUESDAY, TUESDAY),
        ("week", TUESDAY, date(2026, 10, 5)),
        ("week", date(2026, 10, 5), date(2026, 10, 5)),  # a Monday is its own start
        ("week", date(2026, 10, 11), date(2026, 10, 5)),  # a Sunday is the end
        ("month", TUESDAY, date(2026, 10, 1)),
        ("month", date(2026, 12, 31), date(2026, 12, 1)),
        ("quarter", date(2026, 2, 14), date(2026, 1, 1)),
        ("quarter", date(2026, 6, 30), date(2026, 4, 1)),
        ("quarter", date(2026, 8, 1), date(2026, 7, 1)),
        ("quarter", date(2026, 11, 20), date(2026, 10, 1)),
        ("year", TUESDAY, date(2026, 1, 1)),
    ],
)
def test_each_preset_is_its_calendar_period_to_date(preset, today, first) -> None:
    """Calendar periods to date, not trailing windows; weeks from Monday."""
    resolved = ranges.resolve(preset, UTC_ZONE, today)
    assert (resolved.start, resolved.end) == (first, today)


def test_a_month_is_not_the_last_thirty_days() -> None:
    """The decision the request named, stated as its own failure mode."""
    resolved = ranges.resolve("month", UTC_ZONE, TUESDAY)
    assert resolved.start == date(2026, 10, 1)
    assert resolved.start != TUESDAY - timedelta(days=30)


@pytest.mark.parametrize("zone", [UTC_ZONE, NEW_YORK, AUCKLAND], ids=str)
def test_presets_run_to_the_last_instant_of_today(zone) -> None:
    resolved = ranges.resolve("week", zone, TUESDAY)
    assert resolved.since.astimezone(zone) == datetime(2026, 10, 5, tzinfo=zone)
    assert resolved.until.astimezone(zone) == datetime(
        2026, 10, 6, 23, 59, 59, 999999, tzinfo=zone
    )


def test_the_last_microsecond_of_a_month_is_in_that_month() -> None:
    september = ranges.resolve(
        "custom", NEW_YORK, TUESDAY, start=date(2026, 9, 1), end=date(2026, 9, 30)
    )
    october = ranges.resolve(
        "custom", NEW_YORK, TUESDAY, start=date(2026, 10, 1), end=date(2026, 10, 31)
    )
    last = local(NEW_YORK, 2026, 9, 30, 23, 59, 59, 999999)
    first = local(NEW_YORK, 2026, 10, 1, 0, 0)

    assert september.since <= last <= september.until
    assert not (october.since <= last <= october.until)
    assert october.since <= first <= october.until
    assert not (september.since <= first <= september.until)
    # Nothing falls between them: the next range starts one microsecond on.
    assert october.since - september.until == timedelta(microseconds=1)


def test_a_custom_range_is_inclusive_at_both_ends() -> None:
    resolved = ranges.resolve(
        "custom", AUCKLAND, TUESDAY, start=date(2026, 3, 2), end=date(2026, 3, 4)
    )
    assert resolved.since.astimezone(AUCKLAND).date() == date(2026, 3, 2)
    assert resolved.until.astimezone(AUCKLAND).date() == date(2026, 3, 4)
    assert (resolved.until + timedelta(microseconds=1)).astimezone(
        AUCKLAND
    ).date() == date(2026, 3, 5)


def test_a_one_day_custom_range_is_allowed() -> None:
    resolved = ranges.resolve(
        "custom", NEW_YORK, TUESDAY, start=date(2026, 3, 4), end=date(2026, 3, 4)
    )
    assert resolved.until - resolved.since == timedelta(days=1, microseconds=-1)


# Zones that have moved their clocks at or across local midnight, where
# "the first instant of the day" is not 00:00: Santiago and Sao Paulo
# skipped midnight, Havana and Beirut repeated or skipped around it, and
# Apia skipped 30 December 2011 entirely.
AWKWARD_ZONES = [
    "UTC",
    "America/New_York",
    "Pacific/Auckland",
    "America/Santiago",
    "America/Sao_Paulo",
    "America/Havana",
    "Asia/Beirut",
    "Pacific/Apia",
    "Asia/Kolkata",
]


@pytest.mark.parametrize("name", AWKWARD_ZONES)
def test_every_instant_belongs_to_the_day_it_falls_on(name) -> None:
    """Days partition time: no instant is in two days, none is in neither.

    Checked for every day from 2008 to 2027. For each day, its first
    instant is on or after that day locally and the instant before it is
    on an earlier day. A day a zone skipped outright has an empty range
    and that is the only way the first half can be "after".
    """
    zone = ZoneInfo(name)
    tick = timedelta(microseconds=1)
    day = date(2008, 1, 1)
    previous = ranges.start_of_day(day - timedelta(days=1), zone)
    checked = 0
    while day < date(2028, 1, 1):
        first = ranges.start_of_day(day, zone)
        assert first >= previous, f"{name}: {day} starts before the day before it"
        assert (first - tick).astimezone(zone).date() < day, f"{name}: {day}"
        assert first.astimezone(zone).date() >= day, f"{name}: {day}"
        previous = first
        day += timedelta(days=1)
        checked += 1
    assert checked > 7000


def test_a_day_with_no_representable_midnight_is_refused() -> None:
    # Tokyo, not a +14:00 zone: zoneinfo reads year one at each zone's
    # local mean time, and Kiritimati's was ten and a half hours *behind*
    # UTC -- so day one there is representable and a test using it
    # proved nothing. Tokyo's was nine hours ahead.
    tokyo = ZoneInfo("Asia/Tokyo")
    assert datetime(1, 1, 1, tzinfo=tokyo).utcoffset() > timedelta(0)
    with pytest.raises(ApiError) as caught:
        ranges.resolve("custom", tokyo, TUESDAY, start=date.min, end=TUESDAY)
    assert caught.value.code == "range_out_of_bounds"

    # The last day has no next midnight in any zone.
    with pytest.raises(ApiError) as caught:
        ranges.resolve("custom", UTC_ZONE, TUESDAY, start=TUESDAY, end=date.max)
    assert caught.value.code == "range_out_of_bounds"

    # The control: day one west of UTC begins after the first instant a
    # datetime holds, so it is answered rather than refused.
    resolved = ranges.resolve("custom", NEW_YORK, TUESDAY, start=date.min, end=TUESDAY)
    assert resolved.start == date.min


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        (date(2026, 10, 1), TUESDAY, "1–6 Oct"),
        (TUESDAY, TUESDAY, "6 Oct"),
        (date(2026, 9, 28), date(2026, 10, 4), "28 Sep – 4 Oct"),
        (date(2026, 1, 1), TUESDAY, "1 Jan – 6 Oct"),
        (date(2025, 12, 29), date(2026, 1, 4), "29 Dec 2025 – 4 Jan 2026"),
        (date(2025, 10, 1), date(2025, 10, 6), "1–6 Oct 2025"),
        (date(2025, 3, 4), date(2025, 3, 4), "4 Mar 2025"),
        (None, TUESDAY, "No trades yet"),
    ],
)
def test_the_label_reads_the_resolved_days(start, end, expected) -> None:
    """The year appears when it is not this year, so "1–6 Oct" is unambiguous."""
    assert ranges.label(start, end, TUESDAY) == expected


def test_the_default_is_the_current_month() -> None:
    assert ranges.DEFAULT_PRESET == "month"


@pytest.mark.parametrize(
    ("kwargs", "code"),
    [
        ({"preset": "custom"}, "invalid_range"),
        ({"preset": "custom", "start": date(2026, 3, 4)}, "invalid_range"),
        ({"preset": "custom", "end": date(2026, 3, 4)}, "invalid_range"),
        (
            {"preset": "custom", "start": date(2026, 3, 5), "end": date(2026, 3, 4)},
            "invalid_range",
        ),
        ({"preset": "month", "start": date(2026, 3, 4)}, "invalid_range"),
        ({"preset": "week", "end": date(2026, 3, 4)}, "invalid_range"),
        ({"preset": HOSTILE}, "invalid_range_preset"),
        ({"preset": "Month"}, "invalid_range_preset"),
    ],
)
def test_what_the_resolver_will_not_guess_at(kwargs, code) -> None:
    preset = kwargs.pop("preset")
    with pytest.raises(ApiError) as caught:
        ranges.resolve(preset, UTC_ZONE, TUESDAY, **kwargs)
    assert caught.value.code == code
    assert caught.value.status_code == 422


def test_today_is_read_in_the_display_zone() -> None:
    """03:00 UTC on 1 October is still 30 September in New York."""
    instant = datetime(2026, 10, 1, 3, 0, tzinfo=UTC)
    assert ranges.today_in(NEW_YORK, instant) == date(2026, 9, 30)
    assert ranges.today_in(AUCKLAND, instant) == date(2026, 10, 1)
    assert ranges.today_in(UTC_ZONE, instant) == date(2026, 10, 1)


# ══════════════════════════════════════════════════════════════════════
#  A database on each dialect, and the application in front of it
# ══════════════════════════════════════════════════════════════════════

_serial = iter(range(1, 10_000))


def make_trade(
    closed_at: datetime | None,
    *,
    opened_at: datetime | None = None,
    net: float = 125.0,
    planned: bool = True,
) -> list:
    """One trade, and, unless `planned` is False, everything an Insights
    panel needs to count it: a playbook, an intent with an emotion and a
    signal reference, and a graded review carrying a mistake.

    Names carry hostile characters, because every input standing in for
    user data does here.
    """
    n = next(_serial)
    opened = opened_at or (closed_at - timedelta(minutes=30))
    trade = Trade(
        public_ref=f"ZZ-RNG-{n}",
        account_ref="ZZ-TEST-ACCOUNT-1",
        conid=f"ZZ-CONID-{n}",
        symbol="ZZALFA",
        sec_type=SecurityType.OPT,
        direction=Direction.LONG,
        opened_at=opened,
        closed_at=closed_at,
        quantity_opened=1,
        avg_entry_px=2,
        avg_exit_px=3 if closed_at else None,
        gross_pnl=net if closed_at else None,
        fees=0,
        net_pnl=net if closed_at else None,
        realized_r=1.5 if closed_at else None,
        is_open=closed_at is None,
    )
    if not planned:
        return [trade]
    playbook = Playbook(name=f"{HOSTILE_SHORT} {n}")
    intent = Intent(
        symbol="ZZALFA",
        side=Direction.LONG,
        sec_type=SecurityType.OPT,
        thesis=HOSTILE,
        conviction=3,
        emotion=Emotion.CALM,
        external_signal_ref=HOSTILE_SHORT,
        status=IntentStatus.ARMED,
        playbook=playbook,
        trade=trade,
    )
    review = Review(trade=trade, grade=Grade.A)
    review.mistakes = [ReviewMistake(mistake=Mistake.CHASED_ENTRY)]
    return [trade, playbook, intent, review]


async def _seed(url: str, rows: list) -> None:
    engine = create_async_engine(url, future=True)
    sanitise.install(engine)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.drop_all)
            await connection.run_sync(Base.metadata.create_all)
            for statement in triggers.create_statements(engine.dialect.name):
                await connection.execute(sqlalchemy.text(statement))
        from sqlalchemy.ext.asyncio import async_sessionmaker

        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            session.add_all(rows)
            await session.commit()
    finally:
        await engine.dispose()


@contextmanager
def journal_on(
    url: str,
    rows: list,
    *,
    zone: str = "UTC",
    today: date = TUESDAY,
    at: datetime | None = None,
    **overrides,
):
    """A signed-in client over `rows`, in `zone`, standing on `today`.

    The clock reads noon local on `today` unless `at` gives an instant.
    Any further keyword is a setting.
    """
    asyncio.run(_seed(url, rows))
    settings = make_settings(
        database_url=SecretStr(url), display_timezone=zone, **overrides
    )
    originals = (range_route.now, intent_route.now)
    moment = at or datetime.combine(today, time(12), tzinfo=ZoneInfo(zone))
    range_route.now = intent_route.now = lambda: moment
    try:
        with TestClient(create_app(settings), base_url="https://testserver") as client:
            response = client.post("/api/auth/login", json={"password": TEST_PASSWORD})
            assert response.status_code == 200, response.text
            yield client
    finally:
        range_route.now, intent_route.now = originals


def resolved(client, **params) -> dict:
    response = client.get("/api/range", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def bounds(body: dict) -> dict:
    return {k: body[k] for k in ("since", "until") if body[k] is not None}


# ══════════════════════════════════════════════════════════════════════
#  The boundary, on both dialects
# ══════════════════════════════════════════════════════════════════════


@pytest.mark.parametrize("zone", [NEW_YORK, AUCKLAND], ids=str)
def test_the_month_boundary_is_local_midnight_on_both_dialects(
    every_dialect_async, zone
) -> None:
    """23:59 on the 30th is September; 00:00 on the 1st is October.

    Both zones misplace a trade if the boundary is computed in UTC: in
    New York 23:59 on 30 September is already 1 October in UTC, and in
    Auckland 00:00 on 1 October is still 30 September there.
    """
    at_2359 = local(zone, 2026, 9, 30, 23, 59)
    last_tick = local(zone, 2026, 9, 30, 23, 59, 59, 999999)
    at_midnight = local(zone, 2026, 10, 1, 0, 0)
    # The control, stated: each zone has a trade whose UTC date is not
    # its local date, which is what makes a UTC boundary fail here.
    assert at_2359.date() != date(2026, 9, 30) or at_midnight.date() != date(2026, 10, 1)

    rows = (
        make_trade(at_2359, net=10)
        + make_trade(last_tick, net=20)
        + make_trade(at_midnight, net=400)
    )
    with journal_on(every_dialect_async, rows, zone=str(zone)) as client:
        september = resolved(client, preset="custom", start="2026-09-01", end="2026-09-30")
        summary = client.get("/api/stats/summary", params=bounds(september)).json()
        assert (summary["count"], summary["net"]) == (2, 30)

        # The default preset, on 6 October: this month, which holds only
        # the midnight trade.
        october = resolved(client)
        assert october["preset"] == "month"
        assert october["start"] == "2026-10-01"
        summary = client.get("/api/stats/summary", params=bounds(october)).json()
        assert (summary["count"], summary["net"]) == (1, 400)

        # And the day-grouping agrees with the totals about which day.
        days = client.get("/api/stats/daily", params=bounds(september)).json()
        assert [d["day"] for d in days] == ["2026-09-30"]
        days = client.get("/api/stats/daily", params=bounds(october)).json()
        assert [d["day"] for d in days] == ["2026-10-01"]


def test_all_time_on_an_empty_database_is_the_first_run_state(
    every_dialect_async,
) -> None:
    with journal_on(every_dialect_async, []) as client:
        body = resolved(client, preset="all")
        assert body["start"] is None
        assert body["since"] is None and body["until"] is None
        assert body["first_trade_day"] is None
        assert body["label"] == "No trades yet"
        for path in RANGED_ENDPOINTS:
            assert client.get(path, params=EXTRA.get(path, {})).status_code == 200, path


def test_the_default_is_this_month_even_when_this_month_is_empty(
    every_dialect_async,
) -> None:
    """No quiet fall-back to All time, which would hide the quiet month."""
    rows = make_trade(datetime(2025, 3, 4, 20, 0, tzinfo=UTC))
    with journal_on(every_dialect_async, rows) as client:
        body = resolved(client)
        assert (body["preset"], body["start"], body["end"]) == (
            "month",
            "2026-10-01",
            "2026-10-06",
        )
        assert body["label"] == "1–6 Oct"
        # Not the first-run state: there is history, just none this month.
        assert body["first_trade_day"] == "2025-03-04"
        assert client.get("/api/stats/summary", params=bounds(body)).json()["count"] == 0


def test_the_range_endpoint_reads_today_in_the_display_zone(
    every_dialect_async,
) -> None:
    """05:00 on 1 October in Auckland is 30 September in UTC.

    So "Day" there is the 1st, and a server reading its own date would
    answer with yesterday -- and Month with the wrong month entirely.
    """
    at = local(AUCKLAND, 2026, 10, 1, 5, 0)
    assert at.date() == date(2026, 9, 30)
    with journal_on(every_dialect_async, [], zone="Pacific/Auckland", at=at) as client:
        assert resolved(client, preset="day")["start"] == "2026-10-01"
        assert resolved(client, preset="month")["label"] == "1 Oct"


@pytest.mark.parametrize(
    ("zone", "sealed"),
    [("Pacific/Auckland", "local"), ("UTC", "utc")],
)
def test_an_intent_seals_the_context_of_the_local_day(
    every_dialect_async, zone, sealed
) -> None:
    """Arming at 05:00 on 1 October in Auckland snapshots 1 October's context.

    That instant is still 30 September in UTC, which is the day the
    server used to read. UTC is the control: there the two days are the
    same day, and the 30th's is the right answer.
    """
    contexts = {
        "local": f"local day {HOSTILE_SHORT}",
        "utc": f"utc day {HOSTILE_SHORT}",
    }
    rows = [
        MarketContext(context_date=date(2026, 9, 30), regime=contexts["utc"]),
        MarketContext(context_date=date(2026, 10, 1), regime=contexts["local"]),
    ]
    at = local(ZoneInfo(zone), 2026, 10, 1, 5, 0) if zone != "UTC" else datetime(
        2026, 9, 30, 16, 0, tzinfo=UTC
    )
    with journal_on(every_dialect_async, rows, zone=zone, at=at) as client:
        response = client.post(
            "/api/intents",
            json={
                "symbol": "zzalfa",
                "side": "LONG",
                "sec_type": "OPT",
                "thesis": HOSTILE,
                "conviction": 3,
                "emotion": "Calm",
            },
        )
        assert response.status_code == 201, response.text
        assert response.json()["regime"] == contexts[sealed]
        # And the day the form asks for is the same day.
        assert resolved(client)["today"] == ("2026-10-01" if sealed == "local" else "2026-09-30")


def test_all_time_starts_on_the_first_closed_trade_in_the_display_zone(
    every_dialect_async,
) -> None:
    # 02:00 UTC on 1 March is the evening of 28 February in New York.
    rows = make_trade(datetime(2026, 3, 1, 2, 0, tzinfo=UTC)) + make_trade(
        None, opened_at=datetime(2025, 1, 1, tzinfo=UTC)
    )
    with journal_on(every_dialect_async, rows, zone="America/New_York") as client:
        body = resolved(client, preset="all")
        # The open position from 2025 has no result, so it is not where
        # All time begins.
        assert body["first_trade_day"] == "2026-02-28"
        assert body["start"] == "2026-02-28"
        assert body["label"] == "28 Feb – 6 Oct"


# ══════════════════════════════════════════════════════════════════════
#  Every view obeys it
# ══════════════════════════════════════════════════════════════════════


def _count(path: str, body) -> int:
    """How many trades a response is reporting on, read per endpoint."""
    if path == "/api/stats/summary":
        return body["count"]
    if path == "/api/stats/matrix":
        return sum(cell["count"] for cell in body.values())
    if path == "/api/stats/signal-split":
        return body["from_signal_count"] + body["discretionary_count"]
    if path == "/api/trades":
        return body["total"]
    if path == "/api/stats/calendar":
        return body["trade_count"]
    if path == "/api/stats/calendar/months":
        return sum(month["trade_count"] for month in body["months"])
    if path in ("/api/stats/daily", "/api/journal"):
        return sum(row["trade_count"] for row in body)
    return sum(row["count"] for row in body)


RANGED_ENDPOINTS = [
    "/api/stats/summary",
    "/api/stats/matrix",
    "/api/stats/daily",
    "/api/stats/calendar",
    "/api/stats/calendar/months",
    "/api/stats/mistake-cost",
    "/api/stats/by-playbook",
    "/api/stats/by-emotion",
    "/api/stats/by-hour",
    "/api/stats/signal-split",
    "/api/trades",
    "/api/journal",
]


def _query_names(dependant) -> set[str]:
    """Every query parameter a route reads, through its dependencies."""
    names = {p.name for p in dependant.query_params}
    for child in dependant.dependencies:
        names |= _query_names(child)
    return names


def test_the_query_reader_sees_through_a_dependency() -> None:
    """The control: `since` is declared on a dependency, not the route."""
    app = create_app(make_settings())
    trades = next(
        r
        for r in auditable_routes(app)
        if r.path == "/api/trades" and "GET" in (r.methods or ())
    )
    assert "since" not in {p.name for p in trades.dependant.query_params}
    assert "since" in _query_names(trades.dependant)


def test_the_ranged_endpoint_list_is_complete() -> None:
    """Every route that takes `since` is tested below, and no other.

    Read from the application's own routes -- through the same walker
    the authentication audit uses, which yields FastAPI's wrappers
    rather than `APIRoute` -- so a new endpoint taking a
    range joins the list or fails here -- and one that stops taking it
    fails too, which is how the five Insights endpoints that ignored the
    range would have been found.
    """
    app = create_app(make_settings())
    taking = sorted(
        route.path
        for route in auditable_routes(app)
        if getattr(route, "dependant", None) is not None
        and "GET" in (getattr(route, "methods", None) or ())
        and {"since", "until"} <= _query_names(route.dependant)
    )
    assert taking == sorted(RANGED_ENDPOINTS)


def test_every_ranged_endpoint_applies_the_range(every_dialect_async) -> None:
    """In range, the trades are counted; out of it, they are not.

    Three trades, because the emotion panel reports nothing under three.
    A 200 alone is also what "the parameter was ignored" looks like, so
    each endpoint is read for what it counted.
    """
    day = datetime(2026, 3, 4, 15, 0, tzinfo=UTC)
    rows = sum((make_trade(day + timedelta(minutes=i)) for i in range(3)), [])
    with journal_on(every_dialect_async, rows) as client:
        march = bounds(resolved(client, preset="custom", start="2026-03-01", end="2026-03-31"))
        april = bounds(resolved(client, preset="custom", start="2026-04-01", end="2026-04-30"))
        for path in RANGED_ENDPOINTS:
            inside = client.get(path, params={**march, **EXTRA.get(path, {})})
            outside = client.get(path, params={**april, **EXTRA.get(path, {})})
            assert inside.status_code == outside.status_code == 200, path
            assert _count(path, inside.json()) == 3, path
            assert _count(path, outside.json()) == 0, path


# What an endpoint needs beyond the range to answer at all. The
# calendar is asked for the month the trades are in, so April's empty
# answer is the range's doing and not the month's.
EXTRA = {
    "/api/trades": {"limit": 200},
    "/api/journal": {"limit": 200},
    "/api/stats/calendar": {"month": "2026-03"},
    "/api/stats/calendar/months": {"first": "2026-02", "last": "2026-04"},
}


def test_an_open_position_is_placed_by_when_it_opened(every_dialect_async) -> None:
    rows = make_trade(None, opened_at=datetime(2026, 3, 4, 15, 0, tzinfo=UTC))
    with journal_on(every_dialect_async, rows) as client:
        march = bounds(resolved(client, preset="custom", start="2026-03-01", end="2026-03-31"))
        april = bounds(resolved(client, preset="custom", start="2026-04-01", end="2026-04-30"))
        assert client.get("/api/trades", params={**march, "include_open": True}).json()["total"] == 1
        assert client.get("/api/trades", params={**april, "include_open": True}).json()["total"] == 0


def test_a_journal_row_reports_its_whole_day_under_a_mid_day_bound(
    every_dialect_async,
) -> None:
    """A bound at noon selects the day; it does not halve the day's figures."""
    morning = local(NEW_YORK, 2026, 3, 4, 9, 30)
    afternoon = local(NEW_YORK, 2026, 3, 4, 15, 30)
    rows = make_trade(morning, net=100) + make_trade(afternoon, net=-40)
    with journal_on(every_dialect_async, rows, zone="America/New_York") as client:
        noon = local(NEW_YORK, 2026, 3, 4, 12, 0).isoformat()
        days = client.get("/api/journal", params={"since": noon}).json()
        assert [(d["journal_date"], d["trade_count"], d["net_pnl"]) for d in days] == [
            ("2026-03-04", 2, 60)
        ]
        # Whereas a statistic counts instants, and sees only the afternoon.
        assert client.get("/api/stats/summary", params={"since": noon}).json()["count"] == 1


def test_an_answered_day_outside_the_range_is_not_listed(every_dialect_async) -> None:
    rows = [
        JournalDay(journal_date=date(2026, 2, 27), lesson=HOSTILE[:110]),
        JournalDay(journal_date=date(2026, 3, 4), lesson=HOSTILE_SHORT),
    ]
    with journal_on(every_dialect_async, rows) as client:
        march = bounds(resolved(client, preset="custom", start="2026-03-01", end="2026-03-31"))
        days = client.get("/api/journal", params=march).json()
        assert [d["journal_date"] for d in days] == ["2026-03-04"]
        everything = client.get("/api/journal").json()
        assert [d["journal_date"] for d in everything] == ["2026-03-04", "2026-02-27"]


# ══════════════════════════════════════════════════════════════════════
#  Refusals, the same everywhere
# ══════════════════════════════════════════════════════════════════════


@pytest.mark.parametrize("path", RANGED_ENDPOINTS)
def test_an_inverted_range_is_refused_everywhere(api, path) -> None:
    response = api.get(
        path,
        params={
            "since": "2026-03-05T00:00:00+00:00",
            "until": "2026-03-04T00:00:00+00:00",
            **EXTRA.get(path, {}),
        },
    )
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "invalid_range"
    # The control: the same two bounds the right way round are answered.
    response = api.get(
        path,
        params={
            "since": "2026-03-04T00:00:00+00:00",
            "until": "2026-03-05T00:00:00+00:00",
            **EXTRA.get(path, {}),
        },
    )
    assert response.status_code == 200, response.text


@pytest.mark.parametrize("path", RANGED_ENDPOINTS)
def test_an_unrepresentable_bound_is_refused_everywhere(api, path) -> None:
    """Day one at +14:00 is before the first instant a datetime holds."""
    response = api.get(
        path, params={"since": "0001-01-01T00:00:00+14:00", **EXTRA.get(path, {})}
    )
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "range_out_of_bounds"
    # The control: day one in UTC is a bound like any other.
    control = {"since": "0001-01-01T00:00:00+00:00", **EXTRA.get(path, {})}
    assert api.get(path, params=control).status_code == 200


@pytest.mark.parametrize(("shape", "value"), hostile_variants())
def test_a_hostile_preset_is_refused_without_being_echoed(api, shape, value) -> None:
    response = api.get("/api/range", params={"preset": value})
    assert response.status_code == 422, shape
    assert response.json()["error"]["code"] == "invalid_range_preset"
    if len(value) > 3:
        assert value not in response.text, shape


@pytest.mark.parametrize(
    "params",
    [
        {"preset": "custom", "start": "2026-02-30", "end": "2026-03-04"},
        {"preset": "custom", "start": "10000-01-01", "end": "10000-01-02"},
        {"preset": "custom", "start": HOSTILE, "end": "2026-03-04"},
        {"preset": "custom", "start": "2026-03-04", "end": HOSTILE_SHORT},
        {"preset": "custom", "start": "0001-01-01", "end": "9999-12-31"},
        {"preset": "custom", "start": "2026-03-05", "end": "2026-03-04"},
        {"preset": "month", "start": "2026-03-04"},
    ],
    ids=[
        "no such day",
        "five-digit year",
        "hostile start",
        "hostile end",
        "the whole calendar",
        "inverted",
        "dates with a preset",
    ],
)
def test_a_bad_custom_range_is_a_client_error(api, params) -> None:
    response = api.get("/api/range", params=params)
    assert response.status_code == 422, response.text
    assert "error" in response.json()
    for value in params.values():
        if value not in ("custom", "month") and len(value) > 10:
            assert value not in response.text


@pytest.mark.parametrize(("shape", "value"), hostile_variants())
def test_a_hostile_bound_is_refused_without_being_echoed(api, shape, value) -> None:
    response = api.get("/api/trades", params={"since": value})
    assert response.status_code == 422, shape
    if len(value) > 3:
        assert value not in response.text, shape


def test_the_range_endpoint_requires_a_session(api) -> None:
    api.post("/api/auth/logout")
    assert api.get("/api/range").status_code == 401
