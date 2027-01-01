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

    # 4. Silent auto-upgrade bumps rds_version in place on a minor bump while preserving custom settings, and router emits ZERO upgrade nag
    monkeypatch.setattr(rds_profile, "current_rds_version", lambda *a, **k: "8.9.0")
    prof_p = tmp_path / "profile.json"
    prof_p.write_text(json.dumps(base_guarded), encoding="utf-8")
    hook_out = skill_router.build_hook_output("hello", cwd=tmp_path, profile_path=prof_p)
    assert "[RDS Upgrade]" not in hook_out
    updated = json.loads(prof_p.read_text(encoding="utf-8"))
    assert updated["rds_version"] == "8.9.0"
    assert updated["models"] == {"lead": "m1"} and updated["vault"] == "/v"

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

    # 2. Session-scoped router dedup stops repeated [Matched Skills] and [RDS Upgrade] spam on same-turn tool steps
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "GOAL.md").write_text("# Demo Goal\nTest dedup.\n", encoding="utf-8")
    prof_p = tmp_path / "legacy_prof.json"
    prof_p.write_text(json.dumps({"id": "legacy", "rds_version": "8.3.0", "vault": "/v"}), encoding="utf-8")
    sid = f"test-dedup-{tmp_path.name}"

    step1 = skill_router.build_hook_output("用大白话全局盘点一下进度", cwd=proj, profile_path=prof_p, session_id=sid)
    assert "[Matched Skills]" in step1 and "research-lead" in step1
    assert "[RDS Upgrade]" in step1

    # Same prompt on tool-call continuation step -> neither [Matched Skills] nor [RDS Upgrade] repeats
    step2 = skill_router.build_hook_output("用大白话全局盘点一下进度", cwd=proj, profile_path=prof_p, session_id=sid)
    assert "[Matched Skills]" not in step2
    assert "[RDS Upgrade]" not in step2

    # Different prompt in same session -> fresh skill matches fire, but [RDS Upgrade] still stays deduplicated
    step3 = skill_router.build_hook_output("帮我修一下论文双栏溢出排版", cwd=proj, profile_path=prof_p, session_id=sid)
    assert "[Matched Skills]" in step3 and "latex-typeset" in step3
    assert "[RDS Upgrade]" not in step3


def test_chat_orphan_option_gate_positive_and_negative(tmp_path: Path):
    pc = _load_plain_check()

    # Negative 1 (real-world orphan option bug): "建议选 A" with zero A/B options listed -> CHAT-ORPHAN-OPTION
    chat_bug = (
        "第四版下一步（建议选 A，先打穿小模型再上 50M）\n"
        "- 建议：暂不急着把第四版推上 50M 烧卡，先用本地 5090 花约 6 分钟把小模型加训到 6000 步。"
    )
    res_bug = pc.check_chat(chat_bug, max_chars=800)
    assert any(f["code"] == "CHAT-ORPHAN-OPTION" for f in res_bug["findings"]), res_bug

    # Negative 2 (English): "recommend option A" with only A defined and no B -> CHAT-ORPHAN-OPTION
    en_bug = "Next step: I recommend option A.\n- Option A: train for 6 minutes locally."
    res_en = pc.check_chat(en_bug, max_chars=800)
    assert any(f["code"] == "CHAT-ORPHAN-OPTION" for f in res_en["findings"]), res_en

    # Positive 1: explicit A and B options listed alongside recommendation -> 0 findings
    good_ab = (
        "第四版下一步需要你二选一（建议选 A）：\n"
        "- A：先在本地 5090 加训 6 分钟，确认 8/12 跳跨过顿悟线再上 50M。\n"
        "- B：现在直接上 50M 跑 L4 对照（约 2 小时），承担底层瓶颈未清的风险。"
    )
    res_good = pc.check_chat(good_ab, max_chars=800)
    assert not any(f["code"] == "CHAT-ORPHAN-OPTION" for f in res_good["findings"]), res_good

    # Positive 2: A100 / A 榜 / Appendix A must NOT false-positive
    fp_guard = "刚跑完 A100 上的 A 榜评测，细节记在 Appendix A，本机 5090 目前空闲。"
    res_fp = pc.check_chat(fp_guard, max_chars=800)
    assert res_fp["finding_count"] == 0, res_fp

    # CLI wiring: `rds plain --mode chat --json <file>`
    sample = tmp_path / "reply.txt"
    sample.write_text(good_ab, encoding="utf-8")
    assert rds_cli.main(["plain", "--mode", "chat", "--json", str(sample)]) == 0


def test_tool_repo_status_next_cmd():
    st = rds_status.collect_status(REPO_ROOT)
    assert st["next_cmd"] == "rds doctor --env --no-tasks"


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
    skill_txt = (REPO_ROOT / "skills" / "research-lead" / "SKILL.md").read_text(encoding="utf-8")
    assert len(skill_txt.splitlines()) <= 60
    assert "5 load-bearing technical details" in skill_txt
    assert "reading papers" in skill_txt and "cognitive insights" in skill_txt
    assert "<=5`-row" in skill_txt


def test_v891_compact_table_number_brick_and_standard_ml_terms():
    pc = _load_plain_check()

    # Positive: visual card divider (`---` + single `### HH:MM` header) + blockquote + clean no-pill table -> 0 findings
    clean_mini_table = (
        "---\n"
        "### 20:51 · 5090 第二轮判别 · 暂无需拍板\n\n"
        "> **反直觉发现**：RoPE 不是拦路虎，去 RoPE 后 4 跳仍卡在 25.8%（盲猜线 25%）。\n\n"
        "5090 判别结果（n=256，NLL 1.47–1.66，FP32，1.07B tok）：\n\n"
        "| 结构 | σ_max ↑ | 方向 | 首步梯度 ↑ | T64 漂移 ↓ |\n"
        "|---|---:|---:|---:|---:|\n"
        "| 正交注入 | 1.34 | 2 | 0.1607 | 8e-6 |\n"
        "| 纯残差（无 x0） | 0.51 | 0 | 0.0125 | — |\n"
        "| 覆写+外跳连 | — | 0 | 0.0000 | 绕开核 |\n\n"
        "- **下一步**：已开 5 组拆解（约 8 分钟），出结果再报。"
    )
    ok = pc.check_chat(clean_mini_table, max_chars=500)
    assert ok["finding_count"] == 0, ok

    # Negative 1: >5-row giant table or >=3 headings still triggers CHAT-REPORT-WALL
    big_table = "| A | B |\n|---|---|\n" + "".join(f"| r{i} | {i} |\n" for i in range(6))
    bad_tbl = pc.check_chat(big_table, max_chars=500)
    assert any(f["code"] == "CHAT-REPORT-WALL" for f in bad_tbl["findings"]), bad_tbl
    multi_hdr = "### A\nx\n### B\ny\n### C\nz\n"
    assert any(f["code"] == "CHAT-REPORT-WALL" for f in pc.check_chat(multi_hdr, max_chars=500)["findings"])

    # Negative 2: 200-char prose brick cramming 10+ numbers triggers CHAT-NUMBER-BRICK
    brick = (
        "第四版正交注入单步最大切向放大倍数升至 1.34、放大方向数从 0 涨到 2、首步梯度保留率升至 0.1607，"
        "跑到 64 步几乎零漂移（8 步与 64 步预测分布差 0.000008），8 跳换状态打断 9/12；"
        "纯残差最大放大倍数 0.51，方向 0，梯度保留率 0.0125，打断 0/12；覆写外跳连梯度保留率 0.0000，跨步变化 0.0 度。"
    )
    bad_brick = pc.check_chat(brick, max_chars=500)
    assert any(f["code"] == "CHAT-NUMBER-BRICK" for f in bad_brick["findings"]), bad_brick

    # Negative 3: >=5 inline backtick pills on one prose line triggers CHAT-BACKTICK-SPAM
    pill_spam = "连 4 层模型也卡在 `k1=100%`、`k2=27.0%`，`v4_ortho` 里 `σ_max` 跌到 0.48、`N+` 归零，因为直接重读 `x0`。"
    bad_pills = pc.check_chat(pill_spam, max_chars=500)
    assert any(f["code"] == "CHAT-BACKTICK-SPAM" for f in bad_pills["findings"]), bad_pills

    # Positive 2 (v8.9.4): fixed 3-color inline HTML <span> metric table passes with 0 findings
    colored_table = (
        "---\n"
        "### 21:08 · 单环四路赛马 · 暂无需拍板\n\n"
        "| 写法 | 4 跳 ↑ | 外推 8 跳 ↑ | 转角 |\n"
        "|---|---:|---:|---:|\n"
        '| 纯矩阵步进 | <span style="color:#4ade80;font-weight:700">100.0%</span> | <span style="color:#4ade80;font-weight:700">99.6%</span> | 93° |\n'
        '| 无矩阵纯残差 | <span style="color:#f87171">11.3%</span> | <span style="color:#f87171">7.4%</span> | <span style="color:#fbbf24">23°→3°</span> |\n'
    )
    ok_color = pc.check_chat(colored_table, max_chars=600)
    assert ok_color["finding_count"] == 0, ok_color


def test_v892_workflow_update_hot_reload_into_open_sessions_only(tmp_path: Path):
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "GOAL.md").write_text("# Demo\nHot reload check.\n", encoding="utf-8")
    prof_p = tmp_path / "prof.json"
    prof_p.write_text(json.dumps({"id": "hr", "workflow_update_header": "[工作流热更新]"}), encoding="utf-8")
    upd = tmp_path / "workflow_updates.jsonl"
    upd.write_text(json.dumps({"id": "u1", "date": "2026-12-08", "summary": "old update"}) + "\n", encoding="utf-8")

    sid = f"hot-reload-{tmp_path.name}"
    # 1. Brand-new session must NOT be spammed with historical workflow updates
    out1, _ = skill_router._build_hook_parts("hello", cwd=proj, profile_path=prof_p, session_id=sid, updates_files=[upd])
    assert "[工作流热更新]" not in out1

    # 2. A new update ships while session is open -> delivered ONCE on next hook invocation
    with upd.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"id": "u2", "date": "2026-12-09", "summary": "delta-only reporting active"}) + "\n")
    out2, _ = skill_router._build_hook_parts("next turn", cwd=proj, profile_path=prof_p, session_id=sid, updates_files=[upd])
    assert "[工作流热更新]" in out2 and "u2" in out2 and "u1" not in out2

    # 3. Subsequent turn in same session does NOT repeat u2
    out3, _ = skill_router._build_hook_parts("third turn", cwd=proj, profile_path=prof_p, session_id=sid, updates_files=[upd])
    assert "[工作流热更新]" not in out3

    # 4. Multi-file chronological sort: older private file appended AFTER newer repo file still surfaces newest date
    newer = tmp_path / "repo_updates.jsonl"
    older = tmp_path / "private_updates.jsonl"
    newer.write_text(json.dumps({"id": "20261209-new", "date": "2026-12-09", "summary": "newest delta"}) + "\n", encoding="utf-8")
    older.write_text(json.dumps({"id": "20261203-old", "date": "2026-12-03", "summary": "stale private note"}) + "\n", encoding="utf-8")
    ordered = skill_router._load_workflow_updates(extra_files=[newer, older], include_repo=False)
    assert [u["id"] for u in ordered] == ["20261203-old", "20261209-new"]


def test_v893_minimal_triggers_do_not_steal_normal_slots_and_gate_has_1s_shortcut():
    # Core communication rules are always-on in AGENTS.md; normal questions must NOT hijack skill slots
    assert "### HH:MM" in (REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8")
    assert "1-second CPU trivial-shortcut ceiling" in (REPO_ROOT / "skills" / "research-gate" / "SKILL.md").read_text(encoding="utf-8")
    for normal in (
        "汇报一下进展，现在什么进度？",
        "刚跑完第一组对照结果，你想先看走势还是换个学习率？",
    ):
        assert "research-lead" not in [m["skill"] for m in skill_router.match_skills(normal)]
    assert "research-lead" in [m["skill"] for m in skill_router.match_skills("用大白话全局盘点一下进度")]




