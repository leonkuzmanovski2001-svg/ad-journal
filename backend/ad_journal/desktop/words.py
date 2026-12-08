"""A sync's outcome in plain words, for the desktop app's Sync button.

Built from the sync's response -- its status, its error code, its
counts and the server's own explanation -- and nothing else. Every
`SyncErrorCode` has a sentence here, and a code added later without one
fails tests/test_desktop.py::test_every_sync_outcome_has_words rather
than reaching the window as a raw identifier.

No value from the configuration is ever put in these words: they are
shown on screen and written to the launcher's log.
"""

from __future__ import annotations

from ad_journal.db.enums import SyncErrorCode

# What the person reads and what they can do, by error code. Two
# sentences at most each: the first says what happened, the second
# what to do.
WORDS: dict[str, tuple[str, str]] = {
    SyncErrorCode.AUTH_REJECTED.value: (
        "IBKR refused the Flex token.",
        "The usual cause is a changed IP address: the token only accepts the "
        "addresses listed for it. In IBKR Client Portal, open Performance & "
        "Reports, then Flex Queries, then the Flex Web Service configuration, and "
        "add your current IP address (or remove the restriction); then press Sync "
        "again. If the token has expired, generate a new one there, put it in "
        "IBKR_FLEX_TOKEN in .env, and restart the app.",
    ),
    SyncErrorCode.STATEMENT_CACHED.value: (
        "Today's statement has already been fetched, so IBKR sent a cached copy, "
        "which is refused.",
        "Nothing is lost: the day's fresh statement was used by an earlier sync. "
        "The next one is ready after IBKR's overnight rebuild, so sync tomorrow.",
    ),
    SyncErrorCode.TIMEOUT.value: (
        "IBKR is still generating the statement.",
        "Press Sync again in a few minutes, with this window still open: it "
        "collects the statement already asked for rather than asking again.",
    ),
    SyncErrorCode.STATEMENT_NOT_READY.value: (
        "IBKR had not finished the statement.",
        "Press Sync again in a few minutes.",
    ),
    SyncErrorCode.RATE_LIMITED.value: (
        "IBKR asked for fewer requests.",
        "Wait a minute and press Sync again.",
    ),
    SyncErrorCode.BROKER_BUSY.value: (
        "IBKR is busy and asked to try again shortly.",
        "Press Sync again in a few minutes.",
    ),
    SyncErrorCode.REFERENCE_INVALID.value: (
        "IBKR no longer recognises the request this sync was waiting on.",
        "Press Sync again: the next sync sends a new request.",
    ),
    SyncErrorCode.QUERY_REJECTED.value: (
        "IBKR did not accept the Flex query.",
        "Check IBKR_FLEX_QUERY_ID in .env against the query in Client Portal.",
    ),
    SyncErrorCode.NETWORK_ERROR.value: (
        "IBKR could not be reached.",
        "Check the internet connection and press Sync again.",
    ),
    SyncErrorCode.HTTP_ERROR.value: (
        "IBKR answered with an HTTP error.",
        "Press Sync again later; if it persists, the README's sync section has the "
        "codes.",
    ),
    SyncErrorCode.MALFORMED_RESPONSE.value: (
        "IBKR's answer was not a statement this app can read.",
        "Press Sync again later. Nothing was ingested.",
    ),
    SyncErrorCode.ALREADY_RUNNING.value: (
        "A sync is already running.",
        "Wait for it to finish; its result shows here when it does.",
    ),
    SyncErrorCode.NOT_CONFIGURED.value: (
        "The sync is not configured.",
        "Set IBKR_FLEX_TOKEN, IBKR_FLEX_QUERY_ID and FLEX_STATEMENT_TIMEZONE in "
        ".env, then restart the app.",
    ),
    SyncErrorCode.STATEMENT_CLOCK_UNVERIFIED.value: (
        "The statement's clock did not agree with this computer's, so nothing was "
        "ingested.",
        "Check FLEX_STATEMENT_TIMEZONE in .env and this computer's clock.",
    ),
    SyncErrorCode.STATEMENT_FROM_EARLIER_REQUEST.value: (
        "The statement IBKR sent answers an earlier request, so nothing was "
        "ingested.",
        "Sync tomorrow, after IBKR's overnight rebuild.",
    ),
    SyncErrorCode.STATEMENT_SECTIONS_MISSING.value: (
        "The statement is missing a section this app reads, so nothing was "
        "ingested.",
        "The Flex query is configured differently from what the app expects; see "
        "the README's section on a misconfigured query.",
    ),
    SyncErrorCode.STATEMENT_FIELDS_MISSING.value: (
        "The statement is missing fields this app needs, so nothing was ingested.",
        "Add the named fields to the Flex query in Client Portal.",
    ),
    SyncErrorCode.STATEMENT_UNREADABLE.value: (
        "No row of the statement could be read, so nothing was ingested.",
        "The Flex query's format has changed; see the README.",
    ),
    SyncErrorCode.FILL_OUTSIDE_SESSION.value: (
        "An option fill fell outside the trading session, so nothing was ingested.",
        "Check FLEX_STATEMENT_TIMEZONE and FLEX_OPTION_SESSION in .env.",
    ),
    SyncErrorCode.EXPIRATION_OPENS_POSITION.value: (
        "The statement would have an expiration open a position, so nothing was "
        "ingested.",
        "The statement says something this app does not read right yet; it was "
        "kept for replaying after a fix.",
    ),
    SyncErrorCode.CLOSING_FILL_OPENS_POSITION.value: (
        "The statement would have a closing fill open a position, so nothing was "
        "ingested.",
        "It was kept for replaying after a fix.",
    ),
    SyncErrorCode.UNKNOWN.value: (
        "The sync failed for a reason it could not name.",
        "Press Sync again later; the launcher's log under data/ has the time.",
    ),
}


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def describe(http_status: int, body: dict | None) -> dict:
    """{ok, tone, title, detail} for the window, from one sync's answer."""
    if http_status == 0:
        return _say(False, "The app's server did not answer.", "Close the window and open the app again.")
    if http_status == 401:
        return _say(False, "You are signed out.", "Sign in, then press Sync again.")
    if http_status == 403:
        return _say(
            False,
            "The server refused this app's sync secret.",
            "SYNC_SECRET in .env must be the value the server started with: restart "
            "the app after changing it.",
        )
    refused = (body or {}).get("error") if isinstance(body, dict) else None
    if http_status == 503 and isinstance(refused, dict) and refused.get("code") == "sync_not_configured":
        return _say(
            False,
            "The sync is not configured on this server.",
            "Set SYNC_SECRET in .env, then restart the app.",
        )
    if not isinstance(body, dict) or "status" not in body:
        return _say(
            False,
            f"The sync answered HTTP {int(http_status)} with nothing to read.",
            "Press Sync again later.",
        )

    if body.get("status") == "ok":
        new = int(body.get("executions_new") or 0)
        rebuilt = int(body.get("trades_rebuilt") or 0)
        sealed = int(body.get("intents_sealed") or 0)
        if new == 0:
            title = "Synced. Nothing new since the last sync."
        else:
            title = (
                f"Synced: {_plural(new, 'new fill', 'new fills')}, "
                f"{_plural(rebuilt, 'trade', 'trades')} rebuilt."
            )
        notes = []
        if sealed:
            notes.append(f"{_plural(sealed, 'intent', 'intents')} sealed.")
        skipped = int(body.get("skipped_unreadable") or 0)
        if skipped:
            notes.append(f"{_plural(skipped, 'row', 'rows')} of the statement could not be read.")
        ambiguous = int(body.get("ambiguous") or 0)
        if ambiguous:
            notes.append(
                f"{_plural(ambiguous, 'trade needs', 'trades need')} attention: more "
                "than one intent could match."
            )
        return _say(True, title, " ".join(notes))

    code = str(body.get("error_code") or "unknown")
    title, what_to_do = WORDS.get(code, WORDS[SyncErrorCode.UNKNOWN.value])
    # The server's own explanation, where it gives one, is more exact than
    # the general sentence: it names the run, the minutes, the fields.
    explanation = body.get("explanation")
    detail = f"{explanation} {what_to_do}" if explanation else what_to_do
    return _say(False, title, detail, code=code)


def _say(ok: bool, title: str, detail: str, code: str | None = None) -> dict:
    return {
        "ran": True,
        "ok": ok,
        "tone": "good" if ok else "bad",
        "title": title,
        "detail": detail,
        "code": code,
    }


# ══════════════════════════════════════════════════════════════════════
#  The Sync result, source by source
#
#  What the Sync button did with TWS, with the Activity statement and
#  with the confirmation of TWS's fills -- and, gathered at the end,
#  everything that did not sync: what, why, and what to do about it.
#  Every way a source can skip or refuse has a line here, held by
#  tests/test_sync_report.py. Contracts and times appear, because they
#  are what a person acts on; the result is shown on screen and kept
#  under data/, and never written to the launcher's log.
# ══════════════════════════════════════════════════════════════════════

TWS = "TWS capture"
FLEX = "Activity sync (Flex)"
CONFIRMATION = "Confirmation"

# Why the journal did not take a captured fill (flex.provisional): what
# the line says, why, and what to do. A fill on a covered day is synced
# -- by the statement -- so it is a line, not a thing left undone.
SKIP_WORDS: dict[str, tuple[str, str, str]] = {
    "covered": (
        "skipped: their day is already covered by an Activity statement",
        "the statement's own fills are the record of that day",
        "Nothing: the statement holds them.",
    ),
    "no_side": (
        "skipped: no side (bought or sold) was captured",
        "they were captured before the capture kept each fill's side, and TWS "
        "cannot be asked for it afterwards",
        "Nothing by hand: the Activity statement that covers their day brings "
        "them in. Sync after IBKR's overnight rebuild.",
    ),
    "no_contract": (
        "skipped: TWS never described their contract",
        "the capture asks TWS for a contract it was not told, and has had no "
        "answer yet",
        "Keep TWS running and press Sync again; failing that, the Activity "
        "statement that covers their day brings them in.",
    ),
    "unreadable": (
        "skipped: a time, quantity or price in the capture could not be read",
        "the capture file holds a value this app cannot read",
        "The Activity statement that covers their day brings them in.",
    ),
}

PORT_LIST = "7496, 4001, 7497 and 4002"


def _line(text: str, items: list[str] | None = None, tone: str = "") -> dict:
    return {"text": text, "items": list(items or []), "tone": tone}


def _undone(
    what: str, why: str, todo: str, items: list[str] | None = None, tone: str = "warn"
) -> dict:
    return {"what": what, "why": why, "todo": todo, "items": list(items or []), "tone": tone}


def _number(value) -> str:
    if value is None:
        return ""
    value = float(value)
    return str(int(value)) if value.is_integer() else f"{value:g}"


def fill_item(fill: dict) -> str:
    """'2031-03-13 10:31:05  ZZALFA 310314C00200000  BOT 2'."""
    when = " ".join(str(p) for p in (fill.get("day"), fill.get("time")) if p) or "time unknown"
    contract = fill.get("contract") or "contract not described"
    trade = " ".join(
        str(p) for p in (fill.get("side"), _number(fill.get("quantity"))) if p not in (None, "")
    )
    return "  ".join(p for p in (when, contract, trade) if p)


def _days(fills: list[dict]) -> str:
    days = sorted({str(f.get("day")) for f in fills if f.get("day")})
    return ", ".join(days) if days else "an unknown day"


def tws_section(capture: dict | None, ingest: dict | None) -> tuple[list[dict], list[dict]]:
    """The TWS capture: connected or not, fills captured, ingested as
    provisional, skipped and why."""
    lines: list[dict] = []
    undone: list[dict] = []
    outcome = (capture or {}).get("outcome")

    if capture is None:
        lines.append(_line("Not captured: this app has no capture file configured.", tone="warn"))
        undone.append(
            _undone(
                "Today's fills from TWS",
                "the TWS capture is off: EXEC_ID_CAPTURE_PATH is empty",
                "Set EXEC_ID_CAPTURE_PATH in .env (the default is "
                "./data/tws_fills_capture.json) and restart the app.",
            )
        )
    elif outcome == "no_tws":
        lines.append(
            _line(f"Not connected: nothing answered on 127.0.0.1 at ports {PORT_LIST}.", tone="warn")
        )
        undone.append(
            _undone(
                "Any fills since the last capture",
                "TWS (or IB Gateway) isn't running, or its API is not enabled",
                "Start TWS, log in, and press Sync again. If you have not traded "
                "since the last capture, there is nothing to do.",
            )
        )
    elif outcome == "failed":
        # The failure's class name only (desktop.capture), never its text.
        failed_with = capture.get("error") or "an error"
        lines.append(
            _line(
                f"Connected to port {capture.get('port')}, but the capture did not "
                f"complete ({failed_with}). Nothing new was captured.",
                tone="bad",
            )
        )
        undone.append(
            _undone(
                "Any fills since the last capture",
                f"the capture failed with {failed_with}",
                "Press Sync again. If it fails again, restart the app; "
                "data/desktop.log has the time it failed.",
                tone="bad",
            )
        )
    elif outcome == "busy":
        lines.append(
            _line(
                "Skipped: a capture was already running (the fifteen-minute one); "
                "this Sync used what the journal already holds.",
                tone="warn",
            )
        )
    else:
        fills = int(capture.get("fills") or 0)
        new = int(capture.get("new") or 0)
        lines.append(
            _line(
                f"Connected on port {capture.get('port')}: "
                f"{_plural(fills, 'fill', 'fills')} captured, {new} of them new."
            )
        )
        paper = int(capture.get("paper_skipped") or 0)
        if paper:
            lines.append(
                _line(
                    f"{_plural(paper, 'fill', 'fills')} skipped: from a paper account, "
                    "which no statement of the live account holds. Nothing to do.",
                    tone="warn",
                )
            )

    # What the journal did with the capture file.
    if ingest is None:
        lines.append(
            _line("The journal did not take in the capture: the server did not answer.", tone="bad")
        )
        undone.append(
            _undone(
                "Captured fills not yet in the journal",
                "the app's server did not answer the request to take them in",
                "Press Sync again; if it persists, close the window and open the app again.",
                tone="bad",
            )
        )
        return lines, undone
    status = ingest.get("status")
    if status == "off":
        lines.append(_line("Not ingested: the server has no capture file configured.", tone="warn"))
        return lines, undone
    if status == "busy":
        lines.append(
            _line(
                "Not ingested this time: an Activity sync was running. The next "
                "capture, within fifteen minutes, brings them in.",
                tone="warn",
            )
        )
        undone.append(
            _undone(
                "Captured fills not yet in the journal",
                "an Activity sync was running when they were sent",
                "Press Sync again once it has finished.",
            )
        )
        return lines, undone

    new = int(ingest.get("new") or 0)
    today = int(ingest.get("provisional_today") or 0)
    lines.append(
        _line(
            f"{_plural(new, 'fill', 'fills')} ingested as provisional; today's "
            f"{_plural(today, 'fill is', 'fills are')} in the journal, provisional "
            "until the statement confirms them."
        )
    )
    skipped = list(ingest.get("skipped") or [])
    for reason, (said, why, todo) in SKIP_WORDS.items():
        these = [f for f in skipped if f.get("reason") == reason]
        if not these:
            continue
        items = [fill_item(f) for f in these]
        lines.append(
            _line(
                f"{_plural(len(these), 'fill', 'fills')} {said} ({_days(these)}).",
                items,
                tone="" if reason == "covered" else "warn",
            )
        )
        if reason != "covered":
            undone.append(
                _undone(
                    f"{_plural(len(these), 'TWS fill', 'TWS fills')} on {_days(these)}, "
                    "not in the journal",
                    why,
                    todo,
                    items,
                )
            )
    unknown = [f for f in skipped if f.get("reason") not in SKIP_WORDS]
    if unknown:
        items = [fill_item(f) for f in unknown]
        lines.append(
            _line(
                f"{_plural(len(unknown), 'fill', 'fills')} skipped for a reason this app does not name.",
                items,
                tone="warn",
            )
        )
        undone.append(
            _undone(
                f"{_plural(len(unknown), 'TWS fill', 'TWS fills')}, not in the journal",
                "skipped for a reason this app does not name",
                "The Activity statement that covers their day brings them in.",
                items,
            )
        )
    return lines, undone


def flex_section(
    today_run: dict | None, answer: tuple[int, dict | None] | None
) -> tuple[list[dict], list[dict], dict | None]:
    """The Activity sync: ran, skipped (today's has run) or refused, with
    the reason; the days the statement covered; executions added.

    `today_run` is the status's word on today: the run that decided
    (time, status, error_code, statement_to_date...), the rule's reason
    and the last trading day (services.autosync.flex_decision).
    `answer` is (HTTP status, body) of the sync this press ran, or None
    when it ran none. Every way through says what happened to the
    Activity sync: it is never silent. Returns the lines, what did not
    sync, and the body when the sync succeeded."""
    lines: list[dict] = []
    undone: list[dict] = []
    run = today_run or {}
    at = run.get("time") or "earlier today"
    reason = run.get("reason")
    through = run.get("last_trading_day")

    if answer is None:
        if reason == "covered":
            covered = run.get("statement_to_date")
            lines.append(
                _line(
                    f"Skipped: today's Activity sync at {at} succeeded"
                    + (f" and covered through {covered}" if covered else "")
                    + (f", the last trading day ({through})" if through else "")
                    + ". IBKR sends one fresh statement a day; the next is tomorrow's."
                )
            )
            return lines, undone, None
        if reason == "cached":
            title, todo = WORDS[SyncErrorCode.STATEMENT_CACHED.value]
            lines.append(
                _line(
                    f"Skipped: today's statement was already fetched, and the run at {at} "
                    "was refused because IBKR sent its cached copy. Another try today gets "
                    "the same copy: this cannot succeed until tomorrow, after IBKR's "
                    "overnight rebuild.",
                    tone="bad",
                )
            )
            undone.append(
                _undone(
                    "The Activity statement"
                    + (f" through {through}" if through else ""),
                    "today's statement is spent: IBKR answers every request after "
                    "the first with a cached copy, which is refused",
                    "Nothing today. Open the app or press Sync tomorrow after 11:00.",
                    tone="bad",
                )
            )
            return lines, undone, None
        # A server that said not to run, for a reason this app has no
        # words for: still said, never silent.
        lines.append(
            _line(f"Skipped: the server said not to run it today ({reason or 'no reason given'}).", tone="warn")
        )
        undone.append(
            _undone(
                "The Activity statement",
                f"the server did not run it ({reason or 'no reason given'})",
                "Press Sync again; if it is skipped again, the launcher's log under data/ has the time.",
            )
        )
        return lines, undone, None

    if reason == "retry" and run.get("status") and run.get("status") != "ok":
        earlier, _ = WORDS.get(str(run.get("error_code")), WORDS[SyncErrorCode.UNKNOWN.value])
        lines.append(
            _line(
                f"Ran again: today's run at {at} failed ({earlier}), and a failure does "
                "not stop a retry."
            )
        )
    elif reason == "not_covered":
        lines.append(
            _line(
                f"Ran again: today's success at {at} ended before the last trading day"
                + (f" ({through})" if through else "")
                + "."
            )
        )
    http_status, body = answer
    said = describe(http_status, body)
    if not said["ok"]:
        # What to do is under Not synced; the line says what happened.
        lines.append(_line(f"Refused: {said['title']}", tone="bad"))
        undone.append(
            _undone(
                "The Activity statement",
                said["title"],
                said["detail"] or "Press Sync again later.",
                tone="bad",
            )
        )
        return lines, undone, None

    body = body or {}
    new = int(body.get("executions_new") or 0)
    seen = int(body.get("executions_seen") or 0)
    rebuilt = int(body.get("trades_rebuilt") or 0)
    first, last = body.get("statement_from_date"), body.get("statement_to_date")
    days = (first if first == last else f"{first} to {last}") if first and last else None
    lines.append(
        _line(
            f"Ran: {_plural(new, 'execution', 'executions')} added "
            + (f"covering {days} " if days else "")
            + f"(of {seen} in the statement), {_plural(rebuilt, 'trade', 'trades')} rebuilt."
        )
    )
    if not days:
        lines.append(_line("The statement did not say which days it covered.", tone="warn"))
    elif through and str(last) < str(through):
        lines.append(
            _line(
                f"The statement ends on {last}, before the last trading day ({through}).",
                tone="warn",
            )
        )
        undone.append(
            _undone(
                f"Trades after {last}",
                f"IBKR's statement ends on {last}; it had not yet been rebuilt with "
                f"{through}, or {through} was an exchange holiday",
                "If you traded after that day, press Sync tomorrow after 11:00.",
            )
        )
    sealed = int(body.get("intents_sealed") or 0)
    if sealed:
        lines.append(_line(f"{_plural(sealed, 'intent', 'intents')} sealed."))
    ambiguous = int(body.get("ambiguous") or 0)
    if ambiguous:
        lines.append(
            _line(
                f"{_plural(ambiguous, 'trade has', 'trades have')} more than one intent that "
                "could match, so none was sealed.",
                tone="warn",
            )
        )
        undone.append(
            _undone(
                f"Intents for {_plural(ambiguous, 'trade', 'trades')}",
                "more than one intent could match the same trade, so none was sealed",
                "Open Trades and look at the intents logged for those trades.",
            )
        )
    unreadable = int(body.get("skipped_unreadable") or 0)
    if unreadable:
        lines.append(
            _line(f"{_plural(unreadable, 'row', 'rows')} of the statement could not be read.", tone="warn")
        )
        undone.append(
            _undone(
                _plural(unreadable, "statement row", "statement rows"),
                "they could not be read, so they were left out",
                "The README's sync section says what each field must hold; check the "
                "Flex query in Client Portal.",
            )
        )
    unsupported = int(body.get("skipped_unsupported_asset") or 0)
    if unsupported:
        lines.append(
            _line(
                f"{_plural(unsupported, 'row', 'rows')} of an asset class this journal does "
                "not hold, skipped.",
                tone="warn",
            )
        )
        undone.append(
            _undone(
                _plural(unsupported, "statement row", "statement rows"),
                "they are of an asset class this journal does not hold",
                "Nothing, unless you meant to journal them.",
            )
        )
    return lines, undone, body


def confirmation_section(
    flex_body: dict | None, confirmation: dict | None, flex_refused: bool
) -> tuple[list[dict], list[dict]]:
    """Fills confirmed, fills left unconfirmed and held reviews, listed
    by date, time and contract; and the fills still waiting."""
    lines: list[dict] = []
    undone: list[dict] = []
    if confirmation is None:
        lines.append(
            _line("Could not read which TWS fills are confirmed: the server did not answer.", tone="bad")
        )
        undone.append(
            _undone(
                "The list of confirmed and unconfirmed TWS fills",
                "the app's server did not answer",
                "Press Sync again; if it persists, close the window and open the app again.",
                tone="bad",
            )
        )
        return lines, undone

    if flex_body is not None:
        confirmed = list(confirmation.get("confirmed") or [])
        left = int(flex_body.get("provisional_unconfirmed") or 0)
        lines.append(
            _line(
                f"{_plural(len(confirmed), 'TWS fill', 'TWS fills')} confirmed by this statement"
                + (f"; {left} left unconfirmed." if left else "."),
                [fill_item(f) for f in confirmed],
            )
        )
    else:
        lines.append(_line("No statement this time, so no TWS fill was confirmed."))

    unconfirmed = list(confirmation.get("unconfirmed") or [])
    if unconfirmed:
        items = [fill_item(f) for f in unconfirmed]
        lines.append(_line(f"{_plural(len(unconfirmed), 'fill', 'fills')} left unconfirmed:", items, tone="bad"))
        undone.append(
            _undone(
                f"{_plural(len(unconfirmed), 'TWS fill', 'TWS fills')} the statement did not confirm",
                "the statement has no fill with the same contract, side, quantity and "
                "price within a minute; each is voided, and an intent sealed on it "
                "stays sealed on it",
                "Check each against TWS's trade log. If the statement's trade is the "
                "same one at another price or time, nothing is lost: only its review "
                "needs writing again, below.",
                items,
                tone="bad",
            )
        )
    held = list(confirmation.get("held_reviews") or [])
    if held:
        items = [fill_item(h) for h in held]
        lines.append(_line(f"{_plural(len(held), 'review', 'reviews')} held:", items, tone="bad"))
        undone.append(
            _undone(
                f"{_plural(len(held), 'review', 'reviews')} not carried to the statement's trades",
                "the trade each was written on had no confirmed fill to move to",
                "Each is kept whole, mistakes and all. Open the statement's trade for "
                "the same contract and time on Trades and review it again.",
                items,
                tone="bad",
            )
        )
    awaiting = list(confirmation.get("awaiting") or [])
    if awaiting:
        items = [fill_item(f) for f in awaiting]
        lines.append(
            _line(
                f"{_plural(len(awaiting), 'fill', 'fills')} still provisional, waiting for a "
                f"statement that covers {_days(awaiting)}:",
                items,
                tone="warn",
            )
        )
        todo = (
            "Fix the Activity sync, above, and press Sync again."
            if flex_refused
            else "Nothing now: the statement after IBKR's overnight rebuild confirms "
            "them. The app syncs on opening from 11:00, or press Sync then."
        )
        undone.append(
            _undone(
                f"{_plural(len(awaiting), 'TWS fill', 'TWS fills')} not yet confirmed by a statement",
                f"no Activity statement covers {_days(awaiting)} yet; their commission "
                "and P&L are TWS's, not final",
                todo,
                items,
                tone="bad" if flex_refused else "warn",
            )
        )
    return lines, undone


def build_report(
    *,
    capture: dict | None,
    ingest: dict | None,
    today_run: dict | None,
    flex_answer: tuple[int, dict | None] | None,
    confirmation: dict | None,
    at: str,
) -> dict:
    """The whole Sync result: a headline, a section per source, and what
    did not sync. Keeps the keys the window has always read -- ran, ok,
    tone, title, detail, code."""
    tws_lines, tws_undone = tws_section(capture, ingest)
    flex_lines, flex_undone, flex_body = flex_section(today_run, flex_answer)
    flex_refused = bool(flex_undone and flex_undone[-1]["tone"] == "bad")
    confirm_lines, confirm_undone = confirmation_section(flex_body, confirmation, flex_refused)
    undone = tws_undone + flex_undone + confirm_undone

    code = describe(*flex_answer)["code"] if flex_answer is not None else None
    bad = any(u["tone"] == "bad" for u in undone)
    count = _plural(len(undone), "thing", "things")
    if not undone:
        title, tone = "Everything synced.", "good"
    elif flex_refused:
        title, tone = f"The Activity sync was refused; {count} did not sync.", "bad"
    else:
        title, tone = f"Synced, but {count} did not sync.", "bad" if bad else "warn"
    return {
        "ran": True,
        "ok": not bad,
        "tone": tone,
        "title": title,
        "detail": " ".join(f"{u['what']}." for u in undone),
        "code": code,
        "at": at,
        "sections": [
            {"name": TWS, "lines": tws_lines},
            {"name": FLEX, "lines": flex_lines},
            {"name": CONFIRMATION, "lines": confirm_lines},
        ],
        "not_synced": undone,
    }
