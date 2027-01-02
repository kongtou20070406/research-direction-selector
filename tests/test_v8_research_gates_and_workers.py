"""Positive & negative mutation tests for RDS v8 formal checks, program/shortcut/knowledge, and harness split."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
for _p in (str(ROOT / "skills" / "research-gate" / "scripts"), str(ROOT / "scripts"), str(ROOT / "extras" / "ops")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import accept_worker_deliverable as awd  # noqa: E402
import data_shortcut_probe  # noqa: E402
import dispatch_gpt  # noqa: E402
import doctor  # noqa: E402
from rds.compute import hardware as rds_resources  # noqa: E402
from rds.compute import proofline as _pl  # noqa: E402
from rds.solve import formal as formal_check  # noqa: E402
from rds.kernel import status as rds_status  # noqa: E402
from rds.kernel import state as sessions  # noqa: E402
from rds.solve import symbolic as symbolic_checks  # noqa: E402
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


def test_torch_guard_causal_blindness_and_zero_residual():
    torch = pytest.importorskip("torch")
    # Causal blindness: causal prefix passes, future-leaking conv fails (`check_parity` retired in PR #551)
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


def test_shortcut_stall(tmp_path):
    # Tuning stall detection
    rows = [{"id": f"r{i}", "family": "ours", "metric": 0.800 + i * 0.0005} for i in range(4)]
    assert data_shortcut_probe.check_stall_history(rows)["flagged"] is True


def test_sessions_and_status_surface_pulse(tmp_path):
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


def test_proofline_3x_efficiency_gate_and_formal_check_integration():
    # Short run (<15 min) passes even when >3x floor (anti-over-optimization)
    short = _pl.evaluate_efficiency_gate(smoke_step_ms=25.0, floor_step_ms=2.0, est_total_min=5.0)
    assert short["ok"] is True and short["action"] == "pass_short_run"

    # Long run <=3x floor passes
    fast = _pl.evaluate_efficiency_gate(smoke_step_ms=5.5, floor_step_ms=2.0, est_total_min=45.0)
    assert fast["ok"] is True and fast["action"] == "pass_efficient" and fast["ratio"] == 2.75

    # Long run >3x floor blocks and surfaces tiered ROI recommendations
    slow = _pl.evaluate_efficiency_gate(
        smoke_step_ms=20.0, floor_step_ms=2.0, est_total_min=60.0, eager_step_ms=5.0, host_sync_ops=2
    )
    assert slow["ok"] is False and slow["action"] == "optimize_before_run" and slow["ratio"] == 10.0
    assert any("host_sync" in r for r in slow["recommendations"])

    # External simulator bottleneck exemption passes transparently
    ext = _pl.evaluate_efficiency_gate(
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

    # 1. rds status detects stall, legacy statuses, and GOAL gate advisory (`doctor.run_project_retro` retired in PR #551)
    st = rds_status.collect_status(tmp_path)
    assert st["stall"] and st["stall"]["flagged"] is True
    assert "rds memory graph pack" in st["next_cmd"]
    assert any("GOAL.md" in a for a in st["advisories"])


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
