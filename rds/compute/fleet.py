"""Cross-host compute leases, FIFO wait queue, local/SSH/GPUHub fleet preflight, and `rds resources` CLI."""

from __future__ import annotations

import argparse
import concurrent.futures
import contextlib
import datetime as _dt
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from rds.compute import hardware as _hw
from rds.compute import proofline as _pl
from rds.kernel import fs as _kfs
from rds.kernel import profile as _kprof
from rds.kernel import state as _kstate

sys.dont_write_bytecode = True

REPO_ROOT = Path(__file__).resolve().parents[2]
estimate_gpu_perf = _pl.estimate_gpu_perf
_normalize_class_list = _hw._normalize_class_list
find_gpuctl = _hw.find_gpuctl
install_gpuctl = _hw.install_gpuctl
probe_gpuhub = _hw.probe_gpuhub
probe_gpuhub_as_fleet_hosts = _hw.probe_gpuhub_as_fleet_hosts
resolve_gpuhub_config = _hw.resolve_gpuhub_config

_SSH_PROBE_SH = (
    "echo CPU=$(nproc 2>/dev/null || getconf _NPROCESSORS_ONLN 2>/dev/null || echo 0);"
    "awk '{print \"LOAD=\"$1}' /proc/loadavg 2>/dev/null || true;"
    "free -m 2>/dev/null | awk '/^Mem:/{print \"RAM=\"$2\",\"$7}' || true;"
    "if command -v nvidia-smi >/dev/null 2>&1; then "
    "nvidia-smi --query-gpu=index,uuid,name,memory.total,memory.used,memory.free,utilization.gpu "
    "--format=csv,noheader,nounits 2>/dev/null | sed 's/^/GPU=/';"
    "nvidia-smi --query-compute-apps=gpu_uuid,pid,used_memory "
    "--format=csv,noheader,nounits 2>/dev/null | sed 's/^/APP=/';"
    "fi"
)


class CorruptLeaseStoreError(RuntimeError):
    """Raised when an existing compute lease or queue JSON file cannot be parsed cleanly."""


def _default_lease_path() -> Path:
    custom = os.environ.get("RDS_COMPUTE_LEASE_FILE", "").strip()
    return Path(custom).expanduser() if custom else (Path.home() / ".cache" / "rds" / "compute_leases.json")


def _default_queue_path(lease_path: Path | None = None) -> Path:
    return (lease_path or _default_lease_path()).with_name("compute_queue.json")


def _pid_alive(pid: int | None) -> bool:
    return _kfs.pid_alive(pid, default_invalid=True)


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
            raise CorruptLeaseStoreError(f"corrupt lease/queue store {path}: {exc}") from exc
        return []
    if not isinstance(data, list) or any(not isinstance(x, dict) for x in data):
        if strict:
            raise CorruptLeaseStoreError(f"corrupt lease/queue store {path}: expected JSON list of objects")
        return [x for x in data if isinstance(x, dict)] if isinstance(data, list) else []
    return data


def _save_raw_leases(path: Path, rows: list[dict[str, Any]]) -> None:
    _kfs.atomic_write_json(path, rows, indent=2)


def load_leases(
    *, lease_path: Path | None = None, now_ts: float | None = None, prune: bool = False, strict: bool = False
) -> list[dict[str, Any]]:
    """Return active non-expired compute leases (pure read unless caller holds lock and sets `prune=True`)."""
    path = lease_path or _default_lease_path()
    now = time.time() if now_ts is None else now_ts
    alive: list[dict[str, Any]] = []
    changed = False
    for r in _load_raw_leases(path, strict=strict):
        if float(r.get("expires_ts") or 0.0) <= now or (
            r.get("host") == "local" and r.get("pid") and not _pid_alive(int(r["pid"]))
        ):
            changed = True
            continue
        alive.append(r)
    if prune and changed and path.is_file():
        with contextlib.suppress(OSError):
            _save_raw_leases(path, alive)
    return alive


def host_reserved_compute(leases: list[dict[str, Any]], host: str) -> tuple[int, float]:
    """Return `(reserved_cpu_cores, reserved_ram_gb)` summed across active leases on `host`."""
    cpu = sum(max(0, int(r.get("cpu_cores") or 0)) for r in leases if r.get("host") == host)
    ram = sum(max(0.0, float(r.get("ram_gb") or 0.0)) for r in leases if r.get("host") == host)
    return cpu, round(ram, 2)


def bind_lease_pid(lease_id: str, pid: int, *, lease_path: Path | None = None, force: bool = False) -> dict[str, Any]:
    """Atomically attach a verified LIVE worker PID to an existing TTL reservation lease."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return {"ok": False, "lease_id": lease_id, "pid": pid, "error": "invalid pid"}
    if not _pid_alive(int(pid)):
        return {"ok": False, "lease_id": lease_id, "pid": int(pid), "error": f"pid {pid} is not alive"}
    path = lease_path or _default_lease_path()
    with _compute_lock(path):
        try:
            cur = load_leases(lease_path=path, prune=True, strict=True)
        except CorruptLeaseStoreError as exc:
            return {"ok": False, "lease_id": lease_id, "pid": int(pid), "error": str(exc)}
        for r in cur:
            if r.get("lease_id") != lease_id:
                continue
            existing = r.get("pid")
            if existing and int(existing) != int(pid) and _pid_alive(int(existing)) and not force:
                return {"ok": False, "lease_id": lease_id, "pid": int(pid), "error": f"lease already bound to live pid {existing}"}
            r["pid"] = int(pid)
            _save_raw_leases(path, cur)
            return {"ok": True, "lease_id": lease_id, "pid": int(pid)}
    return {"ok": False, "lease_id": lease_id, "pid": int(pid), "error": "lease not found"}


def reserve_slot(
    host: str,
    gpu_index: int | None,
    *,
    task: str = "",
    owner: str = "",
    vram_gb: float = 0.0,
    cpu_cores: int = 0,
    ram_gb: float = 0.0,
    host_cpu_cap: int | None = None,
    host_ram_cap_gb: float | None = None,
    host_ram_avail_gb: float | None = None,
    ttl_min: int = 180,
    pid: int | None = None,
    renew_lease_id: str | None = None,
    preemptible: bool = False,
    backend: str = "",
    lease_path: Path | None = None,
    now_ts: float | None = None,
    _locked: bool = False,
) -> dict[str, Any]:
    """Atomically claim a `(host, gpu_index)` GPU lease and/or additive `(cpu_cores, ram_gb)` host budget."""
    path = lease_path or _default_lease_path()

    def _do() -> dict[str, Any]:
        now = time.time() if now_ts is None else now_ts
        try:
            cur = load_leases(lease_path=path, now_ts=now, prune=True, strict=True)
        except CorruptLeaseStoreError as exc:
            return {"ok": False, "corrupt_store": True, "conflicts": [str(exc)], "lease": None}
        eff_owner = (owner or f"agent-{os.getpid()}").strip()
        req_cpu, req_ram = max(0, int(cpu_cores)), max(0.0, float(ram_gb))
        is_add_cpu = gpu_index is None and (
            req_cpu > 0 or req_ram > 0.0 or host_cpu_cap is not None or host_ram_cap_gb is not None
        )
        conflicts: list[str] = []
        kept: list[dict[str, Any]] = []
        renew_matched = False
        for r in cur:
            if renew_lease_id and r.get("lease_id") == renew_lease_id:
                if r.get("owner") == eff_owner and r.get("host") == host and r.get("gpu_index") == gpu_index:
                    renew_matched = True
                    continue
                conflicts.append(
                    f"renew_lease_id {renew_lease_id!r} belongs to {r.get('owner')} on "
                    f"{r.get('host')}:gpu{r.get('gpu_index')}, not {eff_owner} on {host}:gpu{gpu_index}"
                )
            elif not is_add_cpu and r.get("host") == host and r.get("gpu_index") == gpu_index:
                if r.get("owner") != eff_owner:
                    conflicts.append(
                        f"{host}:gpu{gpu_index} already reserved by {r.get('owner')} "
                        f"(task={r.get('task') or '-'}, expires {r.get('expires_at')})"
                    )
                else:
                    conflicts.append(
                        f"{host}:gpu{gpu_index} already held by same owner {eff_owner} "
                        f"(lease={r.get('lease_id')}); pass renew_lease_id to renew"
                    )
            kept.append(r)
        if renew_lease_id and not renew_matched and not any("renew_lease_id" in c for c in conflicts):
            conflicts.append(f"renew_lease_id {renew_lease_id!r} not found")
        res_cpu, res_ram = host_reserved_compute(kept, host)
        if host_cpu_cap is not None and req_cpu > 0 and (res_cpu + req_cpu) > int(host_cpu_cap):
            conflicts.append(f"{host}: CPU budget exceeded ({res_cpu}+{req_cpu} > cap {host_cpu_cap} cores)")
        if host_ram_cap_gb is not None and req_ram > 0.0 and (res_ram + req_ram) > float(host_ram_cap_gb) + 1e-6:
            conflicts.append(f"{host}: RAM budget exceeded ({res_ram:.1f}+{req_ram:.1f} > cap {float(host_ram_cap_gb):.1f} GB)")
        if conflicts:
            return {"ok": False, "conflicts": conflicts, "lease": None}
        exp_ts = now + max(1, int(ttl_min)) * 60.0
        lease: dict[str, Any] = {
            "lease_id": renew_lease_id or f"lease-{uuid.uuid4().hex[:8]}",
            "host": host, "gpu_index": gpu_index, "owner": eff_owner,
            "task": (task or "experiment").strip()[:120],
            "vram_gb": round(float(vram_gb), 2), "cpu_cores": req_cpu, "ram_gb": round(req_ram, 2), "pid": pid,
            "created_at": _dt.datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M:%S"),
            "expires_at": _dt.datetime.fromtimestamp(exp_ts).strftime("%Y-%m-%d %H:%M:%S"),
            "expires_ts": exp_ts,
        }
        if host_ram_avail_gb is not None:
            lease["host_ram_avail_gb"] = round(float(host_ram_avail_gb), 2)
        if preemptible:
            lease["preemptible"] = True
        if backend:
            lease["backend"] = str(backend).strip()[:40]
        kept.append(lease)
        _save_raw_leases(path, kept)
        return {"ok": True, "conflicts": [], "lease": lease}

    if _locked:
        return _do()
    with _compute_lock(path):
        return _do()


def release_slot(lease_id_or_owner: str, *, lease_path: Path | None = None, _locked: bool = False) -> dict[str, Any]:
    path, key = lease_path or _default_lease_path(), (lease_id_or_owner or "").strip()

    def _do() -> dict[str, Any]:
        try:
            cur = load_leases(lease_path=path, prune=True, strict=True)
        except CorruptLeaseStoreError as exc:
            return {"ok": False, "corrupt_store": True, "released": 0, "error": str(exc), "key": key}
        kept = [r for r in cur if r.get("lease_id") != key and r.get("owner") != key]
        removed = len(cur) - len(kept)
        if removed > 0:
            _save_raw_leases(path, kept)
        return {"ok": True, "released": removed, "key": key}

    if _locked:
        return _do()
    with _compute_lock(path):
        return _do()


def load_queue(
    *, queue_path: Path | None = None, lease_path: Path | None = None,
    now_ts: float | None = None, stale_heartbeat_sec: float = 120.0, prune: bool = False,
) -> list[dict[str, Any]]:
    """Load FIFO wait queue, filtering dead local PIDs, stale heartbeats, and expired deadlines."""
    qpath = queue_path or _default_queue_path(lease_path)
    now = time.time() if now_ts is None else now_ts
    alive, changed = [], False
    for t in _load_raw_leases(qpath):
        dl, hb, pid = float(t.get("deadline_ts") or 0.0), float(t.get("heartbeat_ts") or t.get("enqueued_ts") or 0.0), t.get("pid")
        if (dl and dl <= now) or (hb and (now - hb) > stale_heartbeat_sec) or (pid and not _pid_alive(int(pid))):
            changed = True
            continue
        alive.append(t)
    alive.sort(key=lambda x: (float(x.get("enqueued_ts") or 0.0), str(x.get("ticket_id") or "")))
    if prune and changed and qpath.is_file():
        with contextlib.suppress(OSError):
            _save_raw_leases(qpath, alive)
    return alive


def cancel_ticket(ticket_id_or_owner: str, *, queue_path: Path | None = None, lease_path: Path | None = None) -> dict[str, Any]:
    lpath = lease_path or _default_lease_path()
    qpath, key = queue_path or _default_queue_path(lpath), (ticket_id_or_owner or "").strip()
    with _compute_lock(lpath):
        cur = load_queue(queue_path=qpath, prune=True)
        kept = [t for t in cur if t.get("ticket_id") != key and t.get("owner") != key]
        removed = len(cur) - len(kept)
        if removed > 0 or qpath.is_file():
            _save_raw_leases(qpath, kept)
    return {"ok": True, "cancelled": removed, "key": key}


def _host_matches(h: dict[str, Any], want_host: str) -> bool:
    wh = (want_host or "auto").strip()
    if wh in ("auto", ""):
        return True
    return str(h.get("name") or "unknown") == wh or str(h.get("ssh") or "") == wh or (wh == "gpuhub" and h.get("transport") == "gpuhub")


def _colab_hub_local_running(colab_hub_home: Path | None = None, *, profile: dict[str, Any] | None = None) -> list[str]:
    """Read-only check for active LOCAL jobs in Colab Hub SQLite DB (zero extras/ops import -> acyclic DAG)."""
    has_cfg = bool(os.environ.get("COLAB_HUB_DIR") or os.environ.get("COLAB_HUB_HOME") or (isinstance(profile, dict) and profile.get("colab_hub_dir")))
    base = (
        _kprof.resolve_colab_hub_dir(colab_hub_home, profile=profile) if colab_hub_home is not None
        else (_kprof.resolve_colab_hub_dir(profile=profile) if has_cfg else (Path.home() / ".colab-hub"))
    )
    db_path = base / "hub.db"
    if not db_path.is_file():
        return []
    try:
        with contextlib.closing(sqlite3.connect(str(db_path), timeout=2.0)) as conn:
            rows = conn.execute("SELECT id, name FROM jobs WHERE allocated_gpu='LOCAL' AND status IN ('running', 'starting')").fetchall()
            return [f"{r[1]} ({r[0]})" for r in rows]
    except sqlite3.Error:
        return []


def _usable_vram(tot_gb: float, free_gb: float, *, is_local: bool, guard: dict[str, Any]) -> float:
    min_res = float(guard.get("min_free_vram_gb", 6.0)) if is_local else 1.0
    vfrac = float(guard.get("vram_fraction", 0.50)) if is_local else 0.95
    return round(min(max(0.0, free_gb - min_res), tot_gb * vfrac), 2)


def check_hardware_feasibility(
    fleet: list[dict[str, Any]],
    *, min_vram_gb: float = 0.0, min_ram_gb: float = 0.0, min_cpu: int = 0, gpus_needed: int = 1, host: str = "auto",
) -> tuple[bool, str]:
    """Fail-fast check: can ANY matching reachable host fit this job even when idle?"""
    want_host, reasons = (host or "auto").strip(), []
    for h in fleet:
        hname = str(h.get("name") or "unknown")
        if not _host_matches(h, want_host):
            continue
        if not h.get("reachable"):
            reasons.append(f"{hname}: unreachable")
            continue
        is_gh = h.get("transport") == "gpuhub"
        if is_gh and h.get("storage_over_quota"):
            reasons.append(f"{hname}: storage_over_quota")
            continue
        if min_ram_gb > 0:
            rt = h.get("ram_total_gb")
            if rt is None or float(rt) < min_ram_gb:
                reasons.append(f"{hname}: total RAM unknown (< required {min_ram_gb} GB)" if rt is None else f"{hname}: total RAM {rt} GB < {min_ram_gb} GB")
                continue
        if min_cpu > 0 and not is_gh:
            ct = int(h.get("cpu_logical") or 0)
            cc = max(1, int(ct * 0.85)) if ct > 2 else ct
            if cc < min_cpu:
                reasons.append(f"{hname}: usable CPU budget {cc} cores < {min_cpu}")
                continue
        if gpus_needed <= 0:
            if is_gh:
                cs = h.get("cpu_slots")
                c_tot = (cs.get("total") if isinstance(cs, dict) else cs) if cs is not None else 0
                if not c_tot or int(c_tot) <= 0:
                    reasons.append(f"{hname}: no CPU-only slots reported")
                    continue
            return True, ""
        if is_gh:
            if min_vram_gb > 0 and h.get("vram_known") is False:
                reasons.append(f"{hname}: VRAM unknown for class")
                continue
            tot_cap = (
                int(h["static_total_gpus"]) if h.get("static_total_gpus") is not None
                else min(int(h.get("total_slots") or 0), int(h.get("max_gpus_per_job") or 1))
            ) or len(h.get("gpus") or [])
            gv = float(h.get("gpu_vram_gb") or (h["gpus"][0].get("total_vram_gb", 0.0) if h.get("gpus") else 0.0))
            u = _usable_vram(gv, gv, is_local=False, guard={}) if gv > 0 else 0.0
            if tot_cap >= gpus_needed and u >= min_vram_gb:
                return True, ""
            reasons.append(f"{hname}: static capacity {tot_cap}/{gpus_needed} GPUs @ usable {u} GB < {min_vram_gb} GB")
            continue
        guard, is_loc = h.get("guard") or {}, (hname == "local" and not h.get("dedicated"))
        caps = [_usable_vram(float(g.get("total_vram_gb") or 0.0), float(g.get("total_vram_gb") or 0.0), is_local=is_loc, guard=guard) for g in (h.get("gpus") or [])]
        fit = sum(1 for c in caps if c >= min_vram_gb)
        if fit >= gpus_needed:
            return True, ""
        reasons.append(f"{hname}: max usable VRAM/GPU is {max(caps, default=0.0)} GB ({fit}/{gpus_needed} GPUs fit {min_vram_gb} GB)")
    return False, "; ".join(reasons) or "no matching reachable host in fleet"


def _parse_gpu_and_app_lines(lines: list[str]) -> tuple[list[dict[str, Any]], int, float | None, float | None, float | None]:
    cpu, load_1m, ram_tot, ram_avail = 0, None, None, None
    raw_gpus: list[dict[str, Any]] = []
    apps: dict[str, list[dict[str, Any]]] = {}
    for s in (ln.strip() for ln in lines):
        if s.startswith("CPU="):
            with contextlib.suppress(ValueError):
                cpu = int(s[4:].strip())
        elif s.startswith("LOAD="):
            with contextlib.suppress(ValueError):
                load_1m = round(float(s[5:].strip()), 2)
        elif s.startswith("RAM="):
            parts = s[4:].split(",")
            if len(parts) >= 2:
                with contextlib.suppress(ValueError):
                    ram_tot, ram_avail = round(float(parts[0]) / 1024.0, 2), round(float(parts[1]) / 1024.0, 2)
        elif s.startswith("GPU="):
            p = [x.strip() for x in s[4:].split(",")]
            if len(p) >= 7:
                with contextlib.suppress(ValueError):
                    raw_gpus.append({
                        "index": int(p[0]), "uuid": p[1], "name": p[2],
                        "total_vram_gb": round(float(p[3]) / 1024.0, 2),
                        "used_vram_gb": round(float(p[4]) / 1024.0, 2),
                        "free_vram_gb": round(float(p[5]) / 1024.0, 2),
                        "util_pct": round(float(p[6]), 1) if p[6].replace(".", "", 1).isdigit() else None,
                        "perf": estimate_gpu_perf(p[2]), "active_apps": [],
                    })
        elif s.startswith("APP="):
            p = [x.strip() for x in s[4:].split(",")]
            if len(p) >= 3:
                with contextlib.suppress(ValueError):
                    pid_v = int(p[1])
                    try:
                        mem_v: float | None = round(float(p[2]) / 1024.0, 2)
                    except ValueError:
                        mem_v = None
                    apps.setdefault(p[0], []).append({"pid": pid_v, "used_vram_gb": mem_v})
    for g in raw_gpus:
        g["active_apps"] = apps.get(g.pop("uuid", ""), [])
    return raw_gpus, cpu, load_1m, ram_tot, ram_avail


def probe_local_host(*, profile: dict[str, Any] | None = None, runner=subprocess.run) -> dict[str, Any]:
    """Probe local CPU/RAM and live per-GPU VRAM, utilization, and active compute processes."""
    prof = profile if isinstance(profile, dict) else _kprof.load_profile()
    info = _hw.resolve_active_guard(prof, include_storage=False)
    res, guard, lines = info["resources"], info["guard"], []
    if shutil.which("nvidia-smi"):
        for pref, flag, q in (
            ("GPU=", "--query-gpu=", "index,uuid,name,memory.total,memory.used,memory.free,utilization.gpu"),
            ("APP=", "--query-compute-apps=", "gpu_uuid,pid,used_memory"),
        ):
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                proc = runner(
                    ["nvidia-smi", f"{flag}{q}", "--format=csv,noheader,nounits"],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5, check=False, **_hw.WIN_NO_WINDOW,
                )
                if proc.returncode == 0:
                    lines.extend(f"{pref}{ln}" for ln in (proc.stdout or "").splitlines() if ln.strip())
    gpus, _, _, _, _ = _parse_gpu_and_app_lines(lines)
    return {
        "name": "local", "transport": "local", "dedicated": False, "reachable": True, "error": "",
        "cpu_logical": res.get("cpu_logical", 0), "load_1m": None,
        "ram_total_gb": res.get("ram_total_gb"), "ram_avail_gb": res.get("ram_avail_gb"), "guard": guard, "gpus": gpus,
    }


def probe_ssh_host(host_cfg: dict[str, Any], *, runner=subprocess.run, timeout: int = 8) -> dict[str, Any]:
    """Probe a remote SSH server's live GPUs, active processes, CPU cores/load, and free RAM."""
    name = str(host_cfg.get("name") or host_cfg.get("ssh") or "remote").strip()
    target, port, dedicated = str(host_cfg.get("ssh") or name).strip(), host_cfg.get("port"), bool(host_cfg.get("dedicated", True))
    allow = host_cfg.get("gpus_allow")
    allow_set = {int(x) for x in allow} if isinstance(allow, list) and allow else None
    cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "-o", "StrictHostKeyChecking=accept-new"]
    if port:
        cmd += ["-p", str(int(port))]
    try:
        proc = runner(cmd + [target, _SSH_PROBE_SH], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"name": name, "ssh": target, "transport": "ssh", "dedicated": dedicated, "reachable": False, "error": str(exc)[:200], "gpus": []}
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or f"ssh exit {proc.returncode}").strip()[:200]
        return {"name": name, "ssh": target, "transport": "ssh", "dedicated": dedicated, "reachable": False, "error": err, "gpus": []}
    gpus, cpu, load_1m, ram_tot, ram_avail = _parse_gpu_and_app_lines((proc.stdout or "").splitlines())
    if allow_set is not None:
        gpus = [g for g in gpus if g["index"] in allow_set]
    return {
        "name": name, "ssh": target, "transport": "ssh", "dedicated": dedicated, "reachable": True, "error": "",
        "cpu_logical": cpu, "load_1m": load_1m, "ram_total_gb": ram_tot, "ram_avail_gb": ram_avail, "guard": None, "gpus": gpus,
    }


def configured_ssh_hosts(profile: dict[str, Any] | None = None, extra_hosts: list[str] | None = None) -> list[dict[str, Any]]:
    prof = profile if isinstance(profile, dict) else _kprof.load_profile()
    out, seen = [], set()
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
    *, profile: dict[str, Any] | None = None, extra_hosts: list[str] | None = None,
    include_local: bool = True, include_gpuhub: bool = True, project_root: Path | None = None, runner=subprocess.run,
) -> list[dict[str, Any]]:
    """Concurrently probe local machine, configured/explicit SSH hosts, and optional GPU Hub classes."""
    ssh_cfgs, results = configured_ssh_hosts(profile=profile, extra_hosts=extra_hosts), []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(8, len(ssh_cfgs) + 2))) as ex:
        futs: list[tuple[str, concurrent.futures.Future]] = []
        if include_local:
            futs.append(("local", ex.submit(probe_local_host, profile=profile, runner=runner)))
        for cfg in ssh_cfgs:
            futs.append((str(cfg.get("name") or cfg.get("ssh") or "ssh"), ex.submit(probe_ssh_host, cfg, runner=runner)))
        gh_fut = ex.submit(_hw.probe_gpuhub_as_fleet_hosts, project_root=project_root, profile=profile, runner=runner) if include_gpuhub else None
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


def _probe_for_target(
    want_host: str, *, profile: dict[str, Any] | None, extra_hosts: list[str] | None, repo_root: Path | None
) -> list[dict[str, Any]]:
    ex_hosts = list(extra_hosts or [])
    if want_host not in ("auto", "local") and not want_host.startswith("gpuhub"):
        ex_hosts.append(want_host)
    return probe_fleet(
        profile=profile, extra_hosts=ex_hosts, include_local=(want_host in ("auto", "local")),
        include_gpuhub=(want_host == "auto" or want_host.startswith("gpuhub")), project_root=repo_root,
    )


def _effective_ram_budget(
    h: dict[str, Any], active_leases: list[dict[str, Any]], hname: str, res_ram: float
) -> tuple[float | None, float | None, float | None]:
    raw = h.get("ram_avail_gb")
    if raw is None:
        return None, None, None
    live = float(raw)
    baselines = [
        float(r["host_ram_avail_gb"]) for r in active_leases
        if r.get("host") == hname and float(r.get("ram_gb") or 0.0) > 0.0 and r.get("host_ram_avail_gb") is not None
    ]
    if baselines:
        peak = max(live, max(baselines))
        unmat = max(0.0, res_ram - max(0.0, peak - live))
        return max(0.0, round(live - unmat, 2)), round(min(peak, live + res_ram), 2), live
    return max(0.0, round(live - res_ram, 2)), round(live, 2), live


def _session_gpu_claims(repo_root: Path | None) -> set[str]:
    if repo_root is None:
        return set()
    try:
        rows = _kstate.list_sessions(repo_root)
    except Exception:
        return set()
    return {str(s.get("gpu") or "").strip().lower() for s in rows if str(s.get("gpu") or "").strip()}


def _score_host_candidate(
    h: dict[str, Any],
    *,
    active_leases: list[dict[str, Any]],
    leased_map: dict[tuple[Any, Any], dict[str, Any]],
    sess_claims: set[str],
    colab_local_jobs: list[str],
    eff_owner: str,
    min_vram_gb: float,
    min_ram_gb: float,
    min_cpu: int,
    gpus_needed: int,
    allow_shared: bool,
    conflicts: list[str],
) -> tuple[float, dict[str, Any], list[dict[str, Any]], int | None, tuple[float | None, float | None]] | None:
    hname, is_gh = str(h.get("name") or "unknown"), h.get("transport") == "gpuhub"
    if not h.get("reachable"):
        conflicts.append(f"{hname}: unreachable ({h.get('error') or 'ssh failed'})")
        return None
    if is_gh and h.get("storage_over_quota"):
        conflicts.append(f"{hname}: storage_over_quota (free cluster storage before launching)")
        return None
    if is_gh and h.get("error"):
        conflicts.append(f"{hname}: {h['error']} (queued={h.get('queued', 0)})")
        return None
    res_cpu, res_ram = host_reserved_compute(active_leases, hname)
    eff_ram, ram_cap, ram_snap = _effective_ram_budget(h, active_leases, hname, res_ram)
    if min_ram_gb > 0 and (eff_ram is None or eff_ram < min_ram_gb):
        msg = (
            f"free RAM unknown (< required {min_ram_gb} GB)" if eff_ram is None
            else f"free RAM {eff_ram} GB (raw={h.get('ram_avail_gb')}, reserved={res_ram}) < required {min_ram_gb} GB"
        )
        conflicts.append(f"{hname}: {msg}")
        return None
    cpu_tot, load = int(h.get("cpu_logical") or 0), float(h.get("load_1m") or 0.0)
    cpu_budget = (max(1, int(cpu_tot * 0.85)) if cpu_tot > 2 else cpu_tot) if cpu_tot > 0 else None
    eff_cpu = max(0.0, round(float(cpu_budget) - max(load, float(res_cpu)), 2)) if cpu_budget is not None else None
    if min_cpu > 0 and not is_gh and (eff_cpu is None or eff_cpu < min_cpu):
        conflicts.append(f"{hname}: free CPU {eff_cpu}/{cpu_budget} cores (load={load}, reserved={res_cpu}) < required {min_cpu}")
        return None
    if gpus_needed <= 0:
        if is_gh:
            cs = h.get("cpu_slots")
            cf = (cs.get("free") if isinstance(cs, dict) else cs) if cs is not None else 0
            if not cf or int(cf) <= 0:
                conflicts.append(f"{hname}: no free CPU-only slots")
                return None
            slot = {"host": hname, "gpu_index": None, "name": "CPU", "usable_vram_gb": 0.0, "fp16_tflops": 0.0, "avail_cpu_cores": cf, "avail_ram_gb": eff_ram}
            return (float(cf) + 10.0, h, [slot], None, (None, None))
        excl = next(
            (r for r in active_leases if r.get("host") == hname and r.get("gpu_index") is None and r.get("owner") != eff_owner
             and not (int(r.get("cpu_cores") or 0) > 0 or float(r.get("ram_gb") or 0.0) > 0.0)),
            None,
        )
        if excl is not None:
            conflicts.append(f"{hname}:CPU reserved by {excl.get('owner')} ({excl.get('task')})")
            return None
        if cpu_tot > 0 and load >= cpu_tot * 0.85:
            conflicts.append(f"{hname}: CPU saturated (load {load}/{cpu_tot})")
            return None
        score = float(eff_cpu if eff_cpu is not None else cpu_tot) + (10.0 if h.get("dedicated") else 0.0)
        slot = {
            "host": hname, "gpu_index": None, "name": "CPU", "usable_vram_gb": 0.0, "fp16_tflops": 0.0,
            "avail_cpu_cores": eff_cpu, "reserved_cpu_cores": res_cpu, "avail_ram_gb": eff_ram, "reserved_ram_gb": res_ram,
        }
        return (score, h, [slot], cpu_budget, (ram_cap, ram_snap))

    if is_gh and min_vram_gb > 0 and h.get("vram_known") is False:
        conflicts.append(f"{hname}: VRAM unknown for class")
        return None
    guard, is_local = h.get("guard") or {}, (hname == "local" and not h.get("dedicated"))
    if is_local and (p_state := _hw.get_local_gpu_pause()).get("paused"):
        conflicts.append(f"{hname}: paused for desktop/gaming priority ({p_state.get('reason') or 'desktop'})")
        return None
    clean: list[dict[str, Any]] = []
    for g in (h.get("gpus") or []):
        gidx = int(g["index"])
        if is_local and colab_local_jobs and not allow_shared:
            conflicts.append(f"{hname}:gpu{gidx} occupied by colab_hub LOCAL job {', '.join(colab_local_jobs[:2])}")
            continue
        if lease := leased_map.get((hname, gidx)):
            conflicts.append(f"{hname}:gpu{gidx} reserved by {lease.get('owner')} ({lease.get('task')})")
            continue
        if is_local and any(tok in sess_claims for tok in (f"local:gpu{gidx}", f"gpu{gidx}", "local")):
            conflicts.append(f"{hname}:gpu{gidx} claimed in .rds/sessions.json")
            continue
        raw_util = g.get("util_pct")
        if (not allow_shared) and (
            float(g.get("used_vram_gb") or 0.0) > 1.5
            or (raw_util is not None and float(raw_util) > 25.0)
            or bool(g.get("active_apps"))
        ):
            conflicts.append(f"{hname}:gpu{gidx} busy (used={g.get('used_vram_gb')}GB, util={raw_util}%, apps={len(g.get('active_apps') or [])})")
            continue
        usable = _usable_vram(float(g["total_vram_gb"]), float(g["free_vram_gb"]), is_local=is_local, guard=guard)
        if usable < min_vram_gb:
            conflicts.append(f"{hname}:gpu{gidx} usable VRAM {usable} GB < required {min_vram_gb} GB")
            continue
        perf = g.get("perf") or estimate_gpu_perf(str(g.get("name") or ""))
        clean.append({
            "host": hname, "ssh": h.get("ssh", ""), "gpu_index": gidx, "name": g.get("name", "GPU"),
            "free_vram_gb": g.get("free_vram_gb"), "usable_vram_gb": usable,
            "fp16_tflops": perf.get("fp16_tflops"), "fp32_tflops": perf.get("fp32_tflops"), "hbm_gb_s": perf.get("hbm_gb_s"),
        })
    clean.sort(key=lambda x: (float(x.get("fp16_tflops") or 0.0), float(x.get("usable_vram_gb") or 0.0)), reverse=True)
    if len(clean) < gpus_needed:
        return None
    chosen = clean[:gpus_needed]
    q_pen = 2.0 * float(h.get("queued") or 0) if is_gh else 0.0
    score = sum(float(x.get("fp16_tflops") or 0.0) for x in chosen) + (50.0 if h.get("dedicated") else 0.0) - q_pen
    return (score, h, chosen, cpu_budget, (ram_cap, ram_snap))


def preflight_compute(
    *,
    min_vram_gb: float = 0.0, min_ram_gb: float = 0.0, min_cpu: int = 0, gpus_needed: int = 1,
    host: str = "auto", extra_hosts: list[str] | None = None, task: str = "", owner: str = "",
    ttl_min: int = 180, reserve: bool = False, allow_shared: bool = False,
    profile: dict[str, Any] | None = None, lease_path: Path | None = None, repo_root: Path | None = None,
    fleet_override: list[dict[str, Any]] | None = None, colab_hub_home: Path | None = None,
    now_ts: float | None = None, _locked: bool = False,
) -> dict[str, Any]:
    """Check real capacity (GPU + CPU cores + RAM) & active leases BEFORE launching; optionally reserve slot(s)."""
    want_host = (host or "auto").strip()
    fleet = fleet_override if fleet_override is not None else _probe_for_target(
        want_host, profile=profile, extra_hosts=extra_hosts, repo_root=repo_root
    )
    lpath, colab_jobs = lease_path or _default_lease_path(), _colab_hub_local_running(colab_hub_home=colab_hub_home, profile=profile)

    def _eval() -> dict[str, Any]:
        try:
            active_leases = load_leases(lease_path=lpath, now_ts=now_ts, strict=True)
        except CorruptLeaseStoreError as exc:
            return {"ok": False, "reservation_status": "corrupt_lease_store", "selected": [], "lease_ids": [], "conflicts": [str(exc)], "reason": str(exc)}
        leased_map = {(r.get("host"), r.get("gpu_index")): r for r in active_leases if r.get("gpu_index") is not None}
        sess_claims, eff_owner, conflicts, cands = _session_gpu_claims(repo_root), (owner or f"agent-{os.getpid()}").strip(), [], []
        for h in fleet:
            if _host_matches(h, want_host):
                cand = _score_host_candidate(
                    h, active_leases=active_leases, leased_map=leased_map, sess_claims=sess_claims,
                    colab_local_jobs=colab_jobs, eff_owner=eff_owner, min_vram_gb=min_vram_gb,
                    min_ram_gb=min_ram_gb, min_cpu=min_cpu, gpus_needed=gpus_needed,
                    allow_shared=allow_shared, conflicts=conflicts,
                )
                if cand is not None:
                    cands.append(cand)
        cands.sort(key=lambda x: x[0], reverse=True)
        if not cands:
            return {
                "ok": False, "reservation_status": "blocked", "selected": [], "lease_ids": [],
                "conflicts": conflicts, "reason": "no conflict-free compute slot meets requirements",
            }
        _, best_host, selected, h_cpu_cap, (h_ram_cap, h_ram_snap) = cands[0]
        lease_ids, is_gh = [], best_host.get("transport") == "gpuhub"
        if reserve and not is_gh:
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
        res_status = "reserved" if lease_ids else ("advisory_central_scheduler" if is_gh else "available")
        out: dict[str, Any] = {
            "ok": True, "reservation_status": res_status, "host": best_host.get("name"),
            "transport": best_host.get("transport"), "selected": selected, "lease_ids": lease_ids,
            "conflicts_avoided": conflicts, "reason": f"selected {len(selected)} clean slot(s) on {best_host.get('name')}",
        }
        if is_gh:
            cls_k, gbin = str(best_host.get("gpuhub_class") or ""), str(best_host.get("gpuctl_bin") or "gpuctl")
            hint = f'"{gbin}" run --gpus 0 --json -- <CMD>' if gpus_needed <= 0 else f'"{gbin}" run --gpus {gpus_needed} --class {cls_k} --json -- <CMD>'
            out["gpuhub"] = {"class": cls_k, "portal_url": best_host.get("portal_url", ""), "gpuctl_bin": gbin, "reserved_remotely": False, "dispatch_hint": hint}
        eff_prof = profile if isinstance(profile, dict) else _kprof.load_profile()
        if gpus_needed <= 0 and isinstance(eff_prof, dict):
            lrg = eff_prof.get("local_resource_guard") if isinstance(eff_prof.get("local_resource_guard"), dict) else {}
            co = str(lrg.get("cpu_offload") or "local").strip().lower()
            if co in ("colab_cpu", "colab_cpu_highmem"):
                tiers_s = "CPU_HIGHMEM,CPU" if co == "colab_cpu_highmem" else "CPU"
                out["cpu_offload"] = {
                    "target": co, "min_duration_sec": max(0, int(lrg.get("cpu_offload_min_sec", 120))),
                    "dispatch_hint": f"rds colab submit --gpus {tiers_s} --script <script.py> --out-dir <out_dir>",
                    "local_only_hint": "keep <30s pytest/verify/xelatex and multi-GB local-disk jobs local",
                }
        return out

    if _locked or not reserve:
        return _eval()
    with _compute_lock(lpath):
        return _eval()


def wait_for_compute(
    *,
    min_vram_gb: float = 0.0, min_ram_gb: float = 0.0, min_cpu: int = 0, gpus_needed: int = 1,
    host: str = "auto", extra_hosts: list[str] | None = None, task: str = "", owner: str = "",
    ttl_min: int = 180, wait_timeout_min: float = 60.0, poll_sec: float = 10.0, settle_sec: float = 3.0,
    allow_shared: bool = False, profile: dict[str, Any] | None = None, lease_path: Path | None = None,
    queue_path: Path | None = None, repo_root: Path | None = None, colab_hub_home: Path | None = None, fleet_fn: Any = None,
) -> dict[str, Any]:
    """Thundering-herd-proof FIFO wait queue: fail-fast on impossible capacity, promote head-of-line ticket."""
    lpath, qpath = lease_path or _default_lease_path(), queue_path or _default_queue_path(lease_path)
    eff_owner, want_host = (owner or f"agent-{os.getpid()}-{uuid.uuid4().hex[:4]}").strip(), (host or "auto").strip()
    get_fleet = (lambda: list(fleet_fn())) if fleet_fn is not None else (lambda: _probe_for_target(want_host, profile=profile, extra_hosts=extra_hosts, repo_root=repo_root))
    first_fleet = get_fleet()
    feasible, feas_err = check_hardware_feasibility(first_fleet, min_vram_gb=min_vram_gb, min_ram_gb=min_ram_gb, min_cpu=min_cpu, gpus_needed=gpus_needed, host=want_host)
    if not feasible:
        return {
            "ok": False, "error_code": "IMPOSSIBLE_HARDWARE_CAP", "selected": [], "lease_ids": [],
            "conflicts": [feas_err], "reason": f"impossible request rejected before queueing: {feas_err}",
        }
    deadline_ts = time.time() + max(0.01, float(wait_timeout_min)) * 60.0
    ticket_id, enqueued_once, waited_polls = f"q-{uuid.uuid4().hex[:8]}", False, 0
    base_kw = dict(allow_shared=allow_shared, lease_path=lpath, repo_root=repo_root, colab_hub_home=colab_hub_home, profile=profile, _locked=True)
    my_kw = dict(min_vram_gb=min_vram_gb, min_ram_gb=min_ram_gb, min_cpu=min_cpu, gpus_needed=gpus_needed, host=want_host, task=task, owner=eff_owner, ttl_min=ttl_min)

    def _timeout_err() -> dict[str, Any]:
        return {
            "ok": False, "error_code": "WAIT_TIMEOUT", "ticket_id": ticket_id, "selected": [], "lease_ids": [],
            "conflicts": [f"timed out after {wait_timeout_min} min waiting in FIFO queue"], "reason": "wait queue timeout", "waited_polls": waited_polls,
        }

    try:
        while True:
            cur_fleet, now, need_settle = (first_fleet if waited_polls == 0 else get_fleet()), time.time(), False
            with _compute_lock(lpath):
                queue = load_queue(queue_path=qpath, now_ts=now, prune=True)
                my_idx = next((i for i, t in enumerate(queue) if t.get("ticket_id") == ticket_id), -1)
                if enqueued_once and now >= deadline_ts:
                    if my_idx >= 0:
                        _save_raw_leases(qpath, [t for t in queue if t.get("ticket_id") != ticket_id])
                    return _timeout_err()
                if my_idx < 0:
                    if enqueued_once:
                        return {
                            "ok": False, "error_code": "CANCELLED", "ticket_id": ticket_id, "selected": [],
                            "lease_ids": [], "conflicts": ["queue ticket was cancelled or evicted before slot acquisition"],
                            "reason": "queue ticket cancelled", "waited_polls": waited_polls,
                        }
                    queue.append({
                        "ticket_id": ticket_id, "owner": eff_owner, "task": (task or "experiment").strip()[:120],
                        "host": want_host, "gpus": gpus_needed, "min_vram_gb": min_vram_gb, "min_ram_gb": min_ram_gb,
                        "min_cpu": min_cpu, "pid": os.getpid(), "enqueued_ts": now, "heartbeat_ts": now, "deadline_ts": deadline_ts,
                    })
                    my_idx, enqueued_once = len(queue) - 1, True
                else:
                    queue[my_idx]["heartbeat_ts"] = now
                earlier_can_run = any(
                    preflight_compute(
                        min_vram_gb=float(e.get("min_vram_gb") or 0.0), min_ram_gb=float(e.get("min_ram_gb") or 0.0),
                        min_cpu=int(e.get("min_cpu") or 0), gpus_needed=(int(e["gpus"]) if e.get("gpus") is not None else 1),
                        host=str(e.get("host") or "auto"), owner=str(e.get("owner") or ""), reserve=False, fleet_override=cur_fleet, **base_kw,
                    )["ok"]
                    for e in queue[:my_idx]
                )
                if not earlier_can_run and preflight_compute(reserve=False, fleet_override=cur_fleet, **my_kw, **base_kw)["ok"]:
                    if waited_polls > 0 and settle_sec > 0:
                        need_settle = True
                        _save_raw_leases(qpath, queue)
                    else:
                        res = preflight_compute(reserve=True, fleet_override=cur_fleet, **my_kw, **base_kw)
                        if res["ok"]:
                            _save_raw_leases(qpath, [t for t in queue if t.get("ticket_id") != ticket_id])
                            res["ticket_id"], res["waited_polls"] = ticket_id, waited_polls
                            return res
                _save_raw_leases(qpath, queue)
            if need_settle:
                time.sleep(min(float(settle_sec), max(0.0, deadline_ts - time.time())))
                settle_sec = 0.0
                continue
            if time.time() >= deadline_ts:
                cancel_ticket(ticket_id, queue_path=qpath, lease_path=lpath)
                return _timeout_err()
            waited_polls += 1
            time.sleep(min(max(0.02, float(poll_sec)), max(0.02, deadline_ts - time.time())))
    except KeyboardInterrupt:
        if enqueued_once:
            cancel_ticket(ticket_id, queue_path=qpath, lease_path=lpath)
        raise


def _main_fleet_subcommand(argv: list[str]) -> int:
    cmd, rest = argv[0], argv[1:]
    if cmd == "gpuhub":
        return _hw.cli_gpuhub(rest)
    if cmd == "fleet":
        ap = argparse.ArgumentParser(prog="rds resources fleet")
        ap.add_argument("--host", action="append", default=[])
        ap.add_argument("--no-local", action="store_true")
        ap.add_argument("--json", action="store_true")
        a = ap.parse_args(rest)
        fleet, leases = probe_fleet(extra_hosts=a.host, include_local=not a.no_local), load_leases()
        if a.json:
            print(json.dumps({"fleet": fleet, "leases": leases}, ensure_ascii=False, indent=2))
            return 0
        for h in fleet:
            st = "OK" if h.get("reachable") else f"UNREACHABLE ({h.get('error')})"
            print(f"[{h['name']}] {st} | CPU={h.get('cpu_logical')} RAM={h.get('ram_avail_gb')}/{h.get('ram_total_gb')}GB")
            for g in (h.get("gpus") or []):
                p = g.get("perf") or {}
                print(
                    f"  gpu{g['index']}: {g['name']} | free={g['free_vram_gb']}/{g['total_vram_gb']}GB "
                    f"util={g['util_pct']}% apps={len(g.get('active_apps') or [])} ~{p.get('fp16_tflops')}T FP16"
                )
        if leases:
            print(f"Active leases ({len(leases)}):")
            for l in leases:
                print(f"  {l['lease_id']} {l['host']}:gpu{l['gpu_index']} owner={l['owner']} task={l['task']} exp={l['expires_at']}")
        return 0
    if cmd == "preflight":
        ap = argparse.ArgumentParser(prog="rds resources preflight")
        for flag, kw in (
            ("--min-vram-gb", dict(type=float, default=0.0)), ("--min-ram-gb", dict(type=float, default=0.0)),
            ("--min-cpu", dict(type=int, default=0)), ("--gpus", dict(type=int, default=1)),
            ("--host", dict(default="auto")), ("--task", dict(default="")), ("--owner", dict(default="")),
            ("--ttl-min", dict(type=int, default=180)), ("--reserve", dict(action="store_true")),
            ("--wait", dict(action="store_true")), ("--wait-timeout-min", dict(type=float, default=60.0)),
            ("--poll-sec", dict(type=float, default=10.0)), ("--settle-sec", dict(type=float, default=3.0)),
            ("--allow-shared", dict(action="store_true")), ("--repo", dict(type=Path, default=None)),
            ("--json", dict(action="store_true")),
        ):
            ap.add_argument(flag, **kw)
        a = ap.parse_args(rest)
        common = dict(
            min_vram_gb=a.min_vram_gb, min_ram_gb=a.min_ram_gb, min_cpu=a.min_cpu, gpus_needed=a.gpus,
            host=a.host, task=a.task, owner=a.owner, ttl_min=a.ttl_min, allow_shared=a.allow_shared, repo_root=a.repo,
        )
        res = (
            wait_for_compute(wait_timeout_min=a.wait_timeout_min, poll_sec=a.poll_sec, settle_sec=a.settle_sec, **common)
            if a.wait else preflight_compute(reserve=a.reserve, **common)
        )
        if a.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            print(f"COMPUTE PREFLIGHT [{'PASS' if res['ok'] else 'BLOCKED'}] {res['reason']}")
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
    if cmd == "release":
        ap = argparse.ArgumentParser(prog="rds resources release")
        ap.add_argument("key")
        ap.add_argument("--json", action="store_true")
        a = ap.parse_args(rest)
        res = release_slot(a.key)
        print(json.dumps(res, ensure_ascii=False) if a.json else f"RELEASED {res['released']} lease(s) for {a.key}")
        return 0
    if cmd == "queue":
        ap = argparse.ArgumentParser(prog="rds resources queue")
        ap.add_argument("--cancel", default="")
        ap.add_argument("--json", action="store_true")
        a = ap.parse_args(rest)
        if a.cancel:
            res = cancel_ticket(a.cancel)
            print(json.dumps(res, ensure_ascii=False) if a.json else f"CANCELLED {res['cancelled']} ticket(s) for {a.cancel}")
            return 0
        q = load_queue()
        if a.json:
            print(json.dumps({"queue": q}, ensure_ascii=False, indent=2))
        else:
            print(f"COMPUTE QUEUE ({len(q)} waiting)")
            for i, t in enumerate(q, 1):
                print(f"  #{i} {t['ticket_id']} owner={t['owner']} host={t['host']} gpus={t['gpus']} vram>={t['min_vram_gb']}GB task={t['task']}")
        return 0
    ap = argparse.ArgumentParser(prog="rds resources leases")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(rest)
    leases = load_leases()
    print(json.dumps({"leases": leases}, ensure_ascii=False, indent=2) if a.json else f"ACTIVE LEASES: {len(leases)}")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Unified `rds resources` CLI entrypoint."""
    raw = list(sys.argv[1:] if argv is None else argv)
    if raw and raw[0] in ("fleet", "preflight", "release", "leases", "queue", "gpuhub"):
        return _main_fleet_subcommand(raw)
    return _hw.cli_resources_local(raw)


if __name__ == "__main__":
    raise SystemExit(main())
