"""The contamination guard.

The guard is committed. The fingerprints are not: they are keyed
digests of the author's real strategies and symbols, and writing that
material into a test so the test could grep for it would put the exact
content into the repository the guard exists to keep it out of.

So this file skips loudly when the fingerprint file is absent, rather
than passing. A guard that silently approves everything when its input
is missing is worse than no guard, because it reports success.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools" / "contamination"))

import scan  # noqa: E402

FINGERPRINTS = REPO / "tools" / "contamination" / "fingerprints.json"


@pytest.fixture(scope="module")
def data() -> dict:
    loaded = scan.load(FINGERPRINTS)
    if loaded is None:
        pytest.skip(
            "No fingerprint file. Generate one with "
            "`python tools/contamination/fingerprint.py <path-to-mock>`. "
            "Until then this repository is NOT being checked for contamination."
        )
    return loaded


def test_the_fingerprint_file_is_never_committed() -> None:
    """The guard ships; the material it guards against does not.

    Checked whether or not the file exists locally, because the rule
    holds either way.
    """
    result = subprocess.run(
        ["git", "-C", str(REPO), "check-ignore", "-q", "--no-index", "--",
         "tools/contamination/fingerprints.json"],
        capture_output=True,
    )
    assert result.returncode == 0, "fingerprints.json is not ignored by git"

    tracked = subprocess.run(
        ["git", "-C", str(REPO), "ls-files", "tools/contamination/"],
        capture_output=True,
        text=True,
    )
    assert "fingerprints.json" not in tracked.stdout


def test_the_generator_is_committed() -> None:
    """Without it, the guard cannot be rebuilt during an audit."""
    tracked = subprocess.run(
        ["git", "-C", str(REPO), "ls-files", "tools/contamination/"],
        capture_output=True,
        text=True,
    ).stdout
    assert "tools/contamination/fingerprint.py" in tracked
    assert "tools/contamination/scan.py" in tracked


def test_the_guard_is_not_empty(data) -> None:
    """A guard with nothing in it approves everything."""
    assert len(data["entries"]) >= 20, (
        f"only {len(data['entries'])} fingerprints; the generator probably "
        f"failed to find the arrays it was looking for"
    )
    assert data["patterns"], "no format patterns loaded"


# The groups a fingerprint file has to cover to be usable. Hoisted out
# of the assertion below because the CI fixture has to satisfy it too,
# and a fixture built against a remembered subset of this list produced
# a clean checkout that failed instead of skipping.
#
# Read by tests/test_contamination_scanner.py::test_the_ci_fixture_covers_every_group_the_guard_requires.
REQUIRED_GROUPS = ("PLAYBOOKS", "REGIMES", "SYMBOLS", "thesis[]")
REQUIRED_PATTERN = "gamma_note"


def test_the_guard_covers_every_named_group(data) -> None:
    """The full list, not a convenient subset.

    Groups are named by their identifiers in the source mock, which say
    nothing about what they contain.
    """
    groups = {entry["group"] for entry in data["entries"]}
    for required in REQUIRED_GROUPS:
        assert required in groups, f"the guard does not cover {required}"

    pattern_names = {pattern["name"] for pattern in data["patterns"]}
    assert REQUIRED_PATTERN in pattern_names


def test_symbols_are_matched_case_sensitively(data) -> None:
    """Otherwise a four-letter symbol collides with ordinary English.

    This was a real false positive: a build backend named `build_meta`
    matched a symbol once the token had been folded to lowercase.
    """
    exact = [e for e in data["entries"] if e.get("match") == "exact"]
    assert exact, "no single-token fingerprints, so symbols are unguarded"


def test_the_repository_is_clean(data) -> None:
    matches = scan.scan_repository(data)
    # Reported by file, line and group. Never by content: a failing
    # build must not print the material into a log.
    report = "\n".join(f"  {m.path}:{m.line} [{m.group}] {m.kind}" for m in matches)
    assert not matches, f"contaminated content found:\n{report}"


def test_the_guard_catches_the_material_it_is_built_from(data) -> None:
    """The negative control, and the only honest one available.

    Planting a sample in this file would commit the material. Pointing
    the scanner at the mock instead proves the guard fires without any
    of it being written down here.
    """
    # The path comes from the environment. Hard-coding it would put a
    # local path -- and a username -- in the repository, which is one of
    # the things this repository is not allowed to contain.
    location = os.environ.get("AD_JOURNAL_MOCK_PATH")
    if not location:
        pytest.skip(
            "Set AD_JOURNAL_MOCK_PATH to the source mock to run the guard's "
            "own negative control. Without it, the guard is untested."
        )
    mock = Path(location)
    if not mock.is_file():
        pytest.skip("AD_JOURNAL_MOCK_PATH does not point at a file")

    matches = scan.scan_text(mock.read_text(encoding="utf-8"), data)
    groups = {match.group for match in matches}
    for required in ("PLAYBOOKS", "REGIMES", "SYMBOLS", "thesis[]", "gamma_note"):
        assert required in groups, f"the guard failed to detect {required} in the mock"
    assert len(matches) >= 30


def test_the_scanner_examines_real_files(data) -> None:
    """A scanner that walks an empty list reports no contamination."""
    assert len(scan.tracked_files()) > 10


def test_a_missing_fingerprint_file_does_not_silently_pass() -> None:
    """`load` returns None rather than an empty guard."""
    assert scan.load(REPO / "tools" / "contamination" / "does-not-exist.json") is None


def test_an_empty_fingerprint_file_is_refused(tmp_path: Path) -> None:
    empty = tmp_path / "empty.json"
    empty.write_text('{"salt": "00", "entries": [], "patterns": []}', encoding="utf-8")
    with pytest.raises(RuntimeError, match="approves everything"):
        scan.load(empty)
