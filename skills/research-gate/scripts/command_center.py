"""Render the daily Obsidian research dashboard from local project receipts."""

import argparse
from collections import Counter
from datetime import date, datetime
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET


ROOT_SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"
if str(ROOT_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(ROOT_SCRIPTS))
import rds_profile  # noqa: E402


PROJECTS = {
    "proj-alpha": "proj-alpha成果库",
    "proj-beta": "proj-beta成果库",
    "proj-gamma": "proj-gamma成果库",
}
PAGE = "00-今日科研指挥台.md"
PAGE_HTML = "00-科研指挥台.html"
COLAB_HUB_BOARD = "00-Colab任务调度台"
COLAB_STATE_FILE = "colab_hub_state.json"
OVERVIEW = "00-总览（先看这页）"
NIGHTLY = "proj-alpha成果库/90-自动生成/夜间任务状态"
CONTRIB = "proj-alpha成果库/90-自动生成/外部投稿合并建议"
LOCAL_GPU_FILE = "local_gpu_status.json"
FAILED = {"fail", "failed", "error", "失败"}
INACTIVE_STATUSES = {"paused", "archived"}
_COLAB_NAME_RE = re.compile(r"^(?:colab[_-]|hub_)", re.I)
_COLAB_SUMMARY_RE = re.compile(r"^(?:colab\b|colab_runner\b)|\bcolab_runner\b", re.I)


def _is_colab_run_record(name: str, summary: str = "", source: str = "") -> bool:
    if str(source or "").strip().lower() == "colab":
        return True
    n = str(name or "").strip()
    s = str(summary or "").strip()
    return bool(_COLAB_NAME_RE.search(n) or _COLAB_SUMMARY_RE.search(s))


def _is_telemetry_only_gpu_record(info: dict) -> bool:
    st = str(info.get("status") or "").strip().lower()
    sm = str(info.get("summary") or "").strip()
    return st in {"busy", "idle", "unknown"} or sm.startswith("实时监测")


def _sanitize_local_gpu_record(info: dict) -> dict:
    if not isinstance(info, dict) or not info:
        return {}
    if _is_colab_run_record(info.get("name", ""), info.get("summary", ""), info.get("source", "")):
        return {}
    return dict(info)


def _ts_diff_sec(older: str, newer: str) -> float:
    if not older or not newer:
        return 0.0
    try:
        t0 = datetime.fromisoformat(older.replace("Z", "+00:00"))
        t1 = datetime.fromisoformat(newer.replace("Z", "+00:00"))
        return (t1 - t0).total_seconds()
    except (ValueError, TypeError):
        return 0.0


def _load_sibling(name):
    path = Path(__file__).with_name(f"{name}.py")
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location(f"cc_{name}", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _load_vault_html():
    return _load_sibling("vault_html")


def _polish_alert(name, root):
    if root is None:
        return ""
    ledger = root / "ledger" / "experiments.jsonl"
    if not ledger.is_file():
        return ""
    mod = _load_sibling("polish_check")
    if mod is None:
        return ""
    try:
        rows = [json.loads(ln) for ln in ledger.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
        res = mod.check(rows)
    except Exception:
        return ""
    if not res.get("flagged"):
        return ""
    run = res.get("run") or []
    span = f"{run[0]}–{run[-1]}" if len(run) >= 2 else (run[0] if run else "")
    return f"连续调参提醒（{name}）：近 {len(run)} 次（{span}）集中于 {res.get('family', '同方法')}，建议对照核心问题复盘"


def _project_retro(name, root):
    if root is None or not root.is_dir():
        return None
    if not any((root / p).exists() for p in ("ledger/gpt_experience.jsonl", "ledger/experiments.jsonl", "scripts")):
        return None
    doc_path = ROOT_SCRIPTS / "doctor.py"
    if not doc_path.is_file():
        return None
    try:
        spec = importlib.util.spec_from_file_location("cc_doctor", doc_path)
        doc = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(doc)
        status, details = doc._retro(root)
    except Exception:
        return None
    workers = next((d.split(": ", 1)[1] for d in details if d.startswith("workers: ")), "")
    exps = next((d.split(": ", 1)[1] for d in details if d.startswith("experiments: ")), "")
    glue = next((d.split(": ", 1)[1] for d in details if d.startswith("project glue scripts: ")), "")
    proposals = [d.split(": ", 1)[1] for d in details if d.startswith("delta proposal: ")]
    if not any((workers, exps, glue, proposals)):
        return None
    return {"project": name, "status": status, "workers": workers, "experiments": exps, "glue": glue, "proposals": proposals}


def read_text(path):
    try:
        return path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError):
        return ""


def read_json(path):
    try:
        value = json.loads(read_text(path))
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def active_knowledge(data):
    counts = Counter()
    for path in data.glob("*.jsonl"):
        if path.name == "总览刷新记录.jsonl":
            continue
        for line in read_text(path).splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("status") == "active":
                counts[path.stem] += 1
    return counts


def link(path, label, *, table=False):
    return "[[" + path + (r"\|" if table else "|") + label + "]]"


def latest_pdfs_items(vault, library):
    latest = {}
    drafts = vault / library / "论文草稿"
    if not drafts.is_dir():
        return []
    for pdf in drafts.rglob("*.pdf"):
        relative = pdf.relative_to(drafts)
        if not pdf.is_file() or any(part in {"_已并入大稿", "99-归档"} for part in relative.parts[:-1]):
            continue
        try:
            modified = pdf.stat().st_mtime_ns
        except OSError:
            continue
        suffix = re.search(r"[_-](zh|cn|en)$", pdf.stem, re.I)
        language = "ZH" if suffix and suffix[1].lower() in {"zh", "cn"} else "EN"
        candidate = modified, -len(relative.parts), relative.as_posix()
        if language not in latest or candidate > latest[language]:
            latest[language] = candidate
    return [(Path(name).stem, f"{library}/论文草稿/{name}")
            for _, _, name in sorted(latest.values(), key=lambda entry: entry[2])]


def latest_pdfs(vault, library):
    return " · ".join(link(rel, label, table=True) for label, rel in latest_pdfs_items(vault, library)) or "—"


def _project_role(config):
    role = str((config or {}).get("role") or "research").strip().lower()
    return role if role in {"research", "tool", "reference"} else "research"


def _project_status(config):
    return str((config or {}).get("status") or "active").strip().lower()


def _tool_status(root):
    if root is None or not root.is_dir():
        return "—"
    win_kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "log", "-1", "--format=%h %cs %s"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=2, check=False, **win_kw,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            line = " ".join(proc.stdout.strip().splitlines()[0].split())
            return line[:64] + ("…" if len(line) > 64 else "")
    except (OSError, subprocess.SubprocessError):
        pass
    return "local"


def _focus_scope(prog):
    focus = prog.get("focus") if isinstance(prog, dict) else None
    active = focus.get("active") if isinstance(focus, dict) else None
    if not isinstance(active, list):
        return None
    seeds = {str(x).strip() for x in active if isinstance(x, str) and x.strip()}
    if not seeds:
        return None
    props = prog.get("propositions") or []
    children = {}
    for node in props:
        if isinstance(node, dict) and node.get("parent") and node.get("id"):
            children.setdefault(str(node["parent"]), []).append(str(node["id"]))
    scope = set(seeds)
    stack = list(seeds)
    while stack:
        cur = stack.pop()
        for child in children.get(cur, ()):
            if child not in scope:
                scope.add(child)
                stack.append(child)
    return scope


def table_rows(text):
    for line in text.splitlines():
        if line.startswith("|") and line.endswith("|"):
            yield [value.strip() for value in line[1:-1].split("|")]


def project_status(root):
    if root is None:
        return "—", "", ""
    raw = read_text(root / "STATUS.md")
    block = re.search(r"<!-- AUTO:STATUS START[^>]*-->(.*?)<!-- AUTO:STATUS END[^>]*-->", raw, re.S)
    text = block[1] if block else ""
    running = re.search(r"(?m)^-\s*进行中[：:]\s*(.+)$", text)
    cards = [row for row in table_rows(text) if len(row) >= 3 and row[0].isdigit()]
    status = []
    if cards:
        card, _, verdict, *_ = cards[-1]
        status.append(f"{card} {verdict}")
    if running and running[1].strip() not in {"无", "—", "-"}:
        status.append(running[1].strip())
    jump = re.search(r"(?m)^-\s*(主线连续未过线[：:].*跳出复盘.*)$", text)
    return " · ".join(status) or "—", jump[1].strip() if jump else "", read_text(root / "ledger/COLAB_LIVE_BOARD.md")


def _resolve_dir(vault, root, raw):
    p = Path(raw)
    if p.is_absolute():
        return p
    if (vault / p).exists():
        return vault / p
    if root is not None and (root / p).exists():
        return root / p
    return vault / p


def paper_debt(vault, config, library):
    raw_dirs = []
    pdirs = config.get("paper_dirs")
    if isinstance(pdirs, list):
        raw_dirs.extend(d for d in pdirs if isinstance(d, str) and d.strip())
    if isinstance(config.get("paper_dir"), str) and config["paper_dir"].strip():
        raw_dirs.append(config["paper_dir"])
    root = (vault / config["root"]) if isinstance(config.get("root"), str) and config["root"].strip() else None
    if root is not None:
        raw_dirs.append(str(root))
    drafts = vault / library / "论文草稿"
    if drafts.is_dir():
        for latex_dir in sorted(drafts.glob("*/latex")):
            raw_dirs.append(str(latex_dir))

    seen, errs, sorries, tbds = set(), 0, 0, 0
    for raw in raw_dirs:
        d = _resolve_dir(vault, root, raw)
        for rep in sorted(d.glob("paper_gate_report*.md")):
            try:
                key = str(rep.resolve())
            except OSError:
                key = str(rep)
            if key in seen or not rep.is_file():
                continue
            seen.add(key)
            text = read_text(rep)
            m = re.search(r"errors\s+(\d+)\s*\|\s*(?:sorry\s+(\d+)\s*\|)?", text)
            if m:
                errs += int(m.group(1))
                if m.group(2):
                    sorries += int(m.group(2))
            p = re.search(r"(?m)^-\s*placeholder\s+(\d+)\s+allowed placeholder", text)
            if p:
                tbds += int(p.group(1))
    parts = [label for count, label in (
        (errs, f"err {errs}"), (sorries, f"sorry {sorries}"), (tbds, f"TBD {tbds}"),
    ) if count]
    return " · ".join(parts), errs


def local_gpu_banner(data):
    info = _sanitize_local_gpu_record(read_json(data / LOCAL_GPU_FILE))
    name = str(info.get("name") or "").strip()
    if not name or _is_telemetry_only_gpu_record(info):
        return ""
    status = str(info.get("status") or "ok").strip()
    summary = " ".join(str(info.get("summary") or "").split())[:48]
    return f"本地 GPU {name} {status}" + (f"（{summary}）" if summary else "")


def north_star_actions(vault, projects, today):
    prog_script = Path(__file__).with_name("program.py")
    if not prog_script.is_file():
        return []
    spec = importlib.util.spec_from_file_location("cc_program", prog_script)
    mod = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)
    except Exception:
        return []
    actions = []
    for name, config in projects.items():
        if not isinstance(config, dict) or not isinstance(config.get("root"), str) or not config["root"].strip():
            continue
        if _project_role(config) != "research" or _project_status(config) in INACTIVE_STATUSES:
            continue
        prog_path = vault / config["root"] / "program.json"
        if not prog_path.is_file():
            continue
        try:
            prog = mod.load(prog_path)
            agenda = mod.review(prog, today=str(today))
        except Exception:
            continue
        scope = _focus_scope(prog)
        ready = [nid for nid in agenda.get("ready_to_compose", []) if scope is None or nid in scope]
        cands = [nid for nid in agenda.get("paper_candidates", []) if scope is None or nid in scope]
        if ready:
            actions.append(f"北极星可往回合（{name}）：" + "、".join(ready))
        if cands:
            actions.append(f"北极星可切新论文/并入大稿（{name}）：" + "、".join(cands))
    return actions


def colab_status(boards, *, hub_board="", colab_state=None):
    candidates = []
    for board in boards:
        cu = re.search(r"(?im)^(?:Colab.*?[：:]\s*)?(?:剩余\s*)?`?(\d[\d,]*(?:\.\d+)?)\s*CU\b", board)
        active = re.search(r"(?i)(?:活跃实例\s*[：:]?\s*|Active:\s*)`?(\d+)", board)
        updated = re.search(r"(?im)^Updated:\s*`?(\d{4}-\d\d-\d\d[ T]\d\d:\d\d(?::\d\d)?)", board)
        if cu or active:
            candidates.append((updated[1].replace("T", " ") if updated else "", False, "",
                               cu[1] if cu else "—", active[1] if active else "—"))
    summary = re.search(r"(?m)^> 更新 (\d{4}-\d\d-\d\d \d\d:\d\d(?::\d\d)?)[^\n]*", hub_board)
    if summary:
        cu = re.search(r"剩余\s+`?([\d,.]+)\s+CU", summary[0])
        active = re.search(r"活跃实例\s+`?(\d+)", summary[0])
        queued_m = re.search(r"排队\s+`?(\d+)", summary[0])
        if cu or active:
            candidates.append((summary[1], True, queued_m[1] if queued_m else "",
                               cu[1] if cu else "—", active[1] if active else "—"))
    if isinstance(colab_state, dict) and (colab_state.get("total_cu") is not None or colab_state.get("accounts")):
        st_updated = str(colab_state.get("updated") or "").replace("T", " ")
        st_cu = f"{float(colab_state['total_cu']):.2f}" if colab_state.get("total_cu") is not None else "—"
        st_active = str(colab_state.get("active_vms", "—"))
        st_queued = str(colab_state.get("queued", 0)) if colab_state.get("queued") is not None else ""
        if not summary and st_updated:
            candidates.append((st_updated, False, st_queued, st_cu, st_active))
    _, is_hub, queued_str, cu, active = max(candidates, default=("", False, "", "—", "—"))
    quota = f"{cu} CU" if cu != "—" else "—"
    banner = f"Colab 剩余 {quota} · 活跃实例 {active}"
    if queued_str:
        banner += f" · 排队 {queued_str}"
    if is_hub:
        banner += " " + link(COLAB_HUB_BOARD, "调度台")
    return banner


def notify_windows(title, body):
    if sys.platform != "win32" or os.environ.get("RDS_TOAST_NOTIFY", "").strip() != "1":
        return
    esc = lambda s: s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("'", "''")
    ps = ("[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null;"
          "$x = New-Object Windows.Data.Xml.Dom.XmlDocument;"
          f"$x.LoadXml('<toast><visual><binding template=\"ToastGeneric\"><text>{esc(title)}</text><text>{esc(body)}</text></binding></visual></toast>');"
          "$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe';"
          "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show([Windows.UI.Notifications.ToastNotification]::new($x))")
    try:
        subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps],
                       capture_output=True, timeout=15, check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired):
        pass


def query_gpu_brief():
    win_kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    try:
        r = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,utilization.gpu,memory.used,memory.total", "--format=csv,noheader"],
            capture_output=True, text=True, timeout=5, check=False, **win_kw,
        )
        if r.returncode == 0 and r.stdout.strip():
            return " ".join(r.stdout.strip().splitlines()[0].split())[:60]
    except (OSError, subprocess.TimeoutExpired):
        pass
    return ""


def query_gpu_metrics(*, runner=subprocess.run) -> list[tuple[int, int]] | None:
    extra = {"creationflags": subprocess.CREATE_NO_WINDOW} if (os.name == "nt" and runner is subprocess.run) else {}
    try:
        result = runner(
            ["nvidia-smi", "--query-gpu=utilization.gpu,memory.used", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5, check=False, **extra,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    if result.returncode or not result.stdout.strip():
        return None
    return [(int(util), int(mem)) for util, mem in
            (line.split(",") for line in result.stdout.splitlines() if line.strip())]


def wait_for_gpu_idle(*, max_util: int = 15, max_mem_mib: int = 4096, poll_sec: float = 30.0,
                      timeout_sec: float = 0.0, runner=subprocess.run, sleeper=time.sleep,
                      clock=time.monotonic) -> bool:
    start = clock()
    while True:
        metrics = query_gpu_metrics(runner=runner)
        if metrics is None or all(util <= max_util and mem <= max_mem_mib for util, mem in metrics):
            return True
        if timeout_sec > 0:
            remaining = timeout_sec - (clock() - start)
            if remaining <= 0:
                return False
            sleeper(min(poll_sec, remaining))
        else:
            sleeper(poll_sec)


def record_local_run(vault, name, status, summary="", *, duration_s=None, notify_user=True, today=None, source="local"):
    clean_summary = " ".join((summary or "").split())[:240]
    is_colab = _is_colab_run_record(name, clean_summary, source)
    dur = f" ({round(duration_s, 1)}s)" if duration_s is not None else ""
    toast_prefix = "Colab 任务" if is_colab else "本地任务"
    if vault is None:
        if notify_user:
            notify_windows(f"{toast_prefix} {status.upper()}：{name}{dur}", clean_summary)
        return None
    if not is_colab:
        data = vault / "知识库" / "_数据"
        data.mkdir(parents=True, exist_ok=True)
        payload = {
            "name": name,
            "status": status,
            "summary": clean_summary,
            "gpu": query_gpu_brief(),
            "duration_s": round(duration_s, 1) if duration_s is not None else None,
            "updated": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        (data / LOCAL_GPU_FILE).write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if notify_user:
        notify_windows(f"{toast_prefix} {status.upper()}：{name}{dur}", clean_summary or "已刷新科研指挥台")
    return write_dashboard(vault, today=today or date.today())


def _discover_library_doc(vault, projects, ordered, rel_stem, fallback_stem):
    for name in ordered:
        cfg = projects.get(name, {})
        lib = cfg.get("library") if isinstance(cfg, dict) else None
        if isinstance(lib, str) and lib.strip():
            cand = f"{lib.strip()}/{rel_stem}"
            if (vault / (cand + ".md")).is_file():
                return cand
    return fallback_stem


def _resolve_vault_name(vault):
    try:
        resolved = vault.resolve()
        return resolved.name if (resolved / ".obsidian").is_dir() else resolved.name
    except OSError:
        return vault.name


def _load_colab_snapshot(vault, boards, hub_board):
    data = vault / "知识库" / "_数据"
    state = read_json(data / COLAB_STATE_FILE)
    if state and any(k in state for k in ("accounts", "jobs", "leases", "total_cu")):
        return state
    banner = colab_status(boards, hub_board=hub_board)
    cu_m = re.search(r"剩余\s+([\d,.]+\s+CU|—)", banner)
    act_m = re.search(r"活跃实例\s+(\d+|—)", banner)
    q_m = re.search(r"排队\s+(\d+)", banner)
    return {
        "updated": "",
        "total_cu": None,
        "banner_cu": cu_m[1] if cu_m else "—",
        "active_vms": act_m[1] if act_m else "—",
        "queued": int(q_m[1]) if q_m else 0,
        "cap": 5,
        "accounts": [],
        "leases": [],
        "jobs": [],
    }


def _collect_dashboard(vault, *, today, doctor_json=None):
    data = vault / "知识库" / "_数据"
    projects = read_json(data / "项目.json")
    ordered = list(projects) if projects else list(PROJECTS)
    counts = active_knowledge(data)
    nightly_stem = _discover_library_doc(vault, projects, ordered, "90-自动生成/夜间任务状态", NIGHTLY)
    contrib_stem = _discover_library_doc(vault, projects, ordered, "90-自动生成/外部投稿合并建议", CONTRIB)
    nightly = read_text(vault / (nightly_stem + ".md"))
    contrib = read_text(vault / (contrib_stem + ".md"))
    doctor = read_json(doctor_json) if doctor_json else {}
    doctor_checks = doctor.get("checks", {})
    if not isinstance(doctor_checks, dict):
        doctor_checks = {}
    nightly_steps = {row[0]: row[1].lower() for row in table_rows(nightly) if len(row) >= 2}
    failures = [step for step, state in nightly_steps.items() if state in FAILED]
    if "有失败" in nightly and not failures:
        failures.append("夜间任务")
    failures.extend(f"doctor/{name}" for name, result in doctor_checks.items()
                    if isinstance(result, dict) and str(result.get("status")).lower() in FAILED)
    if doctor.get("ok") is False and not any(name.startswith("doctor/") for name in failures):
        failures.append("doctor")
    if any(status.strip() != "通过" for status in re.findall(r"(?m)^-\s*检查[：:](.+)$", contrib)):
        failures.append("外部投稿检查")

    sync_label = "有失败" if failures else "通过" if "全部通过" in nightly or doctor.get("ok") is True else "未记录"
    skills = doctor_checks.get("skills", {})
    if sync_label == "通过" and isinstance(skills, dict) and skills.get("status") == "WARN":
        sync_label = "待确认"
    sync_md = sync_label + (" " + link(nightly_stem, "夜间状态") if nightly else "")

    rows, boards, jumps, paper_errs = [], [], [], []
    research_items, tool_items, ref_items = [], [], []
    for name in ordered:
        config = projects.get(name, {})
        if not isinstance(config, dict):
            config = {}
        role = _project_role(config)
        p_status = _project_status(config)
        library = config.get("library") or (PROJECTS.get(name, f"{name}成果库") if role == "research" else "")
        raw_root = config.get("root")
        root = (vault / raw_root) if isinstance(raw_root, str) and raw_root.strip() else None
        root_uri = f"file:///{root.resolve().as_posix()}" if root is not None and root.exists() else ""
        overview_rel = f"{library}/{OVERVIEW}.md" if library and (vault / library / f"{OVERVIEW}.md").is_file() else (
            f"{library}/{OVERVIEW}" if library and (vault / library).is_dir() else ""
        )
        panel_rel = f"{library}/90-自动生成/进展面板.html" if library and (vault / library / "90-自动生成/进展面板.html").is_file() else ""
        tree_rel = f"{library}/90-自动生成/研究树看板.html" if library and (vault / library / "90-自动生成/研究树看板.html").is_file() else ""
        desc = str(config.get("description") or "").strip()

        if role == "tool":
            tool_items.append({
                "name": name,
                "description": desc,
                "status": p_status,
                "mode": config.get("mode", "tool"),
                "progress": _tool_status(root),
                "root": str(raw_root or ""),
                "root_uri": root_uri,
                "library": library,
                "overview_rel": overview_rel,
                "kb_count": counts.get(name, 0),
            })
            continue
        if role == "reference":
            ref_items.append({
                "name": name,
                "description": desc or "外部参考资料",
                "status": p_status,
                "library": library,
                "overview_rel": overview_rel,
                "root": str(raw_root or ""),
                "root_uri": root_uri,
                "kb_count": counts.get(name, 0),
            })
            continue

        status, jump, board = project_status(root)
        debt_badge, err_count = paper_debt(vault, config, library) if library or root else ("", 0)
        if debt_badge:
            status = debt_badge if status == "—" else f"{status} · {debt_badge}"
        if err_count and p_status not in INACTIVE_STATUSES:
            paper_errs.append(f"{name}：{debt_badge}")
        pdfs = latest_pdfs_items(vault, library) if library else []
        home = link(f"{library}/{OVERVIEW}", library, table=True) if library and (vault / library).is_dir() else "—"
        pdfs_md = " · ".join(link(rel, label, table=True) for label, rel in pdfs) or "—"
        rows.append(f"| {name} | {status.replace('|', '/')} | {pdfs_md} | {home} |")
        boards.append(board)
        if jump and p_status not in INACTIVE_STATUSES:
            jumps.append(f"{name} {jump}")
        html_progress = status
        if html_progress == "—" and root is not None and (root / ".git").exists():
            html_progress = _tool_status(root)
        research_items.append({
            "name": name,
            "description": desc,
            "mode": str(config.get("mode") or "research"),
            "status": p_status,
            "deadline": str(config.get("deadline") or ""),
            "progress": html_progress,
            "err_count": err_count,
            "has_alert": bool(jump or err_count),
            "pdfs": [{"label": lbl, "rel": rel} for lbl, rel in pdfs],
            "library": library,
            "overview_rel": overview_rel,
            "panel_rel": panel_rel,
            "tree_rel": tree_rel,
            "root": str(raw_root or ""),
            "root_uri": root_uri,
            "kb_count": counts.get(name, 0),
        })

    actions_md, actions_html = [], []
    pending = re.search(r"共\s*(\d+)\s*份待处理", contrib)
    if pending and int(pending[1]):
        actions_md.append(f"审核 {pending[1]} 份待处理协作投稿（PR），见 {link(contrib_stem, '合并建议')}")
        actions_html.append({"level": "warn", "text": f"审核 {pending[1]} 份待处理协作投稿（PR）",
                             "link_rel": contrib_stem + ".md", "link_label": "合并建议"})
    if jumps:
        text = "；".join(jumps)
        actions_md.append(text)
        actions_html.append({"level": "warn", "text": text})
    if paper_errs:
        text = "处理论文门禁报错：" + "；".join(paper_errs)
        actions_md.append(text)
        actions_html.append({"level": "err", "text": text})
    for ns in north_star_actions(vault, projects, today):
        actions_md.append(ns)
        actions_html.append({"level": "warn", "text": ns})
    rsi_retro = []
    for item in research_items:
        if item["status"] in INACTIVE_STATUSES:
            continue
        p_root = (vault / item["root"]) if item["root"] else None
        p_alert = _polish_alert(item["name"], p_root)
        if p_alert:
            actions_html.append({"level": "warn", "text": p_alert})
        retro = _project_retro(item["name"], p_root)
        if retro:
            rsi_retro.append(retro)
    if failures:
        failed = "、".join(dict.fromkeys(failures))
        actions_md.append(f"复核失败检查（{failed}）" + (f"，见 {link(nightly_stem, '夜间状态')}" if nightly else ""))
        actions_html.append({"level": "err", "text": f"复核失败检查（{failed}）",
                             "link_rel": (nightly_stem + ".md") if nightly else "", "link_label": "夜间状态"})

    breakdown = "、".join(f"{name} {count}" for name, count in sorted(counts.items()))
    knowledge = f"知识库 {sum(counts.values())} 条有效记录" + (f"（{breakdown}）" if breakdown else "")
    gpu_info = _sanitize_local_gpu_record(read_json(data / LOCAL_GPU_FILE))
    gpu_line = local_gpu_banner(data)
    hub_board = read_text(vault / (COLAB_HUB_BOARD + ".md"))
    colab_snap = _load_colab_snapshot(vault, boards, hub_board)
    telemetry_only = _is_telemetry_only_gpu_record(gpu_info)
    last_job_name = "" if telemetry_only else str(gpu_info.get("name") or "").strip()
    last_job_status = "" if telemetry_only else str(gpu_info.get("status") or "").strip()
    last_run_updated = str(gpu_info.get("updated") or "")
    if gpu_info:
        gpu_info["last_job_name"] = last_job_name
        gpu_info["last_job_status"] = last_job_status
        if last_run_updated:
            gpu_info["last_run_updated"] = last_run_updated
        if telemetry_only:
            gpu_info.pop("name", None)
    if isinstance(colab_snap.get("local_gpu"), dict):
        lg = colab_snap["local_gpu"]
        merged_gpu = dict(gpu_info)
        merged_gpu["last_job_name"] = last_job_name
        metrics_updated = str(colab_snap.get("updated") or "")
        if last_run_updated:
            merged_gpu["last_run_updated"] = last_run_updated
        if metrics_updated:
            merged_gpu["metrics_updated"] = metrics_updated
        if (
            last_job_status.lower() == "running"
            and lg.get("telemetry_ok")
            and str(lg.get("status") or "").lower() == "idle"
            and not lg.get("active_job")
            and _ts_diff_sec(last_run_updated, metrics_updated) >= 300.0
        ):
            last_job_status = "stale"
        merged_gpu["last_job_status"] = last_job_status
        for k in ("util_pct", "mem_used_mib", "mem_total_mib", "temp_c", "active_job", "queued", "telemetry_ok"):
            if k in lg:
                merged_gpu[k] = lg[k]
        if lg.get("name"):
            merged_gpu["device_name"] = lg["name"]
        if telemetry_only:
            merged_gpu.pop("name", None)
        if lg.get("status"):
            merged_gpu["status"] = lg["status"]
        if lg.get("active_job"):
            merged_gpu["active_local_job"] = lg["active_job"]
        elif last_job_status.lower() == "running" and last_job_name:
            merged_gpu["active_local_job"] = last_job_name
        else:
            merged_gpu["active_local_job"] = ""
        # Drop stale local_gpu_status.json live-telemetry strings when newer colab_hub metrics arrived.
        if metrics_updated and (not last_run_updated or metrics_updated > last_run_updated):
            if str(merged_gpu.get("summary") or "").startswith("实时监测"):
                merged_gpu["summary"] = ""
            if lg.get("telemetry_ok", lg.get("util_pct") is not None) and merged_gpu.get("gpu"):
                merged_gpu["gpu"] = ""
        latest_updated = max(last_run_updated, metrics_updated)
        if latest_updated:
            merged_gpu["updated"] = latest_updated
        gpu_info = merged_gpu
    colab_line = colab_status(boards, hub_board=hub_board, colab_state=colab_snap)
    if colab_line.endswith("— · 活跃实例 —") and colab_snap.get("total_cu") is not None:
        colab_line = f"Colab 剩余 {float(colab_snap['total_cu']):.2f} CU · 活跃实例 {colab_snap.get('active_vms', 0)} · 排队 {colab_snap.get('queued', 0)}"

    quick_links = []
    kb_html = "知识库/00-知识库浏览器.html"
    if (vault / kb_html).is_file() or (data.is_dir()):
        quick_links.append({"label": "知识库浏览器 (HTML)", "rel": kb_html})
    for cand, lbl in (("01-研究纲领/00-核心问题.md", "核心研究问题"), ("00-核心问题.md", "核心研究问题")):
        if (vault / cand).is_file():
            quick_links.append({"label": lbl, "rel": cand})
            break
    if nightly:
        quick_links.append({"label": "夜间同步状态", "rel": nightly_stem + ".md"})

    return {
        "md_context": {
            "today": today,
            "sync_md": sync_md,
            "knowledge": knowledge,
            "colab_line": colab_line,
            "gpu_line": gpu_line,
            "rows": rows,
            "actions_md": actions_md,
        },
        "html_snapshot": {
            "title": "科研指挥台",
            "vault_name": _resolve_vault_name(vault),
            "today": str(today),
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "sync": sync_label,
            "sync_link": (nightly_stem + ".md") if nightly else "",
            "knowledge_total": sum(counts.values()),
            "knowledge_breakdown": breakdown,
            "knowledge_browser_rel": kb_html,
            "gpu": gpu_info,
            "colab": colab_snap,
            "actions": actions_html,
            "research_projects": research_items,
            "tool_projects": tool_items,
            "reference_projects": ref_items,
            "rsi_retro": rsi_retro,
            "quick_links": quick_links,
        },
    }


def render(vault, *, today, doctor_json=None):
    ctx = _collect_dashboard(vault, today=today, doctor_json=doctor_json)["md_context"]
    header_parts = [f"更新 {ctx['today']}", f"同步 {ctx['sync_md']}", ctx["knowledge"], ctx["colab_line"]]
    if ctx["gpu_line"]:
        header_parts.append(ctx["gpu_line"])
    return "\n".join([
        "# 今日科研指挥台", "",
        "> " + " · ".join(header_parts), "",
        "| 项目 | 进展 | 最新 PDF | 成果库 |",
        "|---|---|---|---|",
        *ctx["rows"], "", "## 今日待拍板", "",
        *[f"- {action}" for action in (ctx["actions_md"] or ["暂无已记录的待拍板事项。"])],
    ]) + "\n"


def render_html(vault, *, today=None, doctor_json=None):
    snap = _collect_dashboard(vault, today=today or date.today(), doctor_json=doctor_json)["html_snapshot"]
    return _load_vault_html().render_command_center_html(snap)


def write_dashboard(vault, *, today=None, doctor_json=None, out=None, html_only=None):
    actual_today = today or date.today()
    if out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        content = (render_html(vault, today=actual_today, doctor_json=doctor_json)
                   if out.suffix.lower() == ".html"
                   else render(vault, today=actual_today, doctor_json=doctor_json))
        out.write_text(content, encoding="utf-8", newline="\n")
        return out
    if html_only is None:
        html_only = rds_profile.profile_str("dashboard_format", "").lower() == "html"
    collected = _collect_dashboard(vault, today=actual_today, doctor_json=doctor_json)
    html_out = vault / PAGE_HTML
    html_out.parent.mkdir(parents=True, exist_ok=True)
    html_out.write_text(_load_vault_html().render_command_center_html(collected["html_snapshot"]),
                        encoding="utf-8", newline="\n")
    if html_only:
        return html_out
    ctx = collected["md_context"]
    header_parts = [f"更新 {ctx['today']}", f"同步 {ctx['sync_md']}", ctx["knowledge"], ctx["colab_line"]]
    if ctx["gpu_line"]:
        header_parts.append(ctx["gpu_line"])
    md_text = "\n".join([
        "# 今日科研指挥台", "",
        "> " + " · ".join(header_parts), "",
        "| 项目 | 进展 | 最新 PDF | 成果库 |",
        "|---|---|---|---|",
        *ctx["rows"], "", "## 今日待拍板", "",
        *[f"- {action}" for action in (ctx["actions_md"] or ["暂无已记录的待拍板事项。"])],
    ]) + "\n"
    md_out = vault / PAGE
    md_out.write_text(md_text, encoding="utf-8", newline="\n")
    return md_out


def _parse_task_xml(xml_text: str) -> ET.Element | None:
    cleaned = re.sub(r'(<\?xml[^>]*encoding=["\'])UTF-16(["\'][^>]*\?>)', r'\1UTF-8\2', xml_text.lstrip("\ufeff"), count=1, flags=re.I)
    try:
        return ET.fromstring(cleaned)
    except ET.ParseError:
        return None


def _is_verified_oneoff_task(root: ET.Element) -> bool:
    tag_name = lambda el: el.tag.split("}")[-1]
    triggers_el = next((el for el in root.iter() if tag_name(el) == "Triggers"), None)
    if triggers_el is None:
        return True
    triggers = list(triggers_el)
    if not triggers:
        return True
    for trig in triggers:
        if tag_name(trig) != "TimeTrigger":
            return False
        for child in trig.iter():
            if tag_name(child) == "Repetition":
                if any(tag_name(sub) == "Interval" and (sub.text or "").strip() for sub in child):
                    return False
    return True


def cleanup_oneoff_task(task_name, backup_dir, *, runner=subprocess.run):
    if sys.platform != "win32" or not task_name:
        return "skipped"
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", task_name).strip("_") or "task"
    win_kw = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)} if os.name == "nt" else {}
    q = runner(["schtasks", "/Query", "/TN", task_name, "/XML"], capture_output=True, text=True,
               encoding="utf-8", errors="replace", check=False, **win_kw)
    if q.returncode != 0 or not (q.stdout or "").strip():
        return "missing"
    xml_text = q.stdout
    root = _parse_task_xml(xml_text)
    if root is None:
        return "invalid_xml"
    if not _is_verified_oneoff_task(root):
        return "kept_recurring"
    backup_dir.mkdir(parents=True, exist_ok=True)
    xml_path = backup_dir / f"{safe}.xml"
    idx = 1
    while xml_path.exists():
        xml_path = backup_dir / f"{safe}_{idx}.xml"
        idx += 1
    xml_path.write_text(xml_text, encoding="utf-8")
    try:
        saved_text = xml_path.read_text(encoding="utf-8")
    except OSError:
        return "backup_failed"
    if not saved_text.strip() or _parse_task_xml(saved_text) is None:
        return "backup_failed"
    d = runner(["schtasks", "/Delete", "/TN", task_name, "/F"], capture_output=True, text=True,
               encoding="utf-8", errors="replace", check=False, **win_kw)
    return "deleted" if d.returncode == 0 else "delete_failed"


def run_wrapped(vault, name, cmd, *, log_file=None, cleanup_task=None, task_backup_dir=None,
                notify_user=True, today=None, smoke_script=None, repo_root=None, pack=None,
                expect_ckpt=False, expect_json=False, wait_gpu_idle=False, gpu_poll_sec=30.0,
                wait_timeout=0.0, gpu_max_util=15, gpu_max_mem_mib=4096):
    if cleanup_task and vault is None and task_backup_dir is None:
        raise ValueError("--cleanup-task requires --task-backup-dir when no vault is configured")
    actual_today = today or date.today()
    log_path = Path(log_file) if log_file else None
    if log_path is not None:
        log_path.parent.mkdir(parents=True, exist_ok=True)
    record_local_run(vault, name, "running", f"log: {log_path.name}" if log_path else "running",
                     notify_user=False, today=actual_today)
    t0 = time.monotonic()

    def gate_failed(summary, code):
        print(summary, file=sys.stderr)
        if log_path is not None:
            with log_path.open("a", encoding="utf-8") as log:
                log.write(summary + "\n")
        record_local_run(vault, name, "fail", summary, duration_s=time.monotonic() - t0,
                         notify_user=notify_user, today=actual_today)
        return code

    if smoke_script is not None:
        try:
            spec = importlib.util.spec_from_file_location("torch_guard", Path(__file__).with_name("torch_guard.py"))
            guard = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(guard)
            guard.run_isolated_smoke(smoke_script, repo_root=repo_root, pack_paths=pack,
                                     expect_ckpt=expect_ckpt, expect_json=expect_json)
        except Exception as exc:
            return gate_failed(f"smoke failed: {exc}", 2)
    if wait_gpu_idle and not wait_for_gpu_idle(
        max_util=gpu_max_util, max_mem_mib=gpu_max_mem_mib, poll_sec=gpu_poll_sec,
        timeout_sec=wait_timeout, runner=subprocess.run,
    ):
        return gate_failed("wait-gpu-idle timeout", 3)

    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONUNBUFFERED="1")
    rc = 1
    tail = ""
    tmp_log = None
    try:
        if log_path is None:
            fd, tmp_name = tempfile.mkstemp(prefix="rds_wrap_", suffix=".log")
            os.close(fd)
            tmp_log = Path(tmp_name)
            target_log = tmp_log
        else:
            target_log = log_path
        win_kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
        with target_log.open("wb") as lf:
            proc = subprocess.Popen(cmd, stdout=lf, stderr=subprocess.STDOUT, env=env, **win_kw)
            rc = proc.wait()
        try:
            with target_log.open("rb") as rf:
                size = rf.seek(0, os.SEEK_END)
                rf.seek(max(0, size - 4096))
                tail_raw = rf.read().decode("utf-8", errors="replace")
            tail = " ".join(tail_raw.split()[-25:])
        except OSError:
            tail = ""
    finally:
        if tmp_log is not None:
            tmp_log.unlink(missing_ok=True)
        summary = tail if rc == 0 else f"exit {rc}: {tail}".strip()
        out = record_local_run(vault, name, "ok" if rc == 0 else "fail", summary,
                               duration_s=time.monotonic() - t0, notify_user=notify_user, today=actual_today)
        if cleanup_task:
            bdir = (Path(task_backup_dir) if task_backup_dir else (vault / "99-归档" / "计划任务备份")) / str(actual_today)
            cleanup_oneoff_task(cleanup_task, bdir)
    if out is not None:
        print(out)
    return rc


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vault", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--html-only", action="store_true", help="write only 00-科研指挥台.html (skip Markdown dashboard)")
    parser.add_argument("--doctor-json", type=Path)
    parser.add_argument("--today", type=date.fromisoformat, default=date.today())
    parser.add_argument("--notify-run", help="record a local GPU run result and refresh the command center")
    parser.add_argument("--run-source", choices=("local", "colab"), default="local",
                        help="origin of --notify-run; colab refreshes dashboard without overwriting local_gpu_status.json")
    parser.add_argument("--run-status", choices=("ok", "fail", "running"), default="ok")
    parser.add_argument("--run-summary", default="")
    parser.add_argument("--no-toast", action="store_true")
    parser.add_argument("--wrap", help="run a local command, stream logs, record status/duration, notify, and refresh dashboard")
    parser.add_argument("--log-file", type=Path, help="stream wrapped command stdout/stderr directly to this file")
    parser.add_argument("--cleanup-task", help="export XML backup and unregister one-off Windows Scheduled Task on exit")
    parser.add_argument("--task-backup-dir", type=Path, help="root folder for exported Scheduled Task XML backups")
    parser.add_argument("--wait-gpu-idle", action="store_true")
    parser.add_argument("--gpu-poll-sec", type=float, default=30.0)
    parser.add_argument("--wait-timeout", type=float, default=0.0)
    parser.add_argument("--gpu-max-util", type=int, default=15)
    parser.add_argument("--gpu-max-mem-mib", type=int, default=4096)
    parser.add_argument("--smoke-script", type=Path)
    parser.add_argument("--repo-root", type=Path)
    parser.add_argument("--pack", nargs="*")
    parser.add_argument("--expect-ckpt", action="store_true")
    parser.add_argument("--expect-json", action="store_true")
    parser.add_argument("cmd", nargs=argparse.REMAINDER)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    vault = args.vault
    if vault is None and (configured := rds_profile.profile_str("vault", "").strip()):
        vault = Path(configured).expanduser()
    if vault is None and not args.wrap:
        parser.error("--vault is required when no profile vault is configured")
    if args.wrap:
        cmd = args.cmd[1:] if args.cmd and args.cmd[0] == "--" else args.cmd
        if not cmd:
            parser.error("--wrap requires a command after it")
        if args.cleanup_task and vault is None and args.task_backup_dir is None:
            parser.error("--cleanup-task requires --task-backup-dir when no vault is configured")
        return run_wrapped(vault, args.wrap, cmd, log_file=args.log_file,
                           cleanup_task=args.cleanup_task, task_backup_dir=args.task_backup_dir,
                           notify_user=not args.no_toast, today=args.today, smoke_script=args.smoke_script,
                           repo_root=args.repo_root, pack=args.pack, expect_ckpt=args.expect_ckpt,
                           expect_json=args.expect_json, wait_gpu_idle=args.wait_gpu_idle,
                           gpu_poll_sec=args.gpu_poll_sec, wait_timeout=args.wait_timeout,
                           gpu_max_util=args.gpu_max_util, gpu_max_mem_mib=args.gpu_max_mem_mib)
    if args.notify_run:
        out = record_local_run(vault, args.notify_run, args.run_status, args.run_summary,
                               notify_user=not args.no_toast, today=args.today, source=args.run_source)
        print(out)
        return 0
    out = write_dashboard(vault, today=args.today, doctor_json=args.doctor_json,
                          out=args.out, html_only=True if args.html_only else None)
    print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
