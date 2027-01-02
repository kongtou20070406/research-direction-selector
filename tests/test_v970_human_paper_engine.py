"""Zero-token falsification & calibration test suite for RDS v9.7.0 Human Paper Engine."""

from __future__ import annotations

import importlib.util, json, re, subprocess, sys
from pathlib import Path
from typing import Any
import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "scripts", ROOT / "skills" / "paper-write" / "scripts", ROOT / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from rds.doc import audit_prefix as rds_paper_front_read  # noqa: E402
from rds.doc import audit_narrative as pnc, review_panel as rds_stanford_review  # noqa: E402
from rds.doc import review_core as review_format_lib, review_panel  # noqa: E402
from rds.doc import review_readers as section_brief  # noqa: E402
import rds_cli, test_doc_hygiene, test_readme_contract  # noqa: E402

_STANFORD_REQUIRED_MARKERS = (
    "# Peer Review Report (Human-First Stanford Format)", "## 1. Paper Summary & Core Bet",
    "4-Beat Outsider Front-Door Check", "## 2. Significance, Novelty & Literature Context",
    "## 3. Potential Reasons for Acceptance (Strengths)", "## 4. Potential Reasons for Rejection (Weaknesses)",
    "### 4a. Scientific & Evidence Gaps", "### 4b. Paper-vs-Lab-Report & Readability Friction",
    "## 5. Actionable Revision Roadmap (Zero-Cognitive-Load Split)",
    "### AI Auto-Fix Queue (Zero Human Effort Needed)",
    "### Human Decisions Needed (<= 2 High-Leverage Questions Only)",
)


def _load_pre_ai_abstracts() -> dict[str, str]:
    p = ROOT / "tests" / "test_plain_check_calibration.py"
    spec = importlib.util.spec_from_file_location("_cal_pre_ai_v970", p)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return dict(mod.PRE_AI_ABSTRACTS)


def _mock_proc(cmd: list[str], payload: dict[str, Any]) -> subprocess.CompletedProcess:
    out_f = next(
        (Path(cmd[i + 1]) for i, tok in enumerate(cmd) if tok in ("-o", "--output-last-message") and i + 1 < len(cmd)),
        None,
    )
    if out_f is not None:
        out_f.write_text(json.dumps(payload), encoding="utf-8")
    return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")


def _wrap_doc(intro_body: str, *, abstract: str = "", method: str = "", exp: str = "") -> str:
    abs_txt = abstract or (
        "We introduce a scan-free 2D spatial mixer that exchanges local neighborhood context and coarse global "
        "summaries directly on the image grid without serializing pixels."
    )
    meth_txt = method or "Section 2 defines the local update kernel, pooling grid, and stability bounds."
    exp_txt = exp or "Table 1 evaluates matched-budget baselines across dense visual recognition benchmarks."
    return (
        "\\documentclass{article}\n\\begin{document}\n"
        "\\title{Scan-Free Spatial Mixing on 2D Grids}\n"
        f"\\begin{{abstract}}\n{abs_txt}\n\\end{{abstract}}\n"
        f"\\section{{Introduction}}\n{intro_body}\n\n"
        f"\\section{{Method}}\n{meth_txt}\n\n"
        f"\\section{{Experiments}}\n{exp_txt}\n"
        "\\end{document}\n"
    )


def _assert_stanford_md_structure(md: str) -> None:
    for marker in _STANFORD_REQUIRED_MARKERS:
        assert marker in md, f"Missing required Stanford section/marker: {marker!r}"


# 1. Behavioral Trajectory & Counterfactuals (BEHAV-LOSSY-SQUEEZE / PATCH / REBUTTAL / CHURN)


# 2. Lab-Report vs Research-Paper Register (LAB-REPORT-REGISTER) — 0% FP Calibration


# 3. 2-Pass Causal Semantics + Adversarial Challenger + 4-Beat Funnel


def test_two_pass_causal_challenger_and_four_beat_funnel(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    pdir = tmp_path / "paper_2pass"
    pdir.mkdir()
    main_tex = pdir / "main.tex"
    main_tex.write_text(
        "\\documentclass{article}\n\\begin{document}\n"
        "\\title{Scan-Free Spatial Mixing on 2D Grids}\n"
        "\\begin{abstract}\nWe replace 1D pixel scanning with direct 2D grid mixing.\n\\end{abstract}\n"
        "\\section{Introduction}\n"
        "Dense visual prediction depends on preserving spatial adjacency across 2D grids. "
        "Existing state-space models flatten images into 1D sequences, breaking vertical adjacency. "
        "We introduce direct 2D neighborhood mixing that exchanges local context and combines summaries in $O(m \\log m)$.\n"
        "\\section{Method}\n"
        "SECRET_METHOD_BODY_TOKEN_970: We pool features into $m$ coarse chunks and apply bounded updates.\n"
        "\\section{Experiments}\nTable 1 compares matched-budget baselines.\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    outline_ok = {
        "outline_verdict": {"spine_coherent": True, "top_structural_defect": "none", "laundering_risk": "low", "ready_to_rewrite_prose": True},
        "reverse_outline": [{"section": "Intro", "para": 1, "actual_argument": "Motivates 2D mixing.", "bridge_to_next": "Method.", "flag": "ok"}],
        "claim_evidence_matrix": [
            {"claim_id": "NEW-01", "location": "Intro", "proposition": "Direct 2D mixing avoids 1D scanning",
             "qualifiers": {}, "evidence_ref": "Table 1", "grounding": "G3", "verdict": "supported", "note": "ok"}
        ],
    }
    full_4b = {"importance_clear": True, "prior_landscape_clear": True, "pain_point_clear": True, "solution_clear": True, "missing_beats": []}

    # Case A: Pass 1 flags 1 genuine blocker + 2 FPs -> Pass 2 refutes FPs & confirms genuine blocker
    call_log: list[str] = []

    def _runner_partial(cmd, **kw):
        pin = kw.get("input", "")
        if "ZERO-LOOKAHEAD FRONT-DOOR COLD READ" in pin:
            call_log.append("front_pass1")
            assert "SECRET_METHOD_BODY_TOKEN_970" not in pin
            return _mock_proc(cmd, {
                "front_verdict": {"readable_cold": False, "zip_archive_risk": "medium", "top_front_friction": "Dangling m."},
                "four_beat_funnel": full_4b,
                "undefined_forward_refs": [
                    {"location": "Intro P1", "quote": "O(m log m)", "why_confusing": "m undefined before use.", "impact": "block"},
                    {"location": "Intro P1", "quote": "vertical adjacency", "why_confusing": "Mentioned earlier.", "impact": "block"},
                ],
                "page1_evictions": [],
                "zip_paragraphs": [{"location": "Intro P1", "job_count": 4, "summary": "Follows 4-beat funnel structure."}],
                "causal_nodes": [{"location": "Intro P1", "kind": "symbol", "quote": "m", "status": "blocking", "reader_question": "What is m?"}],
                "rhetorical_moves": [{"location": "Intro P1", "move": "solution", "summary": "Introduces 2D mixer."}],
                "open_question_peak": "Can direct 2D mixing match global attention without 1D scanning?",
                "lab_report_tells": [],
            })
        if "ADVERSARIAL FRONT-READ CHALLENGER" in pin:
            call_log.append("front_pass2_challenger")
            assert "SECRET_METHOD_BODY_TOKEN_970" in pin
            return _mock_proc(cmd, {
                "challenge_verdict": {"false_positives_found": 2, "zip_archive_risk_override": "low", "summary": "Refuted 2 FPs."},
                "decisions": [
                    {"id": "U1", "quote": "O(m log m)", "verdict": "confirm", "ground": "none", "requires_human_commitment": False, "reason": "m undefined."},
                    {"id": "U2", "quote": "vertical adjacency", "verdict": "refute", "ground": "defined_earlier", "requires_human_commitment": False, "reason": "In sent 1."},
                    {"id": "Z1", "quote": "Follows 4-beat funnel structure.", "verdict": "refute", "ground": "standard_4beat_convention", "requires_human_commitment": False, "reason": "Good 4-beat."},
                ],
            })
        call_log.append("outline")
        return _mock_proc(cmd, outline_ok)

    res_a = review_panel.run_outline(main_tex, out_dir=tmp_path / "out_a", runner=_runner_partial)
    assert "front_pass1" in call_log and "front_pass2_challenger" in call_log
    fr_a = res_a["front_read"]
    assert res_a["ok"] is False and res_a["front_blocking_count"] == 1 and fr_a["blocking_count"] == 1
    assert fr_a["challenge"]["challenged"] is True and fr_a["challenge"]["dropped_count"] == 2
    assert len(fr_a["undefined_forward_refs"]) == 1 and fr_a["undefined_forward_refs"][0]["quote"] == "O(m log m)"
    assert fr_a["undefined_forward_refs"][0]["requires_human_commitment"] is False
    assert fr_a["zip_paragraphs"] == [] and fr_a["verdict"]["zip_archive_risk"] == "low"
    assert {d["id"]: d["ground"] for d in fr_a["dropped_false_positives"]} == {"U2": "defined_earlier", "Z1": "standard_4beat_convention"}
    assert fr_a["four_beat_funnel"] == full_4b
    dig_a = review_format_lib.format_review_compact(res_a)
    assert "front_block=1" in dig_a and "chal_drop=2" in dig_a

    # Case B: All Pass 1 flags refuted -> blocking_count=0 & ok=True
    def _runner_all_refute(cmd, **kw):
        pin = kw.get("input", "")
        if "ZERO-LOOKAHEAD FRONT-DOOR COLD READ" in pin:
            return _mock_proc(cmd, {
                "front_verdict": {"readable_cold": False, "zip_archive_risk": "high", "top_front_friction": "4-beat"},
                "four_beat_funnel": full_4b,
                "undefined_forward_refs": [{"location": "Intro P1", "quote": "2D grids", "why_confusing": "Standard", "impact": "block"}],
                "page1_evictions": [], "zip_paragraphs": [{"location": "Intro P1", "job_count": 4, "summary": "4-beat intro"}],
            })
        if "ADVERSARIAL FRONT-READ CHALLENGER" in pin:
            return _mock_proc(cmd, {
                "challenge_verdict": {"false_positives_found": 2, "zip_archive_risk_override": "keep", "summary": "All FP."},
                "decisions": [
                    {"id": "U1", "quote": "2D grids", "verdict": "refute", "ground": "standard_background", "reason": "Standard."},
                    {"id": "Z1", "quote": "4-beat intro", "verdict": "refute", "ground": "standard_4beat_convention", "reason": "4-beat."},
                ],
            })
        return _mock_proc(cmd, outline_ok)

    res_b = review_panel.run_outline(main_tex, out_dir=tmp_path / "out_b", history_dir=tmp_path / "h_b", runner=_runner_all_refute)
    assert res_b["ok"] is True and res_b["front_blocking_count"] == 0
    assert res_b["front_read"]["verdict"]["readable_cold"] is True and res_b["front_read"]["verdict"]["zip_archive_risk"] == "low"

    # Case C: Clean Pass 1 draft -> Pass 2 Challenger NOT invoked (0 extra calls!)
    clean_calls: list[str] = []

    def _runner_clean(cmd, **kw):
        pin = kw.get("input", "")
        if "ADVERSARIAL FRONT-READ CHALLENGER" in pin:
            raise AssertionError("Pass 2 Challenger must NOT be invoked on clean Pass 1 draft")
        if "ZERO-LOOKAHEAD FRONT-DOOR COLD READ" in pin:
            clean_calls.append("front_pass1")
            return _mock_proc(cmd, {
                "front_verdict": {"readable_cold": True, "zip_archive_risk": "low", "top_front_friction": "none"},
                "four_beat_funnel": full_4b, "undefined_forward_refs": [], "page1_evictions": [], "zip_paragraphs": [], "lab_report_tells": [],
            })
        clean_calls.append("outline")
        return _mock_proc(cmd, outline_ok)

    res_c = review_panel.run_outline(main_tex, out_dir=tmp_path / "out_c", history_dir=tmp_path / "h_c", runner=_runner_clean)
    assert res_c["ok"] is True and clean_calls.count("front_pass1") == 1
    assert res_c["front_read"]["challenge"] == {"challenged": False, "status": "not_needed", "dropped_count": 0}

    # Case D & E: `--no-challenge` flag + validator auto missing_beats & invalid refute ground downgrade
    assert rds_cli.main(["review", str(pdir), "--mode", "outline", "--no-challenge", "--dry-run"]) == 0
    dry_nc = json.loads(capsys.readouterr().out)
    assert dry_nc["front_read_enabled"] is True and dry_nc["challenge_enabled"] is False

    from rds.doc import review_prefix as _rprefix
    vok, vclean, _ = _rprefix.validate_front_read_payload({
        "front_verdict": {"readable_cold": True, "zip_archive_risk": "low", "top_front_friction": "none"},
        "four_beat_funnel": {"importance_clear": True, "prior_landscape_clear": True, "pain_point_clear": False, "solution_clear": True},
        "undefined_forward_refs": [], "page1_evictions": [],
    })
    assert vok is True and vclean["four_beat_funnel"]["missing_beats"] == ["pain_point"]

    cok, cclean, _ = _rprefix.validate_challenge_payload({
        "decisions": [{"id": "U1", "quote": "O(m log m)", "verdict": "refute", "ground": "unrecognized_excuse"}]
    })
    assert cok is True and cclean["decisions"][0]["verdict"] == "confirm" and cclean["decisions"][0]["ground"] == "none"


# 4. Cadence v3.0 Schema Parsing & Non-Blocking Advisory


# 4b. Wave 2: Formal L5->L1 Prose Style & Reader-Experience Invariants (0.0% FP Calibration)


# 5. Stanford-Style Human-First Review Report (run_panel / run_outline / run_reader / --stanford)


# 6. Charter Caps, Routes, Version Parity, Doc Contracts & Zero Private Leaks


def test_v970_charter_caps_docs_version_and_zero_private_leaks() -> None:
    v970_py_files = (
        "rds/doc/ledger.py", "rds/doc/audit_prefix.py",
        "rds/doc/review_readers.py", "rds/doc/review_panel.py", "scripts/rds_cli.py",
        "rds/kernel/cli_ops.py", "rds/doc/audit_prose.py",
        "rds/doc/audit_narrative.py",
        "tests/test_v970_human_paper_engine.py",
    )
    # Per-module 1,000L cap & version parity enforced centrally in test_doc_hygiene and contracts/v8/test_v8_version_parity.py
    assert test_doc_hygiene.check_skill_total_loc_budget(ROOT) == []
    skill_md = ROOT / "skills" / "paper-write" / "SKILL.md"
    craft_md = ROOT / "skills" / "paper-write" / "references" / "writing-craft.md"
    assert len(skill_md.read_text(encoding="utf-8-sig").encode("utf-8")) <= 2_816
    assert len(skill_md.read_text(encoding="utf-8-sig").splitlines()) <= 60
    assert len(craft_md.read_text(encoding="utf-8-sig").encode("utf-8")) <= 4_608
    assert len(craft_md.read_text(encoding="utf-8-sig").splitlines()) <= 41

    sk_txt, wc_txt = skill_md.read_text(encoding="utf-8-sig"), craft_md.read_text(encoding="utf-8-sig")
    mg_txt = (ROOT / "skills" / "paper-write" / "references" / "method-story-guide.md").read_text(encoding="utf-8-sig")
    sp_txt = (ROOT / "skills" / "paper-write" / "references" / "pre-llm-specimens.md").read_text(encoding="utf-8-sig")
    br_intro_obj = section_brief.build_brief("intro", venue="icml")
    br_intro = section_brief.format_brief_markdown(br_intro_obj)
    br_exp = section_brief.format_brief_markdown(section_brief.build_brief("experiments", venue="icml"))

    assert "sequential prose" in sk_txt and "rds behavior" in sk_txt and "review_stanford.md" in sk_txt
    assert "4-Beat Outsider Funnel" in wc_txt and "HoloCadence-1D" in wc_txt and "Word-squeeze LAST" in wc_txt
    assert "L5->L1 Generative Rhythm" in wc_txt and "Crisp `<=16w` Anchor" in wc_txt
    assert "4-Beat Outsider Funnel" in mg_txt and "Word-squeeze LAST" in mg_txt
    assert "ViT^3" in sp_txt and "arXiv:2512.01643v2" in sp_txt and "0-forward-edge Concept DAG" in sp_txt
    assert "L5->L1 Generative Rhythm" in br_intro_obj.get("experience_contract", "")
    assert "4-Beat Outsider Funnel" in br_intro and "Word-squeeze LAST" in br_intro and "Entity Bridge + Concrete Closure" in br_intro
    assert "Insight-First Inquiry Loop" in br_exp and "Concrete Closure" in br_exp

    all_v970_files = (
        *v970_py_files, "pyproject.toml", "skills/paper-write/SKILL.md", "skills/paper-write/references/writing-craft.md",
        "skills/paper-write/references/method-story-guide.md", "skills/paper-write/references/pre-llm-specimens.md",
    )
    for rel in all_v970_files:
        txt = (ROOT / rel).read_text(encoding="utf-8")
        assert not test_readme_contract.LOCAL_PATH_RE.search(txt), f"{rel} leaks local filesystem path"
        low = txt.lower()
        for tok in set(test_readme_contract.TOKEN_RE.findall(low)) | set(re.findall(r"[a-z0-9]+", low)):
            assert test_readme_contract._sha24(tok) not in test_readme_contract.FORBIDDEN_TOKEN_SHA24, f"{rel} private token {tok!r}"
        for run in test_readme_contract.CJK_RUN_RE.findall(txt):
            for i in range(len(run) - 1):
                assert test_readme_contract._sha24(run[i : i + 2]) not in test_readme_contract.FORBIDDEN_TOKEN_SHA24, f"{rel} private CJK"
