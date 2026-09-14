"""Shared test fixtures.

Tests build `Settings` explicitly rather than reading `.env`, so the
suite behaves the same on a machine that has a `.env` and one that does
not.
"""

from __future__ import annotations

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
    }
    base.update(overrides)
    # `_env_file=None` stops pydantic-settings reading a real .env and
    # silently filling in values the test did not ask for.
    return Settings(_env_file=None, **base)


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

    if problems:
        print("\n\n" + "\n\n".join(problems))
        session.exitstatus = 1

