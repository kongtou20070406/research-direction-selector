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

import argparse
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

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))
import rds_profile  # noqa: E402
import rds_workspace  # noqa: E402

DEFAULT_TIMEOUT_SEC = 90
DEFAULT_LOCK_RETRY_BACKOFF_S = 0.6
_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u3040-\u30ff\uac00-\ud7af\U00020000-\U0002fa1f]")
_LOCK_ERR_RE = re.compile(r"database\s+is\s+locked|SQLITE_BUSY", re.I)
_PROJECT_COGNITIVE_DOCS = ("GOAL.md", "BELIEFS.md", "NOTEBOOK.md", "DECISIONS.md", "STATUS.md", "TASTE.md")
_SKIP_DIR_NAMES = frozenset({".git", ".obsidian", ".trash", ".rds", ".gate_backup", ".gate_cache", "_数据", "_data", "node_modules", "__pycache__"})
_SUBCOMMANDS = frozenset({"memories", "remember", "forget", "context", "file-history", "sync-plan"})


def resolve_obelisk_cmd() -> list[str] | None:
    """Resolve the public `obelisk` executable (unwrapping Windows `.cmd` shims to `[node, obelisk.js]`)."""
    exe = shutil.which("obelisk")
    if not exe:
        return None
    p = Path(exe)
    if os.name == "nt" and p.suffix.lower() in {"", ".cmd", ".bat"}:
        entry = p.parent / "node_modules/@obelisk-apps/cli/dist/cli/src/obelisk.js"
        if entry.is_file():
            local_node = p.parent / "node.exe"
            node = str(local_node) if local_node.is_file() else (shutil.which("node") or "node")
            return [node, str(entry)]
    return [exe]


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
    try:
        return _run_obelisk_cli(
            [flag, str(qfile)],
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
        out.append({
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
        })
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
    global_scope: bool = False,
    timeout: int = DEFAULT_TIMEOUT_SEC,
    runner=subprocess.run,
    retry_backoff_s: float = DEFAULT_LOCK_RETRY_BACKOFF_S,
) -> dict[str, Any]:
    """Run a bounded project-scoped search via the public `obelisk --search` CLI."""
    nonce = f"obq-rds-{uuid.uuid4().hex[:10]}"
    args = [
        "--search", query,
        "--limit", str(max(1, int(limit))),
        "--snippet-tokens", str(max(8, int(snippet_tokens))),
        "--context-limit", str(max(0, min(6, int(context_limit)))),
        "--nonce", nonce,
    ]
    if not global_scope and project_path:
        args.extend(["--project-path", str(Path(project_path).resolve())])
    if after:
        args.extend(["--after", after])
    run = _run_obelisk_cli(args, timeout=timeout, runner=runner, retry_on_lock=True, retry_backoff_s=retry_backoff_s)
    if not run["ok"]:
        return {
            "available": run["available"], "ok": False, "locked": run["locked"], "elapsed_s": run["elapsed_s"],
            "query": query, "project_path": project_path, "count": 0, "hits": [], "error": run["error"],
        }
    hits = _normalize_search_hits(run["parsed"], max(1, int(limit)))
    return {
        "available": True, "ok": True, "locked": False, "elapsed_s": run["elapsed_s"],
        "query": query, "project_path": None if global_scope else project_path,
        "count": len(hits), "hits": hits, "error": None,
    }


def recall_recent(
    *,
    project_path: str | None = None,
    limit: int = 5,
    global_scope: bool = False,
    timeout: int = DEFAULT_TIMEOUT_SEC,
    runner=subprocess.run,
    retry_backoff_s: float = DEFAULT_LOCK_RETRY_BACKOFF_S,
) -> dict[str, Any]:
    """Return recent project sessions & approved memories via the public `obelisk --query` CLI."""
    variants = [] if global_scope else _path_variants(project_path)
    low_variants = [v.lower() for v in variants]
    lim = max(1, min(20, int(limit)))
    js_src = (
        f"const lowPaths = {json.dumps(low_variants, ensure_ascii=False)};\n"
        f"const lim = {lim};\n"
        "const rows = lowPaths.length\n"
        "  ? sql('SELECT id, title, project, project_path, ended_at, message_count FROM sessions WHERE LOWER(project_path) IN (' + lowPaths.map(() => '?').join(',') + ') ORDER BY ended_at DESC, id DESC LIMIT ?', ...lowPaths, lim)\n"
        "  : sql('SELECT id, title, project, project_path, ended_at, message_count FROM sessions ORDER BY ended_at DESC, id DESC LIMIT ?', lim);\n"
        "let mems = [];\n"
        "if (typeof memories === 'function') {\n"
        "  if (!lowPaths.length) { mems = memories(5); }\n"
        "  else if (rows.length && rows[0].project) { mems = memories({ project: rows[0].project, limit: 5 }); }\n"
        "}\n"
        "return { sessions: rows, memories: Array.isArray(mems) ? mems.slice(0, 5) : [] };\n"
    )
    run = _run_obelisk_script("--query", js_src, stem="recall_recent", timeout=timeout, runner=runner, retry_on_lock=True, retry_backoff_s=retry_backoff_s)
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
    global_scope: bool = False,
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
        "  const found = sql('SELECT project FROM sessions WHERE LOWER(project_path) IN (' + spec.lowPaths.map(() => '?').join(',') + ') AND project IS NOT NULL ORDER BY ended_at DESC LIMIT 1', ...spec.lowPaths);\n"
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
        "const rows = memories(opts);\n"
        "return { project: proj || null, memories: Array.isArray(rows) ? rows : [] };\n"
    )
    run = _run_obelisk_script("--query", js_src, stem="recall_memories", timeout=timeout, runner=runner, retry_on_lock=True, retry_backoff_s=retry_backoff_s)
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
        return _attune_result(action, available=run["available"], ok=False, dry_run=False, applied=False, record=record, error=run["error"] or "unexpected response from obelisk --attune")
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
        return _attune_result("remember", available=avail, ok=False, dry_run=not apply, applied=False, error=f"memory target must be an existing regular file: {resolved}")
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
    raw_limit: int = 10000, timeout: int = DEFAULT_TIMEOUT_SEC, runner=subprocess.run,
    retry_backoff_s: float = DEFAULT_LOCK_RETRY_BACKOFF_S,
) -> dict[str, Any]:
    """Fetch causal parent-chain context (and optional paginated raw JSONL) for one Obelisk message UUID."""
    uid = (msg_uuid or "").strip()
    if not uid:
        return {"available": resolve_obelisk_cmd() is not None, "ok": False, "uuid": "", "found": False, "error": "uuid is required"}
    spec = {"uuid": uid, "includeInactive": bool(include_inactive), "rawOffset": None if raw_offset is None else max(0, int(raw_offset)), "rawLimit": max(200, min(50000, int(raw_limit)))}
    js_src = (
        f"const spec = {json.dumps(spec, ensure_ascii=False)};\n"
        "if (typeof context !== 'function') return { error: 'context() helper unavailable in this obelisk runtime' };\n"
        "const ctx = context(spec.uuid, { includeInactive: spec.includeInactive });\n"
        "const rawOut = (spec.rawOffset !== null && typeof raw === 'function') ? raw(spec.uuid, { offset: spec.rawOffset, limit: spec.rawLimit, includeInactive: spec.includeInactive }) : null;\n"
        "return { found: Boolean(ctx), context: ctx || null, raw: rawOut };\n"
    )
    run = _run_obelisk_script("--query", js_src, stem="recall_context", timeout=timeout, runner=runner, retry_on_lock=True, retry_backoff_s=retry_backoff_s)
    parsed = run["parsed"]
    if not run["ok"] or not isinstance(parsed, dict):
        return {"available": run["available"], "ok": False, "locked": run["locked"], "elapsed_s": run["elapsed_s"], "uuid": uid, "found": False, "context": None, "raw": None, "error": run["error"] or "unexpected non-object response from obelisk --query"}
    return {"available": True, "ok": True, "locked": False, "elapsed_s": run["elapsed_s"], "uuid": uid, "found": bool(parsed.get("found")), "context": parsed.get("context"), "raw": parsed.get("raw"), "error": None}


def recall_file_history(
    file_path: str | Path, *, after: str | None = None, before: str | None = None,
    limit: int = 30, include_inactive: bool = False, timeout: int = DEFAULT_TIMEOUT_SEC,
    runner=subprocess.run, retry_backoff_s: float = DEFAULT_LOCK_RETRY_BACKOFF_S,
) -> dict[str, Any]:
    """Retrieve Obelisk tool-call history touching a file (`fileHistory()` via `--query`, trying OS/POSIX path variants)."""
    variants = _path_variants(str(file_path))
    if not variants:
        return {"available": resolve_obelisk_cmd() is not None, "ok": False, "file_path": "", "count": 0, "events": [], "error": "file_path is required"}
    lim = max(1, min(200, int(limit)))
    opts = {"limit": lim, "includeInactive": bool(include_inactive), **({"after": after.strip()} if after and after.strip() else {}), **({"before": before.strip()} if before and before.strip() else {})}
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
    run = _run_obelisk_script("--query", js_src, stem="recall_file_history", timeout=timeout, runner=runner, retry_on_lock=True, retry_backoff_s=retry_backoff_s)
    parsed = run["parsed"]
    if not run["ok"] or not isinstance(parsed, dict):
        return {"available": run["available"], "ok": False, "locked": run["locked"], "elapsed_s": run["elapsed_s"], "file_path": variants[0], "count": 0, "events": [], "error": run["error"] or "unexpected non-object response from obelisk --query"}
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
    return {"available": True, "ok": True, "locked": False, "elapsed_s": run["elapsed_s"], "file_path": str(parsed.get("matched_path") or variants[0]), "count": len(events), "events": events, "error": None}


def discover_cognitive_markdowns(
    *,
    project_root: Path | None = None,
    vault_root: Path | None = None,
    include_project: bool = True,
    include_vault: bool = True,
    max_candidates: int = 120,
) -> tuple[list[dict[str, Any]], int]:
    """Discover curated local cognitive Markdown files (project doctrine/notebooks + Vault doctrine/maps) without touching raw JSONL."""
    cands: list[dict[str, Any]] = []
    seen: set[str] = set()
    cap = max(1, int(max_candidates))
    truncated = 0

    def _add(p: Path, category: str, anchors: list[str]) -> None:
        nonlocal truncated
        if not p.is_file():
            return
        try:
            rp = p.resolve()
        except OSError:
            return
        key = _norm_path_key(str(rp))
        if key in seen:
            return
        seen.add(key)
        if len(cands) >= cap:
            truncated += 1
            return
        st = rp.stat()
        cands.append({
            "path": str(rp),
            "category": category,
            "size_bytes": st.st_size,
            "mtime": _dt.datetime.fromtimestamp(st.st_mtime, tz=_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "suggested_anchors": anchors,
        })

    if include_project and project_root and project_root.is_dir():
        proj_slug = project_root.name
        for fn in _PROJECT_COGNITIVE_DOCS:
            _add(project_root / fn, "project_doc", [proj_slug, Path(fn).stem.lower()])

    if include_vault and vault_root and vault_root.is_dir():
        # Priority 1: top-level overview/index notes + doctrine folders (01-*) + knowledge map notes
        for md in sorted(vault_root.glob("*.md")):
            _add(md, "vault_index", ["vault", md.stem])
        for sub in sorted(vault_root.iterdir()):
            if not sub.is_dir() or sub.name in _SKIP_DIR_NAMES or sub.name.startswith("."):
                continue
            low = sub.name.lower()
            is_doctrine = sub.name.startswith("01-") or low in {"doctrine", "program", "知识库", "knowledge"}
            is_secondary = sub.name.startswith("02-") or "成果库" in sub.name or low in {"references", "notes", "projects"}
            if not (is_doctrine or is_secondary):
                continue
            cat = "vault_doctrine" if is_doctrine else "vault_note"
            for md in sorted(sub.rglob("*.md")):
                if any(part in _SKIP_DIR_NAMES or part.startswith(".") for part in md.relative_to(vault_root).parts[:-1]):
                    continue
                _add(md, cat, ["vault", sub.name, md.stem])

    return cands, truncated


def memory_sync_plan(
    *,
    project_root: Path | None = None,
    vault_root: Path | None = None,
    profile: dict[str, Any] | None = None,
    include_project: bool = True,
    include_vault: bool = True,
    max_candidates: int = 120,
    timeout: int = DEFAULT_TIMEOUT_SEC,
    runner=subprocess.run,
    retry_backoff_s: float = DEFAULT_LOCK_RETRY_BACKOFF_S,
) -> dict[str, Any]:
    """Read-only reconciliation between local cognitive Markdown files and upstream Obelisk `memories` (zero mutations)."""
    prof = profile if isinstance(profile, dict) else rds_profile.load_profile()
    eff_vault = vault_root
    if eff_vault is None and include_vault:
        v_raw = prof.get("vault")
        if isinstance(v_raw, str) and v_raw.strip():
            cand_v = Path(v_raw.strip()).expanduser()
            if cand_v.is_dir():
                eff_vault = cand_v
    cands, truncated = discover_cognitive_markdowns(
        project_root=project_root,
        vault_root=eff_vault,
        include_project=include_project,
        include_vault=include_vault,
        max_candidates=max_candidates,
    )
    sync_js = (
        "const totalRow = sql('SELECT COUNT(*) AS n FROM memories WHERE deleted_at IS NULL');\n"
        "const total = (totalRow && totalRow.length && Number(totalRow[0].n)) || 0;\n"
        "const rows = sql('SELECT id, path, summary, anchors, project, session_id, message_start, message_end, created_at FROM memories WHERE deleted_at IS NULL ORDER BY created_at DESC LIMIT 5000');\n"
        "return { total_active: total, memories: Array.isArray(rows) ? rows : [] };\n"
    )
    mem_run = _run_obelisk_script("--query", sync_js, stem="sync_plan_memories", timeout=timeout, runner=runner, retry_on_lock=True, retry_backoff_s=retry_backoff_s)
    parsed_mem = mem_run["parsed"] if isinstance(mem_run["parsed"], dict) else {}
    ob_ok = bool(mem_run["ok"] and isinstance(mem_run["parsed"], dict))
    mem_rows = _normalize_memory_rows(parsed_mem.get("memories"), 5000) if ob_ok else []
    total_active = int(parsed_mem.get("total_active", len(mem_rows))) if ob_ok else 0
    coverage_complete = bool(ob_ok and len(mem_rows) >= total_active)
    active_by_key: dict[str, dict[str, Any]] = {}
    stale_memories: list[dict[str, Any]] = []
    if ob_ok:
        for m in mem_rows:
            k = _norm_path_key(m.get("path") or "")
            if k:
                active_by_key[k] = m
            if not m.get("exists"):
                stale_memories.append({
                    "id": m["id"],
                    "path": m["path"],
                    "project": m["project"],
                    "summary": m["summary"],
                })

    synced: list[dict[str, Any]] = []
    unregistered: list[dict[str, Any]] = []
    for c in cands:
        k = _norm_path_key(c["path"])
        hit = active_by_key.get(k)
        if hit:
            synced.append({
                "path": c["path"],
                "category": c["category"],
                "memory_id": hit["id"],
                "summary": hit["summary"],
                "anchors": hit["anchors"],
                "created_at": hit["created_at"],
            })
        else:
            unregistered.append(c)

    return {
        "schema": "rds.obelisk_memory_sync_plan.v1",
        "read_only": True,
        "ok": True if (ob_ok or not mem_run.get("available")) else False,
        "obelisk_available": bool(mem_run.get("available")),
        "obelisk_ok": ob_ok,
        "memory_coverage_complete": coverage_complete,
        "project_root": str(project_root.resolve()) if (project_root and project_root.is_dir()) else None,
        "vault_root": str(eff_vault.resolve()) if (eff_vault and eff_vault.is_dir()) else None,
        "counts": {
            "candidates": len(cands),
            "truncated_candidates": truncated,
            "active_obelisk_memories": total_active,
            "fetched_obelisk_memories": len(mem_rows),
            "synced": len(synced),
            "unregistered": len(unregistered),
            "stale_memories": len(stale_memories),
        },
        "synced": synced,
        "unregistered": unregistered,
        "stale_memories": stale_memories,
        "error": None if ob_ok else mem_run.get("error"),
    }


def _emit_json(payload: dict[str, Any], *, ok_key: str = "ok") -> int:
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if payload.get(ok_key) else 1


def _main_subcommand(sub: str, rest: list[str]) -> int:
    def _mk_parser(prog: str, desc: str) -> argparse.ArgumentParser:
        p = argparse.ArgumentParser(prog=prog, description=desc)
        p.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT_SEC)
        p.add_argument("--ai", "--json", dest="as_json", action="store_true")
        return p

    if sub == "memories":
        ap = _mk_parser("rds recall memories", "Search or list registered Obelisk markdown memories.")
        ap.add_argument("query", nargs="*")
        ap.add_argument("--project", default=None)
        ap.add_argument("--project-dir", type=Path, default=None)
        ap.add_argument("--session-id", default=None)
        ap.add_argument("--after", default=None)
        ap.add_argument("--before", default=None)
        ap.add_argument("--global", dest="global_scope", action="store_true")
        ap.add_argument("--limit", type=int, default=20)
        args = ap.parse_args(rest)
        proj_path = None
        if not args.global_scope and not args.project:
            ws = rds_workspace.discover_workspace(args.project_dir)
            proj_path = str(Path(args.project_dir).resolve()) if args.project_dir else ws["project_root"]
        res = recall_memories(
            " ".join(args.query).strip(), project=args.project, project_path=proj_path, session_id=args.session_id,
            after=args.after, before=args.before, limit=args.limit, global_scope=args.global_scope, timeout=args.timeout,
        )
        if args.as_json:
            return _emit_json(res)
        if not res["ok"]:
            print(f"RDS RECALL MEMORIES :: error: {res.get('error')}", file=sys.stderr)
            return 1
        print(f"RDS RECALL MEMORIES :: query={res['query']!r} project={res['project'] or '*'} count={res['count']} ({res['elapsed_s']}s)")
        if res.get("cjk_query_warning"):
            print(f"  ! {res['cjk_query_warning']}")
        for m in res["memories"]:
            state = "" if m["exists"] else " [MISSING_FILE]"
            anc = f" anchors={m['anchors']}" if m["anchors"] else ""
            print(f"  - [{m['id']}] {m['path']}{state}{anc} :: {m['summary'][:120]}")
        return 0

    if sub == "remember":
        ap = _mk_parser("rds recall remember", "Register a local Markdown file in Obelisk via --attune (dry-run by default).")
        ap.add_argument("path", type=Path)
        ap.add_argument("--summary", required=True)
        ap.add_argument("--anchor", action="append", default=[])
        ap.add_argument("--project", default=None)
        ap.add_argument("--session-id", default=None)
        ap.add_argument("--message-start", default=None)
        ap.add_argument("--message-end", default=None)
        ap.add_argument("--apply", action="store_true")
        args = ap.parse_args(rest)
        res = attune_remember(
            args.path, summary=args.summary, project=args.project, session_id=args.session_id,
            message_start=args.message_start, message_end=args.message_end, anchors=args.anchor, apply=args.apply, timeout=args.timeout,
        )
        if args.as_json:
            return _emit_json(res)
        if not res["ok"]:
            print(f"RDS RECALL REMEMBER :: error: {res.get('error')}", file=sys.stderr)
            return 1
        mode = "APPLIED" if res["applied"] else "DRY_RUN (pass --apply to write)"
        print(f"RDS RECALL REMEMBER [{mode}] :: {res['record']['path']}\n  summary: {res['record']['summary']}")
        if res.get("result"):
            print(f"  obelisk_id: {res['result'].get('id')}")
        return 0

    if sub == "forget":
        ap = _mk_parser("rds recall forget", "Soft-archive an Obelisk memory via --attune (dry-run by default).")
        ap.add_argument("memory_id")
        ap.add_argument("--reason", required=True)
        ap.add_argument("--apply", action="store_true")
        args = ap.parse_args(rest)
        res = attune_forget(args.memory_id, reason=args.reason, apply=args.apply, timeout=args.timeout)
        if args.as_json:
            return _emit_json(res)
        if not res["ok"]:
            print(f"RDS RECALL FORGET :: error: {res.get('error')}", file=sys.stderr)
            return 1
        mode = "APPLIED" if res["applied"] else "DRY_RUN (pass --apply to archive)"
        print(f"RDS RECALL FORGET [{mode}] :: id={res['record']['id']} reason={res['record']['reason']}")
        return 0

    if sub == "context":
        ap = _mk_parser("rds recall context", "Inspect causal parent-chain context for one message UUID.")
        ap.add_argument("uuid")
        ap.add_argument("--include-inactive", action="store_true")
        ap.add_argument("--raw-offset", type=int, default=None)
        ap.add_argument("--raw-limit", type=int, default=10000)
        args = ap.parse_args(rest)
        res = recall_context(args.uuid, include_inactive=args.include_inactive, raw_offset=args.raw_offset, raw_limit=args.raw_limit, timeout=args.timeout)
        if args.as_json:
            return _emit_json(res)
        if not res["ok"]:
            print(f"RDS RECALL CONTEXT :: error: {res.get('error')}", file=sys.stderr)
            return 1
        if not res["found"]:
            print(f"RDS RECALL CONTEXT :: uuid={res['uuid']} not found")
            return 0
        ctx = res["context"] or {}
        msg = ctx.get("message") or {}
        print(f"RDS RECALL CONTEXT :: uuid={res['uuid']} role={msg.get('role')} ancestors={len(ctx.get('parentChain') or [])}\n  text: {str(msg.get('text') or '')[:220]}")
        return 0

    if sub == "file-history":
        ap = _mk_parser("rds recall file-history", "Show Obelisk tool-call history touching a file.")
        ap.add_argument("file_path", type=Path)
        ap.add_argument("--after", default=None)
        ap.add_argument("--before", default=None)
        ap.add_argument("--limit", type=int, default=30)
        ap.add_argument("--include-inactive", action="store_true")
        args = ap.parse_args(rest)
        res = recall_file_history(args.file_path, after=args.after, before=args.before, limit=args.limit, include_inactive=args.include_inactive, timeout=args.timeout)
        if args.as_json:
            return _emit_json(res)
        if not res["ok"]:
            print(f"RDS RECALL FILE-HISTORY :: error: {res.get('error')}", file=sys.stderr)
            return 1
        print(f"RDS RECALL FILE-HISTORY :: {res['file_path']} events={res['count']} ({res['elapsed_s']}s)")
        for ev in res["events"]:
            print(f"  - [{ev['timestamp'][:16]}] {ev['tool_name']} ({ev['session_title'] or ev['session_id'][:12]}): {ev['input_preview']}")
        return 0

    if sub == "sync-plan":
        ap = _mk_parser("rds recall sync-plan", "Read-only reconciliation between local cognitive Markdown files and upstream Obelisk memories.")
        ap.add_argument("--project", type=Path, default=None)
        ap.add_argument("--vault", type=Path, default=None)
        ap.add_argument("--no-project", action="store_true")
        ap.add_argument("--no-vault", action="store_true")
        ap.add_argument("--max-candidates", type=int, default=120)
        args = ap.parse_args(rest)
        proj_root = None
        if not args.no_project:
            ws = rds_workspace.discover_workspace(args.project)
            proj_root = Path(args.project).resolve() if args.project else Path(ws["project_root"])
        res = memory_sync_plan(
            project_root=proj_root, vault_root=args.vault,
            include_project=not args.no_project, include_vault=not args.no_vault,
            max_candidates=args.max_candidates, timeout=args.timeout,
        )
        if args.as_json:
            return _emit_json(res)
        c = res["counts"]
        ob_state = "ok" if res["obelisk_ok"] else ("not_installed" if not res["obelisk_available"] else "error")
        print(f"RDS RECALL SYNC-PLAN [READ_ONLY] :: obelisk={ob_state} candidates={c['candidates']} synced={c['synced']} unregistered={c['unregistered']} stale={c['stale_memories']}")
        if res.get("error"):
            print(f"  ! obelisk_error: {res['error']}", file=sys.stderr)
        if res["obelisk_ok"] and not res.get("memory_coverage_complete", True):
            print(f"  ! partial memory coverage: fetched {c['fetched_obelisk_memories']}/{c['active_obelisk_memories']} active memories", file=sys.stderr)
        for u in res["unregistered"][:10]:
            print(f"  + [unregistered/{u['category']}] {u['path']}")
        for s in res["stale_memories"][:10]:
            print(f"  - [stale/{s['id']}] {s['path']} :: {s['summary'][:90]}")
        return 0 if res["ok"] else 1
    return 2


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv and raw_argv[0] in _SUBCOMMANDS:
        return _main_subcommand(raw_argv[0], raw_argv[1:])
    if raw_argv and raw_argv[0] == "--":
        raw_argv = raw_argv[1:]

    ap = argparse.ArgumentParser(
        description="Bridge to upstream Obelisk CLI: session search/recent plus subcommands: memories | remember | forget | context | file-history | sync-plan."
    )
    ap.add_argument("query", nargs="*", help="Search keywords (omit to list recent project sessions & memories)")
    ap.add_argument("--project", type=Path, default=None, help="Project directory (default: auto-discovered workspace)")
    ap.add_argument("--global", dest="global_scope", action="store_true", help="Search across all indexed projects")
    ap.add_argument("--limit", type=int, default=5, help="Max hits or sessions to return (default: 5)")
    ap.add_argument("--after", default=None, help="Optional ISO timestamp lower bound")
    ap.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT_SEC, help="CLI timeout in seconds")
    ap.add_argument("--ai", "--json", dest="as_json", action="store_true", help="Emit compact machine-readable JSON")
    args = ap.parse_args(raw_argv)

    ws = rds_workspace.discover_workspace(args.project)
    proj_path = str(Path(args.project).resolve()) if args.project else ws["project_root"]
    q_text = " ".join(args.query).strip()
    res = (
        recall_search(q_text, project_path=proj_path, limit=args.limit, after=args.after, global_scope=args.global_scope, timeout=args.timeout)
        if q_text
        else recall_recent(project_path=proj_path, limit=args.limit, global_scope=args.global_scope, timeout=args.timeout)
    )
    if args.as_json:
        return _emit_json(res)
    if not res.get("ok"):
        print(f"RDS RECALL :: error: {res.get('error')}", file=sys.stderr)
        return 1
    if q_text:
        print(f"RDS RECALL :: query={q_text!r} hits={res['count']} ({res.get('elapsed_s')}s)")
        for h in res["hits"]:
            inv = " [self]" if h["is_invoking"] else ""
            print(f"  - [{h['timestamp'][:16]}] {h['title'] or h['session_id'][:12]}{inv}: {h['snippet']}")
    else:
        print(f"RDS RECALL :: recent sessions={len(res['sessions'])} memories={len(res['memories'])} ({res.get('elapsed_s')}s)")
        for s in res["sessions"]:
            print(f"  - [{str(s.get('ended_at') or '')[:16]}] {str(s.get('title') or s.get('id') or '')[:80]} ({s.get('message_count', '?')} msgs)")
        for m in res["memories"]:
            print(f"  * mem: {str(m.get('summary') or m.get('path') or '')[:100]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
