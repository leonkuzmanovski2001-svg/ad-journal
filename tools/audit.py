"""Pre-publication audit.

Run before pushing anything anywhere. Every check prints how much it
examined as well as what it found, because a check that inspects nothing
reports nothing wrong -- which has happened enough times during this
build to be worth designing against.

    python tools/audit.py

Exit status is non-zero if any check fails.
"""

from __future__ import annotations

import ast
import re
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

PASS = "  ok   "
FAIL = "  FAIL "

failures: list[str] = []


def report(ok: bool, title: str, detail: str) -> None:
    print(f"{PASS if ok else FAIL}{title}: {detail}")
    if not ok:
        failures.append(title)


def cannot_check(title: str, why: str) -> None:
    """A check that could not run is a failed check.

    This function exists because the first version of this file treated
    an unrunnable check as a note: printed, then discarded before the
    exit status was computed. The contamination guard could be entirely
    absent and the tool would still print "all checks passed" and exit
    zero -- a green wall over a check that never ran, in the tool built
    to catch exactly that class of mistake.

    There is no state in which this program reports success without
    having done the work.
    """
    print(f"{FAIL}{title}: DID NOT RUN -- {why}")
    failures.append(f"{title} (did not run)")


class AuditCannotRun(RuntimeError):
    """A check could not be performed. Reported as a failure, never a note."""


# Six checks read the tracked file list. When `git ls-files` failed --
# a ZIP download, a detached copy, a tree whose `.git` was not
# initialised -- this function returned an empty list and every one of
# them passed over zero files, including the contamination guard. The
# tool printed "all checks passed" and exited zero on a directory it had
# not examined at all.
#
# So: a non-zero return is an error, and a suspiciously short list is an
# error. This repository is around a hundred files; anything under this
# floor means the listing is not the repository.
MIN_TRACKED_FILES = 60

_tracked_cache: list[Path] | None = None


def tracked() -> list[Path]:
    global _tracked_cache
    if _tracked_cache is not None:
        return _tracked_cache

    result = subprocess.run(
        ["git", "-C", str(REPO), "ls-files"], capture_output=True, text=True
    )
    if result.returncode != 0:
        raise AuditCannotRun(
            f"`git ls-files` failed in {REPO} (exit {result.returncode}). "
            f"Every check that reads the tracked tree would otherwise run "
            f"over zero files and pass."
        )

    files = [REPO / line for line in result.stdout.splitlines() if line]
    if len(files) < MIN_TRACKED_FILES:
        raise AuditCannotRun(
            f"`git ls-files` returned {len(files)} path(s), fewer than the "
            f"{MIN_TRACKED_FILES} this repository is known to contain. The "
            f"listing is not this repository, so nothing below would be "
            f"proving anything."
        )

    _tracked_cache = files
    return files


def floor(count: int, minimum: int, what: str) -> None:
    """Refuse a check that examined less than it should have.

    Every check in this file calls this before reporting. A check that
    inspects nothing reports nothing wrong, which is indistinguishable
    from a clean result right up until it matters.
    """
    if count < minimum:
        raise AuditCannotRun(
            f"only {count} {what} were examined, fewer than the {minimum} "
            f"expected. The check did not run over this repository."
        )


TEXT_SUFFIXES = {
    ".py", ".js", ".jsx", ".ts", ".tsx", ".json", ".toml", ".yml", ".yaml",
    ".md", ".xml", ".html", ".css", ".ini", ".lock", ".example", ".mako", "",
}


def text_files() -> list[Path]:
    return [
        p
        for p in tracked()
        if p.suffix.lower() in TEXT_SUFFIXES and p.is_file() and p.stat().st_size < 2_000_000
    ]


def read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


# ══════════════════════════════════════════════════════════════════════
#  1. Contamination
# ══════════════════════════════════════════════════════════════════════


def check_contamination() -> None:
    sys.path.insert(0, str(REPO / "tools" / "contamination"))
    import scan

    try:
        data = scan.load()
    except RuntimeError as problem:
        cannot_check("contamination", str(problem))
        return

    if data is None:
        cannot_check(
            "contamination",
            "no fingerprint file. Generate one with "
            "`python tools/contamination/fingerprint.py <source-mock>`. "
            "Until then this repository is NOT being checked for contaminated "
            "content, and this tool will not report success.",
        )
        return

    scanned = scan.tracked_files()
    floor(len(scanned), MIN_TRACKED_FILES, "files")
    floor(len(data["entries"]), 20, "fingerprints")

    matches = scan.scan_repository(data)
    detail = f"{len(data['entries'])} fingerprints over {len(scanned)} files"
    if matches:
        for m in matches:
            print(f"        {m.path}:{m.line} [{m.group}] {m.kind}")
    report(not matches, "contamination", detail)


# ══════════════════════════════════════════════════════════════════════
#  2. Local paths and personal detail
# ══════════════════════════════════════════════════════════════════════

PATH_SHAPED = [
    (re.compile(r"[A-Za-z]:\\\\?Users\\\\?", re.I), "a Windows user path"),
    (re.compile(r"/home/[a-z0-9_.-]+/", re.I), "a POSIX home path"),
    (re.compile(r"/Users/[a-z0-9_.-]+/", re.I), "a macOS home path"),
    (re.compile(r"\bC:[\\/]", re.I), "a drive-rooted path"),
]

# Paths that are legitimately mentioned: a Windows system directory in a
# container-free test harness, and the like.
ALLOWED_PATH_CONTEXT = re.compile(r"C:\\\\?Windows", re.I)


# This file necessarily contains the patterns it searches for.
SELF = {"tools/audit.py"}


def check_local_paths() -> None:
    hits: list[str] = []
    for path in text_files():
        if path.relative_to(REPO).as_posix() in SELF:
            continue
        for number, line in enumerate(read(path).splitlines(), 1):
            # The allowed span is blanked, not the line. Exempting the
            # whole line meant one mention of a Windows system directory
            # suppressed every other path pattern on it, which is a hole
            # anyone could widen by putting two things on one line.
            line = ALLOWED_PATH_CONTEXT.sub(lambda m: " " * len(m.group(0)), line)
            for pattern, what in PATH_SHAPED:
                if pattern.search(line):
                    hits.append(f"{path.relative_to(REPO).as_posix()}:{number} ({what})")
    for hit in hits:
        print(f"        {hit}")
    floor(len(text_files()), 40, "text files")
    report(not hits, "local paths", f"{len(text_files())} files scanned")


# ══════════════════════════════════════════════════════════════════════
#  3. No exception text can reach a response or a row
# ══════════════════════════════════════════════════════════════════════

LEAKY = [
    (re.compile(r"\bstr\(\s*(exc|e|err|error)\s*\)"), "str(exception)"),
    (re.compile(r"\brepr\(\s*(exc|e|err|error)\s*\)"), "repr(exception)"),
    (re.compile(r"detail\s*=\s*str\("), "detail=str(...)"),
    (re.compile(r"message\s*=\s*str\("), "message=str(...)"),
    (re.compile(r"\{\s*(exc|e|err|error)\s*\}"), "an exception in an f-string"),
]


def _code_only(source: str) -> list[tuple[int, str]]:
    """Source with string literals and comments removed.

    Every one of these modules explains in prose why exception text must
    not be persisted, and a detector that reads its own documentation as
    a violation is a detector nobody keeps.
    """
    import io
    import tokenize

    # Blank the span each string or comment occupies rather than
    # dropping the token. Rebuilding a line by joining tokens with
    # spaces turns `str(exc)` into `str ( exc )`, which no pattern
    # looking for a call will match -- a detector that quietly stops
    # detecting.
    lines = source.splitlines()
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(source).readline))
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return list(enumerate(lines, 1))

    for token in tokens:
        if token.type not in (tokenize.STRING, tokenize.COMMENT):
            continue
        (start_row, start_col), (end_row, end_col) = token.start, token.end
        for row in range(start_row, end_row + 1):
            index = row - 1
            if index >= len(lines):
                continue
            line = lines[index]
            begin = start_col if row == start_row else 0
            finish = end_col if row == end_row else len(line)
            lines[index] = line[:begin] + " " * (finish - begin) + line[finish:]

    return list(enumerate(lines, 1))


def check_exception_leaks() -> None:
    backend = [p for p in tracked() if p.suffix == ".py" and "backend" in p.parts]
    hits: list[str] = []
    for path in backend:
        for number, line in _code_only(read(path)):
            for pattern, what in LEAKY:
                if pattern.search(line):
                    hits.append(f"{path.relative_to(REPO).as_posix()}:{number} ({what})")
    for hit in hits:
        print(f"        {hit}")
    floor(len(backend), 25, "backend modules")
    report(not hits, "exception text", f"{len(backend)} backend modules scanned")


# The tables that touch the broker or the driver, and every column they
# are allowed to have. Pinned rather than pattern-matched: the previous
# version of this check looked for names ending in
# error/exception/traceback/detail, so `broker_message`, `raw_response`,
# `reason`, `stderr` and `note` all passed a check whose stated claim
# was that no column can hold a broker or driver message.
#
# Adding a column to one of these tables now means editing this list,
# which is the point.
BROKER_TABLE_COLUMNS = {
    "sync_runs": {
        "id", "started_at", "finished_at", "status", "error_code",
        "http_status", "attempts", "executions_seen", "executions_new",
        "intents_sealed",
        # An integer number of seconds; see ad_journal.flex.clock.
        "statement_clock_offset_seconds",
        "statement_cached",
        "statement_not_ready_polls",
        "requested_at",
        "resumed_from_run_id",
        "statement_sections",
        "statement_other_sections",
        "skipped_unreadable",
        "skipped_duplicate_expiration",
        "skipped_eae_not_expiration",
        "trades_opened_by_expiration",
        "trades_opened_by_closing_fill",
        "closes_before_window",
        "skipped_unsupported_asset",
        "statement_wait_seconds",
        "requested_new_york_minute",
        "statement_fields_missing",
        "statement_digest",
        "ingested_from_kept",
        "kept_from_run_id",
        # Dates, the statement's own fromDate and toDate.
        "statement_from_date",
        "statement_to_date",
    },
}

# And a denylist across every other table, for names that could hold
# free text written by something that is not the user.
MESSAGE_SHAPED = re.compile(
    r"(^|_)(message|msg|error|exception|traceback|stacktrace|stderr|stdout|"
    r"response|payload|body|raw)($|_)",
    re.I,
)


def check_no_message_columns() -> None:
    """The structural half: no column can hold a broker or driver message."""
    from ad_journal.db.models import Base

    tables = Base.metadata.tables
    floor(len(tables), 8, "tables")

    suspicious = []
    for name, columns in BROKER_TABLE_COLUMNS.items():
        table = tables.get(name)
        if table is None:
            raise AuditCannotRun(
                f"the {name} table is not in the model metadata, so the "
                f"columns this check pins cannot be examined"
            )
        unexpected = sorted({c.name for c in table.columns} - columns)
        suspicious += [f"{name}.{column} (not on the pinned list)" for column in unexpected]

    for table in tables.values():
        if table.name in BROKER_TABLE_COLUMNS:
            continue
        for column in table.columns:
            if MESSAGE_SHAPED.search(column.name) and "code" not in column.name:
                suspicious.append(f"{table.name}.{column.name}")

    report(
        not suspicious,
        "message columns",
        f"{sum(len(t.columns) for t in tables.values())} columns checked, "
        f"{len(BROKER_TABLE_COLUMNS)} table(s) pinned"
        + (f"; suspicious: {suspicious}" if suspicious else ""),
    )


# ══════════════════════════════════════════════════════════════════════
#  4. Every route's auth status
# ══════════════════════════════════════════════════════════════════════


def check_routes() -> None:
    sys.path.insert(0, str(REPO / "backend"))
    sys.path.insert(0, str(REPO / "tests"))
    from conftest import make_settings

    from ad_journal.api.guard import (
        PUBLIC_ROUTES,
        _pairs,
        auditable_routes,
        route_is_guarded,
        stale_public_entries,
        unguarded_routes,
    )
    from ad_journal.main import create_app

    # With a static root that exists, so the catch-all is registered and
    # appears in the table below. Built against `./does-not-exist`, this
    # tool enumerated an application that is not the one that ships, and
    # the route it most needed to show -- the unauthenticated one -- was
    # the one route it never printed. Raised by an audit twice.
    import tempfile

    with tempfile.TemporaryDirectory() as bundle:
        (Path(bundle) / "index.html").write_text("<!doctype html>", encoding="utf-8")
        app = create_app(make_settings(static_root=bundle))
        routes = auditable_routes(app)
        floor(len(routes), 30, "routes")

        if getattr(app.state, "static_route", None) is None:
            raise AuditCannotRun(
                "the static catch-all was not registered, so this table is "
                "not describing the application that ships"
            )

        print()
        print("        route                                 auth")
        print("        " + "-" * 52)
        printed = 0
        for route in sorted(routes, key=lambda r: (r.path, sorted(r.methods or ["*"])[0])):
            for method, path in _pairs(route):
                if route is app.state.static_route:
                    status = "static, contained"
                elif route_is_guarded(route):
                    status = "session"
                elif (method, path) in PUBLIC_ROUTES:
                    status = "PUBLIC (listed)"
                else:
                    status = "PUBLIC (UNLISTED)"
                print(f"        {method:<7}{path:<32} {status}")
                printed += 1
        print()

        floor(printed, 30, "route lines printed")
        report(len(routes) >= 30, "route count", f"{len(routes)} routes enumerated")
        report(
            any(r is app.state.static_route for r in routes),
            "static route enumerated",
            "the catch-all is in the table",
        )
        report(not unguarded_routes(app), "unguarded routes", str(unguarded_routes(app) or "none"))
        report(not stale_public_entries(app), "stale exemptions", str(stale_public_entries(app) or "none"))
        report(
            len(PUBLIC_ROUTES) == 2,
            "opt-out list",
            f"{len(PUBLIC_ROUTES)} entries: {sorted(PUBLIC_ROUTES)}",
        )


# ══════════════════════════════════════════════════════════════════════
#  5. Secrets, seeds, and the index
# ══════════════════════════════════════════════════════════════════════


def check_no_seed_data() -> None:
    migrations = list((REPO / "backend" / "alembic" / "versions").glob("*.py"))
    floor(len(migrations), 1, "migrations")
    hits = [
        m.name
        for m in migrations
        if any(n in read(m) for n in ("bulk_insert", "INSERT INTO", ".insert("))
    ]
    report(
        not hits and bool(migrations),
        "no seed data",
        f"{len(migrations)} migration(s)" + (f"; offenders: {hits}" if hits else ""),
    )


# Anything whose name says it holds a credential. Derived from the file
# rather than listed here: a hand-maintained list of six names is a list
# that a seventh variable is added without.
SECRET_SHAPED_NAME = re.compile(
    r"(^|_)(SECRET|TOKEN|PASSWORD|PASS|KEY|HASH|CREDENTIAL)($|_)"
)

# Variables that carry a value in the example on purpose. Each one is a
# deliberate exception and has to be written down to be one.
EXAMPLE_MAY_CARRY_A_VALUE: set[str] = set()


def check_env_example_blank() -> None:
    path = REPO / ".env.example"
    if not path.is_file():
        # `read` swallows the error and returns an empty string, which
        # reads as "every variable is blank" -- a missing file passing a
        # check about the contents of that file.
        raise AuditCannotRun(f"{path.name} does not exist, so nothing was examined")

    text = path.read_text(encoding="utf-8")
    assignments = re.findall(r"^([A-Z][A-Z0-9_]*)=(.*)$", text, re.M)
    floor(len(assignments), 10, "variables in .env.example")

    credentials = [
        (name, value) for name, value in assignments if SECRET_SHAPED_NAME.search(name)
    ]
    floor(len(credentials), 5, "credential-shaped variables")

    filled = [
        name
        for name, value in credentials
        if value.strip() and name not in EXAMPLE_MAY_CARRY_A_VALUE
    ]
    report(
        not filled,
        "example secrets blank",
        f"{len(credentials)} credential-shaped of {len(assignments)} variables"
        + (f"; filled: {filled}" if filled else ""),
    )


def check_images_pinned() -> None:
    refs = []
    for path in tracked():
        if path.name.startswith("Dockerfile") or path.name.startswith("docker-compose"):
            refs += re.findall(r"^\s*(?:image:\s*|FROM\s+)(\S+)", read(path), re.M)
    refs = [r for r in refs if r.lower() != "scratch"]
    floor(len(refs), 2, "image references")
    unpinned = [r for r in refs if not re.search(r"@sha256:[0-9a-f]{64}$", r)]
    report(bool(refs) and not unpinned, "images digest-pinned",
           f"{len(refs)} reference(s)" + (f"; unpinned: {unpinned}" if unpinned else ""))


# Everything the repository is supposed to contain, at the top level.
# An extension-based rule cannot see a Postgres cluster: two thousand
# files, no suffixes, and every one of them passed a check that was
# looking for `.db` and `.sql`. Naming what belongs catches what a
# denylist does not.
EXPECTED_TOP_LEVEL = {
    "backend", "frontend", "tests", "tools", "fixtures", "docker",
    "pyproject.toml", "alembic.ini", "docker-compose.yml", "Dockerfile",
    "README.md", ".gitignore", ".gitattributes", ".env.example", "LICENSE",
    "requirements.lock", "requirements.constraints.txt", "requirements.desktop.lock", ".github",
}


def check_only_expected_paths_are_tracked() -> None:
    tops = {p.relative_to(REPO).parts[0] for p in tracked()}
    floor(len(tops), 8, "top-level entries")
    unexpected = sorted(tops - EXPECTED_TOP_LEVEL)
    report(
        not unexpected,
        "tracked tree shape",
        f"{len(tops)} top-level entries"
        + (f"; unexpected: {unexpected}" if unexpected else ""),
    )


# The one directory of bulk assets, and its own ceiling. Excluded from
# the count below so that forty vendored font files do not eat the
# headroom of a tripwire meant to catch a staged dependency tree.
BULK_ASSET_PREFIX = "frontend/public/fonts/"
MAX_BULK_ASSETS = 64


def check_tracked_file_count_is_sane() -> None:
    """A blunt tripwire.

    This repository is a few dozen source files. A count in the
    thousands means a dependency tree, a build directory or a database
    cluster has been staged, whatever its filenames look like.
    """
    paths = [p.relative_to(REPO).as_posix() for p in tracked()]
    bulk = [p for p in paths if p.startswith(BULK_ASSET_PREFIX)]
    rest = len(paths) - len(bulk)
    report(
        MIN_TRACKED_FILES <= rest < 200 and len(bulk) <= MAX_BULK_ASSETS,
        "tracked file count",
        f"{rest} files plus {len(bulk)} vendored asset(s)",
    )


# Files admitted deliberately, each reviewed. Everything else matching
# the pattern below is a finding.
ADMITTED = {
    "fixtures/flex_send_request_success.xml",
    "fixtures/flex_statement_not_ready.xml",
    "fixtures/flex_auth_rejected.xml",
    "fixtures/flex_trades_basic.xml",
    "fixtures/flex_trades_expiration.xml",
    "fixtures/flex_trades_amended.xml",
    "frontend/package.json",
    "frontend/package-lock.json",
}


# One definition, imported by tests/test_repo_hygiene.py so the suite
# cannot be weaker than the audit. `pdf`, `ofx`, `qfx` and `npmrc` are
# here because a broker statement is a PDF as often as it is XML, an
# accounting export is OFX, and an npm auth token lives in a .npmrc.
FORBIDDEN_IN_INDEX = re.compile(
    r"(^|/)\.env$|(^|/)\.env\.(?!example$)|\.(db|sqlite3?|sql|dump|bak|log|csv|tsv|"
    r"xlsx?|pem|key|crt|p12|pfx|xml|json|har|pdf|ofx|qfx|qif)$|"
    r"(^|/)\.?npmrc$|(^|/)id_(rsa|dsa|ecdsa|ed25519)|fingerprints\.json"
)


def check_index_clean() -> None:
    # `xml`, `json` and `har` are on this list because they are the
    # shapes a raw broker statement, an exported query and a captured
    # browser session arrive in -- and because an extension list that
    # does not name them is an extension list with a hole where the
    # actual risk is.
    forbidden = FORBIDDEN_IN_INDEX
    files = [p.relative_to(REPO).as_posix() for p in tracked()]
    floor(len(files), MIN_TRACKED_FILES, "tracked files")
    hits = [f for f in files if forbidden.search(f) and f not in ADMITTED]
    report(not hits, "index clean", f"{len(files)} tracked files" + (f"; offenders: {hits}" if hits else ""))


def check_history_clean() -> None:
    result = subprocess.run(
        ["git", "-C", str(REPO), "log", "--all", "--pretty=format:", "--name-only",
         "--diff-filter=A"],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise AuditCannotRun(
            f"`git log` failed in {REPO} (exit {result.returncode}); no history "
            f"was examined."
        )
    forbidden = re.compile(
        r"(^|/)\.env$|\.(db|sqlite3?|sql|dump|log|csv|xlsx?|pem|key|har|pdf|ofx|qfx)$|"
        r"(^|/)\.?npmrc$|fingerprints\.json"
    )
    paths = {line for line in result.stdout.splitlines() if line.strip()}
    floor(len(paths), MIN_TRACKED_FILES, "paths ever added")
    hits = sorted(p for p in paths if forbidden.search(p) and p not in ADMITTED)
    report(not hits, "history clean", f"{len(paths)} paths ever added"
           + (f"; offenders: {hits}" if hits else ""))


# ══════════════════════════════════════════════════════════════════════
#  6. Credential and identifier shapes
# ══════════════════════════════════════════════════════════════════════
#
#  The suite has had a shape check since the last round; this tool had
#  none at all, so a Flex token pasted into a file would have been
#  caught only by whichever of the two someone happened to run. The
#  shapes are the ones this application actually handles: a live account
#  number, a paper account number, a Flex token, a Flex query id.

IDENTIFIER_TOKEN = re.compile(r"[A-Za-z0-9_.-]+")

CREDENTIAL_SHAPES = [
    (re.compile(r"D?U\d{7}$"), "a broker account number"),
    (re.compile(r"\d{9}$"), "a contract id"),
    (re.compile(r"\d{16,40}$"), "a Flex token"),
]

# A digits-only value against a name that says what it is. Six digits
# on their own are a date or a count; six digits assigned to something
# called a query id are a query id.
# No leading word boundary: the name is usually the tail of a longer one
# (`IBKR_FLEX_QUERY_ID`) and an underscore is a word character, so a
# leading boundary never matched there. The trailing one stays, so
# `tokenizer` is not read as `token`.
CREDENTIAL_ASSIGNMENT = re.compile(
    r"(?i)(token|secret|query_?id|queryid|api_?key|password|passwd|pwd|credential)"
    r"\b\W{0,4}([A-Za-z0-9+/=_-]{6,})"
)

# Values that are obviously placeholders, and the files that must
# contain these shapes to search for them.
PLACEHOLDER = re.compile(r"(?i)ZZ|example|placeholder|xxx|your[-_]|<[^>]+>|\.\.\.")
SHAPE_SELF = {"tools/audit.py", "tests/test_repo_hygiene.py", "tests/test_fixture_content.py"}
# `.woff2` is here because the vendored fonts are the one directory
# carved out of the file-count tripwire, and a directory that three
# guards all step around is the obvious place to hide something. A
# binary is scanned as bytes and finds nothing in practice, which is
# the point: it is scanned.
SHAPE_SUFFIXES = {
    ".py", ".js", ".jsx", ".ts", ".tsx", ".json", ".toml", ".yml", ".yaml",
    ".md", ".xml", ".html", ".css", ".ini", ".example", ".lock", ".mako",
    ".woff2", ".txt", "",
}


def shaped_like_a_credential(line: str) -> list[str]:
    """What in this line looks like something real."""
    found: list[str] = []
    for token in IDENTIFIER_TOKEN.findall(line):
        # A placeholder, or a value with almost no distinct characters:
        # `0000000000000001` is the shape of a token and is nobody's.
        if PLACEHOLDER.search(token) or len(set(token)) <= 2:
            continue
        for shape, what in CREDENTIAL_SHAPES:
            if shape.fullmatch(token):
                found.append(what)
    for name, value in CREDENTIAL_ASSIGNMENT.findall(line):
        if PLACEHOLDER.search(value) or len(set(value)) <= 2:
            continue
        if value.isdigit() and len(value) >= 6:
            found.append(f"a digits-only value against {name.lower()!r}")
        elif (
            len(value) >= 20
            # Opaque, not merely long. A passphrase of dictionary words
            # is long and is not a credential shape; a generated token
            # mixes letters and digits. Without this, every test that
            # names a readable password was a finding.
            and any(c.isdigit() for c in value)
            and any(c.isalpha() for c in value)
        ):
            found.append(f"a long opaque value against {name.lower()!r}")
    return found


def check_credential_shapes() -> None:
    """No tracked file carries something shaped like a real credential."""
    scanned = 0
    hits: list[str] = []
    for path in tracked():
        relative = path.relative_to(REPO).as_posix()
        if relative in SHAPE_SELF or path.suffix.lower() not in SHAPE_SUFFIXES:
            continue
        if not path.is_file() or path.stat().st_size > 2_000_000:
            continue
        scanned += 1
        for number, line in enumerate(read(path).splitlines(), 1):
            for what in shaped_like_a_credential(line):
                # The finding, never the value.
                hits.append(f"{relative}:{number} ({what})")

    floor(scanned, 40, "files")
    for hit in hits:
        print(f"        {hit}")
    report(not hits, "credential shapes", f"{scanned} files scanned")


# ══════════════════════════════════════════════════════════════════════
#  7. Commit metadata
# ══════════════════════════════════════════════════════════════════════

# Commit metadata is the one part of a repository that cannot be fixed
# after publication without rewriting every hash, and an address in an
# author field is the first thing a scraper takes. GitHub's noreply
# domain is not deliverable, so it is the address to publish.
ALLOWED_EMAIL_DOMAINS = ("users.noreply.github.com",)

# UTC, like everything else in this application. A committer's offset
# says which part of the world they were in at that hour, on every
# commit, for as long as the repository exists.
ALLOWED_OFFSET = "+0000"


def check_commit_metadata() -> None:
    """No personal address and no local offset, on any commit."""
    result = subprocess.run(
        ["git", "-C", str(REPO), "log", "--all",
         "--pretty=format:%H%x1f%ae%x1f%ce%x1f%ad%x1f%cd", "--date=format:%z"],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise AuditCannotRun(
            f"`git log` failed in {REPO} (exit {result.returncode}); no commit "
            f"metadata was examined."
        )

    rows = [line for line in result.stdout.splitlines() if line.strip()]
    floor(len(rows), 1, "commits")

    offenders: list[str] = []
    for row in rows:
        commit, author_email, committer_email, author_offset, committer_offset = (
            row.split("\x1f")
        )
        short = commit[:8]
        for label, address in (("author", author_email), ("committer", committer_email)):
            if not address.endswith(ALLOWED_EMAIL_DOMAINS):
                # The address itself is not printed. Reporting the
                # finding must not be the thing that publishes it.
                offenders.append(f"{short}: {label} address is not a noreply address")
        for label, offset in (("author", author_offset), ("committer", committer_offset)):
            if offset != ALLOWED_OFFSET:
                offenders.append(f"{short}: {label} timestamp carries offset {offset}")

    for offender in offenders:
        print(f"        {offender}")
    report(not offenders, "commit metadata", f"{len(rows)} commit(s) examined")


# ══════════════════════════════════════════════════════════════════════
#  8. Dates in the window the application has been used for real
# ══════════════════════════════════════════════════════════════════════
#
#  A date is the most personal thing a trading journal's documentation
#  can carry without meaning to: "the statement of 13 October", "the
#  fills of the 17th" say when someone traded. A hand scrub took them
#  out once, and the next edit that explained a fix by its date would
#  have put one back. So any date from the month this repository began
#  up to today, in any tracked file, is a finding unless it is listed
#  below as deliberate -- an illustration, or a test date chosen for a
#  property of the calendar. A date written without a year is read in
#  every year of the window, so "6 October" is caught as surely as
#  "2026-10-06".
#
#  The window starts at the repository's first month, not at the first
#  real sync, because naming that day here would publish it.

REAL_WINDOW_START = date(2026, 9, 1)

_FULL_MONTHS = (
    "january", "february", "march", "april", "may", "june", "july",
    "august", "september", "october", "november", "december",
)
_SHORT_MONTHS = {
    "Jan": 1, "Feb": 2, "Mar": 3, "Apr": 4, "Jun": 6, "Jul": 7, "Aug": 8,
    "Sep": 9, "Sept": 9, "Oct": 10, "Nov": 11, "Dec": 12,
}
MONTH_NUMBER = {name: index for index, name in enumerate(_FULL_MONTHS, 1)}
MONTH_NUMBER.update({name.lower(): number for name, number in _SHORT_MONTHS.items()})
# Full names in any case, because a test name spells "30_november";
# abbreviations only capitalised, because "may" and "mar" are words.
_MONTH = "(?:(?i:" + "|".join(_FULL_MONTHS) + ")|" + "|".join(sorted(_SHORT_MONTHS, key=len, reverse=True)) + ")"

DATE_SHAPES = [
    # 2026-10-06, and 20261006 as Flex writes it.
    ("ymd", re.compile(r"(?<![\d.])(20\d\d)-?(0[1-9]|1[0-2])-?(0[1-9]|[12]\d|3[01])(?!\d)")),
    # date(2026, 10, 6) and datetime(2026, 10, 6, ...).
    ("ymd", re.compile(r"\bdate(?:time)?\(\s*(20\d\d)\s*,\s*(\d{1,2})\s*,\s*(\d{1,2})\b")),
    # 6 October, 6 Oct 2026, 30_november.
    ("dmy", re.compile(rf"(?<![\d.:])(\d{{1,2}})(?:st|nd|rd|th)?[ _]({_MONTH})(?![A-Za-z])(?:,?[ _](20\d\d))?")),
    # October 6, Oct 6, 2026.
    ("mdy", re.compile(rf"(?<![A-Za-z])({_MONTH})[ _](\d{{1,2}})(?:st|nd|rd|th)?(?![\d:])(?:,?[ _](20\d\d))?")),
]

# Deliberate dates, per file. `YYYY-MM-DD` for a date written with its
# year, `--MM-DD` for one written without. Each entry must still be
# found, or it is reported as stale: an allowance outliving the date it
# was for is a hole waiting for a real one.
DATE_ALLOWLIST: dict[str, set[str]] = {
    # Illustrations of how a range reads and where a boundary falls.
    "README.md": {"--10-06", "--09-30", "--10-01", "2026-09-15"},
    "backend/ad_journal/services/ranges.py": {"--10-06", "--09-29", "--10-05"},
    "frontend/src/components/RangeSelector.jsx": {"--10-06"},
    "frontend/src/format.js": {"--10-06"},
    # A calendar fact: the month that begins on a Sunday.
    "frontend/src/components/Panels.jsx": {"2026-11-01"},
    # Test dates chosen for the calendar's shape: a month that begins on
    # a Thursday, a week across two months, a Saturday, a Sunday.
    "tests/test_calendar.py": {
        "2026-09-01", "2026-09-28", "2026-09-30", "2026-10-01", "2026-10-02",
        "2026-10-04", "2026-10-05", "2026-10-06", "2026-10-07", "2026-10-08",
        "2026-10-11", "2026-10-12", "2026-10-13", "2026-10-14", "2026-10-15",
        "2026-10-16", "2026-10-17", "2026-10-19", "2026-10-22", "2026-10-26",
        "2026-10-30", "2026-10-31", "2026-11-01",
        "--09-28", "--09-30", "--10-05", "--10-07", "--10-08",
    },
    # Each preset's period around a chosen day, and the boundaries
    # either side of local midnight.
    "tests/test_ranges.py": {
        "2026-09-01", "2026-09-28", "2026-09-30", "2026-10-01", "2026-10-04",
        "2026-10-05", "2026-10-06", "2026-10-11", "2026-10-31", "2026-11-20",
        "2026-12-01", "2026-12-31", "2028-01-01",
        "--09-28", "--09-30", "--10-01", "--10-04", "--10-06",
    },
    "tests/test_journal_days.py": {"2026-10-06", "2026-10-07", "2026-10-08"},
}

# Holds the allowlist, so it is the one file that names these dates.
DATE_SELF = {"tools/audit.py"}
DATE_SKIP_SUFFIXES = {".lock", ".woff2"}
DATE_SKIP_FILES = {"frontend/package-lock.json"}


def dates_from(line: str, today: date) -> list[tuple[str, bool]]:
    """Each date in this line from the window's start on, as an allowlist
    key, and whether it has been reached: a date still to come cannot
    have been traded on, but a deliberate one is listed before it
    arrives, so the audit does not start failing on the day it does."""
    found: list[tuple[str, bool]] = []
    for kind, shape in DATE_SHAPES:
        for groups in shape.findall(line):
            if kind == "ymd":
                year, month, day = int(groups[0]), int(groups[1]), int(groups[2])
            elif kind == "dmy":
                day, month = int(groups[0]), MONTH_NUMBER[groups[1].lower()]
                year = int(groups[2]) if groups[2] else None
            else:
                month, day = MONTH_NUMBER[groups[0].lower()], int(groups[1])
                year = int(groups[2]) if groups[2] else None
            candidates = []
            for candidate in ([year] if year else range(REAL_WINDOW_START.year, today.year + 1)):
                try:
                    when = date(candidate, month, day)
                except ValueError:
                    continue
                if when >= REAL_WINDOW_START:
                    candidates.append(when)
            if candidates:
                key = candidates[0].isoformat() if year else f"--{month:02d}-{day:02d}"
                found.append((key, any(when <= today for when in candidates)))
    return found


def check_dates_in_real_window() -> None:
    """No tracked file names a day the application may have been used on."""
    today = datetime.now(UTC).date()
    scanned = 0
    hits: list[str] = []
    used: set[tuple[str, str]] = set()
    for path in tracked():
        relative = path.relative_to(REPO).as_posix()
        if (
            relative in DATE_SELF
            or relative in DATE_SKIP_FILES
            or path.suffix.lower() in DATE_SKIP_SUFFIXES
            or not path.is_file()
            or path.stat().st_size > 2_000_000
        ):
            continue
        scanned += 1
        allowed = DATE_ALLOWLIST.get(relative, set())
        for number, line in enumerate(read(path).splitlines(), 1):
            for key, reached in dates_from(line, today):
                if key in allowed:
                    used.add((relative, key))
                elif reached:
                    hits.append(f"{relative}:{number} (a date in the window)")

    floor(scanned, 40, "files")
    stale = sorted(
        f"{relative}: {key}"
        for relative, keys in DATE_ALLOWLIST.items()
        for key in keys
        if (relative, key) not in used
    )
    for hit in hits:
        print(f"        {hit}")
    for entry in stale:
        print(f"        stale allowance {entry}")
    report(
        not hits and not stale,
        "dates in the real window",
        f"{scanned} files scanned, window {REAL_WINDOW_START.isoformat()} to today",
    )


CHECKS: list[tuple[str, Callable[[], None]]] = [
    ("contamination", check_contamination),
    ("local paths", check_local_paths),
    ("exception text", check_exception_leaks),
    ("message columns", check_no_message_columns),
    ("no seed data", check_no_seed_data),
    ("example secrets blank", check_env_example_blank),
    ("images digest-pinned", check_images_pinned),
    ("index clean", check_index_clean),
    ("tracked tree shape", check_only_expected_paths_are_tracked),
    ("tracked file count", check_tracked_file_count_is_sane),
    ("history clean", check_history_clean),
    ("credential shapes", check_credential_shapes),
    ("commit metadata", check_commit_metadata),
    ("dates in the real window", check_dates_in_real_window),
    ("routes", check_routes),
]


def main() -> int:
    print("ad-journal pre-publication audit")
    print("=" * 60)

    # Every check runs behind this. A check that raises has not passed,
    # and a check that could not run has not passed either -- both land
    # in `failures` and both make the exit status non-zero. Nothing here
    # can print a green line without having examined something.
    for title, check in CHECKS:
        try:
            check()
        except AuditCannotRun as problem:
            cannot_check(title, str(problem))
        except Exception as problem:  # noqa: BLE001 -- a crashed check is a failed check
            cannot_check(title, f"{type(problem).__name__}: {problem}")

    print("=" * 60)
    if failures:
        print(f"FAILED: {', '.join(failures)}")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
