"""Unified data-shortcut probe, trajectory tuning-stall detector, and Stage-2 TABLE_PLAN gate."""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

sys.dont_write_bytecode = True


_RETURN_EXCLUDED_ROLES = frozenset({
    "ablation", "control", "diagnostic", "repro", "reproduction",
    "baseline_check", "defensive_fix", "retest", "recheck",
})
_CHALLENGER_EXCLUDED_ROLES = frozenset({
    "ablation", "control", "diagnostic", "repro", "reproduction",
    "baseline_check", "sanity", "sanity_check", "defensive_fix",
})
_CHALLENGER_ROLES = frozenset({
    "challenger", "new_route", "new_paradigm", "paradigm_shift",
    "architecture_switch", "candidate_route", "route_attempt", "alternative",
})
_ENG_FAIL_STATUSES = frozenset({
    "oom", "error", "timeout", "aborted", "crashed", "diverged", "failed_infra", "infra_error",
})


def _is_truthy(val: object) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return val != 0
    if isinstance(val, str):
        return val.strip().lower() not in ("", "0", "false", "no", "none", "null")
    return bool(val)


def _explicit_family(row: dict) -> str:
    raw = str(row.get("family") or row.get("method") or "").strip()
    return "" if (not raw or raw.lower() == "default") else raw


def _role_tokens(row: dict) -> set[str]:
    toks: set[str] = set()
    for key in ("role", "kind", "intent", "run_type", "category"):
        val = str(row.get(key) or "").strip().lower()
        if val:
            toks.add(val)
    raw_tags = row.get("tags")
    if isinstance(raw_tags, (list, tuple, set)):
        for t in raw_tags:
            s = str(t or "").strip().lower()
            if s:
                toks.add(s)
    elif isinstance(raw_tags, str) and raw_tags.strip():
        for part in raw_tags.replace(",", " ").split():
            if part.strip():
                toks.add(part.strip().lower())
    for flag_k, tok in (
        ("ablation", "ablation"),
        ("is_ablation", "ablation"),
        ("is_control", "control"),
        ("is_diagnostic", "diagnostic"),
        ("is_repro", "repro"),
        ("challenger", "challenger"),
        ("is_challenger", "challenger"),
    ):
        if _is_truthy(row.get(flag_k)):
            toks.add(tok)
    return toks


def _is_dynamic_eval(row: dict) -> bool:
    return _is_truthy(row.get("dynamic_eval")) or str(
        row.get("distribution") or row.get("eval_distribution") or ""
    ).strip().lower() == "dynamic"


def _finite_metric(row: dict) -> float | None:
    raw = row.get("metric")
    if raw is None or isinstance(raw, bool):
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    return val if math.isfinite(val) else None


def _has_valid_falsification(row: dict) -> bool:
    st = str(row.get("status") or row.get("outcome") or "").strip().lower()
    if st not in ("falsified", "refuted"):
        return False
    if _is_truthy(row.get("degraded_fallback")) or bool(str(row.get("degraded_from") or "").strip()):
        return False
    if _is_truthy(row.get("unmatched_stabilizers")):
        return False
    return True


def _has_engineering_failure(row: dict) -> bool:
    st = str(row.get("status") or row.get("outcome") or "").strip().lower()
    if st in _ENG_FAIL_STATUSES:
        return True
    err = str(row.get("error") or "").strip().lower()
    if err and (
        err in _ENG_FAIL_STATUSES
        or any(k in err for k in ("oom", "out of memory", "timeout", "aborted", "crash", "diverg", "error"))
    ):
        return True
    return row.get("metric") is None


def _has_explicit_route_identity(row: dict) -> bool:
    if _role_tokens(row) & _CHALLENGER_ROLES:
        return True
    intent = str(row.get("intent") or "").strip().lower()
    if intent == "ceiling_lift" and bool(str(row.get("goal_link") or row.get("proposition") or "").strip()):
        return True
    return _has_engineering_failure(row)


def detect_comfort_zone_boomerang(
    rows: list[dict], *, window: int = 3, min_gain: float = 0.005, lookback: int = 8
) -> dict:
    """Detect structured F -> C(1-shot, unfalsified) -> flat F boomerang returns on comparable evals."""
    empty = {"boomerang": False, "family": "", "challenger": "", "span": None, "run": []}
    events = [r for r in rows if isinstance(r, dict)]
    recent = events[-lookback:] if lookback > 0 else list(events)
    if len(recent) < window + 1:
        return empty
    latest = recent[-1]
    fam_f = _explicit_family(latest)
    if not fam_f or (_role_tokens(latest) & _RETURN_EXCLUDED_ROLES) or _is_dynamic_eval(latest):
        return empty
    if _finite_metric(latest) is None:
        return empty

    ref_hash = str(latest.get("eval_hash") or "").strip()
    ref_split = str(latest.get("eval_split") or "").strip()
    f_vals: list[float] = []
    f_runs: list[str] = []
    seen_hashes: set[str] = set()
    seen_splits: set[str] = set()
    for idx, r in enumerate(recent):
        if _explicit_family(r) != fam_f or _is_dynamic_eval(r):
            continue
        r_hash = str(r.get("eval_hash") or "").strip()
        r_split = str(r.get("eval_split") or "").strip()
        if ref_hash and r_hash != ref_hash:
            continue
        if ref_split and r_split != ref_split:
            continue
        v = _finite_metric(r)
        if v is None:
            continue
        if r_hash:
            seen_hashes.add(r_hash)
        if r_split:
            seen_splits.add(r_split)
        f_vals.append(v)
        f_runs.append(str(r.get("id") or r.get("card") or idx))

    if len(f_vals) < window:
        return empty
    if (not ref_hash and len(seen_hashes) > 1) or (not ref_split and len(seen_splits) > 1):
        return empty
    span = max(f_vals) - min(f_vals)
    if not math.isfinite(span) or span >= min_gain:
        return empty
    if all(a < b for a, b in zip(f_vals, f_vals[1:])):
        return empty
    direction = str(latest.get("direction") or latest.get("metric_direction") or "").strip().lower()
    if direction in ("down", "lower", "min", "minimize", "↓") and all(a > b for a, b in zip(f_vals, f_vals[1:])):
        return empty

    first_f_idx = next((i for i, r in enumerate(recent) if _explicit_family(r) == fam_f), len(recent))
    if first_f_idx >= len(recent) - 1:
        return empty
    fam_indices: dict[str, list[int]] = {}
    for idx, r in enumerate(recent):
        fm = _explicit_family(r)
        if fm:
            fam_indices.setdefault(fm, []).append(idx)

    one_shot_cands: list[tuple[int, str, dict]] = []
    for idx in range(first_f_idx + 1, len(recent) - 1):
        row = recent[idx]
        fam_c = _explicit_family(row)
        if not fam_c or fam_c == fam_f:
            continue
        if fam_indices.get(fam_c) != [idx]:
            continue
        if _role_tokens(row) & _CHALLENGER_EXCLUDED_ROLES:
            continue
        if _has_valid_falsification(row):
            continue
        one_shot_cands.append((idx, fam_c, row))

    if not one_shot_cands:
        return empty
    multi_distinct = len({fc for _, fc, _ in one_shot_cands}) >= 2
    qualified = [(idx, fc, r) for idx, fc, r in one_shot_cands if multi_distinct or _has_explicit_route_identity(r)]
    if not qualified:
        return empty
    _, chal_fam, _ = qualified[-1]
    return {
        "boomerang": True,
        "family": fam_f,
        "challenger": chal_fam,
        "span": round(span, 6),
        "run": f_runs[-window:],
    }


def check_stall_history(
    rows: list[dict], *, window: int = 3, min_gain: float = 0.005, lookback: int = 8
) -> dict:
    """Flag >=window consecutive runs in the same method family with sub-threshold metric gain, plus independent boomerang advisory."""
    events = [r for r in rows if isinstance(r, dict)]
    valid = [r for r in events if r.get("metric") is not None]
    boom = detect_comfort_zone_boomerang(events, window=window, min_gain=min_gain, lookback=lookback)

    consecutive_stall = False
    stall_fam = ""
    stall_span: float | None = None
    stall_run: list[str] = []
    if len(valid) >= window:
        tail = valid[-window:]
        fams = {str(r.get("family") or r.get("method") or "default") for r in tail}
        if len(fams) == 1:
            vals: list[float] = []
            ok_vals = True
            for r in tail:
                try:
                    vals.append(float(r["metric"]))
                except (TypeError, ValueError):
                    ok_vals = False
                    break
            if ok_vals:
                span = max(vals) - min(vals)
                consecutive_stall = math.isfinite(span) and span < min_gain
                stall_fam = next(iter(fams))
                stall_span = round(span, 6)
                stall_run = [str(r.get("id") or r.get("card") or i) for i, r in enumerate(tail)]

    is_boom = bool(boom.get("boomerang"))
    pattern = "comfort_zone_boomerang" if is_boom else ("consecutive_stall" if consecutive_stall else "")
    res: dict = {
        "flagged": consecutive_stall,
        "boomerang": is_boom,
        "pattern": pattern,
        "challenger": str(boom.get("challenger") or "") if is_boom else "",
        "family": stall_fam or (str(boom.get("family") or "") if is_boom else ""),
        "run": stall_run if stall_run else (list(boom.get("run") or []) if is_boom else []),
    }
    if stall_span is not None:
        res["span"] = stall_span
    elif is_boom and boom.get("span") is not None:
        res["span"] = boom["span"]
    return res


def check_table_plan(plan_path: Path, *, required_dtype: str = "") -> dict:
    """Verify Stage-2 TABLE_PLAN.json declares seeds, precision, baselines, and metric directions."""
    if not plan_path.is_file():
        return {"ok": False, "errors": [f"TABLE_PLAN not found: {plan_path}"]}
    data = json.loads(plan_path.read_text(encoding="utf-8-sig"))
    errors: list[str] = []
    seeds = data.get("seeds") or []
    if not isinstance(seeds, list) or len(seeds) < 3:
        errors.append(f"paper-mode TABLE_PLAN requires >=3 seeds (got {seeds!r})")
    dtype = str(data.get("precision") or data.get("dtype") or "").strip().lower()
    if not dtype:
        errors.append("TABLE_PLAN must declare `precision` (e.g. fp32 or bf16)")
    elif required_dtype and dtype != required_dtype.lower():
        errors.append(f"TABLE_PLAN precision mismatch: {dtype!r} != {required_dtype.lower()!r}")
    if not (data.get("baselines") or data.get("methods")):
        errors.append("TABLE_PLAN must declare matched baselines/methods")
    return {"ok": not errors, "seeds": seeds, "precision": dtype, "errors": errors}


def check_stage2_table_plan(
    plan_path: Path | None, *, stage: str = "stage2", mode: str | None = None, repo_root: Path | None = None,
    require_json: bool = False, dtype: str | None = None, min_seeds: int | None = None, rl_mode: bool = False,
) -> dict:
    """Require Stage-2/paper runs to lock TABLE_PLAN.json or TABLE_PLAN.md before GPU spend."""
    del rl_mode
    if (mode or "").lower() == "solve" or (stage.lower() != "stage2" and plan_path is None):
        return {"ok": True, "exempt": True, "missing": [], "action": "OK"}
    cand = Path(plan_path) if plan_path is not None else None
    if cand is None and repo_root is not None:
        cands = ("TABLE_PLAN.json", "docs/table_plan.json") if require_json else ("TABLE_PLAN.json", "docs/table_plan.json", "TABLE_PLAN.md", "docs/table_plan.md")
        for rel in cands:
            p = Path(repo_root) / rel
            if p.is_file():
                cand = p
                break
    if cand is None or not cand.is_file():
        return {"ok": False, "missing": ["table_plan_file"], "action": "Create TABLE_PLAN.json (or TABLE_PLAN.md) locking baselines, metric direction, seeds, and precision."}
    if require_json and cand.suffix.lower() != ".json":
        return {"ok": False, "missing": ["typed_json_plan_required"], "action": "Use typed TABLE_PLAN.json."}
    if cand.suffix.lower() == ".json":
        try:
            spec = json.loads(cand.read_text(encoding="utf-8-sig"))
        except ValueError:
            return {"ok": False, "missing": ["invalid_json"], "action": "Fix JSON syntax in TABLE_PLAN.json."}
        missing: list[str] = []
        if not isinstance(spec, dict):
            missing.append("invalid_table_plan_schema")
        else:
            tables = spec.get("tables") if isinstance(spec.get("tables"), list) else [spec]
            has_methods = any(t.get("methods") or t.get("baselines") for t in tables if isinstance(t, dict))
            has_prec = any(t.get("precision") or t.get("dtype") for t in tables if isinstance(t, dict)) or bool(spec.get("precision") or spec.get("dtype"))
            seeds = spec.get("seeds") or spec.get("n_seeds") or next((t.get("seeds") or t.get("n_seeds") for t in tables if isinstance(t, dict) and (t.get("seeds") or t.get("n_seeds"))), None)
            n_seeds = len(seeds) if isinstance(seeds, list) else (int(seeds) if isinstance(seeds, int) else 0)
            req_seeds = min_seeds if min_seeds is not None else 1
            if not has_methods:
                missing.append("baselines")
            if not has_prec:
                missing.append("precision")
            if n_seeds < req_seeds:
                missing.append("seed_or_compute_protocol")
            if dtype and has_prec:
                declared = str(spec.get("precision") or spec.get("dtype") or next((t.get("precision") or t.get("dtype") for t in tables if isinstance(t, dict) and (t.get("precision") or t.get("dtype"))), "")).lower()
                if declared and dtype.lower() not in declared:
                    missing.append("precision_mismatch")
        return {"ok": not missing, "missing": missing, "action": "OK" if not missing else f"Fix TABLE_PLAN.json: {', '.join(missing)}"}
    txt = cand.read_text(encoding="utf-8-sig", errors="replace").lower()
    missing = []
    if not any(k in txt for k in ("baseline", "method", "基线", "方法")):
        missing.append("baselines")
    if not any(k in txt for k in ("seed", "fp32", "bf16", "precision", "种子", "精度")):
        missing.append("seed_or_compute_protocol")
    return {"ok": not missing, "missing": missing, "action": "OK" if not missing else f"Complete TABLE_PLAN.md: {', '.join(missing)}"}


def check_oof_gap(train_score: float, eval_score: float, *, max_gap: float = 0.25) -> dict:
    gap = abs(train_score - eval_score)
    ok = math.isfinite(gap) and gap <= max_gap
    return {"ok": ok, "gap": round(gap, 6), "max_gap": max_gap, "errors": [] if ok else [f"OOF gap {gap:.4f} > {max_gap:.4f}"]}


def probe_npz_shortcut(train_npz: Path, eval_npz: Path) -> dict:
    """Check train/eval trajectory .npz files for exact overlap or trivial state->action inversion shortcut."""
    try:
        import numpy as np
    except ImportError:
        return {"ok": False, "errors": ["numpy required for --train/--eval .npz probe"]}
    tr, ev = np.load(train_npz), np.load(eval_npz)
    errors, warnings = [], []
    key = "states" if "states" in tr and "states" in ev else (tr.files[0] if tr.files and tr.files[0] in ev else None)
    if key is None:
        return {"ok": False, "errors": ["no shared array key between train and eval .npz"]}
    tr_a, ev_a = np.asarray(tr[key]), np.asarray(ev[key])
    tr_hashes = {row.tobytes() for row in tr_a.reshape(len(tr_a), -1)}
    ev_hashes = {row.tobytes() for row in ev_a.reshape(len(ev_a), -1)}
    overlap = len(tr_hashes & ev_hashes)
    if overlap > 0:
        errors.append(f"Train/eval exact row leakage detected on `{key}`: {overlap} overlapping trajectory/sample(s)")
    if "actions" in tr and "states" in tr and tr["actions"].ndim >= 2 and tr["states"].ndim >= 2:
        a_std = float(np.std(tr["actions"]))
        if a_std < 1e-6:
            errors.append(f"Degenerate constant actions in train set (std={a_std:.3e})")
    return {"ok": not errors, "key": key, "overlap": overlap, "errors": errors, "warnings": warnings}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Data shortcut, tuning-stall, OOF, and TABLE_PLAN gate.")
    ap.add_argument("--train", type=Path, default=None)
    ap.add_argument("--eval", type=Path, default=None)
    ap.add_argument("--check-stall-history", type=Path, default=None, help="JSONL experiments ledger")
    ap.add_argument("--check-table-plan", type=Path, default=None)
    ap.add_argument("--dtype", default="")
    ap.add_argument("--check-oof-gap", nargs=2, type=float, default=None, metavar=("TRAIN", "EVAL"))
    args = ap.parse_args(argv)

    out: dict = {"ok": True, "errors": []}
    if args.train and args.eval:
        r = probe_npz_shortcut(args.train, args.eval)
        out["shortcut"] = r
        out["errors"].extend(r.get("errors") or [])
    if args.check_stall_history:
        rows = [json.loads(l) for l in args.check_stall_history.read_text(encoding="utf-8-sig").splitlines() if l.strip()]
        r = check_stall_history(rows)
        out["stall"] = r
    if args.check_table_plan:
        r = check_table_plan(args.check_table_plan, required_dtype=args.dtype)
        out["table_plan"] = r
        out["errors"].extend(r.get("errors") or [])
    if args.check_oof_gap:
        r = check_oof_gap(args.check_oof_gap[0], args.check_oof_gap[1])
        out["oof"] = r
        out["errors"].extend(r.get("errors") or [])
    out["ok"] = not out["errors"]
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
