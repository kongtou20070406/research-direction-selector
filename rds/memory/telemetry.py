"""Obelisk 1.0 telemetry, 3-channel error normalization, Error Budgets, and `rds recall` CLI.

Normalizes all 3 harness error channels (solving `#28` observability split-brain):
1. `tool_error` (`tool_results.is_error = 1`)
2. `codex_shell_exit` (Codex non-zero shell exits / tracebacks logged with `is_error = 0` in message text)
3. `agy_harness_error` (`messages.harness_kind = 'error'`)
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Sequence

sys.dont_write_bytecode = True

from rds.kernel import workspace as _ws  # noqa: E402
from rds.memory import obelisk as _ob  # noqa: E402

cjk_instr_fallback = _ob.cjk_instr_fallback

_UI_CHURN_TOOLS = (
    "read_file", "read", "Read", "edit_file", "edit", "Edit",
    "mcp_agy-fast_fast_apply_edits", "mcp_agy-fast_fast_batch_search",
    "mcp_agy-fast_fast_read_slices", "mcp_agy-fast_fast_quick_outline",
    "search_web", "web_fetch", "todo", "update_goal",
)
_SUBCOMMANDS = frozenset({
    "memories", "remember", "forget", "context", "file-history", "sync-plan",
    "failures", "messages", "telemetry", "longitudinal", "trace", "compact", "health",
})
_CODEX_EXIT_RE = re.compile(
    r"(?:command\s+exited\s+with\s+(?:code|status)\s+[1-9]\d*|exit(?:ed)?\s+(?:code|status)\s*[:=]\s*[1-9]\d*|"
    r"Process exited with status [1-9]\d*|Traceback\s*\(most\s+recent\s+call\s+last\)|"
    r"OutOfMemoryError|unsolved goals|AssertionError:|RuntimeError:|ModuleNotFoundError:)",
    re.I,
)


def classify_error_bucket(text: str) -> str:
    low = (text or "").lower()
    if "timed out" in low or "timeout" in low:
        return "timeout_or_hang"
    if "no such file" in low or "not found" in low or "modulenotfounderror" in low:
        return "missing_file_or_module"
    if ("target" in low and "match" in low) or "modified since read" in low:
        return "edit_target_mismatch"
    if "parsererror" in low or "syntaxerror" in low:
        return "shell_quoting_syntax"
    if "locked" in low or "permission denied" in low:
        return "lock_or_permission"
    if "rate limit" in low or "quota" in low or "429" in low or "503" in low:
        return "quota_or_auth"
    if "out of memory" in low or "outofmemoryerror" in low:
        return "cuda_oom"
    if "unsolved goals" in low:
        return "lean_unsolved_goals"
    return "other_command_exit"


def normalize_error_events(
    tool_failures: Sequence[dict[str, Any]] = (),
    codex_messages: Sequence[dict[str, Any]] = (),
    harness_errors: Sequence[dict[str, Any]] = (),
) -> dict[str, Any]:
    """Normalize all 3 error channels into one deduplicated event list + channel/bucket counts."""
    normalized: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    by_channel = {"tool_error": 0, "codex_shell_exit": 0, "agy_harness_error": 0}

    def _add(channel: str, row: dict[str, Any], preview: str) -> None:
        sid = str(row.get("session_id") or "")
        uid = str(row.get("message_uuid") or row.get("uuid") or "")
        key = (channel, sid, uid or preview[:60])
        if key in seen:
            return
        seen.add(key)
        by_channel[channel] = by_channel.get(channel, 0) + 1
        normalized.append({
            "channel": channel,
            "source": str(row.get("source") or ("codex" if channel == "codex_shell_exit" else "")),
            "session_id": sid,
            "message_uuid": uid,
            "timestamp": str(row.get("timestamp") or ""),
            "bucket": classify_error_bucket(preview),
            "error_preview": preview[:260],
        })

    for r in tool_failures:
        if isinstance(r, dict) and (r.get("is_error", 1) in (1, True, "1")):
            _add("tool_error", r, str(r.get("error_preview") or r.get("content") or ""))
    for r in codex_messages:
        if not isinstance(r, dict):
            continue
        prev = str(r.get("error_preview") or r.get("text") or r.get("content") or "")
        if _CODEX_EXIT_RE.search(prev) or (r.get("exit_code") not in (None, 0, "0")):
            _add("codex_shell_exit", r, prev)
    for r in harness_errors:
        if isinstance(r, dict) and (str(r.get("harness_kind") or "error") == "error" or r.get("error_preview")):
            _add("agy_harness_error", r, str(r.get("error_preview") or r.get("text") or ""))

    normalized.sort(key=lambda e: e["timestamp"], reverse=True)
    return {"total": len(normalized), "by_channel": by_channel, "events": normalized}


def recall_messages(
    *, msg_uuid: str | None = None, around: str | None = None, session_id: str | None = None,
    relation: str = "timeline", before_count: int = 3, after_count: int = 3, role: str | None = None,
    limit: int = 20, include_inactive: bool = False, no_refresh: bool = False, local_only: bool = False,
    timeout: int = 90, runner=subprocess.run, retry_backoff_s: float = 0.6,
) -> dict[str, Any]:
    rel = (relation or "timeline").strip().lower()
    if rel not in ("timeline", "parents"):
        return {"available": _ob.resolve_obelisk_cmd() is not None, "ok": False, "count": 0, "messages": [], "error": f"invalid relation {relation!r}"}
    uid, ar, sid = (msg_uuid or "").strip() or None, (around or "").strip() or None, (session_id or "").strip() or None
    if not (uid or ar or sid):
        return {"available": _ob.resolve_obelisk_cmd() is not None, "ok": False, "count": 0, "messages": [], "error": "one of uuid, around, or session_id is required"}
    opts: dict[str, Any] = {"includeInactive": bool(include_inactive), "limit": max(1, min(100, int(limit)))}
    if ar:
        opts.update({"around": ar, "relation": rel, "beforeCount": max(0, min(30, int(before_count))), "afterCount": max(0, min(30, int(after_count)))})
    elif uid:
        opts["uuid"] = uid
    if sid:
        opts["sessionId"] = sid
    if role and role.strip():
        opts["role"] = role.strip()
    js_src = (
        f"const opts = {json.dumps(opts, ensure_ascii=False)};\n"
        "if (typeof messages === 'function') { const got = messages(opts); return { rows: Array.isArray(got) ? got : (got && Array.isArray(got.messages) ? got.messages : []) }; }\n"
        "if (opts.around && typeof context === 'function') { const ctx = context(opts.around, { includeInactive: opts.includeInactive }); if (!ctx) return { rows: [] }; const chain = Array.isArray(ctx.parentChain) ? ctx.parentChain.slice(-(opts.beforeCount || 3)) : []; return { rows: ctx.message ? [...chain, ctx.message] : chain }; }\n"
        "return { error: 'messages() unavailable' };\n"
    )
    run = _ob.run_obelisk_script("--query", js_src, stem="recall_messages", timeout=timeout, runner=runner, retry_on_lock=True, retry_backoff_s=retry_backoff_s, no_refresh=no_refresh, local_only=local_only)
    parsed = run["parsed"]
    if not run["ok"] or not isinstance(parsed, dict):
        return {"available": run["available"], "ok": False, "locked": run["locked"], "elapsed_s": run["elapsed_s"], "count": 0, "messages": [], "error": run["error"] or "unexpected response"}
    rows_out = [
        {
            "uuid": str(r.get("uuid") or ""), "session_id": str(r.get("session_id") or r.get("sessionId") or ""),
            "role": str(r.get("role") or ""), "source": str(r.get("source") or ""),
            "timestamp": str(r.get("timestamp") or ""), "visibility": str(r.get("visibility") or "visible"),
            "text": str(r.get("text") or r.get("content") or "")[:600],
        }
        for r in (parsed.get("rows") or [])[: opts["limit"]] if isinstance(r, dict)
    ]
    return {"available": True, "ok": True, "locked": False, "elapsed_s": run["elapsed_s"], "relation": rel, "count": len(rows_out), "messages": rows_out, "error": None}


def recall_failures(
    query: str = "", *, project_path: str | None = None, source: str | None = None,
    tool_name: str | None = None, after: str | None = None, before: str | None = None,
    domain_only: bool = False, include_inactive: bool = False, limit: int = 25,
    global_scope: bool = False, no_refresh: bool = False, local_only: bool = False,
    timeout: int = 90, runner=subprocess.run, retry_backoff_s: float = 0.6,
) -> dict[str, Any]:
    """Query all 3 failure channels: `is_error=1`, Codex nonzero shell exits, and `harness_kind='error'`."""
    lim = max(1, min(100, int(limit)))
    low_paths = [] if global_scope else [v.lower() for v in _ob.path_variants(project_path)]
    spec = {
        "query": (query or "").strip() or None, "lowPaths": low_paths, "scoped": bool(not global_scope and project_path),
        "source": (source or "").strip() or None, "toolName": (tool_name or "").strip() or None,
        "after": (after or "").strip() or None, "before": (before or "").strip() or None,
        "domainOnly": bool(domain_only), "uiTools": list(_UI_CHURN_TOOLS), "includeInactive": bool(include_inactive), "limit": lim,
    }
    js_src = (
        f"const spec = {json.dumps(spec, ensure_ascii=False)};\n"
        "if (spec.scoped && !spec.lowPaths.length) return { tool_failures: [], codex_errors: [], harness_errors: [] };\n"
        "const visCond = spec.includeInactive ? \"m.visibility IN ('visible', 'inactive')\" : \"m.visibility = 'visible'\";\n"
        "const baseConds = [visCond]; const baseArgs = [];\n"
        "if (spec.lowPaths.length) { baseConds.push('LOWER(s.project_path) IN (' + spec.lowPaths.map(() => '?').join(',') + ')'); baseArgs.push(...spec.lowPaths); }\n"
        "if (spec.source) { baseConds.push('m.source = ?'); baseArgs.push(spec.source); }\n"
        "if (spec.after) { baseConds.push('m.timestamp >= ?'); baseArgs.push(spec.after); }\n"
        "if (spec.before) { baseConds.push('m.timestamp <= ?'); baseArgs.push(spec.before); }\n"
        "const tConds = ['tr.is_error = 1', ...baseConds]; const tArgs = [...baseArgs];\n"
        "if (spec.toolName) { tConds.push('tc.name = ?'); tArgs.push(spec.toolName); }\n"
        "if (spec.domainOnly) { tConds.push('(tc.name IS NULL OR tc.name NOT IN (' + spec.uiTools.map(() => '?').join(',') + '))'); tArgs.push(...spec.uiTools); }\n"
        "if (spec.query) { tConds.push(\"INSTR(LOWER(COALESCE(tr.content, '')), LOWER(?)) > 0\"); tArgs.push(spec.query); }\n"
        "const tRows = sql('SELECT tr.session_id, s.title, s.project, tr.message_uuid, tr.tool_use_id, COALESCE(tc.name, \\'unknown_tool\\') AS tool_name, m.source, m.timestamp, substr(COALESCE(tr.content, \\'\\'), 1, 260) AS error_preview FROM tool_results tr LEFT JOIN tool_calls tc ON tc.id = tr.tool_use_id AND tc.session_id = tr.session_id JOIN messages m ON m.uuid = tr.message_uuid JOIN sessions s ON s.id = tr.session_id WHERE ' + tConds.join(' AND ') + ' ORDER BY m.timestamp DESC LIMIT ?', ...tArgs, spec.limit);\n"
        "const cConds = [...baseConds, \"(m.source = 'codex' AND (INSTR(LOWER(COALESCE(m.text,'')), 'exited with code') > 0 OR INSTR(LOWER(COALESCE(m.text,'')), 'exit code') > 0 OR INSTR(COALESCE(m.text,''), 'Traceback') > 0 OR INSTR(COALESCE(m.text,''), 'OutOfMemoryError') > 0 OR INSTR(COALESCE(m.text,''), 'unsolved goals') > 0))\"]; const cArgs = [...baseArgs];\n"
        "if (spec.query) { cConds.push(\"INSTR(LOWER(COALESCE(m.text, '')), LOWER(?)) > 0\"); cArgs.push(spec.query); }\n"
        "const cRows = sql('SELECT m.session_id, s.title, s.project, m.uuid AS message_uuid, m.source, m.timestamp, substr(COALESCE(m.text, \\'\\'), 1, 260) AS error_preview FROM messages m JOIN sessions s ON s.id = m.session_id WHERE ' + cConds.join(' AND ') + ' ORDER BY m.timestamp DESC LIMIT ?', ...cArgs, Math.max(5, Math.floor(spec.limit / 2)));\n"
        "const hConds = [...baseConds, \"m.harness_kind = 'error'\"]; const hArgs = [...baseArgs];\n"
        "if (spec.query) { hConds.push(\"INSTR(LOWER(COALESCE(m.text, '')), LOWER(?)) > 0\"); hArgs.push(spec.query); }\n"
        "const hRows = sql('SELECT m.session_id, s.title, s.project, m.uuid AS message_uuid, m.harness_kind, m.source, m.timestamp, substr(COALESCE(m.text, \\'\\'), 1, 260) AS error_preview FROM messages m JOIN sessions s ON s.id = m.session_id WHERE ' + hConds.join(' AND ') + ' ORDER BY m.timestamp DESC LIMIT ?', ...hArgs, Math.max(5, Math.floor(spec.limit / 2)));\n"
        "return { tool_failures: Array.isArray(tRows) ? tRows : [], codex_errors: Array.isArray(cRows) ? cRows : [], harness_errors: Array.isArray(hRows) ? hRows : [] };\n"
    )
    run = _ob.run_obelisk_script("--query", js_src, stem="recall_failures", timeout=timeout, runner=runner, retry_on_lock=True, retry_backoff_s=retry_backoff_s, no_refresh=no_refresh, local_only=local_only)
    parsed = run["parsed"]
    if not run["ok"] or not isinstance(parsed, dict):
        return {"available": run["available"], "ok": False, "locked": run["locked"], "elapsed_s": run["elapsed_s"], "count": 0, "failures": [], "codex_errors": [], "harness_errors": [], "normalized": {"total": 0, "by_channel": {}, "events": []}, "error": run["error"] or "unexpected response"}
    tf, ce, he = list(parsed.get("tool_failures") or []), list(parsed.get("codex_errors") or []), list(parsed.get("harness_errors") or [])
    norm = normalize_error_events(tf, ce, he)
    return {
        "available": True, "ok": True, "locked": False, "elapsed_s": run["elapsed_s"],
        "domain_only": bool(domain_only), "count": norm["total"], "failures": tf,
        "codex_errors": ce, "harness_errors": he, "normalized": norm, "error": None,
    }


def evaluate_error_budget(
    error_buckets: list[dict[str, Any]], *, recurrence_min_sessions: int = 3,
    cascade_sessions: int = 0, cascade_error_share: float = 0.0,
    board_read_to_post_ratio: float | None = None, max_board_ratio_slo: float = 5.0,
) -> dict[str, Any]:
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


def recall_telemetry(
    *, days: int = 30, project_path: str | None = None, global_scope: bool = False,
    recurrence_min_sessions: int = 3, no_refresh: bool = True, local_only: bool = False,
    timeout: int = 90, runner=subprocess.run, retry_backoff_s: float = 0.6,
) -> dict[str, Any]:
    """Zero-LLM telemetry & Error-Budget report combining all 3 error channels."""
    low_paths = [] if global_scope else [v.lower() for v in _ob.path_variants(project_path)]
    cutoff = (_dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(days=max(1, int(days)))).strftime("%Y-%m-%dT%H:%M:%SZ") if int(days) > 0 else None
    spec = {"lowPaths": low_paths, "scoped": bool(not global_scope and project_path), "after": cutoff}
    js_src = (
        f"const spec = {json.dumps(spec, ensure_ascii=False)};\n"
        "if (spec.scoped && !spec.lowPaths.length) return { empty_scope: true };\n"
        "const sConds = ['1=1']; const sArgs = [];\n"
        "if (spec.lowPaths.length) { sConds.push('LOWER(s.project_path) IN (' + spec.lowPaths.map(() => '?').join(',') + ')'); sArgs.push(...spec.lowPaths); }\n"
        "if (spec.after) { sConds.push('COALESCE(s.ended_at, s.started_at) >= ?'); sArgs.push(spec.after); }\n"
        "const w = sConds.join(' AND ');\n"
        "const bySource = sql('SELECT s.source, COUNT(DISTINCT s.id) AS sessions, SUM(s.message_count) AS messages FROM sessions s WHERE ' + w + ' GROUP BY s.source ORDER BY messages DESC', ...sArgs);\n"
        "const eConds = ['tr.is_error = 1', ...sConds]; const eArgs = [...sArgs];\n"
        "if (spec.after) { eConds.push('m.timestamp >= ?'); eArgs.push(spec.after); }\n"
        "const buckets = sql(\"SELECT CASE WHEN LOWER(tr.content) LIKE '%timed out%' OR LOWER(tr.content) LIKE '%timeout%' THEN 'timeout_or_hang' WHEN LOWER(tr.content) LIKE '%no such file%' OR LOWER(tr.content) LIKE '%not found%' OR LOWER(tr.content) LIKE '%modulenotfounderror%' THEN 'missing_file_or_module' WHEN LOWER(tr.content) LIKE '%target%' AND LOWER(tr.content) LIKE '%match%' THEN 'edit_target_mismatch' WHEN LOWER(tr.content) LIKE '%parsererror%' OR LOWER(tr.content) LIKE '%syntaxerror%' THEN 'shell_quoting_syntax' WHEN LOWER(tr.content) LIKE '%locked%' OR LOWER(tr.content) LIKE '%permission denied%' THEN 'lock_or_permission' WHEN LOWER(tr.content) LIKE '%rate limit%' OR LOWER(tr.content) LIKE '%quota%' OR LOWER(tr.content) LIKE '%429%' THEN 'quota_or_auth' ELSE 'other_command_exit' END AS bucket, COUNT(*) AS errors, COUNT(DISTINCT tr.session_id) AS sessions FROM tool_results tr JOIN messages m ON m.uuid = tr.message_uuid JOIN sessions s ON s.id = tr.session_id WHERE \" + eConds.join(' AND ') + ' GROUP BY bucket ORDER BY errors DESC', ...eArgs);\n"
        "const casc = sql('SELECT COUNT(*) AS cascade_sessions, COALESCE(SUM(c), 0) AS cascade_errors FROM (SELECT tr.session_id, COUNT(*) AS c FROM tool_results tr JOIN messages m ON m.uuid = tr.message_uuid JOIN sessions s ON s.id = tr.session_id WHERE ' + eConds.join(' AND ') + ' GROUP BY tr.session_id HAVING c >= 5)', ...eArgs);\n"
        "const mConds = [...sConds]; const mArgs = [...sArgs]; if (spec.after) { mConds.push('m.timestamp >= ?'); mArgs.push(spec.after); }\n"
        "const hStats = sql(\"SELECT SUM(CASE WHEN m.harness_kind = 'compaction' THEN 1 ELSE 0 END) AS compactions, SUM(CASE WHEN m.harness_kind = 'error' THEN 1 ELSE 0 END) AS harness_errors, SUM(CASE WHEN m.source = 'codex' AND (INSTR(LOWER(COALESCE(m.text,'')), 'exited with code') > 0 OR INSTR(COALESCE(m.text,''), 'Traceback') > 0) THEN 1 ELSE 0 END) AS codex_shell_errors, SUM(CASE WHEN m.visibility = 'inactive' THEN 1 ELSE 0 END) AS inactive_rows FROM messages m JOIN sessions s ON s.id = m.session_id WHERE \" + mConds.join(' AND '), ...mArgs);\n"
        "const chatter = sql(\"SELECT SUM(CASE WHEN tc.name = 'read_board' THEN 1 ELSE 0 END) AS read_board, SUM(CASE WHEN tc.name = 'post_message' THEN 1 ELSE 0 END) AS post_message, SUM(CASE WHEN tc.name = 'swarm_wait' THEN 1 ELSE 0 END) AS swarm_wait FROM tool_calls tc JOIN sessions s ON s.id = tc.session_id WHERE \" + w, ...sArgs);\n"
        "return { by_source: bySource, buckets, cascade: (casc && casc[0]) || {}, harness: (hStats && hStats[0]) || {}, chatter: (chatter && chatter[0]) || {} };\n"
    )
    run = _ob.run_obelisk_script("--query", js_src, stem="recall_telemetry", timeout=timeout, runner=runner, retry_on_lock=True, retry_backoff_s=retry_backoff_s, no_refresh=no_refresh, local_only=local_only)
    parsed = run["parsed"]
    if not run["ok"] or not isinstance(parsed, dict):
        return {"available": run["available"], "ok": False, "locked": run["locked"], "elapsed_s": run["elapsed_s"], "error": run["error"] or "unexpected response"}
    buckets = list(parsed.get("buckets") or [])
    tot_tool_errs = sum(int(b.get("errors") or 0) for b in buckets if isinstance(b, dict))
    h_ev = parsed.get("harness") if isinstance(parsed.get("harness"), dict) else {}
    codex_errs = int(h_ev.get("codex_shell_errors") or 0)
    agy_h_errs = int(h_ev.get("harness_errors") or 0)
    casc = parsed.get("cascade") if isinstance(parsed.get("cascade"), dict) else {}
    casc_sess, casc_errs = int(casc.get("cascade_sessions") or 0), int(casc.get("cascade_errors") or 0)
    casc_share = (casc_errs / tot_tool_errs) if tot_tool_errs > 0 else 0.0
    chat = parsed.get("chatter") or {}
    rb, pm = int(chat.get("read_board") or 0), int(chat.get("post_message") or 0)
    ratio = (rb / pm) if pm > 0 else None
    eb = evaluate_error_budget(buckets, recurrence_min_sessions=recurrence_min_sessions, cascade_sessions=casc_sess, cascade_error_share=casc_share, board_read_to_post_ratio=ratio)
    return {
        "schema": "rds.obelisk_telemetry.v2", "available": True, "ok": True, "elapsed_s": run["elapsed_s"],
        "days": int(days), "project_path": None if global_scope else project_path,
        "total_tool_errors": tot_tool_errs,
        "normalized_error_channels": {"tool_error": tot_tool_errs, "codex_shell_exit": codex_errs, "agy_harness_error": agy_h_errs, "combined_total": tot_tool_errs + codex_errs + agy_h_errs},
        "by_source": list(parsed.get("by_source") or []), "error_buckets": buckets,
        "retry_cascades": {"sessions_ge5": casc_sess, "errors_in_ge5": casc_errs, "share": round(casc_share, 4)},
        "harness_events": h_ev,
        "swarm_chatter": {"read_board": rb, "post_message": pm, "swarm_wait": int(chat.get("swarm_wait") or 0), "read_to_post_ratio": round(ratio, 3) if ratio is not None else None},
        "error_budget": eb, "error": None,
    }


def _run_plain_obelisk(args: list[str], *, timeout: int = 60, runner=subprocess.run) -> tuple[int, str, str]:
    cmd_base = _ob.resolve_obelisk_cmd()
    if not cmd_base:
        return 127, "", "obelisk CLI not installed"
    try:
        proc = runner([*cmd_base, *args], stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=max(5, int(timeout)), check=False)
        return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, "", str(exc)


def run_trace(trace_args: list[str], *, timeout: int = 90, runner=subprocess.run) -> dict[str, Any]:
    if not trace_args or trace_args[0] not in ("export", "convert", "import", "view", "-h", "--help"):
        return {"available": _ob.resolve_obelisk_cmd() is not None, "ok": False, "error": "expected trace subcommand: export|convert|import|view"}
    rc, out, err = _run_plain_obelisk(["trace", *trace_args], timeout=timeout, runner=runner)
    return {"available": rc != 127, "ok": rc == 0, "action": trace_args[0], "returncode": rc, "parsed": _ob.extract_json(out), "stdout": out[:4000], "error": None if rc == 0 else (err or out or f"exit {rc}")[:240]}


def run_compact(*, incremental: bool = False, timeout: int = 180, runner=subprocess.run) -> dict[str, Any]:
    return _ob.run_obelisk_cli(["compact", *(["--incremental"] if incremental else []), "--json"], timeout=timeout, runner=runner, retry_on_lock=False)


def inspect_runtime_health(*, timeout: int = 20, runner=subprocess.run) -> dict[str, Any]:
    if _ob.resolve_obelisk_cmd() is None:
        return {"available": False, "ok": False, "version": None, "error": "obelisk CLI not installed"}
    rc_v, ver_out, ver_err = _run_plain_obelisk(["--version"], timeout=timeout, runner=runner)
    version = ver_out.splitlines()[0].strip() if (rc_v == 0 and ver_out) else None
    rc_m, mode_out, _ = _run_plain_obelisk(["config", "session-storage-mode"], timeout=timeout, runner=runner)
    rem = _ob.run_obelisk_cli(["remote", "status", "--json"], timeout=timeout, runner=runner, retry_on_lock=False)
    srv = _ob.run_obelisk_cli(["serve", "status", "--json"], timeout=timeout, runner=runner, retry_on_lock=False)
    return {"available": True, "ok": rc_v == 0 and bool(version), "version": version, "supports_1_0": bool(version and not version.startswith("0.")), "session_storage_mode": mode_out.splitlines()[0].strip() if (rc_m == 0 and mode_out) else "unknown", "remote": rem["parsed"] if rem.get("ok") else None, "serve": srv["parsed"] if srv.get("ok") else None, "error": None if rc_v == 0 else (ver_err or ver_out or "version check failed")[:200]}


def recall_longitudinal(*, year: int = 2026, no_refresh: bool = True, local_only: bool = False, timeout: int = 90, runner=subprocess.run) -> dict[str, Any]:
    y_prefix = f"{int(year):04d}-"
    js = (
        f"const yp = {json.dumps(y_prefix)};\n"
        "const sess = sql(`SELECT substr(started_at,1,7) AS ym, COUNT(*) AS sessions, COUNT(DISTINCT COALESCE(project_path, project, 'none')) AS distinct_projects FROM sessions WHERE started_at LIKE ? AND COALESCE(source,'') != 'agy-bridge' GROUP BY ym ORDER BY ym`, yp + '%');\n"
        "const comp = sql(`SELECT substr(timestamp,1,7) AS ym, COUNT(*) AS compactions FROM messages WHERE timestamp LIKE ? AND harness_kind = 'compaction' GROUP BY ym`, yp + '%');\n"
        "const herr = sql(`SELECT substr(timestamp,1,7) AS ym, COUNT(*) AS harness_errors FROM messages WHERE timestamp LIKE ? AND harness_kind = 'error' GROUP BY ym`, yp + '%');\n"
        "return { year_prefix: yp, monthly_sessions: sess, compactions: comp, harness_errors: herr };\n"
    )
    run = _ob.run_obelisk_script("--query", js, stem="recall_longitudinal", timeout=timeout, runner=runner, retry_on_lock=True, no_refresh=no_refresh, local_only=local_only)
    if not run["available"] or not run["ok"] or not isinstance(run["parsed"], dict):
        return {"available": run["available"], "ok": False, "year": year, "months": [], "error": run["error"]}
    p = run["parsed"]
    comp_map = {str(r.get("ym")): int(r.get("compactions") or 0) for r in (p.get("compactions") or []) if isinstance(r, dict)}
    herr_map = {str(r.get("ym")): int(r.get("harness_errors") or 0) for r in (p.get("harness_errors") or []) if isinstance(r, dict)}
    months = [{"month": str(r.get("ym") or ""), "sessions": int(r.get("sessions") or 0), "distinct_projects": int(r.get("distinct_projects") or 0), "compactions": comp_map.get(str(r.get("ym") or ""), 0), "harness_errors": herr_map.get(str(r.get("ym") or ""), 0)} for r in (p.get("monthly_sessions") or []) if isinstance(r, dict)]
    return {"available": True, "ok": True, "year": year, "elapsed_s": run["elapsed_s"], "months": months, "error": None}


def _emit_json(payload: dict[str, Any], *, ok_key: str = "ok") -> int:
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if payload.get(ok_key) else 1


def _main_subcommand(sub: str, rest: list[str]) -> int:
    def _mk(prog: str, desc: str, *, reads: bool = True) -> argparse.ArgumentParser:
        p = argparse.ArgumentParser(prog=prog, description=desc)
        p.add_argument("--timeout", type=int, default=_ob.DEFAULT_TIMEOUT_SEC)
        p.add_argument("--ai", "--json", dest="as_json", action="store_true")
        if reads:
            p.add_argument("--no-refresh", action="store_true")
            p.add_argument("--local", dest="local_only", action="store_true")
        return p

    if sub == "memories":
        ap = _mk("rds recall memories", "Search registered Obelisk memories.")
        ap.add_argument("query", nargs="*")
        ap.add_argument("--project", default=None)
        ap.add_argument("--project-dir", type=Path, default=None)
        ap.add_argument("--session-id", default=None)
        ap.add_argument("--after", default=None)
        ap.add_argument("--before", default=None)
        ap.add_argument("--include-content", action="store_true")
        ap.add_argument("--global", dest="global_scope", action="store_true")
        ap.add_argument("--limit", type=int, default=20)
        a = ap.parse_args(rest)
        pp = None if (a.global_scope or a.project) else (str(a.project_dir.resolve()) if a.project_dir else _ws.discover_workspace(None)["project_root"])
        res = _ob.recall_memories(" ".join(a.query).strip(), project=a.project, project_path=pp, session_id=a.session_id, after=a.after, before=a.before, limit=a.limit, include_content=a.include_content, global_scope=a.global_scope, no_refresh=a.no_refresh, local_only=a.local_only, timeout=a.timeout)
        return _emit_json(res) if a.as_json else (0 if res["ok"] else 1)
    if sub == "remember":
        ap = _mk("rds recall remember", "Register Markdown memory in Obelisk.", reads=False)
        ap.add_argument("path", type=Path); ap.add_argument("--summary", required=True); ap.add_argument("--anchor", action="append", default=[])
        ap.add_argument("--project", default=None); ap.add_argument("--session-id", default=None); ap.add_argument("--message-start", default=None); ap.add_argument("--message-end", default=None); ap.add_argument("--apply", action="store_true")
        a = ap.parse_args(rest)
        res = _ob.attune_remember(a.path, summary=a.summary, project=a.project, session_id=a.session_id, message_start=a.message_start, message_end=a.message_end, anchors=a.anchor, apply=a.apply, timeout=a.timeout)
        return _emit_json(res)
    if sub == "forget":
        ap = _mk("rds recall forget", "Soft-archive Obelisk memory.", reads=False)
        ap.add_argument("memory_id"); ap.add_argument("--reason", required=True); ap.add_argument("--apply", action="store_true")
        a = ap.parse_args(rest)
        return _emit_json(_ob.attune_forget(a.memory_id, reason=a.reason, apply=a.apply, timeout=a.timeout))
    if sub == "context":
        ap = _mk("rds recall context", "Inspect parent-chain context for one UUID.")
        ap.add_argument("uuid"); ap.add_argument("--include-inactive", action="store_true"); ap.add_argument("--raw-offset", type=int, default=None); ap.add_argument("--raw-limit", type=int, default=10000)
        a = ap.parse_args(rest)
        return _emit_json(_ob.recall_context(a.uuid, include_inactive=a.include_inactive, raw_offset=a.raw_offset, raw_limit=a.raw_limit, no_refresh=a.no_refresh, local_only=a.local_only, timeout=a.timeout))
    if sub == "file-history":
        ap = _mk("rds recall file-history", "File tool-call history.")
        ap.add_argument("file_path", type=Path); ap.add_argument("--after", default=None); ap.add_argument("--before", default=None); ap.add_argument("--limit", type=int, default=30); ap.add_argument("--include-inactive", action="store_true")
        a = ap.parse_args(rest)
        return _emit_json(_ob.recall_file_history(a.file_path, after=a.after, before=a.before, limit=a.limit, include_inactive=a.include_inactive, no_refresh=a.no_refresh, local_only=a.local_only, timeout=a.timeout))
    if sub == "sync-plan":
        ap = _mk("rds recall sync-plan", "Reconcile cognitive Markdowns vs Obelisk.")
        ap.add_argument("--project", type=Path, default=None); ap.add_argument("--vault", type=Path, default=None); ap.add_argument("--no-project", action="store_true"); ap.add_argument("--no-vault", action="store_true"); ap.add_argument("--max-candidates", type=int, default=120)
        a = ap.parse_args(rest)
        pr = None if a.no_project else (a.project.resolve() if a.project else Path(_ws.discover_workspace(None)["project_root"]))
        return _emit_json(_ob.memory_sync_plan(project_root=pr, vault_root=a.vault, include_project=not a.no_project, include_vault=not a.no_vault, max_candidates=a.max_candidates, no_refresh=a.no_refresh, local_only=a.local_only, timeout=a.timeout))
    if sub == "failures":
        ap = _mk("rds recall failures", "Query normalized 3-channel failures.")
        ap.add_argument("query", nargs="*"); ap.add_argument("--project", type=Path, default=None); ap.add_argument("--global", dest="global_scope", action="store_true"); ap.add_argument("--source", default=None); ap.add_argument("--tool", dest="tool_name", default=None); ap.add_argument("--after", default=None); ap.add_argument("--before", default=None); ap.add_argument("--domain-only", action="store_true"); ap.add_argument("--include-inactive", action="store_true"); ap.add_argument("--limit", type=int, default=25)
        a = ap.parse_args(rest)
        pp = str(a.project.resolve()) if a.project else _ws.discover_workspace(None)["project_root"]
        return _emit_json(recall_failures(" ".join(a.query).strip(), project_path=pp, source=a.source, tool_name=a.tool_name, after=a.after, before=a.before, domain_only=a.domain_only, include_inactive=a.include_inactive, limit=a.limit, global_scope=a.global_scope, no_refresh=a.no_refresh, local_only=a.local_only, timeout=a.timeout))
    if sub == "messages":
        ap = _mk("rds recall messages", "Bounded messages() window.")
        ap.add_argument("--uuid", dest="msg_uuid", default=None); ap.add_argument("--around", default=None); ap.add_argument("--session-id", default=None); ap.add_argument("--relation", choices=("timeline", "parents"), default="timeline"); ap.add_argument("--before-count", type=int, default=3); ap.add_argument("--after-count", type=int, default=3); ap.add_argument("--role", default=None); ap.add_argument("--limit", type=int, default=20); ap.add_argument("--include-inactive", action="store_true")
        a = ap.parse_args(rest)
        return _emit_json(recall_messages(msg_uuid=a.msg_uuid, around=a.around, session_id=a.session_id, relation=a.relation, before_count=a.before_count, after_count=a.after_count, role=a.role, limit=a.limit, include_inactive=a.include_inactive, no_refresh=a.no_refresh, local_only=a.local_only, timeout=a.timeout))
    if sub == "telemetry":
        ap = _mk("rds recall telemetry", "Telemetry & Error-Budget summary.")
        ap.add_argument("--project", type=Path, default=None); ap.add_argument("--global", dest="global_scope", action="store_true"); ap.add_argument("--days", type=int, default=30); ap.add_argument("--min-sessions", type=int, default=3); ap.add_argument("--error-budget", action="store_true"); ap.add_argument("--refresh", action="store_true")
        a = ap.parse_args(rest)
        pp = str(a.project.resolve()) if a.project else _ws.discover_workspace(None)["project_root"]
        return _emit_json(recall_telemetry(days=a.days, project_path=pp, global_scope=a.global_scope, recurrence_min_sessions=a.min_sessions, no_refresh=not a.refresh or a.no_refresh, local_only=a.local_only, timeout=a.timeout))
    if sub == "trace":
        return _emit_json(run_trace(rest))
    if sub == "compact":
        ap = _mk("rds recall compact", "Compact Obelisk SQLite index.", reads=False); ap.add_argument("--incremental", action="store_true")
        a = ap.parse_args(rest)
        return _emit_json(run_compact(incremental=a.incremental, timeout=a.timeout))
    if sub == "longitudinal":
        ap = _mk("rds recall longitudinal", "Longitudinal monthly rhythm."); ap.add_argument("--year", type=int, default=2026)
        a = ap.parse_args(rest)
        return _emit_json(recall_longitudinal(year=a.year, no_refresh=a.no_refresh, local_only=a.local_only, timeout=a.timeout))
    if sub == "health":
        ap = _mk("rds recall health", "Obelisk runtime health.", reads=False); a = ap.parse_args(rest)
        return _emit_json(inspect_runtime_health(timeout=a.timeout))
    return 2


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if raw and raw[0] in _SUBCOMMANDS:
        return _main_subcommand(raw[0], raw[1:])
    if raw and raw[0] == "--":
        raw = raw[1:]
    ap = argparse.ArgumentParser(prog="rds recall", description="Bridge to public Obelisk 1.0 CLI.")
    ap.add_argument("query", nargs="*")
    ap.add_argument("--project", type=Path, default=None)
    ap.add_argument("--global", dest="global_scope", action="store_true")
    ap.add_argument("--limit", type=int, default=5)
    ap.add_argument("--after", default=None)
    ap.add_argument("--before", default=None)
    ap.add_argument("--source", default=None)
    ap.add_argument("--no-refresh", action="store_true")
    ap.add_argument("--local", dest="local_only", action="store_true")
    ap.add_argument("--timeout", type=int, default=_ob.DEFAULT_TIMEOUT_SEC)
    ap.add_argument("--ai", "--json", dest="as_json", action="store_true")
    a = ap.parse_args(raw)
    pp = str(a.project.resolve()) if a.project else _ws.discover_workspace(None)["project_root"]
    q_text = " ".join(a.query).strip()
    res = (_ob.recall_search(q_text, project_path=pp, limit=a.limit, after=a.after, before=a.before, source=a.source, global_scope=a.global_scope, no_refresh=a.no_refresh, local_only=a.local_only, timeout=a.timeout)
           if q_text else _ob.recall_recent(project_path=pp, limit=a.limit, source=a.source, global_scope=a.global_scope, no_refresh=a.no_refresh, local_only=a.local_only, timeout=a.timeout))
    if a.as_json:
        return _emit_json(res)
    if not res.get("ok"):
        print(f"RDS RECALL :: error: {res.get('error')}", file=sys.stderr)
        return 1
    if q_text:
        for h in res["hits"]:
            print(f"  - [{h['timestamp'][:16]}] {h['title'] or h['session_id'][:12]}: {h['snippet']}")
    else:
        for s in res["sessions"]:
            print(f"  - [{str(s.get('ended_at') or '')[:16]}] {str(s.get('title') or s.get('id') or '')[:80]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
