"""Fail-closed PROV-JSON & Lean4 export adapters + idempotent lossless TraceKB importer for `ctx_graph`."""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from rds.memory import ctx_graph as _cg  # noqa: E402

ADAPTER_VERSION = "rds.ctx_adapters.v1"
_LEAN_OK_STATUSES = frozenset({"verified", "proved"})
_PROPOSITION_KINDS = frozenset({"proposition", "claim", "hypothesis", "assumption", "lemma", "dead_end", "heuristic"})
_LEAN_FORBIDDEN_RE = re.compile(r"\b(?:sorry|admit|axiom)\b")
_PROV_RELS = {
    "used": ("used", "prov:activity", "prov:entity"),
    "generated": ("wasGeneratedBy", "prov:activity", "prov:entity"),
    "associated": ("wasAssociatedWith", "prov:activity", "prov:agent"),
    "derived_from": ("wasDerivedFrom", "prov:generatedEntity", "prov:usedEntity"),
}


def _snap_label(snapshot: str | dict[str, Any] | None) -> str:
    return snapshot["snapshot_id"] if isinstance(snapshot, dict) else str(snapshot or "head")


def _manifest(
    overall: str, snap: str, profile: str, entries: list[dict[str, Any]],
    preserved: list[str], sidecar: list[str], unresolved: list[str], unsupported: list[str],
) -> dict[str, Any]:
    return {
        "overall": overall, "source_snapshot": snap, "source_schema_version": _cg.SCHEMA_VERSION,
        "adapter_version": ADAPTER_VERSION, "target_profile": profile, "exported_objects": len(entries),
        "preserved_semantics": preserved, "sidecar_only_semantics": sidecar,
        "unresolved_obligations": unresolved, "unsupported_features": unsupported, "entries": entries,
    }


def export_prov_json(graph: _cg.ContextGraph, snapshot: str | dict[str, Any] | None = None) -> dict[str, Any]:
    """Export pinned snapshot to W3C PROV-JSON with explicit semantic-loss manifest."""
    nodes, edges = graph.list_nodes(limit=None, snapshot=snapshot), graph.find_edges(limit=None, snapshot=snapshot)
    node_ids, out_kinds, assoc_targets = {n.id for n in nodes}, {}, set()
    for e in edges:
        out_kinds.setdefault(e.src, set()).add(e.kind)
        if e.kind == "associated":
            assoc_targets.add(e.dst)
    prov: dict[str, dict[str, Any]] = {k: {} for k in ("entity", "activity", "agent", "used", "wasGeneratedBy", "wasAssociatedWith", "wasDerivedFrom")}
    sidecar, dangling, entries = set(), False, []
    for n in nodes:
        p = n.payload if isinstance(n.payload, dict) else {}
        hint = str(p.get("prov_type") or n.attrs.get("prov_type") or "").lower()
        if hint in ("activity", "agent", "entity"):
            ptype = hint
        else:
            ptype = "agent" if n.id in assoc_targets else ("activity" if (out_kinds.get(n.id, set()) & {"used", "generated", "associated"}) else "entity")
        rec: dict[str, Any] = {"rds:logical_id": n.logical_id, "rds:media_type": n.media_type, "rds:recorded_at": n.recorded_at}
        if n.valid_time:
            rec["rds:valid_time"] = n.valid_time
        if n.blob_ref:
            rec["rds:blob_ref"] = n.blob_ref
        if n.span is not None:
            rec["rds:span"] = list(n.span)
        if n.tags:
            rec["rds:tags"] = list(n.tags)
            sidecar.add("rds:tags")
        node_sc = False
        for flag, key, val in ((n.payload is not None, "rds:payload", n.payload), (bool(n.attrs), "rds:attrs", n.attrs)):
            if flag:
                rec[key], node_sc = val, True
                sidecar.add(key)
        prov[ptype][n.id] = rec
        entries.append({"id": n.id, "prov_type": ptype, "status": "SIDECAR" if node_sc else "EXACT"})
    for e in edges:
        dangling = dangling or (e.src not in node_ids) or (e.dst not in node_ids)
        attrs: dict[str, Any] = {"rds:recorded_at": e.recorded_at, "rds:revision": e.revision}
        for val, key in ((e.role, "prov:role"), (e.scope, "rds:scope"), (e.qualifiers, "rds:qualifiers")):
            if val:
                attrs[key] = val
                sidecar.add(key)
        if e.revision not in (None, 1):
            sidecar.add("rds:revision")
        if spec := _PROV_RELS.get(e.kind):
            prov[spec[0]][e.id] = {spec[1]: e.src, spec[2]: e.dst, **attrs}
    overall = "PARTIAL" if dangling else ("SIDECAR" if sidecar else "EXACT")
    pres = ["nodes", "used", "wasGeneratedBy", "wasAssociatedWith", "wasDerivedFrom"]
    unsup = ["dangling_edge_endpoints"] if dangling else []
    return {"artifact": prov, "manifest": _manifest(overall, _snap_label(snapshot), "PROV-JSON@1.0", entries, pres, sorted(sidecar), [], unsup)}


def _valid_checker_receipt_obj(obj: Any, node: _cg.Node, formal: dict[str, Any], *, is_blob: bool) -> tuple[bool, str]:
    if not isinstance(obj, dict):
        return False, "receipt_not_dict"
    if str(obj.get("receipt_kind") or "").lower() != "lean4_checker_receipt" and str(obj.get("checker") or "").lower() != "lean4":
        return False, "missing_lean4_checker_receipt_kind"
    if str(obj.get("status") or "").lower() != "verified":
        return False, "receipt_status_not_verified"
    ec, sc = obj.get("exit_code"), obj.get("sorry_count")
    if not (isinstance(ec, int) and not isinstance(ec, bool) and ec == 0):
        return False, "receipt_exit_code_nonzero_or_missing"
    if not (isinstance(sc, int) and not isinstance(sc, bool) and sc == 0):
        return False, "receipt_sorry_count_invalid"
    id_targets, ob_thm, matched = {str(x) for x in (node.id, node.logical_id) if str(x or "").strip()}, str(formal.get("theorem") or "").strip(), 0
    for key in ("obligation_id", "proposition_id"):
        if val := str(obj.get(key) or "").strip():
            if val not in id_targets:
                return False, f"receipt_{key}_conflict"
            matched += 1
    if rcpt_thm := str(obj.get("theorem") or "").strip():
        if not ob_thm or rcpt_thm != ob_thm:
            return False, "receipt_theorem_conflict"
        matched += 1
    if matched == 0:
        return False, "receipt_binding_mismatch"
    if node.blob_ref and not is_blob:
        src_sha = str(obj.get("source_sha256") or "").strip().lower()
        if not src_sha or src_sha.split(":", 1)[-1] != node.blob_ref.split(":", 1)[-1].lower():
            return False, "receipt_source_sha_mismatch"
    return True, "ok"


def _check_lean_receipt(graph: _cg.ContextGraph, node: _cg.Node, formal: dict[str, Any], snapshot: str | dict[str, Any] | None) -> tuple[bool, str]:
    if raw_ref := str(formal.get("receipt_ref") or "").strip():
        if (rcpt_nd := graph.get_node(raw_ref, snapshot=snapshot)) is not None:
            cand = rcpt_nd.payload if isinstance(rcpt_nd.payload, dict) else None
            if cand is None and rcpt_nd.blob_ref:
                try:
                    cand = json.loads(graph.restore_blob(rcpt_nd.blob_ref).decode("utf-8"))
                except Exception:
                    return False, "invalid_receipt_node_blob"
            ok, why = _valid_checker_receipt_obj(cand, node, formal, is_blob=False)
            return (True, raw_ref) if ok else (False, why)
        if raw_ref.startswith("sha256:"):
            try:
                obj = json.loads(graph.restore_blob(raw_ref).decode("utf-8"))
            except Exception:
                return False, "invalid_receipt_blob"
            ok, why = _valid_checker_receipt_obj(obj, node, formal, is_blob=False)
            return (True, raw_ref) if ok else (False, why)
        return False, "unresolvable_receipt_ref"
    if node.blob_ref:
        try:
            stripped = graph.restore_blob(node.blob_ref).decode("utf-8", errors="strict").strip()
        except Exception:
            return False, "unreadable_blob"
        if not stripped.startswith("{"):
            return False, "raw_lean_source_unverified"
        try:
            obj = json.loads(stripped)
        except ValueError:
            return False, "invalid_json_receipt"
        ok, why = _valid_checker_receipt_obj(obj, node, formal, is_blob=True)
        return (True, node.blob_ref) if ok else (False, why)
    return False, "missing_receipt"


def export_lean_obligations(graph: _cg.ContextGraph, snapshot: str | dict[str, Any] | None = None) -> dict[str, Any]:
    """Separate strictly verified Lean 4 receipts from open obligations (never fabricates proofs)."""
    nodes, edges = graph.list_nodes(limit=None, snapshot=snapshot), graph.find_edges(limit=None, snapshot=snapshot)
    node_map, used_by_src, targets_to_assess = {n.id: n for n in nodes}, {}, {}
    for e in edges:
        if e.kind == "used":
            used_by_src.setdefault(e.src, []).append(e)
            if e.role == "target":
                targets_to_assess.setdefault(e.dst, []).append(e.src)

    def _bad_asm(nid: str) -> str:
        for sid in (nid, *targets_to_assess.get(nid, ())):
            for e in used_by_src.get(sid, ()):
                if e.role == "assumption":
                    and_nd = node_map.get(e.dst)
                    ap = and_nd.payload if (and_nd and isinstance(and_nd.payload, dict)) else {}
                    if str(ap.get("status") or (and_nd.attrs.get("status") if and_nd else "") or "").lower() not in ("verified", "verified_in_scope", "proved"):
                        return e.dst
        return ""

    verified, open_obs, entries = [], [], []
    for n in nodes:
        p = n.payload if isinstance(n.payload, dict) else {}
        kind = str(p.get("kind") or n.attrs.get("kind") or "").lower()
        formal = p.get("formal") if isinstance(p.get("formal"), dict) else None
        if kind not in _PROPOSITION_KINDS and formal is None:
            continue
        text = str(p.get("text") or p.get("statement") or p.get("claim") or n.logical_id or n.id[:12]).strip()
        if not formal or str(formal.get("language") or "").lower() != "lean4":
            open_obs.append({"id": n.id, "logical_id": n.logical_id, "text": text, "expression": "", "reason": "no_formal_lean4_expression"})
            entries.append({"id": n.id, "status": "OPEN_OBLIGATION"})
            continue
        st, raw_sc, expr = str(formal.get("status") or "").lower(), formal.get("sorry_count"), str(formal.get("expression") or "").strip()
        sorry_ok = isinstance(raw_sc, int) and not isinstance(raw_sc, bool) and raw_sc == 0
        expr_ok = bool(expr) and not _LEAN_FORBIDDEN_RE.search(expr)
        rcpt_ok, rcpt_val = _check_lean_receipt(graph, n, formal, snapshot)
        bad_a = _bad_asm(n.id)
        if st in _LEAN_OK_STATUSES and sorry_ok and expr_ok and rcpt_ok and not bad_a:
            verified.append({"id": n.id, "logical_id": n.logical_id, "expression": expr, "receipt": rcpt_val})
            entries.append({"id": n.id, "status": "VERIFIED"})
        else:
            why = f"status={st or 'open'} sorry_ok={sorry_ok} expr_ok={expr_ok} receipt={rcpt_val} unverified_asm={bad_a or 'none'}"
            open_obs.append({"id": n.id, "logical_id": n.logical_id, "text": text, "expression": expr, "reason": why})
            entries.append({"id": n.id, "status": "OPEN_OBLIGATION"})
    overall = "BLOCKED" if not verified else ("PARTIAL" if open_obs else "EXACT")
    unsup = ["no_verified_lean4_expressions" if open_obs else "no_proposition_nodes"] if not verified else []
    pres = ["verified_lean4_receipts"] if verified else []
    return {
        "artifact": {"verified_receipts": verified, "open_obligations": open_obs, "note": "Open obligations carry no fabricated proofs."},
        "manifest": _manifest(overall, _snap_label(snapshot), "Lean4-Obligations@1.0", entries, pres, [], [o["id"] for o in open_obs], unsup),
    }


def _fp(lid: str, mt: str, payload: Any, bref: str, tags: tuple[str, ...], attrs: dict[str, Any]) -> str:
    raw = json.dumps({"l": lid, "m": mt, "p": payload, "b": bref, "t": list(tags), "a": attrs}, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def import_tracekb_dir(graph: _cg.ContextGraph, tracekb_root: Path | str) -> dict[str, Any]:
    """Idempotent lossless importer for legacy TraceKB directories (`factsheets/`, `traces/`, `index/`)."""
    root = Path(tracekb_root).expanduser().resolve()
    fs_files = sorted((root / "factsheets").glob("*.json")) if (root / "factsheets").is_dir() else []
    tr_files = sorted((root / "traces").glob("*.md")) if (root / "traces").is_dir() else []
    idx_files = sorted((root / "index").glob("*.jsonl")) if (root / "index").is_dir() else []
    node_idx = {_fp(n.logical_id, n.media_type, n.payload, n.blob_ref, n.tags, n.attrs): n.id for n in graph.list_nodes(limit=None)}
    edge_idx = {(e.src, e.dst, e.kind, e.role, json.dumps(e.scope, ensure_ascii=False, sort_keys=True, default=str)) for e in graph.find_edges(limit=None)}
    stats = {"verified_byte_hashes": 0, "nodes_created": 0, "edges_created": 0, "reused_nodes": 0, "reused_edges": 0}
    missing_files, errors = [], []

    def _put(lid: str, payload: Any, vt: str = "", mt: str = "application/json", bref: str = "", tags: tuple[str, ...] = (), attrs: dict[str, Any] | None = None) -> str:
        eff_a = dict(attrs or {})
        key = _fp(lid, mt, payload, bref, tags, eff_a)
        if existing := node_idx.get(key):
            stats["reused_nodes"] += 1
            return existing
        nd = graph.add_node(payload=payload, logical_id=lid, valid_time=vt, media_type=mt, blob_ref=bref, tags=tags, attrs=eff_a)
        node_idx[key] = nd.id
        stats["nodes_created"] += 1
        return nd.id

    def _wire(*quads: tuple[str, str, str, str]) -> None:
        for src, dst, kind, role in quads:
            if (ekey := (src, dst, kind, role, "{}")) in edge_idx:
                stats["reused_edges"] += 1
            else:
                graph.add_edge(src, dst, kind, role=role, scope={})
                edge_idx.add(ekey)
                stats["edges_created"] += 1

    def _put_raw(path: Path, lid: str, mt: str, tags: tuple[str, ...]) -> tuple[str, bytes]:
        raw = path.read_bytes()
        bref = graph.store_blob(raw)
        if graph.restore_blob(bref) != raw:
            raise ValueError(f"BLOB_ROUNDTRIP_MISMATCH:{path.name}:{bref}")
        stats["verified_byte_hashes"] += 1
        return _put(lid, {"source_file": path.name, "byte_length": len(raw)}, mt=mt, bref=bref, tags=tags, attrs={"kind": "raw", "byte_length": len(raw)}), raw

    with (graph.batch() if hasattr(graph, "batch") else contextlib.nullcontext()):
        raw_md = {p.stem: _put_raw(p, f"trace_md:{p.stem}", "text/markdown", ("tracekb", "raw", "markdown"))[0] for p in tr_files}
        for idx_p in idx_files:
            _put_raw(idx_p, f"tracekb_index:{idx_p.name}", "application/x-ndjson", ("tracekb", "raw", "index"))
        for fs_p in fs_files:
            raw_nid, raw_bytes = _put_raw(fs_p, f"factsheet_raw:{fs_p.stem}", "application/json", ("tracekb", "raw", "factsheet"))
            try:
                obj = json.loads(raw_bytes.decode("utf-8"))
                if not isinstance(obj, dict):
                    raise ValueError(f"expected JSON object, got {type(obj).__name__}")
                for lk in ("tags", "dead_ends", "evidence_ledger", "heuristics", "self_audits"):
                    if obj.get(lk) is not None and not isinstance(obj[lk], list):
                        raise ValueError(f"field {lk!r} must be a list")
                for dk in ("problem", "provenance", "pivot"):
                    if obj.get(dk) is not None and not isinstance(obj[dk], dict):
                        raise ValueError(f"field {dk!r} must be an object")
                tid, ds = str(obj.get("trace_id") or fs_p.stem), str(obj.get("date") or "")
                ltags = ["PartialScope", "PointEstimateNoCI"] if not obj.get("scope") else []
                tr_p = {
                    "kind": "trace", "prov_type": "activity", "trace_id": tid, "slug": obj.get("slug", fs_p.stem),
                    "title": obj.get("title", ""), "outcome": obj.get("outcome", ""), "project": obj.get("project", ""),
                    "problem": obj.get("problem") or {}, "provenance": obj.get("provenance") or {},
                }
                t_tags = ("tracekb", "trace", *(str(t) for t in (obj.get("tags") or ())))
                tr_id = _put(f"trace:{tid}", tr_p, ds, tags=t_tags, attrs={"legacy_tags": ltags, "assumptions_reviewed": False})
            except Exception as exc:
                errors.append({"file": fs_p.name, "error": str(exc)})
                q_p = {"kind": "quarantine", "error": str(exc), "file": fs_p.name}
                q_id = _put(f"quarantine:{fs_p.stem}", q_p, tags=("tracekb", "quarantine"), attrs={"legacy_tags": ["MalformedFactsheet"]})
                _wire((q_id, raw_nid, "derived_from", "source"))
                continue
            _wire((tr_id, raw_nid, "used", "evidence"))
            if md_nid := raw_md.get(fs_p.stem):
                _wire((tr_id, md_nid, "used", "evidence"))
            else:
                missing_files.append(f"traces/{fs_p.stem}.md")
            has_w = bool((obj.get("provenance") or {}).get("primary_truth_refs")) if isinstance(obj.get("provenance"), dict) else False
            for idx, de in enumerate(obj.get("dead_ends") or (), 1):
                if isinstance(de, dict):
                    de_p = {
                        "kind": "dead_end", "statement": de.get("attempt") or de.get("name") or "", "name": de.get("name", ""),
                        "exact_cause": de.get("exact_cause", ""), "reentry_boundary": de.get("reentry_boundary", ""),
                        "is_local_patch": de.get("is_local_patch"), "status": "refuted" if has_w else "unresolved",
                    }
                    de_id = _put(f"dead_end:{tid}:{idx}", de_p, ds, tags=("tracekb", "dead_end"), attrs={"legacy_tags": ltags or ["LegacyUnwitnessed"]})
                    a_p = {
                        "kind": "assessment", "prov_type": "activity", "outcome": "REJECT",
                        "basis": "DETERMINISTIC" if has_w else "LEGACY_UNWITNESSED", "assumptions_reviewed": False,
                        "scope": {"reentry_boundary": de.get("reentry_boundary", "")} if de.get("reentry_boundary") else {},
                    }
                    a_id = _put(f"assess_dead_end:{tid}:{idx}", a_p, ds, tags=("tracekb", "assessment"))
                    _wire((tr_id, de_id, "generated", "dead_end"), (de_id, raw_nid, "derived_from", "source"), (a_id, de_id, "used", "target"), (a_id, raw_nid, "used", "evidence"))
            for idx, ev in enumerate(obj.get("evidence_ledger") or (), 1):
                if isinstance(ev, dict):
                    cl_p = {"kind": "claim", "text": ev.get("claim", ""), "min_evidence": ev.get("min_evidence", ""), "status": str(ev.get("status") or "unresolved").lower()}
                    cl_id = _put(f"claim:{tid}:{idx}", cl_p, ds, tags=("tracekb", "claim"), attrs={"legacy_tags": ltags})
                    _wire((tr_id, cl_id, "generated", "claim"), (cl_id, raw_nid, "derived_from", "source"))
                    if (dep := str(ev.get("remaining_dependency") or "").strip()) and dep.lower() not in ("none", "n/a", "-"):
                        d_id = _put(f"assumption:{tid}:{idx}", {"kind": "assumption", "text": dep, "status": "unresolved"}, ds, tags=("tracekb", "assumption"))
                        a_p = {"kind": "assessment", "prov_type": "activity", "outcome": "UNKNOWN", "basis": "UNKNOWN", "assumptions_reviewed": False}
                        a_id = _put(f"assess_claim:{tid}:{idx}", a_p, ds, tags=("tracekb", "assessment"))
                        _wire((a_id, cl_id, "used", "target"), (a_id, d_id, "used", "assumption"), (a_id, raw_nid, "used", "evidence"))
            if isinstance(pv := obj.get("pivot"), dict) and pv.get("new_object_definition"):
                pv_p = {
                    "kind": "proposition", "text": pv["new_object_definition"], "pivot_type": pv.get("pivot_type", ""),
                    "why_stop_patching": pv.get("why_stop_patching", ""), "status": "supported_in_scope" if pv.get("anchors") else "unresolved",
                }
                pv_id = _put(f"pivot:{tid}", pv_p, ds, tags=("tracekb", "pivot"))
                _wire((tr_id, pv_id, "generated", "pivot"), (pv_id, raw_nid, "derived_from", "source"))
            for idx, h in enumerate(obj.get("heuristics") or (), 1):
                if isinstance(h, dict):
                    h_p = {"kind": "heuristic", "category": h.get("category", ""), "condition_if": h.get("condition_if", ""), "action_do": h.get("action_do", "")}
                    _wire((tr_id, _put(f"heuristic:{tid}:{idx}", h_p, ds, tags=("tracekb", "heuristic")), "generated", "heuristic"))
            for idx, sa in enumerate(obj.get("self_audits") or (), 1):
                if isinstance(sa, dict):
                    _wire((tr_id, _put(f"self_audit:{tid}:{idx}", {"kind": "self_audit", **sa}, ds, tags=("tracekb", "self_audit")), "generated", "audit"))
    snap = graph.pin_snapshot(label=f"tracekb:{root.name}")
    return {
        "root": str(root), "snapshot_id": snap["snapshot_id"], "factsheet_count": len(fs_files),
        "trace_md_count": len(tr_files), "index_file_count": len(idx_files), **stats, "missing_files": missing_files, "errors": errors,
    }
