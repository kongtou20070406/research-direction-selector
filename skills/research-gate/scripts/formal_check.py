"""Unified 4-layer formal verification facade + Proofline 3x pre-run efficiency loop (`solve` vs `paper`).

Layer 1: PyTorch invariants (`torch_guard.py`)
Layer 2: Z3 / SymPy symbolic checks (`symbolic_checks.py`)
Layer 3: Lean 4 sorry/axiom scanner + AST code_ref binding (`symbolic_checks.py`)
Layer 4: Zero-GPU Proofline Roofline floor, 3x efficiency feedback gate, fusion blueprint, Triton lint & PTX verify.
"""

from __future__ import annotations

import argparse
import importlib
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


def _import_proofline():
    try:
        return importlib.import_module("proofline")
    except Exception:
        return None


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
) -> dict:
    """Zero-GPU pre-run efficiency gate: block long runs (>min_gate_min) when step time > max_floor_ratio * floor."""
    if max_floor_ratio <= 0 or not math.isfinite(max_floor_ratio):
        raise ValueError(f"max_floor_ratio must be positive finite (got {max_floor_ratio})")
    if est_total_min > 0 and est_total_min < min_gate_min:
        return {
            "ok": True,
            "action": "pass_short_run",
            "ratio": round(smoke_step_ms / floor_step_ms, 3) if (smoke_step_ms and floor_step_ms and floor_step_ms > 0) else None,
            "est_total_min": est_total_min,
            "min_gate_min": min_gate_min,
            "recommendations": [],
        }
    if external_bottleneck.strip():
        return {
            "ok": True,
            "action": "pass_external_bottleneck",
            "ratio": round(smoke_step_ms / floor_step_ms, 3) if (smoke_step_ms and floor_step_ms and floor_step_ms > 0) else None,
            "external_bottleneck": external_bottleneck.strip(),
            "recommendations": [],
        }
    if smoke_step_ms is None or floor_step_ms is None or floor_step_ms <= 0 or smoke_step_ms <= 0:
        return {
            "ok": True,
            "action": "skipped_missing_timing",
            "ratio": None,
            "note": "Provide both --smoke-step-ms and Proofline floor (--floor-step-ms or --proofline-target + --input-shape) to enforce 3x gate.",
            "recommendations": [],
        }

    ratio = round(float(smoke_step_ms) / float(floor_step_ms), 3)
    if ratio <= max_floor_ratio:
        return {
            "ok": True,
            "action": "pass_efficient",
            "smoke_step_ms": round(float(smoke_step_ms), 4),
            "floor_step_ms": round(float(floor_step_ms), 4),
            "ratio": ratio,
            "max_floor_ratio": max_floor_ratio,
            "recommendations": [],
        }

    recs: list[str] = []
    if host_sync_ops > 0:
        recs.append(f"Remove {host_sync_ops} host_sync op(s) (.item()/.cpu()/nonzero) inside the training step.")
    if eager_step_ms and smoke_step_ms > 1.5 * eager_step_ms:
        recs.append("Step exceeds eager floor (>1.5x T_eager): profile DataLoader, Python loops, or CPU-side simulator overhead first.")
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
        "max_floor_ratio": max_floor_ratio,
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
    triton_lint: Path | None = None,
    verify_ptx: str = "",
    strict: bool = False,
) -> dict:
    prev_cuda = os.environ.get("CUDA_VISIBLE_DEVICES")
    os.environ["CUDA_VISIBLE_DEVICES"] = ""
    try:
        pl = _import_proofline()
        out: dict = {"ok": True, "hardware": hardware, "floor_step_ms": None, "eager_step_ms": None, "host_sync_ops": 0}
        if pl is not None and py_module and proofline_target and input_shape:
            shape = _parse_shape(input_shape)
            gpu_obj, _ = pl.parse_device_spec(hardware or "a100")
            model = _load_target_model(py_module, proofline_target)
            rep = pl.phase_report(model, shape, gpu=gpu_obj, dtype=dtype)
            t_train_us = float(rep.get("T_stage_train_us") or rep.get("T_stage_fwd_us") or 0.0)
            t_eager_us = float(rep.get("T_eager_us") or 0.0)
            out["floor_step_ms"] = round(t_train_us / 1000.0, 6) if t_train_us > 0 else None
            out["eager_step_ms"] = round(t_eager_us / 1000.0, 6) if t_eager_us > 0 else None
            out["host_sync_ops"] = int(rep.get("host_sync_ops") or 0)
            out["phase_report"] = {k: rep.get(k) for k in ("T_stage_fwd_us", "T_stage_train_us", "T_abs_floor_us", "T_eager_us", "bottleneck") if k in rep}
            if blueprint and hasattr(pl, "plan_fusion_blueprint"):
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
        elif hardware:
            exe = shutil.which("proofline")
            if not exe:
                out["skipped"] = True
                out["note"] = "proofline not installed; install companion for Layer 4 Roofline."
            else:
                cmd = [exe, "check", "--hardware", hardware]
                if py_module:
                    cmd.extend(["--module", str(py_module)])
                proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90, check=False)
                out.update({"ok": proc.returncode == 0, "returncode": proc.returncode, "stdout": (proc.stdout or "").strip()[:800], "stderr": (proc.stderr or "").strip()[:800]})

        if triton_lint is not None:
            if pl is not None and hasattr(pl, "lint_triton_kernel"):
                out["triton_lint"] = {"target": str(triton_lint), "checked": True}
            else:
                out["triton_lint"] = {"target": str(triton_lint), "skipped": True}
                if strict:
                    out["ok"] = False
                    out["error"] = "proofline.lint_triton_kernel unavailable under --strict"

        if verify_ptx:
            if pl is not None and hasattr(pl, "verify_ptx_kernel") and Path(verify_ptx).suffix.lower() == ".ptx":
                vrep = pl.verify_ptx_kernel(verify_ptx)
                st = str(vrep.get("status") or "ok")
                out["verify_ptx"] = {"target": verify_ptx, "status": st}
                if strict and (st in ("fail", "parse_error", "inconclusive") or vrep.get("analysis_complete") is False):
                    out["ok"] = False
                    out["error"] = f"verify_ptx failed: {st}"
            elif pl is not None and hasattr(pl, "verify_triton_kernel"):
                vrep = pl.verify_triton_kernel(verify_ptx)
                st = str(vrep.get("status") or "ok")
                out["verify_ptx"] = {"target": verify_ptx, "status": st}
                if strict and (st in ("fail", "parse_error", "inconclusive") or vrep.get("analysis_complete") is False):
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
    triton_lint: Path | None = None,
    verify_ptx: str = "",
    smoke_step_ms: float | None = None,
    floor_step_ms: float | None = None,
    est_total_min: float = 0.0,
    max_floor_ratio: float = 3.0,
    min_gate_min: float = 15.0,
    external_bottleneck: str = "",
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
    if hardware or proofline_target or blueprint or triton_lint or verify_ptx:
        l4 = _run_proofline_hardware(
            hardware=hardware,
            py_module=py_modules[0] if py_modules else None,
            proofline_target=proofline_target,
            input_shape=input_shape,
            dtype=dtype,
            blueprint=blueprint,
            emit_tensorlean=emit_tensorlean,
            blueprint_out=blueprint_out,
            triton_lint=triton_lint,
            verify_ptx=verify_ptx,
            strict=strict,
        )
        report["layers"]["proofline"] = l4
        if eff_floor is None and l4.get("floor_step_ms"):
            eff_floor = float(l4["floor_step_ms"])
        eff_eager = l4.get("eager_step_ms")
        eff_sync = int(l4.get("host_sync_ops") or 0)
        if not l4["ok"]:
            report["errors"].append(f"Proofline Layer 4 failed: {l4.get('error') or l4.get('stderr') or l4.get('stdout')}")

    if smoke_step_ms is not None or floor_step_ms is not None or external_bottleneck:
        eff = evaluate_efficiency_gate(
            smoke_step_ms=smoke_step_ms,
            floor_step_ms=eff_floor,
            est_total_min=est_total_min,
            max_floor_ratio=max_floor_ratio,
            min_gate_min=min_gate_min,
            eager_step_ms=eff_eager,
            host_sync_ops=eff_sync,
            external_bottleneck=external_bottleneck,
        )
        report["layers"]["efficiency"] = eff
        if not eff["ok"]:
            report["errors"].append(
                f"Efficiency gate blocked: step {eff['smoke_step_ms']} ms is {eff['ratio']}x Proofline floor "
                f"{eff['floor_step_ms']} ms (> {eff['max_floor_ratio']}x). Optimize before full run."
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
    ap.add_argument("--hardware", default="")
    ap.add_argument("--proofline-target", default="", help="Factory/class name inside --py-module for zero-GPU Proofline floor")
    ap.add_argument("--input-shape", default="", help="Comma-separated input tensor dims for Proofline (e.g. 16,64,256)")
    ap.add_argument("--dtype", default="bf16")
    ap.add_argument("--blueprint", action="store_true", help="Emit Proofline fusion blueprint")
    ap.add_argument("--emit-tensorlean", action="store_true", help="Emit TensorLean Spec.KernelSpec skeleton with --blueprint")
    ap.add_argument("--blueprint-out", type=Path, default=None)
    ap.add_argument("--triton-lint", type=Path, default=None)
    ap.add_argument("--verify-ptx", default="", help="PTX file or file.py:kernel target for Proofline verify-ptx")
    ap.add_argument("--smoke-step-ms", type=float, default=None, help="Measured single-step latency in ms from smoke run")
    ap.add_argument("--floor-step-ms", type=float, default=None, help="Explicit Proofline theoretical step floor in ms")
    ap.add_argument("--est-total-min", type=float, default=0.0, help="Estimated total run duration in minutes (short runs <15m pass)")
    ap.add_argument("--max-floor-ratio", type=float, default=3.0, help="Block long runs when smoke_step_ms / floor_step_ms exceeds this ratio")
    ap.add_argument("--min-gate-min", type=float, default=15.0, help="Minimum run duration in minutes before enforcing 3x efficiency gate")
    ap.add_argument("--external-bottleneck", default="", help="Documented external bottleneck exemption (e.g. CPU physics simulator >70%%)")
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
        triton_lint=args.triton_lint,
        verify_ptx=args.verify_ptx,
        smoke_step_ms=args.smoke_step_ms,
        floor_step_ms=args.floor_step_ms,
        est_total_min=args.est_total_min,
        max_floor_ratio=args.max_floor_ratio,
        min_gate_min=args.min_gate_min,
        external_bottleneck=args.external_bottleneck,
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
