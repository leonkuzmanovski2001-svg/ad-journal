"""Ingesting a kept statement after a parser fix, without asking IBKR.

The scenario this exists for: a fresh statement is refused because the
parser did not know a case, the parser is fixed, and the statement --
kept on disk with the request and arrival times of the fetch -- is run
through the same pipeline a live sync runs. The clock bracket comes from
those recorded times, so a kept statement that was a cached copy is
refused as cached again, exactly as live.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from ad_journal.flex import ingest
from ad_journal.tools.ingest_kept_statement import AlreadyIngested, ingest_kept
from test_expirations import ASKED, _Serves
from test_statement_clock import _flex, _journal, _post_sync
from test_window_edge import PRE_WINDOW_EXPIRY

LABEL = "ad-journal-fixture"


def _rows(database: Path) -> list[tuple]:
    connection = sqlite3.connect(database, timeout=30)
    try:
        return connection.execute(
            "SELECT id, status, error_code, ingested_from_kept, kept_from_run_id, requested_at, "
            "statement_digest IS NOT NULL FROM sync_runs ORDER BY id"
        ).fetchall()
    finally:
        connection.close()


def _refused_then_kept(tmp_path: Path, monkeypatch, client):
    """A live sync with the old rule -- no window-edge expirations --
    refuses the statement, and keeps it."""
    with monkeypatch.context() as old_parser:
        old_parser.setattr(ingest, "expires_a_position_opened_before_the_window", lambda e, o: False)
        client.app_ref.state.flex_client = _flex(client.settings, _Serves(PRE_WINDOW_EXPIRY), [ASKED])
        refused = _post_sync(client)
    assert refused["error_code"] == "expiration_opens_position"
    return refused


def _archive(tmp_path: Path) -> dict:
    return {"flex_statement_archive": str(tmp_path / "kept" / "last_statement.xml")}


def test_a_kept_statement_is_ingested_after_a_fix(tmp_path: Path, monkeypatch) -> None:
    with _journal(tmp_path, **_archive(tmp_path)) as client:
        _refused_then_kept(tmp_path, monkeypatch, client)
        out = asyncio.run(ingest_kept(client.settings, LABEL))
        database = client.database
    assert out["status"] == "ok", out.get("explanation")
    assert out["closes_before_window"] == 1
    runs = _rows(database)
    assert [r[:5] for r in runs] == [
        (1, "failed", "expiration_opens_position", 0, None),
        (2, "ok", "none", 1, 1),
    ]
    # The bracket and the record use the fetch's request time, not now.
    assert runs[0][5] == runs[1][5]
    connection = sqlite3.connect(database, timeout=30)
    try:
        assert connection.execute("SELECT DISTINCT sync_run_id FROM executions").fetchall() == [(2,)]
    finally:
        connection.close()


def test_an_ingested_statement_is_refused_a_second_time(tmp_path: Path, monkeypatch) -> None:
    with _journal(tmp_path, **_archive(tmp_path)) as client:
        _refused_then_kept(tmp_path, monkeypatch, client)
        asyncio.run(ingest_kept(client.settings, LABEL))
        with pytest.raises(AlreadyIngested) as caught:
            asyncio.run(ingest_kept(client.settings, LABEL))
        database = client.database
    assert caught.value.run_id == 2
    assert len(_rows(database)) == 2, "a refused ingest records no run"


def test_a_statement_a_live_sync_already_ingested_is_refused(tmp_path: Path) -> None:
    with _journal(tmp_path, **_archive(tmp_path)) as client:
        client.app_ref.state.flex_client = _flex(client.settings, _Serves(PRE_WINDOW_EXPIRY), [ASKED])
        assert _post_sync(client)["status"] == "ok"
        with pytest.raises(AlreadyIngested):
            asyncio.run(ingest_kept(client.settings, LABEL))


def test_the_bracket_is_measured_from_the_recorded_times(tmp_path: Path, monkeypatch) -> None:
    """Tamper with the recorded request time and the same statement is
    refused as cached: the facts file, not the clock now, is what counts."""
    with _journal(tmp_path, **_archive(tmp_path)) as client:
        _refused_then_kept(tmp_path, monkeypatch, client)
        facts_path = Path(client.settings.flex_statement_archive).with_name(f"last_statement.{LABEL}.json")
        facts = json.loads(facts_path.read_text(encoding="utf-8"))
        for key in ("requested_at", "received_at"):
            facts[key] = (datetime.fromisoformat(facts[key]) + timedelta(hours=2)).isoformat()
        facts_path.write_text(json.dumps(facts), encoding="utf-8")
        out = asyncio.run(ingest_kept(client.settings, LABEL))
    assert out["error_code"] == "statement_cached"
    assert out["executions_new"] == 0


def test_a_cached_copy_does_not_overwrite_the_first_fetchs_facts(tmp_path: Path, monkeypatch) -> None:
    with _journal(tmp_path, **_archive(tmp_path)) as client:
        _refused_then_kept(tmp_path, monkeypatch, client)
        facts_path = Path(client.settings.flex_statement_archive).with_name(f"last_statement.{LABEL}.json")
        first = facts_path.read_text(encoding="utf-8")
        client.app_ref.state.flex_client = _flex(
            client.settings, _Serves(PRE_WINDOW_EXPIRY), [ASKED + timedelta(hours=1)]
        )
        assert _post_sync(client)["error_code"] == "statement_cached"
        assert facts_path.read_text(encoding="utf-8") == first
        # And so the kept statement still ingests on the first fetch's facts.
        assert asyncio.run(ingest_kept(client.settings, LABEL))["status"] == "ok"


def test_no_link_to_a_different_run_that_shares_the_number(tmp_path: Path, monkeypatch) -> None:
    """A rebuilt database numbers runs afresh. A kept statement's run id
    is a link only when that run's request time matches too."""
    with _journal(tmp_path, **_archive(tmp_path)) as client:
        _refused_then_kept(tmp_path, monkeypatch, client)
        facts_path = Path(client.settings.flex_statement_archive).with_name(f"last_statement.{LABEL}.json")
        connection = sqlite3.connect(client.database, timeout=30)
        try:
            connection.execute("UPDATE sync_runs SET requested_at = '2031-01-01 00:00:00' WHERE id = 1")
            connection.commit()
        finally:
            connection.close()
        out = asyncio.run(ingest_kept(client.settings, LABEL))
    assert json.loads(facts_path.read_text(encoding="utf-8"))["sync_run_id"] == 1
    assert out["status"] == "ok"
    assert out["kept_from_run_id"] is None


def test_the_command_line(tmp_path: Path, monkeypatch, capsys) -> None:
    from ad_journal.tools import ingest_kept_statement as tool

    with _journal(tmp_path, **_archive(tmp_path)) as client:
        _refused_then_kept(tmp_path, monkeypatch, client)
        monkeypatch.setattr(tool, "get_settings", lambda: client.settings)
        monkeypatch.setattr("sys.argv", ["ingest_kept_statement"])
        assert tool.main() == 1
        monkeypatch.setattr("sys.argv", ["ingest_kept_statement", "no-such-query"])
        assert tool.main() == 1
        monkeypatch.setattr("sys.argv", ["ingest_kept_statement", LABEL])
        assert tool.main() == 0
        assert tool.main() == 1, "a second ingest of the same statement is refused"
    printed = capsys.readouterr()
    assert "already ingested by sync run 2" in printed.err
    assert "ZZCHLI" not in printed.out and "ZZ-TEST-ACCOUNT" not in printed.out
