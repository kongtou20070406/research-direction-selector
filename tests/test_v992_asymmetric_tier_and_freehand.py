"""Unit, counterfactual, and adversarial security tests for model-tier asymmetric scaffolding, Usage Meter, TranscriptStore, and Freehand driver."""

from __future__ import annotations

import json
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

import dispatch_gpt  # noqa: E402
from rds.compute import harness as rds_harness  # noqa: E402  # noqa: E402
from rds.kernel import profile as rds_profile  # noqa: E402  # noqa: E402
from rds.compute import swarm_engine as rds_swarm  # noqa: E402  # noqa: E402
from rds.compute import swarm_runner as rt  # noqa: E402  # noqa: E402
from rds.compute import metering as ts  # noqa: E402  # noqa: E402


def _codex_jsonl(thread_id: str, payload: dict, *, inp: int = 120, out: int = 40, cached: int = 30) -> str:
    return "\n".join([
        json.dumps({"type": "thread.started", "thread_id": thread_id}),
        json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(payload)}}),
        json.dumps({"type": "turn.completed", "usage": {"input_tokens": inp, "cached_input_tokens": cached, "output_tokens": out}}),
    ]) + "\n"


def _freehand_jsonl(session_id: str, payload: dict, *, inp: int = 2000, out: int = 500, cached: int = 1500) -> str:
    return "\n".join([
        json.dumps({"type": "session", "id": session_id}),
        json.dumps({"type": "tool_call", "name": "bash", "args": {"command": "pytest -q"}}),
        json.dumps({"type": "assistant", "text": json.dumps(payload)}),
        json.dumps({"type": "meter", "usage": {"input_tokens": inp, "cached_input_tokens": cached, "output_tokens": out}}),
    ]) + "\n"


def test_model_tier_classification_and_profile_overrides() -> None:
    frontier_ids = (
        "gpt-6.3-astra",
        "codex/gpt-6-astra",
        "gpt-6-astra",
        "claude-opus-5",
        "anthropic/claude-4-opus",
        "Gemini Neon (XHigh)",
        "gemini-4-neon",
        "gemini-4-carbon",
        "Gemini Carbon (High)",
        "o3-pro",
        "codex/o4-pro",
        "gpt-6-pro",
    )
    for m in frontier_ids:
        assert ts.classify_model_tier(m) == "frontier", f"expected frontier for {m}"

    worker_ids = (
        "",
        "auto",
        "stepthesis/step-5",
        "step-5",
        "gpt-6.3-sol",
        "codex/gpt-6-sol",
        "claude-sonnet-5.5",
        "claude-haiku-4",
        "gemini-3-flash",
        "tencent-cloud/deepseek-v4.1-flash",
        "o4-mini",
        "gpt-4o-mini",
        "gemini-neon-lite",
    )
    for m in worker_ids:
        assert ts.classify_model_tier(m) == "worker", f"expected worker for {m}"

    prof = {
        "models": {"independent-reviewer": "codex/gpt-6.3-astra", "pi-worker": "stepthesis/step-5"},
        "model_tiers": {"custom/flagship-x": "frontier", "gpt-6.3-astra": "worker"},
    }
    assert ts.classify_model_tier("custom/flagship-x", profile=prof) == "frontier"
    assert ts.classify_model_tier("gpt-6.3-astra", profile=prof) == "worker"
    assert ts.classify_model_tier("independent-reviewer", profile={"models": {"independent-reviewer": "gpt-6.3-astra"}}) == "frontier"


def test_asymmetric_swarm_and_dispatch_prompts_frontier_vs_worker(tmp_path: Path, monkeypatch) -> None:
    proj = tmp_path / "repo"
    proj.mkdir()
    (proj / "a.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(proj), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(proj), "config", "user.email", "t@local"], check=True)
    subprocess.run(["git", "-C", str(proj), "config", "user.name", "t"], check=True)
    subprocess.run(["git", "-C", str(proj), "add", "a.py"], check=True)
    subprocess.run(["git", "-C", str(proj), "commit", "-q", "-m", "init"], check=True)

    sw = {"swarm_id": "sw_asym", "title": "AsymTest", "project_root": str(proj), "default_max_depth": 3, "default_harness": "codex", "ir_contract": "specs/ir.json"}
    parents = [{"worker_name": "p1", "wave": 1, "depth": 1, "verifier_status": "passed", "last_output_path": "receipts/p1.json", "artifact_paths": '["out/a.json"]', "gist": "Long dashboard prose preview that frontier does not need."}]
    tombs = [{"id": 1, "branch": "dead-route", "do_not_retry": True, "reason": "FALSIFIED", "evidence": "acc=0.12"}]
    base_worker = {
        "worker_name": "impl", "wave": 2, "workspace_mode": "inherit", "workdir": str(proj),
        "brief": "Prove convergence bound and pass pytest.", "verify_cmd": "pytest -q",
        "owned_paths_json": '["src/core/*"]', "token_budget": 50000, "tokens_used": 4000,
    }

    p_frontier = rt.build_worker_prompt(
        swarm=sw, worker={**base_worker, "model": "gpt-6.3-astra"},
        parent_rows=parents, tombstones=tombs, pending_mentions=[], transcript_path=str(tmp_path / "transcript.json"),
    )
    p_worker = rt.build_worker_prompt(
        swarm=sw, worker={**base_worker, "model": "stepthesis/step-5"},
        parent_rows=parents, tombstones=tombs, pending_mentions=[],
    )

    assert "tier=frontier · minimal-scaffold" in p_frontier
    assert "Active Scientific Taste" not in p_frontier
    assert "2>nul" not in p_frontier
    assert "preview_gist" not in p_frontier
    assert "pytest -q" in p_frontier
    assert "Anti-Shadow-IR Mandate" in p_frontier and "specs/ir.json" in p_frontier
    assert "src/core/*" in p_frontier and "--no-refresh" in p_frontier
    assert "Self-Managed Transcript" in p_frontier and "[Usage Meter" in p_frontier

    assert "Active Scientific Taste" in p_worker or "## Swarm Coroutine Assignment" in p_worker
    assert "2>/dev/null" in p_worker and "2>nul" in p_worker
    assert "PYTHONDONTWRITEBYTECODE=1" in p_worker and "obelisk --search" in p_worker
    assert len(p_frontier) < len(p_worker)

    # Dispatch asymmetry + optional strict worker-tier guardrail enforcement
    captured: list[str] = []

    def _ok_exec(cmd, *, prompt, out_file, **kw):
        captured.append(prompt)
        out_file.write_text("ok\n", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="ok\n", stderr="")

    monkeypatch.setattr(__import__("rds.compute.exec", fromlist=["*"]), "run_agent_exec", _ok_exec)
    r_fr = dispatch_gpt.dispatch_worker(
        repo=proj, task_id="fr1", prompt="Audit theorem", model="gpt-6.3-astra",
        sandbox="workspace-write", allow=["a.py"], verify_cmd="",
    )
    assert r_fr["ok"] is True and r_fr["model_tier"] == "frontier"
    assert r_fr["scaffolding_policy"]["advisories"] == []
    assert "2>nul" not in captured[-1] and "Boundary (workspace-write)" in captured[-1]
    assert "[Usage Meter" in r_fr["usage_meter_line"]

    # Worker write job without verify_cmd triggers advisory, and fails closed when enforce_tier_guardrails=True
    r_wk_adv = dispatch_gpt.dispatch_worker(
        repo=proj, task_id="wk_adv", prompt="Patch a.py", model="stepthesis/step-5",
        sandbox="workspace-write", allow=["a.py"],
    )
    assert r_wk_adv["ok"] is True and r_wk_adv["model_tier"] == "worker"
    assert any("WORKER_TIER_MISSING_VERIFY" in a for a in r_wk_adv["scaffolding_policy"]["advisories"])
    assert "2>/dev/null" in captured[-1]

    r_wk_blk = dispatch_gpt.dispatch_worker(
        repo=proj, task_id="wk_blk", prompt="Patch a.py", model="stepthesis/step-5",
        sandbox="workspace-write", allow=["a.py"], enforce_tier_guardrails=True,
    )
    assert r_wk_blk["ok"] is False and r_wk_blk["returncode"] == 2
    assert "WORKER_TIER_MISSING_VERIFY" in r_wk_blk["stderr"]


def test_usage_meter_pricing_cache_share_long_context_272k_and_unpriced_honesty() -> None:
    # 1. Free-tier model shows $0.0000 (free-tier)
    m_free = ts.compute_usage_meter("stepthesis/step-5", {"input_tokens": 40_000, "cached_input_tokens": 10_000, "output_tokens": 2_000}, elapsed_sec=3.4)
    assert m_free["pricing_tier"] == "free" and m_free["turn_cost_usd"] == 0.0 and m_free["cached_share_pct"] == 25.0
    assert "$0.0000 (free-tier)" in ts.format_usage_meter_line(m_free)

    # 2. Frontier model under 272k vs >272k long-context tier jump (2.0x input, 1.5x output) without retroactive turn-1 doubling
    m_t1 = ts.compute_usage_meter("gpt-6.3-astra", {"input_tokens": 100_000, "cached_input_tokens": 60_000, "output_tokens": 10_000}, token_budget=500_000, cumulative_tokens=110_000, prev_cost_usd=0.0, turn=1)
    # Turn 1: uncached=40k * $2.5/1M ($0.10) + cached=60k * $0.25/1M ($0.015) + out=10k * $15/1M ($0.15) = $0.265
    assert m_t1["long_context_tier"] is False and m_t1["turn_cost_usd"] == pytest.approx(0.265, abs=1e-6)

    m_t2 = ts.compute_usage_meter("gpt-6.3-astra", {"input_tokens": 300_000, "cached_input_tokens": 150_000, "output_tokens": 10_000}, token_budget=500_000, cumulative_tokens=420_000, prev_cost_usd=m_t1["cumulative_cost_usd"], turn=2)
    # Turn 2 (>272k): uncached=150k * $5.0/1M ($0.75) + cached=150k * $0.50/1M ($0.075) + out=10k * $22.5/1M ($0.225) = $1.05
    assert m_t2["long_context_tier"] is True and m_t2["cached_share_pct"] == 50.0
    assert m_t2["turn_cost_usd"] == pytest.approx(1.05, abs=1e-6)
    assert m_t2["cumulative_cost_usd"] == pytest.approx(1.315, abs=1e-6)
    line_t2 = ts.format_usage_meter_line(m_t2)
    assert "LONG_CTX>272k" in line_t2 and "PRUNE_HINT" in line_t2 and "$1.3150" in line_t2

    # 3. Malformed CLI reporting cached_input_tokens > input_tokens is clamped (never negative cost)
    m_clamp = ts.compute_usage_meter("gpt-6.3-astra", {"input_tokens": 1_000, "cached_input_tokens": 9_999, "output_tokens": 0})
    assert m_clamp["uncached_input_tokens"] == 0 and m_clamp["cached_share_pct"] == 100.0 and m_clamp["turn_cost_usd"] >= 0.0

    # 4. Unknown model NEVER fabricates a dollar amount
    m_unk = ts.compute_usage_meter("custom-lab/mystery-70b", {"input_tokens": 12_000, "output_tokens": 800})
    assert m_unk["turn_cost_usd"] is None and m_unk["cumulative_cost_usd"] is None
    assert "cost=n/a" in ts.format_usage_meter_line(m_unk)


def test_transcript_self_pruning_rollback_external_calltrace_and_causal_reseed(tmp_path: Path, monkeypatch) -> None:
    db = tmp_path / "swarm.db"
    proj = tmp_path / "proj"
    proj.mkdir()
    # Even if RDS_CALLTRACE_DIR points inside proj, TranscriptStore must relocate calltrace OUTSIDE proj!
    monkeypatch.setenv("RDS_CALLTRACE_DIR", str(proj / "inside_workdir_bad"))

    sw = rds_swarm.swarm_init(title="SelfPrune", project_root=proj, harness="codex", model="gpt-6.3-astra", workspace_mode="inherit", db_path=db)
    sid = sw["swarm_id"]
    t_holder: dict[str, Path] = {}

    calls: list[dict] = []

    def solver_runner(cmd, **kw):
        idx = len(calls) + 1
        inp_prompt = kw.get("input") or ""
        calls.append({"cmd": list(cmd), "input": inp_prompt})
        if idx == 1:
            return subprocess.CompletedProcess(
                cmd, 0,
                stdout=_codex_jsonl("th_orig_1", {"gist": "Turn 1 raw trace BLOATED_SECRET_TRACE_991"}, inp=80_000, out=2_000),
                stderr="",
            )
        if idx == 2:
            # Frontier model prunes Turn 1 items in transcript.json during Turn 2!
            t_file = t_holder["path"]
            doc = json.loads(t_file.read_text(encoding="utf-8"))
            doc["items"] = [
                it for it in doc["items"] if it.get("immutable")
            ] + [{"id": "compacted_1", "role": "assistant", "content": "Distilled lemma: bound holds for R >= 1."}]
            t_file.write_text(json.dumps(doc, indent=2), encoding="utf-8")
            return subprocess.CompletedProcess(
                cmd, 0,
                stdout=_codex_jsonl("th_orig_1", {"gist": "Turn 2 pruned stale trace"}, inp=95_000, out=1_500),
                stderr="",
            )
        if idx == 3:
            # Turn 3 corrupts transcript.json by deleting immutable anchor_task -> must rollback to last_good!
            t_holder["path"].write_text(json.dumps({"items": [{"id": "rogue", "role": "user", "content": "deleted anchor"}]}), encoding="utf-8")
            return subprocess.CompletedProcess(
                cmd, 0,
                stdout=_codex_jsonl("th_reseeded_2", {"gist": "Turn 3 attempted bad edit"}, inp=12_000, out=600),
                stderr="",
            )
        return subprocess.CompletedProcess(
            cmd, 0,
            stdout=_codex_jsonl("th_reseeded_2", {"gist": "Turn 4 clean finish"}, inp=14_000, out=500),
            stderr="",
        )

    # Turn 1: initial spawn -> suspended
    r1 = rds_swarm.swarm_add(sid, name="solver", brief="Prove Toeplitz bound", harness="codex", model="gpt-6.3-astra", suspend=True, db_path=db, sync=True, runner=solver_runner)
    assert r1["ok"]
    rcpt1 = json.loads(Path(r1["workers"][0]["last_output_path"]).read_text(encoding="utf-8"))
    t_file = Path(rcpt1["transcript_sync"]["transcript_path"])
    t_holder["path"] = t_file
    assert t_file.is_file()
    ct_path = Path(rcpt1["transcript_sync"]["calltrace_path"])
    assert ct_path.is_file() and not ct_path.resolve().is_relative_to(proj.resolve())

    # Turn 2: native resume (`codex exec resume th_orig_1`) during which model prunes transcript.json
    r2 = rds_swarm.swarm_resume(sid, worker="solver", message="Prune & continue", suspend=True, db_path=db, sync=True, runner=solver_runner)
    assert r2["ok"] and "exec" in calls[1]["cmd"] and "resume" in calls[1]["cmd"]
    w2 = next(w for w in r2["workers"] if w["worker_name"] == "solver")
    rcpt2 = json.loads(Path(w2["last_output_path"]).read_text(encoding="utf-8"))
    assert rcpt2["transcript_sync"]["adopted"] is True and rcpt2["transcript_sync"]["pruned_items"] >= 1
    assert "BLOATED_SECRET_TRACE_991" not in t_file.read_text(encoding="utf-8")

    # Turn 3: because Turn 2 pruned transcript.json, Turn 3 CAUSALLY reseeds a fresh compacted session (spawn, NOT resume th_orig_1!)
    r3 = rds_swarm.swarm_resume(sid, worker="solver", message="Verify lemma", suspend=True, db_path=db, sync=True, runner=solver_runner)
    assert r3["ok"]
    assert "exec" in calls[2]["cmd"] and "resume" not in calls[2]["cmd"]
    assert "Distilled lemma: bound holds for R >= 1." in calls[2]["input"]
    assert "BLOATED_SECRET_TRACE_991" not in calls[2]["input"]
    w3 = next(w for w in r3["workers"] if w["worker_name"] == "solver")
    rcpt3 = json.loads(Path(w3["last_output_path"]).read_text(encoding="utf-8"))
    assert rcpt3["transcript_sync"]["rolled_back"] is True
    assert "IMMUTABLE_ANCHOR_MISSING" in rcpt3["transcript_sync"]["rollback_error"]

    # Turn 4: resumes `th_reseeded_2` and surfaces `[transcript-rollback]` notice from Turn 3's rejected edit!
    r4 = rds_swarm.swarm_resume(sid, worker="solver", message="Wrap up", suspend=False, db_path=db, sync=True, runner=solver_runner)
    assert r4["ok"]
    assert "[transcript-rollback]" in calls[3]["input"] and "IMMUTABLE_ANCHOR_MISSING" in calls[3]["input"]


def test_freehand_harness_driver_stream_parse_and_unsandboxed_readonly_guard(tmp_path: Path, monkeypatch) -> None:
    payload = {"gist": "Freehand done", "artifact_paths": ["src/opt.py"], "metrics": {"speedup": 1.8}}
    parsed = rds_harness.parse_stream("freehand", _freehand_jsonl("fh_sess_09", payload))
    assert parsed["session_id"] == "fh_sess_09" and parsed["json"]["gist"] == "Freehand done"
    assert parsed["token_usage"]["input_tokens"] == 2000 and parsed["token_usage"]["cached_input_tokens"] == 1500
    assert parsed["tool_calls"][0]["name"] == "bash"

    # Default probe_harnesses preserves 4 core keys while exposing optional_harnesses["freehand"]
    which_map = {"pi": "/bin/pi", "codex": "/bin/codex", "claude": None, "gemini": None, "freehand": "/bin/freehand"}
    ver_r = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout="0.2.2\n", stderr="")
    rep_def = rds_harness.probe_harnesses(which_fn=lambda n: which_map.get(n), runner=ver_r)
    assert {"pi", "agy", "codex", "claude", "gemini"}.issubset(rep_def["harnesses"].keys())
    assert rep_def["optional_harnesses"]["freehand"]["available"] is True
    assert rep_def["optional_harnesses"]["freehand"]["sandboxed_readonly"] is False

    rep_opt = rds_harness.probe_harnesses(include_optional=True, which_fn=lambda n: which_map.get(n), runner=ver_r)
    assert "freehand" in rep_opt["harnesses"]

    # Hard security guard: read-only mode refuses unsandboxed freehand unless allow_unsandboxed=True
    monkeypatch.delenv("RDS_FREEHAND_ALLOW_UNSANDBOXED", raising=False)
    with pytest.raises(PermissionError, match="UNSANDBOXED_HARNESS_REFUSED"):
        rds_harness.build_spawn_cmd("freehand", "audit", cwd=tmp_path, write_enabled=False, which_fn=lambda n: "/bin/freehand")
    with pytest.raises(PermissionError, match="UNSANDBOXED_HARNESS_REFUSED"):
        rds_harness.build_resume_cmd("freehand", "fh_sess_09", "more", cwd=tmp_path, write_enabled=False, which_fn=lambda n: "/bin/freehand")
    with pytest.raises(PermissionError, match="UNSANDBOXED_HARNESS_REFUSED"):
        rds_harness.select_harness("freehand", write_enabled=False)

    # Read-only spawn on freehand automatically fails over to sandboxed fallback pair!
    seen_cmds: list[list[str]] = []
    fb_runner = lambda cmd, **kw: (seen_cmds.append(list(cmd)) or subprocess.CompletedProcess(cmd, 0, stdout=_codex_jsonl("th_safe", {"gist": "Safe sandbox"}), stderr=""))
    sp_ro = rds_harness.spawn(
        "freehand", "blind review", cwd=tmp_path, model="gpt-6.3-astra", write_enabled=False,
        fallback_pairs=[("codex", "gpt-6.3-astra")], runner=fb_runner, which_fn=lambda n: f"/bin/{n}",
    )
    assert sp_ro["ok"] is True and sp_ro["harness"] == "codex"
    assert sp_ro["attempts"][0]["harness"] == "freehand" and sp_ro["attempts"][0]["returncode"] == 126
    assert len(seen_cmds) == 1

    # Write-enabled spawn on freehand succeeds and propagates FREEHAND_SESSION env!
    captured_env: dict[str, str] = {}

    def fh_write_runner(cmd, **kw):
        captured_env.update(kw.get("env") or {})
        return subprocess.CompletedProcess(cmd, 0, stdout=_freehand_jsonl("fh_w1", payload), stderr="")

    sp_wr = rds_harness.spawn(
        "freehand", "implement solver", cwd=tmp_path, model="gpt-6.3-astra", role="solver-a",
        write_enabled=True, session_dir=tmp_path / "sess", runner=fh_write_runner, which_fn=lambda n: f"/bin/{n}",
    )
    assert sp_wr["ok"] is True and sp_wr["harness"] == "freehand" and sp_wr["model_tier"] == "frontier"
    fh_sess = captured_env.get("FREEHAND_SESSION") or ""
    assert fh_sess.startswith(str(tmp_path / "sess" / "freehand" / "solver-a_"))
    assert "[Usage Meter" in sp_wr["usage_meter_line"]


def test_neon_and_astra_adversarial_regressions(tmp_path: Path, monkeypatch) -> None:
    # 1. Regex leak defenses: neon/llama-8b -> worker, fast/claude-opus-4 -> frontier, lite2/mini2/sol2 -> worker, dated o3 -> frontier
    assert ts.classify_model_tier("neon/llama-8b") == "worker"
    assert ts.classify_model_tier("fast/claude-opus-4") == "frontier"
    assert ts.classify_model_tier("gemini-4-neon-lite2") == "worker"
    assert ts.classify_model_tier("claude-opus-mini2") == "worker"
    assert ts.classify_model_tier("gpt-6-astra-sol2") == "worker"
    assert ts.classify_model_tier("o3-2025-04-16") == "frontier"
    assert ts.classify_model_tier("o3-mini") == "worker"
    assert ts.resolve_model_pricing("o3-mini")["input_per_1m"] == pytest.approx(1.10)

    # 2. Exclusive Anthropic cache_read_input_tokens (>272k context detection) vs multi-call 2x150k non-long-context billing
    m_cl = ts.compute_usage_meter("claude-opus-5", {"input_tokens": 500, "cache_read_input_tokens": 280_000, "output_tokens": 1_000})
    assert m_cl["context_tokens"] == 280_500 and m_cl["long_context_tier"] is True

    acc_two_150k = ts.empty_usage_dict()
    ts.merge_stream_usage(acc_two_150k, {"input_tokens": 150_000, "output_tokens": 0})
    ts.merge_stream_usage(acc_two_150k, {"input_tokens": 150_000, "output_tokens": 0})
    m_two = ts.compute_usage_meter("gpt-6.3-astra", acc_two_150k)
    assert m_two["context_tokens"] == 150_000 and m_two["long_context_tier"] is False
    assert m_two["turn_cost_usd"] == pytest.approx(0.75, abs=1e-6)

    # 3. Cross-model paid->free fallback preserves Attempt 1 Astra spend, and sticky unknown-cost flag survives known Turn 3
    monkeypatch.setattr("rds.compute.quota.record_rate_limit", lambda *a, **k: {})
    att_n = {"n": 0}

    def paid_to_free_runner(cmd, **kw):
        att_n["n"] += 1
        if att_n["n"] == 1:
            return subprocess.CompletedProcess(cmd, 1, stdout=_codex_jsonl("th_p1", {"gist": "partial"}, inp=100_000, out=0, cached=0), stderr="HTTP 429 rate limit")
        return subprocess.CompletedProcess(cmd, 0, stdout=_freehand_jsonl("fh_f2", {"gist": "done"}, inp=20_000, out=1_000, cached=0), stderr="")

    sp_fb = rds_harness.spawn(
        "codex", "work", cwd=tmp_path, model="gpt-6.3-astra", write_enabled=True,
        fallback_pairs=[("freehand", "stepthesis/step-5")], runner=paid_to_free_runner, which_fn=lambda n: f"/bin/{n}",
    )
    assert sp_fb["ok"] is True and sp_fb["usage_meter"]["turn_cost_usd"] == pytest.approx(0.25, abs=1e-6)
    assert "+free-turn" in sp_fb["usage_meter_line"]

    m_u2 = ts.compute_usage_meter("custom/unpriced", {"input_tokens": 5_000, "output_tokens": 500}, prev_cost_usd=0.25, turn=2)
    m_k3 = ts.compute_usage_meter("gpt-6.3-astra", {"input_tokens": 40_000, "output_tokens": 0}, prev_cost_usd=m_u2["cumulative_cost_usd"], prev_has_unknown_cost=m_u2["has_unknown_cost"], turn=3)
    assert m_k3["has_unknown_cost"] is True and "cost>=$0.3500" in ts.format_usage_meter_line(m_k3)

    # 4. Usage-only JSONL stream with 0 assistant messages MUST fail (never return raw JSONL metadata as assistant text!)
    usage_only = "\n".join([
        json.dumps({"type": "thread.started", "thread_id": "th_empty"}),
        json.dumps({"type": "turn.completed", "usage": {"input_tokens": 50, "output_tokens": 0}}),
    ]) + "\n"
    p_empty = rds_harness.parse_stream("codex", usage_only)
    assert p_empty["text"] == "" and p_empty["json"] is None

    # 5. Freehand parse_stream handles `turn.completed`, ignores `role="user"`, and swarm_add/resume reject read-only freehand at admission
    fh_stream = "\n".join([
        json.dumps({"type": "session", "id": "fh_turn_1"}),
        json.dumps({"type": "message", "role": "user", "content": "DO_NOT_INGEST_USER_PROMPT"}),
        json.dumps({"type": "turn.completed", "text": json.dumps({"gist": "Clean turn completed"}), "meter": {"input_tokens": 400, "output_tokens": 100}}),
    ]) + "\n"
    p_fh = rds_harness.parse_stream("freehand", fh_stream)
    assert p_fh["json"]["gist"] == "Clean turn completed" and "DO_NOT_INGEST_USER_PROMPT" not in p_fh["text"]

    db = tmp_path / "adm.db"
    proj = tmp_path / "adm_proj"
    proj.mkdir()
    monkeypatch.delenv("RDS_FREEHAND_ALLOW_UNSANDBOXED", raising=False)
    sw = rds_swarm.swarm_init(title="Adm", project_root=proj, harness="codex", workspace_mode="inherit", db_path=db)
    rej = rds_swarm.swarm_add(sw["swarm_id"], name="ro-fh", brief="Audit", harness="freehand", write=False, db_path=db)
    assert rej["ok"] is False and rej["error_code"] == "UNSANDBOXED_HARNESS_REFUSED"
    res_ro = rds_harness.resume("freehand", "fh_turn_1", "cont", cwd=tmp_path, write_enabled=False, which_fn=lambda n: "/bin/freehand")
    assert res_ro["ok"] is False and res_ro["returncode"] == 126

    # 6. Out-of-tree supervisor state_dir & project_root calltrace isolation (branch worktree mode!)
    monkeypatch.setenv("RDS_CALLTRACE_DIR", str(proj / "leak_into_project_root"))
    tstore = ts.TranscriptStore(tmp_path / "sessions", swarm_id="sw_1", worker_name="WorkerA", model_tier="frontier", workdir=tmp_path / "wt_a", project_root=proj)
    tstore2 = ts.TranscriptStore(tmp_path / "sessions", swarm_id="sw_1", worker_name="workera", model_tier="frontier", workdir=tmp_path / "wt_b", project_root=proj)
    assert tstore.transcript_path != tstore2.transcript_path
    assert not tstore.state_dir.resolve().is_relative_to(tstore.base_dir.resolve())
    assert not tstore.calltrace_path.resolve().is_relative_to(proj.resolve())

