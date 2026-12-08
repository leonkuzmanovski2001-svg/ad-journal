/* Formatting helpers, carried over from the mock.
 *
 * `money` uses a true minus sign rather than a hyphen, as the mock
 * does. It is the difference between a column of numbers that lines up
 * and one that almost does.
 */

export const money = (n) =>
  (n < 0 ? "−" : "") +
  "$" +
  Math.abs(n || 0).toLocaleString("en-US", { maximumFractionDigits: 0 });

export const money2 = (n) =>
  (n < 0 ? "−" : "") +
  "$" +
  Math.abs(n || 0).toLocaleString("en-US", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });

/* "+$1.2k", "−$340", "$0": a figure that fits a calendar cell. Signed,
   because a cell's colour is not the only thing saying which way the
   day went, and with the same true minus sign as `money`. The unit is
   chosen after rounding, so 999.6 reads "$1k" rather than "$1000". */
export const moneyCompact = (n) => {
  const value = Number(n) || 0;
  const sign = value > 0 ? "+" : value < 0 ? "−" : "";
  const a = Math.abs(value);
  const one = (x) => x.toFixed(1).replace(/\.0$/, "");
  let body;
  if (Math.round(a) < 1000) body = String(Math.round(a));
  else if (Number(one(a / 1000)) < 100) body = `${one(a / 1000)}k`;
  else if (Math.round(a / 1000) < 1000) body = `${Math.round(a / 1000)}k`;
  else body = `${one(a / 1e6)}M`;
  return `${sign}$${body}`;
};

/* The calendar date of an instant. Given a zone, in that zone: a list
   shown under "1–6 Oct" dates a trade the way the range and the
   calendar placed it, not by the UTC date its timestamp happens to
   start with. Without one, the UTC date, as before. "en-CA" is the
   locale whose short date is YYYY-MM-DD. */
export const fmtDate = (value, timeZone) => {
  if (!value) return "";
  if (!timeZone) return String(value).slice(0, 10);
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return "";
  return new Intl.DateTimeFormat("en-CA", {
    timeZone,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(d);
};

/* The wall-clock time of an instant, HH:MM:SS. Given a zone, in that
   zone, for the same reason as `fmtDate`; without one, UTC. */
export const fmtTime = (value, timeZone) => {
  if (!value) return "";
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return "";
  if (!timeZone) return d.toISOString().slice(11, 19);
  return new Intl.DateTimeFormat("en-GB", {
    timeZone,
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hourCycle: "h23",
  }).format(d);
};

export const held = (minutes) =>
  minutes == null ? "—" : minutes < 60 ? `${minutes}m` : `${(minutes / 60).toFixed(1)}h`;

export const signed = (n, digits = 2) =>
  n == null ? "—" : `${n > 0 ? "+" : ""}${Number(n).toFixed(digits)}`;

export const pct = (n, digits = 1) =>
  n == null ? "—" : `${(n * 100).toFixed(digits)}%`;

/* A playbook keeps its colour across all five themes by storing an
   index into the active theme's `hues` rather than one theme's hex. */
export const hueFor = (theme, index) => theme.hues[(index || 0) % theme.hues.length];

/* "in 1–6 Oct", but "on 6 Oct": a range of one day reads as a day. */
export const inRange = (range) =>
  `${range.start && range.start === range.end ? "on" : "in"} ${range.label}`;
