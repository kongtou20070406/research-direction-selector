"""Epistemic Commit Bus & Lossless `/compact` Checkpoints over `ContextGraph` (`rds.ctx_commit.v2`).
Strictly above `{ctx_graph, ctx_index, ctx_line, ctx_lenses, ctx_sig}` and below `ctx_cli` (`SCC=1`).
All mutations acquire OS locks in fixed order: `.graph_writer` (outer) -> `commits.jsonl` (inner).
"""
from __future__ import annotations
import contextlib, hashlib, json, os, re, sys, tempfile
from collections import deque
from pathlib import Path
from typing import Any, Sequence
sys.dont_write_bytecode = True
from rds.kernel import fs as _fs  # noqa: E402
from rds.memory import ctx_graph as _cg, ctx_index as _cidx, ctx_line as _cline, ctx_sig as _sig  # noqa: E402

COMMIT_SCHEMA, CHECKPOINT_SCHEMA = "rds.ctx_commit.v2", "rds.ctx_checkpoint.v2"
COMMITS_FILE, CHECKPOINTS_FILE, REFS_DIR = "commits.jsonl", "checkpoints.jsonl", "refs"
_BRANCH_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_CORE_KEYS = (
    "schema", "branch", "parents", "actor_id", "recorded_at", "message",
    "node_seq", "edge_seq", "added_node_ids", "added_edge_ids", "tainted_node_ids", "refuted_node_ids",
)
_ALERT_STATES = frozenset({"REFUTED", "TAINTED", "MISMATCH", "DISPUTED", "REOPENED"})


def _valid_branch(branch: str) -> str:
    b = str(branch or "").strip()
    if not _BRANCH_RE.fullmatch(b) or b in (".", "..") or ".." in b:
        raise ValueError(f"INVALID_BRANCH_NAME:{branch!r}")
    return b

def _guard_not_in_batch(graph: _cg.ContextGraph) -> None:
    if getattr(graph, "_batch_depth", 0) > 0 or getattr(graph, "_batch_conn", None) is not None:
        raise RuntimeError("CANNOT_COMMIT_INSIDE_BATCH")

@contextlib.contextmanager
def _bus_lock(graph: _cg.ContextGraph):
    with _fs.program_lock(graph.root / ".graph_writer"), _fs.program_lock(graph.root / COMMITS_FILE):
        yield

def _commit_hash(core: dict[str, Any]) -> str:
    blob = json.dumps({k: core[k] for k in _CORE_KEYS}, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return f"cmt_{hashlib.sha256(blob.encode('utf-8')).hexdigest()[:16]}"

def _atomic_write_json(path: Path, obj: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".ref_", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise

def _append_jsonl_fsync(path: Path, obj: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(obj, ensure_ascii=False, sort_keys=True, default=str) + "\n")
        fh.flush()
        os.fsync(fh.fileno())


def _read_jsonl_strict(path: Path, tag: str) -> list[tuple[int, dict[str, Any]]]:
    if not path.is_file():
        return []
    rows: list[tuple[int, dict[str, Any]]] = []
    for ln, raw in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        if not raw.strip():
            continue
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{tag}_CORRUPT_JSON:line={ln}:{exc}") from exc
        if not isinstance(obj, dict):
            raise ValueError(f"{tag}_INVALID_SCHEMA:line={ln}")
        rows.append((ln, obj))
    return rows


def load_commits(graph: _cg.ContextGraph) -> list[dict[str, Any]]:
    """Read and hash-verify every commit in `commits.jsonl` (fail closed on corruption)."""
    out: list[dict[str, Any]] = []
    for ln, obj in _read_jsonl_strict(graph.root / COMMITS_FILE, "COMMIT"):
        if any(k not in obj for k in _CORE_KEYS):
            raise ValueError(f"COMMIT_INVALID_SCHEMA:line={ln}")
        cid = str(obj.get("commit_id") or "")
        if _commit_hash(obj) != cid:
            raise ValueError(f"COMMIT_HASH_MISMATCH:{cid or f'line={ln}'}")
        out.append(obj)
    return out

def get_branch_head(graph: _cg.ContextGraph, branch: str = "main") -> str:
    rp = graph.root / REFS_DIR / f"{_valid_branch(branch)}.json"
    if not rp.is_file():
        return ""
    obj = json.loads(rp.read_text(encoding="utf-8-sig"))
    return str(obj.get("head") or "") if isinstance(obj, dict) else ""

def _graph_seqs_and_delta(graph: _cg.ContextGraph, prev_n: int, prev_e: int) -> tuple[int, int, list[str], list[str]]:
    with graph._conn_ctx() as conn:  # noqa: SLF001
        n_seq = int(conn.execute("SELECT COALESCE(MAX(seq), 0) FROM nodes").fetchone()[0])
        e_seq = int(conn.execute("SELECT COALESCE(MAX(seq), 0) FROM edges").fetchone()[0])
        n_ids = [str(r[0]) for r in conn.execute("SELECT id FROM nodes WHERE seq > ? AND seq <= ? ORDER BY seq", (prev_n, n_seq))]
        e_ids = [str(r[0]) for r in conn.execute("SELECT id FROM edges WHERE seq > ? AND seq <= ? ORDER BY seq", (prev_e, e_seq))]
    return n_seq, e_seq, n_ids, e_ids

def _ancestors_with_depth(by_id: dict[str, dict[str, Any]], start: str) -> dict[str, int]:
    dist: dict[str, int] = {}
    if not start or start not in by_id:
        return dist
    q: deque[tuple[str, int]] = deque([(start, 0)])
    while q:
        cur, d = q.popleft()
        if cur in dist:
            continue
        dist[cur] = d
        q.extend((p, d + 1) for p in (by_id[cur].get("parents") or ()) if p in by_id and p not in dist)
    return dist

def _est_at(graph: _cg.ContextGraph, n_seq: int, e_seq: int) -> dict[str, tuple[str, str]]:
    with graph._conn_ctx() as conn:  # noqa: SLF001
        return _cidx.fetch_effective_states(conn, None, n_cut=int(n_seq), e_cut=int(e_seq))

def _write_commit_unlocked(
    graph: _cg.ContextGraph, *, branch: str, parents: list[str], actor_id: str, message: str,
    n_seq: int, e_seq: int, added_nodes: Sequence[str], added_edges: Sequence[str], recorded_at: str | None = None,
) -> dict[str, Any]:
    est = _est_at(graph, n_seq, e_seq)
    ts = str(recorded_at) if recorded_at is not None else _cg._utc_now()  # noqa: SLF001
    core = {
        "schema": COMMIT_SCHEMA, "branch": branch, "parents": list(parents),
        "actor_id": str(actor_id or "agent").strip() or "agent", "recorded_at": ts,
        "message": str(message or "").strip(), "node_seq": int(n_seq), "edge_seq": int(e_seq),
        "added_node_ids": list(dict.fromkeys(str(x) for x in added_nodes if str(x))),
        "added_edge_ids": list(dict.fromkeys(str(x) for x in added_edges if str(x))),
        "tainted_node_ids": sorted(nid for nid, (st, _) in est.items() if st == "TAINTED"),
        "refuted_node_ids": sorted(nid for nid, (st, _) in est.items() if st == "REFUTED"),
    }
    rec = {"commit_id": _commit_hash(core), **core}
    _append_jsonl_fsync(graph.root / COMMITS_FILE, rec)
    _atomic_write_json(graph.root / REFS_DIR / f"{branch}.json", {"branch": branch, "head": rec["commit_id"], "updated_at": ts})
    return rec


def commit(
    graph: _cg.ContextGraph, *, branch: str = "main", actor_id: str = "agent", message: str = "",
    added_node_ids: Sequence[str] = (), added_edge_ids: Sequence[str] = (), recorded_at: str | None = None,
) -> dict[str, Any]:
    """Append a content-addressed commit under ordered OS locks and advance `refs/<branch>.json`."""
    _guard_not_in_batch(graph)
    br = _valid_branch(branch)
    with _bus_lock(graph):
        by_id, head = {c["commit_id"]: c for c in load_commits(graph)}, get_branch_head(graph, br)
        if head and head not in by_id:
            raise KeyError(f"BRANCH_HEAD_MISSING:{br}:{head}")
        prev = by_id.get(head) if head else None
        n_seq, e_seq, auto_n, auto_e = _graph_seqs_and_delta(graph, int(prev["node_seq"]) if prev else 0, int(prev["edge_seq"]) if prev else 0)
        add_n = list(dict.fromkeys([*auto_n, *(str(x) for x in added_node_ids if str(x))]))
        add_e = list(dict.fromkeys([*auto_e, *(str(x) for x in added_edge_ids if str(x))]))
        if prev is not None and not add_n and not add_e and not str(message or "").strip():
            return {"ok": True, "reused": True, "commit": prev}
        rec = _write_commit_unlocked(
            graph, branch=br, parents=([head] if head else []), actor_id=actor_id, message=message,
            n_seq=n_seq, e_seq=e_seq, added_nodes=add_n, added_edges=add_e, recorded_at=recorded_at,
        )
        return {"ok": True, "reused": False, "commit": rec}


def merge_branch(
    graph: _cg.ContextGraph, source_branch: str, *, target_branch: str = "main", actor_id: str = "coordinator", message: str = "",
) -> dict[str, Any]:
    """Merge `source_branch` into `target_branch` via maximal-ancestor LCA and scope-aware conflict detection."""
    _guard_not_in_batch(graph)
    src_b, dst_b = _valid_branch(source_branch), _valid_branch(target_branch)
    if src_b == dst_b:
        raise ValueError(f"CANNOT_MERGE_SELF:{src_b}")
    with _bus_lock(graph):
        by_id = {c["commit_id"]: c for c in load_commits(graph)}
        src_h, dst_h = get_branch_head(graph, src_b), get_branch_head(graph, dst_b)
        if not src_h or src_h not in by_id:
            raise KeyError(f"SOURCE_BRANCH_NOT_FOUND:{src_b}")
        if dst_h and dst_h not in by_id:
            raise KeyError(f"TARGET_BRANCH_NOT_FOUND:{dst_b}")
        src_anc, dst_anc = _ancestors_with_depth(by_id, src_h), _ancestors_with_depth(by_id, dst_h)
        if src_h in dst_anc:
            return {"ok": True, "already_merged": True, "lca": src_h, "commit": by_id[dst_h], "merged_nodes": 0, "merged_edges": 0, "conflicts": [], "scoped_boundaries": []}
        common = set(src_anc) & set(dst_anc)
        c_ancs = {cid: _ancestors_with_depth(by_id, cid) for cid in common}
        max_common = [cid for cid in common if not any(cid != o and cid in c_ancs[o] for o in common)]
        lca = min(max_common, key=lambda cid: (src_anc[cid] + dst_anc[cid], cid)) if max_common else ""
        branch_cids = [cid for cid in (*src_anc, *dst_anc) if cid not in c_ancs.get(lca, {})]
        add_n = list(dict.fromkeys(nid for cid in branch_cids for nid in by_id[cid]["added_node_ids"]))
        add_e = list(dict.fromkeys(eid for cid in branch_cids for eid in by_id[cid]["added_edge_ids"]))
        n_seq = max(int(by_id[src_h]["node_seq"]), int(by_id[dst_h]["node_seq"]) if dst_h else 0)
        e_seq = max(int(by_id[src_h]["edge_seq"]), int(by_id[dst_h]["edge_seq"]) if dst_h else 0)
        all_edges = {e.id: e for e in graph.find_edges(limit=None)}
        sup_by_tgt: dict[str, list[tuple[str, Any]]] = {}
        ref_by_tgt: dict[str, list[tuple[str, Any]]] = {}
        for eid in set(add_e):
            if (ed := all_edges.get(eid)) and ed.kind == "derived_from" and ed.role in ("supports", "refutes"):
                (sup_by_tgt if ed.role == "supports" else ref_by_tgt).setdefault(ed.dst, []).append((ed.src, ed.scope))
        conflicts, scoped_bounds = [], []
        for tgt in sorted(set(sup_by_tgt) & set(ref_by_tgt)):
            ovs = [_sig.scope_overlap(s_sc, r_sc) for _, s_sc in sup_by_tgt[tgt] for _, r_sc in ref_by_tgt[tgt]]
            entry = {"target_id": tgt, "supports": sorted({s for s, _ in sup_by_tgt[tgt]}), "refutes": sorted({r for r, _ in ref_by_tgt[tgt]})}
            (scoped_bounds if all(ov == "no" for ov in ovs) else conflicts).append(entry if all(ov == "no" for ov in ovs) else {**entry, "overlaps": sorted(set(ovs))})
        rec = _write_commit_unlocked(
            graph, branch=dst_b, parents=[p for p in (dst_h, src_h) if p], actor_id=actor_id,
            message=str(message or f"Merge {src_b} into {dst_b}"), n_seq=n_seq, e_seq=e_seq, added_nodes=add_n, added_edges=add_e,
        )
        return {
            "ok": True, "already_merged": False, "lca": lca, "commit": rec,
            "merged_nodes": len(add_n), "merged_edges": len(add_e), "conflicts": conflicts, "scoped_boundaries": scoped_bounds,
        }


def since_commit(graph: _cg.ContextGraph, base_commit_id: str, *, branch: str = "main", max_tokens: int = 300) -> dict[str, Any]:
    """Compute peer-agent invalidation delta between fixed `(base, head)` commit snapshots."""
    br, commits = _valid_branch(branch), load_commits(graph)
    by_id = {c["commit_id"]: c for c in commits}
    if base_commit_id not in by_id:
        raise KeyError(f"COMMIT_NOT_FOUND:{base_commit_id}")
    head = get_branch_head(graph, br)
    if not head or head not in by_id:
        raise KeyError(f"BRANCH_HEAD_NOT_FOUND:{br}")
    base_anc, head_anc = _ancestors_with_depth(by_id, base_commit_id), _ancestors_with_depth(by_id, head)
    delta_cids = [c["commit_id"] for c in commits if c["commit_id"] in head_anc and c["commit_id"] not in base_anc]
    base_nids = {nid for cid in base_anc for nid in by_id[cid]["added_node_ids"]}
    base_eids = {eid for cid in base_anc for eid in by_id[cid]["added_edge_ids"]}
    new_nodes = list(dict.fromkeys(nid for cid in delta_cids for nid in by_id[cid]["added_node_ids"] if nid not in base_nids))
    new_edges = list(dict.fromkeys(eid for cid in delta_cids for eid in by_id[cid]["added_edge_ids"] if eid not in base_eids))
    h_n, h_e = int(by_id[head]["node_seq"]), int(by_id[head]["edge_seq"])
    b_est, h_est = _est_at(graph, int(by_id[base_commit_id]["node_seq"]), int(by_id[base_commit_id]["edge_seq"])), _est_at(graph, h_n, h_e)
    diff_st = lambda st: sorted(nid for nid, (cur, _) in h_est.items() if cur == st and (b_est.get(nid) or ("", ""))[0] != st)
    n_ref, n_tnt, n_reo, n_dis, n_mis = diff_st("REFUTED"), diff_st("TAINTED"), diff_st("REOPENED"), diff_st("DISPUTED"), diff_st("MISMATCH")
    r_ids = list(dict.fromkeys([*n_ref, *n_tnt, *n_reo, *n_dis, *n_mis, *new_nodes]))
    rendered, _ = _cline.render_ctx_sections(graph, [("DELTA", r_ids)], max_tokens=max_tokens, effective_states=h_est, seq_cut=(h_n, h_e))
    return {
        "ok": True, "branch": br, "base_commit_id": base_commit_id, "head_commit_id": head, "commits_delta": delta_cids,
        "new_node_ids": new_nodes, "new_edge_ids": new_edges, "newly_refuted": n_ref, "newly_tainted": n_tnt,
        "newly_reopened": n_reo, "newly_disputed": n_dis, "newly_mismatch": n_mis, "rendered": rendered,
    }


def save_checkpoint(
    graph: _cg.ContextGraph, *, goal: str, pinned_ids: Sequence[str] = (), active_frontier_ids: Sequence[str] = (),
    open_obligations: Sequence[str] = (), residual: str = "", reopen_if: str = "", actor_id: str = "agent", branch: str = "main",
) -> dict[str, Any]:
    """Save a lossless `/compact` working-set checkpoint node and pin current branch commit."""
    _guard_not_in_batch(graph)
    br, goal_clean = _valid_branch(branch), str(goal or "").strip()
    if not goal_clean:
        raise ValueError("CHECKPOINT_GOAL_REQUIRED")
    pinned = list(dict.fromkeys(str(x).strip() for x in pinned_ids if str(x).strip()))
    frontier = list(dict.fromkeys(str(x).strip() for x in active_frontier_ids if str(x).strip()))
    all_refs = list(dict.fromkeys([*pinned, *frontier]))
    if missing := [rid for rid in all_refs if rid not in (graph.get_nodes_by_ids(all_refs) if all_refs else {})]:
        raise ValueError(f"CHECKPOINT_UNRESOLVED_IDS:{','.join(missing[:8])}")
    pre_head = get_branch_head(graph, br)
    if pre_head and pre_head not in {c["commit_id"] for c in load_commits(graph)}:
        raise KeyError(f"BRANCH_HEAD_MISSING:{br}:{pre_head}")
    ts, res_s, reo_s = _cg._utc_now(), str(residual).strip(), str(reopen_if).strip()  # noqa: SLF001
    obligs = [str(x).strip() for x in open_obligations if str(x).strip()]
    payload = {
        "kind": "checkpoint", "schema": CHECKPOINT_SCHEMA, "status": "pass", "text": goal_clean, "goal": goal_clean,
        "branch": br, "actor_id": str(actor_id or "agent"), "pinned_ids": pinned, "active_frontier_ids": frontier,
        "open_obligations": obligs, **({"residual": res_s} if res_s else {}), **({"reopen_if": reo_s} if reo_s else {}),
    }
    with graph.batch():
        cnode = graph.add_node(
            logical_id=f"checkpoint:{br}:{hashlib.sha256(f'{goal_clean}:{ts}'.encode('utf-8')).hexdigest()[:10]}",
            media_type="application/json", payload=payload, tags=("checkpoint", f"branch:{br}"), recorded_at=ts,
        )
        eids = [graph.add_edge(cnode.id, pid, "derived_from", role="checkpoint_pin").id for pid in pinned]
    with _bus_lock(graph):
        by_id, head = {c["commit_id"]: c for c in load_commits(graph)}, get_branch_head(graph, br)
        if head and head not in by_id:
            raise KeyError(f"BRANCH_HEAD_MISSING:{br}:{head}")
        prev = by_id.get(head) if head else None
        n_seq, e_seq, auto_n, auto_e = _graph_seqs_and_delta(graph, int(prev["node_seq"]) if prev else 0, int(prev["edge_seq"]) if prev else 0)
        cmt = _write_commit_unlocked(
            graph, branch=br, parents=([head] if head else []), actor_id=actor_id, message=f"checkpoint: {goal_clean[:64]}",
            n_seq=n_seq, e_seq=e_seq, added_nodes=list(dict.fromkeys([*auto_n, cnode.id])), added_edges=list(dict.fromkeys([*auto_e, *eids])), recorded_at=ts,
        )
        cp_rec = {
            "schema": CHECKPOINT_SCHEMA, "checkpoint_id": cnode.id, "commit_id": cmt["commit_id"], "branch": br, "recorded_at": ts,
            "goal": goal_clean, "pinned_ids": pinned, "active_frontier_ids": frontier, "open_obligations": obligs, "residual": res_s, "reopen_if": reo_s,
        }
        _append_jsonl_fsync(graph.root / CHECKPOINTS_FILE, cp_rec)
    rendered, _ = _cline.render_ctx_sections(graph, [("PINNED", pinned), ("FRONTIER", frontier)], max_tokens=450)
    return {"ok": True, "checkpoint_id": cnode.id, "commit_id": cmt["commit_id"], "checkpoint": cp_rec, "rendered": rendered}


def load_checkpoint(graph: _cg.ContextGraph, checkpoint_id: str = "", *, branch: str = "main", budget: int = 450) -> dict[str, Any]:
    """Load named or latest branch checkpoint, flagging missing/TMS-invalidated pinned nodes within budget."""
    br = _valid_branch(branch)
    recs = [obj for _, obj in _read_jsonl_strict(graph.root / CHECKPOINTS_FILE, "CHECKPOINT")]
    target = next((r for r in reversed(recs) if (str(r.get("checkpoint_id") or "") == checkpoint_id if checkpoint_id else str(r.get("branch") or "") == br)), None)
    if target is None:
        raise KeyError(f"CHECKPOINT_NOT_FOUND:{checkpoint_id or br}")
    cp_id, cp_cmt = str(target.get("checkpoint_id") or ""), str(target.get("commit_id") or "")
    if not cp_id or graph.get_node(cp_id) is None:
        raise KeyError(f"CHECKPOINT_NODE_MISSING:{cp_id}")
    if not cp_cmt or cp_cmt not in {c["commit_id"] for c in load_commits(graph)}:
        raise ValueError(f"CHECKPOINT_COMMIT_MISSING:{cp_cmt}")
    pinned, frontier = list(target.get("pinned_ids") or ()), list(target.get("active_frontier_ids") or ())
    found_pins = graph.get_nodes_by_ids(pinned) if pinned else {}
    est = graph.effective_state_map(list(dict.fromkeys([*pinned, *frontier]))) if (pinned or frontier) else {}
    stale_pinned = [
        {"node_id": pid, "effective_state": "MISSING", "taint_root_id": ""} if pid not in found_pins
        else {"node_id": pid, "effective_state": est[pid][0], "taint_root_id": est[pid][1]}
        for pid in pinned if pid not in found_pins or (pid in est and est[pid][0] in _ALERT_STATES)
    ]
    hdr_parts = [f'// checkpoint={cp_id[:12]} branch={target.get("branch") or br} goal="{target["goal"][:80]}"']
    if target.get("reopen_if"):
        hdr_parts.append(f'// reopen_if: "{target["reopen_if"]}"')
    if target.get("residual"):
        hdr_parts.append(f'// residual: "{target["residual"]}"')
    hdr, eff_b = "\n".join(hdr_parts), max(1, int(budget))
    if (len(hdr) + 4) // 4 > eff_b:
        rendered = hdr[: max(1, eff_b * 4 - 1)].rstrip() + "\n"
    else:
        body, _ = _cline.render_ctx_sections(graph, [("PINNED", pinned), ("FRONTIER", frontier)], max_tokens=max(0, eff_b - (len(hdr) + 4) // 4), effective_states=est)
        rendered = f"{hdr}\n{body}".strip() + "\n"
    return {"ok": True, "checkpoint": target, "stale_pinned": stale_pinned, "rendered": rendered, "estimated_tokens": (len(rendered) + 3) // 4}


def handle_bus_cli(args: Any, graph: _cg.ContextGraph) -> dict[str, Any]:
    """Compact CLI dispatch for `commit|merge|since-commit|checkpoint-save|checkpoint-load`."""
    g = lambda k, d="": getattr(args, k, d)
    sub = str(g("bus_cmd", None) or g("graph_cmd", "") or "").strip().lower().replace("_", "-")
    if sub == "commit":
        return commit(graph, branch=g("branch", "main"), actor_id=g("actor", "agent"), message=g("message"), added_node_ids=g("nodes") or (), added_edge_ids=g("edges") or ())
    if sub == "merge":
        return merge_branch(graph, g("source_branch", None) or g("source"), target_branch=g("target_branch", "main"), actor_id=g("actor", "coordinator"), message=g("message"))
    if sub in ("since", "since-commit"):
        return since_commit(graph, g("base_commit", None) or g("base"), branch=g("branch", "main"), max_tokens=int(g("max_tokens", 300) or 300))
    if sub == "checkpoint-save":
        return save_checkpoint(
            graph, goal=g("goal"), pinned_ids=g("pinned", ()) or (), active_frontier_ids=g("frontier", ()) or (),
            open_obligations=g("obligations", ()) or (), residual=g("residual"), reopen_if=g("reopen_if"),
            actor_id=g("actor", "agent"), branch=g("branch", "main"),
        )
    if sub == "checkpoint-load":
        return load_checkpoint(graph, checkpoint_id=g("checkpoint_id"), branch=g("branch", "main"), budget=int(g("budget", 450) or 450))
    raise ValueError(f"UNKNOWN_BUS_CMD:{sub!r}")
