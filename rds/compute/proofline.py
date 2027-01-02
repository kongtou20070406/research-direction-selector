"""Single source of truth for Proofline zero-GPU discovery, GPU spec registry, and efficiency gate."""

from __future__ import annotations

import importlib
import importlib.util
import math
import os
import sys
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import Any

from rds.kernel import profile as _kprof

sys.dont_write_bytecode = True

REPO_ROOT = Path(__file__).resolve().parents[2]

# Architecture peak reference specs: (substring, bf16/fp16 TFLOP/s, fp32 TFLOP/s, HBM GB/s).
GPU_ARCH_SPECS: tuple[tuple[str, float, float, float], ...] = (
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

# Colab-specific tier limits: (VRAM GiB, BF16 FLOP/s, HBM bandwidth bytes/s).
COLAB_GPU_LIMITS: dict[str, tuple[float, float, float]] = {
    "H100": (80.0, 989e12, 3.35e12),
    "A100": (40.0, 312e12, 1.555e12),
    "G4": (48.0, 200e12, 800e9),
    "L4": (22.5, 121e12, 300e9),
    "T4": (15.0, 65e12, 300e9),
}

PROOFLINE_FIELDS: frozenset[str] = frozenset({
    "W_tc_flops",
    "W_alu_flops",
    "W_sfu_flops",
    "Q_hbm_cold_bytes",
    "Q_l2_reused_bytes",
    "l2_working_set_bytes",
    "peak_vram_bytes",
    "T_crit_solo_s",
    "n_kernels",
})

_EXPLICIT_ROOTS_ADDED: set[Path] = set()
_NATIVE_PROOF_CACHE: dict[Path, dict[str, Any]] = {}


def _profile_str(key: str, default: str = "") -> str:
    try:
        return _kprof.profile_str(key, default)
    except Exception:
        return default


def estimate_gpu_perf(name: str) -> dict[str, Any]:
    """Return architecture peak reference specs (TFLOP/s & HBM GB/s) for a GPU name."""
    low = (name or "").lower()
    for pat, fp16, fp32, bw in GPU_ARCH_SPECS:
        if pat in low:
            return {"fp16_tflops": fp16, "fp32_tflops": fp32, "hbm_gb_s": bw, "source": "arch_spec"}
    return {"fp16_tflops": 30.0, "fp32_tflops": 10.0, "hbm_gb_s": 250.0, "source": "unknown_gpu_fallback"}


def candidate_proofline_roots(repo_root: Path | None = None) -> tuple[list[Path], bool]:
    """Return `(candidate_roots, is_explicit)` for discovering an optional Proofline checkout."""
    profile_root = _profile_str("proofline_root", "")
    explicit = (
        os.environ.get("RDS_PROOFLINE_ROOT")
        or os.environ.get("PROOFLINE_ROOT")
        or profile_root
    ).strip()
    if explicit:
        if explicit.lower() in {"0", "false", "none", "off"}:
            return [], True
        cand = Path(explicit).expanduser()
        if cand.name == "proofline" and (cand / "__init__.py").is_file():
            cand = cand.parent
        return [cand], True
    roots: list[Path] = []
    for base in (REPO_ROOT, repo_root):
        if base is None:
            continue
        try:
            parent = Path(base).expanduser().resolve().parent
        except OSError:
            continue
        for sibling in ("proofline-v3", "proofline"):
            sib = parent / sibling
            if (sib / "proofline" / "__init__.py").is_file() and sib not in roots:
                roots.append(sib)
    return roots, False


def _stash_native_proofline() -> None:
    """Stash single-phase C++ proofline._native + submodules before eviction (CPython cannot re-init them)."""
    native = sys.modules.get("proofline._native")
    root_mod = sys.modules.get("proofline")
    nfile = getattr(native, "__file__", None) if native is not None else None
    rfile = getattr(root_mod, "__file__", None) if root_mod is not None else None
    if not (nfile and rfile and str(nfile).lower().endswith((".pyd", ".so"))):
        return
    try:
        pkg_root = Path(rfile).resolve().parent.parent
    except OSError:
        return
    snap = {k: v for k, v in sys.modules.items() if k == "proofline" or k.startswith("proofline.")}
    if snap:
        _NATIVE_PROOF_CACHE[pkg_root] = snap


def _restore_native_proofline(cand_root: Path) -> Any | None:
    try:
        key = cand_root.resolve()
    except OSError:
        return None
    snap = _NATIVE_PROOF_CACHE.get(key)
    if not snap:
        return None
    root_mod = snap.get("proofline")
    rfile = getattr(root_mod, "__file__", None) if root_mod is not None else None
    if not rfile or not Path(rfile).is_file():
        _NATIVE_PROOF_CACHE.pop(key, None)
        return None
    _evict_proofline_modules()
    sys.modules.update(snap)
    return root_mod


def _evict_proofline_modules() -> None:
    _stash_native_proofline()
    for mod_name in [k for k in sys.modules if k == "proofline" or k.startswith("proofline.")]:
        sys.modules.pop(mod_name, None)


def _purge_stale_explicit_roots(keep: Path | None = None) -> None:
    """Remove previously injected explicit proofline roots from sys.path/sys.modules when no longer active."""
    keep_res = keep.resolve() if keep is not None else None
    cached = sys.modules.get("proofline")
    cfile = getattr(cached, "__file__", None) if cached is not None else None
    cpath = Path(cfile).resolve() if cfile else None
    for stale in list(_EXPLICIT_ROOTS_ADDED):
        if keep_res is not None and stale == keep_res:
            continue
        stale_s = str(stale)
        sys.path[:] = [
            p for p in sys.path
            if p != stale_s and not (p and Path(p).expanduser().resolve() == stale)
        ]
        if cpath is not None and cpath.is_relative_to(stale):
            _evict_proofline_modules()
            cpath = None
        _EXPLICIT_ROOTS_ADDED.discard(stale)


def _probe_proofline_module(mod: Any) -> bool:
    """Verify lazy proofline exports (and any required C++ _native backend) actually load."""
    try:
        if not (hasattr(mod, "GPU_PRESETS") or hasattr(mod, "parse_device_spec")):
            return False
        for attr in ("diagnose", "workload_from_module"):
            getattr(mod, attr, None)
        return True
    except (ImportError, OSError, RuntimeError):
        return False


def load_proofline(
    repo_root: Path | None = None,
    *,
    root: Path | None = None,
    require_torch: bool = False,
    warn_prefix: str = "",
):
    """Import proofline if installed or discoverable via env/profile/sibling checkout (fail-closed on stale native)."""
    eff_root = repo_root if repo_root is not None else root
    roots, is_explicit = candidate_proofline_roots(eff_root)
    _purge_stale_explicit_roots(keep=(roots[0] if (is_explicit and roots) else None))
    if is_explicit:
        if not roots or not (roots[0] / "proofline" / "__init__.py").is_file():
            if warn_prefix:
                print(f"{warn_prefix}: proofline root unavailable", file=sys.stderr)
            return None
        root_res = roots[0].resolve()
        _EXPLICIT_ROOTS_ADDED.add(root_res)
        root_str = str(root_res)
        if root_str in sys.path:
            sys.path.remove(root_str)
        sys.path.insert(0, root_str)
    cached = sys.modules.get("proofline")
    if cached is not None:
        cfile = getattr(cached, "__file__", None)
        cpath = Path(cfile).resolve() if cfile else None
        stale_file = cpath is not None and not cpath.is_file()
        wrong_explicit = is_explicit and roots and (cpath is None or not cpath.is_relative_to(roots[0].resolve()))
        tmp_dir = Path(tempfile.gettempdir()).resolve()
        stale_temp_shadow = (
            not is_explicit and bool(roots) and cpath is not None
            and cpath.is_relative_to(tmp_dir)
            and not any(r.resolve().is_relative_to(tmp_dir) for r in roots)
        )
        empty_presets = isinstance(getattr(cached, "GPU_PRESETS", None), dict) and not getattr(cached, "GPU_PRESETS")
        if stale_file or wrong_explicit or stale_temp_shadow or (roots and empty_presets):
            _evict_proofline_modules()

    def _try_import(cand_root: Path | None = None) -> object | None:
        if require_torch:
            importlib.import_module("torch")
        if cand_root is not None and sys.modules.get("proofline") is None:
            restored = _restore_native_proofline(cand_root)
            if restored is not None and _probe_proofline_module(restored):
                return restored
        if sys.modules.get("proofline") is None and cand_root is None:
            spec = importlib.util.find_spec("proofline")
            if spec and spec.origin:
                restored = _restore_native_proofline(Path(spec.origin).resolve().parent.parent)
                if restored is not None and _probe_proofline_module(restored):
                    return restored
        mod = importlib.import_module("proofline")
        if _probe_proofline_module(mod):
            return mod
        _evict_proofline_modules()
        raise ImportError(
            "proofline imported but lazy/native backend failed to initialize "
            "(rebuild native extension, e.g. `pip install -e <proofline_dir>`)"
        )

    try:
        return _try_import(roots[0] if (is_explicit and roots) else None)
    except ImportError as first_exc:
        if not is_explicit:
            for cand in roots:
                cand_str = str(cand)
                if cand_str not in sys.path:
                    sys.path.insert(0, cand_str)
                _evict_proofline_modules()
                try:
                    return _try_import(cand)
                except ImportError:
                    continue
        if warn_prefix:
            print(f"{warn_prefix}: {first_exc}", file=sys.stderr)
        return None


def proofline_gpu_for_tier(proofline: Any, gpu_tier: str, *, local_preset: str = ""):
    """Resolve Proofline GPU preset for a Colab/local tier preserving Colab hardware capacities."""
    tier = (gpu_tier or "A100").strip().upper()
    presets = proofline.GPU_PRESETS
    if tier == "LOCAL":
        configured = (
            local_preset
            or os.environ.get("RDS_LOCAL_GPU_PRESET")
            or os.environ.get("PROOFLINE_LOCAL_GPU_PRESET")
            or _profile_str("local_gpu_preset", "")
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
        cap, flops, bw = COLAB_GPU_LIMITS["A100"]
        return replace(presets["a100"], name="A100-40G", vram_gb=cap, F=flops, BW=bw)
    if tier == "G4":
        if "g4" in presets:
            return presets["g4"]
        cap, flops, bw = COLAB_GPU_LIMITS["G4"]
        base = presets.get("l40s") or presets["l4"]
        return replace(base, name="G4", F=flops, F_fp32=flops / 3.0, BW=bw, vram_gb=cap)
    if tier == "L4":
        cap, flops, bw = COLAB_GPU_LIMITS["L4"]
        return replace(presets["l4"], vram_gb=cap, F=flops, BW=bw)
    if tier == "T4":
        cap, flops, bw = COLAB_GPU_LIMITS["T4"]
        return replace(presets["t4"], vram_gb=cap, F=flops, BW=bw)
    return presets.get(tier.lower(), presets["a100"])


def evaluate_efficiency_gate(
    *,
    smoke_step_ms: float | None,
    floor_step_ms: float | None,
    est_total_min: float = 0.0,
    max_floor_ratio: float = 3.0,
    min_gate_min: float = 15.0,
    eager_step_ms: float | None = None,
    host_sync_ops: int = 0,
    external_bottleneck: str = "",
    objective: str = "balanced",
    peak_vram_gb: float | None = None,
    vram_cap_gb: float | None = None,
    disable_vram_tradeoff: bool = False,
    data_fill: str = "natural",
) -> dict[str, Any]:
    """Zero-GPU pre-run physical simulation gate (VRAM cap, time-vs-VRAM objective toggle, and natural-fill check)."""
    if max_floor_ratio <= 0 or not math.isfinite(max_floor_ratio):
        raise ValueError(f"max_floor_ratio must be positive finite (got {max_floor_ratio})")
    obj = (objective or "balanced").strip().lower()
    if obj not in ("time", "vram", "balanced"):
        raise ValueError(f"objective must be one of time, vram, balanced (got {objective!r})")
    fill = (data_fill or "natural").strip().lower()
    dist_warn = (
        f"FAKETENSOR_NON_NATURAL_FILL ({fill}): synthetic zero/uniform FakeTensor fill distorts value-dependent "
        "branching, sparsity, and numerical range; validate on natural input distributions before long runs."
        if fill in ("fake_zero", "fake_uniform")
        else ""
    )
    vram_util: float | None = None
    vram_advisory = ""
    if peak_vram_gb is not None and vram_cap_gb is not None and peak_vram_gb > 0 and vram_cap_gb > 0:
        vram_util = round(float(peak_vram_gb) / float(vram_cap_gb), 3)
        if peak_vram_gb > vram_cap_gb:
            return {
                "ok": False, "action": "vram_oom_blocked", "objective": obj,
                "peak_vram_gb": round(float(peak_vram_gb), 3), "vram_cap_gb": round(float(vram_cap_gb), 3),
                "vram_utilization": vram_util, "disable_vram_tradeoff": bool(disable_vram_tradeoff),
                **({"distribution_warning": dist_warn} if dist_warn else {}),
                "recommendations": [
                    f"Predicted/smoke peak VRAM ({peak_vram_gb:.2f} GB) exceeds cap ({vram_cap_gb:.2f} GB).",
                    "Enable activation checkpointing/rematerialization, fused backward, or micro-batching (`--objective vram` / `proofline fit`).",
                ],
            }
        if vram_util < 0.20 and (est_total_min <= 0 or est_total_min >= min_gate_min):
            vram_advisory = f"VRAM utilization is {round(vram_util * 100, 1)}% (<20%); check `proofline fit` for larger batch or multi-slot concurrency."

    vram_tradeoff_active = (obj == "vram") and (not disable_vram_tradeoff)
    eff_ratio_cap = round(max(max_floor_ratio, max_floor_ratio * 1.5), 3) if vram_tradeoff_active else max_floor_ratio
    meta_extra = {
        "objective": obj, "disable_vram_tradeoff": bool(disable_vram_tradeoff),
        **({"vram_utilization": vram_util, "peak_vram_gb": peak_vram_gb, "vram_cap_gb": vram_cap_gb} if vram_util is not None else {}),
        **({"vram_advisory": vram_advisory} if vram_advisory else {}),
        **({"distribution_warning": dist_warn} if dist_warn else {}),
    }
    has_ratio = bool(smoke_step_ms and floor_step_ms and floor_step_ms > 0)
    raw_ratio = round(float(smoke_step_ms) / float(floor_step_ms), 3) if has_ratio else None
    if est_total_min > 0 and est_total_min < min_gate_min:
        return {"ok": True, "action": "pass_short_run", "ratio": raw_ratio, "est_total_min": est_total_min, "min_gate_min": min_gate_min, **meta_extra, "recommendations": []}
    if external_bottleneck.strip():
        return {"ok": True, "action": "pass_external_bottleneck", "ratio": raw_ratio, "external_bottleneck": external_bottleneck.strip(), **meta_extra, "recommendations": []}
    if smoke_step_ms is None or floor_step_ms is None or floor_step_ms <= 0 or smoke_step_ms <= 0:
        return {
            "ok": True, "action": "skipped_missing_timing", "ratio": None,
            "note": "Provide both --smoke-step-ms and Proofline floor (--floor-step-ms or --proofline-target + --input-shape) to enforce 3x gate.",
            **meta_extra, "recommendations": [],
        }

    ratio = round(float(smoke_step_ms) / float(floor_step_ms), 3)
    if ratio <= eff_ratio_cap:
        act = "pass_vram_tradeoff" if (vram_tradeoff_active and ratio > max_floor_ratio) else "pass_efficient"
        return {
            "ok": True, "action": act, "smoke_step_ms": round(float(smoke_step_ms), 4),
            "floor_step_ms": round(float(floor_step_ms), 4), "ratio": ratio, "max_floor_ratio": eff_ratio_cap,
            **meta_extra, "recommendations": [],
        }

    recs: list[str] = []
    if host_sync_ops > 0:
        recs.append(f"Remove {host_sync_ops} host_sync op(s) (.item()/.cpu()/nonzero) inside the training step.")
    if eager_step_ms and smoke_step_ms > 1.5 * eager_step_ms:
        recs.append("Step exceeds eager floor (>1.5x T_eager): profile DataLoader, Python loops, or CPU overhead first.")
    if obj == "vram" and disable_vram_tradeoff:
        recs.append("VRAM rematerialization slack was disabled via --disable-vram-tradeoff; omit flag if trading recompute for VRAM.")
    recs.extend([
        "Vectorize inner Python loops, increase batch size toward Proofline B_free, and enable torch.compile.",
        "If still >3x after compile, run `proofline` advise_torch_graph + plan_fusion_blueprint before writing engine/ fused kernels.",
        "If an external CPU simulator dominates (>70%), pass --external-bottleneck '<reason>' to document the exemption explicitly.",
    ])
    return {
        "ok": False, "action": "optimize_before_run", "smoke_step_ms": round(float(smoke_step_ms), 4),
        "floor_step_ms": round(float(floor_step_ms), 4), "ratio": ratio, "max_floor_ratio": eff_ratio_cap,
        **meta_extra, "recommendations": recs,
    }
