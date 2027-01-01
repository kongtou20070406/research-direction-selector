"""Local hardware probes, desktop protection guardrails, GPUHub (`gpuctl`) adapter, and shared OS/SQLite helpers.

Consolidates:
- Cross-device CPU/RAM/GPU (`nvidia-smi` single unified parser), Apple MPS, disk/matmul benchmarks, stage_timer, and desktop CUDA pause
- Generic GPUHub (`gpuctl`) discovery, auth/class/job probe, fleet host adapter, and SHA-256 + Ed25519 verified installer
- Opt-in Windows Toast helper (`notify_windows`) and shared WAL SQLite opener (`open_wal_db`).
"""

from __future__ import annotations

import argparse
import contextlib
import ctypes
import hashlib
import json
import os
import platform
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any, Iterator

from rds.compute import proofline as _pl
from rds.kernel import fs as _kfs
from rds.kernel import profile as _kprof

sys.dont_write_bytecode = True

PROOFLINE_FIELDS = _pl.PROOFLINE_FIELDS
_probe_proofline_module = _pl._probe_proofline_module
candidate_proofline_roots = _pl.candidate_proofline_roots
format_proofline_env_status = _pl.format_proofline_env_status
load_proofline = _pl.load_proofline
probe_proofline_capabilities = _pl.probe_proofline_capabilities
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


def _probe_ram_gb() -> tuple[float, float]:
    """Return `(total_ram_gb, available_ram_gb)` using pure stdlib across Windows/Linux/macOS."""
    if os.name == "nt":
        class _MemStat(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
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
        "ram_total_gb": tot_ram,
        "ram_avail_gb": avail_ram,
        "gpu": _probe_gpu(),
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
        "OMP_NUM_THREADS": str(max_cpu_threads),
        "MKL_NUM_THREADS": str(max_cpu_threads),
        "OPENBLAS_NUM_THREADS": str(max_cpu_threads),
        "NUMEXPR_NUM_THREADS": str(max_cpu_threads),
        "TORCH_NUM_THREADS": str(max_cpu_threads),
        "RDS_MAX_CPU_THREADS": str(max_cpu_threads),
        "RDS_LOCAL_VRAM_FRACTION": str(vram_fraction),
        "RDS_LOCAL_VRAM_MIN_FREE_GB": str(eff_min_free_vram),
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


def probe_matmul_tflops(seconds: float = 2.0) -> dict[str, Any]:
    """Measure achieved dense matmul TFLOP/s (FMA=2 FLOPs) on active device."""
    try:
        import torch  # type: ignore[import-not-found]
    except Exception:
        torch = None
    if torch is None:
        try:
            import numpy as np  # type: ignore[import-not-found]
        except Exception:
            return {"achieved_tflops": None, "source": "unavailable (no torch/numpy)"}
        n = 1024
        a, b = np.random.rand(n, n).astype(np.float32), np.random.rand(n, n).astype(np.float32)
        _ = a @ b
        iters, t0 = 0, time.perf_counter()
        while time.perf_counter() - t0 < seconds:
            _ = a @ b
            iters += 1
        dt = max(1e-6, time.perf_counter() - t0)
        return {
            "device": "cpu(numpy)", "dtype": "float32", "n": n,
            "achieved_tflops": round(2.0 * (n ** 3) * iters / dt / 1e12, 3),
            "source": f"measured ({iters}x {n}x{n}, {dt:.1f}s, FMA=2)",
        }
    if torch.cuda.is_available():
        dev, dtype, n, sync = "cuda", torch.bfloat16, 4096, torch.cuda.synchronize
    elif getattr(torch.backends, "mps", None) and torch.backends.mps.is_available():
        dev, dtype, n, sync = "mps", torch.float16, 2048, torch.mps.synchronize
    else:
        dev, dtype, n, sync = "cpu", torch.float32, 1024, (lambda: None)
    a, b = torch.randn(n, n, device=dev, dtype=dtype), torch.randn(n, n, device=dev, dtype=dtype)
    for _ in range(2):
        _ = a @ b
    sync()
    iters, t0, step_batch = 0, time.perf_counter(), (5 if dev != "cpu" else 1)
    while time.perf_counter() - t0 < seconds:
        for _ in range(step_batch):
            _ = a @ b
        iters += step_batch
        sync()
    dt = max(1e-6, time.perf_counter() - t0)
    return {
        "device": dev, "dtype": str(dtype).replace("torch.", ""), "n": n,
        "achieved_tflops": round(2.0 * (n ** 3) * iters / dt / 1e12, 3),
        "source": f"measured ({iters}x {n}x{n}, {dt:.1f}s, FMA=2)",
    }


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


def summarize_stage_timings(stages: list[dict[str, Any]], timing_records: list[dict[str, Any]]) -> dict[str, Any]:
    """Compare measured stage slices against theoretical lower bounds (advisory)."""
    rows: list[dict[str, Any]] = []
    for st in stages:
        name, work, peak = str(st["name"]), float(st["work"]), float(st["peak"])
        bound_s = work / peak
        recs = [r for r in timing_records if r.get("name") == name and r.get("ok", True)]
        row: dict[str, Any] = {
            "name": name, "work": work, "unit": str(st.get("unit") or ""), "resource": str(st.get("resource") or ""),
            "bound_s": round(bound_s, 6), "measured_s": None, "ratio": None, "mem_pct": None, "flags": [],
        }
        if recs:
            wall = sum(float(r.get("wall_s") or 0.0) for r in recs)
            slice_work = float(st.get("slice_work") or sum(float(r.get("work") or 0.0) for r in recs))
            if slice_work > 0:
                extrap = wall * work / slice_work
                row["measured_s"] = round(extrap, 6)
                row["ratio"] = round(extrap / bound_s, 3) if bound_s > 0 else None
            caps = [
                float(r["gpu_mem_peak_bytes"]) / float(r["gpu_mem_capacity_bytes"])
                for r in recs if r.get("gpu_mem_capacity_bytes")
            ]
            if caps:
                row["mem_pct"] = round(100.0 * max(caps), 1)
        else:
            row["flags"].append("not_timed")
        if row["ratio"] is not None and row["ratio"] > 3.0:
            row["flags"].append("profile_stage (>3x bound)")
        if row["mem_pct"] is not None and row["mem_pct"] > 85.0:
            row["flags"].append("memory_high (>85% capacity)")
        rows.append(row)
    bounds = [r["bound_s"] for r in rows]
    meas = [r["measured_s"] for r in rows if r["measured_s"] is not None]
    return {
        "advisory": True, "rows": rows,
        "bound_serial_s": round(sum(bounds), 6), "bound_overlap_s": round(max(bounds, default=0.0), 6),
        "measured_serial_s": round(sum(meas), 6) if meas else None,
        "measured_overlap_s": round(max(meas), 6) if meas else None,
    }


def _desktop_pause_path() -> Path:
    return Path.home() / ".rds" / "local_gpu_pause.json"


def set_local_gpu_pause(paused: bool, *, reason: str = "") -> dict[str, Any]:
    """Toggle desktop-safe local CUDA drain/pause (`rds resources pause|resume`)."""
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


def resolve_gpuhub_config(profile: dict[str, Any] | None = None) -> dict[str, str]:
    """Return configured gpuhub portal URL and binary path from env + local profile.json."""
    prof = profile if isinstance(profile, dict) else (_load_profile_mod().load_profile() or {})
    raw = prof.get("gpuhub") if isinstance(prof.get("gpuhub"), dict) else {}
    url = str(os.environ.get("GPUCTL_URL") or os.environ.get("GPUHUB_URL") or raw.get("url") or "").strip().rstrip("/")
    bin_p = str(os.environ.get("GPUHUB_BIN") or raw.get("bin") or "").strip()
    return {"url": url, "bin": bin_p}


def find_gpuctl(project_root: Path | None = None, profile: dict[str, Any] | None = None) -> str | None:
    """Locate `gpuctl` binary without assuming global PATH installation."""
    cfg = resolve_gpuhub_config(profile)
    exe = "gpuctl.exe" if os.name == "nt" else "gpuctl"
    cands: list[Path] = []
    if cfg["bin"]:
        cands.append(Path(cfg["bin"]).expanduser())
    for base in (project_root, Path.cwd()):
        if base is not None:
            with contextlib.suppress(OSError):
                cands.append(Path(base).expanduser().resolve() / ".gpuhub" / "bin" / exe)
    cands.append(Path.home() / ".gpuhub" / "bin" / exe)
    for c in cands:
        if c.is_file():
            return str(c)
    which = shutil.which("gpuctl")
    return str(which) if which else None


def _run_gpuctl_json(
    bin_path: str,
    args: list[str],
    *,
    timeout: int = 12,
    runner=subprocess.run,
) -> tuple[int, Any, str]:
    try:
        proc = runner(
            [bin_path, *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 5, None, str(exc)
    raw = (proc.stdout or "").strip() or (proc.stderr or "").strip()
    parsed = None
    if raw:
        try:
            parsed = json.loads(raw)
        except ValueError:
            s, e = raw.find("{"), raw.rfind("}")
            if s >= 0 and e > s:
                with contextlib.suppress(ValueError):
                    parsed = json.loads(raw[s : e + 1])
    return int(proc.returncode), parsed, raw


def _normalize_class_list(payload: Any) -> list[dict[str, Any]]:
    raw_items: list[dict[str, Any]] = []
    if isinstance(payload, list):
        raw_items = [x for x in payload if isinstance(x, dict)]
    elif isinstance(payload, dict):
        for key in ("classes", "gpu_classes", "gpus", "items"):
            val = payload.get(key)
            if isinstance(val, list):
                raw_items = [x for x in val if isinstance(x, dict)]
                break
            if isinstance(val, dict):
                raw_items = [{**cv, "class": cv.get("class", ck)} for ck, cv in val.items() if isinstance(cv, dict)]
                break
    out: list[dict[str, Any]] = []
    for it in raw_items:
        try:
            cls_key = str(it.get("class") or it.get("name") or it.get("id") or "").strip().lower()
            if not cls_key:
                continue
            known_def = _pl.GPUHUB_CLASS_DEFAULTS.get(cls_key)
            def_name = known_def[0] if known_def else f"GPUHub {cls_key.upper()}"
            gpu_name = str(it.get("gpu_name") or it.get("model") or it.get("label") or def_name)
            explicit_vram = it.get("vram_gb") or it.get("memory_gb") or it.get("gpu_memory_gb")
            name_gb = re.search(r"(\d+(?:\.\d+)?)\s*gb\b", gpu_name, re.I)
            if explicit_vram is not None:
                vram, vram_known = float(explicit_vram), float(explicit_vram) > 0
            elif name_gb is not None:
                vram, vram_known = float(name_gb.group(1)), float(name_gb.group(1)) > 0
            elif known_def is not None:
                vram, vram_known = float(known_def[1]), True
            else:
                vram, vram_known = 0.0, False
            free_n = max(0, int(it.get("free") if it.get("free") is not None else it.get("free_gpus", 0)))
            busy_n = max(0, int(it.get("busy") if it.get("busy") is not None else it.get("busy_gpus", 0)))
            foreign_n = max(0, int(it.get("foreign") or 0))
            total_n = max(0, int(it.get("total") or it.get("total_gpus") or (free_n + busy_n + foreign_n)))
            queued_n = max(0, int(it.get("queued") or it.get("queued_jobs") or 0))
            max_per_job = max(1, int(it.get("max_gpus_per_job") or (total_n or free_n or 1)))
            unsched = bool(it.get("unschedulable") or str(it.get("status") or "").lower() in ("unschedulable", "no_new_jobs"))
            win_closed = bool(
                it.get("window_closed") or (it.get("window_open") is False)
                or str(it.get("window_state") or "").lower() == "closed"
            )
            out.append({
                "class": cls_key, "gpu_name": gpu_name, "vram_gb": round(vram, 1), "vram_known": vram_known,
                "total": total_n, "free": free_n, "busy": busy_n, "foreign": foreign_n, "queued": queued_n,
                "max_gpus_per_job": max_per_job, "gpu_metrics": bool(it.get("gpu_metrics")),
                "unschedulable": unsched, "window_open": not win_closed,
                "window_stop_notice_at": str(it.get("window_stop_notice_at") or ""),
                "window_closes_at": str(it.get("window_closes_at") or ""),
            })
        except (TypeError, ValueError):
            continue
    return out


def probe_gpuhub(
    *,
    project_root: Path | None = None,
    profile: dict[str, Any] | None = None,
    include_jobs: bool = False,
    runner=subprocess.run,
) -> dict[str, Any]:
    """Probe local `gpuctl` availability, authentication, GPU classes, and optional active jobs."""
    cfg = resolve_gpuhub_config(profile)
    bin_path = find_gpuctl(project_root=project_root, profile=profile)
    base_err = {"installed": False, "authenticated": False, "reachable": False, "bin": "", "portal_url": cfg["url"], "classes": [], "jobs": []}
    if not bin_path:
        return {**base_err, "error": "gpuctl not found (install via `rds resources gpuhub install --url <PORTAL_URL>`)"}
    base_err.update({"installed": True, "bin": bin_path})
    rc_w, who, raw_w = _run_gpuctl_json(bin_path, ["whoami", "--json"], runner=runner)
    if rc_w == 3:
        return {**base_err, "error": f"not_authenticated: run `{bin_path} login --url {cfg['url'] or '<PORTAL_URL>'}`"}
    if rc_w != 0:
        return {**base_err, "error": f"whoami failed (exit {rc_w}): {raw_w[:200]}"}
    if not isinstance(who, dict):
        return {**base_err, "error": f"whoami returned invalid JSON payload: {raw_w[:160]}"}
    portal_url = str(who.get("portal_url") or who.get("url") or cfg["url"])
    raw_user = who.get("user")
    if isinstance(raw_user, dict):
        user = str(raw_user.get("username") or raw_user.get("display_name") or raw_user.get("email") or "")
        st_info = raw_user.get("storage") if isinstance(raw_user.get("storage"), dict) else {}
    else:
        user = str(raw_user or who.get("username") or who.get("email") or "")
        st_info = who.get("storage") if isinstance(who.get("storage"), dict) else {}
    rc_g, gpus_raw, raw_g = _run_gpuctl_json(bin_path, ["gpus", "--json"], runner=runner)
    gpus_ok = (rc_g == 0) and isinstance(gpus_raw, (dict, list))
    classes = _normalize_class_list(gpus_raw) if gpus_ok else []
    cpu_slots = gpus_raw.get("cpu_slots") if isinstance(gpus_raw, dict) else None
    jobs: list[dict[str, Any]] = []
    jobs_ok: bool | None = None
    jobs_error = ""
    if include_jobs:
        rc_l, ls_raw, raw_l = _run_gpuctl_json(bin_path, ["ls", "--json"], runner=runner)
        if rc_l == 0 and isinstance(ls_raw, (list, dict)):
            jobs_ok = True
            items = ls_raw if isinstance(ls_raw, list) else (ls_raw.get("jobs") or ls_raw.get("items") or [])
            jobs = [x for x in items if isinstance(x, dict)]
        else:
            jobs_ok, jobs_error = False, f"jobs query failed (exit {rc_l}): {raw_l[:160]}"
    err_s = "" if gpus_ok else (
        f"gpus query failed (exit {rc_g}): {raw_g[:180]}" if rc_g != 0 else f"gpus returned unparseable JSON: {raw_g[:160]}"
    )
    return {
        "installed": True, "authenticated": True, "reachable": gpus_ok, "bin": bin_path, "portal_url": portal_url,
        "user": user, "storage_used_pct": st_info.get("used_pct"), "storage_over_quota": bool(st_info.get("over_quota")),
        "classes": classes, "cpu_slots": cpu_slots, "jobs": jobs, "jobs_ok": jobs_ok, "jobs_error": jobs_error, "error": err_s,
    }


def probe_gpuhub_as_fleet_hosts(
    *,
    project_root: Path | None = None,
    profile: dict[str, Any] | None = None,
    runner=subprocess.run,
) -> list[dict[str, Any]]:
    """Convert authenticated `gpuhub` GPU classes into standard fleet host records."""
    st = probe_gpuhub(project_root=project_root, profile=profile, runner=runner)
    if not st.get("installed"):
        return []
    if not st.get("authenticated") or not st.get("reachable"):
        return [{
            "name": "gpuhub", "transport": "gpuhub", "dedicated": True, "reachable": False,
            "error": st.get("error") or "gpuhub unavailable",
            "portal_url": st.get("portal_url", ""), "gpuctl_bin": st.get("bin", ""), "gpus": [],
        }]
    hosts: list[dict[str, Any]] = []
    for cls in st.get("classes") or []:
        cname = cls["class"]
        schedulable = bool(cls["window_open"] and not cls["unschedulable"])
        free_n = int(cls["free"]) if schedulable else 0
        slot_cap = min(free_n, int(cls["max_gpus_per_job"]))
        gpus = [
            {
                "index": idx, "name": cls["gpu_name"], "total_vram_gb": cls["vram_gb"],
                "used_vram_gb": 0.0, "free_vram_gb": cls["vram_gb"], "util_pct": 0.0,
                "active_apps": [], "perf": _pl.estimate_gpu_perf(cls["gpu_name"]),
            }
            for idx in range(slot_cap)
        ]
        err = "window_closed" if not cls["window_open"] else ("node_cache_full / unschedulable" if cls["unschedulable"] else "")
        hosts.append({
            "name": f"gpuhub:{cname}", "transport": "gpuhub", "gpuhub_class": cname,
            "portal_url": st.get("portal_url", ""), "gpuctl_bin": st.get("bin", ""),
            "dedicated": True, "reachable": True, "window_open": cls["window_open"],
            "unschedulable": cls["unschedulable"], "free_slots": free_n, "total_slots": cls["total"],
            "static_total_gpus": min(int(cls["total"]), int(cls["max_gpus_per_job"])) if int(cls["total"]) > 0 else 0,
            "gpu_vram_gb": cls["vram_gb"], "vram_known": bool(cls.get("vram_known", cls["vram_gb"] > 0)),
            "storage_over_quota": bool(st.get("storage_over_quota")), "cpu_slots": st.get("cpu_slots"),
            "queued": cls["queued"], "max_gpus_per_job": cls["max_gpus_per_job"], "error": err,
            "cpu_logical": None, "ram_total_gb": None, "ram_avail_gb": None, "load_1m": 0.0, "gpus": gpus,
        })
    return hosts


def install_gpuctl(
    portal_url: str,
    *,
    project_root: Path | None = None,
    save_profile: bool = True,
) -> dict[str, Any]:
    """Download, SHA-256 verify, and Ed25519 signature-verify `gpuctl` into `<project>/.gpuhub/bin/`."""
    portal = portal_url.strip().rstrip("/")
    if not portal.startswith(("http://", "https://")):
        raise ValueError(f"invalid portal URL: {portal_url!r}")
    sys_name = platform.system().lower()
    os_tok = "windows" if sys_name.startswith("win") else ("darwin" if sys_name == "darwin" else "linux")
    ext = ".exe" if os_tok == "windows" else ""
    mach = platform.machine().lower()
    arch_tok = "arm64" if ("arm" in mach or "aarch64" in mach) else "amd64"
    fname = f"gpuctl-{os_tok}-{arch_tok}{ext}"
    root = (project_root or Path.cwd()).expanduser().resolve()
    bin_dir = root / ".gpuhub" / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    tmp_p, final_p = bin_dir / fname, bin_dir / f"gpuctl{ext}"
    try:
        req_bin = urllib.request.Request(f"{portal}/downloads/{fname}", headers={"User-Agent": "rds-gpuhub/1.0"})
        with urllib.request.urlopen(req_bin, timeout=60) as r:
            data = r.read()
        tmp_p.write_bytes(data)
        req_sum = urllib.request.Request(f"{portal}/downloads/SHA256SUMS", headers={"User-Agent": "rds-gpuhub/1.0"})
        with urllib.request.urlopen(req_sum, timeout=20) as r:
            sums_txt = r.read().decode("utf-8", errors="replace")
        want = next(
            (ln.strip().split()[0].lower() for ln in sums_txt.splitlines()
             if ln.strip().endswith((f"  {fname}", f" *{fname}"))),
            "",
        )
        if not want:
            raise RuntimeError(f"checksum entry missing for {fname}")
        got = hashlib.sha256(data).hexdigest().lower()
        if got != want:
            raise RuntimeError(f"SHA-256 mismatch for {fname}: expected {want}, got {got}")
        if os_tok != "windows":
            os.chmod(tmp_p, 0o755)
        ver = subprocess.run([str(tmp_p), "version", "--verify", "--url", portal], capture_output=True, text=True, timeout=20, check=False)
        if ver.returncode != 0:
            raise RuntimeError(f"Ed25519 signature verification failed: {(ver.stderr or ver.stdout).strip()[:240]}")
        tmp_p.replace(final_p)
        (bin_dir / ".gitignore").write_text("*\n", encoding="utf-8")
    finally:
        if tmp_p.exists():
            tmp_p.unlink(missing_ok=True)

    saved_prof, profile_error = "", ""
    if save_profile:
        prof_p = _load_profile_mod().resolve_profile_path()
        if prof_p and prof_p.is_file():
            try:
                obj = json.loads(prof_p.read_text(encoding="utf-8-sig"))
                if isinstance(obj, dict):
                    obj["gpuhub"] = {"url": portal, "bin": str(final_p).replace("\\", "/")}
                    prof_p.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                    saved_prof = str(prof_p)
            except (OSError, ValueError) as exc:
                profile_error = str(exc)
    return {"ok": True, "bin": str(final_p), "portal_url": portal, "profile_updated": saved_prof, "profile_error": profile_error}


def cli_gpuhub(rest: list[str]) -> int:
    """CLI handler for `rds resources gpuhub [status|jobs|install|exec]`."""
    sub = rest[0] if (rest and not rest[0].startswith("-")) else "status"
    srest = rest[1:] if (rest and not rest[0].startswith("-")) else rest
    if sub == "install":
        ap = argparse.ArgumentParser(prog="rds resources gpuhub install")
        ap.add_argument("--url", required=True)
        ap.add_argument("--project", type=Path, default=None)
        ap.add_argument("--no-profile", action="store_true")
        ap.add_argument("--json", action="store_true")
        a = ap.parse_args(srest)
        out = install_gpuctl(a.url, project_root=a.project, save_profile=not a.no_profile)
        msg = f"GPUHUB INSTALLED: {out['bin']} (portal={out['portal_url']})"
        print(json.dumps(out, ensure_ascii=False, indent=2) if a.json else msg)
        return 0
    if sub == "exec":
        gbin = find_gpuctl()
        if not gbin:
            print("ERROR: gpuctl not found; run `rds resources gpuhub install --url <PORTAL_URL>`", file=sys.stderr)
            return 2
        pass_args = srest[1:] if (srest and srest[0] == "--") else srest
        return subprocess.run([gbin, *pass_args], check=False).returncode
    ap = argparse.ArgumentParser(prog="rds resources gpuhub")
    ap.add_argument("--jobs", action="store_true")
    ap.add_argument("--project", type=Path, default=None)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(srest)
    st = probe_gpuhub(project_root=a.project, include_jobs=(a.jobs or sub == "jobs"))
    if a.json:
        print(json.dumps(st, ensure_ascii=False, indent=2))
    else:
        tag = "OK" if (st["authenticated"] and st["reachable"]) else ("AUTH_NEEDED" if st["installed"] else "NOT_INSTALLED")
        print(f"GPUHUB [{tag}] portal={st.get('portal_url') or 'unset'} bin={st.get('bin') or 'none'}")
        if st.get("error"):
            print(f"  ! {st['error']}")
        for c in st.get("classes") or []:
            win = "open" if c["window_open"] else "window_closed"
            print(
                f"  {c['class']}: {c['gpu_name']} ({c['vram_gb']}GB) "
                f"free={c['free']}/{c['total']} queued={c['queued']} max/job={c['max_gpus_per_job']} [{win}]"
            )
        if st.get("jobs"):
            print(f"  jobs ({len(st['jobs'])}): " + ", ".join(f"#{j.get('id')}:{j.get('state')}" for j in st["jobs"][:8]))
    return 0 if (st["authenticated"] and st["reachable"]) else (3 if st["installed"] and not st["authenticated"] else 1)


def cli_resources_local(argv: list[str]) -> int:
    """CLI handler for local `rds resources [pause|resume|drain-status|--json|--bench|--summarize-stages]`."""
    if argv and argv[0] in ("pause", "resume", "drain-status"):
        ap = argparse.ArgumentParser(prog=f"rds resources {argv[0]}")
        ap.add_argument("--reason", default="desktop_or_gaming")
        ap.add_argument("--json", action="store_true")
        a = ap.parse_args(argv[1:])
        st = get_local_gpu_pause() if argv[0] == "drain-status" else set_local_gpu_pause(argv[0] == "pause", reason=a.reason)
        msg = f"LOCAL GPU PAUSE: paused={st['paused']} reason={st.get('reason') or 'none'}"
        print(json.dumps(st, ensure_ascii=False) if a.json else msg)
        return 0
    ap = argparse.ArgumentParser(description="Auto-probe hardware, guardrails, throughput bench, and stage timing.")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--bench", action="store_true")
    ap.add_argument("--bench-dir", type=Path, default=Path("."))
    ap.add_argument("--read-mb", type=int, default=64)
    ap.add_argument("--summarize-stages", type=Path, default=None)
    ap.add_argument("--timing", type=Path, default=Path("timing.jsonl"))
    args = ap.parse_args(argv)
    if args.summarize_stages is not None:
        raw_st = json.loads(args.summarize_stages.read_text(encoding="utf-8-sig"))
        stages = raw_st["stages"] if isinstance(raw_st, dict) else list(raw_st)
        recs = (
            [json.loads(ln) for ln in args.timing.read_text(encoding="utf-8-sig").splitlines() if ln.strip()]
            if args.timing.is_file() else []
        )
        summary = summarize_stage_timings(stages, recs)
        if args.json:
            print(json.dumps(summary, ensure_ascii=False, indent=2))
        else:
            for r in summary["rows"]:
                print(f"{r['name']:18s} bound={r['bound_s']:.2f}s meas={r['measured_s']} ratio={r['ratio']} flags={r['flags']}")
        return 0
    info = resolve_active_guard(_load_profile_mod().load_profile())
    if args.bench:
        info["bench"] = {
            "matmul": probe_matmul_tflops(seconds=2.0),
            "disk": probe_disk_read(args.bench_dir, read_mb=args.read_mb),
        }
    if args.json:
        print(json.dumps(info, ensure_ascii=False, indent=2))
    else:
        print(format_guard_summary(info["resources"], info["guard"]))
        if info.get("storage"):
            print(f"Storage : {format_storage_summary(info['storage'])}")
            for al in info["storage"].get("alerts") or []:
                print(f"WARN    : {al}")
        if "bench" in info:
            mm, dk = info["bench"]["matmul"], info["bench"]["disk"]
            print(f"Bench   : matmul={mm.get('achieved_tflops')} TFLOP/s [{mm.get('source')}] | disk={dk.get('seq_read_mb_s', 'skipped')} MB/s")
    return 0
