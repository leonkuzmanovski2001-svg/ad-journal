/* The design system, carried over from the mock unchanged.
 *
 * A transcription of `makeCSS`. Every selector, every value, every
 * media query is the mock's. Additions for views the mock does not
 * contain -- the playbook editor, the empty states, the sign-in screen
 * -- live in `extra.js` and are appended at runtime, so this file stays
 * diffable against the source.
 */

const makeCSS = (T) => `
/* The typefaces are vendored under frontend/public/fonts and loaded by
 * index.html. The mock reached out to a third-party font host from
 * here; a private trading journal should not tell anyone else that it
 * was opened, and a style-src of 'self' is a narrower policy when it is
 * true rather than widened to fit. The host is not named here on
 * purpose -- this comment ships inside the stylesheet the interface
 * injects, and a test asserts the built bundle contains no remote font
 * reference at all.
 *
 * No backtick and no dollar-brace in here: this is inside a template
 * literal, and either one would end the string or interpolate. */

.root {
  --void:${T.v.void}; --panel:${T.v.panel}; --panel2:${T.v.panel2}; --panel3:${T.v.panel3};
  --line:${T.v.line}; --line2:${T.v.line2};
  --bone:${T.v.bone}; --dim:${T.v.dim}; --dimmer:${T.v.dimmer};
  --accent:${T.v.accent}; --accent-hi:${T.v.accentHi}; --accent-rgb:${T.v.accentRgb};
  --grad2:${T.v.grad2};
  --win:${T.v.win}; --win-rgb:${T.v.winRgb};
  --loss:${T.v.loss}; --loss-rgb:${T.v.lossRgb};
  --warn:${T.v.warn}; --warn-rgb:${T.v.warnRgb};
  --on-accent:${T.v.onAccent}; --shadow:${T.v.shadow}; --glow:${T.v.glow};
  --mono:${T.mono},ui-monospace,monospace;
  --sans:${T.sans},system-ui,sans-serif;
  --display:${T.display},system-ui,sans-serif;
  display:flex; min-height:100vh; background:var(--void); color:var(--bone);
  font-family:var(--sans); font-size:13px; line-height:1.5; -webkit-font-smoothing:antialiased;
}
.root *{box-sizing:border-box}
.root button{font-family:inherit; cursor:pointer}
.root h1,.root h3{margin:0; font-family:var(--display); font-weight:600}
.root p{margin:0}
.mono{font-family:var(--mono); font-variant-numeric:tabular-nums; letter-spacing:-.2px}
.dim{color:var(--dim)} .dimmer{color:var(--dimmer)}
.small{font-size:11.5px} .num{text-align:right}
.pip{width:7px; height:7px; border-radius:50%; flex-shrink:0; display:inline-block}
.play{display:inline-flex; align-items:center; gap:7px; color:var(--dim); font-size:12.5px}
.play i{width:7px; height:7px; border-radius:50%; flex-shrink:0}

/* rail */
.rail{width:172px; flex-shrink:0; background:var(--panel); border-right:1px solid var(--line);
  display:flex; flex-direction:column; padding:20px 10px; gap:1px; position:sticky; top:0; height:100vh}
.logo{font-family:var(--display); font-weight:700; font-size:18px; letter-spacing:-.5px; padding:0 9px 24px}
.logo span{background:linear-gradient(120deg,var(--accent),var(--grad2));
  -webkit-background-clip:text; background-clip:text; -webkit-text-fill-color:transparent}
.rail-btn{display:flex; align-items:center; gap:9px; padding:8px 9px; background:none; border:none;
  border-left:2px solid transparent; color:var(--dim); font-size:13px; text-align:left; transition:.14s}
.rail-btn:hover{color:var(--bone); background:var(--panel2)}
.rail-btn.on{color:var(--accent); background:rgba(var(--accent-rgb),.1); border-left-color:var(--accent)}
.rail-foot{margin-top:auto; padding:14px 9px 0; border-top:1px solid var(--line)}
.sync{display:flex; align-items:center; gap:7px; font-size:11.5px; color:var(--dim)}
.sync-t{font-size:11px; color:var(--dimmer); margin-top:2px}
.dot{width:6px; height:6px; border-radius:50%; background:var(--win); box-shadow:0 0 8px var(--win)}

/* main */
.main{flex:1; min-width:0}
.topbar{display:flex; justify-content:space-between; align-items:flex-start; gap:20px;
  padding:18px 24px; border-bottom:1px solid var(--line); background:var(--void); position:sticky; top:0; z-index:5}
.topbar h1{font-size:20px; letter-spacing:-.4px}
.tb-sub{font-size:12px; color:var(--dim); margin-top:3px; max-width:52ch}
.tb-right{display:flex; align-items:center; gap:16px; flex-shrink:0}
.swatches{display:flex; gap:6px}
.sw{width:24px; height:24px; padding:0; border:none; border-radius:50%; transition:.14s}
.sw:hover{transform:scale(1.12)}
.sw.on{box-shadow:0 0 0 2px var(--void), 0 0 0 4px var(--bone)}
.primary{display:flex; align-items:center; gap:6px; background:var(--accent); color:var(--on-accent);
  border:none; padding:9px 15px; border-radius:4px; font-size:12.5px; font-weight:600;
  box-shadow:0 0 20px rgba(var(--accent-rgb),.3)}
.primary:hover{background:var(--accent-hi)}
.content{padding:22px 24px 70px}
.stack{display:flex; flex-direction:column; gap:16px}
.grid-2{display:grid; grid-template-columns:1fr 1fr; gap:16px}
@media(max-width:1080px){.grid-2{grid-template-columns:1fr}}

/* panels */
.panel{background:var(--panel); border:1px solid var(--line); border-radius:6px;
  overflow:hidden; box-shadow:var(--shadow)}
.panel.edge{border-color:rgba(var(--loss-rgb),.35)}
.ph{display:flex; justify-content:space-between; align-items:baseline; gap:16px;
  padding:13px 16px; border-bottom:1px solid var(--line)}
.ph h3{font-size:15px; letter-spacing:-.2px}
.ph-note{font-size:11.5px; color:var(--dimmer); text-align:right}
.pad{padding:16px}

/* hero */
.hero{display:grid; grid-template-columns:1fr 1fr; background:var(--panel);
  border:1px solid var(--line); border-radius:6px; overflow:hidden; box-shadow:var(--shadow)}
@media(max-width:1080px){.hero{grid-template-columns:1fr}}
.hero-l{padding:24px 26px}
.hero-lab{font-size:12.5px; color:var(--dim)}
.hero-num{font-family:var(--display); font-size:58px; font-weight:700; line-height:1;
  letter-spacing:-2.5px; margin:8px 0 22px; font-variant-numeric:tabular-nums}
.hero-num.pos{background:linear-gradient(100deg,var(--win),var(--grad2) 55%,var(--accent));
  -webkit-background-clip:text; background-clip:text; -webkit-text-fill-color:transparent;
  filter:drop-shadow(var(--glow))}
.hero-num.neg{color:var(--loss)}
.hero-row{display:flex; flex-wrap:wrap; gap:12px 28px; border-top:1px solid var(--line); padding-top:16px}
.hero-row b{display:block; font-size:17px; font-weight:600; color:var(--bone)}
.hero-row span{font-size:11.5px; color:var(--dimmer)}
.hero-r{min-height:200px; border-left:1px solid var(--line)}
@media(max-width:1080px){.hero-r{border-left:none; border-top:1px solid var(--line)}}

/* matrix */
.mx-frame{display:flex; gap:10px}
.mx-yaxis{display:flex; align-items:center; font-size:11px; color:var(--dimmer)}
.mx-yaxis span{writing-mode:vertical-rl; transform:rotate(180deg)}
.mx-xhead{display:grid; grid-template-columns:78px 1fr 1fr; font-size:11px; color:var(--dimmer); padding-bottom:6px}
.mx-xhead span:first-child{grid-column:2}
.mx-grid{display:grid; grid-template-columns:78px 1fr 1fr; gap:1px; background:var(--line)}
.mx-rowlab{background:var(--panel); display:flex; align-items:center; font-size:11.5px;
  color:var(--dim); padding-right:10px; line-height:1.3}
.mx-cell{display:flex; flex-direction:column; align-items:flex-start; gap:1px; background:var(--panel2);
  border:none; border-top:2px solid transparent; padding:15px 17px; text-align:left; color:var(--bone); transition:.14s}
.mx-cell:hover{filter:brightness(1.22)}
.mx-win{border-top-color:var(--win); background:rgba(var(--win-rgb),.11)}
.mx-loss{border-top-color:var(--loss); background:rgba(var(--loss-rgb),.11)}
.mx-warn{border-top-color:var(--warn); background:rgba(var(--warn-rgb),.11)}
.mx-dim{border-top-color:var(--line2)}
.mx-label{font-size:13px; color:var(--dim)}
.mx-count{font-family:var(--display); font-size:32px; font-weight:700; line-height:1.1; letter-spacing:-1.2px}
.mx-pnl{font-family:var(--mono); font-size:12.5px; color:var(--dim)}
.mx-note{font-size:11.5px; color:var(--dimmer); margin-top:7px; line-height:1.4}

/* calendar */
.cal-months{display:flex; gap:3px; font-size:10.5px; color:var(--dimmer); margin-bottom:5px}
.cal-months span{flex:1; min-width:0}
.cal{display:flex; gap:3px}
.cal-col{display:flex; flex-direction:column; gap:3px; flex:1}
.cal-cell{aspect-ratio:1; border:1px solid var(--line); border-radius:2px}
.cal-cell.wknd{opacity:.3}
.cal-cell.live{border-color:transparent; cursor:pointer}
.cal-cell.live:hover{outline:1.5px solid var(--bone)}

/* cost */
.cost-big{font-family:var(--display); font-size:42px; font-weight:700; color:var(--loss);
  letter-spacing:-1.8px; line-height:1}
.cost-note{font-size:12px; color:var(--dim); margin-top:8px; max-width:46ch}
.cost-rows{margin-top:16px; border-top:1px solid var(--line)}
.cost-row{display:flex; align-items:center; gap:11px; padding:8px 0; border-bottom:1px solid var(--line)}
.cost-row:last-child{border-bottom:none}
.cost-m{flex:1; color:var(--dim)}
.cost-n{font-size:11px; color:var(--dimmer)}
.cost-v{width:66px; text-align:right}

/* tables */
.tbl{width:100%; border-collapse:collapse; font-size:12.5px}
.tbl th{text-align:left; font-size:11.5px; color:var(--dimmer); font-weight:400;
  padding:10px 14px; border-bottom:1px solid var(--line)}
.tbl th.num{text-align:right}
.tbl td{padding:10px 14px; border-bottom:1px solid var(--line)}
.tbl tbody tr{cursor:pointer}
.tbl tbody tr:hover{background:var(--panel2)}
.tbl tbody tr:last-child td{border-bottom:none}
.sym{font-family:var(--mono); font-weight:500}
.tag{display:inline-block; font-family:var(--mono); font-size:10px; padding:2px 7px;
  border:1px solid var(--line2); border-radius:3px; color:var(--dim)}
.tag.win{color:var(--win); border-color:rgba(var(--win-rgb),.45); background:rgba(var(--win-rgb),.09)}
.tag.loss{color:var(--loss); border-color:rgba(var(--loss-rgb),.45); background:rgba(var(--loss-rgb),.09)}
.grade{display:inline-flex; align-items:center; justify-content:center; width:21px; height:21px;
  font-family:var(--mono); font-size:11.5px; font-weight:600; border-radius:3px}
.grade-win{color:var(--win); background:rgba(var(--win-rgb),.18)}
.grade-warn{color:var(--warn); background:rgba(var(--warn-rgb),.18)}
.grade-loss{color:var(--loss); background:rgba(var(--loss-rgb),.18)}

/* filters */
.filters{display:flex; gap:8px; align-items:center; flex-wrap:wrap}
.sel{background:var(--panel); border:1px solid var(--line2); color:var(--bone); padding:8px 11px;
  border-radius:4px; font-size:12.5px; font-family:var(--sans)}
.sel.full{width:100%}
.filter-out{margin-left:auto; font-size:12.5px; color:var(--dim)}

/* drawer */
.drawer-wrap{position:fixed; inset:0; background:rgba(0,0,0,.55); display:flex; justify-content:flex-end; z-index:50}
.drawer{width:660px; max-width:100%; background:var(--void); border-left:1px solid var(--line2);
  display:flex; flex-direction:column; animation:slide .18s ease-out}
.drawer.narrow{width:500px}
@keyframes slide{from{transform:translateX(26px); opacity:.5}to{transform:none; opacity:1}}
@media(prefers-reduced-motion:reduce){.drawer{animation:none}}
.dh{display:flex; justify-content:space-between; align-items:flex-start; gap:16px;
  padding:18px 20px; border-bottom:1px solid var(--line)}
.dh-sym{font-family:var(--display); font-size:20px; font-weight:600; display:flex;
  align-items:center; gap:9px; letter-spacing:-.4px}
.dh-sub{font-size:12px; margin-top:5px; display:flex; align-items:center; gap:10px}
.icon-btn{background:none; border:1px solid var(--line2); color:var(--dim); padding:5px; border-radius:4px; display:flex}
.icon-btn:hover{color:var(--bone); border-color:var(--dim)}
.drawer-body{overflow-y:auto; padding:18px 20px 70px; display:flex; flex-direction:column; gap:18px}
.res-strip{display:flex; gap:26px; flex-wrap:wrap; padding:15px 17px; background:var(--panel);
  border:1px solid var(--line); border-radius:6px}
.res-strip .k{display:block; font-size:11.5px; color:var(--dimmer)}
.res-strip .v{display:block; font-family:var(--mono); font-size:17px; margin-top:3px}

/* sealed */
.sealed{border:1px solid var(--line2); border-radius:6px;
  background:repeating-linear-gradient(135deg,${T.v.hatchA} 0 7px,${T.v.hatchB} 7px 14px)}
.seal-bar{display:flex; align-items:center; gap:8px; padding:9px 15px; border-bottom:1px solid var(--line2);
  font-size:11.5px; color:var(--warn); background:rgba(var(--warn-rgb),.09)}
.seal-body{padding:17px}
.thesis{font-family:var(--display); font-size:17px; line-height:1.5; padding-bottom:14px;
  border-bottom:1px solid var(--line); max-width:56ch}
.kv-grid{display:grid; grid-template-columns:1fr 1fr; gap:12px 22px; padding:14px 0}
.kv-grid .k{display:block; font-size:11.5px; color:var(--dimmer)}
.kv-grid .v{display:block; margin-top:2px; font-size:13px}
.conv i{color:var(--dimmer); font-style:normal}
.ctx{border-top:1px solid var(--line); padding-top:12px}
.ctx.boxed{border:1px solid var(--line); border-radius:4px; padding:13px 15px; background:var(--panel); margin-bottom:16px}
.ctx-row{font-size:12px; color:var(--dim); margin-top:5px}
.ctx-row:first-child{margin-top:0}
.ctx-row b{color:var(--dimmer); font-weight:400; display:inline-block; width:78px; font-size:11.5px}

/* blocks */
.block{border:1px solid var(--line); border-radius:6px; background:var(--panel); padding:17px}
.block.live{border-color:rgba(var(--accent-rgb),.3)}
.block-h{font-family:var(--display); font-size:15px; font-weight:600; margin-bottom:14px}
.exec{width:100%; border-collapse:collapse; font-size:12.5px}
.exec td{padding:7px 0; border-bottom:1px solid var(--line)}
.exec tr:last-child td{border-bottom:none}
.expired{color:var(--warn); font-family:var(--sans); font-size:11.5px}

/* questions */
.q{margin-bottom:16px}
.q label{display:block; font-size:12.5px; color:var(--bone); margin-bottom:8px}
.hint{display:block; font-size:11.5px; color:var(--dimmer); margin-top:2px}
.choices{display:flex; gap:5px; flex-wrap:wrap}
.chip{background:var(--panel2); border:1px solid var(--line2); color:var(--dim); padding:6px 12px;
  border-radius:4px; font-size:12px; transition:.12s}
.chip.wide{min-width:40px; text-align:center; font-family:var(--mono)}
.chip:hover{color:var(--bone); border-color:var(--dim)}
.chip.on{background:var(--accent); border-color:var(--accent); color:var(--on-accent); font-weight:500;
  box-shadow:0 0 14px rgba(var(--accent-rgb),.3)}
.chip.on.loss{background:var(--loss); border-color:var(--loss); color:#fff;
  box-shadow:0 0 14px rgba(var(--loss-rgb),.3)}
.chip.on.win{background:var(--win); border-color:var(--win); color:var(--void);
  box-shadow:0 0 14px rgba(var(--win-rgb),.3)}
.inp{width:100%; background:var(--panel2); border:1px solid var(--line2); color:var(--bone);
  padding:10px 12px; border-radius:4px; font-size:13px; font-family:var(--sans)}
.inp:focus{outline:none; border-color:var(--accent); box-shadow:0 0 0 3px rgba(var(--accent-rgb),.16)}
.root button:focus-visible,.root select:focus-visible{outline:2px solid var(--accent); outline-offset:2px}
.counter{font-size:11px; color:var(--dimmer); text-align:right; margin-top:4px}
.save{width:100%; background:linear-gradient(100deg,var(--accent),var(--grad2)); color:var(--on-accent);
  border:none; padding:12px; border-radius:4px; font-size:13px; font-weight:600; margin-top:4px;
  box-shadow:0 0 24px rgba(var(--accent-rgb),.28)}
.save:hover{filter:brightness(1.1)}
.triple{display:grid; grid-template-columns:1fr 1fr 1fr; gap:9px; margin-bottom:10px}
.triple label{display:block; font-size:12.5px; color:var(--bone); margin-bottom:7px}
.derived{font-size:12.5px; color:var(--dim); padding:10px 13px; background:rgba(var(--accent-rgb),.08);
  border:1px solid rgba(var(--accent-rgb),.25); border-radius:4px; margin-bottom:16px}
.derived b{color:var(--accent)}
.warn{display:flex; align-items:flex-start; gap:9px; font-size:12px; color:var(--warn);
  background:rgba(var(--warn-rgb),.1); border:1px solid rgba(var(--warn-rgb),.3);
  padding:12px 14px; border-radius:4px; line-height:1.45}
.warn svg{flex-shrink:0; margin-top:1px}

/* insights */
.pb-row{display:flex; align-items:center; gap:14px; padding:9px 0; border-bottom:1px solid var(--line)}
.pb-row:last-child{border-bottom:none}
.pb-name{width:186px; font-size:12.5px; display:flex; align-items:center; gap:8px; flex-shrink:0}
.decay{display:inline-flex; align-items:center; gap:4px; font-size:11px; color:var(--warn)}
.pb-bar{flex:1; height:7px; background:var(--panel2); border-radius:4px; overflow:hidden}
.pb-fill{height:100%; border-radius:4px}
.pb-num{width:46px; text-align:right; font-size:12.5px}
.pb-n{width:26px; text-align:right; font-size:11px}
.ab{display:flex; text-align:center}
.ab-side{flex:1; padding:10px}
.ab-div{width:1px; background:var(--line)}
.ab-label{font-size:12px; color:var(--dim)}
.ab-v{font-family:var(--display); font-size:38px; font-weight:700; margin-top:6px; letter-spacing:-1.8px}
.ab-v.grad{background:linear-gradient(100deg,var(--win),var(--grad2));
  -webkit-background-clip:text; background-clip:text; -webkit-text-fill-color:transparent}
.ab-n{font-size:11.5px; color:var(--dimmer); margin-top:3px}
.insight{font-size:12.5px; color:var(--dim); line-height:1.55; margin-top:16px;
  padding-top:14px; border-top:1px solid var(--line); max-width:52ch}

/* journal */
.day-row{display:flex; align-items:center; gap:14px; padding:10px 0; border-bottom:1px solid var(--line); font-size:12.5px}
.day-row:last-child{border-bottom:none}
.day-row .num{width:66px}
.day-note{width:20px; text-align:right; color:var(--dimmer); font-size:11.5px}
.day-lesson{flex:1; color:var(--dim); overflow:hidden; text-overflow:ellipsis; white-space:nowrap}
`;

export default makeCSS;
