"""Detect closed-loop policy-inversion shortcuts, tuning stalls (via polish_check.py), and Stage-2 paper gates (0 GPU).

Given a training split and an evaluation split (``.npz`` files containing 3D trajectories ``(N, T, D)``),
the RL trajectory probe tests for policy-inversion and non-causal action shortcuts:
  1. ``R^2(a_t | s_<=t)`` much higher in ``train`` than ``eval`` (closed-loop controller ``a_t = pi(s_t)``), and
  2. ``R^2(s_{t+1} - s_0 | a_{>t})`` from strictly future actions ``a_{>t}`` leaking ``s_{t+1} - s_0``,
without false positives on honest open-loop splits that merely differ in action amplitude.
"""

from __future__ import annotations

import argparse
from functools import cache
import importlib.util
import json
import math
import re
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

STATE_CANDIDATES = ("states", "state", "obs", "observations", "s")
RL_STATE_CANDIDATES = (*STATE_CANDIDATES, "block_xy")
ACTION_CANDIDATES = ("actions", "action", "act", "a")
SOLVE_STAGES = frozenset({"explore", "solve", "stage1"})


def _is_solve_exempt(stage: str | None, mode: str | None) -> tuple[bool, str, str]:
    mode_norm = (mode or "").strip().lower()
    stage_norm = (stage or "").strip().lower()
    if mode_norm == "solve" or stage_norm in SOLVE_STAGES:
        return True, "solve", stage_norm or "solve"
    return False, "paper", stage_norm or "stage2"


@cache
def _load_polish_check_module() -> Any:
    here = Path(__file__).resolve().parent if "__file__" in globals() else Path.cwd()
    pc_py = here / "polish_check.py"
    spec = importlib.util.spec_from_file_location("rds_polish_check_mod", pc_py)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load polish_check.py from {pc_py}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


NON_MAINLINE_ROLES = _load_polish_check_module().NON_MAINLINE_ROLES


def filter_stall_rows(
    rows: list[dict],
    *,
    metric_key: str = "val_score",
    route: str | None = None,
    prop_id: str | None = None,
    include_ablations: bool = False,
) -> tuple[list[float], int]:
    """Delegate mainline stall-row filtering to `polish_check.py` (single source of truth)."""
    return _load_polish_check_module().filter_stall_rows(
        rows,
        metric_key=metric_key,
        route=route,
        prop_id=prop_id,
        include_ablations=include_ablations,
    )


def check_tuning_stall(
    scores: list[float],
    *,
    min_delta: float = 0.005,
    window: int = 2,
    higher_is_better: bool = True,
    mode: str | None = None,
    stage: str | None = None,
    program_path: str | Path | None = None,
    prop_id: str | None = None,
    decompose_out_dir: str | Path | None = None,
) -> dict:
    """Delegate consecutive low-gain stall detection to `polish_check.py` (single source of truth)."""
    return _load_polish_check_module().check_tuning_stall(
        scores,
        min_delta=min_delta,
        window=window,
        higher_is_better=higher_is_better,
        mode=mode,
        stage=stage,
        program_path=program_path,
        prop_id=prop_id,
        decompose_out_dir=decompose_out_dir,
    )


def _pick_array(npz: Any, explicit: str | None, candidates: tuple[str, ...], role: str) -> tuple[str, Any]:
    import numpy as np

    if explicit:
        if explicit not in npz.files:
            raise KeyError(f"{role} key {explicit!r} not in {npz.files}")
        arr = np.asarray(npz[explicit], dtype=np.float64)
        return explicit, arr
    for k in candidates:
        if k in npz.files and np.asarray(npz[k]).ndim >= 2:
            return k, np.asarray(npz[k], dtype=np.float64)
    raise KeyError(f"could not infer {role} key from {npz.files}; pass --{role}-key explicitly")


def _ridge_r2(x: Any, y: Any, l2: float = 1e-2) -> float:
    """Closed-form held-out 2-split ridge R^2 for y given x with deterministic permutation."""
    import numpy as np

    n = x.shape[0]
    if n < 8:
        raise ValueError(f"shortcut probe requires at least 8 trajectories per split (got {n})")
    perm = np.random.default_rng(0).permutation(n)
    x2 = x.reshape(n, -1)[perm]
    y2 = y.reshape(n, -1)[perm]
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


def _max_abs_corr(a: Any, ds: Any) -> float:
    import numpy as np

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
    s_train: Any,
    a_train: Any,
    s_eval: Any,
    a_eval: Any,
    *,
    max_r2_gap: float = 0.15,
    max_corr_gap: float = 0.25,
    max_abs_shortcut_r2: float = 0.85,
) -> dict:
    import numpy as np

    s_train = np.asarray(s_train, dtype=np.float64)
    a_train = np.asarray(a_train, dtype=np.float64)
    s_eval = np.asarray(s_eval, dtype=np.float64)
    a_eval = np.asarray(a_eval, dtype=np.float64)
    if s_train.shape[0] < 8 or s_eval.shape[0] < 8:
        raise ValueError(
            f"shortcut probe requires at least 8 trajectories per split (got train={s_train.shape[0]}, eval={s_eval.shape[0]})"
        )
    t_steps = min(s_train.shape[1] - 1, a_train.shape[1], s_eval.shape[1] - 1, a_eval.shape[1])
    if t_steps < 1:
        raise ValueError("trajectories need at least 2 states and 1 action step")
    probe_idx = sorted({0, t_steps // 2, t_steps - 1})
    step_reports = []
    worst_r2_gap = 0.0
    worst_corr_gap = 0.0
    worst_abs_policy_r2 = 0.0
    worst_abs_future_r2 = 0.0
    nonfinite = False
    for idx in probe_idx:
        ds_tr = s_train[:, idx + 1] - s_train[:, 0]
        ds_ev = s_eval[:, idx + 1] - s_eval[:, 0]
        s_hist_tr = (s_train[:, 1 : idx + 1] - s_train[:, 0:1]) if idx > 0 else s_train[:, :1]
        s_hist_ev = (s_eval[:, 1 : idx + 1] - s_eval[:, 0:1]) if idx > 0 else s_eval[:, :1]
        r2_policy_tr = _ridge_r2(s_hist_tr, a_train[:, idx])
        r2_policy_ev = _ridge_r2(s_hist_ev, a_eval[:, idx])
        if idx + 1 < t_steps:
            r2_future_tr = _ridge_r2(a_train[:, idx + 1 : t_steps], ds_tr)
            r2_future_ev = _ridge_r2(a_eval[:, idx + 1 : t_steps], ds_ev)
        else:
            r2_future_tr = 0.0
            r2_future_ev = 0.0
        pre_s_tr = (s_train[:, idx] - s_train[:, 0]) if idx > 0 else s_train[:, 0]
        pre_s_ev = (s_eval[:, idx] - s_eval[:, 0]) if idx > 0 else s_eval[:, 0]
        pre_corr_tr = _max_abs_corr(a_train[:, idx], pre_s_tr)
        pre_corr_ev = _max_abs_corr(a_eval[:, idx], pre_s_ev)
        corr_tr = _max_abs_corr(a_train[:, idx], ds_tr)
        corr_ev = _max_abs_corr(a_eval[:, idx], ds_ev)
        r2_gap = max(r2_policy_tr - r2_policy_ev, r2_future_tr - r2_future_ev)
        corr_gap = pre_corr_tr - pre_corr_ev
        vals = (r2_policy_tr, r2_policy_ev, r2_future_tr, r2_future_ev, pre_corr_tr, pre_corr_ev, corr_tr, corr_ev)
        if not all(math.isfinite(float(v)) for v in vals):
            nonfinite = True
        else:
            worst_r2_gap = max(worst_r2_gap, r2_gap)
            worst_corr_gap = max(worst_corr_gap, corr_gap)
            worst_abs_policy_r2 = max(worst_abs_policy_r2, r2_policy_tr, r2_policy_ev)
            worst_abs_future_r2 = max(worst_abs_future_r2, r2_future_tr, r2_future_ev)
        step_reports.append({
            "step": int(idx + 1),
            "train_policy_r2": round(r2_policy_tr, 4),
            "eval_policy_r2": round(r2_policy_ev, 4),
            "train_future_action_r2": round(r2_future_tr, 4),
            "eval_future_action_r2": round(r2_future_ev, 4),
            "train_pre_state_action_corr": round(pre_corr_tr, 4),
            "eval_pre_state_action_corr": round(pre_corr_ev, 4),
            "train_step_action_disp_corr": round(corr_tr, 4),
            "eval_step_action_disp_corr": round(corr_ev, 4),
        })
    ok = (
        (not nonfinite)
        and worst_r2_gap <= max_r2_gap
        and worst_corr_gap <= max_corr_gap
        and worst_abs_policy_r2 <= max_abs_shortcut_r2
        and worst_abs_future_r2 <= max_abs_shortcut_r2
    )
    return {
        "ok": ok,
        "horizon_checked": int(t_steps),
        "worst_action_r2_gap": round(worst_r2_gap, 4),
        "worst_action_disp_corr_gap": round(worst_corr_gap, 4),
        "worst_abs_policy_r2": round(worst_abs_policy_r2, 4),
        "worst_abs_future_action_r2": round(worst_abs_future_r2, 4),
        "nonfinite_detected": nonfinite,
        "thresholds": {
            "max_r2_gap": max_r2_gap,
            "max_corr_gap": max_corr_gap,
            "max_abs_shortcut_r2": max_abs_shortcut_r2,
        },
        "steps": step_reports,
    }


def run_probe(
    train_path: str | Path,
    eval_path: str | Path,
    *,
    state_key: str | None = None,
    action_key: str | None = None,
    max_r2_gap: float = 0.15,
    max_corr_gap: float = 0.25,
    rl_mode: bool = False,
) -> dict:
    """Load train/eval ``.npz`` trajectory archives and run the closed-loop RL trajectory shortcut probe."""
    import numpy as np

    state_cands = RL_STATE_CANDIDATES if rl_mode else STATE_CANDIDATES
    with np.load(Path(train_path)) as tr, np.load(Path(eval_path)) as ev:
        sk_tr, s_tr = _pick_array(tr, state_key, state_cands, "state")
        ak_tr, a_tr = _pick_array(tr, action_key, ACTION_CANDIDATES, "action")
        _, s_ev = _pick_array(ev, state_key or sk_tr, state_cands, "state")
        _, a_ev = _pick_array(ev, action_key or ak_tr, ACTION_CANDIDATES, "action")
    report = probe_arrays(s_tr, a_tr, s_ev, a_ev, max_r2_gap=max_r2_gap, max_corr_gap=max_corr_gap)
    report["state_key"] = sk_tr
    report["action_key"] = ak_tr
    return report


def check_stage2_oof_leak(
    train_score: float,
    val_score: float,
    *,
    max_gap: float = 0.10,
    max_rel_gap: float = 0.15,
    higher_is_better: bool = True,
    stage: str | None = None,
    mode: str | None = None,
) -> dict:
    """Detect Stage-1->Stage-2 in-sample memorization leaks for paper/stage2 runs (exempt in solve/explore)."""
    tr = float(train_score)
    va = float(val_score)
    gap = (tr - va) if higher_is_better else (va - tr)
    scale = max(abs(tr), abs(va))
    rel_gap = 0.0 if abs(gap) <= 1e-9 or scale <= 1e-12 else (gap / scale)
    if scale > 1.0:
        raw_ok = rel_gap <= max_rel_gap
    elif scale <= max_gap and gap <= max_gap:
        raw_ok = rel_gap <= max(max_rel_gap, 0.50)
    else:
        raw_ok = (gap <= max_gap) and (rel_gap <= max_rel_gap)

    exempt, epistemic_mode, effective_stage = _is_solve_exempt(stage, mode)
    ok = True if exempt else raw_ok
    res: dict[str, Any] = {
        "ok": ok,
        "mode": "stage2_oof_leak",
        "epistemic_mode": epistemic_mode,
        "stage": effective_stage,
        "exempt": exempt,
        "train_score": round(tr, 4),
        "val_score": round(va, 4),
        "gap": round(gap, 4),
        "rel_gap": round(rel_gap, 4),
        "max_gap": max_gap,
        "max_rel_gap": max_rel_gap,
        "action": (
            "OK (exempt outside stage2/paper mode; gap recorded for internal diagnosis only)"
            if exempt
            else ("OK" if ok else "rebuild Stage-2 cache with K-fold OOF predictions before Stage-2 paper runs")
        ),
    }
    if exempt:
        res["would_fail_paper_gate"] = not raw_ok
    if gap < 0 and (-rel_gap) > max_rel_gap:
        res["warning"] = "val_score beats train_score by a wide margin; verify --lower-is-better direction"
    return res


_TABLE_REF_RE = re.compile(
    r"\b(?:Table|Tab\.?|Figure|Fig\.?)\s*\d+\b|\\begin\{table\*?\}|表\s*\d+|主表|图\s*\d+|\b(?:Claims?|Contributions?)\b|核心贡献|论文表",
    re.I,
)
_BASELINE_RE = re.compile(
    r"\b(?:baselines?|controls?|SOTA|ablations?)\b|基线|对照|消融|\\begin\{tabular\*?\}",
    re.I,
)
_RL_BASELINE_RE = re.compile(r"\b(?:zero-action|T\s*=\s*1)\b|零动作", re.I)
_METRIC_DIR_RE = re.compile(
    r"[↑↓]|\\(?:up|down)arrow|\b(?:higher|lower)\s+(?:is\s+)?better\b|越大越好|越小越好|越高越好|越低越好",
    re.I,
)
_PROTOCOL_RE = re.compile(
    r"\b(?:\d+[- ]?seeds?|multi-seed|FP32|BF16|FP16|FP8|INT8|latency|VRAM|tokens?)\b"
    r"|\b\d+(?:\.\d+)?\s*(?:ms|[KMGTP]?FLOPs|[KMGTP]?MACs)\b"
    r"|三种子|多种子|多随机种子|时延|显存|算力",
    re.I,
)
_RL_PROTOCOL_RE = re.compile(r"\bE\[T\]", re.I)
_VALID_DIRECTIONS = frozenset({"min", "max", "lower", "higher", "up", "down", "↑", "↓", "lower_is_better", "higher_is_better"})
_PRECISION_ALIASES = {
    "fp32": "fp32",
    "float32": "fp32",
    "ieee_fp32": "fp32",
    "ieee-fp32": "fp32",
    "bf16": "bf16",
    "bfloat16": "bf16",
    "fp16": "fp16",
    "float16": "fp16",
    "fp8": "fp8",
    "float8": "fp8",
    "int8": "int8",
    "int4": "int4",
    "mixed": "mixed",
    "amp": "mixed",
}
_VALID_STAGE2_PRECISIONS = frozenset(_PRECISION_ALIASES.values())
_SINGLE_SEED_DOMAINS = frozenset({
    "llm", "vlm", "multimodal", "pretrain", "pretraining", "foundation", "foundation_model",
})


def _normalize_precision(raw: str | None) -> str:
    tok = str(raw or "").strip().lower()
    return _PRECISION_ALIASES.get(tok, tok)


def _check_typed_table_dict(
    spec: dict,
    *,
    dtype: str | None = None,
    min_seeds: int | None = None,
) -> list[str]:
    tables = spec.get("tables")
    items = tables if isinstance(tables, list) and tables else [spec]
    expected_prec = _normalize_precision(dtype) if dtype else ""
    if dtype and expected_prec not in _VALID_STAGE2_PRECISIONS:
        return ["seed_or_compute_protocol"]

    missing: list[str] = []
    for item in items:
        if not isinstance(item, dict):
            return ["table_or_claim_ref", "matched_baselines", "metric_direction", "seed_or_compute_protocol"]
        has_metric = bool(item.get("metric") or item.get("metrics"))
        if not has_metric and not item.get("id") and not item.get("table"):
            missing.append("table_or_claim_ref")
        methods = item.get("methods") or item.get("baselines") or []
        if not isinstance(methods, list) or len([m for m in methods if str(m).strip()]) < 2:
            missing.append("matched_baselines")
        direction = str(item.get("direction") or "").strip().lower()
        metrics_obj = item.get("metrics")
        if direction not in _VALID_DIRECTIONS and not (
            isinstance(metrics_obj, dict)
            and metrics_obj
            and all(str(v).strip().lower() in _VALID_DIRECTIONS for v in metrics_obj.values())
        ):
            missing.append("metric_direction")

        n_seeds = item.get("n_seeds")
        seeds_list = item.get("seeds")
        seed_count = n_seeds if isinstance(n_seeds, int) else (len(seeds_list) if isinstance(seeds_list, list) else 0)
        raw_prec = item.get("precision") or item.get("dtype") or spec.get("precision") or spec.get("dtype") or ""
        precision = _normalize_precision(raw_prec)
        domain = str(
            item.get("domain") or item.get("modality") or item.get("regime")
            or spec.get("domain") or spec.get("modality") or spec.get("regime") or ""
        ).strip().lower()
        override = str(
            item.get("protocol_override_reason")
            or item.get("single_seed_justification")
            or spec.get("protocol_override_reason")
            or spec.get("single_seed_justification")
            or ""
        ).strip()

        if min_seeds is not None:
            required_seeds = max(1, int(min_seeds))
        elif override or domain in _SINGLE_SEED_DOMAINS:
            required_seeds = 1
        else:
            required_seeds = 3

        prec_ok = precision in _VALID_STAGE2_PRECISIONS and (not expected_prec or precision == expected_prec)
        if seed_count < required_seeds or not prec_ok:
            missing.append("seed_or_compute_protocol")
    return sorted(set(missing))


def check_stage2_table_plan(
    plan_path: Path | None,
    *,
    stage: str = "stage2",
    mode: str | None = None,
    repo_root: Path | None = None,
    require_json: bool = False,
    dtype: str | None = None,
    min_seeds: int | None = None,
    rl_mode: bool = False,
) -> dict:
    """Require Stage-2/paper runs to lock main-table mapping, baselines, metric direction, and seed/compute protocol."""
    exempt, epistemic_mode, effective_stage = _is_solve_exempt(stage, mode)
    if exempt:
        return {
            "ok": True,
            "mode": "stage2_table_plan",
            "epistemic_mode": epistemic_mode,
            "stage": effective_stage,
            "exempt": True,
            "missing": [],
            "action": "OK",
        }
    resolved = Path(plan_path) if plan_path is not None else None
    if resolved is None and repo_root is not None:
        root = Path(repo_root)
        cands = ("TABLE_PLAN.json", "docs/table_plan.json") if require_json else (
            "TABLE_PLAN.json", "docs/table_plan.json", "TABLE_PLAN.md", "docs/table_plan.md"
        )
        for rel in cands:
            cand = root / rel
            if cand.is_file():
                resolved = cand
                break
    if resolved is None or not resolved.is_file():
        return {
            "ok": False,
            "mode": "stage2_table_plan",
            "epistemic_mode": "paper",
            "stage": "stage2",
            "plan_path": str(resolved) if resolved else "",
            "missing": ["table_plan_file"],
            "action": (
                "Create TABLE_PLAN.json (recommended) or TABLE_PLAN.md locking Table 1..N mapping, "
                "matched baselines, metric direction (min/max or ↑/↓), seed count, and declared precision (e.g. fp32/bf16) before Stage-2 paper runs"
            ),
        }
    if require_json and resolved.suffix.lower() != ".json":
        return {
            "ok": False,
            "mode": "stage2_table_plan",
            "epistemic_mode": "paper",
            "stage": "stage2",
            "plan_path": str(resolved),
            "missing": ["typed_json_plan_required"],
            "action": "Convert legacy Markdown table plan to typed TABLE_PLAN.json (metric, direction, methods, n_seeds, precision)",
        }
    text = resolved.read_text(encoding="utf-8-sig", errors="replace")
    advisory_warning: str | None = None
    if resolved.suffix.lower() == ".json":
        try:
            spec = json.loads(text)
        except ValueError:
            missing = ["invalid_json"]
        else:
            missing = (
                _check_typed_table_dict(spec, dtype=dtype, min_seeds=min_seeds)
                if isinstance(spec, dict)
                else ["invalid_table_plan_schema"]
            )
    else:
        advisory_warning = (
            "Legacy Markdown table plan accepted; prefer typed TABLE_PLAN.json "
            "(metric, direction, methods, n_seeds, precision) for algebraic Stage-2 verification"
        )
        missing = []
        non_empty_lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        if not _TABLE_REF_RE.search(text):
            missing.append("table_or_claim_ref")
        md_table_rows = re.findall(r"(?m)^\s*\|.+\|\s*$", text)
        baseline_hit = bool(_BASELINE_RE.search(text)) or (rl_mode and bool(_RL_BASELINE_RE.search(text)))
        has_structured_baselines = (
            len(md_table_rows) >= 4
            or (
                baseline_hit
                and len(non_empty_lines) >= 2
                and any(sep in text for sep in (":", "：", ",", "，", "、", "\\begin{"))
            )
        )
        if not has_structured_baselines:
            missing.append("matched_baselines")
        if not _METRIC_DIR_RE.search(text):
            missing.append("metric_direction")
        protocol_hit = bool(_PROTOCOL_RE.search(text)) or (rl_mode and bool(_RL_PROTOCOL_RE.search(text)))
        if dtype:
            norm_dt = _normalize_precision(dtype)
            dt_tokens = [k for k, v in _PRECISION_ALIASES.items() if v == norm_dt] or [norm_dt]
            dt_pat = re.compile(r"\b(?:" + "|".join(re.escape(t) for t in dt_tokens) + r")\b", re.I)
            protocol_hit = protocol_hit and bool(dt_pat.search(text))
        if not protocol_hit:
            missing.append("seed_or_compute_protocol")
    out_rep: dict[str, Any] = {
        "ok": not missing,
        "mode": "stage2_table_plan",
        "epistemic_mode": "paper",
        "stage": "stage2",
        "plan_path": str(resolved),
        "missing": missing,
        "action": "OK" if not missing else f"Lock Stage-2 main-table skeleton before multi-seed GPU runs (missing: {', '.join(missing)})",
    }
    if advisory_warning:
        out_rep["advisory_warning"] = advisory_warning
    return out_rep


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--mode",
        choices=("solve", "paper"),
        default=None,
        help="Epistemological mode: 'solve' (internal truth-seeking; exempts Stage-2 paper ceremony) vs 'paper'",
    )
    ap.add_argument("--train", type=Path, default=None, help="Training .npz trajectory file (RL trajectory probe)")
    ap.add_argument("--eval", type=Path, default=None, help="Counterfactual / evaluation .npz trajectory file")
    ap.add_argument("--state-key", default=None)
    ap.add_argument("--action-key", default=None)
    ap.add_argument("--rl-mode", action="store_true", help="Enable RL trajectory-specific tokens (block_xy, zero-action, T=1, E[T])")
    ap.add_argument("--max-r2-gap", type=float, default=0.15)
    ap.add_argument("--max-corr-gap", type=float, default=0.25)
    ap.add_argument("--check-oof-gap", action="store_true", help="check Stage-1 train vs val gap before Stage-2 paper training")
    ap.add_argument("--train-score", type=float, default=None)
    ap.add_argument("--val-score", type=float, default=None)
    ap.add_argument("--max-oof-gap", type=float, default=0.10)
    ap.add_argument("--max-rel-gap", type=float, default=0.15)
    ap.add_argument("--check-stall-history", type=Path, default=None, help="JSONL run history to check consecutive low-gain stall")
    ap.add_argument("--metric-key", default="val_score")
    ap.add_argument("--min-delta", type=float, default=0.005)
    ap.add_argument("--window", type=int, default=2)
    ap.add_argument("--lower-is-better", action="store_true")
    ap.add_argument("--route", default=None, help="Filter --check-stall-history rows to a specific route id")
    ap.add_argument("--include-ablations", action="store_true", help="Include ablation/control rows in --check-stall-history")
    ap.add_argument("--program", type=Path, default=None, help="Optional program.json path to emit decomposition pack on stall")
    ap.add_argument("--prop-id", default=None, help="Target proposition id in --program for stall decomposition")
    ap.add_argument("--decompose-out-dir", type=Path, default=None, help="Optional directory to write 3-angle attack briefs on stall")
    ap.add_argument("--check-table-plan", type=Path, default=None, help="Verify Stage-2 main-table skeleton / JSON plan")
    ap.add_argument("--require-json-plan", action="store_true", help="Require typed TABLE_PLAN.json rather than legacy Markdown")
    ap.add_argument("--dtype", default=None, help="Expected Stage-2 precision (e.g. fp32, bf16, fp16, fp8) for TABLE_PLAN verification")
    ap.add_argument("--min-seeds", type=int, default=None, help="Override minimum seed count required by Stage-2 TABLE_PLAN")
    ap.add_argument("--stage", choices=("explore", "solve", "stage1", "stage2", "paper"), default=None)
    args = ap.parse_args(argv)

    reports: list[dict] = []
    if args.check_table_plan is not None or args.stage is not None or (
        args.mode is not None and not args.check_oof_gap and args.check_stall_history is None and args.train is None
    ):
        effective_stage = args.stage or ("solve" if args.mode == "solve" else "stage2")
        reports.append(
            check_stage2_table_plan(
                args.check_table_plan,
                stage=effective_stage,
                mode=args.mode,
                repo_root=Path.cwd(),
                require_json=args.require_json_plan,
                dtype=args.dtype,
                min_seeds=args.min_seeds,
                rl_mode=args.rl_mode,
            )
        )
    if args.check_oof_gap:
        if args.train_score is None or args.val_score is None:
            ap.error("--check-oof-gap requires --train-score and --val-score")
        reports.append(
            check_stage2_oof_leak(
                args.train_score,
                args.val_score,
                max_gap=args.max_oof_gap,
                max_rel_gap=args.max_rel_gap,
                higher_is_better=not args.lower_is_better,
                stage=args.stage,
                mode=args.mode,
            )
        )
    if args.check_stall_history is not None:
        raw_rows = [
            json.loads(ln)
            for ln in args.check_stall_history.read_text(encoding="utf-8-sig").splitlines()
            if ln.strip()
        ]
        scores, skipped = filter_stall_rows(
            raw_rows,
            metric_key=args.metric_key,
            route=args.route,
            prop_id=args.prop_id,
            include_ablations=args.include_ablations,
        )
        stall_rep = check_tuning_stall(
            scores,
            min_delta=args.min_delta,
            window=args.window,
            higher_is_better=not args.lower_is_better,
            mode=args.mode,
            stage=args.stage,
            program_path=args.program,
            prop_id=args.prop_id,
            decompose_out_dir=args.decompose_out_dir,
        )
        if skipped:
            stall_rep["skipped_non_target_rows"] = skipped
        reports.append(stall_rep)
    if args.train is not None or args.eval is not None:
        if args.train is None or args.eval is None:
            ap.error("--train and --eval must be passed together")
        reports.append(
            run_probe(
                args.train,
                args.eval,
                state_key=args.state_key,
                action_key=args.action_key,
                max_r2_gap=args.max_r2_gap,
                max_corr_gap=args.max_corr_gap,
                rl_mode=args.rl_mode,
            )
        )
    if not reports:
        ap.error("--train and --eval are required unless using --check-table-plan, --check-oof-gap, --check-stall-history, --stage, or --mode")
    payload: dict[str, Any] = reports[0] if len(reports) == 1 else {"ok": all(r["ok"] for r in reports), "checks": reports}
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    return 0 if payload["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
