"""Layer 2: Z3/SymPy symbolic counterexample search, contraction ball, and Lipschitz checks."""

from __future__ import annotations

import inspect
from pathlib import Path
import sys
from typing import Any, Sequence

sys.dont_write_bytecode = True

from ._common import _callable_arity, _load_python_file
from .lean_checks import extract_python_ast_index
from .torch_checks import check_empirical_contraction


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

    When `step_fn` or `code_ref` defines a runnable step operator, Hypothesis first falsifies
    `||step(x) - step(y)|| <= gamma * ||x - y||` on live code. Any import/load failure when
    inspecting `code_ref` is reported explicitly (never silently swallowed).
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
    step_skip_reason: str | None = None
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
        except ImportError as exc:
            step_skip_reason = f"{type(exc).__name__}: {exc}"
            if step_symbol:
                return {
                    "ok": False,
                    "layer": 1,
                    "check": "contraction_ball",
                    "name": name,
                    "empirical_step_skipped": True,
                    "empirical_step_skip_reason": step_skip_reason,
                    "error": f"{name}: could not import {code_ref} for step_symbol {step_symbol!r} ({step_skip_reason})",
                }
            discovered_step = None
        except Exception as exc:
            step_skip_reason = f"{type(exc).__name__}: {exc}"
            if step_symbol:
                return {
                    "ok": False,
                    "layer": 1,
                    "check": "contraction_ball",
                    "name": name,
                    "empirical_step_skipped": True,
                    "empirical_step_skip_reason": step_skip_reason,
                    "error": f"{name}: failed loading {code_ref} for step_symbol {step_symbol!r} ({step_skip_reason})",
                }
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
    if step_skip_reason is not None:
        res["empirical_step_skipped"] = True
        res["empirical_step_skip_reason"] = step_skip_reason
        res["warnings"] = [
            f"{name}: empirical step check skipped while importing {Path(code_ref).name} ({step_skip_reason})"
        ]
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
