"""SQLite WAL state store for user-triggered pi-based RDS Swarm workflows (0-token, stdlib-only)."""

from __future__ import annotations

import json
import re
import secrets
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import rds_compute_leases  # noqa: E402

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS swarms (
    swarm_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    project_root TEXT NOT NULL,
    base_ref TEXT NOT NULL,
    workspace_root TEXT NOT NULL,
    default_model TEXT NOT NULL,
    default_workspace_mode TEXT NOT NULL CHECK (default_workspace_mode IN ('inherit', 'share', 'branch')),
    max_parallel INTEGER NOT NULL CHECK (max_parallel > 0),
    max_workers INTEGER NOT NULL CHECK (max_workers > 0),
    timeout_sec INTEGER NOT NULL CHECK (timeout_sec > 0),
    verify_cmd TEXT,
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'finalized')),
    revision INTEGER NOT NULL DEFAULT 0,
    request_id TEXT UNIQUE,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS workers (
    swarm_id TEXT NOT NULL REFERENCES swarms(swarm_id) ON DELETE CASCADE,
    worker_name TEXT NOT NULL,
    wave INTEGER NOT NULL CHECK (wave >= 1),
    parent_workers TEXT NOT NULL DEFAULT '[]',
    state TEXT NOT NULL CHECK (state IN ('working', 'waiting', 'done', 'pruned', 'failed', 'killed')),
    workspace_mode TEXT NOT NULL CHECK (workspace_mode IN ('inherit', 'share', 'branch')),
    workdir TEXT NOT NULL,
    branch TEXT,
    pid INTEGER,
    child_pid INTEGER,
    model TEXT NOT NULL,
    brief TEXT NOT NULL,
    gist TEXT,
    artifact_paths TEXT NOT NULL DEFAULT '[]',
    verifier_status TEXT NOT NULL DEFAULT 'pending' CHECK (verifier_status IN ('pending', 'running', 'passed', 'failed', 'skipped')),
    verifier_returncode INTEGER,
    verifier_metric_json TEXT,
    elapsed_sec REAL NOT NULL DEFAULT 0,
    returncode INTEGER,
    error TEXT,
    request_id TEXT,
    launch_id TEXT,
    resume_count INTEGER NOT NULL DEFAULT 0,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    write_enabled INTEGER NOT NULL DEFAULT 0 CHECK (write_enabled IN (0, 1)),
    verify_cmd TEXT,
    timeout_sec INTEGER,
    tombstone_ids TEXT NOT NULL DEFAULT '[]',
    pending_mentions TEXT NOT NULL DEFAULT '[]',
    created_at REAL NOT NULL,
    started_at REAL,
    finished_at REAL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (swarm_id, worker_name),
    UNIQUE (swarm_id, request_id)
);

CREATE TABLE IF NOT EXISTS board_posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    swarm_id TEXT NOT NULL REFERENCES swarms(swarm_id) ON DELETE CASCADE,
    worker_name TEXT,
    author TEXT NOT NULL DEFAULT 'coordinator',
    kind TEXT NOT NULL CHECK (kind IN ('gist', 'status', 'verifier', 'system')),
    body TEXT NOT NULL,
    mentions TEXT NOT NULL DEFAULT '[]',
    artifact_paths TEXT NOT NULL DEFAULT '[]',
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS tombstones (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    swarm_id TEXT NOT NULL REFERENCES swarms(swarm_id) ON DELETE CASCADE,
    branch TEXT NOT NULL,
    reason TEXT NOT NULL,
    evidence TEXT NOT NULL,
    do_not_retry INTEGER NOT NULL DEFAULT 1 CHECK (do_not_retry IN (0, 1)),
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    created_by TEXT NOT NULL DEFAULT 'coordinator',
    created_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_workers_active ON workers(swarm_id, state);
CREATE INDEX IF NOT EXISTS idx_workers_wave ON workers(swarm_id, wave);
CREATE INDEX IF NOT EXISTS idx_board_cursor ON board_posts(swarm_id, id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_tombstone_active_branch ON tombstones(swarm_id, branch) WHERE active = 1;
"""

_MENTION_RE = re.compile(r"(?<![A-Za-z0-9_])@([A-Za-z0-9][A-Za-z0-9_-]{0,47})\b")
_WORKER_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,47}$")
ALL_STATES = ("working", "waiting", "done", "pruned", "failed", "killed")
ACTIVE_STATES = ("working", "waiting")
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
        tok = m.group(1)
        if tok not in seen:
            seen.append(tok)
    return seen


def connect(db_path: Path) -> sqlite3.Connection:
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=5.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    conn.executescript(SCHEMA_SQL)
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
        "worker_name": d["worker_name"],
        "wave": int(d["wave"]),
        "parent_workers": _loads_json(d.get("parent_workers"), []),
        "state": d["state"],
        "workspace_mode": d["workspace_mode"],
        "workdir": d["workdir"],
        "branch": d.get("branch"),
        "pid": d.get("pid"),
        "child_pid": d.get("child_pid"),
        "model": d["model"],
        "brief": d["brief"],
        "gist": d.get("gist"),
        "artifact_paths": _loads_json(d.get("artifact_paths"), []),
        "verifier_status": d.get("verifier_status") or "pending",
        "verifier_returncode": d.get("verifier_returncode"),
        "verifier_metrics": _loads_json(d.get("verifier_metric_json"), {}),
        "elapsed_sec": round(float(d.get("elapsed_sec") or 0.0), 3),
        "error": d.get("error"),
        "resume_count": int(d.get("resume_count") or 0),
    }


def board_projection(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    d = dict(row)
    return {
        "id": int(d["id"]),
        "worker_name": d.get("worker_name"),
        "author": d["author"],
        "kind": d["kind"],
        "body": d["body"],
        "mentions": _loads_json(d.get("mentions"), []),
        "artifact_paths": _loads_json(d.get("artifact_paths"), []),
        "created_at": float(d["created_at"]),
    }


def tombstone_projection(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    d = dict(row)
    return {
        "id": int(d["id"]),
        "branch": d["branch"],
        "reason": d["reason"],
        "evidence": d["evidence"],
        "do_not_retry": bool(d["do_not_retry"]),
        "active": bool(d["active"]),
        "created_by": d["created_by"],
        "created_at": float(d["created_at"]),
    }


def counts_by_state(workers: list[dict[str, Any]]) -> dict[str, int]:
    counts = {s: 0 for s in ALL_STATES}
    for w in workers:
        st = str(w.get("state") or "")
        if st in counts:
            counts[st] += 1
    return counts


def get_swarm(conn: sqlite3.Connection, swarm_id: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM swarms WHERE swarm_id = ?", (swarm_id,)).fetchone()
    return dict(row) if row else None


def get_worker(conn: sqlite3.Connection, swarm_id: str, worker_name: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM workers WHERE swarm_id = ? AND worker_name = ?",
        (swarm_id, worker_name),
    ).fetchone()
    return dict(row) if row else None


def list_workers(conn: sqlite3.Connection, swarm_id: str, *, wave: int | None = None) -> list[dict[str, Any]]:
    if wave is not None:
        rows = conn.execute(
            "SELECT * FROM workers WHERE swarm_id = ? AND wave = ? ORDER BY wave ASC, created_at ASC, worker_name ASC",
            (swarm_id, int(wave)),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM workers WHERE swarm_id = ? ORDER BY wave ASC, created_at ASC, worker_name ASC",
            (swarm_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def list_tombstones(conn: sqlite3.Connection, swarm_id: str, *, active_only: bool = True) -> list[dict[str, Any]]:
    sql = "SELECT * FROM tombstones WHERE swarm_id = ?" + (" AND active = 1" if active_only else "") + " ORDER BY id ASC"
    return [dict(r) for r in conn.execute(sql, (swarm_id,)).fetchall()]


def list_board_posts(
    conn: sqlite3.Connection, swarm_id: str, *, after: int = 0, limit: int = 50
) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM board_posts WHERE swarm_id = ? AND id > ? ORDER BY id ASC LIMIT ?",
        (swarm_id, max(0, int(after)), max(1, min(100, int(limit)))),
    ).fetchall()
    return [dict(r) for r in rows]


def bump_revision(conn: sqlite3.Connection, swarm_id: str, now: float | None = None) -> int:
    ts = time.time() if now is None else now
    conn.execute("UPDATE swarms SET revision = revision + 1, updated_at = ? WHERE swarm_id = ?", (ts, swarm_id))
    row = conn.execute("SELECT revision FROM swarms WHERE swarm_id = ?", (swarm_id,)).fetchone()
    return int(row["revision"]) if row else 0


def record_board_post(
    conn: sqlite3.Connection,
    swarm_id: str,
    *,
    worker_name: str | None = None,
    author: str = "coordinator",
    kind: str = "status",
    body: str,
    mentions: list[str] | tuple[str, ...] = (),
    artifact_paths: list[str] | tuple[str, ...] = (),
    now: float | None = None,
) -> int:
    ts = time.time() if now is None else now
    cur = conn.execute(
        "INSERT INTO board_posts (swarm_id, worker_name, author, kind, body, mentions, artifact_paths, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            swarm_id,
            worker_name,
            author,
            kind,
            body,
            json.dumps(list(mentions), ensure_ascii=False),
            json.dumps(list(artifact_paths), ensure_ascii=False),
            ts,
        ),
    )
    return int(cur.lastrowid or 0)


def reap_dead_workers(
    conn: sqlite3.Connection,
    swarm_id: str,
    *,
    pid_alive_fn=None,
    in_tx: bool = False,
) -> int:
    """Reap active workers whose supervisor PID exited without writing a terminal state."""
    alive_fn = pid_alive_fn or rds_compute_leases._pid_alive
    rows = conn.execute(
        "SELECT worker_name, pid, child_pid, cancel_requested, started_at, elapsed_sec "
        "FROM workers WHERE swarm_id = ? AND state IN ('working', 'waiting') AND pid IS NOT NULL",
        (swarm_id,),
    ).fetchall()
    dead: list[dict[str, Any]] = []
    for r in rows:
        pid = int(r["pid"])
        if pid > 0 and not alive_fn(pid):
            dead.append(dict(r))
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
            started = float(cur["started_at"] or now)
            elapsed = float(cur["elapsed_sec"] or 0.0) + max(0.0, now - started)
            conn.execute(
                "UPDATE workers SET state = ?, error = ?, elapsed_sec = ?, pid = NULL, child_pid = NULL, "
                "finished_at = ?, updated_at = ? WHERE swarm_id = ? AND worker_name = ?",
                (new_state, err, round(elapsed, 3), now, now, swarm_id, d["worker_name"]),
            )
            record_board_post(
                conn,
                swarm_id,
                worker_name=d["worker_name"],
                author="system",
                kind="system",
                body=f"Reaped dead supervisor pid={d['pid']} -> {new_state} ({err})",
                now=now,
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
