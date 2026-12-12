"""Track-2 regression tests: evidence placement, anti-blog-tone, guided diagnostics, figure fusion & review rubric."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for sub in (
    ROOT / "skills" / "paper-write" / "scripts",
    ROOT / "skills" / "paper-figure-craft" / "scripts",
):
    if str(sub) not in sys.path:
        sys.path.insert(0, str(sub))

import joint_figure_audit as jfa  # noqa: E402
import paper_narrative_checks as pnc  # noqa: E402
import paper_numeric_profile as pnp  # noqa: E402
import review_panel as rp  # noqa: E402
import review_rubric_lib as rrl  # noqa: E402


def test_semantic_numeric_classifier_and_five_evidence_placement_detectors():
    # Non-result notation excluded; multiplicative result words counted
    c_sample = (
        "In 2D images of size 256^2 with r_{90} and g \\le 4 under FP32, our method lifts PSNR by 0.62 dB, "
        "achieves 3x faster runtime, threefold lower memory, and 3 倍 throughput across five datasets (31.8 dB, 32.1 dB, 30.9 dB, 34.0 dB, 33.7 dB)."
    )
    prof = pnp.classify_numeric_spans(c_sample)
    assert prof["result_count"] >= 9
    joined_res = " ".join(prof["result_scalars"])
    for excl in ("2D", "256^2", "r_{90}", "FP32"):
        assert excl not in joined_res
    assert any("threefold" in s.lower() for s in prof["result_scalars"])
    assert any("倍" in s for s in prof["result_scalars"])

    # 1. Abstract ledger + Intro leaderboard + Method results + Table readback + Conclusion replay
    bloated_tex = (
        "\\begin{abstract}"
        "Our method reaches 31.8 dB, 32.1 dB, 30.9 dB, 34.0 dB, 33.7 dB, 0.942 SSIM, 0.951 SSIM, "
        "+0.62 dB over baseline A, +0.45 dB over baseline B, and 3.88x reach at 1.24x speed."
        "\\end{abstract}\n"
        "\\section{Introduction}\n"
        "Across five benchmarks our approach outperforms prior work with 31.8 dB PSNR, 32.1 dB PSNR, "
        "30.9 dB PSNR, 34.0 dB PSNR, 33.7 dB PSNR, and 0.951 SSIM while baseline achieves 30.1 dB.\n"
        "\\section{Method}\n"
        "Our block outperforms baselines and achieves 31.8 dB PSNR, 32.1 dB PSNR, 34.0 dB PSNR, and 0.951 SSIM on test sets.\n"
        "\\section{Experiments}\n"
        "\\begin{table}\\begin{tabular}{lcc}Method & D1 & D2\\\\ Ours & 31.8 & 32.1\\\\ Base & 30.9 & 30.1\\\\ Small & 34.0 & 33.7\\\\ \\end{tabular}\\label{tab:m}\\end{table}\n"
        "As shown in Table~\\ref{tab:m}, our model obtains 31.8, 32.1, 30.9, 34.0, and 33.7 across the benchmarks.\n"
        "\\section{Conclusion}\n"
        "In summary, our method achieves 31.8 dB, 32.1 dB, 30.9 dB, 34.0 dB, 33.7 dB, and 3.88x reach.\n"
    )
    res = pnc.check_narrative_texts([("main.tex", bloated_tex)])
    codes = {d["code"] for d in res["diagnostics"]}
    for exp in ("NARR-ABSTRACT-LEDGER", "NARR-INTRO-LEADERBOARD", "NARR-METHOD-RESULTS", "NARR-RESULTS-READBACK", "NARR-CONCLUSION-REPLAY"):
        assert exp in codes, (exp, codes)
    # Every diagnostic carries all 6 guided fields
    for d in res["diagnostics"]:
        for k in ("code", "severity", "observed", "move_to", "rewrite_move", "guardrail"):
            assert d.get(k), (k, d)
    assert res["parse_coverage"]["tables_indexed"] == 1

    # Empty string in narrative_checks_allow must NOT disable all checks!
    res_empty_allow = pnc.check_narrative_texts([("main.tex", bloated_tex)], cfg={"narrative_checks_allow": [""]})
    assert any(d["code"] == "NARR-ABSTRACT-LEDGER" for d in res_empty_allow["diagnostics"])


def test_anti_blog_tone_5_en_zh_groups_and_zero_fp_guardrails():
    # Positive catches across all 5 groups (EN & ZH)
    blog_en = (
        "\\section{Introduction}\n"
        "Let's pause and ask ourselves why depth hurts.\n\n"
        "Here's the catch: deeper layers degrade training loss.\n\n"
        "You might think deeper networks always win. Actually, training error rises.\n\n"
        "In a nutshell, as it turns out, skip connections fix optimization!\n\n"
        "Does depth help? Of course! Wait, why did training fail? You guessed it, vanishing gradients!\n"
    )
    hits_en = pnp.check_blog_tone(blog_en, rel="en.tex")
    groups_en = {h["observed"].split("]")[0].lstrip("[") for h in hits_en}
    assert groups_en == {"invite", "reveal", "reader", "recap", "dialogue"}, groups_en

    blog_zh = (
        "\\section{引言}\n"
        "你有没有想过，为什么更深的网络反而更难训练？\n\n"
        "答案就藏在我们的眼皮底下。\n\n"
        "你可能会认为加层一定更好。然而训练误差反而上升了。\n\n"
        "说白了，你猜怎么着，残差连接解决了退化！\n\n"
        "深度有用吗？当然！那为什么普通网络变差？你猜对了，优化困难！\n"
    )
    hits_zh = pnp.check_blog_tone(blog_zh, rel="zh.tex")
    groups_zh = {h["observed"].split("]")[0].lstrip("[") for h in hits_zh}
    assert groups_zh == {"invite", "reveal", "reader", "recap", "dialogue"}, groups_zh

    # Strict negative guardrails (MUST produce 0 hits!)
    clean_academic = (
        "\\section{Introduction}\n"
        "Can a deeper model recover the shallower mapping? "
        "Surprisingly, the training error increased under the matched schedule. "
        "We ask whether the two objectives admit the same minimizer. "
        "在相同训练预算下，增加深度是否仍能降低训练误差？ "
        "与预期相反，该约束下的误差增加。 "
        "A participant replied \"Here's the catch: I guessed it!\" in the survey transcript.\n"
        "\\begin{quote}Have you ever wondered why this works?\\end{quote}\n"
    )
    assert pnp.check_blog_tone(clean_academic, rel="clean.tex") == []


def test_multifile_rhythm_invariance_figure_roles_badges_echo_and_review_rubric():
    # Multi-file `\input{}` splitting cannot erase NARR-AI-SLOP-RHYTHM
    p1 = "\\section{Intro}\nIt is worth noting that this plays a crucial role in the realm of models.\n"
    p2 = "\\section{Method}\nExtensive experiments demonstrate it serves as a powerful method.\n"
    single = pnc.check_narrative_texts([("main.tex", p1 + "\n" + p2)])
    split = pnc.check_narrative_texts([("s1.tex", p1), ("s2.tex", p2)])
    assert any(w.startswith("NARR-AI-SLOP-RHYTHM") for w in single["warnings"])
    assert any(w.startswith("NARR-AI-SLOP-RHYTHM") for w in split["warnings"])

    # Figure narrative role, evaluative badge warning & caption-prose echo
    prose = (
        "\\begin{figure}\\caption{Across in-distribution planning and extreme shift benchmarks our update achieves "
        "86.7\\% and 61.9\\% and 83.3\\% over baselines.}\\label{fig:1}\\end{figure}\n"
        "In Section 4, across in-distribution planning and extreme shift benchmarks our update achieves "
        "86.7\\% and 61.9\\% and 83.3\\% over baselines.\n"
    )
    m_bad = {
        "figure_id": "fig1",
        "role": "invalid_role",
        "hook": {"statement": "contrast"},
        "badges": ["BEST", "=Oracle"],
        "headline_numbers": [{"label": "id", "metric": "update", "value": "86.7%"}],
    }
    sync = jfa.check_manifest_prose_sync(m_bad, prose)
    w_codes = {d["code"] for d in sync["diagnostics"]}
    assert {"MANIFEST_INVALID_ROLE", "FIG-EVALUATIVE-LABEL", "FIG-CAPTION-ECHO"} <= w_codes

    # Review rubric, venue calibration & 3-stage blind reconstruction prompt isolation
    for v, expected in (("ACL", "Limitations"), ("MLSys", "wall-clock"), ("CVPR", "visual"), ("Nature", "broad scientific")):
        assert expected.lower() in rrl.venue_tradition_clause(v).lower()
    sample_tex = (
        "\\title{Test}\\begin{abstract}Short abstract.\\end{abstract}\n"
        "\\section{Introduction}Intro text.\n\\section{Method}Method text.\n"
        "\\section{Experiments}SECRET_RESULT_99.9\n"
    )
    stages = rp.build_blind_reconstruction_prompts(sample_tex, venue="ICML")
    assert "SECRET_RESULT_99.9" not in stages["stage_a"]
    assert "SECRET_RESULT_99.9" not in stages["stage_b"]
    assert "SECRET_RESULT_99.9" in stages["stage_c"]
    cmp_prompt = rp.build_compare_prompt("A", "B", venue="ACL")
    assert "Evidence-placement tie-break" in cmp_prompt and "Limitations" in cmp_prompt


def test_sanitized_historical_obelisk_regressions():
    # Sanitized Chinese dense abstract (14 empirical scalars) -> NARR-ABSTRACT-LEDGER
    zh_abs = (
        "\\begin{abstract}"
        "将小裁剪块训练的视觉模型直推高分辨率整图可免滑窗接缝，跨越509×词元跃升时受困于暗边漂移。"
        "在128^2测试床上，逐像素归一化消除漂移，椭圆在不增键数下将跨度延展2.44×。"
        "在数据集A上，该归一化提升8.21个百分点；换为径向掩码使F1增0.92个百分点，切换连贯椭圆再增0.19个百分点至76.56\\%（234ms）。"
        "在数据集B上，连贯椭圆减少21\\%活跃块并降延迟2.9\\%–5.7\\%，融合核降延迟24.2\\%–34.2\\%（较对照降13.5\\%–20.7\\%）。"
        "\\end{abstract}\n"
    )
    r_zh_abs = pnc.check_narrative_texts([("zh_abs.tex", zh_abs)])
    assert any(d["code"] == "NARR-ABSTRACT-LEDGER" for d in r_zh_abs["diagnostics"])

    # Sanitized Chinese conclusion replaying abstract numbers -> NARR-CONCLUSION-REPLAY
    zh_concl = (
        "\\begin{abstract}双中心化指标揭示90\\%位移来自偏移，前向校准将误差削减62\\%并提速4×。\\end{abstract}\n"
        "\\section{讨论与结论}\n"
        "常用指标把90\\%平移记作进步并在环境D混入119\\%污染；前向校准将误差削减62\\%、提速4×，"
        "在环境C精度提升+105.4\\%、吞吐3.12x、误差降0.48。\n"
    )
    r_zh_c = pnc.check_narrative_texts([("zh_c.tex", zh_concl)])
    assert any(d["code"] == "NARR-CONCLUSION-REPLAY" for d in r_zh_c["diagnostics"])


def test_astra_track2_adversarial_counterexamples(tmp_path: Path):
    import json
    import subprocess

    # 1. 5-dim subscore preservation: low question_tension/evidence_validity MUST block READY_TO_FREEZE
    bad_ev_reviews = [
        {"ok": True, "persona": f"r{i}", "score_6": 5.8, "subscores": {"method": 6.0, "novelty": 6.0, "exposition": 6.0, "question_tension": 1.0, "evidence_validity": 1.0}}
        for i in range(3)
    ]
    t_ev = rp.build_triage(bad_ev_reviews, freeze=True, panel_complete=True)
    assert t_ev["decision_state"] == "EVIDENCE_BLOCKED"
    assert t_ev["recommended_track"] == "track1_method_upgrade"
    assert t_ev["scoreboard"]["evidence_validity"] == 1.0
    assert t_ev["scoreboard"]["question_tension"] == 1.0
    assert set(t_ev["subscores"].keys()) >= {"method", "novelty", "exposition", "question_tension", "evidence_validity"}

    bad_qt_reviews = [
        {"ok": True, "persona": f"r{i}", "score_6": 5.5, "subscores": {"method": 5.5, "novelty": 5.5, "exposition": 5.5, "question_tension": 2.0, "evidence_validity": 5.5}}
        for i in range(3)
    ]
    t_qt = rp.build_triage(bad_qt_reviews, freeze=True, panel_complete=True)
    assert t_qt["decision_state"] == "STRUCTURE_REVISION"
    assert t_qt["recommended_track"] == "track2_structural_refactor"

    # Missing question_tension or evidence_validity MUST block freeze (INCOMPLETE_PANEL, never READY_TO_FREEZE)
    missing_dim_reviews = [
        {"ok": True, "persona": f"r{i}", "score_6": 6.0, "ai_slop_risk": "low", "subscores": {"method": 6.0, "novelty": 6.0, "exposition": 6.0}}
        for i in range(3)
    ]
    t_miss = rp.build_triage(missing_dim_reviews, freeze=True, panel_complete=True)
    assert t_miss["decision_state"] == "INCOMPLETE_PANEL"

    # 1 reviewer omitting ai_slop_risk MUST NOT freeze; all 5 dims + all low ai_slop_risk freezes cleanly
    partial_ai_reviews = [
        {"ok": True, "persona": "r1", "score_6": 5.2, "ai_slop_risk": "low", "subscores": {"method": 5.2, "novelty": 5.2, "exposition": 5.2, "question_tension": 5.2, "evidence_validity": 5.2}},
        {"ok": True, "persona": "r2", "score_6": 5.2, "subscores": {"method": 5.2, "novelty": 5.2, "exposition": 5.2, "question_tension": 5.2, "evidence_validity": 5.2}},
    ]
    assert rp.build_triage(partial_ai_reviews, freeze=True, panel_complete=True)["decision_state"] != "READY_TO_FREEZE"
    partial_ai_reviews[1]["ai_slop_risk"] = "low"
    assert rp.build_triage(partial_ai_reviews, freeze=True, panel_complete=True)["decision_state"] == "READY_TO_FREEZE"

    # 2. Blind reconstruction: handles \subsection {Main Results}, \subsubsection{Main Results}, optional LaTeX title / Markdown / plain headings; Stage A/B cwd MUST contain zero manuscript files
    for tricky_tex in (
        "\\begin{abstract}Short.\\end{abstract}\\section{Introduction}Gap.\n\\section{Method}Core.\\subsection {Main Results}SECRET_SUBSEC_99.9\n\\section{Ablation}More.\n",
        "\\begin{abstract}Short.\\end{abstract}\\section{Introduction}Gap.\n\\section{Method}Core.\\subsubsection{Main Results}SECRET_SUBSEC_99.9\n\\section{Ablation}More.\n",
    ):
        st_sub = rrl.build_blind_reconstruction_prompts(tricky_tex)
        assert st_sub["blind_status"] == "isolated" and "SECRET_SUBSEC_99.9" not in st_sub["stage_b"]

    opt_tex = (
        "\\begin{abstract}Short.\\end{abstract}\\section[Intro]{Introduction}Gap.\n"
        "\\section[Meth]{Method}Core.\\section[Res]{Main Results}SECRET_RESULT_99.9\n"
    )
    st_opt = rrl.build_blind_reconstruction_prompts(opt_tex)
    assert st_opt["blind_status"] == "isolated"
    assert "SECRET_RESULT_99.9" not in st_opt["stage_a"] and "SECRET_RESULT_99.9" not in st_opt["stage_b"]
    assert "SECRET_RESULT_99.9" in st_opt["stage_c"]

    md_doc = "# Abstract\nShort.\n## Introduction\nGap.\n## Method\nCore.\n## Experiments\nSECRET_RESULT_99.9\n"
    st_md = rrl.build_blind_reconstruction_prompts(md_doc)
    assert st_md["blind_status"] == "isolated" and "SECRET_RESULT_99.9" not in st_md["stage_a"] and "SECRET_RESULT_99.9" not in st_md["stage_b"]

    plain_doc = "Title\nAbstract text.\n1. Introduction\nGap.\n2. Method\nCore.\n3. Main Results\nSECRET_RESULT_99.9\n"
    st_pl = rrl.build_blind_reconstruction_prompts(plain_doc)
    assert st_pl["blind_status"] == "isolated" and "SECRET_RESULT_99.9" not in st_pl["stage_b"]

    unseg = "Just one flat blob of text with SECRET_RESULT_99.9 and no section headers at all."
    st_unseg = rrl.build_blind_reconstruction_prompts(unseg)
    assert st_unseg["blind_status"] == "not_blind" and st_unseg["stage_a"] == "" and st_unseg["stage_b"] == ""

    paper_f = tmp_path / "blind_paper.tex"
    paper_f.write_text(opt_tex, encoding="utf-8")
    seen_prompts: list[str] = []
    seen_cwd_files: list[list[str]] = []

    def _fake_runner(cmd, **kw):
        prompt = str(kw.get("input") or "")
        cwd = Path(kw["cwd"]) if kw.get("cwd") else None
        seen_prompts.append(prompt)
        seen_cwd_files.append(sorted(p.name for p in cwd.iterdir()) if (cwd and cwd.is_dir()) else [])
        if "Stage A (First-Read Reconstruction)" in prompt:
            out = json.dumps({"reader_question": "Q", "claimed_gap": "G", "expected_method_property": "P"})
        elif "Stage B (Independent Prediction)" in prompt:
            out = json.dumps({"reconstructed_mechanism": "M", "expected_failure_mode": "F", "predicted_ablation": "A"})
        else:
            out = json.dumps({
                "score_6": 5.0, "confidence_5": 4,
                "subscores": {"method": 5.0, "novelty": 5.0, "exposition": 5.0, "question_tension": 5.0, "evidence_validity": 5.0},
                "summary": "ok", "strengths": ["s"], "weaknesses": [],
            })
        return subprocess.CompletedProcess(cmd, 0, out, "")

    panel_res = rp.run_panel(paper_f, out_dir=tmp_path / "out", runner=_fake_runner, blind_reconstruct=True)
    assert panel_res["blind_reconstruction"]["blind_status"] == "isolated"
    assert len(seen_prompts) == 3
    assert seen_cwd_files[0] == [] and seen_cwd_files[1] == []
    assert "SECRET_RESULT_99.9" not in seen_prompts[0] and "SECRET_RESULT_99.9" not in seen_prompts[1]
    assert "SECRET_RESULT_99.9" in seen_prompts[2]
    assert rp.main([str(paper_f), "--out-dir", str(tmp_path / "cli_out"), "--blind-reconstruct", "--dry-run"]) == 0

    # 3. Display math in Abstract MUST NOT hide empirical scorecard numbers
    math_ledger = (
        "\\begin{abstract}Our model improves accuracy across benchmarks:\n"
        "\\[31.8\\text{ dB}, 32.1\\text{ dB}, 30.9\\text{ dB}, 34.0\\text{ dB}, 33.7\\text{ dB}, "
        "0.942, 0.951, +0.62\\text{ dB}, +0.45\\text{ dB}, 3.88\\times, 1.24\\times.\\]\n\\end{abstract}\n"
    )
    r_math = pnc.check_narrative_texts([("math_abs.tex", math_ledger)])
    assert any(d["code"] == "NARR-ABSTRACT-LEDGER" for d in r_math["diagnostics"])

    # 4. Abstract split across \input{} via check_paper_dir MUST still trigger NARR-ABSTRACT-LEDGER
    dir_tex = tmp_path / "split_paper"
    dir_tex.mkdir()
    (dir_tex / "abs1.tex").write_text("Our method hits 31.8 dB, 32.1 dB, 30.9 dB, 34.0 dB, 33.7 dB ", encoding="utf-8")
    (dir_tex / "abs2.tex").write_text("and 0.942 SSIM, 0.951 SSIM, +0.62 dB, +0.45 dB, 3.88x reach.\n", encoding="utf-8")
    (dir_tex / "main.tex").write_text("\\begin{abstract}\\input{abs1}\\input{abs2}\\end{abstract}\n", encoding="utf-8")
    r_dir = pnc.check_paper_dir(dir_tex)
    assert any(d["code"] == "NARR-ABSTRACT-LEDGER" for d in r_dir["diagnostics"])

    # 5. Figure audit: neutral `best-of-5` / `Best linear unbiased estimator` -> 0 FIG-EVALUATIVE-LABEL; table-only numbers -> 0 FIG-CAPTION-ECHO
    table_only_prose = (
        "\\begin{figure}\\caption{Overview of accuracy across benchmarks (86.7\\%, 61.9\\%, 83.3\\%).}\\label{fig:1}\\end{figure}\n"
        "\\begin{table}\\begin{tabular}{ccc}86.7\\% & 61.9\\% & 83.3\\%\\end{tabular}\\end{table}\n"
        "Section 4 analyzes why manifold alignment reduces variance under shift.\n"
    )
    m_clean = {
        "figure_id": "fig1",
        "role": "evidence",
        "hook": {"statement": "manifold alignment"},
        "badges": ["best-of-5 sampling", "Best linear unbiased estimator"],
        "headline_numbers": [{"label": "id", "metric": "accuracy", "value": "86.7%"}],
    }
    sync_clean = jfa.check_manifest_prose_sync(m_clean, table_only_prose)
    clean_codes = {d["code"] for d in sync_clean["diagnostics"]}
    assert "MANIFEST_INVALID_ROLE" not in clean_codes
    assert "FIG-EVALUATIVE-LABEL" not in clean_codes
    assert "FIG-CAPTION-ECHO" not in clean_codes


def test_scientific_figure_craft_and_bilingual_collapsible_html(tmp_path: Path):
    import audit_figure_taste as aft
    import bilingual_html as bh

    # 1. Native SVG fill-opacity / stroke-opacity, CSS comments, CSS vars & `box-shadow: none` allowed; HTML CSS `opacity: .5`, `50%`, `5e-1`, `box-shadow` blocked
    ok_svg_html = (
        '<html><style>@page{size:17cm 8cm;} /* box-shadow: 0 2px #000; opacity: 0.5; */ :root{--card-box-shadow: 0 2px #000;} '
        '.card{box-shadow: none; filter: none; opacity: 100%;} path.mesh{fill-opacity:.35;stroke-opacity:50%;}</style>'
        '<body><svg viewBox="0 0 480 220"><path class="mesh" d="M0 0 L10 10"/></svg></body></html>'
    )
    _, st_ok = aft._parse_html_nodes(ok_svg_html)
    assert st_ok["has_raster_css"] is False

    for bad_css in (
        '<html><style>.card{opacity:.5;}</style><body><svg viewBox="0 0 100 100"></svg></body></html>',
        '<html><style>.card{opacity: 50%;}</style><body><svg viewBox="0 0 100 100"></svg></body></html>',
        '<html><style>.card{opacity: 5e-1;}</style><body><svg viewBox="0 0 100 100"></svg></body></html>',
        '<html><style>.card{box-shadow:0 2px 6px #000;}</style><body><svg viewBox="0 0 100 100"></svg></body></html>',
    ):
        _, st_bad = aft._parse_html_nodes(bad_css)
        assert st_bad["has_raster_css"] is True, bad_css

    # 2. Figure 1 hero anchor dominance: equal-weight 3-panel dashboard triggers FIG-NO-HERO-ANCHOR; 55/23/22 golden split passes
    m_flat = {
        "figure_id": "fig1", "role": "evidence", "hook": {"statement": "manifold"},
        "panels": [{"id": "a", "area_share": 0.34, "intro_lines": 4}, {"id": "b", "area_share": 0.33, "intro_lines": 4}, {"id": "c", "area_share": 0.33, "intro_lines": 4}],
    }
    assert any(d["code"] == "FIG-NO-HERO-ANCHOR" for d in jfa.check_manifest_prose_sync(m_flat, "Intro.")["diagnostics"])
    m_hero = {
        "figure_id": "fig1", "role": "evidence", "hook": {"statement": "manifold"},
        "panels": [{"id": "a", "area_share": 0.55, "intro_lines": 5}, {"id": "b", "area_share": 0.23, "intro_lines": 3}, {"id": "c", "area_share": 0.22, "intro_lines": 3}],
    }
    assert not any(d["code"] == "FIG-NO-HERO-ANCHOR" for d in jfa.check_manifest_prose_sync(m_hero, "Intro.")["diagnostics"])

    # 3. PDF-layout-faithful bilingual ZH+EN collapsible HTML builder
    pdir = tmp_path / "bilingual_paper"
    pdir.mkdir()
    # Tiny valid 1x1 PNG
    png_bytes = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
        b"\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    (pdir / "fig1.png").write_bytes(png_bytes)
    (pdir / "main_zh.tex").write_text(
        "\\title{流形上的稳定更新}\\author{测试作者}\\begin{document}\n"
        "\\begin{abstract}我们在低维流形上约束状态更新，减少测试期漂移。\\end{abstract}\n"
        "\\section{引言}\n现有模型在分布外输入下偏离物理流形。\n\n"
        "\\begin{figure*}\\includegraphics{fig1}\\caption{三维流形上的投影轨迹。}\\end{figure*}\n"
        "\\begin{table}\\caption{主要对照结果。}\\begin{tabular}{lc}\\toprule 方法 & 精度\\\\\\midrule 基线 & 64.0\\%\\\\ 本方法 & 85.3\\%\\\\\\bottomrule\\end{tabular}\\end{table}\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    (pdir / "main_en.tex").write_text(
        "\\title{Stable Updates on Manifolds}\\author{Test Author}\\begin{document}\n"
        "\\begin{abstract}We restrict state updates to a low-dimensional manifold to cut test-time drift.\\end{abstract}\n"
        "\\section{Introduction}\nExisting models drift off the physical manifold under shifted inputs.\n\n"
        "\\begin{figure*}\\includegraphics{fig1}\\caption{Projected trajectories on the 3D manifold.}\\end{figure*}\n"
        "\\begin{table}\\caption{Main comparison results.}\\begin{tabular}{lc}\\toprule Method & Acc\\\\\\midrule Base & 64.0\\%\\\\ Ours & 85.3\\%\\\\\\bottomrule\\end{tabular}\\end{table}\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    rc = bh.main([str(pdir), "--json"])
    assert rc == 0
    out_html = (pdir / "paper_bilingual_zh_en.html").read_text(encoding="utf-8")
    assert 'class="paper-body two-col"' in out_html
    assert '<details class="en-fold">' in out_html
    assert "Existing models drift off the physical manifold" in out_html
    assert "Projected trajectories on the 3D manifold." in out_html
    assert "data:image/png;base64," in out_html
    assert '<table class="booktabs">' in out_html
    assert "展开全部英文" in out_html and "切换单栏精读" in out_html
    assert "\x08" not in out_html and "fallbackRenderMath" in out_html
    # Verify extracted inline <script> parses cleanly in V8 (node --check) if node is available
    import re as _re, shutil as _shutil, subprocess as _sp
    m_js = _re.search(r"<script>([\s\S]*?)</script>", out_html)
    assert m_js and r"[^$\n]+" in m_js.group(1)
    if _shutil.which("node"):
        js_f = tmp_path / "check_inline.js"
        js_f.write_text(m_js.group(1), encoding="utf-8")
        chk = _sp.run(["node", "--check", str(js_f)], capture_output=True, text=True)
        assert chk.returncode == 0, chk.stderr


def test_oneshot_brief_cross_checker_dedup_hero_lock_and_single_source_bilingual(tmp_path: Path):
    import json
    import bilingual_html as bh
    import section_brief as sb

    # 1. Pre-write One-Shot Section Craft Cards (`rds brief`)
    for sec in ("abstract", "intro", "method", "experiments", "conclusion", "figure1", "all"):
        b = sb.build_brief(sec, venue="icml")
        assert b["cards"]
        md = sb.format_brief_markdown(b)
        assert "Pre-AI anchor" in md and "LLM anti-pattern" in md
    assert sb.main(["abstract", "--venue", "acl", "--json"]) == 0

    # 2. Cross-checker single-voice diagnostic deduplication
    narr_d = [
        pnp.make_diagnostic("NARR-AI-SLOP-VOCAB", "warning", "delve"),
        pnp.make_diagnostic("NARR-AI-SLOP-RHYTHM", "warning", "rhythm"),
    ]
    plain_f = [
        {"code": "RHET-AI-VOCAB", "severity": "warn", "line": 3, "prefer": "replace buzzword", "rewrite": "Replace buzzword with exact verb.", "samples": [{"snippet": "delve"}]},
        {"code": "RHYTHM-SYMMETRY-CRUTCH", "severity": "warn", "line": 4, "prefer": "break symmetry", "rewrite": "Break repetitive antithesis seesaws.", "samples": [{"snippet": "Rather than"}]},
    ]
    merged = pnp.dedupe_cross_checker_diagnostics(narr_d, plain_f)
    assert len(merged) == 2
    assert set(merged[0]["merged_codes"]) == {"NARR-AI-SLOP-VOCAB", "RHET-AI-VOCAB"}
    assert set(merged[1]["merged_codes"]) == {"NARR-AI-SLOP-RHYTHM", "RHYTHM-SYMMETRY-CRUTCH"}

    # 3. Cross-version hero_medium lock blocks silent 3d_manifold -> 2d_curves downgrade
    prev_m = {"figure_id": "fig1", "role": "evidence", "hero_medium": "3d_manifold", "hook": {"statement": "dome"}}
    flat_m = {"figure_id": "fig1", "role": "evidence", "hero_medium": "2d_curves", "hook": {"statement": "dome"}}
    res_down = jfa.check_manifest_prose_sync(flat_m, "Intro.", prev_manifest=prev_m)
    assert res_down["ok"] is False and any("FIG-HERO-MEDIUM-DOWNGRADE" in e for e in res_down["errors"])
    keep_m = {"figure_id": "fig1", "role": "evidence", "hero_medium": "3d_manifold", "locked_hero_medium": "3d_manifold", "hook": {"statement": "dome"}}
    assert jfa.check_manifest_prose_sync(keep_m, "Intro.")["ok"] is True

    # 4. Single-Source EN -> SHA-1 zh_cache.json + .bib author-year + \newcommand expansion + partial invalidation on edit
    sdir = tmp_path / "single_src"
    sdir.mkdir()
    (sdir / "refs.bib").write_text(
        "@inproceedings{he2016resnet,\n  author={He, Kaiming and Zhang, Xiangyu and Ren, Shaoqing and Sun, Jian},\n  title={Deep Residual Learning},\n  year={2016}\n}\n",
        encoding="utf-8",
    )
    en_tex = sdir / "main.tex"
    en_tex.write_text(
        "\\documentclass{article}\n\\newcommand{\\ours}{Method-X}\n\\begin{document}\n"
        "\\title{Geometry of \\ours}\n"
        "\\begin{abstract}We project latent states via \\ours~\\cite{he2016resnet}.\\end{abstract}\n"
        "\\section{Introduction}\nFirst paragraph stays unchanged.\n\nSecond paragraph will be edited.\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    pend_f = sdir / "pending.json"
    assert bh.main([str(sdir), "--export-pending", str(pend_f)]) == 0
    pend = json.loads(pend_f.read_text(encoding="utf-8"))
    assert pend["pending_count"] >= 4
    trans = {u["hash"]: f"中文译文({u['kind']}): {u['en']}" for u in pend["pending"]}
    tr_f = sdir / "zh_batch.json"
    tr_f.write_text(json.dumps(trans, ensure_ascii=False), encoding="utf-8")
    assert bh.main([str(sdir), "--apply-zh", str(tr_f), "--json"]) == 0
    h1 = (sdir / "paper_bilingual_zh_en.html").read_text(encoding="utf-8")
    assert "(He et al., 2016)" in h1 and "Method-X" in h1 and "待补中文" not in h1

    # Edit ONLY paragraph 2 -> paragraph 1 stays translated (0 drift), ONLY paragraph 2 becomes pending!
    en_tex.write_text(en_tex.read_text(encoding="utf-8").replace("Second paragraph will be edited.", "Second paragraph was revised cleanly."), encoding="utf-8")
    pend2_f = sdir / "pending2.json"
    assert bh.main([str(sdir), "--export-pending", str(pend2_f)]) == 0
    pend2 = json.loads(pend2_f.read_text(encoding="utf-8"))
    assert pend2["pending_count"] == 1 and "revised cleanly" in pend2["pending"][0]["en"]
