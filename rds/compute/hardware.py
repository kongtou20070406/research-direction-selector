"""Local hardware probes, desktop protection guardrails, local GPU lease lock, and shared OS/SQLite helpers."""

from __future__ import annotations

import argparse
import contextlib
import ctypes
import datetime as _dt
import json
import os
import platform
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Iterator

from rds.compute import proofline as _pl
from rds.kernel import fs as _kfs
from rds.kernel import profile as _kprof

sys.dont_write_bytecode = True

PROOFLINE_FIELDS = _pl.PROOFLINE_FIELDS
_probe_proofline_module = _pl._probe_proofline_module
candidate_proofline_roots = _pl.candidate_proofline_roots
load_proofline = _pl.load_proofline
proofline_gpu_for_tier = _pl.proofline_gpu_for_tier

REPO_ROOT = Path(__file__).resolve().parents[2]
WIN_NO_WINDOW: dict[str, int] = (
    {"creationflags": _kfs.WIN_NO_WINDOW} if os.name == "nt" else {}
)


def _load_profile_mod():
    return _kprof


def _load_storage_guard(profile: dict[str, Any] | None) -> dict[str, Any]:
    try:
        return _kfs.resolve_storage_guard(profile)
    except Exception:
        return {}


def format_storage_summary(storage: dict[str, Any]) -> str:
    try:
        return _kfs.format_storage_summary(storage)
    except Exception:
        return ""


def open_wal_db(db_path: Path, *, timeout: float = 10.0, foreign_keys: bool = True) -> sqlite3.Connection:
    """Open a SQLite database with WAL journal mode, bounded busy_timeout, and Row factory."""
    p = Path(db_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), timeout=timeout, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute(f"PRAGMA busy_timeout = {int(max(1.0, timeout) * 1000)}")
    if foreign_keys:
        conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _xml_escape(text: object) -> str:
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("'", "''")


def notify_windows(
    title: str,
    body: str,
    *,
    blocking: bool = True,
    timeout: int = 15,
    skip_in_pytest: bool = False,
) -> bool:
    """Best-effort Windows Toast notification (strictly opt-in via RDS_TOAST_NOTIFY=1)."""
    if os.name != "nt" or sys.platform != "win32":
        return False
    if skip_in_pytest and os.environ.get("PYTEST_CURRENT_TEST"):
        return False
    if os.environ.get("RDS_TOAST_NOTIFY", "").strip() != "1":
        return False
    ps = (
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null;"
        "$x = New-Object Windows.Data.Xml.Dom.XmlDocument;"
        f"$x.LoadXml('<toast><visual><binding template=\"ToastGeneric\"><text>{_xml_escape(title)}</text><text>{_xml_escape(body)}</text></binding></visual></toast>');"
        "$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe';"
        "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show([Windows.UI.Notifications.ToastNotification]::new($x))"
    )
    cmd = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps]
    if blocking:
        try:
            subprocess.run(cmd, capture_output=True, timeout=timeout, check=False, **WIN_NO_WINDOW)
            return True
        except (OSError, subprocess.TimeoutExpired):
            return False
    try:
        subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **WIN_NO_WINDOW)
        return True
    except OSError:
        return False


def probe_local_gpu(*, fixture_env: str = "COLAB_HUB_LOCAL_GPU_JSON_FILE", runner=None) -> dict[str, Any] | None:
    """Query live local NVIDIA GPU metrics (util, VRAM MiB, temperature) for admission & safety checks."""
    if fixture_env and (fixture := os.environ.get(fixture_env)):
        raw = Path(fixture).read_text(encoding="utf-8-sig").strip()
        return json.loads(raw) if raw and raw != "null" else None
    run_fn = subprocess.run if runner is None else runner
    extra = WIN_NO_WINDOW if (os.name == "nt" and (runner is None or runner is subprocess.run)) else {}
    query = [
        "nvidia-smi",
        "--query-gpu=name,utilization.gpu,utilization.memory,memory.used,memory.free,memory.total,temperature.gpu",
        "--format=csv,noheader,nounits",
    ]
    try:
        res = run_fn(query, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5, check=False, **extra)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if res.returncode != 0 or not (res.stdout or "").strip():
        return None
    parts = [p.strip() for p in res.stdout.strip().splitlines()[0].split(",")]
    if len(parts) < 7:
        return None
    try:
        return {
            "name": parts[0], "gpu_util": float(parts[1]), "mem_util": float(parts[2]),
            "mem_used_mib": float(parts[3]), "free_mib": float(parts[4]),
            "mem_total_mib": float(parts[5]), "temp_c": float(parts[6]),
        }
    except ValueError:
        return None


def _probe_ram_gb() -> tuple[float, float]:
    """Return `(total_ram_gb, available_ram_gb)` using pure stdlib across Windows/Linux/macOS."""
    if os.name == "nt":
        class _MemStat(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        st = _MemStat()
        st.dwLength = ctypes.sizeof(_MemStat)
        try:
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
                gib = 1024.0 ** 3
                return round(st.ullTotalPhys / gib, 2), round(st.ullAvailPhys / gib, 2)
        except Exception:
            pass
    elif sys.platform == "darwin":
        try:
            out = subprocess.check_output(["sysctl", "-n", "hw.memsize"], text=True, timeout=3).strip()
            tot = round(int(out) / (1024.0 ** 3), 2)
            return tot, round(tot * 0.5, 2)
        except Exception:
            pass
    else:
        meminfo = Path("/proc/meminfo")
        if meminfo.is_file():
            vals: dict[str, int] = {}
            for ln in meminfo.read_text(encoding="utf-8", errors="replace").splitlines():
                parts = ln.split()
                if len(parts) >= 2 and parts[0].rstrip(":") in ("MemTotal", "MemAvailable") and parts[1].isdigit():
                    vals[parts[0].rstrip(":")] = int(parts[1])
            if "MemTotal" in vals:
                tot = round(vals["MemTotal"] / (1024.0 ** 2), 2)
                avail = round(vals.get("MemAvailable", vals["MemTotal"] // 2) / (1024.0 ** 2), 2)
                return tot, avail
    return 0.0, 0.0


def _probe_gpu() -> dict[str, Any]:
    """Probe local GPU name and total VRAM (GiB) via nvidia-smi without importing torch."""
    smi = shutil.which("nvidia-smi")
    if smi:
        try:
            proc = subprocess.run(
                [smi, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=4, check=False, **WIN_NO_WINDOW,
            )
            if proc.returncode == 0:
                lines = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
                per_gpu: list[tuple[str, float]] = []
                for ln in lines:
                    nm, _, mib_s = ln.rpartition(",")
                    try:
                        per_gpu.append((nm.strip(), round(float(mib_s.strip()) / 1024.0, 2)))
                    except ValueError:
                        continue
                if per_gpu:
                    vrams = [v for _, v in per_gpu]
                    return {
                        "vendor": "nvidia", "backend": "cuda", "name": per_gpu[0][0],
                        "vram_gb": min(vrams), "max_vram_gb": max(vrams),
                        "per_gpu_vram_gb": vrams, "count": len(per_gpu),
                    }
        except Exception:
            pass
    if sys.platform == "darwin" and platform.machine().lower() in ("arm64", "aarch64"):
        tot, _ = _probe_ram_gb()
        return {
            "vendor": "apple", "backend": "mps", "name": "Apple Silicon Unified",
            "vram_gb": tot, "count": 1, "unified": True, "mps_fleet_supported": False,
        }
    return {"vendor": "none", "backend": "cpu", "name": "none", "vram_gb": 0.0, "count": 0}


def probe_machine_resources() -> dict[str, Any]:
    """Auto-detect CPU cores, system RAM, OS, and GPU VRAM on the current device."""
    tot_ram, avail_ram = _probe_ram_gb()
    return {
        "os": "windows" if os.name == "nt" else ("macos" if sys.platform == "darwin" else "linux"),
        "arch": platform.machine() or "unknown",
        "cpu_logical": max(1, int(os.cpu_count() or 4)),
        "ram_total_gb": tot_ram, "ram_avail_gb": avail_ram, "gpu": _probe_gpu(),
    }


def compute_resource_guard(
    resources: dict[str, Any],
    *,
    max_cpu_fraction: float = 0.50,
    min_free_cores: int = 4,
    max_vram_fraction: float | None = None,
    min_free_vram_gb: float | None = None,
    min_free_ram_gb: float = 4.0,
) -> dict[str, Any]:
    """Compute CPU & GPU guardrails from probed device specs to keep desktop usage smooth."""
    os_name = str(resources.get("os") or ("windows" if os.name == "nt" else "linux")).lower()
    is_win = os_name == "windows"
    cpu = max(1, int(resources.get("cpu_logical") or 4))
    frac_threads = max(1, int(cpu * max(0.10, min(1.0, float(max_cpu_fraction)))))
    max_cpu_threads = max(1, min(frac_threads, cpu - int(min_free_cores))) if cpu > min_free_cores else max(1, cpu // 2)

    ram_tot = float(resources.get("ram_total_gb") or 0.0)
    reserve_ram = round(max(float(min_free_ram_gb), ram_tot * 0.25), 1) if ram_tot > 0 else float(min_free_ram_gb)
    max_ram_gb = round(max(2.0, ram_tot - reserve_ram), 1) if ram_tot > reserve_ram else 0.0

    gpu = resources.get("gpu") if isinstance(resources.get("gpu"), dict) else {}
    vram_gb = float(gpu.get("vram_gb") or 0.0)
    eff_max_vram_f = float(max_vram_fraction) if max_vram_fraction is not None else (0.50 if is_win else 0.75)
    eff_min_free_vram = float(min_free_vram_gb) if min_free_vram_gb is not None else (6.0 if is_win else 4.0)
    if vram_gb > 0:
        headroom_f = (vram_gb - eff_min_free_vram) / vram_gb if vram_gb > eff_min_free_vram else min(eff_max_vram_f, 0.50)
        vram_fraction = round(max(0.10, min(eff_max_vram_f, headroom_f)), 4)
    else:
        vram_fraction = round(eff_max_vram_f, 4)

    env_overrides = {
        "OMP_NUM_THREADS": str(max_cpu_threads), "MKL_NUM_THREADS": str(max_cpu_threads),
        "OPENBLAS_NUM_THREADS": str(max_cpu_threads), "NUMEXPR_NUM_THREADS": str(max_cpu_threads),
        "TORCH_NUM_THREADS": str(max_cpu_threads), "RDS_MAX_CPU_THREADS": str(max_cpu_threads),
        "RDS_LOCAL_VRAM_FRACTION": str(vram_fraction), "RDS_LOCAL_VRAM_MIN_FREE_GB": str(eff_min_free_vram),
        "RDS_MIN_FREE_RAM_GB": str(reserve_ram),
    }
    return {
        "os": os_name, "cpu_logical": cpu, "max_cpu_threads": max_cpu_threads, "process_priority": "below_normal",
        "ram_total_gb": ram_tot, "min_free_ram_gb": reserve_ram, "max_ram_gb": max_ram_gb,
        "gpu_name": str(gpu.get("name") or "none"), "gpu_vram_gb": vram_gb,
        "vram_fraction": vram_fraction, "min_free_vram_gb": eff_min_free_vram,
        "wddm_protection": is_win and vram_gb > 0, "env_overrides": env_overrides,
    }


def resolve_active_guard(profile: dict[str, Any] | None = None, *, include_storage: bool = True) -> dict[str, Any]:
    """Merge live hardware auto-probe with optional profile `local_resource_guard` & `storage_guard`."""
    res = probe_machine_resources()
    cfg = (profile or {}).get("local_resource_guard") if isinstance(profile, dict) else None
    cfg = cfg if isinstance(cfg, dict) else {}
    guard = compute_resource_guard(
        res,
        max_cpu_fraction=float(cfg.get("max_cpu_fraction", 0.50)),
        min_free_cores=int(cfg.get("min_free_cores", 4)),
        max_vram_fraction=float(cfg["max_vram_fraction"]) if "max_vram_fraction" in cfg else None,
        min_free_vram_gb=float(cfg["min_free_vram_gb"]) if "min_free_vram_gb" in cfg else None,
        min_free_ram_gb=float(cfg.get("min_free_ram_gb", 4.0)),
    )
    if "max_cpu_threads" in cfg and int(cfg["max_cpu_threads"]) > 0:
        capped = min(int(cfg["max_cpu_threads"]), res["cpu_logical"])
        guard["max_cpu_threads"] = capped
        for k in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS", "NUMEXPR_NUM_THREADS", "TORCH_NUM_THREADS", "RDS_MAX_CPU_THREADS"):
            guard["env_overrides"][k] = str(capped)
    cpu_offload = str(cfg.get("cpu_offload") or "local").strip().lower()
    if cpu_offload not in ("local", "colab_cpu", "colab_cpu_highmem", "gpuhub"):
        cpu_offload = "local"
    guard["cpu_offload"] = cpu_offload
    guard["cpu_offload_min_sec"] = max(0, int(cfg.get("cpu_offload_min_sec", 120)))
    hint_map = {
        "colab_cpu_highmem": "rds colab submit --gpus CPU_HIGHMEM,CPU --script <script.py> --out-dir <out_dir>",
        "colab_cpu": "rds colab submit --gpus CPU --script <script.py> --out-dir <out_dir>",
        "gpuhub": "gpuctl run --gpus 0 --json -- <CMD>",
    }
    guard["cpu_offload_hint"] = hint_map.get(cpu_offload, "")
    out: dict[str, Any] = {"resources": res, "guard": guard}
    if include_storage:
        st = _load_storage_guard(profile)
        out["storage"] = st
        if isinstance(st, dict) and isinstance(st.get("env_overrides"), dict):
            guard["env_overrides"].update(st["env_overrides"])
    return out


def format_guard_summary(res: dict[str, Any], guard: dict[str, Any]) -> str:
    del res
    gpu_str = (
        f"{guard['gpu_name']} ({guard['gpu_vram_gb']:.1f} GiB -> cap {guard['vram_fraction']:.2f}, "
        f"reserve >= {guard['min_free_vram_gb']:.0f} GB)"
        if guard["gpu_vram_gb"] > 0
        else "CPU-only"
    )
    ram_str = f"{guard['ram_total_gb']:.1f} GiB (reserve >= {guard['min_free_ram_gb']:.1f} GB)" if guard["ram_total_gb"] > 0 else "unknown"
    off = str(guard.get("cpu_offload") or "local")
    off_str = f" | Heavy CPU (>{guard.get('cpu_offload_min_sec', 120)}s) -> {off}" if off != "local" else ""
    return (
        f"CPU {guard['cpu_logical']} threads -> cap {guard['max_cpu_threads']} ({guard['process_priority']}) | "
        f"RAM {ram_str} | GPU {gpu_str}{off_str}"
    )


def _rss_peak_bytes() -> int:
    if os.name == "nt":
        try:
            class _PMC(ctypes.Structure):
                _fields_ = [
                    ("cb", ctypes.c_ulong), ("PageFaultCount", ctypes.c_ulong),
                    ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            pmc = _PMC()
            pmc.cb = ctypes.sizeof(_PMC)
            hproc = ctypes.windll.kernel32.GetCurrentProcess()
            if ctypes.windll.psapi.GetProcessMemoryInfo(hproc, ctypes.byref(pmc), pmc.cb):
                return int(pmc.PeakWorkingSetSize)
        except Exception:
            return 0
    try:
        import resource as _res  # noqa: PLC0415

        r = _res.getrusage(_res.RUSAGE_SELF).ru_maxrss
        return int(r if sys.platform == "darwin" else r * 1024)
    except Exception:
        return 0


def probe_disk_read(path: Path, read_mb: int = 128) -> dict[str, Any]:
    """Measure sequential disk read throughput (MB/s) on the directory holding data."""
    target = path.expanduser().resolve()
    target.mkdir(parents=True, exist_ok=True)
    usage = shutil.disk_usage(target)
    res: dict[str, Any] = {"path": str(target), "free_gib": round(usage.free / (1024.0 ** 3), 2), "source": "os"}
    if read_mb <= 0:
        return res
    chunk = os.urandom(1 << 20)
    fd, name = tempfile.mkstemp(prefix=".rds_probe_read_", dir=target)
    try:
        with os.fdopen(fd, "wb") as f:
            for _ in range(read_mb):
                f.write(chunk)
            f.flush()
            os.fsync(f.fileno())
        cache_note = "page cache NOT dropped (upper bound)"
        with open(name, "rb", buffering=0) as f:
            if hasattr(os, "posix_fadvise"):
                os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
                cache_note = "page cache dropped (posix_fadvise)"
            elif sys.platform == "darwin":
                import fcntl  # noqa: PLC0415

                fcntl.fcntl(f.fileno(), 48, 1)
                cache_note = "page cache bypassed (F_NOCACHE)"
            t0 = time.perf_counter()
            while f.read(8 << 20):
                pass
            dt = max(1e-6, time.perf_counter() - t0)
        res["seq_read_mb_s"] = round(read_mb / dt, 1)
        res["seq_read_source"] = f"measured ({read_mb} MB, {cache_note})"
    finally:
        with contextlib.suppress(OSError):
            os.unlink(name)
    return res


@contextlib.contextmanager
def stage_timer(
    name: str,
    *,
    work: float | None = None,
    unit: str = "",
    resource: str = "",
    path: str | os.PathLike | None = None,
) -> Iterator[None]:
    """Non-blocking per-stage wall-clock + memory recorder appending JSON lines to `timing.jsonl`."""
    torch = sys.modules.get("torch")
    cuda = bool(torch is not None and torch.cuda.is_available())
    if cuda:
        torch.cuda.synchronize()
        torch.cuda.reset_peak_memory_stats()
    t0, ok = time.perf_counter(), False
    try:
        yield
        ok = True
    finally:
        if cuda:
            torch.cuda.synchronize()
        rec: dict[str, Any] = {
            "name": name, "work": work, "unit": unit, "resource": resource,
            "wall_s": round(time.perf_counter() - t0, 6), "ok": ok,
            "host_rss_peak_bytes": _rss_peak_bytes(),
            "time": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        if cuda:
            dev = torch.cuda.current_device()
            rec["gpu_mem_peak_bytes"] = int(torch.cuda.max_memory_reserved(dev))
            rec["gpu_mem_capacity_bytes"] = int(torch.cuda.get_device_properties(dev).total_memory)
        out = Path(path or os.environ.get("RDS_STAGE_TIMING", "timing.jsonl"))
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")


def _desktop_pause_path() -> Path:
    return Path.home() / ".rds" / "local_gpu_pause.json"


def set_local_gpu_pause(paused: bool, *, reason: str = "") -> dict[str, Any]:
    """Toggle desktop-safe local CUDA drain/pause."""
    p = _desktop_pause_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    if not paused:
        if p.is_file():
            p.unlink(missing_ok=True)
        return {"ok": True, "paused": False, "reason": "", "action": "local_cuda_resumed"}
    rec = {
        "paused": True,
        "reason": (reason or "desktop_priority").strip(),
        "paused_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    p.write_text(json.dumps(rec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"ok": True, **rec, "action": "graceful_drain_and_hold_local_cuda"}


def get_local_gpu_pause() -> dict[str, Any]:
    p = _desktop_pause_path()
    if not p.is_file():
        return {"paused": False, "reason": ""}
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
        return {
            "paused": bool(data.get("paused")),
            "reason": str(data.get("reason") or ""),
            "paused_at": str(data.get("paused_at") or ""),
        }
    except (OSError, ValueError):
        return {"paused": False, "reason": ""}


class CorruptLeaseStoreError(RuntimeError):
    """Raised when an existing local compute lease JSON file cannot be parsed cleanly."""


def _default_lease_path() -> Path:
    custom = os.environ.get("RDS_COMPUTE_LEASE_FILE", "").strip()
    return Path(custom).expanduser() if custom else (Path.home() / ".cache" / "rds" / "compute_leases.json")


@contextlib.contextmanager
def _compute_lock(lease_path: Path, *, timeout_sec: float = 10.0):
    lock_file = lease_path.with_name(f"{lease_path.name}.lock")
    if lock_file.is_dir():
        shutil.rmtree(lock_file, ignore_errors=True)
    try:
        with _kfs.exclusive_file_lock(lock_file, stale_sec=30.0, wait_sec=max(0.5, float(timeout_sec))):
            yield
    except _kfs.LockConflictError as exc:
        raise TimeoutError(f"timed out waiting for compute lock: {lock_file}") from exc


def _load_raw_leases(path: Path, *, strict: bool = False) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        if strict:
            raise CorruptLeaseStoreError(f"corrupt lease store {path}: {exc}") from exc
        return []
    if not isinstance(data, list) or any(not isinstance(x, dict) for x in data):
        if strict:
            raise CorruptLeaseStoreError(f"corrupt lease store {path}: expected JSON list of objects")
        return [x for x in data if isinstance(x, dict)] if isinstance(data, list) else []
    return data


def load_leases(
    *, lease_path: Path | None = None, now_ts: float | None = None, prune: bool = False, strict: bool = False
) -> list[dict[str, Any]]:
    """Return active non-expired local compute leases."""
    path = lease_path or _default_lease_path()
    now = time.time() if now_ts is None else now_ts
    alive: list[dict[str, Any]] = []
    changed = False
    for r in _load_raw_leases(path, strict=strict):
        if float(r.get("expires_ts") or 0.0) <= now or (
            r.get("host") == "local" and r.get("pid") and not _kfs.pid_alive(int(r["pid"]), default_invalid=True)
        ):
            changed = True
            continue
        alive.append(r)
    if prune and changed and path.is_file():
        with contextlib.suppress(OSError):
            _kfs.atomic_write_json(path, alive, indent=2)
    return alive


def reserve_slot(
    host: str,
    gpu_index: int | None,
    *,
    task: str = "",
    owner: str = "",
    ttl_min: int = 180,
    pid: int | None = None,
    lease_path: Path | None = None,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Atomically claim a `(host, gpu_index)` local GPU lease."""
    path = lease_path or _default_lease_path()
    with _compute_lock(path):
        now = time.time() if now_ts is None else now_ts
        try:
            cur = load_leases(lease_path=path, now_ts=now, prune=True, strict=True)
        except CorruptLeaseStoreError as exc:
            return {"ok": False, "corrupt_store": True, "conflicts": [str(exc)], "lease": None}
        eff_owner = (owner or f"agent-{os.getpid()}").strip()
        conflicts = [
            f"{host}:gpu{gpu_index} already held by {r.get('owner')}"
            for r in cur
            if gpu_index is not None and r.get("host") == host and r.get("gpu_index") == gpu_index
        ]
        if conflicts:
            return {"ok": False, "conflicts": conflicts, "lease": None}
        exp_ts = now + max(1, int(ttl_min)) * 60.0
        lease: dict[str, Any] = {
            "lease_id": f"lease-{uuid.uuid4().hex[:8]}", "host": host, "gpu_index": gpu_index,
            "owner": eff_owner, "task": (task or "experiment").strip()[:120], "pid": pid,
            "created_at": _dt.datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M:%S"),
            "expires_at": _dt.datetime.fromtimestamp(exp_ts).strftime("%Y-%m-%d %H:%M:%S"),
            "expires_ts": exp_ts,
        }
        _kfs.atomic_write_json(path, [*cur, lease], indent=2)
        return {"ok": True, "conflicts": [], "lease": lease}


def release_slot(lease_id_or_owner: str, *, lease_path: Path | None = None) -> dict[str, Any]:
    """Release all local GPU leases matching `lease_id` or `owner`."""
    path, key = lease_path or _default_lease_path(), (lease_id_or_owner or "").strip()
    with _compute_lock(path):
        try:
            cur = load_leases(lease_path=path, prune=True, strict=True)
        except CorruptLeaseStoreError as exc:
            return {"ok": False, "corrupt_store": True, "released": 0, "error": str(exc), "key": key}
        kept = [r for r in cur if r.get("lease_id") != key and r.get("owner") != key]
        removed = len(cur) - len(kept)
        if removed > 0:
            _kfs.atomic_write_json(path, kept, indent=2)
        return {"ok": True, "released": removed, "key": key}


def cli_resources_local(argv: list[str]) -> int:
    """CLI handler for local hardware/guard probe and desktop GPU pause."""
    if argv and argv[0] in ("pause", "resume", "drain-status"):
        ap = argparse.ArgumentParser(prog=f"rds resources {argv[0]}")
        ap.add_argument("--reason", default="desktop_or_gaming")
        ap.add_argument("--json", action="store_true")
        a = ap.parse_args(argv[1:])
        st = get_local_gpu_pause() if argv[0] == "drain-status" else set_local_gpu_pause(argv[0] == "pause", reason=a.reason)
        msg = f"LOCAL GPU PAUSE: paused={st['paused']} reason={st.get('reason') or 'none'}"
        print(json.dumps(st, ensure_ascii=False) if a.json else msg)
        return 0
    ap = argparse.ArgumentParser(description="Auto-probe local hardware, guardrails, and disk throughput.")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--bench", action="store_true")
    ap.add_argument("--bench-dir", type=Path, default=Path("."))
    ap.add_argument("--read-mb", type=int, default=64)
    args = ap.parse_args(argv)
    info = resolve_active_guard(_load_profile_mod().load_profile())
    if args.bench:
        info["bench"] = {"disk": probe_disk_read(args.bench_dir, read_mb=args.read_mb)}
    if args.json:
        print(json.dumps(info, ensure_ascii=False, indent=2))
    else:
        print(format_guard_summary(info["resources"], info["guard"]))
        if info.get("storage"):
            print(f"Storage : {format_storage_summary(info['storage'])}")
            for al in info["storage"].get("alerts") or []:
                print(f"WARN    : {al}")
    return 0
