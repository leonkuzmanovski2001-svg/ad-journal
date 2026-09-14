import React, { useEffect, useState } from "react";
import {
  Bar,
  BarChart,
  Cell,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { Activity, AlertTriangle } from "lucide-react";
import { api } from "../api.js";
import { hueFor, money, signed } from "../format.js";
import { Bars, Matrix } from "../components/Panels.jsx";
import { Empty, Loading } from "../components/Pieces.jsx";

export default function Insights({ T, refreshKey }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);

  useEffect(() => {
    let cancelled = false;
    Promise.all([
      api.stats.matrix(),
      api.stats.byPlaybook(),
      api.stats.byEmotion(),
      api.stats.byHour(),
      api.stats.signalSplit(),
      api.stats.summary(),
    ])
      .then(([matrix, playbook, emotion, hour, signal, summary]) => {
        if (!cancelled)
          setData({ matrix, playbook, emotion, hour, signal, summary });
      })
      .catch((e) => !cancelled && setError(e.message));
    return () => {
      cancelled = true;
    };
  }, [refreshKey]);

  if (error) return <div className="banner">{error}</div>;
  if (!data) return <Loading what="insights" />;

  if (data.summary.count === 0) {
    return (
      <section className="panel">
        <Empty icon={Activity} title="Nothing to draw conclusions from yet">
          These panels compare setups, states of mind and times of day against each
          other. They need closed, reviewed trades before any of that means anything.
        </Empty>
      </section>
    );
  }

  const playbookRows = data.playbook.map((row, i) => ({
    key: `pb-${row.playbook_id}`,
    name: row.name,
    value: row.expectancy_r,
    count: row.count,
    decaying: row.decaying,
    hue: hueFor(T, i),
  }));

  const emotionRows = data.emotion.map((row, i) => ({
    key: `em-${row.emotion}`,
    name: row.emotion,
    value: row.expectancy_r,
    count: row.count,
    decaying: false,
    hue: hueFor(T, i),
  }));

  const s = data.signal;

  return (
    <div className="stack">
      <section className="panel">
        <header className="ph">
          <h3>Process against outcome</h3>
        </header>
        <div className="pad">
          <Matrix data={data.matrix} />
        </div>
      </section>

      <div className="grid-2">
        <section className="panel">
          <header className="ph">
            <h3>Which setups still work</h3>
            <span className="ph-note">Average R, flagged when the last twenty lag</span>
          </header>
          <div className="pad">
            <Bars rows={playbookRows} T={T} AlertIcon={AlertTriangle} />
          </div>
        </section>

        <section className="panel">
          <header className="ph">
            <h3>Your signals against your instincts</h3>
          </header>
          <div className="pad">
            <div className="ab">
              <div className="ab-side">
                <div className="ab-label">From the signal feed</div>
                <div className="ab-v grad">
                  {signed(s.from_signal_expectancy_r)}R
                </div>
                <div className="ab-n">
                  {s.from_signal_count} trades, {money(s.from_signal_net)}
                </div>
              </div>
              <div className="ab-div" />
              <div className="ab-side">
                <div className="ab-label">Taken on the fly</div>
                <div
                  className="ab-v"
                  style={{
                    color:
                      s.discretionary_expectancy_r >= 0 ? "var(--win)" : "var(--loss)",
                  }}
                >
                  {signed(s.discretionary_expectancy_r)}R
                </div>
                <div className="ab-n">
                  {s.discretionary_count} trades, {money(s.discretionary_net)}
                </div>
              </div>
            </div>
            <p className="insight">
              No journal you can buy will answer this one, because it needs to know
              where your ideas came from.
            </p>
          </div>
        </section>
      </div>

      <div className="grid-2">
        <section className="panel">
          <header className="ph">
            <h3>When you make money</h3>
            <span className="ph-note">By the hour you opened</span>
          </header>
          <div className="pad" style={{ height: 200 }}>
            {data.hour.length ? (
              <ResponsiveContainer>
                <BarChart data={data.hour} margin={{ top: 6, right: 6, bottom: 0, left: -14 }}>
                  <XAxis
                    dataKey="label"
                    tick={{ fill: T.v.dimmer, fontSize: 10, fontFamily: T.mono }}
                    tickLine={false}
                    axisLine={{ stroke: T.v.line }}
                  />
                  <YAxis
                    tick={{ fill: T.v.dimmer, fontSize: 10, fontFamily: T.mono }}
                    tickLine={false}
                    axisLine={false}
                  />
                  <ReferenceLine y={0} stroke={T.v.line2} />
                  <Tooltip
                    cursor={{ fill: T.v.panel2 }}
                    contentStyle={{
                      background: T.v.panel,
                      border: `1px solid ${T.v.line2}`,
                      borderRadius: 4,
                      fontFamily: T.mono,
                      fontSize: 11,
                      color: T.v.bone,
                    }}
                    formatter={(value) => [money(value), "Profit"]}
                  />
                  <Bar dataKey="net_pnl" radius={[3, 3, 0, 0]}>
                    {data.hour.map((row, i) => (
                      <Cell key={i} fill={row.net_pnl >= 0 ? T.v.win : T.v.loss} />
                    ))}
                  </Bar>
                </BarChart>
              </ResponsiveContainer>
            ) : (
              <Empty small title="No closed trades yet" />
            )}
          </div>
        </section>

        <section className="panel">
          <header className="ph">
            <h3>How you felt going in</h3>
            <span className="ph-note">Logged before entry, so it can't be rewritten</span>
          </header>
          <div className="pad">
            <Bars rows={emotionRows} T={T} />
          </div>
        </section>
      </div>
    </div>
  );
}
