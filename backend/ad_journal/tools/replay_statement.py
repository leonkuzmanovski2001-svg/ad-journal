"""Replay the last fetched statement through the parser, without IBKR.

IBKR generates one fresh statement per query per day, so checking a
parser change against real data used to cost a day. The sync keeps the
statement it last fetched (FLEX_STATEMENT_ARCHIVE); this runs that
statement through the same checks and the same ingest the sync uses, into
a database that exists only in memory, and prints counts and shapes.

It never contacts IBKR, never touches the real database, and prints no
trade data: no symbol, price, time of a fill or account reference.

    python -m ad_journal.tools.replay_statement

Enforced by tests/test_expirations.py::test_the_replay_reports_counts_from_the_kept_statement.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from ad_journal.config import Settings, get_settings
from ad_journal.db import sanitise
from ad_journal.db.models import Base, Execution, Trade
from ad_journal.flex.clock import no_fill_postdates_the_statement, verify_statement_clock
from ad_journal.flex.ingest import (
    ingest_executions,
    rebuild_positions,
    trades_opened_by_a_closing_fill,
    trades_opened_by_an_expiration,
)
from ad_journal.flex.parser import (
    SKIP_REASONS,
    field_labels,
    missing_fields,
    parse_executions,
    statement_shape,
)
from ad_journal.flex.session import expiration_moment, option_fills_inside_session, parse_session


def kept_statements(settings: Settings) -> dict[str, Path]:
    """Every kept statement, by query label."""
    base = Path(settings.flex_statement_archive)
    found = {}
    for path in sorted(base.parent.glob(f"{base.stem}.*{base.suffix}")):
        label = path.name[len(base.stem) + 1 : -len(base.suffix)]
        if label and "." not in label:
            found[label] = path
    return found


def replay(settings: Settings, label: str) -> dict:
    """The counts for the kept statement of the query labelled `label`."""
    archive = kept_statements(settings)[label]
    xml = archive.read_text(encoding="utf-8")
    facts = json.loads(archive.with_suffix(".json").read_text(encoding="utf-8"))

    zone = ZoneInfo(settings.flex_statement_timezone)
    session_hours = parse_session(settings.flex_option_session)
    tolerance = timedelta(minutes=settings.flex_option_session_tolerance_minutes)

    out: dict = {"label": label, "statement_bytes": len(xml.encode("utf-8"))}
    out["fields_missing"] = field_labels(missing_fields(xml))

    shape = statement_shape(xml)
    out["sections"] = shape.names if shape else None
    out["sections_missing"] = shape.missing if shape else None
    out["other_sections"] = shape.other if shape else None

    if facts.get("requested_at") and facts.get("received_at"):
        clock = verify_statement_clock(
            xml,
            zone,
            datetime.fromisoformat(facts["requested_at"]),
            datetime.fromisoformat(facts["received_at"]),
        )
        out["clock_ok"] = clock.ok
        out["clock_offset_s"] = clock.offset_seconds
    else:
        clock = None
        out["clock_ok"] = None

    skipped: Counter = Counter()
    parsed, error = parse_executions(xml, zone, expiration_moment(session_hours, tolerance), skipped)
    out["parse_error"] = error.value
    out["skipped"] = {reason: skipped[reason] for reason in SKIP_REASONS}
    out["executions"] = len(parsed)
    out["fills"] = sum(1 for e in parsed if not e.is_expiration)
    out["expirations"] = sum(1 for e in parsed if e.is_expiration)
    out["session_ok"] = option_fills_inside_session(parsed, session_hours, tolerance)
    out["postdates_ok"] = (
        no_fill_postdates_the_statement(parsed, clock.generated_at)
        if clock is not None and clock.generated_at is not None
        else None
    )

    engine = create_engine("sqlite://", future=True)
    # Like every engine here: driver errors carry no row contents.
    sanitise.install(engine)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        created, _ = ingest_executions(session, parsed)
        rebuild_positions(session, {(e.account_ref, e.conid) for e in created})
        session.flush()
        count = lambda *where: session.execute(  # noqa: E731
            select(func.count()).select_from(Trade).where(*where)
        ).scalar_one()
        out["trades"] = count()
        out["trades_open"] = count(Trade.is_open.is_(True))
        out["trades_expired_worthless"] = count(Trade.expired_worthless.is_(True))
        out["trades_opened_by_an_expiration"] = trades_opened_by_an_expiration(session)
        out["trades_opened_by_a_closing_fill"] = trades_opened_by_a_closing_fill(session)
        out["closes_before_window"] = session.execute(
            select(func.count()).select_from(Execution).where(Execution.closes_before_window.is_(True))
        ).scalar_one()
        out["executions_unlinked"] = session.execute(
            select(func.count())
            .select_from(Execution)
            .where(Execution.trade_id.is_(None))
            .where(Execution.closes_before_window.is_(False))
        ).scalar_one()
    engine.dispose()
    return out


def main() -> int:
    """`replay_statement` replays every kept statement; `replay_statement
    LABEL` replays one. A statement is kept per query, by its name."""
    settings = get_settings()
    if not settings.flex_statement_archive:
        print("FLEX_STATEMENT_ARCHIVE is empty: no statement is kept.", file=sys.stderr)
        return 1
    kept = kept_statements(settings)
    if not kept:
        print("No kept statement yet: run a sync first.", file=sys.stderr)
        return 1
    labels = sys.argv[1:] or sorted(kept)
    unknown = [label for label in labels if label not in kept]
    if unknown:
        print(f"No kept statement for {unknown}; kept: {sorted(kept)}", file=sys.stderr)
        return 1
    print(json.dumps([replay(settings, label) for label in labels], indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
