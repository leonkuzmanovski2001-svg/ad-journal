"""The guard in conftest.py that fails a run which writes into data/.

The guard compares data/ before and after the whole session, so it can
only report at the end. These tests are its negative control: the same
comparison, pointed at a temporary directory, must see a file added, a
file removed and a file changed -- and must not be fooled by SQLite's
shared-memory file, which a mere reader rewrites.
"""

from __future__ import annotations

from pathlib import Path

from conftest import DATA_DIR, data_changes, data_snapshot


def _populated(directory: Path) -> Path:
    directory.mkdir()
    (directory / "ad_journal.db").write_bytes(b"database [\"%s\\]-\xc3\xbc")
    (directory / "ad_journal.db-shm").write_bytes(b"shared memory")
    return directory


def test_an_added_file_is_seen(tmp_path: Path) -> None:
    data = _populated(tmp_path / "data")
    before = data_snapshot(data)
    (data / "last_statement.xml").write_text("<FlexQueryResponse/>", encoding="utf-8")
    assert data_changes(before, data_snapshot(data)) == ["new: last_statement.xml"]


def test_a_changed_or_removed_file_is_seen(tmp_path: Path) -> None:
    data = _populated(tmp_path / "data")
    (data / "kept.json").write_text("{}", encoding="utf-8")
    before = data_snapshot(data)
    (data / "ad_journal.db").write_bytes(b"something else")
    (data / "kept.json").unlink()
    assert data_changes(before, data_snapshot(data)) == ["removed: kept.json", "changed: ad_journal.db"]


def test_a_nested_file_is_seen(tmp_path: Path) -> None:
    data = _populated(tmp_path / "data")
    before = data_snapshot(data)
    (data / "sub").mkdir()
    (data / "sub" / "x").write_bytes(b"x")
    assert data_changes(before, data_snapshot(data)) == ["new: sub/x"]


def test_the_shared_memory_file_is_ignored(tmp_path: Path) -> None:
    data = _populated(tmp_path / "data")
    before = data_snapshot(data)
    (data / "ad_journal.db-shm").write_bytes(b"rewritten by a reader")
    assert data_changes(before, data_snapshot(data)) == []


def test_a_missing_directory_is_empty_not_an_error(tmp_path: Path) -> None:
    assert data_snapshot(tmp_path / "absent") == {}


def test_the_guard_watches_the_real_data_directory() -> None:
    assert DATA_DIR.name == "data"
    assert (DATA_DIR.parent / "backend" / "ad_journal").is_dir(), "DATA_DIR is not the repository's data/"
