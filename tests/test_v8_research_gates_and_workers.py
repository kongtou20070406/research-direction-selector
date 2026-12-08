"""Positive & negative mutation tests for RDS v8 formal checks, program/shortcut/knowledge, dispatch, and pi_flow."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (str(ROOT / "skills" / "research-gate" / "scripts"), str(ROOT / "scripts"), str(ROOT / "extras" / "ops")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import accept_worker_deliverable as awd  # noqa: E402
import data_shortcut_probe  # noqa: E402
import dispatch_gpt  # noqa: E402
import doctor  # noqa: E402
import formal_check  # noqa: E402
import knowledge  # noqa: E402
import pi_flow  # noqa: E402
import program  # noqa: E402
import program_board  # noqa: E402
import rds_migrate  # noqa: E402
import rds_resources  # noqa: E402
import rds_status  # noqa: E402
import sessions  # noqa: E402
import symbolic_checks  # noqa: E402
import torch_guard  # noqa: E402


def test_symbolic_lean_scanner_ignores_comments_and_catches_real_bypass(tmp_path):
    clean = tmp_path / "clean.lean"
    clean.write_text(
        '-- sorry in line comment\n'
        '/- nested /- sorry axiom native_decide -/ still comment -/\n'
        'def msg : String := "sorry admit axiom"\n'
        'theorem ok : True := trivial\n',
        encoding="utf-8",
    )
    assert symbolic_checks.scan_lean_file(clean) == []

    dirty = tmp_path / "dirty.lean"
    dirty.write_text("axiom fake : False\ntheorem bad : True := by sorry\n", encoding="utf-8")
    hits = symbolic_checks.scan_lean_file(dirty)
    assert {h["token"] for h in hits} == {"axiom", "sorry"}

    # solve mode warns on sorry but still blocks axiom; paper mode blocks both
    solve_rep = formal_check.run_formal_gate(mode="solve", lean_files=[dirty])
    assert solve_rep["ok"] is False and any("axiom" in e for e in solve_rep["errors"])

    sorry_only = tmp_path / "sorry_only.lean"
    sorry_only.write_text("theorem wip : True := by sorry\n", encoding="utf-8")
    assert formal_check.run_formal_gate(mode="solve", lean_files=[sorry_only])["ok"] is True
    assert formal_check.run_formal_gate(mode="paper", lean_files=[sorry_only])["ok"] is False


def test_torch_guard_parity_anti_zero_causal_blindness_and_zero_residual():
    torch = pytest.importorskip("torch")
    x = torch.randn(4, 8)
    ref = lambda t: t * 2.0 + 1.0
    cand_ok = lambda t: (t + 0.5) * 2.0
    cand_bad = lambda t: t * 2.1 + 1.0
    zero_fn = lambda t: t * 0.0

    assert torch_guard.check_parity(ref, cand_ok, (x,))["ok"] is True
    assert torch_guard.check_parity(ref, cand_bad, (x,))["ok"] is False
    # Anti-zero guard rejects degenerate all-zero outputs (X-010)
    z_res = torch_guard.check_parity(zero_fn, zero_fn, (x,), check_backward=False)
    assert z_res["ok"] is False and any("near-zero" in e for e in z_res["errors"])

    # Causal blindness: causal prefix passes, future-leaking conv fails
    s = torch.randn(2, 4)
    a = torch.randn(2, 5, 3)
    causal_fn = lambda st, act: torch.cumsum(act, dim=1)
    leaky_fn = lambda st, act: act + torch.roll(act, shifts=-1, dims=1)
    assert torch_guard.check_causal_blindness(causal_fn, s, a)["ok"] is True
    assert torch_guard.check_causal_blindness(leaky_fn, s, a)["ok"] is False

    # Zero-residual fixed point: g(c, e) - g(c, 0) passes, raw g(c, e) with bias fails
    c = torch.randn(3, 4)
    good_step = lambda ctx, err: torch.tanh(ctx + err) - torch.tanh(ctx)
    bad_step = lambda ctx, err: torch.tanh(ctx + err) + 0.5
    assert torch_guard.check_zero_residual_fixed_point(good_step, c)["ok"] is True
    assert torch_guard.check_zero_residual_fixed_point(bad_step, c)["ok"] is False


def test_program_dag_handoff_tamper_shortcut_stall_and_knowledge(tmp_path):
    prog = tmp_path / "program.json"
    prog.write_text(json.dumps({
        "north_star": "Minimize rollout error",
        "propositions": [
            {"id": "P1", "title": "Base", "status": "proved", "evidence": ["card/001"]},
            {"id": "P2", "title": "Next", "status": "active", "depends_on": ["P1"]},
        ],
    }), encoding="utf-8")
    assert program.check_program(prog)["ok"] is True

    # Cycle mutation must fail
    prog.write_text(json.dumps({
        "north_star": "Cycle",
        "propositions": [
            {"id": "A", "status": "active", "depends_on": ["B"]},
            {"id": "B", "status": "active", "depends_on": ["A"]},
        ],
    }), encoding="utf-8")
    assert any("cycle" in e for e in program.check_program(prog)["errors"])

    # SHA-256 handoff freeze & tamper detection
    art = tmp_path / "results.json"
    art.write_text('{"mse": 0.09}\n', encoding="utf-8")
    plan = tmp_path / "PLAN.json"
    plan.write_text(json.dumps({"files": ["results.json"]}), encoding="utf-8")
    frozen = tmp_path / "PLAN.frozen.json"
    assert program.freeze_handoff(plan, frozen)["ok"] is True
    assert program.verify_handoff(frozen)["ok"] is True
    art.write_text('{"mse": 0.01}\n', encoding="utf-8")  # tamper!
    assert program.verify_handoff(frozen)["ok"] is False

    # Tuning stall detection
    rows = [{"id": f"r{i}", "family": "ours", "metric": 0.800 + i * 0.0005} for i in range(4)]
    assert data_shortcut_probe.check_stall_history(rows)["flagged"] is True

    # Knowledge registry check/add/search
    kfile = tmp_path / "kb.jsonl"
    e1 = knowledge.add_entry(kfile, kind="dead_end", statement="Linear kernel fails on nonlinear rollout", scope="wm", evidence=["card/001"])
    assert e1["id"] == "K-001"
    assert knowledge.check(knowledge.load(kfile)) == []
    assert len(knowledge.search([kfile], "nonlinear rollout")) == 1


def test_sessions_status_dispatch_and_pi_flow_inject_taste(tmp_path):
    # Parallel session scope conflict detection
    assert sessions.claim(tmp_path, "s1", scopes=["src/a.py"], gpu="gpu0")["ok"] is True
    conflict = sessions.claim(tmp_path, "s2", scopes=["src/a.py"], gpu="gpu0")
    assert conflict["ok"] is False and len(conflict["conflicts"]) == 2
    assert sessions.release(tmp_path, "s1")["released"] is True

    # 3-file surface status pulse
    (tmp_path / "GOAL.md").write_text("Beat 0-step baseline by >=10%.\n", encoding="utf-8")
    (tmp_path / "BELIEFS.md").write_text("- 当前主攻：检验零残差对消\n", encoding="utf-8")
    st = rds_status.collect_status(tmp_path)
    assert "零残差对消" in st["surface"]["beliefs"]

    # Dispatch worker & pi_flow both inject primary-source Scientific Taste into prompts
    captured_prompts: list[str] = []

    def fake_pi_runner(cmd, **kw):
        captured_prompts.append(kw.get("input") or " ".join(str(c) for c in cmd))
        ev = json.dumps({"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": "Audit finding: checked."}]}})
        return subprocess.CompletedProcess(cmd, 0, stdout=ev + "\n", stderr="")

    target = tmp_path / "mod.py"
    target.write_text("def f(x): return x\n", encoding="utf-8")
    res = pi_flow.flow_map([target], prompt="Audit mod.py", out_dir=tmp_path / "map_out", runner=fake_pi_runner)
    assert res["ok"] is True
    assert any("David Hilbert" in p or "Feynman" in p for p in captured_prompts)


def test_four_state_calibration_run_spec_and_live_goal_split(tmp_path):
    # 1. Four-state calibration separates unproven from falsified (no Type II false rejection)
    pending = program.calibrate_result(met_pass_line=True, causal_probe_ran=False, baseline_compared=True)
    assert pending["status"] == "unproven" and pending["positive_signal"] is True
    assert pending["control_action"] == "run_minimal_diagnostic_probe"
    assert "causal_attribution_probe" in pending["missing_diagnostics"]

    underpow = program.calibrate_result(met_pass_line=False, hit_falsify_line=True, ci_crosses_zero=True)
    assert underpow["status"] == "unproven" and underpow["unproven_reason"] == "underpowered"

    confirmed = program.calibrate_result(met_pass_line=True, causal_probe_ran=True, baseline_compared=True)
    assert confirmed["status"] == "confirmed" and confirmed["claim_ceiling"] == "full_causal_claim"

    falsified = program.calibrate_result(met_pass_line=False, hit_falsify_line=True, ci_crosses_zero=False)
    assert falsified["status"] == "falsified" and falsified["control_action"] == "prune_and_split_alternative"

    ood = program.calibrate_result(met_pass_line=False, in_target_domain=False)
    assert ood["status"] == "out_of_domain" and ood["control_action"] == "switch_benchmark_or_boundary"

    # 2. Versioned dict north_star + legacy partial compatibility + clean board render
    prog_p = tmp_path / "program.json"
    prog_p.write_text(json.dumps({
        "north_star": {"current": "S@2", "versions": [{"id": "S@2", "statement": "Unified recurrent reasoning"}]},
        "propositions": [
            {"id": "W1", "statement": "Extrapolate", "status": "proved", "evidence": ["run/1"]},
            {"id": "W2", "statement": "Pending probe", "status": "partial"},
            {"id": "W3", "statement": "Next leaf", "status": "open", "depends_on": ["W1"]},
        ],
    }), encoding="utf-8")
    chk = program.check_program(prog_p)
    assert chk["ok"] is True and len(chk["warnings"]) == 2
    roll = program.rollup_propositions(program.load(prog_p))
    assert roll["counts"]["confirmed"] == 1 and roll["counts"]["unproven"] == 1 and "W3" in roll["ready_leaves"]
    board = program_board.build(prog_p)
    assert "S@2: Unified recurrent reasoning" in board and "UNPROVEN" in board and "{'current'" not in board

    # 3. Atomic run_spec sealing & tamper rejection (replaces manual markdown cards)
    run_dir = tmp_path / "run1"
    sealed = program.seal_run_spec(
        run_dir, run_id="r1", proposition="W3", pass_line="r2>=0.90", falsify_line="r2<0.75", repo_root=tmp_path
    )
    assert sealed["ok"] is True and program.verify_run_spec(run_dir)["ok"] is True
    spec_f = run_dir / "run_spec.sealed.json"
    spec_f.write_text(spec_f.read_text(encoding="utf-8").replace("0.90", "0.50"), encoding="utf-8")
    assert program.verify_run_spec(run_dir)["ok"] is False

    # 4. Live GOAL.md split via pi_flow.flow_split (mock runner returns structured leaves)
    goal_md = tmp_path / "GOAL.md"
    goal_md.write_text("# North Star\nBuild a time-homogeneous recurrent reasoning kernel.\n", encoding="utf-8")

    def fake_split_runner(cmd, **kw):
        text = json.dumps({
            "parent": None,
            "leaves": [{"id": "L1", "statement": "Zero-residual check", "depends_on": [], "status": "open", "error_regime": "depth_limited", "minimal_falsifier": "5-min CPU probe"}],
        })
        ev = json.dumps({"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}})
        return subprocess.CompletedProcess(cmd, 0, stdout=ev + "\n", stderr="")

    sp = program.split_goal_or_proposition(goal_md, out_dir=tmp_path / "split_out", execute_pi=True, runner=fake_split_runner)
    assert sp["ok"] is True and sp["mode"] == "pi_flow"
    assert sp["proposal"]["leaves"][0]["id"] == "L1"
    assert (tmp_path / "split_out" / "split_proposal.json").is_file()


def test_proofline_3x_efficiency_gate_and_formal_check_integration():
    # Short run (<15 min) passes even when >3x floor (anti-over-optimization)
    short = formal_check.evaluate_efficiency_gate(smoke_step_ms=25.0, floor_step_ms=2.0, est_total_min=5.0)
    assert short["ok"] is True and short["action"] == "pass_short_run"

    # Long run <=3x floor passes
    fast = formal_check.evaluate_efficiency_gate(smoke_step_ms=5.5, floor_step_ms=2.0, est_total_min=45.0)
    assert fast["ok"] is True and fast["action"] == "pass_efficient" and fast["ratio"] == 2.75

    # Long run >3x floor blocks and surfaces tiered ROI recommendations
    slow = formal_check.evaluate_efficiency_gate(
        smoke_step_ms=20.0, floor_step_ms=2.0, est_total_min=60.0, eager_step_ms=5.0, host_sync_ops=2
    )
    assert slow["ok"] is False and slow["action"] == "optimize_before_run" and slow["ratio"] == 10.0
    assert any("host_sync" in r for r in slow["recommendations"])

    # External simulator bottleneck exemption passes transparently
    ext = formal_check.evaluate_efficiency_gate(
        smoke_step_ms=20.0, floor_step_ms=2.0, est_total_min=60.0, external_bottleneck="CPU physics simulator 85%"
    )
    assert ext["ok"] is True and ext["action"] == "pass_external_bottleneck"

    # End-to-end formal_check run_formal_gate blocks slow long run
    rep = formal_check.run_formal_gate(mode="solve", smoke_step_ms=18.0, floor_step_ms=3.0, est_total_min=40.0)
    assert rep["ok"] is False and any("Efficiency gate blocked" in e for e in rep["errors"])

    # End-to-end torch_guard smoke extracts STEP_MS automatically
    smoke_script = Path(__file__).resolve().parent / "_tmp_smoke_probe.py"
    try:
        smoke_script.write_text(
            "import argparse, json\nfrom pathlib import Path\n"
            "ap = argparse.ArgumentParser()\nap.add_argument('--smoke', action='store_true')\n"
            "ap.add_argument('--out-dir', type=Path, required=True)\nargs = ap.parse_args()\n"
            "print('STEP_MS=14.25')\n(args.out_dir / 'ok.json').write_text(json.dumps({'ok': True}), encoding='utf-8')\n",
            encoding="utf-8",
        )
        sres = torch_guard.run_isolated_smoke(smoke_script.relative_to(ROOT), repo_root=ROOT, expect_json=True)
        assert sres["ok"] is True and sres["step_ms"] == pytest.approx(14.25)
    finally:
        smoke_script.unlink(missing_ok=True)


def test_doctor_retro_status_stall_and_legacy_project_migration(tmp_path):
    # Create a synthetic legacy project with old statuses, GOAL gate clutter, cards/, stale patch, and stall ledger
    (tmp_path / ".agents" / "patches").mkdir(parents=True)
    (tmp_path / "cards").mkdir()
    (tmp_path / "ledger").mkdir()
    (tmp_path / "GOAL.md").write_text("# Goal\nPure goal.\n- C0 硬门槛: must pass card_gate.\n", encoding="utf-8")
    (tmp_path / "cards" / "001_old.md").write_text("# Card 001\n", encoding="utf-8")
    (tmp_path / ".agents" / "patches" / "old_patch.py").write_text(
        '# @rds-patch project=demo id=old date=2025-01-01 reason="old" promote_if=">=2"\n', encoding="utf-8"
    )
    (tmp_path / "program.json").write_text(json.dumps({
        "schema": "research-program/v1",
        "north_star": "Test goal",
        "propositions": [
            {"id": "P1", "statement": "Done item", "status": "proved", "evidence": ["card/001"]},
            {"id": "P2", "statement": "Half tested", "status": "partial"},
        ],
    }), encoding="utf-8")
    (tmp_path / "ledger" / "experiments.jsonl").write_text(
        "\n".join(json.dumps({"id": f"r{i}", "family": "modelA", "metric": 0.500 + i * 0.0005}) for i in range(4)) + "\n",
        encoding="utf-8",
    )

    # 1. rds status detects stall, legacy statuses, and GOAL gate advisory
    st = rds_status.collect_status(tmp_path)
    assert st["stall"] and st["stall"]["flagged"] is True
    assert "rds program split" in st["next_cmd"]
    assert any("legacy status" in a for a in st["advisories"])
    assert any("GOAL.md" in a for a in st["advisories"])

    # 2. doctor --retro catches legacy status, stale >30d patch, GOAL clutter, legacy cards, and stall
    retro_rows = dict((k, (s, d)) for k, s, d in doctor.run_project_retro(tmp_path))
    assert retro_rows["program"][0] == "WARN" and "legacy status" in retro_rows["program"][1]
    assert retro_rows["patches"][0] == "WARN" and "old_patch.py" in retro_rows["patches"][1]
    assert retro_rows["goal"][0] == "WARN"
    assert retro_rows["records"][0] == "WARN"
    assert retro_rows["stall"][0] == "WARN"

    # 3. rds migrate --report-json inspects read-only, then --apply upgrades safely without touching GOAL.md or cards/
    goal_before = (tmp_path / "GOAL.md").read_text(encoding="utf-8")
    plan = rds_migrate.inspect_project(tmp_path)
    assert plan["ok"] is True and plan["needs_apply"] is True and len(plan["legacy_statuses"]) == 2
    assert len(plan["goal_gate_lines"]) == 1

    applied = rds_migrate.apply_migration(tmp_path)
    assert applied["ok"] is True and applied["migrated_propositions"] == 2
    assert applied["goal_touched"] is False and (tmp_path / "GOAL.md").read_text(encoding="utf-8") == goal_before
    assert (tmp_path / "cards" / "001_old.md").is_file()
    assert Path(applied["backup_dir"]).is_dir()

    migrated_prog = json.loads((tmp_path / "program.json").read_text(encoding="utf-8"))
    by_id = {p["id"]: p for p in migrated_prog["propositions"]}
    assert by_id["P1"]["status"] == "confirmed"
    assert by_id["P2"]["status"] == "unproven" and by_id["P2"]["unproven_reason"] == "legacy_partial"
    brief = json.loads((tmp_path / ".agents" / "brief.json").read_text(encoding="utf-8"))
    assert brief["rds_schema"] == "v8.1" and brief["experiment_record"] == "run_spec" and brief["efficiency_gate"]["max_floor_ratio"] == 3.0


def test_windows_vram_guard_fraction_and_static_ast_check(tmp_path):
    # Safe fraction respects both 0.50 ceiling and >=6 GB desktop headroom
    assert torch_guard.compute_safe_vram_fraction(32.0) == 0.5
    assert torch_guard.compute_safe_vram_fraction(10.0, max_fraction=0.50, min_free_gb=6.0) == pytest.approx(0.4)
    assert torch_guard.compute_safe_vram_fraction(8.0, max_fraction=0.50, min_free_gb=6.0) == pytest.approx(0.25)

    # Static check catches unguarded CUDA script and accepts guarded or CPU-only scripts
    bad_cuda = tmp_path / "train_unguarded.py"
    bad_cuda.write_text("import torch\nx = torch.randn(4).cuda()\n", encoding="utf-8")
    res_bad = torch_guard.check_local_vram_guard(bad_cuda)
    assert res_bad["ok"] is False and any("set_per_process_memory_fraction" in e for e in res_bad["errors"])

    good_cuda = tmp_path / "train_guarded.py"
    good_cuda.write_text(
        "import torch\ntorch.cuda.set_per_process_memory_fraction(0.50)\nx = torch.randn(4).cuda()\n",
        encoding="utf-8",
    )
    assert torch_guard.check_local_vram_guard(good_cuda)["ok"] is True

    cpu_only = tmp_path / "cpu_probe.py"
    cpu_only.write_text("import torch\nx = torch.randn(4)\n", encoding="utf-8")
    assert torch_guard.check_local_vram_guard(cpu_only)["ok"] is True
    assert torch_guard.check_local_resource_guard(cpu_only)["cpu_guarded"] is False

    # Cross-device auto-probe guard calculations (4-core laptop, 32-core Windows workstation, Linux server)
    laptop = rds_resources.compute_resource_guard({"os": "windows", "cpu_logical": 4, "ram_total_gb": 16.0, "gpu": {"name": "none", "vram_gb": 0.0}})
    assert laptop["max_cpu_threads"] == 2 and laptop["min_free_ram_gb"] == 4.0

    win_ws = rds_resources.compute_resource_guard({"os": "windows", "cpu_logical": 24, "ram_total_gb": 64.0, "gpu": {"name": "GPU", "vram_gb": 32.0}})
    assert win_ws["max_cpu_threads"] == 12 and win_ws["vram_fraction"] == 0.5 and win_ws["wddm_protection"] is True
    assert win_ws["env_overrides"]["OMP_NUM_THREADS"] == "12"

    small_win_gpu = rds_resources.compute_resource_guard({"os": "windows", "cpu_logical": 8, "ram_total_gb": 16.0, "gpu": {"name": "GPU", "vram_gb": 10.0}})
    assert small_win_gpu["max_cpu_threads"] == 4 and small_win_gpu["vram_fraction"] == pytest.approx(0.4)

    # Optional HoloCadence-1D cadence_audit stays strictly advisory even at high score (anti-Goodhart)
    sys.path.insert(0, str(ROOT / "skills" / "paper-write" / "scripts"))
    import cadence_audit  # noqa: E402

    summ = cadence_audit.summarize_cadence_payload({
        "routed_ai_prob": 0.96,
        "paragraphs": [
            {"index": 1, "para_fused_nonhuman_prob": 0.12, "preview": "Human intro."},
            {"index": 2, "para_fused_nonhuman_prob": 0.94, "preview": "Uniform cadence paragraph."},
        ],
        "switch_points": {"multi_peak_nms": [5, 19]},
    }, top_k=1)
    assert summ["ok"] is True and summ["advisory_only"] is True
    assert summ["document_ai_prob"] == 0.96 and summ["top_paragraphs"][0]["paragraph"] == 2 and summ["switch_points"] == [5, 19]
