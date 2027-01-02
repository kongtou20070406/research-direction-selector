"""Dual positive & negative regression suite for v9.8.8 Wave-Gated Writing Checkpoints & Stage-0/Wave-1 Gates."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
for _p in (ROOT / "scripts", ROOT / "skills" / "paper-write" / "scripts", ROOT / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from rds.doc import audit_narrative as pnc  # noqa: E402
import rds_cli  # noqa: E402
import skill_router  # noqa: E402
import test_doc_hygiene as tdh  # noqa: E402
from test_plain_check_calibration import PRE_AI_ABSTRACTS  # noqa: E402


def test_abstract_math_soup_shopping_list_and_theorem_overload_gates() -> None:
    # 1. Abstract math soup + Intro Beat-4 shopping list + conference main-body theorem overload
    bad_abs = (
        "We iterate $h^{(t+1)} = (1-\\alpha)h^{(t)} + \\alpha F(h^{(t)}, x)$ under $\\max_i q_i < 1$ and "
        "$R = K/(1-q)$, showing $\\Phi_{q,K}(\\xi) = \\ln R - \\xi D_{\\mathrm{KL}}(1/\\xi \\| 1-q) \\le 0$ "
        "and $\\theta_{\\mathrm{DS}}^* \\ge y/(1-q^T)$ across recurrent depth."
    )
    bad_intro_beat4 = (
        "We unify eight sequence mixers under three operator coordinates: "
        "on the forward axis, we prove global contraction criteria, non-smooth wavefront coalescence, "
        "circuit complexity transitions, and fixed-margin fat-shattering bounds; "
        "on the backward axis, we establish cone-preserving estimator lower bounds, local-versus-global "
        "conditioning decoupling, and arbitrary-order critical curvature sign flips; "
        "on the identification axis, we show trajectory unidentifiability, Jacobian penalty blindness, "
        "deep-supervision overshoot, and fiber-invariant spectral recovery."
    )
    filler_para = (
        "Before stating the bound, consider a two-state linear recursion driven by a fixed input so the reader "
        "can see why spectral contraction governs memory decay across long horizons without extra notation. "
        "\\begin{equation} z_{k+1} = \\alpha z_k + u. \\end{equation}\n"
    )
    thm_blocks = "\n".join(
        f"{filler_para}\\begin{{theorem}}\nIf $|\\alpha| < 1$, iterate $z_k$ converges to $u/(1-\\alpha)$ for case {i}.\n\\end{{theorem}}\n"
        "The proof subtracts the fixed point and applies induction on step index $k$.\n"
        for i in range(10)
    )
    bad_tex = (
        "\\documentclass{article}\\begin{document}\n"
        f"\\begin{{abstract}}\n{bad_abs}\n\\end{{abstract}}\n"
        f"\\section{{Introduction}}\nIterating a shared block raises fundamental stability questions. {bad_intro_beat4}\n"
        f"\\section{{Main Results}}\n{thm_blocks}\n"
        "\\end{document}\n"
    )
    res_bad = pnc.check_narrative_texts([("main.tex", bad_tex)])
    w_codes = {w.split(" ", 1)[0] for w in res_bad["warnings"]}
    assert "NARR-ABS-MATH-SOUP" in w_codes, res_bad["warnings"]

    # Negative: 0% FP across all 12 pre-AI abstracts (via relocated `audit_narrative.scan_abstract_math_soup`)
    for name, txt in PRE_AI_ABSTRACTS.items():
        assert pnc.scan_abstract_math_soup(txt) == "", name

    clean_thms = "\n".join(
        f"{filler_para * 3}\\begin{{theorem}}\nIf $|\\alpha| < 1$, iterate $z_k$ contracts geometrically in setting {i}.\n\\end{{theorem}}\n"
        "Subtracting the equilibrium yields the contraction ratio directly, matching numerical sweeps.\n"
        for i in range(4)
    )
    clean_tex = (
        "\\documentclass{article}\\begin{document}\n"
        "\\begin{abstract}\nIterating a shared sequence layer trades compute for depth, yet long rollouts often "
        "destabilize training. Prior equilibrium analyses assume global contraction across all coordinates, which "
        "erases long-range memory. We show that triangular input-driven systems remain globally stable while "
        "preserving finite-margin memory whenever diagonal contraction exceeds cross-position gain, matching "
        "empirical phase boundaries across three mixer families.\n\\end{abstract}\n"
        "\\section{Introduction}\nShared-weight sequence models decouple parameter count from computation depth. "
        "We characterize their stability, generalization, and identifiability through three headline theorems, "
        "deferring boundary extensions to the appendix.\n"
        f"\\section{{Theory}}\n{clean_thms}\n"
        "\\end{document}\n"
    )
    res_clean = pnc.check_narrative_texts([("clean.tex", clean_tex)])
    clean_codes = {w.split(" ", 1)[0] for w in res_clean["warnings"]}
    for must_absent in ("NARR-ABS-MATH-SOUP", "INTRO-SHOPPING-LIST", "THEOREM-MAIN-OVERLOAD"):
        assert must_absent not in clean_codes, res_clean["warnings"]


def test_colloquial_start_writing_triggers_and_charter_caps() -> None:
    for prompt in ("可以开写吧", "开始写吧", "动手写论文"):
        matched = [m["skill"] for m in skill_router.match_skills(prompt, cwd=ROOT)]
        assert "paper-write" in matched, (prompt, matched)

    assert tdh.check_skill_lean_byte_caps(ROOT) == []
    assert tdh.check_skill_context_budgets(ROOT) == []
    assert tdh.check_skill_total_loc_budget(ROOT) == []

    for rel, cap in (
        ("rds/kernel/cli_ops.py", 830),
        ("rds/doc/audit_narrative.py", 1_000),
        ("rds/doc/review_modes.py", 1_000),
    ):
        lines = (ROOT / rel).read_text(encoding="utf-8-sig").splitlines()
        assert len(lines) <= cap, (rel, len(lines), cap)
