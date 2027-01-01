"""Colab Hub CLI, submit/warm handlers, Obsidian board renderer, and Windows hidden daemon spawner."""

from __future__ import annotations

import argparse
import base64
from collections import deque
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shlex
import subprocess
import sys
import time
from types import SimpleNamespace
from uuid import uuid4

sys.dont_write_bytecode = True

REPO_ROOT = Path(__file__).resolve().parents[3]
OPS_DIR = Path(__file__).resolve().parents[1]
GATE_SCRIPTS = REPO_ROOT / "skills" / "research-gate" / "scripts"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from rds.compute import hardware as _hw  # noqa: E402
from rds.compute import proofline as _pl  # noqa: E402
from rds.kernel import profile as rds_profile  # noqa: E402
from . import jobs as _jobs  # noqa: E402
from . import plan as _plan  # noqa: E402
from . import state as _state  # noqa: E402

_WIN_KW = _hw.WIN_NO_WINDOW
BOARD = "00-Colab任务调度台.md"
_total_vms = _plan._total_vms
_unmanaged_vms = _plan._unmanaged_vms


def _spawn_log_name(args) -> str:
    if not args:
        return "hub.log"
    return f"{args[1]}.log" if (args[0] == "_run-job" and len(args) >= 2) else f"{args[0]}.log"


def _is_windows() -> bool:
    return os.name == "nt"


def _hidden_python() -> str:
    if _is_windows() and (pyw := Path(sys.executable).with_name("pythonw.exe")).is_file():
        return str(pyw)
    return sys.executable


def _redirect_log_file(hub_dir: Path, args) -> None:
    """Ensure pythonw.exe / WMI-launched hub workers always have valid UTF-8 line-buffered log streams."""
    raw = str(getattr(args, "log_file", "") or "").strip()
    if not raw and (sys.stdout is not None and sys.stderr is not None):
        return
    log_path = Path(raw) if raw else (hub_dir / "logs" / f"{getattr(args, 'command', 'hub')}.log")
    log_path.parent.mkdir(parents=True, exist_ok=True)
    stream = log_path.open("a", encoding="utf-8", errors="replace", buffering=1)
    sys.stdout = sys.stderr = stream


def wake_daemon(hub_dir: Path) -> None:
    try:
        (Path(hub_dir) / "wake").write_text(str(time.time()), encoding="utf-8")
    except OSError:
        pass


def sleep_or_wake(hub_dir: Path, tick_sec: float) -> bool:
    """Sleep up to tick_sec, waking within <=0.5s if a submit/warm touched hub_dir/wake."""
    wake = Path(hub_dir) / "wake"
    deadline = time.monotonic() + max(0.0, float(tick_sec))
    while True:
        if wake.is_file():
            try:
                wake.unlink(missing_ok=True)
            except OSError:
                pass
            return True
        rem = deadline - time.monotonic()
        if rem <= 0:
            return False
        time.sleep(min(0.5, rem))


def _spawn_via_wmi_hidden(argv: list[str]) -> int | None:
    """Launch a completely hidden Windows process outside any parent JobObject via WMI Win32_Process.Create."""
    cmd_line = subprocess.list2cmdline(argv)
    ps_script = (
        "$ProgressPreference = 'SilentlyContinue'\n"
        "$si = New-CimInstance -ClassName Win32_ProcessStartup -Property @{ShowWindow=[uint16]0} -ClientOnly\n"
        "$cmd = '" + cmd_line.replace("'", "''") + "'\n"
        "$res = Invoke-CimMethod -ClassName Win32_Process -MethodName Create "
        "-Arguments @{CommandLine=$cmd; ProcessStartupInformation=$si}\n"
        "Write-Output ($res | Select-Object ReturnValue, ProcessId | ConvertTo-Json -Compress)\n"
    )
    enc = base64.b64encode(ps_script.encode("utf-16le")).decode("ascii")
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-EncodedCommand", enc],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=15, check=False, **_WIN_KW,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if res.returncode != 0:
        return None
    for line in reversed((res.stdout or "").splitlines()):
        if not (s := line.strip()).startswith("{"):
            continue
        try:
            data = json.loads(s)
        except ValueError:
            continue
        if int(data.get("ReturnValue", -1)) == 0 and int(data.get("ProcessId", 0)) > 0:
            return int(data["ProcessId"])
    return None


def _trigger_scheduled_daemon(
    hub_dir: Path, *, task_name: str = "RDS_ColabHub_Daemon", daemon_alive_fn=None
) -> int | None:
    """Wake an existing independent Task Scheduler daemon on Windows (outside any caller JobObject)."""
    if os.name != "nt" or "PYTEST_CURRENT_TEST" in os.environ:
        return None
    if Path(hub_dir).expanduser().resolve() != rds_profile.resolve_colab_hub_dir():
        return None
    try:
        res = subprocess.run(
            ["schtasks", "/Run", "/TN", task_name],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="mbcs", errors="replace",
            timeout=10, check=False, **_WIN_KW,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if res.returncode != 0:
        return None
    pid_file = Path(hub_dir) / "daemon.pid"
    for _ in range(25):
        if daemon_alive_fn is None or daemon_alive_fn(pid_file):
            try:
                if (pid := int(pid_file.read_text(encoding="utf-8").strip())) > 0:
                    return pid
            except (OSError, ValueError):
                pass
        time.sleep(0.1)
    return None


def _spawn_detached(hub_dir, vault, args, *, script_path: Path | None = None, daemon_alive_fn=None):
    """Spawn a detached, hidden hub daemon or worker that survives Windows JobObject teardown."""
    hub_path = Path(hub_dir)
    log = hub_path / "logs" / _spawn_log_name(args)
    log.parent.mkdir(parents=True, exist_ok=True)
    is_win = _is_windows()
    py = _hidden_python() if is_win else sys.executable
    target_script = Path(script_path).resolve() if script_path is not None else (OPS_DIR / "colab_hub.py")
    cmd = [py, "-E", "-s", "-X", "utf8", "-B", str(target_script), "--hub-dir", str(hub_path), "--log-file", str(log)]
    if vault:
        cmd.extend(["--vault", str(vault)])
    full_cmd = [*cmd, *args]
    if is_win:
        base_flags = (
            getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        )
        breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000)
        try:
            with log.open("ab") as stream:
                return subprocess.Popen(full_cmd, stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.STDOUT, creationflags=base_flags | breakaway, close_fds=True)
        except OSError:
            if args and args[0] == "daemon" and (sched_pid := _trigger_scheduled_daemon(hub_path, daemon_alive_fn=daemon_alive_fn)) is not None:
                return SimpleNamespace(pid=sched_pid)
            if (wmi_pid := _spawn_via_wmi_hidden(full_cmd)) is not None:
                return SimpleNamespace(pid=wmi_pid)
            print("[colab_hub] WARNING: JobObject breakaway and WMI escape unavailable; falling back to local spawn", file=sys.stderr)
            with log.open("ab") as stream:
                return subprocess.Popen(full_cmd, stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.STDOUT, creationflags=base_flags, close_fds=True)
    with log.open("ab") as stream:
        return subprocess.Popen(full_cmd, stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.STDOUT, start_new_session=True)


def _daemon_watch_mtimes(hub_script: Path | None = None) -> dict[str, int]:
    colab_dir, hub_pkg = Path(__file__).resolve().parent, OPS_DIR / "hub"
    files = (
        Path(hub_script).resolve() if hub_script is not None else (OPS_DIR / "colab_hub.py"),
        colab_dir / "state.py", colab_dir / "jobs.py", colab_dir / "plan.py", colab_dir / "runtime.py", colab_dir / "cli.py",
        hub_pkg / "collector.py", hub_pkg / "markdown.py", hub_pkg / "format.py",
        OPS_DIR / "colab_runtime.py", OPS_DIR / "research_hub.py",
    )
    snap: dict[str, int] = {}
    for p in files:
        try:
            snap[str(p)] = p.stat().st_mtime_ns
        except OSError:
            snap[str(p)] = 0
    return snap


def _attach_impl(args, hub_dir, vault, *, valid_gpus, spawn_fn, now_fn):
    if args.gpu not in valid_gpus:
        raise ValueError(f"invalid Colab GPU tier: {args.gpu}")
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", args.session):
        raise ValueError(f"invalid session name: {args.session}")
    rdir = args.remote_dir or f"/content/{args.session}"
    job_id = f"job_{datetime.now():%Y%m%d_%H%M%S}_{uuid4().hex[:6]}"
    keep_session = 1 if args.keep_gpu else 0
    with _state._db(hub_dir) as db:
        with db:
            db.execute(
                """INSERT INTO jobs (id, name, project, repo_root, script, pack, data_files, pip_packages,
                   script_args, out_dir, gpus, strategy, priority, timeout_sec, max_wait_sec, status,
                   session, account, allocated_gpu, attempts, last_note, created_at, started_at,
                   keep_session, idle_lease_sec, exclusive, workload_json, remote_dir)
                   VALUES (?, ?, ?, ?, '', '', '', '', '', ?, ?, 'primary-first', 0, ?, 0, 'running',
                           ?, ?, ?, 1, 'attached existing session', ?, ?, ?, ?, 0, '{}', ?)""",
                (
                    job_id, args.name or args.session, args.project or "external", str(Path.cwd()),
                    str(args.out_dir.expanduser().resolve()), args.gpu, args.timeout, args.session, args.account,
                    args.gpu, now_fn(), now_fn(), keep_session, args.idle_lease_sec, rdir,
                ),
            )
            if keep_session:
                db.execute(
                    "INSERT INTO leases (session, account, gpu, idle_lease_sec, created_at, last_heartbeat) "
                    "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(session) DO UPDATE SET idle_since=NULL, "
                    "last_heartbeat=excluded.last_heartbeat",
                    (args.session, args.account, args.gpu, args.idle_lease_sec, now_fn(), time.time()),
                )
            if not args.no_spawn:
                pid = spawn_fn(hub_dir, vault, "_run-job", job_id, "--reattach").pid
                db.execute("UPDATE jobs SET runner_pid=? WHERE id=?", (pid, job_id))
        job = dict(db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())
    print(json.dumps(job, ensure_ascii=False) if args.json else f"ATTACHED {job_id} session={args.session} account={args.account} gpu={args.gpu}")
    return 0


def _colab_proxy_tag() -> str:
    return ""


def print_status(state: dict, *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(state, ensure_ascii=False))
        return
    print(f"Colab active={state['active']} running={state['running']} queued={state['queued']}")
    if state.get("colab_proxy"):
        print(f"Proxy {state['colab_proxy']}")
    for a in state["pool"].get("accounts") or []:
        print(f"{a['name']}  {a.get('balance')} CU")
    for vm in state.get("unmanaged_vms") or []:
        ep = f"  endpoint={vm['endpoint']}" if vm.get("endpoint") else ""
        print(f"unmanaged  {vm['session']}  account={vm['account']}  gpu={vm['gpu']}{ep}")
    for orp in state.get("orphans") or []:
        print(f"orphan  {orp.get('endpoint', '?')}  account={orp.get('account', '?')}  gpu={str(orp.get('hardware', '')).upper()}  (reap via colab-pool reap)")
    for job in state["jobs"]:
        print(f"{job['id']}  {job['project']}/{job['name']}  {job['status']}  {job['last_note']}")


def _notify_completion(job, status, rc, note=""):
    """Best-effort non-blocking Windows Toast notification (opt-in via RDS_TOAST_NOTIFY=1)."""
    zh = {"done": "完成", "salvaged": "已抢救", "failed": "失败"}.get(status, status)
    title = f"GPU 任务{zh}：{job.get('project') or ''}/{job.get('name') or job.get('id')}"
    body = f"[{job.get('allocated_gpu') or job.get('gpus') or ''}] exit={rc}" + (f" · {note}" if note else "")
    return _hw.notify_windows(title, body, blocking=False, skip_in_pytest=True)


def render_board(vault, state, running, *, now_fn=None, probe_local_fn=None, render_dashboard=True):
    pool, now = state["pool"], time.time()
    accounts = pool.get("accounts") or []
    cap = int((pool.get("limits") or {}).get("max_per_account") or 5)
    balances = [float(a["balance"]) for a in accounts if a.get("balance") is not None]
    total_cu = round(sum(balances), 2) if balances else None
    quota = f"`{total_cu:.2f} CU`" if total_cu is not None else "—"
    now_str = now_fn() if now_fn else _state._now()

    acc_rows, lease_rows, job_rows = [], [], []
    lines = [
        "# Colab 任务调度台", "",
        f"> 更新 {now_str} · 策略 主号优先自动溢出 · 剩余 {quota} · 活跃实例 `{state['active']}` · 排队 `{state['queued']}`",
        "", "| 账号 | 角色 | 在跑实例 | 剩余额度 | 消耗速率 | 预计可用 |", "|---|---|---:|---:|---:|---:|",
    ]
    for a in accounts:
        balance = a.get("balance")
        rate = a.get("hourly_rate", a.get("rate", a.get("cu_per_hour", a.get("consumption_rate", a.get("burn_rate")))))
        credit = f"{float(balance):.2f} CU" if balance is not None else "—"
        burn = f"{float(rate):.2f}/hr" if rate is not None else "—"
        hours = "—" if balance is None or rate is None else ("∞" if not float(rate) else f"{float(balance) / float(rate):.1f}h")
        vms = _plan._vm_count(a, running)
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
            label = "等待释放" if lease["idle_since"] == _state.RETIRING_LEASE else (
                f"warm (空闲保活 {minutes}m)" if n == 0 else (f"packed ({n} 任务合租)" if n > 1 else "running (1 任务)")
            )
            lines.append(f"- `{lease['session']}` · {lease['account']} · {lease['gpu']} · {label}")
            lease_rows.append({"session": lease["session"], "account": lease["account"], "gpu": lease["gpu"], "label": label, "active_jobs": n})
    for title, ongoing, limit in (("正在运行 / 排队抢卡", True, 20), ("近期结束", False, 10)):
        rows = [j for j in state["jobs"] if (j["status"] in {"running", "queued"}) == ongoing]
        lines.extend(("", f"## {title}", ""))
        for j in rows[:limit]:
            j_label = " ".join(f"{j['project']} / {j['name']}".split())
            lines.append(f"- `{j['id']}` {j_label} · {j['status']} · {j['allocated_gpu'] or j['gpus']} · {j['account'] or '—'}")
            job_rows.append({
                "id": j["id"], "project": j["project"], "name": j["name"], "status": j["status"],
                "gpu": j["allocated_gpu"] or j["gpus"], "account": j["account"] or "—", "note": j.get("last_note") or "",
            })
        if len(rows) > limit:
            lines.append(f"- 另有 {len(rows) - limit} 项")
        if not rows:
            lines.append("- 暂无")

    vault_path = Path(vault)
    probe_fn = probe_local_fn if probe_local_fn is not None else _state.probe_local_gpu
    local_live = probe_fn() if probe_fn else None
    local_running = [j for j in state["jobs"] if j["status"] == "running" and j.get("allocated_gpu") == "LOCAL"]
    local_queued = [j for j in state["jobs"] if j["status"] == "queued" and "LOCAL" in str(j.get("gpus", "")).split(",")]
    local_gpu_state = None
    if local_live is not None:
        util, used = float(local_live.get("gpu_util", 0.0)), float(local_live.get("mem_used_mib", 0.0))
        idle_cap = _plan.effective_local_idle_mem_mib(local_live, _plan.LOCAL_IDLE_MAX_MEM_MIB)
        lstatus = "running" if local_running else ("busy" if (util > _plan.LOCAL_IDLE_MAX_UTIL or used > idle_cap) else "idle")
        local_gpu_state = {
            "name": local_live.get("name", "Local GPU"), "status": lstatus, "util_pct": util, "mem_used_mib": used,
            "mem_total_mib": float(local_live.get("mem_total_mib", 0.0)), "temp_c": float(local_live.get("temp_c", 0.0)),
            "active_job": f"{local_running[0]['project']}/{local_running[0]['name']}" if local_running else "",
            "queued": len(local_queued), "telemetry_ok": True,
        }
    elif local_running or local_queued:
        local_gpu_state = {
            "name": "Local GPU", "status": "running" if local_running else "unknown",
            "util_pct": None, "mem_used_mib": None, "mem_total_mib": None, "temp_c": None,
            "active_job": f"{local_running[0]['project']}/{local_running[0]['name']}" if local_running else "",
            "queued": len(local_queued), "telemetry_ok": False,
        }
    total_jobs = len(state["jobs"])
    state_json = {
        "updated": now_str, "total_cu": total_cu, "active_vms": state["active"], "queued": state["queued"],
        "running_total": int(state.get("running", sum(1 for j in state["jobs"] if j["status"] == "running"))),
        "queued_total": int(state.get("queued", sum(1 for j in state["jobs"] if j["status"] == "queued"))),
        "jobs_total": total_jobs, "jobs_truncated": len(job_rows) < total_jobs, "cap": cap,
        "local_gpu": local_gpu_state, "accounts": acc_rows, "leases": lease_rows,
        "cooldowns": state.get("cooldowns") or [], "unmanaged_vms": state.get("unmanaged_vms") or [],
        "orphans": state.get("orphans") or [], "jobs": job_rows,
    }
    html_mode = rds_profile.profile_str("dashboard_format", "").lower() == "html" or (
        (vault_path / "00-科研指挥台.html").is_file() and not (vault_path / BOARD).is_file()
    )
    data_dir = vault_path / "知识库" / "_数据"
    if html_mode or data_dir.is_dir():
        _state._write_atomic(data_dir / "colab_hub_state.json", json.dumps(state_json, ensure_ascii=False, indent=2) + "\n")
    if html_mode:
        if render_dashboard:
            try:
                from extras.ops.hub import collector as _hub_col  # noqa: PLC0415

                _hub_col.write_dashboard(vault_path, html_only=True)
            except (OSError, ValueError, RuntimeError, ImportError) as exc:
                print(f"[colab_hub] hub refresh skipped: {exc}", file=sys.stderr)
    else:
        _state._write_atomic(vault_path / BOARD, "\n".join(lines) + "\n")


def _install_daemon(args, hub_dir, vault, *, script_path=None):
    py = _hidden_python() if os.name == "nt" else sys.executable
    inner = [
        py, "-E", "-s", "-X", "utf8", "-B", str(script_path or (OPS_DIR / "colab_hub.py")),
        "--hub-dir", str(hub_dir), "--log-file", str(Path(hub_dir) / "logs" / "daemon.log"),
    ]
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
    ps_tune = (
        "$s = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries "
        "-ExecutionTimeLimit ([TimeSpan]::Zero) -Hidden; "
        f"Set-ScheduledTask -TaskName '{args.task_name.replace(chr(39), chr(39)*2)}' -Settings $s | Out-Null"
    )
    subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", ps_tune],
        stdin=subprocess.DEVNULL, capture_output=True, timeout=15, check=False, **_WIN_KW,
    )
    print(f"INSTALLED {args.task_name}: {tr}")
    return 0


def _resolve_repo_script(raw_script: Path, repo: Path, flag_name: str) -> tuple[str, Path]:
    if ".." in raw_script.parts:
        raise ValueError(f"{flag_name} must be relative to --repo-root")
    if raw_script.is_absolute() or raw_script.anchor:
        resolved = raw_script.expanduser().resolve()
        if not resolved.is_relative_to(repo):
            raise ValueError(f"{flag_name} must be relative to --repo-root")
        rel = resolved.relative_to(repo).as_posix()
    else:
        rel = raw_script.as_posix()
    return rel, (repo / rel).resolve()


def _check_stage2_table_plan(plan_path: Path | None, *, repo: Path) -> dict:
    try:
        from rds.solve import symbolic as _sym  # noqa: PLC0415

        if hasattr(_sym, "check_stage2_table_plan"):
            return _sym.check_stage2_table_plan(plan_path, stage="stage2", repo_root=repo)
    except Exception:
        pass
    checker = runpy.run_path(str(GATE_SCRIPTS / "data_shortcut_probe.py"))["check_stage2_table_plan"]
    return checker(plan_path, stage="stage2", repo_root=repo)


def _submit(args, hub_dir, vault):
    repo = args.repo_root.expanduser().resolve()
    script, script_path = _resolve_repo_script(args.script, repo, "--script")
    if not script_path.is_file():
        print(f"script not found: {script_path}", file=sys.stderr)
        return 2
    eval_script, eval_sha256 = "", ""
    if getattr(args, "then_eval", None) is not None:
        eval_script, eval_path = _resolve_repo_script(args.then_eval, repo, "--then-eval")
        if not eval_path.is_file():
            print(f"--then-eval script not found: {eval_path}", file=sys.stderr)
            return 2
        eval_sha256 = hashlib.sha256(eval_path.read_bytes()).hexdigest()
    pack = args.pack or script
    if os.name == "nt":
        pack, args.data_files = pack.replace("\\", "/"), args.data_files.replace("\\", "/")
    if getattr(args, "cpu", False):
        tiers = ["CPU_HIGHMEM", "CPU"] if args.gpus is None else [t.strip().upper() for t in args.gpus.split(",") if t.strip()]
        if not tiers or any(t not in (_plan.CPU_TIERS | {"LOCAL"}) for t in tiers):
            raise ValueError("cannot combine --cpu with GPU tiers in --gpus")
    else:
        tiers = [t.strip().upper() for t in (args.gpus or "L4,T4").split(",") if t.strip()]
    args.gpus = ",".join(tiers)
    max_pack_mb = float(getattr(args, "max_pack_mb", _plan.DEFAULT_MAX_PACK_MB))
    if not tiers or any(tier not in _state.GPUS for tier in tiers) or args.timeout < 0 or max_pack_mb < 0:
        raise ValueError("invalid --gpus, --timeout, or --max-pack-mb")
    raw_plan = getattr(args, "table_plan", None)
    if getattr(args, "stage", "explore") == "stage2" or raw_plan is not None:
        plan_path = None if raw_plan is None else (raw_plan.expanduser().resolve() if raw_plan.is_absolute() else (repo / raw_plan).resolve())
        rep = _check_stage2_table_plan(plan_path, repo=repo)
        if not rep["ok"]:
            print(f"stage2 table-plan gate failed ({', '.join(rep['missing'])}): {rep['action']}", file=sys.stderr)
            return 2
    script_sha256 = hashlib.sha256(script_path.read_bytes()).hexdigest()
    if not getattr(args, "force", False):
        tripped, root_err, count = _jobs._check_repeat_crash_breaker(hub_dir, repo, script, args.script_args, script_sha256)
        if tripped:
            print(
                f"repeat-crash circuit breaker: {script} ({args.script_args or 'no args'}) failed {count}x "
                f"consecutively with identical sha256={script_sha256[:12]} and root error: {root_err}\n"
                "Fix the script/args or pass --force to override.", file=sys.stderr,
            )
            return 2
    extra_pack_serialized = _plan._serialize_extra_pack(args.extra_pack, repo)
    if any(tier != "LOCAL" for tier in tiers) and max_pack_mb > 0:
        pack_bytes, top_items = _plan._estimate_pack_bytes(repo, pack, extra_pack_serialized, args.data_files)
        if pack_bytes > int(max_pack_mb * 1024 * 1024):
            top_hint = ", ".join(f"{name} ({sz / (1024 * 1024):.1f} MB)" for sz, name in top_items)
            print(
                f"bundle size {pack_bytes / (1024 * 1024):.1f} MB exceeds --max-pack-mb {max_pack_mb:g} MB"
                + (f" (largest: {top_hint})" if top_hint else "")
                + "; move large data/checkpoints out of --pack/--extra-pack or pass --max-pack-mb <MB> to override", file=sys.stderr,
            )
            return 2
    smoke_res = None
    if args.smoke:
        try:
            smoke_res = _plan._run_preflight_smoke(
                script, repo, pack, extra_pack_serialized, args.data_files,
                shlex.split(args.smoke_args), expect_ckpt=args.expect_ckpt, expect_json=args.expect_json,
            )
        except (OSError, RuntimeError, ValueError) as exc:
            print(f"smoke failed: {exc}", file=sys.stderr)
            return 2
    stage = getattr(args, "stage", "explore") or "explore"
    exclusive_val = 1 if (args.exclusive or stage == "stage2") else 0
    workload = _plan.build_workload_profile(args)
    workload["stage"] = stage
    eff_smoke_ms = getattr(args, "smoke_step_ms", None)
    if eff_smoke_ms is None and isinstance(smoke_res, dict):
        eff_smoke_ms = smoke_res.get("step_ms")
    if not getattr(args, "skip_efficiency_gate", False) and eff_smoke_ms is not None and workload.get("t_floor_ms"):
        eff_rep = _pl.evaluate_efficiency_gate(
            smoke_step_ms=float(eff_smoke_ms), floor_step_ms=float(workload["t_floor_ms"]),
            est_total_min=float(getattr(args, "est_total_min", 0.0) or 0.0),
            max_floor_ratio=float(getattr(args, "max_floor_ratio", 3.0) or 3.0),
            external_bottleneck=str(getattr(args, "external_bottleneck", "") or ""),
        )
        workload["efficiency_gate"] = eff_rep
        if not eff_rep["ok"]:
            recs = "\n  - ".join(eff_rep.get("recommendations") or [])
            print(
                f"efficiency gate blocked: step {eff_rep['smoke_step_ms']} ms is {eff_rep['ratio']}x Proofline floor "
                f"{eff_rep['floor_step_ms']} ms (> {eff_rep['max_floor_ratio']}x). Optimize before queueing:\n  - {recs}",
                file=sys.stderr,
            )
            return 2
    dep_tokens = [d.strip() for d in (args.after or "").split(",") if d.strip()]
    dep_tokens.extend(f"any:{d.strip()}" for d in (getattr(args, "after_any", "") or "").split(",") if d.strip())
    depends_on = ",".join(dep_tokens)
    if depends_on:
        with _state._db(hub_dir) as db:
            for _, dep_id in _plan.parse_depends_on(depends_on):
                if not db.execute("SELECT 1 FROM jobs WHERE id=?", (dep_id,)).fetchone():
                    raise ValueError(f"--after dependency job not found: {dep_id}")
    keep_session = -1 if args.keep_gpu is None else int(args.keep_gpu)
    if eval_script and args.keep_gpu is None:
        keep_session = 1
        workload["ephemeral_lease"] = True
    inputs_sha256 = _plan._compute_inputs_sha256(repo, script, pack, extra_pack_serialized, args.data_files)
    job_id, eval_job_id = f"job_{datetime.now():%Y%m%d_%H%M%S}_{uuid4().hex[:6]}", ""
    insert_sql = (
        "INSERT INTO jobs (id, name, project, repo_root, script, pack, data_files, pip_packages, script_args, out_dir, "
        "gpus, strategy, priority, timeout_sec, max_wait_sec, status, created_at, keep_session, idle_lease_sec, "
        "exclusive, workload_json, high_mem, extra_pack, setup_cmd, depends_on, script_sha256, inputs_sha256, stage) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
    )
    with _state._db(hub_dir) as db:
        db.execute(insert_sql, (
            job_id, args.name or args.script.stem, args.project or repo.name, str(repo), script, pack,
            args.data_files, args.pip, args.script_args, str(args.out_dir.expanduser().resolve()),
            ",".join(tiers), args.strategy, args.priority, args.timeout, args.max_wait_sec, _state._now(),
            keep_session, args.idle_lease_sec, exclusive_val, json.dumps(workload), int(bool(args.high_mem)),
            extra_pack_serialized, args.setup_cmd, depends_on, script_sha256, inputs_sha256, stage,
        ))
        if eval_script:
            eval_job_id = f"job_{datetime.now():%Y%m%d_%H%M%S}_{uuid4().hex[:6]}"
            eval_pack_items = [p.strip() for p in pack.split(",") if p.strip()]
            if eval_script not in eval_pack_items:
                eval_pack_items.append(eval_script)
            eval_pack_csv = ",".join(eval_pack_items)
            eval_inputs_sha256 = _plan._compute_inputs_sha256(repo, eval_script, eval_pack_csv, extra_pack_serialized, args.data_files)
            eval_out = args.then_eval_out_dir.expanduser().resolve() if getattr(args, "then_eval_out_dir", None) is not None else (args.out_dir.expanduser().resolve() / "eval")
            eval_workload = dict(workload, vram_gb=min(float(workload.get("vram_gb", 6.0)), 4.0), pack_high_gpu=True)
            eval_workload.pop("ephemeral_lease", None)
            db.execute(insert_sql, (
                eval_job_id, getattr(args, "then_eval_name", "") or f"{args.name or args.script.stem}_eval",
                args.project or repo.name, str(repo), eval_script, eval_pack_csv, args.data_files, args.pip,
                getattr(args, "then_eval_args", ""), str(eval_out), ",".join(tiers), args.strategy, args.priority,
                args.timeout, args.max_wait_sec, _state._now(), (-1 if args.keep_gpu is None else int(args.keep_gpu)),
                args.idle_lease_sec, (1 if stage == "stage2" else 0), json.dumps(eval_workload), int(bool(args.high_mem)),
                extra_pack_serialized, args.setup_cmd, job_id, eval_sha256, eval_inputs_sha256, stage,
            ))
    if not args.no_dispatch:
        try:
            _state.dispatch_tick(hub_dir, vault=vault)
        except _state.HUB_ERRORS as exc:
            print(f"Queued {job_id}; initial dispatch failed: {exc}", file=sys.stderr)
        with _state._db(hub_dir) as db:
            pending = db.execute("SELECT 1 FROM jobs WHERE status='queued' UNION ALL SELECT 1 FROM leases LIMIT 1").fetchone()
        if pending and not args.no_daemon:
            if not _jobs._daemon_alive(hub_dir / "daemon.pid"):
                _state._spawn(hub_dir, vault, "daemon")
            else:
                wake_daemon(hub_dir)
    with _state._db(hub_dir) as db:
        job = dict(db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())
    if eval_job_id:
        job["chained_eval_id"] = eval_job_id
    chain_note = f" + CHAINED_EVAL {eval_job_id} after={job_id}" if eval_job_id else ""
    msg = f"SUBMITTED {job_id} status={job['status']} account={job['account'] or '-'} gpu={job['allocated_gpu'] or job['gpus']}{chain_note}"
    print(json.dumps(job, ensure_ascii=False) if args.json else msg)
    return 0


def _warm(args, hub_dir, vault):
    if getattr(args, "cpu", False):
        tiers = ["CPU_HIGHMEM", "CPU"] if args.gpus is None else [t.strip().upper() for t in args.gpus.split(",") if t.strip()]
        if not tiers or any(t not in _plan.CPU_TIERS for t in tiers):
            raise ValueError("cannot combine --cpu with GPU tiers in --gpus")
    else:
        tiers = [t.strip().upper() for t in (args.gpus or "H100,A100,G4").split(",") if t.strip()]
    if not tiers or any(t not in (_state.GPUS - {"LOCAL"}) for t in tiers):
        raise ValueError(f"invalid --gpus for warm lease: {args.gpus}")
    if args.idle_lease_sec <= 0:
        raise ValueError("--idle-lease-sec must be positive")
    with _state._db(hub_dir) as db, _state._lock(hub_dir / "dispatch.lock", wait=True):
        pool, running = _state.fetch_pool_state(hub_dir), _state._vm_counts(db)
        cap = int((pool.get("limits") or {}).get("max_sessions") or 16)
        if _plan._total_vms(pool, running) >= cap:
            raise RuntimeError(f"global session cap {cap} reached")
        candidates = _plan.rank_accounts(pool, hub_running_counts=running, strategy=args.strategy)
        if args.account:
            candidates = [a for a in candidates if a == args.account]
        session = args.session or f"hub_warm_{tiers[0].lower()}_{uuid4().hex[:6]}"
        account, gpu, note = _state._allocate({"gpus": ",".join(tiers), "high_mem": int(bool(args.high_mem))}, candidates, session, db=db)
        if not account:
            print(json.dumps({"status": "unavailable", "note": note}, ensure_ascii=False) if args.json else f"WARM UNAVAILABLE: {note}")
            return 1
        now_ts = time.time()
        with db:
            db.execute(
                "INSERT INTO leases (session, account, gpu, idle_lease_sec, created_at, idle_since, last_heartbeat) "
                "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(session) DO UPDATE SET account=excluded.account, "
                "gpu=excluded.gpu, idle_lease_sec=excluded.idle_lease_sec, idle_since=excluded.idle_since, "
                "last_heartbeat=excluded.last_heartbeat",
                (session, account, gpu, args.idle_lease_sec, _state._now(), now_ts, now_ts),
            )
        if not args.no_daemon and not _jobs._daemon_alive(hub_dir / "daemon.pid"):
            _state._spawn(hub_dir, vault, "daemon")
        payload = {"status": "warm", "session": session, "account": account, "gpu": gpu, "idle_lease_sec": args.idle_lease_sec, "note": note}
    if vault:
        _jobs._status(hub_dir, vault)
    print(json.dumps(payload, ensure_ascii=False) if args.json else f"WARMED {session} account={account} gpu={gpu} idle_lease={args.idle_lease_sec}s")
    return 0


def _parser():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    names = ("submit", "attach", "warm", "estimate", "install-daemon", "status", "tick", "daemon", "logs", "cancel", "release", "_run-job")
    sub = {name: commands.add_parser(name) for name in names}
    for p in (parser, *sub.values()):
        p.add_argument("--hub-dir", type=Path, default=argparse.SUPPRESS)
        p.add_argument("--vault", type=Path, default=argparse.SUPPRESS)
        p.add_argument("--log-file", default=argparse.SUPPRESS)
    submit = sub["submit"]
    for flag in ("--script", "--out-dir"):
        submit.add_argument(flag, type=Path, required=True)
    submit.add_argument("--repo-root", type=Path, default=Path.cwd())
    for flag in (
        "--project", "--name", "--pack", "--extra-pack", "--data-files", "--pip", "--setup-cmd", "--script-args",
        "--after", "--after-any", "--then-eval-args", "--then-eval-name", "--model-spec", "--input-shape",
        "--local-gpu-preset", "--external-bottleneck",
    ):
        submit.add_argument(flag, default="")
    for flag in ("--then-eval", "--then-eval-out-dir", "--table-plan"):
        submit.add_argument(flag, type=Path, default=None)
    submit.add_argument("--gpus", default=None)
    submit.add_argument("--dtype", default="bf16")
    submit.add_argument("--smoke-args", default="--smoke")
    submit.add_argument("--smoke-step-ms", type=float, default=None)
    for flag, default in (
        ("--vram-gb", 6.0), ("--compute-pct", 30.0), ("--bw-pct", 30.0), ("--max-slowdown", 1.20),
        ("--est-total-min", 0.0), ("--max-floor-ratio", 3.0), ("--max-pack-mb", 50.0),
    ):
        submit.add_argument(flag, type=float, default=default)
    for flag in ("--cpu", "--exclusive", "--high-mem", "--share-local", "--skip-efficiency-gate", "--force", "--expect-ckpt", "--expect-json", "--no-dispatch", "--no-daemon"):
        submit.add_argument(flag, action="store_true")
    submit.add_argument("--pack-high-gpu", action=argparse.BooleanOptionalAction, default=True)
    submit.add_argument("--keep-gpu", action=argparse.BooleanOptionalAction, default=None)
    submit.add_argument("--smoke", action=argparse.BooleanOptionalAction, default=True)
    submit.add_argument("--idle-lease-sec", type=int, default=_plan.DEFAULT_IDLE_LEASE_SEC)
    submit.add_argument("--strategy", choices=_plan.STRATEGIES, default=_plan.STRATEGIES[0])
    submit.add_argument("--stage", choices=("explore", "stage1", "stage2"), default="explore")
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
    warm.add_argument("--gpus", default=None)
    for flag in ("--account", "--session"):
        warm.add_argument(flag, default="")
    for flag in ("--cpu", "--high-mem", "--no-daemon"):
        warm.add_argument(flag, action="store_true")
    warm.add_argument("--strategy", choices=_plan.STRATEGIES, default=_plan.STRATEGIES[0])
    warm.add_argument("--idle-lease-sec", type=int, default=_plan.DEFAULT_IDLE_LEASE_SEC)
    att = sub["attach"]
    for flag in ("--session", "--account"):
        att.add_argument(flag, required=True)
    att.add_argument("--out-dir", type=Path, required=True)
    att.add_argument("--gpu", default="T4")
    for flag in ("--remote-dir", "--project", "--name"):
        att.add_argument(flag, default="")
    att.add_argument("--timeout", type=int, default=14400)
    att.add_argument("--idle-lease-sec", type=int, default=_plan.DEFAULT_IDLE_LEASE_SEC)
    for flag in ("--keep-gpu", "--no-spawn"):
        att.add_argument(flag, action="store_true")
    sub["_run-job"].add_argument("--reattach", action="store_true")
    for name, flags in (
        ("submit", {"--priority": 0, "--timeout": 14400, "--max-wait-sec": 28800}),
        ("status", {"--limit": 15}), ("logs", {"--tail": 80}), ("daemon", {"--tick-sec": 30.0, "--idle-exit": 600.0}),
    ):
        for flag, default in flags.items():
            sub[name].add_argument(flag, type=type(default), default=default)
    sub["status"].add_argument("--project")
    sub["status"].add_argument("--refresh-usage", action="store_true")
    sub["status"].add_argument("--no-render-dashboard", action="store_true")
    sub["tick"].add_argument("--no-spawn", action="store_true")
    release = sub["release"].add_mutually_exclusive_group(required=True)
    release.add_argument("session", nargs="?")
    release.add_argument("--all", action="store_true")
    sub["release"].add_argument("--force", action="store_true")
    for name in ("logs", "cancel", "_run-job"):
        sub[name].add_argument("job_id")
    return parser


def main(argv=None):
    args = _parser().parse_args(argv)
    hub_dir = rds_profile.resolve_colab_hub_dir(getattr(args, "hub_dir", None))
    _redirect_log_file(hub_dir, args)
    vault = _state._resolve_vault(getattr(args, "vault", None))
    try:
        if args.command == "submit":
            return _submit(args, hub_dir, vault)
        if args.command == "attach":
            return _jobs._attach(args, hub_dir, vault)
        if args.command == "warm":
            return _warm(args, hub_dir, vault)
        if args.command == "estimate":
            return _plan._estimate(args, hub_dir)
        if args.command == "install-daemon":
            return _install_daemon(args, hub_dir, vault)
        if args.command == "daemon":
            return _jobs._daemon(hub_dir, vault, args.tick_sec, args.idle_exit)
        if args.command == "release":
            return _jobs._release(hub_dir, vault, None if args.all else args.session, force=args.force)
        if args.command in {"logs", "cancel", "_run-job"}:
            if not re.fullmatch(r"[A-Za-z0-9_-]+", args.job_id):
                raise ValueError("invalid job id")
            if args.command == "cancel":
                return _jobs._cancel(hub_dir, vault, args.job_id)
            if args.command == "_run-job":
                return _jobs._run_job(hub_dir, vault, args.job_id, reattach=args.reattach)
            with (hub_dir / "logs" / f"{args.job_id}.log").open(encoding="utf-8", errors="replace") as log:
                print("".join(deque(log, maxlen=max(0, args.tail))), end="")
            return 0
        if args.command == "tick":
            state = _state.dispatch_tick(hub_dir, vault=vault, spawn_workers=not args.no_spawn)
        else:
            state = _jobs._status(hub_dir, vault, refresh=args.refresh_usage, render_dashboard=not getattr(args, "no_render_dashboard", False))
            state["jobs"] = [j for j in state["jobs"] if not args.project or j["project"] == args.project][:max(0, args.limit)]
        print_status(state, as_json=args.json)
        return 0
    except _state.HUB_ERRORS as exc:
        print(f"Colab hub: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
