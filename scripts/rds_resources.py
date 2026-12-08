"""Cross-device hardware auto-probing & CPU/GPU desktop-protection guardrails (`rds resources`).

Zero external dependencies: probes CPU count, system RAM, and local GPU VRAM on Windows/macOS/Linux
to compute safe default caps so local experiments never freeze desktop UI or spill into Windows WDDM
shared GPU memory.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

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
                    name, _, mib_s = lines[0].rpartition(",")
                    vram_gb = round(float(mib_s.strip()) / 1024.0, 2)
                    return {"vendor": "nvidia", "name": name.strip(), "vram_gb": vram_gb, "count": len(lines)}
        except Exception:
            pass
    if sys.platform == "darwin" and platform.machine().lower() in ("arm64", "aarch64"):
        tot, _ = _probe_ram_gb()
        return {"vendor": "apple", "name": "Apple Silicon Unified", "vram_gb": tot, "count": 1, "unified": True}
    return {"vendor": "none", "name": "none", "vram_gb": 0.0, "count": 0}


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


def resolve_active_guard(profile: dict[str, Any] | None = None) -> dict[str, Any]:
    """Merge live hardware auto-probe with optional profile `local_resource_guard` overrides."""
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
    return {"resources": res, "guard": guard}


def format_guard_summary(res: dict[str, Any], guard: dict[str, Any]) -> str:
    gpu_str = f"{guard['gpu_name']} ({guard['gpu_vram_gb']:.1f} GiB -> cap {guard['vram_fraction']:.2f}, reserve >= {guard['min_free_vram_gb']:.0f} GB)" if guard["gpu_vram_gb"] > 0 else "CPU-only"
    ram_str = f"{guard['ram_total_gb']:.1f} GiB (reserve >= {guard['min_free_ram_gb']:.1f} GB)" if guard["ram_total_gb"] > 0 else "unknown"
    return (
        f"CPU {guard['cpu_logical']} threads -> cap {guard['max_cpu_threads']} ({guard['process_priority']}) | "
        f"RAM {ram_str} | GPU {gpu_str}"
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Auto-probe device hardware and print CPU/GPU everyday-use guardrails.")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    info = resolve_active_guard()
    if args.json:
        print(json.dumps(info, ensure_ascii=False, indent=2))
    else:
        print(format_guard_summary(info["resources"], info["guard"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
