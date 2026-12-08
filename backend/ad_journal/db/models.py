"""The schema.

Four record streams converge on a trade:

    intents      what I said I would do, before the fact
    executions   what the broker says happened
    trades       a round-trip position, derived from executions
    reviews      what I concluded, after the fact

There is deliberately no foreign key between `intents` and `executions`.
The broker knows nothing about intent, so the link between them is
produced by a matcher and then frozen. Modelling it as a foreign key
would imply the broker had told us something it never knew.
"""

from __future__ import annotations

import enum as _enum
from datetime import UTC, date, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    false,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import TypeDecorator

from ad_journal.db.enums import (
    ENUM_TYPE_NAMES,
    Direction,
    Emotion,
    ExecutionSide,
    ExitReason,
    FollowedPlan,
    Grade,
    IntentAuditAction,
    IntentStatus,
    Mistake,
    MovedStop,
    OptionRight,
    SecurityType,
    Sizing,
    SyncErrorCode,
    SyncStatus,
)


class UtcDateTime(TypeDecorator):
    """A timestamp that is timezone-aware on every dialect.

    Postgres stores the offset; SQLite does not, so a value written as
    aware comes back naive. Mixing the two raises `can't subtract
    offset-naive and offset-aware datetimes` -- but only on the dialect
    that loses the offset, which is the development one. That is the
    same shape of bug as an enum that constrains in production and not
    in development: it surfaces late and somewhere expensive.

    Naive input is refused rather than assumed to be UTC. A naive
    datetime reaching here means some caller lost track of what its
    clock meant, and guessing on its behalf is how a fill time ends up
    silently five hours out -- which, for a record whose whole purpose
    is that it was written before something else, is not a rounding
    error.
    """

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect):
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError(
                "refusing to store a naive datetime; attach a timezone at the "
                "point where the value was created"
            )
        return value.astimezone(UTC)

    def process_result_value(self, value: datetime | None, dialect):
        if value is None:
            return None
        # SQLite hands back a naive value. It was stored as UTC, so that
        # is what it is.
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)


class Base(DeclarativeBase):
    pass


def enum_column(python_enum: type[_enum.Enum], **kwargs) -> Enum:
    """A native enum on Postgres, a VARCHAR with a CHECK on SQLite.

    `values_callable` stores the label rather than the Python attribute
    name, so what is in the column is what is on the screen.

    `create_constraint=True` is not optional here, and its default is
    False. Without it SQLAlchemy emits a bare VARCHAR on any dialect
    without native enums, which means the development database accepts
    any string at all while production rejects it -- and the vocabulary
    is only fixed in one of the two places it is supposed to be fixed.
    On Postgres this is a no-op, because the native type already
    constrains the column.
    """
    return Enum(
        python_enum,
        name=ENUM_TYPE_NAMES[python_enum],
        values_callable=lambda e: [member.value for member in e],
        native_enum=True,
        create_constraint=True,
        validate_strings=True,
        **kwargs,
    )


# Money and prices are Numeric, never float. A journal that reports a
# net figure assembled from binary floating point will disagree with the
# broker by a cent somewhere, and then the whole number is suspect.
Money = Numeric(18, 4)
Price = Numeric(18, 6)
Quantity = Numeric(18, 6)
Ratio = Numeric(10, 4)

UTC_NOW = func.now()


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        UtcDateTime, nullable=False, server_default=UTC_NOW
    )
    updated_at: Mapped[datetime] = mapped_column(
        UtcDateTime, nullable=False, server_default=UTC_NOW, onupdate=UTC_NOW
    )


# ══════════════════════════════════════════════════════════════════════
#  Playbooks
# ══════════════════════════════════════════════════════════════════════


class Playbook(Base, TimestampMixin):
    """A named setup with its entry criteria.

    Ships empty. There is no seed, no default row, no enum of starter
    strategies anywhere in this repository or its migrations. A new
    install has an empty list and an empty state inviting the first one,
    because a journal pre-filled with someone else's setups is worse
    than an empty one -- it invites filing your trades under a label
    that does not describe them.
    """

    __tablename__ = "playbooks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    entry_criteria: Mapped[str | None] = mapped_column(Text)

    # Index into the active theme's `hues`, so a playbook keeps its
    # colour across all five themes rather than storing one theme's hex.
    hue_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # Archived rather than deleted once a sealed intent refers to it.
    # Deleting one would either orphan a sealed record or cascade into
    # rewriting it.
    archived_at: Mapped[datetime | None] = mapped_column(UtcDateTime)

    intents: Mapped[list["Intent"]] = relationship(back_populates="playbook")

    __table_args__ = (
        UniqueConstraint("name", name="uq_playbooks_name"),
        CheckConstraint("length(trim(name)) > 0", name="ck_playbooks_name_not_blank"),
        CheckConstraint("hue_index >= 0", name="ck_playbooks_hue_index_non_negative"),
    )


# ══════════════════════════════════════════════════════════════════════
#  Intents
# ══════════════════════════════════════════════════════════════════════

# The columns that constitute "what I said I would do". Once `sealed_at`
# is set, none of these may change again -- enforced at the route, in
# the ORM session, and by a database trigger.
#
# This tuple is the single definition of that set. The ORM guard reads
# it, the trigger is generated from it, and a test asserts that every
# column on the table is either listed here or in MUTABLE_AFTER_SEAL, so
# a column added later cannot quietly land outside the guard.
SEALED_COLUMNS: tuple[str, ...] = (
    "symbol",
    "side",
    "sec_type",
    "option_right",
    "strike",
    "expiry",
    "playbook_id",
    "playbook_name_at_seal",
    "thesis",
    "entry_px",
    "stop_px",
    "target_px",
    "planned_r",
    "risk_pct",
    "risk_usd",
    "conviction",
    "emotion",
    "on_plan_preopen",
    "regime",
    "gamma_note",
    "external_signal_ref",
    "created_at",
    "sealed_at",
    "sealed_by_execution_id",
)

# Everything else on the row. These describe where the intent ended up,
# not what it claimed, so they still move after sealing: a trade rebuilt
# from corrected fills gets a new row, and the intent has to follow it.
MUTABLE_AFTER_SEAL: tuple[str, ...] = ("id", "status", "trade_id", "updated_at")


class Intent(Base, TimestampMixin):
    """A pre-trade record, sealed at the first matching fill."""

    __tablename__ = "intents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    # ── Contract ──────────────────────────────────────────────────────
    symbol: Mapped[str] = mapped_column(String(20), nullable=False)
    side: Mapped[Direction] = mapped_column(enum_column(Direction), nullable=False)
    sec_type: Mapped[SecurityType] = mapped_column(
        enum_column(SecurityType), nullable=False, default=SecurityType.OPT
    )
    # Optional. Naming the exact contract makes matching near-exact;
    # leaving it blank falls back to underlying plus side, which gets
    # ambiguous the moment two strikes on one name are armed at once.
    option_right: Mapped[OptionRight | None] = mapped_column(enum_column(OptionRight))
    strike: Mapped[float | None] = mapped_column(Price)
    expiry: Mapped[date | None] = mapped_column(Date)

    # ── The plan ──────────────────────────────────────────────────────
    playbook_id: Mapped[int | None] = mapped_column(
        ForeignKey("playbooks.id", ondelete="RESTRICT")
    )
    # Snapshot taken at seal time. Without it, renaming a playbook
    # rewrites the text displayed inside a sealed record, which makes
    # "sealed" true of the row and false of the screen.
    playbook_name_at_seal: Mapped[str | None] = mapped_column(String(80))

    thesis: Mapped[str] = mapped_column(String(140), nullable=False)
    entry_px: Mapped[float | None] = mapped_column(Price)
    stop_px: Mapped[float | None] = mapped_column(Price)
    target_px: Mapped[float | None] = mapped_column(Price)
    planned_r: Mapped[float | None] = mapped_column(Ratio)
    risk_pct: Mapped[float | None] = mapped_column(Ratio)
    risk_usd: Mapped[float | None] = mapped_column(Money)

    # ── Self-report ───────────────────────────────────────────────────
    conviction: Mapped[int] = mapped_column(Integer, nullable=False)
    emotion: Mapped[Emotion] = mapped_column(enum_column(Emotion), nullable=False)
    on_plan_preopen: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    # ── Context, snapshotted from the day's market_context row ────────
    regime: Mapped[str | None] = mapped_column(String(120))
    gamma_note: Mapped[str | None] = mapped_column(String(200))

    # Optional free-text reference to an external signal. Naming no
    # system: a reference that is present means the idea came from a
    # feed, and blank means it was discretionary. That is the whole
    # model.
    external_signal_ref: Mapped[str | None] = mapped_column(String(120))

    # ── Seal ──────────────────────────────────────────────────────────
    # The broker's fill time, never the server's clock. The server's
    # clock says when we found out; this says when it happened.
    sealed_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    sealed_by_execution_id: Mapped[int | None] = mapped_column(
        ForeignKey("executions.id", ondelete="RESTRICT")
    )
    status: Mapped[IntentStatus] = mapped_column(
        enum_column(IntentStatus), nullable=False, default=IntentStatus.ARMED
    )
    trade_id: Mapped[int | None] = mapped_column(ForeignKey("trades.id", ondelete="SET NULL"))

    playbook: Mapped[Playbook | None] = relationship(back_populates="intents")
    trade: Mapped["Trade | None"] = relationship(
        back_populates="intent", foreign_keys=[trade_id]
    )

    __table_args__ = (
        CheckConstraint("conviction BETWEEN 1 AND 5", name="ck_intents_conviction_range"),
        CheckConstraint("length(trim(thesis)) > 0", name="ck_intents_thesis_not_blank"),
        # A sealed intent must carry both the time and the fill that
        # sealed it. One without the other means the seal is not
        # traceable to a broker record.
        CheckConstraint(
            "(sealed_at IS NULL) = (sealed_by_execution_id IS NULL)",
            name="ck_intents_seal_is_complete",
        ),
        CheckConstraint(
            "(status = 'sealed') = (sealed_at IS NOT NULL)",
            name="ck_intents_status_matches_seal",
        ),
        # One fill seals one intent. Without this, a replayed sync could
        # attach the same execution to two records.
        UniqueConstraint("sealed_by_execution_id", name="uq_intents_sealed_by_execution"),
        Index("ix_intents_status_created", "status", "created_at"),
        Index("ix_intents_symbol_created", "symbol", "created_at"),
        Index("ix_intents_trade", "trade_id"),
    )


class IntentAudit(Base):
    """Append-only record of mutations that were refused.

    Cheap, and it turns "sealed intents cannot be edited" from a claim
    into something with evidence behind it. Records that an attempt
    happened and what it was; never what it tried to write.
    """

    __tablename__ = "intent_audit"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    intent_id: Mapped[int] = mapped_column(
        ForeignKey("intents.id", ondelete="CASCADE"), nullable=False
    )
    at: Mapped[datetime] = mapped_column(
        UtcDateTime, nullable=False, server_default=UTC_NOW
    )
    action: Mapped[IntentAuditAction] = mapped_column(
        enum_column(IntentAuditAction), nullable=False
    )
    http_status: Mapped[int] = mapped_column(Integer, nullable=False)

    __table_args__ = (Index("ix_intent_audit_intent", "intent_id", "at"),)


# ══════════════════════════════════════════════════════════════════════
#  Executions and trades
# ══════════════════════════════════════════════════════════════════════


class Execution(Base):
    """One fill, exactly as the broker reported it.

    Append-only. A correction arrives as a new row plus a flag on the
    old one, never as an edit, so that what the broker said at the time
    stays recoverable.
    """

    __tablename__ = "executions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    # The broker's own identifier, and the idempotency key. Flex reports
    # overlap between runs by design; this is what makes re-ingesting
    # the same statement a no-op.
    exec_id: Mapped[str] = mapped_column(String(80), nullable=False)
    order_id: Mapped[str | None] = mapped_column(String(80))
    perm_id: Mapped[str | None] = mapped_column(String(80))

    account_ref: Mapped[str] = mapped_column(String(40), nullable=False)

    # The broker's contract identifier. A better grouping key than
    # symbol plus strike plus expiry, because it survives a symbol
    # change and cannot be assembled wrongly.
    conid: Mapped[str] = mapped_column(String(40), nullable=False)
    symbol: Mapped[str] = mapped_column(String(40), nullable=False)
    underlying_symbol: Mapped[str | None] = mapped_column(String(20))
    sec_type: Mapped[SecurityType] = mapped_column(enum_column(SecurityType), nullable=False)
    option_right: Mapped[OptionRight | None] = mapped_column(enum_column(OptionRight))
    strike: Mapped[float | None] = mapped_column(Price)
    expiry: Mapped[date | None] = mapped_column(Date)
    multiplier: Mapped[float] = mapped_column(Quantity, nullable=False, default=1)

    side: Mapped[ExecutionSide] = mapped_column(enum_column(ExecutionSide), nullable=False)
    quantity: Mapped[float] = mapped_column(Quantity, nullable=False)
    price: Mapped[float] = mapped_column(Price, nullable=False)
    proceeds: Mapped[float | None] = mapped_column(Money)
    commission: Mapped[float] = mapped_column(Money, nullable=False, default=0)
    currency: Mapped[str] = mapped_column(String(8), nullable=False, default="USD")

    executed_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
    open_close: Mapped[str | None] = mapped_column(String(4))

    # The broker's own flags, including cancellation and correction
    # markers. Stored verbatim because they are the broker's words about
    # its own record.
    notes_codes: Mapped[str | None] = mapped_column(String(120))

    # An expiration that the broker reports as its own event rather than
    # something inferred from a position closing with no closing fill.
    is_expiration: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    # Superseded by a correction. The row stays; the trade is rebuilt
    # without it. A sealed intent is never unsealed by this.
    is_void: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # IBKR marks this fill closing, and nothing in the statement opened
    # the position: it was opened before the statement's window. Not
    # part of any trade, so outside R and expectancy; IBKR's realised
    # P&L for it is kept below. Recomputed on every rebuild.
    # Server-side default as well: a row written by anything other than
    # the ORM is not a close before the window unless it says so.
    closes_before_window: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    # IBKR's fifoPnlRealized for this fill, as reported.
    ibkr_realized_pnl: Mapped[float | None] = mapped_column(Money)

    # ── Live fills from TWS ───────────────────────────────────────────
    # A fill seen in TWS during the session, before any Activity
    # statement held it. Its `exec_id` is TWS's own with a `tws:` prefix,
    # so it can never collide with a statement's. Its commission is
    # TWS's, and not final. See ad_journal.flex.provisional.
    provisional: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    # When an Activity sync covering its day retired it. A retired fill
    # is also void, so no trade is built from it, and it is kept rather
    # than deleted: a seal made against it points here, and a seal's
    # fill cannot be removed (intents.sealed_by_execution_id, RESTRICT).
    superseded_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    # The statement's fill it was matched to when retired, by ID or by
    # contract, side, quantity, price and time. Not a foreign key: it
    # records a match, it does not own anything.
    confirmed_by_execution_id: Mapped[int | None] = mapped_column(Integer)
    # Retired with no statement fill matched: flagged, for a person.
    unconfirmed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )

    trade_id: Mapped[int | None] = mapped_column(ForeignKey("trades.id", ondelete="SET NULL"))
    sync_run_id: Mapped[int | None] = mapped_column(
        ForeignKey("sync_runs.id", ondelete="SET NULL")
    )
    ingested_at: Mapped[datetime] = mapped_column(
        UtcDateTime, nullable=False, server_default=UTC_NOW
    )

    trade: Mapped["Trade | None"] = relationship(back_populates="executions")

    __table_args__ = (
        UniqueConstraint("exec_id", name="uq_executions_exec_id"),
        CheckConstraint("quantity > 0", name="ck_executions_quantity_positive"),
        CheckConstraint("price >= 0", name="ck_executions_price_non_negative"),
        CheckConstraint("multiplier > 0", name="ck_executions_multiplier_positive"),
        Index("ix_executions_position_key", "account_ref", "conid", "executed_at"),
        Index("ix_executions_executed_at", "executed_at"),
        Index("ix_executions_trade", "trade_id"),
    )


class Trade(Base, TimestampMixin):
    """A round-trip position, derived entirely from executions.

    Nothing here is authored. The whole row can be dropped and rebuilt
    from `executions`, which is what makes a late or corrected fill safe
    to ingest.
    """

    __tablename__ = "trades"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    public_ref: Mapped[str] = mapped_column(String(24), nullable=False)

    account_ref: Mapped[str] = mapped_column(String(40), nullable=False)
    conid: Mapped[str] = mapped_column(String(40), nullable=False)
    symbol: Mapped[str] = mapped_column(String(40), nullable=False)
    underlying_symbol: Mapped[str | None] = mapped_column(String(20))
    sec_type: Mapped[SecurityType] = mapped_column(enum_column(SecurityType), nullable=False)
    option_right: Mapped[OptionRight | None] = mapped_column(enum_column(OptionRight))
    strike: Mapped[float | None] = mapped_column(Price)
    expiry: Mapped[date | None] = mapped_column(Date)
    direction: Mapped[Direction] = mapped_column(enum_column(Direction), nullable=False)

    opened_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
    closed_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    held_minutes: Mapped[int | None] = mapped_column(Integer)

    quantity_opened: Mapped[float] = mapped_column(Quantity, nullable=False)
    avg_entry_px: Mapped[float] = mapped_column(Price, nullable=False)
    avg_exit_px: Mapped[float | None] = mapped_column(Price)

    gross_pnl: Mapped[float | None] = mapped_column(Money)
    fees: Mapped[float] = mapped_column(Money, nullable=False, default=0)
    net_pnl: Mapped[float | None] = mapped_column(Money)

    # Measured from the actual average fill against the intent's stop,
    # so a slipped entry shows up as a worse R rather than being
    # smoothed away against the price that was planned.
    risk_usd: Mapped[float | None] = mapped_column(Money)
    realized_r: Mapped[float | None] = mapped_column(Ratio)

    is_open: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    expired_worthless: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    # Set when the matcher found several armed intents it could not tell
    # apart. Matching the wrong intent to a trade is worse than leaving
    # the link empty, so it declines and flags instead of guessing.
    needs_attention: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    # Built from at least one provisional fill (TWS, not yet in an
    # Activity statement): its commission and P&L are not final.
    is_provisional: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )

    rebuilt_at: Mapped[datetime | None] = mapped_column(UtcDateTime)

    executions: Mapped[list[Execution]] = relationship(back_populates="trade")
    intent: Mapped[Intent | None] = relationship(
        back_populates="trade", foreign_keys=[Intent.trade_id], uselist=False
    )
    review: Mapped["Review | None"] = relationship(back_populates="trade", uselist=False)

    __table_args__ = (
        UniqueConstraint("public_ref", name="uq_trades_public_ref"),
        CheckConstraint("quantity_opened > 0", name="ck_trades_quantity_positive"),
        CheckConstraint(
            "closed_at IS NULL OR closed_at >= opened_at", name="ck_trades_closed_after_open"
        ),
        Index("ix_trades_closed_at", "closed_at"),
        Index("ix_trades_position_key", "account_ref", "conid", "opened_at"),
    )


# ══════════════════════════════════════════════════════════════════════
#  Reviews
# ══════════════════════════════════════════════════════════════════════


class Review(Base, TimestampMixin):
    """What was concluded afterwards. Editable forever, on purpose.

    The asymmetry with `intents` is the entire design. Intent is sealed
    because a claim you can revise once you know the outcome is not
    evidence. A conclusion is supposed to change as you learn more.
    """

    __tablename__ = "reviews"

    trade_id: Mapped[int] = mapped_column(
        ForeignKey("trades.id", ondelete="CASCADE"), primary_key=True
    )

    followed_plan: Mapped[FollowedPlan | None] = mapped_column(enum_column(FollowedPlan))
    exit_reason: Mapped[ExitReason | None] = mapped_column(enum_column(ExitReason))
    moved_stop: Mapped[MovedStop | None] = mapped_column(enum_column(MovedStop))
    sizing: Mapped[Sizing | None] = mapped_column(enum_column(Sizing))
    grade: Mapped[Grade | None] = mapped_column(enum_column(Grade))
    lesson: Mapped[str | None] = mapped_column(String(90))

    # Entered by hand. The Flex service reports fills, not the excursion
    # between them, so these cannot be derived from anything we hold.
    mfe_r: Mapped[float | None] = mapped_column(Ratio)
    mae_r: Mapped[float | None] = mapped_column(Ratio)

    trade: Mapped[Trade] = relationship(back_populates="review")
    mistakes: Mapped[list["ReviewMistake"]] = relationship(
        back_populates="review", cascade="all, delete-orphan"
    )


class ReviewMistake(Base):
    """A join table rather than an array column.

    The cost panel groups by mistake across every trade. That is an
    index scan here and a full scan with unnesting if these were packed
    into one column.
    """

    __tablename__ = "review_mistakes"

    review_trade_id: Mapped[int] = mapped_column(
        ForeignKey("reviews.trade_id", ondelete="CASCADE"), primary_key=True
    )
    mistake: Mapped[Mistake] = mapped_column(enum_column(Mistake), primary_key=True)

    review: Mapped[Review] = relationship(back_populates="mistakes")

    __table_args__ = (Index("ix_review_mistakes_mistake", "mistake"),)


class HeldReview(Base):
    """A review whose trade did not survive an Activity sync.

    Written on a trade built from provisional fills, when the statement
    held no fill the trade's opening one could be matched to -- or when
    two provisional trades' reviews would land on one confirmed trade.
    Never dropped silently: kept here, whole, and counted on the sync
    status until a person deals with it. See ad_journal.flex.provisional.
    """

    __tablename__ = "held_reviews"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    held_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
    # What the review was of: the trade's reference, contract and opening
    # moment, and the fill that opened it. Not foreign keys: the trade is
    # gone, and the fill is kept anyway (retired, not deleted).
    trade_ref: Mapped[str] = mapped_column(String(24), nullable=False)
    symbol: Mapped[str] = mapped_column(String(40), nullable=False)
    opened_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
    opening_execution_id: Mapped[int | None] = mapped_column(Integer)

    followed_plan: Mapped[FollowedPlan | None] = mapped_column(enum_column(FollowedPlan))
    exit_reason: Mapped[ExitReason | None] = mapped_column(enum_column(ExitReason))
    moved_stop: Mapped[MovedStop | None] = mapped_column(enum_column(MovedStop))
    sizing: Mapped[Sizing | None] = mapped_column(enum_column(Sizing))
    grade: Mapped[Grade | None] = mapped_column(enum_column(Grade))
    lesson: Mapped[str | None] = mapped_column(String(90))
    mfe_r: Mapped[float | None] = mapped_column(Ratio)
    mae_r: Mapped[float | None] = mapped_column(Ratio)

    mistakes: Mapped[list["HeldReviewMistake"]] = relationship(
        back_populates="held_review", cascade="all, delete-orphan"
    )


class HeldReviewMistake(Base):
    __tablename__ = "held_review_mistakes"

    held_review_id: Mapped[int] = mapped_column(
        ForeignKey("held_reviews.id", ondelete="CASCADE"), primary_key=True
    )
    mistake: Mapped[Mistake] = mapped_column(enum_column(Mistake), primary_key=True)

    held_review: Mapped[HeldReview] = relationship(back_populates="mistakes")


# ══════════════════════════════════════════════════════════════════════
#  Daily records
# ══════════════════════════════════════════════════════════════════════


class JournalDay(Base, TimestampMixin):
    """The end-of-day questions. One row per trading date."""

    __tablename__ = "journal_days"

    journal_date: Mapped[date] = mapped_column(Date, primary_key=True)

    adherence: Mapped[int | None] = mapped_column(Integer)
    unplanned_trades: Mapped[int | None] = mapped_column(Integer)
    sleep_hours: Mapped[int | None] = mapped_column(Integer)
    energy: Mapped[int | None] = mapped_column(Integer)
    physical_labour: Mapped[bool | None] = mapped_column(Boolean)
    overtraded: Mapped[bool | None] = mapped_column(Boolean)
    lesson: Mapped[str | None] = mapped_column(String(110))

    __table_args__ = (
        CheckConstraint(
            "adherence IS NULL OR adherence BETWEEN 1 AND 5", name="ck_journal_adherence"
        ),
        CheckConstraint("energy IS NULL OR energy BETWEEN 1 AND 5", name="ck_journal_energy"),
        CheckConstraint(
            "unplanned_trades IS NULL OR unplanned_trades >= 0",
            name="ck_journal_unplanned_non_negative",
        ),
        CheckConstraint(
            "sleep_hours IS NULL OR sleep_hours BETWEEN 0 AND 24",
            name="ck_journal_sleep_range",
        ),
    )


class MarketContext(Base, TimestampMixin):
    """Conditions recorded once per morning.

    Every intent armed that day snapshots these onto itself, so the
    sealed record carries the context it was formed under without asking
    for the same two sentences before every trade.
    """

    __tablename__ = "market_context"

    context_date: Mapped[date] = mapped_column(Date, primary_key=True)
    regime: Mapped[str | None] = mapped_column(String(120))
    gamma_note: Mapped[str | None] = mapped_column(String(200))
    note: Mapped[str | None] = mapped_column(Text)


# ══════════════════════════════════════════════════════════════════════
#  Operations
# ══════════════════════════════════════════════════════════════════════


class SyncRun(Base):
    """One attempt to pull from the broker.

    There is no column here that can hold an exception string, and that
    is deliberate rather than an omission. `error_code` is a closed
    vocabulary, so every failure has to be mapped onto one before it can
    be recorded -- and the mapping is where a message carrying a token
    or a connection string gets dropped instead of stored.
    """

    __tablename__ = "sync_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    started_at: Mapped[datetime] = mapped_column(
        UtcDateTime, nullable=False, server_default=UTC_NOW
    )
    finished_at: Mapped[datetime | None] = mapped_column(UtcDateTime)

    status: Mapped[SyncStatus] = mapped_column(
        enum_column(SyncStatus), nullable=False, default=SyncStatus.IN_PROGRESS
    )
    error_code: Mapped[SyncErrorCode] = mapped_column(
        enum_column(SyncErrorCode), nullable=False, default=SyncErrorCode.NONE
    )
    http_status: Mapped[int | None] = mapped_column(Integer)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    executions_seen: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    executions_new: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    intents_sealed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # The statement's `whenGenerated`, read in FLEX_STATEMENT_TIMEZONE,
    # minus our clock at SendRequest. A fresh statement is a few seconds
    # positive; see ad_journal.flex.clock for what the rest means. Null
    # when the run never got as far as a statement.
    statement_clock_offset_seconds: Mapped[int | None] = mapped_column(Integer)
    # A cached copy: dated before our request and served without a single
    # not-ready reply. Recorded as its own fact, not left to be read off
    # the offset; see ad_journal.flex.clock.refusal_code. Null when the
    # run never got as far as a statement.
    statement_cached: Mapped[bool | None] = mapped_column(Boolean)
    # How many times IBKR answered 1019, not ready, before the statement.
    # Every fresh statement observed took at least one; every cached copy
    # took none. A second signal, kept beside the first.
    statement_not_ready_polls: Mapped[int | None] = mapped_column(Integer)
    # Our clock at the SendRequest this run's statement answers. For a
    # resume, the original run's request, not this run's start.
    requested_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    # Set when this run did not send a request of its own but resumed
    # one an earlier run made and gave up on: that run's id. Without it
    # a later reader cannot tell why a statement generated well before
    # this run started was accepted. See ad_journal.flex.client.
    resumed_from_run_id: Mapped[int | None] = mapped_column(Integer)
    # Which sections the statement had, as a bitmask over
    # ad_journal.flex.parser.KNOWN_SECTIONS, and how many it had that are
    # not on that list. Integers, so the broker's tag names never reach
    # a column; comparing rows shows a query's shape changing. Null
    # when the run never got as far as a statement.
    statement_sections: Mapped[int | None] = mapped_column(Integer)
    statement_other_sections: Mapped[int | None] = mapped_column(Integer)
    # Rows the parser did not ingest, by reason; see
    # ad_journal.flex.parser.SKIP_REASONS. A statement whose rows are
    # quietly dropped looks, from the journal, like a quiet month.
    skipped_unreadable: Mapped[int | None] = mapped_column(Integer)
    skipped_duplicate_expiration: Mapped[int | None] = mapped_column(Integer)
    skipped_eae_not_expiration: Mapped[int | None] = mapped_column(Integer)
    # How many trades the ingest would have opened with an expiration.
    # Nonzero only on a refused run; see ad_journal.flex.ingest.
    trades_opened_by_expiration: Mapped[int | None] = mapped_column(Integer)
    trades_opened_by_closing_fill: Mapped[int | None] = mapped_column(Integer)
    # Fills IBKR marks closing that arrived while the position was flat:
    # closes of positions opened before the statement's window.
    closes_before_window: Mapped[int | None] = mapped_column(Integer)
    # Rows of an asset category this application does not read (CASH,
    # futures, bonds ...). Counted, never built into a trade.
    skipped_unsupported_asset: Mapped[int | None] = mapped_column(Integer)
    # For a statement generated for our request: seconds from our
    # SendRequest to the statement in hand, and the New York minute of
    # day (0-1439) the request went out. Null for a cached copy. A few
    # weeks of these are when to schedule the daily sync.
    statement_wait_seconds: Mapped[int | None] = mapped_column(Integer)
    requested_new_york_minute: Mapped[int | None] = mapped_column(Integer)
    # Which required fields the statement's rows lacked, as a bitmask
    # over ad_journal.flex.parser.REQUIRED_FIELDS. Zero when none were.
    statement_fields_missing: Mapped[int | None] = mapped_column(Integer)
    # The statement's identity: the first 63 bits of its SHA-256, an
    # integer so no column here holds text. What "already ingested"
    # is decided by; see ad_journal.tools.ingest_kept_statement.
    statement_digest: Mapped[int | None] = mapped_column(BigInteger)
    # True for a run that processed a kept statement rather than one it
    # fetched, and the run that fetched it, when that run is in this
    # database. Its requested_at is the fetching run's, recorded.
    ingested_from_kept: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    kept_from_run_id: Mapped[int | None] = mapped_column(Integer)
    # The days the statement says it covers (its fromDate and toDate).
    # Provisional fills on these days are retired by this run, and no
    # later capture adds one on or before the last of them.
    statement_from_date: Mapped[date | None] = mapped_column(Date)
    statement_to_date: Mapped[date | None] = mapped_column(Date)

    __table_args__ = (Index("ix_sync_runs_started_at", "started_at"),)


class AppSettings(Base, TimestampMixin):
    """Single-row runtime settings, distinct from environment config.

    Account equity lives here rather than being parsed from a broker NAV
    section, so the Flex query stays as narrow as possible.
    """

    __tablename__ = "app_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    account_equity: Mapped[float | None] = mapped_column(Money)
    equity_updated_at: Mapped[datetime | None] = mapped_column(UtcDateTime)

    __table_args__ = (CheckConstraint("id = 1", name="ck_app_settings_single_row"),)
