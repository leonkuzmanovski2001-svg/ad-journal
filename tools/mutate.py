"""Mutation testing, by hand, against the defences that matter.

    python tools/mutate.py            # every mutant
    python tools/mutate.py -k guard   # the ones whose id contains "guard"
    python tools/mutate.py --list

The rule this repository adopted after two audits is that every claim in
a README, a docstring or a comment must name the test that enforces it.
`tests/test_claims.py` checks that the named test exists. It cannot
check that the test would fail if the behaviour were removed -- nothing
static can -- and a named test that passes either way is the same
green wall in a new place.

So each entry below removes one defence with a one-line edit and the
suite is run against it. A mutant that survives is a defence with no
test behind it, whatever the prose says.

Each mutant is applied to the working tree, the suite is run, and the
file is restored, whatever happens. The tool refuses to start unless
the tree is clean, so an interrupted run can always be undone with
`git checkout`, and it verifies every file is byte-identical before it
exits.

Not a general mutation engine. A generated mutant that nothing catches
is usually equivalent or irrelevant, and the survivors then need
triaging by hand -- which is how a mutation run turns into a report
nobody reads. These are hand-written, each one a defence someone would
actually notice the loss of, and every survivor is a finding.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Mutant:
    id: str
    path: str
    old: str
    new: str
    note: str
    # The tests expected to catch it. Run first because they are fast;
    # a mutant is only ever declared a survivor after the whole suite
    # has run, so a wrong guess here costs time and never a false pass.
    tests: tuple[str, ...] = field(default=())
    # Why this mutant cannot be killed, when that has been established
    # by measurement rather than assumed.
    #
    # Two survivors of one run turned out to be redundant rather than
    # untested: a keyword argument the pinned library version ignores,
    # and a rollback the layer above performs anyway. Both were checked
    # directly. A mutant like that is not a defence missing a test, and
    # counting it as one puts a number on the report that means nothing.
    #
    # This is the obvious way to hide a real survivor, so it is not
    # taken on trust: a declared-equivalent mutant is still run every
    # time, and if it is ever killed the run fails and says the
    # declaration is stale. The declaration can only ever be wrong in
    # the direction of being found out.
    equivalent: str = field(default="")


M = Mutant

MUTANTS: list[Mutant] = [
    # ══════════════════════════════════════════════════════════════════
    #  The audit tool: five survivors last round, no tests at all
    # ══════════════════════════════════════════════════════════════════
    M(
        "audit-cannot-check-is-a-note",
        "tools/audit.py",
        '    print(f"{FAIL}{title}: DID NOT RUN -- {why}")\n    failures.append(f"{title} (did not run)")',
        '    print(f"{FAIL}{title}: DID NOT RUN -- {why}")',
        "a check that could not run stops counting as a failure",
        ("tests/test_audit_tool.py",),
    ),
    M(
        "audit-ignores-git-failure",
        "tools/audit.py",
        "    if result.returncode != 0:\n        raise AuditCannotRun(\n            f\"`git ls-files` failed in {REPO} (exit {result.returncode}). \"",
        "    if False:\n        raise AuditCannotRun(\n            f\"`git ls-files` failed in {REPO} (exit {result.returncode}). \"",
        "the tracked listing stops noticing that git failed",
        ("tests/test_audit_tool.py",),
    ),
    M(
        "audit-no-tracked-floor",
        "tools/audit.py",
        "    if len(files) < MIN_TRACKED_FILES:",
        "    if False:",
        "a two-file listing is accepted as the repository",
        ("tests/test_audit_tool.py",),
    ),
    M(
        "audit-floor-is-a-noop",
        "tools/audit.py",
        "    if count < minimum:\n        raise AuditCannotRun(",
        "    if False:\n        raise AuditCannotRun(",
        "every per-check floor stops firing",
        ("tests/test_audit_tool.py",),
    ),
    M(
        "audit-drops-commit-metadata",
        "tools/audit.py",
        '    ("commit metadata", check_commit_metadata),\n',
        "",
        "the commit-metadata check is no longer dispatched",
        ("tests/test_audit_tool.py",),
    ),
    M(
        "audit-swallows-cannot-run",
        "tools/audit.py",
        "        except AuditCannotRun as problem:\n            cannot_check(title, str(problem))",
        "        except AuditCannotRun as problem:\n            print(f'note: {title}: {problem}')",
        "an unrunnable check becomes a note again -- last round's headline fix",
        ("tests/test_audit_tool.py",),
    ),
    M(
        "audit-forgets-xml-and-json",
        "tools/audit.py",
        "xml|json|har|pdf|ofx|qfx|qif)$",
        "qif)$",
        "raw statements and exported queries stop being forbidden in the index",
        ("tests/test_audit_tool.py",),
    ),
    # ══════════════════════════════════════════════════════════════════
    #  The route guard
    # ══════════════════════════════════════════════════════════════════
    M(
        "guard-no-dependant-is-guarded",
        "backend/ad_journal/api/guard.py",
        "    if dependant is None:\n        # No dependency tree means nothing can have been attached to it.\n        return False",
        "    if dependant is None:\n        return True",
        "a route with no dependency tree counts as authenticated",
        ("tests/test_auth_guard.py",),
    ),
    M(
        "guard-walker-requires-dependant",
        "backend/ad_journal/api/guard.py",
        '    if hasattr(node, "path"):\n        yield node',
        '    if hasattr(node, "path") and hasattr(node, "dependant"):\n        yield node',
        "the walker goes blind to the documentation routes again",
        ("tests/test_auth_guard.py",),
    ),
    M(
        "guard-static-by-path-string",
        "backend/ad_journal/api/guard.py",
        "        if static_route is not None and route is static_route:",
        "        if route.path == STATIC_CATCH_ALL_PATH:",
        "the catch-all exemption goes back to matching a path a caller can choose",
        ("tests/test_auth_guard.py",),
    ),
    M(
        "guard-no-route-floor",
        "backend/ad_journal/api/guard.py",
        "    if len(found) < MINIMUM_AUDITABLE_ROUTES:",
        "    if False:",
        "the audit stops checking that it found any routes to audit",
        ("tests/test_auth_guard.py",),
    ),
    M(
        "guard-allows-mounted-docs",
        "backend/ad_journal/api/guard.py",
        "    if docs and not (settings and settings.docs_enabled):",
        "    if False:",
        "documentation mounted in production no longer stops startup",
        ("tests/test_auth_guard.py",),
    ),
    # ══════════════════════════════════════════════════════════════════
    #  Redaction: the finding that reopened this round
    # ══════════════════════════════════════════════════════════════════
    # The original bug was `... or None` on the line below. It is not a
    # mutant any more: once the traceback is rendered here rather than
    # left to the formatter, the substitution can no longer return an
    # empty string, so `or None` never fires and no test could tell the
    # difference. The half that carries the behaviour is the rendering,
    # and that is the mutant. Recorded rather than left as a survivor
    # nobody could ever close.
    M(
        "redact-skips-exc-info",
        "backend/ad_journal/errors.py",
        "        if record.exc_info:\n            text = record.exc_text",
        "        if False:\n            text = record.exc_text",
        "the traceback is never redacted at all",
        ("tests/test_hardening.py",),
    ),
    M(
        "redact-does-not-render-traceback",
        "backend/ad_journal/errors.py",
        "            text = record.exc_text or _TRACEBACK.formatException(record.exc_info)",
        '            text = record.exc_text or ""',
        "nothing to substitute over, so the formatter renders it unredacted later",
        ("tests/test_hardening.py",),
    ),
    M(
        "redact-skips-arguments",
        "backend/ad_journal/errors.py",
        "        if record.args:\n            record.args = _redact_args(record.args)",
        "        if False:\n            record.args = _redact_args(record.args)",
        "a statement passed as a log argument is written out in full",
        ("tests/test_hardening.py",),
    ),
    M(
        "redact-skips-stack-info",
        "backend/ad_journal/errors.py",
        "        if record.stack_info:\n            record.stack_info = redact_sql_from(record.stack_info)",
        "        if False:\n            record.stack_info = redact_sql_from(record.stack_info)",
        "stack_info keeps the statement and its parameters",
        ("tests/test_hardening.py",),
    ),
    # ══════════════════════════════════════════════════════════════════
    #  The body ceiling
    # ══════════════════════════════════════════════════════════════════
    M(
        "limits-header-only",
        "backend/ad_journal/api/limits.py",
        "                if received > self.max_bytes:",
        "                if False:",
        "only the client's own Content-Length claim is checked",
        ("tests/test_hardening.py",),
    ),
    M(
        "limits-stream-only",
        "backend/ad_journal/api/limits.py",
        "                if int(declared) > self.max_bytes:",
        "                if False:",
        "a declared over-sized body is read before it is refused",
        ("tests/test_hardening.py",),
    ),
    M(
        "limits-ceiling-raised",
        "backend/ad_journal/api/limits.py",
        "MAX_BODY_BYTES = 256 * 1024",
        "MAX_BODY_BYTES = 128 * 1024 * 1024",
        "the ceiling is raised to the size the audit measured as a problem",
        ("tests/test_hardening.py",),
    ),
    # ══════════════════════════════════════════════════════════════════
    #  The application factory
    # ══════════════════════════════════════════════════════════════════
    M(
        "main-no-validation",
        "backend/ad_journal/main.py",
        "    validate(settings)\n",
        "",
        "the factory accepts whatever configuration it is handed",
        ("tests/test_config_fail_closed.py",),
    ),
    M(
        "main-no-settings-identity",
        "backend/ad_journal/main.py",
        "    _assert_settings_identity(app, settings)\n",
        "",
        "the application may serve a different Settings than the validated one",
        ("tests/test_auth_guard.py",),
    ),
    M(
        "main-cors-wildcard",
        "backend/ad_journal/main.py",
        "        allow_origins=settings.cors_origins,",
        '        allow_origins=["*"],',
        "a wildcard origin written past the validation that rejects one",
        ("tests/test_hardening.py",),
    ),
    M(
        "main-no-security-headers",
        "backend/ad_journal/main.py",
        "        for name, value in SECURITY_HEADERS.items():\n"
        "            response.headers.setdefault(name, value)\n",
        "",
        "every security response header removed",
        ("tests/test_hardening.py",),
    ),
    # `docs_url` alone is equivalent: FastAPI mounts the documentation
    # only when `openapi_url` is set as well, so flipping the first
    # without the second changes nothing. The schema URL is the one that
    # governs, so that is what gets mutated.
    M(
        "main-docs-always-on",
        "backend/ad_journal/main.py",
        '        openapi_url="/openapi.json" if settings.docs_enabled else None,',
        '        openapi_url="/openapi.json",',
        "the schema and the documentation are published regardless of the environment",
        ("tests/test_auth_guard.py",),
    ),
    M(
        "main-static-route-unrecorded",
        "backend/ad_journal/main.py",
        "    app.state.static_route = _find_registered(app, serve_static)",
        "    app.state.static_route = None",
        "the catch-all can no longer be recognised by identity",
        ("tests/test_auth_guard.py",),
    ),
    # ══════════════════════════════════════════════════════════════════
    #  Configuration
    # ══════════════════════════════════════════════════════════════════
    M(
        "config-defaults-to-development",
        "backend/ad_journal/config.py",
        '    app_env: Literal["development", "production"] = "production"',
        '    app_env: Literal["development", "production"] = "development"',
        "an unset variable publishes the API documentation",
        ("tests/test_config_fail_closed.py", "tests/test_auth_guard.py"),
    ),
    # ══════════════════════════════════════════════════════════════════
    #  The seal
    # ══════════════════════════════════════════════════════════════════
    M(
        "seal-unconditional-update",
        "backend/ad_journal/db/seal.py",
        "        .where(Intent.sealed_at.is_(None))\n",
        "",
        "the seal becomes a read-then-write race, and a second seal overwrites the first",
        ("tests/test_intent_seal.py",),
    ),
    M(
        "intents-patch-skips-the-seal-check",
        "backend/ad_journal/api/routes/intents.py",
        "    await _refuse_if_sealed(session, intent, IntentAuditAction.UPDATE_REJECTED)\n\n    body = await _validated_update(request)",
        "    body = await _validated_update(request)",
        "a sealed intent can be edited through the route",
        ("tests/test_api.py", "tests/test_intent_seal.py"),
    ),
    M(
        "intents-validates-before-sealing-check",
        "backend/ad_journal/api/routes/intents.py",
        "    intent = await _get_or_404(session, intent_id)\n    await _refuse_if_sealed(session, intent, IntentAuditAction.UPDATE_REJECTED)\n\n    body = await _validated_update(request)",
        "    intent = await _get_or_404(session, intent_id)\n    body = await _validated_update(request)\n    await _refuse_if_sealed(session, intent, IntentAuditAction.UPDATE_REJECTED)",
        "a sealed intent answers 400 or 422 first, implying a better body might work",
        ("tests/test_api.py",),
    ),
    M(
        "models-enum-constraint-off",
        "backend/ad_journal/db/models.py",
        "        create_constraint=True,",
        "        create_constraint=False,",
        "the fixed vocabularies stop being enforced on SQLite",
        ("tests/test_schema.py",),
    ),
    # ══════════════════════════════════════════════════════════════════
    #  The broker client and the parser
    # ══════════════════════════════════════════════════════════════════
    M(
        "flex-follows-redirects",
        "backend/ad_journal/flex/client.py",
        "            follow_redirects=False,",
        "            follow_redirects=True,",
        "a redirect can carry the request, and the token, somewhere else",
        ("tests/test_flex_client.py",),
    ),
    M(
        "parser-standard-library",
        "backend/ad_journal/flex/parser.py",
        "from defusedxml import ElementTree",
        "from xml.etree import ElementTree",
        "broker XML is parsed by the standard library, which expands entities",
        ("tests/test_xml_safety.py",),
    ),
    # ══════════════════════════════════════════════════════════════════
    #  Ingest
    # ══════════════════════════════════════════════════════════════════
    M(
        "ingest-cancels-by-order",
        "backend/ad_journal/flex/ingest.py",
        "    cancelled = {p.exec_id for p in parsed if p.is_cancelled}",
        "    cancelled = {p.order_id for p in parsed if p.is_cancelled}",
        "a cancellation voids every fill of the order, including the ones that stood",
        ("tests/test_ingest_and_matching.py",),
    ),
    # ══════════════════════════════════════════════════════════════════
    #  Range bounds and list limits
    # ══════════════════════════════════════════════════════════════════
    M(
        "stats-naive-bound-not-normalised",
        "backend/ad_journal/services/stats.py",
        "    if moment is None or moment.tzinfo is not None:\n        return moment\n    return moment.replace(tzinfo=UTC)",
        "    return moment",
        "a bare date in a query parameter is a 500 again",
        ("tests/test_api.py",),
    ),
    M(
        "stats-ignores-since",
        "backend/ad_journal/services/stats.py",
        "    if since is not None:\n        query = query.where(Trade.closed_at >= since)",
        "    if False:\n        query = query.where(Trade.closed_at >= since)",
        "the range bound is accepted and then ignored",
        ("tests/test_api.py",),
    ),
    # ══════════════════════════════════════════════════════════════════
    #  The global time range: its arithmetic, and every view obeying it
    # ══════════════════════════════════════════════════════════════════
    M(
        'range-boundary-in-utc',
        'backend/ad_journal/services/ranges.py',
        '    return datetime.combine(day, time(0), tzinfo=tz).astimezone(UTC)',
        '    return datetime.combine(day, time(0), tzinfo=UTC)',
        'a month boundary is midnight UTC, and trades near it change months',
        ("tests/test_ranges.py",),
    ),
    M(
        'range-until-is-the-next-midnight',
        'backend/ad_journal/services/ranges.py',
        '        until = start_of_day(end + timedelta(days=1), tz) - _ONE_MICROSECOND',
        '        until = start_of_day(end + timedelta(days=1), tz)',
        'a trade at 00:00 on the 1st is counted in the month before as well',
        ("tests/test_ranges.py",),
    ),
    M(
        'range-week-starts-sunday',
        'backend/ad_journal/services/ranges.py',
        '        return today - timedelta(days=today.weekday())',
        '        return today - timedelta(days=(today.weekday() + 1) % 7)',
        'a week starts on Sunday',
        ("tests/test_ranges.py",),
    ),
    M(
        'range-month-is-trailing',
        'backend/ad_journal/services/ranges.py',
        '        return today.replace(day=1)',
        '        return today - timedelta(days=30)',
        'Month is the last thirty days rather than the calendar month',
        ("tests/test_ranges.py",),
    ),
    M(
        'range-quarter-is-the-month',
        'backend/ad_journal/services/ranges.py',
        '        return today.replace(month=(today.month - 1) // 3 * 3 + 1, day=1)',
        '        return today.replace(day=1)',
        'Quarter starts on the first of this month',
        ("tests/test_ranges.py",),
    ),
    M(
        'range-overflow-uncaught',
        'backend/ad_journal/services/ranges.py',
        '        until = start_of_day(end + timedelta(days=1), tz) - _ONE_MICROSECOND\n    except OverflowError:',
        '        until = start_of_day(end + timedelta(days=1), tz) - _ONE_MICROSECOND\n    except ZeroDivisionError:',
        'a custom day with no representable midnight is a 500',
        ("tests/test_ranges.py",),
    ),
    M(
        'range-inverted-custom-accepted',
        'backend/ad_journal/services/ranges.py',
        '        if start > end:',
        '        if False:',
        'a custom range that ends before it begins is answered with nothing',
        ("tests/test_ranges.py",),
    ),
    M(
        'range-dates-ignored-with-a-preset',
        'backend/ad_journal/services/ranges.py',
        '    if preset != "custom" and (start is not None or end is not None):',
        '    if False:',
        'dates sent with Month are silently ignored',
        ("tests/test_ranges.py",),
    ),
    M(
        'calendar-zero-day-drawn-blank',
        'backend/ad_journal/services/stats.py',
        '                    "net_pnl": row["net_pnl"] if row else None,',
        '                    "net_pnl": (row["net_pnl"] or None) if row else None,',
        'a day that traded and broke even is drawn as a day with no trades',
        ("tests/test_calendar.py",),
    ),
    M(
        'calendar-week-total-skips-weekends',
        'backend/ad_journal/services/stats.py',
        '        weeks.append({"start": monday, "days": days, **total(days)})',
        '        weeks.append({"start": monday, "days": days, **total(days[:5])})',
        "a week's total leaves out a weekend the month total counts",
        ("tests/test_calendar.py",),
    ),
    M(
        'calendar-weekends-always-hidden',
        'backend/ad_journal/services/stats.py',
        '            d["net_pnl"] is not None and d["day"].weekday() >= 5 for d in drawn',
        '            False for d in drawn',
        'a weekend holding a trade is hidden while the totals include it',
        ("tests/test_calendar.py",),
    ),
    M(
        'calendar-counts-days-outside-the-range',
        'backend/ad_journal/services/stats.py',
        '            row = by_day.get(day) if in_month and in_range else None',
        '            row = by_day.get(day) if in_month else None',
        'a day outside the range carries figures',
        ("tests/test_calendar.py",),
    ),
    M(
        'calendar-wash-past-aa',
        'frontend/src/components/Panels.jsx',
        'const MAX_ALPHA = 0.45;',
        'const MAX_ALPHA = 0.6;',
        "the strongest calendar days put their figures below 4.5:1",
        ("tests/test_theme_contrast.py",),
    ),
    # ── what a panel opens: the list must use the panel's definition ──
    M(
        'drill-hour-read-in-utc',
        'backend/ad_journal/api/routes/trades.py',
        'if hour is not None and stats.opened_hour(trade, tz) != hour:',
        'if hour is not None and trade.opened_at.hour != hour:',
        'an hour on the histogram opens the trades opened that hour in UTC',
        ("tests/test_drilldown.py",),
    ),
    M(
        'drill-no-intent-counted-as-discretionary',
        'backend/ad_journal/api/routes/trades.py',
        'if source is not None and stats.source(trade) != source:',
        'if source is not None and (stats.source(trade) or "discretionary") != source:',
        '"taken on the fly" opens trades that had no intent at all',
        ("tests/test_drilldown.py",),
    ),
    M(
        'drill-quadrant-ignored',
        'backend/ad_journal/api/routes/trades.py',
        'if quadrant is not None and stats.quadrant(trade) != quadrant:',
        'if False:',
        'a quadrant opens every trade in the range',
        ("tests/test_drilldown.py",),
    ),
    M(
        'drill-emotion-ignored',
        'backend/ad_journal/api/routes/trades.py',
        'if emotion is not None and (trade.intent is None or trade.intent.emotion is not emotion):',
        'if emotion is not None and trade.intent is None:',
        'a state of mind opens every trade with an intent',
        ("tests/test_drilldown.py",),
    ),
    M(
        'day-headers-over-the-page',
        'backend/ad_journal/api/routes/trades.py',
        '    days = stats.day_groups(filtered, tz)',
        '    days = stats.day_groups(page, tz)',
        "a day cut by the page shows part of its day, and the overview describes a page",
        ("tests/test_drilldown.py",),
    ),
    M(
        'day-header-counts-a-missing-r-as-zero',
        'backend/ad_journal/services/stats.py',
        '        rs = [r for r in (_r(t) for t in members) if r is not None]',
        '        rs = [r or 0.0 for r in (_r(t) for t in members)]',
        "a trade with no stop is summed into the day's R as zero",
        ("tests/test_drilldown.py",),
    ),
    M(
        'day-overview-flat-day-is-green',
        'backend/ad_journal/services/stats.py',
        '        "green": sum(1 for d in days if d["net_pnl"] > 0),',
        '        "green": sum(1 for d in days if d["net_pnl"] >= 0),',
        'a day that broke even is counted green',
        ("tests/test_drilldown.py",),
    ),
    # ── the journal's day ──
    M(
        'journal-future-day-writable',
        'backend/ad_journal/api/routes/journal.py',
        '''    _not_in_future(day, _zone(settings))
    row = await session.get(JournalDay, day)
    if row is None:''',
        '''    row = await session.get(JournalDay, day)
    if row is None:''',
        'tomorrow can be closed out today',
        ("tests/test_journal_days.py",),
    ),
    M(
        'journal-today-read-in-utc',
        'backend/ad_journal/api/routes/journal.py',
        '    if day > ranges.today_in(tz, range_route.now()):',
        '    if day > range_route.now().date():',
        "today is the UTC date, a day behind or ahead of the person's",
        ("tests/test_journal_days.py",),
    ),
    # ── the desktop app ──
    M(
        'autosync-today-read-in-utc',
        'backend/ad_journal/services/autosync.py',
        '        (r for r in runs if r.started_at.astimezone(tz).date() >= today),',
        '        (r for r in runs if r.started_at.date() >= today),',
        "a sync late yesterday by the person's clock counts as today's, or one early today does not",
        ("tests/test_autosync.py",),
    ),
    M(
        'autosync-repeats-a-covered-day',
        'backend/ad_journal/services/autosync.py',
        '''        return Decision(False, COVERED), done[-1]''',
        '''        pass''',
        "a day whose statement already covered the week is asked for again, and refused as cached",
        ("tests/test_autosync.py",),
    ),
    M(
        'autosync-a-failure-blocks-the-retry',
        'backend/ad_journal/services/autosync.py',
        '''    return Decision(True, RETRY), latest''',
        '''    return Decision(False, RETRY), latest''',
        "a morning refused for its IP address keeps the week out of the journal until tomorrow",
        ("tests/test_autosync.py",),
    ),
    M(
        'autosync-retries-a-cached-refusal',
        'backend/ad_journal/services/autosync.py',
        '''    if latest.error_code is SyncErrorCode.STATEMENT_CACHED:''',
        '''    if False:''',
        "every Sync after a cached refusal spends a request on another cached refusal",
        ("tests/test_autosync.py",),
    ),
    M(
        'autosync-at-eleven-sharp-refused',
        'backend/ad_journal/services/autosync.py',
        '    if now.astimezone(tz).time() < AUTO_SYNC_AFTER:',
        '    if now.astimezone(tz).time() <= AUTO_SYNC_AFTER:',
        'the sync waits a minute past the hour it was asked to run at',
        ("tests/test_autosync.py",),
    ),
    M(
        'desktop-server-on-every-interface',
        'backend/ad_journal/desktop/launcher.py',
        '''        "--host",
        HOST,''',
        '''        "--host",
        "0.0.0.0",''',
        "the journal's server is reachable from the network",
        ("tests/test_desktop.py",),
    ),
    M(
        'desktop-second-server',
        'backend/ad_journal/desktop/launcher.py',
        '''    if answers_as_this_app(port, nonce):
        log.info("reusing the server already running on %s:%s", HOST, port)
        return None, True''',
        '''    if False:
        return None, True''',
        'opening the app twice starts a second server instead of reusing the first',
        ("tests/test_desktop.py",),
    ),
    M(
        'desktop-server-outlives-the-window',
        'backend/ad_journal/desktop/launcher.py',
        '    if process is None or process.poll() is not None:\n        return\n    log.info("stopping the server")',
        '    if True:\n        return\n    log.info("stopping the server")',
        'closing the window leaves the server running',
        ("tests/test_desktop.py",),
    ),
    M(
        'desktop-server-in-a-console',
        'backend/ad_journal/desktop/launcher.py',
        '''            stderr=subprocess.STDOUT,
            creationflags=_no_window(),''',
        '''            stderr=subprocess.STDOUT,
            creationflags=0,''',
        'a console window opens beside the app for the server',
        ("tests/test_desktop.py",),
    ),
    M(
        'desktop-secret-reaches-the-page',
        'backend/ad_journal/desktop/bridge.py',
        '        self._secret = secret',
        '        self._secret = self.secret = secret',
        "the sync secret is handed to page script as window.pywebview.api.secret",
        ("tests/test_desktop.py",),
    ),
    M(
        'desktop-log-writes-the-secret',
        'backend/ad_journal/desktop/bridge.py',
        '        self._log.info("sync requested from the window")',
        '        self._log.info("sync requested from the window (%s)", self._secret())',
        "the launcher's log holds SYNC_SECRET",
        ("tests/test_desktop.py",),
    ),
    # ── The execution-ID check: the capture ─────────────────────────────
    M(
        'capture-not-read-only',
        'backend/ad_journal/desktop/capture.py',
        '            readonly=True,',
        '            readonly=False,',
        "ib_async asks TWS for open and completed orders on every capture",
        ("tests/test_capture.py",),
    ),
    M(
        'capture-as-client-zero',
        'backend/ad_journal/desktop/capture.py',
        '            clientId=CLIENT_ID,',
        '            clientId=0,',
        "the capture connects as client 0, which binds TWS's manual orders",
        ("tests/test_capture.py",),
    ),
    M(
        'capture-fetches-everything-on-connect',
        'backend/ad_journal/desktop/capture.py',
        '            fetchFields=StartupFetchNONE,\n',
        '',
        "connecting fetches account updates and every sub-account's on top of the executions",
        ("tests/test_capture.py",),
    ),
    M(
        'capture-asks-for-orders',
        'backend/ad_journal/desktop/capture.py',
        '            fills = await ib.reqExecutionsAsync()\n',
        '            fills = await ib.reqExecutionsAsync()\n            await ib.reqOpenOrdersAsync()\n',
        "the capture asks TWS for something beyond the time and the executions",
        ("tests/test_capture.py",),
    ),
    M(
        'capture-speaks-without-tws',
        'backend/ad_journal/desktop/capture.py',
        '            if port is None:\n                self._last = {"ports": list(self._ports)}\n                return "no_tws"',
        '            if port is None:\n                self._log.info("tws capture: TWS is not running")\n                self._last = {"ports": list(self._ports)}\n                return "no_tws"',
        "with TWS closed, every opening of the window writes a line about it",
        ("tests/test_capture.py",),
    ),
    M(
        'capture-keeps-paper-fills',
        'backend/ad_journal/desktop/capture.py',
        '            if is_paper(fill.account):',
        '            if False:',
        "paper fills are captured, and can only ever leave the verdict undecided",
        ("tests/test_capture.py",),
    ),
    M(
        'capture-stops-on-a-final-verdict',
        'backend/ad_journal/desktop/capture.py',
        '    def _attempt(self) -> str:\n',
        '    def _attempt(self) -> str:\n'
        '        if exec_ids.is_final(exec_ids.read_json(self._capture_path.with_name("verdict.json"))):\n'
        '            return "final"\n',
        "a final exec-ID verdict stops the capture, and the live panel goes quiet for good",
        ("tests/test_capture.py",),
    ),
    M(
        'exec-id-stops-on-an-undecided-verdict',
        'backend/ad_journal/services/exec_ids.py',
        '    return bool(verdict and verdict.get("verdict") in FINAL and enough_evidence(verdict))',
        '    return bool(verdict and verdict.get("verdict") is not None and enough_evidence(verdict))',
        "an inconclusive verdict stops the comparison, and the question is never answered",
        ("tests/test_exec_ids.py",),
    ),
    M(
        'capture-logs-the-exception-text',
        'backend/ad_journal/desktop/capture.py',
        '                self._log.info("tws capture on port %s did not complete: %s", port, type(exc).__name__)',
        '                self._log.info("tws capture on port %s did not complete: %s", port, exc)',
        "a failed capture writes the library's message, which can carry an account, to the log",
        ("tests/test_capture.py",),
    ),
    M(
        'capture-not-on-sync',
        'backend/ad_journal/desktop/bridge.py',
        '            outcome = self._capture()\n',
        '            outcome = "no_tws"\n',
        "pressing Sync does not capture TWS's fills",
        ("tests/test_capture.py",),
    ),
    # ── The execution-ID check: the verdict ─────────────────────────────
    M(
        'exec-id-attributes-never-looked-at',
        'backend/ad_journal/services/exec_ids.py',
        '        elif any(_same_fill(r, fill) and abs(r.at - fill.at) <= NEAR for r in unclaimed):',
        '        elif False:',
        "a fill under another ID counts as missing, so DIFFERENT is never reached",
        ("tests/test_exec_ids.py",),
    ),
    M(
        'exec-id-disagreement-ignored',
        'backend/ad_journal/services/exec_ids.py',
        '    elif by_attributes or disagree:',
        '    elif by_attributes:',
        "an ID naming another contract, quantity or price is called the same",
        ("tests/test_exec_ids.py",),
    ),
    M(
        'exec-id-same-with-fills-missing',
        'backend/ad_journal/services/exec_ids.py',
        '    elif neither == 0:',
        '    elif same_id:',
        "SAME is declared while some covered fills were found nowhere",
        ("tests/test_exec_ids.py",),
    ),
    M(
        'exec-id-todays-fills-judged',
        'backend/ad_journal/services/exec_ids.py',
        '    earlier = [f for f in fills if day(f.at) < today]',
        '    earlier = [f for f in fills if day(f.at) <= today]',
        "today's fills, which no statement holds yet, are judged",
        ("tests/test_exec_ids.py",),
    ),
    M(
        'exec-id-uncovered-days-counted',
        'backend/ad_journal/services/exec_ids.py',
        '    covered = [f for f in earlier if day(f.at) in stored_days]',
        '    covered = earlier',
        "a day no sync covered keeps the verdict undecided for ever",
        ("tests/test_exec_ids.py",),
    ),
    M(
        'exec-id-days-in-utc',
        'backend/ad_journal/services/exec_ids.py',
        '        return moment.astimezone(zone).date()',
        '        return moment.astimezone(UTC).date()',
        "an evening fill in New York is read as tomorrow's and left out",
        ("tests/test_exec_ids.py",),
    ),
    M(
        'exec-id-claimed-row-reused',
        'backend/ad_journal/services/exec_ids.py',
        '    unclaimed = [row for row in stored if row.exec_id not in claimed]',
        '    unclaimed = stored',
        "a stored fill found by its own ID also counts as another fill under another name",
        ("tests/test_exec_ids.py",),
    ),
    M(
        'exec-id-final-recomputed',
        'backend/ad_journal/services/exec_ids.py',
        '    if is_final(previous):\n        return None',
        '    if False:\n        return None',
        "a final verdict is recomputed after every sync",
        ("tests/test_exec_ids.py",),
    ),
    M(
        'exec-id-seen-for-ever',
        'backend/ad_journal/services/exec_ids.py',
        '            "seen": bool(previous and previous.get("verdict") == verdict["verdict"] and previous.get("seen")),',
        '            "seen": bool(previous and previous.get("seen")),',
        "a verdict that changes is not shown again",
        ("tests/test_exec_ids.py",),
    ),
    M(
        'exec-id-verdict-carries-ids',
        'backend/ad_journal/services/exec_ids.py',
        '            "sync_run_id": sync_run_id,',
        '            "sync_run_id": sync_run_id,\n            "ids": sorted(f.exec_id for f in fills),',
        "the verdict file, shown on screen, holds execution IDs",
        ("tests/test_exec_ids.py",),
    ),
    M(
        'exec-id-compare-failure-fails-the-sync',
        'backend/ad_journal/api/routes/sync.py',
        '    except Exception as exc:  # noqa: BLE001 -- the sync stands regardless',
        '    except ZeroDivisionError as exc:',
        "a broken capture file turns a sync that succeeded into a 500",
        ("tests/test_exec_ids.py",),
    ),
    M(
        'exec-id-compare-after-a-refused-sync',
        'backend/ad_journal/api/routes/sync.py',
        '    if out.status == SyncStatus.OK.value:',
        '    if True:',
        "a refused sync records a verdict from a statement that was not ingested",
        ("tests/test_exec_ids.py",),
    ),
    M(
        'desktop-lock-moves-runtime-packages',
        'tools/lock.py',
        '        f"{name}=={version}"\n        for name, (version, _) in sorted(runtime.items())',
        '        f"{name}"\n        for name, (version, _) in sorted(runtime.items())',
        "locking the desktop extra resolves the runtime packages afresh and can move them",
        ("tests/test_dependency_lock.py",),
    ),
    # ── Live fills in the journal, and their confirmation ───────────────
    M(
        'prov-retired-fill-still-counted',
        'backend/ad_journal/flex/provisional.py',
        '        p.is_void = True\n',
        '',
        "a day's TWS fills stay beside the statement's, and every trade that day is counted twice",
        ("tests/test_provisional.py",),
    ),
    M(
        'prov-covered-day-captured-again',
        'backend/ad_journal/flex/provisional.py',
        '        if through is not None and _day(at, zone) <= through:',
        '        if False:',
        "a capture after the sync puts the statement's day back in, a second time",
        ("tests/test_provisional.py",),
    ),
    M(
        'prov-day-after-the-statement-retired',
        'backend/ad_journal/flex/provisional.py',
        '    end = datetime.combine(last + timedelta(days=1), time(0), tzinfo=zone).astimezone(UTC)',
        '    end = datetime.combine(last + timedelta(days=2), time(0), tzinfo=zone).astimezone(UTC)',
        "today's provisional fills vanish when yesterday's statement arrives",
        ("tests/test_provisional.py",),
    ),
    M(
        'prov-statement-days-in-utc',
        'backend/ad_journal/flex/provisional.py',
        '    end = datetime.combine(last + timedelta(days=1), time(0), tzinfo=zone).astimezone(UTC)',
        '    end = datetime.combine(last + timedelta(days=1), time(0), tzinfo=UTC)',
        "an evening fill in New York is kept beside the statement's copy of it",
        ("tests/test_provisional.py",),
    ),
    M(
        'prov-match-ignores-price',
        'backend/ad_journal/flex/provisional.py',
        '        and abs(float(p.price) - float(f.price)) < 1e-6\n',
        '',
        "a seal or review is carried to a fill at another price",
        ("tests/test_provisional.py",),
    ),
    M(
        'prov-match-window-wide',
        'backend/ad_journal/flex/provisional.py',
        'MATCH_WITHIN = timedelta(seconds=60)',
        'MATCH_WITHIN = timedelta(minutes=10)',
        "a fill minutes away is taken for the same one",
        ("tests/test_provisional.py",),
    ),
    M(
        'prov-same-verdict-ignored',
        'backend/ad_journal/flex/provisional.py',
        '        if by_id:',
        '        if False:',
        "with the IDs proven the same, work still goes by attributes and is lost when they differ",
        ("tests/test_provisional.py",),
    ),
    M(
        'prov-unmatched-not-flagged',
        'backend/ad_journal/flex/provisional.py',
        '            p.unconfirmed = True\n',
        '',
        "a TWS fill the statement never confirmed disappears without a word",
        ("tests/test_provisional.py",),
    ),
    M(
        'prov-unmatched-seal-moved-by-time',
        'backend/ad_journal/flex/ingest.py',
        '        elif sealing is None or not sealing.provisional:',
        '        else:',
        "an unconfirmed seal is put on whatever statement trade covers its moment",
        ("tests/test_provisional.py",),
    ),
    M(
        'prov-held-review-dropped',
        'backend/ad_journal/flex/ingest.py',
        '        session.add(held_review)\n        held += 1',
        '        held += 1',
        "a review the statement could not place is deleted",
        ("tests/test_provisional.py",),
    ),
    M(
        'prov-review-not-carried',
        'backend/ad_journal/flex/ingest.py',
        '        target = home(saved_review["opening_id"])',
        '        target = None',
        "every rebuild moves the reviews it touches out of the journal",
        ("tests/test_provisional.py",),
    ),
    M(
        'rebuild-core-update-leaves-a-stale-link',
        'backend/ad_journal/flex/ingest.py',
        '            update(Intent)\n            .where(Intent.trade_id == trade.id)',
        '            Intent.__table__.update()\n            .where(Intent.trade_id == trade.id)',
        "on SQLite, a rebuilt trade reusing its old id leaves the intent on no trade",
        ("tests/test_provisional.py",),
    ),
    M(
        'prov-trade-not-marked',
        'backend/ad_journal/flex/ingest.py',
        '        is_provisional=any(e.provisional for e in group),',
        '        is_provisional=False,',
        "a trade built from TWS's fills reads as final",
        ("tests/test_provisional.py",),
    ),
    M(
        'exec-id-compare-reads-provisional-fills',
        'backend/ad_journal/services/exec_ids.py',
        '        .where(Execution.provisional.is_(False))\n',
        '',
        "the check finds TWS's fills under their own IDs and declares them the SAME",
        ("tests/test_provisional.py",),
    ),
    M(
        'tws-ingest-without-the-secret',
        'backend/ad_journal/api/routes/sync.py',
        '    "/tws",\n    response_model=TwsIngestOut,\n    dependencies=[Depends(require_sync_secret)],',
        '    "/tws",\n    response_model=TwsIngestOut,',
        "a signed-in page alone can write fills into the journal",
        ("tests/test_provisional.py",),
    ),
    M(
        'sync-button-repeats-todays-flex-sync',
        'backend/ad_journal/desktop/bridge.py',
        '        if status is not None and status.get("flex_due") is False:',
        '        if False:',
        "Sync at the end of the day spends a request on a statement already fetched",
        ("tests/test_capture.py", "tests/test_sync_report.py"),
    ),
    M(
        'launcher-skips-the-migration',
        'backend/ad_journal/desktop/launcher.py',
        '    if migrate:\n        migrate_database(',
        '    if False:\n        migrate_database(',
        "the new code starts on the old schema and fails on its first query",
        ("tests/test_desktop.py",),
    ),
    M(
        'range-default-is-all-time',
        'backend/ad_journal/services/ranges.py',
        'DEFAULT_PRESET = "month"',
        'DEFAULT_PRESET = "all"',
        'the default falls back to All time and hides a quiet month',
        ("tests/test_ranges.py",),
    ),
    M(
        'range-journal-cuts-the-day',
        'backend/ad_journal/api/routes/journal.py',
        '        session, since=days_in.since, until=days_in.until',
        '        session, since=rng.since, until=rng.until',
        "a mid-day bound reports half a day under that day's date",
        ("tests/test_ranges.py",),
    ),
    M(
        'range-journal-lists-answered-days-anyway',
        'backend/ad_journal/api/routes/journal.py',
        '        query = query.where(JournalDay.journal_date >= days_in.first)',
        '        pass',
        'an answered day before the range is listed in it',
        ("tests/test_ranges.py",),
    ),
    M(
        'range-trades-list-ignores-it',
        'backend/ad_journal/api/routes/trades.py',
        '    query = stats.within(query, stats.trade_moment(), rng.since, rng.until)\n',
        '',
        'the trades list shows every trade under any range',
        ("tests/test_ranges.py",),
    ),
    M(
        'range-open-trade-placed-by-close',
        'backend/ad_journal/services/stats.py',
        '    return func.coalesce(Trade.closed_at, Trade.opened_at)',
        '    return Trade.closed_at',
        'an open position is never in any range',
        ("tests/test_ranges.py",),
    ),
    M(
        'range-inverted-bounds-accepted',
        'backend/ad_journal/api/deps.py',
        '    if since is not None and until is not None and since > until:',
        '    if False:',
        'since after until answers with an empty period',
        ("tests/test_ranges.py",),
    ),
    M(
        'range-unrepresentable-bound-reaches-the-database',
        'backend/ad_journal/api/deps.py',
        '    except OverflowError:\n        raise ApiError(\n            status_code=422,',
        '    except ZeroDivisionError:\n        raise ApiError(\n            status_code=422,',
        'a bound before the first representable instant is a 500',
        ("tests/test_ranges.py",),
    ),
    M(
        'range-today-in-utc',
        'backend/ad_journal/api/routes/ranges.py',
        '        ranges.today_in(tz, now()),',
        '        ranges.today_in(ZoneInfo("UTC"), now()),',
        "Day and Month are reckoned from the server's UTC date",
        ("tests/test_ranges.py",),
    ),
    M(
        'range-all-time-starts-at-an-open-trade',
        'backend/ad_journal/api/routes/ranges.py',
        '            select(func.min(Trade.closed_at)).where(Trade.is_open.is_(False))',
        '            select(func.min(Trade.opened_at))',
        'All time begins at a position with no result yet',
        ("tests/test_ranges.py",),
    ),
    M(
        "range-intent-context-in-utc",
        "backend/ad_journal/api/routes/intents.py",
        "    today = ranges.today_in(ZoneInfo(settings.display_timezone), moment)",
        "    today = moment.date()",
        "an intent armed after local midnight seals the previous day's context",
        ("tests/test_ranges.py",),
    ),
    M(
        'range-ignored-by-mistake-cost',
        'backend/ad_journal/api/routes/stats.py',
        ') -> list[MistakeCost]:\n    trades = await stats.closed_trades(session, since=rng.since, until=rng.until)',
        ') -> list[MistakeCost]:\n    trades = await stats.closed_trades(session)',
        'the mistake-cost panel describes all time under any range',
        ("tests/test_ranges.py",),
    ),
    M(
        'range-ignored-by-by-playbook',
        'backend/ad_journal/api/routes/stats.py',
        ') -> list[PlaybookPerformance]:\n    trades = await stats.closed_trades(session, since=rng.since, until=rng.until)',
        ') -> list[PlaybookPerformance]:\n    trades = await stats.closed_trades(session)',
        'the by-playbook panel describes all time under any range',
        ("tests/test_ranges.py",),
    ),
    M(
        'range-ignored-by-by-emotion',
        'backend/ad_journal/api/routes/stats.py',
        ') -> list[EmotionPerformance]:\n    trades = await stats.closed_trades(session, since=rng.since, until=rng.until)',
        ') -> list[EmotionPerformance]:\n    trades = await stats.closed_trades(session)',
        'the by-emotion panel describes all time under any range',
        ("tests/test_ranges.py",),
    ),
    M(
        'range-ignored-by-by-hour',
        'backend/ad_journal/api/routes/stats.py',
        ') -> list[HourBucket]:\n    trades = await stats.closed_trades(session, since=rng.since, until=rng.until)',
        ') -> list[HourBucket]:\n    trades = await stats.closed_trades(session)',
        'the by-hour panel describes all time under any range',
        ("tests/test_ranges.py",),
    ),
    M(
        'range-ignored-by-signal-split',
        'backend/ad_journal/api/routes/stats.py',
        ') -> SignalSplit:\n    trades = await stats.closed_trades(session, since=rng.since, until=rng.until)',
        ') -> SignalSplit:\n    trades = await stats.closed_trades(session)',
        'the signal-split panel describes all time under any range',
        ("tests/test_ranges.py",),
    ),
    # ══════════════════════════════════════════════════════════════════
    #  Static containment
    # ══════════════════════════════════════════════════════════════════
    M(
        "static-no-containment",
        "backend/ad_journal/static.py",
        "        resolved.relative_to(root_real)\n    except ValueError:\n        return None",
        "        resolved.relative_to(root_real)\n    except ValueError:\n        pass",
        "a resolved path outside the bundle directory is served",
        ("tests/test_static_containment.py",),
    ),
    # ══════════════════════════════════════════════════════════════════
    #  The fixture guard, which was itself last round's repair
    # ══════════════════════════════════════════════════════════════════
    M(
        "fixtures-identifier-rule-matches-nothing",
        "tests/test_fixture_content.py",
        'IDENTIFIER_ATTRIBUTE = re.compile(r"(?i)(id|ref)$")',
        'IDENTIFIER_ATTRIBUTE = re.compile(r"(?i)^(nothing-matches-this)$")',
        "the identifier rule stops examining any attribute",
        ("tests/test_fixture_content.py",),
    ),
    M(
        "fixtures-symbol-rule-accepts-anything",
        "tests/test_fixture_content.py",
        "            if underlying not in RESERVED_SYMBOLS:\n                found.append(f\"{attribute}={value}\")",
        "            if False:\n                found.append(f\"{attribute}={value}\")",
        "a real ticker in a fixture is accepted",
        ("tests/test_fixture_content.py",),
    ),
    M(
        "fixtures-date-window-removed",
        "tests/test_fixture_content.py",
        "EARLIEST_YEAR = 2030",
        "EARLIEST_YEAR = 1970",
        "a fixture may carry a date from real trading activity",
        ("tests/test_fixture_content.py",),
    ),
    # ══════════════════════════════════════════════════════════════════
    #  The contamination guard
    # ══════════════════════════════════════════════════════════════════
    M(
        "scan-finds-nothing",
        "tools/contamination/scan.py",
        "            group = digests.get(candidate)",
        "            group = None",
        "phrase matching stops working while the guard still reports clean",
        ("tests/test_contamination_scanner.py",),
    ),
    M(
        "scan-symbols-disabled",
        "tools/contamination/scan.py",
        '            for token in re.findall(r"\\b[A-Z][A-Z0-9.]{1,7}\\b", line):',
        '            for token in re.findall(r"\\b(?!)[A-Z]\\b", line):',
        "symbol matching stops working",
        ("tests/test_contamination_scanner.py",),
    ),
    M(
        "scan-empty-fingerprints-allowed",
        "tools/contamination/scan.py",
        '    if not data.get("entries"):',
        "    if False:",
        "a guard with nothing in it is accepted and approves everything",
        ("tests/test_contamination_scanner.py",),
    ),
    # ══════════════════════════════════════════════════════════════════
    #  Repository hygiene and the claims rule itself
    # ══════════════════════════════════════════════════════════════════
    M(
        "pyproject-unpinned",
        "pyproject.toml",
        '    "fastapi==0.141.1",',
        '    "fastapi",',
        "a dependency goes back to resolving whatever is newest",
        ("tests/test_repo_hygiene.py",),
    ),
    M(
        "readme-claim-without-a-test",
        "README.md",
        "## Security notes\n",
        "## Security notes\n\n- **Nothing here is enforced by any test.** Added by the\n  mutation run to check that a new claim without a named test fails.\n",
        "a new security claim is added with no test named against it",
        ("tests/test_claims.py",),
    ),
    M(
        "docstring-names-a-test-that-does-not-exist",
        "backend/ad_journal/api/limits.py",
        "Enforced by tests/test_hardening.py::"
        "test_an_oversized_login_body_is_refused_before_parsing",
        # Assembled from pieces so this file does not itself contain a
        # dangling reference. tests/test_claims.py scans every file in
        # the tree for `Enforced by` and resolves what it finds, and the
        # mutation that proves it works must not be a finding of its
        # own. An exclusion list would have made this file the one place
        # nothing checks.
        "Enforced by tests/test_hardening.py::" + "test_a_test_that_was_renamed_away",
        "a docstring points at a test that no longer exists",
        ("tests/test_claims.py",),
    ),
    # ══════════════════════════════════════════════════════════════════
    #  The third audit's findings
    # ══════════════════════════════════════════════════════════════════
    M(
        "guard-docs-by-path-string",
        "backend/ad_journal/api/guard.py",
        "        if any(route is known for known in getattr(app.state, \"docs_routes\", ())):",
        "        if route.path in DOCS_PATHS:",
        "the documentation exemption goes back to a path a caller can be named after",
        ("tests/test_auth_guard.py",),
    ),
    M(
        "guard-floor-is-a-token-threshold",
        "backend/ad_journal/api/guard.py",
        "MINIMUM_AUDITABLE_ROUTES = 30",
        "MINIMUM_AUDITABLE_ROUTES = 2",
        "the route floor goes back to a threshold of two against thirty-six routes",
        ("tests/test_auth_guard.py",),
    ),
    M(
        "guard-walker-needs-methods",
        "backend/ad_journal/api/guard.py",
        "    if hasattr(node, \"path\"):\n        yield node",
        "    if hasattr(node, \"path\") and hasattr(node, \"methods\"):\n        yield node",
        "a websocket or a bare mount becomes invisible to the audit again",
        ("tests/test_auth_guard.py",),
    ),
    M(
        "guard-unknown-method-is-a-verb",
        "backend/ad_journal/api/guard.py",
        'UNKNOWN_METHOD = "*"',
        'UNKNOWN_METHOD = "GET"',
        "a route with no methods can be matched by an opt-out entry",
        ("tests/test_auth_guard.py",),
    ),
    M(
        "sync-secret-plain-comparison",
        "backend/ad_journal/security/dependencies.py",
        'if not secrets.compare_digest(presented, configured.encode("utf-8")):',
        'if presented != configured.encode("utf-8"):',
        "the sync secret is compared in a way that leaks its prefix by timing",
        ("tests/test_sync_secret.py",),
    ),
    M(
        "sync-unconfigured-is-permitted",
        "backend/ad_journal/security/dependencies.py",
        "        raise ApiError(\n            status_code=503,\n            code=\"sync_not_configured\",",
        "        return\n        raise ApiError(\n            status_code=503,\n            code=\"sync_not_configured\",",
        "an absent sync secret opens the endpoint instead of closing it",
        ("tests/test_sync_secret.py",),
    ),
    # Restores the comparison as it actually was: two strings. Encoding
    # the decoded header back to latin-1 -- the first mutation written
    # here -- reproduces the original bytes and changes nothing, which
    # is why it survived. It was the mutant that was wrong, not the
    # test.
    M(
        "sync-secret-compared-as-text",
        "backend/ad_journal/security/dependencies.py",
        'if not secrets.compare_digest(presented, configured.encode("utf-8")):',
        "if not secrets.compare_digest(\n        request.headers.get(SYNC_SECRET_HEADER, \"\"), configured\n    ):",
        "a non-ASCII header byte becomes an unhandled server error again",
        ("tests/test_sync_secret.py",),
    ),
    M(
        "limits-not-outermost",
        "backend/ad_journal/main.py",
        "    app.add_middleware(BodySizeLimitMiddleware)\n\n    return app",
        "    return app",
        "the body ceiling is not installed at all",
        ("tests/test_hardening.py",),
    ),
    M(
        "limits-refusal-without-headers",
        "backend/ad_journal/api/limits.py",
        "        headers += [\n            (name.encode(\"ascii\"), value.encode(\"ascii\"))\n            for name, value in SECURITY_HEADERS.items()\n        ]",
        "        headers += []",
        "the 413 an unauthenticated caller can provoke carries no security headers",
        ("tests/test_hardening.py",),
    ),
    M(
        "no-content-security-policy",
        "backend/ad_journal/security/headers.py",
        '    "Content-Security-Policy": CONTENT_SECURITY_POLICY,\n',
        "",
        "the content security policy is no longer sent",
        ("tests/test_hardening.py",),
    ),
    M(
        "policy-allows-inline-script",
        "backend/ad_journal/security/headers.py",
        '        "script-src \'self\'",',
        '        "script-src \'self\' \'unsafe-inline\'",',
        "the policy stops being the half that matters for injected markup",
        ("tests/test_hardening.py",),
    ),
    M(
        "validation-error-bypasses-the-envelope",
        "backend/ad_journal/main.py",
        "    app.add_exception_handler(RequestValidationError, handle_validation_error)\n",
        "",
        "schema validation answers in FastAPI's shape with the submitted value in it",
        ("tests/test_api.py",),
    ),
    M(
        "validation-error-echoes-the-input",
        "backend/ad_journal/errors.py",
        '            fields.append(location or "(body)")',
        '            fields.append(str(error))',
        "the rejection report carries the submitted value",
        ("tests/test_api.py",),
    ),
    M(
        "decimal-accepts-nan",
        "backend/ad_journal/flex/parser.py",
        "    return number if math.isfinite(number) else None",
        "    return number",
        "a NaN out of broker XML poisons every aggregate and breaks the JSON",
        ("tests/test_ingest_and_matching.py",),
    ),
    M(
        "flex-response-unbounded",
        "backend/ad_journal/flex/client.py",
        "                    if received > MAX_RESPONSE_BYTES:",
        "                    if False:",
        "the broker can answer with a response of any size",
        ("tests/test_flex_client.py",),
    ),
    M(
        "flex-ceiling-raised",
        "backend/ad_journal/flex/client.py",
        "MAX_RESPONSE_BYTES = 16 * 1024 * 1024",
        "MAX_RESPONSE_BYTES = 8 * 1024 * 1024 * 1024",
        "the response ceiling is widened past anything it could refuse",
        ("tests/test_flex_client.py",),
    ),
    M(
        "flush-guard-registered-per-call",
        "backend/ad_journal/db/session.py",
        "    if not event.contains(Session, \"before_flush\", guard_sealed_intents):\n        event.listen",
        "    if True:\n        event.listen",
        "the flush guard is registered again on every call",
        ("tests/test_intent_seal.py",),
    ),
    M(
        "rate-limit-keyed-on-the-caller",
        "backend/ad_journal/api/routes/auth.py",
        "def _client_key(request: Request) -> str:\n    return LOGIN_LIMIT_KEY",
        "def _client_key(request: Request) -> str:\n    client = request.client\n    return client.host if client else \"unknown\"",
        "the limiter keys on an address the deployment cannot distinguish",
        ("tests/test_auth_guard.py",),
    ),
    M(
        "audit-message-columns-unpinned",
        "tools/audit.py",
        "        unexpected = sorted({c.name for c in table.columns} - columns)",
        "        unexpected = []",
        "a new column on a broker table stops being a finding",
        ("tests/test_audit_tool.py",),
    ),
    M(
        "audit-env-example-missing-file",
        "tools/audit.py",
        "    if not path.is_file():\n        # `read` swallows the error",
        "    if False:\n        # `read` swallows the error",
        "a missing .env.example passes the check about its contents",
        ("tests/test_audit_tool.py",),
    ),
    M(
        "audit-path-context-exempts-the-line",
        "tools/audit.py",
        "            line = ALLOWED_PATH_CONTEXT.sub(lambda m: \" \" * len(m.group(0)), line)",
        "            if ALLOWED_PATH_CONTEXT.search(line):\n                continue",
        "one allowed mention suppresses every other path on the same line",
        ("tests/test_audit_tool.py",),
    ),
    M(
        "hygiene-forgets-the-broker-shapes",
        "tools/audit.py",
        "        if PLACEHOLDER.search(token) or len(set(token)) <= 2:\n            continue",
        "        if True:\n            continue",
        "a broker-shaped identifier anywhere in the tree stops being a finding",
        ("tests/test_repo_hygiene.py",),
    ),
    M(
        "claims-reads-one-spelling-only",
        "tests/test_claims.py",
        'TEST_REFERENCE = re.compile(r"\\b(tests/[\\w/]+\\.py|test_\\w+\\.py)(?:::(\\w+))?")',
        'TEST_REFERENCE = re.compile(r"Enforced by (tests/[\\w/]+\\.py)(?:::(\\w+))?")',
        "references in every other spelling stop being resolved",
        ("tests/test_claims.py",),
    ),
    # ══════════════════════════════════════════════════════════════════
    #  The fourth audit's findings
    # ══════════════════════════════════════════════════════════════════
    M(
        "redaction-root-handlers-only",
        "backend/ad_journal/errors.py",
        "    for logger in [logging.getLogger(), *known, *existing]:\n        attach(logger)",
        "    for logger in [logging.getLogger()]:\n        attach(logger)",
        "the filter reaches the root logger and nothing uvicorn owns",
        ("tests/test_log_redaction.py",),
    ),
    M(
        "redaction-handlers-not-loggers",
        "backend/ad_journal/errors.py",
        "        attach(logger)\n        for handler in list(logger.handlers):",
        "        for handler in list(logger.handlers):",
        "nothing survives a later dictConfig, which replaces handlers",
        ("tests/test_log_redaction.py",),
    ),
    M(
        "redaction-startup-swallows-the-refusal",
        "backend/ad_journal/main.py",
        # The exception type, not the body: `pass` before a `raise` is
        # unreachable and changes nothing, which is what the first
        # attempt at this mutant did and why it survived. Catching
        # something never raised lets the RuntimeError out as itself
        # instead of as a refusal to start.
        "    except RuntimeError as problem:",
        "    except ZeroDivisionError as problem:",
        "the install's refusal no longer becomes a refusal to start",
        ("tests/test_log_redaction.py",),
    ),
    M(
        "redaction-partial-attachment-accepted",
        "backend/ad_journal/errors.py",
        "    if uncovered:",
        "    if False:",
        "a gap in the coverage stops being an error",
        ("tests/test_log_redaction.py",),
    ),
    M(
        "redaction-lifespan-does-not-reinstall",
        "backend/ad_journal/main.py",
        "    install_redaction()\n\n    engine = create_engine(",
        "    engine = create_engine(",
        "a handler installed after the factory ran is never filtered",
        ("tests/test_log_redaction.py",),
    ),
    M(
        "redaction-forgets-the-server-loggers",
        "backend/ad_journal/errors.py",
        '    "uvicorn",\n    "uvicorn.error",\n    "uvicorn.access",',
        "",
        "the server's own loggers are not named, so a leak returns",
        ("tests/test_log_redaction.py",),
    ),
    M(
        "redaction-pattern-not-anchored",
        "backend/ad_journal/errors.py",
        'r"^\\[SQL:.*?(?=^\\[parameters:|\\Z)|^\\[parameters:.*?\\]\\s*$",\n    re.M | re.S,',
        'r"\\[SQL:.*?\\](?=\\s*(\\[parameters|$))|\\[parameters:.*?\\]",\n    re.S,',
        "a bracket in a value truncates the redaction again",
        ("tests/test_log_redaction.py",),
    ),
    M(
        "engine-shows-parameters",
        "backend/ad_journal/db/session.py",
        "        database_url, echo=echo, future=True, hide_parameters=True",
        "        database_url, echo=echo, future=True, hide_parameters=False",
        "bound parameters go back into every exception string",
        ("tests/test_log_redaction.py",),
    ),
    M(
        "driver-loggers-follow-the-level",
        "backend/ad_journal/main.py",
        "    for name in NOISY_LOGGERS:\n        logging.getLogger(name).setLevel(NOISY_LOGGER_FLOOR)",
        "    for name in []:\n        logging.getLogger(name).setLevel(NOISY_LOGGER_FLOOR)",
        "LOG_LEVEL=debug writes every bound parameter of every statement",
        ("tests/test_log_redaction.py",),
    ),
    M(
        "driver-floor-lowered-to-debug",
        "backend/ad_journal/main.py",
        "NOISY_LOGGER_FLOOR = logging.WARNING",
        "NOISY_LOGGER_FLOOR = logging.DEBUG",
        "the pin stops holding the drivers down",
        ("tests/test_log_redaction.py",),
    ),
    M(
        "root-level-not-set-explicitly",
        "backend/ad_journal/main.py",
        '    logging.getLogger().setLevel(settings.log_level.upper())',
        "    pass",
        "LOG_LEVEL is ignored whenever logging was configured first",
        ("tests/test_log_redaction.py",),
    ),
    M(
        "login-limit-checked-before-verification",
        "backend/ad_journal/api/routes/auth.py",
        "    stored = settings.app_password_hash.get_secret_value()\n    if not await passwords.verify_password_async(body.password, stored):",
        "    if not login_limiter.check(key):\n        raise ApiError(429, \"too_many_attempts\", \"Too many.\")\n    stored = settings.app_password_hash.get_secret_value()\n    if not await passwords.verify_password_async(body.password, stored):",
        "a refusal in front of the password: the owner is locked out again",
        ("tests/test_login_limits.py",),
    ),
    M(
        "login-success-does-not-reset",
        "backend/ad_journal/api/routes/auth.py",
        "    login_limiter.reset(key)",
        "    pass",
        "signing in leaves the window full",
        ("tests/test_login_limits.py",),
    ),
    M(
        "login-route-never-records",
        "backend/ad_journal/api/routes/auth.py",
        "        login_limiter.record(key)",
        "        pass",
        "the route stops feeding the limiter, so the limit is permanently inert",
        ("tests/test_login_limits.py",),
    ),
    M(
        "login-window-is-a-second",
        "backend/ad_journal/security/ratelimit.py",
        "login_limiter = FixedWindowLimiter(max_attempts=8, window_seconds=300)",
        "login_limiter = FixedWindowLimiter(max_attempts=8, window_seconds=1)",
        "the window is short enough that the limit refuses nothing",
        ("tests/test_login_limits.py",),
    ),
    M(
        "login-attempts-raised-out-of-reach",
        "backend/ad_journal/security/ratelimit.py",
        "login_limiter = FixedWindowLimiter(max_attempts=8, window_seconds=300)",
        "login_limiter = FixedWindowLimiter(max_attempts=100000, window_seconds=300)",
        "the limit is high enough to refuse nothing",
        ("tests/test_login_limits.py",),
    ),
    M(
        "limiter-never-prunes",
        "backend/ad_journal/security/ratelimit.py",
        "        cutoff = now - self.window_seconds\n        return [t for t in self._hits.get(key, []) if t > cutoff]",
        "        return list(self._hits.get(key, []))",
        "attempts are never forgotten, so the window never rolls",
        ("tests/test_login_limits.py",),
    ),
    M(
        "verification-on-the-event-loop",
        "backend/ad_journal/security/passwords.py",
        "    async with _slots():\n        return await run_in_threadpool(verify_password, password, stored)",
        "    return verify_password(password, stored)",
        "argon2 runs on the event loop and blocks every other request",
        ("tests/test_login_limits.py",),
    ),
    M(
        "verification-uncapped",
        "backend/ad_journal/security/passwords.py",
        "MAX_CONCURRENT_VERIFICATIONS = 4",
        "MAX_CONCURRENT_VERIFICATIONS = 10000",
        "nothing bounds how many hashes run at once",
        ("tests/test_login_limits.py",),
    ),
    M(
        "login-soft-limit-never-refuses",
        "backend/ad_journal/api/routes/auth.py",
        "        if not login_limiter.check(key):",
        "        if False:",
        "the soft limit stops refusing anything",
        ("tests/test_login_limits.py",),
    ),
    M(
        "claims-floor-is-a-noop",
        "tests/test_claims.py",
        "    if count < minimum:",
        "    if False:",
        "every floor in the claims module stops firing",
        ("tests/test_claims.py",),
    ),
    M(
        "claims-parity-blind",
        "tests/test_claims.py",
        "    for claim in sorted(stated - registered):",
        "    for claim in sorted(set()):",
        "a claim with no test named stops being a finding",
        ("tests/test_claims.py",),
    ),
    M(
        "claims-accepts-structural-only",
        "tests/test_claims.py",
        "    if not [r for r in references if not is_structural(r)]:",
        "    if False:",
        "a claim held up only by a syntax tree is accepted again",
        ("tests/test_claims.py",),
    ),
    M(
        "claims-empty-reference-list-allowed",
        "tests/test_claims.py",
        "    if not references:\n        return [f\"{claim!r} names no test at all\"]",
        "    if False:\n        return [f\"{claim!r} names no test at all\"]",
        "a registry entry naming nothing is accepted",
        ("tests/test_claims.py",),
    ),
    M(
        "claims-verification-row-needs-nothing",
        "tests/test_claims.py",
        "        elif not named:",
        "        elif False:",
        "a verification row can claim execution and name no test",
        ("tests/test_claims.py",),
    ),
    M(
        "claims-structural-reader-ignores-helpers",
        "tests/test_claims.py",
        "    for name in list(used):\n        helper = defined.get(name)",
        "    for name in []:\n        helper = defined.get(name)",
        "a structural test hidden one call deep reads as behavioural",
        ("tests/test_claims.py",),
    ),
    M(
        "suite-size-floor-removed",
        "tests/test_mutation_honesty.py",
        "MIN_COLLECTED_TESTS = 800",
        "MIN_COLLECTED_TESTS = 0",
        "a whole module can be switched off without the count noticing",
        ("tests/test_mutation_honesty.py",),
    ),
    M(
        "suite-mark-reader-sees-nothing",
        "tests/test_mutation_honesty.py",
        "            for child in ast.walk(node.value):\n                if isinstance(child, ast.Attribute) and child not in inner:",
        "            for child in []:\n                if isinstance(child, ast.Attribute) and child not in inner:",
        "a module-level skip mark stops being visible",
        ("tests/test_mutation_honesty.py",),
    ),
    M(
        "audit-drops-credential-shapes",
        "tools/audit.py",
        '    ("credential shapes", check_credential_shapes),\n',
        "",
        "the audit stops looking for anything shaped like a real credential",
        ("tests/test_audit_tool.py", "tests/test_repo_hygiene.py"),
    ),
    M(
        "audit-shapes-match-nothing",
        "tools/audit.py",
        "    for token in IDENTIFIER_TOKEN.findall(line):",
        "    for token in []:",
        "an account number or a token in a tracked file stops being a finding",
        ("tests/test_repo_hygiene.py",),
    ),
    M(
        "audit-shapes-forget-paper-accounts",
        "tools/audit.py",
        '    (re.compile(r"D?U\\d{7}$"), "a broker account number"),',
        '    (re.compile(r"U\\d{7}$"), "a broker account number"),',
        "a paper account number stops being recognised",
        ("tests/test_repo_hygiene.py",),
    ),
    # Writing index.html is not what registers the catch-all -- an
    # existing directory is -- so the first version of this mutant
    # changed nothing and survived for being equivalent. The static root
    # is what matters.
    M(
        "audit-route-table-without-a-frontend",
        "tools/audit.py",
        "        app = create_app(make_settings(static_root=bundle))",
        '        app = create_app(make_settings(static_root="./does-not-exist"))',
        "the route table goes back to describing an application with no catch-all",
        ("tests/test_audit_tool.py",),
    ),
    M(
        "audit-bulk-assets-unbounded",
        "tools/audit.py",
        "        MIN_TRACKED_FILES <= rest < 200 and len(bulk) <= MAX_BULK_ASSETS,",
        "        MIN_TRACKED_FILES <= rest < 200,",
        "the carved-out asset directory stops having a ceiling of its own",
        ("tests/test_audit_tool.py",),
    ),
    M(
        "config-local-switch-permits-plaintext-flex",
        "backend/ad_journal/config.py",
        "    if flex_url.scheme != \"https\" and not loopback and not s.allow_insecure_flex_url:",
        "    if flex_url.scheme != \"https\" and not s.allow_insecure_local:",
        "the switch meaning `nothing can reach me` lets the token cross the wire in clear",
        ("tests/test_config_fail_closed.py",),
    ),
    M(
        "config-plaintext-flex-always-allowed",
        "backend/ad_journal/config.py",
        "    loopback = flex_url.hostname in {\"127.0.0.1\", \"::1\", \"localhost\"}",
        "    loopback = True",
        "any plaintext Flex endpoint is accepted",
        ("tests/test_config_fail_closed.py",),
    ),
    M(
        "fonts-imported-from-a-third-party-again",
        "frontend/src/css.js",
        "const makeCSS = (T) => `\n/* The typefaces are vendored",
        "const makeCSS = (T) => `\n@import url('https://example.invalid/css2?family=Anything');\n/* The typefaces are vendored",
        "the interface fetches its stylesheet from somewhere else again",
        ("tests/test_frontend_assets.py",),
    ),
    M(
        "fonts-declared-but-not-vendored",
        "frontend/public/fonts/fonts.css",
        "src: url(/fonts/archivo-400-normal-latin.woff2)",
        "src: url(/fonts/not-vendored-at-all.woff2)",
        "a declared face points at a file that is not there",
        ("tests/test_frontend_assets.py",),
    ),
    M(
        "csp-style-src-widened",
        "backend/ad_journal/security/headers.py",
        "        \"style-src 'self' 'unsafe-inline'\",",
        "        \"style-src *\",",
        "the policy stops constraining where styles come from",
        ("tests/test_hardening.py",),
    ),
    M(
        "csp-font-src-dropped",
        "backend/ad_journal/security/headers.py",
        "        \"font-src 'self'\",\n",
        "",
        "font-src falls back to default-src and stops being stated",
        ("tests/test_hardening.py",),
    ),
    M(
        "csp-frame-ancestors-widened",
        "backend/ad_journal/security/headers.py",
        "        \"frame-ancestors 'none'\",",
        "        \"frame-ancestors *\",",
        "the journal can be framed by anything",
        ("tests/test_hardening.py",),
    ),
    M(
        "lock-installed-without-hashes",
        "Dockerfile",
        "--require-hashes -r requirements.lock",
        "-r requirements.lock",
        "the build stops checking what it downloaded",
        ("tests/test_dependency_lock.py",),
    ),
    M(
        "review-leaves-the-collection-unloaded",
        "backend/ad_journal/api/routes/trades.py",
        "        review.mistakes = []\n        session.add(review)",
        "        session.add(review)",
        "writing the first review of a trade is a 500 again",
        ("tests/test_api.py",),
    ),
    M(
        "compose-publishes-on-every-interface",
        "docker-compose.yml",
        '      - "127.0.0.1:${APP_PORT:-8000}:8000"',
        '      - "${APP_PORT:-8000}:8000"',
        "the API is published on every interface the host has",
        ("tests/test_repo_hygiene.py",),
    ),
    M(
        "compose-database-on-every-interface",
        "docker-compose.yml",
        '      - "127.0.0.1:${POSTGRES_HOST_PORT:-5432}:5432"',
        '      - "${POSTGRES_HOST_PORT:-5432}:5432"',
        "the database is published on every interface the host has",
        ("tests/test_repo_hygiene.py",),
    ),
    M(
        "gitignore-forgets-statements-as-pdf",
        ".gitignore",
        "*.pdf\n*.ofx",
        "*.ofx",
        "a broker statement as a PDF stops being denied",
        ("tests/test_repo_hygiene.py",),
    ),
    M(
        "decimal-accepts-infinity-only",
        "backend/ad_journal/flex/parser.py",
        "    return number if math.isfinite(number) else None",
        "    return number if number == number else None",
        "infinity gets through while NaN is still caught",
        ("tests/test_ingest_and_matching.py",),
    ),
    M(
        "sync-secret-compared-as-text-again",
        "backend/ad_journal/security/dependencies.py",
        "    presented = b\"\"\n    wanted = SYNC_SECRET_HEADER.lower().encode(\"ascii\")",
        "    presented = request.headers.get(SYNC_SECRET_HEADER, \"\")\n    wanted = SYNC_SECRET_HEADER.lower().encode(\"ascii\")",
        "a non-ASCII header byte is an unhandled server error again",
        ("tests/test_sync_secret.py",),
    ),
    # ══════════════════════════════════════════════════════════════════
    #  The fifth audit's findings
    # ══════════════════════════════════════════════════════════════════
    M(
        "claims-classifier-blind-to-file-reads",
        "tests/test_claims.py",
        '    "read_text", "read_bytes", "open", "rglob", "iterdir", "glob",\n    "Path", "readlines",',
        "",
        "a test that only reads a file reads as behavioural again",
        ("tests/test_claims.py",),
    ),
    M(
        "csp-checks-only-a-build-artefact",
        "tests/test_csp_enforcement.py",
        '    found = [FRONTEND / "index.html"]',
        "    found = []",
        "the policy checks go back to skipping on every clone with no build",
        ("tests/test_csp_enforcement.py",),
    ),
    M(
        "csp-inline-script-not-detected",
        "tests/test_csp_enforcement.py",
        'INLINE_SCRIPT = re.compile(r"<script(?![^>]*\\bsrc=)[^>]*>(.*?)</script>", re.S | re.I)',
        'INLINE_SCRIPT = re.compile(r"^(?!)never-matches")',
        "an inline script in the built page stops being a finding",
        ("tests/test_csp_enforcement.py",),
    ),
    M(
        "csp-event-handler-not-detected",
        "tests/test_csp_enforcement.py",
        'EVENT_HANDLER = re.compile(r"<[^>]*\\son[a-z]+\\s*=", re.I)',
        'EVENT_HANDLER = re.compile(r"^(?!)never-matches")',
        "an inline event handler stops being a finding",
        ("tests/test_csp_enforcement.py",),
    ),
    M(
        "csp-off-origin-accepted",
        "tests/test_csp_enforcement.py",
        '    if url.startswith("//"):\n        return False',
        "    if False:\n        return False",
        "a protocol-relative reference reads as same-origin",
        ("tests/test_csp_enforcement.py",),
    ),
    M(
        "fonts-licence-notices-dropped",
        "frontend/public/fonts/OFL.txt",
        "Copyright 2020 The JetBrains Mono Project Authors",
        "Copyright 2020 The Redacted Project Authors",
        "a redistributed font loses the notice the licence requires",
        ("tests/test_frontend_assets.py",),
    ),
    M(
        "fonts-directory-unbounded",
        "tests/test_frontend_assets.py",
        "    return sorted(present - declared - allowed)",
        "    return []",
        "an undeclared file in the carved-out directory stops being a finding",
        ("tests/test_frontend_assets.py",),
    ),
    M(
        "lock-forgets-the-platform-only-packages",
        "tools/lock.py",
        'PLATFORM_ONLY = ("uvloop",)',
        "PLATFORM_ONLY = ()",
        "the container runs plain asyncio while the lock claims completeness",
        ("tests/test_dependency_lock.py",),
    ),
    M(
        "lock-forgets-the-build-backend",
        "tools/lock.py",
        'BUILD_REQUIREMENTS = ("setuptools", "wheel")',
        "BUILD_REQUIREMENTS = ()",
        "the image fetches a build backend live, unpinned and unhashed",
        ("tests/test_dependency_lock.py",),
    ),
    M(
        "image-builds-in-isolation-again",
        "Dockerfile",
        "--no-deps --no-build-isolation .",
        "--no-deps .",
        "pip fetches a build backend into a throwaway environment",
        ("tests/test_dependency_lock.py",),
    ),
    M(
        "lock-absent-packages-ignored",
        "tests/test_dependency_lock.py",
        "    return sorted(set(absent) - allowed)",
        "    return []",
        "a package missing from both the lock and the environment passes",
        ("tests/test_dependency_lock.py",),
    ),
    M(
        "fonts-served-as-octet-stream",
        "backend/ad_journal/static.py",
        'mimetypes.add_type("font/woff2", ".woff2")',
        "pass",
        "a font is served with no type while nosniff tells the browser not to guess",
        ("tests/test_static_containment.py",),
    ),
    M(
        "hostile-fixture-made-harmless",
        "tests/hostile.py",
        'HOSTILE_SHORT = "a]b[\'c\\"d\\\\e%f{g}h<i>\\nj"',
        'HOSTILE_SHORT = "abcdefghij"',
        "the default test input stops carrying anything awkward",
        ("tests/test_log_redaction.py",),
    ),
    # ==================================================================
    #  The driver-error listener: round five's headline, and no mutants
    # ==================================================================
    M(
        "sanitise-listener-does-not-replace",
        "backend/ad_journal/db/sanitise.py",
        "    return SanitisedDatabaseError(sqlstate, constraint, marker=marker)",
        "    return None",
        "the driver's own exception reaches the caller with the row in it",
        ("tests/test_driver_redaction.py",),
    ),
    M(
        "sanitise-not-installed-on-the-engine",
        "backend/ad_journal/db/session.py",
        "    sanitise.install(engine)",
        "    pass",
        "the application's own engine gets no listener",
        ("tests/test_driver_redaction.py",),
    ),
    M(
        "sanitise-listener-does-not-take-effect",
        "backend/ad_journal/db/sanitise.py",
        "event.listen(target, \"handle_error\", _replace, retval=True)",
        "event.listen(target, \"handle_error\", _replace)",
        "the listener runs and its answer is discarded, so nothing is replaced",
        ("tests/test_driver_redaction.py",),
        "SQLAlchemy 2.0.52 honours an exception returned from handle_error "
        "whether or not retval=True was passed. Measured both ways against "
        "a real engine: both give SanitisedDatabaseError. The argument is "
        "kept because the documentation asks for it and a future version "
        "may require it again, but on the pinned version it changes "
        "nothing, so no test can tell the difference.",
    ),
    M(
        "sanitise-attaches-to-the-wrong-engine",
        "backend/ad_journal/db/sanitise.py",
        "    target = getattr(engine, \"sync_engine\", engine)",
        "    target = engine",
        "the listener is attached where handle_error never fires",
        ("tests/test_driver_redaction.py",),
    ),
    # ==================================================================
    #  The conflict answer, which is what keeps a duplicate off the log
    # ==================================================================
    M(
        "playbooks-no-catch-around-commit",
        "backend/ad_journal/api/routes/playbooks.py",
        "        if sanitise.is_integrity_error(problem):",
        "        if False:",
        "a duplicate that passes the pre-check answers 500, and a 500 is the leak",
        ("tests/test_api.py",),
    ),
    M(
        "playbooks-no-rollback-after-a-conflict",
        "backend/ad_journal/api/routes/playbooks.py",
        "    except Exception as problem:\n        await session.rollback()",
        "    except Exception as problem:\n        pass",
        "the failed transaction stays open and the next request fails too",
        ("tests/test_api.py",),
        "Two layers already do it. Every request gets its own session, and "
        "SQLAlchemy rolls a failed transaction back on the next use or on "
        "close regardless -- measured directly, a session left unrolled "
        "after a constraint failure answers the next statement normally. "
        "The note in the route said otherwise and has been corrected.",
    ),
    M(
        "playbooks-folds-one-side-in-python",
        "backend/ad_journal/api/routes/playbooks.py",
        "func.lower(Playbook.name) == func.lower(name)",
        "func.lower(Playbook.name) == name.lower()",
        "the pre-check compares two different lowercasings and stops matching",
        ("tests/test_api.py",),
    ),
    M(
        "playbooks-rename-onto-itself-is-refused",
        "backend/ad_journal/api/routes/playbooks.py",
        "    if excluding is not None:\n        query = query.where(Playbook.id != excluding)",
        "    if False:\n        query = query.where(Playbook.id != excluding)",
        "renaming a playbook to the name it already has is refused",
        ("tests/test_api.py",),
    ),
    # ==================================================================
    #  The migration engine, which had neither defence
    # ==================================================================
    M(
        "alembic-engine-shows-parameters",
        "backend/alembic/env.py",
        "        poolclass=NullPool,\n        hide_parameters=True,\n    )",
        "        poolclass=NullPool,\n    )",
        "a failing migration attaches the bound parameters again",
        ("tests/test_alembic_engine.py",),
    ),
    M(
        "alembic-engine-has-no-listener",
        "backend/alembic/env.py",
        "    sanitise.install(engine)",
        "    pass",
        "a migration that hits a constraint writes the row the driver named",
        ("tests/test_alembic_engine.py",),
    ),
    # ==================================================================
    #  A skip is not a pass
    # ==================================================================
    M(
        "skip-ceiling-does-not-fail-the-run",
        "tests/conftest.py",
        "        session.exitstatus = 1",
        "        pass",
        "the run reports the problem and still exits zero",
        ("tests/test_skip_ceiling.py",),
    ),
    M(
        "skip-ceiling-allows-any-reason",
        "tests/conftest.py",
        "        if not any(allowed in reason for allowed in ALLOWED_SKIPS)",
        "        if not any(allowed in reason for allowed in ALLOWED_SKIPS) and False",
        "a skip for any reason at all is accepted",
        ("tests/test_skip_ceiling.py",),
    ),
    M(
        "skip-ceiling-counts-nothing",
        "tests/conftest.py",
        "MAX_SKIPPED_TESTS = 2",
        "MAX_SKIPPED_TESTS = 500",
        "any number of tests may skip",
        ("tests/test_skip_ceiling.py",),
    ),
    # ==================================================================
    #  The three directives that were declared and never evaluated
    # ==================================================================
    M(
        "csp-base-check-never-matches",
        "tests/test_csp_enforcement.py",
        "BASE_TAG = re.compile(r\"\"\"<base",
        "BASE_TAG = re.compile(r\"\"\"<nosuchelement",
        "a page may re-point every relative URL at another origin",
        ("tests/test_csp_enforcement.py",),
    ),
    M(
        "csp-object-check-never-matches",
        "tests/test_csp_enforcement.py",
        "OBJECT_TAG = re.compile(r\"<(object|embed|applet)",
        "OBJECT_TAG = re.compile(r\"<(nosuchelement)",
        "a plugin element passes under object-src 'none'",
        ("tests/test_csp_enforcement.py",),
    ),
    M(
        "csp-form-check-never-matches",
        "tests/test_csp_enforcement.py",
        "FORM_ACTION = re.compile(r\"\"\"<form",
        "FORM_ACTION = re.compile(r\"\"\"<nosuchelement",
        "a form may post what someone typed to another origin",
        ("tests/test_csp_enforcement.py",),
    ),
    # ==================================================================
    #  Both architectures the base image offers
    # ==================================================================
    M(
        "lock-covers-one-architecture",
        "tools/lock.py",
        "    (\n        \"manylinux_2_28_aarch64\",\n        \"manylinux_2_17_aarch64\",\n        \"manylinux2014_aarch64\",\n    ),\n)",
        ")",
        "the lock goes back to x86_64 only and fails the build on arm64",
        ("tests/test_dependency_lock.py",),
    ),
    # ==================================================================
    #  What a guess costs, and what the cap costs the owner
    # ==================================================================
    M(
        "passwords-cap-is-not-a-cap",
        "backend/ad_journal/security/passwords.py",
        "MAX_CONCURRENT_VERIFICATIONS = 4",
        "MAX_CONCURRENT_VERIFICATIONS = 64",
        "the bound on concurrent argon2 hashes stops bounding anything",
        ("tests/test_login_limits.py",),
    ),
    M(
        "passwords-slots-are-shared-across-loops",
        "backend/ad_journal/security/passwords.py",
        "    weakref.WeakKeyDictionary()\n)",
        "    {}\n)",
        "a finished event loop is kept alive for the life of the process",
        ("tests/test_login_limits.py",),
    ),
    M(
        "passwords-argon2-is-turned-down",
        "backend/ad_journal/security/passwords.py",
        "_hasher = PasswordHasher()",
        "_hasher = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)",
        "guessing becomes free, and nothing is refused before verifying",
        ("tests/test_login_limits.py",),
    ),
    # ==================================================================
    #  The equivalent-mutant check
    # ==================================================================
    M(
        "mutate-everything-changes-something",
        "tools/mutate.py",
        "    return _code_fingerprint(text, mutant.path) != _code_fingerprint(\n        mutated, mutant.path\n    )",
        "    return True",
        "a mutant that compiles to what it replaced is reported as a survivor",
        ("tests/test_mutation_honesty.py",),
    ),
    M(
        "mutate-fingerprint-counts-line-numbers",
        "tools/mutate.py",
        "    return ast.dump(tree, include_attributes=False)\n",
        "    return ast.dump(tree, include_attributes=True)\n",
        "every mutant that shifts a line looks like a real change",
        ("tests/test_mutation_honesty.py",),
    ),
    M(
        "mutate-pass-is-not-stripped",
        "tools/mutate.py",
        "            if isinstance(block, list) and len(block) > 1:\n                kept = [s for s in block if not isinstance(s, ast.Pass)]",
        "            if isinstance(block, list) and len(block) > 1:\n                kept = list(block)",
        "a `pass` inserted beside other statements reads as a real change",
        ("tests/test_mutation_honesty.py",),
    ),
    # ==================================================================
    #  The handler half of the redaction coverage reader
    # ==================================================================
    M(
        "redaction-coverage-skips-handlers",
        "backend/ad_journal/errors.py",
        "        for index, handler in enumerate(logger.handlers):\n            coverage[f\"handler:{name}[{index}]\"] = filtered(handler)",
        "        for index, handler in enumerate([]):\n            coverage[f\"handler:{name}[{index}]\"] = filtered(handler)",
        "an unfiltered handler is invisible to the startup check",
        ("tests/test_log_redaction.py",),
    ),
    M(
        "noisy-logger-floor-is-info",
        "backend/ad_journal/main.py",
        "NOISY_LOGGER_FLOOR = logging.WARNING",
        "NOISY_LOGGER_FLOOR = logging.INFO",
        "statement logging is switched on for every deployment",
        ("tests/test_log_redaction.py",),
    ),
    M(
        "redact-args-ignores-a-mapping",
        "backend/ad_journal/errors.py",
        "    if isinstance(args, dict):\n        return {key: clean(value) for key, value in args.items()}",
        "    if isinstance(args, dict):\n        return args",
        "a record formatted with %(name)s keeps its parameters",
        ("tests/test_log_redaction.py",),
    ),
    # ==================================================================
    #  The whitelist: only fields that cannot carry a row
    # ==================================================================
    M(
        "sanitise-ignores-structured-constraint",
        "backend/ad_journal/db/sanitise.py",
        "            raw = getattr(node, \"constraint_name\", None)",
        "            raw = None",
        "the driver's own constraint attribute is ignored again",
        ("tests/test_whitelist_only.py",),
    ),
    M(
        "sanitise-stops-at-orig",
        "backend/ad_journal/db/sanitise.py",
        "        nxt = getattr(node, \"orig\", None)\n        if nxt is None:",
        "        nxt = getattr(node, \"orig\", None)\n        if False:",
        "the chain stops at .orig, where asyncpg's attributes are not",
        ("tests/test_whitelist_only.py",),
    ),
    M(
        "sanitise-keeps-an-undeclared-name",
        "backend/ad_journal/db/sanitise.py",
        "        if constraint not in known_identifiers():\n            constraint = None",
        "        if False:\n            constraint = None",
        "a name this schema never declared is reported as a constraint",
        ("tests/test_whitelist_only.py",),
    ),
    M(
        "sanitise-sqlite-name-unchecked",
        "backend/ad_journal/db/sanitise.py",
        "        if target in known_identifiers():\n            return f\"{kind}:{target}\"",
        "        if True:\n            return f\"{kind}:{target}\"",
        "a name read from SQLite's message is kept without being checked",
        ("tests/test_whitelist_only.py",),
    ),
    M(
        "sanitise-whitelist-is-empty",
        "backend/ad_journal/db/sanitise.py",
        "    return frozenset(names)",
        "    return frozenset()",
        "the whitelist is empty, so every constraint name is discarded",
        ("tests/test_whitelist_only.py",),
    ),
    M(
        "sanitise-cause-sticks",
        "backend/ad_journal/db/sanitise.py",
        "    @property\n    def __cause__(self):  # noqa: D105 -- the docstring is on the class\n        return None\n\n    @__cause__.setter\n    def __cause__(self, value) -> None:\n        return None",
        "    pass",
        "the driver's exception is chained again and every traceback prints it",
        ("tests/test_whitelist_only.py",),
    ),
    M(
        "sanitise-context-sticks",
        "backend/ad_journal/db/sanitise.py",
        "    @property\n    def __context__(self):  # noqa: D105\n        return None\n\n    @__context__.setter\n    def __context__(self, value) -> None:\n        return None",
        "    pass",
        "the implicit context is kept and a traceback prints it",
        ("tests/test_whitelist_only.py",),
    ),
    M(
        "sanitise-data-error-is-a-conflict",
        "backend/ad_journal/db/sanitise.py",
        "            return exception.sqlstate.startswith(_INTEGRITY_CLASS)",
        "            return True",
        "a data-format failure answers 409 and says a name is taken",
        ("tests/test_whitelist_only.py",),
    ),
    M(
        "sanitise-integrity-class-widened",
        "backend/ad_journal/db/sanitise.py",
        "_INTEGRITY_CLASS = \"23\"",
        "_INTEGRITY_CLASS = \"2\"",
        "every class-2 SQLSTATE is read as a constraint violation",
        ("tests/test_whitelist_only.py",),
    ),
    M(
        "sanitise-fields-leaks-everything",
        "backend/ad_journal/db/sanitise.py",
        "    def fields(self) -> dict[str, str]:",
        "    def fields_unused(self) -> dict[str, str]:",
        "the method naming what may be logged is gone",
        ("tests/test_whitelist_only.py",),
    ),
    # ==================================================================
    #  The hostile fixture has to arrive as the shape it names
    # ==================================================================
    M(
        "hostile-shapes-not-fed-raw",
        "tests/test_hostile_reaches_the_pattern.py",
        "f\"DETAIL:  Key (name)=({value}) already exists, {CANARY_AFTER}.\\n\"",
        "f\"DETAIL:  Key (name)=({value!r}) already exists, {CANARY_AFTER}.\\n\"",
        "the shapes go back to reaching the rule through repr",
        ("tests/test_hostile_reaches_the_pattern.py",),
    ),
    M(
        "repr-guard-accepts-anything",
        "tests/test_hostile_reaches_the_pattern.py",
        "        if (file, name) not in REPR_IS_FAITHFUL",
        "        if False",
        "a hostile value may be interpolated through repr anywhere",
        ("tests/test_hostile_reaches_the_pattern.py",),
    ),
    M(
        "repr-guard-scans-nothing",
        "tests/test_hostile_reaches_the_pattern.py",
        "    for path in sorted(TESTS.rglob(\"test_*.py\")):",
        "    for path in []:",
        "the scan looks at no files and passes whatever is written",
        ("tests/test_hostile_reaches_the_pattern.py",),
    ),
    # ==================================================================
    #  Survivors an audit wrote, and the fixes for them
    # ==================================================================
    M(
        "409-echoes-the-existing-name",
        "backend/ad_journal/api/routes/playbooks.py",
        "        raise ApiError(409, \"playbook_name_taken\", \"A playbook already has that name.\")",
        "        raise ApiError(409, \"playbook_name_taken\", f\"A playbook already has that name: {name}.\")",
        "the conflict body starts carrying data back to whoever guessed",
        ("tests/test_api_postgres.py",),
    ),
    M(
        "driver-rule-covers-detail-only",
        "backend/ad_journal/errors.py",
        "    r\"^(?:DETAIL|HINT|CONTEXT|STATEMENT|LOCATION):",
        "    r\"^(?:DETAIL):",
        "HINT, CONTEXT, STATEMENT and LOCATION lines stop being removed",
        ("tests/test_hostile_reaches_the_pattern.py",),
    ),
    M(
        "dialect-fixture-falls-back-to-sqlite",
        "tests/dialects.py",
        "    admin = url.replace(\"postgresql://\", \"postgresql+asyncpg://\", 1)",
        "    admin = \"sqlite+aiosqlite:///:memory:\"  # url.replace()",
        "every dialect test runs twice against SQLite and reports both",
        ("tests/test_dialect_coverage.py",),
    ),
    M(
        "dialect-coverage-checks-nothing",
        "tests/test_dialect_coverage.py",
        "        markers = {m for m in ENGINE_MARKERS if m in source}",
        "        markers = set()",
        "a module that opens a database is no longer seen as one",
        ("tests/test_dialect_coverage.py",),
    ),
    M(
        "delete-commits-without-the-conflict-path",
        "backend/ad_journal/api/routes/playbooks.py",
        "    try:\n        await _commit_or_conflict(session)\n    except ApiError as conflict:",
        "    try:\n        await session.commit()\n    except ApiError as conflict:",
        "deleting a playbook answers 500 when something now refers to it",
        ("tests/test_api_postgres.py",),
    ),
    M(
        "seal-marker-not-carried",
        "backend/ad_journal/db/sanitise.py",
        "        marker = recognise(original)",
        "        marker = None",
        "the seal's third layer stops being recognisable and answers 500",
        ("tests/test_intent_seal.py",),
    ),
    M(
        "marker-accepts-any-text",
        "backend/ad_journal/db/sanitise.py",
        "        self.marker = marker if marker in RECOGNISED_MARKERS else None",
        "        self.marker = marker",
        "a token from a fixed set becomes free text again",
        ("tests/test_whitelist_only.py",),
    ),
    M(
        "excepthook-not-installed-for-migrations",
        "backend/alembic/env.py",
        "    install_excepthooks()",
        "    pass",
        "a failing migration prints its traceback with nothing in front of it",
        ("tests/test_migration_output.py",),
    ),
    M(
        "ci-recipe-under-the-audit-floor",
        "tools/contamination/ci_fixture.py",
        'NAMES = ("one", "two", "three", "four", "five", "six", "seven", "eight")',
        'NAMES = ("one", "two")',
        "no job that needs fingerprints can pass on a clean checkout",
        ("tests/test_contamination_scanner.py",),
    ),
    # `honesty-split-unenforced` stood here. Removed: its target is tests/test_suite_integrity.py, which this tool stands
    # down for every mutant run -- so the mutated lines never execute
    # and no test can reach them.
    # `preflight-skipped` stood here. Removed: its target is the call site inside main(), which no test runs; the
    # function itself is covered by
    # tests/test_suite_integrity.py::test_preflight_refuses_a_stale_anchor.
    M(
        "pytest-exit-four-is-a-kill",
        "tools/mutate.py",
        "    if result.returncode not in (0, 1):\n        raise SystemExit(",
        "    if False:\n        raise SystemExit(",
        "a run that never ran a test is counted as a kill",
        ("tests/test_mutation_honesty.py",),
    ),
    M(
        "trace-timeout-is-an-empty-answer",
        "tools/mutate.py",
        "            raise SystemExit(\n                f\"the trace run timed out after {RUN_TIMEOUT_SECONDS}s, so \"",
        "            return set() or SystemExit(\n                f\"the trace run timed out after {RUN_TIMEOUT_SECONDS}s, so \"",
        "a survivor whose trace timed out is excused as equivalent",
        ("tests/test_mutation_honesty.py",),
    ),
    M(
        "bounds-not-pinned",
        "tests/test_claims.py",
        "MIN_TEST_REFERENCES = 20",
        "MIN_TEST_REFERENCES = 1",
        "a floor may be lowered and every assertion against it moves too",
        ("tests/test_suite_integrity.py",),
    ),
    # ==================================================================
    #  Round seven: the logs nobody read
    # ==================================================================
    M(
        "db-log-keeps-the-row",
        "docker-compose.yml",
        "      - log_error_verbosity=terse",
        "      - log_error_verbosity=default",
        "PostgreSQL writes the failing row to its own log again",
        ("tests/test_database_log.py",),
    ),
    M(
        "db-log-keeps-the-statement",
        "docker-compose.yml",
        "      - log_min_error_statement=panic",
        "      - log_min_error_statement=error",
        "the failing statement, values inlined, is logged again",
        ("tests/test_database_log.py",),
    ),
    M(
        "no-excepthook-installed",
        "backend/ad_journal/errors.py",
        "    sys.excepthook = _hook\n    threading.excepthook = _thread_hook",
        "    pass",
        "the interpreter prints the driver's message for any unhandled failure",
        ("tests/test_excepthooks.py",),
    ),
    M(
        "thread-hook-not-installed",
        "backend/ad_journal/errors.py",
        "    threading.excepthook = _thread_hook",
        "    pass",
        "a failure on a worker thread prints the row",
        ("tests/test_excepthooks.py",),
    ),
    M(
        "app-does-not-install-excepthooks",
        "backend/ad_journal/main.py",
        "    install_excepthooks()\n\n    try:",
        "    pass\n\n    try:",
        "the application starts with the interpreter's own printer in place",
        ("tests/test_excepthooks.py",),
    ),
    M(
        "seal-trigger-loses-its-sqlstate",
        "backend/ad_journal/db/triggers.py",
        "                        USING ERRCODE = '{TRIGGER_SQLSTATE}',\n                              CONSTRAINT = '{TRIGGER_MESSAGE}';",
        "                        ;",
        "the trigger goes back to P0001 with no structured constraint",
        ("tests/test_seal_signal.py",),
    ),
    M(
        "marker-read-from-message-text",
        "backend/ad_journal/db/sanitise.py",
        "        if named and str(named) in RECOGNISED_MARKERS:",
        "        if named and str(named) in RECOGNISED_MARKERS or True:",
        "a name in a driver message decides whether the seal fired",
        ("tests/test_seal_signal.py",),
    ),
    M(
        "sqlite-marker-matched-loosely",
        "backend/ad_journal/db/sanitise.py",
        "            if marker in candidates:",
        "            if any(marker in c for c in candidates):",
        "a value containing the marker decides the branch again",
        ("tests/test_seal_signal.py",),
    ),
    M(
        "sqlstate-shape-unanchored",
        "backend/ad_journal/db/sanitise.py",
        "_SQLSTATE = re.compile(r\"^[0-9A-Z]{5}\\Z\")",
        "_SQLSTATE = re.compile(r\"^[0-9A-Z]{5}\")",
        "a SQLSTATE attribute carrying row content is kept whole",
        ("tests/test_whitelist_only.py",),
    ),
    M(
        "sqlite-fallback-ungated",
        "backend/ad_journal/db/sanitise.py",
        "    if constraint is None and _is_sqlite(exception):",
        "    if constraint is None:",
        "a PostgreSQL failure falls through to reading PostgreSQL's message",
        ("tests/test_whitelist_only.py",),
    ),
    M(
        "databases-shared-again",
        "tests/dialects.py",
        "        yield _isolated_database(admin, name)",
        "        yield admin",
        "every PostgreSQL test shares one database again",
        ("tests/test_database_isolation.py",),
    ),
    M(
        "repr-guard-sees-one-spelling",
        "tests/test_hostile_reaches_the_pattern.py",
        "            elif (\n                isinstance(node, ast.BinOp)\n                and isinstance(node.op, ast.Mod)",
        "            elif (\n                False\n                and isinstance(node.op, ast.Mod)",
        "a hostile value may reach repr through %r unseen",
        ("tests/test_hostile_reaches_the_pattern.py",),
    ),
    M(
        "bounds-completeness-unchecked",
        "tests/test_floors_that_must_not_stand_down.py",
        "            if name not in PINNED_BOUNDS.get(relative, {})",
        "            if False",
        "a new bound may be added with nothing pinning it",
        ("tests/test_floors_that_must_not_stand_down.py",),
    ),

    # ══════════════════════════════════════════════════════════════════
    #  Round eight: a callback that can raise can silently decline
    # ══════════════════════════════════════════════════════════════════
    #
    # Each of these narrows the guard's `except` so the callback's own
    # failure escapes -- which is what the handle_error listener was
    # doing for three rounds while the suite called it a flaky test.
    M(
        "log-filter-can-decline",
        "backend/ad_journal/errors.py",
        "            return self._redact(record)\n        except Exception:",
        "            return self._redact(record)\n        except ZeroDivisionError:",
        "a filter that fails propagates into the log call instead of blanking the record",
        ("tests/test_callbacks_never_decline.py",),
    ),
    M(
        "excepthook-can-decline",
        "backend/ad_journal/errors.py",
        "            return render()\n        except Exception:",
        "            return render()\n        except ZeroDivisionError:",
        "a hook that fails hands the interpreter back the original exception",
        ("tests/test_callbacks_never_decline.py",),
    ),
    M(
        "catch-all-logging-can-stop-the-response",
        "backend/ad_journal/errors.py",
        "    except Exception:  # noqa: BLE001 -- see above\n        pass",
        "    except ZeroDivisionError:  # noqa: BLE001 -- see above\n        pass",
        "a failure while logging makes Starlette render the original exception",
        ("tests/test_callbacks_never_decline.py",),
    ),
    M(
        "seal-recognition-can-stop-the-response",
        "backend/ad_journal/main.py",
        "            sealed = is_sealed_violation(exc)\n        except Exception:",
        "            sealed = is_sealed_violation(exc)\n        except ZeroDivisionError:",
        "deciding 409-or-500 can stop the response instead of falling back to 500",
        ("tests/test_callbacks_never_decline.py",),
    ),
    # No mutant makes the sweep read comments: turning an AST walk back
    # into a text search is not a small edit, which is the argument for
    # parsing in the first place. What can be weakened is its coverage,
    # so that is what this aims at -- the decorator form registers a
    # callback just as the call form does.
    M(
        "registration-sweep-misses-the-decorator",
        "tests/test_callbacks_never_decline.py",
        '                if named(decorator) == "listens_for":',
        "                if False:",
        "a callback registered by decorator is never swept",
        ("tests/test_callbacks_never_decline.py",),
    ),

    # ══════════════════════════════════════════════════════════════════
    #  Round nine: the listener's boundary, and the clean checkout
    # ══════════════════════════════════════════════════════════════════
    M(
        "listener-catches-only-exception",
        "backend/ad_journal/db/sanitise.py",
        "    except BaseException:  # noqa: BLE001",
        "    except Exception:  # noqa: BLE001",
        "an interrupt, a MemoryError or a cancelled request escapes the listener",
        ("tests/test_whitelist_only.py",),
    ),
    M(
        "degraded-path-allocates",
        "backend/ad_journal/db/sanitise.py",
        "        return _EMPTY_REPLACEMENT",
        "        return SanitisedDatabaseError(None, None)",
        "the degraded answer is built on the path that exists because building fails",
        ("tests/test_whitelist_only.py",),
    ),
    M(
        "shared-answer-keeps-its-traceback",
        "backend/ad_journal/db/sanitise.py",
        "        _EMPTY_REPLACEMENT.__traceback__ = None",
        "        pass",
        "frames from every earlier degraded failure stay attached to one object",
        ("tests/test_whitelist_only.py",),
    ),
    M(
        "ci-job-comparison-is-a-noop",
        "tests/test_contamination_scanner.py",
        "        if needed and FIXTURE not in joined:",
        "        if False:",
        "a job can run the suite with no fingerprint step and nothing notices",
        ("tests/test_contamination_scanner.py",),
    ),
    M(
        "engine-scan-matches-the-call-name",
        "tests/test_every_engine_is_covered.py",
        '        if original not in BUILDERS or not module.startswith("sqlalchemy"):',
        "        if name not in BUILDERS:",
        "an engine built through a renamed import is invisible to the sweep",
        ("tests/test_every_engine_is_covered.py",),
    ),

    # ══════════════════════════════════════════════════════════════════
    #  Round ten: the person's path, not only the machine's
    # ══════════════════════════════════════════════════════════════════
    M(
        "readme-drops-the-fixture-step",
        "README.md",
        "python tools/contamination/ci_fixture.py",
        "# python tools/contamination/ci_fixture.py",
        "the documented setup omits the step without which the suite exits non-zero",
        ("tests/test_documented_setup.py",),
    ),
    M(
        "readme-install-unconstrained",
        "README.md",
        'pip install -e ".[dev]" -c requirements.constraints.txt',
        'pip install -e ".[dev]"',
        "the documented install stops pinning to the lock and decays with time",
        ("tests/test_dependency_lock.py",),
    ),
    M(
        "extractor-reads-the-whole-page",
        "tools/stranger.py",
        '    body = re.split(r"^## ", body, maxsplit=1, flags=re.M)[0]',
        '    body = body',
        "commands from any later section count as documented setup",
        ("tests/test_documented_setup.py",),
    ),
    M(
        "extractor-counts-comments",
        "tools/stranger.py",
        '            if line and not line.startswith("#"):',
        '            if line:',
        "a commented-out command counts as a documented step",
        ("tests/test_documented_setup.py",),
    ),
    M(
        "constraints-carry-hashes",
        "tools/lock.py",
        '    constraints += [f"{name}=={entries[name][0]}" for name in sorted(entries)]',
        '    constraints += [f"{name}=={entries[name][0]} --hash=sha256:0" for name in sorted(entries)]',
        "the constraints file gains hash lines and every editable install fails",
        ("tests/test_dependency_lock.py",),
    ),
    # No mutant aims at the fixture writing its phrases whole.
    #
    # It cannot be written: the replacement text would be the
    # fingerprinted phrase itself, living permanently in this file,
    # which contaminates the tree by the guard's own definition whether
    # or not the mutant is applied. Attempted, and it failed the
    # contamination check in the unmutated tree.
    #
    # The control is inside
    # tests/test_contamination_scanner.py::test_the_fixture_does_not_contaminate_the_tree
    # instead, where the phrase is assembled at run time and never
    # written to a tracked file.

    # ══════════════════════════════════════════════════════════════════
    #  Round eleven: install() checks that it took
    # ══════════════════════════════════════════════════════════════════
    M(
        "install-does-not-check-it-took",
        "backend/ad_journal/db/sanitise.py",
        "    if dialect._has_events and _replace in attached:",
        "    if True:",
        "install returns without checking the listener it exists to add",
        ("tests/test_whitelist_only.py",),
    ),
    M(
        "install-trusts-the-registry",
        "backend/ad_journal/db/sanitise.py",
        "    listened = _replace not in list(dialect.dispatch.handle_error)",
        "    listened = not claimed_before",
        "install decides from event.contains, which answered for a dead engine",
        ("tests/test_whitelist_only.py",),
    ),
    M(
        "install-report-takes-any-value",
        "backend/ad_journal/db/sanitise.py",
        "        assert isinstance(value, (bool, int, tuple)), (",
        "        assert True or isinstance(value, (bool, int, tuple)), (",
        "the installation report stops refusing values that could carry a row",
        ("tests/test_whitelist_only.py",),
    ),
    # ── Files the application writes stay in the repository's data/ ──
    M(
        "confine-relative-to-the-working-directory",
        "backend/ad_journal/config.py",
        "        path = REPO_ROOT / path",
        "        path = Path.cwd() / path",
        "a relative data path is read against wherever the process started",
        ("tests/test_data_confinement.py",),
    ),
    M(
        "confine-not-resolved",
        "backend/ad_journal/config.py",
        "        return resolve_data_path(value)",
        "        return value",
        "the setting is kept as written, and each reader resolves it against its own working directory",
        ("tests/test_data_confinement.py",),
    ),
    M(
        "confine-not-checked",
        "backend/ad_journal/config.py",
        "        if value and not inside_data_root(value):",
        "        if False:",
        "a data path outside data/ starts the application",
        ("tests/test_data_confinement.py",),
    ),
    M(
        "confine-the-folder-itself",
        "backend/ad_journal/config.py",
        "    return path != root and path.is_relative_to(root)",
        "    return path.is_relative_to(root)",
        "data/ itself is accepted as a file path",
        ("tests/test_data_confinement.py",),
    ),
    # ── The launcher reuses only a server that proves it is this app ──
    M(
        "nonce-echo-not-checked",
        "backend/ad_journal/desktop/launcher.py",
        "    return response.status_code == 200 and hmac.compare_digest(echoed.encode(), nonce.encode())",
        "    return response.status_code == 200",
        "anything answering /healthz on the port is reused as this app",
        ("tests/test_desktop.py",),
    ),
    M(
        "nonce-fixed",
        "backend/ad_journal/desktop/launcher.py",
        "    nonce = secrets.token_hex(16)",
        '    nonce = "0" * 32',
        "the same nonce every launch, so another checkout's server proves itself",
        ("tests/test_desktop.py",),
    ),
    M(
        "nonce-echoed-to-any-caller",
        "backend/ad_journal/api/routes/health.py",
        "        if ours and hmac.compare_digest(asked.encode(), ours.encode()):",
        "        if ours:",
        "/healthz hands the nonce to whoever asks with anything",
        ("tests/test_desktop.py",),
    ),
    # ── The bridge answers only the app's own page ────────────────────
    M(
        "bridge-any-origin",
        "backend/ad_journal/desktop/bridge.py",
        "        return ours is not None and _origin(current) == ours",
        "        return ours is not None",
        "the bridge syncs for whatever page the window is on",
        ("tests/test_desktop.py",),
    ),
    M(
        "bridge-sync-unguarded",
        "backend/ad_journal/desktop/bridge.py",
        "    @_only_on_the_apps_page\n    def sync(self) -> dict | None:",
        "    def sync(self) -> dict | None:",
        "sync answers a page that is not the app's",
        ("tests/test_desktop.py",),
    ),
    M(
        "bridge-auto-sync-unguarded",
        "backend/ad_journal/desktop/bridge.py",
        "    @_only_on_the_apps_page\n    def auto_sync(self) -> dict | None:",
        "    def auto_sync(self) -> dict | None:",
        "auto_sync asks the server for a page that is not the app's",
        ("tests/test_desktop.py",),
    ),
    M(
        "bridge-last-result-unguarded",
        "backend/ad_journal/desktop/bridge.py",
        "    @_only_on_the_apps_page\n    def last_result(self) -> dict | None:",
        "    def last_result(self) -> dict | None:",
        "the last Sync result, contracts and times, is handed to any page",
        ("tests/test_desktop.py",),
    ),
    # ── A verdict is final only on enough evidence ────────────────────
    M(
        "verdict-evidence-fills",
        "backend/ad_journal/services/exec_ids.py",
        '        and int(verdict.get("covered") or 0) >= MIN_FINAL_FILLS',
        '        and int(verdict.get("covered") or 0) >= 1',
        "one fill is enough to stop comparing and match live fills by ID",
        ("tests/test_exec_ids.py",),
    ),
    M(
        "verdict-evidence-days",
        "backend/ad_journal/services/exec_ids.py",
        '        and int(verdict.get("days") or 0) >= MIN_FINAL_DAYS',
        '        and int(verdict.get("days") or 0) >= 1',
        "one day of fills is enough to stop comparing",
        ("tests/test_exec_ids.py",),
    ),
    M(
        "verdict-stored-flag-trusted",
        "backend/ad_journal/services/exec_ids.py",
        '    return bool(verdict and verdict.get("verdict") in FINAL and enough_evidence(verdict))',
        '    return bool(verdict and (verdict.get("final") is True or (verdict.get("verdict") in FINAL and enough_evidence(verdict))))',
        "a verdict recorded final under the old rule stays final without the evidence",
        ("tests/test_exec_ids.py",),
    ),
    M(
        "verdict-so-far-said-final",
        "backend/ad_journal/services/exec_ids.py",
        "    if word in FINAL and not final:",
        "    if False:",
        "a verdict short of the evidence is described as settled",
        ("tests/test_exec_ids.py",),
    ),
    # ── The audit fails on dates from the window of real use ──────────
    M(
        "date-window-not-failed",
        "tools/audit.py",
        "                elif reached:",
        "                elif False:",
        "a date from the window of real use passes the audit",
        ("tests/test_audit_tool.py",),
    ),
    M(
        "date-window-yearless-ignored",
        "tools/audit.py",
        "            for candidate in ([year] if year else range(REAL_WINDOW_START.year, today.year + 1)):",
        "            for candidate in ([year] if year else []):",
        "a day and month without a year, as a test name spells it, passes",
        ("tests/test_audit_tool.py",),
    ),
    M(
        "date-window-stale-allowance-ignored",
        "tools/audit.py",
        "        not hits and not stale,",
        "        not hits,",
        "an allowance outliving its date stays in the list unremarked",
        ("tests/test_audit_tool.py",),
    ),
]


# ══════════════════════════════════════════════════════════════════════
#  Running them
# ══════════════════════════════════════════════════════════════════════


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def working_tree_is_clean() -> bool:
    result = subprocess.run(
        ["git", "-C", str(REPO), "status", "--porcelain"],
        capture_output=True, text=True,
    )
    return result.returncode == 0 and not result.stdout.strip()


# A mutant that makes the suite hang rather than fail produces no
# result at all: the run stops on it and reports nothing about anything.
# One did -- raising a limit constant turned a test that loops up to
# that limit into a hundred thousand password hashes.
#
# The suite took about three minutes when this was set at fifteen.
# Later it took twenty on the development machine with other
# servers running beside it, every baseline timed out, and -- before the
# baseline told the two apart -- each was reported as a suite that does
# not pass. Forty still stops a hang; it no longer stops the suite.
RUN_TIMEOUT_SECONDS = 2400


def self_referential_modules() -> list[str]:
    """Test modules that read this file, and therefore this file's anchors.

    Every mutant makes its own anchor occur zero times instead of once.
    Any test that checks that is guaranteed to fail while a mutant is
    applied -- so its failure says nothing about the mutant, and
    counting it as a kill launders every survivor into a kill. That is
    exactly what happened: the confirming full-suite run failed for
    every mutant, always, and the tool reported a hundred per cent.

    Computed rather than listed, so a new test that imports this module
    is covered the day it is written rather than the day someone
    remembers this list exists.

    Enforced by tests/test_mutation_honesty.py.
    """
    found = []
    for path in sorted((REPO / "tests").glob("test_*.py")):
        text = path.read_text(encoding="utf-8", errors="replace")
        if re.search(r"^\s*import mutate\b|^\s*from mutate\b", text, re.M):
            found.append(path.relative_to(REPO).as_posix())
    return found


def pytest_command(selection: tuple[str, ...], *, baseline: bool) -> list[str]:
    """The exact command a run issues, as a value a test can inspect.

    Separated from running it so that what gets deselected can be
    asserted without a four-minute subprocess.
    """
    command = [
        sys.executable, "-m", "pytest", "-x", "-q", "--no-header",
        "-p", "no:cacheprovider",
    ]
    if not baseline:
        for module in self_referential_modules():
            command += ["--ignore", module]
    return command + list(selection)


def run_pytest(selection: tuple[str, ...], *, baseline: bool = False) -> bool:
    """True if the suite passed -- meaning the mutant was NOT caught.

    A timeout counts as not passing. It is reported separately, because
    "the suite hung" and "a test failed" are different facts and only
    the second one means the mutant was caught by something.

    Modules that read this file's anchors are deselected while a mutant
    is applied, and only then: the baseline run includes them, because
    on an unmutated tree they are ordinary tests and have to pass.
    """
    command = pytest_command(selection, baseline=baseline)
    try:
        result = subprocess.run(
            command,
            cwd=str(REPO),
            capture_output=True,
            text=True,
            timeout=RUN_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        timed_out.append(" ".join(selection) or "the whole suite")
        return False

    # 0 passed, 1 a test failed, 5 nothing was collected. Anything else
    # -- 2 usage, 3 internal, 4 a bad command line -- means pytest never
    # ran a test, and `returncode == 0` read that as "the suite passed",
    # which the caller then read as a kill. A stale `tests=` path gives
    # exit 4, so a mutant whose named module had been renamed was
    # reported killed with no test having run and no whole-suite
    # confirmation.
    if result.returncode not in (0, 1):
        raise SystemExit(
            f"pytest exited {result.returncode} for "
            f"{' '.join(selection) or 'the whole suite'}, which means it did "
            f"not run tests. A run that did not happen is not a kill.\n"
            + (result.stderr or "")[-2000:]
        )
    return result.returncode == 0


timed_out: list[str] = []


def read(path: Path) -> tuple[bytes, str, bool]:
    """Raw bytes, the text with newlines folded, and whether they were CRLF.

    Read and written as bytes throughout. Going through `read_text` and
    `write_text` translates line endings twice on Windows, so restoring
    a file that was checked out with bare newlines wrote it back with
    carriage returns -- identical content, different bytes. The digest
    check below caught it and stopped the run, which is what it is for,
    but the cause was this function.
    """
    raw = path.read_bytes()
    crlf = b"\r\n" in raw
    return raw, raw.decode("utf-8").replace("\r\n", "\n"), crlf


def write(path: Path, text: str, crlf: bool) -> None:
    if crlf:
        text = text.replace("\n", "\r\n")
    path.write_bytes(text.encode("utf-8"))


def occurrences(mutant: Mutant) -> int:
    path = REPO / mutant.path
    if not path.is_file():
        return -1
    _, text, _ = read(path)
    return text.count(mutant.old)


def apply(mutant: Mutant) -> bytes:
    path = REPO / mutant.path
    raw, text, crlf = read(path)
    count = text.count(mutant.old)
    if count != 1:
        raise SystemExit(
            f"{mutant.id}: its anchor appears {count} times in {mutant.path}. "
            f"A mutation that cannot be applied is not a mutation that "
            f"survived, and this tool will not silently skip one."
        )
    write(path, text.replace(mutant.old, mutant.new), crlf)
    return raw


# ══════════════════════════════════════════════════════════════════════
#  Equivalent mutants
# ══════════════════════════════════════════════════════════════════════
#
# Three mutants in one round changed nothing a test could observe: a
# `pass` inserted before a `raise`, a write to a file that was not what
# registered the behaviour, and a guard already made dead by the
# condition above it. Each was reported as a survivor, each sent me
# looking for a missing test, and in each case there was no missing
# test -- the mutant was wrong.
#
# A mutant that cannot change behaviour is a survivor that teaches
# nothing, and counted alongside real survivors it inflates the number
# that matters. Two checks, in increasing cost:
#
#   1. Parse both versions and compare the syntax, with comments gone
#      (they are not in a tree), line numbers gone, and `pass` removed
#      where it stands beside other statements. Identical means the
#      edit changed nothing the interpreter will act on. That is a
#      defect in the mutant, not a finding, so it is a hard error
#      rather than a category.
#
#      Comparing compiled bytecode instead was the obvious idea and it
#      does not work: CPython emits a NOP where `pass` was, so the
#      first case above -- the one that motivated all of this --
#      compiles to different bytes. `tests/test_mutation_honesty.py::
#      test_bytecode_comparison_would_not_have_caught_the_case_that_started_this`
#      pins that, so this does not get simplified back.
#
#   2. For anything that survives the suite: trace the mutated lines
#      while the tests run. A line that never executes cannot be
#      tested, so reporting it as an untested defence is wrong. Those
#      are reported separately and never counted with the others.
#
# The second check costs a run, and is paid only for survivors -- which
# is to say, normally never.


def _code_fingerprint(text: str, name: str) -> str | None:
    """The syntax, with everything that cannot affect behaviour removed.

    Comments are absent from a tree to begin with. Line numbers are
    dropped, because every mutant that adds or removes a line shifts
    the numbers of everything below it. `pass` is dropped where it
    stands beside other statements, because there it is punctuation.

    Docstrings are deliberately KEPT: several tests in this suite read
    them, so changing one does change behaviour here.

    Returns None when the text does not parse, which is a difference
    rather than a match.
    """
    try:
        tree = ast.parse(text, filename=name)
    except SyntaxError:
        return None

    for node in ast.walk(tree):
        for field in ("body", "orelse", "finalbody"):
            block = getattr(node, field, None)
            if isinstance(block, list) and len(block) > 1:
                kept = [s for s in block if not isinstance(s, ast.Pass)]
                setattr(node, field, kept or block)

    return ast.dump(tree, include_attributes=False)


def changes_executable_code(mutant: Mutant) -> bool:
    """Whether the edit can alter behaviour at all.

    Line numbers are deliberately not part of the fingerprint: moving
    code down a line changes every line number and nothing else.
    """
    if not mutant.path.endswith(".py"):
        # Not Python, so there is nothing to compile. A Dockerfile or a
        # compose file is read by something else entirely.
        return mutant.old != mutant.new

    path = REPO / mutant.path
    _, text, _ = read(path)
    if mutant.old not in text:
        return True  # the applicability check reports this properly
    mutated = text.replace(mutant.old, mutant.new)
    return _code_fingerprint(text, mutant.path) != _code_fingerprint(
        mutated, mutant.path
    )


def inert_mutants() -> list[Mutant]:
    """Mutants whose edit compiles to exactly the code it replaced."""
    return [m for m in MUTANTS if not changes_executable_code(m)]


TRACE_PLUGIN = '''"""Record which lines of one file the tests actually execute."""

import atexit
import json
import os
import sys
import threading

TARGET = os.path.normcase(os.environ["AD_JOURNAL_TRACE_FILE"])
OUTPUT = os.environ["AD_JOURNAL_TRACE_OUT"]
SEEN = set()


def _lines(frame, event, arg):
    if event == "line":
        SEEN.add(frame.f_lineno)
    return _lines


def _calls(frame, event, arg):
    if os.path.normcase(frame.f_code.co_filename) == TARGET:
        SEEN.add(frame.f_lineno)
        return _lines
    return None


@atexit.register
def _dump():
    sys.settrace(None)
    with open(OUTPUT, "w", encoding="utf-8") as handle:
        json.dump(sorted(SEEN), handle)


threading.settrace(_calls)
sys.settrace(_calls)
'''


def mutated_line_span(mutant: Mutant, before: str | None = None) -> tuple[int, int]:
    """The lines the mutated text occupies, in the mutated file.

    Read from the file as it stands on disk, so this is only meaningful
    while the mutant is applied.
    """
    if not mutant.new:
        # A deletion. `"".find("")` is 0, so this measured (1, 1) -- the
        # top of the file, which executes in every run -- and every
        # deletion mutant was therefore reported as reaching executable
        # code whether or not it did. Eleven mutants here delete.
        #
        # The deleted text is not in the mutated file to be found, so
        # the line is taken from the original, which the caller holds.
        # Asking the mutated file where the removed text went is the
        # mistake that produced line 1 in the first place.
        if before is None:
            raise SystemExit(
                f"{mutant.id} deletes, so its span has to be measured "
                f"against the original text and none was supplied"
            )
        index = before.find(mutant.old)
        if index < 0:
            raise SystemExit(f"{mutant.id}: its anchor is not in the original")
        first = before.count("\n", 0, index) + 1
        return first, first + mutant.old.count("\n")

    _, text, _ = read(REPO / mutant.path)
    index = text.find(mutant.new)
    if index < 0:
        raise SystemExit(f"{mutant.id}: the mutation is not on disk")
    first = text.count("\n", 0, index) + 1
    return first, first + mutant.new.count("\n")


def lines_executed_by(selection: tuple[str, ...], target: Path) -> set[int]:
    """Line numbers of `target` that running `selection` reaches.

    Traced in the subprocess that runs the tests, because the answer
    has to come from the tests actually running -- a static estimate of
    reachability is the thing being checked, not the check.
    """
    with tempfile.TemporaryDirectory(prefix="ad-journal-trace-") as scratch:
        plugin = Path(scratch) / "ad_journal_trace_plugin.py"
        plugin.write_text(TRACE_PLUGIN, encoding="utf-8")
        output = Path(scratch) / "executed.json"

        environment = dict(os.environ)
        environment["PYTHONPATH"] = (
            scratch + os.pathsep + environment.get("PYTHONPATH", "")
        )
        environment["AD_JOURNAL_TRACE_FILE"] = str(target)
        environment["AD_JOURNAL_TRACE_OUT"] = str(output)

        command = pytest_command(selection, baseline=False)
        command.insert(command.index("-p"), "-p")
        command.insert(command.index("-p") + 1, "ad_journal_trace_plugin")
        try:
            traced = subprocess.run(
                command, cwd=REPO, env=environment, capture_output=True,
                timeout=RUN_TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired:
            # Not an empty answer. The comment below says no answer must
            # not be reported as "never executed", and this returned
            # exactly that -- so a real survivor whose trace timed out
            # was classified suspected-equivalent and left the
            # denominator entirely.
            raise SystemExit(
                f"the trace run timed out after {RUN_TIMEOUT_SECONDS}s, so "
                f"this run cannot say whether the mutated lines execute. "
                f"A survivor must not be excused by a measurement that did "
                f"not finish."
            ) from None

        # Exit 2 is a usage error, 3 an internal error, 4 a bad command
        # line: none of them ran a test, and none of them says anything
        # about which lines execute. Only 0 (passed) and 1 (a test
        # failed) are answers.
        if traced.returncode not in (0, 1):
            raise SystemExit(
                f"the traced run exited {traced.returncode}, which means it "
                f"did not run tests. Treating that as `no lines executed` "
                f"would excuse a survivor on the strength of a broken "
                f"command.\n"
                + (traced.stderr or b"").decode("utf-8", "replace")[-2000:]
            )

        if not output.is_file():
            # No answer is not the same as "never executed", and must
            # not be reported as one.
            raise SystemExit(
                "the trace plugin wrote nothing, so this run cannot say "
                "whether the mutated lines execute"
            )
        return set(json.loads(output.read_text(encoding="utf-8")))


def is_suspected_equivalent(mutant: Mutant, before: str | None = None) -> bool:
    """Whether the mutated lines run at all during the tests.

    Called with the mutant applied. A line no test reaches is not an
    untested defence; it is a mutant aimed at code that does not run.
    """
    if not mutant.path.endswith(".py"):
        return False
    first, last = mutated_line_span(mutant, before)
    executed = lines_executed_by((), REPO / mutant.path)
    return not (executed & set(range(first, last + 1)))


def collects_tests(selection: tuple[str, ...]) -> tuple[bool, str]:
    """Whether pytest can collect at least one test from `selection`.

    Collection only -- no test runs, so this is cheap enough to do for
    every mutant before the run starts.
    """
    command = [
        sys.executable, "-m", "pytest", "--collect-only", "-q",
        "--no-header", "-p", "no:cacheprovider", *selection,
    ]
    result = subprocess.run(
        command, cwd=str(REPO), capture_output=True, text=True,
        timeout=RUN_TIMEOUT_SECONDS,
    )
    if result.returncode in (0, 1) and "test" in result.stdout:
        return True, ""
    return False, (result.stderr or result.stdout).strip()[-400:]


def preflight(chosen: list[Mutant]) -> None:
    """Everything that must be true before a single test runs.

    A mutation run that starts against stale anchors is a run whose
    number means nothing, and three mutants had stale anchors this
    round because a rewrite moved the code they pointed at. That will
    happen again. It is cheap to find now and expensive to find after
    an hour of tests.

    Three checks, all hard failures:

      * every anchor appears exactly once, so every mutant can be
        applied;
      * no mutant compiles to the code it replaces, so none can be
        reported as an untested defence forever;
      * every `tests=` path collects at least one test. A stale path
        makes pytest exit 4, which used to be read as a passing suite
        and therefore as a kill -- with no test having run.

    Enforced by tests/test_suite_integrity.py::test_preflight_refuses_a_stale_tests_path.
    """
    unanchored = [
        f"{m.id}: {occurrences(m)} occurrence(s) in {m.path}"
        for m in chosen
        if occurrences(m) != 1
    ]
    if unanchored:
        raise SystemExit(
            "these anchors do not appear exactly once, so the mutants "
            "cannot be applied and the run would report a number that "
            "means nothing:\n" + "\n".join(f"  {u}" for u in unanchored)
        )

    inert = [m for m in chosen if not changes_executable_code(m)]
    if inert:
        raise SystemExit(
            "these mutants compile to the code they replace, so no test "
            "can tell the difference and reporting them as survivors "
            "would be reporting a missing test that does not exist:\n"
            + "\n".join(f"  {m.id}\n      {m.path}: {m.note}" for m in inert)
        )

    # A mutant on a module this tool deselects can never be killed: its
    # lines do not execute during a mutant run, by construction. Two were
    # written this round and both came back as suspected-equivalent,
    # which is the classifier being right and the mutants being pointless.
    stood_down = set(self_referential_modules())
    unkillable = [m.id for m in chosen if m.path in stood_down]
    if unkillable:
        raise SystemExit(
            "these target a module this tool stands down while it works, so "
            "their lines never execute and no test can reach them:\n"
            + "\n".join(f"  {m}" for m in unkillable)
        )

    paths = sorted({path for m in chosen for path in m.tests})
    empty = []
    for path in paths:
        if not (REPO / path).exists():
            empty.append((path, "no such file"))
            continue
        ok, why = collects_tests((path,))
        if not ok:
            empty.append((path, why or "collected no tests"))
    if empty:
        raise SystemExit(
            "these `tests=` paths collect nothing, so the fast selection "
            "for their mutants runs no test at all -- and a run that did "
            "not happen used to be read as a kill:\n"
            + "\n".join(f"  {path}\n      {why}" for path, why in empty)
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-k", "--select", help="only mutants whose id contains this")
    parser.add_argument("--list", action="store_true", help="list them and stop")
    args = parser.parse_args(argv)

    # Comma-separated: several groups under one baseline run, which is
    # the run that costs the time.
    wanted = [part for part in (args.select or "").split(",") if part]
    chosen = [m for m in MUTANTS if not wanted or any(part in m.id for part in wanted)]
    if args.list:
        for mutant in chosen:
            print(f"{mutant.id:<42} {mutant.path}")
        print(f"\n{len(chosen)} mutant(s)")
        return 0

    if not chosen:
        print("no mutants selected; that is not a passing run")
        return 2

    if not working_tree_is_clean():
        print(
            "The working tree has uncommitted changes. This tool edits files "
            "in place and restores them, and a clean tree is what makes an "
            "interrupted run recoverable with `git checkout`.",
            file=sys.stderr,
        )
        return 2

    # Every anchor is checked before anything is applied. A mutant whose
    # anchor has drifted is a mutant that would otherwise abort the run
    # forty minutes in -- or, worse in a longer-lived version of this
    # file, be skipped and counted as killed.
    unappliable = []
    for mutant in chosen:
        count = occurrences(mutant)
        if count < 0:
            unappliable.append(f"{mutant.id}: no such file {mutant.path}")
        elif count != 1:
            unappliable.append(f"{mutant.id}: anchor appears {count} times in {mutant.path}")
    if unappliable:
        print("These mutants cannot be applied:", file=sys.stderr)
        for problem in unappliable:
            print(f"  {problem}", file=sys.stderr)
        return 2

    # The baseline, before anything is mutated.
    #
    # Without this the tool reports whatever it likes. Its first run said
    # 26 of 26 killed; the truth was that one unrelated test was already
    # failing, so every mutant that reached the confirming full-suite run
    # was recorded as caught by a failure that had nothing to do with it.
    # A mutation run over a red suite is a green wall, in the tool built
    # to find green walls.
    ignored = self_referential_modules()
    print(
        f"deselected while a mutant is applied ({len(ignored)}): "
        + (", ".join(ignored) or "none")
    )
    print("baseline: running the suite unmutated", end="", flush=True)
    if not run_pytest((), baseline=True):
        if timed_out:
            print(" -- TIMED OUT")
            print(
                f"\nThe unmutated suite did not finish within {RUN_TIMEOUT_SECONDS} s. "
                "That is not a failing suite; raise RUN_TIMEOUT_SECONDS or free the "
                "machine.",
                file=sys.stderr,
            )
            return 2
        print(" -- FAILED")
        print(
            "\nThe suite does not pass on the unmutated tree. Every mutant "
            "would be reported as killed by the failure that is already "
            "there. Fix the suite first.",
            file=sys.stderr,
        )
        return 2
    print(" -- passes")

    print(f"{len(chosen)} mutants")
    print("=" * 78)

    preflight(chosen)

    survivors: list[Mutant] = []
    suspected_equivalent: list[Mutant] = []
    declared_equivalent: list[Mutant] = []
    stale_declarations: list[Mutant] = []
    hung: list[Mutant] = []
    started = time.time()

    for index, mutant in enumerate(chosen, 1):
        path = REPO / mutant.path
        before = digest(path)
        print(f"[{index:>2}/{len(chosen)}] {mutant.id:<42}", end="", flush=True)

        original = apply(mutant)
        try:
            selection = tuple(
                t for t in mutant.tests if t not in set(self_referential_modules())
            )
            caught = not run_pytest(selection)
            if not caught and selection:
                # Confirm against the whole suite before calling it a
                # survivor: the fast selection is a guess about which
                # tests should catch it, and a wrong guess must never
                # produce a false finding.
                caught = not run_pytest(())
            equivalent = False
            if not caught:
                # Still applied, which is the only moment the mutated
                # lines can be traced. A survivor whose lines no test
                # reaches is a mutant aimed at code that does not run,
                # and it is not counted with the rest.
                equivalent = is_suspected_equivalent(
                    mutant, original.decode("utf-8").replace("\r\n", "\n")
                )
        finally:
            path.write_bytes(original)

        after = digest(path)
        if after != before:
            raise SystemExit(f"{mutant.id}: {mutant.path} was not restored")

        if caught and timed_out:
            print(" killed (the run TIMED OUT rather than failing)")
            hung.append(mutant)
            timed_out.clear()
        elif caught and mutant.equivalent:
            print(" KILLED, and it was declared equivalent")
        elif caught:
            print(" killed")
        elif mutant.equivalent:
            print(" equivalent, as declared")
        elif equivalent:
            print(" suspected-equivalent (its lines never ran)")
        else:
            print(" SURVIVED")

        if mutant.equivalent:
            # Declared unkillable. Run anyway: if it dies, the
            # declaration was wrong and the run has to say so.
            (stale_declarations if caught else declared_equivalent).append(mutant)
        elif not caught:
            (suspected_equivalent if equivalent else survivors).append(mutant)

    elapsed = time.time() - started
    print("=" * 78)
    counted = len(chosen) - len(suspected_equivalent) - len(declared_equivalent)
    print(
        f"{counted - len(survivors)}/{counted} killed in {elapsed / 60:.1f} min"
        + (
            f" ({len(suspected_equivalent)} set aside as suspected-equivalent)"
            if suspected_equivalent
            else ""
        )
    )

    if not working_tree_is_clean():
        raise SystemExit("the working tree was left dirty; check `git status`")

    if hung:
        print(
            "\nThese did not fail, they stopped responding. A test derived "
            "the amount of work it does from the value being mutated:"
        )
        for mutant in hung:
            print(f"  {mutant.id}")
        print(
            "  Counted as killed, which is generous. Bound the work those "
            "tests do so they fail instead."
        )

    if declared_equivalent:
        print(
            "\nDECLARED EQUIVALENT -- checked directly and found unable to "
            "change behaviour. Not counted above, and re-run every time so a "
            "declaration that stops being true is found:"
        )
        for mutant in declared_equivalent:
            print(f"  {mutant.id}\n      {mutant.equivalent}")

    if stale_declarations:
        print(
            "\nSTALE DECLARATIONS -- these are declared equivalent and a "
            "test killed them, so the declaration is wrong. Remove it; the "
            "mutant is doing real work:"
        )
        for mutant in stale_declarations:
            print(f"  {mutant.id}\n      {mutant.equivalent}")

    if suspected_equivalent:
        print(
            "\nSUSPECTED EQUIVALENT -- these survived, and the lines they "
            "changed did not execute during the suite. A line no test "
            "reaches is not a defence missing a test; it is a mutant "
            "aimed at code that does not run. Retarget them, or delete "
            "the code. They are NOT counted above:"
        )
        for mutant in suspected_equivalent:
            print(f"  {mutant.id}\n      {mutant.path}: {mutant.note}")

    if stale_declarations:
        return 1

    if survivors:
        print("\nSURVIVORS -- each of these is a defence with no test behind it:")
        for mutant in survivors:
            print(f"  {mutant.id}\n      {mutant.path}: {mutant.note}")
        return 1

    print("no survivors")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
