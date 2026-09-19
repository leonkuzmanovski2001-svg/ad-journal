"""The README tells a person how to run the suite, and it works.

The general form of a finding rather than a finding of its own: the
machine's path was verified and the person's was not. Continuous
integration built a contamination fixture before running the suite; the
README never mentioned that step, and its only fingerprint instruction
needed a source design a stranger does not have. So CI was green and
the first human to clone the published repository got `exit 1` with
nothing failing.

Nothing in the suite could have caught that, because every check asked
about `.github/workflows/ci.yml`. This module asks about the README,
and it runs what the README says rather than reading it.

Enforced against the real file: the commands are extracted from the
documented section, compared with what CI runs, and the one that builds
the fixture is executed and its output checked.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
README = REPO / "README.md"

SECTION = "## Running the tests"


def _stranger_tool():
    """The tool that runs the documented steps for real.

    The extractor lives there rather than here, and this module calls
    it. Written out twice, a mutant that neutered one left the other
    passing -- four times in this repository so far, which is why the
    import is worth the awkwardness.
    """
    import importlib.util

    target = REPO / "tools" / "stranger.py"
    spec = importlib.util.spec_from_file_location("_stranger", target)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def documented_commands(text: str | None = None) -> list[str]:
    """Delegates to the tool, so both read the README the same way."""
    text = README.read_text(encoding="utf-8") if text is None else text
    return _stranger_tool().documented_commands(text)


# What a person has to run, and why each one is not optional.
REQUIRED_STEPS = {
    "pip install -e": "installs the dev extra; without it there is no pytest",
    "tools/contamination/ci_fixture.py": (
        "builds a fingerprint file; without it the guard's tests skip and "
        "conftest fails the run for skipping"
    ),
    "pytest": "runs the suite",
}


def test_the_readme_documents_how_to_run_the_suite() -> None:
    """The section exists and names every step."""
    commands = documented_commands()
    assert commands, f"the README has no runnable commands under {SECTION!r}"

    joined = chr(10).join(commands)
    missing = [step for step in REQUIRED_STEPS if step not in joined]
    assert not missing, (
        f"the documented setup omits {missing}. A reader following this "
        f"page exactly must reach a passing suite; "
        f"{[REQUIRED_STEPS[k] for k in missing]}"
    )


def test_the_documented_path_covers_what_ci_does() -> None:
    """The person's path is not allowed to be thinner than the machine's.

    Every command the CI suite job runs to get a passing suite must
    also be documented for a human. Actions (`uses:`) and the frontend
    build are excluded: they are how a runner gets a toolchain, not
    steps a reader needs to reach a green suite.
    """
    import yaml

    workflow = yaml.safe_load(
        (REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    )
    suite = workflow["jobs"]["suite"]
    ci_commands = chr(10).join(
        step.get("run", "") for step in suite.get("steps", [])
    )

    documented = chr(10).join(documented_commands())
    for step in REQUIRED_STEPS:
        if step in ci_commands:
            assert step in documented, (
                f"CI runs {step!r} and the README does not tell a person "
                f"to. That asymmetry is exactly what shipped a repository "
                f"whose suite passed on the machine and failed for the "
                f"first human to clone it."
            )


def test_the_documented_fixture_command_produces_a_usable_guard(tmp_path) -> None:
    """Run the documented step, check what it makes.

    The text naming a script proves nothing; the script has to produce
    a fingerprint file the guard accepts, or the reader still gets a
    run that exits non-zero with nothing failing.
    """
    import importlib.util
    import json

    from test_no_contamination import REQUIRED_GROUPS

    commands = documented_commands()
    named = [c for c in commands if "ci_fixture.py" in c]
    assert named, "no documented command builds the fixture"

    # The path the README tells the reader to run, resolved from the
    # command text rather than spelled again here.
    match = re.search(r"(tools/\S*ci_fixture\.py)", named[0])
    assert match, named[0]
    script = REPO / match.group(1)
    assert script.is_file(), f"the README names {script}, which does not exist"

    spec = importlib.util.spec_from_file_location("_documented_fixture", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    scratch = REPO / ".documented-setup-check"
    scratch.mkdir(exist_ok=True)
    output = scratch / "fingerprints.json"
    try:
        module.build(output=output, directory=scratch)
        data = json.loads(output.read_text(encoding="utf-8"))
    finally:
        shutil.rmtree(scratch, ignore_errors=True)

    missing = [g for g in REQUIRED_GROUPS if g not in {e["group"] for e in data["entries"]}]
    assert not missing, (
        f"the documented fixture command produces no {missing}, so a "
        f"reader following the README still gets skipped guard tests"
    )


def test_the_dev_extra_the_readme_names_exists() -> None:
    """`pip install -e ".[dev]"` has to have something to install."""
    import tomllib

    pyproject = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    extras = pyproject.get("project", {}).get("optional-dependencies", {})
    assert "dev" in extras, (
        "the README tells a reader to install the dev extra and pyproject "
        "declares no such extra"
    )
    assert any("pytest" in requirement for requirement in extras["dev"]), (
        "the dev extra does not include pytest, so the documented steps "
        "cannot end in a passing suite"
    )


def test_the_expected_result_is_stated_and_is_a_real_expectation() -> None:
    """A reader needs to know what success looks like.

    Without a number, "it printed some failures" and "it printed none"
    look equally like success to someone who has never seen it pass.
    """
    text = README.read_text(encoding="utf-8")
    body = re.split(r"^## ", text.split(SECTION, 1)[1], maxsplit=1, flags=re.M)[0]
    assert re.search(r"\d{3,} passed", body), (
        "the section does not say what a passing run looks like"
    )
    assert "exit 0" in body or "exit code 0" in body


def test_the_extractor_reads_the_section_and_not_the_page() -> None:
    """The control.

    An extractor that returns every fenced command on the page is
    satisfied by the `docker compose` block and says nothing about the
    section this module is about. One that returns nothing passes every
    membership test vacuously.
    """
    constructed = (
        "# Title\n\n"
        "```bash\npip install -e \".[dev]\"\n```\n\n"
        "## Running the tests\n\n"
        "Some prose naming pytest in passing.\n\n"
        "```bash\n# a comment mentioning pytest\npython tools/x.py\npytest\n```\n\n"
        "## Something else\n\n"
        "```bash\ndocker compose up -d\n```\n"
    )
    found = documented_commands(constructed)
    assert found == ["python tools/x.py", "pytest"], found

    # Above the heading, so not part of the documented path.
    assert not any("pip install" in c for c in found)
    # After the next heading, so not part of it either.
    assert not any("docker" in c for c in found)
    # A comment naming a step does not count as the step.
    assert not any(c.startswith("#") for c in found)

    assert documented_commands("# a page with no such section\n") == []
