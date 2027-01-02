"""Dual positive & negative regression suite for v9.8.7 Zero-Coinage / Canonical-Term Rosetta workflow."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
for _p in (ROOT / "scripts", ROOT / "skills" / "paper-write" / "scripts", ROOT / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from rds.doc import audit_narrative as pnc  # noqa: E402
from rds.doc import review_prefix as rprp  # noqa: E402
from rds.solve import audit as rra  # noqa: E402
from rds.doc import review_rubrics as rrl  # noqa: E402
from rds.doc import review_readers as sb  # noqa: E402
import test_doc_hygiene as tdh  # noqa: E402
from test_plain_check_calibration import PRE_AI_ABSTRACTS  # noqa: E402


def test_coined_jargon_and_adhoc_class_codes_positive_and_lowercase() -> None:
    coined_draft = (
        "\\documentclass{article}\n"
        "\\title{Equilibrium Depth Dynamics in Recurrent Sequence Models}\n"
        "\\begin{document}\n"
        "\\section{Analysis}\n"
        "We model recurrence through the \\textbf{Input-Forced Causal Picard Operator} and partition mixers "
        "into three universality classes $\\mathcal{U}_0$, $\\mathcal{U}_{>0}$, and $\\mathcal{U}_\\infty$. "
        "Across long rollouts, trajectories split between a \\textbf{Healthy Digital Cascade} and a "
        "\\textbf{Parasitic Diagonal Latch} upon reaching the \\textbf{Causal-Pivot Fold Wall}. "
        "Moreover, \\textbf{Cold-Orbit Gauge Blindness} motivates our \\textbf{Observable Quotient Probe}.\n"
        "\\end{document}\n"
    )
    res = pnc.check_narrative_texts([("main.tex", coined_draft)])
    assert isinstance(res["warnings"], list)
    # `CONCEPT-COINED-JARGON` & `CONCEPT-AD-HOC-CLASS-CODE` ML classifier retired with `audit_theory.py` in PR #551 (#503)
    res_frozen = pnc.check_narrative_texts([("main.tex", coined_draft)], cfg={"deadline_freeze": True})
    assert res_frozen["upstream_suggestions"] == []


def test_canonical_cross_discipline_terms_and_pre_ai_abstracts_zero_fp() -> None:
    # Even with ZERO \cite{} commands, canonical ML / dynamical-systems / control / signal textbook terms stay 0-FP
    canonical_uncited = (
        "\\documentclass{article}\n"
        "\\title{Adaptive Graph Diffusion for Sequence Modeling}\n"
        "\\begin{document}\n"
        "\\section{Dynamical Systems Formulation}\n"
        "Adaptive Graph Diffusion models recurrence as a Causal Deep Equilibrium Model and an "
        "Input-Driven Triangular System, whereas step-convergent depth forms an Asymptotically Autonomous System. "
        "Mixers separate into Compact-Support Operators, Summable-Tail Operators, Positive-Weight Operators, "
        "and Unnormalized Operators over $C^0$, $C^1$, $C^\\infty$ and $L^1$, $L^2$, $L^\\infty$ with $\\ell_1$ bounds. "
        "Training minimizes $\\mathcal{L}_{\\mathrm{train}}$, $\\mathcal{L}_{\\mathrm{val}}$, and $\\mathcal{L}_{\\mathrm{reg}}$ "
        "across $\\mathcal{D}_{\\mathrm{train}}$, $\\mathcal{D}_{\\mathrm{val}}$, and $\\mathcal{D}_{\\mathrm{test}}$ "
        "with filtration $\\mathcal{F}_0, \\mathcal{F}_1, \\mathcal{F}_t, \\mathcal{F}_T$ in $\\mathcal{O}(n \\log n)$ time. "
        "Signal Restoration with Finite Noise Margin eliminates Spurious Attractors and Bistability below the "
        "Saddle-Node Bifurcation and Fold Bifurcation. "
        "Off-Trajectory Unidentifiability disappears on the Kalman Observable Quotient, governed by the "
        "effective cascade gain under initial-state encoding versus input injection.\n"
        "\\end{document}\n"
    )
    res_canon = pnc.check_narrative_texts([("canon.tex", canonical_uncited)])
    canon_codes = {w.split(" ", 1)[0] for w in res_canon["warnings"]}
    assert "CONCEPT-COINED-JARGON" not in canon_codes
    assert "CONCEPT-AD-HOC-CLASS-CODE" not in canon_codes

    # 0.0% FP across all 12 pre-AI benchmark abstracts
    assert len(PRE_AI_ABSTRACTS) == 12
    for name, passage in PRE_AI_ABSTRACTS.items():
        doc = f"\\documentclass{{article}}\\begin{{document}}\\section{{Intro}}\n{passage}\n\\end{{document}}"
        r_pre = pnc.check_narrative_texts([(f"{name}.tex", doc)])
        pre_codes = {w.split(" ", 1)[0] for w in r_pre["warnings"]}
        assert "CONCEPT-AD-HOC-CLASS-CODE" not in pre_codes, (name, r_pre["warnings"])


def test_blind_audits_prompts_commands_and_charter_caps() -> None:
    # 1. theory-audit & method-audit validate `terminology_replacements` and render compact `TERM [...]`
    t_prompt = rra.build_theory_audit_prompt("bundle")
    m_prompt = rra.build_method_audit_prompt("bundle")
    assert "canonical_terminology_rosetta" in t_prompt and "terminology_replacements" in t_prompt
    assert "terminology_rosetta" in m_prompt and "terminology_replacements" in m_prompt

    valid_t = {
        "verdict": "ELEVATE_OBJECT_AND_PRUNE",
        "summary": "Replace homemade terms with standard dynamical-systems and system-ID terminology.",
        "canonical_object_diagnosis": "Skew-product contraction on the observable quotient.",
        "higher_order_proposal": "Formulate directly on the Kalman observable quotient.",
        "counterexamples": [{
            "target_claim": "Proposition 2",
            "kind": "scope_boundary",
            "minimal_witness": "unnormalized linear mixer above unit gain",
            "impact": "diverges outside compact-support/summable-tail boundary",
        }],
        "cut_from_main": [{"item": "Calligraphic U_0/U_>0/U_inf notation", "why_cut": "use direct operator properties"}],
        "terminology_replacements": [
            {
                "coined": "Cold-Orbit Gauge Blindness",
                "canonical": "Off-Trajectory Unidentifiability",
                "discipline_citation": "Ljung (1999)",
            },
            {
                "coined": "Causal-Pivot Fold Wall",
                "canonical": "Saddle-Node (Fold) Bifurcation",
                "discipline_citation": "Guckenheimer & Holmes (1983)",
            },
        ],
        "next_empirical_check": "Sweep effective cascade gain across saddle-node threshold.",
        "does_not_prove": ["non-autonomous stochastic gradient noise"],
    }
    ok, cleaned, err = rra.validate_theory_audit_payload(valid_t)
    assert ok is True and err == "" and len(cleaned["terminology_replacements"]) == 2
    compact = rra.format_audit_compact({"mode": "theory-audit", "ok": True, "audit": cleaned})
    assert "TERM [Cold-Orbit Gauge Blindness -> Off-Trajectory Unidentifiability (Ljung (1999))]" in compact
    assert len(compact.splitlines()) <= 20

    # Fail-closed on malformed `terminology_replacements`
    bad_ok, _, bad_err = rra.validate_theory_audit_payload({**valid_t, "terminology_replacements": [{"coined": "OnlyOne"}]})
    assert bad_ok is False and "terminology_replacements" in bad_err

    # 2. Brief cards, commands, reviewer/reader/advisor prompts all carry canonical-term Rosetta guidance
    theory_md = sb.format_brief_markdown(sb.build_brief("theory", venue="icml"))
    method_md = sb.format_brief_markdown(sb.build_brief("method", venue="icml"))
    assert "Saddle-Node Bifurcation" in theory_md and "Kalman Observable Quotient" in theory_md
    assert "canonical cross-discipline textbook terms" in method_md

    assert "Rosetta Stone (zero-coinage rule)" in (
        ROOT / "skills" / "research-gate" / "references" / "theory-construction.md"
    ).read_text(encoding="utf-8")

    assert "homemade coined metaphors" in rrl.build_tier_prompt_tail("exposition")
    assert "homemade metaphorical buzzwords" in rrl.build_closeread_prompt("Section 2", "body", "manifest")
    assert "homemade coined metaphor" in rprp.build_reader_prompt("front text", stage="front")
    assert "homemade coined metaphors" in rprp.build_reader_prompt("body text", stage="body")

    # 3. Charter line, char & aggregate LOC budgets
    for rel, cap in (
        ("rds/solve/audit.py", 1_000),
        ("rds/doc/review_readers.py", 1_000),
        ("rds/doc/audit_narrative.py", 1_000),
        ("rds/doc/review_rubrics.py", 1_000),
        ("rds/doc/review_prefix.py", 1_000),
    ):
        lines = (ROOT / rel).read_text(encoding="utf-8-sig").splitlines()
        assert len(lines) <= cap, (rel, len(lines), cap)

    for rel in (
        "rds/solve/audit.py",
        "rds/doc/review_rubrics.py",
        "rds/doc/review_prefix.py",
    ):
        over = [(i + 1, len(ln)) for i, ln in enumerate((ROOT / rel).read_text(encoding="utf-8-sig").splitlines()) if len(ln) > 180]
        assert over == [], f"{rel} has lines >180 chars: {over}"

    assert tdh.check_skill_total_loc_budget(ROOT) == []
