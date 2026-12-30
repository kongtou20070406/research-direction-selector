"""Shared stdlib I/O, process-liveness, status-normalization, and truthy helpers for research-gate scripts."""

from __future__ import annotations

import contextlib
import ctypes
import datetime as dt
import json
import os
import secrets
import socket
import stat
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

_HOST = socket.gethostname()


class LockConflictError(RuntimeError):
    """Raised when an exclusive JSON writer lock cannot be acquired within wait_sec."""


LEGACY_STATUS_MAP: dict[str, str] = {
    "proved": "confirmed",
    "done": "confirmed",
    "pass": "confirmed",
    "supported": "confirmed",
    "partial": "unproven",
    "fail": "falsified",
    "refuted": "falsified",
    "parked": "retired",
}


def normalize_status(raw: object) -> str:
    """Normalize legacy or canonical proposition statuses into the 4-state + workflow taxonomy."""
    st = str(raw or "open").strip().lower()
    return LEGACY_STATUS_MAP.get(st, st)


def is_truthy_flag(val: object) -> bool:
    """Interpret booleans, numbers, and string flags safely without treating 'false'/'0' as True."""
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return val != 0
    if isinstance(val, str):
        return val.strip().lower() not in ("", "0", "false", "no", "none", "null")
    return bool(val)


def is_reparse_or_symlink(st: os.stat_result) -> bool:
    """True for POSIX symlinks and Windows NTFS directory junctions / reparse points."""
    return stat.S_ISLNK(st.st_mode) or (
        os.name == "nt" and bool(getattr(st, "st_file_attributes", 0) & 0x400)
    )


def iso_utc(ts: float) -> str:
    """Format POSIX epoch seconds as ISO-8601 UTC string."""
    return dt.datetime.fromtimestamp(float(ts), tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso_ts(val: Any) -> float | None:
    """Parse epoch seconds, datetime, or ISO-8601 string into UTC POSIX seconds."""
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    if isinstance(val, dt.datetime):
        aware = val if val.tzinfo is not None else val.replace(tzinfo=dt.timezone.utc)
        return aware.timestamp()
    s = str(val).strip()
    if not s:
        return None
    with contextlib.suppress(ValueError):
        return float(s)
    with contextlib.suppress(ValueError):
        parsed = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
        aware = parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=dt.timezone.utc)
        return aware.timestamp()
    return None


def pid_alive(pid: int | None) -> bool:
    """Return True if local process ``pid`` is currently alive on Windows or POSIX."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    if os.name == "nt":
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
        k32.GetExitCodeProcess.restype = ctypes.c_int
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        k32.CloseHandle.restype = ctypes.c_int
        handle = k32.OpenProcess(0x1000, 0, int(pid))
        if not handle:
            return ctypes.get_last_error() == 5
        try:
            code = ctypes.c_uint32(0)
            return bool(k32.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259
        finally:
            k32.CloseHandle(handle)
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def atomic_write_json(path: Path, data: Any, *, sort_keys: bool = False, retries: int = 10) -> None:
    """Write UTF-8 LF JSON atomically via sibling temp file with fsync and Windows rename retry."""
    path.parent.mkdir(parents=True, exist_ok=True)
    blob = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=sort_keys) + "\n"
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(blob)
            fh.flush()
            os.fsync(fh.fileno())
        max_tries = max(1, int(retries))
        for attempt in range(max_tries):
            try:
                os.replace(tmp_path, path)
                return
            except PermissionError:
                if attempt == max_tries - 1:
                    raise
                time.sleep(0.01 * (attempt + 1))
    except BaseException:
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise


def safe_read_json(path: Path, *, max_bytes: int = 2 * 1024 * 1024) -> dict | None:
    """Safely read a bounded regular non-symlink JSON object file."""
    try:
        st = os.lstat(path)
        if is_reparse_or_symlink(st) or not stat.S_ISREG(st.st_mode) or st.st_size > max_bytes:
            return None
        obj = json.loads(path.read_text(encoding="utf-8-sig"))
        return obj if isinstance(obj, dict) else None
    except (OSError, ValueError, RecursionError):
        return None


def try_recover_stale_lock(lock_path: Path, stale_sec: float, *, host: str = _HOST) -> bool:
    """Safely unlink an orphaned writer lock only when holder PID on same host is dead and age > stale_sec."""
    try:
        st1 = os.lstat(lock_path)
        if is_reparse_or_symlink(st1) or not stat.S_ISREG(st1.st_mode) or st1.st_size > 4096:
            return False
        raw = lock_path.read_bytes()
    except OSError:
        return False
    age = time.time() - st1.st_mtime
    try:
        info = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        info = None
    if not isinstance(info, dict):
        if age <= max(stale_sec, 30.0):
            return False
    else:
        h_pid, h_host = info.get("pid"), str(info.get("host") or "")
        if h_host != host or not isinstance(h_pid, int) or pid_alive(h_pid) or age <= stale_sec:
            return False
    try:
        st2 = os.lstat(lock_path)
        if (st2.st_dev, st2.st_ino) != (st1.st_dev, st1.st_ino) or lock_path.read_bytes() != raw:
            return False
        os.unlink(lock_path)
        return True
    except OSError:
        return False


@contextlib.contextmanager
def program_lock(path: Path, *, stale_sec: float = 30.0, wait_sec: float = 15.0, host: str = _HOST):
    """Acquire an exclusive atomic lockfile beside ``path`` with stale-lock recovery."""
    lock_path = path.with_name(f".{path.name}.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    blob = (json.dumps({"pid": os.getpid(), "host": host, "ts": time.time(), "token": secrets.token_hex(12)}) + "\n").encode("utf-8")
    deadline = time.monotonic() + max(0.0, float(wait_sec))
    my_id: tuple[int, int] | None = None
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
    while True:
        try:
            fd = os.open(str(lock_path), flags, 0o600)
            try:
                os.write(fd, blob)
                os.fsync(fd)
                fst = os.fstat(fd)
                my_id = (fst.st_dev, fst.st_ino)
            finally:
                os.close(fd)
            break
        except (FileExistsError, PermissionError):
            if try_recover_stale_lock(lock_path, stale_sec, host=host):
                continue
            if time.monotonic() >= deadline:
                raise LockConflictError(f"concurrent writer lock conflict on {lock_path}")
            time.sleep(0.015)
    try:
        yield
    finally:
        if my_id is not None:
            for attempt in range(8):
                try:
                    cur_st = os.lstat(lock_path)
                    if (cur_st.st_dev, cur_st.st_ino) == my_id and lock_path.read_bytes() == blob:
                        os.unlink(lock_path)
                    break
                except PermissionError:
                    if attempt == 7:
                        break
                    time.sleep(0.01)
                except OSError:
                    break
