"""Zero-friction bridge from `rds recall` to the original public Obelisk CLI (0-token, stdlib-only).

Always invokes the public `obelisk` CLI (`--search` / `--query` / `--attune`) — never bypasses index
refresh or opens SQLite directly — and resolves Windows `obelisk.CMD` to `[node, obelisk.js]` so
timeouts and stdio behave deterministically.

Exposes both episodic session retrieval (`recall_search`, `recall_recent`, `recall_context`,
`recall_file_history`) and native Obelisk `memories` + `--attune` bridging (`recall_memories`,
`attune_remember`, `attune_forget`, `memory_sync_plan`) so a local Markdown/Obsidian cognitive base
can plug directly into upstream Obelisk without maintaining a second SQLite database.
"""

from __future__ import annotations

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

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))
import obelisk_cli  # noqa: E402
import obelisk_telemetry  # noqa: E402
import rds_fs_util  # noqa: E402
import rds_profile  # noqa: E402
import rds_workspace  # noqa: E402

DEFAULT_TIMEOUT_SEC = 90
DEFAULT_LOCK_RETRY_BACKOFF_S = 0.6
_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u3040-\u30ff\uac00-\ud7af\U00020000-\U0002fa1f]")
_LOCK_ERR_RE = re.compile(r"database\s+is\s+locked|SQLITE_BUSY", re.I)
_PROJECT_COGNITIVE_DOCS = obelisk_cli._PROJECT_COGNITIVE_DOCS
_SKIP_DIR_NAMES = obelisk_cli._SKIP_DIR_NAMES
_SUBCOMMANDS = obelisk_cli._SUBCOMMANDS

discover_cognitive_markdowns = obelisk_cli.discover_cognitive_markdowns
memory_sync_plan = obelisk_cli.memory_sync_plan
recall_failures = obelisk_telemetry.recall_failures
recall_messages = obelisk_telemetry.recall_messages
recall_telemetry = obelisk_telemetry.recall_telemetry
recall_longitudinal = obelisk_telemetry.recall_longitudinal
evaluate_error_budget = obelisk_telemetry.evaluate_error_budget
run_trace = obelisk_telemetry.run_trace
run_compact = obelisk_telemetry.run_compact
inspect_runtime_health = obelisk_telemetry.inspect_runtime_health
_emit_json = obelisk_cli._emit_json
_main_subcommand = obelisk_cli._main_subcommand
main = obelisk_cli.main


def resolve_obelisk_cmd() -> list[str] | None:
    """Resolve the public `obelisk` executable (unwrapping Windows `.cmd` shims to `[node, obelisk.js]`)."""
    return rds_fs_util.resolve_node_cli(
        "obelisk",
        ("node_modules/@obelisk-apps/cli/dist/cli/src/obelisk.js",),
        fallback_name=False,
    )


def _extract_json(stdout: str) -> Any | None:
    """Extract the final valid JSON object/array from stdout, tolerating leading/trailing warning lines."""
    text = (stdout or "").strip()
    if not text:
        return None
    dec = json.JSONDecoder()
    pos = 0
    last_val: Any | None = None
    n = len(text)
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


def _json_error_text(parsed: Any) -> str | None:
    if isinstance(parsed, dict) and isinstance(parsed.get("error"), str) and parsed["error"].strip():
        return parsed["error"].strip()[:240]
    return None


def _is_lock_error(text: str | None) -> bool:
    return bool(text and _LOCK_ERR_RE.search(text))


def _path_variants(project_path: str | None) -> list[str]:
    if not project_path or not project_path.strip():
        return []
    raw_in = project_path.strip()
    bases: list[str] = []
    for cand_base in (os.path.abspath(os.path.expanduser(raw_in)), str(Path(raw_in).expanduser().resolve())):
        if cand_base and cand_base not in bases:
            bases.append(cand_base)
    out: list[str] = []
    for base in bases:
        fwd = base.replace("\\", "/")
        bwd = base.replace("/", "\\")
        for cand in (base, fwd, bwd, base.rstrip("\\/"), fwd.rstrip("/"), bwd.rstrip("\\")):
            if cand and cand not in out:
                out.append(cand)
    return out


def _norm_path_key(path_str: str) -> str:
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
    """Validate an upstream Obelisk `remember()` summary (non-empty, <=600 chars, pure English / zero CJK)."""
    s = (summary or "").strip()
    if not s:
        return "summary must be a non-empty English retrieval summary"
    if len(s) > 600:
        return f"summary is {len(s)} chars (keep <=600 chars for compact FTS5 retrieval)"
    if _CJK_RE.search(s):
        return (
            "upstream Obelisk remember() rejects CJK text in summary; "
            "write a concise English retrieval summary and put Chinese/ID terms in anchors"
        )
    return None


def _run_obelisk_cli(
    args: list[str],
    *,
    timeout: int = DEFAULT_TIMEOUT_SEC,
    runner=subprocess.run,
    retry_on_lock: bool = True,
    retry_backoff_s: float = DEFAULT_LOCK_RETRY_BACKOFF_S,
) -> dict[str, Any]:
    """Execute public `obelisk` CLI args, parse JSON, surface JSON errors, and optionally retry once on transient DB lock."""
    cmd_base = resolve_obelisk_cmd()
    if not cmd_base:
        return {
            "available": False, "ok": False, "locked": False, "elapsed_s": 0.0,
            "parsed": None, "error": "obelisk CLI not installed (install via: npm install -g @obelisk-apps/cli)",
        }
    cmd = [*cmd_base, *args]
    t0 = time.time()
    attempts = 2 if retry_on_lock else 1
    last_err = ""
    last_locked = False
    for attempt in range(attempts):
        try:
            proc = runner(
                cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=max(5, int(timeout)), check=False,
            )
        except subprocess.TimeoutExpired:
            return {
                "available": True, "ok": False, "locked": False, "elapsed_s": round(time.time() - t0, 2),
                "parsed": None, "error": f"obelisk timed out after {timeout}s (index refresh may be running on a large DB)",
            }
        except OSError as exc:
            return {
                "available": True, "ok": False, "locked": False, "elapsed_s": round(time.time() - t0, 2),
                "parsed": None, "error": str(exc),
            }
        parsed = _extract_json(proc.stdout)
        jerr = _json_error_text(parsed)
        combined_diag = "\n".join(x for x in (jerr or "", proc.stderr or "", proc.stdout or "") if x)
        err_tail = (jerr or (proc.stderr or "").strip() or (proc.stdout or "").strip() or f"exit {proc.returncode}")
        if proc.returncode == 0 and jerr is None and parsed is not None:
            return {
                "available": True, "ok": True, "locked": False, "elapsed_s": round(time.time() - t0, 2),
                "parsed": parsed, "error": None,
            }
        last_err = err_tail[:240]
        last_locked = _is_lock_error(combined_diag)
        if last_locked and attempt + 1 < attempts:
            if retry_backoff_s > 0:
                time.sleep(retry_backoff_s)
            continue
        break
    return {
        "available": True, "ok": False, "locked": last_locked, "elapsed_s": round(time.time() - t0, 2),
        "parsed": None, "error": last_err,
    }


def _run_obelisk_script(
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
    """Run a temporary `.mjs` script via `obelisk --query` or `obelisk --attune`, always cleaning up temp files."""
    if resolve_obelisk_cmd() is None:
        return {
            "available": False, "ok": False, "locked": False, "elapsed_s": 0.0,
            "parsed": None, "error": "obelisk CLI not installed (install via: npm install -g @obelisk-apps/cli)",
        }
    pfx = "oba_rds_" if flag == "--attune" else "obq_rds_"
    qdir = Path(tempfile.mkdtemp(prefix=f"{pfx}{uuid.uuid4().hex[:8]}_"))
    qfile = qdir / f"{stem}.mjs"
    qfile.write_text(js_src, encoding="utf-8")
    cli_args: list[str] = [flag, str(qfile)]
    if no_refresh:
        cli_args.append("--no-refresh")
    if local_only:
        cli_args.append("--local")
    try:
        return _run_obelisk_cli(
            cli_args,
            timeout=timeout,
            runner=runner,
            retry_on_lock=retry_on_lock,
            retry_backoff_s=retry_backoff_s,
        )
    finally:
        shutil.rmtree(qdir, ignore_errors=True)


def _normalize_search_hits(raw: Any, limit: int) -> list[dict[str, Any]]:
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
        snippet = str(
            row.get("snippet") or msg.get("text") or row.get("text")
            or row.get("content") or row.get("summary") or ""
        ).strip()
        items.append({
            "session_id": str(
                row.get("session_id") or row.get("sessionId")
                or sess.get("id") or row.get("id") or ""
            ),
            "title": str(
                row.get("title") or row.get("session_title")
                or sess.get("title") or ""
            )[:90],
            "uuid": str(row.get("uuid") or row.get("message_uuid") or msg.get("uuid") or ""),
            "timestamp": str(
                row.get("timestamp") or msg.get("timestamp")
                or row.get("ended_at") or sess.get("started_at")
                or row.get("created_at") or ""
            ),
            "source": str(row.get("source") or msg.get("source") or sess.get("source") or ""),
            "is_invoking": bool(row.get("is_invoking", msg.get("is_invoking", False))),
            "snippet": snippet[:220],
        })
        if len(items) >= limit:
            break
    return items


def _normalize_memory_rows(rows: Any, limit: int) -> list[dict[str, Any]]:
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
            "id": str(row.get("id") or ""),
            "path": p_str,
            "exists": exists,
            "summary": str(row.get("summary") or "").strip(),
            "anchors": _parse_anchors(row.get("anchors")),
            "project": str(row.get("project") or ""),
            "session_id": str(row.get("session_id") or ""),
            "message_start": str(row.get("message_start") or ""),
            "message_end": str(row.get("message_end") or ""),
            "created_at": str(row.get("created_at") or ""),
            "rank": row.get("rank"),
        }
        if "content" in row:
            entry["content"] = row.get("content")
        if "content_truncated" in row or "contentTruncated" in row:
            entry["content_truncated"] = bool(row.get("content_truncated", row.get("contentTruncated", False)))
        out.append(entry)
        if len(out) >= limit:
            break
    return out


def recall_search(
    query: str,
    *,
    project_path: str | None = None,
    limit: int = 5,
    snippet_tokens: int = 32,
    context_limit: int = 1,
    after: str | None = None,
    before: str | None = None,
    source: str | None = None,
    global_scope: bool = False,
    no_refresh: bool = False,
    local_only: bool = False,
    timeout: int = DEFAULT_TIMEOUT_SEC,
    runner=subprocess.run,
    retry_backoff_s: float = DEFAULT_LOCK_RETRY_BACKOFF_S,
) -> dict[str, Any]:
    """Run a bounded project-scoped search via `obelisk --search`, with automatic CJK `SQL INSTR()` fallback."""
    nonce = f"obq-rds-{uuid.uuid4().hex[:10]}"
    lim = max(1, int(limit))
    args: list[str] = [
        "--search", query,
        "--limit", str(lim),
        "--snippet-tokens", str(max(8, int(snippet_tokens))),
        "--context-limit", str(max(0, min(6, int(context_limit)))),
        "--nonce", nonce,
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
    run = _run_obelisk_cli(args, timeout=timeout, runner=runner, retry_on_lock=True, retry_backoff_s=retry_backoff_s)
    if not run["ok"]:
        return {
            "available": run["available"], "ok": False, "locked": run["locked"], "elapsed_s": run["elapsed_s"],
            "query": query, "project_path": project_path, "count": 0, "hits": [], "error": run["error"],
        }
    hits = _normalize_search_hits(run["parsed"], lim)
    fallback_mode: str | None = None
    if not hits and _CJK_RE.search(query or ""):
        fb = obelisk_telemetry.cjk_instr_fallback(
            query, project_path=project_path, limit=lim, after=after, before=before, source=source,
            global_scope=global_scope, no_refresh=True, local_only=local_only,
            timeout=timeout, runner=runner, retry_backoff_s=retry_backoff_s,
        )
        if fb.get("ok"):
            hits = _normalize_search_hits(fb.get("parsed"), lim)
            if hits:
                fallback_mode = "sql_instr"
    out: dict[str, Any] = {
        "available": True, "ok": True, "locked": False, "elapsed_s": run["elapsed_s"],
        "query": query, "project_path": None if global_scope else project_path,
        "count": len(hits), "hits": hits, "error": None,
    }
    if fallback_mode:
        out["fallback"] = fallback_mode
    return out


def recall_recent(
    *,
    project_path: str | None = None,
    limit: int = 5,
    source: str | None = None,
    global_scope: bool = False,
    no_refresh: bool = False,
    local_only: bool = False,
    timeout: int = DEFAULT_TIMEOUT_SEC,
    runner=subprocess.run,
    retry_backoff_s: float = DEFAULT_LOCK_RETRY_BACKOFF_S,
) -> dict[str, Any]:
    """Return recent project sessions & approved memories via the public `obelisk --query` CLI."""
    variants = [] if global_scope else _path_variants(project_path)
    low_variants = [v.lower() for v in variants]
    lim = max(1, min(20, int(limit)))
    src_tok = (source or "").strip() or None
    js_src = (
        f"const lowPaths = {json.dumps(low_variants, ensure_ascii=False)};\n"
        f"const src = {json.dumps(src_tok, ensure_ascii=False)};\n"
        f"const lim = {lim};\n"
        "const conds = []; const qArgs = [];\n"
        "if (lowPaths.length) { conds.push('LOWER(project_path) IN (' + lowPaths.map(() => '?').join(',') + ')'); qArgs.push(...lowPaths); }\n"
        "if (src) { conds.push('source = ?'); qArgs.push(src); }\n"
        "const whereSql = conds.length ? (' WHERE ' + conds.join(' AND ')) : '';\n"
        "const rows = sql('SELECT id, title, project, project_path, source, ended_at, message_count FROM sessions' + whereSql + "
        "' ORDER BY ended_at DESC, id DESC LIMIT ?', ...qArgs, lim);\n"
        "let mems = [];\n"
        "if (typeof memories === 'function') {\n"
        "  if (!lowPaths.length) { mems = memories(5); }\n"
        "  else if (rows.length && rows[0].project) { mems = memories({ project: rows[0].project, limit: 5 }); }\n"
        "}\n"
        "return { sessions: rows, memories: Array.isArray(mems) ? mems.slice(0, 5) : [] };\n"
    )
    run = _run_obelisk_script(
        "--query", js_src, stem="recall_recent", timeout=timeout, runner=runner,
        retry_on_lock=True, retry_backoff_s=retry_backoff_s, no_refresh=no_refresh, local_only=local_only,
    )
    parsed = run["parsed"]
    if not run["ok"] or not isinstance(parsed, dict):
        return {
            "available": run["available"], "ok": False, "locked": run["locked"], "elapsed_s": run["elapsed_s"],
            "project_path": project_path, "sessions": [], "memories": [],
            "error": run["error"] or "unexpected non-object response from obelisk --query",
        }
    return {
        "available": True, "ok": True, "locked": False, "elapsed_s": run["elapsed_s"],
        "project_path": None if global_scope else project_path,
        "sessions": parsed.get("sessions") or [],
        "memories": parsed.get("memories") or [],
        "error": None,
    }


def recall_memories(
    query: str = "",
    *,
    project: str | None = None,
    project_path: str | None = None,
    session_id: str | None = None,
    after: str | None = None,
    before: str | None = None,
    limit: int = 20,
    include_content: bool = False,
    global_scope: bool = False,
    no_refresh: bool = False,
    local_only: bool = False,
    timeout: int = DEFAULT_TIMEOUT_SEC,
    runner=subprocess.run,
    retry_backoff_s: float = DEFAULT_LOCK_RETRY_BACKOFF_S,
) -> dict[str, Any]:
    """Query active markdown memories registered in upstream Obelisk (`memories(opts)` via `--query`)."""
    lim = max(1, min(500, int(limit)))
    q_clean = (query or "").strip()
    cjk_warn = (
        "query contains CJK characters; upstream Obelisk memories_fts indexes English summary/path — translate to concise English terms if recall is empty"
        if _CJK_RE.search(q_clean)
        else None
    )
    variants = [] if (global_scope or project) else _path_variants(project_path)
    low_variants = [v.lower() for v in variants]
    basename_hint = Path(project_path).name if (not global_scope and not project and project_path) else ""
    spec = {
        "query": q_clean or None,
        "project": (project or "").strip() or None,
        "sessionId": (session_id or "").strip() or None,
        "after": (after or "").strip() or None,
        "before": (before or "").strip() or None,
        "includeContent": bool(include_content),
        "limit": lim,
        "lowPaths": low_variants,
        "scoped": bool(not global_scope and (project or project_path)),
        "basename": basename_hint,
    }
    js_src = (
        f"const spec = {json.dumps(spec, ensure_ascii=False)};\n"
        "if (typeof memories !== 'function') return { error: 'memories() helper unavailable in this obelisk runtime' };\n"
        "let proj = spec.project;\n"
        "if (!proj && spec.lowPaths.length) {\n"
        "  const found = sql('SELECT project FROM sessions WHERE LOWER(project_path) IN (' + "
        "spec.lowPaths.map(() => '?').join(',') + ') AND project IS NOT NULL ORDER BY ended_at DESC LIMIT 1', ...spec.lowPaths);\n"
        "  if (found && found.length && found[0].project) proj = found[0].project;\n"
        "}\n"
        "if (!proj && spec.scoped && spec.basename) proj = '%' + spec.basename + '%';\n"
        "if (spec.scoped && !proj) return { project: null, memories: [] };\n"
        "const opts = { limit: spec.limit };\n"
        "if (spec.query) opts.query = spec.query;\n"
        "if (proj) opts.project = proj;\n"
        "if (spec.sessionId) opts.sessionId = spec.sessionId;\n"
        "if (spec.after) opts.after = spec.after;\n"
        "if (spec.before) opts.before = spec.before;\n"
        "if (spec.includeContent) opts.includeContent = true;\n"
        "const rows = memories(opts);\n"
        "return { project: proj || null, memories: Array.isArray(rows) ? rows : [] };\n"
    )
    run = _run_obelisk_script(
        "--query", js_src, stem="recall_memories", timeout=timeout, runner=runner,
        retry_on_lock=True, retry_backoff_s=retry_backoff_s, no_refresh=no_refresh, local_only=local_only,
    )
    parsed = run["parsed"]
    if not run["ok"] or not isinstance(parsed, dict):
        return {
            "available": run["available"], "ok": False, "locked": run["locked"], "elapsed_s": run["elapsed_s"],
            "query": q_clean, "project": project, "count": 0, "memories": [],
            "cjk_query_warning": cjk_warn, "error": run["error"] or "unexpected non-object response from obelisk --query",
        }
    mems = _normalize_memory_rows(parsed.get("memories"), lim)
    return {
        "available": True, "ok": True, "locked": False, "elapsed_s": run["elapsed_s"],
        "query": q_clean, "project": parsed.get("project"), "count": len(mems),
        "memories": mems, "cjk_query_warning": cjk_warn, "error": None,
    }


def _attune_result(
    action: str,
    *,
    available: bool,
    ok: bool,
    dry_run: bool,
    applied: bool,
    record: dict[str, Any] | None = None,
    result: dict[str, Any] | None = None,
    error: str | None = None,
) -> dict[str, Any]:
    return {"available": available, "ok": ok, "dry_run": dry_run, "applied": applied, "action": action, "record": record, "result": result, "error": error}


def _run_attune(action: str, helper_fn: str, record: dict[str, Any], *, apply: bool, timeout: int, runner) -> dict[str, Any]:
    if not apply:
        return _attune_result(action, available=resolve_obelisk_cmd() is not None, ok=True, dry_run=True, applied=False, record=record)
    js_src = (
        f"const rec = {json.dumps(record, ensure_ascii=False)};\n"
        f"if (typeof {helper_fn} !== 'function') return {{ error: '{helper_fn}() helper unavailable in obelisk --attune' }};\n"
        f"return {helper_fn}(rec);\n"
    )
    run = _run_obelisk_script("--attune", js_src, stem=f"attune_{action}", timeout=timeout, runner=runner, retry_on_lock=False)
    if not run["ok"] or not isinstance(run["parsed"], dict):
        return _attune_result(
            action, available=run["available"], ok=False, dry_run=False, applied=False,
            record=record, error=run["error"] or "unexpected response from obelisk --attune",
        )
    return _attune_result(action, available=True, ok=True, dry_run=False, applied=True, record=record, result=run["parsed"])


def attune_remember(
    path: str | Path, *, summary: str, project: str | None = None, session_id: str | None = None,
    message_start: str | None = None, message_end: str | None = None, anchors: list[str] | None = None,
    apply: bool = False, timeout: int = DEFAULT_TIMEOUT_SEC, runner=subprocess.run,
) -> dict[str, Any]:
    """Register an existing local Markdown file in upstream Obelisk via `--attune` (dry-run preview unless `apply=True`)."""
    avail = resolve_obelisk_cmd() is not None
    try:
        resolved = Path(path).expanduser().resolve()
    except OSError as exc:
        return _attune_result("remember", available=avail, ok=False, dry_run=not apply, applied=False, error=f"invalid path: {exc}")
    if not resolved.is_file():
        return _attune_result(
            "remember", available=avail, ok=False, dry_run=not apply, applied=False,
            error=f"memory target must be an existing regular file: {resolved}",
        )
    sum_err = validate_memory_summary(summary)
    if sum_err:
        return _attune_result("remember", available=avail, ok=False, dry_run=not apply, applied=False, error=sum_err)
    record: dict[str, Any] = {"path": str(resolved), "summary": summary.strip()}
    norm_anchors = _parse_anchors(anchors)
    if norm_anchors:
        record["anchors"] = norm_anchors
    for key, val in (("project", project), ("session_id", session_id), ("message_start", message_start), ("message_end", message_end)):
        if val and val.strip():
            record[key] = val.strip()
    return _run_attune("remember", "remember", record, apply=apply, timeout=timeout, runner=runner)


def attune_forget(
    memory_id: str, *, reason: str, apply: bool = False, timeout: int = DEFAULT_TIMEOUT_SEC, runner=subprocess.run,
) -> dict[str, Any]:
    """Soft-archive a registered Obelisk memory via `--attune` without deleting the Markdown file (dry-run unless `apply=True`)."""
    avail = resolve_obelisk_cmd() is not None
    mid, rsn = (memory_id or "").strip(), (reason or "").strip()
    if not mid:
        return _attune_result("forget", available=avail, ok=False, dry_run=not apply, applied=False, error="memory_id is required")
    if not rsn:
        return _attune_result("forget", available=avail, ok=False, dry_run=not apply, applied=False, error="reason is required for forget()")
    return _run_attune("forget", "forget", {"id": mid, "reason": rsn}, apply=apply, timeout=timeout, runner=runner)


def recall_context(
    msg_uuid: str, *, include_inactive: bool = False, raw_offset: int | None = None,
    raw_limit: int = 10000, no_refresh: bool = False, local_only: bool = False,
    timeout: int = DEFAULT_TIMEOUT_SEC, runner=subprocess.run,
    retry_backoff_s: float = DEFAULT_LOCK_RETRY_BACKOFF_S,
) -> dict[str, Any]:
    """Fetch causal parent-chain context (and optional paginated raw JSONL) for one Obelisk message UUID."""
    uid = (msg_uuid or "").strip()
    if not uid:
        return {"available": resolve_obelisk_cmd() is not None, "ok": False, "uuid": "", "found": False, "error": "uuid is required"}
    spec = {
        "uuid": uid,
        "includeInactive": bool(include_inactive),
        "rawOffset": None if raw_offset is None else max(0, int(raw_offset)),
        "rawLimit": max(200, min(50000, int(raw_limit))),
    }
    js_src = (
        f"const spec = {json.dumps(spec, ensure_ascii=False)};\n"
        "if (typeof context !== 'function') return { error: 'context() helper unavailable in this obelisk runtime' };\n"
        "const ctx = context(spec.uuid, { includeInactive: spec.includeInactive });\n"
        "const rawOut = (spec.rawOffset !== null && typeof raw === 'function') "
        "? raw(spec.uuid, { offset: spec.rawOffset, limit: spec.rawLimit, includeInactive: spec.includeInactive }) : null;\n"
        "return { found: Boolean(ctx), context: ctx || null, raw: rawOut };\n"
    )
    run = _run_obelisk_script(
        "--query", js_src, stem="recall_context", timeout=timeout, runner=runner,
        retry_on_lock=True, retry_backoff_s=retry_backoff_s, no_refresh=no_refresh, local_only=local_only,
    )
    parsed = run["parsed"]
    if not run["ok"] or not isinstance(parsed, dict):
        return {
            "available": run["available"], "ok": False, "locked": run["locked"], "elapsed_s": run["elapsed_s"],
            "uuid": uid, "found": False, "context": None, "raw": None,
            "error": run["error"] or "unexpected non-object response from obelisk --query",
        }
    return {
        "available": True, "ok": True, "locked": False, "elapsed_s": run["elapsed_s"],
        "uuid": uid, "found": bool(parsed.get("found")), "context": parsed.get("context"),
        "raw": parsed.get("raw"), "error": None,
    }


def recall_file_history(
    file_path: str | Path, *, after: str | None = None, before: str | None = None,
    limit: int = 30, include_inactive: bool = False, no_refresh: bool = False,
    local_only: bool = False, timeout: int = DEFAULT_TIMEOUT_SEC,
    runner=subprocess.run, retry_backoff_s: float = DEFAULT_LOCK_RETRY_BACKOFF_S,
) -> dict[str, Any]:
    """Retrieve Obelisk tool-call history touching a file (`fileHistory()` via `--query`, trying OS/POSIX path variants)."""
    variants = _path_variants(str(file_path))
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
        "if (typeof fileHistory !== 'function') return { error: 'fileHistory() helper unavailable in this obelisk runtime' };\n"
        "const seen = new Set(); const merged = []; let matched = spec.variants[0];\n"
        "for (const cand of spec.variants) {\n"
        "  const got = fileHistory(cand, spec.opts);\n"
        "  if (!Array.isArray(got) || !got.length) continue;\n"
        "  if (!merged.length) matched = cand;\n"
        "  for (const ev of got) {\n"
        "    const tc = (ev && ev.toolCall) || {};\n"
        "    const k = String(tc.id || '') + '|' + String(tc.message_uuid || '') + '|' + String(ev.timestamp || '');\n"
        "    if (seen.has(k)) continue; seen.add(k); merged.push(ev);\n"
        "  }\n"
        "}\n"
        "merged.sort((a, b) => String((a && a.timestamp) || '').localeCompare(String((b && b.timestamp) || '')));\n"
        "return { matched_path: matched, events: merged.slice(-spec.opts.limit) };\n"
    )
    run = _run_obelisk_script(
        "--query", js_src, stem="recall_file_history", timeout=timeout, runner=runner,
        retry_on_lock=True, retry_backoff_s=retry_backoff_s, no_refresh=no_refresh, local_only=local_only,
    )
    parsed = run["parsed"]
    if not run["ok"] or not isinstance(parsed, dict):
        return {
            "available": run["available"], "ok": False, "locked": run["locked"], "elapsed_s": run["elapsed_s"],
            "file_path": variants[0], "count": 0, "events": [],
            "error": run["error"] or "unexpected non-object response from obelisk --query",
        }
    events: list[dict[str, Any]] = []
    for ev in (parsed.get("events") or [])[:lim]:
        if not isinstance(ev, dict):
            continue
        tc = ev.get("toolCall") if isinstance(ev.get("toolCall"), dict) else {}
        sess = ev.get("session") if isinstance(ev.get("session"), dict) else {}
        events.append({
            "timestamp": str(ev.get("timestamp") or ""), "tool_name": str(tc.get("name") or ""),
            "message_uuid": str(tc.get("message_uuid") or ""), "session_id": str(sess.get("id") or ""),
            "session_title": str(sess.get("title") or "")[:90], "project": str(sess.get("project") or ""),
            "visibility": str(ev.get("visibility") or ""), "input_preview": str(tc.get("input_json") or "")[:180],
        })
    return {
        "available": True, "ok": True, "locked": False, "elapsed_s": run["elapsed_s"],
        "file_path": str(parsed.get("matched_path") or variants[0]),
        "count": len(events), "events": events, "error": None,
    }


if __name__ == "__main__":
    raise SystemExit(main())
