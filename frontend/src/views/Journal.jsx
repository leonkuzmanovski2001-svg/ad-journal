import React, { useEffect, useState } from "react";
import { BookOpen, ChevronLeft, ChevronRight } from "lucide-react";
import { api, bounds } from "../api.js";
import { inRange, money } from "../format.js";
import { Choices, Empty, Field, Loading } from "../components/Pieces.jsx";
import { dayName } from "../components/Panels.jsx";

const BLANK = {
  adherence: null,
  unplanned_trades: null,
  sleep_hours: null,
  energy: null,
  physical_labour: null,
  overtraded: null,
  lesson: "",
};

const DATE = /^\d{4}-\d{2}-\d{2}$/;
const shiftDay = (iso, by) => {
  const [y, m, d] = iso.split("-").map(Number);
  return new Date(Date.UTC(y, m - 1, d + by)).toISOString().slice(0, 10);
};

// The list endpoint's ceiling. A range longer than this many days with
// something in each shows the most recent ones and says so.
const MOST_DAYS = 200;

export default function Journal({ range, refreshKey, onSaved }) {
  // Today in DISPLAY_TIMEZONE, as the server reckons it -- the same day
  // the trades are grouped by. The browser's own date was used before,
  // and in UTC rather than local time at that.
  const today = range.today;
  // The day being closed out: today unless another is picked. Any day
  // that has happened can be opened and edited; the picker stops at
  // today, and the server refuses past it as well
  // (tests/test_journal_days.py::test_a_future_day_cannot_be_opened_or_written).
  const [picked, setPicked] = useState(today);
  const [day, setDay] = useState(null);
  const [form, setForm] = useState(BLANK);
  const [history, setHistory] = useState(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState(null);

  const load = () => {
    Promise.all([
      api.journalDay(picked),
      api.journal({ limit: MOST_DAYS, ...bounds(range) }),
    ])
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

  useEffect(load, [refreshKey, range, picked]);

  const pick = (next) => {
    if (!DATE.test(next) || next > today) return;
    setDay(null);
    setPicked(next);
  };

  const set = (key, value) => setForm((prev) => ({ ...prev, [key]: value }));

  const save = async () => {
    setSaving(true);
    setError(null);
    try {
      await api.saveJournalDay(picked, {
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
      ? `${day.suggested_unplanned_trades} trade(s) that day have no intent recorded.`
      : undefined;

  return (
    <div className="grid-2">
      <section className="panel">
        <header className="ph">
          <h3>Closing out {picked === today ? "today" : dayName(picked)}</h3>
          <div className="daypick">
            <button
              type="button"
              className="icon-btn"
              aria-label="The day before"
              onClick={() => pick(shiftDay(picked, -1))}
            >
              <ChevronLeft size={14} />
            </button>
            <input
              type="date"
              className="inp mono"
              aria-label="Day to close out"
              value={picked}
              max={today}
              onChange={(e) => pick(e.target.value)}
            />
            <button
              type="button"
              className="icon-btn"
              aria-label="The day after"
              disabled={picked >= today}
              onClick={() => pick(shiftDay(picked, 1))}
            >
              <ChevronRight size={14} />
            </button>
          </div>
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
          <h3>Days in {range.label}</h3>
          {history.length >= MOST_DAYS && (
            <span className="ph-note">The most recent {MOST_DAYS} shown</span>
          )}
        </header>
        <div className="pad">
          {history.length ? (
            history.map((d) => (
              <button
                type="button"
                className={`day-row link ${d.journal_date === picked ? "on" : ""}`}
                key={d.journal_date}
                title={`Open ${dayName(d.journal_date)}`}
                onClick={() => pick(d.journal_date)}
              >
                <span className="mono dim">{d.journal_date}</span>
                <span
                  className="mono num"
                  style={{ color: d.net_pnl >= 0 ? "var(--win)" : "var(--loss)" }}
                >
                  {money(d.net_pnl)}
                </span>
                <span className="day-note mono">{d.trade_count}</span>
                <span className="day-lesson">{d.lesson || ""}</span>
              </button>
            ))
          ) : (
            <Empty
              small
              icon={BookOpen}
              title={
                range.first_trade_day
                  ? `No days recorded ${inRange(range)}`
                  : "No days recorded yet"
              }
            >
              A day appears here once you close it out, or once it has a trade in it.
            </Empty>
          )}
        </div>
      </section>
    </div>
  );
}
