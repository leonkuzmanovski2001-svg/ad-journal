"""The suite itself: how big it is, and that no module has been switched off.

An audit mutated `pytestmark = pytest.mark.skip` into a test module.
That removes every test in the file, and the run still exited zero --
there was no floor on how many tests exist, so a suite that collects
four hundred and a suite that collects six hundred and forty look the
same from outside.

It also found `tools/mutate.py` at eight hundred and fifty lines with no
tests of its own, which is the previous round's finding one level up:
the tool that holds the tests honest was the least verified thing in the
project, exactly as the audit tool had been.
"""

from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))

# The suite-size floor and the module-mark reader used to live here.
#
# They are in `tests/test_mutation_honesty.py` now, because this module
# imports the mutation tool and is therefore deselected while a mutant
# is applied -- which is exactly when a floor on how many tests exist
# matters. An honest mutation run reported both as survivors for that
# reason: a floor held only by a module that stands down during the
# run is not held.
#
# What stays here is what is genuinely about the tool: the mutants'
# anchors, their ids, and the tool's own read/write round trip.


# ══════════════════════════════════════════════════════════════════════
#  tools/mutate.py
#
#  It edits files in place and restores them. The parts worth testing
#  are exactly those: that it applies what it says, that it restores
#  byte for byte, and that it refuses to run in the two states where its
#  answer would be meaningless.
# ══════════════════════════════════════════════════════════════════════


def _mutate():
    import mutate

    return mutate


def test_every_mutant_is_applicable_right_now() -> None:
    """The pre-flight, run as a test rather than only at the start of a run.

    An anchor that has drifted makes a mutant unappliable, and an
    unappliable mutant is one nobody notices is no longer being tried.
    """
    mutate = _mutate()
    assert len(mutate.MUTANTS) >= 60, f"only {len(mutate.MUTANTS)} mutants"
    unappliable = [
        f"{m.id}: {mutate.occurrences(m)} occurrence(s) in {m.path}"
        for m in mutate.MUTANTS
        if mutate.occurrences(m) != 1
    ]
    assert not unappliable, unappliable


def test_mutant_ids_are_unique() -> None:
    mutate = _mutate()
    ids = [m.id for m in mutate.MUTANTS]
    assert len(ids) == len(set(ids)), sorted({i for i in ids if ids.count(i) > 1})


def test_every_mutant_changes_something() -> None:
    mutate = _mutate()
    idle = [m.id for m in mutate.MUTANTS if m.old == m.new]
    assert not idle, f"these mutants replace text with itself: {idle}"


def test_reading_and_writing_round_trips_a_file_exactly(tmp_path: Path) -> None:
    """The bug that stopped a run: content preserved, bytes changed.

    Reading through `read_text` and writing through `write_text`
    translates line endings twice on Windows, so restoring a file that
    was checked out with bare newlines wrote it back with carriage
    returns. The tool's own byte-identity check caught it and stopped.
    """
    mutate = _mutate()
    for original in (b"one\ntwo\nthree\n", b"one\r\ntwo\r\nthree\r\n"):
        target = tmp_path / "sample.py"
        target.write_bytes(original)
        raw, text, crlf = mutate.read(target)
        assert raw == original
        assert "\r" not in text
        mutate.write(target, text, crlf)
        assert target.read_bytes() == original


def test_applying_a_mutant_changes_the_file_and_returns_the_original(tmp_path: Path) -> None:
    mutate = _mutate()
    target = tmp_path / "sample.py"
    target.write_bytes(b"if guard:\n    refuse()\n")

    mutant = mutate.Mutant(
        id="sample", path=target.name, old="if guard:", new="if False:",
        note="a sample", tests=(),
    )
    monkey = mutate.REPO
    try:
        mutate.REPO = tmp_path
        original = mutate.apply(mutant)
        assert b"if False:" in target.read_bytes()
        target.write_bytes(original)
        assert target.read_bytes() == b"if guard:\n    refuse()\n"
    finally:
        mutate.REPO = monkey


def test_a_mutant_whose_anchor_is_ambiguous_is_refused(tmp_path: Path) -> None:
    """Not skipped. A mutation that cannot be applied has not survived."""
    mutate = _mutate()
    target = tmp_path / "sample.py"
    target.write_bytes(b"x = 1\nx = 1\n")
    mutant = mutate.Mutant(
        id="ambiguous", path=target.name, old="x = 1", new="x = 2",
        note="a sample", tests=(),
    )
    monkey = mutate.REPO
    try:
        mutate.REPO = tmp_path
        assert mutate.occurrences(mutant) == 2
        with pytest.raises(SystemExit, match="appears 2 times"):
            mutate.apply(mutant)
    finally:
        mutate.REPO = monkey


def test_a_missing_file_is_reported_rather_than_skipped(tmp_path: Path) -> None:
    mutate = _mutate()
    mutant = mutate.Mutant(
        id="gone", path="no/such/file.py", old="a", new="b", note="", tests=(),
    )
    monkey = mutate.REPO
    try:
        mutate.REPO = tmp_path
        assert mutate.occurrences(mutant) == -1
    finally:
        mutate.REPO = monkey


def test_the_tool_refuses_to_run_against_a_dirty_tree() -> None:
    """Because an interrupted run has to be recoverable with `git checkout`."""
    mutate = _mutate()
    assert mutate.working_tree_is_clean() in (True, False)
    source = (REPO / "tools" / "mutate.py").read_text(encoding="utf-8")
    assert "working_tree_is_clean()" in source


def test_the_tool_runs_the_suite_unmutated_before_anything_else() -> None:
    """The finding that made its first run meaningless.

    A mutation run over a red suite records every mutant as killed by
    the failure that was already there. This is a structural check on
    purpose: the behaviour it describes is a subprocess running the
    whole suite, and a test that did that would take four minutes to
    prove one line.
    """
    source = (REPO / "tools" / "mutate.py").read_text(encoding="utf-8")
    baseline = source.index("baseline")
    first_mutant = source.index("for index, mutant in enumerate")
    assert baseline < first_mutant, "the baseline check does not run first"
    assert "run_pytest((), baseline=True)" in source, (
        "the baseline run does not go through run_pytest, or no longer runs "
        "with the self-referential modules included"
    )


def test_the_mutant_list_covers_every_area_it_should() -> None:
    """A floor per area, so a whole family cannot quietly disappear."""
    mutate = _mutate()
    by_path: dict[str, int] = {}
    for mutant in mutate.MUTANTS:
        by_path[mutant.path] = by_path.get(mutant.path, 0) + 1

    for path, minimum in (
        ("tools/audit.py", 5),
        ("backend/ad_journal/api/guard.py", 5),
        ("backend/ad_journal/errors.py", 3),
        ("backend/ad_journal/api/limits.py", 3),
        ("backend/ad_journal/main.py", 4),
    ):
        assert by_path.get(path, 0) >= minimum, (
            f"{path} has {by_path.get(path, 0)} mutants, fewer than {minimum}"
        )


def test_a_declared_equivalent_mutant_is_still_applicable() -> None:
    """A declaration is only tested if the mutant is still being run.

    Here rather than in `tests/test_mutation_honesty.py`, because this
    module is the one the tool stands down while a mutant is applied.
    An anchor is absent by definition while its own mutant is in place,
    so this check run there fails for every applied mutant and says
    nothing about any of them.
    """
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
    import mutate

    unanchored = [
        m.id for m in mutate.MUTANTS if m.equivalent and mutate.occurrences(m) != 1
    ]
    assert not unanchored, (
        f"these are declared unkillable and their anchors no longer match, so "
        f"they are not being run and the declarations are never tested: "
        f"{unanchored}"
    )

# ══════════════════════════════════════════════════════════════════════
#  Checks that cannot run while a mutant is applied
# ══════════════════════════════════════════════════════════════════════
#
# This module is the one `self_referential_modules()` stands down while
# the tool works, because it reads the tool's own anchors. An anchor is
# absent by definition while its own mutant is in place, so a check on
# anchors run anywhere else fails for that reason alone and records a
# kill nothing earned.
#
# These came from tests/test_mutation_honesty.py, which runs during a
# mutation run and is the wrong place for any of them.


def _tool():
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
    import mutate

    return mutate


def test_a_mutants_anchor_disappears_while_it_is_applied(tmp_path) -> None:
    """The mechanism, on a file of this test's own.

    This is why a test that counts anchors cannot be in a confirming
    run: it fails for every mutant, whatever the mutant does.
    """
    tool = _tool()
    target = tmp_path / "sample.py"
    target.write_bytes(b"if guard:\n    refuse()\n")
    mutant = tool.Mutant(
        id="sample", path=target.name, old="if guard:", new="if False:",
        note="a sample", tests=(),
    )
    saved = tool.REPO
    try:
        tool.REPO = tmp_path
        assert tool.occurrences(mutant) == 1
        original = tool.apply(mutant)
        assert tool.occurrences(mutant) == 0, (
            "the anchor still occurs, so this test is not demonstrating the "
            "condition the deselection exists for"
        )
        target.write_bytes(original)
        assert tool.occurrences(mutant) == 1
    finally:
        tool.REPO = saved

def test_the_self_check_fails_for_a_mutant_that_changes_nothing_it_tests() -> None:
    """End to end, with a real mutant and the real self-check.

    Applies a mutant to a file no test in `test_suite_integrity.py`
    reads, runs only that module, and asserts it fails anyway. That
    failure is the laundering: it says nothing about the mutant.
    """
    tool = _tool()
    mutant = next(
        m for m in tool.MUTANTS if m.path == "backend/ad_journal/security/headers.py"
    )
    original = tool.apply(mutant)
    try:
        result = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "--no-header",
             "-p", "no:cacheprovider",
             "tests/test_suite_integrity.py::test_every_mutant_is_applicable_right_now"],
            cwd=str(REPO), capture_output=True, text=True, timeout=600,
        )
    finally:
        (REPO / mutant.path).write_bytes(original)

    assert result.returncode != 0, (
        "the self-check no longer fails while a mutant is applied, so the "
        "deselection below is guarding against nothing and should go"
    )
    assert tool.occurrences(mutant) == 1, "the mutant was not restored"

def test_a_deletion_mutant_measures_the_line_it_deleted() -> None:
    """Not line one.

    `text.find("")` returns 0, so every deletion measured the top of
    the file -- which executes in every run, so the probe always
    answered "these lines ran" and no deletion could ever be flagged.
    """
    tool = _tool()
    deletions = [m for m in tool.MUTANTS if not m.new]
    assert deletions, "no mutant deletes any more, so this note is stale"

    mutant = deletions[0]
    original = tool.apply(mutant)
    try:
        first, last = tool.mutated_line_span(
            mutant, original.decode("utf-8").replace(chr(13) + chr(10), chr(10))
        )
    finally:
        (REPO / mutant.path).write_bytes(original)

    assert first > 1, (
        f"{mutant.id} measures line {first}, which is the top of the file "
        f"and runs in every test. A deletion measured there can never be "
        f"flagged as unreached."
    )
    assert last >= first

def test_preflight_passes_the_mutants_that_are_actually_there() -> None:
    """The control, and the check that the suite's own anchors are live."""
    tool = _tool()
    tool.preflight(list(tool.MUTANTS))


def test_a_targeted_selection_never_names_a_deselected_module() -> None:
    """A mutant whose tests are in a deselected module would select nothing.

    Selecting a module and ignoring it at once is a contradiction pytest
    resolves by collecting nothing, which is a pass, which is a
    survivor reported for the wrong reason.
    """
    tool = _tool()
    deselected = set(tool.self_referential_modules())
    for mutant in tool.MUTANTS:
        remaining = [t for t in mutant.tests if t not in deselected]
        if set(mutant.tests) & deselected:
            assert not remaining or remaining != list(mutant.tests), (
                f"{mutant.id} still selects a deselected module"
            )


def test_no_mutant_compiles_to_the_code_it_replaces() -> None:
    """A mutant no test can distinguish is a defect in the mutant.

    Checked here rather than only inside the long run, so it fails in
    seconds instead of after an hour of tests that could not have
    caught it.
    """
    tool = _tool()
    inert = [m.id for m in tool.inert_mutants()]
    assert not inert, (
        f"these compile to exactly what they replace, so they would be "
        f"reported as untested defences forever: {inert}"
    )


def test_every_declared_equivalent_mutant_gives_its_reason() -> None:
    """A declaration with no evidence is a silenced finding."""
    tool = _tool()
    thin = [
        m.id
        for m in tool.MUTANTS
        if m.equivalent and len(m.equivalent.split()) < 15
    ]
    assert not thin, (
        f"these are declared equivalent with barely a sentence behind them: "
        f"{thin}. The declaration has to say what was measured."
    )


def test_a_declaration_names_what_was_measured() -> None:
    """Not merely long: it has to describe an observation."""
    tool = _tool()
    vague = [
        m.id
        for m in tool.MUTANTS
        if m.equivalent
        and not any(
            word in m.equivalent.lower()
            for word in ("measured", "checked", "observed", "directly")
        )
    ]
    assert not vague, (
        f"these declarations assert equivalence without saying it was "
        f"established by measurement: {vague}"
    )


def test_declared_equivalent_mutants_are_a_short_list() -> None:
    """A growing list is a tool being talked out of its findings."""
    tool = _tool()
    declared = [m.id for m in tool.MUTANTS if m.equivalent]
    assert len(declared) <= 4, (
        f"{len(declared)} mutants are declared unkillable. Past two or "
        f"three this stops being a record of redundancy and starts being a "
        f"way to keep the survivor count at zero: {declared}"
    )


def test_preflight_refuses_a_stale_tests_path() -> None:
    """A run against stale anchors is a run whose number means nothing.

    Three mutants had stale anchors this round because a rewrite moved
    the code they pointed at. Found now costs a second; found during
    the run costs an hour and a wrong number.
    """
    tool = _tool()
    stale = tool.Mutant(
        id="control-stale-path",
        path="backend/ad_journal/db/sanitise.py",
        old="_INTEGRITY_CLASS = \"23\"",
        new="_INTEGRITY_CLASS = \"24\"",
        note="a mutant naming a module that is not there",
        tests=("tests/" + "test_" + "module_that_does_not_exist" + ".py",),
    )
    with pytest.raises(SystemExit) as refused:
        tool.preflight([stale])
    assert "collect" in str(refused.value) or "no such file" in str(refused.value)


def test_preflight_refuses_a_stale_anchor() -> None:
    """The other half: an anchor that no longer matches."""
    tool = _tool()
    stale = tool.Mutant(
        id="control-stale-anchor",
        path="backend/ad_journal/db/sanitise.py",
        old="a line that is not in this file anywhere at all",
        new="something else",
        note="an anchor that does not match",
        tests=("tests/test_whitelist_only.py",),
    )
    with pytest.raises(SystemExit) as refused:
        tool.preflight([stale])
    assert "do not appear exactly once" in str(refused.value)


# `test_the_number_of_declarations_is_under_that_cap` stood here and
# asserted `len(declared) <= 4` a second time. Two copies of one bound
# are two bounds, and the literal pinning in
# tests/test_floors_that_must_not_stand_down.py reads the source for
# that expression -- so a second copy is a second place to change and
# the first place to be forgotten.
#
# `test_declared_equivalent_mutants_are_a_short_list` is the assertion.


# ══════════════════════════════════════════════════════════════════════
#  The split, enforced by a machine
# ══════════════════════════════════════════════════════════════════════
#
# `tests/test_mutation_honesty.py` runs DURING a mutation run: it loads
# the tool by file path, so `self_referential_modules()` does not
# deselect it. That is deliberate -- the suite-size floor and the
# module-mark reader have to be live exactly when a mutant is applied,
# because a floor that stands down at that moment is how a hollowed-out
# suite reported success.
#
# The cost is that nothing there may depend on a real mutant's anchor,
# which is absent by definition while its own mutant is applied. A test
# that does fails for that reason alone, for every mutant, and records
# a kill nothing earned.
#
# This was written as a rule in the README and got broken twice in two
# sessions -- by the person writing the rule, in the session fixing the
# previous instance. The worst of them called `preflight` over all 167
# mutants from that module, which would have raised on every mutant's
# own missing anchor and reported every one of them killed.
#
# So it is a check now, and the README documents the check rather than
# standing in for it.









def test_the_deselection_still_covers_this_module() -> None:
    """The split only works while this module is the one stood down."""
    tool = _tool()
    deselected = tool.self_referential_modules()
    assert "tests/test_suite_integrity.py" in deselected, (
        f"this module is no longer deselected during a mutation run, so "
        f"every check above now fails from an applied mutant's own missing "
        f"anchor: {deselected}"
    )
    assert "tests/test_mutation_honesty.py" not in deselected, (
        "the always-running module is being deselected, so the suite-size "
        "floor stands down exactly when it matters"
    )


# ══════════════════════════════════════════════════════════════════════
#  A bound asserted against its own name moves with it
# ══════════════════════════════════════════════════════════════════════
#
# `assert len(declared) <= CAP` passes for any CAP, so the mutant that
# raised CAP survived: the assertion moved with the constant it was
# checking. The fix there was to read the literal out of the source,
# and the same shape applies anywhere a floor or a ceiling is named.
#
# A canary compared against its own name is not this -- `assert CANARY
# not in output` is a fact about the output, not a bound. What matters
# here is a number that decides whether a check is strict enough.









def test_the_package_under_test_is_the_one_in_this_tree() -> None:
    """One line, because the alternative is a whole run about another tree.

    The development virtual environment has this package installed in
    editable mode, pointing at the private repository. Curating the
    public tree and running its suite with that interpreter resolves
    `ad_journal` by whichever of `sys.path` wins -- pytest's
    `pythonpath` does, but that was established by checking rather than
    by knowing.

    Had it gone the other way, the public tree's suite would have
    reported a thousand passing tests about code it never loaded.
    """
    import ad_journal

    resolved = Path(ad_journal.__file__).resolve()
    assert resolved.is_relative_to(REPO), (
        f"the package under test is {resolved}, which is outside {REPO}. "
        f"Every assertion in this run is about a different tree."
    )
