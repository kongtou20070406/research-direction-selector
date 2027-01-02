"""Stateless derived lenses over `rds.memory.ctx_graph`: Duhem-Quine, Blast Radius, Challenges, Programme & Pack."""

from __future__ import annotations

import contextlib
import importlib
import json
import math
import re
import sys
import time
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
_is_untrusted_node = _clb.is_untrusted_node
_upstream_provenance_map = _clb.upstream_provenance_map
_has_unreplicated_external_ancestor = _clb.has_unreplicated_external_ancestor


def _all_nodes(graph: _cg.ContextGraph, snapshot: str | dict[str, Any] | None) -> list[_cg.Node]:
    return graph.list_nodes(limit=None, snapshot=snapshot)


def _all_edges(graph: _cg.ContextGraph, snapshot: str | dict[str, Any] | None) -> list[_cg.Edge]:
    return graph.find_edges(limit=None, snapshot=snapshot)


def _node_payload(node: _cg.Node | None) -> dict[str, Any]:
    return node.payload if (node is not None and isinstance(node.payload, dict)) else {}


def _prop_status(node: _cg.Node | None) -> str:
    p = _node_payload(node)
    return str(p.get("status") or (node.attrs.get("status") if node is not None else "") or "").strip().lower()


def _is_formal_verified(node: _cg.Node | None) -> bool:
    formal = _node_payload(node).get("formal")
    if not isinstance(formal, dict) or str(formal.get("status") or "").lower() not in ("verified", "proved"):
        return False
    sc = formal.get("sorry_count")
    return isinstance(sc, int) and not isinstance(sc, bool) and sc == 0


def _edge_from_row(r: Sequence[Any]) -> _cg.Edge:
    return _cg.Edge.from_dict(_cg._verify_row_hash("edges", r[0], r[-1], r[1:-1]))  # noqa: SLF001


def _est_tokens(text: str) -> int:
    return max(1, int(math.ceil(len(text) / 4.0))) if text else 0


def _safe_node_summary(node: _cg.Node | None, fallback: str = "", *, untrusted: bool = False) -> str:
    return _clb.safe_node_label(node, fallback=fallback, untrusted=untrusted, max_len=100)


def _eval_interval_constraint(expr: str, lo: float, hi: float) -> str | None:
    if not (m := _CONSTRAINT_RE.fullmatch(str(expr or ""))):
        return None
    op, c = m.group(2), float(m.group(3))
    table = {
        "<=": (hi <= c, lo > c), "<": (hi < c, lo >= c), ">=": (lo >= c, hi < c),
        ">": (lo > c, hi <= c), "==": (lo == c and hi == c, hi < c or lo > c),
    }
    sup, rej = table[op]
    return "SUPPORTED" if sup else ("REJECTED" if rej else "INCONCLUSIVE")


def _recompute_linear_bound(reading: float, err_bound: float, g_lo: float, g_hi: float) -> tuple[float, float] | None:
    if not (g_lo > 0.0 and g_hi >= g_lo and err_bound >= 0.0):
        return None
    cands = ((reading - err_bound) / g_lo, (reading - err_bound) / g_hi, (reading + err_bound) / g_lo, (reading + err_bound) / g_hi)
    return (round(min(cands), 6), round(max(cands), 6))


def _resolve_outcome(payload: dict[str, Any]) -> str:
    raw = str(payload.get("outcome") or payload.get("verdict") or "").strip().lower()
    if raw in _REJECT_OUTCOMES:
        return "REJECT"
    if raw in _SUPPORT_OUTCOMES:
        return "SUPPORT"
    if raw in _CONFLICT_OUTCOMES:
        return "CONFLICT"
    return "INCONCLUSIVE" if raw == "inconclusive" else (raw.upper() if raw else "UNKNOWN")


def _missing_dq(aid: str) -> dict[str, Any]:
    return {
        "assessment_id": aid, "assessment_label": aid[:12], "logical_id": "", "project": "",
        "status": "UNKNOWN", "label": "UNKNOWN(MISSING_ASSESSMENT)", "outcome": "UNKNOWN", "basis": "UNKNOWN",
        "assumption_status": "UNRESOLVED", "assumptions_reviewed": False, "target_ids": [], "target_labels": {},
        "assumption_ids": [], "assumption_labels": {}, "evidence_ids": [], "verified_assumptions": [],
        "unverified_assumptions": [], "contradicted_assumptions": [], "suspect_set": [], "reasons": [f"ASSESSMENT_NOT_FOUND:{aid}"],
    }


def evaluate_duhem_quine(
    graph: _cg.ContextGraph, assessment_node_id: str, *, snapshot: str | dict[str, Any] | None = None,
    _ctx: tuple[dict[str, _cg.Node], dict[str, list[str]], dict[str, bool]] | None = None, _fast: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Evaluate Duhem-Quine attribution with strict bool `assumptions_reviewed`, `UNLINKED_STUB` & stat separation."""
    if (_fast is not None) or (_ctx is None and graph.has_indexed_projection()):
        f = _fast or {}
        lbl: _clb.FastLabeler = f.get("labeler") or _clb.FastLabeler(graph, snapshot=snapshot)
        n_cut, e_cut = lbl.n_cut, lbl.e_cut
        with (contextlib.nullcontext(f["conn"]) if f.get("conn") is not None else graph._conn_ctx()) as conn:  # noqa: SLF001
            mmap: dict[str, dict[str, Any]] = f["meta_map"] if "meta_map" in f else {}
            if assessment_node_id not in mmap:
                mmap.update(_cidx.fetch_meta_map(conn, [assessment_node_id], n_cut=n_cut))
            if assessment_node_id not in mmap:
                return _missing_dq(assessment_node_id)
            if "used_by_src" in f:
                used_pairs = f["used_by_src"].get(assessment_node_id, ())
            else:
                e_sql, e_p = (" AND seq <= ?", (e_cut,)) if e_cut is not None else ("", ())
                used_pairs = [(str(r[0]), str(r[1])) for r in conn.execute(f"SELECT dst, role FROM edges WHERE src = ? AND kind = 'used'{e_sql}", (assessment_node_id, *e_p))]
            tids = sorted({d for d, r in used_pairs if r == "target"})
            aids = sorted({d for d, r in used_pairs if r == "assumption"})
            eids = sorted({d for d, r in used_pairs if r in _EVIDENCE_ROLES})
            desc = lbl.describe(assessment_node_id, conn=conn)
            ncache: dict[str, _cg.Node] = f["node_cache"] if "node_cache" in f else {}
            if (node := ncache.get(assessment_node_id) or graph.get_node(assessment_node_id, snapshot=snapshot)) is None:
                return _missing_dq(assessment_node_id)
            ncache[assessment_node_id] = node
            if miss_a := [aid for aid in aids if aid not in mmap]:
                mmap.update(_cidx.fetch_meta_map(conn, miss_a, n_cut=n_cut))
            lbl.prefetch(tids + aids, conn=conn)

            def _exists_i(cid: str) -> bool:
                if cid not in mmap:
                    mmap.update(_cidx.fetch_meta_map(conn, [cid], n_cut=n_cut))
                return cid in mmap

            def _asm_i(aid: str) -> tuple[str, bool]:
                ma = mmap.get(aid)
                return (ma["status"], bool(ma["formal_verified"])) if ma is not None else ("", False)

            return _finish_duhem_quine(
                graph, node, snapshot, desc, tids, aids, eids,
                _asm_i, _exists_i, lambda nid: lbl.describe(nid, conn=conn)["label"],
            )
    nmap, up, rep = _ctx if _ctx is not None else _clb.node_meta_index(graph, snapshot=snapshot)
    if (node := nmap.get(assessment_node_id) or graph.get_node(assessment_node_id, snapshot=snapshot)) is None:
        return _missing_dq(assessment_node_id)
    used = graph.find_edges(src=node.id, kind="used", limit=None, snapshot=snapshot)
    desc = _clb.describe_node(graph, node.id, node_map=nmap, upstream=up, snapshot=snapshot, rep_cache=rep)
    return _finish_duhem_quine(
        graph, node, snapshot, desc,
        sorted({e.dst for e in used if e.role == "target"}),
        sorted({e.dst for e in used if e.role == "assumption"}),
        sorted({e.dst for e in used if e.role in _EVIDENCE_ROLES}),
        lambda aid: (_prop_status(a_nd := nmap.get(aid) or graph.get_node(aid, snapshot=snapshot)), _is_formal_verified(a_nd)),
        lambda cid: (cid in nmap) or (graph.get_node(cid, snapshot=snapshot) is not None),
        lambda nid: _clb.describe_node(graph, nid, node_map=nmap, upstream=up, snapshot=snapshot, rep_cache=rep)["label"],
    )


def _finish_duhem_quine(
    graph: _cg.ContextGraph, node: _cg.Node, snapshot: str | dict[str, Any] | None, desc: dict[str, Any],
    tids: list[str], aids: list[str], eids: list[str], asm_info_fn, exists_fn, label_fn,
) -> dict[str, Any]:
    p = _node_payload(node)
    outcome, basis = _resolve_outcome(p), str(p.get("basis") or "UNKNOWN").strip().upper()
    if basis not in ("DETERMINISTIC", "STATISTICAL"):
        basis = "STATISTICAL" if isinstance(p.get("observations"), list) else "UNKNOWN"
    reasons: list[str] = []
    if (raw_rev := p.get("assumptions_reviewed")) is not None:
        assumptions_reviewed = raw_rev if isinstance(raw_rev, bool) else False
        if not isinstance(raw_rev, bool):
            reasons.append("INVALID_ASSUMPTIONS_REVIEWED_TYPE")
    else:
        assumptions_reviewed = bool(aids)
    verified, unverified, contradicted = [], [], []
    for aid in aids:
        st, fver = asm_info_fn(aid)
        (contradicted if st in _CONTRADICTED_STATUSES else (verified if (st in _VERIFIED_STATUSES or fver) else unverified)).append(aid)
    if not assumptions_reviewed:
        reasons.append("ASSUMPTIONS_NOT_REVIEWED")
    asm_status = "CONTRADICTED" if contradicted else ("UNRESOLVED" if (unverified or not assumptions_reviewed) else "VERIFIED_IN_SCOPE")
    raw_c = p.get("conflict_set")
    resolved_c = [cid for x in raw_c if (cid := str(x or "").strip()) and exists_fn(cid)] if (not desc["untrusted"] and isinstance(raw_c, list)) else []
    if not tids and not aids and outcome != "INCONCLUSIVE":
        status, label = "UNLINKED_STUB", "UNLINKED_STUB"
        reasons.append("NO_TARGET_OR_ASSUMPTION_EDGES")
    elif outcome in ("CONFLICT", "INCONCLUSIVE"):
        status = label = ("CONFLICTED" if outcome == "CONFLICT" else "INCONCLUSIVE")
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
            status, label = "REFUTED_MODULO", f"REFUTED_MODULO({','.join(unverified) if unverified else 'unreviewed_assumptions'})"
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
        suspect_set: list[str] = []
    elif resolved_c:
        suspect_set = sorted(set(resolved_c))
    else:
        suspect_set = sorted(set(tids) | set(aids)) if outcome == "REJECT" else []
    return {
        "assessment_id": node.id, "assessment_label": desc["label"], "logical_id": desc["logical_id"], "project": desc["project"],
        "status": status, "label": label, "outcome": outcome, "basis": basis, "assumption_status": asm_status,
        "assumptions_reviewed": assumptions_reviewed, "target_ids": tids, "target_labels": {t: label_fn(t) for t in tids},
        "assumption_ids": aids, "assumption_labels": {a: label_fn(a) for a in aids}, "evidence_ids": eids,
        "verified_assumptions": verified, "unverified_assumptions": unverified, "contradicted_assumptions": contradicted, "suspect_set": suspect_set, "reasons": reasons,
    }


def _minimize_sets(sets: list[frozenset[str]]) -> list[list[str]]:
    kept: list[frozenset[str]] = []
    for s in sorted(set(sets), key=lambda x: (len(x), sorted(x))):
        if not any(k <= s for k in kept):
            kept.append(s)
    return [sorted(s) for s in kept]


def minimal_conflict_hitting_sets(
    graph: _cg.ContextGraph, failed_assessment_ids: Sequence[str], *, snapshot: str | dict[str, Any] | None = None,
    max_set_size: int = 4, max_results: int = 32,
    _ctx: tuple[dict[str, _cg.Node], dict[str, list[str]], dict[str, bool]] | None = None, _fast: dict[str, Any] | None = None,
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
        dq_cache = f.get("dq_cache") or {}
        conflicts, empty_ids, per_assess = [], [], []
        for aid in failed_assessment_ids:
            dq = dq_cache.get(aid) or evaluate_duhem_quine(graph, aid, snapshot=snapshot, _ctx=ctx, _fast=(f if use_idx else None))
            if dq["status"] == "UNLINKED_STUB":
                continue
            cset = frozenset(dq["suspect_set"])
            (conflicts if cset else empty_ids).append(cset if cset else aid)
            per_assess.append({"assessment_id": aid, "conflict_set": sorted(cset), "label": dq["label"]})
        if not conflicts:
            return {"conflicts": per_assess, "hitting_sets": [], "ranked_suspects": [], "empty_conflict_ids": empty_ids, "has_empty_conflict": bool(empty_ids), "truncated": False}
        ordered, partials, truncated = sorted(conflicts, key=lambda s: (len(s), sorted(s))), [frozenset()], False
        for cset in ordered:
            nxt: list[frozenset[str]] = []
            for h in partials:
                if h & cset:
                    nxt.append(h)
                elif len(h) < max_set_size:
                    nxt.extend(h | {el} for el in sorted(cset))
                else:
                    truncated = True
            deduped = [frozenset(s) for s in _minimize_sets(nxt)]
            if len(deduped) > max_results * 8:
                truncated = True
            partials = deduped[: max_results * 8]
        mins = _minimize_sets(partials)
        if len(mins) > max_results:
            mins, truncated = mins[:max_results], True
        hit_counts: dict[str, int] = {}
        for cset in ordered:
            for el in cset:
                hit_counts[el] = hit_counts.get(el, 0) + 1
        elems = list(hit_counts)
        if use_idx:
            lbl.prefetch(elems, conn=conn)
            mmap = f["meta_map"]
            if miss := [e for e in elems if e not in mmap]:
                mmap.update(_cidx.fetch_meta_map(conn, miss, n_cut=lbl.n_cut))
            asm_dsts = f["asm_dsts"] if "asm_dsts" in f else _cidx.fetch_asm_dsts_subset(conn, elems, e_cut=lbl.e_cut)
        ranked = []
        for el, cnt in sorted(hit_counts.items(), key=lambda kv: (-kv[1], kv[0])):
            if use_idx:
                d_el, st_el, is_asm = lbl.describe(el, conn=conn), (mmap.get(el) or {}).get("status") or "unknown", (el in asm_dsts)
            else:
                assert ctx is not None
                d_el = _clb.describe_node(graph, el, node_map=ctx[0], upstream=ctx[1], snapshot=snapshot, rep_cache=ctx[2])
                st_el = _prop_status(ctx[0].get(el) or graph.get_node(el, snapshot=snapshot)) or "unknown"
                is_asm = bool(graph.find_edges(dst=el, kind="used", role="assumption", limit=None, snapshot=snapshot))
            ranked.append({
                "node_id": el, "label": d_el["label"], "logical_id": d_el["logical_id"], "project": d_el["project"],
                "conflict_count": cnt, "status": st_el, "role_hint": "assumption" if is_asm else "target_or_node", "single_point_explains_all": (cnt == len(ordered)),
            })
        return {
            "conflicts": per_assess, "hitting_sets": mins, "ranked_suspects": ranked,
            "empty_conflict_ids": empty_ids, "has_empty_conflict": bool(empty_ids), "truncated": truncated,
        }


def _failed_assessment_ids(all_evals: list[dict[str, Any]]) -> list[str]:
    bad = ("REFUTED_MODULO", "REFUTED_UNDER_VERIFIED", "CONFLICTED")
    return [e["assessment_id"] for e in all_evals if e["status"] != "UNLINKED_STUB" and (e["status"] in bad or e.get("outcome") == "REJECT")]


def audit_assessments(
    graph: _cg.ContextGraph, assessment_ids: Sequence[str] | None = None, *, snapshot: str | dict[str, Any] | None = None, max_set_size: int = 4,
) -> tuple[list[dict[str, Any]], dict[str, Any], list[str]]:
    """Batch-audit assessments via indexed SQL with automatic scan fallback."""
    empty_hit = {"conflicts": [], "hitting_sets": [], "ranked_suspects": [], "truncated": False}
    if graph.has_indexed_projection():
        lbl = _clb.FastLabeler(graph, snapshot=snapshot)
        with graph._conn_ctx() as conn:  # noqa: SLF001
            aids = list(assessment_ids) if assessment_ids is not None else _cidx.discover_assessment_ids_sql(conn, n_cut=lbl.n_cut, e_cut=lbl.e_cut)
            used_by_src, asm_dsts = _cidx.fetch_used_edges_grouped(conn, _AUDIT_USED_ROLES, e_cut=lbl.e_cut)
            needed = set(aids) | {d for a in aids for d, r in used_by_src.get(a, ()) if r in ("target", "assumption")}
            meta_map = _cidx.fetch_meta_map(conn, list(needed), n_cut=lbl.n_cut)
            lbl.prefetch(list(needed), conn=conn)
            f_ctx = {
                "conn": conn, "labeler": lbl, "used_by_src": used_by_src, "meta_map": meta_map,
                "node_cache": graph.get_nodes_by_ids(aids, snapshot=snapshot), "asm_dsts": asm_dsts,
            }
            all_evals = [evaluate_duhem_quine(graph, aid, snapshot=snapshot, _fast=f_ctx) for aid in aids]
            f_ctx["dq_cache"] = {e["assessment_id"]: e for e in all_evals}
            failed = _failed_assessment_ids(all_evals)
            hit = minimal_conflict_hitting_sets(graph, failed, snapshot=snapshot, max_set_size=max_set_size, _fast=f_ctx) if failed else empty_hit
            return all_evals, hit, failed
    dq_ctx = _clb.node_meta_index(graph, snapshot=snapshot)
    aids = list(assessment_ids) if assessment_ids is not None else list(dict.fromkeys([
        *(nd.id for nd in dq_ctx[0].values() if "assessment" in nd.tags or str(_node_payload(nd).get("kind") or nd.attrs.get("kind") or "").strip().lower() == "assessment"),
        *(e.src for e in graph.find_edges(kind="used", role="target", snapshot=snapshot)),
    ]))
    all_evals = [evaluate_duhem_quine(graph, aid, snapshot=snapshot, _ctx=dq_ctx) for aid in aids]
    failed = _failed_assessment_ids(all_evals)
    return all_evals, (minimal_conflict_hitting_sets(graph, failed, snapshot=snapshot, max_set_size=max_set_size, _ctx=dq_ctx) if failed else empty_hit), failed


def _set_state(states: dict[str, str], nid: str, new_state: str, paths: dict[str, list[str]], path: list[str]) -> bool:
    if _STATE_SEVERITY[new_state] > _STATE_SEVERITY.get(states.get(nid, "UNAFFECTED"), 0):
        states[nid], paths[nid] = new_state, list(path)
        return True
    return False


def _try_recompute_assessment(
    graph: _cg.ContextGraph, assess_node: _cg.Node, tainted_id: str, rev_pay: dict[str, Any] | None,
    *, snapshot: str | dict[str, Any] | None, node_cache: dict[str, _cg.Node] | None = None,
) -> dict[str, Any] | None:
    if not isinstance(rev_pay, dict):
        return None
    rev_int = rev_pay.get("interval") or rev_pay.get("gain_interval")
    if not (isinstance(rev_int, (list, tuple)) and len(rev_int) == 2):
        return None
    used = graph.find_edges(src=assess_node.id, kind="used", limit=None, snapshot=snapshot)
    if node_cache is not None and (miss := [e.dst for e in used if e.dst not in node_cache]):
        node_cache.update(graph.get_nodes_by_ids(miss, snapshot=snapshot))
    reading, err_bound = None, float(rev_pay.get("error_bound", 0.0))
    for e in used:
        p = _node_payload((node_cache.get(e.dst) if node_cache is not None else None) or graph.get_node(e.dst, snapshot=snapshot))
        if e.role in _EVIDENCE_ROLES and isinstance(p.get("value"), (int, float)) and not isinstance(p.get("value"), bool):
            reading = float(p["value"])
        if e.role == "assumption" and e.dst != tainted_id and isinstance(p.get("error_bound"), (int, float)):
            err_bound = max(err_bound, float(p["error_bound"]))
    if reading is None or (bounds := _recompute_linear_bound(reading, err_bound, float(rev_int[0]), float(rev_int[1]))) is None:
        return None
    orig_out = _resolve_outcome(_node_payload(assess_node))
    want_ev = "SUPPORTED" if orig_out == "SUPPORT" else ("REJECTED" if orig_out == "REJECT" else "")
    t_evals, changed = {}, False
    for e in used:
        if e.role == "target":
            tp = _node_payload((node_cache.get(e.dst) if node_cache is not None else None) or graph.get_node(e.dst, snapshot=snapshot))
            if (ev := _eval_interval_constraint(str(tp.get("constraint") or tp.get("expression") or tp.get("text") or ""), bounds[0], bounds[1])) is not None:
                t_evals[e.dst] = ev
                if want_ev and ev != want_ev:
                    changed = True
    return {"x_interval": list(bounds), "target_evals": t_evals, "verdict_changed": changed if t_evals else True}


def compute_blast_radius(
    graph: _cg.ContextGraph, tainted_node_id: str, *, scope: dict[str, Any] | str | None = None,
    revision_payload: dict[str, Any] | None = None, snapshot: str | dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Propagate taint/revision into 5 states via fixpoint traversal (targeted SQL BFS when indexed)."""
    indexed = graph.has_indexed_projection()
    lbl = _clb.FastLabeler(graph, snapshot=snapshot) if indexed else None
    with (graph._conn_ctx() if indexed else contextlib.nullcontext(None)) as conn:  # noqa: SLF001
        if indexed:
            assert lbl is not None
            n_cut, e_cut, edge_cols = lbl.n_cut, lbl.e_cut, _cg._idx_sql("edges")  # noqa: SLF001
            id_kinds = _cidx.fetch_all_id_kind(conn, n_cut=n_cut)
            states = {nid: "UNAFFECTED" for nid, _ in id_kinds}
            record_status = {nid: "INTACT" for nid, k in id_kinds if k in ("raw", "observation")}
            node_cache: dict[str, _cg.Node] = graph.get_nodes_by_ids([tainted_node_id], snapshot=snapshot)
            root_node, gen_cache = node_cache.get(tainted_node_id), {}

            def _dst_edges(cur: str) -> list[_cg.Edge]:
                es = [_edge_from_row(r) for r in _cidx.fetch_blast_dst_rows(conn, cur, edge_cols, e_cut=e_cut)]
                if miss := [e.src for e in es if e.src not in node_cache and e.role not in _NON_CAUSAL_ROLES]:
                    node_cache.update(graph.get_nodes_by_ids(miss, snapshot=snapshot))
                return es

            def _gen_edges(sid: str) -> list[_cg.Edge]:
                if sid not in gen_cache:
                    es = [_edge_from_row(r) for r in _cidx.fetch_blast_gen_rows(conn, sid, edge_cols, e_cut=e_cut)]
                    if miss := [e.dst for e in es if e.dst not in node_cache and e.role not in _NON_CAUSAL_ROLES]:
                        node_cache.update(graph.get_nodes_by_ids(miss, snapshot=snapshot))
                    gen_cache[sid] = es
                return gen_cache[sid]
        else:
            root_node, all_edges = graph.get_node(tainted_node_id, snapshot=snapshot), _all_edges(graph, snapshot)
            node_cache = {n.id: n for n in _all_nodes(graph, snapshot)}
            states = {nid: "UNAFFECTED" for nid in node_cache}
            record_status = {nid: "INTACT" for nid, nd in node_cache.items() if str(_node_payload(nd).get("kind") or nd.attrs.get("kind") or "").lower() in ("raw", "observation")}
            dst_map, gen_map, used_src, used_dst = {}, {}, {}, {}
            for e in all_edges:
                if e.kind in ("derived_from", "used"):
                    dst_map.setdefault(e.dst, []).append(e)
                if e.kind == "generated":
                    gen_map.setdefault(e.src, []).append(e)
                if e.kind == "used":
                    used_src.setdefault(e.src, []).append(e)
                    used_dst.setdefault(e.dst, []).append(e)
            _dst_edges = lambda cur: dst_map.get(cur, [])
            _gen_edges = lambda sid: gen_map.get(sid, [])
        if root_node is not None and str(_node_payload(root_node).get("kind") or "").lower() in ("raw", "observation"):
            record_status[root_node.id] = "INTACT"
        taint_scope = scope if scope is not None else _node_payload(root_node).get("scope") or {}
        paths, tainted, queue, aff_assess, recomputed = {}, {tainted_node_id: ("yes", [tainted_node_id])}, deque([tainted_node_id]), set(), {}
        ov_rank = {"no": 0, "unknown": 1, "yes": 2}

        def _enqueue(nid: str, ov: str, path: list[str]) -> None:
            if (prev := tainted.get(nid)) is None or ov_rank.get(ov, 0) > ov_rank.get(prev[0], 0):
                tainted[nid] = (ov, path)
                queue.append(nid)

        while queue:
            cur = queue.popleft()
            cur_ov, cur_path = tainted[cur]
            de_list = _dst_edges(cur)
            for e in de_list:
                if e.kind == "derived_from" and e.role not in _NON_CAUSAL_ROLES:
                    if (ov := _cs.scope_overlap(taint_scope, e.scope or _node_payload(node_cache.get(e.src)).get("scope") or {})) != "no":
                        _enqueue(e.src, "unknown" if (cur_ov == "unknown" or ov == "unknown") else "yes", cur_path + [e.src])
            for e in _gen_edges(cur):
                if e.role not in _NON_CAUSAL_ROLES:
                    if (ov := _cs.scope_overlap(taint_scope, e.scope or _node_payload(node_cache.get(e.dst)).get("scope") or {})) != "no":
                        _enqueue(e.dst, "unknown" if (cur_ov == "unknown" or ov == "unknown") else "yes", cur_path + [e.dst])
            for e in de_list:
                if e.kind != "used" or e.role in _NON_CAUSAL_ROLES or e.role == "target":
                    continue
                a_id, a_node = e.src, node_cache.get(e.src)
                if (ov := _cs.scope_overlap(taint_scope, e.scope or _node_payload(a_node).get("scope") or {})) == "no":
                    continue
                eff_ov = "unknown" if (cur_ov == "unknown" or ov == "unknown") else "yes"
                if e.role == "depends_on":
                    _set_state(states, a_id, "DEGRADED" if eff_ov == "unknown" else "INVALIDATED", paths, cur_path + [a_id])
                    _enqueue(a_id, eff_ov, cur_path + [a_id])
                    continue
                aff_assess.add(a_id)
                rec = _try_recompute_assessment(graph, a_node, cur, revision_payload, snapshot=snapshot, node_cache=node_cache) if a_node else None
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
                    for ge in _gen_edges(a_id):
                        if ge.role not in _NON_CAUSAL_ROLES:
                            _enqueue(ge.dst, eff_ov, cur_path + [a_id, ge.dst])
        if indexed:
            t_props = _cidx.fetch_target_pairs_for_srcs(conn, list(aff_assess), e_cut=e_cut)
            inc_by_pid = _cidx.fetch_incoming_targets_by_dst(conn, list(t_props), e_cut=e_cut)
            inc_meta = _cidx.fetch_meta_map(conn, list({a for v in inc_by_pid.values() for a in v}), n_cut=n_cut) if inc_by_pid else {}
            dec_pairs, roles = _cidx.fetch_decision_pairs(conn, sorted(_DECISION_ROLES), e_cut=e_cut), _cidx.fetch_distinct_edge_roles(conn, e_cut=e_cut)
        else:
            t_props = {e.dst for a_id in aff_assess for e in used_src.get(a_id, ()) if e.role == "target"}
            inc_by_pid = {pid: [e.src for e in used_dst.get(pid, ()) if e.role == "target"] for pid in t_props}
            inc_meta, dec_pairs, roles = {}, [(e.src, e.dst) for e in all_edges if e.kind == "used" and e.role in _DECISION_ROLES], {e.role for e in all_edges if e.role}
        lost_or_weak, changed_dec, prop_sums = [], [], {}
        for pid in sorted(t_props):
            inc_srcs = inc_by_pid.get(pid, ())
            s_pos, i_pos, s_neg, i_neg, recomp = [], [], [], [], []
            for a_id in inc_srcs:
                a_st = states.get(a_id, "UNAFFECTED")
                out = (inc_meta.get(a_id) or {}).get("outcome") if indexed else _resolve_outcome(_node_payload(node_cache.get(a_id)))
                out = out or _resolve_outcome(_node_payload(node_cache.get(a_id) or graph.get_node(a_id, snapshot=snapshot)))
                if a_st == "RECOMPUTE":
                    recomp.append(a_id)
                elif out == "SUPPORT":
                    (i_pos if a_st == "INVALIDATED" else s_pos).append(a_id)
                elif out == "REJECT":
                    (i_neg if a_st == "INVALIDATED" else s_neg).append(a_id)
                rec = recomputed.get(a_id)
                if rec and rec.get("verdict_changed") and (rec.get("target_evals") or {}).get(pid) == "INCONCLUSIVE" and out == "REJECT" and a_id not in i_neg:
                    i_neg.append(a_id)
            p_path = paths.get((i_pos + i_neg + recomp)[0], [tainted_node_id]) if (i_pos or i_neg or recomp) else [tainted_node_id]
            if recomp and not i_pos and not i_neg:
                p_st = "RECOMPUTE"
            elif i_neg and not s_neg and not s_pos:
                p_st = "REOPEN_CANDIDATE"
            elif i_pos and not s_pos:
                p_st = "INVALIDATED"
            elif (i_pos and s_pos) or (i_neg and s_neg) or any(states.get(a) == "DEGRADED" for a in inc_srcs):
                p_st = "DEGRADED"
            else:
                p_st = "UNAFFECTED"
            _set_state(states, pid, p_st, paths, p_path + [pid])
            if p_st in ("INVALIDATED", "DEGRADED", "RECOMPUTE"):
                lost_or_weak.append(pid)
            if p_st in ("INVALIDATED", "REOPEN_CANDIDATE", "RECOMPUTE"):
                changed_dec.append(pid)
            prop_sums[pid] = {
                "state": p_st, "surviving_support_ids": s_pos, "invalidated_support_ids": i_pos,
                "surviving_reject_ids": s_neg, "invalidated_reject_ids": i_neg, "recompute_ids": recomp,
            }
        aff_dec, changed = set(), True
        while changed:
            changed = False
            for d_src, d_dst in dec_pairs:
                if (src_st := states.get(d_dst, "UNAFFECTED")) in ("INVALIDATED", "RECOMPUTE", "REOPEN_CANDIDATE", "DEGRADED"):
                    d_st = "INVALIDATED" if src_st in ("INVALIDATED", "REOPEN_CANDIDATE") else src_st
                    if _set_state(states, d_src, d_st, paths, paths.get(d_dst, [tainted_node_id]) + [d_src]):
                        aff_dec.add(d_src)
                        changed = True
        by_state, aff_nids = {k: 0 for k in _STATE_SEVERITY}, []
        for nid, st in states.items():
            by_state[st] = by_state.get(st, 0) + 1
            if st != "UNAFFECTED":
                aff_nids.append(nid)
        if indexed:
            assert lbl is not None
            lbl.prefetch([tainted_node_id, *aff_nids], conn=conn)
            _desc_b = lambda nid: lbl.describe(nid, conn=conn)
        else:
            up_map, rep_c = _clb.upstream_provenance_map(all_edges), {}
            _desc_b = lambda nid: _clb.describe_node(graph, nid, node_map=node_cache, upstream=up_map, snapshot=snapshot, rep_cache=rep_c)
        r_desc = _desc_b(tainted_node_id)
        node_labels, aff_nodes = {tainted_node_id: r_desc["label"]}, []
        for nid in sorted(aff_nids, key=lambda x: (-_STATE_SEVERITY.get(states[x], 0), x)):
            nd_d = _desc_b(nid)
            node_labels[nid] = nd_d["label"]
            aff_nodes.append({
                "node_id": nid, "state": states[nid], "label": nd_d["label"],
                "logical_id": nd_d["logical_id"], "project": nd_d["project"], "path": paths.get(nid, []),
            })
        return {
            "tainted_node_id": tainted_node_id, "tainted_label": r_desc["label"], "tainted_logical_id": r_desc["logical_id"],
            "scope": taint_scope, "record_status": record_status, "node_states": states, "node_labels": node_labels,
            "affected_nodes": aff_nodes, "assessment_states": {a: states[a] for a in sorted(aff_assess)},
            "proposition_states": prop_sums, "paths": paths, "recomputed": recomputed,
            "counts": {
                "affected_derivations": len(aff_assess), "lost_or_weakened_conclusions": len(lost_or_weak),
                "changed_decisions": len(set(changed_dec) | aff_dec), **by_state,
            },
            "coverage": {
                "software": "known" if (roles & {"code", "software", "commit"}) else "possible",
                "calibration": "known" if (roles & {"calibration", "instrument", "assumption"}) else "possible",
                "data_selection": "known" if (roles & {"selection", "confirmation", "evidence"}) else "possible",
            },
        }


def _is_assessment_node(node: _cg.Node | None) -> bool:
    if node is None:
        return False
    p = _node_payload(node)
    kind = str(p.get("kind") or node.attrs.get("kind") or "").lower()
    if kind in ("session", "trace", "obelisk_session", "programme", "quarantine", "raw", "note"):
        return False
    return (kind == "assessment" or "assessment" in node.tags) or (kind == "" and any(k in p for k in ("outcome", "verdict", "basis", "observations", "mode")))


def _is_programme_node(node: _cg.Node | None) -> bool:
    return node is not None and (str(_node_payload(node).get("kind") or node.attrs.get("kind") or "").lower() == "programme" or "programme" in node.tags)


def _scope_diff_keys(scopes: Sequence[dict[str, Any]]) -> list[str]:
    if len(scopes) < 2:
        return []
    return [k for k in sorted({k for sc in scopes for k in sc}) if len({json.dumps(sc.get(k), sort_keys=True, default=str) for sc in scopes}) > 1]


def _derived_chain_depth(start_id: str, children_map: dict[str, list[str]]) -> tuple[int, list[str]]:
    state, best, stack = {start_id: 1}, {}, [(start_id, 0)]
    while stack:
        node_id, idx = stack[-1]
        kids = children_map.get(node_id, ())
        if idx < len(kids):
            stack[-1] = (node_id, idx + 1)
            if state.get(nxt := kids[idx]) is None:
                state[nxt] = 1
                stack.append((nxt, 0))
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


def generate_challenge_prompts(graph: _cg.ContextGraph, *, snapshot: str | dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Emit deterministic 0-LLM skepticism triggers across 5 topological failure patterns."""
    indexed = graph.has_indexed_projection()
    lbl = _clb.FastLabeler(graph, snapshot=snapshot) if indexed else None
    with (graph._conn_ctx() if indexed else contextlib.nullcontext(None)) as conn:  # noqa: SLF001
        children_derived, derived_by_src, used_by_src, used_by_dst, asm_edges, assess_set = {}, set(), {}, {}, [], set()
        if indexed:
            assert lbl is not None
            edge_tuples = _cidx.fetch_edge_tuples(conn, e_cut=lbl.e_cut)
        else:
            all_nodes, all_edges = _all_nodes(graph, snapshot), _all_edges(graph, snapshot)
            node_map, upstream_map, rep_cache = {n.id: n for n in all_nodes}, _upstream_provenance_map(all_edges), {}
            dq_ctx = (node_map, upstream_map, rep_cache)
            edge_tuples = [(e.src, e.dst, e.kind, e.role) for e in all_edges]
        for src, dst, kind, role in edge_tuples:
            if kind == "derived_from" and role != "revision":
                children_derived.setdefault(dst, []).append(src)
                derived_by_src.add(src)
            elif kind == "used":
                used_by_src.setdefault(src, []).append((dst, role))
                used_by_dst.setdefault(dst, []).append((src, role))
                if role in ("target", "assumption", "evidence", "confirmation"):
                    assess_set.add(src)
                if role == "assumption":
                    asm_edges.append((src, dst))
        assess_ids = sorted(assess_set)
        if indexed:
            assert lbl is not None
            special_rows = _cidx.fetch_challenge_special_meta(conn, n_cut=lbl.n_cut)
            meta_map = {r["id"]: r for r in special_rows}
            need = set(assess_ids) | {s for s, _ in asm_edges} | {d for _, d in asm_edges}
            need |= {d for aid in assess_ids for d, r in used_by_src.get(aid, ()) if r in ("target", "assumption")}
            if miss := [i for i in need if i not in meta_map]:
                meta_map.update(_cidx.fetch_meta_map(conn, miss, n_cut=lbl.n_cut))
            hydrate = [
                aid for aid in assess_ids
                if any(r in ("target", "assumption") for _, r in used_by_src.get(aid, ())) or (meta_map.get(aid) or {}).get("outcome") == "INCONCLUSIVE"
            ]
            ncache = graph.get_nodes_by_ids(hydrate, snapshot=snapshot)
            f_ctx = {"conn": conn, "labeler": lbl, "used_by_src": used_by_src, "meta_map": meta_map, "node_cache": ncache}
            dq_cache = {aid: evaluate_duhem_quine(graph, aid, snapshot=snapshot, _fast=f_ctx) for aid in assess_ids}
            f_ctx["dq_cache"] = dq_cache
            _desc = lambda nid: lbl.describe(nid, conn=conn)
            _is_asm_src = lambda sid: bool((meta_map.get(sid) or {}).get("is_assessment"))
            _asm_st = lambda nid: ((meta_map.get(nid) or {}).get("status") or "", bool((meta_map.get(nid) or {}).get("formal_verified")))
            _has_obs = lambda aid: bool((meta_map.get(aid) or {}).get("has_observations"))
            reopen_iter = [(r["id"], bool(r["is_drift"]), bool(r["untrusted"])) for r in special_rows if r["status"] == "reopen_candidate" or r["is_drift"]]
        else:
            dq_cache = {aid: evaluate_duhem_quine(graph, aid, snapshot=snapshot, _ctx=dq_ctx) for aid in assess_ids}
            _desc = lambda nid: _clb.describe_node(graph, nid, node_map=node_map, upstream=upstream_map, snapshot=snapshot, rep_cache=rep_cache)
            _is_asm_src = lambda sid: _is_assessment_node(node_map.get(sid))
            _asm_st = lambda nid: (_prop_status(node_map.get(nid)), _is_formal_verified(node_map.get(nid)))
            _has_obs = lambda aid: isinstance(_node_payload(node_map.get(aid)).get("observations"), list)
            reopen_iter = [
                (nd.id, ("external_drift" in nd.tags) or bool(_node_payload(nd).get("drift_detected")), _is_untrusted_node(nd))
                for nd in all_nodes
                if _prop_status(nd) == "reopen_candidate" or ("external_drift" in nd.tags) or bool(_node_payload(nd).get("drift_detected"))
            ]
        failed_aids = {aid for aid, dq in dq_cache.items() if dq["outcome"] == "REJECT" and dq["status"] != "UNLINKED_STUB"}
        triggers: list[dict[str, Any]] = []

        def _add_trig(kind: str, sev: str, nids: list[str], blast: int, prompt: str, evidence: dict[str, Any]) -> None:
            if indexed and lbl is not None:
                lbl.prefetch(nids[:6], conn=conn)
            d0 = _desc(nids[0]) if nids else {"label": "", "logical_id": "", "project": ""}
            triggers.append({
                "kind": kind, "severity": sev, "node_ids": nids, "blast_count": blast, "prompt": prompt, "evidence": evidence,
                "label": d0["label"], "logical_id": d0["logical_id"], "project": d0["project"], "node_labels": {nid: _desc(nid)["label"] for nid in nids[:6]},
            })

        seen_roots: set[str] = set()
        for root_id in sorted(nid for nid in children_derived if nid not in derived_by_src) or sorted(children_derived):
            if root_id in seen_roots:
                continue
            depth, chain = _derived_chain_depth(root_id, children_derived)
            if depth >= 3:
                seen_roots.add(root_id)
                rel_assess = sorted({src for nid in set(chain) for src, _ in used_by_dst.get(nid, ()) if src in dq_cache})
                if not any(_is_verified_confirmatory_gain(graph, a, snapshot) for a in rel_assess):
                    rel_f = [aid for aid in rel_assess if aid in failed_aids]
                    hs = (
                        minimal_conflict_hitting_sets(graph, rel_f, snapshot=snapshot, _ctx=(None if indexed else dq_ctx), _fast=(f_ctx if indexed else None))["hitting_sets"][:3]
                        if rel_f else []
                    )
                    msg = f"Stop stacking patches ({depth} chained revisions from {_desc(root_id)['label']} [{root_id[:12]}]); test the shared premise instead."
                    _add_trig("BELT_CHURN", "high", chain, max(len(chain) - 1, len(rel_assess)), msg, {"chain_depth": depth, "hitting_sets": hs, "related_assessments": rel_assess})
        asm_to_assess: dict[str, set[str]] = {}
        for src, dst in asm_edges:
            if _is_asm_src(src):
                asm_to_assess.setdefault(dst, set()).add(src)
        for aid, users in sorted(asm_to_assess.items()):
            st, fver = _asm_st(aid)
            if len(users) >= 2 and st not in _VERIFIED_STATUSES and not fver:
                msg = f"Unverified assumption {_desc(aid)['label']} ({aid[:12]}) supports {len(users)} assessments; run a direct falsification probe."
                _add_trig("HIGH_BLAST_UNVERIFIED", "high", [aid] + sorted(users), len(users), msg, {"status": st or "unknown", "assessment_ids": sorted(users)})
        for aid in assess_ids:
            if _has_obs(aid):
                sr = _cs.evaluate_statistical_lens(graph, aid, snapshot=snapshot)
                if not sr.get("selection_clean") or sr.get("fragile") is True or sr.get("external_unreplicated"):
                    tgts = sorted({d for d, r in used_by_src.get(aid, ()) if r == "target"})
                    rsn_s = ",".join(sr.get("reasons", [])[:3])
                    msg = f"Assessment {_desc(aid)['label']} ({aid[:12]}) failed eligibility/robustness ({rsn_s}); do not promote as premise."
                    ev = {"selection_clean": sr.get("selection_clean"), "fragile": sr.get("fragile"), "reasons": list(sr.get("reasons") or [])}
                    _add_trig("SELECTION_OR_FRAGILE", "high", [aid] + tgts, max(1, len(tgts)), msg, ev)
        prop_pos, prop_neg, emitted_c = {}, {}, set()
        for aid, dq in dq_cache.items():
            if dq["status"] == "CONFLICTED":
                emitted_c.add(aid)
                msg = f"Assessment {_desc(aid)['label']} ({aid[:12]}) is internally conflicted; isolate the differing scope/context keys."
                _add_trig("CONFLICTED_REGIME", "high", [aid] + dq["target_ids"], max(1, len(dq["target_ids"])), msg, {"diff_keys": [], "label": dq["label"]})
            elif dq["outcome"] == "SUPPORT":
                for tid in dq["target_ids"]:
                    prop_pos.setdefault(tid, []).append(aid)
            elif dq["outcome"] == "REJECT":
                for tid in dq["target_ids"]:
                    prop_neg.setdefault(tid, []).append(aid)
        untr_lids = None
        if indexed:
            assert lbl is not None
            n_sql, n_p = (" AND seq <= ?", (lbl.n_cut,)) if lbl.n_cut is not None else ("", ())
            untr_lids = {str(r[0]) for r in conn.execute(f"SELECT DISTINCT logical_id FROM node_meta WHERE untrusted = 1 AND logical_id != ''{n_sql}", n_p)}
        for pid in sorted(set(prop_pos) & set(prop_neg)):
            if pid in emitted_c:
                continue
            involved, t_scopes, has_untr = sorted(set(prop_pos[pid]) | set(prop_neg[pid])), [], _desc(pid)["untrusted"]
            for a_id in involved:
                l_untr = _desc(a_id)["untrusted"] or any(_desc(d)["untrusted"] for d, _ in used_by_src.get(a_id, ()))
                if not l_untr:
                    if not indexed:
                        l_untr = bool(_cs.check_evidence_eligibility(graph, a_id, snapshot=snapshot).get("external_unreplicated"))
                    elif untr_lids:
                        ev_ids = [d for d, r in used_by_src.get(a_id, ()) if r in _EVIDENCE_ROLES]
                        if any((meta_map.get(x) or {}).get("logical_id") in untr_lids for x in (a_id, *ev_ids)):
                            l_untr = bool(_cs.check_evidence_eligibility(graph, a_id, snapshot=snapshot).get("external_unreplicated"))
                if l_untr:
                    has_untr = True
                elif isinstance(sc := _node_payload((ncache.get(a_id) if indexed else node_map.get(a_id)) or graph.get_node(a_id, snapshot=snapshot)).get("scope"), dict):
                    t_scopes.append(sc)
            dk = _scope_diff_keys(t_scopes) + (["<untrusted_scope_omitted>"] if has_untr else [])
            msg = f"Proposition {_desc(pid)['label']} ({pid[:12]}) has opposing evidence; partition regime by {dk or ['unrecorded_scope']}."
            _add_trig("CONFLICTED_REGIME", "high", [pid] + involved, len(involved), msg, {"support_ids": prop_pos[pid], "reject_ids": prop_neg[pid], "diff_keys": dk})
        for nid, is_drift, is_untr in reopen_iter:
            down = sorted({s for s, _ in used_by_dst.get(nid, ())} | set(children_derived.get(nid, ())))
            rlbl = "external_drift" if is_drift else "reopen_candidate"
            msg = f"Node {_desc(nid)['label']} ({nid[:12]}) flagged {rlbl}; re-evaluate {len(down)} downstream consumer(s)."
            _add_trig("REOPEN_OR_EXTERNAL_DRIFT", "medium", [nid] + down, len(down), msg, {"reason": rlbl, "downstream_ids": down, "untrusted_data": is_untr})
        sev_rank = {"high": 0, "medium": 1, "low": 2}
        triggers.sort(key=lambda t: (sev_rank.get(t["severity"], 9), -int(t["blast_count"]), t["kind"], t["node_ids"]))
        return triggers


def evaluate_programme_health(
    graph: _cg.ContextGraph, programme_node_id: str, *, snapshot: str | dict[str, Any] | None = None, _visited: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Evaluate Lakatos research-programme health (`PROGRESSIVE|DEGENERATING|EMERGENT|UNKNOWN`)."""
    def _unk(reason: str) -> dict[str, Any]:
        return {
            "programme_id": programme_node_id, "verdict": "UNKNOWN", "hard_core_ids": [], "belt_patch_depth": 0,
            "confirmed_gains": 0, "refuted_count": 0, "core_hit_count": 0, "scope_breadth": 0,
            "new_programme_criteria": None, "reasons": [reason],
        }
    if programme_node_id in _visited:
        return _unk("PROGRAMME_PREDECESSOR_CYCLE")
    if (prog_node := graph.get_node(programme_node_id, snapshot=snapshot)) is None:
        return _unk(f"PROGRAMME_NOT_FOUND:{programme_node_id}")
    if not _is_programme_node(prog_node):
        return _unk("NOT_A_PROGRAMME_NODE")
    edges, all_nodes = _all_edges(graph, snapshot), _all_nodes(graph, snapshot)
    node_map, node_seq = {n.id: n for n in all_nodes}, {n.id: idx for idx, n in enumerate(all_nodes)}
    children_derived, hc_ids, linked_a, pred_id = {}, set(), set(), ""
    for e in edges:
        if e.kind == "derived_from" and e.role != "revision":
            children_derived.setdefault(e.dst, []).append(e.src)
            if e.src == prog_node.id and not pred_id:
                pred_id = e.dst
        if e.src == prog_node.id:
            if e.role == "hard_core":
                hc_ids.add(e.dst)
            elif e.role in ("supersedes", "predecessor"):
                pred_id = e.dst
            elif e.role in ("assessment", "test", "member", "belt"):
                linked_a.add(e.dst)
    latest_hc, bare_hc = {}, set()
    for hid in hc_ids:
        if lid := ((node_map[hid].logical_id or "").strip() if hid in node_map else ""):
            if lid not in latest_hc or node_seq.get(hid, -1) >= latest_hc[lid][0]:
                latest_hc[lid] = (node_seq.get(hid, -1), hid)
        else:
            bare_hc.add(hid)
    hc_ids = bare_hc | {hid for _, hid in latest_hc.values()}
    hc_sorted = sorted(hc_ids)
    for e in edges:
        if e.kind == "used" and (e.dst in hc_ids or e.src in linked_a) and e.role in ("target", "assumption", "evidence", "confirmation"):
            linked_a.add(e.src)
    assess_ids = sorted(a for a in linked_a if any(e.src == a and e.kind == "used" and e.role in ("target", "assumption", "evidence", "confirmation") for e in edges))
    belt_depth = max((_derived_chain_depth(a, children_derived)[0] for a in [*hc_sorted, prog_node.id]), default=0)
    gains, refuted, failed_aids, scopes = 0, 0, [], set()
    for aid in assess_ids:
        if (sc := _node_payload(node_map.get(aid)).get("scope")) not in (None, "", {}):
            scopes.add(json.dumps(sc, sort_keys=True, default=str))
        if evaluate_duhem_quine(graph, aid, snapshot=snapshot)["outcome"] == "REJECT":
            refuted += 1
            failed_aids.append(aid)
        elif _is_verified_confirmatory_gain(graph, aid, snapshot):
            gains += 1
    hs_list = minimal_conflict_hitting_sets(graph, failed_aids, snapshot=snapshot)["hitting_sets"] if (failed_aids and hc_ids) else []
    core_hits = sum(1 for hs in hs_list if set(hs) & hc_ids)
    degen = (gains == 0 and (belt_depth >= 2 or refuted >= 2 or core_hits >= 2)) or (refuted > gains and belt_depth >= 2) or (core_hits >= 2 and gains <= 1)
    if not hc_sorted and not assess_ids:
        verdict, reasons = "UNKNOWN", ["NO_HARD_CORE_OR_ASSESSMENTS"]
    elif degen:
        verdict, reasons = "DEGENERATING", [f"belt_depth={belt_depth} refuted={refuted} core_hits={core_hits} gains={gains}"]
    elif gains >= 1 and gains >= refuted and core_hits == 0:
        verdict, reasons = "PROGRESSIVE", [f"confirmed_gains={gains} refuted={refuted} core_hits=0"]
    else:
        verdict, reasons = "EMERGENT", [f"gains={gains} refuted={refuted} belt_depth={belt_depth}"]
    criteria = None
    if pred_id:
        next_vis = _visited | {prog_node.id}
        if pred_id in next_vis:
            verdict = "UNKNOWN"
            reasons.append("PROGRAMME_PREDECESSOR_CYCLE")
            criteria = {"predecessor_id": pred_id, "cycle_detected": True, "explains_core_failures": False, "preserves_verified_core": False, "excess_prediction": False}
        else:
            pred = evaluate_programme_health(graph, pred_id, snapshot=snapshot, _visited=next_vis)
            if "PROGRAMME_PREDECESSOR_CYCLE" in pred.get("reasons", ()):
                verdict = "UNKNOWN"
                reasons.append("PROGRAMME_PREDECESSOR_CYCLE")
            pred_vc = {c for c in pred["hard_core_ids"] if _prop_status(node_map.get(c)) in _VERIFIED_STATUSES or _is_formal_verified(node_map.get(c))}
            criteria = {
                "predecessor_id": pred_id,
                "explains_core_failures": bool(pred["refuted_count"] > 0 and gains >= 1 and refuted < pred["refuted_count"]),
                "preserves_verified_core": bool(pred_vc and pred_vc <= hc_ids),
                "excess_prediction": bool(gains > pred["confirmed_gains"] or (gains >= 1 and len(scopes) > pred["scope_breadth"])),
            }
    return {
        "programme_id": prog_node.id, "verdict": verdict, "hard_core_ids": hc_sorted, "belt_patch_depth": belt_depth,
        "confirmed_gains": gains, "refuted_count": refuted, "core_hit_count": core_hits, "scope_breadth": len(scopes),
        "new_programme_criteria": criteria, "reasons": reasons,
    }


def compile_working_context_pack(
    graph: _cg.ContextGraph, *, task: str = "", budget: int = 450, snapshot: str | dict[str, Any] | None = None
) -> dict[str, Any]:
    """0-LLM `<30ms` 2-hop indexed task-scoped subgraph compiler emitting 4 compact `rds.ctx_line.v1` sections."""
    _cline = importlib.import_module("rds.memory.ctx_line")
    t0, eff_budget, task_clean = time.perf_counter(), max(1, int(budget)), " ".join(str(task or "").split())[:160]
    n_cut, e_cut = graph.snapshot_cut(snapshot)
    lbl = _clb.FastLabeler(graph, snapshot=snapshot)
    seeds = [nd.id for nd in graph.search_fts(task_clean, limit=12, snapshot=snapshot)] if task_clean else []
    with graph._conn_ctx() as conn:  # noqa: SLF001
        indexed = _cidx.has_current_index(conn)
        has_tms = indexed and _cidx._meta_has_tms_cols(conn)  # noqa: SLF001
        n_sql, n_p = (" AND seq <= ?", (n_cut,)) if n_cut is not None else ("", ())
        e_sql, e_p = (" AND seq <= ?", (e_cut,)) if e_cut is not None else ("", ())
        if has_tms and n_cut is None:
            q_al = "SELECT id FROM node_meta WHERE effective_state IN ('MISMATCH','REOPENED','TAINTED','REFUTED','DISPUTED') ORDER BY seq DESC LIMIT 4"
            seeds.extend(str(r[0]) for r in conn.execute(q_al))
        elif has_tms and n_cut is not None:
            sn_eff = _cidx.fetch_effective_states(conn, None, n_cut=n_cut, e_cut=e_cut)
            al_p = {s: i for i, s in enumerate(("MISMATCH", "REOPENED", "TAINTED", "REFUTED", "DISPUTED"))}
            seeds.extend(sorted((nid for nid, (st, _) in sn_eff.items() if st in al_p), key=lambda x: (al_p[sn_eff[x][0]], x))[:4])
        if indexed:
            seeds.extend(str(r[0]) for r in conn.execute(f"SELECT id FROM node_meta WHERE kind IN ('dead','dead_end') {n_sql} ORDER BY seq DESC LIMIT 4", n_p))
            q_v = "SELECT id FROM node_meta WHERE untrusted = 0 AND (formal_verified = 1 OR status IN ('pass','passed','verified','confirmed','proved','已验证'))"
            seeds.extend(str(r[0]) for r in conn.execute(f"{q_v} {n_sql} ORDER BY seq DESC LIMIT 4", n_p))
            if len(seeds) < 16:
                q_c = "SELECT id FROM node_meta WHERE (semantic_core = 1 OR kind IN ('gap','open_gap','asm','assumption','dead','dead_end','claim','run','spec'))"
                seeds.extend(str(r[0]) for r in conn.execute(f"{q_c} {n_sql} ORDER BY seq DESC LIMIT 12", n_p))
        if not seeds:
            seeds.extend(str(r[0]) for r in conn.execute(f"SELECT id FROM nodes {'WHERE seq <= ?' if n_cut is not None else ''} ORDER BY seq DESC LIMIT 16", n_p))
        seen = list(dict.fromkeys(seeds))[:24]
        frontier, cand_set = list(seen), set(seen)
        for _hop in range(2):
            if not frontier or len(cand_set) >= 80:
                break
            nxt_wave, ph = [], ",".join("?" for _ in frontier)
            for col_a, col_b in (("dst", "src"), ("src", "dst")):
                for r in conn.execute(f"SELECT {col_a} FROM edges WHERE {col_b} IN ({ph}){e_sql} ORDER BY seq DESC LIMIT 60", (*frontier, *e_p)):
                    if (nid := str(r[0])) not in cand_set and len(cand_set) < 80:
                        cand_set.add(nid)
                        seen.append(nid)
                        nxt_wave.append(nid)
            frontier = nxt_wave
        meta_map = _cidx.fetch_meta_map(conn, seen, n_cut=n_cut) if indexed else {}
        eff_states = _cidx.fetch_effective_states(conn, seen, n_cut=n_cut, e_cut=e_cut)
        if extra_roots := [tr for nid in seen if (tr := (eff_states.get(nid) or ("", ""))[1]) and tr not in cand_set]:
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
    al_prio = {"MISMATCH": 0, "REOPENED": 1, "TAINTED": 2, "DISPUTED": 3, "REFUTED": 4}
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
            sec, key = "TAINTED/ALERTS", (al_prio.get(eff, 5), -seq, nid)
        elif is_dead or st in ("refuted", "已证伪"):
            sec, key = "DO_NOT_REPEAT", (0, -seq, nid)
        elif not is_untr and eff == "VALID" and (
            st in ver_st or mm.get("formal_verified") or (kind in ("spec", "dec", "decision", "hard_core", "heuristic") and st not in open_st)
        ):
            sec, key = "VERIFIED_EVIDENCE", (0 if (mm.get("formal_verified") or st in ver_st) else 1, -seq, nid)
        else:
            sec, key = "OPEN_FRONTIER", (0 if (eff == "SCOPED_BOUNDARY" or kind in ("gap", "open_gap")) else (1 if kind in ("asm", "assumption") else 2), -seq, nid)
        buckets[sec].append(key)
        sec_of[nid] = sec
    hdr = f'// rds.ctx_line.v1 pack task="{task_clean.replace(chr(34), chr(39))}" budget={eff_budget}'
    hdr_tok = _est_tokens(hdr + "\n")
    rem_tok = max(1, eff_budget - hdr_tok) if hdr_tok < eff_budget else eff_budget
    sec_caps = (("TAINTED/ALERTS", 3), ("OPEN_FRONTIER", 3), ("DO_NOT_REPEAT", 2), ("VERIFIED_EVIDENCE", 3))
    non_empty = sum(1 for s, _ in sec_caps if buckets[s])
    sec_spec = [(s, [nid for _, _, nid in sorted(buckets[s])[: (12 if non_empty == 1 else cap)]]) for s, cap in sec_caps if buckets[s]]
    body, emitted = _cline.render_ctx_sections(graph, sec_spec, max_tokens=rem_tok, labeler=lbl, effective_states=eff_states, snapshot=snapshot)
    rendered = ((hdr + "\n" + body) if (hdr_tok < eff_budget and body) else (body or (hdr if hdr_tok <= eff_budget else ""))).rstrip()
    if rendered:
        rendered += "\n"
    sec_counts: dict[str, int] = {}
    for nid in emitted:
        s = sec_of.get(nid, "OPEN_FRONTIER")
        sec_counts[s] = sec_counts.get(s, 0) + 1
    return {
        "schema": _cline.CTX_SCHEMA, "task": task_clean, "budget": eff_budget, "estimated_tokens": _est_tokens(rendered),
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2), "node_count": len(emitted),
        "sections": sec_counts, "node_ids": emitted, "rendered": rendered,
    }
