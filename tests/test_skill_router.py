import importlib.util
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("skill_router", ROOT / "scripts" / "skill_router.py")
sr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sr)
TRIG = sr.load_triggers([ROOT / "skills"])


def skills(prompt, cwd=""):
    return [m["skill"] for m in sr.route(prompt, TRIG, cwd)]


def test_every_workflow_skill_has_triggers_and_files_exist():
    assert {"paper-write", "paper-figure-craft", "research-gate", "latex-typeset"} <= set(TRIG)
    for name, cfg in TRIG.items():
        for rel in cfg["must_read"]:
            assert (cfg["_dir"] / rel).is_file(), (name, rel)


def test_unnamed_writing_prompts_route_to_paper_write():
    for p in ("把 method_notes.md 整理成这篇论文的中文摘要", "Write the opening paragraph of the introduction",
              "帮我改一下 latex/sections_en/00_abstract.tex", "回复一下审稿意见", "润色一下第三节"):
        assert "paper-write" in skills(p), p


def test_other_skills_route():
    assert skills("给方法部分画一张架构图") == ["paper-figure-craft"]
    assert "research-gate" in skills("下一张实验卡怎么设计，消融怎么做")
    assert "research-gate" in skills("看看 cards/048_x.md")


def test_unrelated_prompts_route_nowhere():
    for p in ("今天天气怎么样", "帮我装个 Obsidian 插件", "git push 一下", "列出计划任务"):
        assert skills(p) == [], p


def test_message_lists_must_read_and_exemption():
    text = sr.message(sr.route("改一下摘要", TRIG))
    assert "writing-craft.md" in text
    assert "[RDS Context Hint]" in text and "Suggested reference:" in text and "skip freely" in text


def test_route_paths_match_prompt_only_not_cwd():
    for cwd in (
        "work\\proj\\figures\\sub",
        "work\\proj\\src\\reference\\sub",
        "work\\proj\\src\\engine\\sub",
        "/tmp/proj/latex/sections_en",
    ):
        assert skills("今天天气怎么样", cwd) == [], cwd
        assert skills("git status 看看", cwd) == [], cwd
    assert "research-gate" in skills("看看 cards/048_x.md", "/tmp/proj")


def test_hook_adapters():
    out = sr.claude_hook({"prompt": "把这段引言改短"})
    assert "paper-write" in out["hookSpecificOutput"]["additionalContext"]
    assert sr.claude_hook({"prompt": "hello"}) == {}
    agy = sr.agy_hook({"lastUserInput": "改一下摘要", "invocationNum": "0"})
    assert "paper-write" in agy["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert sr.agy_hook({"lastUserInput": "改一下摘要", "invocationNum": "3"}) == {}


def test_broken_trigger_file_is_skipped(tmp_path):
    d = tmp_path / "x"
    d.mkdir()
    (d / "triggers.json").write_text("{not json", encoding="utf-8")
    good = tmp_path / "y"
    good.mkdir()
    (good / "triggers.json").write_text(json.dumps({"keywords": ["foo"], "must_read": ["SKILL.md"]}), encoding="utf-8")
    trig = sr.load_triggers([tmp_path])
    assert list(trig) == ["y"] and sr.route("a foo b", trig)[0]["skill"] == "y"


def test_automated_notifications_are_ignored():
    note = "<system-reminder>[SYSTEM NOTIFICATION - NOT USER INPUT] <task-notification>Run baseline eval</task-notification>"
    assert skills(note) == []


def test_paper_gate_talk_does_not_trigger_research_gate():
    assert skills("LaTeX 草稿被新门禁拦下，应该允许加 sorry") == ["paper-write"]
    assert "research-gate" in skills("这张卡过不了关口 A，怎么办")


def test_reference_engine_fused_kernel_auto_triggers():
    for prompt in (
        "给 RTX 5090 写个 Triton 融合算子加速",
        "帮我做一下这个算子性能优化",
        "帮我用 torch.compile 优化 engine/ 下这个循环层",
        "先写原生 PyTorch 参考实现，再按 L4 写 CUDA kernel",
        "帮我跑个实验试试这个想法",
        "上卡开训 Push-T",
        "run an experiment on L4",
    ):
        assert "research-gate" in skills(prompt), prompt
    msg = sr.message(sr.route("帮我跑个实验试试这个想法", TRIG))
    assert "reference/" in msg and "engine/" in msg and "数值等价" in msg
    assert "主模型" in msg and "算子性能优化" in msg and "独立审查" in msg
    assert "research-gate" not in skills("只估一下这个模型的理论最低时延")


def test_workflow_modification_auto_triggers():
    for prompt in (
        "帮我优化一下工作流，顺便改条规则",
        "帮我审视工作流哪里太重",
    ):
        assert "research-gate" in skills(prompt), prompt
    msg = sr.message(sr.route("帮我优化一下工作流，顺便改条规则", TRIG))
    assert "workflow-evolution-rules.md" in msg


def test_secondary_root_auto_triggers_companion_skill(tmp_path):
    companion = tmp_path / "perf-ruler"
    companion.mkdir()
    (companion / "triggers.json").write_text(
        json.dumps(
            {
                "keywords": ["理论(最低)?时延|proofline|perf[-_ ]?ruler"],
                "must_read": ["SKILL.md"],
                "then": "先零 GPU 测理论下界。",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    loaded = sr.load_triggers([sr.SOURCE_ROOT, tmp_path])
    matched = [r["skill"] for r in sr.route("只估一下这个模型的理论最低时延", loaded)]
    assert matched == ["perf-ruler"]


def test_latex_typeset_routes_layout_and_skips_pure_prose():
    for p in (
        "帮我修一下双栏公式溢出和三线表排版",
        "ICML模板超页了帮我压页并检查版面",
        "Audit overfull hbox and table overflow in main_icml.tex",
    ):
        assert "latex-typeset" in skills(p), p

    for prose in (
        "LaTeX 草稿被新门禁拦下，应该允许加 sorry",
        "帮我改一下 latex/sections_en/00_abstract.tex",
        "把 method_notes.md 整理成这篇论文的中文摘要",
    ):
        assert "latex-typeset" not in skills(prose), prose


def test_read_root_marks_copy_as_read_only(tmp_path):
    msg = sr.message(sr.route("改一下摘要", TRIG), read_root=tmp_path)
    assert "read-only copy" in msg and "rds-v7/skills/" in msg


def test_agy_gbk_stdin_decodes_so_chinese_prompts_still_route():
    payload = {"lastUserInput": "帮我把论文摘要和导言改写一下", "invocationNum": 0}
    for enc in ("utf-8", "gbk"):
        got = sr._decode_payload(json.dumps(payload, ensure_ascii=False).encode(enc))
        assert got["lastUserInput"] == payload["lastUserInput"], enc
        assert "paper-write" in skills(got["lastUserInput"])
    assert sr._decode_payload(b"  ") == {}


def test_context_watermark_warns_at_400k_and_resets_after_compaction(tmp_path, monkeypatch):
    monkeypatch.setenv("SKILL_ROUTER_STATE", str(tmp_path / "state.json"))
    tr = tmp_path / "transcript.jsonl"
    # ~1.52 MB uncompacted transcript -> ~425k estimated active tokens (>= 400k default)
    tr.write_bytes(b'{"type":"USER_INPUT","content":"' + (b"x" * 1_520_000) + b'"}\n')

    out1 = sr.agy_hook(
        {
            "conversationId": "conv-400k",
            "transcriptPath": str(tr),
            "lastUserInput": "继续",
            "invocationNum": "0",
        }
    )
    step1 = out1["injectSteps"][0]["systemMessage"]
    assert "Context Watermark" in step1["systemMessage"]
    assert "/compact" in step1["metadata"]["user_markdown"]
    assert sr.should_auto_compact(tr) is True

    # Immediate next turn without +120k extra growth does not nag again
    out2 = sr.agy_hook(
        {
            "conversationId": "conv-400k",
            "transcriptPath": str(tr),
            "lastUserInput": "好的",
            "invocationNum": "0",
        }
    )
    assert out2 == {}

    # Appending a /compact CHECKPOINT drops active context back near base overhead (~25k)
    with tr.open("ab") as f:
        f.write(b'{"step_index":99,"source":"SYSTEM","type":"CHECKPOINT","content":"# Resuming from a compaction"}\n')
    est = sr.estimate_active_context(tr)
    assert est is not None and est[0] < 35000 and est[1] > 1_500_000
    assert sr.should_auto_compact(tr) is False

    # After compaction, previously cooled-down skills re-hydrate cleanly on demand
    out3 = sr.agy_hook(
        {
            "conversationId": "conv-400k",
            "transcriptPath": str(tr),
            "lastUserInput": "改一下摘要",
            "invocationNum": "0",
        }
    )
    assert "paper-write" in out3["injectSteps"][0]["systemMessage"]["systemMessage"]


def test_telemetry_backed_context_estimate_and_4mib_checkpoint_preservation(tmp_path, monkeypatch):
    monkeypatch.setenv("SKILL_ROUTER_STATE", str(tmp_path / "state.json"))
    tr = tmp_path / "transcript.jsonl"
    tr.write_bytes(
        b'{"step_index":1,"type":"PLANNER_RESPONSE","input_tokens":19858,"cache_read_tokens":70038,"output_tokens":1458}\n'
        b'{"step_index":2,"type":"PLANNER_RESPONSE","subagent_id":"sub-1","input_tokens":999999,"cache_read_tokens":0,"output_tokens":0}\n'
        b'{"step_index":3,"type":"GENERIC","content":"' + (b"a" * 380) + b'"}\n'
    )
    est = sr.estimate_active_context(tr)
    assert est is not None
    trailing = len(
        b'{"step_index":2,"type":"PLANNER_RESPONSE","subagent_id":"sub-1","input_tokens":999999,"cache_read_tokens":0,"output_tokens":0}\n'
        b'{"step_index":3,"type":"GENERIC","content":"' + (b"a" * 380) + b'"}\n'
    )
    assert est[0] == (19858 + 70038 + 1458) + int(trailing / sr.BYTES_PER_TOKEN)
    assert est[1] == 0

    # Append a CHECKPOINT, record state via agy_hook, then append >4 MiB so CHECKPOINT leaves tail window
    with tr.open("ab") as f:
        f.write(b'{"step_index":4,"source":"SYSTEM","type":"CHECKPOINT","content":"compacted"}\n')
    cp_after = sr.estimate_active_context(tr)
    assert cp_after is not None and cp_after[1] > 0
    sr.agy_hook({"conversationId": "conv-4m", "transcriptPath": str(tr), "lastUserInput": "改一下摘要", "invocationNum": "0"})

    with tr.open("ab") as f:
        f.write(b'{"step_index":5,"type":"GENERIC","content":"' + (b"z" * (sr._TAIL_SCAN_BYTES + 200_000)) + b'"}\n')
        f.write(b'{"step_index":6,"type":"PLANNER_RESPONSE","input_tokens":10000,"cache_read_tokens":410000,"output_tokens":500}\n')

    preserved = sr.estimate_active_context(tr, prev_checkpoint_offset=cp_after[1])
    assert preserved is not None
    assert preserved[1] == cp_after[1]
    assert preserved[0] == 420500

    # Because cp_offset is preserved via state, agy_hook warns at 421k without falsely resetting skill cooldown
    hook_out = sr.agy_hook({"conversationId": "conv-4m", "transcriptPath": str(tr), "lastUserInput": "改一下摘要", "invocationNum": "0"})
    sys_msg = hook_out["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "Context Watermark" in sys_msg
    assert "paper-write" not in sys_msg


def test_passive_parallel_tab_radar_warns_once_rearms_and_drops_prompt_text(tmp_path, monkeypatch):
    state_file = tmp_path / "router_state.json"
    monkeypatch.setenv("SKILL_ROUTER_STATE", str(state_file))
    ws = tmp_path / "shared_repo"
    ws.mkdir()

    # Session A starts with a sensitive prompt
    secret_a = "SECRET_PROMPT_ALPHA_DO_NOT_PERSIST"
    out_a1 = sr._turn_context_for_session(secret_a, str(ws), None, "sess-alpha-1111", now=1000.0)
    assert "Parallel Tab" not in out_a1 and "并行窗口" not in out_a1

    # Session B enters the same workspace 30s later -> fires parallel-tab notice ONCE (session count only, no peer ID leak)
    secret_b = "SECRET_PROMPT_BETA_DO_NOT_PERSIST"
    out_b1 = sr._turn_context_for_session(secret_b, str(ws), None, "sess-beta-2222", now=1030.0)
    assert ("Parallel Tab Active" in out_b1 or "并行会话" in out_b1) and "sess-alp" not in out_b1

    # Raw state on disk never stores user prompt snippets OR raw workspace path
    raw_state = state_file.read_text(encoding="utf-8")
    assert secret_a not in raw_state and secret_b not in raw_state
    assert "shared_repo" not in raw_state

    # Next turn in Session B does NOT nag again for the same peer
    out_b2 = sr._turn_context_for_session("another turn", str(ws), None, "sess-beta-2222", now=1060.0)
    assert "Parallel Tab Active" not in out_b2 and "并行会话" not in out_b2

    # After 15m inactivity window expires (e.g. B works alone at t=2100, then A returns at t=2150), it rearms
    sr._turn_context_for_session("solo turn", str(ws), None, "sess-beta-2222", now=2100.0)
    sr._turn_context_for_session("alpha back", str(ws), None, "sess-alpha-1111", now=2150.0)
    out_b3 = sr._turn_context_for_session("beta sees alpha back", str(ws), None, "sess-beta-2222", now=2180.0)
    assert "Parallel Tab Active" in out_b3 or "并行会话" in out_b3


def test_objection_subroute_fires_even_when_paper_write_is_in_cooldown(tmp_path, monkeypatch):
    monkeypatch.setenv("SKILL_ROUTER_STATE", str(tmp_path / "router_state.json"))
    t1 = sr._turn_context_for_session("帮我改一下论文引言", "", None, "sess-obj", now=100.0)
    assert "paper-write" in t1
    # Turn 2: paper-write is inside 12-turn cooldown, yet a reviewer objection prompt still surfaces rebuttal.md
    t2 = sr._turn_context_for_session("审稿人质疑我们不是真正的全局感受野怎么办", "", None, "sess-obj", now=120.0)
    assert "rebuttal.md#hypothetical-or-real-objection" in t2
    assert "hostile critiques gut motivation/Abstract/Conclusion" in t2


def test_plain_style_note_default_and_profile_override(tmp_path, monkeypatch):
    assert sr.PLAIN_STYLE_NOTE.isascii()
    assert len(sr.PLAIN_STYLE_NOTE.split()) <= 25
    assert sr.message([]) == ""
    non_manuscript = "帮我跑个实验试试这个想法"
    default_msg = sr.message(sr.route(non_manuscript, TRIG))
    assert default_msg.splitlines()[-1] == sr.PLAIN_STYLE_NOTE
    # Pure paper-write / latex-typeset turns omit plain_style_note to avoid chat-to-manuscript bleed
    assert sr.PLAIN_STYLE_NOTE not in sr.message(sr.route("改一下摘要", TRIG))
    assert sr.PLAIN_STYLE_NOTE not in sr.message(sr.route("帮我修一下双栏公式溢出和三线表排版", TRIG))
    polish_abs = sr.route("打磨这篇论文的摘要", TRIG)
    assert [m["skill"] for m in polish_abs] == ["paper-write"]
    assert sr.PLAIN_STYLE_NOTE not in sr.message(polish_abs)

    prof_custom = tmp_path / "profile_custom.json"
    prof_custom.write_text(json.dumps({"plain_style_note": "Custom plain style line."}, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setenv("RDS_PROFILE", str(prof_custom))
    assert sr.message(sr.route(non_manuscript, TRIG)).splitlines()[-1] == "Custom plain style line."
    assert "Custom plain style line." not in sr.message(sr.route("改一下摘要", TRIG))

    prof_empty = tmp_path / "profile_empty.json"
    prof_empty.write_text(json.dumps({"plain_style_note": ""}, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setenv("RDS_PROFILE", str(prof_empty))
    suppressed = sr.message(sr.route(non_manuscript, TRIG))
    assert "Custom plain style line." not in suppressed and sr.PLAIN_STYLE_NOTE not in suppressed


def test_midrun_user_turn_detection_and_agy_hook(tmp_path, monkeypatch):
    monkeypatch.setenv("SKILL_ROUTER_STATE", str(tmp_path / "router_state.json"))
    tfile = tmp_path / "transcript.jsonl"

    def write_records(recs: list[dict]) -> None:
        tfile.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in recs) + "\n", encoding="utf-8")

    # 1. Normal idle follow-up after a completed tool-free assistant reply -> no mid-run notice
    write_records([
        {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "<USER_REQUEST>hello</USER_REQUEST>"},
        {"type": "PLANNER_RESPONSE", "input_tokens": 1200, "output_tokens": 80, "content": "Done."},
        {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "<USER_REQUEST>next question</USER_REQUEST>"},
    ])
    assert sr.detect_midrun_user_turn(tfile, "next question") is False
    idle_hook = sr.agy_hook({"conversationId": "conv-mid", "lastUserInput": "next question", "transcriptPath": str(tfile)})
    assert "[Mid-Run User Message]" not in json.dumps(idle_hook, ensure_ascii=False)

    # 2. Reactive wakeup from swarm/background task (SYSTEM_MESSAGE after PLANNER_RESPONSE, no new USER_INPUT) -> False
    write_records([
        {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "<USER_REQUEST>/swarm go</USER_REQUEST>"},
        {"type": "PLANNER_RESPONSE", "input_tokens": 2000, "tool_calls": [{"name": "swarm"}]},
        {"type": "GENERIC", "content": '{"status":"added","name":"worker-a"}'},
        {"type": "PLANNER_RESPONSE", "input_tokens": 2200, "tool_calls": [{"name": "swarm_wait"}]},
        {"type": "SYSTEM_MESSAGE", "content": "[swarm] new board message #2"},
    ])
    sr.agy_hook({"conversationId": "conv-swarm", "lastUserInput": "/swarm go", "transcriptPath": str(tfile)})
    wakeup_hook = sr.agy_hook({"conversationId": "conv-swarm", "lastUserInput": "/swarm go", "transcriptPath": str(tfile)})
    assert "[Mid-Run User Message]" not in json.dumps(wakeup_hook, ensure_ascii=False)

    # 3. Genuine user message injected while swarm worker is still alive -> True!
    write_records([
        {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "<USER_REQUEST>/swarm go</USER_REQUEST>"},
        {"type": "PLANNER_RESPONSE", "input_tokens": 2000, "tool_calls": [{"name": "swarm"}]},
        {"type": "GENERIC", "content": '{"status":"added","name":"worker-a"}'},
        {"type": "PLANNER_RESPONSE", "input_tokens": 2200, "tool_calls": [{"name": "swarm_wait"}]},
        {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "<USER_REQUEST>check paper 2611.21596</USER_REQUEST>"},
    ])
    mid_swarm = sr.agy_hook({"conversationId": "conv-swarm", "lastUserInput": "check paper 2611.21596", "transcriptPath": str(tfile)})
    assert "[Mid-Run User Message]" in json.dumps(mid_swarm, ensure_ascii=False)

    # 4. Once all swarm workers are killed and turn ended cleanly, next user message -> False
    write_records([
        {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "<USER_REQUEST>/swarm go</USER_REQUEST>"},
        {"type": "GENERIC", "content": '{"status":"added","name":"worker-a"}'},
        {"type": "GENERIC", "content": '{"status":"killed","name":"worker-a"}'},
        {"type": "PLANNER_RESPONSE", "input_tokens": 2500, "content": "All done."},
        {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "<USER_REQUEST>thanks</USER_REQUEST>"},
    ])
    assert sr.detect_midrun_user_turn(tfile, "thanks") is False

    # 5. User message injected while a background task from the preceding turn is still running -> True!
    write_records([
        {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "<USER_REQUEST>run check</USER_REQUEST>"},
        {"type": "GENERIC", "status": "RUNNING", "content": "Tool is running as a background task with task id: conv-bg/task-77"},
        {"type": "PLANNER_RESPONSE", "input_tokens": 1800, "content": "Running in background."},
        {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "<USER_REQUEST>wait also check X</USER_REQUEST>"},
    ])
    assert sr.detect_midrun_user_turn(tfile, "wait also check X") is True

    # Once task-77 logs completion (even followed by a read_file excerpt quoting an older background task), next turn -> False
    write_records([
        {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "<USER_REQUEST>run check</USER_REQUEST>"},
        {"type": "GENERIC", "status": "RUNNING", "content": "Tool is running as a background task with task id: conv-bg/task-77"},
        {"type": "SYSTEM_MESSAGE", "content": 'Task id "conv-bg/task-77" finished with result:\nCommand exited with code 0.'},
        {"type": "GENERIC", "status": "DONE", "content": "Partial read (lines 1-20):\nTool is running as a background task with task id: old/task-9"},
        {"type": "PLANNER_RESPONSE", "input_tokens": 2100, "content": "All finished."},
        {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "<USER_REQUEST>next turn</USER_REQUEST>"},
    ])
    assert sr.detect_midrun_user_turn(tfile, "next turn") is False

    # 6. Host background-task / swarm [Message] timestamp=... payload in lastUserInput is treated as AUTOMATED -> False
    msg_wakeup = "[Message] timestamp=2026-12-01T02:11:28Z sender=conv-bg/task-77 priority=MESSAGE_PRIORITY_HIGH content=Background command is still running"
    auto_hook = sr.agy_hook({"conversationId": "conv-bg", "lastUserInput": msg_wakeup, "transcriptPath": str(tfile)})
    assert "[Mid-Run User Message]" not in json.dumps(auto_hook, ensure_ascii=False)
    assert sr.route(msg_wakeup, TRIG) == []

    # 7. Trailing [swarm] / [board] SYSTEM_MESSAGE wakeup with no subsequent USER_INPUT must NEVER trigger mid-run
    write_records([
        {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "<USER_REQUEST>/swarm go</USER_REQUEST>"},
        {"type": "GENERIC", "content": '{"status":"added","name":"worker-a"}'},
        {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "<USER_REQUEST>check status</USER_REQUEST>"},
        {"type": "SYSTEM_MESSAGE", "content": "[swarm] new board message #5"},
    ])
    assert sr.detect_midrun_user_turn(tfile, "check status", is_new_prompt=True) is False
    assert sr.detect_midrun_user_turn(tfile, "[swarm] new board message #5", is_new_prompt=True) is False
    assert sr.route("[swarm] new board message #5", TRIG) == []
    assert sr.route("[board] #5 done", TRIG) == []
    # Genuine user question mentioning [swarm] mid-sentence still routes normally
    assert "paper-write" in skills("帮我改一下论文摘要里关于 [swarm] 的说明")
    # Genuine user interrupt arriving AFTER a [swarm] SYSTEM_MESSAGE still triggers mid-run
    write_records([
        {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "<USER_REQUEST>/swarm go</USER_REQUEST>"},
        {"type": "GENERIC", "content": '{"status":"added","name":"worker-a"}'},
        {"type": "SYSTEM_MESSAGE", "content": "[swarm] new board message #5"},
        {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "<USER_REQUEST>wait check X</USER_REQUEST>"},
    ])
    assert sr.detect_midrun_user_turn(tfile, "wait check X") is True


def test_handoff_and_whitebox_subroute_fires_inside_research_gate_cooldown(tmp_path, monkeypatch):
    monkeypatch.setenv("SKILL_ROUTER_STATE", str(tmp_path / "router_state.json"))
    t1 = sr._turn_context_for_session("设计实验跑一轮消融基线", "", None, "sess-ho", now=100.0)
    assert "research-gate" in t1
    # Even while research-gate is in its 12-turn cooldown, asking for full white-box walkthrough + handoff prompt fires!
    prompt = "你现在完全是在微调一个对我不透明的黑箱 我需要你把整个方法 从模型架构和训练架构以及推理架构完整的给我展示（借助图和文字） 然后给我一个handoff提示词"
    t2 = sr._turn_context_for_session(prompt, "", None, "sess-ho", now=120.0)
    assert "handoff-archive.md#session-handoff-and-white-box-walkthrough" in t2


def test_revise_subroute_fires_on_populated_draft_state_and_spoken_cues(tmp_path, monkeypatch):
    monkeypatch.setenv("SKILL_ROUTER_STATE", str(tmp_path / "router_state.json"))

    # 1. Empty / skeleton workspace (0 -> 1 drafting): plain writing prompt does NOT attach 1->N revision tag
    empty_ws = tmp_path / "proj_new"
    (empty_ws / "latex" / "sections_en").mkdir(parents=True)
    (empty_ws / "latex" / "sections_en" / "00_abstract.tex").write_text("TBD\n", encoding="utf-8")
    assert sr.detect_populated_manuscript(str(empty_ws)) is False
    t_new = sr._turn_context_for_session("写一下论文引言第一段", str(empty_ws), None, "sess-new", now=100.0)
    assert "paper-write" in t_new and "writing-craft.md#calm-revision-discipline" not in t_new

    # 2. Populated manuscript workspace (1 -> N revision): ordinary edit prompt auto-attaches populated draft 1->N rule
    pop_ws = tmp_path / "proj_pop"
    sec_en = pop_ws / "latex" / "sections_en"
    sec_en.mkdir(parents=True)
    for idx in range(4):
        (sec_en / f"0{idx}_sec.tex").write_text(("This section states concrete measured claims. " * 25) + "\n", encoding="utf-8")
    assert sr.detect_populated_manuscript(str(pop_ws)) is True
    t_pop = sr._turn_context_for_session("把新实验补进论文正文", str(pop_ws), None, "sess-pop", now=100.0)
    assert "populated draft 1->N" in t_pop and "writing-craft.md#calm-revision-discipline" in t_pop
    assert "cold-reader" not in t_pop

    # 3. Inside paper-write's 12-turn cooldown, explicit polish / de-scar / --no-sorry cues still fire after 3 turns
    for step, txt in ((1, "ok"), (2, "ok"), (3, "帮我通读顺一下看看有没有补丁感，准备切 --no-sorry 挂 arXiv")):
        out = sr._turn_context_for_session(txt, str(empty_ws), None, "sess-new", now=100.0 + step * 10)
    assert "revise & de-scar" in out and "writing-craft.md#calm-revision-discipline" in out
    assert "cold-reader" not in out


def test_delegation_boundaries_route_worker_coding_and_keep_figures_typeset_lead_owned():
    rg_msg = sr.message(sr.route("帮我加一个同配方消融 baseline 并改一下训练脚本", TRIG))
    assert "dispatch_gpt.py" in rg_msg and "codexhost delegate" in rg_msg and "scratch/" in rg_msg
    fig_msg = sr.message(sr.route("给方法部分画一张架构图", TRIG))
    assert "dispatch_gpt.py" not in fig_msg and "主模型直接" in fig_msg
    typ_msg = sr.message(sr.route("帮我修一下双栏公式溢出和三线表排版", TRIG))
    assert "dispatch_gpt.py" not in typ_msg and "Lead model edits LaTeX layout directly" in typ_msg


def test_workflow_hot_reload_delivers_once_and_invalidates_changed_skill_cooldown(tmp_path, monkeypatch):
    monkeypatch.setenv("SKILL_ROUTER_STATE", str(tmp_path / "router_state.json"))
    updates_file = tmp_path / "updates.jsonl"
    updates_file.write_text(
        json.dumps({"id": "u-1", "date": "2026-12-03", "summary": "initial rule", "skills": []}) + "\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("RDS_WORKFLOW_UPDATES", str(updates_file))
    skills_dir = tmp_path / "skills"
    (skills_dir / "research-gate").mkdir(parents=True)
    skill_md = skills_dir / "research-gate" / "SKILL.md"
    skill_md.write_text("v1\n", encoding="utf-8")

    # Turn 1 (fresh session): seeds baseline silently without repeating old updates.
    t1 = sr._turn_context_for_session("设计实验跑一轮消融", "", skills_dir, "sess-hot", now=100.0)
    assert "[Workflow Update]" not in t1 and "research-gate" in t1

    # Turn 2: nothing changed -> no update block, skill still in cooldown.
    t2 = sr._turn_context_for_session("再加一个实验消融", "", skills_dir, "sess-hot", now=120.0)
    assert "[Workflow Update]" not in t2 and "research-gate" not in t2

    # Hot upgrade lands: new update entry + SKILL.md edited -> delivered once & cooldown cleared!
    with updates_file.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"id": "u-2", "date": "2026-12-03", "summary": "use colab_hub warm", "skills": ["research-gate"]}) + "\n")
    skill_md.write_text("v2 updated\n", encoding="utf-8")
    t3 = sr._turn_context_for_session("继续看消融实验方案", "", skills_dir, "sess-hot", now=140.0)
    assert "[Workflow Update]" in t3 and "use colab_hub warm" in t3
    assert "Skill updated (re-read before next use): research-gate" in t3
    assert "research-gate" in t3

    # Turn 4: already delivered -> silent again.
    t4 = sr._turn_context_for_session("继续推进", "", skills_dir, "sess-hot", now=160.0)
    assert "[Workflow Update]" not in t4


def test_workflow_updates_project_scoping_and_state_self_pruning(tmp_path, monkeypatch):
    state_file = tmp_path / "router_state.json"
    monkeypatch.setenv("SKILL_ROUTER_STATE", str(state_file))
    updates_file = tmp_path / "updates.jsonl"
    updates_file.write_text("", encoding="utf-8")
    monkeypatch.setenv("RDS_WORKFLOW_UPDATES", str(updates_file))

    proj_a = tmp_path / "proj_alpha"
    (proj_a / ".agents").mkdir(parents=True)
    (proj_a / ".agents" / "brief.json").write_text(json.dumps({"project": "AlphaProj"}), encoding="utf-8")
    proj_b = tmp_path / "proj_beta"
    (proj_b / ".agents").mkdir(parents=True)
    (proj_b / ".agents" / "brief.json").write_text(json.dumps({"project": "BetaProj"}), encoding="utf-8")

    # Seed baseline turns on both projects.
    sr._turn_context_for_session("继续实验", str(proj_a), None, "sess-alpha", now=1000.0)
    sr._turn_context_for_session("继续实验", str(proj_b), None, "sess-beta", now=1000.0)

    # Append a project-scoped patch for AlphaProj only + one global update.
    updates_file.write_text(
        "\n".join([
            json.dumps({"id": "p-alpha-1", "date": "2026-12-03", "projects": ["AlphaProj"], "summary": "AlphaProj only cache patch"}),
            json.dumps({"id": "g-all-1", "date": "2026-12-03", "summary": "global hub update"}),
        ]) + "\n",
        encoding="utf-8",
    )
    out_a = sr._turn_context_for_session("下一步", str(proj_a), None, "sess-alpha", now=1060.0)
    out_b = sr._turn_context_for_session("下一步", str(proj_b), None, "sess-beta", now=1060.0)
    assert "AlphaProj only cache patch" in out_a and "global hub update" in out_a
    assert "AlphaProj only cache patch" not in out_b and "global hub update" in out_b

    # Verify state self-pruning: >24 sessions capped to MAX_STATE_SESSIONS and idle >6h briefs stripped.
    bloated = {}
    for i in range(30):
        bloated[f"old-{i}"] = {
            "last_seen_at": 10000.0 + i,
            "last_brief_at": 1000.0,
            "brief_sections": {"status": ["x" * 500]},
            "seen_decisions": ["d" * 200],
        }
    pruned = sr._prune_state(bloated, now=30000.0)
    assert len(pruned) == sr.MAX_STATE_SESSIONS
    assert "old-0" not in pruned and "old-29" in pruned
    assert "brief_sections" not in pruned["old-29"] and "seen_decisions" not in pruned["old-29"]


def test_warm_short_ack_fast_path_skips_brief_builder_until_file_changes(tmp_path, monkeypatch):
    state_file = tmp_path / "router_fast.json"
    monkeypatch.setenv("SKILL_ROUTER_STATE", str(state_file))
    proj = tmp_path / "fast_proj"
    (proj / ".agents").mkdir(parents=True)
    nb = proj / "NOTEBOOK.md"
    nb.write_text("# Note\n- baseline 0.10\n", encoding="utf-8")
    (proj / ".agents" / "brief.json").write_text(json.dumps({"project": "FastProj", "notebook": "NOTEBOOK.md"}), encoding="utf-8")

    calls = []
    real_build = sr._brief_builder()

    def counting_build(prompt, cwd):
        calls.append(prompt)
        return real_build(prompt, cwd)

    monkeypatch.setattr(sr, "_brief_builder", lambda: counting_build)

    # Turn 1 seeds baseline brief + mtime_sig
    t1 = sr._turn_context_for_session("继续看实验", str(proj), None, "sess-fast", now=5000.0)
    assert len(calls) == 1 and "baseline 0.10" in t1

    # Turn 2 short ack with unchanged files -> skips _brief_builder completely!
    t2 = sr._turn_context_for_session("好的", str(proj), None, "sess-fast", now=5030.0)
    assert len(calls) == 1 and t2 == ""

    # Edit NOTEBOOK.md -> mtime/size changes -> next short ack rebuilds brief and emits delta!
    nb.write_text("# Note\n- baseline 0.10\n- new mechanism 0.18\n", encoding="utf-8")
    t3 = sr._turn_context_for_session("做吧", str(proj), None, "sess-fast", now=5060.0)
    assert len(calls) == 2 and "new mechanism 0.18" in t3


def test_workflow_updates_en_zh_dedup_and_marks_only_emitted_ids_seen(tmp_path, monkeypatch):
    import os

    monkeypatch.setenv("SKILL_ROUTER_STATE", str(tmp_path / "router_dedup.json"))
    en_file = tmp_path / "en_updates.jsonl"
    zh_file = tmp_path / "zh_updates.jsonl"
    en_file.write_text(json.dumps({"id": "20261201-base", "date": "2026-12-01", "summary": "EN base"}) + "\n", encoding="utf-8")
    zh_file.write_text("", encoding="utf-8")
    monkeypatch.setenv("RDS_WORKFLOW_UPDATES", f"{en_file}{os.pathsep}{zh_file}")

    # Turn 1 seeds baseline
    sr._turn_context_for_session("开始", "", None, "sess-dedup", now=100.0)

    # Append matching ID + YYYYMMDD-zh- paired ID + 7 total unseen entries (> WORKFLOW_HOT_MAX_ITEMS=5)
    en_rows = [
        {"id": "20261201-base", "date": "2026-12-01", "summary": "EN base"},
        {"id": "20261203-shared-id", "date": "2026-12-03", "summary": "EN shared text"},
        {"id": "20261203-paired-gate", "date": "2026-12-03", "summary": "EN paired text"},
        *[
            {"id": f"20261203-batch-{i}", "date": "2026-12-03", "summary": f"batch item {i}"}
            for i in range(1, 6)
        ],
    ]
    zh_rows = [
        {"id": "20261203-shared-id", "date": "2026-12-03", "summary": "ZH shared overlay"},
        {"id": "20261203-zh-paired-gate", "date": "2026-12-03", "summary": "ZH paired overlay"},
    ]
    en_file.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in en_rows) + "\n", encoding="utf-8")
    zh_file.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in zh_rows) + "\n", encoding="utf-8")

    # Turn 2 delivers first 5 (with ZH overlay winning over EN duplicates) without silently dropping items 4 & 5
    t2 = sr._turn_context_for_session("下一步", "", None, "sess-dedup", now=120.0)
    assert "ZH shared overlay" in t2 and "EN shared text" not in t2
    assert "ZH paired overlay" in t2 and "EN paired text" not in t2
    assert "batch item 1" in t2 and "batch item 3" in t2
    assert "batch item 4" not in t2 and "batch item 5" not in t2

    # Turn 3 delivers the remaining 2 items instead of having marked them seen prematurely
    t3 = sr._turn_context_for_session("继续", "", None, "sess-dedup", now=140.0)
    assert "batch item 4" in t3 and "batch item 5" in t3
    assert "ZH shared overlay" not in t3

    # Turn 4 is silent
    t4 = sr._turn_context_for_session("好", "", None, "sess-dedup", now=160.0)
    assert "[Workflow Update]" not in t4


def test_paper_figure_craft_narrative_and_show_workflow_contract():
    fig_dir = ROOT / "skills" / "paper-figure-craft"
    skill_md = fig_dir / "SKILL.md"
    workflow_md = fig_dir / "references" / "narrative-and-show-workflow.md"
    palette_md = fig_dir / "references" / "palettes-and-typography.md"

    assert skill_md.is_file() and workflow_md.is_file() and palette_md.is_file()
    skill_lines = skill_md.read_text(encoding="utf-8").splitlines()
    assert len(skill_lines) <= 80, f"SKILL.md exceeded 80-line RSI cap: {len(skill_lines)}"

    for prompt in (
        "给方法部分画一张对象优先的机理示意图 Figure 1",
        "用 Matplotlib 画一张连续概率密度与向量场图",
        "先写一份 FIGURE_STORYBOARD 锁死各图立意与统一配色",
    ):
        routed = sr.route(prompt, TRIG)
        assert "paper-figure-craft" in [m["skill"] for m in routed], prompt
        msg = sr.message(routed)
        assert "narrative-and-show-workflow.md" in msg
        assert "palettes-and-typography.md" in msg
        assert "Box-to-Object <=25%" in msg and "v2->v3" in msg

    wf_text = workflow_md.read_text(encoding="utf-8")
    for anchor in (
        "FIGURE_STORYBOARD.md",
        "Compact Strip",
        "<= 2.6 in",
        "<= 25%",
        "FancyBboxPatch",
        "DejaVu Sans",
        "#000000",
        "#B0B0B0",
        "audit_figure_taste.py",
        "v2 -> v3",
    ):
        assert anchor in wf_text, f"Missing workflow anchor: {anchor}"

    pal_text = palette_md.read_text(encoding="utf-8")
    assert "STIXGeneral" in pal_text and "FancyBboxPatch" in pal_text and "DejaVu Sans" in pal_text
    for epigraph in ("Edward R. Tufte", "Massimo Vignelli", "Dieter Rams", "Josef Müller-Brockmann", "Nicolas P. Rougier", "Four Universal Axioms"):
        assert epigraph in wf_text, f"Missing design axiom/epigraph: {epigraph}"

    import importlib.util

    tpl_path = fig_dir / "templates" / "mpl_nature_style.py"
    spec = importlib.util.spec_from_file_location("mpl_nature_style", tpl_path)
    mpl_style = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mpl_style)
    expected_cards = {
        "science_steel",
        "nature_npg",
        "icml_sage",
        "siggraph_pareto",
        "neurips_mechanism",
        "iclr_glacier_field",
        "nature_crameri",
        "depth_progression",
    }
    assert expected_cards.issubset(mpl_style.COLOR_CARDS.keys())
    for card_name in expected_cards:
        card = mpl_style.get_color_card(card_name)
        assert card.get("ink") == "#000000" and card.get("role")


def test_research_gate_proofline_v18_six_step_contract_and_claim_boundaries():
    rg_dir = ROOT / "skills" / "research-gate"
    skill_md = rg_dir / "SKILL.md"
    playbook_md = rg_dir / "references" / "multi-agent-parallel-playbook.md"
    pyramid_md = rg_dir / "references" / "formal-verification-pyramid.md"

    skill_lines = skill_md.read_text(encoding="utf-8").splitlines()
    assert len(skill_lines) <= 60, f"research-gate/SKILL.md exceeded 60-line Charter cap: {len(skill_lines)}"

    skill_txt = skill_md.read_text(encoding="utf-8")
    playbook_txt = playbook_md.read_text(encoding="utf-8")
    pyramid_txt = pyramid_md.read_text(encoding="utf-8")
    assert "--emit-tensorlean" in skill_txt and "verify-ptx" in skill_txt
    assert "formal-verification-pyramid.md" in skill_txt
    assert "formal-verification-pyramid.md" in playbook_txt and "verify-ptx" in playbook_txt
    for marker in ("--emit-tensorlean", "verify-ptx", "arXiv:2612.05654", "物理极限/不可突破", "已完成完整 PTX 形式化证明"):
        assert marker in pyramid_txt, marker


def test_midrun_ignores_standing_swarm_daemons_and_closed_swarms_but_keeps_true_active_tasks(tmp_path, monkeypatch):
    monkeypatch.setenv("SKILL_ROUTER_STATE", str(tmp_path / "router_daemon.json"))
    tfile = tmp_path / "transcript.jsonl"

    def write_records(recs: list[dict]) -> None:
        tfile.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in recs) + "\n", encoding="utf-8")

    # 1. Swarm finished: task workers killed, standing monitor-2 & narrator remain unkilled -> "批准" is NOT mid-run!
    write_records([
        {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "<USER_REQUEST>/swarm run audit</USER_REQUEST>"},
        {"type": "GENERIC", "content": '{"status":"added","name":"worker-a"}'},
        {"type": "GENERIC", "content": '{"status":"added","name":"monitor-2"}'},
        {"type": "GENERIC", "content": '{"status":"added","name":"narrator"}'},
        {"type": "PLANNER_RESPONSE", "input_tokens": 3000, "tool_calls": [
            {"name": "invoke_subagent", "args": {
                "Role": '"Swarm Worker (monitor-2)"',
                "Prompt": '"You are this swarm\'s stall monitor (`monitor-2`). Load the swarm_monitor skill."',
            }},
            {"name": "invoke_subagent", "args": {
                "Role": '"narrator-1"',
                "Prompt": '"Load swarm_narrator to narrate board milestones."',
            }},
        ]},
        {"type": "GENERIC", "content": 'Created the following subagent:\n{"conversationId": "conv-mon-2"}'},
        {"type": "GENERIC", "content": 'Created the following subagent:\n{"conversationId": "conv-nar-1"}'},
        {"type": "PLANNER_RESPONSE", "input_tokens": 3500, "tool_calls": [
            {"name": "post_message", "args": {"text": '"[done] All tasks verified."'}},
            {"name": "swarm", "args": {"action": '"kill"', "name": '"worker-a"'}},
        ]},
        {"type": "GENERIC", "content": '{"status":"posted","seq":62}'},
        {"type": "GENERIC", "content": '{"status":"killed","name":"worker-a"}'},
        {"type": "PLANNER_RESPONSE", "input_tokens": 3800, "content": "All 4 workstreams complete."},
        {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "<USER_REQUEST>批准</USER_REQUEST>"},
    ])
    assert sr.detect_midrun_user_turn(tfile, "批准") is False
    hook_res = sr.agy_hook({"conversationId": "conv-mon-idle", "lastUserInput": "批准", "transcriptPath": str(tfile)})
    assert "[Mid-Run User Message]" not in json.dumps(hook_res, ensure_ascii=False)

    # 2. Large (>4 KiB) swarm(action="status") snapshot showing task workers "killed": true & monitor-2 waiting -> False
    big_padding = "x" * 5000
    status_payload = json.dumps({
        "title": f"Audit {big_padding}",
        "members": [
            {"name": "worker-a", "role": "worker", "state": "killed", "killed": True},
            {"name": "coordinator", "role": "coordinator", "state": "working", "killed": False},
            {"name": "monitor-2", "role": "worker", "state": "waiting", "killed": False},
        ],
    })
    write_records([
        {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "<USER_REQUEST>/swarm go</USER_REQUEST>"},
        {"type": "GENERIC", "content": '{"status":"added","name":"worker-a"}'},
        {"type": "GENERIC", "content": f"Created At: 2026-12-06T12:00:00Z\n{status_payload}"},
        {"type": "PLANNER_RESPONSE", "input_tokens": 2000, "content": "Finished."},
        {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "<USER_REQUEST>继续下一步</USER_REQUEST>"},
    ])
    assert sr.detect_midrun_user_turn(tfile, "继续下一步") is False

    # 3. Quoting `[done]` inside a worker brief at launch does NOT close swarm, whereas coordinator `[done]` post DOES
    write_records([
        {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "<USER_REQUEST>/swarm go</USER_REQUEST>"},
        {"type": "GENERIC", "content": '{"status":"added","name":"verifier-3"}'},
        {"type": "PLANNER_RESPONSE", "input_tokens": 2100, "tool_calls": [
            {"name": "post_message", "args": {"text": '"@verifier-3 Wait until workers post `[done]`, then verify."'}},
            {"name": "swarm_wait", "args": {"since": "10"}},
        ]},
        {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "<USER_REQUEST>顺便改个参数</USER_REQUEST>"},
    ])
    assert sr.detect_midrun_user_turn(tfile, "顺便改个参数") is True

    write_records([
        {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "<USER_REQUEST>/swarm go</USER_REQUEST>"},
        {"type": "GENERIC", "content": '{"status":"added","name":"verifier-3"}'},
        {"type": "PLANNER_RESPONSE", "input_tokens": 2400, "tool_calls": [
            {"name": "post_message", "args": {"text": '"[done] Swarm finished cleanly."'}},
        ]},
        {"type": "PLANNER_RESPONSE", "input_tokens": 2500, "content": "Report ready."},
        {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "<USER_REQUEST>好的</USER_REQUEST>"},
    ])
    assert sr.detect_midrun_user_turn(tfile, "好的") is False

    # 4. Coordinator `[done]` post while a background `run_command` task is STILL open MUST STILL return True!
    write_records([
        {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "<USER_REQUEST>/swarm + eval</USER_REQUEST>"},
        {"type": "GENERIC", "content": '{"status":"added","name":"worker-a"}'},
        {"type": "GENERIC", "status": "RUNNING", "content": "Tool is running as a background task with task id: conv-1/task-88"},
        {"type": "PLANNER_RESPONSE", "input_tokens": 2600, "tool_calls": [
            {"name": "post_message", "args": {"text": '"[done] Swarm closed; background eval still running."'}},
        ]},
        {"type": "PLANNER_RESPONSE", "input_tokens": 2700, "content": "Swarm done, task-88 running."},
        {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "<USER_REQUEST>再加个指标</USER_REQUEST>"},
    ])
    assert sr.detect_midrun_user_turn(tfile, "再加个指标") is True

    # 5. Genuine non-monitor subagent (even with "monitor" as an English verb or quoting `swarm_narrator`) -> True until it replies!
    write_records([
        {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "<USER_REQUEST>audit figures</USER_REQUEST>"},
        {"type": "PLANNER_RESPONSE", "input_tokens": 2000, "tool_calls": [
            {"name": "invoke_subagent", "args": {
                "Role": '"Swarm Worker (hook-guard)"',
                "Prompt": '"Monitor label overlap and fix `"swarm_narrator"` regex."',
            }},
        ]},
        {"type": "GENERIC", "content": 'Created the following subagent:\n{"conversationId": "sub-real-42"}'},
        {"type": "PLANNER_RESPONSE", "input_tokens": 2100, "content": "Waiting for subagent."},
        {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "<USER_REQUEST>also check fig3</USER_REQUEST>"},
    ])
    assert sr.detect_midrun_user_turn(tfile, "also check fig3") is True

    # Once sub-real-42 sends its completion message back to parent -> next user turn is False
    write_records([
        {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "<USER_REQUEST>audit figures</USER_REQUEST>"},
        {"type": "PLANNER_RESPONSE", "input_tokens": 2000, "tool_calls": [
            {"name": "invoke_subagent", "args": {
                "Role": '"Figure Visual QA Auditor"',
                "Prompt": '"Monitor label overlap in fig1.png."',
            }},
        ]},
        {"type": "GENERIC", "content": 'Created the following subagent:\n{"conversationId": "sub-real-42"}'},
        {"type": "SYSTEM_MESSAGE", "content": "[Message] timestamp=2026-12-06T05:00:00Z sender=sub-real-42 priority=MESSAGE_PRIORITY_HIGH content=PASS"},
        {"type": "PLANNER_RESPONSE", "input_tokens": 2300, "content": "Visual QA passed."},
        {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "<USER_REQUEST>great</USER_REQUEST>"},
    ])
    assert sr.detect_midrun_user_turn(tfile, "great") is False

    # 6. Auto-cancelled TimerCondition schedule task from an earlier turn never poisons later idle turns
    write_records([
        {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "<USER_REQUEST>run with timer</USER_REQUEST>"},
        {"type": "GENERIC", "status": "RUNNING", "content": "Tool is running as a background task with task id: conv-1/task-timer\nTask Description: Timer: 5m, Prompt: check"},
        {"type": "PLANNER_RESPONSE", "input_tokens": 1800, "content": "Done."},
        {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "<USER_REQUEST>next idle turn</USER_REQUEST>"},
    ])
    assert sr.detect_midrun_user_turn(tfile, "next idle turn") is False


def test_declarative_subroutes_unified_in_stateless_and_session_modes(tmp_path, monkeypatch):
    monkeypatch.setenv("SKILL_ROUTER_STATE", str(tmp_path / "router_subroutes.json"))

    # Hardcoded Python subroute regexes are retired from skill_router.py
    for retired in ("_OBJECTION_RE", "_REVISE_DESCAR_RE", "_HANDOFF_WHITEBOX_RE", "_revise_subroute_line"):
        assert not hasattr(sr, retired), f"{retired} should live declaratively in triggers.json"

    # Triggers declare the shared subroutes schema
    pw_subs = {s["id"]: s for s in TRIG["paper-write"].get("subroutes", [])}
    rg_subs = {s["id"]: s for s in TRIG["research-gate"].get("subroutes", [])}
    assert {"objection", "revise"} <= set(pw_subs)
    assert pw_subs["revise"].get("state_trigger") == "populated_manuscript"
    assert "handoff" in rg_subs

    # Stateless _turn_context() and claude_hook() (no session_id) evaluate ALL 3 declarative subroutes
    stateless_obj = sr._turn_context("审稿人质疑我们不是真正的全局感受野怎么办", "")
    assert "rebuttal.md#hypothetical-or-real-objection" in stateless_obj
    stateless_ho = sr._turn_context("给我一个handoff提示词并完整展示架构", "")
    assert "handoff-archive.md#session-handoff-and-white-box-walkthrough" in stateless_ho
    claude_ho = sr.claude_hook({"prompt": "请输出交接提示词"})
    assert "handoff-archive.md#session-handoff-and-white-box-walkthrough" in claude_ho["hookSpecificOutput"]["additionalContext"]

    # Populated manuscript state_trigger works in stateless mode too
    pop_ws = tmp_path / "pop_stateless"
    sec_en = pop_ws / "latex" / "sections_en"
    sec_en.mkdir(parents=True)
    for idx in range(4):
        (sec_en / f"0{idx}_sec.tex").write_text("Concrete measured evidence. " * 40, encoding="utf-8")
    stateless_state = sr._turn_context("把新实验补进论文正文", str(pop_ws))
    assert "populated draft 1->N" in stateless_state and "writing-craft.md#calm-revision-discipline" in stateless_state

    # Session mode enforces per-subroute cooldown_turns independently of parent skill cooldown
    s1 = sr._turn_context_for_session("审稿人质疑基线不够强", "", None, "sess-sub-cd", now=100.0)
    assert "rebuttal.md#hypothetical-or-real-objection" in s1
    s2 = sr._turn_context_for_session("审稿人质疑消融不充分", "", None, "sess-sub-cd", now=110.0)
    assert "rebuttal.md#hypothetical-or-real-objection" not in s2
    sr._turn_context_for_session("ok", "", None, "sess-sub-cd", now=120.0)
    s4 = sr._turn_context_for_session("reviewer argue about baseline", "", None, "sess-sub-cd", now=130.0)
    assert "rebuttal.md#hypothetical-or-real-objection" in s4

    # Generic evaluation works for brand-new declarative subroutes without touching Python
    custom_root = tmp_path / "custom_skills"
    (custom_root / "demo-skill" / "references").mkdir(parents=True)
    (custom_root / "demo-skill" / "SKILL.md").write_text("# Demo\n", encoding="utf-8")
    (custom_root / "demo-skill" / "references" / "guide.md").write_text("## Deep Check\n", encoding="utf-8")
    (custom_root / "demo-skill" / "triggers.json").write_text(
        json.dumps({
            "keywords": ["demo-run"],
            "must_read": ["SKILL.md"],
            "subroutes": [{
                "id": "deep",
                "label": "deep check",
                "keywords": ["deep-audit"],
                "ref": "references/guide.md#deep-check",
                "then": "run deep check first.",
                "cooldown_turns": 2,
            }],
        }),
        encoding="utf-8",
    )
    monkeypatch.setenv("SKILL_ROUTER_ROOTS", str(custom_root))
    assert "guide.md#deep-check" in sr._turn_context("please deep-audit this", "")
    assert "guide.md#deep-check" in sr._turn_context_for_session("please deep-audit this", "", None, "sess-custom", now=200.0)


def test_per_turn_concurrent_skill_cap_and_explicit_name_override():
    assert sr.MAX_MATCHES_PER_TURN == 2

    # Prompt matching all 4 repo skills purely via keywords -> strictly capped at 2
    kitchen_sink = "帮我改一下论文摘要和引言，顺便画一张架构图示意图，修一下双栏公式溢出和三线表排版，再设计一张消融实验卡开训"
    capped = sr.route(kitchen_sink, TRIG)
    assert len(capped) == 2

    # Explicitly naming 1 skill prioritizes it first while still keeping total <= 2
    one_explicit = sr.route("用 latex-typeset 处理，顺便改论文摘要、画一张架构图、跑消融实验", TRIG)
    assert len(one_explicit) == 2
    assert one_explicit[0]["skill"] == "latex-typeset"

    # Explicitly naming 3 exact skills overrides the 2-skill cap and drops accidental 4th keyword hits
    three_explicit = sr.route("请同时按 paper-write、latex-typeset 和 paper-figure-craft 检查，另外提一下消融实验", TRIG)
    assert [m["skill"] for m in three_explicit] == ["latex-typeset", "paper-figure-craft", "paper-write"] or set(
        m["skill"] for m in three_explicit
    ) == {"paper-write", "latex-typeset", "paper-figure-craft"}
    assert len(three_explicit) == 3
    assert "research-gate" not in [m["skill"] for m in three_explicit]


def test_cjk_ascii_word_boundaries_and_subroute_require_skill():
    # English \b keywords embedded in Chinese without spaces must match cleanly
    assert "research-gate" in skills("帮我用triton融合这个算子加速")
    assert "paper-write" in skills("帮我写rebuttal回应审稿人")
    assert "paper-figure-craft" in skills("用matlab画一下loss对比曲线图")

    # Non-paper prose/code/sync prompts must NOT fire paper-write OR its revise subroute
    for non_paper in (
        "最新版本论文怎么没有被同步到obelisk里",
        "读一下这篇新出的ICML论文，帮我总结核心方法",
        "帮我搜一下2025年关于世界模型的论文",
        "把README润色一下，顺一下措辞",
        "把代码打磨一下准备提交",
        "帮我把这段代码冻结不要动",
        "把结论发到群里",
    ):
        assert "paper-write" not in skills(non_paper), non_paper
        assert "writing-craft.md#calm-revision-discipline" not in sr._turn_context(non_paper, ""), non_paper

    # Non-LaTeX overflow & web layout must NOT fire latex-typeset
    for non_typeset in (
        "训练时梯度溢出NaN了怎么办",
        "显存溢出了怎么排查",
        "这个网页双栏布局有点怪",
    ):
        assert "latex-typeset" not in skills(non_typeset), non_typeset

    # Mermaid handoff & cross-clause caption edits must NOT fire paper-figure-craft
    assert "paper-figure-craft" not in skills("把Card 081交接给新窗口，画一下数据流图")
    assert "research-gate" in skills("把Card 081交接给新窗口，画一下数据流图")
    assert "handoff-archive.md#session-handoff-and-white-box-walkthrough" in sr._turn_context(
        "把Card 081交接给新窗口，画一下数据流图", ""
    )
    assert "paper-figure-craft" not in skills("把前面画的辅助线删掉，再把图2的caption改一下")
    assert "paper-write" in skills("把图1的caption润色一下")
    assert "paper-figure-craft" not in skills("把图1的caption润色一下")

    # Pre-coding probes & loss vetting must fire research-gate
    assert "research-gate" in skills("帮我做个5分钟最小反例探针验证零残差假设")
    assert "research-gate" in skills("这个loss设计合理吗？帮我先评审一下再写代码")


def test_training_precision_resume_pack_triggers_and_always_on_brief_guardrail():
    for prompt in (
        "把 --allow-tf32 默认开启，支持旧 resume.pth 无缝续训，重新打包",
        "把 tf32 设成默认并重新打包压缩包",
        "跑一下单测并检查 launch_4xa100_single_arm.sh",
        "把多卡 DDP 的 torchrun 启动脚本修一下",
    ):
        assert "research-gate" in skills(prompt), prompt
    ctx = sr._turn_context("把 --allow-tf32 默认开启并重新打包", "")
    assert "dispatch_gpt.py" in ctx and "codexhost delegate" in ctx
    assert "dispatch_gpt.py" in sr._brief_module().REMINDER
    assert "precision" in sr._brief_module().REMINDER








