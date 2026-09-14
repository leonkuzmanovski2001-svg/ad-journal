# Fixtures

Hand-authored broker payloads used by the test suite.

Everything in this directory is invented. No file here is derived from,
sampled from, or lightly edited out of a real broker statement.

The parent `.gitignore` denies `fixtures/*` wholesale and re-admits only
this file. A fixture that is safe to publish is added with an explicit
negation for that one filename, so admitting a file is a visible line
in the diff rather than something a broad pattern lets through.

## Rules for anything added here

Each rule below is enforced by `tests/test_fixture_content.py`, which
also asserts that this list and the checks it runs are the same list. A
rule stated here and enforced nowhere fails the suite, and so does a
check with no rule written down for it.

- **symbols are from the reserved set** — see `tests/fixture_symbols.py`.
  Real listed tickers are rejected even when the surrounding data is
  invented, because a real ticker in a public repository says something
  about the author regardless of what the numbers say.
- **account references are placeholders** — never a real account
  number, and never the right shape for one.
- **identifiers are visibly invented** — every attribute whose name ends
  in `id` or `ref` carries the `ZZ` marker, so no execution, order,
  trade, contract or permanent id can be mistaken for one a broker
  issued.
- **nothing is shaped like an account number** — a letter followed by
  seven digits, anywhere in the file, whether or not it is in an
  attribute anyone thought to check.
- **prices are round** — a multiple of ten cents, at most two decimal
  places.
- **quantities are small** — no more than 100.
- **dates are in the synthetic window** — 2030 or later, with no
  relation to any real trading activity.
