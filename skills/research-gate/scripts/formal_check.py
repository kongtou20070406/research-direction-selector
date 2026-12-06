"""Executable 4-layer formal verification gate and library (`solve` vs `paper` modes).

Layers:
  1. Property-Based & Floating-Point Falsification (`Hypothesis` + IEEE FP32/FP64 PyTorch):
     - Causal blindness (`dy_t / da_{>t} == 0` + future-action perturbation invariance)
     - Zero-residual fixpoint (`f(c, 0) == 0` + non-degeneracy check)
     - Multi-scale FP near-zero stability (`check_fp_near_zero_stability`, `kind="minimum"|"root"`,
       catching `O(delta^2)` KL/Bregman cancellation, reversed gradients, and `clamp(min=0)` dead gradients)
     - Advisory AST numerical-hazard lint (`lint_fp_hazards_ast`)
     - Forward + backward numerical parity (`torch_guard.assert_module_forward_backward_parity`)
  2. Symbolic & SMT Counterexample Search (`Z3` + `SymPy`):
     - Non-vacuous negation obligations (`premises` satisfiable AND `premises & ~goal == unsat`)
     - Concrete counterexample witness extraction (`s.model()`) when `sat`
     - Built-in verifiers (`prove_unsat`, `check_contraction_ball` w/ AST `code_ref`, `check_lipschitz_margin`)
  3. Machine-Checked Proofs & Code Binding (`Lean 4` + Python `ast`):
     - Comment-safe scanner for `sorry`, `sorryAx`, `admit`, `native_decide`, `implemented_by`,
       `extern`, `unsafe`, and user `axiom` declarations (`solve`: advisory; `paper`: hard fail)
     - `lake env lean` / `lean` compiler check (`-DwarningAsError=true` + `#print axioms` whitelist in `paper` mode)
     - Python `ast` symbol and numeric-constant parity against `reference/*.py`
  4. Hardware Floor, Fusion Blueprint, Static Kernel Lint & PTX/Triton Precheck (`Proofline`, optional 0-GPU):
     - Bottleneck classification (`compute` / `memory` / `serial`) and `>= 1.15x` headroom check
     - Multi-kernel fusion blueprint (`plan_fusion_blueprint`: `status != "trace_error"`, acyclic kernel DAG,
       strict finite metrics via `allow_nan=False`, Mermaid + kernel `fp_error_bound` + D2K + optional `tensorlean_spec`)
     - Static `@triton.jit` kernel lint (`lint_triton_kernel`: advisory warnings or blocking under `--strict`)
     - TensorLean-style PTX / Triton precheck (`verify_ptx_kernel` / `verify_triton_kernel`: sync/race/deadlock,
       Z3 `int32`/loop/TMA counterexamples, and inductive FP round-off bounds; blocking under `--strict`)
"""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
import ast
import atexit
import importlib
import importlib.util
import inspect
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import textwrap
import types
from typing import Any, Sequence

os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")

# Isolate Hypothesis storage in an ephemeral temp folder BEFORE importing hypothesis
# so zero `.hypothesis/` directory is ever created in any repository or working tree.
_HYPOTHESIS_TMP = tempfile.TemporaryDirectory(prefix="rds_formal_hyp_")
atexit.register(_HYPOTHESIS_TMP.cleanup)
os.environ["HYPOTHESIS_STORAGE_DIRECTORY"] = _HYPOTHESIS_TMP.name
try:
    import hypothesis.configuration as _hyp_cfg

    _hyp_cfg.set_hypothesis_home_dir(Path(_HYPOTHESIS_TMP.name))
except ModuleNotFoundError:
    pass

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

import torch_guard  # noqa: E402

_REPO_ROOT = Path(__file__).resolve().parents[3]
_WIN_NO_WINDOW = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)} if os.name == "nt" else {}
_TRITON_SHIM_PIN: list[Any] = []
_BLUEPRINT_BOUNDARY_NOTE = (
    "Heuristic fusion plan and lower-bound reference under an idealized Roofline and hardware-capacity model; "
    "do not report in manuscripts or summaries as an unbreakable physical limit."
)
_VERIFY_PTX_BOUNDARY_NOTE = (
    "Static/symbolic PTX & Triton rule precheck and Lean 4 Spec.KernelSpec skeleton (inspired by TensorLean, "
    "arXiv:2612.05654); not a full automated PTX machine proof—do not report in manuscripts or summaries as a "
    "complete formal PTX proof or an unbreakable physical limit."
)

STANDARD_LEAN_AXIOMS = frozenset({"propext", "Classical.choice", "Quot.sound"})


def _load_hypothesis():
    import hypothesis
    from hypothesis import HealthCheck, Phase, given, settings, strategies as st
    from hypothesis.configuration import set_hypothesis_home_dir

    set_hypothesis_home_dir(Path(_HYPOTHESIS_TMP.name))
    return hypothesis, given, settings, st, HealthCheck, Phase


def _callable_arity(fn: Any) -> tuple[int, bool]:
    """Return `(required_positional_count, has_varargs)` for a function or `nn.Module`."""
    target = fn.forward if hasattr(fn, "forward") and callable(fn.forward) else fn
    try:
        sig = inspect.signature(target)
    except (TypeError, ValueError):
        return 1, True
    req = 0
    has_varargs = False
    for name, param in sig.parameters.items():
        if name == "self":
            continue
        if param.kind == inspect.Parameter.VAR_POSITIONAL:
            has_varargs = True
        elif param.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD):
            if param.default is inspect.Parameter.empty:
                req += 1
    return req, has_varargs


def _extract_primary_tensor(out: Any):
    if hasattr(out, "shape"):
        return out
    if isinstance(out, (tuple, list)):
        for item in out:
            if hasattr(item, "shape"):
                return item
    if isinstance(out, dict):
        for item in out.values():
            if hasattr(item, "shape"):
                return item
    raise TypeError(f"Expected tensor/array output, got {type(out).__name__}")


def _to_rounded_list(val: Any, digits: int = 6) -> Any:
    if hasattr(val, "detach"):
        val = val.detach().cpu().tolist()
    elif hasattr(val, "tolist"):
        val = val.tolist()
    if isinstance(val, list):
        return [_to_rounded_list(v, digits) for v in val]
    if isinstance(val, float):
        return round(val, digits)
    return val


# ---------------------------------------------------------------------------
# Layer 1: Hypothesis Property-Based & Floating-Point Falsification
# ---------------------------------------------------------------------------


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
    """Probe multi-scale IEEE-754 stability near equilibrium (`delta in {0, 1e-7, ..., 1e-1}`) vs FP64 reference.

    Args:
        kind:
          - `"minimum"`: Divergence/Bregman loss at its minimum (`L(0) == 0`, `grad(0) == 0`,
            `L(delta) >= 0`, no `O(1)` cancellation or `clamp(min=0)` dead-gradient masking).
          - `"root"`: Zero-residual / unbiased affine operator at root (`f(c, 0) == 0` AND
            non-zero Jacobian `df/de != 0` at `e == 0`, preserving first-step learning signal).
    """
    if kind not in {"minimum", "root"}:
        raise ValueError(f"kind must be 'minimum' or 'root', got {kind!r}")

    import copy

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
                    # O(delta)-ULP floor separates stable O(delta)-subtracted forms (like x - log1p(x))
                    # from O(1)-cancelled forms (like r - log(r) - 1 or clamped kl_div).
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


# ---------------------------------------------------------------------------
# Layer 4 (Optional): Proofline 0-GPU Hardware Floor, Blueprint & Triton Lint
# ---------------------------------------------------------------------------


def _resolve_proofline_gpu(pl: Any, device: Any) -> Any:
    if not isinstance(device, str):
        return device
    presets = getattr(pl, "GPU_PRESETS", None)
    if isinstance(presets, dict) and device in presets:
        return presets[device]
    parsed = pl.parse_device_spec(device)
    return parsed[0] if isinstance(parsed, tuple) else parsed


def _resolve_proofline_input(pl: Any, input_shape: Any, dtype: str = "bf16") -> Any:
    if isinstance(input_shape, str):
        raw = input_shape.strip()
        try:
            pl_cli = importlib.import_module("proofline.cli")
            return pl_cli.parse_input_spec(raw, default_dtype=dtype)
        except Exception:
            if ";" not in raw and ":" not in raw and "=" not in raw:
                return tuple(int(x.strip()) for x in raw.split(",") if x.strip())
            raise
    if isinstance(input_shape, list):
        return tuple(input_shape)
    return input_shape


def check_proofline_headroom(
    model: Any,
    input_shape: Any,
    *,
    measured_us: float | None = None,
    candidate_us: float | None = None,
    min_headroom: float = 1.15,
    device: str = "rtx5090_measured",
    dtype: str = "bf16",
    require_proofline: bool = False,
    require_eager_headroom: bool = False,
    name: str = "proofline_headroom",
) -> dict[str, Any]:
    """Run 0-GPU Proofline Roofline diagnosis and verify >=1.15x kernel headroom when applicable."""
    pl = torch_guard.load_proofline()
    if pl is None:
        if require_proofline:
            return {
                "ok": False,
                "layer": 4,
                "check": "proofline_headroom",
                "name": name,
                "error": f"{name}: proofline is not installed",
            }
        return {
            "ok": True,
            "status": "skipped",
            "layer": 4,
            "check": "proofline_headroom",
            "name": name,
            "info": "proofline not importable; 0-GPU Roofline check skipped",
        }

    gpu = _resolve_proofline_gpu(pl, device)
    resolved_input = _resolve_proofline_input(pl, input_shape, dtype=dtype)
    rep = pl.analyze(model, resolved_input, gpu, quiet=True, dtype=dtype)
    if not rep.get("ok", True):
        return {
            "ok": False,
            "layer": 4,
            "check": "proofline_headroom",
            "name": name,
            "error": f"{name}: Proofline trace failed: {rep.get('error')}",
        }

    bottleneck = str(rep.get("binding", "unknown"))
    t_stage_us = float(rep["T_stage_fwd_us"])
    t_floor_us = float(rep["T_abs_floor_fwd_us"])
    t_eager_us = float(rep["T_eager_us"])
    eager_headroom_x = t_eager_us / max(t_stage_us, 1e-9)

    summary: dict[str, Any] = {
        "ok": True,
        "layer": 4,
        "check": "proofline_headroom",
        "name": name,
        "device": getattr(gpu, "name", str(device)),
        "dtype": dtype,
        "bottleneck": bottleneck,
        "t_stage_fwd_us": round(t_stage_us, 3),
        "t_abs_floor_fwd_us": round(t_floor_us, 3),
        "t_eager_us": round(t_eager_us, 3),
        "eager_vs_stage_headroom_x": round(eager_headroom_x, 3),
    }

    if candidate_us is not None and float(candidate_us) < 0.98 * t_floor_us:
        summary["ok"] = False
        summary["counterexample"] = {
            "candidate_us": float(candidate_us),
            "t_abs_floor_fwd_us": round(t_floor_us, 3),
        }
        summary["error"] = (
            f"{name}: candidate latency {float(candidate_us):.3f}us violates hardware floor "
            f"{t_floor_us:.3f}us (check missing torch.cuda.synchronize() or shape mismatch)"
        )
        return summary

    if measured_us is not None:
        headroom_x = float(measured_us) / max(t_stage_us, 1e-9)
        summary["measured_us"] = float(measured_us)
        summary["headroom_x"] = round(headroom_x, 3)
        if headroom_x < min_headroom:
            summary["ok"] = False
            summary["counterexample"] = {
                "measured_us": float(measured_us),
                "t_stage_fwd_us": round(t_stage_us, 3),
                "headroom_x": round(headroom_x, 3),
                "min_headroom": min_headroom,
                "bottleneck": bottleneck,
            }
            summary["error"] = (
                f"{name}: insufficient Roofline headroom {headroom_x:.2f}x < {min_headroom:.2f}x "
                f"(measured={float(measured_us):.2f}us vs stage_floor={t_stage_us:.2f}us, bottleneck={bottleneck})"
            )
            return summary
    elif require_eager_headroom and eager_headroom_x < min_headroom:
        summary["ok"] = False
        summary["counterexample"] = {
            "t_eager_us": round(t_eager_us, 3),
            "t_stage_fwd_us": round(t_stage_us, 3),
            "eager_vs_stage_headroom_x": round(eager_headroom_x, 3),
            "min_headroom": min_headroom,
            "bottleneck": bottleneck,
        }
        summary["error"] = (
            f"{name}: eager-vs-stage headroom {eager_headroom_x:.2f}x < {min_headroom:.2f}x "
            f"(bottleneck={bottleneck})"
        )
    return summary


_REQUIRED_BLUEPRINT_FLOATS = (
    "est_speedup_x",
    "HBM_unfused_MB",
    "HBM_fused_MB",
    "HBM_reduction_x",
    "T_unfused_est_us",
    "T_fused_est_us",
)


def _verify_blueprint_finite(bp: dict[str, Any]) -> tuple[bool, str | None]:
    """Verify strict finite JSON serializability (`allow_nan=False`) and numeric summary fields."""
    try:
        json.dumps(bp, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        return False, f"non-finite or non-JSON value in blueprint ({exc})"

    for key in _REQUIRED_BLUEPRINT_FLOATS:
        val = bp.get(key)
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)):
            return False, f"field {key!r} is missing or non-finite: {val!r}"

    for idx, kc in enumerate(bp.get("kernels") or ()):
        if not isinstance(kc, dict):
            return False, f"kernel[{idx}] is not a dict"
        for kfield in ("est_smem_kb", "smem_limit_kb", "T_unfused_us", "T_fused_us", "est_occupancy_pct"):
            if kfield in kc:
                kv = kc[kfield]
                if isinstance(kv, bool) or not isinstance(kv, (int, float)) or not math.isfinite(float(kv)):
                    return False, f"kernel {kc.get('kernel_id', idx)} field {kfield!r} is non-finite: {kv!r}"
    return True, None


def _verify_blueprint_dag_acyclic(bp: dict[str, Any]) -> tuple[bool, list[str] | str | None]:
    """Verify fused kernel quotient graph (`kernels` + `cut_edges`) has valid endpoints and zero cycles."""
    kernels = bp.get("kernels") or ()
    kids: list[str] = []
    seen_kids: set[str] = set()
    for idx, kc in enumerate(kernels):
        kid = str(kc.get("kernel_id", "")).strip()
        if not kid:
            return False, f"kernel[{idx}] missing kernel_id"
        if kid in seen_kids:
            return False, f"duplicate kernel_id {kid!r}"
        seen_kids.add(kid)
        kids.append(kid)

    adj: dict[str, list[str]] = {kid: [] for kid in kids}
    for e_idx, edge in enumerate(bp.get("cut_edges") or ()):
        src = str(edge.get("src_kernel", "")).strip()
        dst = str(edge.get("dst_kernel", "")).strip()
        if src not in seen_kids or dst not in seen_kids:
            return False, f"cut_edge[{e_idx}] ({src!r} -> {dst!r}) references unknown kernel_id"
        if src == dst:
            return False, [src, dst]
        adj[src].append(dst)

    state: dict[str, int] = {kid: 0 for kid in kids}  # 0=unvisited, 1=visiting, 2=done
    stack: list[str] = []

    def _dfs(u: str) -> list[str] | None:
        state[u] = 1
        stack.append(u)
        for v in adj[u]:
            if state[v] == 1:
                cyc_start = stack.index(v)
                return [*stack[cyc_start:], v]
            if state[v] == 0:
                cyc = _dfs(v)
                if cyc is not None:
                    return cyc
        stack.pop()
        state[u] = 2
        return None

    for kid in kids:
        if state[kid] == 0:
            cyc = _dfs(kid)
            if cyc is not None:
                return False, cyc
    return True, None


def _sanitize_artifact_stem(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", name.strip()).strip("._-")
    return cleaned or "proofline_blueprint"


def _summarize_blueprint_kernels(bp: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for kc in bp.get("kernels") or ():
        rows.append(
            {
                "kernel_id": kc.get("kernel_id"),
                "backend": kc.get("backend"),
                "title": kc.get("title"),
                "tile_config": kc.get("tile_config", {}),
                "est_smem_kb": kc.get("est_smem_kb"),
                "smem_limit_kb": kc.get("smem_limit_kb"),
                "est_regs_per_thread": kc.get("est_regs_per_thread"),
                "est_occupancy_pct": kc.get("est_occupancy_pct"),
                "register_spill_risk": kc.get("register_spill_risk"),
                "T_fused_us": kc.get("T_fused_us"),
                "infeasible": bool(kc.get("infeasible", False)),
                "fp_error_bound": kc.get("fp_error_bound", {}),
            }
        )
    return rows


def _write_blueprint_artifacts(bp: dict[str, Any], out_dir: str | Path, stem: str) -> dict[str, str]:
    target_dir = Path(out_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    safe_stem = _sanitize_artifact_stem(stem)

    mermaid_path = target_dir / f"{safe_stem}.mermaid.mmd"
    json_path = target_dir / f"{safe_stem}.blueprint.json"
    d2k_path = target_dir / f"{safe_stem}.d2k_prompt.md"

    mermaid_txt = str(bp.get("mermaid") or "").rstrip() + "\n"
    mermaid_path.write_text(mermaid_txt, encoding="utf-8")

    tensorlean_txt = bp.get("tensorlean_spec") or bp.get("tensorlean")
    kernels_summary = _summarize_blueprint_kernels(bp)
    json_payload = {
        "status": bp.get("status"),
        "phase": bp.get("phase"),
        "model": bp.get("model"),
        "device": bp.get("device"),
        "dtype": bp.get("dtype"),
        "eval_mode": bp.get("eval_mode"),
        "n_ops_unfused": bp.get("n_ops_unfused"),
        "n_kernels_fused": bp.get("n_kernels_fused"),
        "HBM_unfused_MB": bp.get("HBM_unfused_MB"),
        "HBM_fused_MB": bp.get("HBM_fused_MB"),
        "HBM_reduction_x": bp.get("HBM_reduction_x"),
        "T_unfused_est_us": bp.get("T_unfused_est_us"),
        "T_fused_est_us": bp.get("T_fused_est_us"),
        "est_speedup_x": bp.get("est_speedup_x"),
        "eval_cached_subgraphs": bp.get("eval_cached_subgraphs", []),
        "warnings": bp.get("warnings", []),
        "kernels_summary": kernels_summary,
        "kernels": bp.get("kernels", []),
        "cut_edges": bp.get("cut_edges", []),
        "mermaid": bp.get("mermaid"),
        "d2k_agent_prompt": bp.get("d2k_agent_prompt"),
        "tensorlean_spec": tensorlean_txt if isinstance(tensorlean_txt, str) else None,
        "claim_boundary": _BLUEPRINT_BOUNDARY_NOTE,
    }
    json_path.write_text(json.dumps(json_payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")

    md_lines = [
        f"# Zero-GPU Fusion Blueprint — `{bp.get('model', safe_stem)}` on `{bp.get('device', '')}`",
        "",
        f"> **Claim boundary**: {_BLUEPRINT_BOUNDARY_NOTE}",
        "",
        "## Kernel Summary",
        "",
        "| Kernel | Backend | Title | SMEM (KB) | Est. Regs | Occupancy | Est. Latency (us) | Feasible |",
        "|---|---|---|---:|---:|---:|---:|---|",
    ]
    for row in kernels_summary:
        smem_s = f"{row['est_smem_kb']}/{row['smem_limit_kb']}"
        occ_s = f"{row['est_occupancy_pct']}%"
        feas_s = "no" if row["infeasible"] else "yes"
        md_lines.append(
            f"| `{row['kernel_id']}` | `{row['backend']}` | {row['title']} | {smem_s} | "
            f"{row['est_regs_per_thread']} | {occ_s} | {row['T_fused_us']} | {feas_s} |"
        )
    if not kernels_summary:
        md_lines.append("| — | — | (0 runtime compute kernels) | — | — | — | — | — |")
    md_lines.extend(["", str(bp.get("d2k_agent_prompt") or "").rstrip(), ""])
    d2k_path.write_text("\n".join(md_lines), encoding="utf-8")

    artifacts = {
        "blueprint_json": str(json_path),
        "mermaid": str(mermaid_path),
        "d2k_prompt": str(d2k_path),
    }
    if isinstance(tensorlean_txt, str) and tensorlean_txt.strip():
        lean_path = target_dir / f"{safe_stem}.tensorlean.lean"
        lean_path.write_text(tensorlean_txt.rstrip() + "\n", encoding="utf-8")
        artifacts["tensorlean_spec"] = str(lean_path)
    return artifacts


def check_proofline_blueprint(
    model: Any,
    input_shape: Any,
    *,
    device: str = "rtx5090_measured",
    dtype: str = "bf16",
    train: bool = False,
    max_regs: int = 128,
    emit_tensorlean: bool = False,
    out_dir: str | Path | None = None,
    strict: bool = False,
    require_proofline: bool = False,
    name: str = "proofline_blueprint",
) -> dict[str, Any]:
    """Run 0-GPU `proofline.plan_fusion_blueprint`, validate DAG/finite contracts, and dump review artifacts."""
    pl = torch_guard.load_proofline()
    if pl is None or not hasattr(pl, "plan_fusion_blueprint"):
        if require_proofline or strict:
            return {
                "ok": False,
                "status": "missing_dependency",
                "layer": 4,
                "check": "proofline_blueprint",
                "name": name,
                "error": f"{name}: proofline >= 1.7.0 (plan_fusion_blueprint) is not installed",
            }
        return {
            "ok": True,
            "status": "skipped",
            "layer": 4,
            "check": "proofline_blueprint",
            "name": name,
            "info": "proofline >= 1.7.0 not importable; 0-GPU fusion blueprint skipped",
        }

    gpu = _resolve_proofline_gpu(pl, device)
    resolved_input = _resolve_proofline_input(pl, input_shape, dtype=dtype)
    bp_kwargs: dict[str, Any] = {
        "gpu": gpu,
        "dtype": dtype,
        "eval_mode": (not train),
        "max_regs_per_thread": int(max_regs),
    }
    try:
        bp_sig = inspect.signature(pl.plan_fusion_blueprint)
        accepts_tensorlean = (
            "emit_tensorlean" in bp_sig.parameters
            or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in bp_sig.parameters.values())
        )
    except (TypeError, ValueError):
        accepts_tensorlean = bool(emit_tensorlean)
    if accepts_tensorlean:
        bp_kwargs["emit_tensorlean"] = bool(emit_tensorlean)
    bp = pl.plan_fusion_blueprint(model, resolved_input, **bp_kwargs)

    finite_ok, finite_err = _verify_blueprint_finite(bp)
    if not finite_ok:
        return {
            "ok": False,
            "status": "non_finite",
            "layer": 4,
            "check": "proofline_blueprint",
            "name": name,
            "error": f"{name}: {finite_err}",
        }

    status = str(bp.get("status", "unknown"))
    trace_err = bp.get("trace_error")
    if status == "trace_error" or trace_err:
        return {
            "ok": False,
            "status": "trace_error",
            "layer": 4,
            "check": "proofline_blueprint",
            "name": name,
            "counterexample": {"status": status, "trace_error": trace_err},
            "error": f"{name}: fusion blueprint trace_error — fix traceability before writing kernels: {trace_err or status}",
        }

    acyclic_ok, cycle_info = _verify_blueprint_dag_acyclic(bp)
    if not acyclic_ok:
        return {
            "ok": False,
            "status": "cyclic_dag",
            "layer": 4,
            "check": "proofline_blueprint",
            "name": name,
            "counterexample": {"cycle": cycle_info},
            "error": f"{name}: fusion blueprint kernel quotient graph is not a valid DAG ({cycle_info})",
        }

    bp_warnings = [f"{name}: {w}" for w in (bp.get("warnings") or ())]
    if status == "infeasible":
        inf_Note = (
            f"{name}: fusion blueprint status='infeasible' — retile BLOCK/halo or adjust --blueprint-max-regs "
            "before writing kernels (est_speedup_x suppressed to 0.0)"
        )
        if not any("status='infeasible'" in w for w in bp_warnings):
            bp_warnings.insert(0, inf_Note)

    tensorlean_emitted = bool(bp.get("tensorlean_spec") or bp.get("tensorlean"))
    if emit_tensorlean and not tensorlean_emitted:
        bp_warnings.append(
            f"{name}: --emit-tensorlean requested, but proofline did not emit tensorlean_spec (upgrade to proofline >= 1.8.0)"
        )

    artifacts: dict[str, str] = {}
    if out_dir is not None:
        artifacts = _write_blueprint_artifacts(bp, out_dir, stem=name)

    ok = not (strict and (status == "infeasible" or (emit_tensorlean and not tensorlean_emitted)))
    res: dict[str, Any] = {
        "ok": ok,
        "status": status,
        "layer": 4,
        "check": "proofline_blueprint",
        "name": name,
        "device": bp.get("device", str(device)),
        "dtype": dtype,
        "phase": bp.get("phase"),
        "n_ops_unfused": bp.get("n_ops_unfused"),
        "n_kernels_fused": bp.get("n_kernels_fused"),
        "est_speedup_x": bp.get("est_speedup_x"),
        "hbm_reduction_x": bp.get("HBM_reduction_x"),
        "tensorlean_emitted": tensorlean_emitted,
        "kernels_summary": _summarize_blueprint_kernels(bp),
        "warnings": bp_warnings,
        "scope": "heuristic_roofline_capacity_model",
    }
    if artifacts:
        res["artifacts"] = artifacts
    if not ok:
        res["counterexample"] = {"status": status, "warnings": bp_warnings}
        res["error"] = bp_warnings[0] if bp_warnings else f"{name}: blueprint infeasible under --strict"
    return res


def _decorator_is_triton_jit(dec: ast.AST) -> bool:
    target = dec.func if isinstance(dec, ast.Call) else dec
    if isinstance(target, ast.Name):
        return target.id == "jit"
    if isinstance(target, ast.Attribute):
        return target.attr == "jit"
    return False


def _extract_triton_meta_defaults(fn_node: ast.FunctionDef) -> dict[str, int]:
    """Extract default integer tile/stage metadata from `@triton.autotune` or function defaults via AST."""
    meta: dict[str, int] = {}
    all_args = list(fn_node.args.args)
    n_defaults = len(fn_node.args.defaults)
    if n_defaults:
        for arg_node, def_node in zip(all_args[-n_defaults:], fn_node.args.defaults):
            if isinstance(def_node, ast.Constant) and isinstance(def_node.value, int) and not isinstance(def_node.value, bool):
                meta[arg_node.arg] = int(def_node.value)
    for kw_arg, kw_def in zip(fn_node.args.kwonlyargs, fn_node.args.kw_defaults):
        if kw_def is not None and isinstance(kw_def, ast.Constant) and isinstance(kw_def.value, int) and not isinstance(kw_def.value, bool):
            meta[kw_arg.arg] = int(kw_def.value)

    for dec in fn_node.decorator_list:
        if not isinstance(dec, ast.Call):
            continue
        func_name = dec.func.attr if isinstance(dec.func, ast.Attribute) else (dec.func.id if isinstance(dec.func, ast.Name) else "")
        if func_name != "autotune":
            continue
        for kw in dec.keywords:
            if kw.arg == "configs" and isinstance(kw.value, (ast.List, ast.Tuple)) and kw.value.elts:
                first_cfg = kw.value.elts[0]
                if isinstance(first_cfg, ast.Call):
                    if first_cfg.args and isinstance(first_cfg.args[0], ast.Dict):
                        for dk, dv in zip(first_cfg.args[0].keys, first_cfg.args[0].values):
                            if (
                                isinstance(dk, ast.Constant)
                                and isinstance(dk.value, str)
                                and isinstance(dv, ast.Constant)
                                and isinstance(dv.value, int)
                                and not isinstance(dv.value, bool)
                            ):
                                meta.setdefault(dk.value, int(dv.value))
                    for ckw in first_cfg.keywords:
                        if (
                            ckw.arg
                            and isinstance(ckw.value, ast.Constant)
                            and isinstance(ckw.value.value, int)
                            and not isinstance(ckw.value.value, bool)
                        ):
                            meta.setdefault(ckw.arg, int(ckw.value.value))
    return meta


class _ASTTritonKernelShim:
    """Zero-GPU, zero-import shim exposing `_src`, `signature`, and `configs` to `proofline.lint_triton_kernel`."""

    def __init__(self, fn_name: str, src: str, signature: inspect.Signature, meta_defaults: dict[str, int]) -> None:
        self.__name__ = fn_name
        self._src = src
        self.signature = signature
        self.configs = [types.SimpleNamespace(kwargs=dict(meta_defaults))] if meta_defaults else []


def discover_triton_kernels_ast(
    target_path: str | Path,
    *,
    errors_out: list[tuple[str, str]] | None = None,
) -> list[dict[str, Any]]:
    """Discover `@triton.jit` functions in a Python file or directory purely via AST (works without `triton` or GPU)."""
    root = Path(target_path)
    py_files: list[Path] = []
    if root.is_file() and root.suffix == ".py":
        py_files = [root]
    elif root.is_dir():
        py_files = sorted(
            p for p in root.rglob("*.py")
            if not any(part.startswith(".") or part == "__pycache__" for part in p.relative_to(root).parts)
        )

    discovered: list[dict[str, Any]] = []
    for py_file in py_files:
        try:
            source = py_file.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=str(py_file))
        except (OSError, SyntaxError) as exc:
            if errors_out is not None:
                errors_out.append((py_file.name, f"{type(exc).__name__}: {exc}"))
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef):
                continue
            if not any(_decorator_is_triton_jit(d) for d in node.decorator_list):
                continue
            seg = ast.get_source_segment(source, node) or ast.unparse(node)
            clean_fn = ast.FunctionDef(
                name=node.name,
                args=node.args,
                body=node.body,
                decorator_list=[],
                returns=node.returns,
                type_comment=node.type_comment,
            )
            ast.fix_missing_locations(clean_fn)
            dedented = textwrap.dedent(seg)
            try:
                parsed_seg = ast.parse(dedented)
                if not any(isinstance(n, ast.FunctionDef) for n in parsed_seg.body):
                    dedented = ast.unparse(clean_fn)
            except SyntaxError:
                dedented = ast.unparse(clean_fn)

            params = [
                inspect.Parameter(arg.arg, inspect.Parameter.POSITIONAL_OR_KEYWORD)
                for arg in node.args.args
            ]
            meta_defaults = _extract_triton_meta_defaults(node)
            shim = _ASTTritonKernelShim(
                fn_name=node.name,
                src=dedented,
                signature=inspect.Signature(params),
                meta_defaults=meta_defaults,
            )
            _TRITON_SHIM_PIN.append(shim)
            discovered.append(
                {
                    "file": str(py_file),
                    "kernel": node.name,
                    "lineno": node.lineno,
                    "shim": shim,
                }
            )
    return discovered


def check_triton_kernels(
    target_path: str | Path,
    *,
    device: str = "rtx5090_measured",
    dtype: str = "bf16",
    grid: int | tuple[int, ...] = (128,),
    block_sizes: dict[str, int] | None = None,
    strict: bool = False,
    require_proofline: bool = False,
    name: str = "triton_kernel_lint",
) -> dict[str, Any]:
    """Run zero-GPU `proofline.lint_triton_kernel` across all `@triton.jit` kernels under `target_path`."""
    pl = torch_guard.load_proofline()
    if pl is None or not hasattr(pl, "lint_triton_kernel"):
        if require_proofline:
            return {
                "ok": False,
                "layer": 4,
                "check": "triton_kernel_lint",
                "name": name,
                "error": f"{name}: proofline >= 1.6.0 (lint_triton_kernel) is not installed",
            }
        return {
            "ok": True,
            "status": "skipped",
            "layer": 4,
            "check": "triton_kernel_lint",
            "name": name,
            "info": "proofline not importable; 0-GPU Triton kernel lint skipped",
        }

    kernels = discover_triton_kernels_ast(target_path)
    if not kernels:
        return {
            "ok": True,
            "status": "no_kernels",
            "layer": 4,
            "check": "triton_kernel_lint",
            "name": name,
            "kernels_linted": [],
            "warnings": [],
        }

    gpu = _resolve_proofline_gpu(pl, device)
    reports: list[dict[str, Any]] = []
    warn_msgs: list[str] = []
    for item in kernels:
        rep = pl.lint_triton_kernel(
            item["shim"],
            grid=grid,
            block_sizes=block_sizes,
            dtype=dtype,
            gpu=gpu,
        )
        json.dumps(rep, ensure_ascii=False, allow_nan=False)
        k_file = Path(item["file"]).name
        for w in rep.get("warnings") or ():
            sev = str(w.get("severity", "warn")).upper()
            code = str(w.get("code", "TRITON"))
            msg = str(w.get("message", ""))
            warn_msgs.append(f"{k_file}:{item['kernel']} [{sev} {code}] {msg}")
        reports.append(
            {
                "file": item["file"],
                "kernel": rep.get("kernel", item["kernel"]),
                "device": rep.get("device", str(device)),
                "waves": rep.get("waves"),
                "wave_efficiency": rep.get("wave_efficiency"),
                "est_smem_kb": rep.get("est_smem_kb"),
                "smem_limit_kb": rep.get("smem_limit_kb"),
                "binding": rep.get("binding"),
                "T_floor_us": rep.get("T_floor_us"),
                "warnings": rep.get("warnings", []),
            }
        )

    ok = False if (strict and warn_msgs) else True
    out: dict[str, Any] = {
        "ok": ok,
        "status": "warnings" if warn_msgs else "ok",
        "layer": 4,
        "check": "triton_kernel_lint",
        "name": name,
        "kernels_linted": reports,
        "warnings": warn_msgs,
    }
    if not ok:
        out["errors"] = list(warn_msgs)
        out["error"] = warn_msgs[0]
    return out


def _discover_ptx_files(target_path: str | Path) -> list[Path]:
    root = Path(target_path)
    if root.is_file() and root.suffix.lower() == ".ptx":
        return [root]
    if root.is_dir():
        return sorted(
            p for p in root.rglob("*.ptx")
            if not any(part.startswith(".") or part == "__pycache__" for part in p.relative_to(root).parts)
        )
    return []


def _has_verify_ptx_targets(target_path: str | Path) -> bool:
    return bool(_discover_ptx_files(target_path) or discover_triton_kernels_ast(target_path))


def _strip_ptx_leading_comments(text: str) -> str:
    s = text.lstrip()
    while True:
        if s.startswith("/*"):
            end_c = s.find("*/", 2)
            if end_c < 0:
                break
            s = s[end_c + 2 :].lstrip()
        elif s.startswith("//"):
            nl_c = s.find("\n")
            if nl_c < 0:
                return ""
            s = s[nl_c + 1 :].lstrip()
        else:
            break
    return s


def _synthesize_verify_parse_error(target_label: str, code: str, message: str) -> dict[str, Any]:
    return {
        "status": "parse_error",
        "ok": False,
        "analysis_complete": False,
        "solver_backend": "not_run",
        "fp_error_bound": {"status": "unavailable", "reason": message},
        "findings": [
            {
                "code": code,
                "category": "parse_error",
                "severity": "high",
                "kernel": target_label,
                "line": 1,
                "message": message,
                "counterexample": None,
                "reference": "arXiv:2612.05654",
            }
        ],
        "summary": {"n_high": 1, "n_medium": 0, "n_low": 0, "has_z3_counterexample": False},
    }


def check_verify_ptx(
    target: Any,
    *,
    device: str = "rtx5090_measured",
    arch: str | None = None,
    dtype: str = "bf16",
    grid: int | tuple[int, ...] = (128,),
    block_sizes: dict[str, int] | None = None,
    max_dim: int = 131072,
    spec_tol: dict[str, Any] | None = None,
    input_bound: float = 6.0,
    use_z3: bool = True,
    strict: bool = False,
    require_proofline: bool = False,
    name: str = "proofline_verify_ptx",
) -> dict[str, Any]:
    """Run zero-GPU `proofline.verify_ptx_kernel` / `verify_triton_kernel` on `.ptx`, `file.py:kernel`, or `engine/`."""
    pl = torch_guard.load_proofline()
    if pl is None or not (hasattr(pl, "verify_ptx_kernel") and hasattr(pl, "verify_triton_kernel")):
        if require_proofline or strict:
            return {
                "ok": False,
                "status": "missing_dependency",
                "analysis_complete": False,
                "layer": 4,
                "check": "proofline_verify_ptx",
                "name": name,
                "error": f"{name}: proofline >= 1.8.0 (verify_ptx_kernel / verify_triton_kernel) is not installed",
            }
        return {
            "ok": True,
            "status": "skipped",
            "layer": 4,
            "check": "proofline_verify_ptx",
            "name": name,
            "info": "proofline >= 1.8.0 not importable; 0-GPU PTX/Triton precheck skipped",
        }

    ptx_arch: str | None = None
    if arch is not None and str(arch).strip():
        raw_arch = str(arch).strip()
        presets = getattr(pl, "GPU_PRESETS", None)
        if isinstance(presets, dict):
            by_low = {k.lower(): k for k in presets}
            pkey = by_low.get(raw_arch.lower())
            if pkey is not None and str(getattr(presets[pkey], "arch", "")).startswith("sm"):
                ptx_arch = str(presets[pkey].arch)
        if ptx_arch is None:
            ptx_arch = raw_arch

    triton_gpu = _resolve_proofline_gpu(pl, arch if (arch is not None and str(arch).strip()) else device)

    # Resolve target into `(label, kind, payload)` items without touching any GPU.
    work_items: list[tuple[str, str, Any]] = []
    if not isinstance(target, (str, Path)):
        work_items.append((getattr(target, "__name__", name), "triton", target))
    else:
        raw_str = str(target)
        trimmed = raw_str.strip()
        s_ptx = _strip_ptx_leading_comments(raw_str)
        is_raw_ptx = (
            not trimmed.lower().endswith(".ptx")
            and not Path(trimmed).exists()
            and (
                "\n" in raw_str
                or "\r" in raw_str
                or s_ptx.startswith((".version", ".target", ".entry", ".visible", ".func", ".address_size"))
            )
        )
        if is_raw_ptx:
            work_items.append((name, "ptx_source", raw_str))
        elif trimmed.lower().endswith(".ptx"):
            p_ptx = Path(trimmed)
            if p_ptx.is_file():
                work_items.append((p_ptx.name, "ptx_file", p_ptx))
            else:
                work_items.append((p_ptx.name or trimmed, "synth_error", (
                    "PTX-FILE-NOT-FOUND",
                    f"PTX file not found: {trimmed!r}",
                )))
        elif not Path(trimmed).exists() and ":" in trimmed[2:]:
            mod_part, _, fn_name = trimmed.rpartition(":")
            mod_part = mod_part.strip()
            fn_name = fn_name.strip()
            mod_path = Path(mod_part)
            if not fn_name:
                work_items.append((trimmed, "synth_error", (
                    "VERIFY-TARGET-INVALID",
                    f"Missing kernel name after ':' in {trimmed!r}",
                )))
            elif mod_path.is_file():
                matched = [k for k in discover_triton_kernels_ast(mod_path) if k["kernel"] == fn_name]
                if matched:
                    work_items.append((f"{mod_path.name}:{fn_name}", "triton", matched[0]["shim"]))
                else:
                    prev_cuda = os.environ.get("CUDA_VISIBLE_DEVICES")
                    os.environ["CUDA_VISIBLE_DEVICES"] = ""
                    try:
                        loaded = _load_python_file(mod_path, "formal_verify_ptx")
                        if hasattr(loaded, fn_name):
                            work_items.append((f"{mod_path.name}:{fn_name}", "triton", getattr(loaded, fn_name)))
                        else:
                            work_items.append((f"{mod_path.name}:{fn_name}", "synth_error", (
                                "VERIFY-TARGET-NOT-FOUND",
                                f"Kernel {fn_name!r} not found in {mod_path.name}",
                            )))
                    except Exception as exc:
                        work_items.append((f"{mod_path.name}:{fn_name}", "synth_error", (
                            "VERIFY-MODULE-LOAD-ERROR",
                            f"Could not load {mod_path.name}:{fn_name}: {exc}",
                        )))
                    finally:
                        if prev_cuda is None:
                            os.environ.pop("CUDA_VISIBLE_DEVICES", None)
                        else:
                            os.environ["CUDA_VISIBLE_DEVICES"] = prev_cuda
            elif mod_part.lower().endswith(".py") or "/" in mod_part or "\\" in mod_part:
                work_items.append((trimmed, "synth_error", (
                    "VERIFY-FILE-NOT-FOUND",
                    f"Python kernel module not found: {mod_part!r}",
                )))
            else:
                prev_cuda = os.environ.get("CUDA_VISIBLE_DEVICES")
                os.environ["CUDA_VISIBLE_DEVICES"] = ""
                try:
                    loaded_mod = importlib.import_module(mod_part)
                    if hasattr(loaded_mod, fn_name):
                        work_items.append((f"{mod_part}:{fn_name}", "triton", getattr(loaded_mod, fn_name)))
                    else:
                        work_items.append((trimmed, "synth_error", (
                            "VERIFY-TARGET-NOT-FOUND",
                            f"Kernel {fn_name!r} not found in module {mod_part!r}",
                        )))
                except Exception as exc:
                    work_items.append((trimmed, "synth_error", (
                        "VERIFY-MODULE-LOAD-ERROR",
                        f"Could not import {mod_part!r}: {exc}",
                    )))
                finally:
                    if prev_cuda is None:
                        os.environ.pop("CUDA_VISIBLE_DEVICES", None)
                    else:
                        os.environ["CUDA_VISIBLE_DEVICES"] = prev_cuda
        elif Path(trimmed).exists():
            root = Path(trimmed)
            scan_errors: list[tuple[str, str]] = []
            for p_ptx in _discover_ptx_files(root):
                work_items.append((p_ptx.name, "ptx_file", p_ptx))
            for k_item in discover_triton_kernels_ast(root, errors_out=scan_errors):
                work_items.append((f"{Path(k_item['file']).name}:{k_item['kernel']}", "triton", k_item["shim"]))
            for err_file, err_msg in scan_errors:
                work_items.append((err_file, "synth_error", (
                    "VERIFY-SYNTAX-ERROR",
                    f"Failed to parse {err_file}: {err_msg}",
                )))
            if not work_items:
                res_empty: dict[str, Any] = {
                    "ok": not strict,
                    "status": "no_kernels",
                    "analysis_complete": not strict,
                    "layer": 4,
                    "check": "proofline_verify_ptx",
                    "name": name,
                    "targets_verified": [],
                    "findings": [],
                    "fp_error_bounds": [],
                    "warnings": (
                        [f"{name}: no .ptx or @triton.jit kernels found in {trimmed!r}"]
                        if strict else []
                    ),
                    "scope": "heuristic_static_symbolic_precheck",
                    "claim_boundary": _VERIFY_PTX_BOUNDARY_NOTE,
                }
                if strict:
                    res_empty["error"] = f"{name}: no .ptx or @triton.jit kernels found in {trimmed!r} under --strict"
                return res_empty
        else:
            work_items.append((trimmed or name, "synth_error", (
                "VERIFY-TARGET-NOT-FOUND",
                f"Target path or module:kernel not found: {trimmed!r}",
            )))

    status_rank = {"parse_error": 0, "fail": 1, "inconclusive": 2, "warn": 3, "pass": 4}
    worst_status = "pass"
    all_complete = True
    has_high = False
    all_findings: list[dict[str, Any]] = []
    fp_bounds: list[dict[str, Any]] = []
    target_reports: list[dict[str, Any]] = []
    warn_msgs: list[str] = []
    strict_err_msgs: list[str] = []
    first_z3_ce: dict[str, Any] | None = None

    for item_label, kind, payload in work_items:
        if kind == "synth_error":
            err_code, err_msg = payload
            rep = _synthesize_verify_parse_error(item_label, err_code, err_msg)
        elif kind in ("ptx_file", "ptx_source"):
            rep = pl.verify_ptx_kernel(
                payload,
                arch=ptx_arch,
                spec_tol=spec_tol,
                max_dim=int(max_dim),
                use_z3=bool(use_z3),
                input_bound=float(input_bound),
            )
        else:
            rep = pl.verify_triton_kernel(
                payload,
                grid=grid,
                block_sizes=block_sizes,
                dtype=dtype,
                gpu=triton_gpu,
                max_dim=int(max_dim),
                use_z3=bool(use_z3),
                spec_tol=spec_tol,
                input_bound=float(input_bound),
            )

        try:
            json.dumps(rep, ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError) as exc:
            return {
                "ok": False,
                "status": "non_finite",
                "analysis_complete": False,
                "layer": 4,
                "check": "proofline_verify_ptx",
                "name": name,
                "error": f"{name} ({item_label}): non-finite or non-JSON value in verify-ptx report ({exc})",
            }

        rep_status = str(rep.get("status", "unknown"))
        if status_rank.get(rep_status, 0) < status_rank.get(worst_status, 4):
            worst_status = rep_status

        rep_incomplete = (
            (rep.get("analysis_complete") is False)
            or rep_status in ("parse_error", "inconclusive")
            or (isinstance(rep.get("ptx_audit"), dict) and rep["ptx_audit"].get("analysis_complete") is False)
            or any(isinstance(k, dict) and k.get("analysis_complete") is False for k in (rep.get("kernels") or ()))
        )
        rep_complete = not rep_incomplete
        if not rep_complete:
            all_complete = False

        if isinstance(rep.get("fp_error_bound"), dict) and rep["fp_error_bound"]:
            fp_bounds.append({"target": item_label, "kernel": rep.get("kernel", item_label), "fp_error_bound": rep["fp_error_bound"]})
        for ksum in rep.get("kernels") or ():
            if isinstance(ksum, dict) and isinstance(ksum.get("fp_error_bound"), dict) and ksum["fp_error_bound"]:
                fp_bounds.append({
                    "target": item_label,
                    "kernel": ksum.get("name", ksum.get("kernel", item_label)),
                    "fp_error_bound": ksum["fp_error_bound"],
                })

        rep_findings = list(rep.get("findings") or ())
        for f in rep_findings:
            if not isinstance(f, dict):
                continue
            all_findings.append(f)
            sev = str(f.get("severity", "info")).lower()
            code = str(f.get("code", "VERIFY-PTX"))
            k_lbl = str(f.get("kernel", item_label))
            line_no = f.get("line", 1)
            msg = str(f.get("message", ""))
            ce = f.get("counterexample")
            if first_z3_ce is None and isinstance(ce, dict):
                first_z3_ce = ce
            ce_suffix = f" (counterexample={ce})" if isinstance(ce, dict) else ""
            formatted = f"{item_label}:{k_lbl}:{line_no} [{sev.upper()} {code}] {msg}{ce_suffix}"
            warn_msgs.append(formatted)
            if sev in ("high", "critical", "error"):
                has_high = True
                strict_err_msgs.append(formatted)

        if rep_status in ("fail", "parse_error", "inconclusive") or not rep_complete:
            status_note = f"{item_label}: verify-ptx status={rep_status!r}, analysis_complete={rep_complete}"
            if not rep_findings:
                warn_msgs.append(status_note)
            if not any(m.startswith(f"{item_label}:") for m in strict_err_msgs):
                strict_err_msgs.append(status_note)

        target_reports.append(
            {
                "target": item_label,
                "kind": "ptx" if kind in ("ptx_file", "ptx_source") else ("triton" if kind == "triton" else "error"),
                "status": rep_status,
                "analysis_complete": rep_complete,
                "solver_backend": rep.get("solver_backend"),
                "fp_error_bound": rep.get("fp_error_bound"),
                "summary": rep.get("summary", {}),
                "findings": rep_findings,
            }
        )

    strict_fail = worst_status in ("fail", "parse_error", "inconclusive") or (not all_complete) or has_high
    ok = False if (strict and strict_fail) else True
    out: dict[str, Any] = {
        "ok": ok,
        "status": worst_status,
        "analysis_complete": all_complete,
        "layer": 4,
        "check": "proofline_verify_ptx",
        "name": name,
        "targets_verified": target_reports,
        "findings": all_findings,
        "fp_error_bounds": fp_bounds,
        "warnings": warn_msgs,
        "scope": "heuristic_static_symbolic_precheck",
        "claim_boundary": _VERIFY_PTX_BOUNDARY_NOTE,
    }
    if not ok:
        errs = strict_err_msgs or warn_msgs or [f"{name}: verify-ptx failed under --strict (status={worst_status})"]
        out["errors"] = list(errs)
        out["error"] = errs[0]
        out["counterexample"] = first_z3_ce or {
            "status": worst_status,
            "analysis_complete": all_complete,
            "n_findings": len(all_findings),
        }
    return out


def _find_sibling_engine_dir(py_path: Path, explicit_engine_dir: str | Path | None = None) -> Path | None:
    if explicit_engine_dir is not None:
        cand = Path(explicit_engine_dir)
        return cand if cand.exists() else None
    resolved = py_path.resolve()
    for anc in (resolved.parent, *resolved.parents):
        if anc.name == "engine" and anc.is_dir():
            return anc
    if resolved.parent.name == "reference":
        sib = resolved.parent.parent / "engine"
        if sib.is_dir():
            return sib
    direct = resolved.parent / "engine"
    if direct.is_dir():
        return direct
    return None


def _engine_has_operator_changes(engine_dir: Path) -> bool:
    if not engine_dir.exists():
        return False
    op_exts = {".py", ".ptx", ".cu", ".cuh", ".cpp", ".cc"}
    try:
        proc = subprocess.run(
            ["git", "status", "--porcelain", "--", str(engine_dir)],
            cwd=str(engine_dir.parent),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=5,
            check=False,
            **_WIN_NO_WINDOW,
        )
        if proc.returncode == 0:
            for line in proc.stdout.splitlines():
                rel = line[3:].strip().strip('"')
                if Path(rel).suffix.lower() in op_exts and Path(rel).name != "__init__.py":
                    return True
            return False
    except OSError:
        pass
    if engine_dir.is_file():
        return engine_dir.suffix.lower() in op_exts
    return any(
        p.suffix.lower() in op_exts and p.name != "__init__.py"
        for p in engine_dir.rglob("*")
        if p.is_file() and "__pycache__" not in p.parts
    )


def _default_blueprint_out_dir(py_path: Path, explicit_out_dir: str | Path | None) -> Path | None:
    if explicit_out_dir is not None:
        return Path(explicit_out_dir)
    cwd = Path.cwd().resolve()
    if cwd != _REPO_ROOT.resolve():
        return cwd / "proofline_blueprint"
    resolved_py = py_path.resolve()
    try:
        resolved_py.relative_to(_REPO_ROOT.resolve())
        return None
    except ValueError:
        base = resolved_py.parent.parent if resolved_py.parent.name in {"reference", "engine"} else resolved_py.parent
        return base / "proofline_blueprint"


# ---------------------------------------------------------------------------
# Layer 2: Z3 / SymPy Symbolic Counterexample Search
# ---------------------------------------------------------------------------


def _sympy_to_z3(expr: Any, z3_mod: Any, sym_cache: dict[str, Any]):
    import sympy as sp

    if isinstance(expr, bool):
        return z3_mod.BoolVal(expr)
    if isinstance(expr, (int, float)):
        return z3_mod.RealVal(str(expr))
    if isinstance(expr, sp.Rational):
        return z3_mod.RealVal(f"{int(expr.p)}/{int(expr.q)}")
    if isinstance(expr, sp.Number):
        return z3_mod.RealVal(str(float(expr)))
    if isinstance(expr, sp.Symbol):
        if expr.name not in sym_cache:
            sym_cache[expr.name] = z3_mod.Real(expr.name)
        return sym_cache[expr.name]
    if isinstance(expr, sp.Add):
        terms = [_sympy_to_z3(a, z3_mod, sym_cache) for a in expr.args]
        acc = terms[0]
        for t in terms[1:]:
            acc = acc + t
        return acc
    if isinstance(expr, sp.Mul):
        factors = [_sympy_to_z3(a, z3_mod, sym_cache) for a in expr.args]
        acc = factors[0]
        for f in factors[1:]:
            acc = acc * f
        return acc
    if isinstance(expr, sp.Pow):
        base = _sympy_to_z3(expr.args[0], z3_mod, sym_cache)
        exp = expr.args[1]
        if isinstance(exp, sp.Integer) and int(exp) >= 0:
            n = int(exp)
            if n == 0:
                return z3_mod.RealVal("1")
            acc = base
            for _ in range(n - 1):
                acc = acc * base
            return acc
        return base ** _sympy_to_z3(exp, z3_mod, sym_cache)
    if isinstance(expr, sp.Abs):
        inner = _sympy_to_z3(expr.args[0], z3_mod, sym_cache)
        return z3_mod.If(inner >= 0, inner, -inner)
    rel_map = {
        sp.StrictGreaterThan: lambda a, b: a > b,
        sp.GreaterThan: lambda a, b: a >= b,
        sp.StrictLessThan: lambda a, b: a < b,
        sp.LessThan: lambda a, b: a <= b,
        sp.Equality: lambda a, b: a == b,
        sp.Unequality: lambda a, b: a != b,
    }
    for cls, op in rel_map.items():
        if isinstance(expr, cls):
            return op(_sympy_to_z3(expr.args[0], z3_mod, sym_cache), _sympy_to_z3(expr.args[1], z3_mod, sym_cache))
    if isinstance(expr, sp.And):
        return z3_mod.And(*[_sympy_to_z3(a, z3_mod, sym_cache) for a in expr.args])
    if isinstance(expr, sp.Or):
        return z3_mod.Or(*[_sympy_to_z3(a, z3_mod, sym_cache) for a in expr.args])
    if isinstance(expr, sp.Not):
        return z3_mod.Not(_sympy_to_z3(expr.args[0], z3_mod, sym_cache))
    raise TypeError(f"Unsupported expression in Z3 bridge: {type(expr).__name__} ({expr!r})")


def _coerce_z3_bools(items: Any, z3_mod: Any, sym_cache: dict[str, Any]) -> list[Any]:
    if items is None:
        return []
    if not isinstance(items, (list, tuple, set)):
        items = [items]
    out = []
    for item in items:
        if z3_mod.is_expr(item):
            out.append(item)
        else:
            out.append(_sympy_to_z3(item, z3_mod, sym_cache))
    return out


def _format_z3_value(val: Any, z3_mod: Any) -> str:
    if z3_mod.is_rational_value(val):
        num = val.numerator_as_long()
        den = val.denominator_as_long()
        return str(num) if den == 1 else f"{num}/{den} ({num / den:.6g})"
    if z3_mod.is_algebraic_value(val):
        approx = val.approx(10)
        return f"{val} (~{_format_z3_value(approx, z3_mod)})"
    return str(val)


def _format_z3_model(model: Any, z3_mod: Any) -> dict[str, str]:
    witness: dict[str, str] = {}
    for decl in sorted(model.decls(), key=lambda d: d.name()):
        if decl.arity() == 0:
            witness[decl.name()] = _format_z3_value(model[decl], z3_mod)
    return witness


def prove_unsat(
    premises: Any,
    negated_conclusion: Any,
    *,
    name: str = "z3_obligation",
    timeout_ms: int = 5000,
    check_non_vacuous: bool = True,
) -> dict[str, Any]:
    """Prove a universal bound by checking satisfiability of `premises` and `unsat` of `premises & negated_conclusion`."""
    import z3

    sym_cache: dict[str, Any] = {}
    prem_list = _coerce_z3_bools(premises, z3, sym_cache)
    neg_list = _coerce_z3_bools(negated_conclusion, z3, sym_cache)
    if not neg_list:
        return {
            "ok": False,
            "layer": 2,
            "check": "prove_unsat",
            "name": name,
            "status": "empty_negation",
            "error": f"{name}: negated_conclusion must be non-empty (refusing tautological check)",
        }

    if check_non_vacuous and prem_list:
        s_prem = z3.Solver()
        s_prem.set("timeout", timeout_ms)
        s_prem.add(*prem_list)
        prem_res = s_prem.check()
        if prem_res == z3.unsat:
            return {
                "ok": False,
                "layer": 2,
                "check": "prove_unsat",
                "name": name,
                "status": "vacuous_premises",
                "error": f"{name}: premises alone are unsat (vacuous truth from contradictory assumptions)",
            }

    solver = z3.Solver()
    solver.set("timeout", timeout_ms)
    solver.add(*prem_list)
    solver.add(z3.And(*neg_list) if len(neg_list) > 1 else neg_list[0])
    verdict = solver.check()
    if verdict == z3.unsat:
        return {
            "ok": True,
            "layer": 2,
            "check": "prove_unsat",
            "name": name,
            "status": "unsat",
        }
    if verdict == z3.sat:
        witness = _format_z3_model(solver.model(), z3)
        return {
            "ok": False,
            "layer": 2,
            "check": "prove_unsat",
            "name": name,
            "status": "sat",
            "counterexample": witness,
            "error": f"{name}: counterexample found (sat): {witness}",
        }
    reason = solver.reason_unknown()
    return {
        "ok": False,
        "layer": 2,
        "check": "prove_unsat",
        "name": name,
        "status": "unknown",
        "error": f"{name}: Z3 returned unknown ({reason})",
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


def check_contraction_ball(
    gamma: float | str | None = None,
    *,
    eps: float | str | None = None,
    radius: float | str | None = None,
    gamma_max: float | str = "0.999",
    code_ref: str | Path | None = None,
    gamma_symbol: str | None = None,
    step_fn: Any = None,
    step_symbol: str | None = None,
    name: str = "contraction_ball",
) -> dict[str, Any]:
    """Prove contraction ball invariance `e_{t+1} <= gamma * e_t + eps => e_{t+1} <= B` (`0 <= gamma < 1`).

    Anti-theater pairing: when `step_fn` or `code_ref` defines a runnable step operator (`step_symbol`
    or a single `step*` function in `code_ref`), Hypothesis first tests `||step(x) - step(y)|| <= gamma * ||x - y||`
    on the live operator so an expansive damping formula like `z + gamma * (4 * z)` cannot pass!
    When no step operator is supplied, `scope` explicitly records conditional invariance given `Lip(f) <= gamma`.
    """
    import z3

    if code_ref is not None and gamma_symbol is not None:
        _, ast_consts = extract_python_ast_index(Path(code_ref))
        if gamma_symbol not in ast_consts:
            return {
                "ok": False,
                "layer": 2,
                "check": "contraction_ball",
                "name": name,
                "error": f"{name}: constant {gamma_symbol!r} not found in AST of {code_ref}",
            }
        gamma = ast_consts[gamma_symbol]

    discovered_step = step_fn
    if discovered_step is None and code_ref is not None and Path(code_ref).is_file():
        try:
            ref_mod = _load_python_file(Path(code_ref), "formal_cref")
            if step_symbol:
                if not hasattr(ref_mod, step_symbol):
                    return {
                        "ok": False,
                        "layer": 1,
                        "check": "contraction_ball",
                        "name": name,
                        "error": f"{name}: step_symbol {step_symbol!r} not found in {code_ref}",
                    }
                discovered_step = getattr(ref_mod, step_symbol)
            else:
                step_cands = [
                    obj
                    for k, obj in sorted(vars(ref_mod).items())
                    if callable(obj)
                    and not inspect.isclass(obj)
                    and getattr(obj, "__module__", None) == ref_mod.__name__
                    and (k == "step" or k.startswith("step_"))
                    and _callable_arity(obj)[0] in (1, 2)
                ]
                if len(step_cands) == 1:
                    discovered_step = step_cands[0]
        except Exception:
            discovered_step = None

    if discovered_step is not None and gamma is not None and 0.0 <= float(gamma) < 1.0:
        emp_res = check_empirical_contraction(
            discovered_step, float(gamma), name=f"{name}:empirical_step"
        )
        if not emp_res["ok"]:
            emp_res["check"] = "contraction_ball"
            emp_res["scope"] = "empirical_contraction_falsified"
            return emp_res

    g_var, eps_var, e_t, e_next, ball = z3.Reals("gamma eps e_t e_next B")
    premises = [e_t >= 0, e_t <= ball, e_next >= 0]

    if gamma is None:
        premises.extend([g_var >= 0, g_var <= z3.RealVal(str(gamma_max))])
    else:
        premises.append(g_var == z3.RealVal(str(gamma)))

    if eps is None:
        premises.extend([eps_var >= 0, eps_var <= 10])
    else:
        premises.append(eps_var == z3.RealVal(str(eps)))

    if radius is not None:
        premises.extend([ball == z3.RealVal(str(radius)), ball > 0])
    else:
        if gamma is not None and not (0.0 <= float(gamma) < 1.0):
            premises.append(ball == z3.If(eps_var > 1, eps_var, z3.RealVal("1")))
        else:
            premises.extend([ball > 0, ball * (1 - g_var) >= eps_var])

    premises.append(e_next <= g_var * e_t + eps_var)
    if gamma is not None and float(gamma) < 0:
        premises.remove(e_next >= 0)
        premises.remove(e_next <= g_var * e_t + eps_var)
        premises.append(e_next == g_var * e_t + eps_var)

    negated = z3.Or(
        g_var < 0,
        g_var >= 1,
        e_next > ball,
        z3.And(eps_var == 0, e_t > 0, g_var * e_t >= e_t),
    )
    res = prove_unsat(premises, negated, name=name)
    res["check"] = "contraction_ball"
    res["scope"] = (
        "empirically_tested_and_z3_ball_invariant"
        if discovered_step is not None
        else "conditional_ball_invariance_given_contraction_modulus"
    )
    if gamma is not None:
        res["verified_gamma"] = float(gamma)
    return res


check_ball_invariance_given_contraction = check_contraction_ball


def check_lipschitz_margin(
    step_lipschitz: float | str,
    *,
    damping: float | str = 1.0,
    max_lipschitz: float | str = 1.0,
    strict: bool = False,
    name: str = "lipschitz_margin",
) -> dict[str, Any]:
    """Prove damped operator `(1 - alpha) I + alpha G` with `Lip(G) <= L` has Lipschitz constant `<= max_lipschitz`."""
    import z3

    d, diff_g, diff_next, alpha, lip_g, lip_cap = z3.Reals("d diff_g diff_next alpha lip_g lip_cap")
    abs_1_minus_a = z3.If(1 - alpha >= 0, 1 - alpha, -(1 - alpha))
    abs_a = z3.If(alpha >= 0, alpha, -alpha)

    lip_val = float(step_lipschitz)
    premises = [
        d > 0,
        d <= 10,
        alpha == z3.RealVal(str(damping)),
        lip_g == z3.RealVal(str(step_lipschitz)),
        lip_cap == z3.RealVal(str(max_lipschitz)),
        diff_g >= 0,
        diff_g <= lip_g * d,
        diff_next >= 0,
        diff_next <= abs_1_minus_a * d + abs_a * diff_g,
    ]
    negated = (diff_next >= lip_cap * d) if strict else (diff_next > lip_cap * d)
    if lip_val < 0:
        premises = [d == 1, lip_g == z3.RealVal(str(step_lipschitz))]
        negated = lip_g < 0
    res = prove_unsat(premises, z3.Or(lip_g < 0, negated), name=name)
    res["check"] = "lipschitz_margin"
    return res


def check_sympy_identity(
    lhs: Any,
    rhs: Any = 0,
    *,
    assumptions: Sequence[Any] = (),
    name: str = "sympy_identity",
) -> dict[str, Any]:
    """Verify symbolic algebraic identity `lhs == rhs` via SymPy simplification + Z3 counterexample fallback."""
    import sympy as sp

    diff = sp.simplify(sp.sympify(lhs) - sp.sympify(rhs))
    if diff == 0:
        return {"ok": True, "layer": 2, "check": "sympy_identity", "name": name, "status": "symbolic_zero"}
    res = prove_unsat(list(assumptions), sp.Ne(sp.sympify(lhs), sp.sympify(rhs)), name=name)
    res["check"] = "sympy_identity"
    return res


# ---------------------------------------------------------------------------
# Layer 3: Lean 4 Machine-Checked Proofs + Python AST `code_ref` Binding
# ---------------------------------------------------------------------------

_LEAN_TOKEN_RE = re.compile(r'"(?:\\.|[^"\\])*"|--[^\n]*|/-')
_LEAN_COMMENT_RE = re.compile(r"/-|-/")
_LEAN_DECL_RE = re.compile(r"\b(?:theorem|lemma|def|example)\s+([A-Za-z_][\w'.]*)")
_LEAN_THM_RE = re.compile(r"\b(?:theorem|lemma)\s+([A-Za-z_][\w'.]*)")
_LEAN_AXIOM_RE = re.compile(r"\baxiom\s+([A-Za-z_][\w'.]*)")
_LEAN_BYPASS_RE = re.compile(
    r"\b(sorry|sorryAx|admit|native_decide)\b"
    r"|@\[\s*(implemented_by|extern)\b[^\]]*\]"
    r"|\b(unsafe)\s+(?:def|theorem|lemma|abbrev)\b"
)
_LEAN_AXIOMS_LINE_RE = re.compile(r"'([^']+)' depends on axioms: \[([^\]]*)\]")
_LEAN_TRIVIAL_TRUE_RE = re.compile(
    r"\b(?:theorem|lemma)\s+([A-Za-z_][\w'.]*)(?:(?!:=).)*:\s*True\s*:=", re.S
)
_LEAN_CODE_SYM_RE = re.compile(r"@code_symbol:\s*([A-Za-z_][\w.]*)")
_LEAN_CODE_CONST_RE = re.compile(r"@code_const:\s*([A-Za-z_][\w.]*)\s*=\s*([-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)")


def strip_lean_comments_and_strings(raw: str) -> tuple[str, int]:
    """Replace Lean comments/strings with spaces while preserving exact newlines; return `(cleaned, unclosed_depth)`."""
    depth = 0
    cursor = 0
    parts: list[str] = []
    while match := (_LEAN_COMMENT_RE if depth else _LEAN_TOKEN_RE).search(raw, cursor):
        segment = raw[cursor : match.start()]
        parts.append(re.sub(r"[^\n]", " ", segment) if depth else segment)
        tok = match.group(0)
        if tok == "/-":
            depth += 1
            parts.append("  ")
        elif tok == "-/" and depth:
            depth -= 1
            parts.append("  ")
        else:
            parts.append(re.sub(r"[^\n]", " ", tok))
        cursor = match.end()
    tail = raw[cursor:]
    parts.append(re.sub(r"[^\n]", " ", tail) if depth else tail)
    return "".join(parts), depth


def _qualified_lean_theorems(cleaned: str) -> list[str]:
    """Extract theorem/lemma names qualified by enclosing `namespace` blocks."""
    ns_stack: list[tuple[str, bool]] = []  # (name, is_namespace)
    theorems: list[str] = []
    token_re = re.compile(
        r"\b(namespace|section|end)\s+([A-Za-z_][\w'.]*)"
        r"|\b(section|end)\b"
        r"|\b(?:theorem|lemma)\s+([A-Za-z_][\w'.]*)"
    )
    for m in token_re.finditer(cleaned):
        if m.group(1):
            kw, ident = m.group(1), m.group(2)
            if kw == "namespace":
                for part in ident.split("."):
                    ns_stack.append((part, True))
            elif kw == "section":
                ns_stack.append((ident, False))
            elif kw == "end":
                parts = ident.split(".")
                for _ in parts:
                    if ns_stack:
                        ns_stack.pop()
        elif m.group(3):
            kw = m.group(3)
            if kw == "section":
                ns_stack.append(("", False))
            elif kw == "end" and ns_stack:
                ns_stack.pop()
        elif m.group(4):
            thm = m.group(4)
            prefix = ".".join(n for n, is_ns in ns_stack if is_ns and n)
            theorems.append(f"{prefix}.{thm}" if prefix else thm)
    return theorems


def _ast_numeric_value(node: ast.AST | None) -> float | None:
    if node is None:
        return None
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return float(node.value)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        inner = _ast_numeric_value(node.operand)
        if inner is not None:
            return -inner if isinstance(node.op, ast.USub) else inner
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div)):
        left = _ast_numeric_value(node.left)
        right = _ast_numeric_value(node.right)
        if left is not None and right is not None:
            if isinstance(node.op, ast.Add):
                return left + right
            if isinstance(node.op, ast.Sub):
                return left - right
            if isinstance(node.op, ast.Mult):
                return left * right
            if right != 0.0:
                return left / right
    return None


def extract_python_ast_index(code_path: Path) -> tuple[set[str], dict[str, float]]:
    """Extract defined symbol names and numeric constants/default arguments from Python file(s) via `ast`."""
    files: list[Path] = []
    if code_path.is_file():
        files.append(code_path)
    elif code_path.is_dir():
        for root, dirs, names in os.walk(code_path):
            dirs[:] = [d for d in dirs if d not in {"__pycache__", ".git", ".hypothesis", ".pytest_cache"}]
            for fn in sorted(names):
                if fn.endswith(".py"):
                    files.append(Path(root) / fn)

    symbols: set[str] = set()
    constants: dict[str, float] = {}

    def _record_assign(target: ast.AST, value: ast.AST | None, prefix: str = "") -> None:
        num = _ast_numeric_value(value)
        if isinstance(target, ast.Name):
            symbols.add(target.id)
            if prefix:
                symbols.add(f"{prefix}.{target.id}")
            if num is not None:
                constants.setdefault(target.id, num)
                if prefix:
                    constants[f"{prefix}.{target.id}"] = num
        elif isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id == "self":
            symbols.add(target.attr)
            if prefix:
                symbols.add(f"{prefix}.{target.attr}")
            if num is not None:
                constants.setdefault(target.attr, num)
                if prefix:
                    constants[f"{prefix}.{target.attr}"] = num

    def _visit_fn(fn_node: ast.FunctionDef | ast.AsyncFunctionDef, prefix: str = "") -> None:
        qual = f"{prefix}.{fn_node.name}" if prefix else fn_node.name
        symbols.add(fn_node.name)
        symbols.add(qual)
        pos_args = list(fn_node.args.posonlyargs) + list(fn_node.args.args)
        n_def = len(fn_node.args.defaults)
        for arg, d_node in zip(pos_args[-n_def:] if n_def else [], fn_node.args.defaults):
            num = _ast_numeric_value(d_node)
            if num is not None:
                constants.setdefault(arg.arg, num)
                constants[f"{qual}.{arg.arg}"] = num
                constants[f"{fn_node.name}.{arg.arg}"] = num
        for arg, d_node in zip(fn_node.args.kwonlyargs, fn_node.args.kw_defaults):
            num = _ast_numeric_value(d_node)
            if num is not None:
                constants.setdefault(arg.arg, num)
                constants[f"{qual}.{arg.arg}"] = num
                constants[f"{fn_node.name}.{arg.arg}"] = num
        for stmt in ast.walk(fn_node):
            if isinstance(stmt, ast.Assign):
                for tgt in stmt.targets:
                    _record_assign(tgt, stmt.value, prefix)
            elif isinstance(stmt, ast.AnnAssign):
                _record_assign(stmt.target, stmt.value, prefix)

    for py_file in files:
        tree = ast.parse(py_file.read_text(encoding="utf-8-sig"), filename=str(py_file))
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                _visit_fn(node)
            elif isinstance(node, ast.ClassDef):
                symbols.add(node.name)
                for item in node.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        _visit_fn(item, prefix=node.name)
                    elif isinstance(item, ast.Assign):
                        for tgt in item.targets:
                            _record_assign(tgt, item.value, prefix=node.name)
                    elif isinstance(item, ast.AnnAssign):
                        _record_assign(item.target, item.value, prefix=node.name)
            elif isinstance(node, ast.Assign):
                for tgt in node.targets:
                    _record_assign(tgt, node.value)
            elif isinstance(node, ast.AnnAssign):
                _record_assign(node.target, node.value)

    return symbols, constants


def check_code_ref_ast(
    code_ref: str | Path,
    *,
    code_symbols: Sequence[str] = (),
    code_constants: dict[str, float] | None = None,
    name: str = "code_ref_ast",
) -> dict[str, Any]:
    """Verify via Python `ast` that `code_symbols` and `code_constants` match real definitions in `code_ref`."""
    path = Path(code_ref)
    if not path.exists():
        return {
            "ok": False,
            "layer": 3,
            "check": "code_ref_ast",
            "name": name,
            "error": f"{name}: code_ref path does not exist: {path}",
        }
    try:
        symbols, constants = extract_python_ast_index(path)
    except SyntaxError as exc:
        return {
            "ok": False,
            "layer": 3,
            "check": "code_ref_ast",
            "name": name,
            "error": f"{name}: syntax error in {path}: {exc}",
        }

    missing_syms = [s for s in code_symbols if s and s not in symbols]
    const_mismatches: list[str] = []
    for k, expected in (code_constants or {}).items():
        if k not in constants:
            const_mismatches.append(f"constant {k!r} not found in AST of {path.name}")
        elif abs(constants[k] - float(expected)) > 1e-9:
            const_mismatches.append(
                f"constant {k!r}={constants[k]!r} in {path.name} != proof value {float(expected)!r}"
            )

    problems = []
    if missing_syms:
        problems.append(f"missing AST symbol(s): {', '.join(missing_syms)}")
    problems.extend(const_mismatches)
    if problems:
        return {
            "ok": False,
            "layer": 3,
            "check": "code_ref_ast",
            "name": name,
            "counterexample": {"missing_symbols": missing_syms, "constant_mismatches": const_mismatches},
            "error": f"{name}: {'; '.join(problems)}",
        }
    return {
        "ok": True,
        "layer": 3,
        "check": "code_ref_ast",
        "name": name,
        "verified_symbols": list(code_symbols),
        "verified_constants": dict(code_constants or {}),
    }


def _find_lake_root(lean_file: Path) -> Path | None:
    cur = lean_file.resolve().parent
    for _ in range(5):
        if (cur / "lakefile.lean").is_file() or (cur / "lakefile.toml").is_file():
            return cur
        if cur.parent == cur:
            break
        cur = cur.parent
    return None


def check_lean(
    lean_target: str | Path,
    *,
    mode: str = "solve",
    code_ref: str | Path | None = None,
    code_symbols: Sequence[str] = (),
    code_constants: dict[str, float] | None = None,
    expected_types: dict[str, str] | None = None,
    run_compiler: bool = True,
    require_lean_bin: bool = False,
    reject_trivial_true: bool | None = None,
    timeout: int = 90,
) -> dict[str, Any]:
    """Verify Lean 4 proof files (`solve`: `sorry`/`axiom` tracked; `paper`: zero bypasses + `#print axioms` + AST `code_ref`)."""
    if mode not in {"solve", "paper"}:
        raise ValueError(f"mode must be 'solve' or 'paper', got {mode!r}")
    target = Path(lean_target)
    if not target.exists():
        return {
            "ok": False,
            "layer": 3,
            "check": "lean4",
            "mode": mode,
            "errors": [f"Lean target does not exist: {target}"],
            "warnings": [],
            "sorries": [],
            "infos": [],
        }

    lean_files: list[Path] = []
    if target.is_file():
        lean_files.append(target)
    else:
        for root, dirs, names in os.walk(target):
            dirs[:] = [d for d in dirs if d not in {".lake", ".git", "build"}]
            for fn in sorted(names):
                if fn.endswith(".lean"):
                    lean_files.append(Path(root) / fn)

    if not lean_files:
        return {
            "ok": False,
            "layer": 3,
            "check": "lean4",
            "mode": mode,
            "errors": [f"No .lean files found under {target}"],
            "warnings": [],
            "sorries": [],
            "infos": [],
        }

    errors: list[str] = []
    warnings: list[str] = []
    sorries: list[str] = []
    infos: list[str] = []
    discovered_syms = list(code_symbols)
    discovered_consts = dict(code_constants or {})
    total_decls = 0
    file_theorems: dict[Path, tuple[str, list[str]]] = {}

    for lf in lean_files:
        raw = lf.read_text(encoding="utf-8-sig")
        for sym in _LEAN_CODE_SYM_RE.findall(raw):
            if sym not in discovered_syms:
                discovered_syms.append(sym)
        for cname, cval in _LEAN_CODE_CONST_RE.findall(raw):
            discovered_consts.setdefault(cname, float(cval))

        cleaned, unclosed = strip_lean_comments_and_strings(raw)
        if unclosed:
            errors.append(f"{lf.name}: unclosed block comment '/-'")
            continue
        decls = _LEAN_DECL_RE.findall(cleaned)
        total_decls += len(decls)
        file_theorems[lf] = (raw, _qualified_lean_theorems(cleaned))
        if not decls:
            msg = f"{lf.name}: contains zero theorem/lemma/def/example declarations"
            (errors if mode == "paper" else warnings).append(msg)

        for m in _LEAN_BYPASS_RE.finditer(cleaned):
            ln = cleaned.count("\n", 0, m.start()) + 1
            tok = m.group(1) or m.group(2) or m.group(3) or m.group(0)
            entry = f"{lf.name}:{ln}: proof contains bypass '{tok}'"
            sorries.append(entry)
            if mode == "paper":
                errors.append(entry)
            else:
                warnings.append(f"[solve-deferred] {entry}")

        for m in _LEAN_AXIOM_RE.finditer(cleaned):
            ln = cleaned.count("\n", 0, m.start()) + 1
            entry = f"{lf.name}:{ln}: user axiom declaration '{m.group(1)}'"
            sorries.append(entry)
            if mode == "paper":
                errors.append(entry)
            else:
                warnings.append(f"[solve-deferred] {entry}")

        strict_true = (mode == "paper") if reject_trivial_true is None else bool(reject_trivial_true)
        for m in _LEAN_TRIVIAL_TRUE_RE.finditer(cleaned):
            ln = cleaned.count("\n", 0, m.start()) + 1
            tmsg = f"{lf.name}:{ln}: theorem '{m.group(1)}' proves trivial placeholder ': True'"
            if strict_true:
                errors.append(tmsg)
            else:
                warnings.append(f"[solve-placeholder] {tmsg}")

    lean_bin = shutil.which("lean")
    lake_bin = shutil.which("lake")
    verification_status = "machine_checked"
    exp_types = dict(expected_types or {})
    if run_compiler and lean_bin:
        win_kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
        for lf in lean_files:
            if lf not in file_theorems:
                continue
            raw_src, q_thms = file_theorems[lf]
            lake_root = _find_lake_root(lf) if lake_bin else None
            flags = ["-DwarningAsError=true"] if mode == "paper" else []
            use_stdin = (mode == "paper" and bool(q_thms)) or bool(exp_types)
            if use_stdin:
                extra_cmds = [f"#print axioms {t}" for t in q_thms]
                for t_key in exp_types:
                    if t_key in q_thms or any(qt.endswith(f".{t_key}") for qt in q_thms):
                        extra_cmds.append(f"#check @{t_key}")
                stdin_payload = raw_src + "\n" + "\n".join(extra_cmds) + "\n"
                target_args = ["--stdin"]
            else:
                stdin_payload = None
                target_args = [str(lf.resolve())]
            if lake_root is not None and lake_bin is not None:
                cmd = [lake_bin, "env", "lean", *flags, *target_args]
                cwd = str(lake_root)
            else:
                cmd = [lean_bin, *flags, *target_args]
                cwd = str(lf.resolve().parent)
            try:
                proc = subprocess.run(
                    cmd,
                    cwd=cwd,
                    input=stdin_payload,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=timeout,
                    check=False,
                    **win_kw,
                )
            except subprocess.TimeoutExpired:
                errors.append(f"{lf.name}: Lean compiler timed out after {timeout}s")
                continue
            combined_out = (proc.stdout or "") + "\n" + (proc.stderr or "")
            if proc.returncode != 0:
                first_lines = " | ".join(ln.strip() for ln in combined_out.splitlines()[:4] if ln.strip())
                errors.append(f"{lf.name}: Lean check failed (rc={proc.returncode}): {first_lines}")
            if use_stdin:
                for thm_name, ax_csv in _LEAN_AXIOMS_LINE_RE.findall(combined_out):
                    used = [a.strip() for a in ax_csv.split(",") if a.strip()]
                    non_std = [a for a in used if a not in STANDARD_LEAN_AXIOMS]
                    if non_std:
                        errors.append(
                            f"{lf.name}: theorem '{thm_name}' depends on non-standard axiom(s): {', '.join(non_std)}"
                        )
                norm_out = " ".join(combined_out.split())
                for t_key, exp_sig in exp_types.items():
                    if t_key in q_thms or any(qt.endswith(f".{t_key}") for qt in q_thms):
                        norm_exp = " ".join(exp_sig.split())
                        if norm_exp not in norm_out:
                            errors.append(
                                f"{lf.name}: `#check @{t_key}` type mismatch: expected {norm_exp!r} in {norm_out!r}"
                            )
        infos.append(f"lean_compiler: verified {len(lean_files)} file(s) via {Path(lean_bin).name}")
    else:
        verification_status = "unverified_no_lean_binary" if not lean_bin else "structural_only"
        if mode == "paper" and not lean_bin:
            msg = "unverified: lean binary not on PATH; ran comment-safe bypass/axiom scan without kernel typecheck"
            if require_lean_bin:
                errors.append(msg)
            else:
                warnings.append(msg)
        infos.append(f"lean_compiler: {verification_status}")

    if code_ref is not None:
        ast_res = check_code_ref_ast(
            code_ref, code_symbols=discovered_syms, code_constants=discovered_consts
        )
        if not ast_res["ok"]:
            errors.append(ast_res["error"])
        else:
            infos.append(
                f"code_ref_ast: verified {len(discovered_syms)} symbol(s) and {len(discovered_consts)} constant(s)"
            )
    elif mode == "paper" and (discovered_syms or discovered_consts):
        errors.append("paper mode specifies code_symbols/code_constants but --code-ref was not provided")

    return {
        "ok": len(errors) == 0,
        "layer": 3,
        "check": "lean4",
        "mode": mode,
        "verification_status": verification_status,
        "declarations": total_decls,
        "errors": errors,
        "warnings": warnings,
        "sorries": sorries,
        "infos": infos,
    }


# ---------------------------------------------------------------------------
# Dynamic Module Discovery for `--py-module` and `--z3-check`
# ---------------------------------------------------------------------------


def _load_python_file(path: Path, prefix: str):
    if not path.is_file():
        raise FileNotFoundError(f"Module file not found: {path}")
    mod_name = f"_{prefix}_{path.stem}_{abs(hash(str(path.resolve()))) % 100000}"
    spec = importlib.util.spec_from_file_location(mod_name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load Python module from {path}")
    mod = importlib.util.module_from_spec(spec)
    parent = str(path.resolve().parent)
    added = False
    if parent not in sys.path:
        sys.path.insert(0, parent)
        added = True
    try:
        spec.loader.exec_module(mod)
    finally:
        if added and parent in sys.path:
            sys.path.remove(parent)
    return mod


def _instantiate_if_class(obj: Any) -> Any:
    return obj() if inspect.isclass(obj) else obj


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
    device: str = "rtx5090_measured",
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
            hr_res = check_proofline_headroom(
                mdl_inst,
                shp_spec,
                name=label,
                **kw,
            )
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


def run_z3_file_checks(z3_path: str | Path) -> list[dict[str, Any]]:
    """Load `z3_path` and execute declarative or callable Z3/SymPy negation obligations."""
    import z3

    path = Path(z3_path)
    mod = _load_python_file(path, "formal_z3")
    results: list[dict[str, Any]] = []

    for idx, spec in enumerate(getattr(mod, "Z3_CHECKS", None) or (), start=1):
        if not isinstance(spec, dict):
            continue
        kind = spec.get("kind", "prove_unsat")
        label = spec.get("name") or f"{path.name}#{idx}:{kind}"
        kw = {k: v for k, v in spec.items() if k not in {"kind", "name"}}
        if kind == "contraction_ball":
            results.append(check_contraction_ball(name=label, **kw))
        elif kind == "lipschitz_margin":
            results.append(check_lipschitz_margin(name=label, **kw))
        elif kind == "sympy_identity":
            results.append(check_sympy_identity(name=label, **kw))
        elif kind == "prove_unsat":
            results.append(prove_unsat(kw.pop("premises", ()), kw.pop("negated_conclusion"), name=label, **kw))
        else:
            results.append({"ok": False, "layer": 2, "check": str(kind), "name": label,
                            "error": f"Unknown Z3_CHECKS kind: {kind!r}"})

    if hasattr(mod, "CONTRACTION_SPEC"):
        cspec = dict(getattr(mod, "CONTRACTION_SPEC"))
        results.append(check_contraction_ball(name=f"{path.name}:CONTRACTION_SPEC", **cspec))
    if hasattr(mod, "LIPSCHITZ_SPEC"):
        lspec = dict(getattr(mod, "LIPSCHITZ_SPEC"))
        results.append(check_lipschitz_margin(name=f"{path.name}:LIPSCHITZ_SPEC", **lspec))

    for attr_name, obj in sorted(vars(mod).items()):
        if not callable(obj) or inspect.isclass(obj):
            continue
        if getattr(obj, "__module__", None) != mod.__name__:
            continue
        if not attr_name.startswith(("z3_", "prove_", "check_", "test_")):
            continue
        req, _ = _callable_arity(obj)
        if req != 0:
            continue
        label = f"{path.name}:{attr_name}"
        try:
            ret = obj()
            if isinstance(ret, dict) and "ok" in ret:
                results.append(ret)
            elif isinstance(ret, z3.Solver):
                verdict = ret.check()
                if verdict == z3.unsat:
                    results.append({"ok": True, "layer": 2, "check": "solver_unsat", "name": label, "status": "unsat"})
                elif verdict == z3.sat:
                    witness = _format_z3_model(ret.model(), z3)
                    results.append({
                        "ok": False,
                        "layer": 2,
                        "check": "solver_unsat",
                        "name": label,
                        "status": "sat",
                        "counterexample": witness,
                        "error": f"{label}: counterexample found (sat): {witness}",
                    })
                else:
                    results.append({
                        "ok": False,
                        "layer": 2,
                        "check": "solver_unsat",
                        "name": label,
                        "status": "unknown",
                        "error": f"{label}: Z3 returned unknown ({ret.reason_unknown()})",
                    })
            elif isinstance(ret, tuple) and len(ret) == 2:
                results.append(prove_unsat(ret[0], ret[1], name=label))
            else:
                results.append({"ok": True, "layer": 2, "check": "callable_z3", "name": label})
        except Exception as exc:
            results.append({
                "ok": False,
                "layer": 2,
                "check": "callable_z3",
                "name": label,
                "counterexample": {"exception": str(exc)},
                "error": f"{label}: {exc}",
            })

    if not results:
        results.append({
            "ok": False,
            "layer": 2,
            "check": "discovery",
            "name": path.name,
            "error": (
                f"No Z3 obligations discovered in {path.name} "
                "(define Z3_CHECKS, CONTRACTION_SPEC, LIPSCHITZ_SPEC, or z3_*/prove_*/check_*/test_* callables)"
            ),
        })
    return results


def _parse_kv_spec(raw: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        if "=" not in part:
            raise ValueError(f"Expected key=value in {raw!r}, got {part!r}")
        k, v = part.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def main(argv: Sequence[str] | None = None) -> int:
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
    parser.add_argument("--device", default="rtx5090_measured", help="Proofline GPU preset name")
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
        {k: int(v) for k, v in _parse_kv_spec(args.triton_block).items()} if args.triton_block.strip() else None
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
        for k, v in _parse_kv_spec(group).items():
            code_consts[k] = float(v)

    checks: list[dict[str, Any]] = []
    errors: list[str] = []
    warnings: list[str] = []
    sorries: list[str] = []

    for lint_target in args.fp_lint:
        w = lint_fp_hazards_ast(lint_target)
        warnings.extend(w)
        checks.append({"ok": True, "layer": 1, "check": "fp_hazard_lint", "name": str(lint_target), "warnings": len(w)})

    for mod_file in args.py_module:
        try:
            mod_res, mod_warns = run_py_module_checks(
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
        tl_res = check_triton_kernels(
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
        vp_res = check_verify_ptx(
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
            z3_res = run_z3_file_checks(z3_file)
        except Exception as exc:
            z3_res = [{"ok": False, "layer": 2, "check": "load_error", "name": str(z3_file), "error": str(exc)}]
        checks.extend(z3_res)

    for raw_c in args.z3_contraction:
        kv = _parse_kv_spec(raw_c)
        checks.append(
            check_contraction_ball(
                gamma=kv.get("gamma"),
                eps=kv.get("eps"),
                radius=kv.get("radius"),
                gamma_max=kv.get("gamma_max", "0.999"),
                code_ref=kv.get("code_ref") or args.code_ref,
                gamma_symbol=kv.get("gamma_symbol"),
                name=f"contraction({raw_c})",
            )
        )

    for raw_l in args.z3_lipschitz:
        kv = _parse_kv_spec(raw_l)
        checks.append(
            check_lipschitz_margin(
                step_lipschitz=kv["step_lipschitz"],
                damping=kv.get("damping", "1.0"),
                max_lipschitz=kv.get("max_lipschitz", "1.0"),
                strict=kv.get("strict", "").lower() in {"1", "true", "yes"},
                name=f"lipschitz({raw_l})",
            )
        )

    for lean_target in args.lean:
        lean_res = check_lean(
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
        checks.append(check_code_ref_ast(args.code_ref, code_symbols=code_syms, code_constants=code_consts))
    if args.code_ref:
        warnings.extend(lint_fp_hazards_ast(args.code_ref))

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
