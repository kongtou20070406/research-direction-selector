"""Local hardware probes, desktop guardrails, local GPU leases, and shared OS/SQLite helpers."""
from __future__ import annotations
import argparse, contextlib, ctypes, datetime as _dt, json, os, platform, shutil, sqlite3, subprocess, sys, tempfile, time, uuid
from pathlib import Path
from typing import Any, Iterator
from rds.compute import proofline as _pl
from rds.kernel import fs as _kfs, profile as _kprof
sys.dont_write_bytecode = True
PROOFLINE_FIELDS, _probe_proofline_module = _pl.PROOFLINE_FIELDS, _pl._probe_proofline_module
candidate_proofline_roots, load_proofline, proofline_gpu_for_tier = _pl.candidate_proofline_roots, _pl.load_proofline, _pl.proofline_gpu_for_tier
REPO_ROOT, WIN_NO_WINDOW = Path(__file__).resolve().parents[2], ({"creationflags": _kfs.WIN_NO_WINDOW} if os.name == "nt" else {})
_THREAD_ENV_KEYS = ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS", "NUMEXPR_NUM_THREADS", "TORCH_NUM_THREADS", "RDS_MAX_CPU_THREADS")
_load_profile_mod = lambda: _kprof
def _safe_call(fn: Any, arg: Any, default: Any) -> Any:
    with contextlib.suppress(Exception):
        return fn(arg)
    return default
_load_storage_guard = lambda profile: _safe_call(_kfs.resolve_storage_guard, profile, {})
format_storage_summary = lambda storage: _safe_call(_kfs.format_storage_summary, storage, "")
def open_wal_db(db_path: Path, *, timeout: float = 10.0, foreign_keys: bool = True) -> sqlite3.Connection:
    (p := Path(db_path)).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), timeout=timeout, isolation_level=None)
    conn.row_factory = sqlite3.Row
    [conn.execute(f"PRAGMA {pr}") for pr in ("journal_mode = WAL", f"busy_timeout = {int(max(1.0, timeout) * 1000)}", *(["foreign_keys = ON"] if foreign_keys else []))]
    return conn
def notify_windows(title: str, body: str, *, blocking: bool = True, timeout: int = 15, skip_in_pytest: bool = False) -> bool:
    if os.name != "nt" or sys.platform != "win32" or (skip_in_pytest and os.environ.get("PYTEST_CURRENT_TEST")) or os.environ.get("RDS_TOAST_NOTIFY", "").strip() != "1":
        return False
    esc = lambda t: str(t).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("'", "''")
    ps = (
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null;"
        "$x = New-Object Windows.Data.Xml.Dom.XmlDocument;"
        f"$x.LoadXml('<toast><visual><binding template=\"ToastGeneric\"><text>{esc(title)}</text><text>{esc(body)}</text></binding></visual></toast>');"
        "$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe';"
        "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show([Windows.UI.Notifications.ToastNotification]::new($x))"
    )
    cmd = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps]
    with contextlib.suppress(OSError, subprocess.TimeoutExpired):
        subprocess.run(cmd, capture_output=True, timeout=timeout, check=False, **WIN_NO_WINDOW) if blocking else subprocess.Popen(
            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **WIN_NO_WINDOW,
        )
        return True
    return False
def _smi_query(fields: str, *, timeout: int = 4, runner=None, exe: str = "nvidia-smi") -> list[str]:
    extra = WIN_NO_WINDOW if (os.name == "nt" and (runner is None or runner is subprocess.run)) else {}
    res = (runner or subprocess.run)([exe, f"--query-gpu={fields}", "--format=csv,noheader,nounits"],
                                     capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, check=False, **extra)
    return [ln.strip() for ln in (res.stdout or "").splitlines() if ln.strip()] if res.returncode == 0 else []
def probe_local_gpu(*, fixture_env: str = "COLAB_HUB_LOCAL_GPU_JSON_FILE", runner=None) -> dict[str, Any] | None:
    if fixture_env and (fixture := os.environ.get(fixture_env)):
        raw = Path(fixture).read_text(encoding="utf-8-sig").strip()
        return json.loads(raw) if raw and raw != "null" else None
    fields = "name,utilization.gpu,utilization.memory,memory.used,memory.free,memory.total,temperature.gpu"
    with contextlib.suppress(OSError, ValueError, subprocess.TimeoutExpired):
        lns = _smi_query(fields, timeout=5, runner=runner)
        if lns and len(p := [x.strip() for x in lns[0].split(",")]) >= 7:
            return {"name": p[0], **{k: float(v) for k, v in zip(("gpu_util", "mem_util", "mem_used_mib", "free_mib", "mem_total_mib", "temp_c"), p[1:7])}}
    return None
def _probe_ram_gb() -> tuple[float, float]:
    if os.name == "nt":
        uls = ("ullTotalPhys", "ullAvailPhys", "ullTotalPageFile", "ullAvailPageFile", "ullTotalVirtual", "ullAvailVirtual", "ullAvailExtendedVirtual")
        class _MS(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong), *((n, ctypes.c_ulonglong) for n in uls)]
        st = _MS(dwLength=ctypes.sizeof(_MS))
        with contextlib.suppress(Exception):
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
                return round(st.ullTotalPhys / 1024.0**3, 2), round(st.ullAvailPhys / 1024.0**3, 2)
    elif sys.platform == "darwin":
        with contextlib.suppress(Exception):
            tot = round(int(subprocess.check_output(["sysctl", "-n", "hw.memsize"], text=True, timeout=3).strip()) / 1024.0**3, 2)
            return tot, round(tot * 0.5, 2)
    elif (mf := Path("/proc/meminfo")).is_file():
        vals = {
            p[0].rstrip(":"): int(p[1])
            for ln in mf.read_text(encoding="utf-8", errors="replace").splitlines()
            if len(p := ln.split()) >= 2 and p[0].rstrip(":") in ("MemTotal", "MemAvailable") and p[1].isdigit()
        }
        if "MemTotal" in vals:
            return round(vals["MemTotal"] / 1024.0**2, 2), round(vals.get("MemAvailable", vals["MemTotal"] // 2) / 1024.0**2, 2)
    return 0.0, 0.0
def _probe_gpu() -> dict[str, Any]:
    if smi := shutil.which("nvidia-smi"):
        with contextlib.suppress(Exception):
            per_gpu = []
            for ln in _smi_query("name,memory.total", timeout=4, exe=smi):
                nm, _, mib_s = ln.rpartition(",")
                with contextlib.suppress(ValueError):
                    per_gpu.append((nm.strip(), round(float(mib_s.strip()) / 1024.0, 2)))
            if per_gpu:
                vs = [v for _, v in per_gpu]
                return {"vendor": "nvidia", "backend": "cuda", "name": per_gpu[0][0], "vram_gb": min(vs), "max_vram_gb": max(vs), "per_gpu_vram_gb": vs, "count": len(per_gpu)}
    if sys.platform == "darwin" and platform.machine().lower() in ("arm64", "aarch64"):
        return {"vendor": "apple", "backend": "mps", "name": "Apple Silicon Unified", "vram_gb": _probe_ram_gb()[0], "count": 1, "unified": True, "mps_fleet_supported": False}
    return {"vendor": "none", "backend": "cpu", "name": "none", "vram_gb": 0.0, "count": 0}
def probe_machine_resources() -> dict[str, Any]:
    tot_ram, avail_ram = _probe_ram_gb()
    os_n, cpu = ("windows" if os.name == "nt" else ("macos" if sys.platform == "darwin" else "linux")), max(1, int(os.cpu_count() or 4))
    return {"os": os_n, "arch": platform.machine() or "unknown", "cpu_logical": cpu, "ram_total_gb": tot_ram, "ram_avail_gb": avail_ram, "gpu": _probe_gpu()}
def compute_resource_guard(
    resources: dict[str, Any], *, max_cpu_fraction: float = 0.50, min_free_cores: int = 4,
    max_vram_fraction: float | None = None, min_free_vram_gb: float | None = None, min_free_ram_gb: float = 4.0,
) -> dict[str, Any]:
    os_name = str(resources.get("os") or ("windows" if os.name == "nt" else "linux")).lower()
    is_win, cpu = (os_name == "windows"), max(1, int(resources.get("cpu_logical") or 4))
    frac_t = max(1, int(cpu * max(0.10, min(1.0, float(max_cpu_fraction)))))
    max_t = max(1, min(frac_t, cpu - int(min_free_cores))) if cpu > min_free_cores else max(1, cpu // 2)
    ram_tot = float(resources.get("ram_total_gb") or 0.0)
    res_ram = round(max(float(min_free_ram_gb), ram_tot * 0.25), 1) if ram_tot > 0 else float(min_free_ram_gb)
    max_ram = round(max(2.0, ram_tot - res_ram), 1) if ram_tot > res_ram else 0.0
    gpu = resources.get("gpu") if isinstance(resources.get("gpu"), dict) else {}
    vram_gb = float(gpu.get("vram_gb") or 0.0)
    eff_vf = float(max_vram_fraction) if max_vram_fraction is not None else (0.50 if is_win else 0.75)
    eff_fv = float(min_free_vram_gb) if min_free_vram_gb is not None else (6.0 if is_win else 4.0)
    vfrac = round(max(0.10, min(eff_vf, (vram_gb - eff_fv) / vram_gb if vram_gb > eff_fv else min(eff_vf, 0.50))), 4) if vram_gb > 0 else round(eff_vf, 4)
    env_ov = {**{k: str(max_t) for k in _THREAD_ENV_KEYS}, "RDS_LOCAL_VRAM_FRACTION": str(vfrac), "RDS_LOCAL_VRAM_MIN_FREE_GB": str(eff_fv), "RDS_MIN_FREE_RAM_GB": str(res_ram)}
    return {
        "os": os_name, "cpu_logical": cpu, "max_cpu_threads": max_t, "process_priority": "below_normal",
        "ram_total_gb": ram_tot, "min_free_ram_gb": res_ram, "max_ram_gb": max_ram, "gpu_name": str(gpu.get("name") or "none"),
        "gpu_vram_gb": vram_gb, "vram_fraction": vfrac, "min_free_vram_gb": eff_fv, "wddm_protection": is_win and vram_gb > 0, "env_overrides": env_ov,
    }
def resolve_active_guard(profile: dict[str, Any] | None = None, *, include_storage: bool = True) -> dict[str, Any]:
    res, raw_c = probe_machine_resources(), ((profile or {}).get("local_resource_guard") if isinstance(profile, dict) else None)
    cfg = raw_c if isinstance(raw_c, dict) else {}
    guard = compute_resource_guard(
        res, max_cpu_fraction=float(cfg.get("max_cpu_fraction", 0.50)), min_free_cores=int(cfg.get("min_free_cores", 4)),
        max_vram_fraction=float(cfg["max_vram_fraction"]) if "max_vram_fraction" in cfg else None,
        min_free_vram_gb=float(cfg["min_free_vram_gb"]) if "min_free_vram_gb" in cfg else None, min_free_ram_gb=float(cfg.get("min_free_ram_gb", 4.0)),
    )
    if "max_cpu_threads" in cfg and int(cfg["max_cpu_threads"]) > 0:
        guard["max_cpu_threads"] = capped = min(int(cfg["max_cpu_threads"]), res["cpu_logical"])
        guard["env_overrides"].update({k: str(capped) for k in _THREAD_ENV_KEYS})
    off = str(cfg.get("cpu_offload") or "local").strip().lower()
    guard["cpu_offload"] = off if off in ("local", "colab_cpu", "colab_cpu_highmem", "gpuhub") else "local"
    guard["cpu_offload_min_sec"] = max(0, int(cfg.get("cpu_offload_min_sec", 120)))
    guard["cpu_offload_hint"] = {
        "colab_cpu_highmem": "rds colab submit --gpus CPU_HIGHMEM,CPU --script <script.py> --out-dir <out_dir>",
        "colab_cpu": "rds colab submit --gpus CPU --script <script.py> --out-dir <out_dir>", "gpuhub": "gpuctl run --gpus 0 --json -- <CMD>",
    }.get(guard["cpu_offload"], "")
    out: dict[str, Any] = {"resources": res, "guard": guard}
    if include_storage:
        out["storage"] = st = _load_storage_guard(profile)
        guard["env_overrides"].update(st["env_overrides"]) if (isinstance(st, dict) and isinstance(st.get("env_overrides"), dict)) else None
    return out
def format_guard_summary(res: dict[str, Any], guard: dict[str, Any]) -> str:
    del res
    vf, fv, off = guard["vram_fraction"], guard["min_free_vram_gb"], str(guard.get("cpu_offload") or "local")
    gpu_s = f"{guard['gpu_name']} ({guard['gpu_vram_gb']:.1f} GiB -> cap {vf:.2f}, reserve >= {fv:.0f} GB)" if guard["gpu_vram_gb"] > 0 else "CPU-only"
    ram_s = f"{guard['ram_total_gb']:.1f} GiB (reserve >= {guard['min_free_ram_gb']:.1f} GB)" if guard["ram_total_gb"] > 0 else "unknown"
    off_s = f" | Heavy CPU (>{guard.get('cpu_offload_min_sec', 120)}s) -> {off}" if off != "local" else ""
    return f"CPU {guard['cpu_logical']} threads -> cap {guard['max_cpu_threads']} ({guard['process_priority']}) | RAM {ram_s} | GPU {gpu_s}{off_s}"
def _rss_peak_bytes() -> int:
    with contextlib.suppress(Exception):
        if os.name == "nt":
            pfs = ("PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage", "QuotaPagedPoolUsage",
                   "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage")
            class _PMC(ctypes.Structure):
                _fields_ = [("cb", ctypes.c_ulong), ("PageFaultCount", ctypes.c_ulong), *((n, ctypes.c_size_t) for n in pfs)]
            pmc = _PMC(cb=ctypes.sizeof(_PMC))
            ok = ctypes.windll.psapi.GetProcessMemoryInfo(ctypes.windll.kernel32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb)
            return int(pmc.PeakWorkingSetSize) if ok else 0
        import resource as _res  # noqa: PLC0415
        r = _res.getrusage(_res.RUSAGE_SELF).ru_maxrss
        return int(r if sys.platform == "darwin" else r * 1024)
    return 0
def probe_disk_read(path: Path, read_mb: int = 128) -> dict[str, Any]:
    (target := path.expanduser().resolve()).mkdir(parents=True, exist_ok=True)
    res: dict[str, Any] = {"path": str(target), "free_gib": round(shutil.disk_usage(target).free / 1024.0**3, 2), "source": "os"}
    if read_mb <= 0:
        return res
    chunk, (fd, name) = os.urandom(1 << 20), tempfile.mkstemp(prefix=".rds_probe_read_", dir=target)
    try:
        with os.fdopen(fd, "wb") as f:
            [f.write(chunk) for _ in range(read_mb)]
            f.flush()
            os.fsync(f.fileno())
        note = "page cache NOT dropped (upper bound)"
        with open(name, "rb", buffering=0) as f:
            if hasattr(os, "posix_fadvise"):
                os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
                note = "page cache dropped (posix_fadvise)"
            elif sys.platform == "darwin":
                import fcntl  # noqa: PLC0415
                fcntl.fcntl(f.fileno(), 48, 1)
                note = "page cache bypassed (F_NOCACHE)"
            t0 = time.perf_counter()
            while f.read(8 << 20):
                pass
            dt_s = max(1e-6, time.perf_counter() - t0)
        res.update(seq_read_mb_s=round(read_mb / dt_s, 1), seq_read_source=f"measured ({read_mb} MB, {note})")
    finally:
        with contextlib.suppress(OSError):
            os.unlink(name)
    return res
@contextlib.contextmanager
def stage_timer(name: str, *, work: float | None = None, unit: str = "", resource: str = "", path: str | os.PathLike | None = None) -> Iterator[None]:
    torch = sys.modules.get("torch")
    cuda = bool(torch is not None and torch.cuda.is_available())
    (torch.cuda.synchronize(), torch.cuda.reset_peak_memory_stats()) if cuda else None
    t0, ok = time.perf_counter(), False
    try:
        yield
        ok = True
    finally:
        torch.cuda.synchronize() if cuda else None
        rec: dict[str, Any] = {
            "name": name, "work": work, "unit": unit, "resource": resource, "wall_s": round(time.perf_counter() - t0, 6),
            "ok": ok, "host_rss_peak_bytes": _rss_peak_bytes(), "time": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        if cuda:
            dev = torch.cuda.current_device()
            rec.update(gpu_mem_peak_bytes=int(torch.cuda.max_memory_reserved(dev)), gpu_mem_capacity_bytes=int(torch.cuda.get_device_properties(dev).total_memory))
        (out := Path(path or os.environ.get("RDS_STAGE_TIMING", "timing.jsonl"))).parent.mkdir(parents=True, exist_ok=True)
        with out.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
_desktop_pause_path = lambda: Path.home() / ".rds" / "local_gpu_pause.json"
def set_local_gpu_pause(paused: bool, *, reason: str = "") -> dict[str, Any]:
    (p := _desktop_pause_path()).parent.mkdir(parents=True, exist_ok=True)
    if not paused:
        p.unlink(missing_ok=True)
        return {"ok": True, "paused": False, "reason": "", "action": "local_cuda_resumed"}
    rec = {"paused": True, "reason": (reason or "desktop_priority").strip(), "paused_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    p.write_text(json.dumps(rec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"ok": True, **rec, "action": "graceful_drain_and_hold_local_cuda"}
def get_local_gpu_pause() -> dict[str, Any]:
    if (p := _desktop_pause_path()).is_file():
        with contextlib.suppress(OSError, ValueError):
            d = json.loads(p.read_text(encoding="utf-8-sig"))
            return {"paused": bool(d.get("paused")), "reason": str(d.get("reason") or ""), "paused_at": str(d.get("paused_at") or "")}
    return {"paused": False, "reason": ""}
class CorruptLeaseStoreError(RuntimeError):
    """Raised when an existing local compute lease JSON file cannot be parsed cleanly."""
_default_lease_path = lambda: Path(c).expanduser() if (c := os.environ.get("RDS_COMPUTE_LEASE_FILE", "").strip()) else (Path.home() / ".cache" / "rds" / "compute_leases.json")
@contextlib.contextmanager
def _compute_lock(lease_path: Path, *, timeout_sec: float = 10.0):
    lf = lease_path.with_name(f"{lease_path.name}.lock")
    shutil.rmtree(lf, ignore_errors=True) if lf.is_dir() else None
    try:
        with _kfs.exclusive_file_lock(lf, stale_sec=30.0, wait_sec=max(0.5, float(timeout_sec))):
            yield
    except _kfs.LockConflictError as exc:
        raise TimeoutError(f"timed out waiting for compute lock: {lf}") from exc
def _load_raw_leases(path: Path, *, strict: bool = False) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        if strict:
            raise CorruptLeaseStoreError(f"corrupt lease store {path}: {exc}") from exc
        return []
    if isinstance(data, list) and all(isinstance(x, dict) for x in data):
        return data
    if strict:
        raise CorruptLeaseStoreError(f"corrupt lease store {path}: expected JSON list of objects")
    return [x for x in data if isinstance(x, dict)] if isinstance(data, list) else []
def load_leases(*, lease_path: Path | None = None, now_ts: float | None = None, prune: bool = False, strict: bool = False) -> list[dict[str, Any]]:
    path, now = (lease_path or _default_lease_path()), (time.time() if now_ts is None else now_ts)
    raw = _load_raw_leases(path, strict=strict)
    is_dead = lambda r: float(r.get("expires_ts") or 0.0) <= now or (r.get("host") == "local" and r.get("pid") and not _kfs.pid_alive(int(r["pid"]), default_invalid=True))
    alive = [r for r in raw if not is_dead(r)]
    with contextlib.suppress(OSError):
        _kfs.atomic_write_json(path, alive, indent=2) if (prune and len(alive) != len(raw) and path.is_file()) else None
    return alive
def reserve_slot(
    host: str, gpu_index: int | None, *, task: str = "", owner: str = "", ttl_min: int = 180,
    pid: int | None = None, lease_path: Path | None = None, now_ts: float | None = None,
) -> dict[str, Any]:
    path, now = (lease_path or _default_lease_path()), (time.time() if now_ts is None else now_ts)
    with _compute_lock(path):
        try:
            cur = load_leases(lease_path=path, now_ts=now, prune=True, strict=True)
        except CorruptLeaseStoreError as exc:
            return {"ok": False, "corrupt_store": True, "conflicts": [str(exc)], "lease": None}
        c_list = [f"{host}:gpu{gpu_index} already held by {r.get('owner')}" for r in cur if gpu_index is not None and r.get("host") == host and r.get("gpu_index") == gpu_index]
        if c_list:
            return {"ok": False, "conflicts": c_list, "lease": None}
        exp_ts, fmt_ts = now + max(1, int(ttl_min)) * 60.0, (lambda ts: _dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S"))
        lease = {"lease_id": f"lease-{uuid.uuid4().hex[:8]}", "host": host, "gpu_index": gpu_index, "owner": (owner or f"agent-{os.getpid()}").strip(),
                 "task": (task or "experiment").strip()[:120], "pid": pid, "created_at": fmt_ts(now), "expires_at": fmt_ts(exp_ts), "expires_ts": exp_ts}
        _kfs.atomic_write_json(path, [*cur, lease], indent=2)
        return {"ok": True, "conflicts": [], "lease": lease}
def release_slot(lease_id_or_owner: str, *, lease_path: Path | None = None) -> dict[str, Any]:
    path, key = lease_path or _default_lease_path(), (lease_id_or_owner or "").strip()
    with _compute_lock(path):
        try:
            cur = load_leases(lease_path=path, prune=True, strict=True)
        except CorruptLeaseStoreError as exc:
            return {"ok": False, "corrupt_store": True, "released": 0, "error": str(exc), "key": key}
        kept = [r for r in cur if r.get("lease_id") != key and r.get("owner") != key]
        _kfs.atomic_write_json(path, kept, indent=2) if (removed := len(cur) - len(kept)) > 0 else None
        return {"ok": True, "released": removed, "key": key}
def cli_resources_local(argv: list[str]) -> int:
    if argv and argv[0] in ("pause", "resume", "drain-status"):
        ap = argparse.ArgumentParser(prog=f"rds resources {argv[0]}")
        ap.add_argument("--reason", default="desktop_or_gaming")
        ap.add_argument("--json", action="store_true")
        a = ap.parse_args(argv[1:])
        st = get_local_gpu_pause() if argv[0] == "drain-status" else set_local_gpu_pause(argv[0] == "pause", reason=a.reason)
        print(json.dumps(st, ensure_ascii=False) if a.json else f"LOCAL GPU PAUSE: paused={st['paused']} reason={st.get('reason') or 'none'}")
        return 0
    ap = argparse.ArgumentParser(description="Auto-probe local hardware, guardrails, and disk throughput.")
    [ap.add_argument(fl, action="store_true") for fl in ("--json", "--bench")]
    ap.add_argument("--bench-dir", type=Path, default=Path("."))
    ap.add_argument("--read-mb", type=int, default=64)
    args = ap.parse_args(argv)
    info = resolve_active_guard(_load_profile_mod().load_profile())
    info.update(bench={"disk": probe_disk_read(args.bench_dir, read_mb=args.read_mb)}) if args.bench else None
    if args.json:
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return 0
    print(format_guard_summary(info["resources"], info["guard"]))
    if info.get("storage"):
        print(f"Storage : {format_storage_summary(info['storage'])}")
        [print(f"WARN    : {al}") for al in info["storage"].get("alerts") or []]
    return 0
