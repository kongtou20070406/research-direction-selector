"""Single source of truth for Proofline zero-GPU discovery, GPU spec registry, and Layer-4 efficiency gates.

Consolidates:
- Proofline checkout discovery, C++23 `_native` fail-closed probe, and v2.3 capability inspection
- Canonical GPU hardware spec registry + Colab tier overrides (A100-40G, G4-48G, L4-22.5G, T4-15G)
- Layer-4 hardware Roofline diagnose/optimize/reconcile/benchmark_pair + 3x efficiency & VRAM-tradeoff gates.
"""

from __future__ import annotations

import contextlib
import importlib
import importlib.util
import io
import json
import math
import os
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import Any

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

GPUHUB_CLASS_DEFAULTS: dict[str, tuple[str, float]] = {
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

from rds.kernel import profile as _kprof

_PL_PYPROJECT_VER_RE = re.compile(r'^\s*version\s*=\s*"([^"]+)"', re.M)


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


_EXPLICIT_ROOTS_ADDED: set[Path] = set()
_NATIVE_PROOF_CACHE: dict[Path, dict[str, Any]] = {}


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
        has_presets = hasattr(mod, "GPU_PRESETS")
        has_parse = hasattr(mod, "parse_device_spec")
        if not (has_presets or has_parse):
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


def _read_proofline_version_from_root(root: Path | None) -> str:
    if root is None:
        return ""
    pp = root / "pyproject.toml"
    if pp.is_file():
        m = _PL_PYPROJECT_VER_RE.search(pp.read_text(encoding="utf-8-sig", errors="replace"))
        if m:
            return m.group(1).strip()
    init_p = root / "proofline" / "__init__.py"
    if init_p.is_file():
        m = re.search(
            r'__version__\s*=\s*["\']([^"\']+)["\']',
            init_p.read_text(encoding="utf-8-sig", errors="replace"),
        )
        if m:
            return m.group(1).strip()
    return ""


def probe_proofline_capabilities(repo_root: Path | None = None) -> dict[str, object]:
    """Inspect Proofline install, C++23 native backend health, v2.3+ capabilities, and self-hosted skill dir."""
    roots, is_explicit = candidate_proofline_roots(repo_root)
    _purge_stale_explicit_roots(keep=(roots[0] if (is_explicit and roots) else None))
    cli_path = shutil.which("proofline") or ""
    spec = importlib.util.find_spec("proofline") if not is_explicit else None
    source_root: Path | None = None
    if roots and (roots[0] / "proofline" / "__init__.py").is_file():
        source_root = roots[0].resolve()
    elif spec and spec.origin:
        orig = Path(spec.origin).resolve()
        if orig.parent.name == "proofline":
            source_root = orig.parent.parent

    installed = bool(source_root is not None or spec is not None or cli_path)
    skill_dir = ""
    if source_root is not None and (source_root / "proofline" / "skills" / "proofline" / "SKILL.md").is_file():
        skill_dir = str((source_root / "proofline" / "skills" / "proofline").resolve())

    mod = load_proofline(repo_root=repo_root)
    usable = mod is not None
    version = str(getattr(mod, "__version__", "") or "") if usable else _read_proofline_version_from_root(source_root)
    native_engine = False
    error = ""
    caps = {
        "diagnose": False,
        "optimize_module": False,
        "capture": False,
        "compile_export": False,
        "config_solve": False,
        "skill_cli": bool(cli_path or skill_dir),
        "concurrent_workloads": False,
    }
    if usable and mod is not None:
        try:
            importlib.import_module("proofline._native")
            native_engine = True
        except Exception:
            native_engine = False
        for key, attrs in (
            ("diagnose", ("diagnose",)),
            ("optimize_module", ("optimize_module",)),
            ("capture", ("capture",)),
            ("compile_export", ("compile", "export_source")),
            ("config_solve", ("load_config", "solve")),
            ("concurrent_workloads", ("analyze_concurrent_workloads", "ConcurrentWorkloadSpec")),
        ):
            try:
                caps[key] = all(hasattr(mod, a) for a in attrs)
            except Exception:
                caps[key] = False
        if not skill_dir:
            mod_file = getattr(mod, "__file__", "")
            if mod_file:
                cand_sk = Path(mod_file).resolve().parent / "skills" / "proofline"
                if (cand_sk / "SKILL.md").is_file():
                    skill_dir = str(cand_sk)
                    caps["skill_cli"] = True

    has_native_project = bool(
        source_root is not None
        and ((source_root / "CMakeLists.txt").is_file() or (source_root / "proofline" / "_native").exists())
    )
    needs_native_rebuild = bool(installed and not usable and has_native_project)
    rebuild_hint = ""
    if needs_native_rebuild and source_root is not None:
        rebuild_hint = f'python -m pip install -e "{source_root}"'
        error = "proofline C++23 _native extension not built for active Python"
    elif installed and not usable:
        error = "proofline found but failed lazy/native usability probe"

    return {
        "installed": installed,
        "usable": usable,
        "version": version,
        "source_root": str(source_root) if source_root is not None else "",
        "cli_path": cli_path,
        "native_engine": native_engine,
        "needs_native_rebuild": needs_native_rebuild,
        "rebuild_hint": rebuild_hint,
        "skill_dir": skill_dir,
        "capabilities": caps,
        "error": error,
    }


def format_proofline_env_status(repo_root: Path | None = None) -> tuple[str, str]:
    """Return `(level, label)` describing Proofline runtime/native-build health for `rds doctor`."""
    pr = probe_proofline_capabilities(repo_root=repo_root)
    if pr["usable"]:
        ver_s = f"(v{pr['version']})" if pr.get("version") else ""
        return ("OK", f"proofline=OK{ver_s}")
    if pr["needs_native_rebuild"]:
        return ("WARN", f"proofline=REBUILD_NEEDED(run `{pr['rebuild_hint']}`)")
    if pr["installed"]:
        return ("WARN", "proofline=UNUSABLE")
    return ("OK", "proofline=missing")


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


def parse_shape(raw: str) -> tuple[int, ...]:
    dims = tuple(int(tok.strip()) for tok in (raw or "").split(",") if tok.strip())
    if not dims or any(d <= 0 for d in dims):
        raise ValueError(f"invalid --input-shape: {raw!r}")
    return dims


def load_target_model(py_module: Path, target_name: str):
    ns = runpy.run_path(str(py_module))
    obj = ns.get(target_name)
    if obj is None or not callable(obj):
        raise ValueError(f"proofline target {target_name!r} not found or not callable in {py_module}")
    return obj()


def load_target_spec(spec: str, fallback_module: Path | None = None):
    """Load `file.py:factory` (or bare `factory` inside `fallback_module`), safe for Windows drive letters."""
    raw = str(spec or "").strip()
    is_bare_win_path = len(raw) >= 2 and raw[1] == ":" and raw.count(":") == 1
    if ":" in raw and not is_bare_win_path:
        mod_s, fn = raw.rsplit(":", 1)
        if mod_s and fn and fn.strip().isidentifier():
            return load_target_model(Path(mod_s), fn.strip())
    if fallback_module is not None and raw and raw.isidentifier():
        return load_target_model(fallback_module, raw)
    raise ValueError(
        f"invalid target spec {spec!r}; pass 'path/to/mod.py:factory' or combine bare factory with --py-module"
    )


def extract_proofline_bounds(pl: Any, model: Any, shape: tuple[int, ...], gpu_obj: Any, dtype: str) -> dict[str, Any]:
    """Extract Roofline + microarch bounds cleanly across Proofline v1.x (ZH phase_report) and v2.0+ (diagnose)."""
    info: dict[str, Any] = {
        "floor_step_ms": None,
        "eager_step_ms": None,
        "host_sync_ops": 0,
        "phase_report": {},
        "error": "",
    }
    t_fwd_us = t_train_us = t_abs_us = t_eager_us = 0.0
    bottleneck = ""
    diag_err: Exception | None = None
    if hasattr(pl, "diagnose"):
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                diag = pl.diagnose(model, shape, gpu=gpu_obj, dtype=dtype)
            if isinstance(diag, dict):
                t_fwd_us = float(diag.get("T_stage_fwd_us") or 0.0)
                t_train_us = float(diag.get("T_stage_train_us") or t_fwd_us or 0.0)
                t_eager_us = float(diag.get("T_eager_us") or 0.0)
                bottleneck = str(diag.get("binding") or diag.get("dominant_wall") or "")
                rf = diag.get("roofline") if isinstance(diag.get("roofline"), dict) else {}
                info["host_sync_ops"] = int(diag.get("host_sync_ops") or rf.get("host_sync_ops") or 0)
                pr_keys = (
                    "T_stage_fwd_us", "T_stage_train_us", "T_eager_us", "T_microarch_floor_us",
                    "binding", "dominant_wall", "wave_efficiency", "fits_in_vram",
                )
                info["phase_report"] = {k: diag.get(k) for k in pr_keys if k in diag}
                if isinstance(diag.get("top_prescriptions"), list):
                    info["top_prescriptions"] = diag["top_prescriptions"][:3]
        except Exception as exc:
            diag_err = exc
    if t_train_us <= 0.0 and hasattr(pl, "phase_report"):
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                rep = pl.phase_report(model, shape, gpu=gpu_obj, dtype=dtype)
            if isinstance(rep, dict):
                t_fwd_us = float(rep.get("T_stage_fwd_us") or (float(rep.get("理论最短_前向_秒") or 0.0) * 1e6) or 0.0)
                t_train_us = float(
                    rep.get("T_stage_train_us") or (float(rep.get("理论最短_训练一步_秒") or 0.0) * 1e6) or t_fwd_us or 0.0
                )
                t_abs_us = float(rep.get("T_abs_floor_us") or (float(rep.get("绝对极限_前向_秒") or 0.0) * 1e6) or 0.0)
                t_eager_us = float(rep.get("T_eager_us") or 0.0)
                bottleneck = str(rep.get("bottleneck") or rep.get("约束瓶颈") or bottleneck)
                info["host_sync_ops"] = int(rep.get("host_sync_ops") or info["host_sync_ops"] or 0)
                info["phase_report"] = {
                    "T_stage_fwd_us": round(t_fwd_us, 4),
                    "T_stage_train_us": round(t_train_us, 4),
                    **({"T_abs_floor_us": round(t_abs_us, 4)} if t_abs_us > 0 else {}),
                    **({"T_eager_us": round(t_eager_us, 4)} if t_eager_us > 0 else {}),
                    **({"bottleneck": bottleneck} if bottleneck else {}),
                }
        except Exception as exc:
            if diag_err is None:
                diag_err = exc
    if t_train_us <= 0.0 and diag_err is not None:
        info["error"] = f"proofline bounds extraction failed: {diag_err}"
    if info["host_sync_ops"] == 0 and hasattr(pl, "analyze"):
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                an = pl.analyze(model, shape, gpu_obj, quiet=True, dtype=dtype)
            if isinstance(an, dict):
                info["host_sync_ops"] = int(an.get("host_sync_ops") or 0)
        except Exception:
            pass
    info["floor_step_ms"] = round(t_train_us / 1000.0, 6) if t_train_us > 0 else None
    info["eager_step_ms"] = round(t_eager_us / 1000.0, 6) if t_eager_us > 0 else None
    return info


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
                "ok": False,
                "action": "vram_oom_blocked",
                "objective": obj,
                "peak_vram_gb": round(float(peak_vram_gb), 3),
                "vram_cap_gb": round(float(vram_cap_gb), 3),
                "vram_utilization": vram_util,
                "disable_vram_tradeoff": bool(disable_vram_tradeoff),
                **({"distribution_warning": dist_warn} if dist_warn else {}),
                "recommendations": [
                    f"Predicted/smoke peak VRAM ({peak_vram_gb:.2f} GB) exceeds cap ({vram_cap_gb:.2f} GB).",
                    "Enable activation checkpointing/rematerialization, fused backward, or micro-batching "
                    "(`--objective vram` / `proofline fit`).",
                ],
            }
        if vram_util < 0.20 and (est_total_min <= 0 or est_total_min >= min_gate_min):
            vram_advisory = (
                f"VRAM utilization is {round(vram_util * 100, 1)}% (<20%); "
                "check `proofline fit` for larger batch or multi-slot concurrency."
            )

    vram_tradeoff_active = (obj == "vram") and (not disable_vram_tradeoff)
    eff_ratio_cap = round(max(max_floor_ratio, max_floor_ratio * 1.5), 3) if vram_tradeoff_active else max_floor_ratio
    meta_extra = {
        "objective": obj,
        "disable_vram_tradeoff": bool(disable_vram_tradeoff),
        **({"vram_utilization": vram_util, "peak_vram_gb": peak_vram_gb, "vram_cap_gb": vram_cap_gb}
           if vram_util is not None else {}),
        **({"vram_advisory": vram_advisory} if vram_advisory else {}),
        **({"distribution_warning": dist_warn} if dist_warn else {}),
    }

    has_ratio = bool(smoke_step_ms and floor_step_ms and floor_step_ms > 0)
    raw_ratio = round(float(smoke_step_ms) / float(floor_step_ms), 3) if has_ratio else None
    if est_total_min > 0 and est_total_min < min_gate_min:
        return {
            "ok": True, "action": "pass_short_run", "ratio": raw_ratio,
            "est_total_min": est_total_min, "min_gate_min": min_gate_min,
            **meta_extra, "recommendations": [],
        }
    if external_bottleneck.strip():
        return {
            "ok": True, "action": "pass_external_bottleneck", "ratio": raw_ratio,
            "external_bottleneck": external_bottleneck.strip(),
            **meta_extra, "recommendations": [],
        }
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
            "ok": True, "action": act,
            "smoke_step_ms": round(float(smoke_step_ms), 4),
            "floor_step_ms": round(float(floor_step_ms), 4),
            "ratio": ratio, "max_floor_ratio": eff_ratio_cap,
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
        "ok": False, "action": "optimize_before_run",
        "smoke_step_ms": round(float(smoke_step_ms), 4),
        "floor_step_ms": round(float(floor_step_ms), 4),
        "ratio": ratio, "max_floor_ratio": eff_ratio_cap,
        **meta_extra, "recommendations": recs,
    }


def _check_triton_lint(pl: Any, triton_lint: Path, *, strict: bool, out: dict[str, Any]) -> None:
    lint_path = Path(triton_lint)
    if not lint_path.is_file():
        err = f"triton lint target not found: {lint_path}"
        out["triton_lint"] = {"target": str(lint_path), "checked": False, "ok": False, "error": err}
        out["ok"], out["error"] = False, err
        return
    if pl is None or not hasattr(pl, "lint_triton_kernel"):
        out["triton_lint"] = {"target": str(lint_path), "skipped": True}
        if strict:
            out["ok"], out["error"] = False, "proofline.lint_triton_kernel unavailable under --strict"
        return
    with contextlib.redirect_stdout(io.StringIO()):
        lrep = pl.lint_triton_kernel(str(lint_path))
    if isinstance(lrep, dict):
        findings = list(lrep.get("findings") or lrep.get("errors") or [])
        has_err = any(
            not isinstance(f, dict) or str(f.get("severity") or "error").lower() in ("error", "fail", "critical", "")
            for f in findings
        )
        lint_ok = bool(lrep.get("ok")) if "ok" in lrep else (not has_err)
    elif isinstance(lrep, (list, tuple)):
        findings = list(lrep)
        lint_ok = not any(
            not isinstance(f, dict) or str(f.get("severity") or "error").lower() in ("error", "fail", "critical", "")
            for f in findings
        )
    else:
        findings, lint_ok = [], bool(lrep)
    out["triton_lint"] = {"target": str(lint_path), "checked": True, "ok": lint_ok, "findings": findings}
    if not lint_ok:
        out["ok"] = False
        out["error"] = f"lint_triton_kernel failed on {lint_path.name} ({len(findings)} finding(s))"


def _check_verify_ptx(pl: Any, verify_ptx: str, *, strict: bool, out: dict[str, Any]) -> None:
    if pl is not None and hasattr(pl, "verify_ptx_kernel") and Path(verify_ptx).suffix.lower() == ".ptx":
        vrep, label = pl.verify_ptx_kernel(verify_ptx), "verify_ptx"
    elif pl is not None and hasattr(pl, "verify_triton_kernel"):
        vrep, label = pl.verify_triton_kernel(verify_ptx), "verify_triton_kernel"
    else:
        out["verify_ptx"] = {"target": verify_ptx, "skipped": True}
        if strict:
            out["ok"], out["error"] = False, "proofline verify-ptx unavailable under --strict"
        return
    st = str(vrep.get("status") or "ok").lower()
    out["verify_ptx"] = {"target": verify_ptx, "status": st}
    if st in ("fail", "parse_error") or (strict and (st == "inconclusive" or vrep.get("analysis_complete") is False)):
        out["ok"], out["error"] = False, f"{label} failed: {st}"


def run_proofline_hardware(
    *,
    hardware: str,
    py_module: Path | None,
    proofline_target: str = "",
    input_shape: str = "",
    dtype: str = "bf16",
    blueprint: bool = False,
    emit_tensorlean: bool = False,
    blueprint_out: Path | None = None,
    optimize: bool = False,
    optimize_depth: str = "warp",
    emit_triton: bool = False,
    optimize_out: Path | None = None,
    reconcile_ncu: Path | None = None,
    reconcile_ptxas: Path | None = None,
    reconcile_sass: Path | None = None,
    reconcile_inductor_cache: Path | None = None,
    bench_candidate: str = "",
    bench_backend: str = "cpu",
    max_regression_pct: float | None = None,
    allow_shared_gpu: bool = False,
    triton_lint: Path | None = None,
    verify_ptx: str = "",
    strict: bool = False,
    root: Path | None = None,
    import_fn=None,
) -> dict[str, Any]:
    """Run zero-GPU Proofline Layer-4 hardware roofline, optimization, reconcile, paired bench, lint, and PTX checks."""
    prev_cuda = os.environ.get("CUDA_VISIBLE_DEVICES")
    os.environ["CUDA_VISIBLE_DEVICES"] = ""
    try:
        pl = import_fn(root=root) if import_fn is not None else load_proofline(repo_root=root)
        pl_probe = probe_proofline_capabilities(repo_root=root)
        out: dict[str, Any] = {
            "ok": True,
            "hardware": hardware,
            "proofline_version": (
                str(getattr(pl, "__version__", "")) if pl is not None
                else (str(pl_probe.get("version") or "") or None)
            ),
            "proofline_capabilities": pl_probe["capabilities"],
            "needs_native_rebuild": bool(pl_probe.get("needs_native_rebuild")),
            "rebuild_hint": str(pl_probe.get("rebuild_hint") or ""),
            "floor_step_ms": None,
            "eager_step_ms": None,
            "host_sync_ops": 0,
        }
        has_reconcile = any((reconcile_ncu, reconcile_ptxas, reconcile_sass, reconcile_inductor_cache))
        gpu_obj = model = shape = opt_plan = None

        if pl is not None and py_module and proofline_target and input_shape:
            shape = parse_shape(input_shape)
            gpu_obj, _ = pl.parse_device_spec(hardware or "a100")
            model = load_target_model(py_module, proofline_target)
            binfo = extract_proofline_bounds(pl, model, shape, gpu_obj, dtype)
            out.update({
                "floor_step_ms": binfo["floor_step_ms"],
                "eager_step_ms": binfo["eager_step_ms"],
                "host_sync_ops": binfo["host_sync_ops"],
                "phase_report": binfo["phase_report"],
            })
            if binfo.get("error"):
                out["ok"], out["error"] = False, binfo["error"]
            if binfo.get("top_prescriptions"):
                out["top_prescriptions"] = binfo["top_prescriptions"]
            if blueprint and hasattr(pl, "plan_fusion_blueprint"):
                with contextlib.redirect_stdout(io.StringIO()):
                    bp = pl.plan_fusion_blueprint(
                        model, shape, gpu=gpu_obj, dtype=dtype, include_backward=True, emit_tensorlean=emit_tensorlean
                    )
                status = str(bp.get("status") or "ok")
                out["blueprint"] = {"status": status, "kernels": len(bp.get("kernels") or [])}
                if blueprint_out is not None:
                    blueprint_out.mkdir(parents=True, exist_ok=True)
                    (blueprint_out / f"{py_module.stem}.blueprint.json").write_text(
                        json.dumps(bp, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8"
                    )
                if status == "trace_error" or (strict and status == "infeasible"):
                    out["ok"], out["error"] = False, f"blueprint status={status}"
            if optimize:
                if hasattr(pl, "optimize_module"):
                    with contextlib.redirect_stdout(io.StringIO()):
                        opt_plan = pl.optimize_module(
                            model, shape, gpu=gpu_obj, dtype=dtype, depth=optimize_depth,
                            include_backward=True, emit_triton=emit_triton, use_z3=strict,
                            ncu_csv=str(reconcile_ncu) if reconcile_ncu else None,
                            ptxas_log=str(reconcile_ptxas) if reconcile_ptxas else None,
                            sass_dump=str(reconcile_sass) if reconcile_sass else None,
                            inductor_cache=str(reconcile_inductor_cache) if reconcile_inductor_cache else None,
                        )
                    out["optimize"] = {
                        "depth": opt_plan.get("depth", optimize_depth),
                        "arch": opt_plan.get("arch"),
                        "device": opt_plan.get("device"),
                        "bounds_summary_us": opt_plan.get("bounds_summary_us"),
                        "pareto_count": len(opt_plan.get("pareto_frontier") or []),
                        "has_triton_scaffold": bool(opt_plan.get("triton_scaffold")),
                        "evidence_tiers": opt_plan.get("evidence_tiers"),
                    }
                    dest_dir = optimize_out or blueprint_out
                    if dest_dir is not None:
                        dest_dir.mkdir(parents=True, exist_ok=True)
                        (dest_dir / f"{py_module.stem}.optimize.json").write_text(
                            json.dumps(opt_plan, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8"
                        )
                        if emit_triton and isinstance(opt_plan.get("triton_scaffold"), str) and opt_plan["triton_scaffold"].strip():
                            (dest_dir / f"{py_module.stem}.triton_scaffold.py").write_text(
                                opt_plan["triton_scaffold"], encoding="utf-8"
                            )
                else:
                    out["optimize"] = {"skipped": True, "note": "proofline.optimize_module requires Proofline >=2.0.0"}
                    if strict:
                        out["ok"], out["error"] = False, "proofline.optimize_module unavailable under --strict"
        elif hardware and not (has_reconcile or bench_candidate or triton_lint or verify_ptx):
            cli_bin = shutil.which("proofline")
            cli_cmd = [cli_bin] if cli_bin else ([sys.executable, "-m", "proofline.cli"] if pl is not None else [])
            if not cli_cmd:
                out["skipped"] = True
                out["note"] = (
                    f"proofline native backend needs rebuild; run `{out['rebuild_hint']}`."
                    if out["needs_native_rebuild"]
                    else "proofline not installed; install companion for Layer 4 Roofline."
                )
            elif py_module and proofline_target:
                cmd = [*cli_cmd, "check", f"{py_module}:{proofline_target}", "--gpu", hardware]
                if input_shape:
                    cmd.extend(["--input", input_shape])
                proc = subprocess.run(
                    cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90, check=False
                )
                out.update({
                    "ok": proc.returncode == 0,
                    "returncode": proc.returncode,
                    "stdout": (proc.stdout or "").strip()[:800],
                    "stderr": (proc.stderr or "").strip()[:800],
                })
            else:
                out["skipped"] = True
                out["note"] = (
                    "provide --py-module + --proofline-target + --input-shape "
                    "(or --reconcile-* / --bench-candidate) for Proofline Layer 4."
                )

        if strict and blueprint and "blueprint" not in out:
            out["ok"] = False
            out["error"] = out.get("error") or "--blueprint under --strict requires Proofline plus --py-module, --proofline-target, and --input-shape"
        if strict and optimize and "optimize" not in out:
            out["ok"] = False
            out["error"] = out.get("error") or "--optimize under --strict requires Proofline >=2.0.0 plus --py-module, --proofline-target, and --input-shape"

        if has_reconcile:
            missing_ev = [
                str(p) for p in (reconcile_ncu, reconcile_ptxas, reconcile_sass, reconcile_inductor_cache)
                if p is not None and not p.exists()
            ]
            if missing_ev:
                out["ok"], out["error"] = False, f"missing hardware evidence path(s): {', '.join(missing_ev)}"
            elif pl is not None and hasattr(pl, "reconcile_hardware_evidence"):
                if gpu_obj is None and hardware and hasattr(pl, "parse_device_spec"):
                    gpu_obj, _ = pl.parse_device_spec(hardware)
                with contextlib.redirect_stdout(io.StringIO()):
                    rec = pl.reconcile_hardware_evidence(
                        plan=opt_plan, ncu_csv=reconcile_ncu, sass_dump=reconcile_sass,
                        inductor_cache=reconcile_inductor_cache, ptxas_log=reconcile_ptxas, device=gpu_obj,
                    )
                rec_keys = ("ok", "status", "summary", "sources", "findings", "evidence_tiers", "matched_kernels")
                out["reconcile"] = (
                    {k: rec.get(k) for k in rec_keys if isinstance(rec, dict) and k in rec} or {"checked": True}
                )
                if isinstance(rec, dict) and rec.get("ok") is False:
                    out["ok"], out["error"] = False, f"reconcile_hardware_evidence failed: {rec.get('status') or 'mismatch'}"
            else:
                out["reconcile"] = {"skipped": True, "note": "proofline.reconcile_hardware_evidence requires Proofline >=2.0.0"}
                if strict:
                    out["ok"], out["error"] = False, "proofline.reconcile_hardware_evidence unavailable under --strict"

        if bench_candidate:
            if pl is not None and hasattr(pl, "benchmark_pair") and py_module is not None and proofline_target and shape is not None:
                eff_backend = (bench_backend or "cpu").strip().lower()
                if eff_backend in ("cuda", "auto"):
                    if prev_cuda is None:
                        os.environ.pop("CUDA_VISIBLE_DEVICES", None)
                    else:
                        os.environ["CUDA_VISIBLE_DEVICES"] = prev_cuda
                try:
                    base_bench_model = (
                        load_target_model(py_module, proofline_target) if eff_backend in ("cuda", "auto") else model
                    )
                    cand_model = load_target_spec(bench_candidate, fallback_module=py_module)
                    with contextlib.redirect_stdout(io.StringIO()):
                        brep = pl.benchmark_pair(
                            base_bench_model, cand_model, shape,
                            dtype=("fp32" if eff_backend == "cpu" and dtype == "bf16" else dtype),
                            backend=(None if eff_backend == "auto" else eff_backend),
                            flush_l2=(eff_backend != "cpu"),
                            allow_shared_gpu=allow_shared_gpu,
                            check_parity=True,
                            max_regression_pct=max_regression_pct,
                        )
                finally:
                    os.environ["CUDA_VISIBLE_DEVICES"] = ""
                bench_keys = (
                    "ok", "verdict", "performance_verdict", "parity_status", "parity_passed",
                    "gate_passed", "speedup_valid", "evidence_tier", "baseline_us", "candidate_us", "paired_comparison",
                )
                out["bench"] = {k: brep.get(k) for k in bench_keys if isinstance(brep, dict) and k in brep}
                parity_bad = isinstance(brep, dict) and brep.get("parity_passed") is False
                gate_bad = isinstance(brep, dict) and max_regression_pct is not None and brep.get("gate_passed") is False
                if parity_bad or gate_bad or (isinstance(brep, dict) and brep.get("ok") is False):
                    out["ok"] = False
                    out["error"] = (
                        f"benchmark_pair failed (parity_passed={brep.get('parity_passed')}, "
                        f"gate_passed={brep.get('gate_passed')}, verdict={brep.get('verdict')})"
                    )
            else:
                out["bench"] = {
                    "skipped": True,
                    "note": "benchmark_pair requires Proofline >=2.0.0 plus --py-module, --proofline-target, and --input-shape",
                }
                if strict:
                    out["ok"], out["error"] = False, "proofline.benchmark_pair unavailable or missing baseline spec under --strict"

        if triton_lint is not None:
            _check_triton_lint(pl, triton_lint, strict=strict, out=out)
        if verify_ptx:
            _check_verify_ptx(pl, verify_ptx, strict=strict, out=out)
        return out
    finally:
        if prev_cuda is None:
            os.environ.pop("CUDA_VISIBLE_DEVICES", None)
        else:
            os.environ["CUDA_VISIBLE_DEVICES"] = prev_cuda
