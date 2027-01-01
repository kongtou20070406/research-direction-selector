"""v9.7.3 tests: Page-1 subject-ellipsis & orphan-contrast 0-token guards + concurrent freeze/review cold-read."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
for _p in (ROOT / "scripts", ROOT / "skills" / "paper-write" / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from rds.doc import audit_narrative as pnc  # noqa: E402
from rds.doc import audit_behavior as rds_paper_behavior  # noqa: E402
from rds.doc import review_prefix as rpfr  # noqa: E402
from rds.doc import review_readers as rds_paper_reader  # noqa: E402
from rds.doc import review_panel as review_panel  # noqa: E402


def _mock_proc(cmd: list[str], obj: dict) -> subprocess.CompletedProcess[str]:
    if "-o" in cmd:
        Path(cmd[cmd.index("-o") + 1]).write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    return subprocess.CompletedProcess(cmd, 0, json.dumps(obj, ensure_ascii=False), "")


def test_page1_subject_ellipsis_and_orphan_contrast_positive_and_zero_fp(tmp_path: Path) -> None:
    # 1. Positive: Page-1 P2 missing grammatical owner + orphan contrast modifier ("Whole-network ERFs on DeblurBench")
    bad_intro = (
        "\\begin{abstract}\n"
        "High-resolution image restoration needs both crisp local filtering and long-range context.\n"
        "\\end{abstract}\n"
        "\\section{Introduction}\n"
        "Modern vision backbones often scan 2D images into 1D sequences.\n\n"
        "Whole-network effective receptive fields (ERFs) on DeblurBench reveal that multi-scan mixers "
        "concentrate gradient mass near the center pixel.\n"
        "\\section{Experiments}\n"
        "We train matched deblurring networks on DeblurBench for 200K steps.\n"
    )
    res_bad = pnc.check_narrative_texts([("main.tex", bad_intro)])
    assert any(w.startswith("PAGE1-SUBJECT-ELLIPSIS") for w in res_bad["warnings"]), res_bad["warnings"]
    assert any(w.startswith("PAGE1-ORPHAN-CONTRAST") for w in res_bad["warnings"]), res_bad["warnings"]

    # Also fires via standalone `rds behavior` (0-token) and inside Page-1 Figure 1 caption!
    bad_fig = (
        "\\begin{document}\n"
        "\\section{Introduction}\n"
        "\\begin{figure}[t]\\caption{Whole-network effective receptive fields (ERFs) on DeblurBench.}\\end{figure}\n"
        "Plain visual intuition follows here.\n"
        "\\end{document}\n"
    )
    p = tmp_path / "bad_fig.tex"
    p.write_text(bad_fig, encoding="utf-8")
    beh_bad = rds_paper_behavior.check_manuscript_behavior(p, record=False)
    assert any("PAGE1-SUBJECT-ELLIPSIS" in w for w in beh_bad["warnings"]), beh_bad["warnings"]
    assert any("PAGE1-ORPHAN-CONTRAST" in w for w in beh_bad["warnings"]), beh_bad["warnings"]

    # 2. Negative counterfactual A: Fixed grammatical owner + plain wording MUST produce 0 warnings
    good_intro = (
        "\\begin{abstract}\n"
        "High-resolution image restoration needs both crisp local filtering and long-range context.\n"
        "\\end{abstract}\n"
        "\\section{Introduction}\n"
        "Modern vision backbones often scan 2D images into 1D sequences.\n\n"
        "Effective receptive fields (ERFs) of matched deblurring networks trained on DeblurBench reveal "
        "that multi-scan mixers concentrate gradient mass near the center pixel. "
        "Unlike single-layer receptive fields, whole-network ERFs of matched models trained on DeblurBench "
        "capture multi-stage spatial coupling. Meanwhile, ResNet feature maps on ImageNet, our model's "
        "hidden states on WikiText, KV caches on HBM, and PSNR on DeblurBench remain cleanly specified.\n"
    )
    res_good = pnc.check_narrative_texts([("main.tex", good_intro)])
    assert not any(
        w.startswith(("PAGE1-SUBJECT-ELLIPSIS", "PAGE1-ORPHAN-CONTRAST")) for w in res_good["warnings"]
    ), res_good["warnings"]

    # 3. Negative counterfactual B: Same compressed wording inside Section 4 (Experiments) does NOT fire Page-1 guard
    sec4_only = (
        "\\section{Introduction}\n"
        "Standard models process 2D grids with local convolutions and coarse pooling.\n"
        "\\section{Experiments}\n"
        "Whole-network effective receptive fields (ERFs) on DeblurBench are evaluated across seeds.\n"
    )
    res_sec4 = pnc.check_narrative_texts([("main.tex", sec4_only)])
    assert not any(
        w.startswith(("PAGE1-SUBJECT-ELLIPSIS", "PAGE1-ORPHAN-CONTRAST")) for w in res_sec4["warnings"]
    ), res_sec4["warnings"]


def test_prompts_enforce_literal_subject_check_and_block_pass2_excusing() -> None:
    p1 = rpfr.build_front_read_prompt("\\section{Introduction}\nWhole-network ERFs on DeblurBench.")
    assert "owner ellipsis" in p1.lower() and "orphan" in p1.lower() and "linearly" in p1.lower()

    p2 = rpfr.build_front_challenge_prompt(
        "\\section{Introduction}\nWhole-network ERFs on DeblurBench.\n\\section{Experiments}\nDetails.",
        {
            "verdict": {"readable_cold": False, "zip_archive_risk": "low", "top_front_friction": "ellipsis"},
            "undefined_forward_refs": [
                {"location": "Intro P2", "quote": "Whole-network ERFs on DeblurBench", "why_confusing": "missing owner", "impact": "block"}
            ],
            "page1_evictions": [], "zip_paragraphs": [], "lab_report_tells": [],
        },
    )
    assert "CRITICAL NON-EXCUSE" in p2 and "missing grammatical subject" in p2.lower()

    rf = rds_paper_reader.build_reader_prompt("\\section{Introduction}\nTest.", stage="front")
    assert "missing grammatical owners" in rf.lower() and "orphan contrast" in rf.lower()


def test_run_panel_freeze_runs_physical_zero_lookahead_front_read_and_blocks_on_page1_stall(tmp_path: Path) -> None:
    pdir = tmp_path / "paper"
    pdir.mkdir()
    main_tex = pdir / "main.tex"
    main_tex.write_text(
        "\\documentclass{article}\n\\begin{document}\n"
        "\\begin{abstract}\nLocal mixers improve high-resolution restoration.\n\\end{abstract}\n"
        "\\section{Introduction}\n"
        "Whole-network effective receptive fields (ERFs) on DeblurBench show central mass collapse.\n"
        "\\section{Experiments}\n"
        "SECRET_PAGE5_SETUP_MARKER: We train Backbone-Z on DeblurBench for 200K steps with batch size 16.\n"
        "\\end{document}\n",
        encoding="utf-8",
    )

    good_full_review = {
        "score_6": 5.5,
        "ai_slop_risk": "low",
        "subscores": {"method": 5.5, "novelty": 5.5, "exposition": 5.0, "question_tension": 5.5, "evidence_validity": 5.5},
        "summary": "Strong method with complete controls.",
        "strengths": ["Clear matched comparisons."],
        "weaknesses": [],
        "blockers": [],
    }
    saw_front_prompt = {"seen": False, "leaked_sec4": False}

    def _runner_blocking(cmd: list[str], **kw):
        pin = kw.get("input", "")
        if "ZERO-LOOKAHEAD FRONT-DOOR COLD READ" in pin:
            saw_front_prompt["seen"] = True
            saw_front_prompt["leaked_sec4"] = "SECRET_PAGE5_SETUP_MARKER" in pin
            return _mock_proc(cmd, {
                "front_verdict": {"readable_cold": False, "zip_archive_risk": "low", "top_front_friction": "Missing subject owner in Intro P1."},
                "four_beat_funnel": {"importance_clear": True, "prior_landscape_clear": True, "pain_point_clear": True, "solution_clear": True, "missing_beats": []},
                "undefined_forward_refs": [
                    {
                        "location": "Intro P1",
                        "quote": "Whole-network effective receptive fields (ERFs) on DeblurBench",
                        "why_confusing": "Omits what network is trained on DeblurBench and uses unexplained 'Whole-network'.",
                        "impact": "block",
                    }
                ],
                "page1_evictions": [], "zip_paragraphs": [], "causal_nodes": [], "rhetorical_moves": [],
                "open_question_peak": "How to restore broad reach without scan artifacts?", "lab_report_tells": [],
            })
        if "ADVERSARIAL FRONT-READ CHALLENGER" in pin:
            return _mock_proc(cmd, {
                "challenge_verdict": {"false_positives_found": 0, "zip_archive_risk_override": "keep", "summary": "Confirmed Page-1 subject ellipsis."},
                "decisions": [
                    {
                        "id": "U1", "quote": "Whole-network effective receptive fields (ERFs) on DeblurBench",
                        "verdict": "confirm", "ground": "none", "requires_human_commitment": False,
                        "reason": "Later setup cannot fix broken Page-1 grammatical subject.",
                    }
                ],
            })
        return _mock_proc(cmd, good_full_review)

    out_blk = tmp_path / "freeze_blk"
    res_blk = review_panel.run_panel(
        main_tex, out_dir=out_blk, freeze=True, model="openai/o3-pro", cross_model="anthropic/claude-opus-4",
        runner=_runner_blocking, history_dir=tmp_path / "hist1", with_front_read=True,
    )
    assert saw_front_prompt["seen"] is True
    assert saw_front_prompt["leaked_sec4"] is False  # Physical zero-lookahead isolation!
    assert res_blk["front_blocking_count"] == 1
    assert res_blk["freeze_allowed"] is False  # Blocked despite 5.5/6.0 full-paper reviewers!
    assert "front_cold_read_blocker" in (res_blk["triage"].get("decision_reasons") or [])
    sp_md = Path(res_blk["stanford_report"]).read_text(encoding="utf-8")
    assert "Whole-network effective receptive fields (ERFs) on DeblurBench" in sp_md

    # Counterfactual: Clean Page-1 cold-read allows freeze!
    def _runner_clean(cmd: list[str], **kw):
        pin = kw.get("input", "")
        if "ZERO-LOOKAHEAD FRONT-DOOR COLD READ" in pin:
            return _mock_proc(cmd, {
                "front_verdict": {"readable_cold": True, "zip_archive_risk": "low", "top_front_friction": "none"},
                "four_beat_funnel": {"importance_clear": True, "prior_landscape_clear": True, "pain_point_clear": True, "solution_clear": True, "missing_beats": []},
                "undefined_forward_refs": [], "page1_evictions": [], "zip_paragraphs": [],
                "causal_nodes": [], "rhetorical_moves": [], "open_question_peak": "Clean question.", "lab_report_tells": [],
            })
        return _mock_proc(cmd, good_full_review)

    out_ok = tmp_path / "freeze_ok"
    res_ok = review_panel.run_panel(
        main_tex, out_dir=out_ok, freeze=True, model="openai/o3-pro", cross_model="anthropic/claude-opus-4",
        runner=_runner_clean, history_dir=tmp_path / "hist2", with_front_read=True,
    )
    assert res_ok["front_blocking_count"] == 0
    assert res_ok["freeze_allowed"] is True
