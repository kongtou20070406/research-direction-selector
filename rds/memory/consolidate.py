"""Looped-RSI Improver Consolidation (`C_imp`, Invariant I6).

Decouples improver updates from single-task reward:
- Gate 1: static schema/Charter validity, protected evaluator/authority boundaries, >=2 distinct verified domains.
- Gate 2: fixed-baseline `SimulationReceipt` (20/20, 0.0% classic FP, 10/10 adversarial, unsr==1.0)
          plus exact Looped-RSI App C.5 `(V_n, Q_n)` dominance with simplicity tie rule:
          `V_cand >= V_cur and Q_cand >= Q_cur` AND (strict improvement OR strictly lower complexity/LOC).
- Gate 3: delayed degradation monitor (`current_patch_rate < 0.60 * baseline_patch_rate` or `stagnant_rounds >= 2`)
          triggering reversible auto-rollback in `.rds/improver_ledger.jsonl`.

Acyclic DAG: NEVER imports `rds.solve.sim`; consumes a `SimulationReceipt` passed by the caller.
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
    "CHARTER.md",
    "GOAL.md",
    "AGENTS.md",
    "rds/kernel/state.py",
    "rds/solve/sim.py",
    "rds/solve/audit.py",
    "rds/solve/formal.py",
    "rds/memory/consolidate.py",
})
HUMAN_REVIEW_REQUIRED_FILES: frozenset[str] = frozenset({"AGENTS.md", "SKILL.md"})

DecisionVerdict = Literal["ACTIVATE", "STAGE_HUMAN_REVIEW", "REJECT", "INCONCLUSIVE", "ROLLBACK"]


class ImproverCandidate(TypedDict, total=False):
    candidate_id: str
    parent_version: str
    policy_digest: str
    allowed_changes: list[str]
    changed_paths: list[str]
    source_rounds: list[str]
    domains: list[str]
    baseline_version: str
    complexity_loc: int
    valid_schema: bool
    respects_charter: bool
    changes_evaluator: bool
    changes_authority_policy: bool
    changes_acceptance_thresholds: bool
    summary: str
    created_at: str


class CreditedOutcome(TypedDict, total=False):
    round_id: str
    domain: str
    improver_version: str
    task_score: float
    valid_probe: bool
    patch_attempted: bool
    patch_succeeded: bool
    complexity_loc: int
    changed_paths: list[str]


class ImproverVersion(TypedDict, total=False):
    version: str
    policy_digest: str
    complexity_loc: int
    baseline_patch_rate: float
    baseline_v: float
    baseline_q: float
    activated_at: str
    status: str


class CharterPolicy(TypedDict, total=False):
    protected_paths: list[str]
    human_review_paths: list[str]
    min_distinct_domains: int
    frozen_suite_digest: str


class DomainReceipt(TypedDict, total=False):
    domain_id: str
    source_lineage: str
    passed: bool
    evidence_ref: str


class ValidityReceipt(TypedDict):
    ok: bool
    distinct_verified_domains: list[str]
    human_review_required: bool
    violations: list[str]


class SimulationReceipt(TypedDict, total=False):
    suite_digest: str
    passed: int
    total: int
    classic_fp_count: int
    classic_total: int
    adversarial_caught: int
    adversarial_total: int
    unsr: float


class OffspringComparison(TypedDict, total=False):
    matched_state_ids: list[str]
    baseline_version: str
    candidate_version: str
    domain_ids: list[str]
    metric_spec_digest: str
    baseline_v: float
    candidate_v: float
    baseline_q: float
    candidate_q: float
    baseline_complexity_loc: int
    candidate_complexity_loc: int
    budget_digest: str
    baseline_budget_digest: str
    valid_pairs: int
    probe_n: int


class RoundMetrics(TypedDict, total=False):
    round_id: str
    valid_opportunities: int
    successful_patches: int
    patch_rate: float | None
    improved: bool | None
    sample_complete: bool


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


def compute_vn_qn(
    probe_results: Sequence[dict[str, Any]],
    *,
    expected_n: int = DEFAULT_PROBE_N,
) -> dict[str, float | int]:
    """Compute exact Looped-RSI App C.5 `(V_n, Q_n)` metrics from matched probe children.

    - `V_n(mu) = (1/n) * sum(1[v_i is valid])` (non-empty diff + compiles/static checks pass).
    - `Q_n(mu) = (1/n) * sum(J_hat(v_i))` (mean staged score across n probes; invalid probes score 0.0).
    """
    if expected_n <= 0:
        raise ValueError("expected_n must be positive")
    items = list(probe_results)[:expected_n]
    n = len(items)
    if n == 0:
        return {"n": 0, "expected_n": expected_n, "v_n": 0.0, "q_n": 0.0, "valid_count": 0}
    valid_count = 0
    score_sum = 0.0
    for row in items:
        is_valid = bool(row.get("valid")) and bool(row.get("non_empty_diff", True)) and bool(row.get("static_ok", True))
        if is_valid:
            valid_count += 1
            raw_score = row.get("score")
            if isinstance(raw_score, (int, float)) and not isinstance(raw_score, bool):
                score_sum += float(raw_score)
    denom = float(expected_n)
    return {
        "n": n,
        "expected_n": expected_n,
        "valid_count": valid_count,
        "v_n": round(valid_count / denom, 6),
        "q_n": round(score_sum / denom, 6),
    }


def _digest_policy(parts: Any) -> str:
    raw = json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def _norm_rel_safe(p: str) -> tuple[str, str]:
    """Canonicalize relative path, flagging drive/absolute/traversal escapes."""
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
        low = norm.lower()
        if low in review_names or Path(norm).name.lower() in review_names:
            return True
    return False


def propose_improver(
    history: Sequence[CreditedOutcome],
    baseline: ImproverVersion,
    *,
    allowed_changes: Sequence[str] = (),
    changed_paths: Sequence[str] = (),
    summary: str = "",
    complexity_loc: int | None = None,
) -> ImproverCandidate:
    """Draft an `ImproverCandidate` solely from credited descendant outcomes across rounds/domains."""
    base_ver = str(baseline.get("version") or "imp_v0")
    rounds = sorted({str(h.get("round_id") or "") for h in history if h.get("round_id")})
    domains = sorted({str(h.get("domain") or "").strip().lower() for h in history if str(h.get("domain") or "").strip()})
    eff_paths = sorted({_norm_rel(p) for p in (changed_paths or [p for h in history for p in (h.get("changed_paths") or [])]) if _norm_rel(p)})
    eff_allowed = sorted({_norm_rel(p) for p in allowed_changes if _norm_rel(p)}) or eff_paths
    eff_loc = int(complexity_loc if complexity_loc is not None else baseline.get("complexity_loc") or 0)
    digest = _digest_policy({"parent": base_ver, "rounds": rounds, "domains": domains, "paths": eff_paths, "summary": summary})
    return {
        "candidate_id": f"cand_{digest[:10]}",
        "parent_version": base_ver,
        "policy_digest": digest,
        "allowed_changes": eff_allowed,
        "changed_paths": eff_paths,
        "source_rounds": rounds,
        "domains": domains,
        "baseline_version": base_ver,
        "complexity_loc": eff_loc,
        "valid_schema": bool(base_ver and digest),
        "respects_charter": True,
        "changes_evaluator": False,
        "changes_authority_policy": False,
        "changes_acceptance_thresholds": False,
        "summary": summary.strip(),
        "created_at": _utc_now(),
    }


def _distinct_verified_domains(domain_checks: Sequence[DomainReceipt]) -> tuple[list[str], list[str]]:
    """Return `(verified_unique_domains, failures)` preventing same-lineage renaming from counting twice."""
    seen_domains: set[str] = set()
    seen_lineages: set[str] = set()
    failures: list[str] = []
    for chk in domain_checks:
        dom = str(chk.get("domain_id") or "").strip().lower()
        lineage = str(chk.get("source_lineage") or dom).strip().lower()
        if not dom:
            failures.append("DOMAIN_ID_EMPTY")
            continue
        if not bool(chk.get("passed")):
            failures.append(f"DOMAIN_CHECK_FAILED:{dom}")
            continue
        if not str(chk.get("evidence_ref") or "").strip():
            failures.append(f"DOMAIN_EVIDENCE_MISSING:{dom}")
            continue
        if lineage in seen_lineages and dom not in seen_domains:
            failures.append(f"DUPLICATE_DOMAIN_LINEAGE:{dom}={lineage}")
            continue
        seen_domains.add(dom)
        seen_lineages.add(lineage)
    return sorted(seen_domains), failures


def validate_improver(
    candidate: ImproverCandidate,
    charter: CharterPolicy,
    domain_checks: Sequence[DomainReceipt],
) -> ValidityReceipt:
    """Gate 1: Enforce schema, Charter/protected-path immutability, and >=2 distinct verified domains."""
    violations: list[str] = []
    if not candidate.get("candidate_id") or not candidate.get("parent_version") or not candidate.get("policy_digest"):
        violations.append("SCHEMA_MISSING_IDENTITY")
    if candidate.get("valid_schema") is False:
        violations.append("SCHEMA_INVALID")
    if candidate.get("respects_charter") is False:
        violations.append("CHARTER_VIOLATION")
    if candidate.get("changes_evaluator"):
        violations.append("EVALUATOR_MODIFICATION_FORBIDDEN")
    if candidate.get("changes_authority_policy"):
        violations.append("AUTHORITY_POLICY_MODIFICATION_FORBIDDEN")
    if candidate.get("changes_acceptance_thresholds"):
        violations.append("ACCEPTANCE_THRESHOLD_MODIFICATION_FORBIDDEN")

    protected_low = {p.lower() for p in PROTECTED_CHARTER_PATHS}
    protected_low.update(_norm_rel(p).lower() for p in (charter.get("protected_paths") or []))
    human_low = {n.lower() for n in HUMAN_REVIEW_REQUIRED_FILES}
    allowed_low = {_norm_rel(p).lower() for p in (candidate.get("allowed_changes") or []) if _norm_rel(p)}
    raw_changed = [str(p) for p in (candidate.get("changed_paths") or []) if str(p or "").strip()]
    changed: list[str] = []
    for raw_p in raw_changed:
        norm, perr = _norm_rel_safe(raw_p)
        if perr:
            violations.append(perr)
        changed.append(norm)
    review_req = _requires_human_review(changed, charter)

    for rel in changed:
        low = rel.lower()
        if low in protected_low and not (low in human_low or Path(rel).name.lower() in human_low):
            violations.append(f"PROTECTED_PATH_TOUCHED:{rel}")
        if allowed_low and not any(low == a or low.startswith(a.rstrip("/") + "/") for a in allowed_low):
            violations.append(f"OUT_OF_ALLOWED_SCOPE:{rel}")

    verified_domains, dom_failures = _distinct_verified_domains(domain_checks)
    violations.extend(dom_failures)
    min_domains = max(2, int(charter.get("min_distinct_domains") or 2))
    if len(verified_domains) < min_domains:
        violations.append(f"INSUFFICIENT_DISTINCT_DOMAINS:{len(verified_domains)}<{min_domains}")

    return {
        "ok": len(violations) == 0,
        "distinct_verified_domains": verified_domains,
        "human_review_required": review_req,
        "violations": violations,
    }


def _is_strict_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _is_strict_num(v: Any) -> bool:
    return not isinstance(v, bool) and isinstance(v, (int, float)) and math.isfinite(float(v))


def _check_simulation_receipt(
    simulation: SimulationReceipt,
    *,
    frozen_suite_digest: str = "",
) -> tuple[list[str], float | None]:
    errs: list[str] = []
    int_keys = (
        "passed", "episodes_passed", "total", "episodes_total",
        "classic_total", "classic_fp_count", "adversarial_caught", "adversarial_total",
    )
    for k in int_keys:
        if k in simulation and simulation.get(k) is not None and not _is_strict_int(simulation.get(k)):
            errs.append(f"SIM_NON_INT_FIELD:{k}={simulation.get(k)!r}")
    for k in ("classic_fp_rate", "fpr_classic", "unsr"):
        if k in simulation and simulation.get(k) is not None and not _is_strict_num(simulation.get(k)):
            errs.append(f"SIM_NON_NUM_FIELD:{k}={simulation.get(k)!r}")

    p1, p2 = simulation.get("passed"), simulation.get("episodes_passed")
    if p1 is not None and p2 is not None and _is_strict_int(p1) and _is_strict_int(p2) and p1 != p2:
        errs.append(f"SIM_ALIAS_MISMATCH:passed({p1})!=episodes_passed({p2})")
    t1, t2 = simulation.get("total"), simulation.get("episodes_total")
    if t1 is not None and t2 is not None and _is_strict_int(t1) and _is_strict_int(t2) and t1 != t2:
        errs.append(f"SIM_ALIAS_MISMATCH:total({t1})!=episodes_total({t2})")
    r1, r2 = simulation.get("classic_fp_rate"), simulation.get("fpr_classic")
    if r1 is not None and r2 is not None and _is_strict_num(r1) and _is_strict_num(r2) and abs(float(r1) - float(r2)) > 1e-9:
        errs.append(f"SIM_ALIAS_MISMATCH:classic_fp_rate({r1})!=fpr_classic({r2})")

    passed = p1 if _is_strict_int(p1) else (p2 if _is_strict_int(p2) else 0)
    total = t1 if _is_strict_int(t1) else (t2 if _is_strict_int(t2) else 0)
    raw_ct = simulation.get("classic_total")
    classic_total = raw_ct if _is_strict_int(raw_ct) else 0
    raw_fp_count = simulation.get("classic_fp_count")
    raw_fp_rate = r1 if _is_strict_num(r1) else (r2 if _is_strict_num(r2) else None)
    fp = raw_fp_count if _is_strict_int(raw_fp_count) else (0 if (raw_fp_rate is not None and float(raw_fp_rate) == 0.0) else -1)
    if _is_strict_int(raw_fp_count) and raw_fp_rate is not None and classic_total > 0:
        if abs(float(raw_fp_rate) - (float(raw_fp_count) / float(classic_total))) > 1e-9:
            errs.append(f"SIM_FP_RATE_COUNT_MISMATCH:{raw_fp_rate}!={raw_fp_count}/{classic_total}")
    raw_ac, raw_at = simulation.get("adversarial_caught"), simulation.get("adversarial_total")
    adv_caught = raw_ac if _is_strict_int(raw_ac) else 0
    adv_total = raw_at if _is_strict_int(raw_at) else 0
    raw_unsr = simulation.get("unsr")
    unsr = float(raw_unsr) if _is_strict_num(raw_unsr) else -1.0
    suite_digest = str(simulation.get("suite_digest") or "").strip()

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

    fp_rate = (float(raw_fp_rate) if raw_fp_rate is not None else ((fp / classic_total) if classic_total > 0 and fp >= 0 else None))
    return errs, fp_rate


def _evaluate_offspring(offspring: OffspringComparison) -> tuple[list[str], list[str], float | None, float | None, int | None]:
    """Check matched-state `(V_n, Q_n)` dominance with simplicity tie rule."""
    inconclusive: list[str] = []
    failures: list[str] = []
    valid_pairs = int(offspring.get("valid_pairs") or 0)
    if valid_pairs <= 0 or not (offspring.get("matched_state_ids") or []):
        inconclusive.append("NO_MATCHED_OFFSPRING_PAIRS")
    if not str(offspring.get("metric_spec_digest") or "").strip():
        inconclusive.append("MISSING_METRIC_SPEC_DIGEST")
    if not str(offspring.get("budget_digest") or "").strip():
        inconclusive.append("MISSING_BUDGET_DIGEST")
    b_bud = str(offspring.get("baseline_budget_digest") or "").strip()
    c_bud = str(offspring.get("budget_digest") or "").strip()
    if b_bud and c_bud and b_bud != c_bud:
        inconclusive.append("OFFSPRING_BUDGET_MISMATCH")

    req_keys = ("baseline_v", "candidate_v", "baseline_q", "candidate_q")
    if any(offspring.get(k) is None for k in req_keys):
        inconclusive.append("MISSING_VN_QN_VALUES")
        return failures, inconclusive, None, None, None

    bv, cv = float(offspring["baseline_v"]), float(offspring["candidate_v"])
    bq, cq = float(offspring["baseline_q"]), float(offspring["candidate_q"])
    dv = round(cv - bv, 6)
    dq = round(cq - bq, 6)
    b_loc = offspring.get("baseline_complexity_loc")
    c_loc = offspring.get("candidate_complexity_loc")
    d_loc = (int(c_loc) - int(b_loc)) if (b_loc is not None and c_loc is not None) else None

    if inconclusive:
        return failures, inconclusive, dv, dq, d_loc

    if cv < bv or cq < bq:
        failures.append(f"VN_QN_REGRESSION:dV={dv},dQ={dq}")
        return failures, inconclusive, dv, dq, d_loc

    strictly_better = (cv > bv) or (cq > bq)
    simplicity_win = (d_loc is not None and d_loc < 0)
    if not (strictly_better or simplicity_win):
        failures.append("VN_QN_NO_STRICT_IMPROVEMENT_OR_SIMPLICITY_GAIN")
    return failures, inconclusive, dv, dq, d_loc


def evaluate_consolidation(
    candidate: ImproverCandidate,
    validity: ValidityReceipt,
    simulation: SimulationReceipt,
    offspring: OffspringComparison,
    *,
    frozen_suite_digest: str = "",
) -> ConsolidationDecision:
    """Gate 1+2 combined consolidation decision returning a structured receipt without mutating state."""
    gate_failures: list[str] = list(validity.get("violations") or [])
    if not validity.get("ok") and not gate_failures:
        gate_failures.append("VALIDITY_GATE_FAILED")
    sim_errs, fp_rate = _check_simulation_receipt(simulation, frozen_suite_digest=frozen_suite_digest)
    gate_failures.extend(sim_errs)
    off_fail, inconclusive, dv, dq, d_loc = _evaluate_offspring(offspring)
    gate_failures.extend(off_fail)

    review_req = bool(validity.get("human_review_required"))
    if gate_failures:
        verdict: DecisionVerdict = "REJECT"
        ok = False
    elif inconclusive:
        verdict = "INCONCLUSIVE"
        ok = False
    elif review_req:
        verdict = "STAGE_HUMAN_REVIEW"
        ok = False
    else:
        verdict = "ACTIVATE"
        ok = True

    return {
        "verdict": verdict,
        "ok": ok,
        "candidate_id": str(candidate.get("candidate_id") or ""),
        "gate_failures": gate_failures,
        "inconclusive_reasons": inconclusive,
        "human_review_required": review_req,
        "v_n_delta": dv,
        "q_n_delta": dq,
        "complexity_delta": d_loc,
        "sim_passed": len(sim_errs) == 0,
        "sim_fp_rate": fp_rate,
        "decided_at": _utc_now(),
    }


def decide_improver(
    candidate: ImproverCandidate,
    simulation: SimulationReceipt,
    offspring: OffspringComparison,
    *,
    charter: CharterPolicy | None = None,
    domain_checks: Sequence[DomainReceipt] = (),
) -> ConsolidationDecision:
    """Convenience wrapper running Gate 1 (`validate_improver`) then Gate 2 (`evaluate_consolidation`)."""
    eff_charter: CharterPolicy = charter or {}
    validity = validate_improver(candidate, eff_charter, domain_checks)
    return evaluate_consolidation(
        candidate,
        validity,
        simulation,
        offspring,
        frozen_suite_digest=str(eff_charter.get("frozen_suite_digest") or ""),
    )


def should_rollback_improver(
    *,
    patch_rate_after: float,
    patch_rate_before: float,
    stalled_rounds: int,
) -> bool:
    """Contract wrapper for delayed regression rollback (`<60%` patch rate or `>=2` stalled rounds)."""
    return must_rollback(patch_rate_before, patch_rate_after, stalled_rounds)


def assess_improver(
    candidate: dict[str, Any],
    validity: ValidityReceipt | None = None,
    simulation: SimulationReceipt | None = None,
    offspring: dict[str, Any] | None = None,
    *,
    receipt: dict[str, Any] | None = None,
    charter: CharterPolicy | None = None,
    frozen_suite_digest: str = "",
) -> dict[str, Any]:
    """Evaluate improver consolidation enforcing Charter paths, suite digest, and App C.5 `(V_n, Q_n)`."""
    if validity is not None and simulation is not None and offspring is not None:
        dec = evaluate_consolidation(candidate, validity, simulation, offspring, frozen_suite_digest=frozen_suite_digest)
        return {**dec, "accepted": bool(dec["ok"])}
    off = offspring or {}
    rec = receipt or simulation or {}
    eff_charter: CharterPolicy = charter or {}
    eff_digest = frozen_suite_digest or str(eff_charter.get("frozen_suite_digest") or "")

    # Charter & protected/human-review path validation (normalized, case-insensitive)
    failures: list[str] = []
    raw_paths = [str(p) for p in (candidate.get("changed_paths") or []) if str(p or "").strip()]
    protected_low = {p.lower() for p in PROTECTED_CHARTER_PATHS}
    protected_low.update(_norm_rel(p).lower() for p in (eff_charter.get("protected_paths") or []))
    human_low = {n.lower() for n in HUMAN_REVIEW_REQUIRED_FILES}
    norm_paths: list[str] = []
    for rp in raw_paths:
        norm, perr = _norm_rel_safe(rp)
        if perr:
            failures.append(perr)
        norm_paths.append(norm)
        low = norm.lower()
        if low in protected_low and not (low in human_low or Path(norm).name.lower() in human_low):
            failures.append(f"PROTECTED_PATH_TOUCHED:{norm}")
    review_req = _requires_human_review(norm_paths, eff_charter)

    # Simulation receipt verification delegated strictly to _check_simulation_receipt
    sim_errs, fp_val = _check_simulation_receipt(rec, frozen_suite_digest=eff_digest)
    if not bool(rec.get("ok", True)):
        sim_errs.append("SIM_OK_FALSE")
    sim_ok = not sim_errs
    failures.extend(sim_errs)

    raw_doms = candidate.get("domains") or []
    uniq_doms = sorted({str(d).strip().lower() for d in raw_doms if str(d).strip()})
    if len(uniq_doms) < 2:
        failures.append("insufficient_domains")

    raw_vc = off.get("v_cand", off.get("candidate_v"))
    raw_qc = off.get("q_cand", off.get("candidate_q"))
    raw_bv = off.get("v_cur", off.get("baseline_v"))
    raw_bq = off.get("q_cur", off.get("baseline_q"))
    inconclusive: list[str] = []
    if any(x is None for x in (raw_vc, raw_qc, raw_bv, raw_bq)):
        inconclusive.append("MISSING_VN_QN_VALUES")
        vc = qc = bv = bq = 0.0
    else:
        vc, qc, bv, bq = float(raw_vc), float(raw_qc), float(raw_bv), float(raw_bq)
        lc = int(candidate.get("loc", off.get("candidate_complexity_loc", 0)))
        lb = int(off.get("loc_cur", off.get("baseline_complexity_loc", lc)))
        if vc < bv or qc < bq:
            failures.append("dominated")
        elif vc == bv and qc == bq and lc > lb:
            failures.append("tie_more_complex")
    lc_out = int(candidate.get("loc", off.get("candidate_complexity_loc", 0)))
    lb_out = int(off.get("loc_cur", off.get("baseline_complexity_loc", lc_out)))
    if failures:
        verdict: DecisionVerdict = "REJECT"
        accepted = False
    elif inconclusive:
        verdict = "INCONCLUSIVE"
        accepted = False
    elif review_req:
        verdict = "STAGE_HUMAN_REVIEW"
        accepted = False
    else:
        verdict = "ACTIVATE"
        accepted = True
    return {
        "accepted": accepted,
        "ok": accepted,
        "verdict": verdict,
        "human_review_required": review_req,
        "candidate_id": str(candidate.get("id") or candidate.get("candidate_id") or ""),
        "gate_failures": failures,
        "inconclusive_reasons": inconclusive,
        "v_n_delta": round(vc - bv, 6) if not inconclusive else None,
        "q_n_delta": round(qc - bq, 6) if not inconclusive else None,
        "complexity_delta": lc_out - lb_out,
        "sim_passed": sim_ok,
        "sim_fp_rate": float(fp_val) if fp_val is not None else None,
        "decided_at": _utc_now(),
    }


def must_rollback(
    baseline_patch_rate: float,
    current_patch_rate: float | None,
    stagnant_rounds: int,
) -> bool:
    """Return True if patch rate drops strictly below 60% of baseline or stagnant_rounds >= 2."""
    if int(stagnant_rounds) >= MAX_STAGNANT_ROUNDS:
        return True
    if baseline_patch_rate > 0.0 and current_patch_rate is not None:
        return float(current_patch_rate) < ROLLBACK_PATCH_RATIO * float(baseline_patch_rate)
    return False


def monitor_improver(
    active: ImproverVersion,
    rounds: Sequence[RoundMetrics],
    *,
    fallback_version: str | None = None,
) -> RollbackDecision:
    """Gate 3: Detect delayed regression (`<60%` patch rate or 2 consecutive stagnant valid rounds)."""
    base_pr = float(active.get("baseline_patch_rate") or 0.0)
    stagnant = 0
    latest_pr: float | None = None
    for rnd in rounds:
        if rnd.get("sample_complete") is False:
            continue
        opps = int(rnd.get("valid_opportunities") or 0)
        if opps > 0:
            raw_pr = rnd.get("patch_rate")
            if raw_pr is not None:
                latest_pr = float(raw_pr)
            elif rnd.get("successful_patches") is not None:
                latest_pr = float(rnd["successful_patches"]) / float(opps)
        imp = rnd.get("improved")
        if imp is True:
            stagnant = 0
        elif imp is False:
            stagnant += 1

    if base_pr <= 0.0 and stagnant < MAX_STAGNANT_ROUNDS:
        return {
            "should_rollback": False,
            "reason": "BASELINE_PATCH_RATE_ZERO_HOLD_OBSERVE",
            "baseline_patch_rate": base_pr,
            "current_patch_rate": latest_pr,
            "stagnant_rounds": stagnant,
            "rollback_to": None,
        }
    hit = must_rollback(base_pr, latest_pr, stagnant)
    if not hit:
        return {
            "should_rollback": False,
            "reason": "WITHIN_TOLERANCE",
            "baseline_patch_rate": base_pr,
            "current_patch_rate": latest_pr,
            "stagnant_rounds": stagnant,
            "rollback_to": None,
        }
    reason = "CONSECUTIVE_STAGNANT_ROUNDS" if stagnant >= MAX_STAGNANT_ROUNDS else "PATCH_RATE_BELOW_60PCT_BASELINE"
    return {
        "should_rollback": True,
        "reason": reason,
        "baseline_patch_rate": base_pr,
        "current_patch_rate": latest_pr,
        "stagnant_rounds": stagnant,
        "rollback_to": fallback_version or str(active.get("parent_version") or "imp_v0"),
    }


def _ledger_path(project_root: Path) -> Path:
    return Path(project_root).expanduser().resolve() / LEDGER_REL


def load_ledger(project_root: Path) -> list[dict[str, Any]]:
    lp = _ledger_path(project_root)
    if not lp.is_file():
        return []
    out: list[dict[str, Any]] = []
    for ln in lp.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        s = ln.strip()
        if not s:
            continue
        try:
            obj = json.loads(s)
        except ValueError:
            continue
        if isinstance(obj, dict):
            out.append(obj)
    return out


def append_ledger_entry(project_root: Path, entry: dict[str, Any]) -> dict[str, Any]:
    """Append an immutable consolidation/activation/rollback event under exclusive lock."""
    lp = _ledger_path(project_root)
    lp.parent.mkdir(parents=True, exist_ok=True)
    rec = {"ts_utc": _utc_now(), **entry}
    with _fs.program_lock(lp):
        existing = load_ledger(project_root)
        existing.append(rec)
        payload = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in existing)
        _fs.atomic_write_text(lp, payload)
    return rec


def ledger_status(project_root: Path) -> dict[str, Any]:
    """Summarize active improver pointer, last verified version, and rollback history."""
    rows = load_ledger(project_root)
    active_ver: str | None = None
    last_verified: str | None = None
    rollbacks = 0
    for r in rows:
        ev = str(r.get("event") or "")
        if ev == "activate":
            last_verified = active_ver or last_verified
            active_ver = str(r.get("version") or r.get("candidate_id") or "")
        elif ev == "rollback":
            rollbacks += 1
            active_ver = str(r.get("to_version") or last_verified or "")
    return {
        "entries": len(rows),
        "active_version": active_ver,
        "last_verified_version": last_verified,
        "rollback_count": rollbacks,
        "recent": rows[-5:],
    }


def record_rollback(
    project_root: Path,
    *,
    from_version: str,
    to_version: str,
    reason: str,
    evidence: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Record a reversible rollback keeping the failed version and evidence intact."""
    return append_ledger_entry(
        project_root,
        {
            "event": "rollback",
            "from_version": from_version,
            "to_version": to_version,
            "reason": reason,
            "evidence": evidence or {},
        },
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="rds memory consolidate", description="Looped-RSI improver consolidation (C_imp).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_st = sub.add_parser("status", help="Show improver ledger status.")
    p_st.add_argument("--root", type=Path, default=Path("."))
    p_st.add_argument("--json", action="store_true")

    p_rb = sub.add_parser("rollback", help="Record rollback to a verified improver version.")
    p_rb.add_argument("--root", type=Path, default=Path("."))
    p_rb.add_argument("--from-version", required=True)
    p_rb.add_argument("--to", dest="to_version", required=True)
    p_rb.add_argument("--reason", required=True)

    p_mon = sub.add_parser("monitor", help="Evaluate delayed regression/rollback decision from JSON inputs.")
    p_mon.add_argument("--active-json", type=Path, required=True)
    p_mon.add_argument("--rounds-json", type=Path, required=True)
    p_mon.add_argument("--fallback-version", default=None)

    p_ver = sub.add_parser("verify", help="Evaluate candidate, validity, simulation, and offspring JSON receipts.")
    p_ver.add_argument("--candidate-json", type=Path, required=True)
    p_ver.add_argument("--charter-json", type=Path, default=None)
    p_ver.add_argument("--domains-json", type=Path, required=True)
    p_ver.add_argument("--simulation-json", type=Path, required=True)
    p_ver.add_argument("--offspring-json", type=Path, required=True)

    args = ap.parse_args(argv)
    if args.cmd == "status":
        st = ledger_status(args.root)
        print(json.dumps(st, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "rollback":
        rec = record_rollback(args.root, from_version=args.from_version, to_version=args.to_version, reason=args.reason)
        print(json.dumps(rec, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "monitor":
        active = _fs.read_json_safe(args.active_json) or {}
        rounds = json.loads(args.rounds_json.read_text(encoding="utf-8-sig"))
        dec = monitor_improver(active, rounds if isinstance(rounds, list) else [], fallback_version=args.fallback_version)
        print(json.dumps(dec, ensure_ascii=False, indent=2))
        return 1 if dec["should_rollback"] else 0
    cand = _fs.read_json_safe(args.candidate_json) or {}
    charter = (_fs.read_json_safe(args.charter_json) or {}) if args.charter_json else {}
    domains = json.loads(args.domains_json.read_text(encoding="utf-8-sig"))
    sim = _fs.read_json_safe(args.simulation_json) or {}
    off = _fs.read_json_safe(args.offspring_json) or {}
    dec = decide_improver(cand, sim, off, charter=charter, domain_checks=domains if isinstance(domains, list) else [])
    print(json.dumps(dec, ensure_ascii=False, indent=2))
    return 0 if dec["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
