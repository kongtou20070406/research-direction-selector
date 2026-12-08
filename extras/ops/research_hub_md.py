"""Single-source-of-truth JSON (`hub_state.json`) & Obsidian Markdown projector for RDS (`rds hub`).

Pure stateless projection: every run overwrites generated Obsidian Markdown views directly from the
canonical `hub_state.json` snapshot (YAML frontmatter properties, wiki-links `[[...]]`, `#rds/...`
tags, four-state proposition trees, live jobs, and `NOTEBOOK.md` highlights) with zero stale drift.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

STATE_REL = Path(".rds") / "hub_state.json"
OVERVIEW_MD = "00-科研总览.md"
KB_INDEX_MD = "00-知识与反默认索引.md"
PROJECT_HOME_MD = "00-总览（先看这页）.md"
PAGE_HTML = "00-科研指挥台.html"

_STATUS_MAP = {
    "confirmed": "confirmed",
    "proved": "confirmed",
    "done": "confirmed",
    "supported": "confirmed",
    "pass": "confirmed",
    "falsified": "falsified",
    "refuted": "falsified",
    "fail": "falsified",
    "unproven": "unproven",
    "partial": "unproven",
    "open": "unproven",
    "active": "unproven",
    "blocked": "unproven",
    "out_of_domain": "out_of_domain",
    "retired": "retired",
    "parked": "retired",
}

_STATUS_BADGE = {
    "confirmed": "✅ 已证实",
    "unproven": "⏳ 待证",
    "falsified": "❌ 已证伪",
    "out_of_domain": "🧭 超域",
    "retired": "📦 归档",
}

_SKIP_LIB_DIRS = frozenset({"90-自动生成", "99-归档", "_已并入大稿", ".obsidian", ".git", ".gate_cache", "figures", "latex"})


def normalize_prop_status(raw: str | None) -> str:
    key = str(raw or "unproven").strip().lower()
    return _STATUS_MAP.get(key, "unproven")


def north_star_text(raw: Any) -> str:
    if isinstance(raw, dict):
        return str(raw.get("statement") or raw.get("goal") or raw.get("text") or "").strip()
    return str(raw or "").strip()


def count_four_state(props: list[dict[str, Any]]) -> dict[str, int]:
    counts = {"confirmed": 0, "unproven": 0, "falsified": 0, "out_of_domain": 0, "retired": 0}
    for p in props:
        st = normalize_prop_status(p.get("status"))
        counts[st] = counts.get(st, 0) + 1
    return counts


def _atomic_write(path: Path, text: str) -> Path:
    path = path.resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(tmp, path)
    return path


def extract_goal_line(root: Path) -> str:
    gp = root / "GOAL.md"
    if not gp.is_file():
        return ""
    for raw in gp.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        s = raw.strip().lstrip("#>-* ").strip()
        if len(s) >= 6:
            return s[:160]
    return ""


def extract_notebook_highlights(root: Path | None, limit: int = 8) -> list[str]:
    """Extract concise non-heading highlights from a project's live NOTEBOOK.md / BELIEFS.md."""
    if not root or not root.is_dir():
        return []
    for fname in ("NOTEBOOK.md", "BELIEFS.md"):
        fp = root / fname
        if not fp.is_file():
            continue
        out: list[str] = []
        in_code = False
        for raw in fp.read_text(encoding="utf-8-sig", errors="replace").splitlines():
            s = raw.strip()
            if s.startswith("```"):
                in_code = not in_code
                continue
            if in_code or not s or s.startswith("#") or s.startswith("---") or s.startswith("|"):
                continue
            cleaned = re.sub(r"^[-*+]\s+", "", s).strip()
            if len(cleaned) >= 8:
                out.append(cleaned[:180])
            if len(out) >= limit:
                break
        if out:
            return out
    return []


def extract_paper_gate_line(vault: Path, root: Path | None, paper_dirs: list[str]) -> str:
    cands: list[Path] = []
    for rel in paper_dirs:
        p = Path(rel) if Path(rel).is_absolute() else (vault / rel)
        cands.extend([p / "paper_gate_report.md", p.parent / "paper_gate_report.md"])
    if root and root.is_dir():
        cands.extend([root / "paper_gate_report.md", root / "latex" / "paper_gate_report.md"])
    for c in cands:
        if c.is_file():
            for ln in c.read_text(encoding="utf-8-sig", errors="replace").splitlines()[:6]:
                if "errors " in ln:
                    return ln.strip()
    return ""


def find_recent_run_specs(root: Path | None, limit: int = 5) -> list[dict[str, Any]]:
    if not root or not root.is_dir():
        return []
    found: list[tuple[float, dict[str, Any]]] = []
    for base in (root / "runs", root / "experiments"):
        if not base.is_dir():
            continue
        for sp in base.rglob("run_spec.sealed.json"):
            try:
                data = json.loads(sp.read_text(encoding="utf-8-sig"))
                mt = sp.stat().st_mtime
            except (OSError, ValueError):
                continue
            if isinstance(data, dict) and data.get("run_id"):
                found.append((mt, {
                    "run_id": str(data.get("run_id") or ""),
                    "proposition": str(data.get("proposition") or ""),
                    "sealed_at": str(data.get("sealed_at") or ""),
                    "eval_hash": data.get("eval_hash"),
                    "pass_line": str(data.get("pass_line") or ""),
                    "falsify_line": str(data.get("falsify_line") or ""),
                }))
    found.sort(key=lambda x: x[0], reverse=True)
    return [x[1] for x in found[:limit]]


def _format_job_progress(j: dict[str, Any]) -> str:
    parts: list[str] = []
    lbl = str(j.get("progress_label") or "").strip()
    if lbl:
        parts.append(lbl)
    elif j.get("pct") is not None:
        parts.append(f"{float(j['pct']):.1f}%")
    if j.get("eta_zh"):
        eta = str(j["eta_zh"]).strip()
        clk = str(j.get("eta_clock") or "").strip()
        if clk:
            eta += f"（{clk}）" if clk.startswith("约") else f"（约 {clk}）"
        parts.append(eta)
    if parts:
        return " · ".join(parts)
    if j.get("queue_zh"):
        return str(j["queue_zh"])
    return str(j.get("status_zh") or j.get("status") or "")


def summarize_hub_for_ai(state: dict[str, Any], *, project_root: Path | None = None, include_all: bool = False) -> dict[str, Any]:
    """Build a compact AI projection directly from canonical `hub_state.json` (zero drift vs. HTML/MD)."""
    vault_root = Path(str(state.get("vault_root") or "")) if state.get("vault_root") else None
    colab = state.get("colab") or {}
    quota = state.get("ai_quota") or {}
    projects = state.get("projects") or []
    programs = state.get("programs") or []
    guard = state.get("resource_guard") or {}

    active_jobs = [
        {
            "name": j.get("name"),
            "project": j.get("project"),
            "gpu": j.get("gpu"),
            "status": j.get("status"),
            "progress": _format_job_progress(j),
        }
        for j in (colab.get("jobs") or [])
        if isinstance(j, dict) and j.get("status") in ("running", "queued")
    ]
    alerts = [
        {
            "label": a.get("label") or a.get("provider"),
            "pace": a.get("pace_zh") or a.get("pace"),
            "remaining_pct": a.get("remaining_pct"),
            "detail": a.get("detail_zh") or "",
        }
        for a in (quota.get("accounts") or [])
        if isinstance(a, dict) and a.get("tone") == "err"
    ]

    norm_root = str(project_root.resolve()).lower() if (project_root and project_root.exists()) else ""
    matched_proj: dict[str, Any] | None = None
    all_rows: list[dict[str, Any]] = []
    for pr in projects:
        if pr.get("status") != "active":
            continue
        pr_root = str(pr.get("root") or "").strip()
        pr_norm = str(Path(pr_root).resolve()).lower() if (pr_root and Path(pr_root).exists()) else pr_root.lower()
        pg = _find_program_for(str(pr.get("name") or ""), programs)
        c = (pg.get("counts") if pg else None) or None
        lib = str(pr.get("library") or "").strip()
        ov_md = str((vault_root / lib / PROJECT_HOME_MD).resolve()) if (vault_root and lib) else None
        row = {
            "name": pr.get("name"),
            "role": pr.get("role"),
            "mode": pr.get("mode"),
            "ddl": pr.get("ddl_zh") or "",
            "focus": pr.get("focus") or "",
            "paper_gate": pr.get("paper_gate") or "",
            "four_state": c,
            "overview_md": ov_md,
        }
        all_rows.append(row)
        if norm_root and pr_norm == norm_root and matched_proj is None:
            matched_proj = row

    c_counts = colab.get("counts") if isinstance(colab.get("counts"), dict) else {}
    running_n = int(c_counts.get("running", colab.get("running_total") or 0))
    queued_n = int(c_counts.get("queued", colab.get("queued_total") or 0))
    out: dict[str, Any] = {
        "generated_at": state.get("generated_at"),
        "vault_overview_md": str((vault_root / OVERVIEW_MD).resolve()) if vault_root else None,
        "kb_index_md": str((vault_root / KB_INDEX_MD).resolve()) if vault_root else None,
        "active_projects": len(all_rows),
        "kb_total": len(state.get("knowledge") or []),
        "anti_default_total": sum(1 for k in (state.get("knowledge") or []) if k.get("anti_default")),
        "compute": {
            "colab_cu": colab.get("total_cu"),
            "colab_rate": colab.get("total_rate"),
            "running_total": running_n,
            "queued_total": queued_n,
            "active_jobs": active_jobs[:6],
            "local_gpu": colab.get("local_gpu"),
            "resource_guard": {
                "max_cpu_threads": guard.get("max_cpu_threads"),
                "vram_fraction": guard.get("vram_fraction"),
                "min_free_vram_gb": guard.get("min_free_vram_gb"),
            } if guard else None,
        },
        "quota_alerts": alerts[:6],
        "current_project": matched_proj,
    }
    if include_all:
        out["all_projects"] = all_rows
    return out


def write_hub_state(vault: Path, payload: dict[str, Any]) -> Path:
    """Atomically persist the canonical `hub_state.json` shared by HTML, Obsidian MD, and AI `rds status`."""
    state_path = vault.resolve() / STATE_REL
    return _atomic_write(state_path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def load_hub_state(vault: Path) -> dict[str, Any] | None:
    p = vault.resolve() / STATE_REL
    if not p.is_file():
        return None
    try:
        obj = json.loads(p.read_text(encoding="utf-8-sig"))
        return obj if isinstance(obj, dict) else None
    except (OSError, ValueError):
        return None


def _yaml_scalar(val: Any) -> str:
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, (int, float)):
        return str(val)
    if isinstance(val, list):
        inner = ", ".join(_yaml_scalar(x) for x in val)
        return f"[{inner}]"
    s = str(val or "").replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ").strip()
    if not s or any(ch in s for ch in (":", "#", "[", "]", "{", "}", ",", "|", ">")):
        return f'"{s}"'
    return s


def _render_frontmatter(fields: dict[str, Any]) -> str:
    lines = ["---"]
    for k, v in fields.items():
        if v is None or v == "":
            continue
        lines.append(f"{k}: {_yaml_scalar(v)}")
    lines.append("---")
    return "\n".join(lines)


def _slug(name: str) -> str:
    s = re.sub(r"[^A-Za-z0-9_\-\u4e00-\u9fff]+", "-", str(name or "").strip()).strip("-").lower()
    return s or "project"


_CODE_OR_MATH_RE = re.compile(r"(`[^`]*`|\$\$[\s\S]*?\$\$|\$[^$\n]+\$)")


def _escape_obsidian_inline(text: Any) -> str:
    """Escape bare `<` and stray currency `$` outside inline code/paired math so Obsidian renders cleanly."""
    raw = str(text or "")
    parts = _CODE_OR_MATH_RE.split(raw)
    for i in range(0, len(parts), 2):
        seg = parts[i]
        seg = seg.replace("<=", "≤").replace(">=", "≥")
        seg = seg.replace("<", "&lt;")
        seg = re.sub(r"(?<!\\)\$", r"\\$", seg)
        parts[i] = seg
    return "".join(parts)


def _esc_cell(text: Any, limit: int = 120) -> str:
    s = re.sub(r"\s+", " ", _escape_obsidian_inline(text)).strip().replace("|", "\\|")
    return s if len(s) <= limit else s[: limit - 1] + "…"


def _find_program_for(proj_name: str, programs: list[dict[str, Any]]) -> dict[str, Any] | None:
    target = proj_name.strip().lower()
    for pg in programs:
        names = [x.strip().lower() for x in str(pg.get("project") or "").split("/")]
        if target in names:
            return pg
    return None


def _jobs_for_project(proj_name: str, colab: dict[str, Any]) -> list[dict[str, Any]]:
    t = proj_name.strip().lower()
    out: list[dict[str, Any]] = []
    for j in (colab.get("jobs") or []):
        if not isinstance(j, dict):
            continue
        jp = str(j.get("project") or "").strip().lower()
        if jp == t or (t and (t in jp or jp in t)):
            out.append(j)
    return out


def _list_library_docs(vault: Path, lib_rel: str) -> tuple[list[str], list[str]]:
    """Return (pdf_links, md_links) relative to vault inside a project library directory."""
    lib_dir = vault / lib_rel
    if not lib_dir.is_dir():
        return [], []
    pdfs: list[str] = []
    mds: list[str] = []
    for p in sorted(lib_dir.rglob("*")):
        if not p.is_file():
            continue
        rel_lib = p.relative_to(lib_dir)
        if any(part in _SKIP_LIB_DIRS or part.startswith(".") for part in rel_lib.parts[:-1]):
            continue
        if rel_lib.as_posix() == PROJECT_HOME_MD:
            continue
        rel_vault = p.relative_to(vault).as_posix()
        suf = p.suffix.lower()
        if suf == ".pdf":
            pdfs.append(rel_vault)
        elif suf == ".md":
            mds.append(rel_vault)
    return pdfs[:12], mds[:24]


def render_global_overview_md(payload: dict[str, Any]) -> str:
    """Project `hub_state.json` into Vault root `00-科研总览.md` for Obsidian graph & daily review."""
    projects = payload.get("projects") or []
    programs = payload.get("programs") or []
    colab = payload.get("colab") or {}
    quota = payload.get("ai_quota") or {}
    knowledge = payload.get("knowledge") or []
    guard = payload.get("resource_guard") or {}

    active_res = [p for p in projects if p.get("status") == "active" and p.get("role") == "research"]
    anti_n = sum(1 for k in knowledge if k.get("anti_default"))
    c_counts = colab.get("counts") if isinstance(colab.get("counts"), dict) else {}
    running_total = int(c_counts.get("running", colab.get("running_total") or 0))
    queued_total = int(c_counts.get("queued", colab.get("queued_total") or 0))
    fm = _render_frontmatter({
        "type": "rds-hub",
        "updated": payload.get("generated_at", ""),
        "active_projects": len(active_res),
        "running_jobs": running_total,
        "queued_jobs": queued_total,
        "colab_cu": colab.get("total_cu"),
        "quota_alerts": int(quota.get("alert_count") or 0),
        "kb_total": len(knowledge),
        "anti_default_total": anti_n,
        "tags": ["rds/hub", "rds/auto"],
    })

    lines = [
        fm,
        "",
        f"# {payload.get('vault_name') or '科研工作台'} · RDS 统一总览",
        "",
        f"> 与 AI `rds status --ai` 和 [[{PAGE_HTML}|可视化科研指挥台]] 共用同一份真源 `.rds/hub_state.json`（更新于 `{payload.get('generated_at', '')}`）。",
        f"> 快速入口：[[{KB_INDEX_MD[:-3]}|知识与反默认索引（{len(knowledge)} 条 / 反默认 {anti_n}）]] · [[{PAGE_HTML}|打开网页指挥台]]",
        "",
        "## 1. 活跃 RDS 课题一览",
        "",
        "| 课题 | 模式 / 截止 | 四态命题（✅/⏳/❌/🧭） | 当前主攻 / 论文门禁 |",
        "| --- | --- | --- | --- |",
    ]
    for pr in projects:
        if pr.get("status") != "active":
            continue
        name = str(pr.get("name") or "")
        lib = str(pr.get("library") or "").strip()
        link = f"[[{lib}/{PROJECT_HOME_MD[:-3]}\\|{name}]]" if lib else f"**{name}**"
        mode_ddl = str(pr.get("mode_zh") or pr.get("mode") or "")
        if pr.get("ddl_zh"):
            mode_ddl += f" · {pr['ddl_zh']}"
        pg = _find_program_for(name, programs)
        if pg:
            c = pg.get("counts") or count_four_state(pg.get("propositions") or [])
            four = f"✅{c['confirmed']} ⏳{c['unproven']} ❌{c['falsified']} 🧭{c['out_of_domain']}"
        else:
            four = "—"
        note = str(pr.get("focus") or pr.get("paper_gate") or pr.get("description") or "—")
        lines.append(f"| {link} | {_esc_cell(mode_ddl, 48)} | {four} | {_esc_cell(note, 96)} |")

    lines.extend(["", "## 2. 算力、在跑实验与本机红线", ""])
    cu = colab.get("total_cu")
    rate = colab.get("total_rate")
    lg = colab.get("local_gpu") or {}
    cu_s = f"{cu} CU（{rate} CU/h）" if cu is not None else "未连接"
    lg_s = f"{lg.get('name')}（占用 {lg.get('util_pct', 0)}% · {lg.get('mem_used_gb', 0)}/{lg.get('mem_total_gb', 0)} GB）" if lg.get("name") else "无本地 GPU"
    lines.append(f"- **Colab 池**：{cu_s} · 运行 `{running_total}` / 排队 `{queued_total}`")
    lines.append(f"- **本地 GPU**：{lg_s}")
    if guard:
        lines.append(
            f"- **本机保护红线**：CPU 上限 `{guard.get('max_cpu_threads')}/{guard.get('cpu_logical')}` 线程（`{guard.get('process_priority')}`）"
            f" · RAM 预留 `>= {guard.get('min_free_ram_gb')} GB` · VRAM 比例上限 `{guard.get('vram_fraction')}`（预留 `>= {guard.get('min_free_vram_gb')} GB`）"
        )

    active_jobs = [j for j in (colab.get("jobs") or []) if isinstance(j, dict) and j.get("status") in ("running", "queued")]
    if active_jobs:
        lines.extend(["", "| 任务 | 课题 | 卡型 / 账号 | 状态与进度 |", "| --- | --- | --- | --- |"])
        for j in active_jobs[:12]:
            prog = _format_job_progress(j)
            lines.append(
                f"| `{_esc_cell(j.get('name'), 48)}` | {_esc_cell(j.get('project'), 24)} "
                f"| {_esc_cell(j.get('gpu'), 12)} / {_esc_cell(j.get('account'), 20)} | {_esc_cell(prog, 64)} |"
            )

    alerts = [a for a in (quota.get("accounts") or []) if isinstance(a, dict) and a.get("tone") == "err"]
    if alerts:
        lines.extend(["", "## 3. AI 配额告警", ""])
        for a in alerts[:8]:
            rem = f"剩余 `{a.get('remaining_pct')}%`" if a.get("remaining_pct") is not None else str(a.get("balance") or "")
            det = f" · {a['detail_zh']}" if a.get("detail_zh") else ""
            lines.append(f"- **{a.get('label') or a.get('provider')}**：{a.get('pace_zh')}（{rem}{det}）")

    return "\n".join(lines).rstrip() + "\n"


def render_kb_index_md(payload: dict[str, Any]) -> str:
    """Project all active JSONL knowledge items into a searchable Obsidian Markdown index."""
    knowledge = payload.get("knowledge") or []
    anti = [k for k in knowledge if k.get("anti_default")]
    fm = _render_frontmatter({
        "type": "rds-kb-index",
        "updated": payload.get("generated_at", ""),
        "kb_total": len(knowledge),
        "anti_default_total": len(anti),
        "tags": ["rds/kb", "rds/auto"],
    })
    lines = [
        fm,
        "",
        f"# 知识库与反默认认知索引（共 {len(knowledge)} 条 · 反默认 {len(anti)} 条）",
        "",
        f"> 由 `知识库/_数据/*.jsonl` 自动投影生成，供 Obsidian 全局搜索与双链引用；返回 [[{OVERVIEW_MD[:-3]}]]。",
        "",
        "## 反默认认知置顶（#rds/anti-default）",
        "",
    ]
    if not anti:
        lines.append("- 暂无反默认认知条目。")
    for item in anti:
        ev = f"（证据：`{', '.join(item.get('evidence') or [])}`）" if item.get("evidence") else ""
        lines.append(f"- **`{item.get('id')}`** [{item.get('project')}] #rds/anti-default {_escape_obsidian_inline(item.get('statement'))}{ev}")

    by_proj: dict[str, list[dict[str, Any]]] = {}
    for item in knowledge:
        by_proj.setdefault(str(item.get("project") or "未分组"), []).append(item)

    lines.extend(["", "## 按课题索引", ""])
    for proj, items in sorted(by_proj.items()):
        lines.append(f"### {proj}（{len(items)}）")
        lines.append("")
        for item in items:
            tag = f"#rds/{_slug(item.get('kind') or 'asset')}"
            ev = f"（`{', '.join((item.get('evidence') or [])[:2])}`）" if item.get("evidence") else ""
            lines.append(f"- **`{item.get('id')}`** {item.get('kind_zh')} {tag}：{_escape_obsidian_inline(item.get('statement'))}{ev}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def render_project_md(proj: dict[str, Any], payload: dict[str, Any], vault: Path, *, frontmatter: dict[str, Any]) -> str:
    """Purely project one RDS project's live state into a clean, self-contained `00-总览（先看这页）.md`."""
    name = str(proj.get("name") or "")
    lib = str(proj.get("library") or "").strip()
    programs = payload.get("programs") or []
    pg = _find_program_for(name, programs)
    jobs = _jobs_for_project(name, payload.get("colab") or {})
    kb_items = [k for k in (payload.get("knowledge") or []) if str(k.get("project") or "").lower() in (name.lower(), _slug(name))]

    lines = [
        _render_frontmatter(frontmatter),
        "",
        f"# {name} · RDS 课题总览",
        "",
        f"> **纯同源自动投影**（`{payload.get('generated_at', '')}` · 与 AI `rds status --ai` 及 `.rds/hub_state.json` 逐字段一致，刷新全页覆盖）· 返回 [[{OVERVIEW_MD[:-3]}|科研总览]] · [[{PAGE_HTML}|网页指挥台]] · [[{KB_INDEX_MD[:-3]}|知识索引]]",
        "",
        f"- **定位**：{proj.get('mode_zh') or proj.get('mode')} · 状态 `{proj.get('status_zh') or proj.get('status')}`" + (f" · **{proj['ddl_zh']}**" if proj.get("ddl_zh") else ""),
    ]
    if proj.get("description"):
        lines.append(f"- **简介**：{_escape_obsidian_inline(proj['description'])}")
    if proj.get("root"):
        lines.append(f"- **代码目录**：`{proj['root']}`")
    if proj.get("goal"):
        lines.append(f"- **北极星（GOAL）**：{_escape_obsidian_inline(proj['goal'])}")
    if proj.get("focus"):
        lines.append(f"- **当前主攻**：{_escape_obsidian_inline(proj['focus'])}")
    if proj.get("paper_gate"):
        lines.append(f"- **论文门禁**：`{proj['paper_gate']}`")
    if proj.get("constraints"):
        lines.append("- **硬约束**：" + "；".join(_escape_obsidian_inline(c) for c in proj["constraints"]))

    nb = proj.get("notebook_highlights") or []
    if nb:
        lines.extend(["", "## 核心机制与当前要点（来自 `NOTEBOOK.md`）", ""])
        for item in nb:
            lines.append(f"- {_escape_obsidian_inline(item)}")

    if pg and pg.get("propositions"):
        props = pg["propositions"]
        c = pg.get("counts") or count_four_state(props)
        lines.extend([
            "",
            f"## 四态命题树（✅ 已证实 {c['confirmed']} · ⏳ 待证 {c['unproven']} · ❌ 已证伪 {c['falsified']} · 🧭 超域 {c['out_of_domain']}）",
            "",
        ])
        if pg.get("north_star"):
            lines.append(f"> 北极星：{_escape_obsidian_inline(pg['north_star'])}")
            lines.append("")
        focus_props = [p for p in props if p.get("in_focus")] or props[:10]
        other_props = [p for p in props if p not in focus_props]
        lines.extend(["| ID | 状态 | 命题 |", "| --- | --- | --- |"])
        for p in focus_props:
            st = _STATUS_BADGE.get(normalize_prop_status(p.get("status")), str(p.get("status") or ""))
            lines.append(f"| `{p.get('id')}` | {st} | {_esc_cell(p.get('title'), 110)} |")
        if other_props:
            lines.extend([
                "",
                f"> [!note]- 展开其余 {len(other_props)} 条命题",
                ">",
                "> | ID | 状态 | 命题 |",
                "> | --- | --- | --- |",
            ])
            for p in other_props:
                st = _STATUS_BADGE.get(normalize_prop_status(p.get("status")), str(p.get("status") or ""))
                lines.append(f"> | `{p.get('id')}` | {st} | {_esc_cell(p.get('title'), 110)} |")

    runs = proj.get("recent_runs") or []
    active_jobs = [j for j in jobs if j.get("status") in ("running", "queued")]
    if active_jobs or runs:
        lines.extend(["", "## 在跑任务与近期封存实验（`run_spec`）", ""])
        for j in active_jobs[:6]:
            lines.append(f"- **[{j.get('status_zh') or j.get('status')}]** `{j.get('name')}`（{j.get('gpu')} / {j.get('account')}）— {_format_job_progress(j)}")
        for r in runs[:5]:
            eh = f" · `eval_hash={r['eval_hash']}`" if r.get("eval_hash") else ""
            lines.append(f"- **封存 `{r.get('run_id')}`**（命题 `{r.get('proposition')}` · {r.get('sealed_at', '')[:10]}{eh}）：通过线 `{r.get('pass_line')}` / 证伪线 `{r.get('falsify_line')}`")

    if lib:
        pdfs, mds = _list_library_docs(vault, lib)
        if pdfs or mds:
            lines.extend(["", "## 成果库文档与论文双链", ""])
            if pdfs:
                lines.append("- **论文 PDF**：" + " · ".join(f"[[{p}|{Path(p).name}]]" for p in pdfs[:6]))
            if mds:
                lines.append("- **成果笔记**：" + " · ".join(f"[[{m[:-3]}|{Path(m).stem}]]" for m in mds[:12]))

    if kb_items:
        lines.extend(["", f"## 关联知识与避坑（共 {len(kb_items)} 条，完整见 [[{KB_INDEX_MD[:-3]}]]）", ""])
        for k in kb_items[:6]:
            lines.append(f"- **`{k.get('id')}`**（{k.get('kind_zh')}）：{_esc_cell(k.get('statement'), 130)}")

    return "\n".join(lines).rstrip() + "\n"


def write_markdown_views(vault: Path, payload: dict[str, Any]) -> dict[str, str]:
    """Write `hub_state.json` + global Obsidian Markdown indexes + pure-overwrite per-project `00-总览（先看这页）.md`."""
    vault = vault.resolve()
    written: dict[str, str] = {}
    written["state_json"] = str(write_hub_state(vault, payload))
    written["overview_md"] = str(_atomic_write(vault / OVERVIEW_MD, render_global_overview_md(payload)))
    written["kb_index_md"] = str(_atomic_write(vault / KB_INDEX_MD, render_kb_index_md(payload)))

    programs = payload.get("programs") or []
    colab = payload.get("colab") or {}
    for pr in (payload.get("projects") or []):
        if pr.get("status") != "active":
            continue
        lib = str(pr.get("library") or "").strip()
        if not lib:
            continue
        name = str(pr.get("name") or "")
        pg = _find_program_for(name, programs)
        c = (pg.get("counts") if pg else None) or {"confirmed": 0, "unproven": 0, "falsified": 0, "out_of_domain": 0}
        jobs = _jobs_for_project(name, colab)
        running_n = sum(1 for j in jobs if j.get("status") == "running")
        fm = {
            "type": "rds-project",
            "generated_by": "rds/hub",
            "project": name,
            "mode": pr.get("mode") or pr.get("role") or "research",
            "status": pr.get("status") or "active",
            "deadline": pr.get("deadline") or None,
            "confirmed": c.get("confirmed", 0),
            "unproven": c.get("unproven", 0),
            "falsified": c.get("falsified", 0),
            "out_of_domain": c.get("out_of_domain", 0),
            "running_jobs": running_n,
            "updated": payload.get("generated_at", ""),
            "tags": ["rds/project", f"rds/{_slug(name)}", "rds/auto"],
        }
        target = vault / lib / PROJECT_HOME_MD
        body = render_project_md(pr, payload, vault, frontmatter=fm)
        written[f"project:{name}"] = str(_atomic_write(target, body))
    return written
