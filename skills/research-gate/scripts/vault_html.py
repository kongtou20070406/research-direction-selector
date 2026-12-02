"""Render offline interactive HTML dashboards for Obsidian (html-viewer) and browsers (0 LLM tokens)."""

from __future__ import annotations

import html
import json
from pathlib import Path
from urllib.parse import quote


def obsidian_uri(vault_name: str, rel_path: str) -> str:
    """Build an obsidian://open URI when vault_name is set, else a relative path."""
    rel = rel_path.replace("\\", "/").lstrip("/")
    if not vault_name:
        return quote(rel, safe="/:._-")
    return f"obsidian://open?vault={quote(vault_name, safe='')}&file={quote(rel, safe='')}"


def _safe_json_script(payload: object) -> str:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return raw.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


_BASE_CSS = """
:root {
  color-scheme: light dark;
  --bg: #ffffff;
  --surface: #f7f8fa;
  --surface-2: #eff2f6;
  --text: #161b22;
  --muted: #57606a;
  --border: #d8dee4;
  --accent: #1d4ed8;
  --accent-soft: rgba(29, 78, 216, 0.10);
  --ok: #047857;
  --ok-soft: rgba(4, 120, 87, 0.12);
  --warn: #b45309;
  --warn-soft: rgba(180, 83, 9, 0.13);
  --err: #b91c1c;
  --err-soft: rgba(185, 28, 28, 0.12);
  --purple: #6d28d9;
  --purple-soft: rgba(109, 40, 217, 0.12);
  --radius: 10px;
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg: #111418;
    --surface: #181d24;
    --surface-2: #202731;
    --text: #e6edf3;
    --muted: #8b949e;
    --border: #2f3845;
    --accent: #60a5fa;
    --accent-soft: rgba(96, 165, 250, 0.15);
    --ok: #34d399;
    --ok-soft: rgba(52, 211, 153, 0.15);
    --warn: #fbbf24;
    --warn-soft: rgba(251, 191, 36, 0.15);
    --err: #f87171;
    --err-soft: rgba(248, 113, 113, 0.16);
    --purple: #a78bfa;
    --purple-soft: rgba(167, 139, 250, 0.15);
  }
}
* { box-sizing: border-box; }
body {
  margin: 0;
  padding: 20px 18px 40px;
  background: var(--bg);
  color: var(--text);
  font: 14px/1.55 system-ui, -apple-system, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
}
.wrap { max-width: 1180px; margin: 0 auto; }
header.top {
  display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between;
  gap: 10px; margin-bottom: 16px; padding-bottom: 12px; border-bottom: 1px solid var(--border);
}
header.top h1 { margin: 0; font-size: 21px; font-weight: 700; letter-spacing: -0.01em; }
.meta { color: var(--muted); font-size: 12.5px; display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }
.kpis { display: grid; grid-template-columns: repeat(auto-fit, minmax(175px, 1fr)); gap: 10px; margin-bottom: 16px; }
.kpi {
  background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius);
  padding: 11px 13px;
}
.kpi.clickable { cursor: pointer; transition: border-color .15s, transform .1s; }
.kpi.clickable:hover { border-color: var(--accent); }
.kpi.active { border-color: var(--accent); box-shadow: 0 0 0 1px var(--accent); }
.kpi-label { font-size: 12px; color: var(--muted); }
.kpi-val { font-size: 20px; font-weight: 700; margin: 2px 0; line-height: 1.25; }
.kpi-sub { font-size: 11.5px; color: var(--muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.tabs { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 14px; border-bottom: 1px solid var(--border); padding-bottom: 8px; }
.tab-btn {
  appearance: none; border: 1px solid var(--border); background: var(--surface); color: var(--text);
  padding: 6px 14px; border-radius: 8px; font: inherit; font-size: 13px; font-weight: 600; cursor: pointer;
}
.tab-btn:hover { border-color: var(--accent); }
.tab-btn.active { background: var(--accent); color: #fff; border-color: var(--accent); }
.panel { display: none; }
.panel.active { display: block; }
.card {
  background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius);
  padding: 14px 16px; margin-bottom: 14px;
}
.card h2 { margin: 0 0 10px; font-size: 15px; font-weight: 700; display: flex; align-items: center; gap: 8px; }
.toolbar { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-bottom: 10px; }
input[type="search"], select {
  background: var(--bg); color: var(--text); border: 1px solid var(--border);
  border-radius: 8px; padding: 6px 10px; font: inherit; font-size: 13px;
}
input[type="search"] { min-width: 240px; flex: 1 1 240px; }
.pill-btn {
  appearance: none; border: 1px solid var(--border); background: var(--bg); color: var(--text);
  border-radius: 999px; padding: 4px 11px; font: inherit; font-size: 12px; cursor: pointer;
}
.pill-btn.active { background: var(--accent-soft); border-color: var(--accent); color: var(--accent); font-weight: 600; }
.badge {
  display: inline-block; padding: 1px 8px; border-radius: 999px; font-size: 11.5px; font-weight: 600;
  border: 1px solid transparent; white-space: nowrap;
}
.b-ok { background: var(--ok-soft); color: var(--ok); }
.b-warn { background: var(--warn-soft); color: var(--warn); }
.b-err { background: var(--err-soft); color: var(--err); }
.b-info { background: var(--accent-soft); color: var(--accent); }
.b-purple { background: var(--purple-soft); color: var(--purple); }
.b-muted { background: var(--surface-2); color: var(--muted); border-color: var(--border); }
a { color: var(--accent); text-decoration: none; }
a:hover { text-decoration: underline; }
.btn-link {
  display: inline-block; padding: 2px 8px; border-radius: 6px; font-size: 12px;
  background: var(--surface-2); border: 1px solid var(--border); color: var(--text); margin: 1px 4px 1px 0;
}
.btn-link:hover { border-color: var(--accent); color: var(--accent); text-decoration: none; }
.table-wrap { width: 100%; overflow-x: auto; }
table { width: 100%; border-collapse: collapse; font-size: 13px; }
th, td { border-bottom: 1px solid var(--border); padding: 8px 9px; text-align: left; vertical-align: top; }
th { font-size: 12px; color: var(--muted); font-weight: 600; white-space: nowrap; }
tr:last-child td { border-bottom: none; }
tr.expandable { cursor: pointer; }
tr.expandable:hover td { background: var(--surface-2); }
tr.detail-row td { background: var(--bg); padding: 10px 14px; font-size: 12.5px; }
tr.inactive { opacity: 0.62; }
.pbar { background: var(--surface-2); border-radius: 999px; height: 7px; overflow: hidden; min-width: 72px; margin-top: 4px; }
.pfill { height: 100%; background: var(--accent); border-radius: 999px; }
.pfill.warn { background: var(--warn); }
.pfill.err { background: var(--err); }
.pfill.ok { background: var(--ok); }
.action-list { list-style: none; padding: 0; margin: 0; display: flex; flex-direction: column; gap: 7px; }
.action-item {
  display: flex; align-items: flex-start; gap: 8px; padding: 8px 10px;
  border-radius: 8px; background: var(--bg); border: 1px solid var(--border); font-size: 13px;
}
.action-item.err { border-left: 3px solid var(--err); }
.action-item.warn { border-left: 3px solid var(--warn); }
.action-item.ok { border-left: 3px solid var(--ok); }
.muted { color: var(--muted); }
.mono { font-family: ui-monospace, SFMono-Regular, Consolas, Menlo, monospace; font-size: 12px; }
.empty { color: var(--muted); font-size: 13px; padding: 8px 0; }
details summary { cursor: pointer; font-weight: 600; font-size: 13.5px; }
.tag { display: inline-block; padding: 1px 6px; margin: 1px 4px 1px 0; border-radius: 5px; font-size: 11px; background: var(--surface-2); color: var(--muted); }
"""


def render_command_center_html(snapshot: dict) -> str:
    """Render the unified multi-tab HTML research command center."""
    title = html.escape(str(snapshot.get("title") or "科研指挥台"))
    data_blob = _safe_json_script(snapshot)
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>{title}</title>
<style>{_BASE_CSS}</style>
</head>
<body>
<div class="wrap">
  <header class="top">
    <h1 id="page-title">{title}</h1>
    <div class="meta" id="page-meta"></div>
  </header>

  <section class="kpis" id="kpi-row"></section>

  <nav class="tabs" role="tablist">
    <button class="tab-btn active" data-tab="overview" type="button">今日总览与待拍板</button>
    <button class="tab-btn" data-tab="colab" type="button">Colab 算力与任务池</button>
    <button class="tab-btn" data-tab="map" type="button">项目与知识库地图</button>
  </nav>

  <section class="panel active" id="tab-overview">
    <div class="card">
      <h2>今日待拍板 <span class="badge b-muted" id="action-count">0</span></h2>
      <ul class="action-list" id="action-list"></ul>
    </div>

    <div class="card">
      <h2>在研论文与项目 <span class="badge b-info" id="research-count">0</span></h2>
      <div class="toolbar">
        <input type="search" id="proj-search" placeholder="筛选项目名、状态、关键词..."/>
        <button class="pill-btn active" data-pfilter="all" type="button">全部</button>
        <button class="pill-btn" data-pfilter="active" type="button">活跃</button>
        <button class="pill-btn" data-pfilter="alert" type="button">有门禁/待办</button>
      </div>
      <div class="table-wrap">
        <table>
          <thead><tr><th>项目</th><th>模式</th><th>进展与门禁</th><th>最新 PDF</th><th>文档入口</th></tr></thead>
          <tbody id="research-tbody"></tbody>
        </table>
      </div>
    </div>

    <div class="card" id="tools-card" style="display:none">
      <h2>科研工具与基础设施 <span class="badge b-purple" id="tool-count">0</span></h2>
      <div class="table-wrap">
        <table>
          <thead><tr><th>工具</th><th>定位</th><th>最新动态</th><th>仓库</th></tr></thead>
          <tbody id="tool-tbody"></tbody>
        </table>
      </div>
    </div>

    <div class="card" id="ref-card" style="display:none">
      <details>
        <summary>外部参考资料（非本项目） <span class="badge b-muted" id="ref-count">0</span></summary>
        <div class="table-wrap" style="margin-top:10px">
          <table>
            <thead><tr><th>来源</th><th>说明</th><th>参考目录</th></tr></thead>
            <tbody id="ref-tbody"></tbody>
          </table>
        </div>
      </details>
    </div>
  </section>

  <section class="panel" id="tab-colab">
    <div class="card">
      <h2>账号额度与容量 <span class="badge b-info" id="colab-updated"></span></h2>
      <div class="table-wrap">
        <table>
          <thead><tr><th>账号</th><th>角色</th><th>在跑实例</th><th>剩余额度</th><th>消耗速率</th><th>预计可用</th></tr></thead>
          <tbody id="colab-acc-tbody"></tbody>
        </table>
      </div>
    </div>

    <div class="card">
      <h2>高卡热持有租约 <span class="badge b-purple" id="lease-count">0</span></h2>
      <div class="table-wrap">
        <table>
          <thead><tr><th>Session</th><th>账号</th><th>GPU</th><th>状态</th><th>活跃任务</th></tr></thead>
          <tbody id="colab-lease-tbody"></tbody>
        </table>
      </div>
    </div>

    <div class="card">
      <h2>任务队列与历史 <span class="badge b-muted" id="job-count">0</span></h2>
      <div class="toolbar">
        <input type="search" id="job-search" placeholder="筛选任务 ID、项目、GPU、账号..."/>
        <button class="pill-btn active" data-jfilter="all" type="button">全部</button>
        <button class="pill-btn" data-jfilter="ongoing" type="button">运行/排队</button>
        <button class="pill-btn" data-jfilter="done" type="button">近期结束</button>
      </div>
      <div class="table-wrap">
        <table>
          <thead><tr><th>ID</th><th>项目 / 任务</th><th>状态</th><th>GPU</th><th>账号</th><th>摘要</th></tr></thead>
          <tbody id="colab-job-tbody"></tbody>
        </table>
      </div>
    </div>
  </section>

  <section class="panel" id="tab-map">
    <div class="card">
      <h2>快捷入口</h2>
      <div id="quick-links"></div>
    </div>
    <div class="card">
      <h2>全量项目与知识库映射</h2>
      <div class="table-wrap">
        <table>
          <thead><tr><th>名称</th><th>分类</th><th>状态</th><th>知识库条目</th><th>本地路径</th><th>文档库</th></tr></thead>
          <tbody id="map-tbody"></tbody>
        </table>
      </div>
    </div>
  </section>
</div>

<script id="rds-data" type="application/json">{data_blob}</script>
<script>
(function() {{
  const D = JSON.parse(document.getElementById("rds-data").textContent);
  const esc = s => String(s == null ? "" : s).replace(/[&<>"']/g, c => ({{"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}})[c]);
  const obsUrl = rel => {{
    if (!rel) return "";
    if (/^(https?:|file:|obsidian:)/i.test(rel)) return rel;
    if (D.vault_name) return "obsidian://open?vault=" + encodeURIComponent(D.vault_name) + "&file=" + encodeURIComponent(rel);
    return encodeURI(rel);
  }};
  const linkBtn = (rel, label, cls) => rel ? `<a class="${{cls || 'btn-link'}}" href="${{esc(obsUrl(rel))}}">${{esc(label)}}</a>` : "";

  const meta = [`更新 ${{esc(D.generated_at || D.today)}}`];
  if (D.sync_link) meta.push(`同步 <a href="${{esc(obsUrl(D.sync_link))}}">${{esc(D.sync)}}</a>`);
  else meta.push(`同步 ${{esc(D.sync)}}`);
  if (D.knowledge_browser_rel) meta.push(linkBtn(D.knowledge_browser_rel, "打开知识库浏览器"));
  document.getElementById("page-meta").innerHTML = meta.join(" · ");

  const colab = D.colab || {{}};
  const gpu = D.gpu || {{}};
  const gpuVal = gpu.name ? `${{gpu.name}} (${{gpu.status || "ok"}})` : "空闲 / 未登记";
  const gpuSub = gpu.gpu || gpu.summary || (gpu.updated ? "更新 " + gpu.updated : "无在跑本地任务");
  const kpis = [
    {{ label: "在研项目", val: `${{(D.research_projects || []).length}}`, sub: `工具底座 ${{(D.tool_projects || []).length}} · 外部参考 ${{(D.reference_projects || []).length}}` }},
    {{ label: "知识库有效条目", val: `${{D.knowledge_total || 0}}`, sub: D.knowledge_breakdown || "暂无条目", href: D.knowledge_browser_rel }},
    {{ label: "Colab 算力池", val: colab.total_cu != null ? `${{Number(colab.total_cu).toFixed(1)}} CU` : (colab.banner_cu || "—"), sub: `活跃实例 ${{colab.active_vms ?? "—"}} · 排队 ${{colab.queued ?? 0}}`, tab: "colab" }},
    {{ label: "本机 GPU", val: gpuVal, sub: gpuSub }},
    {{ label: "今日待拍板", val: `${{(D.actions || []).length}}`, sub: (D.actions || []).length ? "点击下方列表核对" : "当前无阻塞事项", tone: (D.actions || []).some(a => a.level === "err") ? "var(--err)" : ((D.actions || []).length ? "var(--warn)" : "var(--ok)") }},
  ];
  document.getElementById("kpi-row").innerHTML = kpis.map((k, idx) => `
    <div class="kpi ${{(k.href || k.tab) ? 'clickable' : ''}}" data-kidx="${{idx}}">
      <div class="kpi-label">${{esc(k.label)}}</div>
      <div class="kpi-val" style="${{k.tone ? 'color:' + k.tone : ''}}">${{esc(k.val)}}</div>
      <div class="kpi-sub" title="${{esc(k.sub)}}">${{esc(k.sub)}}</div>
    </div>`).join("");
  document.querySelectorAll(".kpi.clickable").forEach(el => {{
    el.addEventListener("click", () => {{
      const k = kpis[Number(el.dataset.kidx)];
      if (k.tab) switchTab(k.tab);
      else if (k.href) window.location.href = obsUrl(k.href);
    }});
  }});

  function switchTab(name) {{
    document.querySelectorAll(".tab-btn").forEach(b => b.classList.toggle("active", b.dataset.tab === name));
    document.querySelectorAll(".panel").forEach(p => p.classList.toggle("active", p.id === "tab-" + name));
  }}
  document.querySelectorAll(".tab-btn").forEach(b => b.addEventListener("click", () => switchTab(b.dataset.tab)));

  const actions = D.actions || [];
  document.getElementById("action-count").textContent = String(actions.length);
  document.getElementById("action-list").innerHTML = actions.length
    ? actions.map(a => `<li class="action-item ${{esc(a.level || 'warn')}}">
        <span class="badge ${{a.level === 'err' ? 'b-err' : 'b-warn'}}">${{a.level === 'err' ? '阻塞' : '待定'}}</span>
        <div>${{esc(a.text)}} ${{a.link_rel ? linkBtn(a.link_rel, a.link_label || '查看') : ''}}</div>
      </li>`).join("")
    : `<li class="action-item ok"><span class="badge b-ok">正常</span><div>暂无已记录的待拍板事项。</div></li>`;

  let pFilter = "all", pQuery = "";
  const research = D.research_projects || [];
  document.getElementById("research-count").textContent = String(research.length);
  function renderResearch() {{
    const q = pQuery.trim().toLowerCase();
    const list = research.filter(p => {{
      if (pFilter === "active" && p.status !== "active") return false;
      if (pFilter === "alert" && !(p.err_count > 0 || p.has_alert)) return false;
      if (!q) return true;
      return `${{p.name}} ${{p.description || ''}} ${{p.progress || ''}} ${{p.mode || ''}}`.toLowerCase().includes(q);
    }});
    document.getElementById("research-tbody").innerHTML = list.length ? list.map(p => {{
      const pdfs = (p.pdfs || []).map(x => linkBtn(x.rel, x.label)).join("") || '<span class="muted">—</span>';
      const docs = [
        p.overview_rel ? linkBtn(p.overview_rel, p.library || "总览") : "",
        p.panel_rel ? linkBtn(p.panel_rel, "进展面板") : "",
      ].filter(Boolean).join("") || '<span class="muted">—</span>';
      const stCls = p.err_count > 0 ? "b-err" : (p.status === "paused" ? "b-muted" : "b-ok");
      const modeBadge = `<span class="badge ${{stCls}}">${{esc(p.mode || "research")}}</span>` +
        (p.deadline ? `<div class="muted" style="font-size:11.5px;margin-top:3px">DDL ${{esc(p.deadline)}}</div>` : "");
      return `<tr>
        <td><strong>${{esc(p.name)}}</strong>${{p.description ? `<div class="muted" style="font-size:12px">${{esc(p.description)}}</div>` : ""}}</td>
        <td>${{modeBadge}}</td>
        <td>${{esc(p.progress || "—")}}</td>
        <td>${{pdfs}}</td>
        <td>${{docs}}</td>
      </tr>`;
    }}).join("") : `<tr><td colspan="5" class="empty">没有匹配的在研项目。</td></tr>`;
  }}
  renderResearch();
  document.getElementById("proj-search").addEventListener("input", e => {{ pQuery = e.target.value; renderResearch(); }});
  document.querySelectorAll("[data-pfilter]").forEach(b => b.addEventListener("click", () => {{
    pFilter = b.dataset.pfilter;
    document.querySelectorAll("[data-pfilter]").forEach(x => x.classList.toggle("active", x === b));
    renderResearch();
  }}));

  const tools = D.tool_projects || [];
  if (tools.length) {{
    document.getElementById("tools-card").style.display = "block";
    document.getElementById("tool-count").textContent = String(tools.length);
    document.getElementById("tool-tbody").innerHTML = tools.map(t => `<tr>
      <td><strong>${{esc(t.name)}}</strong></td>
      <td>${{esc(t.description || "科研基础设施")}}</td>
      <td class="mono">${{esc(t.progress || "—")}}</td>
      <td>${{t.root_uri ? `<a class="btn-link" href="${{esc(t.root_uri)}}">打开目录</a>` : '<span class="muted">—</span>'}}</td>
    </tr>`).join("");
  }}

  const refs = D.reference_projects || [];
  if (refs.length) {{
    document.getElementById("ref-card").style.display = "block";
    document.getElementById("ref-count").textContent = String(refs.length);
    document.getElementById("ref-tbody").innerHTML = refs.map(r => `<tr>
      <td><strong>${{esc(r.name)}}</strong></td>
      <td>${{esc(r.description || "外部参考资料")}}</td>
      <td>${{r.overview_rel ? linkBtn(r.overview_rel, r.library || "查看笔记") : '<span class="muted">—</span>'}}</td>
    </tr>`).join("");
  }}

  // Tab 2: Colab
  document.getElementById("colab-updated").textContent = colab.updated ? `更新 ${{colab.updated}}` : "尚无实时快照";
  const accs = colab.accounts || [];
  const cap = colab.cap || 5;
  document.getElementById("colab-acc-tbody").innerHTML = accs.length ? accs.map(a => {{
    const used = Number(a.vms || 0);
    const pct = Math.min(100, Math.round(used / Math.max(1, cap) * 100));
    const fillCls = pct >= 100 ? "err" : (pct >= 80 ? "warn" : "ok");
    return `<tr>
      <td class="mono"><strong>${{esc(a.name)}}</strong></td>
      <td><span class="badge ${{a.primary ? 'b-info' : 'b-muted'}}">${{a.primary ? '主号' : '备号'}}</span></td>
      <td>${{used}}/${{cap}}<div class="pbar"><div class="pfill ${{fillCls}}" style="width:${{pct}}%"></div></div></td>
      <td class="mono">${{a.balance != null ? Number(a.balance).toFixed(2) + ' CU' : '—'}}</td>
      <td class="mono">${{a.rate != null ? Number(a.rate).toFixed(2) + '/hr' : '—'}}</td>
      <td class="mono">${{esc(a.hours || '—')}}</td>
    </tr>`;
  }}).join("") : `<tr><td colspan="6" class="empty">暂无 Colab 账号快照（运行 <code>colab_hub.py status</code> 刷新）。</td></tr>`;

  const leases = colab.leases || [];
  document.getElementById("lease-count").textContent = String(leases.length);
  document.getElementById("colab-lease-tbody").innerHTML = leases.length ? leases.map(l => `<tr>
    <td class="mono">${{esc(l.session)}}</td>
    <td class="mono">${{esc(l.account)}}</td>
    <td><span class="badge b-purple">${{esc(l.gpu)}}</span></td>
    <td>${{esc(l.label)}}</td>
    <td>${{esc(l.active_jobs)}}</td>
  </tr>`).join("") : `<tr><td colspan="5" class="empty">当前无高卡热持有租约。</td></tr>`;

  let jFilter = "all", jQuery = "";
  const jobs = colab.jobs || [];
  document.getElementById("job-count").textContent = String(jobs.length);
  function renderJobs() {{
    const q = jQuery.trim().toLowerCase();
    const list = jobs.filter(j => {{
      const ongoing = j.status === "running" || j.status === "queued";
      if (jFilter === "ongoing" && !ongoing) return false;
      if (jFilter === "done" && ongoing) return false;
      if (!q) return true;
      return `${{j.id}} ${{j.project}} ${{j.name}} ${{j.gpu}} ${{j.account}} ${{j.status}}`.toLowerCase().includes(q);
    }});
    document.getElementById("colab-job-tbody").innerHTML = list.length ? list.map(j => {{
      const cls = j.status === "running" ? "b-info" : (j.status === "queued" ? "b-warn" : (j.status === "done" ? "b-ok" : "b-err"));
      return `<tr>
        <td class="mono">${{esc(j.id)}}</td>
        <td><strong>${{esc(j.project)}}</strong> / ${{esc(j.name)}}</td>
        <td><span class="badge ${{cls}}">${{esc(j.status)}}</span></td>
        <td class="mono">${{esc(j.gpu || '—')}}</td>
        <td class="mono">${{esc(j.account || '—')}}</td>
        <td class="muted">${{esc(j.note || '')}}</td>
      </tr>`;
    }}).join("") : `<tr><td colspan="6" class="empty">暂无匹配任务。</td></tr>`;
  }}
  renderJobs();
  document.getElementById("job-search").addEventListener("input", e => {{ jQuery = e.target.value; renderJobs(); }});
  document.querySelectorAll("[data-jfilter]").forEach(b => b.addEventListener("click", () => {{
    jFilter = b.dataset.jfilter;
    document.querySelectorAll("[data-jfilter]").forEach(x => x.classList.toggle("active", x === b));
    renderJobs();
  }}));

  // Tab 3: Map
  const qLinks = (D.quick_links || []).map(x => linkBtn(x.rel, x.label)).join("");
  document.getElementById("quick-links").innerHTML = qLinks || '<span class="muted">暂无快捷入口</span>';
  const allProjects = [
    ...research.map(p => ({{...p, group: "在研项目"}})),
    ...tools.map(p => ({{...p, group: "工具底座"}})),
    ...refs.map(p => ({{...p, group: "外部参考"}})),
  ];
  document.getElementById("map-tbody").innerHTML = allProjects.map(p => `<tr>
    <td><strong>${{esc(p.name)}}</strong></td>
    <td><span class="badge ${{p.group === '在研项目' ? 'b-info' : (p.group === '工具底座' ? 'b-purple' : 'b-muted')}}">${{esc(p.group)}}</span></td>
    <td>${{esc(p.status || 'active')}}</td>
    <td>${{p.kb_count != null ? esc(p.kb_count) : '0'}}</td>
    <td class="mono">${{p.root ? (p.root_uri ? `<a href="${{esc(p.root_uri)}}">${{esc(p.root)}}</a>` : esc(p.root)) : '—'}}</td>
    <td>${{p.overview_rel ? linkBtn(p.overview_rel, p.library || '打开') : '—'}}</td>
  </tr>`).join("");
}})();
</script>
</body>
</html>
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
    for e in entries:
        proj = str(e.get("_project") or "未注明")
        proj_set.add(proj)
        pinfo = projects.get(proj, {}) if isinstance(projects.get(proj), dict) else {}
        role = str(pinfo.get("role") or ("research" if proj in projects else "external"))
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
        "entries": rows,
    }
    data_blob = _safe_json_script(payload)
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>知识库浏览器</title>
<style>{_BASE_CSS}</style>
</head>
<body>
<div class="wrap">
  <header class="top">
    <h1>跨项目知识库浏览器</h1>
    <div class="meta">
      <span>更新 {html.escape(today)}</span>
      <a class="btn-link" id="back-dash" href="#">返回科研指挥台</a>
    </div>
  </header>

  <section class="kpis" id="kb-kpis"></section>

  <div class="card">
    <div class="toolbar">
      <input type="search" id="kb-search" placeholder="搜索编号、结论、适用范围、标签、证据..."/>
      <select id="kb-proj"><option value="">全部来源</option></select>
      <label style="font-size:13px;display:flex;align-items:center;gap:5px;cursor:pointer">
        <input type="checkbox" id="kb-inactive"/> 显示已取代/撤回条目
      </label>
      <span class="muted" id="kb-shown" style="font-size:12.5px;margin-left:auto"></span>
    </div>
    <div class="table-wrap">
      <table>
        <thead><tr><th style="width:76px">编号</th><th style="width:94px">类型</th><th style="width:128px">来源</th><th>结论（点击行展开证据与原子笔记）</th><th style="width:96px">日期</th></tr></thead>
        <tbody id="kb-tbody"></tbody>
      </table>
    </div>
  </div>
</div>

<script id="kb-data" type="application/json">{data_blob}</script>
<script>
(function() {{
  const D = JSON.parse(document.getElementById("kb-data").textContent);
  const esc = s => String(s == null ? "" : s).replace(/[&<>"']/g, c => ({{"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}})[c]);
  const obsUrl = rel => {{
    if (!rel) return "";
    if (/^(https?:|file:|obsidian:)/i.test(rel)) return rel;
    if (D.vault_name) return "obsidian://open?vault=" + encodeURIComponent(D.vault_name) + "&file=" + encodeURIComponent(rel);
    return encodeURI(rel);
  }};
  const back = document.getElementById("back-dash");
  if (D.dashboard_rel) back.href = obsUrl(D.dashboard_rel);
  else back.style.display = "none";

  const activeEntries = D.entries.filter(e => e.status === "active");
  const kinds = [
    ["", "全部有效", activeEntries.length, ""],
    ["primitive", "保留的原语", activeEntries.filter(e => e.kind === "primitive").length, "var(--ok)"],
    ["dead_end", "排除的做法（禁区）", activeEntries.filter(e => e.kind === "dead_end").length, "var(--err)"],
    ["asset", "跨项目资产", activeEntries.filter(e => e.kind === "asset").length, "var(--accent)"],
    ["practice", "外部实践", activeEntries.filter(e => e.kind === "practice").length, "var(--purple)"],
  ];
  let kindFilter = "", projFilter = "", query = "", showInactive = false;
  const expanded = new Set();

  function renderKpis() {{
    document.getElementById("kb-kpis").innerHTML = kinds.map(([k, label, n, color]) => `
      <div class="kpi clickable ${{kindFilter === k ? 'active' : ''}}" data-kind="${{esc(k)}}">
        <div class="kpi-label">${{esc(label)}}</div>
        <div class="kpi-val" style="${{color ? 'color:' + color : ''}}">${{n}}</div>
        <div class="kpi-sub">${{k ? '点击仅看此类' : '含 ' + (D.entries.length - activeEntries.length) + ' 条历史归档'}}</div>
      </div>`).join("");
    document.querySelectorAll("#kb-kpis .kpi").forEach(el => el.addEventListener("click", () => {{
      kindFilter = el.dataset.kind;
      renderKpis();
      renderTable();
    }}));
  }}

  const sel = document.getElementById("kb-proj");
  D.projects.forEach(p => {{
    const opt = document.createElement("option");
    opt.value = p;
    opt.textContent = p;
    sel.appendChild(opt);
  }});

  function renderTable() {{
    const q = query.trim().toLowerCase();
    const list = D.entries.filter(e => {{
      if (!showInactive && e.status !== "active") return false;
      if (kindFilter && e.kind !== kindFilter) return false;
      if (projFilter && e.project !== projFilter) return false;
      if (!q) return true;
      const hay = `${{e.id}} ${{e.project}} ${{e.statement}} ${{e.scope}} ${{(e.tags||[]).join(' ')}} ${{(e.evidence||[]).map(x=>x.label).join(' ')}}`.toLowerCase();
      return hay.includes(q);
    }}).sort((a, b) => (b.date || "").localeCompare(a.date || "") || b.id.localeCompare(a.id));

    document.getElementById("kb-shown").textContent = `显示 ${{list.length}} / ${{D.entries.length}} 条`;
    const htmlRows = [];
    list.forEach(e => {{
      const key = `${{e.project}}::${{e.id}}`;
      const isOpen = expanded.has(key);
      const roleTag = e.role === "reference" || e.role === "external" ? ' <span class="badge b-muted">外部参考</span>' : '';
      const stTag = e.status !== "active" ? ` <span class="badge b-muted">${{esc(e.status)}}</span>` : '';
      htmlRows.push(`<tr class="expandable ${{e.status !== 'active' ? 'inactive' : ''}}" data-key="${{esc(key)}}">
        <td class="mono"><strong>${{esc(e.id)}}</strong></td>
        <td><span class="badge ${{esc(e.kind_cls)}}">${{esc(e.kind_label)}}</span></td>
        <td>${{esc(e.project)}}${{roleTag}}</td>
        <td>${{esc(e.statement)}}${{stTag}}<div class="muted" style="font-size:12px;margin-top:2px">适用范围：${{esc(e.scope)}}</div></td>
        <td class="mono">${{esc(e.date)}}</td>
      </tr>`);
      if (isOpen) {{
        const evHtml = (e.evidence || []).map(ev => ev.href
          ? `<a class="btn-link" href="${{esc(ev.href)}}">${{esc(ev.label)}}</a>`
          : `<span class="tag mono">${{esc(ev.label)}}</span>`).join("");
        const tagsHtml = (e.tags || []).map(t => `<span class="tag">#${{esc(t)}}</span>`).join("");
        const noteBtn = e.note_rel ? `<a class="btn-link" href="${{esc(obsUrl(e.note_rel))}}">打开原子 MD 笔记</a>` : "";
        const sup = e.superseded_by ? `<div><strong>已被取代：</strong>${{esc(e.superseded_by)}}</div>` : "";
        htmlRows.push(`<tr class="detail-row"><td colspan="5">
          <div style="margin-bottom:6px">${{noteBtn}} <span class="muted mono">登记文件：${{esc(e.registry)}}</span></div>
          <div><strong>证据：</strong>${{evHtml || '—'}}</div>
          ${{sup}}
          ${{tagsHtml ? `<div style="margin-top:6px">${{tagsHtml}}</div>` : ''}}
        </td></tr>`);
      }}
    }});
    document.getElementById("kb-tbody").innerHTML = htmlRows.length
      ? htmlRows.join("")
      : `<tr><td colspan="5" class="empty">没有符合条件的条目。</td></tr>`;
    document.querySelectorAll("tr.expandable").forEach(tr => tr.addEventListener("click", () => {{
      const k = tr.dataset.key;
      if (expanded.has(k)) expanded.delete(k); else expanded.add(k);
      renderTable();
    }}));
  }}

  document.getElementById("kb-search").addEventListener("input", e => {{ query = e.target.value; renderTable(); }});
  sel.addEventListener("change", e => {{ projFilter = e.target.value; renderTable(); }});
  document.getElementById("kb-inactive").addEventListener("change", e => {{ showInactive = e.target.checked; renderTable(); }});
  renderKpis();
  renderTable();
}})();
</script>
</body>
</html>
"""
