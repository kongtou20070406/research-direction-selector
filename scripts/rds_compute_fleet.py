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
import datetime as _dt
import json
import os
import re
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

import rds_profile  # noqa: E402
import rds_resources  # noqa: E402
import sessions  # noqa: E402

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


def _default_lease_path() -> Path:
    custom = os.environ.get("RDS_COMPUTE_LEASE_FILE", "").strip()
    return Path(custom).expanduser() if custom else (Path.home() / ".cache" / "rds" / "compute_leases.json")


def _default_queue_path(lease_path: Path | None = None) -> Path:
    lp = lease_path or _default_lease_path()
    return lp.with_name("compute_queue.json")


@contextlib.contextmanager
def _compute_lock(lease_path: Path, *, timeout_sec: float = 10.0, stale_sec: float = 30.0):
    """Cross-platform kernel-atomic directory mutex protecting lease + queue critical sections."""
    lock_dir = lease_path.with_name(f"{lease_path.name}.lock")
    lock_dir.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + max(0.5, float(timeout_sec))
    acquired = False
    while time.monotonic() < deadline:
        try:
            os.mkdir(lock_dir)
            acquired = True
            break
        except FileExistsError:
            try:
                age = time.time() - lock_dir.stat().st_mtime
                owner_p = lock_dir / "owner.json"
                dead = False
                if owner_p.is_file():
                    meta = json.loads(owner_p.read_text(encoding="utf-8-sig"))
                    if meta.get("pid") and not _pid_alive(int(meta["pid"])):
                        dead = True
                if dead or age > stale_sec:
                    shutil.rmtree(lock_dir, ignore_errors=True)
                    continue
            except (OSError, ValueError):
                pass
            time.sleep(0.02)
    if not acquired:
        raise TimeoutError(f"timed out waiting for compute lock: {lock_dir}")
    try:
        try:
            (lock_dir / "owner.json").write_text(
                json.dumps({"pid": os.getpid(), "ts": time.time()}), encoding="utf-8"
            )
        except OSError:
            pass
        yield
    finally:
        shutil.rmtree(lock_dir, ignore_errors=True)


def _pid_alive(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return True
    if os.name == "nt":
        try:
            import ctypes
            k32 = ctypes.windll.kernel32
            h = k32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                return ctypes.GetLastError() == 5  # ERROR_ACCESS_DENIED => alive
            try:
                code = ctypes.c_ulong(0)
                if k32.GetExitCodeProcess(h, ctypes.byref(code)):
                    return int(code.value) == 259  # STILL_ACTIVE
                return True
            finally:
                k32.CloseHandle(h)
        except Exception:
            return True
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _load_raw_leases(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return [x for x in data if isinstance(x, dict)] if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _save_raw_leases(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
    tmp.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def load_leases(*, lease_path: Path | None = None, now_ts: float | None = None) -> list[dict[str, Any]]:
    """Return active non-expired compute leases (pruning expired TTLs and dead local PIDs)."""
    path = lease_path or _default_lease_path()
    now = time.time() if now_ts is None else now_ts
    raw = _load_raw_leases(path)
    alive: list[dict[str, Any]] = []
    changed = False
    for r in raw:
        exp = float(r.get("expires_ts") or 0.0)
        if exp <= now:
            changed = True
            continue
        if r.get("host") == "local" and r.get("pid") and not _pid_alive(int(r["pid"])):
            changed = True
            continue
        alive.append(r)
    if changed and path.is_file():
        try:
            _save_raw_leases(path, alive)
        except OSError:
            pass
    return alive


def reserve_slot(
    host: str,
    gpu_index: int | None,
    *,
    task: str = "",
    owner: str = "",
    vram_gb: float = 0.0,
    ttl_min: int = 180,
    pid: int | None = None,
    lease_path: Path | None = None,
    now_ts: float | None = None,
    _locked: bool = False,
) -> dict[str, Any]:
    """Atomically claim a `(host, gpu_index)` compute lease; fails closed on active conflict."""
    path = lease_path or _default_lease_path()

    def _do() -> dict[str, Any]:
        now = time.time() if now_ts is None else now_ts
        cur = load_leases(lease_path=path, now_ts=now)
        eff_owner = (owner or f"agent-{os.getpid()}").strip()
        conflicts: list[str] = []
        kept: list[dict[str, Any]] = []
        for r in cur:
            same_slot = (r.get("host") == host and r.get("gpu_index") == gpu_index)
            if same_slot and r.get("owner") != eff_owner:
                conflicts.append(
                    f"{host}:gpu{gpu_index} already reserved by {r.get('owner')} (task={r.get('task') or '-'}, expires {r.get('expires_at')})"
                )
                kept.append(r)
            elif not same_slot:
                kept.append(r)
        if conflicts:
            return {"ok": False, "conflicts": conflicts, "lease": None}
        exp_ts = now + max(1, int(ttl_min)) * 60.0
        lease = {
            "lease_id": f"lease-{uuid.uuid4().hex[:8]}",
            "host": host,
            "gpu_index": gpu_index,
            "owner": eff_owner,
            "task": (task or "experiment").strip()[:120],
            "vram_gb": round(float(vram_gb), 2),
            "pid": pid,
            "created_at": _dt.datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M:%S"),
            "expires_at": _dt.datetime.fromtimestamp(exp_ts).strftime("%Y-%m-%d %H:%M:%S"),
            "expires_ts": exp_ts,
        }
        kept.append(lease)
        _save_raw_leases(path, kept)
        return {"ok": True, "conflicts": [], "lease": lease}

    if _locked:
        return _do()
    with _compute_lock(path):
        return _do()


def release_slot(lease_id_or_owner: str, *, lease_path: Path | None = None) -> dict[str, Any]:
    path = lease_path or _default_lease_path()
    key = (lease_id_or_owner or "").strip()
    with _compute_lock(path):
        cur = load_leases(lease_path=path)
        kept = [r for r in cur if r.get("lease_id") != key and r.get("owner") != key]
        removed = len(cur) - len(kept)
        if removed > 0 or path.is_file():
            _save_raw_leases(path, kept)
    return {"ok": True, "released": removed, "key": key}


def load_queue(
    *,
    queue_path: Path | None = None,
    lease_path: Path | None = None,
    now_ts: float | None = None,
    stale_heartbeat_sec: float = 120.0,
) -> list[dict[str, Any]]:
    """Load FIFO wait queue, auto-evicting dead local PIDs, stale heartbeats, and expired deadlines."""
    qpath = queue_path or _default_queue_path(lease_path)
    now = time.time() if now_ts is None else now_ts
    raw = _load_raw_leases(qpath)
    alive: list[dict[str, Any]] = []
    changed = False
    for t in raw:
        dl = float(t.get("deadline_ts") or 0.0)
        hb = float(t.get("heartbeat_ts") or t.get("enqueued_ts") or 0.0)
        pid = t.get("pid")
        if (dl and dl <= now) or (hb and (now - hb) > stale_heartbeat_sec) or (pid and not _pid_alive(int(pid))):
            changed = True
            continue
        alive.append(t)
    alive.sort(key=lambda x: (float(x.get("enqueued_ts") or 0.0), str(x.get("ticket_id") or "")))
    if changed and qpath.is_file():
        try:
            _save_raw_leases(qpath, alive)
        except OSError:
            pass
    return alive


def cancel_ticket(ticket_id_or_owner: str, *, queue_path: Path | None = None, lease_path: Path | None = None) -> dict[str, Any]:
    lpath = lease_path or _default_lease_path()
    qpath = queue_path or _default_queue_path(lpath)
    key = (ticket_id_or_owner or "").strip()
    with _compute_lock(lpath):
        cur = load_queue(queue_path=qpath)
        kept = [t for t in cur if t.get("ticket_id") != key and t.get("owner") != key]
        removed = len(cur) - len(kept)
        if removed > 0 or qpath.is_file():
            _save_raw_leases(qpath, kept)
    return {"ok": True, "cancelled": removed, "key": key}


def _colab_hub_local_running(colab_hub_home: Path | None = None) -> list[str]:
    """Read-only check for active LOCAL jobs in ~/.colab-hub/hub.db to avoid colliding with colab_hub daemon."""
    if colab_hub_home is None and "PYTEST_CURRENT_TEST" in os.environ:
        return []
    base = colab_hub_home or Path(os.environ.get("COLAB_HUB_HOME") or (Path.home() / ".colab-hub"))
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
    gpus_needed: int = 1,
    host: str = "auto",
) -> tuple[bool, str]:
    """Fail-fast check: can ANY reachable host fit this job even when 100% idle? Prevents impossible queue deadlocks."""
    want_host = (host or "auto").strip()
    reasons: list[str] = []
    for h in fleet:
        hname = str(h.get("name") or "unknown")
        if want_host not in ("auto", "") and hname != want_host and str(h.get("ssh") or "") != want_host:
            continue
        if not h.get("reachable"):
            reasons.append(f"{hname}: unreachable")
            continue
        ram_tot = h.get("ram_total_gb")
        if min_ram_gb > 0 and ram_tot is not None and float(ram_tot) < min_ram_gb:
            reasons.append(f"{hname}: total RAM {ram_tot} GB < {min_ram_gb} GB")
            continue
        if gpus_needed <= 0:
            return True, ""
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
                    util = float(parts[6]) if parts[6].replace(".", "", 1).isdigit() else 0.0
                    raw_gpus.append({
                        "index": idx,
                        "uuid": uuid_s,
                        "name": name,
                        "total_vram_gb": tot,
                        "used_vram_gb": used,
                        "free_vram_gb": free,
                        "util_pct": round(util, 1),
                        "perf": estimate_gpu_perf(name),
                        "active_apps": [],
                    })
                except ValueError:
                    continue
        elif s.startswith("APP="):
            parts = [p.strip() for p in s.split("=", 1)[1].split(",")]
            if len(parts) >= 3:
                try:
                    apps_by_uuid.setdefault(parts[0], []).append({
                        "pid": int(parts[1]),
                        "used_vram_gb": round(float(parts[2]) / 1024.0, 2),
                    })
                except ValueError:
                    continue

    for g in raw_gpus:
        g["active_apps"] = apps_by_uuid.get(g.get("uuid", ""), [])
        g.pop("uuid", None)
    return raw_gpus, cpu_cores, load_1m, ram_total_gb, ram_avail_gb


def probe_local_host(*, runner=subprocess.run) -> dict[str, Any]:
    """Probe local CPU/RAM and live per-GPU VRAM, utilization, and active compute processes."""
    res = rds_resources.probe_machine_resources()
    guard = rds_resources.compute_resource_guard(res)
    lines: list[str] = []
    if shutil.which("nvidia-smi"):
        try:
            p1 = runner(
                ["nvidia-smi", "--query-gpu=index,uuid,name,memory.total,memory.used,memory.free,utilization.gpu", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=5, check=False,
            )
            if p1.returncode == 0:
                lines.extend(f"GPU={ln}" for ln in (p1.stdout or "").splitlines() if ln.strip())
            p2 = runner(
                ["nvidia-smi", "--query-compute-apps=gpu_uuid,pid,used_memory", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=5, check=False,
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
    runner=subprocess.run,
) -> list[dict[str, Any]]:
    """Concurrently probe local machine + configured/explicit SSH compute hosts."""
    ssh_cfgs = configured_ssh_hosts(profile=profile, extra_hosts=extra_hosts)
    results: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(6, len(ssh_cfgs) + 1))) as ex:
        futs = []
        if include_local:
            futs.append(ex.submit(probe_local_host, runner=runner))
        for cfg in ssh_cfgs:
            futs.append(ex.submit(probe_ssh_host, cfg, runner=runner))
        for f in futs:
            results.append(f.result())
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
    """Check real capacity & active leases BEFORE launching an experiment; optionally reserve winning slot(s)."""
    want_host = (host or "auto").strip()
    if fleet_override is not None:
        fleet = fleet_override
    else:
        inc_local = want_host in ("auto", "local")
        ex_hosts = list(extra_hosts or [])
        if want_host not in ("auto", "local"):
            ex_hosts.append(want_host)
        fleet = probe_fleet(profile=profile, extra_hosts=ex_hosts, include_local=inc_local)

    lpath = lease_path or _default_lease_path()
    colab_local_jobs = _colab_hub_local_running(colab_hub_home=colab_hub_home)

    def _eval_and_reserve() -> dict[str, Any]:
        active_leases = load_leases(lease_path=lpath, now_ts=now_ts)
        leased_map = {(r.get("host"), r.get("gpu_index")): r for r in active_leases}
        sess_claims = _session_gpu_claims(repo_root)
        eff_owner = (owner or f"agent-{os.getpid()}").strip()

        conflicts: list[str] = []
        host_candidates: list[tuple[float, dict[str, Any], list[dict[str, Any]]]] = []

        for h in fleet:
            hname = str(h.get("name") or "unknown")
            if want_host not in ("auto", "") and hname != want_host and str(h.get("ssh") or "") != want_host:
                continue
            if not h.get("reachable"):
                conflicts.append(f"{hname}: unreachable ({h.get('error') or 'ssh failed'})")
                continue
            ram_avail = h.get("ram_avail_gb")
            if min_ram_gb > 0 and ram_avail is not None and float(ram_avail) < min_ram_gb:
                conflicts.append(f"{hname}: free RAM {ram_avail} GB < required {min_ram_gb} GB")
                continue

            if gpus_needed <= 0:
                cpu = int(h.get("cpu_logical") or 0)
                load = float(h.get("load_1m") or 0.0)
                if cpu > 0 and load >= cpu * 0.85:
                    conflicts.append(f"{hname}: CPU saturated (load {load}/{cpu})")
                    continue
                score = float(cpu) - load + (10.0 if h.get("dedicated") else 0.0)
                host_candidates.append((score, h, [{"host": hname, "gpu_index": None, "name": "CPU", "usable_vram_gb": 0.0, "fp16_tflops": 0.0}]))
                continue

            guard = h.get("guard") or {}
            is_local = (hname == "local" and not h.get("dedicated"))
            min_free_res = float(guard.get("min_free_vram_gb", 6.0)) if is_local else 1.0
            vram_frac = float(guard.get("vram_fraction", 0.50)) if is_local else 0.95

            clean_gpus: list[dict[str, Any]] = []
            for g in (h.get("gpus") or []):
                gidx = int(g["index"])
                if is_local and colab_local_jobs and not allow_shared:
                    conflicts.append(f"{hname}:gpu{gidx} occupied by colab_hub LOCAL job {', '.join(colab_local_jobs[:2])}")
                    continue
                lease = leased_map.get((hname, gidx))
                if lease and lease.get("owner") != eff_owner:
                    conflicts.append(f"{hname}:gpu{gidx} reserved by {lease.get('owner')} ({lease.get('task')})")
                    continue
                if is_local and any(tok in sess_claims for tok in (f"local:gpu{gidx}", f"gpu{gidx}", "local", "rtx5090")):
                    conflicts.append(f"{hname}:gpu{gidx} claimed in .rds/sessions.json")
                    continue
                foreign_busy = (not allow_shared) and (
                    float(g.get("used_vram_gb") or 0.0) > 1.5
                    or float(g.get("util_pct") or 0.0) > 25.0
                    or bool(g.get("active_apps"))
                )
                if foreign_busy:
                    conflicts.append(
                        f"{hname}:gpu{gidx} busy (used={g.get('used_vram_gb')}GB, util={g.get('util_pct')}%, apps={len(g.get('active_apps') or [])})"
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
                score = sum(float(x.get("fp16_tflops") or 0.0) for x in chosen) + (50.0 if h.get("dedicated") else 0.0)
                host_candidates.append((score, h, chosen))

        host_candidates.sort(key=lambda x: x[0], reverse=True)
        if not host_candidates:
            return {
                "ok": False,
                "selected": [],
                "lease_ids": [],
                "conflicts": conflicts,
                "reason": "no conflict-free compute slot meets requirements",
            }

        _, best_host, selected = host_candidates[0]
        lease_ids: list[str] = []
        if reserve:
            for slot in selected:
                rres = reserve_slot(
                    slot["host"],
                    slot["gpu_index"],
                    task=task,
                    owner=eff_owner,
                    vram_gb=min_vram_gb or float(slot.get("usable_vram_gb") or 0.0),
                    ttl_min=ttl_min,
                    pid=os.getpid() if slot["host"] == "local" else None,
                    lease_path=lpath,
                    now_ts=now_ts,
                    _locked=True,
                )
                if not rres["ok"]:
                    return {"ok": False, "selected": [], "lease_ids": lease_ids, "conflicts": conflicts + rres["conflicts"], "reason": "race conflict during reservation"}
                lease_ids.append(rres["lease"]["lease_id"])
        return {
            "ok": True,
            "host": best_host.get("name"),
            "transport": best_host.get("transport"),
            "selected": selected,
            "lease_ids": lease_ids,
            "conflicts_avoided": conflicts,
            "reason": f"selected {len(selected)} clean slot(s) on {best_host.get('name')}",
        }

    if _locked or not reserve:
        return _eval_and_reserve()
    with _compute_lock(lpath):
        return _eval_and_reserve()


def wait_for_compute(
    *,
    min_vram_gb: float = 0.0,
    min_ram_gb: float = 0.0,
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
    """Thundering-herd-proof FIFO wait queue: fail-fast on impossible VRAM, promote only head-of-line eligible ticket."""
    lpath = lease_path or _default_lease_path()
    qpath = queue_path or _default_queue_path(lpath)
    eff_owner = (owner or f"agent-{os.getpid()}-{uuid.uuid4().hex[:4]}").strip()
    want_host = (host or "auto").strip()

    def _get_fleet() -> list[dict[str, Any]]:
        if fleet_fn is not None:
            return list(fleet_fn())
        inc_local = want_host in ("auto", "local")
        ex_hosts = list(extra_hosts or [])
        if want_host not in ("auto", "local"):
            ex_hosts.append(want_host)
        return probe_fleet(profile=profile, extra_hosts=ex_hosts, include_local=inc_local)

    # 1. Fail-fast BEFORE enqueueing if no reachable host can EVER fit this job even when idle
    first_fleet = _get_fleet()
    feasible, feas_err = check_hardware_feasibility(
        first_fleet, min_vram_gb=min_vram_gb, min_ram_gb=min_ram_gb, gpus_needed=gpus_needed, host=want_host
    )
    if not feasible:
        return {
            "ok": False,
            "error_code": "IMPOSSIBLE_HARDWARE_CAP",
            "selected": [],
            "lease_ids": [],
            "conflicts": [feas_err],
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
            with _compute_lock(lpath):
                queue = load_queue(queue_path=qpath, now_ts=now)
                my_idx = next((i for i, t in enumerate(queue) if t.get("ticket_id") == ticket_id), -1)
                if my_idx < 0:
                    ticket = {
                        "ticket_id": ticket_id,
                        "owner": eff_owner,
                        "task": (task or "experiment").strip()[:120],
                        "host": want_host,
                        "gpus": gpus_needed,
                        "min_vram_gb": min_vram_gb,
                        "min_ram_gb": min_ram_gb,
                        "pid": os.getpid(),
                        "enqueued_ts": now,
                        "heartbeat_ts": now,
                        "deadline_ts": deadline_ts,
                    }
                    queue.append(ticket)
                    my_idx = len(queue) - 1
                    enqueued_once = True
                else:
                    queue[my_idx]["heartbeat_ts"] = now

                # Check whether any earlier ticket ahead of us can already take a slot; if so, yield FIFO priority!
                earlier_can_run = False
                for earlier in queue[:my_idx]:
                    chk_e = preflight_compute(
                        min_vram_gb=float(earlier.get("min_vram_gb") or 0.0),
                        min_ram_gb=float(earlier.get("min_ram_gb") or 0.0),
                        gpus_needed=int(earlier.get("gpus") or 1),
                        host=str(earlier.get("host") or "auto"),
                        owner=str(earlier.get("owner") or ""),
                        reserve=False,
                        allow_shared=allow_shared,
                        lease_path=lpath,
                        repo_root=repo_root,
                        fleet_override=cur_fleet,
                        colab_hub_home=colab_hub_home,
                        _locked=True,
                    )
                    if chk_e["ok"]:
                        earlier_can_run = True
                        break

                if not earlier_can_run:
                    probe_ok = preflight_compute(
                        min_vram_gb=min_vram_gb, min_ram_gb=min_ram_gb, gpus_needed=gpus_needed,
                        host=want_host, task=task, owner=eff_owner, ttl_min=ttl_min,
                        reserve=False, allow_shared=allow_shared, lease_path=lpath,
                        repo_root=repo_root, fleet_override=cur_fleet, colab_hub_home=colab_hub_home,
                        _locked=True,
                    )
                    if probe_ok["ok"]:
                        if waited_polls > 0 and settle_sec > 0:
                            # Release lock briefly to let CUDA teardown finish, then re-verify atomically
                            _save_raw_leases(qpath, queue)
                        else:
                            res = preflight_compute(
                                min_vram_gb=min_vram_gb, min_ram_gb=min_ram_gb, gpus_needed=gpus_needed,
                                host=want_host, task=task, owner=eff_owner, ttl_min=ttl_min,
                                reserve=True, allow_shared=allow_shared, lease_path=lpath,
                                repo_root=repo_root, fleet_override=cur_fleet, colab_hub_home=colab_hub_home,
                                _locked=True,
                            )
                            if res["ok"]:
                                queue = [t for t in queue if t.get("ticket_id") != ticket_id]
                                _save_raw_leases(qpath, queue)
                                res["ticket_id"] = ticket_id
                                res["waited_polls"] = waited_polls
                                return res
                _save_raw_leases(qpath, queue)

            if waited_polls > 0 and settle_sec > 0:
                time.sleep(min(float(settle_sec), max(0.0, deadline_ts - time.time())))
                settle_sec = 0.0
                continue
            if time.time() >= deadline_ts:
                cancel_ticket(ticket_id, queue_path=qpath, lease_path=lpath)
                return {
                    "ok": False,
                    "error_code": "WAIT_TIMEOUT",
                    "ticket_id": ticket_id,
                    "selected": [],
                    "lease_ids": [],
                    "conflicts": [f"timed out after {wait_timeout_min} min waiting in FIFO queue"],
                    "reason": "wait queue timeout",
                }
            waited_polls += 1
            time.sleep(min(max(0.02, float(poll_sec)), max(0.02, deadline_ts - time.time())))
    except KeyboardInterrupt:
        if enqueued_once:
            cancel_ticket(ticket_id, queue_path=qpath, lease_path=lpath)
        raise

