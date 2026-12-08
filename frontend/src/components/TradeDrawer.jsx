/* The trade drawer.
 *
 * The sealed block renders `playbook_name_at_seal` rather than looking
 * the playbook up by id. Renaming a playbook must not rewrite the text
 * inside a sealed record, otherwise "sealed" is true of the row and
 * false of the screen.
 */

import React, { useEffect, useState } from "react";
import { Lock, X } from "lucide-react";
import { api } from "../api.js";
import { fmtTime, money, money2, signed } from "../format.js";
import { Choices, Empty, Field, GradePip, Loading, Play, Provisional, Tag } from "./Pieces.jsx";

const BLANK = {
  followed_plan: null,
  exit_reason: null,
  moved_stop: null,
  sizing: null,
  grade: null,
  lesson: "",
  mfe_r: "",
  mae_r: "",
  mistakes: [],
};

export default function TradeDrawer({ tradeId, timeZone, onClose, onSaved, T, vocab }) {
  const [detail, setDetail] = useState(null);
  const [form, setForm] = useState(BLANK);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState(null);

  useEffect(() => {
    let cancelled = false;
    api
      .trade(tradeId)
      .then((data) => {
        if (cancelled) return;
        setDetail(data);
        setForm(
          data.review
            ? {
                ...data.review,
                lesson: data.review.lesson || "",
                mfe_r: data.review.mfe_r ?? "",
                mae_r: data.review.mae_r ?? "",
              }
            : BLANK
        );
      })
      .catch((e) => !cancelled && setError(e.message));
    return () => {
      cancelled = true;
    };
  }, [tradeId]);

  const set = (key, value) => setForm((prev) => ({ ...prev, [key]: value }));

  const save = async () => {
    setSaving(true);
    setError(null);
    try {
      await api.saveReview(tradeId, {
        ...form,
        lesson: form.lesson || null,
        mfe_r: form.mfe_r === "" ? null : Number(form.mfe_r),
        mae_r: form.mae_r === "" ? null : Number(form.mae_r),
      });
      onSaved && onSaved();
      onClose();
    } catch (e) {
      setError(e.message);
    } finally {
      setSaving(false);
    }
  };

  const t = detail && detail.trade;
  const intent = detail && detail.intent;

  return (
    <div className="drawer-wrap" onClick={onClose}>
      <aside className="drawer" onClick={(e) => e.stopPropagation()}>
        <header className="dh">
          <div>
            <div className="dh-sym">
              {t ? (
                <>
                  {t.underlying_symbol || t.symbol}{" "}
                  {t.strike != null && (
                    <span className="dimmer">
                      {Math.round(t.strike)}
                      {t.option_right}
                    </span>
                  )}{" "}
                  <Tag tone={t.direction === "LONG" ? "win" : "loss"}>{t.direction}</Tag>
                </>
              ) : (
                "Trade"
              )}
            </div>
            <div className="dh-sub">
              {intent ? (
                <Play
                  name={intent.playbook_name_at_seal}
                  hueIndex={intent.playbook_id}
                  T={T}
                />
              ) : (
                <span className="no-intent">No intent recorded</span>
              )}
              <span className="mono dimmer">{t ? t.public_ref : ""}</span>
            </div>
          </div>
          <button className="icon-btn" onClick={onClose}>
            <X size={16} />
          </button>
        </header>

        <div className="drawer-body">
          {!detail && !error && <Loading what="the trade" />}
          {error && <div className="banner">{error}</div>}

          {t && t.is_provisional && (
            <div className="prov-note">
              <Provisional /> From TWS, before the Activity statement. Commission and profit
              are not final; the next sync replaces these fills with the statement's.
            </div>
          )}
          {t && (
            <div className="res-strip">
              <div>
                <span className="k">Profit{t.is_provisional ? " (not final)" : ""}</span>
                <span
                  className="v"
                  style={{ color: (t.net_pnl || 0) >= 0 ? "var(--win)" : "var(--loss)" }}
                >
                  {t.net_pnl == null ? "—" : money2(t.net_pnl)}
                </span>
              </div>
              <div>
                <span className="k">Result</span>
                <span className="v">
                  {t.realized_r == null ? "—" : `${signed(t.realized_r)}R`}
                </span>
              </div>
              <div>
                <span className="k">Planned</span>
                <span className="v dim">
                  {intent && intent.planned_r != null ? `${intent.planned_r}R` : "—"}
                </span>
              </div>
              <div>
                <span className="k">Best / worst</span>
                <span className="v dim">
                  {form.mfe_r === "" || form.mfe_r == null ? "—" : form.mfe_r} /{" "}
                  {form.mae_r === "" || form.mae_r == null ? "—" : form.mae_r}
                </span>
              </div>
              <div>
                <span className="k">Fees{t.is_provisional ? " (not final)" : ""}</span>
                <span className="v dim">{money2(t.fees)}</span>
              </div>
            </div>
          )}

          {intent ? (
            <section className="sealed">
              <div className="seal-bar">
                <Lock size={11} />
                <span>
                  {intent.sealed_at
                    ? `Sealed when the first fill landed, ${fmtTime(intent.sealed_at, timeZone)}`
                    : "Not sealed"}
                </span>
              </div>
              <div className="seal-body">
                <p className="thesis">{intent.thesis}</p>
                <div className="kv-grid">
                  <div>
                    <span className="k">Entry</span>
                    <span className="v mono">
                      {intent.entry_px == null ? "—" : Number(intent.entry_px).toFixed(2)}
                    </span>
                  </div>
                  <div>
                    <span className="k">Stop</span>
                    <span className="v mono">
                      {intent.stop_px == null ? "—" : Number(intent.stop_px).toFixed(2)}
                    </span>
                  </div>
                  <div>
                    <span className="k">Target</span>
                    <span className="v mono">
                      {intent.target_px == null ? "—" : Number(intent.target_px).toFixed(2)}
                    </span>
                  </div>
                  <div>
                    <span className="k">Risk</span>
                    <span className="v mono">
                      {intent.risk_pct == null
                        ? "—"
                        : `${intent.risk_pct}% of account${
                            intent.risk_usd != null ? `, ${money(intent.risk_usd)}` : ""
                          }`}
                    </span>
                  </div>
                  <div>
                    <span className="k">Conviction</span>
                    <span className="v conv">
                      {"▰".repeat(intent.conviction)}
                      <i>{"▱".repeat(5 - intent.conviction)}</i>
                    </span>
                  </div>
                  <div>
                    <span className="k">State of mind</span>
                    <span className="v">{intent.emotion}</span>
                  </div>
                  <div>
                    <span className="k">On the plan pre-open</span>
                    <span className="v">{intent.on_plan_preopen ? "Yes" : "No"}</span>
                  </div>
                  <div>
                    <span className="k">Came from a signal</span>
                    <span className="v">
                      {intent.external_signal_ref
                        ? `Yes, ${intent.external_signal_ref}`
                        : "No, discretionary"}
                    </span>
                  </div>
                </div>
                {(intent.regime || intent.gamma_note) && (
                  <div className="ctx">
                    {intent.regime && (
                      <div className="ctx-row">
                        <b>Regime</b> {intent.regime}
                      </div>
                    )}
                    {intent.gamma_note && (
                      <div className="ctx-row">
                        <b>Context</b> <span className="mono">{intent.gamma_note}</span>
                      </div>
                    )}
                  </div>
                )}
              </div>
            </section>
          ) : (
            detail && (
              <section className="block">
                <Empty small title="No intent recorded">
                  This trade arrived from the broker without a matching intent — either
                  it predates the journal, or none was armed before the fill.
                </Empty>
              </section>
            )
          )}

          {detail && (
            <section className="block">
              <div className="block-h">Fills from IBKR</div>
              <table className="exec">
                <tbody>
                  {detail.executions.map((e) => (
                    <tr key={e.id} style={e.is_void ? { opacity: 0.45 } : undefined}>
                      <td className="mono dim" title={timeZone}>{fmtTime(e.executed_at, timeZone)}</td>
                      <td>
                        <Tag tone={e.side === "BOT" ? "win" : "loss"}>{e.side}</Tag>
                      </td>
                      <td className="mono dim">{Number(e.quantity)}</td>
                      <td className="mono num">
                        {e.is_expiration ? (
                          <span className="expired">expired worthless</span>
                        ) : (
                          Number(e.price).toFixed(2)
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </section>
          )}

          {detail && (
            <section className="block live">
              <div className="block-h">Your review</div>

              <Field label="Did you follow the plan?">
                <Choices
                  options={vocab.followed_plan}
                  value={form.followed_plan}
                  onChange={(v) => set("followed_plan", v)}
                />
              </Field>

              <Field label="Why did you get out?">
                <Choices
                  options={vocab.exit_reasons}
                  value={form.exit_reason}
                  onChange={(v) => set("exit_reason", v)}
                />
              </Field>

              <Field label="Did you move the stop?">
                <Choices
                  options={vocab.moved_stop}
                  value={form.moved_stop}
                  onChange={(v) => set("moved_stop", v)}
                />
              </Field>

              <Field label="Size against the plan">
                <Choices
                  options={vocab.sizing}
                  value={form.sizing}
                  onChange={(v) => set("sizing", v)}
                />
              </Field>

              <Field
                label="Mistakes"
                hint="Twelve fixed tags. Adding more breaks the analysis."
              >
                <div className="choices">
                  {vocab.mistakes.map((m) => (
                    <button
                      key={m}
                      type="button"
                      className={`chip ${form.mistakes.includes(m) ? "on loss" : ""}`}
                      onClick={() =>
                        set(
                          "mistakes",
                          form.mistakes.includes(m)
                            ? form.mistakes.filter((x) => x !== m)
                            : [...form.mistakes, m]
                        )
                      }
                    >
                      {m}
                    </button>
                  ))}
                  <button
                    type="button"
                    className={`chip ${!form.mistakes.length ? "on win" : ""}`}
                    onClick={() => set("mistakes", [])}
                  >
                    Clean
                  </button>
                </div>
              </Field>

              <Field
                label="Grade"
                hint="Grade how you traded it, not how it turned out."
              >
                <Choices
                  options={vocab.grades}
                  value={form.grade}
                  onChange={(v) => set("grade", v)}
                  wide
                />
              </Field>

              <div className="triple">
                <div>
                  <label>Best excursion (R)</label>
                  <input
                    className="inp"
                    value={form.mfe_r}
                    onChange={(e) => set("mfe_r", e.target.value)}
                    placeholder="—"
                  />
                </div>
                <div>
                  <label>Worst excursion (R)</label>
                  <input
                    className="inp"
                    value={form.mae_r}
                    onChange={(e) => set("mae_r", e.target.value)}
                    placeholder="—"
                  />
                </div>
                <div />
              </div>

              <Field label="One thing you'd do differently">
                <input
                  className="inp"
                  maxLength={90}
                  value={form.lesson}
                  onChange={(e) => set("lesson", e.target.value)}
                />
                <div className="counter mono">{form.lesson.length} / 90</div>
              </Field>

              {error && <div className="banner">{error}</div>}
              <button className="save" onClick={save} disabled={saving}>
                {saving ? "Saving…" : "Save review"}
              </button>
            </section>
          )}
        </div>
      </aside>
    </div>
  );
}
