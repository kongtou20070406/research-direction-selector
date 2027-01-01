"""Dual positive + negative tests for v9.8.2 Codex-only `codex` routing & `pi` read-only Python + Obelisk analysis."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import dispatch_gpt  # noqa: E402
from rds.kernel import profile as rds_profile  # noqa: E402  # noqa: E402
from rds.compute import swarm_runner as rt  # noqa: E402  # noqa: E402


def test_is_codex_model_separates_codex_vs_non_codex() -> None:
    for m in ("", "engineering-worker", "gpt-5", "gpt-4o", "codex/o3-pro", "openai/o3", "o4-mini", "codex-mini"):
        assert __import__("rds.compute.exec", fromlist=["*"]).is_codex_model(m) is True, m
    for m in (
        "stepthesis/step-5",
        "cursor/grok-4.7@500k",
        "cursor/composer-2.5",
        "workbuddy/kimi-k3.1-pro",
        "tencent-cloud/deepseek-v4.1-flash",
        "group/hy4",
        "step-5",
        "grok-4.7",
        "claude-sonnet-4",
        "gemini-2.5-pro",
    ):
        assert __import__("rds.compute.exec", fromlist=["*"]).is_codex_model(m) is False, m


def test_build_codex_exec_cmd_routes_only_codex_models_to_codex(tmp_path: Path) -> None:
    out_file = tmp_path / "out.md"
    fake_which = lambda name: "/usr/bin/pi" if name == "pi" else None
    no_pi = lambda name: None

    # Non-Codex models route to `pi` with read+bash (for Python + obelisk), never `codex`
    cmd_step5 = __import__('rds.compute.exec', fromlist=['build_codex_exec_cmd']).build_codex_exec_cmd(
        cwd=tmp_path, model="stepthesis/step-5", sandbox="read-only",
        out_file=out_file, backend="magpie", which_fn=fake_which,
    )
    assert __import__("rds.compute.exec", fromlist=["*"])._is_pi_cmd(cmd_step5) is True
    assert "exec" not in cmd_step5
    assert cmd_step5[cmd_step5.index("--model") + 1] == "stepthesis/step-5"
    tools_ro = cmd_step5[cmd_step5.index("--tools") + 1].split(",")
    assert "read" in tools_ro and "bash" in tools_ro
    assert "edit" not in tools_ro and "write" not in tools_ro

    # Pure reasoning disables tools on `pi`
    cmd_pure = __import__('rds.compute.exec', fromlist=['build_codex_exec_cmd']).build_codex_exec_cmd(
        cwd=tmp_path, model="cursor/grok-4.7@500k", sandbox="read-only",
        out_file=out_file, backend="magpie", pure_reasoning=True, which_fn=fake_which,
    )
    assert __import__("rds.compute.exec", fromlist=["*"])._is_pi_cmd(cmd_pure) and "--no-tools" in cmd_pure and "--tools" not in cmd_pure

    # Workspace-write enables edit/write on `pi`
    cmd_wr = __import__('rds.compute.exec', fromlist=['build_codex_exec_cmd']).build_codex_exec_cmd(
        cwd=tmp_path, model="stepthesis/step-5", sandbox="workspace-write",
        out_file=out_file, backend="magpie", which_fn=fake_which,
    )
    tools_wr = cmd_wr[cmd_wr.index("--tools") + 1].split(",")
    assert "edit" in tools_wr and "write" in tools_wr and "bash" in tools_wr

    # Codex models ALWAYS stay on `codex exec` even when `pi` is installed
    cmd_codex = __import__('rds.compute.exec', fromlist=['build_codex_exec_cmd']).build_codex_exec_cmd(
        cwd=tmp_path, model="codex/o3-pro", sandbox="read-only",
        out_file=out_file, backend="magpie", which_fn=fake_which,
    )
    assert __import__("rds.compute.exec", fromlist=["*"])._is_pi_cmd(cmd_codex) is False
    assert "exec" in cmd_codex and cmd_codex[cmd_codex.index("-m") + 1] == "codex/o3-pro"

    # Graceful fallback when `pi` is not installed
    cmd_fb = __import__('rds.compute.exec', fromlist=['build_codex_exec_cmd']).build_codex_exec_cmd(
        cwd=tmp_path, model="stepthesis/step-5", sandbox="read-only",
        out_file=out_file, backend="magpie", which_fn=no_pi,
    )
    assert "exec" in cmd_fb and cmd_fb[cmd_fb.index("-m") + 1] == "stepthesis/step-5"


def test_run_agent_exec_captures_pi_stdout_and_dispatch_includes_obelisk(tmp_path: Path, monkeypatch) -> None:
    out_file = tmp_path / "reply.txt"
    pi_cmd = ["/usr/bin/pi", "-p", "--mode", "text", "--no-extensions", "--no-session", "--model", "stepthesis/step-5", "--tools", "read,bash,grep,find,ls"]

    def _fake_runner(cmd, *, input, timeout, **kw):
        return subprocess.CompletedProcess(cmd, 0, stdout="computed correlation r=-0.61\n", stderr="")

    proc = __import__('rds.compute.exec', fromlist=['run_agent_exec']).run_agent_exec(
        pi_cmd, prompt="analyze", cwd=tmp_path, model="stepthesis/step-5",
        sandbox="read-only", out_file=out_file, runner=_fake_runner, backend="magpie",
    )
    assert proc.returncode == 0
    assert getattr(proc, "backend", "") == "pi"
    assert out_file.read_text(encoding="utf-8").strip() == "computed correlation r=-0.61"

    # dispatch_worker injects read-only Python + obelisk guidance and routes step-5 to pi
    repo = tmp_path / "repo"
    repo.mkdir()
    captured: dict[str, object] = {}

    def _fake_dispatch_runner(cmd, *, input, timeout, **kw):
        captured["cmd"] = list(cmd)
        captured["prompt"] = input
        return subprocess.CompletedProcess(cmd, 0, stdout="analysis done\n", stderr="")

    monkeypatch.setattr(__import__("rds.compute.exec", fromlist=["*"]), "has_pi_cli", lambda **kw: True)
    monkeypatch.setattr(rds_profile, "pi_executable", lambda: ["/usr/bin/pi"])
    monkeypatch.setattr(dispatch_gpt.awd, "git_changed_files", lambda r: [])
    monkeypatch.setattr(dispatch_gpt.awd, "accept_deliverable", lambda *a, **kw: {"ok": True, "errors": []})
    res = dispatch_gpt.dispatch_worker(
        repo=repo, task_id="ana1", prompt="check raw json", model="stepthesis/step-5",
        sandbox="read-only", runner=_fake_dispatch_runner,
    )
    assert res["ok"] is True
    assert __import__("rds.compute.exec", fromlist=["*"])._is_pi_cmd(captured["cmd"]) is True
    assert "obelisk --search" in str(captured["prompt"])
    assert "PYTHONDONTWRITEBYTECODE=1" in str(captured["prompt"])


def test_swarm_readonly_tools_and_v982_hygiene() -> None:
    ro = rt.READONLY_TOOLS.split(",")
    assert "read" in ro and "bash" in ro and "grep" in ro
    assert "edit" not in ro and "write" not in ro

    prompt = rt.build_worker_prompt(
        swarm={"swarm_id": "s1", "title": "test", "project_root": "/proj", "default_max_depth": 3, "default_harness": "pi"},
        worker={"worker_name": "w1", "brief": "analyze json", "wave": 1, "workspace_mode": "inherit", "workdir": "/proj"},
        parent_rows=[], tombstones=[], pending_mentions=[],
    )
    assert "obelisk --search" in prompt and "PYTHONDONTWRITEBYTECODE=1" in prompt

    # Version parity & module caps enforced centrally by test_doc_hygiene / contracts/v8/test_v8_version_parity.py
