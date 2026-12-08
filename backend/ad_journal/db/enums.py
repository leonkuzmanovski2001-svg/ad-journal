"""Fixed vocabularies.

These are closed sets, enforced by the database. The user cannot add to
them, and that is the design rather than a limitation.

The reason is in the interface copy already: twelve fixed mistake tags,
because adding more breaks the analysis. A vocabulary that grows every
time something goes slightly differently produces a hundred categories
with one trade each, which answers no question. Being forced to file a
new failure under an existing tag is what makes the tag counts mean
something a year later.

The stored value is the label. These are read by a person in a database
client as often as by the application, and `Chased entry` says what it
is where `CHASED_ENTRY` needs a lookup. The trade-off is that renaming a
label is a migration -- which is correct, because renaming one silently
would rewrite history.
"""

from __future__ import annotations

import enum


class Mistake(str, enum.Enum):
    """Twelve. Not eleven, not thirteen."""

    CHASED_ENTRY = "Chased entry"
    NO_PLAN = "No plan"
    MOVED_STOP = "Moved stop"
    OVERSIZED = "Oversized"
    UNDERSIZED = "Undersized"
    REVENGE_TRADE = "Revenge trade"
    FOMO = "FOMO"
    EXITED_EARLY = "Exited early"
    HELD_PAST_THESIS_BREAK = "Held past thesis break"
    IGNORED_REGIME = "Ignored regime"
    LOW_CONVICTION_SETUP = "Low conviction setup"
    OUTSIDE_SESSION = "Outside session"


class ExitReason(str, enum.Enum):
    TARGET_HIT = "Target hit"
    STOP_HIT = "Stop hit"
    TRAILED_OUT = "Trailed out"
    TIME_STOP = "Time stop"
    NEWS = "News"
    CUT_IN_FEAR = "Cut in fear"
    HELD_IN_GREED = "Held in greed"


class Emotion(str, enum.Enum):
    """Recorded before entry, which is what makes it worth recording."""

    CALM = "Calm"
    FOMO = "FOMO"
    REVENGE = "Revenge"
    BORED = "Bored"
    ANXIOUS = "Anxious"
    OVERCONFIDENT = "Overconfident"


class Grade(str, enum.Enum):
    """How the trade was taken, not how it turned out."""

    A = "A"
    B = "B"
    C = "C"
    D = "D"
    F = "F"


class FollowedPlan(str, enum.Enum):
    FULLY = "Fully"
    MOSTLY = "Mostly"
    NO = "No"


class MovedStop(str, enum.Enum):
    NO = "No"
    TIGHTENED = "Tightened"
    WIDENED = "Widened"


class Sizing(str, enum.Enum):
    AS_PLANNED = "As planned"
    OVERSIZED = "Oversized"
    UNDERSIZED = "Undersized"


class Direction(str, enum.Enum):
    LONG = "LONG"
    SHORT = "SHORT"


class ExecutionSide(str, enum.Enum):
    """As the broker reports it."""

    BOT = "BOT"
    SLD = "SLD"


class SecurityType(str, enum.Enum):
    STK = "STK"
    OPT = "OPT"


class OptionRight(str, enum.Enum):
    CALL = "C"
    PUT = "P"


class IntentStatus(str, enum.Enum):
    """The lifecycle of a pre-trade record.

    `ARMED` is editable. `SEALED` is not, ever. `EXPIRED` is an intent
    whose match window passed with no fill, and stays editable because
    nothing was ever sealed against it. `CANCELLED` is one the user
    withdrew before any fill.
    """

    ARMED = "armed"
    SEALED = "sealed"
    EXPIRED = "expired"
    CANCELLED = "cancelled"


class SyncStatus(str, enum.Enum):
    IN_PROGRESS = "in_progress"
    OK = "ok"
    FAILED = "failed"
    TIMEOUT = "timeout"


class SyncErrorCode(str, enum.Enum):
    """A closed set, deliberately.

    There is no column anywhere that can hold an exception string, which
    is what stops one being persisted. Every failure has to be mapped
    onto one of these before it can be recorded, and the mapping is the
    place where a message carrying a token or a connection string gets
    dropped instead of stored.
    """

    NONE = "none"
    HTTP_ERROR = "http_error"
    AUTH_REJECTED = "auth_rejected"
    STATEMENT_NOT_READY = "statement_not_ready"
    MALFORMED_RESPONSE = "malformed_response"
    TIMEOUT = "timeout"
    NETWORK_ERROR = "network_error"
    ALREADY_RUNNING = "already_running"
    NOT_CONFIGURED = "not_configured"
    UNKNOWN = "unknown"
    # The statement's own clock, read in FLEX_STATEMENT_TIMEZONE, does not
    # agree with ours. Nothing from that statement is ingested.
    STATEMENT_CLOCK_UNVERIFIED = "statement_clock_unverified"
    # The statement was generated before our request: IBKR serves one
    # fresh statement per query per day and this is a cached copy of it.
    # See README, "One fresh statement a day".
    STATEMENT_CACHED = "statement_cached"
    # Generated after an earlier sync run's request, which gave up
    # waiting before IBKR finished. Ours, finished late, and not resumed.
    STATEMENT_FROM_EARLIER_REQUEST = "statement_from_earlier_request"
    # The statement lacks a section this application reads: the Flex
    # query is configured differently. Ingesting it would sync an
    # empty journal, successfully, forever.
    STATEMENT_SECTIONS_MISSING = "statement_sections_missing"
    # Ingesting the statement would leave a trade opened by an option
    # expiration. An expiration can only close a position, so the
    # statement says something this application does not read right.
    EXPIRATION_OPENS_POSITION = "expiration_opens_position"
    # A fill IBKR marks closing would open a position. Rebuilding never
    # does this by construction; the check is there for when it does.
    CLOSING_FILL_OPENS_POSITION = "closing_fill_opens_position"
    # IBKR 1018: too many requests from this token. Not the token.
    RATE_LIMITED = "rate_limited"
    # IBKR 1017: the reference code is no longer valid.
    REFERENCE_INVALID = "reference_invalid"
    # IBKR's "please try again shortly" codes other than 1019.
    BROKER_BUSY = "broker_busy"
    # IBKR 1003, 1010, 1014, 1020: the query or the request is refused.
    QUERY_REJECTED = "query_rejected"
    # The rows lack fields the parser needs: the query selects too few.
    STATEMENT_FIELDS_MISSING = "statement_fields_missing"
    # Rows are present and not one could be read. The backstop for a
    # misconfiguration the field list does not know about.
    STATEMENT_UNREADABLE = "statement_unreadable"
    # An option fill, read in FLEX_STATEMENT_TIMEZONE, falls outside
    # FLEX_OPTION_SESSION. Nothing from that statement is ingested.
    FILL_OUTSIDE_SESSION = "fill_outside_session"


class IntentAuditAction(str, enum.Enum):
    UPDATE_REJECTED = "update_rejected"
    DELETE_REJECTED = "delete_rejected"


# Names for the native Postgres enum types. Pinned here rather than left
# to SQLAlchemy's defaults so that a migration and a model can never
# disagree about what a type is called.
ENUM_TYPE_NAMES: dict[type[enum.Enum], str] = {
    Mistake: "mistake",
    ExitReason: "exit_reason",
    Emotion: "emotion",
    Grade: "grade",
    FollowedPlan: "followed_plan",
    MovedStop: "moved_stop",
    Sizing: "sizing",
    Direction: "direction",
    ExecutionSide: "execution_side",
    SecurityType: "security_type",
    OptionRight: "option_right",
    IntentStatus: "intent_status",
    SyncStatus: "sync_status",
    SyncErrorCode: "sync_error_code",
    IntentAuditAction: "intent_audit_action",
}
