/* Matrix and Calendar, carried over from the mock.
 *
 * Both are rendered from API responses rather than computed in the
 * browser from a list of trades. The mock recomputed them client-side
 * because it had the whole dataset in memory; here the server already
 * knows, and two implementations of "which quadrant is this trade in"
 * is one more than the number that can be right.
 *
 * Every figure that counts trades opens them: a quadrant, a day, a bar.
 * What it opens is a filter on the trades list that the server applies
 * with the panel's own definition of the set
 * (tests/test_drilldown.py::test_each_panel_opens_exactly_the_trades_it_counted).
 */

import React, { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { api, bounds } from "../api.js";
import { money, money2, moneyCompact } from "../format.js";
import { Empty, Loading } from "./Pieces.jsx";

export const CELLS = [
  ["accept", "Accept it", "The plan was right, the market wasn't", "dim"],
  ["repeat", "Do it again", "This is the trade you're trying to take", "win"],
  ["fix", "Fix this", "Every one of these was avoidable", "loss"],
  ["lucky", "Got away with it", "Paid for a habit that will cost you later", "warn"],
];

export function Matrix({ data, onOpen }) {
  if (!data) return null;
  const cell = (key, label, note, tone) => {
    const value = data[key] || { count: 0, net_pnl: 0 };
    return (
      <button
        className={`mx-cell mx-${tone}`}
        key={key}
        type="button"
        disabled={!value.count}
        title={value.count ? `Open the ${value.count} trades: ${label}` : undefined}
        onClick={() => onOpen && onOpen({ label, params: { quadrant: key } })}
      >
        <span className="mx-label">{label}</span>
        <span className="mx-count">{value.count}</span>
        <span className="mx-pnl">{money(value.net_pnl)}</span>
        <span className="mx-note">{note}</span>
      </button>
    );
  };
  const by = Object.fromEntries(CELLS.map((c) => [c[0], c]));
  return (
    <div className="mx-frame">
      <div className="mx-yaxis">
        <span>Process</span>
      </div>
      <div style={{ flex: 1 }}>
        <div className="mx-xhead">
          <span>Lost money</span>
          <span>Made money</span>
        </div>
        <div className="mx-grid">
          <div className="mx-rowlab">
            Followed
            <br />
            the plan
          </div>
          {cell(...by.accept)}
          {cell(...by.repeat)}
          <div className="mx-rowlab">
            Broke
            <br />
            the plan
          </div>
          {cell(...by.fix)}
          {cell(...by.lucky)}
        </div>
      </div>
    </div>
  );
}

/* The P&L calendar, following the range in the topbar.
 *
 * Day and Week: the one week (Monday to Sunday) containing the range,
 * with a Day's day highlighted. Month: that month. Quarter: its three
 * months. Year, All time, and a custom range longer than a week: every
 * month in the range, newest first, in a scrolling column. There is no
 * month navigation of its own: the range selector is the navigation.
 *
 * Each block is laid out by the server (`/api/stats/calendar` for a
 * week, `/api/stats/calendar/months` for months), which groups days in
 * DISPLAY_TIMEZONE and adds up the weeks; nothing here decides which
 * day a trade is on or what a total is. A day outside the range is
 * drawn dashed and carries nothing, as before, so every total is the
 * range's.
 *
 * A day with no trades is drawn blank, never "$0". A day that traded
 * and netted exactly zero is drawn "$0" with its count.
 *
 * Colour: the cell is a wash of the win or loss colour, between 10% and
 * 45% strong by the size of the day against the block's largest. The
 * ceiling is measured, not chosen: above roughly 50% the theme's text
 * colour drops below 4.5:1 on Neon, Miami and Solar's green, and
 * switching to dark text past that point leaves a band where neither
 * clears it. At 45% every theme keeps its text colour at 4.8:1 or
 * better on both tones -- tests/test_theme_contrast.py holds the ratios.
 *
 * When a figure does not fit its cell -- a narrow window, a wide font --
 * every figure is hidden at once and the cell keeps its colour, with
 * the figures in its tooltip. Measured from the rendered cells rather
 * than guessed from a breakpoint, because the five themes use four
 * different monospaced faces. */

const MAX_ALPHA = 0.45;
const MIN_ALPHA = 0.1;

const parseDay = (iso) => {
  const [y, m, d] = iso.split("-").map(Number);
  return new Date(Date.UTC(y, m - 1, d));
};
const isoDay = (date) => date.toISOString().slice(0, 10);
const monthOf = (iso) => iso.slice(0, 7);
const shiftMonth = (month, by) => {
  const [y, m] = month.split("-").map(Number);
  return new Date(Date.UTC(y, m - 1 + by, 1)).toISOString().slice(0, 7);
};
const mondayOf = (iso) => {
  const d = parseDay(iso);
  d.setUTCDate(d.getUTCDate() - ((d.getUTCDay() + 6) % 7));
  return isoDay(d);
};
const monthName = (month) =>
  parseDay(`${month}-01`).toLocaleString("en", {
    month: "long",
    year: "numeric",
    timeZone: "UTC",
  });
export const dayName = (iso) =>
  parseDay(iso).toLocaleString("en-GB", {
    weekday: "short",
    day: "numeric",
    month: "short",
    timeZone: "UTC",
  });
const trades = (n) => `${n} trade${n === 1 ? "" : "s"}`;
const exact = (n) => (n > 0 ? "+" : "") + money2(n);

/* What the calendar draws for a range: one week, or a span of months.
   A range inside one Monday-to-Sunday week is drawn as that week,
   whatever preset chose it. */
export function calendarPlan(range) {
  const end = range.end;
  const start = range.start || range.first_trade_day || end;
  if (range.preset === "day" || range.preset === "week" || mondayOf(start) === mondayOf(end)) {
    return { week: start, highlight: start === end ? start : null };
  }
  if (range.preset === "quarter") {
    return { first: monthOf(start), last: shiftMonth(monthOf(start), 2) };
  }
  return { first: monthOf(start), last: monthOf(end) };
}

const wash = (value, max) => {
  if (value == null || value === 0) return undefined;
  const alpha = MIN_ALPHA + (MAX_ALPHA - MIN_ALPHA) * Math.min(1, Math.abs(value) / max);
  return `rgba(var(--${value > 0 ? "win" : "loss"}-rgb),${alpha.toFixed(3)})`;
};

const DOW = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const tone = (n) => (n > 0 ? "pos" : n < 0 ? "neg" : "");

export function PnlCalendar({ range, refreshKey, themeKey, onOpenDay }) {
  const plan = calendarPlan(range);
  const key = plan.week ? `w${plan.week}` : `m${plan.first}:${plan.last}`;
  const [loaded, setLoaded] = useState(null);
  const [error, setError] = useState(null);
  const [compact, setCompact] = useState(false);
  const frame = useRef(null);

  useEffect(() => {
    let cancelled = false;
    const within = bounds(range);
    const request = plan.week
      ? api.stats.calendar({ week: plan.week, ...within }).then((block) => [block])
      : api.stats
          .calendarMonths({ first: plan.first, last: plan.last, ...within })
          .then((body) => body.months);
    request
      .then((blocks) => {
        if (cancelled) return;
        setLoaded({ key, blocks });
        setError(null);
      })
      .catch((e) => !cancelled && setError(e.message));
    return () => {
      cancelled = true;
    };
  }, [key, range, refreshKey]);

  // Never the blocks of the range before: a fetch still in flight shows
  // the loading state rather than last month under this month's label.
  const blocks = loaded && loaded.key === key ? loaded.blocks : null;

  // Hidden figures keep their layout (visibility, not display), so the
  // measurement is the same in both states and cannot oscillate.
  const measure = useCallback(() => {
    const el = frame.current;
    if (!el) return;
    const fits = [...el.querySelectorAll(".plc-fit")].every(
      (node) => node.scrollWidth <= node.clientWidth + 0.5
    );
    setCompact(!fits);
  }, []);

  useLayoutEffect(measure, [measure, blocks, themeKey]);
  useEffect(() => {
    const el = frame.current;
    if (!el || typeof ResizeObserver === "undefined") return undefined;
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    // Each theme has its own typeface, fetched the first time the theme
    // is chosen: a measurement taken before it arrives is of the
    // fallback face, which was 4px narrower than Outfit on "+$12.3k".
    const fonts = document.fonts;
    if (fonts && fonts.addEventListener) fonts.addEventListener("loadingdone", measure);
    if (fonts && fonts.ready) fonts.ready.then(measure);
    return () => {
      observer.disconnect();
      if (fonts && fonts.removeEventListener) fonts.removeEventListener("loadingdone", measure);
    };
  }, [measure, blocks]);

  if (error) return <div className="banner">{error}</div>;
  if (!blocks) return <Loading what="the calendar" />;

  return (
    <div
      ref={frame}
      className={`plc ${compact ? "compact" : ""} ${blocks.length > 1 ? "plc-scroll" : ""}`}
    >
      {compact && (
        <p className="plc-note plc-note-top">
          Too narrow for the figures. Hover a day for its result.
        </p>
      )}
      {blocks.map((block) => (
        <CalendarBlock
          key={block.start}
          block={block}
          compact={compact}
          highlight={plan.highlight}
          timezone={range.timezone}
          onOpenDay={onOpenDay}
        />
      ))}
    </div>
  );
}

function CalendarBlock({ block, compact, highlight, timezone, onOpenDay }) {
  const shown = block.show_weekends ? 7 : 5;
  const days = block.weeks.flatMap((w) => w.days);
  const maxDay = Math.max(1, ...days.map((d) => Math.abs(d.net_pnl || 0)));
  const maxWeek = Math.max(1, ...block.weeks.map((w) => Math.abs(w.net_pnl)));
  const columns = {
    gridTemplateColumns: `repeat(${shown}, minmax(0, 1fr)) minmax(0, 1.15fr)`,
  };
  const title =
    block.kind === "week" ? `Week of ${dayName(block.start)}` : monthName(monthOf(block.month));

  const figures = (net, count) => (
    <>
      <span className="plc-v plc-fit mono">{moneyCompact(net)}</span>
      <span className="plc-c plc-fit">{trades(count)}</span>
    </>
  );

  return (
    <div className="plc-block">
      <div className="plc-head">
        <span className="plc-month">{title}</span>
        <div className="plc-sum">
          {block.trade_count ? (
            <>
              <span className={`plc-total ${tone(block.net_pnl)}`}>{money(block.net_pnl)}</span>
              <span className="plc-total-n">{trades(block.trade_count)}</span>
            </>
          ) : (
            <span className="plc-total-n">No closed trades</span>
          )}
        </div>
      </div>

      <div className="plc-grid" style={columns}>
        {DOW.slice(0, shown).map((d) => (
          <span key={d} className="plc-dow" title={d}>
            {compact ? d[0] : d}
          </span>
        ))}
        <span className="plc-dow" title="Week">
          {compact ? "Wk" : "Week"}
        </span>

        {/* A week whose only days in the month are a hidden weekend --
            1 November 2026 is a Sunday -- would be an empty row. When
            that weekend has a trade, weekends are shown and it is not. */}
        {block.weeks
          .filter((week) => week.days.slice(0, shown).some((d) => d.in_month))
          .map((week) => (
            <React.Fragment key={week.start}>
              {week.days.slice(0, shown).map((d) => {
                if (!d.in_month) return <div key={d.day} className="plc-cell out" aria-hidden />;
                const label = dayName(d.day);
                const picked = d.day === highlight ? "pick" : "";
                const number = <span className="plc-d">{Number(d.day.slice(8))}</span>;
                if (d.net_pnl == null) {
                  return (
                    <div
                      key={d.day}
                      className={`plc-cell ${d.in_range ? "" : "off"} ${picked}`}
                      title={d.in_range ? `${label}: no trades` : `${label}: outside the range`}
                    >
                      {number}
                    </div>
                  );
                }
                const summary = `${label}: ${exact(d.net_pnl)}, ${trades(d.trade_count)}`;
                return (
                  <button
                    key={d.day}
                    type="button"
                    className={`plc-cell live ${d.net_pnl === 0 ? "even" : ""} ${picked}`}
                    style={{ background: wash(d.net_pnl, maxDay) }}
                    title={`${summary}. Open these trades.`}
                    aria-label={`${summary}. Open these trades.`}
                    onClick={() => onOpenDay(d.day)}
                  >
                    {number}
                    {figures(d.net_pnl, d.trade_count)}
                  </button>
                );
              })}
              <div
                className={`plc-cell plc-wk ${week.trade_count ? "has" : ""} ${
                  week.trade_count && week.net_pnl === 0 ? "even" : ""
                }`}
                style={{ background: week.trade_count ? wash(week.net_pnl, maxWeek) : undefined }}
                title={
                  week.trade_count
                    ? `Week of ${dayName(week.start)}: ${exact(week.net_pnl)}, ${trades(
                        week.trade_count
                      )}`
                    : undefined
                }
              >
                {week.trade_count ? figures(week.net_pnl, week.trade_count) : null}
              </div>
            </React.Fragment>
          ))}
      </div>

      {block.show_weekends && (
        <p className="plc-note">
          Weekends are shown: one here has trades, read in {timezone}.
        </p>
      )}
    </div>
  );
}

/* Horizontal bars, one row per thing compared. Each row with trades
   behind it opens them when `onOpen` is given. */
export function Bars({ rows, T, AlertIcon, emptyTitle, emptyText, onOpen }) {
  // A row with no trades in the range has no average, and drawing it as
  // 0.0 reads as a setup that broke even. It is left out instead.
  rows = (rows || []).filter((row) => row.count > 0);
  if (!rows.length) {
    return (
      <Empty small title={emptyTitle || "Nothing to compare yet"}>
        {emptyText || "This fills in once trades have been reviewed."}
      </Empty>
    );
  }
  return (
    <>
      {rows.map((row) => {
        const Row = onOpen ? "button" : "div";
        return (
          <Row
            className={`pb-row ${onOpen ? "pb-link" : ""}`}
            key={row.key}
            {...(onOpen
              ? {
                  type: "button",
                  title: `Open the ${row.count} trades: ${row.name}`,
                  onClick: () => onOpen(row),
                }
              : {})}
          >
            <div className="pb-name">
              <i className="pip" style={{ background: row.hue }} />
              {row.name}
              {row.decaying && (
                <span className="decay">
                  {AlertIcon && <AlertIcon size={10} />}
                  losing its edge
                </span>
              )}
            </div>
            <div className="pb-bar">
              <div
                className="pb-fill"
                style={{
                  width: `${Math.min(50, Math.abs(row.value) * 55)}%`,
                  background: row.hue,
                  marginLeft:
                    row.value >= 0
                      ? "50%"
                      : `${50 - Math.min(50, Math.abs(row.value) * 55)}%`,
                }}
              />
            </div>
            <div
              className="pb-num mono"
              style={{ color: row.value >= 0 ? "var(--win)" : "var(--loss)" }}
            >
              {row.value > 0 ? "+" : ""}
              {row.value}
            </div>
            <div className="pb-n mono dimmer">{row.count}</div>
          </Row>
        );
      })}
    </>
  );
}
