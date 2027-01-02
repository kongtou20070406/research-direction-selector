"""Cross-domain structural analogy retrieval and math-tool catalog ingestion over `ctx_graph`."""

from __future__ import annotations

import collections
import contextlib
import hashlib
import heapq
import json
import math
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Callable, Sequence

sys.dont_write_bytecode = True

from rds.memory import ctx_graph as _cg  # noqa: E402
from rds.memory import ctx_lenses as _cl  # noqa: E402
from rds.memory import ctx_sig as _sig  # noqa: E402

extract_structural_signature = _sig.extract_structural_signature
_ASM_WS_RE = re.compile(r"\s+")
_OP_PRIO = {
    "math_tool": 1.6, "pivot": 1.4, "primitive": 1.4, "operator": 1.4, "lemma": 1.4, "theorem": 1.4,
    "lean_obligation": 1.3, "proposition": 1.2, "claim": 1.0, "trace": 0.9, "assessment": 0.8,
    "assumption": 0.7, "dead_end": 0.4, "run_artifact": 0.3, "note": 0.3,
}
_SAFE_KINDS = frozenset(_OP_PRIO) | frozenset({"external_claim"})
_TRUST_TAGS = ("external_link", "external_drift")


def _payload(node: _cg.Node | None) -> dict[str, Any]:
    return node.payload if (node is not None and isinstance(node.payload, dict)) else {}


def _norm_project(name: Any) -> str:
    return str(name or "").strip().casefold()


def _norm_asm(text: str) -> str:
    return _ASM_WS_RE.sub(" ", _ASM_WS_RE.sub(" ", str(text or "").casefold()).strip().strip(" .;:，；。")).strip()


def resolve_graph_dirs(
    project_root: str | Path | None = None, explicit: str | Path | None = None,
    *, profile_store_root: str | Path | None = None, include_local: bool = True,
) -> list[Path]:
    """Order: explicit -> `RDS_TRACEKB_GRAPH` -> `RDS_TRACEKB_ROOT/graph` -> profile -> `RDS_CONTEXT_GRAPH` -> local."""
    cands: list[Path] = [Path(explicit)] if explicit else []
    for env_k, sub in (("RDS_TRACEKB_GRAPH", ""), ("RDS_TRACEKB_ROOT", "graph"), ("RDS_CONTEXT_GRAPH", "")):
        if val := os.environ.get(env_k, "").strip():
            cands.append(Path(val) / sub if sub else Path(val))
        if env_k == "RDS_TRACEKB_ROOT" and profile_store_root:
            cands.append(Path(profile_store_root) / "graph")
    if include_local and project_root:
        cands.extend((Path(project_root) / ".rds" / "context_graph", Path(project_root) / ".rds" / "graph"))
    seen, out = set(), []
    for p in cands:
        if p.is_dir() and any((p / f).is_file() for f in ("nodes.jsonl", "graph.sqlite", "context_graph.sqlite")):
            if (key := str(p.resolve()).casefold()) not in seen:
                seen.add(key)
                out.append(p)
    return out


def _infer_node_projects(node: _cg.Node) -> set[str]:
    p, out = _payload(node), set()
    for k in ("project", "repo"):
        if v := str(p.get(k) or node.attrs.get(k) or "").strip():
            out.add(v)
    for t in node.tags:
        if t.startswith(("project:", "proj:")) and (pv := t.split(":", 1)[1].strip()):
            out.add(pv)
    lid = node.logical_id or ""
    if lid.startswith("math_tool:"):
        out.add("math_tools")
    elif ":" in lid:
        head, rest = lid.split(":", 1)
        if head in ("proj", "run", "lean", "doc", "obs") and ":" in rest and (pv := rest.split(":", 1)[0].strip()):
            out.add(pv)
        elif head == "prog" and rest.strip():
            out.add(rest.strip())
    return out


def _meta_prio(kind: str, status: str, tags: Sequence[str] | set[str]) -> tuple[str, float]:
    tag_set, k, st = (tags if isinstance(tags, set) else set(tags)), kind.lower(), status.lower()
    for t in ("math_tool", "pivot", "primitive", "operator", "lemma", "theorem"):
        if t in tag_set or k == t:
            return t, _OP_PRIO[t]
    if k in ("proposition", "assessment") and st in _cl._VERIFIED_STATUSES:
        return k, (1.4 if k == "proposition" else 1.1)
    return k or "node", _OP_PRIO.get(k, 0.5)


def _op_text(node: _cg.Node) -> str:
    p = _payload(node)
    if steps := _sig.as_str_list(p.get("steps")):
        return " | ".join(steps)[:240]
    for k in ("operator", "statement", "text", "guarantees", "output", "operation", "exact_cause"):
        if isinstance(v := p.get(k), str) and v.strip():
            return v.strip()[:240]
    return (node.logical_id or node.id[:12])[:120]


def _probe_hint(unverified: Sequence[str], limits: str, shared: Sequence[str], *, untrusted: bool) -> str:
    if untrusted:
        return "Verify independently in a local isolated probe before treating this external claim as a candidate."
    if unverified:
        return f"Test whether {unverified[0][:80]!r} holds in the target setting via a 5-min boundary counterexample."
    if limits:
        return f"Check failure boundary ({limits[:90]}) before transferring the operator."
    if shared:
        return f"Run a minimal probe isolating {shared[0]} on target data before adopting the operator."
    return "Run a minimal counterfactual probe comparing baseline vs transferred operator."


def _is_excluded(lid: str, tags: Sequence[str] | set[str], proj_set: set[str], excl_norm: str) -> bool:
    if not excl_norm:
        return False
    for proj in proj_set:
        if (pn := _norm_project(proj)) and (pn == excl_norm or pn.startswith(excl_norm + "/") or excl_norm in pn.split("/")):
            return True
    lid_l = (lid or "").casefold()
    if lid_l.startswith(f"{excl_norm}:") or f":{excl_norm}:" in lid_l:
        return True
    return any(t.casefold() in (excl_norm, f"proj:{excl_norm}", f"project:{excl_norm}") for t in tags)


def _extract_assumptions(
    nd: _cg.Node, asm_ids: Sequence[str], get_node_fn: Callable[[str], _cg.Node | None],
    is_untr_fn: Callable[[str], bool],
) -> tuple[list[str], str, bool]:
    raw, bad_asm = [], False
    for aid in asm_ids:
        if (a_nd := get_node_fn(aid)) is None:
            raw.append(aid[:24])
        elif is_untr_fn(aid):
            bad_asm = True
            raw.append(_cl._safe_node_summary(a_nd, untrusted=True))
        elif lbl := str(_payload(a_nd).get("text") or _payload(a_nd).get("statement") or a_nd.logical_id or a_nd.id[:16]).strip():
            raw.append(lbl[:160])
    p = _payload(nd)
    raw.extend(x[:160] for x in _sig.as_str_list(p.get("assumptions")))
    for k in ("input_condition", "input"):
        if isinstance(v := p.get(k), str) and v.strip():
            raw.append(v.strip()[:160])
    return list(dict.fromkeys(x for x in raw if x)), str(p.get("limits") or p.get("boundary") or "").strip()[:180], bad_asm


def _format_analogy(
    nid: str, lid: str, k_lbl: str, sc: float, th: int, shared: list[str], proj_set: set[str],
    nd: _cg.Node, untrusted: bool, src_asms: list[str], limits: str, bad_asm: bool, cur_norms: set[str],
) -> dict[str, Any]:
    if untrusted:
        safe = _cl._safe_node_summary(nd, untrusted=True)
        return {
            "node_id": nid, "logical_id": f"untrusted:{nid[:16]}",
            "kind": k_lbl if k_lbl in _SAFE_KINDS else "external_claim", "title": safe,
            "source_project": "untrusted_external", "score": sc, "token_hits": th,
            "shared_obstructions": shared, "transferable_operator": safe, "source_assumptions": [safe],
            "unverified_in_current": [safe], "limits": [], "falsification_probe_hint": _probe_hint((), "", shared, untrusted=True),
            "untrusted_data": True, "external_claim": True,
        }
    p = _payload(nd)
    title = str(p.get("title") or p.get("name") or p.get("text") or p.get("statement") or lid)[:120]
    unv = [a for a in src_asms if not ((sn := _norm_asm(a)) and sn in cur_norms)]
    safe_unv = [a for a in unv if not a.startswith("UNTRUSTED_EXTERNAL_DATA(")]
    return {
        "node_id": nid, "logical_id": lid, "kind": k_lbl, "title": title,
        "source_project": ", ".join(sorted(proj_set)) if proj_set else "unknown",
        "score": sc, "token_hits": th, "shared_obstructions": shared, "transferable_operator": _op_text(nd),
        "source_assumptions": src_asms, "unverified_in_current": unv, "limits": limits,
        "falsification_probe_hint": _probe_hint(safe_unv, limits, shared, untrusted=(bad_asm and not safe_unv)),
        "untrusted_data": False,
    }


def _sql_project_sets(conn: Any, graph: _cg.ContextGraph, start_id: str, cache: dict[str, _cg.Node], e_cut: int | None) -> set[str]:
    e_sql = "SELECT src FROM edges WHERE dst = ? AND kind = 'generated'" + (" AND seq <= ?" if e_cut is not None else "")
    seen, stack, out, miss = {start_id}, [start_id], set(), []
    while stack or miss:
        if miss:
            cache.update(graph.get_nodes_by_ids(miss))
            miss.clear()
        if not stack:
            break
        cur = stack.pop()
        if (nd := cache.get(cur)) is not None:
            out.update(_infer_node_projects(nd))
        for (src_id,) in conn.execute(e_sql, (cur, e_cut) if e_cut is not None else (cur,)):
            if src_id not in seen:
                seen.add(src_id)
                stack.append(src_id)
                if src_id not in cache:
                    miss.append(src_id)
    return out


def _sql_untrusted(
    conn: Any, graph: _cg.ContextGraph, start_id: str, cache: dict[str, _cg.Node],
    e_cut: int | None, snapshot: str | dict[str, Any] | None, rep_cache: dict[str, bool],
) -> bool:
    if start_id not in cache:
        cache.update(graph.get_nodes_by_ids([start_id]))
    if _cl._is_untrusted_node(cache.get(start_id)):
        return True
    cut_s = " AND seq <= ?" if e_cut is not None else ""
    src_sql = f"SELECT dst FROM edges WHERE src = ? AND (kind = 'derived_from' OR (kind = 'used' AND role != 'target')){cut_s}"
    gen_sql = f"SELECT src FROM edges WHERE dst = ? AND kind = 'generated'{cut_s}"
    seen, stack = {start_id}, [start_id]
    while stack:
        cur = stack.pop()
        p_cur = (cur, e_cut) if e_cut is not None else (cur,)
        nbrs = [r[0] for r in conn.execute(src_sql, p_cur)] + [r[0] for r in conn.execute(gen_sql, p_cur)]
        if to_f := [nb for nb in nbrs if nb not in seen and nb not in cache]:
            cache.update(graph.get_nodes_by_ids(to_f))
        for nb in nbrs:
            if nb in seen:
                continue
            seen.add(nb)
            if _cl._is_untrusted_node(cache.get(nb)):
                if nb not in rep_cache:
                    from rds.memory import ctx_stats as _cs
                    rep_cache[nb] = bool(_cs._has_local_replication(graph, nb, snapshot=snapshot))
                if not rep_cache[nb]:
                    return True
                continue
            stack.append(nb)
    return False


def _tkey(nd: _cg.Node, lid: str, proj_set: set[str]) -> tuple[str, str]:
    p = _payload(nd)
    pstr = ", ".join(sorted(proj_set)) if proj_set else "unknown"
    return _norm_project(pstr), str(p.get("title") or p.get("name") or p.get("text") or p.get("statement") or lid)[:120].casefold()


def _find_indexed(
    graph: _cg.ContextGraph, query: str, q_fams: set[str], q_toks: tuple[str, ...],
    excl_norm: str, cur_norms: set[str], eff_limit: int, snapshot: str | dict[str, Any] | None,
    n_cut: int | None, e_cut: int | None, t0: float,
) -> dict[str, Any]:
    with graph._conn_ctx() as conn:
        cand_fams: dict[str, set[str]] = {}
        if q_fams:
            ph = ",".join("?" * len(q_fams))
            sql = f"SELECT nf.node_id, nf.family FROM node_families nf WHERE nf.family IN ({ph})" + (" AND nf.seq <= ?" if n_cut is not None else "")
            for nid, fam in conn.execute(sql, (*sorted(q_fams), n_cut) if n_cut is not None else tuple(sorted(q_fams))):
                cand_fams.setdefault(str(nid), set()).add(str(fam))
        if q_toks and getattr(graph, "_has_fts5", False):
            if fts_q := " OR ".join(f'"{t}"*' for t in q_toks[:10] if t.isalnum() or "_" in t):
                try:
                    n_f = " AND n.seq <= ?" if n_cut is not None else ""
                    fsql = f"SELECT n.id FROM nodes_fts f JOIN nodes n ON n.id = f.id WHERE nodes_fts MATCH ?{n_f} ORDER BY bm25(nodes_fts) LIMIT 500"
                    for (nid,) in conn.execute(fsql, (fts_q, n_cut) if n_cut is not None else (fts_q,)):
                        cand_fams.setdefault(str(nid), set())
                except Exception:
                    pass
        if not cand_fams or eff_limit == 0:
            return {
                "query": query, "exclude_project": excl_norm, "query_families": sorted(q_fams),
                "analogies": [], "candidates_scanned": 0, "indexed": True, "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }
        cand_ids, meta_rows = list(cand_fams), []
        for i in range(0, len(cand_ids), 450):
            ch = cand_ids[i : i + 450]
            q_m = f"SELECT id, seq, logical_id, kind, status, project, untrusted, title, tags_csv FROM node_meta WHERE id IN ({','.join('?' * len(ch))})"
            meta_rows.extend(conn.execute(q_m, ch).fetchall())
        latest_tool: dict[str, int] = {}
        tool_lids = sorted({str(r[2]) for r in meta_rows if str(r[3]).lower() == "math_tool" and str(r[2])})
        for i in range(0, len(tool_lids), 450):
            ch = tool_lids[i : i + 450]
            q_l = f"SELECT logical_id, MAX(seq) FROM node_meta WHERE logical_id IN ({','.join('?' * len(ch))})"
            lsql = q_l + (" AND seq <= ?" if n_cut is not None else "") + " GROUP BY logical_id"
            for tl, mseq in conn.execute(lsql, (*ch, n_cut) if n_cut is not None else tuple(ch)):
                latest_tool[str(tl)] = int(mseq)
        pre_cands, scanned = [], 0
        for nid, seq, lid, kind, status, proj, _u, _t, tags_csv in meta_rows:
            nid_s, lid_s, kind_s, tags = str(nid), str(lid or nid), str(kind or "").lower(), [t for t in str(tags_csv or "").split(",") if t]
            if kind_s in _sig.SKIP_KINDS or kind_s.endswith("_session") or (_sig.SKIP_TAGS & set(tags)) or ".gate_cache" in lid_s:
                continue
            if (kind_s == "math_tool" and lid and latest_tool.get(str(lid)) != int(seq)) or _is_excluded(lid_s, tags, {str(proj)} if proj else set(), excl_norm):
                continue
            scanned += 1
            shared = sorted(cand_fams.get(nid_s, ()))
            k_lbl, prio = _meta_prio(kind_s, str(status or ""), tags)
            base_sc = round(3.0 * len(shared) + (0.5 if q_fams and len(shared) == len(q_fams) else 0.0) + prio, 4)
            pre_cands.append((base_sc, prio, lid_s, nid_s, shared, k_lbl))
        max_tok_sc = 0.4 * min(len(q_toks), 8)
        pre_cands.sort(key=lambda r: (-r[0], -r[1], r[2], r[3]))
        heap: list[tuple[float, float, str, str, list[str], int, str]] = []
        analogies, seen_lid, seen_title, cache, rep_c = [], set(), set(), {}, {}
        offset, batch_sz = 0, max(32, eff_limit * 12)
        asm_sql = "SELECT dst FROM edges WHERE src = ? AND kind = 'used' AND role = 'assumption'" + (" AND seq <= ?" if e_cut is not None else "")
        while len(analogies) < eff_limit and (heap or offset < len(pre_cands)):
            while offset < len(pre_cands) and (not heap or pre_cands[offset][0] + max_tok_sc + 1e-9 >= -heap[0][0]):
                win = pre_cands[offset : offset + batch_sz]
                offset += batch_sz
                if need := [r[3] for r in win if r[3] not in cache]:
                    cache.update(graph.get_nodes_by_ids(need))
                for base_sc, prio, lid_s, nid_s, shared, k_lbl in win:
                    if (nd := cache.get(nid_s)) is None:
                        continue
                    low = _sig.payload_text(_payload(nd))[:600].lower()
                    th = sum(1 for t in q_toks if t in low) if q_toks else 0
                    if not shared and th < (1 if len(q_toks) <= 2 else 2):
                        continue
                    heapq.heappush(heap, (-round(base_sc + 0.4 * min(th, 8), 4), -prio, lid_s, nid_s, shared, th, k_lbl))
            if not heap:
                break
            neg_sc, _np, lid_s, nid_s, shared, th, k_lbl = heapq.heappop(heap)
            if lid_s in seen_lid:
                continue
            nd = cache[nid_s]
            proj_set = _sql_project_sets(conn, graph, nid_s, cache, e_cut)
            if _is_excluded(lid_s, nd.tags, proj_set, excl_norm):
                continue
            untr = _sql_untrusted(conn, graph, nid_s, cache, e_cut, snapshot, rep_c)
            if not untr:
                if (tk := _tkey(nd, lid_s, proj_set)) in seen_title:
                    continue
                seen_title.add(tk)
                aids = [r[0] for r in conn.execute(asm_sql, (nd.id, e_cut) if e_cut is not None else (nd.id,))]
                if miss := [a for a in aids if a not in cache]:
                    cache.update(graph.get_nodes_by_ids(miss))
                src_asms, limits, bad_asm = _extract_assumptions(nd, aids, cache.get, lambda a: _sql_untrusted(conn, graph, a, cache, e_cut, snapshot, rep_c))
            else:
                src_asms, limits, bad_asm = [], "", True
            seen_lid.add(lid_s)
            analogies.append(_format_analogy(nid_s, lid_s, k_lbl, -neg_sc, th, shared, proj_set, nd, untr, src_asms, limits, bad_asm, cur_norms))
    return {
        "query": query, "exclude_project": excl_norm, "query_families": sorted(q_fams),
        "analogies": analogies, "candidates_scanned": scanned, "indexed": True, "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def _find_fallback(
    graph: _cg.ContextGraph, query: str, q_fams: set[str], q_toks: tuple[str, ...],
    excl_norm: str, cur_norms: set[str], eff_limit: int, snapshot: str | dict[str, Any] | None, t0: float,
) -> dict[str, Any]:
    nodes, edges = graph.list_nodes(limit=None, snapshot=snapshot), graph.find_edges(limit=None, snapshot=snapshot)
    nmap, up_map = {n.id: n for n in nodes}, _cl._upstream_provenance_map(edges)
    proj_map = {n.id: _infer_node_projects(n) for n in nodes}
    gen_kids, asm_by_src, edge_by_src = {}, {}, {}
    for e in edges:
        edge_by_src.setdefault(e.src, []).append((e.kind, e.role))
        if e.kind == "generated":
            gen_kids.setdefault(e.src, []).append(e.dst)
        elif e.kind == "used" and e.role == "assumption":
            asm_by_src.setdefault(e.src, []).append(e.dst)
    q_bfs: collections.deque[str] = collections.deque(nid for nid, ps in proj_map.items() if ps)
    while q_bfs:
        src = q_bfs.popleft()
        for dst in gen_kids.get(src, ()):
            d_ps = proj_map.setdefault(dst, set())
            d_norm = {_norm_project(x) for x in d_ps}
            if added := [sp for sp in proj_map[src] if (sp_n := _norm_project(sp)) and sp_n not in d_norm]:
                d_ps.update(added)
                q_bfs.append(dst)
    rows, latest_tool = [], {}
    for nd in nodes:
        p, kind, lid = _payload(nd), str(_payload(nd).get("kind") or nd.attrs.get("kind") or "").lower(), nd.logical_id or nd.id
        if kind in _sig.SKIP_KINDS or kind.endswith("_session") or (_sig.SKIP_TAGS & set(nd.tags)) or ".gate_cache" in lid or not (fields := _sig.payload_fields(p)):
            continue
        sf = p.get("structural_families")
        sf_set = frozenset(str(f) for f in sf) if isinstance(sf, list) and sf else None
        k_lbl, prio = _meta_prio(kind, str(p.get("status") or nd.attrs.get("status") or ""), nd.tags)
        row = (nd.id, lid, k_lbl, prio, proj_map.get(nd.id, set()), sf_set, " ".join(fields)[:600].lower(), nd)
        if kind == "math_tool" and nd.logical_id:
            if (prev_i := latest_tool.get(nd.logical_id)) is not None:
                rows[prev_i] = row
                continue
            latest_tool[nd.logical_id] = len(rows)
        rows.append(row)
    scored, scanned = [], 0
    for nid, lid, k_lbl, prio, proj_set, sf_set, low, nd in rows:
        if eff_limit == 0:
            break
        if _is_excluded(lid, nd.tags, proj_set, excl_norm):
            continue
        scanned += 1
        th = sum(1 for t in q_toks if t in low) if q_toks else 0
        cand_f = sf_set if sf_set is not None else (set(_sig.extract_structural_signature("", _payload(nd), graph_edges=edge_by_src.get(nid))["families"]) if q_fams else set())
        shared = sorted(q_fams & cand_f)
        if not shared and th < (1 if len(q_toks) <= 2 else 2):
            continue
        sc = round(3.0 * len(shared) + (0.5 if q_fams and len(shared) == len(q_fams) else 0.0) + 0.4 * min(th, 8) + prio, 4)
        scored.append((sc, prio, lid, nid, nd, shared, proj_set, th, k_lbl))
    scored.sort(key=lambda r: (-r[0], -r[1], r[2], r[3]))
    analogies, seen_lid, seen_title, rep_c = [], set(), set(), {}
    is_untr = lambda x: _cl._is_untrusted_node(nmap.get(x)) or _cl._has_unreplicated_external_ancestor(graph, x, nmap, up_map, snapshot=snapshot, rep_cache=rep_c)
    for sc, _p, lid, nid, nd, shared, proj_set, th, k_lbl in scored:
        if len(analogies) >= eff_limit:
            break
        if lid in seen_lid:
            continue
        untr = is_untr(nid)
        if not untr:
            if (tk := _tkey(nd, lid, proj_set)) in seen_title:
                continue
            seen_title.add(tk)
            src_asms, limits, bad_asm = _extract_assumptions(nd, asm_by_src.get(nid, ()), nmap.get, is_untr)
        else:
            src_asms, limits, bad_asm = [], "", True
        seen_lid.add(lid)
        analogies.append(_format_analogy(nid, lid, k_lbl, sc, th, shared, proj_set, nd, untr, src_asms, limits, bad_asm, cur_norms))
    return {
        "query": query, "exclude_project": excl_norm, "query_families": sorted(q_fams),
        "analogies": analogies, "candidates_scanned": scanned, "indexed": False, "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def find_cross_domain_analogies(
    graph: _cg.ContextGraph, query: str, *, exclude_project: str = "",
    current_assumptions: Sequence[str] = (), limit: int = 3, snapshot: str | dict[str, Any] | None = None,
    rerank_fn: Callable[[str, list[dict[str, Any]]], list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Zero-cache cross-domain analogy retrieval using domain-agnostic motifs & optional pluggable `rerank_fn`."""
    t0, eff_limit = time.perf_counter(), max(0, int(limit))
    fetch_limit = max(eff_limit, min(eff_limit * 3, 24)) if (rerank_fn is not None and eff_limit > 0) else eff_limit
    n_cut, e_cut = graph.snapshot_cut(snapshot) if hasattr(graph, "snapshot_cut") else (None, None)
    q_sig = _sig.extract_structural_signature(query)
    q_fams, q_toks, excl_norm = set(q_sig["families"]), tuple(q_sig["tokens"]), _norm_project(exclude_project)
    cur_norms = {n for n in (_norm_asm(a) for a in current_assumptions) if n}
    in_batch = getattr(graph, "_batch_depth", 0) > 0 or getattr(graph, "_batch_conn", None) is not None
    if (not in_batch) and hasattr(graph, "has_indexed_projection") and bool(graph.has_indexed_projection()):
        res = _find_indexed(graph, query, q_fams, q_toks, excl_norm, cur_norms, fetch_limit, snapshot, n_cut, e_cut, t0)
    else:
        res = _find_fallback(graph, query, q_fams, q_toks, excl_norm, cur_norms, fetch_limit, snapshot, t0)
    if rerank_fn is not None and res["analogies"]:
        by_id = {a["node_id"]: a for a in res["analogies"]}
        reranked = rerank_fn(query, [dict(a) for a in res["analogies"]])
        kept = [by_id[str(it.get("node_id") or "")] for it in reranked if isinstance(it, dict) and str(it.get("node_id") or "") in by_id]
        seen_k = {a["node_id"] for a in kept}
        kept.extend(a for a in res["analogies"] if a["node_id"] not in seen_k)
        res["analogies"], res["reranked"] = kept[:eff_limit], True
    res["exclude_project"] = exclude_project
    return res


def _summarize_sources(sources: Any) -> str:
    if isinstance(sources, str):
        return sources.strip()
    if not isinstance(sources, list):
        return ""
    refs = []
    for s in sources[:4]:
        if isinstance(s, dict):
            head = ":".join(str(s.get(k) or "").strip() for k in ("project", "path", "symbol") if str(s.get(k) or "").strip())
            if s.get("line"):
                head = f"{head}#L{s['line']}" if head else f"L{s['line']}"
            if head:
                refs.append(head)
        elif str(s).strip():
            refs.append(str(s).strip())
    return "; ".join(refs)


def ingest_math_tool_catalog(graph: _cg.ContextGraph, catalog_json_path: str | Path, *, catalog_tag: str = "math_tool") -> dict[str, Any]:
    """Idempotently ingest a generic JSON math-tool/lemma catalog with trust preservation & strict JSON checks."""
    path = Path(catalog_json_path)

    def _no_const(tok: str) -> Any:
        raise ValueError(f"CATALOG_NON_FINITE_CONSTANT:{tok}")

    def _fin_f(s: str) -> float:
        if not math.isfinite(v := float(s)):
            raise ValueError(f"CATALOG_NON_FINITE_FLOAT:{s}")
        return v

    try:
        parsed = json.loads(path.read_bytes().decode("utf-8"), parse_constant=_no_const, parse_float=_fin_f)
    except RecursionError as exc:
        raise ValueError("CATALOG_JSON_DEPTH_EXCEEDED") from exc
    stack: list[tuple[Any, int]] = [(parsed, 0)]
    while stack:
        cur, depth = stack.pop()
        if depth > 128:
            raise ValueError("CATALOG_JSON_DEPTH_EXCEEDED:128")
        vals = cur.values() if isinstance(cur, dict) else (cur if isinstance(cur, list) else ())
        stack.extend((v, depth + 1) for v in vals if isinstance(v, (dict, list)))
    if isinstance(parsed, list):
        entries, version = parsed, ""
    elif isinstance(parsed, dict):
        version = str(parsed.get("version") or "")
        entries = next((parsed[k] for k in ("cards", "tools", "items") if isinstance(parsed.get(k), list)), None)
        if entries is None:
            raise ValueError("CATALOG_MISSING_LIST: expected 'cards', 'tools', or 'items'")
    else:
        raise ValueError(f"CATALOG_INVALID_ROOT: expected dict or list, got {type(parsed).__name__}")
    latest_by_lid = {n.logical_id: n for n in graph.list_nodes(limit=None) if n.logical_id}
    existing_edges = {(e.src, e.dst, e.kind, e.role) for e in graph.find_edges(limit=None)}
    stats = {"nodes_created": 0, "nodes_reused": 0, "edges_created": 0, "edges_reused": 0, "blobs_stored": 0}
    tool_nids, pending_parts, fam_cov = {}, [], {}
    with (graph.batch() if hasattr(graph, "batch") else contextlib.nullcontext()):
        for idx, entry in enumerate(entries, 1):
            if not isinstance(entry, dict):
                raise ValueError(f"CATALOG_INVALID_ENTRY:{idx}: expected dict, got {type(entry).__name__}")
            tid, steps = str(entry.get("id") or entry.get("tool_id") or f"tool_{idx:04d}").strip(), _sig.as_str_list(entry.get("steps"))
            input_cond, boundary = str(entry.get("input_condition") or entry.get("input") or "").strip(), str(entry.get("boundary") or entry.get("limits") or "").strip()
            entry_tags, ext_status = _sig.as_str_list(entry.get("tags")), str(entry.get("external_status") or "").strip()
            is_untr = bool(entry.get("untrusted_data") is True or ext_status.upper() == "EXTERNAL_CLAIM" or "external_link" in entry_tags)
            extra_tags = tuple(t for t in _TRUST_TAGS if t in entry_tags or (t == "external_link" and is_untr))
            payload: dict[str, Any] = {
                "kind": "math_tool", "tool_id": tid, "title": str(entry.get("title") or entry.get("name") or tid).strip(),
                "aliases": _sig.as_str_list(entry.get("aliases")), "obstruction": str(entry.get("obstruction") or entry.get("operation") or "").strip(),
                "input_condition": input_cond, "operator": str(entry.get("operator") or entry.get("statement") or " | ".join(steps)).strip(),
                "steps": steps, "guarantees": str(entry.get("guarantees") or entry.get("output") or "").strip(),
                "boundary": boundary, "limits": boundary, "assumptions": _sig.as_str_list(entry.get("assumptions")) or ([input_cond] if input_cond else []),
                "example": str(entry.get("example") or ""), "evidence": str(entry.get("evidence") or ""),
                "source_ref": str(entry.get("source_ref") or _summarize_sources(entry.get("sources"))).strip(),
                "tool_kind": str(entry.get("kind") or ""), "project": "math_tools", "catalog_version": version,
                **({"untrusted_data": True} if is_untr else {}), **({"external_status": ext_status} if ext_status else {}),
            }
            payload["structural_families"] = (fams := _sig.extract_structural_signature("", payload)["families"])
            for fam in fams:
                fam_cov[fam] = fam_cov.get(fam, 0) + 1
            entry_bytes = json.dumps(entry, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
            fp, bref = hashlib.sha256(entry_bytes).hexdigest(), graph.store_blob(entry_bytes)
            if graph.restore_blob(bref) != entry_bytes:
                raise ValueError(f"BLOB_ROUNDTRIP_MISMATCH:{tid}:{bref}")
            stats["blobs_stored"] += 1
            lid, old_nd = f"math_tool:{tid}", latest_by_lid.get(f"math_tool:{tid}")
            old_ok = bool(
                old_nd is not None and str(old_nd.attrs.get("content_fingerprint") or "") == fp
                and bool(_payload(old_nd).get("untrusted_data")) == is_untr and str(_payload(old_nd).get("external_status") or "") == ext_status
                and all((t in old_nd.tags) == (t in extra_tags) for t in _TRUST_TAGS)
            )
            if old_ok and old_nd is not None:
                nid = old_nd.id
                stats["nodes_reused"] += 1
            else:
                prev_ver = old_nd.attrs.get("catalog_version") if old_nd is not None else 0
                ver_n = (prev_ver if isinstance(prev_ver, int) and not isinstance(prev_ver, bool) else 0) + 1
                n_attrs: dict[str, Any] = {
                    "kind": "math_tool", "project": "math_tools", "content_fingerprint": fp, "catalog_version": ver_n if old_nd else 1,
                    **({"previous_node_id": old_nd.id} if old_nd is not None else {}),
                }
                tags = tuple(dict.fromkeys((catalog_tag, "math_tool") + extra_tags))
                nd = graph.add_node(payload=payload, logical_id=lid, media_type="application/json", blob_ref=bref, tags=tags, attrs=n_attrs)
                nid, latest_by_lid[lid] = nd.id, nd
                stats["nodes_created"] += 1
            tool_nids[tid] = nid
            if parts := (_sig.as_str_list(entry.get("parts")) + _sig.as_str_list(entry.get("origins"))):
                pending_parts.append((nid, list(dict.fromkeys(parts))))
        for asm_nid, parts in pending_parts:
            for part_id in parts:
                if (part_nid := tool_nids.get(part_id)) is None:
                    continue
                if (ekey := (asm_nid, part_nid, "derived_from", "part")) in existing_edges:
                    stats["edges_reused"] += 1
                else:
                    graph.add_edge(asm_nid, part_nid, "derived_from", role="part")
                    existing_edges.add(ekey)
                    stats["edges_created"] += 1
    return {"catalog_path": str(path), "version": version, "tools_seen": len(entries), **stats, "family_coverage": dict(sorted(fam_cov.items()))}
