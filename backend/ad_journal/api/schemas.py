"""Request and response shapes.

Intent has two schemas and it matters which is which. `IntentCreate`
carries everything; `IntentUpdate` carries the same fields optionally
and is only ever accepted for an unsealed record. There is no schema
anywhere that permits writing `sealed_at`, `sealed_by_execution_id` or
`status` from a request body -- those are set by the matcher against a
broker fill, and a field the client can write is a field the client can
lie about.
"""

from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ad_journal.db.enums import (
    Direction,
    Emotion,
    ExitReason,
    FollowedPlan,
    Grade,
    IntentStatus,
    Mistake,
    MovedStop,
    OptionRight,
    SecurityType,
    Sizing,
)


class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# ══════════════════════════════════════════════════════════════════════
#  Playbooks
# ══════════════════════════════════════════════════════════════════════


class PlaybookCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    entry_criteria: str | None = Field(default=None, max_length=4000)
    hue_index: int = Field(default=0, ge=0, le=99)
    is_active: bool = True
    sort_order: int = 0

    @field_validator("name")
    @classmethod
    def _trim(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("name cannot be blank")
        return trimmed


class PlaybookUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    entry_criteria: str | None = Field(default=None, max_length=4000)
    hue_index: int | None = Field(default=None, ge=0, le=99)
    is_active: bool | None = None
    sort_order: int | None = None


class PlaybookOut(ORMModel):
    id: int
    name: str
    entry_criteria: str | None
    hue_index: int
    is_active: bool
    sort_order: int
    archived_at: datetime | None


# ══════════════════════════════════════════════════════════════════════
#  Intents
# ══════════════════════════════════════════════════════════════════════


class IntentCreate(BaseModel):
    symbol: str = Field(min_length=1, max_length=20)
    side: Direction
    sec_type: SecurityType = SecurityType.OPT
    option_right: OptionRight | None = None
    strike: float | None = Field(default=None, ge=0)
    expiry: date | None = None

    playbook_id: int | None = None
    thesis: str = Field(min_length=1, max_length=140)
    entry_px: float | None = Field(default=None, ge=0)
    stop_px: float | None = Field(default=None, ge=0)
    target_px: float | None = Field(default=None, ge=0)
    risk_pct: float | None = Field(default=None, ge=0, le=100)

    conviction: int = Field(ge=1, le=5)
    emotion: Emotion
    on_plan_preopen: bool = False

    external_signal_ref: str | None = Field(default=None, max_length=120)

    @field_validator("symbol")
    @classmethod
    def _upper(cls, value: str) -> str:
        return value.strip().upper()


class IntentUpdate(BaseModel):
    """Accepted only while the intent is unsealed.

    Deliberately the same field set as `IntentCreate`, all optional. It
    does not carry `sealed_at`, `status` or `trade_id`; those describe
    what the broker reported and where the record ended up, neither of
    which a client gets to assert.
    """

    symbol: str | None = Field(default=None, min_length=1, max_length=20)
    side: Direction | None = None
    sec_type: SecurityType | None = None
    option_right: OptionRight | None = None
    strike: float | None = Field(default=None, ge=0)
    expiry: date | None = None
    playbook_id: int | None = None
    thesis: str | None = Field(default=None, min_length=1, max_length=140)
    entry_px: float | None = Field(default=None, ge=0)
    stop_px: float | None = Field(default=None, ge=0)
    target_px: float | None = Field(default=None, ge=0)
    risk_pct: float | None = Field(default=None, ge=0, le=100)
    conviction: int | None = Field(default=None, ge=1, le=5)
    emotion: Emotion | None = None
    on_plan_preopen: bool | None = None
    external_signal_ref: str | None = Field(default=None, max_length=120)


class IntentOut(ORMModel):
    id: int
    symbol: str
    side: Direction
    sec_type: SecurityType
    option_right: OptionRight | None
    strike: float | None
    expiry: date | None
    playbook_id: int | None
    playbook_name_at_seal: str | None
    thesis: str
    entry_px: float | None
    stop_px: float | None
    target_px: float | None
    planned_r: float | None
    risk_pct: float | None
    risk_usd: float | None
    conviction: int
    emotion: Emotion
    on_plan_preopen: bool
    regime: str | None
    gamma_note: str | None
    external_signal_ref: str | None
    status: IntentStatus
    sealed_at: datetime | None
    trade_id: int | None
    created_at: datetime

    @property
    def is_sealed(self) -> bool:
        return self.sealed_at is not None


# ══════════════════════════════════════════════════════════════════════
#  Executions, trades, reviews
# ══════════════════════════════════════════════════════════════════════


class ExecutionOut(ORMModel):
    id: int
    side: str
    quantity: float
    price: float
    commission: float
    executed_at: datetime
    is_expiration: bool
    is_void: bool
    # From TWS, before the statement: its commission is not final.
    provisional: bool = False


class TradeOut(ORMModel):
    id: int
    public_ref: str
    symbol: str
    underlying_symbol: str | None
    sec_type: SecurityType
    option_right: OptionRight | None
    strike: float | None
    expiry: date | None
    direction: Direction
    opened_at: datetime
    closed_at: datetime | None
    held_minutes: int | None
    quantity_opened: float
    avg_entry_px: float
    avg_exit_px: float | None
    gross_pnl: float | None
    fees: float
    net_pnl: float | None
    risk_usd: float | None
    realized_r: float | None
    is_open: bool
    expired_worthless: bool
    needs_attention: bool
    # Built from TWS's fills before the statement has them: commission
    # and P&L are not final. See flex.provisional.
    is_provisional: bool = False


class ReviewIn(BaseModel):
    followed_plan: FollowedPlan | None = None
    exit_reason: ExitReason | None = None
    moved_stop: MovedStop | None = None
    sizing: Sizing | None = None
    grade: Grade | None = None
    lesson: str | None = Field(default=None, max_length=90)
    mfe_r: float | None = None
    mae_r: float | None = None
    mistakes: list[Mistake] = Field(default_factory=list)

    @field_validator("mistakes")
    @classmethod
    def _unique(cls, value: list[Mistake]) -> list[Mistake]:
        return list(dict.fromkeys(value))


class ReviewOut(BaseModel):
    trade_id: int
    followed_plan: FollowedPlan | None
    exit_reason: ExitReason | None
    moved_stop: MovedStop | None
    sizing: Sizing | None
    grade: Grade | None
    lesson: str | None
    mfe_r: float | None
    mae_r: float | None
    mistakes: list[Mistake]


class TradeDetail(BaseModel):
    """Everything the trade drawer needs, in one round trip."""

    trade: TradeOut
    intent: IntentOut | None
    review: ReviewOut | None
    executions: list[ExecutionOut]


class TradeRow(TradeOut):
    """A trade as the trades table needs it.

    Carries the few review and intent fields the table shows, so the
    frontend does not have to fetch a detail record per row to render a
    grade. Deliberately a superset of `TradeOut` rather than a separate
    shape, so the two cannot disagree about what a trade is.
    """

    grade: Grade | None = None
    followed_plan: FollowedPlan | None = None
    mistakes: list[Mistake] = Field(default_factory=list)
    playbook_name: str | None = None
    playbook_hue_index: int | None = None
    has_intent: bool = False
    # The day the trade is placed on, in DISPLAY_TIMEZONE: the key the
    # list groups by, decided here so the browser does no zone arithmetic.
    day: date | None = None


class TradeListAggregate(BaseModel):
    """Computed over the whole filtered set, not the returned page.

    A footer reading "12 trades, $400" while the filter selects 300 is
    worse than no footer.
    """

    count: int
    net_pnl: float
    expectancy_r: float | None


class TradeDay(BaseModel):
    """One day's header in the trades list, over the whole filtered set."""

    day: date
    net_pnl: float
    trade_count: int
    win_rate: float
    # Summed over the day's trades that have an R; None when none does.
    r_total: float | None
    r_count: int


class DayFigure(BaseModel):
    day: date
    net_pnl: float


class DayOverview(BaseModel):
    days: int
    best: DayFigure | None
    worst: DayFigure | None
    average: float | None
    green: int
    red: int
    flat: int


class TradeList(BaseModel):
    items: list[TradeRow]
    total: int
    limit: int
    offset: int
    aggregate: TradeListAggregate
    # Every day the filter selects, newest first, and the overview of
    # them. Not paged: a day split by the page still has its whole
    # header, and the overview describes the range rather than a page.
    days: list[TradeDay] = Field(default_factory=list)
    overview: DayOverview | None = None


# ══════════════════════════════════════════════════════════════════════
#  Journal, context, settings
# ══════════════════════════════════════════════════════════════════════


class JournalDayIn(BaseModel):
    adherence: int | None = Field(default=None, ge=1, le=5)
    unplanned_trades: int | None = Field(default=None, ge=0)
    sleep_hours: int | None = Field(default=None, ge=0, le=24)
    energy: int | None = Field(default=None, ge=1, le=5)
    physical_labour: bool | None = None
    overtraded: bool | None = None
    lesson: str | None = Field(default=None, max_length=110)


class JournalDayOut(BaseModel):
    journal_date: date
    adherence: int | None
    unplanned_trades: int | None
    sleep_hours: int | None
    energy: int | None
    physical_labour: bool | None
    overtraded: bool | None
    lesson: str | None
    # Derived, so the form can prefill rather than ask twice.
    net_pnl: float
    trade_count: int
    suggested_unplanned_trades: int


class MarketContextIn(BaseModel):
    regime: str | None = Field(default=None, max_length=120)
    gamma_note: str | None = Field(default=None, max_length=200)
    note: str | None = Field(default=None, max_length=4000)


class MarketContextOut(ORMModel):
    context_date: date
    regime: str | None
    gamma_note: str | None
    note: str | None


class AppSettingsIn(BaseModel):
    account_equity: float | None = Field(default=None, ge=0)


class AppSettingsOut(BaseModel):
    account_equity: float | None
    equity_updated_at: datetime | None
    display_timezone: str


# ══════════════════════════════════════════════════════════════════════
#  Statistics
# ══════════════════════════════════════════════════════════════════════


class RangeOut(BaseModel):
    """A resolved range. `since` and `until` go to every other endpoint."""

    preset: str
    start: date | None
    end: date
    since: datetime | None
    until: datetime | None
    label: str
    today: date
    # None on an empty database: the first-run state, which every view
    # tells apart from a range that merely has nothing in it.
    first_trade_day: date | None
    timezone: str


class EquityPoint(BaseModel):
    d: str
    eq: float


class SummaryOut(BaseModel):
    net: float
    count: int
    win_rate: float
    profit_factor: float | None
    expectancy_r: float | None
    max_drawdown: float
    mistake_cost: float
    curve: list[EquityPoint]


class MatrixCell(BaseModel):
    key: str
    count: int
    net_pnl: float


class MatrixOut(BaseModel):
    accept: MatrixCell
    repeat: MatrixCell
    fix: MatrixCell
    lucky: MatrixCell


class MistakeCost(BaseModel):
    mistake: Mistake
    count: int
    net_pnl: float


class PlaybookPerformance(BaseModel):
    playbook_id: int | None
    name: str
    count: int
    expectancy_r: float
    recent_expectancy_r: float
    decaying: bool


class EmotionPerformance(BaseModel):
    emotion: Emotion
    count: int
    expectancy_r: float


class HourBucket(BaseModel):
    hour: int
    label: str
    net_pnl: float
    count: int


class SignalSplit(BaseModel):
    from_signal_count: int
    from_signal_expectancy_r: float
    from_signal_net: float
    discretionary_count: int
    discretionary_expectancy_r: float
    discretionary_net: float


class DailyPnl(BaseModel):
    day: date
    net_pnl: float
    trade_count: int


class CalendarDay(BaseModel):
    day: date
    in_month: bool
    in_range: bool
    # None when nothing closed that day. 0.0 is a day that traded and
    # netted exactly zero, and the interface draws the two differently.
    net_pnl: float | None
    trade_count: int


class CalendarWeek(BaseModel):
    start: date
    days: list[CalendarDay]
    net_pnl: float
    trade_count: int


class CalendarMonth(BaseModel):
    """One block of the calendar: a month, or a single week.

    `start` and `end` are the days the block is about; `in_month` on a
    day means it lies between them, for a week as for a month.
    """

    kind: str = "month"
    month: date
    start: date
    end: date
    weeks: list[CalendarWeek]
    show_weekends: bool
    net_pnl: float
    trade_count: int


# ══════════════════════════════════════════════════════════════════════
#  Sync
# ══════════════════════════════════════════════════════════════════════


class CalendarMonths(BaseModel):
    months: list[CalendarMonth]


class ExecIdCheckOut(BaseModel):
    """Whether TWS's execId is Flex's execID, in words. Counts only:
    no ID, contract or account. See services.exec_ids."""

    verdict: str | None
    title: str
    detail: str
    # The short form, kept on screen after the long one is dismissed.
    line: str
    seen: bool
    final: bool


class SyncStatusOut(BaseModel):
    configured: bool
    running: bool
    last_run_at: datetime | None
    last_status: str | None
    last_error_code: str | None
    last_http_status: int | None
    executions_new: int | None
    intents_sealed: int | None
    # Rows the last run could not read. Partly unreadable statements are
    # ingested; this is where a rising number shows.
    last_skipped_unreadable: int | None = None
    # Whether the desktop app should sync now that it has opened, and
    # why not when it should not. See services.autosync.
    auto_sync_due: bool = False
    auto_sync_reason: str = "not_configured"
    exec_id_check: ExecIdCheckOut | None = None
    # Whether an Activity sync has already run today, in DISPLAY_TIMEZONE:
    # the desktop Sync button runs one only when none has.
    flex_ran_today: bool = False
    # What a confirmation could not carry over, for a person: provisional
    # fills no statement fill matched, and the reviews held from them.
    unconfirmed_fills: int = 0
    held_reviews: int = 0
    # The run of today's that decided flex_due, if any: what it came to,
    # whether it received a statement, and the days it covered.
    today_run: TodayRunOut | None = None
    # Whether the Activity sync runs now, from the Sync button or on
    # opening, and why (services.autosync.flex_decision).
    flex_due: bool = True
    flex_reason: str = "none_today"
    last_trading_day: date | None = None


class TodayRunOut(BaseModel):
    started_at: datetime
    # Its start in DISPLAY_TIMEZONE, HH:MM, for the Sync result.
    time: str
    status: str
    error_code: str
    statement_received: bool
    # Our own wording for a refusal (flex.clock.explain_refusal).
    explanation: str | None = None
    statement_from_date: date | None = None
    statement_to_date: date | None = None


class FillLineOut(BaseModel):
    """One fill as a person reads it in the Sync result: its day and
    time in DISPLAY_TIMEZONE, its contract, side and quantity."""

    day: date | None
    time: str | None
    contract: str
    side: str | None = None
    quantity: float | None = None


class SkippedFillOut(FillLineOut):
    # flex.provisional: covered, no_side, no_contract or unreadable.
    reason: str


class TwsIngestOut(BaseModel):
    """What one ingest of the TWS capture did: counts, and each fill it
    did not write, with the reason."""

    status: str  # "ok", "busy" (a Flex sync is running) or "off"
    new: int = 0
    skipped_covered: int = 0
    skipped_incomplete: int = 0
    intents_sealed: int = 0
    provisional_today: int = 0
    skipped: list[SkippedFillOut] = Field(default_factory=list)
    # The last day a statement covers: no capture adds a fill on or before it.
    covered_through: date | None = None


class HeldReviewLineOut(BaseModel):
    day: date
    time: str
    contract: str


class ConfirmationOut(BaseModel):
    """Where the TWS fills stand against the statements, one line each."""

    covered_through: date | None
    # The last statement that succeeded: its days, and the fills it confirmed.
    statement_from: date | None
    statement_to: date | None
    confirmed: list[FillLineOut]
    # Provisional fills no statement fill matched, and the reviews held.
    unconfirmed: list[FillLineOut]
    held_reviews: list[HeldReviewLineOut]
    # Provisional fills on days no statement has covered yet.
    awaiting: list[FillLineOut]


class SyncRunOut(BaseModel):
    """What a sync reports back.

    Codes and counts. There is no field here that could carry a message
    from the broker or from an exception.
    """

    status: str
    error_code: str
    http_status: int | None
    attempts: int
    executions_seen: int
    executions_new: int
    intents_sealed: int
    trades_rebuilt: int
    # whenGenerated minus our SendRequest; see ad_journal.flex.clock.
    statement_clock_offset_seconds: int | None
    statement_cached: bool | None
    # Section names from ad_journal.flex.parser.KNOWN_SECTIONS only, and
    # a count of the rest: never a tag name the broker chose.
    statement_sections: list[str] | None
    statement_other_sections: int | None
    skipped_unreadable: int | None
    # Required fields the rows lacked, by Client Portal label; see
    # ad_journal.flex.parser.REQUIRED_FIELDS.
    statement_fields_missing: list[str] | None
    skipped_duplicate_expiration: int | None
    skipped_eae_not_expiration: int | None
    trades_opened_by_expiration: int | None
    trades_opened_by_closing_fill: int | None
    closes_before_window: int | None
    skipped_unsupported_asset: int | None
    statement_wait_seconds: int | None
    requested_new_york_minute: int | None
    statement_not_ready_polls: int | None
    # Our own wording for a refusal, from ad_journal.flex.clock.explain_refusal.
    # Never broker text.
    explanation: str | None
    ambiguous: int
    # Provisional fills (from TWS) on the statement's days, retired now
    # that the statement holds the day; and those of them no statement
    # fill matched, flagged. See flex.provisional.
    provisional_retired: int = 0
    provisional_unconfirmed: int = 0
    reviews_held: int = 0
    # The days the statement covered: its fromDate and toDate.
    statement_from_date: date | None = None
    statement_to_date: date | None = None


class EnumsOut(BaseModel):
    mistakes: list[str]
    exit_reasons: list[str]
    emotions: list[str]
    grades: list[str]
    followed_plan: list[str]
    moved_stop: list[str]
    sizing: list[str]
    directions: list[str]
