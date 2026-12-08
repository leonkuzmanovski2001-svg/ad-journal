/* The trades list, grouped by day.
 *
 * Each day is a section headed by its date, net, count, win rate and R;
 * above the list, an overview of the days in the range. Both come from
 * the server over the whole filtered set (`days` and `overview` on the
 * list response), not from the rows loaded so far, so a day cut by the
 * page still shows its whole day and the overview describes the range
 * (tests/test_drilldown.py::test_the_headers_and_overview_cover_the_whole_filter_not_the_page).
 *
 * A panel elsewhere -- a calendar day, a quadrant, a bar -- opens this
 * view with a `drill`: a filter shown as a chip that says what it is and
 * clears. The server applies it with the panel's own definition of the
 * set, inside the current range.
 */

import React, { useEffect, useState } from "react";
import { AlertTriangle, List, X } from "lucide-react";
import { api, bounds } from "../api.js";
import { fmtTime, held, inRange, money, signed } from "../format.js";
import { Empty, GradePip, Loading, Play, Provisional, Tag } from "../components/Pieces.jsx";
import { dayName } from "../components/Panels.jsx";

const ANY_PLAYBOOK = "Any playbook";
const ANY_GRADE = "Any grade";
const ANY_RESULT = "Win or loss";
const ANY_MISTAKE = "Any mistake";
const PAGE = 200;
const COLUMNS = 10;

const tone = (n) => ((n || 0) >= 0 ? "var(--win)" : "var(--loss)");
const longDay = (iso) => {
  const [y, m, d] = iso.split("-").map(Number);
  return new Date(Date.UTC(y, m - 1, d)).toLocaleString("en-GB", {
    weekday: "short",
    day: "numeric",
    month: "short",
    year: "numeric",
    timeZone: "UTC",
  });
};

export default function Trades({
  T,
  range,
  drill,
  onClearDrill,
  openTrade,
  playbooks,
  vocab,
  refreshKey,
}) {
  const [filters, setFilters] = useState({
    playbook: ANY_PLAYBOOK,
    grade: ANY_GRADE,
    result: ANY_RESULT,
    mistake: ANY_MISTAKE,
  });
  const [data, setData] = useState(null);
  const [more, setMore] = useState(false);
  const [error, setError] = useState(null);
  // The instants of a picked day, resolved by the server like every
  // other range: its midnights are in DISPLAY_TIMEZONE, not the
  // browser's zone. Kept with the day they belong to, so a list is never
  // fetched with the bounds of the day picked before.
  const [picked, setPicked] = useState(null);
  const day = drill && drill.day;

  useEffect(() => {
    if (!day) return undefined;
    let cancelled = false;
    api
      .range({ preset: "custom", start: day, end: day })
      .then((r) => !cancelled && setPicked({ day, within: bounds(r) }))
      .catch((e) => !cancelled && setError(e.message));
    return () => {
      cancelled = true;
    };
  }, [day]);

  const within = day ? (picked && picked.day === day ? picked.within : null) : bounds(range);
  const drillParams = drill && drill.params ? drill.params : {};
  const drillKey = JSON.stringify(drillParams);

  const params = (offset) => {
    const playbook = playbooks.find((p) => p.name === filters.playbook);
    return {
      limit: PAGE,
      offset,
      playbook_id: playbook ? playbook.id : undefined,
      grade: filters.grade === ANY_GRADE ? undefined : filters.grade,
      result:
        filters.result === ANY_RESULT
          ? undefined
          : filters.result === "Winners"
          ? "winners"
          : "losers",
      mistake: filters.mistake === ANY_MISTAKE ? undefined : filters.mistake,
      ...drillParams,
      ...within,
    };
  };

  useEffect(() => {
    if (!within) return undefined;
    let cancelled = false;
    setData(null);
    api
      .trades(params(0))
      .then((d) => !cancelled && setData(d))
      .catch((e) => !cancelled && setError(e.message));
    return () => {
      cancelled = true;
    };
  }, [filters, playbooks, refreshKey, drillKey, within && within.since, within && within.until]);

  const loadMore = () => {
    setMore(true);
    api
      .trades(params(data.items.length))
      .then((next) => setData((prev) => ({ ...prev, items: [...prev.items, ...next.items] })))
      .catch((e) => setError(e.message))
      .finally(() => setMore(false));
  };

  const Sel = ({ k, opts }) => (
    <select
      className="sel"
      value={filters[k]}
      onChange={(e) => setFilters({ ...filters, [k]: e.target.value })}
    >
      {opts.map((o) => (
        <option key={o}>{o}</option>
      ))}
    </select>
  );

  if (error) return <div className="banner">{error}</div>;

  const filtered =
    filters.playbook !== ANY_PLAYBOOK ||
    filters.grade !== ANY_GRADE ||
    filters.result !== ANY_RESULT ||
    filters.mistake !== ANY_MISTAKE;

  // The loaded rows, under the server's day headers. A header whose day
  // has no rows loaded yet is held back until "Show more" reaches it.
  const rowsByDay = new Map();
  (data ? data.items : []).forEach((t) => {
    if (!rowsByDay.has(t.day)) rowsByDay.set(t.day, []);
    rowsByDay.get(t.day).push(t);
  });
  const sections = data ? data.days.filter((d) => rowsByDay.has(d.day)) : [];

  return (
    <div className="stack">
      <div className="filters">
        <Sel k="playbook" opts={[ANY_PLAYBOOK, ...playbooks.map((p) => p.name)]} />
        <Sel k="grade" opts={[ANY_GRADE, ...vocab.grades]} />
        <Sel k="result" opts={[ANY_RESULT, "Winners", "Losers"]} />
        <Sel k="mistake" opts={[ANY_MISTAKE, ...vocab.mistakes]} />
        {drill && (
          <button
            type="button"
            className="chip on drill"
            onClick={onClearDrill}
            aria-label={`Showing ${drill.label} only. Clear it.`}
            title="Clear this filter"
          >
            {drill.label}
            <X size={12} />
          </button>
        )}
        {data && (
          <div className="filter-out">
            {data.aggregate.count} trades,{" "}
            <b style={{ color: tone(data.aggregate.net_pnl) }}>
              {data.aggregate.count ? money(data.aggregate.net_pnl) : "nothing"}
            </b>
            {data.aggregate.expectancy_r != null && (
              <>, averaging {signed(data.aggregate.expectancy_r)}R</>
            )}
          </div>
        )}
      </div>

      {data && data.overview && data.overview.days > 0 && (
        <section className="panel">
          <div className="pad overview">
            <div>
              <b className="mono" style={{ color: tone(data.overview.best.net_pnl) }}>
                {money(data.overview.best.net_pnl)}
              </b>
              <span>best day, {dayName(data.overview.best.day)}</span>
            </div>
            <div>
              <b className="mono" style={{ color: tone(data.overview.worst.net_pnl) }}>
                {money(data.overview.worst.net_pnl)}
              </b>
              <span>worst day, {dayName(data.overview.worst.day)}</span>
            </div>
            <div>
              <b className="mono" style={{ color: tone(data.overview.average) }}>
                {money(data.overview.average)}
              </b>
              <span>average day, over {data.overview.days} traded</span>
            </div>
            <div>
              <b className="mono">
                <span style={{ color: "var(--win)", fontSize: "inherit" }}>
                  {data.overview.green}
                </span>
                {" / "}
                <span style={{ color: "var(--loss)", fontSize: "inherit" }}>
                  {data.overview.red}
                </span>
              </b>
              <span>
                green / red days
                {data.overview.flat ? `, ${data.overview.flat} flat` : ""}
              </span>
            </div>
          </div>
        </section>
      )}

      <section className="panel">
        {!data ? (
          <Loading what="trades" />
        ) : data.items.length === 0 ? (
          <Empty icon={List} title={emptyTitle(range, filtered, drill)}>
            {!range.first_trade_day
              ? "Trades appear here once the sync has pulled fills from IBKR."
              : drill
              ? "Clear the filter above to see the whole range."
              : filtered
              ? `Widen the filters, or the range, to see more.`
              : "Widen the range from the selector above, or choose All time."}
          </Empty>
        ) : (
          <>
            <table className="tbl">
              <thead>
                <tr>
                  <th>Closed</th>
                  <th>Contract</th>
                  <th>Side</th>
                  <th>Playbook</th>
                  <th>Held</th>
                  <th>Grade</th>
                  <th>Plan</th>
                  <th>Mistakes</th>
                  <th className="num">R</th>
                  <th className="num">Profit</th>
                </tr>
              </thead>
              {sections.map((d) => (
                <tbody key={d.day}>
                  <tr className="tday">
                    <td colSpan={COLUMNS}>
                      <div className="tday-row">
                        <span className="tday-date">{longDay(d.day)}</span>
                        <span className="tday-net mono" style={{ color: tone(d.net_pnl) }}>
                          {money(d.net_pnl)}
                        </span>
                        <span>
                          {d.trade_count} trade{d.trade_count === 1 ? "" : "s"}
                        </span>
                        <span>{Math.round(d.win_rate * 100)}% won</span>
                        <span
                          className="mono"
                          title={
                            d.r_count
                              ? `Summed over the ${d.r_count} with a stop recorded`
                              : "No trade this day has a stop recorded"
                          }
                        >
                          {d.r_total == null ? "— R" : `${signed(d.r_total)}R`}
                        </span>
                      </div>
                    </td>
                  </tr>
                  {rowsByDay.get(d.day).map((t) => (
                    <tr key={t.id} onClick={() => openTrade(t.id)}>
                      <td className="mono dim">
                        {fmtTime(t.closed_at || t.opened_at, range.timezone).slice(0, 5)}
                      </td>
                      <td className="sym">
                        {t.underlying_symbol || t.symbol}{" "}
                        {t.strike != null && (
                          <span className="dimmer">
                            {Math.round(t.strike)}
                            {t.option_right}
                          </span>
                        )}
                      </td>
                      <td>
                        <Tag tone={t.direction === "LONG" ? "win" : "loss"}>{t.direction}</Tag>
                        {t.is_provisional && <Provisional />}
                      </td>
                      <td>
                        {t.needs_attention ? (
                          <span className="attention">
                            <AlertTriangle size={11} />
                            ambiguous intent
                          </span>
                        ) : (
                          <Play name={t.playbook_name} hueIndex={t.playbook_hue_index} T={T} />
                        )}
                      </td>
                      <td className="mono dim small">{held(t.held_minutes)}</td>
                      <td>
                        <GradePip g={t.grade} />
                      </td>
                      <td className="dim small">{t.followed_plan || "—"}</td>
                      <td className="dim small">
                        {t.mistakes.length ? t.mistakes.join(", ") : t.grade ? "Clean" : "—"}
                      </td>
                      <td className="mono num" style={{ color: tone(t.realized_r) }}>
                        {t.realized_r == null ? "—" : signed(t.realized_r)}
                      </td>
                      <td
                        className="mono num"
                        style={{ color: tone(t.net_pnl) }}
                        title={t.is_provisional ? "Not final: TWS's prices and commission" : undefined}
                      >
                        {t.net_pnl == null ? "—" : money(t.net_pnl)}
                        {t.is_provisional && t.net_pnl != null && <span className="nf">*</span>}
                      </td>
                    </tr>
                  ))}
                </tbody>
              ))}
            </table>
            {data.items.length < data.total && (
              <div className="more">
                <button type="button" className="chip" onClick={loadMore} disabled={more}>
                  {more
                    ? "Loading…"
                    : `Show more (${data.items.length} of ${data.total} shown)`}
                </button>
              </div>
            )}
          </>
        )}
      </section>
    </div>
  );
}

const emptyTitle = (range, filtered, drill) => {
  if (!range.first_trade_day) return "No trades yet";
  if (drill && drill.day)
    return `Nothing closed ${dayName(drill.day)}${filtered ? " matches those filters" : ""}`;
  if (drill) return `Nothing ${inRange(range)} under ${drill.label}`;
  if (filtered) return `Nothing ${inRange(range)} matches those filters`;
  return `No trades closed ${inRange(range)}`;
};
