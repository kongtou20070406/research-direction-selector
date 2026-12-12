"""SQLite transactional storage for RDS multi-turn peer dialogue threads (stdlib-only)."""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import sqlite3
import sys
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS threads (
    thread_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    project_root TEXT NOT NULL,
    vcs TEXT NOT NULL,
    purpose TEXT NOT NULL,
    mode TEXT NOT NULL,
    state TEXT NOT NULL,
    revision INTEGER NOT NULL,
    generation INTEGER NOT NULL,
    model_requested TEXT NOT NULL,
    model_last_actual TEXT NOT NULL,
    round_count INTEGER NOT NULL,
    max_turns INTEGER NOT NULL,
    question TEXT NOT NULL,
    constraints_json TEXT NOT NULL,
    context_digest TEXT NOT NULL,
    artifact_shas_json TEXT NOT NULL,
    handoff_shas_json TEXT NOT NULL DEFAULT '[]',
    structured_state_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    closed_at TEXT
);
CREATE TABLE IF NOT EXISTS turns (
    turn_id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL,
    request_id TEXT NOT NULL,
    parent_revision INTEGER NOT NULL,
    generation INTEGER NOT NULL,
    state TEXT NOT NULL,
    purpose TEXT NOT NULL,
    mode TEXT NOT NULL,
    question TEXT NOT NULL,
    input_digest TEXT NOT NULL,
    output_digest TEXT NOT NULL,
    response_json TEXT NOT NULL,
    reply_text TEXT NOT NULL,
    model_requested TEXT NOT NULL,
    model_actual TEXT NOT NULL,
    model_lineage TEXT NOT NULL,
    error TEXT NOT NULL,
    worker_pid INTEGER,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    UNIQUE(thread_id, request_id)
);
CREATE TABLE IF NOT EXISTS events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    thread_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    generation INTEGER NOT NULL,
    event_type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(thread_id, revision)
);
CREATE TABLE IF NOT EXISTS artifacts (
    sha256 TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    media_type TEXT NOT NULL,
    byte_count INTEGER NOT NULL,
    source_kind TEXT NOT NULL,
    visibility TEXT NOT NULL,
    payload_text TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS thread_artifacts (
    thread_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    name TEXT NOT NULL,
    media_type TEXT NOT NULL,
    source_kind TEXT NOT NULL,
    visibility TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (thread_id, seq)
);
CREATE TABLE IF NOT EXISTS handoff_requests (
    source_thread_id TEXT NOT NULL,
    request_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    target_thread_id TEXT NOT NULL,
    packet_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (source_thread_id, request_id)
);
CREATE INDEX IF NOT EXISTS idx_turns_thread ON turns(thread_id, started_at);
CREATE INDEX IF NOT EXISTS idx_events_thread ON events(thread_id, event_id);
CREATE INDEX IF NOT EXISTS idx_threads_proj ON threads(project_id, updated_at);
CREATE INDEX IF NOT EXISTS idx_thread_arts ON thread_artifacts(thread_id, seq);
"""


def default_db_path() -> Path:
    custom = os.environ.get("RDS_PEER_DB", "").strip()
    return Path(custom).expanduser().resolve() if custom else (Path.home() / ".cache" / "rds" / "peer_threads.sqlite").resolve()


def _now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def project_identity(project_root: Path | str | None) -> tuple[str, str, str]:
    """Derive stable `(project_id, norm_root_str, vcs)` working identically for Git and non-Git directories."""
    p = Path(project_root or Path.cwd()).expanduser().resolve()
    norm = str(p).lower() if os.name == "nt" else str(p)
    pid = hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]
    vcs = "git" if (p / ".git").exists() else ("none" if p.exists() else "unknown")
    return pid, str(p), vcs


def empty_structured_state() -> dict[str, Any]:
    return {
        "verified_facts": [],
        "assumptions": [],
        "rejected_hypotheses": [],
        "counterexamples": [],
        "unresolved_disagreements": [],
        "next_decision": "",
        "last_position": "",
        "stagnant_rounds": 0,
    }


_TERMINAL_TURN_STATES = frozenset({"completed", "failed", "cancelled", "stale_discarded", "context_limit", "execution_unknown"})


def _pid_alive(pid: int | None) -> bool:
    if not pid or int(pid) <= 0:
        return False
    try:
        import rds_compute_leases as _cl  # noqa: PLC0415
        return bool(_cl._pid_alive(int(pid)))
    except Exception:
        return True


def _ensure_migrations(conn: sqlite3.Connection) -> None:
    t_cols = {r[1] for r in conn.execute("PRAGMA table_info(threads)").fetchall()}
    if "handoff_shas_json" not in t_cols:
        conn.execute("ALTER TABLE threads ADD COLUMN handoff_shas_json TEXT NOT NULL DEFAULT '[]'")
    turn_cols = {r[1] for r in conn.execute("PRAGMA table_info(turns)").fetchall()}
    if "worker_pid" not in turn_cols:
        conn.execute("ALTER TABLE turns ADD COLUMN worker_pid INTEGER")


@contextmanager
def connect_db(db_path: Path | None = None):
    path = (db_path or default_db_path()).expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=15.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=10000")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.executescript(_SCHEMA_SQL)
        _ensure_migrations(conn)
        yield conn
    finally:
        conn.close()


def _store_artifact(conn: sqlite3.Connection, item: dict[str, Any]) -> dict[str, Any]:
    text = str(item.get("text") or "")
    raw = text.encode("utf-8")
    digest = hashlib.sha256(raw).hexdigest()
    name = str(item.get("name") or f"ctx_{digest[:8]}")[:120]
    media_type = str(item.get("media_type") or "text/plain")[:60]
    source_kind = str(item.get("source_kind") or "inline")[:40]
    visibility = str(item.get("visibility") or "peer_only")[:32]
    conn.execute(
        "INSERT OR IGNORE INTO artifacts(sha256, name, media_type, byte_count, source_kind, visibility, payload_text, created_at) "
        "VALUES (?, ?, ?, ?, 'blob', 'content', ?, ?)",
        (digest, f"blob_{digest[:12]}", media_type, len(raw), text, _now_iso()),
    )
    return {"sha256": digest, "name": name, "media_type": media_type, "byte_count": len(raw), "source_kind": source_kind, "visibility": visibility}


def _attach_thread_artifact(conn: sqlite3.Connection, thread_id: str, sa: dict[str, Any], now: str) -> bool:
    dup = conn.execute(
        "SELECT 1 FROM thread_artifacts WHERE thread_id=? AND sha256=? AND name=? AND source_kind=? LIMIT 1",
        (thread_id, sa["sha256"], sa["name"], sa["source_kind"]),
    ).fetchone()
    if dup is not None:
        return False
    row = conn.execute("SELECT COALESCE(MAX(seq), 0) FROM thread_artifacts WHERE thread_id=?", (thread_id,)).fetchone()
    next_seq = int(row[0] or 0) + 1
    conn.execute(
        "INSERT INTO thread_artifacts(thread_id, seq, sha256, name, media_type, source_kind, visibility, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (thread_id, next_seq, sa["sha256"], sa["name"], sa["media_type"], sa["source_kind"], sa["visibility"], now),
    )
    return True


def _reap_dead_inflight_in_tx(conn: sqlite3.Connection, thread_id: str, now: str) -> int:
    reaped = 0
    rows = conn.execute(
        "SELECT turn_id, worker_pid FROM turns WHERE thread_id=? AND state IN ('queued','running') AND worker_pid IS NOT NULL",
        (thread_id,),
    ).fetchall()
    for r in rows:
        if not _pid_alive(r["worker_pid"]):
            conn.execute(
                "UPDATE turns SET state='execution_unknown', error='worker process exited before completion', ended_at=? WHERE turn_id=? AND state IN ('queued','running')",
                (now, r["turn_id"]),
            )
            reaped += 1
    return reaped


def create_thread(
    *,
    project_root: Path | str | None,
    question: str,
    model_requested: str,
    purpose: str = "challenge",
    mode: str = "pure",
    max_turns: int = 4,
    constraints: list[str] | None = None,
    artifacts: list[dict[str, Any]] | None = None,
    initial_state: dict[str, Any] | None = None,
    thread_id: str = "",
    db_path: Path | None = None,
) -> dict[str, Any]:
    tid = (thread_id or f"peer-{uuid.uuid4().hex[:10]}").strip()
    pid, norm_root, vcs = project_identity(project_root)
    now = _now_iso()
    state_obj = empty_structured_state()
    if isinstance(initial_state, dict):
        state_obj.update({k: v for k, v in initial_state.items() if k in state_obj})
    with connect_db(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            stored_arts = [_store_artifact(conn, a) for a in (artifacts or [])]
            shas = []
            ho_shas = []
            for sa in stored_arts:
                if sa["sha256"] not in shas:
                    shas.append(sa["sha256"])
                if sa["source_kind"] == "handoff" and sa["sha256"] not in ho_shas:
                    ho_shas.append(sa["sha256"])
                _attach_thread_artifact(conn, tid, sa, now)
            ctx_digest = hashlib.sha256(
                json.dumps({"q": question, "c": constraints or [], "a": shas}, sort_keys=True).encode("utf-8")
            ).hexdigest()[:24]
            conn.execute(
                "INSERT INTO threads(thread_id, project_id, project_root, vcs, purpose, mode, state, revision, generation, "
                "model_requested, model_last_actual, round_count, max_turns, question, constraints_json, context_digest, "
                "artifact_shas_json, handoff_shas_json, structured_state_json, created_at, updated_at, closed_at) "
                "VALUES (?, ?, ?, ?, ?, ?, 'open', 1, 1, ?, '', 0, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)",
                (
                    tid, pid, norm_root, vcs, purpose, mode, model_requested, int(max_turns),
                    question, json.dumps(constraints or [], ensure_ascii=False), ctx_digest,
                    json.dumps(shas), json.dumps(ho_shas), json.dumps(state_obj, ensure_ascii=False), now, now,
                ),
            )
            conn.execute(
                "INSERT INTO events(thread_id, revision, generation, event_type, payload_json, created_at) VALUES (?, 1, 1, 'thread_created', ?, ?)",
                (tid, json.dumps({"purpose": purpose, "mode": mode, "model_requested": model_requested, "vcs": vcs}, ensure_ascii=False), now),
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    return get_thread(tid, db_path=db_path) or {}


def get_thread(thread_id: str, *, db_path: Path | None = None) -> dict[str, Any] | None:
    with connect_db(db_path) as conn:
        row = conn.execute("SELECT * FROM threads WHERE thread_id=?", (thread_id,)).fetchone()
        if row is None:
            return None
        d = dict(row)
        d["constraints"] = json.loads(d.pop("constraints_json") or "[]")
        d["artifact_shas"] = json.loads(d.pop("artifact_shas_json") or "[]")
        d["handoff_shas"] = json.loads(d.pop("handoff_shas_json", "[]") or "[]")
        d["structured_state"] = json.loads(d.pop("structured_state_json") or "{}")
        return d


def get_turn_by_id(turn_id: str, *, db_path: Path | None = None) -> dict[str, Any] | None:
    with connect_db(db_path) as conn:
        row = conn.execute("SELECT * FROM turns WHERE turn_id=?", (turn_id,)).fetchone()
        return dict(row) if row is not None else None


def bind_turn_worker_pid(turn_id: str, pid: int, *, db_path: Path | None = None) -> None:
    with connect_db(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE turns SET worker_pid=? WHERE turn_id=? AND state IN ('queued','running')", (int(pid), turn_id))
        conn.execute("COMMIT")


def reap_dead_inflight_turns(thread_id: str, *, db_path: Path | None = None) -> int:
    """Recover queued/running turns whose detached worker PID is verified dead so threads never stall forever."""
    now = _now_iso()
    reaped = 0
    with connect_db(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(
            "SELECT turn_id, worker_pid FROM turns WHERE thread_id=? AND state IN ('queued','running') AND worker_pid IS NOT NULL",
            (thread_id,),
        ).fetchall()
        for r in rows:
            if not _pid_alive(r["worker_pid"]):
                conn.execute(
                    "UPDATE turns SET state='execution_unknown', error='worker process exited before completion', ended_at=? WHERE turn_id=? AND state IN ('queued','running')",
                    (now, r["turn_id"]),
                )
                reaped += 1
        conn.execute("COMMIT")
    return reaped


def get_thread_artifacts(thread_id: str, *, db_path: Path | None = None) -> list[dict[str, Any]]:
    """Return thread-scoped artifact attachments with per-thread name & source_kind (no cross-project metadata leak)."""
    with connect_db(db_path) as conn:
        rows = conn.execute(
            "SELECT ta.sha256, ta.name, ta.media_type, ta.source_kind, ta.visibility, a.byte_count, a.payload_text, ta.created_at "
            "FROM thread_artifacts ta JOIN artifacts a ON ta.sha256 = a.sha256 WHERE ta.thread_id=? ORDER BY ta.seq ASC",
            (thread_id,),
        ).fetchall()
        if rows:
            return [dict(r) for r in rows]
        thr = conn.execute("SELECT artifact_shas_json FROM threads WHERE thread_id=?", (thread_id,)).fetchone()
        if thr is None:
            return []
        shas = json.loads(thr["artifact_shas_json"] or "[]")
        out: list[dict[str, Any]] = []
        for s in shas:
            row = conn.execute("SELECT * FROM artifacts WHERE sha256=?", (s,)).fetchone()
            if row is not None:
                d = dict(row)
                d["_legacy_unscoped"] = True
                out.append(d)
        return out


def fork_or_get_independent_thread(
    source_thread_id: str,
    *,
    request_id: str,
    expected_project_id: str = "",
    project_root: Path | str,
    question: str,
    model_requested: str,
    max_turns: int,
    constraints: list[str],
    artifacts: list[dict[str, Any]],
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Atomically create or replay an independent fork thread keyed by `(source_thread_id, request_id)`."""
    req_id = (request_id or f"req-{uuid.uuid4().hex[:12]}").strip()
    now = _now_iso()
    pid, norm_root, vcs = project_identity(project_root)
    with connect_db(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            src = conn.execute("SELECT project_id FROM threads WHERE thread_id=?", (source_thread_id,)).fetchone()
            if src is None:
                conn.execute("ROLLBACK")
                return {"ok": False, "error_code": "THREAD_NOT_FOUND", "error": f"thread not found: {source_thread_id}"}
            if expected_project_id and src["project_id"] != expected_project_id:
                conn.execute("ROLLBACK")
                return {"ok": False, "error_code": "PROJECT_MISMATCH", "error": "thread belongs to a different project"}
            existing = conn.execute(
                "SELECT kind, target_thread_id FROM handoff_requests WHERE source_thread_id=? AND request_id=?",
                (source_thread_id, req_id),
            ).fetchone()
            if existing is not None:
                if existing["kind"] != "independent_fork":
                    conn.execute("ROLLBACK")
                    return {"ok": False, "error_code": "REQUEST_ID_CONFLICT", "error": f"request_id already used by {existing['kind']}"}
                conn.execute("COMMIT")
                return {"ok": True, "idempotent_replay": True, "thread_id": existing["target_thread_id"], "request_id": req_id}
            prior_turn = conn.execute(
                "SELECT 1 FROM turns WHERE thread_id=? AND request_id=? LIMIT 1",
                (source_thread_id, req_id),
            ).fetchone()
            if prior_turn is not None:
                conn.execute("ROLLBACK")
                return {"ok": False, "error_code": "REQUEST_ID_CONFLICT", "error": "request_id already used by a turn on source thread"}
            tid = f"peer-{uuid.uuid4().hex[:10]}"
            stored_arts = [_store_artifact(conn, a) for a in artifacts]
            shas: list[str] = []
            for sa in stored_arts:
                if sa["sha256"] not in shas:
                    shas.append(sa["sha256"])
                _attach_thread_artifact(conn, tid, sa, now)
            ctx_digest = hashlib.sha256(
                json.dumps({"q": question, "c": constraints, "a": shas}, sort_keys=True).encode("utf-8")
            ).hexdigest()[:24]
            state_obj = empty_structured_state()
            conn.execute(
                "INSERT INTO threads(thread_id, project_id, project_root, vcs, purpose, mode, state, revision, generation, "
                "model_requested, model_last_actual, round_count, max_turns, question, constraints_json, context_digest, "
                "artifact_shas_json, handoff_shas_json, structured_state_json, created_at, updated_at, closed_at) "
                "VALUES (?, ?, ?, ?, 'independent', 'independent', 'open', 1, 1, ?, '', 0, ?, ?, ?, ?, ?, '[]', ?, ?, ?, NULL)",
                (
                    tid, pid, norm_root, vcs, model_requested, int(max_turns),
                    question, json.dumps(constraints, ensure_ascii=False), ctx_digest,
                    json.dumps(shas), json.dumps(state_obj, ensure_ascii=False), now, now,
                ),
            )
            conn.execute(
                "INSERT INTO events(thread_id, revision, generation, event_type, payload_json, created_at) VALUES (?, 1, 1, 'thread_created', ?, ?)",
                (tid, json.dumps({"purpose": "independent", "mode": "independent", "model_requested": model_requested, "vcs": vcs, "forked_from": source_thread_id}, ensure_ascii=False), now),
            )
            turn_id = f"turn-{uuid.uuid4().hex[:10]}"
            in_dig = hashlib.sha256(f"{tid}:1:1:{question}".encode("utf-8")).hexdigest()[:24]
            conn.execute(
                "INSERT INTO turns(turn_id, thread_id, request_id, parent_revision, generation, state, purpose, mode, question, "
                "input_digest, output_digest, response_json, reply_text, model_requested, model_actual, model_lineage, error, worker_pid, started_at, ended_at) "
                "VALUES (?, ?, ?, 1, 1, 'queued', 'independent', 'independent', ?, ?, '', '{}', '', ?, '', '', '', NULL, ?, NULL)",
                (turn_id, tid, req_id, question, in_dig, model_requested, now),
            )
            conn.execute(
                "INSERT INTO handoff_requests(source_thread_id, request_id, kind, target_thread_id, packet_json, created_at) VALUES (?, ?, 'independent_fork', ?, '{}', ?)",
                (source_thread_id, req_id, tid, now),
            )
            conn.execute("COMMIT")
            trow = dict(conn.execute("SELECT * FROM turns WHERE turn_id=?", (turn_id,)).fetchone())
            return {"ok": True, "idempotent_replay": False, "thread_id": tid, "project_id": pid, "vcs": vcs, "request_id": req_id, "turn": trow, "revision": 1, "generation": 1}
        except Exception:
            conn.execute("ROLLBACK")
            raise


def get_artifacts(shas: list[str], *, db_path: Path | None = None) -> list[dict[str, Any]]:
    if not shas:
        return []
    with connect_db(db_path) as conn:
        out: list[dict[str, Any]] = []
        for s in shas:
            row = conn.execute("SELECT * FROM artifacts WHERE sha256=?", (s,)).fetchone()
            if row is not None:
                out.append(dict(row))
        return out


def list_threads(
    *, project_root: Path | str | None = None, state: str = "", limit: int = 30, db_path: Path | None = None
) -> list[dict[str, Any]]:
    with connect_db(db_path) as conn:
        clauses, params = [], []
        if project_root is not None:
            pid, _, _ = project_identity(project_root)
            clauses.append("project_id=?")
            params.append(pid)
        if state:
            clauses.append("state=?")
            params.append(state)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = conn.execute(
            f"SELECT thread_id, project_id, vcs, purpose, mode, state, revision, generation, model_requested, model_last_actual, round_count, max_turns, updated_at "
            f"FROM threads {where} ORDER BY updated_at DESC LIMIT ?",
            (*params, max(1, int(limit))),
        ).fetchall()
        return [dict(r) for r in rows]


def enqueue_turn(
    thread_id: str,
    *,
    request_id: str,
    question: str,
    purpose: str,
    mode: str,
    model_requested: str,
    expected_revision: int | None = None,
    expected_project_id: str = "",
    extra_artifacts: list[dict[str, Any]] | None = None,
    bump_generation: bool = False,
    handoff_packet: dict[str, Any] | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Atomically create a turn with idempotency (`UNIQUE(thread_id, request_id)`), project check, CAS revision check, and single in-flight guard."""
    req_id = (request_id or f"req-{uuid.uuid4().hex[:12]}").strip()
    now = _now_iso()
    with connect_db(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            thr = conn.execute("SELECT * FROM threads WHERE thread_id=?", (thread_id,)).fetchone()
            if thr is None:
                conn.execute("ROLLBACK")
                return {"ok": False, "error_code": "THREAD_NOT_FOUND", "error": f"thread not found: {thread_id}"}
            if expected_project_id and thr["project_id"] != expected_project_id:
                conn.execute("ROLLBACK")
                return {"ok": False, "error_code": "PROJECT_MISMATCH", "error": "thread belongs to a different project"}
            _reap_dead_inflight_in_tx(conn, thread_id, now)
            ho_row = conn.execute(
                "SELECT kind, packet_json FROM handoff_requests WHERE source_thread_id=? AND request_id=?",
                (thread_id, req_id),
            ).fetchone()
            if ho_row is not None:
                if ho_row["kind"] != "handoff" or handoff_packet is None:
                    conn.execute("ROLLBACK")
                    return {"ok": False, "error_code": "REQUEST_ID_CONFLICT", "error": f"request_id already used by {ho_row['kind']}"}
            existing = conn.execute(
                "SELECT * FROM turns WHERE thread_id=? AND request_id=?", (thread_id, req_id)
            ).fetchone()
            if existing is not None:
                if handoff_packet is not None and ho_row is None:
                    conn.execute("ROLLBACK")
                    return {"ok": False, "error_code": "REQUEST_ID_CONFLICT", "error": "request_id already used by a non-handoff turn"}
                saved_pkt = None
                if ho_row is not None and ho_row["packet_json"]:
                    try:
                        saved_pkt = json.loads(ho_row["packet_json"])
                    except ValueError:
                        saved_pkt = None
                conn.execute("COMMIT")
                ex = dict(existing)
                return {
                    "ok": True, "idempotent_replay": True, "turn": ex,
                    "revision": int(thr["revision"]), "generation": int(ex["generation"]),
                    "handoff_packet": saved_pkt,
                }
            if thr["state"] != "open":
                conn.execute("ROLLBACK")
                return {"ok": False, "error_code": "THREAD_CLOSED", "error": f"thread {thread_id} is {thr['state']}"}
            if expected_revision is not None and int(thr["revision"]) != int(expected_revision):
                conn.execute("ROLLBACK")
                return {"ok": False, "error_code": "REVISION_CONFLICT", "error": f"expected revision {expected_revision}, current is {thr['revision']}"}
            inflight = conn.execute(
                "SELECT turn_id, request_id, state FROM turns WHERE thread_id=? AND state IN ('queued', 'running') LIMIT 1",
                (thread_id,),
            ).fetchone()
            if inflight is not None:
                conn.execute("ROLLBACK")
                return {"ok": False, "error_code": "TURN_IN_FLIGHT", "error": f"turn {inflight['request_id']} is already {inflight['state']}; wait, cancel, or handoff/fork"}
            if int(thr["round_count"]) >= int(thr["max_turns"]) and not bump_generation:
                conn.execute("ROLLBACK")
                return {"ok": False, "error_code": "MAX_TURNS_REACHED", "error": f"thread reached max_turns={thr['max_turns']}; handoff/fork or close"}

            shas = json.loads(thr["artifact_shas_json"] or "[]")
            ho_shas = json.loads(thr["handoff_shas_json"] or "[]")
            art_changed = False
            for a in (extra_artifacts or []):
                sa = _store_artifact(conn, a)
                if _attach_thread_artifact(conn, thread_id, sa, now):
                    art_changed = True
                if sa["sha256"] not in shas:
                    shas.append(sa["sha256"])
                    art_changed = True
                if str(a.get("source_kind") or "") == "handoff" and sa["sha256"] not in ho_shas:
                    ho_shas.append(sa["sha256"])
                    art_changed = True
            cur_gen = int(thr["generation"])
            cur_rev = int(thr["revision"])
            if bump_generation or art_changed:
                cur_gen += 1
                cur_rev += 1
                ctx_dig = hashlib.sha256(json.dumps({"q": thr["question"], "a": shas}, sort_keys=True).encode("utf-8")).hexdigest()[:24]
                conn.execute(
                    "UPDATE threads SET generation=?, revision=?, round_count=?, artifact_shas_json=?, handoff_shas_json=?, context_digest=?, model_requested=?, purpose=?, mode=?, updated_at=? WHERE thread_id=?",
                    (cur_gen, cur_rev, 0 if bump_generation else int(thr["round_count"]), json.dumps(shas), json.dumps(ho_shas), ctx_dig, model_requested, purpose, mode, now, thread_id),
                )
                conn.execute(
                    "INSERT INTO events(thread_id, revision, generation, event_type, payload_json, created_at) VALUES (?, ?, ?, 'generation_reset', ?, ?)",
                    (thread_id, cur_rev, cur_gen, json.dumps({"reason": "handoff_or_artifact_update", "model_requested": model_requested}), now),
                )
            turn_id = f"turn-{uuid.uuid4().hex[:10]}"
            in_dig = hashlib.sha256(f"{thread_id}:{cur_rev}:{cur_gen}:{question}".encode("utf-8")).hexdigest()[:24]
            conn.execute(
                "INSERT INTO turns(turn_id, thread_id, request_id, parent_revision, generation, state, purpose, mode, question, "
                "input_digest, output_digest, response_json, reply_text, model_requested, model_actual, model_lineage, error, worker_pid, started_at, ended_at) "
                "VALUES (?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?, '', '{}', '', ?, '', '', '', NULL, ?, NULL)",
                (turn_id, thread_id, req_id, cur_rev, cur_gen, purpose, mode, question, in_dig, model_requested, now),
            )
            if handoff_packet is not None:
                conn.execute(
                    "INSERT OR IGNORE INTO handoff_requests(source_thread_id, request_id, kind, target_thread_id, packet_json, created_at) VALUES (?, ?, 'handoff', ?, ?, ?)",
                    (thread_id, req_id, thread_id, json.dumps(handoff_packet, ensure_ascii=False), now),
                )
            conn.execute("COMMIT")
            trow = dict(conn.execute("SELECT * FROM turns WHERE turn_id=?", (turn_id,)).fetchone())
            return {"ok": True, "idempotent_replay": False, "turn": trow, "revision": cur_rev, "generation": cur_gen, "handoff_packet": handoff_packet}
        except Exception:
            conn.execute("ROLLBACK")
            raise


def mark_turn_running(turn_id: str, *, worker_pid: int | None = None, db_path: Path | None = None) -> bool:
    with connect_db(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        rc = conn.execute(
            "UPDATE turns SET state='running', worker_pid=COALESCE(?, worker_pid) WHERE turn_id=? AND state='queued'",
            (worker_pid, turn_id),
        ).rowcount
        conn.execute("COMMIT")
        return rc == 1


def commit_turn_result(
    turn_id: str,
    *,
    thread_id: str,
    parent_revision: int,
    generation: int,
    ok: bool,
    state_label: str = "",
    reply_text: str = "",
    response_obj: dict[str, Any] | None = None,
    updated_structured_state: dict[str, Any] | None = None,
    model_actual: str = "",
    model_lineage: str = "",
    error: str = "",
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Commit turn result via conditional CAS on `(thread_id, revision, generation, state='open')`."""
    now = _now_iso()
    resp_json = json.dumps(response_obj or {}, ensure_ascii=False)
    out_dig = hashlib.sha256(reply_text.encode("utf-8")).hexdigest()[:24] if reply_text else ""
    with connect_db(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            trow = conn.execute("SELECT state FROM turns WHERE turn_id=?", (turn_id,)).fetchone()
            if trow is None or trow["state"] in _TERMINAL_TURN_STATES:
                conn.execute("COMMIT")
                return {"applied": False, "stale": True, "reason": f"turn already terminal ({trow['state'] if trow else 'missing'})"}
            if not ok:
                fin_state = state_label or "failed"
                conn.execute(
                    "UPDATE turns SET state=?, output_digest=?, response_json=?, reply_text=?, model_actual=?, model_lineage=?, error=?, ended_at=? WHERE turn_id=?",
                    (fin_state, out_dig, resp_json, reply_text, model_actual, model_lineage, error, now, turn_id),
                )
                conn.execute("COMMIT")
                return {"applied": False, "stale": False, "state": fin_state}
            # Conditional CAS: apply ONLY if thread is still open at the exact parent_revision & generation!
            new_rev = int(parent_revision) + 1
            cur_thr = conn.execute("SELECT structured_state_json, round_count FROM threads WHERE thread_id=?", (thread_id,)).fetchone()
            st_json = json.dumps(updated_structured_state, ensure_ascii=False) if updated_structured_state is not None else (cur_thr["structured_state_json"] if cur_thr else "{}")
            rc = conn.execute(
                "UPDATE threads SET revision=revision+1, round_count=round_count+1, model_last_actual=?, structured_state_json=?, updated_at=? "
                "WHERE thread_id=? AND revision=? AND generation=? AND state='open'",
                (model_actual, st_json, now, thread_id, int(parent_revision), int(generation)),
            ).rowcount
            if rc != 1:
                conn.execute(
                    "UPDATE turns SET state='stale_discarded', output_digest=?, response_json=?, reply_text=?, model_actual=?, model_lineage=?, "
                    "error='stale reply discarded (thread revision/generation/state drifted)', ended_at=? WHERE turn_id=?",
                    (out_dig, resp_json, reply_text, model_actual, model_lineage, now, turn_id),
                )
                conn.execute("COMMIT")
                return {"applied": False, "stale": True, "reason": "revision_or_generation_drifted"}
            conn.execute(
                "UPDATE turns SET state='completed', output_digest=?, response_json=?, reply_text=?, model_actual=?, model_lineage=?, error='', ended_at=? WHERE turn_id=?",
                (out_dig, resp_json, reply_text, model_actual, model_lineage, now, turn_id),
            )
            conn.execute(
                "INSERT INTO events(thread_id, revision, generation, event_type, payload_json, created_at) VALUES (?, ?, ?, 'turn_completed', ?, ?)",
                (thread_id, new_rev, int(generation), json.dumps({"turn_id": turn_id, "model_actual": model_actual, "model_lineage": model_lineage, "output_digest": out_dig}, ensure_ascii=False), now),
            )
            conn.execute("COMMIT")
            return {"applied": True, "stale": False, "revision": new_rev}
        except Exception:
            conn.execute("ROLLBACK")
            raise


def cancel_turn_record(thread_id: str, *, request_id: str = "", expected_project_id: str = "", db_path: Path | None = None) -> dict[str, Any]:
    now = _now_iso()
    with connect_db(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        thr = conn.execute("SELECT project_id FROM threads WHERE thread_id=?", (thread_id,)).fetchone()
        if thr is None:
            conn.execute("COMMIT")
            return {"ok": False, "cancelled": False, "error_code": "THREAD_NOT_FOUND", "error": f"thread not found: {thread_id}"}
        if expected_project_id and thr["project_id"] != expected_project_id:
            conn.execute("COMMIT")
            return {"ok": False, "cancelled": False, "error_code": "PROJECT_MISMATCH", "error": "thread belongs to a different project"}
        if request_id:
            row = conn.execute("SELECT turn_id, request_id, state FROM turns WHERE thread_id=? AND request_id=?", (thread_id, request_id)).fetchone()
        else:
            row = conn.execute("SELECT turn_id, request_id, state FROM turns WHERE thread_id=? AND state IN ('queued','running') ORDER BY started_at DESC LIMIT 1", (thread_id,)).fetchone()
        if row is None or row["state"] not in ("queued", "running"):
            conn.execute("COMMIT")
            return {"ok": False, "cancelled": False, "reason": "no active queued/running turn found"}
        conn.execute("UPDATE turns SET state='cancelled', error='cancelled by caller', ended_at=? WHERE turn_id=?", (now, row["turn_id"]))
        conn.execute("COMMIT")
        return {"ok": True, "cancelled": True, "turn_id": row["turn_id"], "request_id": row["request_id"]}


def close_thread_record(thread_id: str, *, expected_project_id: str = "", db_path: Path | None = None) -> dict[str, Any]:
    now = _now_iso()
    with connect_db(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        thr = conn.execute("SELECT * FROM threads WHERE thread_id=?", (thread_id,)).fetchone()
        if thr is None:
            conn.execute("ROLLBACK")
            return {"ok": False, "error_code": "THREAD_NOT_FOUND", "error": f"thread not found: {thread_id}"}
        if expected_project_id and thr["project_id"] != expected_project_id:
            conn.execute("ROLLBACK")
            return {"ok": False, "error_code": "PROJECT_MISMATCH", "error": "thread belongs to a different project"}
        if thr["state"] != "closed":
            new_rev = int(thr["revision"]) + 1
            conn.execute("UPDATE threads SET state='closed', revision=?, updated_at=?, closed_at=? WHERE thread_id=?", (new_rev, now, now, thread_id))
            conn.execute("UPDATE turns SET state='cancelled', error='thread closed', ended_at=? WHERE thread_id=? AND state IN ('queued','running')", (now, thread_id))
            conn.execute(
                "INSERT INTO events(thread_id, revision, generation, event_type, payload_json, created_at) VALUES (?, ?, ?, 'thread_closed', '{}', ?)",
                (thread_id, new_rev, int(thr["generation"]), now),
            )
        conn.execute("COMMIT")
    return {"ok": True, "thread": get_thread(thread_id, db_path=db_path)}


def get_turns(thread_id: str, *, generation: int | None = None, db_path: Path | None = None) -> list[dict[str, Any]]:
    with connect_db(db_path) as conn:
        if generation is not None:
            rows = conn.execute("SELECT * FROM turns WHERE thread_id=? AND generation=? ORDER BY started_at ASC", (thread_id, int(generation))).fetchall()
        else:
            rows = conn.execute("SELECT * FROM turns WHERE thread_id=? ORDER BY started_at ASC", (thread_id,)).fetchall()
        return [dict(r) for r in rows]


def get_events(thread_id: str, *, after_event: int = 0, db_path: Path | None = None) -> list[dict[str, Any]]:
    with connect_db(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM events WHERE thread_id=? AND event_id > ? ORDER BY event_id ASC",
            (thread_id, int(after_event)),
        ).fetchall()
        return [dict(r) for r in rows]


def export_thread_jsonl(thread_id: str, *, db_path: Path | None = None) -> str:
    thr = get_thread(thread_id, db_path=db_path)
    if thr is None:
        return ""
    lines = [json.dumps({"record": "thread", **thr}, ensure_ascii=False)]
    for t in get_turns(thread_id, db_path=db_path):
        lines.append(json.dumps({"record": "turn", **t}, ensure_ascii=False))
    for e in get_events(thread_id, db_path=db_path):
        lines.append(json.dumps({"record": "event", **e}, ensure_ascii=False))
    return "\n".join(lines) + "\n"
