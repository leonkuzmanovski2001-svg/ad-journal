"""The mutation run must not be able to report a kill it did not earn.

An audit found that it always did. When a mutant's targeted tests
passed, the tool re-ran the whole suite and counted any failure as a
kill -- and the whole suite contains a test asserting that every
mutant's anchor occurs exactly once. Applying a mutant makes its own
anchor occur zero times, so that test failed for every mutant, always.
Every survivor was laundered into a kill and the tool reported a
hundred per cent four rounds running.

The shape is the first audit's, at the top of the stack: the thing that
certifies everything else reporting success from a check that cannot
do anything else. So this module tests the tool's honesty rather than
its plumbing -- `tests/test_suite_integrity.py` covers that, and is
itself deselected during a run, which is why these live apart from it.

This module deliberately does **not** import `mutate` at the top level.
`self_referential_modules()` reads the imports, and a module that
imports it is deselected while a mutant is applied -- which would make
these checks the next thing to stop running.
"""

from __future__ import annotations

import ast
import importlib.util
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
MUTATE = REPO / "tools" / "mutate.py"


def _tool():
    """Load the tool by path, without an `import mutate` statement.

    Written this way on purpose: an import here would put this module
    on the deselected list and take these tests out of every run.
    """
    existing = sys.modules.get("_mutate_under_test")
    if existing is not None:
        return existing
    spec = importlib.util.spec_from_file_location("_mutate_under_test", MUTATE)
    module = importlib.util.module_from_spec(spec)
    # Registered before execution: a dataclass defined in the module
    # resolves its annotations through `sys.modules`, and without this
    # every field lookup fails.
    sys.modules["_mutate_under_test"] = module
    spec.loader.exec_module(module)
    return module


# ══════════════════════════════════════════════════════════════════════
#  The tautology, demonstrated
# ══════════════════════════════════════════════════════════════════════


# Four tests stood here and have moved to
# tests/test_suite_integrity.py: they apply a real mutant, or assert
# that every anchor in MUTANTS is present. This module is deliberately
# NOT deselected during a mutation run, so with any mutant applied its
# own anchor is absent by definition -- those tests would fail for that
# reason alone and record a kill the mutant did not earn. The preflight
# one would have done it for every mutant in the file.
#
# That is the round-five finding inside the module written to end it.
# A check that is meaningless while a mutant is applied belongs in the
# module the tool stands down.





# ══════════════════════════════════════════════════════════════════════
#  ...and the deselection that answers it
# ══════════════════════════════════════════════════════════════════════


def test_the_deselected_set_is_not_empty() -> None:
    """A floor. An empty set means the laundering is back."""
    modules = _tool().self_referential_modules()
    assert modules, "nothing is deselected, so a self-check can launder again"
    assert "tests/test_suite_integrity.py" in modules


def test_every_module_that_reads_the_tool_is_deselected() -> None:
    """Computed from the imports, so a new one is covered when written."""
    tool = _tool()
    deselected = set(tool.self_referential_modules())
    missed = []
    for path in sorted((REPO / "tests").glob("test_*.py")):
        text = path.read_text(encoding="utf-8", errors="replace")
        relative = path.relative_to(REPO).as_posix()
        imports = any(
            line.strip().startswith(("import mutate", "from mutate"))
            for line in text.splitlines()
        )
        if imports and relative not in deselected:
            missed.append(relative)
    assert not missed, f"these read the tool and are not deselected: {missed}"


def test_this_module_is_not_deselected() -> None:
    """Otherwise these checks are the next thing to stop running.

    It loads the tool by path rather than importing it, for exactly
    this reason.
    """
    assert "tests/test_mutation_honesty.py" not in _tool().self_referential_modules()


def test_the_detector_sees_a_new_module_that_imports_the_tool() -> None:
    """The negative control for the detector itself.

    The filename is assembled at runtime. `tests/test_claims.py` scans
    every file for references to test modules and resolves them, and a
    literal here would name a file that exists for two lines -- a
    finding of its own, in the module whose whole subject is checks
    that cannot fail.
    """
    tool = _tool()
    name = "test_" + "zz_planted_importer" + ".py"
    relative = "tests/" + name
    planted = REPO / "tests" / name
    planted.write_text(
        "import mutate\n\n\ndef test_x():\n    assert mutate\n", encoding="utf-8"
    )
    try:
        assert relative in tool.self_referential_modules()
    finally:
        planted.unlink()
    assert relative not in tool.self_referential_modules()


def test_a_mutant_run_deselects_them_and_the_baseline_does_not() -> None:
    """The command itself, which is what decides whether a kill is earned."""
    tool = _tool()
    modules = tool.self_referential_modules()

    during = tool.pytest_command((), baseline=False)
    for module in modules:
        assert "--ignore" in during and module in during, (
            f"{module} is not deselected during a mutant run"
        )

    baseline = tool.pytest_command((), baseline=True)
    assert "--ignore" not in baseline, (
        "the baseline run deselects something; it has to run the whole suite, "
        "because a suite that does not pass unmutated makes every result "
        "meaningless in the other direction"
    )
    for module in modules:
        assert module not in baseline


# Every test that read MUTANTS, applied a real mutant, or called
# preflight has moved to tests/test_suite_integrity.py, and a check
# there now fails if one comes back. This module runs DURING a
# mutation run, so a real anchor is absent by definition while its
# own mutant is applied -- a test depending on one fails for that
# reason alone and records a kill nothing earned.
#
# Some of what moved was safe: the declaration tests read only
# `m.equivalent`, and two preflight tests passed synthetic mutants.
# The rule is enforced without exception anyway. Judgement about
# which reads are safe is what put a preflight call over all 167
# mutants in this module, which would have reported every one of
# them killed.
#
# What belongs here is anything that must NOT stand down while a
# mutant is applied: the suite-size floor, the module-mark reader,
# and classifier tests that synthesise their own mutants.



def test_the_run_confirms_against_the_whole_suite_before_calling_a_survivor() -> None:
    """A fast selection is a guess; the confirming run is what decides."""
    source = MUTATE.read_text(encoding="utf-8")
    assert "if not caught and selection:" in source
    assert "run_pytest(())" in source


def test_the_baseline_runs_before_any_mutant() -> None:
    source = MUTATE.read_text(encoding="utf-8")
    assert source.index("baseline") < source.index("for index, mutant in enumerate")


# ══════════════════════════════════════════════════════════════════════
#  The suite's own floors, kept where a mutant run can see them
#
#  These lived in `tests/test_suite_integrity.py`, which imports the
#  mutation tool and is therefore deselected while a mutant is applied.
#  A floor that stands down at exactly the moment it is being tested is
#  not a floor, and an honest run reported both as survivors.
# ══════════════════════════════════════════════════════════════════════

MIN_COLLECTED_TESTS = 800


def test_the_suite_size_floor_is_a_real_number() -> None:
    """The value itself, in the module that is not deselected.

    A floor of zero clears any suite, including one with whole modules
    switched off -- which is the condition it exists for.
    """
    assert MIN_COLLECTED_TESTS >= 600, (
        f"the floor is {MIN_COLLECTED_TESTS}, which a suite with whole "
        f"modules switched off would clear"
    )


def test_the_suite_really_is_that_big() -> None:
    """And the number is not ahead of reality, which would fail every run."""
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-p", "no:cacheprovider"],
        cwd=str(REPO), capture_output=True, text=True, timeout=900,
    )
    found = re.search(r"(\d+) tests? collected", result.stdout)
    assert found, result.stdout[-2000:]
    assert int(found.group(1)) >= MIN_COLLECTED_TESTS, (
        f"pytest collects {found.group(1)} tests, fewer than the "
        f"{MIN_COLLECTED_TESTS} this suite is known to have"
    )


def test_no_module_carries_a_mark_that_removes_it() -> None:
    """The module-mark reader, kept where a mutant run can see it too."""
    allowed = {"tests/test_postgres.py": "postgres"}
    offenders = []
    for path in sorted((REPO / "tests").glob("test_*.py")):
        relative = path.relative_to(REPO).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in tree.body:
            if not isinstance(node, ast.Assign):
                continue
            if not any(
                isinstance(t, ast.Name) and t.id == "pytestmark" for t in node.targets
            ):
                continue
            inner = {
                child.value
                for child in ast.walk(node.value)
                if isinstance(child, ast.Attribute)
            }
            for child in ast.walk(node.value):
                if isinstance(child, ast.Attribute) and child not in inner:
                    if child.attr != allowed.get(relative):
                        offenders.append(f"{relative}: pytestmark = ...{child.attr}")
    assert not offenders, (
        f"these modules carry a module-level mark that removes them from the "
        f"run: {offenders}"
    )


def test_the_mark_reader_sees_a_planted_skip() -> None:
    """The negative control, on a module written for it."""
    name = "test_" + "zz_planted_skip" + ".py"
    planted = REPO / "tests" / name
    planted.write_text(
        "import pytest\n\npytestmark = pytest.mark.skip\n\n\ndef test_x():\n    pass\n",
        encoding="utf-8",
    )
    try:
        with pytest.raises(AssertionError, match="pytestmark"):
            test_no_module_carries_a_mark_that_removes_it()
    finally:
        planted.unlink()
    test_no_module_carries_a_mark_that_removes_it()

# ══════════════════════════════════════════════════════════════════════
#  Equivalent mutants
# ══════════════════════════════════════════════════════════════════════
#
# Three mutants in one round could not change behaviour: a `pass`
# inserted before a `raise`, a write to a file that was not what
# registered the behaviour, and a guard the condition above it had
# already made dead. Each was reported as a survivor and each sent me
# looking for a test that was not missing.




def test_the_check_recognises_a_mutant_that_cannot_change_anything() -> None:
    """The negative control, built from a real file and a real anchor.

    `pass` before a statement is the shape that got past me. It reads
    like an edit and compiles to nothing.
    """
    tool = _tool()
    target = "backend/ad_journal/db/sanitise.py"
    anchor = "        sqlstate, constraint = describe(original)"
    source = (REPO / target).read_text(encoding="utf-8")
    assert anchor in source, "the anchor moved; this control is not testing anything"

    inert = tool.Mutant(
        id="control-inert",
        path=target,
        old=anchor,
        # Same indentation as the anchor. The anchor sits inside a
        # `try:` now, and a `pass` at a shallower indent is a
        # structural change rather than an inert one -- which made this
        # control report the opposite of what it exists to show.
        new="        pass\n" + anchor,
        note="inserts a statement that compiles to nothing",
        tests=(),
    )
    assert not tool.changes_executable_code(inert)

    # And the positive control, so it is not simply answering False.
    real = tool.Mutant(
        id="control-real",
        path=target,
        old=anchor,
        new="    original = exception",
        note="drops the unwrapping",
        tests=(),
    )
    assert tool.changes_executable_code(real)


def test_a_comment_is_not_a_mutation() -> None:
    """The other shape of the same mistake."""
    tool = _tool()
    target = "backend/ad_journal/db/sanitise.py"
    anchor = "        sqlstate, constraint = describe(original)"
    commented = tool.Mutant(
        id="control-comment",
        path=target,
        old=anchor,
        new="        # changed\n" + anchor,
        note="a comment",
        tests=(),
    )
    assert not tool.changes_executable_code(commented)


def test_a_moved_line_is_not_a_mutation_either() -> None:
    """Line numbers are excluded deliberately.

    Every mutant that inserts or removes a line shifts the line numbers
    of everything below it. If those counted, nothing would ever be
    flagged.
    """
    tool = _tool()
    source = (REPO / "backend/ad_journal/db/sanitise.py").read_text(encoding="utf-8")
    shifted = "\n\n" + source
    assert tool._code_fingerprint(source, "x") == tool._code_fingerprint(shifted, "x")


def test_source_that_does_not_compile_is_not_read_as_unchanged() -> None:
    """A mutant that breaks the file is a difference, not a match."""
    tool = _tool()
    assert tool._code_fingerprint("def f(:", "x") is None
    assert tool._code_fingerprint("def f(): pass", "x") is not None


# ── The trace probe, which answers "did this line run" ────────────────


def test_the_trace_probe_sees_lines_that_run() -> None:
    """Observed by running tests, not by reading the source.

    Slow -- it runs a test module in a subprocess -- so it runs one
    small one.
    """
    tool = _tool()
    executed = tool.lines_executed_by(
        ("tests/test_hostile_fixture.py",), REPO / "tests/hostile.py"
    )
    assert executed, (
        "the probe reported that a module the selected tests import never "
        "executed a line, so it cannot be trusted to say the opposite"
    )


def test_the_trace_probe_sees_nothing_in_a_file_the_tests_never_reach() -> None:
    """The control. Without this the probe could answer empty always."""
    tool = _tool()
    executed = tool.lines_executed_by(
        ("tests/test_hostile_fixture.py",), REPO / "tools/lock.py"
    )
    assert not executed, f"a tool no test imports reported executed lines: {executed}"


def test_the_probe_discriminates_within_one_file() -> None:
    """Not every line of an imported module runs.

    If the probe answered "all lines" it would never flag anything,
    which is the failure this whole section exists to avoid.
    """
    tool = _tool()
    target = REPO / "backend/ad_journal/errors.py"
    executed = tool.lines_executed_by(("tests/test_log_redaction.py",), target)
    total = len(target.read_text(encoding="utf-8").splitlines())
    assert executed
    assert len(executed) < total, (
        "every line of the module is reported as executed, so the probe is "
        "not distinguishing anything"
    )

def test_bytecode_comparison_would_not_have_caught_the_case_that_started_this() -> None:
    """Why the check reads syntax rather than compiled code.

    Comparing bytecode is the obvious way to ask whether an edit can
    matter, and it fails on the exact shape that prompted the check:
    CPython emits a NOP where `pass` was, so a `pass` inserted before a
    statement compiles to different bytes while doing nothing at all.
    """
    source = (REPO / "backend/ad_journal/db/sanitise.py").read_text(encoding="utf-8")
    anchor = "        sqlstate, constraint = describe(original)"
    with_pass = source.replace(anchor, "        pass\n" + anchor)

    original = compile(source, "x", "exec")
    mutated = compile(with_pass, "x", "exec")

    def bodies(code):
        yield code.co_code
        for constant in code.co_consts:
            if isinstance(constant, type(code)):
                yield from bodies(constant)

    assert list(bodies(original)) != list(bodies(mutated)), (
        "CPython no longer emits a NOP for `pass`, so bytecode comparison "
        "would work now and this note is stale"
    )

    # The check in use is not fooled.
    tool = _tool()
    assert tool._code_fingerprint(source, "x") == tool._code_fingerprint(with_pass, "x")



# ══════════════════════════════════════════════════════════════════════
#  Declared-equivalent mutants
# ══════════════════════════════════════════════════════════════════════
#
# Two survivors of one run were redundant rather than untested: a
# keyword argument the pinned SQLAlchemy ignores, and a rollback the
# session dependency performs anyway. Both were checked directly
# against a real engine before being declared.
#
# A declaration is the obvious way to bury a real survivor, so the
# tool runs declared-equivalent mutants every time and fails if one is
# killed. These hold that open.








# The applicability of a declared-equivalent mutant is checked in
# tests/test_suite_integrity.py, not here.
#
# This module deliberately runs during a mutation run -- it loads the
# tool by path so it is not deselected -- and an applicability check
# cannot run there. While a mutant is applied its anchor is gone, by
# definition. Asserting the anchor is present therefore fails for every
# applied mutant, which reported both declarations as stale and would
# have made a declaration impossible to hold at all.
#
# That is the round-five finding in miniature: a check that fires for
# every mutant tells you nothing about any of them. It belongs in the
# module the tool stands down while it works.


def test_the_two_declarations_on_record_are_still_true() -> None:
    """The measurements behind them, repeated here.

    If SQLAlchemy starts requiring `retval=True`, or stops rolling a
    failed transaction back on its own, the declarations become wrong
    and these fail -- rather than the mutation run quietly continuing
    to excuse a real survivor.
    """
    import asyncio
    import tempfile

    import sqlalchemy
    from sqlalchemy import event
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from ad_journal.db.sanitise import SanitisedDatabaseError, _replace

    scratch = tempfile.mkdtemp()

    async def replaced_without_retval() -> object:
        engine = create_async_engine(
            f"sqlite+aiosqlite:///{scratch}/retval.db", future=True
        )
        event.listen(getattr(engine, "sync_engine", engine), "handle_error", _replace)
        async with engine.begin() as connection:
            await connection.execute(sqlalchemy.text("CREATE TABLE t (n TEXT UNIQUE)"))
            await connection.execute(sqlalchemy.text("INSERT INTO t VALUES ('x')"))
        try:
            async with engine.begin() as connection:
                await connection.execute(sqlalchemy.text("INSERT INTO t VALUES ('x')"))
        except Exception as problem:  # noqa: BLE001 -- the error is the subject
            await engine.dispose()
            return problem
        await engine.dispose()
        return None

    assert isinstance(asyncio.run(replaced_without_retval()), SanitisedDatabaseError), (
        "SQLAlchemy now needs retval=True for handle_error to replace an "
        "exception, so sanitise-listener-does-not-take-effect is a real "
        "mutant again and its declaration must go"
    )

    async def usable_without_rollback() -> str:
        engine = create_async_engine(
            f"sqlite+aiosqlite:///{scratch}/rollback.db", future=True
        )
        async with engine.begin() as connection:
            await connection.execute(sqlalchemy.text("CREATE TABLE t (n TEXT UNIQUE)"))
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as session:
            await session.execute(sqlalchemy.text("INSERT INTO t VALUES ('a')"))
            await session.commit()
            try:
                await session.execute(sqlalchemy.text("INSERT INTO t VALUES ('a')"))
                await session.commit()
            except Exception:  # noqa: BLE001 -- deliberately not rolled back
                pass
            try:
                await session.execute(sqlalchemy.text("SELECT count(*) FROM t"))
                answer = "usable"
            except Exception as problem:  # noqa: BLE001
                answer = f"unusable: {type(problem).__name__}"
        await engine.dispose()
        return answer

    assert asyncio.run(usable_without_rollback()) == "usable", (
        "a session left without an explicit rollback is no longer usable, so "
        "playbooks-no-rollback-after-a-conflict is a real mutant again and "
        "its declaration must go"
    )


# ══════════════════════════════════════════════════════════════════════
#  A kill it did not earn, and an equivalence it did not establish
# ══════════════════════════════════════════════════════════════════════
#
# Four ways this tool could report a number that meant nothing, all of
# them demonstrated by an audit:
#
#   * a trace probe that timed out returned an empty set, which its own
#     comment forbids -- so a real survivor was classified
#     suspected-equivalent and left the denominator;
#   * the traced run's exit status was never read;
#   * a deletion mutant measured span (1, 1), because `"".find("")` is
#     0, so eleven mutants were reported as reaching executable code
#     whether or not they did;
#   * a stale `tests=` path makes pytest exit 4, and `returncode == 0`
#     read that as a passing suite and therefore as a kill, with no
#     test having run and no whole-suite confirmation.


def test_a_timed_out_trace_is_not_an_empty_answer() -> None:
    """The one thing the probe's own comment said must not happen."""
    tool = _tool()
    original = tool.RUN_TIMEOUT_SECONDS
    try:
        tool.RUN_TIMEOUT_SECONDS = 0.001
        with pytest.raises(SystemExit) as refused:
            tool.lines_executed_by(
                ("tests/test_hostile_fixture.py",), REPO / "tests/hostile.py"
            )
        assert "timed out" in str(refused.value)
    finally:
        tool.RUN_TIMEOUT_SECONDS = original


def test_a_run_that_did_not_run_tests_is_not_a_kill() -> None:
    """Exit 4 is a bad command line, not a passing suite."""
    tool = _tool()
    with pytest.raises(SystemExit) as refused:
        tool.run_pytest(("--not-a-real-flag",))
    assert "did not run tests" in str(refused.value)


def test_a_passing_selection_is_still_read_as_passing() -> None:
    """The control: it has not started refusing every run."""
    tool = _tool()
    assert tool.run_pytest(("tests/test_hostile_fixture.py",)) is True










# ── The declared-equivalent cap, read from the literal ────────────────
#
# The cap was the only bound on a list that can conceal a real
# survivor, and the mutant that raises it survived: the test compared
# against the constant it was mutating, so raising the constant raised
# the assertion with it.


def test_the_declared_equivalent_cap_is_the_number_in_the_source() -> None:
    """Read from the text, because reading the constant moves with it.

    A test asserting `len(declared) <= CAP` passes for any CAP. The
    literal is what has to be pinned.
    """
    source = "\n".join(
        path.read_text(encoding="utf-8")
        for path in sorted((REPO / "tests").glob("test_*.py"))
    )
    found = re.findall(r"len\(declared\) <= (\d+)", source)
    assert found, "the cap assertion has been rewritten; pin the new one"
    assert set(found) == {"4"}, (
        f"the declared-equivalent cap is now {found}. It was four, and it "
        f"is the only bound on a list that can hold a real survivor out of "
        f"the count. Raising it is a decision, not a refactor."
    )


