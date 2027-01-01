"""Fail-closed export adapters & idempotent lossless TraceKB importer for `rds.memory.ctx_graph`.

Every exporter returns `{"artifact": ..., "manifest": {"overall": ..., ...}}` with explicit
semantic-loss declarations (`EXACT | SIDECAR | PARTIAL | BLOCKED`) — never fabricating missing
proofs, causal DAG identification, or parametric likelihoods, and never silently dropping records.
"""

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
_CAUSAL_LINK_ROLES = frozenset({"intervention", "causal_parent", "identification"})
_CAUSAL_ROLES = _CAUSAL_LINK_ROLES | frozenset({"treatment", "outcome", "confounder", "instrument"})
_LEAN_OK_STATUSES = frozenset({"verified", "proved"})
_PROPOSITION_KINDS = frozenset({"proposition", "claim", "hypothesis", "assumption", "lemma", "dead_end", "heuristic"})
_LEAN_FORBIDDEN_RE = re.compile(r"\b(?:sorry|admit|axiom)\b")


def _all_nodes(graph: _cg.ContextGraph, snapshot: str | dict[str, Any] | None) -> list[_cg.Node]:
    return graph.list_nodes(limit=None, snapshot=snapshot)


def _all_edges(graph: _cg.ContextGraph, snapshot: str | dict[str, Any] | None) -> list[_cg.Edge]:
    return graph.find_edges(limit=None, snapshot=snapshot)


def _manifest(
    overall: str,
    *,
    source_snapshot: str,
    target_profile: str,
    entries: list[dict[str, Any]],
    preserved: list[str] | None = None,
    sidecar: list[str] | None = None,
    unresolved: list[str] | None = None,
    unsupported: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "overall": overall,
        "source_snapshot": source_snapshot,
        "source_schema_version": _cg.SCHEMA_VERSION,
        "adapter_version": ADAPTER_VERSION,
        "target_profile": target_profile,
        "exported_objects": len(entries),
        "preserved_semantics": list(preserved or []),
        "sidecar_only_semantics": list(sidecar or []),
        "unresolved_obligations": list(unresolved or []),
        "unsupported_features": list(unsupported or []),
        "entries": entries,
    }


def _snap_label(snapshot: str | dict[str, Any] | None) -> str:
    return snapshot["snapshot_id"] if isinstance(snapshot, dict) else str(snapshot or "head")


def _classify_prov_type(node: _cg.Node, out_kinds: set[str], assoc_targets: set[str]) -> str:
    p = node.payload if isinstance(node.payload, dict) else {}
    hint = str(p.get("prov_type") or node.attrs.get("prov_type") or "").lower()
    if hint in ("activity", "agent", "entity"):
        return hint
    if node.id in assoc_targets:
        return "agent"
    return "activity" if (out_kinds & {"used", "generated", "associated"}) else "entity"


def export_prov_json(graph: _cg.ContextGraph, snapshot: str | dict[str, Any] | None = None) -> dict[str, Any]:
    """Export pinned snapshot to W3C PROV-JSON (`entity`, `activity`, `agent`, `rds:attrs`, relations)."""
    nodes = _all_nodes(graph, snapshot)
    edges = _all_edges(graph, snapshot)
    node_ids = {n.id for n in nodes}
    out_kinds: dict[str, set[str]] = {}
    assoc_targets: set[str] = set()
    for e in edges:
        out_kinds.setdefault(e.src, set()).add(e.kind)
        if e.kind == "associated":
            assoc_targets.add(e.dst)

    prov: dict[str, dict[str, Any]] = {
        "entity": {}, "activity": {}, "agent": {},
        "used": {}, "wasGeneratedBy": {}, "wasAssociatedWith": {}, "wasDerivedFrom": {},
    }
    sidecar_keys: set[str] = set()
    has_dangling = False
    entries: list[dict[str, Any]] = []
    for n in nodes:
        ptype = _classify_prov_type(n, out_kinds.get(n.id, set()), assoc_targets)
        rec: dict[str, Any] = {
            "rds:logical_id": n.logical_id, "rds:media_type": n.media_type, "rds:recorded_at": n.recorded_at,
        }
        if n.valid_time:
            rec["rds:valid_time"] = n.valid_time
        if n.blob_ref:
            rec["rds:blob_ref"] = n.blob_ref
        if n.span is not None:
            rec["rds:span"] = list(n.span)
        if n.tags:
            rec["rds:tags"] = list(n.tags)
            sidecar_keys.add("rds:tags")
        node_sidecar = False
        if n.payload is not None:
            rec["rds:payload"] = n.payload
            sidecar_keys.add("rds:payload")
            node_sidecar = True
        if n.attrs:
            rec["rds:attrs"] = n.attrs
            sidecar_keys.add("rds:attrs")
            node_sidecar = True
        prov[ptype][n.id] = rec
        entries.append({"id": n.id, "prov_type": ptype, "status": "SIDECAR" if node_sidecar else "EXACT"})

    for e in edges:
        if e.src not in node_ids or e.dst not in node_ids:
            has_dangling = True
        attrs: dict[str, Any] = {"rds:recorded_at": e.recorded_at, "rds:revision": e.revision}
        if e.role:
            attrs["prov:role"] = e.role
            sidecar_keys.add("prov:role")
        if e.revision not in (None, 1):
            sidecar_keys.add("rds:revision")
        if e.scope:
            attrs["rds:scope"] = e.scope
            sidecar_keys.add("rds:scope")
        if e.qualifiers:
            attrs["rds:qualifiers"] = e.qualifiers
            sidecar_keys.add("rds:qualifiers")
        if e.kind == "used":
            prov["used"][e.id] = {"prov:activity": e.src, "prov:entity": e.dst, **attrs}
        elif e.kind == "generated":
            prov["wasGeneratedBy"][e.id] = {"prov:entity": e.dst, "prov:activity": e.src, **attrs}
        elif e.kind == "associated":
            prov["wasAssociatedWith"][e.id] = {"prov:activity": e.src, "prov:agent": e.dst, **attrs}
        elif e.kind == "derived_from":
            prov["wasDerivedFrom"][e.id] = {"prov:generatedEntity": e.src, "prov:usedEntity": e.dst, **attrs}

    overall = "PARTIAL" if has_dangling else ("SIDECAR" if sidecar_keys else "EXACT")
    return {
        "artifact": prov,
        "manifest": _manifest(
            overall, source_snapshot=_snap_label(snapshot), target_profile="PROV-JSON@1.0",
            entries=entries, preserved=["nodes", "used", "wasGeneratedBy", "wasAssociatedWith", "wasDerivedFrom"],
            sidecar=sorted(sidecar_keys), unsupported=["dangling_edge_endpoints"] if has_dangling else [],
        ),
    }


def export_ro_crate(graph: _cg.ContextGraph, snapshot: str | dict[str, Any] | None = None) -> dict[str, Any]:
    """Export pinned snapshot to RO-Crate 1.1 JSON-LD preserving `derived_from` and custom `attrs`."""
    nodes = _all_nodes(graph, snapshot)
    edges = _all_edges(graph, snapshot)
    out_kinds: dict[str, set[str]] = {}
    used_by: dict[str, list[str]] = {}
    gen_by: dict[str, list[str]] = {}
    assoc_by: dict[str, list[str]] = {}
    derived_by: dict[str, list[dict[str, Any]]] = {}
    assoc_targets: set[str] = set()
    edge_meta_by_src: dict[str, list[dict[str, Any]]] = {}
    sidecar_keys: set[str] = set()
    for e in edges:
        out_kinds.setdefault(e.src, set()).add(e.kind)
        if e.role or e.scope or e.qualifiers or e.revision != 1:
            sidecar_keys.add("rds:edge_metadata")
            edge_meta_by_src.setdefault(e.src, []).append({
                "id": e.id, "dst": f"#{e.dst}", "kind": e.kind, "role": e.role,
                "scope": e.scope, "revision": e.revision, "qualifiers": e.qualifiers,
            })
        if e.kind == "used":
            used_by.setdefault(e.src, []).append(f"#{e.dst}")
        elif e.kind == "generated":
            gen_by.setdefault(e.src, []).append(f"#{e.dst}")
        elif e.kind == "associated":
            assoc_by.setdefault(e.src, []).append(f"#{e.dst}")
            assoc_targets.add(e.dst)
        elif e.kind == "derived_from":
            derived_by.setdefault(e.src, []).append({"@id": f"#{e.dst}"})
            sidecar_keys.add("derived_from")

    has_parts = [{"@id": f"#{n.id}"} for n in nodes]
    graph_ld: list[dict[str, Any]] = [
        {"@id": "ro-crate-metadata.json", "@type": "CreativeWork", "conformsTo": {"@id": "https://w3id.org/ro/crate/1.1"}, "about": {"@id": "./"}},
        {"@id": "./", "@type": "Dataset", "name": f"RDS Context Graph ({_snap_label(snapshot)})", "hasPart": has_parts},
    ]
    entries: list[dict[str, Any]] = []
    for n in nodes:
        ptype = _classify_prov_type(n, out_kinds.get(n.id, set()), assoc_targets)
        if ptype == "activity":
            item: dict[str, Any] = {
                "@id": f"#{n.id}", "@type": "CreateAction", "name": n.logical_id or n.id[:12],
                "object": [{"@id": x} for x in used_by.get(n.id, ())],
                "result": [{"@id": x} for x in gen_by.get(n.id, ())],
                "agent": [{"@id": x} for x in assoc_by.get(n.id, ())],
            }
            if n.valid_time:
                item["startTime"] = n.valid_time
        elif ptype == "agent":
            item = {"@id": f"#{n.id}", "@type": "SoftwareApplication", "name": n.logical_id or n.id[:12]}
        else:
            item = {"@id": f"#{n.id}", "@type": "File" if n.blob_ref else "Dataset", "name": n.logical_id or n.id[:12], "encodingFormat": n.media_type}
            if n.blob_ref:
                item["sha256"] = n.blob_ref.split(":", 1)[-1]
        if n.recorded_at:
            item["dateCreated"] = n.recorded_at
            item["rds:recorded_at"] = n.recorded_at
            sidecar_keys.add("rds:recorded_at")
        if n.logical_id:
            item["rds:logical_id"] = n.logical_id
            sidecar_keys.add("rds:logical_id")
        if n.valid_time and ptype != "activity":
            item["rds:valid_time"] = n.valid_time
            sidecar_keys.add("rds:valid_time")
        if n.span is not None:
            item["rds:span"] = list(n.span)
            sidecar_keys.add("rds:span")
        if n.blob_ref and ptype != "entity":
            item["rds:blob_ref"] = n.blob_ref
            sidecar_keys.add("rds:blob_ref")
        if derived_by.get(n.id):
            item["isBasedOn"] = derived_by[n.id]
        if n.tags:
            item["rds:tags"] = list(n.tags)
            sidecar_keys.add("rds:tags")
        if edge_meta_by_src.get(n.id):
            item["rds:edge_metadata"] = edge_meta_by_src[n.id]
        if n.payload is not None and n.payload != {}:
            item["rds:payload"] = n.payload
            sidecar_keys.add("rds:payload")
        if n.attrs:
            item["rds:attrs"] = n.attrs
            sidecar_keys.add("rds:attrs")
        graph_ld.append(item)
        entries.append({"id": n.id, "ro_type": item["@type"]})

    return {
        "artifact": {"@context": "https://w3id.org/ro/crate/1.1/context", "@graph": graph_ld},
        "manifest": _manifest(
            "SIDECAR" if sidecar_keys else "EXACT",
            source_snapshot=_snap_label(snapshot), target_profile="RO-Crate@1.1",
            entries=entries, preserved=["Dataset", "File", "CreateAction", "sha256", "isBasedOn"],
            sidecar=sorted(sidecar_keys),
        ),
    }


def _valid_checker_receipt_obj(obj: Any, node: _cg.Node, formal: dict[str, Any], *, is_blob_receipt: bool) -> tuple[bool, str]:
    if not isinstance(obj, dict):
        return False, "receipt_not_dict"
    kind_ok = (str(obj.get("receipt_kind") or "").lower() == "lean4_checker_receipt") or (
        str(obj.get("checker") or "").lower() == "lean4"
    )
    if not kind_ok:
        return False, "missing_lean4_checker_receipt_kind"
    if str(obj.get("status") or "").lower() != "verified":
        return False, "receipt_status_not_verified"
    ec = obj.get("exit_code")
    if not (isinstance(ec, int) and not isinstance(ec, bool) and ec == 0):
        return False, "receipt_exit_code_nonzero_or_missing"
    sc = obj.get("sorry_count")
    if not (isinstance(sc, int) and not isinstance(sc, bool) and sc == 0):
        return False, "receipt_sorry_count_invalid"
    id_targets = {str(x) for x in (node.id, node.logical_id) if str(x or "").strip()}
    ob_thm = str(formal.get("theorem") or "").strip()
    matched = 0
    for key in ("obligation_id", "proposition_id"):
        val = str(obj.get(key) or "").strip()
        if val:
            if val not in id_targets:
                return False, f"receipt_{key}_conflict"
            matched += 1
    rcpt_thm = str(obj.get("theorem") or "").strip()
    if rcpt_thm:
        if not ob_thm or rcpt_thm != ob_thm:
            return False, "receipt_theorem_conflict"
        matched += 1
    if matched == 0:
        return False, "receipt_binding_mismatch"
    src_sha = str(obj.get("source_sha256") or "").strip().lower()
    if node.blob_ref and not is_blob_receipt:
        expected_hex = node.blob_ref.split(":", 1)[-1].lower()
        if not src_sha or src_sha.split(":", 1)[-1] != expected_hex:
            return False, "receipt_source_sha_mismatch"
    return True, "ok"


def _check_lean_receipt(graph: _cg.ContextGraph, node: _cg.Node, formal: dict[str, Any], snapshot: str | dict[str, Any] | None) -> tuple[bool, str]:
    raw_ref = str(formal.get("receipt_ref") or "").strip()
    if raw_ref:
        rcpt_nd = graph.get_node(raw_ref, snapshot=snapshot)
        if rcpt_nd is not None:
            cand = rcpt_nd.payload if isinstance(rcpt_nd.payload, dict) else None
            if cand is None and rcpt_nd.blob_ref:
                try:
                    cand = json.loads(graph.restore_blob(rcpt_nd.blob_ref).decode("utf-8"))
                except Exception:
                    return False, "invalid_receipt_node_blob"
            ok, why = _valid_checker_receipt_obj(cand, node, formal, is_blob_receipt=False)
            return (True, raw_ref) if ok else (False, why)
        if raw_ref.startswith("sha256:"):
            try:
                obj = json.loads(graph.restore_blob(raw_ref).decode("utf-8"))
            except Exception:
                return False, "invalid_receipt_blob"
            ok, why = _valid_checker_receipt_obj(obj, node, formal, is_blob_receipt=False)
            return (True, raw_ref) if ok else (False, why)
        return False, "unresolvable_receipt_ref"
    if node.blob_ref:
        try:
            stripped = graph.restore_blob(node.blob_ref).decode("utf-8", errors="strict").strip()
        except Exception:
            return False, "unreadable_blob"
        if stripped.startswith("{"):
            try:
                obj = json.loads(stripped)
            except ValueError:
                return False, "invalid_json_receipt"
            ok, why = _valid_checker_receipt_obj(obj, node, formal, is_blob_receipt=True)
            return (True, node.blob_ref) if ok else (False, why)
        return False, "raw_lean_source_unverified"
    return False, "missing_receipt"


def export_lean_obligations(graph: _cg.ContextGraph, snapshot: str | dict[str, Any] | None = None) -> dict[str, Any]:
    """Separate strictly verified Lean 4 receipts from open obligations (never fabricates proofs)."""
    nodes = _all_nodes(graph, snapshot)
    edges = _all_edges(graph, snapshot)
    node_map = {n.id: n for n in nodes}
    used_by_src: dict[str, list[_cg.Edge]] = {}
    targets_to_assess: dict[str, list[str]] = {}
    for e in edges:
        if e.kind == "used":
            used_by_src.setdefault(e.src, []).append(e)
            if e.role == "target":
                targets_to_assess.setdefault(e.dst, []).append(e.src)

    def _has_unverified_assumption(nid: str) -> str:
        check_srcs = [nid] + targets_to_assess.get(nid, [])
        for sid in check_srcs:
            for e in used_by_src.get(sid, ()):
                if e.role == "assumption":
                    and_nd = node_map.get(e.dst)
                    ap = and_nd.payload if (and_nd and isinstance(and_nd.payload, dict)) else {}
                    ast_s = str(ap.get("status") or (and_nd.attrs.get("status") if and_nd else "") or "").lower()
                    if ast_s not in ("verified", "verified_in_scope", "proved"):
                        return e.dst
        return ""

    verified, open_obligations, entries = [], [], []
    for n in nodes:
        p = n.payload if isinstance(n.payload, dict) else {}
        kind = str(p.get("kind") or n.attrs.get("kind") or "").lower()
        formal = p.get("formal") if isinstance(p.get("formal"), dict) else None
        if kind not in _PROPOSITION_KINDS and formal is None:
            continue
        text = str(p.get("text") or p.get("statement") or p.get("claim") or n.logical_id or n.id[:12]).strip()
        if not formal or str(formal.get("language") or "").lower() != "lean4":
            open_obligations.append({"id": n.id, "logical_id": n.logical_id, "text": text, "expression": "", "reason": "no_formal_lean4_expression"})
            entries.append({"id": n.id, "status": "OPEN_OBLIGATION"})
            continue
        st = str(formal.get("status") or "").lower()
        raw_sc = formal.get("sorry_count")
        sorry_ok = isinstance(raw_sc, int) and not isinstance(raw_sc, bool) and raw_sc == 0
        expr = str(formal.get("expression") or "").strip()
        expr_clean = bool(expr) and not _LEAN_FORBIDDEN_RE.search(expr)
        rcpt_ok, rcpt_val = _check_lean_receipt(graph, n, formal, snapshot)
        bad_asm = _has_unverified_assumption(n.id)
        if st in _LEAN_OK_STATUSES and sorry_ok and expr_clean and rcpt_ok and not bad_asm:
            verified.append({"id": n.id, "logical_id": n.logical_id, "expression": expr, "receipt": rcpt_val})
            entries.append({"id": n.id, "status": "VERIFIED"})
        else:
            why = f"status={st or 'open'} sorry_ok={sorry_ok} expr_ok={expr_clean} receipt={rcpt_val} unverified_asm={bad_asm or 'none'}"
            open_obligations.append({"id": n.id, "logical_id": n.logical_id, "text": text, "expression": expr, "reason": why})
            entries.append({"id": n.id, "status": "OPEN_OBLIGATION"})

    if not verified:
        overall = "BLOCKED"
        unsupported = ["no_verified_lean4_expressions" if open_obligations else "no_proposition_nodes"]
    elif open_obligations:
        overall, unsupported = "PARTIAL", []
    else:
        overall, unsupported = "EXACT", []
    return {
        "artifact": {"verified_receipts": verified, "open_obligations": open_obligations, "note": "Open obligations carry no fabricated proofs."},
        "manifest": _manifest(
            overall, source_snapshot=_snap_label(snapshot), target_profile="Lean4-Obligations@1.0",
            entries=entries, preserved=["verified_lean4_receipts"] if verified else [],
            unresolved=[o["id"] for o in open_obligations], unsupported=unsupported,
        ),
    }


def export_causal_stub(graph: _cg.ContextGraph, snapshot: str | dict[str, Any] | None = None) -> dict[str, Any]:
    """Fail-closed causal export requiring explicit causal edges + identification (never empty DAG)."""
    nodes = _all_nodes(graph, snapshot)
    edges = _all_edges(graph, snapshot)
    causal_edges = [e for e in edges if e.role in _CAUSAL_ROLES]
    dag_entries = [
        n.payload["causal_dag"] for n in nodes
        if isinstance(n.payload, dict) and isinstance(n.payload.get("causal_dag"), dict) and n.payload["causal_dag"].get("edges")
    ]
    identified = any(isinstance(n.payload, dict) and str(n.payload.get("causal_status") or "").upper() == "IDENTIFIED" for n in nodes)
    has_link = bool(causal_edges or dag_entries)
    if not has_link or not identified:
        reasons = []
        if not has_link:
            reasons.append("missing_explicit_causal_edges_or_dag")
        if not identified:
            reasons.append("missing_identification_assumptions")
        return {
            "artifact": None,
            "manifest": _manifest(
                "BLOCKED", source_snapshot=_snap_label(snapshot), target_profile="DoWhy-CausalDAG@1.0",
                entries=[], unsupported=reasons, unresolved=["provenance_graph_is_not_a_causal_dag"],
            ),
        }
    entries = [{"id": e.id, "src": e.src, "dst": e.dst, "role": e.role} for e in causal_edges]
    stub = {
        "executable": False, "causal_roles": entries, "dag_declarations": dag_entries,
        "unresolved": ["likelihood_family", "priors", "parametric_estimand"],
    }
    return {
        "artifact": stub,
        "manifest": _manifest(
            "PARTIAL", source_snapshot=_snap_label(snapshot), target_profile="DoWhy-CausalDAG@1.0",
            entries=entries, preserved=["declared_causal_roles", "identification_record"],
            unresolved=["likelihood_family", "priors"],
        ),
    }


def _fp(logical_id: str, media_type: str, payload: Any, blob_ref: str, tags: tuple[str, ...], attrs: dict[str, Any]) -> str:
    raw = json.dumps({"l": logical_id, "m": media_type, "p": payload, "b": blob_ref, "t": list(tags), "a": attrs}, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def import_tracekb_dir(graph: _cg.ContextGraph, tracekb_root: Path | str) -> dict[str, Any]:
    """Idempotent lossless import of any TraceKB directory (survives malformed factsheets per-file)."""
    root = Path(tracekb_root).expanduser().resolve()
    fs_dir, tr_dir, idx_dir = root / "factsheets", root / "traces", root / "index"
    fs_files = sorted(fs_dir.glob("*.json")) if fs_dir.is_dir() else []
    tr_files = sorted(tr_dir.glob("*.md")) if tr_dir.is_dir() else []
    idx_files = sorted(idx_dir.glob("*.jsonl")) if idx_dir.is_dir() else []

    node_idx: dict[str, str] = {}
    for n in _all_nodes(graph, None):
        node_idx[_fp(n.logical_id, n.media_type, n.payload, n.blob_ref, n.tags, n.attrs)] = n.id
    edge_idx: set[tuple[str, str, str, str, str]] = {
        (e.src, e.dst, e.kind, e.role, json.dumps(e.scope, ensure_ascii=False, sort_keys=True, default=str))
        for e in _all_edges(graph, None)
    }
    stats = {"verified_byte_hashes": 0, "nodes_created": 0, "edges_created": 0, "reused_nodes": 0, "reused_edges": 0}
    missing_files: list[str] = []
    errors: list[dict[str, str]] = []

    def _put_node(
        *, logical_id: str, payload: Any, valid_time: str = "", media_type: str = "application/json",
        blob_ref: str = "", tags: tuple[str, ...] = (), attrs: dict[str, Any] | None = None,
    ) -> _cg.Node | str:
        eff_attrs = dict(attrs or {})
        key = _fp(logical_id, media_type, payload, blob_ref, tags, eff_attrs)
        if existing := node_idx.get(key):
            stats["reused_nodes"] += 1
            return existing
        nd = graph.add_node(
            payload=payload, logical_id=logical_id, valid_time=valid_time,
            media_type=media_type, blob_ref=blob_ref, tags=tags, attrs=eff_attrs,
        )
        node_idx[key] = nd.id
        stats["nodes_created"] += 1
        return nd.id

    def _put_edge(src: str, dst: str, kind: str, *, role: str = "", scope: dict[str, Any] | str | None = None) -> None:
        eff_scope = scope or {}
        ekey = (src, dst, kind, role, json.dumps(eff_scope, ensure_ascii=False, sort_keys=True, default=str))
        if ekey in edge_idx:
            stats["reused_edges"] += 1
            return
        graph.add_edge(src, dst, kind, role=role, scope=eff_scope)
        edge_idx.add(ekey)
        stats["edges_created"] += 1

    def _put_raw(path: Path, logical_id: str, media_type: str, tags: tuple[str, ...]) -> tuple[str, bytes]:
        raw = path.read_bytes()
        bref = graph.store_blob(raw)
        if graph.restore_blob(bref) != raw:
            raise ValueError(f"BLOB_ROUNDTRIP_MISMATCH:{path.name}:{bref}")
        stats["verified_byte_hashes"] += 1
        nid = _put_node(
            logical_id=logical_id, payload={"source_file": path.name, "byte_length": len(raw)},
            media_type=media_type, blob_ref=bref, tags=tags, attrs={"kind": "raw", "byte_length": len(raw)},
        )
        return str(nid), raw

    ctx_mgr = graph.batch() if hasattr(graph, "batch") else contextlib.nullcontext()
    with ctx_mgr:
        raw_md: dict[str, str] = {}
        for md_p in tr_files:
            raw_md[md_p.stem], _ = _put_raw(md_p, f"trace_md:{md_p.stem}", "text/markdown", ("tracekb", "raw", "markdown"))
        for idx_p in idx_files:
            _put_raw(idx_p, f"tracekb_index:{idx_p.name}", "application/x-ndjson", ("tracekb", "raw", "index"))
        for fs_p in fs_files:
            raw_nid, raw_bytes = _put_raw(fs_p, f"factsheet_raw:{fs_p.stem}", "application/json", ("tracekb", "raw", "factsheet"))
            try:
                obj = json.loads(raw_bytes.decode("utf-8"))
                if not isinstance(obj, dict):
                    raise ValueError(f"expected JSON object, got {type(obj).__name__}")
                for lk in ("tags", "dead_ends", "evidence_ledger", "heuristics", "self_audits"):
                    if lk in obj and obj[lk] is not None and not isinstance(obj[lk], list):
                        raise ValueError(f"field {lk!r} must be a list, got {type(obj[lk]).__name__}")
                for dk in ("problem", "provenance", "pivot"):
                    if dk in obj and obj[dk] is not None and not isinstance(obj[dk], dict):
                        raise ValueError(f"field {dk!r} must be an object, got {type(obj[dk]).__name__}")
                tid, date_s = str(obj.get("trace_id") or fs_p.stem), str(obj.get("date") or "")
                legacy_tags = ["PartialScope", "PointEstimateNoCI"] if not obj.get("scope") else []
                tr_id = str(_put_node(
                    logical_id=f"trace:{tid}", valid_time=date_s,
                    payload={
                        "kind": "trace", "prov_type": "activity", "trace_id": tid,
                        "slug": obj.get("slug", fs_p.stem), "title": obj.get("title", ""),
                        "outcome": obj.get("outcome", ""), "project": obj.get("project", ""),
                        "problem": obj.get("problem") or {}, "provenance": obj.get("provenance") or {},
                    },
                    tags=tuple(["tracekb", "trace"] + [str(t) for t in (obj.get("tags") or ())]),
                    attrs={"legacy_tags": legacy_tags, "assumptions_reviewed": False},
                ))
            except Exception as exc:
                errors.append({"file": fs_p.name, "error": str(exc)})
                q_nid = _put_node(
                    logical_id=f"quarantine:{fs_p.stem}", payload={"kind": "quarantine", "error": str(exc), "file": fs_p.name},
                    tags=("tracekb", "quarantine"), attrs={"legacy_tags": ["MalformedFactsheet"]},
                )
                _put_edge(str(q_nid), raw_nid, "derived_from", role="source")
                continue
            _put_edge(tr_id, raw_nid, "used", role="evidence")
            if md_nid := raw_md.get(fs_p.stem):
                _put_edge(tr_id, md_nid, "used", role="evidence")
            else:
                missing_files.append(f"traces/{fs_p.stem}.md")

            has_witness = bool((obj.get("provenance") or {}).get("primary_truth_refs")) if isinstance(obj.get("provenance"), dict) else False
            for idx, de in enumerate(obj.get("dead_ends") or (), 1):
                if not isinstance(de, dict):
                    continue
                de_id = str(_put_node(
                    logical_id=f"dead_end:{tid}:{idx}", valid_time=date_s,
                    payload={
                        "kind": "dead_end", "statement": de.get("attempt") or de.get("name") or "",
                        "name": de.get("name", ""), "exact_cause": de.get("exact_cause", ""),
                        "reentry_boundary": de.get("reentry_boundary", ""),
                        "is_local_patch": de.get("is_local_patch"),
                        "status": "unresolved" if not has_witness else "refuted",
                    },
                    tags=("tracekb", "dead_end"), attrs={"legacy_tags": legacy_tags or ["LegacyUnwitnessed"]},
                ))
                a_id = str(_put_node(
                    logical_id=f"assess_dead_end:{tid}:{idx}", valid_time=date_s,
                    payload={
                        "kind": "assessment", "prov_type": "activity", "outcome": "REJECT",
                        "basis": "DETERMINISTIC" if has_witness else "LEGACY_UNWITNESSED",
                        "assumptions_reviewed": False,
                        "scope": {"reentry_boundary": de.get("reentry_boundary", "")} if de.get("reentry_boundary") else {},
                    },
                    tags=("tracekb", "assessment"),
                ))
                _put_edge(tr_id, de_id, "generated", role="dead_end")
                _put_edge(de_id, raw_nid, "derived_from", role="source")
                _put_edge(a_id, de_id, "used", role="target")
                _put_edge(a_id, raw_nid, "used", role="evidence")

            for idx, ev in enumerate(obj.get("evidence_ledger") or (), 1):
                if not isinstance(ev, dict):
                    continue
                cl_id = str(_put_node(
                    logical_id=f"claim:{tid}:{idx}", valid_time=date_s,
                    payload={"kind": "claim", "text": ev.get("claim", ""), "min_evidence": ev.get("min_evidence", ""), "status": str(ev.get("status") or "unresolved").lower()},
                    tags=("tracekb", "claim"), attrs={"legacy_tags": legacy_tags},
                ))
                _put_edge(tr_id, cl_id, "generated", role="claim")
                _put_edge(cl_id, raw_nid, "derived_from", role="source")
                dep = str(ev.get("remaining_dependency") or "").strip()
                if dep and dep.lower() not in ("none", "n/a", "-"):
                    dep_id = str(_put_node(
                        logical_id=f"assumption:{tid}:{idx}", valid_time=date_s,
                        payload={"kind": "assumption", "text": dep, "status": "unresolved"},
                        tags=("tracekb", "assumption"),
                    ))
                    a_id = str(_put_node(
                        logical_id=f"assess_claim:{tid}:{idx}", valid_time=date_s,
                        payload={
                            "kind": "assessment", "prov_type": "activity",
                            "outcome": "UNKNOWN", "basis": "UNKNOWN", "assumptions_reviewed": False,
                        },
                        tags=("tracekb", "assessment"),
                    ))
                    _put_edge(a_id, cl_id, "used", role="target")
                    _put_edge(a_id, dep_id, "used", role="assumption")
                    _put_edge(a_id, raw_nid, "used", role="evidence")

            pivot = obj.get("pivot") if isinstance(obj.get("pivot"), dict) else {}
            if pivot.get("new_object_definition"):
                pv_id = str(_put_node(
                    logical_id=f"pivot:{tid}", valid_time=date_s,
                    payload={
                        "kind": "proposition", "text": pivot["new_object_definition"],
                        "pivot_type": pivot.get("pivot_type", ""),
                        "why_stop_patching": pivot.get("why_stop_patching", ""),
                        "status": "supported_in_scope" if pivot.get("anchors") else "unresolved",
                    },
                    tags=("tracekb", "pivot"),
                ))
                _put_edge(tr_id, pv_id, "generated", role="pivot")
                _put_edge(pv_id, raw_nid, "derived_from", role="source")
            for idx, h in enumerate(obj.get("heuristics") or (), 1):
                if isinstance(h, dict):
                    hid = str(_put_node(
                        logical_id=f"heuristic:{tid}:{idx}", valid_time=date_s,
                        payload={
                            "kind": "heuristic", "category": h.get("category", ""),
                            "condition_if": h.get("condition_if", ""), "action_do": h.get("action_do", ""),
                        },
                        tags=("tracekb", "heuristic"),
                    ))
                    _put_edge(tr_id, hid, "generated", role="heuristic")
            for idx, sa in enumerate(obj.get("self_audits") or (), 1):
                if isinstance(sa, dict):
                    sid = str(_put_node(logical_id=f"self_audit:{tid}:{idx}", valid_time=date_s, payload={"kind": "self_audit", **sa}, tags=("tracekb", "self_audit")))
                    _put_edge(tr_id, sid, "generated", role="audit")

    snap = graph.pin_snapshot(label=f"tracekb:{root.name}")
    return {
        "root": str(root), "snapshot_id": snap["snapshot_id"],
        "factsheet_count": len(fs_files), "trace_md_count": len(tr_files),
        "index_file_count": len(idx_files), **stats,
        "missing_files": missing_files, "errors": errors,
    }
