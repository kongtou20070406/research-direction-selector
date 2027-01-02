"""Canonical stdlib-only filesystem, locking, process, time, and tiered storage primitives (`rds.kernel.fs`)."""

from __future__ import annotations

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
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

FILE_ATTRIBUTE_REPARSE_POINT = 0x0400
WIN_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
_IS_JUNCTION = getattr(os.path, "isjunction", None)
_SEMVER_RE, _HOST = re.compile(r"(\d+)\.(\d+)(?:\.(\d+))?"), socket.gethostname()
_HEAVY_EXTS = frozenset({".pt", ".pth", ".ckpt", ".safetensors", ".npz", ".npy", ".tar", ".gz", ".bin", ".zip", ".h5"})
LEGACY_STATUS_MAP: dict[str, str] = {
    "proved": "confirmed", "done": "confirmed", "pass": "confirmed", "supported": "confirmed",
    "partial": "unproven", "fail": "falsified", "refuted": "falsified", "parked": "retired",
}


class LockConflictError(RuntimeError):
    """Raised when an exclusive JSON/file writer lock cannot be acquired within wait_sec."""


def is_truthy_flag(val: object) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return val != 0
    return val.strip().lower() not in ("", "0", "false", "no", "none", "null") if isinstance(val, str) else bool(val)


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso_ts(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    if isinstance(val, dt.datetime):
        return (val if val.tzinfo is not None else val.replace(tzinfo=dt.timezone.utc)).timestamp()
    if not (s := str(val).strip()):
        return None
    with contextlib.suppress(ValueError):
        return float(s)
    with contextlib.suppress(ValueError):
        p = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
        return (p if p.tzinfo is not None else p.replace(tzinfo=dt.timezone.utc)).timestamp()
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
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def stat_is_reparse_or_link(st: os.stat_result, path: Path | str | None = None) -> bool:
    if stat.S_ISLNK(st.st_mode) or getattr(st, "st_reparse_tag", 0) != 0 or bool(getattr(st, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT):
        return True
    if path is not None and _IS_JUNCTION is not None:
        with contextlib.suppress(OSError):
            return bool(_IS_JUNCTION(str(path)))
    return False


is_reparse_or_symlink = stat_is_reparse_or_link


def is_reparse_or_link(path: Path | str) -> bool:
    p = Path(path)
    if _IS_JUNCTION is not None:
        with contextlib.suppress(OSError):
            if _IS_JUNCTION(str(p)):
                return True
    try:
        if stat_is_reparse_or_link(os.lstat(p)):
            return True
    except FileNotFoundError:
        return False
    except OSError:
        pass
    if os.name == "nt":
        with contextlib.suppress(Exception):
            if (attrs := ctypes.windll.kernel32.GetFileAttributesW(str(p))) != -1 and bool(attrs & FILE_ATTRIBUTE_REPARSE_POINT):
                return True
    with contextlib.suppress(OSError):
        return p.is_symlink()
    return False


def assert_no_symlink_or_reparse(path: Path | str, *, check_leaf: bool = True) -> None:
    abs_p = Path(os.path.abspath(str(Path(path).expanduser())))
    for cur in ([abs_p, *abs_p.parents] if check_leaf else list(abs_p.parents)):
        if os.path.lexists(str(cur)):
            with contextlib.suppress(OSError):
                if cur.is_symlink() or stat_is_reparse_or_link(os.lstat(cur), str(cur)):
                    raise ValueError(f"SYMLINK_OR_REPARSE_REFUSED: refusing symlink/junction path `{cur}`")


def is_safe_project_file(path: Path, root: Path, *, max_bytes: int | None = None) -> bool:
    try:
        st = os.lstat(path)
        if stat_is_reparse_or_link(st, path) or not stat.S_ISREG(st.st_mode) or (max_bytes is not None and st.st_size > max_bytes):
            return False
        return path.resolve(strict=True).is_relative_to(root.resolve(strict=True))
    except OSError:
        return False


def atomic_write_text(
    path: Path, content: str, *, encoding: str = "utf-8", newline: str | None = "\n", fsync: bool = False, retries: int = 8,
) -> None:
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
        max_t = max(1, int(retries))
        for attempt in range(max_t):
            try:
                os.replace(tmp_path, target)
                return
            except PermissionError:
                if attempt == max_t - 1:
                    raise
                time.sleep(0.01 * (attempt + 1))
    except BaseException:
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise


def atomic_write_json(
    path: Path, data: Any, *, indent: int | None = 2, sort_keys: bool = False, fsync: bool = False, retries: int = 10,
) -> None:
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=indent, sort_keys=sort_keys) + "\n", fsync=fsync, retries=retries)


def read_json_safe(path: Path | None, *, max_bytes: int | None = None, reject_links: bool = False) -> dict[str, Any] | None:
    if path is None:
        return None
    p = Path(path)
    try:
        if reject_links or max_bytes is not None:
            st = os.lstat(p)
            if (reject_links and stat_is_reparse_or_link(st, p)) or not stat.S_ISREG(st.st_mode) or (max_bytes is not None and st.st_size > max_bytes):
                return None
        elif not p.is_file():
            return None
        return obj if isinstance(obj := json.loads(p.read_text(encoding="utf-8-sig")), dict) else None
    except (OSError, ValueError, RecursionError):
        return None


def read_jsonl(path: Path, *, root: Path | None = None, max_bytes: int | None = None) -> list[dict[str, Any]]:
    p = Path(path)
    if not p.is_file() or (root is not None and not is_safe_project_file(p, root, max_bytes=max_bytes)):
        return []
    try:
        if root is None and max_bytes is not None:
            st = os.lstat(p)
            if stat_is_reparse_or_link(st, p) or st.st_size > max_bytes:
                return []
        lines = p.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    except OSError:
        return []
    out: list[dict[str, Any]] = []
    for ln in lines:
        if s := ln.strip():
            with contextlib.suppress(ValueError):
                if isinstance(obj := json.loads(s), dict):
                    out.append(obj)
    return out


def append_jsonl(path: Path, record: dict[str, Any], *, fsync: bool = False) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        if fsync:
            fh.flush()
            os.fsync(fh.fileno())


def pid_alive(pid: int | None, *, default_invalid: bool = False) -> bool:
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return default_invalid
    if os.name == "nt":
        try:
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.OpenProcess.argtypes, k32.OpenProcess.restype = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32], ctypes.c_void_p
            k32.GetExitCodeProcess.argtypes, k32.GetExitCodeProcess.restype = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)], ctypes.c_int
            k32.CloseHandle.argtypes, k32.CloseHandle.restype = [ctypes.c_void_p], ctypes.c_int
            if not (handle := k32.OpenProcess(0x1000, 0, int(pid))):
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
    except PermissionError:
        return True
    except OSError:
        return False


def kill_pid_tree(pid: int, *, sigkill_only: bool = False, wait_sigterm: float = 0.2, timeout: float = 10.0) -> None:
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return
    if os.name == "nt":
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, stdin=subprocess.DEVNULL,
                shell=False, creationflags=WIN_NO_WINDOW, timeout=timeout, check=False,
            )
            if not sigkill_only:
                time.sleep(0.05)
        return
    for sig in ((signal.SIGKILL,) if sigkill_only else (signal.SIGTERM, signal.SIGKILL)):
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
    try:
        st1 = os.lstat(lock_path)
        if stat_is_reparse_or_link(st1, lock_path) or not stat.S_ISREG(st1.st_mode) or st1.st_size > 4096:
            return False
        raw = lock_path.read_bytes()
    except OSError:
        return False
    age, info = time.time() - st1.st_mtime, None
    with contextlib.suppress(UnicodeDecodeError, ValueError):
        info = json.loads(raw.decode("utf-8"))
    if not isinstance(info, dict):
        if age <= max(stale_sec, 30.0):
            return False
    elif str(info.get("host") or "") != host or not isinstance(info.get("pid"), int) or pid_alive(info["pid"]) or age <= stale_sec:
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
def exclusive_file_lock(lock_path: Path, *, stale_sec: float = 30.0, wait_sec: float = 15.0, host: str = _HOST):
    lp = Path(lock_path)
    lp.parent.mkdir(parents=True, exist_ok=True)
    blob = (json.dumps({"pid": os.getpid(), "host": host, "ts": time.time(), "token": secrets.token_hex(12)}) + "\n").encode("utf-8")
    deadline, my_id = time.monotonic() + max(0.0, float(wait_sec)), None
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
                    cur = os.lstat(lp)
                    if (cur.st_dev, cur.st_ino) == my_id and lp.read_bytes() == blob:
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
    t = Path(path)
    with exclusive_file_lock(t.with_name(f".{t.name}.lock"), stale_sec=stale_sec, wait_sec=wait_sec, host=host):
        yield


def resolve_node_cli(
    name: str, rel_entries: tuple[str, ...], *, env_var: str = "", which_fn=None, fallback_name: bool = True,
) -> list[str] | None:
    if env_var and (explicit := os.environ.get(env_var, "").strip()):
        return [explicit]
    wfn = which_fn or shutil.which
    if not (found := wfn(name)):
        return [name] if fallback_name else None
    p = Path(found)
    if os.name == "nt" and p.suffix.lower() in {"", ".cmd", ".bat"}:
        for rel in rel_entries:
            if (entry := p.parent / rel).is_file():
                node = str(p.parent / "node.exe") if (p.parent / "node.exe").is_file() else (wfn("node") or "node")
                return [node, str(entry)]
    return [found]


def parse_semver(raw: str, *, strict: bool = False) -> tuple[int, int, int] | None:
    if strict:
        m = _SEMVER_RE.search(str(raw or ""))
        return (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)) if m else None
    parts = [int(x) for x in str(raw or "").strip().lstrip("vV").split(".")[:3] if x.isdigit()]
    return (*parts, 0, 0, 0)[:3]


def _vol_row(mount: str, media: str, bus: str, total_gb: float, free_gb: float, is_sys: bool) -> dict[str, Any]:
    return {"mount": mount, "media": media, "bus": bus, "total_gb": total_gb, "free_gb": free_gb, "is_system": is_sys}


def _vol_usage(mount: str, media: str, bus: str, is_sys: bool) -> dict[str, Any]:
    u = shutil.disk_usage(mount)
    return _vol_row(mount, media, bus, round(u.total / 1024.0**3, 1), round(u.free / 1024.0**3, 1), is_sys)


def _probe_windows_volumes() -> list[dict[str, Any]]:
    sys_drv, vols = os.environ.get("SystemDrive", "C:").rstrip("\\/").upper(), []
    ps_cmd = (
        "Get-Partition | Where-Object DriveLetter | ForEach-Object {"
        " $d = Get-Disk -Number $_.DiskNumber -ErrorAction SilentlyContinue;"
        " $p = Get-PhysicalDisk | Where-Object DeviceId -eq $_.DiskNumber | Select-Object -First 1;"
        " $v = Get-Volume -DriveLetter $_.DriveLetter -ErrorAction SilentlyContinue;"
        " if ($v -and $v.Size -gt 0) {"
        "  [PSCustomObject]@{mount=\"$($_.DriveLetter):/\"; media=$(if($p){[string]$p.MediaType}else{'Unknown'});"
        "  bus=$(if($p){[string]$p.BusType}elseif($d){[string]$d.BusType}else{'Unknown'});"
        "  total_gb=[math]::Round($v.Size/1GB,1); free_gb=[math]::Round($v.SizeRemaining/1GB,1)}"
        " }} | ConvertTo-Json -Compress"
    )
    if pwsh := (shutil.which("pwsh") or shutil.which("powershell")):
        with contextlib.suppress(Exception):
            proc = subprocess.run(
                [pwsh, "-NoProfile", "-NonInteractive", "-Command", ps_cmd], capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=8, check=False, creationflags=WIN_NO_WINDOW,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                raw = json.loads(proc.stdout.strip())
                rows, seen = (raw if isinstance(raw, list) else ([raw] if isinstance(raw, dict) else [])), set()
                for r in rows:
                    if not (m := str(r.get("mount") or "").upper()) or m in seen:
                        continue
                    seen.add(m)
                    media, bus = str(r.get("media") or "Unknown").upper(), str(r.get("bus") or "Unknown")
                    if media not in ("SSD", "HDD"):
                        media = "SSD" if "NVME" in bus.upper() else "Unknown"
                    vols.append(_vol_row(m, media, bus, float(r.get("total_gb") or 0.0), float(r.get("free_gb") or 0.0), m.startswith(sys_drv)))
    if not vols:
        for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
            if os.path.exists(root := f"{letter}:/"):
                with contextlib.suppress(OSError):
                    vols.append(_vol_usage(root, "Unknown", "Unknown", root.startswith(sys_drv)))
    return sorted(vols, key=lambda v: v["mount"])


def _probe_posix_volumes() -> list[dict[str, Any]]:
    vols, seen = [], set()
    if sys.platform == "darwin":
        cands = [Path("/"), *([p for p in Path("/Volumes").iterdir() if p.is_dir()] if Path("/Volumes").is_dir() else [])]
        is_arm = platform.machine().lower() in ("arm64", "aarch64")
        for mp in cands:
            if (ms := str(mp)) not in seen:
                seen.add(ms)
                with contextlib.suppress(OSError):
                    if shutil.disk_usage(mp).total >= 10 * (1024**3):
                        vols.append(_vol_usage(ms, "SSD" if (ms == "/" and is_arm) else "Unknown", "NVMe" if (ms == "/" and is_arm) else "Unknown", ms == "/"))
        return vols
    if (mounts_f := Path("/proc/mounts")).is_file():
        for ln in mounts_f.read_text(encoding="utf-8", errors="replace").splitlines():
            if len(parts := ln.split()) < 3:
                continue
            dev, mnt, fstype = parts[0], parts[1], parts[2]
            if not dev.startswith("/dev/") or fstype in ("squashfs", "tmpfs", "devtmpfs", "overlay") or mnt in seen or mnt.startswith(("/boot", "/snap", "/run")):
                continue
            seen.add(mnt)
            with contextlib.suppress(OSError):
                if shutil.disk_usage(mnt).total < 10 * (1024**3):
                    continue
                bdev = Path(dev).name.rstrip("0123456789")
                bdev = bdev[:-1] if (bdev.endswith("p") and bdev.startswith("nvme")) else bdev
                rot = (rf.read_text(encoding="utf-8", errors="replace").strip() if (rf := Path(f"/sys/block/{bdev}/queue/rotational")).is_file() else "")
                media = "SSD" if rot == "0" else ("HDD" if rot == "1" else "Unknown")
                vols.append(_vol_usage(mnt, media, "NVMe" if bdev.startswith("nvme") else "SATA", mnt == "/"))
    return vols or [_vol_usage("/", "Unknown", "Unknown", True)]


def probe_storage_volumes() -> list[dict[str, Any]]:
    return _probe_windows_volumes() if os.name == "nt" else _probe_posix_volumes()


def scan_agent_scratch(*, brain_root: Path | None = None, heavy_mb: float = 50.0) -> dict[str, Any]:
    root = brain_root if brain_root is not None else (Path.home() / ".gemini" / "antigravity" / "brain")
    if not root.is_dir():
        return {"root": str(root), "total_gb": 0.0, "heavy_files": 0, "top_dirs": []}
    total_b, heavy_n, heavy_t, per_conv = 0, 0, int(heavy_mb * 1024 * 1024), []
    for conv in root.iterdir():
        if not (scr := conv / "scratch").is_dir() or is_reparse_or_link(scr):
            continue
        conv_b = 0
        for r, dirs, files in os.walk(scr, followlinks=False):
            rp = Path(r)
            dirs[:] = [d for d in dirs if not is_reparse_or_link(rp / d)]
            for fn in files:
                with contextlib.suppress(OSError):
                    sz = (fp := rp / fn).stat().st_size
                    conv_b += sz
                    heavy_n += int(sz >= heavy_t and fp.suffix.lower() in _HEAVY_EXTS)
        total_b += conv_b
        if conv_b >= 200 * 1024 * 1024:
            per_conv.append((conv_b, conv.name[:12]))
    per_conv.sort(reverse=True)
    return {
        "root": str(root), "total_gb": round(total_b / 1024.0**3, 2), "heavy_files": heavy_n,
        "top_dirs": [{"id": cid, "gb": round(b / 1024.0**3, 2)} for b, cid in per_conv[:5]],
    }


def compute_storage_guard(
    volumes: list[dict[str, Any]], *, profile: dict[str, Any] | None = None, scratch_scan: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cfg = ((profile or {}).get("storage_guard") if isinstance(profile, dict) else None) or {}
    cfg = cfg if isinstance(cfg, dict) else {}
    non_sys, sys_vols = [v for v in volumes if not v.get("is_system")], [v for v in volumes if v.get("is_system")]
    sys_vol = sys_vols[0] if sys_vols else (volumes[0] if volumes else None)
    hot_cands = [v for v in non_sys if v.get("media") == "SSD"] or [v for v in volumes if v.get("media") == "SSD"] or non_sys or volumes
    hot_vol = max(hot_cands, key=lambda v: float(v.get("free_gb") or 0.0)) if hot_cands else None
    alt_ns = [v for v in non_sys if not hot_vol or v.get("mount") != hot_vol.get("mount")]
    cold_cands = [v for v in volumes if v.get("media") == "HDD"] or alt_ns or non_sys or volumes
    cold_vol = max(cold_cands, key=lambda v: float(v.get("free_gb") or 0.0)) if cold_cands else None
    _join = lambda m, leaf: f"{m.rstrip('/')}/{leaf}" if m.rstrip("/") else f"/{leaf}"
    hot_root = str(cfg.get("hot_weights_root") or (_join(hot_vol["mount"], "rds_hot") if hot_vol else ""))
    cold_root = str(cfg.get("cold_archive_root") or (_join(cold_vol["mount"], "ResearchArchive") if cold_vol else ""))
    sys_min, sc_max, alerts = float(cfg.get("system_min_free_gb", 50.0)), float(cfg.get("system_scratch_max_gb", 5.0)), []
    if sys_vol and float(sys_vol.get("free_gb") or 0.0) < sys_min:
        alerts.append(f"系统盘 {sys_vol['mount']} 仅剩 {sys_vol['free_gb']:.1f} GB (< {sys_min:.0f} GB 红线)")
    if hot_vol and not hot_vol.get("is_system") and float(hot_vol.get("free_gb") or 0.0) < 30.0:
        alerts.append(f"热权重固态盘 {hot_vol['mount']} 仅剩 {hot_vol['free_gb']:.1f} GB (< 30 GB)")
    if scratch_scan:
        if (sc_gb := float(scratch_scan.get("total_gb") or 0.0)) > sc_max:
            alerts.append(f"系统盘 Agent scratch 占用 {sc_gb:.1f} GB (> {sc_max:.0f} GB 上限)")
        elif int(scratch_scan.get("heavy_files") or 0) > 0:
            alerts.append(f"系统盘 scratch 发现 {scratch_scan['heavy_files']} 个 >=50MB 权重/缓存文件")
    return {
        "volumes": volumes, "system_drive": sys_vol["mount"] if sys_vol else "",
        "hot_weights_root": hot_root, "hot_media": hot_vol["media"] if hot_vol else "Unknown",
        "cold_archive_root": cold_root, "cold_media": cold_vol["media"] if cold_vol else "Unknown",
        "system_min_free_gb": sys_min, "system_scratch_max_gb": sc_max, "scratch_scan": scratch_scan, "alerts": alerts,
        "env_overrides": {"RDS_HOT_WEIGHTS_DIR": hot_root, "RDS_COLD_ARCHIVE_DIR": cold_root, "RDS_SCRATCH_MAX_GB": str(sc_max)},
    }


def resolve_storage_guard(profile: dict[str, Any] | None = None, *, scan_scratch: bool = True) -> dict[str, Any]:
    sc = scan_agent_scratch() if (scan_scratch and "PYTEST_CURRENT_TEST" not in os.environ) else None
    return compute_storage_guard(probe_storage_volumes(), profile=profile, scratch_scan=sc)


def format_storage_summary(guard: dict[str, Any]) -> str:
    v_str = " | ".join(f"{v['mount']}({v['media']} {v['free_gb']:.0f}/{v['total_gb']:.0f}GB)" for v in (guard.get("volumes") or [])[:4])
    sc = guard.get("scratch_scan") or {}
    sc_s = f" | scratch={sc['total_gb']:.1f}GB(cap {guard.get('system_scratch_max_gb', 5):.0f}GB)" if sc else ""
    return (
        f"Hot({guard.get('hot_media', '?')}): {guard.get('hot_weights_root') or '-'} | "
        f"Cold({guard.get('cold_media', '?')}): {guard.get('cold_archive_root') or '-'}{sc_s}" + (f" | {v_str}" if v_str else "")
    )


def rmtree_quiet(path: Path) -> None:
    def _rm(p: str) -> None:
        with contextlib.suppress(OSError):
            os.chmod(p, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
            (os.rmdir if (os.path.isdir(p) and not os.path.islink(p)) else os.unlink)(p)
    try:
        shutil.rmtree(path, **({"onexc": lambda _f, p, _e: _rm(p)} if sys.version_info >= (3, 12) else {"onerror": lambda _f, p, _e: _rm(p)}))
    except OSError:
        shutil.rmtree(path, ignore_errors=True)


def make_isolated_dir(prefix: str = "rds_iso_", *, base_dir: Path | None = None) -> Path:
    parent = Path(base_dir).expanduser().resolve() if base_dir is not None else Path(tempfile.gettempdir())
    parent.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        return Path(tempfile.mkdtemp(prefix=prefix, dir=str(parent)))
    for _ in range(32):
        with contextlib.suppress(FileExistsError):
            os.mkdir(cand := parent / f"{prefix}{secrets.token_hex(6)}")
            return cand
    raise FileExistsError(f"could not allocate unique isolated dir under {parent}")


@contextlib.contextmanager
def isolated_temp_dir(prefix: str = "rds_iso_", *, base_dir: Path | None = None):
    d = make_isolated_dir(prefix, base_dir=base_dir)
    try:
        yield d
    finally:
        rmtree_quiet(d)
