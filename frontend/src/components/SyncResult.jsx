/* The Sync result, in words: a headline, what did not sync (what, why,
 * what to do), and each source's lines -- the TWS capture, the Activity
 * sync, the confirmation -- with the fills they name listed by date,
 * time and contract. Built by the launcher (desktop/words.py
 * build_report); this only lays it out. A result from before the
 * sections existed still shows its title and detail.
 */

import { X } from "lucide-react";

// Long lists fold, so eighteen skipped fills do not push the page down.
const FOLD_AFTER = 5;

function Items({ items }) {
  if (!items || items.length === 0) return null;
  const list = (
    <ul className="sr-items mono">
      {items.map((item, i) => (
        <li key={i}>{item}</li>
      ))}
    </ul>
  );
  if (items.length <= FOLD_AFTER) return list;
  return (
    <details className="sr-fold">
      <summary>
        {items.length} listed
      </summary>
      {list}
    </details>
  );
}

function when(at) {
  if (!at) return null;
  const d = new Date(at);
  return Number.isNaN(d.getTime()) ? at : d.toLocaleString();
}

export default function SyncResult({ result, onClose }) {
  if (!result) return null;
  const sections = result.sections || [];
  const undone = result.not_synced || [];
  return (
    <div className={`sync-msg ${result.tone || ""}`} role="status">
      <div className="sr-body">
        <p className="sr-title">{result.title}</p>
        {result.at && <p className="sr-at">{when(result.at)}</p>}
        {sections.length === 0 && result.detail && <p>{result.detail}</p>}

        {undone.length > 0 && (
          <div className="sr-block">
            <h4>Not synced</h4>
            <ul className="sr-undone">
              {undone.map((u, i) => (
                <li key={i} className={u.tone ? `sr-${u.tone}` : ""}>
                  <p>
                    <strong>{u.what}</strong>: {u.why.replace(/\.$/, "")}.
                  </p>
                  <p className="sr-todo">What to do: {u.todo}</p>
                  <Items items={u.items} />
                </li>
              ))}
            </ul>
          </div>
        )}

        {sections.map((section) => (
          <div className="sr-block" key={section.name}>
            <h4>{section.name}</h4>
            <ul className="sr-lines">
              {section.lines.map((line, i) => (
                <li key={i} className={line.tone ? `sr-${line.tone}` : ""}>
                  {line.text}
                  <Items items={line.items} />
                </li>
              ))}
            </ul>
          </div>
        ))}
      </div>
      <button type="button" className="icon-btn" aria-label="Dismiss" onClick={onClose}>
        <X size={12} />
      </button>
    </div>
  );
}
