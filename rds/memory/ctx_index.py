"""Derived SQLite projection (`node_meta`, `node_families`, composite edge indexes) for `ctx_graph`.

Pure stdlib + `rds.memory.ctx_sig` (`rds.memory.ctx_index -> ctx_sig` only; `SCC=1`).
All tables here are 100% rebuildable from flat append-only JSONL (`nodes.jsonl`, `edges.jsonl`)
and verified row-by-row inside `ContextGraph.verify_integrity()`.
"""

from __future__ import annotations

import json, math, sqlite3, sys
from collections import deque
from pathlib import Path
from typing import Any, Sequence

sys.dont_write_bytecode = True

from rds.memory import ctx_sig as _sig  # noqa: E402

_REJECT_OUTCOMES = frozenset({"reject", "rejected", "refute", "refuted", "fail", "failed", "contradict", "contradicted"})
_SUPPORT_OUTCOMES = frozenset({"support", "supported", "pass", "passed", "accept", "accepted", "confirm", "confirmed"})
_CONFLICT_OUTCOMES = frozenset({"conflict", "conflicted", "disputed"})
_REFUTED_STATUSES = frozenset({"refuted", "contradicted", "rejected"})
_VERIFIED_TMS_STATUSES = frozenset({"verified", "passed", "pass", "proved", "confirmed"})
_TAINT_USED_ROLES = frozenset({"depends_on", "assumption", "evidence", "input", "data", "confirmation", "calibration"})
_NON_TAINT_DERIVED_ROLES = frozenset({"refutes", "supports", "reopen_if", "revision"})
_TMS_PRECEDENCE = frozenset({"REFUTED", "MISMATCH", "REOPENED"})
_LABEL_KEYS = ("title", "name", "text", "statement", "summary", "obstruction", "operator", "claim")
_NON_ASSESS_KINDS = frozenset({"session", "trace", "obelisk_session", "programme", "quarantine", "raw", "note"})
_SEMANTIC_CORE_KINDS = frozenset({
    "claim", "proposition", "assumption", "asm", "dead_end", "dead", "assessment", "pivot", "heuristic",
    "hard_core", "math_tool", "primitive", "operator", "lemma", "theorem", "decision", "dec", "open_gap", "gap", "spec", "run", "obs",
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
    tags_csv TEXT NOT NULL,
    effective_state TEXT NOT NULL DEFAULT 'VALID',
    taint_root_id TEXT NOT NULL DEFAULT ''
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
CREATE TABLE IF NOT EXISTS index_meta (
    k TEXT PRIMARY KEY,
    v TEXT NOT NULL
);
"""

_BASE_NODE_META_COLS = (
    "seq", "id", "logical_id", "kind", "outcome", "status", "project", "untrusted", "has_blob",
    "assumptions_reviewed", "short_label", "title", "semantic_core", "is_assessment",
    "has_observations", "formal_verified", "is_drift", "tags_csv",
)
NODE_META_COLS = (*_BASE_NODE_META_COLS, "effective_state", "taint_root_id")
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


def _meta_has_tms_cols(conn: sqlite3.Connection) -> bool:
    try:
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(node_meta)")}
        return "effective_state" in cols and "taint_root_id" in cols
    except sqlite3.Error:
        return False


def ensure_index_schema(conn: sqlite3.Connection) -> None:
    """Create/upgrade `node_meta` (including PR #552 TMS columns) and derived indexes on a RW handle."""
    conn.executescript(INDEX_SCHEMA_SQL)
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(node_meta)")}
    migrated = False
    for col, ddl in (("effective_state", "TEXT NOT NULL DEFAULT 'VALID'"), ("taint_root_id", "TEXT NOT NULL DEFAULT ''")):
        if col not in cols:
            conn.execute(f"ALTER TABLE node_meta ADD COLUMN {col} {ddl}")
            migrated = True
    conn.execute("CREATE INDEX IF NOT EXISTS idx_node_meta_eff_state ON node_meta(effective_state, seq)")
    if migrated:
        recompute_all_tms(conn)


def _spec_pair_mismatch(run_p: Any, spec_p: Any) -> bool:
    def _fp(p: Any) -> tuple[str, str]:
        if not isinstance(p, dict):
            return "", ""
        m = p.get("metrics") if isinstance(p.get("metrics"), dict) else {}
        vals = []
        for k in ("split_hash", "budget"):
            v = p.get(k) if p.get(k) not in (None, "") else m.get(k)
            if v in (None, ""):
                vals.append("")
            elif k == "budget" and not isinstance(v, bool):
                s = str(v).strip()
                try:
                    fv = float(s)
                    vals.append((str(int(fv)) if fv.is_integer() else str(fv)) if math.isfinite(fv) else s)
                except ValueError:
                    vals.append(s)
            else:
                vals.append(str(v).strip())
        return vals[0], vals[1]
    (r_sh, r_bg), (s_sh, s_bg) = _fp(run_p), _fp(spec_p)
    return bool((s_sh and r_sh != s_sh) or (s_bg and r_bg != s_bg))


def _base_node_tms(kind: str, outcome: str, status: str, untrusted: bool, formal_ver: bool, *, has_ref: bool = False, has_sup: bool = False) -> str:
    eff_ref = has_ref or (status in _REFUTED_STATUSES)
    if eff_ref and has_sup:
        return "DISPUTED"
    if eff_ref:
        return "REFUTED"
    if outcome == "CONFLICT" or status in ("disputed", "conflicted"):
        return "DISPUTED"
    if untrusted or status == "unverified" or (
        kind in ("asm", "assumption", "open_gap", "gap", "run") and status not in _VERIFIED_TMS_STATUSES and not formal_ver and not has_sup
    ):
        return "UNVERIFIED"
    return "VALID"


def _bfs_taint(roots: Sequence[str], downstream: dict[str, list[str]], skip: set[str]) -> dict[str, str]:
    """Deterministic forward BFS returning `{tainted_node: root_id}` (cycle-safe, never traverses through `skip`)."""
    visited, taint_map, q = set(roots) | set(skip), {}, deque((r, r) for r in roots)
    while q:
        cur, root_id = q.popleft()
        for nxt in downstream.get(cur, ()):
            if nxt in visited:
                continue
            visited.add(nxt)
            taint_map[nxt] = root_id
            q.append((nxt, root_id))
    return taint_map


def _has_disjoint_scopes(sup_scopes: Sequence[Any], ref_scopes: Sequence[Any]) -> bool:
    if not sup_scopes or not ref_scopes:
        return False
    return all(_sig.scope_overlap(ss, rs) == "no" for ss in sup_scopes for rs in ref_scopes)


def compute_tms_states(
    node_rows: Sequence[tuple[int, str, str, str, str, int, int, int]],
    edge_rows: Sequence[tuple[int, str, str, str, str]],
    spec_payloads: dict[str, Any] | None = None,
    edge_scopes: dict[tuple[Any, ...], Any] | None = None,
) -> dict[str, tuple[str, str]]:
    """Canonical grounded defeasible TMS (`VALID|TAINTED|REFUTED|UNVERIFIED|DISPUTED|REOPENED|MISMATCH|SCOPED_BOUNDARY`)."""
    meta = {str(r[1]): (int(r[0]), str(r[2]), str(r[3]), str(r[4]), bool(r[5]), int(r[6]), bool(r[7])) for r in node_rows}
    sp, esc, mismatch_map, vote_in, downstream, prov_dn, reopen_edges = (spec_payloads or {}), (edge_scopes or {}), {}, {}, {}, {}, []
    untr_direct = {nid for nid, m in meta.items() if m[4]}
    rep_cands: list[tuple[str, str]] = []
    for _es, src, dst, kind, role in edge_rows:
        if src not in meta or dst not in meta:
            continue
        if kind == "used" and role == "spec" and meta[src][1] == "run" and meta[dst][1] == "spec" and _spec_pair_mismatch(sp.get(src), sp.get(dst)):
            mismatch_map.setdefault(src, dst)
        if (
            dst in untr_direct and role == "local_replication" and kind in ("derived_from", "used")
            and src not in untr_direct and meta[src][3] not in _REFUTED_STATUSES and meta[src][2] != "REJECT"
            and (meta[src][3] in _VERIFIED_TMS_STATUSES or meta[src][6] or meta[src][2] == "SUPPORT")
        ):
            rep_cands.append((src, dst))
        if (kind == "derived_from" or (kind == "used" and role != "target")) and role != "local_replication":
            prov_dn.setdefault(dst, []).append(src)
        elif kind == "generated":
            prov_dn.setdefault(src, []).append(dst)
    # Grounded fixed-point over `verified_rep`: ONLY `VALID` (undefeated, untainted, non-mismatch, outside `untr_closure`) replicators unlock `u`.
    def _solve_pass(v_rep: set[str]) -> tuple[dict[str, tuple[str, str]], set[str], set[str]]:
        u_seeds = untr_direct - v_rep
        u_cl = u_seeds | set(_bfs_taint(sorted(u_seeds), prov_dn, v_rep)) if u_seeds else set()
        affirmed_vote = {
            nid for nid, m in meta.items()
            if m[3] in _VERIFIED_TMS_STATUSES or m[6] or (m[5] == 1 and m[2] in ("SUPPORT", "REJECT"))
        }
        vote_in: dict[str, list[tuple[str, bool]]] = {}
        downstream: dict[str, list[str]] = {}
        reopen_edges: list[tuple[str, str]] = []
        vote_scopes: dict[tuple[str, str, bool], list[Any]] = {}
        for es, src, dst, kind, role in edge_rows:
            if src not in meta or dst not in meta:
                continue
            can_vote = (src not in u_cl) and (src not in mismatch_map) and (src in affirmed_vote)
            if kind == "derived_from":
                if role == "refutes" and can_vote:
                    vote_in.setdefault(dst, []).append((src, True))
                    vote_scopes.setdefault((dst, src, True), []).append(esc.get((es, src, dst, "refutes"), esc.get((src, dst, "refutes"))))
                elif role == "supports" and can_vote:
                    vote_in.setdefault(dst, []).append((src, False))
                    vote_scopes.setdefault((dst, src, False), []).append(esc.get((es, src, dst, "supports"), esc.get((src, dst, "supports"))))
                elif role not in _NON_TAINT_DERIVED_ROLES:
                    downstream.setdefault(dst, []).append(src)
            elif kind == "used":
                if role == "target" and can_vote and meta[src][5] == 1:
                    sc_v = esc.get((es, src, dst, "target"), esc.get((src, dst, "target")))
                    if meta[src][2] == "REJECT":
                        vote_in.setdefault(dst, []).append((src, True))
                        vote_scopes.setdefault((dst, src, True), []).append(sc_v)
                    elif meta[src][2] == "SUPPORT":
                        vote_in.setdefault(dst, []).append((src, False))
                        vote_scopes.setdefault((dst, src, False), []).append(sc_v)
                elif role == "reopen_if":
                    reopen_edges.append((src, dst))
                elif role in _TAINT_USED_ROLES:
                    if not (role == "evidence" and meta[src][5] == 1 and meta[src][2] == "REJECT"):
                        downstream.setdefault(dst, []).append(src)
            elif kind == "generated":
                downstream.setdefault(src, []).append(dst)
        self_ref = {nid for nid, m in meta.items() if nid not in mismatch_map and nid not in u_cl and m[3] in _REFUTED_STATUSES}
        needs_sup = {nid for nid, m in meta.items() if m[1] in ("asm", "assumption", "open_gap", "gap", "run") and m[3] not in _VERIFIED_TMS_STATUSES and not m[6]}
        s_valid: set[str] = set()
        scoped_split: set[str] = set()
        s_out: set[str] = set(mismatch_map) | self_ref | u_cl | {
            nid for nid, m in meta.items() if m[2] == "CONFLICT" or m[3] in ("disputed", "conflicted", "unverified")
        }
        undecided = set(meta) - s_out

        def _is_scoped_pair(u: str, sup_srcs: Sequence[str], ref_srcs: Sequence[str]) -> bool:
            ss = [sc for s in sup_srcs for sc in vote_scopes.get((u, s, False), ()) if sc not in (None, "", {})]
            rs = [sc for r in ref_srcs for sc in vote_scopes.get((u, r, True), ()) if sc not in (None, "", {})]
            sup_all = sum(len(vote_scopes.get((u, s, False), ())) for s in sup_srcs)
            ref_all = sum(len(vote_scopes.get((u, r, True), ())) for r in ref_srcs)
            return len(ss) == sup_all and len(rs) == ref_all and _has_disjoint_scopes(ss, rs)

        for _ in range(len(meta) + 2):
            sure_ref_roots = [
                u for u in meta if u not in mismatch_map and u not in scoped_split
                and ((u in self_ref) or any(s in s_valid for s, is_r in vote_in.get(u, ()) if is_r))
                and not any(s not in s_out for s, is_r in vote_in.get(u, ()) if not is_r)
            ]
            pot_ref_roots = [
                u for u in meta if u not in mismatch_map and u not in s_valid and u not in scoped_split
                and ((u in self_ref) or any(s not in s_out for s, is_r in vote_in.get(u, ()) if is_r))
                and not any(s in s_valid for s, is_r in vote_in.get(u, ()) if not is_r)
            ]
            sure_tainted = _bfs_taint(sure_ref_roots, downstream, set(mismatch_map))
            pot_tainted = _bfs_taint(pot_ref_roots, downstream, set(mismatch_map) | s_valid | scoped_split)
            add_valid, add_scoped, add_out = set(), set(), set()
            for u in sorted(undecided):
                vs = vote_in.get(u, ())
                has_s_ref = any(s in s_valid for s, is_r in vs if is_r)
                has_p_ref = any(s not in s_out for s, is_r in vs if is_r)
                has_p_sup = any(s not in s_out for s, is_r in vs if not is_r)
                has_pending = any(s not in s_out and s not in s_valid for s, _ in vs)
                s_sups = [s for s, is_r in vs if not is_r and s in s_valid]
                s_refs = [s for s, is_r in vs if is_r and s in s_valid]
                if s_sups and s_refs and not has_pending and u not in sure_tainted and _is_scoped_pair(u, s_sups, s_refs):
                    add_scoped.add(u)
                elif u in sure_tainted or (has_s_ref and not has_p_sup):
                    add_out.add(u)
                elif u not in pot_tainted and not has_p_ref:
                    if u in needs_sup:
                        if s_sups:
                            add_valid.add(u)
                        elif not has_p_sup:
                            add_out.add(u)
                    else:
                        add_valid.add(u)
            if not (add_valid or add_scoped or add_out):
                break
            s_valid.update(add_valid)
            scoped_split.update(add_scoped)
            s_out.update(add_out)
            undecided.difference_update(add_valid | add_scoped | add_out)
        out_st: dict[str, tuple[str, str]] = {}
        for nid, (_sq, k, oc, st, _un, _ia, fv) in meta.items():
            if nid in mismatch_map:
                out_st[nid] = ("MISMATCH", mismatch_map[nid])
            elif nid in scoped_split:
                out_st[nid] = ("SCOPED_BOUNDARY", "")
            elif nid in undecided:
                out_st[nid] = ("DISPUTED", "")
            else:
                vs = vote_in.get(nid, ())
                h_ref = any(s in s_valid for s, is_r in vs if is_r)
                h_sup = any(s in s_valid for s, is_r in vs if not is_r)
                out_st[nid] = (_base_node_tms(k, oc, st, (nid in u_cl), fv, has_ref=h_ref, has_sup=h_sup), "")
        refuted_set = {n for n, (st, _) in out_st.items() if st == "REFUTED"}
        for dead_id, blk_id in sorted(reopen_edges):
            if (meta[dead_id][1] in ("dead_end", "dead") or meta[dead_id][3] in ("refuted", "dead", "pruned")) and blk_id in refuted_set:
                out_st[dead_id] = ("REOPENED", blk_id)
        roots = sorted((nid for nid, (st, _) in out_st.items() if st == "REFUTED"), key=lambda x: (meta[x][0], x))
        skip_taint = {nid for nid, (st, _) in out_st.items() if st in _TMS_PRECEDENCE}
        for nxt, root_id in _bfs_taint(roots, downstream, skip_taint).items():
            out_st[nxt] = ("TAINTED", root_id)
        return out_st, s_valid, u_cl

    def _prune_rep(seed: set[str]) -> dict[str, tuple[str, str]]:
        cand = set(seed)
        while True:
            st_p, s_val, u_cl = _solve_pass(cand)
            keep = {d for s, d in rep_cands if d in cand and s in s_val and s not in u_cl and st_p.get(s, ("", ""))[0] == "VALID"}
            if keep == cand:
                return st_p
            cand = keep

    verified_rep: set[str] = set()
    rep_hist: list[frozenset[str]] = []
    seen_reps: dict[frozenset[str], int] = {}
    states: dict[str, tuple[str, str]] = {}
    for _ in range(len(untr_direct) + 2):
        key = frozenset(verified_rep)
        seen_reps[key] = len(rep_hist)
        rep_hist.append(key)
        states, sure_valid, untr_closure = _solve_pass(verified_rep)
        cand_rep = {dst for src, dst in rep_cands if src in sure_valid and src not in untr_closure and states.get(src, ("", ""))[0] == "VALID"}
        if cand_rep == verified_rep:
            break
        ckey = frozenset(cand_rep)
        if ckey in seen_reps:
            return _prune_rep(set(frozenset.intersection(*rep_hist[seen_reps[ckey] :], ckey)))
        verified_rep = cand_rep
    else:
        return _prune_rep(verified_rep & cand_rep)
    return states


def _load_spec_payloads(conn: sqlite3.Connection, ids: Sequence[str]) -> dict[str, Any]:
    uniq, out = list(dict.fromkeys(str(i) for i in ids if str(i))), {}
    for i in range(0, len(uniq), 500):
        chunk = uniq[i : i + 500]
        for r in conn.execute(f"SELECT id, raw_json FROM nodes WHERE id IN ({','.join('?' for _ in chunk)})", chunk):
            try:
                obj = json.loads(r[1])
                out[str(r[0])] = obj.get("payload") if isinstance(obj, dict) else None
            except json.JSONDecodeError:
                out[str(r[0])] = None
    return out


def _load_edge_scopes(conn: sqlite3.Connection, *, e_cut: int | None = None) -> dict[tuple[Any, ...], Any]:
    e_where, e_p = (" AND seq <= ?", (e_cut,)) if e_cut is not None else ("", ())
    sql = f"SELECT seq, src, dst, role, raw_json FROM edges WHERE (kind='derived_from' AND role IN ('supports','refutes')) OR (kind='used' AND role='target'){e_where}"
    out: dict[tuple[Any, ...], Any] = {}
    for r in conn.execute(sql, e_p):
        try:
            sc = json.loads(r[4]).get("scope")
            if sc not in (None, "", {}):
                out[(int(r[0]), str(r[1]), str(r[2]), str(r[3]))] = sc
        except (ValueError, AttributeError):
            pass
    return out


def _sync_index_meta(conn: sqlite3.Connection, nodes_path: Path | None = None, edges_path: Path | None = None) -> None:
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='index_meta'").fetchone():
        return
    e_cnt, e_max = conn.execute("SELECT COUNT(*), COALESCE(MAX(seq), 0) FROM edges").fetchone()
    pairs = [("edge_count", str(int(e_cnt))), ("edge_max_seq", str(int(e_max)))]
    for key, p in (("nodes_jsonl_size", nodes_path), ("edges_jsonl_size", edges_path)):
        if p is not None:
            pairs.append((key, str(p.stat().st_size if p.is_file() else 0)))
    conn.executemany("INSERT OR REPLACE INTO index_meta(k, v) VALUES (?, ?)", pairs)


def recompute_all_tms(
    conn: sqlite3.Connection, *, n_cut: int | None = None, e_cut: int | None = None,
    write: bool = True, nodes_path: Path | None = None, edges_path: Path | None = None,
) -> dict[str, tuple[str, str]]:
    """Compute canonical TMS states from SQLite tables and optionally persist to `node_meta`."""
    cur = conn.cursor()
    cur.row_factory = None
    n_where, n_p = (" WHERE seq <= ?", (n_cut,)) if n_cut is not None else ("", ())
    e_where, e_p = (" WHERE seq <= ?", (e_cut,)) if e_cut is not None else ("", ())
    n_sql = f"SELECT seq, id, kind, outcome, status, untrusted, is_assessment, formal_verified FROM node_meta{n_where} ORDER BY seq"
    node_rows = cur.execute(n_sql, n_p).fetchall()
    edge_rows = cur.execute(f"SELECT seq, src, dst, kind, role FROM edges{e_where} ORDER BY seq", e_p).fetchall()
    spec_ids = [x for _s, src, dst, k, r in edge_rows if k == "used" and r == "spec" for x in (src, dst)]
    esc = _load_edge_scopes(conn, e_cut=e_cut)
    states = compute_tms_states(node_rows, edge_rows, _load_spec_payloads(conn, spec_ids) if spec_ids else None, esc)
    if write and _meta_has_tms_cols(conn):
        conn.executemany("UPDATE node_meta SET effective_state = ?, taint_root_id = ? WHERE id = ?", [(st, tr, nid) for nid, (st, tr) in states.items()])
        _sync_index_meta(conn, nodes_path=nodes_path, edges_path=edges_path)
    return states


def sync_tms_on_commit(
    conn: sqlite3.Connection, new_nodes: Sequence[dict[str, Any]], new_edges: Sequence[dict[str, Any]],
    *, nodes_path: Path | None = None, edges_path: Path | None = None,
) -> None:
    """Fast node-only init when zero edges touch new nodes; canonical `recompute_all_tms()` otherwise for 100% parity."""
    if (not new_nodes and not new_edges) or not _meta_has_tms_cols(conn):
        return
    if not new_edges:
        nids = [str(o.get("id") or "") for o in new_nodes if str(o.get("id") or "")]
        if nids:
            ph = ",".join("?" for _ in nids)
            if conn.execute(f"SELECT 1 FROM edges WHERE src IN ({ph}) OR dst IN ({ph}) LIMIT 1", (*nids, *nids)).fetchone():
                recompute_all_tms(conn, nodes_path=nodes_path, edges_path=edges_path)
                return
        for nid in nids:
            r = conn.execute("SELECT kind, outcome, status, untrusted, formal_verified FROM node_meta WHERE id = ?", (nid,)).fetchone()
            if r is not None and (st := _base_node_tms(str(r[0]), str(r[1]), str(r[2]), bool(r[3]), bool(r[4]))) != "VALID":
                conn.execute("UPDATE node_meta SET effective_state = ?, taint_root_id = '' WHERE id = ?", (st, nid))
        _sync_index_meta(conn, nodes_path=nodes_path, edges_path=edges_path)
        return
    recompute_all_tms(conn, nodes_path=nodes_path, edges_path=edges_path)


def fetch_effective_states(conn: sqlite3.Connection, node_ids: Sequence[str] | None = None, *, n_cut: int | None = None, e_cut: int | None = None) -> dict[str, tuple[str, str]]:
    """Fetch `{node_id: (effective_state, taint_root_id)}` using indexed `node_meta` or snapshot-sliced TMS."""
    if n_cut is not None or e_cut is not None or not _meta_has_tms_cols(conn):
        if has_current_index(conn):
            all_st = recompute_all_tms(conn, n_cut=n_cut, e_cut=e_cut, write=False)
            return all_st if node_ids is None else {str(i): all_st[str(i)] for i in node_ids if str(i) in all_st}
        return {}
    if node_ids is None:
        return {str(r[0]): (str(r[1]), str(r[2])) for r in conn.execute("SELECT id, effective_state, taint_root_id FROM node_meta")}
    uniq, out = list(dict.fromkeys(str(i).strip() for i in node_ids if str(i).strip())), {}
    for i in range(0, len(uniq), 500):
        chunk = uniq[i : i + 500]
        for r in conn.execute(f"SELECT id, effective_state, taint_root_id FROM node_meta WHERE id IN ({','.join('?' for _ in chunk)})", chunk):
            out[str(r[0])] = (str(r[1]), str(r[2]))
    return out


def insert_derived_node(conn: sqlite3.Connection, seq: int, obj: dict[str, Any]) -> None:
    """Insert `node_meta` and `node_families` rows for a single node inside an active transaction."""
    meta = extract_node_meta(seq, obj)
    conn.execute(_NODE_META_INSERT_SQL, (*meta, "VALID", ""))
    fams = extract_node_families(obj)
    if fams:
        nid = str(obj.get("id") or "")
        conn.executemany(
            "INSERT OR IGNORE INTO node_families(family, node_id, seq) VALUES (?, ?, ?)",
            [(fam, nid, int(seq)) for fam in fams],
        )


def has_current_index(conn: sqlite3.Connection, *, nodes_path: Path | None = None, edges_path: Path | None = None) -> bool:
    """Return True iff `node_meta`, `node_families`, `edges` seq, and optional JSONL sizes match current state."""
    try:
        tbls = {
            r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('node_meta', 'node_families', 'index_meta')"
            )
        }
        if not {"node_meta", "node_families"}.issubset(tbls):
            return False
        n_cnt, n_max = conn.execute("SELECT COUNT(*), COALESCE(MAX(seq), 0) FROM nodes").fetchone()
        m_cnt, m_max = conn.execute("SELECT COUNT(*), COALESCE(MAX(seq), 0) FROM node_meta").fetchone()
        if int(n_cnt) != int(m_cnt) or int(n_max) != int(m_max):
            return False
        if conn.execute("SELECT 1 FROM node_families WHERE seq > ? LIMIT 1", (int(n_max),)).fetchone():
            return False
        if "index_meta" in tbls:
            im = {str(r[0]): str(r[1]) for r in conn.execute("SELECT k, v FROM index_meta")}
            if im:
                e_cnt, e_max = conn.execute("SELECT COUNT(*), COALESCE(MAX(seq), 0) FROM edges").fetchone()
                if im.get("edge_count") != str(int(e_cnt)) or im.get("edge_max_seq") != str(int(e_max)):
                    return False
                for key, p in (("nodes_jsonl_size", nodes_path), ("edges_jsonl_size", edges_path)):
                    if key in im and p is not None and im[key] != str(p.stat().st_size if p.is_file() else 0):
                        return False
        return True
    except (sqlite3.Error, OSError):
        return False


def verify_derived_index(
    conn: sqlite3.Connection, nodes: Sequence[dict[str, Any]], errors: list[str], *, edges: Sequence[dict[str, Any]] | None = None
) -> None:
    """Verify `node_meta` (including TMS `effective_state`/`taint_root_id` when present) and `node_families`."""
    tbls = {
        r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('node_meta', 'node_families')"
        )
    }
    if tbls != {"node_meta", "node_families"}:
        errors.append("SQLITE_DERIVED_INDEX_MISSING")
        return
    has_tms = _meta_has_tms_cols(conn)
    canon_meta: dict[str, tuple[Any, ...]] = {}
    canon_fams: set[tuple[str, str]] = set()
    canon_payloads: dict[str, Any] = {}
    seq_by_id = {str(r[0]): int(r[1]) for r in conn.execute("SELECT id, seq FROM nodes")}
    tms_node_rows: list[tuple[int, str, str, str, str, int, int, int]] = []
    for idx_n, obj in enumerate(nodes, start=1):
        nid = str(obj.get("id") or "")
        if nid in canon_meta:
            continue
        m = extract_node_meta(0, obj)
        canon_meta[nid] = m[1:]
        canon_payloads[nid] = obj.get("payload")
        if has_tms:
            tms_node_rows.append((seq_by_id.get(nid, idx_n), nid, m[3], m[4], m[5], int(m[7]), int(m[13]), int(m[15])))
        for fam in extract_node_families(obj):
            canon_fams.add((fam, nid))
    canon_tms: dict[str, tuple[str, str]] = {}
    if has_tms:
        e_seq_by_id = {str(r[0]): int(r[1]) for r in conn.execute("SELECT id, seq FROM edges")}
        edge_list = list(edges) if edges is not None else []
        tms_edge_rows = [
            (e_seq_by_id.get(str(e.get("id") or ""), idx_e), str(e.get("src") or ""), str(e.get("dst") or ""), str(e.get("kind") or ""), str(e.get("role") or ""))
            for idx_e, e in enumerate(edge_list, start=1)
        ]
        esc = {
            (e_seq_by_id.get(str(e.get("id") or ""), idx_e), str(e.get("src") or ""), str(e.get("dst") or ""), str(e.get("role") or "")): e.get("scope")
            for idx_e, e in enumerate(edge_list, start=1) if e.get("scope") not in (None, "", {}) and str(e.get("role") or "") in ("supports", "refutes", "target")
        }
        canon_tms = compute_tms_states(tms_node_rows, tms_edge_rows, canon_payloads, esc)
    cols_use = NODE_META_COLS if has_tms else _BASE_NODE_META_COLS
    col_sql = ", ".join(cols_use)
    seen_meta: set[str] = set()
    for row in conn.execute(f"SELECT {col_sql} FROM node_meta"):
        r_seq, r_id = int(row[0]), str(row[1])
        seen_meta.add(r_id)
        if r_id not in canon_meta:
            errors.append(f"SQLITE_NODE_META_EXTRA:{r_id}")
            continue
        exp_tail = (*canon_meta[r_id], *canon_tms.get(r_id, ("VALID", ""))) if has_tms else canon_meta[r_id]
        if seq_by_id.get(r_id) != r_seq or tuple(row[1:]) != exp_tail:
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
        "effective_state": str(row[18]) if len(row) > 18 else "VALID",
        "taint_root_id": str(row[19]) if len(row) > 19 else "",
    }


def _meta_col_sql(conn: sqlite3.Connection) -> str:
    return ", ".join(NODE_META_COLS if _meta_has_tms_cols(conn) else _BASE_NODE_META_COLS)


def fetch_meta_map(
    conn: sqlite3.Connection, node_ids: Sequence[str], *, n_cut: int | None = None
) -> dict[str, dict[str, Any]]:
    """Batch-fetch `node_meta` dicts for specific node IDs in chunked SQL `IN (...)` queries."""
    uniq = list(dict.fromkeys(str(i).strip() for i in node_ids if str(i).strip()))
    if not uniq:
        return {}
    col_sql = _meta_col_sql(conn)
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
    col_sql = _meta_col_sql(conn)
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
        col_sql = _meta_col_sql(conn)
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


