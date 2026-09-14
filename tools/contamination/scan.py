"""Scan the repository for contaminated content.

Reads the fingerprint file produced by `fingerprint.py` and slides a
window over every tracked file, hashing each n-word run and comparing.
Reports the file and line of a match and never the matching text -- if
it did, a failing build would print the exact thing the guard exists to
keep out of the repository, into a log.

Run directly, or through `tests/test_no_contamination.py`.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
DEFAULT_FINGERPRINTS = REPO / "tools" / "contamination" / "fingerprints.json"

# Binary and generated files, which cannot meaningfully carry prose.
SKIP_SUFFIXES = {".png", ".jpg", ".jpeg", ".ico", ".woff", ".woff2", ".pyc", ".lock"}
SKIP_PARTS = {".git", "node_modules", ".venv", "__pycache__", "dist", ".pytest_cache"}

# The guard itself, and anything whose whole job is to describe the
# guard, would otherwise match its own patterns.
SELF = {
    "tools/contamination/scan.py",
    "tools/contamination/fingerprint.py",
    "tools/contamination/fingerprints.json",
}


@dataclass(frozen=True)
class Match:
    path: str
    line: int
    group: str
    kind: str


def _normalise_tokens(text: str) -> list[tuple[str, int]]:
    """Words with the line they came from, folded the same way as the generator."""
    out: list[tuple[str, int]] = []
    for line_number, line in enumerate(text.splitlines(), start=1):
        for word in re.sub(r"[^a-z0-9 ]+", " ", line.lower()).split():
            out.append((word, line_number))
    return out


def tracked_files() -> list[Path]:
    result = subprocess.run(
        ["git", "-C", str(REPO), "ls-files"], capture_output=True, text=True
    )
    if result.returncode != 0:
        return []
    return [REPO / line for line in result.stdout.splitlines() if line]


def scan_text(text: str, data: dict) -> list[Match]:
    salt: str = data["salt"]
    by_length: dict[int, dict[str, str]] = {}
    exact: dict[str, str] = {}
    for entry in data["entries"]:
        if entry.get("match") == "exact":
            exact[entry["digest"]] = entry["group"]
        else:
            by_length.setdefault(entry["words"], {})[entry["digest"]] = entry["group"]

    matches: list[Match] = []

    # Single tokens are symbols. Matched against uppercase runs in the
    # raw text, because a symbol appears uppercase wherever it appears
    # for real, and folding it to lowercase makes it collide with every
    # ordinary word of the same letters.
    if exact:
        for line_number, line in enumerate(text.splitlines(), start=1):
            for token in re.findall(r"\b[A-Z][A-Z0-9.]{1,7}\b", line):
                candidate = hmac.new(
                    salt.encode(), token.upper().encode(), hashlib.sha256
                ).hexdigest()
                group = exact.get(candidate)
                if group is not None:
                    matches.append(Match("", line_number, group, "symbol"))

    tokens = _normalise_tokens(text)
    words = [word for word, _ in tokens]
    for length, digests in by_length.items():
        if length <= 0 or length > len(words):
            continue
        for start in range(len(words) - length + 1):
            window = " ".join(words[start : start + length])
            candidate = hmac.new(
                salt.encode(), window.encode(), hashlib.sha256
            ).hexdigest()
            group = digests.get(candidate)
            if group is not None:
                matches.append(
                    Match("", tokens[start][1], group, f"phrase({length} words)")
                )

    for pattern in data.get("patterns", []):
        for line_number, line in enumerate(text.splitlines(), start=1):
            if re.search(pattern["pattern"], line, re.I):
                matches.append(Match("", line_number, pattern["name"], "format"))

    return matches


def scan_repository(data: dict, paths: list[Path] | None = None) -> list[Match]:
    found: list[Match] = []
    for path in paths if paths is not None else tracked_files():
        relative = path.relative_to(REPO).as_posix()
        if relative in SELF:
            continue
        if path.suffix.lower() in SKIP_SUFFIXES:
            continue
        if set(path.parts) & SKIP_PARTS:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for match in scan_text(text, data):
            found.append(
                Match(relative, match.line, match.group, match.kind)
            )
    return found


def load(path: Path = DEFAULT_FINGERPRINTS) -> dict | None:
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if not data.get("entries"):
        raise RuntimeError(
            f"{path} contains no fingerprints. A guard with nothing in it "
            f"approves everything. Regenerate it."
        )
    return data


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-f", "--fingerprints", type=Path, default=DEFAULT_FINGERPRINTS)
    args = parser.parse_args(argv)

    data = load(args.fingerprints)
    if data is None:
        print(
            f"No fingerprint file at {args.fingerprints}.\n"
            f"Generate one with:\n"
            f"  python tools/contamination/fingerprint.py <path-to-mock>",
            file=sys.stderr,
        )
        return 2

    matches = scan_repository(data)
    if not matches:
        print(f"clean: {len(data['entries'])} fingerprints, no matches")
        return 0

    print(f"CONTAMINATION: {len(matches)} match(es)", file=sys.stderr)
    for match in matches:
        # File, line, and which group it belongs to. Never the text.
        print(f"  {match.path}:{match.line}  [{match.group}] {match.kind}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
