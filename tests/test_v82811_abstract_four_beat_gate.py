"""Regression & 0%-FP pre-AI calibration tests for surviving Abstract brief, rubric, and budget guards."""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
for sub in (ROOT / "scripts", ROOT / "skills" / "paper-write" / "scripts", ROOT / "tests"):
    if str(sub) not in sys.path:
        sys.path.insert(0, str(sub))

from rds.doc import audit_narrative as pnc  # noqa: E402
from rds.doc import review_panel as rp  # noqa: E402
from rds.doc import review_rubrics as rrl  # noqa: E402
from rds.doc import review_readers as sb  # noqa: E402
from test_plain_check_calibration import PRE_AI_ABSTRACTS  # noqa: E402


def _wrap_abs(body: str) -> str:
    return (
        "\\documentclass{article}\n\\begin{document}\n"
        f"\\begin{{abstract}}\n{body}\n\\end{{abstract}}\n"
        "\\section{Introduction}\n"
        "High-resolution modeling requires careful local and global context alignment across diverse regimes.\n"
        "\\end{document}\n"
    )


def test_zero_false_positives_on_all_12_complete_pre_ai_classics() -> None:
    assert len(PRE_AI_ABSTRACTS) == 12
    fps = []
    for name, raw in PRE_AI_ABSTRACTS.items():
        tex_abs = re.sub(r"(?<!\\)%", r"\\%", raw)
        res = pnc.check_narrative_texts([("classic.tex", _wrap_abs(tex_abs))])
        if res["errors"] or res["warnings"]:
            fps.append((name, res["errors"], res["warnings"]))
    assert fps == [], f"Unexpected false positives on 12 pre-AI classics: {fps}"


def test_abstract_brief_review_rubric_and_budgets() -> None:
    # Section brief, review rubric, pitch & compare anti-perverse-incentive clauses
    brief = sb.build_brief("abstract", venue="icml")["cards"][0]
    assert "4-Beat Contract" in brief["title"] and any("Causal Motivation" in m for m in brief["moves"])
    assert "ceilings" not in brief
    assert "ABSTRACT_MISSING_MOTIVATION" in rrl.EXPOSITION_ISSUES
    assert "ABSTRACT_REBUTTAL_BLOAT" in rrl.EXPOSITION_ISSUES
    assert "NEVER flag it as `soundness_regression_in`" in rrl.COMPARE_EVIDENCE_PRESERVATION
    assert "[missing_inference]" in rrl.REVIEW_RUBRIC
    pitch_p = rp.build_pitch_prompt("Title\nAbstract\nIntro", venue="ICML")
    assert "Mamba and ViT" in pitch_p and '"why_prior_fail"' in pitch_p and '"lab_bookkeeping"' in pitch_p

    # Line & Charter byte budgets
    rp_lines = len((ROOT / "rds" / "doc" / "review_panel.py").read_text(encoding="utf-8").splitlines())
    assert rp_lines <= 1000, f"review_panel.py grew to {rp_lines}L (>1000)"
    must_read_bytes = sum(
        len((ROOT / "skills" / "paper-write" / rel).read_bytes())
        for rel in ("SKILL.md", "references/writing-craft.md")
    )
    assert must_read_bytes <= 12288, f"paper-write must_read grew to {must_read_bytes}B (>12288)"
