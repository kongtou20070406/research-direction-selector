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

import cadence_audit, polish_diff, rds_cli, rds_paper_behavior, rds_paper_front_read  # noqa: E402
import paper_narrative_checks as pnc, rds_stanford_review, review_format_lib, review_panel  # noqa: E402
import section_brief, test_doc_hygiene, test_readme_contract  # noqa: E402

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


def test_behavior_lossy_squeeze_and_counterfactuals_across_engine_polish_and_cli(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    # Pair 1: symbol `m` definition deleted while `$O(m \log m)$` survives
    old_sym = _wrap_doc(
        "To propagate spatial information across the image without flattening pixels into long sequences, our mixer "
        "first exchanges features across immediate neighbors on the grid, then pools the feature map into m coarse "
        "regions and combines those summaries globally in $O(m \\log m)$ time so distant structures interact cleanly."
    )
    bad_sym = _wrap_doc(
        "To propagate spatial information without flattening pixels, our mixer exchanges local features and combines "
        "pooled summaries globally in $O(m \\log m)$ time so distant structures interact cleanly."
    )
    good_sym_cf = _wrap_doc(
        "Our mixer exchanges local features, pools the feature map into m coarse regions, and mixes summaries in "
        "$O(m \\log m)$ time so distant structures interact."
    )
    good_sym_reloc = _wrap_doc(
        "Our mixer partitions each feature map into m coarse regions to summarize broad image context cleanly.\n\n"
        "To propagate information without flattening pixels, it mixes local features and pooled summaries in "
        "$O(m \\log m)$ time."
    )

    r_bad = rds_paper_behavior.analyze_edit_pair(old_sym, bad_sym)
    assert r_bad["ok"] is False and any("BEHAV-LOSSY-SQUEEZE" in e and "m" in e for e in r_bad["errors"]), r_bad
    r_good = rds_paper_behavior.analyze_edit_pair(old_sym, good_sym_cf)
    assert r_good["ok"] is True and not any("BEHAV-LOSSY-SQUEEZE" in e for e in r_good["errors"]), r_good
    r_reloc = rds_paper_behavior.analyze_edit_pair(old_sym, good_sym_reloc)
    assert r_reloc["ok"] is True and not any("BEHAV-LOSSY-SQUEEZE" in e for e in r_reloc["errors"]), r_reloc

    for st in ("story", "language", "visual"):
        pd_bad = polish_diff.compare_texts(old_sym, bad_sym, stage=st)
        assert pd_bad["passed"] is False and any("BEHAV-LOSSY-SQUEEZE" in e for e in pd_bad["errors"]), (st, pd_bad)
        assert polish_diff.compare_texts(old_sym, good_sym_cf, stage=st)["passed"] is True

    # Pair 2: multi-step antecedent deleted while `before the final step` survives
    old_step = _wrap_doc(
        "Rather than serializing pixels into one-dimensional scans, our model runs a short sequence of synchronous "
        "local updates across the two-dimensional grid and aggregates coarse context once before the final step so "
        "every spatial position receives broad scene information."
    )
    bad_step = _wrap_doc(
        "Rather than serializing pixels, our model processes the two-dimensional grid and aggregates coarse context "
        "once before the final step so every position receives broad scene information."
    )
    good_step_cf = _wrap_doc(
        "Our model runs a short sequence of synchronous local updates on the grid and aggregates coarse context once "
        "before the final step for broad scene information."
    )

    rs_bad = rds_paper_behavior.analyze_edit_pair(old_step, bad_step)
    assert rs_bad["ok"] is False and any("BEHAV-LOSSY-SQUEEZE" in e and "multi-step" in e for e in rs_bad["errors"])
    rs_good = rds_paper_behavior.analyze_edit_pair(old_step, good_step_cf)
    assert rs_good["ok"] is True and not any("BEHAV-LOSSY-SQUEEZE" in e for e in rs_good["errors"])
    assert polish_diff.compare_texts(old_step, bad_step, stage="language")["passed"] is False
    assert polish_diff.compare_texts(old_step, good_step_cf, stage="language")["passed"] is True

    # End-to-end CLI: `rds behavior` + `rds polish-start` / `rds polish-check` / `rds verify`
    pdir = tmp_path / "paper_cli"
    pdir.mkdir()
    main_tex = pdir / "main.tex"
    main_tex.write_text(old_sym, encoding="utf-8")

    assert rds_cli.main(["polish-start", str(pdir)]) == 0
    capsys.readouterr()
    assert (pdir / ".rds" / "edit_trajectory.json").is_file()

    main_tex.write_text(bad_sym, encoding="utf-8")
    assert rds_cli.main(["behavior", str(pdir), "--check", "--json"]) == 1
    b_bad = json.loads(capsys.readouterr().out)
    assert b_bad["ok"] is False and any("BEHAV-LOSSY-SQUEEZE" in e for e in b_bad["errors"])

    assert rds_cli.main(["verify", str(pdir), "--json"]) == 1
    v_bad = json.loads(capsys.readouterr().out)
    assert v_bad["ok"] is False and v_bad["check_statuses"]["behavior"] == "FAIL"
    assert any("BEHAV-LOSSY-SQUEEZE" in e for e in v_bad["errors"])

    assert rds_cli.main(["polish-check", str(pdir), "--json"]) == 1
    pc_bad = json.loads(capsys.readouterr().out)
    assert pc_bad["ok"] is False and pc_bad["fact_lock_ok"] is False
    assert sum(1 for e in pc_bad["errors"] if "BEHAV-LOSSY-SQUEEZE" in e) == 1

    assert rds_cli.main(["behavior", str(pdir), "--reset"]) == 0
    capsys.readouterr()
    main_tex.write_text(old_sym, encoding="utf-8")
    assert rds_cli.main(["behavior", str(pdir), "--snapshot", "--intent", "story"]) == 0
    capsys.readouterr()
    main_tex.write_text(good_sym_cf, encoding="utf-8")
    assert rds_cli.main(["behavior", str(pdir), "--check", "--json"]) == 0
    b_good = json.loads(capsys.readouterr().out)
    assert b_good["ok"] is True and b_good["errors"] == []


def test_behavior_patch_stacking_rebuttal_bleed_and_revision_churn(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    pdir = tmp_path / "paper_traj"
    pdir.mkdir()
    main_tex = pdir / "main.tex"

    # 1. BEHAV-PATCH-STACKING: 3 consecutive density-increasing edits on Intro P1 -> WARN
    p_v0 = _wrap_doc(
        "Scanning 2D images into 1D token sequences breaks natural adjacency across rows and columns. "
        "We replace sequential scanning with direct grid neighborhood mixing for dense prediction."
    )
    p_v1 = _wrap_doc(
        "Scanning 2D images into 1D token sequences breaks natural adjacency across rows and columns. "
        "We replace sequential scanning with direct grid neighborhood mixing using $K=4$ local steps."
    )
    p_v2 = _wrap_doc(
        "Scanning 2D images into 1D token sequences breaks natural adjacency across rows and columns. "
        "We replace sequential scanning with direct grid neighborhood mixing using $K=4$ local steps "
        "and clipped weights $\\ell_1 < 1$ (preserving stability across varied spatial resolutions)."
    )
    p_v3 = _wrap_doc(
        "Scanning 2D images into 1D token sequences breaks natural adjacency across rows and columns. "
        "We replace sequential scanning with direct grid neighborhood mixing using $K=4$ local steps, "
        "clipped weights $\\ell_1 < 1$, and pooled chunks $m$ (preserving stability across varied resolutions) "
        "(evaluated cleanly without retraining on high-resolution inputs)."
    )
    for idx, txt in enumerate((p_v0, p_v1, p_v2)):
        main_tex.write_text(txt, encoding="utf-8")
        assert rds_cli.main(["behavior", str(pdir), "--snapshot", "--intent", f"edit{idx}"]) == 0
        capsys.readouterr()
    main_tex.write_text(p_v3, encoding="utf-8")
    assert rds_cli.main(["behavior", str(pdir), "--check", "--json"]) == 0
    res_stack = json.loads(capsys.readouterr().out)
    assert res_stack["ok"] is True
    assert any("BEHAV-PATCH-STACKING" in w and "intro:P1" in w for w in res_stack["warnings"]), res_stack["warnings"]

    # 2. BEHAV-REBUTTAL-BLEED: grafting `without retraining` / `SHA-256` into Intro -> WARN; Experiments -> clean
    bleed_new = _wrap_doc(
        "Scanning 2D images into 1D token sequences breaks natural adjacency across rows and columns. "
        "We replace sequential scanning with direct grid neighborhood mixing without retraining and log "
        "SHA-256 checksums for every prediction."
    )
    rb = rds_paper_behavior.analyze_edit_pair(p_v0, bleed_new)
    assert any("BEHAV-REBUTTAL-BLEED" in w and "without retraining" in w and "sha-256" in w for w in rb["warnings"])
    assert any("BEHAV-REBUTTAL-BLEED" in w for w in polish_diff.compare_texts(p_v0, bleed_new, stage="language")["warnings"])

    bleed_exp = _wrap_doc(
        "Scanning 2D images into 1D token sequences breaks natural adjacency across rows and columns. "
        "We replace sequential scanning with direct grid neighborhood mixing for dense prediction.",
        exp="Table 1 evaluates checkpoints without retraining and verifies SHA-256 artifact manifests.",
    )
    assert not any("BEHAV-REBUTTAL-BLEED" in w for w in rds_paper_behavior.analyze_edit_pair(p_v0, bleed_exp)["warnings"])

    # 3. BEHAV-REVISION-CHURN: 4 oscillating edits on Intro P1 -> WARN
    assert rds_cli.main(["behavior", str(pdir), "--reset"]) == 0
    capsys.readouterr()
    base_core = (
        "Direct two-dimensional neighborhood mixing preserves spatial adjacency across image rows and columns "
        "while avoiding sequence serialization artifacts during dense visual prediction."
    )
    extra_clause = (
        " Standard serialization orders force adjacent vertical pixels far apart in token space and distort "
        "local receptive geometry across high-resolution dense visual prediction benchmarks."
    )
    churn_seq = [
        _wrap_doc(base_core),
        _wrap_doc(base_core + extra_clause),
        _wrap_doc(base_core + " This structure stays compact across image scales."),
        _wrap_doc(base_core + extra_clause + " Additional spatial pooling keeps global context accessible."),
    ]
    for txt in churn_seq[:-1]:
        main_tex.write_text(txt, encoding="utf-8")
        rds_paper_behavior.record_snapshot(pdir, intent="churn")
    main_tex.write_text(churn_seq[-1], encoding="utf-8")
    res_churn = rds_paper_behavior.check_manuscript_behavior(pdir, record=False)
    assert res_churn["ok"] is True
    assert any("BEHAV-REVISION-CHURN" in w and "intro:P1" in w for w in res_churn["warnings"]), res_churn["warnings"]


# 2. Lab-Report vs Research-Paper Register (LAB-REPORT-REGISTER) — 0% FP Calibration


def test_lab_report_register_positive_and_zero_fp_calibration(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    lab_report_tex = (
        "\\documentclass{article}\n\\begin{document}\n"
        "\\title{Benchmark Report for Variant-X}\n"
        "\\begin{abstract}\nWe benchmark Variant-X across multiple suites and report complete metrics.\n\\end{abstract}\n"
        "\\section{Introduction}\nDense models require empirical benchmarking across controlled settings.\n"
        "\\section{Experiments}\n"
        "In Section \\ref{sec:exp}, we evaluate all models with SHA-256 checksums across seeds 0, 1, 2 using "
        "learning rates {1e-4, 3e-4, 1e-3} and batch sizes {32, 64, 128} tested on A100 and H100 with 100% determinism.\n\n"
        "Table~\\ref{tab:main} presents the quantitative comparison on every split. Variant-X achieves 84.2% "
        "(SD=0.14, 95% CI [83.9, 84.5]) on Split-A, reaches 79.6% (SD=0.22, 95% CI [79.1, 80.1]) on Split-B, "
        "obtains 91.4% (SD=0.08, p < 0.01) on Split-C, attains 73.8% (SD=0.31) on Split-D, and drops latency "
        "from 14.2 ms to 9.8 ms while using 1.4 GiB versus 2.1 GiB, 68.5%, 71.2%, 75.4%, 88.9%, and 92.3%.\n\n"
        "Next, we conduct an ablation study across all hyperparameters. These comprehensive experimental results "
        "confirm the effectiveness of our architecture and validate our design choices and pave the way for deployment.\n"
        "\\end{document}\n"
    )
    beh_hits = rds_paper_behavior.check_lab_report_register(lab_report_tex)
    assert len(beh_hits) == 1 and beh_hits[0]["code"] == "LAB-REPORT-REGISTER" and len(beh_hits[0]["signals"]) >= 3
    assert any(w.startswith("LAB-REPORT-REGISTER") for w in pnc.check_narrative_texts([("main.tex", lab_report_tex)])["warnings"])

    pdir = tmp_path / "lab_draft"
    pdir.mkdir()
    (pdir / "main.tex").write_text(lab_report_tex, encoding="utf-8")
    rds_cli.main(["verify", str(pdir), "--json"])
    assert any("LAB-REPORT-REGISTER" in w for w in json.loads(capsys.readouterr().out)["warnings"])

    # Negative 1 (0% FP): ViT^3-style Insight-Remark paper excerpt
    vit3_excerpt = (
        "\\documentclass{article}\n\\begin{document}\n"
        "\\title{Value-State Scaling in Vision Transformers}\n"
        "\\begin{abstract}\n"
        "Vision Transformers rely on dot-product attention to route spatial evidence, yet the contribution of value "
        "projections under scaling remains poorly understood. We isolate value-path expressivity across depth and "
        "show that lightweight value conditioning closes most of the gap to heavier attention blocks.\n"
        "\\end{abstract}\n"
        "\\section{Introduction}\n"
        "Visual recognition backbones must aggregate fine local texture and global object geometry across scales. "
        "Prior Transformer variants focus almost exclusively on modifying query-key attention patterns or adding "
        "convolutional hybrids. However, these designs leave the value transformation static, creating a representation "
        "bottleneck when spatial tokens must encode distinct attributes at high resolution. We resolve this bottleneck "
        "by introducing conditional value modulation that scales cleanly across vision benchmarks.\n"
        "\\section{Experiments}\n"
        "Insight 1: Value expressivity governs high-resolution scaling more strongly than attention-map complexity. "
        "We hypothesize that deeper layers underfit spatial variation because linear value projections collapse "
        "context-dependent features before aggregation. To test this mechanism, we hold query-key routing fixed and "
        "vary only the value path; on ImageNet-1K this single change lifts accuracy by 1.4 points (Table~\\ref{tab:main}) "
        "while leaving throughput unchanged. Unlike deeper MLP expansion, the gain persists under masked-image "
        "transfer where local texture cues matter most.\n\n"
        "Remark 1: The improvement narrows on low-resolution classification where global pooling already discards "
        "fine spatial layout, pinpointing the exact operating boundary of conditional value modulation.\n"
        "\\end{document}\n"
    )
    assert rds_paper_behavior.check_lab_report_register(vit3_excerpt) == []
    assert not any(w.startswith("LAB-REPORT-REGISTER") for w in pnc.check_narrative_texts([("vit3.tex", vit3_excerpt)])["warnings"])

    # Negative 2 (0% FP): ALL 12 verbatim PRE_AI_ABSTRACTS
    classics = _load_pre_ai_abstracts()
    assert len(classics) == 12
    for name, txt in classics.items():
        tex_abs = f"\\begin{{abstract}}\n{txt}\n\\end{{abstract}}\n"
        tex_full = f"{tex_abs}\\section{{Introduction}}\n{txt}\n\\section{{Experiments}}\n{txt}\n"
        assert rds_paper_behavior.check_lab_report_register(tex_abs, rel=f"{name}.tex") == [], name
        assert rds_paper_behavior.check_lab_report_register(tex_full, rel=f"{name}.tex") == [], name
        assert not any(w.startswith("LAB-REPORT-REGISTER") for w in pnc.check_narrative_texts([(f"{name}.tex", tex_full)])["warnings"]), name

    # Negative 3 (0% FP): Standard 4-Beat Outsider Intro (Importance -> Prior -> Pain Point -> What We Solve)
    four_beat_intro = _wrap_doc(
        "Accurate vessel segmentation in high-resolution retinal scans enables early screening of diabetic "
        "retinopathy and microvascular disease.\n\n"
        "Existing vision backbones process these images either with square local windows or with downsampled "
        "global attention layers.\n\n"
        "Because retinal vessels are thin and elongated, square windows waste most samples on empty background "
        "while aggressive downsampling erases single-pixel capillaries.\n\n"
        "We introduce elliptical neighborhood attention, which aligns sampling geometry with vessel orientation "
        "and recovers thin structures under matched compute (Figure~\\ref{fig:1})."
    )
    assert rds_paper_behavior.check_lab_report_register(four_beat_intro) == []
    assert not any(
        w.startswith(("LAB-REPORT-REGISTER", "INTRO-DANGLING-SYMBOL", "INTRO-ZIP-ARCHIVE"))
        for w in pnc.check_narrative_texts([("four_beat.tex", four_beat_intro)])["warnings"]
    )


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

    res_b = review_panel.run_outline(main_tex, out_dir=tmp_path / "out_b", runner=_runner_all_refute)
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

    res_c = review_panel.run_outline(main_tex, out_dir=tmp_path / "out_c", runner=_runner_clean)
    assert res_c["ok"] is True and clean_calls.count("front_pass1") == 1
    assert res_c["front_read"]["challenge"] == {"challenged": False, "status": "not_needed", "dropped_count": 0}

    # Case D & E: `--no-challenge` flag + validator auto missing_beats & invalid refute ground downgrade
    assert rds_cli.main(["review", str(pdir), "--mode", "outline", "--no-challenge", "--dry-run"]) == 0
    dry_nc = json.loads(capsys.readouterr().out)
    assert dry_nc["front_read_enabled"] is True and dry_nc["challenge_enabled"] is False

    vok, vclean, _ = rds_paper_front_read.validate_front_read_payload({
        "front_verdict": {"readable_cold": True, "zip_archive_risk": "low", "top_front_friction": "none"},
        "four_beat_funnel": {"importance_clear": True, "prior_landscape_clear": True, "pain_point_clear": False, "solution_clear": True},
        "undefined_forward_refs": [], "page1_evictions": [],
    })
    assert vok is True and vclean["four_beat_funnel"]["missing_beats"] == ["pain_point"]

    cok, cclean, _ = rds_paper_front_read.validate_challenge_payload({
        "decisions": [{"id": "U1", "quote": "O(m log m)", "verdict": "refute", "ground": "unrecognized_excuse"}]
    })
    assert cok is True and cclean["decisions"][0]["verdict"] == "confirm" and cclean["decisions"][0]["ground"] == "none"


# 4. Cadence v3.0 Schema Parsing & Non-Blocking Advisory


def test_cadence_v30_nested_schema_and_nonblocking_verify_advisory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    v30_payload = {
        "schema_version": "3.0",
        "document_level": {
            "routed_ai_prob": 0.9512, "hybrid_splice_alert": True,
            "rhythm_profile": {"monotone_run3_rate": 0.45, "hollow_ending_rate": 0.25, "paragraph_dag_sink_grounding": 0.33},
        },
        "segment_localization": {
            "paragraphs": [
                {"paragraph_idx": 1, "section": "Introduction", "para_fused_nonhuman_prob": 0.6123},
                {"paragraph_idx": 3, "section": "Experiments", "para_fused_nonhuman_prob": 0.9644},
                {"paragraph_idx": 2, "section": "Method", "para_fused_nonhuman_prob": 0.8411},
            ],
            "sentences": [
                {"section": "Experiments", "paragraph_idx": 3, "text": "Our proposed framework seamlessly integrates all modules."},
                {"section": "Method", "paragraph_idx": 2, "text": "Furthermore, this unified design yields consistent gains."},
            ],
            "section_scores": [
                {"section": "Introduction", "routed_ai_prob": 0.61, "risk_tier": "medium"},
                {"section": "Experiments", "routed_ai_prob": 0.96, "risk_tier": "high"},
            ],
            "switch_points": {"multi_peak_nms": [{"paragraph_idx": 2, "delta": 0.42}, {"paragraph_idx": 3, "delta": 0.35}]},
            "integrated_gradients_top5": [
                {"sentence_idx": 4, "paragraph_idx": 3, "dominant_channel": "nominalization_suffix_rate", "magnitude": 0.41,
                 "explanation": "Replace abstract nominalizations with active operator verbs."},
                {"sentence_idx": 2, "paragraph_idx": 2, "dominant_channel": "bare_demonstrative_opener", "magnitude": 0.29},
                {"sentence_idx": 5, "paragraph_idx": 3, "dominant_channel": "sentence_length_uniformity", "magnitude": 0.24},
            ],
        },
    }

    parsed = cadence_audit.summarize_cadence_payload(v30_payload, top_k=2)
    assert parsed["ok"] is True and parsed["advisory_only"] is True
    assert parsed["document_ai_prob"] == 0.9512 and parsed["hybrid_splice_alert"] is True
    assert len(parsed["top_paragraphs"]) == 2
    assert parsed["top_paragraphs"][0]["paragraph"] == 3 and parsed["top_paragraphs"][0]["score"] == 0.9644
    assert "seamlessly integrates" in parsed["top_paragraphs"][0]["preview"]
    assert parsed["section_scores"] == [
        {"section": "Introduction", "score": 0.61, "risk_tier": "medium"},
        {"section": "Experiments", "score": 0.96, "risk_tier": "high"},
    ]
    assert len(parsed["switch_points"]) == 2 and parsed["switch_points"][0]["paragraph_idx"] == 2
    assert parsed["rhythm_profile"] == {
        "monotone_run3_rate": 0.45, "hollow_ending_rate": 0.25, "paragraph_dag_sink_grounding": 0.33,
    }
    assert len(parsed["top_channel_drivers"]) == 3
    assert parsed["top_channel_drivers"][0]["channel"] == "nominalization_suffix_rate"
    assert parsed["top_channel_drivers"][0]["attribution"] == 0.41
    rxs = parsed["rewrite_prescriptions"]
    assert len(rxs) >= 4
    assert any("[L1 P3/S4 · nominalization_suffix_rate]" in r for r in rxs), rxs
    assert any("[L3 P2/S2 · bare_demonstrative_opener]" in r for r in rxs), rxs
    assert any("[L2 P3/S5 · sentence_length_uniformity]" in r for r in rxs), rxs
    assert any("monotone_run3=0.45" in r for r in rxs), rxs
    assert all("lower ai" not in r.lower() and "reduce ai" not in r.lower() for r in rxs), rxs

    sent_only = cadence_audit.summarize_cadence_payload({
        "document_level": {"routed_ai_prob": 0.77},
        "segment_localization": {"sentences": [
            {"section": "Intro", "paragraph_idx": 1, "v30_peak_prob": 0.8, "text": "Sentence A."},
            {"section": "Intro", "paragraph_idx": 1, "v30_peak_prob": 0.6, "text": "Sentence B."},
        ]},
    })
    assert sent_only["document_ai_prob"] == 0.77 and sent_only["top_paragraphs"][0]["score"] == 0.7

    pdir = tmp_path / "paper_cad"
    pdir.mkdir()
    main_tex = pdir / "main.tex"
    main_tex.write_text(_wrap_doc("Clean introduction describing direct 2D spatial mixing on visual grids."), encoding="utf-8")

    def _fake_cad_runner(cmd, **kw):
        Path(cmd[cmd.index("--json-out") + 1]).write_text(json.dumps(v30_payload), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

    rep = cadence_audit.run_cadence_audit(main_tex, runner=_fake_cad_runner)
    assert rep["ok"] is True and rep["advisory_only"] is True and rep["document_ai_prob"] == 0.9512

    rep_crlf = cadence_audit.run_cadence_audit(
        main_tex,
        runner=lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, stdout="", stderr="RuntimeError: Artifact checksum mismatch"),
    )
    assert rep_crlf["ok"] is True and rep_crlf["advisory_only"] is True
    assert "Windows CRLF" in rep_crlf["warning"] and "artifacts/" in rep_crlf["warning"]

    # `rds verify --with-cadence` MUST stay advisory-only (`ok=True`, exit 0) even when `doc_ai_prob=0.95`!
    mock_high_cad = {
        "ok": True, "advisory_only": True, "installed": True, "document_ai_prob": 0.95, "hybrid_splice_alert": True,
        "top_paragraphs": [{"paragraph": 3, "score": 0.96, "preview": "Uniform cadence paragraph."}],
        "section_scores": [{"section": "Experiments", "score": 0.96, "risk_tier": "high"}],
        "switch_points": [{"paragraph_idx": 3, "delta": 0.4}],
        "top_channel_drivers": [{"sentence": 4, "paragraph": 3, "channel": "nominalization_suffix_rate", "attribution": 0.41}],
        "rewrite_prescriptions": ["[L1 P3/S4 · nominalization_suffix_rate] Replace nominalizations with active verbs."],
        "advisory_note": cadence_audit.ADVISORY_BOUNDARY,
    }
    monkeypatch.setattr(
        rds_cli,
        "_load_skill",
        lambda sk, sc, _orig=rds_cli._load_skill: (
            type("_CadMod", (), {"run_cadence_audit": staticmethod(lambda _t, **_k: mock_high_cad)})
            if (sk == "paper-write" and sc == "cadence_audit")
            else _orig(sk, sc)
        ),
    )
    assert rds_cli.main(["verify", str(pdir), "--with-cadence", "--json"]) == 0
    v_out = json.loads(capsys.readouterr().out)
    assert v_out["ok"] is True and v_out["errors"] == []
    assert "cadence" in v_out["checks_run"] and v_out["check_statuses"]["cadence"] == "ADVISORY"
    assert v_out["cadence"]["document_ai_prob"] == 0.95
    assert isinstance(v_out.get("behavior_experience"), dict)
    assert set(v_out["behavior_experience"]["levels"]) == {"L5_funnel", "L4_inquiry", "L3_paragraph", "L2_sentence", "L1_lexical"}
    assert "sent_len_std" in v_out["behavior_experience"]["telemetry"]
    assert any("doc_ai_prob=0.95" in w and "0.05-0.15" in w for w in v_out["warnings"]), v_out["warnings"]
    assert any("cadence: RX [L1 P3/S4" in w for w in v_out["warnings"]), v_out["warnings"]


# 4b. Wave 2: Formal L5->L1 Prose Style & Reader-Experience Invariants (0.0% FP Calibration)


def test_prose_experience_l5_to_l1_positive_counterfactuals_and_zero_fp() -> None:
    # 1. L3 EXP-HOLLOW-CLOSURE (positive vs concrete-entity counterfactual)
    bad_hollow = _wrap_doc(
        "GridMix propagates spatial context directly on the image grid without serializing pixels. "
        "Pooling into coarse regions links distant boundaries while preserving edge sharpness. "
        "These findings highlight its remarkable potential and pave the way for future advancements across diverse applications."
    )
    good_hollow = _wrap_doc(
        "GridMix propagates spatial context directly on the image grid without serializing pixels. "
        "Pooling into coarse regions links distant boundaries while preserving edge sharpness. "
        "Consequently, GridMix cuts boundary error by 1.8 points on dense segmentation while holding memory constant."
    )
    rh_bad = rds_paper_behavior.audit_prose_experience(bad_hollow)
    assert rh_bad["ok"] is True and rh_bad["advisory_only"] is True
    assert rh_bad["telemetry"]["hollow_ending_count"] == 1
    assert rh_bad["levels"]["L3_paragraph"]["status"] == "advisory"
    assert any(p["code"] == "EXP-HOLLOW-CLOSURE" and p["level"] == "L3" for p in rh_bad["prescriptions"])
    rh_good = rds_paper_behavior.audit_prose_experience(good_hollow)
    assert rh_good["telemetry"]["hollow_ending_count"] == 0
    assert not any(p["code"] == "EXP-HOLLOW-CLOSURE" for p in rh_good["prescriptions"])

    # 2. L3 EXP-WEAK-BRIDGE (positive vs concrete-noun bridge counterfactual)
    bad_bridge = _wrap_doc(
        "Elliptical windows align attention kernels with thin retinal vessels on high-resolution scans. "
        "Moreover, this allows dense layers to skip empty background tiles during decoding. "
        "Furthermore, it improves recall on single-pixel capillaries without adding parameters."
    )
    good_bridge = _wrap_doc(
        "Elliptical windows align attention kernels with thin retinal vessels on high-resolution scans. "
        "Aligned windows let dense layers skip empty background tiles during decoding. "
        "Skipping background tiles lifts recall on single-pixel capillaries without adding parameters."
    )
    rb_bad = rds_paper_behavior.audit_prose_experience(bad_bridge)
    assert rb_bad["telemetry"]["weak_bridge_count"] == 1
    assert any(p["code"] == "EXP-WEAK-BRIDGE" and p["level"] == "L3" for p in rb_bad["prescriptions"])
    rb_good = rds_paper_behavior.audit_prose_experience(good_bridge)
    assert rb_good["telemetry"]["weak_bridge_count"] == 0
    assert not any(p["code"] == "EXP-WEAK-BRIDGE" for p in rb_good["prescriptions"])

    # 3. L2 EXP-FLAT-CADENCE (A: metronome run + 0 crisp anchors; B: >=2 participial tails; paired counterfactuals)
    bad_metro = _wrap_doc(
        "Standard vision encoders divide large medical images into uniform square patches before routing tokens through "
        "multi-head attention layers across every spatial resolution during training. "
        "Uniform square patches scatter narrow branching vessels across distant sequence indices so local context decays "
        "rapidly whenever thin structures cross patch borders during inference. "
        "Adaptive elliptical windows rotate each sampling footprint along local vessel tangents so neighboring pixels "
        "remain grouped inside compact receptive neighborhoods across every network stage. "
        "Controlled benchmark evaluations across retinal imaging cohorts confirm consistent recall gains under matched "
        "parameter counts and comparable wall-clock runtime budgets across all tested resolutions."
    )
    good_metro = _wrap_doc(
        "Square patches break thin vessels. "
        "Standard vision encoders divide large medical images into uniform square patches before routing tokens through "
        "multi-head attention layers across every spatial resolution. "
        "Elliptical windows rotate each sampling footprint along vessel tangents, keeping neighbors grouped. "
        "On retinal cohorts, recall rises cleanly under matched parameters and runtime."
    )
    rm_bad = rds_paper_behavior.audit_prose_experience(bad_metro)
    assert rm_bad["telemetry"]["flat_cadence_count"] == 1 and rm_bad["telemetry"]["monotone_run3_count"] >= 1
    assert any(p["code"] == "EXP-FLAT-CADENCE" and p["level"] == "L2" for p in rm_bad["prescriptions"])
    rm_good = rds_paper_behavior.audit_prose_experience(good_metro)
    assert rm_good["telemetry"]["flat_cadence_count"] == 0 and rm_good["telemetry"]["crisp_anchor_ratio"] > 0.0

    bad_tails = _wrap_doc(
        "Elliptical windows track thin vessels, demonstrating that geometry matters for segmentation. "
        "Unit-circle projection simplifies overlap checks, highlighting the speed advantage over deformable grids. "
        "Matched controls isolate the exact cause."
    )
    good_tails = _wrap_doc(
        "Elliptical windows track thin vessels because receptive geometry matches vessel shape. "
        "Unit-circle projection simplifies overlap checks and runs faster than deformable grids. "
        "Matched controls isolate the exact cause."
    )
    assert any(p["code"] == "EXP-FLAT-CADENCE" for p in rds_paper_behavior.audit_prose_experience(bad_tails)["prescriptions"])
    assert not any(p["code"] == "EXP-FLAT-CADENCE" for p in rds_paper_behavior.audit_prose_experience(good_tails)["prescriptions"])

    # 4. L1 EXP-NOMINAL-PASSIVE (positive vs active voice AND domain-exempt ML terms counterfactuals)
    bad_nom = _wrap_doc(
        "The utilization of spatial harmonization and contextual facilitation is achieved through layered amplification. "
        "Consistent effectiveness and operational versatility are leveraged by the backbone during inference. "
        "Broader applicability is utilized across varied benchmarks without manual adjustment."
    )
    good_nom_active = _wrap_doc(
        "Our spatial mixer aligns neighboring grid cells and bounds local weights directly. "
        "Bounded updates preserve edge contrast across image scales during inference. "
        "The same backbone transfers across dense benchmarks without manual tuning."
    )
    good_nom_domain_exempt = _wrap_doc(
        "Attention normalization and representation regularization are evaluated under standard classification optimization. "
        "Convolution generalization and feature distribution calibration are tested across detection benchmarks. "
        "Model complexity and computation efficiency remain fixed across all runs."
    )
    rn_bad = rds_paper_behavior.audit_prose_experience(bad_nom)
    assert rn_bad["telemetry"]["nominal_passive_count"] == 1
    assert any(p["code"] == "EXP-NOMINAL-PASSIVE" and p["level"] == "L1" for p in rn_bad["prescriptions"])
    assert rds_paper_behavior.audit_prose_experience(good_nom_active)["telemetry"]["nominal_passive_count"] == 0
    assert rds_paper_behavior.audit_prose_experience(good_nom_domain_exempt)["telemetry"]["nominal_passive_count"] == 0

    # 5. 0.0% FP Calibration across ALL 12 PRE_AI_ABSTRACTS + real classic excerpts (MAE, FlashAttention, Khandelwal, DreamerV3)
    classics = _load_pre_ai_abstracts()
    assert len(classics) == 12
    for name, txt in classics.items():
        r_abs = rds_paper_behavior.audit_prose_experience(f"\\begin{{abstract}}\n{txt}\n\\end{{abstract}}\n", rel=f"{name}.tex")
        assert r_abs["warnings"] == [] and r_abs["prescriptions"] == [], (name, r_abs["warnings"])
        full = f"\\begin{{abstract}}\n{txt}\n\\end{{abstract}}\n\\section{{Introduction}}\n{txt}\n"
        r_full = rds_paper_behavior.audit_prose_experience(full, rel=f"{name}.tex")
        assert r_full["warnings"] == [] and r_full["prescriptions"] == [], (name, r_full["warnings"])

    classic_excerpts = {
        "MAE_Method": (
            "Our masked autoencoder (MAE) is a simple autoencoding approach that reconstructs the original signal given "
            "its partial observation. Like all autoencoders, our approach has an encoder that maps the observed signal "
            "to a latent representation, and a decoder that reconstructs the original signal from the latent "
            "representation. Unlike classical autoencoders, we adopt an asymmetric design that allows the encoder to "
            "operate only on the partial, observed signal (without mask tokens) and a lightweight decoder that "
            "reconstructs the full signal from the latent representation and mask tokens."
        ),
        "FlashAttention_Intro": (
            "Although these methods reduce the compute requirements to linear or near-linear in sequence length, many "
            "of them do not display wall-clock speedup against standard attention and have not gained wide adoption. "
            "One main reason is that they focus on FLOP reduction (which may not correlate with wall-clock speed) and "
            "tend to ignore overheads from memory access (IO). We argue that making exact attention IO-aware removes "
            "this bottleneck and speeds up training end to end."
        ),
        "DreamerV3_Intro": (
            "Reinforcement learning agents can master complex domains, yet applying them to new tasks still requires "
            "extensive per-domain tuning. Signal magnitudes, reward scales, and episode lengths vary widely across "
            "control suites and video games. When these scales shift, fixed learning objectives become unstable or "
            "collapse. We present DreamerV3, a general algorithm with fixed hyperparameters that learns world models "
            "across diverse domains using symlog predictions and return normalization."
        ),
    }
    for name, body in classic_excerpts.items():
        r_ex = rds_paper_behavior.audit_prose_experience(_wrap_doc(body), rel=f"{name}.tex")
        assert r_ex["warnings"] == [] and r_ex["prescriptions"] == [], (name, r_ex["warnings"])


# 5. Stanford-Style Human-First Review Report (run_panel / run_outline / run_reader / --stanford)


def test_stanford_review_autogen_for_panel_outline_reader_and_cli_flag(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    pdir = tmp_path / "paper_stanford"
    pdir.mkdir()
    main_tex = pdir / "main.tex"
    main_tex.write_text(
        "\\documentclass{article}\n\\begin{document}\n"
        "\\title{Elliptical Window Attention for Thin Structures}\n"
        "\\begin{abstract}\n" + ("We align attention windows with thin retinal vessels. " * 10) + "\n\\end{abstract}\n"
        "\\section{Introduction}\n" + ("Square windows waste samples on thin vessels. " * 14) + "\n"
        "\\section{Method}\n" + ("We map each ellipse to a unit circle for fast overlap tests. " * 18) + "\n"
        "\\section{Experiments}\n" + ("Table 1 compares matched-budget baselines across retinal scans. " * 18) + "\n"
        "\\section{Conclusion}\n" + ("Elliptical windows recover thin structures cleanly. " * 10) + "\n"
        "\\end{document}\n",
        encoding="utf-8",
    )

    # 1. `run_panel` auto-generates `review_stanford.md`
    panel_payload = {
        "score_6": 4.5, "subscores": {"method": 4.5, "novelty": 4.5, "exposition": 4.0}, "confidence": 4,
        "claim_alignment": "partial", "summary": "Clear geometric idea with strong empirical promise on thin vessels.",
        "peak_contribution": "Unit-circle mapping enables exact elliptical overlap tests.",
        "strengths": ["Direct alignment between receptive geometry and target morphology."],
        "weaknesses": ["Missing matched-compute deformable baseline."],
        "blockers": [
            {"severity": "major", "kind": "evidence", "destination": "experiments", "threatens": "compute parity claim",
             "cheapest_fix": "experiment", "location": "Experiments §4", "search_quote": "Table 1 compares",
             "issue": "Deformable baseline lacks matched-FLOP budget.", "fix": "Add matched-FLOP deformable baseline row to Table 1."},
            {"severity": "major", "kind": "presentation", "destination": "method", "threatens": "readability",
             "cheapest_fix": "reword-definition", "location": "Intro P1", "search_quote": "Square windows",
             "issue": "Move implementation stride note out of Intro.", "fix": "Relocate stride constant to Section 3."},
        ],
        "sources_consulted": [],
    }
    out_panel = tmp_path / "out_panel"
    res_p = review_panel.run_panel(
        main_tex, out_dir=out_panel, formative=True,
        runner=lambda cmd, **kw: _mock_proc(cmd, panel_payload), history_dir=tmp_path / "hist",
    )
    assert res_p["ok"] is True
    sp_path = Path(res_p["stanford_report"])
    assert sp_path == out_panel / "review_stanford.md" and sp_path.is_file()
    sp_md = sp_path.read_text(encoding="utf-8")
    _assert_stanford_md_structure(sp_md)
    assert "Unit-circle mapping enables exact elliptical overlap tests." in sp_md
    p_auto, p_human = sp_md.split("### AI Auto-Fix Queue")[1].split("### Human Decisions Needed")
    assert "Relocate stride constant to Section 3." in p_auto
    assert "Add matched-FLOP deformable baseline row" in p_human

    # 2. `run_outline` auto-generates `review_stanford.md`
    def _outline_runner(cmd, **kw):
        pin = kw.get("input", "")
        if "ZERO-LOOKAHEAD FRONT-DOOR COLD READ" in pin:
            return _mock_proc(cmd, {
                "front_verdict": {"readable_cold": False, "zip_archive_risk": "low", "top_front_friction": "2 undefined refs"},
                "four_beat_funnel": {"importance_clear": True, "prior_landscape_clear": True, "pain_point_clear": False, "solution_clear": True, "missing_beats": ["pain_point"]},
                "undefined_forward_refs": [
                    {"location": "Intro P1", "quote": "radius test", "why_confusing": "Undefined in Intro.", "impact": "block"},
                    {"location": "Intro P1", "quote": "matched-budget", "why_confusing": "Scope unclear.", "impact": "block"},
                    {"location": "Intro P1", "quote": "retinal vessels", "why_confusing": "Already in title.", "impact": "block"},
                ],
                "page1_evictions": [], "zip_paragraphs": [],
                "open_question_peak": "Can elliptical windows beat square baselines on thin vessels?",
            })
        if "ADVERSARIAL FRONT-READ CHALLENGER" in pin:
            return _mock_proc(cmd, {
                "challenge_verdict": {"false_positives_found": 1, "zip_archive_risk_override": "keep", "summary": "1 FP."},
                "decisions": [
                    {"id": "U1", "quote": "radius test", "verdict": "confirm", "ground": "none", "requires_human_commitment": False, "reason": "Define."},
                    {"id": "U2", "quote": "matched-budget", "verdict": "confirm", "ground": "none", "requires_human_commitment": True, "reason": "Scope."},
                    {"id": "U3", "quote": "retinal vessels", "verdict": "refute", "ground": "defined_earlier", "reason": "In Abstract."},
                ],
            })
        return _mock_proc(cmd, {
            "outline_verdict": {"spine_coherent": True, "top_structural_defect": "none", "laundering_risk": "low", "ready_to_rewrite_prose": True},
            "reverse_outline": [{"section": "Intro", "para": 1, "actual_argument": "Motivates ellipses.", "bridge_to_next": "Method.", "flag": "ok"}],
            "claim_evidence_matrix": [{"claim_id": "NEW-01", "location": "Intro", "proposition": "Faster thin-vessel attention", "qualifiers": {}, "evidence_ref": "Table 1", "grounding": "G3", "verdict": "supported", "note": "ok"}],
        })

    out_outline = tmp_path / "out_outline"
    res_o = review_panel.run_outline(main_tex, out_dir=out_outline, runner=_outline_runner)
    so_path = Path(res_o["stanford_report"])
    assert so_path == out_outline / "review_stanford.md" and so_path.is_file()
    so_md = so_path.read_text(encoding="utf-8")
    _assert_stanford_md_structure(so_md)
    assert "3. Pain Point [MISSING]" in so_md and "2-Pass Challenger dropped 1 false positive(s)" in so_md
    assert "Can elliptical windows beat square baselines on thin vessels?" in so_md
    o_auto, o_human = so_md.split("### AI Auto-Fix Queue")[1].split("### Human Decisions Needed")
    assert "radius test" in o_auto and "matched-budget" in o_human

    # 3. `run_reader` (section + coarse) auto-generates `review_stanford.md`
    def _reader_sec_runner(cmd, **kw):
        if "WHOLE-PAPER editorial audit" in kw.get("input", ""):
            return _mock_proc(cmd, {
                "global_verdict": {"narrative_spine": "Coherent arc with one missing provenance check.", "patch_scar_level": "low", "proportion_note": "Balanced.", "ready_for_human": True},
                "global_findings": [], "defect_families": [], "unresolved_provenance": [],
                "rewrite_plan": [
                    {"section": "Method", "finding_count": 1, "families": ["bridge"], "action": "rewrite_section", "target_scope": "Sec 2", "guidance": "Unpack unit-circle radius test in plain words."},
                    {"section": "Experiments", "finding_count": 1, "families": ["provenance"], "action": "verify_source", "target_scope": "Sec 3", "guidance": "Verify matched-budget baseline checkpoint."},
                ],
            })
        return _mock_proc(cmd, {"scope": "Section", "verdict": {"summary": "Readable.", "feels_like_lab_report": False, "can_follow_without_peeking": True}, "findings": []})

    out_rs = tmp_path / "out_reader_sec"
    res_rs = review_panel.run_reader(main_tex, out_dir=out_rs, granularity="section", runner=_reader_sec_runner)
    assert res_rs["ok"] is True and Path(res_rs["stanford_report"]) == out_rs / "review_stanford.md"
    srs_md = Path(res_rs["stanford_report"]).read_text(encoding="utf-8")
    _assert_stanford_md_structure(srs_md)
    r_auto, r_human = srs_md.split("### AI Auto-Fix Queue")[1].split("### Human Decisions Needed")
    assert "Unpack unit-circle radius test" in r_auto and "Verify matched-budget baseline checkpoint" in r_human

    def _reader_coarse_runner(cmd, **kw):
        key = "front_door_verdict" if "front_door_verdict" in kw.get("input", "") else "body_verdict"
        return _mock_proc(cmd, {key: {"can_follow_without_peeking": True, "summary": "Reads smoothly cold."}, "stalls": []})

    out_rc = tmp_path / "out_reader_coarse"
    res_rc = review_panel.run_reader(main_tex, out_dir=out_rc, granularity="coarse", runner=_reader_coarse_runner)
    assert res_rc["ok"] is True and Path(res_rc["stanford_report"]) == out_rc / "review_stanford.md"
    src_md = Path(res_rc["stanford_report"]).read_text(encoding="utf-8")
    _assert_stanford_md_structure(src_md)
    assert "readable cold" in src_md

    # 4. `--stanford` CLI flag & standalone CLI render Markdown cleanly
    assert rds_cli.main(["review", str(pdir), "--stanford", "--dry-run"]) == 0
    cli_md = capsys.readouterr().out
    _assert_stanford_md_structure(cli_md)
    assert not cli_md.lstrip().startswith("{")

    assert review_panel.main([str(main_tex), "--mode", "outline", "--stanford", "--dry-run", "--out-dir", str(tmp_path / "cli_o")]) == 0
    _assert_stanford_md_structure(capsys.readouterr().out)

    assert rds_stanford_review.main([str(out_panel / "panel_summary.json")]) == 0
    _assert_stanford_md_structure(capsys.readouterr().out)

    # 5. Human Decisions <=2 cap + Wave 2 L5->L1 Scorecard + Cadence IG Drivers & Prescriptions folding
    exp_sample = {
        "levels": {
            "L5_funnel": {"status": "ok"}, "L4_inquiry": {"status": "ok", "nums_per_100w": 1.4},
            "L3_paragraph": {"status": "advisory"}, "L2_sentence": {"status": "advisory"}, "L1_lexical": {"status": "ok"},
        },
        "telemetry": {
            "nums_per_100w": 1.4, "hollow_ending_count": 1, "weak_bridge_count": 0,
            "crisp_anchor_ratio": 0.12, "sent_len_std": 3.4, "monotone_run3_count": 1, "nominal_passive_count": 0,
        },
        "prescriptions": [
            {"level": "L3", "pid": "intro:P2", "code": "EXP-HOLLOW-CLOSURE", "metric": "entity_overlap=0",
             "fix": "End on a concrete paragraph entity or failure boundary."}
        ],
    }
    rich_md = rds_stanford_review.format_stanford_review(
        {"mode": "review", "ok": True, "triage": {"evidence_blockers": [
            {"location": f"Exp{i}", "issue": f"Gap {i}", "fix": f"Fix {i}"} for i in (1, 2, 3)
        ]}},
        behavior={"errors": ["BEHAV-LOSSY-SQUEEZE intro:P1: lost m"], "warnings": [], "experience": exp_sample},
        cadence={
            "document_ai_prob": 0.91, "switch_points": [{"p": 2}],
            "top_paragraphs": [{"paragraph": 2, "score": 0.92}],
            "top_channel_drivers": [{"channel": "nominalization_suffix_rate", "attribution": 0.41}],
            "rewrite_prescriptions": ["[L1 P2/S3 · nominalization_suffix_rate] Replace nominalizations with active verbs."],
        },
    )
    _assert_stanford_md_structure(rich_md)
    assert "(+1 additional scientific item(s) logged in full JSON)" in rich_md
    assert "advisory doc_ai_prob=0.91" in rich_md and "BEHAV-LOSSY-SQUEEZE" in rich_md
    assert "Prose Style & Reader-Experience Scorecard (L5->L1)" in rich_md
    assert "L5 Funnel=ok | L4 Inquiry=ok (1.4 nums/100w)" in rich_md
    assert "Cadence IG Channel Drivers" in rich_md and "nominalization_suffix_rate=0.41" in rich_md
    r_auto_blk = rich_md.split("### AI Auto-Fix Queue")[1].split("### Human Decisions Needed")[0]
    assert "[L3/EXP-HOLLOW-CLOSURE] intro:P2" in r_auto_blk and "(claim-locked)" in r_auto_blk
    assert "[Cadence Prescription]" in r_auto_blk and "nominalization_suffix_rate" in r_auto_blk


# 6. Charter Caps, Routes, Version Parity, Doc Contracts & Zero Private Leaks


def test_v970_charter_caps_docs_version_and_zero_private_leaks() -> None:
    v970_py_files = (
        "scripts/rds_paper_behavior.py", "scripts/rds_paper_claims.py", "scripts/rds_paper_front_read.py",
        "scripts/rds_paper_reader.py", "scripts/rds_stanford_review.py", "scripts/rds_cli.py",
        "scripts/rds_cli_commands.py", "scripts/rds_swarm_mcp.py", "skills/paper-write/scripts/cadence_audit.py",
        "skills/paper-write/scripts/paper_narrative_checks.py", "skills/paper-write/scripts/polish_diff.py",
        "skills/paper-write/scripts/review_panel.py", "skills/paper-write/scripts/section_brief.py",
        "tests/test_v970_human_paper_engine.py",
    )
    for rel in v970_py_files:
        lines = (ROOT / rel).read_text(encoding="utf-8-sig").splitlines()
        assert len(lines) <= 1_000, f"{rel} exceeded 1,000L Charter cap ({len(lines)}L)"

    readable_180_files = (
        "scripts/rds_paper_behavior.py", "scripts/rds_paper_claims.py", "scripts/rds_paper_front_read.py",
        "scripts/rds_paper_reader.py", "scripts/rds_stanford_review.py", "scripts/rds_cli.py",
        "scripts/rds_cli_commands.py", "skills/paper-write/scripts/review_panel.py",
        "skills/paper-write/scripts/cadence_audit.py",
    )
    for rel in readable_180_files:
        over = [(i + 1, len(ln)) for i, ln in enumerate((ROOT / rel).read_text(encoding="utf-8-sig").splitlines()) if len(ln) > 180]
        assert over == [], f"{rel} has lines >180 chars: {over}"

    for rel, cap in (
        ("scripts/rds_paper_behavior.py", 940), ("scripts/rds_stanford_review.py", 600),
        ("scripts/rds_cli_commands.py", 830), ("skills/paper-write/scripts/cadence_audit.py", 190),
        ("skills/paper-write/scripts/section_brief.py", 243),
    ):
        assert len((ROOT / rel).read_text(encoding="utf-8-sig").splitlines()) <= cap, rel

    assert test_doc_hygiene.check_skill_total_loc_budget(ROOT) == []
    skill_md = ROOT / "skills" / "paper-write" / "SKILL.md"
    craft_md = ROOT / "skills" / "paper-write" / "references" / "writing-craft.md"
    assert len(skill_md.read_text(encoding="utf-8-sig").encode("utf-8")) <= 2_816
    assert len(skill_md.read_text(encoding="utf-8-sig").splitlines()) <= 60
    assert len(craft_md.read_text(encoding="utf-8-sig").encode("utf-8")) <= 4_608
    assert len(craft_md.read_text(encoding="utf-8-sig").splitlines()) <= 41

    m_py = re.search(r'^version\s*=\s*"(\d+\.\d+\.\d+)"', (ROOT / "pyproject.toml").read_text(encoding="utf-8"), re.M)
    m_mcp = re.search(r'SERVER_INFO\s*=\s*\{[^}]*"version"\s*:\s*"(\d+\.\d+\.\d+)"', (ROOT / "scripts" / "rds_swarm_mcp.py").read_text(encoding="utf-8"))
    assert m_py and m_mcp and m_py.group(1) == "9.8.0" and m_mcp.group(1) == "9.8.0"

    sk_txt, wc_txt = skill_md.read_text(encoding="utf-8-sig"), craft_md.read_text(encoding="utf-8-sig")
    mg_txt = (ROOT / "skills" / "paper-write" / "references" / "method-story-guide.md").read_text(encoding="utf-8-sig")
    sp_txt = (ROOT / "skills" / "paper-write" / "references" / "pre-llm-specimens.md").read_text(encoding="utf-8-sig")
    br_intro_obj = section_brief.build_brief("intro", venue="icml")
    br_intro = section_brief.format_brief_markdown(br_intro_obj)
    br_exp = section_brief.format_brief_markdown(section_brief.build_brief("experiments", venue="icml"))

    assert "4-beat outsider funnel" in sk_txt and "rds behavior" in sk_txt and "review_stanford.md" in sk_txt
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
