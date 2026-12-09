"""The stripper, and every check that should be using it.

Two rounds apart, the same defect: a check searched a file for a string
and a comment mentioning that string satisfied it. The second time, a
mutant changed `log_error_verbosity=terse` to `default` and survived a
full run of 190 mutants, because the comment above the setting still
said `terse`.

This module holds the control for the stripper itself and a sweep over
the suite for checks that read a configuration or build file without
one.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from reading import command_arguments, without_comments

REPO = Path(__file__).resolve().parent.parent


# ══════════════════════════════════════════════════════════════════════
#  The stripper reads past comments, and does not mangle what is left
# ══════════════════════════════════════════════════════════════════════


def test_a_python_comment_is_removed(tmp_path) -> None:
    path = tmp_path / "probe.py"
    path.write_text(
        "# hide_parameters=True is set below\nvalue = 1\n", encoding="utf-8"
    )
    stripped = without_comments(path)
    assert "hide_parameters=True" not in stripped
    assert "value = 1" in stripped


def test_a_python_docstring_is_removed(tmp_path) -> None:
    """A docstring explaining a setting satisfies a search just as well."""
    path = tmp_path / "probe.py"
    path.write_text(
        'def f():\n    """Sets literal_binds=True."""\n    return 2\n',
        encoding="utf-8",
    )
    stripped = without_comments(path)
    assert "literal_binds=True" not in stripped
    assert "return 2" in stripped


def test_real_code_survives_intact(tmp_path) -> None:
    """The control that the first version of this failed.

    A stripper that reflows the text answers about a file nobody has:
    joining tokens with spaces turned `f()` into `f ( )` and produced
    five confident false findings.
    """
    path = tmp_path / "probe.py"
    source = "def working_tree_is_clean():  # a comment\n    return run(('x',))\n"
    path.write_text(source, encoding="utf-8")
    stripped = without_comments(path)

    assert "def working_tree_is_clean():" in stripped
    assert "return run(('x',))" in stripped
    assert "a comment" not in stripped
    assert len(stripped) == len(source), "layout changed, so offsets moved"


def test_a_yaml_comment_is_removed(tmp_path) -> None:
    path = tmp_path / "probe.yml"
    path.write_text(
        "services:\n  db:\n    # log_error_verbosity=terse drops DETAIL\n"
        "    command:\n      - postgres\n      - -c\n"
        "      - log_error_verbosity=default\n",
        encoding="utf-8",
    )
    stripped = without_comments(path)
    assert "log_error_verbosity=terse" not in stripped
    assert "log_error_verbosity=default" in stripped


def test_a_hash_inside_a_quoted_value_is_not_a_comment(tmp_path) -> None:
    """A password default or a colour can contain one."""
    path = tmp_path / "probe.yml"
    path.write_text('    colour: "#ff0000"\n', encoding="utf-8")
    assert "#ff0000" in without_comments(path)


def test_the_compose_command_is_read_from_the_command(tmp_path) -> None:
    """End to end, on the exact shape that survived a mutation run."""
    block = (
        "    # log_error_verbosity=terse drops DETAIL, HINT and CONTEXT\n"
        "    command:\n"
        "      - postgres\n"
        "      - -c\n"
        "      - log_error_verbosity=default\n"
        "    ports:\n"
        '      - "5432:5432"\n'
    )
    arguments = command_arguments(block)
    assert "log_error_verbosity=default" in arguments
    assert not any("terse" in argument for argument in arguments), (
        "the comment reached the command list, which is the defect this "
        "module exists for"
    )
    assert "5432:5432" not in " ".join(arguments), "it ran past the command"


# ══════════════════════════════════════════════════════════════════════
#  Every check that reads a configuration or build file uses it
# ══════════════════════════════════════════════════════════════════════
#
# The sweep. A check searching one of these files for a string is one
# comment away from passing on the explanation rather than the thing
# explained -- and the better the comment, the more reliable that is.

CONFIGURATION_FILES = (
    "docker-compose.yml",
    "Dockerfile",
    ".github/workflows/ci.yml",
    "alembic.ini",
    ".env.example",
    "pyproject.toml",
)


def reads_a_configuration_file(source: str) -> bool:
    """Whether this source actually reads one, rather than mentioning it.

    The detector gets the same treatment as everything it detects: a
    module docstring saying "the Dockerfile's CMD" is prose, not a
    read, and the first version of this flagged three modules for it.
    So comments and docstrings are blanked before looking -- which is
    the rule this file exists to enforce, applied to the file itself.
    """
    import io
    import tokenize

    characters = list(source)
    lines = source.splitlines(keepends=True)

    def blank(start, end) -> None:
        begin = sum(len(lines[i]) for i in range(start[0] - 1)) + start[1]
        finish = sum(len(lines[i]) for i in range(end[0] - 1)) + end[1]
        for index in range(begin, min(finish, len(characters))):
            if characters[index] != "\n":
                characters[index] = " "

    try:
        for token in tokenize.generate_tokens(io.StringIO(source).readline):
            if token.type == tokenize.COMMENT:
                blank(token.start, token.end)
        tree = ast.parse(source)
    except (tokenize.TokenError, SyntaxError):  # pragma: no cover
        return False

    for node in ast.walk(tree):
        if not isinstance(
            node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
        ):
            continue
        body = getattr(node, "body", None)
        if not body:
            continue
        first = body[0]
        if (
            isinstance(first, ast.Expr)
            and isinstance(first.value, ast.Constant)
            and isinstance(first.value.value, str)
        ):
            blank(
                (first.lineno, first.col_offset),
                (first.end_lineno, first.end_col_offset),
            )

    return any(name in "".join(characters) for name in CONFIGURATION_FILES)


# Modules that read a configuration file and have been checked. Each
# either strips comments, or is exempt with a reason.
COMMENT_SAFE = {
    "test_desktop.py": "copies alembic.ini into a throwaway app folder; it never reads it",
    "test_database_log.py": "uses reading.command_arguments for the settings",
    "test_dependency_lock.py": "uses dockerfile_run_commands, from round five",
    "test_contamination_scanner.py": (
        "asserts the CI recipe's symbol list is present; the recipe is "
        "Python inside the workflow and a comment naming a symbol would "
        "be a false pass in the safe direction -- it would claim coverage "
        "the recipe already provides, not hide a missing setting"
    ),
    "test_repo_hygiene.py": (
        "asserts files are ABSENT from the tracked tree and the history, "
        "which a comment cannot make true"
    ),
    "test_driver_redaction.py": (
        "asserts the compose file still ships PostgreSQL at all, as a "
        "staleness check on this module's own premise; a comment saying "
        "`postgres` would keep a stale note alive rather than hide a "
        "configuration change"
    ),
    "test_documented_setup.py": (
        "parses ci.yml with yaml.safe_load and pyproject.toml with "
        "tomllib, so comments are gone before it looks; what it reads "
        "out of the README is fenced command blocks, and it drops the "
        "comment lines inside them -- proved by its own control, which "
        "feeds it a commented-out command"
    ),
    "test_claims.py": "reads prose deliberately -- comments are the subject",
    "test_dialect_coverage.py": (
        "names the Dockerfile and the compose file inside a written "
        "reason, which is data rather than a read; it opens neither, "
        "and what it scans is the suite's own test modules"
    ),
    "test_frontend_assets.py": (
        "reads built HTML and CSS for references the browser will follow; "
        "an HTML comment is not followed, and the CSP module checks the "
        "same artefacts for what they contain"
    ),
    "test_hardening.py": "reads served headers and response text, not files",
    "test_audit_tool.py": "feeds the audit constructed input rather than reading config",
    "test_migration_output.py": (
        "copies alembic.ini's logging sections verbatim into a temporary "
        "ini so a real migration can run; it searches for a section header "
        "rather than a value, and a comment cannot supply a section that "
        "configparser then needs"
    ),
}


def test_every_module_reading_configuration_is_accounted_for() -> None:
    """A new check over a config file has to say how it avoids the trap."""
    unaccounted = []
    for path in sorted((REPO / "tests").glob("test_*.py")):
        if path.name == Path(__file__).name:
            continue
        source = path.read_text(encoding="utf-8")
        if reads_a_configuration_file(source) and path.name not in COMMENT_SAFE:
            unaccounted.append(path.name)
    assert not unaccounted, (
        "these read a configuration or build file and nothing says whether "
        f"a comment could satisfy them: {unaccounted}. Use "
        "reading.without_comments, or add an entry to COMMENT_SAFE with a "
        "reason."
    )


def test_every_exemption_names_a_module_that_exists() -> None:
    stale = sorted(
        name for name in COMMENT_SAFE if not (REPO / "tests" / name).is_file()
    )
    assert not stale, f"these are excused and no longer exist: {stale}"


def test_every_exemption_carries_a_reason() -> None:
    for name, reason in COMMENT_SAFE.items():
        assert len(reason.split()) >= 5, f"{name}'s reason is too thin: {reason}"


@pytest.mark.parametrize(
    "target,needle",
    [
        ("docker-compose.yml", "log_error_verbosity=terse"),
        ("docker-compose.yml", "log_min_error_statement=panic"),
        ("Dockerfile", "--require-hashes"),
        ("backend/alembic/env.py", "install_excepthooks"),
        ("backend/ad_journal/db/session.py", "hide_parameters=True"),
        ("backend/ad_journal/db/sanitise.py", "sqlstate = str(raw)"),
    ],
)
def test_the_things_checks_look_for_are_in_code_not_only_comments(
    target: str, needle: str
) -> None:
    """Each of these is asserted somewhere by searching the file.

    If one ever appears only in a comment, the check asserting it has
    become a check on the explanation.
    """
    path = REPO / target
    assert needle in path.read_text(encoding="utf-8"), f"{needle} is gone from {target}"
    assert needle in without_comments(path), (
        f"{needle!r} appears in {target} only inside a comment or a "
        f"docstring, so any check searching for it is satisfied by the "
        f"explanation rather than by the thing explained"
    )


def test_the_sweep_would_notice_a_new_module() -> None:
    """The control: it finds a real read and ignores prose.

    Both halves matter. A detector that flags a docstring reports
    modules reading nothing -- which the first version did, for three
    of them, while sweeping for exactly that mistake.
    """
    reads = "assert 'x' in open('docker-compose.yml').read()\n"
    assert reads_a_configuration_file(reads)

    prose = '"""This module is about the Dockerfile CMD."""\nvalue = 1\n'
    assert not reads_a_configuration_file(prose), (
        "a docstring mentioning a configuration file was read as a check "
        "over one -- the detector is doing the thing it detects"
    )

    comment = "# the Dockerfile --require-hashes flag\nvalue = 1\n"
    assert not reads_a_configuration_file(comment)

    assert not reads_a_configuration_file("assert 1 == 1\n")
