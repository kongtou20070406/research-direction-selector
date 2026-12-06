"""HTML body and client-side JS templates for command center, knowledge, and program views."""

from pathlib import Path
import sys

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
from vault_html_assets import _search  # noqa: E402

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
const CC_ZH = {busy: "外部占用", unknown: "遥测缺失", cancelled: "已取消", canceled: "已取消", salvaged: "已抢救", fail: "失败", stale: "已失联"};
const CC_TONE = {busy: "warn", unknown: "mute", cancelled: "mute", canceled: "mute", salvaged: "warn", stale: "mute"};
const ccZh = s => { const k = String(s == null ? "" : s).toLowerCase(); return CC_ZH[k] || zh(s); };
const ccBadge = (s, fallbackTone) => {
  const k = String(s == null ? "" : s).toLowerCase();
  return badge(ccZh(s), CC_TONE[k] || fallbackTone || toneOf(s), s);
};
const rawLastJobName = G.last_job_name != null ? G.last_job_name : (G.name || "");
const rawLastJobSt = G.last_job_status != null ? G.last_job_status : (G.status || "");
const rawDevSt = String(pick(LG.status, G.status) || "");
const activeLocalJob = pick(LG.active_job, G.active_local_job) || (/^run/i.test(rawLastJobSt) && rawDevSt.toLowerCase() !== "idle" ? rawLastJobName : "") || "";
const lg = {
  device: pick(LG.name, G.device_name, G.gpu) || "",
  status: activeLocalJob && rawDevSt.toLowerCase() === "busy" ? "running" : rawDevSt,
  util: num(pick(LG.util_pct, G.util_pct)),
  memUsed: num(pick(LG.mem_used_mib, G.mem_used_mib)),
  memTotal: num(pick(LG.mem_total_mib, G.mem_total_mib)),
  temp: num(pick(LG.temp_c, G.temp_c)),
  job: activeLocalJob,
  queued: num(pick(LG.queued, G.queued_local_count)) || 0,
};
lg.known = !!(lg.device || lg.util != null || rawLastJobName || lg.job);
lg.memPct = lg.memUsed != null && lg.memTotal ? lg.memUsed / lg.memTotal * 100 : null;
const utilTone = v => v == null ? "mute" : v >= 90 ? "warn" : v >= 60 ? "info" : "ok";
const tempTone = v => v == null ? "mute" : v >= 86 ? "err" : v >= 78 ? "warn" : "ok";

/* jobs */
const isLocal = j => /local|本机|本地/i.test(`${j.account || ""} ${j.gpu || ""} ${j.source || ""} ${j.backend || ""}`);
const statusCat = s => {
  s = String(s || "").toLowerCase();
  if (/run|active|start/.test(s)) return "running";
  if (/queue|pend|wait|submit/.test(s)) return "queued";
  if (/fail|err|kill|abort|timeout|crash|cancel|salvag/.test(s)) return "failed";
  if (/done|finish|success|complet|^ok$/.test(s)) return "done";
  return "other";
};
const CAT_TONE = {running: "info", queued: "warn", done: "ok", failed: "err", other: "mute"};
const jobs = (C.jobs || []).map(j => Object.assign({}, j, {_local: isLocal(j), _cat: statusCat(j.status)}));
let injectedLocalRunning = 0;
if (lg.job && !jobs.some(j => j._local && j._cat === "running")) {
  jobs.unshift({id: "local", project: "本机", name: lg.job, status: "running", gpu: lg.device, account: "LOCAL", note: "来自本机 GPU 快照", _local: true, _cat: "running"});
  injectedLocalRunning = 1;
}
const runningN = jobs.filter(j => j._cat === "running").length;
const queuedN = jobs.filter(j => j._cat === "queued").length;
const runningTotal = C.running_total != null ? Math.max(runningN, (num(C.running_total) || 0) + injectedLocalRunning) : runningN;
const queuedTotal = C.queued_total != null ? (num(C.queued_total) || 0) : queuedN;
const jobsTotal = C.jobs_total != null ? (num(C.jobs_total) || 0) + injectedLocalRunning : jobs.length;
const jobsTruncated = Boolean(C.jobs_truncated) || jobsTotal > jobs.length;
const unmanagedN = (C.unmanaged_vms || []).length;
const localExternalBusy = (!lg.job && lg.status.toLowerCase() === "busy") ? 1 : 0;
const activeComputeN = runningTotal + unmanagedN + localExternalBusy;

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
$("#cnt-compute").textContent = String(activeComputeN);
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
const lgStatusLow = lg.status.toLowerCase();
$("#gpu-lock").innerHTML = lg.job
  ? badge("独占锁 · 已持有", "violet", "本机 GPU 由一个任务独占，避免并发爆显存")
  : lgStatusLow === "busy"
    ? badge("外部占用 · 暂不可提交", "warn", "检测到非 hub 进程正在占用本机显卡，调度准入会自动回避")
    : lgStatusLow === "unknown"
      ? badge("遥测缺失 · 状态未知", "mute", "未获取到实时 nvidia-smi 遥测")
      : (lg.known ? badge("锁空闲 · 可提交", "ok") : badge("未登记", "mute"));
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
  const last = rawLastJobName ? `${esc(rawLastJobName)} ${rawLastJobSt ? ccBadge(rawLastJobSt) : ""}${G.duration_s != null ? ` <span class="faint mono">${esc(fmt(G.duration_s, 0))}s</span>` : ""}` : "—";
  $("#gpu-body").innerHTML = `<div class="gauges">
      ${gauge("利用率", lg.util != null ? fmt(lg.util) : "—", lg.util != null ? "%" : "", lg.util || 0, utilTone(lg.util), lg.util != null && lg.util >= 90 ? "高负载" : "")}
      ${gauge("显存", memVal, lg.memUsed != null ? "GiB" : "", lg.memPct || 0, lg.memPct == null ? "mute" : lg.memPct >= 90 ? "err" : lg.memPct >= 75 ? "warn" : "info", memFoot)}
      ${gauge("温度", lg.temp != null ? fmt(lg.temp) : "—", lg.temp != null ? "°C" : "", lg.temp != null ? lg.temp : 0, tempTone(lg.temp), "")}
    </div>
    <dl class="kv">
      <dt>在跑任务</dt><dd>${lg.job ? `<b>${esc(lg.job)}</b> ${badge("运行中", "info")}` : '<span class="muted">无</span>'}</dd>
      <dt>本机排队</dt><dd>${lg.queued ? badge(`${lg.queued} 个等待`, "warn") : '<span class="muted">0</span>'}</dd>
      <dt>设备状态</dt><dd>${lg.status ? ccBadge(lg.status) : "—"}</dd>
      <dt>最近任务</dt><dd>${last}</dd>
      ${G.summary ? `<dt>摘要</dt><dd class="muted">${esc(G.summary)}</dd>` : ""}
      ${G.gpu && G.gpu !== lg.device ? `<dt>硬件快照</dt><dd class="mono">${esc(G.gpu)}</dd>` : ""}
      <dt>遥测更新</dt><dd class="mono muted">${esc(G.metrics_updated || C.updated || G.updated || "—")}</dd>
      ${rawLastJobName && G.last_run_updated && G.last_run_updated !== (G.metrics_updated || C.updated) ? `<dt>最近托管记录</dt><dd class="mono muted">${esc(G.last_run_updated)}</dd>` : ""}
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
    }).join("")}${(C.cooldowns && C.cooldowns.length) ? `<div style="margin-top:12px;padding-top:10px;border-top:1px solid var(--line);display:flex;flex-wrap:wrap;gap:6px;align-items:center"><span class="faint" style="font-size:11.5px">档位熔断冷却：</span>${C.cooldowns.map(cd => badge(`${cd.account}/${cd.gpu} 剩 ${Math.max(1, Math.ceil((num(cd.remaining_sec) || 0) / 60))}m (${cd.reason || "503"})`, "warn")).join("")}</div>` : ""}${(C.unmanaged_vms && C.unmanaged_vms.length) ? `<div style="margin-top:10px;padding-top:10px;border-top:1px solid var(--line);display:flex;flex-wrap:wrap;gap:6px;align-items:center"><span class="faint" style="font-size:11.5px">外部在跑实例：</span>${C.unmanaged_vms.map(v => badge(`${v.session} · ${v.account}/${v.gpu || "GPU"}`, "info")).join("")}</div>` : ""}${(C.orphans && C.orphans.length) ? `<div style="margin-top:10px;padding-top:10px;border-top:1px solid var(--line);display:flex;flex-wrap:wrap;gap:6px;align-items:center"><span class="faint" style="font-size:11.5px">孤儿计费告警：</span>${C.orphans.map(o => badge(`${o.endpoint || "?"} · ${o.account || "?"}/${String(o.hardware || "").toUpperCase()}`, "err")).join("")}</div>` : ""}`;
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
$("#job-count").textContent = jobsTruncated ? `${jobs.length} / ${jobsTotal}` : String(jobs.length);
function renderJobs() {
  const list = jobs.filter(j => {
    if (jSrc === "local" && !j._local) return false;
    if (jSrc === "colab" && j._local) return false;
    if (jSt !== "all" && j._cat !== jSt) return false;
    return matchQ(`${j.id} ${j.project} ${j.name} ${j.gpu} ${j.account} ${j.status} ${j.note || ""}`, jQuery);
  });
  const truncHint = jobsTruncated ? `（窗口截断，全库共 ${jobsTotal} 条）` : "";
  $("#job-shown").textContent = `显示 ${list.length} / ${jobs.length}${truncHint} · 运行 ${runningTotal} · 排队 ${queuedTotal}`;
  $("#job-tbody").innerHTML = list.length ? list.map(j => `<tr class="row">
    <td class="id">${hl(j.id, jQuery)}</td>
    <td>${j._local ? badge("LOCAL", "violet") : badge("Colab", "info")}</td>
    <td><b>${hl(j.project || "—", jQuery)}</b> <span class="faint">/</span> ${hl(j.name || "", jQuery)}</td>
    <td>${ccBadge(j.status, CAT_TONE[j._cat])}</td>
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

