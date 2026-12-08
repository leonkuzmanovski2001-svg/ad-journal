"""The P&L calendar: one month, Monday-first weeks, totals beside them.

What the calendar has to get right is arithmetic a person checks by eye
-- a week's total against the days next to it, the month's against the
weeks -- and which day a trade is drawn on. Both are tested here. The
drawing itself, the five themes and the narrow layout are not: no
browser runs in this suite (see the verification table in the README).
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

import pytest

from ad_journal.services import stats
from dialects import every_dialect_async  # noqa: F401 -- a fixture
from test_ranges import AUCKLAND, NEW_YORK, bounds, journal_on, local, make_trade, resolved


def cells(body: dict) -> dict[str, dict]:
    """Every drawn day by its date."""
    return {d["day"]: d for week in body["weeks"] for d in week["days"]}


def calendar(client, month: str | None, **range_params) -> dict:
    params = {"month": month, **range_params} if month else range_params
    response = client.get("/api/stats/calendar", params=params)
    assert response.status_code == 200, response.text
    return response.json()


# A month with a bit of everything: several trades on one day, a loss, a
# day that nets exactly zero, a first and a last day of the month, and a
# week that begins in the month before. 1 October 2026 is a Thursday.
OCTOBER = [
    (datetime(2026, 10, 1, 15, 0, tzinfo=UTC), 120.0),
    (datetime(2026, 10, 1, 16, 0, tzinfo=UTC), -45.5),
    (datetime(2026, 10, 2, 15, 0, tzinfo=UTC), 310.25),
    (datetime(2026, 10, 6, 15, 0, tzinfo=UTC), -800.0),
    (datetime(2026, 10, 7, 14, 0, tzinfo=UTC), 75.0),
    (datetime(2026, 10, 7, 15, 0, tzinfo=UTC), -75.0),
    (datetime(2026, 10, 14, 15, 0, tzinfo=UTC), 1234.56),
    (datetime(2026, 10, 22, 15, 0, tzinfo=UTC), -12.34),
    (datetime(2026, 10, 30, 15, 0, tzinfo=UTC), 99.99),
    # Either side of the month, so a week shared with September or
    # November has something to wrongly include.
    (datetime(2026, 9, 30, 15, 0, tzinfo=UTC), 5000.0),
    (datetime(2026, 11, 1, 15, 0, tzinfo=UTC), -5000.0),
]


def october_rows() -> list:
    return sum((make_trade(at, net=net, planned=False) for at, net in OCTOBER), [])


def test_week_and_month_totals_are_the_sum_of_their_days(every_dialect_async) -> None:
    with journal_on(every_dialect_async, october_rows()) as client:
        body = calendar(client, "2026-10")

        for week in body["weeks"]:
            figures = [d for d in week["days"] if d["net_pnl"] is not None]
            assert week["net_pnl"] == pytest.approx(sum(d["net_pnl"] for d in figures))
            assert week["trade_count"] == sum(d["trade_count"] for d in figures)

        assert body["net_pnl"] == pytest.approx(sum(w["net_pnl"] for w in body["weeks"]))
        assert body["trade_count"] == sum(w["trade_count"] for w in body["weeks"])

        # And the month agrees with the rest of the application about
        # what October made -- not with the arithmetic above alone,
        # which a calendar that dropped a day would also satisfy.
        october = bounds(resolved(client, preset="custom", start="2026-10-01", end="2026-10-31"))
        summary = client.get("/api/stats/summary", params=october).json()
        assert (body["trade_count"], body["net_pnl"]) == (9, pytest.approx(summary["net"]))
        assert summary["count"] == 9

        # The neighbouring months' trades sit in weeks drawn here and are
        # in neither total.
        drawn = cells(body)
        assert drawn["2026-09-30"]["net_pnl"] is None
        assert drawn["2026-09-30"]["in_month"] is False
        assert drawn["2026-11-01"]["net_pnl"] is None


def test_the_weeks_are_monday_first_and_cover_the_month(every_dialect_async) -> None:
    with journal_on(every_dialect_async, []) as client:
        body = calendar(client, "2026-10")
    starts = [week["start"] for week in body["weeks"]]
    assert starts == ["2026-09-28", "2026-10-05", "2026-10-12", "2026-10-19", "2026-10-26"]
    for week in body["weeks"]:
        assert len(week["days"]) == 7
        assert date.fromisoformat(week["days"][0]["day"]).weekday() == 0
    in_month = [d["day"] for d in cells(body).values() if d["in_month"]]
    assert in_month[0] == "2026-10-01" and in_month[-1] == "2026-10-31"
    assert len(in_month) == 31


def test_a_day_without_trades_is_blank_and_a_break_even_day_is_zero(
    every_dialect_async,
) -> None:
    with journal_on(every_dialect_async, october_rows()) as client:
        drawn = cells(calendar(client, "2026-10"))
    # 7 October: +75 and -75.
    assert drawn["2026-10-07"]["net_pnl"] == 0
    assert drawn["2026-10-07"]["net_pnl"] is not None
    assert drawn["2026-10-07"]["trade_count"] == 2
    # 8 October: nothing closed.
    assert drawn["2026-10-08"]["net_pnl"] is None
    assert drawn["2026-10-08"]["trade_count"] == 0


@pytest.mark.parametrize("zone", [NEW_YORK, AUCKLAND], ids=str)
def test_a_trade_at_2359_local_lands_on_its_own_day(every_dialect_async, zone) -> None:
    """23:59 on Wednesday is Wednesday; 00:00 on Thursday is Thursday.

    In New York 23:59 is already the next day in UTC; in Auckland
    midnight is still the day before. Grouping by the UTC date misplaces
    one trade in each zone.
    """
    late = local(zone, 2026, 10, 14, 23, 59)
    midnight = local(zone, 2026, 10, 15, 0, 0)
    assert late.date() != date(2026, 10, 14) or midnight.date() != date(2026, 10, 15)

    rows = make_trade(late, net=10, planned=False) + make_trade(
        midnight, net=400, planned=False
    )
    with journal_on(every_dialect_async, rows, zone=str(zone)) as client:
        drawn = cells(calendar(client, "2026-10"))
    assert (drawn["2026-10-14"]["net_pnl"], drawn["2026-10-14"]["trade_count"]) == (10, 1)
    assert (drawn["2026-10-15"]["net_pnl"], drawn["2026-10-15"]["trade_count"]) == (400, 1)
    assert drawn["2026-10-13"]["net_pnl"] is None
    assert drawn["2026-10-16"]["net_pnl"] is None


def test_the_last_day_of_a_month_stays_in_that_month(every_dialect_async) -> None:
    """23:59 on 30 September in New York is October in UTC, not on the calendar."""
    rows = make_trade(local(NEW_YORK, 2026, 9, 30, 23, 59), net=10, planned=False)
    with journal_on(every_dialect_async, rows, zone="America/New_York") as client:
        september = calendar(client, "2026-09")
        october = calendar(client, "2026-10")
    assert cells(september)["2026-09-30"]["net_pnl"] == 10
    assert september["net_pnl"] == 10
    assert october["trade_count"] == 0


def test_a_weekend_with_trades_is_shown_rather_than_hidden(every_dialect_async) -> None:
    """Friday's session in New York is Saturday in Auckland.

    Hiding weekends would then hide money every total includes.
    """
    friday_close = local(NEW_YORK, 2026, 10, 16, 15, 30)
    rows = make_trade(friday_close, net=250, planned=False)
    with journal_on(every_dialect_async, rows, zone="Pacific/Auckland") as client:
        body = calendar(client, "2026-10")
        assert cells(body)["2026-10-17"]["net_pnl"] == 250  # a Saturday
        assert body["show_weekends"] is True
        # And the Saturday is in its week's total, as it is in the month's.
        week = next(w for w in body["weeks"] if w["start"] == "2026-10-12")
        assert (week["net_pnl"], week["trade_count"]) == (250, 1)
        assert (body["net_pnl"], body["trade_count"]) == (250, 1)
    # The control: the same trade read in New York is a Friday, and the
    # weekends stay hidden.
    rows = make_trade(friday_close, net=250, planned=False)
    with journal_on(every_dialect_async, rows, zone="America/New_York") as client:
        body = calendar(client, "2026-10")
        assert cells(body)["2026-10-16"]["net_pnl"] == 250
        assert body["show_weekends"] is False


def test_days_outside_the_range_carry_no_figures(every_dialect_async) -> None:
    """Week of 5 October selected: the month is drawn, only that week counts."""
    with journal_on(every_dialect_async, october_rows()) as client:
        week = bounds(resolved(client, preset="custom", start="2026-10-05", end="2026-10-11"))
        body = calendar(client, "2026-10", **week)
    drawn = cells(body)
    assert drawn["2026-10-02"]["in_range"] is False
    assert drawn["2026-10-02"]["net_pnl"] is None
    assert drawn["2026-10-06"]["in_range"] is True
    assert (body["trade_count"], body["net_pnl"]) == (3, -800)


def test_the_service_applies_the_range_on_its_own() -> None:
    """Without the endpoint's query in front of it, so the check is the service's."""
    trades = [
        make_trade(at, net=net, planned=False)[0]
        for at, net in OCTOBER
    ]
    body = stats.month_calendar(
        trades, ZoneInfo("UTC"), date(2026, 10, 1), date(2026, 10, 5), date(2026, 10, 11)
    )
    assert (body["trade_count"], body["net_pnl"]) == (3, -800)
    unbounded = stats.month_calendar(trades, ZoneInfo("UTC"), date(2026, 10, 1), None, None)
    assert unbounded["trade_count"] == 9


@pytest.mark.parametrize(
    "month",
    ["2026-13", "2026-00", "26-10", "2026-1", "2026-10-01", "October", "", "0000-01", "9999-12"],
)
def test_a_malformed_month_is_refused(every_dialect_async, month) -> None:
    with journal_on(every_dialect_async, []) as client:
        response = client.get("/api/stats/calendar", params={"month": month})
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "invalid_month"


@pytest.mark.parametrize("month", ["0001-01", "9998-12"])
def test_the_first_and_last_answerable_months_are_answered(every_dialect_async, month) -> None:
    """The control for the two refused at the edges of the calendar."""
    with journal_on(every_dialect_async, []) as client:
        body = calendar(client, month)
    assert body["trade_count"] == 0


# ══════════════════════════════════════════════════════════════════════
#  The calendar follows the range: a week for a Day or a Week, every
#  month for anything longer
# ══════════════════════════════════════════════════════════════════════


def test_a_week_across_two_months_is_one_block(every_dialect_async) -> None:
    """28 September to 4 October 2026: one week, both months' days in it."""
    with journal_on(every_dialect_async, october_rows()) as client:
        body = calendar(client, None, week="2026-10-01")
    assert body["kind"] == "week"
    assert (body["start"], body["end"]) == ("2026-09-28", "2026-10-04")
    assert len(body["weeks"]) == 1
    drawn = cells(body)
    assert all(d["in_month"] for d in drawn.values())
    # The September day carries its figure here, unlike in October's month.
    assert drawn["2026-09-30"]["net_pnl"] == 5000.0
    assert (body["trade_count"], body["net_pnl"]) == (
        4,
        pytest.approx(5000 + 120 - 45.5 + 310.25),
    )
    assert body["weeks"][0]["net_pnl"] == body["net_pnl"]


def test_a_day_range_draws_its_week_with_only_that_day_counted(every_dialect_async) -> None:
    """The same rule as a month: a day outside the range carries nothing."""
    with journal_on(every_dialect_async, october_rows()) as client:
        day = bounds(resolved(client, preset="custom", start="2026-10-02", end="2026-10-02"))
        body = calendar(client, None, week="2026-10-02", **day)
    drawn = cells(body)
    assert drawn["2026-10-02"]["in_range"] and drawn["2026-10-02"]["net_pnl"] == 310.25
    assert drawn["2026-10-01"]["in_range"] is False and drawn["2026-10-01"]["net_pnl"] is None
    assert (body["trade_count"], body["net_pnl"]) == (1, 310.25)


def test_every_month_of_a_long_range_newest_first(every_dialect_async) -> None:
    with journal_on(every_dialect_async, october_rows()) as client:
        response = client.get(
            "/api/stats/calendar/months", params={"first": "2026-08", "last": "2026-11"}
        )
        assert response.status_code == 200, response.text
        months = response.json()["months"]
        assert [m["month"] for m in months] == [
            "2026-11-01",
            "2026-10-01",
            "2026-09-01",
            "2026-08-01",
        ]
        # Each block is the month the single-month endpoint draws.
        for block in months:
            assert block == calendar(client, block["month"][:7])
        assert sum(m["trade_count"] for m in months) == 11


@pytest.mark.parametrize(
    "params,code",
    [
        ({}, "invalid_calendar"),
        ({"month": "2026-10", "week": "2026-10-01"}, "invalid_calendar"),
        ({"week": "9999-12-31"}, "invalid_week"),
    ],
)
def test_a_calendar_asks_for_exactly_one_block(every_dialect_async, params, code) -> None:
    with journal_on(every_dialect_async, []) as client:
        response = client.get("/api/stats/calendar", params=params)
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == code


@pytest.mark.parametrize(
    "first,last,code",
    [
        ("2026-11", "2026-10", "invalid_month"),
        ("2026-13", "2026-10", "invalid_month"),
        ("1900-01", "2026-10", "too_many_months"),
    ],
)
def test_a_bad_span_of_months_is_refused(every_dialect_async, first, last, code) -> None:
    with journal_on(every_dialect_async, []) as client:
        response = client.get(
            "/api/stats/calendar/months", params={"first": first, "last": last}
        )
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == code


def test_fifty_years_of_months_is_answered(every_dialect_async) -> None:
    """The control for the bound: six hundred months exactly."""
    with journal_on(every_dialect_async, []) as client:
        response = client.get(
            "/api/stats/calendar/months", params={"first": "1977-01", "last": "2026-12"}
        )
    assert response.status_code == 200, response.text
    assert len(response.json()["months"]) == 600
