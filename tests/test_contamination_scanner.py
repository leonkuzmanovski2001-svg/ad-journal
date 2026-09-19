"""The contamination scanner's mechanism, verified without the corpus.

`test_no_contamination.py` checks that *this repository* is clean, which
needs the real fingerprint file and therefore skips where that file is
absent. An audit found the consequence: six of ten tests skipped, what
still ran proved only that the file is gitignored and that `load()`
rejects an empty one, and the negative control -- the single test that
demonstrates the scanner can find anything at all -- was gated twice and
had never fired.

So the mechanism is tested here instead, against a corpus this file
builds itself. Nothing in this module can skip. If the scanner stops
detecting, these fail, on any machine, with no external file required.

The phrases below are invented for this file and appear nowhere else.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools" / "contamination"))

import fingerprint  # noqa: E402
import scan  # noqa: E402

# A stand-in corpus with the same shape as the real one: multi-word
# prose, and single tokens that behave like symbols.
PROSE = [
    "Fade the upper edge into a falling participation profile",
    "Reclaim of the overnight level targeting the session mean",
    "Neutral drift, pinned",
]
SYMBOLS = ["QZXWVU", "PLMKOJ"]


@pytest.fixture(scope="module")
def corpus() -> dict:
    salt = "0" * 64
    entries = []
    for phrase in PROSE:
        words = fingerprint.normalise(phrase)
        entries.append(
            {
                "group": "PROSE",
                "words": len(words.split()),
                "match": "folded",
                "digest": fingerprint.digest(salt, phrase),
            }
        )
    for symbol in SYMBOLS:
        entries.append(
            {
                "group": "SYMBOLS",
                "words": 1,
                "match": "exact",
                "digest": fingerprint.exact_digest(salt, symbol),
            }
        )
    return {
        "version": 1,
        "salt": salt,
        "entries": entries,
        "patterns": fingerprint.FORMAT_PATTERNS,
    }


# ══════════════════════════════════════════════════════════════════════
#  It finds what is there
# ══════════════════════════════════════════════════════════════════════


@pytest.mark.parametrize("phrase", PROSE)
def test_a_planted_phrase_is_found(corpus, phrase) -> None:
    matches = scan.scan_text(f"const note = \"{phrase}\";", corpus)
    assert matches, f"the scanner did not find a planted phrase: {phrase[:20]}..."
    assert matches[0].group == "PROSE"


@pytest.mark.parametrize("phrase", PROSE)
def test_a_phrase_is_found_despite_reformatting(corpus, phrase) -> None:
    """Retyped with different case, punctuation and spacing."""
    mangled = phrase.upper().replace(" ", "   ") + ","
    assert scan.scan_text(mangled, corpus), "reformatting defeated the scanner"


@pytest.mark.parametrize("symbol", SYMBOLS)
def test_a_planted_symbol_is_found(corpus, symbol) -> None:
    matches = scan.scan_text(f'<Trade symbol="{symbol}" qty="1" />', corpus)
    assert matches, f"the scanner did not find a planted symbol"
    assert matches[0].group == "SYMBOLS"


def test_a_phrase_is_found_inside_a_larger_document(corpus) -> None:
    """A window that only checks the start of a file finds nothing."""
    filler = "\n".join(f"line {n} of ordinary content" for n in range(400))
    document = f"{filler}\n{PROSE[0]}\n{filler}"
    matches = scan.scan_text(document, corpus)
    assert matches
    assert matches[0].line == 401


def test_the_gamma_format_pattern_matches(corpus) -> None:
    # Assembled at runtime. Written as a literal, this line would be a
    # match in this file, and the scanner reads source files.
    sample = "note = '" + "flip " + "6412" + ", wall " + "6450" + "'"
    assert scan.scan_text(sample, corpus), "the gamma format pattern did not fire"


def test_the_signal_format_pattern_matches(corpus) -> None:
    sample = "Matches " + "nightly " + "0812" + "-" + "04" + " today"
    assert scan.scan_text(sample, corpus), "the signal format pattern did not fire"


# ══════════════════════════════════════════════════════════════════════
#  It does not find what is not there
# ══════════════════════════════════════════════════════════════════════


def test_ordinary_content_does_not_match(corpus) -> None:
    """Without this, a scanner that returns everything would pass above."""
    ordinary = (
        "def build(): return {'setuptools': 'build_meta'}\n"
        "The quick brown fox jumps over the lazy dog.\n"
        "A hand-authored thesis belonging to no real strategy\n"
    )
    assert scan.scan_text(ordinary, corpus) == []


def test_a_lowercase_symbol_lookalike_does_not_match(corpus) -> None:
    """The `build_meta` false positive, pinned.

    A one-word fingerprint folded to lowercase collides with ordinary
    English, so symbols are matched case-sensitively.
    """
    assert scan.scan_text(f"variable_{SYMBOLS[0].lower()} = 1", corpus) == []


def test_a_partial_phrase_does_not_match(corpus) -> None:
    half = " ".join(PROSE[0].split()[:3])
    assert scan.scan_text(half, corpus) == []


# ══════════════════════════════════════════════════════════════════════
#  It cannot be made to pass by doing nothing
# ══════════════════════════════════════════════════════════════════════


def test_an_empty_corpus_is_refused(tmp_path) -> None:
    empty = tmp_path / "empty.json"
    empty.write_text('{"salt": "00", "entries": [], "patterns": []}', encoding="utf-8")
    with pytest.raises(RuntimeError, match="approves everything"):
        scan.load(empty)


def test_a_missing_corpus_returns_none_rather_than_an_empty_one() -> None:
    assert scan.load(REPO / "tools" / "contamination" / "does-not-exist.json") is None


def test_the_generator_refuses_to_build_an_empty_corpus() -> None:
    """A mock whose structure changed must not yield a guard of nothing."""
    built = fingerprint.build("const SOMETHING_ELSE = [];", salt="0" * 64)
    assert built["entries"] == []


def test_the_generator_extracts_the_shapes_it_claims_to() -> None:
    """Run against a stand-in with the same structure as the real mock."""
    source = (
        'const REGIMES = ["Alpha state", "Beta state"];\n'
        'const SYMBOLS = ["QZXWVU"];\n'
        "const PLAYBOOKS = [\n"
        '  { name: "Some setup name", edge: 0.5 },\n'
        "];\n"
        'thesis: pick(["A sentence describing why this trade now"]),\n'
    )
    built = fingerprint.build(source, salt="0" * 64)
    groups = {entry["group"] for entry in built["entries"]}
    assert {"REGIMES", "SYMBOLS", "PLAYBOOKS", "thesis[]"} <= groups
    assert len(built["entries"]) >= 5


def test_the_generator_would_pick_up_entry_criteria_if_present() -> None:
    """The real mock has none. If one is ever added, it must be covered."""
    source = (
        "const PLAYBOOKS = [\n"
        '  { name: "Some setup", criteria: "A condition that must hold first" },\n'
        "];\n"
    )
    built = fingerprint.build(source, salt="0" * 64)
    assert len(built["entries"]) == 2, "criteria were not extracted"


def test_the_scanner_reports_location_and_never_content(corpus) -> None:
    """A failing build must not print the material into a log."""
    matches = scan.scan_text(PROSE[0], corpus)
    assert matches
    rendered = repr(matches[0])
    assert PROSE[0] not in rendered
    # Words of four letters or more. Shorter ones occur inside the
    # match object's own field names -- "a" is a substring of "phrase".
    for word in PROSE[0].split():
        if len(word) >= 4:
            assert word.lower() not in rendered.lower(), (
                "the match object carries the matched text"
            )
    # It carries where, not what.
    assert matches[0].line == 1
    assert matches[0].group == "PROSE"


# ══════════════════════════════════════════════════════════════════════
#  A control that needs nothing from outside the repository
#
#  The guard's only end-to-end control used to be gated on
#  AD_JOURNAL_MOCK_PATH, which appeared in no README, no .env.example,
#  no pyproject and no CI configuration -- while its sibling
#  AD_JOURNAL_TEST_POSTGRES_URL was documented in two places. An
#  undocumented gate is one nobody sets, so on every machine but the
#  author's the scanner had never been shown to detect anything, and
#  pytest reported green with a skip while `tools/audit.py` correctly
#  reported a failure. That is the original finding of this whole
#  exercise, one path over.
#
#  So the machinery is proven here against a fingerprint set built at
#  runtime from invented prose. It needs no external file, it cannot
#  skip, and it commits none of the material it exists to keep out.
# ══════════════════════════════════════════════════════════════════════

# Assembled at runtime so this file contains neither a matchable symbol
# run nor a matchable phrase, and so the two format patterns -- which
# are the real ones -- are not written out here as literals.
INVENTED_SYMBOLS = ["Z" + "Q" + letters for letters in ("ALFA", "BRVO", "CHLI", "DLTA")]
INVENTED_PHRASES = [
    "Invented {which} sentence with no relation to anything real".format(which=word)
    for word in ("first", "second", "third", "fourth")
]
INVENTED_REGIMES = ["A {which} invented description of a market".format(which=w)
                    for w in ("calm", "busy", "thin")]
# Distinct from the playbook phrases. Identical text in two groups
# produces one digest, and the group a match reports is then whichever
# entry was loaded last -- which would make this test look like a
# detection failure when it is a collision.
INVENTED_THESES = [
    "A separate invented {which} line about a position".format(which=word)
    for word in ("opening", "closing", "resting")
]


def _synthetic_source() -> str:
    symbols = ", ".join(f'"{symbol}"' for symbol in INVENTED_SYMBOLS)
    playbooks = "\n".join(
        f'  {{ name: "{phrase}", criteria: "x" }},' for phrase in INVENTED_PHRASES
    )
    regimes = ", ".join(f'"{regime}"' for regime in INVENTED_REGIMES)
    theses = ", ".join(f'"{phrase}"' for phrase in INVENTED_THESES)
    return (
        f"const SYMBOLS = [{symbols}];\n"
        f"const REGIMES = [{regimes}];\n"
        f"const PLAYBOOKS = [\n{playbooks}\n];\n"
        f"const row = {{ thesis: pick([{theses}]) }};\n"
    )


def _synthetic_guard() -> dict:
    import fingerprint

    return fingerprint.build(_synthetic_source(), salt="0" * 64)


def test_the_synthetic_guard_covers_every_group() -> None:
    """A floor: a guard built from nothing would make the rest vacuous."""
    data = _synthetic_guard()
    groups = {entry["group"] for entry in data["entries"]}
    assert groups == {"SYMBOLS", "REGIMES", "PLAYBOOKS", "thesis[]"}, sorted(groups)
    assert len(data["entries"]) >= 12
    assert {p["name"] for p in data["patterns"]} == {"gamma_note", "signal_reference"}


def test_the_scanner_finds_every_group_in_the_source_it_was_built_from() -> None:
    """The end-to-end control, with no external file involved."""
    data = _synthetic_guard()
    matches = scan.scan_text(_synthetic_source(), data)
    found = {match.group for match in matches}
    for required in ("SYMBOLS", "REGIMES", "PLAYBOOKS", "thesis[]"):
        assert required in found, f"the scanner did not detect {required}"


def test_the_scanner_finds_a_phrase_reformatted_into_a_document() -> None:
    """Re-typed with different punctuation, capitalisation and wrapping."""
    data = _synthetic_guard()
    phrase = INVENTED_PHRASES[1]
    document = (
        "# Notes\n\nSomething unrelated.\n\n"
        + "> " + phrase.upper().replace(" ", "  ") + "!\n\nMore text.\n"
    )
    matches = scan.scan_text(document, data)
    assert any(m.group in ("PLAYBOOKS", "thesis[]") for m in matches)


def test_the_scanner_finds_a_symbol_in_ordinary_prose() -> None:
    data = _synthetic_guard()
    document = f"The position in {INVENTED_SYMBOLS[2]} was closed early.\n"
    matches = scan.scan_text(document, data)
    assert any(m.kind == "symbol" for m in matches), "no symbol was detected"


def test_both_format_patterns_fire() -> None:
    """The patterns are shapes, not phrases, and both are real ones."""
    data = _synthetic_guard()
    gamma = "flip " + "6412" + ", wall " + "6450"
    signal = "nightly " + "2031-04"
    for document, expected in ((gamma, "gamma_note"), (signal, "signal_reference")):
        matches = scan.scan_text(f"note: {document}\n", data)
        assert any(m.group == expected for m in matches), f"{expected} did not fire"


def test_the_scanner_is_quiet_on_unrelated_prose() -> None:
    """The other half: it is not matching everything it is shown."""
    data = _synthetic_guard()
    document = (
        "The application seals a pre-trade record when the first matching "
        "fill arrives from the broker, and refuses every later change.\n"
        "Symbols here are ZZALFA and ZZBRVO.\n"
    )
    assert scan.scan_text(document, data) == []


def test_a_near_miss_phrase_does_not_match() -> None:
    data = _synthetic_guard()
    truncated = " ".join(INVENTED_PHRASES[0].split()[:-2])
    assert not [m for m in scan.scan_text(truncated, data) if m.kind.startswith("phrase")]


# ══════════════════════════════════════════════════════════════════════
#  The recipe CI uses to make a fingerprint file
# ══════════════════════════════════════════════════════════════════════
#
# The fingerprint file is a local artefact and is never committed, so a
# runner has none. The audit refuses to report success without one --
# correctly -- so CI builds one from a synthetic document, which proves
# the machinery runs without putting any real material in a log.
#
# That recipe produced eighteen entries against the audit's floor of
# twenty, so the audit job could not pass on a clean checkout: the one
# machine the job exists for. Nothing measured it, because the recipe
# lives in a YAML file and the floor lives in the audit tool.

def _fixture_module():
    """The recipe itself, loaded from where CI runs it.

    It used to be written out twice -- once in the workflow's heredoc
    and once here -- so this measured a recipe nobody ran and the test
    that compared them could only compare word lists. One script now,
    imported here and invoked there.
    """
    import importlib.util

    target = REPO / "tools" / "contamination" / "ci_fixture.py"
    spec = importlib.util.spec_from_file_location("_ci_fixture", target)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_ci_recipe(tmp_path) -> int:
    """The recipe, run for real, writing somewhere harmless.

    Inside the repository, because `fingerprint.py` refuses an output
    path outside it -- it records paths relative to the root. Removed
    afterwards, so the tree is as it was, and the real fingerprint file
    is never the one written.
    """
    import json
    import shutil

    scratch = REPO / ".fingerprint-recipe-check"
    scratch.mkdir(exist_ok=True)
    output = scratch / "fingerprints.json"
    try:
        written = _fixture_module().build(output=output, directory=scratch)
        assert written == output, "the recipe wrote somewhere unexpected"
        return len(json.loads(output.read_text(encoding="utf-8"))["entries"])
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def audit_fingerprint_floor() -> int:
    """The floor the audit actually applies, read from the tool."""
    import re

    source = (REPO / "tools" / "audit.py").read_text(encoding="utf-8")
    found = re.search(r'floor\(len\(data\["entries"\]\), (\d+), "fingerprints"\)', source)
    assert found, "the audit no longer floors the fingerprint count here"
    return int(found.group(1))


def test_the_ci_recipe_clears_the_audit_floor(tmp_path) -> None:
    """Run the recipe, count what it makes, compare with the real floor.

    Both halves are read from where they live rather than restated: the
    recipe is executed and the floor comes out of `tools/audit.py`. A
    change to either that breaks the other fails here rather than in a
    runner.
    """
    produced = _run_ci_recipe(tmp_path)
    floor = audit_fingerprint_floor()
    assert produced >= floor, (
        f"the CI recipe produces {produced} fingerprints and the audit "
        f"floors at {floor}, so the audit job cannot pass on a clean "
        f"checkout -- which is the only kind of checkout it runs on"
    )


def test_the_ci_fixture_covers_every_group_the_guard_requires(tmp_path) -> None:
    """The fixture satisfies the guard, not a subset someone remembered.

    Adding the fingerprint step to the suite job turned seven skipped
    tests into one failed one, because the synthetic document named two
    of the four groups the guard requires. The clean checkout still
    exited non-zero; only the reason changed. The required list is read
    from the guard rather than restated here, so a group added there
    fails this rather than a runner.
    """
    import json
    import shutil

    from test_no_contamination import REQUIRED_GROUPS, REQUIRED_PATTERN

    scratch = REPO / ".fingerprint-group-check"
    scratch.mkdir(exist_ok=True)
    output = scratch / "fingerprints.json"
    try:
        _fixture_module().build(output=output, directory=scratch)
        data = json.loads(output.read_text(encoding="utf-8"))
    finally:
        shutil.rmtree(scratch, ignore_errors=True)

    groups = {entry["group"] for entry in data["entries"]}
    missing = [name for name in REQUIRED_GROUPS if name not in groups]
    assert not missing, (
        f"the CI fixture produces no {missing}, so the contamination "
        f"guard fails on a clean checkout instead of skipping"
    )
    assert REQUIRED_PATTERN in {pattern["name"] for pattern in data["patterns"]}


def test_the_fixture_does_not_contaminate_the_tree() -> None:
    """The fixture's own source must not match the fingerprints it makes.

    The scanner fingerprints the synthetic phrases and then scans every
    tracked file -- including the script that wrote them. A phrase
    spelled out as a literal there is contamination by the guard's own
    definition, and the guard reports it: a clone failed
    `test_the_repository_is_clean` the moment `ci_fixture.py` became
    tracked. The run that had verified a clean checkout passed only
    because the file was untracked at the time and therefore not
    scanned, which is the shipped state and the verified state
    differing by one `git add`.

    Run against the real tracked tree rather than a constructed one,
    because which files are scanned is the thing that went wrong.
    """
    import json
    import shutil
    import sys

    sys.path.insert(0, str(REPO / "tools" / "contamination"))
    import scan  # noqa: PLC0415

    scratch = REPO / ".fixture-contamination-check"
    scratch.mkdir(exist_ok=True)
    output = scratch / "fingerprints.json"
    try:
        _fixture_module().build(output=output, directory=scratch)
        data = json.loads(output.read_text(encoding="utf-8"))
    finally:
        shutil.rmtree(scratch, ignore_errors=True)

    matches = scan.scan_repository(data)
    # Reported by file and group, never by content.
    report = chr(10).join(f"  {m.path}:{m.line} [{m.group}]" for m in matches)
    assert not matches, (
        f"the CI fixture's fingerprints match this repository, so every "
        f"job that builds it reports the tree as contaminated:{chr(10)}{report}"
    )

    # The control, and why it is here rather than in the mutation tool.
    #
    # A mutant for this would have to carry the fingerprinted phrase as
    # its replacement text, and that text lives in `tools/mutate.py`
    # whether or not the mutant is applied -- contaminating the tree by
    # the guard's own definition. Attempted; it failed the assertion
    # above in the unmutated tree.
    #
    # So the condition is constructed at run time from the fixture's
    # own word lists and scanned as text. Nothing is written to a
    # tracked file, and an assertion that finds nothing is not mistaken
    # for a clean tree.
    fixture = _fixture_module()
    literal = f"regime {fixture.REGIME_WORDS[0]} for continuous integration"
    planted = scan.scan_text(f"CONSTANT = {literal!r}{chr(10)}", data)
    assert planted, (
        "the scanner did not flag a phrase the fixture had just "
        "fingerprinted, so the check above would pass over a real one"
    )
    assert {m.group for m in planted} == {"REGIMES"}, planted


def _ci_jobs() -> dict:
    import yaml

    return yaml.safe_load(
        (REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    )["jobs"]


# What a job runs that needs a fingerprint file to exist, and why.
NEEDS_FINGERPRINTS = {
    "pytest": (
        "the contamination tests skip without one, and conftest fails a "
        "run with more than two skips"
    ),
    "tools/audit.py": "the audit refuses to report success without one",
    "tools/mutate.py": "the tool refuses to start over a red baseline",
}

FIXTURE = "tools/contamination/ci_fixture.py"


def jobs_missing_the_step(jobs: dict) -> list[str]:
    """Jobs that run something needing fingerprints and never build them.

    One implementation, called by the check below and by its control.
    It was written out twice, and a mutant that turned the check into a
    no-op left the control passing and survived a full run -- which is
    what "a control that does not share an implementation with the
    thing it checks is not a control" means in practice.
    """
    missing = []
    for name, body in jobs.items():
        joined = chr(10).join(
            step.get("run", "") for step in body.get("steps", [])
        )
        needed = [tool for tool in NEEDS_FINGERPRINTS if tool in joined]
        if needed and FIXTURE not in joined:
            missing.append(name)
    return missing


def test_every_job_that_runs_the_suite_builds_fingerprints() -> None:
    """The finding, made structural.

    The audit job was given a fingerprint step and the suite job was
    not, so a clean checkout ran to 1246 passed, 7 skipped and exit 1 --
    no failure, no red test, a non-zero exit, and a README figure
    nobody but the author could reproduce. Nothing compared the jobs
    with each other.
    """
    missing = jobs_missing_the_step(_ci_jobs())
    assert not missing, (
        f"these jobs run something that needs a fingerprint file and "
        f"never build one: {missing}. Each would exit non-zero on a "
        f"clean checkout with nothing failing."
    )


def test_the_fingerprint_step_comes_before_what_needs_it() -> None:
    """A step in the right job in the wrong order is the same failure."""
    for name, body in _ci_jobs().items():
        commands = [step.get("run", "") for step in body.get("steps", [])]
        if not any(FIXTURE in command for command in commands):
            continue
        built = next(i for i, c in enumerate(commands) if FIXTURE in c)
        for index, command in enumerate(commands):
            for tool in NEEDS_FINGERPRINTS:
                if tool in command and FIXTURE not in command:
                    assert index > built, (
                        f"{name} runs {tool} before building the "
                        f"fingerprints it needs"
                    )


def test_the_check_would_notice_a_job_without_the_step() -> None:
    """The control, calling the same function the check calls.

    A workflow-wide substring search passes as soon as any one job has
    the step, which is exactly the state that shipped -- so the check
    has to read the jobs separately, and this has to be able to prove
    it does.
    """
    jobs = _ci_jobs()
    assert jobs, "no jobs parsed at all"
    assert not jobs_missing_the_step(jobs), "the real workflow is not covered"

    stripped = {
        name: {
            **body,
            "steps": [
                step for step in body.get("steps", [])
                if FIXTURE not in step.get("run", "")
            ],
        }
        for name, body in jobs.items()
    }
    assert jobs_missing_the_step(stripped), (
        "removing every fingerprint step left the check satisfied, so it "
        "is not reading the steps"
    )


def test_the_margin_is_not_one_entry(tmp_path) -> None:
    """A recipe that just clears the floor breaks on the next change."""
    produced = _run_ci_recipe(tmp_path)
    floor = audit_fingerprint_floor()
    assert produced >= floor + 3, (
        f"{produced} against a floor of {floor} leaves no room. The last "
        f"margin was two entries short and nothing noticed."
    )
