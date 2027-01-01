"""Canonical stdlib-only filesystem, locking, process, time, and tiered storage primitives (`rds.kernel.fs`)."""

from __future__ import annotations

import argparse
import contextlib
import ctypes
import datetime as dt
import hashlib
import json
import os
import platform
import re
import secrets
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Callable

sys.dont_write_bytecode = True

FILE_ATTRIBUTE_REPARSE_POINT = 0x0400
WIN_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
_IS_JUNCTION = getattr(os.path, "isjunction", None)
_SEMVER_RE = re.compile(r"(\d+)\.(\d+)(?:\.(\d+))?")
_HOST = socket.gethostname()
_HEAVY_EXTS = frozenset(
    {".pt", ".pth", ".ckpt", ".safetensors", ".npz", ".npy", ".tar", ".gz", ".bin", ".zip", ".h5"}
)


class LockConflictError(RuntimeError):
    """Raised when an exclusive JSON/file writer lock cannot be acquired within wait_sec."""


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
    """Interpret booleans, numbers, and string flags without treating 'false'/'0' as True."""
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return val != 0
    if isinstance(val, str):
        return val.strip().lower() not in ("", "0", "false", "no", "none", "null")
    return bool(val)


def utc_now() -> str:
    """Return current UTC timestamp formatted as RFC3339 (`YYYY-MM-DDTHH:MM:SSZ`)."""
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def iso_utc(ts: float) -> str:
    """Format POSIX epoch seconds as RFC3339 UTC string."""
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


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_json(obj: Any) -> str:
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def stat_is_reparse_or_link(st: os.stat_result, path: Path | str | None = None) -> bool:
    """Return True if an `os.lstat` result represents a POSIX symlink or Windows reparse/junction."""
    if stat.S_ISLNK(st.st_mode):
        return True
    if getattr(st, "st_reparse_tag", 0) != 0:
        return True
    if os.name == "nt" and bool(getattr(st, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT):
        return True
    if path is not None and _IS_JUNCTION is not None:
        with contextlib.suppress(OSError):
            if _IS_JUNCTION(str(path)):
                return True
    return False


def is_reparse_or_symlink(st: os.stat_result) -> bool:
    """Alias for `stat_is_reparse_or_link(st)` preserving `_gate_io` call sites."""
    return stat_is_reparse_or_link(st)


def is_reparse_or_link(path: Path | str) -> bool:
    """True for POSIX symlinks and Windows NTFS directory junctions / reparse points."""
    p = Path(path)
    if _IS_JUNCTION is not None:
        with contextlib.suppress(OSError):
            if _IS_JUNCTION(str(p)):
                return True
    try:
        st = os.lstat(p)
        if stat_is_reparse_or_link(st):
            return True
    except FileNotFoundError:
        return False
    except OSError:
        pass
    if os.name == "nt":
        try:
            attrs = ctypes.windll.kernel32.GetFileAttributesW(str(p))
            if attrs != -1 and bool(attrs & FILE_ATTRIBUTE_REPARSE_POINT):
                return True
        except Exception:
            pass
    try:
        return p.is_symlink()
    except OSError:
        return False


def assert_no_symlink_or_reparse(path: Path | str, *, check_leaf: bool = True) -> None:
    """Reject symlinks and Windows reparse points on ancestors (and leaf if `check_leaf`) before `.resolve()`."""
    raw = Path(path).expanduser()
    abs_p = Path(os.path.abspath(str(raw)))
    chain = [abs_p, *abs_p.parents] if check_leaf else list(abs_p.parents)
    for cur in chain:
        if not os.path.lexists(str(cur)):
            continue
        try:
            st = os.lstat(cur)
        except OSError:
            continue
        if cur.is_symlink() or stat_is_reparse_or_link(st, str(cur)):
            raise ValueError(f"SYMLINK_OR_REPARSE_REFUSED: refusing symlink/junction path `{cur}`")


def is_safe_project_file(path: Path, root: Path, *, max_bytes: int | None = None) -> bool:
    """Verify `path` is a regular non-symlink file strictly inside `root`."""
    try:
        st = os.lstat(path)
        if stat_is_reparse_or_link(st, path) or not stat.S_ISREG(st.st_mode):
            return False
        if max_bytes is not None and st.st_size > max_bytes:
            return False
        return path.resolve(strict=True).is_relative_to(root.resolve(strict=True))
    except OSError:
        return False


def atomic_write_text(
    path: Path,
    content: str,
    *,
    encoding: str = "utf-8",
    newline: str | None = "\n",
    fsync: bool = False,
    retries: int = 8,
) -> None:
    """Atomically write UTF-8 text via sibling staging file + `os.replace`, with Windows retry."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(target.parent), prefix=f".{target.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding=encoding, newline=newline) as fh:
            fh.write(content)
            if fsync:
                fh.flush()
                os.fsync(fh.fileno())
        max_tries = max(1, int(retries))
        for attempt in range(max_tries):
            try:
                os.replace(tmp_path, target)
                return
            except PermissionError:
                if attempt == max_tries - 1:
                    raise
                time.sleep(0.01 * (attempt + 1))
    except BaseException:
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise


def atomic_write_json(
    path: Path,
    data: Any,
    *,
    indent: int | None = 2,
    sort_keys: bool = False,
    fsync: bool = False,
    retries: int = 10,
) -> None:
    """Atomically serialize JSON data to disk with staging-file cleanup on failure."""
    payload = json.dumps(data, ensure_ascii=False, indent=indent, sort_keys=sort_keys) + "\n"
    atomic_write_text(path, payload, encoding="utf-8", newline="\n", fsync=fsync, retries=retries)


def read_json_safe(
    path: Path | None,
    *,
    max_bytes: int | None = None,
    reject_links: bool = False,
) -> dict[str, Any] | None:
    """Read a JSON object safely; returns None when missing, non-dict, corrupt, or blocked."""
    if path is None:
        return None
    p = Path(path)
    try:
        if reject_links or max_bytes is not None:
            st = os.lstat(p)
            if reject_links and stat_is_reparse_or_link(st, p):
                return None
            if not stat.S_ISREG(st.st_mode):
                return None
            if max_bytes is not None and st.st_size > max_bytes:
                return None
        elif not p.is_file():
            return None
        obj = json.loads(p.read_text(encoding="utf-8-sig"))
        return obj if isinstance(obj, dict) else None
    except (OSError, ValueError, RecursionError):
        return None


def safe_read_json(path: Path, *, max_bytes: int = 2 * 1024 * 1024) -> dict[str, Any] | None:
    """Bounded regular non-symlink JSON reader (strict `_gate_io` default)."""
    return read_json_safe(path, max_bytes=max_bytes, reject_links=True)


def read_jsonl(
    path: Path,
    *,
    root: Path | None = None,
    max_bytes: int | None = None,
) -> list[dict[str, Any]]:
    """Read newline-delimited JSON objects, skipping blank or malformed lines."""
    p = Path(path)
    if not p.is_file():
        return []
    if root is not None and not is_safe_project_file(p, root, max_bytes=max_bytes):
        return []
    if root is None and max_bytes is not None:
        try:
            st = os.lstat(p)
            if stat_is_reparse_or_link(st, p) or st.st_size > max_bytes:
                return []
        except OSError:
            return []
    out: list[dict[str, Any]] = []
    try:
        lines = p.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    except OSError:
        return []
    for ln in lines:
        s = ln.strip()
        if not s:
            continue
        with contextlib.suppress(ValueError):
            obj = json.loads(s)
            if isinstance(obj, dict):
                out.append(obj)
    return out


def append_jsonl(path: Path, record: dict[str, Any], *, fsync: bool = False) -> None:
    """Append a single JSON object line to a JSONL file."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, ensure_ascii=False) + "\n"
    with p.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(line)
        if fsync:
            fh.flush()
            os.fsync(fh.fileno())


def atomic_write_jsonl(path: Path, rows: list[dict[str, Any]], *, fsync: bool = False) -> None:
    """Atomically overwrite a JSONL file from a sequence of dict records."""
    blob = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    atomic_write_text(path, blob, encoding="utf-8", newline="\n", fsync=fsync)


def pid_alive(pid: int | None, *, default_invalid: bool = False) -> bool:
    """Cross-platform process liveness check handling Windows ERROR_ACCESS_DENIED (5)."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return default_invalid
    if os.name == "nt":
        try:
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
                return bool(k32.GetExitCodeProcess(handle, ctypes.byref(code))) and int(code.value) == 259
            finally:
                k32.CloseHandle(handle)
        except Exception:
            return default_invalid
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def kill_pid_tree(
    pid: int,
    *,
    sigkill_only: bool = False,
    wait_sigterm: float = 0.2,
    timeout: float = 10.0,
) -> None:
    """Terminate a process tree across Windows (`taskkill /T /F`) and POSIX process groups."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return
    if os.name == "nt":
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True,
                stdin=subprocess.DEVNULL,
                shell=False,
                creationflags=WIN_NO_WINDOW,
                timeout=timeout,
                check=False,
            )
            if not sigkill_only:
                time.sleep(0.05)
        return
    sigs = (signal.SIGKILL,) if sigkill_only else (signal.SIGTERM, signal.SIGKILL)
    for sig in sigs:
        try:
            os.killpg(os.getpgid(pid) if sigkill_only else pid, sig)
        except ProcessLookupError:
            break
        except (OSError, AttributeError):
            try:
                os.kill(pid, sig)
            except OSError:
                break
        if sig == signal.SIGTERM and wait_sigterm > 0:
            time.sleep(wait_sigterm)


def try_recover_stale_lock(lock_path: Path, stale_sec: float, *, host: str = _HOST) -> bool:
    """Unlink an orphaned writer lock only when holder PID on same host is dead and age > stale_sec."""
    try:
        st1 = os.lstat(lock_path)
        if stat_is_reparse_or_link(st1, lock_path) or not stat.S_ISREG(st1.st_mode) or st1.st_size > 4096:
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
def exclusive_file_lock(
    lock_path: Path,
    *,
    stale_sec: float = 30.0,
    wait_sec: float = 15.0,
    host: str = _HOST,
):
    """Acquire an exclusive atomic lockfile at `lock_path` with stale-lock recovery."""
    lp = Path(lock_path)
    lp.parent.mkdir(parents=True, exist_ok=True)
    blob = (
        json.dumps({"pid": os.getpid(), "host": host, "ts": time.time(), "token": secrets.token_hex(12)}) + "\n"
    ).encode("utf-8")
    deadline = time.monotonic() + max(0.0, float(wait_sec))
    my_id: tuple[int, int] | None = None
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
    while True:
        try:
            fd = os.open(str(lp), flags, 0o600)
            try:
                os.write(fd, blob)
                os.fsync(fd)
                fst = os.fstat(fd)
                my_id = (fst.st_dev, fst.st_ino)
            finally:
                os.close(fd)
            break
        except (FileExistsError, PermissionError):
            if try_recover_stale_lock(lp, stale_sec, host=host):
                continue
            if time.monotonic() >= deadline:
                raise LockConflictError(f"concurrent writer lock conflict on {lp}")
            time.sleep(0.015)
    try:
        yield lp
    finally:
        if my_id is not None:
            for attempt in range(8):
                try:
                    cur_st = os.lstat(lp)
                    if (cur_st.st_dev, cur_st.st_ino) == my_id and lp.read_bytes() == blob:
                        os.unlink(lp)
                    break
                except PermissionError:
                    if attempt == 7:
                        break
                    time.sleep(0.01)
                except OSError:
                    break


@contextlib.contextmanager
def program_lock(path: Path, *, stale_sec: float = 30.0, wait_sec: float = 15.0, host: str = _HOST):
    """Acquire an exclusive atomic lockfile beside `path` (`.{path.name}.lock`)."""
    target = Path(path)
    with exclusive_file_lock(
        target.with_name(f".{target.name}.lock"), stale_sec=stale_sec, wait_sec=wait_sec, host=host
    ):
        yield


def update_jsonl_locked(
    path: Path,
    mutator: Callable[[list[dict[str, Any]]], list[dict[str, Any]]],
    *,
    fsync: bool = True,
) -> list[dict[str, Any]]:
    """Read, mutate, and atomically write a JSONL file under an exclusive sibling lock."""
    p = Path(path)
    with program_lock(p):
        rows = read_jsonl(p)
        updated = mutator(rows)
        atomic_write_jsonl(p, updated, fsync=fsync)
        return updated


def resolve_node_cli(
    name: str,
    rel_entries: tuple[str, ...],
    *,
    env_var: str = "",
    which_fn=None,
    fallback_name: bool = True,
) -> list[str] | None:
    """Resolve a Node-backed CLI, unwrapping Windows `.cmd` shims directly to `[node, entry.js]`."""
    if env_var:
        explicit = os.environ.get(env_var, "").strip()
        if explicit:
            return [explicit]
    wfn = which_fn or shutil.which
    found = wfn(name)
    if not found:
        return [name] if fallback_name else None
    p = Path(found)
    if os.name == "nt" and p.suffix.lower() in {"", ".cmd", ".bat"}:
        base = p.parent
        for rel in rel_entries:
            entry = base / rel
            if entry.is_file():
                local_node = base / "node.exe"
                node = str(local_node) if local_node.is_file() else (wfn("node") or "node")
                return [node, str(entry)]
    return [found]


def parse_semver(raw: str, *, strict: bool = False) -> tuple[int, int, int] | None:
    """Parse a semantic version string into `(major, minor, patch)`."""
    if strict:
        m = _SEMVER_RE.search(str(raw or ""))
        return (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)) if m else None
    parts = [int(x) for x in str(raw or "").strip().lstrip("vV").split(".")[:3] if x.isdigit()]
    while len(parts) < 3:
        parts.append(0)
    return parts[0], parts[1], parts[2]


# ---------------------------------------------------------------------------
# Cross-device tiered storage guard (`rds storage`)
# ---------------------------------------------------------------------------

def _probe_windows_volumes() -> list[dict[str, Any]]:
    sys_drv = os.environ.get("SystemDrive", "C:").rstrip("\\/").upper()
    win_kw = {"creationflags": WIN_NO_WINDOW}
    ps_cmd = (
        "Get-Partition | Where-Object DriveLetter | ForEach-Object {"
        " $d = Get-Disk -Number $_.DiskNumber -ErrorAction SilentlyContinue;"
        " $p = Get-PhysicalDisk | Where-Object DeviceId -eq $_.DiskNumber | Select-Object -First 1;"
        " $v = Get-Volume -DriveLetter $_.DriveLetter -ErrorAction SilentlyContinue;"
        " if ($v -and $v.Size -gt 0) {"
        "  [PSCustomObject]@{mount=\"$($_.DriveLetter):/\"; media=$(if($p){[string]$p.MediaType}else{'Unknown'});"
        "  bus=$(if($p){[string]$p.BusType}elseif($d){[string]$d.BusType}else{'Unknown'});"
        "  total_gb=[math]::Round($v.Size/1GB,1); free_gb=[math]::Round($v.SizeRemaining/1GB,1)}"
        " }"
        "} | ConvertTo-Json -Compress"
    )
    vols: list[dict[str, Any]] = []
    pwsh = shutil.which("pwsh") or shutil.which("powershell")
    if pwsh:
        try:
            proc = subprocess.run(
                [pwsh, "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=8, check=False, **win_kw,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                raw = json.loads(proc.stdout.strip())
                rows = raw if isinstance(raw, list) else ([raw] if isinstance(raw, dict) else [])
                seen: set[str] = set()
                for r in rows:
                    m = str(r.get("mount") or "").upper()
                    if not m or m in seen:
                        continue
                    seen.add(m)
                    media = str(r.get("media") or "Unknown").upper()
                    if media not in ("SSD", "HDD"):
                        media = "SSD" if "NVME" in str(r.get("bus") or "").upper() else "Unknown"
                    vols.append({
                        "mount": m,
                        "media": media,
                        "bus": str(r.get("bus") or "Unknown"),
                        "total_gb": float(r.get("total_gb") or 0.0),
                        "free_gb": float(r.get("free_gb") or 0.0),
                        "is_system": m.startswith(sys_drv),
                    })
        except Exception:
            vols = []
    if not vols:
        for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
            root = f"{letter}:/"
            if os.path.exists(root):
                with contextlib.suppress(OSError):
                    u = shutil.disk_usage(root)
                    vols.append({
                        "mount": root,
                        "media": "Unknown",
                        "bus": "Unknown",
                        "total_gb": round(u.total / (1024.0 ** 3), 1),
                        "free_gb": round(u.free / (1024.0 ** 3), 1),
                        "is_system": root.startswith(sys_drv),
                    })
    vols.sort(key=lambda v: v["mount"])
    return vols


def _probe_posix_volumes() -> list[dict[str, Any]]:
    vols: list[dict[str, Any]] = []
    seen_mounts: set[str] = set()
    if sys.platform == "darwin":
        cands = [Path("/")] + ([p for p in Path("/Volumes").iterdir() if p.is_dir()] if Path("/Volumes").is_dir() else [])
        is_arm = platform.machine().lower() in ("arm64", "aarch64")
        for mp in cands:
            ms = str(mp)
            if ms in seen_mounts:
                continue
            seen_mounts.add(ms)
            with contextlib.suppress(OSError):
                u = shutil.disk_usage(mp)
                if u.total < 10 * (1024 ** 3):
                    continue
                vols.append({
                    "mount": ms,
                    "media": "SSD" if (ms == "/" and is_arm) else "Unknown",
                    "bus": "NVMe" if (ms == "/" and is_arm) else "Unknown",
                    "total_gb": round(u.total / (1024.0 ** 3), 1),
                    "free_gb": round(u.free / (1024.0 ** 3), 1),
                    "is_system": ms == "/",
                })
        return vols

    mounts_f = Path("/proc/mounts")
    if mounts_f.is_file():
        for ln in mounts_f.read_text(encoding="utf-8", errors="replace").splitlines():
            parts = ln.split()
            if len(parts) < 3:
                continue
            dev, mnt, fstype = parts[0], parts[1], parts[2]
            if not dev.startswith("/dev/") or fstype in ("squashfs", "tmpfs", "devtmpfs", "overlay"):
                continue
            if mnt in seen_mounts or mnt.startswith(("/boot", "/snap", "/run")):
                continue
            seen_mounts.add(mnt)
            try:
                u = shutil.disk_usage(mnt)
                if u.total < 10 * (1024 ** 3):
                    continue
            except OSError:
                continue
            base_dev = Path(dev).name.rstrip("0123456789")
            if base_dev.endswith("p") and base_dev.startswith("nvme"):
                base_dev = base_dev[:-1]
            rot_f = Path(f"/sys/block/{base_dev}/queue/rotational")
            media = "Unknown"
            if rot_f.is_file():
                rot = rot_f.read_text(encoding="utf-8", errors="replace").strip()
                media = "SSD" if rot == "0" else ("HDD" if rot == "1" else "Unknown")
            vols.append({
                "mount": mnt,
                "media": media,
                "bus": "NVMe" if base_dev.startswith("nvme") else "SATA",
                "total_gb": round(u.total / (1024.0 ** 3), 1),
                "free_gb": round(u.free / (1024.0 ** 3), 1),
                "is_system": mnt == "/",
            })
    if not vols:
        u = shutil.disk_usage("/")
        vols.append({
            "mount": "/",
            "media": "Unknown",
            "bus": "Unknown",
            "total_gb": round(u.total / (1024.0 ** 3), 1),
            "free_gb": round(u.free / (1024.0 ** 3), 1),
            "is_system": True,
        })
    return vols


def probe_storage_volumes() -> list[dict[str, Any]]:
    """Auto-detect mounted storage volumes, media type (`SSD`/`HDD`), and free capacity."""
    return _probe_windows_volumes() if os.name == "nt" else _probe_posix_volumes()


def scan_agent_scratch(*, brain_root: Path | None = None, heavy_mb: float = 50.0) -> dict[str, Any]:
    """Measure real (non-junction) bytes in agent scratch directories on the OS drive."""
    root = brain_root if brain_root is not None else (Path.home() / ".gemini" / "antigravity" / "brain")
    if not root.is_dir():
        return {"root": str(root), "total_gb": 0.0, "heavy_files": 0, "top_dirs": []}
    total_bytes, heavy_files = 0, 0
    heavy_thresh = int(heavy_mb * 1024 * 1024)
    per_conv: list[tuple[int, str]] = []
    for conv in root.iterdir():
        scr = conv / "scratch"
        if not scr.is_dir() or is_reparse_or_link(scr):
            continue
        conv_b = 0
        for r, dirs, files in os.walk(scr, followlinks=False):
            rp = Path(r)
            dirs[:] = [d for d in dirs if not is_reparse_or_link(rp / d)]
            for fn in files:
                fp = rp / fn
                try:
                    sz = fp.stat().st_size
                except OSError:
                    continue
                conv_b += sz
                if sz >= heavy_thresh and fp.suffix.lower() in _HEAVY_EXTS:
                    heavy_files += 1
        total_bytes += conv_b
        if conv_b >= 200 * 1024 * 1024:
            per_conv.append((conv_b, conv.name[:12]))
    per_conv.sort(reverse=True)
    return {
        "root": str(root),
        "total_gb": round(total_bytes / (1024.0 ** 3), 2),
        "heavy_files": heavy_files,
        "top_dirs": [{"id": cid, "gb": round(b / (1024.0 ** 3), 2)} for b, cid in per_conv[:5]],
    }


def _join_tier_path(mount: str, leaf: str) -> str:
    m = mount.rstrip("/")
    return f"{m}/{leaf}" if m else f"/{leaf}"


def compute_storage_guard(
    volumes: list[dict[str, Any]],
    *,
    profile: dict[str, Any] | None = None,
    scratch_scan: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Select hot-SSD / cold-HDD tiers and emit actionable disk/scratch alerts."""
    cfg = (profile or {}).get("storage_guard") if isinstance(profile, dict) else None
    cfg = cfg if isinstance(cfg, dict) else {}

    non_sys = [v for v in volumes if not v.get("is_system")]
    sys_vols = [v for v in volumes if v.get("is_system")]
    sys_vol = sys_vols[0] if sys_vols else (volumes[0] if volumes else None)
    hot_cands = [v for v in non_sys if v.get("media") == "SSD"] or [v for v in volumes if v.get("media") == "SSD"] or non_sys or volumes
    hot_vol = max(hot_cands, key=lambda v: float(v.get("free_gb") or 0.0)) if hot_cands else None
    hdd_cands = [v for v in volumes if v.get("media") == "HDD"]
    alt_non_sys = [v for v in non_sys if not hot_vol or v.get("mount") != hot_vol.get("mount")]
    cold_cands = hdd_cands or alt_non_sys or non_sys or volumes
    cold_vol = max(cold_cands, key=lambda v: float(v.get("free_gb") or 0.0)) if cold_cands else None

    hot_root = str(cfg.get("hot_weights_root") or (_join_tier_path(hot_vol["mount"], "rds_hot") if hot_vol else ""))
    cold_root = str(cfg.get("cold_archive_root") or (_join_tier_path(cold_vol["mount"], "ResearchArchive") if cold_vol else ""))
    sys_min_free = float(cfg.get("system_min_free_gb", 50.0))
    scratch_max_gb = float(cfg.get("system_scratch_max_gb", 5.0))

    alerts: list[str] = []
    if sys_vol and float(sys_vol.get("free_gb") or 0.0) < sys_min_free:
        alerts.append(f"系统盘 {sys_vol['mount']} 仅剩 {sys_vol['free_gb']:.1f} GB (< {sys_min_free:.0f} GB 红线)")
    if hot_vol and not hot_vol.get("is_system") and float(hot_vol.get("free_gb") or 0.0) < 30.0:
        alerts.append(f"热权重固态盘 {hot_vol['mount']} 仅剩 {hot_vol['free_gb']:.1f} GB (< 30 GB)")
    if scratch_scan:
        sc_gb = float(scratch_scan.get("total_gb") or 0.0)
        if sc_gb > scratch_max_gb:
            alerts.append(f"系统盘 Agent scratch 占用 {sc_gb:.1f} GB (> {scratch_max_gb:.0f} GB 上限)")
        elif int(scratch_scan.get("heavy_files") or 0) > 0:
            alerts.append(f"系统盘 scratch 发现 {scratch_scan['heavy_files']} 个 >=50MB 权重/缓存文件")

    return {
        "volumes": volumes,
        "system_drive": sys_vol["mount"] if sys_vol else "",
        "hot_weights_root": hot_root,
        "hot_media": hot_vol["media"] if hot_vol else "Unknown",
        "cold_archive_root": cold_root,
        "cold_media": cold_vol["media"] if cold_vol else "Unknown",
        "system_min_free_gb": sys_min_free,
        "system_scratch_max_gb": scratch_max_gb,
        "scratch_scan": scratch_scan,
        "alerts": alerts,
        "env_overrides": {
            "RDS_HOT_WEIGHTS_DIR": hot_root,
            "RDS_COLD_ARCHIVE_DIR": cold_root,
            "RDS_SCRATCH_MAX_GB": str(scratch_max_gb),
        },
    }


def resolve_storage_guard(profile: dict[str, Any] | None = None, *, scan_scratch: bool = True) -> dict[str, Any]:
    """Probe local volumes + optional scratch scan and merge with profile `storage_guard`."""
    vols = probe_storage_volumes()
    sc = scan_agent_scratch() if (scan_scratch and "PYTEST_CURRENT_TEST" not in os.environ) else None
    return compute_storage_guard(vols, profile=profile, scratch_scan=sc)


def format_storage_summary(guard: dict[str, Any]) -> str:
    """Compact one-line human summary for CLI, doctor, and bootstrap."""
    vols = guard.get("volumes") or []
    v_str = " | ".join(f"{v['mount']}({v['media']} {v['free_gb']:.0f}/{v['total_gb']:.0f}GB)" for v in vols[:4])
    sc = guard.get("scratch_scan") or {}
    sc_s = f" | scratch={sc['total_gb']:.1f}GB(cap {guard.get('system_scratch_max_gb', 5):.0f}GB)" if sc else ""
    return (
        f"Hot({guard.get('hot_media', '?')}): {guard.get('hot_weights_root') or '-'} | "
        f"Cold({guard.get('cold_media', '?')}): {guard.get('cold_archive_root') or '-'}"
        f"{sc_s}" + (f" | {v_str}" if v_str else "")
    )


def rmtree_quiet(path: Path) -> None:
    def _chmod_remove(p: str) -> None:
        with contextlib.suppress(OSError):
            os.chmod(p, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
            (os.rmdir if (os.path.isdir(p) and not os.path.islink(p)) else os.unlink)(p)
    try:
        if sys.version_info >= (3, 12):
            shutil.rmtree(path, onexc=lambda _f, p, _e: _chmod_remove(p))
        else:
            shutil.rmtree(path, onerror=lambda _f, p, _e: _chmod_remove(p))
    except OSError:
        shutil.rmtree(path, ignore_errors=True)


def make_isolated_dir(prefix: str = "rds_iso_", *, base_dir: Path | None = None) -> Path:
    parent = Path(base_dir).expanduser().resolve() if base_dir is not None else Path(tempfile.gettempdir())
    parent.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        return Path(tempfile.mkdtemp(prefix=prefix, dir=str(parent)))
    for _ in range(32):
        cand = parent / f"{prefix}{secrets.token_hex(6)}"
        try:
            os.mkdir(cand)
            return cand
        except FileExistsError:
            continue
    raise FileExistsError(f"could not allocate unique isolated dir under {parent}")


@contextlib.contextmanager
def isolated_temp_dir(prefix: str = "rds_iso_", *, base_dir: Path | None = None):
    d = make_isolated_dir(prefix, base_dir=base_dir)
    try:
        yield d
    finally:
        rmtree_quiet(d)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="rds storage", description="Auto-probe SSD/HDD storage tiers and check scratch bloat.")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--no-scratch-scan", action="store_true")
    args = ap.parse_args(argv)
    guard = resolve_storage_guard(scan_scratch=not args.no_scratch_scan)
    if args.json:
        print(json.dumps(guard, ensure_ascii=False, indent=2))
    else:
        print(format_storage_summary(guard))
        for al in guard.get("alerts") or []:
            print(f"WARN: {al}")
    return 0
