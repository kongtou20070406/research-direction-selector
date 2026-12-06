import importlib.util
from pathlib import Path

import numpy as np

SCRIPT = Path(__file__).resolve().parents[1] / "skills/research-gate/scripts/data_shortcut_probe.py"
SPEC = importlib.util.spec_from_file_location("data_shortcut_probe", SCRIPT)
probe = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(probe)


def test_catches_closed_loop_action_policy_shortcut_vs_open_loop_eval(tmp_path):
    rng = np.random.default_rng(42)
    n, t, d = 240, 16, 2

    # Train: closed-loop state-tracking actions a_t = 0.8 * (s_t - s_0) + noise -> leaks intermediate displacement!
    s_tr = np.zeros((n, t + 1, d))
    a_tr = np.zeros((n, t, d))
    s_tr[:, 0] = rng.normal(size=(n, d))
    drift_tr = rng.normal(scale=0.35, size=(n, t, d))
    for k in range(t):
        disp = s_tr[:, k] - s_tr[:, 0]
        a_tr[:, k] = 0.8 * disp + rng.normal(scale=0.25, size=(n, d))
        s_tr[:, k + 1] = s_tr[:, k] + 0.15 * a_tr[:, k] + drift_tr[:, k]

    # Eval: open-loop counterfactual actions sampled independently of intermediate state drift
    s_ev = np.zeros((n, t + 1, d))
    a_ev = rng.normal(scale=0.5, size=(n, t, d))
    s_ev[:, 0] = rng.normal(size=(n, d))
    drift_ev = rng.normal(scale=0.35, size=(n, t, d))
    for k in range(t):
        s_ev[:, k + 1] = s_ev[:, k] + 0.15 * a_ev[:, k] + drift_ev[:, k]

    tr_path = tmp_path / "train.npz"
    ev_path = tmp_path / "eval.npz"
    np.savez(tr_path, states=s_tr, actions=a_tr)
    np.savez(ev_path, states=s_ev, actions=a_ev)

    assert probe.main(["--train", str(tr_path), "--eval", str(ev_path)]) == 1
    rep = probe.probe_arrays(s_tr, a_tr, s_ev, a_ev)
    assert rep["ok"] is False
    assert rep["steps"][-1]["train_step_action_disp_corr"] > 0.6
    assert rep["steps"][-1]["eval_step_action_disp_corr"] < 0.35


def test_passes_matched_open_loop_distributions(tmp_path):
    rng = np.random.default_rng(7)
    n, t, d = 200, 16, 2
    for name, seed_arr in (("tr.npz", rng), ("ev.npz", rng)):
        s = np.zeros((n, t + 1, d))
        a = seed_arr.normal(scale=0.4, size=(n, t, d))
        for k in range(t):
            s[:, k + 1] = s[:, k] + 0.2 * a[:, k] + seed_arr.normal(scale=0.3, size=(n, d))
        np.savez(tmp_path / name, states=s, actions=a)

    assert probe.main(["--train", str(tmp_path / "tr.npz"), "--eval", str(tmp_path / "ev.npz")]) == 0


def test_stage2_oof_leak_and_tuning_stall_gates(tmp_path):
    assert probe.main(["--check-oof-gap", "--train-score", "0.99", "--val-score", "0.656"]) == 1
    assert probe.main(["--check-oof-gap", "--train-score", "0.84", "--val-score", "0.80"]) == 0

    stalled = tmp_path / "stalled.jsonl"
    stalled.write_text('{"val_score": 97.10}\n{"val_score": 97.102}\n{"val_score": 97.104}\n', encoding="utf-8")
    assert probe.main(["--check-stall-history", str(stalled), "--min-delta", "0.05"]) == 1

    improving = tmp_path / "improving.jsonl"
    improving.write_text('{"val_score": 97.10}\n{"val_score": 97.30}\n{"val_score": 97.65}\n', encoding="utf-8")
    assert probe.main(["--check-stall-history", str(improving), "--min-delta", "0.05"]) == 0


def test_stage2_table_plan_gate_blocks_incomplete_and_exempts_explore(tmp_path):
    assert probe.main(["--stage", "explore"]) == 0
    assert probe.main(["--stage", "stage1"]) == 0

    incomplete = tmp_path / "incomplete_card.md"
    incomplete.write_text("# Card 099\nRun another training sweep on our model.\n", encoding="utf-8")
    rep_bad = probe.check_stage2_table_plan(incomplete, stage="stage2")
    assert rep_bad["ok"] is False
    assert {"table_or_claim_ref", "matched_baselines", "metric_direction", "seed_or_compute_protocol"} <= set(rep_bad["missing"])
    assert probe.main(["--check-table-plan", str(incomplete)]) == 1

    complete = tmp_path / "TABLE_PLAN.md"
    complete.write_text(
        "# Table 1 Main Comparison\n"
        "- Primary metric: F1 (↑) and latency (ms ↓) across 3-seed FP32 runs.\n"
        "- Matched baselines: U-Net, T=1 control, and Hard-Window ablation.\n",
        encoding="utf-8",
    )
    assert probe.check_stage2_table_plan(complete, stage="stage2")["ok"] is True
    assert probe.main(["--check-table-plan", str(complete)]) == 0
    assert probe.check_stage2_table_plan(None, stage="stage2", repo_root=tmp_path)["ok"] is True


def test_torch_guard_check_data_shortcuts_and_stdlib_lazy_import(tmp_path):
    import importlib.util
    import subprocess
    import sys

    guard_path = Path(__file__).resolve().parents[1] / "skills/research-gate/scripts/torch_guard.py"
    gspec = importlib.util.spec_from_file_location("torch_guard", guard_path)
    guard = importlib.util.module_from_spec(gspec)
    gspec.loader.exec_module(guard)

    rng = np.random.default_rng(11)
    n, t, d = 160, 10, 2
    s_tr = np.zeros((n, t + 1, d))
    a_tr = np.zeros((n, t, d))
    s_tr[:, 0] = rng.normal(size=(n, d))
    for k in range(t):
        a_tr[:, k] = 0.85 * (s_tr[:, k] - s_tr[:, 0]) + rng.normal(scale=0.2, size=(n, d))
        s_tr[:, k + 1] = s_tr[:, k] + 0.15 * a_tr[:, k] + rng.normal(scale=0.3, size=(n, d))
    s_ev = np.zeros((n, t + 1, d))
    a_ev = rng.normal(scale=0.5, size=(n, t, d))
    for k in range(t):
        s_ev[:, k + 1] = s_ev[:, k] + 0.15 * a_ev[:, k] + rng.normal(scale=0.3, size=(n, d))
    tr_p, ev_p = tmp_path / "tr.npz", tmp_path / "ev.npz"
    np.savez(tr_p, states=s_tr, actions=a_tr)
    np.savez(ev_p, states=s_ev, actions=a_ev)

    rep = guard.check_data_shortcuts(tr_p, ev_p)
    assert rep["ok"] is False and rep["state_key"] == "states" and rep["action_key"] == "actions"
    ok_rep = guard.check_data_shortcuts(ev_p, ev_p)
    assert ok_rep["ok"] is True

    # Pure-stdlib import (with numpy blocked) still runs table-plan, OOF-gap, and stall checks
    code = (
        "import importlib.util, sys; from pathlib import Path; "
        "sys.modules['numpy'] = None; "
        f"spec = importlib.util.spec_from_file_location('dsp_stdlib', Path({str(SCRIPT)!r})); "
        "mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod); "
        "assert mod.check_stage2_oof_leak(28.2, 28.0)['ok'] is True; "
        "assert mod.check_tuning_stall([0.8, 0.79, 0.8, 0.79, 0.8])['ok'] is False; "
        "assert mod.check_stage2_table_plan(None, stage='explore')['ok'] is True"
    )
    proc = subprocess.run([sys.executable, "-E", "-s", "-X", "utf8", "-B", "-c", code], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr


def test_table_plan_drops_notebook_fallback_fixes_regexes_and_cli_runs_all_modes(tmp_path, capsys):
    # NOTEBOOK.md alone must NOT silently satisfy Stage-2 table-plan auto-discovery
    nb_only = tmp_path / "nb_only"
    nb_only.mkdir()
    (nb_only / "NOTEBOOK.md").write_text("# Note\n主表 基线 ↑ FP32\n", encoding="utf-8")
    miss = probe.check_stage2_table_plan(None, stage="stage2", repo_root=nb_only)
    assert miss["ok"] is False and miss["missing"] == ["table_plan_file"]

    # Valid LaTeX/plural/E[T]/100ms/GFLOPs card must pass all 4 checks
    latex_card = tmp_path / "card_latex.md"
    latex_card.write_text(
        "\\begin{table}\n"
        "Claims verified against matched baselines, controls, and ablations.\n"
        "Primary metric: RMSE (lower better), budget E[T] at 100ms and 12 GFLOPs.\n",
        encoding="utf-8",
    )
    rep_ok = probe.check_stage2_table_plan(latex_card, stage="stage2")
    assert rep_ok["ok"] is True and rep_ok["missing"] == []

    # Combined CLI modes execute ALL requested checks instead of early-returning on the first passing flag
    rc = probe.main([
        "--check-table-plan", str(latex_card),
        "--check-oof-gap", "--train-score", "0.99", "--val-score", "0.50",
    ])
    out = capsys.readouterr().out
    assert rc == 1
    assert '"stage2_table_plan"' in out and '"stage2_oof_leak"' in out

    # Missing-args error mentions --check-table-plan
    import pytest
    with pytest.raises(SystemExit):
        probe.main([])
    assert "--check-table-plan" in capsys.readouterr().err


def test_scale_aware_oof_leak_and_running_best_stall():
    # Tiny-loss MSE 40x memorization leak MUST fail; matched tiny MSE MUST pass
    assert probe.check_stage2_oof_leak(0.001, 0.04, higher_is_better=False)["ok"] is False
    assert probe.check_stage2_oof_leak(0.04, 0.042, higher_is_better=False)["ok"] is True

    # Large-scale PSNR 0.2 dB gap MUST pass; severe PSNR memorization MUST fail
    assert probe.check_stage2_oof_leak(28.2, 28.0, higher_is_better=True)["ok"] is True
    assert probe.check_stage2_oof_leak(36.0, 28.0, higher_is_better=True)["ok"] is False

    # Alternating oscillation must NOT bypass check_tuning_stall
    osc = probe.check_tuning_stall([0.80, 0.79, 0.80, 0.79, 0.80], min_delta=0.005, window=2)
    assert osc["ok"] is False
    osc_low = probe.check_tuning_stall(
        [0.20, 0.22, 0.20, 0.22, 0.20], min_delta=0.005, window=2, higher_is_better=False
    )
    assert osc_low["ok"] is False
    # Genuine improvement over running best passes
    assert probe.check_tuning_stall([0.80, 0.79, 0.82], min_delta=0.005, window=2)["ok"] is True
    # NaN in stall history fails closed
    assert probe.check_tuning_stall([0.80, float("nan"), 0.80], min_delta=0.005, window=2)["ok"] is False

    # Symmetric shortcut (BOTH train and eval leak a_t = s_t with R^2 -> 1.0, gap == 0) MUST fail closed!
    rng = np.random.default_rng(99)
    s_both = rng.normal(size=(64, 9, 2))
    a_both = s_both[:, :-1, :].copy()
    sym_rep = probe.probe_arrays(s_both, a_both, s_both.copy(), a_both.copy())
    assert sym_rep["ok"] is False and sym_rep["worst_abs_policy_r2"] > 0.95


def test_stage2_table_plan_supports_bf16_llm_vlm_and_scopes_rl_tokens(tmp_path):
    import json
    import pytest

    # 1. Positive: 3-seed BF16 typed JSON plan passes without hard-failing on fp32
    bf16_3seed = tmp_path / "bf16_3seed.json"
    bf16_3seed.write_text(
        json.dumps({
            "id": "Table 1",
            "metric": "mmlu",
            "direction": "max",
            "methods": ["Base-7B", "SFT-7B", "Ours-7B"],
            "n_seeds": 3,
            "precision": "bf16",
        }),
        encoding="utf-8",
    )
    assert probe.check_stage2_table_plan(bf16_3seed, stage="stage2")["ok"] is True
    assert probe.main(["--check-table-plan", str(bf16_3seed), "--dtype", "bf16"]) == 0

    # Negative mutation: explicit --dtype fp32 rejects a bf16 plan
    assert probe.main(["--check-table-plan", str(bf16_3seed), "--dtype", "fp32"]) == 1

    # 2. Positive: LLM / VLM single-seed BF16 plans pass when domain/precision are declared
    llm_plan = tmp_path / "llm_bf16.json"
    llm_plan.write_text(
        json.dumps({
            "id": "Table 1",
            "domain": "llm",
            "metric": "pass@1",
            "direction": "higher",
            "methods": ["Qwen-7B", "Llama-8B", "Ours-7B"],
            "n_seeds": 1,
            "precision": "bf16",
        }),
        encoding="utf-8",
    )
    assert probe.check_stage2_table_plan(llm_plan, stage="stage2", dtype="bf16")["ok"] is True

    # Explicit --dtype bf16 --min-seeds 1 also passes a declared 1-seed BF16 plan
    vlm_plan = tmp_path / "vlm_bf16.json"
    vlm_plan.write_text(
        json.dumps({
            "id": "Table 2",
            "metric": "vqa_acc",
            "direction": "max",
            "methods": ["CLIP-ViT", "Ours-VLM"],
            "n_seeds": 1,
            "precision": "bfloat16",
        }),
        encoding="utf-8",
    )
    assert probe.check_stage2_table_plan(vlm_plan, stage="stage2")["ok"] is False  # no domain/override/min_seeds
    assert probe.main(["--check-table-plan", str(vlm_plan), "--dtype", "bf16", "--min-seeds", "1"]) == 0

    # 3. RL-only tokens (zero-action, T=1, E[T]) do NOT satisfy generic Stage-2 Markdown plans unless rl_mode=True
    rl_only_md = tmp_path / "rl_only.md"
    rl_only_md.write_text(
        "# Table 1\n"
        "- Methods: zero-action, T=1\n"
        "- Metric: RMSE (↓)\n"
        "- Compute: E[T]\n",
        encoding="utf-8",
    )
    gen_rep = probe.check_stage2_table_plan(rl_only_md, stage="stage2")
    assert gen_rep["ok"] is False
    assert {"matched_baselines", "seed_or_compute_protocol"} <= set(gen_rep["missing"])
    assert probe.check_stage2_table_plan(rl_only_md, stage="stage2", rl_mode=True)["ok"] is True

    # 4. block_xy key is restricted to RL trajectory probe mode unless passed via --state-key
    rng = np.random.default_rng(5)
    s = np.zeros((32, 6, 2))
    a = rng.normal(scale=0.5, size=(32, 5, 2))
    for k in range(5):
        s[:, k + 1] = s[:, k] + 0.2 * a[:, k] + rng.normal(scale=0.3, size=(32, 2))
    p_rl = tmp_path / "rl_block_xy.npz"
    np.savez(p_rl, block_xy=s, actions=a)
    with pytest.raises(KeyError, match="block_xy"):
        probe.run_probe(p_rl, p_rl)
    assert probe.run_probe(p_rl, p_rl, rl_mode=True)["ok"] is True
    assert probe.run_probe(p_rl, p_rl, state_key="block_xy")["ok"] is True

    # 5. Stall detection delegates to polish_check.py (single source of truth)
    pc_mod = probe._load_polish_check_module()
    assert probe.NON_MAINLINE_ROLES is pc_mod.NON_MAINLINE_ROLES
    assert probe.check_tuning_stall([0.8, 0.801, 0.802], min_delta=0.01)["ok"] is False
