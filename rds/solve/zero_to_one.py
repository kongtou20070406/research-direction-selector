"""Zero-to-One Structural Lift + Looped-RSI Task Consolidation (`C_task`, Invariant I6).

Preserves all 7 Kill Switches, 7 Structural Lifts, thin-spec Comparator audit (delegating Lean comment
stripping to `rds.solve.symbolic`), and adds deterministic `C_task`:
1. `harvest_population`: collects all-branch `E_r` including zero-reward and failed/timed-out nodes.
2. `synthesize_candidate`: invokes optional proposer port (never self-evaluates).
3. `replay_behavior`: enforces >=10 unique probes, 0 LLM calls, matched inputs, repeatability, 0 regressions.
4. `decide_task_candidate`: Gate 1 (scope/protected-improver immutability) + Gate 2 (replay) + Gate 3 (`s_cand >= s_cur`).
5. `commit_task_decision`: appends `belief.py` edge with full `consolidation_lineage`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import math
import posixpath
import re
import sys
from pathlib import Path
from typing import Any, Callable, Sequence, TypedDict

sys.dont_write_bytecode = True

from rds.kernel import fs as _fs  # noqa: E402
from rds.solve import belief as _belief  # noqa: E402
from rds.solve import symbolic as _sym  # noqa: E402

EPISTEMIC_BOUNDARY = (
    "[UNVERIFIED TRACE METHODOLOGY — REUSE KILL-SWITCHES & STRUCTURAL LIFTS ONLY; "
    "NEVER CITE UNREVIEWED EXTERNAL TRACE CLAIMS AS PROVED THEOREMS]"
)
MIN_REPLAY_PROBES = 10
_SPEC_FILE_RE = re.compile(r"(?:^|/)(?:specs?/|challenges?/|(?:spec|challenge)(?:[_-][^/]+)?\.lean$)", re.I)
_LEAN_ESCAPE_RE = re.compile(r"\b(?:sorry|sorryAx|admit|axiom|unsafe|opaque|partial|native_decide)\b|@\[[^\]]*\b(?:implemented_by|extern)\b")

KILL_SWITCHES: tuple[dict[str, str], ...] = (
    {"id": "PREFLIGHT_SUFFICIENCY", "title": "Pre-Flight Sufficiency Gate", "trigger": "Before proving a hard lemma or building a heavy module.", "check": "Assume the sub-lemma holds in strongest form first; verify domain, positivity, quantifiers, and composition close the main target."},
    {"id": "OVER_PROVING_EXTREMIZER_KILL", "title": "Over-Proving & Known-Extremizer Kill", "trigger": "When an estimate passes suspiciously easily.", "check": "Plug in worst known extremizers or degenerate boundary states; locate missing scale/alignment cost."},
    {"id": "ADVERSARIAL_CHEATER_REDTEAM", "title": "Adversarial Cheater Red-Teaming", "trigger": "When designing a loss, verifier, or invariant.", "check": "Construct a cheating strategy satisfying the proxy without solving the task; fix the mechanism."},
    {"id": "ANTI_TAUTOLOGY_PARAMETER_DAG", "title": "Anti-Tautology & Acyclic Parameter Order Lock", "trigger": "When reformulating objectives or bootstrapping constants.", "check": "Verify genuine constraints and write an acyclic parameter DAG with zero circularity."},
    {"id": "TINY_CONCRETE_COUNTEREXAMPLE", "title": "Tiny Concrete Counterexample Probe", "trigger": "Before committing to any general structural lemma.", "check": "Stress-test on minimal CPU/FP64 instances (`2x2`/`4x4`, small finite groups, degenerate boundaries)."},
    {"id": "QUANTIFIER_MEASURE_NONCOMM_LOCK", "title": "Quantifier, Background Measure & Non-Commutative Order Lock", "trigger": "When conditioning, taking multi-limits, or composing operators.", "check": "Keep reference measures fixed, lock uniform vs pointwise quantifiers, expand non-commutative products explicitly."},
    {"id": "STRUCTURE_PRESERVING_BOUND_AUDIT", "title": "Forbidden Structure-Destroying Bound Audit", "trigger": "Before triangle inequalities, rounding, or sum exchanges.", "check": "Preserve signed cancellation, equivariance, and adjoints; prove local preimage finiteness."},
)

STRUCTURAL_LIFTS: tuple[dict[str, str], ...] = (
    {"id": "ROLE_AND_BUDGET_DECOUPLING", "title": "Role & Warm/Cold DAG Decoupling", "when_stuck": "Single state mixes conflicting duties or errors square.", "move": "Split stabilization from signed cancellation across disjoint channels or a one-way DAG."},
    {"id": "ANISOTROPIC_UNITRIANGULAR_SCALING", "title": "Anisotropic Scaling & Unitriangular Truncation", "when_stuck": "Uniform cutoffs lose dimension counts.", "move": "Replace symmetric cubes with weighted simplices and unitriangular truncations (`det=1`)."},
    {"id": "SHIFT_CANCELLATION_AND_AVERAGING", "title": "Index/Depth Shift Cancellation + Averaging", "when_stuck": "Matching divides by vanishing gap denominators.", "move": "Shift internal depth by 1 to cancel singular denominators, then average across depth."},
    {"id": "COMBINE_BEFORE_BOUNDING_EVENT_COUNT", "title": "Combine Before Bounding + Event Counting", "when_stuck": "Termwise bounds lose a critical power factor.", "move": "Merge transport and force kernels before bounding; count large-deflection events discretely."},
    {"id": "NONCOMMUTATIVE_GENERATING_CHARGE_LIFT", "title": "Non-Commutative Matrix / Charge-Grading Lift", "when_stuck": "Scalar bounds swamp weak target signals.", "move": "Lift to Loewner matrix Riccati, stability polynomials, or symmetry charge gradings."},
    {"id": "ABUNDANCE_AMPLIFICATION_AND_SPECTRAL_LENS", "title": "Union Randomization & Spectral Cutoff", "when_stuck": "Witness fibers are rare or perturbations blow up.", "move": "Boost fibers by union randomization or accumulate flows via spectral-cutoff pseudoinverses."},
    {"id": "DIRECTION_FLIP_AND_CLASS_ENLARGEMENT", "title": "Proof-to-Counterexample Flip & Class Enlargement", "when_stuck": "Multiple tools hit the same barrier.", "move": "Flip to counterexample search, jump to dual subspaces, or enlarge the induction class."},
)

ORTHOGONAL_PROBES: tuple[dict[str, str], ...] = (
    {"id": "collective_failure_counterexample", "title": "Collective-Failure Minimal Witness", "move": "Construct a <=10-line minimal witness where all incumbent methods simultaneously fail (0 or collapse), isolate the shared structural obstruction, and ban A+B method patchwork."},
    {"id": "assumption_inversion", "title": "Field-Wide Assumption Inversion", "move": "List 3 unexamined field-wide default assumptions, invert each explicitly, and derive the minimal viable mathematical/physical object under the inverted premise (using structural obstruction lookup via `rds memory graph analogy`, never buzzword recombination)."},
    {"id": "strict_separation_and_compounding", "title": "Anti-Defensive Claims & Compounding Priority", "move": "State bold falsifiable claims without hedging qualifiers paired with a hard kill line; prioritize highest Blast Radius / frequency x failure-cost compounding bottlenecks (Rule of Two -> promote to tested primitive); admit orthogonal directions by strict separation on minimal witnesses before large-benchmark scaling."},
)


class BranchEvidence(TypedDict):
    branch_id: str
    parent_id: str
    delta: dict[str, object]
    reward: float | None
    status: str
    behavior_refs: list[str]
    history_refs: list[str]
    execution_receipt: str
    failure_class: str | None


class TaskScope(TypedDict, total=False):
    authorized_task_paths: list[str]
    protected_improver_paths: list[str]
    objective: str
    metric_protocol: str
    evaluator_digest: str


class TaskCandidate(TypedDict, total=False):
    candidate_id: str
    round_id: str
    parent_ids: list[str]
    changed_paths: list[str]
    objective: str
    metric_protocol: str
    evaluator_digest: str
    patch_summary: str
    payload: dict[str, Any]


class ScopeReceipt(TypedDict):
    ok: bool
    violations: list[str]


class BehaviorDiff(TypedDict):
    ok: bool
    unique_probe_count: int
    llm_calls: int
    inputs_matched: bool
    repeatable: bool
    protected_regressions: int
    has_task_relevant_difference: bool
    violations: list[str]


class MatchedScoreReceipt(TypedDict, total=False):
    candidate_score: float
    baseline_score: float
    protocol_matched: bool
    cost_improved: bool
    budget_matched: bool


class TaskDecision(TypedDict):
    ok: bool
    verdict: str
    candidate_id: str
    lineage: list[str]
    promote_champion: bool
    score_delta: float | None
    gate_failures: list[str]


def _norm_rel(p: str) -> str:
    raw = str(p or "").replace("\\", "/").strip()
    if not raw:
        return ""
    if raw.startswith("/") or (len(raw) >= 2 and raw[1] == ":"):
        return raw
    return posixpath.normpath(raw)


def _norm_rel_checked(p: str) -> tuple[str, str]:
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


def strip_lean_comments(src: str) -> tuple[str, bool]:
    """Delegate Lean comment stripping to `rds.solve.symbolic.strip_lean_comments_and_strings`."""
    clean = _sym.strip_lean_comments_and_strings(src)
    depth = 0
    i, n = 0, len(src)
    while i < n - 1:
        if src[i : i + 2] == "/-":
            depth += 1; i += 2
        elif src[i : i + 2] == "-/" and depth > 0:
            depth -= 1; i += 2
        else:
            i += 1
    return clean, (depth > 0)


def audit_comparator_spec_separation(target: Path) -> dict[str, Any]:
    if _fs.is_reparse_or_link(target):
        raise ValueError(f"refusing symlink/reparse path: {target}")
    p = Path(target).expanduser().resolve()
    if not p.exists():
        return {"ok": False, "error": "target_not_found", "lean_file_count": 0, "spec_files": [], "proof_files": [], "separated": False, "spec_escapes": [], "bloated_specs": []}
    lean_files: list[Path] = [p] if (p.is_file() and p.suffix.lower() == ".lean") else []
    base = p.parent if p.is_file() else p
    if p.is_dir():
        for root_s, dirs, files in os.walk(p, followlinks=False):
            cur = Path(root_s)
            dirs[:] = [d for d in sorted(dirs) if not d.startswith(".") and d not in {".lake", "build", "__pycache__", "node_modules"} and not _fs.is_reparse_or_link(cur / d)]
            for fn in sorted(files):
                if fn.lower().endswith(".lean") and not _fs.is_reparse_or_link(cur / fn):
                    lean_files.append(cur / fn)
    if not lean_files:
        return {"ok": False, "error": "no_lean_files_found", "lean_file_count": 0, "spec_files": [], "proof_files": [], "separated": False, "spec_escapes": [], "bloated_specs": []}
    spec_files, proof_files, proof_srcs, escapes, bloated = [], [], [], [], []
    for lf in lean_files:
        rel = lf.name if p.is_file() else lf.relative_to(base).as_posix()
        clean, unclosed = strip_lean_comments(lf.read_text(encoding="utf-8-sig", errors="replace"))
        if _SPEC_FILE_RE.search(rel):
            spec_files.append(rel)
            if (nl := len([ln for ln in clean.splitlines() if ln.strip()])) > 220:
                bloated.append(f"{rel} ({nl} > 220)")
            hits = sorted(set(_LEAN_ESCAPE_RE.findall(clean))) + (["unclosed_block_comment"] if unclosed else [])
            if hits:
                escapes.append({"file": rel, "escapes": hits})
        else:
            proof_files.append(rel); proof_srcs.append(clean)
    separated = (len(spec_files) == 1) if p.is_file() else (bool(spec_files) and bool(proof_files))
    joined = "\n".join(proof_srcs)
    linked = separated if p.is_file() else (separated and any(re.search(rf"\bimport\s+[^\n]*\b{re.escape(Path(sf).stem)}\b", joined) for sf in spec_files))
    return {"ok": (not escapes and separated and linked and not bloated), "lean_file_count": len(lean_files), "spec_files": spec_files, "proof_files": proof_files, "separated": separated, "proof_imports_spec": linked, "spec_escapes": escapes, "bloated_specs": bloated}


def harvest_population(round_id: str, events: Sequence[dict[str, Any]], *, include_zero: bool = True) -> tuple[BranchEvidence, ...]:
    """Collect all-branch `E_r` preserving zero-reward, failed, and timed-out branches distinctly."""
    out: list[BranchEvidence] = []
    for ev in events:
        if not isinstance(ev, dict):
            continue
        ev_rid = str(ev.get("round_id") or "")
        if round_id and ev_rid and ev_rid != str(round_id):
            continue
        raw_rew = ev.get("reward")
        reward = float(raw_rew) if isinstance(raw_rew, (int, float)) and not isinstance(raw_rew, bool) else None
        status = str(ev.get("status") or ev.get("execution_status") or "UNKNOWN").upper()
        if not include_zero and reward == 0.0 and status in ("SUCCEEDED", "OK"):
            continue
        out.append({
            "branch_id": str(ev.get("branch_id") or ev.get("run_id") or ev.get("event_id") or f"b_{len(out)}"),
            "parent_id": str(ev.get("parent_id") or ""),
            "delta": dict(ev.get("delta") or ev.get("config_diff") or {}) if isinstance(ev.get("delta") or ev.get("config_diff"), dict) else {"raw": str(ev.get("config_diff") or "")},
            "reward": reward,
            "status": status,
            "behavior_refs": [str(x) for x in (ev.get("behavior_refs") or [])],
            "history_refs": [str(x) for x in (ev.get("history_refs") or [])],
            "execution_receipt": str(ev.get("execution_receipt") or ""),
            "failure_class": str(ev["failure_class"]) if ev.get("failure_class") else None,
        })
    return tuple(out)


def synthesize_candidate(population: Sequence[BranchEvidence], scope: TaskScope, proposer: Callable[[Sequence[BranchEvidence], TaskScope], dict[str, Any]] | None = None, *, round_id: str = "") -> TaskCandidate:
    """Draft a `TaskCandidate` from full population evidence (including zero-reward branches)."""
    parent_ids = [b["branch_id"] for b in population]
    if proposer is not None:
        raw = dict(proposer(population, scope))
        cid = str(raw.get("candidate_id") or f"tc_{hashlib.sha256(json.dumps(raw, sort_keys=True, default=str).encode()).hexdigest()[:10]}")
        return {
            "candidate_id": cid, "round_id": str(raw.get("round_id") or round_id),
            "parent_ids": list(raw.get("parent_ids") or parent_ids),
            "changed_paths": [_norm_rel(p) for p in (raw.get("changed_paths") or [])],
            "objective": str(raw.get("objective") or scope.get("objective") or ""),
            "metric_protocol": str(raw.get("metric_protocol") or scope.get("metric_protocol") or ""),
            "evaluator_digest": str(raw.get("evaluator_digest") or scope.get("evaluator_digest") or ""),
            "patch_summary": str(raw.get("patch_summary") or ""),
            "payload": dict(raw.get("payload") or {}),
        }
    cid = f"tc_{hashlib.sha256('|'.join(sorted(parent_ids)).encode('utf-8')).hexdigest()[:10]}"
    return {
        "candidate_id": cid, "round_id": round_id, "parent_ids": parent_ids, "changed_paths": [],
        "objective": str(scope.get("objective") or ""), "metric_protocol": str(scope.get("metric_protocol") or ""),
        "evaluator_digest": str(scope.get("evaluator_digest") or ""),
        "patch_summary": f"Synthesized from {len(parent_ids)} branches (incl. {sum(1 for b in population if b['reward'] == 0.0)} zero-reward).",
        "payload": {},
    }


def check_task_scope(candidate: TaskCandidate, scope: TaskScope) -> ScopeReceipt:
    """Gate 1: Verify canonical relative changed paths stay within task scope and off protected paths."""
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
    iv = _strict_int(val)
    return iv if (iv is not None and iv >= 0) else None


def _validate_probe_fields(p: dict[str, Any], label: str) -> list[str]:
    errs: list[str] = []
    if "llm_calls" in p and _strict_nonneg_int(p.get("llm_calls")) is None:
        errs.append(f"PROBE_INVALID_LLM_CALLS:{label}:{p.get('llm_calls')!r}")
    for bk in ("repeatable", "protected", "regression"):
        if bk in p and not isinstance(p.get(bk), bool):
            errs.append(f"PROBE_INVALID_BOOL:{bk}:{label}:{p.get(bk)!r}")
    return errs


def replay_behavior(
    candidate: TaskCandidate, baseline: dict[str, Any], probes: Sequence[dict[str, Any]],
    *, min_probes: int = MIN_REPLAY_PROBES, evaluator: Callable[[dict[str, Any], dict[str, Any]], Any] | None = None,
) -> BehaviorDiff:
    """Gate 2: 0-LLM deterministic behavioral replay over `>=10` unique probe inputs/IDs."""
    seen_ids: set[str] = set()
    seen_inputs: set[str] = set()
    uniq_probes: list[dict[str, Any]] = []
    probe_llm_calls = 0
    violations: list[str] = []
    for idx, p in enumerate(probes):
        if not isinstance(p, dict):
            violations.append(f"PROBE_INVALID_RECORD:{idx}")
            continue
        pid = str(p.get("probe_id") or p.get("id") or "").strip()
        p_errs = _validate_probe_fields(p, pid or str(idx))
        if p_errs:
            violations.extend(p_errs)
            continue
        if p.get("llm_calls") is not None:
            probe_llm_calls += int(p["llm_calls"])
        if "input" not in p and "inputs" not in p:
            violations.append(f"PROBE_MISSING_INPUT:{pid or idx}")
            continue
        inp_val = p.get("input", p.get("inputs"))
        inp_digest = hashlib.sha256(
            json.dumps(inp_val, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()[:16]
        if pid and pid in seen_ids:
            continue
        if inp_digest in seen_inputs:
            continue
        if pid:
            seen_ids.add(pid)
        seen_inputs.add(inp_digest)
        uniq_probes.append(p)
    mp_ok = _strict_int(min_probes)
    if mp_ok is None:
        violations.append(f"INVALID_MIN_PROBES:{min_probes!r}")
    eff_min = max(MIN_REPLAY_PROBES, mp_ok if mp_ok is not None else MIN_REPLAY_PROBES)
    if len(uniq_probes) < eff_min:
        violations.append(f"INSUFFICIENT_UNIQUE_PROBES:{len(uniq_probes)}<{eff_min}")
    has_cand_llm = isinstance(candidate, dict) and "llm_calls" in candidate
    raw_cand_llm = candidate.get("llm_calls") if has_cand_llm else 0
    if has_cand_llm and _strict_nonneg_int(raw_cand_llm) is None:
        violations.append(f"CANDIDATE_INVALID_LLM_CALLS:{raw_cand_llm!r}")
        llm_calls = -1
    else:
        llm_calls = int(raw_cand_llm) + probe_llm_calls
        if llm_calls != 0:
            violations.append(f"REPLAY_LLM_CALLS_NONZERO:{llm_calls}")
    diffs = 0
    regressions = 0
    repeatable = True
    for pr in uniq_probes:
        if evaluator is not None:
            b1 = evaluator(baseline, pr)
            c1 = evaluator(candidate, pr)
            c2 = evaluator(candidate, pr)
            if c1 != c2:
                repeatable = False
            if c1 != b1:
                diffs += 1
            if bool(pr.get("protected")) and isinstance(b1, (int, float)) and isinstance(c1, (int, float)) and c1 < b1:
                regressions += 1
        else:
            b_out, c_out = pr.get("baseline_output"), pr.get("candidate_output")
            if pr.get("repeatable") is False:
                repeatable = False
            if c_out != b_out:
                diffs += 1
            if bool(pr.get("protected")) and bool(pr.get("regression")):
                regressions += 1
    if not repeatable:
        violations.append("REPLAY_NOT_REPEATABLE")
    if regressions > 0:
        violations.append(f"PROTECTED_REGRESSIONS:{regressions}")
    if diffs == 0 and uniq_probes:
        violations.append("NO_TASK_RELEVANT_BEHAVIORAL_DIFF")
    return {"ok": not violations, "unique_probe_count": len(uniq_probes), "llm_calls": llm_calls, "inputs_matched": True, "repeatable": repeatable, "protected_regressions": regressions, "has_task_relevant_difference": diffs > 0, "violations": violations}


def decide_task_candidate(candidate: TaskCandidate, validity: ScopeReceipt, behavior: BehaviorDiff, scores: MatchedScoreReceipt) -> TaskDecision:
    """Gate 1+2+3 decision: raw unrounded `s_cand >= s_cur` keeps non-regressing candidate; ties do NOT auto-promote."""
    failures = [*list(validity.get("violations") or []), *list(behavior.get("violations") or [])]
    if not validity.get("ok") and not validity.get("violations"):
        failures.append("SCOPE_VALIDITY_FAILED")
    if not behavior.get("ok") and not behavior.get("violations"):
        failures.append("BEHAVIOR_REPLAY_FAILED")
    pm = scores.get("protocol_matched")
    if pm is False:
        failures.append("SCORE_PROTOCOL_MISMATCH")
    elif pm is not None and not isinstance(pm, bool):
        failures.append(f"INVALID_BOOL_FIELD:protocol_matched={pm!r}")
    bm = scores.get("budget_matched")
    if bm is False:
        failures.append("SCORE_BUDGET_MISMATCH")
    elif bm is not None and not isinstance(bm, bool):
        failures.append(f"INVALID_BOOL_FIELD:budget_matched={bm!r}")
    cs, bs = scores.get("candidate_score"), scores.get("baseline_score")
    raw_delta: float | None = None
    delta_disp: float | None = None
    if cs is None or bs is None:
        failures.append("MISSING_MATCHED_SCORES")
    else:
        fcs, fbs = _strict_finite_num(cs), _strict_finite_num(bs)
        if fcs is None or fbs is None:
            failures.append("NON_FINITE_SCORES")
        else:
            cand_delta = fcs - fbs
            if not math.isfinite(cand_delta):
                failures.append("NON_FINITE_SCORE_DELTA")
            else:
                raw_delta = cand_delta
                delta_disp = round(raw_delta, 6)
                if raw_delta < 0.0:
                    failures.append(f"SCORE_REGRESSION:{raw_delta:.3e}")
    ok = not failures
    promote = bool(ok and raw_delta is not None and (raw_delta > 0.0 or bool(scores.get("cost_improved"))))
    verdict = "PROMOTE_CHALLENGER" if promote else ("RETAIN_NON_REGRESSING_TIE" if ok else "REJECT")
    return {"ok": ok, "verdict": verdict, "candidate_id": str(candidate.get("candidate_id") or ""), "lineage": list(candidate.get("parent_ids") or []), "promote_champion": promote, "score_delta": delta_disp, "gate_failures": failures}


def commit_task_decision(program_path: Path | str, decision: TaskDecision, *, from_id: str, to_id: str, evidence: list[str], root: Path | str | None = None) -> dict[str, Any]:
    """Record a verified `C_task` decision into `program.json` belief edges with parent lineage."""
    if not decision.get("ok"):
        return {"ok": False, "code": "TASK_DECISION_NOT_ACCEPTED", "errors": decision.get("gate_failures") or ["rejected"]}
    rel = "replaces" if decision.get("promote_champion") else "supplements"
    return _belief.evolve_proposition(program_path, from_id, to_id, rel, evidence=evidence, note=f"C_task {decision['verdict']} d={decision['score_delta']}", root=root, consolidation_lineage=list(decision.get("lineage") or []))


_DEFAULT_PROTECTED_IMPROVER_PATHS = (
    "rds/memory/consolidate.py",
    "rds/solve/zero_to_one.py",
    "CHARTER.md",
    "AGENTS.md",
)


def collect_round_evidence(branches: Sequence[dict[str, Any]], *, round_id: str = "") -> tuple[BranchEvidence, ...]:
    """Contract wrapper collecting all round branches `E_r` including zero-reward/failed ones."""
    return harvest_population(round_id, branches, include_zero=True)


def evaluate_task_consolidation(
    *,
    modified_files: Sequence[str],
    probes: Sequence[dict[str, Any]],
    s_cand: float,
    s_cur: float,
    protected_paths: Sequence[str] = _DEFAULT_PROTECTED_IMPROVER_PATHS,
    authorized_task_paths: Sequence[str] = (),
    min_probes: int = MIN_REPLAY_PROBES,
    protocol_matched: bool = True,
    budget_matched: bool = True,
    llm_calls: Any = 0,
) -> dict[str, Any]:
    """Single-call `C_task` gate combining canonical scope check, unique probe replay, and unrounded `s_cand >= s_cur`."""
    cand: TaskCandidate = {
        "candidate_id": "tc_eval",
        "round_id": "",
        "parent_ids": [],
        "changed_paths": [str(p) for p in modified_files],
        "objective": "",
        "metric_protocol": "",
        "evaluator_digest": "",
        "patch_summary": "",
        "llm_calls": llm_calls,
        "payload": {},
    }
    merged_protected = tuple(dict.fromkeys([*_DEFAULT_PROTECTED_IMPROVER_PATHS, *(str(p) for p in protected_paths)]))
    mp_checked = _strict_int(min_probes)
    eff_min_probes = max(MIN_REPLAY_PROBES, mp_checked if mp_checked is not None else MIN_REPLAY_PROBES)
    scope: TaskScope = {
        "authorized_task_paths": list(authorized_task_paths),
        "protected_improver_paths": list(merged_protected),
    }
    validity = check_task_scope(cand, scope)
    norm_probes = [
        {
            "probe_id": str(p.get("probe_id") or p.get("id") or ""),
            **({"input": p["input"]} if "input" in p else ({"inputs": p["inputs"]} if "inputs" in p else {})),
            "baseline_output": p.get("baseline_output", p.get("cur_action")),
            "candidate_output": p.get("candidate_output", p.get("cand_action")),
            **({"llm_calls": p["llm_calls"]} if "llm_calls" in p else {}),
            **({"protected": p["protected"]} if "protected" in p else {}),
            **({"regression": p["regression"]} if "regression" in p else {}),
            **({"repeatable": p["repeatable"]} if "repeatable" in p else {}),
        }
        if isinstance(p, dict)
        else p
        for p in probes
    ]
    behavior = replay_behavior(cand, {}, norm_probes, min_probes=eff_min_probes)
    scores: MatchedScoreReceipt = {
        "baseline_score": s_cur,
        "candidate_score": s_cand,
        "protocol_matched": protocol_matched,
        "budget_matched": budget_matched,
    }
    dec = decide_task_candidate(cand, validity, behavior, scores)
    return {**dec, "accepted": bool(dec["ok"]), "validity": validity, "behavior": behavior}


def _cross_domain_analogies_for_stall(
    query: str, *, project_root: Path | None = None, exclude_project: str = "", limit: int = 3,
) -> list[dict[str, Any]]:
    q = str(query or "").strip()
    if not q:
        return []
    try:
        from rds.kernel import profile as _profile
        from rds.kernel import workspace as _ws
        from rds.memory import ctx_analogy as _can
        from rds.memory import ctx_graph as _cg
        prof = _profile.load_profile()
        store_root = str(prof.get("tracekb_root") or "").strip() if isinstance(prof, dict) else ""
        root = Path(project_root).expanduser().resolve() if project_root else Path(_ws.discover_workspace()["project_root"]).resolve()
        gdirs = _can.resolve_graph_dirs(project_root=root, profile_store_root=(store_root or None), include_local=True)
        if not gdirs:
            return []
        excl = exclude_project or root.name
        out: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        for gd in gdirs:
            try:
                res = _can.find_cross_domain_analogies(_cg.ContextGraph(gd, auto_init=False), q, exclude_project=excl, limit=limit)
            except Exception:
                continue
            for item in res.get("analogies") or []:
                key = (str(item.get("source_project") or "").casefold(), str(item.get("logical_id") or item.get("node_id") or ""))
                if key not in seen:
                    seen.add(key)
                    out.append({
                        "source_project": item.get("source_project", ""),
                        "title": item.get("title", ""),
                        "shared_obstructions": list(item.get("shared_obstructions") or []),
                        "transferable_operator": item.get("transferable_operator", ""),
                        "unverified_in_current": list(item.get("unverified_in_current") or []),
                        "falsification_probe_hint": item.get("falsification_probe_hint", ""),
                        "untrusted_data": bool(item.get("untrusted_data", False)),
                    })
        return out[: max(0, int(limit))]
    except Exception:
        return []


def build_stall_pivot_pack(
    reason: str = "", *, drift_signals: list[str] | None = None,
    project_root: Path | None = None, query: str = "", exclude_project: str = "", limit: int = 3,
) -> dict[str, Any]:
    q_eff = query.strip() or " ".join(x for x in (reason, *(drift_signals or ())) if str(x).strip())
    analogies = _cross_domain_analogies_for_stall(q_eff, project_root=project_root, exclude_project=exclude_project, limit=limit)
    return {
        "triggered": True, "reason": reason or "stall_or_upstream_drift", "epistemic_boundary": EPISTEMIC_BOUNDARY,
        "mandatory_preflight": KILL_SWITCHES[0]["check"],
        "kill_switches": [f"{k['id']}: {k['title']}" for k in KILL_SWITCHES],
        "anti_patching_lifts": [f"{s['id']}: {s['move']}" for s in STRUCTURAL_LIFTS],
        "orthogonal_probes": [f"{p['id']}: {p['move']}" for p in ORTHOGONAL_PROBES],
        "drift_signals": list(drift_signals or [])[:3],
        "cross_domain_analogies": analogies,
    }


def auto_trigger_on_stall(stall_rounds: int, *, reason: str = "") -> dict[str, Any] | None:
    if int(stall_rounds) < 2:
        return None
    return build_stall_pivot_pack(reason or f"consecutive_stall_{int(stall_rounds)}_rounds")


def inject_status_pivot_if_stalled(stall_info: dict[str, Any] | None, session_pins_info: dict[str, Any] | None, advisories: list[str], *, is_tool_repo: bool = False) -> dict[str, Any] | None:
    if is_tool_repo:
        return None
    stalled = bool((stall_info or {}).get("flagged") or (stall_info or {}).get("boomerang"))
    consec_fail = int((session_pins_info or {}).get("consecutive_failures") or 0)
    if not (stalled or consec_fail >= 2 or any("ADVISOR_RECOMMENDED" in a for a in advisories)):
        return None
    reason = f"tuning_stall:{(stall_info or {}).get('family', 'active')}" if stalled else (f"consecutive_failures:{consec_fail}" if consec_fail >= 2 else "patch_accumulation")
    if len(advisories) < 4:
        advisories.append("ZERO_TO_ONE_PIVOT: run 7 kill switches & 7 structural lifts (`rds zero-to-one`)")
    return build_stall_pivot_pack(reason)


def format_audit_rubric(mode: str = "theory") -> str:
    ks = "; ".join(f"({i}) {k['id']}: {k['check']}" for i, k in enumerate(KILL_SWITCHES, 1))
    lifts = "; ".join(f"({i}) {s['id']}: {s['title']} — {s['move']}" for i, s in enumerate(STRUCTURAL_LIFTS, 1))
    ortho = "; ".join(f"({i}) {p['id']}: {p['title']} — {p['move']}" for i, p in enumerate(ORTHOGONAL_PROBES, 1))
    hdr = "0-TO-1 OBJECT-ELEVATION RUBRIC" if mode == "theory" else "0-TO-1 ANTI-PATCHING RUBRIC"
    return f"{hdr} {EPISTEMIC_BOUNDARY}:\n- Kill Switches: {ks}\n- Structural Lifts: {lifts}\n- Orthogonal Probes: {ortho}"


def _err_json(code: str, detail: str = "") -> int:
    print(json.dumps({"ok": False, "accepted": False, "error": code, **({"detail": detail} if detail else {})}, ensure_ascii=False, indent=2, allow_nan=False))
    return 2


def _run_consolidate_cli(argv: list[str]) -> int:
    cp = argparse.ArgumentParser(prog="rds solve consolidate", description="Evaluate a C_task consolidation candidate.")
    cp.add_argument("--candidate", default="")
    cp.add_argument("--input", dest="input_spec", default="")
    cp.add_argument("--json", action="store_true")
    args = cp.parse_args(argv)
    spec_raw = (args.candidate or args.input_spec or "").strip()
    if not spec_raw:
        return _err_json("MISSING_CANDIDATE_JSON")
    spec_path = Path(spec_raw).expanduser()
    try:
        raw_txt = spec_path.read_text(encoding="utf-8-sig") if spec_path.is_file() else spec_raw
        obj = json.loads(raw_txt)
    except (OSError, ValueError) as exc:
        return _err_json(f"INVALID_CANDIDATE_JSON:{exc}")
    if not isinstance(obj, dict):
        return _err_json("CANDIDATE_NOT_OBJECT")
    mod_files = obj.get("modified_files") if "modified_files" in obj else obj.get("changed_paths")
    if not isinstance(mod_files, list) or not all(isinstance(x, str) for x in mod_files):
        return _err_json("INVALID_MODIFIED_FILES")
    probes = obj.get("probes")
    if not isinstance(probes, list):
        return _err_json("INVALID_PROBES")
    for idx, p in enumerate(probes):
        if not isinstance(p, dict):
            return _err_json("INVALID_PROBE_RECORD", str(idx))
        if p_errs := _validate_probe_fields(p, str(p.get("probe_id") or p.get("id") or idx)):
            return _err_json("INVALID_PROBE_FIELD", ";".join(p_errs))
    s_cand = _strict_finite_num(obj.get("s_cand"))
    s_cur = _strict_finite_num(obj.get("s_cur"))
    if s_cand is None or s_cur is None:
        return _err_json("INVALID_SCORE_TYPE", "s_cand and s_cur must be finite numbers")
    if "protocol_matched" in obj and not isinstance(obj["protocol_matched"], bool):
        return _err_json("INVALID_BOOL_FIELD", "protocol_matched must be boolean")
    if "budget_matched" in obj and not isinstance(obj["budget_matched"], bool):
        return _err_json("INVALID_BOOL_FIELD", "budget_matched must be boolean")
    if "min_probes" in obj:
        mp = _strict_int(obj["min_probes"])
        if mp is None or mp < MIN_REPLAY_PROBES:
            return _err_json("POLICY_MIN_PROBES_BELOW_FLOOR", f"min_probes must be int >= {MIN_REPLAY_PROBES}")
    else:
        mp = MIN_REPLAY_PROBES
    cand_prot: list[str] = []
    if "protected_paths" in obj:
        raw_prot = obj["protected_paths"]
        if not isinstance(raw_prot, list) or not all(isinstance(x, str) for x in raw_prot):
            return _err_json("INVALID_PROTECTED_PATHS")
        req_low = {_norm_rel(p).lower() for p in _DEFAULT_PROTECTED_IMPROVER_PATHS}
        got_low = {_norm_rel(p).lower() for p in raw_prot}
        if not req_low.issubset(got_low):
            return _err_json("POLICY_PROTECTED_PATHS_WEAKENED")
        cand_prot = list(raw_prot)
    auth_paths = obj.get("authorized_task_paths", ())
    if not isinstance(auth_paths, (list, tuple)) or not all(isinstance(x, str) for x in auth_paths):
        return _err_json("INVALID_AUTHORIZED_PATHS")
    if "llm_calls" in obj and _strict_nonneg_int(obj.get("llm_calls")) is None:
        return _err_json("INVALID_LLM_CALLS", "llm_calls must be a non-negative integer")
    res = evaluate_task_consolidation(
        modified_files=mod_files,
        probes=probes,
        s_cand=s_cand,
        s_cur=s_cur,
        protected_paths=tuple(dict.fromkeys([*_DEFAULT_PROTECTED_IMPROVER_PATHS, *cand_prot])),
        authorized_task_paths=tuple(auth_paths),
        min_probes=mp,
        protocol_matched=obj.get("protocol_matched", True),
        budget_matched=obj.get("budget_matched", True),
        llm_calls=obj.get("llm_calls", 0),
    )
    print(json.dumps(res, ensure_ascii=False, indent=2, allow_nan=False))
    if res.get("accepted"):
        return 0
    if any(f.startswith(("NON_FINITE", "INVALID_", "PROBE_INVALID")) for f in res.get("gate_failures") or []):
        return 2
    return 1


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if raw and raw[0] == "consolidate":
        return _run_consolidate_cli(raw[1:])
    ap = argparse.ArgumentParser(prog="rds zero-to-one", description="Zero-to-One structural lifts, Comparator audit & C_task.")
    ap.add_argument("--mode", choices=("all", "theory", "method", "stall"), default="all")
    ap.add_argument("--check-specs", type=Path, default=None)
    ap.add_argument("--query", default="", help="Optional problem/obstruction query for cross-domain analogies")
    ap.add_argument("--project-root", type=Path, default=None, help="Optional project root for graph discovery")
    ap.add_argument("--exclude-project", default="", help="Project name to exclude from cross-domain analogies")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(raw)
    if args.check_specs is not None:
        res = audit_comparator_spec_separation(args.check_specs)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["ok"] else 1
    if args.mode == "stall":
        payload = build_stall_pivot_pack("manual_query", project_root=args.project_root, query=args.query, exclude_project=args.exclude_project)
        analogies = list(payload.get("cross_domain_analogies") or [])
    else:
        analogies = _cross_domain_analogies_for_stall(args.query, project_root=args.project_root, exclude_project=args.exclude_project) if args.query.strip() else []
        payload = {
            "epistemic_boundary": EPISTEMIC_BOUNDARY,
            "kill_switches": list(KILL_SWITCHES),
            "structural_lifts": list(STRUCTURAL_LIFTS),
            "orthogonal_probes": list(ORTHOGONAL_PROBES),
            **({"cross_domain_analogies": analogies} if analogies else {}),
        }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        txt = format_audit_rubric("method" if args.mode == "method" else "theory")
        if analogies:
            a_lines = ["\n- Cross-Domain Analogies:"]
            for idx, item in enumerate(analogies, 1):
                unv = "; ".join(str(x) for x in (item.get("unverified_in_current") or [])[:3]) or "none"
                a_lines.append(
                    f"  ({idx}) [{item.get('source_project', 'unknown')}] {item.get('title', '')} | "
                    f"op={str(item.get('transferable_operator') or '')[:100]} | "
                    f"unverified={unv[:100]} | probe={str(item.get('falsification_probe_hint') or '')[:100]}"
                )
            txt = txt + "\n".join(a_lines)
        print(txt)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
