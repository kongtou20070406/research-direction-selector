"""Layer 1: PyTorch/AST forward, causal blindness, zero-residual, FP near-zero, parity, and contraction checks."""

from __future__ import annotations

import ast
import copy
import math
import os
from pathlib import Path
import sys
from typing import Any, Sequence

sys.dont_write_bytecode = True

from ._common import (
    _ast_numeric_value,
    _callable_arity,
    _extract_primary_tensor,
    _instantiate_if_class,
    _load_hypothesis,
    _to_rounded_list,
    torch_guard,
)


def check_causal_blindness(
    target: Any,
    *,
    batch_size: int = 2,
    seq_len: int = 5,
    state_dim: int = 4,
    action_dim: int = 3,
    time_dim: int = 1,
    max_examples: int = 40,
    atol: float = 0.0,
    name: str = "causal_blindness",
) -> dict[str, Any]:
    """Verify causal blindness (`dy_t / da_{>t} == 0` and future perturbation invariance) in IEEE FP32."""
    if seq_len < 2:
        raise ValueError("seq_len must be >= 2 to test future-action blindness")
    _, given, settings, st, HealthCheck, _ = _load_hypothesis()

    with torch_guard.ieee_fp32_guard() as torch:
        if torch is None:
            return {
                "ok": False,
                "layer": 1,
                "check": "causal_blindness",
                "name": name,
                "error": "PyTorch is required for check_causal_blindness",
            }
        if hasattr(target, "eval") and callable(target.eval):
            target.eval()
        if hasattr(target, "float") and callable(target.float):
            target = target.float()

        req_args, _ = _callable_arity(target)
        use_state = req_args >= 2
        state_rank: list[int] = [3]

        def _invoke(s_seq, a_seq):
            if not use_state:
                return _extract_primary_tensor(target(a_seq))
            if state_rank[0] == 3:
                try:
                    return _extract_primary_tensor(target(s_seq, a_seq))
                except (RuntimeError, ValueError):
                    state_rank[0] = 2
            return _extract_primary_tensor(target(s_seq[:, 0, :], a_seq))

        n_a = batch_size * seq_len * action_dim
        n_s = batch_size * seq_len * state_dim
        witness_box: dict[str, Any] = {}

        # Use dyadic float bounds so Hypothesis `width=32` represents every bound exactly in IEEE binary32.
        f32 = st.floats(min_value=-8.0, max_value=8.0, allow_nan=False, allow_infinity=False, width=32)
        nz_delta = st.floats(min_value=0.25, max_value=4.0, allow_nan=False, allow_infinity=False, width=32)
        proj_f32 = st.floats(min_value=0.25, max_value=1.75, allow_nan=False, allow_infinity=False, width=32)

        @settings(
            database=None,
            max_examples=max_examples,
            deadline=None,
            suppress_health_check=[HealthCheck.too_slow, HealthCheck.differing_executors],
        )
        @given(
            a_vals=st.lists(f32, min_size=n_a, max_size=n_a),
            s_vals=st.lists(f32, min_size=n_s if use_state else 1, max_size=n_s if use_state else 1),
            d_vals=st.lists(nz_delta, min_size=n_a, max_size=n_a),
            proj_seed=proj_f32,
        )
        def _prop(a_vals: list[float], s_vals: list[float], d_vals: list[float], proj_seed: float) -> None:
            a = torch.tensor(a_vals, dtype=torch.float32).reshape(batch_size, seq_len, action_dim)
            a.requires_grad_(True)
            s = (
                torch.tensor(s_vals, dtype=torch.float32).reshape(batch_size, seq_len, state_dim)
                if use_state
                else None
            )
            y = _invoke(s, a)
            if not isinstance(y, torch.Tensor):
                y = torch.as_tensor(y, dtype=torch.float32)
            if y.ndim < 2 or y.shape[time_dim] != seq_len:
                witness_box.clear()
                witness_box.update(
                    reason=f"expected output shape[{time_dim}] == {seq_len}, got {tuple(y.shape)}"
                )
                raise AssertionError(witness_box["reason"])
            if not torch.isfinite(y).all():
                witness_box.clear()
                witness_box.update(reason="non-finite values in model forward output")
                raise AssertionError(witness_box["reason"])

            if y.requires_grad:
                for t in range(seq_len - 1):
                    y_t = y.select(time_dim, t)
                    w_t = torch.linspace(
                        proj_seed, proj_seed + 1.125, y_t.numel(), dtype=torch.float32, device=y_t.device
                    ).reshape_as(y_t)
                    grad_a = torch.autograd.grad(
                        (y_t * w_t).sum(), a, retain_graph=True, allow_unused=True
                    )[0]
                    if grad_a is not None:
                        future_grad = grad_a[:, t + 1 :, :].abs()
                        max_leak = float(future_grad.max().item())
                        if max_leak > atol:
                            flat_idx = int(future_grad.argmax().item())
                            fut_step = (t + 1) + (flat_idx // action_dim) % (seq_len - t - 1)
                            witness_box.clear()
                            witness_box.update(
                                mechanism="jacobian_future_leak",
                                step_t=t,
                                future_step=fut_step,
                                max_grad_leak=max_leak,
                                atol=atol,
                                action_witness=_to_rounded_list(a[0], 4),
                            )
                            raise AssertionError(
                                f"causal blindness violated at t={t}: |dy_{t}/da_{fut_step}|={max_leak:.3e} > {atol:.1e}"
                            )

            delta = torch.tensor(d_vals, dtype=torch.float32).reshape(batch_size, seq_len, action_dim)
            with torch.no_grad():
                y_base = y.detach()
                for t in range(seq_len - 1):
                    a_pert = a.detach().clone()
                    a_pert[:, t + 1 :, :] = a_pert[:, t + 1 :, :] + delta[:, t + 1 :, :]
                    y_pert = _invoke(s.detach() if s is not None else None, a_pert)
                    if not isinstance(y_pert, torch.Tensor):
                        y_pert = torch.as_tensor(y_pert, dtype=torch.float32)
                    idx = [slice(None)] * y_base.ndim
                    idx[time_dim] = slice(0, t + 1)
                    diff = (y_base[tuple(idx)] - y_pert[tuple(idx)]).abs()
                    max_diff = float(diff.max().item())
                    if max_diff > atol:
                        witness_box.clear()
                        witness_box.update(
                            mechanism="future_perturbation_leak",
                            step_t=t,
                            future_step=t + 1,
                            max_perturbation_diff=max_diff,
                            atol=atol,
                            action_witness=_to_rounded_list(a[0], 4),
                            perturbed_action_witness=_to_rounded_list(a_pert[0], 4),
                        )
                        raise AssertionError(
                            f"causal blindness violated at t={t}: perturbing a_{{>{t}}} changed y_{{<={t}}} by {max_diff:.3e}"
                        )

        try:
            _prop()
        except Exception as exc:
            return {
                "ok": False,
                "layer": 1,
                "check": "causal_blindness",
                "name": name,
                "counterexample": dict(witness_box) if witness_box else {"exception": str(exc)},
                "error": f"{name}: {exc}",
            }

    return {
        "ok": True,
        "layer": 1,
        "check": "causal_blindness",
        "name": name,
        "examples": max_examples,
    }


def check_zero_residual_fixpoint(
    target: Any,
    *,
    batch_size: int = 2,
    cond_dim: int = 4,
    err_dim: int = 4,
    max_examples: int = 40,
    atol: float = 1e-7,
    check_non_trivial: bool = True,
    name: str = "zero_residual_fixpoint",
) -> dict[str, Any]:
    """Verify exact zero-residual equilibrium `f(c, 0) == 0` across random conditioning `c`."""
    _, given, settings, st, HealthCheck, _ = _load_hypothesis()

    with torch_guard.ieee_fp32_guard() as torch:
        if torch is None:
            return {
                "ok": False,
                "layer": 1,
                "check": "zero_residual_fixpoint",
                "name": name,
                "error": "PyTorch is required for check_zero_residual_fixpoint",
            }
        if hasattr(target, "eval") and callable(target.eval):
            target.eval()
        if hasattr(target, "float") and callable(target.float):
            target = target.float()

        req_args, _ = _callable_arity(target)
        two_arg = req_args >= 2
        n_c = batch_size * cond_dim
        witness_box: dict[str, Any] = {}
        f32 = st.floats(min_value=-16.0, max_value=16.0, allow_nan=False, allow_infinity=False, width=32)

        @settings(
            database=None,
            max_examples=max_examples,
            deadline=None,
            suppress_health_check=[HealthCheck.too_slow, HealthCheck.differing_executors],
        )
        @given(c_vals=st.lists(f32, min_size=n_c, max_size=n_c))
        def _prop(c_vals: list[float]) -> None:
            c = torch.tensor(c_vals, dtype=torch.float32).reshape(batch_size, cond_dim)
            zeros_e = torch.zeros(batch_size, err_dim, dtype=torch.float32)
            with torch.no_grad():
                out = _extract_primary_tensor(target(c, zeros_e) if two_arg else target(zeros_e))
                if not isinstance(out, torch.Tensor):
                    out = torch.as_tensor(out, dtype=torch.float32)
                if not torch.isfinite(out).all():
                    witness_box.clear()
                    witness_box.update(c=_to_rounded_list(c[0], 4), reason="non-finite output at e=0")
                    raise AssertionError("non-finite output at e=0")
                max_abs = float(out.abs().max().item())
                if max_abs > atol:
                    witness_box.clear()
                    witness_box.update(
                        c=_to_rounded_list(c[0], 4),
                        f_at_zero=_to_rounded_list(out[0], 6),
                        max_abs=max_abs,
                        atol=atol,
                    )
                    raise AssertionError(
                        f"zero-residual fixpoint violated: max(|f(c, 0)|)={max_abs:.6g} > atol={atol:.1e}"
                    )

        try:
            _prop()
        except Exception as exc:
            return {
                "ok": False,
                "layer": 1,
                "check": "zero_residual_fixpoint",
                "name": name,
                "counterexample": dict(witness_box) if witness_box else {"exception": str(exc)},
                "error": f"{name}: {exc}",
            }

        if check_non_trivial:
            with torch.no_grad():
                max_signal = 0.0
                for scale in (0.5, -1.25, 3.0):
                    c_probe = torch.linspace(-1.0, 1.0, n_c, dtype=torch.float32).reshape(batch_size, cond_dim)
                    e_probe = torch.full((batch_size, err_dim), scale, dtype=torch.float32)
                    out_nz = _extract_primary_tensor(target(c_probe, e_probe) if two_arg else target(e_probe))
                    if not isinstance(out_nz, torch.Tensor):
                        out_nz = torch.as_tensor(out_nz, dtype=torch.float32)
                    max_signal = max(max_signal, float(out_nz.abs().max().item()))
                if max_signal <= 1e-12:
                    return {
                        "ok": False,
                        "layer": 1,
                        "check": "zero_residual_fixpoint",
                        "name": name,
                        "counterexample": {"max_nonzero_response": max_signal},
                        "error": f"{name}: degenerate identically-zero operator (f(c, e) == 0 for all e != 0)",
                    }

    return {
        "ok": True,
        "layer": 1,
        "check": "zero_residual_fixpoint",
        "name": name,
        "examples": max_examples,
    }


def check_fp_near_zero_stability(
    target: Any,
    *,
    kind: str = "minimum",
    deltas: Sequence[float] = (0.0, 1e-7, 1e-5, 1e-4, 3e-4, 1e-3, 1e-1),
    dim: int = 4,
    k_eps: float = 8.0,
    atol_zero: float = 1e-7,
    atol_grad_zero: float = 1e-6,
    min_root_grad: float = 1e-5,
    value_rel_tol: float = 0.25,
    min_cosine: float = 0.95,
    name: str = "fp_near_zero_stability",
) -> dict[str, Any]:
    """Probe multi-scale IEEE-754 stability near equilibrium (`delta in {0, 1e-7, ..., 1e-1}`) vs FP64 reference."""
    if kind not in {"minimum", "root"}:
        raise ValueError(f"kind must be 'minimum' or 'root', got {kind!r}")

    with torch_guard.ieee_fp32_guard() as torch:
        if torch is None:
            return {
                "ok": False,
                "layer": 1,
                "check": "fp_near_zero_stability",
                "name": name,
                "error": "PyTorch is required for check_fp_near_zero_stability",
            }
        eps32 = float(torch.finfo(torch.float32).eps)
        req_args, _ = _callable_arity(target)
        two_arg = req_args >= 2

        target_32 = copy.deepcopy(target).float().eval() if isinstance(target, torch.nn.Module) else target
        target_64 = copy.deepcopy(target).double().eval() if isinstance(target, torch.nn.Module) else target

        base_pattern = [1.0, -0.75, 0.5, -0.25]
        dir_vals = [base_pattern[i % len(base_pattern)] for i in range(dim)]
        anchor_vals = [1.75 - 0.85 * i for i in range(dim)]

        def _eval_at(fn_obj, dtype, signed_delta: float):
            direction = torch.tensor(dir_vals, dtype=dtype)
            if two_arg:
                anchor = torch.tensor([anchor_vals], dtype=dtype)
                if kind == "minimum":
                    arg = (anchor + signed_delta * direction.unsqueeze(0)).detach().requires_grad_(True)
                    val = _extract_primary_tensor(fn_obj(anchor, arg))
                    in_scale = max(1.0, float(anchor.abs().max().item()), float(arg.abs().max().item()))
                else:
                    arg = (signed_delta * direction.unsqueeze(0)).detach().requires_grad_(True)
                    val = _extract_primary_tensor(fn_obj(anchor, arg))
                    in_scale = max(1.0, float(anchor.abs().max().item()))
            else:
                arg = (signed_delta * direction).detach().requires_grad_(True)
                val = _extract_primary_tensor(fn_obj(arg))
                in_scale = 1.0
            if kind == "minimum":
                loss = val.sum()
            else:
                proj = torch.linspace(0.5, 1.5, val.numel(), dtype=dtype, device=val.device).reshape_as(val)
                loss = (val * proj).sum()
            grad = torch.autograd.grad(loss, arg, allow_unused=True)[0]
            if grad is None:
                grad = torch.zeros_like(arg)
            return val.detach(), grad.detach(), in_scale

        resolution_notes: list[str] = []
        for raw_d in deltas:
            d = float(raw_d)
            if d == 0.0:
                v32, g32, _ = _eval_at(target_32, torch.float32, 0.0)
                if not (torch.isfinite(v32).all() and torch.isfinite(g32).all()):
                    return {
                        "ok": False,
                        "layer": 1,
                        "check": "fp_near_zero_stability",
                        "name": name,
                        "kind": kind,
                        "counterexample": {"delta": 0.0, "reason": "non_finite_at_zero"},
                        "error": f"{name}: non-finite value or gradient at delta=0",
                    }
                v32_max = float(v32.abs().max().item())
                g32_max = float(g32.abs().max().item())
                if v32_max > atol_zero:
                    return {
                        "ok": False,
                        "layer": 1,
                        "check": "fp_near_zero_stability",
                        "name": name,
                        "kind": kind,
                        "counterexample": {"delta": 0.0, "reason": "nonzero_value_at_equilibrium", "max_abs_val": v32_max},
                        "error": f"{name}: value at delta=0 is {v32_max:.3e} > {atol_zero:.1e}",
                    }
                if kind == "minimum" and g32_max > atol_grad_zero:
                    return {
                        "ok": False,
                        "layer": 1,
                        "check": "fp_near_zero_stability",
                        "name": name,
                        "kind": kind,
                        "counterexample": {"delta": 0.0, "reason": "nonzero_gradient_at_minimum", "max_abs_grad": g32_max},
                        "error": f"{name}: minimum operator has non-zero gradient {g32_max:.3e} at delta=0 (causes fixpoint drift)",
                    }
                if kind == "root" and g32_max <= min_root_grad:
                    return {
                        "ok": False,
                        "layer": 1,
                        "check": "fp_near_zero_stability",
                        "name": name,
                        "kind": kind,
                        "counterexample": {"delta": 0.0, "reason": "vanishing_root_jacobian", "max_abs_grad": g32_max},
                        "error": f"{name}: root operator has dead gradient {g32_max:.3e} <= {min_root_grad:.1e} at delta=0",
                    }
                continue

            for signed_d in (d, -d):
                v32, g32, in_scale = _eval_at(target_32, torch.float32, signed_d)
                v64, g64, _ = _eval_at(target_64, torch.float64, signed_d)
                if not (torch.isfinite(v32).all() and torch.isfinite(g32).all()):
                    return {
                        "ok": False,
                        "layer": 1,
                        "check": "fp_near_zero_stability",
                        "name": name,
                        "kind": kind,
                        "counterexample": {"delta": signed_d, "reason": "non_finite"},
                        "error": f"{name}: non-finite FP32 value/gradient at delta={signed_d:+.1e}",
                    }

                if kind == "minimum":
                    min_v32 = float(v32.min().item())
                    if min_v32 < -1e-12:
                        return {
                            "ok": False,
                            "layer": 1,
                            "check": "fp_near_zero_stability",
                            "name": name,
                            "kind": kind,
                            "counterexample": {
                                "delta": signed_d,
                                "reason": "negative_divergence_cancellation",
                                "min_v32": min_v32,
                                "v64": _to_rounded_list(v64, 12),
                            },
                            "error": (
                                f"{name}: FP32 catastrophic cancellation produced negative divergence "
                                f"{min_v32:.3e} at delta={signed_d:+.1e}"
                            ),
                        }
                    val_floor = k_eps * eps32 * max(abs(signed_d), 1e-12) * in_scale
                    v64_sum = float(v64.sum().item())
                    v32_sum = float(v32.double().sum().item())
                    if v64_sum > val_floor:
                        rel_err = abs(v32_sum - v64_sum) / max(abs(v64_sum), 1e-30)
                        if rel_err > value_rel_tol:
                            return {
                                "ok": False,
                                "layer": 1,
                                "check": "fp_near_zero_stability",
                                "name": name,
                                "kind": kind,
                                "counterexample": {
                                    "delta": signed_d,
                                    "reason": "catastrophic_value_cancellation",
                                    "v32_sum": v32_sum,
                                    "v64_sum": v64_sum,
                                    "rel_err": round(rel_err, 6),
                                },
                                "error": (
                                    f"{name}: FP32 value relative error {rel_err:.2%} > {value_rel_tol:.0%} "
                                    f"at delta={signed_d:+.1e} (v32={v32_sum:.3e}, v64={v64_sum:.3e})"
                                ),
                            }

                grad_floor = k_eps * eps32 * in_scale
                g64_flat = g64.reshape(-1)
                g32_flat = g32.double().reshape(-1)
                g64_max = float(g64_flat.abs().max().item())
                g32_max = float(g32_flat.abs().max().item())

                if g64_max <= grad_floor:
                    resolution_notes.append(
                        f"delta={signed_d:+.1e}: below FP32 resolution (|g64|={g64_max:.2e} <= {grad_floor:.2e})"
                    )
                    continue

                if g32_max <= 0.05 * g64_max:
                    return {
                        "ok": False,
                        "layer": 1,
                        "check": "fp_near_zero_stability",
                        "name": name,
                        "kind": kind,
                        "counterexample": {
                            "delta": signed_d,
                            "reason": "dead_or_masked_gradient",
                            "g32_max": g32_max,
                            "g64_max": g64_max,
                        },
                        "error": (
                            f"{name}: dead/masked FP32 gradient at delta={signed_d:+.1e} "
                            f"(|g32|={g32_max:.3e} vs |g64|={g64_max:.3e}; check clamp(min=0) masking)"
                        ),
                    }

                active = g64_flat.abs() > grad_floor
                if bool(active.any().item()) and bool(((g32_flat[active] * g64_flat[active]) <= 0).any().item()):
                    return {
                        "ok": False,
                        "layer": 1,
                        "check": "fp_near_zero_stability",
                        "name": name,
                        "kind": kind,
                        "counterexample": {
                            "delta": signed_d,
                            "reason": "gradient_sign_reversal",
                            "g32": _to_rounded_list(g32_flat, 8),
                            "g64": _to_rounded_list(g64_flat, 8),
                        },
                        "error": f"{name}: FP32 gradient sign reversal vs FP64 at delta={signed_d:+.1e}",
                    }

                denom = float(g32_flat.norm().item() * g64_flat.norm().item())
                cos = float(torch.dot(g32_flat, g64_flat).item()) / max(denom, 1e-30)
                if cos < min_cosine:
                    return {
                        "ok": False,
                        "layer": 1,
                        "check": "fp_near_zero_stability",
                        "name": name,
                        "kind": kind,
                        "counterexample": {
                            "delta": signed_d,
                            "reason": "gradient_cosine_collapse",
                            "cosine": round(cos, 6),
                            "min_cosine": min_cosine,
                        },
                        "error": f"{name}: FP32 gradient cosine {cos:.4f} < {min_cosine:.2f} at delta={signed_d:+.1e}",
                    }

    return {
        "ok": True,
        "layer": 1,
        "check": "fp_near_zero_stability",
        "name": name,
        "kind": kind,
        "resolution_notes": resolution_notes,
    }


def lint_fp_hazards_ast(py_target: str | Path) -> list[str]:
    """Advisory AST lint flagging raw `kl_div(log_softmax(...))` and `clamp(min=0)` divergence masking."""
    target = Path(py_target)
    files: list[Path] = []
    if target.is_file() and target.suffix == ".py":
        files.append(target)
    elif target.is_dir():
        for root, dirs, names in os.walk(target):
            dirs[:] = [d for d in dirs if d not in {"__pycache__", ".git", ".hypothesis", ".pytest_cache"}]
            for fn in sorted(names):
                if fn.endswith(".py"):
                    files.append(Path(root) / fn)

    warnings: list[str] = []

    def _call_name(node: ast.Call) -> str:
        if isinstance(node.func, ast.Name):
            return node.func.id
        if isinstance(node.func, ast.Attribute):
            return node.func.attr
        return ""

    for fpath in files:
        try:
            src = fpath.read_text(encoding="utf-8-sig")
            tree = ast.parse(src, filename=str(fpath))
        except (OSError, SyntaxError):
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            cname = _call_name(node)
            if cname in {"kl_div", "kl_divergence"}:
                inner_calls = {_call_name(sub) for sub in ast.walk(node) if isinstance(sub, ast.Call) and sub is not node}
                if "log_softmax" in inner_calls or cname == "kl_div":
                    warnings.append(
                        f"[fp-hazard-lint] {fpath.name}:{node.lineno}: `{cname}` on probabilities/log_softmax suffers "
                        "FP32 O(1) cancellation near P≈Q; prefer `phi(x) = x - log1p(x)` or direct-from-logits KL "
                        "and verify with `check_fp_near_zero_stability(..., kind='minimum')`"
                    )
            elif cname in {"clamp", "clamp_min"}:
                min_zero = False
                if cname == "clamp_min" and node.args:
                    v = _ast_numeric_value(node.args[0])
                    min_zero = v == 0.0
                for kw in node.keywords:
                    if kw.arg == "min" and _ast_numeric_value(kw.value) == 0.0:
                        min_zero = True
                if min_zero and isinstance(node.func, ast.Attribute):
                    recv_calls = {_call_name(sub) for sub in ast.walk(node.func.value) if isinstance(sub, ast.Call)}
                    has_sub = any(isinstance(sub, ast.BinOp) and isinstance(sub.op, ast.Sub) for sub in ast.walk(node.func.value))
                    if recv_calls & {"kl_div", "kl_divergence", "log", "exp"} or has_sub:
                        warnings.append(
                            f"[fp-hazard-lint] {fpath.name}:{node.lineno}: `{cname}(min=0)` on subtracted/log expression "
                            "masks negative cancellation while leaving zero/reversed gradients; use `x - log1p(x)` instead"
                        )
    return warnings


def check_forward_backward_parity(
    ref_fn: Any,
    cand_fn: Any,
    *,
    input_shapes: Sequence[Sequence[int]] = ((2, 4),),
    max_examples: int = 30,
    atol: float = 1e-4,
    rtol: float = 1e-3,
    min_signal: float = 1e-3,
    name: str = "forward_backward_parity",
) -> dict[str, Any]:
    """Verify forward and backward numerical parity between `ref_fn` and `cand_fn` via Hypothesis."""
    _, given, settings, st, HealthCheck, _ = _load_hypothesis()

    with torch_guard.ieee_fp32_guard() as torch:
        if torch is None:
            return {
                "ok": False,
                "layer": 1,
                "check": "forward_backward_parity",
                "name": name,
                "error": "PyTorch is required for check_forward_backward_parity",
            }
        shapes = [tuple(int(d) for d in shp) for shp in input_shapes]
        counts = [math.prod(shp) for shp in shapes]
        total = sum(counts)
        witness_box: dict[str, Any] = {}
        f32 = st.floats(min_value=-4.0, max_value=4.0, allow_nan=False, allow_infinity=False, width=32)

        @settings(
            database=None,
            max_examples=max_examples,
            deadline=None,
            suppress_health_check=[HealthCheck.too_slow, HealthCheck.differing_executors],
        )
        @given(vals=st.lists(f32, min_size=total, max_size=total))
        def _prop(vals: list[float]) -> None:
            if max(abs(v) for v in vals) < 0.25:
                vals = [v + (0.5 if idx % 2 == 0 else -0.375) for idx, v in enumerate(vals)]
            tensors = []
            offset = 0
            for shp, cnt in zip(shapes, counts):
                tensors.append(torch.tensor(vals[offset : offset + cnt], dtype=torch.float32).reshape(shp))
                offset += cnt
            try:
                torch_guard.assert_module_forward_backward_parity(
                    ref_fn, cand_fn, tensors, atol=atol, rtol=rtol, min_signal=min_signal
                )
            except AssertionError as exc:
                witness_box.clear()
                witness_box.update(
                    inputs=[_to_rounded_list(t, 5) for t in tensors],
                    failure=str(exc),
                )
                raise

        try:
            _prop()
        except Exception as exc:
            return {
                "ok": False,
                "layer": 1,
                "check": "forward_backward_parity",
                "name": name,
                "counterexample": dict(witness_box) if witness_box else {"exception": str(exc)},
                "error": f"{name}: {exc}",
            }

    return {
        "ok": True,
        "layer": 1,
        "check": "forward_backward_parity",
        "name": name,
        "examples": max_examples,
    }


def check_empirical_contraction(
    target: Any,
    gamma: float,
    *,
    dim: int = 4,
    max_examples: int = 40,
    atol: float = 1e-6,
    name: str = "empirical_contraction",
) -> dict[str, Any]:
    """Falsify `||f(x) - f(y)||_2 <= gamma * ||x - y||_2` on live Python/PyTorch code via Hypothesis."""
    _, given, settings, st, HealthCheck, _ = _load_hypothesis()
    g_bound = float(gamma)

    with torch_guard.ieee_fp32_guard() as torch:
        if torch is None:
            return {
                "ok": False,
                "layer": 1,
                "check": "empirical_contraction",
                "name": name,
                "error": "PyTorch is required for check_empirical_contraction",
            }
        target = _instantiate_if_class(target)
        if hasattr(target, "eval") and callable(target.eval):
            target.eval()
        if hasattr(target, "float") and callable(target.float):
            target = target.float()
        req_args, _ = _callable_arity(target)
        two_arg = req_args >= 2

        witness_box: dict[str, Any] = {}
        f32 = st.floats(min_value=-4.0, max_value=4.0, allow_nan=False, allow_infinity=False, width=32)
        nz = st.floats(min_value=0.125, max_value=2.0, allow_nan=False, allow_infinity=False, width=32)

        @settings(
            database=None,
            max_examples=max_examples,
            deadline=None,
            suppress_health_check=[HealthCheck.too_slow, HealthCheck.differing_executors],
        )
        @given(
            x_vals=st.lists(f32, min_size=dim, max_size=dim),
            d_vals=st.lists(nz, min_size=dim, max_size=dim),
            c_vals=st.lists(f32, min_size=dim, max_size=dim),
        )
        def _prop(x_vals: list[float], d_vals: list[float], c_vals: list[float]) -> None:
            x = torch.tensor(x_vals, dtype=torch.float32)
            y = x + torch.tensor(d_vals, dtype=torch.float32)
            c = torch.tensor(c_vals, dtype=torch.float32)
            with torch.no_grad():
                fx = _extract_primary_tensor(target(c, x) if two_arg else target(x))
                fy = _extract_primary_tensor(target(c, y) if two_arg else target(y))
                fx = torch.as_tensor(fx, dtype=torch.float32)
                fy = torch.as_tensor(fy, dtype=torch.float32)
                in_dist = float((x - y).norm().item())
                out_dist = float((fx - fy).norm().item())
                lip = out_dist / max(in_dist, 1e-12)
                if out_dist > g_bound * in_dist + atol:
                    witness_box.clear()
                    witness_box.update(
                        x=_to_rounded_list(x, 5),
                        y=_to_rounded_list(y, 5),
                        empirical_lipschitz=round(lip, 6),
                        claimed_gamma=g_bound,
                    )
                    raise AssertionError(
                        f"empirical Lipschitz {lip:.4f} > claimed contraction modulus gamma={g_bound:.4f}"
                    )

        try:
            _prop()
        except Exception as exc:
            return {
                "ok": False,
                "layer": 1,
                "check": "empirical_contraction",
                "name": name,
                "counterexample": dict(witness_box) if witness_box else {"exception": str(exc)},
                "error": f"{name}: {exc}",
            }

    return {
        "ok": True,
        "layer": 1,
        "check": "empirical_contraction",
        "name": name,
        "claimed_gamma": g_bound,
        "examples": max_examples,
    }
