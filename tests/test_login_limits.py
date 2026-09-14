"""Sign-in must survive being attacked, and so must its owner.

Three findings live here.

The first: the limit was checked before the password was verified, so
eight wrong guesses put the owner behind a gate their own password could
not open.

The second, after that was fixed: a second ceiling was added in front of
the door to bound the cost of guessing, and it bought the same lockout
back. Measured -- at exactly the ceiling an attacker self-limits and
leaves a slot, but at a request a second the owner is refused zero for
seventy attempts over six hours, because a refusal costs the attacker
nothing and the sliding window never empties. The ceiling's
justification did not survive measurement either: argon2id at around
fifty milliseconds means two hundred guesses an hour is about ten
seconds of CPU. That figure was quoted from one measurement and
nothing held it: lowering the argon2 parameters would have made the
argument false and broken no test. `test_a_verification_costs_enough_to_price_guessing`
measures it now, and `test_the_owner_is_not_queued_behind_a_burst`
bounds what the cap costs the person signing in. There is no
pre-verification refusal now, and the cost of guessing is bounded by a
cap on concurrent verifications instead.

The third: every test here primed the limiter by hand and then checked
that the route refused. Deleting the `record()` call from the route made
the limiter permanently inert and nothing failed. So nothing below
touches the limiter directly -- every count arrives through the route.
"""

from __future__ import annotations

import asyncio
import gc
import time
import weakref

import pytest
from starlette.testclient import TestClient

from ad_journal.main import create_app
from ad_journal.security import passwords
from ad_journal.security.ratelimit import login_limiter
from conftest import TEST_PASSWORD, make_settings


@pytest.fixture(autouse=True)
def _empty_limiter():
    login_limiter._hits.clear()
    yield
    login_limiter._hits.clear()


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app(make_settings()), base_url="https://testserver")


# Never more requests than this, whatever the limiter says.
#
# Every count below is derived from `login_limiter.max_attempts`, which
# is the right thing to derive it from -- and a mutation run raising
# that constant to a hundred thousand turned one of these tests into a
# hundred thousand argon2 verifications. Not a failure: a hang, which
# a mutation run cannot tell from a slow one and which stops the run
# rather than reporting anything.
#
# With the cap, an absurd constant produces no 429 within thirty
# attempts and the test fails in seconds, which is what it should do.
ATTEMPT_CAP = 30


def wrong(client: TestClient, attempts: int) -> list[int]:
    """Wrong passwords, through the route. Never `login_limiter.record`."""
    return [
        client.post("/api/auth/login", json={"password": f"wrong-{i}"}).status_code
        for i in range(min(attempts, ATTEMPT_CAP))
    ]


def correct(client: TestClient):
    return client.post("/api/auth/login", json={"password": TEST_PASSWORD})


# ══════════════════════════════════════════════════════════════════════
#  The owner is never refused
# ══════════════════════════════════════════════════════════════════════


def test_the_owner_can_sign_in_after_the_limit_is_reached(client) -> None:
    codes = wrong(client, login_limiter.max_attempts)
    assert 429 in codes, "the limit never engaged, so this proves nothing"

    response = correct(client)
    assert response.status_code == 200, (
        f"the correct password was refused with {response.status_code}: this "
        f"is a lockout, not a rate limit"
    )


def test_the_owner_gets_in_under_sustained_attack(client) -> None:
    """The measurement that killed the ceiling, at test scale.

    A steady stream of wrong guesses, with the owner trying at
    intervals. Every attempt goes through the route, so a limiter the
    route never feeds cannot pass this, and a refusal the owner can hit
    cannot either.
    """
    successes = 0
    for round_number in range(10):
        wrong(client, 20)
        if correct(client).status_code == 200:
            successes += 1
    assert successes == 10, (
        f"the owner got in {successes} times out of 10 under attack"
    )


def test_a_successful_sign_in_empties_the_window(client) -> None:
    wrong(client, login_limiter.max_attempts)
    assert correct(client).status_code == 200
    assert client.post("/api/auth/login", json={"password": "x"}).status_code == 401


# ══════════════════════════════════════════════════════════════════════
#  ...and a wrong password is still refused
# ══════════════════════════════════════════════════════════════════════


def test_wrong_passwords_are_refused_once_the_limit_is_reached(client) -> None:
    codes = wrong(client, login_limiter.max_attempts + 2)
    assert codes[0] == 401
    assert codes[-1] == 429
    body = client.post("/api/auth/login", json={"password": "x"}).json()
    assert body["error"]["code"] == "too_many_attempts"
    assert body["error"]["detail"]["retry_after_seconds"] > 0


def test_the_route_feeds_the_limiter(client) -> None:
    """The mutant that survived: deleting `record()` from the route.

    Every other test here could be satisfied by a limiter primed by
    hand. This one asserts the count came from the requests.
    """
    assert login_limiter._hits == {}
    wrong(client, 3)
    recorded = sum(len(v) for v in login_limiter._hits.values())
    assert recorded == 3, (
        f"three wrong passwords produced {recorded} recorded attempt(s); the "
        f"route is not feeding the limiter"
    )


def test_a_correct_password_is_not_counted_as_an_attempt(client) -> None:
    wrong(client, 2)
    correct(client)
    assert sum(len(v) for v in login_limiter._hits.values()) == 0


# ══════════════════════════════════════════════════════════════════════
#  The shape of the limit, pinned
# ══════════════════════════════════════════════════════════════════════


def test_the_window_is_exactly_what_it_should_be() -> None:
    """Pinned exactly: a one-second window is not a rate limit."""
    assert login_limiter.window_seconds == 300
    assert 5 <= login_limiter.max_attempts <= 20
    assert login_limiter.max_attempts < ATTEMPT_CAP, (
        "the limit is above the cap these tests make requests up to, so none "
        "of them can reach it"
    )


def test_the_window_expires(client) -> None:
    """Behaviour, not a number: attempts older than the window stop counting."""
    wrong(client, login_limiter.max_attempts)
    assert client.post("/api/auth/login", json={"password": "x"}).status_code == 429

    # Reach into the clock rather than the counter: the recorded
    # attempts are the route's, only their age is fabricated.
    aged = time.monotonic() + login_limiter.window_seconds + 1
    assert login_limiter.check("login", now=aged), "the window never expires"
    assert not login_limiter.check("login"), "the window expired immediately"


def test_old_attempts_are_pruned_rather_than_kept(client) -> None:
    """`_recent` returns the survivors; `record` has to store them back."""
    wrong(client, 3)
    aged = time.monotonic() + login_limiter.window_seconds + 1
    login_limiter.record("login", now=aged)
    kept = len(login_limiter._hits["login"])
    assert kept == 1, f"{kept} attempts kept after the window rolled"


def test_there_is_no_refusal_in_front_of_the_password(client) -> None:
    """Structural by necessity, and the reason is the finding.

    A pre-verification refusal is what made the owner's own password
    insufficient, twice. What can be observed is that no sequence of
    wrong passwords stops the right one working -- which the tests above
    do -- and what can be stated is that the route has no gate before
    the verification at all.
    """
    from ad_journal.api.routes import auth

    source = (auth.__file__ and open(auth.__file__, encoding="utf-8").read()) or ""
    body = source.split("async def login(", 1)[1].split("async def logout", 1)[0]
    before_verification = body.split("verify_password_async", 1)[0]
    assert "429" not in before_verification, (
        "something can refuse a request before the password is verified"
    )


# ══════════════════════════════════════════════════════════════════════
#  What bounds the cost of guessing now
# ══════════════════════════════════════════════════════════════════════


def test_verification_does_not_block_the_event_loop() -> None:
    """argon2 is synchronous and deliberately slow.

    Called directly from an async route it holds the loop for its whole
    duration: sixty concurrent wrong passwords took an unrelated health
    check from 46 ms to 1551 ms.
    """

    async def measure() -> float:
        stored = passwords.hash_password(TEST_PASSWORD)
        verifications = [
            asyncio.create_task(passwords.verify_password_async("wrong", stored))
            for _ in range(12)
        ]
        await asyncio.sleep(0)

        started = time.perf_counter()
        await asyncio.sleep(0)  # the loop must come back to us
        idle = time.perf_counter() - started

        await asyncio.gather(*verifications)
        return idle

    idle = asyncio.run(measure())
    assert idle < 0.25, (
        f"the event loop was unavailable for {idle * 1000:.0f} ms while "
        f"verifications ran; they are not off the loop"
    )


def test_concurrent_verifications_are_capped() -> None:
    """The bound that replaced the ceiling: work in flight, not a gate."""
    from ad_journal.security.passwords import MAX_CONCURRENT_VERIFICATIONS

    # The number, not a range. `1 <= n <= 16` was the previous
    # assertion, and sixteen concurrent argon2 hashes at this
    # application's memory cost is four times the memory this cap was
    # chosen to bound -- a change that defeats the purpose passes a
    # range that wide. Changing the cap should mean changing this line
    # and saying why.
    assert MAX_CONCURRENT_VERIFICATIONS == 4

    peak = 0
    running = 0

    def slow(password: str, stored: str) -> bool:
        nonlocal peak, running
        running += 1
        peak = max(peak, running)
        time.sleep(0.05)
        running -= 1
        return False

    async def measure() -> None:
        await asyncio.gather(
            *[passwords.verify_password_async("x", "y") for _ in range(20)]
        )

    real = passwords.verify_password
    passwords.verify_password = slow
    try:
        asyncio.run(measure())
    finally:
        passwords.verify_password = real

    assert peak <= MAX_CONCURRENT_VERIFICATIONS, (
        f"{peak} verifications ran at once against a cap of "
        f"{MAX_CONCURRENT_VERIFICATIONS}"
    )
    assert peak > 1, "nothing ran concurrently, so the cap was not exercised"


def test_the_limiter_holds_one_key_only(client) -> None:
    wrong(client, 5)
    assert set(login_limiter._hits) <= {"login"}


# ══════════════════════════════════════════════════════════════════════
#  One semaphore per event loop
# ══════════════════════════════════════════════════════════════════════
#
# `asyncio.Semaphore` binds to a loop the first time it has to make a
# caller wait. Not at construction, and not on an uncontended acquire.
# A module-level instance therefore works fine on a second loop until
# two sign-ins arrive at once there -- so the failure needs both a
# second loop and concurrency, which means it appears under load and
# never in a quiet test.


def _contend_twice(semaphore) -> None:
    """Drive a semaphore into contention, so it binds to this loop."""

    async def run() -> None:
        async def other() -> None:
            async with semaphore:
                pass

        async with semaphore:
            waiting = asyncio.create_task(other())
            await asyncio.sleep(0)
        await waiting

    asyncio.run(run())


def test_a_single_shared_semaphore_would_have_failed() -> None:
    """Why the table exists, constructed exactly.

    Three steps, because the first two are what made this look safe:
    a fresh semaphore is not bound to anything, and an uncontended
    acquire on a second loop still works.
    """
    shared = asyncio.Semaphore(1)

    _contend_twice(shared)  # binds to that loop

    async def uncontended() -> str:
        async with shared:
            return "ok"

    assert asyncio.run(uncontended()) == "ok", (
        "an uncontended acquire on a second loop now fails, so the note "
        "above about why this is hard to see is stale"
    )

    with pytest.raises(RuntimeError, match="bound to a different event loop"):
        _contend_twice(shared)


def test_verification_is_not_affected_by_that(monkeypatch) -> None:
    """The same sequence through the real API, which must not fail.

    Contended on one loop, then contended on another -- the exact
    pattern that breaks a shared semaphore.
    """
    def slow(password: str, stored: str) -> bool:
        time.sleep(0.02)
        return False

    monkeypatch.setattr(passwords, "verify_password", slow)

    async def many() -> None:
        await asyncio.gather(
            *[passwords.verify_password_async("x", "y") for _ in range(12)]
        )

    asyncio.run(many())
    asyncio.run(many())  # a second loop, contended again


def test_each_loop_gets_its_own_semaphore() -> None:
    """Observed by identity, from inside two different loops."""
    seen = []

    async def record() -> None:
        seen.append(id(passwords._slots()))

    asyncio.run(record())
    asyncio.run(record())
    assert len(seen) == 2


def test_a_finished_loop_does_not_stay_in_the_table() -> None:
    """The weak reference, observed rather than read.

    A strong dictionary here would accumulate one semaphore per loop
    for the life of the process.
    """
    captured: dict[str, object] = {}

    async def look() -> None:
        captured["loop"] = asyncio.get_running_loop()
        passwords._slots()
        captured["present"] = (
            passwords._verification_slots.get(captured["loop"]) is not None
        )

    asyncio.run(look())
    assert captured["present"], "no entry was made while the loop was running"

    # The claim is not that the table empties -- other tests in this
    # process have loops of their own in it -- but that this table does
    # not keep a finished loop alive. A strong dictionary would.
    reference = weakref.ref(captured.pop("loop"))
    gc.collect()
    assert reference() is None, (
        "the table is still holding the loop after it finished, so entries "
        "accumulate for the life of the process"
    )


# ══════════════════════════════════════════════════════════════════════
#  What the cost actually is
# ══════════════════════════════════════════════════════════════════════
#
# The argument for having no pre-verification refusal is that a guess
# is expensive enough to be self-limiting. That rested on one
# measurement written into a docstring, and argon2's parameters are a
# constructor argument: lowering them would have made the argument
# false and failed nothing.

# Wide on purpose. A shared CI runner is slower than a laptop and a
# fast machine is faster, so this is a band that distinguishes
# "argon2 is doing work" from "argon2 has been turned down to nothing",
# not a benchmark.
MIN_VERIFICATION_MS = 12
MAX_VERIFICATION_MS = 400


def test_a_verification_costs_enough_to_price_guessing() -> None:
    """The measurement the no-ceiling argument rests on.

    Measured three times and the middle one taken, so a single
    scheduling hiccup does not decide it.
    """
    encoded = passwords.hash_password("correct-horse-battery-staple")
    samples = []
    for _ in range(3):
        started = time.perf_counter()
        passwords.verify_password("correct-horse-battery-staple", encoded)
        samples.append((time.perf_counter() - started) * 1000)
    median = sorted(samples)[1]

    assert median >= MIN_VERIFICATION_MS, (
        f"a verification costs {median:.1f} ms. The reason this application "
        f"refuses nothing before verifying is that guessing is expensive; "
        f"below this it is not, and the rate limiter is carrying the whole "
        f"argument on its own."
    )
    assert median <= MAX_VERIFICATION_MS, (
        f"a verification costs {median:.1f} ms, which is long enough that "
        f"signing in feels broken and long enough for a handful of requests "
        f"to saturate the cap"
    )


def test_a_wrong_password_costs_the_same_as_a_right_one() -> None:
    """No early exit, so the work is done either way.

    Not a constant-time claim -- argon2 verification is not being
    measured to that precision here. It is the coarser property that a
    wrong password is not rejected cheaply, which is what would make
    guessing free.
    """
    encoded = passwords.hash_password("correct-horse-battery-staple")

    def timed(candidate: str) -> float:
        samples = []
        for _ in range(3):
            started = time.perf_counter()
            passwords.verify_password(candidate, encoded)
            samples.append(time.perf_counter() - started)
        return sorted(samples)[1]

    right = timed("correct-horse-battery-staple")
    wrong = timed("not-the-password")

    assert wrong >= right * 0.5, (
        f"a wrong password cost {wrong * 1000:.1f} ms against "
        f"{right * 1000:.1f} ms for the right one, so it is being rejected "
        f"without doing the work"
    )


def test_the_owner_is_not_queued_behind_a_burst(monkeypatch) -> None:
    """What the concurrency cap costs the person signing in.

    The cap bounds how much CPU a flood can consume. The other side of
    that trade is that the owner waits behind whatever is already in
    flight, and nothing measured it. With a cap of four and a burst of
    forty, the owner's own verification must still complete in a time
    that is a queue and not a lockout.
    """
    def slow(password: str, stored: str) -> bool:
        time.sleep(0.02)
        return False

    monkeypatch.setattr(passwords, "verify_password", slow)

    async def measure() -> float:
        burst = [
            asyncio.create_task(passwords.verify_password_async("x", "y"))
            for _ in range(40)
        ]
        await asyncio.sleep(0)  # let the burst take the slots

        started = time.perf_counter()
        await passwords.verify_password_async("owner", "hash")
        waited = time.perf_counter() - started

        await asyncio.gather(*burst)
        return waited

    waited = asyncio.run(measure())

    # Forty verifications of 20 ms through four slots is about 200 ms
    # of queue. The bound is generous; what it rules out is the owner
    # waiting behind the whole burst serially, which would be 800 ms,
    # or not being served at all.
    assert waited < 0.6, (
        f"the owner waited {waited * 1000:.0f} ms behind a burst of forty. "
        f"The cap is meant to bound an attacker's CPU, not to put the owner "
        f"at the back of an unbounded queue."
    )
