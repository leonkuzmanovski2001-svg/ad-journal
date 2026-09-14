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
import { Activity, BookOpen, LayoutGrid, List, Plus, Target } from "lucide-react";
import THEMES from "./themes.js";
import makeCSS from "./css.js";
import makeExtraCSS from "./extra.js";
import { api } from "./api.js";
import SignIn from "./views/SignIn.jsx";
import Dashboard from "./views/Dashboard.jsx";
import Trades from "./views/Trades.jsx";
import Journal from "./views/Journal.jsx";
import Insights from "./views/Insights.jsx";
import Playbooks from "./views/Playbooks.jsx";
import TradeDrawer from "./components/TradeDrawer.jsx";
import NewTrade from "./components/NewTrade.jsx";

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
  const [authed, setAuthed] = useState(null);
  const [vocab, setVocab] = useState(null);
  const [playbooks, setPlaybooks] = useState([]);
  const [sync, setSync] = useState(null);
  const [tradeId, setTradeId] = useState(null);
  const [arming, setArming] = useState(false);
  const [refreshKey, setRefreshKey] = useState(0);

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

  const refresh = () => setRefreshKey((n) => n + 1);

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
            onClick={() => setView(n.k)}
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
              ? new Date(sync.last_run_at).toISOString().slice(11, 16)
              : "never"}
          </div>
        </div>
      </nav>

      <main className="main">
        <header className="topbar">
          <div>
            <h1>{active.label}</h1>
            <p className="tb-sub">{T.note}</p>
          </div>
          <div className="tb-right">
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
          {!vocab ? (
            <div className="loading">Loading…</div>
          ) : (
            <>
              {view === "dashboard" && (
                <Dashboard
                  T={T}
                  openTrade={setTradeId}
                  onLogIntent={() => setArming(true)}
                  refreshKey={refreshKey}
                />
              )}
              {view === "trades" && (
                <Trades
                  T={T}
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
                <Journal refreshKey={refreshKey} onSaved={refresh} />
              )}
              {view === "insights" && <Insights T={T} refreshKey={refreshKey} />}
            </>
          )}
        </div>
      </main>

      {tradeId && vocab && (
        <TradeDrawer
          tradeId={tradeId}
          T={T}
          vocab={vocab}
          onClose={() => setTradeId(null)}
          onSaved={refresh}
        />
      )}
      {arming && vocab && (
        <NewTrade
          playbooks={playbooks.filter((p) => p.is_active)}
          vocab={vocab}
          onClose={() => setArming(false)}
          onArmed={refresh}
        />
      )}
    </div>
  );
}
