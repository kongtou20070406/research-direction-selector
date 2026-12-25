"""Dashboard rendering, notifications, DB schema, runner-arg builder, CLI parser, and daemon installer for colab_hub."""

from __future__ import annotations

import argparse
import base64
from contextlib import closing, contextmanager
from datetime import datetime
import json
import os
from pathlib import Path
import re
import shlex
import signal
import sqlite3
import subprocess
import sys
import time
from types import SimpleNamespace
from uuid import uuid4

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import ops_common  # noqa: E402
from colab_hub_planning import (  # noqa: E402
    DEFAULT_IDLE_LEASE_SEC, LOCAL_IDLE_MAX_MEM_MIB, LOCAL_IDLE_MAX_UTIL, STRATEGIES,
    _append_train_out_extra_pack, _extract_error_from_log, _shell_extra_pack, _shell_path, _vm_count,
    effective_local_idle_mem_mib,
)

rds_profile = ops_common.load_rds_profile()
_WIN_KW = ops_common.WIN_NO_WINDOW

BOARD = "00-Colab任务调度台.md"

RETIRING_LEASE = -1.0

SCHEMA = """CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, project TEXT NOT NULL, repo_root TEXT NOT NULL,
    script TEXT NOT NULL, pack TEXT NOT NULL, data_files TEXT NOT NULL, pip_packages TEXT NOT NULL,
    script_args TEXT NOT NULL, out_dir TEXT NOT NULL, gpus TEXT NOT NULL, strategy TEXT NOT NULL,
    priority INTEGER NOT NULL DEFAULT 0, timeout_sec INTEGER NOT NULL DEFAULT 14400,
    max_wait_sec INTEGER NOT NULL DEFAULT 28800, status TEXT NOT NULL, session TEXT, account TEXT,
    allocated_gpu TEXT, runner_pid INTEGER, attempts INTEGER NOT NULL DEFAULT 0,
    last_note TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT,
    exit_code INTEGER, salvaged_count INTEGER NOT NULL DEFAULT 0,
    keep_session INTEGER NOT NULL DEFAULT -1, idle_lease_sec INTEGER NOT NULL DEFAULT 7200,
    exclusive INTEGER NOT NULL DEFAULT 0, workload_json TEXT NOT NULL DEFAULT '{}',
    remote_dir TEXT NOT NULL DEFAULT '', high_mem INTEGER NOT NULL DEFAULT 0,
    extra_pack TEXT NOT NULL DEFAULT '', setup_cmd TEXT NOT NULL DEFAULT '',
    depends_on TEXT NOT NULL DEFAULT '', script_sha256 TEXT NOT NULL DEFAULT '',
    inputs_sha256 TEXT NOT NULL DEFAULT '', reattach_pending INTEGER NOT NULL DEFAULT 0,
    stage TEXT NOT NULL DEFAULT 'explore', copacked_siblings TEXT NOT NULL DEFAULT '[]',
    prelaunch_failures INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS leases (
    session TEXT PRIMARY KEY, account TEXT NOT NULL, gpu TEXT NOT NULL,
    idle_lease_sec INTEGER NOT NULL DEFAULT 7200, created_at TEXT NOT NULL,
    idle_since REAL, last_heartbeat REAL NOT NULL,
    ephemeral INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS gpu_cooldowns (
    account TEXT NOT NULL, gpu TEXT NOT NULL,
    fail_count INTEGER NOT NULL DEFAULT 0, cooldown_until REAL NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (account, gpu)
);
CREATE TABLE IF NOT EXISTS alloc_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT, account TEXT NOT NULL, gpu TEXT NOT NULL, ts REAL NOT NULL
)"""


def _write_atomic(path, content):
    ops_common.write_atomic(Path(path), content)


@contextmanager
def _db(hub_dir):
    hub_dir = Path(hub_dir)
    hub_dir.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(hub_dir / "hub.db")) as db, db:
        db.row_factory = sqlite3.Row
        db.executescript("PRAGMA busy_timeout=5000; PRAGMA journal_mode=WAL; " + SCHEMA)
        cols = {row[1] for row in db.execute("PRAGMA table_info(jobs)")}
        if "remote_dir" not in cols:
            db.execute("ALTER TABLE jobs ADD COLUMN remote_dir TEXT NOT NULL DEFAULT ''")
        if "high_mem" not in cols:
            db.execute("ALTER TABLE jobs ADD COLUMN high_mem INTEGER NOT NULL DEFAULT 0")
        for col_name in ("extra_pack", "setup_cmd", "depends_on", "script_sha256", "inputs_sha256"):
            if col_name not in cols:
                db.execute(f"ALTER TABLE jobs ADD COLUMN {col_name} TEXT NOT NULL DEFAULT ''")
        if "reattach_pending" not in cols:
            db.execute("ALTER TABLE jobs ADD COLUMN reattach_pending INTEGER NOT NULL DEFAULT 0")
        if "stage" not in cols:
            db.execute("ALTER TABLE jobs ADD COLUMN stage TEXT NOT NULL DEFAULT 'explore'")
        if "copacked_siblings" not in cols:
            db.execute("ALTER TABLE jobs ADD COLUMN copacked_siblings TEXT NOT NULL DEFAULT '[]'")
        if "prelaunch_failures" not in cols:
            db.execute("ALTER TABLE jobs ADD COLUMN prelaunch_failures INTEGER NOT NULL DEFAULT 0")
        lease_cols = {row[1] for row in db.execute("PRAGMA table_info(leases)")}
        if "ephemeral" not in lease_cols:
            db.execute("ALTER TABLE leases ADD COLUMN ephemeral INTEGER NOT NULL DEFAULT 0")
        yield db


def _spawn_log_name(args) -> str:
    if not args:
        return "hub.log"
    if args[0] == "_run-job" and len(args) >= 2:
        return f"{args[1]}.log"
    return f"{args[0]}.log"


def _is_windows() -> bool:
    return os.name == "nt"


def _hidden_python() -> str:
    if _is_windows():
        pyw = Path(sys.executable).with_name("pythonw.exe")
        if pyw.is_file():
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
    sys.stdout = stream
    sys.stderr = stream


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
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            data = json.loads(line)
        except ValueError:
            continue
        if int(data.get("ReturnValue", -1)) == 0 and int(data.get("ProcessId", 0)) > 0:
            return int(data["ProcessId"])
    return None


def _trigger_scheduled_daemon(hub_dir: Path, *, task_name: str = "RDS_ColabHub_Daemon", daemon_alive_fn=None) -> int | None:
    """Wake an existing independent Task Scheduler daemon on Windows (outside any caller JobObject)."""
    if os.name != "nt" or "PYTEST_CURRENT_TEST" in os.environ:
        return None
    default_hub = rds_profile.resolve_colab_hub_dir()
    if Path(hub_dir).expanduser().resolve() != default_hub:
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
                pid = int(pid_file.read_text(encoding="utf-8").strip())
                if pid > 0:
                    return pid
            except (OSError, ValueError):
                pass
        time.sleep(0.1)
    return None


def _spawn_detached(hub_dir, vault, args, *, script_path: Path, daemon_alive_fn=None):
    """Spawn a detached, hidden hub daemon or worker that survives Windows JobObject teardown."""
    hub_path = Path(hub_dir)
    log = hub_path / "logs" / _spawn_log_name(args)
    log.parent.mkdir(parents=True, exist_ok=True)
    is_win = _is_windows()
    py = _hidden_python() if is_win else sys.executable
    cmd = [py, "-E", "-s", "-X", "utf8", "-B", str(Path(script_path).resolve()),
           "--hub-dir", str(hub_path), "--log-file", str(log)]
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
                return subprocess.Popen(
                    full_cmd, stdin=subprocess.DEVNULL, stdout=stream,
                    stderr=subprocess.STDOUT, creationflags=base_flags | breakaway, close_fds=True,
                )
        except OSError:
            # Strict KILL_ON_JOB_CLOSE JobObject (no BREAKAWAY_OK): escape via Task Scheduler or WMI (ShowWindow=0).
            if args and args[0] == "daemon":
                sched_pid = _trigger_scheduled_daemon(hub_path, daemon_alive_fn=daemon_alive_fn)
                if sched_pid is not None:
                    return SimpleNamespace(pid=sched_pid)
            wmi_pid = _spawn_via_wmi_hidden(full_cmd)
            if wmi_pid is not None:
                return SimpleNamespace(pid=wmi_pid)
            print("[colab_hub] WARNING: JobObject breakaway and WMI escape unavailable; falling back to local spawn", file=sys.stderr)
            with log.open("ab") as stream:
                return subprocess.Popen(
                    full_cmd, stdin=subprocess.DEVNULL, stdout=stream,
                    stderr=subprocess.STDOUT, creationflags=base_flags, close_fds=True,
                )
    with log.open("ab") as stream:
        return subprocess.Popen(
            full_cmd, stdin=subprocess.DEVNULL, stdout=stream,
            stderr=subprocess.STDOUT, start_new_session=True,
        )


def _daemon_watch_mtimes(hub_script: Path | None = None) -> dict[str, int]:
    files = (
        Path(hub_script).resolve() if hub_script is not None else (HERE / "colab_hub.py"),
        HERE / "colab_hub_cli.py",
        HERE / "colab_hub_submit.py",
        HERE / "colab_hub_guards.py",
        HERE / "colab_hub_bundle.py",
        HERE / "ops_common.py", HERE / "colab_hub_planning.py", HERE / "colab_hub_board.py",
        HERE / "colab_runtime.py", HERE / "research_hub.py",
    )
    snap = {}
    for p in files:
        try:
            snap[str(p)] = p.stat().st_mtime_ns
        except OSError:
            snap[str(p)] = 0
    return snap


def _write_job_provenance(db, job_id: str) -> None:
    row = db.execute(
        "SELECT id, stage, exclusive, copacked_siblings, session, account, allocated_gpu, out_dir FROM jobs WHERE id=?",
        (job_id,),
    ).fetchone()
    if not row or not row["out_dir"]:
        return
    out_dir = Path(row["out_dir"])
    if not out_dir.is_dir():
        return
    sibs = json.loads(row["copacked_siblings"] or "[]")
    prov = {
        "job_id": row["id"],
        "stage": row["stage"] or "explore",
        "exclusive": bool(row["exclusive"]),
        "co_packed": bool(sibs),
        "copacked_siblings": sibs,
        "session": row["session"] or "",
        "account": row["account"] or "",
        "allocated_gpu": row["allocated_gpu"] or "",
    }
    try:
        _write_atomic(out_dir / "hub_provenance.json", json.dumps(prov, ensure_ascii=False, indent=2) + "\n")
        done_file = out_dir / "DONE"
        done_seals_meta = done_file.is_file() and "run_meta.json" in done_file.read_text(encoding="utf-8", errors="ignore")
        if not done_seals_meta:
            meta_path = out_dir / "run_meta.json"
            meta = {}
            if meta_path.is_file():
                parsed = json.loads(meta_path.read_text(encoding="utf-8"))
                if isinstance(parsed, dict):
                    meta = parsed
            meta["hub_provenance"] = prov
            meta.setdefault("stage", prov["stage"])
            meta.setdefault("exclusive", prov["exclusive"])
            meta.setdefault("copacked_siblings", sibs)
            _write_atomic(meta_path, json.dumps(meta, ensure_ascii=False, indent=2) + "\n")
    except (OSError, ValueError):
        pass


def _build_colab_runner_args(
    job, *, reattach: bool, leased: bool, remote_dir: str, handoff_dir: str,
    train_out_remote: str, cleanup_handoff: str, parent_dep, same_session_dep: bool,
    runner_script: Path | None = None,
) -> list[str]:
    runner = _shell_path(runner_script or (HERE / "colab_runner.sh"))
    if reattach:
        args = ["bash", runner, "--reattach",
                "--out-dir", _shell_path(Path(job["out_dir"])),
                "--session", job["session"], "--account", job["account"],
                "--timeout", str(job["timeout_sec"]), "--notify-label", job["name"],
                "--no-notify", "--remote-dir", remote_dir]
        if leased:
            args.extend(["--keep-session", "--adopt-session"])
        if handoff_dir:
            args.extend(["--handoff-dir", handoff_dir])
        if cleanup_handoff:
            args.extend(["--cleanup-handoff", cleanup_handoff])
        return args
    args = ["bash", runner, "--repo-root", _shell_path(Path(job["repo_root"])),
            "--script", job["script"], "--pack", job["pack"], "--out-dir", _shell_path(Path(job["out_dir"])),
            "--session", job["session"], "--account", job["account"], "--gpu", job["allocated_gpu"],
            "--strict-gpu", "--no-smoke", "--no-notify", "--timeout", str(job["timeout_sec"]), "--notify-label", job["name"]]
    if leased:
        args.extend(["--keep-session", "--adopt-session", "--remote-dir", remote_dir])
    if handoff_dir:
        args.extend(["--handoff-dir", handoff_dir])
    if train_out_remote:
        args.extend(["--train-out-remote", train_out_remote])
    if cleanup_handoff:
        args.extend(["--cleanup-handoff", cleanup_handoff])
    if (bool(job["high_mem"]) if "high_mem" in job.keys() else False) or job["allocated_gpu"] == "CPU_HIGHMEM":
        args.append("--high-mem")
    extra_pack_raw = job["extra_pack"] if "extra_pack" in job.keys() else ""
    if parent_dep is not None and not same_session_dep and parent_dep["out_dir"]:
        extra_pack_raw = _append_train_out_extra_pack(extra_pack_raw, Path(parent_dep["out_dir"]), Path(job["out_dir"]))
    extra_pack_val = _shell_extra_pack(extra_pack_raw)
    if extra_pack_val:
        args.extend(["--extra-pack", extra_pack_val])
    setup_cmd_val = job["setup_cmd"] if "setup_cmd" in job.keys() else ""
    if setup_cmd_val:
        args.extend(["--setup-cmd", setup_cmd_val])
    script_args_val = job["script_args"] or ""
    if parent_dep is not None and "{train_out}" in script_args_val:
        script_args_val = script_args_val.replace("{train_out}", "train_out")
    for flag, val in (("--data-files", job["data_files"]), ("--pip", job["pip_packages"]), ("--script-args", script_args_val)):
        if val:
            args.extend([flag, val])
    return args


_LOCAL_GUARD_BOOTSTRAP = (
    "import os, runpy, sys; from pathlib import Path; "
    "script = sys.argv[1]; sys.argv = sys.argv[1:]; "
    "sys.path[:0] = [str(Path(script).resolve().parent), str(Path.cwd())]; "
    "cpu_cap = int(os.environ.get('RDS_MAX_CPU_THREADS', '0') or '0'); "
    "max_f = float(os.environ.get('RDS_LOCAL_VRAM_FRACTION', '0.50')); "
    "min_free = float(os.environ.get('RDS_LOCAL_VRAM_MIN_FREE_GB', '6.0')); "
    "\ntry:\n"
    "    import torch\n"
    "    if cpu_cap > 0:\n"
    "        torch.set_num_threads(cpu_cap)\n"
    "    if torch.cuda.is_available():\n"
    "        tot = torch.cuda.get_device_properties(0).total_memory / (1024.0 ** 3)\n"
    "        frac = max(0.10, min(max_f, (tot - min_free) / tot)) if tot > min_free else max(0.10, min(max_f, 0.50))\n"
    "        torch.cuda.set_per_process_memory_fraction(round(frac, 4), 0)\n"
    "except Exception:\n"
    "    pass\n"
    "runpy.run_path(script, run_name='__main__')"
)


def _exec_local_process(job, log: Path, *, parent_dep=None) -> tuple[int, str]:
    repo_root = Path(job["repo_root"])
    out_dir = Path(job["out_dir"])
    out_dir.mkdir(parents=True, exist_ok=True)
    script_abs = str(repo_root / job["script"])
    guard_enabled = os.environ.get("RDS_DISABLE_LOCAL_RESOURCE_GUARD") != "1" and os.environ.get("RDS_DISABLE_LOCAL_VRAM_GUARD") != "1"
    if guard_enabled:
        cmd = [sys.executable, "-E", "-s", "-X", "utf8", "-B", "-c", _LOCAL_GUARD_BOOTSTRAP, script_abs]
    else:
        cmd = [sys.executable, "-E", "-s", "-X", "utf8", "-B", script_abs]
    script_args_val = job["script_args"] or ""
    if parent_dep is not None and parent_dep["out_dir"] and "{train_out}" in script_args_val:
        script_args_val = script_args_val.replace("{train_out}", parent_dep["out_dir"])
    extra_args = shlex.split(script_args_val) if script_args_val else []
    if not any(a == "--out-dir" or a.startswith("--out-dir=") for a in extra_args):
        cmd.extend(["--out-dir", str(out_dir)])
    cmd.extend(extra_args)
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONUNBUFFERED="1",
               RDS_OUT_DIR=str(out_dir), COLAB_OUT_DIR=str(out_dir))
    if guard_enabled:
        try:
            import rds_resources as _rds_res

            active_guard = _rds_res.resolve_active_guard(rds_profile.load_profile())["guard"]
            for k, v in active_guard["env_overrides"].items():
                env.setdefault(k, v)
        except Exception:
            env.setdefault("RDS_LOCAL_VRAM_FRACTION", "0.50")
            env.setdefault("RDS_LOCAL_VRAM_MIN_FREE_GB", "6.0")
    if parent_dep is not None and parent_dep["out_dir"]:
        env["COLAB_TRAIN_OUT_DIR"] = parent_dep["out_dir"]
        env["RDS_TRAIN_OUT_DIR"] = parent_dep["out_dir"]
    log.parent.mkdir(parents=True, exist_ok=True)
    popen_kw = dict(_WIN_KW)
    if os.name == "nt":
        if guard_enabled:
            popen_kw["creationflags"] = int(popen_kw.get("creationflags", 0)) | 0x00004000  # BELOW_NORMAL_PRIORITY_CLASS
    else:
        popen_kw["start_new_session"] = True
    with log.open("ab") as stream:
        try:
            proc = subprocess.Popen(cmd, cwd=repo_root, env=env, stdin=subprocess.DEVNULL,
                                    stdout=stream, stderr=subprocess.STDOUT, **popen_kw)
            previous = signal.signal(signal.SIGTERM, lambda *_: proc.terminate()) if os.name != "nt" else None
            try:
                rc = proc.wait(timeout=job["timeout_sec"] or None)
            except subprocess.TimeoutExpired:
                if os.name == "nt":
                    subprocess.run(
                        ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                        capture_output=True, stdin=subprocess.DEVNULL, timeout=10, check=False, **_WIN_KW,
                    )
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=5)
                else:
                    try:
                        os.killpg(proc.pid, signal.SIGTERM)
                    except OSError:
                        proc.terminate()
                    try:
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        try:
                            os.killpg(proc.pid, signal.SIGKILL)
                        except OSError:
                            proc.kill()
                        proc.wait(timeout=3)
                rc = 124
            finally:
                if previous is not None:
                    signal.signal(signal.SIGTERM, previous)
        except OSError as exc:
            note = f"cannot launch local job: {exc}"
            stream.write((note + "\n").encode("utf-8"))
            return 1, note
    return rc, _extract_error_from_log(log, rc, prefix="local")


def _attach_impl(args, hub_dir, vault, *, valid_gpus, spawn_fn, now_fn):
    if args.gpu not in valid_gpus:
        raise ValueError(f"invalid Colab GPU tier: {args.gpu}")
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", args.session):
        raise ValueError(f"invalid session name: {args.session}")
    rdir = args.remote_dir or f"/content/{args.session}"
    job_id = f"job_{datetime.now():%Y%m%d_%H%M%S}_{uuid4().hex[:6]}"
    keep_session = 1 if args.keep_gpu else 0
    with _db(hub_dir) as db:
        with db:
            db.execute("""INSERT INTO jobs (id, name, project, repo_root, script, pack, data_files, pip_packages,
                          script_args, out_dir, gpus, strategy, priority, timeout_sec, max_wait_sec, status,
                          session, account, allocated_gpu, attempts, last_note, created_at, started_at,
                          keep_session, idle_lease_sec, exclusive, workload_json, remote_dir)
                          VALUES (?, ?, ?, ?, '', '', '', '', '', ?, ?, 'primary-first', 0, ?, 0, 'running',
                                  ?, ?, ?, 1, 'attached existing session', ?, ?, ?, ?, 0, '{}', ?)""",
                       (job_id, args.name or args.session, args.project or "external",
                        str(Path.cwd()), str(args.out_dir.expanduser().resolve()), args.gpu,
                        args.timeout, args.session, args.account, args.gpu, now_fn(), now_fn(),
                        keep_session, args.idle_lease_sec, rdir))
            if keep_session:
                db.execute("""INSERT INTO leases (session, account, gpu, idle_lease_sec, created_at, last_heartbeat)
                              VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(session) DO UPDATE SET idle_since=NULL,
                              last_heartbeat=excluded.last_heartbeat""",
                           (args.session, args.account, args.gpu, args.idle_lease_sec, now_fn(), time.time()))
            if not args.no_spawn:
                pid = spawn_fn(hub_dir, vault, "_run-job", job_id, "--reattach").pid
                db.execute("UPDATE jobs SET runner_pid=? WHERE id=?", (pid, job_id))
        job = dict(db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())
    print(json.dumps(job, ensure_ascii=False) if args.json else
          f"ATTACHED {job_id} session={args.session} account={args.account} gpu={args.gpu}")
    return 0


def _colab_proxy_tag() -> str:
    """Return empty proxy route tag (optional proxy probe retired in v9.2.0)."""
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
    gpu = job.get("allocated_gpu") or job.get("gpus") or ""
    body = f"[{gpu}] exit={rc}" + (f" · {note}" if note else "")
    return ops_common.notify_windows(title, body, blocking=False, skip_in_pytest=True)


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
        idle_cap = effective_local_idle_mem_mib(local_live, LOCAL_IDLE_MAX_MEM_MIB)
        lstatus = "running" if local_running else ("busy" if (util > LOCAL_IDLE_MAX_UTIL or used > idle_cap) else "idle")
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
                rh = ops_common.load_module(HERE / "research_hub.py", "rh_refresh")
                rh.write_dashboard(vault_path, html_only=True)
            except (OSError, ValueError, RuntimeError, ImportError) as exc:
                print(f"[colab_hub] hub refresh skipped: {exc}", file=sys.stderr)
    else:
        _write_atomic(vault_path / BOARD, "\n".join(lines) + "\n")


def _install_daemon(args, hub_dir, vault, *, script_path=None):
    py = _hidden_python() if os.name == "nt" else sys.executable
    log = Path(hub_dir) / "logs" / "daemon.log"
    inner = [py, "-E", "-s", "-X", "utf8", "-B", str(script_path or (HERE / 'colab_hub.py')),
             "--hub-dir", str(hub_dir), "--log-file", str(log)]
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
    for flag in ("--project", "--name", "--pack", "--extra-pack", "--data-files", "--pip", "--setup-cmd", "--script-args", "--after", "--after-any"):
        submit.add_argument(flag, default="")
    submit.add_argument("--then-eval", type=Path, default=None,
                        help="follow-up eval script auto-chained via --after onto the same warm GPU lease")
    submit.add_argument("--then-eval-args", default="", help="CLI args passed to --then-eval script")
    submit.add_argument("--then-eval-name", default="", help="optional job name for chained --then-eval job")
    submit.add_argument("--then-eval-out-dir", type=Path, default=None,
                        help="optional output dir for chained --then-eval job (defaults to <out-dir>/eval)")
    submit.add_argument("--gpus", default=None, help="comma-separated tiers (default L4,T4; or CPU_HIGHMEM,CPU with --cpu)")
    submit.add_argument("--cpu", action="store_true",
                        help="shorthand for --gpus CPU_HIGHMEM,CPU (reusable Colab CPU runtime)")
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
    submit.add_argument("--local-gpu-preset", default="",
                        help="optional Proofline GPU preset name for LOCAL tier (overrides RDS_LOCAL_GPU_PRESET / profile)")
    submit.add_argument("--strategy", choices=STRATEGIES, default=STRATEGIES[0])
    submit.add_argument("--stage", choices=("explore", "stage1", "stage2"), default="explore")
    submit.add_argument("--table-plan", type=Path, default=None)
    submit.add_argument("--smoke", action=argparse.BooleanOptionalAction, default=True)
    submit.add_argument("--smoke-args", default="--smoke")
    submit.add_argument("--smoke-step-ms", type=float, default=None,
                        help="measured single-step latency in ms (auto-parsed from --smoke output when omitted)")
    submit.add_argument("--est-total-min", type=float, default=0.0,
                        help="estimated total runtime in minutes; runs >=15 min enforce Proofline 3x floor ratio")
    submit.add_argument("--max-floor-ratio", type=float, default=3.0,
                        help="block long runs when smoke_step_ms / proofline_t_floor_ms exceeds this multiple")
    submit.add_argument("--external-bottleneck", default="",
                        help="explicit exemption note when an external CPU simulator dominates step latency")
    submit.add_argument("--skip-efficiency-gate", action="store_true",
                        help="explicitly bypass the Proofline 3x pre-run efficiency check")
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
    warm.add_argument("--gpus", default=None, help="comma-separated tiers (default H100,A100,G4; or CPU_HIGHMEM,CPU with --cpu)")
    warm.add_argument("--cpu", action="store_true",
                      help="shorthand for --gpus CPU_HIGHMEM,CPU (warm reusable Colab CPU runtime)")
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
