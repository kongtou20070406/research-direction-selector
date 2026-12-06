"""Positive and negative formal verification tests across all 4 layers + algebraic manuscript gates."""

from __future__ import annotations

import atexit
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

_TEST_HYP_TMP = tempfile.TemporaryDirectory(prefix="rds_test_hyp_")
atexit.register(_TEST_HYP_TMP.cleanup)
os.environ["HYPOTHESIS_STORAGE_DIRECTORY"] = _TEST_HYP_TMP.name
try:
    import hypothesis.configuration as _hc

    _hc.set_hypothesis_home_dir(Path(_TEST_HYP_TMP.name))
except ModuleNotFoundError:
    pass

import pytest

try:
    import torch
    import torch.nn as nn
    import torch.nn.functional as F
except ModuleNotFoundError:  # pragma: no cover - bare non-torch environments
    torch = None  # type: ignore[assignment]
    nn = None  # type: ignore[assignment]
    F = None  # type: ignore[assignment]

_ModuleBase = nn.Module if nn is not None else object

ROOT = Path(__file__).resolve().parents[1]
RG_SCRIPTS = ROOT / "skills" / "research-gate" / "scripts"
PW_SCRIPTS = ROOT / "skills" / "paper-write" / "scripts"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


fc = _load("formal_check", RG_SCRIPTS / "formal_check.py")
tg_theory = _load("theory_gate_formal", PW_SCRIPTS / "theory_gate.py")
vmf = _load("vmf_formal", PW_SCRIPTS / "verify_manuscript_formal.py")


# ---------------------------------------------------------------------------
# Layer 1: Hypothesis Causal Blindness, Zero-Residual, Parity, & FP Near-Zero
# ---------------------------------------------------------------------------


class ValidCausalRollout(_ModuleBase):
    def forward(self, s: torch.Tensor, a: torch.Tensor) -> torch.Tensor:
        return 0.5 * s[:, :, : a.shape[-1]] + a.cumsum(dim=1)


class LeakyGradCausalRollout(_ModuleBase):
    def forward(self, a: torch.Tensor) -> torch.Tensor:
        out = a.clone()
        out[:, :-1, :] = out[:, :-1, :] + 0.05 * a[:, 1:, :]
        return out


class NonDiffPeekCausalRollout(_ModuleBase):
    def forward(self, a: torch.Tensor) -> torch.Tensor:
        out = a.cumsum(dim=1)
        # Detach + threshold hides from autograd Jacobian while leaking future actions!
        future_flag = (a[:, 1:, :1].detach() > 0.0).to(a.dtype)
        out[:, :-1, :1] = out[:, :-1, :1] + 0.2 * future_flag
        return out


class CancelledZeroResidual(_ModuleBase):
    def __init__(self) -> None:
        super().__init__()
        self.net = nn.Linear(8, 4)
        with torch.no_grad():
            self.net.bias.fill_(0.25)

    def forward(self, c: torch.Tensor, e: torch.Tensor) -> torch.Tensor:
        return self.net(torch.cat([c, e], dim=-1)) - self.net(torch.cat([c, torch.zeros_like(e)], dim=-1))


class UncancelledBiasedResidual(_ModuleBase):
    def forward(self, c: torch.Tensor, e: torch.Tensor) -> torch.Tensor:
        return 0.05 + (1.0 + 0.25 * torch.tanh(c)) * e


def test_layer1_causal_blindness_positive_and_negative_counterexamples():
    pytest.importorskip("torch")
    ok_res = fc.check_causal_blindness(ValidCausalRollout(), max_examples=20)
    assert ok_res["ok"] is True

    grad_bad = fc.check_causal_blindness(LeakyGradCausalRollout(), max_examples=20)
    assert grad_bad["ok"] is False
    assert grad_bad["counterexample"]["mechanism"] == "jacobian_future_leak"
    assert grad_bad["counterexample"]["max_grad_leak"] > 0.0

    peek_bad = fc.check_causal_blindness(NonDiffPeekCausalRollout(), max_examples=20)
    assert peek_bad["ok"] is False
    assert peek_bad["counterexample"]["mechanism"] == "future_perturbation_leak"
    assert peek_bad["counterexample"]["max_perturbation_diff"] > 0.0
    assert not (ROOT / ".hypothesis").exists()


def test_layer1_zero_residual_fixpoint_and_anti_tautology():
    pytest.importorskip("torch")
    ok_res = fc.check_zero_residual_fixpoint(CancelledZeroResidual(), max_examples=20)
    assert ok_res["ok"] is True

    bad_bias = fc.check_zero_residual_fixpoint(UncancelledBiasedResidual(), max_examples=20)
    assert bad_bias["ok"] is False
    assert abs(bad_bias["counterexample"]["max_abs"] - 0.05) < 1e-5

    dead_stub = fc.check_zero_residual_fixpoint(lambda c, e: torch.zeros_like(e), max_examples=10)
    assert dead_stub["ok"] is False
    assert "identically-zero" in dead_stub["error"]


def test_layer1_forward_backward_parity_catches_wrong_custom_backward():
    pytest.importorskip("torch")
    ref_fn = lambda x: torch.sin(x) + 0.5 * x * x
    good_cand = lambda x: torch.sin(x) + 0.5 * (x ** 2)
    assert fc.check_forward_backward_parity(ref_fn, good_cand, max_examples=15)["ok"] is True

    # Forward matches closely at x, but detached quadratic term corrupts backward gradient!
    bad_bwd = lambda x: torch.sin(x) + 0.5 * (x.detach() ** 2)
    res_bad = fc.check_forward_backward_parity(ref_fn, bad_bwd, max_examples=15)
    assert res_bad["ok"] is False
    assert "gradient parity failed" in res_bad["error"]


def test_layer1_fp_near_zero_stability_minimum_vs_root_and_ast_hazard_lint(tmp_path):
    pytest.importorskip("torch")
    # 1. Stable Bregman generator phi(x) = x - log1p(x) passes across all deltas (with 1e-7 below resolution).
    res_stable = fc.check_fp_near_zero_stability(lambda x: x - torch.log1p(x), kind="minimum")
    assert res_stable["ok"] is True
    assert any("below FP32 resolution" in n for n in res_stable["resolution_notes"])

    # 2. Naive O(1)-cancelled formulas & clamp(min=0) fail at delta <= 3.5e-4 in FP32.
    res_naive_ratio = fc.check_fp_near_zero_stability(
        lambda x: (1.0 + x) - torch.log(1.0 + x) - 1.0, kind="minimum"
    )
    assert res_naive_ratio["ok"] is False

    res_naive_exp = fc.check_fp_near_zero_stability(lambda x: torch.exp(x) - 1.0 - x, kind="minimum")
    assert res_naive_exp["ok"] is False

    res_clamped_kl = fc.check_fp_near_zero_stability(
        lambda p, q: F.kl_div(F.log_softmax(q, -1), F.softmax(p, -1), reduction="none").sum(-1).clamp(min=0.0),
        kind="minimum",
    )
    assert res_clamped_kl["ok"] is False

    # 3. Root equilibrium (`kind="root"`): zero-residual cancellation has f(c, 0)==0 AND df/de != 0 (passes),
    #    whereas quadratic e^2 has vanishing gradient at e=0 (rejected!).
    assert fc.check_fp_near_zero_stability(CancelledZeroResidual(), kind="root")["ok"] is True
    res_vanish = fc.check_fp_near_zero_stability(lambda c, e: e * e, kind="root")
    assert res_vanish["ok"] is False
    assert res_vanish["counterexample"]["reason"] == "vanishing_root_jacobian"

    # 4. Advisory AST lint emits warnings without failing CLI exit code in either mode.
    haz_py = tmp_path / "hazard.py"
    haz_py.write_text(
        "import torch.nn.functional as F\n"
        "def loss_fn(s, t):\n"
        "    return F.kl_div(F.log_softmax(s, -1), F.softmax(t, -1)).clamp(min=0)\n",
        encoding="utf-8",
    )
    rc = fc.main(["--mode", "paper", "--fp-lint", str(haz_py), "--json"])
    assert rc == 0
    warns = fc.lint_fp_hazards_ast(haz_py)
    assert len(warns) >= 2 and all("fp-hazard-lint" in w for w in warns)


# ---------------------------------------------------------------------------
# Layer 2: Z3 / SymPy Counterexample Search & Non-Vacuous Premise Guards
# ---------------------------------------------------------------------------


def test_layer2_z3_contraction_lipschitz_vacuous_guard_and_ast_constant_binding(tmp_path):
    import sympy as sp
    import z3

    assert fc.check_contraction_ball(gamma=0.25)["ok"] is True
    bad_gamma = fc.check_contraction_ball(gamma=1.05)
    assert bad_gamma["ok"] is False
    assert bad_gamma["status"] == "sat"
    assert "gamma" in bad_gamma["counterexample"]

    bad_ball = fc.check_contraction_ball(gamma=0.75, eps=1.0, radius=2.0)
    assert bad_ball["ok"] is False and "e_next" in bad_ball["counterexample"]

    # Derive contraction factor from reference AST AND falsify live step(z) via Hypothesis (#23.4)!
    if torch is not None:
        ref_py = tmp_path / "reference_step.py"
        ref_py.write_text(
            "DAMPING_GAMMA = 0.25\n"
            "UNSTABLE_GAMMA = 1.05\n"
            "def step_contract(z):\n"
            "    return DAMPING_GAMMA * z\n",
            encoding="utf-8",
        )
        res_contract = fc.check_contraction_ball(code_ref=ref_py, gamma_symbol="DAMPING_GAMMA")
        assert res_contract["ok"] is True and res_contract["scope"] == "empirically_tested_and_z3_ball_invariant"
        assert fc.check_contraction_ball(code_ref=ref_py, gamma_symbol="UNSTABLE_GAMMA")["ok"] is False

        # Expansive step `z + gamma * (4 * z) == 2z` with `gamma = 0.25` MUST FAIL empirical contraction!
        expansive_py = tmp_path / "expansive_damping.py"
        expansive_py.write_text(
            "gamma = 0.25\n"
            "def step(z):\n"
            "    return z + gamma * (4.0 * z)\n",
            encoding="utf-8",
        )
        res_expansive = fc.check_contraction_ball(code_ref=expansive_py, gamma_symbol="gamma")
        assert res_expansive["ok"] is False
        assert res_expansive["scope"] == "empirical_contraction_falsified"
        assert res_expansive["counterexample"]["empirical_lipschitz"] > 1.5

    # Lipschitz margin positive & negative
    assert fc.check_lipschitz_margin(step_lipschitz=0.8, damping=0.5, max_lipschitz=0.9)["ok"] is True
    bad_lip = fc.check_lipschitz_margin(step_lipschitz=1.4, damping=0.5, max_lipschitz=1.0)
    assert bad_lip["ok"] is False and "diff_next" in bad_lip["counterexample"]

    # Anti-formal-theater: contradictory premises must NOT pass vacuously!
    x = z3.Real("x")
    vacuous = fc.prove_unsat([x > 5, x < 2], x > 100)
    assert vacuous["ok"] is False and vacuous["status"] == "vacuous_premises"

    empty_neg = fc.prove_unsat([x > 0], [])
    assert empty_neg["ok"] is False and empty_neg["status"] == "empty_negation"

    # SymPy bridge
    a, b = sp.symbols("a b")
    assert fc.check_sympy_identity((a + b) ** 2, a**2 + 2 * a * b + b**2)["ok"] is True
    bad_sym = fc.check_sympy_identity((a + b) ** 2, a**2 + b**2)
    assert bad_sym["ok"] is False and bad_sym["counterexample"]


# ---------------------------------------------------------------------------
# Layer 3 & 4: Lean 4 (`solve` vs `paper` + `sorryAx`/`admit`) & Proofline
# ---------------------------------------------------------------------------


def test_layer3_lean_solve_vs_paper_bypass_tokens_and_ast_code_ref(tmp_path):
    ref_py = tmp_path / "reference_mod.py"
    ref_py.write_text(
        "# def commented_out_symbol(x): pass\n"
        "GAMMA = 0.25\n"
        "def step_contraction(z, gamma: float = 0.25):\n"
        "    return (1.0 - gamma) * z\n",
        encoding="utf-8",
    )
    deferred_lean = tmp_path / "Deferred.lean"
    deferred_lean.write_text(
        "-- @code_symbol: step_contraction\n"
        "-- @code_const: GAMMA=0.25\n"
        "theorem step_bound : True := by\n"
        "  sorry\n",
        encoding="utf-8",
    )

    # Solve mode allows deferred `sorry` while still checking AST code_ref!
    solve_res = fc.check_lean(deferred_lean, mode="solve", code_ref=ref_py)
    assert solve_res["ok"] is True
    assert len(solve_res["sorries"]) == 1

    # Paper mode hard-fails on `sorry`!
    paper_res = fc.check_lean(deferred_lean, mode="paper", code_ref=ref_py)
    assert paper_res["ok"] is False
    assert any("sorry" in e for e in paper_res["errors"])

    # Bypass attempts (`sorryAx`, `admit`, `private axiom`, `"--"` string + `sorry`) are caught in paper mode!
    for idx, snippet in enumerate((
        "theorem t1 : 1 = 2 := sorryAx (1 = 2) false\n",
        "theorem t1 : True := by admit\n",
        "private axiom magic : False\ntheorem t1 : 1 = 2 := False.elim magic\n",
        'theorem t1 : ("--" : String) = "--" := by sorry\n',
    )):
        sneaky = tmp_path / f"Sneaky{idx}.lean"
        sneaky.write_text(snippet, encoding="utf-8")
        res = fc.check_lean(sneaky, mode="paper", run_compiler=bool(shutil.which("lean")))
        assert res["ok"] is False, snippet

    # Nested Lean 4 block comments `/- a /- b -/ sorry -/` must NOT false-positive!
    nested_ok = tmp_path / "NestedComment.lean"
    nested_ok.write_text(
        "/- outer /- inner -/ sorry axiom admit sorryAx -/\n"
        "theorem nested_clean (n : Nat) : n = n := rfl\n",
        encoding="utf-8",
    )
    assert fc.check_lean(nested_ok, mode="paper")["ok"] is True

    # Commented-out Python symbol or drifted numeric constant in reference.py MUST FAIL AST check!
    bad_sym = fc.check_code_ref_ast(ref_py, code_symbols=["commented_out_symbol"])
    assert bad_sym["ok"] is False and "commented_out_symbol" in bad_sym["error"]

    bad_const = fc.check_code_ref_ast(ref_py, code_constants={"GAMMA": 0.5})
    assert bad_const["ok"] is False and "GAMMA" in bad_const["error"]

    # Trivial placeholder `: True` theorem is rejected in paper mode (#23.5) and `#check @thm` verifies type!
    trivial_true = tmp_path / "TrivialTrue.lean"
    trivial_true.write_text("theorem main_bound : True := trivial\n", encoding="utf-8")
    assert fc.check_lean(trivial_true, mode="solve", run_compiler=False)["ok"] is True
    triv_paper = fc.check_lean(trivial_true, mode="paper", run_compiler=False)
    assert triv_paper["ok"] is False and any("trivial placeholder ': True'" in e for e in triv_paper["errors"])

    # Clean Lean proof + matching AST symbol, constant, and `#check` signature passes in paper mode!
    clean_lean = tmp_path / "Clean.lean"
    clean_lean.write_text("theorem step_id (n : Nat) : n + 0 = n := by simp\n", encoding="utf-8")
    clean_res = fc.check_lean(
        clean_lean,
        mode="paper",
        code_ref=ref_py,
        code_symbols=["step_contraction"],
        code_constants={"GAMMA": 0.25},
        expected_types={"step_id": "Nat"},
    )
    assert clean_res["ok"] is True, clean_res
    if shutil.which("lean"):
        wrong_sig = fc.check_lean(clean_lean, mode="paper", expected_types={"step_id": "String -> Bool"})
        assert wrong_sig["ok"] is False and any("type mismatch" in e for e in wrong_sig["errors"])

    # theory_gate check_bindings also rejects sorryAx and commented-out code_symbols via AST!
    (tmp_path / "sec.tex").write_text(
        "Each step contracts error.\n\n\\begin{theorem}\\label{thm:c}\n$x = 0$.\n\\end{theorem}\n",
        encoding="utf-8",
    )
    (tmp_path / "Bypass.lean").write_text("theorem thm_c : 1 = 2 := sorryAx (1 = 2) false\n", encoding="utf-8")
    tg_rep = tg_theory.check_paper(
        tmp_path,
        {
            "sources": ["sec.tex"],
            "theorems": [{
                "tex_label": "thm:c",
                "lean_file": "Bypass.lean",
                "lean_theorem": "thm_c",
                "method_eq": "eq:1",
                "probe_evidence": "probe.json",
                "code_ref": "reference_mod.py",
                "code_symbols": ["commented_out_symbol"],
            }],
        },
        no_sorry=True,
    )
    assert any("sorryAx" in e and "commented_out_symbol" in e for e in tg_rep["errors"])


def test_layer4_proofline_headroom_and_cli_end_to_end(tmp_path):
    pytest.importorskip("torch")
    model = nn.Sequential(nn.Linear(64, 64), nn.GELU(), nn.Linear(64, 64))
    pl_res = fc.check_proofline_headroom(model, (4, 64))
    assert pl_res["ok"] is True
    if pl_res.get("status") != "skipped":
        floor_us = pl_res["t_stage_fwd_us"]
        # Measured latency only 1.02x above floor -> rejected (< 1.15x headroom)!
        low_hr = fc.check_proofline_headroom(model, (4, 64), measured_us=floor_us * 1.02, min_headroom=1.15)
        assert low_hr["ok"] is False and "insufficient Roofline headroom" in low_hr["error"]
        # Measured latency 2.5x above floor -> accepted!
        high_hr = fc.check_proofline_headroom(model, (4, 64), measured_us=floor_us * 2.5, min_headroom=1.15)
        assert high_hr["ok"] is True

    # CLI subprocess end-to-end check: zero .hypothesis or __pycache__ created!
    probe_py = tmp_path / "probe_mod.py"
    probe_py.write_text(
        "import torch\n"
        "CAUSAL_MODULE = lambda a: a[:, 1:, :].repeat(1, 2, 1)[:, :a.shape[1], :]\n",
        encoding="utf-8",
    )
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    proc = subprocess.run(
        [
            sys.executable, "-E", "-s", "-X", "utf8", "-B",
            str(RG_SCRIPTS / "formal_check.py"),
            "--py-module", str(probe_py),
            "--z3-contraction", "gamma=1.05",
            "--json",
        ],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 1
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False and len(payload["errors"]) == 2
    assert not (tmp_path / ".hypothesis").exists()
    assert not (ROOT / ".hypothesis").exists()


def _strict_json_loads(raw: str):
    def _reject_const(tok: str):
        raise ValueError(f"Non-finite JSON token: {tok!r}")

    return json.loads(raw, parse_constant=_reject_const)


def test_layer4_blueprint_contract_mutants_and_triton_ast_discovery(tmp_path, monkeypatch):
    """Pure-CPU contract checks (cyclic DAG, NaN rejection, trace_error, infeasible, Triton AST) without GPU."""
    import types

    # 1. Cyclic DAG & NaN negative mutants are always caught regardless of proofline installation.
    base_bp = {
        "status": "ok",
        "phase": "forward_eval",
        "model": "ToyBlock",
        "device": "RTX5090-measured",
        "dtype": "bf16",
        "eval_mode": True,
        "n_ops_unfused": 4,
        "n_kernels_fused": 2,
        "HBM_unfused_MB": 4.0,
        "HBM_fused_MB": 2.0,
        "HBM_reduction_x": 2.0,
        "T_unfused_est_us": 20.0,
        "T_fused_est_us": 10.0,
        "est_speedup_x": 2.0,
        "eval_cached_subgraphs": [],
        "warnings": [],
        "trace_error": None,
        "kernels": [
            {
                "kernel_id": "K1",
                "backend": "triton_pointwise",
                "title": "Stage 1",
                "tile_config": {"BLOCK_M": 128},
                "est_smem_kb": 8.0,
                "smem_limit_kb": 100.0,
                "est_regs_per_thread": 32,
                "est_occupancy_pct": 75.0,
                "register_spill_risk": "low",
                "T_unfused_us": 10.0,
                "T_fused_us": 5.0,
                "infeasible": False,
            },
            {
                "kernel_id": "K2",
                "backend": "triton_pointwise",
                "title": "Stage 2",
                "tile_config": {"BLOCK_M": 128},
                "est_smem_kb": 8.0,
                "smem_limit_kb": 100.0,
                "est_regs_per_thread": 32,
                "est_occupancy_pct": 75.0,
                "register_spill_risk": "low",
                "T_unfused_us": 10.0,
                "T_fused_us": 5.0,
                "infeasible": False,
            },
        ],
        "cut_edges": [{"src_kernel": "K1", "dst_kernel": "K2", "tensor_id": "t1", "shape": [1, 64], "bytes_MB": 0.5, "l2_resident": True, "is_skip_bypass": False}],
        "mermaid": 'flowchart LR\n    K1["K1: Stage 1"]\n    K2["K2: Stage 2"]\n    K1 -->|"t1"| K2',
        "d2k_agent_prompt": "### L1: Invariants\n- ok\n\n### L2: Contracts\n- K1, K2\n\n### L3: Guardrails\n- parity",
    }

    fake_pl = types.SimpleNamespace(
        GPU_PRESETS={"rtx5090_measured": "RTX5090-measured"},
        parse_device_spec=lambda d: (d, 1),
        plan_fusion_blueprint=lambda *a, **kw: dict(base_bp),
        lint_triton_kernel=lambda shim, **kw: {
            "kernel": shim.__name__,
            "device": "RTX5090-measured",
            "waves": 1,
            "wave_efficiency": 0.058,
            "est_smem_kb": 144.0,
            "smem_limit_kb": 100.0,
            "binding": "memory",
            "T_floor_us": 4.2,
            "warnings": [{"code": "TRITON-POW2", "severity": "medium", "message": "BLOCK_M=100 is not a power of 2"}],
        },
    )
    monkeypatch.setattr(fc.torch_guard, "load_proofline", lambda: fake_pl)

    # Normal blueprint writes all 3 review artifacts with strict finite JSON and wording boundary
    out_dir = tmp_path / "bp_stub"
    ok_bp = fc.check_proofline_blueprint(object(), (1, 64), out_dir=out_dir, name="stub_ok")
    assert ok_bp["ok"] is True and ok_bp["status"] == "ok"
    assert Path(ok_bp["artifacts"]["mermaid"]).is_file()
    assert Path(ok_bp["artifacts"]["d2k_prompt"]).is_file()
    saved_json = _strict_json_loads(Path(ok_bp["artifacts"]["blueprint_json"]).read_text(encoding="utf-8"))
    assert saved_json["est_speedup_x"] == 2.0
    assert "not report in manuscripts or summaries as an unbreakable physical limit" in saved_json["claim_boundary"]

    # Cyclic DAG mutant (`K1 -> K2 -> K1`) MUST fail!
    cyclic_bp = {
        **base_bp,
        "cut_edges": [
            *base_bp["cut_edges"],
            {"src_kernel": "K2", "dst_kernel": "K1", "tensor_id": "t2", "shape": [1, 64], "bytes_MB": 0.5, "l2_resident": True, "is_skip_bypass": False},
        ],
    }
    fake_pl.plan_fusion_blueprint = lambda *a, **kw: cyclic_bp
    cyc_res = fc.check_proofline_blueprint(object(), (1, 64), name="stub_cycle")
    assert cyc_res["ok"] is False and cyc_res["status"] == "cyclic_dag"
    assert cyc_res["counterexample"]["cycle"] == ["K1", "K2", "K1"]

    # Non-finite float (`NaN`) MUST fail (`allow_nan=False`)!
    nan_bp = {**base_bp, "est_speedup_x": float("nan")}
    fake_pl.plan_fusion_blueprint = lambda *a, **kw: nan_bp
    nan_res = fc.check_proofline_blueprint(object(), (1, 64), name="stub_nan")
    assert nan_res["ok"] is False and nan_res["status"] == "non_finite"

    # `trace_error` MUST fail!
    err_bp = {**base_bp, "status": "trace_error", "trace_error": "unsupported dynamic op", "kernels": [], "cut_edges": []}
    fake_pl.plan_fusion_blueprint = lambda *a, **kw: err_bp
    te_res = fc.check_proofline_blueprint(object(), (1, 64), name="stub_trace_err")
    assert te_res["ok"] is False and te_res["status"] == "trace_error"

    # `infeasible` warns by default (`ok=True`) and blocks under `strict=True` (`ok=False`)!
    inf_bp = {**base_bp, "status": "infeasible", "est_speedup_x": 0.0, "warnings": ["K1 exceeds SMEM"]}
    fake_pl.plan_fusion_blueprint = lambda *a, **kw: inf_bp
    inf_warn = fc.check_proofline_blueprint(object(), (1, 64), strict=False, name="stub_infeasible")
    assert inf_warn["ok"] is True and inf_warn["status"] == "infeasible" and len(inf_warn["warnings"]) >= 1
    inf_strict = fc.check_proofline_blueprint(object(), (1, 64), strict=True, name="stub_infeasible")
    assert inf_strict["ok"] is False and inf_strict["status"] == "infeasible"

    # AST discovery + Triton kernel lint works without `triton` installed (`strict=False` vs `strict=True`)
    eng_dir = tmp_path / "engine"
    eng_dir.mkdir()
    (eng_dir / "bad_kern.py").write_text(
        "import triton\n"
        "import triton.language as tl\n\n"
        "@triton.jit\n"
        "def fused_step_kernel(x_ptr, y_ptr, BLOCK_M: tl.constexpr = 100):\n"
        "    offs = tl.arange(0, BLOCK_M)\n"
        "    v = tl.load(x_ptr + offs)\n"
        "    tl.atomic_add(y_ptr + offs, v)\n",
        encoding="utf-8",
    )
    discovered = fc.discover_triton_kernels_ast(eng_dir)
    assert len(discovered) == 1 and discovered[0]["kernel"] == "fused_step_kernel"
    tl_warn = fc.check_triton_kernels(eng_dir, strict=False)
    assert tl_warn["ok"] is True and any("TRITON-POW2" in w for w in tl_warn["warnings"])
    tl_strict = fc.check_triton_kernels(eng_dir, strict=True)
    assert tl_strict["ok"] is False and any("TRITON-POW2" in e for e in tl_strict["errors"])


def test_layer4_live_proofline_v17_zero_gpu_blueprint_and_triton_cli(tmp_path):
    """End-to-end zero-GPU (`CUDA_VISIBLE_DEVICES=""`) test against live Proofline v1.7+ when available."""
    pytest.importorskip("torch")
    pl = fc.torch_guard.load_proofline()
    if pl is None or not hasattr(pl, "plan_fusion_blueprint"):
        pytest.skip("proofline >= 1.7.0 not installed in this environment")

    pkg = tmp_path / "demo_pkg"
    ref_dir = pkg / "reference"
    eng_dir = pkg / "engine"
    ref_dir.mkdir(parents=True)
    eng_dir.mkdir(parents=True)

    (ref_dir / "ops.py").write_text(
        "import torch\n"
        "import torch.nn as nn\n"
        "import torch.nn.functional as F\n\n"
        "class MultiStepSpatialBlock(nn.Module):\n"
        "    def __init__(self, c: int = 32) -> None:\n"
        "        super().__init__()\n"
        "        self.dw = nn.Conv2d(c, c, 3, padding=1, groups=c, bias=False)\n"
        "        self.pw = nn.Conv2d(c, c, 1, bias=False)\n"
        "    def forward(self, x: torch.Tensor) -> torch.Tensor:\n"
        "        h = x\n"
        "        for _ in range(4):\n"
        "            h = h + F.silu(self.dw(h) + 0.25 * x)\n"
        "        return self.pw(F.layer_norm(h, h.shape[-2:]))\n\n"
        "class BrokenTraceBlock(nn.Module):\n"
        "    def forward(self, x: torch.Tensor) -> torch.Tensor:\n"
        "        _ = x.relu()\n"
        "        raise RuntimeError('deliberate-trace-failure')\n\n"
        "class InfeasibleHeadAttention(nn.Module):\n"
        "    def forward(self, q: torch.Tensor, k: torch.Tensor, v: torch.Tensor) -> torch.Tensor:\n"
        "        return F.scaled_dot_product_attention(q, k, v)\n",
        encoding="utf-8",
    )

    (eng_dir / "triton_ops.py").write_text(
        "import triton\n"
        "import triton.language as tl\n\n"
        "@triton.autotune(configs=[triton.Config({'BLOCK_M': 256, 'BLOCK_N': 256, 'BLOCK_K': 96}, num_stages=4)], key=['M'])\n"
        "@triton.jit\n"
        "def messy_fused_kernel(x_ptr, y_ptr, M):\n"
        "    offs = tl.arange(0, 256)\n"
        "    a = tl.load(x_ptr + offs)\n"
        "    acc = tl.dot(a, a)\n"
        "    tl.atomic_add(y_ptr + offs, acc)\n",
        encoding="utf-8",
    )

    env = dict(os.environ, CUDA_VISIBLE_DEVICES="", PYTHONDONTWRITEBYTECODE="1")

    # 1. Auto-blueprint + auto-Triton-lint when sibling `engine/` has operators & headroom >= 1.15x
    out_auto = tmp_path / "audit_auto"
    proc_ok = subprocess.run(
        [
            sys.executable, "-E", "-s", "-X", "utf8", "-B",
            str(RG_SCRIPTS / "formal_check.py"),
            "--py-module", str(ref_dir / "ops.py"),
            "--proofline-target", "MultiStepSpatialBlock",
            "--input-shape", "2,32,64,64",
            "--blueprint-out", str(out_auto),
            "--triton-grid", "10",
            "--json",
        ],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc_ok.returncode == 0, proc_ok.stderr or proc_ok.stdout
    rep_ok = _strict_json_loads(proc_ok.stdout)
    assert rep_ok["ok"] is True
    by_check = {r["check"]: r for r in rep_ok["results"]}
    assert "proofline_headroom" in by_check and "proofline_blueprint" in by_check and "triton_kernel_lint" in by_check
    bp_res = by_check["proofline_blueprint"]
    assert bp_res["status"] == "ok" and bp_res["n_kernels_fused"] >= 1
    assert Path(bp_res["artifacts"]["mermaid"]).read_text(encoding="utf-8").startswith("flowchart LR")
    assert "### L1:" in Path(bp_res["artifacts"]["d2k_prompt"]).read_text(encoding="utf-8")
    assert any("TRITON-WAVE" in w for w in rep_ok["warnings"])
    assert any("TRITON-POW2" in w for w in rep_ok["warnings"])
    assert any("TRITON-SMEM" in w for w in rep_ok["warnings"])
    assert any("TRITON-ATOMIC" in w for w in rep_ok["warnings"])
    assert any("TRITON-MASK" in w for w in rep_ok["warnings"])

    # 2. `--strict` promotes static `@triton.jit` warnings to blocking exit code 1
    proc_strict_tl = subprocess.run(
        [
            sys.executable, "-E", "-s", "-X", "utf8", "-B",
            str(RG_SCRIPTS / "formal_check.py"),
            "--triton-lint", str(eng_dir),
            "--triton-grid", "10",
            "--strict",
            "--json",
        ],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc_strict_tl.returncode == 1
    assert _strict_json_loads(proc_strict_tl.stdout)["ok"] is False

    # 3. `trace_error` is strictly blocked (`returncode == 1`)
    proc_err = subprocess.run(
        [
            sys.executable, "-E", "-s", "-X", "utf8", "-B",
            str(RG_SCRIPTS / "formal_check.py"),
            "--py-module", str(ref_dir / "ops.py"),
            "--proofline-target", "BrokenTraceBlock",
            "--input-shape", "1,16",
            "--blueprint",
            "--no-auto-triton-lint",
            "--blueprint-out", str(tmp_path / "audit_err"),
            "--json",
        ],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc_err.returncode == 1
    rep_err = _strict_json_loads(proc_err.stdout)
    assert rep_err["ok"] is False
    assert any("trace_error" in e or "deliberate-trace-failure" in e for e in rep_err["errors"])

    # 4. `status == "infeasible"` warns by default (`returncode == 0`) and blocks under `--strict` (`returncode == 1`)
    base_inf_cmd = [
        sys.executable, "-E", "-s", "-X", "utf8", "-B",
        str(RG_SCRIPTS / "formal_check.py"),
        "--py-module", str(ref_dir / "ops.py"),
        "--proofline-target", "InfeasibleHeadAttention",
        "--input-shape", "1,1,64,2048;1,1,64,2048;1,1,64,2048",
        "--device", "m4_max",
        "--blueprint",
        "--no-auto-triton-lint",
        "--blueprint-out", str(tmp_path / "audit_inf"),
        "--json",
    ]
    proc_inf_warn = subprocess.run(base_inf_cmd, cwd=str(tmp_path), env=env, capture_output=True, text=True, encoding="utf-8", check=False)
    assert proc_inf_warn.returncode == 0, proc_inf_warn.stderr or proc_inf_warn.stdout
    rep_inf_warn = _strict_json_loads(proc_inf_warn.stdout)
    assert rep_inf_warn["ok"] is True
    assert any("status='infeasible'" in w for w in rep_inf_warn["warnings"])

    proc_inf_strict = subprocess.run([*base_inf_cmd, "--strict"], cwd=str(tmp_path), env=env, capture_output=True, text=True, encoding="utf-8", check=False)
    assert proc_inf_strict.returncode == 1
    assert _strict_json_loads(proc_inf_strict.stdout)["ok"] is False
    assert not list(pkg.rglob("*.pyc")) and not list(pkg.rglob("__pycache__"))


def test_layer4_stub_emit_tensorlean_and_verify_ptx_strict_matrix(tmp_path, monkeypatch):
    """Pure-CPU stub test covering --emit-tensorlean, fp_error_bound, trace_error, and verify-ptx --strict rules."""
    import types

    seen_bp_kwargs: dict[str, object] = {}

    def fake_plan_blueprint(*_args, **kwargs):
        seen_bp_kwargs.update(kwargs)
        tl_spec = (
            "-- Auto-generated Spec.KernelSpec skeleton\nnamespace Spec_Stub\nend Spec_Stub\n"
            if kwargs.get("emit_tensorlean")
            else None
        )
        return {
            "status": "ok",
            "phase": "eval",
            "model": "StubBlock",
            "device": "RTX5090-measured",
            "dtype": "bf16",
            "eval_mode": True,
            "n_ops_unfused": 4,
            "n_kernels_fused": 1,
            "HBM_unfused_MB": 8.0,
            "HBM_fused_MB": 2.0,
            "HBM_reduction_x": 4.0,
            "T_unfused_est_us": 12.0,
            "T_fused_est_us": 4.0,
            "est_speedup_x": 3.0,
            "eval_cached_subgraphs": [],
            "warnings": [],
            "kernels": [
                {
                    "kernel_id": "K1",
                    "backend": "triton_gemm_epilogue",
                    "title": "Fused GEMM + SiLU",
                    "tile_config": {"BLOCK_M": 128, "BLOCK_N": 128, "BLOCK_K": 64},
                    "est_smem_kb": 32.0,
                    "smem_limit_kb": 100.0,
                    "est_regs_per_thread": 64,
                    "est_occupancy_pct": 50.0,
                    "register_spill_risk": "low",
                    "T_unfused_us": 12.0,
                    "T_fused_us": 4.0,
                    "infeasible": False,
                    "fp_error_bound": {
                        "status": "available",
                        "kind": "gemm",
                        "dtype": "bf16",
                        "accum_dtype": "fp32",
                        "atol": 0.0088,
                        "rtol": 0.00390625,
                        "max_total_error": 9.0088,
                    },
                }
            ],
            "cut_edges": [],
            "mermaid": 'flowchart LR\n    K1["K1: Fused GEMM"]',
            "d2k_agent_prompt": "### L1: Invariants\n- parity",
            "tensorlean_spec": tl_spec,
        }

    def fake_verify_ptx(ptx_src, **_kw):
        text = Path(ptx_src).read_text(encoding="utf-8") if isinstance(ptx_src, Path) else str(ptx_src)
        if "INCONCLUSIVE" in text:
            return {
                "status": "inconclusive",
                "ok": False,
                "analysis_complete": False,
                "solver_backend": "z3",
                "kernels": [{"name": "k_inc", "analysis_complete": False, "fp_error_bound": {"status": "unavailable"}}],
                "findings": [],
                "summary": {"n_high": 0, "n_medium": 0, "n_low": 0, "has_z3_counterexample": False},
            }
        if "BAD_RACE" in text:
            return {
                "status": "fail",
                "ok": False,
                "analysis_complete": True,
                "solver_backend": "z3",
                "kernels": [{"name": "bad_race", "analysis_complete": True, "fp_error_bound": {"status": "unavailable"}}],
                "findings": [
                    {
                        "code": "PTX-SMEM-RACE",
                        "category": "race",
                        "severity": "high",
                        "kernel": "bad_race",
                        "line": 7,
                        "message": "Unprotected shared-memory write across threads.",
                        "counterexample": None,
                    }
                ],
                "summary": {"n_high": 1, "n_medium": 0, "n_low": 0, "has_z3_counterexample": False},
            }
        return {
            "status": "pass",
            "ok": True,
            "analysis_complete": True,
            "solver_backend": "z3",
            "kernels": [
                {
                    "name": "clean_ptx",
                    "analysis_complete": True,
                    "fp_error_bound": {"status": "available", "atol": 1e-6, "rtol": 1e-5, "max_total_error": 1e-4},
                }
            ],
            "findings": [],
            "summary": {"n_high": 0, "n_medium": 0, "n_low": 0, "has_z3_counterexample": False},
        }

    def fake_verify_triton(kernel_obj, **_kw):
        kname = getattr(kernel_obj, "__name__", "kern")
        if "overflow" in kname:
            return {
                "status": "fail",
                "ok": False,
                "kernel": kname,
                "solver_backend": "z3",
                "fp_error_bound": {"status": "available", "atol": 0.0, "rtol": 0.00390625, "max_total_error": 0.02},
                "ptx_audit": None,
                "findings": [
                    {
                        "code": "Z3-INT32-OFFSET",
                        "category": "z3_int32_overflow",
                        "severity": "high",
                        "kernel": kname,
                        "line": 6,
                        "message": "32-bit pointer offset overflows signed int32.",
                        "counterexample": {"pids": {0: 64}, "wrapped_offset_i32": -2147483648, "solver": "z3"},
                    }
                ],
                "summary": {"n_high": 1, "n_medium": 0, "n_low": 0, "has_z3_counterexample": True},
            }
        return {
            "status": "pass",
            "ok": True,
            "kernel": kname,
            "solver_backend": "z3",
            "fp_error_bound": {"status": "available", "atol": 0.0, "rtol": 0.00390625, "max_total_error": 0.02},
            "ptx_audit": None,
            "findings": [],
            "summary": {"n_high": 0, "n_medium": 0, "n_low": 0, "has_z3_counterexample": False},
        }

    fake_pl = types.SimpleNamespace(
        GPU_PRESETS={"rtx5090_measured": types.SimpleNamespace(arch="sm_120", name="RTX5090-measured")},
        parse_device_spec=lambda d: (d, 1),
        plan_fusion_blueprint=fake_plan_blueprint,
        verify_ptx_kernel=fake_verify_ptx,
        verify_triton_kernel=fake_verify_triton,
    )
    monkeypatch.setattr(fc.torch_guard, "load_proofline", lambda: fake_pl)

    # 1. Blueprint with emit_tensorlean=True writes .tensorlean.lean & preserves fp_error_bound
    bp_dir = tmp_path / "bp_tl"
    bp_ok = fc.check_proofline_blueprint(object(), (2, 64), emit_tensorlean=True, out_dir=bp_dir, name="tl_demo")
    assert bp_ok["ok"] is True and bp_ok["tensorlean_emitted"] is True
    assert seen_bp_kwargs.get("emit_tensorlean") is True
    assert bp_ok["kernels_summary"][0]["fp_error_bound"]["status"] == "available"
    lean_art = Path(bp_ok["artifacts"]["tensorlean_spec"])
    assert lean_art.is_file() and "Spec.KernelSpec" in lean_art.read_text(encoding="utf-8")
    bp_json = _strict_json_loads(Path(bp_ok["artifacts"]["blueprint_json"]).read_text(encoding="utf-8"))
    assert bp_json["kernels"][0]["fp_error_bound"]["max_total_error"] == pytest.approx(9.0088)

    fake_pl.plan_fusion_blueprint = lambda *_a, **_kw: {
        "status": "trace_error",
        "trace_error": "dynamic control flow",
        "est_speedup_x": 0.0,
        "HBM_unfused_MB": 0.0,
        "HBM_fused_MB": 0.0,
        "HBM_reduction_x": 1.0,
        "T_unfused_est_us": 0.0,
        "T_fused_est_us": 0.0,
        "kernels": [],
        "cut_edges": [],
        "tensorlean_spec": None,
    }
    te_bp = fc.check_proofline_blueprint(object(), (2, 64), emit_tensorlean=True, name="tl_trace_err")
    assert te_bp["ok"] is False and te_bp["status"] == "trace_error"

    # 2. PTX race + Triton int32 overflow: advisory by default, hard-fail under strict=True
    bad_ptx = tmp_path / "bad.ptx"
    bad_ptx.write_text("// BAD_RACE\n.entry bad_race() { ret; }\n", encoding="utf-8")
    inc_ptx = tmp_path / "inc.ptx"
    inc_ptx.write_text("// INCONCLUSIVE\n.entry k_inc() { ret; }\n", encoding="utf-8")
    clean_ptx = tmp_path / "clean.ptx"
    clean_ptx.write_text(".entry clean_ptx() { ret; }\n", encoding="utf-8")
    kern_py = tmp_path / "triton_kern.py"
    kern_py.write_text(
        "import triton\nimport triton.language as tl\n\n"
        "@triton.jit\ndef buggy_overflow_kernel(x_ptr):\n    pass\n\n"
        "@triton.jit\ndef clean_vec_kernel(x_ptr):\n    pass\n",
        encoding="utf-8",
    )

    adv_ptx = fc.check_verify_ptx(bad_ptx, strict=False)
    assert adv_ptx["ok"] is True and adv_ptx["status"] == "fail"
    assert any(f["code"] == "PTX-SMEM-RACE" for f in adv_ptx["findings"])
    strict_ptx = fc.check_verify_ptx(bad_ptx, strict=True)
    assert strict_ptx["ok"] is False and "PTX-SMEM-RACE" in strict_ptx["error"]

    adv_triton = fc.check_verify_ptx(f"{kern_py}:buggy_overflow_kernel", strict=False)
    assert adv_triton["ok"] is True and adv_triton["findings"][0]["counterexample"]["solver"] == "z3"
    strict_triton = fc.check_verify_ptx(f"{kern_py}:buggy_overflow_kernel", strict=True)
    assert strict_triton["ok"] is False and strict_triton["counterexample"]["wrapped_offset_i32"] == -2147483648

    # 3. analysis_complete == False / status == "inconclusive" or missing target fails under strict=True
    inc_res = fc.check_verify_ptx(inc_ptx, strict=True)
    assert inc_res["ok"] is False and inc_res["analysis_complete"] is False and inc_res["status"] == "inconclusive"
    miss_res = fc.check_verify_ptx(tmp_path / "missing.ptx", strict=True)
    assert miss_res["ok"] is False and miss_res["status"] == "parse_error" and miss_res["analysis_complete"] is False

    # 4. Clean PTX and clean Triton controls pass under strict=True
    ok_ptx = fc.check_verify_ptx(clean_ptx, strict=True)
    assert ok_ptx["ok"] is True and ok_ptx["status"] == "pass" and ok_ptx["analysis_complete"] is True
    assert "not report in manuscripts or summaries as a complete formal PTX proof" in ok_ptx["claim_boundary"]
    ok_triton = fc.check_verify_ptx(f"{kern_py}:clean_vec_kernel", strict=True)
    assert ok_triton["ok"] is True and ok_triton["status"] == "pass" and ok_triton["fp_error_bounds"][0]["fp_error_bound"]["status"] == "available"

    # 5. Astra fail-closed guards under strict=True: syntax error in .py, 0 kernels in dir, missing tensorlean_spec, missing proofline
    syntax_bad_py = tmp_path / "syntax_err_kern.py"
    syntax_bad_py.write_text("def broken(:\n    pass\n", encoding="utf-8")
    syn_res = fc.check_verify_ptx(syntax_bad_py, strict=True)
    assert syn_res["ok"] is False and syn_res["status"] == "parse_error"

    empty_dir = tmp_path / "empty_engine"
    empty_dir.mkdir()
    assert fc.check_verify_ptx(empty_dir, strict=False)["ok"] is True
    assert fc.check_verify_ptx(empty_dir, strict=True)["ok"] is False

    # emit_tensorlean=True with old proofline returning tensorlean_spec=None fails under strict=True
    fake_pl.plan_fusion_blueprint = lambda *_a, **_kw: {
        "status": "ok",
        "est_speedup_x": 1.3,
        "HBM_unfused_MB": 2.0,
        "HBM_fused_MB": 1.0,
        "HBM_reduction_x": 2.0,
        "T_unfused_est_us": 10.0,
        "T_fused_est_us": 7.5,
        "kernels": [],
        "cut_edges": [],
        "tensorlean_spec": None,
    }
    assert fc.check_proofline_blueprint(object(), (2, 64), emit_tensorlean=True, strict=True)["ok"] is False

    monkeypatch.setattr(fc.torch_guard, "load_proofline", lambda: None)
    assert fc.check_verify_ptx(clean_ptx, strict=True)["ok"] is False
    assert fc.check_proofline_blueprint(object(), (2, 64), strict=True)["ok"] is False


def test_layer4_live_proofline_v18_zero_gpu_tensorlean_and_verify_ptx_cli(tmp_path):
    """End-to-end zero-GPU (`CUDA_VISIBLE_DEVICES=""`) test against live Proofline v1.8+ (--emit-tensorlean & --verify-ptx)."""
    pytest.importorskip("torch")
    pl = fc.torch_guard.load_proofline()
    if pl is None or not (hasattr(pl, "verify_ptx_kernel") and hasattr(pl, "verify_triton_kernel")):
        pytest.skip("proofline >= 1.8.0 not installed in this environment")

    env = dict(os.environ, CUDA_VISIBLE_DEVICES="", PYTHONDONTWRITEBYTECODE="1")
    ref_py = tmp_path / "ref_ops.py"
    ref_py.write_text(
        "import torch\nimport torch.nn as nn\nimport torch.nn.functional as F\n\n"
        "class FusedMLPBlock(nn.Module):\n"
        "    def __init__(self):\n"
        "        super().__init__()\n"
        "        self.fc1 = nn.Linear(64, 128, bias=False)\n"
        "        self.fc2 = nn.Linear(128, 64, bias=False)\n"
        "    def forward(self, x: torch.Tensor) -> torch.Tensor:\n"
        "        return self.fc2(F.silu(self.fc1(x)))\n\n"
        "class UntraceableBlock(nn.Module):\n"
        "    def forward(self, x: torch.Tensor) -> torch.Tensor:\n"
        "        raise RuntimeError('trace-fail-v18')\n",
        encoding="utf-8",
    )

    bad_ptx = tmp_path / "race_bug.ptx"
    bad_ptx.write_text(
        ".version 8.0\n.target sm_90a\n.address_size 64\n"
        ".visible .entry bad_race(.param .u64 p) {\n"
        "    .reg .u32 %r<4>;\n"
        "    .shared .align 4 .b8 smem[256];\n"
        "    mov.u32 %r1, %tid.x;\n"
        "    st.shared.u32 [smem], %r1;\n"
        "    bar.sync 1;\n"
        "    ret;\n"
        "}\n",
        encoding="utf-8",
    )
    clean_ptx = tmp_path / "clean_ctrl.ptx"
    clean_ptx.write_text(
        ".version 8.0\n.target sm_90a\n.address_size 64\n"
        ".visible .entry clean_nop(.param .u64 p) {\n"
        "    ret;\n"
        "}\n",
        encoding="utf-8",
    )
    kern_py = tmp_path / "triton_kernels.py"
    kern_py.write_text(
        "import triton\nimport triton.language as tl\n\n"
        "@triton.jit\n"
        "def buggy_overflow_kernel(x_ptr, y_ptr, BLOCK: tl.constexpr = 128):\n"
        "    pid = tl.program_id(0)\n"
        "    offs = pid * 33554432 + tl.arange(0, BLOCK)\n"
        "    v = tl.load(x_ptr + offs)\n"
        "    tl.store(y_ptr + offs, v)\n\n"
        "@triton.jit\n"
        "def clean_vec_kernel(x_ptr, y_ptr, n_elements, BLOCK: tl.constexpr = 128):\n"
        "    pid = tl.program_id(0).to(tl.int64)\n"
        "    offs = pid * BLOCK + tl.arange(0, BLOCK)\n"
        "    mask = offs < n_elements\n"
        "    v = tl.load(x_ptr + offs, mask=mask, other=0.0)\n"
        "    tl.store(y_ptr + offs, v + 1.0, mask=mask)\n",
        encoding="utf-8",
    )

    def _run_cli(*cli_args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(RG_SCRIPTS / "formal_check.py"), *cli_args, "--json"],
            cwd=str(tmp_path),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )

    # 1. Normal blueprint + --emit-tensorlean writes Mermaid, JSON w/ fp_error_bound, D2K, and .tensorlean.lean
    bp_out = tmp_path / "bp_v18"
    p_bp = _run_cli(
        "--py-module", str(ref_py),
        "--proofline-target", "FusedMLPBlock",
        "--input-shape", "2,64",
        "--blueprint",
        "--emit-tensorlean",
        "--blueprint-out", str(bp_out),
    )
    assert p_bp.returncode == 0, p_bp.stderr or p_bp.stdout
    rep_bp = _strict_json_loads(p_bp.stdout)
    bp_item = next(r for r in rep_bp["results"] if r["check"] == "proofline_blueprint")
    assert bp_item["tensorlean_emitted"] is True
    assert bp_item["kernels_summary"][0]["fp_error_bound"]["status"] == "available"
    lean_file = Path(bp_item["artifacts"]["tensorlean_spec"])
    assert lean_file.is_file() and "Spec.KernelSpec" in lean_file.read_text(encoding="utf-8")

    # 2. trace_error is intercepted (returncode == 1)
    p_te = _run_cli(
        "--py-module", str(ref_py),
        "--proofline-target", "UntraceableBlock",
        "--input-shape", "2,64",
        "--blueprint",
        "--emit-tensorlean",
    )
    assert p_te.returncode == 1
    assert any("trace_error" in e or "trace-fail-v18" in e for e in _strict_json_loads(p_te.stdout)["errors"])

    # 3. Buggy PTX race & Triton int32 overflow: default summarizes (rc=0), --strict fails (rc=1)
    p_adv = _run_cli("--verify-ptx", str(bad_ptx), "--verify-ptx", f"{kern_py}:buggy_overflow_kernel", "--max-dim", "131072")
    assert p_adv.returncode == 0, p_adv.stderr or p_adv.stdout
    rep_adv = _strict_json_loads(p_adv.stdout)
    all_codes = {f["code"] for r in rep_adv["results"] for f in r["findings"]}
    assert "PTX-SMEM-RACE" in all_codes and "Z3-INT32-OFFSET" in all_codes

    p_strict_ptx = _run_cli("--verify-ptx", str(bad_ptx), "--strict")
    assert p_strict_ptx.returncode == 1
    p_strict_tri = _run_cli("--verify-ptx", f"{kern_py}:buggy_overflow_kernel", "--max-dim", "131072", "--strict")
    assert p_strict_tri.returncode == 1
    rep_strict_tri = _strict_json_loads(p_strict_tri.stdout)
    assert rep_strict_tri["results"][0]["counterexample"]["solver"] == "z3"

    # 4. Clean PTX & clean Triton controls pass under --strict (rc=0) with zero .pyc residue
    p_clean = _run_cli(
        "--verify-ptx", str(clean_ptx),
        "--verify-ptx", f"{kern_py}:clean_vec_kernel",
        "--max-dim", "131072",
        "--strict",
    )
    assert p_clean.returncode == 0, p_clean.stderr or p_clean.stdout
    rep_clean = _strict_json_loads(p_clean.stdout)
    assert rep_clean["ok"] is True
    assert all(r["status"] == "pass" and r["analysis_complete"] is True for r in rep_clean["results"])
    assert not list(tmp_path.rglob("*.pyc")) and not list(tmp_path.rglob("__pycache__"))


def test_modular_formal_lib_lean_scan_import_error_and_hardware_defaults(tmp_path, monkeypatch):
    """Verify shared formal_lib/lean_scan.py, explicit ImportError reporting, and neutral hardware defaults."""
    import types

    # 1. Shared formal_lib/lean_scan.py catches all bypasses and is shared by program.py (no duplicate scanner)
    from formal_lib import lean_scan
    prog_mod = _load("program_lean_check", RG_SCRIPTS / "program.py")
    assert not hasattr(prog_mod, "_strip_lean_comments_and_strings")

    for bad_src, expected_tok in (
        ("theorem t : True := by native_decide\n", "native_decide"),
        ("@[implemented_by foo]\ndef bar := 1\n", "implemented_by"),
        ("@[extern \"c_fn\"]\ndef ext_fn := 1\n", "extern"),
        ("unsafe def cheat := 1\n", "unsafe"),
    ):
        scan = lean_scan.scan_lean_source(bad_src)
        assert scan["bypasses"] and scan["bypasses"][0]["token"] == expected_tok

    # Unclosed comment is caught cleanly
    assert lean_scan.scan_lean_source("/- unclosed comment\ntheorem t : True := trivial\n")["unclosed_depth"] == 1

    # Clean nested comment passes with zero bypasses
    clean_scan = lean_scan.scan_lean_source("/- /- nested sorry unsafe -/ -/\ntheorem ok_t (n : Nat) : n = n := rfl\n")
    assert clean_scan["unclosed_depth"] == 0 and clean_scan["bypasses"] == [] and clean_scan["theorems"] == ["ok_t"]

    # 2. ImportError while loading code_ref in check_contraction_ball is surfaced explicitly (never swallowed!)
    broken_ref = tmp_path / "missing_dep_ref.py"
    broken_ref.write_text(
        "import nonexistent_pkg_for_test_xyz\n"
        "GAMMA = 0.25\n"
        "def step(z):\n"
        "    return GAMMA * z\n",
        encoding="utf-8",
    )
    res_auto = fc.check_contraction_ball(code_ref=broken_ref, gamma_symbol="GAMMA")
    assert res_auto["ok"] is True
    assert res_auto["empirical_step_skipped"] is True
    assert "nonexistent_pkg_for_test_xyz" in res_auto["empirical_step_skip_reason"]
    assert res_auto["warnings"] and "nonexistent_pkg_for_test_xyz" in res_auto["warnings"][0]

    # Explicit step_symbol fails closed on ImportError
    res_explicit = fc.check_contraction_ball(code_ref=broken_ref, gamma_symbol="GAMMA", step_symbol="step")
    assert res_explicit["ok"] is False and "nonexistent_pkg_for_test_xyz" in res_explicit["error"]

    # 3. Default hardware profile is neutral (not hardcoded rtx5090_measured), respects RDS_DEFAULT_HARDWARE,
    #    and explicit --hardware / device='rtx5090_measured' still works when passed.
    monkeypatch.delenv("RDS_DEFAULT_HARDWARE", raising=False)
    fake_presets = types.SimpleNamespace(
        GPU_PRESETS={"a100": "A100", "h100": "H100", "rtx5090_measured": "RTX5090-measured"}
    )
    assert fc.resolve_default_hardware(fake_presets) == "a100"
    monkeypatch.setenv("RDS_DEFAULT_HARDWARE", "h100")
    assert fc.resolve_default_hardware(fake_presets) == "h100"
    assert fc.resolve_default_hardware(fake_presets, "rtx5090_measured") == "rtx5090_measured"
    parsed_args = fc._build_parser().parse_args(["--hardware", "rtx5090_measured", "--z3-contraction", "gamma=0.25"])
    assert parsed_args.device == "rtx5090_measured"
