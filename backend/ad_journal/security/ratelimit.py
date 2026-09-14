"""A small fixed-window rate limiter for the sign-in route.

In-process and in-memory, which is the right size for a single-user
application running as one process. It resets on restart; an attacker
who can restart the process has already won.

This exists because sign-in is the one unauthenticated route that
accepts a body, and the application has exactly one password. Without a
limiter, an argon2 verification that takes 50ms still allows a great
many attempts per day.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field


@dataclass
class FixedWindowLimiter:
    max_attempts: int
    window_seconds: int
    _hits: dict[str, list[float]] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def check(self, key: str, *, now: float | None = None) -> bool:
        """True when the caller may proceed. Does not record the attempt."""
        current = time.monotonic() if now is None else now
        with self._lock:
            recent = self._recent(key, current)
            return len(recent) < self.max_attempts

    def record(self, key: str, *, now: float | None = None) -> None:
        """Record a failed attempt."""
        current = time.monotonic() if now is None else now
        with self._lock:
            recent = self._recent(key, current)
            recent.append(current)
            self._hits[key] = recent

    def reset(self, key: str) -> None:
        """Forget a caller's failures, after they succeed."""
        with self._lock:
            self._hits.pop(key, None)

    def retry_after(self, key: str, *, now: float | None = None) -> int:
        current = time.monotonic() if now is None else now
        with self._lock:
            recent = self._recent(key, current)
            if not recent:
                return 0
            return max(0, int(recent[0] + self.window_seconds - current) + 1)

    def _recent(self, key: str, now: float) -> list[float]:
        cutoff = now - self.window_seconds
        return [t for t in self._hits.get(key, []) if t > cutoff]


# One limit, and it cannot refuse a correct password.
#
# There were two. The second was a ceiling checked before the password
# was verified, on the reasoning that otherwise every guess costs a real
# argon2 hash and there is no limit at all. Measurement did not support
# it: argon2id here takes 51.5 ms, so two hundred guesses an hour is ten
# seconds of CPU -- under three tenths of a per cent of one core. It was
# never buying protection.
#
# What it did buy was a lockout. A refused request costs the attacker
# nothing -- no hash, and nothing recorded -- so at a request a second
# the window never empties and the owner is refused indefinitely. At
# exactly the ceiling the attacker self-limits and leaves a slot; above
# it, the owner gets in zero times in six hours. Measured, not reasoned
# about.
#
# So: the limit is checked only after the password is verified, and
# only a wrong password can ever be refused by it. What bounds the cost
# of guessing is the semaphore in `passwords`, which caps how many
# verifications run at once -- a bound on work in flight rather than a
# gate in front of the door.
#
# Enforced by tests/test_login_limits.py.
login_limiter = FixedWindowLimiter(max_attempts=8, window_seconds=300)
