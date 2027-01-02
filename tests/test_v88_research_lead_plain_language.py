"""Dual positive & negative tests for RDS v8.8.0 research-lead plain-language skill (adapted from ml-paper-audit)."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
SCRIPTS_DIR = REPO_ROOT / "scripts"
for _p in (str(SCRIPTS_DIR), str(REPO_ROOT / "tests" / "helpers")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import routes_check as check_routes  # noqa: E402
from rds.memory import taste as experience_brief  # noqa: E402
import skill_router  # noqa: E402


def test_research_lead_contract_and_sync_targets():
    sdir = REPO_ROOT / "skills" / "research-lead"
    sfile = sdir / "SKILL.md"
    ref_file = sdir / "references" / "plain-language-and-habits.md"
    trig_file = sdir / "triggers.json"
    assert sfile.is_file() and ref_file.is_file() and trig_file.is_file()

    skill_txt = sfile.read_text(encoding="utf-8-sig")
    ref_txt = ref_file.read_text(encoding="utf-8-sig")
    assert len(skill_txt.splitlines()) <= 60
    assert len(skill_txt.encode("utf-8")) <= 3072
    assert "<=180" not in skill_txt and "<= 180" not in ref_txt
    assert "Skip empty pings" in skill_txt and "batch 3–5 probes" in skill_txt
    assert "linear probe" in skill_txt and "affine head" in skill_txt
    assert "commentary" in ref_txt and "non-HTML" in ref_txt
    meta, _ = check_routes._parse_frontmatter(sfile)
    assert meta.get("name") == "research-lead"
    assert "Do NOT use" in meta.get("description", "")
    assert "research-gate" in meta.get("description", "")
    assert "obelisk" in meta.get("description", "")

    targets = json.loads((SCRIPTS_DIR / "sync_targets.json").read_text(encoding="utf-8"))
    assert "research-lead" in targets["links"]
    assert "research-lead" in targets["copies"]
    assert "research-lead" in check_routes.REPO_SKILLS
    assert "research-lead" in check_routes.ACTIVE_L1_SKILLS


def test_research_lead_routing_positive_and_negative():
    zh_hits = skill_router.match_skills("用主管模式用大白话全局盘点一下进度，别写报告腔，帮我排一下优先级")
    assert [m["skill"] for m in zh_hits] == ["research-lead"]
    assert any(sr["id"] == "plain-habits" for sr in zh_hits[0]["subroutes"])

    en_hits = skill_router.match_skills("Explain it plainly: give me a plain-language summary and cross-track sync.")
    assert [m["skill"] for m in en_hits] == ["research-lead"]
    assert any(sr["id"] == "plain-habits" for sr in en_hits[0]["subroutes"])

    non_lead = [
        "刚跑完第一组对照结果，你想先看走势还是换个学习率？",
        "立项评审一下这套新架构设计、损失函数和训练配方。",
        "Revise the abstract discussing Figure 1 and baseline comparisons.",
        "用matlab画一下loss对比曲线图",
        "帮我修一下论文双栏公式溢出和三线表排版问题。",
        "继续按之前方案推进，先恢复任务上下文并查询过去决定。",
    ]
    for prompt in non_lead:
        skills = [m["skill"] for m in skill_router.match_skills(prompt)]
        assert "research-lead" not in skills, f"Unexpected research-lead match on {prompt!r}: {skills}"


def test_research_lead_frontmatter_router_positive_and_negative():
    descs = {}
    for name in check_routes.REPO_SKILLS:
        meta, _ = check_routes._parse_frontmatter(REPO_ROOT / "skills" / name / "SKILL.md")
        descs[name] = meta["description"]

    assert check_routes._route_prompt(
        "Run a main-session project supervision plain-language progress check-in and cross-track prioritization.",
        descs,
    ) == "research-lead"
    assert check_routes._route_prompt(
        "用主会话项目主管对话机制做大白话汇报并排查机器坏习惯。",
        descs,
    ) == "research-lead"
    assert check_routes._route_prompt("刚跑完第一组对照结果，你想先看走势还是换个学习率？", descs) == "NONE"
    assert check_routes._route_prompt("Vet this new model architecture and loss function before coding.", descs) == "research-gate"


def test_brief_reminder_and_broken_subroute_anchor_mutation(tmp_path: Path):
    proj = tmp_path / "demo-proj"
    proj.mkdir()
    (proj / "GOAL.md").write_text("# Demo Goal\nVerify clean scaling behavior.\n", encoding="utf-8")
    prof_file = tmp_path / "profile.json"
    prof_file.write_text("{}", encoding="utf-8")
    # (`brief_reminder` legacy hook retired in PR #551; anchor validation below still active)

    # Negative mutation: broken subroute anchor fails check_repo_skill_contracts
    bad_repo = tmp_path / "bad_repo"
    bad_skill = bad_repo / "skills" / "research-lead"
    (bad_skill / "references").mkdir(parents=True)
    (bad_skill / "SKILL.md").write_text((REPO_ROOT / "skills" / "research-lead" / "SKILL.md").read_text(encoding="utf-8"), encoding="utf-8")
    (bad_skill / "references" / "plain-language-and-habits.md").write_text("# Empty\n", encoding="utf-8")
    bad_trig = json.loads((REPO_ROOT / "skills" / "research-lead" / "triggers.json").read_text(encoding="utf-8"))
    bad_trig["subroutes"][0]["ref"] = "references/plain-language-and-habits.md#broken-anchor"
    (bad_skill / "triggers.json").write_text(json.dumps(bad_trig), encoding="utf-8")
    errs = check_routes.check_repo_skill_contracts(bad_repo / "skills", bad_repo)
    assert any("Broken subroute anchor" in e for e in errs)
