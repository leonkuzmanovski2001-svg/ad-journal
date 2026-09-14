"""Reserved symbols for hand-authored fixtures.

Fixtures use these and nothing else. The set is a positive allowlist
rather than a denylist of real tickers, for two reasons: a denylist of
real symbols is unbounded and always incomplete, and committing a list
of symbols to avoid is itself a statement about what someone trades.

Every entry is deliberately not a listed instrument: six characters,
beginning with the reserved `ZZ` prefix, which no US exchange assigns.
"""

RESERVED_SYMBOLS: frozenset[str] = frozenset(
    {
        "ZZALFA",
        "ZZBRVO",
        "ZZCHLI",
        "ZZDLTA",
        "ZZECHO",
        "ZZFOXT",
        "ZZGOLF",
        "ZZHOTL",
    }
)

# Account references used in fixtures. Deliberately the wrong shape for
# a broker-issued account number.
RESERVED_ACCOUNTS: frozenset[str] = frozenset({"ZZ-TEST-ACCOUNT-1", "ZZ-TEST-ACCOUNT-2"})
