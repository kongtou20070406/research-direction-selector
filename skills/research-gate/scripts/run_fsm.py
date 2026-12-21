"""3-state crash-safe experiment runtime receipt FSM (SEALED -> ACTIVE -> TERMINAL), stdlib-only."""

from __future__ import annotations

import argparse, contextlib, ctypes, datetime as dt, json, os, signal, socket, subprocess, sys, time, uuid
from pathlib import Path
from typing import Any, Callable

sys.dont_write_bytecode = True
_THIS_DIR = Path(__file__).resolve().parent
if str(_THIS_DIR) not in sys.path:
    sys.path.insert(0, str(_THIS_DIR))

import program  # noqa: E402

STATES = ("SEALED", "ACTIVE", "TERMINAL")
TERMINAL_STATUSES = ("succeeded", "failed", "timeout", "tampered", "abandoned")
STATE_FILE, META_FILE, LOCK_FILE = "run_state.json", "run_meta.json", ".run_state.lock"
DEFAULT_TTL_SEC, DEFAULT_LOCK_STALE_SEC, DEFAULT_LOCK_TIMEOUT_SEC = 1800, 30.0, 0.5
_HOST = socket.gethostname() or "localhost"
_WIN_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
_WIN_NEW_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
_DETACH_WRAPPER = (
    "import json,os,subprocess,uuid;"
    "cmd=os.environ.pop('RDS_DETACH_CMD');rdir=os.environ['RDS_RUN_DIR'];ftok=os.environ['RDS_FENCING_TOKEN'];"
    "cs=os.environ.get('ComSpec') or 'cmd.exe';"
    "pcmd=('\"'+cs+'\" /d /s /c \"'+cmd+'\"') if os.name=='nt' else ['/bin/sh','-c',cmd];\n"
    "try: rc=int(subprocess.Popen(pcmd,shell=False).wait())\n"
    "except OSError: rc=127\n"
    "tmp=os.path.join(rdir,'.exit_code.'+str(os.getpid())+'.'+uuid.uuid4().hex[:6]+'.tmp');"
    "dst=os.path.join(rdir,'.exit_code.json');"
    "f=open(tmp,'w',encoding='utf-8',newline='\\n');"
    "f.write(json.dumps({'fencing_token':ftok,'rc':rc})+'\\n');f.flush();os.fsync(f.fileno());f.close();os.replace(tmp,dst)"
)


class FsmError(RuntimeError):
    """Hard Exit-1 invariant violation in the experiment runtime FSM."""

    def __init__(self, code: str, message: str, *, rc: int = 1, errors: list[str] | None = None):
        super().__init__(message)
        self.code, self.message, self.rc = code, message, (int(rc) if rc else 1)
        self.errors = list(errors) if errors else [message]

    def to_dict(self, **extra: Any) -> dict[str, Any]:
        return {"ok": False, "rc": self.rc, "code": self.code, "error": self.message, "errors": self.errors, **extra}


def _iso(ts: float) -> str:
    return dt.datetime.fromtimestamp(float(ts), tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

def _parse_ts(val: Any) -> float | None:
    if val is None or isinstance(val, bool): return None
    if isinstance(val, (int, float)): return float(val)
    if isinstance(val, dt.datetime): return (val if val.tzinfo is not None else val.replace(tzinfo=dt.timezone.utc)).timestamp()
    s = str(val).strip()
    if s:
        with contextlib.suppress(ValueError): return float(s)
        with contextlib.suppress(ValueError):
            d = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
            return (d if d.tzinfo is not None else d.replace(tzinfo=dt.timezone.utc)).timestamp()
    return None

def _now_ts(now: Any = None) -> float:
    p = time.time() if now is None else _parse_ts(now)
    if p is None: raise FsmError("UNVERIFIABLE_INTEGRITY", f"unparseable timestamp: {now!r}")
    return p

def _proc_info(pid: int | None) -> tuple[bool, float | None]:
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False, None
    if os.name == "nt":
        class _FT(ctypes.Structure):
            _fields_ = [("lo", ctypes.c_uint32), ("hi", ctypes.c_uint32)]
        with contextlib.suppress(Exception):
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            h = k32.OpenProcess(0x1000, False, int(pid))
            if not h:
                return (ctypes.get_last_error() == 5), None
            try:
                code, c, e, k, u = ctypes.c_ulong(0), _FT(), _FT(), _FT(), _FT()
                if k32.GetExitCodeProcess(h, ctypes.byref(code)) and int(code.value) != 259:
                    return False, None
                ok = k32.GetProcessTimes(h, ctypes.byref(c), ctypes.byref(e), ctypes.byref(k), ctypes.byref(u))
                ticks = ((int(c.hi) << 32) | int(c.lo)) if ok else 0
                return True, (round((ticks - 116444736000000000) / 10_000_000.0, 3) if ticks > 0 else None)
            finally:
                k32.CloseHandle(h)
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
        btime = next((float(ln.split()[1]) for ln in Path("/proc/stat").read_text(encoding="utf-8", errors="replace").splitlines() if ln.startswith("btime ")), 0.0)
        return True, (round(btime + int(fields[19]) / clk, 3) if clk > 0 else None)
    return True, None

def _process_matches(pid: int | None, expected_start: float | None, *, pid_alive_fn: Callable[[int], bool] | None = None) -> tuple[bool, str]:
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0: return False, "missing_pid"
    os_alive, os_start = _proc_info(pid)
    if not (bool(pid_alive_fn(int(pid))) if pid_alive_fn is not None else os_alive): return False, "pid_dead"
    if expected_start is not None and os_start is not None and abs(os_start - float(expected_start)) > 2.0: return False, "process_start_time_mismatch"
    return True, "alive"

def _kill_process_tree(pid: int | None) -> tuple[list[int], list[int]]:
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0 or pid == os.getpid():
        return [], []
    with contextlib.suppress(Exception):
        sd = str(_THIS_DIR.parents[2] / "scripts")
        if sd not in sys.path:
            sys.path.insert(0, sd)
        import rds_swarm_runtime  # noqa: E402
        return rds_swarm_runtime.kill_process_tree(int(pid), None, pid_alive_fn=lambda p: _proc_info(p)[0])
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, stdin=subprocess.DEVNULL, shell=False, creationflags=_WIN_NO_WINDOW, timeout=10, check=False)
    else:
        for sig in (signal.SIGTERM, signal.SIGKILL):
            with contextlib.suppress(OSError): os.killpg(int(pid), sig)
            time.sleep(0.1)
    return [int(pid)], ([int(pid)] if _proc_info(int(pid))[0] else [])

def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"); fh.flush(); os.fsync(fh.fileno())
        for i in range(10):
            try:
                os.replace(tmp, path); return
            except PermissionError:
                if i == 9: raise
                time.sleep(0.01 * (i + 1))
    except BaseException:
        with contextlib.suppress(OSError): tmp.unlink(missing_ok=True)
        raise

def _read_json_strict(path: Path, *, expected_type: type = dict) -> Any:
    try: obj = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc: raise FsmError("UNVERIFIABLE_INTEGRITY", f"corrupt JSON at {path}: {exc}") from exc
    if not isinstance(obj, expected_type): raise FsmError("UNVERIFIABLE_INTEGRITY", f"unexpected JSON root type in {path}")
    return obj

def _try_recover_stale_lock(lock_path: Path, *, stale_sec: float, pid_alive_fn: Callable[[int], bool] | None) -> bool:
    wall_now = time.time()
    try:
        st = lock_path.lstat()
        orig_id, raw_txt = (int(st.st_dev), int(st.st_ino)), lock_path.read_text(encoding="utf-8", errors="replace")
    except OSError: return False
    mtime_age, min_corrupt_age, info = max(0.0, wall_now - float(st.st_mtime)), max(float(stale_sec), 30.0), None
    with contextlib.suppress(ValueError):
        p = json.loads(raw_txt) if raw_txt.strip() else None
        if isinstance(p, dict): info = p
    if info and str(info.get("host") or "") not in ("", _HOST): return False
    hpid = info.get("pid") if info else None
    if not info or not (isinstance(hpid, int) and not isinstance(hpid, bool) and hpid > 0):
        if mtime_age <= min_corrupt_age: return False
    else:
        jts = _parse_ts(info.get("ts") if info.get("ts") is not None else info.get("timestamp"))
        age = max(mtime_age, max(0.0, wall_now - jts)) if jts is not None else mtime_age
        if age <= float(stale_sec) or _process_matches(hpid, info.get("process_start_time"), pid_alive_fn=pid_alive_fn)[0]: return False
    guard = lock_path.with_name(lock_path.name + ".recover")
    try: os.close(os.open(str(guard), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644))
    except OSError:
        with contextlib.suppress(OSError):
            if (wall_now - guard.lstat().st_mtime) > min_corrupt_age: guard.unlink(missing_ok=True)
        return False
    try:
        st2 = lock_path.lstat()
        if (int(st2.st_dev), int(st2.st_ino)) != orig_id: return False
        cur_txt = lock_path.read_text(encoding="utf-8", errors="replace")
        if cur_txt != raw_txt: return False
        if info and info.get("token") is not None:
            cur_obj = json.loads(cur_txt)
            if not isinstance(cur_obj, dict) or cur_obj.get("token") != info.get("token"): return False
        lock_path.unlink(missing_ok=True); return True
    except (OSError, ValueError): return False
    finally:
        with contextlib.suppress(OSError): guard.unlink(missing_ok=True)

@contextlib.contextmanager
def _file_lock(lock_path: Path, *, stale_sec: float = DEFAULT_LOCK_STALE_SEC, timeout_sec: float = DEFAULT_LOCK_TIMEOUT_SEC, pid_alive_fn: Callable[[int], bool] | None = None):
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    token, deadline, lock_id = uuid.uuid4().hex, time.monotonic() + max(0.0, float(timeout_sec)), None
    while True:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
            wall_now = time.time()
            blob = (json.dumps({"pid": os.getpid(), "host": _HOST, "process_start_time": _proc_info(os.getpid())[1], "ts": wall_now, "timestamp": _iso(wall_now), "token": token}, sort_keys=True) + "\n").encode("utf-8")
            try:
                view = memoryview(blob)
                while view: view = view[os.write(fd, view):]
                os.fsync(fd); fst = os.fstat(fd); lock_id = (int(fst.st_dev), int(fst.st_ino))
            except BaseException:
                with contextlib.suppress(OSError): os.close(fd)
                with contextlib.suppress(OSError): lock_path.unlink(missing_ok=True)
                raise
            os.close(fd); break
        except FileExistsError:
            if _try_recover_stale_lock(lock_path, stale_sec=stale_sec, pid_alive_fn=pid_alive_fn): continue
            if time.monotonic() >= deadline: raise FsmError("LOCK_CONFLICT", f"concurrent writer lock held: {lock_path}")
            time.sleep(0.02)
    try: yield token
    finally:
        if lock_id is not None:
            with contextlib.suppress(OSError, ValueError):
                st2 = lock_path.lstat()
                if (int(st2.st_dev), int(st2.st_ino)) == lock_id:
                    cur = json.loads(lock_path.read_text(encoding="utf-8", errors="replace"))
                    if isinstance(cur, dict) and cur.get("token") == token: lock_path.unlink(missing_ok=True)

def _infer_project_root(run_dir: Path, *, repo_root: Path | str | None = None, hint: dict[str, Any] | None = None) -> Path:
    if repo_root is not None: return Path(repo_root).expanduser().resolve()
    if isinstance(hint, dict) and str(hint.get("repo_root") or "").strip(): return Path(str(hint["repo_root"])).expanduser().resolve()
    rd = run_dir.expanduser().resolve()
    return next((c for c in [rd, *list(rd.parents)[:6]] if (c / ".rds").is_dir() or (c / ".git").exists() or (c / "program.json").is_file()), rd.parent.parent if rd.parent.name == "runs" else rd.parent)

def _lease_ttl_expired(rec: dict[str, Any], now_ts: float) -> bool:
    exp, hb = _parse_ts(rec.get("expires_at")), (_parse_ts(rec.get("heartbeat_at")) or _parse_ts(rec.get("acquired_at")) or _parse_ts(rec.get("started_at")))
    cands = [t for t in (exp, (hb + float(rec.get("ttl_sec") or DEFAULT_TTL_SEC)) if hb is not None else None) if t is not None]
    return bool(cands and now_ts >= min(cands))

def _lease_dead(rec: dict[str, Any], *, now_ts: float, pid_alive_fn: Callable[[int], bool] | None = None) -> tuple[bool, str]:
    if _lease_ttl_expired(rec, now_ts): return True, "ttl_expired"
    if str(rec.get("host") or "") in ("", "local", _HOST) and rec.get("pid") is not None:
        alive, reason = _process_matches(rec.get("pid"), rec.get("process_start_time"), pid_alive_fn=pid_alive_fn)
        if not alive: return True, reason
    return False, ""

def _lease_matches(rec: dict[str, Any], st: dict[str, Any]) -> bool:
    ltok = str(st.get("lease_token") or "")
    return bool(ltok and rec.get("lease_token") == ltok and str(rec.get("run_id") or "") == str(st.get("run_id") or "") and int(rec.get("attempt") or 0) == int(st.get("attempt") or 0) and str(rec.get("resource_key") or "") == str(st.get("resource_key") or ""))

def _mutate_leases(lease_path: Path, fn: Callable[[list[dict[str, Any]]], tuple[list[dict[str, Any]], Any, bool]], *, pid_alive_fn: Callable[[int], bool] | None = None) -> Any:
    with _file_lock(lease_path.with_name(".run_leases.lock"), pid_alive_fn=pid_alive_fn):
        rows = _read_json_strict(lease_path, expected_type=list) if lease_path.is_file() else []
        if any(not isinstance(x, dict) for x in rows): raise FsmError("UNVERIFIABLE_INTEGRITY", f"corrupt lease record in {lease_path}")
        new_rows, res, dirty = fn(rows)
        if dirty: _atomic_write_json(lease_path, new_rows)
        return res

def _acquire_lease(lease_path: Path, *, run_id: str, run_dir: Path, resource_key: str, owner: str, attempt: int, ttl_sec: int, now_ts: float, pid_alive_fn: Callable[[int], bool] | None = None) -> dict[str, Any]:
    def _op(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any], bool]:
        live = [r for r in rows if not _lease_dead(r, now_ts=now_ts, pid_alive_fn=pid_alive_fn)[0]]
        rk = (resource_key or "local:default").strip() or "local:default"
        for r in live:
            if str(r.get("resource_key") or "") == rk:
                raise FsmError("LEASE_CONFLICT", f"resource {rk} leased by {r.get('run_id')} (token={r.get('lease_token')}, pid={r.get('pid')})")
        eff_ttl, now_iso = max(1, int(ttl_sec)), _iso(now_ts)
        entry = {"lease_token": f"ft-{uuid.uuid4().hex[:16]}", "run_id": run_id, "run_dir": str(run_dir.resolve()), "owner": (owner or f"pid-{os.getpid()}").strip(), "host": _HOST, "resource_key": rk, "pid": os.getpid(), "process_start_time": _proc_info(os.getpid())[1], "attempt": int(attempt), "ttl_sec": eff_ttl, "acquired_at": now_iso, "expires_at": _iso(now_ts + eff_ttl), "heartbeat_at": now_iso}
        return [*live, entry], entry, True
    return _mutate_leases(lease_path, _op, pid_alive_fn=pid_alive_fn)

def _verify_active_lease(lease_path: Path, st_cur: dict[str, Any], *, now_ts: float, pid_alive_fn: Callable[[int], bool] | None = None) -> None:
    if not str(st_cur.get("lease_token") or "") or not lease_path.is_file():
        raise FsmError("FENCING_TOKEN_MISMATCH", "active lease missing from lease store")
    def _chk(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], None, bool]:
        m = next((r for r in rows if _lease_matches(r, st_cur)), None)
        if m is None: raise FsmError("FENCING_TOKEN_MISMATCH", "lease evicted or mismatched in lease store")
        if _lease_ttl_expired(m, now_ts) or _lease_ttl_expired(st_cur, now_ts): raise FsmError("FENCING_TOKEN_MISMATCH", "lease TTL expired before finish")
        return rows, None, False
    _mutate_leases(lease_path, _chk, pid_alive_fn=pid_alive_fn)

def _release_lease(lease_path: Path, lease_token: str, *, expected_state: dict[str, Any] | None = None, now_ts: float | None = None, require_valid: bool = False, pid_alive_fn: Callable[[int], bool] | None = None) -> bool:
    if not lease_token or not lease_path.is_file():
        if require_valid: raise FsmError("FENCING_TOKEN_MISMATCH", "active lease missing from lease store")
        return False
    def _op(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], bool, bool]:
        if require_valid and expected_state is not None:
            m = next((r for r in rows if _lease_matches(r, expected_state)), None)
            if m is None: raise FsmError("FENCING_TOKEN_MISMATCH", "lease evicted or mismatched before terminalization")
            if now_ts is not None and (_lease_ttl_expired(m, now_ts) or _lease_ttl_expired(expected_state, now_ts)):
                raise FsmError("FENCING_TOKEN_MISMATCH", "lease TTL expired before terminalization")
        kept = [r for r in rows if r.get("lease_token") != lease_token]
        removed = len(kept) != len(rows)
        return kept, removed, removed
    return bool(_mutate_leases(lease_path, _op, pid_alive_fn=pid_alive_fn))

def _verify_spec_sha(run_dir: Path, eff_root: Path, expected_sha: str | None = None) -> tuple[bool, dict[str, Any], list[str]]:
    ver = program.verify_run_spec(run_dir, root=eff_root)
    ok, errs = bool(ver.get("ok")), list(ver.get("errors") or [])
    if expected_sha and ok and ver.get("sha256") != expected_sha:
        ok, errs = False, [*errs, "run_spec sha256 changed after sealing"]
    return ok, ver, errs

def _require_active(rdir: Path, *, fencing_token: str | None = None, action: str = "operate on") -> dict[str, Any]:
    if not (rdir / STATE_FILE).is_file(): raise FsmError("UNVERIFIABLE_INTEGRITY", f"missing {STATE_FILE} in {rdir}")
    st = _read_json_strict(rdir / STATE_FILE)
    if st.get("state") != "ACTIVE": raise FsmError("ILLEGAL_TRANSITION", f"cannot {action} run in state {st.get('state')!r}")
    if fencing_token is not None and str(fencing_token) != str(st.get("fencing_token") or ""): raise FsmError("FENCING_TOKEN_MISMATCH", "fencing_token does not match active run receipt")
    return st

def _make_state(base: dict[str, Any] | None = None, **updates: Any) -> dict[str, Any]:
    return {"schema": "rds-run-state/v1", "run_id": "", "state": "SEALED", "spec_sha256": "", "eval_hash": None, "repo_root": "", "attempt": 0, "fencing_token": "", "lease_token": "", "resource_key": "", "owner": "", "executor": "", "host": _HOST, "pid": None, "process_start_time": None, "command": "", "ttl_sec": DEFAULT_TTL_SEC, "sealed_at": "", "started_at": "", "expires_at": "", "heartbeat_at": "", "ended_at": "", "terminal_status": "", "rc": None, "eval_intact": True, "advisories": [], "overrides": [], "updated_at": "", **(base or {}), **updates}

def _classify_terminal(eval_intact: bool, rc: int, *, timed_out: bool = False, timeout_sec: float | None = None, killed: bool = False) -> tuple[str, int, str]:
    if not eval_intact: return "tampered", 1, "post_run_eval_tampered"
    if timed_out: return "timeout", 124, f"timeout_after_{timeout_sec}s"
    return ("failed", int(rc), ("force_killed" if killed else f"nonzero_exit_{rc}")) if int(rc) != 0 else ("succeeded", 0, "")

def _write_terminal_locked(run_dir: Path, state: dict[str, Any], *, rc: int | None, terminal_status: str, eval_intact: bool, lease_path: Path, now_ts: float, reason: str = "", errors: list[str] | None = None, require_lease: bool = False, pid_alive_fn: Callable[[int], bool] | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    if terminal_status not in TERMINAL_STATUSES or state.get("state") != "ACTIVE": raise FsmError("ILLEGAL_TRANSITION", f"cannot transition {state.get('state')} -> TERMINAL ({terminal_status})")
    meta_path = run_dir / META_FILE
    if meta_path.exists(): raise FsmError("UNVERIFIABLE_INTEGRITY", f"immutable {META_FILE} already exists at {meta_path}")
    lease_released = _release_lease(lease_path, str(state.get("lease_token") or ""), expected_state=state, now_ts=now_ts, require_valid=require_lease, pid_alive_fn=pid_alive_fn)
    started_ts = _parse_ts(state.get("started_at"))
    elapsed, ended_iso = (round(max(0.0, now_ts - started_ts), 3) if started_ts is not None else 0.0), _iso(now_ts)
    meta = {"schema": "rds-run-meta/v1", "run_id": state["run_id"], "spec_sha256": state.get("spec_sha256") or "", "attempt": int(state.get("attempt") or 0), "fencing_token": state.get("fencing_token") or "", "lease_token": state.get("lease_token") or "", "resource_key": state.get("resource_key") or "", "host": state.get("host") or "", "pid": state.get("pid"), "rc": rc, "terminal_status": terminal_status, "eval_intact": bool(eval_intact), "elapsed_sec": elapsed, "started_at": state.get("started_at") or "", "ended_at": ended_iso, "lease_released": lease_released, "reason": reason, "errors": list(errors or []), "advisories": list(state.get("advisories") or []), "overrides": list(state.get("overrides") or [])}
    new_state = {**state, "state": "TERMINAL", "terminal_status": terminal_status, "rc": rc, "eval_intact": bool(eval_intact), "elapsed_sec": elapsed, "ended_at": ended_iso, "lease_released": lease_released, "updated_at": ended_iso}
    _atomic_write_json(meta_path, meta); _atomic_write_json(run_dir / STATE_FILE, new_state)
    return new_state, meta

def _term_res(rdir: Path, end_st: dict[str, Any], meta: dict[str, Any], *, ok: bool, rc: int, code: str, errors: list[str]) -> dict[str, Any]:
    return {"ok": ok, "rc": rc, "code": code, "state": "TERMINAL", "terminal_status": meta["terminal_status"], "eval_intact": meta["eval_intact"], "lease_released": meta["lease_released"], "run_id": end_st["run_id"], "run_dir": str(rdir), "fencing_token": end_st.get("fencing_token") or "", "lease_token": end_st.get("lease_token") or "", "errors": errors, "run_meta": meta, "run_state": end_st}


def seal_run(run_dir: Path | str, *, proposition: str, pass_line: str, falsify_line: str, command: str = "", eval_files: list[Path | str] | None = None, repo_root: Path | str | None = None, goal_link: str = "", intent: str = "ceiling_lift", stage: str = "", degraded_from: str = "", proofline_ratio: float | None = None, shortcut_ok: bool | None = None, overrides: list[str] | str | None = None, force: bool = False, strict: bool = False, run_id: str = "", expected_lift: str = "") -> dict[str, Any]:
    rdir = Path(run_dir).expanduser().resolve()
    try:
        clean_ov = [str(x).strip() for x in ([overrides] if isinstance(overrides, str) else list(overrides or [])) if str(x).strip()]
        advisories = [a for a in (({"code": "PROOFLINE_RATIO_HIGH", "message": f"proofline_ratio={proofline_ratio} > 3.0", "overridden": bool(clean_ov)} if proofline_ratio is not None and float(proofline_ratio) > 3.0 else None), ({"code": "SHORTCUT_PROBE_FAILED", "message": "shortcut_ok is False", "overridden": bool(clean_ov)} if shortcut_ok is False else None)) if a]
        if strict and advisories and not clean_ov:
            msgs = [a["message"] for a in advisories]
            raise FsmError("STRICT_ADVISORY_BLOCK", "strict mode blocked soft advisories: " + "; ".join(msgs), errors=msgs)
        with _file_lock(rdir / LOCK_FILE):
            if (rdir / META_FILE).exists(): raise FsmError("ILLEGAL_TRANSITION", f"cannot seal run with existing immutable {META_FILE}")
            if (rdir / STATE_FILE).is_file():
                cur_st = str(_read_json_strict(rdir / STATE_FILE).get("state") or "")
                if cur_st in ("ACTIVE", "TERMINAL") or (cur_st == "SEALED" and not force): raise FsmError("ILLEGAL_TRANSITION", f"cannot seal run in state {cur_st}")
            eff_root, rid = _infer_project_root(rdir, repo_root=repo_root), ((run_id or rdir.name).strip() or "run")
            try: sealed = program.seal_run_spec(rdir, run_id=rid, proposition=proposition, pass_line=pass_line, falsify_line=falsify_line, command=command, repo_root=eff_root, proofline_ratio=proofline_ratio, eval_files=[Path(p) for p in eval_files] if eval_files else None, goal_link=goal_link, intent=intent, expected_lift=expected_lift, degraded_from=degraded_from, stage=stage, force=force)
            except (FileExistsError, FileNotFoundError, ValueError) as exc: raise FsmError("ILLEGAL_TRANSITION" if isinstance(exc, FileExistsError) else "SEAL_INTEGRITY_FAILED", str(exc)) from exc
            ok, ver, errs = _verify_spec_sha(rdir, eff_root)
            if not ok: raise FsmError("SEAL_INTEGRITY_FAILED", "post-seal verification failed", errors=errs)
            payload, now_iso = ver["payload"], _iso(time.time())
            state_obj = _make_state(run_id=str(payload.get("run_id") or rid), state="SEALED", spec_sha256=ver["sha256"], eval_hash=payload.get("eval_hash"), repo_root=str(eff_root), command=str(payload.get("command") or ""), sealed_at=str(payload.get("sealed_at") or now_iso), advisories=advisories, overrides=clean_ov, updated_at=now_iso)
            _atomic_write_json(rdir / STATE_FILE, state_obj)
            return {"ok": True, "rc": 0, "state": "SEALED", "run_id": state_obj["run_id"], "run_dir": str(rdir), "spec": sealed["spec"], "spec_sha256": ver["sha256"], "advisories": advisories, "overrides": clean_ov, "run_state": state_obj}
    except FsmError as exc: return exc.to_dict(run_dir=str(rdir))


def exec_run(run_dir: Path | str, *, command: str | None = None, detach: bool = False, timeout_sec: float | None = None, ttl_sec: int = DEFAULT_TTL_SEC, resource_key: str = "local:default", owner: str = "", repo_root: Path | str | None = None, lease_store: Path | str | None = None, seal_kwargs: dict[str, Any] | None = None, env_extra: dict[str, Any] | None = None, resume: bool = False, overrides: list[str] | str | None = None, strict: bool = False, now: float | None = None, pid_alive_fn: Callable[[int], bool] | None = None) -> dict[str, Any]:
    rdir = Path(run_dir).expanduser().resolve()
    spec_path, state_path, meta_path = rdir / "run_spec.sealed.json", rdir / STATE_FILE, rdir / META_FILE
    try:
        extra_ov = [str(x).strip() for x in ([overrides] if isinstance(overrides, str) else list(overrides or [])) if str(x).strip()]
        if not spec_path.is_file() and not state_path.is_file() and not meta_path.exists() and seal_kwargs is not None:
            sk = {**seal_kwargs, **({"command": command} if command and not str(seal_kwargs.get("command") or "").strip() else {}), **({"repo_root": repo_root} if repo_root is not None and seal_kwargs.get("repo_root") is None else {}), **({"overrides": extra_ov} if extra_ov and not seal_kwargs.get("overrides") else {}), **({"strict": strict} if strict and "strict" not in seal_kwargs else {})}
            sres = seal_run(rdir, **sk)
            if not sres.get("ok"): return sres
        cur_now = _now_ts(now)
        with _file_lock(rdir / LOCK_FILE, pid_alive_fn=pid_alive_fn):
            cur_state = _read_json_strict(state_path) if state_path.is_file() else None
            if cur_state is None and meta_path.exists(): raise FsmError("UNVERIFIABLE_INTEGRITY", f"{META_FILE} exists without {STATE_FILE}")
            ok, ver, errs = _verify_spec_sha(rdir, _infer_project_root(rdir, repo_root=repo_root, hint=cur_state), (cur_state or {}).get("spec_sha256"))
            if not ok: raise FsmError("SEAL_INTEGRITY_FAILED", "pre-launch sealed spec/eval verification failed", errors=errs or ["run_spec verification failed"])
            payload, spec_sha = ver["payload"], ver["sha256"]
            eff_root = _infer_project_root(rdir, repo_root=repo_root, hint=payload)
            if cur_state is not None:
                st = str(cur_state.get("state") or "")
                if st not in STATES or st == "TERMINAL" or (st == "ACTIVE" and not resume): raise FsmError("ILLEGAL_TRANSITION", f"illegal transition {st!r} -> ACTIVE")
                if st == "ACTIVE" and not _lease_dead(cur_state, now_ts=cur_now, pid_alive_fn=pid_alive_fn)[0]: raise FsmError("LEASE_CONFLICT", f"active attempt PID {cur_state.get('pid')} is still live; cannot resume")
                if strict and cur_state.get("advisories") and not (cur_state.get("overrides") or extra_ov): raise FsmError("STRICT_ADVISORY_BLOCK", "strict mode blocked un-overridden soft advisories")
                attempt, advisories, merged_ov = int(cur_state.get("attempt") or 0) + 1, list(cur_state.get("advisories") or []), list(dict.fromkeys([*list(cur_state.get("overrides") or []), *extra_ov]))
            else:
                attempt, advisories, merged_ov = 1, [], extra_ov
            sealed_cmd, req_cmd = str(payload.get("command") or "").strip(), str(command or "").strip()
            if sealed_cmd and req_cmd and req_cmd != sealed_cmd: raise FsmError("SEAL_INTEGRITY_FAILED", "exec command does not match sealed run_spec command")
            eff_cmd = req_cmd or sealed_cmd
            if not eff_cmd: raise FsmError("UNVERIFIABLE_INTEGRITY", "no command specified in sealed run_spec or exec args")
            run_id = str((cur_state or {}).get("run_id") or payload.get("run_id") or rdir.name)
            lease_path = Path(lease_store).expanduser().resolve() if lease_store is not None else (eff_root / ".rds" / "run_leases.json")
            lease = _acquire_lease(lease_path, run_id=run_id, run_dir=rdir, resource_key=resource_key, owner=owner, attempt=attempt, ttl_sec=ttl_sec, now_ts=cur_now, pid_alive_fn=pid_alive_fn)
            ftok, now_iso = lease["lease_token"], _iso(cur_now)
            ok2, _, errs2 = _verify_spec_sha(rdir, eff_root, spec_sha)
            if not ok2:
                _release_lease(lease_path, ftok, pid_alive_fn=pid_alive_fn)
                raise FsmError("SEAL_INTEGRITY_FAILED", "pre-launch sealed spec/eval verification failed", errors=errs2 or ["run_spec verification failed"])
            if detach:
                with contextlib.suppress(OSError): (rdir / ".exit_code.json").unlink(missing_ok=True)
            env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "RDS_RUN_DIR": str(rdir), "RDS_RUN_ID": run_id, "RDS_FENCING_TOKEN": ftok, "RDS_ATTEMPT": str(attempt), **({"RDS_DETACH_CMD": eff_cmd} if detach else {}), **({str(k): str(v) for k, v in env_extra.items()} if env_extra else {})}
            out_fh = err_fh = None
            try:
                out_fh, err_fh = open(rdir / "run.stdout.log", "ab"), open(rdir / "run.stderr.log", "ab")
                pcmd: list[str] | str = ([sys.executable, "-E", "-s", "-X", "utf8", "-B", "-c", _DETACH_WRAPPER] if detach else (f'"{os.environ.get("ComSpec") or "cmd.exe"}" /d /s /c "{eff_cmd}"' if os.name == "nt" else ["/bin/sh", "-c", eff_cmd]))
                pkw: dict[str, Any] = {"creationflags": _WIN_NO_WINDOW | _WIN_NEW_GROUP} if os.name == "nt" else {"start_new_session": True}
                proc = subprocess.Popen(pcmd, cwd=str(eff_root if eff_root.is_dir() else rdir), stdout=out_fh, stderr=err_fh, stdin=subprocess.DEVNULL, shell=False, env=env, **pkw)
            except OSError as exc:
                if out_fh is not None: out_fh.close()
                if err_fh is not None: err_fh.close()
                _release_lease(lease_path, ftok, pid_alive_fn=pid_alive_fn)
                raise FsmError("SPAWN_FAILED", f"spawn failed: {exc}", rc=1) from exc
            cpid, cstart = int(proc.pid), _proc_info(int(proc.pid))[1]
            active_state = _make_state(cur_state, run_id=run_id, state="ACTIVE", spec_sha256=spec_sha, eval_hash=payload.get("eval_hash"), repo_root=str(eff_root), attempt=attempt, fencing_token=ftok, lease_token=ftok, resource_key=lease["resource_key"], owner=lease["owner"], executor="detached" if detach else "local", host=lease["host"], pid=cpid, process_start_time=cstart, command=eff_cmd, ttl_sec=lease["ttl_sec"], sealed_at=str((cur_state or {}).get("sealed_at") or payload.get("sealed_at") or now_iso), started_at=now_iso, expires_at=lease["expires_at"], heartbeat_at=now_iso, ended_at="", terminal_status="", rc=None, eval_intact=True, advisories=advisories, overrides=merged_ov, updated_at=now_iso)
            try:
                _mutate_leases(lease_path, lambda rows: (rows, None, any((r.update(pid=cpid, process_start_time=cstart, heartbeat_at=now_iso) is None) for r in rows if r.get("lease_token") == ftok)), pid_alive_fn=pid_alive_fn)
                _atomic_write_json(state_path, active_state)
            except BaseException:
                _kill_process_tree(cpid); out_fh.close(); err_fh.close(); _release_lease(lease_path, ftok, pid_alive_fn=pid_alive_fn); raise
        if detach:
            out_fh.close(); err_fh.close()
            return {"ok": True, "rc": 0, "state": "ACTIVE", "executor": "detached", "run_id": run_id, "run_dir": str(rdir), "pid": cpid, "process_start_time": cstart, "attempt": attempt, "fencing_token": ftok, "lease_token": ftok, "resource_key": lease["resource_key"], "run_state": active_state}
        timed_out, proc_rc = False, 1
        try:
            proc_rc = int(proc.wait(timeout=None if timeout_sec is None else max(0.05, float(timeout_sec))))
        except subprocess.TimeoutExpired:
            timed_out, proc_rc = True, 124; _kill_process_tree(cpid)
            with contextlib.suppress(Exception): proc.wait(timeout=3)
        except BaseException:
            _kill_process_tree(cpid); _release_lease(lease_path, ftok, pid_alive_fn=pid_alive_fn); raise
        finally:
            out_fh.close(); err_fh.close()
        end_ts = cur_now if now is not None else time.time()
        eval_intact, _, post_errors = _verify_spec_sha(rdir, eff_root, spec_sha)
        t_status, exit_rc, reason = _classify_terminal(eval_intact, proc_rc, timed_out=timed_out, timeout_sec=timeout_sec)
        with _file_lock(rdir / LOCK_FILE, pid_alive_fn=pid_alive_fn):
            try: st_cur = _require_active(rdir, fencing_token=ftok, action="finalize")
            except FsmError:
                _release_lease(lease_path, ftok, pid_alive_fn=pid_alive_fn)
                raise FsmError("FENCING_TOKEN_MISMATCH", "run was reaped or superseded before completion")
            end_st, meta = _write_terminal_locked(rdir, st_cur, rc=exit_rc, terminal_status=t_status, eval_intact=eval_intact, lease_path=lease_path, now_ts=end_ts, reason=reason, errors=post_errors, pid_alive_fn=pid_alive_fn)
        return _term_res(rdir, end_st, meta, ok=(exit_rc == 0), rc=exit_rc, code=("" if exit_rc == 0 else ("EVAL_TAMPERED" if not eval_intact else t_status.upper())), errors=post_errors)
    except FsmError as exc:
        return exc.to_dict(run_dir=str(rdir))


def start_run(run_dir: Path | str, **kwargs: Any) -> dict[str, Any]:
    return exec_run(run_dir, **{**kwargs, "detach": True})


def finish_run(run_dir: Path | str, *, rc: int | None = None, repo_root: Path | str | None = None, lease_store: Path | str | None = None, fencing_token: str | None = None, force_kill: bool = False, pid_alive_fn: Callable[[int], bool] | None = None, now: float | None = None) -> dict[str, Any]:
    rdir = Path(run_dir).expanduser().resolve()
    try:
        cur_now = _now_ts(now)
        with _file_lock(rdir / LOCK_FILE, pid_alive_fn=pid_alive_fn):
            st_cur, killed = _require_active(rdir, fencing_token=fencing_token, action="finish"), False
            eff_root = _infer_project_root(rdir, repo_root=repo_root, hint=st_cur)
            lease_path = Path(lease_store).expanduser().resolve() if lease_store is not None else (eff_root / ".rds" / "run_leases.json")
            _verify_active_lease(lease_path, st_cur, now_ts=cur_now, pid_alive_fn=pid_alive_fn)
            if str(st_cur.get("host") or "") in ("", "local", _HOST) and st_cur.get("pid") is not None and _process_matches(st_cur.get("pid"), st_cur.get("process_start_time"), pid_alive_fn=pid_alive_fn)[0]:
                if not force_kill or _kill_process_tree(int(st_cur["pid"]))[1]: raise FsmError("PROCESS_STILL_RUNNING", f"detached process {st_cur.get('pid')} is still running")
                killed = True
            if rc is not None:
                if isinstance(rc, bool) or not isinstance(rc, int): raise FsmError("UNVERIFIABLE_INTEGRITY", f"invalid rc: {rc!r}")
                eff_rc = int(rc)
            elif killed:
                eff_rc = 137
            else:
                ec_path = rdir / ".exit_code.json"
                if not ec_path.is_file() or ec_path.is_symlink(): raise FsmError("UNVERIFIABLE_INTEGRITY", "missing detached .exit_code.json receipt")
                ec_obj = _read_json_strict(ec_path)
                raw_rc = ec_obj.get("rc")
                if ec_obj.get("fencing_token") != st_cur.get("fencing_token") or not isinstance(raw_rc, int) or isinstance(raw_rc, bool):
                    raise FsmError("UNVERIFIABLE_INTEGRITY", "detached .exit_code.json fencing_token or rc unverifiable")
                eff_rc = int(raw_rc)
            eval_intact, _, post_errors = _verify_spec_sha(rdir, eff_root, st_cur.get("spec_sha256"))
            t_status, out_rc, reason = _classify_terminal(eval_intact, eff_rc, killed=killed)
            end_st, meta = _write_terminal_locked(rdir, st_cur, rc=out_rc, terminal_status=t_status, eval_intact=eval_intact, lease_path=lease_path, now_ts=cur_now, reason=reason, errors=post_errors, require_lease=True, pid_alive_fn=pid_alive_fn)
        ok = bool(eval_intact and out_rc == 0)
        return _term_res(rdir, end_st, meta, ok=ok, rc=(1 if not eval_intact else out_rc), code=("" if ok else ("EVAL_TAMPERED" if not eval_intact else t_status.upper())), errors=post_errors)
    except FsmError as exc: return exc.to_dict(run_dir=str(rdir))


def attach_run(run_dir: Path | str, *, repo_root: Path | str | None = None, lease_store: Path | str | None = None, fencing_token: str | None = None, timeout_sec: float | None = None, poll_sec: float = 0.2, pid_alive_fn: Callable[[int], bool] | None = None) -> dict[str, Any]:
    rdir = Path(run_dir).expanduser().resolve()
    try:
        st = _require_active(rdir, fencing_token=fencing_token, action="attach to")
        deadline = None if timeout_sec is None else (time.monotonic() + max(0.05, float(timeout_sec)))
        while _process_matches(st.get("pid"), st.get("process_start_time"), pid_alive_fn=pid_alive_fn)[0]:
            if deadline is not None and time.monotonic() >= deadline: return {"ok": False, "rc": 124, "code": "ATTACH_TIMEOUT", "state": "ACTIVE", "run_dir": str(rdir)}
            time.sleep(max(0.02, float(poll_sec)))
        return finish_run(rdir, repo_root=repo_root, lease_store=lease_store, fencing_token=st.get("fencing_token"), pid_alive_fn=pid_alive_fn)
    except FsmError as exc: return exc.to_dict(run_dir=str(rdir))


def inspect_run(run_dir: Path | str, *, repo_root: Path | str | None = None, pid_alive_fn: Callable[[int], bool] | None = None, now: float | None = None, strict: bool = False) -> dict[str, Any]:
    rdir = Path(run_dir).expanduser().resolve()
    try:
        if not (rdir / STATE_FILE).is_file(): raise FsmError("UNVERIFIABLE_INTEGRITY", f"missing {STATE_FILE} in {rdir}")
        st = _read_json_strict(rdir / STATE_FILE)
        if st.get("state") not in STATES: raise FsmError("ILLEGAL_TRANSITION", f"invalid state in {STATE_FILE}: {st.get('state')!r}")
        meta = _read_json_strict(rdir / META_FILE) if (rdir / META_FILE).is_file() else None
        spec_intact, _, errs = _verify_spec_sha(rdir, _infer_project_root(rdir, repo_root=repo_root, hint=st), st.get("spec_sha256"))
        reapable, reap_reason = _lease_dead(st, now_ts=_now_ts(now), pid_alive_fn=pid_alive_fn) if st["state"] == "ACTIVE" else (False, "")
        pid_alive = _process_matches(st.get("pid"), st.get("process_start_time"), pid_alive_fn=pid_alive_fn)[0] if (st["state"] == "ACTIVE" and st.get("pid") is not None) else None
        calibrated, advisories = (rdir / "calibration.json").is_file(), list(st.get("advisories") or [])
        if st["state"] == "TERMINAL" and st.get("terminal_status") == "succeeded" and not calibrated:
            advisories.append({"code": "UNCALIBRATED_RUN", "message": "TERMINAL succeeded run missing calibration.json", "overridden": False})
        ok = spec_intact and not (strict and any(not a.get("overridden") for a in advisories))
        return {"ok": ok, "rc": 0 if ok else 1, "run_id": st.get("run_id") or rdir.name, "run_dir": str(rdir), "state": st["state"], "terminal_status": st.get("terminal_status") or "", "spec_intact": spec_intact, "calibrated": calibrated, "pid_alive": pid_alive, "reapable": reapable, "reap_reason": reap_reason, "advisories": advisories, "overrides": list(st.get("overrides") or []), "errors": errs, "run_state": st, "run_meta": meta}
    except FsmError as exc: return exc.to_dict(run_dir=str(rdir))


def reap_runs(runs_root_or_dir: Path | str, *, lease_store: Path | str | None = None, now: Any = None, pid_alive_fn: Callable[[int], bool] | None = None, kill_expired: bool = False) -> dict[str, Any]:
    target = Path(runs_root_or_dir).expanduser().resolve()
    try:
        cur_now = _now_ts(now)
        cands = [target] if ((target / STATE_FILE).is_file() and not (target / STATE_FILE).is_symlink()) else ([sp.parent for sp in sorted(target.rglob(STATE_FILE)) if not sp.is_symlink()] if target.is_dir() else [])
        reaped, active, skipped = [], [], []
        for rdir in cands:
            try:
                if _read_json_strict(rdir / STATE_FILE).get("state") != "ACTIVE": skipped.append(str(rdir)); continue
            except FsmError: skipped.append(str(rdir)); continue
            with _file_lock(rdir / LOCK_FILE, pid_alive_fn=pid_alive_fn):
                st_cur = _read_json_strict(rdir / STATE_FILE)
                if st_cur.get("state") != "ACTIVE": skipped.append(str(rdir)); continue
                should_reap, reason = _lease_dead(st_cur, now_ts=cur_now, pid_alive_fn=pid_alive_fn)
                if not should_reap: active.append(str(st_cur.get("run_id") or rdir.name)); continue
                if kill_expired and reason == "ttl_expired" and pid_alive_fn is None: _kill_process_tree(st_cur.get("pid"))
                eff_root = _infer_project_root(rdir, hint=st_cur)
                lpath = Path(lease_store).expanduser().resolve() if lease_store is not None else (eff_root / ".rds" / "run_leases.json")
                eval_intact, _, errs = _verify_spec_sha(rdir, eff_root, st_cur.get("spec_sha256"))
                end_st, meta = _write_terminal_locked(rdir, st_cur, rc=None, terminal_status="abandoned", eval_intact=eval_intact, lease_path=lpath, now_ts=cur_now, reason=reason, errors=errs, pid_alive_fn=pid_alive_fn)
                reaped.append({"run_id": end_st["run_id"], "run_dir": str(rdir), "reason": reason, "run_meta": meta})
        pruned = _mutate_leases(Path(lease_store).expanduser().resolve(), lambda rows: (kept := [r for r in rows if not _lease_dead(r, now_ts=cur_now, pid_alive_fn=pid_alive_fn)[0]], len(rows) - len(kept), len(kept) != len(rows)), pid_alive_fn=pid_alive_fn) if (lease_store and Path(lease_store).expanduser().resolve().is_file()) else 0
        return {"ok": True, "rc": 0, "reaped": reaped, "count": len(reaped), "active": active, "skipped": skipped, "pruned_leases": pruned}
    except FsmError as exc:
        return exc.to_dict(target=str(target))


def _seal_kw(a: argparse.Namespace) -> dict[str, Any]:
    return {"proposition": a.proposition, "pass_line": a.pass_line, "falsify_line": a.falsify_line, "command": a.command or "", "eval_files": a.eval_file or None, "repo_root": a.repo_root, "goal_link": a.goal_link, "intent": a.intent, "stage": a.stage, "degraded_from": a.degraded_from, "proofline_ratio": a.proofline_ratio, "shortcut_ok": (None if a.shortcut_ok is None else a.shortcut_ok == "true"), "overrides": a.override, "strict": a.strict, "run_id": a.run_id, "expected_lift": a.expected_lift}

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="rds program run", description="3-state crash-safe experiment runtime FSM (SEALED -> ACTIVE -> TERMINAL).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("seal", "exec", "start", "attach", "finish", "status", "reap"):
        p = sub.add_parser(name)
        p.add_argument("runs_root" if name == "reap" else "run_dir", type=Path); p.add_argument("--json", action="store_true")
        if name != "reap": p.add_argument("--repo-root", type=Path, default=None)
        if name in ("exec", "start", "attach", "finish", "reap"): p.add_argument("--lease-store", type=Path, default=None)
        if name in ("seal", "exec", "start"):
            req = name == "seal"
            flags = [("--command", {"default": "" if req else None}), ("--run-id", {"default": ""}), ("--proposition", {"required": req, "default": ""}), ("--pass-line", {"required": req, "default": ""}), ("--falsify-line", {"required": req, "default": ""}), ("--eval-file", {"action": "append", "type": Path, "default": []}), ("--goal-link", {"default": ""}), ("--intent", {"choices": program.VALID_RUN_INTENTS, "default": "ceiling_lift"}), ("--expected-lift", {"default": ""}), ("--stage", {"default": ""}), ("--degraded-from", {"default": ""}), ("--proofline-ratio", {"type": float, "default": None}), ("--shortcut-ok", {"choices": ("true", "false"), "default": None}), ("--override", {"action": "append", "default": []}), ("--strict", {"action": "store_true"})]
            flags += [("--force", {"action": "store_true"})] if req else ([("--detach", {"action": "store_true"})] if name == "exec" else []) + [("--resume", {"action": "store_true"}), ("--timeout-sec", {"type": float, "default": None}), ("--ttl-sec", {"type": int, "default": DEFAULT_TTL_SEC}), ("--resource-key", {"default": "local:default"}), ("--owner", {"default": ""}), ("--env", {"action": "append", "default": []})]
            for fl, kw in flags: p.add_argument(fl, **kw)
        elif name in ("attach", "finish"):
            for fl, kw in [("--fencing-token", {"default": None})] + ([("--timeout-sec", {"type": float, "default": None}), ("--poll-sec", {"type": float, "default": 0.2})] if name == "attach" else [("--rc", {"type": int, "default": None}), ("--force-kill", {"action": "store_true"})]): p.add_argument(fl, **kw)
        elif name == "status": p.add_argument("--strict", action="store_true")
        else: p.add_argument("--now", type=float, default=None); p.add_argument("--kill-expired", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "seal": res = seal_run(a.run_dir, force=a.force, **_seal_kw(a))
    elif a.cmd in ("exec", "start"):
        sk = _seal_kw(a) if (a.proposition or a.pass_line or a.falsify_line) else None
        env_extra = {k.strip(): v for item in a.env if "=" in item for k, v in [item.split("=", 1)]} or None
        res = exec_run(a.run_dir, command=a.command, detach=(True if a.cmd == "start" else a.detach), timeout_sec=a.timeout_sec, ttl_sec=a.ttl_sec, resource_key=a.resource_key, owner=a.owner, repo_root=a.repo_root, lease_store=a.lease_store, seal_kwargs=sk, env_extra=env_extra, resume=a.resume, overrides=a.override, strict=a.strict)
    elif a.cmd == "attach": res = attach_run(a.run_dir, repo_root=a.repo_root, lease_store=a.lease_store, fencing_token=a.fencing_token, timeout_sec=a.timeout_sec, poll_sec=a.poll_sec)
    elif a.cmd == "finish": res = finish_run(a.run_dir, rc=a.rc, repo_root=a.repo_root, lease_store=a.lease_store, fencing_token=a.fencing_token, force_kill=a.force_kill)
    elif a.cmd == "status": res = inspect_run(a.run_dir, repo_root=a.repo_root, strict=a.strict)
    else: res = reap_runs(a.runs_root, lease_store=a.lease_store, now=a.now, kill_expired=a.kill_expired)
    if a.json: print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        tag = "OK" if res.get("ok") else f"ERR:{res.get('code') or res.get('terminal_status') or 'FAIL'}"
        st_lbl = res.get("state") or ("reaped=" + str(res.get("count", 0)))
        extra = f" ({res['terminal_status']})" if res.get("terminal_status") else ""
        err = f" — {res['error']}" if res.get("error") else ""
        print(f"RUN FSM [{tag}] {st_lbl}{extra}{err}")
    return 0 if res.get("ok") else (int(res["rc"]) if res.get("rc") else 1)


if __name__ == "__main__":
    raise SystemExit(main())
