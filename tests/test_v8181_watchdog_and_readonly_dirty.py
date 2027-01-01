"""Tests for RDS v8.18.1: streaming idle/stall watchdog, timeout=0 unlimited streaming, and read-only parallel dirty-tree tolerance."""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
for _p in (str(ROOT / "scripts"), str(ROOT / "skills" / "research-gate" / "scripts")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import dispatch_gpt  # noqa: E402
import rds_cli  # noqa: E402
from rds.kernel import profile as rds_profile  # noqa: E402


def _py_cmd(code: str) -> list[str]:
    return [sys.executable, "-E", "-s", "-X", "utf8", "-B", "-u", "-c", code]


def test_streaming_watchdog_keeps_active_process_alive_beyond_idle_window_with_unlimited_timeout():
    # Streams 8 ticks spaced 0.12s apart (~0.96s total) while idle_timeout=0.45s and timeout=0 (unlimited).
    script = (
        "import sys, time\n"
        "for i in range(8):\n"
        "    print(f'tick-{i}', flush=True)\n"
        "    time.sleep(0.12)\n"
        "print('DONE', flush=True)\n"
    )
    t0 = time.monotonic()
    proc = __import__("rds.compute.exec", fromlist=["*"]).run_subprocess_with_watchdog(
        _py_cmd(script),
        timeout=0,
        idle_timeout=0.45,
        poll_interval=0.04,
    )
    elapsed = time.monotonic() - t0
    assert proc.returncode == 0
    assert "tick-0" in proc.stdout and "tick-7" in proc.stdout and "DONE" in proc.stdout
    assert elapsed >= 0.7


def test_streaming_watchdog_kills_silent_stall_before_wall_cap():
    # Prints one initial line then hangs silently; idle_timeout=0.35s must kill it well before wall timeout=20s.
    script = "import time\nprint('started', flush=True)\ntime.sleep(20)\n"
    t0 = time.monotonic()
    with pytest.raises(__import__("rds.compute.exec", fromlist=["*"]).IdleTimeoutExpired) as exc_info:
        __import__("rds.compute.exec", fromlist=["*"]).run_subprocess_with_watchdog(
            _py_cmd(script),
            timeout=20,
            idle_timeout=0.35,
            poll_interval=0.04,
        )
    elapsed = time.monotonic() - t0
    assert isinstance(exc_info.value, subprocess.TimeoutExpired)
    assert "stalled" in str(exc_info.value)
    assert elapsed < 4.0


def test_streaming_watchdog_enforces_explicit_wall_timeout_even_when_streaming():
    # Continuously outputs so idle watchdog never trips, but wall timeout=0.5s must still terminate it.
    script = (
        "import time\n"
        "for i in range(100):\n"
        "    print(f'alive-{i}', flush=True)\n"
        "    time.sleep(0.05)\n"
    )
    with pytest.raises(subprocess.TimeoutExpired) as exc_info:
        __import__("rds.compute.exec", fromlist=["*"]).run_subprocess_with_watchdog(
            _py_cmd(script),
            timeout=0.5,
            idle_timeout=10.0,
            poll_interval=0.04,
        )
    assert not isinstance(exc_info.value, __import__("rds.compute.exec", fromlist=["*"]).IdleTimeoutExpired)


def test_streaming_watchdog_resets_on_heartbeat_file_updates(tmp_path):
    hb = tmp_path / "reply.txt"
    script = (
        "from pathlib import Path; import sys, time\n"
        "p = Path(sys.argv[1])\n"
        "for i in range(7):\n"
        "    p.write_text(f'chunk-{i}\\n', encoding='utf-8')\n"
        "    time.sleep(0.12)\n"
    )
    proc = __import__("rds.compute.exec", fromlist=["*"]).run_subprocess_with_watchdog(
        [*_py_cmd(script), str(hb)],
        timeout=0,
        idle_timeout=0.45,
        heartbeat_files=(hb,),
        poll_interval=0.04,
    )
    assert proc.returncode == 0
    assert hb.read_text(encoding="utf-8").strip() == "chunk-6"


def _init_dirty_git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo, check=True, capture_output=True)
    (repo / "base.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "base.py"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
    # Simulate a parallel session with uncommitted edits + cache residue.
    (repo / "parallel_wip.py").write_text("wip = True\n", encoding="utf-8")
    cache_dir = repo / "__pycache__"
    cache_dir.mkdir()
    (cache_dir / "stale.pyc").write_bytes(b"pyc")
    return repo


def test_dispatch_worker_readonly_tolerates_parallel_dirty_tree_while_write_refuses(tmp_path):
    repo = _init_dirty_git_repo(tmp_path)
    calls: list[list[str]] = []

    def fake_runner(cmd, **kw):
        calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, stdout="READONLY_OK", stderr="")

    # 1. Read-only mode tolerates parallel dirty tree and cache residue.
    ro = dispatch_gpt.dispatch_worker(
        repo=repo,
        task_id="ro1",
        prompt="inspect code",
        model="m",
        sandbox="read-only",
        timeout=0,
        idle_timeout=120,
        runner=fake_runner,
    )
    assert ro["ok"] is True
    assert ro["returncode"] == 0
    assert ro["reply"] == "READONLY_OK"
    assert "parallel_wip.py" in ro["preexisting_dirty"]
    assert len(calls) == 1

    # 2. Workspace-write refuses dirty tree BEFORE invoking worker (zero tokens burned).
    wr_blocked = dispatch_gpt.dispatch_worker(
        repo=repo,
        task_id="wr1",
        prompt="edit code",
        model="m",
        sandbox="workspace-write",
        allow=["base.py"],
        runner=fake_runner,
    )
    assert wr_blocked["ok"] is False
    assert wr_blocked["returncode"] == 2
    assert "dirty tree" in wr_blocked["stderr"]
    assert len(calls) == 1  # runner was NOT called

    # 3. Explicit allow_dirty=True lets workspace-write proceed (though acceptance gate still enforces scope/cache).
    wr_optin = dispatch_gpt.dispatch_worker(
        repo=repo,
        task_id="wr2",
        prompt="edit code",
        model="m",
        sandbox="workspace-write",
        allow_dirty=True,
        runner=fake_runner,
    )
    assert len(calls) == 2
    assert wr_optin["returncode"] == 0


def test_defaults_cli_forwarding_and_openai_http_zero_timeout(tmp_path, monkeypatch):
    assert __import__("rds.compute.exec", fromlist=["*"]).DEFAULT_EXEC_TIMEOUT == 0
    assert __import__("rds.compute.exec", fromlist=["*"]).DEFAULT_IDLE_TIMEOUT == 300

    # Deep-reasoning models (e.g. o3-pro, gpt-6.3-astra, deepseek-reasoner, claude-opus-4) and high/xhigh effort
    # keep active silence watchdogs even when wall-clock `timeout=0` (unlimited while streaming).
    # Only explicit `idle_timeout=0` (or None) disables the silence watchdog.
    from rds.compute import exec as rds_exec
    assert rds_exec.is_deep_reasoning_model("openai/o3-pro") is True
    assert rds_exec.is_deep_reasoning_model("codex/gpt-6.3-astra") is True
    assert rds_exec.is_deep_reasoning_model("deepseek/deepseek-reasoner") is True
    assert rds_exec.is_deep_reasoning_model("anthropic/claude-opus-4") is True
    assert rds_exec.is_deep_reasoning_model("openai/gpt-5-mini") is False
    assert rds_exec.effective_idle_timeout("openai/o3-pro", 300, 1800) == 1800.0
    assert rds_exec.effective_idle_timeout("openai/o3-pro", 300, 600) == 900.0
    assert rds_exec.effective_idle_timeout("openai/o3-pro", 300, 0) == 900.0
    assert rds_exec.effective_idle_timeout("codex/gpt-6.3-astra", rds_exec.UNSET_IDLE_TIMEOUT, 0) == 900.0
    assert rds_exec.effective_idle_timeout("openai/gpt-5-mini", rds_exec.UNSET_IDLE_TIMEOUT, 0, effort="high") == 900.0
    assert rds_exec.effective_idle_timeout("openai/gpt-5-mini", 300, 0) == 300.0
    assert rds_exec.effective_idle_timeout("openai/gpt-5-mini", 300, 1800) == 300.0
    assert rds_exec.effective_idle_timeout("openai/o3-pro", 120, 0) == 120.0
    assert rds_exec.effective_idle_timeout("openai/o3-pro", 0, 0) is None
    assert rds_exec.effective_idle_timeout("openai/gpt-5-mini", 0, 0) is None

    # Verify openai-http converts timeout=0 to idle_timeout instead of passing 0s socket timeout.
    seen_timeouts: list[float | int | None] = []

    def fake_http(prompt, *, model, sandbox, out_file, timeout):
        seen_timeouts.append(timeout)
        return subprocess.CompletedProcess(["openai-http", model], 0, stdout="ok", stderr="")

    monkeypatch.setattr(__import__("rds.compute.exec", fromlist=["*"]), "run_openai_http", fake_http)
    __import__("rds.compute.exec", fromlist=["*"]).run_agent_exec(
        ["codex", "exec", "-"],
        prompt="hi",
        cwd=tmp_path,
        model="m",
        out_file=tmp_path / "out.txt",
        timeout=0,
        idle_timeout=120,
        runner=None,
        backend="openai-http",
    )
    assert seen_timeouts == [120]

    # Verify rds ask forwards --timeout, --idle-timeout, and --allow-dirty cleanly.
    captured_argv: list[str] = []

    class _FakeDisp:
        @staticmethod
        def main(argv):
            captured_argv.extend(argv)
            return 0

    monkeypatch.setattr(rds_cli, "_load_domain", lambda name: _FakeDisp if name == "rds.compute.dispatch" else __import__(name, fromlist=["*"]))
    rc = rds_cli._cmd_ask(["--repo", str(tmp_path), "--timeout", "0", "--idle-timeout", "120", "--allow-dirty", "check", "all"])
    assert rc == 0
    assert "--timeout" in captured_argv and captured_argv[captured_argv.index("--timeout") + 1] == "0"
    assert "--idle-timeout" in captured_argv and captured_argv[captured_argv.index("--idle-timeout") + 1] == "120"
    assert "--allow-dirty" in captured_argv


def test_reader_mode_unclamped_timeout_and_streaming_never_truncates_live_output(tmp_path, monkeypatch):
    pw_dir = str(ROOT / "skills" / "paper-write" / "scripts")
    if pw_dir not in sys.path:
        sys.path.insert(0, pw_dir)
    from rds.compute import harness as rds_harness
    from rds.doc import review_panel as review_panel

    # 1. review_panel CLI --mode reader no longer clamps timeout to 360s; defaults to 0 (streaming) and forwards --idle-timeout
    seen_reader_kw: list[dict] = []

    def _fake_run_reader(target, **kw):
        seen_reader_kw.append(dict(kw))
        return {"mode": "reader", "ok": True, "stall_count": 0, "blocking_count": 0, "front": {"ok": True}, "body": {"ok": True}, "stalls": []}

    monkeypatch.setattr(review_panel, "run_reader", _fake_run_reader)
    tex = tmp_path / "main.tex"
    tex.write_text("\\documentclass{article}\\begin{document}Hi.\\end{document}\n", encoding="utf-8")

    assert review_panel.main([str(tex), "--mode", "reader", "--out-dir", str(tmp_path / "o1")]) == 0
    assert seen_reader_kw[-1]["timeout"] == 0
    assert seen_reader_kw[-1]["idle_timeout"] is __import__("rds.doc.review_core", fromlist=["*"]).UNSET_IDLE_TIMEOUT

    assert review_panel.main([str(tex), "--mode", "reader", "--timeout", "1200", "--idle-timeout", "420", "--out-dir", str(tmp_path / "o2")]) == 0
    assert seen_reader_kw[-1]["timeout"] == 1200
    assert seen_reader_kw[-1]["idle_timeout"] == 420

    # 2. End-to-end review_panel._call_reviewer_ex keeps actively streaming subprocess alive beyond idle window (timeout=0)
    streamer = (
        "from pathlib import Path; import sys, time\n"
        "for i in range(7):\n"
        "    print(f'reasoning-step-{i}', file=sys.stderr, flush=True)\n"
        "    time.sleep(0.3)\n"
        "Path(sys.argv[1]).write_text('{\"ok\": true}', encoding='utf-8')\n"
    )
    out_f = tmp_path / "rev_out.json"
    _re = __import__("rds.compute.exec", fromlist=["*"])
    monkeypatch.setattr(_re, "detect_provider_backend", lambda *a, **k: "codex")
    monkeypatch.setattr(
        _re,
        "build_codex_exec_cmd",
        lambda **kw: [*_py_cmd(streamer), str(kw["out_file"])],
    )
    ok_s, text_s, _ = __import__("rds.doc.review_core", fromlist=["call_reviewer_text"]).call_reviewer_text(
        "read paper",
        cwd=tmp_path,
        model="codex/gpt-6.3-astra",
        effort="high",
        out_file=out_f,
        timeout=0,
        idle_timeout=1.5,
        runner=None,
    )
    assert ok_s is True and '"ok": true' in text_s

    # 3. rds_harness._exec_cmd uses streaming watchdog (active output survives; silent hang raises IdleTimeoutExpired)
    spawned_pids: list[int] = []
    h_stream = (
        "import json, sys, time\n"
        "for i in range(7):\n"
        "    print(f'working-{i}', file=sys.stderr, flush=True)\n"
        "    time.sleep(0.3)\n"
        "print(json.dumps({'type': 'message', 'text': 'STREAM_DONE'}), flush=True)\n"
    )
    r_ok = rds_harness._exec_cmd(
        _py_cmd(h_stream),
        harness="codex",
        prompt="",
        use_stdin=False,
        cwd=tmp_path,
        model="codex/gpt-6.3-astra",
        role="worker",
        timeout=0,
        idle_timeout=1.5,
        on_spawn=spawned_pids.append,
    )
    assert r_ok["ok"] is True and "STREAM_DONE" in r_ok["text"] and len(spawned_pids) == 1

    h_hang = "import time\ntime.sleep(20)\n"
    r_hang = rds_harness._exec_cmd(
        _py_cmd(h_hang),
        harness="codex",
        prompt="",
        use_stdin=False,
        cwd=tmp_path,
        model="codex/gpt-6.3-astra",
        role="worker",
        timeout=0,
        idle_timeout=0.6,
    )
    assert r_hang["ok"] is False and r_hang["returncode"] == 124 and "IdleTimeoutExpired" in str(r_hang["error"])

