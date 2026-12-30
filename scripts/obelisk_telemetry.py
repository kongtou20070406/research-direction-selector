"""Obelisk 1.0.0-rc.1 high-level agent abstractions: failures, bounded messages, telemetry & error budgets.

Eliminates raw SQL join mistakes (`tool_results.tool_use_id = tool_calls.id`), CJK FTS5 false-zero blind spots,
provider observability split-brain (`codex` text errors vs `is_error=1` vs `harness_kind='error'`), and turns
historical error logs into structured data science with recurrence-gated Error Budgets (`>=3` sessions = systemic).
"""

from __future__ import annotations

import datetime as _dt
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

_UI_CHURN_TOOLS = (
    "read_file", "read", "Read", "edit_file", "edit", "Edit",
    "mcp_agy-fast_fast_apply_edits", "mcp_agy-fast_fast_batch_search",
    "mcp_agy-fast_fast_read_slices", "mcp_agy-fast_fast_quick_outline",
    "search_web", "web_fetch", "todo", "update_goal",
)


def _ob():
    import obelisk_bridge  # noqa: E402

    return obelisk_bridge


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
    timeout: int = 90,
    runner=subprocess.run,
    retry_backoff_s: float = 0.6,
) -> dict[str, Any]:
    """Bounded SQL `INSTR()` fallback for unsegmented CJK terms missed by SQLite FTS5 (`unicode61`)."""
    ob = _ob()
    terms = [t.strip() for t in (query or "").split() if t.strip()][:6]
    if not terms:
        return {"ok": False, "hits": [], "error": "empty query"}
    low_paths = [] if global_scope else [v.lower() for v in ob._path_variants(project_path)]
    lim = max(1, min(50, int(limit)))
    spec = {
        "terms": terms,
        "lowPaths": low_paths,
        "scoped": bool(not global_scope and project_path),
        "after": (after or "").strip() or None,
        "before": (before or "").strip() or None,
        "source": (source or "").strip() or None,
        "limit": lim,
    }
    js_src = (
        f"const spec = {json.dumps(spec, ensure_ascii=False)};\n"
        "if (spec.scoped && !spec.lowPaths.length) return { hits: [] };\n"
        "const conds = [\"m.visibility = 'visible'\", \"m.text IS NOT NULL\", "
        "\"INSTR(m.text, '<!-- magpie:begin') = 0\", \"INSTR(m.text, '<SYSTEM_MESSAGE>') = 0\"];\n"
        "const args = [];\n"
        "if (spec.lowPaths.length) {\n"
        "  conds.push('LOWER(s.project_path) IN (' + spec.lowPaths.map(() => '?').join(',') + ')');\n"
        "  args.push(...spec.lowPaths);\n"
        "}\n"
        "if (spec.source) { conds.push('m.source = ?'); args.push(spec.source); }\n"
        "if (spec.after) { conds.push('m.timestamp >= ?'); args.push(spec.after); }\n"
        "if (spec.before) { conds.push('m.timestamp <= ?'); args.push(spec.before); }\n"
        "for (const t of spec.terms) { conds.push('INSTR(m.text, ?) > 0'); args.push(t); }\n"
        "args.push(spec.limit);\n"
        "const rows = sql(\n"
        "  'SELECT m.session_id, s.title, m.uuid, m.timestamp, m.source, m.role, '\n"
        "  + 'substr(m.text, max(1, INSTR(m.text, ?) - 40), 220) AS snippet '\n"
        "  + 'FROM messages m JOIN sessions s ON s.id = m.session_id '\n"
        "  + 'WHERE ' + conds.join(' AND ') + ' ORDER BY m.timestamp DESC LIMIT ?',\n"
        "  spec.terms[0], ...args\n"
        ");\n"
        "return { hits: Array.isArray(rows) ? rows : [] };\n"
    )
    return ob._run_obelisk_script(
        "--query", js_src, stem="cjk_instr_fallback", timeout=timeout,
        runner=runner, retry_on_lock=True, retry_backoff_s=retry_backoff_s,
        no_refresh=no_refresh, local_only=local_only,
    )


def recall_messages(
    *,
    msg_uuid: str | None = None,
    around: str | None = None,
    session_id: str | None = None,
    relation: str = "timeline",
    before_count: int = 3,
    after_count: int = 3,
    role: str | None = None,
    limit: int = 20,
    include_inactive: bool = False,
    no_refresh: bool = False,
    local_only: bool = False,
    timeout: int = 90,
    runner=subprocess.run,
    retry_backoff_s: float = 0.6,
) -> dict[str, Any]:
    """Bounded `messages()` query wrapper (`Obelisk 1.0.0-rc.1`: `around` + `timeline|parents` window)."""
    ob = _ob()
    rel = (relation or "timeline").strip().lower()
    if rel not in ("timeline", "parents"):
        return {"available": ob.resolve_obelisk_cmd() is not None, "ok": False, "count": 0, "messages": [], "error": f"invalid relation {relation!r} (expected timeline or parents)"}
    uid = (msg_uuid or "").strip() or None
    ar = (around or "").strip() or None
    sid = (session_id or "").strip() or None
    if not (uid or ar or sid):
        return {"available": ob.resolve_obelisk_cmd() is not None, "ok": False, "count": 0, "messages": [], "error": "one of uuid, around, or session_id is required"}
    opts: dict[str, Any] = {
        "includeInactive": bool(include_inactive),
        "limit": max(1, min(100, int(limit))),
    }
    if ar:
        opts["around"] = ar
        opts["relation"] = rel
        opts["beforeCount"] = max(0, min(30, int(before_count)))
        opts["afterCount"] = max(0, min(30, int(after_count)))
    elif uid:
        opts["uuid"] = uid
    if sid:
        opts["sessionId"] = sid
    if role and role.strip():
        opts["role"] = role.strip()

    js_src = (
        f"const opts = {json.dumps(opts, ensure_ascii=False)};\n"
        "if (typeof messages === 'function') {\n"
        "  const got = messages(opts);\n"
        "  return { rows: Array.isArray(got) ? got : (got && Array.isArray(got.messages) ? got.messages : []) };\n"
        "}\n"
        "if (opts.around && typeof context === 'function') {\n"
        "  const ctx = context(opts.around, { includeInactive: opts.includeInactive });\n"
        "  if (!ctx) return { rows: [] };\n"
        "  const chain = Array.isArray(ctx.parentChain) ? ctx.parentChain.slice(-(opts.beforeCount || 3)) : [];\n"
        "  return { rows: ctx.message ? [...chain, ctx.message] : chain };\n"
        "}\n"
        "return { error: 'messages() helper unavailable in this obelisk runtime' };\n"
    )
    run = ob._run_obelisk_script(
        "--query", js_src, stem="recall_messages", timeout=timeout, runner=runner,
        retry_on_lock=True, retry_backoff_s=retry_backoff_s, no_refresh=no_refresh, local_only=local_only,
    )
    parsed = run["parsed"]
    if not run["ok"] or not isinstance(parsed, dict):
        return {
            "available": run["available"], "ok": False, "locked": run["locked"], "elapsed_s": run["elapsed_s"],
            "count": 0, "messages": [], "error": run["error"] or "unexpected response from obelisk --query",
        }
    rows_out: list[dict[str, Any]] = []
    for r in (parsed.get("rows") or [])[: opts["limit"]]:
        if not isinstance(r, dict):
            continue
        rows_out.append({
            "uuid": str(r.get("uuid") or ""),
            "session_id": str(r.get("session_id") or r.get("sessionId") or ""),
            "role": str(r.get("role") or ""),
            "source": str(r.get("source") or ""),
            "timestamp": str(r.get("timestamp") or ""),
            "visibility": str(r.get("visibility") or "visible"),
            "text": str(r.get("text") or r.get("content") or "")[:600],
        })
    return {
        "available": True, "ok": True, "locked": False, "elapsed_s": run["elapsed_s"],
        "relation": rel, "count": len(rows_out), "messages": rows_out, "error": None,
    }


def recall_failures(
    query: str = "",
    *,
    project_path: str | None = None,
    source: str | None = None,
    tool_name: str | None = None,
    after: str | None = None,
    before: str | None = None,
    domain_only: bool = False,
    include_inactive: bool = False,
    limit: int = 25,
    global_scope: bool = False,
    no_refresh: bool = False,
    local_only: bool = False,
    timeout: int = 90,
    runner=subprocess.run,
    retry_backoff_s: float = 0.6,
) -> dict[str, Any]:
    """Canonical Obelisk 1.0 failure query wrapping `failures()` + `tool_results.tool_use_id = tool_calls.id` + harness errors."""
    ob = _ob()
    lim = max(1, min(100, int(limit)))
    low_paths = [] if global_scope else [v.lower() for v in ob._path_variants(project_path)]
    spec = {
        "query": (query or "").strip() or None,
        "lowPaths": low_paths,
        "scoped": bool(not global_scope and project_path),
        "source": (source or "").strip() or None,
        "toolName": (tool_name or "").strip() or None,
        "after": (after or "").strip() or None,
        "before": (before or "").strip() or None,
        "domainOnly": bool(domain_only),
        "uiTools": list(_UI_CHURN_TOOLS),
        "includeInactive": bool(include_inactive),
        "limit": lim,
    }
    js_src = (
        f"const spec = {json.dumps(spec, ensure_ascii=False)};\n"
        "if (spec.scoped && !spec.lowPaths.length) return { tool_failures: [], harness_errors: [] };\n"
        "const visCond = spec.includeInactive ? \"m.visibility IN ('visible', 'inactive')\" : \"m.visibility = 'visible'\";\n"
        "const conds = ['tr.is_error = 1', visCond];\n"
        "const args = [];\n"
        "if (spec.lowPaths.length) {\n"
        "  conds.push('LOWER(s.project_path) IN (' + spec.lowPaths.map(() => '?').join(',') + ')');\n"
        "  args.push(...spec.lowPaths);\n"
        "}\n"
        "if (spec.source) { conds.push('m.source = ?'); args.push(spec.source); }\n"
        "if (spec.toolName) { conds.push('tc.name = ?'); args.push(spec.toolName); }\n"
        "if (spec.after) { conds.push('m.timestamp >= ?'); args.push(spec.after); }\n"
        "if (spec.before) { conds.push('m.timestamp <= ?'); args.push(spec.before); }\n"
        "if (spec.domainOnly) {\n"
        "  conds.push('(tc.name IS NULL OR tc.name NOT IN (' + spec.uiTools.map(() => '?').join(',') + '))');\n"
        "  args.push(...spec.uiTools);\n"
        "}\n"
        "if (spec.query) { conds.push('INSTR(LOWER(COALESCE(tr.content, \\'\\')), LOWER(?)) > 0'); args.push(spec.query); }\n"
        "const tRows = sql(\n"
        "  'SELECT tr.session_id, s.title, s.project, tr.message_uuid, tr.tool_use_id, '\n"
        "  + 'COALESCE(tc.name, \\'unknown_tool\\') AS tool_name, m.source, m.timestamp, '\n"
        "  + 'substr(COALESCE(tr.content, \\'\\'), 1, 260) AS error_preview '\n"
        "  + 'FROM tool_results tr '\n"
        "  + 'LEFT JOIN tool_calls tc ON tc.id = tr.tool_use_id AND tc.session_id = tr.session_id '\n"
        "  + 'JOIN messages m ON m.uuid = tr.message_uuid '\n"
        "  + 'JOIN sessions s ON s.id = tr.session_id '\n"
        "  + 'WHERE ' + conds.join(' AND ') + ' ORDER BY m.timestamp DESC LIMIT ?',\n"
        "  ...args, spec.limit\n"
        ");\n"
        "let hRows = [];\n"
        "if (spec.domainOnly) {\n"
        "  const hConds = [visCond, \"(m.harness_kind = 'error' OR INSTR(COALESCE(m.text,''), 'OutOfMemoryError') > 0 \"\n"
        "    + \"OR INSTR(COALESCE(m.text,''), 'unsolved goals') > 0)\"];\n"
        "  const hArgs = [];\n"
        "  if (spec.lowPaths.length) {\n"
        "    hConds.push('LOWER(s.project_path) IN (' + spec.lowPaths.map(() => '?').join(',') + ')');\n"
        "    hArgs.push(...spec.lowPaths);\n"
        "  }\n"
        "  if (spec.source) { hConds.push('m.source = ?'); hArgs.push(spec.source); }\n"
        "  if (spec.after) { hConds.push('m.timestamp >= ?'); hArgs.push(spec.after); }\n"
        "  if (spec.before) { hConds.push('m.timestamp <= ?'); hArgs.push(spec.before); }\n"
        "  if (spec.query) { hConds.push('INSTR(LOWER(COALESCE(m.text, \\'\\')), LOWER(?)) > 0'); hArgs.push(spec.query); }\n"
        "  hRows = sql(\n"
        "    'SELECT m.session_id, s.title, s.project, m.uuid AS message_uuid, m.harness_kind, m.source, m.timestamp, '\n"
        "    + 'substr(COALESCE(m.text, \\'\\'), 1, 260) AS error_preview '\n"
        "    + 'FROM messages m JOIN sessions s ON s.id = m.session_id '\n"
        "    + 'WHERE ' + hConds.join(' AND ') + ' ORDER BY m.timestamp DESC LIMIT ?',\n"
        "    ...hArgs, Math.max(5, Math.floor(spec.limit / 2))\n"
        "  );\n"
        "}\n"
        "return { tool_failures: Array.isArray(tRows) ? tRows : [], harness_errors: Array.isArray(hRows) ? hRows : [] };\n"
    )
    run = ob._run_obelisk_script(
        "--query", js_src, stem="recall_failures", timeout=timeout, runner=runner,
        retry_on_lock=True, retry_backoff_s=retry_backoff_s, no_refresh=no_refresh, local_only=local_only,
    )
    parsed = run["parsed"]
    if not run["ok"] or not isinstance(parsed, dict):
        return {
            "available": run["available"], "ok": False, "locked": run["locked"], "elapsed_s": run["elapsed_s"],
            "count": 0, "failures": [], "harness_errors": [], "error": run["error"] or "unexpected response from obelisk --query",
        }
    tf = list(parsed.get("tool_failures") or [])
    he = list(parsed.get("harness_errors") or [])
    return {
        "available": True, "ok": True, "locked": False, "elapsed_s": run["elapsed_s"],
        "domain_only": bool(domain_only), "count": len(tf) + len(he),
        "failures": tf, "harness_errors": he, "error": None,
    }


def evaluate_error_budget(
    error_buckets: list[dict[str, Any]],
    *,
    recurrence_min_sessions: int = 3,
    cascade_sessions: int = 0,
    cascade_error_share: float = 0.0,
    board_read_to_post_ratio: float | None = None,
    max_board_ratio_slo: float = 5.0,
) -> dict[str, Any]:
    """Classify failure buckets into systemic Error-Budget breaches (`>=N` sessions) vs tolerated one-off noise (`<N`)."""
    min_sess = max(1, int(recurrence_min_sessions))
    systemic: list[dict[str, Any]] = []
    within_budget: list[dict[str, Any]] = []
    for b in error_buckets:
        if not isinstance(b, dict):
            continue
        sess_cnt = int(b.get("sessions") or 0)
        err_cnt = int(b.get("errors") or b.get("cnt") or 0)
        b_name = str(b.get("bucket") or "unknown")
        entry = {"bucket": b_name, "errors": err_cnt, "sessions": sess_cnt}
        is_crit = b_name.lower() in ("critical", "data_corruption", "false_verified_proof", "unauthorized_mutation") and err_cnt > 0
        if sess_cnt >= min_sess or is_crit:
            systemic.append(entry)
        elif err_cnt > 0:
            within_budget.append(entry)
    slo_alerts: list[str] = []
    if systemic:
        top_s = ", ".join(f"{x['bucket']}({x['errors']}e/{x['sessions']}s)" for x in systemic[:4])
        slo_alerts.append(f"SYSTEMIC_ERROR_CLASSES(>={min_sess} sessions): {top_s}")
    if cascade_sessions > 0 and cascade_error_share >= 0.50:
        slo_alerts.append(
            f"RETRY_CASCADE_CONCENTRATION: {cascade_sessions} session(s) with >=5 errors account for "
            f"{round(cascade_error_share * 100, 1)}% of tool errors"
        )
    if board_read_to_post_ratio is not None and board_read_to_post_ratio > max_board_ratio_slo:
        slo_alerts.append(
            f"CONWAY_STAR_BOARD_CHATTER: read_board/post_message={round(board_read_to_post_ratio, 2)} > {max_board_ratio_slo}"
        )
    return {
        "recurrence_min_sessions": min_sess,
        "budget_healthy": not systemic and not slo_alerts,
        "systemic_breaches": systemic,
        "within_budget_noise": within_budget,
        "slo_alerts": slo_alerts,
    }


def recall_telemetry(
    *,
    days: int = 30,
    project_path: str | None = None,
    global_scope: bool = False,
    recurrence_min_sessions: int = 3,
    no_refresh: bool = True,
    local_only: bool = False,
    timeout: int = 90,
    runner=subprocess.run,
    retry_backoff_s: float = 0.6,
) -> dict[str, Any]:
    """Zero-LLM Data-Science Telemetry & Error-Budget report over Obelisk 1.0."""
    ob = _ob()
    low_paths = [] if global_scope else [v.lower() for v in ob._path_variants(project_path)]
    cutoff = (
        (_dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(days=max(1, int(days)))).strftime("%Y-%m-%dT%H:%M:%SZ")
        if int(days) > 0
        else None
    )
    spec = {
        "lowPaths": low_paths,
        "scoped": bool(not global_scope and project_path),
        "after": cutoff,
    }
    js_src = (
        f"const spec = {json.dumps(spec, ensure_ascii=False)};\n"
        "if (spec.scoped && !spec.lowPaths.length) return { empty_scope: true };\n"
        "const sConds = ['1=1']; const sArgs = [];\n"
        "if (spec.lowPaths.length) {\n"
        "  sConds.push('LOWER(s.project_path) IN (' + spec.lowPaths.map(() => '?').join(',') + ')');\n"
        "  sArgs.push(...spec.lowPaths);\n"
        "}\n"
        "if (spec.after) { sConds.push('COALESCE(s.ended_at, s.started_at) >= ?'); sArgs.push(spec.after); }\n"
        "const w = sConds.join(' AND ');\n"
        "const bySource = sql(\n"
        "  'SELECT s.source, COUNT(DISTINCT s.id) AS sessions, SUM(s.message_count) AS messages '\n"
        "  + 'FROM sessions s WHERE ' + w + ' GROUP BY s.source ORDER BY messages DESC', ...sArgs\n"
        ");\n"
        "const eConds = ['tr.is_error = 1', ...sConds];\n"
        "const eArgs = [...sArgs];\n"
        "if (spec.after) { eConds.push('m.timestamp >= ?'); eArgs.push(spec.after); }\n"
        "const buckets = sql(\n"
        "  \"SELECT CASE \"\n"
        "  + \"WHEN LOWER(tr.content) LIKE '%timed out%' OR LOWER(tr.content) LIKE '%timeout%' THEN 'timeout_or_hang' \"\n"
        "  + \"WHEN LOWER(tr.content) LIKE '%no such file%' OR LOWER(tr.content) LIKE '%not found%' OR LOWER(tr.content) LIKE '%modulenotfounderror%' THEN 'missing_file_or_module' \"\n"
        "  + \"WHEN LOWER(tr.content) LIKE '%target%' AND LOWER(tr.content) LIKE '%match%' OR LOWER(tr.content) LIKE '%modified since read%' THEN 'edit_target_mismatch' \"\n"
        "  + \"WHEN LOWER(tr.content) LIKE '%parsererror%' OR LOWER(tr.content) LIKE '%syntaxerror%' THEN 'shell_quoting_syntax' \"\n"
        "  + \"WHEN LOWER(tr.content) LIKE '%locked%' OR LOWER(tr.content) LIKE '%permission denied%' THEN 'lock_or_permission' \"\n"
        "  + \"WHEN LOWER(tr.content) LIKE '%rate limit%' OR LOWER(tr.content) LIKE '%quota%' OR LOWER(tr.content) LIKE '%429%' OR LOWER(tr.content) LIKE '%503%' THEN 'quota_or_auth' \"\n"
        "  + \"ELSE 'other_command_exit' END AS bucket, \"\n"
        "  + 'COUNT(*) AS errors, COUNT(DISTINCT tr.session_id) AS sessions '\n"
        "  + 'FROM tool_results tr JOIN messages m ON m.uuid = tr.message_uuid JOIN sessions s ON s.id = tr.session_id '\n"
        "  + 'WHERE ' + eConds.join(' AND ') + ' GROUP BY bucket ORDER BY errors DESC', ...eArgs\n"
        ");\n"
        "const casc = sql(\n"
        "  'SELECT COUNT(*) AS cascade_sessions, COALESCE(SUM(c), 0) AS cascade_errors FROM ('\n"
        "  + 'SELECT tr.session_id, COUNT(*) AS c FROM tool_results tr JOIN messages m ON m.uuid = tr.message_uuid '\n"
        "  + 'JOIN sessions s ON s.id = tr.session_id WHERE ' + eConds.join(' AND ') + ' GROUP BY tr.session_id HAVING c >= 5)',\n"
        "  ...eArgs\n"
        ");\n"
        "const hStats = sql(\n"
        "  \"SELECT SUM(CASE WHEN m.harness_kind = 'compaction' THEN 1 ELSE 0 END) AS compactions, \"\n"
        "  + \"SUM(CASE WHEN m.harness_kind = 'error' THEN 1 ELSE 0 END) AS harness_errors, \"\n"
        "  + \"SUM(CASE WHEN m.visibility = 'inactive' THEN 1 ELSE 0 END) AS inactive_rows \"\n"
        "  + 'FROM messages m JOIN sessions s ON s.id = m.session_id WHERE ' + w, ...sArgs\n"
        ");\n"
        "const chatter = sql(\n"
        "  \"SELECT SUM(CASE WHEN tc.name = 'read_board' THEN 1 ELSE 0 END) AS read_board, \"\n"
        "  + \"SUM(CASE WHEN tc.name = 'post_message' THEN 1 ELSE 0 END) AS post_message, \"\n"
        "  + \"SUM(CASE WHEN tc.name = 'swarm_wait' THEN 1 ELSE 0 END) AS swarm_wait \"\n"
        "  + 'FROM tool_calls tc JOIN sessions s ON s.id = tc.session_id WHERE ' + w, ...sArgs\n"
        ");\n"
        "return { by_source: bySource, buckets, cascade: (casc && casc[0]) || {}, harness: (hStats && hStats[0]) || {}, chatter: (chatter && chatter[0]) || {} };\n"
    )
    run = ob._run_obelisk_script(
        "--query", js_src, stem="recall_telemetry", timeout=timeout, runner=runner,
        retry_on_lock=True, retry_backoff_s=retry_backoff_s, no_refresh=no_refresh, local_only=local_only,
    )
    parsed = run["parsed"]
    if not run["ok"] or not isinstance(parsed, dict):
        return {
            "available": run["available"], "ok": False, "locked": run["locked"], "elapsed_s": run["elapsed_s"],
            "error": run["error"] or "unexpected response from obelisk --query",
        }
    buckets = list(parsed.get("buckets") or [])
    tot_errs = sum(int(b.get("errors") or 0) for b in buckets if isinstance(b, dict))
    casc = parsed.get("cascade") if isinstance(parsed.get("cascade"), dict) else {}
    casc_sess = int(casc.get("cascade_sessions") or 0)
    casc_errs = int(casc.get("cascade_errors") or 0)
    casc_share = (casc_errs / tot_errs) if tot_errs > 0 else 0.0
    chat = parsed.get("chat") or parsed.get("chatter") or {}
    rb = int(chat.get("read_board") or 0)
    pm = int(chat.get("post_message") or 0)
    ratio = (rb / pm) if pm > 0 else None
    eb = evaluate_error_budget(
        buckets,
        recurrence_min_sessions=recurrence_min_sessions,
        cascade_sessions=casc_sess,
        cascade_error_share=casc_share,
        board_read_to_post_ratio=ratio,
    )
    by_src = list(parsed.get("by_source") or [])
    blind_spots = [
        "codex logs external shell/GPU/Lean errors in message text & turn_duration_ms (tool_results.is_error=1 is 0); use `rds recall failures --domain-only`"
    ] if any(str(r.get("source")) == "codex" for r in by_src if isinstance(r, dict)) else []
    return {
        "schema": "rds.obelisk_telemetry.v1",
        "available": True,
        "ok": True,
        "elapsed_s": run["elapsed_s"],
        "days": int(days),
        "project_path": None if global_scope else project_path,
        "total_tool_errors": tot_errs,
        "by_source": by_src,
        "error_buckets": buckets,
        "retry_cascades": {"sessions_ge5": casc_sess, "errors_in_ge5": casc_errs, "share": round(casc_share, 4)},
        "harness_events": parsed.get("harness") or {},
        "swarm_chatter": {"read_board": rb, "post_message": pm, "swarm_wait": int(chat.get("swarm_wait") or 0), "read_to_post_ratio": round(ratio, 3) if ratio is not None else None},
        "error_budget": eb,
        "observability_notes": blind_spots,
        "error": None,
    }


def _run_plain_obelisk(args: list[str], *, timeout: int = 60, runner=subprocess.run) -> tuple[int, str, str]:
    ob = _ob()
    cmd_base = ob.resolve_obelisk_cmd()
    if not cmd_base:
        return 127, "", "obelisk CLI not installed"
    try:
        proc = runner(
            [*cmd_base, *args], stdin=subprocess.DEVNULL, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=max(5, int(timeout)), check=False,
        )
        return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, "", str(exc)


def run_trace(trace_args: list[str], *, timeout: int = 90, runner=subprocess.run) -> dict[str, Any]:
    """Pass-through wrapper for `obelisk trace <export|convert|import|view> ...` (USF v1 / ATIF 1.8 / HF STS)."""
    ob = _ob()
    if not trace_args or trace_args[0] not in ("export", "convert", "import", "view", "-h", "--help"):
        return {
            "available": ob.resolve_obelisk_cmd() is not None, "ok": False,
            "error": "expected trace subcommand: export | convert | import | view",
        }
    rc, out, err = _run_plain_obelisk(["trace", *trace_args], timeout=timeout, runner=runner)
    parsed = ob._extract_json(out)
    return {
        "available": rc != 127, "ok": rc == 0, "action": trace_args[0],
        "returncode": rc, "parsed": parsed, "stdout": out[:4000],
        "error": None if rc == 0 else (err or out or f"exit {rc}")[:240],
    }


def run_compact(*, incremental: bool = False, timeout: int = 180, runner=subprocess.run) -> dict[str, Any]:
    """Wrapper for `obelisk compact [--incremental] --json`."""
    ob = _ob()
    args = ["compact", *(["--incremental"] if incremental else []), "--json"]
    return ob._run_obelisk_cli(args, timeout=timeout, runner=runner, retry_on_lock=False)


def inspect_runtime_health(*, timeout: int = 20, runner=subprocess.run) -> dict[str, Any]:
    """Inspect Obelisk 1.0.0-rc.1 CLI version, session-storage-mode, remote/serve status, and index overview."""
    ob = _ob()
    if ob.resolve_obelisk_cmd() is None:
        return {"available": False, "ok": False, "version": None, "error": "obelisk CLI not installed"}
    rc_v, ver_out, ver_err = _run_plain_obelisk(["--version"], timeout=timeout, runner=runner)
    version = ver_out.splitlines()[0].strip() if (rc_v == 0 and ver_out) else None
    rc_m, mode_out, _ = _run_plain_obelisk(["config", "session-storage-mode"], timeout=timeout, runner=runner)
    storage_mode = mode_out.splitlines()[0].strip() if (rc_m == 0 and mode_out) else "unknown"
    rem = ob._run_obelisk_cli(["remote", "status", "--json"], timeout=timeout, runner=runner, retry_on_lock=False)
    srv = ob._run_obelisk_cli(["serve", "status", "--json"], timeout=timeout, runner=runner, retry_on_lock=False)
    return {
        "available": True,
        "ok": rc_v == 0 and bool(version),
        "version": version,
        "supports_1_0": bool(version and not version.startswith("0.")),
        "session_storage_mode": storage_mode,
        "remote": rem["parsed"] if rem.get("ok") else None,
        "serve": srv["parsed"] if srv.get("ok") else None,
        "error": None if rc_v == 0 else (ver_err or ver_out or "version check failed")[:200],
    }


def recall_longitudinal(
    *,
    year: int = 2026,
    no_refresh: bool = True,
    local_only: bool = False,
    timeout: int = 90,
    runner=subprocess.run,
) -> dict[str, Any]:
    """Aggregate monthly researcher rhythm, multi-project concurrency, compactions, and tool survival."""
    ob = _ob()
    y_prefix = f"{int(year):04d}-"
    js = (
        f"const yp = {json.dumps(y_prefix)};\n"
        "const sess = sql(`SELECT substr(started_at,1,7) AS ym, COUNT(*) AS sessions, "
        "COUNT(DISTINCT COALESCE(project_path, project, 'none')) AS distinct_projects "
        "FROM sessions WHERE started_at LIKE ? AND COALESCE(source,'') != 'agy-bridge' GROUP BY ym ORDER BY ym`, yp + '%');\n"
        "const comp = sql(`SELECT substr(timestamp,1,7) AS ym, COUNT(*) AS compactions "
        "FROM messages WHERE timestamp LIKE ? AND harness_kind = 'compaction' GROUP BY ym`, yp + '%');\n"
        "const herr = sql(`SELECT substr(timestamp,1,7) AS ym, COUNT(*) AS harness_errors "
        "FROM messages WHERE timestamp LIKE ? AND harness_kind = 'error' GROUP BY ym`, yp + '%');\n"
        "return { year_prefix: yp, monthly_sessions: sess, compactions: comp, harness_errors: herr };\n"
    )
    run = ob._run_obelisk_script(
        "--query", js, stem="recall_longitudinal", timeout=timeout,
        runner=runner, retry_on_lock=True, no_refresh=no_refresh, local_only=local_only,
    )
    if not run["available"]:
        return {"available": False, "ok": False, "year": year, "months": [], "error": run["error"]}
    if not run["ok"] or not isinstance(run["parsed"], dict):
        return {"available": True, "ok": False, "year": year, "months": [], "error": run["error"]}
    p = run["parsed"]
    comp_map = {str(r.get("ym")): int(r.get("compactions") or 0) for r in (p.get("compactions") or []) if isinstance(r, dict)}
    herr_map = {str(r.get("ym")): int(r.get("harness_errors") or 0) for r in (p.get("harness_errors") or []) if isinstance(r, dict)}
    months = []
    for r in (p.get("monthly_sessions") or []):
        if not isinstance(r, dict):
            continue
        ym = str(r.get("ym") or "")
        months.append({
            "month": ym,
            "sessions": int(r.get("sessions") or 0),
            "distinct_projects": int(r.get("distinct_projects") or 0),
            "compactions": comp_map.get(ym, 0),
            "harness_errors": herr_map.get(ym, 0),
        })
    return {"available": True, "ok": True, "year": year, "elapsed_s": run["elapsed_s"], "months": months, "error": None}
