"""Recursive RLM call tree, coroutine suspend/resume, point-to-point A2A, and harness probe operations for RDS Swarm."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import rds_harness  # noqa: E402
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


def _snapshot(
    conn,
    swarm: dict[str, Any],
    *,
    command: str,
    wave: int | None = None,
    board_limit: int = 20,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    sid = swarm["swarm_id"]
    fresh = store.get_swarm(conn, sid) or swarm
    wrows = store.list_workers(conn, sid, wave=wave)
    all_rows = wrows if wave is None else store.list_workers(conn, sid)
    res: dict[str, Any] = {
        "ok": True,
        "command": command,
        "swarm_id": sid,
        "title": fresh["title"],
        "status": fresh["status"],
        "default_model": fresh["default_model"],
        "default_harness": fresh.get("default_harness") or "pi",
        "ir_contract": str(fresh.get("ir_contract") or ""),
        "revision": int(fresh["revision"]),
        "budget": store.check_swarm_budget(conn, sid),
        "counts": store.counts_by_state([store.worker_projection(r) for r in all_rows]),
        "workers": [store.worker_projection(r) for r in wrows],
        "board": [store.board_projection(r) for r in store.list_board_posts(conn, sid, after=0, limit=board_limit)],
        "tombstones": [store.tombstone_projection(r) for r in store.list_tombstones(conn, sid, active_only=True)],
    }
    if extra:
        res.update(extra)
    return res


def launch_batch(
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


def parse_context_ref_cli(items: list[str] | None) -> list[Any]:
    out: list[Any] = []
    for raw in items or ():
        s = str(raw).strip()
        if not s:
            continue
        if s.startswith("{"):
            try:
                obj = json.loads(s)
                if isinstance(obj, dict):
                    out.append(obj)
                    continue
            except ValueError:
                pass
        out.append(s)
    return out


def swarm_harnesses(*, include_version: bool = True, timeout: float = 4.0, which_fn=None, runner=None) -> dict[str, Any]:
    """Probe locally installed harness CLIs (`pi`, `codex`, `claude`, `gemini`) and return availability + latencies."""
    rep = rds_harness.probe_harnesses(include_version=include_version, timeout=timeout, which_fn=which_fn, runner=runner)
    rep["command"] = "swarm.harnesses"
    return rep


def swarm_call(
    swarm_id: str,
    *,
    parent_worker: str,
    name: str,
    brief: str,
    harness: str = "",
    model: str = "",
    workspace_mode: str = "",
    write: bool = False,
    suspend: bool = True,
    context_refs: list[Any] | None = None,
    token_budget: int | None = None,
    max_depth: int | None = None,
    verify_cmd: str = "",
    auto_rework: int = 0,
    fast: bool | None = None,
    effort: str = "",
    ir_contract: str = "",
    write_scope: list[str] | str | None = None,
    timeout_sec: int | None = None,
    request_id: str = "",
    project_root: str | Path | None = None,
    db_path: str | Path | None = None,
    sync: bool = False,
    runner=None,
    verifier_fn=None,
    spawn_fn=None,
    pid_alive_fn=None,
) -> dict[str, Any]:
    """RLM recursive child coroutine spawn (`depth = parent.depth + 1 <= max_depth`) inheriting remaining budget & lossless refs."""
    child_name = (name or "").strip()
    parent_name = (parent_worker or "").strip()
    brief_s = (brief or "").strip()
    if not store.valid_worker_name(child_name):
        return _err("INVALID_ARGUMENT", "invalid child worker name", swarm_id=swarm_id)
    if not parent_name:
        return _err("INVALID_ARGUMENT", "parent_worker is required", swarm_id=swarm_id)
    if not brief_s:
        return _err("INVALID_ARGUMENT", "brief is required", swarm_id=swarm_id)
    if workspace_mode and workspace_mode not in VALID_MODES:
        return _err("INVALID_ARGUMENT", f"workspace_mode must be one of {', '.join(VALID_MODES)}", swarm_id=swarm_id)
    req_harness = (harness or "").strip().lower()
    if req_harness and req_harness not in rds_harness.VALID_HARNESS_OPTS:
        return _err("INVALID_ARGUMENT", f"harness must be one of {', '.join(rds_harness.VALID_HARNESS_OPTS)}", swarm_id=swarm_id)
    if token_budget is not None and int(token_budget) < 0:
        return _err("INVALID_ARGUMENT", "token_budget must be >= 0", swarm_id=swarm_id)
    if max_depth is not None and int(max_depth) < 1:
        return _err("INVALID_ARGUMENT", "max_depth must be >= 1", swarm_id=swarm_id)
    if int(auto_rework) < 0 or int(auto_rework) > 10:
        return _err("INVALID_ARGUMENT", "auto_rework must be between 0 and 10", swarm_id=swarm_id)
    if timeout_sec is not None and int(timeout_sec) < 1:
        return _err("INVALID_ARGUMENT", "timeout_sec must be >= 1", swarm_id=swarm_id)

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
        gb = store.check_swarm_budget(conn, swarm_id)
        if gb["exceeded"]:
            conn.execute("ROLLBACK")
            return _err(
                "SWARM_BUDGET_EXCEEDED",
                f"swarm global_token_budget exhausted ({gb['tokens_used']}/{gb['global_token_budget']})",
                swarm_id=swarm_id,
                revision=sw["revision"],
            )

        req = (request_id or "").strip()
        if req:
            existing = conn.execute("SELECT * FROM workers WHERE swarm_id = ? AND request_id = ?", (swarm_id, req)).fetchone()
            if existing:
                conn.execute("COMMIT")
                return _snapshot(conn, sw, command="swarm.call", extra={"idempotent": True, "called": existing["worker_name"]})

        prow = store.get_worker(conn, swarm_id, parent_name)
        if not prow:
            conn.execute("ROLLBACK")
            return _err("NOT_FOUND", f"parent worker not found: {parent_name}", swarm_id=swarm_id, revision=sw["revision"])
        if prow["state"] in store.TERMINAL_STATES:
            conn.execute("ROLLBACK")
            return _err("CONFLICT", f"parent worker '{parent_name}' is terminal ({prow['state']})", swarm_id=swarm_id, revision=sw["revision"])

        parent_depth = int(prow.get("depth") or 1)
        parent_max_depth = int(prow.get("max_depth") or sw.get("default_max_depth") or 3)
        child_depth = parent_depth + 1
        if child_depth > parent_max_depth:
            conn.execute("ROLLBACK")
            return _err(
                "MAX_DEPTH_EXCEEDED",
                f"recursive call depth {child_depth} exceeds max_depth {parent_max_depth} (parent={parent_name})",
                swarm_id=swarm_id,
                revision=sw["revision"],
            )
        eff_max_depth = min(parent_max_depth, max(child_depth, int(max_depth))) if max_depth is not None else parent_max_depth

        parent_budget = int(prow.get("token_budget") or 0)
        parent_used = int(prow.get("tokens_used") or 0)
        if parent_budget > 0:
            children = store.list_child_workers(conn, swarm_id, parent_name)
            allocated = sum(max(int(c.get("token_budget") or 0), int(c.get("tokens_used") or 0)) for c in children)
            remaining = parent_budget - parent_used - allocated
            if remaining <= 0:
                conn.execute("ROLLBACK")
                return _err(
                    "BUDGET_EXCEEDED",
                    f"parent '{parent_name}' has no remaining token_budget (budget={parent_budget}, used={parent_used}, allocated={allocated})",
                    swarm_id=swarm_id,
                    revision=sw["revision"],
                )
            if token_budget is not None and int(token_budget) > remaining:
                conn.execute("ROLLBACK")
                return _err(
                    "BUDGET_EXCEEDED",
                    f"requested child token_budget {int(token_budget)} exceeds parent remaining budget {remaining}",
                    swarm_id=swarm_id,
                    revision=sw["revision"],
                )
            eff_budget = int(token_budget) if (token_budget is not None and int(token_budget) > 0) else remaining
        else:
            eff_budget = max(0, int(token_budget)) if token_budget is not None else int(sw.get("default_token_budget") or 0)

        all_existing = store.list_workers(conn, swarm_id)
        if any(w["worker_name"] == child_name for w in all_existing):
            conn.execute("ROLLBACK")
            return _err("CONFLICT", f"worker already exists: {child_name}", swarm_id=swarm_id, revision=sw["revision"])
        if len(all_existing) + 1 > int(sw["max_workers"]):
            conn.execute("ROLLBACK")
            return _err("CAPACITY", "max_workers reached", swarm_id=swarm_id, revision=sw["revision"], retry_after_sec=12)
        active_cnt = sum(1 for w in all_existing if w["state"] in store.ACTIVE_STATES)
        if active_cnt + 1 > int(sw["max_parallel"]):
            conn.execute("ROLLBACK")
            return _err("CAPACITY", "max_parallel reached", swarm_id=swarm_id, revision=sw["revision"], retry_after_sec=12)

        eff_mode = workspace_mode or ("branch" if write else "inherit")
        norm_scopes = store.normalize_write_scopes(write_scope)
        scope_collisions = store.check_write_scope_collisions(
            all_existing, norm_scopes, workspace_mode=eff_mode, write_enabled=bool(write),
        )
        if scope_collisions:
            conn.execute("ROLLBACK")
            return _err(
                "WRITE_SCOPE_CONFLICT",
                f"overlapping write_scope on active inherit-mode worker(s): {', '.join(scope_collisions[:4])}",
                swarm_id=swarm_id,
                revision=sw["revision"],
            )
        eff_ir = (ir_contract or "").strip() or str(prow.get("ir_contract") or sw.get("ir_contract") or "").strip()
        eff_harness = req_harness or str(sw.get("default_harness") or prow.get("harness") or "pi")
        if eff_harness == "freehand" and not rds_harness._tier.freehand_unsandboxed_allowed(write_enabled=bool(write)):
            conn.execute("ROLLBACK")
            return _err(
                "UNSANDBOXED_HARNESS_REFUSED",
                "freehand has no read-only sandbox; pass write=True or select a sandboxed harness",
                swarm_id=swarm_id,
                revision=sw["revision"],
            )
        explicit_m = (model or "").strip()
        sw_def_m = "" if str(sw.get("default_model") or "").strip().lower() in ("", "auto") else str(sw["default_model"]).strip()
        if not req_harness and eff_harness == "pi" and explicit_m and rds_harness.infer_harness_for_model(explicit_m)[0] == "codex":
            eff_harness = "codex"
        eff_model = explicit_m or ("" if eff_harness == "auto" else sw_def_m)
        eff_vcmd = (verify_cmd or "").strip() or sw.get("verify_cmd")
        eff_to = int(timeout_sec) if timeout_sec is not None else int(sw["timeout_sec"])
        eff_fast_db = (prow.get("fast_mode") if prow.get("fast_mode") is not None else sw.get("default_fast")) if fast is None else int(bool(fast))
        eff_effort = (effort or "").strip() or str(prow.get("effort") or sw.get("default_effort") or "")
        wave = int(prow["wave"]) + 1
        now = time.time()
        ws_root = Path(sw["workspace_root"])
        proj_root = Path(sw["project_root"])

        workdir, branch, patches = ws.prepare_workspace(
            swarm_id=swarm_id,
            worker_name=child_name,
            mode=eff_mode,
            project_root=proj_root,
            workspace_root=ws_root,
            base_ref=sw["base_ref"],
            parent_rows=[prow],
        )
        overflow_p = ws_root / "receipts" / f"{child_name}_refs_index.json"
        merged_refs = rt.collect_parent_context_refs([prow], patches, context_refs or [], overflow_index_path=overflow_p)

        lid = store.new_launch_id()
        conn.execute(
            "INSERT INTO workers (swarm_id, worker_name, wave, parent_workers, parent_call_id, depth, max_depth, "
            "state, harness, workspace_mode, workdir, branch, model, brief, context_refs_json, "
            "token_budget, auto_rework_max, suspend_on_finish, fast_mode, effort, ir_contract, owned_paths_json, "
            "request_id, launch_id, write_enabled, verify_cmd, timeout_sec, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'waiting', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                swarm_id, child_name, wave, json.dumps([parent_name], ensure_ascii=False), parent_name, child_depth, eff_max_depth,
                eff_harness, eff_mode, str(workdir), branch, eff_model, brief_s, json.dumps(merged_refs, ensure_ascii=False),
                eff_budget, max(0, int(auto_rework)), int(bool(suspend)), eff_fast_db, eff_effort, eff_ir,
                json.dumps(norm_scopes, ensure_ascii=False), req or None, lid, int(bool(write)), eff_vcmd, eff_to, now, now,
            ),
        )
        store.bump_revision(conn, swarm_id, now=now)
        conn.execute("COMMIT")
        launches.append((child_name, lid, bool(write)))
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()

    launch_batch(dbp, swarm_id, launches, ws_root=ws_root, sync=sync, runner=runner, verifier_fn=verifier_fn, spawn_fn=spawn_fn)
    conn2 = store.connect(dbp)
    try:
        sw2 = store.get_swarm(conn2, swarm_id)
        assert sw2 is not None
        return _snapshot(conn2, sw2, command="swarm.call", extra={"called": child_name, "parent_call_id": parent_name, "depth": child_depth})
    finally:
        conn2.close()


def swarm_resume(
    swarm_id: str,
    *,
    worker: str,
    message: str,
    context_refs: list[Any] | None = None,
    suspend: bool | None = None,
    write: bool | None = None,
    verify_cmd: str = "",
    auto_rework: int | None = None,
    fast: bool | None = None,
    effort: str = "",
    timeout_sec: int | None = None,
    request_id: str = "",
    project_root: str | Path | None = None,
    db_path: str | Path | None = None,
    sync: bool = False,
    runner=None,
    verifier_fn=None,
    spawn_fn=None,
    pid_alive_fn=None,
) -> dict[str, Any]:
    """Wake a `suspended` (or `done`) coroutine in-place via native harness session ID + lossless delta refs."""
    wname = (worker or "").strip()
    msg_s = (message or "").strip()
    if not wname or not msg_s:
        return _err("INVALID_ARGUMENT", "worker and non-empty message are required", swarm_id=swarm_id)
    if auto_rework is not None and (int(auto_rework) < 0 or int(auto_rework) > 10):
        return _err("INVALID_ARGUMENT", "auto_rework must be between 0 and 10", swarm_id=swarm_id)
    if timeout_sec is not None and int(timeout_sec) < 1:
        return _err("INVALID_ARGUMENT", "timeout_sec must be >= 1", swarm_id=swarm_id)

    dbp = _db_for(project_root, db_path)
    conn = store.connect(dbp)
    launches: list[tuple[str, str, bool]] = []
    req = (request_id or "").strip()
    rpc_scope = f"{swarm_id}:resume:{wname}"
    try:
        conn.execute("BEGIN IMMEDIATE")
        sw = store.get_swarm(conn, swarm_id)
        if not sw:
            conn.execute("ROLLBACK")
            return _err("NOT_FOUND", "swarm not found", swarm_id=swarm_id)
        if sw["status"] != "active":
            conn.execute("ROLLBACK")
            return _err("CONFLICT", "swarm is finalized", swarm_id=swarm_id, revision=sw["revision"])
        if req:
            cached = store.get_rpc_request(conn, rpc_scope, req)
            if cached is not None:
                conn.execute("COMMIT")
                return {**cached, "idempotent": True}
        store.reap_dead_workers(conn, swarm_id, pid_alive_fn=pid_alive_fn, in_tx=True)
        sw = store.get_swarm(conn, swarm_id) or sw
        gb = store.check_swarm_budget(conn, swarm_id)
        if gb["exceeded"]:
            conn.execute("ROLLBACK")
            return _err(
                "SWARM_BUDGET_EXCEEDED",
                f"swarm global_token_budget exhausted ({gb['tokens_used']}/{gb['global_token_budget']})",
                swarm_id=swarm_id,
                revision=sw["revision"],
            )

        w = store.get_worker(conn, swarm_id, wname)
        if not w:
            conn.execute("ROLLBACK")
            return _err("NOT_FOUND", f"worker not found: {wname}", swarm_id=swarm_id, revision=sw["revision"])
        if w["state"] not in store.RESUMABLE_STATES:
            conn.execute("ROLLBACK")
            return _err("CONFLICT", f"worker '{wname}' cannot be resumed from state '{w['state']}'", swarm_id=swarm_id, revision=sw["revision"])

        t_budget = int(w.get("token_budget") or 0)
        t_used = int(w.get("tokens_used") or 0)
        if t_budget > 0 and t_used >= t_budget:
            conn.execute("ROLLBACK")
            return _err("BUDGET_EXCEEDED", f"worker '{wname}' exhausted token_budget ({t_used}/{t_budget})", swarm_id=swarm_id, revision=sw["revision"])

        active_cnt = sum(1 for r in store.list_workers(conn, swarm_id) if r["state"] in store.ACTIVE_STATES)
        if active_cnt + 1 > int(sw["max_parallel"]):
            conn.execute("ROLLBACK")
            return _err("CAPACITY", "max_parallel reached", swarm_id=swarm_id, revision=sw["revision"], retry_after_sec=12)

        pend = json.loads(w.get("pending_mentions") or "[]")
        pend.append(f"[resume] {msg_s}")
        ws_root = Path(sw["workspace_root"])
        overflow_p = ws_root / "receipts" / f"{wname}_refs_index.json"
        merged_refs = rt.merge_context_refs(json.loads(w.get("context_refs_json") or "[]"), context_refs or [], overflow_index_path=overflow_p)
        eff_write = bool(int(w.get("write_enabled") or 0)) if write is None else bool(write)
        w_harness = str(w.get("harness") or sw.get("default_harness") or "pi").strip().lower()
        if w_harness == "freehand" and not rds_harness._tier.freehand_unsandboxed_allowed(write_enabled=eff_write):
            conn.execute("ROLLBACK")
            return _err(
                "UNSANDBOXED_HARNESS_REFUSED",
                "freehand has no read-only sandbox; pass write=True to resume freehand worker",
                swarm_id=swarm_id,
                revision=sw["revision"],
            )
        eff_suspend = int(w.get("suspend_on_finish") or 0) if suspend is None else int(bool(suspend))
        eff_vcmd = (verify_cmd or "").strip() or w.get("verify_cmd")
        eff_rework = int(w.get("auto_rework_max") or 0) if auto_rework is None else max(0, int(auto_rework))
        eff_to = int(timeout_sec) if timeout_sec is not None else w.get("timeout_sec")
        eff_fast_db = w.get("fast_mode") if fast is None else int(bool(fast))
        eff_effort = (effort or "").strip() or str(w.get("effort") or "")
        lid = store.new_launch_id()
        now = time.time()

        conn.execute(
            "UPDATE workers SET state = 'waiting', cancel_requested = 0, launch_id = ?, resume_count = resume_count + 1, "
            "pending_mentions = ?, context_refs_json = ?, write_enabled = ?, suspend_on_finish = ?, "
            "fast_mode = ?, effort = ?, verify_cmd = ?, auto_rework_max = ?, timeout_sec = ?, updated_at = ? "
            "WHERE swarm_id = ? AND worker_name = ?",
            (
                lid, json.dumps(pend, ensure_ascii=False), json.dumps(merged_refs, ensure_ascii=False),
                int(eff_write), eff_suspend, eff_fast_db, eff_effort, eff_vcmd, eff_rework, eff_to, now, swarm_id, wname,
            ),
        )
        store.bump_revision(conn, swarm_id, now=now)
        if req:
            store.record_rpc_request(conn, rpc_scope, req, {"ok": True, "command": "swarm.resume", "swarm_id": swarm_id, "resumed": wname, "launch_id": lid}, now=now)
        conn.execute("COMMIT")
        launches.append((wname, lid, eff_write))
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()

    launch_batch(dbp, swarm_id, launches, ws_root=ws_root, sync=sync, runner=runner, verifier_fn=verifier_fn, spawn_fn=spawn_fn)
    conn2 = store.connect(dbp)
    try:
        sw2 = store.get_swarm(conn2, swarm_id)
        assert sw2 is not None
        snap = _snapshot(conn2, sw2, command="swarm.resume", extra={"resumed": wname})
        if req:
            conn2.execute("BEGIN IMMEDIATE")
            store.record_rpc_request(conn2, rpc_scope, req, snap)
            conn2.execute("COMMIT")
        return snap
    finally:
        conn2.close()


def swarm_a2a(
    swarm_id: str,
    *,
    to_worker: str,
    message: str,
    from_worker: str = "coordinator",
    context_refs: list[Any] | None = None,
    wake: bool = True,
    request_id: str = "",
    project_root: str | Path | None = None,
    db_path: str | Path | None = None,
    sync: bool = False,
    runner=None,
    verifier_fn=None,
    spawn_fn=None,
    pid_alive_fn=None,
) -> dict[str, Any]:
    """Point-to-point agent-to-agent delivery with lossless `context_refs` (never broadcasts to global board)."""
    target = (to_worker or "").strip()
    sender = (from_worker or "coordinator").strip() or "coordinator"
    msg_s = (message or "").strip()
    if not target or not msg_s:
        return _err("INVALID_ARGUMENT", "to_worker and non-empty message are required", swarm_id=swarm_id)

    norm_refs = rt.normalize_context_refs(context_refs or [])
    dbp = _db_for(project_root, db_path)
    conn = store.connect(dbp)
    launches: list[tuple[str, str, bool]] = []
    woken = False
    deferred = False
    req = (request_id or "").strip()
    rpc_scope = f"{swarm_id}:a2a:{target}"
    try:
        conn.execute("BEGIN IMMEDIATE")
        sw = store.get_swarm(conn, swarm_id)
        if not sw:
            conn.execute("ROLLBACK")
            return _err("NOT_FOUND", "swarm not found", swarm_id=swarm_id)
        if sw["status"] != "active":
            conn.execute("ROLLBACK")
            return _err("CONFLICT", "swarm is finalized", swarm_id=swarm_id, revision=sw["revision"])
        if req:
            cached = store.get_rpc_request(conn, rpc_scope, req)
            if cached is not None:
                conn.execute("COMMIT")
                return {**cached, "idempotent": True}
        if sender != "coordinator" and not store.get_worker(conn, swarm_id, sender):
            conn.execute("ROLLBACK")
            return _err("NOT_FOUND", f"sender worker not found: {sender}", swarm_id=swarm_id, revision=sw["revision"])
        store.reap_dead_workers(conn, swarm_id, pid_alive_fn=pid_alive_fn, in_tx=True)

        w = store.get_worker(conn, swarm_id, target)
        if not w:
            conn.execute("ROLLBACK")
            return _err("NOT_FOUND", f"target worker not found: {target}", swarm_id=swarm_id, revision=sw["revision"])
        if w["state"] in store.TERMINAL_STATES:
            conn.execute("ROLLBACK")
            return _err("CONFLICT", f"target worker '{target}' is terminal ({w['state']})", swarm_id=swarm_id, revision=sw["revision"])

        now = time.time()
        ws_root = Path(sw["workspace_root"])
        msg_id = store.record_a2a_message(
            conn, swarm_id, from_worker=sender, to_worker=target, message=msg_s, context_refs=norm_refs, now=now,
        )
        overflow_p = ws_root / "receipts" / f"{target}_refs_index.json"
        merged_refs = rt.merge_context_refs(json.loads(w.get("context_refs_json") or "[]"), norm_refs, overflow_index_path=overflow_p)

        t_budget = int(w.get("token_budget") or 0)
        t_used = int(w.get("tokens_used") or 0)
        gb = store.check_swarm_budget(conn, swarm_id)
        budget_ok = (not (t_budget > 0 and t_used >= t_budget)) and (not gb["exceeded"])

        if wake and w["state"] in store.RESUMABLE_STATES:
            active_cnt = sum(1 for r in store.list_workers(conn, swarm_id) if r["state"] in store.ACTIVE_STATES)
            if not budget_ok or active_cnt + 1 > int(sw["max_parallel"]):
                conn.execute(
                    "UPDATE workers SET context_refs_json = ?, updated_at = ? WHERE swarm_id = ? AND worker_name = ?",
                    (json.dumps(merged_refs, ensure_ascii=False), now, swarm_id, target),
                )
                deferred = True
            else:
                lid = store.new_launch_id()
                conn.execute(
                    "UPDATE workers SET state = 'waiting', cancel_requested = 0, launch_id = ?, resume_count = resume_count + 1, "
                    "context_refs_json = ?, updated_at = ? WHERE swarm_id = ? AND worker_name = ?",
                    (lid, json.dumps(merged_refs, ensure_ascii=False), now, swarm_id, target),
                )
                launches.append((target, lid, bool(int(w.get("write_enabled") or 0))))
                woken = True
        else:
            conn.execute(
                "UPDATE workers SET context_refs_json = ?, updated_at = ? WHERE swarm_id = ? AND worker_name = ?",
                (json.dumps(merged_refs, ensure_ascii=False), now, swarm_id, target),
            )
        rev = store.bump_revision(conn, swarm_id, now=now)
        res_out = {
            "ok": True, "command": "swarm.a2a", "swarm_id": swarm_id, "revision": rev,
            "a2a_id": msg_id, "from_worker": sender, "to_worker": target,
            "context_refs": norm_refs, "woken": woken, "deferred": deferred,
        }
        if req:
            store.record_rpc_request(conn, rpc_scope, req, res_out, now=now)
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()

    launch_batch(dbp, swarm_id, launches, ws_root=ws_root, sync=sync, runner=runner, verifier_fn=verifier_fn, spawn_fn=spawn_fn)
    return res_out


def swarm_health(
    swarm_id: str,
    *,
    stall_sec: int = 180,
    auto_trip_budget: bool = True,
    project_root: str | Path | None = None,
    db_path: str | Path | None = None,
    pid_alive_fn=None,
    kill_runner=None,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Headless AI-coordinator health & budget guard (0-token, stdlib-only)."""
    if int(stall_sec) < 1:
        return _err("INVALID_ARGUMENT", "stall_sec must be >= 1", swarm_id=swarm_id)
    dbp = _db_for(project_root, db_path)
    conn = store.connect(dbp)
    try:
        sw = store.get_swarm(conn, swarm_id)
        if not sw:
            return _err("NOT_FOUND", "swarm not found", swarm_id=swarm_id)
        reaped_cnt = store.reap_dead_workers(conn, swarm_id, pid_alive_fn=pid_alive_fn)
        now = float(now_ts) if now_ts is not None else time.time()
        budget = store.check_swarm_budget(conn, swarm_id)
        workers = store.list_workers(conn, swarm_id)

        tripped_workers: list[str] = []
        if budget["exceeded"] and auto_trip_budget:
            active_rows = [w for w in workers if w["state"] in store.ACTIVE_STATES]
            for w in active_rows:
                wname = str(w["worker_name"])
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    "UPDATE workers SET cancel_requested = 1, updated_at = ? "
                    "WHERE swarm_id = ? AND worker_name = ? AND state IN ('working', 'waiting')",
                    (now, swarm_id, wname),
                )
                fresh_w = store.get_worker(conn, swarm_id, wname) or w
                conn.execute("COMMIT")
                still_alive: list[int] = []
                if fresh_w.get("child_pid") or fresh_w.get("pid"):
                    _, still_alive = rt.kill_process_tree(
                        fresh_w.get("child_pid"), fresh_w.get("pid"), runner=kill_runner, pid_alive_fn=pid_alive_fn,
                    )
                if not still_alive:
                    conn.execute("BEGIN IMMEDIATE")
                    cur_upd = conn.execute(
                        "UPDATE workers SET state = 'killed', pid = NULL, child_pid = NULL, "
                        "error = ?, finished_at = ?, updated_at = ? "
                        "WHERE swarm_id = ? AND worker_name = ? AND state IN ('working', 'waiting')",
                        (
                            f"SWARM_BUDGET_EXCEEDED ({budget['tokens_used']}/{budget['global_token_budget']})",
                            now, now, swarm_id, wname,
                        ),
                    )
                    if cur_upd.rowcount:
                        tripped_workers.append(wname)
                    conn.execute("COMMIT")
            if tripped_workers:
                conn.execute("BEGIN IMMEDIATE")
                store.record_board_post(
                    conn, swarm_id, author="system", kind="system",
                    body=(
                        f"Circuit breaker tripped SWARM_BUDGET_EXCEEDED "
                        f"({budget['tokens_used']}/{budget['global_token_budget']}): "
                        f"killed {', '.join(tripped_workers)}"
                    ),
                    now=now,
                )
                store.bump_revision(conn, swarm_id, now=now)
                conn.execute("COMMIT")
            workers = store.list_workers(conn, swarm_id)
            budget = store.check_swarm_budget(conn, swarm_id)

        fresh = store.get_swarm(conn, swarm_id) or sw
        proj_workers = [store.worker_projection(w) for w in workers]
        counts = store.counts_by_state(proj_workers)

        stalled_workers: list[dict[str, Any]] = []
        failed_workers: list[dict[str, Any]] = []
        for w in workers:
            st = str(w["state"])
            if st == "working":
                hb = w.get("last_heartbeat_at")
                ref_ts = float(hb) if hb is not None else float(w.get("started_at") or w.get("updated_at") or now)
                silent = max(0.0, now - ref_ts)
                if silent >= float(stall_sec):
                    stalled_workers.append({
                        "worker_name": str(w["worker_name"]),
                        "harness": str(w.get("harness") or "pi"),
                        "model": str(w.get("model") or ""),
                        "silent_sec": round(silent, 1),
                        "last_heartbeat_at": float(hb) if hb is not None else None,
                        "last_line": w.get("last_line"),
                    })
            elif st == "failed":
                failed_workers.append({"worker_name": str(w["worker_name"]), "error": w.get("error")})

        alerts: list[str] = []
        if tripped_workers:
            alerts.append(
                f"global token budget exceeded ({budget['tokens_used']}/{budget['global_token_budget']}), "
                f"killed {', '.join(tripped_workers)}"
            )
        elif budget["exceeded"]:
            alerts.append(f"global token budget exceeded ({budget['tokens_used']}/{budget['global_token_budget']})")
        elif budget["warning"]:
            pct = int(round(budget["ratio"] * 100))
            alerts.append(f"global token budget at {pct}% ({budget['tokens_used']}/{budget['global_token_budget']})")
        if stalled_workers:
            names_s = ", ".join(f"{x['worker_name']} ({x['silent_sec']:.0f}s)" for x in stalled_workers)
            alerts.append(f"stalled worker(s): {names_s}")
        if failed_workers:
            alerts.append(f"failed worker(s): {', '.join(x['worker_name'] for x in failed_workers)}")
        if reaped_cnt:
            alerts.append(f"reaped {reaped_cnt} dead supervisor(s)")

        b_cnt_row = conn.execute("SELECT COUNT(*) AS n FROM board_posts WHERE swarm_id = ? AND kind != 'system'", (swarm_id,)).fetchone()
        board_posts_cnt = int(b_cnt_row["n"]) if b_cnt_row else 0
        posts_per_worker = round(board_posts_cnt / max(1, len(workers)), 2)

        return {
            "ok": True,
            "command": "swarm.health",
            "swarm_id": swarm_id,
            "status": fresh["status"],
            "ir_contract": str(fresh.get("ir_contract") or ""),
            "revision": int(fresh["revision"]),
            "counts": counts,
            "budget": budget,
            "board_chatter": {"non_system_posts": board_posts_cnt, "workers": len(workers), "posts_per_worker": posts_per_worker},
            "circuit_breaker_tripped": bool(budget["exceeded"]),
            "tripped_workers": tripped_workers,
            "reaped_count": int(reaped_cnt),
            "stalled_workers": stalled_workers,
            "failed_workers": failed_workers,
            "needs_user_alert": bool(alerts),
            "alert_summary": "; ".join(alerts),
        }
    finally:
        conn.close()


def swarm_model(
    swarm_id: str,
    *,
    model: str = "",
    project_root: str | Path | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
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
        return {
            "ok": True,
            "command": "swarm.model",
            "swarm_id": swarm_id,
            "revision": int(sw["revision"]),
            "default_model": sw["default_model"],
        }
    finally:
        conn.close()
