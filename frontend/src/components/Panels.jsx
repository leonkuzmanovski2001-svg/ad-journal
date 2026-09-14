/* Matrix and Calendar, carried over from the mock.
 *
 * Both are rendered from API responses rather than computed in the
 * browser from a list of trades. The mock recomputed them client-side
 * because it had the whole dataset in memory; here the server already
 * knows, and two implementations of "which quadrant is this trade in"
 * is one more than the number that can be right.
 */

import React from "react";
import { money } from "../format.js";
import { Empty } from "./Pieces.jsx";

const CELLS = [
  ["accept", "Accept it", "The plan was right, the market wasn't", "dim"],
  ["repeat", "Do it again", "This is the trade you're trying to take", "win"],
  ["fix", "Fix this", "Every one of these was avoidable", "loss"],
  ["lucky", "Got away with it", "Paid for a habit that will cost you later", "warn"],
];

export function Matrix({ data }) {
  if (!data) return null;
  const cell = (key, label, note, tone) => {
    const value = data[key] || { count: 0, net_pnl: 0 };
    return (
      <button className={`mx-cell mx-${tone}`} key={key} type="button">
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

export function Calendar({ daily }) {
  const byDay = {};
  (daily || []).forEach((row) => {
    byDay[row.day] = row.net_pnl;
  });

  const today = new Date();
  const days = [];
  const start = new Date(today);
  start.setDate(start.getDate() - 62);
  while (start.getDay() !== 1) start.setDate(start.getDate() - 1);
  const cursor = new Date(start);
  while (cursor <= today) {
    days.push(new Date(cursor));
    cursor.setDate(cursor.getDate() + 1);
  }

  const values = Object.values(byDay).map(Math.abs);
  const max = values.length ? Math.max(...values, 1) : 1;

  const weeks = [];
  for (let i = 0; i < days.length; i += 7) weeks.push(days.slice(i, i + 7));

  const monthLabel = (week) => week[0].toLocaleString("en", { month: "short" });
  const months = weeks.map((week, i) =>
    i === 0 || monthLabel(week) !== monthLabel(weeks[i - 1]) ? monthLabel(week) : ""
  );

  const iso = (d) => d.toISOString().slice(0, 10);

  return (
    <div>
      <div className="cal-months">
        {months.map((label, i) => (
          <span key={i}>{label}</span>
        ))}
      </div>
      <div className="cal">
        {weeks.map((week, i) => (
          <div className="cal-col" key={i}>
            {week.map((day, j) => {
              const key = iso(day);
              const value = byDay[key];
              const weekend = day.getDay() === 0 || day.getDay() === 6;
              const alpha = value ? 0.24 + Math.min(1, Math.abs(value) / max) * 0.76 : 0;
              return (
                <div
                  key={j}
                  className={`cal-cell ${weekend ? "wknd" : ""} ${
                    value != null ? "live" : ""
                  }`}
                  style={{
                    background:
                      value == null
                        ? "transparent"
                        : `rgba(var(--${value >= 0 ? "win" : "loss"}-rgb),${alpha})`,
                  }}
                  title={value != null ? `${key}  ${money(value)}` : key}
                />
              );
            })}
          </div>
        ))}
      </div>
    </div>
  );
}

export function Bars({ rows, T, AlertIcon }) {
  if (!rows || !rows.length) {
    return (
      <Empty small title="Nothing to compare yet">
        This fills in once trades have been reviewed.
      </Empty>
    );
  }
  return (
    <>
      {rows.map((row) => (
        <div className="pb-row" key={row.key}>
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
        </div>
      ))}
    </>
  );
}
