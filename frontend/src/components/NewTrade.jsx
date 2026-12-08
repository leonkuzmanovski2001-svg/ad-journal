/* Log intent.
 *
 * The warning at the top is not decoration. Everything on this form
 * becomes immutable the moment IBKR reports a matching fill, and the
 * server enforces that -- the form does not disable itself afterwards,
 * because a disabled field is not enforcement and pretending otherwise
 * would be the wrong lesson to teach the person filling it in.
 *
 * The playbook select is empty on a fresh install and says so, rather
 * than offering a starter list. A journal pre-filled with someone
 * else's setups invites filing your trades under a label that does not
 * describe them.
 */

import React, { useEffect, useState } from "react";
import { Shield, X } from "lucide-react";
import { api } from "../api.js";
import { Choices, Field } from "./Pieces.jsx";

const RISK_STEPS = [0.25, 0.5, 0.75, 1, 1.5];

export default function NewTrade({ today, onClose, onArmed, playbooks, vocab }) {
  const [v, setV] = useState({
    symbol: "",
    side: "LONG",
    sec_type: "OPT",
    option_right: null,
    strike: "",
    expiry: "",
    playbook_id: null,
    thesis: "",
    entry_px: "",
    stop_px: "",
    target_px: "",
    risk_pct: 0.75,
    conviction: 3,
    emotion: "Calm",
    on_plan_preopen: "Yes",
    external_signal_ref: "",
  });
  const [context, setContext] = useState(null);
  const [error, setError] = useState(null);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    api
      // The display zone's today, as the server reckons it -- the same
      // day the server snapshots onto the intent when it is armed. The
      // browser's UTC date was used here, and agreed with the server
      // only because the server read UTC too.
      .marketContext(today)
      .then(setContext)
      .catch(() => setContext(null));
  }, [today]);

  const set = (key, value) => setV((prev) => ({ ...prev, [key]: value }));

  const numeric = (x) => (x === "" || x == null ? null : Number(x));
  const r =
    v.entry_px && v.stop_px && v.target_px && Number(v.entry_px) !== Number(v.stop_px)
      ? Math.abs(
          (Number(v.target_px) - Number(v.entry_px)) /
            (Number(v.entry_px) - Number(v.stop_px))
        )
      : null;

  const arm = async () => {
    setSaving(true);
    setError(null);
    try {
      await api.createIntent({
        symbol: v.symbol,
        side: v.side,
        sec_type: v.sec_type,
        option_right: v.sec_type === "OPT" ? v.option_right : null,
        strike: v.sec_type === "OPT" ? numeric(v.strike) : null,
        expiry: v.sec_type === "OPT" && v.expiry ? v.expiry : null,
        playbook_id: v.playbook_id,
        thesis: v.thesis,
        entry_px: numeric(v.entry_px),
        stop_px: numeric(v.stop_px),
        target_px: numeric(v.target_px),
        risk_pct: v.risk_pct,
        conviction: v.conviction,
        emotion: v.emotion,
        on_plan_preopen: v.on_plan_preopen === "Yes",
        external_signal_ref: v.external_signal_ref || null,
      });
      onArmed && onArmed();
      onClose();
    } catch (e) {
      setError(e.message);
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="drawer-wrap" onClick={onClose}>
      <aside className="drawer narrow" onClick={(e) => e.stopPropagation()}>
        <header className="dh">
          <div>
            <div className="dh-sym">Before you click buy</div>
            <div className="dh-sub">
              Thirty seconds. It seals the moment the fill arrives.
            </div>
          </div>
          <button className="icon-btn" onClick={onClose}>
            <X size={16} />
          </button>
        </header>

        <div className="drawer-body">
          <div className="warn">
            <Shield size={13} />
            <span>
              Once IBKR reports a fill none of this can be changed. That is the whole
              point of writing it now.
            </span>
          </div>

          <Field label="Symbol">
            <input
              className="inp"
              value={v.symbol}
              onChange={(e) => set("symbol", e.target.value.toUpperCase())}
              placeholder="Underlying"
            />
          </Field>

          <Field label="Direction">
            <Choices
              options={["LONG", "SHORT"]}
              value={v.side}
              onChange={(x) => set("side", x)}
            />
          </Field>

          <Field label="Instrument">
            <Choices
              options={["OPT", "STK"]}
              value={v.sec_type}
              onChange={(x) => set("sec_type", x)}
            />
          </Field>

          {v.sec_type === "OPT" && (
            <>
              <Field
                label="Contract"
                hint="Optional, and worth filling in. Naming the exact contract is what lets a fill be matched without ambiguity."
              >
                <Choices
                  options={["C", "P"]}
                  value={v.option_right}
                  onChange={(x) => set("option_right", x)}
                  wide
                />
              </Field>
              <div className="triple">
                <div>
                  <label>Strike</label>
                  <input
                    className="inp"
                    value={v.strike}
                    onChange={(e) => set("strike", e.target.value)}
                  />
                </div>
                <div>
                  <label>Expiry</label>
                  <input
                    className="inp"
                    type="date"
                    value={v.expiry}
                    onChange={(e) => set("expiry", e.target.value)}
                  />
                </div>
                <div />
              </div>
            </>
          )}

          <Field label="Playbook">
            <select
              className="sel full"
              value={v.playbook_id ?? ""}
              onChange={(e) =>
                set("playbook_id", e.target.value ? Number(e.target.value) : null)
              }
            >
              <option value="">
                {playbooks.length ? "No playbook" : "No playbooks yet"}
              </option>
              {playbooks.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </select>
          </Field>

          <Field label="Why this, why now">
            <input
              className="inp"
              maxLength={140}
              placeholder="One line"
              value={v.thesis}
              onChange={(e) => set("thesis", e.target.value)}
            />
            <div className="counter mono">{v.thesis.length} / 140</div>
          </Field>

          <div className="triple">
            <div>
              <label>Entry</label>
              <input
                className="inp"
                value={v.entry_px}
                onChange={(e) => set("entry_px", e.target.value)}
              />
            </div>
            <div>
              <label>Stop</label>
              <input
                className="inp"
                value={v.stop_px}
                onChange={(e) => set("stop_px", e.target.value)}
              />
            </div>
            <div>
              <label>Target</label>
              <input
                className="inp"
                value={v.target_px}
                onChange={(e) => set("target_px", e.target.value)}
              />
            </div>
          </div>
          <div className="derived">
            That is a <b className="mono">{r ? `${r.toFixed(2)}R` : "—"}</b> trade if it
            works
          </div>

          <Field label="Risk" hint="Share of the account.">
            <Choices
              options={RISK_STEPS}
              value={v.risk_pct}
              onChange={(x) => set("risk_pct", x)}
              wide
            />
          </Field>

          <Field label="Conviction">
            <Choices
              options={[1, 2, 3, 4, 5]}
              value={v.conviction}
              onChange={(x) => set("conviction", x)}
              wide
            />
          </Field>

          <Field
            label="State of mind"
            hint="Be honest. This is the field that pays for itself."
          >
            <Choices
              options={vocab.emotions}
              value={v.emotion}
              onChange={(x) => set("emotion", x)}
            />
          </Field>

          <Field label="Was this on your plan before the open?">
            <Choices
              options={["Yes", "No"]}
              value={v.on_plan_preopen}
              onChange={(x) => set("on_plan_preopen", x)}
            />
          </Field>

          <Field
            label="External signal reference"
            hint="Leave blank if this was discretionary. Filling it in is what marks the idea as having come from a feed."
          >
            <input
              className="inp"
              maxLength={120}
              value={v.external_signal_ref}
              onChange={(e) => set("external_signal_ref", e.target.value)}
              placeholder="Optional reference"
            />
          </Field>

          {context && (context.regime || context.gamma_note) && (
            <div className="ctx boxed">
              {context.regime && (
                <div className="ctx-row">
                  <b>Regime</b> {context.regime}
                </div>
              )}
              {context.gamma_note && (
                <div className="ctx-row">
                  <b>Context</b> <span className="mono">{context.gamma_note}</span>
                </div>
              )}
            </div>
          )}

          {error && <div className="banner">{error}</div>}
          <button className="save" onClick={arm} disabled={saving || !v.symbol || !v.thesis}>
            {saving ? "Arming…" : "Arm the trade"}
          </button>
        </div>
      </aside>
    </div>
  );
}
