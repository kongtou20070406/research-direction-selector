"""Positive & negative mutation tests for paper-write Method-First craft and lean PreInvocation hooks."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
for _p in (str(ROOT / "scripts"), str(ROOT / "skills" / "paper-write" / "scripts")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from rds.memory import taste as experience_brief  # noqa: E402
from rds.doc import audit_narrative as pnc  # noqa: E402
from rds.doc import review_panel as review_panel  # noqa: E402
import skill_router  # noqa: E402


def test_review_panel_archetype_inference_and_method_vs_discovery_prompts():
    method_tex = (
        r"\title{FastScan: Linear-Time Sequence Modeling via Selective State Updates}" "\n"
        r"\begin{abstract}We propose FastScan, a recurrent block that replaces fixed transition matrices. "
        r"Our architecture reduces memory by 4x.\end{abstract}\section{Method}"
    )
    disc_tex = (
        r"\title{Are Emergent Abilities a Mirage?}" "\n"
        r"\begin{abstract}We investigate whether sharp jumps in benchmark scores are an empirical artifact "
        r"of nonlinear metrics. We analyze three model families and find that smooth metrics remove the jump.\end{abstract}"
    )
    assert review_panel.infer_archetype(method_tex) == "method"
    assert review_panel.infer_archetype(disc_tex) == "discovery"

    mp = review_panel.build_prompt(method_tex, venue="ICML")
    assert "archetype=method" in mp
    assert "Method-First Review" in mp
    assert "checklist central questions" in mp
    assert "big_discovery_one_liner" in mp

    dp = review_panel.build_prompt(disc_tex, venue="ICML")
    assert "archetype=discovery" in dp
    assert "Method-First Review" not in dp

    mpitch = review_panel.build_pitch_prompt(method_tex, venue="ACL")
    assert "ACL/EMNLP" in mpitch and "Mamba and ViT" not in mpitch
    assert "Mamba and ViT" in review_panel.build_pitch_prompt(method_tex, venue="ICML")
    for key in ("open_problem", "why_prior_fail", "one_change", "lab_bookkeeping", "ready_to_draft"):
        assert f'"{key}"' in mpitch


def test_narrative_checks_toc_contrib_label_and_checklist_question():
    # Positive: clean claim-verb contribution headers and direct opening -> zero new warnings
    clean_tex = (
        r"\section{Introduction}" "\n"
        r"Deep recurrent models can scale test-time compute, yet step clocks collapse them into fixed-depth circuits. "
        r"We introduce ChronoFree, a time-homogeneous recurrent block. "
        r"Our contributions are summarized as follows:" "\n"
        r"\begin{itemize}" "\n"
        r"\item \textbf{Clock-free state transition.} Separating evidence lookup from transition restores extrapolation to 10 hops (Sec.~3, Table~1)." "\n"
        r"\item \textbf{Matched-budget scaling.} Across 3 seeds, ChronoFree cuts perplexity by 0.4 at equal parameters (Table~2)." "\n"
        r"\end{itemize}"
    )
    res_ok = pnc.check_narrative_texts([("intro.tex", clean_tex)])
    assert not any("STORY-TOC-CONTRIB-LABEL" in w or "NARR-CHECKLIST-QUESTION" in w for w in res_ok["warnings"])

    # Negative mutations: zero-info TOC contribution label + wooden 3-constraint checklist questions (EN & ZH)
    bad_tex = (
        r"\section{Introduction}" "\n"
        r"This paper asks: without step clocks, without learned routers, and with zero intermediate labels, can a recurrent model generalize? "
        r"本文围绕一个核心问题展开：在不使用步号时钟、不依赖路由器且零中间监督的前提下，模型能否完成深层推理？ "
        r"Our contributions are summarized as follows:" "\n"
        r"\begin{itemize}" "\n"
        r"\item \textbf{Method.} We propose a new architecture in Sec.~3." "\n"
        r"\item \textbf{Experiments.} We run extensive experiments in Table~1." "\n"
        r"\end{itemize}"
    )
    res_bad = pnc.check_narrative_texts([("bad.tex", bad_tex)])
    toc_warns = [w for w in res_bad["warnings"] if w.startswith("STORY-TOC-CONTRIB-LABEL")]
    q_warns = [w for w in res_bad["warnings"] if w.startswith("NARR-CHECKLIST-QUESTION")]
    assert len(toc_warns) == 2
    assert len(q_warns) == 2

    # Literal-translated ML proper nouns in Chinese prose (`神谕` -> `oracle`, etc.)
    zh_bad = r"\section{实验} 我们在测试中对比了神谕上界与教师强制基线，并报告学得表征。"
    zh_good = r"\section{实验} 我们在测试中对比了 oracle 上界与 teacher forcing 基线，并报告表征。"
    w_bad = [w for w in pnc.check_narrative_texts([("zh_bad.tex", zh_bad)])["warnings"] if w.startswith("NARR-ZH-LITERAL-TERM")]
    w_good = [w for w in pnc.check_narrative_texts([("zh_good.tex", zh_good)])["warnings"] if w.startswith("NARR-ZH-LITERAL-TERM")]
    assert len(w_bad) == 3 and w_good == []

    # Caption readability hard gate: crisp 3-panel caption passes; dense/shorthand warns; soup blocks as ERROR
    good_cap = (
        r"\begin{figure}\caption{\textbf{Subspace physics inversion in frozen world models.} "
        r"(a) Encoder embeddings float off the 3-D manifold, whereas our subspace update snaps onto it. "
        r"(b) It matches the oracle in-distribution and outperforms it under shift. "
        r"(c) Removing anchor bias and off-manifold noise isolates both gains.}\label{fig:main}\end{figure}"
        r" See Fig.~\ref{fig:main}."
    )
    r_ok = pnc.check_narrative_texts([("good_cap.tex", good_cap)])
    assert not any("CAPTION-" in x for x in r_ok["errors"] + r_ok["warnings"])

    dense_cap = (
        r"\begin{figure}\caption{\textbf{Main result.} (a) On L4 hardware our model hits 86.7\% (68.0\% ns, +3/-0).}\label{fig:d}\end{figure}"
        r" See Fig.~\ref{fig:d}."
    )
    r_dense = pnc.check_narrative_texts([("dense.tex", dense_cap)])
    assert r_dense["errors"] == []
    assert any(w.startswith("CAPTION-DENSE") for w in r_dense["warnings"])

    soup_cap = (
        r"\begin{figure}\caption{\textbf{Effective inversion.} "
        r"(a) Real 64-D manifold (official env): Top-3 SVD (99.4\% variance) forms a dome ($R^2=0.958$); "
        r"baseline floats in 61-D noise ($0.31$--$0.53$), whereas Ours (Method-X) cuts MSE 4x (0.022->0.006). "
        r"(b) Matching oracle (n=75), extreme OOD (n=45), and 50\% fault (n=30): matches on ID (86.7\% L4) "
        r"and reverses on OOD (61.9\% vs. 33.3\%) and fault (83.3\% vs. 60.0\%). "
        r"(c) Dissection (n=75): baseline (68.0\% ns) stalls while bias removal lifts SR (81.3\%->85.3\%, +3/-0).}"
        r"\label{fig:soup}\end{figure} See Fig.~\ref{fig:soup}."
    )
    r_soup = pnc.check_narrative_texts([("soup.tex", soup_cap)])
    assert any(e.startswith("CAPTION-UNREADABLE-SOUP") for e in r_soup["errors"])


def test_hook_drops_focus_and_enforces_exclude_require_skill_and_cooldown(tmp_path):
    # 1. experience_brief drops stale single-track `当前焦点：` line
    proj = tmp_path / "fleet_proj"
    proj.mkdir()
    (proj / "STATUS.md").write_text("- 当前主攻：旧线 Paper-A\n", encoding="utf-8")
    (proj / "NOTEBOOK.md").write_text("已验证机制：残差对消。\n", encoding="utf-8")
    brief = experience_brief.build_brief(proj, prompt="继续看代码")
    assert "当前焦点：" not in brief
    assert "前沿借力" not in brief

    # 2. skill_router respects `exclude` (e.g. searching papers or drawing-only does NOT trigger paper-write)
    excluded_hits = skill_router.match_skills("帮我搜一下最近关于循环架构的论文")
    assert all(m["skill"] != "paper-write" for m in excluded_hits)
    draw_only_hits = skill_router.match_skills("只画图，画一张摘要配图")
    assert all(m["skill"] != "paper-write" for m in draw_only_hits)

    # 3. `method-story` subroute matches method-first framing queries & respects cooldown across turns
    m_hits = skill_router.match_skills("先有方法，想写论文，怎么写故事和引言？")
    pw = next((m for m in m_hits if m["skill"] == "paper-write"), None)
    assert pw is not None
    assert any(sr.get("id") == "method-story" for sr in pw["subroutes"])

    # Cooldown test: turn 1 emits method-story ref; turn 2 (different prompt, within cooldown=3) suppresses subroute spam
    out1, _ = skill_router._build_hook_parts("先有方法，想写论文，怎么写故事？", cwd=proj, session_id="s_cd_test")
    out2, _ = skill_router._build_hook_parts("方法论文引言怎么写故事线？", cwd=proj, session_id="s_cd_test")
    assert "method-story-guide.md" in out1
    assert "method-story-guide.md" not in out2


def test_dispatch_gpt_resolves_auto_model_and_surfaces_stderr(tmp_path):
    import subprocess as sp
    import dispatch_gpt

    seen_cmd: list[list[str]] = []

    def fake_runner(cmd, **kw):
        seen_cmd.append(list(cmd))
        return sp.CompletedProcess(cmd, 1, "", "WARN noisy preamble\nERROR actual model failure")

    # Works cleanly in a non-git temp dir and resolves `auto:review` (never passing literal `auto:review` to CLI)
    res = dispatch_gpt.dispatch_worker(
        repo=tmp_path, task_id="t_auto", prompt="hello", model="auto:review", sandbox="read-only", runner=fake_runner,
    )
    assert res["ok"] is False
    assert res["model"] != "auto:review"
    assert seen_cmd and "auto:review" not in seen_cmd[0]
    assert "ERROR actual model failure" in res["stderr"]
    assert "WARN noisy preamble" not in res["stderr"]


def test_pdf_visual_readability_gate_positive_and_negative(tmp_path):
    fitz = __import__("pytest").importorskip("fitz")
    pfc = str(ROOT / "skills" / "paper-figure-craft" / "scripts")
    if pfc not in sys.path:
        sys.path.insert(0, pfc)
    from rds.doc import pdf_visual as pvr

    # 1. Clean human-style page (short 3-line caption, clean margins, normal labels) -> PASS (0 errors, 0 warnings)
    clean_pdf = tmp_path / "clean.pdf"
    doc = fitz.open()
    page = doc.new_page(width=612, height=792)
    page.insert_textbox(
        fitz.Rect(72, 260, 540, 320),
        "Figure 1. Subspace physics inversion in frozen world models. (a) Encoder embeddings float off the 3-D "
        "manifold while our update snaps onto it. (b) It matches the oracle in-distribution and outperforms under shift.",
        fontsize=9,
    )
    doc.save(clean_pdf)
    doc.close()
    res_ok = pvr.check_pdf_readability(clean_pdf)
    assert res_ok["ok"] is True and res_ok["errors"] == []

    # 2. Negative mutation: full-width 9-line caption soup + 4 BEST badges + margin overflow -> FAIL
    bad_pdf = tmp_path / "bad.pdf"
    doc = fitz.open()
    page = doc.new_page(width=612, height=792)
    for x in (100, 180, 260, 340):
        page.insert_text((x, 120), "BEST", fontsize=9)
    page.insert_text((605, 160), "OVERFLOW_LABEL", fontsize=9)
    page.insert_textbox(
        fitz.Rect(50, 220, 560, 390),
        "Figure 1. Effective inversion. (a) Real 64-D manifold (official env): Top-3 SVD (99.4% variance) forms a dome "
        "(R2=0.958); baseline floats in 61-D noise (0.31-0.53), whereas Ours (Method-X) cuts MSE 4x (0.022->0.006). "
        "(b) Matching oracle (n=75), OOD (n=45), fault (n=30): matches ID (86.7% L4) and reverses OOD (61.9% vs. 33.3%) "
        "and fault (83.3% vs. 60.0%). (c) Dissection (n=75): baseline (68.0% ns) stalls while bias removal lifts SR "
        "(81.3%->85.3%, +3/-0) and noise removal sharpens accuracy (42.7%->52.0%, +17.3%* over baseline).",
        fontsize=9,
    )
    doc.save(bad_pdf)
    doc.close()
    res_bad = pvr.check_pdf_readability(bad_pdf)
    assert res_bad["ok"] is False
    assert any("PDF_CAPTION_WALL" in e for e in res_bad["errors"])
    assert any("PDF_MARGIN_OVERFLOW" in e for e in res_bad["errors"])
    assert any("PDF_BADGE_CLUTTER" in w for w in res_bad["warnings"])


def test_ai_slop_audit_deterministic_and_triage():
    from rds.doc import audit_narrative as paper_narrative_checks

    # 1. Clean pre-2023 human prose passes with zero AI-slop warnings
    clean_tex = (
        "\\section{Introduction}\n"
        "We split an image into fixed-size patches, linearly embed each patch, add position embeddings, "
        "and feed the sequence to a standard Transformer encoder. Experiments on ImageNet show competitive accuracy.\n"
    )
    res_clean = paper_narrative_checks.check_narrative_texts([("clean.tex", clean_tex)])
    assert not any("NARR-AI-SLOP" in w for w in res_clean["warnings"])

    # 2. English AI-slop vocab + formulaic rhythm + Chinese buzzwords all fire cleanly
    slop_en = (
        "\\section{Introduction}\n"
        "We delve into the intricate interplay of latent dynamics and unveil a groundbreaking paradigm shift that "
        "seamlessly bolsters accuracy. It is worth noting that this plays a pivotal role in the realm of world models. "
        "Furthermore, our method works. Moreover, it scales. Additionally, it transfers. Notably, it converges. "
        "Extensive experiments demonstrate that it not only improves speed but also cuts error---yielding gains---across tasks---everywhere---consistently---reliably.\n"
    )
    res_en = paper_narrative_checks.check_narrative_texts([("slop_en.tex", slop_en)])
    assert any("NARR-AI-SLOP-VOCAB" in w for w in res_en["warnings"])
    assert any("NARR-AI-SLOP-RHYTHM" in w for w in res_en["warnings"])

    slop_zh = "\\section{引言}\n本文提出的方法深度赋能长程推理，实现范式转变。不仅如此，尤为重要的是，实验结果全方位超越基线。\n"
    res_zh = paper_narrative_checks.check_narrative_texts([("slop_zh.tex", slop_zh)])
    assert any("NARR-AI-SLOP-ZH" in w for w in res_zh["warnings"])

    # 3. Review triage blocks `ready_to_freeze` -> `prose_polish` when reviewer flags medium/high AI-slop risk
    from rds.doc import review_triage as rtl
    norm = rtl.normalize_review(
        {
            "score_6": 4.5,
            "summary": "Solid experiments but heavy LLM phrasing.",
            "ai_slop_risk": "high",
            "ai_slop_tells": ["delve into the tapestry", "9-line Fig 1 caption wall"],
            "blockers": [],
        },
        persona="calibrated",
    )
    assert norm is not None and norm["ai_slop_risk"] == "high"
    norm["ok"] = True
    triage = rtl.build_triage([norm])
    assert triage["recommended_gate"] == "prose_polish"
    assert triage["ai_slop_risk"] == "high"
    assert triage["counts"]["ai_slop_flagged"] == 1
    assert "delve into the tapestry" in triage["ai_slop_tells"]

    # 4. Inline-math soup in non-theory DL Method prose fires NARR-INLINE-MATH-SOUP; plain DL prose + theorem env stay clean
    plain_method = (
        "\\section{Method}\n"
        "We divide an image into non-overlapping patches, mask a random subset, and encode only the visible tokens. "
        "A lightweight decoder reconstructs the missing pixels from the latent representation and mask tokens.\n"
        "\\begin{theorem}\nFor $a,b,c,d,e,f \\in \\mathbb{R}$, $\\sum_{i=1}^n x_i^2 = \\frac{1}{n}\\arg\\min_w \\|Xw-y\\|_2^2 + \\lambda\\|w\\|_2^2$.\\end{theorem}\n"
    )
    res_plain_m = paper_narrative_checks.check_narrative_texts([("plain_m.tex", plain_method)])
    assert not any("NARR-INLINE-MATH-SOUP" in w for w in res_plain_m["warnings"])

    math_soup_method = (
        "\\section{Method}\n"
        "Given $z_t$, $U_r$, $r$, $\\alpha_t$, $\\lambda$, and $J_k$, we project $\\Delta z = U_r \\alpha_t + \\sum_{i=1}^r \\gamma_i u_i$ onto the manifold. "
        "Next, we evaluate $r_k$, $J_k$, $H_k$, $g_k$, $\\delta_k$, and $\\beta_k$ via $\\alpha^{(k+1)} = \\alpha^{(k)} - (J_k^\\top J_k + \\lambda I)^{-1} J_k^\\top r_k$. "
        "Finally, we gate $e_k$, $c_k$, and $\\tau_k$ before updating the latent state.\n"
    )
    res_soup_m = paper_narrative_checks.check_narrative_texts([("soup_m.tex", math_soup_method)])
    assert any("NARR-INLINE-MATH-SOUP" in w for w in res_soup_m["warnings"])


def test_review_regression_brake_and_blind_sandbox_isolation(tmp_path):
    import json
    from rds.doc import review_panel as review_panel
    from rds.doc import review_triage as rtl

    # 1. Blind bundle creates sandbox AGENTS.md and prompt enforces neutral language / no personal handles
    pdir = tmp_path / "paper"
    pdir.mkdir()
    (pdir / "main.tex").write_text("\\section{Method}\nPlain English method description.\n", encoding="utf-8")
    manifest = review_panel.prepare_blank_bundle(pdir, out_dir=tmp_path / "bundle")
    agents_md = (Path(manifest["bundle_dir"]) / "AGENTS.md").read_text(encoding="utf-8")
    assert "anonymous conference reviewer" in agents_md.lower()
    assert "Ignore any global user nickname" in agents_md
    prompt = review_panel.build_prompt("Plain English method.", venue="ICML")
    assert "Blind-review neutrality" in prompt and "personal nickname" in prompt

    # 2. Automatic cross-round score regression brake (5.0 -> 4.0) without explicit --prior-summary
    hdir = tmp_path / "hist"
    scores = iter([5.0, 4.0])

    def fake_runner(cmd, **kw):
        sc = next(scores)
        out_p = Path(cmd[cmd.index("-o") + 1])
        out_p.write_text(json.dumps({"score_6": sc, "summary": f"Score {sc}.", "blockers": []}), encoding="utf-8")
        return __import__("subprocess").CompletedProcess(cmd, 0, "", "")

    r1 = review_panel.run_panel(pdir, out_dir=tmp_path / "r1", runner=fake_runner, history_dir=hdir)
    assert r1["consensus_score_6"] == 5.0 and r1["review_round"] == 1
    assert r1["triage"]["regression_guard"]["regression"] is False

    r2 = review_panel.run_panel(pdir, out_dir=tmp_path / "r2", runner=fake_runner, history_dir=hdir)
    rg2 = r2["triage"]["regression_guard"]
    assert rg2["regression"] is True and rg2["code"] == "SCORE_REGRESSION_REVERT"
    assert r2["triage"]["recommended_gate"] == "revert_or_compare_baseline"
    assert "--compare" in rg2["advice"]

    # 3. Round-cap brake (>=3 consecutive single-review rounds without +0.5 gain)
    prev2 = {"best_score_6": 4.5, "consensus_score_6": 4.5, "best_manuscript_sha": "aaa", "review_round": 2}
    t3 = rtl.build_triage([{"ok": True, "score_6": 4.5, "blockers": [{"severity": "minor", "kind": "presentation", "issue": "polish"}]}], prev_summary=prev2)
    assert t3["regression_guard"]["round_cap_exceeded"] is True
    assert t3["regression_guard"]["code"] == "REVIEW_ROUND_CAP"
    assert t3["recommended_gate"] == "compare_against_best_before_editing"

    # 4. Raw monospace code identifiers / package pins in running prose fire NARR-CODE-TOKEN-IN-PROSE
    code_prose = "\\section{Setup}\nWe evaluate in \\texttt{mujoco==3.2.7} tracking \\texttt{block_xy} and \\texttt{proj_warm}.\n"
    clean_prose = "\\section{Setup}\nWe evaluate in MuJoCo 3.2.7 tracking block position and warm-start calibration.\n"
    assert any("NARR-CODE-TOKEN-IN-PROSE" in w for w in pnc.check_narrative_texts([("c.tex", code_prose)])["warnings"])
    assert not any("NARR-CODE-TOKEN-IN-PROSE" in w for w in pnc.check_narrative_texts([("ok.tex", clean_prose)])["warnings"])


def test_tiered_blind_review_prompts_and_three_track_routing():
    from rds.doc import review_panel as review_panel
    from rds.doc import review_triage as rtl

    # 1. Staged review tiers isolate method, novelty, exposition, and combined evaluations
    pm = review_panel.build_prompt("Method text.", venue="ICML", tier="method")
    pn = review_panel.build_prompt("Method text.", venue="ICML", tier="novelty")
    pe = review_panel.build_prompt("Method text.", venue="ICML", tier="exposition")
    pa = review_panel.build_prompt("Method text.", venue="ICML", tier="all")
    assert "Review Tier=method" in pm and "IGNORE prose style" in pm
    assert "Review Tier=novelty" in pn and "IGNORE sentence-level copyediting" in pn
    assert "Review Tier=exposition" in pe and "Do NOT prescribe new experiments" in pe
    assert "Review Tier=all" in pa and '"subscores"' in pa

    # 2. Subscores automatically route existing manuscripts to Track 1 / Track 2 / Track 3 / Freeze
    def _mk(m: float, n: float, e: float) -> dict:
        norm = rtl.normalize_review(
            {"score_6": min(m, n, e), "subscores": {"method": m, "novelty": n, "exposition": e}, "summary": "ok", "blockers": []},
            persona="fair",
        )
        assert norm is not None
        norm["ok"] = True
        return norm

    t1 = rtl.build_triage([_mk(3.8, 5.0, 5.0)])
    assert t1["recommended_track"] == "track1_method_upgrade" and t1["subscores"]["method"] == 3.8

    t2 = rtl.build_triage([_mk(5.0, 3.8, 5.0)])
    assert t2["recommended_track"] == "track2_structural_refactor" and t2["subscores"]["novelty"] == 3.8

    t3 = rtl.build_triage([_mk(5.0, 5.0, 3.8)])
    assert t3["recommended_track"] == "track3_bounded_polish" and t3["subscores"]["exposition"] == 3.8

    t4 = rtl.build_triage([_mk(5.0, 5.0, 5.0)])
    assert t4["recommended_track"] == "ready_to_freeze"


def test_automated_tier_progression_scoreboard_and_tier3_rollback(tmp_path):
    from rds.doc import review_triage as rtl

    # 1. Automated progression Tier 1 -> Tier 2 -> Tier 3 -> Stage 3 with unified 1-6 scoreboard
    t1_rev = rtl.normalize_review({"score_6": 5.0, "subscores": {"method": 5.0}, "summary": "Sound.", "blockers": []}, "fair")
    t1_rev["ok"] = True
    tri1 = rtl.build_triage([t1_rev], cur_score=5.0, tier="method")
    sb1 = tri1["scoreboard"]
    assert sb1["loop_decision"] == "advance_next_tier" and sb1["next_tier"] == "novelty"
    assert sb1["overall_score_6"] == 5.0 and sb1["method"] == 5.0

    prev1 = {"best_score_6": 5.0, "consensus_score_6": 5.0, "current_tier": "method", "tier_scores": {"method": 5.0}, "review_round": 1}
    t2_rev = rtl.normalize_review({"score_6": 4.8, "subscores": {"novelty": 4.8}, "summary": "Clear.", "blockers": []}, "fair")
    t2_rev["ok"] = True
    tri2 = rtl.build_triage([t2_rev], prev_summary=prev1, cur_score=4.8, tier="novelty")
    sb2 = tri2["scoreboard"]
    assert sb2["loop_decision"] == "advance_next_tier" and sb2["next_tier"] == "exposition"
    assert sb2["composite_score_6"] == 4.9 and sb2["method"] == 5.0 and sb2["novelty"] == 4.8

    prev2 = {"best_score_6": 5.0, "consensus_score_6": 4.8, "current_tier": "novelty", "tier_scores": {"method": 5.0, "novelty": 4.8}, "review_round": 1}
    t3_ok = rtl.normalize_review({"score_6": 4.6, "subscores": {"exposition": 4.6}, "ai_slop_risk": "low", "summary": "Clean.", "blockers": []}, "fair")
    t3_ok["ok"] = True
    tri3 = rtl.build_triage([t3_ok], prev_summary=prev2, cur_score=4.6, tier="exposition")
    sb3 = tri3["scoreboard"]
    assert sb3["loop_decision"] == "ready_for_stage3_final" and sb3["next_tier"] == "stage3_final"
    assert sb3["composite_score_6"] == 4.8 and sb3["overall_score_6"] == 4.6

    # 2. Controlled Tier 3 rollback escalation pauses cleanly for author decision
    t3_esc = rtl.normalize_review(
        {
            "score_6": 4.2,
            "subscores": {"exposition": 4.2},
            "escalation_needed": "rollback_to_tier1",
            "escalation_reason": "Section 3 cannot be stated cleanly because the method still requires two ad-hoc regime switches.",
            "summary": "Exposes method switch.",
            "blockers": [],
        },
        "fair",
    )
    t3_esc["ok"] = True
    tri_esc = rtl.build_triage([t3_esc], prev_summary=prev2, cur_score=4.2, tier="exposition")
    assert tri_esc["recommended_gate"] == "pause_for_human_rollback"
    assert tri_esc["scoreboard"]["loop_decision"] == "pause_for_human_rollback"
    assert tri_esc["scoreboard"]["next_tier"] == "method"
    assert tri_esc["scoreboard"]["escalation_needed"] == "rollback_to_tier1"

    # 3. Explicit author manual rollback resets current_tier and review_round while preserving best_score_6
    hdir = tmp_path / "hist"
    pdir = tmp_path / "paper"
    pdir.mkdir()
    rtl.save_review_history(pdir, {"consensus_score_6": 4.8, "best_score_6": 5.0, "review_round": 2, "scoreboard": sb2}, history_dir=hdir)
    rb = rtl.record_manual_rollback(pdir, "tier1", reason="unify algorithm before final polish", history_dir=hdir)
    assert rb["ok"] is True and rb["current_tier"] == "method" and rb["best_score_6"] == 5.0
    loaded = rtl.load_review_history(pdir, history_dir=hdir)
    assert loaded is not None and loaded["review_round"] == 0 and loaded["current_tier"] == "method"


def test_table_discipline_and_abstract_length_checks():
    # Positive: concise abstract, cited main comparison table, single Ours row, dedicated Ablation table -> 0 warnings
    clean_tex = (
        "\\begin{abstract}" + " ".join(["word"] * 150) + "\\end{abstract}\n"
        "\\section{Experiments}\n"
        "\\begin{table}\\caption{Main comparison against baselines.}\\label{tab:main}\n"
        "\\begin{tabular}{lc} Method & Acc \\\\ Alpha~\\cite{a} & 70 \\\\ Beta~\\cite{b} & 72 \\\\ "
        "Gamma~\\cite{c} & 74 \\\\ Delta~\\cite{d} & 75 \\\\ Ours & 85 \\\\ \\end{tabular}\\end{table}\n"
        "\\begin{table}\\caption{Ablation study of components.}\\label{tab:abl}\n"
        "\\begin{tabular}{lc} Variant & Acc \\\\ Full & 85 \\\\ w/o A & 79 \\\\ \\end{tabular}\\end{table}\n"
        "\\begin{table}\\caption{Runtime scaling.}\\label{tab:rt}\n"
        "\\begin{tabular}{lc} Length & ms \\\\ 128 & 2.1 \\\\ \\end{tabular}\\end{table}\n"
        "See Tables~\\ref{tab:main}, \\ref{tab:abl}, and \\ref{tab:rt}.\n"
    )
    r_ok = pnc.check_narrative_texts([("ok.tex", clean_tex)])
    assert not any(w.startswith(("NARR-ABSTRACT-OVERLONG", "TAB-")) for w in r_ok["warnings"])

    # Negative: 260-word abstract, uncited comparison table, 4 fragmented Ours variants, 3 tables with zero Ablation label
    bad_tex = (
        "\\begin{abstract}" + " ".join(["word"] * 260) + "\\end{abstract}\n"
        "\\section{Experiments}\n"
        "\\begin{table}\\caption{Main comparison against baselines.}\\label{tab:t1}\n"
        "\\begin{tabular}{lc} Method & Acc \\\\ Alpha & 70 \\\\ Beta & 72 \\\\ "
        "Ours (Warm) & 81 \\\\ Ours (Cold) & 85 \\\\ Ours + V-Opt & 86 \\\\ Ours (1-step) & 82 \\\\ \\end{tabular}\\end{table}\n"
        "\\begin{table}\\caption{Additional benchmarks.}\\label{tab:t2}\n"
        "\\begin{tabular}{lc} Task & Acc \\\\ B1 & 80 \\\\ \\end{tabular}\\end{table}\n"
        "\\begin{table}\\caption{Latency summary.}\\label{tab:t3}\n"
        "\\begin{tabular}{lc} Model & ms \\\\ Ours & 3.1 \\\\ \\end{tabular}\\end{table}\n"
        "See Tables~\\ref{tab:t1}, \\ref{tab:t2}, and \\ref{tab:t3}.\n"
    )
    r_bad = pnc.check_narrative_texts([("bad.tex", bad_tex)])
    wb = "\n".join(r_bad["warnings"])
    assert "NARR-ABSTRACT-OVERLONG" in wb
    assert "TAB-UNCITED-BASELINES" in wb
    assert "TAB-OURS-FRAGMENTATION" in wb
    assert "TAB-NO-DEDICATED-ABLATION" in wb






