"""Cross-domain structural analogy retrieval and math-tool catalog ingestion over `ctx_graph`.

Pure Python stdlib derived lens (`rds.memory -> {rds.memory, rds.kernel}` DAG only):
- `resolve_graph_dirs(...)`: canonical cross-project & local graph root discovery (`#369`/`#370`).
- `extract_structural_signature(text, payload=None)`: re-exported from leaf `rds.memory.ctx_sig`.
- `find_cross_domain_analogies(graph, query, ...)`: zero-cache SQL-indexed fast path over
  `node_families` + `node_meta` + composite edge indexes (auto-falling back cleanly on pre-index
  read-only DBs), preserving BFS `exclude_project`, strict Duhem-Quine diffs, and transitive redaction.
- `ingest_math_tool_catalog(graph, catalog_json_path)`: idempotent batched 0-LLM importer rejecting
  non-finite JSON / excessive nesting and preserving entry trust metadata with lossless blob parity.
"""

from __future__ import annotations

import collections, contextlib, hashlib, json, math, os, re, sys, time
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
    # Preserve comparison operators (<, >, <=, >=, !=, ==), signs, and negation cues verbatim.
    s = _ASM_WS_RE.sub(" ", str(text or "").casefold()).strip()
    return _ASM_WS_RE.sub(" ", s.strip(" .;:，；。")).strip()


def _asm_covered(src_asm: str, cur_norms: set[str]) -> bool:
    sn = _norm_asm(src_asm)
    return bool(sn) and (sn in cur_norms)


def resolve_graph_dirs(
    project_root: str | Path | None = None, explicit: str | Path | None = None,
    *, profile_store_root: str | Path | None = None, include_local: bool = True,
) -> list[Path]:
    """Order: explicit -> `RDS_TRACEKB_GRAPH` -> `RDS_TRACEKB_ROOT/graph` -> profile -> `RDS_CONTEXT_GRAPH` -> local."""
    cands: list[Path] = [Path(explicit)] if explicit else []
    for env_k, sub in (("RDS_TRACEKB_GRAPH", ""), ("RDS_TRACEKB_ROOT", "graph"), ("RDS_CONTEXT_GRAPH", "")):
        if (val := os.environ.get(env_k, "").strip()):
            cands.append(Path(val) / sub if sub else Path(val))
        if env_k == "RDS_TRACEKB_ROOT" and profile_store_root:
            cands.append(Path(profile_store_root) / "graph")
    if include_local and project_root:
        pr = Path(project_root) / ".rds"
        cands.extend((pr / "context_graph", pr / "graph"))
    seen: set[str] = set()
    out: list[Path] = []
    for p in cands:
        if not p.is_dir(): continue
        if not any((p / f).is_file() for f in ("nodes.jsonl", "graph.sqlite", "context_graph.sqlite")): continue
        key = str(p.resolve()).casefold()
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out


def _infer_node_projects(node: _cg.Node) -> set[str]:
    p, out = _payload(node), set()
    for k in ("project", "repo"):
        if (v := str(p.get(k) or node.attrs.get(k) or "").strip()): out.add(v)
    for t in node.tags:
        if t.startswith(("project:", "proj:")) and (pv := t.split(":", 1)[1].strip()): out.add(pv)
    lid = node.logical_id or ""
    if lid.startswith("math_tool:"): out.add("math_tools")
    elif ":" in lid:
        head, rest = lid.split(":", 1)
        if head in ("proj", "run", "lean", "doc", "obs") and ":" in rest and (pv := rest.split(":", 1)[0].strip()): out.add(pv)
        elif head == "prog" and rest.strip(): out.add(rest.strip())
    return out


def _meta_prio(kind: str, status: str, tags: Sequence[str] | set[str]) -> tuple[str, float]:
    tag_set = tags if isinstance(tags, set) else set(tags)
    k = kind.lower()
    for t in ("math_tool", "pivot", "primitive", "operator", "lemma", "theorem"):
        if t in tag_set or k == t: return t, _OP_PRIO[t]
    st = status.lower()
    if k == "proposition" and st in _cl._VERIFIED_STATUSES: return k, 1.4
    if k == "assessment" and st in _cl._VERIFIED_STATUSES: return k, 1.1
    return k or "node", _OP_PRIO.get(k, 0.5)


def _node_prio(node: _cg.Node) -> tuple[str, float]:
    p = _payload(node)
    kind = str(p.get("kind") or node.attrs.get("kind") or "").lower()
    status = str(p.get("status") or node.attrs.get("status") or "").lower()
    return _meta_prio(kind, status, node.tags)


def _op_text(node: _cg.Node, *, untrusted: bool) -> str:
    if untrusted: return _cl._safe_node_summary(node, untrusted=True)
    p = _payload(node)
    if steps := _sig.as_str_list(p.get("steps")): return " | ".join(steps)[:240]
    for k in ("operator", "statement", "text", "guarantees", "output", "operation", "exact_cause"):
        if isinstance(v := p.get(k), str) and v.strip(): return v.strip()[:240]
    return (node.logical_id or node.id[:12])[:120]


def _probe_hint(unverified: Sequence[str], limits: str, shared: Sequence[str], *, untrusted: bool) -> str:
    if untrusted: return "Verify independently in a local isolated probe before treating this external claim as a candidate."
    if unverified: return f"Test whether {unverified[0][:80]!r} holds in the target setting via a 5-min boundary counterexample."
    if limits: return f"Check failure boundary ({limits[:90]}) before transferring the operator."
    if shared: return f"Run a minimal probe isolating {shared[0]} on target data before adopting the operator."
    return "Run a minimal counterfactual probe comparing baseline vs transferred operator."


def _is_excluded(lid: str, tags: Sequence[str] | set[str], proj_set: set[str], excl_norm: str) -> bool:
    if not excl_norm: return False
    for proj in proj_set:
        pn = _norm_project(proj)
        if pn and (pn == excl_norm or pn.startswith(excl_norm + "/") or excl_norm in pn.split("/")): return True
    lid_l = (lid or "").casefold()
    if lid_l.startswith(f"{excl_norm}:") or f":{excl_norm}:" in lid_l: return True
    return any(t.casefold() in (excl_norm, f"proj:{excl_norm}", f"project:{excl_norm}") for t in tags)


def _format_analogy_item(
    nid: str, lid: str, k_lbl: str, sc: float, tok_hits: int, shared_fams: list[str], proj_set: set[str],
    nd: _cg.Node, untrusted: bool, src_asms: list[str], limits: str, bad_asm: bool, cur_norms: set[str],
) -> dict[str, Any]:
    if untrusted:
        safe_lbl = _cl._safe_node_summary(nd, untrusted=True)
        return {
            "node_id": nid, "logical_id": f"untrusted:{nid[:16]}",
            "kind": k_lbl if k_lbl in _SAFE_KINDS else "external_claim", "title": safe_lbl,
            "source_project": "untrusted_external", "score": sc, "token_hits": tok_hits,
            "shared_obstructions": shared_fams, "transferable_operator": safe_lbl,
            "source_assumptions": [safe_lbl], "unverified_in_current": [safe_lbl], "limits": [],
            "falsification_probe_hint": _probe_hint((), "", shared_fams, untrusted=True),
            "untrusted_data": True, "external_claim": True,
        }
    p = _payload(nd)
    proj_str = ", ".join(sorted(proj_set)) if proj_set else "unknown"
    title = str(p.get("title") or p.get("name") or p.get("text") or p.get("statement") or lid)[:120]
    unverified = [a for a in src_asms if not _asm_covered(a, cur_norms)]
    safe_unv = [a for a in unverified if not a.startswith("UNTRUSTED_EXTERNAL_DATA(")]
    return {
        "node_id": nid, "logical_id": lid, "kind": k_lbl, "title": title, "source_project": proj_str,
        "score": sc, "token_hits": tok_hits, "shared_obstructions": shared_fams,
        "transferable_operator": _op_text(nd, untrusted=False), "source_assumptions": src_asms,
        "unverified_in_current": unverified, "limits": limits,
        "falsification_probe_hint": _probe_hint(safe_unv, limits, shared_fams, untrusted=(bad_asm and not safe_unv)),
        "untrusted_data": False,
    }


def _sql_project_sets(
    conn: Any, graph: _cg.ContextGraph, start_id: str, node_cache: dict[str, _cg.Node],
    n_cut: int | None, e_cut: int | None,
) -> set[str]:
    e_sql = "SELECT src FROM edges WHERE dst = ? AND kind = 'generated'" + (" AND seq <= ?" if e_cut is not None else "")
    seen, stack, out = {start_id}, [start_id], set()
    missing_batch: list[str] = []
    while stack or missing_batch:
        if missing_batch:
            fetched = graph.get_nodes_by_ids(missing_batch)
            node_cache.update(fetched)
            missing_batch.clear()
        if not stack: break
        cur = stack.pop()
        if (nd := node_cache.get(cur)) is not None:
            out.update(_infer_node_projects(nd))
        params = (cur, e_cut) if e_cut is not None else (cur,)
        for (src_id,) in conn.execute(e_sql, params):
            if src_id not in seen:
                seen.add(src_id)
                stack.append(src_id)
                if src_id not in node_cache: missing_batch.append(src_id)
    return out


def _sql_untrusted_effective(
    conn: Any, graph: _cg.ContextGraph, start_id: str, node_cache: dict[str, _cg.Node],
    n_cut: int | None, e_cut: int | None, snapshot: str | dict[str, Any] | None, rep_cache: dict[str, bool],
) -> bool:
    if (st_nd := node_cache.get(start_id)) is None:
        node_cache.update(graph.get_nodes_by_ids([start_id]))
        st_nd = node_cache.get(start_id)
    if _cl._is_untrusted_node(st_nd): return True
    src_sql = "SELECT dst FROM edges WHERE src = ? AND (kind = 'derived_from' OR (kind = 'used' AND role != 'target'))" + (" AND seq <= ?" if e_cut is not None else "")
    gen_sql = "SELECT src FROM edges WHERE dst = ? AND kind = 'generated'" + (" AND seq <= ?" if e_cut is not None else "")
    seen, stack = {start_id}, [start_id]
    while stack:
        cur = stack.pop()
        p_cur = (cur, e_cut) if e_cut is not None else (cur,)
        nbrs = [r[0] for r in conn.execute(src_sql, p_cur)] + [r[0] for r in conn.execute(gen_sql, p_cur)]
        to_fetch = [nb for nb in nbrs if nb not in seen and nb not in node_cache]
        if to_fetch: node_cache.update(graph.get_nodes_by_ids(to_fetch))
        for nb in nbrs:
            if nb in seen: continue
            seen.add(nb)
            nd = node_cache.get(nb)
            if _cl._is_untrusted_node(nd):
                if nb not in rep_cache:
                    rep_cache[nb] = bool(_cs_has_rep(graph, nb, snapshot))
                if not rep_cache[nb]: return True
                continue
            stack.append(nb)
    return False


def _cs_has_rep(graph: _cg.ContextGraph, ext_id: str, snapshot: str | dict[str, Any] | None) -> bool:
    from rds.memory import ctx_stats as _cs
    return bool(_cs._has_local_replication(graph, ext_id, snapshot=snapshot))


def _sql_extract_assumptions(
    conn: Any, graph: _cg.ContextGraph, nd: _cg.Node, node_cache: dict[str, _cg.Node],
    n_cut: int | None, e_cut: int | None, snapshot: str | dict[str, Any] | None, rep_cache: dict[str, bool],
) -> tuple[list[str], str, bool]:
    e_sql = "SELECT dst FROM edges WHERE src = ? AND kind = 'used' AND role = 'assumption'" + (" AND seq <= ?" if e_cut is not None else "")
    asm_ids = [r[0] for r in conn.execute(e_sql, (nd.id, e_cut) if e_cut is not None else (nd.id,))]
    missing = [aid for aid in asm_ids if aid not in node_cache]
    if missing: node_cache.update(graph.get_nodes_by_ids(missing))
    p, raw, bad_asm = _payload(nd), [], False
    for aid in asm_ids:
        a_nd = node_cache.get(aid)
        if a_nd is None: raw.append(aid[:24])
        elif _sql_untrusted_effective(conn, graph, aid, node_cache, n_cut, e_cut, snapshot, rep_cache):
            bad_asm = True
            raw.append(_cl._safe_node_summary(a_nd, untrusted=True))
        elif (lbl := str(_payload(a_nd).get("text") or _payload(a_nd).get("statement") or a_nd.logical_id or a_nd.id[:16]).strip()):
            raw.append(lbl[:160])
    raw.extend(x[:160] for x in _sig.as_str_list(p.get("assumptions")))
    for k in ("input_condition", "input"):
        if isinstance(v := p.get(k), str) and v.strip(): raw.append(v.strip()[:160])
    return list(dict.fromkeys(x for x in raw if x)), str(p.get("limits") or p.get("boundary") or "").strip()[:180], bad_asm


def _find_indexed(
    graph: _cg.ContextGraph, query: str, q_fams: set[str], q_tok_list: tuple[str, ...],
    excl_norm: str, cur_norms: set[str], eff_limit: int, snapshot: str | dict[str, Any] | None,
    n_cut: int | None, e_cut: int | None, t0: float,
) -> dict[str, Any]:
    with graph._conn_ctx() as conn:
        cand_fams: dict[str, set[str]] = {}
        if q_fams:
            ph = ",".join("?" * len(q_fams))
            sql = f"SELECT nf.node_id, nf.family FROM node_families nf WHERE nf.family IN ({ph})" + (" AND nf.seq <= ?" if n_cut is not None else "")
            params = (*sorted(q_fams), n_cut) if n_cut is not None else tuple(sorted(q_fams))
            for nid, fam in conn.execute(sql, params):
                cand_fams.setdefault(str(nid), set()).add(str(fam))
        # Pull FTS5 token candidates whenever query has lexical tokens so indexed & fallback stay in exact parity.
        if q_tok_list and getattr(graph, "_has_fts5", False):
            fts_q = " OR ".join(f'"{t}"*' for t in q_tok_list[:10] if t.isalnum() or "_" in t)
            if fts_q:
                try:
                    n_filt = " AND n.seq <= ?" if n_cut is not None else ""
                    fsql = f"SELECT n.id FROM nodes_fts f JOIN nodes n ON n.id = f.id WHERE nodes_fts MATCH ?{n_filt} ORDER BY bm25(nodes_fts) LIMIT 500"
                    for (nid,) in conn.execute(fsql, (fts_q, n_cut) if n_cut is not None else (fts_q,)):
                        cand_fams.setdefault(str(nid), set())
                except Exception: pass
        if not cand_fams or eff_limit == 0:
            return {"query": query, "exclude_project": excl_norm, "query_families": sorted(q_fams),
                    "analogies": [], "candidates_scanned": 0, "indexed": True, "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2)}
        # Fetch compact node_meta rows in chunks (zero raw_json deserialization!).
        cand_ids = list(cand_fams)
        meta_rows: list[tuple[Any, ...]] = []
        for i in range(0, len(cand_ids), 450):
            chunk = cand_ids[i:i + 450]
            ph = ",".join("?" * len(chunk))
            msql = f"SELECT id, seq, logical_id, kind, status, project, untrusted, title, tags_csv FROM node_meta WHERE id IN ({ph})"
            meta_rows.extend(conn.execute(msql, chunk).fetchall())
        # Pre-filter superseded math_tool versions & direct excluded-project matches using indexed columns.
        latest_tool_seq: dict[str, int] = {}
        pre_cands: list[tuple[float, float, str, str, list[str], int, str]] = []
        tool_lids = sorted({str(r[2]) for r in meta_rows if str(r[3]).lower() == "math_tool" and str(r[2])})
        for i in range(0, len(tool_lids), 450):
            chunk = tool_lids[i:i + 450]
            ph = ",".join("?" * len(chunk))
            lsql = f"SELECT logical_id, MAX(seq) FROM node_meta WHERE logical_id IN ({ph})" + (" AND seq <= ?" if n_cut is not None else "") + " GROUP BY logical_id"
            lparams = (*chunk, n_cut) if n_cut is not None else tuple(chunk)
            for tl, mseq in conn.execute(lsql, lparams):
                latest_tool_seq[str(tl)] = int(mseq)
        scanned = 0
        for nid, seq, lid, kind, status, proj, untrusted_i, title, tags_csv in meta_rows:
            nid_s, lid_s, kind_s = str(nid), str(lid or nid), str(kind or "").lower()
            tags = [t for t in str(tags_csv or "").split(",") if t]
            if kind_s in _sig.SKIP_KINDS or kind_s.endswith("_session") or (_sig.SKIP_TAGS & set(tags)) or ".gate_cache" in lid_s: continue
            if kind_s == "math_tool" and lid and latest_tool_seq.get(str(lid)) != int(seq): continue
            direct_projs = {str(proj)} if proj else set()
            if _is_excluded(lid_s, tags, direct_projs, excl_norm): continue
            scanned += 1
            shared = sorted(cand_fams.get(nid_s, ()))
            low_t = f"{title or ''} {lid_s}".lower()
            tok_hits = sum(1 for t in q_tok_list if t in low_t) if q_tok_list else 0
            k_lbl, prio = _meta_prio(kind_s, str(status or ""), tags)
            base_sc = round(3.0 * len(shared) + (0.5 if q_fams and len(shared) == len(q_fams) else 0.0) + prio, 4)
            pre_cands.append((base_sc, prio, lid_s, nid_s, shared, tok_hits, k_lbl))
        # Exact best-first branch-and-bound: pop hydrated best only when its score >= unhydrated upper bound.
        max_tok_sc = 0.4 * min(len(q_tok_list), 8)
        pre_cands.sort(key=lambda r: (-r[0], -r[1], r[2], r[3]))
        import heapq
        heap: list[tuple[float, float, str, str, list[str], int, str]] = []
        analogies, seen_lid, seen_title, node_cache, rep_cache = [], set(), set(), {}, {}
        offset, batch_sz = 0, max(32, eff_limit * 12)
        while len(analogies) < eff_limit and (heap or offset < len(pre_cands)):
            while offset < len(pre_cands) and (not heap or pre_cands[offset][0] + max_tok_sc + 1e-9 >= -heap[0][0]):
                window = pre_cands[offset:offset + batch_sz]
                offset += batch_sz
                need = [r[3] for r in window if r[3] not in node_cache]
                if need: node_cache.update(graph.get_nodes_by_ids(need))
                for base_sc, prio, lid_s, nid_s, shared, _th, k_lbl in window:
                    nd = node_cache.get(nid_s)
                    if nd is None: continue
                    low = _sig.payload_text(_payload(nd))[:600].lower()
                    th = sum(1 for t in q_tok_list if t in low) if q_tok_list else 0
                    if not shared and th < (1 if len(q_tok_list) <= 2 else 2):
                        continue
                    sc = round(base_sc + 0.4 * min(th, 8), 4)
                    heapq.heappush(heap, (-sc, -prio, lid_s, nid_s, shared, th, k_lbl))
            if not heap: break
            neg_sc, _neg_prio, lid_s, nid_s, shared, th, k_lbl = heapq.heappop(heap)
            if lid_s in seen_lid: continue
            nd = node_cache[nid_s]
            proj_set = _sql_project_sets(conn, graph, nid_s, node_cache, n_cut, e_cut)
            if _is_excluded(lid_s, nd.tags, proj_set, excl_norm): continue
            untrusted = _sql_untrusted_effective(conn, graph, nid_s, node_cache, n_cut, e_cut, snapshot, rep_cache)
            if not untrusted:
                p = _payload(nd)
                proj_str = ", ".join(sorted(proj_set)) if proj_set else "unknown"
                tkey = (_norm_project(proj_str), str(p.get("title") or p.get("name") or p.get("text") or p.get("statement") or lid_s)[:120].casefold())
                if tkey in seen_title: continue
                seen_title.add(tkey)
                src_asms, limits, bad_asm = _sql_extract_assumptions(conn, graph, nd, node_cache, n_cut, e_cut, snapshot, rep_cache)
            else:
                src_asms, limits, bad_asm = [], "", True
            seen_lid.add(lid_s)
            analogies.append(_format_analogy_item(nid_s, lid_s, k_lbl, -neg_sc, th, shared, proj_set, nd, untrusted, src_asms, limits, bad_asm, cur_norms))
    return {"query": query, "exclude_project": excl_norm, "query_families": sorted(q_fams),
            "analogies": analogies, "candidates_scanned": scanned, "indexed": True, "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2)}


def _build_project_map(nodes: Sequence[_cg.Node], edges: Sequence[_cg.Edge]) -> dict[str, set[str]]:
    proj_sets = {n.id: _infer_node_projects(n) for n in nodes}
    gen_kids: dict[str, list[str]] = {}
    for e in edges:
        if e.kind == "generated": gen_kids.setdefault(e.src, []).append(e.dst)
    queue: collections.deque[str] = collections.deque(nid for nid, ps in proj_sets.items() if ps)
    while queue:
        src = queue.popleft()
        for dst in gen_kids.get(src, ()):
            d_ps = proj_sets.setdefault(dst, set())
            d_norm = {_norm_project(x) for x in d_ps}
            if added := [sp for sp in proj_sets[src] if (sp_n := _norm_project(sp)) and sp_n not in d_norm]:
                d_ps.update(added)
                queue.append(dst)
    return proj_sets


def _find_fallback(
    graph: _cg.ContextGraph, query: str, q_fams: set[str], q_tok_list: tuple[str, ...],
    excl_norm: str, cur_norms: set[str], eff_limit: int, snapshot: str | dict[str, Any] | None, t0: float,
) -> dict[str, Any]:
    nodes, edges = graph.list_nodes(limit=None, snapshot=snapshot), graph.find_edges(limit=None, snapshot=snapshot)
    node_map, proj_map = {n.id: n for n in nodes}, _build_project_map(nodes, edges)
    upstream_map = _cl._upstream_provenance_map(edges)
    asm_by_src: dict[str, list[str]] = {}
    for e in edges:
        if e.kind == "used" and e.role == "assumption": asm_by_src.setdefault(e.src, []).append(e.dst)
    rows: list[tuple[Any, ...]] = []
    latest_tool_idx: dict[str, int] = {}
    for nd in nodes:
        p, tags = _payload(nd), set(nd.tags)
        kind = str(p.get("kind") or nd.attrs.get("kind") or "").lower()
        lid = nd.logical_id or nd.id
        if kind in _sig.SKIP_KINDS or kind.endswith("_session") or (_sig.SKIP_TAGS & tags) or ".gate_cache" in lid: continue
        if not (fields := _sig.payload_fields(p)): continue
        sf = p.get("structural_families")
        sf_set = frozenset(str(f) for f in sf) if isinstance(sf, list) and sf else None
        k_lbl, prio = _node_prio(nd)
        row = (nd.id, lid, k_lbl, prio, proj_map.get(nd.id, set()), sf_set, fields, " ".join(fields)[:600].lower(), nd)
        if kind == "math_tool" and nd.logical_id:
            if (prev_i := latest_tool_idx.get(nd.logical_id)) is not None:
                rows[prev_i] = row
                continue
            latest_tool_idx[nd.logical_id] = len(rows)
        rows.append(row)
    scored, scanned = [], 0
    edge_by_src: dict[str, list[tuple[str, str]]] = {}
    for e in edges:
        edge_by_src.setdefault(e.src, []).append((e.kind, e.role))
    for nid, lid, k_lbl, prio, proj_set, sf_set, fields, low, nd in rows:
        if eff_limit == 0:
            break
        if _is_excluded(lid, nd.tags, proj_set, excl_norm):
            continue
        scanned += 1
        shared_fams: list[str] = []
        tok_hits = sum(1 for t in q_tok_list if t in low) if q_tok_list else 0
        if sf_set is not None:
            shared_fams = sorted(q_fams & sf_set)
        elif q_fams:
            cand_f = set(_sig.extract_structural_signature("", _payload(nd), graph_edges=edge_by_src.get(nid))["families"])
            shared_fams = sorted(q_fams & cand_f)
        if not shared_fams and tok_hits < (1 if len(q_tok_list) <= 2 else 2):
            continue
        sc = round(3.0 * len(shared_fams) + (0.5 if q_fams and len(shared_fams) == len(q_fams) else 0.0) + 0.4 * min(tok_hits, 8) + prio, 4)
        scored.append((sc, prio, lid, nid, nd, shared_fams, proj_set, tok_hits, k_lbl))
    scored.sort(key=lambda r: (-r[0], -r[1], r[2], r[3]))
    analogies, seen_lid, seen_title, rep_cache = [], set(), set(), {}
    for sc, _prio, lid, nid, nd, shared_fams, proj_set, th, k_lbl in scored:
        if len(analogies) >= eff_limit: break
        if lid in seen_lid: continue
        untrusted = _cl._is_untrusted_node(nd) or _cl._has_unreplicated_external_ancestor(graph, nid, node_map, upstream_map, snapshot=snapshot, rep_cache=rep_cache)
        if not untrusted:
            p = _payload(nd)
            proj_str = ", ".join(sorted(proj_set)) if proj_set else "unknown"
            tkey = (_norm_project(proj_str), str(p.get("title") or p.get("name") or p.get("text") or p.get("statement") or lid)[:120].casefold())
            if tkey in seen_title: continue
            seen_title.add(tkey)
            raw, bad_asm = [], False
            for aid in asm_by_src.get(nid, ()):
                a_nd = node_map.get(aid)
                if a_nd is None: raw.append(aid[:24])
                elif _cl._is_untrusted_node(a_nd) or _cl._has_unreplicated_external_ancestor(graph, aid, node_map, upstream_map, snapshot=snapshot, rep_cache=rep_cache):
                    bad_asm = True
                    raw.append(_cl._safe_node_summary(a_nd, untrusted=True))
                elif (lbl := str(_payload(a_nd).get("text") or _payload(a_nd).get("statement") or a_nd.logical_id or a_nd.id[:16]).strip()):
                    raw.append(lbl[:160])
            raw.extend(x[:160] for x in _sig.as_str_list(p.get("assumptions")))
            for k in ("input_condition", "input"):
                if isinstance(v := p.get(k), str) and v.strip(): raw.append(v.strip()[:160])
            src_asms, limits = list(dict.fromkeys(x for x in raw if x)), str(p.get("limits") or p.get("boundary") or "").strip()[:180]
        else:
            src_asms, limits, bad_asm = [], "", True
        seen_lid.add(lid)
        analogies.append(_format_analogy_item(nid, lid, k_lbl, sc, th, shared_fams, proj_set, nd, untrusted, src_asms, limits, bad_asm, cur_norms))
    return {"query": query, "exclude_project": excl_norm, "query_families": sorted(q_fams),
            "analogies": analogies, "candidates_scanned": scanned, "indexed": False, "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2)}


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
    q_fams, q_tok_list = set(q_sig["families"]), tuple(q_sig["tokens"])
    excl_norm = _norm_project(exclude_project)
    cur_norms = {n for n in (_norm_asm(a) for a in current_assumptions) if n}
    in_batch = getattr(graph, "_batch_depth", 0) > 0 or getattr(graph, "_batch_conn", None) is not None
    use_idx = (not in_batch) and hasattr(graph, "has_indexed_projection") and bool(graph.has_indexed_projection())
    if use_idx:
        res = _find_indexed(graph, query, q_fams, q_tok_list, excl_norm, cur_norms, fetch_limit, snapshot, n_cut, e_cut, t0)
    else:
        res = _find_fallback(graph, query, q_fams, q_tok_list, excl_norm, cur_norms, fetch_limit, snapshot, t0)
    if rerank_fn is not None and res["analogies"]:
        # Reranker sees ONLY post-exclusion, post-redaction dicts and cannot inject unverified external items.
        by_id = {a["node_id"]: a for a in res["analogies"]}
        reranked = rerank_fn(query, [dict(a) for a in res["analogies"]])
        kept = [by_id[str(it.get("node_id") or "")] for it in reranked if isinstance(it, dict) and str(it.get("node_id") or "") in by_id]
        seen_k = {a["node_id"] for a in kept}
        kept.extend(a for a in res["analogies"] if a["node_id"] not in seen_k)
        res["analogies"] = kept[:eff_limit]
        res["reranked"] = True
    res["exclude_project"] = exclude_project
    return res


def _reject_const(tok: str) -> Any: raise ValueError(f"CATALOG_NON_FINITE_CONSTANT:{tok}")


def _reject_float(s: str) -> float:
    if not math.isfinite(v := float(s)): raise ValueError(f"CATALOG_NON_FINITE_FLOAT:{s}")
    return v


def _check_json_depth(obj: Any, max_depth: int = 128) -> None:
    stack: list[tuple[Any, int]] = [(obj, 0)]
    while stack:
        cur, depth = stack.pop()
        if depth > max_depth: raise ValueError(f"CATALOG_JSON_DEPTH_EXCEEDED:{max_depth}")
        vals = cur.values() if isinstance(cur, dict) else (cur if isinstance(cur, list) else ())
        stack.extend((v, depth + 1) for v in vals if isinstance(v, (dict, list)))


def _summarize_sources(sources: Any) -> str:
    if isinstance(sources, str): return sources.strip()
    if not isinstance(sources, list): return ""
    refs: list[str] = []
    for s in sources[:4]:
        if isinstance(s, dict):
            head = ":".join(str(s.get(k) or "").strip() for k in ("project", "path", "symbol") if str(s.get(k) or "").strip())
            if s.get("line"): head = f"{head}#L{s['line']}" if head else f"L{s['line']}"
            if head: refs.append(head)
        elif str(s).strip(): refs.append(str(s).strip())
    return "; ".join(refs)


def ingest_math_tool_catalog(
    graph: _cg.ContextGraph, catalog_json_path: str | Path, *, catalog_tag: str = "math_tool",
) -> dict[str, Any]:
    """Idempotently ingest a generic JSON math-tool/lemma catalog with trust preservation & strict JSON checks."""
    path = Path(catalog_json_path)
    try:
        parsed = json.loads(path.read_bytes().decode("utf-8"), parse_constant=_reject_const, parse_float=_reject_float)
    except RecursionError as exc:
        raise ValueError("CATALOG_JSON_DEPTH_EXCEEDED") from exc
    _check_json_depth(parsed, max_depth=128)
    if isinstance(parsed, list): entries, version = parsed, ""
    elif isinstance(parsed, dict):
        version = str(parsed.get("version") or "")
        entries = next((parsed[k] for k in ("cards", "tools", "items") if isinstance(parsed.get(k), list)), None)
        if entries is None: raise ValueError("CATALOG_MISSING_LIST: expected 'cards', 'tools', or 'items'")
    else: raise ValueError(f"CATALOG_INVALID_ROOT: expected dict or list, got {type(parsed).__name__}")
    latest_by_lid: dict[str, _cg.Node] = {n.logical_id: n for n in graph.list_nodes(limit=None) if n.logical_id}
    existing_edges = {(e.src, e.dst, e.kind, e.role) for e in graph.find_edges(limit=None)}
    stats = {"nodes_created": 0, "nodes_reused": 0, "edges_created": 0, "edges_reused": 0, "blobs_stored": 0}
    tool_nids, pending_parts, fam_cov = {}, [], {}
    with (graph.batch() if hasattr(graph, "batch") else contextlib.nullcontext()):
        for idx, entry in enumerate(entries, 1):
            if not isinstance(entry, dict): raise ValueError(f"CATALOG_INVALID_ENTRY:{idx}: expected dict, got {type(entry).__name__}")
            tid = str(entry.get("id") or entry.get("tool_id") or f"tool_{idx:04d}").strip()
            title = str(entry.get("title") or entry.get("name") or tid).strip()
            aliases, steps = _sig.as_str_list(entry.get("aliases")), _sig.as_str_list(entry.get("steps"))
            obstruction = str(entry.get("obstruction") or entry.get("operation") or "").strip()
            input_cond = str(entry.get("input_condition") or entry.get("input") or "").strip()
            operator = str(entry.get("operator") or entry.get("statement") or " | ".join(steps)).strip()
            guarantees = str(entry.get("guarantees") or entry.get("output") or "").strip()
            boundary = str(entry.get("boundary") or entry.get("limits") or "").strip()
            source_ref = str(entry.get("source_ref") or _summarize_sources(entry.get("sources"))).strip()
            assumptions = _sig.as_str_list(entry.get("assumptions")) or ([input_cond] if input_cond else [])
            entry_tags = _sig.as_str_list(entry.get("tags"))
            ext_status = str(entry.get("external_status") or "").strip()
            is_untrusted = bool(entry.get("untrusted_data") is True or ext_status.upper() == "EXTERNAL_CLAIM" or "external_link" in entry_tags)
            extra_tags = tuple(t for t in _TRUST_TAGS if t in entry_tags or (t == "external_link" and is_untrusted))
            payload: dict[str, Any] = {
                "kind": "math_tool", "tool_id": tid, "title": title, "aliases": aliases, "obstruction": obstruction,
                "input_condition": input_cond, "operator": operator, "steps": steps, "guarantees": guarantees,
                "boundary": boundary, "limits": boundary, "assumptions": assumptions,
                "example": str(entry.get("example") or ""), "evidence": str(entry.get("evidence") or ""),
                "source_ref": source_ref, "tool_kind": str(entry.get("kind") or ""), "project": "math_tools",
                "catalog_version": version,
            }
            if is_untrusted: payload["untrusted_data"] = True
            if ext_status: payload["external_status"] = ext_status
            fams = _sig.extract_structural_signature("", payload)["families"]
            payload["structural_families"] = fams
            for fam in fams: fam_cov[fam] = fam_cov.get(fam, 0) + 1
            entry_bytes = json.dumps(entry, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
            fp = hashlib.sha256(entry_bytes).hexdigest()
            bref = graph.store_blob(entry_bytes)
            if graph.restore_blob(bref) != entry_bytes: raise ValueError(f"BLOB_ROUNDTRIP_MISMATCH:{tid}:{bref}")
            stats["blobs_stored"] += 1
            lid = f"math_tool:{tid}"
            old_nd, old_ok = latest_by_lid.get(lid), False
            if old_nd is not None:
                op = _payload(old_nd)
                old_ok = (str(old_nd.attrs.get("content_fingerprint") or "") == fp
                          and bool(op.get("untrusted_data")) == is_untrusted
                          and str(op.get("external_status") or "") == ext_status
                          and all((t in old_nd.tags) == (t in extra_tags) for t in _TRUST_TAGS))
            if old_ok and old_nd is not None:
                nid = old_nd.id
                stats["nodes_reused"] += 1
            else:
                tags = tuple(dict.fromkeys((catalog_tag, "math_tool") + extra_tags))
                n_attrs: dict[str, Any] = {"kind": "math_tool", "project": "math_tools", "content_fingerprint": fp}
                if old_nd is not None:
                    prev_ver = old_nd.attrs.get("catalog_version")
                    n_attrs["previous_node_id"] = old_nd.id
                    n_attrs["catalog_version"] = (prev_ver if isinstance(prev_ver, int) and not isinstance(prev_ver, bool) else 0) + 1
                else:
                    n_attrs["catalog_version"] = 1
                nd = graph.add_node(payload=payload, logical_id=lid, media_type="application/json", blob_ref=bref, tags=tags, attrs=n_attrs)
                nid, latest_by_lid[lid] = nd.id, nd
                stats["nodes_created"] += 1
            tool_nids[tid] = nid
            if parts := (_sig.as_str_list(entry.get("parts")) + _sig.as_str_list(entry.get("origins"))):
                pending_parts.append((nid, list(dict.fromkeys(parts))))
        for asm_nid, parts in pending_parts:
            for part_id in parts:
                if (part_nid := tool_nids.get(part_id)) is None: continue
                ekey = (asm_nid, part_nid, "derived_from", "part")
                if ekey in existing_edges: stats["edges_reused"] += 1
                else:
                    graph.add_edge(asm_nid, part_nid, "derived_from", role="part")
                    existing_edges.add(ekey)
                    stats["edges_created"] += 1
    return {"catalog_path": str(path), "version": version, "tools_seen": len(entries), **stats, "family_coverage": dict(sorted(fam_cov.items()))}
