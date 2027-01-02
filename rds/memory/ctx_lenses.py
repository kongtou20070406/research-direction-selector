"""Stateless derived lenses over `rds.memory.ctx_graph`: Duhem-Quine, Blast Radius, Challenges, Programme & Active Context."""

from __future__ import annotations

import json, math, re, sys
from collections import deque
from typing import Any, Sequence

sys.dont_write_bytecode = True

from rds.memory import ctx_graph as _cg  # noqa: E402
from rds.memory import ctx_labels as _clb  # noqa: E402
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


def _all_nodes(graph: _cg.ContextGraph, snapshot: str | dict[str, Any] | None) -> list[_cg.Node]: return graph.list_nodes(limit=None, snapshot=snapshot)
def _all_edges(graph: _cg.ContextGraph, snapshot: str | dict[str, Any] | None) -> list[_cg.Edge]: return graph.find_edges(limit=None, snapshot=snapshot)
def _node_payload(node: _cg.Node | None) -> dict[str, Any]: return node.payload if (node is not None and isinstance(node.payload, dict)) else {}
def _prop_status(node: _cg.Node | None) -> str:
    p = _node_payload(node)
    return str(p.get("status") or (node.attrs.get("status") if node is not None else "") or "").strip().lower()
def _is_formal_verified(node: _cg.Node | None) -> bool:
    formal = _node_payload(node).get("formal")
    if not isinstance(formal, dict) or str(formal.get("status") or "").lower() not in ("verified", "proved"): return False
    sc = formal.get("sorry_count")
    return isinstance(sc, int) and not isinstance(sc, bool) and sc == 0


def _eval_interval_constraint(expr: str, lo: float, hi: float) -> str | None:
    if not (m := _CONSTRAINT_RE.fullmatch(str(expr or ""))): return None
    op, c = m.group(2), float(m.group(3))
    if op == "<=": return "SUPPORTED" if hi <= c else ("REJECTED" if lo > c else "INCONCLUSIVE")
    if op == "<": return "SUPPORTED" if hi < c else ("REJECTED" if lo >= c else "INCONCLUSIVE")
    if op == ">=": return "SUPPORTED" if lo >= c else ("REJECTED" if hi < c else "INCONCLUSIVE")
    if op == ">": return "SUPPORTED" if lo > c else ("REJECTED" if hi <= c else "INCONCLUSIVE")
    return "SUPPORTED" if (lo == c and hi == c) else ("REJECTED" if (hi < c or lo > c) else "INCONCLUSIVE")

def _recompute_linear_bound(reading: float, err_bound: float, g_lo: float, g_hi: float) -> tuple[float, float] | None:
    if not (g_lo > 0.0 and g_hi >= g_lo and err_bound >= 0.0): return None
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
    _ctx: tuple[dict[str, _cg.Node], dict[str, list[str]], dict[str, bool]] | None = None,
) -> dict[str, Any]:
    """Evaluate Duhem-Quine attribution with strict bool `assumptions_reviewed`, `UNLINKED_STUB` & stat separation."""
    node_map, upstream, rep_cache = _ctx if _ctx is not None else _clb.node_meta_index(graph, snapshot=snapshot)
    node = node_map.get(assessment_node_id) or graph.get_node(assessment_node_id, snapshot=snapshot)
    if node is None:
        return {
            "assessment_id": assessment_node_id, "assessment_label": assessment_node_id[:12],
            "logical_id": "", "project": "", "status": "UNKNOWN", "label": "UNKNOWN(MISSING_ASSESSMENT)",
            "outcome": "UNKNOWN", "basis": "UNKNOWN", "assumption_status": "UNRESOLVED", "assumptions_reviewed": False,
            "target_ids": [], "target_labels": {}, "assumption_ids": [], "assumption_labels": {},
            "evidence_ids": [], "verified_assumptions": [],
            "unverified_assumptions": [], "contradicted_assumptions": [], "suspect_set": [],
            "reasons": [f"ASSESSMENT_NOT_FOUND:{assessment_node_id}"],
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
        a_nd = node_map.get(aid) or graph.get_node(aid, snapshot=snapshot)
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
    desc = _clb.describe_node(graph, node.id, node_map=node_map, upstream=upstream, snapshot=snapshot, rep_cache=rep_cache)
    raw_conflict = p.get("conflict_set")
    resolved_conflict: list[str] = []
    if not desc["untrusted"] and isinstance(raw_conflict, list):
        for raw_c in raw_conflict:
            cid = str(raw_c or "").strip()
            if cid and ((cid in node_map) or (graph.get_node(cid, snapshot=snapshot) is not None)):
                resolved_conflict.append(cid)

    if not target_ids and not assumption_ids and outcome != "INCONCLUSIVE":
        status, label = "UNLINKED_STUB", "UNLINKED_STUB"
        reasons.append("NO_TARGET_OR_ASSUMPTION_EDGES")
    elif outcome == "CONFLICT":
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

    if status == "UNLINKED_STUB":
        suspect_set = []
    elif resolved_conflict:
        suspect_set = sorted(set(resolved_conflict))
    elif outcome == "REJECT":
        suspect_set = sorted(set(target_ids) | set(assumption_ids))
    else:
        suspect_set = []
    tgt_lbls = {tid: _clb.describe_node(graph, tid, node_map=node_map, upstream=upstream, snapshot=snapshot, rep_cache=rep_cache)["label"] for tid in target_ids}
    asm_lbls = {aid: _clb.describe_node(graph, aid, node_map=node_map, upstream=upstream, snapshot=snapshot, rep_cache=rep_cache)["label"] for aid in assumption_ids}
    return {
        "assessment_id": node.id, "assessment_label": desc["label"], "logical_id": desc["logical_id"], "project": desc["project"],
        "status": status, "label": label, "outcome": outcome, "basis": basis,
        "assumption_status": asm_status, "assumptions_reviewed": assumptions_reviewed,
        "target_ids": target_ids, "target_labels": tgt_lbls, "assumption_ids": assumption_ids, "assumption_labels": asm_lbls,
        "evidence_ids": evidence_ids, "verified_assumptions": verified, "unverified_assumptions": unverified,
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
    _ctx: tuple[dict[str, _cg.Node], dict[str, list[str]], dict[str, bool]] | None = None,
) -> dict[str, Any]:
    """Compute minimal hitting sets across failed assessments, surfacing empty conflicts explicitly."""
    ctx = _ctx if _ctx is not None else _clb.node_meta_index(graph, snapshot=snapshot)
    node_map, upstream, rep_cache = ctx
    conflicts: list[frozenset[str]] = []
    empty_conflict_ids: list[str] = []
    per_assessment: list[dict[str, Any]] = []
    for aid in failed_assessment_ids:
        dq = evaluate_duhem_quine(graph, aid, snapshot=snapshot, _ctx=ctx)
        if dq["status"] == "UNLINKED_STUB":
            continue
        cset = frozenset(dq["suspect_set"])
        if cset:
            conflicts.append(cset)
        else:
            empty_conflict_ids.append(aid)
        per_assessment.append({"assessment_id": aid, "conflict_set": sorted(cset), "label": dq["label"]})
    if not conflicts:
        return {
            "conflicts": per_assessment, "hitting_sets": [], "ranked_suspects": [],
            "empty_conflict_ids": empty_conflict_ids, "has_empty_conflict": bool(empty_conflict_ids), "truncated": False,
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
    ranked = []
    for elem, cnt in sorted(hit_counts.items(), key=lambda kv: (-kv[1], kv[0])):
        d_el = _clb.describe_node(graph, elem, node_map=node_map, upstream=upstream, snapshot=snapshot, rep_cache=rep_cache)
        ranked.append({
            "node_id": elem, "label": d_el["label"], "logical_id": d_el["logical_id"], "project": d_el["project"],
            "conflict_count": cnt, "status": _prop_status(node_map.get(elem) or graph.get_node(elem, snapshot=snapshot)) or "unknown",
            "role_hint": "assumption" if graph.find_edges(dst=elem, kind="used", role="assumption", limit=None, snapshot=snapshot) else "target_or_node",
            "single_point_explains_all": (cnt == len(ordered)),
        })
    return {
        "conflicts": per_assessment, "hitting_sets": mins, "ranked_suspects": ranked,
        "empty_conflict_ids": empty_conflict_ids, "has_empty_conflict": bool(empty_conflict_ids), "truncated": truncated,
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
            eff_ov = "unknown" if (cur_ov == "unknown" or ov == "unknown") else "yes"
            if e.role == "depends_on":
                dep_st = "DEGRADED" if eff_ov == "unknown" else "INVALIDATED"
                _set_state(states, a_id, dep_st, paths, cur_path + [a_id])
                _enqueue(a_id, eff_ov, cur_path + [a_id])
                continue
            affected_assessments.add(a_id)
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
    up_map = _clb.upstream_provenance_map(all_edges)
    rep_cache: dict[str, bool] = {}
    root_desc = _clb.describe_node(graph, tainted_node_id, node_map=all_nodes, upstream=up_map, snapshot=snapshot, rep_cache=rep_cache)
    node_labels: dict[str, str] = {tainted_node_id: root_desc["label"]}
    affected_nodes: list[dict[str, Any]] = []
    for nid, st in sorted(states.items(), key=lambda kv: (-_STATE_SEVERITY.get(kv[1], 0), kv[0])):
        if st == "UNAFFECTED":
            continue
        nd_d = _clb.describe_node(graph, nid, node_map=all_nodes, upstream=up_map, snapshot=snapshot, rep_cache=rep_cache)
        node_labels[nid] = nd_d["label"]
        affected_nodes.append({"node_id": nid, "state": st, "label": nd_d["label"], "logical_id": nd_d["logical_id"], "project": nd_d["project"], "path": paths.get(nid, [])})
    return {
        "tainted_node_id": tainted_node_id, "tainted_label": root_desc["label"], "tainted_logical_id": root_desc["logical_id"],
        "scope": taint_scope, "record_status": record_status, "node_states": states, "node_labels": node_labels,
        "affected_nodes": affected_nodes, "assessment_states": {a: states[a] for a in sorted(affected_assessments)},
        "proposition_states": prop_summaries, "paths": paths, "recomputed": recomputed,
        "counts": {
            "affected_derivations": len(affected_assessments), "lost_or_weakened_conclusions": len(lost_or_weakened),
            "changed_decisions": len(set(changed_decisions) | affected_decisions), **by_state,
        },
        "coverage": _infer_coverage(all_edges),
    }


def _est_tokens(text: str) -> int:
    return max(1, int(math.ceil(len(text) / 4.0))) if text else 0


_is_untrusted_node = _clb.is_untrusted_node
_upstream_provenance_map = _clb.upstream_provenance_map
_has_unreplicated_external_ancestor = _clb.has_unreplicated_external_ancestor


def _safe_node_summary(node: _cg.Node | None, fallback: str = "", *, untrusted: bool = False) -> str:
    return _clb.safe_node_label(node, fallback=fallback, untrusted=untrusted, max_len=100)


def _is_assessment_node(node: _cg.Node | None) -> bool:
    if node is None:
        return False
    p = _node_payload(node)
    kind = str(p.get("kind") or node.attrs.get("kind") or "").lower()
    if kind in ("session", "trace", "obelisk_session", "programme", "quarantine", "raw", "note"):
        return False
    return (kind == "assessment" or "assessment" in node.tags) or (kind == "" and any(k in p for k in ("outcome", "verdict", "basis", "observations", "mode")))


def _is_programme_node(node: _cg.Node | None) -> bool:
    if node is None:
        return False
    p = _node_payload(node)
    return str(p.get("kind") or node.attrs.get("kind") or "").lower() == "programme" or "programme" in node.tags


def _scope_diff_keys(scopes: Sequence[dict[str, Any]]) -> list[str]:
    if len(scopes) < 2:
        return []
    keys = sorted({k for sc in scopes for k in sc.keys()})
    return [k for k in keys if len({json.dumps(sc.get(k), sort_keys=True, default=str) for sc in scopes}) > 1]


def _derived_chain_depth(start_id: str, children_map: dict[str, list[str]]) -> tuple[int, list[str]]:
    """Iterative cycle-safe longest `derived_from` chain DP (no depth cap on acyclic chains)."""
    # Iterative post-order topological DP; cycle back-edges are skipped cleanly
    state: dict[str, int] = {}  # 1=visiting, 2=done
    best: dict[str, tuple[int, list[str]]] = {}
    stack: list[tuple[str, int]] = [(start_id, 0)]
    state[start_id] = 1
    while stack:
        node_id, idx = stack[-1]
        kids = children_map.get(node_id, ())
        if idx < len(kids):
            stack[-1] = (node_id, idx + 1)
            nxt = kids[idx]
            if state.get(nxt) is None:
                state[nxt] = 1
                stack.append((nxt, 0))
        else:
            stack.pop()
            best_len, best_tail = 0, [node_id]
            for nxt in kids:
                if state.get(nxt) == 2 and nxt in best:
                    n_len, n_path = best[nxt]
                    if n_len + 1 > best_len:
                        best_len, best_tail = n_len + 1, [node_id] + n_path
            best[node_id] = (best_len, best_tail)
            state[node_id] = 2
    return best.get(start_id, (0, [start_id]))


def _is_verified_confirmatory_gain(
    graph: _cg.ContextGraph,
    aid: str,
    snapshot: str | dict[str, Any] | None,
) -> bool:
    nd = graph.get_node(aid, snapshot=snapshot)
    if not _is_assessment_node(nd):
        return False
    p = _node_payload(nd)
    if str(p.get("mode") or "").lower() != "confirmatory" or _resolve_outcome(p) != "SUPPORT":
        return False
    elig = _cs.check_evidence_eligibility(graph, aid, snapshot=snapshot)
    if not elig.get("selection_clean") or elig.get("external_unreplicated") or not elig.get("confirmatory_eligible"):
        return False
    if isinstance(p.get("observations"), list):
        return bool(_cs.evaluate_statistical_lens(graph, aid, snapshot=snapshot).get("premise_eligible"))
    dq = evaluate_duhem_quine(graph, aid, snapshot=snapshot)
    return bool(elig.get("eligible") and dq["status"] == "SUPPORTED" and dq["assumption_status"] == "VERIFIED_IN_SCOPE")


def _has_confirmatory_gain(
    graph: _cg.ContextGraph,
    assess_ids: Sequence[str],
    snapshot: str | dict[str, Any] | None,
) -> bool:
    return any(_is_verified_confirmatory_gain(graph, aid, snapshot) for aid in assess_ids)


def generate_challenge_prompts(
    graph: _cg.ContextGraph,
    *,
    snapshot: str | dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Emit deterministic 0-LLM skepticism triggers across 5 topological failure patterns."""
    nodes = _all_nodes(graph, snapshot)
    edges = _all_edges(graph, snapshot)
    node_map = {n.id: n for n in nodes}
    children_derived: dict[str, list[str]] = {}
    used_by_src: dict[str, list[_cg.Edge]] = {}
    used_by_dst: dict[str, list[_cg.Edge]] = {}
    upstream_map = _upstream_provenance_map(edges)
    derived_by_src: set[str] = set()
    for e in edges:
        if e.kind == "derived_from" and e.role != "revision":
            children_derived.setdefault(e.dst, []).append(e.src)
            derived_by_src.add(e.src)
        elif e.kind == "used":
            used_by_src.setdefault(e.src, []).append(e)
            used_by_dst.setdefault(e.dst, []).append(e)

    assess_ids = sorted({e.src for e in edges if e.kind == "used" and e.role in ("target", "assumption", "evidence", "confirmation")})
    rep_cache: dict[str, bool] = {}
    dq_ctx = (node_map, upstream_map, rep_cache)
    dq_cache = {aid: evaluate_duhem_quine(graph, aid, snapshot=snapshot, _ctx=dq_ctx) for aid in assess_ids}
    failed_aids = [aid for aid, dq in dq_cache.items() if dq["outcome"] == "REJECT" and dq["status"] != "UNLINKED_STUB"]
    triggers: list[dict[str, Any]] = []

    def _desc(nid: str) -> dict[str, Any]:
        return _clb.describe_node(graph, nid, node_map=node_map, upstream=upstream_map, snapshot=snapshot, rep_cache=rep_cache)

    def _attach_meta(trig: dict[str, Any]) -> dict[str, Any]:
        nids = trig.get("node_ids") or []
        d0 = _desc(nids[0]) if nids else {"label": "", "logical_id": "", "project": ""}
        trig["label"] = d0["label"]
        trig["logical_id"] = d0["logical_id"]
        trig["project"] = d0["project"]
        trig["node_labels"] = {nid: _desc(nid)["label"] for nid in nids[:6]}
        return trig

    # 1. BELT_CHURN: >=3 chained derived_from patch/auxiliary nodes without new confirmatory gain
    roots = sorted(nid for nid in children_derived if nid not in derived_by_src)
    seen_roots: set[str] = set()
    for root_id in roots or sorted(children_derived):
        if root_id in seen_roots:
            continue
        depth, chain = _derived_chain_depth(root_id, children_derived)
        if depth >= 3:
            seen_roots.add(root_id)
            rel_assess = sorted({e.src for nid in set(chain) for e in used_by_dst.get(nid, ()) if e.src in dq_cache})
            if not _has_confirmatory_gain(graph, rel_assess, snapshot):
                rel_failed = [aid for aid in rel_assess if aid in failed_aids]
                hs = minimal_conflict_hitting_sets(graph, rel_failed, snapshot=snapshot, _ctx=dq_ctx)["hitting_sets"][:3] if rel_failed else []
                rlbl = _desc(root_id)["label"]
                triggers.append(_attach_meta({
                    "kind": "BELT_CHURN", "severity": "high", "node_ids": chain,
                    "blast_count": max(len(chain) - 1, len(rel_assess)),
                    "prompt": f"Stop stacking patches ({depth} chained revisions from {rlbl} [{root_id[:12]}]); test the shared premise instead.",
                    "evidence": {"chain_depth": depth, "hitting_sets": hs, "related_assessments": rel_assess},
                }))

    # 2. HIGH_BLAST_UNVERIFIED: unverified proposition used as assumption by >=2 genuine assessments
    asm_to_assess: dict[str, set[str]] = {}
    for e in edges:
        if e.kind == "used" and e.role == "assumption" and _is_assessment_node(node_map.get(e.src)):
            asm_to_assess.setdefault(e.dst, set()).add(e.src)
    for aid, users in sorted(asm_to_assess.items()):
        nd = node_map.get(aid)
        if len(users) >= 2 and _prop_status(nd) not in _VERIFIED_STATUSES and not _is_formal_verified(nd):
            albl = _desc(aid)["label"]
            triggers.append(_attach_meta({
                "kind": "HIGH_BLAST_UNVERIFIED", "severity": "high", "node_ids": [aid] + sorted(users),
                "blast_count": len(users),
                "prompt": f"Unverified assumption {albl} ({aid[:12]}) supports {len(users)} assessments; run a direct falsification probe.",
                "evidence": {"status": _prop_status(nd) or "unknown", "assessment_ids": sorted(users)},
            }))

    # 3. SELECTION_OR_FRAGILE: failed selection_clean, LOO fragility, or unreplicated external claim
    for aid in assess_ids:
        a_pl = _node_payload(node_map.get(aid))
        if not isinstance(a_pl.get("observations"), list):
            continue
        st_res = _cs.evaluate_statistical_lens(graph, aid, snapshot=snapshot)
        if not st_res.get("selection_clean") or st_res.get("fragile") is True or st_res.get("external_unreplicated"):
            tgts = sorted({e.dst for e in used_by_src.get(aid, ()) if e.role == "target"})
            ev_d = {"selection_clean": st_res.get("selection_clean"), "fragile": st_res.get("fragile"), "reasons": list(st_res.get("reasons") or [])}
            albl = _desc(aid)["label"]
            triggers.append(_attach_meta({
                "kind": "SELECTION_OR_FRAGILE", "severity": "high", "node_ids": [aid] + tgts, "blast_count": max(1, len(tgts)),
                "prompt": f"Assessment {albl} ({aid[:12]}) failed eligibility/robustness ({','.join(st_res.get('reasons', [])[:3])}); do not promote as premise.",
                "evidence": ev_d,
            }))

    # 4. CONFLICTED_REGIME: explicit CONFLICT or opposing SUPPORT vs REJECT assessments on same proposition
    prop_pos: dict[str, list[str]] = {}
    prop_neg: dict[str, list[str]] = {}
    emitted_conflict: set[str] = set()
    for aid, dq in dq_cache.items():
        if dq["status"] == "CONFLICTED":
            emitted_conflict.add(aid)
            albl = _desc(aid)["label"]
            triggers.append(_attach_meta({
                "kind": "CONFLICTED_REGIME", "severity": "high", "node_ids": [aid] + dq["target_ids"],
                "blast_count": max(1, len(dq["target_ids"])),
                "prompt": f"Assessment {albl} ({aid[:12]}) is internally conflicted; isolate the differing scope/context keys.",
                "evidence": {"diff_keys": [], "label": dq["label"]},
            }))
        elif dq["outcome"] == "SUPPORT":
            for tid in dq["target_ids"]:
                prop_pos.setdefault(tid, []).append(aid)
        elif dq["outcome"] == "REJECT":
            for tid in dq["target_ids"]:
                prop_neg.setdefault(tid, []).append(aid)
    for pid in sorted(set(prop_pos) & set(prop_neg)):
        if pid in emitted_conflict:
            continue
        involved = sorted(set(prop_pos[pid]) | set(prop_neg[pid]))
        trusted_scopes: list[dict[str, Any]] = []
        has_untrusted = _is_untrusted_node(node_map.get(pid)) or _has_unreplicated_external_ancestor(
            graph, pid, node_map, upstream_map, snapshot=snapshot, rep_cache=rep_cache
        )
        for a_id in involved:
            a_nd = node_map.get(a_id)
            linked_untrusted = (
                _is_untrusted_node(a_nd) or any(_is_untrusted_node(node_map.get(ue.dst)) for ue in used_by_src.get(a_id, ()))
                or _has_unreplicated_external_ancestor(graph, a_id, node_map, upstream_map, snapshot=snapshot, rep_cache=rep_cache)
                or bool(_cs.check_evidence_eligibility(graph, a_id, snapshot=snapshot).get("external_unreplicated"))
            )
            if linked_untrusted: has_untrusted = True
            elif isinstance(sc := _node_payload(a_nd).get("scope"), dict): trusted_scopes.append(sc)
        diff_keys = _scope_diff_keys(trusted_scopes)
        if has_untrusted:
            diff_keys = diff_keys + ["<untrusted_scope_omitted>"]
        plbl = _desc(pid)["label"]
        triggers.append(_attach_meta({
            "kind": "CONFLICTED_REGIME", "severity": "high", "node_ids": [pid] + involved,
            "blast_count": len(involved),
            "prompt": f"Proposition {plbl} ({pid[:12]}) has opposing evidence; partition regime by {diff_keys or ['unrecorded_scope']}.",
            "evidence": {"support_ids": prop_pos[pid], "reject_ids": prop_neg[pid], "diff_keys": diff_keys},
        }))

    # 5. REOPEN_OR_EXTERNAL_DRIFT: REOPEN_CANDIDATE or external_drift nodes
    for nd in nodes:
        p = _node_payload(nd)
        is_reopen = _prop_status(nd) == "reopen_candidate"
        is_drift = ("external_drift" in nd.tags) or bool(p.get("drift_detected"))
        if is_reopen or is_drift:
            down = sorted({e.src for e in used_by_dst.get(nd.id, ())} | set(children_derived.get(nd.id, ())))
            reason_lbl = "external_drift" if is_drift else "reopen_candidate"
            nlbl = _desc(nd.id)["label"]
            triggers.append(_attach_meta({
                "kind": "REOPEN_OR_EXTERNAL_DRIFT", "severity": "medium", "node_ids": [nd.id] + down,
                "blast_count": len(down),
                "prompt": f"Node {nlbl} ({nd.id[:12]}) flagged {reason_lbl}; re-evaluate {len(down)} downstream consumer(s).",
                "evidence": {"reason": reason_lbl, "downstream_ids": down, "untrusted_data": _is_untrusted_node(nd)},
            }))

    sev_rank = {"high": 0, "medium": 1, "low": 2}
    triggers.sort(key=lambda t: (sev_rank.get(t["severity"], 9), -int(t["blast_count"]), t["kind"], t["node_ids"]))
    return triggers


def evaluate_programme_health(
    graph: _cg.ContextGraph,
    programme_node_id: str,
    *,
    snapshot: str | dict[str, Any] | None = None,
    _visited: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Evaluate Lakatos research-programme health (`PROGRESSIVE|DEGENERATING|EMERGENT|UNKNOWN`)."""
    def _unk(reason: str) -> dict[str, Any]:
        return {"programme_id": programme_node_id, "verdict": "UNKNOWN", "hard_core_ids": [], "belt_patch_depth": 0,
                "confirmed_gains": 0, "refuted_count": 0, "core_hit_count": 0, "scope_breadth": 0,
                "new_programme_criteria": None, "reasons": [reason]}

    if programme_node_id in _visited: return _unk("PROGRAMME_PREDECESSOR_CYCLE")
    prog_node = graph.get_node(programme_node_id, snapshot=snapshot)
    if prog_node is None: return _unk(f"PROGRAMME_NOT_FOUND:{programme_node_id}")
    if not _is_programme_node(prog_node): return _unk("NOT_A_PROGRAMME_NODE")
    edges = _all_edges(graph, snapshot)
    all_nodes = _all_nodes(graph, snapshot)
    node_map = {n.id: n for n in all_nodes}
    node_seq = {n.id: idx for idx, n in enumerate(all_nodes)}
    children_derived: dict[str, list[str]] = {}
    hard_core_ids: set[str] = set()
    linked_assess: set[str] = set()
    predecessor_id = ""
    for e in edges:
        if e.kind == "derived_from" and e.role != "revision":
            children_derived.setdefault(e.dst, []).append(e.src)
            if e.src == prog_node.id and not predecessor_id:
                predecessor_id = e.dst
        if e.src == prog_node.id and e.role == "hard_core":
            hard_core_ids.add(e.dst)
        elif e.src == prog_node.id and e.role in ("supersedes", "predecessor"):
            predecessor_id = e.dst
        elif e.src == prog_node.id and e.role in ("assessment", "test", "member", "belt"):
            linked_assess.add(e.dst)

    latest_hc: dict[str, tuple[int, str]] = {}
    bare_hc: set[str] = set()
    for hid in hard_core_ids:
        lid = (node_map[hid].logical_id or "").strip() if hid in node_map else ""
        if lid:
            seq_i = node_seq.get(hid, -1)
            if lid not in latest_hc or seq_i >= latest_hc[lid][0]:
                latest_hc[lid] = (seq_i, hid)
        else:
            bare_hc.add(hid)
    hard_core_ids = bare_hc | {hid for _, hid in latest_hc.values()}
    hc_sorted = sorted(hard_core_ids)
    # Include assessments referencing any hard_core node or linked directly to programme
    for e in edges:
        if e.kind == "used" and (e.dst in hard_core_ids or e.src in linked_assess):
            if e.role in ("target", "assumption", "evidence", "confirmation"):
                linked_assess.add(e.src)
    # Keep only actual assessment-like nodes
    assess_ids = sorted(
        aid for aid in linked_assess
        if any(e.src == aid and e.kind == "used" and e.role in ("target", "assumption", "evidence", "confirmation") for e in edges)
    )
    belt_patch_depth = 0
    for anchor in list(hc_sorted) + [prog_node.id]:
        d, _ = _derived_chain_depth(anchor, children_derived)
        belt_patch_depth = max(belt_patch_depth, d)

    confirmed_gains = 0
    refuted_count = 0
    failed_aids: list[str] = []
    scopes: set[str] = set()
    for aid in assess_ids:
        nd = node_map.get(aid)
        p = _node_payload(nd)
        sc = p.get("scope")
        if sc not in (None, "", {}):
            scopes.add(json.dumps(sc, sort_keys=True, default=str))
        dq = evaluate_duhem_quine(graph, aid, snapshot=snapshot)
        if dq["outcome"] == "REJECT":
            refuted_count += 1
            failed_aids.append(aid)
        elif _is_verified_confirmatory_gain(graph, aid, snapshot):
            confirmed_gains += 1

    core_hit_count = 0
    if failed_aids and hard_core_ids:
        hs = minimal_conflict_hitting_sets(graph, failed_aids, snapshot=snapshot)
        for hset in hs["hitting_sets"]:
            if set(hset) & hard_core_ids:
                core_hit_count += 1

    reasons: list[str] = []
    if not hc_sorted and not assess_ids:
        verdict = "UNKNOWN"
        reasons.append("NO_HARD_CORE_OR_ASSESSMENTS")
    elif (
        (confirmed_gains == 0 and (belt_patch_depth >= 2 or refuted_count >= 2 or core_hit_count >= 2))
        or (refuted_count > confirmed_gains and belt_patch_depth >= 2)
        or (core_hit_count >= 2 and confirmed_gains <= 1)
    ):
        verdict = "DEGENERATING"
        reasons.append(f"belt_depth={belt_patch_depth} refuted={refuted_count} core_hits={core_hit_count} gains={confirmed_gains}")
    elif confirmed_gains >= 1 and confirmed_gains >= refuted_count and core_hit_count == 0:
        verdict = "PROGRESSIVE"
        reasons.append(f"confirmed_gains={confirmed_gains} refuted={refuted_count} core_hits=0")
    else:
        verdict = "EMERGENT"
        reasons.append(f"gains={confirmed_gains} refuted={refuted_count} belt_depth={belt_patch_depth}")

    criteria: dict[str, Any] | None = None
    if predecessor_id:
        next_vis = _visited | {prog_node.id}
        if predecessor_id in next_vis:
            verdict = "UNKNOWN"
            reasons.append("PROGRAMME_PREDECESSOR_CYCLE")
            criteria = {
                "predecessor_id": predecessor_id, "cycle_detected": True,
                "explains_core_failures": False, "preserves_verified_core": False, "excess_prediction": False,
            }
        else:
            pred = evaluate_programme_health(graph, predecessor_id, snapshot=snapshot, _visited=next_vis)
            if "PROGRAMME_PREDECESSOR_CYCLE" in pred.get("reasons", ()):
                verdict = "UNKNOWN"
                reasons.append("PROGRAMME_PREDECESSOR_CYCLE")
            pred_verified_core = {
                cid for cid in pred["hard_core_ids"]
                if _prop_status(node_map.get(cid)) in _VERIFIED_STATUSES or _is_formal_verified(node_map.get(cid))
            }
            preserves = bool(pred_verified_core and pred_verified_core <= hard_core_ids)
            explains_fail = bool(pred["refuted_count"] > 0 and confirmed_gains >= 1 and refuted_count < pred["refuted_count"])
            excess_pred = bool(confirmed_gains > pred["confirmed_gains"] or (confirmed_gains >= 1 and len(scopes) > pred["scope_breadth"]))
            criteria = {
                "predecessor_id": predecessor_id, "explains_core_failures": explains_fail,
                "preserves_verified_core": preserves, "excess_prediction": excess_pred,
            }
    return {
        "programme_id": prog_node.id, "verdict": verdict, "hard_core_ids": hc_sorted, "belt_patch_depth": belt_patch_depth,
        "confirmed_gains": confirmed_gains, "refuted_count": refuted_count, "core_hit_count": core_hit_count,
        "scope_breadth": len(scopes), "new_programme_criteria": criteria, "reasons": reasons,
    }


def build_active_context(
    graph: _cg.ContextGraph,
    *,
    snapshot: str | dict[str, Any] | None = None,
    goal_id: str = "",
    max_tokens: int = 1000,
) -> dict[str, Any]:
    """Build `<1k`-token active context pack with challenges & untrusted external isolation; fail closed."""
    snap_id = snapshot["snapshot_id"] if isinstance(snapshot, dict) else str(snapshot or "head")
    nodes = _all_nodes(graph, snapshot)
    edges = _all_edges(graph, snapshot)
    node_map = {n.id: n for n in nodes}
    assess_ids = sorted({e.src for e in edges if e.kind == "used" and e.role in ("target", "assumption", "evidence", "confirmation")})
    asm_usage: dict[str, int] = {}
    for e in edges:
        if e.kind == "used" and e.role == "assumption": asm_usage[e.dst] = asm_usage.get(e.dst, 0) + 1
    upstream_map = _upstream_provenance_map(edges)
    rep_cache: dict[str, bool] = {}

    candidates: list[tuple[int, str, dict[str, Any]]] = []
    blocking_conflicts = 0
    for aid in assess_ids:
        dq = evaluate_duhem_quine(graph, aid, snapshot=snapshot)
        a_node = graph.get_node(aid, snapshot=snapshot)
        a_pl = _node_payload(a_node)
        st_lens = _cs.evaluate_statistical_lens(graph, aid, snapshot=snapshot) if isinstance(a_pl.get("observations"), list) else None
        if dq["status"] == "CONFLICTED":
            blocking_conflicts += 1
            candidates.append((0, aid, {"bucket": "CONFLICTED", "id": aid, "summary": dq["label"]}))
        elif st_lens is not None and not st_lens["premise_eligible"]:
            if st_lens["fragile"] or not st_lens["selection_clean"] or st_lens.get("external_unreplicated"):
                blocking_conflicts += 1
            candidates.append((1, aid, {"bucket": "HIGH_BLAST_FRAGILE", "id": aid, "summary": f"premise_eligible=False reasons={','.join(st_lens['reasons'][:3])}"}))
        elif dq["status"] == "REFUTED_MODULO":
            candidates.append((1, aid, {"bucket": "HIGH_BLAST_FRAGILE", "id": aid, "summary": dq["label"]}))
        if not dq["assumptions_reviewed"]:
            candidates.append((3, aid, {"bucket": "SCOPE_GAP", "id": aid, "summary": "assumptions_reviewed=false"}))
        elif a_pl.get("scope") in (None, "", {}):
            candidates.append((3, aid, {"bucket": "SCOPE_GAP", "id": aid, "summary": "missing_scope"}))

    for nd in nodes:
        st = _prop_status(nd)
        if st in ("reopen_candidate", "unknown") or (nd.id in asm_usage and st not in _VERIFIED_STATUSES) or _is_untrusted_node(nd):
            bucket = "HIGH_BLAST_FRAGILE" if asm_usage.get(nd.id, 0) >= 2 else "UNKNOWN_PIVOT"
            prio = 1 if bucket == "HIGH_BLAST_FRAGILE" else 2
            is_untrusted = _is_untrusted_node(nd) or _has_unreplicated_external_ancestor(
                graph, nd.id, node_map, upstream_map, snapshot=snapshot, rep_cache=rep_cache
            )
            item_d: dict[str, Any] = {"bucket": bucket, "id": nd.id, "blast": asm_usage.get(nd.id, 0), "summary": _safe_node_summary(nd, untrusted=is_untrusted)}
            if is_untrusted: item_d.update({"untrusted_data": True, "external_claim": True})
            candidates.append((prio, nd.id, item_d))

    all_challenges = generate_challenge_prompts(graph, snapshot=snapshot)
    candidates.sort(key=lambda t: (t[0], -int(t[2].get("blast") or 0), t[1]))
    header = f"snapshot={snap_id} goal={goal_id or 'none'} nodes={len(nodes)} edges={len(edges)}\n"
    header_tok = _est_tokens(header)
    selected: list[dict[str, Any]] = []
    selected_idx: set[int] = set()
    selected_challenges: list[dict[str, Any]] = []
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
        for ch in all_challenges:
            cline = f"[CHALLENGE:{ch['kind']}] {ch['prompt']}"
            cost = _est_tokens(cline + "\n")
            if used_tokens + cost <= max_tokens:
                selected_challenges.append(ch)
                lines.append(cline)
                used_tokens += cost
    omitted = (len(candidates) - len(selected_idx)) + (len(all_challenges) - len(selected_challenges))
    incomplete = bool(max_tokens <= 0 or header_tok > max_tokens or omitted > 0)
    coverage = "incomplete" if incomplete else "complete"
    decision_allowed = not incomplete and blocking_conflicts == 0
    if incomplete:
        lines.append(f"coverage=incomplete omitted={omitted} blocking_conflicts={blocking_conflicts} decision_allowed=false")
    rendered = "\n".join(lines) + "\n"
    return {"snapshot_id": snap_id, "goal_id": goal_id, "max_tokens": max_tokens,
            "estimated_tokens": _est_tokens(rendered), "coverage": coverage, "decision_allowed": decision_allowed,
            "blocking_conflicts": blocking_conflicts, "omitted_count": omitted, "items": selected,
            "challenges": selected_challenges, "rendered": rendered}
