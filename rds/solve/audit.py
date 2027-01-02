"""Zero-token upstream drift scanner and 4-gate autonomous decision triage."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

from rds.kernel import fs as _fs
from rds.kernel import workspace as _ws
from rds.solve import zero_to_one as _z2o

sys.dont_write_bytecode = True

DECISION_VERDICTS = ("AUTONOMOUS_EXECUTE", "PROBE_FIRST_THEN_DECIDE", "REJECT_POOR_DECISION", "ESCALATE_PARETO_FORK")
_SKIP_DIRS = frozenset({
    ".git", ".venv", "venv", "node_modules", "__pycache__", "build", "dist",
    "archive", "scratch", "tests", ".gate_cache", ".pytest_cache", "reviews", "review_out",
})
_THEORY_FILE_RE = re.compile(r"(?:\.lean$|(?:theory|proof|formula|conjecture|theorem|lemma|math_closure).*\.md$)", re.I)
_EMPIRICAL_FILE_RE = re.compile(r"(?:^results\.json$|(?:report|eval|metrics|summary|benchmark|probe).*\.json$)", re.I)
_FALSIFIED_CUE_RE = re.compile(r"\b(?:falsified|refuted|dead\s+end|failed|negative\s+result|limitation)\b|证伪|死胡同|失败|否定|止损", re.I)
_DEFER_RE = re.compile(r"\b(?:phase\s*[12]\s*(?:mvp|shim|only)|next\s+(?:week|sprint|month)|human\s+(?:timeline|schedule|calendar))\b|按?(?:人类|人工)(?:工期|排期)|先打临时补丁", re.I)


_SWITCH_KW_RE = re.compile(r"\b(?:use|enable|with|aux|add)_[a-z0-9_]+\s*=", re.I)


def _iter_safe_files(root: Path, *, max_depth: int = 3, max_files: int = 80) -> list[Path]:
    out: list[Path] = []
    if not root.is_dir():
        return out
    base_depth = len(root.parts)
    for dirpath, dirnames, filenames in os.walk(root):
        cur = Path(dirpath)
        depth = len(cur.parts) - base_depth
        dirnames[:] = sorted(
            d for d in dirnames
            if d not in _SKIP_DIRS and not d.startswith(".") and depth < max_depth and not _fs.is_reparse_or_link(cur / d)
        )
        for fn in sorted(filenames):
            if not _fs.is_reparse_or_link(p := cur / fn):
                out.append(p)
                if len(out) >= max_files:
                    return out
    return out


def scan_upstream_drift(project_root: Path, *, now: float | None = None) -> dict[str, Any]:
    """Zero-token scan for theory-vs-empirical drift and zero-falsification smell."""
    root = Path(project_root).resolve()
    now_ts = time.time() if now is None else float(now)
    recent_theory: list[tuple[float, str]] = []
    patchwork_files: list[dict[str, Any]] = []
    latest_emp_mtime, latest_emp_path, seen = 0.0, "", set()
    scan_roots = [root] + [d for name in ("models", "src", "research_outputs", "experiments", "ledger", "theory", "docs") if (d := root / name).is_dir()]
    for sroot in scan_roots:
        for p in _iter_safe_files(sroot, max_depth=(1 if sroot == root else 3), max_files=80):
            if p in seen:
                continue
            seen.add(p)
            try:
                mt = p.stat().st_mtime
            except OSError:
                continue
            rel = p.relative_to(root).as_posix()
            if p.suffix == ".py":
                try:
                    hits = _SWITCH_KW_RE.findall(p.read_text(encoding="utf-8-sig", errors="replace"))
                    if len(hits) >= 6:
                        patchwork_files.append({"path": rel, "switch_flags": len(hits)})
                except OSError:
                    pass
            elif _THEORY_FILE_RE.search(rel) and (now_ts - mt) <= 72 * 3600:
                recent_theory.append((mt, rel))
            elif _EMPIRICAL_FILE_RE.search(p.name) and mt > latest_emp_mtime:
                latest_emp_mtime, latest_emp_path = mt, rel
    prof_info = _ws.infer_project_profile(root)
    newer_theory = [rel for mt, rel in sorted(recent_theory, reverse=True) if mt > latest_emp_mtime]
    baroque_triggered = len(newer_theory) >= 4 and not prof_info.get("exempt_baroque_theory_drift")
    emp_age_h = round((now_ts - latest_emp_mtime) / 3600.0, 1) if latest_emp_mtime > 0 else None
    zero_falsif, hyp_count = False, 0
    if isinstance(prog_obj := _fs.read_json_safe(root / "program.json"), dict) and isinstance(props := prog_obj.get("propositions"), list):
        hyp_count = len(props)
        has_f = any(str(pr.get("status") or "").lower() in ("falsified", "refuted", "failed") for pr in props if isinstance(pr, dict))
        zero_falsif = hyp_count >= 4 and not has_f
    elif (nb_p := root / "NOTEBOOK.md").is_file():
        nb_txt = nb_p.read_text(encoding="utf-8-sig", errors="replace")
        bullets = [ln for ln in nb_txt.splitlines() if ln.strip().startswith("- ")]
        if len(bullets) >= 6 and not _FALSIFIED_CUE_RE.search(nb_txt):
            hyp_count, zero_falsif = len(bullets), True
    signals: list[str] = []
    if patchwork_files:
        signals.append(f"[PATCHWORK_BLOAT] {len(patchwork_files)} Python module(s) with >=6 switch flags ({patchwork_files[0]['path']})")
    if baroque_triggered:
        age_s = f", latest empirical receipt {emp_age_h}h old" if emp_age_h is not None else ", no empirical receipt found"
        signals.append(f"[BAROQUE_THEORY_DRIFT] {len(newer_theory)} recent theory/Lean files newer than empirical results{age_s}")
    if zero_falsif:
        signals.append(f"[ZERO_FALSIFICATION_SMELL] {hyp_count} active items with 0 recorded falsifications or failure boundaries")
    return {
        "project_root": str(root), "patchwork_files": patchwork_files,
        "baroque_theory_drift": {
            "triggered": baroque_triggered, "recent_theory_count": len(newer_theory),
            "latest_empirical_path": latest_emp_path, "latest_empirical_age_h": emp_age_h, "theory_files": newer_theory[:6],
        },
        "zero_falsification_smell": {"triggered": zero_falsif, "hypothesis_count": hyp_count},
        "signals": signals,
        "drift_sig": hashlib.sha256("\n".join(signals).encode("utf-8")).hexdigest()[:12] if signals else "",
    }


def build_reflection_nudge(
    turn_count: int, elapsed_min: float, *, drift_signals: list[str] | None = None,
    min_turns: int = 12, min_elapsed_min: float = 30.0,
) -> str:
    if turn_count < min_turns or elapsed_min < min_elapsed_min:
        return ""
    extra = f" Active drift: {len(drift_signals)}." if drift_signals else ""
    return f"[Reflection · {turn_count} turns/{int(elapsed_min)}m]{extra} Verify root mechanism, test minimal counterexample, or query `rds memory graph analogy`."


def evaluate_decision(
    summary: str, *, chosen_kind: str = "elevate_proof", alternative_kind: str = "none",
    elevation_available: bool = False, gpu_minutes: float = 0.0, cpu_probe_minutes: float = 0.0,
    subtasks: int = 1, parallel_workers: int = 1, max_subtask_minutes: float = 0.0, rationale: str = "",
    human_schedule_deferral: bool = False, deadline_freeze: bool = False, probed_yet: bool = True,
    reversible: bool = True, has_primary_evidence: bool = True, falsification_line: str = "",
    ab_poll: bool = False, changes_goal_or_sampling: bool = False,
    deletes_prose_or_verified_component: bool = False, consecutive_failures: int = 0, gpu_authorized: bool = False,
) -> dict[str, Any]:
    """Zero-token 4-gate decision quality & post-human parallel critical-path triage."""
    ck, ak = (chosen_kind or "elevate_proof").strip().lower(), (alternative_kind or "none").strip().lower()
    fline = " ".join((falsification_line or "").split()).strip()
    n_sub, req_w = max(1, int(subtasks)), max(1, int(parallel_workers))
    eff_w = min(8, n_sub, req_w) if (n_sub >= 2 and req_w >= 2) else min(8, max(n_sub, req_w))
    gpu_min = float(gpu_minutes) if (0.0 < float(gpu_minutes) < 1e9) else 0.0
    ser_min = float(cpu_probe_minutes) if (0.0 < float(cpu_probe_minutes) < 1e9) else 0.0
    span_fl = float(max_subtask_minutes) if (0.0 < float(max_subtask_minutes) < 1e9) else 0.0
    crit_min = round(max(span_fl, ser_min / eff_w), 2) if (ser_min > 0.0 or span_fl > 0.0) else 0.0
    rec_fan = bool(n_sub >= 2 or (gpu_min == 0.0 and ser_min > 15.0 and req_w <= 1))
    sug_w = eff_w if eff_w >= 2 else (min(6, max(2, int(round(ser_min / 12.0)))) if rec_fan else 1)
    proj_span = round(max(span_fl, ser_min / sug_w), 2) if (ser_min > 0.0 or span_fl > 0.0) else 0.0
    cf = int(consecutive_failures)
    pareto = [
        lbl for cond, lbl in (
            (changes_goal_or_sampling, "changes_goal_or_sampling"),
            (deletes_prose_or_verified_component, "deletes_prose_or_verified_component"),
            ((gpu_min > 0.0 or ck == "gpu_training") and not gpu_authorized, f"gpu_budget_{gpu_min:g}m"),
            (cf >= 2, f"consecutive_failures_{cf}"),
            (ak == "pareto_thesis" or ck == "pareto_choice", "non_dominated_thesis_fork"),
            (not reversible, "irreversible_action"),
        )
        if cond
    ]
    is_pareto = bool(pareto)
    needs_probe = bool(not is_pareto and 0.0 < crit_min <= 15.0 and not probed_yet)
    errs = [
        msg for cond, msg in (
            (not deadline_freeze and gpu_min == 0.0 and ck != "gpu_training" and (human_schedule_deferral or _DEFER_RE.search(f"{summary or ''} {rationale or ''}")),
             "HUMAN_SCHEDULE_DEFERRAL: price 0-GPU work by concurrent critical path max(t_i), not human calendar"),
            (ck in ("narrow_caveat", "patch_flag") and not deadline_freeze and (elevation_available or (gpu_min == 0.0 and 0.0 < crit_min <= 20.0)),
             "DOMINATED_BY_ELEVATION: prefer <=20m 0-GPU root elevation over caveat or patch flag"),
            (ab_poll and not is_pareto and (
                ak in ("narrow_caveat", "patch_flag", "idle_wait")
                or ck in ("elevate_proof", "simplify_mechanism", "cpu_probe", "refactor", "candidate_stage")
            ),
             "STRAWMAN_AB_POLL: 0-GPU reversible upgrade dominates; execute directly"),
            (not is_pareto and not needs_probe and not has_primary_evidence,
             "UNGROUNDED_PRIMARY_TRUTH: inspect primary code/results or run a <=5m probe first"),
            (not is_pareto and not needs_probe and not fline,
             "MISSING_FALSIFICATION_LINE: attach an explicit verification/rollback criterion"),
        )
        if cond
    ]
    if errs:
        verdict, action = "REJECT_POOR_DECISION", "Fix decision errors, bind a falsification line, and execute directly."
    elif is_pareto:
        verdict, action = "ESCALATE_PARETO_FORK", "Present symmetric non-dominated Pareto A/B options for human choice."
    elif needs_probe:
        verdict, action = "PROBE_FIRST_THEN_DECIDE", f"Run the ~{crit_min:g}m 0-GPU probe first, then commit from measured evidence."
    else:
        verdict, action = "AUTONOMOUS_EXECUTE", f"Execute directly and verify against `{fline}`."
    return {
        "summary": " ".join((summary or "").split()).strip(), "verdict": verdict, "quality_ok": not errs,
        "quality_errors": errs, "pareto_reasons": pareto, "chosen_kind": ck, "alternative_kind": ak,
        "falsification_line": fline,
        "parallel_plan": {
            "subtasks": n_sub, "effective_workers": eff_w, "suggested_workers": sug_w,
            "serial_minutes": ser_min, "critical_path_minutes": crit_min,
            "projected_span_minutes": proj_span, "recommend_swarm_fanout": rec_fan,
        },
        "zero_to_one_pivot": _z2o.build_stall_pivot_pack(f"consecutive_failures_{cf}") if cf >= 2 else None,
        "recommended_action": action,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Zero-token upstream drift scanner.")
    ap.add_argument("target", nargs="?", type=Path, default=Path("."))
    ap.add_argument("--drift-only", action="store_true")
    ap.add_argument("--mode", default="drift")
    args, _ = ap.parse_known_args(argv)
    print(json.dumps(scan_upstream_drift(args.target if args.target.is_dir() else args.target.parent), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
