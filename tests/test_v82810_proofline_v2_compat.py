"""Tests for v8.28.10 Proofline v2.0+ compatibility in formal_check.py (offline mocks + conditional live v2.0 suite)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
for sub in (ROOT / "skills" / "research-gate" / "scripts", ROOT / "extras" / "ops"):
    if str(sub) not in sys.path:
        sys.path.insert(0, str(sub))

import formal_check as fc  # noqa: E402
from rds.compute import proofline as ops_common  # noqa: E402


def _write_demo_mod(tmp_path: Path) -> Path:
    mod = tmp_path / "demo_net.py"
    mod.write_text(
        "class FakeMod:\n"
        "    def __init__(self, tag='ref'): self.tag = tag\n"
        "def build_ref(): return FakeMod('ref')\n"
        "def build_fast(): return FakeMod('fast')\n",
        encoding="utf-8",
    )
    return mod


def test_extract_bounds_supports_diagnose_zh_phase_report_and_mutes_stdout(tmp_path: Path, monkeypatch, capsys) -> None:
    mod = _write_demo_mod(tmp_path)

    # 1. Proofline v2.0 diagnose() prints banner to stdout -> formal_check MUST mute stdout & extract non-null floor
    class StubV2:
        __version__ = "2.0.0"

        @staticmethod
        def parse_device_spec(hw):
            return SimpleNamespace(name=hw), 1

        @staticmethod
        def diagnose(model, shape, gpu=None, dtype="bf16"):
            print("[Proofline Diagnose] noisy stdout banner")
            return {
                "ok": True,
                "T_stage_fwd_us": 240.0,
                "T_stage_train_us": 600.0,
                "T_eager_us": 1800.0,
                "T_microarch_floor_us": 260.0,
                "binding": "memory",
                "dominant_wall": "hbm_bw",
                "wave_efficiency": 0.72,
                "fits_in_vram": True,
                "roofline": {"host_sync_ops": 1},
                "top_prescriptions": [{"id": "fuse_epilogue"}],
            }

        @staticmethod
        def optimize_module(model, shape, **kwargs):
            return {
                "depth": kwargs.get("depth"),
                "arch": "sm_80",
                "device": "A100-80G",
                "bounds_summary_us": {"T_stage_train_us": 600.0},
                "pareto_frontier": [{"id": "p1"}, {"id": "p2"}],
                "triton_scaffold": "# triton scaffold\n" if kwargs.get("emit_triton") else "",
                "evidence_tiers": {"bounds": "STATIC"},
            }

        @staticmethod
        def reconcile_hardware_evidence(**kwargs):
            return {"ok": True, "status": "reconciled", "sources": ["ptxas"], "summary": {"matched": 1}}

        @staticmethod
        def benchmark_pair(baseline, candidate, shape, **kwargs):
            ok_parity = getattr(candidate, "tag", "") != "broken"
            ok_gate = not (kwargs.get("max_regression_pct") == 1.0 and getattr(candidate, "tag", "") == "slow")
            return {
                "ok": ok_parity and ok_gate,
                "verdict": "faster" if ok_parity and ok_gate else "fail",
                "parity_passed": ok_parity,
                "gate_passed": ok_gate,
                "speedup_valid": ok_parity,
                "baseline_us": 100.0,
                "candidate_us": 80.0,
            }

    monkeypatch.setattr(fc, "_import_proofline", lambda root=None: StubV2)
    out_dir = tmp_path / "opt_out"
    ptxas = tmp_path / "kernel.ptxas.log"
    ptxas.write_text("ptxas info : Used 32 registers\n", encoding="utf-8")

    # Run CLI in --json mode: stdout MUST be pure JSON (no Diagnose banner leak!), and slow 5.0ms vs 0.6ms floor MUST block!
    rc = fc.main([
        "--py-module", str(mod), "--hardware", "a100", "--proofline-target", "build_ref", "--input-shape", "16,64",
        "--optimize", "--depth", "instruction", "--emit-triton", "--optimize-out", str(out_dir),
        "--reconcile-ptxas", str(ptxas),
        "--bench-candidate", "build_fast", "--bench-backend", "cpu", "--max-regression-pct", "5.0",
        "--smoke-step-ms", "5.0", "--est-total-min", "30", "--json",
    ])
    raw_stdout = capsys.readouterr().out
    rep = json.loads(raw_stdout)  # fails immediately if stdout banner leaked!
    assert rc == 1 and rep["ok"] is False  # 5.0ms / 0.6ms = 8.33x > 3x efficiency gate!
    pl_layer = rep["layers"]["proofline"]
    assert pl_layer["proofline_version"] == "2.0.0"
    assert pl_layer["floor_step_ms"] == 0.6
    assert pl_layer["eager_step_ms"] == 1.8
    assert pl_layer["host_sync_ops"] == 1
    assert pl_layer["optimize"]["depth"] == "instruction" and pl_layer["optimize"]["pareto_count"] == 2
    assert pl_layer["optimize"]["has_triton_scaffold"] is True
    assert (out_dir / "demo_net.optimize.json").is_file()
    assert (out_dir / "demo_net.triton_scaffold.py").is_file()
    assert pl_layer["reconcile"]["status"] == "reconciled"
    assert pl_layer["bench"]["parity_passed"] is True and pl_layer["bench"]["gate_passed"] is True
    assert rep["layers"]["efficiency"]["action"] == "optimize_before_run"

    # 2. Legacy Proofline v1.x returning ONLY Chinese keys from phase_report() still yields exact floor_step_ms!
    class StubV1ZhOnly:
        __version__ = "1.9.0"

        @staticmethod
        def parse_device_spec(hw):
            return SimpleNamespace(name=hw), 1

        @staticmethod
        def phase_report(model, shape, gpu=None, dtype="bf16"):
            return {
                "理论最短_前向_秒": 0.0012,
                "理论最短_训练一步_秒": 0.0030,
                "绝对极限_前向_秒": 0.0008,
                "约束瓶颈": "memory",
            }

    monkeypatch.setattr(fc, "_import_proofline", lambda root=None: StubV1ZhOnly)
    rep_zh = fc.run_formal_gate(
        hardware="a100", py_modules=[mod], proofline_target="build_ref", input_shape="16,64",
        smoke_step_ms=12.0, est_total_min=30.0,
    )
    assert rep_zh["layers"]["proofline"]["floor_step_ms"] == 3.0
    assert rep_zh["layers"]["proofline"]["phase_report"]["bottleneck"] == "memory"
    assert rep_zh["ok"] is False and rep_zh["layers"]["efficiency"]["ratio"] == 4.0

    # Strict mode rejects missing v2.0 optimize/reconcile/bench on v1.9 stub
    rep_strict_old = fc.run_formal_gate(
        hardware="a100", py_modules=[mod], proofline_target="build_ref", input_shape="16,64",
        optimize=True, strict=True,
    )
    assert rep_strict_old["ok"] is False and "optimize_module unavailable" in " ".join(rep_strict_old["errors"])


def test_reconcile_missing_file_and_bench_parity_failure_and_cli_fallback(tmp_path: Path, monkeypatch) -> None:
    mod = _write_demo_mod(tmp_path)
    bad_mod = tmp_path / "broken_net.py"
    bad_mod.write_text("class M:\n    tag='broken'\ndef build_bad(): return M()\n", encoding="utf-8")

    class StubFailBench:
        __version__ = "2.0.0"

        @staticmethod
        def parse_device_spec(hw):
            return SimpleNamespace(name=hw), 1

        @staticmethod
        def diagnose(model, shape, gpu=None, dtype="bf16"):
            return {"ok": True, "T_stage_train_us": 500.0, "T_stage_fwd_us": 200.0}

        @staticmethod
        def benchmark_pair(baseline, candidate, shape, **kwargs):
            return {"ok": False, "parity_passed": False, "gate_passed": False, "verdict": "parity_fail"}

    monkeypatch.setattr(fc, "_import_proofline", lambda root=None: StubFailBench)

    # Missing reconcile file fails cleanly
    rep_miss = fc.run_formal_gate(hardware="a100", reconcile_ncu=tmp_path / "nonexistent.csv")
    assert rep_miss["ok"] is False and "missing hardware evidence" in " ".join(rep_miss["errors"])

    # Candidate parity failure fails Layer 4
    rep_pf = fc.run_formal_gate(
        hardware="a100", py_modules=[mod], proofline_target="build_ref", input_shape="4,16",
        bench_candidate=f"{bad_mod}:build_bad",
    )
    assert rep_pf["ok"] is False and "benchmark_pair failed" in " ".join(rep_pf["errors"])

    # CLI fallback without proofline_target skips cleanly with guidance instead of passing invalid --hardware/--module
    rep_skip = fc.run_formal_gate(hardware="a100", py_modules=[mod])
    assert rep_skip["ok"] is True and rep_skip["layers"]["proofline"].get("skipped") is True

    # Cold-review P1-1: diagnose() exception with no working fallback MUST fail Layer 4 (never silently pass)
    class StubBrokenDiagnose:
        __version__ = "2.0.0"
        parse_device_spec = staticmethod(lambda hw: (SimpleNamespace(name=hw), 1))

        @staticmethod
        def diagnose(*_a, **_kw):
            raise RuntimeError("diagnose signature mismatch")

    monkeypatch.setattr(fc, "_import_proofline", lambda root=None: StubBrokenDiagnose)
    rep_diag_err = fc.run_formal_gate(hardware="a100", py_modules=[mod], proofline_target="build_ref", input_shape="4,16")
    assert rep_diag_err["ok"] is False and "diagnose signature mismatch" in " ".join(rep_diag_err["errors"])

    # Cold-review P1-2: reconcile_hardware_evidence -> ok=False MUST fail even WITHOUT --strict
    ptxas_f = tmp_path / "bad.ptxas"
    ptxas_f.write_text("ptxas info\n", encoding="utf-8")

    class StubBadReconcile:
        __version__ = "2.0.0"
        parse_device_spec = staticmethod(lambda hw: (SimpleNamespace(name=hw), 1))
        reconcile_hardware_evidence = staticmethod(lambda **_kw: {"ok": False, "status": "register_spill_mismatch"})

    monkeypatch.setattr(fc, "_import_proofline", lambda root=None: StubBadReconcile)
    rep_rec_fail = fc.run_formal_gate(hardware="a100", reconcile_ptxas=ptxas_f, strict=False)
    assert rep_rec_fail["ok"] is False and "register_spill_mismatch" in " ".join(rep_rec_fail["errors"])

    # Cold-review P1-3: --bench-backend cuda restores CUDA_VISIBLE_DEVICES BEFORE baseline & candidate factory construction
    seen_cuda_env: list[str | None] = []
    cuda_mod = tmp_path / "cuda_factory.py"
    cuda_mod.write_text(
        "import os\n"
        "def build_base(): return {'cuda_env': os.environ.get('CUDA_VISIBLE_DEVICES')}\n"
        "def build_cand(): return {'cuda_env': os.environ.get('CUDA_VISIBLE_DEVICES')}\n",
        encoding="utf-8",
    )

    class StubCudaBench:
        __version__ = "2.0.0"
        parse_device_spec = staticmethod(lambda hw: (SimpleNamespace(name=hw), 1))
        diagnose = staticmethod(lambda *_a, **_kw: {"ok": True, "T_stage_train_us": 400.0, "T_stage_fwd_us": 200.0})

        @staticmethod
        def benchmark_pair(base, cand, *_a, **_kw):
            seen_cuda_env.extend([base["cuda_env"], cand["cuda_env"]])
            return {"ok": True, "parity_passed": True, "gate_passed": True, "verdict": "ok"}

    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "0")
    monkeypatch.setattr(fc, "_import_proofline", lambda root=None: StubCudaBench)
    rep_cuda = fc.run_formal_gate(
        hardware="a100", py_modules=[cuda_mod], proofline_target="build_base", input_shape="4,16",
        bench_candidate="build_cand", bench_backend="cuda",
    )
    assert rep_cuda["ok"] is True and seen_cuda_env == ["0", "0"], seen_cuda_env

    # Cold-review P1-4: --optimize --strict or --blueprint --strict MUST fail when Proofline or target spec is missing
    monkeypatch.setattr(fc, "_import_proofline", lambda root=None: None)
    rep_opt_strict = fc.run_formal_gate(hardware="a100", optimize=True, strict=True)
    assert rep_opt_strict["ok"] is False and "--optimize under --strict" in " ".join(rep_opt_strict["errors"])
    rep_bp_strict = fc.run_formal_gate(hardware="a100", blueprint=True, strict=True)
    assert rep_bp_strict["ok"] is False and "--blueprint under --strict" in " ".join(rep_bp_strict["errors"])

    # Bare Windows drive path without :factory raises ValueError cleanly
    with pytest.raises(ValueError, match="invalid target spec"):
        fc._load_target_spec(r"C:\nonexistent\mod.py")


_LIVE_PL = ops_common.load_proofline(require_torch=True)
_LIVE_VER = str(getattr(_LIVE_PL, "__version__", "0"))


@pytest.mark.skipif(_LIVE_PL is None or not _LIVE_VER.startswith(("2.", "3.")), reason="Proofline >=2.0 with PyTorch not installed")
def test_live_proofline_v2_end_to_end(tmp_path: Path) -> None:
    mod = tmp_path / "live_mod.py"
    mod.write_text(
        "import torch\nimport torch.nn as nn\n"
        "def build_ref():\n"
        "    torch.manual_seed(0)\n"
        "    return nn.Sequential(nn.Linear(32, 32), nn.ReLU(), nn.Linear(32, 32))\n"
        "def build_same():\n"
        "    torch.manual_seed(0)\n"
        "    return nn.Sequential(nn.Linear(32, 32), nn.ReLU(), nn.Linear(32, 32))\n"
        "def build_wrong():\n"
        "    torch.manual_seed(99)\n"
        "    return nn.Sequential(nn.Linear(32, 32), nn.ReLU(), nn.Linear(32, 32))\n",
        encoding="utf-8",
    )
    # 1. Live diagnose + optimize + CPU paired parity benchmark (matching candidate -> PASS)
    rep_ok = fc.run_formal_gate(
        hardware="a100", py_modules=[mod], proofline_target="build_ref", input_shape="4,32", dtype="bf16",
        optimize=True, optimize_depth="warp", optimize_out=tmp_path / "out",
        bench_candidate="build_same", bench_backend="cpu",
    )
    assert rep_ok["ok"] is True, rep_ok
    pl_l = rep_ok["layers"]["proofline"]
    assert pl_l["floor_step_ms"] is not None and pl_l["floor_step_ms"] > 0.0
    assert pl_l["optimize"]["depth"] == "warp" and (tmp_path / "out" / "live_mod.optimize.json").is_file()
    assert pl_l["bench"]["parity_passed"] is True

    # 2. Live 3x efficiency gate blocks an artificially slow 50ms smoke step against the real microsecond floor
    rep_slow = fc.run_formal_gate(
        hardware="a100", py_modules=[mod], proofline_target="build_ref", input_shape="4,32",
        smoke_step_ms=50.0, est_total_min=30.0,
    )
    assert rep_slow["ok"] is False and rep_slow["layers"]["efficiency"]["action"] == "optimize_before_run"

    # 3. Live CPU paired benchmark catches numerically divergent candidate
    rep_bad = fc.run_formal_gate(
        hardware="a100", py_modules=[mod], proofline_target="build_ref", input_shape="4,32",
        bench_candidate="build_wrong", bench_backend="cpu",
    )
    assert rep_bad["ok"] is False and rep_bad["layers"]["proofline"]["bench"]["parity_passed"] is False
