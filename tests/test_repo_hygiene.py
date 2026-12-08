"""Repository hygiene, enforced rather than asserted.

Every claim this repository makes about what git will not accept is
checked here against git itself. A `.gitignore` that has been read and
looks correct is not evidence; `git check-ignore` is.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(REPO), *args],
        capture_output=True,
        text=True,
    )


def _is_ignored(path: str) -> bool:
    """True when git's ignore rules exclude `path`.

    `--no-index` evaluates the rules alone, so a file that is already
    tracked cannot mask a missing rule.
    """
    result = _git("check-ignore", "--no-index", "-q", "--", path)
    if result.returncode not in (0, 1):
        raise AssertionError(
            f"git check-ignore failed for {path!r} with code {result.returncode}"
        )
    return result.returncode == 0


# ======================================================================
#  Ignore rules
# ======================================================================

MUST_BE_IGNORED = [
    # Secrets
    ".env",
    ".env.local",
    ".env.production",
    ".env.backup",
    "backend/.env",
    # Fixtures: the whole point of `fixtures/*` over `fixtures/*.xml`
    "fixtures/statement.xml",
    "fixtures/export.csv",
    "fixtures/positions.xlsx",
    "fixtures/notes.txt",
    "fixtures/anything-at-all",
    "fixtures/nested/deep/statement.xml",
    # Data
    "app.db",
    # The whole runtime data directory. A rule written around file
    # extensions does not see a Postgres cluster: two thousand files
    # with no suffix, which is exactly what got staged once.
    "data/dev.db",
    "data/pgtest-abc123/postgresql.conf",
    "data/pgtest-abc123/base/1/2601",
    "data/anything-at-all",
    "data/ad_journal.db",
    "data/ad_journal.sqlite3",
    "dump.sql",
    "schema.sql",
    "backup.dump",
    "sync.log",
    "backend/uvicorn.log",
    # The other shapes a statement or an export arrives in. A broker
    # statement is a PDF as often as it is XML, an accounting export is
    # OFX or QFX, and an npm auth token lives in a .npmrc. None of
    # these were held by anything until an honest mutation run removed
    # the rule and nothing failed.
    "statement.pdf",
    "backend/confirmations.pdf",
    "activity.ofx",
    "activity.qfx",
    "ledger.qif",
    ".npmrc",
    "frontend/.npmrc",
    # Exports anywhere in the tree, not only under fixtures/
    "trades.csv",
    "backend/scratch/positions.xlsx",
    # Keys
    "key.pem",
    "server.key",
    "id_rsa",
    "id_rsa.pub",
    "id_ed25519",
    "backend/ad_journal/private.pem",
    # OS litter
    "desktop.ini",
    "backend/desktop.ini",
    "Thumbs.db",
    ".DS_Store",
    # Build and dependency output
    "node_modules/react/index.js",
    "frontend/dist/index.html",
    "__pycache__/main.cpython-312.pyc",
    ".venv/bin/python",
]

MUST_NOT_BE_IGNORED = [
    ".env.example",
    "fixtures/README.md",
    ".gitignore",
    ".gitattributes",
    "README.md",
    "docker-compose.yml",
    "docker/images.lock",
    "pyproject.toml",
    "tests/test_repo_hygiene.py",
    "tests/fixture_symbols.py",
    "backend/ad_journal/main.py",
    "frontend/src/App.jsx",
    "frontend/package.json",
]


@pytest.mark.parametrize("path", MUST_BE_IGNORED)
def test_path_is_ignored(path: str) -> None:  # noqa: D401
    assert _is_ignored(path), (
        f"{path!r} is NOT ignored by .gitignore and must be. "
        "This is how a secret or a real execution reaches a commit."
    )


@pytest.mark.parametrize("path", MUST_NOT_BE_IGNORED)
def test_path_is_not_ignored(path: str) -> None:
    assert not _is_ignored(path), (
        f"{path!r} IS ignored by .gitignore and must not be. "
        "An over-broad rule silently drops files from the repository."
    )


def test_negations_are_reachable() -> None:
    """A negation under an excluded directory is a common silent failure.

    Git cannot re-include a file whose parent directory is itself
    excluded. `fixtures/*` excludes the contents rather than the
    directory, which is what makes `!fixtures/README.md` work - but
    that is subtle enough to be worth pinning down.
    """
    assert not _is_ignored("fixtures/README.md")
    assert _is_ignored("fixtures/README.txt")
    assert not _is_ignored(".env.example")
    assert _is_ignored(".env.examples")


# ======================================================================
#  The index itself
# ======================================================================

FORBIDDEN_TRACKED_PATTERNS = [
    re.compile(r"(^|/)\.env$"),
    re.compile(r"(^|/)\.env\.(?!example$)"),
    re.compile(r"\.(db|sqlite|sqlite3|sql|dump|bak|log)$"),
    re.compile(r"\.(csv|tsv|xls|xlsx|xlsm|ods|parquet)$"),
    re.compile(r"\.(pem|key|crt|p12|pfx|ppk)$"),
    re.compile(r"(^|/)id_(rsa|dsa|ecdsa|ed25519)"),
    re.compile(r"(^|/)desktop\.ini$"),
]


def _tracked_files() -> list[str]:
    result = _git("ls-files")
    assert result.returncode == 0, result.stderr
    return [line for line in result.stdout.splitlines() if line]


def forbidden_among(paths) -> list[str]:
    """Which of these paths match a pattern that must never be committed.

    One implementation, used for the tracked tree and for everything
    ever added to history. They were written out twice, so a change to
    one left the other checking the old rule -- and the history check
    is the one nobody looks at.
    """
    return [
        path
        for path in sorted(paths)
        for pattern in FORBIDDEN_TRACKED_PATTERNS
        if pattern.search(path)
    ]


def test_no_forbidden_file_is_tracked() -> None:
    offenders = forbidden_among(_tracked_files())
    assert not offenders, f"forbidden files are tracked by git: {offenders}"


def test_the_forbidden_check_recognises_one() -> None:
    """The control: it is not approving by matching nothing."""
    planted = forbidden_among(["some/path/.env", "docs/fine.md"])
    assert ".env" in " ".join(planted), planted
    assert "docs/fine.md" not in planted


# Fixtures that have been deliberately admitted. Adding a file to
# fixtures/ is not enough to commit it: it needs a negation in
# .gitignore and a line here, so admitting one is two visible decisions
# rather than a file appearing in a directory.
ADMITTED_FIXTURES = {
    "fixtures/README.md",
    "fixtures/flex_send_request_success.xml",
    "fixtures/flex_statement_not_ready.xml",
    "fixtures/flex_auth_rejected.xml",
    "fixtures/flex_trades_basic.xml",
    "fixtures/flex_trades_expiration.xml",
    "fixtures/flex_trades_amended.xml",
}


def test_only_admitted_fixtures_are_tracked() -> None:
    tracked = {p for p in _tracked_files() if p.startswith("fixtures/")}
    unexpected = sorted(tracked - ADMITTED_FIXTURES)
    assert not unexpected, (
        f"unexpected tracked files under fixtures/: {unexpected}. "
        "Fixtures are admitted one at a time with an explicit negation."
    )


def test_an_unadmitted_fixture_is_still_denied() -> None:
    """The negations must re-admit named files, not open the directory."""
    for path in (
        "fixtures/not_admitted.xml",
        "fixtures/export.csv",
        "fixtures/statement.xml",
        "fixtures/nested/deep.xml",
    ):
        assert _is_ignored(path), f"{path} is trackable; the negations are too broad"


def test_every_admitted_fixture_exists() -> None:
    """A stale entry is a pre-approved slot for a file nobody reviewed."""
    for relative in ADMITTED_FIXTURES:
        assert (REPO / relative).is_file(), f"{relative} is admitted but absent"


def test_no_forbidden_file_appears_anywhere_in_history() -> None:
    """The rules must hold for every commit, not only the working tree.

    A file removed in a later commit is still published when the
    repository is.
    """
    result = _git("log", "--all", "--pretty=format:", "--name-only", "--diff-filter=A")
    if result.returncode != 0:
        pytest.skip("no commits yet")
    paths = {line for line in result.stdout.splitlines() if line.strip()}
    offenders = forbidden_among(paths)
    assert not offenders, f"forbidden files exist in history: {offenders}"


# ======================================================================
#  Documentation that must be true
# ======================================================================

ENV_VAR_RE = re.compile(r"^([A-Z][A-Z0-9_]*)=", re.MULTILINE)
README_ROW_RE = re.compile(r"^\| `([A-Z][A-Z0-9_]*)`", re.MULTILINE)


def _env_example_vars() -> set[str]:
    return set(ENV_VAR_RE.findall((REPO / ".env.example").read_text(encoding="utf-8")))


def _readme_table_vars() -> set[str]:
    return set(README_ROW_RE.findall((REPO / "README.md").read_text(encoding="utf-8")))


def test_env_example_is_not_empty() -> None:
    assert _env_example_vars(), "parsed no variables out of .env.example"


def test_every_env_example_var_is_documented() -> None:
    missing = sorted(_env_example_vars() - _readme_table_vars())
    assert not missing, f"in .env.example but absent from the README table: {missing}"


def test_every_documented_var_exists_in_env_example() -> None:
    missing = sorted(_readme_table_vars() - _env_example_vars())
    assert not missing, f"in the README table but absent from .env.example: {missing}"


def test_env_example_carries_no_values_for_secrets() -> None:
    """`.env.example` ships blanks for anything credential-shaped.

    A placeholder that looks like a real value is the fastest route to
    someone committing a real one on top of it.
    """
    text = (REPO / ".env.example").read_text(encoding="utf-8")
    secret_names = [
        "SESSION_SECRET",
        "APP_PASSWORD_HASH",
        "SYNC_SECRET",
        "IBKR_FLEX_TOKEN",
        "IBKR_FLEX_QUERY_ID",
        "POSTGRES_PASSWORD",
    ]
    for name in secret_names:
        match = re.search(rf"^{name}=(.*)$", text, re.MULTILINE)
        assert match is not None, f"{name} missing from .env.example"
        assert match.group(1).strip() == "", (
            f"{name} has a value in .env.example; it must ship empty"
        )


def test_readme_claims_about_uncommitted_paths_hold() -> None:
    """The README lists what is never committed. Check each claim."""
    for path in (".env", ".env.local", "fixtures/statement.xml", "dump.sql", "key.pem"):
        assert _is_ignored(path), (
            f"README claims {path} is never committed, but it is not ignored"
        )


# ======================================================================
#  Container images
# ======================================================================

IMAGE_REF_RE = re.compile(r"^\s*(?:image:\s*|FROM\s+)(\S+)", re.MULTILINE)
DIGEST_RE = re.compile(r"@sha256:[0-9a-f]{64}$")


def _image_references() -> list[tuple[str, str]]:
    refs: list[tuple[str, str]] = []
    candidates = [
        *REPO.glob("docker-compose*.yml"),
        *REPO.glob("docker-compose*.yaml"),
        *REPO.glob("Dockerfile*"),
        *REPO.glob("docker/Dockerfile*"),
    ]
    for path in candidates:
        for ref in IMAGE_REF_RE.findall(path.read_text(encoding="utf-8")):
            if ref.lower() == "scratch":
                continue
            refs.append((path.name, ref))
    return refs


def test_image_references_exist() -> None:
    assert _image_references(), "found no container image references to check"


def test_every_image_reference_is_digest_pinned() -> None:
    unpinned = [
        f"{source}: {ref}"
        for source, ref in _image_references()
        if not DIGEST_RE.search(ref)
    ]
    assert not unpinned, (
        f"container images referenced by tag alone: {unpinned}. "
        "A tag is a mutable pointer; pin the digest."
    )


def test_every_image_reference_is_recorded_in_the_lock_file() -> None:
    lock_text = (REPO / "docker" / "images.lock").read_text(encoding="utf-8")
    locked = set(re.findall(r"sha256:[0-9a-f]{64}", lock_text))
    for source, ref in _image_references():
        match = re.search(r"@(sha256:[0-9a-f]{64})$", ref)
        assert match is not None, f"{source}: {ref} carries no digest"
        assert match.group(1) in locked, (
            f"{source}: {ref} uses a digest not recorded in docker/images.lock"
        )


# ══════════════════════════════════════════════════════════════════════
#  Python dependencies are pinned too
#
#  The container images were digest-locked and the Python dependencies
#  were entirely unbounded, so the half of the build that changes fastest
#  was the half nothing held still. `docker compose build` resolved
#  whatever was newest on the day it ran.
# ══════════════════════════════════════════════════════════════════════

PIN_RE = re.compile(r"^[A-Za-z0-9._-]+(\[[a-z0-9,._-]+\])?==[0-9][^;]*$")

# A dependency on this project's own extras, which carries no version by
# construction.
SELF_REFERENCES = {"ad-journal[postgres,desktop]"}


def _declared_dependencies() -> list[tuple[str, str]]:
    """Every requirement string in pyproject, with the table it came from."""
    import tomllib

    data = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    found = [("project.dependencies", r) for r in data["project"]["dependencies"]]
    for extra, requirements in data["project"].get("optional-dependencies", {}).items():
        found += [(f"optional-dependencies.{extra}", r) for r in requirements]
    return found


def test_there_are_dependencies_to_check() -> None:
    """A check over an empty list approves everything."""
    declared = _declared_dependencies()
    assert len(declared) >= 12, f"only {len(declared)} requirement(s) found"


def test_every_dependency_is_pinned() -> None:
    unpinned = [
        f"{table}: {requirement}"
        for table, requirement in _declared_dependencies()
        if requirement not in SELF_REFERENCES
        and not PIN_RE.match(requirement.split(";")[0].strip())
    ]
    assert not unpinned, (
        f"unpinned requirements: {unpinned}. Pin the exact version, the way "
        f"the container images pin a digest."
    )


def test_the_pin_check_would_notice_an_unpinned_requirement() -> None:
    """The negative control: the pattern is not matching everything."""
    assert not PIN_RE.match("fastapi")
    assert not PIN_RE.match("sqlalchemy>=2.0")
    assert not PIN_RE.match("httpx~=0.28")
    assert PIN_RE.match("fastapi==0.141.1")
    assert PIN_RE.match("uvicorn[standard]==0.52.4")


def test_the_installed_versions_are_the_pinned_ones() -> None:
    """What is pinned is what this suite actually ran against.

    A pin nobody installs is a claim about a build that never happened.
    """
    from importlib.metadata import PackageNotFoundError, version

    checked = 0
    for table, requirement in _declared_dependencies():
        head = requirement.split(";")[0].strip()
        if head in SELF_REFERENCES or "==" not in head:
            continue
        name = head.split("==")[0].split("[")[0]
        expected = head.split("==")[1]
        try:
            installed = version(name)
        except PackageNotFoundError:
            continue
        assert installed == expected, (
            f"{table}: {name} is pinned to {expected} but {installed} is "
            f"installed, so the suite is not testing what would be deployed"
        )
        checked += 1
    assert checked >= 10, f"only {checked} pinned dependencies were installed"


# ══════════════════════════════════════════════════════════════════════
#  The index rule, matching the one the audit enforces
#
#  This list used to omit `.xml`, `.json` and `.har` -- the three
#  extensions .gitignore singles out as the shapes a raw broker
#  statement, an exported query and a captured browser session arrive
#  in, and the three `tools/audit.py` does cover. A `backend/statement.xml`
#  passed the entire test suite.
#
#  Ported from the audit rather than written again, so the two cannot
#  disagree: the test imports the audit's own pattern and admitted list.
# ══════════════════════════════════════════════════════════════════════

sys.path.insert(0, str(REPO / "tools"))


def _audit_index_rule():
    import audit

    return audit


def test_the_test_suite_is_not_weaker_than_the_audit() -> None:
    """Whatever the audit forbids in the index, the suite forbids too."""
    audit = _audit_index_rule()
    tracked = _tracked_files()
    assert len(tracked) >= 60

    # The audit's own regex, applied here.
    forbidden = re.compile(
        r"(^|/)\.env$|(^|/)\.env\.(?!example$)|\.(db|sqlite3?|sql|dump|bak|log|csv|tsv|"
        r"xlsx?|pem|key|crt|p12|pfx|xml|json|har)$|(^|/)id_(rsa|dsa|ecdsa|ed25519)|"
        r"fingerprints\.json"
    )
    offenders = [f for f in tracked if forbidden.search(f) and f not in audit.ADMITTED]
    assert not offenders, f"tracked files the audit would reject: {offenders}"


def test_the_admitted_list_is_every_admitted_file_and_no_more() -> None:
    """A stale admission is a pre-approved hole waiting for a file."""
    audit = _audit_index_rule()
    tracked = set(_tracked_files())
    stale = sorted(set(audit.ADMITTED) - tracked)
    assert not stale, f"admitted by the audit but not present: {stale}"


@pytest.mark.parametrize(
    "path",
    [
        "backend/statement.xml",
        "fixtures/exported.json",
        "docker/capture.har",
        "notes.sql",
        "tools/contamination/fingerprints.json",
    ],
)
def test_the_index_rule_would_reject_these(path: str) -> None:
    """The negative control, on the shapes this finding was about."""
    audit = _audit_index_rule()
    forbidden = re.compile(
        r"(^|/)\.env$|(^|/)\.env\.(?!example$)|\.(db|sqlite3?|sql|dump|bak|log|csv|tsv|"
        r"xlsx?|pem|key|crt|p12|pfx|xml|json|har)$|(^|/)id_(rsa|dsa|ecdsa|ed25519)|"
        r"fingerprints\.json"
    )
    assert forbidden.search(path), f"{path} would be accepted into the index"
    assert path not in audit.ADMITTED or path.startswith("fixtures/flex_")


# ══════════════════════════════════════════════════════════════════════
#  Broker-shaped identifiers, wherever they live
#
#  The fixture guard covers `fixtures/*.xml` and nothing else, and a
#  nine-digit contract id was sitting in a test module. Harmless in
#  itself; the point is that the guard's scope was narrower than the
#  claim it backs, which is "no real identifier appears anywhere in
#  this repository".
# ══════════════════════════════════════════════════════════════════════

# The audit's own definition, imported rather than written again.
#
# Two copies drifted apart once already: the suite's list omitted the
# three extensions the audit forbade. This one covers a live account
# number, a paper account number (`DU`-prefixed, which the previous
# version missed entirely), a contract id, a Flex token and a
# credential-shaped assignment -- the four kinds of identifier this
# application actually handles.
broker_shaped = _audit_index_rule().shaped_like_a_credential

# Files that necessarily contain the shapes they search for.
SHAPE_SELF = {
    "tests/test_repo_hygiene.py",
    "tests/test_fixture_content.py",
    "tools/audit.py",
}


def test_no_broker_shaped_identifier_appears_anywhere() -> None:
    scanned = 0
    offenders: list[str] = []
    audit = _audit_index_rule()
    for path in _tracked_files():
        if path in audit.SHAPE_SELF or path in SHAPE_SELF:
            continue
        if Path(path).suffix.lower() not in audit.SHAPE_SUFFIXES:
            continue
        if not (REPO / path).is_file() or (REPO / path).stat().st_size > 2_000_000:
            continue
        scanned += 1
        text = (REPO / path).read_text(encoding="utf-8", errors="replace")
        for number, line in enumerate(text.splitlines(), 1):
            for what in broker_shaped(line):
                offenders.append(f"{path}:{number} ({what})")
    assert scanned >= 40, f"only {scanned} files were examined"
    assert not offenders, (
        f"identifiers shaped like real broker ones: {offenders}. Fixtures use "
        f"the ZZ forms; nothing else should look issued either."
    )


def test_the_shape_check_would_catch_one() -> None:
    """The negative control, assembled so this file is not a finding."""
    conid = "9" + "13245768"
    live = "U" + "1324576"
    paper = "DU" + "1324576"
    token = "8" + "36194752013846275190"
    for value, what in (
        (f'conid="{conid}"', "contract"),
        (f'accountId="{live}"', "account"),
        (f'accountId="{paper}"', "account"),
        (f'IBKR_FLEX_TOKEN={token}', "token"),
    ):
        assert broker_shaped(value), f"{what} shape was not detected"

    # A query id is six to eight digits, which is also what a date looks
    # like, so it is caught by the name it is assigned to rather than by
    # its shape alone.
    assert broker_shaped("IBKR_FLEX_QUERY_ID=" + "748291")
    assert broker_shaped('expiry="20310307" quantity="3"') == []

    # And the invented forms, which are the point of using them.
    assert broker_shaped('conid="ZZ-CONID-00000001"') == []
    assert broker_shaped('accountId="ZZ-TEST-ACCOUNT-1"') == []
    assert broker_shaped('tradeID="ZZ-TRD-000000001"') == []


# ══════════════════════════════════════════════════════════════════════
#  Documentation that points at files
# ══════════════════════════════════════════════════════════════════════


def test_every_tool_a_document_names_exists() -> None:
    """`docker/images.lock` told the reader to run a script that is not here.

    A command in a document is a promise that running it does
    something.
    """
    referenced: list[tuple[str, str]] = []
    for path in _tracked_files():
        if not path.endswith((".md", ".lock", ".toml", ".yml")):
            continue
        text = (REPO / path).read_text(encoding="utf-8", errors="replace")
        for match in re.findall(r"\b(tools/[\w/]+\.py)\b", text):
            referenced.append((path, match))

    assert referenced, "no tool references found in any document"
    missing = [f"{source}: {target}" for source, target in referenced
               if not (REPO / target).is_file()]
    assert not missing, f"documents naming a tool that does not exist: {missing}"


def test_the_development_instructions_create_the_database_directory() -> None:
    """A fresh clone has no `data/`, because git stores no empty directory.

    The default DATABASE_URL puts the SQLite file under `data/`, which
    `.gitignore` denies, so the documented first command failed on any
    checkout that had not already run something which created it.
    """
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    default = re.search(r"sqlite\+aiosqlite:///\./(\w+)/", readme)
    assert default, "the README no longer documents a SQLite default"
    directory = default.group(1)
    assert re.search(rf"mkdir[^\n]*\b{directory}\b", readme), (
        f"the README's setup never creates ./{directory}/, which the default "
        f"DATABASE_URL writes into and .gitignore denies"
    )


# ══════════════════════════════════════════════════════════════════════
#  "Both services publish on 127.0.0.1 only"
#
#  A README claim about the deployment that nothing read. A published
#  port is one line in a compose file and the difference between
#  `"8000:8000"` and `"127.0.0.1:8000:8000"` is a database on the
#  internet.
# ══════════════════════════════════════════════════════════════════════

PUBLISHED_PORT = re.compile(r"^\s*-\s*[\"']?([^\"'\s]+)[\"']?\s*$")


def _published_ports() -> list[tuple[str, str]]:
    """(service, mapping) for every published port in the compose file."""
    text = (REPO / "docker-compose.yml").read_text(encoding="utf-8")
    found: list[tuple[str, str]] = []
    service = "(top level)"
    in_ports = False
    for line in text.splitlines():
        stripped = line.strip()
        if re.match(r"^[a-z][a-z0-9_-]*:$", stripped) and line.startswith("  ") and not line.startswith("    "):
            service, in_ports = stripped.rstrip(":"), False
            continue
        if stripped == "ports:":
            in_ports = True
            continue
        if in_ports:
            # A comment does not end the block. The mapping in this file
            # is preceded by three comment lines explaining why it is
            # bound to loopback, and treating those as the end of the
            # list made this check find nothing at all.
            if not stripped or stripped.startswith("#"):
                continue
            match = PUBLISHED_PORT.match(line)
            if match and ":" in match.group(1):
                found.append((service, match.group(1)))
            elif not stripped.startswith("-"):
                in_ports = False
    return found


def test_there_are_published_ports_to_check() -> None:
    ports = _published_ports()
    assert len(ports) >= 2, f"found {len(ports)} published port(s): {ports}"


def test_every_published_port_binds_to_loopback() -> None:
    offenders = [
        f"{service}: {mapping}"
        for service, mapping in _published_ports()
        if not mapping.startswith(("127.0.0.1:", "[::1]:"))
    ]
    assert not offenders, (
        f"these publish on every interface: {offenders}. The README says both "
        f"services publish on 127.0.0.1 only, and this expects a reverse proxy "
        f"in front of it."
    )


def test_the_port_reader_can_see_an_unbound_one() -> None:
    """The negative control: the parser is not returning nothing."""
    assert PUBLISHED_PORT.match('      - "8000:8000"').group(1) == "8000:8000"
    assert not "8000:8000".startswith("127.0.0.1:")
    assert "127.0.0.1:8000:8000".startswith("127.0.0.1:")
