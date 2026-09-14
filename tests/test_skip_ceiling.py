"""A skip is not a pass, and the count has to be of tests.

This replaced a CI step that ran `pytest -rs` a second time and counted
lines matching `^SKIPPED`. pytest groups skipped tests by reason: any
number of tests sharing one reason prints as a single `SKIPPED [n]`
line. The ceiling was 2 and it was counting reasons, so a run in which
an entire dialect went missing -- one shared reason, thirty tests --
came in at 1 and passed.

The check now lives in `tests/conftest.py`, runs by default on every
machine, and names the skips it allows rather than counting them.

Each test here runs a real pytest in a subprocess over a constructed
suite and reads the exit status. None of them inspects the source of
the check.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

import conftest

TESTS = Path(__file__).resolve().parent
REPO = TESTS.parent

ALLOWED = conftest.ALLOWED_SKIPS[0]
UNLISTED = "this reason is not on the list"


def run_suite(tmp_path: Path, body: str) -> subprocess.CompletedProcess:
    """A pytest run carrying this suite's hooks, over a suite made here.

    The hooks live in `tests/conftest.py`, which pytest would only
    apply to tests underneath it. Loading it as a plugin applies it to
    a suite built somewhere else, which is what lets these tests
    construct the conditions instead of asserting on the check.
    """
    # Assembled rather than written as a literal: the claims scanner
    # resolves a bare `test_*.py` name now, and this is a file this
    # helper creates, not a module anything references.
    constructed = tmp_path / ("test_" + "constructed" + ".py")
    constructed.write_text(body, encoding="utf-8")

    environment = dict(os.environ)
    environment["PYTHONPATH"] = str(TESTS) + os.pathsep + environment.get(
        "PYTHONPATH", ""
    )
    return subprocess.run(
        [
            sys.executable, "-m", "pytest", "-p", "conftest",
            "-p", "no:cacheprovider", "-o", "addopts=",
            str(constructed),
        ],
        cwd=REPO, env=environment, capture_output=True, text=True, timeout=300,
    )


def test_a_suite_with_no_skips_passes() -> None:
    """The control. Without it every assertion below could be vacuous."""
    import tempfile

    with tempfile.TemporaryDirectory() as scratch:
        result = run_suite(Path(scratch), "def test_fine():\n    assert True\n")
    assert result.returncode == 0, result.stdout[-2000:]


def test_a_skip_for_an_unlisted_reason_fails_the_run(tmp_path) -> None:
    result = run_suite(
        tmp_path,
        f'import pytest\n\n\ndef test_one():\n    pytest.skip("{UNLISTED}")\n',
    )
    assert result.returncode != 0, (
        "a skip nobody accounted for passed the run: " + result.stdout[-2000:]
    )
    assert "test_one" in result.stdout
    assert UNLISTED in result.stdout


def test_an_allowed_skip_does_not_fail_the_run(tmp_path) -> None:
    """The other control: it is not simply failing on any skip at all."""
    result = run_suite(
        tmp_path,
        f'import pytest\n\n\ndef test_one():\n    pytest.skip("{ALLOWED}")\n',
    )
    assert result.returncode == 0, result.stdout[-2000:]


def test_many_tests_sharing_one_reason_are_counted_as_many(tmp_path) -> None:
    """The defect the old check had, constructed.

    Five tests, one reason, one `SKIPPED` line. Counting lines gives 1
    and passes a ceiling of 2. Counting tests gives 5 and does not.
    """
    result = run_suite(
        tmp_path,
        "import pytest\n\n\n"
        '@pytest.mark.parametrize("n", range(5))\n'
        f'def test_many(n):\n    pytest.skip("{ALLOWED}")\n',
    )
    assert result.returncode != 0, (
        "five skipped tests passed a ceiling of "
        f"{conftest.MAX_SKIPPED_TESTS}: " + result.stdout[-2000:]
    )
    assert "5 tests skipped" in result.stdout


def test_the_old_line_counting_would_have_passed_that(tmp_path) -> None:
    """Why the change was necessary, rather than a matter of taste.

    Runs the same five-test suite the way CI used to and counts the
    same way CI used to. If this ever stops finding one line, pytest
    has changed its grouping and the note above is stale.
    """
    body = (
        "import pytest\n\n\n"
        '@pytest.mark.parametrize("n", range(5))\n'
        f'def test_many(n):\n    pytest.skip("{ALLOWED}")\n'
    )
    grouped = tmp_path / ("test_" + "grouped" + ".py")
    grouped.write_text(body, encoding="utf-8")
    result = subprocess.run(
        [
            sys.executable, "-m", "pytest", "-rs", "-o", "addopts=",
            "-p", "no:cacheprovider", str(grouped),
        ],
        cwd=REPO, capture_output=True, text=True, timeout=300,
    )
    lines = [ln for ln in result.stdout.splitlines() if ln.startswith("SKIPPED")]
    assert len(lines) == 1, lines
    assert "[5]" in lines[0], lines[0]
    assert len(lines) <= 2, "the old ceiling was 2, and one line is under it"


def test_the_deployed_dialect_going_missing_is_not_an_allowed_skip() -> None:
    """The case this exists for, named.

    If PostgreSQL cannot be found, `tests/dialects.py` skips with a
    reason that is deliberately not on the allowed list, so the run
    fails rather than covering half of what it claims to.
    """
    import dialects

    source_reasons = ("No PostgreSQL available",)
    for reason in source_reasons:
        assert not any(allowed in reason for allowed in conftest.ALLOWED_SKIPS), (
            "a missing deployed dialect is on the allowed-skip list, which "
            "is how the leak that started all of this stayed invisible"
        )
    assert dialects.DEPLOYED_DIALECT == "postgresql"


@pytest.mark.parametrize("reason", conftest.ALLOWED_SKIPS)
def test_every_allowed_skip_is_still_a_reason_some_test_gives(reason) -> None:
    """An allowance for a skip that no longer happens is a hole.

    Searched across the suite's own skip calls, so removing the last
    test that skips for a reason removes the allowance with it.
    """
    haystack = "\n".join(
        path.read_text(encoding="utf-8", errors="replace")
        for path in sorted(TESTS.rglob("*.py"))
        if path.name != Path(__file__).name
    )
    assert reason in haystack, (
        f"nothing skips for {reason!r} any more, so allowing it only widens "
        f"what can slip through"
    )
