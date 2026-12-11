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
