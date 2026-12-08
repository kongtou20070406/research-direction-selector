"""Unified data-shortcut probe, trajectory tuning-stall detector, and Stage-2 TABLE_PLAN gate."""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

sys.dont_write_bytecode = True


def check_stall_history(rows: list[dict], *, window: int = 3, min_gain: float = 0.005) -> dict:
    """Flag >=window consecutive runs in the same method family with sub-threshold metric gain."""
    valid = [r for r in rows if isinstance(r, dict) and r.get("metric") is not None]
    if len(valid) < window:
        return {"flagged": False, "run": [], "family": ""}
    tail = valid[-window:]
    fams = {str(r.get("family") or r.get("method") or "default") for r in tail}
    if len(fams) != 1:
        return {"flagged": False, "run": [], "family": ""}
    vals = []
    for r in tail:
        try:
            vals.append(float(r["metric"]))
        except (TypeError, ValueError):
            return {"flagged": False, "run": [], "family": ""}
    span = max(vals) - min(vals)
    flagged = math.isfinite(span) and span < min_gain
    return {
        "flagged": flagged,
        "family": next(iter(fams)),
        "span": round(span, 6),
        "run": [str(r.get("id") or r.get("card") or i) for i, r in enumerate(tail)],
    }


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
