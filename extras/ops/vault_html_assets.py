"""Static design tokens, CSS, icons, and core JS helpers for offline HTML dashboards."""

import html

_LIGHT_TOKENS = """
  color-scheme: light;
  --bg: #f5f4f0; --surface: #fffefb; --surface-2: #f4f2ed; --surface-3: #ebe8e1;
  --line: #e5e1d8; --line-strong: #d3cec3;
  --text: #1d1c19; --text-2: #46433d; --muted: #77736a; --faint: #a39e93;
  --accent: #2c5aa8; --ok: #2e7a4e; --err: #b23a31; --warn: #a3640e; --info: #2c5aa8; --violet: #6b4aaf;
  --mark: rgba(222, 168, 46, .30);
  --shadow: 0 1px 0 rgba(40, 32, 16, .03), 0 1px 2px rgba(40, 32, 16, .05), 0 10px 28px -20px rgba(40, 32, 16, .22);
  --shadow-pop: 0 18px 48px -14px rgba(30, 24, 10, .34);
  --scrim: rgba(28, 24, 16, .22);
"""

_DARK_TOKENS = """
  color-scheme: dark;
  --bg: #121211; --surface: #1a1a18; --surface-2: #20201e; --surface-3: #2a2a27;
  --line: #2d2c29; --line-strong: #3c3b37;
  --text: #ebe9e4; --text-2: #cfccc4; --muted: #9b978d; --faint: #6d6a62;
  --accent: #8aade8; --ok: #70c291; --err: #ec7e74; --warn: #e3aa50; --info: #8aade8; --violet: #b09aeb;
  --mark: rgba(227, 170, 80, .30);
  --shadow: 0 1px 0 rgba(0, 0, 0, .25), 0 10px 28px -18px rgba(0, 0, 0, .7);
  --shadow-pop: 0 22px 56px -14px rgba(0, 0, 0, .75);
  --scrim: rgba(0, 0, 0, .45);
"""

_CSS = (
    ":root {" + _LIGHT_TOKENS + """
  --r: 10px;
  --font: system-ui, -apple-system, "Segoe UI Variable Text", "Segoe UI", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", "Noto Sans CJK SC", sans-serif;
  --mono: ui-monospace, "SF Mono", "Cascadia Code", "JetBrains Mono", Consolas, Menlo, monospace;
}
@media (prefers-color-scheme: dark) { :root:not([data-theme="light"]) {""" + _DARK_TOKENS + """} }
:root[data-theme="dark"] {""" + _DARK_TOKENS + """}
"""
    + r"""
* { box-sizing: border-box; }
html { -webkit-text-size-adjust: 100%; }
body {
  margin: 0; background: var(--bg); color: var(--text);
  font: 13.5px/1.55 var(--font); font-variant-numeric: tabular-nums;
  -webkit-font-smoothing: antialiased; text-rendering: optimizeLegibility;
}
.wrap { max-width: 1240px; margin: 0 auto; padding: 22px 22px 48px; }
a { color: var(--accent); text-decoration: none; }
a:hover { text-decoration: underline; text-underline-offset: 2px; }
b, strong { font-weight: 620; }
mark { background: var(--mark); color: inherit; border-radius: 2px; padding: 0 1px; }
::selection { background: color-mix(in srgb, var(--accent) 24%, transparent); }
.mono { font-family: var(--mono); font-size: 12px; }
.id { font-family: var(--mono); font-size: 12px; font-weight: 600; color: var(--text); white-space: nowrap; }
.muted { color: var(--muted); }
.faint { color: var(--faint); }
.desc { color: var(--muted); font-size: 12px; margin-top: 2px; line-height: 1.5; }
.nowrap { white-space: nowrap; }
.num { text-align: right; }
.hide { display: none !important; }

/* top bar */
.topbar { display: flex; align-items: center; gap: 14px; margin-bottom: 18px; }
.brand {
  width: 34px; height: 34px; flex: none; border-radius: 9px; display: grid; place-items: center;
  background: var(--surface); border: 1px solid var(--line-strong); color: var(--text-2); box-shadow: var(--shadow);
}
.title-block { min-width: 0; }
.title-block h1 { margin: 0; font-size: 19px; font-weight: 650; letter-spacing: -.015em; line-height: 1.3; }
.meta { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 12px; color: var(--muted); font-size: 12px; margin-top: 2px; }
.meta .sep { width: 3px; height: 3px; border-radius: 50%; background: var(--faint); }
.top-actions { margin-left: auto; display: flex; align-items: center; gap: 8px; }
.icon-btn {
  appearance: none; width: 32px; height: 32px; border-radius: 8px; display: grid; place-items: center; cursor: pointer;
  border: 1px solid var(--line); background: var(--surface); color: var(--text-2); box-shadow: var(--shadow);
  transition: border-color .15s, color .15s, background .15s;
}
.icon-btn:hover { border-color: var(--line-strong); color: var(--text); background: var(--surface-2); }
.icon-btn .i-sun { display: none; }
:root[data-theme="dark"] .icon-btn .i-sun { display: block; }
:root[data-theme="dark"] .icon-btn .i-moon { display: none; }
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) .icon-btn .i-sun { display: block; }
  :root:not([data-theme="light"]) .icon-btn .i-moon { display: none; }
}

/* KPI tiles */
.kpis { display: grid; grid-template-columns: repeat(auto-fit, minmax(178px, 1fr)); gap: 10px; margin-bottom: 18px; }
.kpi {
  position: relative; min-width: 0; padding: 12px 14px 12px; border-radius: var(--r);
  background: var(--surface); border: 1px solid var(--line); box-shadow: var(--shadow);
  transition: border-color .15s, transform .15s, box-shadow .15s;
}
.kpi.click { cursor: pointer; }
.kpi.click:hover { border-color: var(--line-strong); transform: translateY(-1px); }
.kpi.on { border-color: var(--accent); box-shadow: inset 0 0 0 1px var(--accent), var(--shadow); }
.k-label { font-size: 11px; letter-spacing: .06em; text-transform: uppercase; color: var(--muted); display: flex; align-items: center; gap: 6px; }
.k-label .dotx { width: 6px; height: 6px; border-radius: 50%; background: var(--tone, var(--faint)); }
.k-val { font-size: 22px; font-weight: 640; letter-spacing: -.02em; line-height: 1.25; margin-top: 4px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.k-unit { font-size: 12px; font-weight: 500; color: var(--muted); margin-left: 3px; letter-spacing: 0; }
.k-sub { font-size: 11.5px; color: var(--muted); margin-top: 2px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }

/* tabs */
.tabs { display: flex; gap: 2px; border-bottom: 1px solid var(--line); margin-bottom: 18px; overflow-x: auto; scrollbar-width: none; }
.tab {
  appearance: none; background: none; border: 0; border-bottom: 2px solid transparent; margin-bottom: -1px;
  padding: 9px 14px 10px; font: inherit; font-size: 13px; font-weight: 560; color: var(--muted); cursor: pointer;
  display: inline-flex; align-items: center; gap: 7px; white-space: nowrap; transition: color .15s, border-color .15s;
}
.tab:hover { color: var(--text); }
.tab.on { color: var(--text); border-bottom-color: var(--text); }
.tab .cnt { font-size: 11px; line-height: 18px; min-width: 20px; padding: 0 6px; border-radius: 999px; background: var(--surface-3); color: var(--muted); text-align: center; }
.tab.on .cnt { background: var(--text); color: var(--bg); }
.panel { display: none; }
.panel.on { display: block; animation: rise .22s ease-out; }
@keyframes rise { from { opacity: 0; transform: translateY(4px); } to { opacity: 1; transform: none; } }
@media (prefers-reduced-motion: reduce) { *, *::before { animation: none !important; transition: none !important; } }

/* cards */
.card { background: var(--surface); border: 1px solid var(--line); border-radius: var(--r); box-shadow: var(--shadow); margin-bottom: 16px; overflow: hidden; }
.card-h { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 10px; padding: 12px 16px; border-bottom: 1px solid var(--line); }
.card-h h2 { margin: 0; font-size: 13.5px; font-weight: 640; letter-spacing: -.005em; display: inline-flex; align-items: center; gap: 8px; }
.card-h .sub { font-size: 12px; color: var(--muted); }
.grow { flex: 1; }
.card-b { padding: 14px 16px; }
.card.accent-err { border-top: 2px solid var(--err); }
.card.accent-warn { border-top: 2px solid var(--warn); }
.card.accent-ok { border-top: 2px solid var(--ok); }
.grid2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(400px, 1fr)); gap: 16px; margin-bottom: 16px; }
.grid2 > .card { margin-bottom: 0; }
.count { font-size: 11px; line-height: 18px; min-width: 20px; padding: 0 6px; border-radius: 999px; background: var(--surface-3); color: var(--muted); text-align: center; font-weight: 600; }

/* toolbar + inputs */
.toolbar { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 10px; padding: 10px 16px; border-bottom: 1px solid var(--line); background: var(--surface-2); }
.search { position: relative; flex: 1 1 240px; min-width: 200px; max-width: 440px; }
.search svg { position: absolute; left: 9px; top: 50%; transform: translateY(-50%); color: var(--faint); pointer-events: none; }
.search input {
  width: 100%; height: 30px; padding: 0 10px 0 30px; border-radius: 7px; outline: none;
  border: 1px solid var(--line); background: var(--surface); color: var(--text); font: inherit; font-size: 12.5px;
  transition: border-color .15s, box-shadow .15s;
}
.search input::placeholder { color: var(--faint); }
.search input:focus, select:focus { border-color: var(--accent); box-shadow: 0 0 0 3px color-mix(in srgb, var(--accent) 16%, transparent); }
select {
  height: 30px; padding: 0 8px; border-radius: 7px; outline: none; max-width: 220px;
  border: 1px solid var(--line); background: var(--surface); color: var(--text); font: inherit; font-size: 12.5px;
}
.seg { display: inline-flex; gap: 2px; padding: 2px; border-radius: 8px; border: 1px solid var(--line); background: var(--surface); }
.seg button {
  appearance: none; border: 0; background: none; font: inherit; font-size: 12px; color: var(--muted);
  padding: 3px 10px; border-radius: 6px; cursor: pointer; white-space: nowrap; transition: color .12s, background .12s;
}
.seg button:hover { color: var(--text); }
.seg button.on { background: var(--surface-3); color: var(--text); font-weight: 600; box-shadow: inset 0 0 0 1px var(--line-strong); }
.check { display: inline-flex; align-items: center; gap: 6px; font-size: 12.5px; color: var(--text-2); cursor: pointer; user-select: none; }
.check input { accent-color: var(--accent); margin: 0; }
.count-note { margin-left: auto; font-size: 12px; color: var(--muted); white-space: nowrap; }

/* badges */
.b {
  display: inline-flex; align-items: center; gap: 5px; height: 20px; padding: 0 8px; border-radius: 999px;
  font-size: 11.5px; font-weight: 560; letter-spacing: .01em; white-space: nowrap; vertical-align: middle;
  color: var(--tone); background: color-mix(in srgb, var(--tone) 11%, transparent);
  border: 1px solid color-mix(in srgb, var(--tone) 24%, transparent);
}
.b::before { content: ""; width: 6px; height: 6px; border-radius: 50%; background: currentColor; opacity: .9; }
.b.nodot::before { display: none; }
.t-ok { --tone: var(--ok); } .t-err { --tone: var(--err); } .t-warn { --tone: var(--warn); }
.t-info { --tone: var(--info); } .t-violet { --tone: var(--violet); } .t-mute { --tone: var(--muted); }
.chip {
  display: inline-flex; align-items: center; height: 20px; padding: 0 7px; border-radius: 5px; margin: 1px 4px 1px 0;
  background: var(--surface-3); color: var(--text-2); font-size: 11.5px; white-space: nowrap;
}
.chip.mono { font-family: var(--mono); font-size: 11px; }

/* buttons */
.btn {
  display: inline-flex; align-items: center; gap: 5px; height: 24px; padding: 0 9px; border-radius: 6px; cursor: pointer;
  border: 1px solid var(--line); background: var(--surface); color: var(--text-2); font: inherit; font-size: 12px; font-weight: 520;
  white-space: nowrap; text-decoration: none !important; transition: border-color .15s, color .15s, background .15s;
}
.btn:hover { border-color: var(--line-strong); color: var(--text); background: var(--surface-2); }
.btn.primary { color: var(--accent); border-color: color-mix(in srgb, var(--accent) 34%, var(--line)); background: color-mix(in srgb, var(--accent) 6%, var(--surface)); }
.btn.primary:hover { background: color-mix(in srgb, var(--accent) 12%, var(--surface)); }
.btn.lg { height: 30px; padding: 0 12px; font-size: 12.5px; }
.btns { display: flex; flex-wrap: wrap; gap: 4px; }

/* tables */
.tw { overflow-x: auto; }
table { width: 100%; border-collapse: separate; border-spacing: 0; font-size: 12.8px; }
thead th {
  position: sticky; top: 0; z-index: 1; background: var(--surface); text-align: left; white-space: nowrap;
  padding: 8px 12px; border-bottom: 1px solid var(--line); font-size: 11px; font-weight: 600; letter-spacing: .05em; text-transform: uppercase; color: var(--muted);
}
tbody td { padding: 9px 12px; border-bottom: 1px solid var(--line); vertical-align: top; }
tbody tr:last-child td { border-bottom: 0; }
tbody tr.row td { transition: background .12s; }
tbody tr.row:hover td { background: var(--surface-2); }
tr.xp { cursor: pointer; }
tr.sel td { background: color-mix(in srgb, var(--accent) 6%, var(--surface)) !important; }
tr.dim td { opacity: .6; }
.chev { display: inline-block; width: 12px; color: var(--faint); transition: transform .15s; margin-right: 4px; font-size: 14px; line-height: 1; }
tr.open .chev { transform: rotate(90deg); color: var(--text-2); }
tr.detail td { background: var(--surface-2); padding: 0; }
tr.detail.hide { display: none; }
.detail-in { padding: 12px 16px 14px 34px; display: grid; gap: 8px; font-size: 12.5px; color: var(--text-2); animation: rise .18s ease-out; }

/* key-value */
.kv { display: grid; grid-template-columns: max-content 1fr; gap: 6px 16px; margin: 0; font-size: 12.5px; }
.kv dt { color: var(--muted); }
.kv dd { margin: 0; min-width: 0; overflow-wrap: anywhere; }

/* meters */
.meter { position: relative; height: 6px; border-radius: 999px; background: var(--surface-3); overflow: hidden; }
.meter > i { display: block; height: 100%; border-radius: inherit; background: var(--tone, var(--accent)); transform-origin: left center; animation: grow .6s cubic-bezier(.2, .7, .2, 1); transition: width .3s; }
@keyframes grow { from { transform: scaleX(0); } to { transform: scaleX(1); } }
.meter.thick { height: 8px; }
.slots { display: flex; gap: 3px; }
.slots i { flex: 1; height: 8px; border-radius: 2px; background: var(--surface-3); }
.slots i.on { background: var(--tone, var(--accent)); }

/* empty state */
.empty { padding: 24px 16px; text-align: center; color: var(--muted); font-size: 12.5px; }
.empty .e-mark { width: 28px; height: 28px; margin: 0 auto 8px; border-radius: 50%; border: 1px dashed var(--line-strong); }
.empty .e-hint { margin-top: 4px; font-size: 11.5px; color: var(--faint); }

/* action list */
.actions { list-style: none; margin: 0; padding: 0; }
.action { position: relative; display: flex; align-items: flex-start; gap: 12px; padding: 11px 16px 11px 18px; border-bottom: 1px solid var(--line); }
.action:last-child { border-bottom: 0; }
.action::before { content: ""; position: absolute; left: 0; top: 9px; bottom: 9px; width: 3px; border-radius: 0 3px 3px 0; background: var(--tone); }
.action .a-idx { font-family: var(--mono); font-size: 11px; color: var(--faint); padding-top: 2px; min-width: 18px; }
.action .a-text { flex: 1; min-width: 0; line-height: 1.6; color: var(--text); }
.action .a-go { flex: none; }

/* tiles */
.tiles { display: grid; grid-template-columns: repeat(auto-fill, minmax(270px, 1fr)); gap: 10px; padding: 14px 16px; }
.tile { border: 1px solid var(--line); border-radius: 9px; padding: 11px 13px; background: var(--surface); display: flex; flex-direction: column; gap: 6px; min-width: 0; transition: border-color .15s; }
.tile:hover { border-color: var(--line-strong); }
.tile-h { display: flex; align-items: center; gap: 8px; }
.tile-h b { font-size: 13px; }
.tile .clamp { display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
.tile-f { display: flex; align-items: center; gap: 8px; margin-top: auto; padding-top: 4px; font-size: 11.5px; color: var(--muted); }

details.fold > summary { list-style: none; cursor: pointer; display: flex; align-items: center; gap: 8px; padding: 12px 16px; font-size: 13.5px; font-weight: 640; }
details.fold > summary::-webkit-details-marker { display: none; }
details.fold > summary::before { content: "›"; color: var(--faint); font-size: 15px; transition: transform .15s; display: inline-block; width: 10px; }
details.fold[open] > summary::before { transform: rotate(90deg); }
details.fold[open] > summary { border-bottom: 1px solid var(--line); }

/* compute */
.gauges { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 14px; margin-bottom: 14px; }
.gauge { border: 1px solid var(--line); border-radius: 9px; padding: 10px 12px; background: var(--surface-2); }
.g-label { font-size: 11px; letter-spacing: .05em; text-transform: uppercase; color: var(--muted); }
.g-val { font-size: 20px; font-weight: 640; letter-spacing: -.02em; margin: 2px 0 7px; white-space: nowrap; }
.g-val small { font-size: 11.5px; font-weight: 500; color: var(--muted); margin-left: 3px; letter-spacing: 0; }
.pool-top { display: flex; flex-wrap: wrap; align-items: flex-end; gap: 10px 26px; margin-bottom: 12px; }
.pool-big { font-size: 30px; font-weight: 660; letter-spacing: -.03em; line-height: 1.1; }
.pool-big small { font-size: 13px; font-weight: 500; color: var(--muted); margin-left: 4px; letter-spacing: 0; }
.stat .s-label { font-size: 11px; letter-spacing: .05em; text-transform: uppercase; color: var(--muted); }
.stat .s-val { font-size: 15px; font-weight: 620; }
.acct { display: grid; grid-template-columns: minmax(130px, 1.3fr) minmax(110px, 1.4fr) .9fr .8fr .8fr; gap: 12px; align-items: center; padding: 10px 0; border-top: 1px solid var(--line); font-size: 12.5px; }
.acct .a-head { font-size: 11px; letter-spacing: .05em; text-transform: uppercase; color: var(--muted); }
.acct.head { padding: 6px 0; }

/* RSI */
.rsi-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(330px, 1fr)); gap: 12px; padding: 14px 16px; }
.rsi { border: 1px solid var(--line); border-radius: 9px; background: var(--surface); overflow: hidden; }
.rsi.warn { border-left: 3px solid var(--warn); }
.rsi.ok { border-left: 3px solid var(--ok); }
.rsi-h { display: flex; align-items: center; gap: 8px; padding: 10px 13px; border-bottom: 1px solid var(--line); }
.rsi-m { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 0; border-bottom: 1px solid var(--line); }
.rsi-m > div { padding: 9px 12px; min-width: 0; }
.rsi-m > div + div { border-left: 1px solid var(--line); }
.rsi-m .s-val { font-size: 12.5px; font-weight: 600; margin: 2px 0 5px; overflow-wrap: anywhere; }
.rsi-p { margin: 0; padding: 10px 13px 11px 32px; font-size: 12.5px; color: var(--text-2); }
.rsi-p li { margin: 2px 0; line-height: 1.55; }
.rsi-p li::marker { color: var(--faint); font-family: var(--mono); font-size: 11px; }

/* drawer */
.scrim { position: fixed; inset: 0; z-index: 40; background: var(--scrim); opacity: 0; pointer-events: none; transition: opacity .2s; }
.scrim.on { opacity: 1; pointer-events: auto; }
.drawer {
  position: fixed; top: 0; right: 0; bottom: 0; z-index: 41; width: min(540px, 94vw); display: flex; flex-direction: column;
  background: var(--surface); border-left: 1px solid var(--line); box-shadow: var(--shadow-pop);
  transform: translateX(104%); transition: transform .26s cubic-bezier(.2, .7, .2, 1);
}
.drawer.on { transform: none; }
.drawer-h { display: flex; align-items: center; gap: 10px; padding: 14px 18px; border-bottom: 1px solid var(--line); }
.drawer-b { flex: 1; overflow: auto; padding: 18px; }
.field { margin-bottom: 16px; }
.f-label { font-size: 11px; letter-spacing: .06em; text-transform: uppercase; color: var(--muted); margin-bottom: 5px; }
.f-val { font-size: 13px; line-height: 1.6; overflow-wrap: anywhere; }
.statement { font-size: 15px; line-height: 1.7; color: var(--text); letter-spacing: -.003em; }
.codebox { display: flex; align-items: center; gap: 8px; padding: 6px 6px 6px 10px; border-radius: 7px; background: var(--surface-2); border: 1px solid var(--line); }
.codebox code { flex: 1; min-width: 0; overflow-x: auto; white-space: nowrap; font-family: var(--mono); font-size: 11.5px; color: var(--text-2); scrollbar-width: thin; }
.toast {
  position: fixed; left: 50%; bottom: 22px; z-index: 60; transform: translate(-50%, 10px); opacity: 0; pointer-events: none;
  padding: 7px 14px; border-radius: 8px; background: var(--text); color: var(--bg); font-size: 12.5px; box-shadow: var(--shadow-pop); transition: opacity .2s, transform .2s;
}
.toast.on { opacity: 1; transform: translate(-50%, 0); }

/* program tree */
.banner { display: grid; grid-template-columns: 1.5fr 1fr; background: var(--surface); border: 1px solid var(--line); border-radius: var(--r); box-shadow: var(--shadow); margin-bottom: 16px; overflow: hidden; }
.banner > div { padding: 16px 18px; min-width: 0; }
.banner > div + div { border-left: 1px solid var(--line); background: var(--surface-2); }
.eyebrow { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-bottom: 7px; font-size: 11px; letter-spacing: .08em; text-transform: uppercase; color: var(--muted); }
.ns-stmt { font-size: 15.5px; line-height: 1.65; font-weight: 540; letter-spacing: -.005em; }
.legend { display: flex; flex-wrap: wrap; gap: 4px 14px; font-size: 12px; color: var(--muted); }
.legend span { display: inline-flex; align-items: center; gap: 6px; }
.legend i { width: 8px; height: 8px; border-radius: 50%; background: var(--tone); }
.tree { padding: 10px 16px 16px; }
.node { position: relative; }
.node-row {
  display: flex; align-items: flex-start; gap: 10px; margin: 6px 0; padding: 9px 12px; cursor: pointer;
  border: 1px solid var(--line); border-radius: 8px; background: var(--surface); transition: border-color .15s, box-shadow .15s, background .15s;
}
.node-row:hover { border-color: var(--line-strong); }
.node.focus > .node-row { border-color: color-mix(in srgb, var(--accent) 48%, var(--line)); background: color-mix(in srgb, var(--accent) 4%, var(--surface)); box-shadow: 0 0 0 3px color-mix(in srgb, var(--accent) 10%, transparent); }
.node.ghost > .node-row { opacity: .58; }
.twist { flex: none; width: 16px; height: 18px; display: grid; place-items: center; color: var(--faint); border-radius: 4px; font-size: 14px; transition: transform .15s, background .15s; }
.twist:hover { background: var(--surface-3); color: var(--text); }
.twist.leaf { visibility: hidden; }
.node.collapsed > .node-row .twist { transform: rotate(-90deg); }
.sdot { flex: none; width: 9px; height: 9px; margin-top: 5px; border-radius: 50%; background: var(--tone); box-shadow: 0 0 0 3px color-mix(in srgb, var(--tone) 17%, transparent); }
.node-main { flex: 1; min-width: 0; }
.node-top { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 8px; }
.node-stmt { margin-top: 3px; color: var(--text-2); line-height: 1.6; }
.node-meta { flex: none; display: flex; align-items: center; gap: 6px; font-size: 11.5px; color: var(--muted); }
.node-detail { display: none; margin: -2px 0 8px 26px; padding: 11px 13px; border: 1px dashed var(--line-strong); border-radius: 8px; background: var(--surface-2); font-size: 12.5px; animation: rise .18s ease-out; }
.node.detail-on > .node-detail { display: block; }
.node.collapsed > .children { display: none; }
.children { position: relative; margin-left: 19px; padding-left: 18px; border-left: 1px solid var(--line-strong); }
.children > .node::before { content: ""; position: absolute; left: -18px; top: 24px; width: 15px; border-top: 1px solid var(--line-strong); }
.children > .node:last-child::after { content: ""; position: absolute; left: -19px; top: 25px; bottom: 0; width: 2px; background: var(--surface); }
.claims { list-style: none; margin: 6px 0 0; padding: 0; display: grid; gap: 6px; }
.claims li { display: flex; gap: 8px; align-items: flex-start; }
.sub-h { font-size: 11px; letter-spacing: .06em; text-transform: uppercase; color: var(--muted); margin: 10px 0 4px; }
.sub-h:first-child { margin-top: 0; }
.agenda { display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 12px; padding: 14px 16px; }
.ag { border: 1px solid var(--line); border-radius: 9px; padding: 11px 13px; }
.ag ul { list-style: none; margin: 8px 0 0; padding: 0; display: grid; gap: 6px; font-size: 12.5px; }
.ag li { display: flex; gap: 8px; align-items: flex-start; line-height: 1.5; }
.ag li.f { color: var(--text); }
.ag li.f .id { color: var(--accent); }
.radar { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; padding: 14px 16px 4px; }
.radar .gauge .g-val { margin-bottom: 0; }

.foot { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 6px; margin-top: 26px; font-size: 11.5px; color: var(--faint); }
@media (max-width: 760px) {
  .wrap { padding: 16px 12px 40px; }
  .grid2 { grid-template-columns: 1fr; }
  .gauges, .radar { grid-template-columns: 1fr; }
  .acct { grid-template-columns: 1fr 1fr; }
  .banner { grid-template-columns: 1fr; }
  .banner > div + div { border-left: 0; border-top: 1px solid var(--line); }
  .rsi-m { grid-template-columns: 1fr; }
  .rsi-m > div + div { border-left: 0; border-top: 1px solid var(--line); }
}
"""
)

# ---------------------------------------------------------------------------------------------
# Shared JS helpers (concatenated before each page script; all inside one IIFE)
# ---------------------------------------------------------------------------------------------

_THEME_BOOT = (
    'try{var t=localStorage.getItem("rds-theme");'
    'if(t==="dark"||t==="light")document.documentElement.setAttribute("data-theme",t);}catch(e){}'
)

_CORE_JS = r"""
const $ = (s, r) => (r || document).querySelector(s);
const $$ = (s, r) => Array.from((r || document).querySelectorAll(s));
const esc = s => String(s == null ? "" : s).replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"})[c]);
const D = JSON.parse((document.getElementById(DATA_ID) || {}).textContent || "{}");
const store = {
  get(k) { try { return window.localStorage.getItem(k); } catch (e) { return null; } },
  set(k, v) { try { window.localStorage.setItem(k, v); } catch (e) { /* sandboxed viewer */ } },
};
const obsUrl = rel => {
  if (!rel) return "";
  rel = String(rel);
  if (/^(https?:|file:|obsidian:|mailto:)/i.test(rel)) return rel;
  const clean = rel.replace(/\\/g, "/").replace(/^\/+/, "");
  if (D.vault_name) return "obsidian://open?vault=" + encodeURIComponent(D.vault_name) + "&file=" + encodeURIComponent(clean);
  return encodeURI(clean);
};
const openTarget = (href, newTab) => {
  if (!href) return false;
  let pWin = null;
  try { pWin = (window.parent && window.parent !== window) ? window.parent : null; } catch (e) { pWin = null; }
  const pApp = pWin && pWin.app;
  const openLocal = local => {
    if (!pWin || typeof pWin.require !== "function") return false;
    const norm = /^[A-Za-z]:\//.test(local) ? local.replace(/\//g, "\\") : local;
    const elec = pWin.require("electron");
    if (elec && elec.shell && typeof elec.shell.openPath === "function") {
      elec.shell.openPath(norm);
      return true;
    }
    return false;
  };
  if (/^obsidian:\/\/open\?/i.test(href) && pApp && pApp.workspace) {
    try {
      const qs = new URLSearchParams(href.split("?")[1] || "");
      const rel = (qs.get("file") || "").split("#")[0].replace(/\\/g, "/").replace(/^\/+/, "");
      if (rel) {
        const af = pApp.vault && (pApp.vault.getAbstractFileByPath(rel) || pApp.vault.getAbstractFileByPath(rel + ".md"));
        if (af && Array.isArray(af.children)) {
          const fe = pApp.internalPlugins && pApp.internalPlugins.getEnabledPluginById && pApp.internalPlugins.getEnabledPluginById("file-explorer");
          if (fe && fe.instance && typeof fe.instance.revealInFolder === "function") {
            fe.instance.revealInFolder(af);
            return true;
          }
          if (pApp.vault.adapter && typeof pApp.vault.adapter.getFullPath === "function" && openLocal(pApp.vault.adapter.getFullPath(af.path))) {
            return true;
          }
        }
        if (af) pApp.workspace.getLeaf(!!newTab).openFile(af);
        else pApp.workspace.openLinkText(rel, "", !!newTab);
        return true;
      }
    } catch (e) { /* fall through */ }
  }
  if (/^file:\/\//i.test(href) && pWin && typeof pWin.require === "function") {
    try {
      let local = decodeURIComponent(href.replace(/^file:\/\//i, ""));
      if (/^\/[A-Za-z]:\//.test(local)) local = local.slice(1);
      if (openLocal(local)) return true;
    } catch (e) { /* fall through */ }
  }
  if (/^https?:\/\//i.test(href) && pWin) {
    try {
      if (typeof pWin.require === "function") {
        const elec = pWin.require("electron");
        if (elec && elec.shell && typeof elec.shell.openExternal === "function") {
          elec.shell.openExternal(href);
          return true;
        }
      }
      pWin.open(href, "_blank", "noopener");
      return true;
    } catch (e) { /* fall through */ }
  }
  return false;
};
document.addEventListener("click", e => {
  const a = e.target && e.target.closest ? e.target.closest("a[href]") : null;
  if (!a) return;
  const href = a.getAttribute("href") || "";
  if (!href || href === "#" || href.startsWith("#")) return;
  if (openTarget(href, e.ctrlKey || e.metaKey || e.shiftKey)) {
    e.preventDefault();
    e.stopPropagation();
  }
}, true);
const link = (rel, label, cls) => rel ? `<a class="btn ${cls || ""}" href="${esc(obsUrl(rel))}">${esc(label)}</a>` : "";
const reEsc = s => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
const terms = q => String(q || "").trim().toLowerCase().split(/\s+/).filter(Boolean);
const matchQ = (hay, q) => {
  const t = terms(q);
  if (!t.length) return true;
  const h = String(hay == null ? "" : hay).toLowerCase();
  return t.every(x => h.includes(x));
};
const hl = (text, q) => {
  const s = String(text == null ? "" : text);
  const t = terms(q);
  if (!t.length || !s) return esc(s);
  const re = new RegExp("(" + t.map(reEsc).sort((a, b) => b.length - a.length).join("|") + ")", "gi");
  return s.split(re).map((part, i) => (i % 2 ? "<mark>" + esc(part) + "</mark>" : esc(part))).join("");
};
const num = v => (v === null || v === undefined || v === "" || typeof v === "boolean" || !isFinite(Number(v))) ? null : Number(v);
const fmt = (v, d) => {
  const n = num(v);
  return n == null ? "—" : n.toLocaleString("en-US", {minimumFractionDigits: d || 0, maximumFractionDigits: d || 0});
};
const STATUS_ZH = {
  open: "未做", partial: "部分", supported: "成立", refuted: "被推翻", retired: "退役", merged: "已合并",
  running: "运行中", queued: "排队", pending: "待定", done: "完成", failed: "失败", error: "失败", killed: "已终止",
  active: "进行中", paused: "暂停", archived: "归档", abandoned: "放弃", superseded: "已取代", retracted: "已撤回",
  idle: "空闲", ok: "正常", warn: "需关注", drafting: "起草中", draft: "草稿", submitted: "已投稿",
};
const zh = s => STATUS_ZH[String(s == null ? "" : s).toLowerCase()] || String(s == null || s === "" ? "—" : s);
const TONE_RULES = [
  ["err", /(err|fail|block|refut|falsif|dead|kill|abort|retract|crash|oom|timeout|denied|阻塞|失败|禁区|推翻|证伪|撤回)/i],
  ["ok", /(^ok$|pass|done|success|finish|complet|support|verif|proved|accept|idle|free|primitive|成立|通过|完成|空闲|原语|正常)/i],
  ["warn", /(warn|pend|queue|wait|partial|open|todo|draft|review|stale|pause|hold|high|待|部分|排队|警告|未做)/i],
  ["violet", /(lease|tool|infra|lock|租约|工具|底座)/i],
  ["info", /(run|active|progress|wip|ongoing|explor|asset|submit|进行|运行|资产)/i],
];
const toneOf = s => {
  const v = String(s == null ? "" : s);
  for (const [t, re] of TONE_RULES) if (re.test(v)) return t;
  return "mute";
};
const badge = (text, tone, title) => `<span class="b t-${tone || toneOf(text)}"${title ? ` title="${esc(title)}"` : ""}>${esc(text)}</span>`;
const stBadge = (s, tone) => badge(zh(s), tone || toneOf(s), s);
const parseDate = s => {
  const m = String(s || "").match(/(\d{4})-(\d{1,2})-(\d{1,2})/);
  return m ? Date.UTC(+m[1], +m[2] - 1, +m[3]) : null;
};
const TODAY = parseDate(D.today) != null ? parseDate(D.today) : (() => { const n = new Date(); return Date.UTC(n.getFullYear(), n.getMonth(), n.getDate()); })();
const daysTo = s => { const t = parseDate(s); return t == null ? null : Math.round((t - TODAY) / 86400000); };
const dueBadge = (s, prefix) => {
  if (!s) return "";
  const d = daysTo(s);
  if (d == null) return badge((prefix || "") + s, "mute");
  const tone = d <= 7 ? "err" : d <= 21 ? "warn" : "mute";
  const txt = d < 0 ? `已过 ${-d} 天` : d === 0 ? "今天到期" : `剩 ${d} 天`;
  return badge((prefix || "") + txt, tone, s);
};
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
const meter = (pct, tone, cls) => `<div class="meter ${cls || ""}"><i class="t-${tone || "info"}" style="width:${clamp(Number(pct) || 0, 0, 100).toFixed(1)}%"></i></div>`;
const empty = (msg, hint) => `<div class="empty"><div class="e-mark"></div><div>${esc(msg)}</div>${hint ? `<div class="e-hint">${hint}</div>` : ""}</div>`;
let toastTimer = 0;
const toast = msg => {
  let el = $("#toast");
  if (!el) { el = document.createElement("div"); el.id = "toast"; el.className = "toast"; document.body.appendChild(el); }
  el.textContent = msg;
  el.classList.add("on");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("on"), 1600);
};
const copyText = text => {
  const fallback = () => {
    const ta = document.createElement("textarea");
    ta.value = text; ta.style.position = "fixed"; ta.style.opacity = "0";
    document.body.appendChild(ta); ta.select();
    try { document.execCommand("copy"); toast("已复制到剪贴板"); } catch (e) { toast("复制失败，请手动选择"); }
    ta.remove();
  };
  if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(text).then(() => toast("已复制到剪贴板"), fallback);
  else fallback();
};
const bindSeg = (seg, cb) => {
  if (!seg) return;
  seg.addEventListener("click", ev => {
    const b = ev.target.closest("button[data-v]");
    if (!b) return;
    $$("button", seg).forEach(x => x.classList.toggle("on", x === b));
    cb(b.dataset.v);
  });
};
const rootEl = document.documentElement;
const effTheme = () => rootEl.getAttribute("data-theme") || (window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
$$("[data-theme-toggle]").forEach(b => b.addEventListener("click", () => {
  const next = effTheme() === "dark" ? "light" : "dark";
  rootEl.setAttribute("data-theme", next);
  store.set("rds-theme", next);
}));
document.addEventListener("keydown", ev => {
  const tag = (document.activeElement && document.activeElement.tagName) || "";
  if (ev.key === "/" && !/^(INPUT|TEXTAREA|SELECT)$/.test(tag)) {
    const s = $(".panel.on input[type=search]") || $("input[type=search]");
    if (s) { ev.preventDefault(); s.focus(); }
  }
});
"""

_ICON_BRAND = (
    '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" '
    'stroke-linecap="round" aria-hidden="true"><circle cx="12" cy="12" r="8.5"/><circle cx="12" cy="12" r="2.2"/>'
    '<path d="M12 1.8v4M12 18.2v4M1.8 12h4M18.2 12h4"/></svg>'
)
_ICON_SEARCH = (
    '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
    'stroke-linecap="round" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="M20 20l-3.5-3.5"/></svg>'
)
_THEME_BTN = (
    '<button class="icon-btn" type="button" data-theme-toggle title="切换明暗主题" aria-label="切换明暗主题">'
    '<svg class="i-moon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" '
    'stroke-linecap="round" stroke-linejoin="round"><path d="M20.5 14.5A8.5 8.5 0 1 1 9.5 3.5a7 7 0 0 0 11 11z"/></svg>'
    '<svg class="i-sun" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" '
    'stroke-linecap="round"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4'
    'M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></svg></button>'
)


def _search(input_id: str, placeholder: str) -> str:
    return (f'<label class="search">{_ICON_SEARCH}<input type="search" id="{input_id}" '
            f'placeholder="{html.escape(placeholder)}" autocomplete="off"/></label>')

