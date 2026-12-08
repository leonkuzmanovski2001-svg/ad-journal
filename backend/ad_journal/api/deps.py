"""Request-scoped dependencies.

Everything here resolves off the application instance rather than from
module-level state, for the reason established earlier: a dependency
that reconstructs configuration independently means the application can
validate one thing at startup and serve another at request time.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime

from fastapi import Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from ad_journal.config import Settings
from ad_journal.errors import ApiError
from ad_journal.security.dependencies import settings_dependency
from ad_journal.services.stats import _as_utc


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    """One session per request, rolled back if the handler raises."""
    factory = request.app.state.sessionmaker
    async with factory() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise


@dataclass(frozen=True)
class ListParams:
    limit: int
    offset: int


def list_params(
    limit: int = Query(50, description="Rows to return."),
    offset: int = Query(0, description="Rows to skip."),
    settings: Settings = Depends(settings_dependency),
) -> ListParams:
    """Bounds for every list endpoint.

    Out-of-range values are rejected rather than clamped. Silently
    clamping a request for 10,000 rows to 200 hands back a page that
    looks complete and is not, and the caller has no way to tell -- so
    the first thing built on top of it quietly reports on a fifth of the
    data.

    A negative offset is rejected for the same reason: some databases
    treat it as zero and some as an error, and neither is what the
    caller meant.
    """
    maximum = settings.api_list_limit_max

    if limit < 1:
        raise ApiError(
            status_code=422,
            code="invalid_limit",
            message="limit must be at least 1.",
            extra={"limit": limit, "maximum": maximum},
        )
    if limit > maximum:
        raise ApiError(
            status_code=422,
            code="limit_too_large",
            message=f"limit must be at most {maximum}.",
            extra={"limit": limit, "maximum": maximum},
        )
    if offset < 0:
        raise ApiError(
            status_code=422,
            code="invalid_offset",
            message="offset cannot be negative.",
            extra={"offset": offset},
        )

    return ListParams(limit=limit, offset=offset)


@dataclass(frozen=True)
class RangeParams:
    since: datetime | None
    until: datetime | None


def range_params(
    since: datetime | None = Query(None, description="Inclusive lower bound."),
    until: datetime | None = Query(None, description="Inclusive upper bound."),
) -> RangeParams:
    """`since` and `until`, read the same way by every endpoint that takes them.

    One implementation rather than a pair of parameters repeated on each
    route, so the trades list, the journal and the statistics cannot
    disagree about what a bound means.

    Both are inclusive. A value with no offset is UTC (see
    `stats._as_utc`). Every value is converted to UTC here, so a bound
    that cannot be -- day one at +14:00 is before the first instant a
    `datetime` holds -- is a 422 rather than a 500 from the bind
    processor.

    A range that ends before it begins is refused, not answered with
    nothing. An empty answer is what "no trades in this period" looks
    like, and a caller who swapped the two would read it as that.

    Enforced by tests/test_ranges.py::test_an_inverted_range_is_refused_everywhere
    and tests/test_ranges.py::test_an_unrepresentable_bound_is_refused_everywhere.
    """
    try:
        since = _as_utc(since).astimezone(UTC) if since is not None else None
        until = _as_utc(until).astimezone(UTC) if until is not None else None
    except OverflowError:
        raise ApiError(
            status_code=422,
            code="range_out_of_bounds",
            message="That range begins or ends outside the dates that can be stored.",
        ) from None

    if since is not None and until is not None and since > until:
        raise ApiError(
            status_code=422,
            code="invalid_range",
            message="since must not be later than until.",
        )
    return RangeParams(since=since, until=until)
