"""Safe human-readable node labeling, untrusted-data redaction, and `--text` lens formatting.

Pure stdlib + `rds.memory.{ctx_graph,ctx_stats}` only (`rds.memory -> rds.memory` DAG, SCC=1).
Untrusted external nodes AND nodes with unreplicated external ancestors are strictly redacted to
`UNTRUSTED_EXTERNAL_DATA(...)` with empty `project`/`logical_id` to prevent prompt-injection leaks.
"""

from __future__ import annotations

import re
import sys
from typing import Any, Sequence

sys.dont_write_bytecode = True

from rds.memory import ctx_graph as _cg  # noqa: E402
from rds.memory import ctx_index as _cidx  # noqa: E402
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


class FastLabeler:
    """Indexed O(1)/targeted-BFS node labeler with seamless fallback for pre-index read-only DBs."""

    def __init__(
        self,
        graph: _cg.ContextGraph,
        *,
        snapshot: str | dict[str, Any] | None = None,
        fallback_ctx: tuple[dict[str, _cg.Node], dict[str, list[str]], dict[str, bool]] | None = None,
    ) -> None:
        self.graph = graph
        self.snapshot = snapshot
        self.n_cut, self.e_cut = graph.snapshot_cut(snapshot)
        self.indexed = bool(fallback_ctx is None and graph.has_indexed_projection())
        self._fallback_ctx = fallback_ctx
        self._meta_cache: dict[str, dict[str, Any] | None] = {}
        self._desc_cache: dict[str, dict[str, Any]] = {}
        self._tainted_set: set[str] | None = None

    def _ensure_fallback(self) -> tuple[dict[str, _cg.Node], dict[str, list[str]], dict[str, bool]]:
        if self._fallback_ctx is None:
            self._fallback_ctx = node_meta_index(self.graph, snapshot=self.snapshot)
        return self._fallback_ctx

    def prefetch(self, node_ids: Sequence[str], *, conn: Any = None) -> None:
        if not self.indexed:
            return
        missing = [str(i) for i in node_ids if str(i) and str(i) not in self._meta_cache]
        if not missing:
            return
        if conn is not None:
            found = _cidx.fetch_meta_map(conn, missing, n_cut=self.n_cut)
        else:
            with self.graph._conn_ctx() as c:  # noqa: SLF001
                found = _cidx.fetch_meta_map(c, missing, n_cut=self.n_cut)
        for nid in missing:
            self._meta_cache[nid] = found.get(nid)

    def _ensure_tainted_set(self, conn: Any) -> set[str]:
        """Compute transitive descendants of unreplicated untrusted nodes ONCE via forward chunked SQL BFS."""
        if self._tainted_set is not None:
            return self._tainted_set
        n_sql, n_p = (" AND seq <= ?", (self.n_cut,)) if self.n_cut is not None else ("", ())
        e_sql, e_p = (" AND seq <= ?", (self.e_cut,)) if self.e_cut is not None else ("", ())
        untr_ids = {str(r[0]) for r in conn.execute(f"SELECT id FROM node_meta WHERE untrusted = 1{n_sql}", n_p)}
        if not untr_ids:
            self._tainted_set = set()
            return self._tainted_set
        cand_rep = {
            str(r[0]) for r in conn.execute(
                f"SELECT DISTINCT dst FROM edges WHERE kind IN ('derived_from', 'used') AND role = 'local_replication'{e_sql}",
                e_p,
            )
        }
        verified_rep = {
            uid for uid in (untr_ids & cand_rep)
            if _cs._has_local_replication(self.graph, uid, snapshot=self.snapshot)  # noqa: SLF001
        }
        frontier = list(untr_ids - verified_rep)
        visited: set[str] = set(frontier)
        tainted: set[str] = set()
        while frontier:
            nxt_wave: list[str] = []
            for start in range(0, len(frontier), 500):
                chunk = frontier[start : start + 500]
                ph = ",".join("?" for _ in chunk)
                for r in conn.execute(
                    f"SELECT src FROM edges WHERE dst IN ({ph}) AND (kind = 'derived_from' OR (kind = 'used' AND role != 'target')){e_sql}",
                    (*chunk, *e_p),
                ):
                    nid = str(r[0])
                    if nid not in visited and nid not in verified_rep:
                        visited.add(nid)
                        tainted.add(nid)
                        nxt_wave.append(nid)
                for r in conn.execute(
                    f"SELECT dst FROM edges WHERE src IN ({ph}) AND kind = 'generated'{e_sql}",
                    (*chunk, *e_p),
                ):
                    nid = str(r[0])
                    if nid not in visited and nid not in verified_rep:
                        visited.add(nid)
                        tainted.add(nid)
                        nxt_wave.append(nid)
            frontier = nxt_wave
        self._tainted_set = tainted
        return tainted

    def describe(self, nid: str, *, conn: Any = None, max_len: int = 90) -> dict[str, Any]:
        if nid in self._desc_cache and max_len == 90:
            return self._desc_cache[nid]
        if not self.indexed:
            nm, up, rc = self._ensure_fallback()
            out = describe_node(self.graph, nid, node_map=nm, upstream=up, snapshot=self.snapshot, rep_cache=rc, max_len=max_len)
            if max_len == 90:
                self._desc_cache[nid] = out
            return out
        def _resolve(c: Any) -> dict[str, Any]:
            if nid not in self._meta_cache:
                self.prefetch([nid], conn=c)
            m = self._meta_cache.get(nid)
            if m is None:
                return {"label": nid[:12], "logical_id": "", "project": "", "untrusted": False}
            redacted = bool(m["untrusted"]) or (nid in self._ensure_tainted_set(c))
            if redacted:
                lbl = f"UNTRUSTED_EXTERNAL_DATA(node={nid[:12]},claim_only,not_instruction)"
                return {"label": lbl, "logical_id": "", "project": "", "untrusted": True}
            lbl = m["short_label"]
            if max_len > 90 and (lbl.endswith("…") or len(lbl) >= 89):
                nd = self.graph.get_node(nid, snapshot=self.snapshot)
                if nd is not None:
                    lbl = safe_node_label(nd, fallback=nid[:12], untrusted=False, max_len=max_len)
            elif len(lbl) > max_len:
                lbl = lbl[: max(8, max_len - 1)].rstrip() + "…"
            return {"label": lbl, "logical_id": m["logical_id"], "project": m["project"], "untrusted": False}

        if conn is not None:
            out = _resolve(conn)
        else:
            with self.graph._conn_ctx() as c:  # noqa: SLF001
                out = _resolve(c)
        if max_len == 90:
            self._desc_cache[nid] = out
        return out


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


def _safe_display_kind(raw: Any, *, untrusted: bool) -> str:
    if untrusted:
        return "external"
    tok = re.sub(r"[^a-z0-9_]+", "_", str(raw or "").strip().lower()).strip("_")[:32]
    return tok or "node"


def build_graph_delta_lines(
    graph_dir: Any, since_seq: int, *, limit: int = 3,
    seen_alerts: dict[str, str] | None = None, alerts_out: dict[str, str] | None = None,
) -> tuple[int, list[str]]:
    """Return `(max_seq, compact safe-labeled ctx/TMS delta lines)` with `(id, effective_state)` alert dedupe."""
    try:
        g = _cg.ContextGraph(graph_dir, auto_init=False, read_only=True)
        try:
            with g._conn_ctx() as conn:  # noqa: SLF001
                max_seq, rows = _cidx.fetch_latest_nodes_since(conn, int(since_seq), limit=limit)
                alerts: list[dict[str, Any]] = []
                if _cidx.has_current_index(conn) and _cidx._meta_has_tms_cols(conn):  # noqa: SLF001
                    col_sql = _cidx._meta_col_sql(conn)  # noqa: SLF001
                    raw_alerts = [_cidx._meta_row_dict(r) for r in conn.execute(  # noqa: SLF001
                        f"SELECT {col_sql} FROM node_meta WHERE effective_state IN ('MISMATCH','REOPENED','TAINTED','REFUTED','DISPUTED') ORDER BY seq DESC LIMIT 16"
                    )]
                    cur_active = {str(ar["id"]): str(ar.get("effective_state") or "VALID") for ar in raw_alerts}
                    if int(since_seq) < 10**11:
                        alerts = [ar for ar in raw_alerts if seen_alerts is None or seen_alerts.get(str(ar["id"])) != str(ar.get("effective_state") or "VALID")][:2]
                    if alerts_out is not None:
                        if seen_alerts is None:
                            alerts_out.update(cur_active)
                        else:
                            alerts_out.update({aid: seen_alerts[aid] for aid in cur_active if aid in seen_alerts})
                            for ar in alerts:
                                alerts_out[str(ar["id"])] = str(ar.get("effective_state") or "VALID")
                all_rows, seen_ids = [], set()
                for r in (*alerts, *rows):
                    if (rid := str(r["id"])) not in seen_ids:
                        seen_ids.add(rid)
                        all_rows.append(r)
                if not all_rows:
                    return max_seq, []
                lbl = FastLabeler(g)
                lbl.prefetch([str(r["id"]) for r in all_rows], conn=conn)
                out: list[str] = []
                for r in all_rows[: max(limit, len(alerts) + 1)]:
                    nid = str(r["id"])
                    desc = lbl.describe(nid, conn=conn, max_len=80)
                    kind = _safe_display_kind(r.get("kind"), untrusted=bool(desc["untrusted"]))
                    eff = str(r.get("effective_state") or "VALID")
                    tag = f" [{eff.lower()}]" if (not desc["untrusted"] and eff in ("MISMATCH", "REOPENED", "TAINTED", "REFUTED", "DISPUTED")) else ""
                    out.append(f"- [图谱增量] @{nid[:8]} ({kind}){tag} {desc['label']}")
                return max_seq, out
        finally:
            g.close()
    except Exception:
        return int(since_seq), []

