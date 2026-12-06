"""Modular 4-layer formal verification library backing `formal_check.py` and `program.py`."""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

from ._common import _HYPOTHESIS_TMP, torch_guard
from .lean_checks import check_code_ref_ast, check_lean, extract_python_ast_index
from .lean_scan import (
    STANDARD_LEAN_AXIOMS,
    qualified_lean_theorems,
    scan_lean_source,
    strip_lean_comments_and_strings,
)
from .module_runner import run_py_module_checks
from .proofline_checks import (
    check_proofline_blueprint,
    check_proofline_headroom,
    check_triton_kernels,
    check_verify_ptx,
    discover_triton_kernels_ast,
    resolve_default_hardware,
)
from .torch_checks import (
    check_causal_blindness,
    check_empirical_contraction,
    check_forward_backward_parity,
    check_fp_near_zero_stability,
    check_zero_residual_fixpoint,
    lint_fp_hazards_ast,
)
from .z3_checks import (
    check_ball_invariance_given_contraction,
    check_contraction_ball,
    check_lipschitz_margin,
    check_sympy_identity,
    prove_unsat,
    run_z3_file_checks,
)

__all__ = [
    "STANDARD_LEAN_AXIOMS",
    "torch_guard",
    "strip_lean_comments_and_strings",
    "qualified_lean_theorems",
    "scan_lean_source",
    "extract_python_ast_index",
    "check_code_ref_ast",
    "check_lean",
    "check_causal_blindness",
    "check_zero_residual_fixpoint",
    "check_fp_near_zero_stability",
    "lint_fp_hazards_ast",
    "check_forward_backward_parity",
    "check_empirical_contraction",
    "prove_unsat",
    "check_contraction_ball",
    "check_ball_invariance_given_contraction",
    "check_lipschitz_margin",
    "check_sympy_identity",
    "run_z3_file_checks",
    "resolve_default_hardware",
    "check_proofline_headroom",
    "check_proofline_blueprint",
    "discover_triton_kernels_ast",
    "check_triton_kernels",
    "check_verify_ptx",
    "run_py_module_checks",
]
