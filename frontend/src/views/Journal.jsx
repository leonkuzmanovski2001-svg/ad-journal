import React, { useEffect, useState } from "react";
import { BookOpen } from "lucide-react";
import { api } from "../api.js";
import { money, todayISO } from "../format.js";
import { Choices, Empty, Field, Loading } from "../components/Pieces.jsx";

const BLANK = {
  adherence: null,
  unplanned_trades: null,
  sleep_hours: null,
  energy: null,
  physical_labour: null,
  overtraded: null,
  lesson: "",
};

export default function Journal({ refreshKey, onSaved }) {
  const today = todayISO();
  const [day, setDay] = useState(null);
  const [form, setForm] = useState(BLANK);
  const [history, setHistory] = useState(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState(null);

  const load = () => {
    Promise.all([api.journalDay(today), api.journal({ limit: 9 })])
      .then(([d, list]) => {
        setDay(d);
        setHistory(list);
        setForm({
          adherence: d.adherence,
          // Prefilled from the trades the database already knows about,
          // and still editable. The count of trades with no intent is a
          // good proxy for "unplanned", not the same question.
          unplanned_trades:
            d.unplanned_trades == null
              ? d.suggested_unplanned_trades
              : d.unplanned_trades,
          sleep_hours: d.sleep_hours,
          energy: d.energy,
          physical_labour:
            d.physical_labour == null ? null : d.physical_labour ? "Yes" : "No",
          overtraded: d.overtraded == null ? null : d.overtraded ? "Yes" : "No",
          lesson: d.lesson || "",
        });
      })
      .catch((e) => setError(e.message));
  };

  useEffect(load, [refreshKey]);

  const set = (key, value) => setForm((prev) => ({ ...prev, [key]: value }));

  const save = async () => {
    setSaving(true);
    setError(null);
    try {
      await api.saveJournalDay(today, {
        adherence: form.adherence,
        unplanned_trades:
          form.unplanned_trades === "4+" ? 4 : form.unplanned_trades,
        sleep_hours: form.sleep_hours,
        energy: form.energy,
        physical_labour:
          form.physical_labour == null ? null : form.physical_labour === "Yes",
        overtraded: form.overtraded == null ? null : form.overtraded === "Yes",
        lesson: form.lesson || null,
      });
      onSaved && onSaved();
      load();
    } catch (e) {
      setError(e.message);
    } finally {
      setSaving(false);
    }
  };

  if (error) return <div className="banner">{error}</div>;
  if (!day || !history) return <Loading what="the journal" />;

  const unplannedHint =
    day.suggested_unplanned_trades > 0
      ? `${day.suggested_unplanned_trades} trade(s) today have no intent recorded.`
      : undefined;

  return (
    <div className="grid-2">
      <section className="panel">
        <header className="ph">
          <h3>Closing out {today}</h3>
          <span className="ph-note">Two minutes</span>
        </header>
        <div className="pad">
          <Field
            label="How closely did you stick to your rules?"
            hint="One means you ignored them."
          >
            <Choices
              options={[1, 2, 3, 4, 5]}
              value={form.adherence}
              onChange={(v) => set("adherence", v)}
              wide
            />
          </Field>

          <Field label="Trades you had not planned" hint={unplannedHint}>
            <Choices
              options={[0, 1, 2, 3, "4+"]}
              value={form.unplanned_trades}
              onChange={(v) => set("unplanned_trades", v)}
              wide
            />
          </Field>

          <Field label="Hours of sleep">
            <Choices
              options={[4, 5, 6, 7, 8, 9]}
              value={form.sleep_hours}
              onChange={(v) => set("sleep_hours", v)}
              wide
            />
          </Field>

          <Field label="Energy through the session">
            <Choices
              options={[1, 2, 3, 4, 5]}
              value={form.energy}
              onChange={(v) => set("energy", v)}
              wide
            />
          </Field>

          <Field label="Physical work today?">
            <Choices
              options={["Yes", "No"]}
              value={form.physical_labour}
              onChange={(v) => set("physical_labour", v)}
            />
          </Field>

          <Field label="Did you overtrade?">
            <Choices
              options={["Yes", "No"]}
              value={form.overtraded}
              onChange={(v) => set("overtraded", v)}
            />
          </Field>

          <Field label="One lesson">
            <input
              className="inp"
              placeholder="One sentence"
              maxLength={110}
              value={form.lesson}
              onChange={(e) => set("lesson", e.target.value)}
            />
          </Field>

          <button className="save" onClick={save} disabled={saving}>
            {saving ? "Saving…" : "Save the day"}
          </button>
        </div>
      </section>

      <section className="panel">
        <header className="ph">
          <h3>Earlier days</h3>
        </header>
        <div className="pad">
          {history.length ? (
            history.map((d) => (
              <div className="day-row" key={d.journal_date}>
                <span className="mono dim">{d.journal_date}</span>
                <span
                  className="mono num"
                  style={{ color: d.net_pnl >= 0 ? "var(--win)" : "var(--loss)" }}
                >
                  {money(d.net_pnl)}
                </span>
                <span className="day-note mono">{d.trade_count}</span>
                <span className="day-lesson">{d.lesson || ""}</span>
              </div>
            ))
          ) : (
            <Empty small icon={BookOpen} title="No days recorded yet">
              A day appears here once you close it out, or once it has a trade in it.
            </Empty>
          )}
        </div>
      </section>
    </div>
  );
}
