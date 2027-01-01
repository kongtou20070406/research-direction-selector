"""SQLite WAL state store, write-scope collision engine, and Git worktree archival for RDS Swarm (0-token, stdlib-only)."""

from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any

from rds.kernel import fs as _fs

sys.dont_write_bytecode = True

_WIN_NO_WINDOW = _fs.WIN_NO_WINDOW

WORKERS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS workers (
    swarm_id TEXT NOT NULL REFERENCES swarms(swarm_id) ON DELETE CASCADE,
    worker_name TEXT NOT NULL,
    wave INTEGER NOT NULL CHECK (wave >= 1),
    parent_workers TEXT NOT NULL DEFAULT '[]',
    state TEXT NOT NULL CHECK (state IN ('working', 'waiting', 'suspended', 'done', 'pruned', 'failed', 'killed')),
    workspace_mode TEXT NOT NULL CHECK (workspace_mode IN ('inherit', 'share', 'branch')),
    workdir TEXT NOT NULL, branch TEXT, pid INTEGER, child_pid INTEGER,
    model TEXT NOT NULL, brief TEXT NOT NULL, gist TEXT,
    artifact_paths TEXT NOT NULL DEFAULT '[]',
    verifier_status TEXT NOT NULL DEFAULT 'pending' CHECK (verifier_status IN ('pending', 'running', 'passed', 'failed', 'skipped')),
    verifier_returncode INTEGER, verifier_metric_json TEXT,
    elapsed_sec REAL NOT NULL DEFAULT 0, returncode INTEGER, error TEXT,
    request_id TEXT, launch_id TEXT, resume_count INTEGER NOT NULL DEFAULT 0,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    write_enabled INTEGER NOT NULL DEFAULT 0 CHECK (write_enabled IN (0, 1)),
    verify_cmd TEXT, timeout_sec INTEGER,
    tombstone_ids TEXT NOT NULL DEFAULT '[]', pending_mentions TEXT NOT NULL DEFAULT '[]',
    harness TEXT NOT NULL DEFAULT 'pi', harness_session_id TEXT, parent_call_id TEXT,
    depth INTEGER NOT NULL DEFAULT 1, max_depth INTEGER NOT NULL DEFAULT 3,
    token_budget INTEGER NOT NULL DEFAULT 0, tokens_used INTEGER NOT NULL DEFAULT 0,
    context_refs_json TEXT NOT NULL DEFAULT '[]',
    auto_rework_max INTEGER NOT NULL DEFAULT 0, auto_rework_count INTEGER NOT NULL DEFAULT 0,
    suspend_on_finish INTEGER NOT NULL DEFAULT 0 CHECK (suspend_on_finish IN (0, 1)),
    last_verifier_stderr TEXT, last_output_path TEXT, last_heartbeat_at REAL, last_line TEXT,
    fast_mode INTEGER, effort TEXT NOT NULL DEFAULT '', ir_contract TEXT NOT NULL DEFAULT '',
    owned_paths_json TEXT NOT NULL DEFAULT '[]', protect_paths_json TEXT NOT NULL DEFAULT '[]',
    capability_tier TEXT NOT NULL DEFAULT '', auto_escalate INTEGER NOT NULL DEFAULT 0 CHECK (auto_escalate IN (0, 1)),
    created_at REAL NOT NULL, started_at REAL, finished_at REAL, updated_at REAL NOT NULL,
    PRIMARY KEY (swarm_id, worker_name), UNIQUE (swarm_id, request_id)
);
"""

SCHEMA_SQL = (
    """
CREATE TABLE IF NOT EXISTS swarms (
    swarm_id TEXT PRIMARY KEY, title TEXT NOT NULL, project_root TEXT NOT NULL,
    base_ref TEXT NOT NULL, workspace_root TEXT NOT NULL,
    default_model TEXT NOT NULL, default_harness TEXT NOT NULL DEFAULT 'pi',
    default_workspace_mode TEXT NOT NULL CHECK (default_workspace_mode IN ('inherit', 'share', 'branch')),
    max_parallel INTEGER NOT NULL CHECK (max_parallel > 0),
    max_workers INTEGER NOT NULL CHECK (max_workers > 0),
    default_max_depth INTEGER NOT NULL DEFAULT 3,
    default_token_budget INTEGER NOT NULL DEFAULT 0, global_token_budget INTEGER NOT NULL DEFAULT 0,
    default_fast INTEGER, default_effort TEXT NOT NULL DEFAULT '', ir_contract TEXT NOT NULL DEFAULT '',
    timeout_sec INTEGER NOT NULL CHECK (timeout_sec > 0), verify_cmd TEXT,
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'finalized')),
    revision INTEGER NOT NULL DEFAULT 0, request_id TEXT UNIQUE,
    created_at REAL NOT NULL, updated_at REAL NOT NULL
);
"""
    + WORKERS_TABLE_SQL
    + """
CREATE TABLE IF NOT EXISTS board_posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    swarm_id TEXT NOT NULL REFERENCES swarms(swarm_id) ON DELETE CASCADE,
    worker_name TEXT, author TEXT NOT NULL DEFAULT 'coordinator',
    kind TEXT NOT NULL CHECK (kind IN ('gist', 'status', 'verifier', 'system')),
    body TEXT NOT NULL, mentions TEXT NOT NULL DEFAULT '[]',
    artifact_paths TEXT NOT NULL DEFAULT '[]', created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS a2a_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    swarm_id TEXT NOT NULL REFERENCES swarms(swarm_id) ON DELETE CASCADE,
    from_worker TEXT NOT NULL, to_worker TEXT NOT NULL, message TEXT NOT NULL,
    context_refs_json TEXT NOT NULL DEFAULT '[]',
    delivered INTEGER NOT NULL DEFAULT 0 CHECK (delivered IN (0, 1)),
    claimed_by TEXT, claimed_at REAL, created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS rpc_requests (
    scope TEXT NOT NULL, request_id TEXT NOT NULL, result_json TEXT NOT NULL,
    created_at REAL NOT NULL, PRIMARY KEY (scope, request_id)
);
CREATE TABLE IF NOT EXISTS tombstones (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    swarm_id TEXT NOT NULL REFERENCES swarms(swarm_id) ON DELETE CASCADE,
    branch TEXT NOT NULL, reason TEXT NOT NULL, evidence TEXT NOT NULL,
    do_not_retry INTEGER NOT NULL DEFAULT 1 CHECK (do_not_retry IN (0, 1)),
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    created_by TEXT NOT NULL DEFAULT 'coordinator', created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_workers_active ON workers(swarm_id, state);
CREATE INDEX IF NOT EXISTS idx_workers_wave ON workers(swarm_id, wave);
CREATE INDEX IF NOT EXISTS idx_board_cursor ON board_posts(swarm_id, id);
CREATE INDEX IF NOT EXISTS idx_a2a_target ON a2a_messages(swarm_id, to_worker, delivered, id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_tombstone_active_branch ON tombstones(swarm_id, branch) WHERE active = 1;
"""
)

_SWARM_MIGRATION_COLS: tuple[tuple[str, str], ...] = (
    ("default_harness", "TEXT NOT NULL DEFAULT 'pi'"),
    ("default_max_depth", "INTEGER NOT NULL DEFAULT 3"),
    ("default_token_budget", "INTEGER NOT NULL DEFAULT 0"),
    ("global_token_budget", "INTEGER NOT NULL DEFAULT 0"),
    ("default_fast", "INTEGER"),
    ("default_effort", "TEXT NOT NULL DEFAULT ''"),
    ("ir_contract", "TEXT NOT NULL DEFAULT ''"),
)
_WORKER_MIGRATION_COLS: tuple[tuple[str, str], ...] = (
    ("harness", "TEXT NOT NULL DEFAULT 'pi'"),
    ("harness_session_id", "TEXT"),
    ("parent_call_id", "TEXT"),
    ("depth", "INTEGER NOT NULL DEFAULT 1"),
    ("max_depth", "INTEGER NOT NULL DEFAULT 3"),
    ("token_budget", "INTEGER NOT NULL DEFAULT 0"),
    ("tokens_used", "INTEGER NOT NULL DEFAULT 0"),
    ("context_refs_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("auto_rework_max", "INTEGER NOT NULL DEFAULT 0"),
    ("auto_rework_count", "INTEGER NOT NULL DEFAULT 0"),
    ("suspend_on_finish", "INTEGER NOT NULL DEFAULT 0"),
    ("last_verifier_stderr", "TEXT"),
    ("last_output_path", "TEXT"),
    ("last_heartbeat_at", "REAL"),
    ("last_line", "TEXT"),
    ("fast_mode", "INTEGER"),
    ("effort", "TEXT NOT NULL DEFAULT ''"),
    ("ir_contract", "TEXT NOT NULL DEFAULT ''"),
    ("owned_paths_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("protect_paths_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("capability_tier", "TEXT NOT NULL DEFAULT ''"),
    ("auto_escalate", "INTEGER NOT NULL DEFAULT 0"),
)
_A2A_MIGRATION_COLS: tuple[tuple[str, str], ...] = (("claimed_by", "TEXT"), ("claimed_at", "REAL"))
_MENTION_RE = re.compile(r"(?<![A-Za-z0-9_])@([A-Za-z0-9][A-Za-z0-9_-]{0,47})\b")
_WORKER_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,47}$")

ALL_STATES = ("working", "waiting", "suspended", "done", "pruned", "failed", "killed")
ACTIVE_STATES = ("working", "waiting")
RESUMABLE_STATES = ("suspended", "done")
TERMINAL_STATES = ("pruned", "failed", "killed")


def default_db_path(project_root: Path) -> Path:
    return project_root.resolve() / ".gate_cache" / "pi_swarm" / "swarm.db"


def new_swarm_id() -> str:
    return f"sw_{secrets.token_hex(6)}"


def new_launch_id() -> str:
    return f"ln_{secrets.token_hex(6)}"


def valid_worker_name(name: str) -> bool:
    return bool(_WORKER_NAME_RE.fullmatch((name or "").strip()))


def extract_mentions(body: str) -> list[str]:
    seen: list[str] = []
    for m in _MENTION_RE.finditer(body or ""):
        if (tok := m.group(1)) not in seen:
            seen.append(tok)
    return seen


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(r["name"]) for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _rebuild_workers_with_suspended_check(conn: sqlite3.Connection) -> None:
    """Upgrade legacy `workers` table inside an active migration transaction while preserving all rows."""
    existing_cols = [str(r["name"]) for r in conn.execute("PRAGMA table_info(workers)").fetchall()]
    new_ddl = WORKERS_TABLE_SQL.replace("CREATE TABLE IF NOT EXISTS workers", "CREATE TABLE workers__v82829", 1)
    conn.execute("DROP TABLE IF EXISTS workers__v82829")
    conn.execute(new_ddl)
    new_cols = _table_columns(conn, "workers__v82829")
    col_csv = ", ".join(c for c in existing_cols if c in new_cols)
    conn.execute(f"INSERT INTO workers__v82829 ({col_csv}) SELECT {col_csv} FROM workers")
    conn.execute("DROP TABLE workers")
    conn.execute("ALTER TABLE workers__v82829 RENAME TO workers")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_workers_active ON workers(swarm_id, state)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_workers_wave ON workers(swarm_id, wave)")


def _needs_migration(conn: sqlite3.Connection) -> bool:
    for table, spec in (("swarms", _SWARM_MIGRATION_COLS), ("workers", _WORKER_MIGRATION_COLS), ("a2a_messages", _A2A_MIGRATION_COLS)):
        cols = _table_columns(conn, table)
        if any(c not in cols for c, _ in spec):
            return True
    ddl_row = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='workers'").fetchone()
    if ddl_row and "'suspended'" not in str(ddl_row["sql"] or ""):
        return True
    return conn.execute("SELECT name FROM sqlite_master WHERE type='index' AND name='idx_workers_parent_call'").fetchone() is None


def migrate_schema(conn: sqlite3.Connection, *, in_tx: bool = False) -> None:
    """Atomically & idempotently migrate legacy swarm databases inside one write transaction."""
    if not in_tx and not _needs_migration(conn):
        return
    if not in_tx:
        conn.execute("PRAGMA foreign_keys = OFF;")
        conn.execute("BEGIN IMMEDIATE")
    try:
        sw_cols = _table_columns(conn, "swarms")
        for col, ddl in _SWARM_MIGRATION_COLS:
            if col not in sw_cols:
                conn.execute(f"ALTER TABLE swarms ADD COLUMN {col} {ddl}")
        ddl_row = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='workers'").fetchone()
        if ddl_row and "'suspended'" not in str(ddl_row["sql"] or ""):
            _rebuild_workers_with_suspended_check(conn)
        for table, spec in (("workers", _WORKER_MIGRATION_COLS), ("a2a_messages", _A2A_MIGRATION_COLS)):
            cols = _table_columns(conn, table)
            for col, ddl in spec:
                if col not in cols:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_workers_parent_call ON workers(swarm_id, parent_call_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_a2a_target ON a2a_messages(swarm_id, to_worker, delivered, id)")
        fk_bad = conn.execute("PRAGMA foreign_key_check").fetchall()
        if fk_bad:
            raise sqlite3.IntegrityError(f"foreign_key_check failed after migration ({len(fk_bad)} violation(s))")
        if not in_tx:
            conn.execute("COMMIT")
    except BaseException:
        if not in_tx and conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        if not in_tx:
            conn.execute("PRAGMA foreign_keys = ON;")


def connect(db_path: Path) -> sqlite3.Connection:
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=10.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 10000;")
    for attempt in range(5):
        try:
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("PRAGMA foreign_keys = ON;")
            conn.executescript(SCHEMA_SQL)
            migrate_schema(conn, in_tx=False)
            break
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc).lower() or attempt == 4:
                conn.close()
                raise
            time.sleep(0.05 * (attempt + 1))
    return conn


def _loads_json(raw: str | None, fallback: Any) -> Any:
    if not raw:
        return fallback
    try:
        val = json.loads(raw)
        return val if isinstance(val, type(fallback)) else fallback
    except ValueError:
        return fallback


def worker_projection(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    d = dict(row)
    return {
        "worker_name": d["worker_name"], "wave": int(d["wave"]),
        "parent_workers": _loads_json(d.get("parent_workers"), []),
        "parent_call_id": d.get("parent_call_id"),
        "depth": int(d.get("depth") or 1), "max_depth": int(d.get("max_depth") or 3),
        "state": d["state"], "harness": str(d.get("harness") or "pi"),
        "harness_session_id": d.get("harness_session_id"),
        "workspace_mode": d["workspace_mode"], "workdir": d["workdir"], "branch": d.get("branch"),
        "pid": d.get("pid"), "child_pid": d.get("child_pid"),
        "model": d["model"], "brief": d["brief"],
        "ir_contract": str(d.get("ir_contract") or ""),
        "owned_paths": _loads_json(d.get("owned_paths_json"), []),
        "protect_paths": _loads_json(d.get("protect_paths_json"), []),
        "capability_tier": str(d.get("capability_tier") or ""),
        "auto_escalate": bool(int(d.get("auto_escalate") or 0)),
        "gist": d.get("gist"),
        "artifact_paths": _loads_json(d.get("artifact_paths"), []),
        "context_refs": _loads_json(d.get("context_refs_json"), []),
        "last_output_path": d.get("last_output_path"),
        "verifier_status": d.get("verifier_status") or "pending",
        "verifier_returncode": d.get("verifier_returncode"),
        "verifier_metrics": _loads_json(d.get("verifier_metric_json"), {}),
        "token_budget": int(d.get("token_budget") or 0),
        "tokens_used": int(d.get("tokens_used") or 0),
        "auto_rework_max": int(d.get("auto_rework_max") or 0),
        "auto_rework_count": int(d.get("auto_rework_count") or 0),
        "suspend_on_finish": bool(int(d.get("suspend_on_finish") or 0)),
        "elapsed_sec": round(float(d.get("elapsed_sec") or 0.0), 3),
        "last_heartbeat_at": float(d["last_heartbeat_at"]) if d.get("last_heartbeat_at") is not None else None,
        "last_line": d.get("last_line"), "error": d.get("error"),
        "resume_count": int(d.get("resume_count") or 0),
    }


def board_projection(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    d = dict(row)
    return {
        "id": int(d["id"]), "worker_name": d.get("worker_name"), "author": d["author"],
        "kind": d["kind"], "body": d["body"], "mentions": _loads_json(d.get("mentions"), []),
        "artifact_paths": _loads_json(d.get("artifact_paths"), []), "created_at": float(d["created_at"]),
    }


def tombstone_projection(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    d = dict(row)
    return {
        "id": int(d["id"]), "branch": d["branch"], "reason": d["reason"], "evidence": d["evidence"],
        "do_not_retry": bool(d["do_not_retry"]), "active": bool(d["active"]),
        "created_by": d["created_by"], "created_at": float(d["created_at"]),
    }


def normalize_write_scopes(raw_scopes: Any) -> list[str]:
    if not raw_scopes:
        return []
    items = [raw_scopes] if isinstance(raw_scopes, str) else list(raw_scopes)
    out: list[str] = []
    for item in items:
        for tok in str(item or "").split(","):
            s = tok.strip().replace("\\", "/").strip("/")
            if s and s not in out:
                out.append(s)
    return out


def _parse_glob_tokens(seg: str) -> list[tuple[str, str]]:
    toks: list[tuple[str, str]] = []
    i, n = 0, len(seg)
    while i < n:
        c = seg[i]
        if c == "*":
            if not toks or toks[-1][0] != "star":
                toks.append(("star", "*"))
            i += 1
        elif c == "?":
            toks.append(("any", "?"))
            i += 1
        elif c == "[" and "]" in seg[i + 1 :]:
            end = seg.index("]", i + 1)
            toks.append(("set", seg[i + 1 : end]))
            i = end + 1
        else:
            toks.append(("lit", c))
            i += 1
    return toks


def _expand_char_class(raw: str) -> set[str]:
    out: set[str] = set()
    k, m = 0, len(raw)
    while k < m:
        if k + 2 < m and raw[k + 1] == "-":
            lo, hi = ord(raw[k]), ord(raw[k + 2])
            out.update(chr(c) for c in range(lo, hi + 1)) if lo <= hi else out.update((raw[k], raw[k + 2]))
            k += 3
        else:
            out.add(raw[k])
            k += 1
    return out


def _tokens_can_share_char(ta: tuple[str, str], tb: tuple[str, str]) -> bool:
    ka, va = ta
    kb, vb = tb
    if ka == "any" or kb == "any":
        return True
    if ka == "lit" and kb == "lit":
        return va == vb
    if ka == "lit" and kb == "set":
        neg = vb.startswith(("!", "^"))
        chars = _expand_char_class(vb[1:] if neg else vb)
        return (va not in chars) if neg else (va in chars)
    if ka == "set" and kb == "lit":
        return _tokens_can_share_char(tb, ta)
    neg_a, neg_b = va.startswith(("!", "^")), vb.startswith(("!", "^"))
    set_a, set_b = _expand_char_class(va[1:] if neg_a else va), _expand_char_class(vb[1:] if neg_b else vb)
    if not neg_a and not neg_b:
        return bool(set_a & set_b)
    if neg_a and not neg_b:
        return bool(set_b - set_a)
    if not neg_a and neg_b:
        return bool(set_a - set_b)
    return True


def _seg_globs_intersect(sa: str, sb: str) -> bool:
    """Exact NFA product intersection for two single-segment globs (`*`, `?`, `[abc]`)."""
    ta, tb = _parse_glob_tokens(sa), _parse_glob_tokens(sb)
    na, nb, seen, stack = len(ta), len(tb), set(), [(0, 0)]
    while stack:
        i, j = stack.pop()
        if (i, j) in seen:
            continue
        seen.add((i, j))
        if i == na and j == nb:
            return True
        if i < na and ta[i][0] == "star":
            stack.append((i + 1, j))
            if j < nb:
                stack.append((i, j + 1))
        if j < nb and tb[j][0] == "star":
            stack.append((i, j + 1))
            if i < na:
                stack.append((i + 1, j))
        if i < na and j < nb and ta[i][0] != "star" and tb[j][0] != "star" and _tokens_can_share_char(ta[i], tb[j]):
            stack.append((i + 1, j + 1))
    return False


def _is_dir_like_segment(seg: str) -> bool:
    return seg == "**" or not any(ch in seg for ch in "*?[")


def _path_segments_overlap(pa: list[str], pb: list[str]) -> bool:
    """Exact multi-segment path glob intersection supporting `**` multi-dir wildcards and directory prefixes."""
    na, nb, seen, stack = len(pa), len(pb), set(), [(0, 0)]
    while stack:
        i, j = stack.pop()
        if (i, j) in seen:
            continue
        seen.add((i, j))
        if i == na and j == nb:
            return True
        if i == na and j < nb and na > 0 and _is_dir_like_segment(pa[-1]):
            return True
        if j == nb and i < na and nb > 0 and _is_dir_like_segment(pb[-1]):
            return True
        if i < na and pa[i] == "**":
            stack.append((i + 1, j))
            if j < nb - 1 or (j < nb and (i == na - 1 or pb[j] == "**")):
                stack.append((i, j + 1))
        if j < nb and pb[j] == "**":
            stack.append((i, j + 1))
            if i < na - 1 or (i < na and (j == nb - 1 or pa[i] == "**")):
                stack.append((i + 1, j))
        if i < na and j < nb and pa[i] != "**" and pb[j] != "**" and _seg_globs_intersect(pa[i], pb[j]):
            stack.append((i + 1, j + 1))
    return False


def _scopes_overlap(a: str, b: str) -> bool:
    ca, cb = a.replace("\\", "/").strip("/"), b.replace("\\", "/").strip("/")
    while ca.startswith("./"):
        ca = ca[2:]
    while cb.startswith("./"):
        cb = cb[2:]
    if ca == cb:
        return True
    pa, pb = [p for p in ca.split("/") if p and p != "."], [p for p in cb.split("/") if p and p != "."]
    if not pa or not pb:
        return True
    if len(pa) != len(pb):
        shorter, longer = (pa, pb) if len(pa) < len(pb) else (pb, pa)
        if "**" not in shorter and "**" not in longer and not any(ch in shorter[-1] for ch in "*?["):
            if all(_seg_globs_intersect(shorter[k], longer[k]) for k in range(len(shorter))):
                return True
    return _path_segments_overlap(pa, pb)


def check_write_scope_collisions(
    existing_workers: list[dict[str, Any]], requested_scopes: list[str], *, workspace_mode: str, write_enabled: bool
) -> list[str]:
    """Detect overlapping single-writer file leases among active `inherit`-mode write workers."""
    if not write_enabled or workspace_mode != "inherit" or not requested_scopes:
        return []
    collisions: list[str] = []
    for w in existing_workers:
        if w.get("state") not in ACTIVE_STATES or w.get("workspace_mode") != "inherit" or not int(w.get("write_enabled") or 0):
            continue
        other_scopes = normalize_write_scopes(_loads_json(w.get("owned_paths_json"), []))
        for req in requested_scopes:
            for oth in other_scopes:
                if _scopes_overlap(req, oth):
                    collisions.append(f"{w['worker_name']}:{oth}<->{req}")
    return collisions


def counts_by_state(workers: list[dict[str, Any]]) -> dict[str, int]:
    counts = {s: 0 for s in ALL_STATES}
    for w in workers:
        if (st := str(w.get("state") or "")) in counts:
            counts[st] += 1
    return counts


def swarm_tokens_used(conn: sqlite3.Connection, swarm_id: str) -> int:
    row = conn.execute("SELECT COALESCE(SUM(tokens_used), 0) AS total FROM workers WHERE swarm_id = ?", (swarm_id,)).fetchone()
    return int(row["total"]) if row else 0


def check_swarm_budget(conn: sqlite3.Connection, swarm_id: str) -> dict[str, Any]:
    sw = get_swarm(conn, swarm_id) or {}
    cap, used = max(0, int(sw.get("global_token_budget") or 0)), swarm_tokens_used(conn, swarm_id)
    ratio = (used / cap) if cap > 0 else 0.0
    return {
        "global_token_budget": cap, "tokens_used": used,
        "remaining": max(0, cap - used) if cap > 0 else None,
        "ratio": round(ratio, 4), "warning": bool(cap > 0 and ratio >= 0.8), "exceeded": bool(cap > 0 and used >= cap),
    }


def get_swarm(conn: sqlite3.Connection, swarm_id: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM swarms WHERE swarm_id = ?", (swarm_id,)).fetchone()
    return dict(row) if row else None


def get_worker(conn: sqlite3.Connection, swarm_id: str, worker_name: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM workers WHERE swarm_id = ? AND worker_name = ?", (swarm_id, worker_name)).fetchone()
    return dict(row) if row else None


def list_workers(conn: sqlite3.Connection, swarm_id: str, *, wave: int | None = None) -> list[dict[str, Any]]:
    if wave is not None:
        rows = conn.execute(
            "SELECT * FROM workers WHERE swarm_id = ? AND wave = ? ORDER BY wave ASC, created_at ASC, worker_name ASC",
            (swarm_id, int(wave)),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM workers WHERE swarm_id = ? ORDER BY wave ASC, created_at ASC, worker_name ASC", (swarm_id,)
        ).fetchall()
    return [dict(r) for r in rows]


def list_child_workers(conn: sqlite3.Connection, swarm_id: str, parent_call_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM workers WHERE swarm_id = ? AND parent_call_id = ? ORDER BY created_at ASC, worker_name ASC",
        (swarm_id, parent_call_id),
    ).fetchall()
    return [dict(r) for r in rows]


def list_tombstones(conn: sqlite3.Connection, swarm_id: str, *, active_only: bool = True) -> list[dict[str, Any]]:
    sql = "SELECT * FROM tombstones WHERE swarm_id = ?" + (" AND active = 1" if active_only else "") + " ORDER BY id ASC"
    return [dict(r) for r in conn.execute(sql, (swarm_id,)).fetchall()]


def list_board_posts(conn: sqlite3.Connection, swarm_id: str, *, after: int = 0, limit: int = 50) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM board_posts WHERE swarm_id = ? AND id > ? ORDER BY id ASC LIMIT ?",
        (swarm_id, max(0, int(after)), max(1, min(100, int(limit)))),
    ).fetchall()
    return [dict(r) for r in rows]


def record_a2a_message(
    conn: sqlite3.Connection, swarm_id: str, *, from_worker: str, to_worker: str, message: str,
    context_refs: list[dict[str, Any]] = (), now: float | None = None,
) -> int:
    ts = time.time() if now is None else now
    cur = conn.execute(
        "INSERT INTO a2a_messages (swarm_id, from_worker, to_worker, message, context_refs_json, delivered, created_at) "
        "VALUES (?, ?, ?, ?, ?, 0, ?)",
        (swarm_id, from_worker, to_worker, message, json.dumps(list(context_refs), ensure_ascii=False), ts),
    )
    return int(cur.lastrowid or 0)


def list_a2a_messages(
    conn: sqlite3.Connection, swarm_id: str, *, to_worker: str | None = None,
    pending_only: bool = False, unclaimed_only: bool = False, limit: int = 50,
) -> list[dict[str, Any]]:
    clauses, params = ["swarm_id = ?"], [swarm_id]
    if to_worker:
        clauses.append("to_worker = ?")
        params.append(to_worker)
    if pending_only:
        clauses.append("delivered = 0")
    if unclaimed_only:
        clauses.append("claimed_by IS NULL")
    params.append(max(1, min(100, int(limit))))
    rows = conn.execute(f"SELECT * FROM a2a_messages WHERE {' AND '.join(clauses)} ORDER BY id ASC LIMIT ?", params).fetchall()
    return [dict(r) for r in rows]


def claim_a2a_messages(
    conn: sqlite3.Connection, swarm_id: str, msg_ids: list[int], *, claim_id: str, now: float | None = None
) -> list[int]:
    ids = [int(i) for i in msg_ids if int(i) > 0]
    if not ids or not claim_id:
        return []
    ts, claimed = (time.time() if now is None else now), []
    for mid in ids:
        cur = conn.execute(
            "UPDATE a2a_messages SET claimed_by = ?, claimed_at = ? "
            "WHERE swarm_id = ? AND id = ? AND delivered = 0 AND claimed_by IS NULL",
            (claim_id, ts, swarm_id, mid),
        )
        if cur.rowcount:
            claimed.append(mid)
    return claimed


def confirm_a2a_delivered(conn: sqlite3.Connection, swarm_id: str, *, claim_id: str) -> None:
    if claim_id:
        conn.execute("UPDATE a2a_messages SET delivered = 1 WHERE swarm_id = ? AND claimed_by = ?", (swarm_id, claim_id))


def release_a2a_claims(conn: sqlite3.Connection, swarm_id: str, *, claim_id: str = "", to_worker: str = "") -> None:
    if claim_id:
        conn.execute(
            "UPDATE a2a_messages SET claimed_by = NULL, claimed_at = NULL WHERE swarm_id = ? AND claimed_by = ? AND delivered = 0",
            (swarm_id, claim_id),
        )
    elif to_worker:
        conn.execute(
            "UPDATE a2a_messages SET claimed_by = NULL, claimed_at = NULL "
            "WHERE swarm_id = ? AND to_worker = ? AND delivered = 0 AND claimed_by IS NOT NULL",
            (swarm_id, to_worker),
        )


def get_rpc_request(conn: sqlite3.Connection, scope: str, request_id: str) -> dict[str, Any] | None:
    req = (request_id or "").strip()
    if not req:
        return None
    row = conn.execute("SELECT result_json FROM rpc_requests WHERE scope = ? AND request_id = ?", (scope, req)).fetchone()
    if not row:
        return None
    try:
        val = json.loads(row["result_json"])
        return val if isinstance(val, dict) else None
    except ValueError:
        return None


def record_rpc_request(
    conn: sqlite3.Connection, scope: str, request_id: str, result: dict[str, Any], *, now: float | None = None
) -> None:
    req = (request_id or "").strip()
    if not req:
        return
    conn.execute(
        "INSERT OR REPLACE INTO rpc_requests (scope, request_id, result_json, created_at) VALUES (?, ?, ?, ?)",
        (scope, req, json.dumps(result, ensure_ascii=False), time.time() if now is None else now),
    )


def bump_revision(conn: sqlite3.Connection, swarm_id: str, now: float | None = None) -> int:
    conn.execute("UPDATE swarms SET revision = revision + 1, updated_at = ? WHERE swarm_id = ?", (time.time() if now is None else now, swarm_id))
    row = conn.execute("SELECT revision FROM swarms WHERE swarm_id = ?", (swarm_id,)).fetchone()
    return int(row["revision"]) if row else 0


def record_board_post(
    conn: sqlite3.Connection, swarm_id: str, *, worker_name: str | None = None, author: str = "coordinator",
    kind: str = "status", body: str, mentions: list[str] | tuple[str, ...] = (),
    artifact_paths: list[str] | tuple[str, ...] = (), now: float | None = None,
) -> int:
    cur = conn.execute(
        "INSERT INTO board_posts (swarm_id, worker_name, author, kind, body, mentions, artifact_paths, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            swarm_id, worker_name, author, kind, body,
            json.dumps(list(mentions), ensure_ascii=False), json.dumps(list(artifact_paths), ensure_ascii=False),
            time.time() if now is None else now,
        ),
    )
    return int(cur.lastrowid or 0)


def record_tombstone(
    conn: sqlite3.Connection, swarm_id: str, *, branch: str, reason: str, evidence: str,
    do_not_retry: bool = True, created_by: str = "coordinator", now: float | None = None,
) -> int:
    conn.execute("UPDATE tombstones SET active = 0 WHERE swarm_id = ? AND branch = ? AND active = 1", (swarm_id, branch))
    cur = conn.execute(
        "INSERT INTO tombstones (swarm_id, branch, reason, evidence, do_not_retry, active, created_by, created_at) "
        "VALUES (?, ?, ?, ?, ?, 1, ?, ?)",
        (swarm_id, branch, reason[:240], evidence[:500], int(bool(do_not_retry)), created_by, time.time() if now is None else now),
    )
    return int(cur.lastrowid or 0)


def reap_dead_workers(conn: sqlite3.Connection, swarm_id: str, *, pid_alive_fn=None, in_tx: bool = False) -> int:
    """Reap active workers whose supervisor PID exited without writing a terminal state."""
    alive_fn = pid_alive_fn or _fs.pid_alive
    rows = conn.execute(
        "SELECT worker_name, pid, child_pid, cancel_requested, started_at, elapsed_sec "
        "FROM workers WHERE swarm_id = ? AND state IN ('working', 'waiting') AND pid IS NOT NULL",
        (swarm_id,),
    ).fetchall()
    dead = [dict(r) for r in rows if int(r["pid"]) > 0 and not alive_fn(int(r["pid"]))]
    if not dead:
        return 0
    now = time.time()
    if not in_tx:
        conn.execute("BEGIN IMMEDIATE")
    try:
        reaped = 0
        for d in dead:
            cur = conn.execute(
                "SELECT state, pid, cancel_requested, started_at, elapsed_sec FROM workers WHERE swarm_id = ? AND worker_name = ?",
                (swarm_id, d["worker_name"]),
            ).fetchone()
            if not cur or cur["state"] not in ACTIVE_STATES or cur["pid"] != d["pid"]:
                continue
            new_state = "killed" if int(cur["cancel_requested"] or 0) else "failed"
            err = "CANCELLED" if new_state == "killed" else "SUPERVISOR_EXITED"
            elapsed = float(cur["elapsed_sec"] or 0.0) + max(0.0, now - float(cur["started_at"] or now))
            conn.execute(
                "UPDATE workers SET state = ?, error = ?, elapsed_sec = ?, pid = NULL, child_pid = NULL, "
                "finished_at = ?, updated_at = ? WHERE swarm_id = ? AND worker_name = ?",
                (new_state, err, round(elapsed, 3), now, now, swarm_id, d["worker_name"]),
            )
            release_a2a_claims(conn, swarm_id, to_worker=d["worker_name"])
            record_board_post(
                conn, swarm_id, worker_name=d["worker_name"], author="system", kind="system",
                body=f"Reaped dead supervisor pid={d['pid']} -> {new_state} ({err})", now=now,
            )
            reaped += 1
        if reaped:
            bump_revision(conn, swarm_id, now=now)
        if not in_tx:
            conn.execute("COMMIT")
        return reaped
    except BaseException:
        if not in_tx:
            conn.execute("ROLLBACK")
        raise


def _run_git(argv: list[str], cwd: Path, *, text: bool = True, timeout: int = 30) -> subprocess.CompletedProcess:
    kw: dict[str, Any] = {
        "cwd": str(cwd), "capture_output": True, "stdin": subprocess.DEVNULL,
        "shell": False, "timeout": timeout, "check": False,
    }
    if text:
        kw.update(text=True, encoding="utf-8", errors="replace")
    if os.name == "nt":
        kw["creationflags"] = _WIN_NO_WINDOW
    return subprocess.run(["git", *argv], **kw)


def is_git_repo(path: Path) -> bool:
    if not path.is_dir():
        return False
    proc = _run_git(["rev-parse", "--is-inside-work-tree"], path)
    return proc.returncode == 0 and (proc.stdout or "").strip().lower() == "true"


def resolve_base_ref(project_root: Path, requested: str = "") -> str:
    req = (requested or "").strip()
    if req:
        return req
    if not is_git_repo(project_root):
        return "none"
    proc = _run_git(["rev-parse", "--verify", "HEAD"], project_root)
    return (proc.stdout or "").strip() if proc.returncode == 0 and (proc.stdout or "").strip() else "HEAD"


def _branch_name(swarm_id: str, worker_name: str) -> str:
    return f"rds-swarm/{swarm_id.replace('sw_', '')[:8] or 'swarm'}/{worker_name}"


def _rmtree_safe(target: Path) -> None:
    if not target.exists():
        return

    def _on_err(func, path, _exc_info) -> None:
        with contextlib.suppress(OSError):
            os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
            func(path)

    with contextlib.suppress(OSError):
        shutil.rmtree(target, onerror=_on_err)


def _write_parent_patches(
    *, project_root: Path, base_ref: str, target_workdir: Path, parent_rows: list[dict[str, Any]], git_enabled: bool
) -> list[str]:
    if not parent_rows:
        return []
    patch_dir = target_workdir / ".rds-swarm" / "parents"
    patch_dir.mkdir(parents=True, exist_ok=True)
    written: list[str] = []
    for parent in parent_rows:
        pname, pbranch, pdir = str(parent["worker_name"]), str(parent.get("branch") or "").strip(), Path(str(parent.get("workdir") or ""))
        chunks: list[bytes] = []
        if git_enabled and pbranch and base_ref and base_ref != "none":
            d1 = _run_git(["diff", "--binary", f"{base_ref}..{pbranch}"], project_root, text=False)
            if d1.returncode == 0 and d1.stdout:
                chunks.append(d1.stdout)
        if git_enabled and pdir.is_dir() and is_git_repo(pdir):
            d2 = _run_git(["diff", "--binary", "HEAD"], pdir, text=False)
            if d2.returncode == 0 and d2.stdout:
                chunks.append(d2.stdout)
        if not chunks:
            chunks.append(f"# Parent worker: {pname} (wave {parent.get('wave')})\n# Gist: {(parent.get('gist') or '').strip()}\n".encode("utf-8"))
        pfile = patch_dir / f"{pname}.patch"
        pfile.write_bytes(b"\n".join(chunks))
        written.append(str(pfile))
    return written


def prepare_workspace(
    *, swarm_id: str, worker_name: str, mode: str, project_root: Path, workspace_root: Path,
    base_ref: str, parent_rows: list[dict[str, Any]] = (),
) -> tuple[Path, str | None, list[str]]:
    """Create or locate worker workdir; returns `(workdir, branch_or_none, parent_patch_paths)`."""
    project_root, workspace_root = Path(project_root).resolve(), Path(workspace_root).resolve()
    workspace_root.mkdir(parents=True, exist_ok=True)
    parents, git_ok = list(parent_rows), is_git_repo(project_root)

    if mode == "inherit":
        if parents and Path(str(parents[0]["workdir"])).is_dir():
            return Path(str(parents[0]["workdir"])).resolve(), parents[0].get("branch"), []
        return project_root, None, []
    if mode == "share":
        shared_dir, shared_branch = workspace_root / "shared", (_branch_name(swarm_id, "shared") if git_ok else None)
        if not shared_dir.exists():
            if git_ok:
                proc = _run_git(["worktree", "add", "-B", shared_branch, str(shared_dir), base_ref], project_root)
                if proc.returncode != 0:
                    raise RuntimeError(f"git worktree add failed: {(proc.stderr or proc.stdout).strip()[:200]}")
            else:
                shared_dir.mkdir(parents=True, exist_ok=True)
        patches = _write_parent_patches(project_root=project_root, base_ref=base_ref, target_workdir=shared_dir, parent_rows=parents, git_enabled=git_ok)
        return shared_dir.resolve(), shared_branch, patches
    if mode == "branch":
        if git_ok:
            wt_dir = workspace_root / "worktrees" / worker_name
            wt_dir.parent.mkdir(parents=True, exist_ok=True)
            branch = _branch_name(swarm_id, worker_name)
            start_ref = (str(parents[0].get("branch") or "").strip() if parents else "") or base_ref
            if not wt_dir.exists():
                proc = _run_git(["worktree", "add", "-B", branch, str(wt_dir), start_ref], project_root)
                if proc.returncode != 0:
                    raise RuntimeError(f"git worktree add failed: {(proc.stderr or proc.stdout).strip()[:200]}")
            patches = _write_parent_patches(project_root=project_root, base_ref=base_ref, target_workdir=wt_dir, parent_rows=parents, git_enabled=True)
            return wt_dir.resolve(), branch, patches
        stage_dir = workspace_root / worker_name
        stage_dir.mkdir(parents=True, exist_ok=True)
        patches = _write_parent_patches(project_root=project_root, base_ref=base_ref, target_workdir=stage_dir, parent_rows=parents, git_enabled=False)
        return stage_dir.resolve(), None, patches
    raise ValueError(f"unsupported workspace_mode: {mode}")


def _archive_workdir(workdir: Path, archive_zip: Path, *, git_ok: bool) -> None:
    archive_zip.parent.mkdir(parents=True, exist_ok=True)
    tmp_zip = archive_zip.with_name(f".{archive_zip.name}.{os.getpid()}.tmp")
    try:
        with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            if git_ok and is_git_repo(workdir):
                diff = _run_git(["diff", "--binary", "HEAD"], workdir, text=False)
                if diff.returncode != 0:
                    err_b = (diff.stderr or diff.stdout or b"").decode("utf-8", "replace").strip()[:200]
                    raise RuntimeError(f"backup aborted: git diff failed (rc={diff.returncode}): {err_b}")
                untracked = _run_git(["ls-files", "-z", "--others", "--exclude-standard"], workdir, text=False)
                if untracked.returncode != 0:
                    err_b = (untracked.stderr or untracked.stdout or b"").decode("utf-8", "replace").strip()[:200]
                    raise RuntimeError(f"backup aborted: git ls-files failed (rc={untracked.returncode}): {err_b}")
                zf.writestr("changes.patch", diff.stdout or b"")
                for raw_name in (untracked.stdout or b"").split(b"\x00"):
                    if raw_name and (fp := workdir / (rel := raw_name.decode("utf-8", errors="surrogateescape"))).is_file():
                        zf.write(fp, arcname=f"untracked/{rel}")
            else:
                count = 0
                for fp in sorted(workdir.rglob("*")):
                    if fp.is_file():
                        zf.write(fp, arcname=fp.relative_to(workdir).as_posix())
                        count += 1
                if count == 0:
                    zf.writestr("EMPTY.txt", b"empty staging dir\n")
        with zipfile.ZipFile(tmp_zip, "r") as zf:
            if (bad := zf.testzip()) is not None:
                raise RuntimeError(f"backup aborted: archive CRC verification failed on {bad}")
            if not zf.namelist():
                raise RuntimeError("backup aborted: archive contains zero entries")
        if tmp_zip.stat().st_size <= 0:
            raise RuntimeError("backup aborted: archive file is empty")
        os.replace(tmp_zip, archive_zip)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp_zip.unlink(missing_ok=True)
        raise


def archive_and_cleanup_workspace(
    *, worker_name: str, mode: str, project_root: Path, workspace_root: Path, workdir: Path, finalize: bool = False
) -> str | None:
    """Archive uncommitted/untracked changes to zip and safely remove worktree/staging dir (never deletes Git branch)."""
    if mode == "inherit" or (mode == "share" and not finalize):
        return None
    project_root, workspace_root, workdir = Path(project_root).resolve(), Path(workspace_root).resolve(), Path(workdir).resolve()
    if workdir == project_root or not workdir.exists() or not workdir.is_relative_to(workspace_root):
        return None
    git_ok = is_git_repo(project_root)
    archive_zip = workspace_root / "archive" / f"{worker_name}-{int(time.time() * 1000)}.zip"
    _archive_workdir(workdir, archive_zip, git_ok=git_ok)
    if not archive_zip.is_file() or archive_zip.stat().st_size <= 0:
        raise RuntimeError(f"backup aborted: verified archive missing at {archive_zip}")
    if git_ok and is_git_repo(workdir):
        if _run_git(["worktree", "remove", "--force", str(workdir)], project_root).returncode != 0 and workdir.exists():
            _rmtree_safe(workdir)
        _run_git(["worktree", "prune"], project_root)
    else:
        _rmtree_safe(workdir)
    return str(archive_zip)


def install_pi(dest: str | Path | None = None) -> dict[str, Any]:
    """Install bundled pi subagent/swarm extensions and role cards into ~/.pi/agent/ safely."""
    is_link, src_pi = _fs.is_reparse_or_link, Path(__file__).resolve().parents[2] / "extras" / "pi"
    raw_abs = Path(os.path.abspath(str(Path(dest) if dest else (Path.home() / ".pi" / "agent"))))
    for anc in (raw_abs, *raw_abs.parents):
        if (os.name == "nt" or len(anc.parts) > 2) and is_link(anc):
            raise RuntimeError(f"refusing symlink/junction target ancestor: {anc}")
    raw_abs.mkdir(parents=True, exist_ok=True)
    if is_link(raw_abs) or not raw_abs.is_dir():
        raise RuntimeError(f"refusing invalid target: {raw_abs}")
    target, copied = raw_abs.resolve(), []
    use_dfd = hasattr(os, "O_NOFOLLOW") and hasattr(os, "O_DIRECTORY") and (os.replace in getattr(os, "supports_dir_fd", set()))
    for sub in ("extensions/subagent", "extensions/swarm", "agents"):
        if not (sdir := src_pi / sub).is_dir():
            continue
        cur = target
        for part in Path(sub).parts:
            cur = cur / part
            if is_link(cur):
                raise RuntimeError(f"refusing symlink/junction directory: {cur}")
            cur.mkdir(exist_ok=True)
            if is_link(cur) or not cur.resolve().is_relative_to(target):
                raise RuntimeError(f"install directory escaped target: {cur}")
        exp_dir = cur.resolve()
        dfd = os.open(str(cur), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW) if use_dfd else None
        try:
            for f in sorted(sdir.iterdir()):
                if not f.is_file() or is_link(f):
                    continue
                dst, data = cur / f.name, f.read_bytes()
                if dfd is not None:
                    with contextlib.suppress(FileNotFoundError):
                        if stat.S_ISLNK(os.lstat(f.name, dir_fd=dfd).st_mode):
                            raise RuntimeError(f"refusing symlink destination: {dst}")
                elif is_link(dst):
                    raise RuntimeError(f"refusing symlink/junction destination: {dst}")
                fd, tmp_s = tempfile.mkstemp(prefix=f".{f.name}.", suffix=".tmp", dir=str(cur))
                tmp_p, fd_owned = Path(tmp_s), False
                try:
                    with os.fdopen(fd, "wb") as fh:
                        fd_owned = True
                        fh.write(data)
                        fh.flush()
                        orig_st = os.fstat(fh.fileno())
                    if dfd is not None:
                        tmp_st = os.lstat(tmp_p.name, dir_fd=dfd)
                        if not stat.S_ISREG(tmp_st.st_mode) or (tmp_st.st_dev, tmp_st.st_ino) != (orig_st.st_dev, orig_st.st_ino):
                            raise RuntimeError(f"staging file replaced before rename: {tmp_p}")
                        os.replace(tmp_p.name, f.name, src_dir_fd=dfd, dst_dir_fd=dfd)
                    else:
                        tmp_st = os.lstat(tmp_p)
                        if (
                            is_link(cur) or cur.resolve() != exp_dir or is_link(dst) or is_link(tmp_p)
                            or tmp_p.resolve().parent != exp_dir or not stat.S_ISREG(tmp_st.st_mode)
                            or (tmp_st.st_dev, tmp_st.st_ino) != (orig_st.st_dev, orig_st.st_ino)
                        ):
                            raise RuntimeError(f"install path changed or linked: {dst}")
                        os.replace(tmp_p, dst)
                except BaseException:
                    with contextlib.suppress(OSError):
                        if not fd_owned:
                            os.close(fd)
                        os.unlink(tmp_p.name, dir_fd=dfd) if dfd is not None else tmp_p.unlink(missing_ok=True)
                    raise
                copied.append(str(dst))
        finally:
            if dfd is not None:
                os.close(dfd)
    return {"ok": True, "dest": str(target), "files": copied}
