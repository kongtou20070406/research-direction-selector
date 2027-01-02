"""Unit, counterfactual, and CLI tests for post-human schedule rejection and multi-agent critical-path concurrency."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
SCRIPTS = ROOT / "scripts"
TESTS = ROOT / "tests"
for _p in (SCRIPTS, TESTS):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import rds_cli  # noqa: E402
from rds.doc import paper_basis as rpc  # noqa: E402
from rds.solve import audit as rra  # noqa: E402
from rds.solve import supervisor as rsv  # noqa: E402
import test_doc_hygiene  # noqa: E402


def test_human_schedule_deferral_rejected_on_zero_gpu_in_en_and_zh() -> None:
    excuses = (
        ("Ship Phase 1 MVP patch now and defer full dual-IR refactor to Phase 2 next week", ""),
        ("Keep narrow caveat", "Full formalization requires too much engineering effort for Sprint 1"),
        ("先打过渡补丁，完整 C++ 内核改码工程量太大，分两期推进留作二期", ""),
        ("按人类工期排期，第一周先做简化版，下周再补一般性定理", ""),
    )
    for summary, rationale in excuses:
        res = rra.evaluate_decision(
            summary,
            chosen_kind="patch_flag",
            rationale=rationale,
            gpu_minutes=0.0,
            cpu_probe_minutes=30.0,
            falsification_line="pytest -q",
        )
        assert res["quality_ok"] is False, f"expected rejection for: {summary} | {rationale}"
        assert res["verdict"] == "REJECT_POOR_DECISION"
        assert any("HUMAN_SCHEDULE_DEFERRAL" in e for e in res["quality_errors"])
        assert "rds swarm --harness auto" in res["recommended_action"]

    # Counterfactual 1: Genuine physical GPU budget (>=15m GPU) escalates to Pareto fork cleanly
    gpu_fork = rra.evaluate_decision(
        "Run 3-hour multi-seed FP32 training on 5090 vs 20-min small proxy",
        chosen_kind="gpu_training",
        gpu_minutes=180.0,
        falsification_line="val loss < 1.25",
    )
    assert gpu_fork["quality_ok"] is True and gpu_fork["verdict"] == "ESCALATE_PARETO_FORK"

    # Counterfactual 2: Explicit hard submission deadline freeze (`--deadline`) permits honest scope freeze
    frozen = rra.evaluate_decision(
        "Freeze method for camera-ready and defer extension to future work",
        chosen_kind="narrow_caveat",
        deadline_freeze=True,
        falsification_line="compile ok",
    )
    assert frozen["quality_ok"] is True and frozen["verdict"] == "AUTONOMOUS_EXECUTE"

    # Counterfactual 3: Exhausted 90m search where no elevation exists remains a valid scientific boundary
    exhausted = rra.evaluate_decision(
        "State honest single-home boundary when no cheap elevation exists (90m search exhausted)",
        chosen_kind="narrow_caveat",
        elevation_available=False,
        cpu_probe_minutes=90.0,
        falsification_line="boundary verified",
    )
    assert exhausted["quality_ok"] is True and exhausted["verdict"] == "AUTONOMOUS_EXECUTE"

    # Counterfactual 4: Benign domain terms ("Week 1..4", "Month 2", "Phase 1 clinical", "defer to sorry") never false-positive
    benign_domain_tasks = (
        "Evaluate Week 1 to Week 4 electricity load-forecasting splits",
        "Verify Month 2 seasonality residual on M4 benchmark",
        "Compare Phase 1 and Phase 2 clinical trial cohorts",
        "对比第一周与第二周电网负荷预测分布漂移",
        "Defer helper lemma L3 to sorry during exploratory solve probe",
    )
    for task in benign_domain_tasks:
        ok_res = rra.evaluate_decision(task, chosen_kind="cpu_probe", falsification_line="metrics verified")
        assert ok_res["quality_ok"] is True, f"false positive on benign domain task: {task}"
        assert ok_res["verdict"] == "AUTONOMOUS_EXECUTE"


def test_multi_agent_critical_path_span_dominates_serial_excuses() -> None:
    # 1. A 60-minute serial task across 6 independent subtasks has a 10-minute parallel critical path -> blocks lazy caveat!
    lazy_serial = rra.evaluate_decision(
        "Add narrow prose caveat instead of verifying all 6 mixer families",
        chosen_kind="narrow_caveat",
        elevation_available=False,
        gpu_minutes=0.0,
        cpu_probe_minutes=60.0,
        subtasks=6,
        falsification_line="pytest -q",
    )
    assert lazy_serial["quality_ok"] is False
    assert any("DOMINATED_BY_ELEVATION" in e for e in lazy_serial["quality_errors"])
    assert lazy_serial["parallel_plan"]["effective_workers"] == 6
    assert lazy_serial["parallel_plan"]["critical_path_minutes"] == 10.0

    # 2. Unprobed 48-minute serial check across 4 subtasks -> critical path 12m <= 15m -> PROBE_FIRST_THEN_DECIDE via swarm!
    unprobed_parallel = rra.evaluate_decision(
        "Test 4 boundary regimes across synthetic operators",
        chosen_kind="cpu_probe",
        cpu_probe_minutes=48.0,
        subtasks=4,
        probed_yet=False,
        falsification_line="0 counterexamples",
    )
    assert unprobed_parallel["quality_ok"] is True
    assert unprobed_parallel["verdict"] == "PROBE_FIRST_THEN_DECIDE"
    assert unprobed_parallel["parallel_plan"]["critical_path_minutes"] == 12.0
    assert "4 concurrent workers" in unprobed_parallel["recommended_action"]

    # 3. Single-worker 45m 0-GPU refactor executes autonomously AND recommends multi-agent fan-out
    auto_fan = rra.evaluate_decision(
        "Unify 4 compiler passes under single Canonical IR",
        chosen_kind="refactor",
        cpu_probe_minutes=45.0,
        parallel_workers=1,
        falsification_line="pytest -q",
    )
    assert auto_fan["quality_ok"] is True and auto_fan["verdict"] == "AUTONOMOUS_EXECUTE"
    assert auto_fan["parallel_plan"]["recommend_swarm_fanout"] is True
    assert auto_fan["parallel_plan"]["suggested_workers"] >= 2
    assert auto_fan["parallel_plan"]["projected_span_minutes"] < 45.0

    # 4. Work-Span / Brent's theorem: 2 subtasks with 8 requested workers cap effective_workers at 2; straggler max(t_i) sets floor
    brent = rra.evaluate_decision(
        "Verify 2 coupled algebraic branches",
        chosen_kind="elevate_proof",
        cpu_probe_minutes=40.0,
        subtasks=2,
        parallel_workers=8,
        max_subtask_minutes=25.0,
        falsification_line="lake build",
    )
    assert brent["quality_ok"] is True and brent["verdict"] == "AUTONOMOUS_EXECUTE"
    assert brent["parallel_plan"]["effective_workers"] == 2
    assert brent["parallel_plan"]["critical_path_minutes"] == 25.0


def test_decide_cli_flags_reflection_nudge_and_audit_prompts(tmp_path: Path, capsys) -> None:
    (tmp_path / "GOAL.md").write_text("# Unify multi-agent compiler verification\n", encoding="utf-8")
    (tmp_path / "paper").mkdir()

    # `rds paper decide` rejects human-schedule deferral with rc=1 (standalone `rds decide` retired in PR #551)
    rc_bad = rpc.main([
        "decide", "Phase 1 MVP shim only; defer full rewrite to Phase 2 next week",
        "--target", str(tmp_path / "paper"), "--chosen", "patch_flag", "--probe-min", "30",
        "--subtasks", "3", "--falsify-line", "pytest -q", "--dry-run",
    ])
    out_bad = json.loads(capsys.readouterr().out)
    assert rc_bad == 1 and out_bad["quality_ok"] is False
    assert any("HUMAN_SCHEDULE_DEFERRAL" in e for e in out_bad["quality_errors"])

    # `rds paper decide` succeeds with `--subtasks` and `--parallel-workers`
    rc_ok = rpc.main([
        "decide", "Prove all 4 lemmas concurrently",
        "--target", str(tmp_path / "paper"), "--chosen", "elevate_proof",
        "--probe-min", "40", "--subtasks", "4", "--parallel-workers", "4",
        "--falsify-line", "lake build", "--dry-run",
    ])
    out_ok = json.loads(capsys.readouterr().out)
    assert rc_ok == 0 and out_ok["verdict"] == "AUTONOMOUS_EXECUTE"
    assert out_ok["parallel_plan"]["critical_path_minutes"] == 10.0

    # Zero dead/no-op argparse flags in supervisor & cockpit
    assert test_doc_hygiene.find_noop_argparse_flags(ROOT / "rds" / "solve" / "supervisor.py") == []
    assert test_doc_hygiene.find_noop_argparse_flags(ROOT / "rds" / "doc" / "paper_basis.py") == []

    # Reflection nudge and blind audit prompts encode post-human schedule & critical-path max(t_i) rules
    nudge = rra.build_reflection_nudge(14, 35.0)
    assert "人类工期" in nudge and "max(t_i)" in nudge and "rds swarm" in nudge
    assert "Post-human schedule & concurrency rule" in rra.build_method_audit_prompt("BUNDLE")
    assert "Post-human schedule & concurrency rule" in rra.build_theory_audit_prompt("BUNDLE")
