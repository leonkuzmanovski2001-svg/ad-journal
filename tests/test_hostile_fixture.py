"""The default test input has to stay hostile.

A `]` in a bound parameter truncated the log redaction and sent every
remaining value to disk. It survived seven hundred tests and a hundred
mutants because every canary in the suite was bracket-free: they proved
the filter was reached and none proved it worked.

The rule that came out of that is in `tests/hostile.py` -- a test input
standing in for user data carries hostile characters by default. An
honest mutation run then found the rule had no enforcement: replacing
`HOSTILE_SHORT` with `"abcdefghij"` passed every test in the suite. The
suite could drift back to bracket-free canaries without a single
failure, which is exactly the condition that produced the leak.

So the fixture's content is pinned here, character class by character
class, and each class names what it broke.
"""

from __future__ import annotations

import pytest

from hostile import CANARY, HOSTILE, HOSTILE_SHORT, PLAIN, hostile_variants

# Each class, and the thing it has broken or would break. Kept as a
# table so a failure says which character went missing rather than
# "the string changed".
REQUIRED = {
    "closing bracket": "]",
    "opening bracket": "[",
    "single quote": "'",
    "double quote": '"',
    "backslash": "\\",
    "per-cent sign": "%",
    "opening brace": "{",
    "closing brace": "}",
    "less than": "<",
    "greater than": ">",
}

WHY = {
    "closing bracket": "closed the redaction pattern early; this is the leak",
    "opening bracket": "the other half of the same shape",
    "single quote": "SQL literals, and repr()",
    "double quote": "quoting in JSON and in a shell",
    "backslash": "escape handling in every regex that touches this",
    "per-cent sign": "logging's own format string, and SQL LIKE",
    "opening brace": "str.format and f-string interpolation",
    "closing brace": "the other half of the same shape",
    "less than": "markup, if any of this is rendered unescaped",
    "greater than": "the other half of the same shape",
}


@pytest.mark.parametrize("name,character", sorted(REQUIRED.items()))
def test_the_long_form_carries_every_class(name: str, character: str) -> None:
    assert character in HOSTILE, (
        f"HOSTILE no longer contains a {name} ({character!r}): {WHY[name]}"
    )


@pytest.mark.parametrize("name,character", sorted(REQUIRED.items()))
def test_the_short_form_carries_every_class(name: str, character: str) -> None:
    """The short form is what the canary is built from, so it matters most."""
    assert character in HOSTILE_SHORT, (
        f"HOSTILE_SHORT no longer contains a {name} ({character!r}): "
        f"{WHY[name]}. Every redaction canary is built from this."
    )


def test_both_forms_carry_a_newline() -> None:
    """SQLAlchemy pretty-prints long statements across lines."""
    assert "\n" in HOSTILE
    assert "\n" in HOSTILE_SHORT


def test_the_long_form_carries_non_ascii() -> None:
    """`secrets.compare_digest` refused a non-ASCII str outright."""
    assert any(ord(character) > 127 for character in HOSTILE), (
        "HOSTILE is pure ASCII; a non-ASCII value has already caused an "
        "unhandled 500 in this application"
    )


def test_the_canary_is_built_from_the_hostile_form() -> None:
    """Not a separate plain string that could drift away from it."""
    assert HOSTILE_SHORT in CANARY
    assert CANARY != f"CANARY-{PLAIN}-CANARY"
    for name, character in REQUIRED.items():
        assert character in CANARY, f"the canary lost its {name}"


def test_the_plain_form_really_is_plain() -> None:
    """The control: `PLAIN` is the exception, and is recognisably not this."""
    assert not any(character in PLAIN for character in REQUIRED.values())
    assert "\n" not in PLAIN


def test_the_variants_cover_every_class_one_at_a_time() -> None:
    """A combined string proves a pattern survives everything at once.

    The variants say which shape broke it when one does, so a gap in
    them is a failure nobody can diagnose.
    """
    names = {name for name, _ in hostile_variants()}
    assert len(names) >= 12, f"only {len(names)} variants"
    for expected in (
        "closing bracket", "opening bracket", "single quote", "double quote",
        "newline", "backslash", "per-cent", "braces", "non-ascii",
    ):
        assert any(expected in name for name in names), (
            f"no variant covers {expected!r}"
        )


def test_the_variants_carry_what_their_names_say() -> None:
    """A variant named for a character has to contain it."""
    for name, value in hostile_variants():
        if name == "closing bracket":
            assert "]" in value
        elif name == "opening bracket":
            assert "[" in value
        elif name == "single quote":
            assert "'" in value
        elif name == "double quote":
            assert '"' in value
        elif name == "newline":
            assert "\n" in value
        elif name == "backslash":
            assert "\\" in value
        elif name == "non-ascii":
            assert any(ord(character) > 127 for character in value)


def test_a_neutered_fixture_would_be_caught() -> None:
    """The negative control, on the exact substitution that survived.

    `HOSTILE_SHORT = "abcdefghij"` passed every test in the suite. It
    fails here, on ten separate character classes.
    """
    neutered = "abcdefghij"
    missing = [name for name, character in REQUIRED.items() if character not in neutered]
    assert len(missing) == len(REQUIRED), (
        "the neutered string somehow satisfies a class, so this control is "
        "not proving what it claims"
    )
