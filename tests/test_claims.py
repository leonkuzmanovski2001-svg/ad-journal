"""Every claim names the test that enforces it, and that test observes behaviour.

Three audits of this repository found the same shape: a guarantee stated
in prose, defended by one line of code, with no test holding that line
in place. This module is the rule that came out of it, executed.

    Every claim in a README, a docstring or a comment must name the test
    that enforces it. If no test enforces it, either write one or delete
    the claim.

    A defence needs at least one test that reaches it by the DEFAULT
    path, not only the configured one.

    A test may not satisfy a claim by asserting on source text, a syntax
    tree, or a name. It must construct the condition the claim is about
    and observe behaviour.

    A test input standing in for user data carries hostile characters by
    default. See tests/hostile.py.

    When you change a configuration defence, verify the change moves
    behaviour in the direction you intended by observing output, not by
    reading the setting back.

The third clause is the third audit's, and this module is where it was
found being broken: a registered claim that the sync secret is compared
in constant time was satisfied by a test asserting that
`secrets.compare_digest` appeared in the function's syntax tree. The
auditor called it, discarded the result, compared with `!=`, and the
suite exited zero. Registered claim, three named tests, sixty-eight of
sixty-eight mutants killed, claim not held.

The same audit found this module's own assertions held by nothing: five
mutations of it survived, including both "a check that examines nothing
approves everything" floors and the registry parity check. So every
assertion here is a pure function over constructed input, and each one
has a test that feeds it something it must object to. A checker nobody
checks is the same shape, one level up.

What the classifier below can and cannot see
--------------------------------------------

It answers one question: does this claim name at least one test that
runs the program rather than reading it? Applied to the registry as it
stood before the third audit, the answer was yes for all thirteen --
only one claim named a structural test at all.

The rule is stronger than that, and the stronger half cannot be
mechanised: a test has to construct the condition *the claim is about*.
Read that way, five of the thirteen failed.

  - "No exception text reaches a response or a database row", whose
    bullet also claimed parameters are stripped from anything logged.
    Both named tests built their own handler, so the half about where
    the filter is installed was held by nothing -- and it was false.
  - "Request bodies are capped ... both the declared length and the
    bytes actually received": every named test sent a Content-Length.
  - "The sync secret is compared in constant time": held by a syntax
    tree.
  - "A content security policy ... narrow enough to match what the
    interface actually needs": both named tests read the header string
    back, and the policy blocked the interface's own fonts.
  - "Sign-in is rate limited globally": named tests showed a 429 and a
    cleared counter, and never presented the correct password after the
    limit -- which is the only sequence that tells a rate limit from a
    lockout.

Each of those five is now either held by a behavioural test or reworded
to claim what is actually held. The list stays here because it is the
shape to look for, and because a reader deserves to know which half of
the rule the code enforces and which half is still a person reading.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent


# ══════════════════════════════════════════════════════════════════════
#  The registry
#
#  Keyed by the bold lead of each README security bullet, which is the
#  claim in the form a reader meets it.
# ══════════════════════════════════════════════════════════════════════

CLAIMS: dict[str, tuple[str, ...]] = {
    "The Flex token is sent in the request body": (
        "tests/test_flex_client.py::test_the_token_is_never_in_a_url_on_either_leg",
        "tests/test_flex_client.py::test_the_token_is_in_the_body_and_never_in_the_url",
        "tests/test_flex_client.py::test_the_request_is_a_post",
    ),
    "No exception text reaches a response, a log line or a database row.": (
        "tests/test_auth_guard.py::test_an_unexpected_error_returns_no_exception_text",
        "tests/test_api.py::test_a_failed_sync_records_a_code_and_no_message",
        "tests/test_redaction_on_both_dialects.py::test_a_real_database_error_is_redacted_in_handler_output",
        "tests/test_log_redaction.py::test_uvicorns_handler_does_not_write_bound_parameters",
        "tests/test_log_redaction.py::test_the_filter_survives_logging_being_configured_afterwards",
    ),
    "Interactive API documentation is off unless `APP_ENV=development`.": (
        "tests/test_auth_guard.py::test_docs_are_absent_in_production",
        "tests/test_auth_guard.py::test_docs_stay_absent_when_secrets_are_missing",
        "tests/test_auth_guard.py::test_startup_refuses_if_documentation_is_mounted_while_disabled",
    ),
    "Request bodies are capped": (
        "tests/test_hardening.py::test_an_oversized_login_body_is_refused_before_parsing",
        "tests/test_hardening.py::test_a_chunked_body_with_no_declared_length_is_refused",
        "tests/test_hardening.py::test_an_ordinary_body_still_works",
    ),
    "Configuration fails closed.": (
        "tests/test_config_fail_closed.py::test_create_app_validates_what_it_is_handed",
        "tests/test_config_fail_closed.py::test_the_factory_refuses_every_configuration_validate_refuses",
        "tests/test_config_fail_closed.py::test_a_valid_configuration_starts",
    ),
    "Every route requires a session by default.": (
        "tests/test_auth_guard.py::test_no_route_is_unintentionally_unauthenticated",
        "tests/test_auth_guard.py::test_an_unguarded_router_stops_the_application_from_starting",
        "tests/test_auth_guard.py::test_a_route_with_no_methods_is_seen_and_reported",
        "tests/test_auth_guard.py::test_an_impostor_at_a_documentation_path_is_reported",
    ),
    "Static serving does real-path containment": (
        "tests/test_static_containment.py::test_the_three_specified_encodings_return_404",
        "tests/test_static_containment.py::test_a_directory_junction_out_of_the_root_is_contained",
        "tests/test_auth_guard.py::test_a_second_route_at_the_catch_all_path_is_not_waved_through",
    ),
    "List endpoints reject an out-of-range limit": (
        "tests/test_api.py::test_a_limit_above_the_cap_is_refused_not_clamped",
        "tests/test_api.py::test_a_non_positive_limit_is_refused",
    ),
    "Broker XML is parsed by `defusedxml`": (
        "tests/test_xml_safety.py::test_a_declared_entity_makes_the_statement_malformed",
        "tests/test_xml_safety.py::test_the_standard_parser_accepts_a_declared_entity",
        "tests/test_flex_client.py::test_an_endless_response_is_refused_at_the_ceiling",
    ),
    "The sync endpoint needs a second credential, and refuses when it has none.": (
        "tests/test_sync_secret.py::test_an_unconfigured_sync_secret_refuses_rather_than_opens",
        "tests/test_sync_secret.py::test_an_unconfigured_secret_refuses_even_when_a_header_is_sent",
        "tests/test_sync_secret.py::test_a_non_ascii_header_is_refused_not_a_server_error",
        "tests/test_api.py::test_sync_needs_its_own_secret_on_top_of_a_session",
    ),
    "A signed-in session cannot be revoked before it expires.": (
        "tests/test_session_tokens.py::test_a_token_issued_before_signing_out_still_verifies",
        "tests/test_session_tokens.py::test_changing_the_secret_invalidates_every_session",
    ),
    "A content security policy is sent with every response": (
        "tests/test_hardening.py::test_the_policy_names_every_directive_we_expect",
        "tests/test_hardening.py::test_each_directive_is_exactly_what_it_should_be",
        "tests/test_hardening.py::test_no_directive_is_a_wildcard",
        "tests/test_csp_enforcement.py::test_the_built_page_has_no_inline_script",
        "tests/test_csp_enforcement.py::test_the_built_page_has_no_inline_event_handler",
        "tests/test_csp_enforcement.py::test_every_resource_the_page_references_is_same_origin",
        "tests/test_frontend_assets.py::test_no_frontend_source_fetches_from_another_origin",
    ),
    "Sign-in is rate limited without locking its owner out.": (
        "tests/test_login_limits.py::test_the_owner_can_sign_in_after_the_limit_is_reached",
        "tests/test_login_limits.py::test_the_owner_gets_in_under_sustained_attack",
        "tests/test_login_limits.py::test_wrong_passwords_are_refused_once_the_limit_is_reached",
        "tests/test_login_limits.py::test_the_route_feeds_the_limiter",
        "tests/test_login_limits.py::test_verification_does_not_block_the_event_loop",
    ),
    "Every Python dependency is pinned, including the transitive ones.": (
        "tests/test_dependency_lock.py::test_the_lock_covers_the_transitive_tree_not_only_the_direct_names",
        "tests/test_dependency_lock.py::test_every_direct_dependency_appears_in_the_lock_at_the_same_version",
        "tests/test_dependency_lock.py::test_the_installed_versions_match_the_lock",
    ),
}

# Verification-table rows that deliberately claim no verification, or
# whose verification is weaker than behaviour. Each is an admission, and
# an admission needs no test -- but it has to be listed here, so that
# quietly upgrading one to "executed" fails this module.
UNVERIFIED_ROWS = {
    # Not a defence that went untested -- a statement of what the
    # mutation score covers and what it does not. A reader seeing "155
    # mutants, no survivors" should not infer the whole application is
    # held to that standard, which is the tautology's inference one
    # level out.
    "What the mutation score does not speak to",
    "Hardlink redirection inside the static root",
    "Flex Web Service over the real network",
    "Static containment against a POSIX symlink",
    "Constant-time comparison of the sync secret",
    "The container image build",
    "Content security policy enforced by a browser",
    # The interface half of the time range. Checked by hand, once; no
    # browser runs in this suite.
    "The range selector, its empty states and the calendar in a browser",
    # The drawing half of the P&L calendar: contrast as rendered, the
    # narrow-layout fallback, the click-through. Its arithmetic and the
    # contrast of the palette are tested; the page itself is not.
    "The P&L calendar in a browser",
    "Following the range, opening the trades, the trade list by day, and the journal's day, in a browser",
    "The desktop window",
    "The hash-pinned install the image performs",
}

# Minimums, named here rather than written into each assertion so that
# the floors themselves can be fed constructed input and shown to fire.
MIN_SECURITY_BULLETS = 10
MIN_VERIFICATION_ROWS = 8
MIN_TEST_REFERENCES = 20


# ══════════════════════════════════════════════════════════════════════
#  Every assertion in this module, as a function over its input
# ══════════════════════════════════════════════════════════════════════


class TooFewToMeanAnything(AssertionError):
    """A check that examined less than it should have."""


def require_at_least(count: int, minimum: int, what: str) -> None:
    if count < minimum:
        raise TooFewToMeanAnything(
            f"found {count} {what}, fewer than the {minimum} expected; this "
            f"check would be passing over nothing"
        )


def parity_problems(stated: set[str], registered: set[str]) -> list[str]:
    """What the README and the registry disagree about, in both directions."""
    problems = []
    for claim in sorted(stated - registered):
        problems.append(f"claimed with no test named: {claim!r}")
    for claim in sorted(registered - stated):
        problems.append(f"named here but no longer claimed: {claim!r}")
    return problems


def claim_problems(claim: str, references: tuple[str, ...]) -> list[str]:
    """Everything wrong with one registry entry."""
    if not references:
        return [f"{claim!r} names no test at all"]

    unresolved = [
        f"{reference} ({why})" for reference in references if (why := resolve(reference))
    ]
    if unresolved:
        return unresolved

    if not [r for r in references if not is_structural(r)]:
        return [
            f"{claim!r} is satisfied only by tests that read source text, a "
            f"syntax tree or a name. A claim has to be held up by something "
            f"that constructs the condition and observes what happens."
        ]
    return []


def verification_problems(rows: list[tuple[str, str]], admitted: set[str]) -> list[str]:
    """Each row either names a test or says plainly that it is not verified."""
    problems = []
    for area, status in rows:
        named = bool(TEST_REFERENCE.search(status))
        if area in admitted:
            if named and not re.search(r"(?i)\bnot\b|\bonly\b", status):
                problems.append(f"{area!r} is listed as unverified but claims a test")
        elif not named:
            problems.append(
                f"{area!r} claims verification and names no test. The word "
                f"'executed' is not a test."
            )
    return problems


# ══════════════════════════════════════════════════════════════════════
#  Resolving a reference, and deciding what kind of test it is
# ══════════════════════════════════════════════════════════════════════

# Any mention of a test module anywhere, with or without a test name.
# Not keyed on the words "Enforced by": an audit found six references in
# three other spellings, plus every reference in a file at the
# repository root, that this module had never resolved.
# A reference with or without the `tests/` prefix.
#
# It required the prefix, and `tests/dialects.py` claimed enforcement by
# a bare `test_dialect_coverage.py` -- a module that did not exist, in
# the tree or in git. The pattern never looked at it, so the claim stood
# while a planted single-dialect test passed and the mutant that
# collapses the parametrisation survived.
#
# A bare name is resolved under `tests/`, which is where every test
# module in this repository lives.
#
# Enforced by tests/test_claims.py::test_a_bare_module_name_is_resolved_too.
TEST_REFERENCE = re.compile(r"\b(tests/[\w/]+\.py|test_\w+\.py)(?:::(\w+))?")

SEARCHED_DIRECTORIES = ["backend", "tests", "tools", "frontend", "fixtures", "docker"]
SEARCHED_SUFFIXES = {
    ".py", ".js", ".jsx", ".md", ".yml", ".yaml", ".toml", ".lock",
    ".example", ".css", ".html",
}
SEARCHED_ROOT_FILES = [
    "README.md", "Dockerfile", ".env.example", "pyproject.toml",
    "docker-compose.yml", "requirements.lock",
]

# Names that mean a test is reading the program rather than running it.
# Reading the program's text is structural whether it is done through
# `inspect` or through the filesystem. The first version of this list
# named only the syntax-tree route, so a test that opened a file and
# looked for a string read as behavioural -- which is how a claim about
# the content security policy came to be held up by five tests that
# between them never loaded a page.
STRUCTURAL_MARKERS = {
    # the syntax tree
    "ast", "inspect", "getsource", "getsourcelines", "getsourcefile",
    # a name rather than a behaviour
    "__name__", "__module__", "__qualname__", "__file__",
    # the filesystem
    "read_text", "read_bytes", "open", "rglob", "iterdir", "glob",
    "Path", "readlines",
}


def _module_ast(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _defined(path: Path) -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    return {
        node.name: node
        for node in _module_ast(path).body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }


def resolve(reference: str) -> str | None:
    """None if the reference points at something that exists. A reason if not."""
    match = TEST_REFERENCE.fullmatch(reference)
    if not match:
        return "not a test reference"
    relative, name = match.group(1), match.group(2)
    if not relative.startswith("tests/"):
        relative = f"tests/{relative}"
    path = REPO / relative
    if not path.is_file():
        return f"no such file: {relative}"
    if name and name not in _defined(path):
        return f"{relative} defines no {name}"
    return None


def _names_used(node: ast.AST) -> set[str]:
    used: set[str] = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Name):
            used.add(child.id)
        elif isinstance(child, ast.Attribute):
            used.add(child.attr)
    return used


def is_structural(reference: str) -> bool:
    """True when a test reads the program's text rather than running it.

    One level of helper is followed: the test that made this necessary
    does its work in a module-level function, so looking only at the
    test body would have called it behavioural.
    """
    match = TEST_REFERENCE.fullmatch(reference)
    if not match or not match.group(2):
        return False
    relative = match.group(1)
    if not relative.startswith("tests/"):
        relative = f"tests/{relative}"
    path = REPO / relative
    if not path.is_file():
        return False
    defined = _defined(path)
    node = defined.get(match.group(2))
    if node is None:
        return False

    used = _names_used(node)
    for name in list(used):
        helper = defined.get(name)
        if helper is not None:
            used |= _names_used(helper)
    return bool(used & STRUCTURAL_MARKERS)


# ══════════════════════════════════════════════════════════════════════
#  Reading the README
# ══════════════════════════════════════════════════════════════════════

BULLET = re.compile(r"^- \*\*(.+?)\*\*", re.M | re.S)


def parse_security_bullets(readme: str) -> list[str]:
    match = re.search(r"^## Security notes\n(.*?)^## ", readme, re.M | re.S)
    if not match:
        return []
    return [" ".join(b.split()) for b in BULLET.findall(match.group(1))]


def parse_verification_rows(readme: str) -> list[tuple[str, str]]:
    match = re.search(r"^## Verification\b.*?\n(.*?)(^## |\Z)", readme, re.M | re.S)
    if not match:
        return []
    rows = []
    for line in match.group(1).splitlines():
        if not line.startswith("|") or set(line) <= set("| -"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) == 2 and cells[0] != "Area":
            rows.append((cells[0], cells[1]))
    return rows


def _readme() -> str:
    return (REPO / "README.md").read_text(encoding="utf-8")


def _all_test_references() -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    paths = [REPO / name for name in SEARCHED_ROOT_FILES]
    for directory in SEARCHED_DIRECTORIES:
        paths += [
            path
            for path in (REPO / directory).rglob("*")
            if path.is_file()
            and path.suffix in SEARCHED_SUFFIXES
            and not {"__pycache__", "node_modules", "dist"} & set(path.parts)
        ]
    for path in paths:
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        relative = path.relative_to(REPO).as_posix()
        if relative == "tests/test_claims.py":
            continue  # necessarily contains references of every shape
        for module, name in TEST_REFERENCE.findall(text):
            found.append((relative, f"{module}::{name}" if name else module))
    return found


# ══════════════════════════════════════════════════════════════════════
#  The checks
# ══════════════════════════════════════════════════════════════════════


def test_the_readme_states_security_claims() -> None:
    require_at_least(
        len(parse_security_bullets(_readme())), MIN_SECURITY_BULLETS, "security claims"
    )


def test_every_security_claim_is_in_the_registry() -> None:
    problems = parity_problems(set(parse_security_bullets(_readme())), set(CLAIMS))
    assert not problems, problems


@pytest.mark.parametrize("claim", sorted(CLAIMS), ids=lambda c: c[:44])
def test_every_claim_is_held_up_by_a_test_that_observes_behaviour(claim: str) -> None:
    problems = claim_problems(claim, CLAIMS[claim])
    assert not problems, f"{claim!r}: {problems}"


def test_there_are_references_to_check() -> None:
    require_at_least(
        len(_all_test_references()), MIN_TEST_REFERENCES, "test references"
    )


def test_every_test_reference_anywhere_resolves() -> None:
    problems = [
        f"{source}: {reference} -- {why}"
        for source, reference in _all_test_references()
        if (why := resolve(reference))
    ]
    assert not problems, (
        "these name a test or a module that does not exist:\n" + "\n".join(problems)
    )


def test_references_are_found_outside_the_source_directories() -> None:
    """Root files were never searched, and several carry references."""
    roots = {source for source, _ in _all_test_references() if "/" not in source}
    assert roots, "no references found in any file at the repository root"


def test_the_verification_table_has_rows() -> None:
    require_at_least(
        len(parse_verification_rows(_readme())), MIN_VERIFICATION_ROWS, "table rows"
    )


def test_every_verification_row_names_a_test_or_admits_it_has_none() -> None:
    problems = verification_problems(parse_verification_rows(_readme()), UNVERIFIED_ROWS)
    assert not problems, problems


def test_the_unverified_list_matches_the_table() -> None:
    areas = {area for area, _ in parse_verification_rows(_readme())}
    stale = UNVERIFIED_ROWS - areas
    assert not stale, f"listed as unverified but not in the table: {sorted(stale)}"


# ══════════════════════════════════════════════════════════════════════
#  ...and every check above, fed something it must object to
# ══════════════════════════════════════════════════════════════════════


def test_the_floor_fires_on_a_short_count() -> None:
    with pytest.raises(TooFewToMeanAnything):
        require_at_least(0, 1, "things")
    with pytest.raises(TooFewToMeanAnything):
        require_at_least(MIN_SECURITY_BULLETS - 1, MIN_SECURITY_BULLETS, "claims")
    require_at_least(MIN_SECURITY_BULLETS, MIN_SECURITY_BULLETS, "claims")


def test_the_bullet_parser_reports_nothing_without_the_section() -> None:
    assert parse_security_bullets("# A readme\n\nNo security notes here.\n") == []


def test_the_bullet_parser_finds_what_is_there() -> None:
    readme = "## Security notes\n\n- **A claim.** Detail.\n- **Another.** More.\n\n## Next\n"
    assert parse_security_bullets(readme) == ["A claim.", "Another."]


def test_the_row_parser_reports_nothing_without_the_section() -> None:
    assert parse_verification_rows("# A readme\n") == []


def test_parity_reports_a_claim_with_no_entry() -> None:
    problems = parity_problems({"A", "B"}, {"A"})
    assert len(problems) == 1 and "B" in problems[0]


def test_parity_reports_an_entry_with_no_claim() -> None:
    problems = parity_problems({"A"}, {"A", "stale"})
    assert len(problems) == 1 and "stale" in problems[0]


def test_parity_is_quiet_when_they_agree() -> None:
    assert parity_problems({"A", "B"}, {"B", "A"}) == []


def test_a_claim_with_no_tests_is_a_problem() -> None:
    assert claim_problems("A claim", ()) == ["'A claim' names no test at all"]


def test_a_claim_naming_a_missing_test_is_a_problem() -> None:
    problems = claim_problems("A claim", ("tests/test_claims.py::test_not_here",))
    assert problems and "defines no" in problems[0]


def test_a_claim_held_only_by_a_structural_test_is_a_problem() -> None:
    """The third audit's finding, as a test.

    A test asserting that `secrets.compare_digest` appears in a syntax
    tree is satisfied by calling it and discarding the result.
    """
    problems = claim_problems(
        "A claim",
        ("tests/test_sync_secret.py::test_the_comparison_is_constant_time",),
    )
    assert problems and "source text" in problems[0]


def test_a_claim_with_one_behavioural_test_among_structural_ones_is_accepted() -> None:
    assert claim_problems(
        "A claim",
        (
            "tests/test_sync_secret.py::test_the_comparison_is_constant_time",
            "tests/test_sync_secret.py::test_a_missing_header_is_refused",
        ),
    ) == []


def test_the_structural_reader_can_tell_the_two_apart() -> None:
    """The negative control for the classifier itself."""
    assert is_structural(
        "tests/test_sync_secret.py::test_the_comparison_is_constant_time"
    ), "a test built on inspect.getsource was read as behavioural"
    assert not is_structural(
        "tests/test_login_limits.py::test_the_owner_can_sign_in_after_the_limit_is_reached"
    ), "a test that drives the application was read as structural"


def test_the_structural_reader_follows_one_level_of_helper() -> None:
    """The test that made this necessary does its work in a helper."""
    defined = _defined(REPO / "tests" / "test_sync_secret.py")
    body = defined["test_the_comparison_is_constant_time"]
    assert not _names_used(body) & STRUCTURAL_MARKERS, (
        "the marker is in the test body, so this is not proving that helpers "
        "are followed"
    )


def test_a_verification_row_claiming_execution_without_a_test_is_a_problem() -> None:
    problems = verification_problems([("An area", "executed by the test suite")], set())
    assert problems and "names no test" in problems[0]


def test_a_verification_row_naming_a_test_is_accepted() -> None:
    assert verification_problems(
        [("An area", "executed: tests/test_claims.py::test_the_floor_fires_on_a_short_count")],
        set(),
    ) == []


def test_an_admitted_row_that_starts_claiming_a_test_is_a_problem() -> None:
    problems = verification_problems(
        [("An area", "executed by tests/test_claims.py")], {"An area"}
    )
    assert problems and "listed as unverified" in problems[0]


def test_the_reference_pattern_reads_every_spelling() -> None:
    """Six references in three spellings were never resolved."""
    for text, expected in (
        ("Enforced by tests/test_api.py::test_x", ("tests/test_api.py", "test_x")),
        ("see tests/test_api.py for the rest", ("tests/test_api.py", "")),
        ("tests/test_api.py enforces that claim", ("tests/test_api.py", "")),
        ("and ::nothing", None),
    ):
        found = TEST_REFERENCE.findall(text)
        assert (found[0] if found else None) == expected, text


def test_the_resolver_rejects_what_does_not_exist() -> None:
    assert resolve("tests/test_claims.py::test_the_resolver_rejects_what_does_not_exist") is None
    assert resolve("tests/test_claims.py") is None
    assert resolve("tests/test_claims.py::test_no_such_thing") is not None
    assert resolve("tests/test_nothing_at_all.py") is not None
    assert resolve("not a reference") is not None


def test_the_classifier_sees_a_test_that_only_reads_a_file() -> None:
    """The markers themselves, which nothing held.

    Removing the filesystem markers from `STRUCTURAL_MARKERS` passed
    the whole suite, so the classifier could go blind again exactly the
    way it was blind before -- a test that opens a file and looks for a
    string reading as behavioural.
    """
    for reference in (
        "tests/test_frontend_assets.py::test_every_declared_font_file_is_present",
        "tests/test_csp_enforcement.py::test_the_built_page_has_no_inline_script",
        "tests/test_dependency_lock.py::test_the_container_build_installs_from_the_lock_with_hashes",
    ):
        assert resolve(reference) is None, f"{reference} no longer exists"
        assert is_structural(reference), (
            f"{reference} reads files and is being classified as behavioural"
        )


def test_the_marker_set_still_names_the_filesystem() -> None:
    """Pinned, so dropping one is an edit here as well."""
    for marker in ("read_text", "read_bytes", "open", "rglob", "iterdir", "glob"):
        assert marker in STRUCTURAL_MARKERS, f"{marker} is no longer a marker"


def test_the_classifier_still_sees_a_driving_test_as_behavioural() -> None:
    """The control: it is not calling everything structural."""
    assert not is_structural(
        "tests/test_login_limits.py::test_the_owner_can_sign_in_after_the_limit_is_reached"
    )
    assert not is_structural(
        "tests/test_api.py::test_a_limit_above_the_cap_is_refused_not_clamped"
    )


def test_a_bare_module_name_is_resolved_too() -> None:
    """The gap that let a claim stand for a module that never existed.

    `tests/dialects.py` said `test_dialect_coverage.py` enforced its
    guarantee. The pattern required a `tests/` prefix, so the name was
    never looked at -- and the module did not exist in the tree or in
    git. A planted single-dialect test passed under a claim that
    something was checking.
    """
    assert resolve("test_dialect_coverage.py") is None
    assert resolve("tests/test_dialect_coverage.py") is None

    # And a bare name that resolves to nothing is now reported.
    problem = resolve("test_no_such_module_at_all.py")
    assert problem is not None
    assert "no such file" in problem


def test_a_bare_name_with_a_test_that_does_not_exist_is_reported() -> None:
    """The prefix is what was missing, not the rest of the checking."""
    problem = resolve("test_dialect_coverage.py::test_not_defined_anywhere")
    assert problem is not None
    assert "defines no" in problem


def test_the_widened_pattern_still_refuses_a_non_reference() -> None:
    """The control: it has not become a pattern that matches anything."""
    assert resolve("some_module.py") == "not a test reference"
    assert resolve("a sentence about tests") == "not a test reference"
