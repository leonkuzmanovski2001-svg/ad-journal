/* The shell.
 *
 * Five rail items rather than the mock's four: the mock had no
 * playbooks view because it had a hard-coded array of them.
 *
 * View state is local, exactly as in the mock. No router: five views
 * with no URL state to speak of, and adding a routing library to
 * express `useState("dashboard")` would be more surface than the thing
 * it replaces.
 */

import React, { useCallback, useEffect, useMemo, useState } from "react";
import { Activity, BookOpen, LayoutGrid, List, Plus, RefreshCw, Target, X } from "lucide-react";
import THEMES from "./themes.js";
import makeCSS from "./css.js";
import makeExtraCSS from "./extra.js";
import { api } from "./api.js";
import { fmtTime } from "./format.js";
import SignIn from "./views/SignIn.jsx";
import Dashboard from "./views/Dashboard.jsx";
import Trades from "./views/Trades.jsx";
import Journal from "./views/Journal.jsx";
import Insights from "./views/Insights.jsx";
import Playbooks from "./views/Playbooks.jsx";
import TradeDrawer from "./components/TradeDrawer.jsx";
import NewTrade from "./components/NewTrade.jsx";
import RangeSelector from "./components/RangeSelector.jsx";
import SyncResult from "./components/SyncResult.jsx";
import { dayName } from "./components/Panels.jsx";
import { useDesktop } from "./desktop.js";

const NAV = [
  { k: "dashboard", label: "Desk", icon: LayoutGrid },
  { k: "trades", label: "Trades", icon: List },
  { k: "playbooks", label: "Playbooks", icon: Target },
  { k: "journal", label: "Journal", icon: BookOpen },
  { k: "insights", label: "Insights", icon: Activity },
];

const THEME_KEY = "ad-journal-theme";

export default function App() {
  const [themeKey, setThemeKey] = useState(() => {
    try {
      const stored = localStorage.getItem(THEME_KEY);
      return stored && THEMES[stored] ? stored : "neon";
    } catch {
      return "neon";
    }
  });
  const [view, setView] = useState("dashboard");
  // What a panel opened: a day on the calendar, a quadrant, a bar. The
  // Trades view shows only that set until it is cleared, the range
  // changes, or another view is chosen. { label, day } or { label, params }.
  const [drill, setDrill] = useState(null);
  const [authed, setAuthed] = useState(null);
  const [vocab, setVocab] = useState(null);
  const [playbooks, setPlaybooks] = useState([]);
  const [sync, setSync] = useState(null);
  const [tradeId, setTradeId] = useState(null);
  const [arming, setArming] = useState(false);
  const [refreshKey, setRefreshKey] = useState(0);
  // One range for every view. Not remembered across visits: the
  // default is the current month, every time, so opening the journal
  // never lands on a range chosen weeks ago and left in place.
  const [rangeSpec, setRangeSpec] = useState({ preset: "month" });
  const [range, setRange] = useState(null);
  const [rangeError, setRangeError] = useState(null);
  const [wake, setWake] = useState(0);
  const desktop = useDesktop();
  const [syncing, setSyncing] = useState(false);
  const [syncMsg, setSyncMsg] = useState(null);

  const T = THEMES[themeKey];
  const css = useMemo(() => makeCSS(T) + makeExtraCSS(T), [themeKey]);

  useEffect(() => {
    try {
      localStorage.setItem(THEME_KEY, themeKey);
    } catch {
      /* a theme preference is not worth an error */
    }
  }, [themeKey]);

  useEffect(() => {
    api
      .me()
      .then(() => setAuthed(true))
      .catch(() => setAuthed(false));
  }, []);

  const reloadPlaybooks = useCallback(
    () => api.playbooks({ limit: 200 }).then(setPlaybooks).catch(() => setPlaybooks([])),
    []
  );

  useEffect(() => {
    if (!authed) return;
    api.enums().then(setVocab).catch(() => setVocab(null));
    reloadPlaybooks();
    api.syncStatus().then(setSync).catch(() => setSync(null));
  }, [authed, reloadPlaybooks, refreshKey]);

  // Resolved by the server, because the boundaries are midnights in
  // DISPLAY_TIMEZONE and the browser's zone may not be that one.
  useEffect(() => {
    if (!authed) return;
    let cancelled = false;
    api
      .range(rangeSpec)
      .then((resolved) => {
        if (cancelled) return;
        setRange(resolved);
        setRangeError(null);
      })
      .catch((e) => !cancelled && setRangeError(e.message));
    return () => {
      cancelled = true;
    };
  }, [authed, rangeSpec, refreshKey, wake]);

  // "Day" resolved yesterday is yesterday. Re-resolve when the tab comes
  // back, so a journal left open overnight does not keep showing it.
  useEffect(() => {
    const onVisible = () => document.visibilityState === "visible" && setWake((n) => n + 1);
    document.addEventListener("visibilitychange", onVisible);
    return () => document.removeEventListener("visibilitychange", onVisible);
  }, []);

  const refresh = () => setRefreshKey((n) => n + 1);

  // The desktop window tells the page when a TWS capture has gone into
  // the journal (provisional), every fifteen minutes and on Sync; every
  // figure on the page reloads.
  useEffect(() => {
    const onCapture = () => setRefreshKey((n) => n + 1);
    window.addEventListener("tws-capture", onCapture);
    return () => window.removeEventListener("tws-capture", onCapture);
  }, []);

  const openDrill = (picked) => {
    setDrill(picked);
    setView("trades");
  };
  const openDay = (picked) => openDrill({ label: `Closed ${dayName(picked)}`, day: picked });

  // Whether TWS's execId is Flex's execID: shown once in full when a
  // verdict is recorded, then only as its line under the sync status.
  // See services.exec_ids.
  const check = sync && sync.exec_id_check;
  const dismissCheck = () => {
    setSync((s) => s && { ...s, exec_id_check: { ...s.exec_id_check, seen: true } });
    api.execIdSeen().catch(() => {});
  };

  // The desktop app's sync. The window's own Python runs it, holding
  // SYNC_SECRET; this page only asks, and shows the answer in words.
  const showSync = (result) => {
    if (!result) return;
    setSyncMsg(result);
    if (result.ran) refresh();
  };
  const runSync = () => {
    if (!desktop || syncing) return;
    setSyncing(true);
    setSyncMsg(null);
    desktop
      .sync()
      .then(showSync)
      .catch(() => setSyncMsg({ tone: "bad", title: "The sync could not be started.", detail: "" }))
      .finally(() => setSyncing(false));
  };
  // The last Sync result, kept by the launcher (data/last_sync_result.json),
  // opened again from the rail after it was dismissed or the app restarted.
  const openLastSync = () => {
    if (!desktop || !desktop.last_result) return;
    desktop
      .last_result()
      .then((result) =>
        setSyncMsg(
          result || { tone: "", title: "No sync has run from this window yet.", detail: "" }
        )
      )
      .catch(() => {});
  };

  // Once per opening of the window. Whether it is due -- once a day,
  // after 11:00, never twice -- is the server's call (services.autosync).
  const [autoAsked, setAutoAsked] = useState(false);
  useEffect(() => {
    if (!authed || !desktop || autoAsked) return;
    setAutoAsked(true);
    setSyncing(true);
    desktop
      .auto_sync()
      .then(showSync)
      .catch(() => {})
      .finally(() => setSyncing(false));
  }, [authed, desktop, autoAsked]);

  if (authed === null) {
    return (
      <div className="root">
        <style>{css}</style>
        <div className="loading">Loading…</div>
      </div>
    );
  }

  if (!authed) {
    return (
      <div className="root">
        <style>{css}</style>
        <SignIn onSignedIn={() => setAuthed(true)} />
      </div>
    );
  }

  const active = NAV.find((n) => n.k === view) || NAV[0];

  return (
    <div className="root">
      <style>{css}</style>

      <nav className="rail">
        <div className="logo">
          <span>A</span>D
        </div>
        {NAV.map((n) => (
          <button
            key={n.k}
            className={`rail-btn ${view === n.k ? "on" : ""}`}
            onClick={() => {
              setView(n.k);
              setDrill(null);
            }}
          >
            <n.icon size={15} />
            {n.label}
          </button>
        ))}
        <div className="rail-foot">
          <div className="sync">
            <span
              className="dot"
              style={
                sync && sync.configured
                  ? undefined
                  : { background: "var(--dimmer)", boxShadow: "none" }
              }
            />
            {sync && sync.configured ? "Synced from IBKR" : "Sync not configured"}
          </div>
          <div
            className={`sync-t mono ${
              sync && sync.last_status === "failed" ? "err" : ""
            }`}
          >
            {sync && sync.last_run_at
              ? range
                ? fmtTime(sync.last_run_at, range.timezone).slice(0, 5)
                : "…"
              : "never"}
          </div>
          {check && (
            <div
              className={`check-line ${check.final ? "final" : ""}`}
              title={check.detail || undefined}
            >
              {check.line}
            </div>
          )}
          {sync && (sync.unconfirmed_fills > 0 || sync.held_reviews > 0) && (
            <div
              className="sync-flag"
              title="Provisional fills from TWS that the Activity statement did not confirm. Their seals stay on them; their reviews are held, not lost."
            >
              {sync.unconfirmed_fills > 0 &&
                `${sync.unconfirmed_fills} TWS fill${sync.unconfirmed_fills === 1 ? "" : "s"} not confirmed by the statement. `}
              {sync.held_reviews > 0 &&
                `${sync.held_reviews} review${sync.held_reviews === 1 ? "" : "s"} held.`}
            </div>
          )}
          {desktop && sync && sync.configured && (
            <button type="button" className="sync-btn" onClick={runSync} disabled={syncing}>
              <RefreshCw size={12} />
              {syncing ? "Syncing…" : "Sync"}
            </button>
          )}
          {desktop && desktop.last_result && (
            <button type="button" className="sync-last" onClick={openLastSync} disabled={syncing}>
              Last sync result
            </button>
          )}
        </div>
      </nav>

      <main className="main">
        <header className="topbar">
          <div style={{ minWidth: 200 }}>
            <h1>{active.label}</h1>
            <p className="tb-sub">{T.note}</p>
          </div>
          {/* Allowed to wrap: a custom range adds two date fields, and
              without this they pushed "Log intent" off the edge. */}
          <div
            className="tb-right"
            style={{ flexShrink: 1, flexWrap: "wrap", justifyContent: "flex-end", rowGap: 10 }}
          >
            <RangeSelector
              spec={rangeSpec}
              range={range}
              error={rangeError}
              onChange={(spec) => {
                setRangeSpec(spec);
                setDrill(null);
              }}
            />
            <div className="swatches">
              {Object.entries(THEMES).map(([key, theme]) => (
                <button
                  key={key}
                  className={`sw ${key === themeKey ? "on" : ""}`}
                  onClick={() => setThemeKey(key)}
                  title={theme.label}
                  style={{
                    background: `linear-gradient(135deg, ${theme.v.accent} 0 50%, ${theme.v.grad2} 50% 100%)`,
                  }}
                />
              ))}
            </div>
            <button className="primary" onClick={() => setArming(true)}>
              <Plus size={13} />
              Log intent
            </button>
          </div>
        </header>

        <div className="content">
          {check && check.verdict && !check.seen && (
            <div className={`sync-msg check ${check.final ? "good" : ""}`} role="status">
              <div>
                <p>{check.title}</p>
                {check.detail && <p>{check.detail}</p>}
              </div>
              <button
                type="button"
                className="icon-btn"
                aria-label="Dismiss"
                onClick={dismissCheck}
              >
                <X size={12} />
              </button>
            </div>
          )}
          <SyncResult result={syncMsg} onClose={() => setSyncMsg(null)} />
          {!vocab || !range ? (
            <div className="loading">Loading…</div>
          ) : (
            <>
              {view === "dashboard" && (
                <Dashboard
                  T={T}
                  themeKey={themeKey}
                  range={range}
                  openTrade={setTradeId}
                  openDay={openDay}
                  openDrill={openDrill}
                  onLogIntent={() => setArming(true)}
                  refreshKey={refreshKey}
                />
              )}
              {view === "trades" && (
                <Trades
                  T={T}
                  range={range}
                  drill={drill}
                  onClearDrill={() => setDrill(null)}
                  openTrade={setTradeId}
                  playbooks={playbooks}
                  vocab={vocab}
                  refreshKey={refreshKey}
                />
              )}
              {view === "playbooks" && (
                <Playbooks T={T} playbooks={playbooks} reload={reloadPlaybooks} />
              )}
              {view === "journal" && (
                <Journal range={range} refreshKey={refreshKey} onSaved={refresh} />
              )}
              {view === "insights" && (
                <Insights T={T} range={range} refreshKey={refreshKey} openDrill={openDrill} />
              )}
            </>
          )}
        </div>
      </main>

      {tradeId && vocab && (
        <TradeDrawer
          tradeId={tradeId}
          timeZone={range && range.timezone}
          T={T}
          vocab={vocab}
          onClose={() => setTradeId(null)}
          onSaved={refresh}
        />
      )}
      {arming && vocab && range && (
        <NewTrade
          today={range && range.today}
          playbooks={playbooks.filter((p) => p.is_active)}
          vocab={vocab}
          onClose={() => setArming(false)}
          onArmed={refresh}
        />
      )}
    </div>
  );
}
