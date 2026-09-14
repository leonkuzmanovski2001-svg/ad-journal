"""The hostile fixture has to reach the code as the shape it names.

Three rounds of work went into making test inputs contain characters a
person might actually type. An audit then found the whole exercise
proved less than it appeared to, for one reason: the values were
interpolated with `!r`.

`f"[parameters: ({value!r},)]"` writes a newline as the two characters
backslash and `n`. So `hostile_variants()`'s "newline" and "carriage
return" cases were fed to the redaction pattern as escape sequences and
never as line breaks -- and a line break is precisely what the pattern
is anchored on. The fixture built to stop a blacklist being tested only
on friendly input was itself only ever tested on friendly input.

Measured, not assumed
---------------------

`!r` is not wrong everywhere, and removing it everywhere would make one
test *less* faithful. SQLAlchemy renders its own parameter block with
`repr`, so a newline in a bound value really does appear there as
backslash-`n`; a test of that block that interpolated raw would be
testing a string SQLAlchemy never produces.

Where a value reaches text raw, with real line breaks, is the driver's
own message. PostgreSQL writes

    DETAIL:  Key (n)=(first-part
    LEAKCANARY) already exists.

with an actual newline inside the value. That was verified against a
real server, and it is the path this module exercises shape by shape.

So the rule is not "never use repr". It is: **every hostile shape has
to reach a pattern raw somewhere**, and any use of `repr` on a hostile
value has to be one of a small number of places where repr is what the
system genuinely emits.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from ad_journal.errors import redact_sql_from
from hostile import hostile_variants

TESTS = Path(__file__).resolve().parent


# ══════════════════════════════════════════════════════════════════════
#  The defeat itself, demonstrated
# ══════════════════════════════════════════════════════════════════════


def test_repr_turns_a_line_break_into_two_ordinary_characters() -> None:
    """Why the fixture's newline case was never tested.

    Not a statement about style: this is the mechanism that made three
    rounds of hostile-input work prove less than it read as proving.
    """
    value = "first line\nsecond line"
    through_repr = f"{value!r}"

    assert "\n" in value
    assert "\n" not in through_repr, (
        "repr no longer escapes a newline, so this note is stale"
    )
    assert chr(92) + "n" in through_repr


def test_the_pattern_behaves_differently_on_the_two_forms() -> None:
    """And the difference is the whole point.

    A line-anchored rule cannot be tripped by a value whose newline has
    been turned into backslash-n; it can be tripped by the raw one. A
    test that only ever supplied the escaped form could not have found
    the truncation an audit found.
    """
    stop = "Traceback (most recent call last):"
    raw = f"DETAIL:  Key (n)=(before\n{stop}\nLEAKCANARY) already exists.\n"
    escaped = f"DETAIL:  Key (n)=({'before' + chr(92) + 'n' + stop})\n"

    # The escaped form is one physical line; the raw form is three.
    assert len(escaped.splitlines()) == 1
    assert len(raw.splitlines()) == 3


# ══════════════════════════════════════════════════════════════════════
#  Every shape, raw, through the shape of message a driver emits
# ══════════════════════════════════════════════════════════════════════

CANARY_AFTER = "LEAKCANARY-after-the-value"


@pytest.mark.parametrize(
    "name,value", hostile_variants(), ids=[n for n, _ in hostile_variants()]
)
def test_every_hostile_shape_reaches_the_driver_rule_raw(name: str, value: str) -> None:
    """The value goes in unescaped, as PostgreSQL writes it.

    A canary is placed after the value inside the same `DETAIL` block.
    If a shape ends the match early, the canary is what survives -- and
    the canary stands for the rest of the row.
    """
    text = (
        'duplicate key value violates unique constraint "playbooks_name_key"\n'
        f"DETAIL:  Key (name)=({value}) already exists, {CANARY_AFTER}.\n"
    )

    # The shape arrived as itself.
    #
    # Without this the test passes whether the value went in raw or
    # through repr -- an escaped newline makes the block one line, which
    # the rule removes easily, so reverting to `!r` makes the test
    # *easier* and nothing fails. That is how the defeat survived three
    # rounds, and a mutation run found the revert surviving again.
    assert value in text, (
        f"the {name} shape was transformed on its way into the text, so "
        f"this test is not feeding what it says it feeds"
    )
    if "\n" in value or "\r" in value:
        assert len(text.splitlines()) > 2, (
            f"the {name} shape carries a line break and the text is still "
            f"two lines, so the break was escaped rather than written"
        )

    cleaned = redact_sql_from(text)
    assert CANARY_AFTER not in cleaned, (
        f"the {name} shape ended the driver rule early and everything after "
        f"it reached the caller:\n{cleaned[:400]}"
    )


@pytest.mark.parametrize(
    "name,value", hostile_variants(), ids=[n for n, _ in hostile_variants()]
)
def test_every_hostile_shape_reaches_the_parameters_rule_raw(
    name: str, value: str
) -> None:
    """The same, for the `[SQL: ...] [parameters: ...]` block.

    SQLAlchemy reprs the values inside that block, so this is not the
    shape it emits -- it is the shape anything else emits when it
    formats a statement into a log line by hand, which is ordinary.
    """
    text = (
        "(sqlite3.IntegrityError) UNIQUE constraint failed: playbooks.name\n"
        "[SQL: INSERT INTO playbooks (name) VALUES (?)]\n"
        f"[parameters: ({value}, {CANARY_AFTER})]\n"
        "(Background on this error at: https://sqlalche.me/e/20/gkpj)"
    )

    assert value in text, (
        f"the {name} shape was transformed on its way into the text"
    )
    if "\n" in value or "\r" in value:
        assert len(text.splitlines()) > 4, (
            f"the {name} shape carries a line break and it was escaped"
        )

    cleaned = redact_sql_from(text)
    assert CANARY_AFTER not in cleaned, (
        f"the {name} shape ended the parameters rule early:\n{cleaned[:400]}"
    )


# ══════════════════════════════════════════════════════════════════════
#  The guard, so this does not come back with the next fixture
# ══════════════════════════════════════════════════════════════════════
#
# A scan rather than a behavioural check, deliberately. What is being
# guarded against is a way of writing a test, and no amount of running
# the suite reveals it -- that is exactly how it survived three rounds.
# The behavioural half is the two tests at the top of this module, which
# show the mechanism; this half stops it recurring.

# Names that are or carry a hostile fixture value.
HOSTILE_NAMES = ("hostile", "canary", "poison", "leak")

# Where repr is what the system genuinely emits, with the reason. Each
# entry is (file, symbol) and needs a sentence in REPR_REASONS.
# Pinned by tests/test_suite_integrity.py, which reads this literal:
# an assertion against the name of a bound moves with the bound.
MAX_REPR_EXCEPTIONS = 6

REPR_IS_FAITHFUL = {
    ("test_log_redaction.py", "value"),
    ("test_log_redaction.py", "HOSTILE_CANARY"),
}

REPR_REASONS = {
    "test_log_redaction.py": (
        "SQLAlchemy renders its own `[parameters: ...]` block with repr, "
        "verified against a real engine: a newline in a bound value appears "
        "there as backslash-n and not as a line break. Interpolating raw "
        "would test a string SQLAlchemy never produces. The raw forms are "
        "covered shape by shape in this module instead."
    ),
}


def repr_uses() -> list[tuple[str, int, str]]:
    """Every `{x!r}` and `repr(x)` in the suite touching a hostile value."""
    found: list[tuple[str, int, str]] = []
    for path in sorted(TESTS.rglob("test_*.py")):
        if path.name == Path(__file__).name:
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:  # pragma: no cover -- a broken test file
            continue
        for node in ast.walk(tree):
            target = None

            # `f"{x!r}"`
            if isinstance(node, ast.FormattedValue) and node.conversion == ord("r"):
                target = node.value

            # `"%r" % x` and `"%r" % (x, y)`. The guard looked only for
            # f-strings and `repr()`, so four other routes to the same
            # escaping were invisible -- and the whole point of the
            # guard is that a hostile shape arrives as itself.
            elif (
                isinstance(node, ast.BinOp)
                and isinstance(node.op, ast.Mod)
                and isinstance(node.left, ast.Constant)
                and isinstance(node.left.value, str)
                and "%r" in node.left.value
            ):
                target = node.right

            # `"{!r}".format(x)` and `"{0!r}".format(x)`
            elif (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "format"
                and isinstance(node.func.value, ast.Constant)
                and isinstance(node.func.value.value, str)
                and "!r" in node.func.value.value
                and node.args
            ):
                target = node.args[0]

            # `ascii(x)`, which is `repr` with non-ASCII escaped too --
            # strictly worse here, since the fixture is deliberately
            # non-ASCII.
            elif (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "ascii"
                and node.args
            ):
                target = node.args[0]

            # `json.dumps(x)`, which escapes a newline to backslash-n
            # exactly as repr does.
            elif (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "dumps"
                and node.args
            ):
                target = node.args[0]

            elif (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "repr"
                and node.args
            ):
                target = node.args[0]
            if target is None:
                continue
            for inner in ast.walk(target):
                name = None
                if isinstance(inner, ast.Name):
                    name = inner.id
                elif isinstance(inner, ast.Attribute):
                    name = inner.attr
                if name and _is_hostile(path, name):
                    found.append((path.name, node.lineno, name))
                    break
    return found


def _is_hostile(path: Path, name: str) -> bool:
    """Whether `name` in this file is or holds a hostile fixture value.

    Three ways a name can carry one: it says so, a parametrisation
    binds it from `hostile_variants()`, or a `for` loop does. The loop
    case was missing, and a loop is the obvious way to write the next
    version of exactly the test this guards.
    """
    lowered = name.lower()
    if any(word in lowered for word in HOSTILE_NAMES):
        return True
    source = path.read_text(encoding="utf-8")
    if "hostile_variants()" not in source and "HOSTILE" not in source:
        return False
    return name in _parametrised_names(source) or name in _loop_names(source)


def _loop_names(source: str) -> set[str]:
    """Names a `for` loop binds from a hostile source.

    `for name, value in hostile_variants():` binds `value` at runtime,
    so nothing about the name itself says it is hostile.
    """
    names: set[str] = set()
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if not isinstance(node, (ast.For, ast.AsyncFor)):
            continue
        iterated = ast.dump(node.iter)
        if "hostile_variants" not in iterated and "HOSTILE" not in iterated:
            continue
        for bound in ast.walk(node.target):
            if isinstance(bound, ast.Name):
                names.add(bound.id)
    return names


def _parametrised_names(source: str) -> set[str]:
    """Argument names a `hostile_variants()` parametrisation binds."""
    names: set[str] = set()
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if not any(
            isinstance(a, ast.Call)
            and isinstance(a.func, ast.Name)
            and a.func.id == "hostile_variants"
            for a in node.args
        ):
            continue
        for argument in node.args:
            if isinstance(argument, ast.Constant) and isinstance(argument.value, str):
                names.update(part.strip() for part in argument.value.split(","))
    return {n for n in names if n}


def unjustified_repr_uses() -> list[tuple[str, int, str]]:
    """Repr uses of a hostile value that are not on the faithful list.

    Extracted so the check and its control call the same function.
    They each had their own copy of the filter, so mutating the one in
    the check left the control passing -- and the mutant that makes the
    filter accept everything survived.
    """
    return [
        (file, line, name)
        for file, line, name in repr_uses()
        if (file, name) not in REPR_IS_FAITHFUL
    ]


def test_no_hostile_value_is_interpolated_through_repr() -> None:
    """The defeat, guarded.

    A hostile value written with `!r` reaches the code under test as an
    escape sequence, so the shape the fixture is named for never
    arrives. Anything not on the faithful list is a test that believes
    it is exercising a hostile shape and is not.
    """
    unjustified = unjustified_repr_uses()
    assert not unjustified, (
        "these interpolate a hostile value through repr, so the shape never "
        "reaches the code as itself:\n"
        + "\n".join(f"  {f}:{line}  {n}" for f, line, n in unjustified)
        + "\nEither interpolate raw, or add it to REPR_IS_FAITHFUL with a "
        "reason in REPR_REASONS saying what really emits repr there."
    )


def test_the_scan_finds_something() -> None:
    """The control.

    A scan that matched nothing would pass the test above no matter how
    the suite was written. The justified cases are exactly what it
    should still be finding.
    """
    assert repr_uses(), (
        "the scan found no repr of any hostile value anywhere, which means "
        "it has stopped working rather than that the suite is clean"
    )


def test_every_faithful_exception_carries_a_reason() -> None:
    """An allowance without a reason is a defeat with permission."""
    for file, _symbol in REPR_IS_FAITHFUL:
        assert file in REPR_REASONS, f"{file} is excused with no reason given"
        assert len(REPR_REASONS[file].split()) >= 20, (
            f"the reason for {file} is too thin to check"
        )


def test_the_faithful_list_is_short() -> None:
    """Past a handful this stops being an exception and becomes the rule."""
    assert len(REPR_IS_FAITHFUL) <= MAX_REPR_EXCEPTIONS, (
        f"{len(REPR_IS_FAITHFUL)} repr uses are excused. The fixture exists "
        f"so that hostile shapes reach the code; a long list of exceptions "
        f"means they mostly do not."
    )


def test_every_faithful_entry_is_still_there() -> None:
    """A stale allowance widens what can slip through unnoticed."""
    live = {(file, name) for file, _line, name in repr_uses()}
    stale = REPR_IS_FAITHFUL - live
    assert not stale, (
        f"these are excused and no longer occur, so the allowance is only "
        f"making room for the next one: {sorted(stale)}"
    )


# ══════════════════════════════════════════════════════════════════════
#  Every driver line the rule names, not just DETAIL
# ══════════════════════════════════════════════════════════════════════
#
# The rule covers DETAIL, HINT, CONTEXT, STATEMENT and LOCATION.
# Narrowing it to DETAIL alone survived a full mutation run: every test
# fed a `DETAIL:` line, so the other four were named in the pattern and
# exercised by nothing.
#
# PostgreSQL uses all of them. `CONTEXT:` carries the PL/pgSQL call
# stack of a failing trigger, and `STATEMENT:` carries the statement
# the server was running -- which, for an insert, contains the row.

DRIVER_LINES = ("DETAIL", "HINT", "CONTEXT", "STATEMENT", "LOCATION")


@pytest.mark.parametrize("marker", DRIVER_LINES)
def test_every_driver_line_the_rule_names_is_removed(marker: str) -> None:
    """One at a time, so a failure says which marker stopped being covered."""
    value = "a thesis someone typed"
    text = (
        'duplicate key value violates unique constraint "uq_playbooks_name"\n'
        f"{marker}:  {value} {CANARY_AFTER}\n"
    )
    cleaned = redact_sql_from(text)
    assert CANARY_AFTER not in cleaned, (
        f"a {marker}: line reached the caller intact. PostgreSQL uses all "
        f"five of these, and STATEMENT carries the statement the server "
        f"was running -- which for an insert is the row.\n{cleaned}"
    )
    assert "uq_playbooks_name" in cleaned, (
        "the primary line was removed too; it names the constraint and is "
        "what an operator needs"
    )


@pytest.mark.parametrize("marker", DRIVER_LINES)
def test_a_driver_line_carrying_a_hostile_value_is_removed(marker: str) -> None:
    """The same, with a value that has broken a pattern before."""
    value = "Breakout [tight]\nsecond line 50% {x}"
    text = (
        'duplicate key value violates unique constraint "uq_playbooks_name"\n'
        f"{marker}:  Key (name)=({value}) already exists, {CANARY_AFTER}.\n"
    )
    assert value in text
    assert CANARY_AFTER not in redact_sql_from(text), marker


def test_an_unnamed_marker_is_left_alone() -> None:
    """The control: the rule removes what it names, not every line."""
    text = "NOTICE:  an ordinary server notice worth keeping\n"
    assert redact_sql_from(text) == text


def test_the_guard_reports_an_unjustified_use(tmp_path) -> None:
    """The filter rejects something, which nothing asserted.

    `if (file, name) not in REPR_IS_FAITHFUL` mutated to `if False`
    yields an empty list, so the assertion passes and every repr of a
    hostile value is waved through. A mutation run found that
    surviving: the scan was tested for finding things, and the filter
    for nothing at all.

    A file is planted in the suite directory, because the scan reads
    that directory -- then removed.
    """
    planted = TESTS / ("test_" + "unjustified_repr_control" + ".py")
    planted.write_text(
        "HOSTILE_VALUE = 'x'\n\n\n"
        "def test_planted():\n"
        "    assert f'{HOSTILE_VALUE!r}'\n",
        encoding="utf-8",
    )
    try:
        uses = repr_uses()
        assert any(file == planted.name for file, _line, _name in uses), (
            "the scan did not see a planted repr of a hostile value"
        )
        unjustified = unjustified_repr_uses()
        assert any(file == planted.name for file, _line, _name in unjustified), (
            "the planted use was filtered out as justified, so the filter "
            "accepts anything and the guard reports nothing"
        )
    finally:
        planted.unlink()


def test_the_guard_still_accepts_the_justified_ones(tmp_path) -> None:
    """The control: the filter is not simply rejecting everything."""
    assert not unjustified_repr_uses()
    assert repr_uses(), "there is nothing for the filter to accept"


@pytest.mark.parametrize(
    "line",
    [
        'x = f"{HOSTILE_VALUE!r}"',
        'x = "%r" % HOSTILE_VALUE',
        'x = "%s %r" % (other, HOSTILE_VALUE)',
        'x = "{!r}".format(HOSTILE_VALUE)',
        'x = "{0!r}".format(HOSTILE_VALUE)',
        "x = ascii(HOSTILE_VALUE)",
        "x = json.dumps(HOSTILE_VALUE)",
        "x = repr(HOSTILE_VALUE)",
    ],
)
def test_every_route_to_repr_is_seen(line: str) -> None:
    """Five routes were invisible to this guard, and each escapes a newline.

    `%r`, `.format(!r)`, `ascii()` and `json.dumps()` all turn a line
    break into backslash-n exactly as `repr` does, and `ascii()` also
    escapes the non-ASCII characters the fixture carries on purpose.
    A guard that watches one spelling is a guard against one spelling.
    """
    planted = TESTS / ("test_" + "route_control" + ".py")
    planted.write_text(
        "import json\n\nHOSTILE_VALUE = 'x'\nother = 'y'\n\n\n"
        f"def test_planted():\n    {line}\n    assert x is not None\n",
        encoding="utf-8",
    )
    try:
        seen = [file for file, _line, _name in repr_uses()]
        assert planted.name in seen, (
            f"this route reaches repr and the guard does not see it: {line}"
        )
    finally:
        planted.unlink()


def test_a_loop_bound_hostile_value_is_seen() -> None:
    """The name says nothing; the loop is what makes it hostile.

    `for name, value in hostile_variants():` binds `value` at runtime,
    and writing the next version of one of these tests as a loop rather
    than a parametrisation is the obvious thing to do.
    """
    planted = TESTS / ("test_" + "loop_control" + ".py")
    planted.write_text(
        "from hostile import hostile_variants\n\n\n"
        "def test_planted():\n"
        "    for label, thing in hostile_variants():\n"
        "        rendered = f'{thing!r}'\n"
        "        assert rendered\n",
        encoding="utf-8",
    )
    try:
        seen = [file for file, _line, _name in repr_uses()]
        assert planted.name in seen, (
            "a loop-bound hostile value reached repr unseen"
        )
    finally:
        planted.unlink()


def test_an_ordinary_repr_is_not_flagged() -> None:
    """The control for all of the above: it is not flagging every repr."""
    planted = TESTS / ("test_" + "innocent_control" + ".py")
    planted.write_text(
        "def test_planted():\n"
        "    count = 3\n"
        "    assert f'{count!r}'\n",
        encoding="utf-8",
    )
    try:
        seen = [file for file, _line, _name in repr_uses()]
        assert planted.name not in seen, (
            "an ordinary repr of a number was flagged, so the guard will "
            "report things that are not the problem"
        )
    finally:
        planted.unlink()
