"""Stateless derived lenses over `rds.memory.ctx_graph`: Duhem-Quine, Blast Radius, Active Context.

All views are rebuildable over a pinned snapshot with zero mutations to immutable substrate nodes:
- `evaluate_duhem_quine` & `minimal_conflict_hitting_sets`: attribute failure across
  `(target, assumptions, evidence)`, keep statistical rejections distinct from deterministic
  refutations, and surface empty conflict sets explicitly.
- `compute_blast_radius`: 5-state role-aware fixpoint taint propagation (`INVALIDATED`, `RECOMPUTE`,
  `DEGRADED`, `UNAFFECTED`, `REOPEN_CANDIDATE`) across `derived_from`, `generated`, and multi-hop
  decision chains, with disjunctive survival, verdict-aware interval recomputation, and `coverage`.
- `build_active_context`: `<1k`-token priority queue across `CONFLICTED`, `HIGH_BLAST_FRAGILE`,
  `UNKNOWN_PIVOT`, and `SCOPE_GAP`; fails closed (`coverage="incomplete"`, `decision_allowed=False`)
  whenever `max_tokens<=0`, header overflows, or any candidate item is omitted.
"""

from __future__ import annotations

import math
import re
import sys
from collections import deque
from typing import Any, Sequence

sys.dont_write_bytecode = True

from rds.memory import ctx_graph as _cg  # noqa: E402
from rds.memory import ctx_stats as _cs  # noqa: E402

_VERIFIED_STATUSES = frozenset({"verified", "verified_in_scope", "supported", "supported_in_scope", "accepted", "proved"})
_CONTRADICTED_STATUSES = frozenset({"contradicted", "refuted", "tainted", "invalid", "invalidated", "revoked"})
_REJECT_OUTCOMES = frozenset({"reject", "rejected", "refute", "refuted", "fail", "failed", "contradict", "contradicted"})
_SUPPORT_OUTCOMES = frozenset({"support", "supported", "pass", "passed", "accept", "accepted", "confirm", "confirmed"})
_CONFLICT_OUTCOMES = frozenset({"conflict", "conflicted", "disputed"})
_NON_CAUSAL_ROLES = frozenset({"context", "context_only", "annotation", "mentions", "metadata", "note"})
_EVIDENCE_ROLES = frozenset({"evidence", "confirmation", "data", "input", "numerical_input", "selection"})
_CALIBRATION_ROLES = frozenset({"calibration", "instrument", "numerical_input"})
_DECISION_ROLES = frozenset({"rationale", "premise", "basis", "decision_input"})
_CONSTRAINT_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*(<=|>=|<|>|==)\s*([-+]?\d+(?:\.\d+)?)\s*$")
_STATE_SEVERITY = {"INVALIDATED": 4, "RECOMPUTE": 3, "REOPEN_CANDIDATE": 2, "DEGRADED": 1, "UNAFFECTED": 0}


def _all_nodes(graph: _cg.ContextGraph, snapshot: str | dict[str, Any] | None) -> list[_cg.Node]:
    return graph.list_nodes(limit=None, snapshot=snapshot)


def _all_edges(graph: _cg.ContextGraph, snapshot: str | dict[str, Any] | None) -> list[_cg.Edge]:
    return graph.find_edges(limit=None, snapshot=snapshot)


def _node_payload(node: _cg.Node | None) -> dict[str, Any]:
    return node.payload if (node is not None and isinstance(node.payload, dict)) else {}


def _prop_status(node: _cg.Node | None) -> str:
    p = _node_payload(node)
    raw = p.get("status") or (node.attrs.get("status") if node is not None else "") or ""
    return str(raw).strip().lower()


def _is_formal_verified(node: _cg.Node | None) -> bool:
    p = _node_payload(node)
    formal = p.get("formal")
    if not isinstance(formal, dict) or str(formal.get("status") or "").lower() not in ("verified", "proved"):
        return False
    sc = formal.get("sorry_count")
    return isinstance(sc, int) and not isinstance(sc, bool) and sc == 0


def _eval_interval_constraint(expr: str, lo: float, hi: float) -> str | None:
    if not (m := _CONSTRAINT_RE.fullmatch(str(expr or ""))):
        return None
    op, c = m.group(2), float(m.group(3))
    if op == "<=": return "SUPPORTED" if hi <= c else ("REJECTED" if lo > c else "INCONCLUSIVE")
    if op == "<": return "SUPPORTED" if hi < c else ("REJECTED" if lo >= c else "INCONCLUSIVE")
    if op == ">=": return "SUPPORTED" if lo >= c else ("REJECTED" if hi < c else "INCONCLUSIVE")
    if op == ">": return "SUPPORTED" if lo > c else ("REJECTED" if hi <= c else "INCONCLUSIVE")
    return "SUPPORTED" if (lo == c and hi == c) else ("REJECTED" if (hi < c or lo > c) else "INCONCLUSIVE")


def _recompute_linear_bound(reading: float, err_bound: float, g_lo: float, g_hi: float) -> tuple[float, float] | None:
    if not (g_lo > 0.0 and g_hi >= g_lo and err_bound >= 0.0):
        return None
    lo_num, hi_num = reading - err_bound, reading + err_bound
    cands = (lo_num / g_lo, lo_num / g_hi, hi_num / g_lo, hi_num / g_hi)
    return (round(min(cands), 6), round(max(cands), 6))


def _resolve_outcome(payload: dict[str, Any]) -> str:
    raw = str(payload.get("outcome") or payload.get("verdict") or "").strip().lower()
    if raw in _REJECT_OUTCOMES: return "REJECT"
    if raw in _SUPPORT_OUTCOMES: return "SUPPORT"
    if raw in _CONFLICT_OUTCOMES: return "CONFLICT"
    return "INCONCLUSIVE" if raw == "inconclusive" else (raw.upper() if raw else "UNKNOWN")


def evaluate_duhem_quine(
    graph: _cg.ContextGraph,
    assessment_node_id: str,
    *,
    snapshot: str | dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Evaluate Duhem-Quine attribution with strict bool `assumptions_reviewed` & stat separation."""
    node = graph.get_node(assessment_node_id, snapshot=snapshot)
    if node is None:
        return {
            "assessment_id": assessment_node_id, "status": "UNKNOWN",
            "label": "UNKNOWN(MISSING_ASSESSMENT)", "outcome": "UNKNOWN", "basis": "UNKNOWN",
            "assumption_status": "UNRESOLVED", "assumptions_reviewed": False,
            "target_ids": [], "assumption_ids": [], "evidence_ids": [],
            "verified_assumptions": [], "unverified_assumptions": [], "contradicted_assumptions": [],
            "suspect_set": [], "reasons": [f"ASSESSMENT_NOT_FOUND:{assessment_node_id}"],
        }
    p = _node_payload(node)
    used = graph.find_edges(src=node.id, kind="used", limit=None, snapshot=snapshot)
    target_ids = sorted({e.dst for e in used if e.role == "target"})
    assumption_ids = sorted({e.dst for e in used if e.role == "assumption"})
    evidence_ids = sorted({e.dst for e in used if e.role in _EVIDENCE_ROLES})
    outcome = _resolve_outcome(p)
    basis = str(p.get("basis") or "UNKNOWN").strip().upper()
    if basis not in ("DETERMINISTIC", "STATISTICAL"):
        basis = "STATISTICAL" if isinstance(p.get("observations"), list) else "UNKNOWN"
    reasons: list[str] = []
    if "assumptions_reviewed" in p and p["assumptions_reviewed"] is not None:
        if isinstance(p["assumptions_reviewed"], bool):
            assumptions_reviewed = p["assumptions_reviewed"]
        else:
            assumptions_reviewed = False
            reasons.append("INVALID_ASSUMPTIONS_REVIEWED_TYPE")
    else:
        assumptions_reviewed = bool(assumption_ids)
    verified, unverified, contradicted = [], [], []
    for aid in assumption_ids:
        a_nd = graph.get_node(aid, snapshot=snapshot)
        st = _prop_status(a_nd)
        if st in _CONTRADICTED_STATUSES:
            contradicted.append(aid)
        elif st in _VERIFIED_STATUSES or _is_formal_verified(a_nd):
            verified.append(aid)
        else:
            unverified.append(aid)
    if not assumptions_reviewed:
        reasons.append("ASSUMPTIONS_NOT_REVIEWED")
    asm_status = "CONTRADICTED" if contradicted else ("UNRESOLVED" if (unverified or not assumptions_reviewed) else "VERIFIED_IN_SCOPE")

    if outcome == "CONFLICT":
        status, label = "CONFLICTED", "CONFLICTED"
    elif outcome == "INCONCLUSIVE":
        status, label = "INCONCLUSIVE", "INCONCLUSIVE"
    elif outcome == "REJECT":
        if contradicted:
            status, label = "INCONCLUSIVE", f"ASSUMPTION_CONTRADICTED({','.join(contradicted)})"
        elif basis == "DETERMINISTIC" and asm_status == "VERIFIED_IN_SCOPE":
            status, label = "REFUTED_UNDER_VERIFIED", f"REFUTED_UNDER_VERIFIED({','.join(verified) or 'none'})"
        elif basis == "STATISTICAL" and asm_status == "VERIFIED_IN_SCOPE":
            if not isinstance(p.get("observations"), list) or not p["observations"]:
                status, label = "INCONCLUSIVE", "STATISTICAL_EVIDENCE_MISSING"
                reasons.append("STATISTICAL_EVIDENCE_MISSING")
            else:
                st_res = _cs.evaluate_statistical_lens(graph, node.id, snapshot=snapshot)
                if st_res.get("premise_eligible"):
                    status, label = "REJECTED_AT_LEVEL", f"REJECTED_AT_LEVEL({p.get('alpha', 'alpha')})"
                else:
                    status, label = "INCONCLUSIVE", "STATISTICAL_NOT_CERTIFIED"
                    reasons.extend(st_res.get("reasons") or ["STATISTICAL_NOT_REJECTED"])
        else:
            mod = ",".join(unverified) if unverified else "unreviewed_assumptions"
            status, label = "REFUTED_MODULO", f"REFUTED_MODULO({mod})"
    elif outcome == "SUPPORT":
        if contradicted:
            status, label = "INCONCLUSIVE", f"ASSUMPTION_CONTRADICTED({','.join(contradicted)})"
        elif asm_status == "VERIFIED_IN_SCOPE":
            status, label = "SUPPORTED", "SUPPORTED"
        else:
            mod = ",".join(unverified) if unverified else "unreviewed_assumptions"
            status, label = "SUPPORTED", f"SUPPORTED_MODULO({mod})"
            reasons.append(f"UNVERIFIED_SUPPORT_ASSUMPTIONS:{mod}")
    else:
        status, label = "UNKNOWN", "UNKNOWN"

    raw_conflict = p.get("conflict_set")
    if isinstance(raw_conflict, list) and raw_conflict:
        suspect_set = sorted({str(x) for x in raw_conflict if str(x).strip()})
    elif outcome == "REJECT":
        suspect_set = sorted(set(target_ids) | set(assumption_ids))
    else:
        suspect_set = []
    return {
        "assessment_id": node.id, "status": status, "label": label,
        "outcome": outcome, "basis": basis, "assumption_status": asm_status,
        "assumptions_reviewed": assumptions_reviewed,
        "target_ids": target_ids, "assumption_ids": assumption_ids, "evidence_ids": evidence_ids,
        "verified_assumptions": verified, "unverified_assumptions": unverified,
        "contradicted_assumptions": contradicted, "suspect_set": suspect_set, "reasons": reasons,
    }


def _minimize_sets(sets: list[frozenset[str]]) -> list[list[str]]:
    kept: list[frozenset[str]] = []
    for s in sorted(set(sets), key=lambda x: (len(x), sorted(x))):
        if not any(k <= s for k in kept):
            kept.append(s)
    return [sorted(s) for s in kept]


def minimal_conflict_hitting_sets(
    graph: _cg.ContextGraph,
    failed_assessment_ids: Sequence[str],
    *,
    snapshot: str | dict[str, Any] | None = None,
    max_set_size: int = 4,
    max_results: int = 32,
) -> dict[str, Any]:
    """Compute minimal hitting sets across failed assessments, surfacing empty conflicts explicitly."""
    conflicts: list[frozenset[str]] = []
    empty_conflict_ids: list[str] = []
    per_assessment: list[dict[str, Any]] = []
    for aid in failed_assessment_ids:
        dq = evaluate_duhem_quine(graph, aid, snapshot=snapshot)
        cset = frozenset(dq["suspect_set"])
        if cset:
            conflicts.append(cset)
        else:
            empty_conflict_ids.append(aid)
        per_assessment.append({"assessment_id": aid, "conflict_set": sorted(cset), "label": dq["label"]})
    if not conflicts:
        return {
            "conflicts": per_assessment, "hitting_sets": [], "ranked_suspects": [],
            "empty_conflict_ids": empty_conflict_ids,
            "has_empty_conflict": bool(empty_conflict_ids), "truncated": False,
        }

    ordered = sorted(conflicts, key=lambda s: (len(s), sorted(s)))
    partials: list[frozenset[str]] = [frozenset()]
    truncated = False
    for cset in ordered:
        nxt: list[frozenset[str]] = []
        for h in partials:
            if h & cset:
                nxt.append(h)
            elif len(h) < max_set_size:
                for elem in sorted(cset):
                    nxt.append(h | {elem})
            else:
                truncated = True
        deduped: list[frozenset[str]] = []
        for cand in sorted(set(nxt), key=lambda x: (len(x), sorted(x))):
            if not any(k <= cand for k in deduped):
                deduped.append(cand)
        partials = deduped
        if len(partials) > max_results * 8:
            partials, truncated = partials[: max_results * 8], True
    mins = _minimize_sets(partials)
    if len(mins) > max_results:
        mins, truncated = mins[:max_results], True
    hit_counts: dict[str, int] = {}
    for cset in ordered:
        for elem in cset:
            hit_counts[elem] = hit_counts.get(elem, 0) + 1
    ranked = [
        {
            "node_id": elem, "conflict_count": cnt,
            "status": _prop_status(graph.get_node(elem, snapshot=snapshot)) or "unknown",
            "role_hint": "assumption" if graph.find_edges(dst=elem, kind="used", role="assumption", limit=None, snapshot=snapshot) else "target_or_node",
            "single_point_explains_all": (cnt == len(ordered)),
        }
        for elem, cnt in sorted(hit_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    return {
        "conflicts": per_assessment, "hitting_sets": mins, "ranked_suspects": ranked,
        "empty_conflict_ids": empty_conflict_ids,
        "has_empty_conflict": bool(empty_conflict_ids), "truncated": truncated,
    }


def _infer_coverage(edges: Sequence[_cg.Edge]) -> dict[str, str]:
    roles = {e.role for e in edges if e.role}
    return {
        "software": "known" if (roles & {"code", "software", "commit"}) else "possible",
        "calibration": "known" if (roles & {"calibration", "instrument", "assumption"}) else "possible",
        "data_selection": "known" if (roles & {"selection", "confirmation", "evidence"}) else "possible",
    }


def _set_state(states: dict[str, str], nid: str, new_state: str, paths: dict[str, list[str]], path: list[str]) -> bool:
    if _STATE_SEVERITY[new_state] > _STATE_SEVERITY.get(states.get(nid, "UNAFFECTED"), 0):
        states[nid] = new_state
        paths[nid] = list(path)
        return True
    return False


def _try_recompute_assessment(
    graph: _cg.ContextGraph,
    assess_node: _cg.Node,
    tainted_id: str,
    revision_payload: dict[str, Any] | None,
    *,
    snapshot: str | dict[str, Any] | None,
) -> dict[str, Any] | None:
    if not isinstance(revision_payload, dict):
        return None
    rev_int = revision_payload.get("interval") or revision_payload.get("gain_interval")
    if not (isinstance(rev_int, (list, tuple)) and len(rev_int) == 2):
        return None
    g_lo, g_hi = float(rev_int[0]), float(rev_int[1])
    used = graph.find_edges(src=assess_node.id, kind="used", limit=None, snapshot=snapshot)
    reading: float | None = None
    err_bound = float(revision_payload.get("error_bound", 0.0))
    for e in used:
        p = _node_payload(graph.get_node(e.dst, snapshot=snapshot))
        if e.role in _EVIDENCE_ROLES and isinstance(p.get("value"), (int, float)) and not isinstance(p.get("value"), bool):
            reading = float(p["value"])
        if e.role == "assumption" and e.dst != tainted_id and isinstance(p.get("error_bound"), (int, float)):
            err_bound = max(err_bound, float(p["error_bound"]))
    if reading is None:
        return None
    bounds = _recompute_linear_bound(reading, err_bound, g_lo, g_hi)
    if bounds is None:
        return None
    orig_out = _resolve_outcome(_node_payload(assess_node))
    want_ev = "SUPPORTED" if orig_out == "SUPPORT" else ("REJECTED" if orig_out == "REJECT" else "")
    t_evals: dict[str, str] = {}
    verdict_changed = False
    for e in used:
        if e.role == "target":
            tp = _node_payload(graph.get_node(e.dst, snapshot=snapshot))
            expr = str(tp.get("constraint") or tp.get("expression") or tp.get("text") or "")
            if (ev := _eval_interval_constraint(expr, bounds[0], bounds[1])) is not None:
                t_evals[e.dst] = ev
                if want_ev and ev != want_ev:
                    verdict_changed = True
    return {"x_interval": list(bounds), "target_evals": t_evals, "verdict_changed": verdict_changed if t_evals else True}


def compute_blast_radius(
    graph: _cg.ContextGraph,
    tainted_node_id: str,
    *,
    scope: dict[str, Any] | str | None = None,
    revision_payload: dict[str, Any] | None = None,
    snapshot: str | dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Propagate taint/revision into 5 states via fixpoint traversal across derived/generated/decision edges."""
    root_node = graph.get_node(tainted_node_id, snapshot=snapshot)
    taint_scope = scope if scope is not None else _node_payload(root_node).get("scope") or {}
    all_edges = _all_edges(graph, snapshot)
    all_nodes = {n.id: n for n in _all_nodes(graph, snapshot)}
    states: dict[str, str] = {nid: "UNAFFECTED" for nid in all_nodes}
    paths: dict[str, list[str]] = {}
    record_status: dict[str, str] = {
        nid: "INTACT" for nid, nd in all_nodes.items()
        if str(_node_payload(nd).get("kind") or nd.attrs.get("kind") or "").lower() in ("raw", "observation")
    }
    if root_node is not None and str(_node_payload(root_node).get("kind") or "").lower() in ("raw", "observation"):
        record_status[root_node.id] = "INTACT"

    rev_derived: dict[str, list[_cg.Edge]] = {}
    gen_by_src: dict[str, list[_cg.Edge]] = {}
    used_by_dst: dict[str, list[_cg.Edge]] = {}
    used_by_src: dict[str, list[_cg.Edge]] = {}
    for e in all_edges:
        if e.kind == "derived_from":
            rev_derived.setdefault(e.dst, []).append(e)
        elif e.kind == "generated":
            gen_by_src.setdefault(e.src, []).append(e)
        elif e.kind == "used":
            used_by_dst.setdefault(e.dst, []).append(e)
            used_by_src.setdefault(e.src, []).append(e)

    # Iterative fixpoint taint propagation across entities, activities, and generated outputs
    tainted_entities: dict[str, tuple[str, list[str]]] = {tainted_node_id: ("yes", [tainted_node_id])}
    queue: deque[str] = deque([tainted_node_id])
    affected_assessments: set[str] = set()
    recomputed: dict[str, Any] = {}

    _ov_rank = {"no": 0, "unknown": 1, "yes": 2}

    def _enqueue(nid: str, ov: str, path: list[str]) -> None:
        prev = tainted_entities.get(nid)
        if prev is None or _ov_rank.get(ov, 0) > _ov_rank.get(prev[0], 0):
            tainted_entities[nid] = (ov, path)
            queue.append(nid)

    while queue:
        cur = queue.popleft()
        cur_ov, cur_path = tainted_entities[cur]
        for e in rev_derived.get(cur, ()):
            if e.role in _NON_CAUSAL_ROLES:
                continue
            ov = _cs.scope_overlap(taint_scope, e.scope or _node_payload(all_nodes.get(e.src)).get("scope") or {})
            if ov != "no":
                _enqueue(e.src, "unknown" if (cur_ov == "unknown" or ov == "unknown") else "yes", cur_path + [e.src])
        for e in gen_by_src.get(cur, ()):
            if e.role in _NON_CAUSAL_ROLES:
                continue
            ov = _cs.scope_overlap(taint_scope, e.scope or _node_payload(all_nodes.get(e.dst)).get("scope") or {})
            if ov != "no":
                _enqueue(e.dst, "unknown" if (cur_ov == "unknown" or ov == "unknown") else "yes", cur_path + [e.dst])
        for e in used_by_dst.get(cur, ()):
            if e.role in _NON_CAUSAL_ROLES or e.role == "target":
                continue
            a_id = e.src
            a_node = all_nodes.get(a_id)
            ov = _cs.scope_overlap(taint_scope, e.scope or _node_payload(a_node).get("scope") or {})
            if ov == "no":
                continue
            affected_assessments.add(a_id)
            eff_ov = "unknown" if (cur_ov == "unknown" or ov == "unknown") else "yes"
            rec = _try_recompute_assessment(graph, a_node, cur, revision_payload, snapshot=snapshot) if a_node else None
            if rec is not None:
                recomputed[a_id] = rec
            if e.role == "optional_evidence" or eff_ov == "unknown":
                st = "DEGRADED"
            elif revision_payload is not None and (rec is not None or e.role in _CALIBRATION_ROLES):
                st = ("INVALIDATED" if rec["verdict_changed"] else "RECOMPUTE") if rec is not None else "RECOMPUTE"
            elif revision_payload is not None and rec is None and e.role == "numerical_input":
                st = "RECOMPUTE"
            else:
                st = "INVALIDATED"
            _set_state(states, a_id, st, paths, cur_path + [a_id])
            if st != "UNAFFECTED":
                for ge in gen_by_src.get(a_id, ()):
                    if ge.role not in _NON_CAUSAL_ROLES:
                        _enqueue(ge.dst, eff_ov, cur_path + [a_id, ge.dst])

    # Disjunctive multi-path survival onto targeted Propositions
    targeted_props = {e.dst for a_id in affected_assessments for e in used_by_src.get(a_id, ()) if e.role == "target"}
    lost_or_weakened: list[str] = []
    changed_decisions: list[str] = []
    prop_summaries: dict[str, dict[str, Any]] = {}
    for pid in sorted(targeted_props):
        inc = [e for e in used_by_dst.get(pid, ()) if e.role == "target"]
        surv_pos, inv_pos, surv_neg, inv_neg, recomp_ids = [], [], [], [], []
        for e in inc:
            a_id = e.src
            a_st = states.get(a_id, "UNAFFECTED")
            out = _resolve_outcome(_node_payload(all_nodes.get(a_id)))
            rec = recomputed.get(a_id)
            if a_st == "RECOMPUTE":
                recomp_ids.append(a_id)
            elif out == "SUPPORT":
                (inv_pos if a_st == "INVALIDATED" else surv_pos).append(a_id)
            elif out == "REJECT":
                (inv_neg if a_st == "INVALIDATED" else surv_neg).append(a_id)
            if rec and rec.get("verdict_changed") and (rec.get("target_evals") or {}).get(pid) == "INCONCLUSIVE":
                if out == "REJECT" and a_id not in inv_neg:
                    inv_neg.append(a_id)
        had_support, had_reject = bool(surv_pos or inv_pos), bool(surv_neg or inv_neg)
        p_path = paths.get((inv_pos + inv_neg + recomp_ids)[0], [tainted_node_id]) if (inv_pos or inv_neg or recomp_ids) else [tainted_node_id]
        if recomp_ids and not inv_pos and not inv_neg:
            p_state = "RECOMPUTE"
        elif had_reject and not surv_neg and inv_neg and not surv_pos:
            p_state = "REOPEN_CANDIDATE"
        elif had_support and not surv_pos and inv_pos:
            p_state = "INVALIDATED"
        elif (inv_pos and surv_pos) or (inv_neg and surv_neg) or any(states.get(e.src) == "DEGRADED" for e in inc):
            p_state = "DEGRADED"
        else:
            p_state = "UNAFFECTED"
        _set_state(states, pid, p_state, paths, p_path + [pid])
        if p_state in ("INVALIDATED", "DEGRADED", "RECOMPUTE"):
            lost_or_weakened.append(pid)
        if p_state in ("INVALIDATED", "REOPEN_CANDIDATE", "RECOMPUTE"):
            changed_decisions.append(pid)
        prop_summaries[pid] = {
            "state": p_state, "surviving_support_ids": surv_pos, "invalidated_support_ids": inv_pos,
            "surviving_reject_ids": surv_neg, "invalidated_reject_ids": inv_neg, "recompute_ids": recomp_ids,
        }

    # Multi-hop fixpoint propagation across Decision chains (insertion-order independent)
    affected_decisions: set[str] = set()
    changed = True
    while changed:
        changed = False
        for e in all_edges:
            if e.kind == "used" and e.role in _DECISION_ROLES:
                src_st = states.get(e.dst, "UNAFFECTED")
                if src_st in ("INVALIDATED", "RECOMPUTE", "REOPEN_CANDIDATE", "DEGRADED"):
                    d_st = "INVALIDATED" if src_st in ("INVALIDATED", "REOPEN_CANDIDATE") else src_st
                    if _set_state(states, e.src, d_st, paths, paths.get(e.dst, [tainted_node_id]) + [e.src]):
                        affected_decisions.add(e.src)
                        changed = True
    by_state: dict[str, int] = {k: 0 for k in _STATE_SEVERITY}
    for st in states.values():
        by_state[st] = by_state.get(st, 0) + 1
    return {
        "tainted_node_id": tainted_node_id, "scope": taint_scope, "record_status": record_status,
        "node_states": states, "assessment_states": {a: states[a] for a in sorted(affected_assessments)},
        "proposition_states": prop_summaries, "paths": paths, "recomputed": recomputed,
        "counts": {
            "affected_derivations": len(affected_assessments),
            "lost_or_weakened_conclusions": len(lost_or_weakened),
            "changed_decisions": len(set(changed_decisions) | affected_decisions),
            **by_state,
        },
        "coverage": _infer_coverage(all_edges),
    }


def _est_tokens(text: str) -> int:
    return max(1, int(math.ceil(len(text) / 4.0))) if text else 0


def build_active_context(
    graph: _cg.ContextGraph,
    *,
    snapshot: str | dict[str, Any] | None = None,
    goal_id: str = "",
    max_tokens: int = 1000,
) -> dict[str, Any]:
    """Build `<1k`-token active context pack; fail closed on `<=0` budget, header overflow, or any omission."""
    snap_id = snapshot["snapshot_id"] if isinstance(snapshot, dict) else str(snapshot or "head")
    nodes = _all_nodes(graph, snapshot)
    edges = _all_edges(graph, snapshot)
    assess_ids = sorted({e.src for e in edges if e.kind == "used" and e.role in ("target", "assumption", "evidence", "confirmation")})
    asm_usage: dict[str, int] = {}
    for e in edges:
        if e.kind == "used" and e.role == "assumption":
            asm_usage[e.dst] = asm_usage.get(e.dst, 0) + 1

    candidates: list[tuple[int, str, dict[str, Any]]] = []
    blocking_conflicts = 0
    for aid in assess_ids:
        dq = evaluate_duhem_quine(graph, aid, snapshot=snapshot)
        a_pl = _node_payload(graph.get_node(aid, snapshot=snapshot))
        st_lens = _cs.evaluate_statistical_lens(graph, aid, snapshot=snapshot) if isinstance(a_pl.get("observations"), list) else None
        if dq["status"] == "CONFLICTED":
            blocking_conflicts += 1
            candidates.append((0, aid, {"bucket": "CONFLICTED", "id": aid, "summary": dq["label"]}))
        elif st_lens is not None and not st_lens["premise_eligible"]:
            if st_lens["fragile"] or not st_lens["selection_clean"]:
                blocking_conflicts += 1
            candidates.append((1, aid, {
                "bucket": "HIGH_BLAST_FRAGILE", "id": aid,
                "summary": f"premise_eligible=False reasons={','.join(st_lens['reasons'][:3])}",
            }))
        elif dq["status"] == "REFUTED_MODULO":
            candidates.append((1, aid, {"bucket": "HIGH_BLAST_FRAGILE", "id": aid, "summary": dq["label"]}))
        if not dq["assumptions_reviewed"]:
            candidates.append((3, aid, {"bucket": "SCOPE_GAP", "id": aid, "summary": "assumptions_reviewed=false"}))
        elif a_pl.get("scope") in (None, "", {}):
            candidates.append((3, aid, {"bucket": "SCOPE_GAP", "id": aid, "summary": "missing_scope"}))

    for nd in nodes:
        st = _prop_status(nd)
        if st in ("reopen_candidate", "unknown") or (nd.id in asm_usage and st not in _VERIFIED_STATUSES):
            bucket = "HIGH_BLAST_FRAGILE" if asm_usage.get(nd.id, 0) >= 2 else "UNKNOWN_PIVOT"
            prio = 1 if bucket == "HIGH_BLAST_FRAGILE" else 2
            lbl = _node_payload(nd).get("text") or _node_payload(nd).get("statement") or nd.logical_id or nd.id[:12]
            candidates.append((prio, nd.id, {"bucket": bucket, "id": nd.id, "blast": asm_usage.get(nd.id, 0), "summary": str(lbl)[:100]}))

    candidates.sort(key=lambda t: (t[0], -int(t[2].get("blast") or 0), t[1]))
    header = f"snapshot={snap_id} goal={goal_id or 'none'} nodes={len(nodes)} edges={len(edges)}\n"
    header_tok = _est_tokens(header)
    selected: list[dict[str, Any]] = []
    selected_idx: set[int] = set()
    lines = [header.rstrip()]
    used_tokens = header_tok
    if max_tokens > 0 and header_tok <= max_tokens:
        for idx, (_prio, _cid, item) in enumerate(candidates):
            line = f"[{item['bucket']}] {item['id'][:16]}: {item['summary']}"
            cost = _est_tokens(line + "\n")
            if used_tokens + cost <= max_tokens:
                selected.append(item)
                selected_idx.add(idx)
                lines.append(line)
                used_tokens += cost
    omitted_idx = set(range(len(candidates))) - selected_idx
    omitted = len(omitted_idx)
    incomplete = bool(max_tokens <= 0 or header_tok > max_tokens or omitted > 0)
    coverage = "incomplete" if incomplete else "complete"
    decision_allowed = not incomplete and blocking_conflicts == 0
    if incomplete:
        lines.append(f"coverage=incomplete omitted={omitted} blocking_conflicts={blocking_conflicts} decision_allowed=false")
    rendered = "\n".join(lines) + "\n"
    return {
        "snapshot_id": snap_id, "goal_id": goal_id, "max_tokens": max_tokens,
        "estimated_tokens": _est_tokens(rendered), "coverage": coverage,
        "decision_allowed": decision_allowed, "blocking_conflicts": blocking_conflicts,
        "omitted_count": omitted, "items": selected, "rendered": rendered,
    }
