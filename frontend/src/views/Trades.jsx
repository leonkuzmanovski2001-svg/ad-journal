import React, { useEffect, useState } from "react";
import { AlertTriangle, List } from "lucide-react";
import { api } from "../api.js";
import { fmtDate, held, money, signed } from "../format.js";
import { Empty, GradePip, Loading, Play, Tag } from "../components/Pieces.jsx";

const ANY_PLAYBOOK = "Any playbook";
const ANY_GRADE = "Any grade";
const ANY_RESULT = "Win or loss";
const ANY_MISTAKE = "Any mistake";

export default function Trades({ T, openTrade, playbooks, vocab, refreshKey }) {
  const [filters, setFilters] = useState({
    playbook: ANY_PLAYBOOK,
    grade: ANY_GRADE,
    result: ANY_RESULT,
    mistake: ANY_MISTAKE,
  });
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);

  useEffect(() => {
    let cancelled = false;
    const playbook = playbooks.find((p) => p.name === filters.playbook);
    api
      .trades({
        limit: 200,
        playbook_id: playbook ? playbook.id : undefined,
        grade: filters.grade === ANY_GRADE ? undefined : filters.grade,
        result:
          filters.result === ANY_RESULT
            ? undefined
            : filters.result === "Winners"
            ? "winners"
            : "losers",
        mistake: filters.mistake === ANY_MISTAKE ? undefined : filters.mistake,
      })
      .then((d) => !cancelled && setData(d))
      .catch((e) => !cancelled && setError(e.message));
    return () => {
      cancelled = true;
    };
  }, [filters, playbooks, refreshKey]);

  const Sel = ({ k, opts }) => (
    <select
      className="sel"
      value={filters[k]}
      onChange={(e) => setFilters({ ...filters, [k]: e.target.value })}
    >
      {opts.map((o) => (
        <option key={o}>{o}</option>
      ))}
    </select>
  );

  if (error) return <div className="banner">{error}</div>;

  return (
    <div className="stack">
      <div className="filters">
        <Sel k="playbook" opts={[ANY_PLAYBOOK, ...playbooks.map((p) => p.name)]} />
        <Sel k="grade" opts={[ANY_GRADE, ...vocab.grades]} />
        <Sel k="result" opts={[ANY_RESULT, "Winners", "Losers"]} />
        <Sel k="mistake" opts={[ANY_MISTAKE, ...vocab.mistakes]} />
        {data && (
          <div className="filter-out">
            {data.aggregate.count} trades,{" "}
            <b style={{ color: data.aggregate.net_pnl >= 0 ? "var(--win)" : "var(--loss)" }}>
              {data.aggregate.count ? money(data.aggregate.net_pnl) : "nothing"}
            </b>
            {data.aggregate.expectancy_r != null && (
              <>, averaging {signed(data.aggregate.expectancy_r)}R</>
            )}
          </div>
        )}
      </div>

      <section className="panel">
        {!data ? (
          <Loading what="trades" />
        ) : data.items.length === 0 ? (
          <Empty
            icon={List}
            title={
              data.total === 0 && filters.playbook === ANY_PLAYBOOK
                ? "No trades yet"
                : "Nothing matches those filters"
            }
          >
            {data.total === 0 && filters.playbook === ANY_PLAYBOOK
              ? "Trades appear here once the sync has pulled fills from IBKR."
              : "Widen the filters to see more."}
          </Empty>
        ) : (
          <table className="tbl">
            <thead>
              <tr>
                <th>Closed</th>
                <th>Contract</th>
                <th>Side</th>
                <th>Playbook</th>
                <th>Held</th>
                <th>Grade</th>
                <th>Plan</th>
                <th>Mistakes</th>
                <th className="num">R</th>
                <th className="num">Profit</th>
              </tr>
            </thead>
            <tbody>
              {data.items.map((t) => (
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
                  <td>
                    {t.needs_attention ? (
                      <span className="attention">
                        <AlertTriangle size={11} />
                        ambiguous intent
                      </span>
                    ) : (
                      <Play name={t.playbook_name} hueIndex={t.playbook_hue_index} T={T} />
                    )}
                  </td>
                  <td className="mono dim small">{held(t.held_minutes)}</td>
                  <td>
                    <GradePip g={t.grade} />
                  </td>
                  <td className="dim small">{t.followed_plan || "—"}</td>
                  <td className="dim small">
                    {t.mistakes.length ? t.mistakes.join(", ") : t.grade ? "Clean" : "—"}
                  </td>
                  <td
                    className="mono num"
                    style={{ color: (t.realized_r || 0) >= 0 ? "var(--win)" : "var(--loss)" }}
                  >
                    {t.realized_r == null ? "—" : signed(t.realized_r)}
                  </td>
                  <td
                    className="mono num"
                    style={{ color: (t.net_pnl || 0) >= 0 ? "var(--win)" : "var(--loss)" }}
                  >
                    {t.net_pnl == null ? "—" : money(t.net_pnl)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </div>
  );
}
