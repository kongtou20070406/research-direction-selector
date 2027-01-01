"""Public Obelisk 1.0 CLI bridge (`--search` / `--query` / `--attune`, 0-token, stdlib-only).

Never bypasses index rules or opens SQLite directly; unwraps Windows `.cmd` shims to `[node, obelisk.js]`
via `rds.kernel.fs.resolve_node_cli`. Keeps `max_module_scc == 1` (`telemetry -> obelisk -> kernel`).
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from rds.kernel import fs as _fs  # noqa: E402
from rds.kernel import profile as _profile  # noqa: E402

DEFAULT_TIMEOUT_SEC = 90
DEFAULT_LOCK_RETRY_BACKOFF_S = 0.6
CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u3040-\u30ff\uac00-\ud7af\U00020000-\U0002fa1f]")
_LOCK_ERR_RE = re.compile(r"database\s+is\s+locked|SQLITE_BUSY", re.I)
PROJECT_COGNITIVE_DOCS = ("GOAL.md", "BELIEFS.md", "NOTEBOOK.md", "DECISIONS.md", "STATUS.md", "TASTE.md")
SKIP_DIR_NAMES = frozenset({
    ".git", ".obsidian", ".trash", ".rds", ".gate_backup", ".gate_cache",
    "_数据", "_data", "node_modules", "__pycache__",
})


def resolve_obelisk_cmd() -> list[str] | None:
    """Resolve the public `obelisk` CLI (unwrapping Windows `.cmd` shims to `[node, obelisk.js]`)."""
    return _fs.resolve_node_cli(
        "obelisk",
        ("node_modules/@obelisk-apps/cli/dist/cli/src/obelisk.js",),
        fallback_name=False,
    )


def extract_json(stdout: str) -> Any | None:
    """Extract the final valid JSON object/array from stdout, tolerating warning lines."""
    text = (stdout or "").strip()
    if not text:
        return None
    dec = json.JSONDecoder()
    pos, last_val, n = 0, None, len(text)
    while pos < n:
        m = re.search(r"[\{\[]", text[pos:])
        if not m:
            break
        start = pos + m.start()
        try:
            val, end = dec.raw_decode(text, start)
            if isinstance(val, (dict, list)):
                last_val = val
            pos = end
        except ValueError:
            pos = start + 1
    return last_val


_extract_json = extract_json


def _json_error_text(parsed: Any) -> str | None:
    if isinstance(parsed, dict) and isinstance(parsed.get("error"), str) and parsed["error"].strip():
        return parsed["error"].strip()[:240]
    return None


def _is_lock_error(text: str | None) -> bool:
    return bool(text and _LOCK_ERR_RE.search(text))


def path_variants(project_path: str | None) -> list[str]:
    if not project_path or not project_path.strip():
        return []
    raw_in = project_path.strip()
    bases: list[str] = []
    for cand_base in (os.path.abspath(os.path.expanduser(raw_in)), str(Path(raw_in).expanduser().resolve())):
        if cand_base and cand_base not in bases:
            bases.append(cand_base)
    out: list[str] = []
    for base in bases:
        fwd, bwd = base.replace("\\", "/"), base.replace("/", "\\")
        for cand in (base, fwd, bwd, base.rstrip("\\/"), fwd.rstrip("/"), bwd.rstrip("\\")):
            if cand and cand not in out:
                out.append(cand)
    return out


def norm_path_key(path_str: str) -> str:
    raw = (path_str or "").strip()
    if not raw:
        return ""
    try:
        resolved = str(Path(raw).expanduser().resolve())
    except OSError:
        resolved = raw
    return os.path.normcase(os.path.normpath(resolved))


def _parse_anchors(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if x is not None and str(x).strip()]
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return []
        try:
            dec = json.loads(s)
            if isinstance(dec, list):
                return [str(x).strip() for x in dec if x is not None and str(x).strip()]
        except ValueError:
            pass
        return [x.strip() for x in s.split(",") if x.strip()]
    return [str(raw).strip()] if str(raw).strip() else []


def validate_memory_summary(summary: str) -> str | None:
    """Validate an upstream Obelisk `remember()` summary (non-empty, <=600 chars, zero CJK)."""
    s = (summary or "").strip()
    if not s:
        return "summary must be a non-empty English retrieval summary"
    if len(s) > 600:
        return f"summary is {len(s)} chars (keep <=600 chars for compact FTS5 retrieval)"
    if CJK_RE.search(s):
        return "upstream Obelisk remember() rejects CJK text in summary; use English summary and put CJK terms in anchors"
    return None


def run_obelisk_cli(
    args: list[str],
    *,
    timeout: int = DEFAULT_TIMEOUT_SEC,
    runner=subprocess.run,
    retry_on_lock: bool = True,
    retry_backoff_s: float = DEFAULT_LOCK_RETRY_BACKOFF_S,
) -> dict[str, Any]:
    """Execute public `obelisk` CLI args, parse JSON, and retry once on transient SQLite lock."""
    cmd_base = resolve_obelisk_cmd()
    if not cmd_base:
        return {
            "available": False, "ok": False, "locked": False, "elapsed_s": 0.0,
            "parsed": None, "error": "obelisk CLI not installed",
        }
    cmd = [*cmd_base, *args]
    t0 = time.time()
    attempts = 2 if retry_on_lock else 1
    last_err, last_locked = "", False
    for attempt in range(attempts):
        try:
            proc = runner(
                cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=max(5, int(timeout)), check=False,
            )
        except subprocess.TimeoutExpired:
            return {
                "available": True, "ok": False, "locked": False, "elapsed_s": round(time.time() - t0, 2),
                "parsed": None, "error": f"obelisk timed out after {timeout}s",
            }
        except OSError as exc:
            return {
                "available": True, "ok": False, "locked": False, "elapsed_s": round(time.time() - t0, 2),
                "parsed": None, "error": str(exc),
            }
        parsed = extract_json(proc.stdout)
        jerr = _json_error_text(parsed)
        combined = "\n".join(x for x in (jerr or "", proc.stderr or "", proc.stdout or "") if x)
        if proc.returncode == 0 and jerr is None and parsed is not None:
            return {"available": True, "ok": True, "locked": False, "elapsed_s": round(time.time() - t0, 2), "parsed": parsed, "error": None}
        last_err = (jerr or (proc.stderr or "").strip() or (proc.stdout or "").strip() or f"exit {proc.returncode}")[:240]
        last_locked = _is_lock_error(combined)
        if last_locked and attempt + 1 < attempts and retry_backoff_s > 0:
            time.sleep(retry_backoff_s)
            continue
        if not (last_locked and attempt + 1 < attempts):
            break
    return {"available": True, "ok": False, "locked": last_locked, "elapsed_s": round(time.time() - t0, 2), "parsed": None, "error": last_err}


def run_obelisk_script(
    flag: str,
    js_src: str,
    *,
    stem: str = "query",
    timeout: int = DEFAULT_TIMEOUT_SEC,
    runner=subprocess.run,
    retry_on_lock: bool = True,
    retry_backoff_s: float = DEFAULT_LOCK_RETRY_BACKOFF_S,
    no_refresh: bool = False,
    local_only: bool = False,
) -> dict[str, Any]:
    """Run a temporary `.mjs` script via `obelisk --query` or `--attune`, always cleaning temp files."""
    if resolve_obelisk_cmd() is None:
        return {"available": False, "ok": False, "locked": False, "elapsed_s": 0.0, "parsed": None, "error": "obelisk CLI not installed"}
    pfx = "oba_rds_" if flag == "--attune" else "obq_rds_"
    qdir = Path(tempfile.mkdtemp(prefix=f"{pfx}{uuid.uuid4().hex[:8]}_"))
    qfile = qdir / f"{stem}.mjs"
    qfile.write_text(js_src, encoding="utf-8")
    cli_args = [flag, str(qfile), *(["--no-refresh"] if no_refresh else []), *(["--local"] if local_only else [])]
    try:
        return run_obelisk_cli(cli_args, timeout=timeout, runner=runner, retry_on_lock=retry_on_lock, retry_backoff_s=retry_backoff_s)
    finally:
        shutil.rmtree(qdir, ignore_errors=True)


def normalize_search_hits(raw: Any, limit: int) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    if isinstance(raw, list):
        candidates = raw
    elif isinstance(raw, dict):
        candidates = raw.get("hits") or raw.get("results") or raw.get("matches") or raw.get("sessions") or []
    else:
        candidates = []
    if not isinstance(candidates, list):
        return []
    for row in candidates:
        if not isinstance(row, dict):
            continue
        msg = row.get("message") if isinstance(row.get("message"), dict) else {}
        sess = row.get("session") if isinstance(row.get("session"), dict) else {}
        snippet = str(row.get("snippet") or msg.get("text") or row.get("text") or row.get("content") or row.get("summary") or "").strip()
        items.append({
            "session_id": str(row.get("session_id") or row.get("sessionId") or sess.get("id") or row.get("id") or ""),
            "title": str(row.get("title") or row.get("session_title") or sess.get("title") or "")[:90],
            "uuid": str(row.get("uuid") or row.get("message_uuid") or msg.get("uuid") or ""),
            "timestamp": str(row.get("timestamp") or msg.get("timestamp") or row.get("ended_at") or sess.get("started_at") or row.get("created_at") or ""),
            "source": str(row.get("source") or msg.get("source") or sess.get("source") or ""),
            "is_invoking": bool(row.get("is_invoking", msg.get("is_invoking", False))),
            "snippet": snippet[:220],
        })
        if len(items) >= limit:
            break
    return items


def normalize_memory_rows(rows: Any, limit: int) -> list[dict[str, Any]]:
    if not isinstance(rows, list):
        return []
    out: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        p_str = str(row.get("path") or "").strip()
        exists = False
        if p_str:
            try:
                exists = Path(p_str).is_file()
            except OSError:
                exists = False
        entry: dict[str, Any] = {
            "id": str(row.get("id") or ""), "path": p_str, "exists": exists,
            "summary": str(row.get("summary") or "").strip(), "anchors": _parse_anchors(row.get("anchors")),
            "project": str(row.get("project") or ""), "session_id": str(row.get("session_id") or ""),
            "message_start": str(row.get("message_start") or ""), "message_end": str(row.get("message_end") or ""),
            "created_at": str(row.get("created_at") or ""), "rank": row.get("rank"),
        }
        if "content" in row:
            entry["content"] = row.get("content")
        if "content_truncated" in row or "contentTruncated" in row:
            entry["content_truncated"] = bool(row.get("content_truncated", row.get("contentTruncated", False)))
        out.append(entry)
        if len(out) >= limit:
            break
    return out


def cjk_instr_fallback(
    query: str,
    *,
    project_path: str | None = None,
    limit: int = 5,
    after: str | None = None,
    before: str | None = None,
    source: str | None = None,
    global_scope: bool = False,
    no_refresh: bool = True,
    local_only: bool = False,
    timeout: int = DEFAULT_TIMEOUT_SEC,
    runner=subprocess.run,
    retry_backoff_s: float = DEFAULT_LOCK_RETRY_BACKOFF_S,
) -> dict[str, Any]:
    """Bounded SQL `INSTR()` fallback for unsegmented CJK terms missed by SQLite FTS5 (`unicode61`)."""
    terms = [t.strip() for t in (query or "").split() if t.strip()][:6]
    if not terms:
        return {"ok": False, "hits": [], "error": "empty query"}
    low_paths = [] if global_scope else [v.lower() for v in path_variants(project_path)]
    spec = {
        "terms": terms, "lowPaths": low_paths, "scoped": bool(not global_scope and project_path),
        "after": (after or "").strip() or None, "before": (before or "").strip() or None,
        "source": (source or "").strip() or None, "limit": max(1, min(50, int(limit))),
    }
    js_src = (
        f"const spec = {json.dumps(spec, ensure_ascii=False)};\n"
        "if (spec.scoped && !spec.lowPaths.length) return { hits: [] };\n"
        "const conds = [\"m.visibility = 'visible'\", \"m.text IS NOT NULL\", "
        "\"INSTR(m.text, '<!-- magpie:begin') = 0\", \"INSTR(m.text, '<SYSTEM_MESSAGE>') = 0\"];\n"
        "const args = [];\n"
        "if (spec.lowPaths.length) { conds.push('LOWER(s.project_path) IN (' + spec.lowPaths.map(() => '?').join(',') + ')'); args.push(...spec.lowPaths); }\n"
        "if (spec.source) { conds.push('m.source = ?'); args.push(spec.source); }\n"
        "if (spec.after) { conds.push('m.timestamp >= ?'); args.push(spec.after); }\n"
        "if (spec.before) { conds.push('m.timestamp <= ?'); args.push(spec.before); }\n"
        "for (const t of spec.terms) { conds.push('INSTR(m.text, ?) > 0'); args.push(t); }\n"
        "args.push(spec.limit);\n"
        "const rows = sql('SELECT m.session_id, s.title, m.uuid, m.timestamp, m.source, m.role, ' + "
        "'substr(m.text, max(1, INSTR(m.text, ?) - 40), 220) AS snippet ' + "
        "'FROM messages m JOIN sessions s ON s.id = m.session_id WHERE ' + conds.join(' AND ') + "
        "' ORDER BY m.timestamp DESC LIMIT ?', spec.terms[0], ...args);\n"
        "return { hits: Array.isArray(rows) ? rows : [] };\n"
    )
    return run_obelisk_script(
        "--query", js_src, stem="cjk_instr_fallback", timeout=timeout, runner=runner,
        retry_on_lock=True, retry_backoff_s=retry_backoff_s, no_refresh=no_refresh, local_only=local_only,
    )


def recall_search(
    query: str, *, project_path: str | None = None, limit: int = 5, snippet_tokens: int = 32,
    context_limit: int = 1, after: str | None = None, before: str | None = None, source: str | None = None,
    global_scope: bool = False, no_refresh: bool = False, local_only: bool = False,
    timeout: int = DEFAULT_TIMEOUT_SEC, runner=subprocess.run, retry_backoff_s: float = DEFAULT_LOCK_RETRY_BACKOFF_S,
) -> dict[str, Any]:
    """Bounded project-scoped search via `obelisk --search` with automatic CJK SQL `INSTR()` fallback."""
    lim = max(1, int(limit))
    args = [
        "--search", query, "--limit", str(lim),
        "--snippet-tokens", str(max(8, int(snippet_tokens))),
        "--context-limit", str(max(0, min(6, int(context_limit)))),
        "--nonce", f"obq-rds-{uuid.uuid4().hex[:10]}",
    ]
    if no_refresh:
        args.append("--no-refresh")
    if local_only:
        args.append("--local")
    if not global_scope and project_path:
        args.extend(["--project-path", str(Path(project_path).resolve())])
    if after:
        args.extend(["--after", after])
    if before:
        args.extend(["--before", before])
    if source:
        args.extend(["--source", source])
    run = run_obelisk_cli(args, timeout=timeout, runner=runner, retry_on_lock=True, retry_backoff_s=retry_backoff_s)
    if not run["ok"]:
        return {"available": run["available"], "ok": False, "locked": run["locked"], "elapsed_s": run["elapsed_s"], "query": query, "project_path": project_path, "count": 0, "hits": [], "error": run["error"]}
    hits = normalize_search_hits(run["parsed"], lim)
    fallback_mode: str | None = None
    if not hits and CJK_RE.search(query or ""):
        fb = cjk_instr_fallback(query, project_path=project_path, limit=lim, after=after, before=before, source=source, global_scope=global_scope, no_refresh=True, local_only=local_only, timeout=timeout, runner=runner, retry_backoff_s=retry_backoff_s)
        if fb.get("ok"):
            hits = normalize_search_hits(fb.get("parsed"), lim)
            if hits:
                fallback_mode = "sql_instr"
    out: dict[str, Any] = {"available": True, "ok": True, "locked": False, "elapsed_s": run["elapsed_s"], "query": query, "project_path": None if global_scope else project_path, "count": len(hits), "hits": hits, "error": None}
    if fallback_mode:
        out["fallback"] = fallback_mode
    return out


def recall_recent(
    *, project_path: str | None = None, limit: int = 5, source: str | None = None,
    global_scope: bool = False, no_refresh: bool = False, local_only: bool = False,
    timeout: int = DEFAULT_TIMEOUT_SEC, runner=subprocess.run, retry_backoff_s: float = DEFAULT_LOCK_RETRY_BACKOFF_S,
) -> dict[str, Any]:
    low_variants = [] if global_scope else [v.lower() for v in path_variants(project_path)]
    lim = max(1, min(20, int(limit)))
    src_tok = (source or "").strip() or None
    js_src = (
        f"const lowPaths = {json.dumps(low_variants, ensure_ascii=False)};\n"
        f"const src = {json.dumps(src_tok, ensure_ascii=False)};\nconst lim = {lim};\n"
        "const conds = []; const qArgs = [];\n"
        "if (lowPaths.length) { conds.push('LOWER(project_path) IN (' + lowPaths.map(() => '?').join(',') + ')'); qArgs.push(...lowPaths); }\n"
        "if (src) { conds.push('source = ?'); qArgs.push(src); }\n"
        "const whereSql = conds.length ? (' WHERE ' + conds.join(' AND ')) : '';\n"
        "const rows = sql('SELECT id, title, project, project_path, source, ended_at, message_count FROM sessions' + whereSql + ' ORDER BY ended_at DESC, id DESC LIMIT ?', ...qArgs, lim);\n"
        "let mems = [];\n"
        "if (typeof memories === 'function') { mems = !lowPaths.length ? memories(5) : (rows.length && rows[0].project ? memories({ project: rows[0].project, limit: 5 }) : []); }\n"
        "return { sessions: rows, memories: Array.isArray(mems) ? mems.slice(0, 5) : [] };\n"
    )
    run = run_obelisk_script("--query", js_src, stem="recall_recent", timeout=timeout, runner=runner, retry_on_lock=True, retry_backoff_s=retry_backoff_s, no_refresh=no_refresh, local_only=local_only)
    parsed = run["parsed"]
    if not run["ok"] or not isinstance(parsed, dict):
        return {"available": run["available"], "ok": False, "locked": run["locked"], "elapsed_s": run["elapsed_s"], "project_path": project_path, "sessions": [], "memories": [], "error": run["error"] or "unexpected response"}
    return {"available": True, "ok": True, "locked": False, "elapsed_s": run["elapsed_s"], "project_path": None if global_scope else project_path, "sessions": parsed.get("sessions") or [], "memories": parsed.get("memories") or [], "error": None}


def recall_memories(
    query: str = "", *, project: str | None = None, project_path: str | None = None,
    session_id: str | None = None, after: str | None = None, before: str | None = None,
    limit: int = 20, include_content: bool = False, global_scope: bool = False,
    no_refresh: bool = False, local_only: bool = False, timeout: int = DEFAULT_TIMEOUT_SEC,
    runner=subprocess.run, retry_backoff_s: float = DEFAULT_LOCK_RETRY_BACKOFF_S,
) -> dict[str, Any]:
    lim = max(1, min(500, int(limit)))
    q_clean = (query or "").strip()
    cjk_warn = "query contains CJK; Obelisk memories_fts indexes English summary/path" if CJK_RE.search(q_clean) else None
    low_variants = [] if (global_scope or project) else [v.lower() for v in path_variants(project_path)]
    spec = {
        "query": q_clean or None, "project": (project or "").strip() or None, "sessionId": (session_id or "").strip() or None,
        "after": (after or "").strip() or None, "before": (before or "").strip() or None, "includeContent": bool(include_content),
        "limit": lim, "lowPaths": low_variants, "scoped": bool(not global_scope and (project or project_path)),
        "basename": Path(project_path).name if (not global_scope and not project and project_path) else "",
    }
    js_src = (
        f"const spec = {json.dumps(spec, ensure_ascii=False)};\n"
        "if (typeof memories !== 'function') return { error: 'memories() unavailable' };\n"
        "let proj = spec.project;\n"
        "if (!proj && spec.lowPaths.length) { const f = sql('SELECT project FROM sessions WHERE LOWER(project_path) IN (' + spec.lowPaths.map(() => '?').join(',') + ') AND project IS NOT NULL ORDER BY ended_at DESC LIMIT 1', ...spec.lowPaths); if (f && f.length && f[0].project) proj = f[0].project; }\n"
        "if (!proj && spec.scoped && spec.basename) proj = '%' + spec.basename + '%';\n"
        "if (spec.scoped && !proj) return { project: null, memories: [] };\n"
        "const opts = { limit: spec.limit };\n"
        "if (spec.query) opts.query = spec.query; if (proj) opts.project = proj; if (spec.sessionId) opts.sessionId = spec.sessionId;\n"
        "if (spec.after) opts.after = spec.after; if (spec.before) opts.before = spec.before; if (spec.includeContent) opts.includeContent = true;\n"
        "const rows = memories(opts);\nreturn { project: proj || null, memories: Array.isArray(rows) ? rows : [] };\n"
    )
    run = run_obelisk_script("--query", js_src, stem="recall_memories", timeout=timeout, runner=runner, retry_on_lock=True, retry_backoff_s=retry_backoff_s, no_refresh=no_refresh, local_only=local_only)
    parsed = run["parsed"]
    if not run["ok"] or not isinstance(parsed, dict):
        return {"available": run["available"], "ok": False, "locked": run["locked"], "elapsed_s": run["elapsed_s"], "query": q_clean, "project": project, "count": 0, "memories": [], "cjk_query_warning": cjk_warn, "error": run["error"] or "unexpected response"}
    mems = normalize_memory_rows(parsed.get("memories"), lim)
    return {"available": True, "ok": True, "locked": False, "elapsed_s": run["elapsed_s"], "query": q_clean, "project": parsed.get("project"), "count": len(mems), "memories": mems, "cjk_query_warning": cjk_warn, "error": None}


def _attune_result(action: str, *, available: bool, ok: bool, dry_run: bool, applied: bool, record: dict[str, Any] | None = None, result: dict[str, Any] | None = None, error: str | None = None) -> dict[str, Any]:
    return {"available": available, "ok": ok, "dry_run": dry_run, "applied": applied, "action": action, "record": record, "result": result, "error": error}


def _run_attune(action: str, helper_fn: str, record: dict[str, Any], *, apply: bool, timeout: int, runner) -> dict[str, Any]:
    if not apply:
        return _attune_result(action, available=resolve_obelisk_cmd() is not None, ok=True, dry_run=True, applied=False, record=record)
    js_src = f"const rec = {json.dumps(record, ensure_ascii=False)};\nif (typeof {helper_fn} !== 'function') return {{ error: '{helper_fn}() unavailable' }};\nreturn {helper_fn}(rec);\n"
    run = run_obelisk_script("--attune", js_src, stem=f"attune_{action}", timeout=timeout, runner=runner, retry_on_lock=False)
    if not run["ok"] or not isinstance(run["parsed"], dict):
        return _attune_result(action, available=run["available"], ok=False, dry_run=False, applied=False, record=record, error=run["error"] or "unexpected response")
    return _attune_result(action, available=True, ok=True, dry_run=False, applied=True, record=record, result=run["parsed"])


def attune_remember(
    path: str | Path, *, summary: str, project: str | None = None, session_id: str | None = None,
    message_start: str | None = None, message_end: str | None = None, anchors: list[str] | None = None,
    apply: bool = False, timeout: int = DEFAULT_TIMEOUT_SEC, runner=subprocess.run,
) -> dict[str, Any]:
    avail = resolve_obelisk_cmd() is not None
    try:
        resolved = Path(path).expanduser().resolve()
    except OSError as exc:
        return _attune_result("remember", available=avail, ok=False, dry_run=not apply, applied=False, error=f"invalid path: {exc}")
    if not resolved.is_file():
        return _attune_result("remember", available=avail, ok=False, dry_run=not apply, applied=False, error=f"path must be an existing regular file: {resolved}")
    if sum_err := validate_memory_summary(summary):
        return _attune_result("remember", available=avail, ok=False, dry_run=not apply, applied=False, error=sum_err)
    record: dict[str, Any] = {"path": str(resolved), "summary": summary.strip()}
    if norm_anchors := _parse_anchors(anchors):
        record["anchors"] = norm_anchors
    for key, val in (("project", project), ("session_id", session_id), ("message_start", message_start), ("message_end", message_end)):
        if val and val.strip():
            record[key] = val.strip()
    return _run_attune("remember", "remember", record, apply=apply, timeout=timeout, runner=runner)


def attune_forget(memory_id: str, *, reason: str, apply: bool = False, timeout: int = DEFAULT_TIMEOUT_SEC, runner=subprocess.run) -> dict[str, Any]:
    avail = resolve_obelisk_cmd() is not None
    mid, rsn = (memory_id or "").strip(), (reason or "").strip()
    if not mid:
        return _attune_result("forget", available=avail, ok=False, dry_run=not apply, applied=False, error="memory_id is required")
    if not rsn:
        return _attune_result("forget", available=avail, ok=False, dry_run=not apply, applied=False, error="reason is required")
    return _run_attune("forget", "forget", {"id": mid, "reason": rsn}, apply=apply, timeout=timeout, runner=runner)


def recall_context(
    msg_uuid: str, *, include_inactive: bool = False, raw_offset: int | None = None,
    raw_limit: int = 10000, no_refresh: bool = False, local_only: bool = False,
    timeout: int = DEFAULT_TIMEOUT_SEC, runner=subprocess.run, retry_backoff_s: float = DEFAULT_LOCK_RETRY_BACKOFF_S,
) -> dict[str, Any]:
    uid = (msg_uuid or "").strip()
    if not uid:
        return {"available": resolve_obelisk_cmd() is not None, "ok": False, "uuid": "", "found": False, "error": "uuid is required"}
    spec = {"uuid": uid, "includeInactive": bool(include_inactive), "rawOffset": None if raw_offset is None else max(0, int(raw_offset)), "rawLimit": max(200, min(50000, int(raw_limit)))}
    js_src = (
        f"const spec = {json.dumps(spec, ensure_ascii=False)};\n"
        "if (typeof context !== 'function') return { error: 'context() unavailable' };\n"
        "const ctx = context(spec.uuid, { includeInactive: spec.includeInactive });\n"
        "const rawOut = (spec.rawOffset !== null && typeof raw === 'function') ? raw(spec.uuid, { offset: spec.rawOffset, limit: spec.rawLimit, includeInactive: spec.includeInactive }) : null;\n"
        "return { found: Boolean(ctx), context: ctx || null, raw: rawOut };\n"
    )
    run = run_obelisk_script("--query", js_src, stem="recall_context", timeout=timeout, runner=runner, retry_on_lock=True, retry_backoff_s=retry_backoff_s, no_refresh=no_refresh, local_only=local_only)
    parsed = run["parsed"]
    if not run["ok"] or not isinstance(parsed, dict):
        return {"available": run["available"], "ok": False, "locked": run["locked"], "elapsed_s": run["elapsed_s"], "uuid": uid, "found": False, "context": None, "raw": None, "error": run["error"] or "unexpected response"}
    return {"available": True, "ok": True, "locked": False, "elapsed_s": run["elapsed_s"], "uuid": uid, "found": bool(parsed.get("found")), "context": parsed.get("context"), "raw": parsed.get("raw"), "error": None}


def recall_file_history(
    file_path: str | Path, *, after: str | None = None, before: str | None = None,
    limit: int = 30, include_inactive: bool = False, no_refresh: bool = False,
    local_only: bool = False, timeout: int = DEFAULT_TIMEOUT_SEC,
    runner=subprocess.run, retry_backoff_s: float = DEFAULT_LOCK_RETRY_BACKOFF_S,
) -> dict[str, Any]:
    variants = path_variants(str(file_path))
    if not variants:
        return {"available": resolve_obelisk_cmd() is not None, "ok": False, "file_path": "", "count": 0, "events": [], "error": "file_path is required"}
    lim = max(1, min(200, int(limit)))
    opts: dict[str, Any] = {"limit": lim, "includeInactive": bool(include_inactive)}
    if after and after.strip():
        opts["after"] = after.strip()
    if before and before.strip():
        opts["before"] = before.strip()
    js_src = (
        f"const spec = {json.dumps({'variants': variants, 'opts': opts}, ensure_ascii=False)};\n"
        "if (typeof fileHistory !== 'function') return { error: 'fileHistory() unavailable' };\n"
        "const seen = new Set(); const merged = []; let matched = spec.variants[0];\n"
        "for (const cand of spec.variants) { const got = fileHistory(cand, spec.opts); if (!Array.isArray(got) || !got.length) continue; if (!merged.length) matched = cand; for (const ev of got) { const tc = (ev && ev.toolCall) || {}; const k = String(tc.id || '') + '|' + String(tc.message_uuid || '') + '|' + String(ev.timestamp || ''); if (seen.has(k)) continue; seen.add(k); merged.push(ev); } }\n"
        "merged.sort((a, b) => String((a && a.timestamp) || '').localeCompare(String((b && b.timestamp) || '')));\n"
        "return { matched_path: matched, events: merged.slice(-spec.opts.limit) };\n"
    )
    run = run_obelisk_script("--query", js_src, stem="recall_file_history", timeout=timeout, runner=runner, retry_on_lock=True, retry_backoff_s=retry_backoff_s, no_refresh=no_refresh, local_only=local_only)
    parsed = run["parsed"]
    if not run["ok"] or not isinstance(parsed, dict):
        return {"available": run["available"], "ok": False, "locked": run["locked"], "elapsed_s": run["elapsed_s"], "file_path": variants[0], "count": 0, "events": [], "error": run["error"] or "unexpected response"}
    events = [
        {
            "timestamp": str(ev.get("timestamp") or ""),
            "tool_name": str(((ev.get("toolCall") if isinstance(ev.get("toolCall"), dict) else {}) or {}).get("name") or ""),
            "message_uuid": str(((ev.get("toolCall") if isinstance(ev.get("toolCall"), dict) else {}) or {}).get("message_uuid") or ""),
            "session_id": str(((ev.get("session") if isinstance(ev.get("session"), dict) else {}) or {}).get("id") or ""),
            "session_title": str(((ev.get("session") if isinstance(ev.get("session"), dict) else {}) or {}).get("title") or "")[:90],
            "project": str(((ev.get("session") if isinstance(ev.get("session"), dict) else {}) or {}).get("project") or ""),
            "visibility": str(ev.get("visibility") or ""),
            "input_preview": str(((ev.get("toolCall") if isinstance(ev.get("toolCall"), dict) else {}) or {}).get("input_json") or "")[:180],
        }
        for ev in (parsed.get("events") or [])[:lim] if isinstance(ev, dict)
    ]
    return {"available": True, "ok": True, "locked": False, "elapsed_s": run["elapsed_s"], "file_path": str(parsed.get("matched_path") or variants[0]), "count": len(events), "events": events, "error": None}


def discover_cognitive_markdowns(
    *, project_root: Path | None = None, vault_root: Path | None = None,
    include_project: bool = True, include_vault: bool = True, max_candidates: int = 120,
) -> tuple[list[dict[str, Any]], int]:
    """Discover curated local cognitive Markdown files (project doctrine + Vault doctrine/notes)."""
    cands: list[dict[str, Any]] = []
    seen: set[str] = set()
    cap, truncated = max(1, int(max_candidates)), 0

    def _add(p: Path, category: str, anchors: list[str]) -> None:
        nonlocal truncated
        if not p.is_file():
            return
        try:
            rp = p.resolve()
        except OSError:
            return
        key = norm_path_key(str(rp))
        if key in seen:
            return
        seen.add(key)
        if len(cands) >= cap:
            truncated += 1
            return
        st = rp.stat()
        cands.append({
            "path": str(rp), "category": category, "size_bytes": st.st_size,
            "mtime": _dt.datetime.fromtimestamp(st.st_mtime, tz=_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "suggested_anchors": anchors,
        })

    if include_project and project_root and project_root.is_dir():
        for fn in PROJECT_COGNITIVE_DOCS:
            _add(project_root / fn, "project_doc", [project_root.name, Path(fn).stem.lower()])
    if include_vault and vault_root and vault_root.is_dir():
        for md in sorted(vault_root.glob("*.md")):
            _add(md, "vault_index", ["vault", md.stem])
        for sub in sorted(vault_root.iterdir()):
            if not sub.is_dir() or sub.name in SKIP_DIR_NAMES or sub.name.startswith("."):
                continue
            low = sub.name.lower()
            is_doc = sub.name.startswith("01-") or low in {"doctrine", "program", "知识库", "knowledge", "理论与知识"}
            is_sec = sub.name.startswith("02-") or "成果库" in sub.name or low in {"references", "notes", "projects", "项目", "论文", "外部参考与反前沿"}
            if not (is_doc or is_sec):
                continue
            cat = "vault_doctrine" if is_doc else "vault_note"
            for md in sorted(sub.rglob("*.md")):
                if any(part in SKIP_DIR_NAMES or part.startswith(".") for part in md.relative_to(vault_root).parts[:-1]):
                    continue
                _add(md, cat, ["vault", sub.name, md.stem])
    return cands, truncated


def memory_sync_plan(
    *, project_root: Path | None = None, vault_root: Path | None = None, profile: dict[str, Any] | None = None,
    include_project: bool = True, include_vault: bool = True, max_candidates: int = 120,
    no_refresh: bool = False, local_only: bool = False, timeout: int = DEFAULT_TIMEOUT_SEC,
    runner=subprocess.run, retry_backoff_s: float = DEFAULT_LOCK_RETRY_BACKOFF_S,
) -> dict[str, Any]:
    """Read-only reconciliation between local cognitive Markdown files and Obelisk `memories`."""
    prof = profile if isinstance(profile, dict) else _profile.load_profile()
    eff_vault = vault_root
    if eff_vault is None and include_vault and isinstance(prof.get("vault"), str) and prof["vault"].strip():
        cand_v = Path(prof["vault"].strip()).expanduser()
        if cand_v.is_dir():
            eff_vault = cand_v
    cands, truncated = discover_cognitive_markdowns(
        project_root=project_root, vault_root=eff_vault,
        include_project=include_project, include_vault=include_vault, max_candidates=max_candidates,
    )
    sync_js = (
        "const totalRow = sql('SELECT COUNT(*) AS n FROM memories WHERE deleted_at IS NULL');\n"
        "const total = (totalRow && totalRow.length && Number(totalRow[0].n)) || 0;\n"
        "const rows = sql('SELECT id, path, summary, anchors, project, session_id, message_start, message_end, created_at FROM memories WHERE deleted_at IS NULL ORDER BY created_at DESC LIMIT 5000');\n"
        "return { total_active: total, memories: Array.isArray(rows) ? rows : [] };\n"
    )
    mem_run = run_obelisk_script("--query", sync_js, stem="sync_plan_memories", timeout=timeout, runner=runner, retry_on_lock=True, retry_backoff_s=retry_backoff_s, no_refresh=no_refresh, local_only=local_only)
    parsed_mem = mem_run["parsed"] if isinstance(mem_run["parsed"], dict) else {}
    ob_ok = bool(mem_run["ok"] and isinstance(mem_run["parsed"], dict))
    mem_rows = normalize_memory_rows(parsed_mem.get("memories"), 5000) if ob_ok else []
    total_active = int(parsed_mem.get("total_active", len(mem_rows))) if ob_ok else 0
    active_by_key: dict[str, dict[str, Any]] = {}
    stale_memories: list[dict[str, Any]] = []
    if ob_ok:
        for m in mem_rows:
            k = norm_path_key(m.get("path") or "")
            if k:
                active_by_key.setdefault(k, m)
            if not m.get("exists"):
                stale_memories.append({"id": m["id"], "path": m["path"], "project": m["project"], "summary": m["summary"]})
    synced, unregistered = [], []
    for c in cands:
        hit = active_by_key.get(norm_path_key(c["path"]))
        if hit:
            synced.append({"path": c["path"], "category": c["category"], "memory_id": hit["id"], "summary": hit["summary"], "anchors": hit["anchors"], "created_at": hit["created_at"]})
        else:
            unregistered.append(c)
    return {
        "schema": "rds.obelisk_memory_sync_plan.v1", "read_only": True,
        "ok": True if (ob_ok or not mem_run.get("available")) else False,
        "obelisk_available": bool(mem_run.get("available")), "obelisk_ok": ob_ok,
        "memory_coverage_complete": bool(ob_ok and len(mem_rows) >= total_active),
        "project_root": str(project_root.resolve()) if (project_root and project_root.is_dir()) else None,
        "vault_root": str(eff_vault.resolve()) if (eff_vault and eff_vault.is_dir()) else None,
        "counts": {
            "candidates": len(cands), "truncated_candidates": truncated,
            "active_obelisk_memories": total_active, "fetched_obelisk_memories": len(mem_rows),
            "synced": len(synced), "unregistered": len(unregistered), "stale_memories": len(stale_memories),
        },
        "synced": synced, "unregistered": unregistered, "stale_memories": stale_memories,
        "error": None if ob_ok else mem_run.get("error"),
    }
