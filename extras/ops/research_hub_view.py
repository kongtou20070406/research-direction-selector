"""Warm-paper editorial HTML/CSS/JS view layer for the unified offline Research Hub (`rds hub`)."""

from __future__ import annotations

import json
import sys

sys.dont_write_bytecode = True


def _safe_json_for_html(obj: object) -> str:
    return (
        json.dumps(obj, ensure_ascii=False)
        .replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


_CSS = """
:root {
  color-scheme: light;
  --bg: #f5f4f0; --surface: #fffefb; --surface-2: #f4f2ed; --surface-3: #ebe8e1;
  --line: #e5e1d8; --line-strong: #d3cec3;
  --text: #1d1c19; --text-2: #46433d; --muted: #77736a; --faint: #a39e93;
  --accent: #2c5aa8; --ok: #2e7a4e; --err: #b23a31; --warn: #a3640e; --info: #2c5aa8; --violet: #6b4aaf;
  --shadow: 0 1px 0 rgba(40,32,16,.03), 0 1px 2px rgba(40,32,16,.05), 0 10px 26px -20px rgba(40,32,16,.20);
  --r: 10px;
  --font: system-ui, -apple-system, "Segoe UI Variable Text", "Segoe UI", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
  --mono: ui-monospace, "SF Mono", "Cascadia Code", Consolas, monospace;
}
:root[data-theme="dark"] {
  color-scheme: dark;
  --bg: #121211; --surface: #1a1a18; --surface-2: #20201e; --surface-3: #2a2a27;
  --line: #2d2c29; --line-strong: #3c3b37;
  --text: #ebe9e4; --text-2: #cfccc4; --muted: #9b978d; --faint: #6d6a62;
  --accent: #8aade8; --ok: #70c291; --err: #ec7e74; --warn: #e3aa50; --info: #8aade8; --violet: #b09aeb;
  --shadow: 0 1px 0 rgba(0,0,0,.25), 0 10px 26px -18px rgba(0,0,0,.65);
}
* { box-sizing: border-box; }
body {
  margin: 0; background: var(--bg); color: var(--text);
  font: 13.5px/1.6 var(--font); font-variant-numeric: tabular-nums;
  -webkit-font-smoothing: antialiased;
}
.wrap { max-width: 1220px; margin: 0 auto; padding: 22px 22px 54px; }
a { color: var(--accent); text-decoration: none; }
a:hover { text-decoration: underline; text-underline-offset: 2px; }
.mono { font-family: var(--mono); font-size: 12px; }
.muted { color: var(--muted); }
.hide { display: none !important; }
.topbar { display: flex; align-items: center; gap: 14px; margin-bottom: 16px; flex-wrap: wrap; }
.brand {
  width: 34px; height: 34px; border-radius: 9px; display: grid; place-items: center;
  background: var(--surface); border: 1px solid var(--line-strong);
  color: var(--accent); font-weight: 700; box-shadow: var(--shadow);
}
.title-block h1 { margin: 0; font-size: 19px; font-weight: 650; letter-spacing: -.015em; }
.meta { font-size: 12px; color: var(--muted); margin-top: 2px; }
.top-actions { margin-left: auto; display: flex; align-items: center; gap: 8px; }
.btn {
  background: var(--surface); border: 1px solid var(--line); color: var(--text-2);
  padding: 6px 11px; border-radius: 8px; cursor: pointer; font: inherit;
  font-size: 12.5px; box-shadow: var(--shadow);
}
.btn:hover { border-color: var(--line-strong); background: var(--surface-2); color: var(--text); }
.kpis { display: grid; grid-template-columns: repeat(auto-fit, minmax(185px, 1fr)); gap: 10px; margin-bottom: 16px; }
.kpi {
  background: var(--surface); border: 1px solid var(--line); border-radius: var(--r);
  padding: 12px 14px; box-shadow: var(--shadow); cursor: pointer;
  transition: border-color .15s, transform .15s;
}
.kpi:hover { border-color: var(--line-strong); transform: translateY(-1px); }
.k-lbl { font-size: 11.5px; color: var(--muted); display: flex; justify-content: space-between; align-items: center; }
.k-val { font-size: 21px; font-weight: 650; letter-spacing: -.02em; margin-top: 4px; line-height: 1.2; }
.k-unit { font-size: 12px; font-weight: 500; color: var(--muted); margin-left: 3px; }
.k-sub {
  font-size: 11.5px; color: var(--muted); margin-top: 4px;
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}
.tabs {
  display: flex; gap: 4px; border-bottom: 1px solid var(--line); margin-bottom: 18px;
  overflow-x: auto; overflow-y: hidden; scrollbar-width: none;
}
.tabs::-webkit-scrollbar { display: none; }
.tab {
  background: transparent; border: none; border-bottom: 2px solid transparent;
  padding: 9px 14px 10px; font: inherit; font-size: 13.5px; font-weight: 560;
  color: var(--muted); cursor: pointer; display: inline-flex; align-items: center;
  gap: 6px; white-space: nowrap;
}
.tab:hover { color: var(--text); }
.tab.on { color: var(--text); border-bottom-color: var(--accent); font-weight: 640; }
.tab .cnt {
  font-size: 11px; line-height: 18px; min-width: 20px; padding: 0 6px;
  border-radius: 999px; background: var(--surface-3); color: var(--text-2); text-align: center;
}
.tab.on .cnt { background: var(--text); color: var(--bg); }
.grid-2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(420px, 1fr)); gap: 14px; margin-bottom: 14px; }
.grid-cards { display: grid; grid-template-columns: repeat(auto-fill, minmax(340px, 1fr)); gap: 12px; }
.card {
  background: var(--surface); border: 1px solid var(--line); border-radius: var(--r);
  box-shadow: var(--shadow); margin-bottom: 14px; overflow: hidden;
}
.card-h {
  display: flex; align-items: center; justify-content: space-between; gap: 10px;
  padding: 11px 16px; border-bottom: 1px solid var(--line);
  background: color-mix(in srgb, var(--surface-2) 55%, var(--surface));
}
.card-h h2 { margin: 0; font-size: 13.5px; font-weight: 650; }
.card-b { padding: 14px 16px; }
.pool-head {
  display: flex; align-items: baseline; justify-content: space-between;
  gap: 12px; margin-bottom: 12px; flex-wrap: wrap;
}
.pool-big { font-size: 26px; font-weight: 680; letter-spacing: -.025em; }
.row-item { padding: 9px 0; border-top: 1px solid var(--line); }
.row-item:first-child { border-top: none; padding-top: 2px; }
.row-top { display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; }
.bar-track { height: 7px; border-radius: 999px; background: var(--surface-3); overflow: hidden; margin-top: 6px; }
.bar-fill { height: 100%; border-radius: 999px; background: var(--accent); }
.bar-fill.ok { background: var(--ok); }
.bar-fill.warn { background: var(--warn); }
.bar-fill.err { background: var(--err); }
.tag {
  display: inline-flex; align-items: center; padding: 1px 8px; border-radius: 999px;
  font-size: 11px; font-weight: 560; background: var(--surface-2);
  color: var(--text-2); border: 1px solid var(--line);
}
.tag.ok {
  color: var(--ok); border-color: color-mix(in srgb, var(--ok) 35%, var(--line));
  background: color-mix(in srgb, var(--ok) 9%, var(--surface));
}
.tag.warn {
  color: var(--warn); border-color: color-mix(in srgb, var(--warn) 35%, var(--line));
  background: color-mix(in srgb, var(--warn) 10%, var(--surface));
}
.tag.err {
  color: var(--err); border-color: color-mix(in srgb, var(--err) 38%, var(--line));
  background: color-mix(in srgb, var(--err) 9%, var(--surface));
}
.tag.info {
  color: var(--info); border-color: color-mix(in srgb, var(--info) 35%, var(--line));
  background: color-mix(in srgb, var(--info) 9%, var(--surface));
}
.gpu-strip {
  margin-top: 12px; padding: 10px 12px; border-radius: 8px;
  background: var(--surface-2); border: 1px solid var(--line);
}
.eta-box { min-width: 155px; }
.eta-top { display: flex; justify-content: space-between; align-items: baseline; gap: 6px; font-size: 12px; }
.mini-track { height: 5px; border-radius: 999px; background: var(--surface-3); overflow: hidden; margin-top: 4px; }
.mini-fill { height: 100%; border-radius: 999px; background: var(--accent); }
.mini-fill.ok { background: var(--ok); }
table { width: 100%; border-collapse: collapse; font-size: 12.5px; }
th {
  text-align: left; font-size: 11.5px; font-weight: 600; color: var(--muted);
  padding: 7px 10px; border-bottom: 1px solid var(--line);
}
td { padding: 8px 10px; border-bottom: 1px solid var(--line); vertical-align: middle; }
tr:last-child td { border-bottom: none; }
.proj-card {
  background: var(--surface); border: 1px solid var(--line); border-radius: var(--r);
  padding: 14px 16px; box-shadow: var(--shadow); display: flex; flex-direction: column; gap: 7px;
}
.proj-card.urgent { border-left: 3px solid var(--warn); }
.proj-title { display: flex; justify-content: space-between; align-items: flex-start; gap: 8px; }
.proj-title h3 { margin: 0; font-size: 15px; font-weight: 650; }
.proj-focus {
  font-size: 12.5px; color: var(--text-2); background: var(--surface-2);
  padding: 7px 10px; border-radius: 7px; border: 1px solid var(--line);
}
.proj-list { margin: 0; padding-left: 16px; font-size: 12px; color: var(--muted); }
.toolbar { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; margin-bottom: 12px; }
input[type="search"], select {
  background: var(--surface); border: 1px solid var(--line); color: var(--text);
  padding: 7px 11px; border-radius: 8px; font: inherit; font-size: 13px;
}
input[type="search"] { flex: 1; min-width: 220px; }
.seg {
  display: inline-flex; gap: 2px; padding: 2px; border-radius: 8px;
  border: 1px solid var(--line); background: var(--surface-2);
}
.seg button {
  border: none; background: transparent; color: var(--muted); padding: 5px 10px;
  border-radius: 6px; font: inherit; font-size: 12px; cursor: pointer;
}
.seg button.on { background: var(--surface); color: var(--text); font-weight: 600; box-shadow: var(--shadow); }
.kb-item {
  background: var(--surface); border: 1px solid var(--line); border-radius: var(--r);
  padding: 13px 16px; margin-bottom: 10px; box-shadow: var(--shadow);
}
.kb-item.anti { border-left: 3px solid var(--warn); }
.kb-stmt { margin: 7px 0; font-size: 13.5px; line-height: 1.65; color: var(--text); white-space: pre-wrap; }
.kb-meta { font-size: 11.5px; color: var(--muted); display: flex; gap: 10px; flex-wrap: wrap; }
.principle {
  background: var(--surface); border: 1px solid var(--line); border-radius: var(--r);
  padding: 16px 18px; box-shadow: var(--shadow);
}
.principle-num { font-family: var(--mono); font-size: 11.5px; color: var(--accent); font-weight: 650; }
.principle h3 { margin: 4px 0 6px; font-size: 15.5px; }
.principle p { margin: 0 0 8px; color: var(--text-2); font-size: 13.5px; }
.principle-foot {
  font-size: 12px; color: var(--muted); border-top: 1px solid var(--line);
  padding-top: 8px; display: flex; justify-content: space-between; gap: 8px; flex-wrap: wrap;
}
details.drawer {
  margin-top: 14px; background: var(--surface); border: 1px solid var(--line);
  border-radius: var(--r); padding: 10px 16px;
}
details.drawer summary { cursor: pointer; font-size: 12.5px; color: var(--muted); font-weight: 560; }
.quote-raw { padding: 8px 0; border-top: 1px solid var(--line); font-size: 12.5px; color: var(--text-2); }
.quote-raw:first-of-type { border-top: none; margin-top: 8px; }
.node-row {
  display: flex; gap: 10px; align-items: baseline; padding: 6px 8px;
  border-bottom: 1px solid var(--line); font-size: 13px;
}
.node-row:last-child { border-bottom: none; }
.node-row.focus { background: color-mix(in srgb, var(--accent) 6%, var(--surface)); }
@media (max-width: 760px) { .grid-2 { grid-template-columns: 1fr; } .wrap { padding: 14px 12px 40px; } }
"""

_JS = r"""
const D = JSON.parse(document.getElementById('hub-data').textContent);
const $ = s => document.querySelector(s);
const $$ = s => [...document.querySelectorAll(s)];
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => (
  {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]
));
const safeHref = (u, allowFile=false) => {
  const s = String(u ?? '').trim();
  if (/^https?:\/\//i.test(s)) return s;
  if (allowFile && /^file:\/\//i.test(s)) return s;
  return '';
};
const fmt = (n, d=1) => (n == null || Number.isNaN(Number(n)))
  ? '—'
  : Number(n).toLocaleString('zh-CN', {minimumFractionDigits:d, maximumFractionDigits:d});

const mdInline = s => {
  let t = esc(s);
  t = t.replace(/\$([^$\n]+)\$/g, (_, m) => {
    const clean = m
      .replace(/\\mathcal\s*\{?([A-Za-z])\}?/g, '<i>$1</i>')
      .replace(/\\text\{([^}]+)\}/g, '$1')
      .replace(/\\subseteq/g, '⊆').replace(/\\neq/g, '≠').replace(/\\le/g, '≤').replace(/\\ge/g, '≥')
      .replace(/\\times/g, '×').replace(/\\theta/g, 'θ').replace(/\\lambda/g, 'λ').replace(/\\sigma/g, 'σ')
      .replace(/\\rho/g, 'ρ').replace(/\\alpha/g, 'α').replace(/\\beta/g, 'β').replace(/\\gamma/g, 'γ')
      .replace(/\\,/g, ' ').replace(/_\{([^}]+)\}/g, '<sub>$1</sub>').replace(/_([A-Za-z0-9θλ])/g, '<sub>$1</sub>')
      .replace(/\^\{([^}]+)\}/g, '<sup>$1</sup>').replace(/\^([A-Za-z0-9])/g, '<sup>$1</sup>');
    return `<span style="font-family:Georgia,serif;font-style:italic">${clean}</span>`;
  });
  t = t.replace(/\*\*([^*]+)\*\*/g, '<b>$1</b>');
  t = t.replace(
    /`([^`]+)`/g,
    '<code class="mono" style="font-size:.9em;background:rgba(128,128,128,.14);padding:1px 4px;border-radius:4px">$1</code>'
  );
  return t;
};
const savedTheme = localStorage.getItem('rds_hub_theme');
if (savedTheme === 'dark') document.documentElement.dataset.theme = 'dark';
$('#theme-btn').onclick = () => {
  const dark = document.documentElement.dataset.theme === 'dark';
  document.documentElement.dataset.theme = dark ? 'light' : 'dark';
  localStorage.setItem('rds_hub_theme', dark ? 'light' : 'dark');
  $('#theme-btn').textContent = dark ? '深色模式' : '浅色模式';
};
$('#theme-btn').textContent = document.documentElement.dataset.theme === 'dark' ? '浅色模式' : '深色模式';

function showTab(id) {
  $$('.tab').forEach(b => b.classList.toggle('on', b.dataset.tab === id));
  $$('section.pane').forEach(s => s.classList.toggle('hide', s.id !== 'pane-' + id));
}
$$('.tab').forEach(b => b.onclick = () => showTab(b.dataset.tab));
document.addEventListener('keydown', e => {
  if (e.target.matches('input,select,textarea')) return;
  if (e.key === '/') { e.preventDefault(); showTab('kb'); $('#kb-q').focus(); }
  const map = {'1':'overview', '2':'frontier', '3':'compute', '4':'kb', '5':'tree', '6':'taste'};
  if (map[e.key]) showTab(map[e.key]);
});

function renderTop() {
  const C = D.colab || {}, Q = D.ai_quota || {}, LG = C.local_gpu || null;
  const activeRes = D.projects.filter(p => p.status === 'active' && p.role === 'research');
  const activeTools = D.projects.filter(p => p.status === 'active' && p.role !== 'research');
  const antiN = D.knowledge.filter(k => k.anti_default).length;
  const nearest = activeRes
    .filter(p => p.days_left != null && p.days_left >= 0)
    .sort((a,b) => a.days_left - b.days_left)[0];
  const F = D.frontier || {}, FF = F.frontier_freshness || {};
  const fTotal = FF.total ?? (F.external_entries || []).length;
  const tlN = (F.events || []).filter(e => e.source !== 'external_frontier').length;
  const activeJobN = (C.counts?.running || 0) + (C.counts?.queued || 0);
  $('#title').textContent = (D.vault_name || '科研工作台') + ' · 一体化科研工作台';
  $('#meta').textContent =
    `更新于 ${D.generated_at} · 活跃研究 ${activeRes.length} 项 · 前沿论文 ${fTotal} 篇`
    + ` · 知识沉淀 ${D.knowledge.length} 条（反默认 ${antiN}）`;
  $('#cnt-frontier').textContent = fTotal + tlN;
  $('#cnt-compute').textContent = activeJobN;
  $('#cnt-kb').textContent = D.knowledge.length;
  $('#cnt-tree').textContent = D.programs.length + D.pdfs.length;

  const cuVal = C.total_cu != null ? `${fmt(C.total_cu, 1)}<span class="k-unit">CU</span>` : '—';
  const cuSub = C.total_rate > 0
    ? `烧卡 ${fmt(C.total_rate, 1)} CU/h · 运行 ${C.counts?.running||0} / 排队 ${C.counts?.queued||0}`
    : `运行 ${C.counts?.running||0} · 排队 ${C.counts?.queued||0}`;
  const firstAlert = (Q.accounts || []).find(a => a.tone === 'err');
  const qVal = !Q.online ? '未连网关' : (Q.alert_count > 0 ? `${Q.alert_count} 项告警` : `${Q.surplus_count} 项充裕`);
  const qAccSub = (Q.accounts || []).slice(0, 2).map(a => {
    const nm = a.label.split(' · ')[0];
    return a.balance ? `${nm} ${a.balance}` : `${nm} ${a.remaining_pct ?? '—'}%`;
  }).join(' · ');
  const qSub = firstAlert
    ? `${firstAlert.label} 剩 ${firstAlert.remaining_pct ?? '—'}%`
    : (qAccSub || 'Magpie 离线');
  const gpuVal = LG ? `${LG.util_pct != null ? fmt(LG.util_pct, 0)+'%' : LG.status_zh}` : '未采集';
  const gpuSub = LG
    ? `${LG.name} · 显存 ${LG.mem_used_gb ?? '—'}/${LG.mem_total_gb ?? '—'} GB · ${LG.temp_c ?? '—'}°C`
    : '本地 GPU 暂无实时遥测';
  const ddlSub = nearest ? `最近截稿：${nearest.name} 剩 ${nearest.days_left} 天` : `含 ${activeTools.length} 个工具仓`;
  const fBadge = FF.stale ? `过期 ${FF.age_days}天` : (fTotal > 0 ? '雷达正常' : '待首次扫描');
  const fTone = FF.stale ? 'warn' : (fTotal > 0 ? 'ok' : 'info');
  const fSub = F.digest?.digest?.headline || ((F.external_entries || [])[0]?.title) || '运行 rds frontier scan 录入最新论文';

  const tiles = [
    {lbl:'Colab 余额', badge: C.active_vms ? `${C.active_vms} 台活跃` : '', tone: C.counts?.running ? 'ok' : '', val: cuVal, sub: cuSub, tab:'compute'},
    {lbl:'AI 订阅与额度', badge: Q.online ? `${Q.accounts?.length||0} 账户` : '离线', tone: Q.alert_count ? 'err' : 'ok', val: qVal, sub: qSub, tab:'compute'},
    {lbl:'本地 GPU', badge: LG ? LG.status_zh : '', tone: LG ? LG.tone : '', val: gpuVal, sub: gpuSub, tab:'compute'},
    {lbl:'前沿雷达', badge: fBadge, tone: fTone, val: `${fTotal}<span class="k-unit">篇</span>`, sub: fSub, tab:'frontier'},
    {lbl:'活跃课题', badge: `${activeRes.length} 研究`, tone:'info', val: `${activeRes.length}<span class="k-unit">研究</span>`, sub: ddlSub, tab:'overview'},
    {lbl:'知识沉淀', badge: `反默认 ${antiN}`, tone:'warn', val: `${D.knowledge.length}<span class="k-unit">条</span>`, sub:'点击进入全文无截断资料库', tab:'kb'},
  ];
  $('#kpis').innerHTML = tiles.map(t => `<div class="kpi" data-go="${t.tab}">
    <div class="k-lbl"><span>${esc(t.lbl)}</span>${t.badge ? `<span class="tag ${t.tone}">${esc(t.badge)}</span>` : ''}</div>
    <div class="k-val">${t.val}</div>
    <div class="k-sub" title="${esc(t.sub)}">${esc(t.sub)}</div>
  </div>`).join('');
  $$('.kpi').forEach(el => el.onclick = () => showTab(el.dataset.go));
}

function renderOverview() {
  const C = D.colab || {}, Q = D.ai_quota || {}, LG = C.local_gpu || null;
  const accs = C.accounts || [];
  const totalBal = accs.reduce((s, a) => s + (Number(a.balance) || 0), 0);
  const colabAccHtml = accs.length ? accs.map(a => {
    const pct = totalBal > 0 ? Math.min(100, (Number(a.balance)||0) / totalBal * 100) : 0;
    const tone = a.balance != null && a.balance < 200 ? 'err' : (a.rate > 15 ? 'warn' : 'ok');
    const roleTag = a.primary ? '<span class="tag info">主账号</span>' : '<span class="tag">备账号</span>';
    const balTxt = a.balance != null ? fmt(a.balance, 2) + ' CU' : '—';
    const hrsTxt = a.hours ? ' · 余 ' + esc(a.hours) : '';
    return `<div class="row-item">
      <div class="row-top">
        <div><b>${esc(a.name)}</b> ${roleTag} <span class="muted" style="font-size:12px">活跃 ${a.vms} 台</span></div>
        <div class="mono"><b>${balTxt}</b> <span class="muted">· ${fmt(a.rate, 2)} CU/h${hrsTxt}</span></div>
      </div>
      <div class="bar-track"><div class="bar-fill ${tone}" style="width:${pct.toFixed(1)}%"></div></div>
    </div>`;
  }).join('') : '<div class="muted">暂无 Colab 账号余额记录（守护进程下次心跳自动写入）。</div>';

  const leases = C.leases || [];
  const leaseTags = leases.map(l =>
    `<span class="tag ok">${esc(l.gpu)} · ${esc(l.account)}（${l.active_jobs} 任务）</span>`
  ).join('');
  const leaseHtml = leases.length ? `<div class="gpu-strip" style="margin-top:10px">
    <div class="row-top" style="margin-bottom:6px">
      <b>活跃 Colab 实例（${leases.length}）</b><span class="muted" style="font-size:12px">实时租约</span>
    </div>
    <div style="display:flex;flex-wrap:wrap;gap:6px">${leaseTags}</div>
  </div>` : '';

  const RG = D.resource_guard || null;
  const guardNote = RG && RG.max_cpu_threads
    ? `<div class="muted" style="font-size:12px;margin-top:6px">`
      + `日常红线：CPU 上限 ${RG.max_cpu_threads}/${RG.cpu_logical} 线程（${esc(RG.process_priority || 'below_normal')}）`
      + ` · 显存上限 ${RG.vram_fraction}（预留 ≥ ${RG.min_free_vram_gb} GB）</div>`
    : '';
  const gpuHtml = LG ? `<div class="gpu-strip">
    <div class="row-top">
      <div><b>本地 ${esc(LG.name)}</b> <span class="tag ${LG.tone}">${esc(LG.status_zh)}</span></div>
      <div class="mono">占用 ${LG.util_pct != null ? fmt(LG.util_pct, 0)+'%' : '—'} · 显存 ${LG.mem_used_gb ?? '—'} / ${LG.mem_total_gb ?? '—'} GB · ${LG.temp_c ?? '—'}°C</div>
    </div>
    <div class="bar-track"><div class="bar-fill ${LG.tone}" style="width:${Math.min(100, LG.mem_pct || 0).toFixed(1)}%"></div></div>
    ${guardNote}
  </div>` : (guardNote ? `<div class="gpu-strip">${guardNote}</div>` : '');

  const qRows = Q.accounts || [];
  const aiQuotaHtml = qRows.length ? qRows.map(a => {
    const hasPct = a.remaining_pct != null;
    const width = hasPct ? Math.max(2, Math.min(100, a.remaining_pct)) : 100;
    const rightTxt = hasPct ? `剩余 <b>${fmt(a.remaining_pct, 0)}%</b>` : (a.balance ? `<b>${esc(a.balance)}</b>` : '');
    const barHtml = hasPct ? `<div class="bar-track"><div class="bar-fill ${a.tone}" style="width:${width.toFixed(1)}%"></div></div>` : '';
    return `<div class="row-item">
      <div class="row-top">
        <div><b>${esc(a.label)}</b> <span class="tag ${a.tone}">${esc(a.pace_zh)}</span></div>
        <div class="mono">${rightTxt}</div>
      </div>
      ${barHtml}
      <div class="muted" style="font-size:12px;margin-top:4px">${esc(a.detail_zh)}${a.balance && hasPct ? ' · ' + esc(a.balance) : ''}</div>
    </div>`;
  }).join('') : '<div class="muted">Magpie 网关未连接或暂无订阅快照（启动 Magpie 后刷新即可显示实时消耗）。</div>';

  const activeJobs = (C.jobs || []).filter(j => j.status === 'running' || j.status === 'queued');
  const histJobs = (C.jobs || []).filter(j => j.status !== 'running' && j.status !== 'queued');
  const soonest = activeJobs
    .filter(j => j.status === 'running' && j.eta_finish_ts)
    .sort((a,b) => a.eta_finish_ts - b.eta_finish_ts)[0];
  const fmtEtaLive = ts => {
    const rem = ts - Date.now() / 1000;
    if (rem <= 30) return '接近完工（刷新确认）';
    if (rem < 3600) return `剩 ${Math.round(rem / 60)}m`;
    if (rem < 86400) return `剩 ${(rem / 3600).toFixed(1)}h`;
    return `剩 ${(rem / 86400).toFixed(1)}d`;
  };
  const renderEtaCell = j => {
    if (j.eta_finish_ts) {
      const pct = j.pct != null ? Math.min(100, Math.max(0, j.pct)) : null;
      const pctBar = pct != null
        ? `<div class="mini-track"><div class="mini-fill ${pct >= 80 ? 'ok' : ''}" style="width:${pct.toFixed(1)}%"></div></div>`
          + `<div class="muted mono" style="font-size:11px;margin-top:2px">${esc(j.progress_label || (pct.toFixed(1) + '%'))}</div>`
        : '';
      return `<div class="eta-box">
        <div class="eta-top">
          <b class="mono" data-eta-ts="${j.eta_finish_ts}">${esc(fmtEtaLive(j.eta_finish_ts))}</b>
          <span class="muted mono">${esc(j.eta_clock || '')}</span>
        </div>
        ${pctBar}
      </div>`;
    }
    if (j.eta_warn) return `<span class="tag err">${esc(j.eta_zh || '异常')}</span>`;
    return `<span class="muted" style="font-size:12px">${esc(j.eta_zh || '—')}</span>`;
  };
  const jobRows = (list, withEta) => list.map(j => {
    const tone = j.status === 'running'
      ? (j.eta_warn ? 'err' : 'ok')
      : (j.status === 'queued' ? 'warn' : (j.status === 'failed' ? 'err' : ''));
    return `<tr>
      <td><span class="tag ${tone}">${esc(j.status_zh)}</span></td>
      <td><b>${esc(j.name)}</b></td>
      <td class="muted">${esc(j.project || '—')}</td>
      <td class="mono">${esc(j.gpu || '—')}</td>
      ${withEta ? `<td>${renderEtaCell(j)}</td>` : ''}
      <td class="mono muted">${esc(j.account || '—')}</td>
      <td class="mono muted">${esc(j.updated || '—')}</td>
    </tr>`;
  }).join('');

  const SG = D.storage_guard || {};
  const diskVolsHtml = (SG.volumes || []).slice(0, 4).map(v => {
    const pctFree = v.total_gb > 0 ? (v.free_gb / v.total_gb * 100) : 0;
    const tone = v.free_gb < 50 ? 'err' : (pctFree < 15 ? 'warn' : 'info');
    return `<span class="tag ${tone} mono">${esc(v.mount)} ${esc(v.media)} 剩 ${fmt(v.free_gb,0)}/${fmt(v.total_gb,0)}GB</span>`;
  }).join('');
  const diskAlertsHtml = (SG.alerts && SG.alerts.length)
    ? `<div style="color:var(--err);font-size:11.5px;margin-top:4px">⚠️ ${SG.alerts.map(esc).join('；')}</div>`
    : '';
  const diskBadge = (SG.alerts && SG.alerts.length)
    ? `<span class="tag err">${SG.alerts.length} 项告警</span>`
    : '<span class="tag ok">正常</span>';
  const diskHtml = (SG.volumes && SG.volumes.length) ? `<div class="gpu-strip" style="margin-top:8px">
    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:5px">
      <b style="font-size:12.5px">本机磁盘分级与余量</b>
      ${diskBadge}
    </div>
    <div style="display:flex;flex-wrap:wrap;gap:6px;margin-bottom:4px">${diskVolsHtml}</div>
    <div class="muted mono" style="font-size:11.5px">
      热权重(${esc(SG.hot_media||'SSD')}): ${esc(SG.hot_weights_root||'—')} · 冷归档(${esc(SG.cold_media||'HDD')}): ${esc(SG.cold_archive_root||'—')}
    </div>
    ${diskAlertsHtml}
  </div>` : '';

  const activeProjects = D.projects.filter(p => p.status === 'active');
  const archivedProjects = D.projects.filter(p => p.status !== 'active');
  const renderCriteriaStrip = gc => {
    const conds = gc?.conditions || [];
    if (!conds.length) return '';
    return `<div style="display:flex;flex-wrap:wrap;gap:6px;margin-top:8px">${conds.map(c => {
      const pct = c.pct != null ? `${Number(c.pct).toFixed(1)}%` : '';
      const tone = c.pct == null ? 'info' : (c.pct >= 60 ? 'ok' : (c.pct >= 40 ? 'warn' : 'err'));
      const lbl = c.label.split('（')[0];
      return `<span class="tag ${tone}" title="${esc(c.summary || c.title)}">`
        + `<b>${esc(c.code)}</b> ${esc(lbl)}${pct ? ' · ' + esc(pct) : ''}</span>`;
    }).join('')}</div>`;
  };
  const renderProj = p => {
    const nsBox = (p.north_star || p.goal)
      ? `<div class="proj-focus" style="border-left:3px solid var(--ok,#22c55e);padding-left:10px;background:rgba(34,197,94,.07)">`
        + `<b>🎯 北极星 / GOAL：</b>${esc(p.north_star || p.goal)}${renderCriteriaStrip(p.goal_criteria)}</div>`
      : '';
    const goalDrawer = (p.has_goal_md && p.goal_md_text)
      ? `<details class="drawer" style="margin-top:8px"><summary>展开完整 GOAL.md 原文</summary>`
        + `<pre style="white-space:pre-wrap;font-family:inherit;font-size:12.5px;line-height:1.65;margin:8px 0 0;max-height:420px;overflow:auto">`
        + `${esc(p.goal_md_text)}</pre></details>`
      : '';
    const ddlTag = p.ddl_zh
      ? `<span class="tag ${p.days_left != null && p.days_left <= 30 ? 'warn' : 'info'}">${esc(p.ddl_zh)}</span>`
      : '';
    return `<div class="proj-card ${p.days_left != null && p.days_left <= 30 ? 'urgent' : ''}">
    <div class="proj-title">
      <h3>${esc(p.name)}</h3>
      <div style="display:flex;gap:5px;flex-wrap:wrap;justify-content:flex-end">
        ${ddlTag}
        <span class="tag">${esc(p.mode_zh)}</span>
      </div>
    </div>
    ${p.description ? `<div class="muted" style="font-size:12.5px">${esc(p.description)}</div>` : ''}
    ${nsBox}
    ${p.focus ? `<div class="proj-focus"><b>当前主攻：</b>${esc(p.focus)}</div>` : ''}
    ${goalDrawer}
    ${p.constraints.length ? `<ul class="proj-list">${p.constraints.map(c => `<li>${esc(c)}</li>`).join('')}</ul>` : ''}
  </div>`;
  };

  const F = D.frontier || {};
  const dig = F.digest || null, digBody = dig?.digest || null;
  const quickColHtml = (digBody?.collisions || []).length
    ? `<div style="font-size:12.5px;color:var(--warn)"><b>防重复发明预警：</b>${esc(digBody.collisions[0])}</div>`
    : '';
  const quickDigestHtml = digBody && digBody.headline ? `<div class="card" style="border-left:3px solid var(--accent)">
    <div class="card-h">
      <h2>⚡ 异步前沿与时间线快报 <span class="tag info" style="margin-left:6px">${esc(dig.worker_model || 'auto')}</span></h2>
      <div style="display:flex;align-items:center;gap:8px">
        <span class="mono muted">${esc(dig.generated_at || '')}</span>
        <button class="btn" type="button" data-jump="frontier">展开完整前沿时间线 →</button>
      </div>
    </div>
    <div class="card-b">
      <div style="font-size:13.5px;font-weight:650;margin-bottom:6px">${esc(digBody.headline)}</div>
      ${quickColHtml}
    </div>
  </div>` : '';

  const ovJobsHtml = activeJobs.length
    ? `<table><thead><tr><th>状态</th><th>任务名</th><th>课题</th><th>卡型</th><th>进度与 ETA</th><th>账号</th><th>开始/更新</th></tr></thead>`
      + `<tbody>${jobRows(activeJobs.slice(0, 6), true)}</tbody></table>`
    : '<div class="muted" style="padding:14px 16px">当前没有运行中或排队中的远程实验（完整额度与历史记录见「3 算力与额度」）。</div>';
  const archDrawer = archivedProjects.length
    ? `<details class="drawer"><summary>已归档 / 参考课题（${archivedProjects.length}）</summary>`
      + `<div class="grid-cards" style="margin-top:12px">${archivedProjects.map(renderProj).join('')}</div></details>`
    : '';
  const soonTxt = soonest ? `最早完工 <b>${esc(soonest.eta_clock)}</b> · ` : '';

  $('#pane-overview').innerHTML = `
    ${quickDigestHtml}
    <div class="card">
      <div class="card-h">
        <h2>在跑与排队实验速览</h2>
        <div style="display:flex;align-items:center;gap:8px">
          <span class="muted" style="font-size:12px">${soonTxt}运行 ${C.counts?.running||0} · 排队 ${C.counts?.queued||0}</span>
          <button class="btn" type="button" data-jump="compute">算力与额度详情 →</button>
        </div>
      </div>
      <div class="card-b" style="padding:0">${ovJobsHtml}</div>
    </div>

    <h2 style="font-size:14.5px;margin:18px 0 10px">活跃课题（${activeProjects.length}）</h2>
    <div class="grid-cards">${activeProjects.map(renderProj).join('')}</div>
    ${archDrawer}
  `;

  const allJobsHtml = activeJobs.length
    ? `<table><thead><tr><th>状态</th><th>任务名</th><th>课题</th><th>卡型</th><th>进度与 ETA</th><th>账号</th><th>开始/更新</th></tr></thead>`
      + `<tbody>${jobRows(activeJobs, true)}</tbody></table>`
    : '<div class="muted" style="padding:14px 16px">当前没有运行中或排队中的远程实验。</div>';
  const histCardHtml = histJobs.length
    ? `<div class="card"><div class="card-h"><h2>近期已结束任务</h2><span class="muted" style="font-size:12px">${histJobs.length} 条</span></div>`
      + `<div class="card-b" style="padding:0"><table><thead><tr><th>状态</th><th>任务名</th><th>课题</th><th>卡型</th><th>账号</th><th>时间</th></tr></thead>`
      + `<tbody>${jobRows(histJobs, false)}</tbody></table></div></div>`
    : '';
  const poolCuBig = C.total_cu != null ? fmt(C.total_cu, 1) + ' <span class="k-unit">CU</span>' : '—';
  const soonFull = soonest ? `最早完工 <b>${esc(soonest.eta_clock)}</b>（${esc(soonest.name)}） · ` : '';

  $('#pane-compute').innerHTML = `
    <div class="grid-2">
      <div class="card">
        <div class="card-h">
          <h2>Colab 算力池与额度消耗</h2>
          <span class="muted mono">${C.updated ? '心跳 ' + esc(C.updated) : ''}</span>
        </div>
        <div class="card-b">
          <div class="pool-head">
            <div><span class="muted" style="font-size:12px">剩余总算力</span><div class="pool-big">${poolCuBig}</div></div>
            <div style="text-align:right">
              <span class="muted" style="font-size:12px">当前烧卡速率</span>
              <div class="mono" style="font-size:15px;font-weight:650">${fmt(C.total_rate, 2)} CU/h</div>
            </div>
          </div>
          ${colabAccHtml}
          ${gpuHtml}
          ${diskHtml}
          ${leaseHtml}
        </div>
      </div>
      <div class="card">
        <div class="card-h">
          <h2>AI 订阅与额度消耗</h2>
          <span class="muted" style="font-size:12px">${Q.online ? `在线模型 ${Q.model_count} 个` : '离线'}</span>
        </div>
        <div class="card-b">${aiQuotaHtml}</div>
      </div>
    </div>
    <div class="card">
      <div class="card-h">
        <h2>全部在跑与排队实验</h2>
        <span class="muted" style="font-size:12px">${soonFull}运行 ${C.counts?.running||0} · 排队 ${C.counts?.queued||0} · 已完成 ${C.counts?.done||0}</span>
      </div>
      <div class="card-b" style="padding:0">${allJobsHtml}</div>
    </div>
    ${histCardHtml}
  `;
  $$('[data-jump]').forEach(b => b.onclick = () => showTab(b.dataset.jump));
}

let fImpact = 'all';
function renderFrontier() {
  const F = D.frontier || {}, FF = F.frontier_freshness || {};
  const q = ($('#fr-q')?.value || '').trim().toLowerCase();
  const trk = $('#fr-track')?.value || '';
  const allPapers = F.external_entries || [];
  const allEvents = (F.events || []).filter(e => e.source !== 'external_frontier');
  const papers = allPapers.filter(p => {
    if (fImpact !== 'all' && p.impact !== fImpact) return false;
    if (trk && (p.track || 'global') !== trk) return false;
    if (!q) return true;
    return `${p.id} ${p.title} ${p.mechanism} ${p.finding} ${p.track}`.toLowerCase().includes(q);
  });
  const events = allEvents.filter(e => {
    if (trk && (e.track || 'global') !== trk) return false;
    if (!q) return true;
    return `${e.track} ${e.summary} ${e.source}`.toLowerCase().includes(q);
  });
  const dig = F.digest || null, digBody = dig?.digest || null;
  const impMap = {
    threat: ['碰撞威胁', 'err'],
    dead_end: ['已证伪禁区', 'warn'],
    reuse: ['直接复用', 'ok'],
    gap: ['可攻空白', 'info'],
    anchor: ['基准锚点', ''],
  };
  const ciListHtml = (digBody?.counter_intuitive || []).length
    ? `<div><div class="muted" style="font-size:12px;font-weight:650;margin-bottom:4px">反直觉发现</div>`
      + `<ul class="proj-list" style="color:var(--text-2)">${digBody.counter_intuitive.map(x => `<li>${esc(x)}</li>`).join('')}</ul></div>`
    : '';
  const colListHtml = (digBody?.collisions || []).length
    ? `<div><div class="muted" style="font-size:12px;font-weight:650;margin-bottom:4px">碰撞与防重复造轮子预警</div>`
      + `<ul class="proj-list" style="color:var(--warn)">${digBody.collisions.map(x => `<li>${esc(x)}</li>`).join('')}</ul></div>`
    : '';
  const nextChkHtml = (digBody?.next_checks || []).length
    ? `<div class="muted" style="font-size:12px;margin-top:8px"><b>下一步可证伪核验：</b>${digBody.next_checks.map(esc).join(' · ')}</div>`
    : '';
  const digestStripHtml = digBody && digBody.headline ? `<div class="card" style="border-left:3px solid var(--accent)">
    <div class="card-h">
      <h2>⚡ 异步双轨时间线摘要 <span class="tag info" style="margin-left:6px">${esc(dig.worker_model || 'auto')}</span></h2>
      <span class="mono muted">${esc(dig.generated_at || '')}</span>
    </div>
    <div class="card-b">
      <div style="font-size:13.5px;font-weight:650;margin-bottom:8px">${esc(digBody.headline)}</div>
      <div class="grid-2" style="margin:0;gap:12px">${ciListHtml}${colListHtml}</div>
      ${nextChkHtml}
    </div>
  </div>` : '';
  const papersHtml = papers.length ? papers.map(p => {
    const [lbl, tone] = impMap[p.impact] || [p.impact || '锚点', ''];
    const safeUrl = safeHref(p.url, false);
    const idChip = safeUrl
      ? `<a href="${esc(safeUrl)}" target="_blank" rel="noopener noreferrer" class="mono" style="font-weight:650">${esc(p.id)}</a>`
      : `<span class="mono" style="font-weight:650">${esc(p.id)}</span>`;
    return `<div class="row-item">
      <div class="row-top">
        <div>${idChip} <span class="tag ${tone}">${esc(lbl)}</span> <span class="tag">${esc(p.track || 'global')}</span></div>
        <span class="mono muted">${esc(p.date || '')}</span>
      </div>
      <div style="font-weight:600;font-size:13px;margin-top:3px">${esc(p.title)}</div>
      ${p.mechanism ? `<div class="muted mono" style="font-size:11.5px;margin-top:2px">机制：${esc(p.mechanism)}</div>` : ''}
      <div style="font-size:12.5px;color:var(--text-2);margin-top:2px">${esc(p.finding)}</div>
    </div>`;
  }).join('') : '<div class="muted">当前筛选下无外界前沿论文（运行 <code>rds frontier pulse</code> 自动扫描并整理）。</div>';
  const eventsHtml = events.length ? events.map(ev => {
    const srcTag = ev.source === 'timeline' ? ['里程碑','info'] : (ev.source === 'colab' ? ['云端作业','ok'] : ['新产物','']);
    return `<div class="row-item">
      <div class="row-top">
        <div><span class="tag ${srcTag[1]}">${srcTag[0]}</span> <b>${esc(ev.track || 'global')}</b></div>
        <span class="mono muted">${esc((ev.ts || '').slice(0, 16))}</span>
      </div>
      <div style="font-size:12.5px;color:var(--text-2);margin-top:3px">${esc(ev.summary)}</div>
    </div>`;
  }).join('') : '<div class="muted">近 72h 暂无匹配的内部动态。</div>';
  const staleTag = FF.stale ? `<span class="tag warn">过期 ${FF.age_days}天</span> ` : '';
  $('#fr-body').innerHTML = `
    ${digestStripHtml}
    <div class="grid-2">
      <div class="card">
        <div class="card-h">
          <h2>🌐 外界前沿论文（防重复发明对照）</h2>
          <span class="muted" style="font-size:12px">${staleTag}${papers.length} / ${allPapers.length} 篇</span>
        </div>
        <div class="card-b">${papersHtml}</div>
      </div>
      <div class="card">
        <div class="card-h">
          <h2>⚡ 近 72h 内部推进与实测时间线</h2>
          <span class="muted" style="font-size:12px">${events.length} / ${allEvents.length} 条</span>
        </div>
        <div class="card-b">${eventsHtml}</div>
      </div>
    </div>
  `;
}

let kbKind = 'all';
function renderKb() {
  const q = ($('#kb-q').value || '').trim().toLowerCase();
  const pr = $('#kb-proj').value;
  const rows = D.knowledge.filter(k => {
    if (kbKind === 'anti' && !k.anti_default) return false;
    if (kbKind !== 'all' && kbKind !== 'anti' && k.kind !== kbKind) return false;
    if (pr && k.project !== pr) return false;
    if (!q) return true;
    return `${k.id} ${k.project} ${k.statement} ${k.scope} ${k.tags.join(' ')} ${k.evidence.join(' ')}`.toLowerCase().includes(q);
  });
  $('#kb-count').textContent = `显示 ${rows.length} / ${D.knowledge.length} 条（全文无截断）`;
  $('#kb-list').innerHTML = rows.map(k => {
    const tone = k.anti_default ? 'warn' : (k.kind === 'dead_end' ? 'err' : (k.kind === 'primitive' ? 'ok' : 'info'));
    return `<div class="kb-item ${k.anti_default ? 'anti' : ''}">
      <div class="row-top">
        <div>
          <span class="mono" style="font-weight:650">${esc(k.id)}</span>
          <span class="tag ${tone}">${esc(k.kind_zh)}</span>
          <span class="tag">${esc(k.project)}</span>
        </div>
        <span class="mono muted">${esc(k.date)}</span>
      </div>
      <div class="kb-stmt">${esc(k.statement)}</div>
      <div class="kb-meta">
        ${k.scope ? `<span>适用范围：${esc(k.scope)}</span>` : ''}
        ${k.evidence.length ? `<span>证据：${esc(k.evidence.join(' · '))}</span>` : ''}
      </div>
    </div>`;
  }).join('') || '<div class="muted" style="padding:18px 0">没有匹配的知识条目。</div>';
}

let treeMode = 'focus';
function renderTree() {
  const progsHtml = D.programs.map(pg => {
    const hasFocus = pg.propositions.some(p => p.in_focus);
    const list = (treeMode === 'focus' && hasFocus) ? pg.propositions.filter(p => p.in_focus) : pg.propositions;
    const confirmed = pg.propositions.filter(p => ['confirmed','proved','done','supported','pass'].includes(p.status)).length;
    const unproven = pg.propositions.filter(p => ['unproven','partial','open','active','blocked'].includes(p.status)).length;
    const falsified = pg.propositions.filter(p => ['falsified','refuted','fail'].includes(p.status)).length;
    const ood = pg.propositions.filter(p => p.status === 'out_of_domain').length;
    const stMap = {
      confirmed: ['已证实', 'ok'], proved: ['已证实', 'ok'], done: ['已证实', 'ok'],
      unproven: ['待证', 'info'], partial: ['待证', 'info'], open: ['待证', 'info'],
      active: ['进行中', 'info'], blocked: ['受阻', 'warn'],
      falsified: ['已证伪', 'err'], out_of_domain: ['超域', 'warn'], retired: ['已归档', ''],
    };
    const nsStyle = 'margin-bottom:12px;border-left:3px solid var(--ok,#22c55e);'
      + 'padding:10px 12px;background:rgba(34,197,94,.07);border-radius:6px;font-size:13px';
    const nsHtml = pg.north_star
      ? `<div class="proj-focus" style="${nsStyle}"><b>🎯 北极星 / GOAL：</b>${esc(pg.north_star)}</div>`
      : '';
    const gcSumHtml = (pg.goal_criteria?.summary || [])
      .filter(s => !s.label.includes('条件进度'))
      .map(s => `<div class="muted" style="font-size:12.5px;margin-bottom:5px;line-height:1.55"><b>${esc(s.label)}：</b>${mdInline(s.text)}</div>`)
      .join('');
    const gcCondHtml = (pg.goal_criteria?.conditions || []).map(c => {
      const pct = c.pct != null ? Number(c.pct) : null;
      const tone = pct == null ? 'info' : (pct >= 60 ? 'ok' : (pct >= 40 ? 'warn' : 'err'));
      const pctTag = pct != null
        ? `<span class="tag ${tone} mono" style="white-space:nowrap;flex-shrink:0">${pct.toFixed(1)}%${c.fraction ? ' · ' + esc(c.fraction) : ''}</span>`
        : '';
      const pctW = pct != null ? Math.min(100, Math.max(0, pct)).toFixed(1) : '0';
      const pctTrack = pct != null
        ? `<div class="mini-track" style="margin:4px 0 7px"><div class="mini-fill ${pct >= 60 ? 'ok' : ''}" style="width:${pctW}%"></div></div>`
        : '';
      return `<div style="border:1px solid var(--line);border-radius:8px;padding:10px 12px;background:var(--surface-2,rgba(255,255,255,.02))">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:5px">
          <span style="min-width:0"><span class="mono" style="font-weight:700">${esc(c.code)}</span> <b style="font-size:13px">${esc(c.label)}</b></span>
          ${pctTag}
        </div>
        ${pctTrack}
        ${c.summary ? `<div class="muted" style="font-size:12.2px;line-height:1.55">${mdInline(c.summary)}</div>` : ''}
      </div>`;
    }).join('');
    const gcBlock = (pg.goal_criteria?.conditions?.length)
      ? `<div style="margin-bottom:12px">${gcSumHtml}`
        + `<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(420px,1fr));gap:10px;margin-top:8px">${gcCondHtml}</div></div>`
      : '';
    const goalDrawer = (pg.has_goal_md && pg.goal_md_text)
      ? `<details class="drawer" style="margin-bottom:12px"><summary>展开完整 GOAL.md 原文</summary>`
        + `<pre style="white-space:pre-wrap;font-family:inherit;font-size:12.5px;line-height:1.65;margin:8px 0 0;max-height:460px;overflow:auto">`
        + `${esc(pg.goal_md_text)}</pre></details>`
      : '';
    return `<div class="card">
      <div class="card-h">
        <h2>${esc(pg.project)} · 研究树</h2>
        <span class="muted" style="font-size:12px">已证实 ${confirmed} · 待证 ${unproven} · 证伪 ${falsified}${ood ? ' · 超域 ' + ood : ''} / ${pg.propositions.length}</span>
      </div>
      <div class="card-b">
        ${nsHtml}
        ${gcBlock}
        ${goalDrawer}
        ${list.map(p => {
          const [lbl, tone] = stMap[p.status] || [p.status, ''];
          return `<div class="node-row ${p.in_focus ? 'focus' : ''}">
            <span class="mono" style="min-width:68px;flex-shrink:0;font-weight:600">${esc(p.id)}</span>
            <span class="tag ${tone}" style="white-space:nowrap;flex-shrink:0">${esc(lbl)}</span>
            <span>${esc(p.title)}</span>
          </div>`;
        }).join('') || '<div class="muted">当前筛选下无命题。</div>'}
      </div>
    </div>`;
  }).join('') || '<div class="muted">未发现 program.json 研究树。</div>';

  const pdfRows = D.pdfs.map(f => {
    const pdfUrl = safeHref(f.uri, true);
    const link = pdfUrl
      ? `<a href="${esc(pdfUrl)}" target="_blank" rel="noopener noreferrer">${esc(f.name)}</a>`
      : `<span>${esc(f.name)}</span>`;
    return `<tr><td><span class="tag">${esc(f.project)}</span></td><td>${link}</td>`
      + `<td class="mono muted">${f.size_kb} KB</td><td class="mono muted">${esc(f.mtime)}</td></tr>`;
  }).join('');
  const pdfsHtml = D.pdfs.length ? `<div class="card">
    <div class="card-h"><h2>论文 PDF 直达</h2><span class="muted" style="font-size:12px">${D.pdfs.length} 份</span></div>
    <div class="card-b" style="padding:0"><table><thead><tr><th>课题</th><th>文件</th><th>大小</th><th>更新时间</th></tr></thead><tbody>
      ${pdfRows}
    </tbody></table></div>
  </div>` : '';

  $('#pane-tree').innerHTML = `
    <div class="toolbar">
      <div class="seg">
        <button data-tm="focus" class="${treeMode==='focus'?'on':''}">仅看当前焦点</button>
        <button data-tm="all" class="${treeMode==='all'?'on':''}">查看全部命题</button>
      </div>
    </div>
    ${progsHtml}${pdfsHtml}
  `;
  $$('[data-tm]').forEach(b => b.onclick = () => { treeMode = b.dataset.tm; renderTree(); });
}

function renderTaste() {
  const ps = D.taste?.principles_zh || [];
  const raw = D.taste?.aphorisms_ai || [];
  $('#pane-taste').innerHTML = `
    <div class="muted" style="margin-bottom:12px;font-size:13px">
      以下 4 条中文准绳给你一眼核对方向；<b>喂给 AI 的是纯英文原典名言</b>（自动注入主模型、Step-5、Codex 与盲审面板），收在底部折叠栏里，平时不用看英文。
    </div>
    <div class="grid-2">${ps.map(p => `<div class="principle">
      <div class="principle-num">准绳 ${esc(p.num)}</div>
      <h3>${esc(p.title)}</h3>
      <p>${esc(p.summary)}</p>
      <div class="principle-foot"><span><b>AI 执行约束：</b>${esc(p.enforces)}</span><span class="mono">${esc(p.thinkers)}</span></div>
    </div>`).join('')}</div>
    <details class="drawer">
      <summary>展开查看注入给 AI 的英文原典原文（共 ${raw.length} 条 · scientific-taste.md）</summary>
      ${raw.map(q => `<div class="quote-raw"><b>${esc(q.author)}</b> <span class="muted">${esc(q.meta)}</span>：${esc(q.quote)}</div>`).join('')}
    </details>
  `;
}

renderTop();
renderOverview();
const fTracks = [...new Set([
  ...(D.frontier?.external_entries || []).map(p => p.track || 'global'),
  ...(D.frontier?.events || []).map(e => e.track || 'global'),
])].sort();
$('#fr-track').innerHTML = '<option value="">全部课题</option>'
  + fTracks.map(t => `<option value="${esc(t)}">${esc(t)}</option>`).join('');
$$('[data-fi]').forEach(b => b.onclick = () => {
  fImpact = b.dataset.fi;
  $$('[data-fi]').forEach(x => x.classList.toggle('on', x === b));
  renderFrontier();
});
$('#fr-q').oninput = renderFrontier;
$('#fr-track').onchange = renderFrontier;
renderFrontier();
const projs = [...new Set(D.knowledge.map(k => k.project))].sort();
$('#kb-proj').innerHTML = '<option value="">全部课题</option>'
  + projs.map(p => `<option value="${esc(p)}">${esc(p)}</option>`).join('');
$$('[data-k]').forEach(b => b.onclick = () => {
  kbKind = b.dataset.k;
  $$('[data-k]').forEach(x => x.classList.toggle('on', x === b));
  renderKb();
});
$('#kb-q').oninput = renderKb;
$('#kb-proj').onchange = renderKb;
renderKb();
renderTree();
renderTaste();
setInterval(() => {
  $$('[data-eta-ts]').forEach(el => {
    const rem = Number(el.dataset.etaTs) - Date.now() / 1000;
    if (!Number.isFinite(rem)) return;
    el.textContent = rem <= 30
      ? '接近完工（刷新确认）'
      : (rem < 3600 ? `剩 ${Math.round(rem / 60)}m` : (rem < 86400 ? `剩 ${(rem / 3600).toFixed(1)}h` : `剩 ${(rem / 86400).toFixed(1)}d`));
  });
}, 30000);
"""


def render_hub_html(payload: dict) -> str:
    data_json = _safe_json_for_html(payload)
    return (
        "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'/>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'/>"
        "<title>一体化科研工作台</title>"
        f"<style>{_CSS}</style></head><body><div class='wrap'>"
        "<header class='topbar'>"
        "<div class='brand'>研</div>"
        "<div class='title-block'><h1 id='title'>一体化科研工作台</h1><div class='meta' id='meta'></div></div>"
        "<div class='top-actions'><span class='muted' style='font-size:12px'>快捷键：1–6 切页 · / 搜索</span>"
        "<button id='theme-btn' class='btn' type='button'>深色模式</button></div>"
        "</header>"
        "<div id='kpis' class='kpis'></div>"
        "<nav class='tabs'>"
        "<button class='tab on' data-tab='overview'>1 驾驶舱</button>"
        "<button class='tab' data-tab='frontier'>2 前沿与时间线 <span class='cnt' id='cnt-frontier'>0</span></button>"
        "<button class='tab' data-tab='compute'>3 算力与额度 <span class='cnt' id='cnt-compute'>0</span></button>"
        "<button class='tab' data-tab='kb'>4 资料库 <span class='cnt' id='cnt-kb'>0</span></button>"
        "<button class='tab' data-tab='tree'>5 研究树与论文 <span class='cnt' id='cnt-tree'>0</span></button>"
        "<button class='tab' data-tab='taste'>6 AI 科研准绳</button>"
        "</nav>"
        "<section id='pane-overview' class='pane'></section>"
        "<section id='pane-frontier' class='pane hide'>"
        "<div class='toolbar'>"
        "<input id='fr-q' type='search' placeholder='筛选前沿论文与 72h 时间线：arXiv ID、机制词、课题…'/>"
        "<select id='fr-track'></select>"
        "<div class='seg'>"
        "<button data-fi='all' class='on'>全部</button>"
        "<button data-fi='threat'>碰撞威胁</button>"
        "<button data-fi='dead_end'>已证伪禁区</button>"
        "<button data-fi='reuse'>直接复用</button>"
        "<button data-fi='anchor'>基准锚点</button>"
        "</div>"
        "</div>"
        "<div id='fr-body'></div>"
        "</section>"
        "<section id='pane-compute' class='pane hide'></section>"
        "<section id='pane-kb' class='pane hide'>"
        "<div class='toolbar'>"
        "<input id='kb-q' type='search' placeholder='全文搜索（按 / 聚焦）：反默认认知、原语、禁区、证据…'/>"
        "<select id='kb-proj'></select>"
        "<div class='seg'>"
        "<button data-k='all' class='on'>全部</button>"
        "<button data-k='anti'>反默认认知</button>"
        "<button data-k='primitive'>保留原语</button>"
        "<button data-k='dead_end'>避坑禁区</button>"
        "<button data-k='asset'>跨项目资产</button>"
        "</div>"
        "</div>"
        "<div id='kb-count' class='muted' style='font-size:12px;margin-bottom:10px'></div>"
        "<div id='kb-list'></div>"
        "</section>"
        "<section id='pane-tree' class='pane hide'></section>"
        "<section id='pane-taste' class='pane hide'></section>"
        f"</div><script id='hub-data' type='application/json'>{data_json}</script>"
        f"<script>{_JS}</script></body></html>\n"
    )
