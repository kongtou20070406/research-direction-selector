"""Positive & negative mutation tests for paper-write Method-First craft and lean PreInvocation hooks."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _p in (str(ROOT / "scripts"), str(ROOT / "skills" / "paper-write" / "scripts")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import experience_brief  # noqa: E402
import paper_narrative_checks as pnc  # noqa: E402
import review_panel  # noqa: E402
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
    assert "Method-First Pitch" in mpitch
    assert "method name cleanly in the title" in mpitch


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
        r"baseline floats in 61-D noise ($0.31$--$0.53$), whereas Ours (Sub-GN) cuts MSE 4x (0.022->0.006). "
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
    import pdf_visual_readability as pvr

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
        "(R2=0.958); baseline floats in 61-D noise (0.31-0.53), whereas Ours (Sub-GN) cuts MSE 4x (0.022->0.006). "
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
    import paper_narrative_checks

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
    import review_triage_lib as rtl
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



