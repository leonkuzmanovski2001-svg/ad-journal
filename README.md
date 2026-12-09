# ad-journal

A single-user, self-hosted trading journal for Interactive Brokers.

It pulls executions from the IBKR Flex Web Service and pairs them with
intent recorded **before** the trade and a review written after.

The pre-trade intent is sealed the moment the first matching fill
arrives and can never be edited afterwards. That is the point of the
application: an intent you can revise once you know the outcome is not
evidence of anything. Sealing is enforced server-side — at the route,
in the ORM session, and by a database trigger — because a disabled form
field is not enforcement.

## Status

The backend, the API and the interface are built and tested. Container
images and the compose deployment are in place. See **Verification** for
what has been executed and what has not.

## Requirements

- Python 3.12+
- Node 22+ (frontend build only)
- Docker and Docker Compose (production; optional for development)

## Getting started

```bash
cp .env.example .env
```

Fill in `.env`. At minimum you need `SESSION_SECRET`, `APP_PASSWORD_HASH`
and `SYNC_SECRET` before the application will start.

```bash
python -c "import secrets; print(secrets.token_urlsafe(64))"
```

Generate a separate value for `SESSION_SECRET` and for `SYNC_SECRET`.
`APP_PASSWORD_HASH` is an argon2id hash, not a password. The application
refuses to start if `SESSION_SECRET` and `APP_PASSWORD_HASH` hold the
same value.

## Running the tests

Three steps, and the third fails without the second.

```bash
pip install -e ".[dev]" -c requirements.constraints.txt
python tools/contamination/ci_fixture.py
pytest
```

Expect `1923 passed, 2 skipped` and exit 0. Anything else is a bug in
this repository, not in your machine.

The middle step is the one that is easy to miss and impossible to skip.
The contamination guard is fingerprinted against a source design that
is not in this repository and never will be, so a fresh clone has no
fingerprint file. The guard's tests then skip -- and `tests/conftest.py`
fails any run with more than two skipped tests, because a skip is not a
pass. The result is a suite that exits non-zero with nothing failing.
`ci_fixture.py` builds a fingerprint file from a synthetic document
containing nothing real, which is enough to make the machinery run.

That was the state this repository shipped in. Continuous integration
built the fixture and a person following this page had no way to, so
the suite passed on the machine and failed for the first human to clone
it. What fixed it was running the documented steps in a fresh clone of
the published remote and reading the exit code.

Enforced by tests/test_documented_setup.py, which extracts the commands
from this section and runs them, and by
tests/test_contamination_scanner.py::test_every_job_that_runs_the_suite_builds_fingerprints
for the CI half.

`-c requirements.constraints.txt` is not decoration. The lock pins the runtime
dependencies the container installs, and `tests/test_dependency_lock.py`
asserts that what ran the suite is what the lock describes -- a lock
nobody installs being a claim about a build that never happened. Without
the constraint, a plain install resolves whatever is newest and that
assertion fails the first time any transitive dependency publishes a
release. It did: a fresh clone resolved `idna` 3.20 against a lock
pinning 3.19, on a repository whose suite had been green for weeks.

It is a separate file from the lock because pip enters hash-checking
mode as soon as a constraint carries a hash, and then refuses `-e .`
outright -- an editable requirement has no single file to hash. The lock
cannot be installed directly either: it covers the container as well and
names a Linux-only wheel with no environment marker. So `tools/lock.py`
writes the same resolution twice, once with hashes for the container and
once without for this. Both come from one pass and cannot disagree.

If you have the source design, the guard can additionally be run
against the real material -- see *The contamination guard* below.

## Environment

Every variable below appears in `.env.example`, and every variable in
`.env.example` appears below. `tests/test_repo_hygiene.py` diffs the two
in both directions.

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `APP_ENV` | no | `production` | `development` or `production`. **`development` publishes `/docs`, `/redoc` and `/openapi.json`, none of which are authenticated.** Also selects the logging format. |
| `APP_PORT` | no | `8000` | Host port the API is published on. Bound to loopback by compose. |
| `LOG_LEVEL` | no | `info` | Standard Python log level name. |
| `ALLOW_INSECURE_LOCAL` | no | `0` | Set to `1` on a machine nothing else can reach. Governs **four** things: `SESSION_SECRET`, `APP_PASSWORD_HASH` and `SYNC_SECRET` may each be unset, and the session cookie loses its `Secure` flag. Never set on a networked host. |
| `ALLOW_INSECURE_FLEX_URL` | no | `0` | Set to `1` to allow a plaintext `IBKR_FLEX_BASE_URL` against a host that is not loopback. Separate from the switch above on purpose: the broker is elsewhere by definition, so whether this process is reachable says nothing about the network the token crosses. A loopback stub needs no switch. |
| `SESSION_SECRET` | yes | — | Random value used only to sign session cookies. The app refuses to start when unset unless `ALLOW_INSECURE_LOCAL=1`. Must differ from `APP_PASSWORD_HASH`. |
| `APP_PASSWORD_HASH` | yes | — | argon2id hash of the login password. Never a plaintext password. |
| `SESSION_TTL_HOURS` | no | `336` | Session lifetime in hours. |
| `SYNC_SECRET` | yes | — | Shared secret for `POST /api/sync/flex`, compared with `secrets.compare_digest`. Mandatory whenever auth is enabled. |
| `DATABASE_URL` | no | `sqlite+aiosqlite:///./data/ad_journal.db` | SQLAlchemy URL. Postgres form: `postgresql+asyncpg://user:pass@host:5432/adjournal`. |
| `CORS_ALLOWED_ORIGINS` | no | `http://localhost:5173` | Comma-separated explicit origin list. `*` is rejected at startup while credentials are allowed. |
| `STATIC_ROOT` | no | `./frontend/dist` | Directory holding the built frontend. Static serving does realpath containment against this root. |
| `API_LIST_LIMIT_MAX` | no | `200` | Hard ceiling applied to `limit` on every list endpoint. Negative or non-integer values are rejected. |
| `DISPLAY_TIMEZONE` | no | `UTC` | IANA timezone used for day-grouping, the hour-of-day histogram, and every boundary of the time range selector. Storage is always UTC regardless of this setting. |
| `INTENT_MATCH_WINDOW_MINUTES` | no | `240` | How long after an intent is armed a fill may still seal it. |
| `IBKR_FLEX_TOKEN` | no | — | Flex Web Service token. Sent in the POST body, never as a URL query parameter. Sync is disabled when unset. |
| `IBKR_FLEX_QUERY_ID` | no | — | Flex query ID to execute. |
| `IBKR_FLEX_BASE_URL` | no | Flex Web Service endpoint | Override for testing against a local stub. |
| `FLEX_STATEMENT_TIMEZONE` | when Flex is set | — | IANA zone the statement's bare timestamps are written in. No default; the app refuses to start without it once `IBKR_FLEX_TOKEN` or `IBKR_FLEX_QUERY_ID` is set. Each sync requires the statement's `whenGenerated`, read in this zone, to fall between its own request and the statement's arrival, and ingests nothing otherwise. IBKR serves a cached copy for a repeated request; that predates the request and is refused too. |
| `FLEX_OPTION_SESSION` | no | `America/New_York 09:30-16:15` | When this account's option fills can happen. Each sync refuses a statement whose option fills, read in `FLEX_STATEMENT_TIMEZONE`, fall outside it -- a check on the zone that a cached statement cannot defeat. Assumes US-listed equity options; revisit for a different account. |
| `FLEX_OPTION_SESSION_TOLERANCE_MINUTES` | no | `15` | How far outside `FLEX_OPTION_SESSION` an option fill may fall. Wider catches only larger zone errors. |
| `FLEX_STATEMENT_ARCHIVE` | no | `./data/last_statement.xml` | Where the most recently fetched statement of each query is kept, filed under the query's name (`last_statement.<name>.xml`) and overwritten only by that query's next fetch, for replaying with `python -m ad_journal.tools.replay_statement`. Holds trades and the account reference. Empty keeps nothing. Like the two below, a relative path is read against the repository, not the working directory, and a path that resolves anywhere but under the repository's `data/` refuses the start (tests/test_data_confinement.py). |
| `EXEC_ID_CAPTURE_PATH` | no | `./data/tws_fills_capture.json` | The fills the desktop app captures from TWS. Under `data/`, as above. Empty turns the capture off. |
| `EXEC_ID_VERDICT_PATH` | no | `./data/exec_id_verdict.json` | The execution-ID check's verdict. Under `data/`, as above. Empty turns the check off. |
| `FLEX_BACKOFF_MAX_SECONDS` | no | `90` | Total wall-clock ceiling for one sync including all retry backoff. |
| `FLEX_REQUEST_TIMEOUT_SECONDS` | no | `30` | Per-request timeout for the Flex HTTP client. |
| `POSTGRES_USER` | no | `adjournal` | Compose only. Ignored when not using the bundled database. |
| `POSTGRES_PASSWORD` | yes (compose) | — | Compose only. |
| `POSTGRES_DB` | no | `adjournal` | Compose only. |
| `POSTGRES_HOST_PORT` | no | `5432` | Compose only. Published on `127.0.0.1` and nowhere else. |

## The time range

One selector in the top bar filters the Desk, Trades, Journal and
Insights together. Playbooks is not filtered: a playbook is a
definition, not an event in time. The presets are Day, Week, Month,
Quarter, Year, All time and Custom, and the default is the current
month -- even when the current month is empty, because falling back to
All time would hide that there has been no recent activity.

What each one means, decided rather than left to the code. Every line
is held by tests/test_ranges.py, and the test named is the one that
fails if it stops being true.

- **Calendar periods to date, not trailing windows.** On 6 October,
  Month is 1 to 6 October, not the thirty days before it. Weeks start on
  Monday; quarters start in January, April, July and October; Day is
  today. tests/test_ranges.py::test_each_preset_is_its_calendar_period_to_date
- **Every boundary is a local midnight in `DISPLAY_TIMEZONE`**, the zone
  the day-grouping already uses. A trade at 23:59 local on 30 September
  is in September and one at 00:00 on 1 October is in October, on both
  dialects, in a zone behind UTC and one ahead of it -- each chosen so
  that a boundary computed in UTC misplaces a trade.
  tests/test_ranges.py::test_the_month_boundary_is_local_midnight_on_both_dialects
- **Both ends are inclusive.** The upper bound is the last microsecond
  of the last day, which both dialects store, so nothing falls between
  one month and the next.
  tests/test_ranges.py::test_the_last_microsecond_of_a_month_is_in_that_month
- **Custom is two days, inclusive, in `DISPLAY_TIMEZONE`.** One that
  ends before it begins is refused rather than answered with nothing, as
  is one whose midnight cannot be represented.
  tests/test_ranges.py::test_a_bad_custom_range_is_a_client_error
- **Clock changes at midnight do not move a trade into the wrong day.**
  Every day from 2008 to 2027 in nine zones, including ones that skipped
  or repeated midnight and one that skipped a whole day, is checked to
  begin after the day before ends.
  tests/test_ranges.py::test_every_instant_belongs_to_the_day_it_falls_on
- **All time has no bounds.** With no closed trade it is the first-run
  state, and every view renders it.
  tests/test_ranges.py::test_all_time_on_an_empty_database_is_the_first_run_state
- **An intent seals the market context of the local day.** Arming
  snapshots "today's" context, and today is the date in
  `DISPLAY_TIMEZONE`. It was the UTC date, and the Log intent form read
  the UTC date too, so the two agreed and were both wrong after local
  midnight east of UTC; moving the form alone would have had it show one
  day's context while the intent sealed another's.
  tests/test_ranges.py::test_an_intent_seals_the_context_of_the_local_day

Every date and time the interface shows is in `DISPLAY_TIMEZONE`: the
trade lists, the calendar, the trade drawer's fill and seal times, and
the last sync time. Before this branch every one of them was UTC --
the calendar by building local dates and labelling each with its UTC
date -- and fixing some of them would have been worse than fixing
none: a set of dates that is mostly right is trusted where it is
wrong.

The server resolves a selection into days, instants and a label --
`GET /api/range` -- because the browser's zone need not be
`DISPLAY_TIMEZONE`. The interface then passes the same `since` and
`until` to every endpoint. Ten endpoints take them, through one
dependency, and the list is read from the application's routes so that
one added later is either covered or fails the run. Five of them, the
Insights panels, took no range at all before this.
tests/test_ranges.py::test_the_ranged_endpoint_list_is_complete and
tests/test_ranges.py::test_every_ranged_endpoint_applies_the_range.

`since` and `until` keep the meaning they already had on the statistics
endpoints, with two changes. A range that ends before it begins is now
refused with `invalid_range`, where it used to answer with an empty
period that looked like a quiet one. A bound that cannot be converted to
UTC is refused with `range_out_of_bounds` rather than reaching the
database as a 500. A bare date is still midnight UTC, as before;
anything that wants local days asks `/api/range` for them.

The journal selects whole days. A bound at noon lists that day, with
the whole day's figures rather than the afternoon's.
tests/test_ranges.py::test_a_journal_row_reports_its_whole_day_under_a_mid_day_bound

The interface's half -- the selector and the empty states -- has no
test, because no browser runs in this suite. It was checked by hand
when it was built; see the verification table.

## The P&L calendar

The Desk's Daily result follows the range in the topbar, which is its
only navigation:

- **Day and Week** draw the one week, Monday to Sunday, containing the
  range, with a Day's day outlined. As everywhere, a day outside the
  range is drawn dashed with no figures, so under Day only that day
  carries a result.
- **Month** draws that month; **Quarter** its three months.
- **Year, All time** and a custom range longer than a week draw every
  month in the range, newest first, in a column that scrolls. A custom
  range inside one week is drawn as that week.

Each month is Monday to Friday with each week's total on the right and
the month's above. Each day shows its net result in short form
(`+$1.2k`, `−$340`) and its trade count, on a green or red wash whose
strength is the day's size against the block's largest. Clicking a day
opens Trades showing only that day (see below).

The server lays the blocks out -- `GET /api/stats/calendar?week=YYYY-MM-DD`
for a week, `GET /api/stats/calendar/months?first=YYYY-MM&last=YYYY-MM`
for months, `?month=YYYY-MM` for one, each with the same `since` and
`until` as every other view -- so which day a trade is on and what a
total adds up to are decided once, in Python, and tested there.

- **A day is a day in `DISPLAY_TIMEZONE`**, by the same rule as the
  totals and the trade list: closed, else opened. A trade at 23:59 local
  is on its own day in a zone behind UTC and one ahead of it.
  tests/test_calendar.py::test_a_trade_at_2359_local_lands_on_its_own_day
- **Every total is the sum of the days drawn under it**, and the month
  agrees with the summary for the same days.
  tests/test_calendar.py::test_week_and_month_totals_are_the_sum_of_their_days
- **A week across two months is one block**, both months' days in it.
  tests/test_calendar.py::test_a_week_across_two_months_is_one_block
  and tests/test_calendar.py::test_a_day_range_draws_its_week_with_only_that_day_counted
- **Each month of a long range is the month the single-month endpoint
  draws**, newest first; one request lays out at most 600 months.
  tests/test_calendar.py::test_every_month_of_a_long_range_newest_first
  and tests/test_calendar.py::test_a_bad_span_of_months_is_refused
- **A day with no trades is blank; one that netted exactly zero is
  `$0`** with its count.
  tests/test_calendar.py::test_a_day_without_trades_is_blank_and_a_break_even_day_is_zero
- **Weekends are hidden unless one in the block holds a trade.**
  Options trade on weekdays, but a display zone far enough from the
  exchange puts Friday's session on Saturday, and hiding it would hide
  money every total includes.
  tests/test_calendar.py::test_a_weekend_with_trades_is_shown_rather_than_hidden
- **Days outside the range are drawn, dashed, and carry no figures**, so
  the month total under Week is the week's.
  tests/test_calendar.py::test_days_outside_the_range_carry_no_figures
- **Figures clear 4.5:1 on every day in every theme.** The text is the
  theme's primary colour and the wash is capped at 45%: above about half
  strength that colour drops below AA on Miami's green, and switching to
  dark text past that point leaves a band where neither colour reaches
  it. The month total is drawn in the tone colour at 24px bold, large
  text, where Daylight's green measures 3.77:1 against AA's 3:1.
  tests/test_theme_contrast.py::test_figures_on_every_calendar_day_meet_aa_in_every_theme
  and tests/test_theme_contrast.py::test_the_month_total_is_large_enough_for_its_colour
- **Figures that do not fit are hidden rather than overflowing.** The
  calendar measures its rendered cells, in the active theme's typeface,
  and when any figure does not fit, all of them give way to colour with
  the figures in each day's tooltip. Not tested: no browser runs here --
  see the verification table.

It replaces a heatmap that followed the range up to fourteen week
columns, which is why `GET /api/range` no longer returns
`calendar_start`, `calendar_end`, `calendar_capped` or
`calendar_max_weeks`.

## Every count opens its trades

Anything on the Desk or in Insights that counts trades opens them: a
calendar day, each quadrant of process against outcome (Accept it, Do
it again, Fix this, Got away with it), each playbook, each hour of the
day, each state of mind, the signal feed and trading on the fly, and
each mistake in the cost panel. Trades then shows exactly that set,
inside the current range, with a chip saying what it is; clearing the
chip, changing the range or choosing another view lets it go.

The filter is applied by `GET /api/trades` (`quadrant`, `hour`,
`emotion`, `source`, beside the existing `playbook_id` and `mistake`)
with the panel's own definition of the set -- one function per
definition in `services/stats.py`, called by the panel and the list
both. For each panel, a test asks the panel for its counts and the list
for its trades, over data built to tell the readings apart: a
break-even trade with a grade, trades with no intent or no review, and
hours that are different hours, and one a different day, in New York
than in UTC.
tests/test_drilldown.py::test_each_panel_opens_exactly_the_trades_it_counted

## Trades, by day

The trades list is grouped by day, newest first. Each day is headed by
its date, net, trade count, win rate and R -- summed over the day's
trades that have one, since a trade with no intent has no stop -- and
above the list sits an overview of the range: best day, worst day,
average day and how many were green and red. The average is over days
that traded, by the calendar's rule that a day without trades is not a
flat day.

Headers and overview are computed by the server over the whole filtered
set, not over the rows loaded so far: the list loads 200 at a time, and
a day cut by the page still shows its whole day.
tests/test_drilldown.py::test_the_day_headers_are_the_sums_of_their_trades
and tests/test_drilldown.py::test_the_headers_and_overview_cover_the_whole_filter_not_the_page

## The journal's day

The journal opens on today and has a date picker with arrows for the
day before and after. Any day that has happened can be opened and
edited; the picker stops at today and the server refuses a later day,
read or written, as `journal_day_in_future` -- today being today in
`DISPLAY_TIMEZONE`, by the clock the range selector reads.
tests/test_journal_days.py::test_a_future_day_cannot_be_opened_or_written
and tests/test_journal_days.py::test_today_is_the_display_zones_today

## The desktop app

The same server in a native window, through pywebview. No Electron, no
Tauri, no second copy of the interface.

```bash
pip install -e ".[desktop]" -c requirements.constraints.txt
.venv\Scripts\pythonw.exe -m ad_journal.desktop
```

The desktop extra is locked like the runtime: `requirements.desktop.lock`
holds every package it brings, transitive ones included, with hashes,
and its pins are in the constraints file above. To check the downloads
against those hashes too:
`pip install --require-hashes --no-deps -r requirements.desktop.lock`
(tests/test_dependency_lock.py::test_the_desktop_extra_is_locked).

`pythonw.exe` opens no console. Launching it:

1. **Rebuilds `frontend/dist`** when any of its sources is newer, with
   `npm run build`, hidden. Without npm on the path it says so in its
   log and serves the old build.
   tests/test_desktop.py::test_dist_older_than_a_source_is_stale
2. **Reuses a server only if it proves it is this app** on
   `127.0.0.1:8000` -- yours from a terminal, or another window's --
   rather than starting a second. At each launch it writes a fresh nonce
   to `data/` and sends it to `/healthz`; a server of this repository
   reads the same file and echoes it, and nothing else can. A port held
   by anything that does not echo it -- another program, something that
   copies the health answer, or this app run from another folder -- is
   refused. `--port` picks another.
   tests/test_desktop.py::test_a_running_server_is_reused_not_doubled,
   tests/test_desktop.py::test_a_port_held_by_something_else_is_refused,
   tests/test_desktop.py::test_something_that_copies_the_health_answer_is_refused
   and tests/test_desktop.py::test_this_app_from_another_folder_is_not_reused
3. **Otherwise brings the database up to date and starts uvicorn**:
   `alembic upgrade head`, hidden, then uvicorn from `.venv` with no
   window, bound to
   `127.0.0.1` and nothing else, and waits for `/healthz`. The test
   starts it for real and reads the operating system's socket table for
   what the process listens on, then tries every other address the
   machine has.
   tests/test_desktop.py::test_the_server_listens_on_loopback_and_nowhere_else
4. **Opens the window**, keeping its cookies and storage under
   `data/webview/`, so a sign-in lasts as long as the session does.
5. **Stops the server when the window closes** -- the one it started,
   never one it found running.
   tests/test_desktop.py::test_closing_stops_the_server_it_started

**The Sync button** is in the rail, in the desktop window only. It
captures from TWS now -- today's fills go into the journal, provisional
-- and then runs the Activity sync, **unless today a sync succeeded and
its statement covered through the last trading day** (the last weekday
before today), or today's latest run was refused as a cached copy
(tests/test_capture.py::test_sync_captures_first_then_runs_todays_flex_sync,
tests/test_capture.py::test_sync_skips_the_flex_sync_when_todays_has_run).
A cached refusal cannot succeed until tomorrow: IBKR sends one fresh
statement a day and the same copy to every later request, and the
result says so in those words
(tests/test_sync_report.py::test_skipped_because_cached_says_it_cannot_succeed_until_tomorrow).
Any other failure -- a rejected token or IP address, a timeout, a rate
limit, any other refusal -- never blocks a retry
(tests/test_autosync.py::test_a_failure_never_blocks_a_retry,
tests/test_autosync.py::test_a_failed_morning_sync_followed_by_a_sync_press_runs_flex_again).
Trade all week and sync on Monday, and Monday's Sync brings the week in,
however the morning's attempts went. The button once skipped after
any run today, and the sync on opening did too, so a window opened
again after a refused morning did nothing.
So at the end of the trading day, Sync puts the day's trades in the
calendar and the stats. The Activity sync is the one the scheduled
harness runs -- `POST /api/sync/flex` with the session and
`X-Sync-Secret` -- from the launcher's Python, which reads
`SYNC_SECRET` from `.env` and sends it itself: the page asks for a sync
and never holds the secret, which is why a browser tab has no button
(tests/test_desktop.py::test_the_page_sees_three_methods_and_no_secret): `sync`,
`auto_sync` and `last_result`. Each answers nothing unless the window is
on the app's own address -- the same scheme, host and port -- so a page
the window was sent to cannot sync, capture or read the last result
(tests/test_desktop.py::test_the_bridge_answers_only_the_apps_own_page).
The result is shown in words, for every outcome a sync can have
(tests/test_desktop.py::test_every_sync_outcome_has_words), source by
source:

- **TWS capture** -- connected or not (and on which port), fills
  captured, fills ingested as provisional, and every fill skipped, with
  why: no side, no contract, unreadable, from a paper account, or on a
  day a statement already covers;
- **Activity sync** -- every time, never silent: ran and added N
  executions covering these days; ran again, and why (today's earlier
  run failed, or ended before the last trading day); skipped, and why
  (today's success covered the week, or today's statement is spent); or
  refused, with what to do. A statement that ends before the last
  trading day says so;
- **Confirmation** -- the TWS fills this statement confirmed, those left
  unconfirmed, the reviews held, and the fills still waiting for a
  statement, each listed by date, time and contract
  (`GET /api/sync/confirmation`);
- **Not synced** -- everything above that did not sync, each with what,
  why, and what to do about it.

Every way a source can skip or refuse has a line
(tests/test_sync_report.py::test_every_refusal_has_a_line_and_something_to_do,
tests/test_sync_report.py::test_every_skipped_fill_is_listed_with_its_reason,
tests/test_sync_report.py::test_a_refused_sync_says_what_did_not_sync).
The last result is kept in `data/last_sync_result.json`, and **Last
sync result** in the rail opens it again, after it is dismissed or the
app restarted
(tests/test_sync_report.py::test_the_last_result_is_kept_and_reopened_after_a_restart).
It names contracts and times, so it is shown and kept under `data/`
and never written to the launcher's log. A rejected
token -- typically your IP address changed and the token only accepts
the old one -- says where in Client Portal to add the new address, and
what to do if the token has expired instead
(tests/test_desktop.py::test_a_rejected_token_says_what_to_do_about_the_ip_address).

**It syncs on its own when the window opens**, after 11:00 in
`DISPLAY_TIMEZONE`, by the same rule as the button: not when today's
success covered through the last trading day, not after a cached
refusal, and again after any other failure -- each time the window
opens, until one succeeds
(tests/test_autosync.py::test_the_status_applies_the_rule_to_a_morning_run).
The server decides, from the runs it has recorded
(`services/autosync.py`), and the status says why (`flex_due`,
`flex_reason`). 11:00 is the hour asked for, not a measured one.
Exchange holidays are not known: the day after one, a statement ending
before it reads as not covering the week, the retry is refused as
cached, and the result says so.
tests/test_autosync.py

**Its own log** is `data/desktop.log`, three files of a megabyte at
most, and the server it starts writes to `data/desktop-server.log`. The
launcher logs what it did, codes and counts, and the class of anything
that failed -- never a value from `.env`, the session or a response
body (tests/test_desktop.py::test_sync_sends_the_secret_and_the_session_and_logs_neither).

**Shortcuts.** The icon is the AD mark from the rail, drawn into
`data/ad-journal.ico` the first time the app opens, so open it once
first. Then, in PowerShell from the repository root:

```powershell
$repo = (Get-Location).Path
$shell = New-Object -ComObject WScript.Shell
foreach ($dir in @([Environment]::GetFolderPath("Desktop"), [Environment]::GetFolderPath("Programs"))) {
  $link = $shell.CreateShortcut((Join-Path $dir "AD Journal.lnk"))
  $link.TargetPath = Join-Path $repo ".venv\Scripts\pythonw.exe"
  $link.Arguments = "-m ad_journal.desktop"
  $link.WorkingDirectory = $repo
  $link.IconLocation = Join-Path $repo "data\ad-journal.ico"
  $link.Save()
}
```

The second folder is the Start menu's Programs.

## The execution-ID check

Whether TWS's `execId` and Flex's `ibExecID` are the same identifier for
the same fill. Live fills no longer depend on it -- the statement
replaces a provisional day whole, below -- but it decides how what you
did on a provisional trade is carried to the statement's: by execution
ID once the answer is a final SAME, by the fill's attributes otherwise.

What was known before: every Flex Trades row this account has produced
carries `ibExecID` in TWS's documented shape (`8hex.8hex.nn.nn`; all
but a few rows of a real statement, the rest blank), and the stored
execution IDs are those values. The same shape is not the same value.

**Capture.** While the desktop window is open -- when it opens, every
fifteen minutes, and when Sync is pressed -- the launcher knocks on
127.0.0.1 at 7496, 4001, 7497 and 4002 (TWS and Gateway, live then
paper). Nothing answering means no connection, no file and no log line
(tests/test_capture.py::test_no_tws_means_nothing_done_and_nothing_said).
Every capture runs on its own event loop. ib_async 2.0.1 caches the
first loop it is given, and once every capture after a
window's first was handed that closed loop and failed with
`AttributeError` before reaching TWS -- the Sync button's included
(tests/test_capture.py::test_every_capture_in_a_process_gets_its_own_event_loop).
Otherwise it connects, asks for TWS's current time and the executions
TWS holds, disconnects, and adds them to `data/tws_fills_capture.json`:
ID, time, contract ID, quantity and price, plus what each capture saw
of TWS's clock and the zone TWS names in its execution times. Paper
accounts' fills (IBKR's start with D) are dropped: they are in no
statement of the live account (tests/test_capture.py::test_paper_fills_are_dropped).
The launcher's log gets counts only
(tests/test_capture.py::test_the_log_carries_no_id_contract_or_account),
and ib_async's own loggers write nowhere. Needs the desktop extra, which
now carries `ib_async` 2.0.1 -- not 2.1.0, which requires `tzdata`
below 2026 when this project pins 2026.3.

**What it asks TWS, and the Read-Only API setting.** It connects with
ib_async's `readonly=True` (no open- or completed-order requests),
`StartupFetchNONE` (no account or execution fetches on connect) and a
client ID that is not 0 (client 0 makes ib_async bind TWS's manual
orders), then calls `reqCurrentTime` and `reqExecutions` -- and
`reqContractDetails`, by conid, only for fills captured before the
capture kept their contract -- and nothing else
(tests/test_capture.py::test_the_capture_connects_read_only_and_asks_for_nothing_else,
tests/test_capture.py::test_a_contract_is_described_only_when_asked_for).
ib_async still asks for positions on connect; it does that whatever it
is told.

**Whether TWS's own "Read-Only API" box is ticked cannot be detected
from the client, and this app does not check it.** The API has no
request that reports the setting. The only sign of it is TWS refusing
an order request (error 321), so finding out means sending one, and
this app never sends an order request. Tick it yourself, in TWS's Global
Configuration under API, Settings: "Read-Only API". The live-fills
design's "refuse to connect if order placement is allowed" cannot be
met by a check in the client, and would have to be met another way
before it is built.

**Compare.** After an Activity sync that succeeds -- from the window,
the scheduler or anywhere else -- if the capture holds a fill from a
trading day before today, the server compares (`services/exec_ids.py`).
Only fills on days some stored execution falls on count, read in
`FLEX_STATEMENT_TIMEZONE`: a day no sync covered says nothing. Each is
looked for by ID and, separately, by contract, quantity, price and a
time within two minutes, among stored fills no other captured ID
claimed. The verdict:

- **SAME** -- every covered fill was found under its own ID, naming the
  same contract, quantity and price;
- **DIFFERENT** -- at least one was found only by its attributes (the
  same fill under another ID), or an ID named a different fill;
- **inconclusive** -- no covered fill yet, or a covered fill found
  neither way.

It is written to `data/exec_id_verdict.json` with the counts, the
offsets in seconds of TWS's time minus the statement's for fills
matched by ID -- the measurement of TWS's time zone -- and the zones
and clock offsets TWS reported; never an ID, contract or price
(tests/test_exec_ids.py::test_a_sync_that_succeeds_records_the_verdict_and_the_app_shows_it_once).
A compare that fails is logged by class and never fails the sync
(tests/test_exec_ids.py::test_a_compare_that_fails_does_not_fail_the_sync).

**Shown once, then a line.** The app shows the verdict in words the
first time, and again only if it changes; dismissed, it stays as a line
under the sync status in the rail, with the full words on hover. Before
any verdict, the line says how many fills are captured and waiting.

**Final on enough evidence; then the comparison stops, and the capture
does not.** SAME or DIFFERENT is final only once it rests on at least
ten covered fills across at least two trading days
(tests/test_exec_ids.py::test_a_verdict_is_final_only_on_enough_fills_across_enough_days);
short of that it is shown as "so far" and recomputed after every sync,
as inconclusive is, and live fills are not matched by execution ID. A
final verdict is not recomputed after any later sync. Capturing goes on
regardless, because the journal's provisional fills, below, come from
it every day
(tests/test_exec_ids.py::test_a_final_verdict_stops_the_compare_but_not_the_capture).
Delete the verdict file to measure again.

`tools/verify_exec_ids.py` runs the same capture and judgement by hand.

## Live fills: in the journal, provisional

While the desktop window is open and TWS is running, the day's fills
go into the journal as they are captured -- when the window opens,
every fifteen minutes, and on Sync -- and trades build from them like
any other fill. The calendar, the Desk, Trades, Insights, the Journal
and the matrix show them at once. They are **provisional**: each such
trade is marked so in Trades, on the Desk and in its drawer, where its
commission and profit read "not final" -- TWS's commission and TWS's
prices, before the statement
(tests/test_provisional.py::test_captured_fills_build_a_provisional_trade).
Times come from TWS with their zone named (`US/Eastern`) and are
converted from it.

**The statement replaces them, a day at a time.** When an Activity sync
succeeds, every provisional fill on a day the statement covers (its
`fromDate` to its `toDate`, in `FLEX_STATEMENT_TIMEZONE`) is retired
and the statement's fills stand alone; days after its last day keep
theirs. No capture adds a fill on or before a day a statement has
covered. So a day is built from TWS's fills or from the statement's,
never from both, and nothing is matched to make that so
(tests/test_provisional.py::test_the_statement_replaces_the_day_and_nothing_is_counted_twice,
tests/test_provisional.py::test_days_after_the_statements_end_keep_their_provisional_fills).

A retired fill is voided and stamped, not deleted. An intent sealed
against it points at it, and a seal's fill can never be removed or
swapped: `sealed_by_execution_id` is one of the sealed columns, and its
key refuses a delete. So the seal survives the statement exactly as it
was made, with its original `sealed_at`, and moves to the statement's
trade (tests/test_provisional.py::test_a_seal_on_a_provisional_fill_survives_with_its_original_sealed_at).

**Carrying over what you did.** A sealed intent follows its sealing
fill, and a review the fill that opened its trade, to the statement's
fill it is matched to:

- **by execution ID**, once the execution-ID check has recorded a final
  SAME (tests/test_provisional.py::test_with_a_same_verdict_work_carries_over_by_execution_id);
- **otherwise by contract, side, quantity, price, and a time within 60
  seconds** (tests/test_provisional.py::test_a_review_carries_over_whole).

A provisional fill the statement has no match for is flagged
**unconfirmed**. Its seal stays on it, on no trade, and is never moved
to another fill or sealed again; its trade's review is **held** whole,
mistakes and all, in `held_reviews`. Both are counted in the rail
until you deal with them
(tests/test_provisional.py::test_unmatched_work_is_flagged_never_dropped_and_never_resealed).

Reviews now carry over every rebuild, not only this one: a later fill
on the same contract used to rebuild its trades and take their reviews
with them (tests/test_provisional.py::test_a_review_survives_an_ordinary_rebuild).

**What the capture can and cannot recover.** It now keeps each fill's
side, contract and TWS's commission. Fills captured before it did
are described on the next capture
by asking TWS for their contract by conid, read-only. Their side cannot
be looked up that way, so they are not ingested: their day is covered
by the statement anyway.

**The schema** gains these columns and the `held_reviews` table in a
second, additive migration, `0002_provisional_fills`; the desktop
launcher applies it before starting the server.

## What is never committed

These claims are tested, not asserted. `tests/test_repo_hygiene.py`
runs `git check-ignore` against each pattern and scans the git index
for violations.

- `.env`, and any `.env.<name>` other than `.env.example`
- Anything under `fixtures/` except `fixtures/README.md`
- Database files, SQL dumps, and logs
- Private keys and certificates
- Spreadsheets and delimited exports anywhere in the tree

No real execution, order identifier, account identifier, or position
appears anywhere in this repository or in its history. Fixtures are
hand-authored with invented identifiers.

**Outside the repository, on disk, the account number is stored.** The
database keeps IBKR's account identifier, unhashed, in
`executions.account_ref` and `trades.account_ref`, where it is part of
the key positions are built on; the kept statement
(`FLEX_STATEMENT_ARCHIVE`) carries it too. Both live under `data/`,
which is ignored. This is deliberate: a self-hosted journal's database
already holds every trade, which is more sensitive than the number. The
Flex token, the query ID and the reference codes IBKR issues are stored
nowhere -- not in the database, the kept statement, or any log.

## Security notes

Worth stating plainly, because several of these are cheap to build in
and expensive to retrofit. Every bullet here names the test that holds
it up, and `tests/test_claims.py` fails if one does not: a claim in a
README defended by a single line of code and no test is how both audits
of this repository began.

- **The Flex token is sent in the request body**, never a query
  parameter. A token in a URL ends up in access logs, proxies, exception
  strings and `Referer` headers, and none of those can be cleaned up
  afterwards.
- **No exception text reaches a response, a log line or a database row.**
  Broker and driver failures are translated into a status code and a
  slug from a closed set before they leave the client, and there is no
  column anywhere that could hold a message. Server-side logs keep the
  traceback, because an operator needs it, but SQL statements and their
  bound parameters are stripped from everything logged -- including the
  traceback the formatter renders afterwards, which is where they
  actually live, and including the server's own handler, which is not
  the root logger's and for a while was the one place they still
  arrived in full. The values are also kept out of the exception in the
  first place, because a pattern that has to find them can get them
  wrong -- one did, on a `]` in a playbook name. And `LOG_LEVEL=debug`
  raises this application's verbosity and not the database driver's,
  whose debug output is the row itself, written on requests that
  succeed.
- **Interactive API documentation is off unless `APP_ENV=development`.**
  Those routes carry no dependency tree, so no router guard can reach
  them, and enabling them publishes every path and schema to anyone who
  can reach the port. Startup refuses to proceed with them mounted
  unless they were asked for.
- **Request bodies are capped** before anything parses them, so an
  unauthenticated caller cannot spend the process's memory on the one
  route that has to accept a body without a session. Both the declared
  length and the bytes actually received are counted.
- **Configuration fails closed.** Missing secrets, a plaintext password
  in the hash field, a wildcard CORS origin under cookie authentication,
  an unknown timezone: each refuses to start, every problem is reported
  in one pass, and the check runs in the application factory rather than
  only in the environment reader.
- **Every route requires a session by default.** Opting out is explicit,
  per route, with a stated reason, and a startup audit refuses to boot if
  a route is unintentionally public or an exemption has gone stale. The
  unauthenticated surface is four things, not the two this used to say:
  the health check, sign-in, the static catch-all that serves the
  interface bundle before anyone can sign in, and -- in development only
  -- FastAPI's own documentation routes. The last two are exempted by
  object identity rather than by path, so a route merely *named* after
  one of them is not waved through.
- **Static serving does real-path containment**, so a percent-encoded
  traversal or a symbolic link out of the bundle directory answers 404 --
  the same answer as a missing file, so the check does not announce
  itself. The catch-all is exempted from the auth audit by identity, not
  by its path, which anything else can also be named after.
- **List endpoints reject an out-of-range limit** rather than clamping
  it. A silently truncated page looks complete and the caller cannot
  tell.
- **Broker XML is parsed by `defusedxml`**, which refuses a document
  that declares entities at all. The standard library expands them, so
  a statement arriving over the network could choose its own expanded
  size inside the process that also serves the interface. The response
  is also read against a byte ceiling rather than in full, so a
  misconfigured or hostile endpoint cannot answer with an endless one.
- **The sync endpoint needs a second credential, and refuses when it has
  none.** A valid session is not sufficient to trigger a broker fetch.
  `ALLOW_INSECURE_LOCAL=1` deliberately allows the secret to be empty,
  which makes that refusal the only thing between such a deployment and
  an unauthenticated fetch. The comparison is constant-time -- which is
  the one property here that no test can observe, so it is recorded in
  the verification table as asserted structurally rather than claimed
  as though something held it up.
- **A signed-in session cannot be revoked before it expires.** The token
  is stateless and signed, with a fourteen-day default; signing out
  clears the cookie and nothing else, so a token copied off a machine
  keeps working until it expires. Changing `SESSION_SECRET` invalidates
  every outstanding session at once and is the way to revoke one. Stated
  because it is a real limit of the design, not because it is a defect.
- **A content security policy is sent with every response**, narrow
  enough to match what the interface actually needs: scripts from this
  origin only, no inline script, no framing. The typefaces are vendored
  rather than fetched, so `style-src 'self'` and `font-src 'self'` are
  true rather than widened -- and opening a private trading journal
  tells nobody. An earlier version of this policy blocked the
  interface's own fonts and every theme fell back to a system face,
  which both of its tests missed by reading the header back instead of
  loading anything.
- **Every Python dependency is pinned, including the transitive ones.**
  A lock file carries every package the runtime needs at one exact
  version with the hash of every file the build may install, and the
  image installs from it with `--require-hashes`. Pinning only the
  direct ones left about twenty-five resolved on the day of the build,
  one of which was the web framework's own transport layer. The lock
  carries a wheel for each architecture the pinned base image offers --
  the digest is a multi-arch index, and a lock holding x86_64 wheels
  only failed the build on an arm64 host with nothing it was allowed to
  install. Enforced by tests/test_dependency_lock.py.
- **Sign-in is rate limited without locking its owner out.** One
  password and one user means one counter, not one per address: keying
  on a client address behind the documented reverse proxy read as
  per-caller fairness while being global in effect. Nothing is refused
  before the password is verified, so no sequence of wrong guesses from
  anyone else can stand between you and your own password. Two earlier
  versions could: the first checked the limit before verifying, and the
  second added a higher ceiling in front of the door, which bought the
  same lockout back -- a refusal costs the sender nothing, so a steady
  stream of guesses held it shut indefinitely. What bounds the cost of
  guessing instead is a cap on how many verifications run at once, off
  the event loop.

## Running it

### Development

Two processes. The API serves the API; Vite serves the interface and
proxies `/api` through to it, so the session cookie behaves in
development exactly as it does in production.

```bash
# The default DATABASE_URL writes into ./data/, which .gitignore denies
# and git therefore does not create on a fresh clone.
mkdir -p data
python -m alembic upgrade head
python -m uvicorn ad_journal.main:create_app --factory --app-dir backend
```

```bash
cd frontend && npm install && npm run dev
```

### Production

One container. The frontend is built into the image and served by the
API from the same origin: there is no separate frontend container and no
split-origin path, because a cross-site request drops a `SameSite`
cookie and the symptom is being signed out at random rather than an
obvious misconfiguration.

```bash
cp .env.example .env    # fill in the required values
docker compose up -d --build
docker compose exec api alembic upgrade head
```

Both services publish on `127.0.0.1` only. This is a single-user
application and expects a reverse proxy in front of it terminating TLS.
The session cookie carries `Secure` unless `ALLOW_INSECURE_LOCAL=1`.

Container base images are pinned by digest, recorded in
`docker/images.lock`. A test asserts that every image reference in the
repository carries one.

### Syncing from the broker

`POST /api/sync/flex` requires a valid session **and** the
`X-Sync-Secret` header, compared in constant time. It is intended to be
called by a scheduler:

```bash
curl -fsS -X POST https://your-host/api/sync/flex   -H "X-Sync-Secret: $SYNC_SECRET" -b session-cookie.txt
```

Only one sync runs at a time; a second concurrent call is refused rather
than queued. Ingesting the same statement twice changes nothing, so
overlapping schedules are safe.

### The last statement is kept

Each sync keeps the statement it fetched -- refused or not -- beside
`FLEX_STATEMENT_ARCHIVE`, **one per query**, filed under the query's
name from the statement (`data/last_statement.<name>.xml`), with a small
JSON file beside it recording when it was requested and received. Each
is overwritten by the next fetch of its own query and by nothing else:
testing a second query once replaced the only copy of the main query's
statement (tests/test_statement_fields.py::test_each_query_keeps_its_own_statement).
The name is reduced to letters, digits, `-` and `_` before it touches a
filename. Because IBKR generates one fresh statement per
query per day, this is the only way to check a parser change against
real data the same day:

```bash
python -m ad_journal.tools.replay_statement            # every kept statement
python -m ad_journal.tools.replay_statement Main-query # one, by its label
```

runs the kept statement through the same checks and the same ingest as a
sync, into a database that exists only in memory, and prints counts and
shapes: no trade data. It never contacts IBKR and never touches the real
database (tests/test_expirations.py::test_the_replay_reports_counts_from_the_kept_statement).

### Ingesting a kept statement after a fix

When a sync refuses a statement because of something the parser got
wrong, the statement is kept, with the request and arrival times of the
fetch that brought it. After the fix:

```bash
python -m ad_journal.tools.replay_statement LABEL        # prove the fix, in memory
python -m ad_journal.tools.ingest_kept_statement LABEL   # apply it
```

The second runs the same function a live sync runs on a statement it
has fetched -- every check, the clock bracket from the recorded times,
the ingest -- and records a sync run marked as ingested from a kept
statement, linked to the run that fetched it when that run is in this
database (tests/test_kept_ingest.py::test_a_kept_statement_is_ingested_after_a_fix).
It is not a way around a refusal: tamper with the recorded times and the
statement is refused as cached, as live
(tests/test_kept_ingest.py::test_the_bracket_is_measured_from_the_recorded_times).
It refuses a statement this database already ingested
(tests/test_kept_ingest.py::test_an_ingested_statement_is_refused_a_second_time).
A cached copy of the kept statement fetched later no longer replaces the
first fetch's facts
(tests/test_kept_ingest.py::test_a_cached_copy_does_not_overwrite_the_first_fetchs_facts)
-- before that rule, a retry overwrote them, and a statement kept then
can no longer be ingested this way: its facts are the cached retry's.

### Expirations, and what is untested

IBKR reports an option expiration twice: in Trades, as a closing row at
price zero carrying the notes code `Ep` and IBKR's own time, and in the
Option Exercises, Assignments and Expirations section. The first real
statement had expirations, each reported both ways, and the
application ingested both: the Trades row closed each position, the
other opened a phantom short behind it. The Trades row is now the
expiration; the OptionEAE row is used only for a contract and date with
no `Ep` row, and is otherwise counted as a skipped duplicate
(tests/test_expirations.py::test_the_trades_row_is_the_expiration_and_optioneae_is_not_counted_twice).

Beneath that rule sits an invariant that does not depend on it: **an
expiration can only close a position.** After every ingest, a trade
whose opening execution is an expiration refuses the whole sync, rolled
back, as `expiration_opens_position`
(tests/test_expirations.py::test_an_expiration_that_would_open_a_position_refuses_the_sync).
The dedupe fixes one way of breaking it; the invariant catches the next.

**Exercises and assignments are untested against real data.** The same
section reports them, and the first real statement had none. Whether
they are also reported twice, and what their Trades rows look like, is
unknown, so the dedupe is scoped to expirations and nothing is guessed:
OptionEAE exercise and assignment rows are skipped and counted on the
run (`skipped_eae_not_expiration`), so one arriving is visible. Every
skip has a reason and a count on the run
(tests/test_expirations.py::test_skipped_rows_are_counted_by_reason).

A correction: an earlier change moved OptionEAE expirations from
midnight to the session close, on the reasoning that midnight sorted
each expiration before "a fill on its expiry date" and so mispaired
every one. Those fills were the `Ep` rows -- the same expirations. The move
changed when the duplicate opened its phantom short, not whether it did.

### A misconfigured query is refused, not synced empty

Twice a query configured differently from what this application reads
produced a valid statement, a successful sync and an empty journal:
once missing a section, once -- a second Activity query --
missing the fields that identify a fill. Both are refused now, as one
class.

**Required fields.** Every Trades row of an option or a stock must carry
a trade or execution ID, the contract ID, the account, date/time,
quantity, price, the open/close indicator and the notes/codes; option
rows also the multiplier. OptionEAE rows must carry the contract ID, the
account, the date, the transaction type and the quantity. A statement
whose rows lack any is refused as `statement_fields_missing`, naming each
by Client Portal's label as best known and by the attribute the
statement carries, which is exact
(tests/test_statement_fields.py::test_missing_fields_are_refused_and_named).
Present is the test, not non-empty: IBKR writes a selected field with no
value as an empty attribute.

**The backstop.** Field lists drift. Independently of any list: rows
present and not one readable is refused as `statement_unreadable`, never
synced as a quiet day
(tests/test_statement_fields.py::test_rows_with_none_readable_are_refused).
A statement only partly unreadable is ingested, and the count of rows
skipped is on the run, in the sync response, in the log line and in the
sync status the interface reads, so a rising number is visible
(tests/test_statement_fields.py::test_partly_unreadable_is_ingested_and_counted).

### Positions opened before the statement window

A statement covers a rolling window -- "Last 365 Calendar Days" for the
account this was measured on. A stock bought before the window and sold
inside it appears only as its sale, which IBKR marks closing (`C`) and
reports with its realised P&L (`fifoPnlRealized`). Those sales were
once read as opening shorts.

A fill IBKR marks closing, arriving while the position is flat, is now
recorded as a close of a position opened before the window: kept, with
IBKR's realised P&L on the execution, part of no trade -- so outside R,
expectancy and every per-trade statistic -- and counted on the run as
`closes_before_window`. No entry is invented for it
(tests/test_pre_window_closes.py::test_a_closing_sale_with_nothing_open_is_a_close_before_the_window).
That realised P&L is stored and not yet shown anywhere in the interface,
so **the daily calendar understates the days those closes fell on**: a
position bought before the window and sold inside it shows no P&L on
its sale date, though IBKR's statement and account history do. They sit
at the start of the window, about a year back, so the difference is
small -- but reconciling the journal against IBKR will find it, and it
is this, not lost money.

**An option bought before the window and expired inside it** appears
only as its expiration -- first met on a real statement, which the
expiration invariant refused. It is a
close before the window too, under a narrower rule than a fill's,
because expirations are where double-reporting showed: it must be
IBKR's own Trades `Ep` row marked `C`, never an OptionEAE fallback, and
no execution stored for the contract may have opened a position -- each
earlier one, if any, a close before the window itself. A position
bought before the window, partly sold inside it and expired inside it
is therefore accepted, while a duplicate expiration after a real
opening fill is still refused
(tests/test_window_edge.py::test_a_partial_position_sold_and_expired_inside_the_window,
tests/test_window_edge.py::test_a_duplicate_expiration_after_a_real_position_is_still_refused).

**What else belongs to this class, and what is measured.** Measured on
real statements: stock sold inside the window and an option expired
inside it. Tested, not yet seen for real: a
short opened before the window and bought back inside it. **Untested
against real data:** an exercise or an assignment of a pre-window
option -- the statements so far contain neither, so how their Trades
rows look is unknown, though their closing option leg falls under the
fill rule; a cancellation (`Ca`) of a fill outside the window; an
OptionEAE expiration with no `Ep` row for a pre-window position, which
is refused rather than guessed at; and transfers and corporate actions,
whose sections the query does not select at all, so a position moved or
split by one would not reconcile.

Behind that, an invariant like the expiration one: no trade may be
opened by a fill IBKR marks closing. It is checked after every ingest
and refuses the sync if broken
(tests/test_pre_window_closes.py::test_a_trade_opened_by_a_closing_fill_refuses_the_sync).

**Only options and stocks are read.** A Trades row with any other
`assetCategory` is counted on the run (`skipped_unsupported_asset`) and
not ingested. The first real statement had currency conversions
(`CASH`), which were read as stock and became an open short
(tests/test_pre_window_closes.py::test_a_currency_conversion_is_counted_not_traded).

### Rate limits

IBKR allows **one request a second and ten a minute per token**, and
answers past that with `1018`. The client spaces every request it sends
at least two seconds apart and at most six to the minute, across
fetches; a resume waits fifteen seconds before its first poll; and the
backoff between polls grows to sixty seconds, so five minutes of a slow
generation costs about a dozen requests
(tests/test_flex_pacing.py::test_no_two_requests_are_closer_than_the_gap,
tests/test_flex_pacing.py::test_no_minute_holds_more_than_the_budget,
tests/test_flex_pacing.py::test_a_resume_waits_before_its_first_poll).
The 1018 that prompted this came from a resume's first poll 0.2 s after
the previous run's last one.

IBKR's error codes are grouped by what an operator does about them, and
each group is reported as itself: `auth_rejected` (the token, its IP
restriction or the account), `rate_limited`, `reference_invalid`,
`broker_busy` (IBKR's "try again shortly" family) and `query_rejected`
(tests/test_flex_pacing.py::test_every_documented_code_has_one_group).
1018 was once in the "auth" group, so a rate limit read as a rejected
token. A rate limit or a busy broker never drops a parked request: that
is when a later retry is right
(tests/test_flex_pacing.py::test_a_rate_limit_or_a_busy_broker_keeps_the_parked_request).

### When to sync

Every run that receives a statement generated for its own request
records how long it took (`statement_wait_seconds`) and the New York
minute of day it asked (`requested_new_york_minute`); a cached copy
records neither
(tests/test_pre_window_closes.py::test_a_fresh_statement_records_how_long_it_took_and_when).
Observed so far: from about ten seconds to more than five minutes,
depending on the hour asked. Two samples are not a schedule; a few weeks
of these rows will be.

### One fresh statement a day

**IBKR generates one fresh Flex statement per query per day, for the
first request after its overnight rebuild, and serves a cached copy of
it to every request after that.** The token is a once-daily resource:
whatever touches the query first -- a scheduler, a probe, a manual
`curl`, a diagnostic script -- consumes the day's fresh statement.

What was observed, against the live service, on one account with a
"Last 365 Calendar Days" Activity query:

| Request | Result |
| --- | --- |
| first of the day | fresh: a few `1019` (not ready), then the statement; `whenGenerated` seconds after our request |
| ten more over the next two hours, across UTC midnight | the same statement every time: same reference code, same body, same `whenGenerated` (nearly three hours old at the last), no `1019` on any |
| first of the next day | fresh: many `1019`, then the statement; `whenGenerated` about four minutes after our request |
| the next request | that statement again, minutes old |

So: a new `SendRequest` does not force regeneration; a cached copy is
indistinguishable from the original except by its age; the cache
survived UTC midnight and was gone by the next morning; and
generating a fresh statement has taken up to four minutes, which is why
`FLEX_BACKOFF_MAX_SECONDS` should be at least 300 for this query. Two
days of observation, one account: the exact rebuild time is not known.

**A second query ID gets its own generation.** Measured once:
with the first query's statement for the day already used, a second
Activity query on the same account and token generated a fresh statement
of its own -- seven `1019`, then a statement whose `whenGenerated` was
52 s after that request, where every cached copy observed came back at
once. What was measured is a *different* query ID, not an identical
one: the second query was meant to copy the first and did not -- its
statement had neither a Trades nor an Option Exercises, Assignments and
Expirations section. Whether an exact copy behaves the same is
expected but unmeasured. A spare query is a way back when the day's
statement has been consumed, provided it really is a copy; a sync now
refuses a statement missing either section and names which
(tests/test_statement_sections.py::test_absent_sections_are_refused_and_named).

A cold statement can take longer than `FLEX_BACKOFF_MAX_SECONDS`. The
same second query's first request gave up after 300 s and twenty-four
`1019`; whether that generation ever finished is not known. A sync that
times out keeps the request it was given and the next sync within 30
minutes of it resumes that request instead of sending a new one, so the
statement it collects is the one it asked for and the clock check is
measured from the original request (tests/test_statement_clock.py::test_a_timed_out_sync_is_resumed_and_recorded_as_a_resume).
The run records that it was a resume and whose request it resumed. The
reference code that makes this possible is kept in memory only and
handled like the token (tests/test_flex_client.py::test_the_reference_code_is_handled_like_the_token).
**Measured once against IBKR**: a cold statement for a
second query took 622 s from the request, over three sync runs -- two
timeouts, then a resume that collected it -- with one `SendRequest`
among 28 requests and no rate limit. Once is not a guarantee, but the
path has run against the real service.

If the process restarted in between, there is nothing in memory to
resume, and the next sync sends its own request -- which IBKR answers
with the statement the earlier one started, dated before the new
request. That statement is **recovered** when the earlier run never
received a statement of its own (it timed out, was rate-limited, or
found IBKR busy) and its request is no more than 45 minutes old: the
clock check is measured from the earlier run's persisted request time
instead, and the run records which run's request it answered
(tests/test_recovery.py::test_a_statement_an_earlier_run_never_received_is_recovered_after_a_restart).
No reference code is stored for this; the request time is enough.

The cost is a wider bracket, and 45 minutes is chosen from what it
guards against: a zone one hour west of the truth -- the direction that
reads every fill late -- could only pass a bracket at least 58 minutes
wide, so at 45 the clock check alone still rejects every whole-hour
error (tests/test_recovery.py::test_a_whole_hour_zone_error_cannot_hide_inside_the_window).
Smaller errors are the session check's, which a recovered statement
still has to pass (tests/test_recovery.py::test_a_recovered_statement_still_meets_the_session_check).
Past 45 minutes the statement is refused as `statement_from_earlier_request`
or `statement_cached`, naming the run that asked
(tests/test_statement_clock.py::test_a_late_statement_from_an_earlier_run_is_named_as_that_runs).

What the application does about it. A statement whose `whenGenerated`
predates our request is not one this sync can vouch for, so -- unless it
is recovered as above -- it is refused and nothing is ingested
(tests/test_statement_clock.py::test_a_sync_served_a_cached_copy_ingests_nothing).
When it also arrived without a single `1019` -- the signature of every
cached copy observed -- the run records `statement_cached` as its error
code and as its own column, with the number of not-ready replies beside
it, and the response and the log say in words that the day's fresh
statement has already been used (tests/test_statement_clock.py::test_a_cached_copy_is_named_as_one).
Dated before the request but made to wait for, it is not called cached:
it is an earlier run's statement finishing late, named as that run's
when one of ours asked before it was generated, and otherwise reported
as of unknown cause -- something outside this application requested it,
or the zone is set east, and nothing here can tell which
(tests/test_statement_clock.py::test_a_fresh_statement_dated_before_the_request_is_not_called_cached).

Refusing a cached copy costs nothing in steady state: it is, byte for
byte, the statement the day's first sync already ingested. Schedule one
sync a day, after the rebuild, and let nothing else request the query.

## Logs, and what is in them

Six rounds of work went into what this application writes. The database
writes a log too, and for six rounds nobody read it.

**PostgreSQL, as shipped.** Stock settings log every failing statement
with its values inlined, and every `CHECK` or `NOT NULL` violation with
`DETAIL: Failing row contains (...)` -- every column of the row. The
ordinary duplicate-name conflict wrote the playbook name there once per
attempt. `docker-compose.yml` starts the database with
`log_error_verbosity=terse` and `log_min_error_statement=panic`, which
keeps the `ERROR` line naming the constraint and drops the values. That
is the same policy the application applies to exceptions: keep the name,
drop the values. Verified against a real server, and enforced by
tests/test_database_log.py, which reads the log file the server writes.

**Retention.** Both services log through Docker's `json-file` driver,
whose default is unbounded -- a log nothing bounds is a disk that fills.
Each is capped at five files of ten megabytes. Those logs live wherever
Docker keeps them on the host and are removed with the containers;
nothing in this application rotates or ships them anywhere.

**If you put a reverse proxy in front of this, its access log is yours
to configure and yours to bound.** Nothing in this repository starts one
-- the compose file has two services and both are accounted for -- so
none of the above applies to it. A default nginx or Caddy access log
records the request line of every request. This application keeps
identifiers out of URLs for that reason, but a proxy will also log
`Referer` and `User-Agent` by default, and it will do so on whatever
retention you leave it with. Decide both deliberately:

- turn the access log off, or point it somewhere with a retention you
  have chosen;
- do not add request bodies or query strings to its format;
- bound it, the way the two services here are bounded.

## Auditing before publication

```bash
python tools/audit.py
```

Checks the tracked tree for contaminated content, local paths, exception
text reaching a response, seed data in migrations, unpinned images,
personal detail in commit metadata, and unexpected files, and enumerates
every route with its authentication status. Each check prints how much
it examined as well as what it found.

A check that *cannot* run is reported as a failure, not a note. The
tool's own behaviour is tested in `tests/test_audit_tool.py`, which runs
it against a throwaway repository carrying a planted violation of each
kind, and against one that is not a repository at all.

### Publishing

Commit metadata carries no personal detail: author and committer are the
same noreply address, both timestamps are `+0000`, and the audit fails
the run over either. `git commit --amend --date=` sets the author date
alone, which is how a local `+0200` offset reached a commit that had
been checked -- the audit caught it, and a rewrite with both
`GIT_AUTHOR_DATE` and `GIT_COMMITTER_DATE` fixed it.

**The public remote is never force-pushed.** Once a commit is published,
someone may hold it. Rewriting the branch under them replaces history
they have with history they do not, and nothing they run will say so.
Before publication the public tree was one curated commit, amended each
round; after publication that stops, and a change is an ordinary commit
on top. A fix made in the open is a commit, not a redaction.

Before any push, the documented setup is run against a fresh clone:

```bash
python tools/stranger.py
```

It clones from git rather than copying a working tree, and that is the
point rather than a convenience. A check run against the working tree
sees files that are present but not added; a clone sees exactly what was
committed. The two differed by one `git add` once, and a "clean checkout,
exit 0" that had been reported was measured against a file the clone
would not have had.

The scanner's machinery is proven by `tests/test_contamination_scanner.py`
against fingerprints built at runtime from invented prose, so it needs
nothing external and cannot skip. To additionally run the guard against
the real source design, point `AD_JOURNAL_MOCK_PATH` at it:

```bash
AD_JOURNAL_MOCK_PATH=path/to/source-mock.jsx pytest tests/test_no_contamination.py
```

That variable was undocumented for two rounds, which meant the check it
gates had never run anywhere.

The contamination guard needs a fingerprint file, which is deliberately
not committed:

```bash
python tools/contamination/fingerprint.py path/to/source-mock.jsx
```

## The rule

Every claim in a README, a docstring or a comment names the test that
enforces it. If no test enforces it, the claim gets deleted rather than
softened.

`tests/test_claims.py` is the static half: it fails if a security bullet
has no test named against it, if a named test does not exist, or if an
`Enforced by` reference in a docstring has gone stale.

A fourth clause, from three bugs introduced by this round's own fixes:
**when you change a configuration defence, verify the change moves
behaviour in the direction you intended by observing output, not by
reading the setting back.** All three read correct and behaved wrong.

  - Pinning the database driver's logger to `INFO` did not quieten it.
    It switched statement logging *on*: that logger emits every
    statement at `INFO` and was silent only because its level was
    unset. A one-line fix for a leak was one line from being one.
  - The cap on concurrent verifications was a module-level
    `asyncio.Semaphore`, which binds to the first loop that awaits it
    and raises on the second. Process-global state created at import
    time, behaving differently from what its name implies -- the same
    shape as an ORM listener registered against a class rather than a
    factory.
  - `logging.basicConfig` does nothing at all when the root logger
    already has a handler, so `LOG_LEVEL` was silently ignored on every
    path where a server, a harness or an embedder configured logging
    first. Nobody was looking for that, because the setting read back
    correctly.

A third clause, from a `]` in a playbook name: **a test input standing
in for user data carries hostile characters by default.** Brackets,
quotes, newlines, backslashes, per-cent signs, non-ASCII. The redaction
filter survived seven hundred tests and a hundred mutants with a
truncation bug in it, because every canary in the suite was
bracket-free: they proved the filter was reached and none proved it
worked. `tests/hostile.py` holds the default input; plain text is the
special case and needs a reason.

A second clause, learned from the eleven defences a mutation run found
standing on nothing: **at least one test has to reach a defence by the
default path.** Every one of those eleven survived because every test
constructed the case the same way -- the environment default survived
because every test set the variable explicitly, and the database
constraints survived because the test read the schema back from the
committed migration rather than from the models that declare it. A
defence exercised only through a configured path is a defence nobody
has tried the way it will actually be met.

```bash
python tools/mutate.py
```

is the other half. It removes one defence at a time -- the containment
check, the body ceiling, a floor in the route audit, the conditional in
the seal -- and runs the suite against each. A survivor is a guarantee
with nothing behind it, whatever the prose says, and the run is expected
to end with none.

### A check over a file parses structure, not text

Any check that reads a configuration or build file strips comments
first, and carries a control proving it reads past them.

This has been got wrong twice. A Dockerfile check asserted its flags
appeared anywhere in the file, and the comment explaining the flags
satisfied it. Three rounds later a compose check asserted
`log_error_verbosity=terse` appeared in the service block, and the
comment explaining that very setting satisfied it -- so a mutant that
changed the setting to `default` survived a full run of 190 mutants.
The second was written by the person who fixed the first.

The shape is worth stating: **the better the comment, the more reliably
it satisfies a check that reads comments.** A thorough explanation of a
setting contains the setting, so the more carefully a change is
documented the less its check is testing.

`tests/reading.py` is the one implementation, and
tests/test_reading_past_comments.py sweeps the suite for modules that
read such a file without it -- each is either using it or carries a
written reason. Its own detector strips comments too, because the first
version flagged three modules for mentioning a filename in a docstring.

### When a lower layer has to signal upward

It selects from a set this application owns. It never carries text.

Two places needed this and both arrived the same way. A constraint name
is read from the driver's structured attribute and then checked against
the names `Base.metadata` declares -- so what comes out is a member of a
set fixed when the process starts, whatever a driver says. The seal's
database trigger needs to tell the route layer that it fired, and does
it with a token from `RECOGNISED_MARKERS`: the check is "does one of our
own fixed strings appear", and the answer is a member of that set or
nothing.

The difference from extraction is the whole point. An extraction returns
whatever was there, so its output is decided by its input -- which, for
anything touching a row, is text somebody typed. A membership test's
output is decided by the set. An attacker can put `constraint
"anything"` in a playbook name; they cannot put a name into
`Base.metadata`.

Enforced by tests/test_whitelist_only.py, which feeds both paths values
crafted to defeat them.

### Measurement instruments need their own controls

While measuring whether SQLAlchemy escapes a newline in its parameter
block, the measurement script asked the wrong question: the shell
collapsed a doubled backslash, so the check tested for a real newline
rather than the two characters backslash and `n`, and answered "neither
form is present" about a string that plainly contained one. That is the
same class of defect as the `!r` in the fixtures it was written to
investigate -- an instrument that quietly reports about something other
than what it was pointed at.

The habit that catches it is the one the tests use: every measurement
gets a control that must come out the other way. If a probe cannot be
made to fail, it is not measuring.

And a control has to share an implementation with the thing it checks.
The guard against `!r` had its filter written out twice -- once in the
check, once in the control proving the filter rejects anything -- so a
mutation of the check left the control passing and the mutant survived
twice. Two copies of a rule are two rules, and the second one is the
one nobody maintains.

A sweep that approves too much is the same defect wearing the other
face. The engine-coverage sweep treated a module as an enclosing scope,
so a single `install()` anywhere in a file marked every engine in that
file as covered -- including engines built deliberately without one. It
went unnoticed until a new test added an `install()` call to a file
that had an excused site in it, and the excuse became redundant. A
check that cannot fail and a check that passes everything look
identical in a green run. Enforced by
tests/test_every_engine_is_covered.py::test_the_scanner_resolves_a_renamed_import,
whose control now includes a covered and an uncovered engine in one
file.

That is a check now, not a habit: any module carrying a floor, a
ceiling, a cap or a pinned literal must be one the mutation tool never
deselects, and
tests/test_floors_that_must_not_stand_down.py::test_no_floor_lives_in_a_module_the_tool_stands_down
fails if one appears in a module it does. Three demonstrations in one
session that neither a written rule nor a careful reader is enough: the
third was the bound pinning itself, sitting in the deselected module
with the rule about it written in the same file.

The same shape appears wherever a defence has more than one half. The
exception type that refuses a chained cause does it with a getter that
hides and a setter that discards; mutating either alone changes
nothing, because each makes the other irrelevant. A mutant aimed at
half of a defence tells you nothing about the defence, and it took
three attempts at that one mutant -- each failing differently -- before
it could be killed at all.

### A callback that can raise is a defence that can decline

Every callback this application hands to something else has a fallback
behind it that does less, and the fallback runs when the callback
raises. What each fallback actually does was read out of the library
rather than inferred from the symptom -- see the correction below for
why that distinction earned its own section.

- A SQLAlchemy `handle_error` listener. From `engine/base.py`: the
  dispatch loop catches `Exception` from a listener, assigns it to
  `newraise`, and the function ends `raise newraise ... from e`. So a
  listener that raises replaces the failure with its own and attaches
  the original -- the one carrying the row -- as `__cause__`. A
  `BaseException` is not caught there at all and propagates with the
  original as `__context__`. Both put the row in a rendered traceback;
  measured against a real PostgreSQL server, with the `DETAIL:` line
  in the output.
- `sys.excepthook` -- the interpreter prints `Error in sys.excepthook:`,
  then the hook's failure, then **the original exception**. Measured:
  the row was in the output. A hook that can fail is worse than no
  hook, because it looks installed.
- `threading.excepthook` -- the same, on a worker thread, through a
  separate C builtin.
- A `logging.Filter` -- an exception propagates out of the
  `logger.error(...)` that invoked it, so the caller fails and whatever
  catches *that* logs it by a route the filter never saw.
- A Starlette exception handler. From `_exception_handler.py`: the
  handler is called outside the `try`, so its own exception propagates
  and the original is *not* re-raised. `ServerErrorMiddleware` then
  renders the handler's failure instead of the one being handled.

So each of them yields the safe answer on failure and none of them may
propagate: the filter blanks the record it could not clean, the hooks
write a fixed line, the catch-all answers 500 without its log line, and
the handler that decides 409-or-500 answers 500 when the decision
fails. Every one of those is the direction that refuses rather than the
direction that admits.

The listener's boundary is `BaseException`, not `Exception`.
`KeyboardInterrupt`, `SystemExit`, `MemoryError` and the
`CancelledError` an async request receives when a client disconnects
all sit outside `Exception`, and the last two arrive by themselves. The
read of `context.original_exception` and the construction of the
replacement are both inside the block, because an attribute that raises
and a constructor that fails are each a way to leave the block early.
The empty replacement is built once at import: the path it serves is
one where something unanticipated has already failed, `MemoryError`
included, and allocating is what would fail next. Its traceback is
cleared before it is returned -- without that, measured, the frames of
every previous degraded failure stay attached to the shared object and
the chain grows one frame per failure.

One of those four guards is worth less than it looks, and a mutant said
so: a failure in the handler that decides 409-or-500 changes the
response not at all, because Starlette's own error middleware holds the
same catch-all and answers identically. What it changes is the log,
which otherwise names the code that was deciding how to answer rather
than the failure the request hit. The guard stays, the test asserts the
thing that actually differs, and the difference between those two is
the reason the mutant was run rather than the reasoning trusted.

Enforced by tests/test_callbacks_never_decline.py, which puts each
callback into the failing state and reads what comes out, and whose
sweep walks each module's syntax tree for registration sites -- calls,
decorators and assignments alike -- and fails if one is registered with
no recorded decision about what happens when it raises. The sweep
parses rather than searches: a commented-out `event.listen(` inflated
the first version's count, which is this page's other recurring defect
arriving for the third time.

### The mechanism, after three wrong explanations

The symptom: a seal or constraint violation arriving as a raw
`sqlalchemy.exc.IntegrityError` with the row in its message, about one
full suite run in three at first and one in twenty later, always on
PostgreSQL, never on SQLite, across three different tests. It was read
as a flaky test for three rounds.

**Two explanations were published here and both were wrong. Both are
retracted.**

The first said `_replace` was raising and that SQLAlchemy treats a
listener that raises as one that declined, re-raising the original.
Reading `engine/base.py` settled that it cannot: a raising listener has
its own exception raised with the original attached, while a bare
`IntegrityError` comes from the `elif should_wrap` branch, reached only
when no listener returned anything.

The second said the cause was unconfirmed and offered "a transient
connection to the temporary server" as the standing hypothesis. That
was not a mechanism, and it was wrong too.

**The cause, measured.** `install` verified nothing. It asked
`event.contains` whether the listener was already attached and, on a
True answer, returned without attaching anything. An instrumented
postcondition caught it on its first full run:

```
contains_before=True   contains_after=True   listen_called=False
has_events=False       attached=0
registry_size=308      gc_counts=(504, 0, 7)
```

`contains` said the listener was present on a fresh engine whose
dispatch was empty. SQLAlchemy files a registration under
`(id(target), identifier, id(fn))` -- two memory addresses -- and
clears it through a weakref callback on the dispatch collection. An
engine holds reference cycles, so that callback waits for the **cyclic**
collector rather than running at `dispose()`. Between a dispose and the
next collection, a dead engine's key is still in the registry answering
for its address, and whatever the allocator puts there next inherits
the answer. `gc_counts` shows generation 0 at 504 with generation 2
nearly empty: the backlog, mid-run.

Measured directly, and it is the same on both dialects:

| after | key in the registry |
| --- | --- |
| `dispose()` and dropping the reference | **present** |
| `gc.collect()` | gone |

So the earlier claim here that "SQLite engines form no cycles" was also
wrong, and is retracted. The key survives on SQLite too. What differs
is how often an address is reused inside the window: the PostgreSQL
path in this suite builds an engine per test against an isolated
database, and the collision landed there. Why it never landed on SQLite
is **not measured**.

An address collision cannot be forced on demand -- with the collector
disabled nothing is freed at all, so nothing is reused; measured at
20000 engines with the registry growing from 6 to 40006 and no
collision. The reproduction therefore constructs the state a collision
produces: a live engine whose key is already in the registry while its
dispatch is empty. On the old logic that fails every time rather than
one run in twenty.

**The fix** is the postcondition, and it stays whatever the cause.
`install` decides from `dialect.dispatch.handle_error` -- the list the
dispatch loop actually reads -- and then checks that the listener is
there. If it is not, it raises, and the application refuses to start
rather than running its lifetime without its primary defence. It does
not retry: a retry would make the symptom go away and take the cause
with it.

**Reachability, measured rather than reasoned.** The condition needs
two engines installing in one process, because the key holds the ids of
both the engine and the function; with only one engine there is no
earlier key to survive.

| path | engines installing per process | how established |
| --- | --- | --- |
| The Dockerfile's CMD: `uvicorn --factory`, no reload, no workers | **1** | ran the lifespan and counted |
| `uvicorn --reload` | 1 per process; a reload is a new process | uvicorn `basereload.py` calls `get_subprocess` |
| `uvicorn --workers` / gunicorn | 1 per worker process | uvicorn `multiprocess.py` uses `multiprocessing` |
| `alembic upgrade head` as the README and compose run it | 1, in its own process | a separate command; no entrypoint script combines them |
| `create_app` twice in one process | **2** | measured |
| This test suite | many | measured: registry at 308 mid-run |

So on every shipped path a process builds one engine, and the defect
was **not reachable there**. It was reachable in this suite, which is
where it was found, and in any workflow that builds a second engine in
one process -- a REPL, a script that migrates and then serves, an
embedding host. Those are not enumerated here and are unmeasured.

Enforced by tests/test_whitelist_only.py::test_install_refuses_when_the_listener_does_not_take,
::test_install_attaches_when_a_surviving_key_holds_a_reused_address and
::test_a_registration_key_outlives_the_engine_until_a_cyclic_collection.

### Two runs of the same tree that disagree are a finding

Not noise, not a race to be re-run until it agrees.

The listener above was invisible for three rounds because its symptom
was intermittent, and intermittent results were being treated as a
property of the harness rather than as evidence about the program. The
run that finally exposed it was two checkouts of the same commit
disagreeing about one mutant: same bytes, same tool, opposite answers.
That is not a flake, it is a variable nobody had identified -- here,
whether an exception inside the listener had already fired for some
other reason earlier in the process.

A suite whose disagreements are averaged away reports the average of a
thing it has not understood.

### A figure belongs to the commit it was measured at

A mutation score, a test count, a survivor list: each is a statement
about one tree at one moment. Carrying one forward across a change --
even a change to a README, even a change that "cannot affect it" --
turns a measurement into a recollection.

Twice in one round a figure was nearly reported against a commit it had
not been measured at. Both times the fix was to re-measure, and the
second time the re-measurement found a survivor the first run could not
have seen. Re-measuring is cheap next to reporting a number that is not
true.

### Where a check has to live

Two test modules are about the mutation tool, and they have opposite
requirements. Getting this wrong is not a style question: it produced
one round's worth of void results, and then produced a second, smaller
version of the same error while that one was being fixed.

- **`tests/test_suite_integrity.py` is stood down while a mutant is
  applied.** The tool deselects every module that imports it, because
  such a module reads the tool's own anchors -- and an anchor is absent
  by definition while its own mutant is in place. Checks that are
  *meaningless during a mutant run* belong here: that every mutant's
  anchor still matches, that a declared-equivalent mutant is still
  applicable.

- **`tests/test_mutation_honesty.py` runs during a mutant run.** It
  loads the tool by file path rather than importing it, so the
  deselection does not catch it. Checks that *must not stand down
  exactly when they matter* belong here: the suite-size floor, the
  module-mark reader, the equivalent-mutant classifier.

Put an applicability check in the second module and it fails for every
applied mutant, reporting a kill that proves nothing -- which is the
round-two finding one level out. Put a floor in the first module and it
disappears at the only moment it could fire, which is what let a
hollowed-out suite report success. A check that cannot fail and a check
that is not running look identical in a green run.

Two mutants are recorded as **equivalent**: a keyword argument the
pinned SQLAlchemy ignores, and a rollback the session dependency
performs anyway. Each carries the measurement that established it, each
is re-run every time, and the run fails if one is ever killed -- a
declaration can only be wrong in the direction of being found out. The
list is capped at four by a test, because past two or three it stops
recording redundancy and becomes a way to hold the survivor count at
zero.

## Verification

Every row names the test that executed it, or says plainly that nothing
did. "Executed by the test suite" is not a test, and for two rounds that
was what most of this table said.

| Area | Status |
| --- | --- |
| The seal, through all three layers | tests/test_intent_seal.py |
| The API surface, including reviews | tests/test_api.py |
| Statement parsing, trade building, intent matching | tests/test_ingest_and_matching.py |
| PostgreSQL: migration, native enums, PL/pgSQL trigger, seal race under MVCC | executed against a real server: tests/test_postgres.py |
| Static containment against a directory junction | executed on Windows: tests/test_static_containment.py::test_a_directory_junction_out_of_the_root_is_contained |
| Static containment against a POSIX symlink | **not executed here.** Runs on Linux, skipped on Windows, which requires a privilege: tests/test_static_containment.py::test_a_symlink_out_of_the_root_is_contained |
| Interactive API documentation | tests/test_auth_guard.py::test_startup_refuses_if_documentation_is_mounted_while_disabled |
| Bound parameters never reaching a log, on uvicorn's own handlers | tests/test_log_redaction.py::test_uvicorns_handler_does_not_write_bound_parameters |
| Sign-in surviving a sustained wrong-password attack without locking out | tests/test_login_limits.py::test_the_owner_can_sign_in_after_the_limit_is_reached |
| The interface fetching nothing from another origin | tests/test_frontend_assets.py::test_no_frontend_source_fetches_from_another_origin |
| The dependency lock covering the transitive tree | tests/test_dependency_lock.py::test_the_lock_covers_the_transitive_tree_not_only_the_direct_names |
| The pre-publication audit's own behaviour | tests/test_audit_tool.py |
| Every stated guarantee having a test behind it | tests/test_claims.py, and `python tools/mutate.py`, which removes each defence in turn |
| What the mutation score does not speak to | **not covered.** A line trace of the whole suite over `backend/ad_journal` found 278 lines that never execute. Most are correctness surface rather than security surface, and they are named here rather than left to be inferred: `services/stats.py` (77 lines), `api/routes/sync.py` (46), `api/routes/trades.py` (36), `db/triggers.py` (13), `flex/parser.py` (11), `api/routes/intents.py` (11), `flex/ingest.py` (10), `api/routes/journal.py` (9). Three mutants in total target those files, so "155 mutants, no survivors" -- **stale: true on 2026-09-15, at the commit that recorded it.** The tool now holds 235 mutants and the full set has not been run since; the time range branch ran only its own 25, all killed, and stopped a full run fourteen mutants in because it takes about four hours. Re-run `python tools/mutate.py` before quoting a whole-suite figure again. Whatever that figure is, it is a statement about the defences that were mutated -- credentials, authentication, row content in logs, containment -- and not about aggregation arithmetic or the sync route. A wrong expectancy number is a bug found by using the application; it is not what any of these audits have been about. |
| A constraint name on a table the schema does not declare | **not reported, deliberately.** A database failure now carries only a SQLSTATE and a constraint name, and the name is accepted only if `Base.metadata` declares it -- which is what stops a value someone typed from arriving in the field advertised as safe. The cost: a failure on a table this application does not own reports no name at all, and on SQLite, which has no SQLSTATE either, it reports nothing beyond `database error`. That is ordinary when writing a fixture against a made-up table; two of this suite's own fixtures had to be changed to use real column names. An anonymous SQLite `CHECK` is the same story -- SQLite reports it by its expression rather than by a name, so nothing lands in the whitelist. Name your constraints. Enforced by tests/test_whitelist_only.py::test_a_sqlite_name_is_kept_only_when_the_schema_declares_it. |
| Bound parameters kept out of driver debug output | tests/test_log_redaction.py::test_debug_logging_does_not_write_row_contents |
| Row content kept out of the log on the dialect that ships | executed against a real PostgreSQL server, whose driver puts the row in `DETAIL:` where neither `hide_parameters` nor the parameter pattern touches it: tests/test_driver_redaction.py |
| A failing migration carrying no row content | tests/test_alembic_engine.py, which runs a real migration that hits a constraint against data already in the table |
| A skipped test counted as a test rather than as a reason | tests/test_skip_ceiling.py::test_many_tests_sharing_one_reason_are_counted_as_many |
| The dependency lock covering both architectures the base image offers | tests/test_dependency_lock.py::test_the_lock_tool_resolves_each_architecture_on_its_own |
| What a wrong password costs the person guessing | tests/test_login_limits.py::test_a_verification_costs_enough_to_price_guessing |
| Redaction against values a person might actually type | tests/test_log_redaction.py::test_every_hostile_shape_is_redacted |
| The built page against the policy that is served | tests/test_csp_enforcement.py |
| Content security policy enforced by a browser | **not executed.** No browser runs in this suite. Eight of the ten directives are evaluated by reading the served header and the page it constrains: inline script, inline handlers and `javascript:` URLs for `script-src`; off-origin references for `default-src`, `img-src` and `font-src`; a `<base href>` for `base-uri`; `<object>`, `<embed>` and `<applet>` for `object-src`; an off-origin `<form action>` for `form-action`; and the reason `style-src` carries `'unsafe-inline'`. The other two cannot be read from a file: `connect-src` is decided when the code runs, and `frame-ancestors` is enforced in the framing site's browser. A violation that only happens at runtime would not be seen -- see tests/test_csp_enforcement.py, whose `test_every_directive_in_the_policy_is_evaluated_against_the_page` fails if a directive is added to the policy and left unaccounted for. |
| The hash-pinned install the image performs | **not executed here.** No container runtime on the development machine; a CI job installs the lock with `--require-hashes` into a clean environment and starts the application from it. |
| Constant-time comparison of the sync secret | **asserted structurally only**, in tests/test_sync_secret.py::test_the_comparison_is_constant_time. Timing cannot be measured reliably in a test suite: a threshold that passes on a quiet machine fails on a loaded one, and a quarantined test enforces nothing. What the code performs is checked; how long it takes is not. |
| The container image build | **not executed.** No container runtime here, so the Dockerfile and the compose file are checked by reading rather than by building: tests/test_repo_hygiene.py. |
| Hardlink redirection inside the static root | **not defended.** A hardlink's real path is the link itself, so containment cannot distinguish it. Not a practical concern for a build-output directory, and recorded rather than papered over. |
| Time range boundaries at local midnight, on both dialects | tests/test_ranges.py::test_the_month_boundary_is_local_midnight_on_both_dialects |
| The range selector, its empty states and the calendar in a browser | **not executed by the suite.** No browser runs here. Checked by hand once, against a seeded SQLite database displayed in `Europe/Berlin`: every preset, a refused custom range, the empty-range state of each view, and the first-run state on an empty database. Then again in `Pacific/Auckland` at an hour when its date was a day ahead of UTC's: the Log intent form, the trade drawer's fill and seal times, the last sync time, and the capped calendar's note in a dark and the light theme. Nothing re-runs that check, so a later change to the interface is unverified until someone looks. |
| The P&L calendar in a browser | **not executed by the suite.** Checked by hand against a seeded SQLite database displayed in `America/New_York`, in all five themes: contrast computed in the page from the rendered colours of every figure on its cell (lowest 4.85:1, Miami's strongest green; Daylight's lowest 5.76:1); no figure overflowing its cell at window widths of 1280, 1100, 768, 600, 500 and 375 pixels, figures shown down to 768 and colour with tooltips below, with a month whose widest figure was `−$23.5k`; a day opening Trades with that day's three trades and the same total; the chip clearing it; month arrows (since removed) stopping at the ends of All time; and a trade at 23:59 New York time on its own day. Nothing re-runs that check. |
| Following the range, opening the trades, the trade list by day, and the journal's day, in a browser | **not executed by the suite.** Checked by hand against a seeded SQLite database displayed in `America/New_York`: each preset drawing the calendar the section above describes, Day with its day outlined and no month arrows anywhere; every kind of panel opened -- two quadrants, a playbook, a state of mind, both sides of the signal comparison, an hour bar, a mistake on the Desk, a calendar day -- each listing the count and total its panel showed, with the chip naming it; the trade list's day headers and overview; the journal picker stopping at today, stepping back, opening a day from the list, and the server answering 422 for tomorrow. In Neon and Daylight. Nothing re-runs that check. |
| The desktop window | **not executed by the suite.** The suite starts the launcher's server and reads its sockets, but opens no window. Opened by hand on Windows 11 (WebView2), against a running preview server, which the launcher reused: the page loaded and signed in, saw exactly `sync` and `auto_sync` on its bridge, called `auto_sync` on its own when it opened, and a sync from the bridge reached the server with the window's session cookie, read from WebView2 although it is HttpOnly; the window carried the AD icon; the launcher's log held neither the secret nor the cookie. A real sync against IBKR from the window has not been run: that spends the day's statement. Shortcuts are documented, not tested. |
| The TWS capture against a real TWS | Run by hand against a live TWS, through `Capturer.run_once`: connected read-only, captured the day's fills, all in Flex's ID shape; TWS named `US/Eastern` in its execution times and its clock read within seconds of this machine's. The suite runs the capture against a fake ib_async that fails on any call outside the allowed four, and the real library against a port that is not TWS: tests/test_capture.py |
| The execution-ID verdict on real fills | **SAME, verified on real fills.** An Activity sync that covered captured fills found every one under its own ID, naming the same contract, quantity and price, with none found only by its attributes and none found neither way, meeting the evidence a final verdict needs (at least ten fills across at least two trading days); the app recorded it as final. So a provisional trade's work carries over by execution ID. The judgement, its recording after a sync and its stopping are executed on fixtures: tests/test_exec_ids.py |
| Flex Web Service over the real network | **executed by hand, not by the suite**, against the live service on one account, over three days. IBKR accepted the POST with the token in the body -- its published interface is a GET with query parameters, and the token was never moved into a URL -- and accepted an IP-restricted token from this machine. The only error code it returned was `1019`, not ready. What it showed about caching, generation time and how it reports expirations is under "One fresh statement a day" and "Expirations, and what is untested". The suite runs against a mock broker built to behave the way the live one was observed to, including answering `1019` before a fresh statement. |

`tests/test_postgres.py` finds a server through
`AD_JOURNAL_TEST_POSTGRES_URL` or a locally installed one, and **skips
loudly** when neither is present rather than passing.

**`AD_JOURNAL_TEST_POSTGRES_URL` is destructive.** Tests against it drop
and recreate tables -- `playbooks`, `intents`, `executions` and the rest
-- without asking. Point it at a database you are willing to lose. The
safe path is `pgserver`, which the dev extra installs: it starts a
server in a temporary directory outside this repository and removes it
when the session ends.

## Licence

Not yet chosen.
