"""User-triggered pi-based RDS Swarm coordinator CLI and shared service API (0-token, stdlib-only)."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

_HERE = Path(__file__).resolve().parent
_REPO_ROOT = _HERE.parent
_OPS_DIR = _REPO_ROOT / "extras" / "ops"
for _p in (str(_HERE), str(_OPS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import pi_flow  # noqa: E402
import rds_swarm_runner as runner_mod  # noqa: E402
import rds_swarm_runtime as rt  # noqa: E402
import rds_swarm_store as store  # noqa: E402
import rds_swarm_workspace as ws  # noqa: E402

VALID_MODES = ("inherit", "share", "branch")


def _err(
    code: str,
    message: str,
    *,
    swarm_id: str = "",
    revision: int = 0,
    retry_after_sec: int | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {"ok": False, "error_code": code, "error": str(message)[:240]}
    if retry_after_sec is not None:
        out["retry_after_sec"] = int(retry_after_sec)
    if swarm_id:
        out["swarm_id"] = swarm_id
        out["revision"] = int(revision)
    return out


def _db_for(project_root: str | Path | None = None, db_path: str | Path | None = None) -> Path:
    if db_path:
        return Path(db_path).resolve()
    root = Path(project_root).resolve() if project_root else Path.cwd().resolve()
    return store.default_db_path(root)


def _snapshot(conn, swarm: dict[str, Any], *, command: str, wave: int | None = None, board_limit: int = 20, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    sid = swarm["swarm_id"]
    fresh = store.get_swarm(conn, sid) or swarm
    wrows = store.list_workers(conn, sid, wave=wave)
    all_rows = wrows if wave is None else store.list_workers(conn, sid)
    wproj = [store.worker_projection(r) for r in wrows]
    bproj = [store.board_projection(r) for r in store.list_board_posts(conn, sid, after=0, limit=board_limit)]
    tproj = [store.tombstone_projection(r) for r in store.list_tombstones(conn, sid, active_only=True)]
    res: dict[str, Any] = {
        "ok": True,
        "command": command,
        "swarm_id": sid,
        "title": fresh["title"],
        "status": fresh["status"],
        "default_model": fresh["default_model"],
        "revision": int(fresh["revision"]),
        "counts": store.counts_by_state([store.worker_projection(r) for r in all_rows]),
        "workers": wproj,
        "board": bproj,
        "tombstones": tproj,
    }
    if extra:
        res.update(extra)
    return res


def swarm_init(
    *,
    title: str,
    project_root: str | Path | None = None,
    model: str = "",
    workspace_mode: str = "branch",
    base_ref: str = "",
    max_parallel: int = 4,
    max_workers: int = 32,
    timeout_sec: int = 300,
    verify_cmd: str = "",
    request_id: str = "",
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    title_s = (title or "").strip()
    if not title_s:
        return _err("INVALID_ARGUMENT", "title is required")
    if workspace_mode not in VALID_MODES:
        return _err("INVALID_ARGUMENT", f"workspace_mode must be one of {', '.join(VALID_MODES)}")
    if max_parallel < 1 or max_workers < 1 or timeout_sec < 1:
        return _err("INVALID_ARGUMENT", "max_parallel, max_workers, and timeout_sec must be >= 1")
    root = Path(project_root).resolve() if project_root else Path.cwd().resolve()
    if not root.is_dir():
        return _err("INVALID_ARGUMENT", "project_root does not exist")
    dbp = _db_for(root, db_path)
    conn = store.connect(dbp)
    try:
        conn.execute("BEGIN IMMEDIATE")
        req = (request_id or "").strip() or None
        if req:
            existing = conn.execute("SELECT * FROM swarms WHERE request_id = ?", (req,)).fetchone()
            if existing:
                conn.execute("COMMIT")
                return _snapshot(conn, dict(existing), command="swarm.init")
        sid = store.new_swarm_id()
        now = time.time()
        ws_root = dbp.parent / sid
        ws_root.mkdir(parents=True, exist_ok=True)
        eff_model = rt.resolve_swarm_model(model)
        eff_ref = ws.resolve_base_ref(root, base_ref)
        conn.execute(
            "INSERT INTO swarms (swarm_id, title, project_root, base_ref, workspace_root, default_model, "
            "default_workspace_mode, max_parallel, max_workers, timeout_sec, verify_cmd, status, revision, request_id, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', 0, ?, ?, ?)",
            (sid, title_s, str(root), eff_ref, str(ws_root), eff_model, workspace_mode, int(max_parallel), int(max_workers), int(timeout_sec), (verify_cmd or "").strip() or None, req, now, now),
        )
        store.record_board_post(conn, sid, author="coordinator", kind="system", body=f"Initialized swarm '{title_s}' model={eff_model} mode={workspace_mode}", now=now)
        conn.execute("COMMIT")
        sw = store.get_swarm(conn, sid)
        assert sw is not None
        return _snapshot(conn, sw, command="swarm.init")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def _launch_batch(
    dbp: Path,
    swarm_id: str,
    launches: list[tuple[str, str, bool]],
    *,
    ws_root: Path,
    sync: bool = False,
    runner=None,
    verifier_fn=None,
    spawn_fn=None,
) -> None:
    for wname, lid, w_en in launches:
        if sync or runner is not None:
            runner_mod.run_worker_once(dbp, swarm_id, wname, lid, write_enabled=w_en, runner=runner, verifier_fn=verifier_fn)
            continue
        log_path = ws_root / "logs" / f"{wname}.log"
        sp = spawn_fn or rt.spawn_supervisor
        try:
            pid = sp(db_path=dbp, swarm_id=swarm_id, worker_name=wname, launch_id=lid, log_path=log_path, write_enabled=w_en)
        except Exception as exc:
            c = store.connect(dbp)
            try:
                now = time.time()
                c.execute("BEGIN IMMEDIATE")
                c.execute(
                    "UPDATE workers SET state = 'failed', error = ?, pid = NULL, child_pid = NULL, finished_at = ?, updated_at = ? "
                    "WHERE swarm_id = ? AND worker_name = ? AND launch_id = ? AND state = 'waiting'",
                    (f"SPAWN_FAILED: {type(exc).__name__}", now, now, swarm_id, wname, lid),
                )
                store.record_board_post(c, swarm_id, worker_name=wname, author="system", kind="system", body=f"Failed to spawn {wname}: {type(exc).__name__}", now=now)
                store.bump_revision(c, swarm_id, now=now)
                c.execute("COMMIT")
            finally:
                c.close()
            continue
        if pid:
            c = store.connect(dbp)
            try:
                c.execute("BEGIN IMMEDIATE")
                c.execute(
                    "UPDATE workers SET pid = COALESCE(pid, ?), updated_at = ? WHERE swarm_id = ? AND worker_name = ? AND launch_id = ? AND state IN ('waiting', 'working')",
                    (int(pid), time.time(), swarm_id, wname, lid),
                )
                c.execute("COMMIT")
            finally:
                c.close()


def swarm_add(
    swarm_id: str,
    *,
    name: str,
    n: int | None = None,
    brief: str = "",
    tasks: list[str] | None = None,
    from_workers: list[str] | None = None,
    write: bool = False,
    allow_unverified: bool = False,
    model: str = "",
    workspace_mode: str = "",
    verify_cmd: str = "",
    timeout_sec: int | None = None,
    request_id: str = "",
    project_root: str | Path | None = None,
    db_path: str | Path | None = None,
    command_name: str = "swarm.add",
    sync: bool = False,
    runner=None,
    verifier_fn=None,
    spawn_fn=None,
    pid_alive_fn=None,
) -> dict[str, Any]:
    prefix = (name or "").strip()
    if not store.valid_worker_name(prefix):
        return _err("INVALID_ARGUMENT", "invalid worker name", swarm_id=swarm_id)
    task_list = [str(t).strip() for t in (tasks or []) if str(t).strip()]
    brief_s = (brief or "").strip()
    if not brief_s and not task_list:
        return _err("INVALID_ARGUMENT", "brief or tasks is required", swarm_id=swarm_id)
    count = len(task_list) if (n is None and task_list) else (1 if n is None else int(n))
    if count < 1 or count > 64:
        return _err("INVALID_ARGUMENT", "n must be between 1 and 64", swarm_id=swarm_id)
    if task_list and len(task_list) != count:
        return _err("INVALID_ARGUMENT", f"tasks count ({len(task_list)}) must equal n ({count})", swarm_id=swarm_id)
    briefs = task_list if task_list else [brief_s] * count
    names = [prefix] if count == 1 else [prefix, *[f"{prefix}-{i}" for i in range(2, count + 1)]]
    parents_in = [str(p).strip() for p in (from_workers or []) if str(p).strip()]
    if workspace_mode and workspace_mode not in VALID_MODES:
        return _err("INVALID_ARGUMENT", f"workspace_mode must be one of {', '.join(VALID_MODES)}", swarm_id=swarm_id)

    dbp = _db_for(project_root, db_path)
    conn = store.connect(dbp)
    launches: list[tuple[str, str, bool]] = []
    try:
        conn.execute("BEGIN IMMEDIATE")
        sw = store.get_swarm(conn, swarm_id)
        if not sw:
            conn.execute("ROLLBACK")
            return _err("NOT_FOUND", "swarm not found", swarm_id=swarm_id)
        if sw["status"] != "active":
            conn.execute("ROLLBACK")
            return _err("CONFLICT", "swarm is finalized", swarm_id=swarm_id, revision=sw["revision"])
        store.reap_dead_workers(conn, swarm_id, pid_alive_fn=pid_alive_fn, in_tx=True)
        sw = store.get_swarm(conn, swarm_id) or sw

        req = (request_id or "").strip()
        if req:
            existing = conn.execute("SELECT * FROM workers WHERE swarm_id = ? AND request_id = ?", (swarm_id, req)).fetchone()
            if existing:
                conn.execute("COMMIT")
                return _snapshot(conn, sw, command=command_name, extra={"idempotent": True, "added": [existing["worker_name"]]})

        parent_rows: list[dict[str, Any]] = []
        for pname in parents_in:
            prow = store.get_worker(conn, swarm_id, pname)
            if not prow:
                conn.execute("ROLLBACK")
                return _err("NOT_FOUND", f"parent worker not found: {pname}", swarm_id=swarm_id, revision=sw["revision"])
            if prow["state"] != "done":
                conn.execute("ROLLBACK")
                return _err("CONFLICT", f"parent worker '{pname}' must be done (currently {prow['state']})", swarm_id=swarm_id, revision=sw["revision"])
            if prow.get("verifier_status") == "failed" and not allow_unverified:
                conn.execute("ROLLBACK")
                return _err("VERIFIER_FAILED", f"parent worker '{pname}' failed verification; pass --allow-unverified to expand", swarm_id=swarm_id, revision=sw["revision"])
            parent_rows.append(prow)

        wave = (max(int(p["wave"]) for p in parent_rows) + 1) if parent_rows else 1
        all_existing = store.list_workers(conn, swarm_id)
        existing_names = {w["worker_name"] for w in all_existing}
        for wname in names:
            if wname in existing_names:
                conn.execute("ROLLBACK")
                return _err("CONFLICT", f"worker already exists: {wname}", swarm_id=swarm_id, revision=sw["revision"])
        if len(all_existing) + count > int(sw["max_workers"]):
            conn.execute("ROLLBACK")
            return _err("CAPACITY", "max_workers reached", swarm_id=swarm_id, revision=sw["revision"], retry_after_sec=12)
        active_cnt = sum(1 for w in all_existing if w["state"] in store.ACTIVE_STATES)
        if active_cnt + count > int(sw["max_parallel"]):
            conn.execute("ROLLBACK")
            return _err("CAPACITY", "max_parallel reached", swarm_id=swarm_id, revision=sw["revision"], retry_after_sec=12)

        eff_mode = workspace_mode or sw["default_workspace_mode"]
        eff_model = (model or "").strip() or sw["default_model"]
        eff_vcmd = (verify_cmd or "").strip() or sw.get("verify_cmd")
        eff_to = int(timeout_sec) if timeout_sec is not None else int(sw["timeout_sec"])
        now = time.time()
        ws_root = Path(sw["workspace_root"])
        proj_root = Path(sw["project_root"])

        for idx, (wname, wbrief) in enumerate(zip(names, briefs)):
            workdir, branch, _patches = ws.prepare_workspace(
                swarm_id=swarm_id,
                worker_name=wname,
                mode=eff_mode,
                project_root=proj_root,
                workspace_root=ws_root,
                base_ref=sw["base_ref"],
                parent_rows=parent_rows,
            )
            lid = store.new_launch_id()
            w_req = (req if idx == 0 else f"{req}#{idx}") if req else None
            conn.execute(
                "INSERT INTO workers (swarm_id, worker_name, wave, parent_workers, state, workspace_mode, workdir, branch, "
                "model, brief, request_id, launch_id, write_enabled, verify_cmd, timeout_sec, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, 'waiting', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    swarm_id, wname, wave, json.dumps(parents_in, ensure_ascii=False), eff_mode, str(workdir), branch,
                    eff_model, wbrief, w_req, lid, int(bool(write)), eff_vcmd, eff_to, now, now,
                ),
            )
            store.record_board_post(
                conn, swarm_id, worker_name=wname, author="coordinator", kind="status",
                body=f"Spawned {wname} (wave {wave}, mode={eff_mode}, model={eff_model})", now=now,
            )
            launches.append((wname, lid, bool(write)))
        store.bump_revision(conn, swarm_id, now=now)
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()

    _launch_batch(dbp, swarm_id, launches, ws_root=ws_root, sync=sync, runner=runner, verifier_fn=verifier_fn, spawn_fn=spawn_fn)
    conn2 = store.connect(dbp)
    try:
        sw2 = store.get_swarm(conn2, swarm_id)
        assert sw2 is not None
        return _snapshot(conn2, sw2, command=command_name, extra={"added": names, "wave": wave})
    finally:
        conn2.close()


def swarm_expand(swarm_id: str, *, from_workers: list[str], name: str, **kwargs: Any) -> dict[str, Any]:
    parents = [str(p).strip() for p in (from_workers or []) if str(p).strip()]
    if not parents:
        return _err("INVALID_ARGUMENT", "expand requires at least one --from parent worker", swarm_id=swarm_id)
    return swarm_add(swarm_id, name=name, from_workers=parents, command_name="swarm.expand", **kwargs)


def swarm_status(
    swarm_id: str, *, wave: int | None = None, project_root: str | Path | None = None, db_path: str | Path | None = None, pid_alive_fn=None
) -> dict[str, Any]:
    dbp = _db_for(project_root, db_path)
    conn = store.connect(dbp)
    try:
        sw = store.get_swarm(conn, swarm_id)
        if not sw:
            return _err("NOT_FOUND", "swarm not found", swarm_id=swarm_id)
        store.reap_dead_workers(conn, swarm_id, pid_alive_fn=pid_alive_fn)
        return _snapshot(conn, sw, command="swarm.status", wave=wave)
    finally:
        conn.close()


def swarm_board(
    swarm_id: str, *, after: int = 0, limit: int = 50, project_root: str | Path | None = None, db_path: str | Path | None = None
) -> dict[str, Any]:
    dbp = _db_for(project_root, db_path)
    conn = store.connect(dbp)
    try:
        sw = store.get_swarm(conn, swarm_id)
        if not sw:
            return _err("NOT_FOUND", "swarm not found", swarm_id=swarm_id)
        posts = [store.board_projection(r) for r in store.list_board_posts(conn, swarm_id, after=after, limit=limit)]
        next_cursor = posts[-1]["id"] if posts else int(after)
        return {"ok": True, "command": "swarm.board", "swarm_id": swarm_id, "revision": int(sw["revision"]), "after": int(after), "next_cursor": next_cursor, "board": posts}
    finally:
        conn.close()


def swarm_post(
    swarm_id: str,
    *,
    body: str,
    author: str = "coordinator",
    artifacts: list[str] | None = None,
    project_root: str | Path | None = None,
    db_path: str | Path | None = None,
    sync: bool = False,
    runner=None,
    verifier_fn=None,
    spawn_fn=None,
    pid_alive_fn=None,
) -> dict[str, Any]:
    body_s = (body or "").strip()
    if not body_s:
        return _err("INVALID_ARGUMENT", "body is required", swarm_id=swarm_id)
    mentions = store.extract_mentions(body_s)
    arts = [str(a).strip() for a in (artifacts or []) if str(a).strip()]
    dbp = _db_for(project_root, db_path)
    conn = store.connect(dbp)
    launches: list[tuple[str, str, bool]] = []
    woken: list[str] = []
    queued_for_working: list[str] = []
    deferred_capacity: list[str] = []
    try:
        conn.execute("BEGIN IMMEDIATE")
        sw = store.get_swarm(conn, swarm_id)
        if not sw:
            conn.execute("ROLLBACK")
            return _err("NOT_FOUND", "swarm not found", swarm_id=swarm_id)
        if sw["status"] != "active":
            conn.execute("ROLLBACK")
            return _err("CONFLICT", "swarm is finalized", swarm_id=swarm_id, revision=sw["revision"])
        store.reap_dead_workers(conn, swarm_id, pid_alive_fn=pid_alive_fn, in_tx=True)
        active_cnt = sum(1 for r in store.list_workers(conn, swarm_id) if r["state"] in store.ACTIVE_STATES)
        slots = max(0, int(sw["max_parallel"]) - active_cnt)
        now = time.time()
        post_id = store.record_board_post(conn, swarm_id, author=author or "coordinator", kind="status", body=body_s, mentions=mentions, artifact_paths=arts, now=now)
        ws_root = Path(sw["workspace_root"])
        for target in mentions:
            w = store.get_worker(conn, swarm_id, target)
            if not w:
                continue
            pend = json.loads(w.get("pending_mentions") or "[]")
            pend.append(f"[{author}] {body_s}")
            if w["state"] == "done":
                if slots <= 0:
                    conn.execute(
                        "UPDATE workers SET pending_mentions = ?, updated_at = ? WHERE swarm_id = ? AND worker_name = ?",
                        (json.dumps(pend, ensure_ascii=False), now, swarm_id, target),
                    )
                    deferred_capacity.append(target)
                    continue
                slots -= 1
                lid = store.new_launch_id()
                conn.execute(
                    "UPDATE workers SET state = 'waiting', launch_id = ?, resume_count = resume_count + 1, "
                    "pending_mentions = ?, updated_at = ? WHERE swarm_id = ? AND worker_name = ?",
                    (lid, json.dumps(pend, ensure_ascii=False), now, swarm_id, target),
                )
                launches.append((target, lid, bool(int(w.get("write_enabled") or 0))))
                woken.append(target)
            elif w["state"] == "working":
                conn.execute(
                    "UPDATE workers SET pending_mentions = ?, updated_at = ? WHERE swarm_id = ? AND worker_name = ?",
                    (json.dumps(pend, ensure_ascii=False), now, swarm_id, target),
                )
                queued_for_working.append(target)
        rev = store.bump_revision(conn, swarm_id, now=now)
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()

    _launch_batch(dbp, swarm_id, launches, ws_root=ws_root, sync=sync, runner=runner, verifier_fn=verifier_fn, spawn_fn=spawn_fn)
    return {"ok": True, "command": "swarm.post", "swarm_id": swarm_id, "revision": rev, "post_id": post_id, "mentions": mentions, "woken": woken, "queued_for_working": queued_for_working, "deferred_capacity": deferred_capacity}


def swarm_prune(
    swarm_id: str,
    *,
    worker: str,
    reason: str,
    evidence: str,
    do_not_retry: bool = True,
    cleanup: bool = False,
    project_root: str | Path | None = None,
    db_path: str | Path | None = None,
    kill_runner=None,
    pid_alive_fn=None,
) -> dict[str, Any]:
    r_s, e_s = (reason or "").strip(), (evidence or "").strip()
    if not r_s or not e_s:
        return _err("INVALID_ARGUMENT", "prune requires non-empty reason and evidence", swarm_id=swarm_id)
    dbp = _db_for(project_root, db_path)
    conn = store.connect(dbp)
    try:
        sw = store.get_swarm(conn, swarm_id)
        if not sw:
            return _err("NOT_FOUND", "swarm not found", swarm_id=swarm_id)
        w = store.get_worker(conn, swarm_id, worker)
        if not w:
            return _err("NOT_FOUND", f"worker not found: {worker}", swarm_id=swarm_id, revision=sw["revision"])
        killed_pids: list[int] = []
        if w["state"] in store.ACTIVE_STATES and (w.get("child_pid") or w.get("pid")):
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("UPDATE workers SET cancel_requested = 1, updated_at = ? WHERE swarm_id = ? AND worker_name = ?", (time.time(), swarm_id, worker))
            conn.execute("COMMIT")
            killed_pids, still_alive = rt.kill_process_tree(w.get("child_pid"), w.get("pid"), runner=kill_runner, pid_alive_fn=pid_alive_fn)
            if still_alive:
                return _err("KILL_FAILED", f"failed to terminate active PID(s): {still_alive}", swarm_id=swarm_id, revision=sw["revision"])
        conn.execute("BEGIN IMMEDIATE")
        now = time.time()
        branch_key = str(w.get("branch") or worker)
        conn.execute(
            "UPDATE workers SET state = 'pruned', pid = NULL, child_pid = NULL, cancel_requested = 1, error = ?, finished_at = COALESCE(finished_at, ?), updated_at = ? "
            "WHERE swarm_id = ? AND worker_name = ?",
            (f"PRUNED: {r_s[:160]}", now, now, swarm_id, worker),
        )
        conn.execute("UPDATE tombstones SET active = 0 WHERE swarm_id = ? AND branch = ? AND active = 1", (swarm_id, branch_key))
        conn.execute(
            "INSERT INTO tombstones (swarm_id, branch, reason, evidence, do_not_retry, active, created_by, created_at) VALUES (?, ?, ?, ?, ?, 1, 'coordinator', ?)",
            (swarm_id, branch_key, r_s, e_s, int(bool(do_not_retry)), now),
        )
        store.record_board_post(conn, swarm_id, worker_name=worker, author="coordinator", kind="system", body=f"Pruned {worker} (branch={branch_key}, do_not_retry={bool(do_not_retry)}): {r_s}", now=now)
        store.bump_revision(conn, swarm_id, now=now)
        conn.execute("COMMIT")
        archive_path = None
        if cleanup:
            archive_path = ws.archive_and_cleanup_workspace(
                worker_name=worker, mode=w["workspace_mode"], project_root=Path(sw["project_root"]),
                workspace_root=Path(sw["workspace_root"]), workdir=Path(w["workdir"]), finalize=False,
            )
        return _snapshot(conn, sw, command="swarm.prune", extra={"pruned": worker, "killed_pids": killed_pids, "archive": archive_path})
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def swarm_kill(
    swarm_id: str,
    *,
    worker: str,
    reason: str = "killed by coordinator",
    project_root: str | Path | None = None,
    db_path: str | Path | None = None,
    kill_runner=None,
    pid_alive_fn=None,
) -> dict[str, Any]:
    dbp = _db_for(project_root, db_path)
    conn = store.connect(dbp)
    try:
        sw = store.get_swarm(conn, swarm_id)
        if not sw:
            return _err("NOT_FOUND", "swarm not found", swarm_id=swarm_id)
        w = store.get_worker(conn, swarm_id, worker)
        if not w:
            return _err("NOT_FOUND", f"worker not found: {worker}", swarm_id=swarm_id, revision=sw["revision"])
        if w["state"] not in store.ACTIVE_STATES:
            return _err("CONFLICT", f"worker '{worker}' is not active (state={w['state']})", swarm_id=swarm_id, revision=sw["revision"])
        conn.execute("BEGIN IMMEDIATE")
        cur_mark = conn.execute(
            "UPDATE workers SET cancel_requested = 1, updated_at = ? WHERE swarm_id = ? AND worker_name = ? AND state IN ('working', 'waiting')",
            (time.time(), swarm_id, worker),
        )
        conn.execute("COMMIT")
        if cur_mark.rowcount == 0:
            return _err("CONFLICT", f"worker '{worker}' finished concurrently", swarm_id=swarm_id, revision=sw["revision"])
        killed_pids, still_alive = rt.kill_process_tree(w.get("child_pid"), w.get("pid"), runner=kill_runner, pid_alive_fn=pid_alive_fn)
        if still_alive:
            return _err("KILL_FAILED", f"failed to terminate active PID(s): {still_alive}", swarm_id=swarm_id, revision=sw["revision"])
        conn.execute("BEGIN IMMEDIATE")
        now = time.time()
        cur_upd = conn.execute(
            "UPDATE workers SET state = 'killed', pid = NULL, child_pid = NULL, error = ?, finished_at = ?, updated_at = ? "
            "WHERE swarm_id = ? AND worker_name = ? AND state IN ('working', 'waiting')",
            ((reason or "CANCELLED")[:180], now, now, swarm_id, worker),
        )
        if cur_upd.rowcount == 0:
            conn.execute("ROLLBACK")
            return _err("CONFLICT", f"worker '{worker}' transitioned concurrently", swarm_id=swarm_id, revision=sw["revision"])
        store.record_board_post(conn, swarm_id, worker_name=worker, author="coordinator", kind="system", body=f"Killed {worker}: {reason}", now=now)
        store.bump_revision(conn, swarm_id, now=now)
        conn.execute("COMMIT")
        return _snapshot(conn, sw, command="swarm.kill", extra={"killed": worker, "killed_pids": killed_pids})
    finally:
        conn.close()


def swarm_verify(
    swarm_id: str, *, worker: str, cmd: str = "", project_root: str | Path | None = None, db_path: str | Path | None = None, verifier_fn=None
) -> dict[str, Any]:
    dbp = _db_for(project_root, db_path)
    conn = store.connect(dbp)
    try:
        sw = store.get_swarm(conn, swarm_id)
        if not sw:
            return _err("NOT_FOUND", "swarm not found", swarm_id=swarm_id)
        w = store.get_worker(conn, swarm_id, worker)
        if not w:
            return _err("NOT_FOUND", f"worker not found: {worker}", swarm_id=swarm_id, revision=sw["revision"])
        eff_cmd = (cmd or w.get("verify_cmd") or sw.get("verify_cmd") or "").strip()
        if not eff_cmd:
            return _err("INVALID_ARGUMENT", "no verify command configured or supplied", swarm_id=swarm_id, revision=sw["revision"])
        vfn = verifier_fn or rt.run_verifier
        ver = vfn(eff_cmd, Path(w["workdir"]), timeout_sec=min(int(sw["timeout_sec"]), 180))
        conn.execute("BEGIN IMMEDIATE")
        now = time.time()
        conn.execute(
            "UPDATE workers SET verifier_status = ?, verifier_returncode = ?, verifier_metric_json = ?, updated_at = ? WHERE swarm_id = ? AND worker_name = ?",
            (ver["status"], ver.get("returncode"), json.dumps(ver.get("metrics") or {}, ensure_ascii=False), now, swarm_id, worker),
        )
        store.record_board_post(
            conn, swarm_id, worker_name=worker, author="verifier", kind="verifier",
            body=f"{worker} verifier={ver['status']} rc={ver.get('returncode')} metrics={json.dumps(ver.get('metrics') or {}, ensure_ascii=False)}", now=now,
        )
        store.bump_revision(conn, swarm_id, now=now)
        conn.execute("COMMIT")
        snap = _snapshot(conn, sw, command="swarm.verify", extra={"worker": worker, "verifier": ver})
        if ver["status"] != "passed":
            snap["ok"] = False
            snap["error_code"] = "VERIFIER_FAILED"
            snap["error"] = f"verifier exited {ver.get('returncode')}"
        return snap
    finally:
        conn.close()


def swarm_summary(swarm_id: str, *, project_root: str | Path | None = None, db_path: str | Path | None = None) -> dict[str, Any]:
    snap = swarm_status(swarm_id, project_root=project_root, db_path=db_path)
    if not snap.get("ok"):
        return snap
    snap["command"] = "swarm.summary"
    snap["winners"] = [w for w in snap["workers"] if w["state"] == "done"]
    snap["pruned"] = [w for w in snap["workers"] if w["state"] == "pruned"]
    return snap


def swarm_model(swarm_id: str, *, model: str = "", project_root: str | Path | None = None, db_path: str | Path | None = None) -> dict[str, Any]:
    dbp = _db_for(project_root, db_path)
    conn = store.connect(dbp)
    try:
        sw = store.get_swarm(conn, swarm_id)
        if not sw:
            return _err("NOT_FOUND", "swarm not found", swarm_id=swarm_id)
        m_s = (model or "").strip()
        if m_s:
            conn.execute("BEGIN IMMEDIATE")
            now = time.time()
            conn.execute("UPDATE swarms SET default_model = ?, updated_at = ? WHERE swarm_id = ?", (m_s, now, swarm_id))
            store.bump_revision(conn, swarm_id, now=now)
            conn.execute("COMMIT")
            sw = store.get_swarm(conn, swarm_id) or sw
        return {"ok": True, "command": "swarm.model", "swarm_id": swarm_id, "revision": int(sw["revision"]), "default_model": sw["default_model"]}
    finally:
        conn.close()


def swarm_finalize(
    swarm_id: str, *, cleanup: bool = False, project_root: str | Path | None = None, db_path: str | Path | None = None, pid_alive_fn=None
) -> dict[str, Any]:
    dbp = _db_for(project_root, db_path)
    conn = store.connect(dbp)
    try:
        sw = store.get_swarm(conn, swarm_id)
        if not sw:
            return _err("NOT_FOUND", "swarm not found", swarm_id=swarm_id)
        conn.execute("BEGIN IMMEDIATE")
        store.reap_dead_workers(conn, swarm_id, pid_alive_fn=pid_alive_fn, in_tx=True)
        active = [w["worker_name"] for w in store.list_workers(conn, swarm_id) if w["state"] in store.ACTIVE_STATES]
        if active:
            conn.execute("ROLLBACK")
            return _err("CONFLICT", f"cannot finalize while active workers exist: {', '.join(active)}", swarm_id=swarm_id, revision=sw["revision"])
        now = time.time()
        conn.execute("UPDATE swarms SET status = 'finalized', updated_at = ? WHERE swarm_id = ?", (now, swarm_id))
        store.record_board_post(conn, swarm_id, author="coordinator", kind="system", body=f"Finalized swarm (cleanup={bool(cleanup)})", now=now)
        store.bump_revision(conn, swarm_id, now=now)
        conn.execute("COMMIT")
        archives: list[str] = []
        if cleanup:
            seen_dirs: set[str] = set()
            for w in store.list_workers(conn, swarm_id):
                wd = str(w["workdir"])
                if wd in seen_dirs:
                    continue
                seen_dirs.add(wd)
                arch = ws.archive_and_cleanup_workspace(
                    worker_name=w["worker_name"], mode=w["workspace_mode"], project_root=Path(sw["project_root"]),
                    workspace_root=Path(sw["workspace_root"]), workdir=Path(wd), finalize=True,
                )
                if arch:
                    archives.append(arch)
        return _snapshot(conn, sw, command="swarm.finalize", extra={"archives": archives})
    finally:
        conn.close()


def install_pi(dest: str | Path | None = None) -> dict[str, Any]:
    return pi_flow.install_pi_pack(Path(dest) if dest else None)


def _exit_code(res: dict[str, Any]) -> int:
    if res.get("ok"):
        return 0
    ec = str(res.get("error_code") or "")
    if ec == "INVALID_ARGUMENT":
        return 2
    if ec == "INTERNAL_ERROR":
        return 3
    return 1


def _dispatch_rpc(cmd: str, payload: dict[str, Any]) -> dict[str, Any]:
    p = dict(payload)
    if cmd == "init":
        return swarm_init(
            title=str(p.get("title") or ""), project_root=p.get("project_root"), model=str(p.get("model") or ""),
            workspace_mode=str(p.get("workspace_mode") or "branch"), base_ref=str(p.get("base_ref") or ""),
            max_parallel=int(p.get("max_parallel", 4)), max_workers=int(p.get("max_workers", 32)),
            timeout_sec=int(p.get("timeout_sec", 300)), verify_cmd=str(p.get("verify_cmd") or ""),
            request_id=str(p.get("request_id") or ""), db_path=p.get("db_path"),
        )
    sid = str(p.get("swarm_id") or "")
    if cmd == "add":
        return swarm_add(
            sid, name=str(p.get("name") or ""), n=p.get("n"), brief=str(p.get("brief") or ""),
            tasks=p.get("tasks"), from_workers=p.get("from"), write=bool(p.get("write", False)),
            model=str(p.get("model") or ""), workspace_mode=str(p.get("workspace_mode") or ""),
            verify_cmd=str(p.get("verify_cmd") or ""), timeout_sec=p.get("timeout_sec"),
            request_id=str(p.get("request_id") or ""), project_root=p.get("project_root"), db_path=p.get("db_path"),
        )
    if cmd == "expand":
        return swarm_expand(
            sid, name=str(p.get("name") or ""), from_workers=p.get("from") or [], n=p.get("n"),
            brief=str(p.get("brief") or ""), tasks=p.get("tasks"), write=bool(p.get("write", False)),
            allow_unverified=bool(p.get("allow_unverified", False)), model=str(p.get("model") or ""),
            workspace_mode=str(p.get("workspace_mode") or ""), verify_cmd=str(p.get("verify_cmd") or ""),
            timeout_sec=p.get("timeout_sec"), request_id=str(p.get("request_id") or ""),
            project_root=p.get("project_root"), db_path=p.get("db_path"),
        )
    if cmd == "status":
        return swarm_status(sid, wave=p.get("wave"), project_root=p.get("project_root"), db_path=p.get("db_path"))
    if cmd == "board":
        return swarm_board(sid, after=int(p.get("after", 0)), limit=int(p.get("limit", 50)), project_root=p.get("project_root"), db_path=p.get("db_path"))
    if cmd == "post":
        return swarm_post(sid, body=str(p.get("body") or ""), author=str(p.get("author") or "coordinator"), artifacts=p.get("artifacts"), project_root=p.get("project_root"), db_path=p.get("db_path"))
    if cmd == "prune":
        return swarm_prune(sid, worker=str(p.get("worker") or ""), reason=str(p.get("reason") or ""), evidence=str(p.get("evidence") or ""), do_not_retry=bool(p.get("do_not_retry", True)), cleanup=bool(p.get("cleanup", False)), project_root=p.get("project_root"), db_path=p.get("db_path"))
    if cmd == "kill":
        return swarm_kill(sid, worker=str(p.get("worker") or ""), reason=str(p.get("reason") or "killed"), project_root=p.get("project_root"), db_path=p.get("db_path"))
    if cmd == "verify":
        return swarm_verify(sid, worker=str(p.get("worker") or ""), cmd=str(p.get("cmd") or ""), project_root=p.get("project_root"), db_path=p.get("db_path"))
    if cmd == "summary":
        return swarm_summary(sid, project_root=p.get("project_root"), db_path=p.get("db_path"))
    if cmd == "model":
        return swarm_model(sid, model=str(p.get("model") or ""), project_root=p.get("project_root"), db_path=p.get("db_path"))
    if cmd == "finalize":
        return swarm_finalize(sid, cleanup=bool(p.get("cleanup", False)), project_root=p.get("project_root"), db_path=p.get("db_path"))
    return _err("INVALID_ARGUMENT", f"unknown rpc command: {cmd}")


def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="rds swarm", description="User-triggered pi-based RDS Swarm coordinator.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    common_db = lambda p: (p.add_argument("--project-root", default=None), p.add_argument("--db", default=None), p.add_argument("--json", action="store_true"))

    p_i = sub.add_parser("init")
    p_i.add_argument("--title", required=True)
    p_i.add_argument("--model", default="")
    p_i.add_argument("--workspace-mode", choices=VALID_MODES, default="branch")
    p_i.add_argument("--base-ref", default="")
    p_i.add_argument("--max-parallel", type=int, default=4)
    p_i.add_argument("--max-workers", type=int, default=32)
    p_i.add_argument("--timeout", type=int, default=300)
    p_i.add_argument("--verify-cmd", default="")
    p_i.add_argument("--request-id", default="")
    common_db(p_i)

    for cname in ("add", "expand"):
        p = sub.add_parser(cname)
        p.add_argument("swarm_id")
        p.add_argument("--name", required=True)
        p.add_argument("--n", type=int, default=None)
        p.add_argument("--brief", default="")
        p.add_argument("--tasks", default="")
        p.add_argument("--task", action="append", default=[])
        p.add_argument("--from", dest="from_workers", action="append", default=[])
        p.add_argument("--write", action="store_true")
        if cname == "expand":
            p.add_argument("--allow-unverified", action="store_true")
        p.add_argument("--model", default="")
        p.add_argument("--workspace-mode", default="")
        p.add_argument("--verify-cmd", default="")
        p.add_argument("--timeout", type=int, default=None)
        p.add_argument("--request-id", default="")
        common_db(p)

    p_st = sub.add_parser("status"); p_st.add_argument("swarm_id"); p_st.add_argument("--wave", type=int, default=None); common_db(p_st)
    p_bd = sub.add_parser("board"); p_bd.add_argument("swarm_id"); p_bd.add_argument("--after", type=int, default=0); p_bd.add_argument("--limit", type=int, default=50); common_db(p_bd)
    p_po = sub.add_parser("post"); p_po.add_argument("swarm_id"); p_po.add_argument("--author", default="coordinator"); p_po.add_argument("--body", required=True); p_po.add_argument("--artifact", action="append", default=[]); common_db(p_po)
    p_pr = sub.add_parser("prune"); p_pr.add_argument("swarm_id"); p_pr.add_argument("worker_pos", nargs="?"); p_pr.add_argument("--worker", default=""); p_pr.add_argument("--reason", required=True); p_pr.add_argument("--evidence", required=True); p_pr.add_argument("--no-do-not-retry", action="store_true"); p_pr.add_argument("--cleanup", action="store_true"); common_db(p_pr)
    p_kl = sub.add_parser("kill"); p_kl.add_argument("swarm_id"); p_kl.add_argument("worker_pos", nargs="?"); p_kl.add_argument("--worker", default=""); p_kl.add_argument("--reason", default="killed"); common_db(p_kl)
    p_vr = sub.add_parser("verify"); p_vr.add_argument("swarm_id"); p_vr.add_argument("worker_pos", nargs="?"); p_vr.add_argument("--worker", default=""); p_vr.add_argument("--cmd", default=""); common_db(p_vr)
    p_su = sub.add_parser("summary"); p_su.add_argument("swarm_id"); common_db(p_su)
    p_md = sub.add_parser("model"); p_md.add_argument("swarm_id"); p_md.add_argument("new_model", nargs="?", default=""); common_db(p_md)
    p_fn = sub.add_parser("finalize"); p_fn.add_argument("swarm_id"); p_fn.add_argument("--cleanup", action="store_true"); common_db(p_fn)
    p_ip = sub.add_parser("install-pi"); p_ip.add_argument("--dest", default=None); p_ip.add_argument("--json", action="store_true")
    sub.add_parser("mcp")
    p_rpc = sub.add_parser("_rpc"); p_rpc.add_argument("rpc_cmd")
    return ap


def _read_tasks_opt(tasks_file: str, inline_tasks: list[str]) -> list[str]:
    out = [t for t in inline_tasks if t.strip()]
    if tasks_file:
        raw = sys.stdin.read() if tasks_file == "-" else Path(tasks_file).read_text(encoding="utf-8-sig")
        raw_s = raw.strip()
        if raw_s.startswith("["):
            out.extend(str(x).strip() for x in json.loads(raw_s) if str(x).strip())
        else:
            out.extend(ln.strip() for ln in raw_s.splitlines() if ln.strip())
    return out


def main(argv: list[str] | None = None) -> int:
    ap = _build_parser()
    args = ap.parse_args(argv)
    if args.cmd == "mcp":
        import rds_swarm_mcp

        return rds_swarm_mcp.main([])
    if args.cmd == "_rpc":
        try:
            payload = json.loads(sys.stdin.read() or "{}")
            res = _dispatch_rpc(args.rpc_cmd, payload if isinstance(payload, dict) else {})
        except Exception as exc:
            res = _err("INVALID_ARGUMENT", f"invalid rpc payload: {type(exc).__name__}")
        print(json.dumps(res, ensure_ascii=False))
        return _exit_code(res)

    try:
        if args.cmd == "install-pi":
            res = install_pi(args.dest)
        elif args.cmd == "init":
            res = swarm_init(
                title=args.title, project_root=args.project_root, model=args.model, workspace_mode=args.workspace_mode,
                base_ref=args.base_ref, max_parallel=args.max_parallel, max_workers=args.max_workers,
                timeout_sec=args.timeout, verify_cmd=args.verify_cmd, request_id=args.request_id, db_path=args.db,
            )
        elif args.cmd in ("add", "expand"):
            tlist = _read_tasks_opt(args.tasks, args.task)
            fn = swarm_expand if args.cmd == "expand" else swarm_add
            kw: dict[str, Any] = dict(
                name=args.name, n=args.n, brief=args.brief, tasks=tlist or None, from_workers=args.from_workers,
                write=args.write, model=args.model, workspace_mode=args.workspace_mode, verify_cmd=args.verify_cmd,
                timeout_sec=args.timeout, request_id=args.request_id, project_root=args.project_root, db_path=args.db,
            )
            if args.cmd == "expand":
                kw["allow_unverified"] = args.allow_unverified
            res = fn(args.swarm_id, **kw)
        elif args.cmd == "status":
            res = swarm_status(args.swarm_id, wave=args.wave, project_root=args.project_root, db_path=args.db)
        elif args.cmd == "board":
            res = swarm_board(args.swarm_id, after=args.after, limit=args.limit, project_root=args.project_root, db_path=args.db)
        elif args.cmd == "post":
            res = swarm_post(args.swarm_id, body=args.body, author=args.author, artifacts=args.artifact, project_root=args.project_root, db_path=args.db)
        elif args.cmd == "prune":
            w = (args.worker or args.worker_pos or "").strip()
            res = swarm_prune(args.swarm_id, worker=w, reason=args.reason, evidence=args.evidence, do_not_retry=not args.no_do_not_retry, cleanup=args.cleanup, project_root=args.project_root, db_path=args.db)
        elif args.cmd == "kill":
            w = (args.worker or args.worker_pos or "").strip()
            res = swarm_kill(args.swarm_id, worker=w, reason=args.reason, project_root=args.project_root, db_path=args.db)
        elif args.cmd == "verify":
            w = (args.worker or args.worker_pos or "").strip()
            res = swarm_verify(args.swarm_id, worker=w, cmd=args.cmd, project_root=args.project_root, db_path=args.db)
        elif args.cmd == "summary":
            res = swarm_summary(args.swarm_id, project_root=args.project_root, db_path=args.db)
        elif args.cmd == "model":
            res = swarm_model(args.swarm_id, model=args.new_model, project_root=args.project_root, db_path=args.db)
        elif args.cmd == "finalize":
            res = swarm_finalize(args.swarm_id, cleanup=args.cleanup, project_root=args.project_root, db_path=args.db)
        else:
            res = _err("INVALID_ARGUMENT", f"unknown command: {args.cmd}")
    except Exception as exc:
        res = _err("INTERNAL_ERROR", f"internal swarm error ({type(exc).__name__})")
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return _exit_code(res)


if __name__ == "__main__":
    raise SystemExit(main())
