"""Generic GPU Hub (`gpuctl`) cluster adapter for RDS compute fleet, preflight & doctor.

100% portable and zero-hardcoded-portal: discovers `gpuctl` from `GPUHUB_BIN`, project-local
`.gpuhub/bin/gpuctl(.exe)`, local `profile.json` (`gpuhub.bin` / `gpuhub.url`), or `PATH`
(including inside a `GPUHUB_DEVBOX=1` container). Never stores private portal URLs in the repo.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import rds_profile  # noqa: E402

_CLASS_DEFAULTS: dict[str, tuple[str, float]] = {
    "a100": ("NVIDIA A100 80GB", 80.0),
    "a100-80g": ("NVIDIA A100 80GB", 80.0),
    "a100-40g": ("NVIDIA A100 40GB", 40.0),
    "a6000": ("NVIDIA RTX A6000", 48.0),
    "h100": ("NVIDIA H100 80GB", 80.0),
    "h200": ("NVIDIA H200 141GB", 141.0),
    "l40s": ("NVIDIA L40S", 48.0),
    "l4": ("NVIDIA L4", 24.0),
    "4090": ("NVIDIA GeForce RTX 4090", 24.0),
    "5090": ("NVIDIA GeForce RTX 5090", 32.0),
}


def resolve_gpuhub_config(profile: dict[str, Any] | None = None) -> dict[str, str]:
    """Return configured gpuhub portal URL and binary path from env + local profile.json."""
    prof = profile if isinstance(profile, dict) else (rds_profile.load_profile() or {})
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
            try:
                cands.append(Path(base).expanduser().resolve() / ".gpuhub" / "bin" / exe)
            except OSError:
                pass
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
            [bin_path, *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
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
                try:
                    parsed = json.loads(raw[s : e + 1])
                except ValueError:
                    pass
    return int(proc.returncode), parsed, raw


def _normalize_class_list(payload: Any) -> list[dict[str, Any]]:
    """Parse flexible `gpuctl gpus --json` responses across gpuhub versions."""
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
                for ck, cv in val.items():
                    if isinstance(cv, dict):
                        item = dict(cv)
                        item.setdefault("class", ck)
                        raw_items.append(item)
                break
    out: list[dict[str, Any]] = []
    for it in raw_items:
        try:
            cls_key = str(it.get("class") or it.get("name") or it.get("id") or "").strip().lower()
            if not cls_key:
                continue
            known_def = _CLASS_DEFAULTS.get(cls_key)
            def_name = known_def[0] if known_def else f"GPUHub {cls_key.upper()}"
            gpu_name = str(it.get("gpu_name") or it.get("model") or it.get("label") or def_name)
            explicit_vram = it.get("vram_gb") or it.get("memory_gb") or it.get("gpu_memory_gb")
            name_gb = re.search(r"(\d+(?:\.\d+)?)\s*gb\b", gpu_name, re.I)
            if explicit_vram is not None:
                vram = float(explicit_vram)
                vram_known = vram > 0
            elif name_gb is not None:
                vram = float(name_gb.group(1))
                vram_known = vram > 0
            elif known_def is not None:
                vram = float(known_def[1])
                vram_known = True
            else:
                vram = 0.0
                vram_known = False
            free_n = max(0, int(it.get("free") if it.get("free") is not None else it.get("free_gpus", 0)))
            busy_n = max(0, int(it.get("busy") if it.get("busy") is not None else it.get("busy_gpus", 0)))
            foreign_n = max(0, int(it.get("foreign") or 0))
            total_n = max(0, int(it.get("total") or it.get("total_gpus") or (free_n + busy_n + foreign_n)))
            queued_n = max(0, int(it.get("queued") or it.get("queued_jobs") or 0))
            max_per_job = max(1, int(it.get("max_gpus_per_job") or (total_n or free_n or 1)))
            unsched = bool(it.get("unschedulable") or str(it.get("status") or "").lower() in ("unschedulable", "no_new_jobs"))
            win_closed = bool(it.get("window_closed") or (it.get("window_open") is False) or str(it.get("window_state") or "").lower() == "closed")
            out.append({
                "class": cls_key,
                "gpu_name": gpu_name,
                "vram_gb": round(vram, 1),
                "vram_known": vram_known,
                "total": total_n,
                "free": free_n,
                "busy": busy_n,
                "foreign": foreign_n,
                "queued": queued_n,
                "max_gpus_per_job": max_per_job,
                "gpu_metrics": bool(it.get("gpu_metrics")),
                "unschedulable": unsched,
                "window_open": not win_closed,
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
    if not bin_path:
        return {
            "installed": False,
            "authenticated": False,
            "reachable": False,
            "bin": "",
            "portal_url": cfg["url"],
            "classes": [],
            "jobs": [],
            "error": "gpuctl not found (install via `rds resources gpuhub install --url <PORTAL_URL>`)",
        }

    rc_w, who, raw_w = _run_gpuctl_json(bin_path, ["whoami", "--json"], runner=runner)
    if rc_w == 3:
        login_url = cfg["url"] or "<PORTAL_URL>"
        return {
            "installed": True,
            "authenticated": False,
            "reachable": False,
            "bin": bin_path,
            "portal_url": cfg["url"],
            "classes": [],
            "jobs": [],
            "error": f"not_authenticated: run `{bin_path} login --url {login_url}`",
        }
    if rc_w != 0:
        return {
            "installed": True,
            "authenticated": False,
            "reachable": False,
            "bin": bin_path,
            "portal_url": cfg["url"],
            "classes": [],
            "jobs": [],
            "error": f"whoami failed (exit {rc_w}): {raw_w[:200]}",
        }

    if not isinstance(who, dict):
        return {
            "installed": True,
            "authenticated": False,
            "reachable": False,
            "bin": bin_path,
            "portal_url": cfg["url"],
            "classes": [],
            "jobs": [],
            "error": f"whoami returned invalid JSON payload: {raw_w[:160]}",
        }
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
            if isinstance(ls_raw, list):
                jobs = [x for x in ls_raw if isinstance(x, dict)]
            else:
                jobs = [x for x in (ls_raw.get("jobs") or ls_raw.get("items") or []) if isinstance(x, dict)]
        else:
            jobs_ok = False
            jobs_error = f"jobs query failed (exit {rc_l}): {raw_l[:160]}"

    return {
        "installed": True,
        "authenticated": True,
        "reachable": gpus_ok,
        "bin": bin_path,
        "portal_url": portal_url,
        "user": user,
        "storage_used_pct": st_info.get("used_pct"),
        "storage_over_quota": bool(st_info.get("over_quota")),
        "classes": classes,
        "cpu_slots": cpu_slots,
        "jobs": jobs,
        "jobs_ok": jobs_ok,
        "jobs_error": jobs_error,
        "error": "" if gpus_ok else (f"gpus query failed (exit {rc_g}): {raw_g[:180]}" if rc_g != 0 else f"gpus returned unparseable JSON: {raw_g[:160]}"),
    }


def probe_gpuhub_as_fleet_hosts(
    *,
    project_root: Path | None = None,
    profile: dict[str, Any] | None = None,
    runner=subprocess.run,
) -> list[dict[str, Any]]:
    """Convert authenticated `gpuhub` GPU classes into standard `rds_compute_fleet` host records."""
    import rds_compute_fleet as cf

    st = probe_gpuhub(project_root=project_root, profile=profile, runner=runner)
    if not st.get("installed"):
        return []
    if not st.get("authenticated") or not st.get("reachable"):
        return [{
            "name": "gpuhub",
            "transport": "gpuhub",
            "dedicated": True,
            "reachable": False,
            "error": st.get("error") or "gpuhub unavailable",
            "portal_url": st.get("portal_url", ""),
            "gpuctl_bin": st.get("bin", ""),
            "gpus": [],
        }]

    hosts: list[dict[str, Any]] = []
    for cls in st.get("classes") or []:
        cname = cls["class"]
        schedulable = bool(cls["window_open"] and not cls["unschedulable"])
        free_n = int(cls["free"]) if schedulable else 0
        slot_cap = min(free_n, int(cls["max_gpus_per_job"]))
        gpus = [
            {
                "index": idx,
                "name": cls["gpu_name"],
                "total_vram_gb": cls["vram_gb"],
                "used_vram_gb": 0.0,
                "free_vram_gb": cls["vram_gb"],
                "util_pct": 0.0,
                "active_apps": [],
                "perf": cf.estimate_gpu_perf(cls["gpu_name"]),
            }
            for idx in range(slot_cap)
        ]
        err = ""
        if not cls["window_open"]:
            err = "window_closed"
        elif cls["unschedulable"]:
            err = "node_cache_full / unschedulable"
        hosts.append({
            "name": f"gpuhub:{cname}",
            "transport": "gpuhub",
            "gpuhub_class": cname,
            "portal_url": st.get("portal_url", ""),
            "gpuctl_bin": st.get("bin", ""),
            "dedicated": True,
            "reachable": True,
            "window_open": cls["window_open"],
            "unschedulable": cls["unschedulable"],
            "free_slots": free_n,
            "total_slots": cls["total"],
            "static_total_gpus": min(int(cls["total"]), int(cls["max_gpus_per_job"])) if int(cls["total"]) > 0 else 0,
            "gpu_vram_gb": cls["vram_gb"],
            "vram_known": bool(cls.get("vram_known", cls["vram_gb"] > 0)),
            "storage_over_quota": bool(st.get("storage_over_quota")),
            "cpu_slots": st.get("cpu_slots"),
            "queued": cls["queued"],
            "max_gpus_per_job": cls["max_gpus_per_job"],
            "error": err,
            "cpu_logical": None,
            "ram_total_gb": None,
            "ram_avail_gb": None,
            "load_1m": 0.0,
            "gpus": gpus,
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
    tmp_p = bin_dir / fname
    final_p = bin_dir / f"gpuctl{ext}"
    try:
        req_bin = urllib.request.Request(f"{portal}/downloads/{fname}", headers={"User-Agent": "rds-gpuhub/1.0"})
        with urllib.request.urlopen(req_bin, timeout=60) as r:
            data = r.read()
        tmp_p.write_bytes(data)

        req_sum = urllib.request.Request(f"{portal}/downloads/SHA256SUMS", headers={"User-Agent": "rds-gpuhub/1.0"})
        with urllib.request.urlopen(req_sum, timeout=20) as r:
            sums_txt = r.read().decode("utf-8", errors="replace")
        want = ""
        for ln in sums_txt.splitlines():
            if ln.strip().endswith(f"  {fname}") or ln.strip().endswith(f" *{fname}"):
                want = ln.strip().split()[0].lower()
                break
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

    saved_prof = ""
    profile_error = ""
    if save_profile:
        prof_p = rds_profile.resolve_profile_path()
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
