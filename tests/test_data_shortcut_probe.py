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
