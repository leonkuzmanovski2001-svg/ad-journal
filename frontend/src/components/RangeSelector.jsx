/* The one time range, in the topbar.
 *
 * Built from what the design system already has: the `.sel` select the
 * Trades filters use and the `.inp` field the forms use. No new
 * classes.
 *
 * The resolved range is always on screen as text beside the preset, so
 * "Month" also reads "1–6 Oct". That text is the server's, and it
 * describes the range the views are showing -- not the one being typed.
 * A custom range that is refused leaves the previous one applied, and
 * the label stays on the previous one until a new range resolves.
 */

import React, { useEffect, useState } from "react";

export const PRESETS = [
  ["day", "Day"],
  ["week", "Week"],
  ["month", "Month"],
  ["quarter", "Quarter"],
  ["year", "Year"],
  ["all", "All time"],
  ["custom", "Custom"],
];

const DATE = /^\d{4}-\d{2}-\d{2}$/;

export default function RangeSelector({ spec, range, error, onChange }) {
  const [draft, setDraft] = useState({ start: "", end: "" });

  // Entering Custom starts from the range on screen rather than from
  // two blank fields, so the first thing it shows is what is applied.
  useEffect(() => {
    if (spec.preset === "custom" && spec.start && spec.end) {
      setDraft({ start: spec.start, end: spec.end });
    }
  }, [spec]);

  const choose = (preset) => {
    if (preset !== "custom") {
      onChange({ preset });
      return;
    }
    const start = (range && range.start) || (range && range.today) || "";
    const end = (range && range.end) || "";
    setDraft({ start, end });
    if (DATE.test(start) && DATE.test(end)) onChange({ preset, start, end });
  };

  const edit = (key, value) => {
    const next = { ...draft, [key]: value };
    setDraft(next);
    if (DATE.test(next.start) && DATE.test(next.end)) {
      onChange({ preset: "custom", start: next.start, end: next.end });
    }
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", alignItems: "flex-end", gap: 4 }}>
      <div className="filters" style={{ flexWrap: "nowrap" }}>
        <select
          className="sel"
          aria-label="Time range"
          value={spec.preset}
          onChange={(e) => choose(e.target.value)}
        >
          {PRESETS.map(([key, label]) => (
            <option key={key} value={key}>
              {label}
            </option>
          ))}
        </select>
        {spec.preset === "custom" && (
          <>
            <input
              type="date"
              className="inp"
              aria-label="First day"
              style={{ width: "auto", padding: "7px 9px" }}
              value={draft.start}
              max={draft.end || undefined}
              onChange={(e) => edit("start", e.target.value)}
            />
            <span className="dimmer">–</span>
            <input
              type="date"
              className="inp"
              aria-label="Last day"
              style={{ width: "auto", padding: "7px 9px" }}
              value={draft.end}
              min={draft.start || undefined}
              onChange={(e) => edit("end", e.target.value)}
            />
          </>
        )}
        <span
          className="mono small dim"
          style={{ whiteSpace: "nowrap" }}
          title={range ? `Days in ${range.timezone}, inclusive` : undefined}
          aria-live="polite"
        >
          {range ? range.label : "…"}
        </span>
      </div>
      {error && (
        <span className="small" style={{ color: "var(--loss)" }} role="alert">
          {error} Still showing {range ? range.label : "the previous range"}.
        </span>
      )}
    </div>
  );
}
