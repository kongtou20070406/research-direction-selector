"""Tests for v9.9.1 Obelisk 1.0.0-rc.1 alignment, DDD Dual-IR swarm/paper contracts, telemetry error budgets, and VRAM/distribution simulation gates."""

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
RG_SCRIPTS = ROOT / "skills" / "research-gate" / "scripts"
PW_SCRIPTS = ROOT / "skills" / "paper-write" / "scripts"
for _p in (str(SCRIPTS), str(RG_SCRIPTS), str(PW_SCRIPTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import data_shortcut_probe as dsp  # noqa: E402
import formal_check as fc  # noqa: E402
from rds.memory import obelisk as ob  # noqa: E402
import rds_cli  # noqa: E402
from rds.doc import paper_basis as rpc  # noqa: E402
from rds.doc import paper_pack as rpip  # noqa: E402
from rds.compute import swarm_engine as sw  # noqa: E402
from rds.compute import swarm_runner as sw_rt  # noqa: E402
from rds.doc import review_readers as sb  # noqa: E402


def test_obelisk10_no_refresh_cjk_fallback_failures_messages_and_health(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys
) -> None:
    monkeypatch.setattr(ob, "resolve_obelisk_cmd", lambda: ["fake-obelisk"])
    seen_cmds: list[list[str]] = []

    def mock_runner(cmd: list[str], **kw):
        seen_cmds.append(list(cmd))
        if "--version" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="1.0.0-rc.1\n", stderr="")
        if cmd[1:3] == ["config", "session-storage-mode"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="external\n", stderr="")
        if cmd[1:3] == ["remote", "status"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"configured": False, "reachable": False}), stderr="")
        if cmd[1:3] == ["serve", "status"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"running": True, "port": 7432}), stderr="")
        if cmd[1] == "compact":
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"freed_bytes": 4096}), stderr="")
        if cmd[1] == "trace":
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"format": "usf", "exported": True}), stderr="")
        if "--search" in cmd:
            # Simulate SQLite FTS5 false-zero on unsegmented CJK compound
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"hits": []}), stderr="")
        mjs_arg = next(tok for tok in cmd if str(tok).endswith(".mjs"))
        js = Path(mjs_arg).read_text(encoding="utf-8")
        if "INSTR(m.text" in js and "magpie:begin" in js:
            return subprocess.CompletedProcess(
                cmd, 0,
                stdout=json.dumps({
                    "hits": [{"session_id": "s-cjk", "title": "Paper Sharpness", "uuid": "u-cjk", "timestamp": "2026-12-30T01:00:00Z", "source": "antigravity", "snippet": "六轮审稿磨掉锐气"}],
                }),
                stderr="",
            )
        if "includeContent" in js and "memories(" in js:
            return subprocess.CompletedProcess(
                cmd, 0,
                stdout=json.dumps({
                    "project": "demo",
                    "memories": [{"id": "m-1", "path": str(tmp_path), "summary": "English note", "content": "# Full Markdown\nBody", "content_truncated": False}],
                }),
                stderr="",
            )
        if "FROM tool_results tr" in js and "tr.tool_use_id" in js:
            return subprocess.CompletedProcess(
                cmd, 0,
                stdout=json.dumps({
                    "tool_failures": [{"session_id": "s-err", "tool_name": "bash", "source": "omp", "timestamp": "2026-12-30T02:00:00Z", "error_preview": "TimeoutExpired"}],
                    "harness_errors": [{"session_id": "s-h", "harness_kind": "error", "source": "antigravity", "timestamp": "2026-12-30T02:01:00Z", "error_preview": "HTTP 503"}],
                }),
                stderr="",
            )
        if "typeof messages === 'function'" in js:
            return subprocess.CompletedProcess(
                cmd, 0,
                stdout=json.dumps({
                    "rows": [{"uuid": "u-1", "session_id": "s-1", "role": "user", "source": "codex", "timestamp": "2026-12-30T00:00:00Z", "text": "Keep sharp theorem"}],
                }),
                stderr="",
            )
        raise AssertionError(f"Unexpected Obelisk command/script: {cmd}\n{js}")

    # 1. CJK query with --no-refresh & --local triggers SQL INSTR fallback cleanly
    sres = ob.recall_search("锐气", project_path=str(tmp_path), no_refresh=True, local_only=True, runner=mock_runner, retry_backoff_s=0.0)
    assert sres["ok"] is True and sres["fallback"] == "sql_instr" and sres["count"] == 1
    assert "--no-refresh" in seen_cmds[0] and "--local" in seen_cmds[0]

    # 2. Obelisk 1.0 memories(includeContent=True)
    mres = ob.recall_memories("note", project="demo", include_content=True, no_refresh=True, runner=mock_runner, retry_backoff_s=0.0)
    assert mres["ok"] is True and mres["memories"][0]["content"] == "# Full Markdown\nBody"

    # 3. Domain-filtered failures with canonical tool_use_id join
    from rds.memory import telemetry as _tel
    fres = _tel.recall_failures("timeout", project_path=str(tmp_path), domain_only=True, no_refresh=True, runner=mock_runner, retry_backoff_s=0.0)
    assert fres["ok"] is True and fres["count"] == 2 and fres["failures"][0]["tool_name"] == "bash"

    # 4. Bounded 1.0 messages() window
    msg_res = _tel.recall_messages(around="u-1", relation="timeline", before_count=2, after_count=2, no_refresh=True, runner=mock_runner)
    assert msg_res["ok"] is True and msg_res["count"] == 1 and msg_res["messages"][0]["uuid"] == "u-1"
    bad_rel = _tel.recall_messages(around="u-1", relation="invalid_rel", runner=mock_runner)
    assert bad_rel["ok"] is False

    # 5. Runtime 1.0 health, compact & trace
    hl = _tel.inspect_runtime_health(runner=mock_runner)
    assert hl["ok"] is True and hl["version"] == "1.0.0-rc.1" and hl["supports_1_0"] is True and hl["session_storage_mode"] == "external"
    cp = _tel.run_compact(incremental=True, runner=mock_runner)
    assert cp["ok"] is True and cp["parsed"]["freed_bytes"] == 4096
    tr_ok = _tel.run_trace(["export", "s-1", "--format", "usf"], runner=mock_runner)
    assert tr_ok["ok"] is True and tr_ok["parsed"]["exported"] is True
    tr_bad = _tel.run_trace(["unknown-verb"], runner=mock_runner)
    assert tr_bad["ok"] is False


def test_telemetry_error_budget_separates_one_off_noise_from_systemic_recurrence() -> None:
    # Positive: 1-2 session one-offs stay within error budget (do not freeze velocity)
    from rds.memory import telemetry as _tel
    eb_ok = _tel.evaluate_error_budget(
        [{"bucket": "lock_or_permission", "errors": 2, "sessions": 1}, {"bucket": "git_or_pr_conflict", "errors": 2, "sessions": 2}],
        recurrence_min_sessions=3,
        cascade_sessions=0,
        cascade_error_share=0.0,
        board_read_to_post_ratio=2.1,
    )
    assert eb_ok["budget_healthy"] is True
    assert len(eb_ok["systemic_breaches"]) == 0 and len(eb_ok["within_budget_noise"]) == 2

    # Negative: >=3 session recurrence, >=50% retry cascades, or >5.0 star-board ratio breaches budget
    eb_bad = _tel.evaluate_error_budget(
        [{"bucket": "timeout_or_hang", "errors": 48, "sessions": 7}, {"bucket": "lock_or_permission", "errors": 1, "sessions": 1}],
        recurrence_min_sessions=3,
        cascade_sessions=4,
        cascade_error_share=0.82,
        board_read_to_post_ratio=6.47,
    )
    assert eb_bad["budget_healthy"] is False
    assert eb_bad["systemic_breaches"][0]["bucket"] == "timeout_or_hang"
    assert any("CONWAY_STAR_BOARD_CHATTER" in a for a in eb_bad["slo_alerts"])
    assert any("RETRY_CASCADE_CONCENTRATION" in a for a in eb_bad["slo_alerts"])


def test_ddd_value_stream_swarm_ir_contract_and_write_scope_collision_guard(tmp_path: Path) -> None:
    subprocess.run(["git", "init", str(tmp_path)], check=True, capture_output=True)
    (tmp_path / "README.md").write_text("# Demo\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(tmp_path), "-c", "user.name=T", "-c", "user.email=t@e", "commit", "-m", "init"],
        check=True, capture_output=True,
    )

    init = sw.swarm_init(
        title="Dual-IR Compiler Refactor",
        project_root=tmp_path,
        workspace_mode="inherit",
        ir_contract="specs/dual_ir_schema.json",
    )
    assert init["ok"] is True and init["ir_contract"] == "specs/dual_ir_schema.json"
    sid = init["swarm_id"]

    # Spawn worker 1 with fake PID (stays in active state) owning `src/frontend/*`
    w1 = sw.swarm_add(
        sid, name="vs-frontend", brief="Build frontend AST lowering", write=True,
        write_scope=["src/frontend/*"], project_root=tmp_path,
        spawn_fn=lambda **kw: 999991, pid_alive_fn=lambda pid: True,
    )
    assert w1["ok"] is True
    w1_proj = next(w for w in w1["workers"] if w["worker_name"] == "vs-frontend")
    assert w1_proj["ir_contract"] == "specs/dual_ir_schema.json"
    assert w1_proj["owned_paths"] == ["src/frontend/*"]

    # Disjoint write_scope in inherit mode succeeds
    w2 = sw.swarm_add(
        sid, name="vs-backend", brief="Build backend memory schedule", write=True,
        write_scope=["src/backend/*"], project_root=tmp_path,
        spawn_fn=lambda **kw: 999992, pid_alive_fn=lambda pid: True,
    )
    assert w2["ok"] is True

    # Negative: overlapping write_scope in inherit mode is deterministically rejected
    w_collide = sw.swarm_add(
        sid, name="vs-collider", brief="Touch frontend file", write=True,
        write_scope=["src/frontend/parser.py"], project_root=tmp_path,
        spawn_fn=lambda **kw: 999993, pid_alive_fn=lambda pid: True,
    )
    assert w_collide["ok"] is False and w_collide["error_code"] == "WRITE_SCOPE_CONFLICT"

    # Prompt assembly includes Anti-Conway IR contract, single-writer scope, and Obelisk 1.0 --no-refresh
    prompt = sw_rt.build_worker_prompt(
        swarm={"title": "Dual-IR", "swarm_id": sid, "project_root": str(tmp_path), "ir_contract": "specs/dual_ir_schema.json"},
        worker={"worker_name": "vs-frontend", "wave": 1, "workspace_mode": "inherit", "workdir": str(tmp_path), "brief": "Lower AST", "ir_contract": "specs/dual_ir_schema.json", "owned_paths_json": '["src/frontend/*"]'},
        parent_rows=[], tombstones=[], pending_mentions=[],
    )
    assert "Anti-Shadow-IR Mandate" in prompt and "specs/dual_ir_schema.json" in prompt
    assert "src/frontend/*" in prompt and "--no-refresh" in prompt


def test_semantic_ir_pack_and_per_basis_review_error_budget(tmp_path: Path, capsys) -> None:
    (tmp_path / "GOAL.md").write_text("# Unify causal equilibrium depth and sample complexity\n", encoding="utf-8")
    (tmp_path / "program.json").write_text(
        json.dumps({"propositions": [{"id": "P1", "status": "confirmed", "title": "Sharp cascade gain separation", "key_trick": "4-line Hilbert variance identity", "scope": "Standing Setup"}]}),
        encoding="utf-8",
    )
    (tmp_path / "RESULTS.json").write_text(
        json.dumps({"ablations": {"control_a": {"name": "AuxLoss", "ci95": [-0.04, 0.03]}}}),
        encoding="utf-8",
    )
    pdir = tmp_path / "paper"
    pdir.mkdir()
    rpc.compile_paper_basis(pdir, thesis="Two coordinates separate dynamics and capacity", foil="Joint contraction kills memory", running_example="Two-tap vs three-tap Toeplitz")

    # `rds paper pack` generates self-contained <=120L Semantic IR Pack
    rc = rds_cli.main(["paper", "pack", str(pdir), "--json"])
    pack = json.loads(capsys.readouterr().out)
    assert rc == 0 and pack["ok"] is True and Path(pack["pack_path"]).is_file()
    assert "4-line Hilbert variance identity" in pack["markdown"]
    assert "AuxLoss" in pack["markdown"]
    assert len(pack["markdown"].splitlines()) <= 120

    # 2-round self-review budget: rounds 1 & 2 pass; round 3 on UNCHANGED basis breaches budget
    r1 = rpc.record_critique_pass(pdir, mode="review", manuscript_sha="sha_r1")
    r2 = rpc.record_critique_pass(pdir, mode="review", manuscript_sha="sha_r2")
    assert r1["review_budget"]["exceeded"] is False and r2["review_budget"]["exceeded"] is False
    r3 = rpc.record_critique_pass(pdir, mode="review", manuscript_sha="sha_r3")
    assert r3["review_budget"]["exceeded"] is True and "REVIEW-ERROR-BUDGET-EXCEEDED" in r3["advice"]

    # v8 I3: rephrasing thesis alone does NOT reset the evidence_sha256-keyed 2-round budget
    from rds.doc import paper_basis as _pb
    rephrased = rpc.compile_paper_basis(pdir, thesis="Rephrased prose only without new theorem evidence")
    rb_same = _pb.evaluate_review_error_budget(pdir, rephrased)
    assert rb_same["rounds_used"] == 2 and rb_same["exceeded"] is False

    # Elevating underlying theorem evidence (program.json) changes evidence_sha256 and resets the budget cleanly
    (tmp_path / "program.json").write_text(
        json.dumps({"propositions": [
            {"id": "P1", "status": "confirmed", "title": "Sharp cascade gain separation", "key_trick": "4-line Hilbert variance identity"},
            {"id": "P2", "status": "confirmed", "title": "Non-resonant Toeplitz theorem", "key_trick": "spectral radius bound"},
        ]}),
        encoding="utf-8",
    )
    new_basis = rpc.compile_paper_basis(pdir, thesis="Elevated general non-resonant Toeplitz theorem")
    rb_after = _pb.evaluate_review_error_budget(pdir, new_basis)
    assert rb_after["rounds_used"] == 0 and rb_after["exceeded"] is False

    # Dynamic COLT venue cue works in section_brief
    b_colt = sb.build_brief("intro", venue="colt2027")
    assert "COLT/STOC/FOCS" in b_colt["venue_cue"]


def test_vram_vs_time_objective_toggle_natural_fill_and_probe_ergonomics(tmp_path: Path, capsys) -> None:
    # 1. Negative: unbudgeted VRAM OOM blocked before GPU launch
    oom = fc.evaluate_efficiency_gate(
        smoke_step_ms=2.0, floor_step_ms=1.0, est_total_min=45.0,
        objective="vram", peak_vram_gb=27.5, vram_cap_gb=24.0,
    )
    assert oom["ok"] is False and oom["action"] == "vram_oom_blocked"

    # 2. Positive: --objective vram permits activation-rematerialization latency trade-off (3.8x <= 4.5x)
    vram_ok = fc.evaluate_efficiency_gate(
        smoke_step_ms=3.8, floor_step_ms=1.0, est_total_min=45.0,
        objective="vram", peak_vram_gb=18.0, vram_cap_gb=24.0,
    )
    assert vram_ok["ok"] is True and vram_ok["action"] == "pass_vram_tradeoff"

    # 3. Negative: --disable-vram-tradeoff (or --objective time) enforces strict 3.0x latency cap
    vram_off = fc.evaluate_efficiency_gate(
        smoke_step_ms=3.8, floor_step_ms=1.0, est_total_min=45.0,
        objective="vram", peak_vram_gb=18.0, vram_cap_gb=24.0, disable_vram_tradeoff=True,
    )
    assert vram_off["ok"] is False and vram_off["action"] == "optimize_before_run"

    # 4. Negative: --data-fill fake_zero fails under --strict
    rep_fake = fc.run_formal_gate(
        smoke_step_ms=2.0, floor_step_ms=1.0, est_total_min=30.0, data_fill="fake_zero", strict=True,
    )
    assert rep_fake["ok"] is False and any("FAKETENSOR_NON_NATURAL_FILL" in e for e in rep_fake["errors"])

    # 5. Ergonomic CLI aliases on `rds efficiency` and `rds probe <dir> --json`
    rc_eff = rds_cli.main([
        "efficiency", "--gpu", "a100", "--smoke-step-ms", "2.2", "--floor-step-ms", "1.0",
        "--est-total-min", "30", "--objective", "balanced", "--peak-vram-gb", "3.0", "--vram-cap-gb", "24.0", "--json",
    ])
    eff_out = json.loads(capsys.readouterr().out)
    assert rc_eff == 0 and eff_out["ok"] is True and any("<20%" in w for w in eff_out["warnings"])

    (tmp_path / "ledger").mkdir()
    (tmp_path / "ledger" / "experiments.jsonl").write_text(
        json.dumps({"id": "r1", "family": "F", "metric": 0.80}) + "\n"
        + json.dumps({"id": "r2", "family": "F", "metric": 0.85}) + "\n",
        encoding="utf-8",
    )
    rc_prb = dsp.main([str(tmp_path), "--json"])
    prb_out = json.loads(capsys.readouterr().out)
    assert rc_prb == 0 and prb_out["ok"] is True and "stall" in prb_out
