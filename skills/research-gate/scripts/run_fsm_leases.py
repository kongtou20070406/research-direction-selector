"""Low-level OS process, file-lock, atomic JSON, and lease primitives for `run_fsm.py`."""

from __future__ import annotations

import contextlib
import ctypes
import json
import math
import os
import signal
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Callable

sys.dont_write_bytecode = True
_THIS_DIR = Path(__file__).resolve().parent
if str(_THIS_DIR) not in sys.path:
    sys.path.insert(0, str(_THIS_DIR))

from _gate_io import atomic_write_json as _gate_atomic_write_json  # noqa: E402
from _gate_io import iso_utc as _iso  # noqa: E402
from _gate_io import parse_iso_ts as _parse_ts  # noqa: E402

STATES = ("SEALED", "ACTIVE", "TERMINAL")
TERMINAL_STATUSES = ("succeeded", "failed", "timeout", "tampered", "abandoned")
STATE_FILE = "run_state.json"
META_FILE = "run_meta.json"
LOCK_FILE = ".run_state.lock"
DEFAULT_TTL_SEC = 1800
DEFAULT_LOCK_STALE_SEC = 30.0
DEFAULT_LOCK_TIMEOUT_SEC = 0.5
_HOST = socket.gethostname() or "localhost"
_WIN_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
_WIN_NEW_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)


class FsmError(RuntimeError):
    """Hard Exit-1 invariant violation in the experiment runtime FSM."""

    def __init__(self, code: str, message: str, *, rc: int = 1, errors: list[str] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.rc = int(rc) if rc else 1
        self.errors = list(errors) if errors else [message]

    def to_dict(self, **extra: Any) -> dict[str, Any]:
        return {
            "ok": False,
            "rc": self.rc,
            "code": self.code,
            "error": self.message,
            "errors": self.errors,
            **extra,
        }


def _now_ts(now: Any = None) -> float:
    parsed = time.time() if now is None else _parse_ts(now)
    if parsed is None:
        raise FsmError("UNVERIFIABLE_INTEGRITY", f"unparseable timestamp: {now!r}")
    return parsed


def _proc_info(pid: int | None) -> tuple[bool, float | None]:
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False, None
    if os.name == "nt":
        class _FT(ctypes.Structure):
            _fields_ = [("lo", ctypes.c_uint32), ("hi", ctypes.c_uint32)]

        with contextlib.suppress(Exception):
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            handle = k32.OpenProcess(0x1000, False, int(pid))
            if not handle:
                return (ctypes.get_last_error() == 5), None
            try:
                code = ctypes.c_ulong(0)
                c, e, k, u = _FT(), _FT(), _FT(), _FT()
                if k32.GetExitCodeProcess(handle, ctypes.byref(code)) and int(code.value) != 259:
                    return False, None
                ok = k32.GetProcessTimes(
                    handle, ctypes.byref(c), ctypes.byref(e), ctypes.byref(k), ctypes.byref(u)
                )
                ticks = ((int(c.hi) << 32) | int(c.lo)) if ok else 0
                start_ts = round((ticks - 116444736000000000) / 10_000_000.0, 3) if ticks > 0 else None
                return True, start_ts
            finally:
                k32.CloseHandle(handle)
        return True, None

    try:
        os.kill(int(pid), 0)
    except OSError as exc:
        return isinstance(exc, PermissionError), None

    with contextlib.suppress(Exception):
        txt = Path(f"/proc/{int(pid)}/stat").read_text(encoding="utf-8", errors="replace")
        fields = txt[txt.rfind(")") + 2 :].split()
        if fields and fields[0] == "Z":
            return False, None
        clk = float(os.sysconf("SC_CLK_TCK"))
        stat_lines = Path("/proc/stat").read_text(encoding="utf-8", errors="replace").splitlines()
        btime = next((float(ln.split()[1]) for ln in stat_lines if ln.startswith("btime ")), 0.0)
        start_ts = round(btime + int(fields[19]) / clk, 3) if clk > 0 else None
        return True, start_ts
    return True, None


def _process_matches(
    pid: int | None,
    expected_start: float | None,
    *,
    pid_alive_fn: Callable[[int], bool] | None = None,
) -> tuple[bool, str]:
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False, "missing_pid"
    os_alive, os_start = _proc_info(pid)
    alive = bool(pid_alive_fn(int(pid))) if pid_alive_fn is not None else os_alive
    if not alive:
        return False, "pid_dead"
    if expected_start is not None and os_start is not None and abs(os_start - float(expected_start)) > 2.0:
        return False, "process_start_time_mismatch"
    return True, "alive"


def _kill_process_tree(pid: int | None) -> tuple[list[int], list[int]]:
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0 or pid == os.getpid():
        return [], []
    with contextlib.suppress(Exception):
        scripts_dir = str(_THIS_DIR.parents[2] / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        import rds_swarm_runtime  # noqa: E402

        return rds_swarm_runtime.kill_process_tree(
            int(pid), None, pid_alive_fn=lambda p: _proc_info(p)[0]
        )
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            shell=False,
            creationflags=_WIN_NO_WINDOW,
            timeout=10,
            check=False,
        )
    else:
        for sig in (signal.SIGTERM, signal.SIGKILL):
            with contextlib.suppress(OSError):
                os.killpg(int(pid), sig)
            time.sleep(0.1)
    still_alive = [int(pid)] if _proc_info(int(pid))[0] else []
    return [int(pid)], still_alive


def _atomic_write_json(path: Path, data: Any) -> None:
    _gate_atomic_write_json(path, data, sort_keys=True, retries=10)


def _read_json_strict(path: Path, *, expected_type: type = dict) -> Any:
    try:
        obj = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise FsmError("UNVERIFIABLE_INTEGRITY", f"corrupt JSON at {path}: {exc}") from exc
    if not isinstance(obj, expected_type):
        raise FsmError("UNVERIFIABLE_INTEGRITY", f"unexpected JSON root type in {path}")
    return obj


def _try_recover_stale_lock(
    lock_path: Path,
    *,
    stale_sec: float,
    pid_alive_fn: Callable[[int], bool] | None,
) -> bool:
    wall_now = time.time()
    try:
        st = lock_path.lstat()
        orig_id = (int(st.st_dev), int(st.st_ino))
        raw_txt = lock_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False

    mtime_age = max(0.0, wall_now - float(st.st_mtime))
    min_corrupt_age = max(float(stale_sec), 30.0)
    info: dict[str, Any] | None = None
    with contextlib.suppress(ValueError):
        parsed = json.loads(raw_txt) if raw_txt.strip() else None
        if isinstance(parsed, dict):
            info = parsed

    if info and str(info.get("host") or "") not in ("", _HOST):
        return False
    hpid = info.get("pid") if info else None
    if not info or not (isinstance(hpid, int) and not isinstance(hpid, bool) and hpid > 0):
        if mtime_age <= min_corrupt_age:
            return False
    else:
        raw_ts = info.get("ts") if info.get("ts") is not None else info.get("timestamp")
        jts = _parse_ts(raw_ts)
        age = max(mtime_age, max(0.0, wall_now - jts)) if jts is not None else mtime_age
        alive, _ = _process_matches(hpid, info.get("process_start_time"), pid_alive_fn=pid_alive_fn)
        if age <= float(stale_sec) or alive:
            return False

    guard = lock_path.with_name(lock_path.name + ".recover")
    try:
        os.close(os.open(str(guard), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644))
    except OSError:
        with contextlib.suppress(OSError):
            if (wall_now - guard.lstat().st_mtime) > min_corrupt_age:
                guard.unlink(missing_ok=True)
        return False

    try:
        st2 = lock_path.lstat()
        if (int(st2.st_dev), int(st2.st_ino)) != orig_id:
            return False
        cur_txt = lock_path.read_text(encoding="utf-8", errors="replace")
        if cur_txt != raw_txt:
            return False
        if info and info.get("token") is not None:
            cur_obj = json.loads(cur_txt)
            if not isinstance(cur_obj, dict) or cur_obj.get("token") != info.get("token"):
                return False
        lock_path.unlink(missing_ok=True)
        return True
    except (OSError, ValueError):
        return False
    finally:
        with contextlib.suppress(OSError):
            guard.unlink(missing_ok=True)


@contextlib.contextmanager
def _file_lock(
    lock_path: Path,
    *,
    stale_sec: float = DEFAULT_LOCK_STALE_SEC,
    timeout_sec: float = DEFAULT_LOCK_TIMEOUT_SEC,
    pid_alive_fn: Callable[[int], bool] | None = None,
):
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex
    deadline = time.monotonic() + max(0.0, float(timeout_sec))
    lock_id: tuple[int, int] | None = None

    while True:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
            wall_now = time.time()
            payload = {
                "pid": os.getpid(),
                "host": _HOST,
                "process_start_time": _proc_info(os.getpid())[1],
                "ts": wall_now,
                "timestamp": _iso(wall_now),
                "token": token,
            }
            blob = (json.dumps(payload, sort_keys=True) + "\n").encode("utf-8")
            try:
                view = memoryview(blob)
                while view:
                    view = view[os.write(fd, view) :]
                os.fsync(fd)
                fst = os.fstat(fd)
                lock_id = (int(fst.st_dev), int(fst.st_ino))
            except BaseException:
                with contextlib.suppress(OSError):
                    os.close(fd)
                with contextlib.suppress(OSError):
                    lock_path.unlink(missing_ok=True)
                raise
            os.close(fd)
            break
        except FileExistsError:
            if _try_recover_stale_lock(lock_path, stale_sec=stale_sec, pid_alive_fn=pid_alive_fn):
                continue
            if time.monotonic() >= deadline:
                raise FsmError("LOCK_CONFLICT", f"concurrent writer lock held: {lock_path}")
            time.sleep(0.02)

    try:
        yield token
    finally:
        if lock_id is not None:
            with contextlib.suppress(OSError, ValueError):
                st2 = lock_path.lstat()
                if (int(st2.st_dev), int(st2.st_ino)) == lock_id:
                    cur = json.loads(lock_path.read_text(encoding="utf-8", errors="replace"))
                    if isinstance(cur, dict) and cur.get("token") == token:
                        lock_path.unlink(missing_ok=True)


def _infer_project_root(
    run_dir: Path,
    *,
    repo_root: Path | str | None = None,
    hint: dict[str, Any] | None = None,
) -> Path:
    if repo_root is not None:
        return Path(repo_root).expanduser().resolve()
    if isinstance(hint, dict) and str(hint.get("repo_root") or "").strip():
        return Path(str(hint["repo_root"])).expanduser().resolve()
    rd = run_dir.expanduser().resolve()
    for cand in [rd, *list(rd.parents)[:6]]:
        if (cand / ".rds").is_dir() or (cand / ".git").exists() or (cand / "program.json").is_file():
            return cand
    return rd.parent.parent if rd.parent.name == "runs" else rd.parent


def _lease_ttl_expired(rec: dict[str, Any], now_ts: float) -> bool:
    exp = _parse_ts(rec.get("expires_at"))
    hb = (
        _parse_ts(rec.get("heartbeat_at"))
        or _parse_ts(rec.get("acquired_at"))
        or _parse_ts(rec.get("started_at"))
    )
    ttl_deadline = (hb + float(rec.get("ttl_sec") or DEFAULT_TTL_SEC)) if hb is not None else None
    cands = [t for t in (exp, ttl_deadline) if t is not None]
    return bool(cands and now_ts >= min(cands))


def _lease_dead(
    rec: dict[str, Any],
    *,
    now_ts: float,
    pid_alive_fn: Callable[[int], bool] | None = None,
) -> tuple[bool, str]:
    if _lease_ttl_expired(rec, now_ts):
        return True, "ttl_expired"
    if str(rec.get("host") or "") in ("", "local", _HOST) and rec.get("pid") is not None:
        alive, reason = _process_matches(
            rec.get("pid"), rec.get("process_start_time"), pid_alive_fn=pid_alive_fn
        )
        if not alive:
            return True, reason
    return False, ""


def _lease_matches(rec: dict[str, Any], st: dict[str, Any]) -> bool:
    ltok = str(st.get("lease_token") or "")
    return bool(
        ltok
        and rec.get("lease_token") == ltok
        and str(rec.get("run_id") or "") == str(st.get("run_id") or "")
        and int(rec.get("attempt") or 0) == int(st.get("attempt") or 0)
        and str(rec.get("resource_key") or "") == str(st.get("resource_key") or "")
    )


def _mutate_leases(
    lease_path: Path,
    fn: Callable[[list[dict[str, Any]]], tuple[list[dict[str, Any]], Any, bool]],
    *,
    pid_alive_fn: Callable[[int], bool] | None = None,
) -> Any:
    with _file_lock(lease_path.with_name(".run_leases.lock"), pid_alive_fn=pid_alive_fn):
        rows = _read_json_strict(lease_path, expected_type=list) if lease_path.is_file() else []
        if any(not isinstance(x, dict) for x in rows):
            raise FsmError("UNVERIFIABLE_INTEGRITY", f"corrupt lease record in {lease_path}")
        new_rows, res, dirty = fn(rows)
        if dirty:
            _atomic_write_json(lease_path, new_rows)
        return res


def _has_valid_exit_receipt(rec: dict[str, Any], run_dir_override: Path | None = None) -> bool:
    raw_dir = run_dir_override or rec.get("run_dir")
    if not raw_dir:
        return False
    ec_path = Path(str(raw_dir)) / ".exit_code.json"
    if not ec_path.is_file() or ec_path.is_symlink():
        return False
    with contextlib.suppress(OSError, ValueError):
        obj = json.loads(ec_path.read_text(encoding="utf-8-sig"))
        if not isinstance(obj, dict):
            return False
        tok = str(rec.get("fencing_token") or rec.get("lease_token") or "")
        rc_val = obj.get("rc")
        return bool(
            tok
            and obj.get("fencing_token") == tok
            and isinstance(rc_val, int)
            and not isinstance(rc_val, bool)
        )
    return False


def _local_pid_alive(
    rec: dict[str, Any],
    *,
    pid_alive_fn: Callable[[int], bool] | None = None,
) -> bool:
    if str(rec.get("host") or "") not in ("", "local", _HOST) or rec.get("pid") is None:
        return False
    return _process_matches(
        rec.get("pid"), rec.get("process_start_time"), pid_alive_fn=pid_alive_fn
    )[0]


def _acquire_lease(
    lease_path: Path,
    *,
    run_id: str,
    run_dir: Path,
    resource_key: str,
    owner: str,
    attempt: int,
    ttl_sec: int,
    now_ts: float,
    pid_alive_fn: Callable[[int], bool] | None = None,
) -> dict[str, Any]:
    def _op(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any], bool]:
        rk = (resource_key or "local:default").strip() or "local:default"
        kept: list[dict[str, Any]] = []
        for rec in rows:
            if str(rec.get("resource_key") or "") != rk:
                kept.append(rec)
                continue
            if rec.get("resource_released"):
                if not _lease_ttl_expired(rec, now_ts):
                    kept.append(rec)
                continue
            if _local_pid_alive(rec, pid_alive_fn=pid_alive_fn):
                exp_note = (
                    " (ttl expired; run `reap --kill-expired` or wait)"
                    if _lease_ttl_expired(rec, now_ts)
                    else ""
                )
                raise FsmError(
                    "LEASE_CONFLICT",
                    f"resource {rk} leased by live process {rec.get('run_id')} "
                    f"(token={rec.get('lease_token')}, pid={rec.get('pid')}){exp_note}",
                )
            if not _lease_dead(rec, now_ts=now_ts, pid_alive_fn=pid_alive_fn)[0]:
                raise FsmError(
                    "LEASE_CONFLICT",
                    f"resource {rk} leased by {rec.get('run_id')} "
                    f"(token={rec.get('lease_token')}, pid={rec.get('pid')})",
                )
            if not _lease_ttl_expired(rec, now_ts) and _has_valid_exit_receipt(rec):
                kept.append({**rec, "resource_released": True})

        eff_ttl = max(1, int(ttl_sec))
        now_iso = _iso(now_ts)
        entry = {
            "lease_token": f"ft-{uuid.uuid4().hex[:16]}",
            "run_id": run_id,
            "run_dir": str(run_dir.resolve()),
            "owner": (owner or f"pid-{os.getpid()}").strip(),
            "host": _HOST,
            "resource_key": rk,
            "pid": os.getpid(),
            "process_start_time": _proc_info(os.getpid())[1],
            "attempt": int(attempt),
            "ttl_sec": eff_ttl,
            "acquired_at": now_iso,
            "expires_at": _iso(now_ts + eff_ttl),
            "heartbeat_at": now_iso,
            "resource_released": False,
        }
        return [*kept, entry], entry, True

    return _mutate_leases(lease_path, _op, pid_alive_fn=pid_alive_fn)


def _renew_lease_best_effort(
    rdir: Path,
    lease_path: Path,
    ftok: str,
    *,
    ttl_sec: int,
    pid_alive_fn: Callable[[int], bool] | None = None,
) -> None:
    now_ts = time.time()
    now_iso = _iso(now_ts)
    exp_iso = _iso(now_ts + max(1, int(ttl_sec)))
    with contextlib.suppress(FsmError, OSError):
        def _op(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], bool, bool]:
            updated = False
            for rec in rows:
                if rec.get("lease_token") == ftok and not _lease_ttl_expired(rec, now_ts):
                    rec["heartbeat_at"] = now_iso
                    rec["expires_at"] = exp_iso
                    updated = True
            return rows, updated, updated

        if _mutate_leases(lease_path, _op, pid_alive_fn=pid_alive_fn):
            with _file_lock(rdir / LOCK_FILE, pid_alive_fn=pid_alive_fn):
                st_cur = _read_json_strict(rdir / STATE_FILE)
                if st_cur.get("state") == "ACTIVE" and st_cur.get("fencing_token") == ftok:
                    st_cur["heartbeat_at"] = now_iso
                    st_cur["expires_at"] = exp_iso
                    st_cur["updated_at"] = now_iso
                    _atomic_write_json(rdir / STATE_FILE, st_cur)


def _verify_active_lease(
    lease_path: Path,
    st_cur: dict[str, Any],
    *,
    now_ts: float,
    pid_alive_fn: Callable[[int], bool] | None = None,
) -> None:
    if not str(st_cur.get("lease_token") or "") or not lease_path.is_file():
        raise FsmError("FENCING_TOKEN_MISMATCH", "active lease missing from lease store")

    def _chk(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], None, bool]:
        match = next((r for r in rows if _lease_matches(r, st_cur)), None)
        if match is None:
            raise FsmError("FENCING_TOKEN_MISMATCH", "lease evicted or mismatched in lease store")
        if _lease_ttl_expired(match, now_ts) or _lease_ttl_expired(st_cur, now_ts):
            raise FsmError("FENCING_TOKEN_MISMATCH", "lease TTL expired before finish")
        return rows, None, False

    _mutate_leases(lease_path, _chk, pid_alive_fn=pid_alive_fn)


def _release_lease(
    lease_path: Path,
    lease_token: str,
    *,
    expected_state: dict[str, Any] | None = None,
    now_ts: float | None = None,
    require_valid: bool = False,
    pid_alive_fn: Callable[[int], bool] | None = None,
) -> bool:
    if not lease_token or not lease_path.is_file():
        if require_valid:
            raise FsmError("FENCING_TOKEN_MISMATCH", "active lease missing from lease store")
        return False

    def _op(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], bool, bool]:
        if require_valid and expected_state is not None:
            match = next((r for r in rows if _lease_matches(r, expected_state)), None)
            if match is None:
                raise FsmError("FENCING_TOKEN_MISMATCH", "lease evicted or mismatched before terminalization")
            if now_ts is not None and (
                _lease_ttl_expired(match, now_ts) or _lease_ttl_expired(expected_state, now_ts)
            ):
                raise FsmError("FENCING_TOKEN_MISMATCH", "lease TTL expired before terminalization")
        kept = [r for r in rows if r.get("lease_token") != lease_token]
        removed = len(kept) != len(rows)
        return kept, removed, removed

    return bool(_mutate_leases(lease_path, _op, pid_alive_fn=pid_alive_fn))


def _make_state(base: dict[str, Any] | None = None, **updates: Any) -> dict[str, Any]:
    defaults: dict[str, Any] = {
        "schema": "rds-run-state/v1", "run_id": "", "state": "SEALED", "spec_sha256": "",
        "eval_hash": None, "repo_root": "", "attempt": 0, "fencing_token": "", "lease_token": "",
        "resource_key": "", "owner": "", "executor": "", "host": _HOST, "pid": None,
        "process_start_time": None, "command": "", "ttl_sec": DEFAULT_TTL_SEC, "sealed_at": "",
        "started_at": "", "expires_at": "", "heartbeat_at": "", "ended_at": "",
        "terminal_status": "", "rc": None, "eval_intact": True, "advisories": [],
        "overrides": [], "updated_at": "",
    }
    return {**defaults, **(base or {}), **updates}


def _classify_terminal(
    eval_intact: bool, rc: int, *, timed_out: bool = False, timeout_sec: float | None = None, killed: bool = False
) -> tuple[str, int, str]:
    if not eval_intact:
        return "tampered", 1, "post_run_eval_tampered"
    if timed_out:
        return "timeout", 124, f"timeout_after_{timeout_sec}s"
    if int(rc) != 0:
        return "failed", int(rc), ("force_killed" if killed else f"nonzero_exit_{rc}")
    return "succeeded", 0, ""


def _write_terminal_locked(
    run_dir: Path, state: dict[str, Any], *, rc: int | None, terminal_status: str,
    eval_intact: bool, lease_path: Path, now_ts: float, reason: str = "",
    errors: list[str] | None = None, require_lease: bool = False,
    pid_alive_fn: Callable[[int], bool] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    if terminal_status not in TERMINAL_STATUSES or state.get("state") != "ACTIVE":
        raise FsmError("ILLEGAL_TRANSITION", f"cannot transition {state.get('state')} -> TERMINAL ({terminal_status})")
    meta_path = run_dir / META_FILE
    if meta_path.exists():
        raise FsmError("UNVERIFIABLE_INTEGRITY", f"immutable {META_FILE} already exists at {meta_path}")
    lease_released = _release_lease(
        lease_path, str(state.get("lease_token") or ""), expected_state=state,
        now_ts=now_ts, require_valid=require_lease, pid_alive_fn=pid_alive_fn,
    )
    started_ts = _parse_ts(state.get("started_at"))
    elapsed = round(max(0.0, now_ts - started_ts), 3) if started_ts is not None else 0.0
    ended_iso = _iso(now_ts)
    meta = {
        "schema": "rds-run-meta/v1", "run_id": state["run_id"], "spec_sha256": state.get("spec_sha256") or "",
        "attempt": int(state.get("attempt") or 0), "fencing_token": state.get("fencing_token") or "",
        "lease_token": state.get("lease_token") or "", "resource_key": state.get("resource_key") or "",
        "host": state.get("host") or "", "pid": state.get("pid"), "rc": rc,
        "terminal_status": terminal_status, "eval_intact": bool(eval_intact), "elapsed_sec": elapsed,
        "started_at": state.get("started_at") or "", "ended_at": ended_iso,
        "lease_released": lease_released, "reason": reason, "errors": list(errors or []),
        "advisories": list(state.get("advisories") or []), "overrides": list(state.get("overrides") or []),
    }
    new_state = {
        **state, "state": "TERMINAL", "terminal_status": terminal_status, "rc": rc,
        "eval_intact": bool(eval_intact), "elapsed_sec": elapsed, "ended_at": ended_iso,
        "lease_released": lease_released, "updated_at": ended_iso,
    }
    _atomic_write_json(meta_path, meta)
    _atomic_write_json(run_dir / STATE_FILE, new_state)
    return new_state, meta


DEFAULT_PROOFLINE_MIN_GATE_MIN = 15.0


def _validate_proofline_inputs(
    proofline_ratio: float | None,
    est_total_min: float | None,
) -> tuple[float | None, float | None]:
    pr_val: float | None = None
    if proofline_ratio is not None:
        pr_val = float(proofline_ratio)
        if not math.isfinite(pr_val) or pr_val <= 0.0:
            raise FsmError("SEAL_INTEGRITY_FAILED", f"proofline_ratio must be finite and > 0, got {proofline_ratio!r}")
    et_val: float | None = None
    if est_total_min is not None:
        et_val = float(est_total_min)
        if not math.isfinite(et_val) or et_val < 0.0:
            raise FsmError("SEAL_INTEGRITY_FAILED", f"est_total_min must be finite and >= 0, got {est_total_min!r}")
    return pr_val, et_val


def _build_seal_advisories(
    *,
    pr_val: float | None,
    et_val: float | None,
    shortcut_ok: bool | None,
    strict: bool,
    overridden: bool,
) -> list[dict[str, Any]]:
    advisories: list[dict[str, Any]] = []
    if pr_val is not None and pr_val > 3.0:
        advisories.append({"code": "PROOFLINE_RATIO_HIGH", "message": f"proofline_ratio={pr_val} > 3.0", "overridden": overridden})
    elif pr_val is None and ((et_val is not None and et_val >= DEFAULT_PROOFLINE_MIN_GATE_MIN) or (strict and et_val is None)):
        dur_lbl = f"{et_val:g}m" if et_val is not None else "unspecified"
        advisories.append({
            "code": "PROOFLINE_RATIO_MISSING",
            "message": (
                f"proofline_ratio is missing (est_total_min={dur_lbl}); "
                "run 0-GPU `proofline` / `rds efficiency` first, pass --est-total-min <15 for short runs, or pass --override"
            ),
            "overridden": overridden,
        })
    if shortcut_ok is False:
        advisories.append({"code": "SHORTCUT_PROBE_FAILED", "message": "shortcut_ok is False", "overridden": overridden})
    return advisories


def _term_res(
    rdir: Path, end_st: dict[str, Any], meta: dict[str, Any], *, ok: bool, rc: int, code: str, errors: list[str]
) -> dict[str, Any]:
    return {
        "ok": ok, "rc": rc, "code": code, "state": "TERMINAL",
        "terminal_status": meta["terminal_status"], "eval_intact": meta["eval_intact"],
        "lease_released": meta["lease_released"], "run_id": end_st["run_id"], "run_dir": str(rdir),
        "fencing_token": end_st.get("fencing_token") or "", "lease_token": end_st.get("lease_token") or "",
        "errors": errors, "run_meta": meta, "run_state": end_st,
    }
