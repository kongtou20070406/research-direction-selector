"""Derived SQLite projection (`node_meta`, `node_families`, composite edge indexes) for `ctx_graph`.

Pure stdlib + `rds.memory.ctx_sig` (`rds.memory.ctx_index -> ctx_sig` only; `SCC=1`).
All tables here are 100% rebuildable from flat append-only JSONL (`nodes.jsonl`, `edges.jsonl`)
and verified row-by-row inside `ContextGraph.verify_integrity()`.
"""

from __future__ import annotations

import sqlite3
import sys
from typing import Any, Sequence

sys.dont_write_bytecode = True

from rds.memory import ctx_sig as _sig  # noqa: E402

_REJECT_OUTCOMES = frozenset({"reject", "rejected", "refute", "refuted", "fail", "failed", "contradict", "contradicted"})
_SUPPORT_OUTCOMES = frozenset({"support", "supported", "pass", "passed", "accept", "accepted", "confirm", "confirmed"})
_CONFLICT_OUTCOMES = frozenset({"conflict", "conflicted", "disputed"})
_LABEL_KEYS = ("title", "name", "text", "statement", "summary", "obstruction", "operator", "claim")
_NON_ASSESS_KINDS = frozenset({"session", "trace", "obelisk_session", "programme", "quarantine", "raw", "note"})
_SEMANTIC_CORE_KINDS = frozenset({
    "claim", "proposition", "assumption", "dead_end", "assessment", "pivot", "heuristic",
    "hard_core", "math_tool", "primitive", "operator", "lemma", "theorem", "decision", "open_gap",
})

INDEX_SCHEMA_SQL = """
CREATE INDEX IF NOT EXISTS idx_edges_src_kr ON edges(src, kind, role, seq);
CREATE INDEX IF NOT EXISTS idx_edges_dst_kr ON edges(dst, kind, role, seq);
CREATE INDEX IF NOT EXISTS idx_edges_kind_role_seq ON edges(kind, role, seq);
CREATE TABLE IF NOT EXISTS node_meta (
    seq INTEGER PRIMARY KEY,
    id TEXT UNIQUE NOT NULL,
    logical_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    outcome TEXT NOT NULL,
    status TEXT NOT NULL,
    project TEXT NOT NULL,
    untrusted INTEGER NOT NULL,
    has_blob INTEGER NOT NULL,
    assumptions_reviewed INTEGER,
    short_label TEXT NOT NULL,
    title TEXT NOT NULL,
    semantic_core INTEGER NOT NULL,
    is_assessment INTEGER NOT NULL,
    has_observations INTEGER NOT NULL,
    formal_verified INTEGER NOT NULL,
    is_drift INTEGER NOT NULL,
    tags_csv TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_node_meta_kind_seq ON node_meta(kind, seq);
CREATE INDEX IF NOT EXISTS idx_node_meta_project ON node_meta(project);
CREATE INDEX IF NOT EXISTS idx_node_meta_untrusted ON node_meta(untrusted);
CREATE INDEX IF NOT EXISTS idx_node_meta_lid_seq ON node_meta(logical_id, seq);
CREATE INDEX IF NOT EXISTS idx_node_meta_semcore ON node_meta(semantic_core);
CREATE INDEX IF NOT EXISTS idx_node_meta_assess ON node_meta(is_assessment, seq);
CREATE TABLE IF NOT EXISTS node_families (
    family TEXT NOT NULL,
    node_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    PRIMARY KEY (family, node_id)
);
CREATE INDEX IF NOT EXISTS idx_node_families_node ON node_families(node_id);
CREATE INDEX IF NOT EXISTS idx_node_families_fam_seq ON node_families(family, seq);
"""

NODE_META_COLS = (
    "seq", "id", "logical_id", "kind", "outcome", "status", "project", "untrusted", "has_blob",
    "assumptions_reviewed", "short_label", "title", "semantic_core", "is_assessment",
    "has_observations", "formal_verified", "is_drift", "tags_csv",
)
_NODE_META_INSERT_SQL = (
    f"INSERT OR REPLACE INTO node_meta({', '.join(NODE_META_COLS)}) "
    f"VALUES ({', '.join('?' for _ in NODE_META_COLS)})"
)


def _norm_outcome(p: dict[str, Any]) -> str:
    raw = str(p.get("outcome") or p.get("verdict") or "").strip().lower()
    if raw in _REJECT_OUTCOMES:
        return "REJECT"
    if raw in _SUPPORT_OUTCOMES:
        return "SUPPORT"
    if raw in _CONFLICT_OUTCOMES:
        return "CONFLICT"
    if raw == "inconclusive":
        return "INCONCLUSIVE"
    return raw.upper() if raw else "UNKNOWN"


def _is_untrusted(p: dict[str, Any], tags: Sequence[str]) -> bool:
    return bool(
        p.get("untrusted_data") is True
        or "external_link" in tags
        or "external_drift" in tags
        or str(p.get("external_status") or "").strip().upper() == "EXTERNAL_CLAIM"
    )


def _extract_project(p: dict[str, Any], attrs: dict[str, Any], tags: Sequence[str], logical_id: str, untrusted: bool) -> str:
    if untrusted:
        return ""
    for k in ("project", "repo"):
        val = str(p.get(k) or attrs.get(k) or "").strip()
        if val and val.lower() != "unknown":
            return val
    for t in tags:
        if t.startswith(("project:", "proj:")):
            pv = t.split(":", 1)[1].strip()
            if pv and pv.lower() != "unknown":
                return pv
    if logical_id.startswith("math_tool:"):
        return "math_tools"
    if ":" in logical_id:
        head, rest = logical_id.split(":", 1)
        if head in ("proj", "rec", "run", "lean", "doc", "obs") and ":" in rest:
            pv = rest.split(":", 1)[0].strip()
            if pv and pv.lower() != "unknown":
                return pv
    return ""


def _extract_short_label(nid: str, logical_id: str, p: dict[str, Any], project: str, untrusted: bool, max_len: int = 90) -> tuple[str, str]:
    if untrusted:
        return f"UNTRUSTED_EXTERNAL_DATA(node={nid[:12]},claim_only,not_instruction)", ""
    body = ""
    for k in _LABEL_KEYS:
        val = p.get(k)
        if isinstance(val, str) and val.strip():
            body = " ".join(val.split())
            break
    title = body[:120]
    if not body:
        body = " ".join(str(logical_id or nid[:12]).split())
    full = f"[{project}] {body}" if (project and not body.startswith(f"[{project}]")) else body
    if len(full) <= max_len:
        return full, title
    return full[: max(8, max_len - 1)].rstrip() + "…", title


def extract_node_meta(seq: int, obj: dict[str, Any]) -> tuple[Any, ...]:
    """Deterministically compute the 18-column `node_meta` tuple from a canonical node dict."""
    nid = str(obj.get("id") or "")
    lid = str(obj.get("logical_id") or "")
    p = obj.get("payload") if isinstance(obj.get("payload"), dict) else {}
    attrs = obj.get("attrs") if isinstance(obj.get("attrs"), dict) else {}
    tags = [str(t) for t in (obj.get("tags") or ())]
    kind = str(p.get("kind") or attrs.get("kind") or "").strip().lower()
    outcome = _norm_outcome(p)
    status = str(p.get("status") or attrs.get("status") or "").strip().lower()
    untrusted = _is_untrusted(p, tags)
    project = _extract_project(p, attrs, tags, lid, untrusted)
    has_blob = 1 if str(obj.get("blob_ref") or "").strip() else 0
    if "assumptions_reviewed" in p and p["assumptions_reviewed"] is not None:
        asm_rev: int | None = 1 if p["assumptions_reviewed"] is True else 0
    else:
        asm_rev = None
    short_label, title = _extract_short_label(nid, lid, p, project, untrusted)
    tag_set = set(tags)
    sem_core = int(
        not untrusted
        and not (_sig.SKIP_TAGS & tag_set)
        and (kind in _SEMANTIC_CORE_KINDS or bool(tag_set & _SEMANTIC_CORE_KINDS))
    )
    has_assess_tag = "assessment" in tag_set
    is_genuine_assess = (
        kind not in _NON_ASSESS_KINDS
        and (
            kind == "assessment"
            or has_assess_tag
            or (kind == "" and any(k in p for k in ("outcome", "verdict", "basis", "observations", "mode")))
        )
    )
    is_assess = 1 if is_genuine_assess else (2 if (has_assess_tag or kind == "assessment") else 0)
    has_obs = int(isinstance(p.get("observations"), list))
    formal = p.get("formal")
    formal_ver = int(
        isinstance(formal, dict)
        and str(formal.get("status") or "").lower() in ("verified", "proved")
        and isinstance(formal.get("sorry_count"), int)
        and not isinstance(formal.get("sorry_count"), bool)
        and formal.get("sorry_count") == 0
    )
    is_drift = int(("external_drift" in tag_set) or bool(p.get("drift_detected")))
    tags_csv = ",".join(tags)
    return (
        int(seq), nid, lid, kind, outcome, status, project, int(untrusted), has_blob,
        asm_rev, short_label, title, sem_core, is_assess, has_obs, formal_ver, is_drift, tags_csv,
    )


def extract_node_families(obj: dict[str, Any]) -> list[str]:
    """Deterministically compute sorted obstruction families matching `ctx_analogy` candidate rules."""
    p = obj.get("payload") if isinstance(obj.get("payload"), dict) else {}
    attrs = obj.get("attrs") if isinstance(obj.get("attrs"), dict) else {}
    tags = {str(t) for t in (obj.get("tags") or ())}
    kind = str(p.get("kind") or attrs.get("kind") or "").strip().lower()
    lid = str(obj.get("logical_id") or obj.get("id") or "")
    if kind in _sig.SKIP_KINDS or kind.endswith("_session") or (_sig.SKIP_TAGS & tags) or ".gate_cache" in lid:
        return []
    sf = p.get("structural_families")
    if isinstance(sf, list) and sf:
        return sorted({str(f) for f in sf if str(f).strip()})
    if not _sig.payload_fields(p):
        return []
    return _sig.extract_structural_signature("", p)["families"]


def insert_derived_node(conn: sqlite3.Connection, seq: int, obj: dict[str, Any]) -> None:
    """Insert `node_meta` and `node_families` rows for a single node inside an active transaction."""
    meta = extract_node_meta(seq, obj)
    conn.execute(_NODE_META_INSERT_SQL, meta)
    fams = extract_node_families(obj)
    if fams:
        nid = str(obj.get("id") or "")
        conn.executemany(
            "INSERT OR IGNORE INTO node_families(family, node_id, seq) VALUES (?, ?, ?)",
            [(fam, nid, int(seq)) for fam in fams],
        )


def has_current_index(conn: sqlite3.Connection) -> bool:
    """Return True iff `node_meta` & `node_families` exist and match `nodes` count & max(seq)."""
    try:
        tbls = {
            r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('node_meta', 'node_families')"
            )
        }
        if tbls != {"node_meta", "node_families"}:
            return False
        n_cnt, n_max = conn.execute("SELECT COUNT(*), COALESCE(MAX(seq), 0) FROM nodes").fetchone()
        m_cnt, m_max = conn.execute("SELECT COUNT(*), COALESCE(MAX(seq), 0) FROM node_meta").fetchone()
        return int(n_cnt) == int(m_cnt) and int(n_max) == int(m_max)
    except sqlite3.Error:
        return False


def verify_derived_index(conn: sqlite3.Connection, nodes: Sequence[dict[str, Any]], errors: list[str]) -> None:
    """Verify `node_meta` and `node_families` exact row parity against canonical JSONL nodes."""
    tbls = {
        r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('node_meta', 'node_families')"
        )
    }
    if tbls != {"node_meta", "node_families"}:
        errors.append("SQLITE_DERIVED_INDEX_MISSING")
        return
    # Map canonical node_id -> (expected meta without seq, expected families)
    canon_meta: dict[str, tuple[Any, ...]] = {}
    canon_fams: set[tuple[str, str]] = set()
    for obj in nodes:
        nid = str(obj.get("id") or "")
        if nid in canon_meta:
            continue
        canon_meta[nid] = extract_node_meta(0, obj)[1:]
        for fam in extract_node_families(obj):
            canon_fams.add((fam, nid))
    seq_by_id = {str(r[0]): int(r[1]) for r in conn.execute("SELECT id, seq FROM nodes")}
    col_sql = ", ".join(NODE_META_COLS)
    seen_meta: set[str] = set()
    for row in conn.execute(f"SELECT {col_sql} FROM node_meta"):
        r_seq, r_id = int(row[0]), str(row[1])
        seen_meta.add(r_id)
        if r_id not in canon_meta:
            errors.append(f"SQLITE_NODE_META_EXTRA:{r_id}")
            continue
        if seq_by_id.get(r_id) != r_seq or tuple(row[1:]) != canon_meta[r_id]:
            errors.append(f"SQLITE_NODE_META_MISMATCH:{r_id}")
    errors.extend(f"SQLITE_NODE_META_MISSING:{mid}" for mid in canon_meta.keys() - seen_meta)

    seen_fams: set[tuple[str, str]] = set()
    for row in conn.execute("SELECT family, node_id, seq FROM node_families"):
        key = (str(row[0]), str(row[1]))
        seen_fams.add(key)
        if key not in canon_fams:
            errors.append(f"SQLITE_NODE_FAMILIES_EXTRA:{key[0]}:{key[1]}")
        elif seq_by_id.get(key[1]) != int(row[2]):
            errors.append(f"SQLITE_NODE_FAMILIES_SEQ_MISMATCH:{key[0]}:{key[1]}")
    for missing in sorted(canon_fams - seen_fams):
        errors.append(f"SQLITE_NODE_FAMILIES_MISSING:{missing[0]}:{missing[1]}")


def indexed_stats(
    conn: sqlite3.Connection, *, root: str, schema: str, has_fts5: bool, n_cut: int | None, e_cut: int | None
) -> dict[str, Any]:
    """Compute exact `graph.stats()` via SQL aggregation without deserializing `raw_json`."""
    n_where, n_p = (" WHERE seq <= ?", (n_cut,)) if n_cut is not None else ("", ())
    e_where, e_p = (" WHERE seq <= ?", (e_cut,)) if e_cut is not None else ("", ())
    node_count = int(conn.execute(f"SELECT COUNT(*) FROM nodes{n_where}", n_p).fetchone()[0])
    edge_count = int(conn.execute(f"SELECT COUNT(*) FROM edges{e_where}", e_p).fetchone()[0])
    unique_blobs = int(
        conn.execute(f"SELECT COUNT(DISTINCT blob_ref) FROM nodes WHERE blob_ref != ''{' AND seq <= ?' if n_cut is not None else ''}", n_p).fetchone()[0]
    )
    by_kind = {str(r[0]): int(r[1]) for r in conn.execute(f"SELECT kind, COUNT(*) FROM edges{e_where} GROUP BY kind", e_p)}
    by_role = {
        (str(r[0]) if str(r[0]) else "(none)"): int(r[1])
        for r in conn.execute(f"SELECT role, COUNT(*) FROM edges{e_where} GROUP BY role", e_p)
    }
    return {
        "schema": schema, "root": root, "node_count": node_count, "edge_count": edge_count,
        "unique_blobs": unique_blobs, "fts5_enabled": has_fts5,
        "edges_by_kind": by_kind, "edges_by_role": by_role,
        "edges_missing_role": by_role.get("(none)", 0),
    }


def _meta_row_dict(row: Sequence[Any]) -> dict[str, Any]:
    return {
        "seq": int(row[0]), "id": str(row[1]), "logical_id": str(row[2]), "kind": str(row[3]),
        "outcome": str(row[4]), "status": str(row[5]), "project": str(row[6]),
        "untrusted": bool(row[7]), "has_blob": bool(row[8]),
        "assumptions_reviewed": (None if row[9] is None else bool(row[9])),
        "short_label": str(row[10]), "title": str(row[11]), "semantic_core": bool(row[12]),
        "is_assessment": int(row[13]) == 1, "has_observations": bool(row[14]),
        "formal_verified": bool(row[15]), "is_drift": bool(row[16]), "tags_csv": str(row[17]),
    }


def fetch_meta_map(
    conn: sqlite3.Connection, node_ids: Sequence[str], *, n_cut: int | None = None
) -> dict[str, dict[str, Any]]:
    """Batch-fetch `node_meta` dicts for specific node IDs in chunked SQL `IN (...)` queries."""
    uniq = list(dict.fromkeys(str(i).strip() for i in node_ids if str(i).strip()))
    if not uniq:
        return {}
    col_sql = ", ".join(NODE_META_COLS)
    cut_sql, tail = (" AND seq <= ?", (n_cut,)) if n_cut is not None else ("", ())
    out: dict[str, dict[str, Any]] = {}
    for start in range(0, len(uniq), 500):
        chunk = uniq[start : start + 500]
        ph = ",".join("?" for _ in chunk)
        for r in conn.execute(f"SELECT {col_sql} FROM node_meta WHERE id IN ({ph}){cut_sql}", (*chunk, *tail)):
            d = _meta_row_dict(r)
            out[d["id"]] = d
    return out


def fetch_all_id_kind(conn: sqlite3.Connection, *, n_cut: int | None = None) -> list[tuple[str, str]]:
    """Lightweight `(id, kind)` projection from `node_meta` using raw tuple cursor without `Row` overhead."""
    cur = conn.cursor()
    cur.row_factory = None
    if n_cut is not None:
        return cur.execute("SELECT id, kind FROM node_meta WHERE seq <= ? ORDER BY seq", (n_cut,)).fetchall()
    return cur.execute("SELECT id, kind FROM node_meta ORDER BY seq").fetchall()


def fetch_edge_tuples(conn: sqlite3.Connection, *, e_cut: int | None = None) -> list[tuple[str, str, str, str]]:
    """Lightweight `(src, dst, kind, role)` scan over `edges` using raw tuple cursor."""
    cur = conn.cursor()
    cur.row_factory = None
    if e_cut is not None:
        return cur.execute("SELECT src, dst, kind, role FROM edges WHERE seq <= ? ORDER BY seq", (e_cut,)).fetchall()
    return cur.execute("SELECT src, dst, kind, role FROM edges ORDER BY seq").fetchall()


def has_any_untrusted(conn: sqlite3.Connection, *, n_cut: int | None = None) -> bool:
    """O(1) indexed check for whether any untrusted external node exists within the snapshot cut."""
    if n_cut is not None:
        return bool(conn.execute("SELECT EXISTS(SELECT 1 FROM node_meta WHERE untrusted = 1 AND seq <= ?)", (n_cut,)).fetchone()[0])
    return bool(conn.execute("SELECT EXISTS(SELECT 1 FROM node_meta WHERE untrusted = 1)").fetchone()[0])


def discover_assessment_ids_sql(conn: sqlite3.Connection, *, n_cut: int | None = None, e_cut: int | None = None) -> list[str]:
    """Indexed discovery of assessment node IDs via `idx_node_meta_assess` (zero full-table LIKE scan)."""
    seen: list[str] = []
    seen_set: set[str] = set()
    n_where, n_p = (" AND seq <= ?", (n_cut,)) if n_cut is not None else ("", ())
    sql_n = f"SELECT id, kind, tags_csv FROM node_meta WHERE is_assessment > 0{n_where} ORDER BY seq"
    for r in conn.execute(sql_n, n_p):
        nid, k, tcsv = str(r[0]), str(r[1]), str(r[2])
        if (k == "assessment" or "assessment" in tcsv.split(",")) and nid not in seen_set:
            seen_set.add(nid)
            seen.append(nid)
    e_where, e_p = (" AND seq <= ?", (e_cut,)) if e_cut is not None else ("", ())
    for r in conn.execute(f"SELECT src FROM edges WHERE kind = 'used' AND role = 'target'{e_where} ORDER BY seq", e_p):
        src = str(r[0])
        if src not in seen_set:
            seen_set.add(src)
            seen.append(src)
    return seen


def fetch_used_edges_grouped(
    conn: sqlite3.Connection, roles: Sequence[str], *, e_cut: int | None = None
) -> tuple[dict[str, list[tuple[str, str]]], set[str]]:
    """Fetch `used` edges matching `roles` via `idx_edges_kind_role_seq`; returns `(src->[(dst,role)], asm_dsts)`."""
    ph = ",".join("?" for _ in roles)
    e_where, e_p = (" AND seq <= ?", (e_cut,)) if e_cut is not None else ("", ())
    by_src: dict[str, list[tuple[str, str]]] = {}
    asm_dsts: set[str] = set()
    sql = f"SELECT src, dst, role FROM edges WHERE kind = 'used' AND role IN ({ph}){e_where} ORDER BY seq"
    for r in conn.execute(sql, (*roles, *e_p)):
        src, dst, role = str(r[0]), str(r[1]), str(r[2])
        by_src.setdefault(src, []).append((dst, role))
        if role == "assumption":
            asm_dsts.add(dst)
    return by_src, asm_dsts


def fetch_distinct_edge_roles(conn: sqlite3.Connection, *, e_cut: int | None = None) -> set[str]:
    if e_cut is not None:
        return {str(r[0]) for r in conn.execute("SELECT DISTINCT role FROM edges WHERE role != '' AND seq <= ?", (e_cut,))}
    return {str(r[0]) for r in conn.execute("SELECT DISTINCT role FROM edges WHERE role != ''")}


def fetch_challenge_special_meta(conn: sqlite3.Connection, *, n_cut: int | None = None) -> list[dict[str, Any]]:
    """Fetch rows with `has_observations=1`, `is_drift=1`, `status='reopen_candidate'`, or `is_assessment=1`."""
    col_sql = ", ".join(NODE_META_COLS)
    n_where, n_p = (" AND seq <= ?", (n_cut,)) if n_cut is not None else ("", ())
    sql = (
        f"SELECT {col_sql} FROM node_meta "
        f"WHERE (is_assessment = 1 OR has_observations = 1 OR is_drift = 1 OR status = 'reopen_candidate'){n_where} ORDER BY seq"
    )
    return [_meta_row_dict(r) for r in conn.execute(sql, n_p)]


def fetch_latest_nodes_since(conn: sqlite3.Connection, since_seq: int, *, limit: int = 3) -> tuple[int, list[dict[str, Any]]]:
    """Return `(max_seq, up to limit newest node_meta dicts with seq > since_seq)` for Graph-First PreInvocation."""
    max_seq = int(conn.execute("SELECT COALESCE(MAX(seq), 0) FROM nodes").fetchone()[0])
    if max_seq <= since_seq:
        return max_seq, []
    if has_current_index(conn):
        col_sql = ", ".join(NODE_META_COLS)
        rows = conn.execute(f"SELECT {col_sql} FROM node_meta WHERE seq > ? ORDER BY seq DESC LIMIT ?", (int(since_seq), max(1, int(limit)))).fetchall()
        return max_seq, [_meta_row_dict(r) for r in reversed(rows)]
    rows = conn.execute("SELECT seq, id FROM nodes WHERE seq > ? ORDER BY seq DESC LIMIT ?", (int(since_seq), max(1, int(limit)))).fetchall()
    return max_seq, [{"seq": int(r[0]), "id": str(r[1])} for r in reversed(rows)]


def fetch_blast_dst_rows(conn: sqlite3.Connection, dst_id: str, edge_cols: str, *, e_cut: int | None = None) -> list[Sequence[Any]]:
    if e_cut is not None:
        return conn.execute(f"SELECT {edge_cols} FROM edges WHERE dst = ? AND kind IN ('derived_from', 'used') AND seq <= ? ORDER BY seq", (dst_id, e_cut)).fetchall()
    return conn.execute(f"SELECT {edge_cols} FROM edges WHERE dst = ? AND kind IN ('derived_from', 'used') ORDER BY seq", (dst_id,)).fetchall()


def fetch_blast_gen_rows(conn: sqlite3.Connection, src_id: str, edge_cols: str, *, e_cut: int | None = None) -> list[Sequence[Any]]:
    if e_cut is not None:
        return conn.execute(f"SELECT {edge_cols} FROM edges WHERE src = ? AND kind = 'generated' AND seq <= ? ORDER BY seq", (src_id, e_cut)).fetchall()
    return conn.execute(f"SELECT {edge_cols} FROM edges WHERE src = ? AND kind = 'generated' ORDER BY seq", (src_id,)).fetchall()


def fetch_target_pairs_for_srcs(conn: sqlite3.Connection, srcs: Sequence[str], *, e_cut: int | None = None) -> set[str]:
    out: set[str] = set()
    e_sql, e_p = (" AND seq <= ?", (e_cut,)) if e_cut is not None else ("", ())
    uniq = sorted(set(srcs))
    for i in range(0, len(uniq), 500):
        chunk = uniq[i : i + 500]
        ph = ",".join("?" for _ in chunk)
        for r in conn.execute(f"SELECT dst FROM edges WHERE src IN ({ph}) AND kind='used' AND role='target'{e_sql}", (*chunk, *e_p)):
            out.add(str(r[0]))
    return out


def fetch_incoming_targets_by_dst(conn: sqlite3.Connection, dsts: Sequence[str], *, e_cut: int | None = None) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    e_sql, e_p = (" AND seq <= ?", (e_cut,)) if e_cut is not None else ("", ())
    uniq = sorted(set(dsts))
    for i in range(0, len(uniq), 500):
        chunk = uniq[i : i + 500]
        ph = ",".join("?" for _ in chunk)
        for r in conn.execute(f"SELECT src, dst FROM edges WHERE dst IN ({ph}) AND kind='used' AND role='target'{e_sql} ORDER BY seq", (*chunk, *e_p)):
            out.setdefault(str(r[1]), []).append(str(r[0]))
    return out


def fetch_decision_pairs(conn: sqlite3.Connection, roles: Sequence[str], *, e_cut: int | None = None) -> list[tuple[str, str]]:
    ph = ",".join("?" for _ in roles)
    e_sql, e_p = (" AND seq <= ?", (e_cut,)) if e_cut is not None else ("", ())
    return [(str(r[0]), str(r[1])) for r in conn.execute(f"SELECT src, dst FROM edges WHERE kind='used' AND role IN ({ph}){e_sql} ORDER BY seq", (*roles, *e_p))]


def fetch_asm_dsts_subset(conn: sqlite3.Connection, elems: Sequence[str], *, e_cut: int | None = None) -> set[str]:
    if not elems:
        return set()
    e_sql, e_p = (" AND seq <= ?", (e_cut,)) if e_cut is not None else ("", ())
    out: set[str] = set()
    uniq = list(dict.fromkeys(elems))
    for i in range(0, len(uniq), 500):
        chunk = uniq[i : i + 500]
        ph = ",".join("?" for _ in chunk)
        for r in conn.execute(f"SELECT DISTINCT dst FROM edges WHERE kind='used' AND role='assumption' AND dst IN ({ph}){e_sql}", (*chunk, *e_p)):
            out.add(str(r[0]))
    return out


