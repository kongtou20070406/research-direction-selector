"""Local + Remote SSH compute performance awareness & pre-launch conflict-prevention ledger (0-token, stdlib-only).

Prevents concurrent agents or experiments from colliding on local or remote SSH GPUs:
1. Probes live per-GPU free VRAM, utilization, active compute PIDs, CPU cores/load, RAM, and
   peak/measured TFLOP/s across the local machine and any configured SSH `compute_hosts`
   (or explicit `--host <ssh_alias>`).
2. Maintains an atomic TTL + PID-pruned reservation ledger (`~/.cache/rds/compute_leases.json`)
   and cross-checks repo `.rds/sessions.json` GPU claims.
3. `preflight_compute()` ranks clean, conflict-free `(host, gpu_index)` slots before launch and
   exits non-zero with exact conflict reasons if no safe slot is available.
"""

from __future__ import annotations

import concurrent.futures
import contextlib
import os
import shutil
import sqlite3
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import rds_compute_leases as _cl  # noqa: E402
import rds_fs_util  # noqa: E402
import rds_profile  # noqa: E402
import rds_resources  # noqa: E402
import sessions  # noqa: E402

CorruptLeaseStoreError = _cl.CorruptLeaseStoreError
_default_lease_path = _cl._default_lease_path
_default_queue_path = _cl._default_queue_path
_compute_lock = _cl._compute_lock
_pid_alive = _cl._pid_alive
_load_raw_leases = _cl._load_raw_leases
_save_raw_leases = _cl._save_raw_leases
host_reserved_compute = _cl.host_reserved_compute
load_leases = _cl.load_leases
bind_lease_pid = _cl.bind_lease_pid
reserve_slot = _cl.reserve_slot
release_slot = _cl.release_slot
load_queue = _cl.load_queue
cancel_ticket = _cl.cancel_ticket

# Architecture peak reference specs (BF16/FP16 dense TFLOP/s, FP32 TFLOP/s, HBM GB/s) — overridden by measured bench when present.
_GPU_ARCH_SPECS: tuple[tuple[str, float, float, float], ...] = (
    ("b200", 2250.0, 80.0, 8000.0),
    ("h200", 989.0, 67.0, 4800.0),
    ("h100", 989.0, 67.0, 3350.0),
    ("a100", 312.0, 19.5, 2039.0),
    ("l40s", 362.0, 91.6, 864.0),
    ("l40", 181.0, 90.5, 864.0),
    ("5090", 419.0, 104.8, 1792.0),
    ("4090", 165.0, 82.6, 1008.0),
    ("4080", 97.5, 48.7, 717.0),
    ("3090", 71.0, 35.6, 936.0),
    ("a6000", 155.0, 38.7, 768.0),
    ("l4", 121.0, 30.3, 300.0),
    ("t4", 65.0, 8.1, 300.0),
    ("v100", 125.0, 15.7, 900.0),
    ("mi300x", 1307.0, 163.0, 5300.0),
)

_SSH_PROBE_SH = (
    "echo CPU=$(nproc 2>/dev/null || getconf _NPROCESSORS_ONLN 2>/dev/null || echo 0);"
    "awk '{print \"LOAD=\"$1}' /proc/loadavg 2>/dev/null || true;"
    "free -m 2>/dev/null | awk '/^Mem:/{print \"RAM=\"$2\",\"$7}' || true;"
    "if command -v nvidia-smi >/dev/null 2>&1; then "
    "nvidia-smi --query-gpu=index,uuid,name,memory.total,memory.used,memory.free,utilization.gpu --format=csv,noheader,nounits 2>/dev/null | sed 's/^/GPU=/';"
    "nvidia-smi --query-compute-apps=gpu_uuid,pid,used_memory --format=csv,noheader,nounits 2>/dev/null | sed 's/^/APP=/';"
    "fi"
)


def estimate_gpu_perf(name: str) -> dict[str, Any]:
    low = (name or "").lower()
    for pat, fp16, fp32, bw in _GPU_ARCH_SPECS:
        if pat in low:
            return {"fp16_tflops": fp16, "fp32_tflops": fp32, "hbm_gb_s": bw, "source": "arch_spec"}
    return {"fp16_tflops": 30.0, "fp32_tflops": 10.0, "hbm_gb_s": 250.0, "source": "unknown_gpu_fallback"}


def _host_matches(h: dict[str, Any], want_host: str) -> bool:
    wh = (want_host or "auto").strip()
    if wh in ("auto", ""):
        return True
    hname = str(h.get("name") or "unknown")
    if hname == wh or str(h.get("ssh") or "") == wh:
        return True
    return wh == "gpuhub" and h.get("transport") == "gpuhub"


def _colab_hub_local_running(colab_hub_home: Path | None = None, *, profile: dict[str, Any] | None = None) -> list[str]:
    """Read-only check for active LOCAL jobs in Colab Hub SQLite DB using unified hub-dir resolution."""
    has_cfg = bool(
        os.environ.get("COLAB_HUB_DIR")
        or os.environ.get("COLAB_HUB_HOME")
        or (isinstance(profile, dict) and profile.get("colab_hub_dir"))
    )
    if colab_hub_home is not None:
        base = rds_profile.resolve_colab_hub_dir(colab_hub_home, profile=profile)
    elif has_cfg:
        base = rds_profile.resolve_colab_hub_dir(profile=profile)
    else:
        base = Path.home() / ".colab-hub"
    db_path = base / "hub.db"
    if not db_path.is_file():
        return []
    try:
        with contextlib.closing(sqlite3.connect(str(db_path), timeout=2.0)) as conn:
            rows = conn.execute(
                "SELECT id, name FROM jobs WHERE allocated_gpu='LOCAL' AND status IN ('running', 'starting')"
            ).fetchall()
            return [f"{r[1]} ({r[0]})" for r in rows]
    except sqlite3.Error:
        return []


def check_hardware_feasibility(
    fleet: list[dict[str, Any]],
    *,
    min_vram_gb: float = 0.0,
    min_ram_gb: float = 0.0,
    min_cpu: int = 0,
    gpus_needed: int = 1,
    host: str = "auto",
) -> tuple[bool, str]:
    """Fail-fast check: can ANY matching reachable host fit this job even when idle? Prevents impossible queue deadlocks."""
    want_host = (host or "auto").strip()
    reasons: list[str] = []
    for h in fleet:
        hname = str(h.get("name") or "unknown")
        if not _host_matches(h, want_host):
            continue
        if not h.get("reachable"):
            reasons.append(f"{hname}: unreachable")
            continue
        if h.get("transport") == "gpuhub" and h.get("storage_over_quota"):
            reasons.append(f"{hname}: storage_over_quota")
            continue
        ram_tot = h.get("ram_total_gb")
        if min_ram_gb > 0:
            if ram_tot is None:
                reasons.append(f"{hname}: total RAM unknown (< required {min_ram_gb} GB)")
                continue
            if float(ram_tot) < min_ram_gb:
                reasons.append(f"{hname}: total RAM {ram_tot} GB < {min_ram_gb} GB")
                continue
        if min_cpu > 0 and h.get("transport") != "gpuhub":
            cpu_tot = int(h.get("cpu_logical") or 0)
            cpu_cap = max(1, int(cpu_tot * 0.85)) if cpu_tot > 2 else cpu_tot
            if cpu_cap < min_cpu:
                reasons.append(f"{hname}: usable CPU budget {cpu_cap} cores < {min_cpu}")
                continue
        if gpus_needed <= 0:
            if h.get("transport") == "gpuhub":
                cs = h.get("cpu_slots")
                c_tot = (cs.get("total") if isinstance(cs, dict) else cs) if cs is not None else 0
                if not c_tot or int(c_tot) <= 0:
                    reasons.append(f"{hname}: no CPU-only slots reported")
                    continue
            return True, ""
        if h.get("transport") == "gpuhub":
            if min_vram_gb > 0 and h.get("vram_known") is False:
                reasons.append(f"{hname}: VRAM unknown for class")
                continue
            if h.get("static_total_gpus") is not None:
                tot_cap = int(h["static_total_gpus"])
            else:
                tot_cap = min(int(h.get("total_slots") or 0), int(h.get("max_gpus_per_job") or 1))
            gvram = float(h.get("gpu_vram_gb") or (h["gpus"][0].get("total_vram_gb", 0.0) if h.get("gpus") else 0.0))
            if tot_cap == 0 and h.get("gpus"):
                tot_cap = len(h["gpus"])
            usable_cap = round(min(max(0.0, gvram - 1.0), gvram * 0.95), 2) if gvram > 0 else 0.0
            if tot_cap >= gpus_needed and usable_cap >= min_vram_gb:
                return True, ""
            reasons.append(f"{hname}: static capacity {tot_cap}/{gpus_needed} GPUs @ usable {usable_cap} GB < {min_vram_gb} GB")
            continue
        guard = h.get("guard") or {}
        is_local = (hname == "local" and not h.get("dedicated"))
        min_free_res = float(guard.get("min_free_vram_gb", 6.0)) if is_local else 1.0
        vram_frac = float(guard.get("vram_fraction", 0.50)) if is_local else 0.95
        fit_gpus = 0
        max_cap = 0.0
        for g in (h.get("gpus") or []):
            tot = float(g.get("total_vram_gb") or 0.0)
            cap = round(min(max(0.0, tot - min_free_res), tot * vram_frac), 2)
            max_cap = max(max_cap, cap)
            if cap >= min_vram_gb:
                fit_gpus += 1
        if fit_gpus >= gpus_needed:
            return True, ""
        reasons.append(f"{hname}: max usable VRAM/GPU is {max_cap} GB ({fit_gpus}/{gpus_needed} GPUs fit {min_vram_gb} GB)")
    return False, "; ".join(reasons) or "no matching reachable host in fleet"


def _parse_gpu_and_app_lines(lines: list[str]) -> tuple[list[dict[str, Any]], int, float | None, float | None, float | None]:
    cpu_cores = 0
    load_1m: float | None = None
    ram_total_gb: float | None = None
    ram_avail_gb: float | None = None
    raw_gpus: list[dict[str, Any]] = []
    apps_by_uuid: dict[str, list[dict[str, Any]]] = {}

    for ln in lines:
        s = ln.strip()
        if s.startswith("CPU="):
            try:
                cpu_cores = int(s.split("=", 1)[1].strip())
            except ValueError:
                pass
        elif s.startswith("LOAD="):
            try:
                load_1m = round(float(s.split("=", 1)[1].strip()), 2)
            except ValueError:
                pass
        elif s.startswith("RAM="):
            parts = s.split("=", 1)[1].split(",")
            if len(parts) >= 2:
                try:
                    ram_total_gb = round(float(parts[0]) / 1024.0, 2)
                    ram_avail_gb = round(float(parts[1]) / 1024.0, 2)
                except ValueError:
                    pass
        elif s.startswith("GPU="):
            parts = [p.strip() for p in s.split("=", 1)[1].split(",")]
            if len(parts) >= 7:
                try:
                    idx = int(parts[0])
                    uuid_s, name = parts[1], parts[2]
                    tot = round(float(parts[3]) / 1024.0, 2)
                    used = round(float(parts[4]) / 1024.0, 2)
                    free = round(float(parts[5]) / 1024.0, 2)
                    util = round(float(parts[6]), 1) if parts[6].replace(".", "", 1).isdigit() else None
                    raw_gpus.append({
                        "index": idx,
                        "uuid": uuid_s,
                        "name": name,
                        "total_vram_gb": tot,
                        "used_vram_gb": used,
                        "free_vram_gb": free,
                        "util_pct": util,
                        "perf": estimate_gpu_perf(name),
                        "active_apps": [],
                    })
                except ValueError:
                    continue
        elif s.startswith("APP="):
            parts = [p.strip() for p in s.split("=", 1)[1].split(",")]
            if len(parts) >= 3:
                try:
                    pid_val = int(parts[1])
                except ValueError:
                    continue
                try:
                    mem_gb: float | None = round(float(parts[2]) / 1024.0, 2)
                except ValueError:
                    mem_gb = None
                apps_by_uuid.setdefault(parts[0], []).append({"pid": pid_val, "used_vram_gb": mem_gb})

    for g in raw_gpus:
        g["active_apps"] = apps_by_uuid.get(g.get("uuid", ""), [])
        g.pop("uuid", None)
    return raw_gpus, cpu_cores, load_1m, ram_total_gb, ram_avail_gb


def probe_local_host(*, profile: dict[str, Any] | None = None, runner=subprocess.run) -> dict[str, Any]:
    """Probe local CPU/RAM and live per-GPU VRAM, utilization, and active compute processes."""
    prof = profile if isinstance(profile, dict) else rds_profile.load_profile()
    info = rds_resources.resolve_active_guard(prof, include_storage=False)
    res, guard = info["resources"], info["guard"]
    lines: list[str] = []
    if shutil.which("nvidia-smi"):
        win_kw = {"creationflags": rds_fs_util.WIN_NO_WINDOW} if os.name == "nt" else {}
        try:
            p1 = runner(
                ["nvidia-smi", "--query-gpu=index,uuid,name,memory.total,memory.used,memory.free,utilization.gpu", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5, check=False, **win_kw,
            )
            if p1.returncode == 0:
                lines.extend(f"GPU={ln}" for ln in (p1.stdout or "").splitlines() if ln.strip())
            p2 = runner(
                ["nvidia-smi", "--query-compute-apps=gpu_uuid,pid,used_memory", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5, check=False, **win_kw,
            )
            if p2.returncode == 0:
                lines.extend(f"APP={ln}" for ln in (p2.stdout or "").splitlines() if ln.strip())
        except (OSError, subprocess.SubprocessError):
            pass
    gpus, _, _, _, _ = _parse_gpu_and_app_lines(lines)
    return {
        "name": "local",
        "transport": "local",
        "dedicated": False,
        "reachable": True,
        "error": "",
        "cpu_logical": res.get("cpu_logical", 0),
        "load_1m": None,
        "ram_total_gb": res.get("ram_total_gb"),
        "ram_avail_gb": res.get("ram_avail_gb"),
        "guard": guard,
        "gpus": gpus,
    }


def probe_ssh_host(host_cfg: dict[str, Any], *, runner=subprocess.run, timeout: int = 8) -> dict[str, Any]:
    """Probe a remote SSH server's live GPUs, active processes, CPU cores/load, and free RAM."""
    name = str(host_cfg.get("name") or host_cfg.get("ssh") or "remote").strip()
    target = str(host_cfg.get("ssh") or name).strip()
    port = host_cfg.get("port")
    dedicated = bool(host_cfg.get("dedicated", True))
    allow = host_cfg.get("gpus_allow")
    allow_set = {int(x) for x in allow} if isinstance(allow, list) and allow else None

    cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "-o", "StrictHostKeyChecking=accept-new"]
    if port:
        cmd += ["-p", str(int(port))]
    cmd += [target, _SSH_PROBE_SH]
    try:
        proc = runner(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"name": name, "ssh": target, "transport": "ssh", "dedicated": dedicated, "reachable": False, "error": str(exc)[:200], "gpus": []}
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or f"ssh exit {proc.returncode}").strip()[:200]
        return {"name": name, "ssh": target, "transport": "ssh", "dedicated": dedicated, "reachable": False, "error": err, "gpus": []}
    gpus, cpu, load_1m, ram_tot, ram_avail = _parse_gpu_and_app_lines((proc.stdout or "").splitlines())
    if allow_set is not None:
        gpus = [g for g in gpus if g["index"] in allow_set]
    return {
        "name": name,
        "ssh": target,
        "transport": "ssh",
        "dedicated": dedicated,
        "reachable": True,
        "error": "",
        "cpu_logical": cpu,
        "load_1m": load_1m,
        "ram_total_gb": ram_tot,
        "ram_avail_gb": ram_avail,
        "guard": None,
        "gpus": gpus,
    }


def configured_ssh_hosts(profile: dict[str, Any] | None = None, extra_hosts: list[str] | None = None) -> list[dict[str, Any]]:
    prof = profile if isinstance(profile, dict) else rds_profile.load_profile()
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in (prof.get("compute_hosts") or []):
        if isinstance(raw, dict) and (raw.get("ssh") or raw.get("name")):
            nm = str(raw.get("name") or raw.get("ssh")).strip()
            if nm not in seen:
                seen.add(nm)
                out.append(dict(raw))
        elif isinstance(raw, str) and raw.strip() and raw.strip() not in seen:
            seen.add(raw.strip())
            out.append({"name": raw.strip(), "ssh": raw.strip(), "dedicated": True})
    for h in (extra_hosts or []):
        s = str(h or "").strip()
        if s and s.lower() != "local" and s not in seen:
            seen.add(s)
            out.append({"name": s, "ssh": s, "dedicated": True})
    return out


def probe_fleet(
    *,
    profile: dict[str, Any] | None = None,
    extra_hosts: list[str] | None = None,
    include_local: bool = True,
    include_gpuhub: bool = True,
    project_root: Path | None = None,
    runner=subprocess.run,
) -> list[dict[str, Any]]:
    """Concurrently probe local machine, configured/explicit SSH hosts, and optional GPU Hub (`gpuctl`) classes."""
    ssh_cfgs = configured_ssh_hosts(profile=profile, extra_hosts=extra_hosts)
    results: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(8, len(ssh_cfgs) + 2))) as ex:
        futs: list[tuple[str, concurrent.futures.Future]] = []
        if include_local:
            futs.append(("local", ex.submit(probe_local_host, profile=profile, runner=runner)))
        for cfg in ssh_cfgs:
            futs.append((str(cfg.get("name") or cfg.get("ssh") or "ssh"), ex.submit(probe_ssh_host, cfg, runner=runner)))
        gh_fut = None
        if include_gpuhub:
            import rds_gpuhub

            gh_fut = ex.submit(rds_gpuhub.probe_gpuhub_as_fleet_hosts, project_root=project_root, profile=profile, runner=runner)
        for label, f in futs:
            try:
                results.append(f.result())
            except Exception as exc:
                results.append({"name": label, "transport": "local" if label == "local" else "ssh", "reachable": False, "error": str(exc)[:180], "gpus": []})
        if gh_fut is not None:
            try:
                results.extend(gh_fut.result())
            except Exception as exc:
                results.append({"name": "gpuhub", "transport": "gpuhub", "dedicated": True, "reachable": False, "error": str(exc)[:180], "gpus": []})
    return results


def _session_gpu_claims(repo_root: Path | None) -> set[str]:
    if repo_root is None:
        return set()
    claimed: set[str] = set()
    for s in sessions.list_sessions(repo_root):
        g = str(s.get("gpu") or "").strip().lower()
        if g:
            claimed.add(g)
    return claimed


def preflight_compute(
    *,
    min_vram_gb: float = 0.0,
    min_ram_gb: float = 0.0,
    min_cpu: int = 0,
    gpus_needed: int = 1,
    host: str = "auto",
    extra_hosts: list[str] | None = None,
    task: str = "",
    owner: str = "",
    ttl_min: int = 180,
    reserve: bool = False,
    allow_shared: bool = False,
    profile: dict[str, Any] | None = None,
    lease_path: Path | None = None,
    repo_root: Path | None = None,
    fleet_override: list[dict[str, Any]] | None = None,
    colab_hub_home: Path | None = None,
    now_ts: float | None = None,
    _locked: bool = False,
) -> dict[str, Any]:
    """Check real capacity (GPU + CPU cores + RAM) & active leases BEFORE launching; optionally reserve winning slot(s)."""
    want_host = (host or "auto").strip()
    if fleet_override is not None:
        fleet = fleet_override
    else:
        inc_local = want_host in ("auto", "local")
        inc_gpuhub = want_host == "auto" or want_host.startswith("gpuhub")
        ex_hosts = list(extra_hosts or [])
        if want_host not in ("auto", "local") and not want_host.startswith("gpuhub"):
            ex_hosts.append(want_host)
        fleet = probe_fleet(profile=profile, extra_hosts=ex_hosts, include_local=inc_local, include_gpuhub=inc_gpuhub, project_root=repo_root)

    lpath = lease_path or _default_lease_path()
    colab_local_jobs = _colab_hub_local_running(colab_hub_home=colab_hub_home, profile=profile)

    def _eval_and_reserve() -> dict[str, Any]:
        try:
            active_leases = load_leases(lease_path=lpath, now_ts=now_ts, strict=True)
        except CorruptLeaseStoreError as exc:
            return {
                "ok": False, "reservation_status": "corrupt_lease_store",
                "selected": [], "lease_ids": [], "conflicts": [str(exc)], "reason": str(exc),
            }
        leased_map = {
            (r.get("host"), r.get("gpu_index")): r
            for r in active_leases
            if r.get("gpu_index") is not None
        }
        sess_claims = _session_gpu_claims(repo_root)
        eff_owner = (owner or f"agent-{os.getpid()}").strip()

        conflicts: list[str] = []
        host_candidates: list[tuple[float, dict[str, Any], list[dict[str, Any]], int | None, float | None]] = []

        for h in fleet:
            hname = str(h.get("name") or "unknown")
            if not _host_matches(h, want_host):
                continue
            if not h.get("reachable"):
                conflicts.append(f"{hname}: unreachable ({h.get('error') or 'ssh failed'})")
                continue
            if h.get("transport") == "gpuhub" and h.get("storage_over_quota"):
                conflicts.append(f"{hname}: storage_over_quota (free cluster storage before launching)")
                continue
            if h.get("transport") == "gpuhub" and h.get("error"):
                conflicts.append(f"{hname}: {h['error']} (queued={h.get('queued', 0)})")
                continue
            res_cpu, res_ram = host_reserved_compute(active_leases, hname)
            ram_avail_raw = h.get("ram_avail_gb")
            eff_ram_avail: float | None = None
            ram_cap_for_lease: float | None = None
            ram_avail_snap: float | None = None
            if ram_avail_raw is not None:
                live_avail = float(ram_avail_raw)
                ram_avail_snap = live_avail
                lease_baselines = [
                    float(r["host_ram_avail_gb"])
                    for r in active_leases
                    if r.get("host") == hname and float(r.get("ram_gb") or 0.0) > 0.0 and r.get("host_ram_avail_gb") is not None
                ]
                if lease_baselines:
                    peak_avail = max(live_avail, max(lease_baselines))
                    absorbed = max(0.0, peak_avail - live_avail)
                    unmaterialized = max(0.0, res_ram - absorbed)
                    eff_ram_avail = max(0.0, round(live_avail - unmaterialized, 2))
                    ram_cap_for_lease = round(min(peak_avail, live_avail + res_ram), 2)
                else:
                    eff_ram_avail = max(0.0, round(live_avail - res_ram, 2))
                    ram_cap_for_lease = round(live_avail, 2)
            if min_ram_gb > 0:
                if eff_ram_avail is None:
                    conflicts.append(f"{hname}: free RAM unknown (< required {min_ram_gb} GB)")
                    continue
                if eff_ram_avail < min_ram_gb:
                    conflicts.append(f"{hname}: free RAM {eff_ram_avail} GB (raw={ram_avail_raw}, reserved={res_ram}) < required {min_ram_gb} GB")
                    continue
            cpu_tot = int(h.get("cpu_logical") or 0)
            load = float(h.get("load_1m") or 0.0)
            cpu_budget = (max(1, int(cpu_tot * 0.85)) if cpu_tot > 2 else cpu_tot) if cpu_tot > 0 else None
            eff_cpu_avail = max(0.0, round(float(cpu_budget) - max(load, float(res_cpu)), 2)) if cpu_budget is not None else None
            if min_cpu > 0 and h.get("transport") != "gpuhub":
                if eff_cpu_avail is None or eff_cpu_avail < min_cpu:
                    conflicts.append(f"{hname}: free CPU {eff_cpu_avail}/{cpu_budget} cores (load={load}, reserved={res_cpu}) < required {min_cpu}")
                    continue

            if gpus_needed <= 0:
                if h.get("transport") == "gpuhub":
                    cs = h.get("cpu_slots")
                    c_free = (cs.get("free") if isinstance(cs, dict) else cs) if cs is not None else 0
                    if not c_free or int(c_free) <= 0:
                        conflicts.append(f"{hname}: no free CPU-only slots")
                        continue
                    cpu_slot = {
                        "host": hname, "gpu_index": None, "name": "CPU", "usable_vram_gb": 0.0,
                        "fp16_tflops": 0.0, "avail_cpu_cores": c_free, "avail_ram_gb": eff_ram_avail,
                    }
                    host_candidates.append((float(c_free) + 10.0, h, [cpu_slot], None, None))
                    continue
                excl_cpu = next(
                    (
                        r for r in active_leases
                        if r.get("host") == hname
                        and r.get("gpu_index") is None
                        and r.get("owner") != eff_owner
                        and not (int(r.get("cpu_cores") or 0) > 0 or float(r.get("ram_gb") or 0.0) > 0.0)
                    ),
                    None,
                )
                if excl_cpu is not None:
                    conflicts.append(f"{hname}:CPU reserved by {excl_cpu.get('owner')} ({excl_cpu.get('task')})")
                    continue
                if cpu_tot > 0 and load >= cpu_tot * 0.85:
                    conflicts.append(f"{hname}: CPU saturated (load {load}/{cpu_tot})")
                    continue
                score = float(eff_cpu_avail if eff_cpu_avail is not None else cpu_tot) + (10.0 if h.get("dedicated") else 0.0)
                cpu_slot = {
                    "host": hname, "gpu_index": None, "name": "CPU", "usable_vram_gb": 0.0,
                    "fp16_tflops": 0.0, "avail_cpu_cores": eff_cpu_avail, "reserved_cpu_cores": res_cpu,
                    "avail_ram_gb": eff_ram_avail, "reserved_ram_gb": res_ram,
                }
                host_candidates.append((score, h, [cpu_slot], cpu_budget, (ram_cap_for_lease, ram_avail_snap)))
                continue

            if h.get("transport") == "gpuhub" and min_vram_gb > 0 and h.get("vram_known") is False:
                conflicts.append(f"{hname}: VRAM unknown for class")
                continue
            guard = h.get("guard") or {}
            is_local = (hname == "local" and not h.get("dedicated"))
            if is_local:
                p_state = rds_resources.get_local_gpu_pause()
                if p_state.get("paused"):
                    conflicts.append(f"{hname}: paused for desktop/gaming priority ({p_state.get('reason') or 'desktop'})")
                    continue
            min_free_res = float(guard.get("min_free_vram_gb", 6.0)) if is_local else 1.0
            vram_frac = float(guard.get("vram_fraction", 0.50)) if is_local else 0.95

            clean_gpus: list[dict[str, Any]] = []
            for g in (h.get("gpus") or []):
                gidx = int(g["index"])
                if is_local and colab_local_jobs and not allow_shared:
                    conflicts.append(f"{hname}:gpu{gidx} occupied by colab_hub LOCAL job {', '.join(colab_local_jobs[:2])}")
                    continue
                lease = leased_map.get((hname, gidx))
                if lease:
                    conflicts.append(f"{hname}:gpu{gidx} reserved by {lease.get('owner')} ({lease.get('task')})")
                    continue
                if is_local and any(tok in sess_claims for tok in (f"local:gpu{gidx}", f"gpu{gidx}", "local")):
                    conflicts.append(f"{hname}:gpu{gidx} claimed in .rds/sessions.json")
                    continue
                raw_util = g.get("util_pct")
                foreign_busy = (not allow_shared) and (
                    float(g.get("used_vram_gb") or 0.0) > 1.5
                    or (raw_util is not None and float(raw_util) > 25.0)
                    or bool(g.get("active_apps"))
                )
                if foreign_busy:
                    conflicts.append(
                        f"{hname}:gpu{gidx} busy (used={g.get('used_vram_gb')}GB, util={raw_util}%, apps={len(g.get('active_apps') or [])})"
                    )
                    continue
                usable_vram = round(min(max(0.0, float(g["free_vram_gb"]) - min_free_res), float(g["total_vram_gb"]) * vram_frac), 2)
                if usable_vram < min_vram_gb:
                    conflicts.append(f"{hname}:gpu{gidx} usable VRAM {usable_vram} GB < required {min_vram_gb} GB")
                    continue
                perf = g.get("perf") or estimate_gpu_perf(str(g.get("name") or ""))
                clean_gpus.append({
                    "host": hname,
                    "ssh": h.get("ssh", ""),
                    "gpu_index": gidx,
                    "name": g.get("name", "GPU"),
                    "free_vram_gb": g.get("free_vram_gb"),
                    "usable_vram_gb": usable_vram,
                    "fp16_tflops": perf.get("fp16_tflops"),
                    "fp32_tflops": perf.get("fp32_tflops"),
                    "hbm_gb_s": perf.get("hbm_gb_s"),
                })
            clean_gpus.sort(key=lambda x: (float(x.get("fp16_tflops") or 0.0), float(x.get("usable_vram_gb") or 0.0)), reverse=True)
            if len(clean_gpus) >= gpus_needed:
                chosen = clean_gpus[:gpus_needed]
                q_pen = 2.0 * float(h.get("queued") or 0) if h.get("transport") == "gpuhub" else 0.0
                score = sum(float(x.get("fp16_tflops") or 0.0) for x in chosen) + (50.0 if h.get("dedicated") else 0.0) - q_pen
                host_candidates.append((score, h, chosen, cpu_budget, (ram_cap_for_lease, ram_avail_snap)))

        host_candidates.sort(key=lambda x: x[0], reverse=True)
        if not host_candidates:
            return {
                "ok": False, "reservation_status": "blocked", "selected": [], "lease_ids": [],
                "conflicts": conflicts, "reason": "no conflict-free compute slot meets requirements",
            }

        _, best_host, selected, h_cpu_cap, h_ram_info = host_candidates[0]
        h_ram_cap, h_ram_snap = h_ram_info if isinstance(h_ram_info, tuple) else (h_ram_info, None)
        lease_ids: list[str] = []
        is_gpuhub_win = best_host.get("transport") == "gpuhub"
        if reserve and not is_gpuhub_win:
            for idx_s, slot in enumerate(selected):
                rres = reserve_slot(
                    slot["host"], slot["gpu_index"], task=task, owner=eff_owner,
                    vram_gb=min_vram_gb or float(slot.get("usable_vram_gb") or 0.0),
                    cpu_cores=(min_cpu if idx_s == 0 else 0), ram_gb=(min_ram_gb if idx_s == 0 else 0.0),
                    host_cpu_cap=(h_cpu_cap if (idx_s == 0 and min_cpu > 0) else None),
                    host_ram_cap_gb=(h_ram_cap if (idx_s == 0 and min_ram_gb > 0) else None),
                    host_ram_avail_gb=(h_ram_snap if (idx_s == 0 and min_ram_gb > 0) else None),
                    ttl_min=ttl_min, pid=None, lease_path=lpath, now_ts=now_ts, _locked=True,
                )
                if not rres["ok"]:
                    for lid in lease_ids:
                        release_slot(lid, lease_path=lpath, _locked=True)
                    return {
                        "ok": False, "reservation_status": "blocked", "selected": [], "lease_ids": [],
                        "conflicts": conflicts + rres["conflicts"], "reason": "race conflict during reservation",
                    }
                lease_ids.append(rres["lease"]["lease_id"])
        res_status = "reserved" if lease_ids else ("advisory_central_scheduler" if is_gpuhub_win else "available")
        out_res = {
            "ok": True, "reservation_status": res_status, "host": best_host.get("name"),
            "transport": best_host.get("transport"), "selected": selected, "lease_ids": lease_ids,
            "conflicts_avoided": conflicts, "reason": f"selected {len(selected)} clean slot(s) on {best_host.get('name')}",
        }
        if is_gpuhub_win:
            cls_k = str(best_host.get("gpuhub_class") or "")
            gbin = str(best_host.get("gpuctl_bin") or "gpuctl")
            hint = f'"{gbin}" run --gpus 0 --json -- <CMD>' if gpus_needed <= 0 else f'"{gbin}" run --gpus {gpus_needed} --class {cls_k} --json -- <CMD>'
            out_res["gpuhub"] = {
                "class": cls_k, "portal_url": best_host.get("portal_url", ""),
                "gpuctl_bin": gbin, "reserved_remotely": False, "dispatch_hint": hint,
            }
        eff_prof = profile if isinstance(profile, dict) else rds_profile.load_profile()
        if gpus_needed <= 0 and isinstance(eff_prof, dict):
            lrg = eff_prof.get("local_resource_guard") if isinstance(eff_prof.get("local_resource_guard"), dict) else {}
            co = str(lrg.get("cpu_offload") or "local").strip().lower()
            if co in ("colab_cpu", "colab_cpu_highmem"):
                tiers_s = "CPU_HIGHMEM,CPU" if co == "colab_cpu_highmem" else "CPU"
                out_res["cpu_offload"] = {
                    "target": co,
                    "min_duration_sec": max(0, int(lrg.get("cpu_offload_min_sec", 120))),
                    "dispatch_hint": f"rds colab submit --gpus {tiers_s} --script <script.py> --out-dir <out_dir>",
                    "local_only_hint": "keep <30s pytest/verify/xelatex and multi-GB local-disk jobs local",
                }
        return out_res

    if _locked or not reserve:
        return _eval_and_reserve()
    with _compute_lock(lpath):
        return _eval_and_reserve()


def wait_for_compute(
    *,
    min_vram_gb: float = 0.0,
    min_ram_gb: float = 0.0,
    min_cpu: int = 0,
    gpus_needed: int = 1,
    host: str = "auto",
    extra_hosts: list[str] | None = None,
    task: str = "",
    owner: str = "",
    ttl_min: int = 180,
    wait_timeout_min: float = 60.0,
    poll_sec: float = 10.0,
    settle_sec: float = 3.0,
    allow_shared: bool = False,
    profile: dict[str, Any] | None = None,
    lease_path: Path | None = None,
    queue_path: Path | None = None,
    repo_root: Path | None = None,
    colab_hub_home: Path | None = None,
    fleet_fn: Any = None,
) -> dict[str, Any]:
    """Thundering-herd-proof FIFO wait queue: fail-fast on impossible capacity, promote only head-of-line eligible ticket."""
    lpath = lease_path or _default_lease_path()
    qpath = queue_path or _default_queue_path(lpath)
    eff_owner = (owner or f"agent-{os.getpid()}-{uuid.uuid4().hex[:4]}").strip()
    want_host = (host or "auto").strip()

    def _get_fleet() -> list[dict[str, Any]]:
        if fleet_fn is not None:
            return list(fleet_fn())
        inc_local = want_host in ("auto", "local")
        inc_gpuhub = want_host == "auto" or want_host.startswith("gpuhub")
        ex_hosts = list(extra_hosts or [])
        if want_host not in ("auto", "local") and not want_host.startswith("gpuhub"):
            ex_hosts.append(want_host)
        return probe_fleet(profile=profile, extra_hosts=ex_hosts, include_local=inc_local, include_gpuhub=inc_gpuhub, project_root=repo_root)

    first_fleet = _get_fleet()
    feasible, feas_err = check_hardware_feasibility(
        first_fleet, min_vram_gb=min_vram_gb, min_ram_gb=min_ram_gb, min_cpu=min_cpu, gpus_needed=gpus_needed, host=want_host
    )
    if not feasible:
        return {
            "ok": False, "error_code": "IMPOSSIBLE_HARDWARE_CAP",
            "selected": [], "lease_ids": [], "conflicts": [feas_err],
            "reason": f"impossible request rejected before queueing: {feas_err}",
        }

    now = time.time()
    deadline_ts = now + max(0.01, float(wait_timeout_min)) * 60.0
    ticket_id = f"q-{uuid.uuid4().hex[:8]}"
    enqueued_once = False
    waited_polls = 0

    try:
        while True:
            cur_fleet = first_fleet if waited_polls == 0 else _get_fleet()
            now = time.time()
            need_settle = False
            with _compute_lock(lpath):
                queue = load_queue(queue_path=qpath, now_ts=now, prune=True)
                my_idx = next((i for i, t in enumerate(queue) if t.get("ticket_id") == ticket_id), -1)
                if enqueued_once and now >= deadline_ts:
                    if my_idx >= 0:
                        queue = [t for t in queue if t.get("ticket_id") != ticket_id]
                        _save_raw_leases(qpath, queue)
                    return {
                        "ok": False, "error_code": "WAIT_TIMEOUT", "ticket_id": ticket_id,
                        "selected": [], "lease_ids": [],
                        "conflicts": [f"timed out after {wait_timeout_min} min waiting in FIFO queue"],
                        "reason": "wait queue timeout", "waited_polls": waited_polls,
                    }
                if my_idx < 0:
                    if enqueued_once:
                        return {
                            "ok": False, "error_code": "CANCELLED", "ticket_id": ticket_id,
                            "selected": [], "lease_ids": [],
                            "conflicts": ["queue ticket was cancelled or evicted before slot acquisition"],
                            "reason": "queue ticket cancelled", "waited_polls": waited_polls,
                        }
                    ticket = {
                        "ticket_id": ticket_id, "owner": eff_owner, "task": (task or "experiment").strip()[:120],
                        "host": want_host, "gpus": gpus_needed, "min_vram_gb": min_vram_gb,
                        "min_ram_gb": min_ram_gb, "min_cpu": min_cpu, "pid": os.getpid(),
                        "enqueued_ts": now, "heartbeat_ts": now, "deadline_ts": deadline_ts,
                    }
                    queue.append(ticket)
                    my_idx = len(queue) - 1
                    enqueued_once = True
                else:
                    queue[my_idx]["heartbeat_ts"] = now

                earlier_can_run = False
                for earlier in queue[:my_idx]:
                    e_gpus = int(earlier["gpus"]) if earlier.get("gpus") is not None else 1
                    chk_e = preflight_compute(
                        min_vram_gb=float(earlier.get("min_vram_gb") or 0.0),
                        min_ram_gb=float(earlier.get("min_ram_gb") or 0.0),
                        min_cpu=int(earlier.get("min_cpu") or 0),
                        gpus_needed=e_gpus,
                        host=str(earlier.get("host") or "auto"),
                        owner=str(earlier.get("owner") or ""),
                        reserve=False, allow_shared=allow_shared, lease_path=lpath,
                        repo_root=repo_root, fleet_override=cur_fleet, colab_hub_home=colab_hub_home,
                        profile=profile, _locked=True,
                    )
                    if chk_e["ok"]:
                        earlier_can_run = True
                        break

                if not earlier_can_run:
                    probe_ok = preflight_compute(
                        min_vram_gb=min_vram_gb, min_ram_gb=min_ram_gb, min_cpu=min_cpu, gpus_needed=gpus_needed,
                        host=want_host, task=task, owner=eff_owner, ttl_min=ttl_min,
                        reserve=False, allow_shared=allow_shared, lease_path=lpath,
                        repo_root=repo_root, fleet_override=cur_fleet, colab_hub_home=colab_hub_home,
                        profile=profile, _locked=True,
                    )
                    if probe_ok["ok"]:
                        if waited_polls > 0 and settle_sec > 0:
                            need_settle = True
                            _save_raw_leases(qpath, queue)
                        else:
                            res = preflight_compute(
                                min_vram_gb=min_vram_gb, min_ram_gb=min_ram_gb, min_cpu=min_cpu, gpus_needed=gpus_needed,
                                host=want_host, task=task, owner=eff_owner, ttl_min=ttl_min,
                                reserve=True, allow_shared=allow_shared, lease_path=lpath,
                                repo_root=repo_root, fleet_override=cur_fleet, colab_hub_home=colab_hub_home,
                                profile=profile, _locked=True,
                            )
                            if res["ok"]:
                                queue = [t for t in queue if t.get("ticket_id") != ticket_id]
                                _save_raw_leases(qpath, queue)
                                res["ticket_id"] = ticket_id
                                res["waited_polls"] = waited_polls
                                return res
                _save_raw_leases(qpath, queue)

            if need_settle:
                time.sleep(min(float(settle_sec), max(0.0, deadline_ts - time.time())))
                settle_sec = 0.0
                continue
            if time.time() >= deadline_ts:
                cancel_ticket(ticket_id, queue_path=qpath, lease_path=lpath)
                return {
                    "ok": False, "error_code": "WAIT_TIMEOUT", "ticket_id": ticket_id,
                    "selected": [], "lease_ids": [],
                    "conflicts": [f"timed out after {wait_timeout_min} min waiting in FIFO queue"],
                    "reason": "wait queue timeout", "waited_polls": waited_polls,
                }
            waited_polls += 1
            time.sleep(min(max(0.02, float(poll_sec)), max(0.02, deadline_ts - time.time())))
    except KeyboardInterrupt:
        if enqueued_once:
            cancel_ticket(ticket_id, queue_path=qpath, lease_path=lpath)
        raise

