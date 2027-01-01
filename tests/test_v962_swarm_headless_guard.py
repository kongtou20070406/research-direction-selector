"""v9.6.2 tests for headless Swarm Guard (streaming heartbeat, global token fuse, swarm health)."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from rds.compute import exec as rds_exec  # noqa: E402  # noqa: E402
from rds.compute import swarm_engine as rds_swarm  # noqa: E402  # noqa: E402
import rds_swarm_mcp  # noqa: E402
from rds.compute import swarm_runner as runner_mod  # noqa: E402  # noqa: E402
from rds.compute import swarm_store as store  # noqa: E402  # noqa: E402


def _make_codex_runner(tokens: int, text: str = "done ok", sid: str = "th_guard_1"):
    def _runner(cmd, **kw):
        del cmd, kw
        payload = json.dumps({"gist": text, "artifacts": [], "mentions": [], "metrics": {}})
        lines = [
            json.dumps({"type": "thread.started", "thread_id": sid}),
            json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": payload}}),
            json.dumps({"type": "turn.completed", "usage": {"input_tokens": tokens, "output_tokens": 0, "total_tokens": tokens}}),
        ]
        return subprocess.CompletedProcess(["codex"], 0, stdout="\n".join(lines) + "\n", stderr="")

    return _runner


def test_streaming_on_activity_heartbeat_and_throttling(tmp_path: Path) -> None:
    seen: list[str] = []
    code = (
        "import sys, time\n"
        "print('step-1 booting', flush=True)\n"
        "time.sleep(0.12)\n"
        "print('step-2 computing', flush=True)\n"
    )
    proc = rds_exec.run_subprocess_with_watchdog(
        [sys.executable, "-u", "-c", code],
        timeout=10,
        idle_timeout=10,
        use_stdin=False,
        cwd=str(tmp_path),
        on_activity=seen.append,
        activity_interval=0.05,
    )
    assert proc.returncode == 0
    assert any("step-1 booting" in s for s in seen)
    assert any("step-2 computing" in s for s in seen)

    throttled: list[str] = []
    proc2 = rds_exec.run_subprocess_with_watchdog(
        [sys.executable, "-u", "-c", code],
        timeout=10,
        idle_timeout=10,
        use_stdin=False,
        cwd=str(tmp_path),
        on_activity=throttled.append,
        activity_interval=30.0,
    )
    assert proc2.returncode == 0
    assert len(throttled) == 1

    def _boom(_line: str) -> None:
        raise RuntimeError("callback failure must not crash drain")

    proc3 = rds_exec.run_subprocess_with_watchdog(
        [sys.executable, "-u", "-c", "print('ok', flush=True)"],
        timeout=10,
        idle_timeout=10,
        use_stdin=False,
        cwd=str(tmp_path),
        on_activity=_boom,
        activity_interval=0.0,
    )
    assert proc3.returncode == 0
    assert "ok" in proc3.stdout


def test_legacy_db_idempotent_migration_adds_guard_columns(tmp_path: Path) -> None:
    import sqlite3

    dbp = tmp_path / "legacy_swarm.db"
    raw = sqlite3.connect(str(dbp))
    raw.executescript(
        """
        CREATE TABLE swarms (
            swarm_id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            project_root TEXT NOT NULL,
            base_ref TEXT NOT NULL,
            workspace_root TEXT NOT NULL,
            default_model TEXT NOT NULL,
            default_workspace_mode TEXT NOT NULL,
            max_parallel INTEGER NOT NULL,
            max_workers INTEGER NOT NULL,
            timeout_sec INTEGER NOT NULL,
            verify_cmd TEXT,
            status TEXT NOT NULL DEFAULT 'active',
            revision INTEGER NOT NULL DEFAULT 0,
            request_id TEXT UNIQUE,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        );
        CREATE TABLE workers (
            swarm_id TEXT NOT NULL,
            worker_name TEXT NOT NULL,
            wave INTEGER NOT NULL,
            parent_workers TEXT NOT NULL DEFAULT '[]',
            state TEXT NOT NULL CHECK (state IN ('working', 'waiting', 'done', 'pruned', 'failed', 'killed')),
            workspace_mode TEXT NOT NULL,
            workdir TEXT NOT NULL,
            branch TEXT,
            pid INTEGER,
            child_pid INTEGER,
            model TEXT NOT NULL,
            brief TEXT NOT NULL,
            gist TEXT,
            artifact_paths TEXT NOT NULL DEFAULT '[]',
            verifier_status TEXT NOT NULL DEFAULT 'pending',
            verifier_returncode INTEGER,
            verifier_metric_json TEXT,
            elapsed_sec REAL NOT NULL DEFAULT 0,
            returncode INTEGER,
            error TEXT,
            request_id TEXT,
            launch_id TEXT,
            resume_count INTEGER NOT NULL DEFAULT 0,
            cancel_requested INTEGER NOT NULL DEFAULT 0,
            write_enabled INTEGER NOT NULL DEFAULT 0,
            verify_cmd TEXT,
            timeout_sec INTEGER,
            tombstone_ids TEXT NOT NULL DEFAULT '[]',
            pending_mentions TEXT NOT NULL DEFAULT '[]',
            created_at REAL NOT NULL,
            started_at REAL,
            finished_at REAL,
            updated_at REAL NOT NULL,
            PRIMARY KEY (swarm_id, worker_name)
        );
        INSERT INTO swarms VALUES (
            'sw_old', 'legacy', '.', 'HEAD', '.', 'm', 'inherit', 2, 8, 300, NULL, 'active', 0, NULL, 1.0, 1.0
        );
        INSERT INTO workers (
            swarm_id, worker_name, wave, state, workspace_mode, workdir, model, brief, created_at, updated_at
        ) VALUES ('sw_old', 'w0', 1, 'done', 'inherit', '.', 'm', 'hi', 1.0, 1.0);
        """
    )
    raw.commit()
    raw.close()

    for _ in range(2):
        conn = store.connect(dbp)
        try:
            sw = store.get_swarm(conn, "sw_old")
            w = store.get_worker(conn, "sw_old", "w0")
            assert sw is not None and int(sw["global_token_budget"]) == 0
            assert w is not None and w["last_heartbeat_at"] is None and w["last_line"] is None
            proj = store.worker_projection(w)
            assert proj["last_heartbeat_at"] is None and proj["last_line"] is None
        finally:
            conn.close()


def test_swarm_health_stall_detection_and_reaping(tmp_path: Path) -> None:
    dbp = tmp_path / "swarm.db"
    init = rds_swarm.swarm_init(
        title="health-test",
        project_root=tmp_path,
        harness="codex",
        workspace_mode="inherit",
        db_path=dbp,
    )
    assert init["ok"] is True
    sid = init["swarm_id"]

    t0 = 1_700_000_000.0
    conn = store.connect(dbp)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "INSERT INTO workers (swarm_id, worker_name, wave, state, harness, workspace_mode, workdir, "
            "pid, model, brief, last_heartbeat_at, last_line, created_at, started_at, updated_at) "
            "VALUES (?, 'w_live', 1, 'working', 'codex', 'inherit', ?, 42424, 'm', 'work', ?, 'epoch 3/10', ?, ?, ?)",
            (sid, str(tmp_path), t0 - 10.0, t0 - 20.0, t0 - 20.0, t0 - 10.0),
        )
        conn.execute("COMMIT")
    finally:
        conn.close()

    h_ok = rds_swarm.swarm_health(
        sid, stall_sec=180, db_path=dbp, pid_alive_fn=lambda _: True, now_ts=t0,
    )
    assert h_ok["ok"] is True
    assert h_ok["stalled_workers"] == []
    assert h_ok["needs_user_alert"] is False
    assert h_ok["alert_summary"] == ""

    h_stall = rds_swarm.swarm_health(
        sid, stall_sec=180, db_path=dbp, pid_alive_fn=lambda _: True, now_ts=t0 + 200.0,
    )
    assert h_stall["ok"] is True
    assert len(h_stall["stalled_workers"]) == 1
    assert h_stall["stalled_workers"][0]["worker_name"] == "w_live"
    assert h_stall["stalled_workers"][0]["silent_sec"] >= 200.0
    assert h_stall["stalled_workers"][0]["last_line"] == "epoch 3/10"
    assert h_stall["needs_user_alert"] is True
    assert "stalled worker(s)" in h_stall["alert_summary"]

    h_reap = rds_swarm.swarm_health(
        sid, stall_sec=180, db_path=dbp, pid_alive_fn=lambda _: False, now_ts=t0 + 210.0,
    )
    assert h_reap["ok"] is True
    assert h_reap["reaped_count"] == 1
    assert h_reap["counts"]["failed"] == 1
    assert h_reap["needs_user_alert"] is True
    assert "reaped 1 dead supervisor" in h_reap["alert_summary"]


def test_global_token_budget_warning_and_circuit_breaker(tmp_path: Path) -> None:
    dbp = tmp_path / "swarm.db"
    init = rds_swarm.swarm_init(
        title="budget-fuse",
        project_root=tmp_path,
        harness="codex",
        workspace_mode="inherit",
        max_parallel=4,
        global_token_budget=1000,
        db_path=dbp,
    )
    assert init["ok"] is True
    sid = init["swarm_id"]

    # 85% usage -> warning alert, dispatch still allowed
    r1 = rds_swarm.swarm_add(
        sid, name="w1", brief="step 1", suspend=True, db_path=dbp, sync=True,
        runner=_make_codex_runner(850, "first done", sid="th_w1"),
    )
    assert r1["ok"] is True
    h_warn = rds_swarm.swarm_health(sid, db_path=dbp)
    assert h_warn["budget"]["tokens_used"] == 850
    assert h_warn["budget"]["warning"] is True
    assert h_warn["budget"]["exceeded"] is False
    assert h_warn["circuit_breaker_tripped"] is False
    assert h_warn["needs_user_alert"] is True
    assert "85%" in h_warn["alert_summary"]

    # Push total to 1050 >= 1000 -> breaker trips
    r2 = rds_swarm.swarm_add(
        sid, name="w2", brief="step 2", db_path=dbp, sync=True,
        runner=_make_codex_runner(200, "second done", sid="th_w2"),
    )
    assert r2["ok"] is True

    # All dispatch / wake paths must reject or defer once global budget is exhausted
    err_add = rds_swarm.swarm_add(sid, name="w3", brief="blocked", db_path=dbp, sync=True, runner=_make_codex_runner(10))
    assert err_add["ok"] is False and err_add["error_code"] == "SWARM_BUDGET_EXCEEDED"

    err_call = rds_swarm.swarm_call(sid, parent_worker="w1", name="w1-sub", brief="blocked", db_path=dbp, sync=True)
    assert err_call["ok"] is False and err_call["error_code"] == "SWARM_BUDGET_EXCEEDED"

    err_res = rds_swarm.swarm_resume(sid, worker="w1", message="blocked", db_path=dbp, sync=True)
    assert err_res["ok"] is False and err_res["error_code"] == "SWARM_BUDGET_EXCEEDED"

    res_a2a = rds_swarm.swarm_a2a(sid, to_worker="w1", message="ping", wake=True, db_path=dbp, sync=True)
    assert res_a2a["ok"] is True and res_a2a["woken"] is False and res_a2a["deferred"] is True

    res_post = rds_swarm.swarm_post(sid, body="@w1 wake up", db_path=dbp, sync=True)
    assert res_post["ok"] is True and res_post["woken"] == [] and "w1" in res_post["deferred_capacity"]

    # Simulate an active sibling worker still running when budget blows
    now = time.time()
    conn = store.connect(dbp)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "INSERT INTO workers (swarm_id, worker_name, wave, state, harness, workspace_mode, workdir, "
            "pid, child_pid, model, brief, last_heartbeat_at, created_at, started_at, updated_at) "
            "VALUES (?, 'w_active', 1, 'working', 'codex', 'inherit', ?, 77701, 77702, 'm', 'burn', ?, ?, ?, ?)",
            (sid, str(tmp_path), now, now, now, now),
        )
        conn.execute("COMMIT")
    finally:
        conn.close()

    # auto_trip_budget=False reports exceeded without killing w_active
    h_notrip = rds_swarm.swarm_health(
        sid, auto_trip_budget=False, db_path=dbp, pid_alive_fn=lambda _: True, now_ts=now + 5.0,
    )
    assert h_notrip["circuit_breaker_tripped"] is True
    assert h_notrip["tripped_workers"] == []
    assert h_notrip["counts"]["working"] == 1
    assert h_notrip["needs_user_alert"] is True

    # auto_trip_budget=True terminates w_active and marks it killed
    live_pids = {77701, 77702}

    def _fake_kill(pid: int) -> None:
        live_pids.discard(int(pid))

    h_trip = rds_swarm.swarm_health(
        sid,
        auto_trip_budget=True,
        db_path=dbp,
        pid_alive_fn=lambda p: int(p) in live_pids,
        kill_runner=_fake_kill,
        now_ts=now + 10.0,
    )
    assert h_trip["ok"] is True
    assert h_trip["circuit_breaker_tripped"] is True
    assert h_trip["tripped_workers"] == ["w_active"]
    assert h_trip["counts"]["killed"] == 1
    assert "killed w_active" in h_trip["alert_summary"]

    conn = store.connect(dbp)
    try:
        w_act = store.get_worker(conn, sid, "w_active")
        assert w_act is not None and w_act["state"] == "killed"
        assert str(w_act["error"] or "").startswith("SWARM_BUDGET_EXCEEDED")
    finally:
        conn.close()


def test_runner_preclaim_and_postturn_global_budget_fuse(tmp_path: Path) -> None:
    dbp = tmp_path / "swarm.db"
    init = rds_swarm.swarm_init(
        title="runner-fuse",
        project_root=tmp_path,
        harness="codex",
        workspace_mode="inherit",
        global_token_budget=500,
        db_path=dbp,
    )
    sid = init["swarm_id"]
    now = time.time()

    # Insert w_burn (waiting) + w_peer (working); w_burn finishes with 600 tokens -> flags w_peer cancel_requested=1
    conn = store.connect(dbp)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "INSERT INTO workers (swarm_id, worker_name, wave, state, harness, workspace_mode, workdir, "
            "model, brief, launch_id, created_at, updated_at) "
            "VALUES (?, 'w_burn', 1, 'waiting', 'codex', 'inherit', ?, 'm', 'burn', 'ln_burn', ?, ?)",
            (sid, str(tmp_path), now, now),
        )
        conn.execute(
            "INSERT INTO workers (swarm_id, worker_name, wave, state, harness, workspace_mode, workdir, "
            "pid, model, brief, launch_id, created_at, started_at, updated_at) "
            "VALUES (?, 'w_peer', 1, 'working', 'codex', 'inherit', ?, 88801, 'm', 'peer', 'ln_peer', ?, ?, ?)",
            (sid, str(tmp_path), now, now, now),
        )
        conn.execute(
            "INSERT INTO workers (swarm_id, worker_name, wave, state, harness, workspace_mode, workdir, "
            "model, brief, launch_id, created_at, updated_at) "
            "VALUES (?, 'w_late', 1, 'waiting', 'codex', 'inherit', ?, 'm', 'late', 'ln_late', ?, ?)",
            (sid, str(tmp_path), now, now),
        )
        conn.execute("COMMIT")
    finally:
        conn.close()

    rc = runner_mod.run_worker_once(dbp, sid, "w_burn", "ln_burn", runner=_make_codex_runner(600, "burned"))
    assert rc == 0

    called = []

    def _never_run(*a, **kw):
        called.append((a, kw))
        return _make_codex_runner(10)(*a, **kw)

    rc_late = runner_mod.run_worker_once(dbp, sid, "w_late", "ln_late", runner=_never_run)
    assert rc_late == 1
    assert called == []

    conn = store.connect(dbp)
    try:
        w_burn = store.get_worker(conn, sid, "w_burn")
        w_peer = store.get_worker(conn, sid, "w_peer")
        w_late = store.get_worker(conn, sid, "w_late")
        assert w_burn is not None and w_burn["last_heartbeat_at"] is not None
        assert w_peer is not None and int(w_peer["cancel_requested"]) == 1
        assert w_late is not None and w_late["state"] == "failed"
        assert "SWARM_BUDGET_EXCEEDED" in str(w_late["error"] or "")
    finally:
        conn.close()


def test_cli_mcp_swarm_health_roundtrip_and_charter_caps(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    dbp = tmp_path / "swarm.db"
    rc_init = __import__('rds.compute.swarm_iface', fromlist=['main']).main([
        "init", "--title", "cli-guard", "--project-root", str(tmp_path), "--db", str(dbp),
        "--harness", "codex", "--workspace-mode", "inherit", "--global-token-budget", "2000", "--json",
    ])
    assert rc_init == 0
    init_out = json.loads(capsys.readouterr().out)
    sid = init_out["swarm_id"]
    assert init_out["budget"]["global_token_budget"] == 2000

    rc_hl = __import__('rds.compute.swarm_iface', fromlist=['main']).main(["health", sid, "--stall-sec", "90", "--no-trip", "--db", str(dbp), "--json"])
    assert rc_hl == 0
    hl_out = json.loads(capsys.readouterr().out)
    assert hl_out["ok"] is True and hl_out["command"] == "swarm.health"
    assert hl_out["needs_user_alert"] is False

    tools = rds_swarm_mcp.handle_jsonrpc_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
    tool_map = {t["name"]: t for t in tools}
    assert "swarm_health" in tool_map
    assert "global_token_budget" in tool_map["swarm_init"]["inputSchema"]["properties"]

    mcp_res = rds_swarm_mcp.dispatch_tool(
        "swarm_health", {"swarm_id": sid, "stall_sec": 60, "auto_trip_budget": False}, db_path=dbp,
    )
    assert mcp_res["ok"] is True and mcp_res["command"] == "swarm.health"

    for rel in (
        "rds/compute/exec.py",
        "rds/compute/harness.py",
        "rds/compute/swarm_store.py",
        "rds/compute/swarm_runner.py",
        "rds/compute/swarm_engine.py",
        "rds/compute/swarm_engine.py",
        "scripts/rds_swarm_mcp.py",
    ):
        lines = (ROOT / rel).read_text(encoding="utf-8").splitlines()
        assert len(lines) <= 1000, f"{rel} exceeded 1000-line Charter cap ({len(lines)}L)"
    assert len((ROOT / "commands" / "swarm-it.md").read_bytes()) <= 1700


def test_runner_streaming_heartbeat_persists_last_line_to_sqlite(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    dbp = tmp_path / "swarm.db"
    init = rds_swarm.swarm_init(
        title="stream-hb",
        project_root=tmp_path,
        harness="codex",
        workspace_mode="inherit",
        db_path=dbp,
    )
    sid = init["swarm_id"]
    now = time.time()
    conn = store.connect(dbp)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "INSERT INTO workers (swarm_id, worker_name, wave, state, harness, workspace_mode, workdir, "
            "model, brief, launch_id, created_at, updated_at) "
            "VALUES (?, 'w_stream', 1, 'waiting', 'codex', 'inherit', ?, 'm', 'stream', 'ln_s1', ?, ?)",
            (sid, str(tmp_path), now, now),
        )
        conn.execute("COMMIT")
    finally:
        conn.close()

    emit_code = (
        "import json, sys\n"
        "print(json.dumps({'type': 'thread.started', 'thread_id': 'th_s1'}), flush=True)\n"
        "payload = json.dumps({'gist': 'stream ok', 'artifacts': [], 'mentions': [], 'metrics': {}})\n"
        "print(json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': payload}}), flush=True)\n"
        "print(json.dumps({'type': 'turn.completed', 'usage': {'input_tokens': 42, 'output_tokens': 8, 'total_tokens': 50}}), flush=True)\n"
    )
    monkeypatch.setattr(
        runner_mod.rds_harness,
        "build_spawn_cmd",
        lambda *a, **kw: ([sys.executable, "-u", "-c", emit_code], False, None),
    )
    rc = runner_mod.run_worker_once(dbp, sid, "w_stream", "ln_s1")
    assert rc == 0

    conn = store.connect(dbp)
    try:
        w = store.get_worker(conn, sid, "w_stream")
        assert w is not None
        assert w["state"] == "done"
        assert w["last_heartbeat_at"] is not None
        assert w["last_line"] is not None
        assert any(tok in str(w["last_line"]) for tok in ("thread.started", "item.completed", "turn.completed"))
        assert int(w["tokens_used"]) == 50
    finally:
        conn.close()
