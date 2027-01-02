"""Lean Obelisk CLI bridge (`--search` / `--query`, 0-token, stdlib-only) & error-budget evaluator.

Unwraps Windows `.cmd` shims to `[node, obelisk.js]` via `rds.kernel.fs.resolve_node_cli`.
Keeps `max_module_scc == 1` (`obelisk -> kernel`).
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

from rds.kernel import fs as _fs  # noqa: E402

DEFAULT_TIMEOUT_SEC = 90
DEFAULT_LOCK_RETRY_BACKOFF_S = 0.6
CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u3040-\u30ff\uac00-\ud7af\U00020000-\U0002fa1f]")
_LOCK_ERR_RE = re.compile(r"database\s+is\s+locked|SQLITE_BUSY", re.I)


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
    """Run a temporary `.mjs` script via `obelisk --query`, always cleaning temp files."""
    if resolve_obelisk_cmd() is None:
        return {"available": False, "ok": False, "locked": False, "elapsed_s": 0.0, "parsed": None, "error": "obelisk CLI not installed"}
    qdir = Path(tempfile.mkdtemp(prefix=f"obq_rds_{uuid.uuid4().hex[:8]}_"))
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


def evaluate_error_budget(
    error_buckets: list[dict[str, Any]], *, recurrence_min_sessions: int = 3,
    cascade_sessions: int = 0, cascade_error_share: float = 0.0,
    board_read_to_post_ratio: float | None = None, max_board_ratio_slo: float = 5.0,
) -> dict[str, Any]:
    """Evaluate systemic error-budget SLO breaches across recurring sessions and critical failure classes."""
    min_sess = max(1, int(recurrence_min_sessions))
    systemic, within_budget = [], []
    for b in error_buckets:
        if not isinstance(b, dict):
            continue
        sess_cnt, err_cnt, b_name = int(b.get("sessions") or 0), int(b.get("errors") or b.get("cnt") or 0), str(b.get("bucket") or "unknown")
        entry = {"bucket": b_name, "errors": err_cnt, "sessions": sess_cnt}
        is_crit = b_name.lower() in ("critical", "data_corruption", "false_verified_proof", "unauthorized_mutation") and err_cnt > 0
        if sess_cnt >= min_sess or is_crit:
            systemic.append(entry)
        elif err_cnt > 0:
            within_budget.append(entry)
    slo_alerts: list[str] = []
    if systemic:
        slo_alerts.append(f"SYSTEMIC_ERROR_CLASSES(>={min_sess} sessions): " + ", ".join(f"{x['bucket']}({x['errors']}e/{x['sessions']}s)" for x in systemic[:4]))
    if cascade_sessions > 0 and cascade_error_share >= 0.50:
        slo_alerts.append(f"RETRY_CASCADE_CONCENTRATION: {cascade_sessions} session(s) account for {round(cascade_error_share * 100, 1)}% of tool errors")
    if board_read_to_post_ratio is not None and board_read_to_post_ratio > max_board_ratio_slo:
        slo_alerts.append(f"CONWAY_STAR_BOARD_CHATTER: read_board/post_message={round(board_read_to_post_ratio, 2)} > {max_board_ratio_slo}")
    return {"recurrence_min_sessions": min_sess, "budget_healthy": not systemic and not slo_alerts, "systemic_breaches": systemic, "within_budget_noise": within_budget, "slo_alerts": slo_alerts}
