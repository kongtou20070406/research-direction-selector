"""Atomic cross-process + cross-thread compute lease and FIFO queue storage (stdlib-only)."""

from __future__ import annotations

import contextlib
import datetime as _dt
import json
import os
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Any

_PROCESS_LOCKS_GUARD = threading.Lock()
_PROCESS_LOCKS: dict[str, threading.Lock] = {}


def _thread_lock_for(path: Path) -> threading.Lock:
    key = str(path.expanduser().resolve()).lower() if os.name == "nt" else str(path.expanduser().resolve())
    with _PROCESS_LOCKS_GUARD:
        lk = _PROCESS_LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            _PROCESS_LOCKS[key] = lk
        return lk


def _default_lease_path() -> Path:
    custom = os.environ.get("RDS_COMPUTE_LEASE_FILE", "").strip()
    return Path(custom).expanduser() if custom else (Path.home() / ".cache" / "rds" / "compute_leases.json")


def _default_queue_path(lease_path: Path | None = None) -> Path:
    lp = lease_path or _default_lease_path()
    return lp.with_name("compute_queue.json")


def _pid_alive(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return True
    if os.name == "nt":
        try:
            import ctypes

            k32 = ctypes.windll.kernel32
            h = k32.OpenProcess(0x1000, False, int(pid))
            if not h:
                return ctypes.GetLastError() == 5
            try:
                code = ctypes.c_ulong(0)
                if k32.GetExitCodeProcess(h, ctypes.byref(code)):
                    return int(code.value) == 259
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


class CorruptLeaseStoreError(RuntimeError):
    """Raised when an existing compute lease or queue JSON file cannot be parsed cleanly."""


@contextlib.contextmanager
def _compute_lock(lease_path: Path, *, timeout_sec: float = 10.0, stale_sec: float = 30.0):
    """Cross-platform mutex: in-process thread lock + OS file lock (msvcrt/flock) with zero directory-delete ABA."""
    lock_file = lease_path.with_name(f"{lease_path.name}.lock")
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    tlock = _thread_lock_for(lock_file)
    deadline = time.monotonic() + max(0.5, float(timeout_sec))
    if not tlock.acquire(timeout=max(0.5, float(timeout_sec))):
        raise TimeoutError(f"timed out waiting for in-process compute lock: {lock_file}")
    fh = None
    locked = False
    try:
        if lock_file.is_dir():
            shutil.rmtree(lock_file, ignore_errors=True)
        fh = open(lock_file, "a+b")
        while True:
            try:
                if os.name == "nt":
                    import msvcrt

                    fh.seek(0, os.SEEK_END)
                    if fh.tell() == 0:
                        fh.write(b"\0")
                        fh.flush()
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"timed out waiting for compute lock: {lock_file}")
                time.sleep(0.02)
        yield
    finally:
        if locked and fh is not None:
            try:
                if os.name == "nt":
                    import msvcrt

                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        if fh is not None:
            try:
                fh.close()
            except OSError:
                pass
        tlock.release()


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
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
    tmp.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def load_leases(
    *, lease_path: Path | None = None, now_ts: float | None = None, prune: bool = False, strict: bool = False
) -> list[dict[str, Any]]:
    """Return active non-expired compute leases (pure read unless caller holds lock and passes `prune=True`)."""
    path = lease_path or _default_lease_path()
    now = time.time() if now_ts is None else now_ts
    raw = _load_raw_leases(path, strict=strict)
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
    if prune and changed and path.is_file():
        try:
            _save_raw_leases(path, alive)
        except OSError:
            pass
    return alive


def host_reserved_compute(leases: list[dict[str, Any]], host: str) -> tuple[int, float]:
    """Return `(reserved_cpu_cores, reserved_ram_gb)` summed across all active leases on `host`."""
    cpu_sum = 0
    ram_sum = 0.0
    for r in leases:
        if r.get("host") == host:
            cpu_sum += max(0, int(r.get("cpu_cores") or 0))
            ram_sum += max(0.0, float(r.get("ram_gb") or 0.0))
    return cpu_sum, round(ram_sum, 2)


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
            if r.get("lease_id") == lease_id:
                existing_pid = r.get("pid")
                if existing_pid and int(existing_pid) != int(pid) and _pid_alive(int(existing_pid)) and not force:
                    return {"ok": False, "lease_id": lease_id, "pid": int(pid), "error": f"lease already bound to live pid {existing_pid}"}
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
        req_cpu = max(0, int(cpu_cores))
        req_ram = max(0.0, float(ram_gb))
        is_additive_cpu = (gpu_index is None) and (req_cpu > 0 or req_ram > 0.0 or host_cpu_cap is not None or host_ram_cap_gb is not None)
        conflicts: list[str] = []
        kept: list[dict[str, Any]] = []
        renew_matched = False
        for r in cur:
            if renew_lease_id and r.get("lease_id") == renew_lease_id:
                if r.get("owner") == eff_owner and r.get("host") == host and r.get("gpu_index") == gpu_index:
                    renew_matched = True
                    continue
                conflicts.append(
                    f"renew_lease_id {renew_lease_id!r} belongs to {r.get('owner')} on {r.get('host')}:gpu{r.get('gpu_index')}, not {eff_owner} on {host}:gpu{gpu_index}"
                )
                kept.append(r)
                continue
            same_slot = (r.get("host") == host and r.get("gpu_index") == gpu_index)
            if not is_additive_cpu and same_slot:
                if r.get("owner") != eff_owner:
                    conflicts.append(
                        f"{host}:gpu{gpu_index} already reserved by {r.get('owner')} (task={r.get('task') or '-'}, expires {r.get('expires_at')})"
                    )
                else:
                    conflicts.append(
                        f"{host}:gpu{gpu_index} already held by same owner {eff_owner} (lease={r.get('lease_id')}); pass renew_lease_id to renew"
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
        lease = {
            "lease_id": renew_lease_id or f"lease-{uuid.uuid4().hex[:8]}",
            "host": host,
            "gpu_index": gpu_index,
            "owner": eff_owner,
            "task": (task or "experiment").strip()[:120],
            "vram_gb": round(float(vram_gb), 2),
            "cpu_cores": req_cpu,
            "ram_gb": round(req_ram, 2),
            "pid": pid,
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
    path = lease_path or _default_lease_path()
    key = (lease_id_or_owner or "").strip()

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
    *,
    queue_path: Path | None = None,
    lease_path: Path | None = None,
    now_ts: float | None = None,
    stale_heartbeat_sec: float = 120.0,
    prune: bool = False,
) -> list[dict[str, Any]]:
    """Load FIFO wait queue, filtering dead local PIDs, stale heartbeats, and expired deadlines (pure read unless `prune=True`)."""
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
    if prune and changed and qpath.is_file():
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
        cur = load_queue(queue_path=qpath, prune=True)
        kept = [t for t in cur if t.get("ticket_id") != key and t.get("owner") != key]
        removed = len(cur) - len(kept)
        if removed > 0 or qpath.is_file():
            _save_raw_leases(qpath, kept)
    return {"ok": True, "cancelled": removed, "key": key}
