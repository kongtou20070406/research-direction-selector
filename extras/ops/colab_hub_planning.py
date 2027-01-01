"""Pure workload profiling, account ranking, lease packing, local admission, and cooldown helpers for colab_hub."""

from __future__ import annotations

from dataclasses import asdict, replace
import math
import os
from pathlib import Path
import random
import runpy
import sys
import time

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import ops_common  # noqa: E402
from colab_hub_bundle import (  # noqa: E402, F401
    CU_RATES,
    DEFAULT_MAX_PACK_MB,
    _ANSI_ESCAPE_RE,
    _DETACH_NOTE_TOKENS,
    _ERR_HINT_RE,
    _EXC_LINE_RE,
    _INFRA_NOTE_RE,
    _LOG_NOISE_RE,
    _PACK_IGNORE_DIRS,
    _RICH_BOX_RE,
    _append_train_out_extra_pack,
    _check_launch_input_drift,
    _clean_cli_text,
    _compute_inputs_sha256,
    _estimate,
    _estimate_pack_bytes,
    _extract_error_from_log,
    _extract_pool_sessions,
    _job_age_sec,
    _pool_inspection_complete,
    _root_error_signature,
    _run_preflight_smoke,
    _salvaged,
    _serialize_extra_pack,
    _session_absent_from_complete_pool,
    _session_missing,
    _shell_extra_pack,
    _shell_path,
    _stage_data_files,
    _stage_extra_pack,
    _strip_ansi,
    _timestamp_age_sec,
    _to_wsl_path,
    _walk_size_bytes,
)

rds_profile = ops_common.load_rds_profile()

STRATEGIES = ("primary-first", "balanced")
RETAIN_TIERS = {"H100", "A100", "G4"}
CPU_TIERS = {"CPU", "CPU_HIGHMEM"}
GPU_RANK = {"H100": 5, "A100": 4, "G4": 3, "L4": 2, "T4": 1}
PRELAUNCH_RETRY_CODE = 74
MAX_PRELAUNCH_RETRIES = 3
COOLDOWN_TRANSPORT_SEC = 60
LOCAL_MAX_TEMP_C = 80
LOCAL_IDLE_MAX_UTIL = 15.0
LOCAL_IDLE_MAX_MEM_MIB = 4096.0
LOCAL_VRAM_RESERVE_MIB = 6144.0
DEFAULT_IDLE_LEASE_SEC = 7200
COOLDOWN_SEVERE_BASE_SEC = 300
COOLDOWN_NOGPU_BASE_SEC = 120
COOLDOWN_ENTITLEMENT_SEC = 21600
DEFAULT_MAX_ALLOC_PER_HOUR = 24

# Capacity in GiB, BF16 FLOP/s, and memory bandwidth in bytes/s.
GPU_LIMITS = {
    "H100": (80.0, 989e12, 3.35e12),
    "A100": (40.0, 312e12, 1.555e12),
    "G4": (48.0, 200e12, 800e9),
    "L4": (22.5, 121e12, 300e9),
    "T4": (15.0, 65e12, 300e9),
}

PROOFLINE_FIELDS = {
    "W_tc_flops", "W_alu_flops", "W_sfu_flops", "Q_hbm_cold_bytes",
    "Q_l2_reused_bytes", "l2_working_set_bytes", "peak_vram_bytes",
    "T_crit_solo_s", "n_kernels",
}


def build_colab_alloc_args(session: str, account: str, tier: str, *, high_mem: bool = False) -> list[str]:
    """Build `colab-pool new` arguments for GPU or CPU tiers (never passes `--gpu` for CPU tiers)."""
    t = str(tier or "").strip().upper()
    args = ["new", session, "--if-missing", "--cached", "--account", account, "--allow-other-account"]
    extra: list[str] = []
    if t == "CPU_HIGHMEM":
        extra.append("--high-mem")
    elif t == "CPU":
        if high_mem:
            extra.append("--high-mem")
    else:
        extra.extend(["--gpu", t])
        if high_mem:
            extra.append("--high-mem")
    if extra:
        args.append("--")
        args.extend(extra)
    return args


def _vm_count(account, running):
    return max(
        int(account.get("assignments") or 0),
        int(account.get("pool_sessions") or 0),
        running.get(account["name"], 0),
    )


def rank_accounts(
    pool_data: dict, *, hub_running_counts: dict[str, int] | None = None,
    strategy: str = "primary-first", max_per_account: int | None = None,
) -> list[str]:
    if strategy not in STRATEGIES:
        raise ValueError(f"unknown scheduling strategy: {strategy}")
    threshold = float(pool_data.get("threshold") or 5.0)
    cap = max_per_account or int((pool_data.get("limits") or {}).get("max_per_account") or 5)
    keys = []
    for account in pool_data.get("accounts") or []:
        balance = account.get("balance")
        if account.get("disabled") or account.get("stored", True) is False:
            continue
        vms = _vm_count(account, hub_running_counts or {})
        if vms >= cap or (balance is not None and float(balance) < threshold):
            continue
        role = 0 if account.get("primary") else 1
        load = (vms, -float(balance or 0))
        keys.append((role, *load, account["name"]) if strategy == "primary-first"
                    else (*load, role, account["name"]))
    return [key[-1] for key in sorted(keys)]


def _load_proofline(repo_root: Path | None = None):
    return ops_common.load_proofline(
        repo_root=repo_root,
        require_torch=True,
        warn_prefix="Using Colab workload estimates",
    )


def _proofline_gpu_for_tier(proofline, gpu_tier: str, *, local_preset: str = ""):
    tier = (gpu_tier or "A100").strip().upper()
    presets = proofline.GPU_PRESETS
    if tier == "LOCAL":
        configured = (
            local_preset
            or os.environ.get("RDS_LOCAL_GPU_PRESET")
            or os.environ.get("PROOFLINE_LOCAL_GPU_PRESET")
            or rds_profile.profile_str("local_gpu_preset", "")
        ).strip()
        if configured:
            for key in (configured, configured.lower()):
                if key in presets:
                    return presets[key]
        for fallback in ("local", "a100", "l4"):
            if fallback in presets:
                return presets[fallback]
        return next(iter(presets.values()))
    if tier == "H100":
        return presets["h100"]
    if tier == "A100":
        cap, flops, bw = GPU_LIMITS["A100"]
        return replace(presets["a100"], name="A100-40G", vram_gb=cap, F=flops, BW=bw)
    if tier == "G4":
        if "g4" in presets:
            return presets["g4"]
        cap, flops, bw = GPU_LIMITS["G4"]
        base = presets.get("l40s") or presets["l4"]
        return replace(base, name="G4", F=flops, F_fp32=flops / 3.0, BW=bw, vram_gb=cap)
    if tier == "L4":
        cap, flops, bw = GPU_LIMITS["L4"]
        return replace(presets["l4"], vram_gb=cap, F=flops, BW=bw)
    if tier == "T4":
        cap, flops, bw = GPU_LIMITS["T4"]
        return replace(presets["t4"], vram_gb=cap, F=flops, BW=bw)
    return presets.get(tier.lower(), presets["a100"])


def _primary_target_tier(args) -> str:
    raw = str(getattr(args, "gpus", "") or "").strip()
    if not raw:
        return "A100"
    first = raw.split(",", 1)[0].strip().upper()
    return first if (first in GPU_LIMITS or first == "LOCAL") else "A100"


def build_workload_profile(args):
    workload = {key: getattr(args, key) for key in
                ("vram_gb", "compute_pct", "bw_pct", "max_slowdown", "pack_high_gpu")}
    workload["share_local"] = bool(getattr(args, "share_local", False))
    if (not all(math.isfinite(v) for k, v in workload.items() if k != "pack_high_gpu")
            or args.vram_gb <= 0 or not 0 <= args.compute_pct <= 100 or not 0 <= args.bw_pct <= 100
            or args.max_slowdown < 1 or args.idle_lease_sec < 0):
        raise ValueError("invalid workload estimates or idle lease duration")
    if not (args.model_spec or args.input_shape):
        return workload
    model_path, sep, factory = args.model_spec.rpartition(":")
    if not sep or not model_path or not factory.isidentifier() or not args.input_shape:
        raise ValueError("provide --model-spec path.py:fn and --input-shape together")
    shape = tuple(int(dim) for dim in args.input_shape.split(","))
    if any(dim <= 0 for dim in shape):
        raise ValueError("--input-shape dimensions must be positive")
    repo_root = Path(getattr(args, "repo_root", Path.cwd())).expanduser().resolve()
    proofline = _load_proofline(repo_root)
    if proofline is not None:
        path = (repo_root / model_path).resolve()
        if not path.is_file():
            raise ValueError(f"model spec file not found: {path}")
        added_repo = False
        repo_str = str(repo_root)
        if repo_str not in sys.path:
            sys.path.insert(0, repo_str)
            added_repo = True
        try:
            constructor = runpy.run_path(str(path)).get(factory)
            if not callable(constructor):
                raise ValueError(f"model factory {factory!r} is missing or not callable in {path}")
            model = constructor()
        finally:
            if added_repo and repo_str in sys.path:
                sys.path.remove(repo_str)
        target_tier = _primary_target_tier(args)
        local_preset = str(getattr(args, "local_gpu_preset", "") or "").strip()
        target_gpu = _proofline_gpu_for_tier(proofline, target_tier, local_preset=local_preset)
        dtype = getattr(args, "dtype", "bf16") or "bf16"
        spec = proofline.workload_from_module(model, shape, gpu=target_gpu, dtype=dtype)
        rep = proofline.analyze(model, shape, target_gpu, quiet=True, dtype=dtype)
        solo = proofline.analyze_concurrent_workloads(
            [spec], gpu=target_gpu, mode="multiprocess", vram_reserve_gib=0.0
        )
        roofs = solo["unit_roofs_us"]
        t_comp_us = max(float(roofs["tensor_core"]), float(roofs["fp32_alu"]), float(roofs["sfu"]))
        spill_us = float(roofs["pcie_and_vram_spill"]) if solo.get("vram_spill_cliff_triggered") else 0.0
        t_bw_us = max(float(roofs["hbm_bandwidth"]), spill_us)
        t_floor_us = max(float(spec.T_crit_solo_s) * 1e6, t_comp_us, t_bw_us, 1e-6)
        t_step_us = max(float(spec.T_eager_solo_s) * 1e6, t_floor_us, t_comp_us, t_bw_us, 1e-6)
        t_ser_us = max(0.0, t_step_us - max(t_comp_us, t_bw_us), float(rep.get("T_serial_us", 0.0)))
        rep_bind = str(rep.get("binding") or "").strip().lower()
        if solo.get("vram_spill_cliff_triggered"):
            bottleneck = "memory"
        elif rep_bind in {"compute", "memory", "serial"}:
            bottleneck = rep_bind
        else:
            bottleneck = max(
                (("compute", t_comp_us), ("memory", t_bw_us), ("serial", t_ser_us)),
                key=lambda kv: kv[1],
            )[0]
        proofline_vram_gb = round(max(1e-3, float(spec.peak_vram_bytes) / (1024.0 ** 3)), 4)
        effective_vram_gb = round(max(float(args.vram_gb), proofline_vram_gb), 4)
        workload.update(asdict(spec))
        workload["proofline_vram_gb"] = proofline_vram_gb
        workload["vram_gb"] = effective_vram_gb
        workload["peak_vram_bytes"] = max(float(spec.peak_vram_bytes), effective_vram_gb * (1024.0 ** 3))
        workload["compute_pct"] = round(min(100.0, max(0.0, 100.0 * t_comp_us / t_step_us)), 2)
        workload["bw_pct"] = round(min(100.0, max(0.0, 100.0 * t_bw_us / t_step_us)), 2)
        workload["bottleneck"] = bottleneck
        workload["t_floor_ms"] = round(t_floor_us / 1000.0, 6)
        workload["profiled_gpu"] = target_tier
    return workload


def _workload_vram(workload):
    return max(workload.get("vram_gb", 6.0), workload.get("peak_vram_bytes", 0) / 1024**3)


def evaluate_lease_packing(gpu_tier, existing_workloads, candidate_workload, *, live_metrics=None):
    if gpu_tier in CPU_TIERS:
        if not existing_workloads:
            return True, "reused warm idle CPU lease"
        workloads = [*existing_workloads, candidate_workload]
        if any(w.get("exclusive") for w in workloads):
            return False, "CPU lease cannot be shared with an exclusive job"
        max_conc = 2 if gpu_tier == "CPU_HIGHMEM" else 1
        if len(workloads) > max_conc:
            return False, f"CPU lease concurrency cap reached ({max_conc})"
        return True, f"co-packed on warm {gpu_tier} lease ({len(workloads)}/{max_conc})"
    capacity, _, _ = GPU_LIMITS[gpu_tier]
    candidate_vram = _workload_vram(candidate_workload)
    if not existing_workloads:
        if candidate_vram + 2 > capacity:
            return False, "insufficient VRAM for warm lease"
        if live_metrics is not None:
            ok, live_note = _live_packing_headroom(candidate_workload, live_metrics)
            if not ok:
                return False, live_note
        return True, "reused warm idle lease"
    workloads = [*existing_workloads, candidate_workload]
    if gpu_tier not in RETAIN_TIERS or any(w.get("exclusive") for w in workloads):
        return False, "lease cannot be shared with an exclusive job or on this GPU tier"
    max_slowdown = min(float(w.get("max_slowdown", 1.20)) for w in workloads)
    proofline = _load_proofline() if all(PROOFLINE_FIELDS <= w.keys() for w in workloads) else None
    if proofline is not None:
        target_gpu = _proofline_gpu_for_tier(proofline, gpu_tier)
        specs = [proofline.ConcurrentWorkloadSpec(**{k: v for k, v in w.items()
                 if k in proofline.ConcurrentWorkloadSpec.__dataclass_fields__}) for w in workloads]
        report = proofline.analyze_concurrent_workloads(
            specs, gpu=target_gpu, mode="multiprocess", vram_reserve_gib=4.0)
        if report["vram_spill_cliff_triggered"]:
            return False, "proofline predicts VRAM spill"
        roofs = report["unit_roofs_us"]
        shared_gpu_us = max(roofs["tensor_core"], roofs["fp32_alu"], roofs["sfu"],
                            roofs["hbm_bandwidth"], roofs["pcie_and_vram_spill"])
        solo_steps_us = []
        for s in specs:
            solo_rep = proofline.analyze_concurrent_workloads(
                [s], gpu=target_gpu, mode="multiprocess", vram_reserve_gib=0.0
            )
            is_synthetic = (
                s.W_tc_flops == 0.0 and s.W_alu_flops == 0.0
                and s.W_sfu_flops == 0.0 and s.Q_hbm_cold_bytes == 0.0
            )
            solo_steps_us.append(max(
                float(solo_rep["T_eager_concurrent_est_us"]),
                float(solo_rep["T_concurrent_floor_us"]),
                float(s.T_eager_solo_s) * 1e6 if is_synthetic else 0.0,
                roofs["pcie_and_vram_spill"] / len(specs),
            ))
        conc_step_us = max(max(solo_steps_us), shared_gpu_us)
        serial_sum_us = sum(solo_steps_us)
        if conc_step_us > max(solo_steps_us) * max_slowdown or serial_sum_us / max(conc_step_us, 1e-9) < 1.05:
            return False, "proofline predicts excessive GPU contention slowdown"
    else:
        total_vram = sum(_workload_vram(w) for w in workloads) + 0.3 * (len(workloads) - 1)
        if total_vram > capacity - 4:
            return False, "insufficient VRAM reserve"
        compute = sum(w.get("compute_pct", 30.0) for w in workloads) / 100
        bandwidth = sum(w.get("bw_pct", 30.0) for w in workloads) / 100
        slowdown = max(1.0, compute, bandwidth)
        if slowdown > max_slowdown or len(workloads) / slowdown < 1.05:
            return False, "estimated compute or bandwidth slowdown"
    return _live_packing_headroom(candidate_workload, live_metrics)


def lease_tier_admits(lease_gpu: str, requested_tiers: list[str], *, pack_high_gpu: bool = True) -> bool:
    """Allow exact tier match, CPU_HIGHMEM->CPU reuse, or upward GPU packing onto RETAIN_TIERS (strict CPU/GPU isolation)."""
    if lease_gpu in requested_tiers:
        return True
    if lease_gpu in CPU_TIERS:
        return lease_gpu == "CPU_HIGHMEM" and "CPU" in requested_tiers
    if not (pack_high_gpu and lease_gpu in RETAIN_TIERS):
        return False
    req_ranks = [GPU_RANK[t] for t in requested_tiers if t in GPU_RANK]
    if not req_ranks:
        return False
    return GPU_RANK.get(lease_gpu, 0) >= min(req_ranks)


def parse_depends_on(raw: str) -> list[tuple[str, str]]:
    """Parse comma-separated depends_on entries into [(mode, job_id), ...]; mode is 'ok' or 'any'."""
    out: list[tuple[str, str]] = []
    for item in str(raw or "").split(","):
        tok = item.strip()
        if not tok:
            continue
        if tok.startswith("any:"):
            jid = tok[4:].strip()
            if jid:
                out.append(("any", jid))
        else:
            out.append(("ok", tok))
    return out


def effective_local_idle_mem_mib(live_metrics: dict | None, base_max_mib: float = LOCAL_IDLE_MAX_MEM_MIB) -> float:
    """Scale idle desktop VRAM tolerance proportionally on high-VRAM GPUs (25% cap up to 8 GiB)."""
    total = float((live_metrics or {}).get("mem_total_mib", 0.0) or 0.0)
    if total > 0:
        return max(float(base_max_mib), min(0.25 * total, 8192.0))
    return float(base_max_mib)


def _live_packing_headroom(workload, metrics, *, require_live: bool = False):
    if metrics is None:
        if require_live:
            return False, "live GPU probe unavailable; skipping lease"
        return True, "co-packed on active lease"
    if metrics["free_mib"] < _workload_vram(workload) * 1024 + 4096:
        return False, "insufficient live VRAM headroom"
    if max(metrics["gpu_util"], metrics["mem_util"]) > 75.0:
        return False, "live GPU or memory utilization exceeds 75%"
    return True, "co-packed on active lease"


def evaluate_local_admission(
    existing_workloads, candidate_workload, live_metrics, *,
    max_temp_c=LOCAL_MAX_TEMP_C, max_idle_util=LOCAL_IDLE_MAX_UTIL,
    max_idle_mem_mib=LOCAL_IDLE_MAX_MEM_MIB, vram_reserve_mib=LOCAL_VRAM_RESERVE_MIB,
):
    """Hard safety gate for local GPU scheduling (default exclusive; blocks external busy GPU & thermal risk)."""
    if live_metrics is None:
        return False, "local GPU unavailable"
    temp_c = float(live_metrics.get("temp_c", 0.0))
    if temp_c >= max_temp_c:
        return False, f"local GPU temp {temp_c:.0f}C >= {max_temp_c}C safety cap"
    need_mib = _workload_vram(candidate_workload) * 1024.0
    free_mib = float(live_metrics.get("free_mib", 0.0))
    gpu_util = float(live_metrics.get("gpu_util", 0.0))
    mem_util = float(live_metrics.get("mem_util", 0.0))
    mem_used_mib = float(live_metrics.get("mem_used_mib", 0.0))
    if not existing_workloads:
        idle_mem_cap = effective_local_idle_mem_mib(live_metrics, max_idle_mem_mib)
        if gpu_util > max_idle_util or mem_used_mib > idle_mem_cap:
            return False, f"local GPU busy (util={gpu_util:.0f}%, mem={mem_used_mib:.0f}MiB)"
        if free_mib < need_mib + vram_reserve_mib:
            return False, f"insufficient local VRAM ({free_mib:.0f}MiB free, need {need_mib + vram_reserve_mib:.0f}MiB)"
        return True, "allocated local GPU (exclusive)"
    all_w = [*existing_workloads, candidate_workload]
    if any(w.get("exclusive") or not w.get("share_local") for w in all_w):
        return False, "local GPU exclusive lock held"
    if temp_c >= max_temp_c - 2:
        return False, f"local GPU temp {temp_c:.0f}C too warm for co-packing"
    if max(gpu_util, mem_util) > 65.0 or free_mib < need_mib + vram_reserve_mib:
        return False, "insufficient local GPU headroom for co-packing"
    return True, "co-packed on local GPU (--share-local)"


def is_gpu_cooled_down(db, account, gpu, *, now_ts=None):
    now_ts = time.time() if now_ts is None else now_ts
    row = db.execute(
        "SELECT cooldown_until, last_error FROM gpu_cooldowns WHERE account=? AND gpu=?",
        (account, gpu),
    ).fetchone()
    if row and row["cooldown_until"] > now_ts:
        return True, row["cooldown_until"] - now_ts, row["last_error"]
    return False, 0.0, ""


def record_gpu_failure(
    db, account, gpu, reason, *, severe=False, entitlement=False, transport=False, now_ts=None,
):
    now_ts = time.time() if now_ts is None else now_ts
    row = db.execute(
        "SELECT fail_count FROM gpu_cooldowns WHERE account=? AND gpu=?", (account, gpu),
    ).fetchone()
    count = (int(row["fail_count"]) if row else 0) + 1
    if entitlement:
        duration = float(COOLDOWN_ENTITLEMENT_SEC)
    elif transport:
        duration = float(min(300, COOLDOWN_TRANSPORT_SEC * (2 ** min(count - 1, 2))))
    else:
        base = COOLDOWN_SEVERE_BASE_SEC if severe else COOLDOWN_NOGPU_BASE_SEC
        cap = 1800 if severe else 900
        duration = float(min(cap, base * (2 ** min(count - 1, 3))))
        if "PYTEST_CURRENT_TEST" not in os.environ:
            duration = round(duration * random.uniform(0.75, 1.25), 1)
    with db:
        db.execute(
            """INSERT INTO gpu_cooldowns (account, gpu, fail_count, cooldown_until, last_error)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(account, gpu) DO UPDATE SET
                 fail_count=excluded.fail_count,
                 cooldown_until=excluded.cooldown_until,
                 last_error=excluded.last_error""",
            (account, gpu, count, now_ts + duration, str(reason)[:120]),
        )
    return duration


def _max_alloc_per_hour():
    raw = os.environ.get("COLAB_HUB_MAX_ALLOC_PER_HOUR", "").strip()
    if raw:
        try:
            return max(0, int(raw))
        except ValueError:
            return DEFAULT_MAX_ALLOC_PER_HOUR
    return 0 if "PYTEST_CURRENT_TEST" in os.environ else DEFAULT_MAX_ALLOC_PER_HOUR


def _alloc_rate_limited(db, account, now_ts):
    limit = _max_alloc_per_hour()
    if db is None or limit <= 0:
        return False, 0, limit
    cutoff = now_ts - 3600.0
    with db:
        db.execute("DELETE FROM alloc_attempts WHERE ts < ?", (cutoff,))
    used = int(db.execute(
        "SELECT count(*) FROM alloc_attempts WHERE account=? AND ts >= ?",
        (account, cutoff),
    ).fetchone()[0])
    return used >= limit, used, limit


def _record_alloc_attempt(db, account, gpu, now_ts):
    if db is None:
        return
    with db:
        db.execute("INSERT INTO alloc_attempts (account, gpu, ts) VALUES (?, ?, ?)", (account, gpu, now_ts))


def clear_gpu_cooldown(db, account, gpu):
    with db:
        db.execute("DELETE FROM gpu_cooldowns WHERE account=? AND gpu=?", (account, gpu))


def active_cooldowns(db, *, now_ts=None):
    now_ts = time.time() if now_ts is None else now_ts
    rows = db.execute(
        "SELECT account, gpu, fail_count, cooldown_until, last_error "
        "FROM gpu_cooldowns WHERE cooldown_until > ? ORDER BY cooldown_until DESC",
        (now_ts,),
    ).fetchall()
    return [
        {
            "account": r["account"],
            "gpu": r["gpu"],
            "fail_count": r["fail_count"],
            "remaining_sec": round(r["cooldown_until"] - now_ts, 1),
            "reason": r["last_error"],
        }
        for r in rows
    ]
