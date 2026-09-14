"""Generate an argon2id hash for APP_PASSWORD_HASH.

Reads the password from a prompt that does not echo, and never from a
command-line argument -- an argument lands in the shell history and in
the process table.

Prints the hash. Never prints the password.
"""

from __future__ import annotations

import getpass
import sys

from ad_journal.security.passwords import hash_password


def main() -> int:
    first = getpass.getpass("Password: ")
    if not first:
        print("Empty password. Nothing written.", file=sys.stderr)
        return 1
    second = getpass.getpass("Again: ")
    if first != second:
        print("The two entries do not match. Nothing written.", file=sys.stderr)
        return 1

    print()
    print("Put this in .env as APP_PASSWORD_HASH:")
    print()
    print(hash_password(first))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
