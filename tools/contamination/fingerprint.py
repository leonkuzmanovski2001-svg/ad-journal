"""Generate contamination fingerprints from the source mock.

The guard lives in this repository. The fingerprints do not.

The material being guarded against is the author's real strategies,
their real entry criteria, and the symbols they actually trade. Writing
any of that into a test so the test can grep for it would put the exact
content into the repository the guard exists to keep it out of. So this
generator reads the mock, hashes what it finds, and writes the digests
to a file that `.gitignore` denies.

The digests are keyed HMACs, not bare hashes. A bare SHA-256 of a
four-letter symbol is recoverable by anyone with a ticker list and a
second of CPU time; keyed with a salt that is generated locally and
never committed, it is not recoverable at all. The salt lives in the
same ignored file, so the whole artefact is worthless to anyone who
does not already have the mock.

Regenerate with:

    python tools/contamination/fingerprint.py path/to/mock.jsx
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import re
import secrets
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
DEFAULT_OUTPUT = REPO / "tools" / "contamination" / "fingerprints.json"

# Arrays in the mock whose contents must never reach this repository.
# Named by their JavaScript identifiers, which say nothing about what
# they contain.
STRING_ARRAYS = ("REGIMES", "SYMBOLS")
OBJECT_ARRAYS = ("PLAYBOOKS", "DEFAULT_PBS")
# Keys inside those objects that hold prose worth fingerprinting.
OBJECT_KEYS = ("name", "criteria", "entry", "entryCriteria", "description", "note")
# Inline pools of prose.
INLINE_POOLS = ("thesis", "lesson")


def normalise(text: str) -> str:
    """Fold away everything that is not the words themselves.

    So that re-typing a strategy name with different capitalisation,
    different punctuation, or an extra space still matches.
    """
    lowered = text.lower()
    stripped = re.sub(r"[^a-z0-9 ]+", " ", lowered)
    return " ".join(stripped.split())


def digest(salt: str, phrase: str) -> str:
    return hmac.new(salt.encode(), normalise(phrase).encode(), hashlib.sha256).hexdigest()


def exact_digest(salt: str, token: str) -> str:
    """For single tokens, which are matched case-sensitively.

    A one-word fingerprint folded to lowercase collides with ordinary
    English: a four-letter symbol is also a word in a config file, a
    package name, or a comment. Matching the uppercase form instead
    means a symbol in a fixture -- where symbols are always uppercase --
    is caught, while `build_meta` is not.
    """
    return hmac.new(salt.encode(), token.strip().upper().encode(), hashlib.sha256).hexdigest()


def _string_array(source: str, identifier: str) -> list[str]:
    match = re.search(rf"const\s+{identifier}\s*=\s*\[(.*?)\]", source, re.S)
    if not match:
        return []
    return re.findall(r'"([^"]+)"|\'([^\']+)\'', match.group(1)) and [
        a or b for a, b in re.findall(r'"([^"]*)"|\'([^\']*)\'', match.group(1)) if a or b
    ]


def _object_array(source: str, identifier: str) -> list[str]:
    match = re.search(rf"const\s+{identifier}\s*=\s*\[(.*?)\n\];", source, re.S)
    if not match:
        match = re.search(rf"const\s+{identifier}\s*=\s*\[(.*?)\];", source, re.S)
    if not match:
        return []
    body = match.group(1)
    found: list[str] = []
    for key in OBJECT_KEYS:
        for a, b in re.findall(rf'{key}\s*:\s*(?:"([^"]*)"|\'([^\']*)\')', body):
            value = a or b
            if value:
                found.append(value)
    return found


def _inline_pool(source: str, key: str) -> list[str]:
    """`thesis: pick([...])` and friends."""
    found: list[str] = []
    for match in re.finditer(rf"{key}\s*:\s*pick\(\[(.*?)\]\)", source, re.S):
        for a, b in re.findall(r'"([^"]*)"|\'([^\']*)\'', match.group(1)):
            value = a or b
            if value:
                found.append(value)
    return found


def collect(source: str) -> dict[str, list[str]]:
    collected: dict[str, list[str]] = {}
    for identifier in STRING_ARRAYS:
        values = _string_array(source, identifier)
        if values:
            collected[identifier] = values
    for identifier in OBJECT_ARRAYS:
        values = _object_array(source, identifier)
        if values:
            collected[identifier] = values
    for key in INLINE_POOLS:
        values = _inline_pool(source, key)
        if values:
            collected[f"{key}[]"] = values
    return collected


# Formats rather than values. A gamma note is a shape, not a phrase, so
# it is matched by pattern -- and a pattern gives nothing away.
FORMAT_PATTERNS = [
    {
        "name": "gamma_note",
        "pattern": r"\bflip\s+\d{2,5}\s*,\s*wall\s+\d{2,5}\b",
        "why": "the mock's gexNote format",
    },
    {
        "name": "signal_reference",
        "pattern": r"\bnightly\s+\d{4}-\d{2}\b",
        "why": "the mock's external signal reference format",
    },
]


def build(source: str, *, salt: str | None = None) -> dict:
    salt = salt or secrets.token_hex(32)
    collected = collect(source)

    entries: list[dict] = []
    for group, values in collected.items():
        for value in values:
            words = normalise(value)
            if not words:
                continue
            count = len(words.split())
            entries.append(
                {
                    # The group name is a JavaScript identifier and says
                    # nothing about the content.
                    "group": group,
                    "words": count,
                    # Single tokens are symbols, matched case-sensitively.
                    # Phrases are prose, matched folded.
                    "match": "exact" if count == 1 else "folded",
                    "digest": (
                        exact_digest(salt, value) if count == 1 else digest(salt, value)
                    ),
                }
            )

    return {
        "version": 1,
        "salt": salt,
        "note": (
            "Generated artefact. Never commit this file. It is denied by "
            ".gitignore and the repository hygiene tests assert that."
        ),
        "entries": entries,
        "patterns": FORMAT_PATTERNS,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mock", type=Path, help="path to the source mock")
    parser.add_argument("-o", "--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args(argv)

    if not args.mock.is_file():
        print(f"no such file: {args.mock}", file=sys.stderr)
        return 1

    source = args.mock.read_text(encoding="utf-8")
    data = build(source)

    counts: dict[str, int] = {}
    for entry in data["entries"]:
        counts[entry["group"]] = counts.get(entry["group"], 0) + 1

    if not data["entries"]:
        print(
            "Extracted nothing. Either the mock's structure changed or the "
            "identifiers moved. Refusing to write an empty fingerprint file, "
            "because a guard with nothing in it approves everything.",
            file=sys.stderr,
        )
        return 1

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(data, indent=2), encoding="utf-8")

    # Counts only. Never the content.
    print(f"wrote {args.output.relative_to(REPO)}")
    for group in sorted(counts):
        print(f"  {group:<16} {counts[group]} phrase(s)")
    print(f"  {'patterns':<16} {len(data['patterns'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
