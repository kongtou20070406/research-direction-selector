"""Stateless derived lenses over `rds.memory.ctx_graph`: Duhem-Quine, Blast Radius, Challenges, Programme & Active Context.

Unified indexed-SQL / fallback implementation: uses `ctx_index` + `FastLabeler` whenever
`graph.has_indexed_projection()` is True (touching only affected/relevant rows without parsing
40k `raw_json` payloads) and falls back seamlessly to scan mode on pre-index read-only DBs.
"""

from __future__ import annotations

import contextlib, importlib, json, math, re, sys, time
from collections import deque
from typing import Any, Sequence

sys.dont_write_bytecode = True

from rds.memory import ctx_graph as _cg  # noqa: E402
from rds.memory import ctx_index as _cidx  # noqa: E402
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
_AUDIT_USED_ROLES = ("target", "assumption", *_EVIDENCE_ROLES)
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
def _edge_from_row(r: Sequence[Any]) -> _cg.Edge:
    return _cg.Edge.from_dict(_cg._verify_row_hash("edges", r[0], r[-1], r[1:-1]))  # noqa: SLF001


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


def _missing_dq(aid: str) -> dict[str, Any]:
    return {
        "assessment_id": aid, "assessment_label": aid[:12], "logical_id": "", "project": "",
        "status": "UNKNOWN", "label": "UNKNOWN(MISSING_ASSESSMENT)", "outcome": "UNKNOWN", "basis": "UNKNOWN",
        "assumption_status": "UNRESOLVED", "assumptions_reviewed": False, "target_ids": [], "target_labels": {},
        "assumption_ids": [], "assumption_labels": {}, "evidence_ids": [], "verified_assumptions": [],
        "unverified_assumptions": [], "contradicted_assumptions": [], "suspect_set": [],
        "reasons": [f"ASSESSMENT_NOT_FOUND:{aid}"],
    }


def evaluate_duhem_quine(
    graph: _cg.ContextGraph,
    assessment_node_id: str,
    *,
    snapshot: str | dict[str, Any] | None = None,
    _ctx: tuple[dict[str, _cg.Node], dict[str, list[str]], dict[str, bool]] | None = None,
    _fast: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Evaluate Duhem-Quine attribution with strict bool `assumptions_reviewed`, `UNLINKED_STUB` & stat separation."""
    use_idx = (_fast is not None) or (_ctx is None and graph.has_indexed_projection())
    if use_idx:
        f = _fast or {}
        lbl: _clb.FastLabeler = f.get("labeler") or _clb.FastLabeler(graph, snapshot=snapshot)
        n_cut, e_cut = lbl.n_cut, lbl.e_cut
        cm = contextlib.nullcontext(f["conn"]) if f.get("conn") is not None else graph._conn_ctx()  # noqa: SLF001
        with cm as conn:
            mmap: dict[str, dict[str, Any]] = f["meta_map"] if "meta_map" in f else {}
            if assessment_node_id not in mmap:
                mmap.update(_cidx.fetch_meta_map(conn, [assessment_node_id], n_cut=n_cut))
            am = mmap.get(assessment_node_id)
            if am is None:
                return _missing_dq(assessment_node_id)
            if "used_by_src" in f:
                used_pairs = f["used_by_src"].get(assessment_node_id, ())
            else:
                e_sql, e_p = (" AND seq <= ?", (e_cut,)) if e_cut is not None else ("", ())
                used_pairs = [(str(r[0]), str(r[1])) for r in conn.execute(f"SELECT dst, role FROM edges WHERE src = ? AND kind = 'used'{e_sql}", (assessment_node_id, *e_p))]
            target_ids = sorted({d for d, r in used_pairs if r == "target"})
            assumption_ids = sorted({d for d, r in used_pairs if r == "assumption"})
            evidence_ids = sorted({d for d, r in used_pairs if r in _EVIDENCE_ROLES})
            desc = lbl.describe(assessment_node_id, conn=conn)
            ncache: dict[str, _cg.Node] = f["node_cache"] if "node_cache" in f else {}
            node = ncache.get(assessment_node_id) or graph.get_node(assessment_node_id, snapshot=snapshot)
            if node is None:
                return _missing_dq(assessment_node_id)
            ncache[assessment_node_id] = node
            miss_a = [aid for aid in assumption_ids if aid not in mmap]
            if miss_a:
                mmap.update(_cidx.fetch_meta_map(conn, miss_a, n_cut=n_cut))
            def _asm_info(aid: str) -> tuple[str, bool]:
                ma = mmap.get(aid)
                return (ma["status"], bool(ma["formal_verified"])) if ma is not None else ("", False)
            def _node_exists(cid: str) -> bool:
                if cid not in mmap:
                    mmap.update(_cidx.fetch_meta_map(conn, [cid], n_cut=n_cut))
                return cid in mmap
            lbl.prefetch(target_ids + assumption_ids, conn=conn)
            return _finish_duhem_quine(
                graph, node, snapshot, desc, target_ids, assumption_ids, evidence_ids, _asm_info, _node_exists,
                lambda nid: lbl.describe(nid, conn=conn)["label"],
            )
    node_map, upstream, rep_cache = _ctx if _ctx is not None else _clb.node_meta_index(graph, snapshot=snapshot)
    node = node_map.get(assessment_node_id) or graph.get_node(assessment_node_id, snapshot=snapshot)
    if node is None:
        return _missing_dq(assessment_node_id)
    used = graph.find_edges(src=node.id, kind="used", limit=None, snapshot=snapshot)
    target_ids = sorted({e.dst for e in used if e.role == "target"})
    assumption_ids = sorted({e.dst for e in used if e.role == "assumption"})
    evidence_ids = sorted({e.dst for e in used if e.role in _EVIDENCE_ROLES})
    desc = _clb.describe_node(graph, node.id, node_map=node_map, upstream=upstream, snapshot=snapshot, rep_cache=rep_cache)
    def _asm_fb(aid: str) -> tuple[str, bool]:
        a_nd = node_map.get(aid) or graph.get_node(aid, snapshot=snapshot)
        return _prop_status(a_nd), _is_formal_verified(a_nd)
    return _finish_duhem_quine(
        graph, node, snapshot, desc, target_ids, assumption_ids, evidence_ids, _asm_fb,
        lambda cid: (cid in node_map) or (graph.get_node(cid, snapshot=snapshot) is not None),
        lambda nid: _clb.describe_node(graph, nid, node_map=node_map, upstream=upstream, snapshot=snapshot, rep_cache=rep_cache)["label"],
    )


def _finish_duhem_quine(
    graph: _cg.ContextGraph, node: _cg.Node | None, snapshot: str | dict[str, Any] | None,
    desc: dict[str, Any], target_ids: list[str], assumption_ids: list[str], evidence_ids: list[str],
    asm_info_fn, exists_fn, label_fn,
) -> dict[str, Any]:
    assert node is not None
    p = _node_payload(node)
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
        st, fver = asm_info_fn(aid)
        if st in _CONTRADICTED_STATUSES: contradicted.append(aid)
        elif st in _VERIFIED_STATUSES or fver: verified.append(aid)
        else: unverified.append(aid)
    if not assumptions_reviewed:
        reasons.append("ASSUMPTIONS_NOT_REVIEWED")
    asm_status = "CONTRADICTED" if contradicted else ("UNRESOLVED" if (unverified or not assumptions_reviewed) else "VERIFIED_IN_SCOPE")
    raw_conflict = p.get("conflict_set")
    resolved_conflict = [cid for raw_c in raw_conflict if (cid := str(raw_c or "").strip()) and exists_fn(cid)] if (not desc["untrusted"] and isinstance(raw_conflict, list)) else []
    if not target_ids and not assumption_ids and outcome != "INCONCLUSIVE":
        status, label = "UNLINKED_STUB", "UNLINKED_STUB"
        reasons.append("NO_TARGET_OR_ASSUMPTION_EDGES")
    elif outcome == "CONFLICT": status, label = "CONFLICTED", "CONFLICTED"
    elif outcome == "INCONCLUSIVE": status, label = "INCONCLUSIVE", "INCONCLUSIVE"
    elif outcome == "REJECT":
        if contradicted: status, label = "INCONCLUSIVE", f"ASSUMPTION_CONTRADICTED({','.join(contradicted)})"
        elif basis == "DETERMINISTIC" and asm_status == "VERIFIED_IN_SCOPE": status, label = "REFUTED_UNDER_VERIFIED", f"REFUTED_UNDER_VERIFIED({','.join(verified) or 'none'})"
        elif basis == "STATISTICAL" and asm_status == "VERIFIED_IN_SCOPE":
            if not isinstance(p.get("observations"), list) or not p["observations"]:
                status, label = "INCONCLUSIVE", "STATISTICAL_EVIDENCE_MISSING"
                reasons.append("STATISTICAL_EVIDENCE_MISSING")
            else:
                st_res = _cs.evaluate_statistical_lens(graph, node.id, snapshot=snapshot)
                if st_res.get("premise_eligible"): status, label = "REJECTED_AT_LEVEL", f"REJECTED_AT_LEVEL({p.get('alpha', 'alpha')})"
                else:
                    status, label = "INCONCLUSIVE", "STATISTICAL_NOT_CERTIFIED"
                    reasons.extend(st_res.get("reasons") or ["STATISTICAL_NOT_REJECTED"])
        else:
            status, label = "REFUTED_MODULO", f"REFUTED_MODULO({','.join(unverified) if unverified else 'unreviewed_assumptions'})"
    elif outcome == "SUPPORT":
        if contradicted: status, label = "INCONCLUSIVE", f"ASSUMPTION_CONTRADICTED({','.join(contradicted)})"
        elif asm_status == "VERIFIED_IN_SCOPE": status, label = "SUPPORTED", "SUPPORTED"
        else:
            mod = ",".join(unverified) if unverified else "unreviewed_assumptions"
            status, label = "SUPPORTED", f"SUPPORTED_MODULO({mod})"
            reasons.append(f"UNVERIFIED_SUPPORT_ASSUMPTIONS:{mod}")
    else:
        status, label = "UNKNOWN", "UNKNOWN"
    if status == "UNLINKED_STUB": suspect_set: list[str] = []
    elif resolved_conflict: suspect_set = sorted(set(resolved_conflict))
    elif outcome == "REJECT": suspect_set = sorted(set(target_ids) | set(assumption_ids))
    else: suspect_set = []
    return {
        "assessment_id": node.id, "assessment_label": desc["label"], "logical_id": desc["logical_id"], "project": desc["project"],
        "status": status, "label": label, "outcome": outcome, "basis": basis, "assumption_status": asm_status,
        "assumptions_reviewed": assumptions_reviewed, "target_ids": target_ids,
        "target_labels": {tid: label_fn(tid) for tid in target_ids}, "assumption_ids": assumption_ids,
        "assumption_labels": {aid: label_fn(aid) for aid in assumption_ids}, "evidence_ids": evidence_ids,
        "verified_assumptions": verified, "unverified_assumptions": unverified, "contradicted_assumptions": contradicted,
        "suspect_set": suspect_set, "reasons": reasons,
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
    _fast: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute minimal hitting sets across failed assessments, surfacing empty conflicts explicitly."""
    use_idx = (_fast is not None) or (_ctx is None and graph.has_indexed_projection())
    f = dict(_fast) if _fast is not None else {}
    ctx = None if use_idx else (_ctx if _ctx is not None else _clb.node_meta_index(graph, snapshot=snapshot))
    cm = contextlib.nullcontext(f["conn"]) if (use_idx and f.get("conn") is not None) else (graph._conn_ctx() if use_idx else contextlib.nullcontext(None))  # noqa: SLF001
    with cm as conn:
        if use_idx:
            lbl: _clb.FastLabeler = f.get("labeler") or _clb.FastLabeler(graph, snapshot=snapshot)
            f.setdefault("conn", conn)
            f.setdefault("labeler", lbl)
            f.setdefault("meta_map", {})
        dq_cache: dict[str, dict[str, Any]] = f.get("dq_cache") or {}
        conflicts: list[frozenset[str]] = []
        empty_conflict_ids: list[str] = []
        per_assessment: list[dict[str, Any]] = []
        for aid in failed_assessment_ids:
            dq = dq_cache.get(aid) or evaluate_duhem_quine(graph, aid, snapshot=snapshot, _ctx=ctx, _fast=(f if use_idx else None))
            if dq["status"] == "UNLINKED_STUB":
                continue
            cset = frozenset(dq["suspect_set"])
            if cset: conflicts.append(cset)
            else: empty_conflict_ids.append(aid)
            per_assessment.append({"assessment_id": aid, "conflict_set": sorted(cset), "label": dq["label"]})
        if not conflicts:
            return {"conflicts": per_assessment, "hitting_sets": [], "ranked_suspects": [], "empty_conflict_ids": empty_conflict_ids, "has_empty_conflict": bool(empty_conflict_ids), "truncated": False}
        ordered = sorted(conflicts, key=lambda s: (len(s), sorted(s)))
        partials: list[frozenset[str]] = [frozenset()]
        truncated = False
        for cset in ordered:
            nxt: list[frozenset[str]] = []
            for h in partials:
                if h & cset: nxt.append(h)
                elif len(h) < max_set_size: nxt.extend(h | {elem} for elem in sorted(cset))
                else: truncated = True
            deduped: list[frozenset[str]] = []
            for cand in sorted(set(nxt), key=lambda x: (len(x), sorted(x))):
                if not any(k <= cand for k in deduped): deduped.append(cand)
            partials = deduped[: max_results * 8]
            if len(deduped) > max_results * 8: truncated = True
        mins = _minimize_sets(partials)
        if len(mins) > max_results:
            mins, truncated = mins[:max_results], True
        hit_counts: dict[str, int] = {}
        for cset in ordered:
            for elem in cset: hit_counts[elem] = hit_counts.get(elem, 0) + 1
        elems = list(hit_counts)
        if use_idx:
            lbl.prefetch(elems, conn=conn)
            mmap = f["meta_map"]
            if miss := [e for e in elems if e not in mmap]:
                mmap.update(_cidx.fetch_meta_map(conn, miss, n_cut=lbl.n_cut))
            asm_dsts = f["asm_dsts"] if "asm_dsts" in f else _cidx.fetch_asm_dsts_subset(conn, elems, e_cut=lbl.e_cut)
        ranked = []
        for elem, cnt in sorted(hit_counts.items(), key=lambda kv: (-kv[1], kv[0])):
            if use_idx:
                d_el = lbl.describe(elem, conn=conn)
                st_el = (mmap.get(elem) or {}).get("status") or "unknown"
                is_asm = elem in asm_dsts
            else:
                assert ctx is not None
                d_el = _clb.describe_node(graph, elem, node_map=ctx[0], upstream=ctx[1], snapshot=snapshot, rep_cache=ctx[2])
                st_el = _prop_status(ctx[0].get(elem) or graph.get_node(elem, snapshot=snapshot)) or "unknown"
                is_asm = bool(graph.find_edges(dst=elem, kind="used", role="assumption", limit=None, snapshot=snapshot))
            ranked.append({
                "node_id": elem, "label": d_el["label"], "logical_id": d_el["logical_id"], "project": d_el["project"],
                "conflict_count": cnt, "status": st_el, "role_hint": "assumption" if is_asm else "target_or_node",
                "single_point_explains_all": (cnt == len(ordered)),
            })
        return {"conflicts": per_assessment, "hitting_sets": mins, "ranked_suspects": ranked, "empty_conflict_ids": empty_conflict_ids, "has_empty_conflict": bool(empty_conflict_ids), "truncated": truncated}


def audit_assessments(
    graph: _cg.ContextGraph, assessment_ids: Sequence[str] | None = None, *, snapshot: str | dict[str, Any] | None = None, max_set_size: int = 4,
) -> tuple[list[dict[str, Any]], dict[str, Any], list[str]]:
    """Batch-audit assessments via indexed SQL (zero 40k `raw_json` parse) with automatic scan fallback."""
    if graph.has_indexed_projection():
        lbl = _clb.FastLabeler(graph, snapshot=snapshot)
        with graph._conn_ctx() as conn:  # noqa: SLF001
            aids = list(assessment_ids) if assessment_ids is not None else _cidx.discover_assessment_ids_sql(conn, n_cut=lbl.n_cut, e_cut=lbl.e_cut)
            used_by_src, asm_dsts = _cidx.fetch_used_edges_grouped(conn, _AUDIT_USED_ROLES, e_cut=lbl.e_cut)
            needed: set[str] = set(aids)
            for aid in aids:
                for dst, role in used_by_src.get(aid, ()):
                    if role in ("target", "assumption"):
                        needed.add(dst)
            meta_map = _cidx.fetch_meta_map(conn, list(needed), n_cut=lbl.n_cut)
            lbl.prefetch(list(needed), conn=conn)
            f_ctx = {"conn": conn, "labeler": lbl, "used_by_src": used_by_src, "meta_map": meta_map, "node_cache": graph.get_nodes_by_ids(aids, snapshot=snapshot), "asm_dsts": asm_dsts}
            all_evals = [evaluate_duhem_quine(graph, aid, snapshot=snapshot, _fast=f_ctx) for aid in aids]
            f_ctx["dq_cache"] = {e["assessment_id"]: e for e in all_evals}
            failed_ids = [e["assessment_id"] for e in all_evals if e["status"] != "UNLINKED_STUB" and (e["status"] in ("REFUTED_MODULO", "REFUTED_UNDER_VERIFIED", "CONFLICTED") or e.get("outcome") == "REJECT")]
            hitting = minimal_conflict_hitting_sets(graph, failed_ids, snapshot=snapshot, max_set_size=max_set_size, _fast=f_ctx) if failed_ids else {"conflicts": [], "hitting_sets": [], "ranked_suspects": [], "truncated": False}
            return all_evals, hitting, failed_ids
    dq_ctx = _clb.node_meta_index(graph, snapshot=snapshot)
    if assessment_ids is None:
        seen, seen_s = [], set()
        for nd in dq_ctx[0].values():
            p = _node_payload(nd)
            k_norm = str(p.get("kind") or nd.attrs.get("kind") or "").strip().lower()
            if ("assessment" in nd.tags or k_norm == "assessment") and nd.id not in seen_s:
                seen_s.add(nd.id); seen.append(nd.id)
        for e in graph.find_edges(kind="used", role="target", snapshot=snapshot):
            if e.src not in seen_s: seen_s.add(e.src); seen.append(e.src)
        aids = seen
    else:
        aids = list(assessment_ids)
    all_evals = [evaluate_duhem_quine(graph, aid, snapshot=snapshot, _ctx=dq_ctx) for aid in aids]
    failed_ids = [e["assessment_id"] for e in all_evals if e["status"] != "UNLINKED_STUB" and (e["status"] in ("REFUTED_MODULO", "REFUTED_UNDER_VERIFIED", "CONFLICTED") or e.get("outcome") == "REJECT")]
    hitting = minimal_conflict_hitting_sets(graph, failed_ids, snapshot=snapshot, max_set_size=max_set_size, _ctx=dq_ctx) if failed_ids else {"conflicts": [], "hitting_sets": [], "ranked_suspects": [], "truncated": False}
    return all_evals, hitting, failed_ids


def _set_state(states: dict[str, str], nid: str, new_state: str, paths: dict[str, list[str]], path: list[str]) -> bool:
    if _STATE_SEVERITY[new_state] > _STATE_SEVERITY.get(states.get(nid, "UNAFFECTED"), 0):
        states[nid], paths[nid] = new_state, list(path)
        return True
    return False


def _try_recompute_assessment(
    graph: _cg.ContextGraph, assess_node: _cg.Node, tainted_id: str, revision_payload: dict[str, Any] | None,
    *, snapshot: str | dict[str, Any] | None, node_cache: dict[str, _cg.Node] | None = None,
) -> dict[str, Any] | None:
    if not isinstance(revision_payload, dict): return None
    rev_int = revision_payload.get("interval") or revision_payload.get("gain_interval")
    if not (isinstance(rev_int, (list, tuple)) and len(rev_int) == 2): return None
    g_lo, g_hi = float(rev_int[0]), float(rev_int[1])
    used = graph.find_edges(src=assess_node.id, kind="used", limit=None, snapshot=snapshot)
    if node_cache is not None and (miss := [e.dst for e in used if e.dst not in node_cache]):
        node_cache.update(graph.get_nodes_by_ids(miss, snapshot=snapshot))
    reading: float | None = None
    err_bound = float(revision_payload.get("error_bound", 0.0))
    for e in used:
        p = _node_payload((node_cache.get(e.dst) if node_cache is not None else None) or graph.get_node(e.dst, snapshot=snapshot))
        if e.role in _EVIDENCE_ROLES and isinstance(p.get("value"), (int, float)) and not isinstance(p.get("value"), bool):
            reading = float(p["value"])
        if e.role == "assumption" and e.dst != tainted_id and isinstance(p.get("error_bound"), (int, float)):
            err_bound = max(err_bound, float(p["error_bound"]))
    if reading is None or (bounds := _recompute_linear_bound(reading, err_bound, g_lo, g_hi)) is None:
        return None
    orig_out = _resolve_outcome(_node_payload(assess_node))
    want_ev = "SUPPORTED" if orig_out == "SUPPORT" else ("REJECTED" if orig_out == "REJECT" else "")
    t_evals: dict[str, str] = {}
    verdict_changed = False
    for e in used:
        if e.role == "target":
            tp = _node_payload((node_cache.get(e.dst) if node_cache is not None else None) or graph.get_node(e.dst, snapshot=snapshot))
            if (ev := _eval_interval_constraint(str(tp.get("constraint") or tp.get("expression") or tp.get("text") or ""), bounds[0], bounds[1])) is not None:
                t_evals[e.dst] = ev
                if want_ev and ev != want_ev: verdict_changed = True
    return {"x_interval": list(bounds), "target_evals": t_evals, "verdict_changed": verdict_changed if t_evals else True}


def compute_blast_radius(
    graph: _cg.ContextGraph, tainted_node_id: str, *, scope: dict[str, Any] | str | None = None,
    revision_payload: dict[str, Any] | None = None, snapshot: str | dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Propagate taint/revision into 5 states via fixpoint traversal (targeted SQL BFS when indexed)."""
    indexed = graph.has_indexed_projection()
    lbl = _clb.FastLabeler(graph, snapshot=snapshot) if indexed else None
    cm = graph._conn_ctx() if indexed else contextlib.nullcontext(None)  # noqa: SLF001
    with cm as conn:
        if indexed:
            assert lbl is not None
            n_cut, e_cut = lbl.n_cut, lbl.e_cut
            edge_cols = _cg._idx_sql("edges")  # noqa: SLF001
            id_kinds = _cidx.fetch_all_id_kind(conn, n_cut=n_cut)
            states: dict[str, str] = {nid: "UNAFFECTED" for nid, _ in id_kinds}
            record_status: dict[str, str] = {nid: "INTACT" for nid, k in id_kinds if k in ("raw", "observation")}
            node_cache: dict[str, _cg.Node] = graph.get_nodes_by_ids([tainted_node_id], snapshot=snapshot)
            root_node = node_cache.get(tainted_node_id)
            gen_cache: dict[str, list[_cg.Edge]] = {}
            def _dst_edges(cur: str) -> list[_cg.Edge]:
                es = [_edge_from_row(r) for r in _cidx.fetch_blast_dst_rows(conn, cur, edge_cols, e_cut=e_cut)]
                if miss := [e.src for e in es if e.src not in node_cache and e.role not in _NON_CAUSAL_ROLES]:
                    node_cache.update(graph.get_nodes_by_ids(miss, snapshot=snapshot))
                return es
            def _gen_edges(src_id: str) -> list[_cg.Edge]:
                if src_id not in gen_cache:
                    es = [_edge_from_row(r) for r in _cidx.fetch_blast_gen_rows(conn, src_id, edge_cols, e_cut=e_cut)]
                    if miss := [e.dst for e in es if e.dst not in node_cache and e.role not in _NON_CAUSAL_ROLES]:
                        node_cache.update(graph.get_nodes_by_ids(miss, snapshot=snapshot))
                    gen_cache[src_id] = es
                return gen_cache[src_id]
        else:
            root_node = graph.get_node(tainted_node_id, snapshot=snapshot)
            all_edges = _all_edges(graph, snapshot)
            node_cache = {n.id: n for n in _all_nodes(graph, snapshot)}
            states = {nid: "UNAFFECTED" for nid in node_cache}
            record_status = {nid: "INTACT" for nid, nd in node_cache.items() if str(_node_payload(nd).get("kind") or nd.attrs.get("kind") or "").lower() in ("raw", "observation")}
            dst_map: dict[str, list[_cg.Edge]] = {}
            gen_map: dict[str, list[_cg.Edge]] = {}
            used_src: dict[str, list[_cg.Edge]] = {}
            used_dst: dict[str, list[_cg.Edge]] = {}
            for e in all_edges:
                if e.kind in ("derived_from", "used"): dst_map.setdefault(e.dst, []).append(e)
                if e.kind == "generated": gen_map.setdefault(e.src, []).append(e)
                if e.kind == "used":
                    used_src.setdefault(e.src, []).append(e)
                    used_dst.setdefault(e.dst, []).append(e)
            _dst_edges = lambda cur: dst_map.get(cur, [])
            _gen_edges = lambda sid: gen_map.get(sid, [])

        if root_node is not None and str(_node_payload(root_node).get("kind") or "").lower() in ("raw", "observation"):
            record_status[root_node.id] = "INTACT"
        taint_scope = scope if scope is not None else _node_payload(root_node).get("scope") or {}
        paths: dict[str, list[str]] = {}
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
            de_list = _dst_edges(cur)
            for e in de_list:
                if e.kind != "derived_from" or e.role in _NON_CAUSAL_ROLES: continue
                ov = _cs.scope_overlap(taint_scope, e.scope or _node_payload(node_cache.get(e.src)).get("scope") or {})
                if ov != "no": _enqueue(e.src, "unknown" if (cur_ov == "unknown" or ov == "unknown") else "yes", cur_path + [e.src])
            for e in _gen_edges(cur):
                if e.role in _NON_CAUSAL_ROLES: continue
                ov = _cs.scope_overlap(taint_scope, e.scope or _node_payload(node_cache.get(e.dst)).get("scope") or {})
                if ov != "no": _enqueue(e.dst, "unknown" if (cur_ov == "unknown" or ov == "unknown") else "yes", cur_path + [e.dst])
            for e in de_list:
                if e.kind != "used" or e.role in _NON_CAUSAL_ROLES or e.role == "target": continue
                a_id, a_node = e.src, node_cache.get(e.src)
                ov = _cs.scope_overlap(taint_scope, e.scope or _node_payload(a_node).get("scope") or {})
                if ov == "no": continue
                eff_ov = "unknown" if (cur_ov == "unknown" or ov == "unknown") else "yes"
                if e.role == "depends_on":
                    _set_state(states, a_id, "DEGRADED" if eff_ov == "unknown" else "INVALIDATED", paths, cur_path + [a_id])
                    _enqueue(a_id, eff_ov, cur_path + [a_id])
                    continue
                affected_assessments.add(a_id)
                rec = _try_recompute_assessment(graph, a_node, cur, revision_payload, snapshot=snapshot, node_cache=node_cache) if a_node else None
                if rec is not None: recomputed[a_id] = rec
                if e.role == "optional_evidence" or eff_ov == "unknown": st = "DEGRADED"
                elif revision_payload is not None and (rec is not None or e.role in _CALIBRATION_ROLES): st = ("INVALIDATED" if rec["verdict_changed"] else "RECOMPUTE") if rec is not None else "RECOMPUTE"
                elif revision_payload is not None and rec is None and e.role == "numerical_input": st = "RECOMPUTE"
                else: st = "INVALIDATED"
                _set_state(states, a_id, st, paths, cur_path + [a_id])
                if st != "UNAFFECTED":
                    for ge in _gen_edges(a_id):
                        if ge.role not in _NON_CAUSAL_ROLES: _enqueue(ge.dst, eff_ov, cur_path + [a_id, ge.dst])

        if indexed:
            targeted_props = _cidx.fetch_target_pairs_for_srcs(conn, list(affected_assessments), e_cut=e_cut)
            inc_by_pid = _cidx.fetch_incoming_targets_by_dst(conn, list(targeted_props), e_cut=e_cut)
            inc_meta = _cidx.fetch_meta_map(conn, list({a for v in inc_by_pid.values() for a in v}), n_cut=n_cut) if inc_by_pid else {}
            dec_pairs = _cidx.fetch_decision_pairs(conn, sorted(_DECISION_ROLES), e_cut=e_cut)
            roles = _cidx.fetch_distinct_edge_roles(conn, e_cut=e_cut)
        else:
            targeted_props = {e.dst for a_id in affected_assessments for e in used_src.get(a_id, ()) if e.role == "target"}
            inc_by_pid = {pid: [e.src for e in used_dst.get(pid, ()) if e.role == "target"] for pid in targeted_props}
            inc_meta = {}
            dec_pairs = [(e.src, e.dst) for e in all_edges if e.kind == "used" and e.role in _DECISION_ROLES]
            roles = {e.role for e in all_edges if e.role}
        lost_or_weakened, changed_decisions, prop_summaries = [], [], {}
        for pid in sorted(targeted_props):
            inc_srcs = inc_by_pid.get(pid, ())
            surv_pos, inv_pos, surv_neg, inv_neg, recomp_ids = [], [], [], [], []
            for a_id in inc_srcs:
                a_st = states.get(a_id, "UNAFFECTED")
                out = (inc_meta.get(a_id) or {}).get("outcome") if indexed else _resolve_outcome(_node_payload(node_cache.get(a_id)))
                if not out: out = _resolve_outcome(_node_payload(node_cache.get(a_id) or graph.get_node(a_id, snapshot=snapshot)))
                rec = recomputed.get(a_id)
                if a_st == "RECOMPUTE": recomp_ids.append(a_id)
                elif out == "SUPPORT": (inv_pos if a_st == "INVALIDATED" else surv_pos).append(a_id)
                elif out == "REJECT": (inv_neg if a_st == "INVALIDATED" else surv_neg).append(a_id)
                if rec and rec.get("verdict_changed") and (rec.get("target_evals") or {}).get(pid) == "INCONCLUSIVE" and out == "REJECT" and a_id not in inv_neg:
                    inv_neg.append(a_id)
            had_support, had_reject = bool(surv_pos or inv_pos), bool(surv_neg or inv_neg)
            p_path = paths.get((inv_pos + inv_neg + recomp_ids)[0], [tainted_node_id]) if (inv_pos or inv_neg or recomp_ids) else [tainted_node_id]
            if recomp_ids and not inv_pos and not inv_neg: p_state = "RECOMPUTE"
            elif had_reject and not surv_neg and inv_neg and not surv_pos: p_state = "REOPEN_CANDIDATE"
            elif had_support and not surv_pos and inv_pos: p_state = "INVALIDATED"
            elif (inv_pos and surv_pos) or (inv_neg and surv_neg) or any(states.get(a_id) == "DEGRADED" for a_id in inc_srcs): p_state = "DEGRADED"
            else: p_state = "UNAFFECTED"
            _set_state(states, pid, p_state, paths, p_path + [pid])
            if p_state in ("INVALIDATED", "DEGRADED", "RECOMPUTE"): lost_or_weakened.append(pid)
            if p_state in ("INVALIDATED", "REOPEN_CANDIDATE", "RECOMPUTE"): changed_decisions.append(pid)
            prop_summaries[pid] = {"state": p_state, "surviving_support_ids": surv_pos, "invalidated_support_ids": inv_pos, "surviving_reject_ids": surv_neg, "invalidated_reject_ids": inv_neg, "recompute_ids": recomp_ids}
        affected_decisions: set[str] = set()
        changed = True
        while changed:
            changed = False
            for d_src, d_dst in dec_pairs:
                src_st = states.get(d_dst, "UNAFFECTED")
                if src_st in ("INVALIDATED", "RECOMPUTE", "REOPEN_CANDIDATE", "DEGRADED"):
                    d_st = "INVALIDATED" if src_st in ("INVALIDATED", "REOPEN_CANDIDATE") else src_st
                    if _set_state(states, d_src, d_st, paths, paths.get(d_dst, [tainted_node_id]) + [d_src]):
                        affected_decisions.add(d_src); changed = True
        by_state = {k: 0 for k in _STATE_SEVERITY}
        aff_nids: list[str] = []
        for nid, st in states.items():
            by_state[st] = by_state.get(st, 0) + 1
            if st != "UNAFFECTED": aff_nids.append(nid)
        if indexed:
            assert lbl is not None
            lbl.prefetch([tainted_node_id, *aff_nids], conn=conn)
            _desc_b = lambda nid: lbl.describe(nid, conn=conn)
        else:
            up_map, rep_c = _clb.upstream_provenance_map(all_edges), {}
            _desc_b = lambda nid: _clb.describe_node(graph, nid, node_map=node_cache, upstream=up_map, snapshot=snapshot, rep_cache=rep_c)
        root_desc = _desc_b(tainted_node_id)
        node_labels = {tainted_node_id: root_desc["label"]}
        affected_nodes = []
        for nid in sorted(aff_nids, key=lambda x: (-_STATE_SEVERITY.get(states[x], 0), x)):
            nd_d = _desc_b(nid)
            node_labels[nid] = nd_d["label"]
            affected_nodes.append({"node_id": nid, "state": states[nid], "label": nd_d["label"], "logical_id": nd_d["logical_id"], "project": nd_d["project"], "path": paths.get(nid, [])})
        return {
            "tainted_node_id": tainted_node_id, "tainted_label": root_desc["label"], "tainted_logical_id": root_desc["logical_id"],
            "scope": taint_scope, "record_status": record_status, "node_states": states, "node_labels": node_labels,
            "affected_nodes": affected_nodes, "assessment_states": {a: states[a] for a in sorted(affected_assessments)},
            "proposition_states": prop_summaries, "paths": paths, "recomputed": recomputed,
            "counts": {"affected_derivations": len(affected_assessments), "lost_or_weakened_conclusions": len(lost_or_weakened), "changed_decisions": len(set(changed_decisions) | affected_decisions), **by_state},
            "coverage": {"software": "known" if (roles & {"code", "software", "commit"}) else "possible", "calibration": "known" if (roles & {"calibration", "instrument", "assumption"}) else "possible", "data_selection": "known" if (roles & {"selection", "confirmation", "evidence"}) else "possible"},
        }


def _est_tokens(text: str) -> int: return max(1, int(math.ceil(len(text) / 4.0))) if text else 0
_is_untrusted_node = _clb.is_untrusted_node
_upstream_provenance_map = _clb.upstream_provenance_map
_has_unreplicated_external_ancestor = _clb.has_unreplicated_external_ancestor
def _safe_node_summary(node: _cg.Node | None, fallback: str = "", *, untrusted: bool = False) -> str:
    return _clb.safe_node_label(node, fallback=fallback, untrusted=untrusted, max_len=100)


def _is_assessment_node(node: _cg.Node | None) -> bool:
    if node is None: return False
    p = _node_payload(node)
    kind = str(p.get("kind") or node.attrs.get("kind") or "").lower()
    if kind in ("session", "trace", "obelisk_session", "programme", "quarantine", "raw", "note"): return False
    return (kind == "assessment" or "assessment" in node.tags) or (kind == "" and any(k in p for k in ("outcome", "verdict", "basis", "observations", "mode")))


def _is_programme_node(node: _cg.Node | None) -> bool:
    if node is None: return False
    p = _node_payload(node)
    return str(p.get("kind") or node.attrs.get("kind") or "").lower() == "programme" or "programme" in node.tags


def _scope_diff_keys(scopes: Sequence[dict[str, Any]]) -> list[str]:
    if len(scopes) < 2: return []
    keys = sorted({k for sc in scopes for k in sc.keys()})
    return [k for k in keys if len({json.dumps(sc.get(k), sort_keys=True, default=str) for sc in scopes}) > 1]


def _derived_chain_depth(start_id: str, children_map: dict[str, list[str]]) -> tuple[int, list[str]]:
    state, best, stack = {}, {}, [(start_id, 0)]
    state[start_id] = 1
    while stack:
        node_id, idx = stack[-1]
        kids = children_map.get(node_id, ())
        if idx < len(kids):
            stack[-1] = (node_id, idx + 1)
            nxt = kids[idx]
            if state.get(nxt) is None: state[nxt] = 1; stack.append((nxt, 0))
        else:
            stack.pop()
            best_len, best_tail = 0, [node_id]
            for nxt in kids:
                if state.get(nxt) == 2 and nxt in best and best[nxt][0] + 1 > best_len:
                    best_len, best_tail = best[nxt][0] + 1, [node_id] + best[nxt][1]
            best[node_id], state[node_id] = (best_len, best_tail), 2
    return best.get(start_id, (0, [start_id]))


def _is_verified_confirmatory_gain(graph: _cg.ContextGraph, aid: str, snapshot: str | dict[str, Any] | None) -> bool:
    nd = graph.get_node(aid, snapshot=snapshot)
    if not _is_assessment_node(nd): return False
    p = _node_payload(nd)
    if str(p.get("mode") or "").lower() != "confirmatory" or _resolve_outcome(p) != "SUPPORT": return False
    elig = _cs.check_evidence_eligibility(graph, aid, snapshot=snapshot)
    if not elig.get("selection_clean") or elig.get("external_unreplicated") or not elig.get("confirmatory_eligible"): return False
    if isinstance(p.get("observations"), list):
        return bool(_cs.evaluate_statistical_lens(graph, aid, snapshot=snapshot).get("premise_eligible"))
    dq = evaluate_duhem_quine(graph, aid, snapshot=snapshot)
    return bool(elig.get("eligible") and dq["status"] == "SUPPORTED" and dq["assumption_status"] == "VERIFIED_IN_SCOPE")


def _has_confirmatory_gain(graph: _cg.ContextGraph, assess_ids: Sequence[str], snapshot: str | dict[str, Any] | None) -> bool:
    return any(_is_verified_confirmatory_gain(graph, aid, snapshot) for aid in assess_ids)


def generate_challenge_prompts(graph: _cg.ContextGraph, *, snapshot: str | dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Emit deterministic 0-LLM skepticism triggers across 5 topological failure patterns (indexed SQL when available)."""
    indexed = graph.has_indexed_projection()
    lbl = _clb.FastLabeler(graph, snapshot=snapshot) if indexed else None
    cm = graph._conn_ctx() if indexed else contextlib.nullcontext(None)  # noqa: SLF001
    with cm as conn:
        children_derived: dict[str, list[str]] = {}
        derived_by_src: set[str] = set()
        used_by_src: dict[str, list[tuple[str, str]]] = {}
        used_by_dst: dict[str, list[tuple[str, str]]] = {}
        asm_edges: list[tuple[str, str]] = []
        assess_set: set[str] = set()
        if indexed:
            assert lbl is not None
            edge_tuples = _cidx.fetch_edge_tuples(conn, e_cut=lbl.e_cut)
        else:
            all_nodes, all_edges = _all_nodes(graph, snapshot), _all_edges(graph, snapshot)
            node_map = {n.id: n for n in all_nodes}
            upstream_map, rep_cache = _upstream_provenance_map(all_edges), {}
            dq_ctx = (node_map, upstream_map, rep_cache)
            edge_tuples = [(e.src, e.dst, e.kind, e.role) for e in all_edges]
        for src, dst, kind, role in edge_tuples:
            if kind == "derived_from" and role != "revision":
                children_derived.setdefault(dst, []).append(src); derived_by_src.add(src)
            elif kind == "used":
                used_by_src.setdefault(src, []).append((dst, role))
                used_by_dst.setdefault(dst, []).append((src, role))
                if role in ("target", "assumption", "evidence", "confirmation"): assess_set.add(src)
                if role == "assumption": asm_edges.append((src, dst))
        assess_ids = sorted(assess_set)
        if indexed:
            assert lbl is not None
            special_rows = _cidx.fetch_challenge_special_meta(conn, n_cut=lbl.n_cut)
            meta_map = {r["id"]: r for r in special_rows}
            need = set(assess_ids) | {s for s, _ in asm_edges} | {d for _, d in asm_edges} | {d for aid in assess_ids for d, r in used_by_src.get(aid, ()) if r in ("target", "assumption")}
            if miss := [i for i in need if i not in meta_map]:
                meta_map.update(_cidx.fetch_meta_map(conn, miss, n_cut=lbl.n_cut))
            hydrate = [aid for aid in assess_ids if any(r in ("target", "assumption") for _, r in used_by_src.get(aid, ())) or (meta_map.get(aid) or {}).get("outcome") == "INCONCLUSIVE"]
            ncache = graph.get_nodes_by_ids(hydrate, snapshot=snapshot)
            f_ctx = {"conn": conn, "labeler": lbl, "used_by_src": used_by_src, "meta_map": meta_map, "node_cache": ncache}
            dq_cache = {aid: evaluate_duhem_quine(graph, aid, snapshot=snapshot, _fast=f_ctx) for aid in assess_ids}
            f_ctx["dq_cache"] = dq_cache
            _desc = lambda nid: lbl.describe(nid, conn=conn)
            _is_asm_src = lambda sid: bool((meta_map.get(sid) or {}).get("is_assessment"))
            _asm_status_fver = lambda nid: ((meta_map.get(nid) or {}).get("status") or "", bool((meta_map.get(nid) or {}).get("formal_verified")))
            _has_obs = lambda aid: bool((meta_map.get(aid) or {}).get("has_observations"))
            _reopen_drift_iter = [(r["id"], r["status"] == "reopen_candidate", bool(r["is_drift"]), bool(r["untrusted"])) for r in special_rows if r["status"] == "reopen_candidate" or r["is_drift"]]
        else:
            dq_cache = {aid: evaluate_duhem_quine(graph, aid, snapshot=snapshot, _ctx=dq_ctx) for aid in assess_ids}
            _desc = lambda nid: _clb.describe_node(graph, nid, node_map=node_map, upstream=upstream_map, snapshot=snapshot, rep_cache=rep_cache)
            _is_asm_src = lambda sid: _is_assessment_node(node_map.get(sid))
            _asm_status_fver = lambda nid: (_prop_status(node_map.get(nid)), _is_formal_verified(node_map.get(nid)))
            _has_obs = lambda aid: isinstance(_node_payload(node_map.get(aid)).get("observations"), list)
            _reopen_drift_iter = [(nd.id, _prop_status(nd) == "reopen_candidate", ("external_drift" in nd.tags) or bool(_node_payload(nd).get("drift_detected")), _is_untrusted_node(nd)) for nd in all_nodes if _prop_status(nd) == "reopen_candidate" or ("external_drift" in nd.tags) or bool(_node_payload(nd).get("drift_detected"))]
        failed_aids = [aid for aid, dq in dq_cache.items() if dq["outcome"] == "REJECT" and dq["status"] != "UNLINKED_STUB"]
        triggers: list[dict[str, Any]] = []
        def _attach_meta(trig: dict[str, Any]) -> dict[str, Any]:
            nids = trig.get("node_ids") or []
            if indexed and lbl is not None: lbl.prefetch(nids[:6], conn=conn)
            d0 = _desc(nids[0]) if nids else {"label": "", "logical_id": "", "project": ""}
            trig["label"], trig["logical_id"], trig["project"] = d0["label"], d0["logical_id"], d0["project"]
            trig["node_labels"] = {nid: _desc(nid)["label"] for nid in nids[:6]}
            return trig
        # 1. BELT_CHURN
        seen_roots: set[str] = set()
        for root_id in sorted(nid for nid in children_derived if nid not in derived_by_src) or sorted(children_derived):
            if root_id in seen_roots: continue
            depth, chain = _derived_chain_depth(root_id, children_derived)
            if depth >= 3:
                seen_roots.add(root_id)
                rel_assess = sorted({src for nid in set(chain) for src, _ in used_by_dst.get(nid, ()) if src in dq_cache})
                if not _has_confirmatory_gain(graph, rel_assess, snapshot):
                    rel_failed = [aid for aid in rel_assess if aid in failed_aids]
                    hs = minimal_conflict_hitting_sets(graph, rel_failed, snapshot=snapshot, _ctx=(None if indexed else dq_ctx), _fast=(f_ctx if indexed else None))["hitting_sets"][:3] if rel_failed else []
                    triggers.append(_attach_meta({"kind": "BELT_CHURN", "severity": "high", "node_ids": chain, "blast_count": max(len(chain) - 1, len(rel_assess)), "prompt": f"Stop stacking patches ({depth} chained revisions from {_desc(root_id)['label']} [{root_id[:12]}]); test the shared premise instead.", "evidence": {"chain_depth": depth, "hitting_sets": hs, "related_assessments": rel_assess}}))
        # 2. HIGH_BLAST_UNVERIFIED
        asm_to_assess: dict[str, set[str]] = {}
        for src, dst in asm_edges:
            if _is_asm_src(src): asm_to_assess.setdefault(dst, set()).add(src)
        for aid, users in sorted(asm_to_assess.items()):
            st, fver = _asm_status_fver(aid)
            if len(users) >= 2 and st not in _VERIFIED_STATUSES and not fver:
                triggers.append(_attach_meta({"kind": "HIGH_BLAST_UNVERIFIED", "severity": "high", "node_ids": [aid] + sorted(users), "blast_count": len(users), "prompt": f"Unverified assumption {_desc(aid)['label']} ({aid[:12]}) supports {len(users)} assessments; run a direct falsification probe.", "evidence": {"status": st or "unknown", "assessment_ids": sorted(users)}}))
        # 3. SELECTION_OR_FRAGILE
        for aid in assess_ids:
            if not _has_obs(aid): continue
            st_res = _cs.evaluate_statistical_lens(graph, aid, snapshot=snapshot)
            if not st_res.get("selection_clean") or st_res.get("fragile") is True or st_res.get("external_unreplicated"):
                tgts = sorted({d for d, r in used_by_src.get(aid, ()) if r == "target"})
                triggers.append(_attach_meta({"kind": "SELECTION_OR_FRAGILE", "severity": "high", "node_ids": [aid] + tgts, "blast_count": max(1, len(tgts)), "prompt": f"Assessment {_desc(aid)['label']} ({aid[:12]}) failed eligibility/robustness ({','.join(st_res.get('reasons', [])[:3])}); do not promote as premise.", "evidence": {"selection_clean": st_res.get("selection_clean"), "fragile": st_res.get("fragile"), "reasons": list(st_res.get("reasons") or [])}}))
        # 4. CONFLICTED_REGIME
        prop_pos, prop_neg, emitted_conflict = {}, {}, set()
        for aid, dq in dq_cache.items():
            if dq["status"] == "CONFLICTED":
                emitted_conflict.add(aid)
                triggers.append(_attach_meta({"kind": "CONFLICTED_REGIME", "severity": "high", "node_ids": [aid] + dq["target_ids"], "blast_count": max(1, len(dq["target_ids"])), "prompt": f"Assessment {_desc(aid)['label']} ({aid[:12]}) is internally conflicted; isolate the differing scope/context keys.", "evidence": {"diff_keys": [], "label": dq["label"]}}))
            elif dq["outcome"] == "SUPPORT":
                for tid in dq["target_ids"]: prop_pos.setdefault(tid, []).append(aid)
            elif dq["outcome"] == "REJECT":
                for tid in dq["target_ids"]: prop_neg.setdefault(tid, []).append(aid)
        untr_lids: set[str] | None = None
        if indexed:
            assert lbl is not None
            n_sql, n_p = (" AND seq <= ?", (lbl.n_cut,)) if lbl.n_cut is not None else ("", ())
            untr_lids = {str(r[0]) for r in conn.execute(f"SELECT DISTINCT logical_id FROM node_meta WHERE untrusted = 1 AND logical_id != ''{n_sql}", n_p)}
        for pid in sorted(set(prop_pos) & set(prop_neg)):
            if pid in emitted_conflict: continue
            involved = sorted(set(prop_pos[pid]) | set(prop_neg[pid]))
            trusted_scopes: list[dict[str, Any]] = []
            has_untrusted = _desc(pid)["untrusted"]
            for a_id in involved:
                linked_untrusted = _desc(a_id)["untrusted"] or any(_desc(d)["untrusted"] for d, _ in used_by_src.get(a_id, ()))
                if not linked_untrusted:
                    if not indexed:
                        linked_untrusted = bool(_cs.check_evidence_eligibility(graph, a_id, snapshot=snapshot).get("external_unreplicated"))
                    elif untr_lids:
                        ev_ids = [d for d, r in used_by_src.get(a_id, ()) if r in _EVIDENCE_ROLES]
                        if any((meta_map.get(x) or {}).get("logical_id") in untr_lids for x in (a_id, *ev_ids)):
                            linked_untrusted = bool(_cs.check_evidence_eligibility(graph, a_id, snapshot=snapshot).get("external_unreplicated"))
                if linked_untrusted: has_untrusted = True
                else:
                    a_nd = (ncache.get(a_id) if indexed else node_map.get(a_id)) or graph.get_node(a_id, snapshot=snapshot)
                    if isinstance(sc := _node_payload(a_nd).get("scope"), dict): trusted_scopes.append(sc)
            diff_keys = _scope_diff_keys(trusted_scopes) + (["<untrusted_scope_omitted>"] if has_untrusted else [])
            triggers.append(_attach_meta({"kind": "CONFLICTED_REGIME", "severity": "high", "node_ids": [pid] + involved, "blast_count": len(involved), "prompt": f"Proposition {_desc(pid)['label']} ({pid[:12]}) has opposing evidence; partition regime by {diff_keys or ['unrecorded_scope']}.", "evidence": {"support_ids": prop_pos[pid], "reject_ids": prop_neg[pid], "diff_keys": diff_keys}}))
        # 5. REOPEN_OR_EXTERNAL_DRIFT
        for nid, _is_reopen, is_drift, is_untr in _reopen_drift_iter:
            down = sorted({s for s, _ in used_by_dst.get(nid, ())} | set(children_derived.get(nid, ())))
            reason_lbl = "external_drift" if is_drift else "reopen_candidate"
            triggers.append(_attach_meta({"kind": "REOPEN_OR_EXTERNAL_DRIFT", "severity": "medium", "node_ids": [nid] + down, "blast_count": len(down), "prompt": f"Node {_desc(nid)['label']} ({nid[:12]}) flagged {reason_lbl}; re-evaluate {len(down)} downstream consumer(s).", "evidence": {"reason": reason_lbl, "downstream_ids": down, "untrusted_data": is_untr}}))
        sev_rank = {"high": 0, "medium": 1, "low": 2}
        triggers.sort(key=lambda t: (sev_rank.get(t["severity"], 9), -int(t["blast_count"]), t["kind"], t["node_ids"]))
        return triggers


def evaluate_programme_health(
    graph: _cg.ContextGraph, programme_node_id: str, *, snapshot: str | dict[str, Any] | None = None, _visited: frozenset[str] = frozenset(),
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
    edges, all_nodes = _all_edges(graph, snapshot), _all_nodes(graph, snapshot)
    node_map = {n.id: n for n in all_nodes}
    node_seq = {n.id: idx for idx, n in enumerate(all_nodes)}
    children_derived: dict[str, list[str]] = {}
    hard_core_ids, linked_assess, predecessor_id = set(), set(), ""
    for e in edges:
        if e.kind == "derived_from" and e.role != "revision":
            children_derived.setdefault(e.dst, []).append(e.src)
            if e.src == prog_node.id and not predecessor_id: predecessor_id = e.dst
        if e.src == prog_node.id and e.role == "hard_core": hard_core_ids.add(e.dst)
        elif e.src == prog_node.id and e.role in ("supersedes", "predecessor"): predecessor_id = e.dst
        elif e.src == prog_node.id and e.role in ("assessment", "test", "member", "belt"): linked_assess.add(e.dst)
    latest_hc: dict[str, tuple[int, str]] = {}
    bare_hc: set[str] = set()
    for hid in hard_core_ids:
        lid = (node_map[hid].logical_id or "").strip() if hid in node_map else ""
        if lid:
            seq_i = node_seq.get(hid, -1)
            if lid not in latest_hc or seq_i >= latest_hc[lid][0]: latest_hc[lid] = (seq_i, hid)
        else: bare_hc.add(hid)
    hard_core_ids = bare_hc | {hid for _, hid in latest_hc.values()}
    hc_sorted = sorted(hard_core_ids)
    for e in edges:
        if e.kind == "used" and (e.dst in hard_core_ids or e.src in linked_assess) and e.role in ("target", "assumption", "evidence", "confirmation"):
            linked_assess.add(e.src)
    assess_ids = sorted(aid for aid in linked_assess if any(e.src == aid and e.kind == "used" and e.role in ("target", "assumption", "evidence", "confirmation") for e in edges))
    belt_patch_depth = max((_derived_chain_depth(a, children_derived)[0] for a in [*hc_sorted, prog_node.id]), default=0)
    confirmed_gains, refuted_count, failed_aids, scopes = 0, 0, [], set()
    for aid in assess_ids:
        sc = _node_payload(node_map.get(aid)).get("scope")
        if sc not in (None, "", {}): scopes.add(json.dumps(sc, sort_keys=True, default=str))
        dq = evaluate_duhem_quine(graph, aid, snapshot=snapshot)
        if dq["outcome"] == "REJECT": refuted_count += 1; failed_aids.append(aid)
        elif _is_verified_confirmatory_gain(graph, aid, snapshot): confirmed_gains += 1
    core_hit_count = sum(1 for hset in minimal_conflict_hitting_sets(graph, failed_aids, snapshot=snapshot)["hitting_sets"] if set(hset) & hard_core_ids) if (failed_aids and hard_core_ids) else 0
    reasons: list[str] = []
    if not hc_sorted and not assess_ids: verdict = "UNKNOWN"; reasons.append("NO_HARD_CORE_OR_ASSESSMENTS")
    elif (confirmed_gains == 0 and (belt_patch_depth >= 2 or refuted_count >= 2 or core_hit_count >= 2)) or (refuted_count > confirmed_gains and belt_patch_depth >= 2) or (core_hit_count >= 2 and confirmed_gains <= 1):
        verdict = "DEGENERATING"; reasons.append(f"belt_depth={belt_patch_depth} refuted={refuted_count} core_hits={core_hit_count} gains={confirmed_gains}")
    elif confirmed_gains >= 1 and confirmed_gains >= refuted_count and core_hit_count == 0:
        verdict = "PROGRESSIVE"; reasons.append(f"confirmed_gains={confirmed_gains} refuted={refuted_count} core_hits=0")
    else:
        verdict = "EMERGENT"; reasons.append(f"gains={confirmed_gains} refuted={refuted_count} belt_depth={belt_patch_depth}")
    criteria: dict[str, Any] | None = None
    if predecessor_id:
        next_vis = _visited | {prog_node.id}
        if predecessor_id in next_vis:
            verdict = "UNKNOWN"; reasons.append("PROGRAMME_PREDECESSOR_CYCLE")
            criteria = {"predecessor_id": predecessor_id, "cycle_detected": True, "explains_core_failures": False, "preserves_verified_core": False, "excess_prediction": False}
        else:
            pred = evaluate_programme_health(graph, predecessor_id, snapshot=snapshot, _visited=next_vis)
            if "PROGRAMME_PREDECESSOR_CYCLE" in pred.get("reasons", ()): verdict = "UNKNOWN"; reasons.append("PROGRAMME_PREDECESSOR_CYCLE")
            pred_vc = {cid for cid in pred["hard_core_ids"] if _prop_status(node_map.get(cid)) in _VERIFIED_STATUSES or _is_formal_verified(node_map.get(cid))}
            criteria = {"predecessor_id": predecessor_id, "explains_core_failures": bool(pred["refuted_count"] > 0 and confirmed_gains >= 1 and refuted_count < pred["refuted_count"]), "preserves_verified_core": bool(pred_vc and pred_vc <= hard_core_ids), "excess_prediction": bool(confirmed_gains > pred["confirmed_gains"] or (confirmed_gains >= 1 and len(scopes) > pred["scope_breadth"]))}
    return {"programme_id": prog_node.id, "verdict": verdict, "hard_core_ids": hc_sorted, "belt_patch_depth": belt_patch_depth, "confirmed_gains": confirmed_gains, "refuted_count": refuted_count, "core_hit_count": core_hit_count, "scope_breadth": len(scopes), "new_programme_criteria": criteria, "reasons": reasons}


def build_active_context(
    graph: _cg.ContextGraph, *, snapshot: str | dict[str, Any] | None = None, goal_id: str = "", max_tokens: int = 1000,
) -> dict[str, Any]:
    """Build `<1k`-token active context pack with challenges & untrusted external isolation; fail closed."""
    snap_id = snapshot["snapshot_id"] if isinstance(snapshot, dict) else str(snapshot or "head")
    nodes, edges = _all_nodes(graph, snapshot), _all_edges(graph, snapshot)
    node_map = {n.id: n for n in nodes}
    assess_ids = sorted({e.src for e in edges if e.kind == "used" and e.role in ("target", "assumption", "evidence", "confirmation")})
    asm_usage: dict[str, int] = {}
    for e in edges:
        if e.kind == "used" and e.role == "assumption": asm_usage[e.dst] = asm_usage.get(e.dst, 0) + 1
    upstream_map, rep_cache = _upstream_provenance_map(edges), {}
    candidates: list[tuple[int, str, dict[str, Any]]] = []
    blocking_conflicts = 0
    for aid in assess_ids:
        dq = evaluate_duhem_quine(graph, aid, snapshot=snapshot)
        a_pl = _node_payload(graph.get_node(aid, snapshot=snapshot))
        st_lens = _cs.evaluate_statistical_lens(graph, aid, snapshot=snapshot) if isinstance(a_pl.get("observations"), list) else None
        if dq["status"] == "CONFLICTED":
            blocking_conflicts += 1; candidates.append((0, aid, {"bucket": "CONFLICTED", "id": aid, "summary": dq["label"]}))
        elif st_lens is not None and not st_lens["premise_eligible"]:
            if st_lens["fragile"] or not st_lens["selection_clean"] or st_lens.get("external_unreplicated"): blocking_conflicts += 1
            candidates.append((1, aid, {"bucket": "HIGH_BLAST_FRAGILE", "id": aid, "summary": f"premise_eligible=False reasons={','.join(st_lens['reasons'][:3])}"}))
        elif dq["status"] == "REFUTED_MODULO":
            candidates.append((1, aid, {"bucket": "HIGH_BLAST_FRAGILE", "id": aid, "summary": dq["label"]}))
        if not dq["assumptions_reviewed"]: candidates.append((3, aid, {"bucket": "SCOPE_GAP", "id": aid, "summary": "assumptions_reviewed=false"}))
        elif a_pl.get("scope") in (None, "", {}): candidates.append((3, aid, {"bucket": "SCOPE_GAP", "id": aid, "summary": "missing_scope"}))
    for nd in nodes:
        st = _prop_status(nd)
        if st in ("reopen_candidate", "unknown") or (nd.id in asm_usage and st not in _VERIFIED_STATUSES) or _is_untrusted_node(nd):
            bucket = "HIGH_BLAST_FRAGILE" if asm_usage.get(nd.id, 0) >= 2 else "UNKNOWN_PIVOT"
            is_untrusted = _is_untrusted_node(nd) or _has_unreplicated_external_ancestor(graph, nd.id, node_map, upstream_map, snapshot=snapshot, rep_cache=rep_cache)
            item_d: dict[str, Any] = {"bucket": bucket, "id": nd.id, "blast": asm_usage.get(nd.id, 0), "summary": _safe_node_summary(nd, untrusted=is_untrusted)}
            if is_untrusted: item_d.update({"untrusted_data": True, "external_claim": True})
            candidates.append((1 if bucket == "HIGH_BLAST_FRAGILE" else 2, nd.id, item_d))
    all_challenges = generate_challenge_prompts(graph, snapshot=snapshot)
    candidates.sort(key=lambda t: (t[0], -int(t[2].get("blast") or 0), t[1]))
    header = f"snapshot={snap_id} goal={goal_id or 'none'} nodes={len(nodes)} edges={len(edges)}\n"
    header_tok, selected, selected_idx, selected_challenges, lines, used_tokens = _est_tokens(header), [], set(), [], [header.rstrip()], _est_tokens(header)
    if max_tokens > 0 and header_tok <= max_tokens:
        for idx, (_prio, _cid, item) in enumerate(candidates):
            line = f"[{item['bucket']}] {item['id'][:16]}: {item['summary']}"
            if used_tokens + (cost := _est_tokens(line + "\n")) <= max_tokens:
                selected.append(item); selected_idx.add(idx); lines.append(line); used_tokens += cost
        for ch in all_challenges:
            cline = f"[CHALLENGE:{ch['kind']}] {ch['prompt']}"
            if used_tokens + (cost := _est_tokens(cline + "\n")) <= max_tokens:
                selected_challenges.append(ch); lines.append(cline); used_tokens += cost
    omitted = (len(candidates) - len(selected_idx)) + (len(all_challenges) - len(selected_challenges))
    incomplete = bool(max_tokens <= 0 or header_tok > max_tokens or omitted > 0)
    if incomplete: lines.append(f"coverage=incomplete omitted={omitted} blocking_conflicts={blocking_conflicts} decision_allowed=false")
    rendered = "\n".join(lines) + "\n"
    return {"snapshot_id": snap_id, "goal_id": goal_id, "max_tokens": max_tokens, "estimated_tokens": _est_tokens(rendered), "coverage": "incomplete" if incomplete else "complete", "decision_allowed": (not incomplete and blocking_conflicts == 0), "blocking_conflicts": blocking_conflicts, "omitted_count": omitted, "items": selected, "challenges": selected_challenges, "rendered": rendered}


def compile_working_context_pack(
    graph: _cg.ContextGraph, *, task: str = "", budget: int = 450, snapshot: str | dict[str, Any] | None = None
) -> dict[str, Any]:
    """0-LLM `<30ms` 2-hop indexed task-scoped subgraph compiler emitting 4 compact `rds.ctx_line.v1` sections."""
    _cline = importlib.import_module("rds.memory.ctx_line")
    t0, eff_budget, task_clean = time.perf_counter(), max(1, int(budget)), " ".join(str(task or "").split())[:160]
    n_cut, e_cut = graph.snapshot_cut(snapshot)
    lbl = _clb.FastLabeler(graph, snapshot=snapshot)
    seeds: list[str] = []
    if task_clean:
        seeds.extend(nd.id for nd in graph.search_fts(task_clean, limit=12, snapshot=snapshot))
    with graph._conn_ctx() as conn:  # noqa: SLF001
        indexed = _cidx.has_current_index(conn)
        has_tms = indexed and _cidx._meta_has_tms_cols(conn)  # noqa: SLF001
        n_sql, n_p = (" AND seq <= ?", (n_cut,)) if n_cut is not None else ("", ())
        e_sql, e_p = (" AND seq <= ?", (e_cut,)) if e_cut is not None else ("", ())
        if has_tms and n_cut is None:
            seeds.extend(str(r[0]) for r in conn.execute("SELECT id FROM node_meta WHERE effective_state IN ('MISMATCH','REOPENED','TAINTED','REFUTED','DISPUTED') ORDER BY seq DESC LIMIT 4"))
        elif has_tms and n_cut is not None:
            sn_eff = _cidx.fetch_effective_states(conn, None, n_cut=n_cut, e_cut=e_cut)
            al_set = ("MISMATCH", "REOPENED", "TAINTED", "REFUTED", "DISPUTED")
            al_p = {s: i for i, s in enumerate(al_set)}
            al_ids = [nid for nid, (st, _) in sn_eff.items() if st in al_p]
            seeds.extend(sorted(al_ids, key=lambda x: (al_p[sn_eff[x][0]], x))[:4])
        if indexed:
            seeds.extend(str(r[0]) for r in conn.execute(f"SELECT id FROM node_meta WHERE kind IN ('dead','dead_end') {n_sql} ORDER BY seq DESC LIMIT 4", n_p))
            seeds.extend(str(r[0]) for r in conn.execute(f"SELECT id FROM node_meta WHERE untrusted = 0 AND (formal_verified = 1 OR status IN ('pass','passed','verified','confirmed','proved','已验证')) {n_sql} ORDER BY seq DESC LIMIT 4", n_p))
            if len(seeds) < 16:
                seeds.extend(str(r[0]) for r in conn.execute(f"SELECT id FROM node_meta WHERE (semantic_core = 1 OR kind IN ('gap','open_gap','asm','assumption','dead','dead_end','claim','run','spec')) {n_sql} ORDER BY seq DESC LIMIT 12", n_p))
        if not seeds:
            seeds.extend(str(r[0]) for r in conn.execute(f"SELECT id FROM nodes {'WHERE seq <= ?' if n_cut is not None else ''} ORDER BY seq DESC LIMIT 16", n_p))
        seen = list(dict.fromkeys(seeds))[:24]
        frontier, cand_set = list(seen), set(seen)
        for _hop in range(2):
            if not frontier or len(cand_set) >= 80:
                break
            nxt_wave: list[str] = []
            ph = ",".join("?" for _ in frontier)
            for sql in (f"SELECT dst FROM edges WHERE src IN ({ph}){e_sql} ORDER BY seq DESC LIMIT 60", f"SELECT src FROM edges WHERE dst IN ({ph}){e_sql} ORDER BY seq DESC LIMIT 60"):
                for r in conn.execute(sql, (*frontier, *e_p)):
                    nid = str(r[0])
                    if nid not in cand_set and len(cand_set) < 80:
                        cand_set.add(nid); seen.append(nid); nxt_wave.append(nid)
            frontier = nxt_wave
        meta_map = _cidx.fetch_meta_map(conn, seen, n_cut=n_cut) if indexed else {}
        eff_states = _cidx.fetch_effective_states(conn, seen, n_cut=n_cut, e_cut=e_cut)
        extra_roots = [tr for nid in seen if (tr := (eff_states.get(nid) or ("", ""))[1]) and tr not in cand_set]
        if extra_roots:
            seen.extend(dict.fromkeys(extra_roots))
            if indexed:
                meta_map.update(_cidx.fetch_meta_map(conn, extra_roots, n_cut=n_cut))
            eff_states.update(_cidx.fetch_effective_states(conn, extra_roots, n_cut=n_cut, e_cut=e_cut))
        lbl.prefetch(seen, conn=conn)
    if not indexed:
        nmap = graph.get_nodes_by_ids(seen, snapshot=snapshot)
        for idx_i, nid in enumerate(seen, 1):
            if (nd := nmap.get(nid)) is not None:
                m = _cidx.extract_node_meta(idx_i, nd.to_dict())
                meta_map[nid] = {"seq": idx_i, "id": nid, "kind": m[3], "status": m[5], "untrusted": bool(m[7]), "formal_verified": bool(m[15])}
    alert_prio = {"MISMATCH": 0, "REOPENED": 1, "TAINTED": 2, "DISPUTED": 3, "REFUTED": 4}
    ver_st = {"pass", "passed", "verified", "confirmed", "proved", "已验证"}
    open_st = {"", "open", "unknown", "unverified", "open_obligation", "unresolved", "附条件"}
    buckets: dict[str, list[tuple[int, int, str]]] = {"TAINTED/ALERTS": [], "OPEN_FRONTIER": [], "DO_NOT_REPEAT": [], "VERIFIED_EVIDENCE": []}
    sec_of: dict[str, str] = {}
    for nid in seen:
        mm = meta_map.get(nid) or {}
        kind, st, seq = str(mm.get("kind") or ""), str(mm.get("status") or "").strip().lower(), int(mm.get("seq") or 0)
        eff = (eff_states.get(nid) or ("VALID", ""))[0]
        is_dead = kind in ("dead", "dead_end") or st in ("dead", "pruned")
        is_untr = bool(mm.get("untrusted") or lbl.describe(nid, max_len=24).get("untrusted"))
        if eff in ("MISMATCH", "REOPENED", "TAINTED", "DISPUTED") or (eff == "REFUTED" and not is_dead):
            sec, key = "TAINTED/ALERTS", (alert_prio.get(eff, 5), -seq, nid)
        elif is_dead or st in ("refuted", "已证伪"):
            sec, key = "DO_NOT_REPEAT", (0, -seq, nid)
        elif not is_untr and eff == "VALID" and (st in ver_st or mm.get("formal_verified") or (kind in ("spec", "dec", "decision", "hard_core", "heuristic") and st not in open_st)):
            sec, key = "VERIFIED_EVIDENCE", (0 if (mm.get("formal_verified") or st in ver_st) else 1, -seq, nid)
        else:
            prio = 0 if (eff == "SCOPED_BOUNDARY" or kind in ("gap", "open_gap")) else (1 if kind in ("asm", "assumption") else 2)
            sec, key = "OPEN_FRONTIER", (prio, -seq, nid)
        buckets[sec].append(key); sec_of[nid] = sec
    hdr = f'// rds.ctx_line.v1 pack task="{task_clean.replace(chr(34), chr(39))}" budget={eff_budget}'
    hdr_tok = _est_tokens(hdr + "\n")
    rem_tok = max(1, eff_budget - hdr_tok) if hdr_tok < eff_budget else eff_budget
    sec_caps = (("TAINTED/ALERTS", 3), ("OPEN_FRONTIER", 3), ("DO_NOT_REPEAT", 2), ("VERIFIED_EVIDENCE", 3))
    non_empty_cnt = sum(1 for s, _ in sec_caps if buckets[s])
    sec_spec = [(s, [nid for _, _, nid in sorted(buckets[s])[: (12 if non_empty_cnt == 1 else cap)]]) for s, cap in sec_caps if buckets[s]]
    body, emitted = _cline.render_ctx_sections(graph, sec_spec, max_tokens=rem_tok, labeler=lbl, effective_states=eff_states, snapshot=snapshot)
    rendered = ((hdr + "\n" + body) if (hdr_tok < eff_budget and body) else (body or (hdr if hdr_tok <= eff_budget else ""))).rstrip()
    if rendered: rendered += "\n"
    sec_counts: dict[str, int] = {}
    for nid in emitted: s = sec_of.get(nid, "OPEN_FRONTIER"); sec_counts[s] = sec_counts.get(s, 0) + 1
    return {"schema": _cline.CTX_SCHEMA, "task": task_clean, "budget": eff_budget,
            "estimated_tokens": _est_tokens(rendered), "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "node_count": len(emitted), "sections": sec_counts, "node_ids": emitted, "rendered": rendered}
