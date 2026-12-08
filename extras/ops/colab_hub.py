"""Queue Colab jobs across projects and allocate pooled GPUs in priority order."""

from __future__ import annotations

import base64
from collections import Counter, deque
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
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
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import ops_common  # noqa: E402

rds_profile = ops_common.load_rds_profile()
_WIN_KW = ops_common.WIN_NO_WINDOW
probe_local_gpu = ops_common.probe_local_gpu
_pid_alive = ops_common.pid_alive
_lock = ops_common.file_lock

import colab_runtime  # noqa: E402
from colab_hub_planning import (  # noqa: E402
    COOLDOWN_ENTITLEMENT_SEC, COOLDOWN_NOGPU_BASE_SEC, COOLDOWN_SEVERE_BASE_SEC, CU_RATES,
    DEFAULT_IDLE_LEASE_SEC, DEFAULT_MAX_ALLOC_PER_HOUR, DEFAULT_MAX_PACK_MB, GPU_LIMITS,
    GPU_RANK, LOCAL_IDLE_MAX_MEM_MIB, LOCAL_IDLE_MAX_UTIL, LOCAL_MAX_TEMP_C, LOCAL_VRAM_RESERVE_MIB,
    MAX_PRELAUNCH_RETRIES, PRELAUNCH_RETRY_CODE,
    PROOFLINE_FIELDS, RETAIN_TIERS, STRATEGIES, _DETACH_NOTE_TOKENS, _PACK_IGNORE_DIRS,
    _alloc_rate_limited, _append_train_out_extra_pack, _check_launch_input_drift,
    _clean_cli_text, _compute_inputs_sha256, _estimate, _estimate_pack_bytes,
    _extract_error_from_log, _extract_pool_sessions, _job_age_sec, _live_packing_headroom,
    _load_proofline, _max_alloc_per_hour, _pool_inspection_complete, _proofline_gpu_for_tier,
    _record_alloc_attempt, _root_error_signature, _run_preflight_smoke, _salvaged,
    _serialize_extra_pack, _session_absent_from_complete_pool, _session_missing,
    _shell_extra_pack, _shell_path, _stage_data_files, _stage_extra_pack, _strip_ansi,
    _timestamp_age_sec, _to_wsl_path, _vm_count, _workload_vram, active_cooldowns,
    build_workload_profile, clear_gpu_cooldown, evaluate_lease_packing, evaluate_local_admission,
    is_gpu_cooled_down, lease_tier_admits, parse_depends_on, rank_accounts, record_gpu_failure,
)
from colab_hub_board import (  # noqa: E402
    BOARD, RETIRING_LEASE, SCHEMA, _attach_impl, _build_colab_runner_args, _colab_proxy_tag,
    _daemon_watch_mtimes as _daemon_watch_mtimes_impl, _db, _exec_local_process,
    _install_daemon as _install_daemon_impl, _notify_completion, _parser, _redirect_log_file,
    _spawn_detached, _spawn_log_name, _total_vms, _unmanaged_vms, _write_atomic,
    _write_job_provenance, print_status, render_board as _render_board_impl,
    sleep_or_wake, wake_daemon,
)


def _daemon_watch_mtimes():
    return _daemon_watch_mtimes_impl(Path(__file__).resolve())


def render_board(vault, state, running, *, render_dashboard=True):
    return _render_board_impl(vault, state, running, now_fn=_now, probe_local_fn=probe_local_gpu,
                              render_dashboard=render_dashboard)


def _install_daemon(args, hub_dir, vault):
    return _install_daemon_impl(args, hub_dir, vault, script_path=Path(__file__).resolve())


HUB_ERRORS = (OSError, ValueError, RuntimeError, subprocess.SubprocessError, sqlite3.Error)
GPUS = {"H100", "A100", "G4", "L4", "T4", "LOCAL"}
LOCAL_ACCOUNT = "local"
LOCAL_SESSION = "local_gpu"
HEARTBEAT_INTERVAL_SEC = 480
ALLOC_TIMEOUT_SEC = int(os.environ.get("COLAB_HUB_ALLOC_TIMEOUT_SEC", "60"))
SIGNAL_DETACH_CODES = {129, 130, 143}
POLL_DETACH_CODE = 75
RECOVERY_DETACH_CODE = 76
UNACKED_DETACH_CODES = (*sorted(SIGNAL_DETACH_CODES), POLL_DETACH_CODE, RECOVERY_DETACH_CODE)
CANCEL_REQUESTED = "cancellation requested"
ORPHAN_GRACE_SEC = 300.0
POOL = '"$COLAB_POOL" --colab-command "$COLAB"'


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


def _now():
    return datetime.now().isoformat(sep=" ", timespec="seconds")


def _bash(command):
    prefix = ['export PATH="$HOME/.local/bin:$PATH"']
    for var, executable in (("COLAB", "colab"), ("COLAB_POOL", "colab-pool"), ("COLAB_ACCOUNT_CLI", "colab-account")):
        prefix.append(f'export {var}="${{{var}:-$HOME/.local/bin/{executable}}}"')
    proxy = (
        os.environ.get("COLAB_PROXY")
        or rds_profile.profile_str("colab_proxy", "")
        or rds_profile.profile_str("http_proxy", "")
    )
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


def _keepalive_session(session):
    """Return False for a missing session and None for a retryable failure."""
    direct = colab_runtime.ping_session(session)
    if direct is not None:
        return direct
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


def probe_remote_gpu(session):
    query = ["nvidia-smi", "--query-gpu=utilization.gpu,utilization.memory,memory.free",
             "--format=csv,noheader,nounits"]
    try:
        result = _remote_python(session, f"import subprocess\nprint(subprocess.check_output({query!r}, text=True).strip())\n")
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


def probe_session_alive(session, remote_dir=""):
    """Check whether a remote Colab session still exists (fast lock-free HTTPS ping first)."""
    direct = colab_runtime.ping_session(session)
    if direct is not None:
        return direct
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
    px = colab_runtime.check_colab_proxy_health()
    if not px.get("ok"):
        return None, None, f"proxy unhealthy ({px.get('error') or 'unreachable'}); skipping alloc cooldown"
    default_gap = "0" if "PYTEST_CURRENT_TEST" in os.environ else "15"
    gap_sec = float(os.environ.get("COLAB_HUB_ALLOC_GAP_SEC", default_gap))
    skipped_cd = []
    consec_timeouts = 0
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
                consec_timeouts += 1
                if db is not None:
                    record_gpu_failure(db, account, tier, "transport-timeout", transport=True, now_ts=now_ts)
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
                    clear_gpu_cooldown(db, account, tier)
                return account, tier, f"allocated {tier} on {account}" + (f" [proxy: {p}]" if (p := _colab_proxy_tag()) else "")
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
    cd_hint = f" [cooldown: {', '.join(skipped_cd[:4])}]" + (f" [proxy: {p}]" if (p := _colab_proxy_tag()) else "") if skipped_cd else ""
    return None, None, f"waiting for {','.join(colab_tiers)} across {len(candidates)} account(s){cd_hint}"


def _spawn(hub_dir, vault, *args):
    return _spawn_detached(hub_dir, vault, args, script_path=Path(__file__).resolve(), daemon_alive_fn=_daemon_alive)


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
        if any(dep_id == job_id for _, dep_id in parse_depends_on(row["depends_on"])):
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
        if any(dep_id in parents for _, dep_id in parse_depends_on(raw_deps)):
            return True
    return False


def _done_dependency(db, job):
    raw = str(job["depends_on"] if "depends_on" in job.keys() else "").strip()
    if not raw:
        return None
    for mode, dep_id in parse_depends_on(raw):
        if mode != "ok":
            continue
        row = db.execute("SELECT * FROM jobs WHERE id=? AND status='done'", (dep_id,)).fetchone()
        if row is not None:
            return row
    return None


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
        if not lease_tier_admits(gpu, tiers, pack_high_gpu=bool(candidate.get("pack_high_gpu", True))):
            continue
        idle = lease["idle_since"]
        if idle is not None and (idle == RETIRING_LEASE or time.time() - idle >= lease["idle_lease_sec"]):
            continue
        existing = [dict(json.loads(row["workload_json"]), exclusive=bool(row["exclusive"]))
                    for row in db.execute("SELECT workload_json, exclusive FROM jobs WHERE session=? AND status='running'",
                                          (session,))]
        admits, note = evaluate_lease_packing(gpu, existing, candidate)
        if admits:
            live_metrics = probe_remote_gpu(session)
            live_ok, live_note = _live_packing_headroom(candidate, live_metrics, require_live=True)
            if not live_ok:
                admits, note = False, live_note
                if live_metrics is None and not existing and probe_session_alive(session) is False:
                    if guard_session_stop_or_retire(other_running=bool(existing)):
                        with db:
                            db.execute("UPDATE leases SET idle_since=? WHERE session=?", (RETIRING_LEASE, session))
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
    deps = parse_depends_on(job["depends_on"] if "depends_on" in job.keys() else "")
    if not deps:
        return "ready", ""
    for mode, dep_id in deps:
        row = db.execute("SELECT status FROM jobs WHERE id=?", (dep_id,)).fetchone()
        if row is None:
            return "blocked", f"dependency {dep_id} not found"
        st = row["status"]
        if st in {"queued", "running"}:
            return "wait", f"waiting on {dep_id} ({st})"
        if mode == "ok" and st != "done":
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
        failed_allocs_in_tick = 0
        max_failed_allocs = int(os.environ.get("COLAB_HUB_MAX_FAILED_ALLOC_PER_TICK", "0" if "PYTEST_CURRENT_TEST" in os.environ else "2"))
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
                    if max_failed_allocs > 0 and failed_allocs_in_tick >= max_failed_allocs:
                        note = f"deferred to next tick after {failed_allocs_in_tick} failed alloc probe(s)"
                    else:
                        candidates = rank_accounts(pool, hub_running_counts=running, strategy=job["strategy"])
                        name = re.sub(r"[^A-Za-z0-9_]+", "_", job["name"])[:16]
                        session = job["session"] or f"hub_{name}_{job['id'][-6:]}"
                        account, gpu, note = _allocate(job, candidates, session, db=db, account_last_alloc=account_last_alloc)
                        if account and _activate(db, hub_dir, vault, job, session, account, gpu, note, spawn_workers):
                            running[account] = _vm_count(accounts[account], running) + 1
                            total += 1
                            continue
                        failed_allocs_in_tick += 1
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

import colab_hub_cli as _colab_hub_cli  # noqa: E402

_colab_hub_cli.bind_hub(globals())

if __name__ == "__main__":
    raise SystemExit(main())
