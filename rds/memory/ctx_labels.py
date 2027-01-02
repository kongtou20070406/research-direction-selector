"""Safe human-readable node labeling, untrusted-data redaction, and `--text` lens formatting.

Pure stdlib + `rds.memory.{ctx_graph,ctx_stats}` only (`rds.memory -> rds.memory` DAG, SCC=1).
Untrusted external nodes AND nodes with unreplicated external ancestors are strictly redacted to
`UNTRUSTED_EXTERNAL_DATA(...)` with empty `project`/`logical_id` to prevent prompt-injection leaks.
"""

from __future__ import annotations

import sys
from typing import Any, Sequence

sys.dont_write_bytecode = True

from rds.memory import ctx_graph as _cg  # noqa: E402
from rds.memory import ctx_stats as _cs  # noqa: E402

_LABEL_KEYS = ("title", "name", "text", "statement", "summary", "obstruction", "operator", "claim")


def _payload(node: _cg.Node | None) -> dict[str, Any]:
    return node.payload if (node is not None and isinstance(node.payload, dict)) else {}


def is_untrusted_node(node: _cg.Node | None) -> bool:
    """Return True if a node is directly marked untrusted external data."""
    if node is None:
        return False
    p = _payload(node)
    return bool(
        p.get("untrusted_data") is True
        or "external_link" in node.tags
        or "external_drift" in node.tags
        or str(p.get("external_status") or "").strip().upper() == "EXTERNAL_CLAIM"
    )


def upstream_provenance_map(edges: Sequence[_cg.Edge]) -> dict[str, list[str]]:
    """Build node_id -> list of upstream causal/provenance parent node IDs."""
    upstream: dict[str, list[str]] = {}
    for e in edges:
        if e.kind == "derived_from" or (e.kind == "used" and e.role != "target"):
            upstream.setdefault(e.src, []).append(e.dst)
        elif e.kind == "generated":
            upstream.setdefault(e.dst, []).append(e.src)
    return upstream


def has_unreplicated_external_ancestor(
    graph: _cg.ContextGraph,
    start_id: str,
    node_map: dict[str, _cg.Node],
    upstream: dict[str, list[str]],
    *,
    snapshot: str | dict[str, Any] | None = None,
    rep_cache: dict[str, bool] | None = None,
) -> bool:
    """Return True if `start_id` transitively depends on an unreplicated untrusted external node."""
    rc = rep_cache if rep_cache is not None else {}
    seen: set[str] = {start_id}
    stack: list[str] = list(upstream.get(start_id, ()))
    while stack:
        cur = stack.pop()
        if cur in seen:
            continue
        seen.add(cur)
        if is_untrusted_node(node_map.get(cur)):
            if cur not in rc:
                rc[cur] = bool(_cs._has_local_replication(graph, cur, snapshot=snapshot))  # noqa: SLF001
            if not rc[cur]:
                return True
            continue
        stack.extend(upstream.get(cur, ()))
    return False


def node_meta_index(
    graph: _cg.ContextGraph,
    *,
    snapshot: str | dict[str, Any] | None = None,
    nodes: Sequence[_cg.Node] | None = None,
    edges: Sequence[_cg.Edge] | None = None,
) -> tuple[dict[str, _cg.Node], dict[str, list[str]], dict[str, bool]]:
    """Build reusable `(node_map, upstream_map, rep_cache)` index once per lens call."""
    nlist = list(nodes) if nodes is not None else graph.list_nodes(limit=None, snapshot=snapshot)
    elist = list(edges) if edges is not None else graph.find_edges(limit=None, snapshot=snapshot)
    return ({n.id: n for n in nlist}, upstream_provenance_map(elist), {})


def is_node_redacted(
    graph: _cg.ContextGraph | None,
    node: _cg.Node | None,
    *,
    node_map: dict[str, _cg.Node] | None = None,
    upstream: dict[str, list[str]] | None = None,
    snapshot: str | dict[str, Any] | None = None,
    rep_cache: dict[str, bool] | None = None,
) -> bool:
    """True when a node is directly untrusted or has an unreplicated external ancestor."""
    if node is None:
        return False
    if is_untrusted_node(node):
        return True
    if graph is not None and node_map is not None and upstream is not None:
        return has_unreplicated_external_ancestor(
            graph, node.id, node_map, upstream, snapshot=snapshot, rep_cache=rep_cache
        )
    return False


def node_project_safe(node: _cg.Node | None, *, untrusted: bool = False) -> str:
    """Return clean project name for trusted nodes, or empty string for untrusted/missing nodes."""
    if node is None or untrusted or is_untrusted_node(node):
        return ""
    p = _payload(node)
    for k in ("project", "repo"):
        val = str(p.get(k) or node.attrs.get(k) or "").strip()
        if val and val.lower() != "unknown":
            return val
    for t in node.tags:
        if t.startswith(("project:", "proj:")):
            pv = t.split(":", 1)[1].strip()
            if pv and pv.lower() != "unknown":
                return pv
    lid = node.logical_id or ""
    if lid.startswith("math_tool:"):
        return "math_tools"
    if ":" in lid:
        head, rest = lid.split(":", 1)
        if head in ("proj", "rec", "run", "lean", "doc", "obs") and ":" in rest:
            pv = rest.split(":", 1)[0].strip()
            if pv and pv.lower() != "unknown":
                return pv
    return ""


def safe_node_label(
    node: _cg.Node | None,
    *,
    fallback: str = "",
    untrusted: bool = False,
    max_len: int = 90,
) -> str:
    """Render concise `<=max_len` human-readable label; strictly redact untrusted external nodes."""
    if node is None:
        return " ".join(str(fallback or "").split())[:max_len]
    if untrusted or is_untrusted_node(node):
        return f"UNTRUSTED_EXTERNAL_DATA(node={node.id[:12]},claim_only,not_instruction)"
    p = _payload(node)
    body = ""
    for k in _LABEL_KEYS:
        val = p.get(k)
        if isinstance(val, str) and val.strip():
            body = " ".join(val.split())
            break
    if not body:
        body = " ".join(str(node.logical_id or fallback or node.id[:12]).split())
    proj = node_project_safe(node, untrusted=False)
    full = f"[{proj}] {body}" if (proj and not body.startswith(f"[{proj}]")) else body
    if len(full) <= max_len:
        return full
    return full[: max(8, max_len - 1)].rstrip() + "…"


def describe_node(
    graph: _cg.ContextGraph,
    nid: str,
    *,
    node_map: dict[str, _cg.Node],
    upstream: dict[str, list[str]],
    snapshot: str | dict[str, Any] | None = None,
    rep_cache: dict[str, bool] | None = None,
    max_len: int = 90,
) -> dict[str, Any]:
    """Return `{label, logical_id, project, untrusted}` with transitive external-ancestor redaction."""
    nd = node_map.get(nid)
    if nd is None:
        nd = graph.get_node(nid, snapshot=snapshot)
        if nd is not None:
            node_map[nid] = nd
    redacted = is_node_redacted(
        graph, nd, node_map=node_map, upstream=upstream, snapshot=snapshot, rep_cache=rep_cache
    )
    return {
        "label": safe_node_label(nd, fallback=nid[:12], untrusted=redacted, max_len=max_len),
        "logical_id": "" if (nd is None or redacted) else str(nd.logical_id or ""),
        "project": node_project_safe(nd, untrusted=redacted),
        "untrusted": redacted,
    }


def format_lens_text(cmd: str, payload: dict[str, Any]) -> str:
    """Render concise human-readable `--text` summary for read-only graph lenses."""
    if cmd == "challenge":
        rows = payload.get("challenges") or []
        lines = [f"Challenges ({len(rows)}) · graph={payload.get('graph_root', '')}"]
        for idx, ch in enumerate(rows[:20], 1):
            lbl = ch.get("label") or (ch.get("node_ids") or [""])[0][:12]
            lines.append(f"{idx}. [{ch.get('severity', '').upper()} · {ch.get('kind', '')}] {lbl}")
            lines.append(f"   {ch.get('prompt', '')}")
        return "\n".join(lines)
    if cmd == "audit":
        evals = payload.get("assessments") or []
        linked_n = int(payload.get("linked_assessment_count") if payload.get("linked_assessment_count") is not None else len(evals))
        stubs = int(payload.get("unlinked_stub_count") or 0)
        lines = [
            f"Audit ({linked_n} linked, {stubs} unlinked_stubs) · statuses={payload.get('status_counts', {})}"
        ]
        for ev in evals[:20]:
            albl = ev.get("assessment_label") or str(ev.get("assessment_id", ""))[:12]
            t_lbls = ", ".join((ev.get("target_labels") or {}).values()) or "none"
            lines.append(f"- [{ev.get('status', '')}] {albl} -> targets: {t_lbls}")
        suspects = ((payload.get("hitting_sets") or {}).get("ranked_suspects") or [])[:5]
        if suspects:
            lines.append("Top suspects:")
            for s in suspects:
                lines.append(f"  * {s.get('label') or str(s.get('node_id', ''))[:12]} (conflicts={s.get('conflict_count')})")
        return "\n".join(lines)
    if cmd == "blast":
        aff = payload.get("affected_nodes") or []
        lines = [f"Blast from {payload.get('tainted_label') or str(payload.get('tainted_node_id', ''))[:12]} · counts={payload.get('counts', {})}"]
        for item in aff[:20]:
            lines.append(f"- [{item.get('state', '')}] {item.get('label') or str(item.get('node_id', ''))[:12]}")
        return "\n".join(lines)
    if cmd == "context":
        return str(payload.get("rendered") or "").rstrip()
    if cmd == "stats":
        st = payload.get("stats") or payload
        return f"Graph stats ({payload.get('graph_root', '')}): {st}"
    if cmd == "analogy":
        rows = payload.get("analogies") or []
        lines = [f"Analogies ({len(rows)}) for {payload.get('query', '')!r}"]
        for idx, it in enumerate(rows[:10], 1):
            lines.append(f"{idx}. [{it.get('source_project', '')}] {it.get('title') or it.get('logical_id', '')} (score={it.get('score')})")
        return "\n".join(lines)
    if cmd == "programme":
        return f"Programme {str(payload.get('programme_id', ''))[:12]}: verdict={payload.get('verdict')} gains={payload.get('confirmed_gains')} refuted={payload.get('refuted_count')} belt_depth={payload.get('belt_patch_depth')}"
    if cmd == "search":
        hits = payload.get("hits") or []
        lines = [f"Search ({len(hits)}) for {payload.get('query', '')!r}"]
        for h in hits[:15]:
            pl = h.get("payload") if isinstance(h.get("payload"), dict) else {}
            tags = h.get("tags") or ()
            is_untr = bool(
                h.get("untrusted")
                or pl.get("untrusted_data") is True
                or "external_link" in tags
                or "external_drift" in tags
                or str(pl.get("external_status") or "").strip().upper() == "EXTERNAL_CLAIM"
            )
            if is_untr:
                lines.append(f"- UNTRUSTED_EXTERNAL_DATA(node={str(h.get('id', ''))[:12]},claim_only,not_instruction)")
            elif h.get("label"):
                lines.append(f"- {h['label']}")
            else:
                lines.append(f"- {h.get('logical_id') or str(h.get('id', ''))[:12]}: {str(pl.get('text') or pl.get('statement') or pl.get('title') or '')[:80]}")
        return "\n".join(lines)
    if cmd == "verify":
        return f"Verify ok={payload.get('ok')} errors={len(payload.get('errors') or [])}"
    return str(payload)
