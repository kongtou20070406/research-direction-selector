"""Render offline single-file HTML dashboards for Obsidian (html-viewer) and browsers (0 LLM tokens).

Every page is self-contained: no CDN, no web fonts, no third-party code. Data is embedded as an
escaped JSON blob in ``<script type="application/json">`` and drawn client-side by a small inline
script. Pages follow ``prefers-color-scheme`` and offer a light/dark toggle remembered in
``localStorage``.

Public API: ``obsidian_uri``, ``render_command_center_html``, ``render_knowledge_html``,
``render_program_html``.
"""

from __future__ import annotations

import html
import json
from pathlib import Path
from urllib.parse import quote

__all__ = [
    "obsidian_uri",
    "render_command_center_html",
    "render_knowledge_html",
    "render_program_html",
]


def obsidian_uri(vault_name: str, rel_path: str) -> str:
    """Build an obsidian://open URI when vault_name is set, else a relative path."""
    rel = rel_path.replace("\\", "/").lstrip("/")
    if not vault_name:
        return quote(rel, safe="/:._-")
    return f"obsidian://open?vault={quote(vault_name, safe='')}&file={quote(rel, safe='')}"


def _safe_json_script(payload: object) -> str:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return raw.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


# ---------------------------------------------------------------------------------------------
# Design tokens and shared CSS
# ---------------------------------------------------------------------------------------------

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


def _topbar(title: str, *, back_id: str = "") -> str:
    back = f'<a class="btn lg hide" id="{back_id}" href="#">← 科研指挥台</a>' if back_id else ""
    return (
        '<header class="topbar">'
        f'<div class="brand">{_ICON_BRAND}</div>'
        f'<div class="title-block"><h1 id="page-title">{html.escape(title)}</h1><div class="meta" id="meta"></div></div>'
        f'<div class="top-actions">{back}{_THEME_BTN}</div>'
        '</header>'
    )


def _page(title: str, body: str, data_id: str, payload: object, script: str) -> str:
    return (
        '<!doctype html>\n<html lang="zh-CN">\n<head>\n<meta charset="utf-8"/>\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1"/>\n'
        '<meta name="color-scheme" content="light dark"/>\n'
        f'<title>{html.escape(title)}</title>\n'
        f'<script>{_THEME_BOOT}</script>\n'
        f'<style>{_CSS}</style>\n</head>\n<body>\n<div class="wrap">\n{body}\n'
        '<footer class="foot"><span>离线单文件渲染 · 无外部依赖</span><span>按 / 聚焦搜索</span></footer>\n</div>\n'
        f'<script id="{data_id}" type="application/json">{_safe_json_script(payload)}</script>\n'
        '<script>\n(function () {\n"use strict";\n'
        f'const DATA_ID = "{data_id}";\n{_CORE_JS}\n{script}\n'
        '})();\n</script>\n</body>\n</html>\n'
    )


# ---------------------------------------------------------------------------------------------
# Command center
# ---------------------------------------------------------------------------------------------

_CC_BODY = (
    """
<section class="kpis" id="kpis"></section>
<nav class="tabs" role="tablist">
  <button class="tab on" data-tab="overview" type="button">今日总览与待拍板 <span class="cnt" id="cnt-overview">0</span></button>
  <button class="tab" data-tab="compute" type="button">算力池（本机 GPU + Colab） <span class="cnt" id="cnt-compute">0</span></button>
  <button class="tab" data-tab="map" type="button">项目地图与 RSI 体检 <span class="cnt" id="cnt-map">0</span></button>
</nav>

<section class="panel on" id="tab-overview">
  <div class="card" id="card-actions">
    <div class="card-h"><h2>今日待拍板</h2><span class="count" id="action-count">0</span><span class="grow"></span><span id="action-tally"></span></div>
    <ul class="actions" id="action-list"></ul>
  </div>
  <div class="card" id="card-research">
    <div class="card-h"><h2>在研项目</h2><span class="count" id="research-count">0</span><span class="sub">点击行展开路径与知识库映射</span></div>
    <div class="toolbar">
      """ + _search("proj-search", "筛选项目名、进展、关键词…") + """
      <div class="seg" id="proj-seg">
        <button type="button" data-v="all" class="on">全部</button>
        <button type="button" data-v="active">活跃</button>
        <button type="button" data-v="alert">有门禁/待办</button>
        <button type="button" data-v="ddl">有 DDL</button>
      </div>
      <span class="count-note" id="proj-shown"></span>
    </div>
    <div class="tw"><table>
      <thead><tr><th style="width:30%">项目</th><th>状态 / DDL</th><th>进展与门禁</th><th>最新 PDF</th><th>直达</th></tr></thead>
      <tbody id="research-tbody"></tbody>
    </table></div>
  </div>
  <div class="card hide" id="card-tools">
    <div class="card-h"><h2>科研工具底座</h2><span class="count" id="tool-count">0</span></div>
    <div class="tiles" id="tool-tiles"></div>
  </div>
  <div class="card hide" id="card-refs">
    <details class="fold">
      <summary>外部参考资料 <span class="count" id="ref-count">0</span><span class="sub muted" style="font-weight:400;font-size:12px">非本人项目，仅供查阅</span></summary>
      <div class="tw"><table>
        <thead><tr><th>来源</th><th>说明</th><th>状态</th><th class="num">知识条目</th><th>参考笔记</th></tr></thead>
        <tbody id="ref-tbody"></tbody>
      </table></div>
    </details>
  </div>
</section>

<section class="panel" id="tab-compute">
  <div class="grid2">
    <div class="card" id="card-gpu">
      <div class="card-h"><h2>本机显卡</h2><span class="sub" id="gpu-device"></span><span class="grow"></span><span id="gpu-lock"></span></div>
      <div class="card-b" id="gpu-body"></div>
    </div>
    <div class="card" id="card-colab">
      <div class="card-h"><h2>Colab 账号池</h2><span class="sub" id="colab-updated"></span></div>
      <div class="card-b" id="colab-body"></div>
    </div>
  </div>
  <div class="card">
    <div class="card-h"><h2>高卡热持有租约</h2><span class="count" id="lease-count">0</span></div>
    <div class="tw"><table>
      <thead><tr><th>Session</th><th>账号</th><th>GPU</th><th>状态</th><th class="num">活跃任务</th></tr></thead>
      <tbody id="lease-tbody"></tbody>
    </table></div>
  </div>
  <div class="card">
    <div class="card-h"><h2>统一任务队列</h2><span class="count" id="job-count">0</span><span class="sub">本机与 Colab 任务合并展示</span></div>
    <div class="toolbar">
      """ + _search("job-search", "筛选任务 ID、项目、GPU、账号…") + """
      <div class="seg" id="job-src">
        <button type="button" data-v="all" class="on">全部来源</button>
        <button type="button" data-v="local">LOCAL</button>
        <button type="button" data-v="colab">Colab</button>
      </div>
      <div class="seg" id="job-st">
        <button type="button" data-v="all" class="on">全部状态</button>
        <button type="button" data-v="running">运行</button>
        <button type="button" data-v="queued">排队</button>
        <button type="button" data-v="done">完成</button>
        <button type="button" data-v="failed">失败</button>
      </div>
      <span class="count-note" id="job-shown"></span>
    </div>
    <div class="tw"><table>
      <thead><tr><th>ID</th><th>来源</th><th>项目 / 任务</th><th>状态</th><th>GPU</th><th>账号</th><th>摘要</th></tr></thead>
      <tbody id="job-tbody"></tbody>
    </table></div>
  </div>
</section>

<section class="panel" id="tab-map">
  <div class="card">
    <div class="card-h"><h2>快捷入口</h2></div>
    <div class="card-b btns" id="quick-links"></div>
  </div>
  <div class="card">
    <div class="card-h"><h2>全量项目与知识库映射</h2><span class="count" id="map-count">0</span></div>
    <div class="toolbar">
      """ + _search("map-search", "筛选名称、分类、路径…") + """
      <div class="seg" id="map-seg">
        <button type="button" data-v="all" class="on">全部</button>
        <button type="button" data-v="在研项目">在研</button>
        <button type="button" data-v="工具底座">工具</button>
        <button type="button" data-v="外部参考">外部参考</button>
      </div>
      <span class="count-note" id="map-shown"></span>
    </div>
    <div class="tw"><table>
      <thead><tr><th>名称</th><th>分类</th><th>状态</th><th style="width:150px">知识库条目</th><th>本地路径</th><th>文档库</th></tr></thead>
      <tbody id="map-tbody"></tbody>
    </table></div>
  </div>
  <div class="card">
    <div class="card-h"><h2>RSI 自我演进体检</h2><span class="count" id="rsi-count">0</span><span class="grow"></span><span id="rsi-tally"></span></div>
    <div id="rsi-body"></div>
  </div>
</section>
"""
)

_CC_JS = r"""
const C = D.colab || {}, G = D.gpu || {}, LG = C.local_gpu || {};
const research = D.research_projects || [], tools = D.tool_projects || [], refs = D.reference_projects || [];
const acts = D.actions || [], leases = C.leases || [], accounts = C.accounts || [];

/* header meta */
const meta = [`<span>更新 <span class="mono">${esc(D.generated_at || D.today || "—")}</span></span>`];
if (D.sync) meta.push(`<span>同步 ${D.sync_link ? `<a href="${esc(obsUrl(D.sync_link))}">${esc(D.sync)}</a>` : esc(D.sync)}</span>`);
if (D.knowledge_browser_rel) meta.push(`<a href="${esc(obsUrl(D.knowledge_browser_rel))}">知识库浏览器 →</a>`);
$("#meta").innerHTML = meta.join('<span class="sep"></span>');

/* local GPU model: live metrics from colab.local_gpu, last local run from gpu */
const pick = (...xs) => { for (const x of xs) if (x !== undefined && x !== null && x !== "") return x; return null; };
const lg = {
  device: pick(LG.name, G.gpu) || "",
  status: String(pick(LG.status, G.status) || ""),
  util: num(pick(LG.util_pct, G.util_pct)),
  memUsed: num(pick(LG.mem_used_mib, G.mem_used_mib)),
  memTotal: num(pick(LG.mem_total_mib, G.mem_total_mib)),
  temp: num(pick(LG.temp_c, G.temp_c)),
  job: pick(LG.active_job, G.active_local_job) || (/run/i.test(G.status || "") ? G.name : "") || "",
  queued: num(pick(LG.queued, G.queued_local_count)) || 0,
};
lg.known = !!(lg.device || lg.util != null || G.name || lg.job);
lg.memPct = lg.memUsed != null && lg.memTotal ? lg.memUsed / lg.memTotal * 100 : null;
const utilTone = v => v == null ? "mute" : v >= 90 ? "warn" : v >= 60 ? "info" : "ok";
const tempTone = v => v == null ? "mute" : v >= 86 ? "err" : v >= 78 ? "warn" : "ok";

/* jobs */
const isLocal = j => /local|本机|本地/i.test(`${j.account || ""} ${j.gpu || ""} ${j.source || ""} ${j.backend || ""}`);
const statusCat = s => {
  s = String(s || "").toLowerCase();
  if (/run|active|start/.test(s)) return "running";
  if (/queue|pend|wait|submit/.test(s)) return "queued";
  if (/fail|err|kill|abort|timeout|crash|cancel/.test(s)) return "failed";
  if (/done|finish|success|complet|^ok$/.test(s)) return "done";
  return "other";
};
const CAT_TONE = {running: "info", queued: "warn", done: "ok", failed: "err", other: "mute"};
const jobs = (C.jobs || []).map(j => Object.assign({}, j, {_local: isLocal(j), _cat: statusCat(j.status)}));
if (lg.job && !jobs.some(j => j._local && j._cat === "running")) {
  jobs.unshift({id: "local", project: "本机", name: lg.job, status: "running", gpu: lg.device, account: "LOCAL", note: "来自本机 GPU 快照", _local: true, _cat: "running"});
}
const runningN = jobs.filter(j => j._cat === "running").length;
const queuedN = jobs.filter(j => j._cat === "queued").length;

/* KPIs */
const errN = acts.filter(a => a.level === "err").length;
const kpis = [
  {label: "今日待拍板", val: acts.length, sub: acts.length ? `阻塞 ${errN} · 待定 ${acts.length - errN}` : "当前无阻塞事项", tone: errN ? "err" : acts.length ? "warn" : "ok", tab: "overview", target: "card-actions"},
  {label: "在研项目", val: research.length, sub: `工具底座 ${tools.length} · 外部参考 ${refs.length}`, tone: "info", tab: "overview", target: "card-research"},
  {label: "Colab 余额", val: C.total_cu != null ? fmt(C.total_cu, 1) : (C.banner_cu || "—"), unit: C.total_cu != null ? "CU" : "", sub: `实例 ${C.active_vms != null ? C.active_vms : "—"} · 排队 ${C.queued || 0}`, tone: "violet", tab: "compute"},
  {label: "本机 GPU", val: lg.util != null ? fmt(lg.util) : (lg.job ? "占用" : (lg.known ? "空闲" : "未登记")), unit: lg.util != null ? "%" : "", sub: lg.job ? `在跑 ${lg.job}` : (lg.device || "无本机快照"), tone: lg.job ? "violet" : (lg.known ? utilTone(lg.util) : "mute"), tab: "compute"},
  {label: "知识库有效条目", val: D.knowledge_total || 0, sub: D.knowledge_breakdown || "暂无条目", tone: "ok", href: D.knowledge_browser_rel},
];
$("#kpis").innerHTML = kpis.map((k, i) => `
  <div class="kpi ${(k.tab || k.href) ? "click" : ""} t-${k.tone || "mute"}" data-k="${i}" title="${esc(k.sub)}">
    <div class="k-label"><span class="dotx"></span>${esc(k.label)}</div>
    <div class="k-val">${esc(k.val)}${k.unit ? `<span class="k-unit">${esc(k.unit)}</span>` : ""}</div>
    <div class="k-sub">${esc(k.sub)}</div>
  </div>`).join("");
$$("#kpis .kpi.click").forEach(el => el.addEventListener("click", () => {
  const k = kpis[Number(el.dataset.k)];
  if (k.tab) {
    switchTab(k.tab);
    if (k.target) { const t = document.getElementById(k.target); if (t) t.scrollIntoView({behavior: "smooth", block: "start"}); }
  } else if (k.href) {
    const u = obsUrl(k.href);
    if (!openTarget(u, false)) window.location.href = u;
  }
}));

/* tabs */
function switchTab(name) {
  if (!document.getElementById("tab-" + name)) name = "overview";
  $$(".tab").forEach(b => b.classList.toggle("on", b.dataset.tab === name));
  $$(".panel").forEach(p => p.classList.toggle("on", p.id === "tab-" + name));
  store.set("rds-cc-tab", name);
}
$$(".tab").forEach(b => b.addEventListener("click", () => switchTab(b.dataset.tab)));
$("#cnt-overview").textContent = String(acts.length);
$("#cnt-compute").textContent = String(runningN);
$("#cnt-map").textContent = String(research.length + tools.length + refs.length);

/* actions */
$("#action-count").textContent = String(acts.length);
$("#action-tally").innerHTML = acts.length ? [errN ? badge(`阻塞 ${errN}`, "err") : "", acts.length - errN ? badge(`待定 ${acts.length - errN}`, "warn") : ""].join(" ") : badge("清空", "ok");
$("#card-actions").classList.add(errN ? "accent-err" : acts.length ? "accent-warn" : "accent-ok");
$("#action-list").innerHTML = acts.length ? acts.map((a, i) => {
  const lvl = a.level === "err" ? "err" : "warn";
  return `<li class="action t-${lvl}">
    <span class="a-idx">${String(i + 1).padStart(2, "0")}</span>
    ${badge(lvl === "err" ? "阻塞" : "待定", lvl)}
    <div class="a-text">${esc(a.text)}</div>
    ${a.link_rel ? `<div class="a-go">${link(a.link_rel, (a.link_label || "查看") + " →", "primary")}</div>` : ""}
  </li>`;
}).join("") : `<li>${empty("今天没有待拍板事项", "门禁、北极星复核与 DDL 提醒会自动汇总到这里")}</li>`;

/* research projects */
let pFilter = "all", pQuery = "";
const pOpen = new Set();
$("#research-count").textContent = String(research.length);
function renderResearch() {
  const list = research.filter(p => {
    if (pFilter === "active" && p.status && p.status !== "active") return false;
    if (pFilter === "alert" && !(p.err_count > 0 || p.has_alert)) return false;
    if (pFilter === "ddl" && !p.deadline) return false;
    return matchQ(`${p.name} ${p.description || ""} ${p.progress || ""} ${p.mode || ""} ${p.status || ""} ${p.deadline || ""}`, pQuery);
  });
  $("#proj-shown").textContent = `显示 ${list.length} / ${research.length}`;
  $("#research-tbody").innerHTML = list.length ? list.map(p => {
    const key = p.name;
    const open = pOpen.has(key);
    const pdfs = (p.pdfs || []).map(x => link(x.rel, x.label, "primary")).join("") || '<span class="faint">—</span>';
    const docs = [
      p.overview_rel ? link(p.overview_rel, p.library || "总览") : "",
      p.panel_rel ? link(p.panel_rel, "进展面板") : "",
      p.tree_rel ? link(p.tree_rel, "命题树") : "",
    ].filter(Boolean).join("") || '<span class="faint">—</span>';
    const stTone = p.err_count > 0 ? "err" : p.has_alert ? "warn" : (p.status && p.status !== "active" ? "mute" : "info");
    const gate = p.err_count > 0 ? badge(`门禁 ${p.err_count}`, "err") : (p.has_alert ? badge("有待办", "warn") : "");
    return `<tr class="row xp ${open ? "open" : ""}" data-key="${esc(key)}">
      <td><span class="chev">›</span><b>${hl(p.name, pQuery)}</b>${p.description ? `<div class="desc" style="margin-left:16px">${hl(p.description, pQuery)}</div>` : ""}</td>
      <td><div class="btns">${badge(p.mode || "research", stTone)}${p.status && p.status !== "active" ? stBadge(p.status) : ""}</div>${p.deadline ? `<div style="margin-top:5px">${dueBadge(p.deadline, "DDL ")}</div>` : ""}</td>
      <td>${gate ? `<div style="margin-bottom:4px">${gate}</div>` : ""}<span class="mono" style="color:var(--text-2)">${hl(p.progress || "—", pQuery)}</span></td>
      <td><div class="btns">${pdfs}</div></td>
      <td><div class="btns">${docs}</div></td>
    </tr>
    <tr class="detail ${open ? "" : "hide"}"><td colspan="5"><div class="detail-in"><dl class="kv">
      <dt>本地路径</dt><dd class="mono">${p.root ? (p.root_uri ? `<a href="${esc(p.root_uri)}">${esc(p.root)}</a>` : esc(p.root)) : "—"}</dd>
      <dt>知识库条目</dt><dd>${esc(p.kb_count != null ? p.kb_count : 0)}</dd>
      <dt>文档库</dt><dd>${esc(p.library || "—")}</dd>
      <dt>截止日期</dt><dd class="mono">${esc(p.deadline || "—")}</dd>
      <dt>研究模式</dt><dd>${esc(p.mode || "—")} · ${esc(zh(p.status || "active"))}</dd>
    </dl></div></td></tr>`;
  }).join("") : `<tr><td colspan="5">${empty("没有匹配的在研项目", "调整关键词或切换筛选")}</td></tr>`;
}
$("#research-tbody").addEventListener("click", ev => {
  if (ev.target.closest("a")) return;
  const tr = ev.target.closest("tr.xp");
  if (!tr) return;
  const k = tr.dataset.key;
  if (pOpen.has(k)) pOpen.delete(k); else pOpen.add(k);
  tr.classList.toggle("open");
  if (tr.nextElementSibling) tr.nextElementSibling.classList.toggle("hide");
});
$("#proj-search").addEventListener("input", e => { pQuery = e.target.value; renderResearch(); });
bindSeg($("#proj-seg"), v => { pFilter = v; renderResearch(); });
renderResearch();

/* tools */
if (tools.length) {
  $("#card-tools").classList.remove("hide");
  $("#tool-count").textContent = String(tools.length);
  $("#tool-tiles").innerHTML = tools.map(t => `<div class="tile">
    <div class="tile-h"><b>${esc(t.name)}</b><span class="grow"></span>${badge(t.mode || "tool", "violet")}${t.status && t.status !== "active" ? stBadge(t.status) : ""}</div>
    <div class="desc clamp" style="margin:0">${esc(t.description || "科研基础设施")}</div>
    ${t.progress ? `<div class="mono clamp" style="color:var(--text-2)">${esc(t.progress)}</div>` : ""}
    <div class="tile-f"><span>知识条目 ${esc(t.kb_count != null ? t.kb_count : 0)}</span><span class="grow"></span>${t.root_uri ? `<a class="btn" href="${esc(t.root_uri)}">打开目录</a>` : ""}</div>
  </div>`).join("");
}

/* references */
if (refs.length) {
  $("#card-refs").classList.remove("hide");
  $("#ref-count").textContent = String(refs.length);
  $("#ref-tbody").innerHTML = refs.map(r => `<tr class="row">
    <td><b>${esc(r.name)}</b></td>
    <td class="muted">${esc(r.description || "外部参考资料")}</td>
    <td>${stBadge(r.status || "reference", "mute")}</td>
    <td class="num">${esc(r.kb_count != null ? r.kb_count : 0)}</td>
    <td>${r.overview_rel ? link(r.overview_rel, r.library || "查看笔记") : '<span class="faint">—</span>'}</td>
  </tr>`).join("");
}

/* compute: local GPU */
$("#gpu-device").textContent = lg.device || "";
$("#gpu-lock").innerHTML = lg.job ? badge("独占锁 · 已持有", "violet", "本机 GPU 由一个任务独占，避免并发爆显存") : (lg.known ? badge("锁空闲 · 可提交", "ok") : badge("未登记", "mute"));
if (!lg.known) {
  $("#gpu-body").innerHTML = empty("尚无本机 GPU 快照", "本机任务经包装脚本运行后会自动写入状态");
} else {
  const gauge = (label, val, unit, pct, tone, foot) => `<div class="gauge">
    <div class="g-label">${esc(label)}</div>
    <div class="g-val">${esc(val)}${unit ? `<small>${esc(unit)}</small>` : ""}</div>
    ${meter(pct, tone, "thick")}
    ${foot ? `<div class="desc" style="margin-top:5px">${esc(foot)}</div>` : ""}
  </div>`;
  const memFoot = lg.memTotal ? `总量 ${fmt(lg.memTotal / 1024, 1)} GiB` : "";
  const memVal = lg.memUsed != null ? fmt(lg.memUsed / 1024, 1) : "—";
  const last = G.name ? `${esc(G.name)} ${stBadge(G.status || "")}${G.duration_s != null ? ` <span class="faint mono">${esc(fmt(G.duration_s, 0))}s</span>` : ""}` : "—";
  $("#gpu-body").innerHTML = `<div class="gauges">
      ${gauge("利用率", lg.util != null ? fmt(lg.util) : "—", lg.util != null ? "%" : "", lg.util || 0, utilTone(lg.util), lg.util != null && lg.util >= 90 ? "高负载" : "")}
      ${gauge("显存", memVal, lg.memUsed != null ? "GiB" : "", lg.memPct || 0, lg.memPct == null ? "mute" : lg.memPct >= 90 ? "err" : lg.memPct >= 75 ? "warn" : "info", memFoot)}
      ${gauge("温度", lg.temp != null ? fmt(lg.temp) : "—", lg.temp != null ? "°C" : "", lg.temp != null ? lg.temp : 0, tempTone(lg.temp), "")}
    </div>
    <dl class="kv">
      <dt>在跑任务</dt><dd>${lg.job ? `<b>${esc(lg.job)}</b> ${badge("运行中", "info")}` : '<span class="muted">无</span>'}</dd>
      <dt>本机排队</dt><dd>${lg.queued ? badge(`${lg.queued} 个等待`, "warn") : '<span class="muted">0</span>'}</dd>
      <dt>设备状态</dt><dd>${lg.status ? stBadge(lg.status) : "—"}</dd>
      <dt>最近任务</dt><dd>${last}</dd>
      ${G.summary ? `<dt>摘要</dt><dd class="muted">${esc(G.summary)}</dd>` : ""}
      ${G.gpu && G.gpu !== lg.device ? `<dt>硬件快照</dt><dd class="mono">${esc(G.gpu)}</dd>` : ""}
      <dt>更新</dt><dd class="mono muted">${esc(G.updated || C.updated || "—")}</dd>
    </dl>`;
}

/* compute: Colab pool */
const cap = num(C.cap) || 5;
$("#colab-updated").textContent = C.updated ? `更新 ${C.updated}` : "尚无实时快照";
if (!accounts.length && C.total_cu == null) {
  $("#colab-body").innerHTML = empty("暂无 Colab 账号快照", "运行 <code>colab_hub.py status</code> 刷新");
} else {
  const totalBal = accounts.reduce((s, a) => s + (num(a.balance) || 0), 0);
  const capAll = cap * Math.max(1, accounts.length);
  $("#colab-body").innerHTML = `<div class="pool-top">
      <div><div class="g-label">剩余算力</div><div class="pool-big">${C.total_cu != null ? fmt(C.total_cu, 1) : esc(C.banner_cu || "—")}<small>${C.total_cu != null ? "CU" : ""}</small></div></div>
      <div class="stat"><div class="s-label">活跃实例</div><div class="s-val">${esc(C.active_vms != null ? C.active_vms : "—")}<span class="faint"> / ${capAll}</span></div></div>
      <div class="stat"><div class="s-label">排队任务</div><div class="s-val">${esc(C.queued || 0)}</div></div>
      ${C.banner_cu && C.total_cu != null ? `<div class="stat"><div class="s-label">概况</div><div class="s-val" style="font-weight:500;font-size:12.5px">${esc(C.banner_cu)}</div></div>` : ""}
    </div>
    <div class="acct head"><span class="a-head">账号</span><span class="a-head">实例槽位</span><span class="a-head num">余额</span><span class="a-head num">消耗</span><span class="a-head num">可用时长</span></div>
    ${accounts.map(a => {
      const used = num(a.vms) || 0;
      const tone = used >= cap ? "err" : used >= cap * 0.8 ? "warn" : "violet";
      const slots = Array.from({length: cap}, (_, i) => `<i class="${i < used ? "on" : ""}"></i>`).join("");
      const share = totalBal > 0 ? (num(a.balance) || 0) / totalBal * 100 : 0;
      return `<div class="acct">
        <div><span class="mono"><b>${esc(a.name)}</b></span> ${badge(a.primary ? "主号" : "备号", a.primary ? "info" : "mute")}</div>
        <div><div class="slots t-${tone}">${slots}</div><div class="desc">${used} / ${cap}</div></div>
        <div class="num"><span class="mono"><b>${a.balance != null ? fmt(a.balance, 2) : "—"}</b></span><div style="margin-top:4px">${meter(share, "violet")}</div></div>
        <div class="num mono">${a.rate != null ? fmt(a.rate, 2) + "/h" : "—"}</div>
        <div class="num mono">${esc(a.hours || "—")}</div>
      </div>`;
    }).join("")}${(C.cooldowns && C.cooldowns.length) ? `<div style="margin-top:12px;padding-top:10px;border-top:1px solid var(--line);display:flex;flex-wrap:wrap;gap:6px;align-items:center"><span class="faint" style="font-size:11.5px">档位熔断冷却：</span>${C.cooldowns.map(cd => badge(`${cd.account}/${cd.gpu} 剩 ${Math.max(1, Math.ceil((num(cd.remaining_sec) || 0) / 60))}m (${cd.reason || "503"})`, "warn")).join("")}</div>` : ""}${(C.unmanaged_vms && C.unmanaged_vms.length) ? `<div style="margin-top:10px;padding-top:10px;border-top:1px solid var(--line);display:flex;flex-wrap:wrap;gap:6px;align-items:center"><span class="faint" style="font-size:11.5px">外部在跑实例：</span>${C.unmanaged_vms.map(v => badge(`${v.session} · ${v.account}/${v.gpu || "GPU"}`, "info")).join("")}</div>` : ""}${(C.orphans && C.orphans.length) ? `<div style="margin-top:10px;padding-top:10px;border-top:1px solid var(--line);display:flex;flex-wrap:wrap;gap:6px;align-items:center"><span class="faint" style="font-size:11.5px">孤儿计费告警：</span>${C.orphans.map(o => badge(`${o.endpoint || "?"} · ${o.account || "?"}/${String(o.hardware || "").toUpperCase()}`, "bad")).join("")}</div>` : ""}`;
}

/* leases */
$("#lease-count").textContent = String(leases.length);
$("#lease-tbody").innerHTML = leases.length ? leases.map(l => `<tr class="row">
  <td class="mono">${esc(l.session)}</td>
  <td class="mono">${esc(l.account)}</td>
  <td>${badge(l.gpu || "GPU", "violet")}</td>
  <td>${l.label ? badge(l.label, toneOf(l.label) === "mute" ? "info" : toneOf(l.label)) : "—"}</td>
  <td class="num mono">${esc(l.active_jobs != null ? l.active_jobs : 0)}</td>
</tr>`).join("") : `<tr><td colspan="5">${empty("当前无高卡热持有租约")}</td></tr>`;

/* unified job queue */
let jSrc = "all", jSt = "all", jQuery = "";
$("#job-count").textContent = String(jobs.length);
function renderJobs() {
  const list = jobs.filter(j => {
    if (jSrc === "local" && !j._local) return false;
    if (jSrc === "colab" && j._local) return false;
    if (jSt !== "all" && j._cat !== jSt) return false;
    return matchQ(`${j.id} ${j.project} ${j.name} ${j.gpu} ${j.account} ${j.status} ${j.note || ""}`, jQuery);
  });
  $("#job-shown").textContent = `显示 ${list.length} / ${jobs.length} · 运行 ${runningN} · 排队 ${queuedN}`;
  $("#job-tbody").innerHTML = list.length ? list.map(j => `<tr class="row">
    <td class="id">${hl(j.id, jQuery)}</td>
    <td>${j._local ? badge("LOCAL", "violet") : badge("Colab", "info")}</td>
    <td><b>${hl(j.project || "—", jQuery)}</b> <span class="faint">/</span> ${hl(j.name || "", jQuery)}</td>
    <td>${badge(zh(j.status), CAT_TONE[j._cat], j.status)}</td>
    <td class="mono">${hl(j.gpu || "—", jQuery)}</td>
    <td class="mono">${hl(j.account || "—", jQuery)}</td>
    <td class="muted" style="max-width:340px">${hl(j.note || "", jQuery)}</td>
  </tr>`).join("") : `<tr><td colspan="7">${empty("暂无匹配任务")}</td></tr>`;
}
$("#job-search").addEventListener("input", e => { jQuery = e.target.value; renderJobs(); });
bindSeg($("#job-src"), v => { jSrc = v; renderJobs(); });
bindSeg($("#job-st"), v => { jSt = v; renderJobs(); });
renderJobs();

/* map: quick links */
const ql = (D.quick_links || []).map(x => link(x.rel, x.label + " →", "lg")).join("");
$("#quick-links").innerHTML = ql || '<span class="muted">暂无快捷入口</span>';

/* map: project table */
const GROUP_TONE = {"在研项目": "info", "工具底座": "violet", "外部参考": "mute"};
const allProjects = [
  ...research.map(p => Object.assign({}, p, {group: "在研项目"})),
  ...tools.map(p => Object.assign({}, p, {group: "工具底座"})),
  ...refs.map(p => Object.assign({}, p, {group: "外部参考"})),
];
const kbMax = Math.max(1, ...allProjects.map(p => num(p.kb_count) || 0));
let mGroup = "all", mQuery = "";
$("#map-count").textContent = String(allProjects.length);
function renderMap() {
  const list = allProjects.filter(p => (mGroup === "all" || p.group === mGroup) &&
    matchQ(`${p.name} ${p.group} ${p.status || ""} ${p.root || ""} ${p.library || ""} ${p.description || ""}`, mQuery));
  $("#map-shown").textContent = `显示 ${list.length} / ${allProjects.length}`;
  $("#map-tbody").innerHTML = list.length ? list.map(p => {
    const kb = num(p.kb_count) || 0;
    return `<tr class="row">
      <td><b>${hl(p.name, mQuery)}</b>${p.description ? `<div class="desc">${hl(p.description, mQuery)}</div>` : ""}</td>
      <td>${badge(p.group, GROUP_TONE[p.group])}</td>
      <td>${stBadge(p.status || "active")}</td>
      <td><div style="display:flex;align-items:center;gap:8px"><span class="mono" style="min-width:26px;text-align:right">${kb}</span><div style="flex:1">${meter(kb / kbMax * 100, "ok")}</div></div></td>
      <td class="mono">${p.root ? (p.root_uri ? `<a href="${esc(p.root_uri)}">${hl(p.root, mQuery)}</a>` : hl(p.root, mQuery)) : '<span class="faint">—</span>'}</td>
      <td>${p.overview_rel ? link(p.overview_rel, p.library || "打开") : '<span class="faint">—</span>'}</td>
    </tr>`;
  }).join("") : `<tr><td colspan="6">${empty("没有匹配的项目")}</td></tr>`;
}
$("#map-search").addEventListener("input", e => { mQuery = e.target.value; renderMap(); });
bindSeg($("#map-seg"), v => { mGroup = v; renderMap(); });
renderMap();

/* map: RSI retro */
const rsi = D.rsi_retro || [];
const metricText = v => {
  if (v == null || v === "") return "—";
  if (Array.isArray(v)) return v.map(metricText).join(" · ");
  if (typeof v === "object") return Object.entries(v).map(([k, x]) => `${k} ${typeof x === "object" && x !== null ? JSON.stringify(x) : x}`).join(" · ");
  return String(v);
};
const ratioOf = v => {
  if (v == null) return null;
  if (typeof v === "number") return v >= 0 && v <= 1 ? v * 100 : null;
  if (typeof v === "string") {
    let m = v.match(/(\d+(?:\.\d+)?)\s*%/);
    if (m) return Number(m[1]);
    m = v.match(/(\d+)\s*\/\s*(\d+)/);
    if (m && Number(m[2]) > 0) return Number(m[1]) / Number(m[2]) * 100;
    return null;
  }
  if (typeof v === "object") {
    for (const [k, x] of Object.entries(v)) if (/rate|pct|ratio/i.test(k) && num(x) != null) return num(x) <= 1 ? num(x) * 100 : num(x);
    const a = num(pick(v.accepted, v.passed, v.ok, v.success)), t = num(pick(v.total, v.n, v.count));
    if (a != null && t) return a / t * 100;
  }
  return null;
};
const rsiWarn = rsi.filter(r => String(r.status).toUpperCase() !== "OK").length;
$("#rsi-count").textContent = String(rsi.length);
$("#rsi-tally").innerHTML = rsi.length ? [rsi.length - rsiWarn ? badge(`OK ${rsi.length - rsiWarn}`, "ok") : "", rsiWarn ? badge(`WARN ${rsiWarn}`, "warn") : ""].join(" ") : "";
$("#rsi-body").innerHTML = rsi.length ? `<div class="rsi-grid">${rsi.map(r => {
  const ok = String(r.status).toUpperCase() === "OK";
  const metric = (label, v, tone) => {
    const pct = ratioOf(v);
    return `<div><div class="g-label">${esc(label)}</div><div class="s-val">${esc(metricText(v))}</div>${pct != null ? meter(pct, pct >= 80 ? "ok" : pct >= 50 ? "warn" : "err") : ""}</div>`;
  };
  const props = (r.proposals || []).slice(0, 3);
  return `<div class="rsi ${ok ? "ok" : "warn"}">
    <div class="rsi-h"><b>${esc(r.project)}</b><span class="grow"></span>${badge(ok ? "OK" : (r.status || "WARN"), ok ? "ok" : "warn")}</div>
    <div class="rsi-m">${metric("Worker 验收", r.workers)}${metric("实验统计", r.experiments)}${metric("胶水脚本", r.glue)}</div>
    ${props.length ? `<ol class="rsi-p">${props.map(x => `<li>${esc(x)}</li>`).join("")}</ol>` : `<div class="desc" style="padding:10px 13px">暂无演进提案</div>`}
  </div>`;
}).join("")}</div>` : empty("暂无 RSI 体检记录", "运行体检脚本后在此汇总 worker 验收率、实验统计与胶水脚本体量");

/* restore last tab */
switchTab(store.get("rds-cc-tab") || "overview");
"""


def render_command_center_html(snapshot: dict) -> str:
    """Render the unified multi-tab HTML research command center."""
    title = str(snapshot.get("title") or "科研指挥台")
    body = _topbar(title) + _CC_BODY
    return _page(title, body, "rds-data", snapshot, _CC_JS)


# ---------------------------------------------------------------------------------------------
# Knowledge browser
# ---------------------------------------------------------------------------------------------

_KB_BODY = (
    """
<section class="kpis" id="kb-kpis"></section>
<div class="card">
  <div class="toolbar">
    """ + _search("kb-search", "搜索编号、结论、适用范围、标签、证据…") + """
    <select id="kb-proj"><option value="">全部来源</option></select>
    <div class="seg" id="kb-scope">
      <button type="button" data-v="all" class="on">全部</button>
      <button type="button" data-v="own">本人项目</button>
      <button type="button" data-v="external">外部参考</button>
    </div>
    <label class="check"><input type="checkbox" id="kb-inactive"/> 显示已取代 / 撤回</label>
    <span class="count-note" id="kb-shown"></span>
  </div>
  <div class="tw"><table>
    <thead><tr><th style="width:92px">编号</th><th style="width:96px">类型</th><th style="width:150px">来源</th><th>结论（点击打开详情）</th><th style="width:100px">日期</th></tr></thead>
    <tbody id="kb-tbody"></tbody>
  </table></div>
</div>
<div class="scrim" id="kb-scrim"></div>
<aside class="drawer" id="kb-drawer" aria-hidden="true">
  <div class="drawer-h" id="kb-dh"></div>
  <div class="drawer-b" id="kb-db"></div>
</aside>
"""
)

_KB_JS = r"""
const entries = D.entries || [];
const roles = D.project_roles || {};
const isExternal = e => e.role === "reference" || e.role === "external";
$("#meta").innerHTML = [`<span>更新 <span class="mono">${esc(D.today || "—")}</span></span>`, `<span>共 ${entries.length} 条登记</span>`].join('<span class="sep"></span>');
const back = $("#back-dash");
if (D.dashboard_rel) { back.href = obsUrl(D.dashboard_rel); back.classList.remove("hide"); }

const KINDS = [
  ["", "全部有效", "info"],
  ["primitive", "保留的原语", "ok"],
  ["dead_end", "排除的做法（禁区）", "err"],
  ["asset", "跨项目资产", "info"],
  ["practice", "外部实践", "violet"],
];
const KIND_TONE = {primitive: "ok", dead_end: "err", asset: "info", practice: "violet"};
const activeEntries = entries.filter(e => e.status === "active");
let kindFilter = "", projFilter = "", scope = "all", query = "", showInactive = false, current = "";

function renderKpis() {
  $("#kb-kpis").innerHTML = KINDS.map(([k, label, tone]) => {
    const n = k ? activeEntries.filter(e => e.kind === k).length : activeEntries.length;
    const sub = k ? (kindFilter === k ? "再次点击取消筛选" : "点击仅看此类") : `另有 ${entries.length - activeEntries.length} 条历史归档`;
    return `<div class="kpi click t-${tone} ${kindFilter === k ? "on" : ""}" data-kind="${esc(k)}">
      <div class="k-label"><span class="dotx"></span>${esc(label)}</div>
      <div class="k-val">${n}</div><div class="k-sub">${esc(sub)}</div></div>`;
  }).join("");
}
$("#kb-kpis").addEventListener("click", ev => {
  const el = ev.target.closest(".kpi");
  if (!el) return;
  const k = el.dataset.kind;
  kindFilter = kindFilter === k ? "" : k;
  renderKpis(); renderTable();
});

const sel = $("#kb-proj");
const projs = D.projects || [];
const own = projs.filter(p => !/^(reference|external)$/.test(roles[p] || "")), ext = projs.filter(p => /^(reference|external)$/.test(roles[p] || ""));
const addGroup = (label, list) => {
  if (!list.length) return;
  const g = document.createElement("optgroup"); g.label = label;
  list.forEach(p => { const o = document.createElement("option"); o.value = p; o.textContent = p; g.appendChild(o); });
  sel.appendChild(g);
};
addGroup("本人项目", own); addGroup("外部参考", ext);

const keyOf = e => `${e.project}::${e.id}`;
function filtered() {
  return entries.filter(e => {
    if (!showInactive && e.status !== "active") return false;
    if (kindFilter && e.kind !== kindFilter) return false;
    if (projFilter && e.project !== projFilter) return false;
    if (scope === "own" && isExternal(e)) return false;
    if (scope === "external" && !isExternal(e)) return false;
    return matchQ(`${e.id} ${e.project} ${e.kind_label} ${e.statement} ${e.scope} ${(e.tags || []).join(" ")} ${(e.evidence || []).map(x => x.label).join(" ")}`, query);
  }).sort((a, b) => (b.date || "").localeCompare(a.date || "") || String(b.id).localeCompare(String(a.id)));
}
function renderTable() {
  const list = filtered();
  $("#kb-shown").textContent = `显示 ${list.length} / ${entries.length} 条`;
  $("#kb-tbody").innerHTML = list.length ? list.map(e => {
    const k = keyOf(e);
    const ext = isExternal(e) ? ` ${badge("外部", "mute")}` : "";
    const st = e.status !== "active" ? ` ${stBadge(e.status, "mute")}` : "";
    return `<tr class="row xp ${e.status !== "active" ? "dim" : ""} ${current === k ? "sel" : ""}" data-key="${esc(k)}">
      <td class="id">${hl(e.id, query)}</td>
      <td>${badge(e.kind_label, KIND_TONE[e.kind] || "mute")}</td>
      <td>${hl(e.project, query)}${ext}</td>
      <td><div style="color:var(--text)">${hl(e.statement, query)}${st}</div>${e.scope ? `<div class="desc">适用范围：${hl(e.scope, query)}</div>` : ""}</td>
      <td class="mono muted">${esc(e.date || "")}</td>
    </tr>`;
  }).join("") : `<tr><td colspan="5">${empty("没有符合条件的条目", "放宽关键词，或勾选显示已取代 / 撤回条目")}</td></tr>`;
}

const drawer = $("#kb-drawer"), scrim = $("#kb-scrim");
function openDrawer(e) {
  current = keyOf(e);
  const reg = e.registry || "<registry>";
  const cmd = `python knowledge.py search ${reg} -q "${e.id}"${e.status !== "active" ? " --all" : ""}`;
  const ev = (e.evidence || []).map(x => x.href ? `<a class="btn" href="${esc(x.href)}">${esc(x.label)} ↗</a>` : `<span class="chip mono">${esc(x.label)}</span>`).join("");
  $("#kb-dh").innerHTML = `<span class="id" style="font-size:13px">${esc(e.id)}</span>${badge(e.kind_label, KIND_TONE[e.kind] || "mute")}${stBadge(e.status, e.status === "active" ? "ok" : "mute")}
    <span class="grow"></span><button class="icon-btn" type="button" id="kb-close" aria-label="关闭" title="关闭 (Esc)">✕</button>`;
  $("#kb-db").innerHTML = `
    <div class="field"><div class="f-label">结论</div><div class="statement">${esc(e.statement)}</div></div>
    <div class="field"><div class="f-label">适用范围</div><div class="f-val">${esc(e.scope || "—")}</div></div>
    <div class="field"><dl class="kv">
      <dt>来源</dt><dd>${esc(e.project)} ${isExternal(e) ? badge("外部参考", "mute") : ""}</dd>
      <dt>登记日期</dt><dd class="mono">${esc(e.date || "—")}</dd>
      <dt>登记文件</dt><dd class="mono">${esc(e.registry || "—")}</dd>
      ${e.superseded_by ? `<dt>已被取代</dt><dd>${esc(e.superseded_by)}</dd>` : ""}
    </dl></div>
    ${(e.tags || []).length ? `<div class="field"><div class="f-label">标签</div><div>${e.tags.map(t => `<span class="chip">#${esc(t)}</span>`).join("")}</div></div>` : ""}
    <div class="field"><div class="f-label">证据链</div><div class="btns">${ev || '<span class="muted">未登记证据</span>'}</div></div>
    <div class="field"><div class="f-label">原子笔记</div>${e.note_rel ? link(e.note_rel, "打开原子 MD 笔记 →", "primary lg") : '<span class="muted">无</span>'}</div>
    <div class="field"><div class="f-label">命令行检索</div><div class="codebox"><code>${esc(cmd)}</code><button class="btn" type="button" id="kb-copy">复制</button></div></div>
    <div class="field"><button class="btn" type="button" id="kb-copy-id">复制编号</button></div>`;
  $("#kb-close").addEventListener("click", closeDrawer);
  $("#kb-copy").addEventListener("click", () => copyText(cmd));
  $("#kb-copy-id").addEventListener("click", () => copyText(String(e.id)));
  drawer.classList.add("on"); scrim.classList.add("on"); drawer.setAttribute("aria-hidden", "false");
  $$("#kb-tbody tr.xp").forEach(tr => tr.classList.toggle("sel", tr.dataset.key === current));
}
function closeDrawer() {
  current = "";
  drawer.classList.remove("on"); scrim.classList.remove("on"); drawer.setAttribute("aria-hidden", "true");
  $$("#kb-tbody tr.sel").forEach(tr => tr.classList.remove("sel"));
}
scrim.addEventListener("click", closeDrawer);
document.addEventListener("keydown", ev => { if (ev.key === "Escape") closeDrawer(); });
$("#kb-tbody").addEventListener("click", ev => {
  if (ev.target.closest("a")) return;
  const tr = ev.target.closest("tr.xp");
  if (!tr) return;
  const e = entries.find(x => keyOf(x) === tr.dataset.key);
  if (e) openDrawer(e);
});
$("#kb-search").addEventListener("input", e => { query = e.target.value; renderTable(); });
sel.addEventListener("change", e => { projFilter = e.target.value; renderTable(); });
bindSeg($("#kb-scope"), v => { scope = v; renderTable(); });
$("#kb-inactive").addEventListener("change", e => { showInactive = e.target.checked; renderTable(); });
renderKpis();
renderTable();
"""


def render_knowledge_html(
    entries: list[dict],
    projects: dict,
    *,
    vault_name: str = "",
    today: str = "",
    dashboard_rel: str = "00-科研指挥台.html",
) -> str:
    """Render an interactive single-file HTML browser for the knowledge registries."""
    kind_meta = {
        "primitive": ("原语", "b-ok"),
        "dead_end": ("禁区", "b-err"),
        "asset": ("跨项目资产", "b-info"),
        "practice": ("外部实践", "b-purple"),
    }
    rows = []
    proj_set = set()
    roles: dict[str, str] = {}
    for e in entries:
        proj = str(e.get("_project") or "未注明")
        proj_set.add(proj)
        pinfo = projects.get(proj, {}) if isinstance(projects.get(proj), dict) else {}
        role = str(pinfo.get("role") or ("research" if proj in projects else "external"))
        roles[proj] = role
        rows.append({
            "id": e["id"],
            "project": proj,
            "role": role,
            "kind": e["kind"],
            "kind_label": kind_meta.get(e["kind"], (e["kind"], "b-muted"))[0],
            "kind_cls": kind_meta.get(e["kind"], (e["kind"], "b-muted"))[1],
            "status": e["status"],
            "date": e.get("date", ""),
            "statement": e.get("statement", ""),
            "scope": e.get("scope", ""),
            "tags": e.get("tags", []),
            "superseded_by": e.get("superseded_by", ""),
            "note_rel": e.get("_note_rel", ""),
            "evidence": e.get("_evidence_links", []),
            "registry": Path(str(e.get("_registry", ""))).name,
        })
    payload = {
        "vault_name": vault_name,
        "today": today,
        "dashboard_rel": dashboard_rel,
        "projects": sorted(proj_set),
        "project_roles": roles,
        "entries": rows,
    }
    body = _topbar("跨项目知识库浏览器", back_id="back-dash") + _KB_BODY
    return _page("知识库浏览器", body, "kb-data", payload, _KB_JS)


# ---------------------------------------------------------------------------------------------
# Program / proposition tree
# ---------------------------------------------------------------------------------------------

_PG_BODY = (
    """
<section class="banner">
  <div>
    <div class="eyebrow"><span>北极星</span><span class="id" id="ns-id"></span><span id="ns-due"></span></div>
    <div class="ns-stmt" id="ns-stmt"></div>
  </div>
  <div>
    <div class="eyebrow"><span>当前焦点</span><span id="focus-since" class="mono"></span></div>
    <div id="focus-chips" class="btns" style="margin-bottom:6px"></div>
    <div class="desc" id="focus-note" style="margin:0"></div>
  </div>
</section>
<section class="kpis" id="pg-kpis"></section>
<div class="card">
  <div class="card-h"><h2>研究命题树</h2><span class="count" id="tree-count">0</span><span class="grow"></span><div class="legend" id="legend"></div></div>
  <div class="toolbar">
    <div class="seg" id="tree-mode">
      <button type="button" data-v="focus" class="on">仅看焦点</button>
      <button type="button" data-v="all">全部命题</button>
      <button type="button" data-v="tractable">可解或可切论文</button>
    </div>
    """ + _search("tree-search", "筛选命题编号、陈述、路线、主张…") + """
    <button class="btn" type="button" id="tree-expand">全部展开</button>
    <button class="btn" type="button" id="tree-collapse">全部收起</button>
    <span class="count-note" id="tree-shown"></span>
  </div>
  <div class="tree" id="tree"></div>
</div>
<div class="card" id="card-agenda">
  <div class="card-h"><h2>议程</h2><span class="sub">焦点项高亮</span></div>
  <div class="agenda" id="agenda"></div>
  <div class="card-b hide" id="parked-wrap" style="border-top:1px solid var(--line)"><div class="sub-h">暂缓</div><div class="btns" id="parked"></div></div>
</div>
<div class="grid2">
  <div class="card">
    <div class="card-h"><h2>论文证据缺口</h2><span class="count" id="paper-count">0</span></div>
    <div id="papers"></div>
  </div>
  <div class="card">
    <div class="card-h"><h2>知识库回流雷达</h2></div>
    <div class="radar" id="radar-counts"></div>
    <div id="radar-items"></div>
  </div>
</div>
<div class="card">
  <div class="card-h"><h2>路线</h2><span class="count" id="route-count">0</span></div>
  <div class="tw"><table>
    <thead><tr><th>路线</th><th>状态</th><th>目标命题</th><th>证伪条件</th><th>预算</th><th>卡片</th></tr></thead>
    <tbody id="route-tbody"></tbody>
  </table></div>
</div>
"""
)

_PG_JS = r"""
const NS = D.north_star || {}, FOCUS = D.focus || {};
const props = D.propositions || [], routes = D.routes || [], papers = D.papers || [];
$("#page-title").textContent = `${D.program || "研究计划"} · 命题树`;
$("#meta").innerHTML = [`<span>更新 <span class="mono">${esc(D.today || "—")}</span></span>`, `<span>${props.length} 个命题 · ${routes.length} 条路线 · ${papers.length} 篇论文</span>`].join('<span class="sep"></span>');
const back = $("#back-dash");
if (D.dashboard_rel) { back.href = obsUrl(D.dashboard_rel); back.classList.remove("hide"); }

/* banner */
$("#ns-id").textContent = NS.id || "";
$("#ns-due").innerHTML = NS.review_due ? dueBadge(NS.review_due, "复核 ") : "";
$("#ns-stmt").textContent = NS.statement || "尚未登记北极星";
$("#focus-since").textContent = FOCUS.since ? `自 ${FOCUS.since}` : "";
const focusIds = new Set([...(FOCUS.active || []), ...props.filter(p => p.in_focus).map(p => p.id)]);
$("#focus-chips").innerHTML = (FOCUS.active || []).map(x => `<span class="chip mono" style="color:var(--accent)">${esc(x)}</span>`).join("") || '<span class="muted">未设焦点</span>';
$("#focus-note").textContent = FOCUS.note || "";

/* status legend + KPIs */
const ORDER = ["open", "partial", "supported", "refuted", "retired"];
const PTONE = {open: "warn", partial: "info", supported: "ok", refuted: "err", retired: "mute"};
const ptone = s => PTONE[s] || toneOf(s);
const counts = {};
props.forEach(p => { counts[p.status] = (counts[p.status] || 0) + 1; });
$("#legend").innerHTML = ORDER.filter(s => counts[s]).concat(Object.keys(counts).filter(s => !ORDER.includes(s)))
  .map(s => `<span class="t-${ptone(s)}"><i></i>${esc(zh(s))} ${counts[s]}</span>`).join("");
const tractN = props.filter(p => p.tractable).length;
const allClaims = props.flatMap(p => p.claims || []);
const supClaims = allClaims.filter(c => c.status === "supported").length;
const gapN = papers.reduce((s, p) => s + (p.missing_claims || []).length, 0);
$("#pg-kpis").innerHTML = [
  {label: "命题", val: props.length, sub: `焦点 ${focusIds.size} · 可解 ${tractN}`, tone: "info"},
  {label: "已成立", val: counts.supported || 0, sub: `部分 ${counts.partial || 0} · 未做 ${counts.open || 0}`, tone: "ok"},
  {label: "主张", val: `${supClaims}/${allClaims.length}`, sub: "已成立 / 全部关联主张", tone: "ok"},
  {label: "论文证据缺口", val: gapN, sub: `${papers.length} 篇在册论文`, tone: gapN ? "warn" : "ok"},
  {label: "路线", val: routes.length, sub: `活跃 ${routes.filter(r => /active|run|open/i.test(r.status || "")).length}`, tone: "violet"},
].map(k => `<div class="kpi t-${k.tone}"><div class="k-label"><span class="dotx"></span>${esc(k.label)}</div><div class="k-val">${esc(k.val)}</div><div class="k-sub">${esc(k.sub)}</div></div>`).join("");

/* tree structure */
const byId = new Map(props.map(p => [p.id, p]));
const routeById = new Map(routes.map(r => [r.id, r]));
const kids = new Map(), roots = [];
props.forEach(p => {
  const par = p.parent && p.parent !== p.id && byId.has(p.parent) ? p.parent : null;
  if (par) { if (!kids.has(par)) kids.set(par, []); kids.get(par).push(p); } else roots.push(p);
});
let mode = focusIds.size ? "focus" : "all", query = "";
if (mode === "all") $$("#tree-mode button").forEach(b => b.classList.toggle("on", b.dataset.v === "all"));
const collapsed = new Set(), detailOn = new Set();
const selfMatch = p => {
  if (mode === "focus" && !focusIds.has(p.id)) return false;
  if (mode === "tractable" && !(p.tractable || p.status === "supported")) return false;
  return matchQ(`${p.id} ${p.statement} ${p.route || ""} ${p.status} ${(p.claims || []).map(c => c.id + " " + c.statement).join(" ")}`, query);
};
let shown = 0;
function renderNode(p, seen) {
  if (seen.has(p.id)) return "";
  seen.add(p.id);
  const ch = kids.get(p.id) || [];
  const childHtml = ch.map(c => renderNode(c, seen)).join("");
  const self = selfMatch(p);
  if (!self && !childHtml) return "";
  if (self) shown += 1;
  const r = p.route ? routeById.get(p.route) : null;
  const claims = p.claims || [];
  const supported = claims.filter(c => c.status === "supported").length;
  const cls = ["node", focusIds.has(p.id) ? "focus" : "", self ? "" : "ghost", collapsed.has(p.id) ? "collapsed" : "", detailOn.has(p.id) ? "detail-on" : ""].join(" ");
  const routeHtml = r ? `<div class="sub-h">路线 ${esc(r.id)}</div><dl class="kv">
      <dt>状态</dt><dd>${stBadge(r.status)}</dd>
      <dt>证伪条件</dt><dd>${esc(r.falsifier || "—")}</dd>
      <dt>预算</dt><dd class="mono">${esc(r.budget == null || r.budget === "" ? "—" : (typeof r.budget === "object" ? JSON.stringify(r.budget) : r.budget))}</dd>
      <dt>卡片</dt><dd>${(r.cards || []).map(c => `<span class="chip mono">${esc(c)}</span>`).join("") || "—"}</dd>
    </dl>` : (p.route ? `<div class="sub-h">路线 ${esc(p.route)}</div><div class="muted">路线未登记</div>` : "");
  const claimHtml = claims.length ? `<div class="sub-h">关联主张 ${supported}/${claims.length}</div><ul class="claims">${claims.map(c => `<li>
      <span class="id">${hl(c.id, query)}</span>${stBadge(c.status)}${c.strength ? badge(c.strength, "mute") : ""}<span style="flex:1;min-width:0">${hl(c.statement, query)}</span></li>`).join("")}</ul>` : `<div class="sub-h">关联主张</div><div class="muted">尚无主张</div>`;
  return `<div class="${cls}" data-id="${esc(p.id)}">
    <div class="node-row">
      <span class="twist ${ch.length ? "" : "leaf"}" data-twist="1" title="展开/收起子命题">▾</span>
      <span class="sdot t-${ptone(p.status)}"></span>
      <div class="node-main">
        <div class="node-top"><span class="id">${hl(p.id, query)}</span>${stBadge(p.status, ptone(p.status))}${p.tractable ? badge("可解", "ok") : ""}${focusIds.has(p.id) ? badge("焦点", "info") : ""}${p.route ? `<span class="chip mono">${hl(p.route, query)}</span>` : ""}</div>
        <div class="node-stmt">${hl(p.statement, query)}</div>
      </div>
      <div class="node-meta">${claims.length ? `<span title="已成立 / 关联主张">主张 ${supported}/${claims.length}</span>` : ""}${ch.length ? `<span>· 子命题 ${ch.length}</span>` : ""}</div>
    </div>
    <div class="node-detail">${claimHtml}${routeHtml}</div>
    ${childHtml ? `<div class="children">${childHtml}</div>` : ""}
  </div>`;
}
function renderTree() {
  shown = 0;
  const seen = new Set();
  let out = roots.map(p => renderNode(p, seen)).join("");
  const orphans = props.filter(p => !seen.has(p.id));
  out += orphans.map(p => renderNode(p, seen)).join("");
  $("#tree-count").textContent = String(props.length);
  $("#tree-shown").textContent = `命中 ${shown} / ${props.length}`;
  $("#tree").innerHTML = out || empty(mode === "focus" ? "焦点内没有匹配的命题" : "没有匹配的命题", mode === "focus" ? "切换到「全部命题」查看完整树" : "调整关键词");
}
$("#tree").addEventListener("click", ev => {
  if (ev.target.closest("a")) return;
  const node = ev.target.closest(".node");
  if (!node || !ev.target.closest(".node-row")) return;
  const id = node.dataset.id;
  if (ev.target.closest("[data-twist]")) {
    if (collapsed.has(id)) collapsed.delete(id); else collapsed.add(id);
    node.classList.toggle("collapsed");
  } else {
    if (detailOn.has(id)) detailOn.delete(id); else detailOn.add(id);
    node.classList.toggle("detail-on");
  }
});
bindSeg($("#tree-mode"), v => { mode = v; renderTree(); });
$("#tree-search").addEventListener("input", e => { query = e.target.value; renderTree(); });
$("#tree-expand").addEventListener("click", () => { collapsed.clear(); props.forEach(p => detailOn.add(p.id)); renderTree(); });
$("#tree-collapse").addEventListener("click", () => { detailOn.clear(); props.forEach(p => { if (kids.has(p.id)) collapsed.add(p.id); }); renderTree(); });
renderTree();

/* agenda */
const agenda = D.agenda || [];
$("#agenda").innerHTML = agenda.length ? agenda.map(g => `<div class="ag">
  <div style="display:flex;align-items:center;gap:8px"><b>${esc(g.title || g.key)}</b><span class="count">${(g.items || []).length}</span></div>
  ${g.hint ? `<div class="desc">${esc(g.hint)}</div>` : ""}
  <ul>${(g.items || []).map(it => `<li class="${it.in_focus ? "f" : ""}"><span class="id">${esc(it.id)}</span><span style="flex:1;min-width:0">${esc(it.statement)}</span>${it.in_focus ? badge("焦点", "info") : ""}</li>`).join("") || '<li class="muted">空</li>'}</ul>
</div>`).join("") : empty("暂无议程");
const parked = D.parked || [];
if (parked.length) { $("#parked-wrap").classList.remove("hide"); $("#parked").innerHTML = parked.map(x => `<span class="chip">${esc(x)}</span>`).join(""); }

/* papers */
$("#paper-count").textContent = String(papers.length);
$("#papers").innerHTML = papers.length ? `<div class="tw"><table><thead><tr><th>论文</th><th>负责人</th><th>状态</th><th>未成立主张</th></tr></thead><tbody>${papers.map(p => {
  const miss = p.missing_claims || [];
  return `<tr class="row"><td class="id">${esc(p.id)}</td><td>${esc(p.owner || "未定")}</td><td>${stBadge(p.status)}</td>
    <td>${miss.length ? `<ul class="claims" style="margin:0">${miss.map(c => `<li><span class="id">${esc(c.id)}</span>${stBadge(c.status || "未登记", c.status ? null : "mute")}<span style="flex:1;min-width:0">${esc(c.statement)}</span></li>`).join("")}</ul>` : badge("主贡献主张均已成立", "ok")}</td></tr>`;
}).join("")}</tbody></table></div>` : empty("暂无在册论文");

/* KB radar */
const R = D.kb_radar || {}, RC = R.counts || {};
const RK = [["primitive", "原语", "ok"], ["asset", "跨项目资产", "info"], ["dead_end", "禁区", "err"]];
const rMax = Math.max(1, ...RK.map(([k]) => num(RC[k]) || 0));
$("#radar-counts").innerHTML = RK.map(([k, label, tone]) => `<div class="gauge"><div class="g-label">${label}</div><div class="g-val" style="color:var(--${tone})">${esc(num(RC[k]) || 0)}</div><div style="margin-top:6px">${meter((num(RC[k]) || 0) / rMax * 100, tone)}</div></div>`).join("");
const RTONE = {primitive: "ok", asset: "info", dead_end: "err", practice: "violet"};
const RLABEL = {primitive: "原语", asset: "资产", dead_end: "禁区", practice: "实践"};
const ritems = R.items || [];
$("#radar-items").innerHTML = ritems.length ? `<ul class="claims" style="padding:10px 16px 14px">${ritems.map(it => `<li><span class="chip mono">${esc(it.node || "—")}</span>${badge(RLABEL[it.kind] || it.kind || "—", RTONE[it.kind] || "mute")}<span style="flex:1;min-width:0">${esc(it.text)}</span></li>`).join("")}</ul>` : `<div class="desc" style="padding:6px 16px 14px">命题节点暂未关联知识库条目</div>`;

/* routes */
$("#route-count").textContent = String(routes.length);
$("#route-tbody").innerHTML = routes.length ? routes.map(r => `<tr class="row">
  <td class="id">${esc(r.id)}</td>
  <td>${stBadge(r.status)}</td>
  <td>${(r.targets || []).map(t => `<span class="chip mono" ${focusIds.has(t) ? 'style="color:var(--accent)"' : ""}>${esc(t)}</span>`).join("") || "—"}</td>
  <td style="max-width:380px">${esc(r.falsifier || "—")}</td>
  <td class="mono">${esc(r.budget == null || r.budget === "" ? "—" : (typeof r.budget === "object" ? JSON.stringify(r.budget) : r.budget))}</td>
  <td>${(r.cards || []).map(c => `<span class="chip mono">${esc(c)}</span>`).join("") || "—"}</td>
</tr>`).join("") : `<tr><td colspan="6">${empty("暂无路线")}</td></tr>`;
"""


def render_program_html(payload: dict) -> str:
    """Render an interactive proposition tree for one research program (program_board.py --html)."""
    data = dict(payload or {})
    program = str(data.get("program") or "研究计划")
    body = _topbar(f"{program} · 命题树", back_id="back-dash") + _PG_BODY
    return _page(f"{program} · 研究命题树", body, "pg-data", data, _PG_JS)
