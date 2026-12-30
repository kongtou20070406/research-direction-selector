"""Unified 4-layer formal verification facade + Proofline 3x pre-run efficiency loop (`solve` vs `paper`).

Layer 1: PyTorch invariants (`torch_guard.py`)
Layer 2: Z3 / SymPy symbolic checks (`symbolic_checks.py`)
Layer 3: Lean 4 sorry/axiom scanner + AST code_ref binding (`symbolic_checks.py`)
Layer 4: Zero-GPU Proofline Roofline floor, 3x efficiency feedback gate, fusion blueprint, Triton lint & PTX verify.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib
import io
import json
import math
import os
import runpy
import shutil
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import symbolic_checks  # noqa: E402
import torch_guard  # noqa: E402


def _load_ops_common():
    ops_dir = HERE.parents[2] / "extras" / "ops"
    if not ops_dir.is_dir():
        return None
    ops_str = str(ops_dir)
    if ops_str not in sys.path:
        sys.path.insert(0, ops_str)
    try:
        import ops_common  # noqa: PLC0415

        return ops_common
    except Exception:
        return None


def _import_proofline(root: Path | None = None):
    """Discover Proofline strictly via `ops_common.load_proofline` so broken lazy/native builds fail closed."""
    oc = _load_ops_common()
    if oc is not None:
        try:
            return oc.load_proofline(repo_root=root)
        except Exception:
            return None
    try:
        return importlib.import_module("proofline")
    except Exception:
        return None


def _load_target_spec(spec: str, fallback_module: Path | None = None):
    """Load `file.py:factory` (or bare `factory` inside `fallback_module`), safe for Windows drive letters."""
    raw = str(spec or "").strip()
    is_bare_win_path = len(raw) >= 2 and raw[1] == ":" and raw.count(":") == 1
    if ":" in raw and not is_bare_win_path:
        mod_s, fn = raw.rsplit(":", 1)
        if mod_s and fn and fn.strip().isidentifier():
            return _load_target_model(Path(mod_s), fn.strip())
    if fallback_module is not None and raw and raw.isidentifier():
        return _load_target_model(fallback_module, raw)
    raise ValueError(f"invalid target spec {spec!r}; pass 'path/to/mod.py:factory' or combine bare factory with --py-module")


def _extract_proofline_bounds(pl, model, shape: tuple[int, ...], gpu_obj, dtype: str) -> dict:
    """Extract Roofline + microarch bounds cleanly across Proofline v1.x (ZH phase_report) and v2.0+ (diagnose)."""
    info: dict = {"floor_step_ms": None, "eager_step_ms": None, "host_sync_ops": 0, "phase_report": {}, "error": ""}
    t_fwd_us = 0.0
    t_train_us = 0.0
    t_abs_us = 0.0
    t_eager_us = 0.0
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
                info["phase_report"] = {
                    k: diag.get(k)
                    for k in ("T_stage_fwd_us", "T_stage_train_us", "T_eager_us", "T_microarch_floor_us", "binding", "dominant_wall", "wave_efficiency", "fits_in_vram")
                    if k in diag
                }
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
                t_train_us = float(rep.get("T_stage_train_us") or (float(rep.get("理论最短_训练一步_秒") or 0.0) * 1e6) or t_fwd_us or 0.0)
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


def _parse_shape(raw: str) -> tuple[int, ...]:
    dims = tuple(int(tok.strip()) for tok in (raw or "").split(",") if tok.strip())
    if not dims or any(d <= 0 for d in dims):
        raise ValueError(f"invalid --input-shape: {raw!r}")
    return dims


def _load_target_model(py_module: Path, target_name: str):
    ns = runpy.run_path(str(py_module))
    obj = ns.get(target_name)
    if obj is None or not callable(obj):
        raise ValueError(f"proofline target {target_name!r} not found or not callable in {py_module}")
    return obj()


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
) -> dict:
    """Zero-GPU pre-run physical simulation gate (VRAM cap, time-vs-VRAM objective toggle, and natural-distribution check)."""
    if max_floor_ratio <= 0 or not math.isfinite(max_floor_ratio):
        raise ValueError(f"max_floor_ratio must be positive finite (got {max_floor_ratio})")
    obj = (objective or "balanced").strip().lower()
    if obj not in ("time", "vram", "balanced"):
        raise ValueError(f"objective must be one of time, vram, balanced (got {objective!r})")
    fill = (data_fill or "natural").strip().lower()
    dist_warn = (
        f"FAKETENSOR_NON_NATURAL_FILL ({fill}): synthetic zero/uniform FakeTensor fill distorts value-dependent branching, "
        "sparsity, and numerical range; validate on natural input distributions before committing long runs."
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
                    "Enable activation checkpointing/rematerialization, fused backward, or micro-batching (`--objective vram` / `proofline fit`).",
                ],
            }
        if vram_util < 0.20 and (est_total_min <= 0 or est_total_min >= min_gate_min):
            vram_advisory = f"VRAM utilization is {round(vram_util * 100, 1)}% (<20%); check `proofline fit` for larger batch or multi-slot concurrency."

    vram_tradeoff_active = (obj == "vram") and (not disable_vram_tradeoff)
    eff_ratio_cap = round(max(max_floor_ratio, max_floor_ratio * 1.5), 3) if vram_tradeoff_active else max_floor_ratio
    meta_extra = {
        "objective": obj,
        "disable_vram_tradeoff": bool(disable_vram_tradeoff),
        **({"vram_utilization": vram_util, "peak_vram_gb": peak_vram_gb, "vram_cap_gb": vram_cap_gb} if vram_util is not None else {}),
        **({"vram_advisory": vram_advisory} if vram_advisory else {}),
        **({"distribution_warning": dist_warn} if dist_warn else {}),
    }

    if est_total_min > 0 and est_total_min < min_gate_min:
        return {
            "ok": True,
            "action": "pass_short_run",
            "ratio": round(smoke_step_ms / floor_step_ms, 3) if (smoke_step_ms and floor_step_ms and floor_step_ms > 0) else None,
            "est_total_min": est_total_min,
            "min_gate_min": min_gate_min,
            **meta_extra,
            "recommendations": [],
        }
    if external_bottleneck.strip():
        return {
            "ok": True,
            "action": "pass_external_bottleneck",
            "ratio": round(smoke_step_ms / floor_step_ms, 3) if (smoke_step_ms and floor_step_ms and floor_step_ms > 0) else None,
            "external_bottleneck": external_bottleneck.strip(),
            **meta_extra,
            "recommendations": [],
        }
    if smoke_step_ms is None or floor_step_ms is None or floor_step_ms <= 0 or smoke_step_ms <= 0:
        return {
            "ok": True,
            "action": "skipped_missing_timing",
            "ratio": None,
            "note": "Provide both --smoke-step-ms and Proofline floor (--floor-step-ms or --proofline-target + --input-shape) to enforce 3x gate.",
            **meta_extra,
            "recommendations": [],
        }

    ratio = round(float(smoke_step_ms) / float(floor_step_ms), 3)
    if ratio <= eff_ratio_cap:
        act = "pass_vram_tradeoff" if (vram_tradeoff_active and ratio > max_floor_ratio) else "pass_efficient"
        return {
            "ok": True,
            "action": act,
            "smoke_step_ms": round(float(smoke_step_ms), 4),
            "floor_step_ms": round(float(floor_step_ms), 4),
            "ratio": ratio,
            "max_floor_ratio": eff_ratio_cap,
            **meta_extra,
            "recommendations": [],
        }

    recs: list[str] = []
    if host_sync_ops > 0:
        recs.append(f"Remove {host_sync_ops} host_sync op(s) (.item()/.cpu()/nonzero) inside the training step.")
    if eager_step_ms and smoke_step_ms > 1.5 * eager_step_ms:
        recs.append("Step exceeds eager floor (>1.5x T_eager): profile DataLoader, Python loops, or CPU-side simulator overhead first.")
    if obj == "vram" and disable_vram_tradeoff:
        recs.append("VRAM rematerialization slack was disabled via --disable-vram-tradeoff; omit flag if trading recompute for VRAM.")
    recs.extend([
        "Vectorize inner Python loops, increase batch size toward Proofline B_free, and enable torch.compile.",
        "If still >3x after compile, run `proofline` advise_torch_graph + plan_fusion_blueprint before writing engine/ fused kernels.",
        "If an external CPU simulator dominates (>70%), pass --external-bottleneck '<reason>' to document the exemption explicitly.",
    ])
    return {
        "ok": False,
        "action": "optimize_before_run",
        "smoke_step_ms": round(float(smoke_step_ms), 4),
        "floor_step_ms": round(float(floor_step_ms), 4),
        "ratio": ratio,
        "max_floor_ratio": eff_ratio_cap,
        **meta_extra,
        "recommendations": recs,
    }


def _run_proofline_hardware(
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
) -> dict:
    prev_cuda = os.environ.get("CUDA_VISIBLE_DEVICES")
    os.environ["CUDA_VISIBLE_DEVICES"] = ""
    try:
        pl = _import_proofline(root=root)
        oc = _load_ops_common()
        pl_probe = oc.probe_proofline_capabilities(repo_root=root) if oc is not None else None
        out: dict = {
            "ok": True,
            "hardware": hardware,
            "proofline_version": str(getattr(pl, "__version__", "")) if pl is not None else (
                str(pl_probe.get("version") or "") if isinstance(pl_probe, dict) and pl_probe.get("version") else None
            ),
            "proofline_capabilities": pl_probe["capabilities"] if isinstance(pl_probe, dict) else None,
            "needs_native_rebuild": bool(pl_probe.get("needs_native_rebuild")) if isinstance(pl_probe, dict) else False,
            "rebuild_hint": str(pl_probe.get("rebuild_hint") or "") if isinstance(pl_probe, dict) else "",
            "floor_step_ms": None,
            "eager_step_ms": None,
            "host_sync_ops": 0,
        }
        has_reconcile = any((reconcile_ncu, reconcile_ptxas, reconcile_sass, reconcile_inductor_cache))
        gpu_obj = None
        model = None
        shape: tuple[int, ...] | None = None
        opt_plan: dict | None = None

        if pl is not None and py_module and proofline_target and input_shape:
            shape = _parse_shape(input_shape)
            gpu_obj, _ = pl.parse_device_spec(hardware or "a100")
            model = _load_target_model(py_module, proofline_target)
            binfo = _extract_proofline_bounds(pl, model, shape, gpu_obj, dtype)
            out["floor_step_ms"] = binfo["floor_step_ms"]
            out["eager_step_ms"] = binfo["eager_step_ms"]
            out["host_sync_ops"] = binfo["host_sync_ops"]
            out["phase_report"] = binfo["phase_report"]
            if binfo.get("error"):
                out["ok"] = False
                out["error"] = binfo["error"]
            if binfo.get("top_prescriptions"):
                out["top_prescriptions"] = binfo["top_prescriptions"]
            if blueprint and hasattr(pl, "plan_fusion_blueprint"):
                with contextlib.redirect_stdout(io.StringIO()):
                    bp = pl.plan_fusion_blueprint(model, shape, gpu=gpu_obj, dtype=dtype, include_backward=True, emit_tensorlean=emit_tensorlean)
                status = str(bp.get("status") or "ok")
                out["blueprint"] = {"status": status, "kernels": len(bp.get("kernels") or [])}
                if blueprint_out is not None:
                    blueprint_out.mkdir(parents=True, exist_ok=True)
                    (blueprint_out / f"{py_module.stem}.blueprint.json").write_text(
                        json.dumps(bp, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8"
                    )
                if status == "trace_error" or (strict and status == "infeasible"):
                    out["ok"] = False
                    out["error"] = f"blueprint status={status}"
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
                            (dest_dir / f"{py_module.stem}.triton_scaffold.py").write_text(opt_plan["triton_scaffold"], encoding="utf-8")
                else:
                    out["optimize"] = {"skipped": True, "note": "proofline.optimize_module requires Proofline >=2.0.0"}
                    if strict:
                        out["ok"] = False
                        out["error"] = "proofline.optimize_module unavailable under --strict"
        elif hardware and not (has_reconcile or bench_candidate or triton_lint or verify_ptx):
            cli_cmd = [shutil.which("proofline")] if shutil.which("proofline") else ([sys.executable, "-m", "proofline.cli"] if pl is not None else [])
            if not cli_cmd:
                out["skipped"] = True
                if out["needs_native_rebuild"]:
                    out["note"] = f"proofline native backend needs rebuild; run `{out['rebuild_hint']}`."
                else:
                    out["note"] = "proofline not installed; install companion for Layer 4 Roofline."
            elif py_module and proofline_target:
                cmd = [*cli_cmd, "check", f"{py_module}:{proofline_target}", "--gpu", hardware]
                if input_shape:
                    cmd.extend(["--input", input_shape])
                proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90, check=False)
                out.update({"ok": proc.returncode == 0, "returncode": proc.returncode, "stdout": (proc.stdout or "").strip()[:800], "stderr": (proc.stderr or "").strip()[:800]})
            else:
                out["skipped"] = True
                out["note"] = "provide --py-module + --proofline-target + --input-shape (or --reconcile-* / --bench-candidate) for Proofline Layer 4."

        if strict and blueprint and "blueprint" not in out:
            out["ok"] = False
            out["error"] = out.get("error") or "--blueprint under --strict requires Proofline plus --py-module, --proofline-target, and --input-shape"
        if strict and optimize and "optimize" not in out:
            out["ok"] = False
            out["error"] = out.get("error") or "--optimize under --strict requires Proofline >=2.0.0 plus --py-module, --proofline-target, and --input-shape"

        if has_reconcile:
            missing_ev = [str(p) for p in (reconcile_ncu, reconcile_ptxas, reconcile_sass, reconcile_inductor_cache) if p is not None and not p.exists()]
            if missing_ev:
                out["ok"] = False
                out["error"] = f"missing hardware evidence path(s): {', '.join(missing_ev)}"
            elif pl is not None and hasattr(pl, "reconcile_hardware_evidence"):
                if gpu_obj is None and hardware and hasattr(pl, "parse_device_spec"):
                    gpu_obj, _ = pl.parse_device_spec(hardware)
                with contextlib.redirect_stdout(io.StringIO()):
                    rec = pl.reconcile_hardware_evidence(
                        plan=opt_plan,
                        ncu_csv=reconcile_ncu,
                        sass_dump=reconcile_sass,
                        inductor_cache=reconcile_inductor_cache,
                        ptxas_log=reconcile_ptxas,
                        device=gpu_obj,
                    )
                out["reconcile"] = {
                    k: rec.get(k)
                    for k in ("ok", "status", "summary", "sources", "findings", "evidence_tiers", "matched_kernels")
                    if isinstance(rec, dict) and k in rec
                } or {"checked": True}
                if isinstance(rec, dict) and rec.get("ok") is False:
                    out["ok"] = False
                    out["error"] = f"reconcile_hardware_evidence failed: {rec.get('status') or 'mismatch'}"
            else:
                out["reconcile"] = {"skipped": True, "note": "proofline.reconcile_hardware_evidence requires Proofline >=2.0.0"}
                if strict:
                    out["ok"] = False
                    out["error"] = "proofline.reconcile_hardware_evidence unavailable under --strict"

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
                        _load_target_model(py_module, proofline_target)
                        if eff_backend in ("cuda", "auto")
                        else model
                    )
                    cand_model = _load_target_spec(bench_candidate, fallback_module=py_module)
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
                    "gate_passed", "speedup_valid", "evidence_tier", "baseline_us",
                    "candidate_us", "paired_comparison",
                )
                out["bench"] = {
                    k: brep.get(k)
                    for k in bench_keys
                    if isinstance(brep, dict) and k in brep
                }
                parity_bad = isinstance(brep, dict) and brep.get("parity_passed") is False
                gate_bad = isinstance(brep, dict) and max_regression_pct is not None and brep.get("gate_passed") is False
                if parity_bad or gate_bad or (isinstance(brep, dict) and brep.get("ok") is False):
                    out["ok"] = False
                    out["error"] = (
                        f"benchmark_pair failed (parity_passed={brep.get('parity_passed')}, "
                        f"gate_passed={brep.get('gate_passed')}, verdict={brep.get('verdict')})"
                    )
            else:
                out["bench"] = {"skipped": True, "note": "benchmark_pair requires Proofline >=2.0.0 plus --py-module, --proofline-target, and --input-shape"}
                if strict:
                    out["ok"] = False
                    out["error"] = "proofline.benchmark_pair unavailable or missing baseline spec under --strict"

        if triton_lint is not None:
            lint_path = Path(triton_lint)
            if not lint_path.is_file():
                out["triton_lint"] = {
                    "target": str(lint_path),
                    "checked": False,
                    "ok": False,
                    "error": f"triton lint target not found: {lint_path}",
                }
                out["ok"] = False
                out["error"] = f"triton lint target not found: {lint_path}"
            elif pl is not None and hasattr(pl, "lint_triton_kernel"):
                with contextlib.redirect_stdout(io.StringIO()):
                    lrep = pl.lint_triton_kernel(str(lint_path))
                if isinstance(lrep, dict):
                    findings = list(lrep.get("findings") or lrep.get("errors") or [])
                    has_err = any(
                        not isinstance(f, dict)
                        or str(f.get("severity") or "error").lower() in ("error", "fail", "critical", "")
                        for f in findings
                    )
                    lint_ok = bool(lrep.get("ok")) if "ok" in lrep else (not has_err)
                elif isinstance(lrep, (list, tuple)):
                    findings = list(lrep)
                    lint_ok = not any(
                        not isinstance(f, dict)
                        or str(f.get("severity") or "error").lower() in ("error", "fail", "critical", "")
                        for f in findings
                    )
                else:
                    findings = []
                    lint_ok = bool(lrep)
                out["triton_lint"] = {
                    "target": str(lint_path),
                    "checked": True,
                    "ok": lint_ok,
                    "findings": findings,
                }
                if not lint_ok:
                    out["ok"] = False
                    out["error"] = f"lint_triton_kernel failed on {lint_path.name} ({len(findings)} finding(s))"
            else:
                out["triton_lint"] = {"target": str(lint_path), "skipped": True}
                if strict:
                    out["ok"] = False
                    out["error"] = "proofline.lint_triton_kernel unavailable under --strict"

        if verify_ptx:
            if pl is not None and hasattr(pl, "verify_ptx_kernel") and Path(verify_ptx).suffix.lower() == ".ptx":
                vrep = pl.verify_ptx_kernel(verify_ptx)
                st = str(vrep.get("status") or "ok").lower()
                out["verify_ptx"] = {"target": verify_ptx, "status": st}
                hard_fail = st in ("fail", "parse_error")
                strict_fail = strict and (st == "inconclusive" or vrep.get("analysis_complete") is False)
                if hard_fail or strict_fail:
                    out["ok"] = False
                    out["error"] = f"verify_ptx failed: {st}"
            elif pl is not None and hasattr(pl, "verify_triton_kernel"):
                vrep = pl.verify_triton_kernel(verify_ptx)
                st = str(vrep.get("status") or "ok").lower()
                out["verify_ptx"] = {"target": verify_ptx, "status": st}
                hard_fail = st in ("fail", "parse_error")
                strict_fail = strict and (st == "inconclusive" or vrep.get("analysis_complete") is False)
                if hard_fail or strict_fail:
                    out["ok"] = False
                    out["error"] = f"verify_triton_kernel failed: {st}"
            else:
                out["verify_ptx"] = {"target": verify_ptx, "skipped": True}
                if strict:
                    out["ok"] = False
                    out["error"] = "proofline verify-ptx unavailable under --strict"
        return out
    finally:
        if prev_cuda is None:
            os.environ.pop("CUDA_VISIBLE_DEVICES", None)
        else:
            os.environ["CUDA_VISIBLE_DEVICES"] = prev_cuda


def run_formal_gate(
    *,
    mode: str = "solve",
    py_modules: list[Path] | None = None,
    z3_checks: list[Path] | None = None,
    lean_files: list[Path] | None = None,
    code_refs: list[str] | None = None,
    hardware: str = "",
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
    smoke_step_ms: float | None = None,
    floor_step_ms: float | None = None,
    est_total_min: float = 0.0,
    max_floor_ratio: float = 3.0,
    min_gate_min: float = 15.0,
    external_bottleneck: str = "",
    objective: str = "balanced",
    peak_vram_gb: float | None = None,
    vram_cap_gb: float | None = None,
    disable_vram_tradeoff: bool = False,
    data_fill: str = "natural",
    run_lean_compiler: bool = False,
    strict: bool = False,
    root: Path | None = None,
) -> dict:
    report: dict = {"mode": mode, "ok": True, "layers": {}, "errors": [], "warnings": []}

    if py_modules:
        l1 = [torch_guard.run_module_invariants(p) for p in py_modules]
        report["layers"]["pytorch"] = l1
        for item in l1:
            if not item["ok"]:
                report["errors"].extend(item.get("errors") or [f"PyTorch check failed: {item['module']}"])

    if z3_checks:
        l2 = [symbolic_checks.run_z3_check(p) for p in z3_checks]
        report["layers"]["z3"] = l2
        for item in l2:
            if not item["ok"]:
                report["errors"].append(f"Z3 failed ({item['script']}): {item.get('error') or item.get('stderr')}")

    if lean_files:
        l3 = [symbolic_checks.verify_lean_file(p, mode=mode, run_compiler=run_lean_compiler) for p in lean_files]
        report["layers"]["lean"] = l3
        for item in l3:
            report["errors"].extend(item.get("errors") or [])
            report["warnings"].extend(item.get("warnings") or [])

    if code_refs:
        cr = symbolic_checks.verify_code_refs(code_refs, root=root)
        report["layers"]["code_refs"] = cr
        report["errors"].extend(cr.get("errors") or [])

    eff_floor = floor_step_ms
    eff_eager = None
    eff_sync = 0
    has_reconcile = any((reconcile_ncu, reconcile_ptxas, reconcile_sass, reconcile_inductor_cache))
    if hardware or proofline_target or blueprint or optimize or has_reconcile or bench_candidate or triton_lint or verify_ptx:
        l4 = _run_proofline_hardware(
            hardware=hardware,
            py_module=py_modules[0] if py_modules else None,
            proofline_target=proofline_target,
            input_shape=input_shape,
            dtype=dtype,
            blueprint=blueprint,
            emit_tensorlean=emit_tensorlean,
            blueprint_out=blueprint_out,
            optimize=optimize,
            optimize_depth=optimize_depth,
            emit_triton=emit_triton,
            optimize_out=optimize_out,
            reconcile_ncu=reconcile_ncu,
            reconcile_ptxas=reconcile_ptxas,
            reconcile_sass=reconcile_sass,
            reconcile_inductor_cache=reconcile_inductor_cache,
            bench_candidate=bench_candidate,
            bench_backend=bench_backend,
            max_regression_pct=max_regression_pct,
            allow_shared_gpu=allow_shared_gpu,
            triton_lint=triton_lint,
            verify_ptx=verify_ptx,
            strict=strict,
            root=root,
        )
        report["layers"]["proofline"] = l4
        if eff_floor is None and l4.get("floor_step_ms"):
            eff_floor = float(l4["floor_step_ms"])
        eff_eager = l4.get("eager_step_ms")
        eff_sync = int(l4.get("host_sync_ops") or 0)
        if not l4["ok"]:
            report["errors"].append(f"Proofline Layer 4 failed: {l4.get('error') or l4.get('stderr') or l4.get('stdout')}")

    has_vram_or_fill = (peak_vram_gb is not None and vram_cap_gb is not None) or (data_fill or "natural").strip().lower() != "natural"
    if smoke_step_ms is not None or floor_step_ms is not None or external_bottleneck or has_vram_or_fill:
        eff = evaluate_efficiency_gate(
            smoke_step_ms=smoke_step_ms,
            floor_step_ms=eff_floor,
            est_total_min=est_total_min,
            max_floor_ratio=max_floor_ratio,
            min_gate_min=min_gate_min,
            eager_step_ms=eff_eager,
            host_sync_ops=eff_sync,
            external_bottleneck=external_bottleneck,
            objective=objective,
            peak_vram_gb=peak_vram_gb,
            vram_cap_gb=vram_cap_gb,
            disable_vram_tradeoff=disable_vram_tradeoff,
            data_fill=data_fill,
        )
        report["layers"]["efficiency"] = eff
        if eff.get("distribution_warning"):
            if strict:
                report["errors"].append(eff["distribution_warning"])
            else:
                report["warnings"].append(eff["distribution_warning"])
        if eff.get("vram_advisory"):
            report["warnings"].append(eff["vram_advisory"])
        if not eff["ok"]:
            if eff.get("action") == "vram_oom_blocked":
                report["errors"].append(
                    f"VRAM gate blocked: peak {eff['peak_vram_gb']} GB exceeds cap {eff['vram_cap_gb']} GB "
                    f"(objective={eff['objective']})."
                )
            else:
                report["errors"].append(
                    f"Efficiency gate blocked: step {eff['smoke_step_ms']} ms is {eff['ratio']}x Proofline floor "
                    f"{eff['floor_step_ms']} ms (> {eff['max_floor_ratio']}x, objective={eff['objective']}). Optimize before full run."
                )

    report["ok"] = not report["errors"]
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="4-layer formal verification gate + Proofline 3x efficiency loop.")
    ap.add_argument("--mode", choices=("solve", "paper"), default="solve")
    ap.add_argument("--py-module", action="append", type=Path, default=[])
    ap.add_argument("--z3-check", action="append", type=Path, default=[])
    ap.add_argument("--lean", action="append", type=Path, default=[])
    ap.add_argument("--code-ref", action="append", default=[])
    ap.add_argument("--hardware", "--gpu", dest="hardware", default="")
    ap.add_argument("--proofline-target", "--target", dest="proofline_target", default="", help="Factory/class name inside --py-module for zero-GPU Proofline floor")
    ap.add_argument("--input-shape", "--shape", "--input", dest="input_shape", default="", help="Comma-separated input tensor dims for Proofline (e.g. 16,64,256)")
    ap.add_argument("--dtype", default="bf16")
    ap.add_argument("--blueprint", action="store_true", help="Emit Proofline fusion blueprint")
    ap.add_argument("--emit-tensorlean", action="store_true", help="Emit TensorLean Spec.KernelSpec skeleton with --blueprint")
    ap.add_argument("--blueprint-out", type=Path, default=None)
    ap.add_argument("--optimize", action="store_true", help="Run Proofline v2.0+ multi-layer optimizer (optimize_module)")
    ap.add_argument("--depth", choices=("graph", "kernel", "warp", "instruction"), default="warp", help="Depth for --optimize")
    ap.add_argument("--emit-triton", action="store_true", help="Emit Triton scaffold with --optimize")
    ap.add_argument("--optimize-out", type=Path, default=None, help="Output directory for --optimize JSON & Triton scaffold")
    ap.add_argument("--reconcile-ncu", type=Path, default=None, help="Nsight Compute CSV for Proofline v2.0 hardware reconciliation")
    ap.add_argument("--reconcile-ptxas", type=Path, default=None, help="ptxas log for Proofline v2.0 hardware reconciliation")
    ap.add_argument("--reconcile-sass", type=Path, default=None, help="SASS disassembly dump for Proofline v2.0 hardware reconciliation")
    ap.add_argument("--reconcile-inductor-cache", type=Path, default=None, help="TorchInductor/Triton cache dir for hardware reconciliation")
    ap.add_argument("--bench-candidate", default="", help="Candidate module spec ('file.py:factory' or 'factory') for Proofline v2.0 benchmark_pair")
    ap.add_argument("--bench-backend", choices=("cpu", "cuda", "auto"), default="cpu", help="Backend for --bench-candidate (default cpu for 0-GPU CI)")
    ap.add_argument("--max-regression-pct", type=float, default=None, help="Fail --bench-candidate if candidate regresses past this percent")
    ap.add_argument("--allow-shared-gpu", action="store_true", help="Allow --bench-candidate on non-idle GPU")
    ap.add_argument("--triton-lint", type=Path, default=None)
    ap.add_argument("--verify-ptx", default="", help="PTX file or file.py:kernel target for Proofline verify-ptx")
    ap.add_argument("--smoke-step-ms", type=float, default=None, help="Measured single-step latency in ms from smoke run")
    ap.add_argument("--floor-step-ms", type=float, default=None, help="Explicit Proofline theoretical step floor in ms")
    ap.add_argument("--est-total-min", type=float, default=0.0, help="Estimated total run duration in minutes (short runs <15m pass)")
    ap.add_argument("--max-floor-ratio", type=float, default=3.0, help="Block long runs when smoke_step_ms / floor_step_ms exceeds this ratio")
    ap.add_argument("--min-gate-min", type=float, default=15.0, help="Minimum run duration in minutes before enforcing 3x efficiency gate")
    ap.add_argument("--external-bottleneck", default="", help="Documented external bottleneck exemption (e.g. CPU physics simulator >70%%)")
    ap.add_argument("--objective", choices=("time", "vram", "balanced"), default="balanced", help="Physical optimization objective (time, vram, or balanced)")
    ap.add_argument("--peak-vram-gb", type=float, default=None, help="Measured or predicted peak VRAM in GB")
    ap.add_argument("--vram-cap-gb", type=float, default=None, help="Physical GPU VRAM budget cap in GB")
    ap.add_argument("--disable-vram-tradeoff", action="store_true", help="Disable activation-rematerialization latency slack under --objective vram")
    ap.add_argument("--data-fill", choices=("natural", "real", "synthetic_probed", "fake_zero", "fake_uniform"), default="natural", help="Input distribution provenance for simulation/benchmark")
    ap.add_argument("--strict", action="store_true", help="Invoke Lean compiler and fail strictly on Proofline blueprint/PTX issues")
    ap.add_argument("--root", type=Path, default=None)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    rep = run_formal_gate(
        mode=args.mode,
        py_modules=args.py_module,
        z3_checks=args.z3_check,
        lean_files=args.lean,
        code_refs=args.code_ref,
        hardware=args.hardware,
        proofline_target=args.proofline_target,
        input_shape=args.input_shape,
        dtype=args.dtype,
        blueprint=args.blueprint,
        emit_tensorlean=args.emit_tensorlean,
        blueprint_out=args.blueprint_out,
        optimize=args.optimize,
        optimize_depth=args.depth,
        emit_triton=args.emit_triton,
        optimize_out=args.optimize_out,
        reconcile_ncu=args.reconcile_ncu,
        reconcile_ptxas=args.reconcile_ptxas,
        reconcile_sass=args.reconcile_sass,
        reconcile_inductor_cache=args.reconcile_inductor_cache,
        bench_candidate=args.bench_candidate,
        bench_backend=args.bench_backend,
        max_regression_pct=args.max_regression_pct,
        allow_shared_gpu=args.allow_shared_gpu,
        triton_lint=args.triton_lint,
        verify_ptx=args.verify_ptx,
        smoke_step_ms=args.smoke_step_ms,
        floor_step_ms=args.floor_step_ms,
        est_total_min=args.est_total_min,
        max_floor_ratio=args.max_floor_ratio,
        min_gate_min=args.min_gate_min,
        external_bottleneck=args.external_bottleneck,
        objective=args.objective,
        peak_vram_gb=args.peak_vram_gb,
        vram_cap_gb=args.vram_cap_gb,
        disable_vram_tradeoff=bool(args.disable_vram_tradeoff),
        data_fill=args.data_fill,
        run_lean_compiler=bool(args.strict or args.mode == "paper"),
        strict=bool(args.strict),
        root=args.root,
    )
    if args.json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        print(f"FORMAL_CHECK [{rep['mode']}] {'PASS' if rep['ok'] else 'FAIL'} errors={len(rep['errors'])} warnings={len(rep['warnings'])}")
        for e in rep["errors"]:
            print(f"  - ERROR: {e}")
        for w in rep["warnings"]:
            print(f"  - WARN: {w}")
    return 0 if rep["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
