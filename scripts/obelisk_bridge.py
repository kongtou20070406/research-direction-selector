"""Zero-friction bridge from `rds recall` / `rds kb` to the public Obelisk CLI (0-token, stdlib-only).

Always invokes the public `obelisk` CLI (`--search` / `--query`) — never bypasses index refresh
or opens SQLite directly — and resolves Windows `obelisk.CMD` to `[node, obelisk.js]` directly so
timeouts and stdio behave deterministically. Keeps PreInvocation briefs tiny by shifting episodic
cross-session recovery to a 1-line on-demand command (`rds recall [query]`).
"""

from __future__ import annotations

import argparse
import json
import os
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
import rds_workspace  # noqa: E402

DEFAULT_TIMEOUT_SEC = 45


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
    text = (stdout or "").strip()
    if not text:
        return None
    for idx, ch in enumerate(text):
        if ch in "{[":
            try:
                return json.loads(text[idx:])
            except ValueError:
                continue
    return None


def _path_variants(project_path: str | None) -> list[str]:
    if not project_path or not project_path.strip():
        return []
    raw = str(Path(project_path).resolve())
    fwd = raw.replace("\\", "/")
    bwd = raw.replace("/", "\\")
    out: list[str] = []
    for cand in (raw, fwd, bwd, raw.rstrip("\\/"), fwd.rstrip("/"), bwd.rstrip("\\")):
        if cand and cand not in out:
            out.append(cand)
    return out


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
) -> dict[str, Any]:
    """Run a bounded project-scoped search via the public `obelisk --search` CLI."""
    cmd_base = resolve_obelisk_cmd()
    if not cmd_base:
        return {
            "available": False, "ok": False, "query": query, "project_path": project_path,
            "count": 0, "hits": [], "error": "obelisk CLI not installed (install via: npm install -g @obelisk-apps/cli)",
        }
    nonce = f"obq-rds-{uuid.uuid4().hex[:10]}"
    cmd = [
        *cmd_base, "--search", query,
        "--limit", str(max(1, int(limit))),
        "--snippet-tokens", str(max(8, int(snippet_tokens))),
        "--context-limit", str(max(0, min(6, int(context_limit)))),
        "--nonce", nonce,
    ]
    if not global_scope and project_path:
        cmd.extend(["--project-path", str(Path(project_path).resolve())])
    if after:
        cmd.extend(["--after", after])
    t0 = time.time()
    try:
        proc = runner(
            cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=max(5, int(timeout)), check=False,
        )
    except subprocess.TimeoutExpired:
        return {
            "available": True, "ok": False, "elapsed_s": round(time.time() - t0, 2),
            "query": query, "project_path": project_path, "count": 0, "hits": [],
            "error": f"obelisk --search timed out after {timeout}s (index refresh may be running on a large DB)",
        }
    except OSError as exc:
        return {
            "available": True, "ok": False, "elapsed_s": round(time.time() - t0, 2),
            "query": query, "project_path": project_path, "count": 0, "hits": [], "error": str(exc),
        }

    elapsed = round(time.time() - t0, 2)
    parsed = _extract_json(proc.stdout)
    if proc.returncode != 0 and parsed is None:
        err = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()[:240]
        return {
            "available": True, "ok": False, "elapsed_s": elapsed,
            "query": query, "project_path": project_path, "count": 0, "hits": [], "error": err,
        }
    hits = _normalize_search_hits(parsed, max(1, int(limit)))
    return {
        "available": True, "ok": True, "elapsed_s": elapsed,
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
) -> dict[str, Any]:
    """Return recent project sessions & approved memories via the public `obelisk --query` CLI."""
    cmd_base = resolve_obelisk_cmd()
    if not cmd_base:
        return {
            "available": False, "ok": False, "project_path": project_path,
            "sessions": [], "memories": [], "error": "obelisk CLI not installed",
        }
    variants = [] if global_scope else _path_variants(project_path)
    lim = max(1, min(20, int(limit)))
    js_src = (
        f"const paths = {json.dumps(variants, ensure_ascii=False)};\n"
        f"const lim = {lim};\n"
        "const rows = paths.length\n"
        "  ? sql('SELECT id, title, project_path, ended_at, message_count FROM sessions WHERE project_path IN (' + paths.map(() => '?').join(',') + ') ORDER BY ended_at DESC, id DESC LIMIT ?', ...paths, lim)\n"
        "  : sql('SELECT id, title, project_path, ended_at, message_count FROM sessions ORDER BY ended_at DESC, id DESC LIMIT ?', lim);\n"
        "const mems = typeof memories === 'function' ? memories(5) : [];\n"
        "return { sessions: rows, memories: Array.isArray(mems) ? mems.slice(0, 5) : [] };\n"
    )
    qdir = Path(tempfile.mkdtemp(prefix=f"obq_rds_{uuid.uuid4().hex[:8]}_"))
    qfile = qdir / "recall_recent.mjs"
    qfile.write_text(js_src, encoding="utf-8")
    t0 = time.time()
    try:
        proc = runner(
            [*cmd_base, "--query", str(qfile)],
            stdin=subprocess.DEVNULL, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=max(5, int(timeout)), check=False,
        )
    except subprocess.TimeoutExpired:
        return {
            "available": True, "ok": False, "elapsed_s": round(time.time() - t0, 2),
            "project_path": project_path, "sessions": [], "memories": [],
            "error": f"obelisk --query timed out after {timeout}s",
        }
    except OSError as exc:
        return {
            "available": True, "ok": False, "elapsed_s": round(time.time() - t0, 2),
            "project_path": project_path, "sessions": [], "memories": [], "error": str(exc),
        }
    finally:
        shutil.rmtree(qdir, ignore_errors=True)

    elapsed = round(time.time() - t0, 2)
    parsed = _extract_json(proc.stdout)
    if not isinstance(parsed, dict):
        err = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()[:240]
        return {
            "available": True, "ok": False, "elapsed_s": elapsed,
            "project_path": project_path, "sessions": [], "memories": [], "error": err,
        }
    return {
        "available": True, "ok": True, "elapsed_s": elapsed,
        "project_path": None if global_scope else project_path,
        "sessions": parsed.get("sessions") or [],
        "memories": parsed.get("memories") or [],
        "error": None,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("query", nargs="*", help="Search keywords (omit to list recent project sessions & memories)")
    ap.add_argument("--project", type=Path, default=None, help="Project directory (default: auto-discovered workspace)")
    ap.add_argument("--global", dest="global_scope", action="store_true", help="Search across all indexed projects")
    ap.add_argument("--limit", type=int, default=5, help="Max hits or sessions to return (default: 5)")
    ap.add_argument("--after", default=None, help="Optional ISO timestamp lower bound")
    ap.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT_SEC, help="CLI timeout in seconds")
    ap.add_argument("--ai", "--json", dest="as_json", action="store_true", help="Emit compact machine-readable JSON")
    args = ap.parse_args(argv)

    ws = rds_workspace.discover_workspace(args.project)
    proj_path = str(Path(args.project).resolve()) if args.project else ws["project_root"]
    q_text = " ".join(args.query).strip()
    res = (
        recall_search(q_text, project_path=proj_path, limit=args.limit, after=args.after, global_scope=args.global_scope, timeout=args.timeout)
        if q_text
        else recall_recent(project_path=proj_path, limit=args.limit, global_scope=args.global_scope, timeout=args.timeout)
    )
    if args.as_json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1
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
