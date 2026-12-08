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
import { api, bounds } from "../api.js";
import { hueFor, inRange, money, signed } from "../format.js";
import { Bars, Matrix } from "../components/Panels.jsx";
import { Empty, Loading } from "../components/Pieces.jsx";

export default function Insights({ T, range, refreshKey, openDrill }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);

  useEffect(() => {
    let cancelled = false;
    const within = bounds(range);
    Promise.all([
      api.stats.matrix(within),
      api.stats.byPlaybook(within),
      api.stats.byEmotion(within),
      api.stats.byHour(within),
      api.stats.signalSplit(within),
      api.stats.summary(within),
    ])
      .then(([matrix, playbook, emotion, hour, signal, summary]) => {
        if (!cancelled)
          setData({ matrix, playbook, emotion, hour, signal, summary });
      })
      .catch((e) => !cancelled && setError(e.message));
    return () => {
      cancelled = true;
    };
  }, [refreshKey, range]);

  if (error) return <div className="banner">{error}</div>;
  if (!data) return <Loading what="insights" />;

  // No closed trade ever: the first-run state, one panel.
  if (!range.first_trade_day) {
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
    drill: { label: `Playbook: ${row.name}`, params: { playbook_id: row.playbook_id } },
    value: row.expectancy_r,
    count: row.count,
    decaying: row.decaying,
    hue: hueFor(T, i),
  }));

  const emotionRows = data.emotion.map((row, i) => ({
    key: `em-${row.emotion}`,
    name: row.emotion,
    drill: { label: `Felt ${row.emotion} going in`, params: { emotion: row.emotion } },
    value: row.expectancy_r,
    count: row.count,
    decaying: false,
    hue: hueFor(T, i),
  }));

  const s = data.signal;
  const empty = data.summary.count === 0;
  const none = `Nothing closed ${inRange(range)}.`;

  // One side of the comparison with no trades has no average. Drawn as
  // "+0.00R, $0" it reads as a side that broke even.
  const side = (count, r, net, style) =>
    count ? (
      <>
        <div className={`ab-v ${style ? "" : "grad"}`} style={style}>
          {signed(r)}R
        </div>
        <div className="ab-n">
          {count} trades, {money(net)}
        </div>
      </>
    ) : (
      <>
        <div className="ab-v dimmer">—</div>
        <div className="ab-n">no trades in this range</div>
      </>
    );

  return (
    <div className="stack">
      <section className="panel">
        <header className="ph">
          <h3>Process against outcome</h3>
          <span className="ph-note">{range.label}</span>
        </header>
        {empty ? (
          <Empty small title="Nothing to place yet">
            {none}
          </Empty>
        ) : (
          <div className="pad">
            <Matrix data={data.matrix} onOpen={openDrill} />
          </div>
        )}
      </section>

      <div className="grid-2">
        <section className="panel">
          <header className="ph">
            <h3>Which setups still work</h3>
            <span className="ph-note">Average R, flagged when the last twenty lag</span>
          </header>
          <div className="pad">
            <Bars
              rows={playbookRows}
              T={T}
              onOpen={(row) => openDrill(row.drill)}
              AlertIcon={AlertTriangle}
              emptyTitle={empty ? "No setups traded in this range" : undefined}
              emptyText={empty ? none : undefined}
            />
          </div>
        </section>

        <section className="panel">
          <header className="ph">
            <h3>Your signals against your instincts</h3>
          </header>
          <div className="pad">
            {s.from_signal_count + s.discretionary_count === 0 ? (
              <Empty small title="Nothing to compare yet">
                {empty ? none : "Only trades with an intent recorded are compared here."}
              </Empty>
            ) : (
              <div className="ab">
                <SideButton
                  count={s.from_signal_count}
                  label="From the signal feed"
                  onOpen={() =>
                    openDrill({ label: "From the signal feed", params: { source: "signal" } })
                  }
                >
                  {side(s.from_signal_count, s.from_signal_expectancy_r, s.from_signal_net)}
                </SideButton>
                <div className="ab-div" />
                <SideButton
                  count={s.discretionary_count}
                  label="Taken on the fly"
                  onOpen={() =>
                    openDrill({ label: "Taken on the fly", params: { source: "discretionary" } })
                  }
                >
                  {side(s.discretionary_count, s.discretionary_expectancy_r, s.discretionary_net, {
                    color:
                      s.discretionary_expectancy_r >= 0 ? "var(--win)" : "var(--loss)",
                  })}
                </SideButton>
              </div>
            )}
            {s.from_signal_count + s.discretionary_count > 0 && (
              <p className="insight">
                No journal you can buy will answer this one, because it needs to know
                where your ideas came from.
              </p>
            )}
          </div>
        </section>
      </div>

      <div className="grid-2">
        <section className="panel">
          <header className="ph">
            <h3>When you make money</h3>
            <span className="ph-note">By the hour you opened, in {range.timezone}</span>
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
                  <Bar
                    dataKey="net_pnl"
                    radius={[3, 3, 0, 0]}
                    cursor="pointer"
                    onClick={(entry) => {
                      const row = (entry && entry.payload) || entry;
                      if (row && row.hour != null) openDrill(hourDrill(row.hour));
                    }}
                  >
                    {data.hour.map((row, i) => (
                      <Cell key={i} fill={row.net_pnl >= 0 ? T.v.win : T.v.loss} />
                    ))}
                  </Bar>
                </BarChart>
              </ResponsiveContainer>
            ) : (
              <Empty small title={`No closed trades ${inRange(range)}`} />
            )}
          </div>
        </section>

        <section className="panel">
          <header className="ph">
            <h3>How you felt going in</h3>
            <span className="ph-note">Logged before entry, so it can't be rewritten</span>
          </header>
          <div className="pad">
            <Bars
              rows={emotionRows}
              T={T}
              onOpen={(row) => openDrill(row.drill)}
              emptyTitle={empty ? "No intents in this range" : undefined}
              emptyText={
                empty ? none : "A state of mind is shown once it has three trades behind it."
              }
            />
          </div>
        </section>
      </div>
    </div>
  );
}

const pad = (n) => String(n).padStart(2, "0");
const hourDrill = (hour) => ({
  label: `Opened ${pad(hour)}:00–${pad(hour)}:59`,
  params: { hour },
});

/* One side of the signal comparison, opening its trades when it has any. */
function SideButton({ count, label, onOpen, children }) {
  return (
    <div className="ab-side">
      <div className="ab-label">{label}</div>
      {count ? (
        <button
          type="button"
          className="ab-link"
          title={`Open the ${count} trades: ${label}`}
          onClick={onOpen}
        >
          {children}
        </button>
      ) : (
        children
      )}
    </div>
  );
}
