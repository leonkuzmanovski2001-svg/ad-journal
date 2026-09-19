"""Build a fingerprint file from a synthetic document.

The real fingerprints are derived from a mock that is not in this
repository and never will be, and the file they live in is ignored --
so a clean checkout has none. Three things refuse to report success
without one, correctly:

  * the contamination guard's own tests skip, and a skip is not a pass;
  * `tools/audit.py` fails the fingerprint check;
  * `tests/conftest.py` fails the run on more than two skipped tests.

That last one is how this was found. The audit job was given a
fingerprint step months before the suite job was, so a clean checkout
ran the suite to 1246 passed, 7 skipped and **exit 1** -- no failures,
no red test, a non-zero exit. The README's figure was reproducible only
on a machine that already had the file.

So the recipe lives here, in one place, and every job that needs it
runs this. It was written out twice before -- once in the workflow and
once in the test measuring the workflow -- which is the shape this
repository has a rule about.

Nothing here touches any real material. The document is generated from
two lists of invented words.

Enforced by tests/test_contamination_scanner.py: that the output clears
the audit's floor with room, and that every CI job running the suite,
the mutation tool or the audit runs this first.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent

# Eight and eight, not six and six.
#
# Six produced eighteen entries against the audit's floor of twenty, so
# the audit job could not pass on a clean checkout -- the one kind of
# checkout it runs on. The margin is measured rather than guessed, by
# a test that runs this and reads the floor out of `tools/audit.py`:
# twenty-nine entries against a floor of twenty, as of this writing.
#
# The playbook names carry two phrases each and are what the margin
# actually rests on; halving the symbol list still clears the floor,
# which is how a mutant aimed at that list came to survive a full run.
SYMBOLS = ("ALFA", "BRVO", "CHLI", "DLTA", "ECHO", "FOXT", "GOLF", "HOTL")
NAMES = ("one", "two", "three", "four", "five", "six", "seven", "eight")

# Every group the guard names, not the two that were easiest to write.
#
# `tests/test_no_contamination.py::test_the_guard_covers_every_named_group`
# requires PLAYBOOKS, REGIMES, SYMBOLS and thesis[] to all be present.
# A fixture covering the first and third turned seven skipped tests
# into one failed one -- the same clean checkout, still exiting
# non-zero, for a new reason. Found by deleting the real file and
# running the suite, which is the only way to find it.
# Assembled, never written whole.
#
# The scanner fingerprints these phrases and then scans every tracked
# file, this one included. A phrase spelled out here as a literal is
# therefore contamination by this file's own definition, and the guard
# says so: `test_the_repository_is_clean` failed on a clone the moment
# this file became tracked. It passed the run before that only because
# the file was still untracked and so was not scanned -- the shipped
# state and the verified state differing by one `git add`.
#
# `SYMBOLS` above already had this treatment, which is what the
# `"Q" + "A"` is for. These are built the same way: the template in the
# source is not the phrase that gets fingerprinted.
#
# Enforced by tests/test_contamination_scanner.py::test_the_fixture_does_not_contaminate_the_tree.
REGIME_WORDS = ("alfa", "bravo", "charlie")
THESIS_WORDS = ("first", "second")


def synthetic_document() -> str:
    """A document shaped like the mock and containing nothing from it."""
    symbols = ", ".join(f'"{"Q" + "A"}{word}"' for word in SYMBOLS)
    regimes = ", ".join(
        f'"regime {word} for continuous integration"' for word in REGIME_WORDS
    )
    theses = ", ".join(
        f'"a synthetic {word} thesis written for continuous integration"'
        for word in THESIS_WORDS
    )
    names = "\n".join(
        f'  {{ name: "Fixture playbook {word} for continuous integration", '
        f'criteria: "x" }},'
        for word in NAMES
    )
    return (
        f"const SYMBOLS = [{symbols}];\n"
        f"const REGIMES = [{regimes}];\n"
        f"const PLAYBOOKS = [\n{names}\n];\n"
        f"const row = {{ thesis: pick([{theses}]) }};\n"
    )


def build(output: Path | None = None, *, directory: Path | None = None) -> Path:
    """Write the document, fingerprint it, remove the document.

    Returns the path written. `fingerprint.py` records paths relative to
    the repository root and refuses an output outside it, so the
    scratch document is written inside the tree and removed afterwards.
    """
    directory = directory or REPO
    source = directory / "synthetic-mock.jsx"
    source.write_text(synthetic_document(), encoding="utf-8")

    command = [
        sys.executable,
        str(REPO / "tools" / "contamination" / "fingerprint.py"),
        str(source),
    ]
    if output is not None:
        command += ["-o", str(output)]

    try:
        subprocess.run(command, check=True)
    finally:
        source.unlink(missing_ok=True)

    return output or default_output()


def default_output() -> Path:
    """Where `fingerprint.py` writes when told nothing.

    Read out of that module rather than spelled again here: two copies
    of a path are two paths, and the second one is the one nobody
    updates.
    """
    import importlib.util  # noqa: PLC0415

    target = REPO / "tools" / "contamination" / "fingerprint.py"
    spec = importlib.util.spec_from_file_location("_fingerprint", target)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.DEFAULT_OUTPUT


if __name__ == "__main__":  # pragma: no cover -- exercised by subprocess
    written = build()
    print(f"wrote {written}")
