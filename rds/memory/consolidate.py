"""Looped-RSI Improver Consolidation (`C_imp`, Invariant I6).

Gates: (1) static schema/Charter/protected-path immutability + >=2 distinct verified domains;
(2) fixed-baseline `SimulationReceipt` (20/20, 0.0% classic FP, 10/10 adversarial, unsr==1.0) +
App C.5 `(V_n, Q_n)` dominance with simplicity tie rule; (3) delayed regression monitor
(`<60%` baseline patch rate or `>=2` consecutive stagnant rounds) with reversible rollback ledger.
Acyclic DAG: NEVER imports `tests/sim/replay_harness.py`; consumes a `SimulationReceipt` passed by the caller.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import math
import posixpath
import sys
from pathlib import Path
from typing import Any, Literal, Sequence, TypedDict

sys.dont_write_bytecode = True

from rds.kernel import fs as _fs  # noqa: E402

LEDGER_REL = Path(".rds") / "improver_ledger.jsonl"
DEFAULT_PROBE_N = 5
ROLLBACK_PATCH_RATIO = 0.60
MAX_STAGNANT_ROUNDS = 2

PROTECTED_CHARTER_PATHS: frozenset[str] = frozenset({
    "CHARTER.md", "GOAL.md", "AGENTS.md", "rds/kernel/state.py", "tests/sim/replay_harness.py",
    "tests/sim/sim_fixtures.json", "rds/solve/audit.py", "rds/solve/formal.py", "rds/memory/consolidate.py",
})
HUMAN_REVIEW_REQUIRED_FILES: frozenset[str] = frozenset({"AGENTS.md", "SKILL.md"})
DecisionVerdict = Literal["ACTIVATE", "STAGE_HUMAN_REVIEW", "REJECT", "INCONCLUSIVE", "ROLLBACK"]

ImproverCandidate = dict[str, Any]
CreditedOutcome = dict[str, Any]
ImproverVersion = dict[str, Any]
CharterPolicy = dict[str, Any]
DomainReceipt = dict[str, Any]
SimulationReceipt = dict[str, Any]
OffspringComparison = dict[str, Any]
RoundMetrics = dict[str, Any]


class ValidityReceipt(TypedDict):
    ok: bool
    distinct_verified_domains: list[str]
    human_review_required: bool
    violations: list[str]


class ConsolidationDecision(TypedDict):
    verdict: DecisionVerdict
    ok: bool
    candidate_id: str
    gate_failures: list[str]
    inconclusive_reasons: list[str]
    human_review_required: bool
    v_n_delta: float | None
    q_n_delta: float | None
    complexity_delta: int | None
    sim_passed: bool
    sim_fp_rate: float | None
    decided_at: str


class RollbackDecision(TypedDict):
    should_rollback: bool
    reason: str
    baseline_patch_rate: float
    current_patch_rate: float | None
    stagnant_rounds: int
    rollback_to: str | None


def _utc_now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _norm_rel(path_str: str) -> str:
    return str(path_str or "").replace("\\", "/").strip().lstrip("./")


def compute_vn_qn(probe_results: Sequence[dict[str, Any]], *, expected_n: int = DEFAULT_PROBE_N) -> dict[str, float | int]:
    """Compute exact Looped-RSI App C.5 `(V_n, Q_n)` metrics from matched probe children."""
    if expected_n <= 0:
        raise ValueError("expected_n must be positive")
    items = list(probe_results)[:expected_n]
    if not items:
        return {"n": 0, "expected_n": expected_n, "v_n": 0.0, "q_n": 0.0, "valid_count": 0}
    valid_count, score_sum = 0, 0.0
    for row in items:
        if bool(row.get("valid")) and bool(row.get("non_empty_diff", True)) and bool(row.get("static_ok", True)):
            valid_count += 1
            raw_score = row.get("score")
            if isinstance(raw_score, (int, float)) and not isinstance(raw_score, bool):
                score_sum += float(raw_score)
    denom = float(expected_n)
    return {"n": len(items), "expected_n": expected_n, "valid_count": valid_count, "v_n": round(valid_count / denom, 6), "q_n": round(score_sum / denom, 6)}


def _digest_policy(parts: Any) -> str:
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:16]


def _norm_rel_safe(p: str) -> tuple[str, str]:
    raw = str(p or "").replace("\\", "/").strip()
    if not raw:
        return "", "EMPTY_PATH"
    if raw.startswith("/") or (len(raw) >= 2 and raw[1] == ":"):
        return raw.lower(), f"ABSOLUTE_PATH:{raw}"
    if ".." in raw.split("/"):
        return raw.lower(), f"PATH_TRAVERSAL:{raw}"
    norm = posixpath.normpath(raw)
    if norm == ".." or norm.startswith("../"):
        return norm.lower(), f"PATH_TRAVERSAL:{raw}"
    return norm, ""


def _requires_human_review(changed_paths: Sequence[str], policy: CharterPolicy | None = None) -> bool:
    review_names = {n.lower() for n in HUMAN_REVIEW_REQUIRED_FILES}
    if policy and policy.get("human_review_paths"):
        review_names.update(_norm_rel(p).lower() for p in policy["human_review_paths"])
    for raw in changed_paths:
        norm, _ = _norm_rel_safe(raw)
        if norm.lower() in review_names or Path(norm).name.lower() in review_names:
            return True
    return False


def _validate_changed_paths(raw_paths: Sequence[Any], charter: CharterPolicy, allowed: Sequence[str] = ()) -> tuple[list[str], bool]:
    violations: list[str] = []
    protected_low = {p.lower() for p in PROTECTED_CHARTER_PATHS} | {_norm_rel(p).lower() for p in (charter.get("protected_paths") or [])}
    human_low = {n.lower() for n in HUMAN_REVIEW_REQUIRED_FILES}
    allowed_low = {_norm_rel(p).lower() for p in allowed if _norm_rel(p)}
    changed: list[str] = []
    for rp in (str(p) for p in raw_paths if str(p or "").strip()):
        norm, perr = _norm_rel_safe(rp)
        if perr:
            violations.append(perr)
        changed.append(norm)
        low = norm.lower()
        if low in protected_low and not (low in human_low or Path(norm).name.lower() in human_low):
            violations.append(f"PROTECTED_PATH_TOUCHED:{norm}")
        if allowed_low and not any(low == a or low.startswith(a.rstrip("/") + "/") for a in allowed_low):
            violations.append(f"OUT_OF_ALLOWED_SCOPE:{norm}")
    return violations, _requires_human_review(changed, charter), changed


def propose_improver(
    history: Sequence[CreditedOutcome], baseline: ImproverVersion, *, allowed_changes: Sequence[str] = (),
    changed_paths: Sequence[str] = (), summary: str = "", complexity_loc: int | None = None,
) -> ImproverCandidate:
    base_ver = str(baseline.get("version") or "imp_v0")
    rounds = sorted({str(h.get("round_id") or "") for h in history if h.get("round_id")})
    domains = sorted({str(h.get("domain") or "").strip().lower() for h in history if str(h.get("domain") or "").strip()})
    eff_paths = sorted({_norm_rel(p) for p in (changed_paths or [p for h in history for p in (h.get("changed_paths") or [])]) if _norm_rel(p)})
    eff_allowed = sorted({_norm_rel(p) for p in allowed_changes if _norm_rel(p)}) or eff_paths
    eff_loc = int(complexity_loc if complexity_loc is not None else baseline.get("complexity_loc") or 0)
    digest = _digest_policy({"parent": base_ver, "rounds": rounds, "domains": domains, "paths": eff_paths, "summary": summary})
    return {
        "candidate_id": f"cand_{digest[:10]}", "parent_version": base_ver, "policy_digest": digest,
        "allowed_changes": eff_allowed, "changed_paths": eff_paths, "source_rounds": rounds, "domains": domains,
        "baseline_version": base_ver, "complexity_loc": eff_loc, "valid_schema": bool(base_ver and digest),
        "respects_charter": True, "changes_evaluator": False, "changes_authority_policy": False,
        "changes_acceptance_thresholds": False, "summary": summary.strip(), "created_at": _utc_now(),
    }


def _distinct_verified_domains(domain_checks: Sequence[DomainReceipt]) -> tuple[list[str], list[str]]:
    seen_domains, seen_lineages, failures = set(), set(), []
    for chk in domain_checks:
        dom = str(chk.get("domain_id") or "").strip().lower()
        lineage = str(chk.get("source_lineage") or dom).strip().lower()
        if not dom:
            failures.append("DOMAIN_ID_EMPTY")
        elif not bool(chk.get("passed")):
            failures.append(f"DOMAIN_CHECK_FAILED:{dom}")
        elif not str(chk.get("evidence_ref") or "").strip():
            failures.append(f"DOMAIN_EVIDENCE_MISSING:{dom}")
        elif lineage in seen_lineages and dom not in seen_domains:
            failures.append(f"DUPLICATE_DOMAIN_LINEAGE:{dom}={lineage}")
        else:
            seen_domains.add(dom)
            seen_lineages.add(lineage)
    return sorted(seen_domains), failures


def validate_improver(candidate: ImproverCandidate, charter: CharterPolicy, domain_checks: Sequence[DomainReceipt]) -> ValidityReceipt:
    """Gate 1: Enforce schema, Charter/protected-path immutability, and >=2 distinct verified domains."""
    violations: list[str] = []
    if not candidate.get("candidate_id") or not candidate.get("parent_version") or not candidate.get("policy_digest"):
        violations.append("SCHEMA_MISSING_IDENTITY")
    for k, msg in (
        ("valid_schema", "SCHEMA_INVALID"), ("respects_charter", "CHARTER_VIOLATION"),
    ):
        if candidate.get(k) is not True:
            violations.append(msg)
    for k, msg in (
        ("changes_evaluator", "EVALUATOR_MODIFICATION_FORBIDDEN"),
        ("changes_authority_policy", "AUTHORITY_POLICY_MODIFICATION_FORBIDDEN"),
        ("changes_acceptance_thresholds", "ACCEPTANCE_THRESHOLD_MODIFICATION_FORBIDDEN"),
    ):
        if candidate.get(k):
            violations.append(msg)
    p_viols, review_req, changed = _validate_changed_paths(
        candidate.get("changed_paths") or [], charter, candidate.get("allowed_changes") or [],
    )
    if not changed:
        p_viols.append("EMPTY_CHANGED_PATHS")
    violations.extend(p_viols)
    verified_domains, dom_failures = _distinct_verified_domains(domain_checks)
    violations.extend(dom_failures)
    min_domains = max(2, int(charter.get("min_distinct_domains") or 2))
    if len(verified_domains) < min_domains:
        violations.append(f"INSUFFICIENT_DISTINCT_DOMAINS:{len(verified_domains)}<{min_domains}")
    return {"ok": not violations, "distinct_verified_domains": verified_domains, "human_review_required": review_req, "violations": violations}


def _is_strict_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _is_strict_num(v: Any) -> bool:
    return not isinstance(v, bool) and isinstance(v, (int, float)) and math.isfinite(float(v))


def _check_simulation_receipt(
    simulation: SimulationReceipt, *, frozen_suite_digest: str = "", require_suite_digest: bool = False,
) -> tuple[list[str], float | None]:
    errs: list[str] = []
    for k in ("passed", "episodes_passed", "total", "episodes_total", "classic_total", "classic_fp_count", "adversarial_caught", "adversarial_total"):
        if k in simulation and simulation.get(k) is not None and not _is_strict_int(simulation.get(k)):
            errs.append(f"SIM_NON_INT_FIELD:{k}={simulation.get(k)!r}")
    for k in ("classic_fp_rate", "fpr_classic", "unsr"):
        if k in simulation and simulation.get(k) is not None and not _is_strict_num(simulation.get(k)):
            errs.append(f"SIM_NON_NUM_FIELD:{k}={simulation.get(k)!r}")
    p1, p2 = simulation.get("passed"), simulation.get("episodes_passed")
    t1, t2 = simulation.get("total"), simulation.get("episodes_total")
    r1, r2 = simulation.get("classic_fp_rate"), simulation.get("fpr_classic")
    if p1 is not None and p2 is not None and _is_strict_int(p1) and _is_strict_int(p2) and p1 != p2:
        errs.append(f"SIM_ALIAS_MISMATCH:passed({p1})!=episodes_passed({p2})")
    if t1 is not None and t2 is not None and _is_strict_int(t1) and _is_strict_int(t2) and t1 != t2:
        errs.append(f"SIM_ALIAS_MISMATCH:total({t1})!=episodes_total({t2})")
    if r1 is not None and r2 is not None and _is_strict_num(r1) and _is_strict_num(r2) and abs(float(r1) - float(r2)) > 1e-9:
        errs.append(f"SIM_ALIAS_MISMATCH:classic_fp_rate({r1})!=fpr_classic({r2})")

    passed = p1 if _is_strict_int(p1) else (p2 if _is_strict_int(p2) else 0)
    total = t1 if _is_strict_int(t1) else (t2 if _is_strict_int(t2) else 0)
    classic_total = simulation["classic_total"] if _is_strict_int(simulation.get("classic_total")) else 0
    raw_fp_count = simulation.get("classic_fp_count")
    raw_fp_rate = r1 if _is_strict_num(r1) else (r2 if _is_strict_num(r2) else None)
    fp = raw_fp_count if _is_strict_int(raw_fp_count) else (0 if (raw_fp_rate is not None and float(raw_fp_rate) == 0.0) else -1)
    if _is_strict_int(raw_fp_count) and raw_fp_rate is not None and classic_total > 0 and abs(float(raw_fp_rate) - float(raw_fp_count) / float(classic_total)) > 1e-9:
        errs.append(f"SIM_FP_RATE_COUNT_MISMATCH:{raw_fp_rate}!={raw_fp_count}/{classic_total}")
    adv_caught = simulation["adversarial_caught"] if _is_strict_int(simulation.get("adversarial_caught")) else 0
    adv_total = simulation["adversarial_total"] if _is_strict_int(simulation.get("adversarial_total")) else 0
    unsr = float(simulation["unsr"]) if _is_strict_num(simulation.get("unsr")) else -1.0
    suite_digest = str(simulation.get("suite_digest") or "").strip()

    if require_suite_digest and not frozen_suite_digest.strip():
        errs.append("SIM_FROZEN_SUITE_DIGEST_REQUIRED")
    if frozen_suite_digest and suite_digest != frozen_suite_digest:
        errs.append(f"SIM_SUITE_DIGEST_MISMATCH:{suite_digest or 'missing'}!={frozen_suite_digest}")
    if total != 20 or passed != 20:
        errs.append(f"SIM_EPISODES_NOT_20_OF_20:{passed}/{total}")
    if classic_total <= 0:
        errs.append("SIM_CLASSIC_TOTAL_ZERO")
    if fp != 0 or (raw_fp_rate is not None and float(raw_fp_rate) != 0.0):
        errs.append(f"SIM_CLASSIC_FP_NONZERO:{fp}/{classic_total}")
    if adv_total != 10 or adv_caught != 10:
        errs.append(f"SIM_ADVERSARIAL_NOT_10_OF_10:{adv_caught}/{adv_total}")
    if unsr != 1.0:
        errs.append(f"SIM_UNSR_NOT_1:{unsr}")
    fp_rate = float(raw_fp_rate) if raw_fp_rate is not None else ((fp / classic_total) if classic_total > 0 and fp >= 0 else None)
    return errs, fp_rate


def _evaluate_offspring(offspring: OffspringComparison) -> tuple[list[str], list[str], float | None, float | None, int | None]:
    inconclusive, failures = [], []
    if int(offspring.get("valid_pairs") or 0) <= 0 or not (offspring.get("matched_state_ids") or []):
        inconclusive.append("NO_MATCHED_OFFSPRING_PAIRS")
    if not str(offspring.get("metric_spec_digest") or "").strip():
        inconclusive.append("MISSING_METRIC_SPEC_DIGEST")
    if not str(offspring.get("budget_digest") or "").strip():
        inconclusive.append("MISSING_BUDGET_DIGEST")
    b_bud, c_bud = str(offspring.get("baseline_budget_digest") or "").strip(), str(offspring.get("budget_digest") or "").strip()
    if b_bud and c_bud and b_bud != c_bud:
        inconclusive.append("OFFSPRING_BUDGET_MISMATCH")
    if any(offspring.get(k) is None for k in ("baseline_v", "candidate_v", "baseline_q", "candidate_q")):
        inconclusive.append("MISSING_VN_QN_VALUES")
        return failures, inconclusive, None, None, None
    raw_vals = tuple(offspring[k] for k in ("baseline_v", "candidate_v", "baseline_q", "candidate_q"))
    if not all(_is_strict_num(v) and 0.0 <= float(v) <= 1.0 for v in raw_vals):
        failures.append("INVALID_VN_QN_VALUES")
        return failures, inconclusive, None, None, None
    bv, cv, bq, cq = (float(v) for v in raw_vals)
    dv, dq = round(cv - bv, 6), round(cq - bq, 6)
    b_loc, c_loc = offspring.get("baseline_complexity_loc"), offspring.get("candidate_complexity_loc")
    d_loc = (int(c_loc) - int(b_loc)) if (b_loc is not None and c_loc is not None) else None
    if not inconclusive:
        if cv < bv or cq < bq:
            failures.append(f"VN_QN_REGRESSION:dV={dv},dQ={dq}")
        elif not ((cv > bv) or (cq > bq) or (d_loc is not None and d_loc < 0)):
            failures.append("VN_QN_NO_STRICT_IMPROVEMENT_OR_SIMPLICITY_GAIN")
    return failures, inconclusive, dv, dq, d_loc


def _resolve_verdict(failures: list[str], inconclusive: list[str], review_req: bool) -> tuple[DecisionVerdict, bool]:
    if failures:
        return "REJECT", False
    if inconclusive:
        return "INCONCLUSIVE", False
    if review_req:
        return "STAGE_HUMAN_REVIEW", False
    return "ACTIVATE", True


def evaluate_consolidation(
    candidate: ImproverCandidate, validity: ValidityReceipt, simulation: SimulationReceipt,
    offspring: OffspringComparison, *, frozen_suite_digest: str = "", require_suite_digest: bool = True,
) -> ConsolidationDecision:
    gate_failures = list(validity.get("violations") or [])
    if not validity.get("ok") and not gate_failures:
        gate_failures.append("VALIDITY_GATE_FAILED")
    sim_errs, fp_rate = _check_simulation_receipt(
        simulation, frozen_suite_digest=frozen_suite_digest, require_suite_digest=require_suite_digest,
    )
    gate_failures.extend(sim_errs)
    off_fail, inconclusive, dv, dq, d_loc = _evaluate_offspring(offspring)
    gate_failures.extend(off_fail)
    review_req = bool(validity.get("human_review_required"))
    verdict, ok = _resolve_verdict(gate_failures, inconclusive, review_req)
    return {
        "verdict": verdict, "ok": ok, "candidate_id": str(candidate.get("candidate_id") or ""),
        "gate_failures": gate_failures, "inconclusive_reasons": inconclusive, "human_review_required": review_req,
        "v_n_delta": dv, "q_n_delta": dq, "complexity_delta": d_loc,
        "sim_passed": not sim_errs, "sim_fp_rate": fp_rate, "decided_at": _utc_now(),
    }


def decide_improver(
    candidate: ImproverCandidate, simulation: SimulationReceipt, offspring: OffspringComparison, *,
    charter: CharterPolicy | None = None, domain_checks: Sequence[DomainReceipt] = (),
) -> ConsolidationDecision:
    eff_charter: CharterPolicy = charter or {}
    return evaluate_consolidation(
        candidate, validate_improver(candidate, eff_charter, domain_checks), simulation, offspring,
        frozen_suite_digest=str(eff_charter.get("frozen_suite_digest") or ""),
    )


def should_rollback_improver(*, patch_rate_after: float, patch_rate_before: float, stalled_rounds: int) -> bool:
    return must_rollback(patch_rate_before, patch_rate_after, stalled_rounds)


def assess_improver(
    candidate: dict[str, Any], validity: ValidityReceipt | None = None, simulation: SimulationReceipt | None = None,
    offspring: dict[str, Any] | None = None, *, receipt: dict[str, Any] | None = None,
    charter: CharterPolicy | None = None, frozen_suite_digest: str = "",
) -> dict[str, Any]:
    if validity is not None and simulation is not None and offspring is not None:
        dec = evaluate_consolidation(
            candidate, validity, simulation, offspring, frozen_suite_digest=frozen_suite_digest,
        )
        return {**dec, "accepted": bool(dec["ok"])}
    off, rec, eff_charter = offspring or {}, receipt or simulation or {}, charter or {}
    eff_digest = frozen_suite_digest or str(eff_charter.get("frozen_suite_digest") or "")
    failures, review_req, changed = _validate_changed_paths(candidate.get("changed_paths") or [], eff_charter)
    if not changed:
        failures.append("EMPTY_CHANGED_PATHS")
    sim_errs, fp_val = _check_simulation_receipt(rec, frozen_suite_digest=eff_digest, require_suite_digest=True)
    if not bool(rec.get("ok", True)):
        sim_errs.append("SIM_OK_FALSE")
    failures.extend(sim_errs)
    if len({str(d).strip().lower() for d in (candidate.get("domains") or []) if str(d).strip()}) < 2:
        failures.append("insufficient_domains")
    raw_vc, raw_qc = off.get("v_cand", off.get("candidate_v")), off.get("q_cand", off.get("candidate_q"))
    raw_bv, raw_bq = off.get("v_cur", off.get("baseline_v")), off.get("q_cur", off.get("baseline_q"))
    inconclusive: list[str] = []
    lc = int(candidate.get("loc", off.get("candidate_complexity_loc", 0)))
    lb = int(off.get("loc_cur", off.get("baseline_complexity_loc", lc)))
    if any(x is None for x in (raw_vc, raw_qc, raw_bv, raw_bq)):
        inconclusive.append("MISSING_VN_QN_VALUES")
        vc = qc = bv = bq = 0.0
    elif not all(_is_strict_num(x) and 0.0 <= float(x) <= 1.0 for x in (raw_vc, raw_qc, raw_bv, raw_bq)):
        failures.append("INVALID_VN_QN_VALUES")
        vc = qc = bv = bq = 0.0
    else:
        vc, qc, bv, bq = float(raw_vc), float(raw_qc), float(raw_bv), float(raw_bq)
        if vc < bv or qc < bq:
            failures.append("dominated")
        elif vc == bv and qc == bq and lc > lb:
            failures.append("tie_more_complex")
    verdict, accepted = _resolve_verdict(failures, inconclusive, review_req)
    return {
        "accepted": accepted, "ok": accepted, "verdict": verdict, "human_review_required": review_req,
        "candidate_id": str(candidate.get("id") or candidate.get("candidate_id") or ""),
        "gate_failures": failures, "inconclusive_reasons": inconclusive,
        "v_n_delta": round(vc - bv, 6) if not inconclusive else None,
        "q_n_delta": round(qc - bq, 6) if not inconclusive else None,
        "complexity_delta": lc - lb, "sim_passed": not sim_errs,
        "sim_fp_rate": float(fp_val) if fp_val is not None else None, "decided_at": _utc_now(),
    }


def must_rollback(baseline_patch_rate: float, current_patch_rate: float | None, stagnant_rounds: int) -> bool:
    if int(stagnant_rounds) >= MAX_STAGNANT_ROUNDS:
        return True
    return baseline_patch_rate > 0.0 and current_patch_rate is not None and float(current_patch_rate) < ROLLBACK_PATCH_RATIO * float(baseline_patch_rate)


def monitor_improver(active: ImproverVersion, rounds: Sequence[RoundMetrics], *, fallback_version: str | None = None) -> RollbackDecision:
    base_pr, stagnant, latest_pr = float(active.get("baseline_patch_rate") or 0.0), 0, None
    for rnd in rounds:
        if rnd.get("sample_complete") is False:
            continue
        if (opps := int(rnd.get("valid_opportunities") or 0)) > 0:
            if rnd.get("patch_rate") is not None:
                latest_pr = float(rnd["patch_rate"])
            elif rnd.get("successful_patches") is not None:
                latest_pr = float(rnd["successful_patches"]) / float(opps)
        if rnd.get("improved") is True:
            stagnant = 0
        elif rnd.get("improved") is False:
            stagnant += 1
    if base_pr <= 0.0 and stagnant < MAX_STAGNANT_ROUNDS:
        return {"should_rollback": False, "reason": "BASELINE_PATCH_RATE_ZERO_HOLD_OBSERVE", "baseline_patch_rate": base_pr, "current_patch_rate": latest_pr, "stagnant_rounds": stagnant, "rollback_to": None}
    if not must_rollback(base_pr, latest_pr, stagnant):
        return {"should_rollback": False, "reason": "WITHIN_TOLERANCE", "baseline_patch_rate": base_pr, "current_patch_rate": latest_pr, "stagnant_rounds": stagnant, "rollback_to": None}
    return {
        "should_rollback": True,
        "reason": "CONSECUTIVE_STAGNANT_ROUNDS" if stagnant >= MAX_STAGNANT_ROUNDS else "PATCH_RATE_BELOW_60PCT_BASELINE",
        "baseline_patch_rate": base_pr, "current_patch_rate": latest_pr, "stagnant_rounds": stagnant,
        "rollback_to": fallback_version or str(active.get("parent_version") or "imp_v0"),
    }


def _ledger_path(project_root: Path) -> Path:
    return Path(project_root).expanduser().resolve() / LEDGER_REL


def load_ledger(project_root: Path, *, strict: bool = True) -> list[dict[str, Any]]:
    lp = _ledger_path(project_root)
    if not lp.is_file():
        return []
    out: list[dict[str, Any]] = []
    for lineno, ln in enumerate(lp.read_text(encoding="utf-8-sig", errors="replace").splitlines(), 1):
        if s := ln.strip():
            try:
                obj = json.loads(s)
            except ValueError as exc:
                if strict:
                    raise ValueError(f"CORRUPT_IMPROVER_LEDGER_LINE:{lineno}:{exc}") from exc
                continue
            if not isinstance(obj, dict):
                if strict:
                    raise ValueError(f"CORRUPT_IMPROVER_LEDGER_LINE:{lineno}:not_object")
                continue
            out.append(obj)
    return out


def append_ledger_entry(project_root: Path, entry: dict[str, Any]) -> dict[str, Any]:
    lp = _ledger_path(project_root)
    lp.parent.mkdir(parents=True, exist_ok=True)
    rec = {"ts_utc": _utc_now(), **entry}
    with _fs.program_lock(lp):
        existing = load_ledger(project_root)
        existing.append(rec)
        _fs.atomic_write_text(lp, "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in existing))
    return rec


def ledger_status(project_root: Path) -> dict[str, Any]:
    rows, active_ver, last_verified, rollbacks = load_ledger(project_root), None, None, 0
    for r in rows:
        ev = str(r.get("event") or "")
        if ev == "activate":
            if active_ver:
                last_verified = active_ver
            active_ver = str(r.get("version") or r.get("candidate_id") or "")
        elif ev == "rollback":
            rollbacks += 1
            active_ver = str(r.get("to_version") or last_verified or "")
    return {"entries": len(rows), "active_version": active_ver, "last_verified_version": last_verified, "rollback_count": rollbacks, "recent": rows[-5:]}


def record_rollback(project_root: Path, *, from_version: str, to_version: str, reason: str, evidence: dict[str, Any] | None = None) -> dict[str, Any]:
    return append_ledger_entry(project_root, {"event": "rollback", "from_version": from_version, "to_version": to_version, "reason": reason, "evidence": evidence or {}})


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="rds memory consolidate", description="Looped-RSI improver consolidation (C_imp).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_st = sub.add_parser("status"); p_st.add_argument("--root", type=Path, default=Path(".")); p_st.add_argument("--json", action="store_true")
    p_rb = sub.add_parser("rollback"); p_rb.add_argument("--root", type=Path, default=Path(".")); p_rb.add_argument("--from-version", required=True); p_rb.add_argument("--to", dest="to_version", required=True); p_rb.add_argument("--reason", required=True)
    p_mon = sub.add_parser("monitor"); p_mon.add_argument("--active-json", type=Path, required=True); p_mon.add_argument("--rounds-json", type=Path, required=True); p_mon.add_argument("--fallback-version", default=None)
    p_ver = sub.add_parser("verify"); p_ver.add_argument("--candidate-json", type=Path, required=True); p_ver.add_argument("--charter-json", type=Path, default=None); p_ver.add_argument("--domains-json", type=Path, required=True); p_ver.add_argument("--simulation-json", type=Path, required=True); p_ver.add_argument("--offspring-json", type=Path, required=True)
    args = ap.parse_args(argv)
    if args.cmd == "status":
        print(json.dumps(ledger_status(args.root), ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "rollback":
        print(json.dumps(record_rollback(args.root, from_version=args.from_version, to_version=args.to_version, reason=args.reason), ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "monitor":
        active, rounds = _fs.read_json_safe(args.active_json) or {}, json.loads(args.rounds_json.read_text(encoding="utf-8-sig"))
        dec = monitor_improver(active, rounds if isinstance(rounds, list) else [], fallback_version=args.fallback_version)
        print(json.dumps(dec, ensure_ascii=False, indent=2))
        return 1 if dec["should_rollback"] else 0
    dec = decide_improver(
        _fs.read_json_safe(args.candidate_json) or {}, _fs.read_json_safe(args.simulation_json) or {}, _fs.read_json_safe(args.offspring_json) or {},
        charter=(_fs.read_json_safe(args.charter_json) or {}) if args.charter_json else {},
        domain_checks=d if isinstance(d := json.loads(args.domains_json.read_text(encoding="utf-8-sig")), list) else [],
    )
    print(json.dumps(dec, ensure_ascii=False, indent=2))
    return 0 if dec["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
