"""Run this repository the way the first person to clone it will.

Every check in this suite runs inside an environment that already
works. That is the blind spot this tool exists for: continuous
integration built a contamination fixture before running the suite, the
README never said to, and the published repository's suite exited
non-zero for anyone who followed the page instead of the workflow. The
figure in the README was reproducible only on machines that already had
a file the README could not tell you how to make.

So this clones a ref into a throwaway directory, reads the commands out
of the README's own setup section, runs them in order, and reports what
a stranger gets. It asserts nothing about how the commands work -- it
runs whatever the page currently says.

    python tools/stranger.py                     # the published remote
    python tools/stranger.py --source .          # this working tree
    python tools/stranger.py --keep              # leave the clone behind

Exit status is the suite's. Run it before every push that changes the
README, the workflow, the dependency set, or anything a fresh
environment has to build.

The extractor below is the one tests/test_documented_setup.py asserts
against, so the commands checked there are the commands run here.
"""

from __future__ import annotations

import argparse
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SECTION = "## Running the tests"


def documented_commands(text: str) -> list[str]:
    """Every shell command in the README's test-running section.

    Fenced blocks under that heading and nowhere else, so a command
    mentioned in prose elsewhere does not count. Comment lines are
    dropped: a `#` line inside a fence is an explanation, and an
    explanation satisfying a check that reads it is this repository's
    most repeated defect.
    """
    if SECTION not in text:
        return []
    body = text.split(SECTION, 1)[1]
    body = re.split(r"^## ", body, maxsplit=1, flags=re.M)[0]

    commands: list[str] = []
    for block in re.findall(r"```(?:bash|sh)?\n(.*?)```", body, re.S):
        for line in block.splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                commands.append(line)
    return commands


def _remove(path: Path) -> bool:
    """Delete a throwaway tree, and say so if it could not be deleted.

    `ignore_errors=True` silently left a previous run's workspace in
    place, and the next clone then failed with "destination path
    already exists" -- a stale environment reported as a broken
    repository. A virtual environment on Windows holds read-only bits
    and, briefly, a locked executable, so one retry that clears the
    bits is worth making.
    """
    import os
    import stat

    def clear_readonly(func, target, _exc):
        os.chmod(target, stat.S_IWRITE)
        func(target)

    shutil.rmtree(path, onexc=clear_readonly)
    return not path.exists()


def _run(command: str, cwd: Path, python: Path) -> int:
    """Run one documented command, with `pip`/`python`/`pytest` bound.

    A stranger's `python` is whatever their shell resolves. Here it has
    to be the throwaway environment's, or the tool would measure the
    machine it runs on instead of the clone.
    """
    # `shlex`, not `split()`. A shell consumes the quotes in
    # `pip install -e ".[dev]"`; splitting on whitespace hands pip the
    # quotes as part of the argument and it answers that `".[dev]"` is
    # not a valid editable requirement -- a failure in the tool that
    # reads exactly like a failure in the documented command.
    parts = shlex.split(command, posix=True)
    if parts[0] in ("python", "python3"):
        parts = [str(python), *parts[1:]]
    elif parts[0] == "pip":
        parts = [str(python), "-m", "pip", *parts[1:]]
    elif parts[0] == "pytest":
        parts = [str(python), "-m", "pytest", *parts[1:]]

    print(f"\n$ {command}", flush=True)
    return subprocess.run(parts, cwd=cwd).returncode


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source",
        default="https://github.com/leonkuzmanovski2001-svg/ad-journal.git",
        help="what to clone: a URL, or a path for a local working tree",
    )
    parser.add_argument("--keep", action="store_true", help="leave the clone")
    arguments = parser.parse_args(argv)

    # Short, because a Windows clone into a deeply nested temporary path
    # fails with "Filename too long" and the failure looks like a
    # problem with the repository rather than with the path.
    workspace = Path(tempfile.gettempdir()) / "ad-journal-stranger"
    if workspace.exists() and not _remove(workspace):
        print(f"FAIL: {workspace} is left over and could not be removed")
        return 1

    print(f"cloning {arguments.source}")
    clone = subprocess.run(
        ["git", "clone", "--quiet", arguments.source, str(workspace)]
    )
    if clone.returncode != 0:
        return clone.returncode

    head = subprocess.run(
        ["git", "-C", str(workspace), "rev-parse", "HEAD"],
        capture_output=True, text=True,
    ).stdout.strip()
    print(f"at {head}")

    commands = documented_commands(
        (workspace / "README.md").read_text(encoding="utf-8")
    )
    if not commands:
        print(f"FAIL: the README has no commands under {SECTION!r}")
        return 1

    subprocess.run([sys.executable, "-m", "venv", str(workspace / ".venv")])
    python = workspace / ".venv" / "Scripts" / "python.exe"
    if not python.exists():
        python = workspace / ".venv" / "bin" / "python"

    status = 0
    for command in commands:
        status = _run(command, workspace, python)
        if status != 0:
            print(f"\nFAIL: `{command}` exited {status}")
            break
    else:
        print("\nevery documented command succeeded")

    if arguments.keep:
        print(f"clone left at {workspace}")
    elif not _remove(workspace):
        # The same trap at the other end: a workspace left behind here
        # is what made the next run fail at the clone.
        print(f"warning: {workspace} could not be removed")
    return status


if __name__ == "__main__":  # pragma: no cover -- exercised by running it
    raise SystemExit(main())
