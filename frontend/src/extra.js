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

/* ── P&L calendar ──────────────────────────────────────────────────── */
/* Text on a coloured day is always var(--bone): the wash is capped so
   that it clears 4.5:1 in every theme (see PnlCalendar). Blank days use
   var(--dim), which clears it on a panel everywhere; var(--dimmer) does
   not, so nothing here uses it for text. */
.plc-head{display:flex; align-items:center; justify-content:space-between; gap:12px;
  flex-wrap:wrap; margin-bottom:12px}
.plc-month{font-family:var(--display); font-size:15px; font-weight:600; min-width:0;
  letter-spacing:-.2px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis}
.plc-block + .plc-block{margin-top:22px; padding-top:18px; border-top:1px solid var(--line)}
.plc-scroll{max-height:760px; overflow-y:auto; padding-right:6px}
.plc-cell.pick{box-shadow:inset 0 0 0 2px var(--accent)}
.plc-note-top{margin:0 0 10px}
.plc-sum{display:flex; align-items:baseline; gap:9px}
.plc-total{font-family:var(--display); font-size:24px; font-weight:700; letter-spacing:-.8px;
  line-height:1; font-variant-numeric:tabular-nums}
.plc-total.pos{color:var(--win)} .plc-total.neg{color:var(--loss)}
.plc-total-n{font-size:12px; color:var(--dim)}
.plc-grid{display:grid; gap:3px}
.plc-dow{font-size:11px; color:var(--dim); padding:0 2px 2px; overflow:hidden; white-space:nowrap}
.plc-cell{min-height:56px; min-width:0; display:flex; flex-direction:column; align-items:stretch;
  gap:1px; padding:5px 6px; border:1px solid var(--line); border-radius:3px; background:none;
  color:var(--dim); text-align:left; font:inherit; line-height:1.25; overflow:hidden}
.plc-cell.out{visibility:hidden}
.plc-cell.off{border-style:dashed}
.plc-cell.live{color:var(--bone); border-color:transparent; cursor:pointer}
.plc-cell.live:hover{outline:1.5px solid var(--bone); outline-offset:-1px}
.plc-cell.even{background:var(--panel2); border-color:var(--line2)}
.plc-wk{border-left:2px solid var(--line2)}
.plc-wk.has{color:var(--bone)}
.plc-d{font-size:11px}
.plc-fit{display:block; overflow:hidden; white-space:nowrap}
.plc-v{margin-top:auto; font-size:12.5px; font-weight:600}
.plc-c{font-size:11px}
.plc.compact .plc-fit{visibility:hidden}
.plc.compact .plc-cell{min-height:40px; padding:3px 4px}
.plc-note{font-size:11.5px; color:var(--dim); margin-top:10px}

/* ── what opens the trades ─────────────────────────────────────────── */
/* Rows and sides that were plain text become buttons, styled to look as
   they did, with the panel2 hover the tables already use. */
.pb-link, .cost-link, .ab-link{width:100%; background:none; border:none; border-bottom:1px solid var(--line);
  color:inherit; font:inherit; text-align:left; cursor:pointer; border-radius:0}
.pb-link:last-child, .cost-link:last-child{border-bottom:none}
.pb-link:hover, .cost-link:hover, .ab-link:hover{background:var(--panel2)}
.ab-link{border:none; border-radius:4px}
.mx-cell:disabled{cursor:default; filter:none}
.drill{display:inline-flex; align-items:center; gap:6px}

/* ── trades, by day ────────────────────────────────────────────────── */
.tbl tbody tr.tday{cursor:default; background:var(--panel2)}
.tbl tbody tr.tday:hover{background:var(--panel2)}
.tbl tbody tr.tday td{padding:9px 14px; border-bottom:1px solid var(--line2)}
.tday-row{display:flex; align-items:baseline; flex-wrap:wrap; gap:6px 18px; font-size:12px; color:var(--dim)}
.tday-date{font-family:var(--display); font-size:13.5px; font-weight:600; color:var(--bone); min-width:9em}
.tday-net{font-weight:600}
.overview{display:grid; grid-template-columns:repeat(auto-fit, minmax(150px, 1fr)); gap:12px 24px}
.overview b{display:block; font-size:17px; font-weight:600; color:var(--bone)}
.overview span{font-size:11.5px; color:var(--dim)}
.more{display:flex; justify-content:center; padding:12px; border-top:1px solid var(--line)}

/* ── journal day picker ────────────────────────────────────────────── */
.daypick{display:flex; align-items:center; gap:6px}
.daypick .inp{width:auto; padding:5px 8px}
.daypick .icon-btn:disabled{opacity:.35; cursor:default}
.daypick .icon-btn:disabled:hover{color:var(--dim); border-color:var(--line2)}
.day-row.link{width:100%; background:none; border:none; border-bottom:1px solid var(--line);
  color:inherit; font:inherit; text-align:left; cursor:pointer}
.day-row.link:hover{background:var(--panel2)}
.day-row.link.on{background:var(--panel2); box-shadow:inset 2px 0 0 var(--accent)}

/* ── desktop sync ──────────────────────────────────────────────────── */
.sync-btn{margin-top:10px; width:100%; display:flex; align-items:center; justify-content:center; gap:6px;
  background:var(--panel2); border:1px solid var(--line2); color:var(--bone); padding:7px 8px;
  border-radius:4px; font-size:12px}
.sync-btn:hover{border-color:var(--dim)}
.sync-btn:disabled{opacity:.6; cursor:default}
.sync-msg{display:flex; align-items:flex-start; gap:10px; font-size:12.5px; line-height:1.5;
  color:var(--bone); background:var(--panel); border:1px solid var(--line2); border-left:3px solid var(--accent);
  padding:11px 13px; border-radius:4px; margin-bottom:14px}
.sync-msg.bad{border-left-color:var(--loss)}
.sync-msg.good{border-left-color:var(--win)}
.sync-msg p{margin:0}
.sync-msg p + p{margin-top:6px; color:var(--dim)}
.sync-msg .icon-btn{margin-left:auto; flex-shrink:0}
.sync-msg.warn{border-left-color:var(--warn)}
.sync-last{margin-top:6px; width:100%; background:none; border:none; color:var(--dim);
  font-size:11px; text-decoration:underline; text-underline-offset:2px; cursor:pointer; padding:2px}
.sync-last:hover{color:var(--bone)}
.sync-last:disabled{opacity:.6; cursor:default}
.sr-body{flex:1; min-width:0}
.sr-body .sr-title{font-weight:600}
.sync-msg .sr-body p + p.sr-at{margin-top:2px; font-size:11px; color:var(--dimmer)}
.sr-block{margin-top:12px}
.sr-block h4{margin:0 0 5px; font-size:10.5px; letter-spacing:.8px; text-transform:uppercase; color:var(--dim)}
.sr-lines, .sr-undone{margin:0; padding:0 0 0 16px}
.sr-lines li, .sr-undone li{margin:3px 0}
.sr-lines li.sr-bad, .sr-undone li.sr-bad strong{color:var(--loss)}
.sr-lines li.sr-warn, .sr-undone li.sr-warn strong{color:var(--warn)}
.sync-msg .sr-undone p{margin:0; color:var(--bone)}
.sync-msg .sr-undone p.sr-todo{margin-top:2px; color:var(--dim)}
.sr-items{margin:3px 0 0; padding:0 0 0 14px; font-size:11.5px; color:var(--dim)}
.sr-fold summary{cursor:pointer; font-size:11.5px; color:var(--dim); margin-top:2px}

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
.check-line{font-size:11px; line-height:1.4; color:var(--dimmer); margin-top:8px}
.check-line.final{color:var(--dim)}
/* ── provisional trades, from TWS (flex/provisional.py) ─────────────── */
.prov{display:inline-block; margin-left:6px; font-size:9.5px; letter-spacing:.7px; font-weight:600;
  padding:1px 6px; border-radius:999px; border:1px solid var(--loss); color:var(--loss); vertical-align:middle}
.nf{color:var(--dimmer); margin-left:2px}
.prov-note{font-size:12px; color:var(--dim); padding:10px 14px; margin-bottom:12px;
  border:1px dashed var(--line); border-radius:8px; line-height:1.5}
.prov-note .prov{margin:0 6px 0 0}
.sync-flag{font-size:11px; line-height:1.4; color:var(--loss); margin-top:6px}
`;

export default makeExtraCSS;
