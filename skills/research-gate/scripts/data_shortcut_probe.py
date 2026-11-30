"""Detect closed-loop policy-inversion shortcuts and action-state shift before training (0 GPU, <1s CPU).

Given a training split and an evaluation split (``.npz`` files containing 3D trajectories ``(N, T, D)``),
this probe tests whether actions alone predict state displacements ``s_t - s_0`` much better in ``train``
than in ``eval`` (e.g. when training actions were sampled from a state-dependent heuristic controller
``a_t = pi(s_t)`` while counterfactual evaluation actions are open-loop).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

sys.dont_write_bytecode = True

STATE_CANDIDATES = ("states", "state", "obs", "observations", "block_xy", "s")
ACTION_CANDIDATES = ("actions", "action", "act", "a")


def _pick_array(npz: np.lib.npyio.NpzFile, explicit: str | None, candidates: tuple[str, ...], role: str) -> tuple[str, np.ndarray]:
    if explicit:
        if explicit not in npz.files:
            raise KeyError(f"{role} key {explicit!r} not in {npz.files}")
        arr = np.asarray(npz[explicit], dtype=np.float64)
        return explicit, arr
    for k in candidates:
        if k in npz.files and np.asarray(npz[k]).ndim >= 2:
            return k, np.asarray(npz[k], dtype=np.float64)
    raise KeyError(f"could not infer {role} key from {npz.files}; pass --{role}-key explicitly")


def _ridge_r2(x: np.ndarray, y: np.ndarray, l2: float = 1e-2) -> float:
    """Closed-form out-of-fold / held-out 2-split ridge R^2 for y given x."""
    n = x.shape[0]
    if n < 8:
        return 0.0
    x2 = x.reshape(n, -1)
    y2 = y.reshape(n, -1)
    mid = n // 2
    x_tr, x_va = x2[:mid], x2[mid:]
    y_tr, y_va = y2[:mid], y2[mid:]
    xm = x_tr.mean(axis=0, keepdims=True)
    ym = y_tr.mean(axis=0, keepdims=True)
    xc_tr, xc_va = x_tr - xm, x_va - xm
    yc_tr, yc_va = y_tr - ym, y_va - ym
    d = xc_tr.shape[1]
    gram = xc_tr.T @ xc_tr + l2 * max(1, mid) * np.eye(d)
    w = np.linalg.solve(gram, xc_tr.T @ yc_tr)
    pred = xc_va @ w
    ss_res = float(np.sum((yc_va - pred) ** 2))
    ss_tot = float(np.sum(yc_va ** 2))
    if ss_tot <= 1e-12:
        return 0.0
    return float(max(-1.0, min(1.0, 1.0 - ss_res / ss_tot)))


def _max_abs_corr(a: np.ndarray, ds: np.ndarray) -> float:
    a2 = a.reshape(a.shape[0], -1)
    s2 = ds.reshape(ds.shape[0], -1)
    ac = a2 - a2.mean(axis=0, keepdims=True)
    sc = s2 - s2.mean(axis=0, keepdims=True)
    an = np.linalg.norm(ac, axis=0, keepdims=True)
    sn = np.linalg.norm(sc, axis=0, keepdims=True)
    valid_a = an.squeeze(0) > 1e-12
    valid_s = sn.squeeze(0) > 1e-12
    if not np.any(valid_a) or not np.any(valid_s):
        return 0.0
    corr = (ac[:, valid_a].T @ sc[:, valid_s]) / (an[:, valid_a].T @ sn[:, valid_s])
    return float(np.max(np.abs(corr)))


def probe_arrays(
    s_train: np.ndarray,
    a_train: np.ndarray,
    s_eval: np.ndarray,
    a_eval: np.ndarray,
    *,
    max_r2_gap: float = 0.15,
    max_corr_gap: float = 0.25,
) -> dict:
    t_steps = min(s_train.shape[1] - 1, a_train.shape[1], s_eval.shape[1] - 1, a_eval.shape[1])
    if t_steps < 1:
        raise ValueError("trajectories need at least 2 states and 1 action step")
    probe_idx = sorted({0, t_steps // 2, t_steps - 1})
    step_reports = []
    worst_r2_gap = 0.0
    worst_corr_gap = 0.0
    for idx in probe_idx:
        ds_tr = s_train[:, idx + 1] - s_train[:, 0]
        ds_ev = s_eval[:, idx + 1] - s_eval[:, 0]
        r2_causal_tr = _ridge_r2(a_train[:, : idx + 1], ds_tr)
        r2_causal_ev = _ridge_r2(a_eval[:, : idx + 1], ds_ev)
        r2_future_tr = _ridge_r2(a_train[:, idx:t_steps], ds_tr)
        r2_future_ev = _ridge_r2(a_eval[:, idx:t_steps], ds_ev)
        corr_tr = _max_abs_corr(a_train[:, idx], ds_tr)
        corr_ev = _max_abs_corr(a_eval[:, idx], ds_ev)
        r2_gap = max(r2_causal_tr - r2_causal_ev, r2_future_tr - r2_future_ev)
        corr_gap = corr_tr - corr_ev
        worst_r2_gap = max(worst_r2_gap, r2_gap)
        worst_corr_gap = max(worst_corr_gap, corr_gap)
        step_reports.append({
            "step": int(idx + 1),
            "train_action_only_r2": round(r2_causal_tr, 4),
            "eval_action_only_r2": round(r2_causal_ev, 4),
            "train_future_action_r2": round(r2_future_tr, 4),
            "eval_future_action_r2": round(r2_future_ev, 4),
            "train_step_action_disp_corr": round(corr_tr, 4),
            "eval_step_action_disp_corr": round(corr_ev, 4),
        })
    ok = worst_r2_gap <= max_r2_gap and worst_corr_gap <= max_corr_gap
    return {
        "ok": ok,
        "horizon_checked": int(t_steps),
        "worst_action_r2_gap": round(worst_r2_gap, 4),
        "worst_action_disp_corr_gap": round(worst_corr_gap, 4),
        "thresholds": {"max_r2_gap": max_r2_gap, "max_corr_gap": max_corr_gap},
        "steps": step_reports,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--train", type=Path, required=True, help="Training .npz trajectory file")
    ap.add_argument("--eval", type=Path, required=True, help="Counterfactual / evaluation .npz trajectory file")
    ap.add_argument("--state-key", default=None)
    ap.add_argument("--action-key", default=None)
    ap.add_argument("--max-r2-gap", type=float, default=0.15)
    ap.add_argument("--max-corr-gap", type=float, default=0.25)
    args = ap.parse_args(argv)
    with np.load(args.train) as tr, np.load(args.eval) as ev:
        sk_tr, s_tr = _pick_array(tr, args.state_key, STATE_CANDIDATES, "state")
        ak_tr, a_tr = _pick_array(tr, args.action_key, ACTION_CANDIDATES, "action")
        _, s_ev = _pick_array(ev, args.state_key or sk_tr, STATE_CANDIDATES, "state")
        _, a_ev = _pick_array(ev, args.action_key or ak_tr, ACTION_CANDIDATES, "action")
    report = probe_arrays(s_tr, a_tr, s_ev, a_ev, max_r2_gap=args.max_r2_gap, max_corr_gap=args.max_corr_gap)
    report["state_key"] = sk_tr
    report["action_key"] = ak_tr
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
