"""0-token unit & regression suite for v9.0.0 RLM recursive coroutine & multi-harness RDS Swarm."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from rds.compute import quota as quota_router  # noqa: E402  # noqa: E402
import rds_cli  # noqa: E402
from rds.kernel import commands as rds_commands  # noqa: E402  # noqa: E402
from rds.compute import harness as rds_harness  # noqa: E402  # noqa: E402
from rds.compute import swarm_engine as rds_swarm  # noqa: E402  # noqa: E402
import rds_swarm_mcp  # noqa: E402
from rds.compute import swarm_runner as rt  # noqa: E402  # noqa: E402
from rds.compute import swarm_store as store  # noqa: E402  # noqa: E402


def _codex_jsonl(thread_id: str, payload: dict, *, inp: int = 120, out: int = 40, cached: int = 10) -> str:
    return "\n".join([
        json.dumps({"type": "thread.started", "thread_id": thread_id}),
        json.dumps({"type": "item.completed", "item": {"type": "command_execution", "command": "pytest -q"}}),
        json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(payload)}}),
        json.dumps({"type": "turn.completed", "usage": {"input_tokens": inp, "cached_input_tokens": cached, "output_tokens": out}}),
    ]) + "\n"


def _claude_jsonl(session_id: str, payload: dict, *, inp: int = 200, out: int = 80) -> str:
    return "\n".join([
        json.dumps({"type": "system", "subtype": "init", "session_id": session_id}),
        json.dumps({
            "type": "assistant",
            "message": {
                "content": [
                    {"type": "tool_use", "name": "Read", "input": {"path": "src/app.py"}},
                    {"type": "text", "text": json.dumps(payload)},
                ],
                "usage": {"input_tokens": inp, "output_tokens": out},
            },
        }),
        json.dumps({
            "type": "result",
            "subtype": "success",
            "session_id": session_id,
            "result": json.dumps(payload),
            "usage": {"input_tokens": inp, "output_tokens": out, "cache_read_input_tokens": 15},
        }),
    ]) + "\n"


def _pi_jsonl(session_id: str, payload: dict, *, inp: int = 50, out: int = 25) -> str:
    return "\n".join([
        json.dumps({"type": "session", "id": session_id}),
        json.dumps({"type": "tool_execution_start", "toolName": "read", "args": {"path": "a.py"}}),
        json.dumps({
            "type": "message_end",
            "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": json.dumps(payload)}],
                "usage": {"input": inp, "output": out},
            },
        }),
    ]) + "\n"


def _gemini_jsonl(session_id: str, payload: dict, *, inp: int = 90, out: int = 30) -> str:
    return "\n".join([
        json.dumps({"type": "init", "session_id": session_id}),
        json.dumps({"type": "tool_use", "tool_name": "grep", "parameters": {"q": "loss"}}),
        json.dumps({"type": "message", "role": "assistant", "content": json.dumps(payload)}),
        json.dumps({"type": "result", "session_id": session_id, "response": json.dumps(payload), "stats": {"input_tokens": inp, "output_tokens": out}}),
    ]) + "\n"


def test_harness_parse_stream_and_cmd_builders_all_four(tmp_path: Path) -> None:
    payload = {"gist": "OK", "artifact_paths": ["out/r.json"], "context_refs": [{"kind": "file", "path": "src/m.py", "lines": "L1-L20"}], "metrics": {"acc": 0.95}}

    p_pi = rds_harness.parse_stream("pi", _pi_jsonl("pi_sess_01", payload))
    assert p_pi["session_id"] == "pi_sess_01" and p_pi["json"]["gist"] == "OK"
    assert p_pi["token_usage"]["total_tokens"] == 75 and len(p_pi["tool_calls"]) == 1

    p_cx = rds_harness.parse_stream("codex", _codex_jsonl("th_codex_99", payload))
    assert p_cx["session_id"] == "th_codex_99" and p_cx["json"]["metrics"]["acc"] == 0.95
    assert p_cx["token_usage"]["total_tokens"] == 160 and p_cx["token_usage"]["cached_input_tokens"] == 10
    assert p_cx["tool_calls"][0]["name"] == "command_execution"

    p_cl = rds_harness.parse_stream("claude", _claude_jsonl("cl_uuid_77", payload))
    assert p_cl["session_id"] == "cl_uuid_77" and p_cl["json"]["gist"] == "OK"
    assert p_cl["token_usage"]["total_tokens"] == 280 and p_cl["token_usage"]["cached_input_tokens"] == 15
    assert p_cl["tool_calls"][0]["name"] == "Read"

    p_gm = rds_harness.parse_stream("gemini", _gemini_jsonl("gem_sess_42", payload))
    assert p_gm["session_id"] == "gem_sess_42" and p_gm["json"]["gist"] == "OK"
    assert p_gm["token_usage"]["total_tokens"] == 120 and p_gm["tool_calls"][0]["name"] == "grep"

    # Build spawn & resume cmds across all 4 harnesses + reject unsafe session IDs
    fake_which = lambda name: f"/usr/bin/{name}"
    pi_cmd, pi_stdin, pi_sid = rds_harness.build_spawn_cmd("pi", "hi", cwd=tmp_path, session_dir=tmp_path / "s", which_fn=fake_which)
    assert "--session-dir" in pi_cmd and "--session-id" in pi_cmd and "--no-session" not in pi_cmd and not pi_stdin and pi_sid
    pi_res, _ = rds_harness.build_resume_cmd("pi", pi_sid, "next", cwd=tmp_path, session_dir=tmp_path / "s", which_fn=fake_which)
    assert "--session" in pi_res and pi_sid in pi_res

    cx_cmd, cx_stdin, _ = rds_harness.build_spawn_cmd("codex", "fix bug", cwd=tmp_path, write_enabled=True, which_fn=fake_which)
    assert "exec" in cx_cmd and "--json" in cx_cmd and "--ephemeral" not in cx_cmd and "-s" in cx_cmd and "workspace-write" in cx_cmd and cx_stdin
    cx_res, cx_r_stdin = rds_harness.build_resume_cmd("codex", "th_codex_99", "continue", cwd=tmp_path, which_fn=fake_which)
    assert cx_res[1:3] == ["exec", "resume"] and "th_codex_99" in cx_res and "-C" not in cx_res and "-s" not in cx_res and cx_r_stdin

    cl_cmd, cl_stdin, _ = rds_harness.build_spawn_cmd("claude", "review", cwd=tmp_path, write_enabled=False, which_fn=fake_which)
    assert "--output-format" in cl_cmd and "stream-json" in cl_cmd and "--verbose" in cl_cmd and "--tools" in cl_cmd and cl_stdin
    cl_res, _ = rds_harness.build_resume_cmd("claude", "cl_uuid_77", "recheck", cwd=tmp_path, write_enabled=True, which_fn=fake_which)
    assert "--resume" in cl_res and "cl_uuid_77" in cl_res and "--permission-mode" in cl_res

    gm_cmd, gm_stdin, _ = rds_harness.build_spawn_cmd("gemini", "probe", cwd=tmp_path, write_enabled=True, which_fn=fake_which)
    assert "--output-format" in gm_cmd and "stream-json" in gm_cmd and "--yolo" in gm_cmd and gm_stdin
    gm_res, _ = rds_harness.build_resume_cmd("gemini", "gem_sess_42", "more", cwd=tmp_path, which_fn=fake_which)
    assert "--resume" in gm_res and "gem_sess_42" in gm_res

    for bad_sid in ("", "--flag-inject", "../escape", "bad sid with space"):
        with pytest.raises(ValueError):
            rds_harness.build_resume_cmd("codex", bad_sid, "x", cwd=tmp_path, which_fn=fake_which)


def test_harness_probe_auto_routing_quota_cooldown_and_fallback(tmp_path: Path, monkeypatch) -> None:
    which_map = {"pi": "/bin/pi", "codex": "/bin/codex", "claude": "/bin/claude", "gemini": None}
    fake_which = lambda name: which_map.get(name)

    def ver_runner(cmd, **kw):
        exe = Path(cmd[0]).name
        return subprocess.CompletedProcess(cmd, 0, stdout=f"{exe} 1.0.0\n", stderr="")

    rep = rds_harness.probe_harnesses(include_version=True, which_fn=fake_which, runner=ver_runner)
    assert rep["ok"] is True
    assert rep["available_harnesses"] == ["pi", "codex", "claude"]
    assert rep["harnesses"]["gemini"]["available"] is False
    assert rep["harnesses"]["codex"]["version"] == "codex 1.0.0"

    monkeypatch.setattr(quota_router, "load_cooldowns", lambda: {})
    assert rds_harness.select_harness("auto", role="coder", write_enabled=True, available=rep["harnesses"])["harness"] == "codex"
    assert rds_harness.select_harness("auto", role="reviewer", write_enabled=False, available=rep["harnesses"])["harness"] == "claude"
    assert rds_harness.select_harness("auto", role="researcher", write_enabled=False, available=rep["harnesses"])["harness"] == "pi"

    # Cooldown on openai/codex shifts coding selection to claude
    monkeypatch.setattr(quota_router, "load_cooldowns", lambda: {"openai:gpt": {"until": 9e9}})
    sel_cd = rds_harness.select_harness("auto", role="coder", write_enabled=True, available=rep["harnesses"])
    assert sel_cd["harness"] == "claude" and "codex" in sel_cd["fallback_chain"]

    # Spawn automatic fallback on 429 rate-limit error
    recorded_rl: list[str] = []
    monkeypatch.setattr(quota_router, "record_rate_limit", lambda m, **kw: recorded_rl.append(str(m)) or {})
    calls: list[list[str]] = []

    def failover_runner(cmd, **kw):
        calls.append(list(cmd))
        if len(calls) == 1:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="HTTP 429 rate limit exceeded")
        return subprocess.CompletedProcess(cmd, 0, stdout=_claude_jsonl("cl_fb_1", {"gist": "Fallback ok"}), stderr="")

    res = rds_harness.spawn(
        "codex", "implement kernel", cwd=tmp_path, write_enabled=True,
        fallback_harnesses=["claude", "pi"], runner=failover_runner, which_fn=fake_which,
    )
    assert res["ok"] is True and res["harness"] == "claude" and res["session_id"] == "cl_fb_1"
    assert len(res["attempts"]) == 2 and recorded_rl

    # Cancel delegates cleanly to kill_process_tree in child-first order
    killed: list[int] = []
    cres = rds_harness.cancel(1001, 1002, runner=lambda pid: killed.append(pid))
    assert cres["ok"] is True and killed == [1002, 1001]


def test_legacy_sqlite_idempotent_migration_and_suspended_state(tmp_path: Path) -> None:
    db = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(db))
    conn.executescript("""
    CREATE TABLE swarms (
        swarm_id TEXT PRIMARY KEY, title TEXT NOT NULL, project_root TEXT NOT NULL, base_ref TEXT NOT NULL,
        workspace_root TEXT NOT NULL, default_model TEXT NOT NULL,
        default_workspace_mode TEXT NOT NULL CHECK (default_workspace_mode IN ('inherit', 'share', 'branch')),
        max_parallel INTEGER NOT NULL CHECK (max_parallel > 0), max_workers INTEGER NOT NULL CHECK (max_workers > 0),
        timeout_sec INTEGER NOT NULL CHECK (timeout_sec > 0), verify_cmd TEXT,
        status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'finalized')),
        revision INTEGER NOT NULL DEFAULT 0, request_id TEXT UNIQUE, created_at REAL NOT NULL, updated_at REAL NOT NULL
    );
    CREATE TABLE workers (
        swarm_id TEXT NOT NULL REFERENCES swarms(swarm_id) ON DELETE CASCADE,
        worker_name TEXT NOT NULL, wave INTEGER NOT NULL CHECK (wave >= 1),
        parent_workers TEXT NOT NULL DEFAULT '[]',
        state TEXT NOT NULL CHECK (state IN ('working', 'waiting', 'done', 'pruned', 'failed', 'killed')),
        workspace_mode TEXT NOT NULL CHECK (workspace_mode IN ('inherit', 'share', 'branch')),
        workdir TEXT NOT NULL, branch TEXT, pid INTEGER, child_pid INTEGER, model TEXT NOT NULL, brief TEXT NOT NULL,
        gist TEXT, artifact_paths TEXT NOT NULL DEFAULT '[]',
        verifier_status TEXT NOT NULL DEFAULT 'pending' CHECK (verifier_status IN ('pending', 'running', 'passed', 'failed', 'skipped')),
        verifier_returncode INTEGER, verifier_metric_json TEXT, elapsed_sec REAL NOT NULL DEFAULT 0,
        returncode INTEGER, error TEXT, request_id TEXT, launch_id TEXT, resume_count INTEGER NOT NULL DEFAULT 0,
        cancel_requested INTEGER NOT NULL DEFAULT 0, write_enabled INTEGER NOT NULL DEFAULT 0 CHECK (write_enabled IN (0, 1)),
        verify_cmd TEXT, timeout_sec INTEGER, tombstone_ids TEXT NOT NULL DEFAULT '[]',
        pending_mentions TEXT NOT NULL DEFAULT '[]', created_at REAL NOT NULL, started_at REAL, finished_at REAL,
        updated_at REAL NOT NULL, PRIMARY KEY (swarm_id, worker_name), UNIQUE (swarm_id, request_id)
    );
    INSERT INTO swarms VALUES ('sw_old', 'Legacy', '.', 'HEAD', '.', 'stepthesis/step-5', 'inherit', 2, 8, 60, NULL, 'active', 1, NULL, 1.0, 1.0);
    INSERT INTO workers VALUES ('sw_old', 'w0', 1, '[]', 'done', 'inherit', '.', NULL, NULL, NULL, 'stepthesis/step-5', 'Old', 'Old gist', '[]', 'passed', 0, '{}', 1.2, 0, NULL, NULL, 'ln_0', 0, 0, 0, NULL, 60, '[]', '[]', 1.0, 1.0, 2.0, 2.0);
    """)
    conn.commit()
    conn.close()

    # Connect twice to assert full idempotency + upgraded CHECK constraint allowing 'suspended'
    for _ in range(2):
        c = store.connect(db)
        w = store.get_worker(c, "sw_old", "w0")
        assert w is not None and w["harness"] == "pi" and w["depth"] == 1 and w["max_depth"] == 3 and w["tokens_used"] == 0
        c.execute("UPDATE workers SET state = 'suspended', harness_session_id = 'pi_legacy_1' WHERE swarm_id = 'sw_old' AND worker_name = 'w0'")
        w2 = store.get_worker(c, "sw_old", "w0")
        assert w2["state"] == "suspended" and w2["harness_session_id"] == "pi_legacy_1"
        c.close()


def test_coroutine_suspend_resume_with_native_session_id_and_delta_refs(tmp_path: Path) -> None:
    db = tmp_path / "swarm.db"
    proj = tmp_path / "proj"
    proj.mkdir()
    sw = rds_swarm.swarm_init(title="Coroutine", project_root=proj, harness="codex", workspace_mode="inherit", db_path=db)
    sid = sw["swarm_id"]

    calls: list[dict] = []

    def codex_runner(cmd, **kw):
        calls.append({"cmd": list(cmd), "input": kw.get("input") or ""})
        if len(calls) == 1:
            out = _codex_jsonl("th_live_777", {"gist": "Turn 1 done", "artifact_paths": ["src/kernel.py"], "context_refs": [{"kind": "file", "path": "src/kernel.py", "lines": "L1-L40"}]}, inp=100, out=50)
        else:
            out = _codex_jsonl("th_live_777", {"gist": "Turn 2 refined", "artifact_paths": ["src/kernel.py", "tests/test_k.py"]}, inp=60, out=30)
        return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")

    add_r = rds_swarm.swarm_add(
        sid, name="coder", brief="Write fast kernel", harness="codex", write=True, suspend=True,
        context_refs=[{"kind": "file", "path": "docs/spec.md", "lines": "L5-L30"}, "obelisk:kernel stride pitfall"],
        db_path=db, sync=True, runner=codex_runner,
    )
    assert add_r["ok"]
    w1 = add_r["workers"][0]
    assert w1["state"] == "suspended" and w1["harness"] == "codex" and w1["harness_session_id"] == "th_live_777"
    assert w1["tokens_used"] == 150 and w1["last_output_path"] and Path(w1["last_output_path"]).is_file()
    assert "docs/spec.md:L5-L30" in calls[0]["input"] and 'rds recall "kernel stride pitfall"' in calls[0]["input"]

    # Native resume wakes suspended coroutine in-place via `codex exec resume ... th_live_777 -`
    res_r = rds_swarm.swarm_resume(
        sid, worker="coder", message="Add backward parity test",
        context_refs=[{"kind": "file", "path": "tests/ref.py", "lines": "L10-L25"}],
        suspend=False, db_path=db, sync=True, runner=codex_runner,
    )
    assert res_r["ok"] and res_r["resumed"] == "coder"
    assert "exec" in calls[1]["cmd"] and calls[1]["cmd"][calls[1]["cmd"].index("exec") + 1] == "resume" and "th_live_777" in calls[1]["cmd"]
    assert "Add backward parity test" in calls[1]["input"] and "tests/ref.py:L10-L25" in calls[1]["input"]
    w2 = next(w for w in res_r["workers"] if w["worker_name"] == "coder")
    assert w2["state"] == "done" and w2["resume_count"] == 1 and w2["tokens_used"] == 240

    # Finalize succeeds cleanly even when another worker stays suspended (0 active PIDs)
    rds_swarm.swarm_add(sid, name="parked", brief="Wait parked", harness="codex", suspend=True, db_path=db, sync=True, runner=codex_runner)
    fin = rds_swarm.swarm_finalize(sid, db_path=db)
    assert fin["ok"] and fin["status"] == "finalized"


def test_recursive_rlm_call_depth_budget_and_a2a_no_board_spam(tmp_path: Path) -> None:
    db = tmp_path / "tree.db"
    proj = tmp_path / "proj"
    proj.mkdir()
    sw = rds_swarm.swarm_init(title="RLMTree", project_root=proj, harness="claude", workspace_mode="inherit", max_depth=3, token_budget=500, db_path=db)
    sid = sw["swarm_id"]

    calls: list[dict] = []

    def claude_runner(cmd, **kw):
        calls.append({"cmd": list(cmd), "input": kw.get("input") or ""})
        idx = len(calls)
        return subprocess.CompletedProcess(cmd, 0, stdout=_claude_jsonl(f"cl_s_{idx}", {"gist": f"Step {idx}", "artifact_paths": [f"out/s{idx}.json"]}, inp=80, out=20), stderr="")

    r1 = rds_swarm.swarm_add(sid, name="root", brief="Root plan", suspend=True, token_budget=400, max_depth=3, db_path=db, sync=True, runner=claude_runner)
    assert r1["ok"] and r1["workers"][0]["depth"] == 1 and r1["workers"][0]["tokens_used"] == 100

    # Budget guard: requesting > remaining (400 - 100 = 300) rejected at 0 tokens
    over_b = rds_swarm.swarm_call(sid, parent_worker="root", name="greedy", brief="Too costly", token_budget=350, db_path=db, sync=True, runner=claude_runner)
    assert not over_b["ok"] and over_b["error_code"] == "BUDGET_EXCEEDED" and len(calls) == 1

    # Depth 2 child inherits parent receipt + artifact losslessly
    c2 = rds_swarm.swarm_call(sid, parent_worker="root", name="child", brief="Inspect leaf", token_budget=250, db_path=db, sync=True, runner=claude_runner)
    assert c2["ok"] and c2["depth"] == 2 and c2["parent_call_id"] == "root"
    assert "root_turn1.json" in calls[-1]["input"] and "out/s1.json" in calls[-1]["input"]

    # Depth 3 grandchild succeeds; Depth 4 hard-blocked by MAX_DEPTH_EXCEEDED
    c3 = rds_swarm.swarm_call(sid, parent_worker="child", name="grand", brief="Deep verify", token_budget=120, db_path=db, sync=True, runner=claude_runner)
    assert c3["ok"] and c3["depth"] == 3
    c4 = rds_swarm.swarm_call(sid, parent_worker="grand", name="too-deep", brief="Blocked", db_path=db, sync=True, runner=claude_runner)
    assert not c4["ok"] and c4["error_code"] == "MAX_DEPTH_EXCEEDED"

    # Point-to-point A2A delivers raw context_refs without adding a broadcast board post
    board_before = len(rds_swarm.swarm_board(sid, db_path=db)["board"])
    a2a_r = rds_swarm.swarm_a2a(
        sid, from_worker="grand", to_worker="child", message="Check boundary case in ref",
        context_refs=[{"kind": "file", "path": "src/edge.py", "lines": "L42-L55"}],
        wake=True, db_path=db, sync=True, runner=claude_runner,
    )
    assert a2a_r["ok"] and a2a_r["woken"] is True
    assert "--resume" in calls[-1]["cmd"] and "src/edge.py:L42-L55" in calls[-1]["input"] and "[A2A from `grand`]" in calls[-1]["input"]
    # Only the worker's own completion gist post may appear; no coordinator broadcast post was added by A2A
    board_after = rds_swarm.swarm_board(sid, db_path=db)["board"]
    assert all("Check boundary case in ref" not in p["body"] for p in board_after)
    assert len(board_after) <= board_before + 1

    # Exhausted budget blocks subsequent resume at 0 tokens
    conn = store.connect(db)
    conn.execute("UPDATE workers SET tokens_used = token_budget WHERE swarm_id = ? AND worker_name = 'grand'", (sid,))
    conn.close()
    res_blk = rds_swarm.swarm_resume(sid, worker="grand", message="Try again", db_path=db, sync=True, runner=claude_runner)
    assert not res_blk["ok"] and res_blk["error_code"] == "BUDGET_EXCEEDED"


def test_verify_cmd_auto_rework_resume_and_tombstone_pruning(tmp_path: Path) -> None:
    db = tmp_path / "rework.db"
    proj = tmp_path / "proj"
    proj.mkdir()
    sw = rds_swarm.swarm_init(title="Rework", project_root=proj, harness="codex", workspace_mode="inherit", db_path=db)
    sid = sw["swarm_id"]

    # Case A: turn 1 fails verify_cmd, auto-rework resumes native session with exact stderr, turn 2 passes
    calls_a: list[dict] = []
    ver_calls_a = {"n": 0}

    def runner_a(cmd, **kw):
        calls_a.append({"cmd": list(cmd), "input": kw.get("input") or ""})
        return subprocess.CompletedProcess(cmd, 0, stdout=_codex_jsonl("th_rw_a", {"gist": f"Attempt {len(calls_a)}"}, inp=40, out=20), stderr="")

    def verifier_a(cmd, cwd, timeout_sec=120):
        ver_calls_a["n"] += 1
        if ver_calls_a["n"] == 1:
            return {"status": "failed", "returncode": 1, "metrics": {}, "stderr_tail": "AssertionError: shape mismatch (4, 8)", "stdout_tail": ""}
        return {"status": "passed", "returncode": 0, "metrics": {"tests": 12}, "stderr_tail": "", "stdout_tail": ""}

    ra = rds_swarm.swarm_add(
        sid, name="fix-ok", brief="Fix shape", verify_cmd="pytest -q", auto_rework=2, suspend=True,
        db_path=db, sync=True, runner=runner_a, verifier_fn=verifier_a,
    )
    assert ra["ok"] and len(calls_a) == 2
    assert "exec" in calls_a[1]["cmd"] and calls_a[1]["cmd"][calls_a[1]["cmd"].index("exec") + 1] == "resume" and "AssertionError: shape mismatch (4, 8)" in calls_a[1]["input"]
    wa = next(w for w in ra["workers"] if w["worker_name"] == "fix-ok")
    assert wa["state"] == "suspended" and wa["verifier_status"] == "passed" and wa["auto_rework_count"] == 1 and wa["resume_count"] == 1
    assert ra["tombstones"] == []

    # Case B: verify_cmd fails through auto_rework=1 -> auto-prunes and writes tombstone
    calls_b: list[dict] = []

    def runner_b(cmd, **kw):
        calls_b.append({"cmd": list(cmd), "input": kw.get("input") or ""})
        return subprocess.CompletedProcess(cmd, 0, stdout=_codex_jsonl("th_rw_b", {"gist": "Still broken"}, inp=30, out=10), stderr="")

    def verifier_always_fail(cmd, cwd, timeout_sec=120):
        return {"status": "failed", "returncode": 2, "metrics": {}, "stderr_tail": "RuntimeError: NaN loss", "stdout_tail": ""}

    rb = rds_swarm.swarm_add(
        sid, name="fix-dead", brief="Unfixable", verify_cmd="pytest -q", auto_rework=1,
        db_path=db, sync=True, runner=runner_b, verifier_fn=verifier_always_fail,
    )
    assert rb["ok"] and len(calls_b) == 2
    wb = next(w for w in rb["workers"] if w["worker_name"] == "fix-dead")
    assert wb["state"] == "pruned" and wb["auto_rework_count"] == 1
    assert any(t["reason"] == "VERIFY_REWORK_EXHAUSTED" and "NaN loss" in t["evidence"] for t in rb["tombstones"])

    # Case C: token_budget exhausted after turn 1 stops rework immediately with 0 extra calls + tombstone
    calls_c: list[dict] = []

    def runner_c(cmd, **kw):
        calls_c.append({"cmd": list(cmd), "input": kw.get("input") or ""})
        return subprocess.CompletedProcess(cmd, 0, stdout=_codex_jsonl("th_rw_c", {"gist": "Costly"}, inp=90, out=30), stderr="")

    rc = rds_swarm.swarm_add(
        sid, name="fix-budget", brief="Over budget", verify_cmd="pytest -q", auto_rework=3, token_budget=100,
        db_path=db, sync=True, runner=runner_c, verifier_fn=verifier_always_fail,
    )
    assert len(calls_c) == 1
    wc = next(w for w in rc["workers"] if w["worker_name"] == "fix-budget")
    assert wc["state"] == "pruned" and wc["auto_rework_count"] == 0
    assert any(t["reason"] == "TOKEN_BUDGET_EXHAUSTED" for t in rc["tombstones"])


def test_mcp_16_tools_cli_routes_and_swarm_it_command(tmp_path: Path, capsys) -> None:
    db = tmp_path / "mcp.db"
    proj = tmp_path / "proj"
    proj.mkdir()

    tools = rds_swarm_mcp.handle_jsonrpc_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
    names = {t["name"] for t in tools}
    assert {"swarm_call", "swarm_resume", "swarm_a2a", "swarm_harnesses"}.issubset(names)

    init_r = rds_swarm_mcp.dispatch_tool("swarm_init", {"title": "MCP", "project_root": str(proj), "harness": "pi", "max_depth": 4}, db_path=db)
    assert init_r["ok"] and init_r["default_harness"] == "pi"

    calls: list[dict] = []
    pi_r = lambda cmd, **kw: (calls.append({"cmd": list(cmd)}) or subprocess.CompletedProcess(cmd, 0, stdout=_pi_jsonl("pi_m1", {"gist": "MCP ok"}), stderr=""))
    add_r = rds_swarm_mcp.dispatch_tool(
        "swarm_add",
        {"swarm_id": init_r["swarm_id"], "name": "m1", "brief": "Run", "suspend": True, "context_refs": [{"kind": "file", "path": "README.md", "lines": "L1-L10"}]},
        db_path=db, sync=True, runner=pi_r,
    )
    assert add_r["ok"] and add_r["workers"][0]["state"] == "suspended"

    call_r = rds_swarm_mcp.dispatch_tool(
        "swarm_call",
        {"swarm_id": init_r["swarm_id"], "parent_worker": "m1", "name": "m2", "brief": "Child"},
        db_path=db, sync=True, runner=pi_r,
    )
    assert call_r["ok"] and call_r["depth"] == 2

    a2a_r = rds_swarm_mcp.dispatch_tool(
        "swarm_a2a",
        {"swarm_id": init_r["swarm_id"], "from_worker": "m2", "to_worker": "m1", "message": "Done", "context_refs": ["README.md"], "wake": False},
        db_path=db,
    )
    assert a2a_r["ok"] and a2a_r["woken"] is False

    # CLI routes for probe-harnesses and swarm harnesses
    assert rds_cli.main(["ops", "probe-harnesses", "--no-version", "--json"]) == 0
    out_ops = json.loads(capsys.readouterr().out)
    assert out_ops["ok"] is True and {"pi", "codex", "claude", "gemini", "agy"}.issubset(out_ops["harnesses"].keys())

    assert __import__('rds.compute.swarm_iface', fromlist=['main']).main(["harnesses", "--no-version", "--json"]) == 0
    out_sw = json.loads(capsys.readouterr().out)
    assert out_sw["ok"] is True and out_sw["command"] == "swarm.harnesses"

    # /swarm-it command passes single canonical validator and leading-command matching
    assert rds_commands.validate_commands(ROOT) == []
    hit = rds_commands.match_leading_command("/swarm-it audit all modules")
    assert hit is not None and hit[0]["name"] == "swarm-it" and hit[1] == "audit all modules"


def test_astra_r1_security_concurrency_and_state_machine_fixes(tmp_path: Path, monkeypatch) -> None:
    import concurrent.futures
    import io

    # M2: strict single-segment session_id validation
    for bad_sid in ("a/b", "a\\b", "CON", "NUL.txt", "..", ".", "--flag", "x/./y"):
        assert rds_harness.validate_session_id(bad_sid) is None, bad_sid
    assert rds_harness.validate_session_id("th_ok-01:abc") == "th_ok-01:abc"

    # M1: fallback harness accumulates token usage across failed + fallback attempts
    monkeypatch.setattr(quota_router, "record_rate_limit", lambda *a, **k: {})
    fb_calls = {"n": 0}

    def fb_usage_runner(cmd, **kw):
        fb_calls["n"] += 1
        if fb_calls["n"] == 1:
            return subprocess.CompletedProcess(cmd, 1, stdout=_codex_jsonl("th_1", {"gist": "partial"}, inp=70, out=10), stderr="HTTP 429 rate limit")
        return subprocess.CompletedProcess(cmd, 0, stdout=_claude_jsonl("cl_2", {"gist": "ok"}, inp=100, out=50), stderr="")

    sp = rds_harness.spawn(
        "codex", "work", cwd=tmp_path, fallback_harnesses=["claude"],
        runner=fb_usage_runner, which_fn=lambda n: f"/bin/{n}",
    )
    assert sp["ok"] and sp["tokens_used"] == 230 and sp["attempts"][0]["tokens_used"] == 80 and sp["attempts"][1]["tokens_used"] == 150

    # H1: concurrent atomic migration on a legacy DB never raises duplicate column errors
    leg_db = tmp_path / "conc_legacy.db"
    c0 = sqlite3.connect(str(leg_db))
    c0.executescript("""
    CREATE TABLE swarms (
        swarm_id TEXT PRIMARY KEY, title TEXT NOT NULL, project_root TEXT NOT NULL, base_ref TEXT NOT NULL,
        workspace_root TEXT NOT NULL, default_model TEXT NOT NULL,
        default_workspace_mode TEXT NOT NULL CHECK (default_workspace_mode IN ('inherit', 'share', 'branch')),
        max_parallel INTEGER NOT NULL CHECK (max_parallel > 0), max_workers INTEGER NOT NULL CHECK (max_workers > 0),
        timeout_sec INTEGER NOT NULL CHECK (timeout_sec > 0), verify_cmd TEXT,
        status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'finalized')),
        revision INTEGER NOT NULL DEFAULT 0, request_id TEXT UNIQUE, created_at REAL NOT NULL, updated_at REAL NOT NULL
    );
    CREATE TABLE workers (
        swarm_id TEXT NOT NULL REFERENCES swarms(swarm_id) ON DELETE CASCADE,
        worker_name TEXT NOT NULL, wave INTEGER NOT NULL CHECK (wave >= 1),
        parent_workers TEXT NOT NULL DEFAULT '[]',
        state TEXT NOT NULL CHECK (state IN ('working', 'waiting', 'done', 'pruned', 'failed', 'killed')),
        workspace_mode TEXT NOT NULL CHECK (workspace_mode IN ('inherit', 'share', 'branch')),
        workdir TEXT NOT NULL, branch TEXT, pid INTEGER, child_pid INTEGER, model TEXT NOT NULL, brief TEXT NOT NULL,
        gist TEXT, artifact_paths TEXT NOT NULL DEFAULT '[]',
        verifier_status TEXT NOT NULL DEFAULT 'pending' CHECK (verifier_status IN ('pending', 'running', 'passed', 'failed', 'skipped')),
        verifier_returncode INTEGER, verifier_metric_json TEXT, elapsed_sec REAL NOT NULL DEFAULT 0,
        returncode INTEGER, error TEXT, request_id TEXT, launch_id TEXT, resume_count INTEGER NOT NULL DEFAULT 0,
        cancel_requested INTEGER NOT NULL DEFAULT 0, write_enabled INTEGER NOT NULL DEFAULT 0 CHECK (write_enabled IN (0, 1)),
        verify_cmd TEXT, timeout_sec INTEGER, tombstone_ids TEXT NOT NULL DEFAULT '[]',
        pending_mentions TEXT NOT NULL DEFAULT '[]', created_at REAL NOT NULL, started_at REAL, finished_at REAL,
        updated_at REAL NOT NULL, PRIMARY KEY (swarm_id, worker_name), UNIQUE (swarm_id, request_id)
    );
    """)
    c0.commit()
    c0.close()
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        futs = [ex.submit(lambda: store.connect(leg_db).close()) for _ in range(4)]
        for f in futs:
            f.result()

    # H2 + H4 + H3 + H5 + H6 + M3 + M4 + M6 end-to-end checks
    db = tmp_path / "astra_swarm.db"
    proj = tmp_path / "proj"
    proj.mkdir()
    sw = rds_swarm.swarm_init(title="AstraChecks", project_root=proj, harness="codex", workspace_mode="inherit", max_depth=2, db_path=db)
    sid = sw["swarm_id"]

    ok_runner = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout=_codex_jsonl("th_ok", {"gist": "OK", "artifact_paths": ["a/p1.txt"]}, inp=40, out=10), stderr="")
    rds_swarm.swarm_add(sid, name="p1", brief="Wave 1", suspend=True, context_refs=[{"kind": "file", "path": "src/p1.py", "lines": "L1-L5"}], db_path=db, sync=True, runner=ok_runner)

    # H4: swarm_expand inherits parent context_refs + last_output_path raw receipt + artifacts
    exp = rds_swarm.swarm_expand(sid, from_workers=["p1"], name="p2", brief="Wave 2", suspend=True, db_path=db, sync=True, runner=ok_runner)
    assert exp["ok"]
    p2 = next(w for w in exp["workers"] if w["worker_name"] == "p2")
    p2_paths = {r.get("path", "") for r in p2["context_refs"]}
    assert "src/p1.py" in p2_paths and "a/p1.txt" in p2_paths and any("p1_turn1.json" in p for p in p2_paths)

    # H2: swarm_expand at depth=2 (== max_depth=2) blocks depth=3
    blk_d = rds_swarm.swarm_expand(sid, from_workers=["p2"], name="p3", brief="Too deep", db_path=db, sync=True, runner=ok_runner)
    assert not blk_d["ok"] and blk_d["error_code"] == "MAX_DEPTH_EXCEEDED"

    # M6: spoofed from_worker rejected in swarm_a2a
    spoof = rds_swarm.swarm_a2a(sid, from_worker="ghost_agent", to_worker="p2", message="Spoof", wake=False, db_path=db)
    assert not spoof["ok"] and spoof["error_code"] == "NOT_FOUND"

    # M3: request_id idempotency on swarm_a2a and swarm_resume
    a2a1 = rds_swarm.swarm_a2a(sid, from_worker="p1", to_worker="p2", message="Ping", wake=False, request_id="a2a-req-1", db_path=db)
    a2a2 = rds_swarm.swarm_a2a(sid, from_worker="p1", to_worker="p2", message="Ping", wake=False, request_id="a2a-req-1", db_path=db)
    assert a2a1["ok"] and a2a2.get("idempotent") is True and a2a2["a2a_id"] == a2a1["a2a_id"]

    # H3: failed worker releases A2A claim so message stays undelivered and is delivered on next successful resume
    fail_runner = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, stdout="", stderr="boom")
    rds_swarm.swarm_resume(sid, worker="p2", message="Crash turn", db_path=db, sync=True, runner=fail_runner)
    c_chk = store.connect(db)
    pending_after_crash = store.list_a2a_messages(c_chk, sid, to_worker="p2", pending_only=True, unclaimed_only=True)
    assert len(pending_after_crash) == 1 and pending_after_crash[0]["message"] == "Ping"
    # Force back to suspended with stale cancel_requested=1 to test H5!
    c_chk.execute("UPDATE workers SET state = 'suspended', cancel_requested = 1 WHERE swarm_id = ? AND worker_name = 'p2'", (sid,))
    c_chk.close()

    # H5 + M3: resume clears stale cancel_requested=1, delivers A2A, and caches request_id
    res_calls = {"n": 0}

    def ok_rec(cmd, **kw):
        res_calls["n"] += 1
        assert "Ping" in (kw.get("input") or "")
        return ok_runner(cmd, **kw)

    r_ok1 = rds_swarm.swarm_resume(sid, worker="p2", message="Recover", request_id="res-req-1", suspend=False, db_path=db, sync=True, runner=ok_rec)
    r_ok2 = rds_swarm.swarm_resume(sid, worker="p2", message="Recover", request_id="res-req-1", suspend=False, db_path=db, sync=True, runner=ok_rec)
    assert r_ok1["ok"] and r_ok2.get("idempotent") is True and res_calls["n"] == 1
    p2_after = next(w for w in r_ok1["workers"] if w["worker_name"] == "p2")
    assert p2_after["state"] == "done"

    # H6: single turn exceeding token_budget fails hard (never marked done/suspended) + records receipt overage
    big_runner = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout=_codex_jsonl("th_big", {"gist": "Too many tokens"}, inp=180, out=40), stderr="")
    ov = rds_swarm.swarm_add(sid, name="overb", brief="Spend", token_budget=100, suspend=True, db_path=db, sync=True, runner=big_runner)
    w_ov = next(w for w in ov["workers"] if w["worker_name"] == "overb")
    assert w_ov["state"] == "failed" and "BUDGET_EXCEEDED" in (w_ov["error"] or "")
    rcpt = json.loads(Path(w_ov["last_output_path"]).read_text(encoding="utf-8"))
    assert rcpt["budget_exceeded"] is True and rcpt["overage_tokens"] == 120

    # M4: overflow context_refs writes lossless index file instead of silently dropping refs
    many_refs = [{"kind": "file", "path": f"src/f{i}.py"} for i in range(45)]
    idx_path = tmp_path / "refs_index.json"
    merged = rt.merge_context_refs([], many_refs, max_items=40, overflow_index_path=idx_path)
    assert len(merged) == 40 and idx_path.is_file()
    assert json.loads(idx_path.read_text(encoding="utf-8"))["total"] == 45
    assert any(r.get("path") == str(idx_path) for r in merged)

    # M5: MCP _validate_args enforces minimum, maximum, enum, and oneOf
    for bad_call in (
        ("swarm_init", {"title": "X", "max_depth": 0}),
        ("swarm_init", {"title": "X", "harness": "bogus"}),
        ("swarm_add", {"swarm_id": sid, "name": "z1"}),
        ("swarm_add", {"swarm_id": sid, "name": "z1", "brief": "x", "auto_rework": 99}),
    ):
        resp = rds_swarm_mcp.handle_jsonrpc_message({"jsonrpc": "2.0", "id": 99, "method": "tools/call", "params": {"name": bad_call[0], "arguments": bad_call[1]}})
        assert resp["result"]["isError"] is True and resp["result"]["structuredContent"]["error_code"] == "INVALID_ARGUMENT", bad_call

    # L1: MCP _read_message rejects negative or oversized Content-Length
    with pytest.raises(ValueError):
        rds_swarm_mcp._read_message(io.BytesIO(b"Content-Length: -5\r\n\r\n"))
    with pytest.raises(ValueError):
        rds_swarm_mcp._read_message(io.BytesIO(f"Content-Length: {rds_swarm_mcp.MAX_MESSAGE_BYTES + 1}\r\n\r\n".encode("ascii")))

