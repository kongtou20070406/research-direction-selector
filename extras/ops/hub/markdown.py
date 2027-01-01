"""Single-source-of-truth JSON (`hub_state.json`) & Obsidian Markdown projector for RDS (`rds hub`).

Pure stateless projection writing generated Obsidian Markdown views directly from canonical
`hub_state.json` (YAML Properties, Obsidian Callouts, wiki-links, grouped four-state proposition
trees, live jobs, structured anti-default cards, clean `NOTEBOOK.md` digests, and silent
`.rds/state.json` promotion-only `<=4` slot projections) with byte-preserving slot splicing.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import sys
from typing import Any

sys.dont_write_bytecode = True

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from rds.kernel import fs as _kfs  # noqa: E402
from .format import (  # noqa: E402
    KB_INDEX_MANAGED_SLOTS, OVERVIEW_MANAGED_SLOTS, esc_cell, escape_obsidian_inline,
    expand_focus_ids, extract_goal_criteria_with_progress, extract_goal_line,
    extract_notebook_sections, first_complete_clause, format_evidence_chip,
    merge_coowned_hub_markdown, parse_knowledge_statement, safe_clip,
    sanitize_markdown_links, shorten_abs_paths, split_numbered_clauses,
)

STATE_REL = Path(".rds") / "hub_state.json"
OVERVIEW_MD = "00-科研总览.md"
KB_INDEX_MD = "00-知识与反默认索引.md"
PROJECT_HOME_MD = "00-总览（先看这页）.md"
PROJECT_GOAL_MD = "01-总目标与北极星（GOAL）.md"
PAGE_HTML = "00-科研指挥台.html"

_STATUS_MAP = {
    "confirmed": "confirmed", "proved": "confirmed", "done": "confirmed", "supported": "confirmed", "pass": "confirmed",
    "falsified": "falsified", "refuted": "falsified", "fail": "falsified",
    "unproven": "unproven", "partial": "unproven", "open": "unproven", "active": "unproven", "blocked": "unproven",
    "out_of_domain": "out_of_domain", "retired": "retired", "parked": "retired",
}
_STATUS_ICON = {"confirmed": "✅", "unproven": "⏳", "falsified": "❌", "out_of_domain": "🧭", "retired": "📦"}
_STATUS_BADGE = {"confirmed": "✅ 已证实", "unproven": "⏳ 待证", "falsified": "❌ 已证伪", "out_of_domain": "🧭 超域", "retired": "📦 归档"}
_KIND_ICON = {"primitive": "🟢", "dead_end": "🚫", "practice": "📌", "asset": "🧰"}
_SKIP_LIB_DIRS = frozenset({"90-自动生成", "99-归档", "_已并入大稿", ".obsidian", ".git", ".gate_cache", "figures", "latex"})
_YAML_RESERVED = frozenset({"true", "false", "null", "yes", "no", "on", "off", "~"})
_YAML_SPECIAL_CHARS = frozenset(":#[]{},|>@*&!'\"%?\\`")

__all__ = [
    "STATE_REL", "OVERVIEW_MD", "KB_INDEX_MD", "PROJECT_HOME_MD", "PROJECT_GOAL_MD", "PAGE_HTML",
    "normalize_prop_status", "north_star_text", "count_four_state", "expand_focus_ids",
    "extract_goal_line", "extract_goal_criteria_with_progress", "extract_notebook_sections", "extract_notebook_highlights",
    "extract_paper_gate_line", "format_paper_gate_badge", "find_recent_run_specs",
    "summarize_hub_for_ai", "write_hub_state", "load_hub_state",
    "render_global_overview_md", "render_kb_index_md", "render_project_md", "render_project_goal_md", "write_markdown_views",
]


def normalize_prop_status(raw: str | None) -> str:
    return _STATUS_MAP.get(str(raw or "unproven").strip().lower(), "unproven")


def north_star_text(raw: Any) -> str:
    """Resolve either flat string/dict or versioned `{current, versions: [{id, statement}]}` north star."""
    if isinstance(raw, dict):
        cur, versions = str(raw.get("current") or "").strip(), raw.get("versions")
        if isinstance(versions, list) and versions:
            chosen = next((v for v in versions if isinstance(v, dict) and str(v.get("id") or "").strip() == cur), None) if cur else None
            if chosen is None and isinstance(versions[-1], dict):
                chosen = versions[-1]
            if isinstance(chosen, dict) and (stmt := str(chosen.get("statement") or chosen.get("goal") or chosen.get("text") or "").strip()):
                vid = str(chosen.get("id") or cur).strip()
                return f"{vid}：{stmt}" if vid else stmt
        return str(raw.get("statement") or raw.get("goal") or raw.get("text") or "").strip()
    return str(raw or "").strip()


def count_four_state(props: list[dict[str, Any]]) -> dict[str, int]:
    counts = {"confirmed": 0, "unproven": 0, "falsified": 0, "out_of_domain": 0, "retired": 0}
    for p in props:
        st = normalize_prop_status(p.get("status"))
        counts[st] = counts.get(st, 0) + 1
    return counts


def _atomic_write(path: Path, text: str) -> Path:
    target = Path(path).resolve()
    _kfs.atomic_write_text(target, text, encoding="utf-8", newline="\n")
    return target


def extract_notebook_highlights(root: Path | None, limit: int = 8) -> list[str]:
    out: list[str] = []
    for sec in extract_notebook_sections(root, max_items_per_sec=limit, max_total=limit):
        out.extend(sec["items"])
        if len(out) >= limit:
            break
    return out[:limit]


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


def format_paper_gate_badge(raw: str, *, ultra_compact: bool = False) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    m_err, m_sor, m_wrn = re.search(r"errors\s+(\d+)", s), re.search(r"sorry\s+(\d+)", s), re.search(r"warnings\s+(\d+)", s)
    if m_err and m_sor:
        err_n, sor_n, wrn_n = int(m_err.group(1)), int(m_sor.group(1)), int(m_wrn.group(1)) if m_wrn else 0
        icon = "✅" if (err_n == 0 and sor_n == 0) else "⚠️"
        if ultra_compact:
            return (f"{icon} 0错" + (f"·{wrn_n}警" if wrn_n else "")) if (err_n == 0 and sor_n == 0) else f"{icon} {err_n}错·{sor_n}sorry"
        return f"{icon} {err_n} errors · {sor_n} sorry" + (f" · {wrn_n} 警告" if wrn_n else "")
    return s.replace("|", "·")


def find_recent_run_specs(root: Path | None, limit: int = 5) -> list[dict[str, Any]]:
    if not root or not root.is_dir():
        return []
    found: list[tuple[float, dict[str, Any]]] = []
    for base in (root / "runs", root / "experiments"):
        if not base.is_dir():
            continue
        for sp in base.rglob("run_spec.sealed.json"):
            try:
                data, mt = json.loads(sp.read_text(encoding="utf-8-sig")), sp.stat().st_mtime
            except (OSError, ValueError):
                continue
            if isinstance(data, dict) and data.get("run_id"):
                found.append((mt, {
                    "run_id": str(data.get("run_id") or ""), "proposition": str(data.get("proposition") or ""),
                    "sealed_at": str(data.get("sealed_at") or ""), "eval_hash": data.get("eval_hash"),
                    "pass_line": str(data.get("pass_line") or ""), "falsify_line": str(data.get("falsify_line") or ""),
                }))
    found.sort(key=lambda x: x[0], reverse=True)
    return [x[1] for x in found[:limit]]


def _format_job_progress(j: dict[str, Any], *, compact: bool = False) -> str:
    parts: list[str] = []
    lbl = str(j.get("progress_label") or "").strip()
    if compact and j.get("pct") is not None:
        parts.append(f"{float(j['pct']):.1f}%")
    elif lbl:
        parts.append(lbl)
    elif j.get("pct") is not None:
        parts.append(f"{float(j['pct']):.1f}%")
    if j.get("eta_zh"):
        eta = str(j["eta_zh"]).strip()
        if clk := str(j.get("eta_clock") or "").strip().removeprefix("约 ").strip():
            eta += f" ({clk})" if compact else f"（约 {clk}）"
        parts.append(eta)
    if parts:
        txt = " · ".join(parts)
        return f"⚠️ {txt}" if j.get("eta_warn") else txt
    return str(j.get("queue_zh") or j.get("status_zh") or j.get("status") or "")


def _compact_gpu_label(raw: Any) -> str:
    s = str(raw or "").strip()
    if "," in s:
        gpus = [x.strip() for x in s.split(",") if x.strip()]
        return "/".join(gpus[:2]) + ("+" if len(gpus) > 2 else "")
    return s or "—"


def _format_rds_state_inline(rs: dict[str, Any] | None) -> str:
    """Compact 1-line promotion-only slot summary (`<=4` named slots + latest anonymous delta probe)."""
    if not isinstance(rs, dict):
        return ""
    slots = rs.get("slots") if isinstance(rs.get("slots"), dict) else {}
    bits: list[str] = []
    for key, sym in (("champion", "★"), ("baseline", "☆")):
        if isinstance((item := slots.get(key)), dict) and item.get("human_name"):
            bits.append(f"{sym} {escape_obsidian_inline(item['human_name'])}")
    for ch in (slots.get("challengers") or [])[:2]:
        if isinstance(ch, dict) and ch.get("human_name"):
            bits.append(f"△ {escape_obsidian_inline(ch['human_name'])}")
    probes = [p for p in (rs.get("anonymous_probes") or []) if isinstance(p, dict)]
    if probes and (d_lbl := str(probes[-1].get("delta_label") or "").strip()):
        m_d = str(probes[-1].get("metric_delta") or "").strip()
        bits.append(escape_obsidian_inline(f"{d_lbl} ({m_d})" if m_d else d_lbl))
    if tombs := [t for t in (rs.get("tombstones") or []) if isinstance(t, dict)]:
        bits.append(f"✗ {len(tombs)} 禁区")
    return " · ".join(bits)


def _render_rds_state_section(rs: dict[str, Any] | None) -> list[str]:
    """Render silent `.rds/state.json` `<=4` promoted slots, anonymous delta probes, and `✗` tombstones."""
    if not isinstance(rs, dict):
        return []
    slots = rs.get("slots") if isinstance(rs.get("slots"), dict) else {}
    probes = [p for p in (rs.get("anonymous_probes") or []) if isinstance(p, dict)]
    tombs = [t for t in (rs.get("tombstones") or []) if isinstance(t, dict)]
    named = [x for x in (slots.get("champion"), slots.get("baseline"), *(slots.get("challengers") or [])[:2]) if isinstance(x, dict) and x.get("human_name")]
    if not named and not probes and not tombs:
        return []
    out = ["", "## 命名槽位与探索探针", ""]
    track = rs.get("active_main_track") if isinstance(rs.get("active_main_track"), dict) else {}
    if track.get("title"):
        out.append(f"- **主线**：{escape_obsidian_inline(track['title'])}" + (f" · Round {track['round_id']}" if track.get("round_id") else ""))
    for item in named[:4]:
        ev = f"（{format_evidence_chip(str(item['evidence_ref']))}）" if item.get("evidence_ref") else ""
        out.append(f"- {item.get('slot', '')} **{escape_obsidian_inline(str(item.get('human_name') or ''))}**{ev}")
    for pr in probes[-4:]:
        lbl = escape_obsidian_inline(str(pr.get("delta_label") or f"★ + {pr.get('human_delta_phrase') or pr.get('config_diff') or 'probe'}"))
        out.append(f"- 匿名探针：{lbl}" + (f" → {escape_obsidian_inline(str(pr['metric_delta']))}" if pr.get("metric_delta") else ""))
    for tb in tombs[:4]:
        mc, sm = escape_obsidian_inline(str(tb.get("mechanism_class") or "")), escape_obsidian_inline(str(tb.get("human_summary") or ""))
        out.append(f"- ✗ `{mc}` — {sm}" if sm else f"- ✗ `{mc}`")
    return out


def summarize_hub_for_ai(state: dict[str, Any], *, project_root: Path | None = None, include_all: bool = False) -> dict[str, Any]:
    """Build a compact AI projection directly from canonical `hub_state.json` (zero drift vs. HTML/MD)."""
    vault_root = Path(str(state.get("vault_root") or "")) if state.get("vault_root") else None
    colab, quota = state.get("colab") or {}, state.get("ai_quota") or {}
    projects, programs = state.get("projects") or [], state.get("programs") or []
    guard, storage = state.get("resource_guard") or {}, state.get("storage_guard") or {}

    active_jobs = [
        {"name": j.get("name"), "project": j.get("project"), "gpu": j.get("gpu"), "status": j.get("status"), "progress": _format_job_progress(j)}
        for j in (colab.get("jobs") or []) if isinstance(j, dict) and j.get("status") in ("running", "queued")
    ]
    alerts = [
        {"label": a.get("label") or a.get("provider"), "pace": a.get("pace_zh") or a.get("pace"), "remaining_pct": a.get("remaining_pct"), "detail": a.get("detail_zh") or ""}
        for a in (quota.get("accounts") or []) if isinstance(a, dict) and a.get("tone") == "err"
    ]
    norm_root = str(project_root.resolve()).lower() if (project_root and project_root.exists()) else ""
    matched_proj, all_rows = None, []
    for pr in projects:
        if pr.get("status") != "active":
            continue
        pr_root = str(pr.get("root") or "").strip()
        pr_norm = str(Path(pr_root).resolve()).lower() if (pr_root and Path(pr_root).exists()) else pr_root.lower()
        pg, lib = _find_program_for(str(pr.get("name") or ""), programs), str(pr.get("library") or "").strip()
        row: dict[str, Any] = {
            "name": pr.get("name"), "role": pr.get("role"), "mode": pr.get("mode"),
            "ddl": pr.get("ddl_zh") or "", "focus": pr.get("focus") or "",
            "paper_gate": pr.get("paper_gate") or "", "four_state": (pg.get("counts") if pg else None),
            "overview_md": str((vault_root / lib / PROJECT_HOME_MD).resolve()) if (vault_root and lib) else None,
        }
        if isinstance((rs := pr.get("rds_state")), dict):
            row["rds_state"] = {
                "active_main_track": (rs.get("active_main_track") or {}).get("title", ""),
                "slots": _format_rds_state_inline(rs),
                "anonymous_probes_count": len(rs.get("anonymous_probes") or []),
                "tombstones_count": len(rs.get("tombstones") or []),
            }
        all_rows.append(row)
        if norm_root and pr_norm == norm_root and (matched_proj is None or pr.get("is_root_owner")):
            matched_proj = row

    c_counts = colab.get("counts") if isinstance(colab.get("counts"), dict) else {}
    recent_done = [
        {"name": j.get("name"), "project": j.get("project"), "gpu": j.get("gpu"), "status": j.get("status"), "updated": j.get("updated")}
        for j in (colab.get("jobs") or []) if isinstance(j, dict) and j.get("status") in ("done", "salvaged", "cancelled", "failed")
    ][:6]
    out: dict[str, Any] = {
        "generated_at": state.get("generated_at"),
        "vault_overview_md": str((vault_root / OVERVIEW_MD).resolve()) if vault_root else None,
        "kb_index_md": str((vault_root / KB_INDEX_MD).resolve()) if vault_root else None,
        "active_projects": len(all_rows), "kb_total": len(state.get("knowledge") or []),
        "anti_default_total": sum(1 for k in (state.get("knowledge") or []) if k.get("anti_default")),
        "compute": {
            "colab_cu": colab.get("total_cu"), "colab_rate": colab.get("total_rate"),
            "running_total": int(c_counts.get("running", colab.get("running_total") or 0)),
            "queued_total": int(c_counts.get("queued", colab.get("queued_total") or 0)),
            "active_jobs": active_jobs[:6], "recent_finished": recent_done, "local_gpu": colab.get("local_gpu"),
            "resource_guard": {
                "max_cpu_threads": guard.get("max_cpu_threads"),
                "vram_fraction": guard.get("vram_fraction"),
                "min_free_vram_gb": guard.get("min_free_vram_gb"),
            } if guard else None,
            "storage_guard": {
                "hot_weights_root": storage.get("hot_weights_root"),
                "cold_archive_root": storage.get("cold_archive_root"),
                "system_scratch_max_gb": storage.get("system_scratch_max_gb"),
                "alerts": storage.get("alerts") or [],
            } if storage else None,
        },
        "quota_alerts": alerts[:6], "current_project": matched_proj,
    }
    if include_all:
        out["all_projects"] = all_rows
    return out


def write_hub_state(vault: Path, payload: dict[str, Any]) -> Path:
    return _atomic_write(vault.resolve() / STATE_REL, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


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
        return "[" + ", ".join(_yaml_scalar(x) for x in val) + "]"
    raw = str(val or "").replace("\r", " ").replace("\n", " ").strip()
    if not raw or raw.lower() in _YAML_RESERVED or raw[0] in ("-", "?", ":", " ") or any(ch in _YAML_SPECIAL_CHARS for ch in raw):
        return '"' + raw.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return raw


def _render_frontmatter(fields: dict[str, Any]) -> str:
    return "\n".join(["---", *(f"{k}: {_yaml_scalar(v)}" for k, v in fields.items() if v is not None and v != ""), "---"])


def _slug(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_\-\u4e00-\u9fff]+", "-", str(name or "").strip()).strip("-").lower() or "project"


def _find_program_for(proj_name: str, programs: list[dict[str, Any]]) -> dict[str, Any] | None:
    target = proj_name.strip().lower()
    return next((pg for pg in programs if target in [x.strip().lower() for x in str(pg.get("project") or "").split("/")]), None)


def _jobs_for_project(proj_name: str, colab: dict[str, Any]) -> list[dict[str, Any]]:
    t = proj_name.strip().lower()
    return [j for j in (colab.get("jobs") or []) if isinstance(j, dict) and (jp := str(j.get("project") or "").strip().lower()) and (jp == t or (t and (t in jp or jp in t)))]


def _list_library_docs(vault: Path, lib_rel: str) -> tuple[list[str], list[str]]:
    lib_dir = vault / lib_rel
    if not lib_dir.is_dir():
        return [], []
    pdfs, mds = [], []
    for p in sorted(lib_dir.rglob("*")):
        if not p.is_file():
            continue
        rel_lib = p.relative_to(lib_dir)
        if any(part in _SKIP_LIB_DIRS or part.startswith(".") for part in rel_lib.parts[:-1]) or rel_lib.as_posix() in (PROJECT_HOME_MD, PROJECT_GOAL_MD):
            continue
        rel_v = p.relative_to(vault).as_posix()
        (pdfs if p.suffix.lower() == ".pdf" else mds if p.suffix.lower() == ".md" else []).append(rel_v)
    return pdfs[:12], mds[:24]


def _compact_four_state(counts: dict[str, int]) -> str:
    parts = [f"{_STATUS_ICON[k]}{counts[k]}" for k in ("confirmed", "unproven", "falsified", "out_of_domain") if counts.get(k)]
    return " ".join(parts) if parts else "—"


def _short_ddl(pr: dict[str, Any]) -> str:
    mode, days = str(pr.get("mode_zh") or pr.get("mode") or ""), pr.get("days_left")
    return (f"{mode} · 剩 {days} 天" if days >= 0 else f"{mode} · 过 {-days} 天") if isinstance(days, int) else mode


def _render_bullet_with_subclauses(text: str, *, prefix: str = "") -> list[str]:
    """Render one bullet; if it packs numbered `(1)...(2)...` or `(a)...(b)...` clauses, split cleanly."""
    lead, subs = split_numbered_clauses(text)
    if not subs:
        return [f"{prefix}- {escape_obsidian_inline(text)}"]
    return [f"{prefix}- {escape_obsidian_inline(lead)}" if lead else f"{prefix}- 要点拆解：", *(f"{prefix}  - {escape_obsidian_inline(sub)}" for sub in subs)]


def render_global_overview_md(payload: dict[str, Any]) -> str:
    """Project `hub_state.json` into a clean, scannable Vault root `00-科研总览.md`."""
    projects, programs = payload.get("projects") or [], payload.get("programs") or []
    colab, quota = payload.get("colab") or {}, payload.get("ai_quota") or {}
    knowledge, guard, storage = payload.get("knowledge") or [], payload.get("resource_guard") or {}, payload.get("storage_guard") or {}
    disk_alerts = list(storage.get("alerts") or [])

    active_res = [p for p in projects if p.get("status") == "active" and p.get("role") == "research"]
    active_tools = [p for p in projects if p.get("status") == "active" and p.get("role") != "research"]
    anti_n = sum(1 for k in knowledge if k.get("anti_default"))
    c_counts = colab.get("counts") if isinstance(colab.get("counts"), dict) else {}
    running_total, queued_total = int(c_counts.get("running", colab.get("running_total") or 0)), int(c_counts.get("queued", colab.get("queued_total") or 0))
    active_jobs = [j for j in (colab.get("jobs") or []) if isinstance(j, dict) and j.get("status") in ("running", "queued")]
    warn_jobs = [j for j in active_jobs if j.get("eta_warn")]
    alerts = [a for a in (quota.get("accounts") or []) if isinstance(a, dict) and a.get("tone") == "err"]

    fm = _render_frontmatter({
        "type": "rds-hub", "generated_by": "rds/hub", "updated": payload.get("generated_at", ""),
        "active_projects": len(active_res), "running_jobs": running_total, "queued_jobs": queued_total,
        "colab_cu": colab.get("total_cu"), "quota_alerts": len(alerts), "kb_total": len(knowledge),
        "anti_default_total": anti_n, "tags": ["rds/hub", "rds/auto"],
    })
    cu, rate, lg = colab.get("total_cu"), colab.get("total_rate"), colab.get("local_gpu") or {}
    cu_s = f"`{cu} CU`（{rate} CU/h）" if cu is not None else "未连接"
    lg_s = f"`{lg.get('name')}` {lg.get('status_zh') or ''}（{lg.get('util_pct', 0)}% · {lg.get('mem_used_gb', 0)}/{lg.get('mem_total_gb', 0)} GB）" if lg.get("name") else "无本地 GPU"

    lines = [
        fm, "", f"> [!abstract] 科研全局速览 · {payload.get('generated_at', '')}",
        f"> - **算力与任务**：Colab {cu_s} · 运行 `{running_total}` / 排队 `{queued_total}` · 本地 {lg_s}",
        f"> - **课题与知识**：活跃研究 **`{len(active_res)}`** 项 · 知识库 **`{len(knowledge)}`** 条（反默认 **`{anti_n}`** 条）",
        f"> - **直达入口**：[[{PAGE_HTML}|交互科研指挥台]] · [[{KB_INDEX_MD[:-3]}|知识与反默认索引]] · 同源 `rds status --ai`",
    ]
    if warn_jobs or alerts or disk_alerts:
        lines.extend(["", f"> [!warning] 需要关注（{len(warn_jobs) + len(alerts) + len(disk_alerts)} 项）"])
        lines.extend(f"> - **磁盘红线**：{escape_obsidian_inline(da)}" for da in disk_alerts[:4])
        lines.extend(f"> - **任务异常** `{j.get('name')}`（{j.get('project')} / {j.get('gpu')}）：{_format_job_progress(j, compact=True)}" for j in warn_jobs[:4])
        for a in alerts[:6]:
            rem = f"剩余 `{a.get('remaining_pct')}%`" if a.get("remaining_pct") is not None else str(a.get("balance") or "")
            lines.append(f"> - **配额告警** {a.get('label') or a.get('provider')}：{a.get('pace_zh')}（{rem}{(' · ' + a['detail_zh']) if a.get('detail_zh') else ''}）")

    if frontier_ev := ((payload.get("frontier") or {}).get("events") or [])[:8]:
        lines.extend(["", "## 前沿时间线（外界最新论文 × 近 72h 推进）", ""])
        for ev in frontier_ev:
            src = "🌐" if ev.get("source") == "external_frontier" else ("⚡" if ev.get("source") == "timeline" else "🖥️")
            tr_s = escape_obsidian_inline(str(ev.get("track") or "global"))
            sum_s = escape_obsidian_inline(first_complete_clause(str(ev.get("summary") or ""), max_len=180))
            lines.append(f"- {src} `{str(ev.get('ts') or '')[:16]}` · **{tr_s}** — {sum_s}")

    lines.extend(["", "## 活跃研究课题", ""])
    for pr in active_res:
        name, lib = str(pr.get("name") or ""), str(pr.get("library") or "").strip()
        link = f"[[{lib}/{PROJECT_HOME_MD[:-3]}|{name}]]" if lib else f"**{name}**"
        pg = _find_program_for(name, programs)
        badges = [_short_ddl(pr)]
        if pg:
            badges.append(_compact_four_state(pg.get("counts") or count_four_state(pg.get("propositions") or [])))
        elif pr.get("paper_gate"):
            badges.append(format_paper_gate_badge(pr["paper_gate"], ultra_compact=True))
        if pr.get("has_goal_md") and lib:
            badges.append(f"[[{lib}/{PROJECT_GOAL_MD[:-3]}|🎯 GOAL]]")
        lines.append(f"- **{link}** · {' · '.join(b for b in badges if b)}")
        ns = str(pr.get("north_star") or (pg.get("north_star") if pg else "") or (pr.get("goal") if pr.get("mode") == "program" else "")).strip()
        focus_txt = str(pr.get("focus") or "").strip()
        if pr.get("mode") == "program" and ns:
            lines.append(f"  - **北极星**：{escape_obsidian_inline(first_complete_clause(ns, max_len=150))}")
            if focus_txt and focus_txt != ns:
                lines.append(f"  - **当前主攻**：{escape_obsidian_inline(first_complete_clause(focus_txt, max_len=140))}")
        else:
            lines.append(f"  - {escape_obsidian_inline(first_complete_clause(str(focus_txt or pr.get('description') or '—'), max_len=140))}")
        if slot_line := _format_rds_state_inline(pr.get("rds_state")):
            lines.append(f"  - **槽位**：{slot_line}")

    if active_tools:
        lines.extend(["", "**工具基础设施**", *(f"- **`{pr.get('name')}`** — {safe_clip(escape_obsidian_inline(pr.get('description') or ''), 96)}" for pr in active_tools)])

    lines.extend(["", "## 在跑实验与本机护栏", ""])
    if guard or storage:
        lines.append("> [!info] 本机资源与存储红线")
        if guard:
            lines.append(
                f"> - **算力红线**：CPU 上限 `{guard.get('max_cpu_threads')}/{guard.get('cpu_logical')}` 线程（`{guard.get('process_priority')}`）· "
                f"RAM 预留 `≥ {guard.get('min_free_ram_gb')} GB` · VRAM 上限 `{int(round(float(guard.get('vram_fraction') or 0) * 100))}%`（预留 `≥ {guard.get('min_free_vram_gb')} GB`）"
            )
        if storage and (storage.get("volumes") or storage.get("hot_weights_root")):
            vols_s = " · ".join(f"`{v['mount']}` {v['media']} 剩 {v['free_gb']:.0f}/{v['total_gb']:.0f} GB" for v in (storage.get("volumes") or [])[:4])
            hot_s = f"热权重({storage.get('hot_media', 'SSD')}) `{storage.get('hot_weights_root')}`"
            cold_s = f"冷归档({storage.get('cold_media', 'HDD')}) `{storage.get('cold_archive_root')}`"
            lines.append(f"> - **存储分级**：{hot_s} · {cold_s} · 系统盘 scratch 上限 `{storage.get('system_scratch_max_gb', 5):.0f} GB`")
            if vols_s:
                lines.append(f"> - **磁盘余量**：{vols_s}")
        lines.append("")
    if active_jobs:
        lines.extend(["| 任务（课题） | 卡型 / 账号 | 进度与预计完工 |", "| --- | --- | --- |"])
        for j in active_jobs[:12]:
            gpu, acc = _compact_gpu_label(j.get("gpu")), str(j.get("account") or "").strip()
            slot = f"{gpu} · {acc}" if (acc and acc != "—") else gpu
            lines.append(f"| `{esc_cell(j.get('name'), 34)}` · {esc_cell(j.get('project'), 16)} | {esc_cell(slot, 24)} | {esc_cell(_format_job_progress(j, compact=True), 42)} |")
    else:
        lines.append("- 当前无在跑或排队任务。")
    return "\n".join(lines).rstrip() + "\n"


def render_kb_index_md(payload: dict[str, Any]) -> str:
    """Project JSONL knowledge items into structured anti-default cards + foldable per-project archives."""
    knowledge = payload.get("knowledge") or []
    anti = [k for k in knowledge if k.get("anti_default")]
    prim_n, dead_n = sum(1 for k in knowledge if k.get("kind") == "primitive"), sum(1 for k in knowledge if k.get("kind") == "dead_end")

    fm = _render_frontmatter({
        "type": "rds-kb-index", "generated_by": "rds/hub", "updated": payload.get("generated_at", ""),
        "kb_total": len(knowledge), "anti_default_total": len(anti), "tags": ["rds/kb", "rds/anti-default", "rds/auto"],
    })
    lines = [
        fm, "", f"[[{OVERVIEW_MD[:-3]}|← 返回科研总览]] · [[{PAGE_HTML}|交互指挥台]]", "",
        f"> [!abstract] 知识库与反默认认知 · 共 {len(knowledge)} 条",
        f"> ⚡ 反默认认知 **`{len(anti)}`** · 🟢 保留原语 **`{prim_n}`** · 🚫 避坑禁区 **`{dead_n}`** · 📌 实践与资产 **`{max(0, len(knowledge) - prim_n - dead_n)}`**",
        "", "## 反默认认知置顶", "",
    ]
    if not anti:
        lines.append("- 暂无反默认认知条目。")
    for item in anti:
        parsed = parse_knowledge_statement(item.get("statement") or "")
        badge = f" · {parsed['badge']}" if parsed.get("badge") else ""
        evs = [format_evidence_chip(e) for e in (item.get("evidence") or []) if str(e).strip()]
        lines.append(f"> [!warning] `{item.get('id')}` · {escape_obsidian_inline(parsed.get('title') or item.get('id'))}")
        if parsed.get("structured") == "anti":
            if badge:
                lines.append(f"> _{item.get('project')}{badge}_")
            lines.append(f"> - **默认直觉**：{escape_obsidian_inline(parsed['intuition'])}")
            lead, subs = split_numbered_clauses(parsed["finding"])
            if subs:
                lines.append(f"> - **最新认知**：{escape_obsidian_inline(lead)}" if lead else "> - **最新认知**：")
                lines.extend(f">   - {escape_obsidian_inline(sub)}" for sub in subs)
            else:
                lines.append(f"> - **最新认知**：{escape_obsidian_inline(parsed['finding'])}")
            if pr_parts := [x for x in (parsed.get("premise"), parsed.get("replace")) if x]:
                lines.append(f"> - **边界 / 替换**：{escape_obsidian_inline('；'.join(pr_parts))}")
        else:
            lines.append(f"> {escape_obsidian_inline(item.get('statement'))}")
        if evs:
            lines.append(f"> - **证据**：{' · '.join(evs[:4])}")
        lines.append("")

    by_proj: dict[str, list[dict[str, Any]]] = {}
    for item in knowledge:
        by_proj.setdefault(str(item.get("project") or "未分组"), []).append(item)
    lines.extend(["## 按课题归档（点击展开）", ""])
    for proj, items in sorted(by_proj.items()):
        bits = [b for b in (
            f"⚡反默认 {sum(1 for x in items if x.get('anti_default'))}" if any(x.get("anti_default") for x in items) else "",
            f"🟢原语 {sum(1 for x in items if x.get('kind') == 'primitive')}" if any(x.get("kind") == "primitive" for x in items) else "",
            f"🚫禁区 {sum(1 for x in items if x.get('kind') == 'dead_end')}" if any(x.get("kind") == "dead_end" for x in items) else "",
        ) if b]
        sub_hint = f"（{' · '.join(bits)}）" if bits else ""
        lines.extend([f"> [!note]- {proj} · 共 {len(items)} 条 {sub_hint}".rstrip(), ">"])
        for item in items:
            parsed = parse_knowledge_statement(item.get("statement") or "")
            icon = "⚡" if item.get("anti_default") else _KIND_ICON.get(str(item.get("kind") or ""), "📌")
            head = escape_obsidian_inline(parsed.get("title") or "")
            evs = [format_evidence_chip(e) for e in (item.get("evidence") or [])[:2] if str(e).strip()]
            ev_s = f"（{' · '.join(evs)}）" if evs else ""
            if parsed.get("structured") == "anti":
                lines.extend([
                    f"> - {icon} **`{item.get('id')}`** **{head}**{ev_s}",
                    f">   - *直觉*：{escape_obsidian_inline(parsed['intuition'])}",
                    f">   - *新知*：{escape_obsidian_inline(parsed['finding'])}",
                ])
            elif parsed.get("structured") == "kv":
                lines.extend([f"> - {icon} **`{item.get('id')}`** **{head}**{ev_s}", f">   - {escape_obsidian_inline(shorten_abs_paths(parsed['body']))}"])
            else:
                lines.append(f"> - {icon} **`{item.get('id')}`** {escape_obsidian_inline(shorten_abs_paths(item.get('statement') or ''))}{ev_s}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _render_proposition_lines(props: list[dict[str, Any]], *, prefix: str = "") -> list[str]:
    out: list[str] = []
    for p in props:
        icon = _STATUS_ICON.get(normalize_prop_status(p.get("status")), "•")
        out.append(f"{prefix}- {icon} **`{p.get('id')}`** — {escape_obsidian_inline(shorten_abs_paths(str(p.get('title') or '')))}")
        if res_txt := str(p.get("result") or "").strip():
            out.append(f"{prefix}  - *实测*：{escape_obsidian_inline(safe_clip(res_txt, 200))}")
    return out


def _goal_section_headings(goal_md_text: str) -> list[str]:
    return [h for ln in str(goal_md_text or "").splitlines() if ln.startswith("## ") and (h := ln[3:].strip()) and not h.startswith("归档")][:6]


def render_project_goal_md(proj: dict[str, Any], payload: dict[str, Any]) -> str:
    """Project a project's canonical repo `GOAL.md` as a clean read-only Obsidian Vault mirror."""
    name, lib = str(proj.get("name") or ""), str(proj.get("library") or "").strip()
    src_goal = str(Path(proj["root"]) / "GOAL.md") if proj.get("root") else "GOAL.md"
    fm = _render_frontmatter({
        "type": "rds-goal", "generated_by": "rds/hub", "project": name, "source": src_goal,
        "updated": payload.get("generated_at", ""), "tags": ["rds/goal", f"rds/{_slug(name)}", "rds/auto"],
    })
    home_link = f"[[{lib}/{PROJECT_HOME_MD[:-3]}|← {name} 总览]] · " if lib else ""
    body_lines, in_code = [], False
    for ln in str(proj.get("goal_md_text") or "").splitlines():
        if ln.strip().startswith("```"):
            in_code = not in_code
            body_lines.append(ln)
        elif in_code or ln.strip().startswith("$$"):
            body_lines.append(ln)
        else:
            body_lines.append(escape_obsidian_inline(sanitize_markdown_links(ln)))
    return "\n".join([
        fm, "", f"{home_link}[[{OVERVIEW_MD[:-3]}|科研总览]] · [[{PAGE_HTML}|交互指挥台]]", "",
        f"> [!info] 只读同源镜像 · 更新于 {payload.get('generated_at', '')}",
        f"> 本页由 `rds hub` 自动同步自 `{src_goal}`；修订北极星请直接编辑代码仓内 `GOAL.md`。", "", *body_lines,
    ]).rstrip() + "\n"


def render_project_md(proj: dict[str, Any], payload: dict[str, Any], vault: Path, *, frontmatter: dict[str, Any]) -> str:
    """Purely project one RDS project's live state into a crisp, executive-grade Obsidian brief."""
    name, lib = str(proj.get("name") or ""), str(proj.get("library") or "").strip()
    pg = _find_program_for(name, payload.get("programs") or [])
    jobs = _jobs_for_project(name, payload.get("colab") or {})
    kb_items = [k for k in (payload.get("knowledge") or []) if str(k.get("project") or "").lower() in (name.lower(), _slug(name))]

    ddl_tag = f" · {proj['ddl_zh']}" if proj.get("ddl_zh") else ""
    gate_badge = format_paper_gate_badge(proj.get("paper_gate") or "")
    north_star = str(proj.get("north_star") or (pg.get("north_star") if pg else "") or proj.get("goal") or "").strip()
    focus = str(proj.get("focus") or (pg.get("focus_note") if pg else "") or "").strip()
    active_jobs = [j for j in jobs if j.get("status") in ("running", "queued")]
    goal_link = f"[[{lib}/{PROJECT_GOAL_MD[:-3]}|🎯 完整总目标（GOAL）]]" if (proj.get("has_goal_md") and lib) else ""

    parent_nav = ""
    if proj.get("root") and not proj.get("is_root_owner", True):
        pr_norm = str(proj.get("root") or "").strip().lower()
        for other in (payload.get("projects") or []):
            if other.get("is_root_owner") and str(other.get("root") or "").strip().lower() == pr_norm and other.get("library"):
                parent_nav = f" · 主仓 [[{other['library']}/{PROJECT_HOME_MD[:-3]}|{other['name']}]]"
                break

    nav_bits = [f"[[{OVERVIEW_MD[:-3]}|← 科研总览]]", f"[[{PAGE_HTML}|交互指挥台]]", f"[[{KB_INDEX_MD[:-3]}|知识索引]]"]
    if goal_link:
        nav_bits.append(goal_link)
    lines = [_render_frontmatter(frontmatter), "", " · ".join(nav_bits) + parent_nav, "", f"> [!abstract] {name} · {proj.get('mode_zh') or proj.get('mode')}{ddl_tag}"]
    if proj.get("description"):
        lines.append(f"> - **定位**：{escape_obsidian_inline(proj['description'])}")
    if focus:
        lines.append(f"> - **当前主攻**：{escape_obsidian_inline(focus)}")
    if status_bits := [b for b in (f"论文门禁 {gate_badge}" if gate_badge else "", f"在跑/排队 `{len(active_jobs)}` 项" if active_jobs else "") if b]:
        lines.append(f"> - **状态**：{' · '.join(status_bits)}")
    if proj.get("root"):
        lines.append(f"> - **代码目录**：`{proj['root']}`")

    if north_star or goal_link:
        lines.extend(["", "> [!tip] 北极星与长期总目标（GOAL）"])
        if north_star:
            lines.append(f"> {escape_obsidian_inline(north_star)}")
        gc = proj.get("goal_criteria") or {}
        for sm in (gc.get("summary") or []):
            if sm.get("label") not in ("四条件进度", "条件进度"):
                lines.append(f"> - **{sm['label']}**：{escape_obsidian_inline(sm['text'])}")
        for cond in (gc.get("conditions") or []):
            pct_s = f" · **`{cond['pct']:.1f}%`**" + (f"（`{cond['fraction']}`）" if cond.get("fraction") else "") if cond.get("pct") is not None else ""
            body_s = f"：{escape_obsidian_inline(cond['summary'])}" if cond.get("summary") else ""
            lines.append(f"> - **`{cond['code']}` {escape_obsidian_inline(cond['label'])}**{pct_s}{body_s}")
        if goal_link:
            heads = _goal_section_headings(proj.get("goal_md_text") or "")
            sec_hint = f"（含：{' · '.join(heads)}）" if heads else ""
            lines.append(f"> - **完整原文**：{goal_link}{sec_hint}")

    if proj.get("constraints"):
        lines.extend(["", "> [!warning] 硬约束与红线", *(f"> - {escape_obsidian_inline(c)}" for c in proj["constraints"])])

    fr = proj.get("freshness") or {}
    if fr.get("stale"):
        lines.extend(["", f"> [!caution] 台账滞后提醒（{escape_obsidian_inline(fr.get('ref_ledger') or 'STATUS.md')} 落后 {fr.get('ref_lag_hours', 0)}h）"])
        lines.extend(f"> - `{a['path']}`（{a['mtime']} · {a['kind']}）" for a in (fr.get("newer_artifacts") or [])[:4])
        if fr.get("kb_lag"):
            lines.append(f"> - 子线知识库领先：{escape_obsidian_inline('; '.join(fr['kb_lag'][:2]))}")

    lines.extend(_render_rds_state_section(proj.get("rds_state")))

    runs = proj.get("recent_runs") or []
    if active_jobs or runs:
        lines.extend(["", "## 在跑任务与封存实验", ""])
        if active_jobs:
            lines.extend(["| 任务 | 卡型 / 账号 | 进度与预计完工 |", "| --- | --- | --- |"])
            for j in active_jobs[:8]:
                acc = str(j.get("account") or "").strip()
                slot = f"{_compact_gpu_label(j.get('gpu'))} · {acc}" if (acc and acc != "—") else _compact_gpu_label(j.get("gpu"))
                lines.append(f"| `{esc_cell(j.get('name'), 36)}` | {esc_cell(slot, 24)} | {esc_cell(_format_job_progress(j, compact=True), 44)} |")
        if runs:
            if active_jobs:
                lines.append("")
            for r in runs[:5]:
                eh = f" · `eval_hash={r['eval_hash']}`" if r.get("eval_hash") else ""
                p_line, f_line = r.get("pass_line"), r.get("falsify_line")
                lines.append(f"- **封存 `{r.get('run_id')}`**（命题 `{r.get('proposition')}` · {r.get('sealed_at', '')[:10]}{eh}）：通过线 `{p_line}` / 证伪线 `{f_line}`")

    sections = proj.get("notebook_sections") or ([{"title": "核心要点", "is_secondary": False, "items": proj["notebook_highlights"]}] if proj.get("notebook_highlights") else [])
    if sections:
        lines.extend(["", "## 核心机制与当前要点", ""])
        open_count = 0
        for idx, sec in enumerate(sections):
            if not (items := sec.get("items") or []):
                continue
            sec_title = escape_obsidian_inline(sec.get("title") or "要点")
            if bool(sec.get("is_secondary")) or (idx > 0 and open_count >= 5):
                lines.append(f"> [!{'tip' if sec.get('is_secondary') else 'note'}]- {sec_title}（{len(items)} 条）")
                for it in items:
                    lines.extend(_render_bullet_with_subclauses(it, prefix="> "))
                lines.append("")
            else:
                if len(sections) > 1:
                    lines.extend([f"### {sec_title}", ""])
                shown, rest = (items[:4], items[4:]) if len(items) > 5 else (items, [])
                for it in shown:
                    lines.extend(_render_bullet_with_subclauses(it))
                open_count += len(shown)
                if rest:
                    lines.extend(["", f"> [!note]- 展开本节其余要点（{len(rest)} 条）"])
                    for it in rest:
                        lines.extend(_render_bullet_with_subclauses(it, prefix="> "))
                lines.append("")
        if lines and lines[-1] == "":
            lines.pop()

    if pg and pg.get("propositions"):
        props = pg["propositions"]
        c = pg.get("counts") or count_four_state(props)
        lines.extend(["", f"## 研究树进展（✅ {c['confirmed']} · ⏳ {c['unproven']} · ❌ {c['falsified']} · 🧭 {c['out_of_domain']}）", ""])
        if len(props) <= 8:
            lines.extend(_render_proposition_lines(props))
        else:
            focus_props = [p for p in props if p.get("in_focus")] or [p for p in props if normalize_prop_status(p.get("status")) == "confirmed"][:5] or props[:6]
            focus_ids = {p.get("id") for p in focus_props}
            others = [p for p in props if p.get("id") not in focus_ids]
            lines.extend(["### 当前聚焦", "", *_render_proposition_lines(focus_props)])
            groups = (
                ("confirmed", "success", "已证实命题"), ("falsified", "failure", "已证伪命题"),
                ("out_of_domain", "warning", "超域命题"), ("unproven", "note", "其余待证命题"),
            )
            for st_key, ctype, label in groups:
                if grp := [p for p in others if normalize_prop_status(p.get("status")) == st_key]:
                    lines.extend(["", f"> [!{ctype}]- 展开{label}（{len(grp)} 条）", *_render_proposition_lines(grp, prefix="> ")])

    if lib:
        pdfs, mds = _list_library_docs(vault, lib)
        if pdfs or mds:
            lines.extend(["", "## 成果库文档与论文", "", *(f"- 📄 [[{p}|{Path(p).name}]]" for p in pdfs[:6])])
            if len(mds) <= 5:
                lines.extend(f"- 📝 [[{m[:-3]}|{Path(m).stem}]]" for m in mds)
            else:
                if pdfs:
                    lines.append("")
                lines.extend([f"> [!note]- 展开成果库笔记（{len(mds)} 篇）", *(f"> - [[{m[:-3]}|{Path(m).stem}]]" for m in mds)])

    if kb_items:
        lines.extend(["", f"## 关联知识与避坑（共 {len(kb_items)} 条 · [[{KB_INDEX_MD[:-3]}|查看全部]]）", ""])
        for k in kb_items[:6]:
            parsed = parse_knowledge_statement(k.get("statement") or "")
            icon = "⚡" if k.get("anti_default") else _KIND_ICON.get(str(k.get("kind") or ""), "📌")
            head = escape_obsidian_inline(parsed.get("title") or "")
            if parsed.get("structured") == "anti":
                lines.append(f"- {icon} **`{k.get('id')}`** **{head}** — {first_complete_clause(escape_obsidian_inline(parsed.get('finding') or ''), max_len=210)}")
            elif parsed.get("structured") == "kv":
                lines.append(f"- {icon} **`{k.get('id')}`** **{head}** — {first_complete_clause(escape_obsidian_inline(shorten_abs_paths(parsed.get('body') or '')), max_len=210)}")
            else:
                lines.append(f"- {icon} **`{k.get('id')}`** {first_complete_clause(escape_obsidian_inline(k.get('statement') or ''), max_len=220)}")

    return "\n".join(lines).rstrip() + "\n"


def write_markdown_views(vault: Path, payload: dict[str, Any]) -> dict[str, str]:
    """Write `hub_state.json`, standalone `90-自动生成/` snapshots, and non-destructive co-owned root Obsidian indexes."""
    vault = vault.resolve()
    prev_state = load_hub_state(vault) or {}
    prev_digests = prev_state.get("slot_digests") if isinstance(prev_state.get("slot_digests"), dict) else {}

    ov_gen, kb_gen = render_global_overview_md(payload), render_kb_index_md(payload)
    auto_dir = vault / "90-自动生成"
    auto_dir.mkdir(parents=True, exist_ok=True)
    _atomic_write(auto_dir / OVERVIEW_MD, ov_gen)
    _atomic_write(auto_dir / KB_INDEX_MD, kb_gen)

    ov_bytes, ov_dig, ov_conf = merge_coowned_hub_markdown(vault / OVERVIEW_MD, ov_gen, managed_slots=OVERVIEW_MANAGED_SLOTS, prev_digests=prev_digests.get("overview"))
    kb_bytes, kb_dig, kb_conf = merge_coowned_hub_markdown(vault / KB_INDEX_MD, kb_gen, managed_slots=KB_INDEX_MANAGED_SLOTS, prev_digests=prev_digests.get("kb_index"))
    payload_with_slots = {**payload, "slot_digests": {"overview": ov_dig, "kb_index": kb_dig}, "slot_conflicts": ov_conf + kb_conf}
    ov_path, kb_path = vault / OVERVIEW_MD, vault / KB_INDEX_MD
    ov_path.parent.mkdir(parents=True, exist_ok=True)
    ov_path.write_bytes(ov_bytes)
    kb_path.write_bytes(kb_bytes)
    written = {
        "state_json": str(write_hub_state(vault, payload_with_slots)),
        "overview_md": str(ov_path), "kb_index_md": str(kb_path),
        "auto_overview_md": str(auto_dir / OVERVIEW_MD), "auto_kb_index_md": str(auto_dir / KB_INDEX_MD),
    }
    programs, colab = payload.get("programs") or [], payload.get("colab") or {}
    for pr in (payload.get("projects") or []):
        if pr.get("status") != "active" or not str(pr.get("library") or "").strip():
            continue
        name, lib = str(pr.get("name") or ""), str(pr.get("library") or "").strip()
        pg = _find_program_for(name, programs)
        fm: dict[str, Any] = {
            "type": "rds-project", "generated_by": "rds/hub", "project": name,
            "mode": pr.get("mode") or pr.get("role") or "research", "status": pr.get("status") or "active",
            "deadline": pr.get("deadline") or None,
        }
        if pg:
            c = pg.get("counts") or count_four_state(pg.get("propositions") or [])
            fm.update({k: c.get(k, 0) for k in ("confirmed", "unproven", "falsified", "out_of_domain")})
        fm["running_jobs"] = sum(1 for j in _jobs_for_project(name, colab) if j.get("status") == "running")
        fm["updated"], fm["tags"] = payload.get("generated_at", ""), ["rds/project", f"rds/{_slug(name)}", "rds/auto"]
        written[f"project:{name}"] = str(_atomic_write(vault / lib / PROJECT_HOME_MD, render_project_md(pr, payload, vault, frontmatter=fm)))
        if pr.get("has_goal_md") and pr.get("goal_md_text"):
            written[f"goal:{name}"] = str(_atomic_write(vault / lib / PROJECT_GOAL_MD, render_project_goal_md(pr, payload)))
    return written
