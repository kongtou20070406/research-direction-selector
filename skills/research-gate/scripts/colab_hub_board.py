"""Dashboard rendering, notifications, CLI parser, and daemon installer for colab_hub."""

from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import time
from uuid import uuid4

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
if str(HERE.parents[2] / 'scripts') not in sys.path:
    sys.path.insert(0, str(HERE.parents[2] / 'scripts'))
import rds_profile  # noqa: E402
from colab_hub_planning import (  # noqa: E402
    DEFAULT_IDLE_LEASE_SEC, LOCAL_IDLE_MAX_MEM_MIB, LOCAL_IDLE_MAX_UTIL, STRATEGIES, _vm_count,
)

_WIN_KW = {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {}

BOARD = "00-Colab任务调度台.md"

RETIRING_LEASE = -1.0  # idle_since sentinel while a failed session is awaiting stop

def _write_atomic(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    staged = path.with_suffix(f".{uuid4().hex}.tmp")
    try:
        staged.write_text(content, encoding="utf-8")
        staged.replace(path)
    finally:
        staged.unlink(missing_ok=True)

def _notify_completion(job, status, rc, note=""):
    """Best-effort non-blocking Windows Toast notification (opt-in via RDS_TOAST_NOTIFY=1)."""
    if os.name != "nt" or os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("RDS_TOAST_NOTIFY", "").strip() != "1":
        return False
    zh = {"done": "完成", "salvaged": "已抢救", "failed": "失败"}.get(status, status)
    title = f"GPU 任务{zh}：{job.get('project') or ''}/{job.get('name') or job.get('id')}"
    gpu = job.get("allocated_gpu") or job.get("gpus") or ""
    body = f"[{gpu}] exit={rc}" + (f" · {note}" if note else "")
    esc = lambda s: str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("'", "''")
    ps = (
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null;"
        "$x = New-Object Windows.Data.Xml.Dom.XmlDocument;"
        f"$x.LoadXml('<toast><visual><binding template=\"ToastGeneric\"><text>{esc(title)}</text><text>{esc(body)}</text></binding></visual></toast>');"
        "$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe';"
        "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show([Windows.UI.Notifications.ToastNotification]::new($x))"
    )
    try:
        subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return True
    except OSError:
        return False

def _total_vms(pool, running):
    accounts = {a["name"]: a for a in pool.get("accounts") or []}
    known = sum(_vm_count(a, running) for a in accounts.values())
    other = sum(count for account, count in running.items() if account not in accounts)
    return max(int((pool.get("total") or {}).get("assignments") or 0), known + other)

def _unmanaged_vms(pool, jobs, leases):
    managed = {j["session"] for j in jobs if j["status"] == "running" and j.get("session")}
    managed.update(row["session"] for row in leases if row.get("session"))
    out = []
    for s in pool.get("sessions") or []:
        if not isinstance(s, dict):
            continue
        name = str(s.get("name") or s.get("session") or "").strip()
        if not name or name in managed:
            continue
        hw = str(s.get("hardware") or s.get("gpu") or "").strip().upper()
        out.append({
            "session": name,
            "account": str(s.get("account") or "").strip(),
            "gpu": hw,
            "created_at": str(s.get("created_at") or "").strip(),
            "endpoint": str(s.get("endpoint") or "").strip(),
        })
    return out

def render_board(vault, state, running, *, now_fn=None, probe_local_fn=None, render_dashboard=True):
    pool = state["pool"]
    accounts = pool.get("accounts") or []
    cap = int((pool.get("limits") or {}).get("max_per_account") or 5)
    balances = [float(a["balance"]) for a in accounts if a.get("balance") is not None]
    total_cu = round(sum(balances), 2) if balances else None
    quota = f"`{total_cu:.2f} CU`" if total_cu is not None else "—"
    now_str = now_fn() if now_fn else datetime.now().isoformat(sep=' ', timespec='seconds')
    now = time.time()

    acc_rows, lease_rows, job_rows = [], [], []
    lines = ["# Colab 任务调度台", "",
             f"> 更新 {now_str} · 策略 主号优先自动溢出 · 剩余 {quota} · 活跃实例 `{state['active']}` · 排队 `{state['queued']}`",
             "", "| 账号 | 角色 | 在跑实例 | 剩余额度 | 消耗速率 | 预计可用 |", "|---|---|---:|---:|---:|---:|"]
    for a in accounts:
        balance = a.get("balance")
        rate = a.get("hourly_rate", a.get("rate", a.get("cu_per_hour", a.get("consumption_rate", a.get("burn_rate")))))
        credit = f"{float(balance):.2f} CU" if balance is not None else "—"
        burn = f"{float(rate):.2f}/hr" if rate is not None else "—"
        hours = "—" if balance is None or rate is None else "∞" if not float(rate) else f"{float(balance) / float(rate):.1f}h"
        vms = _vm_count(a, running)
        lines.append(f"| {a['name']} | {'★主号' if a.get('primary') else '备号'} | {vms}/{cap} | {credit} | {burn} | {hours} |")
        acc_rows.append({
            "name": a["name"], "primary": bool(a.get("primary")), "vms": vms,
            "balance": float(balance) if balance is not None else None,
            "rate": float(rate) if rate is not None else None, "hours": hours,
        })
    if state["leases"]:
        lines.extend(("", "## GPU 保留实例", ""))
        for lease in state["leases"]:
            n = lease["active_jobs"]
            minutes = int(max(0, now - (lease["idle_since"] if lease["idle_since"] is not None else now)) / 60)
            if lease["idle_since"] == RETIRING_LEASE:
                label = "等待释放"
            elif n == 0:
                label = f"warm (空闲保活 {minutes}m)"
            else:
                label = f"packed ({n} 任务合租)" if n > 1 else "running (1 任务)"
            lines.append(f"- `{lease['session']}` · {lease['account']} · {lease['gpu']} · {label}")
            lease_rows.append({
                "session": lease["session"], "account": lease["account"], "gpu": lease["gpu"],
                "label": label, "active_jobs": n,
            })
    for title, ongoing, limit in (("正在运行 / 排队抢卡", True, 20), ("近期结束", False, 10)):
        rows = [j for j in state["jobs"] if (j["status"] in {"running", "queued"}) == ongoing]
        lines.extend(("", f"## {title}", ""))
        for j in rows[:limit]:
            label = " ".join(f"{j['project']} / {j['name']}".split())
            lines.append(f"- `{j['id']}` {label} · {j['status']} · {j['allocated_gpu'] or j['gpus']} · {j['account'] or '—'}")
            job_rows.append({
                "id": j["id"], "project": j["project"], "name": j["name"], "status": j["status"],
                "gpu": j["allocated_gpu"] or j["gpus"], "account": j["account"] or "—",
                "note": j.get("last_note") or "",
            })
        if len(rows) > limit:
            lines.append(f"- 另有 {len(rows) - limit} 项")
        if not rows:
            lines.append("- 暂无")

    vault_path = Path(vault)
    local_live = probe_local_fn() if probe_local_fn else None
    local_running = [j for j in state["jobs"] if j["status"] == "running" and j.get("allocated_gpu") == "LOCAL"]
    local_queued = [j for j in state["jobs"] if j["status"] == "queued" and "LOCAL" in str(j.get("gpus", "")).split(",")]
    local_gpu_state = None
    if local_live is not None:
        util = float(local_live.get("gpu_util", 0.0))
        used = float(local_live.get("mem_used_mib", 0.0))
        lstatus = "running" if local_running else ("busy" if (util > LOCAL_IDLE_MAX_UTIL or used > LOCAL_IDLE_MAX_MEM_MIB) else "idle")
        local_gpu_state = {
            "name": local_live.get("name", "Local GPU"),
            "status": lstatus,
            "util_pct": util,
            "mem_used_mib": used,
            "mem_total_mib": float(local_live.get("mem_total_mib", 0.0)),
            "temp_c": float(local_live.get("temp_c", 0.0)),
            "active_job": f"{local_running[0]['project']}/{local_running[0]['name']}" if local_running else "",
            "queued": len(local_queued),
            "telemetry_ok": True,
        }
    elif local_running or local_queued:
        local_gpu_state = {
            "name": "Local GPU",
            "status": "running" if local_running else "unknown",
            "util_pct": None,
            "mem_used_mib": None,
            "mem_total_mib": None,
            "temp_c": None,
            "active_job": f"{local_running[0]['project']}/{local_running[0]['name']}" if local_running else "",
            "queued": len(local_queued),
            "telemetry_ok": False,
        }
    total_jobs = len(state["jobs"])
    state_json = {
        "updated": now_str, "total_cu": total_cu, "active_vms": state["active"], "queued": state["queued"],
        "running_total": int(state.get("running", sum(1 for j in state["jobs"] if j["status"] == "running"))),
        "queued_total": int(state.get("queued", sum(1 for j in state["jobs"] if j["status"] == "queued"))),
        "jobs_total": total_jobs,
        "jobs_truncated": len(job_rows) < total_jobs,
        "cap": cap, "local_gpu": local_gpu_state, "accounts": acc_rows, "leases": lease_rows,
        "cooldowns": state.get("cooldowns") or [], "unmanaged_vms": state.get("unmanaged_vms") or [],
        "orphans": state.get("orphans") or [], "jobs": job_rows,
    }
    html_mode = (rds_profile.profile_str("dashboard_format", "").lower() == "html"
                 or ((vault_path / "00-科研指挥台.html").is_file() and not (vault_path / BOARD).is_file()))
    data_dir = vault_path / "知识库" / "_数据"
    if html_mode or data_dir.is_dir():
        _write_atomic(data_dir / "colab_hub_state.json",
                      json.dumps(state_json, ensure_ascii=False, indent=2) + "\n")
    if html_mode:
        if render_dashboard:
            try:
                import importlib.util
                spec = importlib.util.spec_from_file_location("cc_refresh", HERE / "command_center.py")
                cc = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(cc)
                cc.write_dashboard(vault_path, html_only=True)
            except Exception:
                pass
    else:
        _write_atomic(vault_path / BOARD, "\n".join(lines) + "\n")

def _install_daemon(args, hub_dir, vault, *, script_path=None):
    py = sys.executable.replace("python.exe", "pythonw.exe") if os.name == "nt" else sys.executable
    if os.name == "nt" and not Path(py).is_file():
        py = sys.executable
    inner = [py, "-E", "-s", "-X", "utf8", "-B", str(script_path or (HERE / 'colab_hub.py')),
             "--hub-dir", str(hub_dir)]
    if vault:
        inner.extend(["--vault", str(vault)])
    inner.extend(["daemon", "--tick-sec", str(args.tick_sec), "--idle-exit", "0"])
    if os.name == "nt":
        tr = subprocess.list2cmdline(inner)
        cmd = ["schtasks", "/Create", "/F", "/SC", "ONLOGON", "/TN", args.task_name, "/TR", tr]
    else:
        cmd = ["crontab", "-", "# " + shlex.join(inner)]
    if args.dry_run:
        print(json.dumps({"task_name": args.task_name, "command": cmd, "daemon_argv": inner}, ensure_ascii=False, indent=2))
        return 0
    if os.name != "nt":
        print("Use systemd/cron to run: " + shlex.join(inner))
        return 0
    res = subprocess.run(cmd, capture_output=True, text=True, encoding="mbcs", errors="replace", check=False, **_WIN_KW)
    if res.returncode != 0:
        raise RuntimeError((res.stderr or res.stdout).strip() or f"schtasks exited {res.returncode}")
    print(f"INSTALLED {args.task_name}: {tr}")
    return 0

def _parser():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    names = ("submit", "attach", "warm", "estimate", "install-daemon", "status", "tick", "daemon", "logs", "cancel", "release", "_run-job")
    sub = {name: commands.add_parser(name) for name in names}
    for p in (parser, *sub.values()):
        p.add_argument("--hub-dir", type=Path, default=argparse.SUPPRESS)
        p.add_argument("--vault", type=Path, default=argparse.SUPPRESS)
    submit = sub["submit"]
    for flag in ("--script", "--out-dir"):
        submit.add_argument(flag, type=Path, required=True)
    submit.add_argument("--repo-root", type=Path, default=Path.cwd())
    for flag in ("--project", "--name", "--pack", "--extra-pack", "--data-files", "--pip", "--setup-cmd", "--script-args", "--after"):
        submit.add_argument(flag, default="")
    submit.add_argument("--then-eval", type=Path, default=None,
                        help="follow-up eval script auto-chained via --after onto the same warm GPU lease")
    submit.add_argument("--then-eval-args", default="", help="CLI args passed to --then-eval script")
    submit.add_argument("--then-eval-name", default="", help="optional job name for chained --then-eval job")
    submit.add_argument("--then-eval-out-dir", type=Path, default=None,
                        help="optional output dir for chained --then-eval job (defaults to <out-dir>/eval)")
    submit.add_argument("--gpus", default="L4,T4")
    for flag, default in (("--vram-gb", 6.0), ("--compute-pct", 30.0), ("--bw-pct", 30.0), ("--max-slowdown", 1.20)):
        submit.add_argument(flag, type=float, default=default)
    submit.add_argument("--exclusive", action="store_true")
    submit.add_argument("--high-mem", action="store_true", help="request high-RAM Colab shape when supported")
    submit.add_argument("--share-local", action="store_true",
                        help="opt-in to share local GPU with another --share-local job when VRAM/temp headroom allows")
    submit.add_argument("--pack-high-gpu", action=argparse.BooleanOptionalAction, default=True)
    submit.add_argument("--keep-gpu", action=argparse.BooleanOptionalAction, default=None)
    submit.add_argument("--idle-lease-sec", type=int, default=DEFAULT_IDLE_LEASE_SEC)
    submit.add_argument("--model-spec", default="")
    submit.add_argument("--input-shape", default="")
    submit.add_argument("--dtype", default="bf16")
    submit.add_argument("--strategy", choices=STRATEGIES, default=STRATEGIES[0])
    submit.add_argument("--stage", choices=("explore", "stage1", "stage2"), default="explore")
    submit.add_argument("--table-plan", type=Path, default=None)
    submit.add_argument("--smoke", action=argparse.BooleanOptionalAction, default=True)
    submit.add_argument("--smoke-args", default="--smoke")
    submit.add_argument("--max-pack-mb", type=float, default=50.0,
                        help="fail fast before GPU allocation if packed upload exceeds this size in MB (0 disables)")
    submit.add_argument("--force", action="store_true",
                        help="bypass repeat-crash circuit breaker when resubmitting identical script/args")
    for flag in ("--expect-ckpt", "--expect-json", "--no-dispatch", "--no-daemon"):
        submit.add_argument(flag, action="store_true")
    for name in ("submit", "attach", "warm", "estimate", "status", "tick"):
        sub[name].add_argument("--json", action="store_true")
    est = sub["estimate"]
    est.add_argument("--gpu", default="A100")
    est.add_argument("--hours", type=float, required=True)
    est.add_argument("--jobs", type=int, default=1)
    inst = sub["install-daemon"]
    inst.add_argument("--task-name", default="RDS_ColabHub_Daemon")
    inst.add_argument("--tick-sec", type=float, default=30.0)
    inst.add_argument("--dry-run", action="store_true")
    warm = sub["warm"]
    warm.add_argument("--gpus", default="H100,A100,G4")
    warm.add_argument("--account", default="")
    warm.add_argument("--session", default="")
    warm.add_argument("--strategy", choices=STRATEGIES, default=STRATEGIES[0])
    warm.add_argument("--idle-lease-sec", type=int, default=DEFAULT_IDLE_LEASE_SEC)
    warm.add_argument("--high-mem", action="store_true")
    warm.add_argument("--no-daemon", action="store_true")
    att = sub["attach"]
    att.add_argument("--session", required=True)
    att.add_argument("--account", required=True)
    att.add_argument("--gpu", default="T4")
    att.add_argument("--out-dir", type=Path, required=True)
    att.add_argument("--remote-dir", default="")
    att.add_argument("--project", default="")
    att.add_argument("--name", default="")
    att.add_argument("--timeout", type=int, default=14400)
    att.add_argument("--keep-gpu", action="store_true")
    att.add_argument("--idle-lease-sec", type=int, default=DEFAULT_IDLE_LEASE_SEC)
    att.add_argument("--no-spawn", action="store_true")
    sub["_run-job"].add_argument("--reattach", action="store_true")
    for name, flags in (
        ("submit", {"--priority": 0, "--timeout": 14400, "--max-wait-sec": 28800}),
        ("status", {"--limit": 15}), ("logs", {"--tail": 80}),
        ("daemon", {"--tick-sec": 30.0, "--idle-exit": 600.0}),
    ):
        for flag, default in flags.items():
            sub[name].add_argument(flag, type=type(default), default=default)
    sub["status"].add_argument("--project")
    sub["status"].add_argument("--refresh-usage", action="store_true")
    sub["status"].add_argument("--no-render-dashboard", action="store_true",
                               help="refresh colab_hub_state.json without rebuilding the full HTML dashboard")
    sub["tick"].add_argument("--no-spawn", action="store_true")
    release = sub["release"].add_mutually_exclusive_group(required=True)
    release.add_argument("session", nargs="?")
    release.add_argument("--all", action="store_true")
    sub["release"].add_argument("--force", action="store_true")
    for name in ("logs", "cancel", "_run-job"):
        sub[name].add_argument("job_id")
    return parser
