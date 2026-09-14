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

export const fmtDate = (value) => (value ? String(value).slice(0, 10) : "");

export const fmtTime = (value) => {
  if (!value) return "";
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? "" : d.toISOString().slice(11, 19);
};

export const held = (minutes) =>
  minutes == null ? "—" : minutes < 60 ? `${minutes}m` : `${(minutes / 60).toFixed(1)}h`;

export const signed = (n, digits = 2) =>
  n == null ? "—" : `${n > 0 ? "+" : ""}${Number(n).toFixed(digits)}`;

export const pct = (n, digits = 1) =>
  n == null ? "—" : `${(n * 100).toFixed(digits)}%`;

export const todayISO = () => new Date().toISOString().slice(0, 10);

/* A playbook keeps its colour across all five themes by storing an
   index into the active theme's `hues` rather than one theme's hex. */
export const hueFor = (theme, index) => theme.hues[(index || 0) % theme.hues.length];
