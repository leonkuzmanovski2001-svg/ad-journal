"""Whether an Activity sync should run now: from the Sync button, and on
its own when the desktop app opens.

One rule for both. The Activity sync runs unless, today in
DISPLAY_TIMEZONE, either

  * a sync SUCCEEDED and its statement covered through the last trading
    day (the last weekday before today) -- the week is in; or
  * the latest run was refused as a CACHED copy. IBKR generates one
    fresh statement per query per day and answers every later request
    with that copy (README, "One fresh statement a day"), so nothing can
    succeed until tomorrow, after IBKR's overnight rebuild.

Any other failure -- a rejected token or IP address, a timeout, a rate
limit, any other refusal -- blocks nothing: the next Sync, and the next
opening of the window, runs it again. Once, any run today
stopped the sync on opening, whatever it came to, so a morning refused
for its IP address kept the week out until someone pressed Sync.

On opening there is one more condition: not before 11:00, the hour
asked for, not a measured one (the observed rebuild had happened by
the next morning, the one time it was watched).

Decided on the server, from the sync runs it records, so the launcher
holds no state of its own and two windows cannot disagree.
Enforced by tests/test_autosync.py.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from ad_journal.db.enums import SyncErrorCode, SyncStatus

AUTO_SYNC_AFTER = time(11, 0)

# Why the Activity sync runs, or does not.
NONE_TODAY = "none_today"  # runs: nothing has run today
RETRY = "retry"  # runs: today's runs failed, and a failure blocks nothing
NOT_COVERED = "not_covered"  # runs: today's success ended before the last trading day
COVERED = "covered"  # skipped: today's success covered through the last trading day
CACHED = "cached"  # skipped: today's statement is spent; only tomorrow's can succeed


@dataclass(frozen=True)
class Decision:
    due: bool
    reason: str


@dataclass(frozen=True)
class Run:
    """What the rule reads of one sync run."""

    started_at: datetime
    status: SyncStatus
    error_code: SyncErrorCode
    statement_to_date: date | None


def last_trading_day(today: date) -> date:
    """The last weekday before today. Exchange holidays are not known
    here: on the day after one, a statement that ends before it reads as
    not covering, and the retry is refused as cached and says so."""
    day = today - timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def todays(runs: list[Run], now: datetime, tz: ZoneInfo) -> list[Run]:
    today = now.astimezone(tz).date()
    return sorted(
        (r for r in runs if r.started_at.astimezone(tz).date() >= today),
        key=lambda r: r.started_at,
    )


def covering(run: Run, today: date) -> bool:
    """A success whose statement reached the last trading day. One that
    named no days is taken as covering: asking again could only be
    refused as cached."""
    return run.status is SyncStatus.OK and (
        run.statement_to_date is None or run.statement_to_date >= last_trading_day(today)
    )


def flex_decision(runs_today: list[Run], today: date) -> tuple[Decision, Run | None]:
    """Whether the Activity sync runs now, and the run of today's that
    decided it (the one a message names)."""
    if not runs_today:
        return Decision(True, NONE_TODAY), None
    done = [r for r in runs_today if covering(r, today)]
    if done:
        return Decision(False, COVERED), done[-1]
    latest = runs_today[-1]
    if latest.error_code is SyncErrorCode.STATEMENT_CACHED:
        return Decision(False, CACHED), latest
    if any(r.status is SyncStatus.OK for r in runs_today):
        return Decision(True, NOT_COVERED), latest
    return Decision(True, RETRY), latest


def decide(
    *,
    configured: bool,
    running: bool,
    now: datetime,
    tz: ZoneInfo,
    flex: Decision,
) -> Decision:
    """Whether the window syncs on its own as it opens."""
    if not configured:
        return Decision(False, "not_configured")
    if running:
        return Decision(False, "running")
    if not flex.due:
        return Decision(False, flex.reason)
    if now.astimezone(tz).time() < AUTO_SYNC_AFTER:
        return Decision(False, "before_11")
    return Decision(True, "due")
