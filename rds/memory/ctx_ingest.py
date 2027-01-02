"""Deterministic 0-LLM ingestion + zero-trust external hyperlink capture for `ContextGraph`."""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import math
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Iterable, Sequence

sys.dont_write_bytecode = True

from rds.memory import ctx_graph as _cg  # noqa: E402

_DET_TIME = "1970-01-01T00:00:00.000Z"
_MAX_SCAN_BYTES = 2 * 1024 * 1024
_MAX_JSON_DEPTH = 128
_IGNORED_DIRS = frozenset({
    ".git", "__pycache__", ".pytest_cache", ".venv", "venv", "node_modules",
    ".mypy_cache", ".ruff_cache", "dist", "build", "graph", "checkpoints", "weights", "blobs", "wandb", "runs_cache",
})
_DOC_FILES = ("NOTEBOOK.md", "DECISIONS.md", "GOAL.md", ".rds/state.json")
_LEAN_DECL_RE = re.compile(r"^\s*(?:theorem|lemma)\s+([A-Za-z0-9_'.]+)", re.MULTILINE)
_SLUG_RE = re.compile(r"[^a-z0-9_.-]+")
_NEG_PREFIX_RE = re.compile(
    r"(?:(?<![a-z0-9])(?:not|non|no|never|without|violates?|invalidates?|broken)"
    r"(?:[-\s_]+|[^\w,;.\n]+(?:\w+[^\w,;.\n]+){0,3})|(?:非|不|并非|不是|没有)[^，。；;\n]{0,2})$",
    re.IGNORECASE,
)
_CANONICAL_ASSUMPTIONS: dict[str, tuple[str, tuple[str, ...]]] = {
    "no_data_leakage": (
        "No train/eval data leakage or split overlap.",
        ("no_data_leakage", "no_leakage", "no leakage", "no data leakage", "no train/test overlap", "zero overlap", "无泄漏", "零重叠"),
    ),
    "iid_repeats": (
        "Repeated measurements are conditionally independent and identically distributed.",
        ("iid_repeats", "iid", "i.i.d.", "independent samples", "independent repeats", "独立同分布"),
    ),
    "calibration_linear": (
        "Measurement instrument calibration response is linear in the operating regime.",
        ("calibration_linear", "linear calibration", "sensor linear", "linear response", "线性校准", "线性响应"),
    ),
    "small_scale_extrapolates": (
        "Small-scale or proxy benchmark behavior extrapolates to the target regime.",
        ("small_scale_extrapolates", "small scale extrapolates", "proxy extrapolates", "toy extrapolates", "scales cleanly", "小规模外推", "玩具题外推"),
    ),
    "zero_residual_fixed_point": (
        "Recurrent update preserves the zero-residual fixed point.",
        ("zero_residual_fixed_point", "zero residual", "fixed point", "fixed-point", "零残差", "不动点"),
    ),
    "causal_mask_blindness": (
        "Autoregressive rollout satisfies causal future-action blindness.",
        ("causal_mask_blindness", "causal mask", "future action blind", "no future leak", "因果盲视", "未来动作盲视"),
    ),
}


def _utc_now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _sha16(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _slug(text: str) -> str:
    return _SLUG_RE.sub("_", str(text or "").strip().lower()).strip("_") or "item"


def _counts(graph: _cg.ContextGraph) -> tuple[int, int]:
    with graph._conn_ctx() as conn:  # noqa: SLF001
        return int(conn.execute("SELECT COUNT(*) FROM nodes").fetchone()[0]), int(conn.execute("SELECT COUNT(*) FROM edges").fetchone()[0])


def _matches_positive_pattern(text: str, pat: str) -> bool:
    rx = re.compile(rf"(?<![a-z0-9]){re.escape(pat)}(?![a-z0-9])", re.IGNORECASE) if pat.isascii() else re.compile(re.escape(pat))
    return any(not _NEG_PREFIX_RE.search(text[max(0, m.start() - 48) : m.start()]) for m in rx.finditer(text))


def _norm_assumption_key(raw: Any) -> tuple[str | None, str]:
    canon = str(raw.get("canonical_key") or "").strip().lower() if isinstance(raw, dict) else ""
    stmt = str(raw.get("statement") or raw.get("summary") or raw.get("text") or raw.get("id") or "").strip() if isinstance(raw, dict) else str(raw or "").strip()
    if canon in _CANONICAL_ASSUMPTIONS:
        return canon, stmt or _CANONICAL_ASSUMPTIONS[canon][0]
    folded = f"{canon} {stmt}".casefold()
    for key, (default_stmt, patterns) in _CANONICAL_ASSUMPTIONS.items():
        if any(_matches_positive_pattern(folded, pat) for pat in patterns):
            return key, stmt or default_stmt
    return None, stmt


def _ensure_shared_assumption(graph: _cg.ContextGraph, canon_key: str) -> _cg.Node:
    pay = {"kind": "assumption", "canonical_key": canon_key, "statement": _CANONICAL_ASSUMPTIONS[canon_key][0], "status": "unverified", "shared": True}
    return graph.add_node(
        logical_id=f"asm_shared:{canon_key}", valid_time="", recorded_at=_DET_TIME,
        media_type="application/json", payload=pay, tags=("assumption", "shared_assumption"),
    )


def _quarantine(graph: _cg.ContextGraph, lid: str, path: Path, bref: str, mt: str, err: str, label: str, errors: list[dict[str, str]]) -> tuple[None, str, str]:
    q = graph.add_node(
        logical_id=f"{lid}:quarantine", recorded_at=_DET_TIME, media_type=mt, blob_ref=bref,
        payload={"kind": "quarantine", "source_file": path.name, "error": err}, tags=("quarantine", label),
    )
    errors.append({"file": str(path), "kind": label, "error": err, "quarantine_id": q.id})
    return None, bref, q.id


def _check_json_depth(obj: Any, max_depth: int = _MAX_JSON_DEPTH) -> None:
    stack: list[tuple[Any, int]] = [(obj, 0)]
    while stack:
        cur, depth = stack.pop()
        if depth > max_depth:
            raise ValueError(f"JSON_DEPTH_EXCEEDED:{depth}>{max_depth}")
        vals = cur.values() if isinstance(cur, dict) else (cur if isinstance(cur, list) else ())
        stack.extend((v, depth + 1) for v in vals if isinstance(v, (dict, list)))


def _read_json_blob(graph: _cg.ContextGraph, path: Path, *, lid: str, label: str, errors: list[dict[str, str]]) -> tuple[dict[str, Any] | None, str, str]:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        errors.append({"file": str(path), "kind": label, "error": f"READ_ERROR:{exc}"})
        return None, "", ""
    bref = graph.store_blob(raw)

    def _no_nan(tok: str) -> Any:
        raise ValueError(f"NON_FINITE_JSON:{tok}")

    def _fin_f(tok: str) -> float:
        if not math.isfinite(val := float(tok)):
            raise ValueError(f"NON_FINITE_JSON:{tok}")
        return val

    try:
        parsed = json.loads(raw.decode("utf-8-sig"), parse_constant=_no_nan, parse_float=_fin_f)
        _check_json_depth(parsed)
        json.dumps(parsed, ensure_ascii=False, allow_nan=False)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError, TypeError) as exc:
        return _quarantine(graph, lid, path, bref, "application/octet-stream", f"MALFORMED_JSON:{type(exc).__name__}:{exc}", label, errors)
    if not isinstance(parsed, dict):
        return _quarantine(graph, lid, path, bref, "application/json", f"EXPECTED_JSON_OBJECT:{type(parsed).__name__}", label, errors)
    return parsed, bref, ""


def capture_external_link(
    graph: _cg.ContextGraph, uri: str, raw_bytes: bytes | bytearray | memoryview, *, retrieved_at: str | None = None,
    link_kind: str = "external_web", etag: str = "", commit_sha: str = "", version: str = "",
    span: Sequence[int] | None = None, derived_from_ids: Sequence[str] = (), title: str = "", tags: Sequence[str] = (),
) -> dict[str, Any]:
    """Capture an external resource losslessly under zero-trust `EXTERNAL_CLAIM` semantics."""
    if not (uri_norm := str(uri or "").strip()):
        raise ValueError("EMPTY_URI")
    if not isinstance(raw_bytes, (bytes, bytearray, memoryview)):
        raise TypeError(f"Expected bytes-like object, got {type(raw_bytes).__name__}")
    raw, norm_sp = bytes(raw_bytes), None
    if span is not None:
        if not (isinstance(span, (list, tuple)) and len(span) == 2 and type(span[0]) is int and type(span[1]) is int and 0 <= span[0] <= span[1] <= len(raw)):
            raise ValueError(f"INVALID_SPAN:{span!r}:len={len(raw)}")
        norm_sp = (span[0], span[1])
    bref, lid = graph.store_blob(raw), f"ext:{_sha16(uri_norm)}"
    eff_t = str(retrieved_at) if retrieved_at is not None else _utc_now()
    pids = list(dict.fromkeys(p for x in derived_from_ids if (p := str(x or "").strip())))
    with graph.batch():
        existing = graph.get_nodes_by_logical_id(lid)
        latest = existing[-1] if existing else None
        if latest is not None and latest.blob_ref == bref and latest.span == norm_sp:
            e0 = _counts(graph)[1]
            for pid in pids:
                graph.add_edge(latest.id, pid, "derived_from", role="external_source", recorded_at=latest.recorded_at)
            return {
                "node": latest, "node_id": latest.id, "logical_id": lid, "blob_ref": bref,
                "reused": True, "drift_detected": False, "previous_node_id": "", "edges_created": _counts(graph)[1] - e0,
            }
        drift = latest is not None
        ntags = list(dict.fromkeys([*tags, "external_link", *(["external_drift"] if drift else [])]))
        pay: dict[str, Any] = {
            "kind": "external_link", "link_kind": str(link_kind or "external_web"), "uri": uri_norm, "title": str(title or ""),
            "retrieved_at": eff_t, "etag": str(etag or ""), "commit_sha": str(commit_sha or ""), "version": str(version or ""),
            "untrusted_data": True, "external_status": "EXTERNAL_CLAIM", "drift_detected": drift,
            **({"previous_node_id": latest.id, "previous_blob_ref": latest.blob_ref} if latest is not None else {}),
        }
        e0 = _counts(graph)[1]
        node = graph.add_node(
            logical_id=lid, valid_time=eff_t, recorded_at=eff_t, media_type="application/octet-stream",
            payload=pay, blob_ref=bref, tags=ntags, span=norm_sp,
        )
        if latest is not None:
            graph.add_edge(node.id, latest.id, "derived_from", role="external_drift", recorded_at=eff_t)
        for pid in pids:
            graph.add_edge(node.id, pid, "derived_from", role="external_source", recorded_at=eff_t)
        e1 = _counts(graph)[1]
    return {
        "node": node, "node_id": node.id, "logical_id": lid, "blob_ref": bref, "reused": False,
        "drift_detected": drift, "previous_node_id": latest.id if latest else "", "edges_created": e1 - e0,
    }


def ingest_run_artifact(
    graph: _cg.ContextGraph, *, repo_root: Path | str, run_meta_path: Path | str | None = None,
    results_path: Path | str | None = None, mode: str = "exploratory", data_refs: Sequence[str] = (),
    commit_sha: str = "", lean_receipt: dict[str, Any] | Path | str | None = None, logical_prefix: str = "",
) -> dict[str, Any]:
    """Ingest `run_meta.json`, `RESULTS.json`, and optional structured Lean receipt deterministically."""
    eff_mode = "confirmatory" if str(mode or "").strip().lower() == "confirmatory" else "exploratory"
    role, repo_p = ("confirmation" if eff_mode == "confirmatory" else "selection"), Path(repo_root)
    prefix = str(logical_prefix or "").strip() or f"run:{_slug(repo_p.name)}"
    errors, obs_ids, lean_id = [], [], ""
    n0, e0 = _counts(graph)
    with graph.batch():
        m_obj, m_blob, m_q = (
            _read_json_blob(graph, Path(run_meta_path), lid=f"{prefix}:run_meta", label="run_meta", errors=errors)
            if run_meta_path else (None, "", "")
        )
        r_obj, r_blob, r_q = (
            _read_json_blob(graph, Path(results_path), lid=f"{prefix}:results", label="results", errors=errors)
            if results_path else (None, "", "")
        )
        em = m_obj or {}
        eff_c = str(commit_sha or em.get("commit_sha") or em.get("git_sha") or "").strip()
        rec_t = str(em.get("finished_at") or em.get("started_at") or em.get("recorded_at") or em.get("timestamp") or _DET_TIME)
        rid = str(em.get("run_id") or em.get("job_id") or _sha16(f"{m_blob}|{r_blob}|{eff_c}|{eff_mode}"))
        r_pay = {
            "kind": "run_artifact", "run_id": rid, "mode": eff_mode, "repo": repo_p.name,
            "commit_sha": eff_c, "status": str(em.get("status") or ""), "meta": em if m_obj is not None else {},
        }
        rnode = graph.add_node(
            logical_id=f"{prefix}:{rid}", valid_time=rec_t, recorded_at=rec_t,
            media_type="application/json", blob_ref=m_blob, payload=r_pay, tags=("run_artifact", eff_mode),
        )
        for qid in (m_q, r_q):
            if qid:
                graph.add_edge(rnode.id, qid, "used", role=role, recorded_at=rec_t)
        if r_blob and r_obj is not None:
            o_pay = {"kind": "observation", "run_id": rid, "mode": eff_mode, "results": r_obj}
            onode = graph.add_node(
                logical_id=f"{prefix}:{rid}:results", valid_time=rec_t, recorded_at=rec_t,
                media_type="application/json", blob_ref=r_blob, payload=o_pay, tags=("observation", "run_results"),
            )
            graph.add_edge(rnode.id, onode.id, "used", role=role, recorded_at=rec_t)
            obs_ids.append(onode.id)
        for dref in dict.fromkeys(r for x in data_refs if (r := str(x or "").strip())):
            graph.add_edge(rnode.id, dref, "used", role=role, recorded_at=rec_t)
        if lean_receipt is not None:
            if isinstance(lean_receipt, dict):
                rcpt_o, rcpt_b = lean_receipt, graph.store_blob(_cg._dump(lean_receipt).encode("utf-8"))  # noqa: SLF001
            else:
                rcpt_o, rcpt_b, _ = _read_json_blob(graph, Path(lean_receipt), lid=f"{prefix}:{rid}:lean_receipt", label="lean_receipt", errors=errors)
            if rcpt_o is not None:
                lnode = graph.add_node(
                    logical_id=f"{prefix}:{rid}:lean_receipt", valid_time=rec_t, recorded_at=rec_t,
                    media_type="application/json", blob_ref=rcpt_b, payload=dict(rcpt_o), tags=("lean_receipt",),
                )
                graph.add_edge(rnode.id, lnode.id, "generated", role="lean_receipt", recorded_at=rec_t)
                lean_id = lnode.id
    n1, e1 = _counts(graph)
    return {
        "run_node_id": rnode.id, "obs_node_ids": obs_ids, "lean_receipt_node_id": lean_id,
        "mode": eff_mode, "edge_role": role, "nodes_created": n1 - n0, "edges_created": e1 - e0, "errors": errors,
    }


def _scan_git_commits(graph: _cg.ContextGraph, root: Path, proj_slug: str, max_commits: int) -> int:
    if max_commits <= 0 or not (root / ".git").exists():
        return 0
    try:
        cmd = ["git", "-C", str(root), "log", f"-n{int(max_commits)}", "--format=%H%x1f%aI%x1f%s"]
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return 0
    if proc.returncode != 0:
        return 0
    count = 0
    for line in proc.stdout.splitlines():
        if len(parts := line.split("\x1f", 2)) == 3 and parts[0].strip():
            sha, iso, subj = parts[0].strip(), parts[1].strip() or _DET_TIME, parts[2].strip()
            pay = {"kind": "git_commit", "project": proj_slug, "sha": sha, "subject": subj}
            graph.add_node(logical_id=f"proj:{proj_slug}:commit:{sha[:12]}", valid_time=iso, recorded_at=iso, media_type="application/json", payload=pay, tags=("git_commit",))
            count += 1
    return count


def scan_project_artifacts(graph: _cg.ContextGraph, project_root: Path | str, *, max_commits: int = 25, include_fingerprints: bool = False) -> dict[str, Any]:
    root = Path(project_root).expanduser().resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"PROJECT_ROOT_NOT_FOUND:{root}")
    pslug, (n0, e0) = _slug(root.name), _counts(graph)
    docs = runs = lean_files = lean_obs = commits = skipped_large = 0
    errors, run_dirs, lean_paths = [], {}, []

    def _safe_read(fp: Path, kind: str) -> bytes | None:
        nonlocal skipped_large
        try:
            if not fp.is_file():
                return None
            if fp.stat().st_size > _MAX_SCAN_BYTES:
                skipped_large += 1
                return None
            return fp.read_bytes()
        except OSError as exc:
            errors.append({"file": str(fp), "kind": kind, "error": f"READ_ERROR:{exc}"})
            return None

    if include_fingerprints:
        on_err = lambda exc: errors.append({"file": str(getattr(exc, "filename", "")), "kind": "walk", "error": f"READ_ERROR:{exc}"})
        for cur_dir, dirnames, filenames in os.walk(root, onerror=on_err):
            dirnames[:] = sorted(d for d in dirnames if d not in _IGNORED_DIRS)
            dp = Path(cur_dir)
            for fn in sorted(filenames):
                if fn in ("run_meta.json", "RESULTS.json"):
                    run_dirs.setdefault(dp, {})[fn] = dp / fn
                elif fn.endswith(".lean"):
                    lean_paths.append(dp / fn)
    with graph.batch():
        for rel in _DOC_FILES:
            if (raw := _safe_read(root / rel, "project_doc")) is not None:
                mt = "application/json" if rel.endswith(".json") else "text/markdown"
                pay = {"kind": "project_doc", "project": pslug, "path": rel}
                graph.add_node(logical_id=f"proj:{pslug}:{rel}", recorded_at=_DET_TIME, media_type=mt, blob_ref=graph.store_blob(raw), payload=pay, tags=("project_doc",))
                docs += 1
        if include_fingerprints:
            for rdir, files in sorted(run_dirs.items()):
                lpref = f"proj:{pslug}:run:{_sha16(rdir.relative_to(root).as_posix())}"
                res = ingest_run_artifact(
                    graph, repo_root=root, run_meta_path=files.get("run_meta.json"),
                    results_path=files.get("RESULTS.json"), mode="exploratory", logical_prefix=lpref,
                )
                errors.extend(res["errors"])
                runs += 1
            for lp in lean_paths:
                if (raw := _safe_read(lp, "lean_source")) is None:
                    continue
                bref, rel_p, src_sha = graph.store_blob(raw), lp.relative_to(root).as_posix(), hashlib.sha256(raw).hexdigest()
                f_pay = {"kind": "lean_source", "project": pslug, "path": rel_p, "status": "OPEN_OBLIGATION"}
                fn_nd = graph.add_node(
                    logical_id=f"proj:{pslug}:lean_file:{rel_p}", recorded_at=_DET_TIME, media_type="text/x-lean",
                    blob_ref=bref, payload=f_pay, tags=("lean_source", "open_obligation"),
                )
                lean_files += 1
                for thm in dict.fromkeys(_LEAN_DECL_RE.findall(raw.decode("utf-8", errors="replace"))):
                    opay = {
                        "kind": "proposition", "status": "OPEN_OBLIGATION", "statement": f"Lean declaration {thm} in {rel_p}",
                        "formal": {"language": "lean4", "theorem": thm, "status": "OPEN_OBLIGATION", "source_path": rel_p, "source_sha256": src_sha},
                    }
                    ond = graph.add_node(
                        logical_id=f"proj:{pslug}:lean:{rel_p}:{thm}", recorded_at=_DET_TIME, media_type="application/json",
                        blob_ref=bref, payload=opay, tags=("lean_obligation", "open_obligation"),
                    )
                    graph.add_edge(ond.id, fn_nd.id, "derived_from", role="lean_source", recorded_at=_DET_TIME)
                    lean_obs += 1
            commits = _scan_git_commits(graph, root, pslug, max_commits)
    n1, e1 = _counts(graph)
    return {
        "project_root": str(root), "project_slug": pslug, "include_fingerprints": bool(include_fingerprints),
        "docs_scanned": docs, "runs_ingested": runs, "lean_files_scanned": lean_files, "lean_obligations_created": lean_obs,
        "commits_scanned": commits, "skipped_large": skipped_large, "nodes_created": n1 - n0, "edges_created": e1 - e0, "errors": errors,
    }


def _chk_str_fields(obj: dict[str, Any], keys: tuple[str, ...], prefix: str) -> None:
    for k in keys:
        if obj.get(k) is not None and not isinstance(obj.get(k), str):
            raise ValueError(f"{prefix}{k}:expected_str")


def _validate_session_schema(sess: dict[str, Any]) -> str:
    if not isinstance(sid := sess.get("session_id"), str) or not sid.strip():
        raise ValueError("MISSING_SESSION_ID")
    _chk_str_fields(sess, ("project", "title", "timestamp"), "INVALID_SESSION_FIELD:")
    if (anchors := sess.get("anchors")) is not None:
        if not isinstance(anchors, list) or not all(isinstance(a, dict) for a in anchors):
            raise ValueError("INVALID_SESSION_FIELD:anchors:expected_list_of_dicts")
        for a in anchors:
            _chk_str_fields(a, ("msg_uuid", "verbatim_quote", "quote", "timestamp"), "INVALID_SESSION_ANCHOR_FIELD:")
    for k in ("claims", "dead_ends", "assumptions", "pivots"):
        if (items := sess.get(k)) is not None:
            if not isinstance(items, list):
                raise ValueError(f"INVALID_SESSION_FIELD:{k}:expected_list")
            for it in items:
                if not isinstance(it, (str, dict)):
                    raise ValueError(f"INVALID_SESSION_ITEM:{k}:expected_str_or_dict")
                if isinstance(it, dict):
                    _chk_str_fields(it, ("statement", "summary", "text", "id", "canonical_key", "status"), f"INVALID_SESSION_ITEM_FIELD:{k}.")
    if sess.get("programme") is not None and not isinstance(sess.get("programme"), (str, dict)):
        raise ValueError("INVALID_SESSION_FIELD:programme:expected_str_or_dict")
    return sid.strip()


def _ingest_one_session(graph: _cg.ContextGraph, sess: dict[str, Any]) -> int:
    sid, proj = _validate_session_schema(sess), str(sess.get("project") or "unknown").strip()
    anchors = [
        {"msg_uuid": str(a.get("msg_uuid") or ""), "verbatim_quote": str(a.get("verbatim_quote") or a.get("quote") or ""), "timestamp": str(a.get("timestamp") or "")}
        for a in (sess.get("anchors") or []) if isinstance(a, dict)
    ]
    rec_t = str(sess.get("timestamp") or next((a["timestamp"] for a in anchors if a["timestamp"]), "") or _DET_TIME)
    s_pay = {"kind": "obelisk_session", "session_id": sid, "project": proj, "title": str(sess.get("title") or "").strip(), "anchors": anchors, "programme": sess.get("programme")}
    s_bref = graph.store_blob(_cg._dump(sess).encode("utf-8"))  # noqa: SLF001
    snode = graph.add_node(
        logical_id=f"obelisk:session:{sid}", valid_time=rec_t, recorded_at=rec_t, media_type="application/json",
        blob_ref=s_bref, payload=s_pay, tags=("obelisk_session", f"project:{_slug(proj)}"),
    )
    for idx, anc in enumerate(anchors):
        ts, alid = anc["timestamp"] or rec_t, f"obelisk:{sid}:anchor:{_sha16(anc['msg_uuid'] or f'idx_{idx}')}"
        an = graph.add_node(
            logical_id=alid, valid_time=ts, recorded_at=ts, media_type="application/json",
            payload={"kind": "session_anchor", "session_id": sid, **anc}, tags=("session_anchor",),
        )
        graph.add_edge(an.id, snode.id, "derived_from", role="anchor", recorded_at=rec_t)
    asm_entries, shared = [], 0
    for raw_a in (sess.get("assumptions") or ()):
        ckey, stmt = _norm_assumption_key(raw_a)
        if not stmt:
            continue
        if ckey is not None:
            an, shared = _ensure_shared_assumption(graph, ckey), shared + 1
        else:
            ap = {"kind": "assumption", "statement": stmt, "status": "unverified", "project": proj}
            an = graph.add_node(logical_id=f"obelisk:{sid}:asm:{_sha16(stmt)}", recorded_at=rec_t, media_type="application/json", payload=ap, tags=("assumption",))
        asm_entries.append((an, stmt))
        graph.add_edge(snode.id, an.id, "used", role="assumption", qualifiers={"quote": stmt, "session_id": sid}, recorded_at=rec_t)
    item_specs = (("claims", "claim", "generated", "claim"), ("dead_ends", "dead_end", "derived_from", "evidence"), ("pivots", "pivot", "derived_from", "pivot"))
    for fname, tname, ek, er in item_specs:
        for raw_it in (sess.get(fname) or ()):
            txt = str(raw_it.get("summary") or raw_it.get("statement") or "") if isinstance(raw_it, dict) else str(raw_it or "")
            if not txt.strip():
                continue
            if fname == "claims":
                pl, tgs = {"kind": "proposition", "statement": txt, "project": proj, "status": str(raw_it.get("status") if isinstance(raw_it, dict) else "unverified")}, ("claim",)
            elif fname == "dead_ends":
                pl, tgs = {"kind": "assessment", "outcome": "refuted", "basis": "EMPIRICAL", "summary": txt, "project": proj}, ("dead_end", "assessment")
            else:
                pl, tgs = {"kind": "pivot", "summary": txt, "project": proj}, ("pivot",)
            itn = graph.add_node(logical_id=f"obelisk:{sid}:{tname}:{_sha16(txt)}", recorded_at=rec_t, media_type="application/json", payload=pl, tags=tgs)
            graph.add_edge(snode.id if fname == "claims" else itn.id, itn.id if fname == "claims" else snode.id, ek, role=er, recorded_at=rec_t)
            if fname == "dead_ends":
                for an, stmt in asm_entries:
                    graph.add_edge(itn.id, an.id, "used", role="assumption", qualifiers={"quote": stmt, "session_id": sid}, recorded_at=rec_t)
    if (prog := sess.get("programme")) and (pname := (str(prog.get("name") or prog.get("id") or "") if isinstance(prog, dict) else str(prog).strip())):
        pp = {"kind": "programme", "name": pname, "project": proj}
        pn = graph.add_node(logical_id=f"prog:{_slug(pname)}", recorded_at=_DET_TIME, media_type="application/json", payload=pp, tags=("programme",))
        graph.add_edge(snode.id, pn.id, "associated", role="programme", recorded_at=rec_t)
    return shared


def ingest_obelisk_sessions(graph: _cg.ContextGraph, sessions: Iterable[dict[str, Any]]) -> dict[str, Any]:
    n0, e0 = _counts(graph)
    ingested, shared_total, errors = 0, 0, []
    with graph.batch():
        for idx, sess in enumerate(sessions):
            if not isinstance(sess, dict):
                errors.append({"index": str(idx), "error": f"EXPECTED_DICT_GOT_{type(sess).__name__}"})
                continue
            try:
                shared_total += _ingest_one_session(graph, sess)
                ingested += 1
            except Exception as exc:  # noqa: BLE001
                errors.append({"index": str(idx), "session_id": str(sess.get("session_id") or ""), "error": f"{type(exc).__name__}:{exc}"})
    n1, e1 = _counts(graph)
    return {"sessions_ingested": ingested, "shared_assumptions_linked": shared_total, "nodes_created": n1 - n0, "edges_created": e1 - e0, "errors": errors}


def _add_edge_once(graph: _cg.ContextGraph, src: str, dst: str, kind: str, *, role: str) -> bool:
    if graph.find_edges(src=src, dst=dst, kind=kind, role=role):
        return False
    graph.add_edge(src, dst, kind, role=role)
    return True


def _is_programme_node(node: _cg.Node | None) -> bool:
    return node is not None and (str((node.payload if isinstance(node.payload, dict) else {}).get("kind") or "").strip().lower() == "programme" or "programme" in node.tags)


def record_structured_item(
    graph: _cg.ContextGraph, *, kind: str, text: str, status: str, project: str,
    assumptions: Sequence[str] = (), evidence_items: Sequence[tuple[str, str, Any]] = (),
    source_url: str = "", programme_ref: str = "", exact_id_only: bool = False,
    refutes_items: Sequence[tuple[str, str]] = (), depends_on_items: Sequence[tuple[str, str]] = (),
    strict_edges: bool = False, root_observation: bool = False,
) -> dict[str, Any]:
    """Atomically record a structured research item with zero-trust external isolation and idempotent edges."""
    is_ext, rec_lid = bool(source_url), f"rec:{_slug(project)}:{kind}:{_sha16(text)}"
    asm_clean = [str(a).strip() for a in assumptions if str(a).strip()]
    if strict_edges:
        if is_ext and refutes_items:
            raise ValueError("STRICT_EDGES_EXTERNAL_REFUTES_FORBIDDEN")
        if not root_observation and kind == "claim" and not (asm_clean and not is_ext) and not depends_on_items:
            raise ValueError("DIARY_CLAIM_MISSING_CAUSAL_EDGE")
        if not root_observation and kind == "dead_end" and (is_ext or not refutes_items):
            raise ValueError("DIARY_DEAD_END_MISSING_REFUTES")
    asm_specs = [
        (f"asm_shared:{ckey}", raw_a, ckey, ("assumption", "shared_assumption")) if (ckey := _norm_assumption_key(raw_a)[0])
        else (f"asm:{_slug(raw_a)[:28]}:{_sha16(raw_a.casefold())[:8]}", raw_a, "", ("assumption",))
        for raw_a in ([] if is_ext else asm_clean)
    ]
    fp_obj = {
        "kind": kind, "text": text, "status": status, "project": project,
        "assumptions": sorted(asm_clean) if is_ext else sorted(s[0] for s in asm_specs),
        "evidence": sorted(f"{ek}:{val}" if ek == "node" else f"file:{meta[1]}" for ek, val, meta in evidence_items),
        "source_url": source_url, "untrusted": is_ext, "refutes": sorted(r[0] for r in refutes_items), "depends_on": sorted(d[0] for d in depends_on_items),
    }
    fp, skipped_refs = hashlib.sha256(json.dumps(fp_obj, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:24], []

    def _resolve(nid: str, lid: str, tag: str) -> str | None:
        if graph.get_node(nid) is not None:
            return nid
        if not exact_id_only and lid and (found := graph.get_nodes_by_logical_id(str(lid))):
            return found[-1].id
        skipped_refs.append(f"{tag}:{nid}")
        return None

    with graph.batch():
        asm_ids = [
            prev[-1].id if (prev := graph.get_nodes_by_logical_id(alid)) else graph.add_node(
                logical_id=alid, payload={"kind": "assumption", "project": project, "text": atext, "statement": atext, "status": "unverified", "canonical_key": ckey}, tags=atags,
            ).id
            for alid, atext, ckey, atags in asm_specs
        ]
        ev_ids: list[str] = []
        for ek, val, meta in evidence_items:
            if ek == "node":
                if (rid := _resolve(val, str(meta or ""), "evidence")) is not None:
                    ev_ids.append(rid)
            else:
                raw_ev, ev_sha = meta
                bref, elid = graph.store_blob(raw_ev), f"ev_file:{ev_sha[:16]}"
                prev_e = graph.get_nodes_by_logical_id(elid)
                if prev_e and prev_e[-1].blob_ref == bref:
                    ev_ids.append(prev_e[-1].id)
                else:
                    ep = {"kind": "evidence_file", "project": project, "file_name": val, "raw_sha256": ev_sha, "bytes": len(raw_ev)}
                    ev_ids.append(graph.add_node(logical_id=elid, media_type="application/octet-stream", blob_ref=bref, payload=ep, tags=("evidence", "evidence_file")).id)
        existing = graph.get_nodes_by_logical_id(rec_lid)
        latest = existing[-1] if existing else None
        if latest is not None and latest.attrs.get("record_fp") == fp and bool((latest.payload or {}).get("untrusted_data", False)) == is_ext:
            rec_node, reused, version = latest, True, int(latest.attrs.get("record_version") or 1)
        else:
            version = (int(latest.attrs.get("record_version") or 1) + 1) if latest is not None else 1
            pay: dict[str, Any] = {"kind": kind, "project": project, "text": text, "statement": text, "status": status}
            tags: list[str] = [kind, "recorded", f"project:{project}"]
            if is_ext:
                pay.update(uri=source_url, untrusted_data=True, external_status="EXTERNAL_CLAIM", external_assumptions=list(asm_clean))
                tags.append("external_link")
            else:
                pay["assumptions"] = list(asm_clean)
            attrs: dict[str, Any] = {"record_fp": fp, "record_version": version, **({"previous_node_id": latest.id} if latest is not None else {})}
            raw_b = (json.dumps(pay, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
            rec_node, reused = graph.add_node(logical_id=rec_lid, payload=pay, raw_bytes=raw_b, tags=tuple(dict.fromkeys(tags)), attrs=attrs), False
            if latest is not None:
                _add_edge_once(graph, rec_node.id, latest.id, "derived_from", role="revision")
        asm_dedup, ev_dedup = list(dict.fromkeys(asm_ids)), list(dict.fromkeys(ev_ids))
        ew = sum(int(_add_edge_once(graph, rec_node.id, aid, "used", role="assumption")) for aid in asm_dedup)
        ew += sum(int(_add_edge_once(graph, rec_node.id, eid, "derived_from", role="evidence")) for eid in ev_dedup)
        ref_ids, assess_ids = [], []
        if not is_ext:
            for r_nid, r_lid in refutes_items:
                if (rr := _resolve(r_nid, r_lid, "refutes")) is None or rr == rec_node.id:
                    continue
                ref_ids.append(rr)
                ew += int(_add_edge_once(graph, rec_node.id, rr, "derived_from", role="refutes"))
                alid = f"assess:refute:{rec_node.id[:12]}:{rr[:12]}"
                a_pay = {
                    "kind": "assessment", "outcome": "REJECT", "basis": "DETERMINISTIC", "assumptions_reviewed": bool(asm_dedup),
                    "project": project, "statement": f"Refutes target via {text[:120]}", "target_id": rr, "evidence_node_id": rec_node.id,
                }
                a_nd = (
                    prev_as[-1] if (prev_as := graph.get_nodes_by_logical_id(alid))
                    else graph.add_node(logical_id=alid, payload=a_pay, tags=("assessment", "refutation", f"project:{project}"))
                )
                assess_ids.append(a_nd.id)
                e_specs = (
                    (a_nd.id, rr, "used", "target"), (a_nd.id, rec_node.id, "used", "evidence"),
                    *((a_nd.id, a, "used", "assumption") for a in asm_dedup),
                    *((a_nd.id, e, "used", "evidence") for e in ev_dedup),
                )
                ew += sum(int(_add_edge_once(graph, s, d, ek, role=er)) for s, d, ek, er in e_specs)
        dep_ids = [rd for d_nid, d_lid in depends_on_items if (rd := _resolve(d_nid, d_lid, "depends_on")) is not None and rd != rec_node.id]
        ew += sum(int(_add_edge_once(graph, rec_node.id, d, "used", role="depends_on")) for d in dep_ids)
        prog_wired = ""
        if programme_ref and not is_ext:
            if (pnd := graph.get_node(programme_ref)) is not None and _is_programme_node(pnd):
                prole = "hard_core" if kind == "hard_core" else "member"
                ew += int(_add_edge_once(graph, pnd.id, rec_node.id, "used", role=prole))
                prog_wired = f"{pnd.id}:{prole}"
            else:
                skipped_refs.append(f"programme:{programme_ref}")
        if strict_edges:
            if skipped_refs:
                raise ValueError(f"STRICT_EDGES_UNRESOLVED_REFS:{','.join(skipped_refs)}")
            if not root_observation and ((kind == "claim" and not (asm_dedup or dep_ids)) or (kind == "dead_end" and not ref_ids)):
                raise ValueError("DIARY_CLAIM_MISSING_CAUSAL_EDGE" if kind == "claim" else "DIARY_DEAD_END_MISSING_REFUTES")
    ref_dedup, excl = list(dict.fromkeys(ref_ids)), {rec_node.id, *assess_ids}
    tainted_ids = sorted(nid for nid, (st, tr) in graph.effective_state_map().items() if st == "TAINTED" and tr in set(ref_dedup) and nid not in excl) if ref_dedup else []
    return {
        "node": rec_node, "node_id": rec_node.id, "logical_id": rec_lid, "version": version, "reused": reused,
        "assumption_ids": asm_dedup, "evidence_ids": ev_dedup, "refutes_ids": ref_dedup, "depends_on_ids": list(dict.fromkeys(dep_ids)),
        "assessment_ids": list(dict.fromkeys(assess_ids)), "programme_edge": prog_wired, "edges_wired": ew,
        "skipped_refs": skipped_refs, "tainted_downstream_ids": tainted_ids, "tainted_downstream_count": len(tainted_ids),
    }
