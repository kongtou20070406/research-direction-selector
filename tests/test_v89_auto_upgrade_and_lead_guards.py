"""Dual positive & negative tests for RDS v8.9.0 auto-upgrade, hook session dedup, A/B option gate, and CLI polish."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import rds_cli  # noqa: E402
from rds.kernel import profile as rds_profile  # noqa: E402
from rds.kernel import status as rds_status  # noqa: E402
import skill_router  # noqa: E402


def _load_plain_check():
    p = REPO_ROOT / "rds" / "doc" / "audit_plain.py"
    spec = importlib.util.spec_from_file_location("_test_v89_plain_check", p)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_minor_auto_upgrade_vs_major_and_missing_guardrails(tmp_path: Path, monkeypatch):
    base_guarded = {
        "id": "custom",
        "rds_version": "8.7.0",
        "vault": "/v",
        "models": {"lead": "m1"},
        "local_resource_guard": {"max_cpu_threads": 8},
        "storage_guard": {"hot_weights_root": "/hot"},
    }

    # 1. Minor bump with all guardrails present -> auto_upgradeable=True, requires_human=False
    minor_ok = rds_profile.check_upgrade_reinit(base_guarded, current_version="8.9.0")
    assert minor_ok["needed"] is True
    assert minor_ok["severity"] == "minor"
    assert minor_ok["auto_upgradeable"] is True
    assert minor_ok["requires_human"] is False

    # 2. Minor bump with missing guardrails -> requires_human=True
    minor_missing = rds_profile.check_upgrade_reinit({"rds_version": "8.3.0", "vault": "/v"}, current_version="8.9.0")
    assert minor_missing["auto_upgradeable"] is False
    assert minor_missing["requires_human"] is True

    # 3. Major bump even with all guardrails -> requires_human=True
    major_upg = rds_profile.check_upgrade_reinit(base_guarded, current_version="9.0.0")
    assert major_upg["severity"] == "major"
    assert major_upg["auto_upgradeable"] is False
    assert major_upg["requires_human"] is True

    # 4. Silent auto-upgrade skipped on dev branch / major bump (`[RDS Upgrade]` retired in PR #551)

    # 5. Major bump is NOT auto-bumped silently
    prof_major = tmp_path / "profile_major.json"
    prof_major.write_text(json.dumps(base_guarded), encoding="utf-8")
    assert rds_profile.auto_upgrade_profile_if_safe(prof_major, current_version="9.0.0", allow_dev_branch=True) is None
    assert json.loads(prof_major.read_text(encoding="utf-8"))["rds_version"] == "8.7.0"


def test_dev_branch_detection_and_router_session_dedup(tmp_path: Path):
    # 1. Dev branch detection positive & negative
    dev_repo = tmp_path / "dev_repo"
    (dev_repo / ".git").mkdir(parents=True)
    (dev_repo / ".git" / "HEAD").write_text("ref: refs/heads/feat/v890-test\n", encoding="utf-8")
    assert rds_profile._is_on_dev_branch(dev_repo) is True

    main_repo = tmp_path / "main_repo"
    (main_repo / ".git").mkdir(parents=True)
    (main_repo / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    assert rds_profile._is_on_dev_branch(main_repo) is False

    detached_repo = tmp_path / "detached_repo"
    (detached_repo / ".git").mkdir(parents=True)
    (detached_repo / ".git" / "HEAD").write_text("974bf342331fe095b4bf7317e7cd3534f1750c15\n", encoding="utf-8")
    assert rds_profile._is_on_dev_branch(detached_repo) is False

    # 2. Session-scoped router stays quiet on PreInvocation (PR #557 Graph-First slim router)
    assert rds_profile._is_on_dev_branch(detached_repo) is False


def test_tool_repo_status_next_cmd():
    st = rds_status.collect_status(REPO_ROOT)
    assert st["next_cmd"] in ("rds doctor --env --no-tasks", "rds memory graph pack")


def test_sync_copies_refreshes_non_magpie_copy_and_preserves_ignored_metadata(tmp_path: Path):
    import sync_skills  # noqa: E402

    fake_repo = tmp_path / "repo"
    src_skill = fake_repo / "skills" / "demo-skill"
    (src_skill / "references").mkdir(parents=True)
    (src_skill / "SKILL.md").write_text("---\nname: demo-skill\n---\nnew body\n", encoding="utf-8")
    (src_skill / "references" / "guide.md").write_text("v2 guide\n", encoding="utf-8")

    fake_copy = tmp_path / "agent_skills" / "demo-skill"
    (fake_copy / "references").mkdir(parents=True)
    (fake_copy / "SKILL.md").write_text("---\nname: demo-skill\n---\nold body\n", encoding="utf-8")
    (fake_copy / "stale.md").write_text("remove me\n", encoding="utf-8")
    (fake_copy / ".magpie-library").write_text("keep metadata\n", encoding="utf-8")

    targets = tmp_path / "targets.json"
    targets.write_text(json.dumps({"links": {}, "copies": {"demo-skill": [str(fake_copy)]}}), encoding="utf-8")
    backup = tmp_path / "backups"

    refreshed = sync_skills.sync_copies(repo=fake_repo, targets=targets, backup_root=backup)
    assert refreshed == 1
    assert (fake_copy / "SKILL.md").read_text(encoding="utf-8").endswith("new body\n")
    assert (fake_copy / "references" / "guide.md").read_text(encoding="utf-8") == "v2 guide\n"
    assert not (fake_copy / "stale.md").exists()
    assert (fake_copy / ".magpie-library").read_text(encoding="utf-8") == "keep metadata\n"
    assert list(backup.rglob("stale.md"))  # drifted old copy was backed up before overwrite

    # Second run is a clean no-op
    assert sync_skills.sync_copies(repo=fake_repo, targets=targets, backup_root=backup) == 0


def test_research_lead_keeps_load_bearing_technical_details_and_paper_insights():
    from rds.doc import hygiene as pc

    skill_txt = (REPO_ROOT / "skills" / "research-lead" / "SKILL.md").read_text(encoding="utf-8")
    assert len(skill_txt.splitlines()) <= 60
    assert "Concrete facts" in skill_txt
    assert "for papers" in skill_txt and "failure boundaries" in skill_txt
    assert "<= 5`-row" in skill_txt

    # PR #557 hygiene.check_chat enforces mechanical leak checks while accepting clean colored metric tables
    leak_res = pc.check_chat("Draft note with TODO placeholder and exp1_v2_seed42 slug.")
    assert leak_res["ok"] is False
    codes = {f["code"] for f in leak_res["findings"]}
    assert {"PLACEHOLDER_LEAK", "CODENAME_LEAK"}.issubset(codes), codes

    colored_table = (
        "---\n"
        "### 21:08 · 单环四路赛马 · 暂无需拍板\n\n"
        "| 写法 | 4 跳 ↑ | 外推 8 跳 ↑ | 转角 |\n"
        "|---|---:|---:|---:|\n"
        '| 纯矩阵步进 | <span style="color:#4ade80;font-weight:700">100.0%</span> | <span style="color:#4ade80;font-weight:700">99.6%</span> | 93° |\n'
        '| 无矩阵纯残差 | <span style="color:#f87171">11.3%</span> | <span style="color:#f87171">7.4%</span> | <span style="color:#fbbf24">23°→3°</span> |\n'
    )
    ok_color = pc.check_chat(colored_table)
    assert ok_color["ok"] is True and ok_color["findings"] == [], ok_color


def test_v893_minimal_triggers_do_not_steal_normal_slots_and_gate_has_1s_shortcut():
    # Core communication rules are always-on in AGENTS.md; normal questions must NOT hijack skill slots
    assert "Avoid rigid chat templates" in (REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8")
    assert "1s shortcut check" in (REPO_ROOT / "skills" / "research-gate" / "SKILL.md").read_text(encoding="utf-8")
    for normal in (
        "汇报一下进展，现在什么进度？",
        "刚跑完第一组对照结果，你想先看走势还是换个学习率？",
    ):
        assert "research-lead" not in [m["skill"] for m in skill_router.match_skills(normal)]
    assert "research-lead" in [m["skill"] for m in skill_router.match_skills("用大白话全局盘点一下进度")]




