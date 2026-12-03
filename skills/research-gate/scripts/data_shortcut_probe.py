"""Detect closed-loop policy-inversion shortcuts and action-state shift before training (0 GPU, <1s CPU).

Given a training split and an evaluation split (``.npz`` files containing 3D trajectories ``(N, T, D)``),
this probe tests whether actions alone predict state displacements ``s_t - s_0`` much better in ``train``
than in ``eval`` (e.g. when training actions were sampled from a state-dependent heuristic controller
``a_t = pi(s_t)`` while counterfactual evaluation actions are open-loop).
"""

from __future__ import annotations

import argparse
import json
import re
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


def check_stage2_oof_leak(
    train_score: float,
    val_score: float,
    *,
    max_gap: float = 0.10,
    higher_is_better: bool = True,
) -> dict:
    """Detect Stage-1->Stage-2 in-sample memorization leaks before training Stage-2 heads."""
    gap = (train_score - val_score) if higher_is_better else (val_score - train_score)
    ok = gap <= max_gap
    return {
        "ok": ok,
        "mode": "stage2_oof_leak",
        "train_score": round(float(train_score), 4),
        "val_score": round(float(val_score), 4),
        "gap": round(float(gap), 4),
        "max_gap": max_gap,
        "action": "OK" if ok else "rebuild Stage-2 cache with K-fold OOF predictions before training",
    }


def check_tuning_stall(
    scores: list[float],
    *,
    min_delta: float = 0.005,
    window: int = 2,
    higher_is_better: bool = True,
) -> dict:
    """Block blind micro-tuning when the last `window` consecutive runs fail to beat `min_delta`."""
    if len(scores) < window + 1:
        return {"ok": True, "mode": "tuning_stall", "runs": len(scores), "stalled_steps": 0, "action": "OK"}
    tail = scores[-(window + 1):]
    deltas = [(tail[i + 1] - tail[i]) if higher_is_better else (tail[i] - tail[i + 1]) for i in range(window)]
    stalled = all(d < min_delta for d in deltas)
    return {
        "ok": not stalled,
        "mode": "tuning_stall",
        "runs": len(scores),
        "recent_deltas": [round(float(d), 4) for d in deltas],
        "min_delta": min_delta,
        "action": "OK" if not stalled else "stop micro-tuning; run worst-sample error-slice and oracle ceiling attribution",
    }


_TABLE_REF_RE = re.compile(
    r"\b(?:Table|Tab\.?|Figure|Fig\.?)\s*\d+\b|表\s*\d+|主表|图\s*\d+|\b(?:Claim|Contribution)\b|核心贡献|论文表",
    re.I,
)
_BASELINE_RE = re.compile(
    r"\b(?:baseline|control|SOTA|ablation|zero-action|T\s*=\s*1)\b|基线|对照|消融|零动作|\\begin\{tabular\}",
    re.I,
)
_METRIC_DIR_RE = re.compile(
    r"[↑↓]|\\(?:up|down)arrow|\b(?:higher|lower)\s+is\s+better\b|越大越好|越小越好|越高越好|越低越好",
    re.I,
)
_PROTOCOL_RE = re.compile(
    r"\b(?:seeds?|3-seed|FP32|BF16|ms|latency|VRAM|FLOPs|MACs|E\[T\])\b|种子|三种子|时延|显存|算力",
    re.I,
)


def check_stage2_table_plan(
    plan_path: Path | None,
    *,
    stage: str = "stage2",
    repo_root: Path | None = None,
) -> dict:
    """Require Stage-2 formal runs to lock main-table mapping, baselines, metric direction, and seed/compute protocol."""
    stage_norm = (stage or "stage2").strip().lower()
    if stage_norm in {"explore", "stage1"}:
        return {"ok": True, "mode": "stage2_table_plan", "stage": stage_norm, "exempt": True, "missing": [], "action": "OK"}
    resolved = plan_path
    if resolved is None and repo_root is not None:
        for rel in ("TABLE_PLAN.md", "docs/table_plan.md", "NOTEBOOK.md"):
            cand = repo_root / rel
            if cand.is_file():
                resolved = cand
                break
    if resolved is None or not resolved.is_file():
        return {
            "ok": False,
            "mode": "stage2_table_plan",
            "stage": "stage2",
            "plan_path": str(resolved) if resolved else "",
            "missing": ["table_plan_file"],
            "action": (
                "Create TABLE_PLAN.md or pass --table-plan <card_or_md> locking Table 1..N mapping, "
                "matched baselines, metric direction (↑/↓), and seed/compute protocol before Stage-2 runs"
            ),
        }
    text = resolved.read_text(encoding="utf-8-sig", errors="replace")
    missing: list[str] = []
    if not _TABLE_REF_RE.search(text):
        missing.append("table_or_claim_ref")
    md_table_rows = re.findall(r"(?m)^\s*\|.+\|\s*$", text)
    if not _BASELINE_RE.search(text) and len(md_table_rows) < 4:
        missing.append("matched_baselines")
    if not _METRIC_DIR_RE.search(text):
        missing.append("metric_direction")
    if not _PROTOCOL_RE.search(text):
        missing.append("seed_or_compute_protocol")
    return {
        "ok": not missing,
        "mode": "stage2_table_plan",
        "stage": "stage2",
        "plan_path": str(resolved),
        "missing": missing,
        "action": "OK" if not missing else f"Lock Stage-2 main-table skeleton before multi-seed GPU runs (missing: {', '.join(missing)})",
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--train", type=Path, default=None, help="Training .npz trajectory file")
    ap.add_argument("--eval", type=Path, default=None, help="Counterfactual / evaluation .npz trajectory file")
    ap.add_argument("--state-key", default=None)
    ap.add_argument("--action-key", default=None)
    ap.add_argument("--max-r2-gap", type=float, default=0.15)
    ap.add_argument("--max-corr-gap", type=float, default=0.25)
    ap.add_argument("--check-oof-gap", action="store_true", help="check Stage-1 train vs val gap before Stage-2 training")
    ap.add_argument("--train-score", type=float, default=None)
    ap.add_argument("--val-score", type=float, default=None)
    ap.add_argument("--max-oof-gap", type=float, default=0.10)
    ap.add_argument("--check-stall-history", type=Path, default=None, help="JSONL run history to check consecutive low-gain stall")
    ap.add_argument("--metric-key", default="val_score")
    ap.add_argument("--min-delta", type=float, default=0.005)
    ap.add_argument("--window", type=int, default=2)
    ap.add_argument("--lower-is-better", action="store_true")
    ap.add_argument("--check-table-plan", type=Path, default=None, help="Verify Stage-2 main-table skeleton / card alignment")
    ap.add_argument("--stage", choices=("explore", "stage1", "stage2"), default="stage2")
    args = ap.parse_args(argv)
    if args.check_table_plan is not None or args.stage in ("explore", "stage1"):
        if args.check_table_plan is not None or (args.train is None and args.eval is None and not args.check_oof_gap and args.check_stall_history is None):
            rep = check_stage2_table_plan(args.check_table_plan, stage=args.stage)
            print(json.dumps(rep, indent=2, ensure_ascii=False))
            return 0 if rep["ok"] else 1
    if args.check_oof_gap:
        if args.train_score is None or args.val_score is None:
            ap.error("--check-oof-gap requires --train-score and --val-score")
        rep = check_stage2_oof_leak(
            args.train_score, args.val_score, max_gap=args.max_oof_gap, higher_is_better=not args.lower_is_better
        )
        print(json.dumps(rep, indent=2, ensure_ascii=False))
        return 0 if rep["ok"] else 1
    if args.check_stall_history is not None:
        scores = []
        for ln in args.check_stall_history.read_text(encoding="utf-8-sig").splitlines():
            if not ln.strip():
                continue
            row = json.loads(ln)
            if args.metric_key in row and row[args.metric_key] is not None:
                scores.append(float(row[args.metric_key]))
        rep = check_tuning_stall(
            scores, min_delta=args.min_delta, window=args.window, higher_is_better=not args.lower_is_better
        )
        print(json.dumps(rep, indent=2, ensure_ascii=False))
        return 0 if rep["ok"] else 1
    if args.train is None or args.eval is None:
        ap.error("--train and --eval are required unless using --check-oof-gap or --check-stall-history")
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
