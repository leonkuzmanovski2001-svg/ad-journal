"""Shared test fixtures.

Tests build `Settings` explicitly rather than reading `.env`, so the
suite behaves the same on a machine that has a `.env` and one that does
not.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr

from ad_journal.config import Settings
from ad_journal.security.passwords import hash_password

# A hash of a password used only by the suite. Generated at import time
# rather than hard-coded, so no credential-shaped literal exists in the
# repository at all.
TEST_PASSWORD = "correct-horse-battery-staple"
TEST_PASSWORD_HASH = hash_password(TEST_PASSWORD)

TEST_SESSION_SECRET = "s" * 64
TEST_SYNC_SECRET = "y" * 64


class AppWindow:
    """A pywebview window as the desktop bridge sees it: where it is, and
    its cookies. On the app's own page unless told otherwise; the bridge
    answers nothing anywhere else."""

    def __init__(self, url: str = "http://127.0.0.1:9/", cookies: list | None = None) -> None:
        self.url = url
        self.cookies = cookies or []

    def get_current_url(self) -> str:
        return self.url

    def get_cookies(self) -> list:
        return list(self.cookies)


def make_settings(**overrides: Any) -> Settings:
    """A valid Settings object, with any field overridden."""
    base: dict[str, Any] = {
        "app_env": "production",
        "allow_insecure_local": False,
        "session_secret": SecretStr(TEST_SESSION_SECRET),
        "app_password_hash": SecretStr(TEST_PASSWORD_HASH),
        "sync_secret": SecretStr(TEST_SYNC_SECRET),
        "cors_allowed_origins": "https://journal.example",
        "display_timezone": "UTC",
        "static_root": "./does-not-exist",
        # Keep no statement unless a test asks for one in its own tmp_path:
        # the default is a path in the repository's data/ directory.
        "flex_statement_archive": "",
        # The same for the execution-ID capture and its verdict.
        "exec_id_capture_path": "",
        "exec_id_verdict_path": "",
    }
    base.update(overrides)
    # `_env_file=None` stops pydantic-settings reading a real .env and
    # silently filling in values the test did not ask for.
    return Settings(_env_file=None, **base)


@pytest.fixture(autouse=True)
def _no_flex_pacing(request, monkeypatch):
    """The Flex client spaces its requests for IBKR's rate limit: two
    seconds apart, six a minute, fifteen before a resume's first poll.
    Against a mock broker that is only waiting, so it is off unless a
    test is marked `real_pacing` -- tests/test_flex_pacing.py, which runs
    the real limits on a fake clock."""
    if request.node.get_closest_marker("real_pacing"):
        return
    from ad_journal.flex import client

    monkeypatch.setattr(client, "MIN_REQUEST_GAP_SECONDS", 0.0)
    monkeypatch.setattr(client, "MAX_REQUESTS_PER_MINUTE", 10**6)
    monkeypatch.setattr(client, "RESUME_FIRST_POLL_DELAY_SECONDS", 0.0)


@pytest.fixture
def settings() -> Settings:
    return make_settings()


# ══════════════════════════════════════════════════════════════════════
#  An application with a real database behind it
# ══════════════════════════════════════════════════════════════════════


@pytest.fixture
def api(tmp_path):
    """A signed-in client against a freshly migrated database.

    The schema is built from the models and the triggers are installed
    explicitly, so the seal is enforced here exactly as it is in
    production rather than being absent in tests.
    """
    from sqlalchemy import create_engine as _create_engine
    from sqlalchemy import text as _text
    from starlette.testclient import TestClient

    from ad_journal.db import triggers
    from ad_journal.db.models import Base
    from ad_journal.main import create_app

    database = tmp_path / "api.db"
    builder = _create_engine(f"sqlite:///{database.as_posix()}", future=True)
    Base.metadata.create_all(builder)
    with builder.begin() as connection:
        for statement in triggers.create_statements("sqlite"):
            connection.execute(_text(statement))
    builder.dispose()

    settings = make_settings(
        database_url=SecretStr(f"sqlite+aiosqlite:///{database.as_posix()}")
    )
    app = create_app(settings)

    # https, because the session cookie is Secure.
    with TestClient(app, base_url="https://testserver") as client:
        response = client.post("/api/auth/login", json={"password": TEST_PASSWORD})
        assert response.status_code == 200, response.text
        client.database_path = database
        client.app_settings = settings
        yield client

# ══════════════════════════════════════════════════════════════════════
#  A skip is not a pass
# ══════════════════════════════════════════════════════════════════════
#
# This was a CI step that ran the whole suite a second time and counted
# lines matching `^SKIPPED`. pytest groups skipped tests by reason, so
# thirty tests sharing one reason print as `SKIPPED [30] ...` -- one
# line. The ceiling counted reasons and called them tests, and a whole
# dialect going missing would have come in under it.
#
# That is not hypothetical. The leak this suite was hardened against
# for five rounds was invisible because one dialect was never tested.
# If PostgreSQL disappeared from a runner, every dialect-parametrised
# test would skip with a single shared reason and the old ceiling would
# have passed.
#
# So the check moved here, where it runs by default on every machine
# rather than in one CI step, and it names the skips it allows instead
# of counting them. A skip for a reason not on this list fails the run
# whatever the count.
#
# Enforced by tests/test_skip_ceiling.py.

ALLOWED_SKIPS = (
    # A symlink needs a privilege Windows does not grant by default.
    # The same containment property is checked through a directory
    # junction on that platform, so the check is not absent there.
    "creating a symlink requires privileges on this host",
    # The contamination guard's end-to-end control needs the source
    # design, which is not in this repository and never will be.
    "Set AD_JOURNAL_MOCK_PATH to the source mock",
)

# Tests, not reasons.
MAX_SKIPPED_TESTS = 2

_skipped: list[tuple[str, str]] = []


# ══════════════════════════════════════════════════════════════════════
#  Where the application may write, during the suite
# ══════════════════════════════════════════════════════════════════════
#
# The kept statement, the TWS capture and the exec-ID verdict are
# confined to the repository's data/ (ad_journal.config.DATA_ROOT), and
# that folder holds real state the suite must not touch. So for every
# test the confinement root is pytest's own temporary directory, under
# which every test's tmp_path lies: a test may write its own files, and
# none can reach the real data/. Tests of the confinement itself set
# their own root.


@pytest.fixture(scope="session", autouse=True)
def _data_root_is_the_suites_temporary_directory(tmp_path_factory):
    import ad_journal.config as config

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(config, "DATA_ROOT", tmp_path_factory.getbasetemp())
        yield


# ══════════════════════════════════════════════════════════════════════
#  The suite writes nothing into data/
# ══════════════════════════════════════════════════════════════════════
#
# data/ holds the real database and the kept statement. A setting whose
# default is a path there, read by a test that did not override it,
# writes into real state: it happened with FLEX_STATEMENT_ARCHIVE, whose
# default put fixture statements beside the real database -- the same
# shape as the lock tool's test writing stub pins into a tracked file.
# One manual check after a full run found it. This is the check, run on
# every run, against whatever default arrives next.
#
# Enforced by tests/test_suite_leaves_data_alone.py.

DATA_DIR = Path(__file__).resolve().parent.parent / "data"


def data_snapshot(directory: Path) -> dict[str, str]:
    """Every file under `directory`, by relative path, to its content hash.

    SQLite's `-shm` is left out: it is shared memory, rewritten by any
    connection that merely reads, including a server left running.
    """
    if not directory.is_dir():
        return {}
    return {
        path.relative_to(directory).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(directory.rglob("*"))
        if path.is_file() and not path.name.endswith("-shm")
    }


def data_changes(before: dict[str, str], after: dict[str, str]) -> list[str]:
    changes = [f"new: {name}" for name in sorted(after.keys() - before.keys())]
    changes += [f"removed: {name}" for name in sorted(before.keys() - after.keys())]
    changes += [
        f"changed: {name}"
        for name in sorted(before.keys() & after.keys())
        if before[name] != after[name]
    ]
    return changes


_data_before: dict[str, str] = {}


def pytest_sessionstart(session) -> None:
    _data_before.update(data_snapshot(DATA_DIR))


def pytest_runtest_logreport(report) -> None:
    if report.skipped and report.when in ("setup", "call"):
        reason = ""
        if isinstance(report.longrepr, tuple) and len(report.longrepr) == 3:
            reason = report.longrepr[2]
        _skipped.append((report.nodeid, str(reason)))


def pytest_sessionfinish(session, exitstatus) -> None:
    """Fail the run on a skip this suite has not accounted for."""
    if session.config.option.collectonly:
        return

    unlisted = [
        (node, reason)
        for node, reason in _skipped
        if not any(allowed in reason for allowed in ALLOWED_SKIPS)
    ]

    problems = []
    if unlisted:
        problems.append(
            "these tests skipped for a reason this suite does not allow, "
            "and a skip is not a pass:\n"
            + "\n".join(f"  {node}\n      {reason}" for node, reason in unlisted)
        )
    if len(_skipped) > MAX_SKIPPED_TESTS:
        problems.append(
            f"{len(_skipped)} tests skipped; at most {MAX_SKIPPED_TESTS} are "
            f"allowed. Counted as tests, not as reasons: pytest prints any "
            f"number of tests sharing a reason as one line."
        )

    changed = data_changes(_data_before, data_snapshot(DATA_DIR))
    if changed:
        problems.append(
            "the suite wrote into data/, which holds the real database and the "
            "kept statement. A test read a default path that points there. "
            "(A server left running against data/ can do this too; stop it.)"
        )
        problems.extend(f"  {change}" for change in changed)

    if problems:
        print("\n\n" + "\n\n".join(problems))
        session.exitstatus = 1

