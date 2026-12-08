"""Every panel that counts trades opens exactly the trades it counted.

The Desk and Insights panels are aggregates; clicking a quadrant, a bar
or a row opens the Trades list with a filter. A filter written apart
from the aggregate it stands behind is a second definition of the same
set, and the two drift: a quadrant that counts break-even as a loss in
one place and a win in the other, an hour read in UTC by the list and
in the display zone by the histogram. Here each panel's own counts are
compared with what its filter lists, inside a range, over trades built
to separate every one of those readings.

And the list is grouped by day, with each day's header and the overview
above it computed over the whole filtered set -- not over the page the
list happens to have loaded.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from ad_journal.db.enums import Emotion, Grade, Mistake
from ad_journal.db.models import Playbook, ReviewMistake
from dialects import every_dialect_async  # noqa: F401 -- a fixture
from hostile import HOSTILE_SHORT
from test_ranges import NEW_YORK, bounds, journal_on, local, make_trade, resolved

ZONE = "America/New_York"

# Nets that no two subsets share a sum of by accident, so equal totals
# are evidence of equal sets and not of a coincidence.
NETS = [101.0, -203.0, 0.0, 409.0, -811.0, 1621.0, -3243.0, 6491.0, 12983.0, -25969.0]


def varied_rows() -> list:
    """Ten trades in March 2026, and two outside it.

    Across them: every quadrant, a break-even trade with a grade (which
    the matrix files as a loss), trades with no intent and no review,
    two playbooks, three emotions with one of them on three trades, the
    signal feed and not, several mistakes, and opening hours that are a
    different hour -- and for one trade a different day -- in New York
    than in UTC.
    """
    breakout = Playbook(name=f"{HOSTILE_SHORT} breakout")
    fade = Playbook(name=f"{HOSTILE_SHORT} fade")
    plan = [
        # (local open hour, net, grade, emotion, signal, mistakes, playbook)
        (9, NETS[0], Grade.A, Emotion.CALM, True, [], breakout),
        (9, NETS[1], Grade.B, Emotion.CALM, False, [Mistake.EXITED_EARLY], breakout),
        (10, NETS[2], Grade.A, Emotion.FOMO, True, [], fade),  # break-even: "accept"
        (10, NETS[3], Grade.D, Emotion.FOMO, False, [Mistake.FOMO], fade),
        (11, NETS[4], Grade.F, Emotion.CALM, True, [Mistake.FOMO, Mistake.MOVED_STOP], breakout),
        (15, NETS[5], Grade.C, Emotion.ANXIOUS, False, [Mistake.OVERSIZED], fade),
        (15, NETS[6], None, Emotion.CALM, True, [], breakout),  # intent, no review
        # 20:30 in New York is past midnight UTC: the next day there.
        (20, NETS[7], Grade.A, Emotion.ANXIOUS, False, [], fade),
        (12, NETS[8], None, None, None, [], None),  # no intent, no review
        (13, NETS[9], Grade.D, None, None, [Mistake.CHASED_ENTRY], None),  # review, no intent
    ]
    rows: list = [breakout, fade]
    for i, (hour, net, grade, emotion, signal, mistakes, playbook) in enumerate(plan):
        opened = local(NEW_YORK, 2026, 3, 2 + i, hour, 30)
        made = make_trade(opened + timedelta(minutes=20), opened_at=opened, net=net)
        trade, generated, intent, review = made
        rows.append(trade)
        if emotion is not None:
            intent.emotion = emotion
            intent.external_signal_ref = HOSTILE_SHORT if signal else None
            intent.playbook = playbook
            rows.append(intent)
        else:
            intent.trade = None
        if grade is not None:
            review.grade = grade
            review.mistakes = [ReviewMistake(mistake=m) for m in mistakes]
            rows.append(review)
        else:
            review.trade = None
        if emotion is None:
            trade.realized_r = None
    # Outside the range, either side, carrying every attribute above.
    for when in (datetime(2026, 2, 27, 15, 0, tzinfo=UTC), datetime(2026, 4, 1, 15, 0, tzinfo=UTC)):
        trade, generated, intent, review = make_trade(when, net=777.0)
        intent.playbook = breakout
        review.grade = Grade.F
        review.mistakes = [ReviewMistake(mistake=Mistake.FOMO)]
        rows += [trade, intent, review]
    return rows


def listed(client, march: dict, **filters) -> tuple[int, float]:
    response = client.get("/api/trades", params={**march, "limit": 200, **filters})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total"] == len(body["items"])
    return body["total"], body["aggregate"]["net_pnl"]


def test_each_panel_opens_exactly_the_trades_it_counted(every_dialect_async) -> None:
    with journal_on(every_dialect_async, varied_rows(), zone=ZONE) as client:
        march = bounds(resolved(client, preset="custom", start="2026-03-01", end="2026-03-31"))
        get = lambda path: client.get(path, params=march).json()  # noqa: E731
        opened = 0

        # Process against outcome, on the Desk and in Insights.
        matrix = get("/api/stats/matrix")
        assert all(cell["count"] for cell in matrix.values()), matrix  # each quadrant used
        for key, cell in matrix.items():
            assert listed(client, march, quadrant=key) == (
                cell["count"], pytest.approx(cell["net_pnl"])
            ), key
            opened += 1

        # Each playbook.
        playbooks = get("/api/stats/by-playbook")
        assert len([r for r in playbooks if r["count"]]) == 2
        for row in playbooks:
            assert listed(client, march, playbook_id=row["playbook_id"])[0] == row["count"]
            opened += 1

        # Each hour, read in the display zone.
        hours = get("/api/stats/by-hour")
        assert {row["hour"] for row in hours} == {9, 10, 11, 12, 13, 15, 20}
        for row in hours:
            assert listed(client, march, hour=row["hour"]) == (
                row["count"], pytest.approx(row["net_pnl"])
            ), row["hour"]
            opened += 1

        # Each emotion shown (three trades or more).
        emotions = get("/api/stats/by-emotion")
        assert [row["emotion"] for row in emotions] == ["Calm"]
        for row in emotions:
            assert listed(client, march, emotion=row["emotion"])[0] == row["count"]
            opened += 1

        # Signal against discretionary.
        split = get("/api/stats/signal-split")
        assert listed(client, march, source="signal") == (
            split["from_signal_count"], pytest.approx(split["from_signal_net"])
        )
        assert listed(client, march, source="discretionary") == (
            split["discretionary_count"], pytest.approx(split["discretionary_net"])
        )
        opened += 2

        # Each mistake in the cost panel.
        costs = get("/api/stats/mistake-cost")
        assert len(costs) == 5
        for row in costs:
            assert listed(client, march, mistake=row["mistake"]) == (
                row["count"], pytest.approx(row["net_pnl"])
            ), row["mistake"]
            opened += 1

        assert opened == 4 + 2 + 7 + 1 + 2 + 5


def test_a_bad_panel_filter_is_refused(every_dialect_async) -> None:
    with journal_on(every_dialect_async, []) as client:
        for params, code in [
            ({"quadrant": "lost"}, "invalid_quadrant"),
            ({"source": "feed"}, "invalid_source"),
        ]:
            response = client.get("/api/trades", params=params)
            assert response.status_code == 422, params
            assert response.json()["error"]["code"] == code
        assert client.get("/api/trades", params={"hour": 24}).status_code == 422
        assert client.get("/api/trades", params={"emotion": "Sleepy"}).status_code == 422


def test_the_day_headers_are_the_sums_of_their_trades(every_dialect_async) -> None:
    rows = sum(
        (
            make_trade(local(NEW_YORK, 2026, 3, 4, 10, 0), net=300.0),
            make_trade(local(NEW_YORK, 2026, 3, 4, 14, 0), net=-100.0),
            make_trade(local(NEW_YORK, 2026, 3, 4, 23, 59), net=-50.0),  # still the 4th
            make_trade(local(NEW_YORK, 2026, 3, 5, 0, 0), net=40.0),  # the 5th
            make_trade(local(NEW_YORK, 2026, 3, 9, 11, 0), net=-500.0, planned=False),
        ),
        [],
    )
    rows[-1].realized_r = None  # no intent, so no stop and no R
    with journal_on(every_dialect_async, rows, zone=ZONE) as client:
        march = bounds(resolved(client, preset="custom", start="2026-03-01", end="2026-03-31"))
        body = client.get("/api/trades", params={**march, "limit": 200}).json()

    by_day: dict[str, list[dict]] = {}
    for trade in body["items"]:
        by_day.setdefault(trade["day"], []).append(trade)
    assert list(by_day) == ["2026-03-09", "2026-03-05", "2026-03-04"]  # newest first
    assert [d["day"] for d in body["days"]] == list(by_day)

    for header in body["days"]:
        trades = by_day[header["day"]]
        assert header["trade_count"] == len(trades)
        assert header["net_pnl"] == pytest.approx(sum(t["net_pnl"] for t in trades))
        wins = sum(1 for t in trades if t["net_pnl"] > 0)
        assert header["win_rate"] == pytest.approx(wins / len(trades))
        rs = [t["realized_r"] for t in trades if t["realized_r"] is not None]
        assert header["r_count"] == len(rs)
        assert header["r_total"] == (pytest.approx(sum(rs)) if rs else None)

    fourth = next(d for d in body["days"] if d["day"] == "2026-03-04")
    assert (fourth["trade_count"], fourth["net_pnl"]) == (3, 150.0)
    ninth = next(d for d in body["days"] if d["day"] == "2026-03-09")
    assert (ninth["r_total"], ninth["r_count"]) == (None, 0)  # no intent, no R

    overview = body["overview"]
    assert overview["days"] == 3
    assert overview["best"] == {"day": "2026-03-04", "net_pnl": 150.0}
    assert overview["worst"] == {"day": "2026-03-09", "net_pnl": -500.0}
    assert overview["average"] == round((150 + 40 - 500) / 3, 2)  # cents, like every figure
    assert (overview["green"], overview["red"], overview["flat"]) == (2, 1, 0)


def test_the_headers_and_overview_cover_the_whole_filter_not_the_page(
    every_dialect_async,
) -> None:
    """A page of two still reports the day the third trade is on."""
    rows = sum(
        (make_trade(local(NEW_YORK, 2026, 3, 4, 10 + i, 0), net=100.0) for i in range(3)),
        [],
    )
    rows += make_trade(local(NEW_YORK, 2026, 3, 3, 10, 0), net=-60.0)
    with journal_on(every_dialect_async, rows, zone=ZONE) as client:
        march = bounds(resolved(client, preset="custom", start="2026-03-01", end="2026-03-31"))
        page = client.get("/api/trades", params={**march, "limit": 2}).json()
    assert len(page["items"]) == 2
    assert [(d["day"], d["trade_count"]) for d in page["days"]] == [
        ("2026-03-04", 3),
        ("2026-03-03", 1),
    ]
    assert page["overview"]["days"] == 2
    assert page["overview"]["red"] == 1


def test_a_zero_day_is_flat_and_an_empty_list_has_no_best_day(every_dialect_async) -> None:
    rows = make_trade(local(NEW_YORK, 2026, 3, 4, 10, 0), net=75.0) + make_trade(
        local(NEW_YORK, 2026, 3, 4, 11, 0), net=-75.0
    )
    with journal_on(every_dialect_async, rows, zone=ZONE) as client:
        march = bounds(resolved(client, preset="custom", start="2026-03-01", end="2026-03-31"))
        april = bounds(resolved(client, preset="custom", start="2026-04-01", end="2026-04-30"))
        flat = client.get("/api/trades", params=march).json()["overview"]
        empty = client.get("/api/trades", params=april).json()["overview"]
    assert (flat["green"], flat["red"], flat["flat"]) == (0, 0, 1)
    assert empty == {
        "days": 0, "best": None, "worst": None, "average": None,
        "green": 0, "red": 0, "flat": 0,
    }


def test_each_row_carries_its_day_in_the_display_zone(every_dialect_async) -> None:
    late = local(NEW_YORK, 2026, 3, 4, 23, 59)
    assert late.astimezone(UTC).date() == date(2026, 3, 5)
    rows = make_trade(late, net=10.0)
    with journal_on(every_dialect_async, rows, zone=ZONE) as client:
        item = client.get("/api/trades").json()["items"][0]
    assert item["day"] == "2026-03-04"
