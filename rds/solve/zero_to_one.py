"""Mechanical `C_task` replay comparator, thin-spec Lean Comparator audit, and cross-domain stall pivot."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import posixpath
import re
import sys
from pathlib import Path
from typing import Any, Callable, Sequence, TypedDict

sys.dont_write_bytecode = True

from rds.kernel import fs as _fs  # noqa: E402
from rds.solve import symbolic as _sym  # noqa: E402

EPISTEMIC_BOUNDARY = "[UNVERIFIED TRACE METHODOLOGY — NEVER CITE UNREVIEWED EXTERNAL CLAIMS AS PROVED THEOREMS]"
MIN_REPLAY_PROBES = 10
_SPEC_FILE_RE = re.compile(r"(?:^|/)(?:specs?/|challenges?/|(?:spec|challenge)(?:[_-][^/]+)?\.lean$)", re.I)
_LEAN_ESCAPE_RE = re.compile(r"\b(?:sorry|sorryAx|admit|axiom|unsafe|opaque|partial|native_decide)\b|@\[[^\]]*\b(?:implemented_by|extern)\b")
_DEFAULT_PROTECTED_IMPROVER_PATHS = ("rds/memory/consolidate.py", "rds/solve/zero_to_one.py", "CHARTER.md", "AGENTS.md")

BranchEvidence = TypedDict("BranchEvidence", {
    "branch_id": str, "parent_id": str, "delta": dict[str, object], "reward": float | None, "status": str,
    "behavior_refs": list[str], "history_refs": list[str], "execution_receipt": str, "failure_class": str | None,
})
TaskScope = TypedDict("TaskScope", {
    "authorized_task_paths": list[str], "protected_improver_paths": list[str],
    "objective": str, "metric_protocol": str, "evaluator_digest": str,
}, total=False)
TaskCandidate = TypedDict("TaskCandidate", {
    "candidate_id": str, "round_id": str, "parent_ids": list[str], "changed_paths": list[str],
    "objective": str, "metric_protocol": str, "evaluator_digest": str, "patch_summary": str, "payload": dict[str, Any],
}, total=False)
ScopeReceipt = TypedDict("ScopeReceipt", {"ok": bool, "violations": list[str]})
BehaviorDiff = TypedDict("BehaviorDiff", {
    "ok": bool, "unique_probe_count": int, "llm_calls": int, "inputs_matched": bool, "repeatable": bool,
    "protected_regressions": int, "has_task_relevant_difference": bool, "violations": list[str],
})
MatchedScoreReceipt = TypedDict("MatchedScoreReceipt", {
    "candidate_score": float, "baseline_score": float, "protocol_matched": bool, "cost_improved": bool, "budget_matched": bool,
}, total=False)
TaskDecision = TypedDict("TaskDecision", {
    "ok": bool, "verdict": str, "candidate_id": str, "lineage": list[str],
    "promote_champion": bool, "score_delta": float | None, "gate_failures": list[str],
})


def _norm_rel(p: str) -> str:
    raw = str(p or "").replace("\\", "/").strip()
    return raw if (not raw or raw.startswith("/") or (len(raw) >= 2 and raw[1] == ":")) else posixpath.normpath(raw)


def _norm_rel_checked(p: str) -> tuple[str, str]:
    raw = str(p or "").replace("\\", "/").strip()
    if not raw:
        return "", "EMPTY_PATH"
    if raw.startswith("/") or (len(raw) >= 2 and raw[1] == ":"):
        return raw.lower(), f"ABSOLUTE_PATH:{raw}"
    if ".." in raw.split("/"):
        return raw.lower(), f"PATH_TRAVERSAL:{raw}"
    norm = posixpath.normpath(raw)
    return (norm.lower(), f"PATH_TRAVERSAL:{raw}") if (norm == ".." or norm.startswith("../")) else (norm, "")


def strip_lean_comments(src: str) -> tuple[str, bool]:
    clean = _sym.strip_lean_comments_and_strings(src)
    depth, i, n = 0, 0, len(src)
    while i < n - 1:
        tok = src[i : i + 2]
        if tok == "/-":
            depth, i = depth + 1, i + 2
        elif tok == "-/" and depth > 0:
            depth, i = depth - 1, i + 2
        else:
            i += 1
    return clean, (depth > 0)


def audit_comparator_spec_separation(target: Path) -> dict[str, Any]:
    if _fs.is_reparse_or_link(target):
        raise ValueError(f"refusing symlink/reparse path: {target}")
    p = Path(target).expanduser().resolve()
    empty = {"ok": False, "lean_file_count": 0, "spec_files": [], "proof_files": [], "separated": False, "spec_escapes": [], "bloated_specs": []}
    if not p.exists():
        return {**empty, "error": "target_not_found"}
    lean_files: list[Path] = [p] if (p.is_file() and p.suffix.lower() == ".lean") else []
    base = p.parent if p.is_file() else p
    if p.is_dir():
        for root_s, dirs, files in os.walk(p, followlinks=False):
            cur = Path(root_s)
            dirs[:] = [d for d in sorted(dirs) if not d.startswith(".") and d not in {".lake", "build", "__pycache__", "node_modules"} and not _fs.is_reparse_or_link(cur / d)]
            lean_files.extend(cur / fn for fn in sorted(files) if fn.lower().endswith(".lean") and not _fs.is_reparse_or_link(cur / fn))
    if not lean_files:
        return {**empty, "error": "no_lean_files_found"}
    spec_files, proof_files, proof_srcs, escapes, bloated = [], [], [], [], []
    for lf in lean_files:
        rel = lf.name if p.is_file() else lf.relative_to(base).as_posix()
        clean, unclosed = strip_lean_comments(lf.read_text(encoding="utf-8-sig", errors="replace"))
        if _SPEC_FILE_RE.search(rel):
            spec_files.append(rel)
            if (nl := len([ln for ln in clean.splitlines() if ln.strip()])) > 220:
                bloated.append(f"{rel} ({nl} > 220)")
            if hits := (sorted(set(_LEAN_ESCAPE_RE.findall(clean))) + (["unclosed_block_comment"] if unclosed else [])):
                escapes.append({"file": rel, "escapes": hits})
        else:
            proof_files.append(rel)
            proof_srcs.append(clean)
    separated = (len(spec_files) == 1) if p.is_file() else (bool(spec_files) and bool(proof_files))
    joined = "\n".join(proof_srcs)
    linked = separated if p.is_file() else (separated and any(re.search(rf"\bimport\s+[^\n]*\b{re.escape(Path(sf).stem)}\b", joined) for sf in spec_files))
    return {
        "ok": (not escapes and separated and linked and not bloated), "lean_file_count": len(lean_files),
        "spec_files": spec_files, "proof_files": proof_files, "separated": separated,
        "proof_imports_spec": linked, "spec_escapes": escapes, "bloated_specs": bloated,
    }


def harvest_population(round_id: str, events: Sequence[dict[str, Any]], *, include_zero: bool = True) -> tuple[BranchEvidence, ...]:
    out: list[BranchEvidence] = []
    for ev in events:
        if not isinstance(ev, dict) or (round_id and str(ev.get("round_id") or "") and str(ev.get("round_id")) != str(round_id)):
            continue
        raw_rew = ev.get("reward")
        reward = float(raw_rew) if isinstance(raw_rew, (int, float)) and not isinstance(raw_rew, bool) else None
        status = str(ev.get("status") or ev.get("execution_status") or "UNKNOWN").upper()
        if not include_zero and reward == 0.0 and status in ("SUCCEEDED", "OK"):
            continue
        d_raw = ev.get("delta") or ev.get("config_diff")
        out.append({
            "branch_id": str(ev.get("branch_id") or ev.get("run_id") or ev.get("event_id") or f"b_{len(out)}"),
            "parent_id": str(ev.get("parent_id") or ""),
            "delta": dict(d_raw) if isinstance(d_raw, dict) else {"raw": str(d_raw or "")},
            "reward": reward, "status": status,
            "behavior_refs": [str(x) for x in (ev.get("behavior_refs") or [])],
            "history_refs": [str(x) for x in (ev.get("history_refs") or [])],
            "execution_receipt": str(ev.get("execution_receipt") or ""),
            "failure_class": str(ev["failure_class"]) if ev.get("failure_class") else None,
        })
    return tuple(out)


def synthesize_candidate(
    population: Sequence[BranchEvidence], scope: TaskScope,
    proposer: Callable[[Sequence[BranchEvidence], TaskScope], dict[str, Any]] | None = None, *, round_id: str = "",
) -> TaskCandidate:
    parent_ids = [b["branch_id"] for b in population]
    raw = dict(proposer(population, scope)) if proposer is not None else {}
    def_cid = f"tc_{hashlib.sha256((json.dumps(raw, sort_keys=True, default=str) if proposer else '|'.join(sorted(parent_ids))).encode()).hexdigest()[:10]}"
    return {
        "candidate_id": str(raw.get("candidate_id") or def_cid), "round_id": str(raw.get("round_id") or round_id),
        "parent_ids": list(raw.get("parent_ids") or parent_ids), "changed_paths": [_norm_rel(p) for p in (raw.get("changed_paths") or [])],
        "objective": str(raw.get("objective") or scope.get("objective") or ""),
        "metric_protocol": str(raw.get("metric_protocol") or scope.get("metric_protocol") or ""),
        "evaluator_digest": str(raw.get("evaluator_digest") or scope.get("evaluator_digest") or ""),
        "patch_summary": str(raw.get("patch_summary") or ("" if proposer else f"Synthesized from {len(parent_ids)} branches.")),
        "payload": dict(raw.get("payload") or {}),
    }


def check_task_scope(candidate: TaskCandidate, scope: TaskScope) -> ScopeReceipt:
    violations: list[str] = []
    auth_low = {_norm_rel(p).lower().rstrip("/") for p in (scope.get("authorized_task_paths") or []) if _norm_rel(p)}
    prot_low = {_norm_rel(p).lower().rstrip("/") for p in (scope.get("protected_improver_paths") or []) if _norm_rel(p)}
    for raw in (candidate.get("changed_paths") or []):
        rel, perr = _norm_rel_checked(raw)
        if perr:
            violations.append(perr)
            continue
        low = rel.lower()
        if any(low == pr or low.startswith(pr + "/") for pr in prot_low):
            violations.append(f"PROTECTED_IMPROVER_PATH_TOUCHED:{rel}")
        if auth_low and not any(low == au or low.startswith(au + "/") for au in auth_low):
            violations.append(f"OUT_OF_TASK_SCOPE:{rel}")
    for key in ("objective", "metric_protocol", "evaluator_digest"):
        sv, cv = str(scope.get(key) or ""), str(candidate.get(key) or "")
        if sv and cv != sv:
            violations.append(f"{key.upper()}_MODIFIED")
    return {"ok": not violations, "violations": violations}


def _strict_finite_num(val: Any) -> float | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    try:
        fv = float(val)
    except (OverflowError, ValueError, TypeError):
        return None
    return fv if math.isfinite(fv) else None


def _strict_int(val: Any) -> int | None:
    return int(val) if (isinstance(val, int) and not isinstance(val, bool)) else None


def _strict_nonneg_int(val: Any) -> int | None:
    return iv if ((iv := _strict_int(val)) is not None and iv >= 0) else None


def _validate_probe_fields(p: dict[str, Any], label: str) -> list[str]:
    errs = [f"PROBE_INVALID_LLM_CALLS:{label}:{p.get('llm_calls')!r}"] if ("llm_calls" in p and _strict_nonneg_int(p.get("llm_calls")) is None) else []
    errs.extend(f"PROBE_INVALID_BOOL:{bk}:{label}:{p.get(bk)!r}" for bk in ("repeatable", "protected", "regression") if bk in p and not isinstance(p.get(bk), bool))
    return errs


def replay_behavior(
    candidate: TaskCandidate, baseline: dict[str, Any], probes: Sequence[dict[str, Any]],
    *, min_probes: int = MIN_REPLAY_PROBES, evaluator: Callable[[dict[str, Any], dict[str, Any]], Any] | None = None,
) -> BehaviorDiff:
    seen_ids, seen_inputs, uniq_probes, probe_llm, violations = set(), set(), [], 0, []
    for idx, p in enumerate(probes):
        if not isinstance(p, dict):
            violations.append(f"PROBE_INVALID_RECORD:{idx}")
            continue
        pid = str(p.get("probe_id") or p.get("id") or "").strip()
        if p_errs := _validate_probe_fields(p, pid or str(idx)):
            violations.extend(p_errs)
            continue
        if p.get("llm_calls") is not None:
            probe_llm += int(p["llm_calls"])
        if "input" not in p and "inputs" not in p:
            violations.append(f"PROBE_MISSING_INPUT:{pid or idx}")
            continue
        dig = hashlib.sha256(json.dumps(p.get("input", p.get("inputs")), sort_keys=True, default=str).encode("utf-8")).hexdigest()[:16]
        if (pid and pid in seen_ids) or dig in seen_inputs:
            continue
        if pid:
            seen_ids.add(pid)
        seen_inputs.add(dig)
        uniq_probes.append(p)
    mp_ok = _strict_int(min_probes)
    if mp_ok is None:
        violations.append(f"INVALID_MIN_PROBES:{min_probes!r}")
    eff_min = max(MIN_REPLAY_PROBES, mp_ok if mp_ok is not None else MIN_REPLAY_PROBES)
    if len(uniq_probes) < eff_min:
        violations.append(f"INSUFFICIENT_UNIQUE_PROBES:{len(uniq_probes)}<{eff_min}")
    has_cl = isinstance(candidate, dict) and "llm_calls" in candidate
    raw_cl = candidate.get("llm_calls") if has_cl else 0
    if has_cl and _strict_nonneg_int(raw_cl) is None:
        violations.append(f"CANDIDATE_INVALID_LLM_CALLS:{raw_cl!r}")
        llm_calls = -1
    else:
        llm_calls = int(raw_cl) + probe_llm
        if llm_calls != 0:
            violations.append(f"REPLAY_LLM_CALLS_NONZERO:{llm_calls}")
    diffs, regressions, repeatable = 0, 0, True
    for pr in uniq_probes:
        if evaluator is not None:
            b1, c1, c2 = evaluator(baseline, pr), evaluator(candidate, pr), evaluator(candidate, pr)
            repeatable, diffs = repeatable and (c1 == c2), diffs + int(c1 != b1)
            regressions += int(bool(pr.get("protected")) and isinstance(b1, (int, float)) and isinstance(c1, (int, float)) and c1 < b1)
        else:
            repeatable = repeatable and (pr.get("repeatable") is not False)
            diffs += int(pr.get("candidate_output") != pr.get("baseline_output"))
            regressions += int(bool(pr.get("protected")) and bool(pr.get("regression")))
    violations.extend(
        msg for cond, msg in (
            (not repeatable, "REPLAY_NOT_REPEATABLE"),
            (regressions > 0, f"PROTECTED_REGRESSIONS:{regressions}"),
            (diffs == 0 and bool(uniq_probes), "NO_TASK_RELEVANT_BEHAVIORAL_DIFF"),
        )
        if cond
    )
    return {
        "ok": not violations, "unique_probe_count": len(uniq_probes), "llm_calls": llm_calls,
        "inputs_matched": True, "repeatable": repeatable, "protected_regressions": regressions,
        "has_task_relevant_difference": diffs > 0, "violations": violations,
    }


def decide_task_candidate(candidate: TaskCandidate, validity: ScopeReceipt, behavior: BehaviorDiff, scores: MatchedScoreReceipt) -> TaskDecision:
    failures = [*list(validity.get("violations") or []), *list(behavior.get("violations") or [])]
    if not validity.get("ok") and not validity.get("violations"):
        failures.append("SCOPE_VALIDITY_FAILED")
    if not behavior.get("ok") and not behavior.get("violations"):
        failures.append("BEHAVIOR_REPLAY_FAILED")
    for bk, code in (("protocol_matched", "SCORE_PROTOCOL_MISMATCH"), ("budget_matched", "SCORE_BUDGET_MISMATCH")):
        if (bv := scores.get(bk)) is False:
            failures.append(code)
        elif bv is not None and not isinstance(bv, bool):
            failures.append(f"INVALID_BOOL_FIELD:{bk}={bv!r}")
    cs, bs = scores.get("candidate_score"), scores.get("baseline_score")
    raw_delta = delta_disp = None
    if cs is None or bs is None:
        failures.append("MISSING_MATCHED_SCORES")
    elif (fcs := _strict_finite_num(cs)) is None or (fbs := _strict_finite_num(bs)) is None:
        failures.append("NON_FINITE_SCORES")
    elif not math.isfinite(cand_d := fcs - fbs):
        failures.append("NON_FINITE_SCORE_DELTA")
    else:
        raw_delta, delta_disp = cand_d, round(cand_d, 6)
        if raw_delta < 0.0:
            failures.append(f"SCORE_REGRESSION:{raw_delta:.3e}")
    ok = not failures
    promote = bool(ok and raw_delta is not None and (raw_delta > 0.0 or bool(scores.get("cost_improved"))))
    verdict = "PROMOTE_CHALLENGER" if promote else ("RETAIN_NON_REGRESSING_TIE" if ok else "REJECT")
    return {
        "ok": ok, "verdict": verdict, "candidate_id": str(candidate.get("candidate_id") or ""),
        "lineage": list(candidate.get("parent_ids") or []), "promote_champion": promote,
        "score_delta": delta_disp, "gate_failures": failures,
    }


def commit_task_decision(target_root: Path | str, decision: TaskDecision, *, from_id: str, to_id: str, evidence: list[str], root: Path | str | None = None) -> dict[str, Any]:
    if not decision.get("ok"):
        return {"ok": False, "code": "TASK_DECISION_NOT_ACCEPTED", "errors": decision.get("gate_failures") or ["rejected"]}
    rel = "replaces" if decision.get("promote_champion") else "supplements"
    base = Path(root or target_root).expanduser().resolve()
    from rds.memory import ctx_graph as _cg
    g = _cg.ContextGraph((base.parent if base.is_file() else base) / ".rds" / "context_graph")
    n = g.add_node(
        logical_id=f"c_task:{decision.get('candidate_id') or to_id}",
        payload={
            "kind": "decision", "status": "pass", "from_id": from_id, "to_id": to_id, "relation": rel,
            "verdict": decision["verdict"], "score_delta": decision["score_delta"],
            "evidence": list(evidence), "consolidation_lineage": list(decision.get("lineage") or []),
        },
        tags=("c_task", rel),
    )
    return {"ok": True, "node_id": n.id, "relation": rel, "verdict": decision["verdict"]}


def collect_round_evidence(branches: Sequence[dict[str, Any]], *, round_id: str = "") -> tuple[BranchEvidence, ...]:
    return harvest_population(round_id, branches, include_zero=True)


def evaluate_task_consolidation(
    *, modified_files: Sequence[str], probes: Sequence[dict[str, Any]], s_cand: float, s_cur: float,
    protected_paths: Sequence[str] = _DEFAULT_PROTECTED_IMPROVER_PATHS, authorized_task_paths: Sequence[str] = (),
    min_probes: int = MIN_REPLAY_PROBES, protocol_matched: bool = True, budget_matched: bool = True, llm_calls: Any = 0,
) -> dict[str, Any]:
    cand: TaskCandidate = {"candidate_id": "tc_eval", "round_id": "", "parent_ids": [], "changed_paths": [str(p) for p in modified_files], "llm_calls": llm_calls, "payload": {}}
    merged_prot = tuple(dict.fromkeys([*_DEFAULT_PROTECTED_IMPROVER_PATHS, *(str(p) for p in protected_paths)]))
    mp = _strict_int(min_probes)
    validity = check_task_scope(cand, {"authorized_task_paths": list(authorized_task_paths), "protected_improver_paths": list(merged_prot)})
    norm_p = [
        {
            "probe_id": str(p.get("probe_id") or p.get("id") or ""),
            **({"input": p["input"]} if "input" in p else ({"inputs": p["inputs"]} if "inputs" in p else {})),
            "baseline_output": p.get("baseline_output", p.get("cur_action")),
            "candidate_output": p.get("candidate_output", p.get("cand_action")),
            **{k: p[k] for k in ("llm_calls", "protected", "regression", "repeatable") if k in p},
        }
        if isinstance(p, dict) else p
        for p in probes
    ]
    behavior = replay_behavior(cand, {}, norm_p, min_probes=max(MIN_REPLAY_PROBES, mp if mp is not None else MIN_REPLAY_PROBES))
    scores: MatchedScoreReceipt = {
        "baseline_score": s_cur, "candidate_score": s_cand,
        "protocol_matched": protocol_matched, "budget_matched": budget_matched,
    }
    dec = decide_task_candidate(cand, validity, behavior, scores)
    return {**dec, "accepted": bool(dec["ok"]), "validity": validity, "behavior": behavior}


def _cross_domain_analogies_for_stall(query: str, *, project_root: Path | None = None, exclude_project: str = "", limit: int = 3) -> list[dict[str, Any]]:
    if not (q := str(query or "").strip()):
        return []
    try:
        from rds.kernel import profile as _profile, workspace as _ws
        from rds.memory import ctx_analogy as _can, ctx_graph as _cg
        prof = _profile.load_profile()
        sr = str(prof.get("tracekb_root") or "").strip() if isinstance(prof, dict) else ""
        root = Path(project_root).expanduser().resolve() if project_root else Path(_ws.discover_workspace()["project_root"]).resolve()
        excl, out, seen = exclude_project or root.name, [], set()
        keys = ("source_project", "title", "shared_obstructions", "transferable_operator", "unverified_in_current", "falsification_probe_hint", "untrusted_data")
        for gd in _can.resolve_graph_dirs(project_root=root, profile_store_root=(sr or None), include_local=True):
            try:
                res = _can.find_cross_domain_analogies(_cg.ContextGraph(gd, auto_init=False), q, exclude_project=excl, limit=limit)
            except Exception:
                continue
            for it in res.get("analogies") or []:
                key = (str(it.get("source_project") or "").casefold(), str(it.get("logical_id") or it.get("node_id") or ""))
                if key not in seen:
                    seen.add(key)
                    out.append({k: it.get(k, "") for k in keys})
        return out[: max(0, int(limit))]
    except Exception:
        return []


def build_stall_pivot_pack(
    reason: str = "", *, drift_signals: list[str] | None = None,
    project_root: Path | None = None, query: str = "", exclude_project: str = "", limit: int = 3,
) -> dict[str, Any]:
    q_eff = query.strip() or " ".join(x for x in (reason, *(drift_signals or ())) if str(x).strip())
    return {
        "triggered": True, "reason": reason or "stall_or_upstream_drift", "epistemic_boundary": EPISTEMIC_BOUNDARY,
        "drift_signals": list(drift_signals or [])[:3],
        "cross_domain_analogies": _cross_domain_analogies_for_stall(q_eff, project_root=project_root, exclude_project=exclude_project, limit=limit),
    }


def auto_trigger_on_stall(stall_rounds: int, *, reason: str = "") -> dict[str, Any] | None:
    return build_stall_pivot_pack(reason or f"consecutive_stall_{int(stall_rounds)}_rounds") if int(stall_rounds) >= 2 else None


def inject_status_pivot_if_stalled(
    stall_info: dict[str, Any] | None, session_pins_info: dict[str, Any] | None,
    advisories: list[str], *, is_tool_repo: bool = False,
) -> dict[str, Any] | None:
    if is_tool_repo:
        return None
    stalled = bool((stall_info or {}).get("flagged") or (stall_info or {}).get("boomerang"))
    cf = int((session_pins_info or {}).get("consecutive_failures") or 0)
    if not (stalled or cf >= 2 or any("ADVISOR_RECOMMENDED" in a for a in advisories)):
        return None
    return build_stall_pivot_pack(f"tuning_stall:{(stall_info or {}).get('family', 'active')}" if stalled else f"consecutive_failures:{cf}")


def _err_json(code: str, detail: str = "") -> int:
    print(json.dumps({"ok": False, "accepted": False, "error": code, **({"detail": detail} if detail else {})}, ensure_ascii=False, indent=2, allow_nan=False))
    return 2


def _run_consolidate_cli(argv: list[str]) -> int:
    cp = argparse.ArgumentParser(prog="rds solve consolidate", description="Evaluate a C_task consolidation candidate.")
    cp.add_argument("--candidate", default="")
    cp.add_argument("--input", dest="input_spec", default="")
    cp.add_argument("--json", action="store_true")
    args = cp.parse_args(argv)
    if not (spec_raw := (args.candidate or args.input_spec or "").strip()):
        return _err_json("MISSING_CANDIDATE_JSON")
    sp = Path(spec_raw).expanduser()
    try:
        obj = json.loads(sp.read_text(encoding="utf-8-sig") if sp.is_file() else spec_raw)
    except (OSError, ValueError) as exc:
        return _err_json(f"INVALID_CANDIDATE_JSON:{exc}")
    if not isinstance(obj, dict):
        return _err_json("CANDIDATE_NOT_OBJECT")
    mod_files = obj.get("modified_files") if "modified_files" in obj else obj.get("changed_paths")
    if not isinstance(mod_files, list) or not all(isinstance(x, str) for x in mod_files):
        return _err_json("INVALID_MODIFIED_FILES")
    if not isinstance(probes := obj.get("probes"), list):
        return _err_json("INVALID_PROBES")
    for idx, p in enumerate(probes):
        if not isinstance(p, dict):
            return _err_json("INVALID_PROBE_RECORD", str(idx))
        if p_errs := _validate_probe_fields(p, str(p.get("probe_id") or p.get("id") or idx)):
            return _err_json("INVALID_PROBE_FIELD", ";".join(p_errs))
    if (s_cand := _strict_finite_num(obj.get("s_cand"))) is None or (s_cur := _strict_finite_num(obj.get("s_cur"))) is None:
        return _err_json("INVALID_SCORE_TYPE", "s_cand and s_cur must be finite numbers")
    for bk in ("protocol_matched", "budget_matched"):
        if bk in obj and not isinstance(obj[bk], bool):
            return _err_json("INVALID_BOOL_FIELD", f"{bk} must be boolean")
    mp = _strict_int(obj["min_probes"]) if "min_probes" in obj else MIN_REPLAY_PROBES
    if mp is None or mp < MIN_REPLAY_PROBES:
        return _err_json("POLICY_MIN_PROBES_BELOW_FLOOR", f"min_probes must be int >= {MIN_REPLAY_PROBES}")
    cand_prot: list[str] = []
    if "protected_paths" in obj:
        if not isinstance(raw_prot := obj["protected_paths"], list) or not all(isinstance(x, str) for x in raw_prot):
            return _err_json("INVALID_PROTECTED_PATHS")
        if not {_norm_rel(p).lower() for p in _DEFAULT_PROTECTED_IMPROVER_PATHS}.issubset({_norm_rel(p).lower() for p in raw_prot}):
            return _err_json("POLICY_PROTECTED_PATHS_WEAKENED")
        cand_prot = list(raw_prot)
    auth_paths = obj.get("authorized_task_paths", ())
    if not isinstance(auth_paths, (list, tuple)) or not all(isinstance(x, str) for x in auth_paths):
        return _err_json("INVALID_AUTHORIZED_PATHS")
    if "llm_calls" in obj and _strict_nonneg_int(obj.get("llm_calls")) is None:
        return _err_json("INVALID_LLM_CALLS", "llm_calls must be a non-negative integer")
    res = evaluate_task_consolidation(
        modified_files=mod_files, probes=probes, s_cand=s_cand, s_cur=s_cur,
        protected_paths=tuple(dict.fromkeys([*_DEFAULT_PROTECTED_IMPROVER_PATHS, *cand_prot])),
        authorized_task_paths=tuple(auth_paths), min_probes=mp,
        protocol_matched=obj.get("protocol_matched", True), budget_matched=obj.get("budget_matched", True), llm_calls=obj.get("llm_calls", 0),
    )
    print(json.dumps(res, ensure_ascii=False, indent=(2 if args.json else None), allow_nan=False))
    if res.get("accepted"):
        return 0
    return 2 if any(f.startswith(("NON_FINITE", "INVALID_", "PROBE_INVALID")) for f in res.get("gate_failures") or []) else 1


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if raw and raw[0] == "consolidate":
        return _run_consolidate_cli(raw[1:])
    ap = argparse.ArgumentParser(prog="rds zero-to-one", description="Thin-spec Comparator audit, C_task & cross-domain stall pivot.")
    ap.add_argument("--mode", choices=("all", "theory", "method", "stall"), default="all")
    ap.add_argument("--check-specs", type=Path, default=None)
    ap.add_argument("--query", default="")
    ap.add_argument("--project-root", type=Path, default=None)
    ap.add_argument("--exclude-project", default="")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(raw)
    if args.check_specs is not None:
        res = audit_comparator_spec_separation(args.check_specs)
        print(json.dumps(res, ensure_ascii=False, indent=2) if args.json else f"COMPARATOR_SPECS {'OK' if res['ok'] else 'FAIL'} specs={len(res['spec_files'])}")
        return 0 if res["ok"] else 1
    payload = {"mode": args.mode, **build_stall_pivot_pack(f"manual_query:{args.mode}", project_root=args.project_root, query=args.query, exclude_project=args.exclude_project)}
    print(json.dumps(payload, ensure_ascii=False, indent=2) if args.json else f"[zero-to-one · {args.mode}] {payload['epistemic_boundary']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
