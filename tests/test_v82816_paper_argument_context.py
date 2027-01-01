"""Surviving craft-doc, Method ResNet-anchor, and single-pass [missing_inference] rubric tests."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
PW_SCRIPTS = ROOT / "skills" / "paper-write" / "scripts"
if str(PW_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(PW_SCRIPTS))

from rds.doc import review_rubrics as rrl  # noqa: E402
from rds.doc import review_readers as sb  # noqa: E402


def test_writing_craft_and_method_story_guide_contracts() -> None:
    msg_txt = (ROOT / "skills" / "paper-write" / "references" / "method-story-guide.md").read_text(encoding="utf-8")
    assert "## Stage 0 Scope Blueprint" in msg_txt
    assert "Identify the smallest set of ideas needed to establish the contribution." in msg_txt
    assert "switch-free" not in msg_txt

    wc_path = ROOT / "skills" / "paper-write" / "references" / "writing-craft.md"
    wc_bytes = wc_path.read_text(encoding="utf-8-sig").encode("utf-8")
    wc_txt = wc_bytes.decode("utf-8")
    assert len(wc_bytes) <= 4_608, f"writing-craft.md exceeded 4,608B cap: {len(wc_bytes)}B"
    for phrase in (
        "Inspectable reasoning",
        "Narrative economy",
        "Evidence-calibrated force",
        "Readable technical exposition",
        "When a verified fact has a non-obvious consequence, state it explicitly and give the inference that licenses it.",
    ):
        assert phrase in wc_txt, phrase
    assert "stop after verified facts" not in wc_txt.lower()
    assert "H(x) = x + F(x)" not in wc_txt and "ResNet" not in wc_txt


def test_resnet_anchor_method_only_single_pass_rubric_and_line_budgets() -> None:
    # 1. ResNet Observation -> Inference -> Parameterization anchor appears ONLY in section_brief("method")
    method_card = sb.build_brief("method")["cards"][0]
    method_text = "\n".join(method_card["moves"])
    assert "ResNet example:" in method_text
    assert "H(x) = x + F(x)" in method_text
    assert "Whether learning this correction is easier remains an empirical question." in method_text
    assert "Do not imply that an observation uniquely determines a design" in method_text

    for other in ("abstract", "intro", "experiments", "conclusion", "figure1"):
        c = sb.build_brief(other)["cards"][0]
        blob = "\n".join([*c["moves"], c["bad_antipattern"]])
        assert "H(x) = x + F(x)" not in blob, other
        assert "ResNet example:" not in blob, other

    # 2. Single-pass [missing_inference] + canonical-method check active in REVIEW_RUBRIC
    assert "[missing_inference]" in rrl.REVIEW_RUBRIC

    # 3. Modified Python modules strictly <= 1,000 lines
    for rel in (
        "rds/doc/review_rubrics.py",
        "rds/doc/review_readers.py",
        "rds/doc/review_panel.py",
        "rds/doc/review_triage.py",
    ):
        n_lines = len((ROOT / rel).read_text(encoding="utf-8").splitlines())
        assert n_lines <= 1000, f"{rel} has {n_lines}L > 1000L"
