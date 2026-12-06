"""Dynamic Python module discovery for `--py-module` formal verification checks."""

from __future__ import annotations

import inspect
from pathlib import Path
import sys
from typing import Any, Sequence

sys.dont_write_bytecode = True

from ._common import _callable_arity, _instantiate_if_class, _load_python_file
from .proofline_checks import (
    _default_blueprint_out_dir,
    _engine_has_operator_changes,
    _find_sibling_engine_dir,
    _has_verify_ptx_targets,
    check_proofline_blueprint,
    check_proofline_headroom,
    check_triton_kernels,
    check_verify_ptx,
    discover_triton_kernels_ast,
)
from .torch_checks import (
    check_causal_blindness,
    check_forward_backward_parity,
    check_fp_near_zero_stability,
    check_zero_residual_fixpoint,
    lint_fp_hazards_ast,
)


def run_py_module_checks(
    py_path: str | Path,
    *,
    causal_target: str | None = None,
    zero_residual_target: str | None = None,
    fp_stability_target: str | None = None,
    fp_stability_kind: str = "minimum",
    parity_targets: str | None = None,
    proofline_target: str | None = None,
    input_shape: Sequence[int] | str | None = None,
    measured_us: float | None = None,
    min_headroom: float = 1.15,
    device: str | None = None,
    dtype: str = "bf16",
    blueprint: bool = False,
    auto_blueprint: bool = True,
    blueprint_out_dir: str | Path | None = None,
    blueprint_train: bool = False,
    blueprint_max_regs: int = 128,
    emit_tensorlean: bool = False,
    engine_dir: str | Path | None = None,
    auto_triton_lint: bool = True,
    auto_verify_ptx: bool = True,
    triton_grid: int | tuple[int, ...] = (128,),
    triton_blocks: dict[str, int] | None = None,
    verify_max_dim: int = 131072,
    verify_spec_tol: dict[str, Any] | None = None,
    verify_input_bound: float = 6.0,
    ptx_arch: str | None = None,
    strict: bool = False,
    max_examples: int = 40,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Load `py_path`, run formal checks + advisory AST hazard lint; return `(results, warnings)`."""
    path = Path(py_path)
    lint_warnings = lint_fp_hazards_ast(path)
    mod = _load_python_file(path, "formal_py")
    results: list[dict[str, Any]] = []
    resolved_engine = _find_sibling_engine_dir(path, engine_dir)
    resolved_bp_out = _default_blueprint_out_dir(path, blueprint_out_dir)

    def _maybe_attach_blueprint_and_triton(mdl_obj: Any, shp_obj: Any, hr_res: dict[str, Any], label_base: str) -> None:
        eff_hr = hr_res.get("headroom_x")
        if eff_hr is None:
            eff_hr = hr_res.get("eager_vs_stage_headroom_x", 0.0)
        engine_changed = bool(resolved_engine is not None and _engine_has_operator_changes(resolved_engine))
        auto_hit = bool(
            auto_blueprint
            and hr_res.get("ok")
            and hr_res.get("status") != "skipped"
            and engine_changed
            and float(eff_hr or 0.0) >= float(min_headroom)
        )
        if blueprint or auto_hit:
            bp_res = check_proofline_blueprint(
                mdl_obj,
                shp_obj,
                device=device,
                dtype=dtype,
                train=blueprint_train,
                max_regs=blueprint_max_regs,
                emit_tensorlean=emit_tensorlean,
                out_dir=resolved_bp_out,
                strict=strict,
                name=f"{label_base}:blueprint",
            )
            results.append(bp_res)
            lint_warnings.extend(bp_res.get("warnings") or ())
        if auto_triton_lint and resolved_engine is not None and discover_triton_kernels_ast(resolved_engine):
            tl_res = check_triton_kernels(
                resolved_engine,
                device=device,
                dtype=dtype,
                grid=triton_grid,
                block_sizes=triton_blocks,
                strict=strict,
                name=f"{resolved_engine.name}:triton_lint",
            )
            results.append(tl_res)
            lint_warnings.extend(tl_res.get("warnings") or ())
        if auto_verify_ptx and engine_changed and resolved_engine is not None and _has_verify_ptx_targets(resolved_engine):
            vp_res = check_verify_ptx(
                resolved_engine,
                device=device,
                arch=ptx_arch,
                dtype=dtype,
                grid=triton_grid,
                block_sizes=triton_blocks,
                max_dim=verify_max_dim,
                spec_tol=verify_spec_tol,
                input_bound=verify_input_bound,
                strict=strict,
                name=f"{resolved_engine.name}:verify_ptx",
            )
            results.append(vp_res)
            lint_warnings.extend(vp_res.get("warnings") or ())

    if causal_target:
        if not hasattr(mod, causal_target):
            return ([{"ok": False, "layer": 1, "check": "causal_blindness", "name": causal_target,
                      "error": f"{path.name} has no attribute {causal_target!r}"}], lint_warnings)
        results.append(
            check_causal_blindness(
                _instantiate_if_class(getattr(mod, causal_target)),
                max_examples=max_examples,
                name=f"{path.name}:{causal_target}",
            )
        )

    if zero_residual_target:
        if not hasattr(mod, zero_residual_target):
            return ([{"ok": False, "layer": 1, "check": "zero_residual_fixpoint", "name": zero_residual_target,
                      "error": f"{path.name} has no attribute {zero_residual_target!r}"}], lint_warnings)
        results.append(
            check_zero_residual_fixpoint(
                _instantiate_if_class(getattr(mod, zero_residual_target)),
                max_examples=max_examples,
                name=f"{path.name}:{zero_residual_target}",
            )
        )

    if fp_stability_target:
        if not hasattr(mod, fp_stability_target):
            return ([{"ok": False, "layer": 1, "check": "fp_near_zero_stability", "name": fp_stability_target,
                      "error": f"{path.name} has no attribute {fp_stability_target!r}"}], lint_warnings)
        results.append(
            check_fp_near_zero_stability(
                _instantiate_if_class(getattr(mod, fp_stability_target)),
                kind=fp_stability_kind,
                name=f"{path.name}:{fp_stability_target}",
            )
        )

    if parity_targets:
        ref_name, _, cand_name = parity_targets.partition(":")
        if not (ref_name and cand_name and hasattr(mod, ref_name) and hasattr(mod, cand_name)):
            return ([{"ok": False, "layer": 1, "check": "forward_backward_parity", "name": parity_targets,
                      "error": f"Expected Ref:Cand attributes in {path.name}, got {parity_targets!r}"}], lint_warnings)
        if isinstance(input_shape, str):
            shapes = [tuple(int(x.strip()) for x in input_shape.split(",") if x.strip())]
        elif input_shape:
            shapes = [tuple(input_shape)]
        else:
            shapes = getattr(mod, "PARITY_SHAPES", ((2, 4),))
        results.append(
            check_forward_backward_parity(
                _instantiate_if_class(getattr(mod, ref_name)),
                _instantiate_if_class(getattr(mod, cand_name)),
                input_shapes=shapes,
                max_examples=max_examples,
                name=f"{path.name}:{parity_targets}",
            )
        )

    if proofline_target:
        if not hasattr(mod, proofline_target):
            return ([{"ok": False, "layer": 4, "check": "proofline_headroom", "name": proofline_target,
                      "error": f"{path.name} has no attribute {proofline_target!r}"}], lint_warnings)
        shp = input_shape if input_shape else getattr(mod, "INPUT_SHAPE", (1, 4))
        mdl_inst = _instantiate_if_class(getattr(mod, proofline_target))
        hr_res = check_proofline_headroom(
            mdl_inst,
            shp,
            measured_us=measured_us,
            min_headroom=min_headroom,
            device=device,
            dtype=dtype,
            name=f"{path.name}:{proofline_target}",
        )
        results.append(hr_res)
        _maybe_attach_blueprint_and_triton(mdl_inst, shp, hr_res, f"{path.name}:{proofline_target}")

    if results:
        return results, lint_warnings

    for idx, spec in enumerate(getattr(mod, "FORMAL_CHECKS", None) or (), start=1):
        if not isinstance(spec, dict):
            continue
        kind = spec.get("kind")
        label = spec.get("name") or f"{path.name}#{idx}:{kind}"
        kw = {k: v for k, v in spec.items() if k not in {"kind", "target", "ref", "cand", "model", "name"}}
        if kind == "causal_blindness":
            kw.setdefault("max_examples", max_examples)
            results.append(check_causal_blindness(_instantiate_if_class(spec["target"]), name=label, **kw))
        elif kind in {"zero_residual", "zero_residual_fixpoint"}:
            kw.setdefault("max_examples", max_examples)
            results.append(check_zero_residual_fixpoint(_instantiate_if_class(spec["target"]), name=label, **kw))
        elif kind in {"fp_near_zero", "fp_near_zero_stability"}:
            op_kind = kw.pop("op_kind", kw.pop("stability_kind", "minimum"))
            results.append(
                check_fp_near_zero_stability(_instantiate_if_class(spec["target"]), kind=op_kind, name=label, **kw)
            )
        elif kind in {"parity", "forward_backward_parity"}:
            kw.setdefault("max_examples", max_examples)
            results.append(
                check_forward_backward_parity(
                    _instantiate_if_class(spec["ref"]),
                    _instantiate_if_class(spec["cand"]),
                    name=label,
                    **kw,
                )
            )
        elif kind in {"proofline", "proofline_headroom"}:
            mdl_inst = _instantiate_if_class(spec["model"])
            shp_spec = spec["input_shape"]
            hr_res = check_proofline_headroom(mdl_inst, shp_spec, name=label, **kw)
            results.append(hr_res)
            _maybe_attach_blueprint_and_triton(mdl_inst, shp_spec, hr_res, label)
        elif kind in {"blueprint", "proofline_blueprint"}:
            kw.setdefault("out_dir", resolved_bp_out)
            kw.setdefault("emit_tensorlean", emit_tensorlean)
            kw.setdefault("strict", strict)
            bp_res = check_proofline_blueprint(
                _instantiate_if_class(spec["model"]),
                spec["input_shape"],
                name=label,
                **kw,
            )
            results.append(bp_res)
            lint_warnings.extend(bp_res.get("warnings") or ())
        elif kind in {"triton_lint", "lint_triton"}:
            kw.setdefault("strict", strict)
            tl_res = check_triton_kernels(spec["target"], name=label, **kw)
            results.append(tl_res)
            lint_warnings.extend(tl_res.get("warnings") or ())
        elif kind in {"verify_ptx", "proofline_verify_ptx"}:
            kw.setdefault("strict", strict)
            vp_res = check_verify_ptx(spec["target"], name=label, **kw)
            results.append(vp_res)
            lint_warnings.extend(vp_res.get("warnings") or ())
        else:
            results.append({"ok": False, "layer": 1, "check": str(kind), "name": label,
                            "error": f"Unknown FORMAL_CHECKS kind: {kind!r}"})

    for attr in ("CAUSAL_MODULE", "CAUSAL_TARGET"):
        if hasattr(mod, attr):
            kw = dict(getattr(mod, "CAUSAL_KWARGS", {}))
            kw.setdefault("max_examples", max_examples)
            results.append(
                check_causal_blindness(_instantiate_if_class(getattr(mod, attr)), name=f"{path.name}:{attr}", **kw)
            )
    for attr in ("ZERO_RESIDUAL_MODULE", "ZERO_RESIDUAL_TARGET"):
        if hasattr(mod, attr):
            kw = dict(getattr(mod, "ZERO_RESIDUAL_KWARGS", {}))
            kw.setdefault("max_examples", max_examples)
            results.append(
                check_zero_residual_fixpoint(
                    _instantiate_if_class(getattr(mod, attr)), name=f"{path.name}:{attr}", **kw
                )
            )
    if hasattr(mod, "FP_STABILITY_SPEC"):
        fspec = dict(getattr(mod, "FP_STABILITY_SPEC"))
        tgt = _instantiate_if_class(fspec.pop("target"))
        results.append(check_fp_near_zero_stability(tgt, name=f"{path.name}:FP_STABILITY_SPEC", **fspec))
    if hasattr(mod, "PARITY_PAIR"):
        ref_obj, cand_obj = getattr(mod, "PARITY_PAIR")
        shapes = getattr(mod, "PARITY_SHAPES", ((2, 4),))
        results.append(
            check_forward_backward_parity(
                _instantiate_if_class(ref_obj),
                _instantiate_if_class(cand_obj),
                input_shapes=shapes,
                max_examples=max_examples,
                name=f"{path.name}:PARITY_PAIR",
            )
        )
    if hasattr(mod, "PROOFLINE_SPEC"):
        pspec = dict(getattr(mod, "PROOFLINE_SPEC"))
        mdl = _instantiate_if_class(pspec.pop("model"))
        shp = pspec.pop("input_shape")
        hr_res = check_proofline_headroom(mdl, shp, name=f"{path.name}:PROOFLINE_SPEC", **pspec)
        results.append(hr_res)
        _maybe_attach_blueprint_and_triton(mdl, shp, hr_res, f"{path.name}:PROOFLINE_SPEC")

    for attr_name, obj in sorted(vars(mod).items()):
        if not callable(obj) or inspect.isclass(obj):
            continue
        if getattr(obj, "__module__", None) != mod.__name__:
            continue
        if not attr_name.startswith(("property_", "check_", "test_")):
            continue
        req, _ = _callable_arity(obj)
        if req != 0 and not hasattr(obj, "hypothesis"):
            continue
        label = f"{path.name}:{attr_name}"
        try:
            ret = obj()
            if isinstance(ret, dict) and "ok" in ret:
                results.append(ret)
            else:
                results.append({"ok": True, "layer": 1, "check": "callable_property", "name": label})
        except Exception as exc:
            results.append({
                "ok": False,
                "layer": 1,
                "check": "callable_property",
                "name": label,
                "counterexample": {"exception": str(exc)},
                "error": f"{label}: {exc}",
            })

    if not results:
        results.append({
            "ok": False,
            "layer": 1,
            "check": "discovery",
            "name": path.name,
            "error": (
                f"No formal checks discovered in {path.name} "
                "(define FORMAL_CHECKS, CAUSAL_MODULE, ZERO_RESIDUAL_MODULE, FP_STABILITY_SPEC, PARITY_PAIR, "
                "or property_*/check_*/test_* callables, or pass --causal-target/--zero-residual-target)"
            ),
        })
    return results, lint_warnings
