"""Colab Hub SQLite WAL state store, Z3/PyBoolOps safety guards, WSL/pool transport, and core scheduler."""

from __future__ import annotations

import base64, errno, hashlib, json, os, re, shlex, sqlite3, subprocess, sys, time
from collections import Counter
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path

sys.dont_write_bytecode = True

REPO_ROOT = Path(__file__).resolve().parents[3]
OPS_DIR = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from rds.compute import fleet as _fleet, hardware as _hw  # noqa: E402
from rds.kernel import fs as _kfs, profile as rds_profile  # noqa: E402
from . import plan as _plan, runtime as colab_runtime  # noqa: E402

_WIN_KW = _hw.WIN_NO_WINDOW
probe_local_gpu = _hw.probe_local_gpu
_pid_alive = _kfs.pid_alive

HUB_ERRORS = (OSError, ValueError, RuntimeError, subprocess.SubprocessError, sqlite3.Error)
GPUS = {"H100", "A100", "G4", "L4", "T4", "CPU_HIGHMEM", "CPU", "LOCAL"}
LOCAL_ACCOUNT, LOCAL_SESSION = "local", "local_gpu"
HEARTBEAT_INTERVAL_SEC, ORPHAN_GRACE_SEC, RETIRING_LEASE = 480, 300.0, -1.0
ALLOC_TIMEOUT_SEC = int(os.environ.get("COLAB_HUB_ALLOC_TIMEOUT_SEC", "60"))
CANCEL_REQUESTED = "cancellation requested"
POOL = '"$COLAB_POOL" --colab-command "$COLAB"'
SIGNAL_DETACH_CODES, POLL_DETACH_CODE, RECOVERY_DETACH_CODE = {129, 130, 143}, 75, 76
UNACKED_DETACH_CODES = (*sorted(SIGNAL_DETACH_CODES), POLL_DETACH_CODE, RECOVERY_DETACH_CODE)

_ENTITLEMENT_RE = re.compile(
    r"backend rejected accelerator|entitlement|no quota|insufficient (?:quota|balance|credit)"
    r"|quota exceeded|compute units? (?:exhausted|depleted)|out of compute units|\b400\b", re.I,
)
_ERR_503_RE = re.compile(
    r"\b(?:502|503|504)\b|service unavailable|bad gateway|gateway timeout|timed out|deadline exceeded|overloaded", re.I,
)
_ERR_412_RE = re.compile(
    r"\b(?:412|429)\b|allocation refused|precondition failed|resource exhausted|too many requests|capacity", re.I,
)

SCHEMA = """CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, project TEXT NOT NULL, repo_root TEXT NOT NULL,
    script TEXT NOT NULL, pack TEXT NOT NULL, data_files TEXT NOT NULL, pip_packages TEXT NOT NULL,
    script_args TEXT NOT NULL, out_dir TEXT NOT NULL, gpus TEXT NOT NULL, strategy TEXT NOT NULL,
    priority INTEGER NOT NULL DEFAULT 0, timeout_sec INTEGER NOT NULL DEFAULT 14400, max_wait_sec INTEGER NOT NULL DEFAULT 28800,
    status TEXT NOT NULL, session TEXT, account TEXT, allocated_gpu TEXT, runner_pid INTEGER,
    attempts INTEGER NOT NULL DEFAULT 0, last_note TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL,
    started_at TEXT, finished_at TEXT, exit_code INTEGER, salvaged_count INTEGER NOT NULL DEFAULT 0,
    keep_session INTEGER NOT NULL DEFAULT -1, idle_lease_sec INTEGER NOT NULL DEFAULT 7200, exclusive INTEGER NOT NULL DEFAULT 0,
    workload_json TEXT NOT NULL DEFAULT '{}', remote_dir TEXT NOT NULL DEFAULT '', high_mem INTEGER NOT NULL DEFAULT 0,
    extra_pack TEXT NOT NULL DEFAULT '', setup_cmd TEXT NOT NULL DEFAULT '', depends_on TEXT NOT NULL DEFAULT '',
    script_sha256 TEXT NOT NULL DEFAULT '', inputs_sha256 TEXT NOT NULL DEFAULT '', reattach_pending INTEGER NOT NULL DEFAULT 0,
    stage TEXT NOT NULL DEFAULT 'explore', copacked_siblings TEXT NOT NULL DEFAULT '[]', prelaunch_failures INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS leases (
    session TEXT PRIMARY KEY, account TEXT NOT NULL, gpu TEXT NOT NULL, idle_lease_sec INTEGER NOT NULL DEFAULT 7200,
    created_at TEXT NOT NULL, idle_since REAL, last_heartbeat REAL NOT NULL, ephemeral INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS gpu_cooldowns (
    account TEXT NOT NULL, gpu TEXT NOT NULL, fail_count INTEGER NOT NULL DEFAULT 0,
    cooldown_until REAL NOT NULL DEFAULT 0, last_error TEXT NOT NULL DEFAULT '', PRIMARY KEY (account, gpu)
);
CREATE TABLE IF NOT EXISTS alloc_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT, account TEXT NOT NULL, gpu TEXT NOT NULL, ts REAL NOT NULL
)"""

_JOB_MIGRATIONS = (
    ("remote_dir", "TEXT NOT NULL DEFAULT ''"), ("high_mem", "INTEGER NOT NULL DEFAULT 0"), ("extra_pack", "TEXT NOT NULL DEFAULT ''"),
    ("setup_cmd", "TEXT NOT NULL DEFAULT ''"), ("depends_on", "TEXT NOT NULL DEFAULT ''"), ("script_sha256", "TEXT NOT NULL DEFAULT ''"),
    ("inputs_sha256", "TEXT NOT NULL DEFAULT ''"), ("reattach_pending", "INTEGER NOT NULL DEFAULT 0"), ("stage", "TEXT NOT NULL DEFAULT 'explore'"),
    ("copacked_siblings", "TEXT NOT NULL DEFAULT '[]'"), ("prelaunch_failures", "INTEGER NOT NULL DEFAULT 0"),
)


class _PyBoolOps:
    """Boolean algebra carrier shared between live runtime guards and Z3 symbolic proofs."""

    and_ = staticmethod(lambda *xs: all(xs))
    or_ = staticmethod(lambda *xs: any(xs))
    not_ = staticmethod(lambda x: not x)
    eq = staticmethod(lambda a, b: a == b)
    ne = staticmethod(lambda a, b: a != b)
    lt = staticmethod(lambda a, b: a < b)
    ge = staticmethod(lambda a, b: a >= b)


def guard_session_stop_or_retire(*, other_running, force=False, ops=_PyBoolOps):
    """I1 guard: never stop a VM or retire a lease while a co-packed sibling job is running (unless --force)."""
    return ops.or_(ops.not_(other_running), force)


def decide_run_job_session_action(
    *, leased, rc, has_session, is_ephemeral, in_retain_tiers, has_chain_dep, other_running,
    ops=_PyBoolOps, _stop_guard=None,
):
    """Multi-branch post-job session/lease transition shared by _run_job and Z3 verification."""
    stop_fn = _stop_guard if _stop_guard is not None else guard_session_stop_or_retire
    can_stop = stop_fn(other_running=other_running, ops=ops)
    fatal_lease = ops.and_(leased, ops.or_(ops.lt(rc, 0), ops.ge(rc, 125)))
    retire_fatal = ops.and_(fatal_lease, can_stop)
    retire_ephemeral = ops.and_(
        leased, ops.not_(retire_fatal), is_ephemeral, ops.not_(in_retain_tiers), can_stop, ops.not_(has_chain_dep),
    )
    mark_idle = ops.and_(leased, ops.not_(retire_fatal), ops.not_(retire_ephemeral))
    stop_nonleased = ops.and_(ops.not_(leased), ops.ne(rc, 0), has_session, can_stop)
    return {
        "retire_fatal": retire_fatal, "retire_ephemeral": retire_ephemeral,
        "mark_idle": mark_idle, "stop_nonleased": stop_nonleased,
    }


def decide_cancel_session_action(
    *, leased, job_was_running, is_local, alive, is_windows, had_watcher_or_reattach, other_running,
    ops=_PyBoolOps, _stop_guard=None,
):
    """Multi-branch cancel session/lease transition shared by _cancel and Z3 verification."""
    stop_fn = _stop_guard if _stop_guard is not None else guard_session_stop_or_retire
    can_stop = stop_fn(other_running=other_running, ops=ops)
    defer_signal = ops.and_(leased, alive, ops.not_(is_windows), can_stop)
    immediate = ops.not_(defer_signal)
    kill_remote_pg = ops.and_(
        immediate, leased, job_was_running, ops.not_(is_local),
        ops.or_(ops.not_(can_stop), ops.not_(had_watcher_or_reattach)),
    )
    mark_idle = ops.and_(immediate, leased, can_stop, ops.not_(had_watcher_or_reattach), ops.not_(kill_remote_pg))
    retire_lease = ops.and_(immediate, leased, can_stop, had_watcher_or_reattach)
    stop_nonleased = ops.and_(immediate, ops.not_(leased), job_was_running, ops.not_(is_local), can_stop)
    return {
        "defer_signal": defer_signal, "kill_remote_pg": kill_remote_pg,
        "mark_idle": mark_idle, "retire_lease": retire_lease, "stop_nonleased": stop_nonleased,
    }


def is_unacked_detach_rc(rc, *, ops=_PyBoolOps):
    """I2 classifier: watcher exit codes whose remote worker/artifacts are still unacknowledged."""
    return ops.or_(*(ops.eq(rc, code) for code in UNACKED_DETACH_CODES))


def guard_reconcile_preserves_remote(
    *, is_status_query, pid_alive, is_local, has_session, cancel_requested, probe_is_true, probe_is_none,
    ops=_PyBoolOps,
):
    """I2 guard: status queries, live watchers, and True/None remote probes preserve running state & artifacts."""
    return ops.or_(
        is_status_query, pid_alive,
        ops.and_(ops.not_(is_local), has_session, ops.not_(cancel_requested), ops.or_(probe_is_true, probe_is_none)),
    )


def guard_watcher_cas(
    *, status_is_running, current_pid_is_null, current_pid_eq_actor, is_initial_claim=False, ops=_PyBoolOps
):
    """I3 guard: initial claim accepts NULL or self; post-claim writes require strict non-NULL self ownership."""
    pid_ok = (
        ops.or_(current_pid_is_null, current_pid_eq_actor) if is_initial_claim
        else ops.and_(ops.not_(current_pid_is_null), current_pid_eq_actor)
    )
    return ops.and_(status_is_running, pid_ok)


def make_bound_guards(hub_globals: dict) -> dict[str, object]:
    """Return per-instance decision wrappers bound to hub_globals (safe across repeated runpy loads)."""
    def _decide_run_job(**kw):
        return decide_run_job_session_action(
            **kw, _stop_guard=hub_globals.get("guard_session_stop_or_retire", guard_session_stop_or_retire),
        )

    def _decide_cancel(**kw):
        return decide_cancel_session_action(
            **kw, _stop_guard=hub_globals.get("guard_session_stop_or_retire", guard_session_stop_or_retire),
        )

    return {"decide_run_job_session_action": _decide_run_job, "decide_cancel_session_action": _decide_cancel}


def _now():
    return datetime.now().isoformat(sep=" ", timespec="seconds")


def _write_atomic(path, content):
    _kfs.atomic_write_text(Path(path), content, encoding="utf-8", newline="\n")


def _resolve_vault(vault):
    raw = vault or rds_profile.profile_str("vault", "")
    return Path(raw).expanduser().resolve() if raw else None


@contextmanager
def _lock(path: Path, *, wait: bool = False):
    """Hold an OS advisory file lock until close, including automatic release on process death."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a+b") as fh:
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fh, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if exc.errno not in {errno.EACCES, errno.EAGAIN}:
                    raise
                if not wait:
                    yield False
                    return
                time.sleep(0.2)
        yield True


@contextmanager
def _db(hub_dir):
    hub_path = Path(hub_dir)
    hub_path.mkdir(parents=True, exist_ok=True)
    conn = _hw.open_wal_db(hub_path / "hub.db", timeout=5.0, foreign_keys=False)
    conn.isolation_level = ""
    with closing(conn) as db, db:
        db.executescript(SCHEMA)
        cols = {row[1] for row in db.execute("PRAGMA table_info(jobs)")}
        lcols = {row[1] for row in db.execute("PRAGMA table_info(leases)")}
        if any(c not in cols for c, _ in _JOB_MIGRATIONS) or "ephemeral" not in lcols:
            db.execute("BEGIN IMMEDIATE")
            cols = {row[1] for row in db.execute("PRAGMA table_info(jobs)")}
            for col_name, ddl in _JOB_MIGRATIONS:
                if col_name not in cols:
                    try:
                        db.execute(f"ALTER TABLE jobs ADD COLUMN {col_name} {ddl}")
                    except sqlite3.OperationalError as exc:
                        if "duplicate column name" not in str(exc).lower():
                            raise
            if "ephemeral" not in {row[1] for row in db.execute("PRAGMA table_info(leases)")}:
                try:
                    db.execute("ALTER TABLE leases ADD COLUMN ephemeral INTEGER NOT NULL DEFAULT 0")
                except sqlite3.OperationalError as exc:
                    if "duplicate column name" not in str(exc).lower():
                        raise
            db.commit()
        yield db


def read_hub_snapshot(hub_dir: Path | None = None, *, job_limit: int = 24) -> dict:
    """Strictly read-only snapshot of `hub.db` for `hub/collector.py` and `rds.compute.fleet` (never creates DB)."""
    resolved = Path(hub_dir) if hub_dir is not None else rds_profile.resolve_colab_hub_dir()
    db_path = resolved / "hub.db"
    counts = {"running": 0, "queued": 0, "done": 0, "failed": 0}
    empty = {"exists": False, "hub_dir": str(resolved), "counts": counts, "jobs": [], "leases": [], "local_running": []}
    if not db_path.is_file():
        return empty
    try:
        with closing(sqlite3.connect(str(db_path), timeout=2.0)) as conn:
            conn.row_factory = sqlite3.Row
            for r in conn.execute("SELECT status, COUNT(*) AS c FROM jobs GROUP BY status").fetchall():
                if (k := str(r["status"] or "").lower()) in counts:
                    counts[k] = int(r["c"])
            jobs = [dict(r) for r in conn.execute(
                "SELECT id, name, project, status, COALESCE(NULLIF(allocated_gpu, ''), gpus) AS gpu, account, "
                "started_at, last_note, COALESCE(NULLIF(finished_at, ''), NULLIF(started_at, ''), created_at) AS ts "
                "FROM jobs ORDER BY CASE status WHEN 'running' THEN 0 WHEN 'queued' THEN 1 ELSE 2 END, ts DESC LIMIT ?",
                (max(1, int(job_limit)),),
            ).fetchall()]
            try:
                leases = [dict(r) for r in conn.execute("SELECT session, account, gpu, idle_since FROM leases ORDER BY account, session").fetchall()]
            except sqlite3.Error:
                leases = []
            try:
                q_loc = "SELECT id, name, project, runner_pid, started_at FROM jobs WHERE status='running' AND allocated_gpu='LOCAL'"
                local_running = [dict(r) for r in conn.execute(q_loc).fetchall()]
            except sqlite3.Error:
                local_running = []
    except sqlite3.Error:
        return empty
    return {"exists": True, "hub_dir": str(resolved), "counts": counts, "jobs": jobs, "leases": leases, "local_running": local_running}


def _bash(command):
    prefix = ['export PATH="$HOME/.local/bin:$PATH"'] + [
        f'export {v}="${{{v}:-$HOME/.local/bin/{e}}}"' for v, e in (("COLAB", "colab"), ("COLAB_POOL", "colab-pool"), ("COLAB_ACCOUNT_CLI", "colab-account"))
    ]
    if proxy := colab_runtime.resolve_colab_proxy_url():
        prefix.extend(f"export {k}={shlex.quote(proxy)}" for k in ("HTTP_PROXY", "HTTPS_PROXY"))
    script = "; ".join([*prefix, command])
    if os.name == "nt" and not os.environ.get("COLAB_HUB_BASH"):
        encoded = base64.b64encode(script.encode("utf-8")).decode("ascii")
        distro = (os.environ.get("COLAB_HUB_WSL_DISTRO") or rds_profile.profile_str("colab_wsl_distro", "")).strip()
        return [*(["wsl", "-d", distro, "--"] if distro else ["wsl", "--"]), "bash", "-c", f"printf %s {encoded} | base64 -d | bash"]
    return [*(["bash"] if os.name != "nt" else [os.environ["COLAB_HUB_BASH"]]), "-c", script]


def _pool_command(command):
    return subprocess.run(
        _bash(command), stdin=subprocess.DEVNULL, capture_output=True,
        encoding="utf-8", errors="replace", timeout=ALLOC_TIMEOUT_SEC, check=False, **_WIN_KW,
    )


def _remote_python(session, source):
    return _pool_command(
        f"script=$(mktemp) || exit; trap 'rm -f -- \"$script\"' EXIT; "
        f"printf %s {shlex.quote(source)} > \"$script\" && {POOL} exec {shlex.quote(session)} --timeout 30 -f \"$script\""
    )


def _keepalive_session(session):
    """Return False for a missing session and None for a retryable failure."""
    if (direct := colab_runtime.ping_session(session)) is not None:
        return direct
    try:
        result = _remote_python(session, 'print("KEEPALIVE")\n')
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"Colab keepalive {session} failed: {exc}", file=sys.stderr)
        return None
    if result.returncode == 0:
        return True
    if _plan._session_missing(result):
        return False
    print(f"Colab keepalive {session} exited {result.returncode}: {result.stderr}", file=sys.stderr)
    return None


def probe_remote_gpu(session):
    query = ["nvidia-smi", "--query-gpu=utilization.gpu,utilization.memory,memory.free", "--format=csv,noheader,nounits"]
    try:
        result = _remote_python(session, f"import subprocess\nprint(subprocess.check_output({query!r}, text=True).strip())\n")
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"Colab GPU probe {session} failed: {exc}", file=sys.stderr)
        return None
    if result.returncode == 0:
        for line in _plan._strip_ansi(result.stdout).splitlines():
            if match := re.fullmatch(r"\s*(\d+(?:\.\d+)?),\s*(\d+(?:\.\d+)?),\s*(\d+(?:\.\d+)?)\s*", line):
                return dict(zip(("gpu_util", "mem_util", "free_mib"), map(float, match.groups())))
    print(f"Colab GPU probe {session} returned no metrics (exit {result.returncode}): {result.stderr}", file=sys.stderr)
    return None


def fetch_pool_state(hub_dir: Path, *, force_live_usage: bool = False) -> dict:
    if fixture := os.environ.get("COLAB_HUB_POOL_JSON_FILE"):
        return json.loads(Path(fixture).read_text(encoding="utf-8-sig"))
    hub_dir.mkdir(parents=True, exist_ok=True)
    stamp, cache, refresh = hub_dir / "usage_stamp.txt", hub_dir / "pool_cache.json", ""
    with _lock(hub_dir / "usage.lock", wait=force_live_usage) as acquired:
        if acquired and (force_live_usage or not stamp.exists() or time.time() - stamp.stat().st_mtime >= 120):
            stamp.touch()
            refresh = 'timeout 12 "$COLAB_ACCOUNT_CLI" list --usage >/dev/null 2>&1 || true; '
    try:
        result = _pool_command(refresh + f"{POOL} list --cached --json")
        stdout_clean = _plan._strip_ansi(result.stdout).lstrip()
        if result.returncode not in {0, 1} or not stdout_clean.startswith("{"):
            raise RuntimeError(f"pool list exited {result.returncode}: {_plan._clean_cli_text(result.stderr)}")
        data = json.loads(stdout_clean)
        if not isinstance(data, dict) or not isinstance(data.get("accounts") or [], list):
            raise ValueError("invalid Colab pool JSON")
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
        if not cache.is_file():
            raise RuntimeError(f"cannot read Colab pool state: {exc}") from exc
        print(f"Using cached Colab pool state: {exc}", file=sys.stderr)
        try:
            cached = json.loads(cache.read_text(encoding="utf-8-sig"))
            if not isinstance(cached, dict) or not isinstance(cached.get("accounts") or [], list):
                raise ValueError("invalid cached pool JSON")
            return cached
        except (OSError, ValueError) as cexc:
            raise RuntimeError(f"cannot read Colab pool state ({exc}); pool_cache.json corrupt ({cexc})") from exc
    _write_atomic(cache, stdout_clean)
    return data


def _kill_remote_job_pg(session, remote_dir):
    """Terminate only one co-packed job's remote worker process group; require explicit stop verification."""
    if not session or not remote_dir:
        return False
    kill_py = (
        f"import os, signal\nfrom pathlib import Path\np = Path({remote_dir!r}) / 'worker.pid'\n"
        "if not p.is_file():\n    print('COLAB_KILL_STATUS:MISSING_PID')\nelse:\n"
        "    try:\n        pid = int(p.read_text(encoding='utf-8').strip())\n    except (OSError, ValueError):\n"
        "        pid = 0\n    if pid <= 1:\n        print('COLAB_KILL_STATUS:INVALID_PID')\n    else:\n"
        "        try:\n            os.killpg(pid, signal.SIGKILL)\n            print('COLAB_KILL_STATUS:KILLED')\n"
        "        except ProcessLookupError:\n            print('COLAB_KILL_STATUS:NOT_RUNNING')\n"
        "        except PermissionError:\n            print('COLAB_KILL_STATUS:PERMISSION_DENIED')\n"
    )
    try:
        res = _remote_python(session, kill_py)
        if _plan._session_missing(res):
            return True
        if res.returncode != 0:
            return False
        out = _plan._strip_ansi(res.stdout or "")
        return ("COLAB_KILL_STATUS:KILLED" in out) or ("COLAB_KILL_STATUS:NOT_RUNNING" in out)
    except (OSError, subprocess.TimeoutExpired):
        return False


def _has_running(db, session, *, exclude_job_id=None) -> bool:
    if exclude_job_id is not None:
        return bool(db.execute("SELECT 1 FROM jobs WHERE session=? AND status='running' AND id!=?", (session, exclude_job_id)).fetchone())
    return bool(db.execute("SELECT 1 FROM jobs WHERE session=? AND status='running'", (session,)).fetchone())


def _local_pool_owner(db, hub_dir=None):
    hd = Path(hub_dir) if hub_dir is not None else None
    if hd is None:
        try:
            row = db.execute("PRAGMA database_list").fetchone()
            hd = Path(row[2]).parent if (row and row[2]) else None
        except Exception:
            hd = None
    return "colab_hub:local_pool" if hd is None else f"colab_hub:local_pool:{hashlib.sha256(str(hd.resolve()).lower().encode('utf-8')).hexdigest()[:10]}"


def _fleet_lease_ctx():
    try:
        return _fleet, _fleet._default_lease_path()
    except Exception:
        return None, None


def _release_local_pool_if_idle(db, alloc_gpu, hub_dir=None):
    if alloc_gpu == "LOCAL" and not db.execute("SELECT 1 FROM jobs WHERE allocated_gpu='LOCAL' AND status='running' LIMIT 1").fetchone():
        fl, lpath = _fleet_lease_ctx()
        if fl:
            fl.release_slot(_local_pool_owner(db, hub_dir), lease_path=lpath)


def _finish(db, job, rc, count, note, *, owner_pid=None):
    status = "done" if rc == 0 else "salvaged" if count else "failed"
    cur_row = db.execute("SELECT status, runner_pid, allocated_gpu, last_note FROM jobs WHERE id=?", (job["id"],)).fetchone()
    alloc_gpu = (cur_row["allocated_gpu"] if cur_row else None) or (job.get("allocated_gpu") if isinstance(job, dict) else None)
    eff_status = "cancelled" if (cur_row and cur_row["last_note"] == CANCEL_REQUESTED) else status
    if owner_pid is not None:
        if not cur_row:
            return None
        observed_pid = cur_row["runner_pid"]
        if not guard_watcher_cas(
            status_is_running=(cur_row["status"] == "running"), current_pid_is_null=(observed_pid is None),
            current_pid_eq_actor=(observed_pid == owner_pid), is_initial_claim=False,
        ):
            return None
        cur = db.execute(
            "UPDATE jobs SET status=CASE WHEN last_note=? THEN 'cancelled' ELSE ? END, "
            "runner_pid=NULL, reattach_pending=0, exit_code=?, salvaged_count=?, finished_at=?, last_note=? "
            "WHERE id=? AND status='running' AND runner_pid IS ?",
            (CANCEL_REQUESTED, status, rc, count, _now(), note, job["id"], observed_pid),
        )
        if cur.rowcount:
            _release_local_pool_if_idle(db, alloc_gpu)
        return eff_status if cur.rowcount else None
    db.execute(
        "UPDATE jobs SET status=CASE WHEN last_note=? THEN 'cancelled' ELSE ? END, "
        "runner_pid=NULL, reattach_pending=0, exit_code=?, salvaged_count=?, finished_at=?, last_note=? "
        "WHERE id=? AND status='running'",
        (CANCEL_REQUESTED, status, rc, count, _now(), note, job["id"]),
    )
    _release_local_pool_if_idle(db, alloc_gpu)
    return eff_status


def probe_session_alive(session, remote_dir=""):
    """Check whether a remote Colab session still exists (fast lock-free HTTPS ping first)."""
    if (direct := colab_runtime.ping_session(session)) is not None:
        return direct
    rdir = remote_dir or f"/content/{session}"
    check_py = (
        f"from pathlib import Path\np = Path({rdir!r})\n"
        "print('ALIVE' if (p / '_worker_wrapper.py').exists() or (p / 'run.rc').exists() or (p / 'worker.pid').exists() else 'READY')\n"
    )
    try:
        res = _remote_python(session, check_py)
    except (OSError, subprocess.TimeoutExpired):
        return None
    out_clean = _plan._strip_ansi(res.stdout)
    return True if (res.returncode == 0 and ("ALIVE" in out_clean or "READY" in out_clean)) else (False if _plan._session_missing(res) else None)


def _reconcile(db, *, hub_dir=None, vault=None, spawn_workers=True, pool=None, now_ts=None, stopped_out=None):
    stop_nonleased: list[str] = []
    for job in db.execute("SELECT * FROM jobs WHERE status='running'").fetchall():
        old_pid, raw_note, age_sec = job["runner_pid"], str(job["last_note"] or ""), _plan._job_age_sec(job, now_ts=now_ts)
        has_track_flag = bool(
            old_pid is not None or job["reattach_pending"] or raw_note == CANCEL_REQUESTED
            or raw_note.startswith("cancel_failed:") or any(tok in raw_note for tok in _plan._DETACH_NOTE_TOKENS)
        )
        if not has_track_flag and age_sec < ORPHAN_GRACE_SEC:
            continue
        pid_alive, is_local, has_session = _pid_alive(old_pid), job["allocated_gpu"] == "LOCAL", bool(job["session"])
        was_cancel_attempt = raw_note.startswith("cancel_failed:") or (raw_note == "cancelling remote process..." and age_sec >= ORPHAN_GRACE_SEC)
        cancel_req = raw_note == CANCEL_REQUESTED
        pool_vanished = (
            not pid_alive and not is_local and has_session and age_sec >= ORPHAN_GRACE_SEC
            and _plan._session_absent_from_complete_pool(pool, job["session"], job["account"])
        )
        alive = None if (pid_alive or is_local or not has_session or cancel_req) else (False if pool_vanished else probe_session_alive(job["session"], job["remote_dir"] or ""))
        if guard_reconcile_preserves_remote(
            is_status_query=False, pid_alive=pid_alive, is_local=is_local, has_session=has_session,
            cancel_requested=cancel_req, probe_is_true=(alive is True), probe_is_none=(alive is None),
        ):
            if pid_alive:
                if job["reattach_pending"] or any(tok in raw_note for tok in _plan._DETACH_NOTE_TOKENS):
                    with db:
                        db.execute(
                            "UPDATE jobs SET reattach_pending=0, last_note='reattached; watching remote session' "
                            "WHERE id=? AND status='running' AND runner_pid=?", (job["id"], old_pid),
                        )
                continue
            if was_cancel_attempt:
                if alive is True and _kill_remote_job_pg(job["session"], job["remote_dir"] or ""):
                    with db:
                        cur = db.execute(
                            "UPDATE jobs SET status='cancelled', runner_pid=NULL, reattach_pending=0, exit_code=NULL, salvaged_count=0, "
                            "finished_at=?, last_note='cancelled by user' WHERE id=? AND status='running' AND runner_pid IS ?",
                            (_now(), job["id"], old_pid),
                        )
                        if cur.rowcount and has_session and not is_local and guard_session_stop_or_retire(other_running=_has_running(db, job["session"])):
                            db.execute("UPDATE leases SET idle_since=? WHERE session=?", (RETIRING_LEASE, job["session"]))
                else:
                    with db:
                        db.execute(
                            "UPDATE jobs SET runner_pid=NULL, reattach_pending=1, last_note=? WHERE id=? AND status='running' AND runner_pid IS ?",
                            (raw_note, job["id"], old_pid),
                        )
                continue
            if alive is True and spawn_workers and hub_dir is not None:
                with db:
                    try:
                        pid = _spawn(hub_dir, vault, "_run-job", job["id"], "--reattach").pid
                    except OSError as exc:
                        db.execute(
                            "UPDATE jobs SET runner_pid=NULL, reattach_pending=1, last_note=? WHERE id=? AND status='running' AND runner_pid IS ?",
                            (f"reattach spawn failed: {exc}", job["id"], old_pid),
                        )
                    else:
                        db.execute(
                            "UPDATE jobs SET runner_pid=?, reattach_pending=0, last_note=? WHERE id=? AND status='running' AND runner_pid IS ?",
                            (pid, "reattaching after local restart", job["id"], old_pid),
                        )
                continue
            fallback_note = "local watcher lost; awaiting reattach" if alive is True else "local watcher lost; awaiting remote probe"
            keep_note = raw_note if "awaiting artifact recovery" in raw_note else fallback_note
            with db:
                db.execute(
                    "UPDATE jobs SET runner_pid=NULL, reattach_pending=1, last_note=? WHERE id=? AND status='running' AND runner_pid IS ?",
                    (keep_note, job["id"], old_pid),
                )
            continue
        with db:
            cnt = 0 if (cancel_req or was_cancel_attempt) else _plan._salvaged(job)
            end_status = "cancelled" if (cancel_req or was_cancel_attempt) else ("salvaged" if cnt else "failed")
            end_note = (
                "cancelled (remote session gone)" if was_cancel_attempt
                else ("runner exited unexpectedly (remote session vanished)" if pool_vanished else "runner exited unexpectedly")
            )
            cur = db.execute(
                "UPDATE jobs SET status=?, runner_pid=NULL, reattach_pending=0, exit_code=NULL, salvaged_count=?, "
                "finished_at=?, last_note=? WHERE id=? AND status='running' AND runner_pid IS ?",
                (end_status, cnt, _now(), end_note, job["id"], old_pid),
            )
            if cur.rowcount and is_local:
                _release_local_pool_if_idle(db, "LOCAL", hub_dir=hub_dir)
            if cur.rowcount and has_session and not is_local and guard_session_stop_or_retire(other_running=_has_running(db, job["session"])):
                if db.execute("UPDATE leases SET idle_since=? WHERE session=?", (RETIRING_LEASE, job["session"])).rowcount == 0:
                    stop_nonleased.append(job["session"])
    for sess in dict.fromkeys(stop_nonleased):
        if guard_session_stop_or_retire(other_running=_has_running(db, sess)):
            if _stop_session(sess) and stopped_out is not None:
                stopped_out.add(sess)


def _allocate(job, candidates, session, *, db=None, now_ts=None, account_last_alloc=None):
    colab_tiers = [t.strip() for t in str(job["gpus"] or "").split(",") if t.strip() and t.strip() != "LOCAL"]
    if not colab_tiers:
        return None, None, "waiting for local GPU"
    if not candidates:
        return None, None, "all accounts at capacity or below CU threshold"
    now_ts = time.time() if now_ts is None else now_ts
    px = colab_runtime.check_colab_proxy_health()
    if not px.get("ok"):
        return None, None, f"proxy unhealthy ({px.get('error') or 'unreachable'}); skipping alloc cooldown"
    gap_sec = float(os.environ.get("COLAB_HUB_ALLOC_GAP_SEC", "0" if "PYTEST_CURRENT_TEST" in os.environ else "15"))
    skipped_cd, consec_timeouts = [], 0
    for tier in colab_tiers:
        for account in candidates:
            if db is not None and (cd := _plan.is_gpu_cooled_down(db, account, tier, now_ts=now_ts))[0]:
                skipped_cd.append(f"{account}/{tier}({int(cd[1])}s:{cd[2]})")
                continue
            if account_last_alloc is not None and gap_sec > 0 and (last_t := account_last_alloc.get(account)) is not None and (now_ts - last_t) < gap_sec:
                skipped_cd.append(f"{account}/{tier}(stagger)")
                continue
            if (rl := _plan._alloc_rate_limited(db, account, now_ts))[0]:
                skipped_cd.append(f"{account}/{tier}(rate-cap {rl[1]}/{rl[2]}/h)")
                continue
            command = f"{POOL} {shlex.join(_plan.build_colab_alloc_args(session, account, tier, high_mem=(bool(job['high_mem']) if 'high_mem' in job.keys() else False)))}"
            _plan._record_alloc_attempt(db, account, tier, now_ts)
            try:
                result = _pool_command(command)
                for _ in range(2):
                    if result.returncode == 75:
                        time.sleep(3)
                        result = _pool_command(command)
            except subprocess.TimeoutExpired:
                consec_timeouts += 1
                if db is not None:
                    _plan.record_gpu_failure(db, account, tier, "transport-timeout", transport=True, now_ts=now_ts)
                skipped_cd.append(f"{account}/{tier}(transport-timeout)")
                if consec_timeouts >= 2:
                    return None, None, f"transport/proxy stalled ({consec_timeouts} consecutive timeouts; aborting tick)"
                continue
            except OSError as exc:
                return None, None, f"allocation {tier} on {account}: {exc}"
            consec_timeouts = 0
            if result.returncode == 0:
                if account_last_alloc is not None:
                    account_last_alloc[account] = time.time()
                if db is not None:
                    _plan.clear_gpu_cooldown(db, account, tier)
                return account, tier, f"allocated {tier} on {account}"
            detail = _plan._clean_cli_text(f"{result.stderr or ''}\n{result.stdout or ''}") or f"exit {result.returncode}"
            if _ENTITLEMENT_RE.search(detail):
                if db is not None:
                    _plan.record_gpu_failure(db, account, tier, "entitlement-400", entitlement=True, now_ts=now_ts)
                skipped_cd.append(f"{account}/{tier}(entitlement-400)")
                continue
            is_503, is_412 = bool(_ERR_503_RE.search(detail)), bool(_ERR_412_RE.search(detail))
            if result.returncode == 69 or is_503 or is_412:
                if db is not None and (is_503 or is_412):
                    _plan.record_gpu_failure(db, account, tier, "503" if is_503 else "412", severe=is_503, now_ts=now_ts)
                skipped_cd.append(f"{account}/{tier}({'503' if is_503 else ('412' if is_412 else 'no-gpu')})")
                continue
            return None, None, f"allocation {tier} on {account}: {detail[:240]}"
    cd_hint = f" [cooldown: {', '.join(skipped_cd[:4])}]" if skipped_cd else ""
    return None, None, f"waiting for {','.join(colab_tiers)} across {len(candidates)} account(s){cd_hint}"


def _spawn(hub_dir, vault, *args):
    from . import cli as _cli, jobs as _jobs  # noqa: PLC0415

    return _cli._spawn_detached(hub_dir, vault, args, script_path=OPS_DIR / "colab_hub.py", daemon_alive_fn=_jobs._daemon_alive)


def _stop_session(session):
    try:
        result = _pool_command(f"{POOL} stop {shlex.quote(session)}")
        if result.returncode == 0 or _plan._session_missing(result):
            return True
        print(f"Colab stop {session} exited {result.returncode}: {result.stderr.strip()}", file=sys.stderr)
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"Colab stop {session} failed: {exc}", file=sys.stderr)
    return False


def _retire_lease(db, session, *, exclude_job_id=None):
    """Remove a failed lease from admission only when no running sibling remains, retrying stop if needed."""
    with db:
        if not guard_session_stop_or_retire(other_running=_has_running(db, session, exclude_job_id=exclude_job_id)):
            db.execute("UPDATE leases SET idle_since=NULL WHERE session=?", (session,))
            return False
    stopped = _stop_session(session)
    with db:
        if not guard_session_stop_or_retire(other_running=_has_running(db, session, exclude_job_id=exclude_job_id)):
            db.execute("UPDATE leases SET idle_since=NULL WHERE session=?", (session,))
            return False
        if stopped:
            db.execute("DELETE FROM leases WHERE session=?", (session,))
        elif exclude_job_id is None:
            db.execute("UPDATE leases SET idle_since=? WHERE session=?", (RETIRING_LEASE, session))
    return stopped


def _active_by_session(db):
    return dict(db.execute("SELECT session, count(*) FROM jobs WHERE status='running' GROUP BY session"))


def _vm_counts(db):
    return Counter(account for _, account in db.execute(
        "SELECT COALESCE(session, id), account FROM jobs WHERE status='running' AND account != ? UNION SELECT session, account FROM leases", (LOCAL_ACCOUNT,),
    ))


def _has_queued_dependent(db, job_id, *, exclude_job_id=None):
    return any(
        (not exclude_job_id or r["id"] != exclude_job_id) and any(d == job_id for _, d in _plan.parse_depends_on(r["depends_on"]))
        for r in db.execute("SELECT id, depends_on FROM jobs WHERE status='queued' AND depends_on != ''")
    )


def _has_pending_chain_dependent(db, session):
    parents = {r[0] for r in db.execute("SELECT id FROM jobs WHERE session=? AND status IN ('running', 'done')", (session,))}
    return bool(parents) and any(
        any(d in parents for _, d in _plan.parse_depends_on(raw))
        for (raw,) in db.execute("SELECT depends_on FROM jobs WHERE status='queued' AND depends_on != ''")
    )


def _done_dependency(db, job):
    raw = str(job["depends_on"] if "depends_on" in job.keys() else "").strip()
    for mode, dep_id in _plan.parse_depends_on(raw):
        if mode == "ok" and (row := db.execute("SELECT * FROM jobs WHERE id=? AND status='done'", (dep_id,)).fetchone()) is not None:
            return row
    return None


def _maintain_leases(db, *, now_ts=None, pool=None, handled_out=None):
    now_ts = time.time() if now_ts is None else now_ts
    active = _active_by_session(db)
    vanished_names = _plan._extract_pool_sessions((pool or {}).get("vanished")) if isinstance(pool, dict) else set()
    released = False
    for lease in db.execute("SELECT * FROM leases").fetchall():
        session = lease["session"]
        if not guard_session_stop_or_retire(other_running=bool(active.get(session) or _has_running(db, session))):
            db.execute(
                "UPDATE leases SET idle_since=NULL WHERE session=? AND idle_since IS NOT NULL "
                "AND EXISTS (SELECT 1 FROM jobs WHERE session=? AND status='running')", (session, session),
            )
            db.commit()
            continue
        lease_age = _plan._timestamp_age_sec(lease["created_at"], now_ts=now_ts)
        stale_age = lease["idle_since"] == RETIRING_LEASE or lease_age is None or lease_age >= ORPHAN_GRACE_SEC
        if stale_age and _plan._session_absent_from_complete_pool(pool, session, lease["account"]):
            if session in vanished_names:
                if handled_out is not None:
                    handled_out.add(session)
                released = _retire_lease(db, session) or released
            else:
                db.execute("DELETE FROM leases WHERE session=?", (session,))
                db.commit()
                released = True
            continue
        is_ephemeral = bool(lease["ephemeral"]) if "ephemeral" in lease.keys() else False
        if lease["idle_since"] == RETIRING_LEASE or (is_ephemeral and lease["gpu"] not in _plan.RETAIN_TIERS and not _has_pending_chain_dependent(db, session)):
            released = _retire_lease(db, session) or released
            continue
        idle_start = lease["idle_since"]
        if idle_start is None:
            db.execute("UPDATE leases SET idle_since=? WHERE session=? AND idle_since IS NULL", (now_ts, session))
            idle_start = now_ts
            db.commit()
        if now_ts - idle_start >= lease["idle_lease_sec"]:
            if guard_session_stop_or_retire(other_running=_has_running(db, session)) and _stop_session(session):
                db.execute("DELETE FROM leases WHERE session=?", (session,))
                released = True
        elif now_ts - lease["last_heartbeat"] >= HEARTBEAT_INTERVAL_SEC:
            alive = _keepalive_session(session)
            if alive is False:
                released = _retire_lease(db, session) or released
            elif alive:
                db.execute("UPDATE leases SET last_heartbeat=? WHERE session=?", (now_ts, session))
        db.commit()
    return released


def _workloads(rows):
    return [dict(json.loads(r["workload_json"]), exclusive=bool(r["exclusive"])) for r in rows]


def _find_lease(db, job, accounts):
    if job["keep_session"] == 0:
        return None, ""
    active = _active_by_session(db)
    leases = sorted(db.execute("SELECT * FROM leases").fetchall(), key=lambda r: (
        not accounts.get(r["account"], {}).get("primary"), bool(active.get(r["session"])), r["gpu"] != "H100", active.get(r["session"], 0), r["session"],
    ))
    candidate, tiers = dict(json.loads(job["workload_json"]), exclusive=bool(job["exclusive"])), job["gpus"].split(",")
    for lease in leases:
        gpu, session, idle = lease["gpu"], lease["session"], lease["idle_since"]
        if not _plan.lease_tier_admits(gpu, tiers, pack_high_gpu=bool(candidate.get("pack_high_gpu", True))):
            continue
        if idle is not None and (idle == RETIRING_LEASE or time.time() - idle >= lease["idle_lease_sec"]):
            continue
        existing = _workloads(db.execute("SELECT workload_json, exclusive FROM jobs WHERE session=? AND status='running'", (session,)))
        admits, note = _plan.evaluate_lease_packing(gpu, existing, candidate)
        if admits:
            live_metrics = None if gpu in _plan.CPU_TIERS else probe_remote_gpu(session)
            live_ok, live_note = (True, note) if gpu in _plan.CPU_TIERS else _plan._live_packing_headroom(candidate, live_metrics, require_live=True)
            dead_cpu = gpu in _plan.CPU_TIERS and probe_session_alive(session) is False
            if dead_cpu or not live_ok:
                admits, note = False, ("CPU lease session vanished; retiring" if dead_cpu else live_note)
                if (dead_cpu or (live_metrics is None and probe_session_alive(session) is False)) and not existing and guard_session_stop_or_retire(other_running=False):
                    with db:
                        db.execute("UPDATE leases SET idle_since=? WHERE session=?", (RETIRING_LEASE, session))
            elif existing and gpu not in _plan.CPU_TIERS:
                note = live_note
        if admits:
            return lease, note
    return None, ""


def _mark_lease_idle(db, session):
    now = time.time()
    db.execute(
        "UPDATE leases SET last_heartbeat=?, idle_since=CASE WHEN EXISTS (SELECT 1 FROM jobs WHERE session=? AND status='running') THEN NULL ELSE ? END "
        "WHERE session=? AND (idle_since IS NULL OR idle_since>=0)", (now, session, now, session),
    )


def _keep_gpu(job, gpu):
    return False if gpu == "LOCAL" else (job["keep_session"] == 1 or (job["keep_session"] == -1 and gpu in (_plan.RETAIN_TIERS | _plan.CPU_TIERS)))


def _try_local_allocation(db, job, live_local, hub_dir=None):
    fl, lpath = _fleet_lease_ctx()
    if fl is not None:
        own_pool = _local_pool_owner(db, hub_dir)
        ext = [l for l in fl.load_leases(lease_path=lpath) if l.get("host") == "local" and l.get("gpu_index") is not None and l.get("owner") != own_pool]
        if ext:
            return False, f"local GPU reserved by fleet lease ({ext[0].get('owner')})"
    existing = _workloads(db.execute("SELECT workload_json, exclusive FROM jobs WHERE allocated_gpu='LOCAL' AND status='running'"))
    return _plan.evaluate_local_admission(existing, dict(json.loads(job["workload_json"]), exclusive=bool(job["exclusive"])), live_local)


def _activate(db, hub_dir, vault, job, session, account, gpu, note, spawn_workers, *, reuse=False):
    from . import jobs as _jobs  # noqa: PLC0415

    stop_fresh, acquired_pool = False, False
    fl, lpath = _fleet_lease_ctx() if gpu == "LOCAL" else (None, None)
    pool_owner = _local_pool_owner(db, hub_dir) if gpu == "LOCAL" else ""
    with db:
        db.execute("BEGIN IMMEDIATE")
        cur_row = db.execute("SELECT status FROM jobs WHERE id=?", (job["id"],)).fetchone()
        if not cur_row or cur_row["status"] != "queued":
            return False
        if reuse and not db.execute("SELECT 1 FROM leases WHERE session=? AND (idle_since IS NULL OR idle_since>=0)", (session,)).fetchone():
            return False
        if fl is not None and not db.execute("SELECT 1 FROM jobs WHERE allocated_gpu='LOCAL' AND status='running' LIMIT 1").fetchone():
            if not any(l.get("host") == "local" and l.get("gpu_index") == 0 and l.get("owner") == pool_owner for l in fl.load_leases(lease_path=lpath)):
                if not fl.reserve_slot("local", 0, task=job["name"], owner=pool_owner, ttl_min=240, lease_path=lpath).get("ok"):
                    return False
                acquired_pool = True
        changed = db.execute(
            "UPDATE jobs SET status='running', session=?, account=?, allocated_gpu=?, started_at=?, attempts=attempts+1, last_note=? WHERE id=? AND status='queued'",
            (session, account, gpu, _now(), note, job["id"]),
        ).rowcount
        if changed:
            _jobs._record_copack_overlap(db, session, job["id"])
        keep = reuse or _keep_gpu(job, gpu)
        if changed and keep:
            ephemeral = int(bool(json.loads(job["workload_json"] or "{}").get("ephemeral_lease")) and gpu not in _plan.RETAIN_TIERS and not reuse)
            db.execute(
                "INSERT INTO leases (session, account, gpu, idle_lease_sec, created_at, last_heartbeat, ephemeral) VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(session) DO UPDATE SET idle_since=NULL, idle_lease_sec=excluded.idle_lease_sec, last_heartbeat=excluded.last_heartbeat",
                (session, account, gpu, job["idle_lease_sec"], _now(), time.time(), ephemeral),
            )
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
        if not changed and acquired_pool and fl is not None:
            fl.release_slot(pool_owner, lease_path=lpath)
        if not changed and not reuse and gpu != "LOCAL":
            stop_fresh = guard_session_stop_or_retire(other_running=_has_running(db, session))
    if stop_fresh:
        _stop_session(session)
    return bool(changed)


def dispatch_tick(hub_dir, *, vault=None, spawn_workers=True, force_refresh=False):
    from . import jobs as _jobs  # noqa: PLC0415

    hub_dir, vault = Path(hub_dir), _resolve_vault(vault)
    with _db(hub_dir) as db, _lock(hub_dir / "dispatch.lock", wait=force_refresh) as acquired:
        if not acquired:
            return _jobs._summary(db, fetch_pool_state(hub_dir, force_live_usage=force_refresh), vault)
        _reconcile(db, hub_dir=hub_dir, vault=vault, spawn_workers=spawn_workers)
        released = _maintain_leases(db)
        q_sql = "SELECT * FROM jobs WHERE status='queued' ORDER BY priority DESC, created_at, rowid"
        queued_jobs = db.execute(q_sql).fetchall()
        needs_colab = any(any(t != "LOCAL" for t in j["gpus"].split(",")) for j in queued_jobs) or bool(
            db.execute("SELECT 1 FROM jobs WHERE status='running' AND allocated_gpu!='LOCAL' UNION ALL SELECT 1 FROM leases LIMIT 1").fetchone()
        )
        pool = {"accounts": [], "limits": {"max_per_account": 5, "max_sessions": 16}, "total": {"assignments": 0}}
        if needs_colab or vault is not None or force_refresh:
            try:
                pool = fetch_pool_state(hub_dir, force_live_usage=force_refresh or released)
            except HUB_ERRORS:
                if needs_colab:
                    raise
        if _plan._pool_inspection_complete(pool):
            managed_rows = db.execute(
                "SELECT session, account FROM jobs WHERE status='running' AND allocated_gpu!='LOCAL' AND session IS NOT NULL UNION SELECT session, account FROM leases"
            ).fetchall()
            reaped_zombies, handled_vanished = False, set()
            if any(_plan._session_absent_from_complete_pool(pool, r["session"], r["account"]) for r in managed_rows):
                _reconcile(db, hub_dir=hub_dir, vault=vault, spawn_workers=spawn_workers, pool=pool, stopped_out=handled_vanished)
                reaped_zombies = bool(handled_vanished) or _maintain_leases(db, pool=pool, handled_out=handled_vanished)
                queued_jobs = db.execute(q_sql).fetchall()
            if _jobs._reap_vanished_hub_sessions(db, pool, skip_sessions=handled_vanished):
                reaped_zombies = True
            if reaped_zombies:
                try:
                    pool = fetch_pool_state(hub_dir, force_live_usage=True)
                except HUB_ERRORS:
                    pass
        running, cap = _vm_counts(db), int((pool.get("limits") or {}).get("max_sessions") or 16)
        accounts, total = {a["name"]: a for a in pool.get("accounts") or []}, _plan._total_vms(pool, _vm_counts(db))
        local_metrics = probe_local_gpu() if any("LOCAL" in j["gpus"].split(",") for j in queued_jobs) else None
        account_last_alloc, failed_allocs = {}, 0
        max_failed = int(os.environ.get("COLAB_HUB_MAX_FAILED_ALLOC_PER_TICK", "0" if "PYTEST_CURRENT_TEST" in os.environ else "2"))
        for job in queued_jobs:
            wait = job["max_wait_sec"]
            if 0 < wait < (datetime.now() - datetime.fromisoformat(job["created_at"])).total_seconds():
                with db:
                    db.execute(
                        "UPDATE jobs SET status='failed', finished_at=?, last_note=? WHERE id=? AND status='queued'",
                        (_now(), f"exceeded max_wait_sec ({wait}s)", job["id"]),
                    )
                continue
            dep_kind, dep_note = _jobs._dependency_state(db, job)
            if dep_kind in {"wait", "blocked"}:
                with db:
                    if dep_kind == "wait":
                        db.execute("UPDATE jobs SET last_note=? WHERE id=? AND status='queued'", (dep_note, job["id"]))
                    else:
                        db.execute("UPDATE jobs SET status='failed', finished_at=?, last_note=? WHERE id=? AND status='queued'", (_now(), dep_note, job["id"]))
                continue
            tiers = job["gpus"].split(",")
            wants_local, colab_tiers = "LOCAL" in tiers, [t for t in tiers if t != "LOCAL"]
            if wants_local and tiers[0] == "LOCAL":
                admits, lnote = _try_local_allocation(db, job, local_metrics, hub_dir=hub_dir)
                if admits and _activate(db, hub_dir, vault, job, LOCAL_SESSION, LOCAL_ACCOUNT, "LOCAL", lnote, spawn_workers):
                    local_metrics = probe_local_gpu()
                    continue
                if not colab_tiers:
                    with db:
                        db.execute("UPDATE jobs SET attempts=attempts+1, last_note=? WHERE id=? AND status='queued'", (lnote, job["id"]))
                    continue
            if colab_tiers:
                lease, note = _find_lease(db, job, accounts)
                if lease and _activate(db, hub_dir, vault, job, lease["session"], lease["account"], lease["gpu"], note, spawn_workers, reuse=True):
                    continue
                is_cpu_only, max_cpu = all(t in _plan.CPU_TIERS for t in colab_tiers), max(1, int(os.environ.get("COLAB_HUB_MAX_CPU_LEASES", "1")))
                cur_cpu = db.execute("SELECT COUNT(*) FROM leases WHERE gpu IN ('CPU','CPU_HIGHMEM') AND (idle_since IS NULL OR idle_since>=0)").fetchone()[0] if is_cpu_only else 0
                if is_cpu_only and cur_cpu >= max_cpu:
                    note = f"waiting for reusable CPU lease ({cur_cpu}/{max_cpu} active; set COLAB_HUB_MAX_CPU_LEASES to scale)"
                elif total < cap:
                    if max_failed > 0 and failed_allocs >= max_failed:
                        note = f"deferred to next tick after {failed_allocs} failed alloc probe(s)"
                    else:
                        candidates = _plan.rank_accounts(pool, hub_running_counts=running, strategy=job["strategy"])
                        session = job["session"] or f"hub_{re.sub(r'[^A-Za-z0-9_]+', '_', job['name'])[:16]}_{job['id'][-6:]}"
                        account, gpu, note = _allocate(job, candidates, session, db=db, account_last_alloc=account_last_alloc)
                        if account and _activate(db, hub_dir, vault, job, session, account, gpu, note, spawn_workers):
                            running[account] = _plan._vm_count(accounts[account], running) + 1
                            total += 1
                            continue
                        failed_allocs += 1
                else:
                    note = f"global session cap {cap} reached"
            else:
                note = "waiting for local GPU"
            if wants_local and tiers[0] != "LOCAL":
                admits, lnote = _try_local_allocation(db, job, local_metrics, hub_dir=hub_dir)
                if admits and _activate(db, hub_dir, vault, job, LOCAL_SESSION, LOCAL_ACCOUNT, "LOCAL", lnote, spawn_workers):
                    local_metrics = probe_local_gpu()
                    continue
                note = f"{note}; {lnote}"
            with db:
                db.execute("UPDATE jobs SET attempts=attempts+1, last_note=? WHERE id=? AND status='queued'", (note, job["id"]))
        return _jobs._summary(db, pool, vault, running=running, total=total)
