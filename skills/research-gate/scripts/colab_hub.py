"""Queue Colab jobs across projects and allocate pooled GPUs in priority order."""

from __future__ import annotations

import argparse
import base64
from collections import Counter, deque
from contextlib import closing, contextmanager
from dataclasses import asdict
from datetime import datetime
import errno
import json
import math
import os
from pathlib import Path
import random
import re
import runpy
import shlex
import signal
import sqlite3
import subprocess
import sys
import time
from uuid import uuid4

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2] / "scripts"))
import rds_profile  # noqa: E402

BOARD = "00-Colab任务调度台.md"
STRATEGIES = ("primary-first", "balanced")
HUB_ERRORS = (OSError, ValueError, RuntimeError, subprocess.SubprocessError, sqlite3.Error)
GPUS = {"H100", "A100", "G4", "L4", "T4", "LOCAL"}
LOCAL_ACCOUNT = "local"
LOCAL_SESSION = "local_gpu"
LOCAL_MAX_TEMP_C = 80
LOCAL_IDLE_MAX_UTIL = 15.0
LOCAL_IDLE_MAX_MEM_MIB = 4096.0
LOCAL_VRAM_RESERVE_MIB = 6144.0
RETAIN_TIERS = {"H100", "A100", "G4"}
DEFAULT_IDLE_LEASE_SEC = 7200
HEARTBEAT_INTERVAL_SEC = 480
ALLOC_TIMEOUT_SEC = int(os.environ.get("COLAB_HUB_ALLOC_TIMEOUT_SEC", "120"))
COOLDOWN_SEVERE_BASE_SEC = 300
COOLDOWN_NOGPU_BASE_SEC = 120
COOLDOWN_ENTITLEMENT_SEC = 21600
DEFAULT_MAX_ALLOC_PER_HOUR = 24
SIGNAL_DETACH_CODES = {129, 130, 143}
RETIRING_LEASE = -1.0  # idle_since sentinel while a failed session is awaiting stop
CANCEL_REQUESTED = "cancellation requested"
# Capacity in GiB, BF16 FLOP/s, and memory bandwidth in bytes/s.
GPU_LIMITS = {"H100": (80.0, 989e12, 3.35e12), "A100": (40.0, 312e12, 1.555e12),
              "G4": (48.0, 200e12, 800e9), "L4": (22.5, 121e12, 300e9), "T4": (15.0, 65e12, 300e9)}
# Approximate Google Colab compute-unit burn rate per hour (for cost planning only).
CU_RATES = {"H100": 15.0, "A100": 8.5, "G4": 5.5, "L4": 3.5, "T4": 1.5, "LOCAL": 0.0}
PROOFLINE_FIELDS = {"W_tc_flops", "W_alu_flops", "W_sfu_flops", "Q_hbm_cold_bytes",
                    "Q_l2_reused_bytes", "l2_working_set_bytes", "peak_vram_bytes",
                    "T_crit_solo_s", "n_kernels"}
POOL = '"$COLAB_POOL" --colab-command "$COLAB"'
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
    depends_on TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS leases (
    session TEXT PRIMARY KEY, account TEXT NOT NULL, gpu TEXT NOT NULL,
    idle_lease_sec INTEGER NOT NULL DEFAULT 7200, created_at TEXT NOT NULL,
    idle_since REAL, last_heartbeat REAL NOT NULL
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

def _now():
    return datetime.now().isoformat(sep=" ", timespec="seconds")

@contextmanager
def _db(hub_dir):
    hub_dir.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(hub_dir / "hub.db")) as db, db:
        db.row_factory = sqlite3.Row
        db.executescript("PRAGMA busy_timeout=5000; PRAGMA journal_mode=WAL; " + SCHEMA)
        cols = {row[1] for row in db.execute("PRAGMA table_info(jobs)")}
        if "remote_dir" not in cols:
            db.execute("ALTER TABLE jobs ADD COLUMN remote_dir TEXT NOT NULL DEFAULT ''")
        if "high_mem" not in cols:
            db.execute("ALTER TABLE jobs ADD COLUMN high_mem INTEGER NOT NULL DEFAULT 0")
        for col_name in ("extra_pack", "setup_cmd", "depends_on"):
            if col_name not in cols:
                db.execute(f"ALTER TABLE jobs ADD COLUMN {col_name} TEXT NOT NULL DEFAULT ''")
        yield db

@contextmanager
def _lock(path, *, wait=False):
    """Hold an OS lock until close, including after process death."""
    with path.open("a+b") as file:
        acquired = False
        while not acquired:
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(file, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
            except OSError as exc:
                if exc.errno not in {errno.EACCES, errno.EAGAIN}:
                    raise
                if not wait:
                    yield False
                    return
                time.sleep(0.2)
        yield True

def _vm_count(account, running):
    return max(int(account.get("assignments") or 0), int(account.get("pool_sessions") or 0),
               running.get(account["name"], 0))

def rank_accounts(pool_data: dict, *, hub_running_counts: dict[str, int] | None = None,
                  strategy: str = "primary-first", max_per_account: int | None = None) -> list[str]:
    if strategy not in STRATEGIES:
        raise ValueError(f"unknown scheduling strategy: {strategy}")
    threshold = float(pool_data.get("threshold") or 5.0)
    cap = max_per_account or int((pool_data.get("limits") or {}).get("max_per_account") or 5)
    keys = []
    for account in pool_data.get("accounts") or []:
        balance = account.get("balance")
        if account.get("disabled") or account.get("stored", True) is False:
            continue
        vms = _vm_count(account, hub_running_counts or {})
        if vms >= cap or (balance is not None and float(balance) < threshold):
            continue
        role = 0 if account.get("primary") else 1
        load = (vms, -float(balance or 0))
        keys.append((role, *load, account["name"]) if strategy == "primary-first"
                    else (*load, role, account["name"]))
    return [key[-1] for key in sorted(keys)]

def _to_wsl_path(path: Path) -> str:
    value = path.as_posix()
    return f"/mnt/{value[0].lower()}/{value[3:]}" if re.match(r"^[A-Za-z]:/", value) else value

def _shell_path(path):
    return _to_wsl_path(path) if os.name == "nt" and not os.environ.get("COLAB_HUB_BASH") else path.as_posix()

def _bash(command):
    prefix = ['export PATH="$HOME/.local/bin:$PATH"']
    for var, executable in (("COLAB", "colab"), ("COLAB_POOL", "colab-pool"), ("COLAB_ACCOUNT_CLI", "colab-account")):
        prefix.append(f'export {var}="${{{var}:-$HOME/.local/bin/{executable}}}"')
    proxy = os.environ.get("COLAB_PROXY") or rds_profile.profile_str("http_proxy", "")
    for key in ("HTTP_PROXY", "HTTPS_PROXY"):
        if value := os.environ.get(key) or proxy:
            prefix.append(f"export {key}={shlex.quote(value)}")
    script = "; ".join([*prefix, command])
    if os.name == "nt" and not os.environ.get("COLAB_HUB_BASH"):
        encoded = base64.b64encode(script.encode("utf-8")).decode("ascii")
        return ["wsl", "-d", "Ubuntu", "--", "bash", "-c", f"printf %s {encoded} | base64 -d | bash"]
    bash = ["bash"] if os.name != "nt" else [os.environ["COLAB_HUB_BASH"]]
    return [*bash, "-c", script]

def _pool_command(command):
    return subprocess.run(_bash(command), stdin=subprocess.DEVNULL, capture_output=True,
                          encoding="utf-8", errors="replace", timeout=ALLOC_TIMEOUT_SEC, check=False)

def _load_proofline():
    root = os.environ.get("PROOFLINE_ROOT") or rds_profile.profile_str("proofline_root", "")
    if root:
        root = str(Path(root).expanduser())
        if root not in sys.path:
            sys.path.insert(0, root)
    try:
        import proofline
    except ImportError as exc:
        print(f"Using Colab workload estimates: {exc}", file=sys.stderr)
        return None
    return proofline

def build_workload_profile(args):
    workload = {key: getattr(args, key) for key in
                ("vram_gb", "compute_pct", "bw_pct", "max_slowdown", "pack_high_gpu")}
    workload["share_local"] = bool(getattr(args, "share_local", False))
    if (not all(math.isfinite(v) for k, v in workload.items() if k != "pack_high_gpu")
            or args.vram_gb <= 0 or not 0 <= args.compute_pct <= 100 or not 0 <= args.bw_pct <= 100
            or args.max_slowdown < 1 or args.idle_lease_sec < 0):
        raise ValueError("invalid workload estimates or idle lease duration")
    if not (args.model_spec or args.input_shape):
        return workload
    model_path, sep, factory = args.model_spec.rpartition(":")
    if not sep or not model_path or not factory.isidentifier() or not args.input_shape:
        raise ValueError("provide --model-spec path.py:fn and --input-shape together")
    shape = tuple(int(dim) for dim in args.input_shape.split(","))
    if any(dim <= 0 for dim in shape):
        raise ValueError("--input-shape dimensions must be positive")
    proofline = _load_proofline()
    if proofline is not None:
        path = args.repo_root.expanduser() / model_path
        constructor = runpy.run_path(str(path)).get(factory)
        if not callable(constructor):
            raise ValueError(f"model factory {factory!r} is missing or not callable in {path}")
        model = constructor()
        spec = proofline.workload_from_module(model, shape, gpu=proofline.GPU_PRESETS["a100"], dtype=args.dtype)
        workload.update(asdict(spec))
    return workload

def _workload_vram(workload):
    return max(workload.get("vram_gb", 6.0), workload.get("peak_vram_bytes", 0) / 1024**3)

def evaluate_lease_packing(gpu_tier, existing_workloads, candidate_workload, *, live_metrics=None):
    capacity, _, _ = GPU_LIMITS[gpu_tier]
    candidate_vram = _workload_vram(candidate_workload)
    if not existing_workloads:
        return ((True, "reused warm idle lease") if candidate_vram + 2 <= capacity
                else (False, "insufficient VRAM for warm lease"))
    workloads = [*existing_workloads, candidate_workload]
    if gpu_tier not in RETAIN_TIERS or any(w.get("exclusive") for w in workloads):
        return False, "lease cannot be shared with an exclusive job or on this GPU tier"
    max_slowdown = candidate_workload.get("max_slowdown", 1.20)
    proofline = _load_proofline() if all(PROOFLINE_FIELDS <= w.keys() for w in workloads) else None
    if proofline is not None:
        specs = [proofline.ConcurrentWorkloadSpec(**{k: v for k, v in w.items()
                 if k in proofline.ConcurrentWorkloadSpec.__dataclass_fields__}) for w in workloads]
        report = proofline.analyze_concurrent_workloads(
            specs, gpu=proofline.GPU_PRESETS[gpu_tier.lower()], mode="multiprocess", vram_reserve_gib=4.0)
        if report["vram_spill_cliff_triggered"]:
            return False, "proofline predicts VRAM spill"
        roofs = report["unit_roofs_us"]
        shared_gpu_us = max(roofs["tensor_core"], roofs["fp32_alu"], roofs["sfu"],
                            roofs["hbm_bandwidth"], roofs["pcie_and_vram_spill"])
        solo_steps_us = [max(s.T_eager_solo_s * 1e6, s.T_crit_solo_s * 1e6,
                             roofs["pcie_and_vram_spill"] / len(specs)) for s in specs]
        conc_step_us = max(max(solo_steps_us), shared_gpu_us)
        serial_sum_us = sum(solo_steps_us)
        if conc_step_us > max(solo_steps_us) * max_slowdown or serial_sum_us / max(conc_step_us, 1e-9) < 1.05:
            return False, "proofline predicts excessive GPU contention slowdown"
    else:
        total_vram = sum(_workload_vram(w) for w in workloads) + 0.3 * (len(workloads) - 1)
        if total_vram > capacity - 4:
            return False, "insufficient VRAM reserve"
        compute = sum(w.get("compute_pct", 30.0) for w in workloads) / 100
        bandwidth = sum(w.get("bw_pct", 30.0) for w in workloads) / 100
        slowdown = max(1.0, compute, bandwidth)
        if slowdown > max_slowdown or len(workloads) / slowdown < 1.05:
            return False, "estimated compute or bandwidth slowdown"
    return _live_packing_headroom(candidate_workload, live_metrics)

def _live_packing_headroom(workload, metrics):
    if metrics is not None:
        if metrics["free_mib"] < _workload_vram(workload) * 1024 + 4096:
            return False, "insufficient live VRAM headroom"
        if max(metrics["gpu_util"], metrics["mem_util"]) > 75.0:
            return False, "live GPU or memory utilization exceeds 75%"
    return True, "co-packed on active lease"

def _remote_python(session, source):
    return _pool_command('script=$(mktemp) || exit; trap \'rm -f -- "$script"\' EXIT; '
                         f'printf %s {shlex.quote(source)} > "$script" && '
                         f'{POOL} exec {shlex.quote(session)} --timeout 30 -f "$script"')

def _session_missing(result):
    message = f"{result.stderr or ''}\n{result.stdout or ''}"
    return bool(result.returncode and re.search(
        r"(?:session|runtime|assignment)[^\n]*(?:not found|does not exist|no longer exists|vanished|unknown|expired)"
        r"|(?:unknown|no such|no active) (?:colab )?(?:session|runtime|assignment)", message, re.I))

def _keepalive_session(session):
    """Return False for a missing session and None for a retryable failure."""
    try:
        result = _remote_python(session, 'print("KEEPALIVE")\n')
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"Colab keepalive {session} failed: {exc}", file=sys.stderr)
        return None
    if result.returncode == 0:
        return True
    if _session_missing(result):
        return False
    print(f"Colab keepalive {session} exited {result.returncode}: {result.stderr}", file=sys.stderr)
    return None

def probe_local_gpu():
    """Query live local NVIDIA GPU metrics to guard against OOM/overheat/untracked jobs."""
    if fixture := os.environ.get("COLAB_HUB_LOCAL_GPU_JSON_FILE"):
        raw = Path(fixture).read_text(encoding="utf-8-sig").strip()
        return json.loads(raw) if raw and raw != "null" else None
    query = [
        "nvidia-smi",
        "--query-gpu=name,utilization.gpu,utilization.memory,memory.used,memory.free,memory.total,temperature.gpu",
        "--format=csv,noheader,nounits",
    ]
    try:
        res = subprocess.run(query, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if res.returncode != 0 or not res.stdout.strip():
        return None
    parts = [p.strip() for p in res.stdout.strip().splitlines()[0].split(",")]
    if len(parts) < 7:
        return None
    try:
        return {
            "name": parts[0],
            "gpu_util": float(parts[1]),
            "mem_util": float(parts[2]),
            "mem_used_mib": float(parts[3]),
            "free_mib": float(parts[4]),
            "mem_total_mib": float(parts[5]),
            "temp_c": float(parts[6]),
        }
    except ValueError:
        return None


def evaluate_local_admission(existing_workloads, candidate_workload, live_metrics, *,
                             max_temp_c=LOCAL_MAX_TEMP_C, max_idle_util=LOCAL_IDLE_MAX_UTIL,
                             max_idle_mem_mib=LOCAL_IDLE_MAX_MEM_MIB, vram_reserve_mib=LOCAL_VRAM_RESERVE_MIB):
    """Hard safety gate for local GPU scheduling (default exclusive; blocks external busy GPU & thermal risk)."""
    if live_metrics is None:
        return False, "local GPU unavailable"
    temp_c = float(live_metrics.get("temp_c", 0.0))
    if temp_c >= max_temp_c:
        return False, f"local GPU temp {temp_c:.0f}C >= {max_temp_c}C safety cap"
    need_mib = _workload_vram(candidate_workload) * 1024.0
    free_mib = float(live_metrics.get("free_mib", 0.0))
    gpu_util = float(live_metrics.get("gpu_util", 0.0))
    mem_util = float(live_metrics.get("mem_util", 0.0))
    mem_used_mib = float(live_metrics.get("mem_used_mib", 0.0))
    if not existing_workloads:
        if gpu_util > max_idle_util or mem_used_mib > max_idle_mem_mib:
            return False, f"local GPU busy (util={gpu_util:.0f}%, mem={mem_used_mib:.0f}MiB)"
        if free_mib < need_mib + vram_reserve_mib:
            return False, f"insufficient local VRAM ({free_mib:.0f}MiB free, need {need_mib + vram_reserve_mib:.0f}MiB)"
        return True, "allocated local GPU (exclusive)"
    # Default exclusive on local GPU; co-packing requires explicit opt-in from every local job and generous headroom.
    all_w = [*existing_workloads, candidate_workload]
    if any(w.get("exclusive") or not w.get("share_local") for w in all_w):
        return False, "local GPU exclusive lock held"
    if temp_c >= max_temp_c - 2:
        return False, f"local GPU temp {temp_c:.0f}C too warm for co-packing"
    if max(gpu_util, mem_util) > 65.0 or free_mib < need_mib + vram_reserve_mib:
        return False, "insufficient local GPU headroom for co-packing"
    return True, "co-packed on local GPU (--share-local)"


def probe_remote_gpu(session):
    query = ["nvidia-smi", "--query-gpu=utilization.gpu,utilization.memory,memory.free",
             "--format=csv,noheader,nounits"]
    try:
        result = _remote_python(session, f"import subprocess\nsubprocess.run({query!r}, check=True)\n")
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"Colab GPU probe {session} failed: {exc}", file=sys.stderr)
        return None
    if result.returncode == 0:
        for line in result.stdout.splitlines():
            if match := re.fullmatch(r"\s*(\d+(?:\.\d+)?),\s*(\d+(?:\.\d+)?),\s*(\d+(?:\.\d+)?)\s*", line):
                return dict(zip(("gpu_util", "mem_util", "free_mib"), map(float, match.groups())))
    print(f"Colab GPU probe {session} returned no metrics (exit {result.returncode}): {result.stderr}", file=sys.stderr)
    return None

def fetch_pool_state(hub_dir: Path, *, force_live_usage: bool = False) -> dict:
    if fixture := os.environ.get("COLAB_HUB_POOL_JSON_FILE"):
        return json.loads(Path(fixture).read_text(encoding="utf-8-sig"))
    hub_dir.mkdir(parents=True, exist_ok=True)
    stamp, cache = hub_dir / "usage_stamp.txt", hub_dir / "pool_cache.json"
    refresh = ""
    with _lock(hub_dir / "usage.lock", wait=force_live_usage) as acquired:
        if acquired and (force_live_usage or not stamp.exists() or time.time() - stamp.stat().st_mtime >= 120):
            stamp.touch()
            refresh = 'timeout 12 "$COLAB_ACCOUNT_CLI" list --usage >/dev/null 2>&1 || true; '
    try:
        result = _pool_command(refresh + f"{POOL} list --cached --json")
        if result.returncode not in {0, 1} or not result.stdout.lstrip().startswith("{"):
            raise RuntimeError(f"pool list exited {result.returncode}: {result.stderr.strip()}")
        data = json.loads(result.stdout)
        if not isinstance(data, dict) or not isinstance(data.get("accounts") or [], list):
            raise ValueError("invalid Colab pool JSON")
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
        if not cache.is_file():
            raise RuntimeError(f"cannot read Colab pool state: {exc}") from exc
        print(f"Using cached Colab pool state: {exc}", file=sys.stderr)
        return json.loads(cache.read_text(encoding="utf-8"))
    _write_atomic(cache, result.stdout)
    return data

def _write_atomic(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    staged = path.with_suffix(f".{uuid4().hex}.tmp")
    try:
        staged.write_text(content, encoding="utf-8")
        staged.replace(path)
    finally:
        staged.unlink(missing_ok=True)

def _pid_alive(pid):
    if not pid or pid <= 0:
        return False
    if os.name == "nt":
        cmd = ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"]
        result = subprocess.run(cmd, capture_output=True, check=True, creationflags=subprocess.CREATE_NO_WINDOW)
        return f'","{pid}","'.encode("ascii") in result.stdout
    try:
        child, _ = os.waitpid(pid, os.WNOHANG)
    except ChildProcessError:
        child = 0  # Another process launched this worker.
    if child:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True

def _salvaged(job):
    return sum(p.is_file() and p.stat().st_size > 0 for p in (Path(job["out_dir"]) / "_salvaged").rglob("*"))

def _finish(db, job, rc, count, note):
    status = "done" if rc == 0 else "salvaged" if count else "failed"
    db.execute("""UPDATE jobs SET status=CASE WHEN last_note=? THEN 'cancelled' ELSE ? END,
                  exit_code=?, salvaged_count=?, finished_at=?, last_note=?
                  WHERE id=? AND status='running'""", (CANCEL_REQUESTED, status, rc, count, _now(), note, job["id"]))
    return status


def _notify_completion(job, status, rc, note=""):
    """Best-effort non-blocking Windows Toast notification on job finish."""
    if os.name != "nt" or os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("RDS_DISABLE_TOAST") == "1":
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

def is_gpu_cooled_down(db, account, gpu, *, now_ts=None):
    now_ts = time.time() if now_ts is None else now_ts
    row = db.execute("SELECT cooldown_until, last_error FROM gpu_cooldowns WHERE account=? AND gpu=?",
                     (account, gpu)).fetchone()
    if row and row["cooldown_until"] > now_ts:
        return True, row["cooldown_until"] - now_ts, row["last_error"]
    return False, 0.0, ""


def record_gpu_failure(db, account, gpu, reason, *, severe=False, entitlement=False, now_ts=None):
    now_ts = time.time() if now_ts is None else now_ts
    row = db.execute("SELECT fail_count FROM gpu_cooldowns WHERE account=? AND gpu=?", (account, gpu)).fetchone()
    count = (int(row["fail_count"]) if row else 0) + 1
    if entitlement:
        duration = float(COOLDOWN_ENTITLEMENT_SEC)
    else:
        base = COOLDOWN_SEVERE_BASE_SEC if severe else COOLDOWN_NOGPU_BASE_SEC
        cap = 1800 if severe else 900
        duration = float(min(cap, base * (2 ** min(count - 1, 3))))
        if "PYTEST_CURRENT_TEST" not in os.environ:
            duration = round(duration * random.uniform(0.75, 1.25), 1)
    with db:
        db.execute("""INSERT INTO gpu_cooldowns (account, gpu, fail_count, cooldown_until, last_error)
                      VALUES (?, ?, ?, ?, ?)
                      ON CONFLICT(account, gpu) DO UPDATE SET
                        fail_count=excluded.fail_count,
                        cooldown_until=excluded.cooldown_until,
                        last_error=excluded.last_error""",
                   (account, gpu, count, now_ts + duration, str(reason)[:120]))
    return duration


def _max_alloc_per_hour():
    raw = os.environ.get("COLAB_HUB_MAX_ALLOC_PER_HOUR", "").strip()
    if raw:
        try:
            return max(0, int(raw))
        except ValueError:
            return DEFAULT_MAX_ALLOC_PER_HOUR
    return 0 if "PYTEST_CURRENT_TEST" in os.environ else DEFAULT_MAX_ALLOC_PER_HOUR


def _alloc_rate_limited(db, account, now_ts):
    limit = _max_alloc_per_hour()
    if db is None or limit <= 0:
        return False, 0, limit
    cutoff = now_ts - 3600.0
    db.execute("DELETE FROM alloc_attempts WHERE ts < ?", (cutoff,))
    used = int(db.execute("SELECT count(*) FROM alloc_attempts WHERE account=? AND ts >= ?",
                          (account, cutoff)).fetchone()[0])
    return used >= limit, used, limit


def _record_alloc_attempt(db, account, gpu, now_ts):
    if db is None:
        return
    with db:
        db.execute("INSERT INTO alloc_attempts (account, gpu, ts) VALUES (?, ?, ?)", (account, gpu, now_ts))


def clear_gpu_cooldown(db, account, gpu):
    with db:
        db.execute("DELETE FROM gpu_cooldowns WHERE account=? AND gpu=?", (account, gpu))


def active_cooldowns(db, *, now_ts=None):
    now_ts = time.time() if now_ts is None else now_ts
    rows = db.execute("SELECT account, gpu, fail_count, cooldown_until, last_error FROM gpu_cooldowns WHERE cooldown_until > ? ORDER BY cooldown_until DESC",
                      (now_ts,)).fetchall()
    return [
        {"account": r["account"], "gpu": r["gpu"], "fail_count": r["fail_count"],
         "remaining_sec": round(r["cooldown_until"] - now_ts, 1), "reason": r["last_error"]}
        for r in rows
    ]


def probe_session_alive(session, remote_dir=""):
    """Check whether a remote Colab session still exists (used to auto-reattach after local restart)."""
    rdir = remote_dir or f"/content/{session}"
    check_py = (
        f"from pathlib import Path\n"
        f"p = Path({rdir!r})\n"
        f"print('ALIVE' if (p / '_worker_wrapper.py').exists() or (p / 'run.rc').exists() or (p / 'worker.pid').exists() else 'READY')\n"
    )
    try:
        res = _remote_python(session, check_py)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if res.returncode == 0 and ("ALIVE" in res.stdout or "READY" in res.stdout):
        return True
    if _session_missing(res):
        return False
    return None


def _reconcile(db, *, hub_dir=None, vault=None, spawn_workers=True):
    for job in db.execute("SELECT * FROM jobs WHERE status='running' AND runner_pid IS NOT NULL").fetchall():
        if _pid_alive(job["runner_pid"]):
            continue
        if job["allocated_gpu"] != "LOCAL" and job["session"] and job["last_note"] != CANCEL_REQUESTED:
            alive = probe_session_alive(job["session"], job["remote_dir"] or "")
            if alive is True:
                with db:
                    db.execute("UPDATE jobs SET runner_pid=NULL, last_note=? WHERE id=? AND status='running'",
                               ("reattaching after local restart", job["id"]))
                    if spawn_workers and hub_dir is not None:
                        try:
                            pid = _spawn(hub_dir, vault, "_run-job", job["id"], "--reattach").pid
                        except OSError as exc:
                            db.execute("UPDATE jobs SET last_note=? WHERE id=?",
                                       (f"reattach spawn failed: {exc}", job["id"]))
                        else:
                            db.execute("UPDATE jobs SET runner_pid=? WHERE id=?", (pid, job["id"]))
                continue
            if alive is None:
                # Transient probe failure: keep running state for next tick instead of killing remote work.
                with db:
                    db.execute("UPDATE jobs SET last_note=? WHERE id=? AND status='running'",
                               ("local watcher lost; awaiting remote probe", job["id"]))
                continue
        with db:
            _finish(db, job, None, _salvaged(job), "runner exited unexpectedly")
            if job["session"] and job["allocated_gpu"] != "LOCAL":
                db.execute("UPDATE leases SET idle_since=? WHERE session=?", (RETIRING_LEASE, job["session"]))


def _allocate(job, candidates, session, *, db=None, now_ts=None, account_last_alloc=None):
    colab_tiers = [t for t in job["gpus"].split(",") if t != "LOCAL"]
    if not colab_tiers:
        return None, None, "waiting for local GPU"
    if not candidates:
        return None, None, "all accounts at capacity or below CU threshold"
    now_ts = time.time() if now_ts is None else now_ts
    default_gap = "0" if "PYTEST_CURRENT_TEST" in os.environ else "15"
    gap_sec = float(os.environ.get("COLAB_HUB_ALLOC_GAP_SEC", default_gap))
    skipped_cd = []
    for tier in colab_tiers:
        for account in candidates:
            if db is not None:
                cooled, rem, reason = is_gpu_cooled_down(db, account, tier, now_ts=now_ts)
                if cooled:
                    skipped_cd.append(f"{account}/{tier}({int(rem)}s:{reason})")
                    continue
            if account_last_alloc is not None and gap_sec > 0:
                last_t = account_last_alloc.get(account)
                if last_t is not None and (now_ts - last_t) < gap_sec:
                    skipped_cd.append(f"{account}/{tier}(stagger)")
                    continue
            limited, used, limit = _alloc_rate_limited(db, account, now_ts)
            if limited:
                skipped_cd.append(f"{account}/{tier}(rate-cap {used}/{limit}/h)")
                continue
            args = ["new", session, "--if-missing", "--cached", "--account", account,
                    "--allow-other-account", "--", "--gpu", tier]
            if bool(job["high_mem"]) if "high_mem" in job.keys() else False:
                args.append("--high-mem")
            command = f"{POOL} {shlex.join(args)}"
            _record_alloc_attempt(db, account, tier, now_ts)
            try:
                result = _pool_command(command)
                for _ in range(2):
                    if result.returncode == 75:
                        time.sleep(3)
                        result = _pool_command(command)
            except subprocess.TimeoutExpired:
                if db is not None:
                    record_gpu_failure(db, account, tier, "timeout", severe=True, now_ts=now_ts)
                skipped_cd.append(f"{account}/{tier}(timeout)")
                continue
            except OSError as exc:
                return None, None, f"allocation {tier} on {account}: {exc}"
            if result.returncode == 0:
                if account_last_alloc is not None:
                    account_last_alloc[account] = time.time()
                if db is not None:
                    clear_gpu_cooldown(db, account, tier)
                return account, tier, f"allocated {tier} on {account}"
            detail = (result.stderr or result.stdout or "").strip() or f"exit {result.returncode}"
            is_entitlement = bool(re.search(r"backend rejected accelerator|entitlement|no quota or entitlement|\b400\b", detail, re.I))
            if is_entitlement:
                if db is not None:
                    record_gpu_failure(db, account, tier, "entitlement-400", entitlement=True, now_ts=now_ts)
                skipped_cd.append(f"{account}/{tier}(entitlement-400)")
                continue
            is_503 = bool(re.search(r"\b503\b|service unavailable|timed out|overloaded", detail, re.I))
            is_412 = bool(re.search(r"\b412\b|allocation refused|precondition failed|capacity", detail, re.I))
            if result.returncode == 69 or is_503 or is_412:
                if db is not None and (is_503 or is_412):
                    record_gpu_failure(db, account, tier, "503" if is_503 else "412", severe=is_503, now_ts=now_ts)
                tag = "503" if is_503 else ("412" if is_412 else "no-gpu")
                skipped_cd.append(f"{account}/{tier}({tag})")
                continue
            return None, None, f"allocation {tier} on {account}: {detail}"
    cd_hint = f" [cooldown: {', '.join(skipped_cd[:4])}]" if skipped_cd else ""
    return None, None, f"waiting for {','.join(colab_tiers)} across {len(candidates)} account(s){cd_hint}"

def _spawn(hub_dir, vault, *args):
    cmd = [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(Path(__file__).resolve()), "--hub-dir", str(hub_dir)]
    if vault:
        cmd.extend(["--vault", str(vault)])
    log = hub_dir / "logs" / f"{args[-1]}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("ab") as stream:
        if os.name == "nt":
            base_flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
            breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000)
            try:
                return subprocess.Popen([*cmd, *args], stdin=subprocess.DEVNULL, stdout=stream,
                                        stderr=subprocess.STDOUT, creationflags=base_flags | breakaway, close_fds=True)
            except OSError:
                return subprocess.Popen([*cmd, *args], stdin=subprocess.DEVNULL, stdout=stream,
                                        stderr=subprocess.STDOUT, creationflags=base_flags, close_fds=True)
        return subprocess.Popen([*cmd, *args], stdin=subprocess.DEVNULL, stdout=stream,
                                stderr=subprocess.STDOUT, start_new_session=True)

def _stop_session(session):
    try:
        result = _pool_command(f"{POOL} stop {shlex.quote(session)}")
        if result.returncode == 0 or _session_missing(result):
            return True
        print(f"Colab stop {session} exited {result.returncode}: {result.stderr.strip()}", file=sys.stderr)
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"Colab stop {session} failed: {exc}", file=sys.stderr)
    return False

def _retire_lease(db, session):
    """Remove a failed lease from admission, retrying stop on later ticks if needed."""
    stopped = _stop_session(session)
    with db:
        if stopped:
            db.execute("DELETE FROM leases WHERE session=?", (session,))
        else:
            db.execute("UPDATE leases SET idle_since=? WHERE session=?", (RETIRING_LEASE, session))
    return stopped

def _active_by_session(db):
    return dict(db.execute("SELECT session, count(*) FROM jobs WHERE status='running' GROUP BY session"))

def _vm_counts(db):
    return Counter(account for _, account in db.execute("""SELECT COALESCE(session, id), account
        FROM jobs WHERE status='running' AND account != ?
        UNION SELECT session, account FROM leases""", (LOCAL_ACCOUNT,)))

def _maintain_leases(db, *, now_ts=None):
    now_ts = time.time() if now_ts is None else now_ts
    active = _active_by_session(db)
    released = False
    for lease in db.execute("SELECT * FROM leases").fetchall():
        session = lease["session"]
        if lease["idle_since"] == RETIRING_LEASE:
            released = _retire_lease(db, session) or released
            continue
        if active.get(session):
            db.execute("""UPDATE leases SET idle_since=NULL WHERE session=? AND idle_since>=0
                          AND EXISTS (SELECT 1 FROM jobs WHERE session=? AND status='running')""", (session, session))
            db.commit()
            continue
        idle_start = lease["idle_since"]
        if idle_start is None:
            db.execute("UPDATE leases SET idle_since=? WHERE session=? AND idle_since IS NULL", (now_ts, session))
            idle_start = now_ts
            db.commit()
        if now_ts - idle_start >= lease["idle_lease_sec"]:
            if _stop_session(session):
                db.execute("DELETE FROM leases WHERE session=?", (session,))
                released = True
        elif now_ts - lease["last_heartbeat"] >= HEARTBEAT_INTERVAL_SEC:
            alive = _keepalive_session(session)
            if alive is False:
                db.execute("DELETE FROM leases WHERE session=?", (session,))
                released = True
            elif alive:
                db.execute("UPDATE leases SET last_heartbeat=? WHERE session=?", (now_ts, session))
        db.commit()
    return released

def _find_lease(db, job, accounts):
    if job["keep_session"] == 0:
        return None, ""
    active = _active_by_session(db)
    leases = db.execute("SELECT * FROM leases").fetchall()
    leases.sort(key=lambda row: (not accounts.get(row["account"], {}).get("primary"),
                                bool(active.get(row["session"])), row["gpu"] != "H100",
                                active.get(row["session"], 0), row["session"]))
    candidate = dict(json.loads(job["workload_json"]), exclusive=bool(job["exclusive"]))
    tiers = job["gpus"].split(",")
    for lease in leases:
        gpu, session = lease["gpu"], lease["session"]
        if gpu not in tiers and not (gpu in RETAIN_TIERS and candidate.get("pack_high_gpu", True)):
            continue
        idle = lease["idle_since"]
        if idle is not None and (idle == RETIRING_LEASE or time.time() - idle >= lease["idle_lease_sec"]):
            continue
        existing = [dict(json.loads(row["workload_json"]), exclusive=bool(row["exclusive"]))
                    for row in db.execute("SELECT workload_json, exclusive FROM jobs WHERE session=? AND status='running'",
                                          (session,))]
        admits, note = evaluate_lease_packing(gpu, existing, candidate)
        if admits and existing:
            admits, note = _live_packing_headroom(candidate, probe_remote_gpu(session))
        if admits:
            return lease, note
    return None, ""

def _mark_lease_idle(db, session):
    now = time.time()
    db.execute("""UPDATE leases SET last_heartbeat=?, idle_since=CASE WHEN EXISTS
                  (SELECT 1 FROM jobs WHERE session=? AND status='running') THEN NULL ELSE ? END
                  WHERE session=? AND (idle_since IS NULL OR idle_since>=0)""", (now, session, now, session))

def _keep_gpu(job, gpu):
    if gpu == "LOCAL":
        return False
    return job["keep_session"] == 1 or (job["keep_session"] == -1 and gpu in RETAIN_TIERS)


def _try_local_allocation(db, job, live_local):
    existing = [dict(json.loads(row["workload_json"]), exclusive=bool(row["exclusive"]))
                for row in db.execute("SELECT workload_json, exclusive FROM jobs WHERE allocated_gpu='LOCAL' AND status='running'")]
    candidate = dict(json.loads(job["workload_json"]), exclusive=bool(job["exclusive"]))
    return evaluate_local_admission(existing, candidate, live_local)

def _activate(db, hub_dir, vault, job, session, account, gpu, note, spawn_workers, *, reuse=False):
    with db:
        db.execute("BEGIN IMMEDIATE")
        if reuse and not db.execute("SELECT 1 FROM leases WHERE session=? AND (idle_since IS NULL OR idle_since>=0)",
                                    (session,)).fetchone():
            return False
        changed = db.execute("""UPDATE jobs SET status='running', session=?, account=?, allocated_gpu=?,
                                started_at=?, attempts=attempts+1, last_note=? WHERE id=? AND status='queued'""",
                             (session, account, gpu, _now(), note, job["id"])).rowcount
        keep = reuse or _keep_gpu(job, gpu)
        if changed and keep:
            db.execute("""INSERT INTO leases (session, account, gpu, idle_lease_sec, created_at, last_heartbeat)
                          VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(session) DO UPDATE SET idle_since=NULL,
                          idle_lease_sec=excluded.idle_lease_sec, last_heartbeat=excluded.last_heartbeat""",
                       (session, account, gpu, job["idle_lease_sec"], _now(), time.time()))
        if changed and spawn_workers:
            try:
                pid = _spawn(hub_dir, vault, "_run-job", job["id"]).pid
            except OSError as exc:
                _finish(db, job, None, 0, f"cannot start runner: {exc}")
                if keep:
                    _mark_lease_idle(db, session)
                else:
                    changed = 0
            else:
                db.execute("UPDATE jobs SET runner_pid=? WHERE id=?", (pid, job["id"]))
    if not changed and not reuse:
        _stop_session(session)
    return bool(changed)

def _dependency_state(db, job):
    raw = str(job["depends_on"] if "depends_on" in job.keys() else "").strip()
    if not raw:
        return "ready", ""
    deps = [d.strip() for d in raw.split(",") if d.strip()]
    for dep_id in deps:
        row = db.execute("SELECT status FROM jobs WHERE id=?", (dep_id,)).fetchone()
        if row is None:
            return "blocked", f"dependency {dep_id} not found"
        st = row["status"]
        if st in {"queued", "running"}:
            return "wait", f"waiting on {dep_id} ({st})"
        if st not in {"done", "salvaged"}:
            return "blocked", f"dependency {dep_id} {st}"
    return "ready", ""


def _serialize_extra_pack(raw, repo):
    if not raw:
        return ""
    out = []
    for piece in raw.split(","):
        item = piece.strip()
        if not item:
            continue
        if "::" in item:
            src_s, dest_s = item.split("::", 1)
        elif ":" in item and not (len(item) >= 2 and item[1] == ":" and item.count(":") == 1):
            src_s, dest_s = item.rsplit(":", 1)
        else:
            src_s, dest_s = item, Path(item).name
        src_p = Path(src_s.strip()).expanduser()
        src_p = src_p.resolve() if src_p.is_absolute() else (repo / src_p).resolve()
        if not src_p.exists():
            raise ValueError(f"--extra-pack source not found: {src_s}")
        dest_rel = Path(dest_s.strip())
        if dest_rel.anchor or ".." in dest_rel.parts or not str(dest_rel).strip():
            raise ValueError(f"invalid --extra-pack destination: {dest_s}")
        out.append(f"{src_p}::{dest_rel.as_posix()}")
    return ",".join(out)


def _shell_extra_pack(serialized):
    if not serialized:
        return ""
    parts = []
    for item in serialized.split(","):
        item = item.strip()
        if not item:
            continue
        src_s, dest_s = item.split("::", 1) if "::" in item else (item, Path(item).name)
        parts.append(f"{_shell_path(Path(src_s))}::{dest_s}")
    return ",".join(parts)


def dispatch_tick(hub_dir, *, vault=None, spawn_workers=True, force_refresh=False):
    hub_dir, vault = Path(hub_dir), _resolve_vault(vault)
    with _db(hub_dir) as db, _lock(hub_dir / "dispatch.lock", wait=force_refresh) as acquired:
        if not acquired:
            return _summary(db, fetch_pool_state(hub_dir, force_live_usage=force_refresh), vault)
        _reconcile(db, hub_dir=hub_dir, vault=vault, spawn_workers=spawn_workers)
        released = _maintain_leases(db)
        queued_jobs = db.execute("SELECT * FROM jobs WHERE status='queued' ORDER BY priority DESC, created_at, rowid").fetchall()
        needs_colab = any(any(t != "LOCAL" for t in j["gpus"].split(",")) for j in queued_jobs) or bool(
            db.execute("SELECT 1 FROM jobs WHERE status='running' AND allocated_gpu!='LOCAL' UNION ALL SELECT 1 FROM leases LIMIT 1").fetchone()
        )
        if needs_colab or vault is not None:
            try:
                pool = fetch_pool_state(hub_dir, force_live_usage=force_refresh or released)
            except HUB_ERRORS:
                if needs_colab:
                    raise
                pool = {"accounts": [], "limits": {"max_per_account": 5, "max_sessions": 16}, "total": {"assignments": 0}}
        else:
            pool = {"accounts": [], "limits": {"max_per_account": 5, "max_sessions": 16}, "total": {"assignments": 0}}
        running = _vm_counts(db)
        cap = int((pool.get("limits") or {}).get("max_sessions") or 16)
        accounts = {a["name"]: a for a in pool.get("accounts") or []}
        total = _total_vms(pool, running)
        local_metrics = probe_local_gpu() if any("LOCAL" in j["gpus"].split(",") for j in queued_jobs) else None
        account_last_alloc = {}
        for job in queued_jobs:
            dep_kind, dep_note = _dependency_state(db, job)
            if dep_kind == "wait":
                with db:
                    db.execute("UPDATE jobs SET last_note=? WHERE id=? AND status='queued'", (dep_note, job["id"]))
                continue
            if dep_kind == "blocked":
                with db:
                    db.execute("UPDATE jobs SET status='failed', finished_at=?, last_note=? WHERE id=? AND status='queued'",
                               (_now(), dep_note, job["id"]))
                continue
            wait = job["max_wait_sec"]
            age = (datetime.now() - datetime.fromisoformat(job["created_at"])).total_seconds()
            if 0 < wait < age:
                with db:
                    db.execute("UPDATE jobs SET status='failed', finished_at=?, last_note=? WHERE id=? AND status='queued'",
                               (_now(), f"exceeded max_wait_sec ({wait}s)", job["id"]))
                continue
            tiers = job["gpus"].split(",")
            wants_local = "LOCAL" in tiers
            colab_tiers = [t for t in tiers if t != "LOCAL"]
            # Local-first when LOCAL is explicitly first in --gpus (or local-only).
            if wants_local and tiers[0] == "LOCAL":
                admits, lnote = _try_local_allocation(db, job, local_metrics)
                if admits and _activate(db, hub_dir, vault, job, LOCAL_SESSION, LOCAL_ACCOUNT, "LOCAL",
                                        lnote, spawn_workers):
                    local_metrics = probe_local_gpu()
                    continue
                if not colab_tiers:
                    with db:
                        db.execute("UPDATE jobs SET attempts=attempts+1, last_note=? WHERE id=? AND status='queued'",
                                   (lnote, job["id"]))
                    continue
            if colab_tiers:
                lease, note = _find_lease(db, job, accounts)
                if lease and _activate(db, hub_dir, vault, job, lease["session"], lease["account"], lease["gpu"],
                                       note, spawn_workers, reuse=True):
                    continue
                if total < cap:
                    candidates = rank_accounts(pool, hub_running_counts=running, strategy=job["strategy"])
                    name = re.sub(r"[^A-Za-z0-9_]+", "_", job["name"])[:16]
                    session = job["session"] or f"hub_{name}_{job['id'][-6:]}"
                    account, gpu, note = _allocate(job, candidates, session, db=db, account_last_alloc=account_last_alloc)
                    if account and _activate(db, hub_dir, vault, job, session, account, gpu, note, spawn_workers):
                        running[account] = _vm_count(accounts[account], running) + 1
                        total += 1
                        continue
                else:
                    note = f"global session cap {cap} reached"
            else:
                note = "waiting for local GPU"
            # Fallback to local GPU if LOCAL was listed after Colab tiers (e.g. H100,A100,LOCAL).
            if wants_local and tiers[0] != "LOCAL":
                admits, lnote = _try_local_allocation(db, job, local_metrics)
                if admits and _activate(db, hub_dir, vault, job, LOCAL_SESSION, LOCAL_ACCOUNT, "LOCAL",
                                        lnote, spawn_workers):
                    local_metrics = probe_local_gpu()
                    continue
                note = f"{note}; {lnote}"
            with db:
                db.execute("UPDATE jobs SET attempts=attempts+1, last_note=? WHERE id=? AND status='queued'",
                           (note, job["id"]))
        return _summary(db, pool, vault, running=running, total=total)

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


def _summary(db, pool, vault, *, running=None, total=0):
    jobs = [dict(j) for j in db.execute(
        """SELECT * FROM jobs ORDER BY CASE status WHEN 'running' THEN 0 WHEN 'queued' THEN 1 ELSE 2 END,
           CASE WHEN status='queued' THEN priority END DESC,
           CASE WHEN status='queued' THEN created_at END, finished_at DESC, rowid""")]
    counts = Counter(j["status"] for j in jobs)
    if running is None:
        running = _vm_counts(db)
    active = max(total, _total_vms(pool, running))
    active_jobs = Counter(j["session"] for j in jobs if j["status"] == "running")
    leases = [dict(row, active_jobs=active_jobs[row["session"]])
              for row in db.execute("SELECT * FROM leases ORDER BY account, session")]
    cooldowns = active_cooldowns(db)
    unmanaged = _unmanaged_vms(pool, jobs, leases)
    orphans = [dict(o) for o in (pool.get("orphans") or []) if isinstance(o, dict)]
    state = dict(pool=pool, jobs=jobs, queued=counts["queued"], running=counts["running"],
                 active=active, leases=leases, cooldowns=cooldowns, unmanaged_vms=unmanaged, orphans=orphans)
    if vault:
        render_board(vault, state, running)
    return state

def render_board(vault, state, running):
    pool = state["pool"]
    accounts = pool.get("accounts") or []
    cap = int((pool.get("limits") or {}).get("max_per_account") or 5)
    balances = [float(a["balance"]) for a in accounts if a.get("balance") is not None]
    total_cu = round(sum(balances), 2) if balances else None
    quota = f"`{total_cu:.2f} CU`" if total_cu is not None else "—"
    now_str = _now()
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
    local_live = probe_local_gpu()
    local_running = [j for j in state["jobs"] if j["status"] == "running" and j.get("allocated_gpu") == "LOCAL"]
    local_queued = [j for j in state["jobs"] if j["status"] == "queued" and "LOCAL" in str(j.get("gpus", "")).split(",")]
    local_gpu_state = None
    if local_live or local_running or local_queued:
        util = float((local_live or {}).get("gpu_util", 0.0))
        used = float((local_live or {}).get("mem_used_mib", 0.0))
        lstatus = "running" if local_running else ("busy" if (util > LOCAL_IDLE_MAX_UTIL or used > LOCAL_IDLE_MAX_MEM_MIB) else "idle")
        local_gpu_state = {
            "name": (local_live or {}).get("name", "Local GPU"),
            "status": lstatus,
            "util_pct": util,
            "mem_used_mib": used,
            "mem_total_mib": float((local_live or {}).get("mem_total_mib", 0.0)),
            "temp_c": float((local_live or {}).get("temp_c", 0.0)),
            "active_job": f"{local_running[0]['project']}/{local_running[0]['name']}" if local_running else "",
            "queued": len(local_queued),
        }
    state_json = {
        "updated": now_str, "total_cu": total_cu, "active_vms": state["active"], "queued": state["queued"],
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

def _run_job(hub_dir, vault, job_id, *, reattach=False):
    with _db(hub_dir) as db:
        claimed = db.execute("""UPDATE jobs SET runner_pid=? WHERE id=? AND status='running'
                               AND (runner_pid IS NULL OR runner_pid=?)""",
                             (os.getpid(), job_id, os.getpid())).rowcount
        if not claimed:
            return 0
        job = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        leased = _keep_gpu(job, job["allocated_gpu"]) or bool(
            db.execute("SELECT 1 FROM leases WHERE session=?", (job["session"],)).fetchone())
        remote_dir = job["remote_dir"] or (f"/content/{job['session']}/jobs/{job_id}" if leased else f"/content/{job['session']}")
        if job["remote_dir"] != remote_dir:
            db.execute("UPDATE jobs SET remote_dir=? WHERE id=?", (remote_dir, job_id))
    if job["allocated_gpu"] == "LOCAL":
        return _run_local_job(hub_dir, vault, job)
    if reattach:
        args = ["bash", _shell_path(HERE / "colab_runner.sh"), "--reattach",
                "--out-dir", _shell_path(Path(job["out_dir"])),
                "--session", job["session"], "--account", job["account"],
                "--timeout", str(job["timeout_sec"]), "--notify-label", job["name"],
                "--remote-dir", remote_dir]
        if leased:
            args.extend(["--keep-session", "--adopt-session"])
    else:
        args = ["bash", _shell_path(HERE / "colab_runner.sh"), "--repo-root", _shell_path(Path(job["repo_root"])),
                "--script", job["script"], "--pack", job["pack"], "--out-dir", _shell_path(Path(job["out_dir"])),
                "--session", job["session"], "--account", job["account"], "--gpu", job["allocated_gpu"],
                "--strict-gpu", "--no-smoke", "--timeout", str(job["timeout_sec"]), "--notify-label", job["name"]]
        if leased:
            args.extend(["--keep-session", "--adopt-session", "--remote-dir", remote_dir])
        if bool(job["high_mem"]) if "high_mem" in job.keys() else False:
            args.append("--high-mem")
        extra_pack_val = _shell_extra_pack(job["extra_pack"] if "extra_pack" in job.keys() else "")
        if extra_pack_val:
            args.extend(["--extra-pack", extra_pack_val])
        setup_cmd_val = job["setup_cmd"] if "setup_cmd" in job.keys() else ""
        if setup_cmd_val:
            args.extend(["--setup-cmd", setup_cmd_val])
        for flag, key in (("--data-files", "data_files"), ("--pip", "pip_packages"), ("--script-args", "script_args")):
            if job[key]:
                args.extend([flag, job[key]])
    log = hub_dir / "logs" / f"{job_id}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("ab") as stream:
        try:
            proc = subprocess.Popen(_bash("exec " + shlex.join(args)), stdin=subprocess.DEVNULL,
                                    stdout=stream, stderr=subprocess.STDOUT)
            previous = signal.signal(signal.SIGTERM, lambda *_: proc.terminate()) if os.name != "nt" else None
            try:
                rc = proc.wait()
            finally:
                if previous is not None:
                    signal.signal(signal.SIGTERM, previous)
            note = f"runner exited {rc}"
        except OSError as exc:
            rc, note = 1, f"cannot launch Colab runner: {exc}"
            stream.write((note + "\n").encode("utf-8"))
    if rc in SIGNAL_DETACH_CODES:
        # Local signal/server restart detached watcher; keep remote VM alive for auto-reattach.
        with _db(hub_dir) as db:
            with db:
                db.execute("UPDATE jobs SET runner_pid=NULL, last_note=? WHERE id=? AND status='running'",
                           (f"detached by local signal ({rc}); awaiting reattach", job_id))
        return rc
    if rc and not leased:
        _stop_session(job["session"])  # Also release VMs when the runner aborts before adopting them.
    fatal_lease = leased and (rc < 0 or rc >= 125)
    with _db(hub_dir) as db:
        with db:
            db.execute("BEGIN IMMEDIATE")
            final_status = _finish(db, job, rc, _salvaged(job), note)
            if fatal_lease:
                db.execute("UPDATE leases SET idle_since=? WHERE session=?", (RETIRING_LEASE, job["session"]))
            elif leased:
                _mark_lease_idle(db, job["session"])
    _notify_completion(dict(job), final_status, rc, note)
    try:
        dispatch_tick(hub_dir, vault=vault, force_refresh=True)
    except HUB_ERRORS as exc:
        print(f"Colab backfill failed: {exc}", file=sys.stderr)
    return rc


def _run_local_job(hub_dir, vault, job):
    repo_root = Path(job["repo_root"])
    out_dir = Path(job["out_dir"])
    out_dir.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(repo_root / job["script"])]
    if job["script_args"]:
        cmd.extend(shlex.split(job["script_args"]))
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONUNBUFFERED="1", RDS_OUT_DIR=str(out_dir))
    log = hub_dir / "logs" / f"{job['id']}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("ab") as stream:
        try:
            proc = subprocess.Popen(cmd, cwd=repo_root, env=env, stdin=subprocess.DEVNULL,
                                    stdout=stream, stderr=subprocess.STDOUT)
            previous = signal.signal(signal.SIGTERM, lambda *_: proc.terminate()) if os.name != "nt" else None
            try:
                rc = proc.wait(timeout=job["timeout_sec"] or None)
            except subprocess.TimeoutExpired:
                proc.terminate()
                rc = 124
            finally:
                if previous is not None:
                    signal.signal(signal.SIGTERM, previous)
            note = f"local exited {rc}"
        except OSError as exc:
            rc, note = 1, f"cannot launch local job: {exc}"
            stream.write((note + "\n").encode("utf-8"))
    with _db(hub_dir) as db:
        with db:
            db.execute("BEGIN IMMEDIATE")
            final_status = _finish(db, job, rc, 0, note)
    _notify_completion(dict(job), final_status, rc, note)
    try:
        dispatch_tick(hub_dir, vault=vault)
    except HUB_ERRORS as exc:
        print(f"Local hub backfill failed: {exc}", file=sys.stderr)
    return rc

def _resolve_vault(vault):
    raw = vault or rds_profile.profile_str("vault", "")
    return Path(raw).expanduser().resolve() if raw else None

def _status(hub_dir, vault, *, refresh=False):
    with _db(hub_dir) as db, _lock(hub_dir / "dispatch.lock") as acquired:
        if acquired:
            _reconcile(db, hub_dir=hub_dir, vault=vault, spawn_workers=False)
        pool = fetch_pool_state(hub_dir, force_live_usage=True) if refresh else fetch_pool_state(hub_dir)
        return _summary(db, pool, vault)


def _attach(args, hub_dir, vault):
    if args.gpu not in (GPUS - {"LOCAL"}):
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
                        args.timeout, args.session, args.account, args.gpu, _now(), _now(),
                        keep_session, args.idle_lease_sec, rdir))
            if keep_session:
                db.execute("""INSERT INTO leases (session, account, gpu, idle_lease_sec, created_at, last_heartbeat)
                              VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(session) DO UPDATE SET idle_since=NULL,
                              last_heartbeat=excluded.last_heartbeat""",
                           (args.session, args.account, args.gpu, args.idle_lease_sec, _now(), time.time()))
            if not args.no_spawn:
                pid = _spawn(hub_dir, vault, "_run-job", job_id, "--reattach").pid
                db.execute("UPDATE jobs SET runner_pid=? WHERE id=?", (pid, job_id))
        job = dict(db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())
    print(json.dumps(job, ensure_ascii=False) if args.json else
          f"ATTACHED {job_id} session={args.session} account={args.account} gpu={args.gpu}")
    return 0

def _daemon_alive(pid_file):
    try:
        return _pid_alive(int(pid_file.read_text(encoding="ascii")))
    except FileNotFoundError:
        return False
    except ValueError as exc:
        print(f"Invalid daemon PID file: {exc}", file=sys.stderr)
        return False

def _daemon_watch_mtimes():
    files = (Path(__file__).resolve(), HERE / "command_center.py", HERE / "vault_html.py")
    snap = {}
    for p in files:
        try:
            snap[str(p)] = p.stat().st_mtime_ns
        except OSError:
            snap[str(p)] = 0
    return snap


def _daemon(hub_dir, vault, tick_sec, idle_exit):
    if tick_sec <= 0 or idle_exit < 0:
        raise ValueError("--tick-sec must be positive and --idle-exit nonnegative")
    hub_dir.mkdir(parents=True, exist_ok=True)
    pid_file = hub_dir / "daemon.pid"
    boot_mtimes = _daemon_watch_mtimes()
    reload_needed = False
    with _lock(hub_dir / "daemon.lock") as acquired:
        if not acquired or _daemon_alive(pid_file):
            return 0
        _write_atomic(pid_file, str(os.getpid()))
        idle_since = None
        try:
            while True:
                try:
                    state = dispatch_tick(hub_dir, vault=vault)
                    now = time.monotonic()
                    if state["queued"] or state["running"] or state["leases"]:
                        idle_since = None
                    else:
                        idle_since = now if idle_since is None else idle_since
                        if now - idle_since >= idle_exit:
                            return 0
                except HUB_ERRORS as exc:
                    print(f"Colab hub tick failed: {exc}", file=sys.stderr)
                    idle_since = None
                if _daemon_watch_mtimes() != boot_mtimes:
                    reload_needed = True
                    break
                time.sleep(tick_sec)
        finally:
            pid_file.unlink(missing_ok=True)
    if reload_needed:
        _spawn(hub_dir, vault, "daemon", "--tick-sec", str(tick_sec), "--idle-exit", str(idle_exit))
    return 0

def _cancel(hub_dir, vault, job_id):
    with _db(hub_dir) as db, _lock(hub_dir / "dispatch.lock", wait=True):
        db.execute("BEGIN IMMEDIATE")
        job = db.execute("SELECT status, runner_pid, session FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not job or job["status"] not in {"queued", "running"}:
            raise ValueError(f"job is not queued or running: {job_id}")
        leased = bool(db.execute("SELECT 1 FROM leases WHERE session=?", (job["session"],)).fetchone())
        alive = _pid_alive(job["runner_pid"])
        if alive:
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(job["runner_pid"]), "/T", "/F"], check=True)
            else:
                os.kill(job["runner_pid"], signal.SIGTERM)
        if leased and alive and os.name != "nt":
            db.execute("UPDATE jobs SET last_note=? WHERE id=?", (CANCEL_REQUESTED, job_id))
        else:
            db.execute("UPDATE jobs SET status='cancelled', finished_at=?, last_note='cancelled by user' WHERE id=?",
                       (_now(), job_id))
            if leased and not job["runner_pid"]:
                _mark_lease_idle(db, job["session"])
            db.commit()
            if leased and job["runner_pid"]:
                _retire_lease(db, job["session"])
            elif job["status"] == "running" and (not alive or os.name == "nt"):
                _stop_session(job["session"])
    if vault:
        _status(hub_dir, vault)
    return 0

def _release(hub_dir, vault, session, *, force):
    with _db(hub_dir) as db, _lock(hub_dir / "dispatch.lock") as acquired:
        if not acquired:
            raise RuntimeError("Colab dispatch is busy; retry release")
        _reconcile(db)
        active = _active_by_session(db)
        leases = db.execute("SELECT session FROM leases WHERE ? IS NULL OR session=? ORDER BY session",
                            (session, session)).fetchall()
        if session is not None and not leases:
            raise ValueError(f"unknown lease: {session}")
        rc = 0
        for (name,) in leases:
            if active.get(name) and not force:
                print(f"Lease {name} has running jobs; use --force to release it", file=sys.stderr)
                rc = 1
            elif _stop_session(name):
                with db:
                    db.execute("DELETE FROM leases WHERE session=?", (name,))
                    if force:
                        db.execute("""UPDATE jobs SET status='failed', finished_at=?, last_note=?
                                      WHERE session=? AND status='running'""",
                                   (_now(), "lease forcibly released", name))
                print(f"Released {name}")
            else:
                rc = 1
    if vault:
        _status(hub_dir, vault, refresh=True)
    return rc

def _submit(args, hub_dir, vault):
    repo = args.repo_root.expanduser().resolve()
    raw_script = args.script
    if ".." in raw_script.parts:
        raise ValueError("--script must be relative to --repo-root")
    if raw_script.is_absolute() or raw_script.anchor:
        resolved_script = raw_script.expanduser().resolve()
        if not resolved_script.is_relative_to(repo):
            raise ValueError("--script must be relative to --repo-root")
        script = resolved_script.relative_to(repo).as_posix()
    else:
        script = raw_script.as_posix()
    pack = args.pack or script
    if os.name == "nt":
        pack, args.data_files = pack.replace("\\", "/"), args.data_files.replace("\\", "/")
    tiers = [tier.strip() for tier in args.gpus.split(",")]
    if any(tier not in GPUS for tier in tiers) or args.timeout < 0:
        raise ValueError("invalid --gpus or --timeout")
    if args.smoke:
        try:
            smoke = runpy.run_path(str(HERE / "torch_guard.py"))["run_isolated_smoke"]
            smoke(script, repo_root=repo, pack_paths=[pack], smoke_args=shlex.split(args.smoke_args),
                  expect_ckpt=args.expect_ckpt, expect_json=args.expect_json)
        except (OSError, RuntimeError, ValueError) as exc:
            print(f"smoke failed: {exc}", file=sys.stderr)
            return 2
    workload = build_workload_profile(args)
    extra_pack_serialized = _serialize_extra_pack(args.extra_pack, repo)
    depends_on = ",".join(d.strip() for d in (args.after or "").split(",") if d.strip())
    if depends_on:
        with _db(hub_dir) as db:
            for dep_id in depends_on.split(","):
                if not db.execute("SELECT 1 FROM jobs WHERE id=?", (dep_id,)).fetchone():
                    raise ValueError(f"--after dependency job not found: {dep_id}")
    keep_session = -1 if args.keep_gpu is None else int(args.keep_gpu)
    job_id = f"job_{datetime.now():%Y%m%d_%H%M%S}_{uuid4().hex[:6]}"
    with _db(hub_dir) as db:
        db.execute("""INSERT INTO jobs (id, name, project, repo_root, script, pack, data_files, pip_packages,
                      script_args, out_dir, gpus, strategy, priority, timeout_sec, max_wait_sec, status, created_at,
                      keep_session, idle_lease_sec, exclusive, workload_json, high_mem, extra_pack, setup_cmd, depends_on)
                      VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                   (job_id, args.name or args.script.stem, args.project or repo.name, str(repo), script, pack,
                    args.data_files, args.pip, args.script_args, str(args.out_dir.expanduser().resolve()),
                    ",".join(tiers), args.strategy, args.priority, args.timeout, args.max_wait_sec, _now(),
                    keep_session, args.idle_lease_sec, int(args.exclusive), json.dumps(workload), int(bool(args.high_mem)),
                    extra_pack_serialized, args.setup_cmd, depends_on))
    if not args.no_dispatch:
        try:
            dispatch_tick(hub_dir, vault=vault)
        except HUB_ERRORS as exc:
            print(f"Queued {job_id}; initial dispatch failed: {exc}", file=sys.stderr)
        with _db(hub_dir) as db:
            pending = db.execute("SELECT 1 FROM jobs WHERE status='queued' UNION ALL SELECT 1 FROM leases LIMIT 1").fetchone()
        if pending and not args.no_daemon and not _daemon_alive(hub_dir / "daemon.pid"):
            _spawn(hub_dir, vault, "daemon")
    with _db(hub_dir) as db:
        job = dict(db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())
    print(json.dumps(job, ensure_ascii=False) if args.json else
          f"SUBMITTED {job_id} status={job['status']} account={job['account'] or '-'} gpu={job['allocated_gpu'] or job['gpus']}")
    return 0

def _warm(args, hub_dir, vault):
    tiers = [t.strip() for t in args.gpus.split(",") if t.strip()]
    if not tiers or any(t not in (GPUS - {"LOCAL"}) for t in tiers):
        raise ValueError(f"invalid --gpus for warm lease: {args.gpus}")
    if args.idle_lease_sec <= 0:
        raise ValueError("--idle-lease-sec must be positive")
    with _db(hub_dir) as db, _lock(hub_dir / "dispatch.lock", wait=True):
        pool = fetch_pool_state(hub_dir)
        running = _vm_counts(db)
        cap = int((pool.get("limits") or {}).get("max_sessions") or 16)
        if _total_vms(pool, running) >= cap:
            raise RuntimeError(f"global session cap {cap} reached")
        candidates = rank_accounts(pool, hub_running_counts=running, strategy=args.strategy)
        if args.account:
            candidates = [a for a in candidates if a == args.account]
        session = args.session or f"hub_warm_{tiers[0].lower()}_{uuid4().hex[:6]}"
        pseudo_job = {"gpus": ",".join(tiers), "high_mem": int(bool(args.high_mem))}
        account, gpu, note = _allocate(pseudo_job, candidates, session, db=db)
        if not account:
            print(json.dumps({"status": "unavailable", "note": note}, ensure_ascii=False) if args.json else f"WARM UNAVAILABLE: {note}")
            return 1
        now_ts = time.time()
        with db:
            db.execute("""INSERT INTO leases (session, account, gpu, idle_lease_sec, created_at, idle_since, last_heartbeat)
                          VALUES (?, ?, ?, ?, ?, ?, ?)
                          ON CONFLICT(session) DO UPDATE SET account=excluded.account, gpu=excluded.gpu,
                          idle_lease_sec=excluded.idle_lease_sec, idle_since=excluded.idle_since,
                          last_heartbeat=excluded.last_heartbeat""",
                       (session, account, gpu, args.idle_lease_sec, _now(), now_ts, now_ts))
        if not args.no_daemon and not _daemon_alive(hub_dir / "daemon.pid"):
            _spawn(hub_dir, vault, "daemon")
        payload = {"status": "warm", "session": session, "account": account, "gpu": gpu,
                   "idle_lease_sec": args.idle_lease_sec, "note": note}
    if vault:
        _status(hub_dir, vault)
    print(json.dumps(payload, ensure_ascii=False) if args.json else
          f"WARMED {session} account={account} gpu={gpu} idle_lease={args.idle_lease_sec}s")
    return 0


def _estimate(args, hub_dir):
    gpu = args.gpu.strip().upper()
    if gpu not in CU_RATES:
        raise ValueError(f"unknown --gpu tier: {args.gpu}")
    if args.hours < 0 or args.jobs <= 0:
        raise ValueError("--hours must be non-negative and --jobs positive")
    rate = CU_RATES[gpu]
    per_job = round(rate * args.hours, 2)
    total_est = round(per_job * args.jobs, 2)
    total_bal = None
    cache = hub_dir / "pool_cache.json"
    if cache.is_file():
        try:
            pool = json.loads(cache.read_text(encoding="utf-8"))
            bals = [float(a["balance"]) for a in pool.get("accounts") or [] if a.get("balance") is not None]
            if bals:
                total_bal = round(sum(bals), 2)
        except (OSError, ValueError):
            pass
    pct = round(100.0 * total_est / total_bal, 2) if (total_bal and total_bal > 0) else None
    payload = {
        "gpu": gpu, "cu_per_hour": rate, "hours": args.hours, "jobs": args.jobs,
        "per_job_cu": per_job, "total_cu": total_est, "pool_balance_cu": total_bal, "pct_of_balance": pct,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False))
    else:
        bal_str = f" / balance {total_bal:.2f} CU ({pct:.1f}%)" if total_bal is not None and pct is not None else ""
        print(f"ESTIMATE {args.jobs}x {gpu} @ {args.hours:g}h (~{rate:g} CU/h) = {total_est:.2f} CU{bal_str}")
    return 0


def _install_daemon(args, hub_dir, vault):
    py = sys.executable.replace("python.exe", "pythonw.exe") if os.name == "nt" else sys.executable
    if os.name == "nt" and not Path(py).is_file():
        py = sys.executable
    inner = [py, "-E", "-s", "-X", "utf8", "-B", str(Path(__file__).resolve()),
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
    res = subprocess.run(cmd, capture_output=True, text=True, encoding="mbcs", errors="replace", check=False)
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
    submit.add_argument("--smoke", action=argparse.BooleanOptionalAction, default=True)
    submit.add_argument("--smoke-args", default="--smoke")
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
    root = (getattr(args, "hub_dir", None) or os.environ.get("COLAB_HUB_DIR")
            or rds_profile.profile_str("colab_hub_dir", "") or Path.home() / ".colab-hub")
    hub_dir = Path(root).expanduser().resolve()
    vault = _resolve_vault(getattr(args, "vault", None))
    try:
        if args.command == "submit":
            return _submit(args, hub_dir, vault)
        if args.command == "attach":
            return _attach(args, hub_dir, vault)
        if args.command == "warm":
            return _warm(args, hub_dir, vault)
        if args.command == "estimate":
            return _estimate(args, hub_dir)
        if args.command == "install-daemon":
            return _install_daemon(args, hub_dir, vault)
        if args.command == "daemon":
            return _daemon(hub_dir, vault, args.tick_sec, args.idle_exit)
        if args.command == "release":
            return _release(hub_dir, vault, args.session, force=args.force)
        if args.command in {"logs", "cancel", "_run-job"}:
            if not re.fullmatch(r"[A-Za-z0-9_-]+", args.job_id):
                raise ValueError("invalid job id")
            if args.command == "cancel":
                return _cancel(hub_dir, vault, args.job_id)
            if args.command == "_run-job":
                return _run_job(hub_dir, vault, args.job_id, reattach=args.reattach)
            with (hub_dir / "logs" / f"{args.job_id}.log").open(encoding="utf-8", errors="replace") as log:
                print("".join(deque(log, maxlen=max(0, args.tail))), end="")
            return 0
        if args.command == "tick":
            state = dispatch_tick(hub_dir, vault=vault, spawn_workers=not args.no_spawn)
        else:
            state = _status(hub_dir, vault, refresh=args.refresh_usage)
            state["jobs"] = [j for j in state["jobs"] if not args.project or j["project"] == args.project][:max(0, args.limit)]
        if args.json:
            print(json.dumps(state, ensure_ascii=False))
        else:
            print(f"Colab active={state['active']} running={state['running']} queued={state['queued']}")
            for a in state["pool"].get("accounts") or []:
                print(f"{a['name']}  {a.get('balance')} CU")
            for vm in state.get("unmanaged_vms") or []:
                ep = f"  endpoint={vm['endpoint']}" if vm.get("endpoint") else ""
                print(f"unmanaged  {vm['session']}  account={vm['account']}  gpu={vm['gpu']}{ep}")
            for orp in state.get("orphans") or []:
                print(f"orphan  {orp.get('endpoint', '?')}  account={orp.get('account', '?')}  gpu={str(orp.get('hardware', '')).upper()}  (reap via colab-pool reap)")
            for job in state["jobs"]:
                print(f"{job['id']}  {job['project']}/{job['name']}  {job['status']}  {job['last_note']}")
        return 0
    except HUB_ERRORS as exc:
        print(f"Colab hub: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
