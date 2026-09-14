"""Floors and splits that must not stand down while a mutant is applied.

These were in `tests/test_suite_integrity.py`, which is the module the
mutation tool deselects for every mutant run -- so they stood down at
the one moment they mattered, and the mutant that lowers
`MIN_TEST_REFERENCES` from twenty to one survived a full run because
the test pinning it was not running.

That is the same finding as round five's, in the module where the rule
about it is written down, found by the run rather than by reading. A
check that is meaningless while a mutant is applied belongs there; a
check that must not stand down belongs here.

What lives here:

* the bound pinning, because an assertion against the name of a bound
  moves with the bound and the literal is the only thing that does not;
* the split check itself, which fails if a test that depends on a real
  mutant's anchor is written into the always-running module.

Neither reads `MUTANTS`, applies a mutant, or calls preflight, so
neither depends on an anchor that an applied mutant has removed.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent

FORBIDDEN_IN_HONESTY = {
    "MUTANTS": "reads the real mutant list",
    "preflight": "calls preflight, which asserts every anchor is present",
    "inert_mutants": "reads the real mutant list",
    "apply": "applies a real mutant",
    "occurrences": "counts a real mutant's anchor",
}

def honesty_module_violations() -> list[str]:
    """Tests in the always-running module that depend on a real mutant."""
    import ast

    path = REPO / "tests" / "test_mutation_honesty.py"
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source)

    found: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if not node.name.startswith("test_"):
            continue
        body = ast.get_source_segment(source, node) or ""
        for symbol, why in FORBIDDEN_IN_HONESTY.items():
            if f"tool.{symbol}" in body or f"mutate.{symbol}" in body:
                found.append(f"{node.name} {why} (tool.{symbol})")
    return found

def test_the_always_running_module_touches_no_real_mutant() -> None:
    """The check that replaces a rule I broke twice while writing it."""
    violations = honesty_module_violations()
    assert not violations, (
        "these live in tests/test_mutation_honesty.py, which runs while a "
        "mutant is applied, and depend on a real mutant's anchor -- so "
        "they fail for that reason alone and record a kill nothing "
        "earned:\n"
        + "\n".join(f"  {v}" for v in violations)
        + "\nMove them here, or synthesise a mutant over a temp file."
    )

def test_the_check_would_catch_one(tmp_path) -> None:
    """The control, constructed.

    Without this, the check above could be matching nothing and
    approving anything -- which is the shape of every finding that
    started this.
    """
    import ast

    planted = (
        "def test_something():\n"
        "    tool = _tool()\n"
        "    assert tool.MUTANTS\n"
    )
    tree = ast.parse(planted)
    node = next(
        n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)
    )
    body = ast.get_source_segment(planted, node) or ""
    assert any(f"tool.{s}" in body for s in FORBIDDEN_IN_HONESTY), (
        "the forbidden-symbol list no longer matches a test that reads "
        "MUTANTS, so the check above cannot see one"
    )

PINNED_BOUNDS = {
    "tests/test_claims.py": {
        "MIN_SECURITY_BULLETS": "10",
        "MIN_VERIFICATION_ROWS": "8",
        "MIN_TEST_REFERENCES": "20",
    },
    "tests/test_mutation_honesty.py": {
        "MIN_COLLECTED_TESTS": "800",
    },
    "tests/test_login_limits.py": {
        "ATTEMPT_CAP": "30",
        "MIN_VERIFICATION_MS": "12",
        "MAX_VERIFICATION_MS": "400",
    },
    "tests/test_theme_contrast.py": {
        "AA_NORMAL": "4.5",
    },
    "tests/test_hostile_reaches_the_pattern.py": {
        "MAX_REPR_EXCEPTIONS": "6",
    },
}

def declared_literal(relative: str, name: str) -> str | None:
    """The literal a module-level constant is assigned, as written."""
    import ast

    path = REPO / relative
    if not path.is_file():
        return None
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    for node in tree.body:
        targets = []
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
        for target in targets:
            if isinstance(target, ast.Name) and target.id == name:
                return ast.get_source_segment(source, node.value)
    return None

@pytest.mark.parametrize(
    "relative,name,expected",
    [
        (relative, name, expected)
        for relative, bounds in PINNED_BOUNDS.items()
        for name, expected in bounds.items()
    ],
)
def test_every_named_bound_is_the_number_it_was(
    relative: str, name: str, expected: str
) -> None:
    """Changing a floor is a decision, not a refactor.

    Every one of these is compared against by name somewhere, so
    lowering it lowers the check with it and nothing fails. Pinning the
    literal is what makes the change visible.
    """
    found = declared_literal(relative, name)
    assert found is not None, f"{relative} no longer defines {name}"
    assert found == expected, (
        f"{name} in {relative} is {found}, and was {expected}. It is a "
        f"bound that other assertions compare against by name, so moving "
        f"it moves every one of them. If the change is intended, change "
        f"this line too and say why."
    )

def test_the_pinning_check_reads_real_values() -> None:
    """The control: it is not passing because it reads nothing."""
    assert declared_literal("tests/test_claims.py", "MIN_TEST_REFERENCES") == "20"
    assert declared_literal("tests/test_claims.py", "NOT_A_CONSTANT_HERE") is None


def _tool():
    """The mutation tool, loaded BY PATH.

    Not `import mutate`. `self_referential_modules()` deselects any
    module whose source matches `import mutate`, so importing it the
    ordinary way here would stand this module down -- which is the
    failure the module exists to prevent, written into the module
    itself. It happened on the first attempt.
    """
    import importlib.util
    import sys

    existing = sys.modules.get("_mutate_for_floors")
    if existing is not None:
        return existing
    spec = importlib.util.spec_from_file_location(
        "_mutate_for_floors", REPO / "tools" / "mutate.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["_mutate_for_floors"] = module
    spec.loader.exec_module(module)
    return module


def test_this_module_is_not_one_the_tool_stands_down() -> None:
    """The whole point of the module, asserted.

    Everything here is a floor. A floor in a module the mutation tool
    deselects is a floor that disappears at the only moment it could
    fire -- which is how `bounds-not-pinned` survived a full run of
    179 mutants while a test pinning that exact literal sat in the
    deselected module.
    """
    deselected = _tool().self_referential_modules()
    here = f"tests/{Path(__file__).name}"
    assert here not in deselected, (
        f"{here} is deselected during a mutation run, so every floor in it "
        f"stands down exactly when a mutant is applied. Whatever made it "
        f"self-referential -- probably an `import mutate` at module level "
        f"-- has to go."
    )


def test_the_floors_here_are_the_ones_that_matter() -> None:
    """A floor added to the deselected module by mistake is found here.

    Anything reading a literal bound out of the source belongs in this
    module. This is a reminder with teeth: if the pinning check ends up
    back in the deselected module, this fails.
    """
    deselected = set(_tool().self_referential_modules())
    for relative in deselected:
        source = (REPO / relative).read_text(encoding="utf-8")
        assert "PINNED_BOUNDS" not in source, (
            f"{relative} is stood down during a mutation run and carries the "
            f"bound pinning, which therefore does not run when it matters"
        )


# ══════════════════════════════════════════════════════════════════════
#  No floor anywhere in a module the tool stands down
# ══════════════════════════════════════════════════════════════════════
#
# Three times in one session a check ended up in the deselected module
# and stood down at the moment it mattered. The third was the bound
# pinning, and the rule describing that failure was written in the same
# file it was broken in -- read repeatedly, never seen. A mutation run
# found it.
#
# So it is not a rule to remember any more. Any module carrying a
# floor, a ceiling, a cap or a pinned literal has to be one the tool
# never deselects, and this fails if one is not.

BOUND_NAMES = ("MIN_", "MAX_", "MINIMUM_", "MAXIMUM_", "PINNED_", "FLOOR")
BOUND_SUFFIXES = ("_CAP", "_FLOOR", "_CEILING", "_MINIMUM", "_MAXIMUM")


def module_level_bounds(relative: str) -> list[str]:
    """Names in a module that look like a floor, a ceiling or a cap.

    A bound is a number that decides whether a check is strict enough.
    A canary or a URL is not one, whatever it is called, so this looks
    only at numeric assignments.
    """
    path = REPO / relative
    if not path.is_file():
        return []
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: list[str] = []
    for node in tree.body:
        targets: list[ast.expr] = []
        value: ast.expr | None = None
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets, value = [node.target], node.value
        for target in targets:
            if not isinstance(target, ast.Name):
                continue
            name = target.id
            looks_like_a_bound = name.startswith(BOUND_NAMES) or name.endswith(
                BOUND_SUFFIXES
            )
            if not looks_like_a_bound:
                continue
            if isinstance(value, ast.Constant) and isinstance(
                value.value, (int, float)
            ):
                found.append(name)
            elif isinstance(value, ast.Dict):
                # A table of pinned literals, like PINNED_BOUNDS.
                found.append(name)
    return found


def test_no_floor_lives_in_a_module_the_tool_stands_down() -> None:
    """The check that replaces remembering which file a floor is in."""
    deselected = _tool().self_referential_modules()
    offenders = {
        relative: module_level_bounds(relative)
        for relative in deselected
        if module_level_bounds(relative)
    }
    assert not offenders, (
        "these modules are deselected for every mutation run and carry a "
        "floor, so the floor stands down at the one moment a mutant "
        "lowers it:\n"
        + "\n".join(f"  {path}: {names}" for path, names in offenders.items())
        + "\nMove them to a module the tool never stands down. "
        "`bounds-not-pinned` survived a full run of 179 mutants this way."
    )


def test_the_bound_scanner_recognises_one(tmp_path) -> None:
    """The control, so the check above is not approving by seeing nothing."""
    planted = REPO / "tests" / ("test_" + "planted_bound_control" + ".py")
    planted.write_text("MIN_SOMETHING = 5\nCANARY = 'not a bound'\n", encoding="utf-8")
    try:
        found = module_level_bounds(f"tests/{planted.name}")
        assert "MIN_SOMETHING" in found, found
        assert "CANARY" not in found, (
            "a string constant was read as a bound, so this check will "
            "report modules that carry no floor at all"
        )
    finally:
        planted.unlink()


def test_this_module_carries_the_bounds_it_is_for() -> None:
    """And they are here, which is the other half of the assertion."""
    here = f"tests/{Path(__file__).name}"
    assert "PINNED_BOUNDS" in module_level_bounds(here), (
        "the bound pinning is no longer in this module, so the check above "
        "is guarding an empty room"
    )


# ══════════════════════════════════════════════════════════════════════
#  The pinned list is complete
# ══════════════════════════════════════════════════════════════════════
#
# `PINNED_BOUNDS` is hand-curated, so a bound added tomorrow is
# unpinned and nothing says so. The scanner that finds bounds in the
# deselected modules can find them here too.


def unpinned_bounds(modules: list[str] | None = None) -> dict[str, list[str]]:
    """Bounds in these modules that nothing pins to a literal.

    One implementation, called by the check and by the control that
    proves the check can report something. They had a copy each -- the
    control asserted only that the *scanner* found a planted bound and
    never called this -- so the mutant making the check accept
    everything survived a full run.
    """
    if modules is None:
        modules = [
            f"tests/{path.name}"
            for path in sorted((REPO / "tests").glob("test_*.py"))
        ]
    unpinned: dict[str, list[str]] = {}
    for relative in modules:
        missing = [
            name
            for name in module_level_bounds(relative)
            if name not in PINNED_BOUNDS.get(relative, {})
            and name not in EXEMPT_BOUNDS.get(relative, ())
        ]
        if missing:
            unpinned[relative] = missing
    return unpinned


def test_every_bound_in_the_suite_is_pinned() -> None:
    """A hand-curated list with no completeness check is a list that rots.

    Any module-level numeric bound in the suite has to appear in
    `PINNED_BOUNDS`, so adding one is a visible decision rather than a
    silent gap.
    """
    unpinned = unpinned_bounds()
    assert not unpinned, (
        "these are bounds nothing pins to a literal, so lowering one "
        "lowers every assertion that compares against it:\n"
        + "\n".join(f"  {path}: {names}" for path, names in unpinned.items())
        + "\nAdd them to PINNED_BOUNDS, or to EXEMPT_BOUNDS with a reason."
    )


# Numbers that look like bounds and are not. Each needs a reason.
EXEMPT_BOUNDS: dict[str, tuple[str, ...]] = {
    "tests/test_floors_that_must_not_stand_down.py": (
        # The table of pinned values, not a bound itself.
        "PINNED_BOUNDS",
        # The exemption table, likewise.
        "EXEMPT_BOUNDS",
    ),
}


def test_every_exempt_bound_names_a_module_that_exists() -> None:
    """A stale exemption excuses something that is no longer there."""
    for relative in EXEMPT_BOUNDS:
        assert (REPO / relative).is_file(), f"{relative} no longer exists"


def test_the_completeness_check_would_catch_a_new_bound() -> None:
    """The control, calling the check rather than reimplementing it.

    This asserted only that the *scanner* found the planted bound,
    which left the check itself untested: mutating the check to accept
    everything survived a full mutation run while this passed. Third
    time that shape has appeared, and the rule about it is in the
    README.
    """
    planted = REPO / "tests" / ("test_" + "new_bound_control" + ".py")
    planted.write_text("MAX_SOMETHING_NEW = 99\n", encoding="utf-8")
    try:
        relative = f"tests/{planted.name}"
        reported = unpinned_bounds([relative])
        assert reported == {relative: ["MAX_SOMETHING_NEW"]}, (
            f"the completeness check did not report an unpinned bound: "
            f"{reported}"
        )
    finally:
        planted.unlink()


def test_the_completeness_check_accepts_a_pinned_one() -> None:
    """The other half: it is not simply reporting everything."""
    pinned = list(PINNED_BOUNDS)
    assert pinned, "nothing is pinned, so this proves nothing"
    assert unpinned_bounds(pinned) == {}


# ══════════════════════════════════════════════════════════════════════
#  Patterns that only fail on a platform we do not have
# ══════════════════════════════════════════════════════════════════════
#
# A `return value` beside a `yield` errors the whole module -- but only
# on the machine that takes the branch, which for the dialect fixture
# is one with no PostgreSQL. That is the machine the escape hatch is
# for, and not this one.
#
# Behavioural tests cannot reach those. Source-level checks can, and
# this is where they live, so the next one has somewhere to go rather
# than being invented again.

PLATFORM_ONLY_PATTERNS = {
    "a value returned from a generator fixture": (
        r"^[ \t]+return[ \t]+\S.*$",
        "tests/dialects.py",
        "It errors the whole module, including the half that needs no "
        "server. The branch is taken on a machine with no PostgreSQL, "
        "which is the documented escape hatch for a platform where "
        "`pgserver` publishes no wheel -- so the failure mode is that "
        "the one machine needing the fallback cannot run the suite.",
    ),
}


@pytest.mark.parametrize("label", sorted(PLATFORM_ONLY_PATTERNS))
def test_no_platform_only_pattern_is_present(label: str) -> None:
    """Checked by reading, because running cannot reach them here."""
    import inspect
    import re

    pattern, relative, _reason = PLATFORM_ONLY_PATTERNS[label]
    source = (REPO / relative).read_text(encoding="utf-8")

    # Only the fixture's own body, not the whole module: a helper may
    # legitimately return a value.
    import dialects

    body = inspect.getsource(dialects.every_dialect_async)
    found = re.findall(pattern, body, re.M)
    assert not found, f"{label} in {relative}: {found}"


def test_every_platform_only_pattern_carries_a_reason() -> None:
    """Why it cannot be a behavioural test, in writing."""
    for label, (_pattern, relative, reason) in PLATFORM_ONLY_PATTERNS.items():
        assert (REPO / relative).is_file(), f"{label} names a missing file"
        assert len(reason.split()) >= 20, f"{label}'s reason is too thin"
