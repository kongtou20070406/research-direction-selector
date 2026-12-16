"""Pure workload profiling, account ranking, lease packing, local admission, bundle prep, and cooldown helpers for colab_hub."""

from __future__ import annotations

from dataclasses import asdict, replace
import hashlib
import json
import math
import os
from pathlib import Path
import random
import re
import runpy
import shutil
import sys
import tempfile
import time
from datetime import datetime

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import ops_common  # noqa: E402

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
DEFAULT_MAX_PACK_MB = 50.0
_PACK_IGNORE_DIRS = {"__pycache__", ".git", ".pytest_cache", ".mypy_cache"}

_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[A-Za-z]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_RICH_BOX_RE = re.compile(r"[\u2500-\u257f]+")

_EXC_LINE_RE = re.compile(
    r"^(?:[A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception|Interrupt|Fault)|AssertionError|SystemExit|KeyError|IndexError|TypeError|ValueError|RuntimeError|OSError|ImportError)(?:\s*:.*)?$"
)
_ERR_HINT_RE = re.compile(
    r"cuda out of memory|sha-?256 mismatch|400 bad request|403 forbidden|404 not found|\b(?:fatal|error):\s|segmentation fault|\bkilled\b",
    re.I,
)
_LOG_NOISE_RE = re.compile(
    r"^(?:\[SALVAGED\]|\[colab_runner\]\s*(?:remote worker exited\b|Artifact recovery failed|Stop failed|Remote cleanup failed|Poll command failed)"
    r"|\[colab\]\s*(?:A new version of Colab CLI|Run 'colab update'|To silence this check)"
    r"|\[pool\]\s*Switched Colab account\b"
    r"|Traceback \(most recent call last\):|File \".*\", line \d+|During handling of the above exception|The above exception was the direct cause|[~^]+$)"
)
_INFRA_NOTE_RE = re.compile(
    r"^(?:exceeded max_wait_sec|dependency\s+\S+|lease forcibly released|cancelled\b"
    r"|allocation failed|worker timed out|cannot start runner|cannot launch\b"
    r"|runner exited unexpectedly|remote session vanished|detached\b|reattach(?:ing|ed)\b|local watcher lost)",
    re.I,
)
_DETACH_NOTE_TOKENS = (
    "awaiting reattach",
    "awaiting remote probe",
    "awaiting artifact recovery",
    "local watcher lost",
)

# Capacity in GiB, BF16 FLOP/s, and memory bandwidth in bytes/s.
GPU_LIMITS = {"H100": (80.0, 989e12, 3.35e12), "A100": (40.0, 312e12, 1.555e12),
              "G4": (48.0, 200e12, 800e9), "L4": (22.5, 121e12, 300e9), "T4": (15.0, 65e12, 300e9)}

# Approximate Google Colab compute-unit burn rate per hour (for cost planning only).
CU_RATES = {
    "H100": 15.0, "A100": 8.5, "G4": 5.5, "L4": 3.5, "T4": 1.5,
    "CPU_HIGHMEM": 0.5, "CPU": 0.1, "LOCAL": 0.0,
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
        t_bw_us = max(float(roofs["hbm_bandwidth"]), float(roofs["pcie_and_vram_spill"]))
        t_floor_us = max(float(spec.T_crit_solo_s) * 1e6, float(solo["T_concurrent_floor_us"]), 1e-6)
        t_step_us = max(float(spec.T_eager_solo_s) * 1e6, t_floor_us, t_comp_us, t_bw_us, 1e-6)
        t_ser_us = max(0.0, t_step_us - max(t_comp_us, t_bw_us), float(rep.get("T_serial_us", 0.0)))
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


def _strip_ansi(text: str | None) -> str:
    return _ANSI_ESCAPE_RE.sub("", text or "")


def _clean_cli_text(text: str | None) -> str:
    return " ".join(_RICH_BOX_RE.sub(" ", _strip_ansi(text)).split())


def _timestamp_age_sec(raw_ts: str | None, *, now_ts: float | None = None) -> float | None:
    s = str(raw_ts or "").strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        ts_epoch = dt.timestamp()
    except (ValueError, OSError, OverflowError):
        return None
    ref = time.time() if now_ts is None else float(now_ts)
    return max(0.0, ref - ts_epoch)


def _job_age_sec(job, *, now_ts: float | None = None) -> float:
    keys = set(job.keys())
    raw = (job["started_at"] if "started_at" in keys and job["started_at"] else None) or (
        job["created_at"] if "created_at" in keys else None
    )
    age = _timestamp_age_sec(raw, now_ts=now_ts)
    return 0.0 if age is None else age


def _extract_pool_sessions(entries) -> set[str]:
    names: set[str] = set()
    if isinstance(entries, list):
        for item in entries:
            if isinstance(item, str) and item.strip():
                names.add(item.strip())
            elif isinstance(item, dict):
                val = str(item.get("name") or item.get("session") or "").strip()
                if val:
                    names.add(val)
    elif isinstance(entries, dict):
        for k, v in entries.items():
            if isinstance(v, list):
                names.update(_extract_pool_sessions(v))
            elif isinstance(v, dict):
                val = str(v.get("name") or v.get("session") or k or "").strip()
                if val:
                    names.add(val)
    return names


def _pool_inspection_complete(pool: dict | None, account: str | None = None) -> bool:
    if not isinstance(pool, dict):
        return False
    si = pool.get("server_inspection")
    if not isinstance(si, dict) or si.get("complete") is not True:
        return False
    errs = si.get("errors")
    if isinstance(errs, dict) and account and account in errs:
        return False
    inspected_accounts = si.get("accounts")
    if isinstance(inspected_accounts, list) and inspected_accounts and account:
        if account not in inspected_accounts:
            return False
    return True


def _session_absent_from_complete_pool(pool: dict | None, session: str | None, account: str | None = None) -> bool:
    sess = str(session or "").strip()
    if not sess or not _pool_inspection_complete(pool, account):
        return False
    if sess in _extract_pool_sessions(pool.get("vanished")):
        return True
    live_sessions = _extract_pool_sessions(pool.get("sessions")) | _extract_pool_sessions(pool.get("server"))
    return sess not in live_sessions


def _session_missing(result) -> bool:
    flat = _clean_cli_text(f"{result.stderr or ''}\n{result.stdout or ''}")
    return bool(result.returncode and re.search(
        r"(?:session|runtime|assignment)\b.{0,160}?\b(?:not found|not in (?:the )?pool|does not exist|no longer exists|vanished|unknown|expired|unallocated)\b"
        r"|(?:unknown|no such|no active|missing) (?:colab )?(?:session|runtime|assignment)", flat, re.I))


def _salvaged(job) -> int:
    salvage_dir = Path(job["out_dir"]) / "_salvaged"
    if not salvage_dir.is_dir():
        return 0
    return sum(
        1 for p in salvage_dir.rglob("*")
        if p.is_file() and p.stat().st_size > 0
        and p.name.lower() != "run.log" and p.suffix.lower() != ".log"
    )


def _extract_error_from_log(log_path: Path, rc: int, *, prefix: str = "runner") -> str:
    if rc == 0:
        return f"{prefix} exited 0"
    try:
        with log_path.open("rb") as fh:
            size = fh.seek(0, os.SEEK_END)
            fh.seek(max(0, size - 65536))
            raw = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return f"{prefix} exited {rc}"
    cleaned = []
    runner_msgs = []
    for line in raw.splitlines():
        s = _strip_ansi(line).strip()
        if not s:
            continue
        if s.startswith("[worker]"):
            s = s[len("[worker]"):].strip()
        if not s or _LOG_NOISE_RE.search(s):
            continue
        if s.startswith("[colab_runner]"):
            msg = s[len("[colab_runner]"):].strip()
            if msg:
                runner_msgs.append(msg)
            continue
        cleaned.append(s)
    chosen = ""
    for line in reversed(cleaned):
        if _EXC_LINE_RE.match(line) or _ERR_HINT_RE.search(line):
            chosen = line
            break
    if not chosen and runner_msgs:
        chosen = runner_msgs[-1]
    if not chosen and cleaned:
        chosen = cleaned[-1]
    if not chosen:
        return f"{prefix} exited {rc}"
    summary = " ".join(chosen.split())[:220]
    return f"exit {rc}: {summary}"


def _root_error_signature(note: str) -> str:
    text = " ".join(str(note or "").split()).strip()
    if not text:
        return ""
    text = re.sub(r"^(?:exit\s+\d+|(?:runner|local)\s+exited\s+\d+)\s*:\s*", "", text, flags=re.I).strip()
    if not text or _INFRA_NOTE_RE.search(text):
        return ""
    text = re.sub(r"0x[0-9a-fA-F]+", "0xADDR", text)
    text = re.sub(r"\bjob_\d{8}_\d{6}_[0-9a-fA-F]{6}\b", "job_ID", text)
    return text


def _walk_size_bytes(path: Path, label_prefix: str, items: list[tuple[int, str]], seen: set[Path]):
    try:
        resolved = path.resolve()
    except OSError:
        return 0
    if path.is_symlink() or not path.exists():
        return 0
    if path.is_file():
        if resolved in seen:
            return 0
        seen.add(resolved)
        sz = path.stat().st_size
        items.append((sz, label_prefix))
        return sz
    total = 0
    for cur_root, dirs, files in os.walk(path):
        dirs[:] = [d for d in dirs if d not in _PACK_IGNORE_DIRS and not (Path(cur_root) / d).is_symlink()]
        for fname in files:
            if fname.endswith(".pyc"):
                continue
            fp = Path(cur_root) / fname
            if fp.is_symlink():
                continue
            try:
                rfp = fp.resolve()
                if rfp in seen:
                    continue
                seen.add(rfp)
                sz = fp.stat().st_size
            except OSError:
                continue
            total += sz
            rel = fp.relative_to(path).as_posix()
            items.append((sz, f"{label_prefix}/{rel}"))
    return total


def _estimate_pack_bytes(repo: Path, pack: str, extra_pack_serialized: str, data_files: str) -> tuple[int, list[tuple[int, str]]]:
    total = 0
    items: list[tuple[int, str]] = []
    seen: set[Path] = set()
    for part in (pack or "").split(","):
        part = part.strip()
        if not part:
            continue
        entries = [part] if (repo / part).exists() else part.split()
        for entry in entries:
            rel = Path(entry)
            if rel.anchor or ".." in rel.parts:
                continue
            src = repo / rel
            if src.exists():
                total += _walk_size_bytes(src, rel.as_posix(), items, seen)
    for item in (extra_pack_serialized or "").split(","):
        item = item.strip()
        if not item:
            continue
        src_s, dest_s = item.split("::", 1) if "::" in item else (item, Path(item).name)
        src_p = Path(src_s)
        if src_p.exists():
            total += _walk_size_bytes(src_p, dest_s, items, seen)
    for item in (data_files or "").split(","):
        item = item.strip()
        if not item:
            continue
        rel = Path(item)
        if rel.anchor or ".." in rel.parts:
            continue
        src = repo / rel
        if src.is_file():
            total += _walk_size_bytes(src, f"data/{rel.name}", items, seen)
    items.sort(key=lambda pair: pair[0], reverse=True)
    return total, items[:3]


def _stage_extra_pack(stage: Path, extra_pack_serialized: str):
    if not extra_pack_serialized:
        return
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", ".git", ".pytest_cache", ".mypy_cache")
    for item in extra_pack_serialized.split(","):
        item = item.strip()
        if not item:
            continue
        src_s, dest_s = item.split("::", 1) if "::" in item else (item, Path(item).name)
        src_p = Path(src_s)
        dst = stage / Path(dest_s)
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src_p.is_dir():
            shutil.copytree(src_p, dst, dirs_exist_ok=True, ignore=ignore)
        else:
            shutil.copy2(src_p, dst)


def _stage_data_files(repo: Path, stage: Path, data_files: str):
    if not data_files:
        return
    (stage / "data").mkdir(exist_ok=True)
    for item in data_files.split(","):
        item = item.strip()
        if not item:
            continue
        rel = Path(item)
        src = (repo / rel).resolve()
        if rel.anchor or ".." in rel.parts or not src.is_relative_to(repo) or not src.is_file():
            raise ValueError(f"data file must be a repo-relative file: {item}")
        dst = stage / "data" / rel.name
        if dst.exists() and rel != Path("data") / rel.name:
            raise ValueError(f"duplicate packed data basename: {rel.name}")
        shutil.copy2(src, dst)


def _run_preflight_smoke(script: str, repo: Path, pack: str, extra_pack_serialized: str, data_files: str,
                         smoke_args: list[str], *, expect_ckpt: bool, expect_json: bool):
    guard = runpy.run_path(str(ops_common.GATE_SCRIPTS / "torch_guard.py"))
    if not extra_pack_serialized and not data_files:
        return guard["run_isolated_smoke"](
            script, repo_root=repo, pack_paths=[pack], smoke_args=smoke_args,
            expect_ckpt=expect_ckpt, expect_json=expect_json,
        )
    with tempfile.TemporaryDirectory() as tmp:
        stage, out_dir = Path(tmp) / "stage", Path(tmp) / "smoke_out"
        stage.mkdir()
        out_dir.mkdir()
        guard["_copy_pack"](repo, stage, [pack])
        _stage_extra_pack(stage, extra_pack_serialized)
        _stage_data_files(repo, stage, data_files)
        entry = (stage / script).resolve()
        if not entry.is_relative_to(stage.resolve()) or not entry.is_file():
            raise FileNotFoundError(f"entry script not in packed stage: {script}")
        return guard["_run_smoke"](
            entry, stage, out_dir, isolated=True, smoke_args=smoke_args,
            expect_ckpt=expect_ckpt, expect_json=expect_json,
            python_exe=sys.executable, timeout=300,
        )


def _append_train_out_extra_pack(extra_pack_serialized: str, dep_out_dir: Path, job_out_dir: Path) -> str:
    if not dep_out_dir.is_dir():
        return extra_pack_serialized
    existing_items = [p.strip() for p in (extra_pack_serialized or "").split(",") if p.strip()]
    existing_dests = {p.split("::", 1)[1].strip("/") for p in existing_items if "::" in p}
    if "train_out" in existing_dests:
        return extra_pack_serialized
    dep_res = dep_out_dir.resolve()
    job_res = job_out_dir.resolve()
    skip_names = {"_salvaged", "_checkpoints", "run.log"}
    added = []
    for child in sorted(dep_res.iterdir()):
        if child.name in skip_names or child.is_symlink():
            continue
        child_res = child.resolve()
        if job_res == child_res or job_res.is_relative_to(child_res):
            continue
        added.append(f"{child_res}::train_out/{child.name}")
    return ",".join([*existing_items, *added])


def _compute_inputs_sha256(repo: Path, script: str, pack: str, extra_pack_serialized: str = "", data_files: str = "") -> str:
    h = hashlib.sha256()
    seen: set[Path] = set()
    entries: list[tuple[str, Path]] = []

    def _add_path(label: str, path: Path) -> None:
        try:
            rp = path.resolve()
        except OSError:
            return
        if not rp.exists():
            entries.append((f"MISSING:{label}", rp))
            return
        if rp.is_file():
            if rp not in seen:
                seen.add(rp)
                entries.append((label, rp))
        elif rp.is_dir():
            for child in sorted(rp.rglob("*")):
                if any(part in _PACK_IGNORE_DIRS for part in child.parts) or child.suffix == ".pyc":
                    continue
                if child.is_file():
                    rc = child.resolve()
                    if rc not in seen:
                        seen.add(rc)
                        rel = child.relative_to(rp).as_posix()
                        entries.append((f"{label}/{rel}", rc))

    if script:
        _add_path(f"script:{script}", repo / script)
    for raw in (pack or "").split(","):
        item = raw.strip()
        if item:
            _add_path(f"pack:{item}", repo / item)
    for raw in (extra_pack_serialized or "").split(","):
        item = raw.strip()
        if not item:
            continue
        src_s, dest_s = item.split("::", 1) if "::" in item else (item, Path(item).name)
        src_p = Path(src_s.strip())
        if not src_p.is_absolute():
            src_p = repo / src_p
        _add_path(f"extra:{dest_s}", src_p)
    for raw in (data_files or "").split(","):
        item = raw.strip()
        if item:
            _add_path(f"data:{item}", repo / item)

    for label, path in sorted(entries, key=lambda kv: kv[0]):
        h.update(label.encode("utf-8"))
        h.update(b"\0")
        if not label.startswith("MISSING:") and path.is_file():
            try:
                h.update(path.read_bytes())
            except OSError:
                h.update(b"<UNREADABLE>")
        h.update(b"\0")
    return h.hexdigest()


def _check_launch_input_drift(job) -> str:
    """Verify current workspace script/packed inputs match submit-time smoke-verified SHA-256."""
    keys = set(job.keys())
    expected_inputs = str(job["inputs_sha256"] or "") if "inputs_sha256" in keys else ""
    expected_script = str(job["script_sha256"] or "") if "script_sha256" in keys else ""
    if not expected_inputs and not expected_script:
        return ""
    repo = Path(job["repo_root"])
    script = str(job["script"] or "")
    if not script:
        return ""
    script_path = (repo / script).resolve()
    if not script_path.is_file():
        return f"input drift detected before launch: script missing ({script})"
    if expected_script:
        actual_script = hashlib.sha256(script_path.read_bytes()).hexdigest()
        if actual_script != expected_script:
            return (
                f"input drift detected since submit/smoke for {script}: "
                f"expected sha256={expected_script[:12]}, got {actual_script[:12]}; resubmit after verifying"
            )
    if expected_inputs:
        actual_inputs = _compute_inputs_sha256(
            repo, script, str(job["pack"] or ""),
            str(job["extra_pack"] or "") if "extra_pack" in keys else "",
            str(job["data_files"] or ""),
        )
        if actual_inputs != expected_inputs:
            return (
                f"packed input drift detected since submit/smoke for {script}: "
                f"expected bundle sha256={expected_inputs[:12]}, got {actual_inputs[:12]}; resubmit after verifying"
            )
    return ""


def is_gpu_cooled_down(db, account, gpu, *, now_ts=None):
    now_ts = time.time() if now_ts is None else now_ts
    row = db.execute("SELECT cooldown_until, last_error FROM gpu_cooldowns WHERE account=? AND gpu=?",
                     (account, gpu)).fetchone()
    if row and row["cooldown_until"] > now_ts:
        return True, row["cooldown_until"] - now_ts, row["last_error"]
    return False, 0.0, ""


def record_gpu_failure(db, account, gpu, reason, *, severe=False, entitlement=False, transport=False, now_ts=None):
    now_ts = time.time() if now_ts is None else now_ts
    row = db.execute("SELECT fail_count FROM gpu_cooldowns WHERE account=? AND gpu=?", (account, gpu)).fetchone()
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
        db.execute("""INSERT INTO gpu_cooldowns (account, gpu, fail_count, cooldown_until, last_error)
                      VALUES (?, ?, ?, ?, ?)
                      ON CONFLICT(account, gpu) DO UPDATE SET
                        fail_count=excluded.fail_count,
                        cooldown_until=excluded.cooldown_until,
                        last_error=excluded.last_error""",
                   (account, gpu, count, now_ts + duration, str(reason)[:120]))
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
    db.execute("DELETE FROM alloc_attempts WHERE ts < ?", (cutoff,))
    used = int(db.execute("SELECT count(*) FROM alloc_attempts WHERE account=? AND ts >= ?",
                          (account, cutoff)).fetchone()[0])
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
    rows = db.execute("SELECT account, gpu, fail_count, cooldown_until, last_error FROM gpu_cooldowns WHERE cooldown_until > ? ORDER BY cooldown_until DESC",
                      (now_ts,)).fetchall()
    return [
        {"account": r["account"], "gpu": r["gpu"], "fail_count": r["fail_count"],
         "remaining_sec": round(r["cooldown_until"] - now_ts, 1), "reason": r["last_error"]}
        for r in rows
    ]
