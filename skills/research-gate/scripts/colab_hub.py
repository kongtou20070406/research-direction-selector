"""Queue Colab jobs across projects and allocate pooled GPUs in priority order."""

from __future__ import annotations

import argparse
import base64
from collections import Counter, deque
from contextlib import closing, contextmanager
from dataclasses import asdict
from datetime import datetime
import errno
import hashlib
import json
import math
import os
from pathlib import Path
import random
import re
import runpy
import shlex
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from uuid import uuid4

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2] / "scripts"))
import rds_profile  # noqa: E402

if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
from colab_hub_planning import (  # noqa: E402
    CU_RATES, DEFAULT_IDLE_LEASE_SEC, GPU_LIMITS, LOCAL_IDLE_MAX_MEM_MIB, LOCAL_IDLE_MAX_UTIL,
    LOCAL_MAX_TEMP_C, LOCAL_VRAM_RESERVE_MIB, PROOFLINE_FIELDS, RETAIN_TIERS, STRATEGIES,
    _estimate, _live_packing_headroom, _load_proofline, _proofline_gpu_for_tier,
    _serialize_extra_pack, _shell_extra_pack, _shell_path, _to_wsl_path, _vm_count,
    _workload_vram, build_workload_profile, evaluate_lease_packing, evaluate_local_admission,
    rank_accounts,
)
from colab_hub_board import (  # noqa: E402
    BOARD, RETIRING_LEASE, _install_daemon as _install_daemon_impl, _notify_completion,
    _parser, _total_vms, _unmanaged_vms, _write_atomic, render_board as _render_board_impl,
)

def render_board(vault, state, running, *, render_dashboard=True):
    return _render_board_impl(vault, state, running, now_fn=_now, probe_local_fn=probe_local_gpu,
                              render_dashboard=render_dashboard)

def _install_daemon(args, hub_dir, vault):
    return _install_daemon_impl(args, hub_dir, vault, script_path=Path(__file__).resolve())
HUB_ERRORS = (OSError, ValueError, RuntimeError, subprocess.SubprocessError, sqlite3.Error)
_WIN_KW = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
GPUS = {"H100", "A100", "G4", "L4", "T4", "LOCAL"}
LOCAL_ACCOUNT = "local"
LOCAL_SESSION = "local_gpu"
HEARTBEAT_INTERVAL_SEC = 480
ALLOC_TIMEOUT_SEC = int(os.environ.get("COLAB_HUB_ALLOC_TIMEOUT_SEC", "120"))
COOLDOWN_SEVERE_BASE_SEC = 300
COOLDOWN_NOGPU_BASE_SEC = 120
COOLDOWN_ENTITLEMENT_SEC = 21600
DEFAULT_MAX_ALLOC_PER_HOUR = 24
DEFAULT_MAX_PACK_MB = 50.0
_PACK_IGNORE_DIRS = {"__pycache__", ".git", ".pytest_cache", ".mypy_cache"}
SIGNAL_DETACH_CODES = {129, 130, 143}
POLL_DETACH_CODE = 75
RECOVERY_DETACH_CODE = 76
UNACKED_DETACH_CODES = (*sorted(SIGNAL_DETACH_CODES), POLL_DETACH_CODE, RECOVERY_DETACH_CODE)
CANCEL_REQUESTED = "cancellation requested"
ORPHAN_GRACE_SEC = 300.0
_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[A-Za-z]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_RICH_BOX_RE = re.compile(r"[\u2500-\u257f]+")


def _strip_ansi(text: str | None) -> str:
    return _ANSI_ESCAPE_RE.sub("", text or "")


def _clean_cli_text(text: str | None) -> str:
    return " ".join(_RICH_BOX_RE.sub(" ", _strip_ansi(text)).split())


def _timestamp_age_sec(raw_ts: str | None, *, now_ts: float | None = None) -> float | None:
    s = str(raw_ts or "").strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        ts_epoch = dt.timestamp()
    except (ValueError, OSError, OverflowError):
        return None
    ref = time.time() if now_ts is None else float(now_ts)
    return max(0.0, ref - ts_epoch)


def _job_age_sec(job, *, now_ts: float | None = None) -> float:
    keys = set(job.keys())
    raw = (job["started_at"] if "started_at" in keys and job["started_at"] else None) or (
        job["created_at"] if "created_at" in keys else None
    )
    age = _timestamp_age_sec(raw, now_ts=now_ts)
    return 0.0 if age is None else age


def _extract_pool_sessions(entries) -> set[str]:
    names: set[str] = set()
    if isinstance(entries, list):
        for item in entries:
            if isinstance(item, str) and item.strip():
                names.add(item.strip())
            elif isinstance(item, dict):
                val = str(item.get("name") or item.get("session") or "").strip()
                if val:
                    names.add(val)
    elif isinstance(entries, dict):
        for k, v in entries.items():
            if isinstance(v, list):
                names.update(_extract_pool_sessions(v))
            elif isinstance(v, dict):
                val = str(v.get("name") or v.get("session") or k or "").strip()
                if val:
                    names.add(val)
    return names


def _pool_inspection_complete(pool: dict | None, account: str | None = None) -> bool:
    if not isinstance(pool, dict):
        return False
    si = pool.get("server_inspection")
    if not isinstance(si, dict) or si.get("complete") is not True:
        return False
    errs = si.get("errors")
    if isinstance(errs, dict) and account and account in errs:
        return False
    inspected_accounts = si.get("accounts")
    if isinstance(inspected_accounts, list) and inspected_accounts and account:
        if account not in inspected_accounts:
            return False
    return True


def _session_absent_from_complete_pool(pool: dict | None, session: str | None, account: str | None = None) -> bool:
    sess = str(session or "").strip()
    if not sess or not _pool_inspection_complete(pool, account):
        return False
    live_sessions = _extract_pool_sessions(pool.get("sessions")) | _extract_pool_sessions(pool.get("server"))
    return sess not in live_sessions


class _PyBoolOps:
    """Boolean algebra carrier shared between live runtime guards and Z3 symbolic proofs."""

    @staticmethod
    def and_(*xs):
        return all(xs)

    @staticmethod
    def or_(*xs):
        return any(xs)

    @staticmethod
    def not_(x):
        return not x

    @staticmethod
    def eq(a, b):
        return a == b

    @staticmethod
    def ne(a, b):
        return a != b

    @staticmethod
    def lt(a, b):
        return a < b

    @staticmethod
    def ge(a, b):
        return a >= b


def guard_session_stop_or_retire(*, other_running, force=False, ops=_PyBoolOps):
    """I1 guard: never stop a VM or retire a lease while a co-packed sibling job is running (unless --force)."""
    return ops.or_(ops.not_(other_running), force)


def decide_run_job_session_action(
    *, leased, rc, has_session, is_ephemeral, in_retain_tiers, has_chain_dep, other_running, ops=_PyBoolOps
):
    """Multi-branch post-job session/lease transition shared by _run_job and Z3 verification."""
    can_stop = guard_session_stop_or_retire(other_running=other_running, ops=ops)
    fatal_lease = ops.and_(leased, ops.or_(ops.lt(rc, 0), ops.ge(rc, 125)))
    retire_fatal = ops.and_(fatal_lease, can_stop)
    retire_ephemeral = ops.and_(
        leased,
        ops.not_(retire_fatal),
        is_ephemeral,
        ops.not_(in_retain_tiers),
        can_stop,
        ops.not_(has_chain_dep),
    )
    mark_idle = ops.and_(leased, ops.not_(retire_fatal), ops.not_(retire_ephemeral))
    stop_nonleased = ops.and_(ops.not_(leased), ops.ne(rc, 0), has_session, can_stop)
    return {
        "retire_fatal": retire_fatal,
        "retire_ephemeral": retire_ephemeral,
        "mark_idle": mark_idle,
        "stop_nonleased": stop_nonleased,
    }


def decide_cancel_session_action(
    *, leased, job_was_running, is_local, alive, is_windows, had_watcher_or_reattach, other_running, ops=_PyBoolOps
):
    """Multi-branch cancel session/lease transition shared by _cancel and Z3 verification."""
    can_stop = guard_session_stop_or_retire(other_running=other_running, ops=ops)
    defer_signal = ops.and_(leased, alive, ops.not_(is_windows), can_stop)
    immediate = ops.not_(defer_signal)
    kill_remote_pg = ops.and_(immediate, leased, ops.not_(can_stop), ops.not_(is_local))
    mark_idle = ops.and_(immediate, leased, can_stop, ops.not_(had_watcher_or_reattach))
    retire_lease = ops.and_(immediate, leased, can_stop, had_watcher_or_reattach)
    stop_nonleased = ops.and_(
        immediate,
        ops.not_(leased),
        job_was_running,
        ops.not_(is_local),
        can_stop,
        ops.or_(ops.not_(alive), is_windows),
    )
    return {
        "defer_signal": defer_signal,
        "kill_remote_pg": kill_remote_pg,
        "mark_idle": mark_idle,
        "retire_lease": retire_lease,
        "stop_nonleased": stop_nonleased,
    }


def is_unacked_detach_rc(rc, *, ops=_PyBoolOps):
    """I2 classifier: watcher exit codes whose remote worker/artifacts are still unacknowledged."""
    return ops.or_(*(ops.eq(rc, code) for code in UNACKED_DETACH_CODES))


def guard_reconcile_preserves_remote(
    *, is_status_query, pid_alive, is_local, has_session, cancel_requested, probe_is_true, probe_is_none, ops=_PyBoolOps
):
    """I2 guard: status queries, live watchers, and True/None remote probes preserve running state & artifacts."""
    return ops.or_(
        is_status_query,
        pid_alive,
        ops.and_(
            ops.not_(is_local),
            has_session,
            ops.not_(cancel_requested),
            ops.or_(probe_is_true, probe_is_none),
        ),
    )


def guard_watcher_cas(
    *, status_is_running, current_pid_is_null, current_pid_eq_actor, is_initial_claim=False, ops=_PyBoolOps
):
    """I3 guard: initial claim accepts NULL or self; post-claim writes require strict non-NULL self ownership."""
    pid_ok = (
        ops.or_(current_pid_is_null, current_pid_eq_actor)
        if is_initial_claim
        else ops.and_(ops.not_(current_pid_is_null), current_pid_eq_actor)
    )
    return ops.and_(status_is_running, pid_ok)


# Capacity in GiB, BF16 FLOP/s, and memory bandwidth in bytes/s.
# Approximate Google Colab compute-unit burn rate per hour (for cost planning only).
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
    depends_on TEXT NOT NULL DEFAULT '', script_sha256 TEXT NOT NULL DEFAULT '',
    inputs_sha256 TEXT NOT NULL DEFAULT '', reattach_pending INTEGER NOT NULL DEFAULT 0,
    stage TEXT NOT NULL DEFAULT 'explore', copacked_siblings TEXT NOT NULL DEFAULT '[]'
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
        for col_name in ("extra_pack", "setup_cmd", "depends_on", "script_sha256", "inputs_sha256"):
            if col_name not in cols:
                db.execute(f"ALTER TABLE jobs ADD COLUMN {col_name} TEXT NOT NULL DEFAULT ''")
        if "reattach_pending" not in cols:
            db.execute("ALTER TABLE jobs ADD COLUMN reattach_pending INTEGER NOT NULL DEFAULT 0")
        if "stage" not in cols:
            db.execute("ALTER TABLE jobs ADD COLUMN stage TEXT NOT NULL DEFAULT 'explore'")
        if "copacked_siblings" not in cols:
            db.execute("ALTER TABLE jobs ADD COLUMN copacked_siblings TEXT NOT NULL DEFAULT '[]'")
        lease_cols = {row[1] for row in db.execute("PRAGMA table_info(leases)")}
        if "ephemeral" not in lease_cols:
            db.execute("ALTER TABLE leases ADD COLUMN ephemeral INTEGER NOT NULL DEFAULT 0")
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
                          encoding="utf-8", errors="replace", timeout=ALLOC_TIMEOUT_SEC, check=False, **_WIN_KW)






def _remote_python(session, source):
    return _pool_command('script=$(mktemp) || exit; trap \'rm -f -- "$script"\' EXIT; '
                         f'printf %s {shlex.quote(source)} > "$script" && '
                         f'{POOL} exec {shlex.quote(session)} --timeout 30 -f "$script"')

def _session_missing(result):
    flat = _clean_cli_text(f"{result.stderr or ''}\n{result.stdout or ''}")
    return bool(result.returncode and re.search(
        r"(?:session|runtime|assignment)\b.{0,160}?\b(?:not found|not in (?:the )?pool|does not exist|no longer exists|vanished|unknown|expired|unallocated)\b"
        r"|(?:unknown|no such|no active|missing) (?:colab )?(?:session|runtime|assignment)", flat, re.I))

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
        res = subprocess.run(query, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5, check=False, **_WIN_KW)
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




def probe_remote_gpu(session):
    query = ["nvidia-smi", "--query-gpu=utilization.gpu,utilization.memory,memory.free",
             "--format=csv,noheader,nounits"]
    try:
        result = _remote_python(session, f"import subprocess\nsubprocess.run({query!r}, check=True)\n")
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"Colab GPU probe {session} failed: {exc}", file=sys.stderr)
        return None
    if result.returncode == 0:
        for line in _strip_ansi(result.stdout).splitlines():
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
        stdout_clean = _strip_ansi(result.stdout).lstrip()
        if result.returncode not in {0, 1} or not stdout_clean.startswith("{"):
            raise RuntimeError(f"pool list exited {result.returncode}: {_clean_cli_text(result.stderr)}")
        data = json.loads(stdout_clean)
        if not isinstance(data, dict) or not isinstance(data.get("accounts") or [], list):
            raise ValueError("invalid Colab pool JSON")
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
        if not cache.is_file():
            raise RuntimeError(f"cannot read Colab pool state: {exc}") from exc
        print(f"Using cached Colab pool state: {exc}", file=sys.stderr)
        return json.loads(cache.read_text(encoding="utf-8"))
    _write_atomic(cache, stdout_clean)
    return data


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
    salvage_dir = Path(job["out_dir"]) / "_salvaged"
    if not salvage_dir.is_dir():
        return 0
    return sum(
        1 for p in salvage_dir.rglob("*")
        if p.is_file() and p.stat().st_size > 0
        and p.name.lower() != "run.log" and p.suffix.lower() != ".log"
    )

def _finish(db, job, rc, count, note, *, owner_pid=None):
    status = "done" if rc == 0 else "salvaged" if count else "failed"
    if owner_pid is not None:
        cur_row = db.execute("SELECT status, runner_pid FROM jobs WHERE id=?", (job["id"],)).fetchone()
        if not cur_row:
            return None
        observed_pid = cur_row["runner_pid"]
        if not guard_watcher_cas(
            status_is_running=(cur_row["status"] == "running"),
            current_pid_is_null=(observed_pid is None),
            current_pid_eq_actor=(observed_pid == owner_pid),
            is_initial_claim=False,
        ):
            return None
        cur = db.execute("""UPDATE jobs SET status=CASE WHEN last_note=? THEN 'cancelled' ELSE ? END,
                            runner_pid=NULL, reattach_pending=0,
                            exit_code=?, salvaged_count=?, finished_at=?, last_note=?
                            WHERE id=? AND status='running' AND runner_pid IS ?""",
                         (CANCEL_REQUESTED, status, rc, count, _now(), note, job["id"], observed_pid))
        return status if cur.rowcount else None
    db.execute("""UPDATE jobs SET status=CASE WHEN last_note=? THEN 'cancelled' ELSE ? END,
                  runner_pid=NULL, reattach_pending=0,
                  exit_code=?, salvaged_count=?, finished_at=?, last_note=?
                  WHERE id=? AND status='running'""", (CANCEL_REQUESTED, status, rc, count, _now(), note, job["id"]))
    return status

_EXC_LINE_RE = re.compile(
    r"^(?:[A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception|Interrupt|Fault)|AssertionError|SystemExit|KeyError|IndexError|TypeError|ValueError|RuntimeError|OSError|ImportError)(?:\s*:.*)?$"
)
_ERR_HINT_RE = re.compile(
    r"cuda out of memory|sha-?256 mismatch|400 bad request|403 forbidden|404 not found|\b(?:fatal|error):\s|segmentation fault|\bkilled\b",
    re.I,
)
_LOG_NOISE_RE = re.compile(
    r"^(?:\[SALVAGED\]|\[colab_runner\]\s*(?:remote worker exited\b|Artifact recovery failed|Stop failed|Remote cleanup failed|Poll command failed)"
    r"|Traceback \(most recent call last\):|File \".*\", line \d+|During handling of the above exception|The above exception was the direct cause|[~^]+$)"
)
_INFRA_NOTE_RE = re.compile(
    r"^(?:exceeded max_wait_sec|dependency\s+\S+|lease forcibly released|cancelled\b"
    r"|allocation failed|worker timed out|cannot start runner|cannot launch\b"
    r"|runner exited unexpectedly|remote session vanished|detached\b|reattach(?:ing|ed)\b|local watcher lost)",
    re.I,
)
_DETACH_NOTE_TOKENS = (
    "awaiting reattach",
    "awaiting remote probe",
    "awaiting artifact recovery",
    "local watcher lost",
)


def _extract_error_from_log(log_path: Path, rc: int, *, prefix: str = "runner") -> str:
    if rc == 0:
        return f"{prefix} exited 0"
    try:
        with log_path.open("rb") as fh:
            size = fh.seek(0, os.SEEK_END)
            fh.seek(max(0, size - 65536))
            raw = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return f"{prefix} exited {rc}"
    cleaned = []
    runner_msgs = []
    for line in raw.splitlines():
        s = _strip_ansi(line).strip()
        if not s:
            continue
        if s.startswith("[worker]"):
            s = s[len("[worker]"):].strip()
        if not s or _LOG_NOISE_RE.search(s):
            continue
        if s.startswith("[colab_runner]"):
            msg = s[len("[colab_runner]"):].strip()
            if msg:
                runner_msgs.append(msg)
            continue
        cleaned.append(s)
    chosen = ""
    for line in reversed(cleaned):
        if _EXC_LINE_RE.match(line) or _ERR_HINT_RE.search(line):
            chosen = line
            break
    if not chosen and runner_msgs:
        chosen = runner_msgs[-1]
    if not chosen and cleaned:
        chosen = cleaned[-1]
    if not chosen:
        return f"{prefix} exited {rc}"
    summary = " ".join(chosen.split())[:220]
    return f"exit {rc}: {summary}"


def _root_error_signature(note: str) -> str:
    text = " ".join(str(note or "").split()).strip()
    if not text:
        return ""
    text = re.sub(r"^(?:exit\s+\d+|(?:runner|local)\s+exited\s+\d+)\s*:\s*", "", text, flags=re.I).strip()
    if not text or _INFRA_NOTE_RE.search(text):
        return ""
    text = re.sub(r"0x[0-9a-fA-F]+", "0xADDR", text)
    text = re.sub(r"\bjob_\d{8}_\d{6}_[0-9a-fA-F]{6}\b", "job_ID", text)
    return text


def _check_repeat_crash_breaker(hub_dir: Path, repo: Path, script: str, script_args: str, script_sha256: str):
    if not script_sha256 or not (hub_dir / "hub.db").is_file():
        return False, "", 0
    with _db(hub_dir) as db:
        rows = db.execute(
            """SELECT status, script_sha256, last_note FROM jobs
               WHERE repo_root=? AND script=? AND script_args=?
                 AND status IN ('done', 'failed', 'salvaged')
               ORDER BY COALESCE(finished_at, created_at) DESC, rowid DESC LIMIT 2""",
            (str(repo), script, script_args),
        ).fetchall()
    if len(rows) < 2:
        return False, "", 0
    if any(r["status"] != "failed" or r["script_sha256"] != script_sha256 for r in rows):
        return False, "", 0
    sigs = [_root_error_signature(r["last_note"]) for r in rows]
    if not sigs[0] or sigs[0] != sigs[1]:
        return False, "", 0
    return True, sigs[0], len(rows)


def _walk_size_bytes(path: Path, label_prefix: str, items: list[tuple[int, str]], seen: set[Path]):
    try:
        resolved = path.resolve()
    except OSError:
        return 0
    if path.is_symlink() or not path.exists():
        return 0
    if path.is_file():
        if resolved in seen:
            return 0
        seen.add(resolved)
        sz = path.stat().st_size
        items.append((sz, label_prefix))
        return sz
    total = 0
    for cur_root, dirs, files in os.walk(path):
        dirs[:] = [d for d in dirs if d not in _PACK_IGNORE_DIRS and not (Path(cur_root) / d).is_symlink()]
        for fname in files:
            if fname.endswith(".pyc"):
                continue
            fp = Path(cur_root) / fname
            if fp.is_symlink():
                continue
            try:
                rfp = fp.resolve()
                if rfp in seen:
                    continue
                seen.add(rfp)
                sz = fp.stat().st_size
            except OSError:
                continue
            total += sz
            rel = fp.relative_to(path).as_posix()
            items.append((sz, f"{label_prefix}/{rel}"))
    return total


def _estimate_pack_bytes(repo: Path, pack: str, extra_pack_serialized: str, data_files: str) -> tuple[int, list[tuple[int, str]]]:
    total = 0
    items: list[tuple[int, str]] = []
    seen: set[Path] = set()
    for part in (pack or "").split(","):
        part = part.strip()
        if not part:
            continue
        entries = [part] if (repo / part).exists() else part.split()
        for entry in entries:
            rel = Path(entry)
            if rel.anchor or ".." in rel.parts:
                continue
            src = repo / rel
            if src.exists():
                total += _walk_size_bytes(src, rel.as_posix(), items, seen)
    for item in (extra_pack_serialized or "").split(","):
        item = item.strip()
        if not item:
            continue
        src_s, dest_s = item.split("::", 1) if "::" in item else (item, Path(item).name)
        src_p = Path(src_s)
        if src_p.exists():
            total += _walk_size_bytes(src_p, dest_s, items, seen)
    for item in (data_files or "").split(","):
        item = item.strip()
        if not item:
            continue
        rel = Path(item)
        if rel.anchor or ".." in rel.parts:
            continue
        src = repo / rel
        if src.is_file():
            total += _walk_size_bytes(src, f"data/{rel.name}", items, seen)
    items.sort(key=lambda pair: pair[0], reverse=True)
    return total, items[:3]


def _stage_extra_pack(stage: Path, extra_pack_serialized: str):
    if not extra_pack_serialized:
        return
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", ".git", ".pytest_cache", ".mypy_cache")
    for item in extra_pack_serialized.split(","):
        item = item.strip()
        if not item:
            continue
        src_s, dest_s = item.split("::", 1) if "::" in item else (item, Path(item).name)
        src_p = Path(src_s)
        dst = stage / Path(dest_s)
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src_p.is_dir():
            shutil.copytree(src_p, dst, dirs_exist_ok=True, ignore=ignore)
        else:
            shutil.copy2(src_p, dst)


def _stage_data_files(repo: Path, stage: Path, data_files: str):
    if not data_files:
        return
    (stage / "data").mkdir(exist_ok=True)
    for item in data_files.split(","):
        item = item.strip()
        if not item:
            continue
        rel = Path(item)
        src = (repo / rel).resolve()
        if rel.anchor or ".." in rel.parts or not src.is_relative_to(repo) or not src.is_file():
            raise ValueError(f"data file must be a repo-relative file: {item}")
        dst = stage / "data" / rel.name
        if dst.exists() and rel != Path("data") / rel.name:
            raise ValueError(f"duplicate packed data basename: {rel.name}")
        shutil.copy2(src, dst)


def _run_preflight_smoke(script: str, repo: Path, pack: str, extra_pack_serialized: str, data_files: str,
                         smoke_args: list[str], *, expect_ckpt: bool, expect_json: bool):
    guard = runpy.run_path(str(HERE / "torch_guard.py"))
    if not extra_pack_serialized and not data_files:
        return guard["run_isolated_smoke"](
            script, repo_root=repo, pack_paths=[pack], smoke_args=smoke_args,
            expect_ckpt=expect_ckpt, expect_json=expect_json,
        )
    with tempfile.TemporaryDirectory() as tmp:
        stage, out_dir = Path(tmp) / "stage", Path(tmp) / "smoke_out"
        stage.mkdir()
        out_dir.mkdir()
        guard["_copy_pack"](repo, stage, [pack])
        _stage_extra_pack(stage, extra_pack_serialized)
        _stage_data_files(repo, stage, data_files)
        entry = (stage / script).resolve()
        if not entry.is_relative_to(stage.resolve()) or not entry.is_file():
            raise FileNotFoundError(f"entry script not in packed stage: {script}")
        return guard["_run_smoke"](
            entry, stage, out_dir, isolated=True, smoke_args=smoke_args,
            expect_ckpt=expect_ckpt, expect_json=expect_json,
            python_exe=sys.executable, timeout=300,
        )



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
    out_clean = _strip_ansi(res.stdout)
    if res.returncode == 0 and ("ALIVE" in out_clean or "READY" in out_clean):
        return True
    if _session_missing(res):
        return False
    return None


def _reconcile(db, *, hub_dir=None, vault=None, spawn_workers=True, pool=None, now_ts=None):
    for job in db.execute("SELECT * FROM jobs WHERE status='running'").fetchall():
        old_pid = job["runner_pid"]
        raw_note = str(job["last_note"] or "")
        age_sec = _job_age_sec(job, now_ts=now_ts)
        has_track_flag = bool(
            old_pid is not None
            or job["reattach_pending"]
            or raw_note == CANCEL_REQUESTED
            or raw_note.startswith("cancel_failed:")
            or any(tok in raw_note for tok in _DETACH_NOTE_TOKENS)
        )
        if not has_track_flag and age_sec < ORPHAN_GRACE_SEC:
            continue
        pid_alive = _pid_alive(old_pid)
        is_local = job["allocated_gpu"] == "LOCAL"
        has_session = bool(job["session"])
        was_cancel_attempt = raw_note.startswith("cancel_failed:") or (
            raw_note == "cancelling remote process..." and age_sec >= ORPHAN_GRACE_SEC
        )
        cancel_req = raw_note == CANCEL_REQUESTED
        pool_vanished = (
            not pid_alive
            and not is_local
            and has_session
            and age_sec >= ORPHAN_GRACE_SEC
            and _session_absent_from_complete_pool(pool, job["session"], job["account"])
        )
        alive = None
        if not pid_alive and not is_local and has_session and not cancel_req:
            alive = False if pool_vanished else probe_session_alive(job["session"], job["remote_dir"] or "")
        preserves = guard_reconcile_preserves_remote(
            is_status_query=False,
            pid_alive=pid_alive,
            is_local=is_local,
            has_session=has_session,
            cancel_requested=cancel_req,
            probe_is_true=(alive is True),
            probe_is_none=(alive is None),
        )
        if preserves:
            if pid_alive:
                if job["reattach_pending"] or any(tok in raw_note for tok in _DETACH_NOTE_TOKENS):
                    with db:
                        db.execute(
                            "UPDATE jobs SET reattach_pending=0, last_note='reattached; watching remote session' "
                            "WHERE id=? AND status='running' AND runner_pid=?",
                            (job["id"], old_pid),
                        )
                continue
            if was_cancel_attempt:
                if alive is True and _kill_remote_job_pg(job["session"], job["remote_dir"] or ""):
                    with db:
                        cur = db.execute(
                            """UPDATE jobs SET status='cancelled', runner_pid=NULL, reattach_pending=0,
                                      exit_code=NULL, salvaged_count=0, finished_at=?, last_note='cancelled by user'
                               WHERE id=? AND status='running' AND runner_pid IS ?""",
                            (_now(), job["id"], old_pid),
                        )
                        if cur.rowcount and has_session and not is_local:
                            other_running = bool(
                                db.execute("SELECT 1 FROM jobs WHERE session=? AND status='running'", (job["session"],)).fetchone()
                            )
                            if guard_session_stop_or_retire(other_running=other_running):
                                db.execute("UPDATE leases SET idle_since=? WHERE session=?", (RETIRING_LEASE, job["session"]))
                else:
                    with db:
                        db.execute(
                            "UPDATE jobs SET runner_pid=NULL, reattach_pending=1, last_note=? "
                            "WHERE id=? AND status='running' AND runner_pid IS ?",
                            (raw_note, job["id"], old_pid),
                        )
                continue
            if alive is True:
                with db:
                    if spawn_workers and hub_dir is not None:
                        try:
                            pid = _spawn(hub_dir, vault, "_run-job", job["id"], "--reattach").pid
                        except OSError as exc:
                            db.execute(
                                "UPDATE jobs SET runner_pid=NULL, reattach_pending=1, last_note=? "
                                "WHERE id=? AND status='running' AND runner_pid IS ?",
                                (f"reattach spawn failed: {exc}", job["id"], old_pid),
                            )
                        else:
                            db.execute(
                                "UPDATE jobs SET runner_pid=?, reattach_pending=0, last_note=? "
                                "WHERE id=? AND status='running' AND runner_pid IS ?",
                                (pid, "reattaching after local restart", job["id"], old_pid),
                            )
                    else:
                        keep_note = (
                            raw_note
                            if "awaiting artifact recovery" in raw_note
                            else "local watcher lost; awaiting reattach"
                        )
                        db.execute(
                            "UPDATE jobs SET runner_pid=NULL, reattach_pending=1, last_note=? "
                            "WHERE id=? AND status='running' AND runner_pid IS ?",
                            (keep_note, job["id"], old_pid),
                        )
                continue
            probe_note = (
                raw_note
                if "awaiting artifact recovery" in raw_note
                else "local watcher lost; awaiting remote probe"
            )
            with db:
                db.execute(
                    "UPDATE jobs SET runner_pid=NULL, reattach_pending=1, last_note=? "
                    "WHERE id=? AND status='running' AND runner_pid IS ?",
                    (probe_note, job["id"], old_pid),
                )
            continue
        with db:
            cnt = 0 if (cancel_req or was_cancel_attempt) else _salvaged(job)
            end_status = "cancelled" if (cancel_req or was_cancel_attempt) else ("salvaged" if cnt else "failed")
            if was_cancel_attempt:
                end_note = "cancelled (remote session gone)"
            elif pool_vanished:
                end_note = "runner exited unexpectedly (remote session vanished)"
            else:
                end_note = "runner exited unexpectedly"
            cur = db.execute(
                """UPDATE jobs SET status=?,
                          runner_pid=NULL, reattach_pending=0,
                          exit_code=NULL, salvaged_count=?, finished_at=?, last_note=?
                   WHERE id=? AND status='running' AND runner_pid IS ?""",
                (end_status, cnt, _now(), end_note, job["id"], old_pid),
            )
            if cur.rowcount and has_session and not is_local:
                other_running = bool(
                    db.execute("SELECT 1 FROM jobs WHERE session=? AND status='running'", (job["session"],)).fetchone()
                )
                if guard_session_stop_or_retire(other_running=other_running):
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
            detail = _clean_cli_text(f"{result.stderr or ''}\n{result.stdout or ''}") or f"exit {result.returncode}"
            is_entitlement = bool(re.search(
                r"backend rejected accelerator|entitlement|no quota|insufficient (?:quota|balance|credit)"
                r"|quota exceeded|compute units? (?:exhausted|depleted)|out of compute units|\b400\b",
                detail, re.I,
            ))
            if is_entitlement:
                if db is not None:
                    record_gpu_failure(db, account, tier, "entitlement-400", entitlement=True, now_ts=now_ts)
                skipped_cd.append(f"{account}/{tier}(entitlement-400)")
                continue
            is_503 = bool(re.search(
                r"\b(?:502|503|504)\b|service unavailable|bad gateway|gateway timeout|timed out|deadline exceeded|overloaded",
                detail, re.I,
            ))
            is_412 = bool(re.search(
                r"\b(?:412|429)\b|allocation refused|precondition failed|resource exhausted|too many requests|capacity",
                detail, re.I,
            ))
            if result.returncode == 69 or is_503 or is_412:
                if db is not None and (is_503 or is_412):
                    record_gpu_failure(db, account, tier, "503" if is_503 else "412", severe=is_503, now_ts=now_ts)
                tag = "503" if is_503 else ("412" if is_412 else "no-gpu")
                skipped_cd.append(f"{account}/{tier}({tag})")
                continue
            return None, None, f"allocation {tier} on {account}: {detail[:240]}"
    cd_hint = f" [cooldown: {', '.join(skipped_cd[:4])}]" if skipped_cd else ""
    return None, None, f"waiting for {','.join(colab_tiers)} across {len(candidates)} account(s){cd_hint}"

def _spawn_log_name(args) -> str:
    if not args:
        return "hub.log"
    if args[0] == "_run-job" and len(args) >= 2:
        return f"{args[1]}.log"
    return f"{args[0]}.log"


def _spawn(hub_dir, vault, *args):
    cmd = [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(Path(__file__).resolve()), "--hub-dir", str(hub_dir)]
    if vault:
        cmd.extend(["--vault", str(vault)])
    log = hub_dir / "logs" / _spawn_log_name(args)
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
    """Remove a failed lease from admission only when no running sibling remains, retrying stop if needed."""
    with db:
        has_running = bool(db.execute("SELECT 1 FROM jobs WHERE session=? AND status='running'", (session,)).fetchone())
        if not guard_session_stop_or_retire(other_running=has_running):
            db.execute("UPDATE leases SET idle_since=NULL WHERE session=?", (session,))
            return False
    stopped = _stop_session(session)
    with db:
        has_running = bool(db.execute("SELECT 1 FROM jobs WHERE session=? AND status='running'", (session,)).fetchone())
        if not guard_session_stop_or_retire(other_running=has_running):
            db.execute("UPDATE leases SET idle_since=NULL WHERE session=?", (session,))
            return False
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

def _has_queued_dependent(db, job_id, *, exclude_job_id=None):
    for row in db.execute("SELECT id, depends_on FROM jobs WHERE status='queued' AND depends_on != ''"):
        if exclude_job_id and row["id"] == exclude_job_id:
            continue
        if any(d.strip() == job_id for d in row["depends_on"].split(",") if d.strip()):
            return True
    return False


def _has_pending_chain_dependent(db, session):
    parents = {
        row[0] for row in db.execute(
            "SELECT id FROM jobs WHERE session=? AND status IN ('running', 'done')", (session,)
        )
    }
    if not parents:
        return False
    for (raw_deps,) in db.execute("SELECT depends_on FROM jobs WHERE status='queued' AND depends_on != ''"):
        if any(d.strip() in parents for d in raw_deps.split(",") if d.strip()):
            return True
    return False


def _done_dependency(db, job):
    raw = str(job["depends_on"] if "depends_on" in job.keys() else "").strip()
    if not raw:
        return None
    for dep_id in (d.strip() for d in raw.split(",") if d.strip()):
        row = db.execute("SELECT * FROM jobs WHERE id=? AND status='done'", (dep_id,)).fetchone()
        if row is not None:
            return row
    return None


def _append_train_out_extra_pack(extra_pack_serialized: str, dep_out_dir: Path, job_out_dir: Path) -> str:
    if not dep_out_dir.is_dir():
        return extra_pack_serialized
    existing_items = [p.strip() for p in (extra_pack_serialized or "").split(",") if p.strip()]
    existing_dests = {p.split("::", 1)[1].strip("/") for p in existing_items if "::" in p}
    if "train_out" in existing_dests:
        return extra_pack_serialized
    dep_res = dep_out_dir.resolve()
    job_res = job_out_dir.resolve()
    skip_names = {"_salvaged", "_checkpoints", "run.log"}
    added = []
    for child in sorted(dep_res.iterdir()):
        if child.name in skip_names or child.is_symlink():
            continue
        child_res = child.resolve()
        if job_res == child_res or job_res.is_relative_to(child_res):
            continue
        added.append(f"{child_res}::train_out/{child.name}")
    return ",".join([*existing_items, *added])


def _maintain_leases(db, *, now_ts=None, pool=None):
    now_ts = time.time() if now_ts is None else now_ts
    active = _active_by_session(db)
    released = False
    for lease in db.execute("SELECT * FROM leases").fetchall():
        session = lease["session"]
        has_running = bool(
            active.get(session)
            or db.execute("SELECT 1 FROM jobs WHERE session=? AND status='running'", (session,)).fetchone()
        )
        if not guard_session_stop_or_retire(other_running=has_running):
            db.execute("""UPDATE leases SET idle_since=NULL WHERE session=? AND idle_since IS NOT NULL
                          AND EXISTS (SELECT 1 FROM jobs WHERE session=? AND status='running')""", (session, session))
            db.commit()
            continue
        lease_age = _timestamp_age_sec(lease["created_at"], now_ts=now_ts)
        if (
            (lease["idle_since"] == RETIRING_LEASE or lease_age is None or lease_age >= ORPHAN_GRACE_SEC)
            and _session_absent_from_complete_pool(pool, session, lease["account"])
        ):
            db.execute("DELETE FROM leases WHERE session=?", (session,))
            db.commit()
            released = True
            continue
        if lease["idle_since"] == RETIRING_LEASE:
            released = _retire_lease(db, session) or released
            continue
        is_ephemeral = bool(lease["ephemeral"]) if "ephemeral" in lease.keys() else False
        if is_ephemeral and lease["gpu"] not in RETAIN_TIERS and not _has_pending_chain_dependent(db, session):
            released = _retire_lease(db, session) or released
            continue
        idle_start = lease["idle_since"]
        if idle_start is None:
            db.execute("UPDATE leases SET idle_since=? WHERE session=? AND idle_since IS NULL", (now_ts, session))
            idle_start = now_ts
            db.commit()
        if now_ts - idle_start >= lease["idle_lease_sec"]:
            still_running = bool(db.execute("SELECT 1 FROM jobs WHERE session=? AND status='running'", (session,)).fetchone())
            if guard_session_stop_or_retire(other_running=still_running) and _stop_session(session):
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
        if admits:
            live_ok, live_note = _live_packing_headroom(candidate, probe_remote_gpu(session))
            if not live_ok:
                admits, note = False, live_note
            elif existing:
                note = live_note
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

def _record_copack_overlap(db, session, new_job_id):
    if not session:
        return
    sib_rows = db.execute(
        "SELECT id, copacked_siblings FROM jobs WHERE session=? AND status='running' AND id != ?",
        (session, new_job_id),
    ).fetchall()
    if not sib_rows:
        return
    new_cur = db.execute("SELECT copacked_siblings FROM jobs WHERE id=?", (new_job_id,)).fetchone()
    own_sibs = set(json.loads((new_cur["copacked_siblings"] if new_cur else "[]") or "[]"))
    for row in sib_rows:
        sid = row["id"]
        own_sibs.add(sid)
        their_sibs = set(json.loads(row["copacked_siblings"] or "[]"))
        if new_job_id not in their_sibs:
            their_sibs.add(new_job_id)
            db.execute("UPDATE jobs SET copacked_siblings=? WHERE id=?", (json.dumps(sorted(their_sibs)), sid))
    db.execute("UPDATE jobs SET copacked_siblings=? WHERE id=?", (json.dumps(sorted(own_sibs)), new_job_id))


def _activate(db, hub_dir, vault, job, session, account, gpu, note, spawn_workers, *, reuse=False):
    stop_fresh = False
    with db:
        db.execute("BEGIN IMMEDIATE")
        if reuse and not db.execute("SELECT 1 FROM leases WHERE session=? AND (idle_since IS NULL OR idle_since>=0)",
                                    (session,)).fetchone():
            return False
        changed = db.execute("""UPDATE jobs SET status='running', session=?, account=?, allocated_gpu=?,
                                started_at=?, attempts=attempts+1, last_note=? WHERE id=? AND status='queued'""",
                             (session, account, gpu, _now(), note, job["id"])).rowcount
        if changed:
            _record_copack_overlap(db, session, job["id"])
        keep = reuse or _keep_gpu(job, gpu)
        if changed and keep:
            wl = json.loads(job["workload_json"] or "{}")
            ephemeral = int(bool(wl.get("ephemeral_lease")) and gpu not in RETAIN_TIERS and not reuse)
            db.execute("""INSERT INTO leases (session, account, gpu, idle_lease_sec, created_at, last_heartbeat, ephemeral)
                          VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(session) DO UPDATE SET idle_since=NULL,
                          idle_lease_sec=excluded.idle_lease_sec, last_heartbeat=excluded.last_heartbeat""",
                       (session, account, gpu, job["idle_lease_sec"], _now(), time.time(), ephemeral))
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
        if not changed and not reuse and gpu != "LOCAL":
            other_running = bool(db.execute("SELECT 1 FROM jobs WHERE session=? AND status='running'", (session,)).fetchone())
            stop_fresh = guard_session_stop_or_retire(other_running=other_running)
    if stop_fresh:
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
        if st != "done":
            return "blocked", f"dependency {dep_id} {st}"
    return "ready", ""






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
        if _pool_inspection_complete(pool):
            has_vanished_managed = any(
                _session_absent_from_complete_pool(pool, r["session"], r["account"])
                for r in db.execute(
                    "SELECT session, account FROM jobs WHERE status='running' AND allocated_gpu!='LOCAL' AND session IS NOT NULL "
                    "UNION SELECT session, account FROM leases"
                ).fetchall()
            )
            if has_vanished_managed:
                _reconcile(db, hub_dir=hub_dir, vault=vault, spawn_workers=spawn_workers, pool=pool)
                _maintain_leases(db, pool=pool)
                queued_jobs = db.execute("SELECT * FROM jobs WHERE status='queued' ORDER BY priority DESC, created_at, rowid").fetchall()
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




def _summary(db, pool, vault, *, running=None, total=0, render_dashboard=True):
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
        render_board(vault, state, running, render_dashboard=render_dashboard)
    return state


def _compute_inputs_sha256(repo: Path, script: str, pack: str, extra_pack_serialized: str = "", data_files: str = "") -> str:
    h = hashlib.sha256()
    seen: set[Path] = set()
    entries: list[tuple[str, Path]] = []

    def _add_path(label: str, path: Path) -> None:
        try:
            rp = path.resolve()
        except OSError:
            return
        if not rp.exists():
            entries.append((f"MISSING:{label}", rp))
            return
        if rp.is_file():
            if rp not in seen:
                seen.add(rp)
                entries.append((label, rp))
        elif rp.is_dir():
            for child in sorted(rp.rglob("*")):
                if any(part in _PACK_IGNORE_DIRS for part in child.parts) or child.suffix == ".pyc":
                    continue
                if child.is_file():
                    rc = child.resolve()
                    if rc not in seen:
                        seen.add(rc)
                        rel = child.relative_to(rp).as_posix()
                        entries.append((f"{label}/{rel}", rc))

    if script:
        _add_path(f"script:{script}", repo / script)
    for raw in (pack or "").split(","):
        item = raw.strip()
        if item:
            _add_path(f"pack:{item}", repo / item)
    for raw in (extra_pack_serialized or "").split(","):
        item = raw.strip()
        if not item:
            continue
        src_s, dest_s = item.split("::", 1) if "::" in item else (item, Path(item).name)
        src_p = Path(src_s.strip())
        if not src_p.is_absolute():
            src_p = repo / src_p
        _add_path(f"extra:{dest_s}", src_p)
    for raw in (data_files or "").split(","):
        item = raw.strip()
        if item:
            _add_path(f"data:{item}", repo / item)

    for label, path in sorted(entries, key=lambda kv: kv[0]):
        h.update(label.encode("utf-8"))
        h.update(b"\0")
        if not label.startswith("MISSING:") and path.is_file():
            try:
                h.update(path.read_bytes())
            except OSError:
                h.update(b"<UNREADABLE>")
        h.update(b"\0")
    return h.hexdigest()


def _check_launch_input_drift(job) -> str:
    """Verify current workspace script/packed inputs match submit-time smoke-verified SHA-256."""
    keys = set(job.keys())
    expected_inputs = str(job["inputs_sha256"] or "") if "inputs_sha256" in keys else ""
    expected_script = str(job["script_sha256"] or "") if "script_sha256" in keys else ""
    if not expected_inputs and not expected_script:
        return ""
    repo = Path(job["repo_root"])
    script = str(job["script"] or "")
    if not script:
        return ""
    script_path = (repo / script).resolve()
    if not script_path.is_file():
        return f"input drift detected before launch: script missing ({script})"
    if expected_script:
        actual_script = hashlib.sha256(script_path.read_bytes()).hexdigest()
        if actual_script != expected_script:
            return (
                f"input drift detected since submit/smoke for {script}: "
                f"expected sha256={expected_script[:12]}, got {actual_script[:12]}; resubmit after verifying"
            )
    if expected_inputs:
        actual_inputs = _compute_inputs_sha256(
            repo, script, str(job["pack"] or ""),
            str(job["extra_pack"] or "") if "extra_pack" in keys else "",
            str(job["data_files"] or ""),
        )
        if actual_inputs != expected_inputs:
            return (
                f"packed input drift detected since submit/smoke for {script}: "
                f"expected bundle sha256={expected_inputs[:12]}, got {actual_inputs[:12]}; resubmit after verifying"
            )
    return ""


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


def _run_job(hub_dir, vault, job_id, *, reattach=False):
    my_pid = os.getpid()
    with _db(hub_dir) as db:
        cur_row = db.execute("SELECT status, runner_pid FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not cur_row or not guard_watcher_cas(
            status_is_running=(cur_row["status"] == "running"),
            current_pid_is_null=(cur_row["runner_pid"] is None),
            current_pid_eq_actor=(cur_row["runner_pid"] == my_pid),
            is_initial_claim=True,
        ):
            return 0
        if reattach:
            claimed = db.execute(
                """UPDATE jobs SET runner_pid=?, reattach_pending=0,
                          last_note=CASE
                              WHEN last_note LIKE '%awaiting reattach%'
                                OR last_note LIKE '%awaiting remote probe%'
                                OR last_note LIKE '%awaiting artifact recovery%'
                                OR last_note LIKE 'local watcher lost%'
                              THEN 'reattached; watching remote session'
                              ELSE last_note
                          END
                   WHERE id=? AND status='running' AND (runner_pid IS NULL OR runner_pid=?)""",
                (my_pid, job_id, my_pid),
            ).rowcount
        else:
            claimed = db.execute(
                """UPDATE jobs SET runner_pid=?, reattach_pending=0 WHERE id=? AND status='running'
                   AND (runner_pid IS NULL OR runner_pid=?)""",
                (my_pid, job_id, my_pid),
            ).rowcount
        if not claimed:
            return 0
        job = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        leased = _keep_gpu(job, job["allocated_gpu"]) or bool(
            db.execute("SELECT 1 FROM leases WHERE session=?", (job["session"],)).fetchone())
        remote_dir = job["remote_dir"] or (f"/content/{job['session']}/jobs/{job_id}" if leased else f"/content/{job['session']}")
        if job["remote_dir"] != remote_dir:
            db.execute("UPDATE jobs SET remote_dir=? WHERE id=? AND runner_pid=?", (remote_dir, job_id, my_pid))
        has_dep = _has_queued_dependent(db, job_id)
        parent_dep = _done_dependency(db, job)
        cleanup_parent_handoff = (
            parent_dep is not None
            and not _has_queued_dependent(db, parent_dep["id"], exclude_job_id=job_id)
        )
    if not reattach:
        drift_err = _check_launch_input_drift(job)
        if drift_err:
            release_ephemeral_now = False
            stop_nonleased = False
            with _db(hub_dir) as db:
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    final_status = _finish(db, job, 2, 0, drift_err, owner_pid=my_pid)
                    if final_status is not None and job["allocated_gpu"] != "LOCAL" and job["session"]:
                        other_running = bool(
                            db.execute("SELECT 1 FROM jobs WHERE session=? AND status='running'", (job["session"],)).fetchone()
                        )
                        lease_row = db.execute("SELECT gpu, ephemeral FROM leases WHERE session=?", (job["session"],)).fetchone() if leased else None
                        act = decide_run_job_session_action(
                            leased=bool(leased),
                            rc=2,
                            has_session=bool(job["session"]),
                            is_ephemeral=bool(lease_row and lease_row["ephemeral"]),
                            in_retain_tiers=bool(lease_row and lease_row["gpu"] in RETAIN_TIERS),
                            has_chain_dep=_has_pending_chain_dependent(db, job["session"]) if leased else False,
                            other_running=other_running,
                        )
                        if act["retire_ephemeral"] or act["retire_fatal"]:
                            db.execute("UPDATE leases SET idle_since=? WHERE session=?", (RETIRING_LEASE, job["session"]))
                            release_ephemeral_now = bool(act["retire_ephemeral"])
                        elif act["mark_idle"]:
                            _mark_lease_idle(db, job["session"])
                        elif act["stop_nonleased"]:
                            stop_nonleased = True
            if final_status is None:
                return 2
            if stop_nonleased:
                _stop_session(job["session"])
            elif release_ephemeral_now:
                with _db(hub_dir) as db:
                    _retire_lease(db, job["session"])
            _notify_completion(dict(job), final_status, 2, drift_err)
            return 2
    if job["allocated_gpu"] == "LOCAL":
        return _run_local_job(hub_dir, vault, job, parent_dep=parent_dep)
    handoff_dir = f"/content/{job['session']}/handoff/{job_id}" if (leased and has_dep) else ""
    same_session_dep = (
        parent_dep is not None
        and leased
        and parent_dep["allocated_gpu"] != "LOCAL"
        and parent_dep["session"] == job["session"]
    )
    train_out_remote = f"/content/{job['session']}/handoff/{parent_dep['id']}" if same_session_dep else ""
    cleanup_handoff = train_out_remote if (same_session_dep and cleanup_parent_handoff) else ""
    if reattach:
        args = ["bash", _shell_path(HERE / "colab_runner.sh"), "--reattach",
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
    else:
        args = ["bash", _shell_path(HERE / "colab_runner.sh"), "--repo-root", _shell_path(Path(job["repo_root"])),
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
        if bool(job["high_mem"]) if "high_mem" in job.keys() else False:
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
    log = hub_dir / "logs" / f"{job_id}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    launch_err = False
    with log.open("ab") as stream:
        try:
            proc = subprocess.Popen(_bash("exec " + shlex.join(args)), stdin=subprocess.DEVNULL,
                                    stdout=stream, stderr=subprocess.STDOUT, **_WIN_KW)
            previous = signal.signal(signal.SIGTERM, lambda *_: proc.terminate()) if os.name != "nt" else None
            try:
                rc = proc.wait()
            finally:
                if previous is not None:
                    signal.signal(signal.SIGTERM, previous)
        except OSError as exc:
            rc, note, launch_err = 1, f"cannot launch Colab runner: {exc}", True
            stream.write((note + "\n").encode("utf-8"))
    if not launch_err:
        note = _extract_error_from_log(log, rc, prefix="runner")
    return _finalize_remote_watcher(hub_dir, vault, job, my_pid, rc, note, leased=leased)


def _finalize_remote_watcher(hub_dir, vault, job, my_pid, rc, note, *, leased):
    job_id = job["id"]
    if is_unacked_detach_rc(rc):
        # Local signal/server restart, poll loss, or unacknowledged archive download detached watcher;
        # keep remote VM and artifacts alive for auto-reattach / recovery retry.
        if rc == RECOVERY_DETACH_CODE:
            detach_note = f"final download & salvage failed ({rc}); awaiting artifact recovery"
        elif rc == POLL_DETACH_CODE:
            detach_note = f"detached after persistent poll loss ({rc}); awaiting reattach"
        else:
            detach_note = f"detached by local signal ({rc}); awaiting reattach"
        with _db(hub_dir) as db:
            with db:
                db.execute("BEGIN IMMEDIATE")
                cur_row = db.execute("SELECT status, runner_pid FROM jobs WHERE id=?", (job_id,)).fetchone()
                if cur_row:
                    observed_pid = cur_row["runner_pid"]
                    if guard_watcher_cas(
                        status_is_running=(cur_row["status"] == "running"),
                        current_pid_is_null=(observed_pid is None),
                        current_pid_eq_actor=(observed_pid == my_pid),
                        is_initial_claim=False,
                    ):
                        db.execute(
                            "UPDATE jobs SET runner_pid=NULL, reattach_pending=1, last_note=? "
                            "WHERE id=? AND status='running' AND runner_pid IS ?",
                            (detach_note, job_id, observed_pid),
                        )
        return rc
    with _db(hub_dir) as db:
        cur_owner = db.execute("SELECT runner_pid, status FROM jobs WHERE id=?", (job_id,)).fetchone()
    if not cur_owner or not guard_watcher_cas(
        status_is_running=(cur_owner["status"] == "running"),
        current_pid_is_null=(cur_owner["runner_pid"] is None),
        current_pid_eq_actor=(cur_owner["runner_pid"] == my_pid),
        is_initial_claim=False,
    ):
        return rc
    release_ephemeral_now = False
    stop_nonleased = False
    with _db(hub_dir) as db:
        with db:
            db.execute("BEGIN IMMEDIATE")
            final_status = _finish(db, job, rc, _salvaged(job), note, owner_pid=my_pid)
            if final_status is not None:
                other_running = bool(
                    db.execute("SELECT 1 FROM jobs WHERE session=? AND status='running'", (job["session"],)).fetchone()
                ) if job["session"] else False
                lease_row = (
                    db.execute("SELECT gpu, ephemeral FROM leases WHERE session=?", (job["session"],)).fetchone()
                    if (leased and job["session"])
                    else None
                )
                act = decide_run_job_session_action(
                    leased=bool(leased),
                    rc=rc,
                    has_session=bool(job["session"]),
                    is_ephemeral=bool(lease_row and lease_row["ephemeral"]),
                    in_retain_tiers=bool(lease_row and lease_row["gpu"] in RETAIN_TIERS),
                    has_chain_dep=(_has_pending_chain_dependent(db, job["session"]) if (leased and job["session"]) else False),
                    other_running=other_running,
                )
                if act["retire_fatal"]:
                    db.execute("UPDATE leases SET idle_since=? WHERE session=?", (RETIRING_LEASE, job["session"]))
                elif act["retire_ephemeral"]:
                    db.execute("UPDATE leases SET idle_since=? WHERE session=?", (RETIRING_LEASE, job["session"]))
                    release_ephemeral_now = True
                elif act["mark_idle"]:
                    _mark_lease_idle(db, job["session"])
                elif act["stop_nonleased"]:
                    stop_nonleased = True
        if final_status == "done":
            _write_job_provenance(db, job_id)
    if final_status is None:
        return rc
    if stop_nonleased:
        _stop_session(job["session"])  # Release non-leased VMs when the runner aborts and no sibling is running.
    elif release_ephemeral_now:
        with _db(hub_dir) as db:
            _retire_lease(db, job["session"])
    _notify_completion(dict(job), final_status, rc, note)
    try:
        dispatch_tick(hub_dir, vault=vault, force_refresh=True)
    except HUB_ERRORS as exc:
        print(f"Colab backfill failed: {exc}", file=sys.stderr)
    return rc


def _run_local_job(hub_dir, vault, job, *, parent_dep=None):
    repo_root = Path(job["repo_root"])
    out_dir = Path(job["out_dir"])
    out_dir.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(repo_root / job["script"])]
    script_args_val = job["script_args"] or ""
    if parent_dep is not None and parent_dep["out_dir"] and "{train_out}" in script_args_val:
        script_args_val = script_args_val.replace("{train_out}", parent_dep["out_dir"])
    extra_args = shlex.split(script_args_val) if script_args_val else []
    if not any(a == "--out-dir" or a.startswith("--out-dir=") for a in extra_args):
        cmd.extend(["--out-dir", str(out_dir)])
    cmd.extend(extra_args)
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONUNBUFFERED="1",
               RDS_OUT_DIR=str(out_dir), COLAB_OUT_DIR=str(out_dir))
    if parent_dep is not None and parent_dep["out_dir"]:
        env["COLAB_TRAIN_OUT_DIR"] = parent_dep["out_dir"]
        env["RDS_TRAIN_OUT_DIR"] = parent_dep["out_dir"]
    log = hub_dir / "logs" / f"{job['id']}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    launch_err = False
    with log.open("ab") as stream:
        try:
            proc = subprocess.Popen(cmd, cwd=repo_root, env=env, stdin=subprocess.DEVNULL,
                                    stdout=stream, stderr=subprocess.STDOUT, **_WIN_KW)
            previous = signal.signal(signal.SIGTERM, lambda *_: proc.terminate()) if os.name != "nt" else None
            try:
                rc = proc.wait(timeout=job["timeout_sec"] or None)
            except subprocess.TimeoutExpired:
                proc.terminate()
                rc = 124
            finally:
                if previous is not None:
                    signal.signal(signal.SIGTERM, previous)
        except OSError as exc:
            rc, note, launch_err = 1, f"cannot launch local job: {exc}", True
            stream.write((note + "\n").encode("utf-8"))
    if not launch_err:
        note = _extract_error_from_log(log, rc, prefix="local")
    with _db(hub_dir) as db:
        with db:
            db.execute("BEGIN IMMEDIATE")
            final_status = _finish(db, job, rc, 0, note, owner_pid=os.getpid())
        if final_status == "done":
            _write_job_provenance(db, job["id"])
    if final_status is None:
        return rc
    _notify_completion(dict(job), final_status, rc, note)
    try:
        dispatch_tick(hub_dir, vault=vault)
    except HUB_ERRORS as exc:
        print(f"Local hub backfill failed: {exc}", file=sys.stderr)
    return rc

def _resolve_vault(vault):
    raw = vault or rds_profile.profile_str("vault", "")
    return Path(raw).expanduser().resolve() if raw else None

def _status(hub_dir, vault, *, refresh=False, render_dashboard=True):
    # Strictly read-only: never call _reconcile() or mutate runner_pid/last_note during status queries.
    with _db(hub_dir) as db:
        pool = fetch_pool_state(hub_dir, force_live_usage=True) if refresh else fetch_pool_state(hub_dir)
        return _summary(db, pool, vault, render_dashboard=render_dashboard)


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
    files = (
        Path(__file__).resolve(), HERE / "colab_hub_planning.py", HERE / "colab_hub_board.py",
        HERE / "command_center.py", HERE / "vault_html.py",
        HERE / "vault_html_assets.py", HERE / "vault_html_views.py",
    )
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

def _kill_remote_job_pg(session, remote_dir):
    """Terminate only one co-packed job's remote worker process group without stopping the shared VM."""
    if not session or not remote_dir:
        return False
    kill_py = (
        "import os, signal\n"
        "from pathlib import Path\n"
        f"p = Path({remote_dir!r}) / 'worker.pid'\n"
        "if p.is_file():\n"
        "    pid = int(p.read_text(encoding='utf-8').strip())\n"
        "    if pid > 1:\n"
        "        try:\n"
        "            os.killpg(pid, signal.SIGKILL)\n"
        "        except ProcessLookupError:\n"
        "            pass\n"
    )
    try:
        res = _remote_python(session, kill_py)
        return res.returncode == 0 or _session_missing(res)
    except (OSError, subprocess.TimeoutExpired):
        return False


def _cancel(hub_dir, vault, job_id):
    kill_remote: tuple[str, str] | None = None
    retire_session = ""
    stop_session = ""
    with _db(hub_dir) as db, _lock(hub_dir / "dispatch.lock", wait=True):
        db.execute("BEGIN IMMEDIATE")
        job = db.execute(
            "SELECT status, runner_pid, reattach_pending, session, remote_dir, allocated_gpu FROM jobs WHERE id=?",
            (job_id,),
        ).fetchone()
        if not job or job["status"] not in {"queued", "running"}:
            raise ValueError(f"job is not queued or running: {job_id}")
        leased = bool(job["session"] and db.execute("SELECT 1 FROM leases WHERE session=?", (job["session"],)).fetchone())
        other_running = (
            db.execute(
                "SELECT count(*) FROM jobs WHERE session=? AND status='running' AND id != ?",
                (job["session"], job_id),
            ).fetchone()[0]
            if job["session"] else 0
        )
        alive = _pid_alive(job["runner_pid"])
        if alive:
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(job["runner_pid"]), "/T", "/F"], check=True, **_WIN_KW)
            else:
                os.kill(job["runner_pid"], signal.SIGTERM)
        act = decide_cancel_session_action(
            leased=leased,
            job_was_running=(job["status"] == "running"),
            is_local=(job["allocated_gpu"] == "LOCAL"),
            alive=alive,
            is_windows=(os.name == "nt"),
            had_watcher_or_reattach=bool(job["runner_pid"] or job["reattach_pending"]),
            other_running=bool(other_running),
        )
        if act["defer_signal"]:
            db.execute("UPDATE jobs SET last_note=? WHERE id=?", (CANCEL_REQUESTED, job_id))
        elif act["kill_remote_pg"]:
            kill_remote = (job["session"], job["remote_dir"] or "")
            db.execute("UPDATE jobs SET runner_pid=NULL, reattach_pending=0, last_note='cancelling remote process...' WHERE id=?", (job_id,))
            db.commit()
        else:
            db.execute(
                "UPDATE jobs SET status='cancelled', runner_pid=NULL, reattach_pending=0, finished_at=?, last_note='cancelled by user' WHERE id=?",
                (_now(), job_id),
            )
            if act["mark_idle"]:
                _mark_lease_idle(db, job["session"])
            elif act["retire_lease"]:
                db.execute("UPDATE leases SET idle_since=? WHERE session=?", (RETIRING_LEASE, job["session"]))
                retire_session = job["session"]
            elif act["stop_nonleased"]:
                stop_session = job["session"] or ""
            db.commit()
    if kill_remote:
        killed_ok = _kill_remote_job_pg(*kill_remote)
        with _db(hub_dir) as db, _lock(hub_dir / "dispatch.lock", wait=True):
            if killed_ok:
                db.execute(
                    "UPDATE jobs SET status='cancelled', finished_at=?, last_note='cancelled by user' WHERE id=?",
                    (_now(), job_id),
                )
                still_running = bool(
                    db.execute("SELECT 1 FROM jobs WHERE session=? AND status='running'", (kill_remote[0],)).fetchone()
                )
                if not still_running:
                    _mark_lease_idle(db, kill_remote[0])
            else:
                db.execute(
                    "UPDATE jobs SET reattach_pending=1, last_note='cancel_failed: remote process group could not be verified terminated' WHERE id=?",
                    (job_id,),
                )
            db.commit()
        if not killed_ok:
            if vault:
                _status(hub_dir, vault)
            return 1
    elif retire_session:
        with _db(hub_dir) as db:
            _retire_lease(db, retire_session)
    elif stop_session:
        _stop_session(stop_session)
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
            has_running = bool(
                active.get(name)
                or db.execute("SELECT 1 FROM jobs WHERE session=? AND status='running'", (name,)).fetchone()
            )
            if not guard_session_stop_or_retire(other_running=has_running, force=force):
                print(f"Lease {name} has running jobs; use --force to release it", file=sys.stderr)
                rc = 1
            elif _stop_session(name):
                with db:
                    db.execute("DELETE FROM leases WHERE session=?", (name,))
                    if force:
                        db.execute("""UPDATE jobs SET status='failed', runner_pid=NULL, reattach_pending=0,
                                                     finished_at=?, last_note=?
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
    script_path = (repo / script).resolve()
    if not script_path.is_file():
        print(f"script not found: {script_path}", file=sys.stderr)
        return 2
    eval_script = ""
    eval_sha256 = ""
    if getattr(args, "then_eval", None) is not None:
        raw_eval = args.then_eval
        if ".." in raw_eval.parts:
            raise ValueError("--then-eval must be relative to --repo-root")
        if raw_eval.is_absolute() or raw_eval.anchor:
            resolved_eval = raw_eval.expanduser().resolve()
            if not resolved_eval.is_relative_to(repo):
                raise ValueError("--then-eval must be relative to --repo-root")
            eval_script = resolved_eval.relative_to(repo).as_posix()
        else:
            eval_script = raw_eval.as_posix()
        eval_path = (repo / eval_script).resolve()
        if not eval_path.is_file():
            print(f"--then-eval script not found: {eval_path}", file=sys.stderr)
            return 2
        eval_sha256 = hashlib.sha256(eval_path.read_bytes()).hexdigest()
    pack = args.pack or script
    if os.name == "nt":
        pack, args.data_files = pack.replace("\\", "/"), args.data_files.replace("\\", "/")
    tiers = [tier.strip() for tier in args.gpus.split(",")]
    max_pack_mb = float(getattr(args, "max_pack_mb", DEFAULT_MAX_PACK_MB))
    if any(tier not in GPUS for tier in tiers) or args.timeout < 0 or max_pack_mb < 0:
        raise ValueError("invalid --gpus, --timeout, or --max-pack-mb")
    raw_plan = getattr(args, "table_plan", None)
    if getattr(args, "stage", "explore") == "stage2" or raw_plan is not None:
        plan_path = None
        if raw_plan is not None:
            plan_path = raw_plan.expanduser().resolve() if raw_plan.is_absolute() else (repo / raw_plan).resolve()
        checker = runpy.run_path(str(HERE / "data_shortcut_probe.py"))["check_stage2_table_plan"]
        rep = checker(plan_path, stage="stage2", repo_root=repo)
        if not rep["ok"]:
            print(f"stage2 table-plan gate failed ({', '.join(rep['missing'])}): {rep['action']}", file=sys.stderr)
            return 2
    script_sha256 = hashlib.sha256(script_path.read_bytes()).hexdigest()
    if not getattr(args, "force", False):
        tripped, root_err, count = _check_repeat_crash_breaker(hub_dir, repo, script, args.script_args, script_sha256)
        if tripped:
            print(
                f"repeat-crash circuit breaker: {script} ({args.script_args or 'no args'}) failed {count}x "
                f"consecutively with identical sha256={script_sha256[:12]} and root error: {root_err}\n"
                f"Fix the script/args or pass --force to override.",
                file=sys.stderr,
            )
            return 2
    extra_pack_serialized = _serialize_extra_pack(args.extra_pack, repo)
    if any(tier != "LOCAL" for tier in tiers) and max_pack_mb > 0:
        pack_bytes, top_items = _estimate_pack_bytes(repo, pack, extra_pack_serialized, args.data_files)
        limit_bytes = int(max_pack_mb * 1024 * 1024)
        if pack_bytes > limit_bytes:
            top_hint = ", ".join(f"{name} ({sz / (1024 * 1024):.1f} MB)" for sz, name in top_items)
            print(
                f"bundle size {pack_bytes / (1024 * 1024):.1f} MB exceeds --max-pack-mb {max_pack_mb:g} MB"
                + (f" (largest: {top_hint})" if top_hint else "")
                + "; move large data/checkpoints out of --pack/--extra-pack or pass --max-pack-mb <MB> to override",
                file=sys.stderr,
            )
            return 2
    if args.smoke:
        try:
            _run_preflight_smoke(
                script, repo, pack, extra_pack_serialized, args.data_files,
                shlex.split(args.smoke_args), expect_ckpt=args.expect_ckpt, expect_json=args.expect_json,
            )
        except (OSError, RuntimeError, ValueError) as exc:
            print(f"smoke failed: {exc}", file=sys.stderr)
            return 2
    stage = getattr(args, "stage", "explore") or "explore"
    exclusive_val = 1 if (args.exclusive or stage == "stage2") else 0
    workload = build_workload_profile(args)
    workload["stage"] = stage
    depends_on = ",".join(d.strip() for d in (args.after or "").split(",") if d.strip())
    if depends_on:
        with _db(hub_dir) as db:
            for dep_id in depends_on.split(","):
                if not db.execute("SELECT 1 FROM jobs WHERE id=?", (dep_id,)).fetchone():
                    raise ValueError(f"--after dependency job not found: {dep_id}")
    keep_session = -1 if args.keep_gpu is None else int(args.keep_gpu)
    if eval_script and args.keep_gpu is None:
        # Keep the training VM warm only until the chained eval finishes (ephemeral on non-retain GPUs).
        keep_session = 1
        workload["ephemeral_lease"] = True
    inputs_sha256 = _compute_inputs_sha256(repo, script, pack, extra_pack_serialized, args.data_files)
    job_id = f"job_{datetime.now():%Y%m%d_%H%M%S}_{uuid4().hex[:6]}"
    eval_job_id = ""
    with _db(hub_dir) as db:
        db.execute("""INSERT INTO jobs (id, name, project, repo_root, script, pack, data_files, pip_packages,
                      script_args, out_dir, gpus, strategy, priority, timeout_sec, max_wait_sec, status, created_at,
                      keep_session, idle_lease_sec, exclusive, workload_json, high_mem, extra_pack, setup_cmd,
                      depends_on, script_sha256, inputs_sha256, stage)
                      VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                   (job_id, args.name or args.script.stem, args.project or repo.name, str(repo), script, pack,
                    args.data_files, args.pip, args.script_args, str(args.out_dir.expanduser().resolve()),
                    ",".join(tiers), args.strategy, args.priority, args.timeout, args.max_wait_sec, _now(),
                    keep_session, args.idle_lease_sec, exclusive_val, json.dumps(workload), int(bool(args.high_mem)),
                    extra_pack_serialized, args.setup_cmd, depends_on, script_sha256, inputs_sha256, stage))
        if eval_script:
            eval_job_id = f"job_{datetime.now():%Y%m%d_%H%M%S}_{uuid4().hex[:6]}"
            eval_pack_items = [p.strip() for p in pack.split(",") if p.strip()]
            if eval_script not in eval_pack_items:
                eval_pack_items.append(eval_script)
            eval_pack_csv = ",".join(eval_pack_items)
            eval_inputs_sha256 = _compute_inputs_sha256(repo, eval_script, eval_pack_csv, extra_pack_serialized, args.data_files)
            eval_out = (args.then_eval_out_dir.expanduser().resolve()
                        if getattr(args, "then_eval_out_dir", None) is not None
                        else (args.out_dir.expanduser().resolve() / "eval"))
            eval_name = (getattr(args, "then_eval_name", "") or f"{args.name or args.script.stem}_eval")
            eval_keep = -1 if args.keep_gpu is None else int(args.keep_gpu)
            eval_exclusive = 1 if stage == "stage2" else 0
            eval_workload = dict(workload, vram_gb=min(float(workload.get("vram_gb", 6.0)), 4.0), pack_high_gpu=True)
            eval_workload.pop("ephemeral_lease", None)
            db.execute("""INSERT INTO jobs (id, name, project, repo_root, script, pack, data_files, pip_packages,
                          script_args, out_dir, gpus, strategy, priority, timeout_sec, max_wait_sec, status, created_at,
                          keep_session, idle_lease_sec, exclusive, workload_json, high_mem, extra_pack, setup_cmd,
                          depends_on, script_sha256, inputs_sha256, stage)
                          VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                       (eval_job_id, eval_name, args.project or repo.name, str(repo), eval_script, eval_pack_csv,
                        args.data_files, args.pip, getattr(args, "then_eval_args", ""), str(eval_out),
                        ",".join(tiers), args.strategy, args.priority, args.timeout, args.max_wait_sec, _now(),
                        eval_keep, args.idle_lease_sec, eval_exclusive, json.dumps(eval_workload), int(bool(args.high_mem)),
                        extra_pack_serialized, args.setup_cmd, job_id, eval_sha256, eval_inputs_sha256, stage))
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
    if eval_job_id:
        job["chained_eval_id"] = eval_job_id
    chain_note = f" + CHAINED_EVAL {eval_job_id} after={job_id}" if eval_job_id else ""
    print(json.dumps(job, ensure_ascii=False) if args.json else
          f"SUBMITTED {job_id} status={job['status']} account={job['account'] or '-'} gpu={job['allocated_gpu'] or job['gpus']}{chain_note}")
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
            state = _status(hub_dir, vault, refresh=args.refresh_usage,
                            render_dashboard=not getattr(args, "no_render_dashboard", False))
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
