#!/usr/bin/env python3
"""Tests for automatic zero-context Cold-Read PI Challenge & 0-token tunnel-vision detector."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
for sub in (REPO_ROOT, REPO_ROOT / "scripts"):
    if str(sub) not in sys.path:
        sys.path.insert(0, str(sub))

import rds_cli  # noqa: E402
import rds_cold_read  # noqa: E402
import rds_status  # noqa: E402
import skill_router  # noqa: E402


def test_deterministic_detector_catches_all_4_real_traps_and_stays_silent_when_clean(tmp_path: Path) -> None:
    (tmp_path / "GOAL.md").write_text("# Goal\nBreak OOD multi-hop reasoning wall.\n", encoding="utf-8")

    # Negative: clean mundane prompt must NOT trigger false alarms
    clean = rds_cold_read.detect_tunnel_vision(tmp_path, prompt="Run unit tests for the dataloader.")
    assert clean["triggered"] is False and clean["signals"] == [] and clean["pi_questions"] == []

    # 1. Fragmentation / patchwork findings
    frag = rds_cold_read.detect_tunnel_vision(tmp_path, prompt="目前我们沉淀出 4 项独立原创学术发现：发现 1 评测，发现 2 曲率，发现 3 探测，发现 4 冷启动")
    assert frag["triggered"] is True and any(s["code"] == "FRAGMENTATION_ALERT" for s in frag["signals"])

    # 2. Unexplained boundary wrapped in unified operator
    wrap = rds_cold_read.detect_tunnel_vision(tmp_path, prompt="Push-T 接触卡死失效，准备直接上大一统算子 UKI/EKI 统计线性化验证")
    assert wrap["triggered"] is True and any(s["code"] == "UNEXPLAINED_BOUNDARY" for s in wrap["signals"])

    # 3. Stacking extra backbone / heavy constraint
    stack = rds_cold_read.detect_tunnel_vision(tmp_path, prompt="准备从零训第二互补骨干做 256-D 融合和双流球面草稿机")
    assert stack["triggered"] is True and any(s["code"] == "STACKING_OR_STALL" for s in stack["signals"])

    # 4. Upstream proxy saturated while downstream stuck
    split = rds_cold_read.detect_tunnel_vision(tmp_path, prompt="上游 UNK_AUC 首破 0.99003，但下游 VAL20 依然没过 98，离 99 目标差 1.16 分")
    assert split["triggered"] is True and any(s["code"] == "UPSTREAM_DOWNSTREAM_SPLIT" for s in split["signals"])


def test_zero_context_cold_read_sterile_digest_and_dual_channel_hook(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "GOAL.md").write_text("# Goal\nAchieve true OOD generalization.\n", encoding="utf-8")
    captured_prompts: list[str] = []

    def fake_caller(prompt: str, target: dict, **kw):
        captured_prompts.append(prompt)
        return json.dumps({
            "verdict": "stop_and_diagnose",
            "sunk_cost_blind_spot": "Wrapping an undiagnosed non-smooth contact failure in a heavier UKI/EKI operator.",
            "hidden_assumption_to_drop": "Assume 1GN failed only due to step size h rather than contact discontinuity.",
            "pi_questions_for_user": [
                "牛顿高斯在不连续接触上失效的本质原因是什么？",
                "冻结底座在 Push-T 接触区的 Oracle 上限到底有没有救？",
            ],
        }, ensure_ascii=False), ""

    res = rds_cold_read.run_cold_read_challenge(
        tmp_path,
        proposal="Push-T 接触卡死，准备直接上大一统算子 UKI/EKI 验证",
        caller=fake_caller,
        allow_network=False,
    )
    assert res["challenge"]["verdict"] == "stop_and_diagnose"
    assert res["used_fallback"] is False
    assert (tmp_path / ".rds" / "cold_read_latest.json").is_file()
    assert len(captured_prompts) == 1 and len(captured_prompts[0]) < 2200

    # Hook must remind BOTH main AI (additionalContext) and user (user_md), and dedup on repeat!
    prof = {"cold_read_challenge": {"enabled": True, "auto_spawn_llm": False, "ttl_hours": 12}}
    ctx1, user1, upd1 = rds_cold_read.hook_cold_read_challenge(
        "继续推进", cwd=tmp_path, profile=prof, session_cache={}, same_prompt=False,
    )
    assert "[RDS Cold-Read PI Challenge" in ctx1
    assert "牛顿高斯在不连续接触上失效" in ctx1
    assert "[RDS Cold-Read PI" in user1
    assert upd1.get("cold_read_injected_ts") == res["generated_at"]

    # Second turn with same cached receipt: zero duplicate spam
    ctx2, user2, upd2 = rds_cold_read.hook_cold_read_challenge(
        "继续推进", cwd=tmp_path, profile=prof, session_cache=upd1, same_prompt=False,
    )
    assert ctx2 == "" and user2 == "" and upd2 == {}

    # CLI `rds review --mode challenge --offline --json` works cleanly with zero new top-level verbs
    assert rds_cli.main(["review", "--mode", "challenge", "--root", str(tmp_path), "--offline", "--json", "--proposal", "准备上 4 项独立发现"]) == 0
    cli_out = json.loads(capsys.readouterr().out)
    assert cli_out["challenge"]["verdict"] in ("challenge", "stop_and_diagnose")

    # `rds status` surfaces `cold_read` automatically when a cached challenge exists
    st = rds_status.collect_status(tmp_path)
    assert st["cold_read"] is not None and len(st["cold_read"]["pi_questions"]) >= 1

    # End-to-end `skill_router._build_hook_parts` catches the AI's OWN last report even when user says "继续"
    tr = tmp_path / "transcript.jsonl"
    tr.write_text(
        json.dumps({"role": "assistant", "text": "上游 UNK_AUC 首破 0.99003，但下游 VAL20 依然没过 98，准备从零训第二互补骨干做 256-D 融合。"}, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    ctx_r, user_r = skill_router._build_hook_parts(
        "继续", cwd=tmp_path, profile_path=None, session_id="", transcript_path=tr,
    )
    assert "STACKING_OR_STALL" in ctx_r or "UPSTREAM_DOWNSTREAM_SPLIT" in ctx_r
    assert "RDS" in user_r
