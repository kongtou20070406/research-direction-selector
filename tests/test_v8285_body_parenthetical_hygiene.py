"""Regression gates for surviving nested-parenthetical checks, section briefs, and 0%-FP pre-AI calibration."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
PW_SCRIPTS = ROOT / "skills" / "paper-write" / "scripts"
if str(PW_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(PW_SCRIPTS))

from rds.doc import audit_narrative as nc  # noqa: E402
from rds.doc import review_readers as section_brief  # noqa: E402


def test_nested_parenthetical_warning_survives() -> None:
    tex = r"""
\documentclass{article}
\begin{document}
\section{Introduction}
We use a buffer (with a small cache (n=256)) to stabilize training.
\end{document}
"""
    res = nc.check_narrative_texts([("main.tex", tex)])
    assert any("NARR-NESTED-BRACKETS" in w for w in res["warnings"]), res["warnings"]


def test_section_brief_contains_layering_framing_and_storyboard_rules() -> None:
    for sec in ("abstract", "intro", "method", "experiments"):
        assert any("Layering:" in m for m in section_brief.build_brief(sec)["cards"][0]["moves"])
    assert any("Contributions vs findings" in m for m in section_brief.build_brief("intro")["cards"][0]["moves"])
    fig_moves = "\n".join(section_brief.build_brief("figure1")["cards"][0]["moves"])
    assert "Conceptual Storyboard" in fig_moves and "eye-flow" in fig_moves


def test_pre_ai_12_classics_zero_false_positives() -> None:
    cal_path = ROOT / "tests" / "test_plain_check_calibration.py"
    spec = importlib.util.spec_from_file_location("_cal_pre_ai", cal_path)
    assert spec and spec.loader
    cal = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cal)
    assert len(cal.PRE_AI_ABSTRACTS) == 12
    for name, passage in cal.PRE_AI_ABSTRACTS.items():
        tex = f"\\documentclass{{article}}\n\\begin{{document}}\n\\section{{Introduction}}\n{passage}\n\\end{{document}}\n"
        res = nc.check_narrative_texts([("main.tex", tex)])
        assert res["errors"] == [] and res["warnings"] == [], f"False positive on pre-AI classic {name}: {res}"
