/* Playbooks.
 *
 * The one view the mock does not contain, built from its design system
 * rather than invented alongside it: `.panel`, `.chip`, `.inp`, `.q`
 * and the theme's own `hues`. Nothing here introduces a colour, a font
 * or a radius the rest of the application does not already use.
 *
 * It ships with no content. The empty state is the first thing anyone
 * sees, so it is written to invite the first playbook rather than to
 * apologise for the absence of any.
 */

import React, { useState } from "react";
import { BookOpen, Plus, X } from "lucide-react";
import { api } from "../api.js";
import { hueFor } from "../format.js";
import { Empty, Field } from "../components/Pieces.jsx";

const BLANK = { name: "", entry_criteria: "", hue_index: 0, is_active: true };

function PlaybookEditor({ initial, onClose, onSaved, T }) {
  const [v, setV] = useState({ ...BLANK, ...(initial || {}) });
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState(null);
  const editing = Boolean(initial && initial.id);

  const set = (key, value) => setV((prev) => ({ ...prev, [key]: value }));

  const save = async () => {
    setSaving(true);
    setError(null);
    try {
      const body = {
        name: v.name,
        entry_criteria: v.entry_criteria || null,
        hue_index: v.hue_index,
        is_active: v.is_active,
      };
      if (editing) await api.updatePlaybook(initial.id, body);
      else await api.createPlaybook(body);
      onSaved();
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
            <div className="dh-sym">{editing ? "Edit playbook" : "New playbook"}</div>
            <div className="dh-sub">
              A setup you take repeatedly, and what has to be true before you take it.
            </div>
          </div>
          <button className="icon-btn" onClick={onClose}>
            <X size={16} />
          </button>
        </header>

        <div className="drawer-body">
          <Field label="Name">
            <input
              className="inp"
              maxLength={80}
              value={v.name}
              onChange={(e) => set("name", e.target.value)}
              placeholder="What you call it"
            />
          </Field>

          <Field
            label="Entry criteria"
            hint="What has to be true before this is a trade. Written once, so you are checking against it rather than remembering it."
          >
            <textarea
              className="ta"
              value={v.entry_criteria}
              onChange={(e) => set("entry_criteria", e.target.value)}
              placeholder="One condition per line"
            />
          </Field>

          <Field
            label="Colour"
            hint="Used wherever this playbook appears. Stored as a position in the palette, so it holds across all five themes."
          >
            <div className="hues">
              {T.hues.map((hue, index) => (
                <button
                  key={hue}
                  type="button"
                  className={`hue ${v.hue_index === index ? "on" : ""}`}
                  style={{ background: hue }}
                  onClick={() => set("hue_index", index)}
                  title={`Colour ${index + 1}`}
                />
              ))}
            </div>
          </Field>

          <Field
            label="Active"
            hint="Inactive playbooks stay on old trades but drop out of the picker."
          >
            <div className="choices">
              {["Active", "Inactive"].map((label) => (
                <button
                  key={label}
                  type="button"
                  className={`chip ${
                    v.is_active === (label === "Active") ? "on" : ""
                  }`}
                  onClick={() => set("is_active", label === "Active")}
                >
                  {label}
                </button>
              ))}
            </div>
          </Field>

          {error && <div className="banner">{error}</div>}
          <button className="save" onClick={save} disabled={saving || !v.name.trim()}>
            {saving ? "Saving…" : editing ? "Save changes" : "Create playbook"}
          </button>
        </div>
      </aside>
    </div>
  );
}

export default function Playbooks({ T, playbooks, reload }) {
  const [editing, setEditing] = useState(null);
  const [error, setError] = useState(null);

  const remove = async (playbook) => {
    setError(null);
    try {
      await api.deletePlaybook(playbook.id);
      reload();
    } catch (e) {
      setError(e.message);
    }
  };

  return (
    <div className="stack">
      {error && <div className="banner">{error}</div>}

      {playbooks.length === 0 ? (
        <section className="panel">
          <Empty
            icon={BookOpen}
            title="No playbooks yet"
            action={
              <button className="primary" onClick={() => setEditing({})}>
                <Plus size={13} />
                Create the first one
              </button>
            }
          >
            A playbook is a setup you take repeatedly, written down with the conditions
            that have to be true before you take it. Naming them is what lets the
            journal tell you which ones still work.
          </Empty>
        </section>
      ) : (
        <>
          <div className="filters">
            <div className="filter-out">
              {playbooks.length} playbook{playbooks.length === 1 ? "" : "s"}
            </div>
            <button className="primary" onClick={() => setEditing({})}>
              <Plus size={13} />
              New playbook
            </button>
          </div>

          <div className="pb-grid">
            {playbooks.map((p) => (
              <div className={`pb-card ${p.is_active ? "" : "off"}`} key={p.id}>
                <div className="pb-card-h">
                  <i className="pip" style={{ background: hueFor(T, p.hue_index) }} />
                  <span className="pb-card-name">{p.name}</span>
                  <span className={`pb-state ${p.is_active ? "on" : ""}`}>
                    {p.is_active ? "Active" : "Inactive"}
                  </span>
                </div>
                <div className={`pb-card-crit ${p.entry_criteria ? "" : "none"}`}>
                  {p.entry_criteria || "No entry criteria written yet."}
                </div>
                <div className="pb-card-foot">
                  <button className="link-btn" onClick={() => setEditing(p)}>
                    Edit
                  </button>
                  <span className="spacer" />
                  <button className="link-btn danger" onClick={() => remove(p)}>
                    Delete
                  </button>
                </div>
              </div>
            ))}
          </div>
        </>
      )}

      {editing && (
        <PlaybookEditor
          initial={editing}
          T={T}
          onClose={() => setEditing(null)}
          onSaved={reload}
        />
      )}
    </div>
  );
}
