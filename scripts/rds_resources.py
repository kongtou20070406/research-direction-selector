"""Cross-device hardware auto-probing & CPU/GPU desktop-protection guardrails (`rds resources`).

Zero external dependencies: probes CPU count, system RAM, and local GPU VRAM on Windows/macOS/Linux
to compute safe default caps so local experiments never freeze desktop UI or spill into Windows WDDM
shared GPU memory.
"""

from __future__ import annotations

import argparse
import contextlib
import ctypes
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Iterator

sys.dont_write_bytecode = True


def _probe_ram_gb() -> tuple[float, float]:
    """Return (total_ram_gb, available_ram_gb) using pure stdlib across Windows/Linux/macOS."""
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
    win_kw = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)} if os.name == "nt" else {}
    if smi:
        try:
            proc = subprocess.run(
                [smi, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=4, check=False, **win_kw,
            )
            if proc.returncode == 0:
                lines = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
                if lines:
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
        return {"vendor": "apple", "backend": "mps", "name": "Apple Silicon Unified", "vram_gb": tot, "count": 1, "unified": True, "mps_fleet_supported": False}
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
    """Compute CPU & GPU guardrails from probed device specs to keep everyday desktop usage smooth."""
    os_name = str(resources.get("os") or ("windows" if os.name == "nt" else "linux")).lower()
    is_win = os_name == "windows"
    cpu = max(1, int(resources.get("cpu_logical") or 4))
    frac_threads = max(1, int(cpu * max(0.10, min(1.0, float(max_cpu_fraction)))))
    if cpu > min_free_cores:
        max_cpu_threads = max(1, min(frac_threads, cpu - int(min_free_cores)))
    else:
        max_cpu_threads = max(1, cpu // 2)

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
        "os": os_name,
        "cpu_logical": cpu,
        "max_cpu_threads": max_cpu_threads,
        "process_priority": "below_normal",
        "ram_total_gb": ram_tot,
        "min_free_ram_gb": reserve_ram,
        "max_ram_gb": max_ram_gb,
        "gpu_name": str(gpu.get("name") or "none"),
        "gpu_vram_gb": vram_gb,
        "vram_fraction": vram_fraction,
        "min_free_vram_gb": eff_min_free_vram,
        "wddm_protection": is_win and vram_gb > 0,
        "env_overrides": env_overrides,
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
    cpu_offload_min_sec = max(0, int(cfg.get("cpu_offload_min_sec", 120)))
    guard["cpu_offload"] = cpu_offload
    guard["cpu_offload_min_sec"] = cpu_offload_min_sec
    if cpu_offload == "colab_cpu_highmem":
        guard["cpu_offload_hint"] = "rds colab submit --gpus CPU_HIGHMEM,CPU --script <script.py> --out-dir <out_dir>"
    elif cpu_offload == "colab_cpu":
        guard["cpu_offload_hint"] = "rds colab submit --gpus CPU --script <script.py> --out-dir <out_dir>"
    elif cpu_offload == "gpuhub":
        guard["cpu_offload_hint"] = "gpuctl run --gpus 0 --json -- <CMD>"
    else:
        guard["cpu_offload_hint"] = ""
    out: dict[str, Any] = {"resources": res, "guard": guard}
    if include_storage:
        try:
            here = str(Path(__file__).resolve().parent)
            if here not in sys.path:
                sys.path.insert(0, here)
            import rds_storage  # noqa: PLC0415

            st = rds_storage.resolve_storage_guard(profile)
            out["storage"] = st
            guard["env_overrides"].update(st.get("env_overrides") or {})
        except Exception:
            out["storage"] = {}
    return out


def format_guard_summary(res: dict[str, Any], guard: dict[str, Any]) -> str:
    gpu_str = f"{guard['gpu_name']} ({guard['gpu_vram_gb']:.1f} GiB -> cap {guard['vram_fraction']:.2f}, reserve >= {guard['min_free_vram_gb']:.0f} GB)" if guard["gpu_vram_gb"] > 0 else "CPU-only"
    ram_str = f"{guard['ram_total_gb']:.1f} GiB (reserve >= {guard['min_free_ram_gb']:.1f} GB)" if guard["ram_total_gb"] > 0 else "unknown"
    off = str(guard.get("cpu_offload") or "local")
    off_str = f" | Heavy CPU (>{guard.get('cpu_offload_min_sec', 120)}s) -> {off}" if off != "local" else ""
    return (
        f"CPU {guard['cpu_logical']} threads -> cap {guard['max_cpu_threads']} ({guard['process_priority']}) | "
        f"RAM {ram_str} | GPU {gpu_str}{off_str}"
    )


def _rss_peak_bytes() -> int:
    """Return current process peak RSS in bytes (best-effort across Windows/macOS/Linux)."""
    if os.name == "nt":
        try:
            class _PMC(ctypes.Structure):
                _fields_ = [
                    ("cb", ctypes.c_ulong),
                    ("PageFaultCount", ctypes.c_ulong),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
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
    """Measure sequential disk read throughput (MB/s) on the directory holding data, tagged with source."""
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
        try:
            os.unlink(name)
        except OSError:
            pass
    return res


def probe_matmul_tflops(seconds: float = 2.0) -> dict[str, Any]:
    """Measure achieved dense matmul TFLOP/s (FMA=2 FLOPs) on active device, tagged `measured`."""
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
        dev, dtype, n = "cuda", torch.bfloat16, 4096
        sync = torch.cuda.synchronize
    elif getattr(torch.backends, "mps", None) and torch.backends.mps.is_available():
        dev, dtype, n = "mps", torch.float16, 2048
        sync = torch.mps.synchronize
    else:
        dev, dtype, n = "cpu", torch.float32, 1024
        sync = lambda: None  # noqa: E731
    a = torch.randn(n, n, device=dev, dtype=dtype)
    b = torch.randn(n, n, device=dev, dtype=dtype)
    for _ in range(2):
        _ = a @ b
    sync()
    iters, t0 = 0, time.perf_counter()
    step_batch = 5 if dev != "cpu" else 1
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
    """Compare measured stage slices against theoretical lower bounds (advisory; never an Exit-1 gate)."""
    rows: list[dict[str, Any]] = []
    for st in stages:
        name = str(st["name"])
        work = float(st["work"])
        peak = float(st["peak"])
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
        "advisory": True,
        "rows": rows,
        "bound_serial_s": round(sum(bounds), 6),
        "bound_overlap_s": round(max(bounds, default=0.0), 6),
        "measured_serial_s": round(sum(meas), 6) if meas else None,
        "measured_overlap_s": round(max(meas), 6) if meas else None,
    }


def _main_fleet_subcommand(argv: list[str]) -> int:
    import rds_compute_fleet as cf

    cmd, rest = argv[0], argv[1:]
    if cmd == "fleet":
        ap = argparse.ArgumentParser(prog="rds resources fleet", description="Probe local + configured/explicit SSH compute fleet capacity & TFLOP/s.")
        ap.add_argument("--host", action="append", default=[], help="Extra SSH host alias or user@host (repeatable)")
        ap.add_argument("--no-local", action="store_true")
        ap.add_argument("--json", action="store_true")
        a = ap.parse_args(rest)
        fleet = cf.probe_fleet(extra_hosts=a.host, include_local=not a.no_local)
        leases = cf.load_leases()
        if a.json:
            print(json.dumps({"fleet": fleet, "leases": leases}, ensure_ascii=False, indent=2))
            return 0
        for h in fleet:
            st = "OK" if h.get("reachable") else f"UNREACHABLE ({h.get('error')})"
            print(f"[{h['name']}] {st} | CPU={h.get('cpu_logical')} RAM={h.get('ram_avail_gb')}/{h.get('ram_total_gb')}GB")
            for g in (h.get("gpus") or []):
                p = g.get("perf") or {}
                print(f"  gpu{g['index']}: {g['name']} | free={g['free_vram_gb']}/{g['total_vram_gb']}GB util={g['util_pct']}% apps={len(g.get('active_apps') or [])} ~{p.get('fp16_tflops')}T FP16")
        if leases:
            print(f"Active leases ({len(leases)}):")
            for l in leases:
                print(f"  {l['lease_id']} {l['host']}:gpu{l['gpu_index']} owner={l['owner']} task={l['task']} exp={l['expires_at']}")
        return 0
    if cmd == "preflight":
        ap = argparse.ArgumentParser(prog="rds resources preflight", description="Pre-launch conflict-free GPU/CPU/RAM compute slot check & reservation.")
        ap.add_argument("--min-vram-gb", type=float, default=0.0)
        ap.add_argument("--min-ram-gb", type=float, default=0.0)
        ap.add_argument("--min-cpu", type=int, default=0, help="Required logical CPU cores (additive concurrency accounting)")
        ap.add_argument("--gpus", type=int, default=1)
        ap.add_argument("--host", default="auto", help="'auto', 'local', configured host name, or SSH user@host")
        ap.add_argument("--task", default="")
        ap.add_argument("--owner", default="")
        ap.add_argument("--ttl-min", type=int, default=180)
        ap.add_argument("--reserve", action="store_true")
        ap.add_argument("--wait", action="store_true", help="Join thundering-herd-proof FIFO wait queue until a clean slot frees up")
        ap.add_argument("--wait-timeout-min", type=float, default=60.0)
        ap.add_argument("--poll-sec", type=float, default=10.0)
        ap.add_argument("--settle-sec", type=float, default=3.0)
        ap.add_argument("--allow-shared", action="store_true")
        ap.add_argument("--repo", type=Path, default=None)
        ap.add_argument("--json", action="store_true")
        a = ap.parse_args(rest)
        if a.wait:
            res = cf.wait_for_compute(
                min_vram_gb=a.min_vram_gb, min_ram_gb=a.min_ram_gb, min_cpu=a.min_cpu, gpus_needed=a.gpus,
                host=a.host, task=a.task, owner=a.owner, ttl_min=a.ttl_min,
                wait_timeout_min=a.wait_timeout_min, poll_sec=a.poll_sec, settle_sec=a.settle_sec,
                allow_shared=a.allow_shared, repo_root=a.repo,
            )
        else:
            res = cf.preflight_compute(
                min_vram_gb=a.min_vram_gb, min_ram_gb=a.min_ram_gb, min_cpu=a.min_cpu, gpus_needed=a.gpus,
                host=a.host, task=a.task, owner=a.owner, ttl_min=a.ttl_min,
                reserve=a.reserve, allow_shared=a.allow_shared, repo_root=a.repo,
            )
        if a.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            tag = "PASS" if res["ok"] else "BLOCKED"
            print(f"COMPUTE PREFLIGHT [{tag}] {res['reason']}")
            for s in res.get("selected") or []:
                print(f"  + {s['host']}:gpu{s['gpu_index']} ({s['name']}) usable={s['usable_vram_gb']}GB ~{s['fp16_tflops']}T FP16")
            if isinstance(res.get("gpuhub"), dict):
                print(f"  > dispatch: {res['gpuhub'].get('dispatch_hint')}")
            if isinstance(res.get("cpu_offload"), dict):
                co = res["cpu_offload"]
                print(f"  > cpu_offload (>{co.get('min_duration_sec', 120)}s): {co.get('dispatch_hint')} ({co.get('local_only_hint')})")
            for c in (res.get("conflicts") or res.get("conflicts_avoided") or [])[:6]:
                print(f"  ! {c}")
        return 0 if res["ok"] else 1
    if cmd == "gpuhub":
        import rds_gpuhub

        sub = rest[0] if (rest and not rest[0].startswith("-")) else "status"
        srest = rest[1:] if (rest and not rest[0].startswith("-")) else rest
        if sub == "install":
            ap = argparse.ArgumentParser(prog="rds resources gpuhub install", description="Download & verify signed gpuctl binary and save portal config to local profile.")
            ap.add_argument("--url", required=True, help="GPU Hub portal URL")
            ap.add_argument("--project", type=Path, default=None, help="Target project directory (default cwd)")
            ap.add_argument("--no-profile", action="store_true")
            ap.add_argument("--json", action="store_true")
            a = ap.parse_args(srest)
            out = rds_gpuhub.install_gpuctl(a.url, project_root=a.project, save_profile=not a.no_profile)
            print(json.dumps(out, ensure_ascii=False, indent=2) if a.json else f"GPUHUB INSTALLED: {out['bin']} (portal={out['portal_url']})")
            return 0
        if sub == "exec":
            gbin = rds_gpuhub.find_gpuctl()
            if not gbin:
                print("ERROR: gpuctl not found; run `rds resources gpuhub install --url <PORTAL_URL>`", file=sys.stderr)
                return 2
            pass_args = srest[1:] if (srest and srest[0] == "--") else srest
            return subprocess.run([gbin, *pass_args], check=False).returncode
        ap = argparse.ArgumentParser(prog="rds resources gpuhub", description="Inspect GPU Hub (`gpuctl`) authentication, per-class free GPUs, windows, and jobs.")
        ap.add_argument("--jobs", action="store_true", help="Also list active/recent jobs via `gpuctl ls --json`")
        ap.add_argument("--project", type=Path, default=None)
        ap.add_argument("--json", action="store_true")
        a = ap.parse_args(srest)
        st = rds_gpuhub.probe_gpuhub(project_root=a.project, include_jobs=(a.jobs or sub == "jobs"))
        if a.json:
            print(json.dumps(st, ensure_ascii=False, indent=2))
        else:
            tag = "OK" if (st["authenticated"] and st["reachable"]) else ("AUTH_NEEDED" if st["installed"] else "NOT_INSTALLED")
            print(f"GPUHUB [{tag}] portal={st.get('portal_url') or 'unset'} bin={st.get('bin') or 'none'}")
            if st.get("error"):
                print(f"  ! {st['error']}")
            for c in st.get("classes") or []:
                win = "open" if c["window_open"] else "window_closed"
                print(f"  {c['class']}: {c['gpu_name']} ({c['vram_gb']}GB) free={c['free']}/{c['total']} queued={c['queued']} max/job={c['max_gpus_per_job']} [{win}]")
            if st.get("jobs"):
                print(f"  jobs ({len(st['jobs'])}): " + ", ".join(f"#{j.get('id')}:{j.get('state')}" for j in st["jobs"][:8]))
        return 0 if (st["authenticated"] and st["reachable"]) else (3 if st["installed"] and not st["authenticated"] else 1)
    if cmd == "release":
        ap = argparse.ArgumentParser(prog="rds resources release", description="Release a compute reservation lease by lease_id or owner.")
        ap.add_argument("key")
        ap.add_argument("--json", action="store_true")
        a = ap.parse_args(rest)
        res = cf.release_slot(a.key)
        print(json.dumps(res, ensure_ascii=False) if a.json else f"RELEASED {res['released']} lease(s) for {a.key}")
        return 0
    if cmd == "queue":
        ap = argparse.ArgumentParser(prog="rds resources queue", description="Inspect or cancel FIFO compute wait-queue tickets.")
        ap.add_argument("--cancel", default="", help="Cancel a queued ticket by ticket_id or owner")
        ap.add_argument("--json", action="store_true")
        a = ap.parse_args(rest)
        if a.cancel:
            res = cf.cancel_ticket(a.cancel)
            print(json.dumps(res, ensure_ascii=False) if a.json else f"CANCELLED {res['cancelled']} ticket(s) for {a.cancel}")
            return 0
        q = cf.load_queue()
        if a.json:
            print(json.dumps({"queue": q}, ensure_ascii=False, indent=2))
        else:
            print(f"COMPUTE QUEUE ({len(q)} waiting)")
            for i, t in enumerate(q, 1):
                print(f"  #{i} {t['ticket_id']} owner={t['owner']} host={t['host']} gpus={t['gpus']} vram>={t['min_vram_gb']}GB task={t['task']}")
        return 0
    ap = argparse.ArgumentParser(prog="rds resources leases", description="List active compute leases.")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(rest)
    leases = cf.load_leases()
    print(json.dumps({"leases": leases}, ensure_ascii=False, indent=2) if a.json else f"ACTIVE LEASES: {len(leases)}")
    return 0


def _desktop_pause_path() -> Path:
    return Path.home() / ".rds" / "local_gpu_pause.json"


def set_local_gpu_pause(paused: bool, *, reason: str = "") -> dict[str, Any]:
    """Toggle desktop-safe local CUDA drain/pause (`rds resources pause|resume`) so daily use/gaming never stutters."""
    p = _desktop_pause_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    if not paused:
        if p.is_file():
            p.unlink(missing_ok=True)
        return {"ok": True, "paused": False, "reason": "", "action": "local_cuda_resumed"}
    rec = {"paused": True, "reason": (reason or "desktop_priority").strip(), "paused_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    p.write_text(json.dumps(rec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"ok": True, **rec, "action": "graceful_drain_and_hold_local_cuda"}


def get_local_gpu_pause() -> dict[str, Any]:
    p = _desktop_pause_path()
    if not p.is_file():
        return {"paused": False, "reason": ""}
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
        return {"paused": bool(data.get("paused")), "reason": str(data.get("reason") or ""), "paused_at": str(data.get("paused_at") or "")}
    except (OSError, ValueError):
        return {"paused": False, "reason": ""}


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if raw and raw[0] in ("pause", "resume", "drain-status"):
        ap = argparse.ArgumentParser(prog=f"rds resources {raw[0]}", description="Desktop-safe local GPU pause/drain toggle.")
        ap.add_argument("--reason", default="desktop_or_gaming")
        ap.add_argument("--json", action="store_true")
        a = ap.parse_args(raw[1:])
        st = get_local_gpu_pause() if raw[0] == "drain-status" else set_local_gpu_pause(raw[0] == "pause", reason=a.reason)
        print(json.dumps(st, ensure_ascii=False) if a.json else f"LOCAL GPU PAUSE: paused={st['paused']} reason={st.get('reason') or 'none'}")
        return 0
    if raw and raw[0] in ("fleet", "preflight", "release", "leases", "queue", "gpuhub"):
        return _main_fleet_subcommand(raw)
    ap = argparse.ArgumentParser(description="Auto-probe device hardware, multi-host SSH fleet preflight (`fleet|preflight|release|leases`), optional throughput bench, and stage timing summary.")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--bench", action="store_true", help="Run a short (~2-3s) matmul TFLOP/s & disk read benchmark")
    ap.add_argument("--bench-dir", type=Path, default=Path("."), help="Directory for optional sequential disk read probe")
    ap.add_argument("--read-mb", type=int, default=64, help="Temp file size in MB for --bench disk read (0 = skip disk)")
    ap.add_argument("--summarize-stages", type=Path, default=None, help="JSON file listing stage bounds (`stages` array)")
    ap.add_argument("--timing", type=Path, default=Path("timing.jsonl"), help="timing.jsonl written by stage_timer()")
    args = ap.parse_args(argv)

    if args.summarize_stages is not None:
        raw_st = json.loads(args.summarize_stages.read_text(encoding="utf-8-sig"))
        stages = raw_st["stages"] if isinstance(raw_st, dict) else list(raw_st)
        recs = [json.loads(ln) for ln in args.timing.read_text(encoding="utf-8-sig").splitlines() if ln.strip()] if args.timing.is_file() else []
        summary = summarize_stage_timings(stages, recs)
        if args.json:
            print(json.dumps(summary, ensure_ascii=False, indent=2))
        else:
            for r in summary["rows"]:
                print(f"{r['name']:18s} bound={r['bound_s']:.2f}s meas={r['measured_s']} ratio={r['ratio']} flags={r['flags']}")
        return 0

    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    import rds_profile  # noqa: PLC0415

    info = resolve_active_guard(rds_profile.load_profile())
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
            import rds_storage  # noqa: PLC0415

            print(f"Storage : {rds_storage.format_storage_summary(info['storage'])}")
            for al in info["storage"].get("alerts") or []:
                print(f"WARN    : {al}")
        if "bench" in info:
            mm = info["bench"]["matmul"]
            dk = info["bench"]["disk"]
            print(f"Bench   : matmul={mm.get('achieved_tflops')} TFLOP/s [{mm.get('source')}] | disk={dk.get('seq_read_mb_s', 'skipped')} MB/s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
