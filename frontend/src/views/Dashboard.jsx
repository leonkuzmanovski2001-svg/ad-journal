import React, { useEffect, useState } from "react";
import {
  Area,
  AreaChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { CalendarX, Plus } from "lucide-react";
import { api, bounds } from "../api.js";
import { fmtDate, hueFor, inRange, money, signed } from "../format.js";
import { Matrix, PnlCalendar } from "../components/Panels.jsx";
import { Empty, GradePip, Loading, Play, Provisional, Tag } from "../components/Pieces.jsx";

export default function Dashboard({
  T,
  themeKey,
  range,
  openTrade,
  openDay,
  openDrill,
  onLogIntent,
  refreshKey,
}) {
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);

  useEffect(() => {
    let cancelled = false;
    const within = bounds(range);
    Promise.all([
      api.stats.summary(within),
      api.stats.matrix(within),
      api.stats.mistakeCost(within),
      api.trades({ limit: 6, ...within }),
    ])
      .then(([summary, matrix, mistakes, trades]) => {
        if (!cancelled) setData({ summary, matrix, mistakes, trades });
      })
      .catch((e) => !cancelled && setError(e.message));
    return () => {
      cancelled = true;
    };
  }, [refreshKey, range]);

  if (error) return <div className="banner">{error}</div>;
  if (!data) return <Loading what="the desk" />;

  const { summary, matrix, mistakes, trades } = data;

  // The first-run state is "no closed trade, ever", which the range
  // reports whatever is selected. A range that is merely empty is a
  // different thing and says so below, panel by panel.
  if (!range.first_trade_day) {
    return (
      <div className="stack">
        <section className="panel">
          <Empty
            icon={Plus}
            title="Nothing here yet"
            action={
              <button className="primary" onClick={onLogIntent}>
                <Plus size={13} />
                Log intent
              </button>
            }
          >
            Record what you intend to do before you do it, then let the sync pull the
            fills from IBKR. Everything on this page is built from those two halves.
          </Empty>
        </section>
      </div>
    );
  }

  if (summary.count === 0) {
    return <EmptyRange range={range} />;
  }

  return (
    <div className="stack">
      <section className="hero">
        <div className="hero-l">
          <div className="hero-lab">Net profit, {range.label}</div>
          <div className={`hero-num ${summary.net >= 0 ? "pos" : "neg"}`}>
            {money(summary.net)}
          </div>
          <div className="hero-row">
            <div>
              <b className="mono">
                {summary.expectancy_r == null ? "—" : `${signed(summary.expectancy_r)}R`}
              </b>
              <span>average per trade</span>
            </div>
            <div>
              <b className="mono">{(summary.win_rate * 100).toFixed(1)}%</b>
              <span>won, of {summary.count}</span>
            </div>
            <div>
              <b className="mono">
                {summary.profit_factor == null ? "—" : summary.profit_factor.toFixed(2)}
              </b>
              <span>profit factor</span>
            </div>
            <div>
              <b className="mono">{money(-summary.max_drawdown)}</b>
              <span>deepest drawdown</span>
            </div>
          </div>
        </div>
        <div className="hero-r">
          <ResponsiveContainer>
            <AreaChart data={summary.curve} margin={{ top: 14, right: 0, bottom: 0, left: 0 }}>
              <defs>
                <linearGradient id="eqf" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor={T.v.grad2} stopOpacity={0.5} />
                  <stop offset="100%" stopColor={T.v.accent} stopOpacity={0} />
                </linearGradient>
                <linearGradient id="eqs" x1="0" y1="0" x2="1" y2="0">
                  <stop offset="0%" stopColor={T.v.accent} />
                  <stop offset="100%" stopColor={T.v.grad2} />
                </linearGradient>
              </defs>
              <XAxis dataKey="d" hide />
              <YAxis hide domain={["dataMin", "dataMax"]} />
              <Tooltip
                contentStyle={{
                  background: T.v.panel,
                  border: `1px solid ${T.v.line2}`,
                  borderRadius: 4,
                  fontFamily: T.mono,
                  fontSize: 11,
                  color: T.v.bone,
                }}
                labelStyle={{ color: T.v.dim }}
                formatter={(value) => [money(value), "Equity"]}
              />
              <Area
                type="monotone"
                dataKey="eq"
                stroke="url(#eqs)"
                strokeWidth={2.2}
                fill="url(#eqf)"
              />
            </AreaChart>
          </ResponsiveContainer>
        </div>
      </section>

      <section className="panel">
        <header className="ph">
          <h3>Process against outcome</h3>
          <span className="ph-note">Grades A and B count as following the plan</span>
        </header>
        <div className="pad">
          <Matrix data={matrix} onOpen={openDrill} />
        </div>
      </section>

      <section className="panel">
        <header className="ph">
          <h3>Daily result</h3>
          <span className="ph-note">{range.label}</span>
        </header>
        <div className="pad">
          <PnlCalendar
            range={range}
            refreshKey={refreshKey}
            themeKey={themeKey}
            onOpenDay={openDay}
          />
        </div>
      </section>

      <div className="grid-2">
        <section className="panel edge">
          <header className="ph">
            <h3>What the mistakes cost</h3>
          </header>
          <div className="pad">
            <div className="cost-big">{money(summary.mistake_cost)}</div>
            <p className="cost-note">
              Lost on trades carrying at least one tagged mistake. This is the money you
              can actually get back.
            </p>
            {mistakes.length ? (
              <div className="cost-rows">
                {mistakes.slice(0, 6).map((row, i) => (
                  <button
                    type="button"
                    className="cost-row cost-link"
                    key={row.mistake}
                    title={`Open the ${row.count} trades tagged ${row.mistake}`}
                    onClick={() =>
                      openDrill({
                        label: `Mistake: ${row.mistake}`,
                        params: { mistake: row.mistake },
                      })
                    }
                  >
                    <i className="pip" style={{ background: hueFor(T, i) }} />
                    <span className="cost-m">{row.mistake}</span>
                    <span className="cost-n mono">{row.count}</span>
                    <span
                      className="cost-v mono"
                      style={{ color: row.net_pnl < 0 ? "var(--loss)" : "var(--win)" }}
                    >
                      {money(row.net_pnl)}
                    </span>
                  </button>
                ))}
              </div>
            ) : (
              <Empty small title="Nothing tagged yet">
                Mistakes are tagged in the review, after the trade closes.
              </Empty>
            )}
          </div>
        </section>

        <section className="panel">
          <header className="ph">
            <h3>Latest trades</h3>
          </header>
          {trades.items.length ? (
            <table className="tbl">
              <tbody>
                {trades.items.map((t) => (
                  <tr key={t.id} onClick={() => openTrade(t.id)}>
                    <td className="mono dim">{fmtDate(t.closed_at || t.opened_at, range.timezone)}</td>
                    <td className="sym">
                      {t.underlying_symbol || t.symbol}{" "}
                      {t.strike != null && (
                        <span className="dimmer">
                          {Math.round(t.strike)}
                          {t.option_right}
                        </span>
                      )}
                    </td>
                    <td>
                      <Tag tone={t.direction === "LONG" ? "win" : "loss"}>{t.direction}</Tag>
                    </td>
                    <td className="dim small">
                      {t.is_provisional ? <Provisional /> : t.needs_attention ? "Needs attention" : ""}
                    </td>
                    <td className="mono num" style={{ color: (t.net_pnl || 0) >= 0 ? "var(--win)" : "var(--loss)" }}>
                      {t.net_pnl == null ? "—" : money(t.net_pnl)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : (
            <Empty small title="No closed trades yet" />
          )}
        </section>
      </div>
    </div>
  );
}

/* A range with nothing closed in it.
 *
 * Every panel the desk normally draws is here, each saying it has
 * nothing, rather than drawing $0, a matrix of zeros and a mistake cost
 * in the loss colour -- which on a glance is a flat month with a loss in
 * it, not an empty one. */
function EmptyRange({ range }) {
  const note = `Nothing closed ${inRange(range)}.`;
  return (
    <div className="stack">
      <section className="panel">
        <Empty icon={CalendarX} title={`No closed trades ${inRange(range)}`}>
          The figures on this page are built from closed trades, and none closed in
          this range. Widen it from the selector above, or choose All time.
        </Empty>
      </section>

      <section className="panel">
        <header className="ph">
          <h3>Process against outcome</h3>
          <span className="ph-note">{range.label}</span>
        </header>
        <Empty small title="Nothing to place yet">
          {note}
        </Empty>
      </section>

      <section className="panel">
        <header className="ph">
          <h3>Daily result</h3>
          <span className="ph-note">{range.label}</span>
        </header>
        <Empty small title="No trading days in this range">
          {note}
        </Empty>
      </section>

      <div className="grid-2">
        <section className="panel">
          <header className="ph">
            <h3>What the mistakes cost</h3>
          </header>
          <Empty small title="Nothing to count yet">
            {note}
          </Empty>
        </section>

        <section className="panel">
          <header className="ph">
            <h3>Latest trades</h3>
          </header>
          <Empty small title={`No closed trades ${inRange(range)}`} />
        </section>
      </div>
    </div>
  );
}
