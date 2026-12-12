"""End-to-end tests for Scheme 2 (`rds-peer` SQLite shared thread kernel, CLI `--thread`, and 6-tool stdio MCP)."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for sub in (ROOT / "scripts", ROOT / "skills" / "paper-write" / "scripts"):
    if str(sub) not in sys.path:
        sys.path.insert(0, str(sub))

import rds_cli  # noqa: E402
import rds_peer  # noqa: E402
import rds_peer_mcp  # noqa: E402
import rds_peer_store as store  # noqa: E402
import rds_peer_worker as worker  # noqa: E402
import review_panel as rp  # noqa: E402


def _make_peer_runner(reply_obj: dict, *, actual_model: str = "openai/o3-pro", delay_sec: float = 0.0, seen_prompts: list[str] | None = None):
    def _run(cmd, **kw):
        if seen_prompts is not None:
            seen_prompts.append(str(kw.get("input") or ""))
        if delay_sec > 0:
            time.sleep(delay_sec)
        txt = json.dumps(reply_obj, ensure_ascii=False)
        proc = subprocess.CompletedProcess(cmd, 0, stdout=txt, stderr="")
        setattr(proc, "actual_model", actual_model)
        return proc
    return _run


def test_peer_sqlite_lifecycle_idempotency_cas_stale_discard_and_non_git(tmp_path: Path) -> None:
    db = tmp_path / "peer.sqlite"
    proj = tmp_path / "nongit_paper_dir"
    proj.mkdir()  # Explicitly non-Git directory (H7)

    r1_runner = _make_peer_runner({
        "position": "Identity map is a cheat solution unless step-varying dynamics are constrained.",
        "assumptions": ["h_0 ~ N(0, I)"],
        "strongest_counterexample": "h_{t+1} = Q h_t with orthogonal Q preserves N(0,I) with zero task compute.",
        "disagreement": ["Marginal Gaussianity alone does not prove multi-step reasoning."],
        "evidence_used": ["artifact:eqs"],
        "decision_changing_test": "Scale-matched ablation removing orthogonal rotation.",
        "confidence_basis": "Analytic counterexample.",
    })
    st1 = rds_peer.peer_start(
        project_root=proj,
        question="Does marginal Gaussian regularization guarantee multi-step reasoning?",
        model="openai/o3-pro",
        purpose="challenge",
        mode="pure",
        constraints=["Zero step clock", "Shared weights"],
        context=[{"name": "eqs", "text": "h_{t+1} = f(h_t)"}],
        request_id="req-turn-1",
        db_path=db,
        sync=True,
        runner=r1_runner,
    )
    assert st1["ok"] is True and st1["vcs"] == "none" and st1["revision"] == 2 and st1["round_count"] == 1
    assert "orthogonal Q" in st1["structured_state"]["counterexamples"][0]
    tid = st1["thread_id"]

    # Idempotency: re-sending exact same request_id must replay without running model again
    calls = {"n": 0}
    def _counting_runner(cmd, **kw):
        calls["n"] += 1
        return _make_peer_runner({"position": "second"})(cmd, **kw)
    replay = rds_peer.peer_reply(tid, question="retry", request_id="req-turn-1", db_path=db, sync=True, runner=_counting_runner)
    assert replay["ok"] is True and replay.get("idempotent_replay") is True and calls["n"] == 0

    # CAS revision conflict rejected cleanly
    bad_rev = rds_peer.peer_reply(tid, question="stale rev", expected_revision=1, db_path=db, sync=True, runner=_counting_runner)
    assert bad_rev["ok"] is False and bad_rev["error_code"] == "REVISION_CONFLICT"

    # Stale reply discard: simulate turn started at rev=2, then thread closes before commit -> must discard as stale!
    enq = store.enqueue_turn(tid, request_id="req-stale", question="late q", purpose="challenge", mode="pure", model_requested="openai/o3-pro", expected_revision=2, db_path=db)
    assert enq["ok"] is True
    store.close_thread_record(tid, db_path=db)
    commit_stale = store.commit_turn_result(
        enq["turn"]["turn_id"], thread_id=tid, parent_revision=2, generation=1, ok=True,
        reply_text='{"position":"late"}', response_obj={"position": "late"}, model_actual="openai/o3-pro", db_path=db,
    )
    assert commit_stale["applied"] is False and commit_stale["stale"] is True
    assert store.get_thread(tid, db_path=db)["state"] == "closed"
    assert store.export_thread_jsonl(tid, db_path=db).count("\n") >= 3


def test_peer_project_isolation_handoff_independent_fork_and_blind_review_canary(tmp_path: Path) -> None:
    db = tmp_path / "peer_iso.sqlite"
    proj_a = tmp_path / "proj_alpha"
    proj_b = tmp_path / "proj_beta"
    proj_a.mkdir(); proj_b.mkdir()
    (proj_a / "main.tex").write_text("\\section{Method}\nClean manuscript text.\n", encoding="utf-8")

    canary = "CANARY_PEER_SECRET_987654321"
    a1 = rds_peer.peer_start(
        project_root=proj_a, question=f"Analyze {canary} regularity.", model="openai/o3-pro",
        purpose="challenge", mode="pure", context=[{"name": "eq", "text": "x_{t+1} = W x_t"}],
        db_path=db, sync=True, runner=_make_peer_runner({"position": f"Found {canary}", "strongest_counterexample": "Q rotation"}),
    )
    b1 = rds_peer.peer_start(
        project_root=proj_b, question="Check Beta neighborhood receptive field.", model="openai/o3-pro",
        purpose="discuss", mode="pure", db_path=db, sync=True, runner=_make_peer_runner({"position": "Beta local"}),
    )
    assert a1["project_id"] != b1["project_id"]
    list_a = store.list_threads(project_root=proj_a, db_path=db)
    assert [r["thread_id"] for r in list_a] == [a1["thread_id"]]

    # H3 Hard Contract: blind review of proj_a MUST contain 0 occurrences of peer canary anywhere
    rev_out = tmp_path / "blind_rev"
    rev_dry = rp.run_panel(proj_a, out_dir=rev_out, dry_run=True)
    prompt_check = rp.build_prompt((proj_a / "main.tex").read_text(encoding="utf-8"), venue="ICML")
    assert canary not in json.dumps(rev_dry) and canary not in prompt_check

    # Cross-model handoff bumps generation and attaches rds.peer.handoff.v1 packet; independent fork strips prior conclusions
    seen_ho: list[str] = []
    ho = rds_peer.peer_handoff(
        a1["thread_id"], target_model="anthropic/claude-opus-4", db_path=db, sync=True,
        runner=_make_peer_runner({"position": "Checked handoff"}, actual_model="anthropic/claude-opus-4", seen_prompts=seen_ho),
    )
    assert ho["ok"] is True and ho["generation"] == 2 and ho["handoff"]["schema"] == "rds.peer.handoff.v1"
    assert "Q rotation" in seen_ho[0]

    seen_ind: list[str] = []
    ind = rds_peer.peer_handoff(
        a1["thread_id"], target_model="anthropic/claude-opus-4", independent_fork=True, db_path=db, sync=True,
        runner=_make_peer_runner({"position": "Fresh view"}, actual_model="anthropic/claude-opus-4", seen_prompts=seen_ind),
    )
    assert ind["ok"] is True and ind["thread_id"] != a1["thread_id"] and ind["forked_from"] == a1["thread_id"]
    assert "Q rotation" not in seen_ind[0]  # Prior conclusions strictly withheld in independent fork!

    # H2 + H4 guardrails: write mode refused, max_turns enforced, stagnation warning after 2 identical turns
    assert rds_peer.peer_start(project_root=proj_a, question="x", mode="write", db_path=db)["error_code"] == "UNSUPPORTED_MODE"
    cap_t = rds_peer.peer_start(project_root=proj_a, question="q", max_turns=2, db_path=db, sync=True, runner=_make_peer_runner({"position": "same"}))
    cap_2 = rds_peer.peer_reply(cap_t["thread_id"], question="q2", db_path=db, sync=True, runner=_make_peer_runner({"position": "same"}))
    assert cap_2["ok"] is True
    cap_3 = rds_peer.peer_reply(cap_t["thread_id"], question="q3", db_path=db, sync=True, runner=_make_peer_runner({"position": "same"}))
    assert cap_3["ok"] is False and cap_3["error_code"] == "MAX_TURNS_REACHED"


def test_peer_mcp_six_tools_async_stdio_and_cli_thread(tmp_path: Path, monkeypatch) -> None:
    db = tmp_path / "mcp.sqlite"
    proj = tmp_path / "proj_mcp"
    proj.mkdir()

    # 1. Protocol lifecycle + exact 6-tool surface via JSON-RPC handler
    init_resp = rds_peer_mcp.handle_jsonrpc_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init_resp["result"]["serverInfo"]["name"] == "rds-peer"
    assert rds_peer_mcp.handle_jsonrpc_message({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    list_resp = rds_peer_mcp.handle_jsonrpc_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    tool_names = [t["name"] for t in list_resp["result"]["tools"]]
    assert tool_names == ["peer_start", "peer_reply", "peer_handoff", "peer_status", "peer_cancel", "peer_close"]

    # 2. Async peer_start returns immediately (`queued`) without blocking stdio loop; peer_status retrieves result
    start_resp = rds_peer_mcp.handle_jsonrpc_message(
        {
            "jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {
                "name": "peer_start",
                "arguments": {
                    "project_root": str(proj), "model": "openai/o3-pro", "purpose": "challenge", "mode": "pure",
                    "question": "Check invariant.", "request_id": "mcp-req-1",
                },
            },
        },
        db_path=db,
        runner=_make_peer_runner({"position": "Async verified", "strongest_counterexample": "edge0"}, delay_sec=0.05),
    )
    sc = start_resp["result"]["structuredContent"]
    assert sc["accepted"] is True and sc["state"] == "queued"
    tid = sc["thread_id"]
    # Wait cleanly for the tiny 50ms worker thread to commit
    deadline = time.monotonic() + 3.0
    st_sc = {}
    while time.monotonic() < deadline:
        st_resp = rds_peer_mcp.handle_jsonrpc_message(
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "peer_status", "arguments": {"thread_id": tid, "request_id": "mcp-req-1"}}},
            db_path=db,
        )
        st_sc = st_resp["result"]["structuredContent"]
        if st_sc["state"] == "completed":
            break
        time.sleep(0.03)
    assert st_sc["state"] == "completed" and st_sc["structured_reply"]["position"] == "Async verified"

    close_resp = rds_peer_mcp.handle_jsonrpc_message(
        {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "peer_close", "arguments": {"thread_id": tid}}},
        db_path=db,
    )
    assert close_resp["result"]["structuredContent"]["state"] == "closed"

    # 3. Live stdio subprocess smoke test: stdout must emit ONLY valid JSON-RPC frames
    frames = "\n".join([
        json.dumps({"jsonrpc": "2.0", "id": 10, "method": "initialize", "params": {}}),
        json.dumps({"jsonrpc": "2.0", "id": 11, "method": "tools/list"}),
    ]) + "\n"
    proc = subprocess.run(
        [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(ROOT / "scripts" / "rds_peer_mcp.py")],
        input=frames, capture_output=True, text=True, encoding="utf-8", timeout=15, check=False,
    )
    assert proc.returncode == 0
    out_lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    assert len(out_lines) == 2
    assert json.loads(out_lines[0])["id"] == 10 and len(json.loads(out_lines[1])["result"]["tools"]) == 6

    # 4. CLI `rds ask --thread` routes cleanly and blocks `--thread --write`
    monkeypatch.setenv("RDS_PEER_DB", str(db))
    assert rds_cli.main(["ask", "--thread", "t_cli", "--write", "a.py", "--repo", str(proj), "bad"]) == 2
    monkeypatch.setattr(
        rds_peer, "dispatch_ask_thread",
        lambda **kw: (print(json.dumps({"thread_id": kw["thread_id"], "pure": kw["pure_mode"]})) or 0),
    )
    monkeypatch.setattr(rds_cli, "_load_script", lambda stem: rds_peer if stem == "rds_peer" else rds_cli._load_path(f"rds_{stem}", rds_cli.SCRIPTS_DIR / f"{stem}.py"))
    assert rds_cli.main(["ask", "--thread", "proj-reg", "--pure", "--repo", str(proj), "check Q rotation"]) == 0
