"""Pure workload profiling, account ranking, lease packing, local admission, and CU estimation for colab_hub."""

from __future__ import annotations

from dataclasses import asdict
import json
import math
import os
from pathlib import Path
import re
import runpy
import sys

STRATEGIES = ("primary-first", "balanced")

RETAIN_TIERS = {"H100", "A100", "G4"}

LOCAL_MAX_TEMP_C = 80

LOCAL_IDLE_MAX_UTIL = 15.0

LOCAL_IDLE_MAX_MEM_MIB = 4096.0

LOCAL_VRAM_RESERVE_MIB = 6144.0

DEFAULT_IDLE_LEASE_SEC = 7200

GPU_LIMITS = {"H100": (80.0, 989e12, 3.35e12), "A100": (40.0, 312e12, 1.555e12),
              "G4": (48.0, 200e12, 800e9), "L4": (22.5, 121e12, 300e9), "T4": (15.0, 65e12, 300e9)}

CU_RATES = {"H100": 15.0, "A100": 8.5, "G4": 5.5, "L4": 3.5, "T4": 1.5, "LOCAL": 0.0}

PROOFLINE_FIELDS = {"W_tc_flops", "W_alu_flops", "W_sfu_flops", "Q_hbm_cold_bytes",
                    "Q_l2_reused_bytes", "l2_working_set_bytes", "peak_vram_bytes",
                    "T_crit_solo_s", "n_kernels"}

def _vm_count(account, running):
    return max(int(account.get("assignments") or 0), int(account.get("pool_sessions") or 0),
               running.get(account["name"], 0))

def rank_accounts(pool_data: dict, *, hub_running_counts: dict[str, int] | None = None,
                  strategy: str = "primary-first", max_per_account: int | None = None) -> list[str]:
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

def _to_wsl_path(path: Path) -> str:
    value = path.as_posix()
    return f"/mnt/{value[0].lower()}/{value[3:]}" if re.match(r"^[A-Za-z]:/", value) else value

def _shell_path(path):
    return _to_wsl_path(path) if os.name == "nt" and not os.environ.get("COLAB_HUB_BASH") else path.as_posix()

def _load_proofline():
    root = os.environ.get("PROOFLINE_ROOT") or rds_profile.profile_str("proofline_root", "")
    if root:
        root = str(Path(root).expanduser())
        if root not in sys.path:
            sys.path.insert(0, root)
    try:
        import proofline
    except ImportError as exc:
        print(f"Using Colab workload estimates: {exc}", file=sys.stderr)
        return None
    return proofline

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
    proofline = _load_proofline()
    if proofline is not None:
        path = args.repo_root.expanduser() / model_path
        constructor = runpy.run_path(str(path)).get(factory)
        if not callable(constructor):
            raise ValueError(f"model factory {factory!r} is missing or not callable in {path}")
        model = constructor()
        spec = proofline.workload_from_module(model, shape, gpu=proofline.GPU_PRESETS["a100"], dtype=args.dtype)
        workload.update(asdict(spec))
    return workload

def _workload_vram(workload):
    return max(workload.get("vram_gb", 6.0), workload.get("peak_vram_bytes", 0) / 1024**3)

def evaluate_lease_packing(gpu_tier, existing_workloads, candidate_workload, *, live_metrics=None):
    capacity, _, _ = GPU_LIMITS[gpu_tier]
    candidate_vram = _workload_vram(candidate_workload)
    if not existing_workloads:
        return ((True, "reused warm idle lease") if candidate_vram + 2 <= capacity
                else (False, "insufficient VRAM for warm lease"))
    workloads = [*existing_workloads, candidate_workload]
    if gpu_tier not in RETAIN_TIERS or any(w.get("exclusive") for w in workloads):
        return False, "lease cannot be shared with an exclusive job or on this GPU tier"
    max_slowdown = candidate_workload.get("max_slowdown", 1.20)
    proofline = _load_proofline() if all(PROOFLINE_FIELDS <= w.keys() for w in workloads) else None
    if proofline is not None:
        specs = [proofline.ConcurrentWorkloadSpec(**{k: v for k, v in w.items()
                 if k in proofline.ConcurrentWorkloadSpec.__dataclass_fields__}) for w in workloads]
        report = proofline.analyze_concurrent_workloads(
            specs, gpu=proofline.GPU_PRESETS[gpu_tier.lower()], mode="multiprocess", vram_reserve_gib=4.0)
        if report["vram_spill_cliff_triggered"]:
            return False, "proofline predicts VRAM spill"
        roofs = report["unit_roofs_us"]
        shared_gpu_us = max(roofs["tensor_core"], roofs["fp32_alu"], roofs["sfu"],
                            roofs["hbm_bandwidth"], roofs["pcie_and_vram_spill"])
        solo_steps_us = [max(s.T_eager_solo_s * 1e6, s.T_crit_solo_s * 1e6,
                             roofs["pcie_and_vram_spill"] / len(specs)) for s in specs]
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

def _live_packing_headroom(workload, metrics):
    if metrics is not None:
        if metrics["free_mib"] < _workload_vram(workload) * 1024 + 4096:
            return False, "insufficient live VRAM headroom"
        if max(metrics["gpu_util"], metrics["mem_util"]) > 75.0:
            return False, "live GPU or memory utilization exceeds 75%"
    return True, "co-packed on active lease"

def evaluate_local_admission(existing_workloads, candidate_workload, live_metrics, *,
                             max_temp_c=LOCAL_MAX_TEMP_C, max_idle_util=LOCAL_IDLE_MAX_UTIL,
                             max_idle_mem_mib=LOCAL_IDLE_MAX_MEM_MIB, vram_reserve_mib=LOCAL_VRAM_RESERVE_MIB):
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
        if gpu_util > max_idle_util or mem_used_mib > max_idle_mem_mib:
            return False, f"local GPU busy (util={gpu_util:.0f}%, mem={mem_used_mib:.0f}MiB)"
        if free_mib < need_mib + vram_reserve_mib:
            return False, f"insufficient local VRAM ({free_mib:.0f}MiB free, need {need_mib + vram_reserve_mib:.0f}MiB)"
        return True, "allocated local GPU (exclusive)"
    # Default exclusive on local GPU; co-packing requires explicit opt-in from every local job and generous headroom.
    all_w = [*existing_workloads, candidate_workload]
    if any(w.get("exclusive") or not w.get("share_local") for w in all_w):
        return False, "local GPU exclusive lock held"
    if temp_c >= max_temp_c - 2:
        return False, f"local GPU temp {temp_c:.0f}C too warm for co-packing"
    if max(gpu_util, mem_util) > 65.0 or free_mib < need_mib + vram_reserve_mib:
        return False, "insufficient local GPU headroom for co-packing"
    return True, "co-packed on local GPU (--share-local)"

def _serialize_extra_pack(raw, repo):
    if not raw:
        return ""
    out = []
    for piece in raw.split(","):
        item = piece.strip()
        if not item:
            continue
        if "::" in item:
            src_s, dest_s = item.split("::", 1)
        elif ":" in item and not (len(item) >= 2 and item[1] == ":" and item.count(":") == 1):
            src_s, dest_s = item.rsplit(":", 1)
        else:
            src_s, dest_s = item, Path(item).name
        src_p = Path(src_s.strip()).expanduser()
        src_p = src_p.resolve() if src_p.is_absolute() else (repo / src_p).resolve()
        if not src_p.exists():
            raise ValueError(f"--extra-pack source not found: {src_s}")
        dest_rel = Path(dest_s.strip())
        if dest_rel.anchor or ".." in dest_rel.parts or not str(dest_rel).strip():
            raise ValueError(f"invalid --extra-pack destination: {dest_s}")
        out.append(f"{src_p}::{dest_rel.as_posix()}")
    return ",".join(out)

def _shell_extra_pack(serialized):
    if not serialized:
        return ""
    parts = []
    for item in serialized.split(","):
        item = item.strip()
        if not item:
            continue
        src_s, dest_s = item.split("::", 1) if "::" in item else (item, Path(item).name)
        parts.append(f"{_shell_path(Path(src_s))}::{dest_s}")
    return ",".join(parts)

def _estimate(args, hub_dir):
    gpu = args.gpu.strip().upper()
    if gpu not in CU_RATES:
        raise ValueError(f"unknown --gpu tier: {args.gpu}")
    if args.hours < 0 or args.jobs <= 0:
        raise ValueError("--hours must be non-negative and --jobs positive")
    rate = CU_RATES[gpu]
    per_job = round(rate * args.hours, 2)
    total_est = round(per_job * args.jobs, 2)
    total_bal = None
    cache = hub_dir / "pool_cache.json"
    if cache.is_file():
        try:
            pool = json.loads(cache.read_text(encoding="utf-8"))
            bals = [float(a["balance"]) for a in pool.get("accounts") or [] if a.get("balance") is not None]
            if bals:
                total_bal = round(sum(bals), 2)
        except (OSError, ValueError):
            pass
    pct = round(100.0 * total_est / total_bal, 2) if (total_bal and total_bal > 0) else None
    payload = {
        "gpu": gpu, "cu_per_hour": rate, "hours": args.hours, "jobs": args.jobs,
        "per_job_cu": per_job, "total_cu": total_est, "pool_balance_cu": total_bal, "pct_of_balance": pct,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False))
    else:
        bal_str = f" / balance {total_bal:.2f} CU ({pct:.1f}%)" if total_bal is not None and pct is not None else ""
        print(f"ESTIMATE {args.jobs}x {gpu} @ {args.hours:g}h (~{rate:g} CU/h) = {total_est:.2f} CU{bal_str}")
    return 0
