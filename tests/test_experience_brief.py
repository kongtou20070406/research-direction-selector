import json
from pathlib import Path

import pytest

from scripts import experience_brief, skill_router


PROMPT = "alpha beta"
CHECKLIST = "- 开卡先查\n- 结卡沉淀"
STATUS = "- 当前状态"


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def configure(root, cfg):
    write(root / ".agents/brief.json", json.dumps(cfg, ensure_ascii=False))


def write_status(root, extra=""):
    write(root / "STATUS.md", f"- 区外\n<!-- START extra -->\n{STATUS}{extra}\n正文\n<!-- END -->\n- 区外\n")


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "project"
    cwd = root / "cards/active"
    cwd.mkdir(parents=True)
    cfg = {
        "checklist": CHECKLIST,
        "status": {"file": "STATUS.md", "start": "<!-- START", "end": "<!-- END"},
        "knowledge": ["knowledge.jsonl", str(tmp_path / "shared.jsonl")],
        "decisions": {"file": "DECISIONS.md", "recent": 2, "match": 1},
        "memory_dir": "memory",
    }
    configure(root, cfg)
    write_status(root)
    for name, eid, kind, statement in [
        (root / "knowledge.jsonl", "K-001", "dead_end", "alpha 旧路线"),
        (tmp_path / "shared.jsonl", "X-001", "asset", "alpha beta 新资产"),
    ]:
        write(name, json.dumps({"id": eid, "kind": kind, "statement": statement,
                                "scope": "试验范围", "status": "active", "evidence": ["card/001"],
                                "source": "test", "date": "2026-01-01"}))
    write(root / "DECISIONS.md", "\n".join([
        "| 日期 | 决定 | 解释 |",
        "| --- | --- | --- |",
        "| 2026-01-01 | 旧决定 | alpha beta 隐藏解释 |",
        "| 2026-01-02 | 无关决定 | 备注 |",
        "| 2026-01-03 | 倒数第二条 | 备注 |",
        "| 2026-01-04 | 最新 alpha beta " + "长" * 200 + " | 备注 |",
    ]))
    for name, kind, description, body in [
        ("a", "feedback", "只凭正文命中", "alpha beta 私有正文"),
        ("b", "feedback", "alpha 描述命中", "私有正文"),
        ("c", "feedback", "alpha 其次", ""),
        ("d", "feedback", "alpha 淘汰", ""),
        ("e", "project", "alpha beta 排除类型", ""),
    ]:
        write(root / f"memory/{name}.md",
              f"---\nname: {name}\ndescription: {description}\nmetadata:\n  type: {kind}\n---\n\n{body}")
    return root, cwd, cfg


def test_find_config_walks_up(project):
    root, cwd, _ = project
    assert experience_brief.find_config(cwd) == root / ".agents/brief.json"


def test_check_config_and_cli_use_project_config(project, monkeypatch, capsys):
    root, cwd, _ = project
    assert experience_brief.check_config(cwd) == (True, [])
    monkeypatch.chdir(cwd)
    assert experience_brief.main(["--check"]) == 0
    assert capsys.readouterr().out.strip() == f"BRIEF CHECK OK ({root / '.agents/brief.json'})"


@pytest.mark.parametrize(("failure", "message"), [
    ("missing_registry", "knowledge file not found"),
    ("bad_jsonl", "bad JSON"),
    ("wrong_jsonl_type", "expected a JSON object"),
    ("placeholder", "placeholder statement not allowed"),
    ("missing_status_marker", "missing STATUS markers"),
    ("missing_decision", "no valid dated decision table row"),
    ("missing_memory", "memory_dir is not a directory"),
    ("bad_config", "Expecting property name"),
])
def test_check_config_reports_issue(project, capsys, failure, message):
    root, cwd, cfg = project
    registry = root / "knowledge.jsonl"
    if failure == "missing_registry":
        registry.unlink()
    elif failure == "bad_jsonl":
        write(registry, "{unfinished\n")
    elif failure == "wrong_jsonl_type":
        write(registry, "null\n")
    elif failure == "placeholder":
        entry = json.loads(registry.read_text(encoding="utf-8"))
        write(registry, json.dumps({**entry, "statement": "（待结卡填）"}, ensure_ascii=False))
    elif failure == "missing_status_marker":
        write(root / "STATUS.md", "<!-- START -->\n- status\n")
    elif failure == "missing_decision":
        write(root / "DECISIONS.md", "| 日期 | 决定 |\n| 2026-02-30 | bad date |\n")
    elif failure == "missing_memory":
        configure(root, {**cfg, "memory_dir": "missing"})
    elif failure == "bad_config":
        write(root / ".agents/brief.json", "{unfinished\n")

    ok, issues = experience_brief.check_config(cwd)
    assert not ok and any(message in issue for issue in issues)
    assert experience_brief.main(["--check", str(cwd)]) == 1
    assert capsys.readouterr().out.startswith("BRIEF CHECK FAIL\n")


def test_check_config_reports_project_without_config(tmp_path):
    ok, issues = experience_brief.check_config(tmp_path)
    assert not ok and ".agents/brief.json not found" in issues[0]


def test_knowledge_denoising_preserves_technical_hits(project):
    root, cwd, _ = project
    rows = [
        ("K-001", "训练卡 1 和 2"),
        ("K-002", "提升 工作 问题"),
        ("K-010", "bs=128 × 3000 步导致欠训练"),
        ("K-011", "lam_inv 未越过 T64 门槛"),
        ("K-012", "采用 Uniform GDN 后收缩门控更稳定"),
    ]
    write(root / "knowledge.jsonl", "\n".join(json.dumps({
        "id": eid, "kind": "dead_end", "statement": statement, "scope": "试验",
        "status": "active", "evidence": ["card/001"], "source": "test", "date": "2026-01-01",
    }, ensure_ascii=False) for eid, statement in rows))

    casual = experience_brief.build("1,2去做吧 我希望提升工作流的自动化和舒适度", cwd)
    assert "知识库（" not in casual
    assert "K-011" in experience_brief.build("下一步把 lam_inv 再细扫一遍", cwd)
    assert "K-010" in experience_brief.build("改成 bs=128、3000 步", cwd)
    assert "K-012" in experience_brief.build("想看看收缩门控", cwd)


def test_build_includes_ranked_sections(project):
    _, cwd, _ = project
    brief = experience_brief.build(PROMPT, cwd)
    assert brief == experience_brief.build(PROMPT, cwd)
    markers = [CHECKLIST, STATUS, "与本轮相关的禁区不要重复", "K-001［禁区］alpha 旧路线（试验范围）",
               "X-001［跨项目资产］alpha beta 新资产（试验范围）", "2026-01-04｜最新", "2026-01-03｜倒数第二条",
               "2026-01-01｜旧决定", "a｜只凭正文命中", "b｜alpha 描述命中", "c｜alpha 其次"]
    positions = [brief.index(marker) for marker in markers]
    assert positions == sorted(positions)
    assert brief.count("2026-01-04") == 1
    decision = next(line.split("｜", 1)[1] for line in brief.splitlines() if line.startswith("- 2026-01-04"))
    assert len(decision) == 160
    for excluded in ("区外", "正文\n", "隐藏解释", "无关决定", "淘汰", "排除类型", "私有正文"):
        assert excluded not in brief
    assert brief.endswith(experience_brief.REMINDER)


@pytest.mark.parametrize(("omitted", "trimmed", "preserved"), [
    ((), "c｜alpha 其次", ("a｜只凭正文命中", "2026-01-01", "K-001", "X-001")),
    (("memory_dir",), "2026-01-01", ("2026-01-04", "2026-01-03", "K-001", "X-001")),
    (("memory_dir", "decisions"), "X-001", ("K-001",)),
])
def test_length_and_trimming_order(project, omitted, trimmed, preserved):
    root, cwd, cfg = project
    configure(root, {key: value for key, value in cfg.items() if key not in omitted})
    baseline = experience_brief.build(PROMPT, cwd)
    extra = "状" * (1201 - len(baseline))
    write_status(root, extra)
    configure(root, cfg)
    brief = experience_brief.build(PROMPT, cwd)
    assert len(brief) <= 1200
    assert CHECKLIST in brief and STATUS + extra in brief
    assert brief.endswith(experience_brief.REMINDER)
    assert trimmed not in brief
    for expected in preserved:
        assert expected in brief
    if "decisions" in omitted:
        assert "研究者的决定" not in brief
    if "memory_dir" in omitted:
        assert "过往反馈" not in brief


def test_oversized_fixed_sections_still_fit(project):
    root, cwd, cfg = project
    configure(root, {**cfg, "checklist": CHECKLIST + "规" * 1200})
    write_status(root, "状" * 1200)
    brief = experience_brief.build(PROMPT, cwd)
    assert len(brief) <= 1200
    assert CHECKLIST in brief and STATUS in brief
    assert brief.endswith(experience_brief.REMINDER)


def test_automated_or_unconfigured_has_no_brief(project, tmp_path):
    _, cwd, _ = project
    assert experience_brief.build(f"{PROMPT} <task-notification>", cwd) == ""
    assert experience_brief.build(PROMPT, tmp_path / "other") == ""


@pytest.mark.parametrize("mode", ["claude", "agy_cwd", "agy_workspace"])
def test_hooks_combine_independent_context(project, tmp_path, monkeypatch, mode):
    _, cwd, _ = project
    triggers = tmp_path / "skills/sample/triggers.json"
    write(triggers, '{"keywords": ["alpha"]}')
    monkeypatch.setenv("SKILL_ROUTER_ROOTS", str(triggers.parent.parent))

    def run_hook(prompt, directory):
        if mode == "claude":
            result = skill_router.claude_hook({"prompt": prompt, "cwd": str(directory)})
            return result["hookSpecificOutput"]["additionalContext"]
        payload = {"lastUserInput": prompt, "invocationNum": 0, "workspacePaths": [str(directory)]}
        if mode == "agy_cwd":
            payload.update(cwd=str(directory), workspacePaths=[str(tmp_path)])
        assert skill_router.agy_hook({**payload, "invocationNum": 1}) == {}
        result = skill_router.agy_hook(payload)
        return result["injectSteps"][0]["systemMessage"]["systemMessage"]

    combined = run_hook(PROMPT, cwd)
    assert combined.index("[RDS Context Hint]") < combined.index(experience_brief.TITLE)
    assert combined.endswith(experience_brief.build(PROMPT, cwd))
    assert run_hook("无匹配", cwd) == experience_brief.build("无匹配", cwd)
    skill_only = run_hook(PROMPT, tmp_path)
    assert "[RDS Context Hint]" in skill_only and experience_brief.TITLE not in skill_only

    def fail():
        raise RuntimeError("brief unavailable")

    monkeypatch.setattr(skill_router, "_brief_builder", fail)
    assert run_hook(PROMPT, cwd) == skill_only


def test_mode_header_and_validation(project):
    root, cwd, cfg = project
    configure(root, {**cfg, "mode": "paper"})
    assert experience_brief.check_config(cwd) == (True, [])
    brief = experience_brief.build(PROMPT, cwd)
    assert "项目模式：专题成文（paper）" in brief

    configure(root, {**cfg, "mode": "invalid"})
    ok, issues = experience_brief.check_config(cwd)
    assert not ok and any("mode" in issue for issue in issues)


def test_focus_string_and_program_json(project):
    root, cwd, cfg = project
    configure(root, {**cfg, "mode": "program", "focus": "本周主攻方法节"})
    assert experience_brief.check_config(cwd) == (True, [])
    brief = experience_brief.build(PROMPT, cwd)
    assert "项目模式：长期科学探索（program）" in brief
    assert "当前焦点：本周主攻方法节" in brief

    (root / "program.json").write_text(
        json.dumps({"focus": {"note": "当前主攻主论文；支线探索暂搁置"}}, ensure_ascii=False),
        encoding="utf-8",
    )
    configure(root, {**cfg, "mode": "program", "focus": {"program": "program.json"}})
    assert experience_brief.check_config(cwd) == (True, [])
    brief = experience_brief.build(PROMPT, cwd)
    assert "当前焦点：当前主攻主论文；支线探索暂搁置" in brief

    configure(root, {**cfg, "mode": "program", "focus": {"program": "missing.json"}})
    ok, issues = experience_brief.check_config(cwd)
    assert not ok and any("focus.program" in issue for issue in issues)


def test_parallel_sessions_surface_and_conflict(project, tmp_path):
    root, cwd, _ = project
    from scripts import sessions

    baseline = experience_brief.build(PROMPT, cwd)
    assert "活跃并行会话" not in baseline

    sessions.claim(root, "chat-train", task="Card 012", scope=["proj_pkg/"], resources=["gpu:0"])
    sessions.claim(root, "w-kernel", owner="chat-train", task="Kernel", scope=["proj_pkg/engine"])
    sessions.claim(root, "chat-paper", task="Draft §3", scope=["latex/"])
    brief = experience_brief.build(PROMPT, cwd)
    assert "活跃并行会话（勿撞文件/GPU/Git）" in brief
    assert "chat-train [lead]" in brief and "gpu:0" in brief
    assert "  ↳ w-kernel [worker]" in brief
    assert "chat-paper" in brief
    assert "CONFLICT" not in brief
    assert len(brief) <= experience_brief.MAX_CHARS

    # Overlapping force claim surfaces conflict warning
    sessions.claim(root, "chat-eng", task="Kernel", scope=["proj_pkg/engine"], force=True)
    brief_conflict = experience_brief.build(PROMPT, cwd)
    assert "⚠ CONFLICT: chat-eng <-> chat-train" in brief_conflict

    # Linked worktree shares main checkout's sessions.json
    wt = tmp_path / "wt-paper"
    (wt / ".agents").mkdir(parents=True)
    (wt / ".agents" / "brief.json").write_text(json.dumps({"checklist": CHECKLIST, "knowledge": []}), encoding="utf-8")
    (root / ".git" / "worktrees" / "wt-paper").mkdir(parents=True)
    (wt / ".git").write_text(f"gitdir: {root / '.git' / 'worktrees' / 'wt-paper'}\n", encoding="utf-8")
    (root / ".git" / "worktrees" / "wt-paper" / "commondir").write_text("../..\n", encoding="utf-8")
    wt_brief = experience_brief.build(PROMPT, wt)
    assert "chat-train" in wt_brief


def test_session_throttle_wakeup_dedup_and_delta_brief(project, tmp_path, monkeypatch):
    root, cwd, _ = project
    monkeypatch.setenv("SKILL_ROUTER_STATE", str(tmp_path / "router_state.json"))
    sid = "conv-throttle-test"

    r1 = skill_router.agy_hook({"conversationId": sid, "lastUserInput": "继续", "invocationNum": "0", "cwd": str(cwd)})
    m1 = r1["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert experience_brief.TITLE in m1 and "STATUS 自动区" in m1

    assert skill_router.agy_hook({"conversationId": sid, "lastUserInput": "继续", "invocationNum": "0", "cwd": str(cwd)}) == {}
    assert skill_router.agy_hook({"conversationId": sid, "lastUserInput": "1", "invocationNum": "0", "cwd": str(cwd)}) == {}

    r4 = skill_router.agy_hook({"conversationId": sid, "lastUserInput": "看看 alpha 旧路线", "invocationNum": "0", "cwd": str(cwd)})
    assert skill_router.agy_hook({"conversationId": sid, "lastUserInput": "1 改进吧", "invocationNum": "0", "cwd": str(cwd)}) == {}
    m4 = r4["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "[Context Delta]" in m4 and "K-001" in m4 and "X-001" in m4 and experience_brief.TITLE not in m4
    assert "2026-01-01" not in m4 and "a｜只凭正文命中" not in m4

    (root / "STATUS.md").write_text("<!-- START -->\n- 新状态\n<!-- END -->\n", encoding="utf-8")
    r5 = skill_router.agy_hook({"conversationId": sid, "lastUserInput": "看看", "invocationNum": "0", "cwd": str(cwd)})
    m5 = r5["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "[Context Delta]" in m5 and "- 新状态" in m5 and experience_brief.TITLE not in m5
    assert len(m5) < len(m1)

    s1 = skill_router.agy_hook({"conversationId": "conv-skill-cd", "lastUserInput": "改一下摘要", "invocationNum": "0", "cwd": str(cwd)})
    assert "[RDS Context Hint]" in s1["injectSteps"][0]["systemMessage"]["systemMessage"]
    s2 = skill_router.agy_hook({"conversationId": "conv-skill-cd", "lastUserInput": "把摘要再改短点", "invocationNum": "0", "cwd": str(cwd)})
    assert s2 == {}
    s3 = skill_router.agy_hook({"conversationId": "conv-skill-cd", "lastUserInput": "修一下双栏公式溢出和三线表排版", "invocationNum": "0", "cwd": str(cwd)})
    assert "latex-typeset" in s3["injectSteps"][0]["systemMessage"]["systemMessage"]

    h1, _, _ = skill_router._extract_dynamic_lines("活跃并行会话（勿撞文件/GPU/Git）\n- a [lead] | scope: src | 4m ago | run")
    h2, _, _ = skill_router._extract_dynamic_lines("活跃并行会话（勿撞文件/GPU/Git）\n- a [lead] | scope: src | 5m ago | run")
    assert h1 == h2


def test_status_file_focus_superseded_feedback_and_clause_clip(project):
    root, cwd, _ = project
    mem = root / "memory"
    (root / "STATUS.md").write_text(
        "- 当前主攻：ModelX 模拟器在环反事实世界模型（卡片 012–013）\n<!-- START -->\n- 进行中：013\n<!-- END -->\n",
        encoding="utf-8",
    )
    (mem / "superseded_gate.md").write_text(
        "---\nname: old-gate\ndescription: alpha 旧门禁必须过关口 A\ntype: feedback\nsuperseded: true\n---\nalpha\n",
        encoding="utf-8",
    )
    long_dec = "第一分句完整保留不会断在词中间；" * 16 + "最后一段尾巴"
    (root / "DECISIONS.md").write_text(
        f"| 日期 | 研究者原话 | 含义 |\n|---|---|---|\n| 2026-11-30 | alpha | {long_dec} |\n",
        encoding="utf-8",
    )
    cfg = json.loads((root / ".agents/brief.json").read_text(encoding="utf-8"))
    cfg["focus"] = {"file": "STATUS.md", "prefix": "- 当前主攻："}
    (root / ".agents/brief.json").write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")

    ok, issues = experience_brief.check_config(cwd)
    assert ok, issues
    brief = experience_brief.build("看看 alpha 路线", cwd)
    assert "当前焦点：ModelX 模拟器在环反事实世界模型（卡片 012–013）" in brief
    assert "old-gate" not in brief
    assert "；…" in brief or "第一分句完整保留不会断在词中间…" in brief


def test_brief_reminder_plain_anchor_and_profile_override(project, tmp_path, monkeypatch):
    _, cwd, _ = project
    assert experience_brief.REMINDER.isascii()
    assert len(experience_brief.REMINDER.split()) <= 25
    assert "without coined names or hype" in experience_brief.REMINDER

    prof_custom = tmp_path / "profile_custom.json"
    prof_custom.write_text(json.dumps({"brief_reminder": "Custom plain brief anchor."}, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setenv("RDS_PROFILE", str(prof_custom))
    assert experience_brief.build(PROMPT, cwd).endswith("Custom plain brief anchor.")

    prof_empty = tmp_path / "profile_empty.json"
    prof_empty.write_text(json.dumps({"brief_reminder": ""}, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setenv("RDS_PROFILE", str(prof_empty))
    assert "Custom plain brief anchor." not in experience_brief.build(PROMPT, cwd)
    assert experience_brief.REMINDER not in experience_brief.build(PROMPT, cwd)


def test_project_notebook_injection_and_live_refresh(project, tmp_path, monkeypatch):
    root, cwd, cfg = project
    monkeypatch.setenv("SKILL_ROUTER_STATE", str(tmp_path / "router_state.json"))
    (root / "NOTEBOOK.md").write_text(
        "# Project Notebook\n<!-- hidden comment -->\n"
        "## Verified Core Mechanisms\n"
        "- Orthogonal subspace projection U: prevents T=64 drift (+0.12 over unprojected)\n"
        "## Reusable Code & Eval Entrypoints\n"
        "- Eval runner: src/eval_runner.py\n",
        encoding="utf-8",
    )
    configure(root, {**cfg, "notebook": "NOTEBOOK.md"})
    assert experience_brief.check_config(cwd) == (True, [])

    # Even when the prompt contains zero technical keywords ("下一步怎么精简"), NOTEBOOK.md is surfaced!
    r1 = skill_router.agy_hook({"conversationId": "conv-nb", "lastUserInput": "下一步怎么精简", "invocationNum": "0", "cwd": str(cwd)})
    m1 = r1["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "Orthogonal subspace projection U" in m1
    assert "src/eval_runner.py" in m1
    assert "hidden comment" not in m1

    # Updating NOTEBOOK.md mid-session emits ONLY the changed notebook delta instead of re-sending the full brief
    (root / "NOTEBOOK.md").write_text(
        "# Project Notebook\n## Verified Core Mechanisms\n"
        "- Orthogonal subspace projection U: prevents T=64 drift (+0.12 over unprojected)\n"
        "- Zero-residual cancellation g(c, e) - g(c, 0)\n"
        "## Reusable Code & Eval Entrypoints\n"
        "- Eval runner: src/eval_runner.py\n",
        encoding="utf-8",
    )
    r2 = skill_router.agy_hook({"conversationId": "conv-nb", "lastUserInput": "继续看", "invocationNum": "0", "cwd": str(cwd)})
    m2 = r2["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "[Context Delta]" in m2 and experience_brief.TITLE not in m2
    assert "[Verified Core Mechanisms]" in m2 and "Zero-residual cancellation" in m2
    assert "src/eval_runner.py" not in m2 and "STATUS 自动区" not in m2
    assert len(m2) < len(m1)

    # Missing configured notebook fails check_config cleanly
    configure(root, {**cfg, "notebook": "MISSING_NB.md"})
    ok, issues = experience_brief.check_config(cwd)
    assert not ok and any("notebook file not found" in i for i in issues)


def test_cross_project_hook_suppresses_self_echo_and_filler_noise_but_recalls_on_intent(project, tmp_path):
    root, cwd, cfg = project
    cross_file = tmp_path / "跨项目.jsonl"
    rows = [
        {"id": "X-010", "kind": "asset", "statement": "自家项目已沉淀的均匀深度采样", "scope": "project：内部范围",
         "status": "active", "evidence": ["card/010"], "source": "project/card010", "date": "2026-11-26"},
        {"id": "X-011", "kind": "asset", "statement": "可微单调铰链 softplus 辅助损失", "scope": "BioProj；project 卡片 047 拟吸纳",
         "status": "active", "evidence": ["notes.md"], "source": "BioProj", "date": "2026-11-24"},
    ]
    write(cross_file, "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n")
    configure(root, {**cfg, "knowledge": ["knowledge.jsonl", str(cross_file)]})

    # 1. Generic meta words ("吸纳一下", "贡献", "把新实验补进论文正文") must NOT trigger stale scope notes or random assets
    b_meta = experience_brief.build("1234来吧 吸纳一下 贡献的话提pr吧", cwd)
    assert "X-011" not in b_meta and "X-010" not in b_meta
    b_paper = experience_brief.build("把新实验补进论文正文", cwd)
    assert "X-011" not in b_paper and "X-010" not in b_paper

    # 2. Explicit cross-project query recalls external BioProj asset (X-011) while suppressing self-echo (X-010 from project/*)
    b_cross = experience_brief.build("看看跨项目资产里有什么能迁移过来的", cwd)
    assert "X-011" in b_cross and "X-010" not in b_cross

    # 3. Genuine technical term ("单调铰链" / "softplus") recalls X-011 directly
    b_tech = experience_brief.build("想试试单调铰链 softplus 约束", cwd)
    assert "X-011" in b_tech and "X-010" not in b_tech


def test_external_vault_own_project_registry_is_not_suppressed(tmp_path):
    """Centralized <vault>/知识库/_数据/<project>.jsonl outside repo root must keep own entries (incl. asset)."""
    repo = tmp_path / "demo_tool"
    repo.mkdir()
    vault_data = tmp_path / "vault" / "知识库" / "_数据"
    own_reg = vault_data / "demo_tool.jsonl"
    cross_reg = vault_data / "跨项目.jsonl"
    write(own_reg, "\n".join([
        json.dumps({"id": "K-001", "kind": "asset", "statement": "蓝图引擎 blueprint 入口", "scope": "demo_tool",
                    "status": "active", "evidence": ["README.md"], "source": "demo_tool", "date": "2026-12-04"}, ensure_ascii=False),
        json.dumps({"id": "K-002", "kind": "dead_end", "statement": "禁区：不能跳过校验", "scope": "demo_tool",
                    "status": "active", "evidence": ["README.md"], "source": "demo_tool", "date": "2026-12-04"}, ensure_ascii=False),
    ]) + "\n")
    write(cross_reg, "\n".join([
        json.dumps({"id": "X-001", "kind": "asset", "statement": "自家镜像 blueprint 应去重", "scope": "全局",
                    "status": "active", "evidence": ["README.md"], "source": "demo_tool/pr1", "date": "2026-12-04"}, ensure_ascii=False),
        json.dumps({"id": "X-002", "kind": "asset", "statement": "他山之石 blueprint 参考", "scope": "全局",
                    "status": "active", "evidence": ["README.md"], "source": "other_proj", "date": "2026-12-04"}, ensure_ascii=False),
    ]) + "\n")
    configure(repo, {
        "project": "demo_tool",
        "mode": "probe",
        "knowledge": [str(own_reg), str(cross_reg)],
        "checklist": "- 遵守规范",
    })
    brief = experience_brief.build("看看 blueprint 入口和校验", repo)
    assert "K-001" in brief and "K-002" in brief
    assert "X-002" in brief and "X-001" not in brief


def test_compaction_cycle_section_delta_and_cli_delta_mode(project, tmp_path, monkeypatch, capsys):
    root, cwd, _ = project
    monkeypatch.setenv("SKILL_ROUTER_STATE", str(tmp_path / "router_state.json"))
    tr = tmp_path / "transcript.jsonl"
    tr.write_text('{"type":"USER_INPUT","text":"init"}\n', encoding="utf-8")
    sid = "conv-compact-delta"

    # Turn 1: full brief emitted on first turn of cycle 0.
    r1 = skill_router.agy_hook({"conversationId": sid, "lastUserInput": "检查项目状态", "invocationNum": "0", "cwd": str(cwd), "transcriptPath": str(tr)})
    m1 = r1["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert experience_brief.TITLE in m1 and "STATUS 自动区" in m1

    # Turn 2: appending a decision emits only that new decision line, not the full brief.
    with (root / "DECISIONS.md").open("a", encoding="utf-8") as fh:
        fh.write("\n| 2026-12-03 | 保留主线验证 | 备注 |\n")
    r2 = skill_router.agy_hook({"conversationId": sid, "lastUserInput": "看看进展", "invocationNum": "0", "cwd": str(cwd), "transcriptPath": str(tr)})
    m2 = r2["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "[Context Delta]" in m2 and "2026-12-03｜保留主线验证" in m2
    assert experience_brief.TITLE not in m2 and "STATUS 自动区" not in m2

    # Turn 3: removing a line from STATUS emits a concise removal marker.
    (root / "STATUS.md").write_text("<!-- START -->\n<!-- END -->\n", encoding="utf-8")
    r3 = skill_router.agy_hook({"conversationId": sid, "lastUserInput": "再查一次", "invocationNum": "0", "cwd": str(cwd), "transcriptPath": str(tr)})
    m3 = r3["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "[Context Delta]" in m3 and "[已移除]" in m3 and experience_brief.TITLE not in m3

    # Turn 4: compaction checkpoint arrives -> full brief is re-emitted once to restore grounding.
    with tr.open("a", encoding="utf-8") as fh:
        fh.write('{"type":"CHECKPOINT","summary":"compacted"}\n')
    r4 = skill_router.agy_hook({"conversationId": sid, "lastUserInput": "压缩后继续", "invocationNum": "0", "cwd": str(cwd), "transcriptPath": str(tr)})
    m4 = r4["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert experience_brief.TITLE in m4 and "2026-12-03｜保留主线验证" in m4

    # Turn 5: same new compaction cycle, no changes -> 0 bytes emitted.
    assert skill_router.agy_hook({"conversationId": sid, "lastUserInput": "好", "invocationNum": "0", "cwd": str(cwd), "transcriptPath": str(tr)}) == {}

    # Standalone CLI --cwd --delta --session --cycle behaves consistently outside agy hooks.
    state_file = tmp_path / "brief_cli_state.json"
    assert experience_brief.main(["--cwd", str(cwd), "--delta", "--session", "cli1", "--cycle", "c1", "--state-file", str(state_file)]) == 0
    out1 = capsys.readouterr().out
    assert experience_brief.TITLE in out1

    assert experience_brief.main(["--cwd", str(cwd), "--delta", "--session", "cli1", "--cycle", "c1", "--state-file", str(state_file)]) == 0
    assert capsys.readouterr().out == ""

    (root / "STATUS.md").write_text("<!-- START -->\n- 卡片 014 启动\n<!-- END -->\n", encoding="utf-8")
    assert experience_brief.main(["--cwd", str(cwd), "--delta", "--session", "cli1", "--cycle", "c1", "--state-file", str(state_file)]) == 0
    out3 = capsys.readouterr().out
    assert "[Context Delta]" in out3 and "卡片 014 启动" in out3 and experience_brief.TITLE not in out3

    assert experience_brief.main(["--cwd", str(cwd), "--delta", "--session", "cli1", "--cycle", "c2", "--state-file", str(state_file)]) == 0
    out4 = capsys.readouterr().out
    assert experience_brief.TITLE in out4 and "卡片 014 启动" in out4


def test_project_patches_surfaced_only_when_nonempty_and_bootstrap_contract(project, tmp_path, monkeypatch, capsys):
    from scripts import bootstrap

    root, cwd, _ = project
    monkeypatch.setenv("SKILL_ROUTER_STATE", str(tmp_path / "router_patches.json"))

    # Empty or README-only .agents/patches/ adds 0 chars
    base = experience_brief.build("继续", cwd)
    assert "Project Patches" not in base
    pdir = root / ".agents" / "patches"
    pdir.mkdir(parents=True, exist_ok=True)
    (pdir / "README.md").write_text("# Patches\n", encoding="utf-8")
    assert experience_brief.build("继续", cwd) == base

    # Adding a real patch file surfaces its filename and emits a Context Delta
    r1 = skill_router.agy_hook({"conversationId": "conv-patch", "lastUserInput": "开始", "invocationNum": "0", "cwd": str(cwd)})
    assert "Project Patches" not in r1["injectSteps"][0]["systemMessage"]["systemMessage"]
    (pdir / "colab_fix.sh").write_text("# @rds-patch id=p1\n", encoding="utf-8")
    with_patch = experience_brief.build("继续", cwd)
    assert "Project Patches (.agents/patches/)" in with_patch and "colab_fix.sh" in with_patch
    r2 = skill_router.agy_hook({"conversationId": "conv-patch", "lastUserInput": "继续", "invocationNum": "0", "cwd": str(cwd)})
    assert "colab_fix.sh" in r2["injectSteps"][0]["systemMessage"]["systemMessage"]

    # bootstrap.init_project records "project": name, and full preset prints skill_router.py agy
    proj_dir = tmp_path / "my_folder"
    res = bootstrap.init_project(proj_dir, name="CustomProject", mode="probe", vault=None)
    assert res["ok"]
    bcfg = json.loads((proj_dir / ".agents" / "brief.json").read_text(encoding="utf-8"))
    assert bcfg["project"] == "CustomProject"

    fake_repo = tmp_path / "fake_rds"
    (fake_repo / "skills" / "demo").mkdir(parents=True)
    (fake_repo / "skills" / "demo" / "SKILL.md").write_text("---\nname: demo\n---\n", encoding="utf-8")
    (fake_repo / ".git" / "hooks").mkdir(parents=True)
    fake_home = tmp_path / "fake_home"
    (fake_home / ".claude" / "skills").mkdir(parents=True)
    bootstrap.run_setup(
        home=fake_home, repo=fake_repo, preset="full", non_interactive=True,
        pointer_path=fake_home / ".config" / "rds" / "profile_path",
    )
    out = capsys.readouterr().out
    assert "skill_router.py agy" in out and "experience_brief.py --cwd" not in out


def test_registered_vault_sources_fallback_for_frozen_archive_repo(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    data_dir = vault / "知识库" / "_数据"
    data_dir.mkdir(parents=True)
    active_paper = tmp_path / "ActiveWorkspace" / "paper_demo"
    (active_paper / ".agents").mkdir(parents=True)
    (active_paper / "NOTEBOOK.md").write_text("# DemoProj Notebook\n- Frozen archive: do not edit FrozenArchive\n", encoding="utf-8")
    (active_paper / ".agents" / "brief.json").write_text(
        json.dumps({"project": "DemoProj", "mode": "paper", "notebook": "NOTEBOOK.md", "knowledge": [], "checklist": "- DemoProj rules"}, ensure_ascii=False),
        encoding="utf-8",
    )
    frozen_repo = tmp_path / "FrozenArchive"
    (frozen_repo / "code").mkdir(parents=True)
    assert not (frozen_repo / ".agents").exists()

    (data_dir / "项目.json").write_text(
        json.dumps({
            "DemoProj": {
                "role": "research",
                "status": "active",
                "mode": "paper",
                "root": active_paper.as_posix(),
                "sources": [frozen_repo.as_posix()],
            }
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    prof = tmp_path / "profile.json"
    prof.write_text(json.dumps({"vault": vault.as_posix()}, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setenv("RDS_PROFILE", str(prof))

    resolved = experience_brief.find_config(frozen_repo / "code")
    assert resolved == (active_paper / ".agents" / "brief.json").resolve()
    assert experience_brief.check_config(frozen_repo) == (True, [])
    rendered = experience_brief.build("查看配置", frozen_repo / "code")
    assert "Frozen archive: do not edit FrozenArchive" in rendered
    assert not (frozen_repo / ".agents").exists()


def test_top3_knowledge_protected_under_1500_and_1200_char_pressure(tmp_path, monkeypatch):
    from scripts import sessions

    root = tmp_path / "pressure_proj"
    cwd = root / "src"
    cwd.mkdir(parents=True)
    own_reg = root / "knowledge.jsonl"
    shared_reg = tmp_path / "跨项目.jsonl"

    write(own_reg, "\n".join([
        json.dumps({"id": "K-001", "kind": "dead_end", "statement": "alpha beta gamma 禁区路线会导致深步发散",
                    "scope": "主实验", "status": "active", "evidence": ["card/001"], "source": "pressure_proj",
                    "date": "2026-12-01", "tags": ["alpha", "beta"]}, ensure_ascii=False),
        json.dumps({"id": "K-002", "kind": "primitive", "statement": "alpha beta 零偏置门控保持稳态收敛",
                    "scope": "主实验", "status": "active", "evidence": ["card/002"], "source": "pressure_proj",
                    "date": "2026-12-02", "tags": ["alpha"]}, ensure_ascii=False),
        json.dumps({"id": "K-003", "kind": "dead_end", "statement": "alpha 低分次要禁区一",
                    "scope": "支线", "status": "active", "evidence": ["card/003"], "source": "pressure_proj",
                    "date": "2026-12-02"}, ensure_ascii=False),
        json.dumps({"id": "K-004", "kind": "primitive", "statement": "alpha 低分次要原语二",
                    "scope": "支线", "status": "active", "evidence": ["card/004"], "source": "pressure_proj",
                    "date": "2026-12-02"}, ensure_ascii=False),
    ]) + "\n")
    write(shared_reg, json.dumps({
        "id": "X-009", "kind": "asset", "statement": "alpha beta 跨项目融合核静态预算检查器",
        "scope": "通用算子优化", "status": "active", "evidence": ["README.md"], "source": "other_repo",
        "date": "2026-12-03", "tags": ["alpha", "beta"],
    }, ensure_ascii=False) + "\n")

    nb_lines = [
        "# Shared Notebook",
        "## Verified Core Mechanisms",
        "- Core mechanism 1: zero-residual cancellation keeps exact fixed point across rollout steps (" + ("稳" * 70) + ")",
        "- Core mechanism 2: orthogonal subspace projection prevents tangential drift at depth 64 (" + ("正" * 70) + ")",
        "- Core mechanism 3: unbiased affine modulation preserves unit feature transmission at init (" + ("调" * 70) + ")",
        "## Reusable Code & Eval Entrypoints",
        "- Runner entrypoint: src/unified_runner.py and src/eval_suite.py with paired bootstrap CI (" + ("入" * 80) + ")",
    ]
    nb_text = "\n".join(nb_lines) + "\n"
    assert len(nb_text) >= 650
    write(root / "NOTEBOOK.md", nb_text)
    write(root / "STATUS.md", "<!-- START -->\n- 进行中：010 进行中、011 进行中\n- 知识库：原语 8 条、禁区 12 条\n<!-- END -->\n")
    write(root / "DECISIONS.md", "| 日期 | 决定 | 备注 |\n|---|---|---|\n| 2026-12-01 | alpha beta 历史决定 " + ("决" * 120) + " | x |\n")
    write(root / "memory/fb1.md", "---\nname: fb1\ndescription: alpha beta 历史反馈冗长描述\ntype: feedback\n---\nalpha beta\n")
    write(root / ".agents/patches/submit_helper.py", "# helper\n")

    sessions.claim(root, "sess-a", task="Card 010 training", scope=["src/train"], resources=["gpu:0"])
    sessions.claim(root, "sess-b", task="Paper tables", scope=["latex/"])
    sessions.claim(root, "sess-c", task="Overlap", scope=["src/train"], force=True)

    configure(root, {
        "project": "pressure_proj",
        "mode": "program",
        "focus": "验证主线多步稳定性与算子吞吐优化",
        "checklist": "- 开卡先查知识库\n- 结卡沉淀经验",
        "notebook": "NOTEBOOK.md",
        "status": {"file": "STATUS.md", "start": "<!-- START", "end": "<!-- END"},
        "knowledge": ["knowledge.jsonl", str(shared_reg)],
        "decisions": {"file": "DECISIONS.md", "recent": 1, "match": 1},
        "memory_dir": "memory",
    })

    prof_1500 = tmp_path / "prof_1500.json"
    prof_1500.write_text(json.dumps({"max_chars": 1500}), encoding="utf-8")
    monkeypatch.setenv("RDS_PROFILE", str(prof_1500))

    b1500 = experience_brief.build("检查 alpha beta gamma 方案", cwd)
    assert len(b1500) <= 1500
    for top_id in ("K-001", "K-002", "X-009"):
        assert top_id in b1500
    assert "⚠ CONFLICT:" in b1500
    assert "Core mechanism 1" in b1500
    parsed_1500 = experience_brief.parse_sections(b1500)
    nb_kept_chars = sum(len(ln) + 1 for ln in parsed_1500["sections"]["notebook"])
    assert nb_kept_chars >= 300

    monkeypatch.delenv("RDS_PROFILE", raising=False)
    b1200 = experience_brief.build("检查 alpha beta gamma 方案", cwd)
    assert len(b1200) <= 1200
    for top_id in ("K-001", "K-002", "X-009"):
        assert top_id in b1200
    assert "⚠ CONFLICT:" in b1200


def test_empty_hit_research_coding_fallback_and_pointer(project, tmp_path):
    root, cwd, cfg = project
    write(root / "knowledge.jsonl", "\n".join([
        json.dumps({"id": "K-001", "kind": "dead_end", "statement": "旧禁区一", "scope": "s1",
                    "status": "active", "evidence": ["card/001"], "source": "project", "date": "2026-01-01"}, ensure_ascii=False),
        json.dumps({"id": "K-002", "kind": "dead_end", "statement": "近期禁区二", "scope": "s2",
                    "status": "active", "evidence": ["card/002"], "source": "project", "date": "2026-01-02"}, ensure_ascii=False),
        json.dumps({"id": "K-003", "kind": "dead_end", "statement": "最新禁区三", "scope": "s3",
                    "status": "active", "evidence": ["card/003"], "source": "project", "date": "2026-01-03"}, ensure_ascii=False),
    ]) + "\n")

    coding_brief = experience_brief.build("Implement a new regularizer in model_block.py and run ablation training", cwd)
    assert "K-003［禁区］最新禁区三" in coding_brief
    assert "K-002［禁区］近期禁区二" in coding_brief
    assert "K-001" not in coding_brief
    assert "knowledge.py" in coding_brief and "search" in coding_brief and "ingest-markdown" in coding_brief
    assert (root / "knowledge.jsonl").as_posix() in coding_brief

    # Even when the registry has zero dead_ends, a research/coding prompt still surfaces the actionable CLI pointer
    empty_dead_reg = tmp_path / "only_prim.jsonl"
    write(empty_dead_reg, json.dumps({
        "id": "K-010", "kind": "primitive", "statement": "已验证原语", "scope": "s",
        "status": "active", "evidence": ["card/010"], "source": "project", "date": "2026-01-05",
    }, ensure_ascii=False) + "\n")
    configure(root, {**cfg, "knowledge": [str(empty_dead_reg)]})
    ptr_only = experience_brief.build("设计下一张实验卡验证新的超参学习率调度", cwd)
    assert empty_dead_reg.as_posix() in ptr_only and "knowledge.py" in ptr_only


def test_natural_cross_project_surfacing_and_lexical_recall(tmp_path):
    repo = tmp_path / " alpha_repo".strip()
    repo.mkdir()
    own_reg = repo / "knowledge.jsonl"
    cross_reg = tmp_path / "跨项目.jsonl"

    # 6 own entries with low score=1 on generic shared token "算子", trying to crowd out cross-project hits
    own_rows = [
        {"id": f"K-00{i}", "kind": "primitive", "statement": f"内部算子记录 {i}", "scope": "local",
         "status": "active", "evidence": [f"card/00{i}"], "source": "alpha_repo", "date": "2026-12-01"}
        for i in range(1, 7)
    ]
    write(own_reg, "\n".join(json.dumps(r, ensure_ascii=False) for r in own_rows) + "\n")
    write(cross_reg, "\n".join([
        json.dumps({"id": "X-021", "kind": "asset", "statement": "块稀疏多模式融合核模板",
                    "scope": "2D 稀疏注意力加速", "status": "active", "evidence": ["kernel.py"],
                    "source": "other_proj", "date": "2026-12-04", "tags": ["triton", "block-sparse"]}, ensure_ascii=False),
        json.dumps({"id": "X-039", "kind": "practice", "statement": "阻尼与零残差不动点可避免盲目多轮漂移",
                    "scope": "通用循环推理", "status": "active", "evidence": ["note.md"],
                    "source": "other_proj", "date": "2026-12-04", "tags": ["零残差", "不动点"]}, ensure_ascii=False),
    ]) + "\n")
    configure(repo, {"project": "alpha_repo", "knowledge": ["knowledge.jsonl", str(cross_reg)], "checklist": "- 规范"})

    # Without saying "他山之石" or "跨项目", tag + compound subtoken ("block_sparse" -> "block", "sparse") surfaces X-021
    b_triton = experience_brief.build("写一个 block_sparse triton 算子", repo)
    assert "X-021" in b_triton

    # Project-specific bilingual synonyms loaded from knowledge_synonyms.json surface X-039 naturally
    write(
        repo / ".agents" / "knowledge_synonyms.json",
        json.dumps({"groups": [["damped", "阻尼"], ["residual", "残差"], ["fixpoint", "不动点"]]}, ensure_ascii=False),
    )
    b_bilingual = experience_brief.build("check damped residual fixpoint stability", repo)
    assert "X-039" in b_bilingual

    # File extension ".py" must not spuriously match unrelated "kernel.py" entries
    b_py = experience_brief.build("看看 unrelated_widget.py", repo)
    assert "X-021" not in b_py


def test_knowledge_ingest_markdown_and_from_card_cli(tmp_path, capsys):
    kn = experience_brief._knowledge()
    local_reg = tmp_path / "proj.jsonl"
    shared_reg = tmp_path / "跨项目.jsonl"

    card_md = tmp_path / "048_ablation_demo.md"
    write(card_md, "\n".join([
        "# 卡片 048：示例实验",
        "",
        "## 结卡沉淀",
        "",
        "- **保留的原语**：",
        "  - 零偏置门控在深步保持稳定｜范围：DemoEnv s42",
        "- **排除的做法**：",
        "  - 无阻尼大步长导致发散｜范围：DemoEnv T=64",
        "- **跨项目可复用**：",
        "  - 单进程随机穿插配对测速消除缓存冷热偏差｜范围：通用 CPU 延迟评测",
    ]) + "\n")

    assert kn.main([
        "ingest-markdown", str(local_reg), "--from-card", str(card_md),
        "--shared-file", str(shared_reg), "--source", "demo_proj", "--require-filled",
    ]) == 0
    out1 = capsys.readouterr().out
    assert "KNOWLEDGE_INGEST" in out1 and '"K-001"' in out1 and '"K-002"' in out1 and '"X-001"' in out1

    # Re-running via `add --from-card` is idempotent and backward-compatible
    assert kn.main([
        "add", str(local_reg), "--from-card", str(card_md),
        "--shared-file", str(shared_reg), "--source", "demo_proj",
    ]) == 0
    out2 = capsys.readouterr().out
    assert '"exists": ["K-001", "K-002", "X-001"]' in out2

    # Ingesting NOTEBOOK.md extracts Verified Core Mechanisms & Pitfalls while skipping entrypoints
    nb_md = tmp_path / "NOTEBOOK.md"
    write(nb_md, "\n".join([
        "# Project Notebook",
        "## Verified Core Mechanisms",
        "- Orthogonal projection prevents tangential drift｜范围：All envs",
        "## Reusable Code & Eval Entrypoints",
        "- Main runner: src/run.py",
        "## Pitfalls & Dead Ends",
        "- Unbounded step size diverges at T=256",
    ]) + "\n")
    assert kn.main(["ingest-markdown", str(local_reg), str(nb_md), "--source", "demo_proj"]) == 0
    capsys.readouterr()

    local_entries = kn.load(local_reg)
    assert len(local_entries) == 4
    assert all("src/run.py" not in e["statement"] for e in local_entries)
    assert kn.main(["check", str(local_reg), str(shared_reg)]) == 0


def test_detect_foreign_project_root_positive_and_ignore_rules(tmp_path, monkeypatch):
    cwd_root = tmp_path / "ocean_sim"
    (cwd_root / "src").mkdir(parents=True)
    configure(cwd_root, {"project": "ocean_sim", "checklist": "- Ocean checklist"})

    foreign_git = tmp_path / "signal_eval"
    (foreign_git / ".git").mkdir(parents=True)
    manifest = foreign_git / "data" / "split_manifest.json"
    write(manifest, '{"splits": []}\n')

    foreign_pyproj = tmp_path / "advisor_pkg"
    write(foreign_pyproj / "pyproject.toml", "[project]\nname = 'advisor'\n")
    write(foreign_pyproj / "src" / "main.py", "print('ok')\n")

    vault_dir = tmp_path / "vault_root"
    kb_file = vault_dir / "知识库" / "_数据" / "shared.jsonl"
    write(kb_file, "{}\n")

    prof_dir = tmp_path / "profile_store"
    prof_file = prof_dir / "profile.json"
    collab_ref = prof_dir / "private_refs" / "COLLABORATION.md"
    write(collab_ref, "# Rules\n")
    write(prof_file, json.dumps({"locale": "zh", "vault": vault_dir.as_posix()}, ensure_ascii=False))
    monkeypatch.setenv("RDS_PROFILE", str(prof_file))

    brain_note = tmp_path / ".gemini" / "antigravity" / "brain" / "conv1" / "plan.md"
    write(brain_note, "# Plan\n")
    appdata_log = tmp_path / "AppData" / "Local" / "run.log"
    write(appdata_log, "log\n")
    shared_skill = tmp_path / ".agents" / "skills" / "demo" / "SKILL.md"
    write(shared_skill, "---\nname: demo\n---\n")

    # 1. Single foreign repo mentioned via root + nested file (with Chinese punctuation & mixed slashes)
    p_single = f"工作区 `{foreign_git}`，请检查 {manifest.as_posix()}，顺便看{foreign_git}的代码"
    assert experience_brief.detect_foreign_project_root(p_single, cwd_root) == foreign_git.resolve()

    # 2. Mentioning rds-v7 helper script alongside foreign repo still resolves to the single foreign repo
    rds_doctor = experience_brief._RDS_ROOT / "scripts" / "doctor.py"
    p_with_rds = f"用 {rds_doctor} 检查 {foreign_pyproj.as_posix()}/src/main.py"
    assert experience_brief.detect_foreign_project_root(p_with_rds, cwd_root) == foreign_pyproj.resolve()

    # 3. Ignored paths: cwd itself, rds-v7, profile/private_refs, Vault/知识库, .gemini/brain, AppData, .agents, nonexistent
    for ignored_prompt in (
        f"检查当前仓库 {cwd_root / 'src'}",
        f"运行 {rds_doctor}",
        f"读取 {prof_file} 与 {collab_ref}",
        f"同步 {kb_file}",
        f"查看 {brain_note} 和 {appdata_log} 以及 {shared_skill}",
        f"打开不存在的路径 {(tmp_path / 'ghost_repo' / 'src' / 'app.py').as_posix()}",
    ):
        assert experience_brief.detect_foreign_project_root(ignored_prompt, cwd_root) is None, ignored_prompt

    # 4. Multiple distinct foreign repos in one comparison prompt -> ambiguous, returns None
    p_multi = f"对比 {foreign_git} 与 {foreign_pyproj / 'src' / 'main.py'}"
    assert experience_brief.detect_foreign_project_root(p_multi, cwd_root) is None


def test_foreign_workspace_mismatch_suppresses_cwd_ledger_and_switches_cleanly(tmp_path, monkeypatch):
    from scripts import sessions

    monkeypatch.setenv("SKILL_ROUTER_STATE", str(tmp_path / "router_mismatch.json"))
    cwd_root = tmp_path / "ocean_sim"
    cwd_root.mkdir()
    own_kb = cwd_root / "ocean_kb.jsonl"
    cross_kb = tmp_path / "跨项目.jsonl"
    write(own_kb, json.dumps({
        "id": "K-001", "kind": "dead_end", "statement": "潜航器水动力 alpha 禁区",
        "scope": "ocean_sim", "status": "active", "evidence": ["card/001"], "source": "ocean_sim", "date": "2026-12-01",
    }, ensure_ascii=False) + "\n")
    write(cross_kb, json.dumps({
        "id": "X-008", "kind": "asset", "statement": "跨项目频谱 kalman alpha 校验原语",
        "scope": "通用信号处理", "status": "active", "evidence": ["note.md"], "source": "ext_lab",
        "date": "2026-12-02", "tags": ["alpha", "kalman"],
    }, ensure_ascii=False) + "\n")
    write(cwd_root / "NOTEBOOK.md", "# Ocean Notebook\n## Verified\n- Submarine hull damping gamma=0.25\n")
    write(cwd_root / "STATUS.md", "<!-- START -->\n- 进行中：071 潜航器规划\n<!-- END -->\n")
    write(cwd_root / ".agents" / "patches" / "sub_patch.py", "# ocean patch\n")
    sessions.claim(cwd_root, "sess-sub", task="Submarine eval", scope=["ocean_pkg/"])
    configure(cwd_root, {
        "project": "ocean_sim",
        "mode": "program",
        "checklist": "- 潜航器专属门禁",
        "notebook": "NOTEBOOK.md",
        "status": {"file": "STATUS.md", "start": "<!-- START", "end": "<!-- END"},
        "knowledge": ["ocean_kb.jsonl", str(cross_kb)],
    })

    # Unconfigured foreign repo (has .git + data file, no .agents/brief.json)
    unconf_repo = tmp_path / "signal_eval"
    (unconf_repo / ".git").mkdir(parents=True)
    split_json = unconf_repo / "data" / "split_manifest.json"
    write(split_json, "{}\n")

    # Configured foreign repo (has its own .agents/brief.json + NOTEBOOK.md + STATUS.md)
    conf_repo = tmp_path / "advisor_app"
    (conf_repo / "src").mkdir(parents=True)
    write(conf_repo / "NOTEBOOK.md", "# Advisor Notebook\n## Core\n- Advisor tariff table invariant\n")
    write(conf_repo / "STATUS.md", "<!-- START -->\n- 进行中：ADV-03\n<!-- END -->\n")
    configure(conf_repo, {
        "project": "advisor_app",
        "mode": "paper",
        "checklist": "- Advisor checklist",
        "notebook": "NOTEBOOK.md",
        "status": {"file": "STATUS.md", "start": "<!-- START", "end": "<!-- END"},
        "knowledge": [],
    })

    # ZH locale check
    prof_zh = tmp_path / "prof_zh.json"
    write(prof_zh, json.dumps({"locale": "zh"}, ensure_ascii=False))
    monkeypatch.setenv("RDS_PROFILE", str(prof_zh))

    # 1a. Unconfigured foreign repo with no KB match -> exact 1-line warning, zero ocean_sim leak
    b_unconf_plain = experience_brief.build(f"工作区 `{unconf_repo}`，读取 `{split_json}`", cwd_root)
    expected_warn_zh = (
        f"[工作区错位提示] 当前窗口目录为 ocean_sim，但任务指向 {unconf_repo.resolve()}；"
        f"已停注 ocean_sim 台账（建议后续在 {unconf_repo.resolve()} 打开独立窗口）。"
    )
    assert b_unconf_plain == expected_warn_zh
    for leak in ("Submarine", "071 潜航器", "潜航器专属门禁", "sub_patch.py", "sess-sub", "K-001"):
        assert leak not in b_unconf_plain

    # 1b. Unconfigured foreign repo with cross-project KB hit -> 1-line warning + cross-project KB only
    b_unconf_kb = experience_brief.build(f"工作区 `{unconf_repo}`，检查 alpha kalman `{split_json}`", cwd_root)
    assert b_unconf_kb.startswith(expected_warn_zh)
    assert "X-008" in b_unconf_kb
    for leak in ("Submarine", "071 潜航器", "K-001", "sub_patch.py", "sess-sub"):
        assert leak not in b_unconf_kb

    # 2. Configured foreign repo -> prepends 1-line warning AND builds foreign repo's brief within MAX_CHARS
    b_conf = experience_brief.build(f"修改 {conf_repo / 'src'} 下的模块", cwd_root)
    assert b_conf.startswith(f"[工作区错位提示] 当前窗口目录为 ocean_sim，但任务指向 {conf_repo.resolve()}")
    assert "Advisor tariff table invariant" in b_conf and "ADV-03" in b_conf and "Advisor checklist" in b_conf
    assert len(b_conf) <= experience_brief.MAX_CHARS
    for leak in ("Submarine", "071 潜航器", "潜航器专属门禁", "sub_patch.py", "sess-sub"):
        assert leak not in b_conf

    # 3. English fallback when locale != "zh"
    monkeypatch.delenv("RDS_PROFILE", raising=False)
    b_en = experience_brief.build(f"Inspect {split_json}", cwd_root)
    assert b_en.startswith(f"[Workspace Mismatch] Current workspace is ocean_sim, but prompt targets {unconf_repo.resolve()}")
    assert "Submarine" not in b_en

    # 4. Multi-turn agy_hook session switches cleanly without bogus [已移除] diffs
    monkeypatch.setenv("RDS_PROFILE", str(prof_zh))
    sid = "conv-ws-switch"
    t1 = skill_router.agy_hook({"conversationId": sid, "lastUserInput": "查看潜航器状态", "invocationNum": "0", "cwd": str(cwd_root)})
    m1 = t1["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "Submarine hull damping" in m1

    t2 = skill_router.agy_hook({"conversationId": sid, "lastUserInput": f"工作区 `{unconf_repo}`，看 `{split_json}`", "invocationNum": "0", "cwd": str(cwd_root)})
    m2 = t2["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "[工作区错位提示]" in m2
    assert "Submarine" not in m2 and "[已移除]" not in m2

    t3 = skill_router.agy_hook({"conversationId": sid, "lastUserInput": "回到当前项目查看进展", "invocationNum": "0", "cwd": str(cwd_root)})
    m3 = t3["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "Submarine hull damping" in m3 and "[工作区错位提示]" not in m3


def test_localized_en_profile_and_vault_layout_without_editing_python(tmp_path, monkeypatch):
    vault = tmp_path / "en_vault"
    data_dir = vault / "knowledge" / "_data"
    data_dir.mkdir(parents=True)
    proj = tmp_path / "en_proj"
    (proj / "src").mkdir(parents=True)
    own_reg = data_dir / "en_proj.jsonl"
    cross_reg = data_dir / "cross-project.jsonl"
    write(own_reg, json.dumps({
        "id": "K-001", "kind": "dead_end", "statement": "alpha unclipped lr diverges", "scope": "main",
        "status": "active", "evidence": ["card/001"], "source": "en_proj", "date": "2026-12-01",
    }) + "\n")
    write(cross_reg, json.dumps({
        "id": "X-001", "kind": "asset", "statement": "alpha fused kernel template", "scope": "gpu",
        "status": "active", "evidence": ["note.md"], "source": "other_lab", "date": "2026-12-02", "tags": ["alpha"],
    }) + "\n")
    write(proj / "STATUS.md", "- Current Focus: Benchmark suite\n<!-- START -->\n- Running card 002\n<!-- END -->\n")
    write(proj / "DECISIONS.md", "| Date | Decision | Notes |\n| --- | --- | --- |\n| 2026-12-02 | Lock FP32 baseline | alpha |\n")
    configure(proj, {
        "project": "en_proj",
        "mode": "paper",
        "focus": {"file": "STATUS.md"},
        "checklist": "- Check knowledge first",
        "status": {"file": "STATUS.md", "start": "<!-- START", "end": "<!-- END"},
        "knowledge": [str(own_reg), str(cross_reg)],
        "decisions": {"file": "DECISIONS.md", "recent": 1, "match": 1},
    })
    archive_repo = tmp_path / "en_archive"
    archive_repo.mkdir()
    write(data_dir / "projects.json", json.dumps({
        "en_proj": {"root": proj.as_posix(), "sources": [archive_repo.as_posix()]}
    }))

    prof = tmp_path / "en_profile.json"
    write(prof, json.dumps({"locale": "en", "vault": vault.as_posix()}))
    monkeypatch.setenv("RDS_PROFILE", str(prof))

    # Registered English Vault resolves external archive source automatically
    assert experience_brief.find_config(archive_repo) == (proj / ".agents" / "brief.json").resolve()
    assert experience_brief.check_config(proj) == (True, [])

    brief = experience_brief.build("check alpha baseline", proj)
    assert "Project Mode: Paper (paper)" in brief
    assert "Current Focus: Benchmark suite" in brief
    assert "STATUS\n- Running card 002" in brief
    assert "Knowledge Base (reuse primitives; avoid dead ends)" in brief
    assert "K-001 [Dead End] alpha unclipped lr diverges (main)" in brief
    assert "X-001 [Cross-Project Asset] alpha fused kernel template (gpu)" in brief
    assert "Decisions\n- 2026-12-02｜Lock FP32 baseline" in brief
    assert "STATUS 自动区" not in brief and "知识库（" not in brief

    # Delta removal uses localized [removed] tag
    state_file = tmp_path / "en_delta_state.json"
    d1 = experience_brief.build_delta("check alpha", proj, session="en-s1", cycle="c1", state_file=state_file)
    assert experience_brief.TITLE in d1
    write(proj / "STATUS.md", "- Current Focus: Benchmark suite\n<!-- START -->\n<!-- END -->\n")
    d2 = experience_brief.build_delta("check alpha", proj, session="en-s1", cycle="c1", state_file=state_file)
    assert "[Context Delta]" in d2 and "[removed]" in d2 and "[已移除]" not in d2


def test_session_rows_surfaces_readable_warning_on_failure(project, monkeypatch):
    root, cwd, _ = project

    def broken_sessions(_root):
        raise OSError("sessions.json permission denied")

    monkeypatch.setattr(experience_brief, "_sessions_brief", lambda: broken_sessions)
    rows = experience_brief._session_rows(root)
    assert len(rows) == 1
    assert "Session check error (OSError): sessions.json permission denied" in rows[0]
    brief = experience_brief.build("继续", cwd)
    assert "Session check error (OSError)" in brief




