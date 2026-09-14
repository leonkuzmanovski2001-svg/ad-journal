/* Styles for the views the mock does not contain.
 *
 * Kept out of `css.js` so that file stays a clean transcription of the
 * mock's `makeCSS` and can be diffed against it.
 *
 * Everything here is built from the same variables the mock defines --
 * `--panel`, `--line`, `--dim`, `--accent` and the rest -- so these
 * views theme themselves along with everything else rather than needing
 * five palettes of their own.
 */

const makeExtraCSS = (T) => `

/* ── reset ─────────────────────────────────────────────────────────── */
/* The mock rendered inside a host page that had already zeroed these.
   Standing alone, the browser's default 8px body margin shows up as a
   pale border around the entire application and a horizontal scrollbar
   at every width. */
/* The theme variables are declared on the root element, so the body
   cannot see them; this one is set from the theme directly. */
html,body{margin:0; padding:0; background:${T.v.void}; overflow-x:hidden}

/* ── sign in ───────────────────────────────────────────────────────── */
.signin-wrap{flex:1; min-height:100vh; display:flex; align-items:center;
  justify-content:center; background:var(--void); padding:24px}
.signin{width:100%; max-width:340px; background:var(--panel); border:1px solid var(--line);
  border-radius:6px; padding:28px; box-shadow:var(--shadow)}
.signin .logo{padding:0 0 18px}
.signin h2{font-family:var(--display); font-size:17px; font-weight:600; margin:0 0 4px}
.signin p{font-size:12.5px; color:var(--dim); margin-bottom:18px}
.signin .err{font-size:12px; color:var(--loss); margin-top:10px}

/* ── empty states ──────────────────────────────────────────────────── */
/* The state a new install is actually in, so it gets the same care as
   a full one rather than being whatever is left when data is absent. */
.empty{display:flex; flex-direction:column; align-items:center; text-align:center;
  padding:52px 28px; gap:10px}
.empty-icon{width:42px; height:42px; border-radius:50%; display:flex; align-items:center;
  justify-content:center; background:rgba(var(--accent-rgb),.1); color:var(--accent);
  margin-bottom:4px}
.empty h4{margin:0; font-family:var(--display); font-size:16px; font-weight:600; color:var(--bone)}
.empty p{font-size:12.5px; color:var(--dim); max-width:44ch; line-height:1.55}
.empty .primary{margin-top:8px}
.empty.small{padding:30px 20px}
.empty.small h4{font-size:14px}

/* ── playbooks ─────────────────────────────────────────────────────── */
.pb-grid{display:grid; grid-template-columns:repeat(auto-fill,minmax(280px,1fr)); gap:14px}
.pb-card{background:var(--panel); border:1px solid var(--line); border-radius:6px;
  padding:16px 17px; display:flex; flex-direction:column; gap:9px; text-align:left;
  transition:.14s; box-shadow:var(--shadow)}
.pb-card:hover{border-color:var(--line2)}
.pb-card.off{opacity:.55}
.pb-card-h{display:flex; align-items:center; gap:9px}
.pb-card-h .pip{width:9px; height:9px}
.pb-card-name{font-family:var(--display); font-size:15px; font-weight:600; flex:1;
  letter-spacing:-.2px}
.pb-card-crit{font-size:12.5px; color:var(--dim); line-height:1.55; white-space:pre-wrap;
  min-height:34px}
.pb-card-crit.none{color:var(--dimmer); font-style:italic}
.pb-card-foot{display:flex; align-items:center; gap:10px; padding-top:10px;
  border-top:1px solid var(--line); font-size:11.5px; color:var(--dimmer)}
.pb-card-foot .spacer{flex:1}
.link-btn{background:none; border:none; color:var(--dim); font-size:12px; padding:2px 0}
.link-btn:hover{color:var(--accent)}
.link-btn.danger:hover{color:var(--loss)}
.pb-state{font-size:11.5px; padding:2px 8px; border-radius:3px; border:1px solid var(--line2);
  color:var(--dimmer)}
.pb-state.on{color:var(--win); border-color:rgba(var(--win-rgb),.45);
  background:rgba(var(--win-rgb),.09)}

/* ── hue picker ────────────────────────────────────────────────────── */
.hues{display:flex; gap:7px; flex-wrap:wrap}
.hue{width:26px; height:26px; border-radius:50%; border:none; padding:0; transition:.14s}
.hue:hover{transform:scale(1.12)}
.hue.on{box-shadow:0 0 0 2px var(--panel), 0 0 0 4px var(--bone)}

/* ── misc ──────────────────────────────────────────────────────────── */
.ta{width:100%; min-height:96px; resize:vertical; background:var(--panel2);
  border:1px solid var(--line2); color:var(--bone); padding:10px 12px; border-radius:4px;
  font-size:13px; font-family:var(--sans); line-height:1.55}
.ta:focus{outline:none; border-color:var(--accent); box-shadow:0 0 0 3px rgba(var(--accent-rgb),.16)}
.row-actions{display:flex; gap:8px; margin-top:4px}
.row-actions .save{margin-top:0}
.ghost{background:var(--panel2); border:1px solid var(--line2); color:var(--dim);
  padding:12px; border-radius:4px; font-size:13px; font-weight:600; flex:1}
.ghost:hover{color:var(--bone); border-color:var(--dim)}
.loading{padding:40px; text-align:center; color:var(--dimmer); font-size:12.5px}
.banner{display:flex; align-items:flex-start; gap:9px; font-size:12px; color:var(--warn);
  background:rgba(var(--warn-rgb),.1); border:1px solid rgba(var(--warn-rgb),.3);
  padding:11px 13px; border-radius:4px; line-height:1.45; margin-bottom:14px}
.banner svg{flex-shrink:0; margin-top:1px}
.attention{color:var(--warn); font-size:11px; display:inline-flex; align-items:center; gap:4px}
.no-intent{color:var(--dimmer); font-style:italic; font-size:12px}
.sync-t.err{color:var(--loss)}
`;

export default makeExtraCSS;
