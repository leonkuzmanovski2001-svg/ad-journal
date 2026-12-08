/* The API client.
 *
 * Same origin, always. The API serves this bundle in production, so
 * every request here is relative -- there is no base URL to configure
 * and no second origin for the session cookie to be dropped across.
 *
 * `credentials: "same-origin"` rather than "include": the cookie is
 * only ever sent to the origin that set it, and "include" would be a
 * standing instruction to attach it to a cross-origin request if one
 * were ever introduced by mistake.
 */

export class ApiError extends Error {
  constructor(status, code, message, detail) {
    super(message || code || `HTTP ${status}`);
    this.status = status;
    this.code = code;
    this.detail = detail;
  }
}

async function request(path, { method = "GET", body, signal } = {}) {
  const response = await fetch(path, {
    method,
    signal,
    credentials: "same-origin",
    headers: body === undefined ? {} : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });

  if (response.status === 204) return null;

  const text = await response.text();
  let payload = null;
  if (text) {
    try {
      payload = JSON.parse(text);
    } catch {
      payload = null;
    }
  }

  if (!response.ok) {
    const error = payload && payload.error ? payload.error : {};
    throw new ApiError(response.status, error.code, error.message, error.detail);
  }
  return payload;
}

const get = (path) => request(path);
const post = (path, body) => request(path, { method: "POST", body });
const patch = (path, body) => request(path, { method: "PATCH", body });
const put = (path, body) => request(path, { method: "PUT", body });
const del = (path) => request(path, { method: "DELETE" });

const query = (params) => {
  const search = new URLSearchParams();
  Object.entries(params || {}).forEach(([key, value]) => {
    if (value !== undefined && value !== null && value !== "") search.set(key, value);
  });
  const rendered = search.toString();
  return rendered ? `?${rendered}` : "";
};

export const api = {
  login: (password) => post("/api/auth/login", { password }),
  logout: () => post("/api/auth/logout"),
  me: () => get("/api/auth/me"),

  enums: () => get("/api/enums"),
  settings: () => get("/api/settings"),
  saveSettings: (body) => put("/api/settings", body),

  playbooks: (params) => get(`/api/playbooks${query(params)}`),
  createPlaybook: (body) => post("/api/playbooks", body),
  updatePlaybook: (id, body) => patch(`/api/playbooks/${id}`, body),
  deletePlaybook: (id) => del(`/api/playbooks/${id}`),

  intents: (params) => get(`/api/intents${query(params)}`),
  createIntent: (body) => post("/api/intents", body),
  updateIntent: (id, body) => patch(`/api/intents/${id}`, body),
  deleteIntent: (id) => del(`/api/intents/${id}`),

  trades: (params) => get(`/api/trades${query(params)}`),
  trade: (id) => get(`/api/trades/${id}`),
  saveReview: (id, body) => put(`/api/trades/${id}/review`, body),

  journal: (params) => get(`/api/journal${query(params)}`),
  journalDay: (day) => get(`/api/journal/${day}`),
  saveJournalDay: (day, body) => put(`/api/journal/${day}`, body),

  marketContext: (day) => get(`/api/market-context/${day}`),
  saveMarketContext: (day, body) => put(`/api/market-context/${day}`, body),

  syncStatus: () => get("/api/sync/status"),
  execIdSeen: () => post("/api/sync/exec-ids/seen"),

  range: (params) => get(`/api/range${query(params)}`),

  // Every statistic takes the same `since` and `until` as the trades
  // list and the journal, so one resolved range filters every view.
  stats: {
    summary: (params) => get(`/api/stats/summary${query(params)}`),
    matrix: (params) => get(`/api/stats/matrix${query(params)}`),
    daily: (params) => get(`/api/stats/daily${query(params)}`),
    calendar: (params) => get(`/api/stats/calendar${query(params)}`),
    calendarMonths: (params) => get(`/api/stats/calendar/months${query(params)}`),
    mistakeCost: (params) => get(`/api/stats/mistake-cost${query(params)}`),
    byPlaybook: (params) => get(`/api/stats/by-playbook${query(params)}`),
    byEmotion: (params) => get(`/api/stats/by-emotion${query(params)}`),
    byHour: (params) => get(`/api/stats/by-hour${query(params)}`),
    signalSplit: (params) => get(`/api/stats/signal-split${query(params)}`),
  },
};

/* The bounds a resolved range hands to every endpoint. All time has
   neither, and `query` drops a null rather than sending it. */
export const bounds = (range) =>
  range ? { since: range.since, until: range.until } : {};
