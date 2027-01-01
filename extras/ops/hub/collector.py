"""Unified Research Hub collector, offline HTML cockpit renderer, and `rds hub` CLI."""

from __future__ import annotations

import argparse
import datetime as _dt
import importlib
from importlib import resources as _ilr
import json
import os
from pathlib import Path
import re
import sys
from typing import Any
import webbrowser

sys.dont_write_bytecode = True

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from extras.ops.colab import state as _colab_state  # noqa: E402
from rds.compute import hardware as _hw  # noqa: E402
from rds.compute import quota as _quota  # noqa: E402
from rds.kernel import fs as _kfs  # noqa: E402
from rds.kernel import profile as rds_profile  # noqa: E402
from . import markdown as hub_md  # noqa: E402
from .format import parse_job_progress  # noqa: E402


def _load_optional_mod(primary: str, fallback: str):
    for name in (primary, fallback):
        try:
            return importlib.import_module(name)
        except Exception:
            continue
    return None


_frontier_mod = _load_optional_mod("rds.memory.frontier", "rds_frontier")
_taste_mod = _load_optional_mod("rds.memory.taste", "rds_taste")
_freshness_mod = _load_optional_mod("rds.kernel.freshness", "rds_freshness")

PAGE_HTML = "00-科研指挥台.html"
_ASSET_PATH = REPO_ROOT / "rds" / "compute" / "assets" / "research_hub.html"
_ANTI_RE = re.compile(r"反默认认知|默认直觉|counter[- ]?intuition|anti[- ]?default", re.I)
_FOCUS_RE = re.compile(r"^\s*[-*]\s*(?:当前主攻|Current Focus)[:：]\s*(.+)$", re.M)

_ROLE_ZH = {"research": "研究", "tool": "工具", "reference": "参考"}
_MODE_ZH = {"program": "长期探索", "paper": "论文冲刺", "tool": "工具", "reference": "参考"}
_STATUS_ZH = {"active": "进行中", "paused": "暂缓", "archived": "已归档", "done": "已完成"}
_JOB_STATUS_ZH = {"running": "运行中", "queued": "排队中", "done": "已完成", "failed": "失败", "cancelled": "已取消"}
_KIND_ZH = {"primitive": "保留原语", "dead_end": "避坑禁区", "asset": "跨项目资产", "practice": "外部实践"}

_PRINCIPLES_ZH = [
    {
        "num": "01", "title": "极简第一性", "thinkers": "Hilbert · Einstein · Pólya · von Neumann",
        "summary": "先解最简核心特例，能删部件就绝不叠补丁；严格证明与清晰直觉同源，不为拟合表象盲目加参数。",
        "enforces": "AI 改架构前先做最小反例与减法消融，拒绝复杂花活。",
    },
    {
        "num": "02", "title": "强推论与反自欺", "thinkers": "Feynman · Platt & Chamberlin · Popper",
        "summary": "先列出互斥假说，再设计 5 分钟判决探针排除错误分支；不顺杆编圆场故事，连反面证据一起摆上台面。",
        "enforces": "未实测解释必须标为待证假说并附证伪线，写进卡后不可事后改尺子。",
    },
    {
        "num": "03", "title": "指标防异化与真洞见", "thinkers": "Hamming · Tukey · Strathern · Sutton · Shannon · Gauss",
        "summary": "计算的目的是洞见而非刷数字；当代理指标变成优化目标时它就失效了，优先通用算力可扩展方法。",
        "enforces": "先验真残差与真实闭环，再看代理分；对比必报分母、区间与最差样本。",
    },
    {
        "num": "04", "title": "可读懂的临床腔", "thinkers": "Orwell · Osler · Feynman · E. B. White · Hilbert",
        "summary": "像主治医生读病理片：冷静直报病灶、基线、负结果与失效边界，不打鸡血也不堆学术黑话，让外行一眼看懂。",
        "enforces": "论文与日常汇报同守双尺：零推销词、零套娃括号、删光多余废话。",
    },
]


def _safe_json_for_html(obj: object) -> str:
    return (
        json.dumps(obj, ensure_ascii=False)
        .replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")
        .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    )


def _load_html_template() -> str:
    try:
        asset = _ilr.files("rds.compute.assets").joinpath("research_hub.html")
        if asset.is_file():
            return asset.read_text(encoding="utf-8")
    except (ImportError, ModuleNotFoundError, OSError, TypeError):
        pass
    if _ASSET_PATH.is_file():
        return _ASSET_PATH.read_text(encoding="utf-8")
    raise FileNotFoundError(f"research_hub.html asset missing at {_ASSET_PATH}")


def render_hub_html(payload: dict) -> str:
    """Render offline single-file HTML cockpit by injecting XSS-escaped JSON into the packaged template."""
    template = _load_html_template()
    if "__PAYLOAD_JSON__" not in template:
        raise ValueError("research_hub.html template missing __PAYLOAD_JSON__ placeholder")
    return template.replace("__PAYLOAD_JSON__", _safe_json_for_html(payload), 1)


def _read_json(path: Path) -> dict | list | None:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None


def _as_list(val) -> list:
    return val if isinstance(val, list) else ([val] if isinstance(val, str) and val.strip() else [])


def _to_float(val) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _extract_focus(root: Path) -> str:
    """Extract real current focus from STATUS.md/BELIEFS.md/NOTEBOOK.md, skipping H1 title banners."""
    for fn in ("BELIEFS.md", "STATUS.md", "NOTEBOOK.md", "GOAL.md"):
        p = root / fn
        if not p.is_file():
            continue
        try:
            txt = p.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            continue
        if m := _FOCUS_RE.search(txt):
            return m.group(1).strip()[:220]
    for fn in ("BELIEFS.md", "GOAL.md"):
        p = root / fn
        if not p.is_file():
            continue
        try:
            txt = p.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            continue
        for raw in txt.splitlines():
            s = raw.strip()
            if not s or s.startswith(("#", "<!--", "---", ">", "|")):
                continue
            s = s.lstrip("-* ").strip()
            if len(s) >= 10 and "Shared Notebook" not in s and "记事本" not in s[:16]:
                return s[:180]
    return ""


def _load_project_rds_state(root: Path | None) -> dict[str, Any] | None:
    """Silently read `<root>/.rds/state.json` (zero-ceremony Promotion-Only Naming `<=4` slots + delta probes)."""
    if root is None or not root.is_dir() or not isinstance((raw := _read_json(root / ".rds" / "state.json")), dict):
        return None

    def _clean_slot(entry: Any, sym: str) -> dict[str, str] | None:
        if not isinstance(entry, dict):
            return None
        hn = str(entry.get("human_name") or entry.get("public_name") or "").strip()
        mid = str(entry.get("machine_id") or entry.get("variant_id") or "").strip()
        if not hn and not mid:
            return None
        return {"slot": str(entry.get("slot") or sym), "machine_id": mid, "human_name": hn or mid, "evidence_ref": str(entry.get("evidence_ref") or "")}

    raw_slots = raw.get("slots") if isinstance(raw.get("slots"), dict) else {}
    champ, base = _clean_slot(raw_slots.get("champion"), "★"), _clean_slot(raw_slots.get("baseline"), "☆")
    challengers = [c for ch in (raw_slots.get("challengers") or []) if (c := _clean_slot(ch, "△")) is not None][:2]
    champ_label = champ["human_name"] if champ else "mainline"

    probes: list[dict[str, Any]] = []
    for pr in (raw.get("anonymous_probes") or []):
        if not isinstance(pr, dict):
            continue
        phrase = str(pr.get("human_delta_phrase") or pr.get("config_diff") or "").strip()
        if not phrase and not pr.get("run_id"):
            continue
        probes.append({
            "run_id": str(pr.get("run_id") or ""), "ephemeral_tag": str(pr.get("ephemeral_tag") or ""),
            "round_id": pr.get("round_id"), "parent_id": str(pr.get("parent_id") or ""),
            "config_diff": pr.get("config_diff") if isinstance(pr.get("config_diff"), (str, dict)) else "",
            "human_delta_phrase": phrase, "delta_label": f"★ {champ_label} + {phrase or 'probe'}",
            "metric_delta": str(pr.get("metric_delta") or ""), "status": str(pr.get("status") or ""),
        })

    tombstones = [
        {"slot": "✗", "mechanism_class": str(tb.get("mechanism_class") or "").strip(),
         "human_summary": str(tb.get("human_summary") or "").strip(),
         "evidence_refs": [str(x) for x in _as_list(tb.get("evidence_refs"))[:4]],
         "do_not_retry": bool(tb.get("do_not_retry", True))}
        for tb in (raw.get("tombstones") or [])
        if isinstance(tb, dict) and (str(tb.get("mechanism_class") or "").strip() or str(tb.get("human_summary") or "").strip())
    ]
    raw_track = raw.get("active_main_track") if isinstance(raw.get("active_main_track"), dict) else {}
    return {
        "schema": str(raw.get("schema") or "rds.state.v1"),
        "state_rev": int(raw.get("state_rev") or 0),
        "mode": str(raw.get("mode") or ""),
        "active_main_track": {
            "track_id": str(raw_track.get("track_id") or ""), "title": str(raw_track.get("title") or ""),
            "goal_ref": str(raw_track.get("goal_ref") or ""), "round_id": raw_track.get("round_id"),
        },
        "slots": {"champion": champ, "baseline": base, "challengers": challengers},
        "anonymous_probes": probes[-16:],
        "tombstones": tombstones[:12],
        "side_quests_count": sum(1 for q in (raw.get("side_quests") or []) if isinstance(q, dict)),
    }


def _load_colab(vault: Path) -> dict:
    """Load live Colab CU balance, burn rate, account breakdown, leases, jobs, and real local GPU."""
    state = _read_json(vault / "知识库" / "_数据" / "colab_hub_state.json")
    state = state if isinstance(state, dict) else {}

    accounts, total_rate = [], 0.0
    for acc in (state.get("accounts") or []):
        if not isinstance(acc, dict):
            continue
        bal, rate = _to_float(acc.get("balance")), _to_float(acc.get("rate")) or 0.0
        total_rate += max(0.0, rate)
        accounts.append({
            "name": str(acc.get("name") or "账号"), "primary": bool(acc.get("primary")),
            "vms": int(acc.get("vms") or 0), "balance": round(bal, 2) if bal is not None else None,
            "rate": round(rate, 2), "hours": str(acc.get("hours") or ""),
        })

    total_cu = _to_float(state.get("total_cu"))
    if total_cu is None and accounts:
        bals = [a["balance"] for a in accounts if a["balance"] is not None]
        total_cu = round(sum(bals), 2) if bals else None

    leases = [
        {"account": str(ls.get("account") or ""), "gpu": str(ls.get("gpu") or ""),
         "active_jobs": int(ls.get("active_jobs") or 0), "label": str(ls.get("label") or "")}
        for ls in (state.get("leases") or []) if isinstance(ls, dict)
    ]

    jobs_by_id: dict[str, dict] = {}
    for j in (state.get("jobs") or []):
        if not isinstance(j, dict):
            continue
        jid, st = str(j.get("id") or j.get("name") or ""), str(j.get("status") or "").lower()
        jobs_by_id[jid] = {
            "id": jid, "name": str(j.get("name") or jid), "project": str(j.get("project") or ""),
            "status": st, "status_zh": _JOB_STATUS_ZH.get(st, st or "未知"),
            "gpu": str(j.get("gpu") or ""), "account": str(j.get("account") or ""),
            "updated": str(j.get("updated") or j.get("started_at") or ""),
            "started_at": str(j.get("started_at") or ""), "note": str(j.get("note") or ""),
        }

    counts = {
        "running": int(state.get("running_total") or 0),
        "queued": int(state.get("queued_total") or state.get("queued") or 0),
        "done": 0, "failed": 0,
    }
    hub_home = rds_profile.resolve_colab_hub_dir()
    db_used = False
    if "PYTEST_CURRENT_TEST" not in os.environ:
        snap = _colab_state.read_hub_snapshot(hub_dir=hub_home, job_limit=24)
        if snap.get("exists"):
            db_used = True
            for k, val in (snap.get("counts") or {}).items():
                if k in counts:
                    counts[k] = max(counts[k], int(val))
            for r in (snap.get("jobs") or []):
                jid = str(r.get("id") or "")
                ts_s, st_at = str(r.get("ts") or "")[:16].replace("T", " "), str(r.get("started_at") or "")[:19].replace("T", " ")
                if jid in jobs_by_id:
                    cur = jobs_by_id[jid]
                    cur["updated"] = cur["updated"] or ts_s
                    cur["started_at"] = cur["started_at"] or st_at
                    cur["project"] = cur["project"] or str(r.get("project") or "")
                    cur["note"] = cur["note"] or str(r.get("last_note") or "")
                    continue
                st = str(r.get("status") or "").lower()
                jobs_by_id[jid] = {
                    "id": jid, "name": str(r.get("name") or jid), "project": str(r.get("project") or ""),
                    "status": st, "status_zh": _JOB_STATUS_ZH.get(st, st or "未知"),
                    "gpu": str(r.get("gpu") or ""), "account": str(r.get("account") or ""),
                    "updated": ts_s, "started_at": st_at, "note": str(r.get("last_note") or ""),
                }

    logs_dir = hub_home / "logs"
    for j in jobs_by_id.values():
        log_f = (logs_dir / f"{j['id']}.log") if (j["status"] == "running" and "PYTEST_CURRENT_TEST" not in os.environ) else None
        j.update(parse_job_progress(log_f, started_at=j.get("started_at", ""), status=j["status"], note=j.get("note", "")))

    if not db_used and jobs_by_id:
        counts["running"] = max(counts["running"], sum(1 for j in jobs_by_id.values() if j["status"] == "running"))
        counts["queued"] = max(counts["queued"], sum(1 for j in jobs_by_id.values() if j["status"] == "queued"))
        counts["done"] = sum(1 for j in jobs_by_id.values() if j["status"] == "done")
        counts["failed"] = sum(1 for j in jobs_by_id.values() if j["status"] == "failed")

    lg_raw = state.get("local_gpu")
    local_gpu: dict | None = None
    if isinstance(lg_raw, dict) and lg_raw.get("name"):
        mem_used, mem_tot = _to_float(lg_raw.get("mem_used_mib")), _to_float(lg_raw.get("mem_total_mib"))
        util, temp, st_raw = _to_float(lg_raw.get("util_pct")), _to_float(lg_raw.get("temp_c")), str(lg_raw.get("status") or "").lower()
        is_busy = st_raw in ("running", "busy")
        local_gpu = {
            "name": str(lg_raw.get("name")).replace("NVIDIA GeForce ", ""),
            "status_zh": "运行中" if is_busy else ("空闲" if st_raw == "idle" else "在线"),
            "tone": "warn" if (util or 0) >= 75 else ("info" if is_busy else "ok"),
            "util_pct": round(util, 1) if util is not None else None,
            "mem_used_gb": round(mem_used / 1024.0, 1) if mem_used is not None else None,
            "mem_total_gb": round(mem_tot / 1024.0, 1) if mem_tot is not None else None,
            "mem_pct": round(mem_used / mem_tot * 100.0, 1) if (mem_used is not None and mem_tot) else None,
            "temp_c": round(temp) if temp is not None else None,
            "active_job": str(lg_raw.get("active_job") or ""), "updated": str(state.get("updated") or ""),
        }

    jobs_sorted = sorted(
        jobs_by_id.values(),
        key=lambda j: (
            0 if j["status"] == "running" else (1 if j["status"] == "queued" else 2),
            j["eta_sec"] if (j["status"] == "running" and j.get("eta_sec") is not None) else 9_999_999,
            j["updated"],
        ),
    )
    return {
        "source": "colab_hub_state.json" if state else ("hub.db" if db_used else "none"),
        "updated": str(state.get("updated") or ""), "total_cu": round(total_cu, 2) if total_cu is not None else None,
        "total_rate": round(total_rate, 2), "active_vms": int(state.get("active_vms") or len(leases)),
        "accounts": accounts, "leases": leases, "counts": counts, "jobs": jobs_sorted[:24], "local_gpu": local_gpu,
    }


def format_ai_quota(accounts_raw: list[dict], report: dict | None = None) -> dict:
    """Delegate live AI quota formatting to canonical `rds.compute.quota.format_ai_quota`."""
    if hasattr(_quota, "format_ai_quota"):
        return _quota.format_ai_quota(accounts_raw, report)
    return {"online": bool(accounts_raw), "model_count": 0, "alert_count": 0, "surplus_count": 0, "accounts": []}


def _load_ai_quota(*, include_live: bool = True) -> dict:
    if not include_live or "PYTEST_CURRENT_TEST" in os.environ:
        return {"online": False, "model_count": 0, "alert_count": 0, "surplus_count": 0, "accounts": []}
    try:
        accs, _models = _quota.fetch_gateway_state()
        rep = _quota.build_quota_report()
        return format_ai_quota(accs if isinstance(accs, list) else [], rep if isinstance(rep, dict) else {})
    except Exception:
        return {"online": False, "model_count": 0, "alert_count": 0, "surplus_count": 0, "accounts": []}


def _load_projects(vault: Path, today: _dt.date) -> list[dict]:
    raw = _read_json(vault / "知识库" / "_数据" / "项目.json")
    if not isinstance(raw, dict):
        return []
    root_owners: dict[str, str] = {}
    for name, cfg in raw.items():
        if not isinstance(cfg, dict) or not (rstr := str(cfg.get("root") or "").strip()):
            continue
        rkey = str(Path(rstr).resolve()).lower() if Path(rstr).exists() else rstr.lower()
        if rkey not in root_owners or Path(rstr).name.lower() == str(name).lower():
            root_owners[rkey] = str(name)

    items: list[dict] = []
    for name, cfg in raw.items():
        if not isinstance(cfg, dict):
            continue
        root_s = str(cfg.get("root") or "").strip()
        root = Path(root_s) if root_s else None
        rkey = str(root.resolve()).lower() if (root and root.exists()) else root_s.lower()
        is_root_owner = bool(root and root_owners.get(rkey) == str(name))

        focus = str(cfg.get("focus") or "").strip()
        if not focus and is_root_owner and root and root.is_dir():
            focus = _extract_focus(root)
        rds_state = _load_project_rds_state(root) if (is_root_owner and root) else None
        if not focus and isinstance(rds_state, dict):
            focus = str((rds_state.get("active_main_track") or {}).get("title") or "").strip()

        ddl, days_left, ddl_zh = str(cfg.get("deadline") or "").strip(), None, ""
        if ddl:
            try:
                days_left = (_dt.date.fromisoformat(ddl) - today).days
                ddl_zh = f"截稿 {ddl}（剩 {days_left} 天）" if days_left >= 0 else f"已过 {ddl}（{-days_left} 天）"
            except ValueError:
                ddl_zh = ddl

        role, mode, status = str(cfg.get("role") or "research"), str(cfg.get("mode") or cfg.get("role") or "research"), str(cfg.get("status") or "active")
        paper_dirs = [str(d) for d in _as_list(cfg.get("paper_dirs"))]
        has_goal_md = bool(is_root_owner and root and (root / "GOAL.md").is_file())
        goal_md_text = ""
        if has_goal_md and root:
            try:
                goal_md_text = (root / "GOAL.md").read_text(encoding="utf-8-sig", errors="replace").strip()
            except OSError:
                goal_md_text = ""
        freshness = (
            _freshness_mod.scan_freshness(root)
            if (is_root_owner and root and root.is_dir() and _freshness_mod is not None and hasattr(_freshness_mod, "scan_freshness"))
            else None
        )
        items.append({
            "name": str(name), "role": role, "role_zh": _ROLE_ZH.get(role, role),
            "mode": mode, "mode_zh": _MODE_ZH.get(mode, mode), "status": status, "status_zh": _STATUS_ZH.get(status, status),
            "deadline": ddl, "ddl_zh": ddl_zh, "days_left": days_left,
            "description": str(cfg.get("description") or "").strip(),
            "goal": hub_md.extract_goal_line(root) if has_goal_md and root else "",
            "has_goal_md": has_goal_md, "goal_md_text": goal_md_text,
            "goal_criteria": hub_md.extract_goal_criteria_with_progress(goal_md_text, root if is_root_owner else None),
            "north_star": "", "focus": focus, "rds_state": rds_state,
            "notebook_highlights": hub_md.extract_notebook_highlights(root if is_root_owner else None),
            "notebook_sections": hub_md.extract_notebook_sections(root if is_root_owner else None),
            "is_root_owner": is_root_owner, "constraints": [str(c) for c in _as_list(cfg.get("constraints"))][:4],
            "root": str(root) if root else "", "library": str(cfg.get("library") or "").strip(),
            "paper_dirs": paper_dirs, "paper_gate": hub_md.extract_paper_gate_line(vault, root if is_root_owner else None, paper_dirs),
            "recent_runs": hub_md.find_recent_run_specs(root if is_root_owner else None), "freshness": freshness,
        })

    items.sort(key=lambda x: (
        0 if x["status"] == "active" and x["role"] == "research" else (1 if x["status"] == "active" else 2),
        x["days_left"] if x["days_left"] is not None else 9999, x["name"].lower(),
    ))
    return items


def _load_knowledge(vault: Path) -> list[dict]:
    data_dir = vault / "知识库" / "_数据"
    if not data_dir.is_dir():
        return []
    entries: list[dict] = []
    for jf in sorted(data_dir.glob("*.jsonl")):
        proj = jf.stem
        for line in jf.read_text(encoding="utf-8-sig", errors="replace").splitlines():
            if not (s := line.strip()):
                continue
            try:
                obj = json.loads(s)
            except ValueError:
                continue
            if not isinstance(obj, dict) or str(obj.get("status", "active")) != "active" or str(obj.get("superseded_by") or "").strip():
                continue
            if not (stmt := str(obj.get("statement") or "").strip()):
                continue
            kind = str(obj.get("kind") or "asset")
            anti = bool(_ANTI_RE.search(stmt))
            entries.append({
                "id": str(obj.get("id") or ""), "project": proj, "kind": kind,
                "kind_zh": "反默认认知" if anti else _KIND_ZH.get(kind, kind), "anti_default": anti,
                "statement": stmt, "scope": str(obj.get("scope") or ""),
                "evidence": [str(x) for x in _as_list(obj.get("evidence"))],
                "tags": [str(x) for x in _as_list(obj.get("tags"))], "date": str(obj.get("date") or ""),
            })
    entries.sort(key=lambda e: (not e["anti_default"], e["date"], e["id"]))
    entries.sort(key=lambda e: (1 if e["anti_default"] else 0, e["date"]), reverse=True)
    return entries


def _load_programs(projects: list[dict]) -> list[dict]:
    by_path: dict[Path, dict] = {}
    for pr in projects:
        if not pr["root"] or not pr.get("is_root_owner", True) or not (pf := Path(pr["root"]) / "program.json").is_file():
            continue
        rp = pf.resolve()
        if rp in by_path or not isinstance((data := _read_json(pf)), dict):
            continue
        raw_props = [p for p in (data.get("propositions") or []) if isinstance(p, dict)]
        focus_ids, focus_note = hub_md.expand_focus_ids(data.get("focus"), raw_props)
        props = [
            {"id": str(p.get("id") or ""), "parent": str(p.get("parent") or ""),
             "title": str(p.get("title") or p.get("statement") or p.get("claim") or ""),
             "status": hub_md.normalize_prop_status(p.get("status")),
             "in_focus": bool(p.get("in_focus") or str(p.get("id") or "") in focus_ids),
             "result": str(p.get("result") or "").strip()}
            for p in raw_props
        ]
        if focus_note and not pr.get("focus"):
            pr["focus"] = focus_note
        if ns_text := hub_md.north_star_text(data.get("north_star") or data.get("goal")):
            pr["north_star"] = ns_text
            if not pr.get("goal"):
                pr["goal"] = ns_text
        by_path[rp] = {
            "project": pr["name"], "north_star": ns_text, "has_goal_md": bool(pr.get("has_goal_md")),
            "goal_md_text": str(pr.get("goal_md_text") or ""), "goal_criteria": pr.get("goal_criteria") or {},
            "focus_ids": focus_ids, "focus_note": focus_note, "counts": hub_md.count_four_state(props), "propositions": props,
        }
    return list(by_path.values())


def _find_pdfs(vault: Path, projects: list[dict]) -> list[dict]:
    found, seen = [], set()
    for pr in projects:
        for rel in pr.get("paper_dirs") or []:
            d = Path(rel) if Path(rel).is_absolute() else (vault / rel)
            if not d.is_dir():
                continue
            for pdf in sorted(d.glob("*.pdf")):
                rp = pdf.resolve()
                if rp in seen:
                    continue
                seen.add(rp)
                try:
                    st = rp.stat()
                    found.append({
                        "project": pr["name"], "name": pdf.name, "uri": rp.as_uri(),
                        "mtime": _dt.datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"),
                        "size_kb": max(1, int(st.st_size // 1024)),
                    })
                except OSError:
                    continue
    found.sort(key=lambda x: x["mtime"], reverse=True)
    return found[:30]


def collect_hub_payload(vault: Path, *, today: _dt.date | None = None, include_live_quota: bool = True) -> dict:
    today = today or _dt.date.today()
    projects, knowledge, colab = _load_projects(vault, today), _load_knowledge(vault), _load_colab(vault)
    ai_quota, programs, pdfs = _load_ai_quota(include_live=include_live_quota), _load_programs(projects), _find_pdfs(vault, projects)
    taste_raw = _taste_mod.load_taste_text() if (_taste_mod and hasattr(_taste_mod, "load_taste_text")) else ""
    aphorisms = _taste_mod.parse_aphorisms(taste_raw) if (_taste_mod and hasattr(_taste_mod, "parse_aphorisms")) else []
    frontier = (
        _frontier_mod.build_timeline(profile={"vault": str(vault.resolve())}, hours=72, limit=12)
        if (_frontier_mod and hasattr(_frontier_mod, "build_timeline"))
        else {"events": [], "external_entries": [], "frontier_freshness": {}}
    )
    try:
        res_info = _hw.resolve_active_guard(rds_profile.load_profile())
        rg, sg = res_info.get("guard") or {}, res_info.get("storage") or {}
    except Exception:
        rg, sg = {}, {}
    return {
        "schema": "rds-hub-state/v1", "vault_name": vault.name, "vault_root": str(vault.resolve()),
        "generated_at": _dt.datetime.now().strftime("%Y-%m-%d %H:%M"), "today": today.isoformat(),
        "resource_guard": rg, "storage_guard": sg, "projects": projects,
        "rds_states": {p["name"]: p["rds_state"] for p in projects if isinstance(p.get("rds_state"), dict)},
        "knowledge": knowledge, "colab": colab, "compute": {"colab": colab, "local_gpu": colab.get("local_gpu")},
        "ai_quota": ai_quota, "programs": programs, "pdfs": pdfs, "frontier": frontier,
        "taste": {"principles_zh": _PRINCIPLES_ZH, "aphorisms_ai": aphorisms},
    }


def write_hub(
    vault: Path, *, out: Path | None = None, today: _dt.date | None = None,
    open_browser: bool = False, write_md: bool = True,
) -> Path:
    """Build and atomically write canonical `hub_state.json`, HTML cockpit, and Obsidian Markdown projections."""
    vault = vault.resolve()
    payload = collect_hub_payload(vault, today=today)
    if write_md:
        hub_md.write_markdown_views(vault, payload)
    else:
        hub_md.write_hub_state(vault, payload)
    target = (out or (vault / PAGE_HTML)).resolve()
    _kfs.atomic_write_text(target, render_hub_html(payload), encoding="utf-8", newline="\n")
    if open_browser:
        webbrowser.open(target.as_uri())
    return target


def write_dashboard(vault: Path, *, today: _dt.date | None = None, html_only: bool = False) -> Path:
    """Write Research Hub state and HTML/Markdown projections (alias for `write_hub`)."""
    return write_hub(vault, today=today, write_md=not html_only)


def _default_vault() -> Path | None:
    raw = rds_profile.profile_str("vault", "").strip()
    return Path(raw).expanduser() if raw else None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build canonical hub_state.json + Obsidian Markdown projections + HTML Research Hub.")
    ap.add_argument("--vault", type=Path, default=None, help="Obsidian/research vault directory.")
    ap.add_argument("--out", type=Path, default=None, help="Output HTML path (default: <vault>/00-科研指挥台.html).")
    ap.add_argument("--today", default=None, help="Override today date (YYYY-MM-DD).")
    for fl in ("--open", "--json", "--no-md", "--skip-colab", "--with-md", "--html-only"):
        ap.add_argument(fl, action="store_true")
    for fl in ("--notify-run", "--run-status", "--run-summary"):
        ap.add_argument(fl, default=None)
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
        payload = collect_hub_payload(vault, today=today_d)
        if args.skip_colab:
            payload["colab"] = {}
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    want_md = (not args.no_md) and (not args.html_only or args.with_md)
    out_path = write_hub(vault, out=args.out, today=today_d, open_browser=args.open, write_md=want_md)
    print(f"RESEARCH HUB READY -> {out_path} (state={vault / hub_md.STATE_REL}, md={want_md})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
