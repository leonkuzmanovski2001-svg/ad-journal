"""Ingest a kept statement through the full sync pipeline, without IBKR.

IBKR generates one fresh statement per query per day. When a sync
refuses one and the refusal turns out to be the parser's fault, the
statement is still on disk (FLEX_STATEMENT_ARCHIVE), with the request
and arrival times of the fetch that brought it. After the fix:

    python -m ad_journal.tools.replay_statement LABEL        # prove it, in memory
    python -m ad_journal.tools.ingest_kept_statement LABEL   # apply it

This is not a bypass of the sync. It runs the same function a live
sync runs on a statement it has fetched -- every check, the clock
bracket measured from the RECORDED request and arrival times, the
ingest -- and records a sync run marked as ingested from a kept
statement, linked to the run that fetched it when that run is in this
database. A statement whose kept facts are those of a cached copy is
refused as cached, exactly as the live sync refused it.

It refuses a statement this database has already ingested: a run that
ended ok with the same statement digest.

Enforced by tests/test_kept_ingest.py.
"""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select

from ad_journal.config import Settings, get_settings
from ad_journal.db.enums import SyncStatus
from ad_journal.db.models import SyncRun
from ad_journal.db.session import create_engine, create_sessionmaker
from ad_journal.flex.client import FlexResult
from ad_journal.flex.parser import statement_digest
from ad_journal.tools.replay_statement import kept_statements


class AlreadyIngested(Exception):
    def __init__(self, run_id: int) -> None:
        super().__init__(run_id)
        self.run_id = run_id


async def ingest_kept(settings: Settings, label: str) -> dict:
    """Run the kept statement for `label` through the sync pipeline.

    Returns what the sync would have returned. Raises KeyError for an
    unknown label and AlreadyIngested for a statement already in.
    """
    from ad_journal.api.routes.sync import _log_outcome, process_statement

    path: Path = kept_statements(settings)[label]
    xml = path.read_text(encoding="utf-8")
    facts = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
    digest = statement_digest(xml)

    def moment(key: str) -> datetime | None:
        value = facts.get(key)
        return datetime.fromisoformat(value) if value else None

    engine = create_engine(settings.database_url.get_secret_value())
    sessions = create_sessionmaker(engine)
    try:
        async with sessions() as session:
            done = (
                await session.execute(
                    select(SyncRun.id)
                    .where(SyncRun.status == SyncStatus.OK)
                    .where(SyncRun.statement_digest == digest)
                    .limit(1)
                )
            ).scalar_one_or_none()
            if done is not None:
                raise AlreadyIngested(done)

            fetched_by = None
            if facts.get("sync_run_id") is not None:
                fetcher = await session.get(SyncRun, facts["sync_run_id"])
                # The same run, not merely the same number in a rebuilt
                # database: its request time has to match the kept one.
                if fetcher is not None and fetcher.requested_at == moment("requested_at"):
                    fetched_by = fetcher.id

            run = SyncRun(
                started_at=datetime.now(UTC),
                status=SyncStatus.IN_PROGRESS,
                ingested_from_kept=True,
                kept_from_run_id=fetched_by,
                requested_at=moment("requested_at"),
                resumed_from_run_id=facts.get("resumed_from_run_id"),
                statement_not_ready_polls=facts.get("not_ready_polls"),
                attempts=0,
            )
            session.add(run)
            await session.commit()

            result = FlexResult(
                ok=True,
                xml=xml,
                requested_at=moment("requested_at"),
                received_at=moment("received_at"),
                not_ready_polls=facts.get("not_ready_polls"),
                resumed_from_run_id=facts.get("resumed_from_run_id"),
            )
            out = await process_statement(session, settings, run, result)
            return out.model_dump() | {"sync_run_id": run.id, "kept_from_run_id": fetched_by}
    finally:
        await engine.dispose()


def main() -> int:
    settings = get_settings()
    labels = sys.argv[1:]
    if len(labels) != 1:
        kept = sorted(kept_statements(settings)) if settings.flex_statement_archive else []
        print(f"Name one kept statement to ingest. Kept: {kept}", file=sys.stderr)
        return 1
    try:
        out = asyncio.run(ingest_kept(settings, labels[0]))
    except KeyError:
        print(f"No kept statement labelled {labels[0]!r}.", file=sys.stderr)
        return 1
    except AlreadyIngested as done:
        print(f"Refused: this statement was already ingested by sync run {done.run_id}.", file=sys.stderr)
        return 1
    # Counts and codes only, as everywhere else.
    print(json.dumps(out, indent=2, default=str))
    return 0 if out["status"] == "ok" else 2


if __name__ == "__main__":
    raise SystemExit(main())
