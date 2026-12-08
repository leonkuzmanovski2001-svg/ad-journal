"""The journal opens any day that has happened, and no day that has not.

The picker stops at today; the server refuses past it, so a stale tab
or a hand-written request cannot close out tomorrow in advance. Today is
today in DISPLAY_TIMEZONE, by the clock the range selector reads.
"""

from __future__ import annotations

from datetime import UTC, date, datetime

from dialects import every_dialect_async  # noqa: F401 -- a fixture
from test_ranges import journal_on

ANSWER = {"adherence": 4, "lesson": "Waited for the level."}


def test_a_past_day_is_opened_and_edited(every_dialect_async) -> None:
    with journal_on(every_dialect_async, [], today=date(2026, 10, 6)) as client:
        assert client.get("/api/journal/2025-01-02").status_code == 200
        response = client.put("/api/journal/2025-01-02", json=ANSWER)
        assert response.status_code == 200, response.text
        again = client.put("/api/journal/2025-01-02", json={**ANSWER, "adherence": 2})
        assert again.json()["adherence"] == 2
        assert client.get("/api/journal/2025-01-02").json()["lesson"] == ANSWER["lesson"]


def test_a_future_day_cannot_be_opened_or_written(every_dialect_async) -> None:
    with journal_on(every_dialect_async, [], today=date(2026, 10, 6)) as client:
        for response in (
            client.get("/api/journal/2026-10-07"),
            client.put("/api/journal/2026-10-07", json=ANSWER),
        ):
            assert response.status_code == 422, response.text
            assert response.json()["error"]["code"] == "journal_day_in_future"
        # Nothing was written.
        assert client.get("/api/journal", params={"limit": 200}).json() == []
        # Today is not the future.
        assert client.put("/api/journal/2026-10-06", json=ANSWER).status_code == 200


def test_today_is_the_display_zones_today(every_dialect_async) -> None:
    """23:30 UTC on the 6th is already the 7th in Auckland."""
    at = datetime(2026, 10, 6, 23, 30, tzinfo=UTC)
    with journal_on(every_dialect_async, [], zone="Pacific/Auckland", at=at) as client:
        assert client.put("/api/journal/2026-10-07", json=ANSWER).status_code == 200
        assert client.put("/api/journal/2026-10-08", json=ANSWER).status_code == 422
    with journal_on(every_dialect_async, [], zone="UTC", at=at) as client:
        assert client.put("/api/journal/2026-10-07", json=ANSWER).status_code == 422
