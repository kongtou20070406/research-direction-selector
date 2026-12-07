"""Executable 4-layer formal verification gate and CLI facade (`solve` vs `paper` modes).

Layers (implemented in `formal_lib/`):
  1. PyTorch/Hypothesis & FP32/FP64 falsification (`torch_checks.py`): causal blindness,
     zero-residual fixpoint, near-zero FP stability, advisory AST hazard lint, parity.
  2. Z3/SymPy symbolic counterexample search (`z3_checks.py`): non-vacuous `prove_unsat`,
     `check_contraction_ball`, `check_lipschitz_margin`, `check_sympy_identity`.
  3. Lean 4 kernel/axiom & AST binding (`lean_scan.py`, `lean_checks.py`): comment-safe
     bypass/axiom scan, compiler check, `#print axioms`, Python AST `code_ref`.
  4. Zero-GPU Proofline floor, fusion blueprint & PTX/Triton precheck (`proofline_checks.py`,
     `kernel_checks.py`): Roofline headroom, DAG/finite blueprint, `@triton.jit` lint, verify-ptx.
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
from pathlib import Path
import sys
from typing import Any, Sequence

sys.dont_write_bytecode = True
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

# Lazy PEP 562 facade: import each formal_lib layer only when needed (cuts CLI startup ~5x).
_LAZY_EXPORTS: dict[str, str] = {
    **{k: "formal_lib._common" for k in (
        "_HYPOTHESIS_TMP", "_REPO_ROOT", "_WIN_NO_WINDOW", "_ast_numeric_value", "_callable_arity",
        "_extract_primary_tensor", "_instantiate_if_class", "_load_hypothesis", "_load_python_file",
        "_parse_kv_spec", "_to_rounded_list", "torch_guard",
    )},
    **{k: "formal_lib.lean_checks" for k in ("_find_lake_root", "check_code_ref_ast", "check_lean", "extract_python_ast_index")},
    **{k: "formal_lib.lean_scan" for k in ("STANDARD_LEAN_AXIOMS", "_qualified_lean_theorems", "qualified_lean_theorems", "scan_lean_source", "strip_lean_comments_and_strings")},
    "run_py_module_checks": "formal_lib.module_runner",
    **{k: "formal_lib.proofline_checks" for k in (
        "_BLUEPRINT_BOUNDARY_NOTE", "_VERIFY_PTX_BOUNDARY_NOTE", "_default_blueprint_out_dir",
        "_engine_has_operator_changes", "_find_sibling_engine_dir", "_has_verify_ptx_targets",
        "_resolve_proofline_gpu", "_resolve_proofline_input", "check_proofline_blueprint",
        "check_proofline_headroom", "check_triton_kernels", "check_verify_ptx",
        "discover_triton_kernels_ast", "resolve_default_hardware",
    )},
    **{k: "formal_lib.torch_checks" for k in (
        "check_causal_blindness", "check_empirical_contraction", "check_forward_backward_parity",
        "check_fp_near_zero_stability", "check_zero_residual_fixpoint", "lint_fp_hazards_ast",
    )},
    **{k: "formal_lib.z3_checks" for k in (
        "check_ball_invariance_given_contraction", "check_contraction_ball", "check_lipschitz_margin",
        "check_sympy_identity", "prove_unsat", "run_z3_file_checks",
    )},
}


def __getattr__(name: str) -> Any:
    if mod_name := _LAZY_EXPORTS.get(name):
        val = getattr(importlib.import_module(mod_name), name)
        globals()[name] = val
        return val
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--mode", choices=("solve", "paper"), default="solve",
                        help="solve: internal discovery (Lean sorry allowed); paper: external proof (zero sorry + AST code_ref)")
    parser.add_argument("--json", action="store_true", help="Emit structured JSON report")
    parser.add_argument("--py-module", action="append", default=[], help="Python module for Layer 1 Hypothesis checks")
    parser.add_argument("--causal-target", help="Attribute in --py-module to test for causal blindness")
    parser.add_argument("--zero-residual-target", help="Attribute in --py-module to test for f(c, 0) == 0")
    parser.add_argument("--fp-stability-target", help="Attribute in --py-module for multi-scale FP near-zero check")
    parser.add_argument("--fp-stability-kind", choices=("minimum", "root"), default="minimum",
                        help="Equilibrium type for --fp-stability-target (minimum: grad(0)==0; root: grad(0)!=0)")
    parser.add_argument("--fp-lint", action="append", default=[],
                        help="Python file/directory for advisory AST numerical-hazard lint")
    parser.add_argument("--parity-targets", help="RefAttr:CandAttr in --py-module for forward+backward parity")
    parser.add_argument("--proofline-target", help="Attribute in --py-module for 0-GPU Proofline Roofline check")
    parser.add_argument("--input-shape", help="Tensor shape spec (e.g. 2,8,16 or 1,64;1,64) for parity/Proofline")
    parser.add_argument("--measured-us", type=float, help="Measured baseline latency (us) for >=1.15x headroom check")
    parser.add_argument("--min-headroom", type=float, default=1.15, help="Minimum Roofline headroom ratio (default 1.15)")
    parser.add_argument("--device", "--hardware", dest="device", default=None,
                        help="Proofline hardware preset (default: RDS_DEFAULT_HARDWARE or neutral generic profile)")
    parser.add_argument("--dtype", default="bf16", help="Proofline compute/storage dtype (default bf16)")
    parser.add_argument("--blueprint", action="store_true",
                        help="Run 0-GPU proofline.plan_fusion_blueprint and emit Mermaid/kernel/D2K artifacts")
    parser.add_argument("--no-auto-blueprint", action="store_true",
                        help="Disable automatic blueprint generation when engine/ changes and headroom >= 1.15x")
    parser.add_argument("--blueprint-out", help="Directory to write blueprint JSON, Mermaid, and D2K prompt files")
    parser.add_argument("--blueprint-train", action="store_true",
                        help="Plan Proofline fusion blueprint in training forward mode (eval_mode=False)")
    parser.add_argument("--blueprint-max-regs", type=int, default=128,
                        help="Per-thread register ceiling for fusion blueprint partitioning (default 128)")
    parser.add_argument("--emit-tensorlean", action="store_true",
                        help="Emit Lean 4 TensorLean Spec.KernelSpec skeleton (<stem>.tensorlean.lean) during --blueprint")
    parser.add_argument("--engine-dir", help="Explicit engine/ operator directory for auto-blueprint, Triton lint & verify-ptx")
    parser.add_argument("--triton-lint", action="append", default=[],
                        help="Python file or engine/ directory for 0-GPU @triton.jit static kernel lint")
    parser.add_argument("--no-auto-triton-lint", action="store_true",
                        help="Disable automatic @triton.jit lint when sibling engine/ kernels exist")
    parser.add_argument("--triton-grid", default="128", help="Launch grid dims for --triton-lint/--verify-ptx, e.g. 256 or 16,16")
    parser.add_argument("--triton-block", default="", help="Comma-separated BLOCK_*=N overrides for --triton-lint/--verify-ptx")
    parser.add_argument("--verify-ptx", action="append", default=[],
                        help="PTX (.ptx), Triton (file.py:kernel), or engine/ target for 0-GPU correctness & FP bound precheck")
    parser.add_argument("--no-auto-verify-ptx", action="store_true",
                        help="Disable automatic 0-GPU verify-ptx when sibling engine/ operators change")
    parser.add_argument("--ptx-arch", default=None,
                        help="Optional SM architecture override (e.g. sm_90a, sm_100a, sm_120) for --verify-ptx")
    parser.add_argument("--max-dim", type=int, default=131072,
                        help="Symbolic dimension bound for Z3 index/loop checks in --verify-ptx (default 131072)")
    parser.add_argument("--rtol", type=float, default=None, help="Optional relative tolerance for --verify-ptx FP bounds")
    parser.add_argument("--atol", type=float, default=None, help="Optional absolute tolerance for --verify-ptx FP bounds")
    parser.add_argument("--tol-mode", choices=("allclose", "scaled", "equal"), default=None,
                        help="Optional tolerance comparison mode for --verify-ptx")
    parser.add_argument("--input-bound", type=float, default=6.0,
                        help="Bounded input magnitude [-B, B] for --verify-ptx inductive FP bounds (default 6.0)")
    parser.add_argument("--strict", action="store_true",
                        help="Fail on blueprint infeasible, Triton lint warnings, or verify-ptx fail/parse_error/inconclusive/incomplete")
    parser.add_argument("--max-examples", type=int, default=40, help="Hypothesis max_examples per property (default 40)")
    parser.add_argument("--z3-check", action="append", default=[], help="Python file defining Layer 2 Z3/SymPy checks")
    parser.add_argument("--z3-contraction", action="append", default=[],
                        help="Inline Z3 contraction check, e.g. gamma=0.25 or gamma_symbol=GAMMA with --code-ref")
    parser.add_argument("--z3-lipschitz", action="append", default=[],
                        help="Inline Z3 Lipschitz check, e.g. step_lipschitz=0.8,damping=0.5,max_lipschitz=1.0")
    parser.add_argument("--lean", action="append", default=[], help="Lean 4 file or directory for Layer 3 verification")
    parser.add_argument("--no-lean-compiler", action="store_true", help="Run structural/sorry scan without invoking lean")
    parser.add_argument("--require-lean-bin", action="store_true", help="Fail in paper mode if lean binary is absent")
    parser.add_argument("--code-ref", help="Reference Python file/directory for AST symbol and constant parity")
    parser.add_argument("--code-symbol", action="append", default=[], help="Symbol name required in --code-ref AST")
    parser.add_argument("--code-constant", action="append", default=[], help="Constant name=value required in --code-ref AST")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    has_any = any((
        args.py_module, args.fp_lint, args.triton_lint, args.verify_ptx, args.z3_check,
        args.z3_contraction, args.z3_lipschitz, args.lean,
        args.code_ref and (args.code_symbol or args.code_constant),
    ))
    if not has_any:
        parser.error(
            "Specify at least one formal check (--py-module, --fp-lint, --triton-lint, --verify-ptx, "
            "--z3-check, --z3-contraction, --z3-lipschitz, --lean, or --code-ref)"
        )

    raw_shape = args.input_shape.strip() if args.input_shape else ""
    if not raw_shape:
        parsed_shape: Sequence[int] | str | None = None
    elif ";" in raw_shape or ":" in raw_shape or "=" in raw_shape:
        parsed_shape = raw_shape
    else:
        parsed_shape = [int(x.strip()) for x in raw_shape.split(",") if x.strip()]

    triton_grid_t = tuple(max(1, int(x.strip())) for x in args.triton_grid.split(",") if x.strip()) or (128,)
    triton_blocks_d: dict[str, int] | None = (
        {k: int(v) for k, v in __getattr__("_parse_kv_spec")(args.triton_block).items()} if args.triton_block.strip() else None
    )
    verify_spec_tol: dict[str, Any] | None = None
    if args.rtol is not None or args.atol is not None or args.tol_mode is not None:
        verify_spec_tol = {}
        if args.tol_mode is not None:
            verify_spec_tol["mode"] = args.tol_mode
        if args.rtol is not None:
            verify_spec_tol["rtol"] = float(args.rtol)
        if args.atol is not None:
            verify_spec_tol["atol"] = float(args.atol)
    code_syms = [s.strip() for group in args.code_symbol for s in group.split(",") if s.strip()]
    code_consts: dict[str, float] = {}
    for group in args.code_constant:
        for k, v in __getattr__("_parse_kv_spec")(group).items():
            code_consts[k] = float(v)

    checks: list[dict[str, Any]] = []
    errors: list[str] = []
    warnings: list[str] = []
    sorries: list[str] = []

    for lint_target in args.fp_lint:
        w = __getattr__("lint_fp_hazards_ast")(lint_target)
        warnings.extend(w)
        checks.append({"ok": True, "layer": 1, "check": "fp_hazard_lint", "name": str(lint_target), "warnings": len(w)})

    for mod_file in args.py_module:
        try:
            mod_res, mod_warns = __getattr__("run_py_module_checks")(
                mod_file,
                causal_target=args.causal_target,
                zero_residual_target=args.zero_residual_target,
                fp_stability_target=args.fp_stability_target,
                fp_stability_kind=args.fp_stability_kind,
                parity_targets=args.parity_targets,
                proofline_target=args.proofline_target,
                input_shape=parsed_shape,
                measured_us=args.measured_us,
                min_headroom=args.min_headroom,
                device=args.device,
                dtype=args.dtype,
                blueprint=args.blueprint,
                auto_blueprint=not args.no_auto_blueprint,
                blueprint_out_dir=args.blueprint_out,
                blueprint_train=args.blueprint_train,
                blueprint_max_regs=args.blueprint_max_regs,
                emit_tensorlean=args.emit_tensorlean,
                engine_dir=args.engine_dir,
                auto_triton_lint=not args.no_auto_triton_lint,
                auto_verify_ptx=not args.no_auto_verify_ptx,
                triton_grid=triton_grid_t,
                triton_blocks=triton_blocks_d,
                verify_max_dim=args.max_dim,
                verify_spec_tol=verify_spec_tol,
                verify_input_bound=args.input_bound,
                ptx_arch=args.ptx_arch,
                strict=args.strict,
                max_examples=args.max_examples,
            )
            warnings.extend(mod_warns)
        except Exception as exc:
            mod_res = [{"ok": False, "layer": 1, "check": "load_error", "name": str(mod_file), "error": str(exc)}]
        checks.extend(mod_res)

    for tl_target in args.triton_lint:
        tl_res = __getattr__("check_triton_kernels")(
            tl_target,
            device=args.device,
            dtype=args.dtype,
            grid=triton_grid_t,
            block_sizes=triton_blocks_d,
            strict=args.strict,
            name=f"triton_lint({Path(tl_target).name})",
        )
        checks.append(tl_res)
        warnings.extend(tl_res.get("warnings") or ())

    for vp_target in args.verify_ptx:
        vp_label = Path(vp_target).name if Path(vp_target).exists() else str(vp_target).split("/")[-1].split("\\")[-1]
        vp_res = __getattr__("check_verify_ptx")(
            vp_target,
            device=args.device,
            arch=args.ptx_arch,
            dtype=args.dtype,
            grid=triton_grid_t,
            block_sizes=triton_blocks_d,
            max_dim=args.max_dim,
            spec_tol=verify_spec_tol,
            input_bound=args.input_bound,
            strict=args.strict,
            name=f"verify_ptx({vp_label})",
        )
        checks.append(vp_res)
        warnings.extend(vp_res.get("warnings") or ())

    for z3_file in args.z3_check:
        try:
            z3_res = __getattr__("run_z3_file_checks")(z3_file)
            for item in z3_res:
                warnings.extend(item.get("warnings") or ())
        except Exception as exc:
            z3_res = [{"ok": False, "layer": 2, "check": "load_error", "name": str(z3_file), "error": str(exc)}]
        checks.extend(z3_res)

    for raw_c in args.z3_contraction:
        kv = __getattr__("_parse_kv_spec")(raw_c)
        c_res = __getattr__("check_contraction_ball")(
            gamma=kv.get("gamma"),
            eps=kv.get("eps"),
            radius=kv.get("radius"),
            gamma_max=kv.get("gamma_max", "0.999"),
            code_ref=kv.get("code_ref") or args.code_ref,
            gamma_symbol=kv.get("gamma_symbol"),
            name=f"contraction({raw_c})",
        )
        checks.append(c_res)
        warnings.extend(c_res.get("warnings") or ())

    for raw_l in args.z3_lipschitz:
        kv = __getattr__("_parse_kv_spec")(raw_l)
        checks.append(
            __getattr__("check_lipschitz_margin")(
                step_lipschitz=kv["step_lipschitz"],
                damping=kv.get("damping", "1.0"),
                max_lipschitz=kv.get("max_lipschitz", "1.0"),
                strict=kv.get("strict", "").lower() in {"1", "true", "yes"},
                name=f"lipschitz({raw_l})",
            )
        )

    for lean_target in args.lean:
        lean_res = __getattr__("check_lean")(
            lean_target,
            mode=args.mode,
            code_ref=args.code_ref,
            code_symbols=code_syms,
            code_constants=code_consts,
            run_compiler=not args.no_lean_compiler,
            require_lean_bin=args.require_lean_bin,
        )
        checks.append(lean_res)
        warnings.extend(lean_res.get("warnings", []))
        sorries.extend(lean_res.get("sorries", []))

    if args.code_ref and not args.lean and (code_syms or code_consts):
        checks.append(__getattr__("check_code_ref_ast")(args.code_ref, code_symbols=code_syms, code_constants=code_consts))
    if args.code_ref:
        warnings.extend(__getattr__("lint_fp_hazards_ast")(args.code_ref))

    for item in checks:
        if not item.get("ok", False):
            if "errors" in item and isinstance(item["errors"], list):
                errors.extend(item["errors"])
            elif item.get("error"):
                errors.append(str(item["error"]))
            else:
                errors.append(f"Check failed: {item.get('name', item.get('check'))}")

    dedup_warnings: list[str] = []
    seen_warns: set[str] = set()
    for w_msg in warnings:
        if w_msg not in seen_warns:
            seen_warns.add(w_msg)
            dedup_warnings.append(w_msg)

    report = {
        "ok": len(errors) == 0,
        "mode": args.mode,
        "checks_run": len(checks),
        "errors": errors,
        "warnings": dedup_warnings,
        "sorries": sorries,
        "results": checks,
    }

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
    else:
        status = "PASS" if report["ok"] else "FAIL"
        print(
            f"FORMAL_CHECK {status} [mode={args.mode}]: "
            f"checks={len(checks)} errors={len(errors)} warnings={len(dedup_warnings)} sorries={len(sorries)}"
        )
        for err in errors:
            print(f"  ERROR: {err}")
        for item in checks:
            if not item.get("ok", False) and item.get("counterexample"):
                print(f"  COUNTEREXAMPLE [{item.get('name', item.get('check'))}]: {item['counterexample']}")
        for warn in dedup_warnings:
            print(f"  WARN: {warn}")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
