"""Cognitive Markdown sync planner and CLI subcommands extracted from `obelisk_bridge.py`."""

from __future__ import annotations

import argparse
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

import rds_profile  # noqa: E402
import rds_workspace  # noqa: E402

_PROJECT_COGNITIVE_DOCS = ("GOAL.md", "BELIEFS.md", "NOTEBOOK.md", "DECISIONS.md", "STATUS.md", "TASTE.md")
_SKIP_DIR_NAMES = frozenset({
    ".git", ".obsidian", ".trash", ".rds", ".gate_backup", ".gate_cache",
    "_数据", "_data", "node_modules", "__pycache__",
})
_SUBCOMMANDS = frozenset({
    "memories", "remember", "forget", "context", "file-history", "sync-plan",
    "failures", "messages", "telemetry", "longitudinal", "trace", "compact", "health",
})


def _ob():
    import obelisk_bridge  # noqa: E402

    return obelisk_bridge


def discover_cognitive_markdowns(
    *,
    project_root: Path | None = None,
    vault_root: Path | None = None,
    include_project: bool = True,
    include_vault: bool = True,
    max_candidates: int = 120,
) -> tuple[list[dict[str, Any]], int]:
    """Discover curated local cognitive Markdown files (project doctrine/notebooks + Vault doctrine/maps)."""
    ob = _ob()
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
        key = ob._norm_path_key(str(rp))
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
        for md in sorted(vault_root.glob("*.md")):
            _add(md, "vault_index", ["vault", md.stem])
        for sub in sorted(vault_root.iterdir()):
            if not sub.is_dir() or sub.name in _SKIP_DIR_NAMES or sub.name.startswith("."):
                continue
            low = sub.name.lower()
            is_doctrine = sub.name.startswith("01-") or low in {"doctrine", "program", "知识库", "knowledge", "理论与知识"}
            is_secondary = sub.name.startswith("02-") or "成果库" in sub.name or low in {"references", "notes", "projects", "项目", "论文", "外部参考与反前沿"}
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
    no_refresh: bool = False,
    local_only: bool = False,
    timeout: int = 90,
    runner=subprocess.run,
    retry_backoff_s: float = 0.6,
) -> dict[str, Any]:
    """Read-only reconciliation between local cognitive Markdown files and upstream Obelisk `memories`."""
    ob = _ob()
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
        "const rows = sql('SELECT id, path, summary, anchors, project, session_id, message_start, "
        "message_end, created_at FROM memories WHERE deleted_at IS NULL ORDER BY created_at DESC LIMIT 5000');\n"
        "return { total_active: total, memories: Array.isArray(rows) ? rows : [] };\n"
    )
    mem_run = ob._run_obelisk_script(
        "--query", sync_js, stem="sync_plan_memories", timeout=timeout,
        runner=runner, retry_on_lock=True, retry_backoff_s=retry_backoff_s,
        no_refresh=no_refresh, local_only=local_only,
    )
    parsed_mem = mem_run["parsed"] if isinstance(mem_run["parsed"], dict) else {}
    ob_ok = bool(mem_run["ok"] and isinstance(mem_run["parsed"], dict))
    mem_rows = ob._normalize_memory_rows(parsed_mem.get("memories"), 5000) if ob_ok else []
    total_active = int(parsed_mem.get("total_active", len(mem_rows))) if ob_ok else 0
    coverage_complete = bool(ob_ok and len(mem_rows) >= total_active)
    active_by_key: dict[str, dict[str, Any]] = {}
    stale_memories: list[dict[str, Any]] = []
    if ob_ok:
        for m in mem_rows:
            k = ob._norm_path_key(m.get("path") or "")
            if k:
                active_by_key.setdefault(k, m)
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
        k = ob._norm_path_key(c["path"])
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
    ob = _ob()

    def _mk_parser(prog: str, desc: str, *, with_read_flags: bool = True) -> argparse.ArgumentParser:
        p = argparse.ArgumentParser(prog=prog, description=desc)
        p.add_argument("--timeout", type=int, default=ob.DEFAULT_TIMEOUT_SEC)
        p.add_argument("--ai", "--json", dest="as_json", action="store_true")
        if with_read_flags:
            p.add_argument("--no-refresh", action="store_true", help="Skip index refresh for fast parallel swarm reads")
            p.add_argument("--local", dest="local_only", action="store_true", help="Force local SQLite DB when remote is configured")
        return p

    if sub == "memories":
        ap = _mk_parser("rds recall memories", "Search or list registered Obelisk markdown memories.")
        ap.add_argument("query", nargs="*")
        ap.add_argument("--project", default=None)
        ap.add_argument("--project-dir", type=Path, default=None)
        ap.add_argument("--session-id", default=None)
        ap.add_argument("--after", default=None)
        ap.add_argument("--before", default=None)
        ap.add_argument("--include-content", action="store_true", help="Inline memory file content (Obelisk 1.0)")
        ap.add_argument("--global", dest="global_scope", action="store_true")
        ap.add_argument("--limit", type=int, default=20)
        args = ap.parse_args(rest)
        proj_path = None
        if not args.global_scope and not args.project:
            ws = rds_workspace.discover_workspace(args.project_dir)
            proj_path = str(Path(args.project_dir).resolve()) if args.project_dir else ws["project_root"]
        res = ob.recall_memories(
            " ".join(args.query).strip(), project=args.project, project_path=proj_path, session_id=args.session_id,
            after=args.after, before=args.before, limit=args.limit, include_content=args.include_content,
            global_scope=args.global_scope, no_refresh=args.no_refresh, local_only=args.local_only, timeout=args.timeout,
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
        ap = _mk_parser("rds recall remember", "Register a local Markdown file in Obelisk via --attune (dry-run by default).", with_read_flags=False)
        ap.add_argument("path", type=Path)
        ap.add_argument("--summary", required=True)
        ap.add_argument("--anchor", action="append", default=[])
        ap.add_argument("--project", default=None)
        ap.add_argument("--session-id", default=None)
        ap.add_argument("--message-start", default=None)
        ap.add_argument("--message-end", default=None)
        ap.add_argument("--apply", action="store_true")
        args = ap.parse_args(rest)
        res = ob.attune_remember(
            args.path, summary=args.summary, project=args.project, session_id=args.session_id,
            message_start=args.message_start, message_end=args.message_end, anchors=args.anchor,
            apply=args.apply, timeout=args.timeout,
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
        ap = _mk_parser("rds recall forget", "Soft-archive an Obelisk memory via --attune (dry-run by default).", with_read_flags=False)
        ap.add_argument("memory_id")
        ap.add_argument("--reason", required=True)
        ap.add_argument("--apply", action="store_true")
        args = ap.parse_args(rest)
        res = ob.attune_forget(args.memory_id, reason=args.reason, apply=args.apply, timeout=args.timeout)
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
        res = ob.recall_context(
            args.uuid, include_inactive=args.include_inactive,
            raw_offset=args.raw_offset, raw_limit=args.raw_limit,
            no_refresh=args.no_refresh, local_only=args.local_only, timeout=args.timeout,
        )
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
        n_anc = len(ctx.get("parentChain") or [])
        print(f"RDS RECALL CONTEXT :: uuid={res['uuid']} role={msg.get('role')} ancestors={n_anc}\n  text: {str(msg.get('text') or '')[:220]}")
        return 0

    if sub == "file-history":
        ap = _mk_parser("rds recall file-history", "Show Obelisk tool-call history touching a file.")
        ap.add_argument("file_path", type=Path)
        ap.add_argument("--after", default=None)
        ap.add_argument("--before", default=None)
        ap.add_argument("--limit", type=int, default=30)
        ap.add_argument("--include-inactive", action="store_true")
        args = ap.parse_args(rest)
        res = ob.recall_file_history(
            args.file_path, after=args.after, before=args.before,
            limit=args.limit, include_inactive=args.include_inactive,
            no_refresh=args.no_refresh, local_only=args.local_only, timeout=args.timeout,
        )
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
        res = ob.memory_sync_plan(
            project_root=proj_root, vault_root=args.vault,
            include_project=not args.no_project, include_vault=not args.no_vault,
            max_candidates=args.max_candidates, no_refresh=args.no_refresh,
            local_only=args.local_only, timeout=args.timeout,
        )
        if args.as_json:
            return _emit_json(res)
        c = res["counts"]
        ob_state = "ok" if res["obelisk_ok"] else ("not_installed" if not res["obelisk_available"] else "error")
        print(
            f"RDS RECALL SYNC-PLAN [READ_ONLY] :: obelisk={ob_state} candidates={c['candidates']} "
            f"synced={c['synced']} unregistered={c['unregistered']} stale={c['stale_memories']}"
        )
        if res.get("error"):
            print(f"  ! obelisk_error: {res['error']}", file=sys.stderr)
        if res["obelisk_ok"] and not res.get("memory_coverage_complete", True):
            print(
                f"  ! partial memory coverage: fetched {c['fetched_obelisk_memories']}/{c['active_obelisk_memories']} active memories",
                file=sys.stderr,
            )
        for u in res["unregistered"][:10]:
            print(f"  + [unregistered/{u['category']}] {u['path']}")
        for s in res["stale_memories"][:10]:
            print(f"  - [stale/{s['id']}] {s['path']} :: {s['summary'][:90]}")
        return 0 if res["ok"] else 1

    if sub == "failures":
        ap = _mk_parser("rds recall failures", "Query Obelisk 1.0 failed tool calls & domain/harness errors.")
        ap.add_argument("query", nargs="*")
        ap.add_argument("--project", type=Path, default=None)
        ap.add_argument("--global", dest="global_scope", action="store_true")
        ap.add_argument("--source", default=None)
        ap.add_argument("--tool", dest="tool_name", default=None)
        ap.add_argument("--after", default=None)
        ap.add_argument("--before", default=None)
        ap.add_argument("--domain-only", action="store_true", help="Filter UI file-read/edit churn and include harness/OOM/Lean errors")
        ap.add_argument("--include-inactive", action="store_true")
        ap.add_argument("--limit", type=int, default=25)
        args = ap.parse_args(rest)
        ws = rds_workspace.discover_workspace(args.project)
        proj_path = str(Path(args.project).resolve()) if args.project else ws["project_root"]
        res = ob.recall_failures(
            " ".join(args.query).strip(), project_path=proj_path, source=args.source, tool_name=args.tool_name,
            after=args.after, before=args.before, domain_only=args.domain_only, include_inactive=args.include_inactive,
            limit=args.limit, global_scope=args.global_scope, no_refresh=args.no_refresh, local_only=args.local_only, timeout=args.timeout,
        )
        if args.as_json:
            return _emit_json(res)
        if not res["ok"]:
            print(f"RDS RECALL FAILURES :: error: {res.get('error')}", file=sys.stderr)
            return 1
        print(f"RDS RECALL FAILURES :: count={res['count']} domain_only={res['domain_only']} ({res['elapsed_s']}s)")
        for f in res["failures"][:15]:
            print(f"  - [{str(f.get('timestamp') or '')[:16]}] {f.get('source')}/{f.get('tool_name')}: {str(f.get('error_preview') or '')[:140]}")
        for h in res.get("harness_errors", [])[:10]:
            print(f"  * [{str(h.get('timestamp') or '')[:16]}] {h.get('source')}/harness({h.get('harness_kind')}): {str(h.get('error_preview') or '')[:140]}")
        return 0

    if sub == "messages":
        ap = _mk_parser("rds recall messages", "Bounded Obelisk 1.0 messages() window (around UUID or session).")
        ap.add_argument("--uuid", dest="msg_uuid", default=None)
        ap.add_argument("--around", default=None)
        ap.add_argument("--session-id", default=None)
        ap.add_argument("--relation", choices=("timeline", "parents"), default="timeline")
        ap.add_argument("--before-count", type=int, default=3)
        ap.add_argument("--after-count", type=int, default=3)
        ap.add_argument("--role", default=None)
        ap.add_argument("--limit", type=int, default=20)
        ap.add_argument("--include-inactive", action="store_true")
        args = ap.parse_args(rest)
        res = ob.recall_messages(
            msg_uuid=args.msg_uuid, around=args.around, session_id=args.session_id, relation=args.relation,
            before_count=args.before_count, after_count=args.after_count, role=args.role, limit=args.limit,
            include_inactive=args.include_inactive, no_refresh=args.no_refresh, local_only=args.local_only, timeout=args.timeout,
        )
        if args.as_json:
            return _emit_json(res)
        if not res["ok"]:
            print(f"RDS RECALL MESSAGES :: error: {res.get('error')}", file=sys.stderr)
            return 1
        print(f"RDS RECALL MESSAGES :: relation={res['relation']} count={res['count']} ({res['elapsed_s']}s)")
        for m in res["messages"]:
            print(f"  - [{m['timestamp'][:16]}] ({m['role']}) {m['uuid']}: {m['text'][:140]}")
        return 0

    if sub == "telemetry":
        ap = _mk_parser("rds recall telemetry", "Data-science telemetry & Error-Budget summary over Obelisk 1.0.")
        ap.add_argument("--project", type=Path, default=None)
        ap.add_argument("--global", dest="global_scope", action="store_true")
        ap.add_argument("--days", type=int, default=30)
        ap.add_argument("--min-sessions", type=int, default=3, help="Recurrence threshold for systemic Error-Budget breaches")
        ap.add_argument("--error-budget", action="store_true", help="Highlight Error-Budget status (included by default)")
        ap.add_argument("--refresh", action="store_true", help="Force index refresh before telemetry query")
        args = ap.parse_args(rest)
        ws = rds_workspace.discover_workspace(args.project)
        proj_path = str(Path(args.project).resolve()) if args.project else ws["project_root"]
        eff_no_refresh = True if not args.refresh else bool(args.no_refresh)
        res = ob.recall_telemetry(
            days=args.days, project_path=proj_path, global_scope=args.global_scope,
            recurrence_min_sessions=args.min_sessions, no_refresh=eff_no_refresh,
            local_only=args.local_only, timeout=args.timeout,
        )
        if args.as_json:
            return _emit_json(res)
        if not res["ok"]:
            print(f"RDS RECALL TELEMETRY :: error: {res.get('error')}", file=sys.stderr)
            return 1
        eb = res["error_budget"]
        st = "HEALTHY" if eb["budget_healthy"] else "BREACH"
        rc_info = res["retry_cascades"]
        print(
            f"RDS RECALL TELEMETRY [{st}] :: days={res['days']} total_errors={res['total_tool_errors']} "
            f"cascades(>={5}e)={rc_info['sessions_ge5']} ({round(rc_info['share'] * 100, 1)}%)"
        )
        for alert in eb["slo_alerts"]:
            print(f"  ! {alert}")
        return 0

    if sub == "trace":
        res = ob.run_trace(rest)
        if "--json" in rest or "--ai" in rest:
            return _emit_json(res)
        if res.get("stdout"):
            print(res["stdout"])
        elif not res["ok"]:
            print(f"RDS RECALL TRACE :: error: {res.get('error')}", file=sys.stderr)
        return 0 if res["ok"] else 1

    if sub == "compact":
        ap = _mk_parser("rds recall compact", "Compact Obelisk 1.0 SQLite index.", with_read_flags=False)
        ap.add_argument("--incremental", action="store_true")
        args = ap.parse_args(rest)
        res = ob.run_compact(incremental=args.incremental, timeout=args.timeout)
        if args.as_json:
            return _emit_json(res)
        if not res["ok"]:
            print(f"RDS RECALL COMPACT :: error: {res.get('error')}", file=sys.stderr)
            return 1
        print(f"RDS RECALL COMPACT [OK] :: {json.dumps(res.get('parsed'), ensure_ascii=False)}")
        return 0

    if sub == "longitudinal":
        ap = _mk_parser("rds recall longitudinal", "Monthly longitudinal researcher rhythm, concurrency & compaction telemetry.")
        ap.add_argument("--year", type=int, default=2026)
        args = ap.parse_args(rest)
        res = ob.recall_longitudinal(year=args.year, no_refresh=args.no_refresh, local_only=args.local_only, timeout=args.timeout)
        if args.as_json:
            return _emit_json(res)
        if not res["ok"]:
            print(f"RDS RECALL LONGITUDINAL :: error: {res.get('error')}", file=sys.stderr)
            return 1
        print(f"RDS RECALL LONGITUDINAL [{args.year}] :: months={len(res['months'])} ({res.get('elapsed_s')}s)")
        for m in res["months"]:
            print(f"  {m['month']}: sessions={m['sessions']} projects={m['distinct_projects']} compactions={m['compactions']} errs={m['harness_errors']}")
        return 0

    if sub == "health":
        ap = _mk_parser("rds recall health", "Inspect Obelisk 1.0 runtime version, storage mode, remote & serve status.", with_read_flags=False)
        args = ap.parse_args(rest)
        res = ob.inspect_runtime_health(timeout=args.timeout)
        if args.as_json:
            return _emit_json(res)
        if not res["ok"]:
            print(f"RDS RECALL HEALTH [UNAVAILABLE] :: {res.get('error')}", file=sys.stderr)
            return 1
        rem_cfg = bool((res.get("remote") or {}).get("configured"))
        srv_run = bool((res.get("serve") or {}).get("running"))
        print(
            f"RDS RECALL HEALTH [OK] :: version={res['version']} storage_mode={res['session_storage_mode']} "
            f"remote_configured={rem_cfg} serve_running={srv_run}"
        )
        return 0
    return 2


def main(argv: list[str] | None = None) -> int:
    ob = _ob()
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv and raw_argv[0] in _SUBCOMMANDS:
        return _main_subcommand(raw_argv[0], raw_argv[1:])
    if raw_argv and raw_argv[0] == "--":
        raw_argv = raw_argv[1:]

    ap = argparse.ArgumentParser(
        description=(
            "Bridge to upstream Obelisk 1.0 CLI: session search/recent plus subcommands: "
            "memories | remember | forget | context | file-history | sync-plan | "
            "failures | messages | telemetry | trace | compact | health."
        )
    )
    ap.add_argument("query", nargs="*", help="Search keywords (omit to list recent project sessions & memories)")
    ap.add_argument("--project", type=Path, default=None, help="Project directory (default: auto-discovered workspace)")
    ap.add_argument("--global", dest="global_scope", action="store_true", help="Search across all indexed projects")
    ap.add_argument("--limit", type=int, default=5, help="Max hits or sessions to return (default: 5)")
    ap.add_argument("--after", default=None, help="Optional ISO timestamp lower bound")
    ap.add_argument("--before", default=None, help="Optional ISO timestamp upper bound")
    ap.add_argument("--source", default=None, help="Optional provider source filter (e.g. codex, antigravity, claude)")
    ap.add_argument("--no-refresh", action="store_true", help="Skip index refresh for fast parallel swarm reads")
    ap.add_argument("--local", dest="local_only", action="store_true", help="Force local SQLite DB when remote is configured")
    ap.add_argument("--timeout", type=int, default=ob.DEFAULT_TIMEOUT_SEC, help="CLI timeout in seconds")
    ap.add_argument("--ai", "--json", dest="as_json", action="store_true", help="Emit compact machine-readable JSON")
    args = ap.parse_args(raw_argv)

    ws = rds_workspace.discover_workspace(args.project)
    proj_path = str(Path(args.project).resolve()) if args.project else ws["project_root"]
    q_text = " ".join(args.query).strip()
    if q_text:
        res = ob.recall_search(
            q_text, project_path=proj_path, limit=args.limit,
            after=args.after, before=args.before, source=args.source,
            global_scope=args.global_scope, no_refresh=args.no_refresh,
            local_only=args.local_only, timeout=args.timeout,
        )
    else:
        res = ob.recall_recent(
            project_path=proj_path, limit=args.limit, source=args.source,
            global_scope=args.global_scope, no_refresh=args.no_refresh,
            local_only=args.local_only, timeout=args.timeout,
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
