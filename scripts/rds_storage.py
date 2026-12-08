"""Cross-device storage media auto-probing & tiered hot-SSD / cold-HDD guardrails (`rds storage`).

Prevents agent scratch folders on the OS drive (e.g. `~/.gemini/.../brain/*/scratch`) from filling up
with checkpoints, `.npz` feature caches, or large tarballs:
- Probes physical media (`SSD` / `HDD` / bus) and free space across Windows, Linux, and macOS.
- Automatically recommends a non-system SSD for hot training weights and an HDD / high-capacity drive
  for cold archives, while capping system-drive scratch bloat.
- Strictly skips symlinks and Windows NTFS directory junctions (`FILE_ATTRIBUTE_REPARSE_POINT`) so
  migrated junctioned folders count as 0 bytes on the system drive.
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

_FILE_ATTRIBUTE_REPARSE_POINT = 0x0400
_HEAVY_EXTS = frozenset({".pt", ".pth", ".ckpt", ".safetensors", ".npz", ".npy", ".tar", ".gz", ".bin", ".zip", ".h5"})


def is_reparse_or_link(path: Path) -> bool:
    """True for POSIX symlinks AND Windows NTFS directory junctions / reparse points."""
    if os.name == "nt":
        try:
            attrs = ctypes.windll.kernel32.GetFileAttributesW(str(path))
            if attrs != -1 and bool(attrs & _FILE_ATTRIBUTE_REPARSE_POINT):
                return True
        except Exception:
            pass
    try:
        return path.is_symlink()
    except OSError:
        return False


def _probe_windows_volumes() -> list[dict[str, Any]]:
    sys_drv = os.environ.get("SystemDrive", "C:").rstrip("\\/").upper()
    win_kw = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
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
                try:
                    u = shutil.disk_usage(root)
                    vols.append({
                        "mount": root,
                        "media": "Unknown",
                        "bus": "Unknown",
                        "total_gb": round(u.total / (1024.0 ** 3), 1),
                        "free_gb": round(u.free / (1024.0 ** 3), 1),
                        "is_system": root.startswith(sys_drv),
                    })
                except OSError:
                    continue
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
            try:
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
            except OSError:
                continue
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
        vols.append({"mount": "/", "media": "Unknown", "bus": "Unknown", "total_gb": round(u.total / (1024.0 ** 3), 1), "free_gb": round(u.free / (1024.0 ** 3), 1), "is_system": True})
    return vols


def probe_storage_volumes() -> list[dict[str, Any]]:
    """Auto-detect mounted storage volumes, media type (`SSD`/`HDD`), and free capacity."""
    if os.name == "nt":
        return _probe_windows_volumes()
    return _probe_posix_volumes()


def scan_agent_scratch(
    *,
    brain_root: Path | None = None,
    heavy_mb: float = 50.0,
) -> dict[str, Any]:
    """Measure real (non-junction) bytes in agent scratch directories on the OS drive."""
    root = brain_root if brain_root is not None else (Path.home() / ".gemini" / "antigravity" / "brain")
    if not root.is_dir():
        return {"root": str(root), "total_gb": 0.0, "heavy_files": 0, "top_dirs": []}
    total_bytes = 0
    heavy_files = 0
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

    # Hot weights: prefer non-system SSD with largest free space, then any SSD, then largest non-system
    hot_cands = [v for v in non_sys if v.get("media") == "SSD"] or [v for v in volumes if v.get("media") == "SSD"] or non_sys or volumes
    hot_vol = max(hot_cands, key=lambda v: float(v.get("free_gb") or 0.0)) if hot_cands else None

    # Cold archive: prefer HDD with largest free space, then largest non-system different from hot, then largest volume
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
        alerts.append(f"系统盘 {sys_vol['mount']} 剩余 {sys_vol['free_gb']:.1f} GB (< {sys_min_free:.0f} GB 红线)")
    if hot_vol and not hot_vol.get("is_system") and float(hot_vol.get("free_gb") or 0.0) < 30.0:
        alerts.append(f"热权重固态盘 {hot_vol['mount']} 剩余 {hot_vol['free_gb']:.1f} GB (< 30 GB)")
    if scratch_scan:
        sc_gb = float(scratch_scan.get("total_gb") or 0.0)
        if sc_gb > scratch_max_gb:
            alerts.append(f"系统盘 Agent scratch 占用 {sc_gb:.1f} GB (> {scratch_max_gb:.0f} GB 上限，禁止存放权重/大缓存)")
        elif int(scratch_scan.get("heavy_files") or 0) > 0:
            alerts.append(f"系统盘 scratch 发现 {scratch_scan['heavy_files']} 个 >=50MB 权重/缓存文件，应迁至热固态或冷归档")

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


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Auto-probe SSD/HDD storage tiers and check system-drive scratch bloat.")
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


if __name__ == "__main__":
    raise SystemExit(main())
