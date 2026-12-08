"""All-in-one offline local Research Hub webpage (`rds hub`).

Replaces 9 fragmented HTML/Obsidian dashboard generators with one compact
collector + single-file 4-tab local web app (0 LLM tokens, zero external assets):
  1. Overview & Compute  (active projects, deadlines, focus, local GPU + Colab hub)
  2. Knowledge Base      (un-truncated search/filter over all *.jsonl + anti-default insights)
  3. Programs & Papers   (program.json propositions, claims, RESULTS.json & PDFs)
  4. Taste Constitution  (verbatim primary-source epistemology aphorisms)
"""

from __future__ import annotations

import argparse
from contextlib import closing
import datetime as _dt
import html as _html
import json
import os
import re
import sqlite3
import subprocess
import sys
import webbrowser
from pathlib import Path

sys.dont_write_bytecode = True

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
for _p in (str(HERE), str(SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import ops_common  # noqa: E402
import rds_profile  # noqa: E402
import rds_taste  # noqa: E402

PAGE_HTML = "00-科研指挥台.html"
IGNORED_JSONL = {"总览刷新记录.jsonl"}
_ANTI_DEFAULT_RE = re.compile(r"反默认认知|默认直觉|counter[- ]?intuition|anti[- ]?default", re.I)
_FOCUS_RE = re.compile(r"^\s*-\s*(?:当前主攻|Current Focus)[:：]\s*(.+)$", re.M)


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return ""


def _read_json(path: Path, default):
    txt = _read_text(path).strip()
    if not txt:
        return default
    try:
        return json.loads(txt)
    except ValueError:
        return default


def _first_meaningful_line(path: Path, limit: int = 160) -> str:
    txt = _read_text(path)
    m = _FOCUS_RE.search(txt)
    if m:
        return m.group(1).strip()[:limit]
    for raw in txt.splitlines():
        s = raw.strip().lstrip("#>-* ").strip()
        if len(s) >= 8 and not s.startswith(("<!--", "---")):
            return s[:limit]
    return ""


def _str_list(val) -> list[str]:
    if isinstance(val, list):
        return [str(x).strip() for x in val if x is not None and str(x).strip()]
    return [val.strip()] if isinstance(val, str) and val.strip() else []


def _resolve_root(vault: Path, raw: str | None) -> Path | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    p = Path(raw.strip())
    if not p.is_absolute():
        p = (vault / p).resolve()
    return p if p.exists() else None


def _collect_projects(vault: Path, data_dir: Path, today: _dt.date) -> tuple[list[dict], list[dict]]:
    raw_reg = _read_json(data_dir / "项目.json", {})
    if not isinstance(raw_reg, dict):
        raw_reg = _read_json(data_dir / "projects.json", {})
    if not isinstance(raw_reg, dict):
        raw_reg = {}

    projects: list[dict] = []
    programs: list[dict] = []
    seen_prog: dict[Path, dict] = {}
    for name, cfg in raw_reg.items():
        if not isinstance(cfg, dict):
            continue
        status = str(cfg.get("status") or "active").lower()
        role = str(cfg.get("role") or "research").lower()
        root = _resolve_root(vault, cfg.get("root"))
        ddl = str(cfg.get("deadline") or "").strip()
        days_left: int | None = None
        if ddl:
            try:
                days_left = (_dt.date.fromisoformat(ddl) - today).days
            except ValueError:
                days_left = None

        focus = ""
        goal_hint = ""
        papers: list[dict] = []
        results_summary: dict = {}
        if root:
            for fn in ("BELIEFS.md", "STATUS.md", "NOTEBOOK.md"):
                focus = _first_meaningful_line(root / fn)
                if focus:
                    break
            goal_hint = _first_meaningful_line(root / "GOAL.md")
            res_obj = _read_json(root / "RESULTS.json", None)
            if isinstance(res_obj, dict):
                results_summary = {k: v for k, v in list(res_obj.items())[:8]}
            prog_path = (root / "program.json").resolve()
            if prog_path.is_file():
                if prog_path in seen_prog:
                    seen_prog[prog_path]["project"] += f" / {name}"
                else:
                    prog = _read_json(prog_path, {})
                    if isinstance(prog, dict):
                        props = prog.get("propositions") or []
                        if isinstance(props, list):
                            entry = {
                                "project": name,
                                "north_star": str(prog.get("north_star") or prog.get("goal") or goal_hint),
                                "propositions": [
                                    {
                                        "id": str(pr.get("id") or ""),
                                        "title": str(pr.get("title") or pr.get("statement") or pr.get("claim") or "")[:180],
                                        "status": str(pr.get("status") or "open"),
                                        "metric": str(pr.get("metric") or pr.get("target") or ""),
                                    }
                                    for pr in props
                                    if isinstance(pr, dict)
                                ],
                            }
                            seen_prog[prog_path] = entry
                            programs.append(entry)

        for pd in _str_list(cfg.get("paper_dirs")):
            pdir = _resolve_root(vault, pd)
            if pdir and pdir.is_dir():
                for pdf in sorted(pdir.glob("*.pdf"))[:4]:
                    try:
                        mtime = _dt.datetime.fromtimestamp(pdf.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
                    except OSError:
                        continue
                    papers.append({"name": pdf.name, "path": pdf.resolve().as_posix(), "mtime": mtime})

        projects.append({
            "name": name,
            "role": role,
            "status": status,
            "mode": str(cfg.get("mode") or "program"),
            "deadline": ddl,
            "days_left": days_left,
            "description": str(cfg.get("description") or ""),
            "focus": focus,
            "goal": goal_hint,
            "constraints": _str_list(cfg.get("constraints"))[:4],
            "root": root.resolve().as_posix() if root else "",
            "papers": papers,
            "results_keys": list(results_summary.keys())[:6],
        })
    projects.sort(key=lambda x: (0 if x["status"] == "active" and x["role"] == "research" else 1, x["days_left"] if x["days_left"] is not None else 9999, x["name"]))
    return projects, programs


def _collect_knowledge(data_dir: Path) -> list[dict]:
    entries: list[dict] = []
    if not data_dir.is_dir():
        return entries
    for p in sorted(data_dir.glob("*.jsonl")):
        if p.name in IGNORED_JSONL:
            continue
        reg_name = p.stem
        for raw in _read_text(p).splitlines():
            raw = raw.strip()
            if not raw:
                continue
            try:
                e = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(e, dict):
                continue
            stmt = str(e.get("statement") or "").strip()
            if not stmt or "待结卡" in stmt:
                continue
            src = str(e.get("source") or reg_name).split("/")[0].strip() or reg_name
            entries.append({
                "id": str(e.get("id") or ""),
                "kind": str(e.get("kind") or "primitive"),
                "status": str(e.get("status") or "active"),
                "project": src,
                "registry": reg_name,
                "statement": stmt,
                "scope": str(e.get("scope") or ""),
                "date": str(e.get("date") or ""),
                "evidence": _str_list(e.get("evidence")),
                "tags": _str_list(e.get("tags")),
                "anti_default": bool(_ANTI_DEFAULT_RE.search(stmt)),
            })
    entries.sort(key=lambda x: (1 if x["status"] == "active" else 0, 1 if x["anti_default"] else 0, x["date"], x["id"]), reverse=True)
    return entries


def _collect_compute(data_dir: Path) -> dict:
    local_gpu = _read_json(data_dir / "local_gpu_status.json", {})
    if not isinstance(local_gpu, dict):
        local_gpu = {}
    if not local_gpu:
        try:
            snap = ops_common.probe_local_gpu()
            if isinstance(snap, dict) and snap:
                local_gpu = snap
        except Exception:
            pass

    colab: dict = {"running": [], "queued": 0, "done": 0, "failed": 0, "source": "none"}
    state_json = _read_json(data_dir / "colab_hub_state.json", None)
    if isinstance(state_json, dict) and state_json:
        colab["snapshot"] = {
            k: state_json.get(k)
            for k in ("updated_at", "running", "queued", "accounts", "leases")
            if k in state_json
        }
        colab["source"] = "colab_hub_state.json"

    hub_db = Path.home() / ".colab-hub" / "hub.db"
    if hub_db.is_file():
        try:
            with closing(sqlite3.connect(f"file:{hub_db}?mode=ro", uri=True, timeout=2.0)) as con:
                con.row_factory = sqlite3.Row
                counts = dict(con.execute("SELECT status, count(*) FROM jobs GROUP BY status").fetchall())
                running = [
                    {
                        "id": str(r["id"]),
                        "name": str(r["name"] or ""),
                        "account": str(r["account"] or ""),
                        "gpus": str(r["gpus"] or ""),
                        "started_at": str(r["started_at"] or ""),
                    }
                    for r in con.execute("SELECT id, name, account, gpus, started_at FROM jobs WHERE status='running' ORDER BY started_at DESC").fetchall()
                ]
            colab.update({
                "running": running,
                "queued": int(counts.get("queued", 0)),
                "done": int(counts.get("done", 0)),
                "failed": int(counts.get("failed", 0)),
                "source": "hub.db",
            })
        except sqlite3.Error:
            pass
    return {"local_gpu": local_gpu, "colab": colab}


def collect_hub_payload(vault: Path, *, today: _dt.date | None = None) -> dict:
    """Gather all live vault, project, knowledge, compute, and taste data into one JSON payload."""
    vault = vault.resolve()
    today_d = today or _dt.date.today()
    data_dir = vault / "知识库" / "_数据"
    if not data_dir.is_dir():
        data_dir = vault / "knowledge" / "_data"
    projects, programs = _collect_projects(vault, data_dir, today_d)
    knowledge = _collect_knowledge(data_dir)
    compute = _collect_compute(data_dir)
    taste_raw = rds_taste.load_taste_text()
    return {
        "generated_at": _dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "today": today_d.isoformat(),
        "vault_name": vault.name,
        "projects": projects,
        "programs": programs,
        "knowledge": knowledge,
        "compute": compute,
        "taste": {
            "source": rds_taste.resolve_taste_path().name,
            "aphorisms": rds_taste.parse_aphorisms(taste_raw),
        },
    }


_HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>__TITLE__</title>
<style>
:root{--bg:#0e1116;--card:#161b22;--card2:#1c232d;--fg:#e6edf3;--muted:#8b949e;--bd:#2d3642;--acc:#58a6ff;--ok:#3fb950;--warn:#d29922;--bad:#f85149;--chip:#212832}
@media (prefers-color-scheme:light){:root:not([data-theme=dark]){--bg:#f6f8fa;--card:#ffffff;--card2:#f0f3f6;--fg:#1f2328;--muted:#59636e;--bd:#d0d7de;--acc:#0969da;--ok:#1a7f37;--warn:#9a6700;--bad:#cf222e;--chip:#eaeef2}}
:root[data-theme=light]{--bg:#f6f8fa;--card:#ffffff;--card2:#f0f3f6;--fg:#1f2328;--muted:#59636e;--bd:#d0d7de;--acc:#0969da;--ok:#1a7f37;--warn:#9a6700;--bad:#cf222e;--chip:#eaeef2}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif}
.wrap{max-width:1240px;margin:0 auto;padding:18px 20px 48px}
header{display:flex;flex-wrap:wrap;gap:12px;align-items:center;justify-content:space-between;border-bottom:1px solid var(--bd);padding-bottom:12px;margin-bottom:16px}
h1{font-size:18px;margin:0;font-weight:650;letter-spacing:.2px}
.meta{color:var(--muted);font-size:12px}
nav{display:flex;flex-wrap:wrap;gap:6px;margin-bottom:16px}
.tab{border:1px solid var(--bd);background:var(--card);color:var(--fg);padding:7px 14px;border-radius:8px;cursor:pointer;font-size:13px;font-weight:500}
.tab.active{background:var(--acc);border-color:var(--acc);color:#fff}
.panel{display:none}.panel.active{display:block}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(330px,1fr));gap:12px}
.card{background:var(--card);border:1px solid var(--bd);border-radius:10px;padding:14px 16px}
.card h3{margin:0 0 6px;font-size:15px;display:flex;justify-content:space-between;align-items:center;gap:8px}
.badge{display:inline-block;padding:1px 8px;border-radius:999px;font-size:11px;font-weight:600;background:var(--chip);color:var(--muted)}
.b-ok{background:rgba(63,185,80,.16);color:var(--ok)}.b-warn{background:rgba(210,153,34,.18);color:var(--warn)}.b-bad{background:rgba(248,81,73,.16);color:var(--bad)}.b-acc{background:rgba(88,166,255,.16);color:var(--acc)}
.bar{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-bottom:14px}
input[type=search],select{background:var(--card);color:var(--fg);border:1px solid var(--bd);border-radius:8px;padding:7px 11px;font-size:13px}
input[type=search]{flex:1;min-width:220px}
.chip{border:1px solid var(--bd);background:var(--card);color:var(--fg);padding:4px 10px;border-radius:999px;cursor:pointer;font-size:12px}
.chip.active{background:var(--acc);border-color:var(--acc);color:#fff}
.kb-item{background:var(--card);border:1px solid var(--bd);border-radius:9px;padding:12px 14px;margin-bottom:9px}
.kb-head{display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin-bottom:5px;font-size:12px}
.kb-stmt{white-space:pre-wrap;word-break:break-word;margin:0}
.kb-foot{margin-top:6px;color:var(--muted);font-size:12px;display:flex;flex-wrap:wrap;gap:10px}
.quote{border-left:3px solid var(--acc);padding:8px 14px;margin:10px 0;background:var(--card);border-radius:0 8px 8px 0}
.quote .who{font-weight:650;font-size:13px;margin-bottom:2px}
.quote .txt{color:var(--fg);font-style:italic}
.mono{font-family:ui-monospace,SFMono-Regular,Consolas,monospace;font-size:12px}
ul.clean{margin:6px 0 0;padding-left:18px}
ul.clean li{margin:2px 0;font-size:13px}
.empty{color:var(--muted);padding:18px;text-align:center;border:1px dashed var(--bd);border-radius:10px}
.btn-sm{border:1px solid var(--bd);background:var(--card2);color:var(--fg);padding:4px 9px;border-radius:6px;cursor:pointer;font-size:12px}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1 id="hub-title"></h1>
      <div class="meta" id="hub-meta"></div>
    </div>
    <div style="display:flex;gap:8px;align-items:center">
      <span class="meta">快捷键: 1–4 切页 · / 搜索</span>
      <button class="btn-sm" id="theme-btn" type="button">切换明暗</button>
    </div>
  </header>
  <nav id="tabs">
    <button class="tab active" data-tab="now">1 总览与算力</button>
    <button class="tab" data-tab="kb">2 资料库 <span id="kb-cnt"></span></button>
    <button class="tab" data-tab="prog">3 研究树与论文</button>
    <button class="tab" data-tab="taste">4 品味宪法</button>
  </nav>
  <section class="panel active" id="p-now"></section>
  <section class="panel" id="p-kb"></section>
  <section class="panel" id="p-prog"></section>
  <section class="panel" id="p-taste"></section>
</div>
<script id="hub-data" type="application/json">__DATA_JSON__</script>
<script>
const D = JSON.parse(document.getElementById("hub-data").textContent);
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const kindLabel = {primitive:"保留原语",dead_end:"禁区",asset:"跨项目资产",practice:"外部实践"};
const kindCls = {primitive:"b-ok",dead_end:"b-bad",asset:"b-acc",practice:"b-warn"};

document.getElementById("hub-title").textContent = `${D.vault_name} · 一体化科研工作台`;
const activeProjs = D.projects.filter(p => p.status === "active" && p.role === "research");
const antiCnt = D.knowledge.filter(k => k.anti_default && k.status === "active").length;
document.getElementById("hub-meta").textContent = `更新于 ${D.generated_at} · 活跃课题 ${activeProjs.length} · 知识条目 ${D.knowledge.length}（反默认认知 ${antiCnt}）· Colab 运行中 ${D.compute.colab.running.length} / 排队 ${D.compute.colab.queued}`;
document.getElementById("kb-cnt").textContent = `(${D.knowledge.length})`;

function renderNow(){
  const gpu = D.compute.local_gpu || {};
  const colab = D.compute.colab || {};
  const gpuTxt = Object.keys(gpu).length
    ? Object.entries(gpu).slice(0, 6).map(([k,v]) => `<span class="badge mono">${esc(k)}: ${esc(typeof v === "object" ? JSON.stringify(v) : v)}</span>`).join(" ")
    : '<span class="meta">暂无本地 GPU 遥测快照</span>';
  const runs = (colab.running || []).map(r =>
    `<div style="margin:6px 0;padding:7px 10px;background:var(--card2);border-radius:7px"><span class="badge b-ok">RUNNING</span> <b>${esc(r.name)}</b> <span class="meta mono">${esc(r.gpus)} · ${esc(r.account)} · ${esc(r.started_at)}</span></div>`
  ).join("") || '<div class="meta" style="margin-top:6px">当前无运行中 Colab 任务</div>';

  const cards = D.projects.filter(p => p.status === "active").map(p => {
    const ddl = p.deadline ? `<span class="badge ${p.days_left !== null && p.days_left <= 21 ? "b-bad" : "b-warn"}">DDL ${esc(p.deadline)}${p.days_left !== null ? ` (${p.days_left}d)` : ""}</span>` : "";
    const focus = p.focus ? `<div style="margin:6px 0"><b>当前主攻：</b>${esc(p.focus)}</div>` : "";
    const cons = (p.constraints || []).length ? `<ul class="clean">${p.constraints.map(c => `<li class="meta">${esc(c)}</li>`).join("")}</ul>` : "";
    return `<div class="card"><h3><span>${esc(p.name)}</span><span>${ddl} <span class="badge">${esc(p.mode)}</span></span></h3><div class="meta">${esc(p.description)}</div>${focus}${cons}</div>`;
  }).join("") || '<div class="empty">未在 项目.json 中发现活跃项目</div>';

  document.getElementById("p-now").innerHTML = `
    <div class="card" style="margin-bottom:14px">
      <h3><span>算力实时脉冲</span><span class="meta mono">Colab: running ${colab.running?.length||0} · queued ${colab.queued||0} · done ${colab.done||0}</span></h3>
      <div style="margin-bottom:8px">${gpuTxt}</div>
      ${runs}
    </div>
    <div class="grid">${cards}</div>`;
}

let kbKind = "all", kbProj = "all", kbQ = "";
function renderKB(){
  const projs = [...new Set(D.knowledge.map(k => k.project))].sort();
  const chips = [
    ["all", `全部 (${D.knowledge.length})`],
    ["anti", `反默认认知 (${antiCnt})`],
    ["primitive", "保留原语"],
    ["dead_end", "禁区"],
    ["asset", "跨项目资产"],
    ["practice", "外部实践"],
  ];
  const el = document.getElementById("p-kb");
  if (!el.dataset.init) {
    el.dataset.init = "1";
    el.innerHTML = `
      <div class="bar">
        <input id="kb-search" type="search" placeholder="搜索编号、结论、机制、标签或范围（按 / 聚焦）...">
        <select id="kb-proj"><option value="all">全部项目</option>${projs.map(p => `<option value="${esc(p)}">${esc(p)}</option>`).join("")}</select>
      </div>
      <div class="bar" id="kb-chips">${chips.map(([k,l]) => `<button class="chip ${k==="all"?"active":""}" data-k="${k}">${esc(l)}</button>`).join("")}</div>
      <div class="meta" id="kb-stat" style="margin-bottom:8px"></div>
      <div id="kb-list"></div>`;
    document.getElementById("kb-search").addEventListener("input", e => { kbQ = e.target.value.trim().toLowerCase(); drawKBList(); });
    document.getElementById("kb-proj").addEventListener("change", e => { kbProj = e.target.value; drawKBList(); });
    document.getElementById("kb-chips").addEventListener("click", e => {
      const b = e.target.closest(".chip"); if (!b) return;
      kbKind = b.dataset.k;
      document.querySelectorAll("#kb-chips .chip").forEach(x => x.classList.toggle("active", x === b));
      drawKBList();
    });
  }
  drawKBList();
}
function drawKBList(){
  const list = D.knowledge.filter(k => {
    if (kbKind === "anti" && !k.anti_default) return false;
    if (!["all","anti"].includes(kbKind) && k.kind !== kbKind) return false;
    if (kbProj !== "all" && k.project !== kbProj) return false;
    if (kbQ) {
      const hay = `${k.id} ${k.project} ${k.statement} ${k.scope} ${(k.tags||[]).join(" ")}`.toLowerCase();
      return kbQ.split(/\s+/).every(t => hay.includes(t));
    }
    return true;
  });
  document.getElementById("kb-stat").textContent = `命中 ${list.length} / ${D.knowledge.length} 条（全文无截断）`;
  document.getElementById("kb-list").innerHTML = list.slice(0, 250).map(k => `
    <div class="kb-item">
      <div class="kb-head">
        <span class="badge mono">${esc(k.id || "—")}</span>
        <span class="badge ${kindCls[k.kind]||""}">${esc(kindLabel[k.kind]||k.kind)}</span>
        ${k.anti_default ? '<span class="badge b-warn">反默认认知</span>' : ""}
        <span class="badge">${esc(k.project)}</span>
        <span class="meta">${esc(k.date)}</span>
      </div>
      <p class="kb-stmt">${esc(k.statement)}</p>
      <div class="kb-foot">
        ${k.scope ? `<span>范围：${esc(k.scope)}</span>` : ""}
        ${(k.evidence||[]).length ? `<span>证据：${esc(k.evidence.join(", "))}</span>` : ""}
      </div>
    </div>`).join("") || '<div class="empty">无匹配条目</div>';
}

function renderProg(){
  const blocks = D.programs.map(pr => `
    <div class="card" style="margin-bottom:12px">
      <h3><span>${esc(pr.project)} · 命题树</span><span class="badge">${pr.propositions.length} 命题</span></h3>
      <div class="meta" style="margin-bottom:8px">${esc(pr.north_star)}</div>
      ${pr.propositions.map(p => `<div style="padding:6px 0;border-top:1px solid var(--bd)"><span class="badge mono">${esc(p.id)}</span> <span class="badge">${esc(p.status)}</span> ${esc(p.title)}</div>`).join("")}
    </div>`).join("");
  const paperCards = D.projects.filter(p => (p.papers||[]).length).map(p => `
    <div class="card">
      <h3><span>${esc(p.name)} · 论文交付</span><span class="badge">${p.papers.length} PDF</span></h3>
      <ul class="clean">${p.papers.map(f => `<li><a href="file:///${encodeURI(f.path)}" style="color:var(--acc)">${esc(f.name)}</a> <span class="meta">(${esc(f.mtime)})</span></li>`).join("")}</ul>
    </div>`).join("");
  document.getElementById("p-prog").innerHTML = (blocks || '<div class="empty" style="margin-bottom:12px">暂无 program.json 命题树</div>') + (paperCards ? `<div class="grid">${paperCards}</div>` : "");
}

function renderTaste(){
  const groups = {};
  for (const a of (D.taste.aphorisms || [])) (groups[a.section] = groups[a.section] || []).push(a);
  const secHtml = Object.entries(groups).map(([sec, arr]) =>
    `<h3 style="margin:14px 0 6px">${esc(sec)}</h3>` + arr.map(a =>
      `<div class="quote"><div class="who">${esc(a.author)} <span class="meta">${esc(a.meta)}</span></div><div class="txt">${esc(a.quote)}</div></div>`
    ).join("")
  ).join("");
  const topAnti = D.knowledge.filter(k => k.anti_default && k.status === "active").slice(0, 6).map(k =>
    `<div class="kb-item"><div class="kb-head"><span class="badge mono">${esc(k.id)}</span><span class="badge b-warn">实证反默认锚点</span><span class="badge">${esc(k.project)}</span></div><p class="kb-stmt">${esc(k.statement)}</p></div>`
  ).join("");
  document.getElementById("p-taste").innerHTML = `${secHtml}<h3 style="margin:18px 0 8px">近期实证反默认锚点（同步注入全代理舰队）</h3>${topAnti || '<div class="empty">暂无反默认锚点</div>'}`;
}

function activate(tab){
  document.querySelectorAll(".tab").forEach(b => b.classList.toggle("active", b.dataset.tab === tab));
  document.querySelectorAll(".panel").forEach(p => p.classList.toggle("active", p.id === "p-" + tab));
  if (tab === "kb") renderKB();
}
document.getElementById("tabs").addEventListener("click", e => { const b = e.target.closest(".tab"); if (b) activate(b.dataset.tab); });
document.getElementById("theme-btn").addEventListener("click", () => {
  const cur = document.documentElement.dataset.theme;
  document.documentElement.dataset.theme = cur === "light" ? "dark" : "light";
});
document.addEventListener("keydown", e => {
  if (e.target.tagName === "INPUT" || e.target.tagName === "SELECT") return;
  if (e.key === "/") { e.preventDefault(); activate("kb"); document.getElementById("kb-search")?.focus(); }
  if ({"1":"now","2":"kb","3":"prog","4":"taste"}[e.key]) activate({"1":"now","2":"kb","3":"prog","4":"taste"}[e.key]);
});
renderNow(); renderProg(); renderTaste();
</script>
</body>
</html>
"""


def render_hub_html(payload: dict) -> str:
    title = _html.escape(f"{payload.get('vault_name', 'RDS')} · 一体化科研工作台")
    safe_json = (
        json.dumps(payload, ensure_ascii=False)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )
    return _HTML_TEMPLATE.replace("__TITLE__", title).replace("__DATA_JSON__", safe_json)


def write_hub(vault: Path, *, out: Path | None = None, today: _dt.date | None = None, open_browser: bool = False) -> Path:
    """Build and atomically write the unified single-file local Research Hub webpage."""
    vault = vault.resolve()
    payload = collect_hub_payload(vault, today=today)
    target = (out or (vault / PAGE_HTML)).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".html.tmp")
    tmp.write_text(render_hub_html(payload), encoding="utf-8", newline="\n")
    os.replace(tmp, target)
    if open_browser:
        webbrowser.open(target.as_uri())
    return target


def write_dashboard(vault: Path, *, today: _dt.date | None = None, html_only: bool = True) -> Path:
    """Drop-in compatibility entry point for legacy command_center / nightly_vault callers."""
    del html_only
    return write_hub(vault, today=today)


def _default_vault() -> Path | None:
    raw = rds_profile.profile_str("vault", "").strip()
    return Path(raw).expanduser() if raw else None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build the unified single-file local Research Hub webpage (0 LLM tokens).")
    ap.add_argument("--vault", type=Path, default=None, help="Obsidian/research vault directory.")
    ap.add_argument("--out", type=Path, default=None, help="Output HTML path (default: <vault>/00-科研指挥台.html).")
    ap.add_argument("--today", default=None, help="Override today date (YYYY-MM-DD).")
    ap.add_argument("--open", action="store_true", help="Open generated page in default browser.")
    ap.add_argument("--json", action="store_true", help="Print collected JSON payload instead of writing HTML.")
    ap.add_argument("--skip-colab", action="store_true", help="Accepted for legacy nightly_vault compatibility.")
    ap.add_argument("--with-md", action="store_true", help="Accepted for legacy nightly_vault compatibility.")
    ap.add_argument("--html-only", action="store_true", help="Accepted for legacy command_center compatibility.")
    ap.add_argument("--notify-run", default=None, help="Accepted for legacy after_run compatibility.")
    ap.add_argument("--run-status", default=None, help="Accepted for legacy after_run compatibility.")
    ap.add_argument("--run-summary", default=None, help="Accepted for legacy after_run compatibility.")
    args = ap.parse_args(argv)

    vault = args.vault or _default_vault()
    if vault is None:
        print("rds hub: pass --vault <dir> or set `vault` in profile.json.", file=sys.stderr)
        return 2
    try:
        today_d = _dt.date.fromisoformat(args.today) if args.today else _dt.date.today()
    except ValueError as exc:
        ap.error(f"invalid --today date (expected YYYY-MM-DD): {exc}")
    if args.json:
        print(json.dumps(collect_hub_payload(vault, today=today_d), ensure_ascii=False, indent=2))
        return 0
    out_path = write_hub(vault, out=args.out, today=today_d, open_browser=args.open)
    print(f"RESEARCH HUB READY -> {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
