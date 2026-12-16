"""Dual positive & negative tests for RDS v8.8.0 research-lead plain-language skill (adapted from ml-paper-audit)."""

from __future__ import annotations

import importlib.util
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


def _load_plain_check():
    p = REPO_ROOT / "skills" / "research-lead" / "scripts" / "plain_check.py"
    spec = importlib.util.spec_from_file_location("_test_v88_plain_check", p)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_research_lead_contract_and_sync_targets():
    sdir = REPO_ROOT / "skills" / "research-lead"
    sfile = sdir / "SKILL.md"
    ref_file = sdir / "references" / "plain-language-and-habits.md"
    trig_file = sdir / "triggers.json"
    chk_file = sdir / "scripts" / "plain_check.py"
    assert sfile.is_file() and ref_file.is_file() and trig_file.is_file() and chk_file.is_file()

    skill_txt = sfile.read_text(encoding="utf-8-sig")
    ref_txt = ref_file.read_text(encoding="utf-8-sig")
    assert len(skill_txt.splitlines()) <= 60
    assert len(skill_txt.encode("utf-8")) <= 3072
    assert "<=180" not in skill_txt and "<= 180" not in ref_txt
    assert "60s" in skill_txt and "15-20" in skill_txt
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


def test_plain_check_prose_and_chat_positive_and_negative(tmp_path: Path):
    pc = _load_plain_check()

    # Positive prose: clean plain ML text triggers 0 findings
    clean_prose = (
        "Each experiment compares our method with three baselines on two benchmarks. "
        "Therefore, training requires no additional memory, and accuracy increases by 4.2 percent. "
        "Table~\\ref{tab:main} reports the average over three seeds (see Appendix~\\ref{app:a})."
    )
    ok_p = pc.check_prose(clean_prose)
    assert ok_p["finding_count"] == 0, ok_p

    # Negative prose: unsupported significance + evasive spin + long-run rhythm
    long_sent = "Moreover, " + " ".join(["token"] * 33) + "."
    bad_prose = (
        "Our method significantly outperforms every baseline on Benchmark X. "
        "On Benchmark Y, the score is slightly lower yet competitive, showing negligible degradation. "
        + " ".join([long_sent] * 3)
    )
    bad_p = pc.check_prose(bad_prose)
    codes = {f["code"] for f in bad_p["findings"]}
    for expected in ("RHET-UNSUPPORTED-SIGNIFICANT", "RHET-EVASIVE-SPIN", "RHYTHM-LONG-RUN"):
        assert expected in codes, (expected, codes)

    # Positive chat: short plain-language update triggers 0 findings
    clean_chat = (
        "19:08 核对完 6 张在跑卡和 18:21 的代码审查：最快那张 A100 预计 19:32 收尾，本机 5090 空闲。"
        "现在最急的问题是稀疏注意力展开了四维偏置，把 L4 步时拖慢一倍。\n\n"
        "我已接手补录落后 20 小时的状态页并盯 19:32 的收尾结果。"
        "今晚 5090 只需你拍板先做优化器更新幅度对照，还是先测替换注意力实现；我建议先测替换。"
    )
    ok_c = pc.check_chat(clean_chat)
    assert ok_c["finding_count"] == 0, ok_c

    # Negative chat: headings, formula, acronym dump, bold outline, hype
    bad_chat = (
        "### 1. 重大突破汇报\n"
        "- **进展一**：SWA 与 ALiBi 和 GQA 在 TBPTT 下达成 $L(\\theta) = 0.01$ 彻底解决！\n"
        "- **进展二**：完美闭环。\n"
        "- **进展三**：继续冲。\n"
    )
    bad_c = pc.check_chat(bad_chat)
    c_codes = {f["code"] for f in bad_c["findings"]}
    for expected in ("CHAT-FORMULA", "CHAT-ACRONYM-LOAD", "CHAT-REPORT-WALL", "CHAT-BOLD-OUTLINE", "CHAT-HYPE"):
        assert expected in c_codes, (expected, c_codes)

    # CLI smoke on temp file
    sample = tmp_path / "sample.txt"
    sample.write_text(clean_chat, encoding="utf-8")
    assert pc.main(["--mode", "chat", "--json", str(sample)]) == 0


def test_brief_reminder_and_broken_subroute_anchor_mutation(tmp_path: Path):
    proj = tmp_path / "demo-proj"
    proj.mkdir()
    (proj / "GOAL.md").write_text("# Demo Goal\nVerify clean scaling behavior.\n", encoding="utf-8")
    prof_file = tmp_path / "profile.json"
    prof_file.write_text("{}", encoding="utf-8")
    brief_default = experience_brief.build_brief(proj, prompt="check status", profile_path=prof_file)
    assert "常驻大白话底线" not in brief_default
    prof_custom = tmp_path / "profile_custom.json"
    prof_custom.write_text(json.dumps({"brief_reminder": "Custom explicit reminder."}), encoding="utf-8")
    brief_custom = experience_brief.build_brief(proj, prompt="check status", profile_path=prof_custom)
    assert "Custom explicit reminder." in brief_custom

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
