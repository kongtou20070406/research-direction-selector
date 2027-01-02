"""Deterministic 0-LLM ingestion + zero-trust external hyperlink capture for `ContextGraph`.

Design invariants:
- Pure Python stdlib + `rds.memory.ctx_graph` only (no upward imports, no private DB access).
- 100% deterministic & idempotent on re-run; safe inside or outside `graph.batch()`.
- External links are always captured losslessly with `untrusted_data=True` and
  `external_status="EXTERNAL_CLAIM"`; content hash changes append `external_drift` nodes.
- Blind filesystem scans never forge `confirmatory` runs or `VERIFIED` Lean receipts.
"""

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
_IGNORED_DIRS = frozenset({
    ".git", "__pycache__", ".pytest_cache", ".venv", "venv", "node_modules",
    ".mypy_cache", ".ruff_cache", "dist", "build", "graph", "checkpoints",
    "weights", "blobs", "wandb", "runs_cache",
})
_DOC_FILES = ("NOTEBOOK.md", "DECISIONS.md", "GOAL.md", ".rds/state.json")
_LEAN_DECL_RE = re.compile(r"^\s*(?:theorem|lemma)\s+([A-Za-z0-9_'.]+)", re.MULTILINE)
_SLUG_RE = re.compile(r"[^a-z0-9_.-]+")

_NEG_PREFIX_RE = re.compile(
    r"(?:(?<![a-z0-9])(?:not|non|no|never|without|violates?|invalidates?|broken)(?:[-\s_]+|[^\w,;.\n]+(?:\w+[^\w,;.\n]+){0,3})|(?:非|不|并非|不是|没有)[^，。；;\n]{0,2})$",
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
        n = int(conn.execute("SELECT COUNT(*) FROM nodes").fetchone()[0])
        e = int(conn.execute("SELECT COUNT(*) FROM edges").fetchone()[0])
    return n, e


def _norm_bytes(raw_bytes: bytes | bytearray | memoryview) -> bytes:
    if not isinstance(raw_bytes, (bytes, bytearray, memoryview)):
        raise TypeError(f"Expected bytes-like object, got {type(raw_bytes).__name__}")
    return bytes(raw_bytes)


def _matches_positive_pattern(text: str, pat: str) -> bool:
    if pat.isascii():
        rx = re.compile(rf"(?<![a-z0-9]){re.escape(pat)}(?![a-z0-9])", re.IGNORECASE)
    else:
        rx = re.compile(re.escape(pat))
    for m in rx.finditer(text):
        prefix = text[max(0, m.start() - 48) : m.start()]
        if _NEG_PREFIX_RE.search(prefix):
            continue
        return True
    return False


def _norm_assumption_key(raw: Any) -> tuple[str | None, str]:
    if isinstance(raw, dict):
        canon = str(raw.get("canonical_key") or "").strip().lower()
        stmt = str(raw.get("statement") or raw.get("summary") or raw.get("text") or raw.get("id") or "").strip()
    else:
        canon = ""
        stmt = str(raw or "").strip()
    if canon in _CANONICAL_ASSUMPTIONS:
        return canon, stmt or _CANONICAL_ASSUMPTIONS[canon][0]
    folded = f"{canon} {stmt}".casefold()
    for key, (default_stmt, patterns) in _CANONICAL_ASSUMPTIONS.items():
        if any(_matches_positive_pattern(folded, pat) for pat in patterns):
            return key, stmt or default_stmt
    return None, stmt


def _ensure_shared_assumption(graph: _cg.ContextGraph, canon_key: str) -> _cg.Node:
    default_stmt = _CANONICAL_ASSUMPTIONS[canon_key][0]
    return graph.add_node(
        logical_id=f"asm_shared:{canon_key}",
        valid_time="",
        recorded_at=_DET_TIME,
        media_type="application/json",
        payload={
            "kind": "assumption",
            "canonical_key": canon_key,
            "statement": default_stmt,
            "status": "unverified",
            "shared": True,
        },
        tags=("assumption", "shared_assumption"),
    )


def _quarantine_node(
    graph: _cg.ContextGraph, logical_id: str, path: Path, blob_ref: str, media_type: str, err: str, label: str, errors: list[dict[str, str]],
) -> tuple[None, str, str]:
    qnode = graph.add_node(
        logical_id=f"{logical_id}:quarantine", recorded_at=_DET_TIME, media_type=media_type,
        blob_ref=blob_ref, payload={"kind": "quarantine", "source_file": path.name, "error": err},
        tags=("quarantine", label),
    )
    errors.append({"file": str(path), "kind": label, "error": err, "quarantine_id": qnode.id})
    return None, blob_ref, qnode.id


def _reject_non_finite(token: str) -> Any:
    raise ValueError(f"NON_FINITE_JSON:{token}")


def _reject_non_finite_float(token: str) -> float:
    val = float(token)
    if not math.isfinite(val):
        raise ValueError(f"NON_FINITE_JSON:{token}")
    return val


_MAX_JSON_DEPTH = 128


def _check_json_depth(obj: Any, max_depth: int = _MAX_JSON_DEPTH) -> None:
    stack: list[tuple[Any, int]] = [(obj, 0)]
    while stack:
        cur, depth = stack.pop()
        if depth > max_depth:
            raise ValueError(f"JSON_DEPTH_EXCEEDED:{depth}>{max_depth}")
        if isinstance(cur, dict):
            stack.extend((v, depth + 1) for v in cur.values())
        elif isinstance(cur, list):
            stack.extend((v, depth + 1) for v in cur)


def _read_json_blob(
    graph: _cg.ContextGraph, path: Path, *, logical_id: str, label: str, errors: list[dict[str, str]],
) -> tuple[dict[str, Any] | None, str, str]:
    """Read file bytes into content-addressed blob storage and parse dict JSON without crashing."""
    try:
        raw = path.read_bytes()
    except OSError as exc:
        errors.append({"file": str(path), "kind": label, "error": f"READ_ERROR:{exc}"})
        return None, "", ""
    blob_ref = graph.store_blob(raw)
    try:
        parsed = json.loads(
            raw.decode("utf-8-sig"),
            parse_constant=_reject_non_finite,
            parse_float=_reject_non_finite_float,
        )
        _check_json_depth(parsed)
        json.dumps(parsed, ensure_ascii=False, allow_nan=False)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError, TypeError) as exc:
        return _quarantine_node(graph, logical_id, path, blob_ref, "application/octet-stream", f"MALFORMED_JSON:{type(exc).__name__}:{exc}", label, errors)
    if not isinstance(parsed, dict):
        return _quarantine_node(graph, logical_id, path, blob_ref, "application/json", f"EXPECTED_JSON_OBJECT:{type(parsed).__name__}", label, errors)
    return parsed, blob_ref, ""


def capture_external_link(
    graph: _cg.ContextGraph,
    uri: str,
    raw_bytes: bytes | bytearray | memoryview,
    *,
    retrieved_at: str | None = None,
    link_kind: str = "external_web",
    etag: str = "",
    commit_sha: str = "",
    version: str = "",
    span: Sequence[int] | None = None,
    derived_from_ids: Sequence[str] = (),
    title: str = "",
    tags: Sequence[str] = (),
) -> dict[str, Any]:
    """Capture an external web/paper/doc resource losslessly under zero-trust `EXTERNAL_CLAIM` semantics."""
    uri_norm = str(uri or "").strip()
    if not uri_norm:
        raise ValueError("EMPTY_URI")
    raw = _norm_bytes(raw_bytes)
    norm_sp: tuple[int, int] | None = None
    if span is not None:
        if not isinstance(span, (list, tuple)) or len(span) != 2:
            raise ValueError(f"INVALID_SPAN:{span!r}")
        s0, s1 = span[0], span[1]
        if type(s0) is not int or type(s1) is not int or s0 < 0 or s1 < s0 or s1 > len(raw):
            raise ValueError(f"INVALID_SPAN:{span!r}:len={len(raw)}")
        norm_sp = (s0, s1)
    blob_ref = graph.store_blob(raw)
    logical_id = f"ext:{_sha16(uri_norm)}"
    eff_time = str(retrieved_at) if retrieved_at is not None else _utc_now()
    with graph.batch():
        existing = graph.get_nodes_by_logical_id(logical_id)
        latest = existing[-1] if existing else None
        if latest is not None and latest.blob_ref == blob_ref and latest.span == norm_sp:
            edges_added = 0
            for pid in dict.fromkeys(str(x or "").strip() for x in derived_from_ids):
                if pid:
                    e0 = _counts(graph)[1]
                    graph.add_edge(latest.id, pid, "derived_from", role="external_source", recorded_at=latest.recorded_at)
                    edges_added += _counts(graph)[1] - e0
            return {
                "node": latest, "node_id": latest.id, "logical_id": logical_id, "blob_ref": blob_ref,
                "reused": True, "drift_detected": False, "previous_node_id": "", "edges_created": edges_added,
            }
        drift = latest is not None
        prev_node = latest
        node_tags = list(dict.fromkeys([*tags, "external_link", *(["external_drift"] if drift else [])]))
        payload: dict[str, Any] = {
            "kind": "external_link", "link_kind": str(link_kind or "external_web"), "uri": uri_norm,
            "title": str(title or ""), "retrieved_at": eff_time, "etag": str(etag or ""),
            "commit_sha": str(commit_sha or ""), "version": str(version or ""),
            "untrusted_data": True, "external_status": "EXTERNAL_CLAIM", "drift_detected": drift,
        }
        if prev_node is not None:
            payload.update(previous_node_id=prev_node.id, previous_blob_ref=prev_node.blob_ref)
        _, e_before = _counts(graph)
        node = graph.add_node(
            logical_id=logical_id, valid_time=eff_time, recorded_at=eff_time,
            media_type="application/octet-stream", payload=payload, blob_ref=blob_ref, tags=node_tags, span=norm_sp,
        )
        if prev_node is not None:
            graph.add_edge(node.id, prev_node.id, "derived_from", role="external_drift", recorded_at=eff_time)
        for pid in dict.fromkeys(str(x or "").strip() for x in derived_from_ids):
            if pid:
                graph.add_edge(node.id, pid, "derived_from", role="external_source", recorded_at=eff_time)
        _, e_after = _counts(graph)
    return {
        "node": node, "node_id": node.id, "logical_id": logical_id, "blob_ref": blob_ref,
        "reused": False, "drift_detected": drift,
        "previous_node_id": prev_node.id if prev_node is not None else "",
        "edges_created": e_after - e_before,
    }


def ingest_run_artifact(
    graph: _cg.ContextGraph,
    *,
    repo_root: Path | str,
    run_meta_path: Path | str | None = None,
    results_path: Path | str | None = None,
    mode: str = "exploratory",
    data_refs: Sequence[str] = (),
    commit_sha: str = "",
    lean_receipt: dict[str, Any] | Path | str | None = None,
    logical_prefix: str = "",
) -> dict[str, Any]:
    """Ingest `run_meta.json`, `RESULTS.json`, and optional structured Lean receipt deterministically."""
    eff_mode = "confirmatory" if str(mode or "").strip().lower() == "confirmatory" else "exploratory"
    edge_role = "confirmation" if eff_mode == "confirmatory" else "selection"
    repo_p = Path(repo_root)
    prefix = str(logical_prefix or "").strip() or f"run:{_slug(repo_p.name)}"
    errors: list[dict[str, str]] = []
    n_before, e_before = _counts(graph)
    obs_ids: list[str] = []
    lean_rcpt_id = ""
    with graph.batch():
        meta_obj, meta_blob, meta_q = (None, "", "")
        if run_meta_path is not None:
            meta_obj, meta_blob, meta_q = _read_json_blob(
                graph, Path(run_meta_path), logical_id=f"{prefix}:run_meta", label="run_meta", errors=errors
            )
        res_obj, res_blob, res_q = (None, "", "")
        if results_path is not None:
            res_obj, res_blob, res_q = _read_json_blob(
                graph, Path(results_path), logical_id=f"{prefix}:results", label="results", errors=errors
            )
        eff_meta = meta_obj or {}
        eff_commit = str(commit_sha or eff_meta.get("commit_sha") or eff_meta.get("git_sha") or "").strip()
        rec_time = str(
            eff_meta.get("finished_at") or eff_meta.get("started_at") or eff_meta.get("recorded_at")
            or eff_meta.get("timestamp") or _DET_TIME
        )
        run_id = str(eff_meta.get("run_id") or eff_meta.get("job_id") or _sha16(f"{meta_blob}|{res_blob}|{eff_commit}|{eff_mode}"))
        run_node = graph.add_node(
            logical_id=f"{prefix}:{run_id}",
            valid_time=rec_time,
            recorded_at=rec_time,
            media_type="application/json",
            blob_ref=meta_blob,
            payload={
                "kind": "run_artifact", "run_id": run_id, "mode": eff_mode, "repo": repo_p.name,
                "commit_sha": eff_commit, "status": str(eff_meta.get("status") or ""),
                "meta": eff_meta if meta_obj is not None else {},
            },
            tags=("run_artifact", eff_mode),
        )
        for qid in (meta_q, res_q):
            if qid:
                graph.add_edge(run_node.id, qid, "used", role=edge_role, recorded_at=rec_time)
        if res_blob and res_obj is not None:
            obs_node = graph.add_node(
                logical_id=f"{prefix}:{run_id}:results",
                valid_time=rec_time,
                recorded_at=rec_time,
                media_type="application/json",
                blob_ref=res_blob,
                payload={"kind": "observation", "run_id": run_id, "mode": eff_mode, "results": res_obj},
                tags=("observation", "run_results"),
            )
            graph.add_edge(run_node.id, obs_node.id, "used", role=edge_role, recorded_at=rec_time)
            obs_ids.append(obs_node.id)
        for dref in dict.fromkeys(str(r or "").strip() for r in data_refs):
            if dref:
                graph.add_edge(run_node.id, dref, "used", role=edge_role, recorded_at=rec_time)
        if lean_receipt is not None:
            rcpt_obj: dict[str, Any] | None = None
            rcpt_blob = ""
            if isinstance(lean_receipt, dict):
                raw_rcpt = _cg._dump(lean_receipt).encode("utf-8")  # noqa: SLF001
                rcpt_blob = graph.store_blob(raw_rcpt)
                rcpt_obj = lean_receipt
            else:
                rcpt_obj, rcpt_blob, _ = _read_json_blob(
                    graph, Path(lean_receipt), logical_id=f"{prefix}:{run_id}:lean_receipt", label="lean_receipt", errors=errors
                )
            if rcpt_obj is not None:
                rcpt_node = graph.add_node(
                    logical_id=f"{prefix}:{run_id}:lean_receipt",
                    valid_time=rec_time,
                    recorded_at=rec_time,
                    media_type="application/json",
                    blob_ref=rcpt_blob,
                    payload=dict(rcpt_obj),
                    tags=("lean_receipt",),
                )
                graph.add_edge(run_node.id, rcpt_node.id, "generated", role="lean_receipt", recorded_at=rec_time)
                lean_rcpt_id = rcpt_node.id
    n_after, e_after = _counts(graph)
    return {
        "run_node_id": run_node.id, "obs_node_ids": obs_ids, "lean_receipt_node_id": lean_rcpt_id,
        "mode": eff_mode, "edge_role": edge_role, "nodes_created": n_after - n_before,
        "edges_created": e_after - e_before, "errors": errors,
    }


def _scan_git_commits(graph: _cg.ContextGraph, root: Path, proj_slug: str, max_commits: int) -> int:
    if max_commits <= 0 or not (root / ".git").exists():
        return 0
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "log", f"-n{int(max_commits)}", "--format=%H%x1f%aI%x1f%s"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return 0
    if proc.returncode != 0:
        return 0
    count = 0
    for line in proc.stdout.splitlines():
        parts = line.split("\x1f", 2)
        if len(parts) != 3 or not parts[0].strip():
            continue
        sha, author_iso, subject = parts[0].strip(), parts[1].strip() or _DET_TIME, parts[2].strip()
        graph.add_node(
            logical_id=f"proj:{proj_slug}:commit:{sha[:12]}",
            valid_time=author_iso,
            recorded_at=author_iso,
            media_type="application/json",
            payload={"kind": "git_commit", "project": proj_slug, "sha": sha, "subject": subject},
            tags=("git_commit",),
        )
        count += 1
    return count


def scan_project_artifacts(
    graph: _cg.ContextGraph,
    project_root: Path | str,
    *,
    max_commits: int = 25,
    include_fingerprints: bool = False,
) -> dict[str, Any]:
    """Read-only idempotent scan of project docs; opt-in `include_fingerprints=True` sweeps runs/git/`.lean`."""
    root = Path(project_root).expanduser().resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"PROJECT_ROOT_NOT_FOUND:{root}")
    proj_slug = _slug(root.name)
    n_before, e_before = _counts(graph)
    docs = runs = lean_files = lean_obs = commits = skipped_large = 0
    errors: list[dict[str, str]] = []
    run_dirs: dict[Path, dict[str, Path]] = {}
    lean_paths: list[Path] = []
    if include_fingerprints:
        for cur_dir, dirnames, filenames in os.walk(root, onerror=lambda exc: errors.append({"file": str(getattr(exc, "filename", "")), "kind": "walk", "error": f"READ_ERROR:{exc}"})):
            dirnames[:] = sorted(d for d in dirnames if d not in _IGNORED_DIRS)
            dp = Path(cur_dir)
            for fname in sorted(filenames):
                fp = dp / fname
                if fname in ("run_meta.json", "RESULTS.json"):
                    run_dirs.setdefault(dp, {})[fname] = fp
                elif fname.endswith(".lean"):
                    lean_paths.append(fp)
    with graph.batch():
        for rel in _DOC_FILES:
            fp = root / rel
            try:
                if not fp.is_file():
                    continue
                if fp.stat().st_size > _MAX_SCAN_BYTES:
                    skipped_large += 1
                    continue
                raw = fp.read_bytes()
            except OSError as exc:
                errors.append({"file": str(fp), "kind": "project_doc", "error": f"READ_ERROR:{exc}"})
                continue
            bref = graph.store_blob(raw)
            graph.add_node(
                logical_id=f"proj:{proj_slug}:{rel}",
                recorded_at=_DET_TIME,
                media_type="application/json" if rel.endswith(".json") else "text/markdown",
                blob_ref=bref,
                payload={"kind": "project_doc", "project": proj_slug, "path": rel},
                tags=("project_doc",),
            )
            docs += 1
        if include_fingerprints:
            for rdir, files in sorted(run_dirs.items()):
                rel_dir = rdir.relative_to(root).as_posix()
                res = ingest_run_artifact(
                    graph,
                    repo_root=root,
                    run_meta_path=files.get("run_meta.json"),
                    results_path=files.get("RESULTS.json"),
                    mode="exploratory",
                    logical_prefix=f"proj:{proj_slug}:run:{_sha16(rel_dir)}",
                )
                errors.extend(res["errors"])
                runs += 1
            for lp in lean_paths:
                try:
                    if lp.stat().st_size > _MAX_SCAN_BYTES:
                        skipped_large += 1
                        continue
                    raw = lp.read_bytes()
                except OSError as exc:
                    errors.append({"file": str(lp), "kind": "lean_source", "error": f"READ_ERROR:{exc}"})
                    continue
                bref = graph.store_blob(raw)
                rel_p = lp.relative_to(root).as_posix()
                fnode = graph.add_node(
                    logical_id=f"proj:{proj_slug}:lean_file:{rel_p}",
                    recorded_at=_DET_TIME,
                    media_type="text/x-lean",
                    blob_ref=bref,
                    payload={"kind": "lean_source", "project": proj_slug, "path": rel_p, "status": "OPEN_OBLIGATION"},
                    tags=("lean_source", "open_obligation"),
                )
                lean_files += 1
                src_sha = hashlib.sha256(raw).hexdigest()
                text = raw.decode("utf-8", errors="replace")
                for thm in dict.fromkeys(_LEAN_DECL_RE.findall(text)):
                    onode = graph.add_node(
                        logical_id=f"proj:{proj_slug}:lean:{rel_p}:{thm}",
                        recorded_at=_DET_TIME,
                        media_type="application/json",
                        blob_ref=bref,
                        payload={
                            "kind": "proposition", "status": "OPEN_OBLIGATION",
                            "statement": f"Lean declaration {thm} in {rel_p}",
                            "formal": {
                                "language": "lean4", "theorem": thm, "status": "OPEN_OBLIGATION",
                                "source_path": rel_p, "source_sha256": src_sha,
                            },
                        },
                        tags=("lean_obligation", "open_obligation"),
                    )
                    graph.add_edge(onode.id, fnode.id, "derived_from", role="lean_source", recorded_at=_DET_TIME)
                    lean_obs += 1
            commits = _scan_git_commits(graph, root, proj_slug, max_commits)
    n_after, e_after = _counts(graph)
    return {
        "project_root": str(root), "project_slug": proj_slug, "include_fingerprints": bool(include_fingerprints),
        "docs_scanned": docs, "runs_ingested": runs, "lean_files_scanned": lean_files,
        "lean_obligations_created": lean_obs, "commits_scanned": commits, "skipped_large": skipped_large,
        "nodes_created": n_after - n_before, "edges_created": e_after - e_before, "errors": errors,
    }


def _norm_anchors(raw_anchors: Any) -> list[dict[str, str]]:
    if not isinstance(raw_anchors, list):
        return []
    out: list[dict[str, str]] = []
    for a in raw_anchors:
        if isinstance(a, dict):
            out.append({
                "msg_uuid": str(a.get("msg_uuid") or ""),
                "verbatim_quote": str(a.get("verbatim_quote") or a.get("quote") or ""),
                "timestamp": str(a.get("timestamp") or ""),
            })
    return out


def _item_text(raw: Any) -> str:
    return str(raw.get("summary") or raw.get("statement") or "") if isinstance(raw, dict) else str(raw or "")


def _validate_session_schema(sess: dict[str, Any]) -> str:
    sid = sess.get("session_id")
    if not isinstance(sid, str) or not sid.strip():
        raise ValueError("MISSING_SESSION_ID")
    for k in ("project", "title", "timestamp"):
        v = sess.get(k)
        if v is not None and not isinstance(v, str):
            raise ValueError(f"INVALID_SESSION_FIELD:{k}:expected_str")
    anchors = sess.get("anchors")
    if anchors is not None:
        if not isinstance(anchors, list) or not all(isinstance(a, dict) for a in anchors):
            raise ValueError("INVALID_SESSION_FIELD:anchors:expected_list_of_dicts")
        for a in anchors:
            for ak in ("msg_uuid", "verbatim_quote", "quote", "timestamp"):
                if a.get(ak) is not None and not isinstance(a.get(ak), str):
                    raise ValueError(f"INVALID_SESSION_ANCHOR_FIELD:{ak}:expected_str")
    for k in ("claims", "dead_ends", "assumptions", "pivots"):
        items = sess.get(k)
        if items is None:
            continue
        if not isinstance(items, list):
            raise ValueError(f"INVALID_SESSION_FIELD:{k}:expected_list")
        for it in items:
            if not isinstance(it, (str, dict)):
                raise ValueError(f"INVALID_SESSION_ITEM:{k}:expected_str_or_dict")
            if isinstance(it, dict):
                for fk in ("statement", "summary", "text", "id", "canonical_key", "status"):
                    if it.get(fk) is not None and not isinstance(it.get(fk), str):
                        raise ValueError(f"INVALID_SESSION_ITEM_FIELD:{k}.{fk}:expected_str")
    prog = sess.get("programme")
    if prog is not None and not isinstance(prog, (str, dict)):
        raise ValueError("INVALID_SESSION_FIELD:programme:expected_str_or_dict")
    return sid.strip()


def _ingest_one_session(graph: _cg.ContextGraph, sess: dict[str, Any]) -> int:
    sid = _validate_session_schema(sess)
    proj = str(sess.get("project") or "unknown").strip()
    proj_slug = _slug(proj)
    anchors = _norm_anchors(sess.get("anchors"))
    rec_time = str(sess.get("timestamp") or next((a["timestamp"] for a in anchors if a["timestamp"]), "") or _DET_TIME)
    blob_ref = graph.store_blob(_cg._dump(sess).encode("utf-8"))  # noqa: SLF001
    snode = graph.add_node(
        logical_id=f"obelisk:session:{sid}", valid_time=rec_time, recorded_at=rec_time,
        media_type="application/json", blob_ref=blob_ref,
        payload={"kind": "obelisk_session", "session_id": sid, "project": proj,
                 "title": str(sess.get("title") or "").strip(), "anchors": anchors, "programme": sess.get("programme")},
        tags=("obelisk_session", f"project:{proj_slug}"),
    )
    for idx, anc in enumerate(anchors):
        aid = anc["msg_uuid"] or f"idx_{idx}"
        ts = anc["timestamp"] or rec_time
        anode = graph.add_node(
            logical_id=f"obelisk:{sid}:anchor:{_sha16(aid)}", valid_time=ts, recorded_at=ts,
            media_type="application/json", payload={"kind": "session_anchor", "session_id": sid, **anc},
            tags=("session_anchor",),
        )
        graph.add_edge(anode.id, snode.id, "derived_from", role="anchor", recorded_at=rec_time)
    asm_entries: list[tuple[_cg.Node, str]] = []
    shared_linked = 0
    for raw_asm in (sess.get("assumptions") or ()):
        canon_key, stmt = _norm_assumption_key(raw_asm)
        if not stmt:
            continue
        if canon_key is not None:
            asm_node = _ensure_shared_assumption(graph, canon_key)
            shared_linked += 1
        else:
            asm_node = graph.add_node(
                logical_id=f"obelisk:{sid}:asm:{_sha16(stmt)}", recorded_at=rec_time, media_type="application/json",
                payload={"kind": "assumption", "statement": stmt, "status": "unverified", "project": proj}, tags=("assumption",),
            )
        asm_entries.append((asm_node, stmt))
        graph.add_edge(snode.id, asm_node.id, "used", role="assumption", qualifiers={"quote": stmt, "session_id": sid}, recorded_at=rec_time)
    for field_name, tag_name, edge_kind, edge_role in (
        ("claims", "claim", "generated", "claim"),
        ("dead_ends", "dead_end", "derived_from", "evidence"),
        ("pivots", "pivot", "derived_from", "pivot"),
    ):
        for raw_it in (sess.get(field_name) or ()):
            txt = _item_text(raw_it)
            if not txt.strip():
                continue
            if field_name == "claims":
                st = str(raw_it.get("status") if isinstance(raw_it, dict) else "unverified")
                pl, tgs = {"kind": "proposition", "statement": txt, "project": proj, "status": st}, ("claim",)
            elif field_name == "dead_ends":
                pl, tgs = {"kind": "assessment", "outcome": "refuted", "basis": "EMPIRICAL", "summary": txt, "project": proj}, ("dead_end", "assessment")
            else:
                pl, tgs = {"kind": "pivot", "summary": txt, "project": proj}, ("pivot",)
            it_node = graph.add_node(logical_id=f"obelisk:{sid}:{tag_name}:{_sha16(txt)}", recorded_at=rec_time, media_type="application/json", payload=pl, tags=tgs)
            if field_name == "claims":
                graph.add_edge(snode.id, it_node.id, edge_kind, role=edge_role, recorded_at=rec_time)
            else:
                graph.add_edge(it_node.id, snode.id, edge_kind, role=edge_role, recorded_at=rec_time)
            if field_name == "dead_ends":
                for asm_node, stmt in asm_entries:
                    graph.add_edge(it_node.id, asm_node.id, "used", role="assumption", qualifiers={"quote": stmt, "session_id": sid}, recorded_at=rec_time)
    if prog := sess.get("programme"):
        pname = str(prog.get("name") or prog.get("id") or "") if isinstance(prog, dict) else str(prog).strip()
        if pname:
            pnode = graph.add_node(logical_id=f"prog:{_slug(pname)}", recorded_at=_DET_TIME, media_type="application/json", payload={"kind": "programme", "name": pname, "project": proj}, tags=("programme",))
            graph.add_edge(snode.id, pnode.id, "associated", role="programme", recorded_at=rec_time)
    return shared_linked


def ingest_obelisk_sessions(graph: _cg.ContextGraph, sessions: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Ingest structured records from public `obelisk --query --no-refresh` with shared `asm_shared:*` IDs."""
    n_before, e_before = _counts(graph)
    ingested = shared_total = 0
    errors: list[dict[str, str]] = []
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
    n_after, e_after = _counts(graph)
    return {
        "sessions_ingested": ingested, "shared_assumptions_linked": shared_total,
        "nodes_created": n_after - n_before, "edges_created": e_after - e_before, "errors": errors,
    }


def _add_edge_once(graph: _cg.ContextGraph, src: str, dst: str, kind: str, *, role: str) -> bool:
    """Append edge only if `(src, dst, kind, role)` does not already exist in `graph`."""
    if graph.find_edges(src=src, dst=dst, kind=kind, role=role):
        return False
    graph.add_edge(src, dst, kind, role=role)
    return True


def _is_programme_node(node: _cg.Node | None) -> bool:
    if node is None:
        return False
    p = node.payload if isinstance(node.payload, dict) else {}
    return str(p.get("kind") or "").strip().lower() == "programme" or ("programme" in node.tags)


def record_structured_item(
    graph: _cg.ContextGraph, *, kind: str, text: str, status: str, project: str,
    assumptions: Sequence[str] = (), evidence_items: Sequence[tuple[str, str, Any]] = (),
    source_url: str = "", programme_ref: str = "", exact_id_only: bool = False,
    refutes_items: Sequence[tuple[str, str]] = (), depends_on_items: Sequence[tuple[str, str]] = (),
    strict_edges: bool = False, root_observation: bool = False,
) -> dict[str, Any]:
    """Atomically record a structured research item with zero-trust external isolation and idempotent edges."""
    is_ext = bool(source_url)
    proj_slug = _slug(project)
    rec_lid = f"rec:{proj_slug}:{kind}:{_sha16(text)}"
    asm_clean = [str(a).strip() for a in assumptions if str(a).strip()]
    if strict_edges:
        if is_ext and refutes_items:
            raise ValueError("STRICT_EDGES_EXTERNAL_REFUTES_FORBIDDEN")
        if not root_observation:
            if kind == "claim" and not (asm_clean and not is_ext) and not depends_on_items:
                raise ValueError("DIARY_CLAIM_MISSING_CAUSAL_EDGE")
            if kind == "dead_end" and (is_ext or not refutes_items):
                raise ValueError("DIARY_DEAD_END_MISSING_REFUTES")
    asm_specs: list[tuple[str, str, str, tuple[str, ...]]] = []
    if not is_ext:
        for raw_a in asm_clean:
            ckey, _ = _norm_assumption_key(raw_a)
            if ckey:
                asm_specs.append((f"asm_shared:{ckey}", raw_a, ckey, ("assumption", "shared_assumption")))
            else:
                asm_specs.append((f"asm:{_slug(raw_a)[:28]}:{_sha16(raw_a.casefold())[:8]}", raw_a, "", ("assumption",)))
    ev_keys = [f"{ek}:{val}" if ek == "node" else f"file:{meta[1]}" for ek, val, meta in evidence_items]
    fp_obj = {
        "kind": kind, "text": text, "status": status, "project": project,
        "assumptions": sorted(asm_clean) if is_ext else sorted(s[0] for s in asm_specs),
        "evidence": sorted(ev_keys), "source_url": source_url, "untrusted": is_ext,
        "refutes": sorted(r[0] for r in refutes_items), "depends_on": sorted(d[0] for d in depends_on_items),
    }
    fp = hashlib.sha256(json.dumps(fp_obj, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:24]
    skipped_refs: list[str] = []

    def _resolve_target(nid: str, lid: str, tag: str) -> str | None:
        if graph.get_node(nid) is not None:
            return nid
        if not exact_id_only and lid and (found := graph.get_nodes_by_logical_id(str(lid))):
            return found[-1].id
        skipped_refs.append(f"{tag}:{nid}")
        return None

    with graph.batch():
        asm_ids: list[str] = []
        for alid, atext, ckey, atags in asm_specs:
            prev_a = graph.get_nodes_by_logical_id(alid)
            if prev_a:
                asm_ids.append(prev_a[-1].id)
            else:
                apay = {"kind": "assumption", "project": project, "text": atext, "statement": atext, "status": "unverified", "canonical_key": ckey}
                asm_ids.append(graph.add_node(logical_id=alid, payload=apay, tags=atags).id)
        ev_ids: list[str] = []
        for ek, val, meta in evidence_items:
            if ek == "node":
                if (rid := _resolve_target(val, str(meta or ""), "evidence")) is not None:
                    ev_ids.append(rid)
            else:
                raw_ev, ev_sha = meta
                bref = graph.store_blob(raw_ev)
                elid = f"ev_file:{ev_sha[:16]}"
                prev_e = graph.get_nodes_by_logical_id(elid)
                if prev_e and prev_e[-1].blob_ref == bref:
                    ev_ids.append(prev_e[-1].id)
                else:
                    epay = {"kind": "evidence_file", "project": project, "file_name": val, "raw_sha256": ev_sha, "bytes": len(raw_ev)}
                    ev_ids.append(graph.add_node(logical_id=elid, media_type="application/octet-stream", blob_ref=bref, payload=epay, tags=("evidence", "evidence_file")).id)
        existing = graph.get_nodes_by_logical_id(rec_lid)
        latest = existing[-1] if existing else None
        if latest is not None and latest.attrs.get("record_fp") == fp and bool((latest.payload or {}).get("untrusted_data", False)) == is_ext:
            rec_node, reused = latest, True
            version = int(latest.attrs.get("record_version") or 1)
        else:
            version = (int(latest.attrs.get("record_version") or 1) + 1) if latest is not None else 1
            payload: dict[str, Any] = {"kind": kind, "project": project, "text": text, "statement": text, "status": status}
            tags: list[str] = [kind, "recorded", f"project:{project}"]
            if is_ext:
                payload.update(uri=source_url, untrusted_data=True, external_status="EXTERNAL_CLAIM", external_assumptions=list(asm_clean))
                tags.append("external_link")
            else:
                payload["assumptions"] = list(asm_clean)
            raw_b = (json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
            attrs: dict[str, Any] = {"record_fp": fp, "record_version": version}
            if latest is not None:
                attrs["previous_node_id"] = latest.id
            rec_node = graph.add_node(logical_id=rec_lid, payload=payload, raw_bytes=raw_b, tags=tuple(dict.fromkeys(tags)), attrs=attrs)
            reused = False
            if latest is not None:
                _add_edge_once(graph, rec_node.id, latest.id, "derived_from", role="revision")
        edges_wired = 0
        asm_dedup = list(dict.fromkeys(asm_ids))
        ev_dedup = list(dict.fromkeys(ev_ids))
        for aid in asm_dedup:
            if _add_edge_once(graph, rec_node.id, aid, "used", role="assumption"):
                edges_wired += 1
        for eid in ev_dedup:
            if _add_edge_once(graph, rec_node.id, eid, "derived_from", role="evidence"):
                edges_wired += 1
        ref_ids: list[str] = []
        assess_ids: list[str] = []
        if not is_ext:
            for r_nid, r_lid in refutes_items:
                if (resolved_r := _resolve_target(r_nid, r_lid, "refutes")) is None or resolved_r == rec_node.id:
                    continue
                ref_ids.append(resolved_r)
                if _add_edge_once(graph, rec_node.id, resolved_r, "derived_from", role="refutes"):
                    edges_wired += 1
                alid = f"assess:refute:{rec_node.id[:12]}:{resolved_r[:12]}"
                prev_as = graph.get_nodes_by_logical_id(alid)
                if prev_as:
                    a_nd = prev_as[-1]
                else:
                    apay = {
                        "kind": "assessment", "outcome": "REJECT", "basis": "DETERMINISTIC",
                        "assumptions_reviewed": bool(asm_dedup), "project": project,
                        "statement": f"Refutes target via {text[:120]}",
                        "target_id": resolved_r, "evidence_node_id": rec_node.id,
                    }
                    a_nd = graph.add_node(logical_id=alid, payload=apay, tags=("assessment", "refutation", f"project:{project}"))
                assess_ids.append(a_nd.id)
                for src_e, dst_e, ekind, erole in (
                    (a_nd.id, resolved_r, "used", "target"),
                    (a_nd.id, rec_node.id, "used", "evidence"),
                    *((a_nd.id, aid, "used", "assumption") for aid in asm_dedup),
                    *((a_nd.id, eid, "used", "evidence") for eid in ev_dedup),
                ):
                    if _add_edge_once(graph, src_e, dst_e, ekind, role=erole):
                        edges_wired += 1
        dep_ids: list[str] = []
        for d_nid, d_lid in depends_on_items:
            if (resolved_d := _resolve_target(d_nid, d_lid, "depends_on")) is None or resolved_d == rec_node.id:
                continue
            dep_ids.append(resolved_d)
            if _add_edge_once(graph, rec_node.id, resolved_d, "used", role="depends_on"):
                edges_wired += 1
        prog_wired = ""
        if programme_ref and not is_ext:
            pnd = graph.get_node(programme_ref)
            if pnd is not None and _is_programme_node(pnd):
                prole = "hard_core" if kind == "hard_core" else "member"
                if _add_edge_once(graph, pnd.id, rec_node.id, "used", role=prole):
                    edges_wired += 1
                prog_wired = f"{pnd.id}:{prole}"
            else:
                skipped_refs.append(f"programme:{programme_ref}")
        if strict_edges:
            if skipped_refs:
                raise ValueError(f"STRICT_EDGES_UNRESOLVED_REFS:{','.join(skipped_refs)}")
            if not root_observation:
                if kind == "claim" and not (asm_dedup or dep_ids):
                    raise ValueError("DIARY_CLAIM_MISSING_CAUSAL_EDGE")
                if kind == "dead_end" and not ref_ids:
                    raise ValueError("DIARY_DEAD_END_MISSING_REFUTES")
    ref_dedup = list(dict.fromkeys(ref_ids))
    tainted_ids: list[str] = []
    if ref_dedup:
        ref_set, excl = set(ref_dedup), {rec_node.id, *assess_ids}
        eff_map = graph.effective_state_map()
        tainted_ids = sorted(nid for nid, (st, tr) in eff_map.items() if st == "TAINTED" and tr in ref_set and nid not in excl)
    return {
        "node": rec_node, "node_id": rec_node.id, "logical_id": rec_lid, "version": version,
        "reused": reused, "assumption_ids": asm_dedup, "evidence_ids": ev_dedup,
        "refutes_ids": ref_dedup, "depends_on_ids": list(dict.fromkeys(dep_ids)),
        "assessment_ids": list(dict.fromkeys(assess_ids)), "programme_edge": prog_wired,
        "edges_wired": edges_wired, "skipped_refs": skipped_refs,
        "tainted_downstream_ids": tainted_ids, "tainted_downstream_count": len(tainted_ids),
    }
