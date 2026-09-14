"""Password verification.

The application stores an argon2id hash and never the password. There is
one account, so there is no user lookup and no enumeration surface --
but there is still a timing surface, which is why a failed verification
does the same work as a successful one.
"""

from __future__ import annotations

import asyncio
import weakref

from starlette.concurrency import run_in_threadpool

from argon2 import PasswordHasher
from argon2.exceptions import (
    InvalidHashError,
    VerificationError,
    VerifyMismatchError,
)

_hasher = PasswordHasher()

# Verifying against this costs the same as verifying against a real
# hash. Without it, an unconfigured or malformed APP_PASSWORD_HASH would
# return "no" measurably faster than a wrong password does.
_DUMMY_HASH = _hasher.hash("not-a-password")


def hash_password(password: str) -> str:
    """Produce an argon2id encoded hash."""
    return _hasher.hash(password)


# How many verifications may run at once.
#
# argon2id is deliberately expensive -- 51.5 ms and 64 MiB here -- and
# it is synchronous. Called directly from an async route it holds the
# event loop for its whole duration, so sixty concurrent wrong passwords
# took an unrelated health check from 46 ms to 1551 ms. Off the loop and
# capped, the cost of guessing is bounded by how much work can be in
# flight rather than by a gate that can also refuse the owner.
#
# Four is well above one person signing in and far below the memory a
# hundred concurrent hashes would ask for.
#
# Enforced by tests/test_login_limits.py::test_verification_does_not_block_the_event_loop
# and tests/test_login_limits.py::test_concurrent_verifications_are_capped.
MAX_CONCURRENT_VERIFICATIONS = 4

# One semaphore per event loop, not one for the process.
#
# `asyncio.Semaphore` binds itself to a loop the first time it has to
# make something wait -- not when it is constructed, and not when it is
# acquired without contention. So a module-level instance survives a
# second loop right up until two callers contend on it there, and then
# raises "is bound to a different event loop".
#
# That is a worse failure than an outright one: it needs a second loop
# AND concurrent sign-ins to appear, which is to say it appears under
# load and never in a quiet test. A worker restart, an embedder, a
# script, a test suite all produce the second loop.
#
# Held weakly, so a finished loop does not keep an entry.
#
# Enforced by tests/test_login_limits.py::test_a_single_shared_semaphore_would_have_failed,
# which constructs that exact sequence and observes the error.
_verification_slots: "weakref.WeakKeyDictionary[object, asyncio.Semaphore]" = (
    weakref.WeakKeyDictionary()
)


def _slots() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    existing = _verification_slots.get(loop)
    if existing is None:
        existing = asyncio.Semaphore(MAX_CONCURRENT_VERIFICATIONS)
        _verification_slots[loop] = existing
    return existing


async def verify_password_async(password: str, stored: str) -> bool:
    """Verify off the event loop, with a cap on how many run at once."""
    async with _slots():
        return await run_in_threadpool(verify_password, password, stored)


def verify_password(password: str, encoded_hash: str) -> bool:
    """True when `password` matches `encoded_hash`.

    Returns False for a malformed or empty stored hash rather than
    raising, having still done the work.
    """
    candidate = encoded_hash or _DUMMY_HASH
    try:
        return _hasher.verify(candidate, password) and bool(encoded_hash)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


# `needs_rehash` was here and nothing called it. A line trace of the
# whole suite over this package found it unexecuted, and a search of
# the repository found no caller -- so it was not untested code, it was
# code. Re-hashing a stored password when the parameters change would
# be a real feature; a function nobody calls is the appearance of one.
