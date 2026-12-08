"""Positive & negative mutation tests for RDS v8 Taste Constitution, Unified Research Hub, Brief, and Hook."""

from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _p in (str(ROOT / "scripts"), str(ROOT / "extras" / "ops")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import experience_brief  # noqa: E402
import rds_cli  # noqa: E402
import rds_taste  # noqa: E402
import research_hub  # noqa: E402
import skill_router  # noqa: E402


def test_taste_constitution_parses_primary_source_aphorisms_and_untruncated_anchors(tmp_path):
    # Positive: canonical primary-source quotes load cleanly without personal paths
    raw = rds_taste.load_taste_text()
    quotes = rds_taste.parse_aphorisms(raw)
    authors = {q["author"] for q in quotes}
    assert len(quotes) >= 10
    assert {"David Hilbert", "Richard P. Feynman", "Richard W. Hamming", "Karl Popper"} <= authors

    # Positive: un-truncated anti-default insight (> 92 chars!) keeps its full mechanism punchline
    kb = tmp_path / "cross.jsonl"
    long_stmt = (
        "[反默认认知·阶段共识] 假潜推理陷阱——默认直觉：探针能解码就等于隐空间在逐步推理。"
        "最新认知：删掉整条潜链准确率几乎不变，必须执行删链+换内容+跨题因果移植三重反伪验证才能宣称推理有效。"
    )
    assert len(long_stmt) > 92
    kb.write_text(
        json.dumps({
            "id": "X-099", "kind": "practice", "statement": long_stmt, "scope": "latent reasoning",
            "evidence": ["arXiv:2610.21182"], "source": "cross", "date": "2026-12-08", "status": "active", "tags": ["latent"],
        }, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    anchors = rds_taste.select_empirical_anchors(query="潜推理 探针", kb_files=[kb], limit=2, max_chars=340)
    assert len(anchors) == 1
    assert "跨题因果移植" in anchors[0]["statement"]  # NOT chopped at 92 chars!

    # Override: project-local TASTE.md takes precedence over default
    (tmp_path / "TASTE.md").write_text("## Core\n- **Carl Friedrich Gauss**: *Pauca sed matura.*\n", encoding="utf-8")
    assert rds_taste.resolve_taste_path(project_root=tmp_path) == tmp_path / "TASTE.md"
    assert rds_cli.main(["taste", "--compact", "--json"]) == 0


def test_unified_research_hub_builds_single_4tab_offline_webpage(tmp_path):
    vault = tmp_path / "vault"
    data = vault / "知识库" / "_数据"
    data.mkdir(parents=True)
    proj_dir = tmp_path / "demo_proj"
    proj_dir.mkdir()
    (proj_dir / "GOAL.md").write_text("# Goal\nAchieve 2x speedup with <=1e-4 parity error.\n", encoding="utf-8")
    (proj_dir / "BELIEFS.md").write_text("- 当前主攻：验证零残差对消极简机制\n", encoding="utf-8")
    (proj_dir / "program.json").write_text(json.dumps({
        "north_star": "Minimal recurrent dynamics",
        "propositions": [{"id": "P1", "title": "Zero-residual fixed point holds", "status": "proved", "evidence": ["card/001"]}],
    }), encoding="utf-8")

    # Shared program.json across two projects must deduplicate cleanly
    (data / "项目.json").write_text(json.dumps({
        "projA": {"role": "research", "status": "active", "mode": "program", "deadline": "2027-01-15", "root": str(proj_dir), "description": "Primary study"},
        "projB": {"role": "research", "status": "active", "mode": "program", "root": str(proj_dir), "description": "Sub-line"},
    }, ensure_ascii=False), encoding="utf-8")
    (data / "跨项目.jsonl").write_text(json.dumps({
        "id": "X-001", "kind": "practice",
        "statement": "[反默认认知] 单一代理指标不可信——默认直觉：验证损失降即推理强。最新认知：需真实闭环反例检验。",
        "scope": "world-model", "evidence": ["card/010"], "source": "projA", "date": "2026-12-08", "status": "active",
    }, ensure_ascii=False) + "\n", encoding="utf-8")

    out_html = research_hub.write_hub(vault, today=dt.date(2026, 12, 8))
    assert out_html == (vault / research_hub.PAGE_HTML).resolve()
    html_txt = out_html.read_text(encoding="utf-8")
    assert "一体化科研工作台" in html_txt
    assert "1 总览与算力" in html_txt and "2 资料库" in html_txt and "3 研究树与论文" in html_txt and "4 品味宪法" in html_txt
    assert "David Hilbert" in html_txt and "真实闭环反例检验" in html_txt

    payload = research_hub.collect_hub_payload(vault, today=dt.date(2026, 12, 8))
    assert len(payload["programs"]) == 1
    assert "projA" in payload["programs"][0]["project"] and "projB" in payload["programs"][0]["project"]
    assert payload["knowledge"][0]["anti_default"] is True
    assert rds_cli.main(["hub", "--vault", str(vault)]) == 0

    # Negative mutation: script-breaking HTML/XSS payload and malformed scalar fields never break hub
    (data / "项目.json").write_text(json.dumps({
        "evil": {"role": "research", "status": "active", "constraints": 123, "paper_dirs": "not-a-list", "description": "<!-- <script>alert(1)</script> -->"}
    }), encoding="utf-8")
    (data / "跨项目.jsonl").write_text(json.dumps({
        "id": "X-999", "kind": "practice", "statement": "Test <!-- <script>x</script>", "scope": "s", "evidence": 42, "tags": 99, "status": "active",
    }) + "\n", encoding="utf-8")
    evil_html = research_hub.render_hub_html(research_hub.collect_hub_payload(vault, today=dt.date(2026, 12, 8)))
    assert "<script>alert(1)" not in evil_html and "\\u003cscript\\u003e" in evil_html
    assert rds_taste.select_empirical_anchors(query="Test", kb_files=[data / "跨项目.jsonl"], limit=0) == []
    assert rds_taste.select_empirical_anchors(query="Test", kb_files=[data / "跨项目.jsonl"], limit=-1) == []


def test_experience_brief_and_skill_router_hook_contracts(tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "BELIEFS.md").write_text("- 当前主攻：最小可证伪探针\n已证实：零残差对消不可删。\n", encoding="utf-8")
    (proj / "knowledge.jsonl").write_text(json.dumps({
        "id": "K-001", "kind": "dead_end",
        "statement": "[反默认认知] 去对消残差偏置——默认直觉：门控即可稳定。最新认知：去掉对消项后 4/5 环境显著崩塌。",
        "scope": "world-model", "evidence": ["card/012"], "source": "proj", "date": "2026-12-08", "status": "active",
    }, ensure_ascii=False) + "\n", encoding="utf-8")

    brief = experience_brief.build_brief(proj, prompt="去对消 残差 门控", session_id="sess_test_1")
    assert "最小可证伪探针" in brief
    assert "4/5 环境显著崩塌" in brief  # full un-truncated insight!

    # Delta mode returns empty when nothing changed
    delta_same = experience_brief.build_brief(proj, prompt="去对消 残差 门控", session_id="sess_test_1", delta_only=True)
    assert delta_same == ""

    # Skill router respects <=2 cap and triggers declarative subroutes without crashing on empty prompts
    assert skill_router.match_skills("") == []
    hits = skill_router.match_skills("帮我审稿并起草 rebuttal 回应审稿人质疑")
    assert 1 <= len(hits) <= 2
    assert any(h["skill"] == "paper-write" for h in hits)

    # Wire protocol: explicit --profile + agy/claude JSON format + GBK decoding + experience_brief --check
    prof_file = tmp_path / "profile.json"
    prof_file.write_text(json.dumps({"title": "[测试索引]", "skill_header": "[匹配技能]"}, ensure_ascii=False), encoding="utf-8")
    out_with_prof = skill_router.build_hook_output("审稿 rebuttal", cwd=proj, profile_path=prof_file)
    assert "[测试索引]" in out_with_prof and "[匹配技能]" in out_with_prof
    agy_wire = skill_router.format_client_response("agy", out_with_prof, "> watermark")
    assert agy_wire["injectSteps"][0]["systemMessage"]["systemMessage"] == out_with_prof
    assert agy_wire["injectSteps"][0]["systemMessage"]["metadata"]["user_markdown"] == "> watermark"
    claude_wire = skill_router.format_client_response("claude", out_with_prof)
    assert claude_wire["hookSpecificOutput"]["hookEventName"] == "UserPromptSubmit"
    gbk_bytes = json.dumps({"lastUserInput": "中文测试", "workspacePaths": [str(proj)]}, ensure_ascii=False).encode("gbk")
    decoded = skill_router._decode_payload(gbk_bytes)
    assert decoded["lastUserInput"] == "中文测试"
    assert experience_brief.main(["--check", str(proj)]) == 0


def test_external_loop_compat_shims(tmp_path):
    sys.path.insert(0, str(ROOT / "skills" / "research-gate" / "scripts"))
    import knowledge  # noqa: E402
    import knowledge_vault  # noqa: E402
    import program  # noqa: E402
    import program_board  # noqa: E402

    kb = tmp_path / "local.jsonl"
    st1, eid1 = knowledge.add(kb, "primitive", "Zero-residual cancellation fixed point", "wm", ["card/001"], "demo")
    st2, eid2 = knowledge.add(kb, "primitive", "Zero-residual cancellation fixed point", "wm", ["card/001"], "demo")
    assert st1 == "added" and st2 == "existing" and eid1 == eid2
    legacy_hits = knowledge.search(knowledge.load(kb), "Zero-residual", limit=3)
    assert len(legacy_hits) == 1 and isinstance(legacy_hits[0], tuple) and legacy_hits[0][1]["id"] == eid1

    pfile = tmp_path / "program.json"
    pfile.write_text(json.dumps({
        "north_star": "Minimal recurrent WM",
        "focus": ["P1"],
        "propositions": [
            {"id": "P1", "statement": "Parent", "status": "open"},
            {"id": "P1.1", "parent": "P1", "statement": "Leaf", "status": "open"},
        ],
    }), encoding="utf-8")
    prog = program.load(pfile)
    assert "P1.1" in program.review(prog)["ready_leaves"]
    assert program_board.focus_set(prog) == {"P1", "P1.1"}
    board_md = program_board.build(pfile)
    assert "generated_by: rds/program_board.py" in board_md and "P1.1" in board_md
    c_state, _, updated = program.propose_claim(prog, "C-card001", "proved leaf", "P1.1", ["card/001"], "card/001")
    assert c_state == "added" and updated["claims"][0]["id"] == "C-card001"

    vault = tmp_path / "vault"
    data = vault / "知识库" / "_数据"
    data.mkdir(parents=True)
    kv_res = knowledge_vault.build(data, vault / "知识库")
    assert kv_res["problems"] == [] and (vault / research_hub.PAGE_HTML).is_file()
