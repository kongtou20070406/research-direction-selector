"""Unified single-file offline Research Hub (`rds hub`) — warm-paper Chinese UI with live quota, Colab CU, KB & trees."""

from __future__ import annotations

import argparse
import contextlib
import datetime as _dt
import json
import os
import re
import sqlite3
import sys
import webbrowser
from pathlib import Path

sys.dont_write_bytecode = True

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import rds_freshness  # noqa: E402
import rds_frontier  # noqa: E402
import rds_profile  # noqa: E402
import rds_resources  # noqa: E402
import rds_taste  # noqa: E402

_OPS_DIR = Path(__file__).resolve().parent
if str(_OPS_DIR) not in sys.path:
    sys.path.insert(0, str(_OPS_DIR))
import research_hub_md  # noqa: E402
from research_hub_view import render_hub_html  # noqa: E402

PAGE_HTML = "00-科研指挥台.html"
_ANTI_RE = re.compile(r"反默认认知|默认直觉|counter[- ]?intuition|anti[- ]?default", re.I)
_FOCUS_RE = re.compile(r"^\s*[-*]\s*(?:当前主攻|Current Focus)[:：]\s*(.+)$", re.M)
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}")
_ETA_UNIT_RE = re.compile(r"\beta\s*[=:]\s*(?:(\d+)\s*h\s*)?(\d+(?:\.\d+)?)\s*(s|sec|m|min|h|hr)\b", re.I)
_ETA_HMS_RE = re.compile(r"\beta\s*[=:]\s*(\d{1,2}):(\d{2})(?::(\d{2}))?", re.I)
_PCT_RE = re.compile(r"\(\s*(\d+(?:\.\d+)?)\s*%\s*\)|\b(\d+(?:\.\d+)?)\s*%")
_ELAPSED_RE = re.compile(r"\belapsed\s*[=:]\s*(\d+(?:\.\d+)?)\s*(s|m|h)?\b", re.I)
_FRAC_RE = re.compile(r"(?:\b(?:step|steps|epoch|epochs|iter|iters|update|updates)\s*[=:]?\s*)?(\d{1,7})\s*/\s*(\d{2,7})\b", re.I)
_STEP_RE = re.compile(r"\[?\bstep\s+(\d+)\b\]?", re.I)
_COOLDOWN_RE = re.compile(r"cooldown:\s*([^\]]+)", re.I)

_ROLE_ZH = {"research": "研究", "tool": "工具", "reference": "参考"}
_MODE_ZH = {"program": "长期探索", "paper": "论文冲刺", "tool": "工具", "reference": "参考"}
_STATUS_ZH = {"active": "进行中", "paused": "暂缓", "archived": "已归档", "done": "已完成"}
_JOB_STATUS_ZH = {"running": "运行中", "queued": "排队中", "done": "已完成", "failed": "失败", "cancelled": "已取消"}
_KIND_ZH = {"primitive": "保留原语", "dead_end": "避坑禁区", "asset": "跨项目资产", "practice": "外部实践"}
_PACE_ZH = {
    "CONSERVE": ("过速告警", "err"),
    "EXHAUSTED": ("已耗尽", "err"),
    "SURPLUS": ("充裕待消纳", "ok"),
    "BALANCED": ("节奏均衡", "info"),
}
_PROVIDER_ZH = {
    "codex": "ChatGPT",
    "cursor": "Cursor",
    "stepthesis": "StepThesis",
    "workbuddy": "WorkBuddy",
    "workbuddy-ai": "WorkBuddy-AI",
    "tencent-cloud": "腾讯云",
}

_PRINCIPLES_ZH = [
    {
        "num": "01",
        "title": "极简第一性",
        "summary": "先解最简核心特例，能删部件就绝不叠补丁；严格证明与清晰直觉同源，不为拟合表象盲目加参数。",
        "thinkers": "Hilbert · Einstein · Pólya · von Neumann",
        "enforces": "AI 改架构前先做最小反例与减法消融，拒绝复杂花活。",
    },
    {
        "num": "02",
        "title": "强推论与反自欺",
        "summary": "先列出互斥假说，再设计 5 分钟判决探针排除错误分支；不顺杆编圆场故事，连反面证据一起摆上台面。",
        "thinkers": "Feynman · Platt & Chamberlin · Popper",
        "enforces": "未实测解释必须标为待证假说并附证伪线，写进卡后不可事后改尺子。",
    },
    {
        "num": "03",
        "title": "指标防异化与真洞见",
        "summary": "计算的目的是洞见而非刷数字；当代理指标变成优化目标时它就失效了，优先通用算力可扩展方法。",
        "thinkers": "Hamming · Tukey · Strathern · Sutton · Shannon · Gauss",
        "enforces": "先验真残差与真实闭环，再看代理分；对比必报分母、区间与最差样本。",
    },
    {
        "num": "04",
        "title": "可读懂的临床腔",
        "summary": "像主治医生读病理片：冷静直报病灶、基线、负结果与失效边界，不打鸡血也不堆学术黑话，让外行一眼看懂。",
        "thinkers": "Orwell · Osler · Feynman · E. B. White · Hilbert",
        "enforces": "论文与日常汇报同守双尺：零推销词、零套娃括号、删光多余废话。",
    },
]


def _read_json(path: Path) -> dict | list | None:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None


def _as_list(val) -> list:
    if isinstance(val, list):
        return val
    return [val] if isinstance(val, str) and val.strip() else []


def _to_float(val) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _clean_text(s: str) -> str:
    return _EMAIL_RE.sub("", str(s or "")).strip()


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
        m = _FOCUS_RE.search(txt)
        if m:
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


def _parse_iso_dt(raw: str) -> _dt.datetime | None:
    s = str(raw or "").strip()
    if not s:
        return None
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        return _dt.datetime.fromisoformat(s)
    except ValueError:
        return None


def _format_reset_zh(raw_iso: str, now_utc: _dt.datetime) -> str:
    dt_obj = _parse_iso_dt(raw_iso)
    if dt_obj is None:
        return ""
    if dt_obj.tzinfo is None:
        dt_obj = dt_obj.replace(tzinfo=_dt.timezone.utc)
    delta_h = (dt_obj.astimezone(_dt.timezone.utc) - now_utc).total_seconds() / 3600.0
    if delta_h <= 0:
        return "即将重置"
    if delta_h < 24:
        return f"{delta_h:.1f} 小时后重置"
    return f"{delta_h / 24.0:.1f} 天后重置"


def _format_duration_zh(sec: float) -> str:
    s = max(0.0, float(sec))
    if s < 60:
        return "<1m"
    if s < 3600:
        return f"{round(s / 60):.0f}m"
    if s < 86400:
        return f"{s / 3600:.1f}h"
    return f"{s / 86400:.1f}d"


def _format_finish_clock(finish_ts: float, now_dt: _dt.datetime) -> str:
    fin = _dt.datetime.fromtimestamp(finish_ts)
    if fin.date() == now_dt.date():
        return f"约 {fin.strftime('%H:%M')}"
    day_diff = (fin.date() - now_dt.date()).days
    prefix = "明天 " if day_diff == 1 else f"+{day_diff}天 "
    return f"约 {prefix}{fin.strftime('%H:%M')}"


def _parse_local_ts(raw: str) -> float | None:
    s = str(raw or "").strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S"):
        try:
            return _dt.datetime.strptime(s[:19], fmt).timestamp()
        except ValueError:
            continue
    return None


def _tail_lines(path: Path, max_bytes: int = 20480) -> tuple[list[str], float | None]:
    if not path.is_file():
        return [], None
    try:
        st = path.stat()
        with path.open("rb") as fh:
            if st.st_size > max_bytes:
                fh.seek(st.st_size - max_bytes)
            chunk = fh.read()
        lines = [ln.strip() for ln in chunk.decode("utf-8", errors="replace").splitlines() if ln.strip()]
        return lines, st.st_mtime
    except OSError:
        return [], None


def parse_job_progress(
    log_path: Path | None,
    *,
    started_at: str = "",
    status: str = "running",
    note: str = "",
    now_epoch: float | None = None,
) -> dict:
    """Parse real step/percentage progress and wall-clock ETA from a job's tail log (never fabricates)."""
    now_ts = float(now_epoch) if now_epoch is not None else _dt.datetime.now().timestamp()
    now_dt = _dt.datetime.fromtimestamp(now_ts)
    out: dict = {
        "pct": None,
        "progress_label": "",
        "eta_sec": None,
        "eta_zh": "",
        "eta_clock": "",
        "eta_finish_ts": None,
        "eta_warn": False,
    }
    if status == "queued":
        cm = _COOLDOWN_RE.search(note or "")
        if cm:
            cd_txt = cm.group(1).split("(", 1)[0].strip().rstrip(",;:")[:28]
            out["eta_zh"] = f"冷却中 · {cd_txt}" if cd_txt else "冷却中"
        else:
            out["eta_zh"] = "等待分配"
        return out
    if status != "running":
        return out

    lines, mtime = _tail_lines(log_path) if log_path else ([], None)
    age_sec = max(0.0, now_ts - mtime) if mtime is not None else 0.0
    started_ts = _parse_local_ts(started_at)

    raw_eta_sec: float | None = None
    pct: float | None = None
    prog_label = ""
    pct_elapsed_samples: list[tuple[float, float]] = []
    for line in reversed(lines):
        # Ignore traceback/shell lines that aren't training progress
        if line.startswith(("File ", "Traceback", "│", "╰", "╭", "RuntimeError:")):
            continue
        eta_m = _ETA_UNIT_RE.search(line)
        hms_m = _ETA_HMS_RE.search(line)
        pct_m = _PCT_RE.search(line)
        el_m = _ELAPSED_RE.search(line)
        fr_m = _FRAC_RE.search(line)

        line_eta: float | None = None
        if eta_m:
            hrs = float(eta_m.group(1) or 0.0)
            val = float(eta_m.group(2))
            unit = eta_m.group(3).lower()
            mult = 3600.0 if unit.startswith("h") else (60.0 if unit.startswith("m") else 1.0)
            line_eta = hrs * 3600.0 + val * mult
        elif hms_m:
            a, b, c = int(hms_m.group(1)), int(hms_m.group(2)), hms_m.group(3)
            line_eta = float(a * 3600 + b * 60 + int(c)) if c is not None else float(a * 60 + b)

        line_pct: float | None = None
        line_label = ""
        if pct_m:
            pv = float(pct_m.group(1) or pct_m.group(2))
            if 0.0 < pv <= 100.0:
                line_pct = round(pv, 1)
                sm = _STEP_RE.search(line)
                line_label = f"step {int(sm.group(1)):,} · {line_pct:.1f}%" if sm else f"{line_pct:.1f}%"
        if fr_m:
            cur, tot = int(fr_m.group(1)), int(fr_m.group(2))
            if 0 < cur <= tot and tot >= 2 and not re.search(r"20\d{2}/\d{2}", line[max(0, fr_m.start() - 4): fr_m.end()]):
                f_pct = round(100.0 * cur / tot, 1)
                if line_pct is None:
                    line_pct = f_pct
                line_label = f"{cur:,}/{tot:,} ({f_pct:.1f}%)"

        line_elapsed: float | None = None
        if el_m:
            ev = float(el_m.group(1))
            eu = (el_m.group(2) or "s").lower()
            line_elapsed = ev * (3600.0 if eu == "h" else (60.0 if eu == "m" else 1.0))

        if pct is None and (line_eta is not None or line_pct is not None):
            raw_eta_sec = line_eta
            pct = line_pct
            prog_label = line_label
            if line_eta is not None:
                break
        if line_pct is not None and line_elapsed is not None and len(pct_elapsed_samples) < 12:
            pct_elapsed_samples.append((line_pct, line_elapsed))
            if len(pct_elapsed_samples) >= 2 and pct_elapsed_samples[0][0] - pct_elapsed_samples[-1][0] >= 1.0:
                break

    if raw_eta_sec is None and pct is not None and 0.5 <= pct < 100.0:
        if len(pct_elapsed_samples) >= 2:
            p_hi, e_hi = pct_elapsed_samples[0]
            p_lo, e_lo = pct_elapsed_samples[-1]
            if p_hi > p_lo + 0.3 and e_hi > e_lo + 1.0:
                raw_eta_sec = (e_hi - e_lo) / (p_hi - p_lo) * (100.0 - p_hi)
        if raw_eta_sec is None:
            elapsed = pct_elapsed_samples[0][1] if pct_elapsed_samples else (
                (mtime - started_ts) if (started_ts is not None and mtime is not None and mtime > started_ts + 15) else None
            )
            if elapsed is not None and elapsed >= 10.0:
                raw_eta_sec = elapsed * (100.0 - pct) / pct

    if pct is not None:
        out["pct"] = pct
        out["progress_label"] = prog_label
    if raw_eta_sec is not None:
        rem = max(0.0, raw_eta_sec - min(age_sec, raw_eta_sec))
        fin_ts = now_ts + rem
        out["eta_sec"] = round(rem)
        out["eta_zh"] = f"剩 {_format_duration_zh(rem)}" if rem >= 60 else "即将完成"
        out["eta_clock"] = _format_finish_clock(fin_ts, now_dt)
        out["eta_finish_ts"] = round(fin_ts)
    else:
        tail_txt = "\n".join(lines[-8:])
        has_err = any(k in tail_txt for k in ("FileNotFoundError", "Traceback", "CUDA out of memory"))
        if has_err:
            out["eta_zh"] = "日志异常 · 需检查"
            out["eta_warn"] = True
        elif started_ts is not None and now_ts >= started_ts:
            out["eta_zh"] = f"启动中 · 已跑 {_format_duration_zh(now_ts - started_ts)}"
        else:
            out["eta_zh"] = "启动中"
    return out


def _load_colab(vault: Path) -> dict:
    """Load live Colab CU balance, burn rate, account breakdown, leases, jobs, and real local GPU."""
    data_dir = vault / "知识库" / "_数据"
    state = _read_json(data_dir / "colab_hub_state.json")
    state = state if isinstance(state, dict) else {}

    accounts: list[dict] = []
    total_rate = 0.0
    for acc in (state.get("accounts") or []):
        if not isinstance(acc, dict):
            continue
        bal = _to_float(acc.get("balance"))
        rate = _to_float(acc.get("rate")) or 0.0
        total_rate += max(0.0, rate)
        accounts.append({
            "name": str(acc.get("name") or "账号"),
            "primary": bool(acc.get("primary")),
            "vms": int(acc.get("vms") or 0),
            "balance": round(bal, 2) if bal is not None else None,
            "rate": round(rate, 2),
            "hours": str(acc.get("hours") or ""),
        })

    total_cu = _to_float(state.get("total_cu"))
    if total_cu is None and accounts:
        bals = [a["balance"] for a in accounts if a["balance"] is not None]
        total_cu = round(sum(bals), 2) if bals else None

    leases: list[dict] = []
    for ls in (state.get("leases") or []):
        if isinstance(ls, dict):
            leases.append({
                "account": str(ls.get("account") or ""),
                "gpu": str(ls.get("gpu") or ""),
                "active_jobs": int(ls.get("active_jobs") or 0),
                "label": str(ls.get("label") or ""),
            })

    jobs_by_id: dict[str, dict] = {}
    for j in (state.get("jobs") or []):
        if not isinstance(j, dict):
            continue
        jid = str(j.get("id") or j.get("name") or "")
        st = str(j.get("status") or "").lower()
        jobs_by_id[jid] = {
            "id": jid,
            "name": str(j.get("name") or jid),
            "project": str(j.get("project") or ""),
            "status": st,
            "status_zh": _JOB_STATUS_ZH.get(st, st or "未知"),
            "gpu": str(j.get("gpu") or ""),
            "account": str(j.get("account") or ""),
            "updated": str(j.get("updated") or j.get("started_at") or ""),
            "started_at": str(j.get("started_at") or ""),
            "note": str(j.get("note") or ""),
        }

    counts = {
        "running": int(state.get("running_total") or 0),
        "queued": int(state.get("queued_total") or state.get("queued") or 0),
        "done": 0,
        "failed": 0,
    }

    # Augment counts and historical jobs from ~/.colab-hub/hub.db when available (read-only)
    hub_home = Path(os.environ.get("COLAB_HUB_HOME") or (Path.home() / ".colab-hub"))
    db_path = hub_home / "hub.db"
    db_used = False
    if db_path.is_file() and "PYTEST_CURRENT_TEST" not in os.environ:
        try:
            with contextlib.closing(sqlite3.connect(str(db_path), timeout=2.0)) as conn:
                db_used = True
                conn.row_factory = sqlite3.Row
                for r in conn.execute("SELECT status, COUNT(*) AS c FROM jobs GROUP BY status").fetchall():
                    k = str(r["status"] or "").lower()
                    if k in counts:
                        counts[k] = max(counts[k], int(r["c"]))
                rows = conn.execute(
                    "SELECT id, name, project, status, COALESCE(NULLIF(allocated_gpu, ''), gpus) AS gpu, account, "
                    "started_at, last_note, COALESCE(NULLIF(finished_at, ''), NULLIF(started_at, ''), created_at) AS ts "
                    "FROM jobs ORDER BY CASE status WHEN 'running' THEN 0 WHEN 'queued' THEN 1 ELSE 2 END, ts DESC LIMIT 24"
                ).fetchall()
                for r in rows:
                    jid = str(r["id"])
                    ts_s = str(r["ts"] or "")[:16].replace("T", " ")
                    st_at = str(r["started_at"] or "")[:19].replace("T", " ")
                    if jid in jobs_by_id:
                        if not jobs_by_id[jid]["updated"] and ts_s:
                            jobs_by_id[jid]["updated"] = ts_s
                        if not jobs_by_id[jid]["started_at"] and st_at:
                            jobs_by_id[jid]["started_at"] = st_at
                        if not jobs_by_id[jid]["project"] and r["project"]:
                            jobs_by_id[jid]["project"] = str(r["project"])
                        if not jobs_by_id[jid]["note"] and r["last_note"]:
                            jobs_by_id[jid]["note"] = str(r["last_note"])
                        continue
                    st = str(r["status"] or "").lower()
                    jobs_by_id[jid] = {
                        "id": jid,
                        "name": str(r["name"] or jid),
                        "project": str(r["project"] or ""),
                        "status": st,
                        "status_zh": _JOB_STATUS_ZH.get(st, st or "未知"),
                        "gpu": str(r["gpu"] or ""),
                        "account": str(r["account"] or ""),
                        "updated": ts_s,
                        "started_at": st_at,
                        "note": str(r["last_note"] or ""),
                    }
        except sqlite3.Error:
            pass

    # Enrich running/queued jobs with live progress & ETA parsed from tail logs (O(1) read)
    logs_dir = hub_home / "logs"
    for j in jobs_by_id.values():
        log_f = (logs_dir / f"{j['id']}.log") if (j["status"] == "running" and "PYTEST_CURRENT_TEST" not in os.environ) else None
        prog = parse_job_progress(log_f, started_at=j.get("started_at", ""), status=j["status"], note=j.get("note", ""))
        j.update(prog)

    if not counts["running"] and jobs_by_id:
        counts["running"] = sum(1 for j in jobs_by_id.values() if j["status"] == "running")
        counts["queued"] = sum(1 for j in jobs_by_id.values() if j["status"] == "queued")
        counts["done"] = sum(1 for j in jobs_by_id.values() if j["status"] == "done")
        counts["failed"] = sum(1 for j in jobs_by_id.values() if j["status"] == "failed")

    # Real local GPU: prefer live daemon telemetry in colab_hub_state.json; avoid stale colab_* fallback
    lg_raw = state.get("local_gpu")
    local_gpu: dict | None = None
    if isinstance(lg_raw, dict) and lg_raw.get("name"):
        mem_used = _to_float(lg_raw.get("mem_used_mib"))
        mem_tot = _to_float(lg_raw.get("mem_total_mib"))
        util = _to_float(lg_raw.get("util_pct"))
        temp = _to_float(lg_raw.get("temp_c"))
        st_raw = str(lg_raw.get("status") or "").lower()
        local_gpu = {
            "name": str(lg_raw.get("name")).replace("NVIDIA GeForce ", ""),
            "status_zh": "运行中" if st_raw == "busy" else ("空闲" if st_raw == "idle" else "在线"),
            "tone": "warn" if (util or 0) >= 75 else ("info" if st_raw == "busy" else "ok"),
            "util_pct": round(util, 1) if util is not None else None,
            "mem_used_gb": round(mem_used / 1024.0, 1) if mem_used is not None else None,
            "mem_total_gb": round(mem_tot / 1024.0, 1) if mem_tot is not None else None,
            "mem_pct": round(mem_used / mem_tot * 100.0, 1) if (mem_used is not None and mem_tot) else None,
            "temp_c": round(temp) if temp is not None else None,
            "active_job": str(lg_raw.get("active_job") or ""),
            "updated": str(state.get("updated") or ""),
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
        "updated": str(state.get("updated") or ""),
        "total_cu": round(total_cu, 2) if total_cu is not None else None,
        "total_rate": round(total_rate, 2),
        "active_vms": int(state.get("active_vms") or len(leases)),
        "accounts": accounts,
        "leases": leases,
        "counts": counts,
        "jobs": jobs_sorted[:24],
        "local_gpu": local_gpu,
    }


def _pick_primary_window(wins: list[dict]) -> dict:
    """Prefer aggregate/weekly windows ('Total credits', '7 days', 'Weekly') over short burst windows."""
    if not wins:
        return {}
    for pref in ("total", "7 day", "week", "month"):
        for w in wins:
            if pref in str(w.get("name") or "").lower():
                return w
    return wins[-1] if len(wins) > 1 else wins[0]


def _format_balance_zh(raw: str) -> str:
    s = _clean_text(raw)
    m = re.fullmatch(r"([\d,.]+)\s*credits?", s, re.I)
    if m:
        try:
            return f"{float(m.group(1).replace(',', '')):,.0f} 积分"
        except ValueError:
            pass
    return s


def format_ai_quota(accounts_raw: list[dict], report: dict | None = None) -> dict:
    """Normalize live Magpie quota accounts + pacing report into privacy-safe Chinese display rows."""
    now_utc = _dt.datetime.now(_dt.timezone.utc)
    rep = report if isinstance(report, dict) else {}
    alert_keys: dict[tuple[str, str], dict] = {}
    for al in (rep.get("conserve_alerts") or []):
        if isinstance(al, dict):
            alert_keys[(str(al.get("provider") or "").lower(), str(al.get("plan") or "").lower())] = al
    surplus_keys: dict[tuple[str, str], dict] = {}
    surplus_by_prov: dict[str, dict] = {}
    for sp in (rep.get("surplus_pools") or []):
        if isinstance(sp, dict):
            p = str(sp.get("provider") or "").lower()
            surplus_keys[(p, str(sp.get("plan") or "").lower())] = sp
            surplus_by_prov.setdefault(p, sp)

    rows: list[dict] = []
    for acc in (accounts_raw or []):
        if not isinstance(acc, dict):
            continue
        prov = str(acc.get("provider") or "").lower()
        plan = str(acc.get("plan") or "").strip()
        kind = str(acc.get("kind") or "subscription").lower()
        pname = _PROVIDER_ZH.get(prov, str(acc.get("name") or prov or "模型"))
        label = f"{pname} · {plan}" if plan and plan.lower() != pname.lower() else pname

        wins = [w for w in (acc.get("windows") or []) if isinstance(w, dict) and not w.get("text")]
        primary_win = _pick_primary_window(wins)
        rem = _to_float(primary_win.get("remaining"))
        used = _to_float(primary_win.get("used"))
        if rem is None and used is not None:
            rem = max(0.0, 100.0 - used)
        if used is None and rem is not None:
            used = max(0.0, 100.0 - rem)
        if rem is None and kind == "balance":
            import quota_router as _qr
            rem = _qr.extract_balance_remaining_pct(acc)
            used = round(100.0 - rem, 1) if rem is not None else None
        reset_zh = _format_reset_zh(str(primary_win.get("resetsAt") or ""), now_utc)
        bal = _format_balance_zh(str(acc.get("balance") or ""))

        key = (prov, plan.lower())
        al = alert_keys.get(key)
        sp = surplus_keys.get(key) or (surplus_by_prov.get(prov) if not plan else None)
        if al:
            pace_zh, tone = "过速告警", "err"
            eta = _to_float(al.get("eta_empty_days"))
            pace_r = _to_float(al.get("pace_ratio"))
            detail = f"消耗速率 {pace_r:.1f}x" + (f" · 预计 {eta:.1f} 天耗尽" if eta else "")
            if reset_zh:
                detail = f"{detail} · {reset_zh}"
        elif rem is not None and rem <= 5.0:
            pace_zh, tone = "即将耗尽", "err"
            detail = reset_zh or "剩余不足 5%"
        elif sp:
            pace_zh, tone = "充裕待消纳", "ok"
            daily = sp.get("daily_target")
            days_exp = _to_float(sp.get("days_to_reset"))
            waste = _to_float(sp.get("projected_waste_pct"))
            if daily:
                daily_clean = re.sub(r"/d$", "", str(daily).strip())
                exp_s = f" · 约 {days_exp:.0f} 天到期" if days_exp else ""
                detail = f"日均可用 {daily_clean}{exp_s}"
            elif waste and waste >= 20:
                detail = f"{reset_zh} · 预计余量 {waste:.0f}%" if reset_zh else f"预计余量 {waste:.0f}%"
            else:
                detail = reset_zh or "额度充裕"
        else:
            pinfo = (rep.get("providers") or {}).get(prov) or {}
            pst = str(pinfo.get("pace_status") or "").upper()
            pace_zh, tone = _PACE_ZH.get(pst, ("正常使用", "info"))
            detail = reset_zh or bal or "状态正常"

        rows.append({
            "label": label,
            "provider": prov,
            "plan": plan,
            "kind": kind,
            "remaining_pct": round(rem, 1) if rem is not None else None,
            "used_pct": round(used, 1) if used is not None else None,
            "balance": bal,
            "reset_zh": reset_zh,
            "pace_zh": pace_zh,
            "tone": tone,
            "detail_zh": detail,
        })

    # Fallback when gateway accounts list is unavailable: summarize from report["providers"]
    if not rows and isinstance(rep.get("providers"), dict):
        for prov, info in rep["providers"].items():
            if not isinstance(info, dict):
                continue
            pst = str(info.get("pace_status") or "").upper()
            pace_zh, tone = _PACE_ZH.get(pst, ("正常", "info"))
            rows.append({
                "label": _PROVIDER_ZH.get(prov.lower(), prov),
                "provider": prov,
                "plan": "",
                "kind": "summary",
                "remaining_pct": None,
                "used_pct": None,
                "balance": "",
                "reset_zh": "",
                "pace_zh": pace_zh,
                "tone": tone,
                "detail_zh": _clean_text(str(info.get("summary") or "")),
            })

    rows.sort(key=lambda r: (0 if r["tone"] == "err" else (1 if r["tone"] == "warn" else 2), r["remaining_pct"] if r["remaining_pct"] is not None else 999))
    err_n = sum(1 for r in rows if r["tone"] == "err")
    ok_n = sum(1 for r in rows if r["tone"] == "ok")
    return {
        "online": bool(rep.get("gateway_online") or rows),
        "model_count": int(rep.get("online_model_count") or 0),
        "alert_count": err_n,
        "surplus_count": ok_n,
        "accounts": rows,
    }


def _load_ai_quota(*, include_live: bool = True) -> dict:
    if not include_live or "PYTEST_CURRENT_TEST" in os.environ:
        return {"online": False, "model_count": 0, "alert_count": 0, "surplus_count": 0, "accounts": []}
    try:
        import quota_router

        accs, _models = quota_router.fetch_gateway_state()
        rep = quota_router.build_quota_report()
        return format_ai_quota(accs if isinstance(accs, list) else [], rep if isinstance(rep, dict) else {})
    except Exception:
        return {"online": False, "model_count": 0, "alert_count": 0, "surplus_count": 0, "accounts": []}


def _load_projects(vault: Path, today: _dt.date) -> list[dict]:
    raw = _read_json(vault / "知识库" / "_数据" / "项目.json")
    if not isinstance(raw, dict):
        return []

    # Detect shared roots (primary & sub-line sharing one directory) so secondary projects don't copy root focus
    root_owners: dict[str, str] = {}
    for name, cfg in raw.items():
        if not isinstance(cfg, dict):
            continue
        rstr = str(cfg.get("root") or "").strip()
        if not rstr:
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

        ddl = str(cfg.get("deadline") or "").strip()
        days_left: int | None = None
        ddl_zh = ""
        if ddl:
            try:
                days_left = (_dt.date.fromisoformat(ddl) - today).days
                ddl_zh = f"截稿 {ddl}（剩 {days_left} 天）" if days_left >= 0 else f"已过 {ddl}（{-days_left} 天）"
            except ValueError:
                ddl_zh = ddl

        role = str(cfg.get("role") or "research")
        mode = str(cfg.get("mode") or role)
        status = str(cfg.get("status") or "active")
        paper_dirs = [str(d) for d in _as_list(cfg.get("paper_dirs"))]
        has_goal_md = bool(is_root_owner and root and (root / "GOAL.md").is_file())
        goal_md_text = ""
        if has_goal_md and root:
            try:
                goal_md_text = (root / "GOAL.md").read_text(encoding="utf-8-sig", errors="replace").strip()
            except OSError:
                goal_md_text = ""
        items.append({
            "name": str(name),
            "role": role,
            "role_zh": _ROLE_ZH.get(role, role),
            "mode": mode,
            "mode_zh": _MODE_ZH.get(mode, mode),
            "status": status,
            "status_zh": _STATUS_ZH.get(status, status),
            "deadline": ddl,
            "ddl_zh": ddl_zh,
            "days_left": days_left,
            "description": str(cfg.get("description") or "").strip(),
            "goal": research_hub_md.extract_goal_line(root) if has_goal_md and root else "",
            "has_goal_md": has_goal_md,
            "goal_md_text": goal_md_text,
            "goal_criteria": research_hub_md.extract_goal_criteria_with_progress(goal_md_text, root if is_root_owner else None),
            "north_star": "",
            "focus": focus,
            "notebook_highlights": research_hub_md.extract_notebook_highlights(root if is_root_owner else None),
            "notebook_sections": research_hub_md.extract_notebook_sections(root if is_root_owner else None),
            "is_root_owner": is_root_owner,
            "constraints": [str(c) for c in _as_list(cfg.get("constraints"))][:4],
            "root": str(root) if root else "",
            "library": str(cfg.get("library") or "").strip(),
            "paper_dirs": paper_dirs,
            "paper_gate": research_hub_md.extract_paper_gate_line(vault, root if is_root_owner else None, paper_dirs),
            "recent_runs": research_hub_md.find_recent_run_specs(root if is_root_owner else None),
            "freshness": (rds_freshness.scan_freshness(root) if (is_root_owner and root and root.is_dir()) else None),
        })

    items.sort(key=lambda x: (
        0 if x["status"] == "active" and x["role"] == "research" else (1 if x["status"] == "active" else 2),
        x["days_left"] if x["days_left"] is not None else 9999,
        x["name"].lower(),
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
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if not isinstance(obj, dict) or str(obj.get("status", "active")) != "active" or str(obj.get("superseded_by") or "").strip():
                continue
            stmt = str(obj.get("statement") or "").strip()
            if not stmt:
                continue
            kind = str(obj.get("kind") or "asset")
            anti = bool(_ANTI_RE.search(stmt))
            entries.append({
                "id": str(obj.get("id") or ""),
                "project": proj,
                "kind": kind,
                "kind_zh": "反默认认知" if anti else _KIND_ZH.get(kind, kind),
                "anti_default": anti,
                "statement": stmt,
                "scope": str(obj.get("scope") or ""),
                "evidence": [str(x) for x in _as_list(obj.get("evidence"))],
                "tags": [str(x) for x in _as_list(obj.get("tags"))],
                "date": str(obj.get("date") or ""),
            })
    entries.sort(key=lambda e: (not e["anti_default"], e["date"], e["id"]), reverse=False)
    entries.sort(key=lambda e: (1 if e["anti_default"] else 0, e["date"]), reverse=True)
    return entries


def _load_programs(projects: list[dict]) -> list[dict]:
    by_path: dict[Path, dict] = {}
    for pr in projects:
        if not pr["root"] or not pr.get("is_root_owner", True):
            continue
        pf = Path(pr["root"]) / "program.json"
        if not pf.is_file():
            continue
        rp = pf.resolve()
        if rp in by_path:
            continue
        data = _read_json(pf)
        if not isinstance(data, dict):
            continue
        raw_props = [p for p in (data.get("propositions") or []) if isinstance(p, dict)]
        focus_ids, focus_note = research_hub_md.expand_focus_ids(data.get("focus"), raw_props)
        props = [
            {
                "id": str(p.get("id") or ""),
                "parent": str(p.get("parent") or ""),
                "title": str(p.get("title") or p.get("statement") or p.get("claim") or ""),
                "status": research_hub_md.normalize_prop_status(p.get("status")),
                "in_focus": bool(p.get("in_focus") or str(p.get("id") or "") in focus_ids),
                "result": str(p.get("result") or "").strip(),
            }
            for p in raw_props
        ]
        if focus_note and not pr.get("focus"):
            pr["focus"] = focus_note
        ns_text = research_hub_md.north_star_text(data.get("north_star") or data.get("goal"))
        if ns_text:
            pr["north_star"] = ns_text
            if not pr.get("goal"):
                pr["goal"] = ns_text
        by_path[rp] = {
            "project": pr["name"],
            "north_star": ns_text,
            "has_goal_md": bool(pr.get("has_goal_md")),
            "goal_md_text": str(pr.get("goal_md_text") or ""),
            "goal_criteria": pr.get("goal_criteria") or {},
            "focus_ids": focus_ids,
            "focus_note": focus_note,
            "counts": research_hub_md.count_four_state(props),
            "propositions": props,
        }
    return list(by_path.values())


def _find_pdfs(vault: Path, projects: list[dict]) -> list[dict]:
    found: list[dict] = []
    seen: set[Path] = set()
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
                        "project": pr["name"],
                        "name": pdf.name,
                        "uri": rp.as_uri(),
                        "mtime": _dt.datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"),
                        "size_kb": max(1, int(st.st_size // 1024)),
                    })
                except OSError:
                    continue
    found.sort(key=lambda x: x["mtime"], reverse=True)
    return found[:30]


def collect_hub_payload(vault: Path, *, today: _dt.date | None = None, include_live_quota: bool = True) -> dict:
    today = today or _dt.date.today()
    projects = _load_projects(vault, today)
    knowledge = _load_knowledge(vault)
    colab = _load_colab(vault)
    ai_quota = _load_ai_quota(include_live=include_live_quota)
    programs = _load_programs(projects)
    pdfs = _find_pdfs(vault, projects)
    taste_raw = rds_taste.load_taste_text()
    try:
        res_info = rds_resources.resolve_active_guard(rds_profile.load_profile())
        rg, sg = res_info.get("guard") or {}, res_info.get("storage") or {}
    except Exception:
        rg, sg = {}, {}
    return {
        "schema": "rds-hub-state/v1",
        "vault_name": vault.name,
        "vault_root": str(vault.resolve()),
        "generated_at": _dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "today": today.isoformat(),
        "resource_guard": rg,
        "storage_guard": sg,
        "projects": projects,
        "knowledge": knowledge,
        "colab": colab,
        "compute": {"colab": colab, "local_gpu": colab.get("local_gpu")},
        "ai_quota": ai_quota,
        "programs": programs,
        "pdfs": pdfs,
        "frontier": rds_frontier.build_timeline(profile={"vault": str(vault.resolve())}, hours=72, limit=12),
        "taste": {
            "principles_zh": _PRINCIPLES_ZH,
            "aphorisms_ai": rds_taste.parse_aphorisms(taste_raw),
        },
    }


def write_hub(
    vault: Path,
    *,
    out: Path | None = None,
    today: _dt.date | None = None,
    open_browser: bool = False,
    write_md: bool = True,
) -> Path:
    """Build and atomically write canonical `hub_state.json`, HTML cockpit, and Obsidian Markdown projections."""
    vault = vault.resolve()
    payload = collect_hub_payload(vault, today=today)
    research_hub_md.write_hub_state(vault, payload)
    if write_md:
        research_hub_md.write_markdown_views(vault, payload)
    target = (out or (vault / PAGE_HTML)).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".html.tmp")
    tmp.write_text(render_hub_html(payload), encoding="utf-8", newline="\n")
    os.replace(tmp, target)
    if open_browser:
        webbrowser.open(target.as_uri())
    return target


def write_dashboard(vault: Path, *, today: _dt.date | None = None, html_only: bool = False) -> Path:
    """Drop-in compatibility entry point for legacy command_center / nightly_vault callers."""
    return write_hub(vault, today=today, write_md=not html_only)


def _default_vault() -> Path | None:
    raw = rds_profile.profile_str("vault", "").strip()
    return Path(raw).expanduser() if raw else None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build canonical hub_state.json + Obsidian Markdown projections + HTML Research Hub.")
    ap.add_argument("--vault", type=Path, default=None, help="Obsidian/research vault directory.")
    ap.add_argument("--out", type=Path, default=None, help="Output HTML path (default: <vault>/00-科研指挥台.html).")
    ap.add_argument("--today", default=None, help="Override today date (YYYY-MM-DD).")
    ap.add_argument("--open", action="store_true", help="Open generated page in default browser.")
    ap.add_argument("--json", action="store_true", help="Print collected JSON payload instead of writing files.")
    ap.add_argument("--no-md", action="store_true", help="Skip generating Obsidian Markdown projections.")
    ap.add_argument("--skip-colab", action="store_true", help="Skip Colab state inclusion (legacy compatibility).")
    ap.add_argument("--with-md", action="store_true", help="Explicitly write Markdown projections (now default).")
    ap.add_argument("--html-only", action="store_true", help="Write HTML + hub_state.json without Markdown files.")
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
        payload = collect_hub_payload(vault, today=today_d)
        if args.skip_colab:
            payload["colab"] = {}
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    want_md = (not args.no_md) and (not args.html_only or args.with_md)
    out_path = write_hub(vault, out=args.out, today=today_d, open_browser=args.open, write_md=want_md)
    print(f"RESEARCH HUB READY -> {out_path} (state={vault / research_hub_md.STATE_REL}, md={want_md})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
