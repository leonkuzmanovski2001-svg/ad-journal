"""The default stand-in for user data. Plain text is the special case.

An audit found that a `]` in any bound parameter truncated the log
redaction and sent every remaining value to disk verbatim. A playbook
named `Breakout [tight]` was enough -- ordinary user data, no attacker
anywhere.

It survived seven hundred and fifty-six tests and a hundred and two
mutants because every canary in the suite was bracket-free. The tests
proved the filter was reached. None proved it worked on anything a
person might actually type.

So the rule this module exists for: **a test input standing in for user
data contains hostile characters by default.** Reach for `PLAIN` only
when a test is about something else and the characters would obscure
it, and say why.

Nothing here is exotic. Every character in `HOSTILE` appears in text a
person writes: brackets in a setup name, an apostrophe in a note, a
newline in a thesis, a per-cent sign in a target, an em dash and an
accent from a keyboard's default layout.
"""

from __future__ import annotations

# One string, carrying every shape that has ever broken something here
# or is likely to next.
#
#   ]  [   closed the redaction pattern early
#   '  "   quoting, and SQL literals
#   \n     SQLAlchemy pretty-prints long statements across lines
#   \      escape handling in every regex that touches this
#   %      logging's own format string, and SQL LIKE
#   {}     str.format and f-string interpolation
#   <>&    markup, if any of this is ever rendered unescaped
#   —é     non-ASCII, which `secrets.compare_digest` refused outright
HOSTILE = (
    "Breakout [tight] — 50% retest, \"naïve\" café; "
    "don't {format} <me> \\ or ]] leave [[ me\nsecond line"
)

# The same, shortened, where a long value would be unreadable in a
# failure message but the characters still matter.
HOSTILE_SHORT = "a]b['c\"d\\e%f{g}h<i>\nj"

# A canary: distinctive enough that finding it anywhere is unambiguous,
# and hostile by construction.
CANARY = f"CANARY-{HOSTILE_SHORT}-CANARY"

# Reach for this only when the characters would obscure what a test is
# about, and say why in the test.
PLAIN = "an ordinary value with no awkward characters"


def hostile_variants() -> list[tuple[str, str]]:
    """(name, value) for parametrising a test across one shape at a time.

    A single combined string proves a pattern survives everything at
    once; these say which shape broke it when one does.
    """
    return [
        ("closing bracket", "value]with]brackets"),
        ("opening bracket", "value[with[brackets"),
        ("both brackets", "[]][[]"),
        ("single quote", "it's a value"),
        ("double quote", 'a "quoted" value'),
        ("newline", "first line\nsecond line"),
        ("carriage return", "first\r\nsecond"),
        ("backslash", r"a\\value\with\slashes"),
        ("per-cent", "100% of a %s value"),
        ("braces", "a {value} with {braces}"),
        ("angle brackets", "<script>not markup</script>"),
        ("non-ascii", "naïve café — 東京"),
        ("sql-ish", "'; DROP TABLE playbooks; --"),
        ("null-ish", "a\x0bvertical\x0ctab"),
        ("long", "x" * 4000),
    ]
