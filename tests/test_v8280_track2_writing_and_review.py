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

    # 2. Cross-checker single-voice diagnostic deduplication (merges true duplicates; preserves disjoint lines/tokens/sub-defects)
    narr_d = [
        pnp.make_diagnostic("NARR-AI-SLOP-VOCAB", "warning", "delve"),
        pnp.make_diagnostic("NARR-AI-SLOP-RHYTHM", "warning", "repetitive symmetry crutch: Rather than"),
    ]
    plain_f = [
        {"code": "RHET-AI-VOCAB", "severity": "warn", "line": 3, "prefer": "replace buzzword", "rewrite": "Replace buzzword with exact verb.", "samples": [{"snippet": "delve"}]},
        {"code": "RHYTHM-SYMMETRY-CRUTCH", "severity": "warn", "line": 4, "prefer": "break symmetry", "rewrite": "Break repetitive antithesis seesaws.", "samples": [{"snippet": "Rather than"}]},
    ]
    merged = pnp.dedupe_cross_checker_diagnostics(narr_d, plain_f)
    assert len(merged) == 2
    assert set(merged[0]["merged_codes"]) == {"NARR-AI-SLOP-VOCAB", "RHET-AI-VOCAB"}
    assert set(merged[1]["merged_codes"]) == {"NARR-AI-SLOP-RHYTHM", "RHYTHM-SYMMETRY-CRUTCH"}

    # 2b. Disjoint-line, same-line-different-token, distinct-rhythm, and cross-line abstract findings MUST stay separate; paper_gate wires both checkers
    same_line_diff_tok = [
        {"code": "RHET-AI-VOCAB", "severity": "warn", "line": 3, "prefer": "replace buzzword", "rewrite": "Replace delve.", "samples": [{"snippet": "delve"}]},
        {"code": "RHET-AI-VOCAB", "severity": "warn", "line": 3, "prefer": "replace buzzword", "rewrite": "Replace tapestry.", "samples": [{"snippet": "tapestry"}]},
    ]
    assert len(pnp.dedupe_cross_checker_diagnostics([], same_line_diff_tok)) == 2
    assert len(pnp.dedupe_cross_checker_diagnostics([pnp.make_diagnostic("NARR-AI-SLOP-VOCAB", "warning", "avoid delve", location="line:3")], [{"code": "RHET-AI-VOCAB", "severity": "warn", "line": 3, "prefer": "avoid leverage", "rewrite": "Replace leverage."}])) == 2
    assert len(pnp.dedupe_cross_checker_diagnostics([pnp.make_diagnostic("NARR-AI-SLOP-VOCAB", "warning", "tapestry")], [same_line_diff_tok[0]])) == 2
    assert len(pnp.dedupe_cross_checker_diagnostics([pnp.make_diagnostic("NARR-AI-SLOP-RHYTHM", "warning", "7 em-dashes")], [plain_f[1]])) == 2
    assert len(pnp.dedupe_cross_checker_diagnostics([
        pnp.make_diagnostic("NARR-ABSTRACT-LEDGER", "warning", "12 scalars", location="line:5"),
        pnp.make_diagnostic("NARR-ABS-NUMWALL", "warning", "12 scalars", location="line:20"),
    ])) == 2
    import paper_gate as pg
    gate_rep = pg.Report()
    gate_txt = "\\section{Intro}\nWe delve into manifold drift, and it is slightly lower yet competitive.\n"
    gate_src = pg.Src(rel="m.tex", path=tmp_path / "m.tex", text=gate_txt, orig=gate_txt)
    pg.check_prose_and_leaks([gate_src], {}, gate_rep, allow_sorry=True)
    assert any("RHET-EVASIVE-SPIN" in w for w in gate_rep.warnings), gate_rep.warnings
    assert sum(1 for w in gate_rep.warnings if ("NARR-AI-SLOP-VOCAB" in w or "RHET-AI-VOCAB" in w)) == 1, gate_rep.warnings

    # 3. Cross-version hero_medium lock blocks silent 3d_manifold -> 2d_curves downgrade even if current manifest overrides expected_hero_medium
    prev_m = {"figure_id": "fig1", "role": "evidence", "hero_medium": "3d_manifold", "hook": {"statement": "dome"}}
    flat_m = {"figure_id": "fig1", "role": "evidence", "hero_medium": "2d_curves", "expected_hero_medium": "2d_curves", "hook": {"statement": "dome"}}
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

    # Edit macro (\ours) or refs.bib (year 2016 -> 2024) -> ONLY affected blocks become pending (no stale ZH cache!)
    (sdir / "refs.bib").write_text(
        "@inproceedings{he2016resnet,\n  author={He, Kaiming and Zhang, Xiangyu and Ren, Shaoqing and Sun, Jian},\n  title={Deep Residual Learning},\n  year={2024}\n}\n",
        encoding="utf-8",
    )
    pend_bib_f = sdir / "pending_bib.json"
    assert bh.main([str(sdir), "--export-pending", str(pend_bib_f)]) == 0
    pend_bib = json.loads(pend_bib_f.read_text(encoding="utf-8"))
    assert any(u["kind"] == "abstract" for u in pend_bib["pending"]), pend_bib
    assert not any("First paragraph stays unchanged" in u["en"] for u in pend_bib["pending"])

    en_tex.write_text(en_tex.read_text(encoding="utf-8").replace("\\newcommand{\\ours}{Method-X}", "\\newcommand{\\ours}{Method-Y}"), encoding="utf-8")
    pend_mac_f = sdir / "pending_mac.json"
    assert bh.main([str(sdir), "--export-pending", str(pend_mac_f)]) == 0
    pend_mac = json.loads(pend_mac_f.read_text(encoding="utf-8"))
    assert any(u["kind"] == "title" and "Method-Y" in u["en"] for u in pend_mac["pending"]), pend_mac

    # 5. 3D occlusion guards (AST gate blocks comment/string/unused-import/uncalled-def bypasses; pixel gate catches opaque top/bot + 0% FP on vertical gradient)
    import audit_figure_taste as aft
    for idx, bypass_code in enumerate([
        "from mpl_nature_style import style_3d_manifold_axes\nax = fig.add_subplot(111, projection='3d')\nax.plot_surface(U, V, Z)\n",
        "ax = fig.add_subplot(111, projection='3d')\nax.plot_surface(U, V, Z)  # computed_zorder=False\n",
        "ax = fig.add_subplot(111, projection='3d')\nnote = 'style_3d_manifold_axes(ax)'\nax.plot_surface(U, V, Z)\n",
        "def style_3d_manifold_axes(ax):\n    ax.computed_zorder = False\nax = fig.add_subplot(111, projection='3d')\nax.plot_surface(U, V, Z)\n",
        "ax = fig.add_subplot(111, projection='3d')\nif False:\n    ax.computed_zorder = False\nax.plot_surface(U, V, Z)\n",
    ]):
        bp = tmp_path / f"bad3d_{idx}.py"
        bp.write_text(bypass_code, encoding="utf-8")
        src_iss = aft._detect_source_quality_issues(bp, [])
        assert any("mplot3d_zorder_occlusion" in x for x in src_iss), (idx, src_iss)
    good3d_py = tmp_path / "good3d.py"
    good3d_py.write_text("ax = fig.add_subplot(111, projection='3d')\nstyle_3d_manifold_axes(ax)\nax.plot_surface(U, V, Z, zorder=1)\n", encoding="utf-8")
    assert not any("mplot3d_zorder_occlusion" in x for x in aft._detect_source_quality_issues(good3d_py, []))

    # 4-direction translucent + opaque top/bottom/left black occlusion vs lowercase steep vertical gradient (0% FP)
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np
    from matplotlib.patches import Rectangle
    from PIL import Image
    for mode, should_flag in (
        ("top_buried", True), ("bottom_buried", True), ("left_buried", True), ("right_buried", True),
        ("top_black", True), ("bottom_black", True), ("bottom_black_16pt_tight", True), ("left_black", True),
        ("clean_h_grad", False), ("clean_v_grad", False), ("clean_v_grad_lower", False), ("clean_straddle", False), ("clean_tight_bar", False),
    ):
        fig_t, ax_t = plt.subplots(figsize=(3.0, 1.4), dpi=180)
        ax_t.set_xlim(0, 1); ax_t.set_ylim(0, 1); ax_t.axis("off")
        if mode == "clean_h_grad":
            grad = np.linspace(0.35, 0.98, 120)[None, :]
            ax_t.imshow(np.repeat(grad, 40, axis=0), cmap="Blues_r", vmin=0.0, vmax=1.0, extent=[0.05, 0.95, 0.2, 0.8], aspect="auto", zorder=1)
            ax_t.text(0.5, 0.5, "Crisp Label", ha="center", va="center", fontsize=12, fontweight="bold", color="#000000", zorder=10)
        elif mode == "clean_v_grad":
            grad = np.linspace(0.35, 0.98, 60)[:, None]
            ax_t.imshow(np.repeat(grad, 120, axis=1), cmap="Blues_r", vmin=0.0, vmax=1.0, extent=[0.05, 0.95, 0.2, 0.8], aspect="auto", zorder=1)
            ax_t.text(0.5, 0.5, "Crisp Label", ha="center", va="center", fontsize=12, fontweight="bold", color="#000000", zorder=10)
        elif mode == "clean_v_grad_lower":
            grad = np.linspace(0.22, 1.0, 80)[:, None]
            ax_t.imshow(np.repeat(grad, 120, axis=1), cmap="gray", vmin=0.0, vmax=1.0, extent=[0.05, 0.95, 0.25, 0.75], aspect="auto", zorder=1)
            ax_t.text(0.5, 0.5, "minimum", ha="center", va="center", fontsize=16, fontfamily="serif", color="#000000", zorder=10)
        elif mode == "clean_straddle":
            ax_t.add_patch(Rectangle((0.05, 0.20), 0.45, 0.60, facecolor="#5DADE2", alpha=1.0, edgecolor="none", zorder=1))
            ax_t.text(0.5, 0.5, "Crisp Label", ha="center", va="center", fontsize=12, color="#000000", zorder=10)
        elif mode == "clean_tight_bar":
            ax_t.add_patch(Rectangle((0.20, 0.10), 0.60, 0.30, facecolor="#1f5a8f", alpha=1.0, edgecolor="none", zorder=1))
            ax_t.text(0.5, 0.5, "85.3%", ha="center", va="center", fontsize=12, color="#000000", zorder=10)
        elif mode == "top_buried":
            ax_t.text(0.5, 0.5, "Top Buried", ha="center", va="center", fontsize=12, fontweight="bold", color="#111111", zorder=1)
            ax_t.add_patch(Rectangle((0.1, 0.50), 0.8, 0.35, facecolor="#5DADE2", alpha=0.68, edgecolor="none", zorder=5))
        elif mode == "bottom_buried":
            ax_t.text(0.5, 0.5, "Bottom Buried", ha="center", va="center", fontsize=12, fontweight="bold", color="#111111", zorder=1)
            ax_t.add_patch(Rectangle((0.1, 0.15), 0.8, 0.35, facecolor="#5DADE2", alpha=0.68, edgecolor="none", zorder=5))
        elif mode == "left_buried":
            ax_t.text(0.5, 0.5, "Left Buried", ha="center", va="center", fontsize=12, fontweight="bold", color="#111111", zorder=1)
            ax_t.add_patch(Rectangle((0.1, 0.20), 0.40, 0.60, facecolor="#5DADE2", alpha=0.68, edgecolor="none", zorder=5))
        elif mode == "right_buried":
            ax_t.text(0.5, 0.5, "Right Buried", ha="center", va="center", fontsize=12, fontweight="bold", color="#111111", zorder=1)
            ax_t.add_patch(Rectangle((0.50, 0.20), 0.40, 0.60, facecolor="#5DADE2", alpha=0.68, edgecolor="none", zorder=5))
        elif mode == "top_black":
            ax_t.text(0.5, 0.5, "Opaque Top", ha="center", va="center", fontsize=12, fontweight="bold", color="#111111", zorder=1)
            ax_t.add_patch(Rectangle((0.05, 0.50), 0.90, 0.40, facecolor="#050505", alpha=1.0, edgecolor="none", zorder=5))
        elif mode == "bottom_black":
            ax_t.text(0.5, 0.5, "Opaque Bot", ha="center", va="center", fontsize=12, fontweight="bold", color="#111111", zorder=1)
            ax_t.add_patch(Rectangle((0.05, 0.10), 0.90, 0.40, facecolor="#050505", alpha=1.0, edgecolor="none", zorder=5))
        elif mode == "bottom_black_16pt_tight":
            ax_t.text(0.5, 0.5, "minimum", ha="center", va="center", fontsize=16, color="#111111", zorder=1)
            ax_t.add_patch(Rectangle((0.25, 0.40), 0.50, 0.13, facecolor="#000000", alpha=1.0, edgecolor="none", zorder=5))
        else:
            ax_t.text(0.5, 0.5, "Dark Cover", ha="center", va="center", fontsize=12, fontweight="bold", color="#111111", zorder=1)
            ax_t.add_patch(Rectangle((0.1, 0.20), 0.40, 0.60, facecolor="#141414", alpha=1.0, edgecolor="none", zorder=5))
        p_pdf, p_png = tmp_path / f"{mode}.pdf", tmp_path / f"{mode}.png"
        fig_t.savefig(p_pdf, bbox_inches="tight", pad_inches=0.05)
        fig_t.savefig(p_png, dpi=180, bbox_inches="tight", pad_inches=0.05)
        plt.close(fig_t)
        arr_t = np.asarray(Image.open(p_png).convert("RGB"))
        occ = aft._detect_pdf_text_occlusion(p_pdf, arr_t)
        assert bool(occ) is should_flag, f"{mode}: {occ}"

    # Verify 0% FP on 1px-gap non-overlapping bar above/below "85.3%" at both 180 & 300 DPI
    for dpi in (180, 300):
        fig_r, ax_r = plt.subplots(figsize=(3.0, 1.4), dpi=dpi)
        ax_r.set_xlim(0, 1); ax_r.set_ylim(0, 1); ax_r.axis("off")
        ax_r.text(0.5, 0.5, "85.3%", ha="center", va="center", fontsize=12, color="#000000", zorder=1)
        rp = tmp_path / f"ref_gap_{dpi}.png"; fig_r.savefig(rp, dpi=dpi)
        al = (0.2126 * np.asarray(Image.open(rp).convert("RGB"))[:, :, 0] + 0.7152 * np.asarray(Image.open(rp).convert("RGB"))[:, :, 1] + 0.0722 * np.asarray(Image.open(rp).convert("RGB"))[:, :, 2]) / 255.0
        iy = np.flatnonzero(al.min(axis=1) < 0.5)
        inv = ax_r.transData.inverted()
        _, dy_bot = inv.transform((0, al.shape[0] - 1 - int(iy[-1])))
        _, dy_top = inv.transform((0, al.shape[0] - 1 - int(iy[0])))
        px_d = inv.transform((0, 1))[1] - inv.transform((0, 0))[1]
        plt.close(fig_r)
        for side in ("below", "above"):
            fig_g, ax_g = plt.subplots(figsize=(3.0, 1.4), dpi=dpi)
            ax_g.set_xlim(0, 1); ax_g.set_ylim(0, 1); ax_g.axis("off")
            ax_g.text(0.5, 0.5, "85.3%", ha="center", va="center", fontsize=12, color="#000000", zorder=1)
            ye = (dy_bot - 1.6 * px_d) if side == "below" else (dy_top + 1.6 * px_d)
            ax_g.add_patch(Rectangle((0.2, ye - (0.25 if side == "below" else 0.0)), 0.6, 0.25, facecolor="#1f5a8f", alpha=1.0, edgecolor="none", zorder=5))
            gp_pdf, gp_png = tmp_path / f"gap1_{dpi}_{side}.pdf", tmp_path / f"gap1_{dpi}_{side}.png"
            fig_g.savefig(gp_pdf); fig_g.savefig(gp_png, dpi=dpi); plt.close(fig_g)
            assert aft._detect_pdf_text_occlusion(gp_pdf, np.asarray(Image.open(gp_png).convert("RGB"))) == [], (dpi, side)

    # Verify 0% FP on clean white-on-black / white-on-navy inverted-polarity labels AND catch native PDF Times-Roman bottom 70%
    import fitz as _fitz
    for fn, bgc in (("helv", (0, 0, 0)), ("tiro", (0.12, 0.35, 0.56))):
        d_inv = _fitz.open(); p_inv = d_inv.new_page(width=200, height=80)
        p_inv.draw_rect(_fitz.Rect(10, 10, 190, 70), color=None, fill=bgc)
        p_inv.insert_text((40, 50), "White Label 85%", fontname=fn, fontsize=14, color=(1, 1, 1))
        ipdf = tmp_path / f"inv_{fn}.pdf"; d_inv.save(str(ipdf))
        ipix = p_inv.get_pixmap(dpi=180)
        iarr = np.frombuffer(ipix.samples, dtype=np.uint8).reshape(ipix.height, ipix.width, ipix.n)[:, :, :3]
        d_inv.close()
        assert aft._detect_pdf_text_occlusion(ipdf, iarr) == [], fn

    d_ref = _fitz.open(); p_ref = d_ref.new_page(width=200, height=80)
    p_ref.insert_text((40, 50), "minimum", fontname="tiro", fontsize=16, color=(0, 0, 0))
    rpix = p_ref.get_pixmap(dpi=180)
    rarr = np.frombuffer(rpix.samples, dtype=np.uint8).reshape(rpix.height, rpix.width, rpix.n)[:, :, :3]
    rlum = (0.2126 * rarr[:, :, 0] + 0.7152 * rarr[:, :, 1] + 0.0722 * rarr[:, :, 2]) / 255.0
    riy = np.flatnonzero(rlum.min(axis=1) < 0.5); rix = np.flatnonzero(rlum.min(axis=0) < 0.5)
    rsx, rsy = rpix.width / 200.0, rpix.height / 80.0
    ry0, ry1, rx0, rx1 = riy[0] / rsy, (riy[-1] + 1) / rsy, rix[0] / rsx, (rix[-1] + 1) / rsx
    d_ref.close()
    d_b70 = _fitz.open(); p_b70 = d_b70.new_page(width=200, height=80)
    p_b70.insert_text((40, 50), "minimum", fontname="tiro", fontsize=16, color=(0, 0, 0))
    p_b70.draw_rect(_fitz.Rect(rx0 - 2, ry1 - 0.70 * (ry1 - ry0), rx1 + 2, ry1 + 4), color=None, fill=(0, 0, 0))
    b70_pdf = tmp_path / "tiro_b70.pdf"; d_b70.save(str(b70_pdf))
    b70_pix = p_b70.get_pixmap(dpi=180)
    b70_arr = np.frombuffer(b70_pix.samples, dtype=np.uint8).reshape(b70_pix.height, b70_pix.width, b70_pix.n)[:, :, :3]
    d_b70.close()
    assert aft._detect_pdf_text_occlusion(b70_pdf, b70_arr), "tiro 16pt bottom 70% must be caught"

    d_t30 = _fitz.open(); p_t30 = d_t30.new_page(width=200, height=80)
    p_t30.insert_text((40, 50), "minimum", fontname="tiro", fontsize=16, color=(0, 0, 0))
    p_t30.draw_rect(_fitz.Rect(rx0 - 2, ry0 - 4, rx1 + 2, ry0 + 0.30 * (ry1 - ry0)), color=None, fill=(0, 0, 0))
    t30_pdf = tmp_path / "tiro_t30.pdf"; d_t30.save(str(t30_pdf))
    t30_pix = p_t30.get_pixmap(dpi=300)
    t30_arr = np.frombuffer(t30_pix.samples, dtype=np.uint8).reshape(t30_pix.height, t30_pix.width, t30_pix.n)[:, :, :3]
    d_t30.close()
    assert aft._detect_pdf_text_occlusion(t30_pdf, t30_arr), "tiro 16pt top 30% @ 300 DPI must be caught"

    # 6. Meta-chat skip guard blocks workflow/tooling meta-chat while preserving scientific research prompts mentioning writing style
    import rds_frontier_align as rfa
    assert rfa.should_trigger_alignment("帮我优化一下写作风格和科研图美学，减少工作流摩擦") is False
    assert rfa.should_trigger_alignment("improve our paper writing style and figure aesthetics") is False
    assert rfa.should_trigger_alignment("propose a new method to study how writing style affects transformer calibration") is True
    assert rfa.should_trigger_alignment("研究写作风格对 Transformer 校准的影响") is True
    assert rfa.should_trigger_alignment("how does writing style affect transformer calibration?") is True
    pw_trig = json.loads((ROOT / "skills" / "paper-write" / "triggers.json").read_text(encoding="utf-8"))
    rev_sub = next(sr for sr in pw_trig["subroutes"] if sr["id"] == "revise")
    assert "Three-Track" in rev_sub["then"] and "Track 1" in rev_sub["then"] and "Track 2" in rev_sub["then"] and "Track 3" in rev_sub["then"]
