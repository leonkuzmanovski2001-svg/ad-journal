"""Static file serving with realpath containment.

A note on types: `mimetypes` does not know `.woff2` on every platform,
and an unknown type is served as `application/octet-stream`. Browsers
load the font anyway, so nothing appears broken -- but relying on that
while also sending `X-Content-Type-Options: nosniff` is relying on two
things that point in opposite directions. The type is registered at
import time instead.

Enforced by tests/test_static_containment.py::test_a_font_is_served_as_a_font.


The frontend is served by the API from a single origin. That means this
process resolves attacker-influenced path strings against a directory,
which is the classic way to hand out `/etc/passwd` or a `.env`.

The authority here is `Path.resolve()` on both the root and the
candidate, followed by a containment check. `resolve()` follows symlinks,
so a symlink inside the static root pointing outside it is caught too --
which a purely textual check on the requested path would miss entirely.

The rejections before the containment check are early exits, not the
guarantee. They exist so that obviously hostile input never reaches the
filesystem at all.

On percent-encoding: by the time a path reaches this function the ASGI
server has already decoded it, so `..%2f` is `../` here. That is the
right place to check, because it is the value that will actually be
used. Checking the raw encoded string instead means chasing every
encoding a client might invent -- double encoding, overlong UTF-8,
mixed case -- and missing one.
"""

from __future__ import annotations

import mimetypes

# Registered rather than assumed. `.woff2` is missing from the system
# table on some platforms, and `nosniff` tells the browser not to guess.
mimetypes.add_type("font/woff2", ".woff2")
mimetypes.add_type("font/woff", ".woff")

from pathlib import Path

# Characters that never legitimately appear in a path we serve.
#
# The backslash matters more than it looks. On Windows it is a path
# separator, so `..\..\.env` traverses; on Linux it is an ordinary
# filename character, so the same request is merely a 404. Rejecting it
# outright means the behaviour does not depend on which host the
# application happens to be running on.
_FORBIDDEN_CHARACTERS = ("\x00", "\\")


def resolve_static_path(root: Path, requested: str) -> Path | None:
    """Resolve `requested` under `root`, or None if it escapes.

    None means "do not serve this". The caller answers 404 -- never 403,
    which would confirm that something is there.
    """
    if any(char in requested for char in _FORBIDDEN_CHARACTERS):
        return None

    relative = requested.lstrip("/")
    if not relative:
        relative = "index.html"

    # An absolute path or a Windows drive letter would make the join
    # below discard the root entirely.
    candidate_path = Path(relative)
    if candidate_path.is_absolute() or candidate_path.drive or candidate_path.root:
        return None

    # Explicit parent references. Containment catches these anyway; this
    # rejects them before touching the filesystem.
    if any(part == ".." for part in candidate_path.parts):
        return None

    try:
        root_real = root.resolve(strict=False)
        resolved = (root_real / candidate_path).resolve(strict=False)
    except (OSError, ValueError, RuntimeError):
        # RuntimeError covers a symlink loop.
        return None

    # The containment check, and the only thing here that is load
    # bearing. `relative_to` raises when `resolved` is not under
    # `root_real`, including when it landed outside via a symlink.
    try:
        resolved.relative_to(root_real)
    except ValueError:
        return None

    return resolved


def is_servable(path: Path | None) -> bool:
    """True when the resolved path is a real file we can hand back."""
    if path is None:
        return False
    try:
        return path.is_file()
    except OSError:
        return False
