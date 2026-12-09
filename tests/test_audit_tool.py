"""The pre-publication gate, tested like anything else.

`tools/audit.py` is the last thing that runs before anything is
published, and for two rounds it was the least-verified code in the
project: no tests at all, while five separate one-line mutations of it
survived a mutation run, including deleting the line that was the
previous audit's headline fix.

It is also the file whose own docstring says there is no state in which
it prints success without having done the work. That sentence was
false: `tracked()` ignored git's return code, so on a ZIP download or
any directory that is not a repository, six checks -- the contamination
guard among them -- passed over zero files and the tool exited zero.

So this module runs the real tool as a subprocess against a real
throwaway repository, plants one violation of each kind, and asserts
both the exit status and the specific line. Then it takes the
repository away and asserts that the tool says so instead of passing.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent

# The audit's own dispatch table, imported so the tests below cannot
# drift away from the checks that actually exist.
sys.path.insert(0, str(REPO / "tools"))

FIXED_DATE = "2031-03-04T09:00:00 +0000"
NOREPLY = "ad-journal@users.noreply.github.com"


# ══════════════════════════════════════════════════════════════════════
#  A throwaway repository that the audit passes
# ══════════════════════════════════════════════════════════════════════
#
#  Built from the tracked tree rather than from a hand-written
#  miniature, because a miniature is a second thing to keep in step and
#  the checks are about this repository's shape.


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "GIT_AUTHOR_NAME": "Fixture",
            "GIT_COMMITTER_NAME": "Fixture",
            "GIT_AUTHOR_EMAIL": NOREPLY,
            "GIT_COMMITTER_EMAIL": NOREPLY,
            "GIT_AUTHOR_DATE": FIXED_DATE,
            "GIT_COMMITTER_DATE": FIXED_DATE,
        },
    )
    if check:
        assert result.returncode == 0, f"git {args}: {result.stderr}"
    return result


# A synthetic source document for the contamination generator, so these
# tests never touch the real one and never need it to be present.
#
# Assembled at runtime, every piece of it. Written out as literals, the
# generated fingerprints matched this very file the moment the guard ran
# over the copied tree, and the clean-tree baseline failed: the document
# used to fingerprint a repository cannot be a literal inside that
# repository. Built from parts, no symbol and no phrase exists in this
# source as a matchable run -- the symbols are lower-case here and
# upper-cased at runtime, and the phrases carry a placeholder where the
# distinguishing word goes.
SYNTHETIC_WORDS = (
    "alfa", "brvo", "chli", "dlta", "echo", "foxt",
    "golf", "hotl", "inda", "jult", "kilo", "lima",
)
SYMBOL_PREFIX = "Q" + "A"
SYNTHETIC_SYMBOLS = [SYMBOL_PREFIX + word.upper() for word in SYNTHETIC_WORDS]

PHRASE_TEMPLATE = "Fixture playbook {which} for the audit tool tests"
SYNTHETIC_PHRASES = [PHRASE_TEMPLATE.format(which=w) for w in SYNTHETIC_WORDS]

SYNTHETIC_MOCK = (
    "const SYMBOLS = ["
    + ", ".join(f'"{symbol}"' for symbol in SYNTHETIC_SYMBOLS)
    + "];\nconst PLAYBOOKS = [\n"
    + "\n".join(f'  {{ name: "{phrase}", criteria: "x" }},' for phrase in SYNTHETIC_PHRASES)
    + "\n];\n"
)

PLANTED_PHRASE = SYNTHETIC_PHRASES[0]


def _fingerprint(repo: Path) -> None:
    """Generate a fingerprint file for the throwaway tree.

    Never the real one. The real fingerprints are a local artefact that
    a checkout is not required to have, and a test that needs them is a
    test that skips on a fresh machine.
    """
    sys.path.insert(0, str(repo / "tools" / "contamination"))
    source = repo / "synthetic-mock.jsx"
    source.write_text(SYNTHETIC_MOCK, encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(repo / "tools" / "contamination" / "fingerprint.py"),
         str(source)],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    source.unlink()

    written = repo / "tools" / "contamination" / "fingerprints.json"
    data = json.loads(written.read_text(encoding="utf-8"))
    assert len(data["entries"]) >= 20, (
        f"the synthetic mock produced only {len(data['entries'])} fingerprints; "
        f"the audit refuses to run the guard on fewer than 20"
    )


@pytest.fixture(scope="session")
def template(tmp_path_factory) -> Path:
    """A committed copy of the tracked tree, built once."""
    listing = subprocess.run(
        ["git", "-C", str(REPO), "ls-files"], capture_output=True, text=True
    )
    assert listing.returncode == 0, "this test needs the working repository"
    files = [line for line in listing.stdout.splitlines() if line]
    assert len(files) >= 60, f"only {len(files)} tracked files; refusing to build on that"

    repo = tmp_path_factory.mktemp("audit-template") / "repo"
    repo.mkdir()
    for relative in files:
        destination = repo / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO / relative, destination)

    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "Fixture tree")
    _fingerprint(repo)
    return repo


@pytest.fixture
def repo(template: Path, tmp_path: Path) -> Path:
    destination = tmp_path / "repo"
    shutil.copytree(template, destination)
    return destination


def run_audit(repo: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(repo / "tools" / "audit.py")],
        cwd=str(repo),
        capture_output=True,
        text=True,
        env={
            **os.environ,
            # The copy's own package, not the installed one, so the
            # checks that import the application describe the tree
            # being audited.
            "PYTHONPATH": os.pathsep.join(
                [str(repo / "backend"), str(repo / "tests")]
            ),
        },
    )


# ══════════════════════════════════════════════════════════════════════
#  The baseline
# ══════════════════════════════════════════════════════════════════════


def test_the_fixture_tree_passes(repo: Path) -> None:
    """The negative control for every test below.

    If the throwaway tree did not pass, a planted violation producing a
    failure would prove nothing.
    """
    result = run_audit(repo)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "all checks passed" in result.stdout
    assert "DID NOT RUN" not in result.stdout


def test_every_check_reports_a_line(repo: Path) -> None:
    """Each named check appears in the output, having examined something."""
    import audit

    result = run_audit(repo)
    for title, _ in audit.CHECKS:
        assert f" {title}:" in result.stdout, f"the audit printed nothing for {title!r}"


def test_the_dispatch_table_holds_every_check_defined() -> None:
    """A check that exists but is never called is a check that does not run.

    The table is the only thing that runs anything, so a check dropped
    from it is silently gone.
    """
    import audit

    defined = {
        value
        for name, value in vars(audit).items()
        if name.startswith("check_") and callable(value)
    }
    dispatched = {check for _, check in audit.CHECKS}
    assert defined == dispatched, (
        f"not dispatched: {sorted(f.__name__ for f in defined - dispatched)}"
    )


# ══════════════════════════════════════════════════════════════════════
#  One planted violation of each kind
# ══════════════════════════════════════════════════════════════════════


def _remove_tree(path: Path) -> None:
    """Delete a `.git` directory on Windows too.

    Git marks loose objects read-only, and `os.unlink` refuses those.
    """
    def force(function, target, _excinfo):
        os.chmod(target, stat.S_IWRITE)
        function(target)

    shutil.rmtree(path, onexc=force)


def _append(repo: Path, relative: str, text: str) -> None:
    path = repo / relative
    path.write_text(path.read_text(encoding="utf-8") + text, encoding="utf-8")


def plant_local_path(repo: Path) -> None:
    # Assembled from pieces so this file is not itself a finding. The
    # audit scans every tracked file for a developer's home directory,
    # and the test that proves it works must not be the thing it
    # catches. Adding this file to the audit's exclusion list would
    # have been the other way, and it would have made the file most
    # likely to contain a planted path the one file nothing scans.
    separator = chr(92)
    drive = "C:" + separator
    _append(
        repo,
        "README.md",
        f"\nBuilt from {drive}Users{separator}someone{separator}notes.txt\n",
    )


def plant_exception_text(repo: Path) -> None:
    _append(
        repo,
        "backend/ad_journal/errors.py",
        "\n\ndef _leak(exc):\n    return {'message': str(exc)}\n",
    )


def plant_seed_data(repo: Path) -> None:
    versions = sorted((repo / "backend" / "alembic" / "versions").glob("*.py"))
    _append(
        repo,
        versions[0].relative_to(repo).as_posix(),
        "\n\ndef seed(op, table):\n    op.bulk_insert(table, [{'name': 'a setup'}])\n",
    )


def plant_filled_example_secret(repo: Path) -> None:
    path = repo / ".env.example"
    text = path.read_text(encoding="utf-8")
    path.write_text(
        text.replace("SESSION_SECRET=", "SESSION_SECRET=not-actually-blank"),
        encoding="utf-8",
    )


def plant_unpinned_image(repo: Path) -> None:
    path = repo / "Dockerfile"
    lines = path.read_text(encoding="utf-8").splitlines()
    for index, line in enumerate(lines):
        if line.startswith("FROM ") and "@sha256:" in line:
            lines[index] = line.split("@sha256:")[0]
            break
    else:  # pragma: no cover -- the fixture tree pins its images
        raise AssertionError("no pinned FROM line to unpin")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def plant_tracked_secret_file(repo: Path) -> None:
    (repo / "notes.sql").write_text("-- a dump\n", encoding="utf-8")
    # Forced past .gitignore on purpose. What this check answers is what
    # is in the index, not what the ignore file intended -- `git add -f`,
    # a bad merge, or a rule added after the fact all get there.
    _git(repo, "add", "-f", "notes.sql")
    _git(repo, "commit", "-q", "-m", "Add a file that should never be tracked")


def plant_too_many_vendored_assets(repo: Path) -> None:
    """More files in the carved-out directory than its own ceiling.

    The vendored fonts are excluded from the repository's file-count
    tripwire, so they carry a cap of their own -- and nothing was
    holding that cap up. A directory a tripwire steps around is where
    something would go.
    """
    fonts = repo / "frontend" / "public" / "fonts"
    fonts.mkdir(parents=True, exist_ok=True)
    for index in range(70):
        (fonts / f"padding-{index:03d}.woff2").write_bytes(b"wOF2" + bytes(16))
    _git(repo, "add", "-f", "frontend/public/fonts")
    _git(repo, "commit", "-q", "-m", "Add more vendored assets than the cap allows")


def plant_captured_session(repo: Path) -> None:
    """A captured browser session, committed under a directory that belongs.

    `.har`, `.json` and `.xml` are on the audit's forbidden list because
    they are the shapes a raw broker statement, an exported query and a
    recorded session arrive in. Planted under `docker/` so that the tree
    shape check has nothing to say and only the index rule fires.
    """
    (repo / "docker" / "capture.har").write_text('{"log": {}}', encoding="utf-8")
    _git(repo, "add", "-f", "docker/capture.har")
    _git(repo, "commit", "-q", "-m", "Add a captured session")


def plant_unexpected_top_level(repo: Path) -> None:
    (repo / "scratch").mkdir()
    (repo / "scratch" / "note.py").write_text("# working notes\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "Add a directory that does not belong")


def plant_broker_message_column(repo: Path) -> None:
    """A column on a broker table that could hold a driver message.

    The pinned list is the check. A pattern is not: the version before
    this one looked for names ending in error/exception/traceback/detail
    and let `broker_message` through.
    """
    models = repo / "backend" / "ad_journal" / "db" / "models.py"
    text = models.read_text(encoding="utf-8")
    anchor = '    __tablename__ = "sync_runs"'
    assert anchor in text, "the sync_runs table is not where this test expects it"
    models.write_text(
        text.replace(
            anchor,
            anchor + "\n\n    broker_message: Mapped[str | None] = mapped_column(String(400))",
        ),
        encoding="utf-8",
    )


def plant_message_column_elsewhere(repo: Path) -> None:
    """And the denylist that covers every other table."""
    models = repo / "backend" / "ad_journal" / "db" / "models.py"
    text = models.read_text(encoding="utf-8")
    anchor = '    __tablename__ = "executions"'
    assert anchor in text
    models.write_text(
        text.replace(
            anchor,
            anchor + "\n\n    raw_response: Mapped[str | None] = mapped_column(String(400))",
        ),
        encoding="utf-8",
    )


def plant_missing_env_example(repo: Path) -> None:
    """The file the check is about, gone.

    `read` swallows the error and returns an empty string, which reads
    as "every variable is blank" -- a missing file passing a check about
    its contents.
    """
    (repo / ".env.example").unlink()


def plant_two_paths_on_one_line(repo: Path) -> None:
    """An allowed mention and a real one, together.

    A Windows system directory is exempt because a test harness names
    it. Exempting the whole line meant one such mention suppressed every
    other path pattern on it.
    """
    separator = chr(92)
    drive = "C:" + separator
    _append(
        repo,
        "README.md",
        f"\nRun it from {drive}Windows, not from {drive}Users{separator}someone.\n",
    )


def plant_contamination(repo: Path) -> None:
    _append(repo, "README.md", f"\n<!-- {PLANTED_PHRASE} -->\n")


def plant_personal_commit_metadata(repo: Path) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-q", "--amend", "--no-edit",
         "--author=Someone <someone@example.com>", "--date=2031-03-04T09:00:00 +0200"],
        capture_output=True, text=True, check=True,
        env={**os.environ,
             "GIT_COMMITTER_NAME": "Someone",
             "GIT_COMMITTER_EMAIL": "someone@example.com",
             "GIT_COMMITTER_DATE": "2031-03-04T09:00:00 +0200"},
    )


def _a_reached_day():
    """A day inside the window whatever day the suite runs on: three
    days ago, which is never before the window's start."""
    from datetime import UTC, datetime, timedelta

    return (datetime.now(UTC) - timedelta(days=3)).date()


def plant_iso_date_in_window(repo: Path) -> None:
    """A dated note about real use, the way the hand scrub kept finding them."""
    _append(repo, "README.md", f"\nMeasured against the live service on {_a_reached_day().isoformat()}.\n")


def plant_yearless_date_in_a_test_name(repo: Path) -> None:
    """A day and a spelled-out month in a test name: no year, and still a day."""
    day = _a_reached_day()
    month = day.strftime("%B").lower()
    _append(repo, "tests/test_audit_tool.py", f"\n\ndef test_the_{day.day}_{month}_sync() -> None:\n    pass\n")


def plant_python_date_in_window(repo: Path) -> None:
    day = _a_reached_day()
    _append(repo, "tests/test_autosync.py", f"\nREAL_DAY = date({day.year}, {day.month}, {day.day})\n")


def plant_stale_date_allowance(repo: Path) -> None:
    """The illustration an allowance was for, gone; the allowance left."""
    # Assembled, so this file does not itself name the date.
    illustration = " ".join(["1", "November", str(2026)])
    panels = repo / "frontend" / "src" / "components" / "Panels.jsx"
    text = panels.read_text(encoding="utf-8")
    assert illustration in text, "the allowlisted illustration is not where this test expects it"
    panels.write_text(text.replace(illustration, "the first of a month"), encoding="utf-8")


VIOLATIONS = [
    ("local paths", plant_local_path),
    ("exception text", plant_exception_text),
    ("no seed data", plant_seed_data),
    ("example secrets blank", plant_filled_example_secret),
    ("images digest-pinned", plant_unpinned_image),
    ("index clean", plant_tracked_secret_file),
    ("index clean", plant_captured_session),
    ("tracked tree shape", plant_unexpected_top_level),
    ("contamination", plant_contamination),
    ("message columns", plant_broker_message_column),
    ("message columns", plant_message_column_elsewhere),
    ("local paths", plant_two_paths_on_one_line),
    ("tracked file count", plant_too_many_vendored_assets),
    ("commit metadata", plant_personal_commit_metadata),
    ("dates in the real window", plant_iso_date_in_window),
    ("dates in the real window", plant_yearless_date_in_a_test_name),
    ("dates in the real window", plant_python_date_in_window),
    ("dates in the real window", plant_stale_date_allowance),
]


@pytest.mark.parametrize(
    "title,plant", VIOLATIONS, ids=[f"{t}:{p.__name__}" for t, p in VIOLATIONS]
)
def test_a_planted_violation_is_reported_and_fails_the_run(repo, title, plant) -> None:
    plant(repo)
    result = run_audit(repo)

    assert result.returncode != 0, (
        f"the audit exited zero with a planted {title} violation:\n{result.stdout}"
    )
    assert f"FAIL {title}:" in result.stdout, (
        f"the run failed, but not for {title!r}:\n{result.stdout}"
    )
    assert f"FAILED: " in result.stdout and title in result.stdout.rsplit("FAILED:", 1)[1]


# ══════════════════════════════════════════════════════════════════════
#  ...and the state that made all of it vacuous
# ══════════════════════════════════════════════════════════════════════


def test_a_missing_env_example_reports_did_not_run(repo: Path) -> None:
    """Not a pass, and not the floor's message either.

    Deleting the file also trips the floor on how many variables were
    examined, so both the guard and its backstop produce a refusal. The
    assertion names the one being tested, because a test satisfied by
    either cannot tell which one fired -- which is how this check came
    to have no test of its own.
    """
    plant_missing_env_example(repo)
    result = run_audit(repo)

    assert result.returncode != 0
    assert "FAIL example secrets blank: DID NOT RUN" in result.stdout
    assert "does not exist" in result.stdout, (
        f"the refusal came from somewhere other than the missing file:\n"
        f"{result.stdout}"
    )


def test_a_tree_that_is_not_a_repository_reports_did_not_run(repo: Path) -> None:
    """The finding, exactly.

    `git ls-files` fails here. Every check that reads the tracked tree
    used to receive an empty list, examine nothing, and pass.
    """
    _remove_tree(repo / ".git")
    result = run_audit(repo)

    assert result.returncode != 0, result.stdout
    assert "all checks passed" not in result.stdout
    assert "DID NOT RUN" in result.stdout
    # Specifically including the guard against publishing real content.
    assert "FAIL contamination: DID NOT RUN" in result.stdout
    assert result.stdout.count("DID NOT RUN") >= 6, (
        f"only {result.stdout.count('DID NOT RUN')} check(s) admitted they could "
        f"not run:\n{result.stdout}"
    )


def test_a_truncated_file_listing_reports_did_not_run(repo: Path) -> None:
    """A repository that lists almost nothing is not this repository.

    A `.git` that exists is not the same as a listing that is real: a
    stale index, a partial checkout or a sparse cone all return a short
    list with a zero exit status.
    """
    keep = ["README.md", ".gitignore"]
    _git(repo, "rm", "-r", "-q", "--cached", ".")
    _git(repo, "add", "-f", *keep)
    _git(repo, "commit", "-q", "-m", "Truncated index")

    result = run_audit(repo)
    assert result.returncode != 0
    assert "DID NOT RUN" in result.stdout
    assert "all checks passed" not in result.stdout


def test_a_check_that_raises_is_a_failed_check(repo: Path) -> None:
    """Not a traceback and an exit code nobody reads.

    Every check runs behind a handler that turns any exception into a
    reported failure, so one broken check cannot take the run down and
    leave the rest unreported.
    """
    path = repo / "tools" / "audit.py"
    text = path.read_text(encoding="utf-8")
    broken = text.replace(
        "def check_no_seed_data() -> None:",
        "def check_no_seed_data() -> None:\n    raise RuntimeError('deliberately broken')",
    )
    assert broken != text
    path.write_text(broken, encoding="utf-8")

    result = run_audit(repo)
    assert result.returncode != 0
    assert "FAIL no seed data: DID NOT RUN" in result.stdout
    # And the run continued: the checks after it still reported.
    assert "index clean:" in result.stdout
    assert "routes:" in result.stdout or "route count:" in result.stdout


# ══════════════════════════════════════════════════════════════════════
#  `tracked()` itself
#
#  The two guards on the tracked file list -- git's return code, and a
#  floor on how many paths came back -- survived a mutation run each,
#  because removing either one left the other to produce the same
#  outcome through the fixture tree. Defence in depth is why they both
#  exist; it is also why neither was actually being tested. So they are
#  tested here one at a time.
# ══════════════════════════════════════════════════════════════════════


def _audit_module():
    import audit

    audit._tracked_cache = None
    return audit


def test_a_failed_git_listing_raises_rather_than_returning_nothing(monkeypatch) -> None:
    audit = _audit_module()

    def failed(*_args, **_kwargs):
        return subprocess.CompletedProcess([], returncode=128, stdout="", stderr="fatal")

    monkeypatch.setattr(audit.subprocess, "run", failed)
    with pytest.raises(audit.AuditCannotRun) as caught:
        audit.tracked()
    # The exit status, not the command name. Both refusals mention
    # `git ls-files`, so asserting on that alone let the return-code
    # check be deleted while the length floor answered in its place --
    # which is what a mutation run reported, and it was right.
    assert "exit 128" in str(caught.value)
    audit._tracked_cache = None


def test_a_short_git_listing_raises_even_though_git_succeeded(monkeypatch) -> None:
    audit = _audit_module()
    listing = "README.md\n.gitignore\n"

    def truncated(*_args, **_kwargs):
        return subprocess.CompletedProcess([], returncode=0, stdout=listing, stderr="")

    monkeypatch.setattr(audit.subprocess, "run", truncated)
    with pytest.raises(audit.AuditCannotRun) as caught:
        audit.tracked()
    assert "2 path(s)" in str(caught.value)
    audit._tracked_cache = None


def test_a_real_listing_is_returned(monkeypatch) -> None:
    """The negative control: `tracked()` is not refusing everything."""
    audit = _audit_module()
    files = audit.tracked()
    assert len(files) >= audit.MIN_TRACKED_FILES
    audit._tracked_cache = None


def test_the_floor_helper_refuses_a_short_count() -> None:
    audit = _audit_module()
    with pytest.raises(audit.AuditCannotRun) as caught:
        audit.floor(3, 40, "files")
    assert "3 files" in str(caught.value)
    # And is quiet when the count is there.
    audit.floor(40, 40, "files")
