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
