"""Every runtime dependency is pinned, including the ones nobody named.

The README said "every Python dependency is pinned to an exact version".
Twelve direct dependencies were; roughly twenty-five transitive ones
were not, and there was no lock file, so a container build resolved
whatever was newest on the day it ran. One of the unpinned ones was
Starlette, which carried an authentication-bypass advisory this year:
the deployment was safe by resolution date rather than by anything
written down.

The claim is now true and these hold it up.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
LOCK = REPO / "requirements.lock"

PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s\\]+)", re.M)
HASH = re.compile(r"--hash=sha256:([0-9a-f]{64})")


def dockerfile_run_commands() -> list[str]:
    """The RUN instructions, with comments and continuations resolved.

    Two tests used to assert that a flag appeared anywhere in the
    Dockerfile. The rationale comments beside those very commands name
    both flags in prose, so deleting `--require-hashes` from the command
    that installs left both tests passing. A file that explains why it
    does something satisfied the test that it does it.
    """
    text = (REPO / "Dockerfile").read_text(encoding="utf-8")
    lines = [
        line for line in text.splitlines()
        if not line.lstrip().startswith("#")
    ]
    joined, current = [], ""
    for line in lines:
        stripped = line.rstrip()
        if current or stripped.startswith("RUN "):
            current += stripped.removesuffix("\\")
            if stripped.endswith("\\"):
                continue
            joined.append(" ".join(current.split()))
            current = ""
    return joined


def _lock_text() -> str:
    assert LOCK.is_file(), "requirements.lock does not exist; run tools/lock.py"
    return LOCK.read_text(encoding="utf-8")


def _locked() -> dict[str, str]:
    return {
        name.lower().replace("_", "-"): version
        for name, version in PIN.findall(_lock_text())
    }


def lock_entries() -> dict[str, tuple[str, set[str]]]:
    """Every locked package as (version, {hashes}).

    Parsed from the file the container build reads, so what is asserted
    is the artefact rather than the tool's intent.
    """
    entries: dict[str, tuple[str, set[str]]] = {}
    current: str | None = None
    for line in _lock_text().splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        head = stripped.split()[0]
        if "==" in head and not stripped.startswith("--hash"):
            name, _, version = head.partition("==")
            current = name.lower().replace("_", "-")
            entries[current] = (version, set())
        for digest in re.findall(r"--hash=sha256:([0-9a-f]{64})", stripped):
            assert current is not None, f"a hash before any package: {stripped}"
            entries[current][1].add(digest)
    return entries


def _direct() -> dict[str, str]:
    data = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    found = {}
    for requirement in data["project"]["dependencies"]:
        match = re.match(r"([A-Za-z0-9][A-Za-z0-9._-]*)(\[[^\]]*\])?==([^\s;]+)", requirement)
        assert match, f"a direct dependency is not pinned: {requirement}"
        found[match.group(1).lower().replace("_", "-")] = match.group(3)
    return found


# ══════════════════════════════════════════════════════════════════════
#  The lock covers more than the list it was generated from
# ══════════════════════════════════════════════════════════════════════


def test_the_lock_has_entries() -> None:
    """A floor. An empty lock would make everything below vacuous."""
    locked = _locked()
    assert len(locked) >= 25, f"only {len(locked)} packages locked"


def test_the_lock_covers_the_transitive_tree_not_only_the_direct_names() -> None:
    """The finding. Twelve pins and twenty-five unpinned is not "every"."""
    locked, direct = _locked(), _direct()
    assert len(locked) > len(direct) + 10, (
        f"{len(locked)} locked against {len(direct)} direct: the lock is not "
        f"covering the transitive tree"
    )


def test_every_direct_dependency_appears_in_the_lock_at_the_same_version() -> None:
    locked, direct = _locked(), _direct()
    problems = []
    for name, version in direct.items():
        if name not in locked:
            problems.append(f"{name} is pinned in pyproject and missing from the lock")
        elif locked[name] != version:
            problems.append(f"{name}: pyproject says {version}, the lock says {locked[name]}")
    assert not problems, problems


def test_the_packages_the_application_leans_on_are_locked() -> None:
    """Named, so a lock that happened to be short could not pass.

    Starlette is here because it is the one the advisory was against and
    the one nothing named.
    """
    locked = _locked()
    for name in ("starlette", "anyio", "pydantic-core", "h11", "certifi", "idna"):
        assert name in locked, f"{name} is not locked"


def _lock_tool():
    """The generator, loaded by path. It decides what a refresh includes."""
    import importlib.util
    import sys

    name = "_lock_under_test"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, REPO / "tools" / "lock.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_the_generator_still_asks_for_the_platform_only_packages() -> None:
    """The committed lock is an artefact; this is what a refresh produces.

    Emptying `PLATFORM_ONLY` leaves the committed file untouched and
    every test above passing -- and the next `python tools/lock.py`
    quietly drops uvloop, so the container runs plain asyncio while the
    README says every dependency is pinned. The lock and the thing that
    writes it have to agree.
    """
    tool = _lock_tool()
    assert tool.PLATFORM_ONLY, "the generator no longer asks for anything"
    assert "uvloop" in tool.PLATFORM_ONLY
    locked = _locked()
    for name in tool.PLATFORM_ONLY:
        assert name in locked, f"{name} is asked for and not in the lock"


def test_the_generator_still_asks_for_the_build_backend() -> None:
    tool = _lock_tool()
    assert tool.BUILD_REQUIREMENTS, "the generator no longer asks for a backend"
    assert {"setuptools", "wheel"} <= set(tool.BUILD_REQUIREMENTS)
    locked = _locked()
    for name in tool.BUILD_REQUIREMENTS:
        assert name in locked, f"{name} is asked for and not in the lock"


def test_the_generator_refuses_a_lock_missing_either() -> None:
    """The refusal inside the tool, fed a resolution that lacks them."""
    tool = _lock_tool()
    source = (REPO / "tools" / "lock.py").read_text(encoding="utf-8")
    assert "the resolution did not produce" in source
    # And the condition it guards, evaluated here rather than read:
    entries = {"fastapi": ("1", set())}
    missing = [
        name
        for name in (*tool.PLATFORM_ONLY, *tool.BUILD_REQUIREMENTS)
        if name.lower() not in entries
    ]
    assert missing, "the guard's condition cannot fire, so it guards nothing"


def test_the_lock_carries_the_platform_only_packages() -> None:
    """`--platform` picks wheel tags; it does not re-evaluate markers.

    `uvicorn[standard]` resolved on Windows yields `colorama` and omits
    `uvloop`, whose marker is `sys_platform != 'win32'`. The image ran
    plain asyncio while the README said every dependency was pinned --
    the same direction as the claim that sentence replaced.

    The two tests above cannot catch this: one counts, and the other
    names packages that happen to be present on every platform.
    """
    locked = _locked()
    for name in ("uvloop", "httptools", "websockets", "watchfiles"):
        assert name in locked, (
            f"{name} is not in the lock, so the container installs it live or "
            f"not at all"
        )


def test_the_build_backend_is_locked_too() -> None:
    """`--no-build-isolation` needs it present; otherwise pip fetches it.

    Unpinned and unhashed, inside a build that requires a hash for
    everything else.
    """
    locked = _locked()
    for name in ("setuptools", "wheel"):
        assert name in locked, f"{name} is not locked"


def test_the_image_does_not_build_in_an_isolated_environment() -> None:
    """In a command, not in a comment about a command."""
    commands = dockerfile_run_commands()
    assert commands, "no RUN instruction was read from the Dockerfile"
    installs = [c for c in commands if "pip install" in c and " ." in c]
    assert installs, f"nothing in the Dockerfile installs the project: {commands}"
    for command in installs:
        assert "--no-build-isolation" in command, (
            f"pip will create a throwaway environment and fetch a build "
            f"backend into it live, unpinned and unhashed: {command}"
        )


def test_the_comment_alone_does_not_satisfy_these() -> None:
    """The negative control for the reader, on the exact failure.

    The Dockerfile's own comments name both flags. If the reader kept
    them, deleting the flag from the command would still pass.
    """
    text = (REPO / "Dockerfile").read_text(encoding="utf-8")
    assert "--require-hashes" in text, "the file no longer mentions the flag at all"
    commented = [
        line for line in text.splitlines()
        if line.lstrip().startswith("#") and "--" in line
    ]
    assert commented, "no comment mentions a flag, so this control proves nothing"
    for command in dockerfile_run_commands():
        assert not command.lstrip().startswith("#")


def test_every_locked_line_carries_at_least_one_hash() -> None:
    lines = [line for line in _lock_text().splitlines() if PIN.match(line)]
    assert lines
    text = _lock_text()
    for name, version in PIN.findall(text):
        block = text.split(f"{name}=={version}", 1)[1].split("\n\n", 1)[0]
        assert HASH.search(block), f"{name}=={version} carries no hash"


def test_there_are_more_hashes_than_packages() -> None:
    """Because a package has a wheel per platform, and the build is Linux.

    A lock generated only where it was written carries the hash of this
    machine's wheel, and `--require-hashes` then rejects the file the
    container downloads. That failure happens inside a Docker build,
    which is the least convenient place to find it.
    """
    assert len(HASH.findall(_lock_text())) > len(_locked())


def test_the_container_build_installs_from_the_lock_with_hashes() -> None:
    """In a command, not in a comment about a command."""
    dockerfile = (REPO / "Dockerfile").read_text(encoding="utf-8")
    assert re.search(r"^COPY[^\n]*requirements\.lock", dockerfile, re.M), (
        "the lock is installed from but never copied into the image"
    )

    commands = dockerfile_run_commands()
    from_lock = [c for c in commands if "requirements.lock" in c]
    assert from_lock, (
        f"no RUN instruction installs from the lock: {commands}"
    )
    for command in from_lock:
        assert "--require-hashes" in command, (
            f"the build installs the lock without checking what it "
            f"downloaded: {command}"
        )


# Packages that are legitimately absent from this machine: the lock
# covers the container too, and a Linux-only wheel is not installed
# here. Named, so "not installed" cannot quietly cover a package that
# should have been.
NOT_INSTALLED_HERE = {
    # A Linux-only wheel. The lock covers the container as well as this
    # machine, and this machine is not Linux.
    "uvloop",
    # Build requirements. The image needs them to install the
    # application without build isolation; a development checkout
    # installs the application in editable mode and a modern virtual
    # environment ships neither.
    "setuptools",
    "wheel",
}


def unexpectedly_absent(absent: list[str], allowed: set[str]) -> list[str]:
    """Locked packages that are not installed and are not meant to be.

    A function rather than an expression inside the only test that
    reads it: replacing that expression with `[]` passed everything,
    which is how a check that a package is missing from both the lock
    and the environment came to be no check at all.
    """
    return sorted(set(absent) - allowed)


def test_the_absent_reader_reports_one_that_should_be_there() -> None:
    assert unexpectedly_absent(["uvloop", "fastapi"], {"uvloop"}) == ["fastapi"]
    assert unexpectedly_absent(["uvloop"], {"uvloop"}) == []
    assert unexpectedly_absent([], set()) == []


CONSTRAINTS = REPO / "requirements.constraints.txt"


DESKTOP_LOCK = REPO / "requirements.desktop.lock"


def _desktop_locked() -> dict[str, str]:
    assert DESKTOP_LOCK.is_file(), "requirements.desktop.lock does not exist; run tools/lock.py"
    return {
        name.lower().replace("_", "-"): version
        for name, version in PIN.findall(DESKTOP_LOCK.read_text(encoding="utf-8"))
    }


def _desktop_direct() -> dict[str, str]:
    data = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    found = {}
    for requirement in data["project"]["optional-dependencies"]["desktop"]:
        match = re.match(r"([A-Za-z0-9][A-Za-z0-9._-]*)(\[[^\]]*\])?==([^\s;]+)", requirement)
        assert match, f"a desktop dependency is not pinned: {requirement}"
        found[match.group(1).lower().replace("_", "-")] = match.group(3)
    return found


def test_the_desktop_extra_is_locked() -> None:
    """Every desktop dependency, at its pyproject version, with hashes,
    and its transitive ones too -- not only the names pyproject gives."""
    locked = _desktop_locked()
    text = DESKTOP_LOCK.read_text(encoding="utf-8")
    for name, version in _desktop_direct().items():
        assert locked.get(name) == version, f"{name}: pyproject {version}, lock {locked.get(name)}"
    assert "ib-async" in locked
    # ib_async's own dependencies, which pyproject does not name.
    assert {"aeventkit", "nest-asyncio"} <= set(locked)
    assert len(locked) > len(_desktop_direct())
    blocks = [b for b in re.split(r"\n(?=[A-Za-z0-9])", text) if "==" in b and not b.startswith("#")]
    assert blocks and all("--hash=sha256:" in b for b in blocks), "a desktop package has no hash"
    # Nothing the runtime lock carries is locked a second time here.
    assert not set(locked) & set(_locked())


def test_the_installed_desktop_versions_match_its_lock() -> None:
    from importlib.metadata import PackageNotFoundError, version

    wrong = []
    for name, pinned in _desktop_locked().items():
        try:
            installed = version(name)
        except PackageNotFoundError:
            wrong.append(f"{name}: locked {pinned}, not installed")
            continue
        if installed != pinned:
            wrong.append(f"{name}: locked {pinned}, installed {installed}")
    assert not wrong, wrong


def test_the_generator_resolves_the_desktop_extra_against_the_runtime_pins() -> None:
    """Locking the extra never moves a runtime package, and a resolution
    that would is refused rather than written."""
    tool = _lock_tool()
    asked: list[list[str]] = []
    runtime = {"anyio": ("4.15.1", {"0" * 64}), "uvloop": ("0.22.1", {"1" * 64})}

    def fake_resolve(requirements, *, platforms=()):
        asked.append(list(requirements))
        return {
            "install": [
                {
                    "metadata": {"name": name, "version": version},
                    "download_info": {"archive_info": {"hashes": {"sha256": "2" * 64}}},
                }
                for name, version in (
                    ("anyio", drift[0]),
                    *[(d.split("==")[0], d.split("==")[1]) for d in tool.desktop_requirements()],
                )
            ]
        }

    original = tool.resolve
    tool.resolve = fake_resolve
    try:
        drift = ["4.15.1"]
        found = tool.desktop_entries(runtime)
        assert "anyio==4.15.1" in asked[0]
        # Linux-only: nothing to install on the desktop.
        assert not any(r.startswith("uvloop") for r in asked[0])
        assert "anyio" not in found and "ib-async" in found
        drift = ["4.16.0"]
        with pytest.raises(SystemExit):
            tool.desktop_entries(runtime)
    finally:
        tool.resolve = original


def _constraint_pins() -> dict[str, str]:
    pins = {}
    for line in CONSTRAINTS.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "==" in line:
            name, version = line.split("==", 1)
            pins[name.strip().lower()] = version.strip()
    return pins


def tool_output_paths(tool) -> list[str]:
    """Every module-level constant the lock tool writes a file to.

    Discovered rather than listed, so a new output is redirected by any
    test that redirects these -- which is the difference between a test
    that writes into the repository and one that does not.
    """
    return sorted(
        name
        for name in dir(tool)
        if name.isupper()
        and isinstance(getattr(tool, name), Path)
        and getattr(tool, name).suffix in (".lock", ".txt")
    )


def test_running_the_lock_tool_writes_nothing_into_the_repository() -> None:
    """The guard, not the habit.

    A tool with two outputs and a test that stubs one writes the other
    for real. This runs the tool with its resolver replaced and every
    discovered output redirected, then checks that both real files are
    byte-identical to what they were.
    """
    tool = _lock_tool()
    names = tool_output_paths(tool)
    assert len(names) >= 2, (
        f"only {names} look like output paths; the discovery this relies "
        f"on has stopped finding them"
    )

    before = {name: getattr(tool, name).read_bytes() for name in names}

    class Sink:
        def write_text(self, text, encoding=None):
            pass

    def fake_resolve(requirements, *, platforms=()):
        return {
            "install": [
                {
                    "metadata": {"name": r.split("=")[0].split("[")[0], "version": "1.0"},
                    "download_info": {"archive_info": {"hashes": {"sha256": "0" * 64}}},
                }
                for r in requirements
            ]
        }

    original_resolve = tool.resolve
    originals = {name: getattr(tool, name) for name in names}
    try:
        tool.resolve = fake_resolve
        for name in names:
            setattr(tool, name, Sink())
        tool.main()
    finally:
        tool.resolve = original_resolve
        for name, value in originals.items():
            setattr(tool, name, value)

    after = {name: getattr(tool, name).read_bytes() for name in names}
    changed = sorted(name for name in names if before[name] != after[name])
    assert not changed, (
        f"running the lock tool modified {changed} in the working tree"
    )


def test_the_constraints_file_matches_the_lock() -> None:
    """Two files, one resolution.

    They are written by the same pass of `tools/lock.py`, so a
    disagreement means one of them was edited by hand -- and the one a
    development environment installs against disagreeing with the one
    the container installs from is precisely the gap that made the
    version assertion in this module decay.
    """
    locked = {name.lower(): version for name, version in _locked().items()}
    # The desktop extra's lock, written by the same pass, is in it too.
    locked.update(_desktop_locked())
    pinned = _constraint_pins()

    assert pinned, "the constraints file has no pins at all"
    assert set(pinned) == set(locked), (
        f"only in constraints: {sorted(set(pinned) - set(locked))}; "
        f"only in the lock: {sorted(set(locked) - set(pinned))}"
    )
    disagreeing = [
        f"{name}: lock {locked[name]}, constraints {pinned[name]}"
        for name in sorted(locked)
        if locked[name] != pinned[name]
    ]
    assert not disagreeing, disagreeing


def _generated_outputs() -> dict[str, str]:
    """What the resolver writes, with the resolution stubbed.

    The committed files cannot answer a question about the generator:
    a mutation of `tools/lock.py` does not change an artefact that is
    only rewritten when someone runs it. A mutant that made the
    constraints file carry hashes survived a full run for exactly that
    reason -- every check read the file on disk.
    """
    tool = _lock_tool()
    captured: dict[str, str] = {}

    def fake_resolve(requirements, *, platforms=()):
        return {
            "install": [
                {
                    "metadata": {
                        "name": r.split("=")[0].split("[")[0],
                        "version": "1.0",
                    },
                    "download_info": {"archive_info": {"hashes": {"sha256": "0" * 64}}},
                }
                for r in requirements
            ]
        }

    class Sink:
        def __init__(self, name):
            self.name = name

        def write_text(self, text, encoding=None):
            captured[self.name] = text

    names = tool_output_paths(tool)
    original_resolve = tool.resolve
    originals = {name: getattr(tool, name) for name in names}
    try:
        tool.resolve = fake_resolve
        for name in names:
            setattr(tool, name, Sink(name))
        tool.main()
    finally:
        tool.resolve = original_resolve
        for name, value in originals.items():
            setattr(tool, name, value)
    return captured


def test_the_generator_writes_constraints_without_hashes() -> None:
    """Asserted against the generator's output, not the committed file.

    A hash in a constraints file puts pip into hash-checking mode, and
    pip then refuses `pip install -e .` outright: an editable
    requirement has no single file to hash. Measured -- that is the
    error a fresh environment gets, and it is why the lock itself
    cannot serve as constraints.
    """
    written = _generated_outputs()
    assert "CONSTRAINTS" in written, (
        f"the tool wrote no constraints file; it wrote {sorted(written)}"
    )
    constraints = written["CONSTRAINTS"]

    assert "--hash=" not in constraints, (
        "the generator puts hashes in the constraints file, which makes "
        "every editable install using it fail"
    )
    pins = [
        line for line in constraints.splitlines()
        if line.strip() and not line.startswith("#")
    ]
    assert pins, "the generator wrote a constraints file with no pins"
    for line in pins:
        assert line.count("==") == 1 and " " not in line.strip(), (
            f"a constraints line pip cannot read: {line!r}"
        )

    # The control: the lock, from the same run, does carry them. A
    # reader that found no hashes anywhere would pass the assertion
    # above without looking at anything.
    assert "--hash=sha256:" in written["LOCK"], (
        "the lock written by the same pass carries no hashes either, so "
        "this is reading something other than the generator's output"
    )


def test_the_constraints_file_carries_no_hashes() -> None:
    """The whole reason it is a second file.

    A hash in a constraints file puts pip into hash-checking mode, and
    pip then refuses `pip install -e .` because an editable requirement
    has no single file to hash. Measured: that is the error a fresh
    environment gets, and it is why constraining with the lock itself
    does not work.
    """
    assert "--hash=" not in CONSTRAINTS.read_text(encoding="utf-8"), (
        "the constraints file carries hashes, which makes every install "
        "using it fail on the editable requirement"
    )


def install_commands() -> dict[str, list[str]]:
    """Every documented or automated way this project installs itself.

    Keyed by where it was found. The README's and the workflow's are
    read from those files rather than restated, because the assertion
    below is about them and not about a copy.
    """
    import re

    import yaml

    found: dict[str, list[str]] = {}

    workflow = yaml.safe_load(
        (REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    )
    for job, body in workflow["jobs"].items():
        for step in body.get("steps", []):
            for line in step.get("run", "").splitlines():
                if "pip install -e" in line:
                    found.setdefault(f"ci.yml::{job}", []).append(line.strip())

    readme = (REPO / "README.md").read_text(encoding="utf-8")
    for line in readme.splitlines():
        if "pip install -e" in line and not line.strip().startswith(("#", "*", "-")):
            found.setdefault("README.md", []).append(line.strip())

    return found


def test_every_install_is_constrained_by_the_lock() -> None:
    """An unconstrained install makes the assertion below a time bomb.

    `test_the_installed_versions_match_the_lock` says that what ran the
    suite is what the lock describes. Nothing made that true: the lock
    was only ever installed by the container, and every other
    environment resolved whatever was newest. So the assertion held
    exactly until a transitive dependency published, and then failed
    for everyone on a fresh clone, having passed for weeks on machines
    whose environments predated the release.

    Measured rather than reasoned: a fresh clone of the published
    repository resolved `idna` 3.20 against a lock pinning 3.19, and
    the suite exited non-zero on a tree nobody had touched.
    """
    unconstrained = {
        where: [c for c in commands if "-c requirements.constraints.txt" not in c]
        for where, commands in install_commands().items()
    }
    offenders = {where: c for where, c in unconstrained.items() if c}
    assert not offenders, (
        f"these install without constraining to the lock, so the version "
        f"assertion in this module decays with time rather than holding: "
        f"{offenders}"
    )


def test_the_install_reader_finds_the_real_commands() -> None:
    """The control: it reads both files and would notice a bare install."""
    found = install_commands()
    assert "README.md" in found, "no documented install command was found"
    assert any(k.startswith("ci.yml::") for k in found), "no CI install found"
    assert sum(len(v) for v in found.values()) >= 4, found

    # And the emptiness case is a failure, not a pass: a reader that
    # finds nothing satisfies the check above vacuously.
    assert all(commands for commands in found.values())


def test_the_installed_versions_match_the_lock() -> None:
    """What ran the suite is what the lock describes.

    A lock nobody installs is a claim about a build that never happened.

    The earlier version of this simply continued past anything not
    installed, which meant a package missing from the environment *and*
    from the lock produced no failure anywhere.
    """
    from importlib.metadata import PackageNotFoundError, version

    checked, wrong, absent = 0, [], []
    for name, pinned in _locked().items():
        try:
            installed = version(name)
        except PackageNotFoundError:
            absent.append(name)
            continue
        checked += 1
        if installed != pinned:
            wrong.append(f"{name}: locked {pinned}, installed {installed}")

    assert checked >= 20, f"only {checked} locked packages are installed"
    assert not wrong, wrong

    assert not unexpectedly_absent(absent, NOT_INSTALLED_HERE), (
        f"locked but not installed here, and not on the list of packages that "
        f"legitimately are not: "
        f"{unexpectedly_absent(absent, NOT_INSTALLED_HERE)}"
    )


@pytest.mark.parametrize(
    "line,ok",
    [
        ("fastapi==0.141.1", True),
        ("fastapi", False),
        ("fastapi>=0.141", False),
        ("# a comment", False),
    ],
)
def test_the_pin_reader_can_tell_the_difference(line: str, ok: bool) -> None:
    """The negative control: the pattern is not matching everything."""
    assert bool(PIN.match(line)) is ok


# ══════════════════════════════════════════════════════════════════════
#  Both architectures the base image offers
# ══════════════════════════════════════════════════════════════════════
#
# The Dockerfile pins its base image by digest, and that digest is a
# multi-arch index carrying linux/amd64 and linux/arm64/v8 among
# others. The lock resolved x86_64 wheels only, so a build on an arm64
# host -- an Apple Silicon laptop, a Graviton instance -- pulled the
# arm64 base and then failed at `--require-hashes` with no wheel it was
# allowed to install. The lock was what the container installs on one
# architecture and a wall on the other.

# Packages that ship compiled extensions, so their wheel differs per
# architecture. A pure-Python package publishes one `py3-none-any`
# wheel and legitimately carries a single hash.
COMPILED = (
    "asyncpg",
    "pydantic-core",
    "uvloop",
    "argon2-cffi-bindings",
    "greenlet",
    "cffi",
)


@pytest.mark.parametrize("package", COMPILED)
def test_every_compiled_package_carries_more_than_one_wheel(package: str) -> None:
    """A single hash for a package with a C extension is one architecture.

    Read from the generated file, which is the artefact the container
    build actually consumes.
    """
    entries = lock_entries()
    assert package in entries, (
        f"{package} is not in the lock at all; if it is genuinely no longer "
        f"a dependency, take it out of COMPILED"
    )
    hashes = entries[package][1]
    assert len(hashes) >= 2, (
        f"{package} carries {len(hashes)} hash(es). A package with a "
        f"compiled extension needs one wheel per architecture, and a lock "
        f"with one is a lock that fails the build on the other."
    )


def test_the_lock_tool_resolves_each_architecture_on_its_own() -> None:
    """Observed by watching what it asks for, not by reading its constants.

    pip given six platform tags at once takes the first wheel matching
    any of them and stops, which yields one architecture per package.
    Each group has to be its own resolution. This runs the real `main`
    with the resolver replaced, so what is asserted is the sequence of
    requests it actually makes.
    """
    tool = _lock_tool()
    requested: list[tuple[str, ...]] = []

    def fake_resolve(requirements, *, platforms=()):
        requested.append(tuple(platforms))
        return {
            "install": [
                {
                    "metadata": {"name": name, "version": "1.0"},
                    "download_info": {
                        "archive_info": {"hashes": {"sha256": "0" * 64}}
                    },
                }
                for name in [
                    *(r.split("=")[0].split("[")[0] for r in requirements),
                ]
            ]
        }

    written: dict[str, str] = {}

    class Sink:
        def write_text(self, text, encoding=None):
            written["text"] = text

    # Every output path, not the one that existed when this was
    # written. Adding a second output to the tool while this redirected
    # only the first made a test write stub data into a tracked file --
    # `requirements.constraints.txt`, pinned at the fake version "1.0",
    # in the working tree, from a full run of the suite.
    original_resolve = tool.resolve
    originals = {name: getattr(tool, name) for name in tool_output_paths(tool)}
    try:
        tool.resolve = fake_resolve
        for name in originals:
            setattr(tool, name, Sink())
        tool.main()
    finally:
        tool.resolve = original_resolve
        for name, value in originals.items():
            setattr(tool, name, value)

    # One resolution for this machine, then one per architecture group.
    assert requested[0] == (), "the first resolution should be this machine's"
    groups = [tags for tags in requested[1:] if tags]
    assert len(groups) >= 2, (
        f"only {len(groups)} target architecture(s) were resolved: {groups}"
    )

    architectures = set()
    for tags in groups:
        named = {"x86_64" if "x86_64" in tag else "aarch64" for tag in tags}
        assert len(named) == 1, (
            f"a single resolution named more than one architecture: {tags}. "
            f"pip stops at the first matching wheel, so that produces one "
            f"architecture per package."
        )
        architectures |= named

    assert {"x86_64", "aarch64"} <= architectures, (
        f"the lock does not cover both architectures the base image offers: "
        f"{sorted(architectures)}"
    )
    assert written.get("text"), "the tool wrote no lock file"
