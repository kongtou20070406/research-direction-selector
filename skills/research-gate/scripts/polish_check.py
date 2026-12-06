"""Detect polishing runs and trajectory tuning stalls (0 LLM tokens, single source of truth).

    python polish_check.py LEDGER.jsonl [--min-run 4] [--band 0.03] [--json]

Reads an experiment ledger (one JSON object per line, oldest first) and examines the most recent
unbroken run of closed experiments that did not pass. Signals evaluated on that trailing same-family run:

- ``no_pass``     every entry in the run ended FAIL / PARTIAL / HOLD;
- ``same_family`` one method name across the run (title prefix before a version tag such as " v7");
- ``same_bench``  some capitalised benchmark name appears in every headline;
- ``narrow_band`` the extracted target metric stays within ``--band`` (ignoring hyperparameters like ``lr=0.001``);
- ``tuning_only`` every entry with a ``change_kind`` field is "tune" or "add" (no new mechanism, nothing removed).

A run is flagged when ``no_pass`` and ``same_family`` hold together with at least 2 corroborating
signals among ``{same_bench, narrow_band, tuning_only}``. Also hosts numeric trajectory stall detection
(``filter_stall_rows``, ``check_tuning_stall``) delegated to by ``data_shortcut_probe.py``.
Exit code 0 always; ``--fail-on-flag`` exits 1 when a run is flagged.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import re
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

PASS = {"PASS", "SUPPORTED"}
NON_MAINLINE_ROLES = frozenset({"ablation", "baseline", "control", "zero_action", "sanity"})

VERSION_RE = re.compile(r"^(.*?)(?:\s+v\d+\b|\s*\(|\s+—|\s+-\s)")
BENCH_RE = re.compile(r"(?<![\w-])([A-Z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)*)(?![\w=])")
NUM_RE = re.compile(r"(?<![\w.])(-?\d+\.\d+)")
_VERSION_NUM_RE = re.compile(r"\bv\d+(?:\.\d+)+\b", re.I)
_HYPERPARAM_KV_RE = re.compile(
    r"\b(?:lr|learning_rate|wd|weight_decay|bs|batch_size|dropout|drop|beta[12]?|eps|epsilon|"
    r"clip|grad_clip|temp|temperature|tau|alpha|gamma|lambda|lam|momentum|warmup|epochs?|steps?|"
    r"seed|rank|dim|layers?|heads?|k_grad|top_k|top_p|weight|std|scale|horizon)\s*(?:[:=]\s*|\s+)"
    r"[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?%?",
    re.I,
)
_LABELED_METRIC_RE = re.compile(
    r"\b(?:disp_r2|abs_r2|val_r2|r2|r\^2|val_loss|train_loss|loss|rmse|mse|mae|nll|bpb|ece|"
    r"val_acc|acc|accuracy|f1|auroc|auc|ap|map|bleu|rouge[\w-]*|ppl|perplexity|psnr|ssim|iou|dice|"
    r"pass@\d+|val_score|score|reward|return|err|error|mrr|ndcg|ep|success(?:_rate)?|sr)"
    r"(?:\s*[:=]\s*|\s+)"
    r"([-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)%?",
    re.I,
)


def _load_program_module() -> Any:
    here = Path(__file__).resolve().parent if "__file__" in globals() else Path.cwd()
    prog_py = here / "program.py"
    spec = importlib.util.spec_from_file_location("rds_program_mod", prog_py)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load program.py from {prog_py}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def family(title: str) -> str:
    m = VERSION_RE.match(title or "")
    return (m.group(1) if m else (title or "").split(" ")[0]).strip().lower()


def extract_metric(value: Any, *, metric_regex: str | None = None) -> float | None:
    """Extract the primary numeric target metric from a headline string or scalar, ignoring hyperparameters."""
    if metric_regex:
        rx = re.compile(metric_regex)
        found = rx.findall(str(value or ""))
        if not found:
            return None
        vals = [float(x[0] if isinstance(x, tuple) else x) for x in found]
        return max(vals)

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        fval = float(value)
        return fval if math.isfinite(fval) else None

    text = str(value or "").strip()
    if not text:
        return None
    cleaned = _VERSION_NUM_RE.sub(" ", text)
    cleaned = _HYPERPARAM_KV_RE.sub(" ", cleaned)

    labeled = _LABELED_METRIC_RE.search(cleaned)
    if labeled:
        try:
            fval = float(labeled.group(1))
            return fval if math.isfinite(fval) else None
        except ValueError:
            pass

    # Drop residual unknown key=value assignments so non-metric knobs aren't mistaken for scores.
    no_kv = re.sub(r"\b[A-Za-z_][A-Za-z0-9_]*\s*[:=]\s*[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?%?", " ", cleaned)
    m = NUM_RE.search(no_kv)
    if m:
        try:
            fval = float(m.group(1))
            return fval if math.isfinite(fval) else None
        except ValueError:
            return None
    return None


def check(
    entries: list[dict],
    min_run: int = 4,
    band: float = 0.03,
    verdict_key: str = "verdict",
    title_key: str = "title",
    metric_key: str = "headline_metric",
    metric_regex: str | None = None,
) -> dict:
    run: list[dict] = []
    for e in reversed(entries):
        if str(e.get(verdict_key, "")).upper() in PASS:
            break
        run.append(e)
    run.reverse()
    fams = [family(str(e.get(title_key, ""))) for e in run]
    if fams:
        last = fams[-1]
        k = len(fams)
        while k > 0 and fams[k - 1] == last:
            k -= 1
        run, fams = run[k:], fams[k:]
    out: dict[str, Any] = {
        "flagged": False,
        "run": [str(e.get("card", e.get("id", "?"))) for e in run],
        "signals": {},
    }
    if len(run) < min_run:
        return out

    heads = [str(e.get(metric_key, "")) for e in run]
    nums = [
        val for e in run
        if (val := extract_metric(e.get(metric_key, ""), metric_regex=metric_regex)) is not None
    ]
    common = set.intersection(*[set(BENCH_RE.findall(h)) for h in heads]) if heads else set()
    kinds = [str(e["change_kind"]).lower() for e in run if e.get("change_kind")]
    same_family = bool(fams and fams[-1] and len(set(fams)) == 1)
    signals = {
        "no_pass": True,
        "same_family": same_family,
        "same_bench": bool(common),
        "narrow_band": len(nums) >= min_run and (max(nums) - min(nums)) <= band,
        "tuning_only": bool(kinds) and all(k in ("tune", "add") for k in kinds),
    }
    corroborating = int(signals["same_bench"]) + int(signals["narrow_band"]) + int(signals["tuning_only"])
    out["signals"] = signals
    out["family"] = fams[-1]
    out["benchmarks"] = sorted(common)
    out["flagged"] = bool(signals["no_pass"] and same_family and corroborating >= 2)
    if nums:
        out["metric_range"] = [min(nums), max(nums)]
    return out


def filter_stall_rows(
    rows: list[dict],
    *,
    metric_key: str = "val_score",
    route: str | None = None,
    prop_id: str | None = None,
    include_ablations: bool = False,
) -> tuple[list[float], int]:
    """Extract mainline trajectory scores while excluding deliberate ablations/controls and unrelated routes."""
    has_prop_tags = any(
        any(k in r for k in ("proposition", "prop_id", "propositions"))
        for r in rows
    )
    scores: list[float] = []
    skipped = 0
    for row in rows:
        if metric_key not in row or row[metric_key] is None:
            continue
        if not include_ablations:
            role_tag = str(row.get("kind") or row.get("role") or row.get("arm_type") or "").strip().lower()
            if row.get("ablation") is True or role_tag in NON_MAINLINE_ROLES:
                skipped += 1
                continue
        if route is not None and row.get("route") != route:
            skipped += 1
            continue
        if prop_id is not None and has_prop_tags:
            row_props = set()
            if isinstance(row.get("propositions"), list):
                row_props.update(str(x) for x in row["propositions"])
            for k in ("proposition", "prop_id"):
                if row.get(k):
                    row_props.add(str(row[k]))
            if row_props and prop_id not in row_props:
                skipped += 1
                continue
        scores.append(float(row[metric_key]))
    return scores, skipped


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
    """Detect >=window consecutive low-gain mainline attempts and emit a solve-mode decomposition prescription."""
    mode_norm = (mode or "").strip().lower()
    stage_norm = (stage or "").strip().lower()
    epistemic_mode = "paper" if (mode_norm == "paper" or stage_norm in {"stage2", "paper"}) else "solve"
    win = max(1, int(window))
    if any(not math.isfinite(float(s)) for s in scores):
        return {
            "ok": False,
            "mode": "tuning_stall",
            "epistemic_mode": epistemic_mode,
            "runs": len(scores),
            "error": "non-finite (NaN/Inf) metric in stall history",
            "action": "fix NaN/Inf metric values before evaluating stall history",
        }
    if len(scores) < win + 1:
        res: dict[str, Any] = {
            "ok": True,
            "mode": "tuning_stall",
            "epistemic_mode": epistemic_mode,
            "runs": len(scores),
            "stalled_steps": 0,
            "action": "OK",
        }
        if not scores:
            res["warning"] = "no matching mainline metric entries found"
        return res

    start = len(scores) - win
    deltas: list[float] = []
    for idx in range(start, len(scores)):
        prior = scores[:idx]
        best_prior = max(prior) if higher_is_better else min(prior)
        gain = (scores[idx] - best_prior) if higher_is_better else (best_prior - scores[idx])
        deltas.append(gain)
    stalled = all(d < min_delta for d in deltas)
    prog_arg = Path(program_path).as_posix() if program_path is not None else "<program.json>"
    prop_arg = prop_id or "<prop_id>"
    solve_action = (
        f"stop blind parameter tweaking; decompose bottleneck via "
        f"`python skills/research-gate/scripts/program.py decompose {prog_arg} --id {prop_arg}` "
        f"and fan out the 3 read-only `independent-reviewer` tasks (Z3/Python premise counterexample, "
        f"weakened sub-proposition split, Proofline/CPU bottleneck probe)"
    )
    paper_action = (
        "freeze current recipe; report honest paired 95% CI (including null/inconclusive boundaries if CI crosses zero) "
        "and worst-sample error slice rather than micro-tuning hyperparameters"
    )
    out: dict[str, Any] = {
        "ok": not stalled,
        "mode": "tuning_stall",
        "epistemic_mode": epistemic_mode,
        "runs": len(scores),
        "recent_deltas": [round(float(d), 4) for d in deltas],
        "min_delta": min_delta,
        "action": "OK" if not stalled else (paper_action if epistemic_mode == "paper" else solve_action),
    }
    if stalled:
        out["solve_action"] = solve_action
        out["paper_action"] = paper_action
        if program_path is not None:
            prog_mod = _load_program_module()
            prog_data = prog_mod.load(program_path)
            target_prop = prop_id
            if not target_prop:
                active = list((prog_data.get("focus") or {}).get("active") or [])
                if len(active) == 1:
                    target_prop = active[0]
            if target_prop:
                out["decomposition"] = prog_mod.decompose(
                    prog_data,
                    target_prop,
                    out_dir=decompose_out_dir,
                    repo_root=Path(program_path).resolve().parent,
                )
            else:
                out["decomposition_hint"] = "pass --prop-id <id> (or set a single focus.active node in program.json) to emit attack pack"
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("ledger", type=Path)
    ap.add_argument("--min-run", type=int, default=4)
    ap.add_argument("--band", type=float, default=0.03)
    ap.add_argument("--verdict-key", default="verdict")
    ap.add_argument("--title-key", default="title")
    ap.add_argument("--metric-key", default="headline_metric")
    ap.add_argument("--metric-regex", default=None, help="one capture group; the largest match per entry is its score")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--fail-on-flag", action="store_true")
    a = ap.parse_args(argv)
    entries = [json.loads(l) for l in a.ledger.read_text(encoding="utf-8").splitlines() if l.strip()]
    res = check(entries, a.min_run, a.band, a.verdict_key, a.title_key, a.metric_key, a.metric_regex)
    if a.json:
        print(json.dumps(res, ensure_ascii=False))
    elif res["flagged"]:
        held = [k for k, v in res["signals"].items() if v]
        print(f"POLISHING {len(res['run'])} entries ({res['run'][0]}–{res['run'][-1]}) of '{res['family']}': {', '.join(held)}")
        print("  Re-check against the north star before the next run: does the next step test a core criterion,")
        print("  keep the method minimal, and say how the result would carry to another setting?")
    else:
        print(f"OK no polishing run (latest non-pass run: {len(res['run'])} entries)")
    return 1 if (a.fail_on_flag and res["flagged"]) else 0


if __name__ == "__main__":
    raise SystemExit(main())
