import React, { useEffect, useState } from "react";
import {
  Area,
  AreaChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { Plus } from "lucide-react";
import { api } from "../api.js";
import { fmtDate, hueFor, money, signed } from "../format.js";
import { Calendar, Matrix } from "../components/Panels.jsx";
import { Empty, GradePip, Loading, Play, Tag } from "../components/Pieces.jsx";

export default function Dashboard({ T, openTrade, onLogIntent, refreshKey }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);

  useEffect(() => {
    let cancelled = false;
    Promise.all([
      api.stats.summary(),
      api.stats.matrix(),
      api.stats.daily(),
      api.stats.mistakeCost(),
      api.trades({ limit: 6 }),
    ])
      .then(([summary, matrix, daily, mistakes, trades]) => {
        if (!cancelled) setData({ summary, matrix, daily, mistakes, trades });
      })
      .catch((e) => !cancelled && setError(e.message));
    return () => {
      cancelled = true;
    };
  }, [refreshKey]);

  if (error) return <div className="banner">{error}</div>;
  if (!data) return <Loading what="the desk" />;

  const { summary, matrix, daily, mistakes, trades } = data;
  const hasTrades = summary.count > 0;

  if (!hasTrades) {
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

  return (
    <div className="stack">
      <section className="hero">
        <div className="hero-l">
          <div className="hero-lab">Net profit</div>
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
          <Matrix data={matrix} />
        </div>
      </section>

      <div className="grid-2">
        <section className="panel">
          <header className="ph">
            <h3>Daily result</h3>
            <span className="ph-note">Last nine weeks</span>
          </header>
          <div className="pad">
            <Calendar daily={daily} />
          </div>
        </section>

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
                  <div className="cost-row" key={row.mistake}>
                    <i className="pip" style={{ background: hueFor(T, i) }} />
                    <span className="cost-m">{row.mistake}</span>
                    <span className="cost-n mono">{row.count}</span>
                    <span
                      className="cost-v mono"
                      style={{ color: row.net_pnl < 0 ? "var(--loss)" : "var(--win)" }}
                    >
                      {money(row.net_pnl)}
                    </span>
                  </div>
                ))}
              </div>
            ) : (
              <Empty small title="Nothing tagged yet">
                Mistakes are tagged in the review, after the trade closes.
              </Empty>
            )}
          </div>
        </section>
      </div>

      <section className="panel">
        <header className="ph">
          <h3>Latest trades</h3>
        </header>
        {trades.items.length ? (
          <table className="tbl">
            <tbody>
              {trades.items.map((t) => (
                <tr key={t.id} onClick={() => openTrade(t.id)}>
                  <td className="mono dim">{fmtDate(t.closed_at || t.opened_at)}</td>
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
                  <td className="dim small">{t.needs_attention ? "Needs attention" : ""}</td>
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
  );
}
