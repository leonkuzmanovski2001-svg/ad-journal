# ad-journal

A single-user, self-hosted trading journal for Interactive Brokers.

It pulls executions from the IBKR Flex Web Service and pairs them with
intent recorded **before** the trade and a review written after.

The pre-trade intent is sealed the moment the first matching fill
arrives and can never be edited afterwards. That is the point of the
application: an intent you can revise once you know the outcome is not
evidence of anything. Sealing is enforced server-side — at the route,
in the ORM session, and by a database trigger — because a disabled form
field is not enforcement.

## Status

The backend, the API and the interface are built and tested. Container
images and the compose deployment are in place. See **Verification** for
what has been executed and what has not.

## Requirements

- Python 3.12+
- Node 22+ (frontend build only)
- Docker and Docker Compose (production; optional for development)

## Getting started

```bash
cp .env.example .env
```

Fill in `.env`. At minimum you need `SESSION_SECRET`, `APP_PASSWORD_HASH`
and `SYNC_SECRET` before the application will start.

```bash
python -c "import secrets; print(secrets.token_urlsafe(64))"
```

Generate a separate value for `SESSION_SECRET` and for `SYNC_SECRET`.
`APP_PASSWORD_HASH` is an argon2id hash, not a password. The application
refuses to start if `SESSION_SECRET` and `APP_PASSWORD_HASH` hold the
same value.

## Running the tests

Three steps, and the third fails without the second.

```bash
pip install -e ".[dev]" -c requirements.constraints.txt
python tools/contamination/ci_fixture.py
pytest
```

Expect `1264 passed, 2 skipped` and exit 0. Anything else is a bug in
this repository, not in your machine.

The middle step is the one that is easy to miss and impossible to skip.
The contamination guard is fingerprinted against a source design that
is not in this repository and never will be, so a fresh clone has no
fingerprint file. The guard's tests then skip -- and `tests/conftest.py`
fails any run with more than two skipped tests, because a skip is not a
pass. The result is a suite that exits non-zero with nothing failing.
`ci_fixture.py` builds a fingerprint file from a synthetic document
containing nothing real, which is enough to make the machinery run.

That was the state this repository shipped in. Continuous integration
built the fixture and a person following this page had no way to, so
the suite passed on the machine and failed for the first human to clone
it. What fixed it was running the documented steps in a fresh clone of
the published remote and reading the exit code.

Enforced by tests/test_documented_setup.py, which extracts the commands
from this section and runs them, and by
tests/test_contamination_scanner.py::test_every_job_that_runs_the_suite_builds_fingerprints
for the CI half.

`-c requirements.constraints.txt` is not decoration. The lock pins the runtime
dependencies the container installs, and `tests/test_dependency_lock.py`
asserts that what ran the suite is what the lock describes -- a lock
nobody installs being a claim about a build that never happened. Without
the constraint, a plain install resolves whatever is newest and that
assertion fails the first time any transitive dependency publishes a
release. It did: a fresh clone resolved `idna` 3.20 against a lock
pinning 3.19, on a repository whose suite had been green for weeks.

It is a separate file from the lock because pip enters hash-checking
mode as soon as a constraint carries a hash, and then refuses `-e .`
outright -- an editable requirement has no single file to hash. The lock
cannot be installed directly either: it covers the container as well and
names a Linux-only wheel with no environment marker. So `tools/lock.py`
writes the same resolution twice, once with hashes for the container and
once without for this. Both come from one pass and cannot disagree.

If you have the source design, the guard can additionally be run
against the real material -- see *The contamination guard* below.

## Environment

Every variable below appears in `.env.example`, and every variable in
`.env.example` appears below. `tests/test_repo_hygiene.py` diffs the two
in both directions.

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `APP_ENV` | no | `production` | `development` or `production`. **`development` publishes `/docs`, `/redoc` and `/openapi.json`, none of which are authenticated.** Also selects the logging format. |
| `APP_PORT` | no | `8000` | Host port the API is published on. Bound to loopback by compose. |
| `LOG_LEVEL` | no | `info` | Standard Python log level name. |
| `ALLOW_INSECURE_LOCAL` | no | `0` | Set to `1` on a machine nothing else can reach. Governs **four** things: `SESSION_SECRET`, `APP_PASSWORD_HASH` and `SYNC_SECRET` may each be unset, and the session cookie loses its `Secure` flag. Never set on a networked host. |
| `ALLOW_INSECURE_FLEX_URL` | no | `0` | Set to `1` to allow a plaintext `IBKR_FLEX_BASE_URL` against a host that is not loopback. Separate from the switch above on purpose: the broker is elsewhere by definition, so whether this process is reachable says nothing about the network the token crosses. A loopback stub needs no switch. |
| `SESSION_SECRET` | yes | — | Random value used only to sign session cookies. The app refuses to start when unset unless `ALLOW_INSECURE_LOCAL=1`. Must differ from `APP_PASSWORD_HASH`. |
| `APP_PASSWORD_HASH` | yes | — | argon2id hash of the login password. Never a plaintext password. |
| `SESSION_TTL_HOURS` | no | `336` | Session lifetime in hours. |
| `SYNC_SECRET` | yes | — | Shared secret for `POST /api/sync/flex`, compared with `secrets.compare_digest`. Mandatory whenever auth is enabled. |
| `DATABASE_URL` | no | `sqlite+aiosqlite:///./data/ad_journal.db` | SQLAlchemy URL. Postgres form: `postgresql+asyncpg://user:pass@host:5432/adjournal`. |
| `CORS_ALLOWED_ORIGINS` | no | `http://localhost:5173` | Comma-separated explicit origin list. `*` is rejected at startup while credentials are allowed. |
| `STATIC_ROOT` | no | `./frontend/dist` | Directory holding the built frontend. Static serving does realpath containment against this root. |
| `API_LIST_LIMIT_MAX` | no | `200` | Hard ceiling applied to `limit` on every list endpoint. Negative or non-integer values are rejected. |
| `DISPLAY_TIMEZONE` | no | `UTC` | IANA timezone used for day-grouping and the hour-of-day histogram. Storage is always UTC regardless of this setting. |
| `INTENT_MATCH_WINDOW_MINUTES` | no | `240` | How long after an intent is armed a fill may still seal it. |
| `IBKR_FLEX_TOKEN` | no | — | Flex Web Service token. Sent in the POST body, never as a URL query parameter. Sync is disabled when unset. |
| `IBKR_FLEX_QUERY_ID` | no | — | Flex query ID to execute. |
| `IBKR_FLEX_BASE_URL` | no | Flex Web Service endpoint | Override for testing against a local stub. |
| `FLEX_BACKOFF_MAX_SECONDS` | no | `90` | Total wall-clock ceiling for one sync including all retry backoff. |
| `FLEX_REQUEST_TIMEOUT_SECONDS` | no | `30` | Per-request timeout for the Flex HTTP client. |
| `FLEX_BACKFILL_DAYS` | no | `90` | How far back the first sync reaches. Later syncs pull incrementally. |
| `POSTGRES_USER` | no | `adjournal` | Compose only. Ignored when not using the bundled database. |
| `POSTGRES_PASSWORD` | yes (compose) | — | Compose only. |
| `POSTGRES_DB` | no | `adjournal` | Compose only. |
| `POSTGRES_HOST_PORT` | no | `5432` | Compose only. Published on `127.0.0.1` and nowhere else. |

## What is never committed

These claims are tested, not asserted. `tests/test_repo_hygiene.py`
runs `git check-ignore` against each pattern and scans the git index
for violations.

- `.env`, and any `.env.<name>` other than `.env.example`
- Anything under `fixtures/` except `fixtures/README.md`
- Database files, SQL dumps, and logs
- Private keys and certificates
- Spreadsheets and delimited exports anywhere in the tree

No real execution, order identifier, account identifier, or position
appears anywhere in this repository or in its history. Fixtures are
hand-authored with invented identifiers.

## Security notes

Worth stating plainly, because several of these are cheap to build in
and expensive to retrofit. Every bullet here names the test that holds
it up, and `tests/test_claims.py` fails if one does not: a claim in a
README defended by a single line of code and no test is how both audits
of this repository began.

- **The Flex token is sent in the request body**, never a query
  parameter. A token in a URL ends up in access logs, proxies, exception
  strings and `Referer` headers, and none of those can be cleaned up
  afterwards.
- **No exception text reaches a response, a log line or a database row.**
  Broker and driver failures are translated into a status code and a
  slug from a closed set before they leave the client, and there is no
  column anywhere that could hold a message. Server-side logs keep the
  traceback, because an operator needs it, but SQL statements and their
  bound parameters are stripped from everything logged -- including the
  traceback the formatter renders afterwards, which is where they
  actually live, and including the server's own handler, which is not
  the root logger's and for a while was the one place they still
  arrived in full. The values are also kept out of the exception in the
  first place, because a pattern that has to find them can get them
  wrong -- one did, on a `]` in a playbook name. And `LOG_LEVEL=debug`
  raises this application's verbosity and not the database driver's,
  whose debug output is the row itself, written on requests that
  succeed.
- **Interactive API documentation is off unless `APP_ENV=development`.**
  Those routes carry no dependency tree, so no router guard can reach
  them, and enabling them publishes every path and schema to anyone who
  can reach the port. Startup refuses to proceed with them mounted
  unless they were asked for.
- **Request bodies are capped** before anything parses them, so an
  unauthenticated caller cannot spend the process's memory on the one
  route that has to accept a body without a session. Both the declared
  length and the bytes actually received are counted.
- **Configuration fails closed.** Missing secrets, a plaintext password
  in the hash field, a wildcard CORS origin under cookie authentication,
  an unknown timezone: each refuses to start, every problem is reported
  in one pass, and the check runs in the application factory rather than
  only in the environment reader.
- **Every route requires a session by default.** Opting out is explicit,
  per route, with a stated reason, and a startup audit refuses to boot if
  a route is unintentionally public or an exemption has gone stale. The
  unauthenticated surface is four things, not the two this used to say:
  the health check, sign-in, the static catch-all that serves the
  interface bundle before anyone can sign in, and -- in development only
  -- FastAPI's own documentation routes. The last two are exempted by
  object identity rather than by path, so a route merely *named* after
  one of them is not waved through.
- **Static serving does real-path containment**, so a percent-encoded
  traversal or a symbolic link out of the bundle directory answers 404 --
  the same answer as a missing file, so the check does not announce
  itself. The catch-all is exempted from the auth audit by identity, not
  by its path, which anything else can also be named after.
- **List endpoints reject an out-of-range limit** rather than clamping
  it. A silently truncated page looks complete and the caller cannot
  tell.
- **Broker XML is parsed by `defusedxml`**, which refuses a document
  that declares entities at all. The standard library expands them, so
  a statement arriving over the network could choose its own expanded
  size inside the process that also serves the interface. The response
  is also read against a byte ceiling rather than in full, so a
  misconfigured or hostile endpoint cannot answer with an endless one.
- **The sync endpoint needs a second credential, and refuses when it has
  none.** A valid session is not sufficient to trigger a broker fetch.
  `ALLOW_INSECURE_LOCAL=1` deliberately allows the secret to be empty,
  which makes that refusal the only thing between such a deployment and
  an unauthenticated fetch. The comparison is constant-time -- which is
  the one property here that no test can observe, so it is recorded in
  the verification table as asserted structurally rather than claimed
  as though something held it up.
- **A signed-in session cannot be revoked before it expires.** The token
  is stateless and signed, with a fourteen-day default; signing out
  clears the cookie and nothing else, so a token copied off a machine
  keeps working until it expires. Changing `SESSION_SECRET` invalidates
  every outstanding session at once and is the way to revoke one. Stated
  because it is a real limit of the design, not because it is a defect.
- **A content security policy is sent with every response**, narrow
  enough to match what the interface actually needs: scripts from this
  origin only, no inline script, no framing. The typefaces are vendored
  rather than fetched, so `style-src 'self'` and `font-src 'self'` are
  true rather than widened -- and opening a private trading journal
  tells nobody. An earlier version of this policy blocked the
  interface's own fonts and every theme fell back to a system face,
  which both of its tests missed by reading the header back instead of
  loading anything.
- **Every Python dependency is pinned, including the transitive ones.**
  A lock file carries every package the runtime needs at one exact
  version with the hash of every file the build may install, and the
  image installs from it with `--require-hashes`. Pinning only the
  direct ones left about twenty-five resolved on the day of the build,
  one of which was the web framework's own transport layer. The lock
  carries a wheel for each architecture the pinned base image offers --
  the digest is a multi-arch index, and a lock holding x86_64 wheels
  only failed the build on an arm64 host with nothing it was allowed to
  install. Enforced by tests/test_dependency_lock.py.
- **Sign-in is rate limited without locking its owner out.** One
  password and one user means one counter, not one per address: keying
  on a client address behind the documented reverse proxy read as
  per-caller fairness while being global in effect. Nothing is refused
  before the password is verified, so no sequence of wrong guesses from
  anyone else can stand between you and your own password. Two earlier
  versions could: the first checked the limit before verifying, and the
  second added a higher ceiling in front of the door, which bought the
  same lockout back -- a refusal costs the sender nothing, so a steady
  stream of guesses held it shut indefinitely. What bounds the cost of
  guessing instead is a cap on how many verifications run at once, off
  the event loop.

## Running it

### Development

Two processes. The API serves the API; Vite serves the interface and
proxies `/api` through to it, so the session cookie behaves in
development exactly as it does in production.

```bash
# The default DATABASE_URL writes into ./data/, which .gitignore denies
# and git therefore does not create on a fresh clone.
mkdir -p data
python -m alembic upgrade head
python -m uvicorn ad_journal.main:create_app --factory --app-dir backend
```

```bash
cd frontend && npm install && npm run dev
```

### Production

One container. The frontend is built into the image and served by the
API from the same origin: there is no separate frontend container and no
split-origin path, because a cross-site request drops a `SameSite`
cookie and the symptom is being signed out at random rather than an
obvious misconfiguration.

```bash
cp .env.example .env    # fill in the required values
docker compose up -d --build
docker compose exec api alembic upgrade head
```

Both services publish on `127.0.0.1` only. This is a single-user
application and expects a reverse proxy in front of it terminating TLS.
The session cookie carries `Secure` unless `ALLOW_INSECURE_LOCAL=1`.

Container base images are pinned by digest, recorded in
`docker/images.lock`. A test asserts that every image reference in the
repository carries one.

### Syncing from the broker

`POST /api/sync/flex` requires a valid session **and** the
`X-Sync-Secret` header, compared in constant time. It is intended to be
called by a scheduler:

```bash
curl -fsS -X POST https://your-host/api/sync/flex   -H "X-Sync-Secret: $SYNC_SECRET" -b session-cookie.txt
```

Only one sync runs at a time; a second concurrent call is refused rather
than queued. Ingesting the same statement twice changes nothing, so
overlapping schedules are safe.

## Logs, and what is in them

Six rounds of work went into what this application writes. The database
writes a log too, and for six rounds nobody read it.

**PostgreSQL, as shipped.** Stock settings log every failing statement
with its values inlined, and every `CHECK` or `NOT NULL` violation with
`DETAIL: Failing row contains (...)` -- every column of the row. The
ordinary duplicate-name conflict wrote the playbook name there once per
attempt. `docker-compose.yml` starts the database with
`log_error_verbosity=terse` and `log_min_error_statement=panic`, which
keeps the `ERROR` line naming the constraint and drops the values. That
is the same policy the application applies to exceptions: keep the name,
drop the values. Verified against a real server, and enforced by
tests/test_database_log.py, which reads the log file the server writes.

**Retention.** Both services log through Docker's `json-file` driver,
whose default is unbounded -- a log nothing bounds is a disk that fills.
Each is capped at five files of ten megabytes. Those logs live wherever
Docker keeps them on the host and are removed with the containers;
nothing in this application rotates or ships them anywhere.

**If you put a reverse proxy in front of this, its access log is yours
to configure and yours to bound.** Nothing in this repository starts one
-- the compose file has two services and both are accounted for -- so
none of the above applies to it. A default nginx or Caddy access log
records the request line of every request. This application keeps
identifiers out of URLs for that reason, but a proxy will also log
`Referer` and `User-Agent` by default, and it will do so on whatever
retention you leave it with. Decide both deliberately:

- turn the access log off, or point it somewhere with a retention you
  have chosen;
- do not add request bodies or query strings to its format;
- bound it, the way the two services here are bounded.

## Auditing before publication

```bash
python tools/audit.py
```

Checks the tracked tree for contaminated content, local paths, exception
text reaching a response, seed data in migrations, unpinned images,
personal detail in commit metadata, and unexpected files, and enumerates
every route with its authentication status. Each check prints how much
it examined as well as what it found.

A check that *cannot* run is reported as a failure, not a note. The
tool's own behaviour is tested in `tests/test_audit_tool.py`, which runs
it against a throwaway repository carrying a planted violation of each
kind, and against one that is not a repository at all.

### Publishing

Commit metadata carries no personal detail: author and committer are the
same noreply address, both timestamps are `+0000`, and the audit fails
the run over either. `git commit --amend --date=` sets the author date
alone, which is how a local `+0200` offset reached a commit that had
been checked -- the audit caught it, and a rewrite with both
`GIT_AUTHOR_DATE` and `GIT_COMMITTER_DATE` fixed it.

**The public remote is never force-pushed.** Once a commit is published,
someone may hold it. Rewriting the branch under them replaces history
they have with history they do not, and nothing they run will say so.
Before publication the public tree was one curated commit, amended each
round; after publication that stops, and a change is an ordinary commit
on top. A fix made in the open is a commit, not a redaction.

Before any push, the documented setup is run against a fresh clone:

```bash
python tools/stranger.py
```

It clones from git rather than copying a working tree, and that is the
point rather than a convenience. A check run against the working tree
sees files that are present but not added; a clone sees exactly what was
committed. The two differed by one `git add` once, and a "clean checkout,
exit 0" that had been reported was measured against a file the clone
would not have had.

The scanner's machinery is proven by `tests/test_contamination_scanner.py`
against fingerprints built at runtime from invented prose, so it needs
nothing external and cannot skip. To additionally run the guard against
the real source design, point `AD_JOURNAL_MOCK_PATH` at it:

```bash
AD_JOURNAL_MOCK_PATH=path/to/source-mock.jsx pytest tests/test_no_contamination.py
```

That variable was undocumented for two rounds, which meant the check it
gates had never run anywhere.

The contamination guard needs a fingerprint file, which is deliberately
not committed:

```bash
python tools/contamination/fingerprint.py path/to/source-mock.jsx
```

## The rule

Every claim in a README, a docstring or a comment names the test that
enforces it. If no test enforces it, the claim gets deleted rather than
softened.

`tests/test_claims.py` is the static half: it fails if a security bullet
has no test named against it, if a named test does not exist, or if an
`Enforced by` reference in a docstring has gone stale.

A fourth clause, from three bugs introduced by this round's own fixes:
**when you change a configuration defence, verify the change moves
behaviour in the direction you intended by observing output, not by
reading the setting back.** All three read correct and behaved wrong.

  - Pinning the database driver's logger to `INFO` did not quieten it.
    It switched statement logging *on*: that logger emits every
    statement at `INFO` and was silent only because its level was
    unset. A one-line fix for a leak was one line from being one.
  - The cap on concurrent verifications was a module-level
    `asyncio.Semaphore`, which binds to the first loop that awaits it
    and raises on the second. Process-global state created at import
    time, behaving differently from what its name implies -- the same
    shape as an ORM listener registered against a class rather than a
    factory.
  - `logging.basicConfig` does nothing at all when the root logger
    already has a handler, so `LOG_LEVEL` was silently ignored on every
    path where a server, a harness or an embedder configured logging
    first. Nobody was looking for that, because the setting read back
    correctly.

A third clause, from a `]` in a playbook name: **a test input standing
in for user data carries hostile characters by default.** Brackets,
quotes, newlines, backslashes, per-cent signs, non-ASCII. The redaction
filter survived seven hundred tests and a hundred mutants with a
truncation bug in it, because every canary in the suite was
bracket-free: they proved the filter was reached and none proved it
worked. `tests/hostile.py` holds the default input; plain text is the
special case and needs a reason.

A second clause, learned from the eleven defences a mutation run found
standing on nothing: **at least one test has to reach a defence by the
default path.** Every one of those eleven survived because every test
constructed the case the same way -- the environment default survived
because every test set the variable explicitly, and the database
constraints survived because the test read the schema back from the
committed migration rather than from the models that declare it. A
defence exercised only through a configured path is a defence nobody
has tried the way it will actually be met.

```bash
python tools/mutate.py
```

is the other half. It removes one defence at a time -- the containment
check, the body ceiling, a floor in the route audit, the conditional in
the seal -- and runs the suite against each. A survivor is a guarantee
with nothing behind it, whatever the prose says, and the run is expected
to end with none.

### A check over a file parses structure, not text

Any check that reads a configuration or build file strips comments
first, and carries a control proving it reads past them.

This has been got wrong twice. A Dockerfile check asserted its flags
appeared anywhere in the file, and the comment explaining the flags
satisfied it. Three rounds later a compose check asserted
`log_error_verbosity=terse` appeared in the service block, and the
comment explaining that very setting satisfied it -- so a mutant that
changed the setting to `default` survived a full run of 190 mutants.
The second was written by the person who fixed the first.

The shape is worth stating: **the better the comment, the more reliably
it satisfies a check that reads comments.** A thorough explanation of a
setting contains the setting, so the more carefully a change is
documented the less its check is testing.

`tests/reading.py` is the one implementation, and
tests/test_reading_past_comments.py sweeps the suite for modules that
read such a file without it -- each is either using it or carries a
written reason. Its own detector strips comments too, because the first
version flagged three modules for mentioning a filename in a docstring.

### When a lower layer has to signal upward

It selects from a set this application owns. It never carries text.

Two places needed this and both arrived the same way. A constraint name
is read from the driver's structured attribute and then checked against
the names `Base.metadata` declares -- so what comes out is a member of a
set fixed when the process starts, whatever a driver says. The seal's
database trigger needs to tell the route layer that it fired, and does
it with a token from `RECOGNISED_MARKERS`: the check is "does one of our
own fixed strings appear", and the answer is a member of that set or
nothing.

The difference from extraction is the whole point. An extraction returns
whatever was there, so its output is decided by its input -- which, for
anything touching a row, is text somebody typed. A membership test's
output is decided by the set. An attacker can put `constraint
"anything"` in a playbook name; they cannot put a name into
`Base.metadata`.

Enforced by tests/test_whitelist_only.py, which feeds both paths values
crafted to defeat them.

### Measurement instruments need their own controls

While measuring whether SQLAlchemy escapes a newline in its parameter
block, the measurement script asked the wrong question: the shell
collapsed a doubled backslash, so the check tested for a real newline
rather than the two characters backslash and `n`, and answered "neither
form is present" about a string that plainly contained one. That is the
same class of defect as the `!r` in the fixtures it was written to
investigate -- an instrument that quietly reports about something other
than what it was pointed at.

The habit that catches it is the one the tests use: every measurement
gets a control that must come out the other way. If a probe cannot be
made to fail, it is not measuring.

And a control has to share an implementation with the thing it checks.
The guard against `!r` had its filter written out twice -- once in the
check, once in the control proving the filter rejects anything -- so a
mutation of the check left the control passing and the mutant survived
twice. Two copies of a rule are two rules, and the second one is the
one nobody maintains.

A sweep that approves too much is the same defect wearing the other
face. The engine-coverage sweep treated a module as an enclosing scope,
so a single `install()` anywhere in a file marked every engine in that
file as covered -- including engines built deliberately without one. It
went unnoticed until a new test added an `install()` call to a file
that had an excused site in it, and the excuse became redundant. A
check that cannot fail and a check that passes everything look
identical in a green run. Enforced by
tests/test_every_engine_is_covered.py::test_the_scanner_resolves_a_renamed_import,
whose control now includes a covered and an uncovered engine in one
file.

That is a check now, not a habit: any module carrying a floor, a
ceiling, a cap or a pinned literal must be one the mutation tool never
deselects, and
tests/test_floors_that_must_not_stand_down.py::test_no_floor_lives_in_a_module_the_tool_stands_down
fails if one appears in a module it does. Three demonstrations in one
session that neither a written rule nor a careful reader is enough: the
third was the bound pinning itself, sitting in the deselected module
with the rule about it written in the same file.

The same shape appears wherever a defence has more than one half. The
exception type that refuses a chained cause does it with a getter that
hides and a setter that discards; mutating either alone changes
nothing, because each makes the other irrelevant. A mutant aimed at
half of a defence tells you nothing about the defence, and it took
three attempts at that one mutant -- each failing differently -- before
it could be killed at all.

### A callback that can raise is a defence that can decline

Every callback this application hands to something else has a fallback
behind it that does less, and the fallback runs when the callback
raises. What each fallback actually does was read out of the library
rather than inferred from the symptom -- see the correction below for
why that distinction earned its own section.

- A SQLAlchemy `handle_error` listener. From `engine/base.py`: the
  dispatch loop catches `Exception` from a listener, assigns it to
  `newraise`, and the function ends `raise newraise ... from e`. So a
  listener that raises replaces the failure with its own and attaches
  the original -- the one carrying the row -- as `__cause__`. A
  `BaseException` is not caught there at all and propagates with the
  original as `__context__`. Both put the row in a rendered traceback;
  measured against a real PostgreSQL server, with the `DETAIL:` line
  in the output.
- `sys.excepthook` -- the interpreter prints `Error in sys.excepthook:`,
  then the hook's failure, then **the original exception**. Measured:
  the row was in the output. A hook that can fail is worse than no
  hook, because it looks installed.
- `threading.excepthook` -- the same, on a worker thread, through a
  separate C builtin.
- A `logging.Filter` -- an exception propagates out of the
  `logger.error(...)` that invoked it, so the caller fails and whatever
  catches *that* logs it by a route the filter never saw.
- A Starlette exception handler. From `_exception_handler.py`: the
  handler is called outside the `try`, so its own exception propagates
  and the original is *not* re-raised. `ServerErrorMiddleware` then
  renders the handler's failure instead of the one being handled.

So each of them yields the safe answer on failure and none of them may
propagate: the filter blanks the record it could not clean, the hooks
write a fixed line, the catch-all answers 500 without its log line, and
the handler that decides 409-or-500 answers 500 when the decision
fails. Every one of those is the direction that refuses rather than the
direction that admits.

The listener's boundary is `BaseException`, not `Exception`.
`KeyboardInterrupt`, `SystemExit`, `MemoryError` and the
`CancelledError` an async request receives when a client disconnects
all sit outside `Exception`, and the last two arrive by themselves. The
read of `context.original_exception` and the construction of the
replacement are both inside the block, because an attribute that raises
and a constructor that fails are each a way to leave the block early.
The empty replacement is built once at import: the path it serves is
one where something unanticipated has already failed, `MemoryError`
included, and allocating is what would fail next. Its traceback is
cleared before it is returned -- without that, measured, the frames of
every previous degraded failure stay attached to the shared object and
the chain grows one frame per failure.

One of those four guards is worth less than it looks, and a mutant said
so: a failure in the handler that decides 409-or-500 changes the
response not at all, because Starlette's own error middleware holds the
same catch-all and answers identically. What it changes is the log,
which otherwise names the code that was deciding how to answer rather
than the failure the request hit. The guard stays, the test asserts the
thing that actually differs, and the difference between those two is
the reason the mutant was run rather than the reasoning trusted.

Enforced by tests/test_callbacks_never_decline.py, which puts each
callback into the failing state and reads what comes out, and whose
sweep walks each module's syntax tree for registration sites -- calls,
decorators and assignments alike -- and fails if one is registered with
no recorded decision about what happens when it raises. The sweep
parses rather than searches: a commented-out `event.listen(` inflated
the first version's count, which is this page's other recurring defect
arriving for the third time.

### The mechanism, after three wrong explanations

The symptom: a seal or constraint violation arriving as a raw
`sqlalchemy.exc.IntegrityError` with the row in its message, about one
full suite run in three at first and one in twenty later, always on
PostgreSQL, never on SQLite, across three different tests. It was read
as a flaky test for three rounds.

**Two explanations were published here and both were wrong. Both are
retracted.**

The first said `_replace` was raising and that SQLAlchemy treats a
listener that raises as one that declined, re-raising the original.
Reading `engine/base.py` settled that it cannot: a raising listener has
its own exception raised with the original attached, while a bare
`IntegrityError` comes from the `elif should_wrap` branch, reached only
when no listener returned anything.

The second said the cause was unconfirmed and offered "a transient
connection to the temporary server" as the standing hypothesis. That
was not a mechanism, and it was wrong too.

**The cause, measured.** `install` verified nothing. It asked
`event.contains` whether the listener was already attached and, on a
True answer, returned without attaching anything. An instrumented
postcondition caught it on its first full run:

```
contains_before=True   contains_after=True   listen_called=False
has_events=False       attached=0
registry_size=308      gc_counts=(504, 0, 7)
```

`contains` said the listener was present on a fresh engine whose
dispatch was empty. SQLAlchemy files a registration under
`(id(target), identifier, id(fn))` -- two memory addresses -- and
clears it through a weakref callback on the dispatch collection. An
engine holds reference cycles, so that callback waits for the **cyclic**
collector rather than running at `dispose()`. Between a dispose and the
next collection, a dead engine's key is still in the registry answering
for its address, and whatever the allocator puts there next inherits
the answer. `gc_counts` shows generation 0 at 504 with generation 2
nearly empty: the backlog, mid-run.

Measured directly, and it is the same on both dialects:

| after | key in the registry |
| --- | --- |
| `dispose()` and dropping the reference | **present** |
| `gc.collect()` | gone |

So the earlier claim here that "SQLite engines form no cycles" was also
wrong, and is retracted. The key survives on SQLite too. What differs
is how often an address is reused inside the window: the PostgreSQL
path in this suite builds an engine per test against an isolated
database, and the collision landed there. Why it never landed on SQLite
is **not measured**.

An address collision cannot be forced on demand -- with the collector
disabled nothing is freed at all, so nothing is reused; measured at
20000 engines with the registry growing from 6 to 40006 and no
collision. The reproduction therefore constructs the state a collision
produces: a live engine whose key is already in the registry while its
dispatch is empty. On the old logic that fails every time rather than
one run in twenty.

**The fix** is the postcondition, and it stays whatever the cause.
`install` decides from `dialect.dispatch.handle_error` -- the list the
dispatch loop actually reads -- and then checks that the listener is
there. If it is not, it raises, and the application refuses to start
rather than running its lifetime without its primary defence. It does
not retry: a retry would make the symptom go away and take the cause
with it.

**Reachability, measured rather than reasoned.** The condition needs
two engines installing in one process, because the key holds the ids of
both the engine and the function; with only one engine there is no
earlier key to survive.

| path | engines installing per process | how established |
| --- | --- | --- |
| The Dockerfile's CMD: `uvicorn --factory`, no reload, no workers | **1** | ran the lifespan and counted |
| `uvicorn --reload` | 1 per process; a reload is a new process | uvicorn `basereload.py` calls `get_subprocess` |
| `uvicorn --workers` / gunicorn | 1 per worker process | uvicorn `multiprocess.py` uses `multiprocessing` |
| `alembic upgrade head` as the README and compose run it | 1, in its own process | a separate command; no entrypoint script combines them |
| `create_app` twice in one process | **2** | measured |
| This test suite | many | measured: registry at 308 mid-run |

So on every shipped path a process builds one engine, and the defect
was **not reachable there**. It was reachable in this suite, which is
where it was found, and in any workflow that builds a second engine in
one process -- a REPL, a script that migrates and then serves, an
embedding host. Those are not enumerated here and are unmeasured.

Enforced by tests/test_whitelist_only.py::test_install_refuses_when_the_listener_does_not_take,
::test_install_attaches_when_a_surviving_key_holds_a_reused_address and
::test_a_registration_key_outlives_the_engine_until_a_cyclic_collection.

### Two runs of the same tree that disagree are a finding

Not noise, not a race to be re-run until it agrees.

The listener above was invisible for three rounds because its symptom
was intermittent, and intermittent results were being treated as a
property of the harness rather than as evidence about the program. The
run that finally exposed it was two checkouts of the same commit
disagreeing about one mutant: same bytes, same tool, opposite answers.
That is not a flake, it is a variable nobody had identified -- here,
whether an exception inside the listener had already fired for some
other reason earlier in the process.

A suite whose disagreements are averaged away reports the average of a
thing it has not understood.

### A figure belongs to the commit it was measured at

A mutation score, a test count, a survivor list: each is a statement
about one tree at one moment. Carrying one forward across a change --
even a change to a README, even a change that "cannot affect it" --
turns a measurement into a recollection.

Twice in one round a figure was nearly reported against a commit it had
not been measured at. Both times the fix was to re-measure, and the
second time the re-measurement found a survivor the first run could not
have seen. Re-measuring is cheap next to reporting a number that is not
true.

### Where a check has to live

Two test modules are about the mutation tool, and they have opposite
requirements. Getting this wrong is not a style question: it produced
one round's worth of void results, and then produced a second, smaller
version of the same error while that one was being fixed.

- **`tests/test_suite_integrity.py` is stood down while a mutant is
  applied.** The tool deselects every module that imports it, because
  such a module reads the tool's own anchors -- and an anchor is absent
  by definition while its own mutant is in place. Checks that are
  *meaningless during a mutant run* belong here: that every mutant's
  anchor still matches, that a declared-equivalent mutant is still
  applicable.

- **`tests/test_mutation_honesty.py` runs during a mutant run.** It
  loads the tool by file path rather than importing it, so the
  deselection does not catch it. Checks that *must not stand down
  exactly when they matter* belong here: the suite-size floor, the
  module-mark reader, the equivalent-mutant classifier.

Put an applicability check in the second module and it fails for every
applied mutant, reporting a kill that proves nothing -- which is the
round-two finding one level out. Put a floor in the first module and it
disappears at the only moment it could fire, which is what let a
hollowed-out suite report success. A check that cannot fail and a check
that is not running look identical in a green run.

Two mutants are recorded as **equivalent**: a keyword argument the
pinned SQLAlchemy ignores, and a rollback the session dependency
performs anyway. Each carries the measurement that established it, each
is re-run every time, and the run fails if one is ever killed -- a
declaration can only be wrong in the direction of being found out. The
list is capped at four by a test, because past two or three it stops
recording redundancy and becomes a way to hold the survivor count at
zero.

## Verification

Every row names the test that executed it, or says plainly that nothing
did. "Executed by the test suite" is not a test, and for two rounds that
was what most of this table said.

| Area | Status |
| --- | --- |
| The seal, through all three layers | tests/test_intent_seal.py |
| The API surface, including reviews | tests/test_api.py |
| Statement parsing, trade building, intent matching | tests/test_ingest_and_matching.py |
| PostgreSQL: migration, native enums, PL/pgSQL trigger, seal race under MVCC | executed against a real server: tests/test_postgres.py |
| Static containment against a directory junction | executed on Windows: tests/test_static_containment.py::test_a_directory_junction_out_of_the_root_is_contained |
| Static containment against a POSIX symlink | **not executed here.** Runs on Linux, skipped on Windows, which requires a privilege: tests/test_static_containment.py::test_a_symlink_out_of_the_root_is_contained |
| Interactive API documentation | tests/test_auth_guard.py::test_startup_refuses_if_documentation_is_mounted_while_disabled |
| Bound parameters never reaching a log, on uvicorn's own handlers | tests/test_log_redaction.py::test_uvicorns_handler_does_not_write_bound_parameters |
| Sign-in surviving a sustained wrong-password attack without locking out | tests/test_login_limits.py::test_the_owner_can_sign_in_after_the_limit_is_reached |
| The interface fetching nothing from another origin | tests/test_frontend_assets.py::test_no_frontend_source_fetches_from_another_origin |
| The dependency lock covering the transitive tree | tests/test_dependency_lock.py::test_the_lock_covers_the_transitive_tree_not_only_the_direct_names |
| The pre-publication audit's own behaviour | tests/test_audit_tool.py |
| Every stated guarantee having a test behind it | tests/test_claims.py, and `python tools/mutate.py`, which removes each defence in turn |
| What the mutation score does not speak to | **not covered.** A line trace of the whole suite over `backend/ad_journal` found 278 lines that never execute. Most are correctness surface rather than security surface, and they are named here rather than left to be inferred: `services/stats.py` (77 lines), `api/routes/sync.py` (46), `api/routes/trades.py` (36), `db/triggers.py` (13), `flex/parser.py` (11), `api/routes/intents.py` (11), `flex/ingest.py` (10), `api/routes/journal.py` (9). Three mutants in total target those files, so "155 mutants, no survivors" is a statement about the defences that were mutated -- credentials, authentication, row content in logs, containment -- and not about aggregation arithmetic or the sync route. A wrong expectancy number is a bug found by using the application; it is not what any of these audits have been about. |
| A constraint name on a table the schema does not declare | **not reported, deliberately.** A database failure now carries only a SQLSTATE and a constraint name, and the name is accepted only if `Base.metadata` declares it -- which is what stops a value someone typed from arriving in the field advertised as safe. The cost: a failure on a table this application does not own reports no name at all, and on SQLite, which has no SQLSTATE either, it reports nothing beyond `database error`. That is ordinary when writing a fixture against a made-up table; two of this suite's own fixtures had to be changed to use real column names. An anonymous SQLite `CHECK` is the same story -- SQLite reports it by its expression rather than by a name, so nothing lands in the whitelist. Name your constraints. Enforced by tests/test_whitelist_only.py::test_a_sqlite_name_is_kept_only_when_the_schema_declares_it. |
| Bound parameters kept out of driver debug output | tests/test_log_redaction.py::test_debug_logging_does_not_write_row_contents |
| Row content kept out of the log on the dialect that ships | executed against a real PostgreSQL server, whose driver puts the row in `DETAIL:` where neither `hide_parameters` nor the parameter pattern touches it: tests/test_driver_redaction.py |
| A failing migration carrying no row content | tests/test_alembic_engine.py, which runs a real migration that hits a constraint against data already in the table |
| A skipped test counted as a test rather than as a reason | tests/test_skip_ceiling.py::test_many_tests_sharing_one_reason_are_counted_as_many |
| The dependency lock covering both architectures the base image offers | tests/test_dependency_lock.py::test_the_lock_tool_resolves_each_architecture_on_its_own |
| What a wrong password costs the person guessing | tests/test_login_limits.py::test_a_verification_costs_enough_to_price_guessing |
| Redaction against values a person might actually type | tests/test_log_redaction.py::test_every_hostile_shape_is_redacted |
| The built page against the policy that is served | tests/test_csp_enforcement.py |
| Content security policy enforced by a browser | **not executed.** No browser runs in this suite. Eight of the ten directives are evaluated by reading the served header and the page it constrains: inline script, inline handlers and `javascript:` URLs for `script-src`; off-origin references for `default-src`, `img-src` and `font-src`; a `<base href>` for `base-uri`; `<object>`, `<embed>` and `<applet>` for `object-src`; an off-origin `<form action>` for `form-action`; and the reason `style-src` carries `'unsafe-inline'`. The other two cannot be read from a file: `connect-src` is decided when the code runs, and `frame-ancestors` is enforced in the framing site's browser. A violation that only happens at runtime would not be seen -- see tests/test_csp_enforcement.py, whose `test_every_directive_in_the_policy_is_evaluated_against_the_page` fails if a directive is added to the policy and left unaccounted for. |
| The hash-pinned install the image performs | **not executed here.** No container runtime on the development machine; a CI job installs the lock with `--require-hashes` into a clean environment and starts the application from it. |
| Constant-time comparison of the sync secret | **asserted structurally only**, in tests/test_sync_secret.py::test_the_comparison_is_constant_time. Timing cannot be measured reliably in a test suite: a threshold that passes on a quiet machine fails on a loaded one, and a quarantined test enforces nothing. What the code performs is checked; how long it takes is not. |
| The container image build | **not executed.** No container runtime here, so the Dockerfile and the compose file are checked by reading rather than by building: tests/test_repo_hygiene.py. |
| Hardlink redirection inside the static root | **not defended.** A hardlink's real path is the link itself, so containment cannot distinguish it. Not a practical concern for a build-output directory, and recorded rather than papered over. |
| Flex Web Service over the real network | **not executed.** The token is sent in a POST body; IBKR's published interface is a GET with query parameters. If POST is rejected, the answer is not to move the token into the URL. |

`tests/test_postgres.py` finds a server through
`AD_JOURNAL_TEST_POSTGRES_URL` or a locally installed one, and **skips
loudly** when neither is present rather than passing.

**`AD_JOURNAL_TEST_POSTGRES_URL` is destructive.** Tests against it drop
and recreate tables -- `playbooks`, `intents`, `executions` and the rest
-- without asking. Point it at a database you are willing to lose. The
safe path is `pgserver`, which the dev extra installs: it starts a
server in a temporary directory outside this repository and removes it
when the session ends.

## Licence

Not yet chosen.
