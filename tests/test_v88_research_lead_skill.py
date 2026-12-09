"""Dual positive & negative tests for RDS v8.8.0 research-lead partner skill, routing, and sync targets."""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import check_routes  # noqa: E402
import experience_brief  # noqa: E402
import skill_router  # noqa: E402


def test_research_lead_skill_contract_and_sync_targets():
    sdir = REPO_ROOT / "skills" / "research-lead"
    sfile = sdir / "SKILL.md"
    ref_file = sdir / "references" / "partner-dialogue-craft.md"
    trig_file = sdir / "triggers.json"
    assert sfile.is_file() and ref_file.is_file() and trig_file.is_file()

    # Budget & frontmatter checks
    lines = sfile.read_text(encoding="utf-8-sig").splitlines()
    assert len(lines) <= 60
    meta, _ = check_routes._parse_frontmatter(sfile)
    assert meta.get("name") == "research-lead"
    assert "Do NOT use" in meta.get("description", "")
    assert "research-gate" in meta.get("description", "")
    assert "obelisk" in meta.get("description", "")

    # Sync targets include research-lead under both links and copies
    targets = json.loads((SCRIPTS_DIR / "sync_targets.json").read_text(encoding="utf-8"))
    assert "research-lead" in targets["links"]
    assert "research-lead" in targets["copies"]
    assert "research-lead" in check_routes.REPO_SKILLS
    assert "research-lead" in check_routes.ACTIVE_L1_SKILLS


def test_research_lead_routing_positive_and_negative():
    # Positive: ZH & EN supervisor / plain-language / cross-track check-in prompts hit research-lead only
    zh_hits = skill_router.match_skills("用主管模式说人话全局盘点一下进度，别写报告腔，帮我排一下优先级")
    assert [m["skill"] for m in zh_hits] == ["research-lead"]
    assert any(sr["id"] == "partner-craft" for sr in zh_hits[0]["subroutes"])

    en_hits = skill_router.match_skills("Give me a plain-language partner check-in and cross-track sync.")
    assert [m["skill"] for m in en_hits] == ["research-lead"]
    assert any(sr["id"] == "partner-craft" for sr in en_hits[0]["subroutes"])

    # Negative: casual chat, pre-coding vetting, paper drafting, figure drawing, LaTeX overflow must NOT hit research-lead
    non_lead_prompts = [
        "刚跑完第一组对照结果，你想先看走势还是换个学习率？",
        "立项评审一下这套新架构设计、损失函数和训练配方。",
        "Revise the abstract discussing Figure 1 and baseline comparisons.",
        "用matlab画一下loss对比曲线图",
        "帮我修一下论文双栏公式溢出和三线表排版问题。",
        "继续按之前方案推进，先恢复任务上下文并查询过去决定。",
    ]
    for prompt in non_lead_prompts:
        skills = [m["skill"] for m in skill_router.match_skills(prompt)]
        assert "research-lead" not in skills, f"Unexpected research-lead match on {prompt!r}: {skills}"


def test_research_lead_frontmatter_router_positive_and_negative():
    descs = {}
    for name in check_routes.REPO_SKILLS:
        meta, _ = check_routes._parse_frontmatter(REPO_ROOT / "skills" / name / "SKILL.md")
        descs[name] = meta["description"]

    assert check_routes._route_prompt(
        "As my research partner, give me a plain-language progress check-in and cross-track prioritization.",
        descs,
    ) == "research-lead"
    assert check_routes._route_prompt(
        "用主管搭档的模式说人话盘点一下多支线进度，帮我排优先级做方向取舍。",
        descs,
    ) == "research-lead"
    # Negative: casual check must remain NONE, architecture vetting stays research-gate
    assert check_routes._route_prompt("刚跑完第一组对照结果，你想先看走势还是换个学习率？", descs) == "NONE"
    assert check_routes._route_prompt("Vet this new model architecture and loss function before coding.", descs) == "research-gate"


def test_experience_brief_carries_partner_reminder_and_broken_anchor_fails_contract(tmp_path: Path):
    proj = tmp_path / "demo-proj"
    proj.mkdir()
    (proj / "GOAL.md").write_text("# Demo Goal\nVerify clean scaling behavior.\n", encoding="utf-8")
    prof_file = tmp_path / "profile.json"
    prof_file.write_text("{}", encoding="utf-8")

    brief = experience_brief.build_brief(proj, prompt="check status", profile_path=prof_file)
    assert "研究伙伴" in brief
    assert "报告腔" in brief

    # Negative mutation test: broken subroute anchor in a copied skill fails check_repo_skill_contracts
    bad_repo = tmp_path / "bad_repo"
    bad_skill = bad_repo / "skills" / "research-lead"
    (bad_skill / "references").mkdir(parents=True)
    (bad_skill / "SKILL.md").write_text(
        (REPO_ROOT / "skills" / "research-lead" / "SKILL.md").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (bad_skill / "references" / "partner-dialogue-craft.md").write_text("# Empty\n", encoding="utf-8")
    bad_trig = json.loads((REPO_ROOT / "skills" / "research-lead" / "triggers.json").read_text(encoding="utf-8"))
    bad_trig["subroutes"][0]["ref"] = "references/partner-dialogue-craft.md#nonexistent-anchor"
    (bad_skill / "triggers.json").write_text(json.dumps(bad_trig), encoding="utf-8")

    errs = check_routes.check_repo_skill_contracts(bad_repo / "skills", bad_repo)
    assert any("Broken subroute anchor" in e for e in errs)
