/* Small shared pieces, carried over from the mock.
 *
 * `Play` differs from the mock in one way: the mock coloured a playbook
 * by its index in a hard-coded array, so a colour was a position in a
 * list. Here it comes from the playbook's own stored `hue_index`, which
 * is what lets a playbook keep its colour when another is added above
 * it.
 */

import React from "react";
import { hueFor } from "../format.js";

/* A trade or fill from TWS that the Activity statement has not confirmed
   yet: in every figure, and marked wherever it is listed. */
export const Provisional = () => (
  <span className="prov" title="From TWS. Commission and P&L are not final until the morning sync.">
    PROVISIONAL
  </span>
);

export const Tag = ({ children, tone }) => (
  <span className={`tag ${tone || ""}`}>{children}</span>
);

export const GradePip = ({ g }) =>
  g ? (
    <span
      className={`grade grade-${
        "AB".includes(g) ? "win" : g === "C" ? "warn" : "loss"
      }`}
    >
      {g}
    </span>
  ) : (
    <span className="dimmer">—</span>
  );

export const Play = ({ name, hueIndex, T }) => {
  if (!name) return <span className="no-intent">No intent recorded</span>;
  return (
    <span className="play">
      <i style={{ background: hueFor(T, hueIndex) }} />
      {name}
    </span>
  );
};

/* The state a fresh install is actually in.
 *
 * Given the same attention as a populated view, because it is the first
 * thing anyone sees and the one least likely to have been exercised. */
export const Empty = ({ icon: Icon, title, children, action, small }) => (
  <div className={`empty ${small ? "small" : ""}`}>
    {Icon && (
      <span className="empty-icon">
        <Icon size={19} />
      </span>
    )}
    <h4>{title}</h4>
    {children && <p>{children}</p>}
    {action}
  </div>
);

export const Loading = ({ what }) => (
  <div className="loading">Loading {what}…</div>
);

export const Choices = ({ options, value, onChange, wide, tone }) => (
  <div className="choices">
    {options.map((option) => (
      <button
        key={String(option)}
        type="button"
        className={`chip ${wide ? "wide" : ""} ${
          value === option ? `on ${tone || ""}` : ""
        }`}
        onClick={() => onChange(option)}
      >
        {String(option)}
      </button>
    ))}
  </div>
);

export const Field = ({ label, hint, children }) => (
  <div className="q">
    <label>
      {label}
      {hint && <span className="hint">{hint}</span>}
    </label>
    {children}
  </div>
);
