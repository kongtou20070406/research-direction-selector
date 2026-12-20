"""Offline regression suite for v8.28.6 user-triggered pi-based RDS Swarm workflow."""

from __future__ import annotations

import io
import json
import os
import re
import sqlite3
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
OPS = ROOT / "extras" / "ops"
for _p in (SCRIPTS, OPS):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import pi_flow  # noqa: E402
import rds_peer_mcp  # noqa: E402
import rds_profile  # noqa: E402
import rds_swarm  # noqa: E402
import rds_swarm_mcp  # noqa: E402
import rds_swarm_runner  # noqa: E402
import rds_swarm_runtime as rt  # noqa: E402
import rds_swarm_store as store  # noqa: E402
import rds_swarm_workspace as ws  # noqa: E402


def _jsonl_reply(payload: dict) -> str:
    msg = {"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": json.dumps(payload)}], "usage": {"input": 10, "output": 20}}}
    return json.dumps(msg) + "\n"


def _fake_pi_runner(records: list[dict], payload: dict | None = None, *, rc: int = 0, stderr: str = ""):
    def _run(cmd, **kwargs):
        records.append({"cmd": list(cmd), "kwargs": dict(kwargs)})
        body = _jsonl_reply(payload or {"gist": "Verified finding.", "artifact_paths": ["out/a.txt"], "mentions": [], "metrics": {"score": 0.91}})
        return subprocess.CompletedProcess(cmd, rc, stdout=body, stderr=stderr)

    return _run


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    kw = {"cwd": str(repo), "capture_output": True, "text": True, "check": True}
    subprocess.run(["git", "init"], **kw)
    subprocess.run(["git", "config", "user.email", "test@example.com"], **kw)
    subprocess.run(["git", "config", "user.name", "Test User"], **kw)
    (repo / "app.txt").write_text("base\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.txt"], **kw)
    subprocess.run(["git", "commit", "-m", "init"], **kw)


def test_schema_wal_and_idempotency(tmp_path: Path) -> None:
    db = tmp_path / "swarm.db"
    proj = tmp_path / "proj"
    proj.mkdir()
    r1 = rds_swarm.swarm_init(title="Test Swarm", project_root=proj, request_id="init-1", db_path=db)
    r2 = rds_swarm.swarm_init(title="Test Swarm", project_root=proj, request_id="init-1", db_path=db)
    assert r1["ok"] and r1["swarm_id"] == r2["swarm_id"]

    conn = sqlite3.connect(str(db))
    assert conn.execute("PRAGMA journal_mode;").fetchone()[0].lower() == "wal"
    conn.close()

    calls: list[dict] = []
    a1 = rds_swarm.swarm_add(r1["swarm_id"], name="alpha", brief="Probe A", request_id="add-1", db_path=db, sync=True, runner=_fake_pi_runner(calls))
    rev_after_first = a1["revision"]
    a2 = rds_swarm.swarm_add(r1["swarm_id"], name="alpha", brief="Probe A", request_id="add-1", db_path=db, sync=True, runner=_fake_pi_runner(calls))
    assert a2["ok"] and a2.get("idempotent") is True
    assert a2["revision"] == rev_after_first
    assert len(a2["workers"]) == 1 and len(calls) == 1


def test_mocked_pi_runner_model_fallback_and_compact_status(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(rds_profile, "load_profile", lambda: {"models": {}})
    monkeypatch.delenv("RDS_MODEL_SWARM_WORKER", raising=False)
    monkeypatch.delenv("RDS_MODEL_PI_WORKER", raising=False)
    assert rt.resolve_swarm_model() == "stepthesis/step-5"

    db = tmp_path / "swarm.db"
    proj = tmp_path / "proj"
    proj.mkdir()
    sw = rds_swarm.swarm_init(title="Compact", project_root=proj, workspace_mode="inherit", db_path=db)
    assert sw["default_model"] == "stepthesis/step-5"

    long_gist = "\n".join(f"line-{i}" for i in range(25))
    calls: list[dict] = []
    res = rds_swarm.swarm_add(
        sw["swarm_id"],
        name="w1",
        brief="Audit parser",
        db_path=db,
        sync=True,
        runner=_fake_pi_runner(calls, {"gist": long_gist, "artifact_paths": ["notes/r1.md"], "mentions": [], "metrics": {"acc": 0.88}}),
    )
    assert res["ok"]
    w = res["workers"][0]
    assert w["state"] == "done"
    assert w["artifact_paths"] == ["notes/r1.md"]
    assert "[truncated]" in w["gist"] and len(w["gist"].splitlines()) <= 13
    assert "message_end" not in json.dumps(res)


def test_wave1_prune_tombstone_wave2_expand(tmp_path: Path) -> None:
    db = tmp_path / "swarm.db"
    proj = tmp_path / "proj"
    proj.mkdir()
    sw = rds_swarm.swarm_init(title="Hunt", project_root=proj, workspace_mode="inherit", db_path=db)
    sid = sw["swarm_id"]
    calls: list[dict] = []
    rds_swarm.swarm_add(sid, name="hunt", n=2, tasks=["Try route A", "Try route B"], db_path=db, sync=True, runner=_fake_pi_runner(calls, {"gist": "Route summary", "artifact_paths": ["art/x.json"], "mentions": [], "metrics": {}}))
    pr = rds_swarm.swarm_prune(sid, worker="hunt-2", reason="Overfits OOD", evidence="ood_r2=0.12", db_path=db)
    assert pr["ok"] and len(pr["tombstones"]) == 1
    assert pr["tombstones"][0]["do_not_retry"] is True

    w2_calls: list[dict] = []
    exp = rds_swarm.swarm_expand(sid, from_workers=["hunt"], name="wave2", brief="Refine winner", db_path=db, sync=True, runner=_fake_pi_runner(w2_calls))
    assert exp["ok"] and exp["wave"] == 2
    prompt_arg = w2_calls[0]["kwargs"].get("input") or w2_calls[0]["cmd"][-1]
    assert "Overfits OOD" in prompt_arg and "ood_r2=0.12" in prompt_arg and "DO NOT RETRY" in prompt_arg
    assert "Route summary" in prompt_arg and "art/x.json" in prompt_arg


def test_multi_winner_expand_creates_ordered_parents_and_patches(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    db = tmp_path / "swarm.db"
    sw = rds_swarm.swarm_init(title="Multi", project_root=repo, workspace_mode="branch", db_path=db)
    sid = sw["swarm_id"]
    calls: list[dict] = []
    add_res = rds_swarm.swarm_add(sid, name="p", n=2, tasks=["Branch 1", "Branch 2"], write=True, db_path=db, sync=True, runner=_fake_pi_runner(calls))
    for w in add_res["workers"]:
        wd = Path(w["workdir"])
        (wd / f"{w['worker_name']}.txt").write_text(f"diff from {w['worker_name']}\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(wd), "add", "."], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(wd), "commit", "-m", w["worker_name"]], check=True, capture_output=True)

    exp = rds_swarm.swarm_expand(sid, from_workers=["p", "p-2"], name="merge-probe", brief="Combine insights", write=True, db_path=db, sync=True, runner=_fake_pi_runner(calls))
    assert exp["ok"] and exp["wave"] == 2
    w2 = next(w for w in exp["workers"] if w["worker_name"] == "merge-probe")
    assert w2["parent_workers"] == ["p", "p-2"]
    patch_dir = Path(w2["workdir"]) / ".rds-swarm" / "parents"
    assert (patch_dir / "p.patch").is_file() and (patch_dir / "p-2.patch").is_file()


def test_straggler_kill_and_dead_pid_reap(tmp_path: Path) -> None:
    db = tmp_path / "swarm.db"
    proj = tmp_path / "proj"
    proj.mkdir()
    sw = rds_swarm.swarm_init(title="KillTest", project_root=proj, workspace_mode="inherit", db_path=db)
    sid = sw["swarm_id"]
    rds_swarm.swarm_add(sid, name="slow", brief="Run long", db_path=db, spawn_fn=lambda **kw: 9001)
    conn = store.connect(db)
    conn.execute("UPDATE workers SET state='working', pid=9001, child_pid=9002 WHERE swarm_id=? AND worker_name='slow'", (sid,))
    conn.close()

    killed_order: list[int] = []
    kr = rds_swarm.swarm_kill(sid, worker="slow", reason="too slow", db_path=db, kill_runner=lambda pid: killed_order.append(pid))
    assert kr["ok"] and killed_order == [9002, 9001]
    assert kr["workers"][0]["state"] == "killed"

    # Dead supervisor reap -> failed/SUPERVISOR_EXITED
    rds_swarm.swarm_add(sid, name="orphan", brief="Orphan task", db_path=db, spawn_fn=lambda **kw: 8888)
    st = rds_swarm.swarm_status(sid, db_path=db, pid_alive_fn=lambda pid: False)
    orph = next(w for w in st["workers"] if w["worker_name"] == "orphan")
    assert orph["state"] == "failed" and orph["error"] == "SUPERVISOR_EXITED"

    # Spawn failure never leaves waiting row with pid=NULL
    def fail_spawn(**kw):
        raise OSError("spawn blocked")

    sf = rds_swarm.swarm_add(sid, name="broken", brief="Spawn fails", db_path=db, spawn_fn=fail_spawn)
    brk = next(w for w in sf["workers"] if w["worker_name"] == "broken")
    assert brk["state"] == "failed" and "SPAWN_FAILED" in (brk["error"] or "")

    # Failed kill keeps PIDs intact and returns KILL_FAILED
    rds_swarm.swarm_add(sid, name="stubborn", brief="Alive", db_path=db, spawn_fn=lambda **kw: 7777)
    kf = rds_swarm.swarm_kill(sid, worker="stubborn", db_path=db, kill_runner=lambda p: None, pid_alive_fn=lambda p: True)
    assert not kf["ok"] and kf["error_code"] == "KILL_FAILED"
    # Finalize blocked while active worker exists
    fin_blk = rds_swarm.swarm_finalize(sid, cleanup=True, db_path=db, pid_alive_fn=lambda p: True)
    assert not fin_blk["ok"] and fin_blk["error_code"] == "CONFLICT"


def test_windows_worktree_isolation_and_cleanup(tmp_path: Path, monkeypatch) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    db = tmp_path / "swarm.db"
    git_calls: list[tuple[list[str], dict]] = []
    real_run = subprocess.run

    def spy_run(cmd, **kwargs):
        if isinstance(cmd, list) and cmd and cmd[0] == "git":
            git_calls.append((list(cmd), dict(kwargs)))
        return real_run(cmd, **kwargs)

    monkeypatch.setattr(ws.subprocess, "run", spy_run)
    sw = rds_swarm.swarm_init(title="WT", project_root=repo, workspace_mode="branch", db_path=db)
    sid = sw["swarm_id"]
    calls: list[dict] = []
    add_res = rds_swarm.swarm_add(sid, name="b1", brief="Edit in branch", write=True, db_path=db, sync=True, runner=_fake_pi_runner(calls))
    wd = Path(add_res["workers"][0]["workdir"])
    assert wd.is_dir() and wd != repo
    (wd / "untracked.txt").write_text("keep me in zip\n", encoding="utf-8")
    (wd / "中文 报告.txt").write_text("utf8 filename\n", encoding="utf-8")

    # Verify argv list, shell=False, and CREATE_NO_WINDOW on Windows
    assert git_calls and all(kw.get("shell") is False for _, kw in git_calls)
    if os.name == "nt":
        assert all(kw.get("creationflags") == ws._WIN_NO_WINDOW for _, kw in git_calls)

    # Prune without cleanup preserves worktree
    rds_swarm.swarm_prune(sid, worker="b1", reason="bad", evidence="err=1", cleanup=False, db_path=db)
    assert wd.is_dir()

    # Prune with cleanup archives untracked file & removes worktree while preserving Git branch
    pr2 = rds_swarm.swarm_prune(sid, worker="b1", reason="bad", evidence="err=1", cleanup=True, db_path=db)
    assert pr2["archive"] and Path(pr2["archive"]).is_file()
    assert not wd.exists()
    with zipfile.ZipFile(pr2["archive"]) as zf:
        names = set(zf.namelist())
        assert "untracked/untracked.txt" in names and "untracked/中文 报告.txt" in names
    branches = real_run(["git", "-C", str(repo), "branch", "--list", add_res["workers"][0]["branch"]], capture_output=True, text=True).stdout
    assert add_res["workers"][0]["branch"] in branches


def test_share_cleanup_guard(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    db = tmp_path / "swarm.db"
    sw = rds_swarm.swarm_init(title="Share", project_root=repo, workspace_mode="share", db_path=db)
    sid = sw["swarm_id"]
    calls: list[dict] = []
    add_res = rds_swarm.swarm_add(sid, name="s1", brief="Work", db_path=db, sync=True, runner=_fake_pi_runner(calls))
    shared_dir = Path(add_res["workers"][0]["workdir"])
    assert shared_dir.is_dir()

    # Single-worker prune --cleanup MUST NOT delete shared worktree
    pr = rds_swarm.swarm_prune(sid, worker="s1", reason="drop", evidence="e", cleanup=True, db_path=db)
    assert pr["archive"] is None and shared_dir.is_dir()

    # Finalize --cleanup archives and removes shared worktree
    fin = rds_swarm.swarm_finalize(sid, cleanup=True, db_path=db)
    assert fin["ok"] and fin["status"] == "finalized" and len(fin["archives"]) == 1
    assert not shared_dir.exists()
    # Post rejected after finalization
    post_after = rds_swarm.swarm_post(sid, body="@s1 wake", db_path=db)
    assert not post_after["ok"] and post_after["error_code"] == "CONFLICT"


def test_board_mention_wakeup_and_cursor_pagination(tmp_path: Path) -> None:
    db = tmp_path / "swarm.db"
    proj = tmp_path / "proj"
    proj.mkdir()
    sw = rds_swarm.swarm_init(title="Board", project_root=proj, workspace_mode="inherit", db_path=db)
    sid = sw["swarm_id"]
    calls: list[dict] = []
    rds_swarm.swarm_add(sid, name="beta", brief="Init", db_path=db, sync=True, runner=_fake_pi_runner(calls))
    rds_swarm.swarm_add(sid, name="gamma", brief="Dead", db_path=db, sync=True, runner=_fake_pi_runner(calls))
    rds_swarm.swarm_prune(sid, worker="gamma", reason="dead", evidence="e", db_path=db)
    rds_swarm.swarm_add(sid, name="busy", brief="Working", db_path=db, spawn_fn=lambda **kw: 7777)
    conn = store.connect(db)
    conn.execute("UPDATE workers SET state='working', pid=7777 WHERE swarm_id=? AND worker_name='busy'", (sid,))
    conn.close()

    woken_calls: list[dict] = []
    post = rds_swarm.swarm_post(sid, author="coordinator", body="Please @beta recheck, @busy note this, @gamma ignored", db_path=db, sync=True, runner=_fake_pi_runner(woken_calls), pid_alive_fn=lambda p: True)
    assert post["woken"] == ["beta"]
    assert post["queued_for_working"] == ["busy"]
    assert len(woken_calls) == 1

    st = rds_swarm.swarm_status(sid, db_path=db, pid_alive_fn=lambda p: True)
    beta = next(w for w in st["workers"] if w["worker_name"] == "beta")
    gamma = next(w for w in st["workers"] if w["worker_name"] == "gamma")
    assert beta["resume_count"] == 1 and beta["state"] == "done"
    assert gamma["state"] == "pruned" and gamma["resume_count"] == 0

    page1 = rds_swarm.swarm_board(sid, after=0, limit=2, db_path=db)
    page2 = rds_swarm.swarm_board(sid, after=page1["next_cursor"], limit=2, db_path=db)
    assert len(page1["board"]) == 2
    assert all(p["id"] > page1["next_cursor"] for p in page2["board"])


def test_verifier_metrics_and_expand_gate(tmp_path: Path) -> None:
    db = tmp_path / "swarm.db"
    proj = tmp_path / "proj"
    proj.mkdir()
    sw = rds_swarm.swarm_init(title="Ver", project_root=proj, workspace_mode="inherit", db_path=db)
    sid = sw["swarm_id"]
    calls: list[dict] = []
    ver_pass = tmp_path / "ver_pass.py"
    ver_pass.write_text('import json; print(json.dumps({"metrics": {"acc": 0.93}}))\n', encoding="utf-8")
    ver_fail = tmp_path / "ver_fail.py"
    ver_fail.write_text("import sys; sys.exit(1)\n", encoding="utf-8")
    pass_cmd = f'"{sys.executable}" "{ver_pass}"'
    fail_cmd = f'"{sys.executable}" "{ver_fail}"'

    rds_swarm.swarm_add(sid, name="good", brief="Good", verify_cmd=pass_cmd, db_path=db, sync=True, runner=_fake_pi_runner(calls))
    rds_swarm.swarm_add(sid, name="bad", brief="Bad", verify_cmd=fail_cmd, db_path=db, sync=True, runner=_fake_pi_runner(calls))
    st = rds_swarm.swarm_status(sid, db_path=db)
    w_good = next(w for w in st["workers"] if w["worker_name"] == "good")
    w_bad = next(w for w in st["workers"] if w["worker_name"] == "bad")
    assert w_good["verifier_status"] == "passed" and w_good["verifier_metrics"]["acc"] == 0.93
    assert w_bad["verifier_status"] == "failed" and w_bad["state"] == "done"

    blocked = rds_swarm.swarm_expand(sid, from_workers=["bad"], name="x1", brief="Try", db_path=db, sync=True, runner=_fake_pi_runner(calls))
    assert not blocked["ok"] and blocked["error_code"] == "VERIFIER_FAILED"
    allowed = rds_swarm.swarm_expand(sid, from_workers=["bad"], name="x1", brief="Try", allow_unverified=True, db_path=db, sync=True, runner=_fake_pi_runner(calls))
    assert allowed["ok"]


def test_caps_and_timeout(tmp_path: Path) -> None:
    db = tmp_path / "swarm.db"
    proj = tmp_path / "proj"
    proj.mkdir()
    sw = rds_swarm.swarm_init(title="Caps", project_root=proj, workspace_mode="inherit", max_parallel=1, max_workers=2, timeout_sec=1, db_path=db)
    sid = sw["swarm_id"]
    rds_swarm.swarm_add(sid, name="w1", brief="A", db_path=db, spawn_fn=lambda **kw: 1111)
    cap_par = rds_swarm.swarm_add(sid, name="w2", brief="B", db_path=db, spawn_fn=lambda **kw: 2222, pid_alive_fn=lambda p: True)
    assert not cap_par["ok"] and cap_par["error_code"] == "CAPACITY" and cap_par["retry_after_sec"] > 0

    def timeout_runner(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, timeout=1)

    rds_swarm.swarm_kill(sid, worker="w1", db_path=db, kill_runner=lambda p: None)
    t_res = rds_swarm.swarm_add(sid, name="w2", brief="Timeout", db_path=db, sync=True, runner=timeout_runner)
    w2 = next(w for w in t_res["workers"] if w["worker_name"] == "w2")
    assert w2["state"] == "failed" and "TimeoutExpired" in (w2["error"] or "")
    cap_max = rds_swarm.swarm_add(sid, name="w3", brief="Over max_workers", db_path=db, sync=True, runner=timeout_runner)
    assert not cap_max["ok"] and cap_max["error_code"] == "CAPACITY"


def test_mcp_jsonrpc_roundtrip_and_peer_delegation(tmp_path: Path) -> None:
    db = tmp_path / "mcp_swarm.db"
    proj = tmp_path / "proj"
    proj.mkdir()
    assert rds_swarm_mcp.handle_jsonrpc_message({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    init_r = rds_swarm_mcp.handle_jsonrpc_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init_r["result"]["serverInfo"]["name"] == "rds-swarm"
    tools_r = rds_swarm_mcp.handle_jsonrpc_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert len(tools_r["result"]["tools"]) == 16
    assert all(t["inputSchema"].get("additionalProperties") is False for t in tools_r["result"]["tools"])

    # Content-Length framing and newline framing helpers
    buf_cl = io.BytesIO()
    rds_swarm_mcp._write_message(buf_cl, {"jsonrpc": "2.0", "id": 3, "method": "ping"}, framed=True)
    buf_cl.seek(0)
    msg_cl, is_cl = rds_swarm_mcp._read_message(buf_cl)
    assert is_cl is True and msg_cl["method"] == "ping"

    buf_nl = io.BytesIO()
    rds_swarm_mcp._write_message(buf_nl, {"jsonrpc": "2.0", "id": 4, "method": "ping"}, framed=False)
    buf_nl.seek(0)
    msg_nl, is_nl = rds_swarm_mcp._read_message(buf_nl)
    assert is_nl is False and msg_nl["id"] == 4

    # Unknown tool & invalid argument
    unk = rds_swarm_mcp.handle_jsonrpc_message({"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "swarm_nope", "arguments": {}}})
    assert unk["result"]["isError"] is True and unk["result"]["structuredContent"]["error_code"] == "UNKNOWN_TOOL"
    bad = rds_swarm_mcp.handle_jsonrpc_message({"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "swarm_init", "arguments": {"title": "X", "extra": 1}}})
    assert bad["result"]["isError"] is True and bad["result"]["structuredContent"]["error_code"] == "INVALID_ARGUMENT"

    # Peer MCP delegates swarm_* to exact same backend
    s_resp = rds_swarm_mcp.dispatch_tool("swarm_init", {"title": "Shared", "project_root": str(proj)}, db_path=db)
    p_resp = rds_peer_mcp.dispatch_tool("swarm_status", {"swarm_id": s_resp["swarm_id"]}, db_path=db)
    assert p_resp["ok"] and p_resp["swarm_id"] == s_resp["swarm_id"] and p_resp["title"] == "Shared"


def test_install_pi_copies_both_extensions(tmp_path: Path) -> None:
    res = rds_swarm.install_pi(tmp_path)
    assert res["ok"]
    assert (tmp_path / "extensions" / "subagent" / "index.ts").is_file()
    assert (tmp_path / "extensions" / "swarm" / "index.ts").is_file()
    ts_src = (tmp_path / "extensions" / "swarm" / "index.ts").read_text(encoding="utf-8")
    assert 'from "typebox"' in ts_src and "@sinclair/typebox" not in ts_src


def test_large_prompt_stdin_path(tmp_path: Path) -> None:
    calls: list[dict] = []
    pi_flow.run_pi_worker("small prompt", cwd=tmp_path, runner=_fake_pi_runner(calls))
    assert calls[-1]["kwargs"].get("stdin") == subprocess.DEVNULL and "input" not in calls[-1]["kwargs"]

    big = "x" * 9000
    pi_flow.run_pi_worker(big, cwd=tmp_path, runner=_fake_pi_runner(calls))
    assert calls[-1]["kwargs"].get("input") == big and "stdin" not in calls[-1]["kwargs"]


def test_privacy_and_line_budget() -> None:
    rds_cli_lines = len((ROOT / "scripts" / "rds_cli.py").read_text(encoding="utf-8").splitlines())
    assert rds_cli_lines <= 650
    local_re = re.compile(r"[A-Za-z]:[/\\](?:Users|Myfile|ALL IN AI)")
    for rel in (
        "scripts/rds_harness.py",
        "scripts/rds_harness_route.py",
        "scripts/rds_swarm_store.py",
        "scripts/rds_swarm_workspace.py",
        "scripts/rds_swarm_runtime.py",
        "scripts/rds_swarm_runner.py",
        "scripts/rds_swarm_tree.py",
        "scripts/rds_swarm.py",
        "scripts/rds_swarm_mcp.py",
        "extras/pi/extensions/swarm/index.ts",
        "extras/pi/README.md",
    ):
        txt = (ROOT / rel).read_text(encoding="utf-8")
        assert not local_re.search(txt), f"local path leak in {rel}"
