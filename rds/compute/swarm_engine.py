"""Unified 17-operation RLM coroutine & multi-harness RDS Swarm coordinator engine (0-token, stdlib-only)."""

from __future__ import annotations

import contextlib
import json
import sys
import time
from pathlib import Path
from typing import Any

from rds.compute import harness as rds_harness
from rds.compute import harness_route as _route
from rds.compute import swarm_runner as rt
from rds.compute import swarm_store as store

sys.dont_write_bytecode = True

VALID_MODES = ("inherit", "share", "branch")


def _err(code: str, message: str, *, swarm_id: str = "", revision: int = 0, retry_after_sec: int | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"ok": False, "error_code": code, "error": str(message)[:240]}
    if retry_after_sec is not None:
        out["retry_after_sec"] = int(retry_after_sec)
    if swarm_id:
        out["swarm_id"], out["revision"] = swarm_id, int(revision)
    return out


def _rb_err(conn, code: str, message: str, *, swarm_id: str = "", revision: int = 0, retry_after_sec: int | None = None) -> dict[str, Any]:
    if conn.in_transaction:
        conn.execute("ROLLBACK")
    return _err(code, message, swarm_id=swarm_id, revision=revision, retry_after_sec=retry_after_sec)


def _db_for(project_root: str | Path | None = None, db_path: str | Path | None = None) -> Path:
    return Path(db_path).resolve() if db_path else store.default_db_path(Path(project_root).resolve() if project_root else Path.cwd().resolve())


@contextlib.contextmanager
def _open_db(dbp: Path):
    conn = store.connect(dbp)
    try:
        yield conn
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def _snapshot(conn, swarm: dict[str, Any], *, command: str, wave: int | None = None, board_limit: int = 20, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    sid = swarm["swarm_id"]
    fresh, wrows = store.get_swarm(conn, sid) or swarm, store.list_workers(conn, sid, wave=wave)
    all_rows = wrows if wave is None else store.list_workers(conn, sid)
    res: dict[str, Any] = {
        "ok": True, "command": command, "swarm_id": sid, "title": fresh["title"], "status": fresh["status"],
        "default_model": fresh["default_model"], "default_harness": fresh.get("default_harness") or "pi",
        "ir_contract": str(fresh.get("ir_contract") or ""), "revision": int(fresh["revision"]),
        "budget": store.check_swarm_budget(conn, sid), "counts": store.counts_by_state([store.worker_projection(r) for r in all_rows]),
        "workers": [store.worker_projection(r) for r in wrows],
        "board": [store.board_projection(r) for r in store.list_board_posts(conn, sid, after=0, limit=board_limit)],
        "tombstones": [store.tombstone_projection(r) for r in store.list_tombstones(conn, sid, active_only=True)],
    }
    if extra:
        res.update(extra)
    return res


def launch_batch(dbp: Path, swarm_id: str, launches: list[tuple[str, str, bool]], *, ws_root: Path, sync: bool = False, runner=None, verifier_fn=None, spawn_fn=None) -> None:
    for wname, lid, w_en in launches:
        if sync or runner is not None:
            rt.run_worker_once(dbp, swarm_id, wname, lid, write_enabled=w_en, runner=runner, verifier_fn=verifier_fn)
            continue
        try:
            pid = (spawn_fn or rt.spawn_supervisor)(
                db_path=dbp, swarm_id=swarm_id, worker_name=wname, launch_id=lid, log_path=ws_root / "logs" / f"{wname}.log", write_enabled=w_en,
            )
        except Exception as exc:
            with _open_db(dbp) as c:
                now = time.time()
                c.execute("BEGIN IMMEDIATE")
                c.execute(
                    "UPDATE workers SET state='failed', error=?, pid=NULL, child_pid=NULL, finished_at=?, updated_at=? "
                    "WHERE swarm_id=? AND worker_name=? AND launch_id=? AND state='waiting'",
                    (f"SPAWN_FAILED: {type(exc).__name__}", now, now, swarm_id, wname, lid),
                )
                store.record_board_post(c, swarm_id, worker_name=wname, author="system", kind="system", body=f"Failed to spawn {wname}: {type(exc).__name__}", now=now)
                store.bump_revision(c, swarm_id, now=now)
                c.execute("COMMIT")
            continue
        if pid:
            with _open_db(dbp) as c:
                c.execute("BEGIN IMMEDIATE")
                c.execute(
                    "UPDATE workers SET pid=COALESCE(pid, ?), updated_at=? WHERE swarm_id=? AND worker_name=? AND launch_id=? AND state IN ('waiting','working')",
                    (int(pid), time.time(), swarm_id, wname, lid),
                )
                c.execute("COMMIT")


def _launch_and_snapshot(
    dbp: Path, swarm_id: str, launches: list[tuple[str, str, bool]], *, ws_root: Path, command: str,
    extra: dict[str, Any], sync: bool, runner, verifier_fn, spawn_fn, rpc_scope: str = "", req: str = "",
) -> dict[str, Any]:
    launch_batch(dbp, swarm_id, launches, ws_root=ws_root, sync=sync, runner=runner, verifier_fn=verifier_fn, spawn_fn=spawn_fn)
    with _open_db(dbp) as conn2:
        sw2 = store.get_swarm(conn2, swarm_id)
        assert sw2 is not None
        snap = _snapshot(conn2, sw2, command=command, extra=extra)
        if rpc_scope and req:
            conn2.execute("BEGIN IMMEDIATE")
            store.record_rpc_request(conn2, rpc_scope, req, snap)
            conn2.execute("COMMIT")
        return snap


def parse_context_ref_cli(items: list[str] | None) -> list[Any]:
    out: list[Any] = []
    for raw in items or ():
        if not (s := str(raw).strip()):
            continue
        if s.startswith("{"):
            with contextlib.suppress(ValueError):
                if isinstance(obj := json.loads(s), dict):
                    out.append(obj)
                    continue
        out.append(s)
    return out


def _is_valid_harness(name: str) -> bool:
    return name in rds_harness.VALID_HARNESS_OPTS or name in set(rds_harness.list_registered_harnesses())


def _validate_spawn_opts(
    *, swarm_id: str, workspace_mode: str = "", harness: str = "", token_budget: int | None = None,
    max_depth: int | None = None, auto_rework: int = 0, timeout_sec: int | None = None,
) -> dict[str, Any] | None:
    if workspace_mode and workspace_mode not in VALID_MODES:
        return _err("INVALID_ARGUMENT", f"workspace_mode must be one of {', '.join(VALID_MODES)}", swarm_id=swarm_id)
    if (req_h := (harness or "").strip().lower()) and not _is_valid_harness(req_h):
        return _err("INVALID_ARGUMENT", f"harness must be one of {', '.join(rds_harness.VALID_HARNESS_OPTS)}", swarm_id=swarm_id)
    if token_budget is not None and int(token_budget) < 0:
        return _err("INVALID_ARGUMENT", "token_budget must be >= 0", swarm_id=swarm_id)
    if max_depth is not None and int(max_depth) < 1:
        return _err("INVALID_ARGUMENT", "max_depth must be >= 1", swarm_id=swarm_id)
    if int(auto_rework) < 0 or int(auto_rework) > 10:
        return _err("INVALID_ARGUMENT", "auto_rework must be between 0 and 10", swarm_id=swarm_id)
    if timeout_sec is not None and int(timeout_sec) < 1:
        return _err("INVALID_ARGUMENT", "timeout_sec must be >= 1", swarm_id=swarm_id)
    return None


def _begin_active_swarm(
    conn, swarm_id: str, *, pid_alive_fn=None, check_budget: bool = True, rpc_scope: str = "", request_id: str = ""
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    conn.execute("BEGIN IMMEDIATE")
    if not (sw := store.get_swarm(conn, swarm_id)):
        return None, _rb_err(conn, "NOT_FOUND", "swarm not found", swarm_id=swarm_id)
    if sw["status"] != "active":
        return None, _rb_err(conn, "CONFLICT", "swarm is finalized", swarm_id=swarm_id, revision=sw["revision"])
    if rpc_scope and request_id and (cached := store.get_rpc_request(conn, rpc_scope, request_id)) is not None:
        conn.execute("COMMIT")
        return None, {**cached, "idempotent": True}
    store.reap_dead_workers(conn, swarm_id, pid_alive_fn=pid_alive_fn, in_tx=True)
    sw = store.get_swarm(conn, swarm_id) or sw
    if check_budget and (gb := store.check_swarm_budget(conn, swarm_id))["exceeded"]:
        msg = f"swarm global_token_budget exhausted ({gb['tokens_used']}/{gb['global_token_budget']})"
        return None, _rb_err(conn, "SWARM_BUDGET_EXCEEDED", msg, swarm_id=swarm_id, revision=sw["revision"])
    return sw, None


def _resolve_worker_pair(
    sw: dict[str, Any], *, swarm_id: str, req_harness: str, explicit_model: str, role: str,
    write_enabled: bool, count: int = 1, fallback_harness: str = "", tier: str = "",
) -> tuple[str, str, dict[str, Any] | None]:
    eff_harness = req_harness or fallback_harness or str(sw.get("default_harness") or "pi")
    explicit_m = (explicit_model or "").strip()
    sw_def_m = "" if str(sw.get("default_model") or "").strip().lower() in ("", "auto") else str(sw["default_model"]).strip()
    if (
        not req_harness and eff_harness == "pi" and explicit_m
        and _route.infer_harness_for_model(explicit_m)[0] == "codex"
        and not _route.is_model_compatible_with_harness(explicit_m, "pi")
    ):
        eff_harness = "codex"
    if eff_harness == "auto" and count > 1:
        sel = _route.select_harness("auto", role=role, tier=tier, write_enabled=write_enabled, model=explicit_m)
        return sel["harness"], (sel["model"] or explicit_m or sw_def_m), None
    if eff_harness == "auto":
        return eff_harness, (explicit_m or ("" if str(sw.get("default_harness") or "") == "auto" else sw_def_m)), None
    return eff_harness, (explicit_m or sw_def_m), None


def _spawn_workers_in_tx(
    conn, sw: dict[str, Any], *, swarm_id: str, names: list[str], briefs: list[str], parents_in: list[str],
    parent_rows: list[dict[str, Any]], parent_call_id: str | None, wave: int, depth: int, max_depth: int,
    eff_budget: int, eff_mode: str, req_harness: str, fallback_harness: str, model: str, write: bool,
    verify_cmd: str, context_refs: list[Any], suspend: bool, auto_rework: int, fast: bool | None, effort: str,
    ir_contract: str, write_scope: Any, protect_paths: Any, tier: str, auto_escalate: bool,
    timeout_sec: int | None, req: str, post_spawn_board: bool, default_fast_src: Any, default_effort_src: str,
    default_ir_src: str,
) -> tuple[list[tuple[str, str, bool]], Path | None, dict[str, Any] | None]:
    all_existing = store.list_workers(conn, swarm_id)
    existing_names = {w["worker_name"] for w in all_existing}
    for wname in names:
        if wname in existing_names:
            return [], None, _rb_err(conn, "CONFLICT", f"worker already exists: {wname}", swarm_id=swarm_id, revision=sw["revision"])
    count = len(names)
    if len(all_existing) + count > int(sw["max_workers"]):
        return [], None, _rb_err(conn, "CAPACITY", "max_workers reached", swarm_id=swarm_id, revision=sw["revision"], retry_after_sec=12)
    if sum(1 for w in all_existing if w["state"] in store.ACTIVE_STATES) + count > int(sw["max_parallel"]):
        return [], None, _rb_err(conn, "CAPACITY", "max_parallel reached", swarm_id=swarm_id, revision=sw["revision"], retry_after_sec=12)

    norm_scopes, norm_protect = store.normalize_write_scopes(write_scope), store.normalize_write_scopes(protect_paths)
    if colls := store.check_write_scope_collisions(all_existing, norm_scopes, workspace_mode=eff_mode, write_enabled=bool(write)):
        msg = f"overlapping write_scope on active inherit-mode worker(s): {', '.join(colls[:4])}"
        return [], None, _rb_err(conn, "WRITE_SCOPE_CONFLICT", msg, swarm_id=swarm_id, revision=sw["revision"])
    if count > 1 and bool(write) and eff_mode == "inherit" and norm_scopes:
        msg = "n > 1 write batch in inherit mode shares write_scope; use workspace_mode='branch' or 'share'"
        return [], None, _rb_err(conn, "WRITE_SCOPE_CONFLICT", msg, swarm_id=swarm_id, revision=sw["revision"])

    eff_harness, eff_model, pair_err = _resolve_worker_pair(
        sw, swarm_id=swarm_id, req_harness=req_harness, explicit_model=model, role=names[0],
        write_enabled=bool(write), count=count, fallback_harness=fallback_harness, tier=(tier or "").strip(),
    )
    if pair_err:
        conn.execute("ROLLBACK")
        return [], None, pair_err

    eff_ir = (ir_contract or "").strip() or default_ir_src
    eff_vcmd = (verify_cmd or "").strip() or sw.get("verify_cmd")
    eff_to = int(timeout_sec) if timeout_sec is not None else int(sw["timeout_sec"])
    eff_fast_db = default_fast_src if fast is None else int(bool(fast))
    eff_effort = (effort or "").strip() or default_effort_src
    norm_refs = rt.normalize_context_refs(context_refs)
    now, ws_root, proj_root = time.time(), Path(sw["workspace_root"]), Path(sw["project_root"])
    launches: list[tuple[str, str, bool]] = []
    for idx, (wname, wbrief) in enumerate(zip(names, briefs)):
        workdir, branch, patches = store.prepare_workspace(
            swarm_id=swarm_id, worker_name=wname, mode=eff_mode, project_root=proj_root,
            workspace_root=ws_root, base_ref=sw["base_ref"], parent_rows=parent_rows,
        )
        w_refs = rt.collect_parent_context_refs(
            parent_rows, patches, norm_refs, overflow_index_path=ws_root / "receipts" / f"{wname}_refs_index.json",
        )
        lid = store.new_launch_id()
        w_req = (req if idx == 0 else f"{req}#{idx}") if req else None
        conn.execute(
            "INSERT INTO workers (swarm_id, worker_name, wave, parent_workers, parent_call_id, depth, max_depth, "
            "state, harness, workspace_mode, workdir, branch, model, brief, context_refs_json, token_budget, "
            "auto_rework_max, suspend_on_finish, fast_mode, effort, ir_contract, owned_paths_json, protect_paths_json, "
            "capability_tier, auto_escalate, request_id, launch_id, write_enabled, verify_cmd, timeout_sec, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'waiting', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                swarm_id, wname, wave, json.dumps(parents_in, ensure_ascii=False), parent_call_id, depth, max_depth,
                eff_harness, eff_mode, str(workdir), branch, eff_model, wbrief, json.dumps(w_refs, ensure_ascii=False),
                eff_budget, max(0, int(auto_rework)), int(bool(suspend)), eff_fast_db, eff_effort, eff_ir,
                json.dumps(norm_scopes, ensure_ascii=False), json.dumps(norm_protect, ensure_ascii=False),
                (tier or "").strip(), int(bool(auto_escalate)), w_req, lid, int(bool(write)), eff_vcmd, eff_to, now, now,
            ),
        )
        if post_spawn_board:
            store.record_board_post(
                conn, swarm_id, worker_name=wname, author="coordinator", kind="status", now=now,
                body=f"Spawned {wname} (wave {wave}, harness={eff_harness}, mode={eff_mode}, model={eff_model})",
            )
        launches.append((wname, lid, bool(write)))
    store.bump_revision(conn, swarm_id, now=now)
    conn.execute("COMMIT")
    return launches, ws_root, None


def _stop_active_worker_pids(
    conn, swarm_id: str, worker_name: str, *, expected_launch_id: str | None = None,
    kill_runner=None, pid_alive_fn=None, now: float | None = None,
) -> tuple[list[int], list[int], bool]:
    """Flag cancel_requested=1, re-read fresh child/supervisor PIDs before commit, then terminate process tree."""
    ts = time.time() if now is None else now
    cond = "swarm_id=? AND worker_name=? AND state IN ('working','waiting')"
    if expected_launch_id is not None:
        sql = f"UPDATE workers SET cancel_requested=1, updated_at=? WHERE {cond} AND COALESCE(launch_id,'')=COALESCE(?,'')"
        cur = conn.execute(sql, (ts, swarm_id, worker_name, expected_launch_id))
    else:
        cur = conn.execute(f"UPDATE workers SET cancel_requested=1, updated_at=? WHERE {cond}", (ts, swarm_id, worker_name))
    matched, fresh_w = (cur.rowcount > 0), (store.get_worker(conn, swarm_id, worker_name) or {})
    conn.execute("COMMIT")
    if not matched:
        return [], [], False
    if fresh_w.get("child_pid") or fresh_w.get("pid"):
        kp, alive = rt.kill_process_tree(fresh_w.get("child_pid"), fresh_w.get("pid"), runner=kill_runner, pid_alive_fn=pid_alive_fn)
        return kp, alive, True
    return [], [], True


def swarm_harnesses(
    *, include_version: bool = True, include_auth: bool = True, include_optional: bool = False,
    include_custom: bool = True, timeout: float = 4.0, which_fn=None, runner=None,
) -> dict[str, Any]:
    """Probe locally installed harness CLIs and return availability, auth status, and latencies."""
    rep = _route.probe_harnesses(
        include_version=include_version, include_auth=include_auth, include_optional=include_optional,
        include_custom=include_custom, timeout=timeout, which_fn=which_fn, runner=runner,
    )
    rep["command"] = "swarm.harnesses"
    return rep


def swarm_init(
    *, title: str, project_root: str | Path | None = None, model: str = "", harness: str = "pi",
    workspace_mode: str = "branch", base_ref: str = "", max_parallel: int = 4, max_workers: int = 32,
    max_depth: int = 3, token_budget: int = 0, global_token_budget: int = 0, fast: bool | None = None,
    effort: str = "", ir_contract: str = "", timeout_sec: int = 300, verify_cmd: str = "",
    request_id: str = "", db_path: str | Path | None = None,
) -> dict[str, Any]:
    if not (title_s := (title or "").strip()):
        return _err("INVALID_ARGUMENT", "title is required")
    if workspace_mode not in VALID_MODES:
        return _err("INVALID_ARGUMENT", f"workspace_mode must be one of {', '.join(VALID_MODES)}")
    eff_harness = (harness or "pi").strip().lower()
    if not _is_valid_harness(eff_harness):
        return _err("INVALID_ARGUMENT", f"harness must be one of {', '.join(rds_harness.VALID_HARNESS_OPTS)}")
    if max_parallel < 1 or max_workers < 1 or timeout_sec < 1 or max_depth < 1 or token_budget < 0 or global_token_budget < 0:
        return _err("INVALID_ARGUMENT", "max_parallel, max_workers, max_depth, timeout_sec must be >= 1 and budgets >= 0")
    root = Path(project_root).resolve() if project_root else Path.cwd().resolve()
    if not root.is_dir():
        return _err("INVALID_ARGUMENT", "project_root does not exist")
    dbp = _db_for(root, db_path)
    with _open_db(dbp) as conn:
        conn.execute("BEGIN IMMEDIATE")
        req = (request_id or "").strip() or None
        if req and (existing := conn.execute("SELECT * FROM swarms WHERE request_id = ?", (req,)).fetchone()):
            conn.execute("COMMIT")
            return _snapshot(conn, dict(existing), command="swarm.init")
        sid, now = store.new_swarm_id(), time.time()
        ws_root = dbp.parent / sid
        ws_root.mkdir(parents=True, exist_ok=True)
        eff_model = ((model or "").strip() or "auto") if eff_harness == "auto" else rt.resolve_swarm_model(model)
        conn.execute(
            "INSERT INTO swarms (swarm_id, title, project_root, base_ref, workspace_root, default_model, default_harness, "
            "default_workspace_mode, max_parallel, max_workers, default_max_depth, default_token_budget, global_token_budget, "
            "default_fast, default_effort, ir_contract, timeout_sec, verify_cmd, status, revision, request_id, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', 0, ?, ?, ?)",
            (
                sid, title_s, str(root), store.resolve_base_ref(root, base_ref), str(ws_root), eff_model, eff_harness, workspace_mode,
                int(max_parallel), int(max_workers), int(max_depth), int(token_budget), int(global_token_budget),
                (None if fast is None else int(bool(fast))), (effort or "").strip(), (ir_contract or "").strip(),
                int(timeout_sec), (verify_cmd or "").strip() or None, req, now, now,
            ),
        )
        store.record_board_post(
            conn, sid, author="coordinator", kind="system", now=now,
            body=f"Initialized swarm '{title_s}' harness={eff_harness} model={eff_model} mode={workspace_mode} max_depth={max_depth}",
        )
        conn.execute("COMMIT")
        sw = store.get_swarm(conn, sid)
        assert sw is not None
        return _snapshot(conn, sw, command="swarm.init")


def swarm_add(
    swarm_id: str, *, name: str, n: int | None = None, brief: str = "", tasks: list[str] | None = None,
    from_workers: list[str] | None = None, write: bool = False, allow_unverified: bool = False,
    harness: str = "", model: str = "", workspace_mode: str = "", verify_cmd: str = "",
    context_refs: list[Any] | None = None, token_budget: int | None = None, max_depth: int | None = None,
    suspend: bool = False, auto_rework: int = 0, fast: bool | None = None, effort: str = "",
    ir_contract: str = "", write_scope: list[str] | str | None = None, protect_paths: list[str] | str | None = None,
    tier: str = "", auto_escalate: bool = False, timeout_sec: int | None = None, request_id: str = "",
    project_root: str | Path | None = None, db_path: str | Path | None = None,
    command_name: str = "swarm.add", sync: bool = False, runner=None, verifier_fn=None, spawn_fn=None, pid_alive_fn=None,
) -> dict[str, Any]:
    prefix = (name or "").strip()
    if not store.valid_worker_name(prefix):
        return _err("INVALID_ARGUMENT", "invalid worker name", swarm_id=swarm_id)
    task_list, brief_s = [str(t).strip() for t in (tasks or []) if str(t).strip()], (brief or "").strip()
    if not brief_s and not task_list:
        return _err("INVALID_ARGUMENT", "brief or tasks is required", swarm_id=swarm_id)
    count = len(task_list) if (n is None and task_list) else (1 if n is None else int(n))
    if count < 1 or count > 64:
        return _err("INVALID_ARGUMENT", "n must be between 1 and 64", swarm_id=swarm_id)
    if task_list and len(task_list) != count:
        return _err("INVALID_ARGUMENT", f"tasks count ({len(task_list)}) must equal n ({count})", swarm_id=swarm_id)
    if err := _validate_spawn_opts(
        swarm_id=swarm_id, workspace_mode=workspace_mode, harness=harness, token_budget=token_budget,
        max_depth=max_depth, auto_rework=auto_rework, timeout_sec=timeout_sec,
    ):
        return err
    briefs = task_list if task_list else [brief_s] * count
    names = [prefix] if count == 1 else [prefix, *[f"{prefix}-{i}" for i in range(2, count + 1)]]
    parents_in = [str(p).strip() for p in (from_workers or []) if str(p).strip()]
    dbp, req = _db_for(project_root, db_path), (request_id or "").strip()
    with _open_db(dbp) as conn:
        sw, b_err = _begin_active_swarm(conn, swarm_id, pid_alive_fn=pid_alive_fn, check_budget=True)
        if b_err or sw is None:
            return b_err or _err("NOT_FOUND", "swarm not found", swarm_id=swarm_id)
        if req and (existing := conn.execute("SELECT * FROM workers WHERE swarm_id = ? AND request_id = ?", (swarm_id, req)).fetchone()):
            conn.execute("COMMIT")
            return _snapshot(conn, sw, command=command_name, extra={"idempotent": True, "added": [existing["worker_name"]]})
        parent_rows: list[dict[str, Any]] = []
        for pname in parents_in:
            if not (prow := store.get_worker(conn, swarm_id, pname)):
                return _rb_err(conn, "NOT_FOUND", f"parent worker not found: {pname}", swarm_id=swarm_id, revision=sw["revision"])
            if prow["state"] not in store.RESUMABLE_STATES:
                msg = f"parent worker '{pname}' must be done or suspended (currently {prow['state']})"
                return _rb_err(conn, "CONFLICT", msg, swarm_id=swarm_id, revision=sw["revision"])
            if prow.get("verifier_status") == "failed" and not allow_unverified:
                msg = f"parent worker '{pname}' failed verification; pass --allow-unverified to expand"
                return _rb_err(conn, "VERIFIER_FAILED", msg, swarm_id=swarm_id, revision=sw["revision"])
            parent_rows.append(prow)
        wave = (max(int(p["wave"]) for p in parent_rows) + 1) if parent_rows else 1
        depth = (max(int(p.get("depth") or 1) for p in parent_rows) + 1) if parent_rows else 1
        p_cap = min(int(p.get("max_depth") or sw.get("default_max_depth") or 3) for p in parent_rows) if parent_rows else int(sw.get("default_max_depth") or 3)
        eff_max_depth = min(p_cap, int(max_depth)) if (parent_rows and max_depth is not None) else (int(max_depth) if max_depth is not None else p_cap)
        if depth > eff_max_depth:
            return _rb_err(conn, "MAX_DEPTH_EXCEEDED", f"depth {depth} exceeds max_depth {eff_max_depth}", swarm_id=swarm_id, revision=sw["revision"])
        eff_budget = int(token_budget) if token_budget is not None else int(sw.get("default_token_budget") or 0)
        launches, ws_root, sp_err = _spawn_workers_in_tx(
            conn, sw, swarm_id=swarm_id, names=names, briefs=briefs, parents_in=parents_in, parent_rows=parent_rows,
            parent_call_id=(parents_in[0] if len(parents_in) == 1 else None), wave=wave, depth=depth, max_depth=eff_max_depth,
            eff_budget=eff_budget, eff_mode=(workspace_mode or sw["default_workspace_mode"]), req_harness=(harness or "").strip().lower(),
            fallback_harness="", model=model, write=write, verify_cmd=verify_cmd, context_refs=(context_refs or []),
            suspend=suspend, auto_rework=auto_rework, fast=fast, effort=effort, ir_contract=ir_contract,
            write_scope=write_scope, protect_paths=protect_paths, tier=tier, auto_escalate=auto_escalate,
            timeout_sec=timeout_sec, req=req, post_spawn_board=True, default_fast_src=sw.get("default_fast"),
            default_effort_src=str(sw.get("default_effort") or ""), default_ir_src=str(sw.get("ir_contract") or "").strip(),
        )
        if sp_err or ws_root is None:
            return sp_err or _err("INTERNAL_ERROR", "spawn failed", swarm_id=swarm_id)
    return _launch_and_snapshot(
        dbp, swarm_id, launches, ws_root=ws_root, command=command_name, extra={"added": names, "wave": wave},
        sync=sync, runner=runner, verifier_fn=verifier_fn, spawn_fn=spawn_fn,
    )


def swarm_expand(swarm_id: str, *, from_workers: list[str], name: str, **kwargs: Any) -> dict[str, Any]:
    parents = [str(p).strip() for p in (from_workers or []) if str(p).strip()]
    if not parents:
        return _err("INVALID_ARGUMENT", "expand requires at least one --from parent worker", swarm_id=swarm_id)
    return swarm_add(swarm_id, name=name, from_workers=parents, command_name="swarm.expand", **kwargs)


def swarm_call(
    swarm_id: str, *, parent_worker: str, name: str, brief: str, harness: str = "", model: str = "",
    workspace_mode: str = "", write: bool = False, suspend: bool = True, context_refs: list[Any] | None = None,
    token_budget: int | None = None, max_depth: int | None = None, verify_cmd: str = "", auto_rework: int = 0,
    fast: bool | None = None, effort: str = "", ir_contract: str = "", write_scope: list[str] | str | None = None,
    protect_paths: list[str] | str | None = None, tier: str = "", auto_escalate: bool = False,
    timeout_sec: int | None = None, request_id: str = "", project_root: str | Path | None = None,
    db_path: str | Path | None = None, sync: bool = False, runner=None, verifier_fn=None, spawn_fn=None, pid_alive_fn=None,
) -> dict[str, Any]:
    """RLM recursive child coroutine spawn (`depth = parent.depth + 1 <= max_depth`) inheriting remaining budget & lossless refs."""
    child_name, parent_name, brief_s = (name or "").strip(), (parent_worker or "").strip(), (brief or "").strip()
    if not store.valid_worker_name(child_name):
        return _err("INVALID_ARGUMENT", "invalid child worker name", swarm_id=swarm_id)
    if not parent_name or not brief_s:
        return _err("INVALID_ARGUMENT", "parent_worker and brief are required", swarm_id=swarm_id)
    if err := _validate_spawn_opts(
        swarm_id=swarm_id, workspace_mode=workspace_mode, harness=harness, token_budget=token_budget,
        max_depth=max_depth, auto_rework=auto_rework, timeout_sec=timeout_sec,
    ):
        return err
    dbp, req = _db_for(project_root, db_path), (request_id or "").strip()
    with _open_db(dbp) as conn:
        sw, b_err = _begin_active_swarm(conn, swarm_id, pid_alive_fn=pid_alive_fn, check_budget=True)
        if b_err or sw is None:
            return b_err or _err("NOT_FOUND", "swarm not found", swarm_id=swarm_id)
        if req and (existing := conn.execute("SELECT * FROM workers WHERE swarm_id = ? AND request_id = ?", (swarm_id, req)).fetchone()):
            conn.execute("COMMIT")
            return _snapshot(conn, sw, command="swarm.call", extra={"idempotent": True, "called": existing["worker_name"]})
        if not (prow := store.get_worker(conn, swarm_id, parent_name)):
            return _rb_err(conn, "NOT_FOUND", f"parent worker not found: {parent_name}", swarm_id=swarm_id, revision=sw["revision"])
        if prow["state"] in store.TERMINAL_STATES:
            return _rb_err(conn, "CONFLICT", f"parent worker '{parent_name}' is terminal ({prow['state']})", swarm_id=swarm_id, revision=sw["revision"])
        parent_depth, parent_max = int(prow.get("depth") or 1), int(prow.get("max_depth") or sw.get("default_max_depth") or 3)
        child_depth = parent_depth + 1
        if child_depth > parent_max:
            msg = f"recursive call depth {child_depth} exceeds max_depth {parent_max} (parent={parent_name})"
            return _rb_err(conn, "MAX_DEPTH_EXCEEDED", msg, swarm_id=swarm_id, revision=sw["revision"])
        eff_max_depth = min(parent_max, max(child_depth, int(max_depth))) if max_depth is not None else parent_max
        p_budget, p_used = int(prow.get("token_budget") or 0), int(prow.get("tokens_used") or 0)
        if p_budget > 0:
            alloc = sum(max(int(c.get("token_budget") or 0), int(c.get("tokens_used") or 0)) for c in store.list_child_workers(conn, swarm_id, parent_name))
            rem = p_budget - p_used - alloc
            if rem <= 0:
                msg = f"parent '{parent_name}' has no remaining token_budget (budget={p_budget}, used={p_used}, allocated={alloc})"
                return _rb_err(conn, "BUDGET_EXCEEDED", msg, swarm_id=swarm_id, revision=sw["revision"])
            if token_budget is not None and int(token_budget) > rem:
                msg = f"requested child token_budget {int(token_budget)} exceeds parent remaining budget {rem}"
                return _rb_err(conn, "BUDGET_EXCEEDED", msg, swarm_id=swarm_id, revision=sw["revision"])
            eff_budget = int(token_budget) if (token_budget is not None and int(token_budget) > 0) else rem
        else:
            eff_budget = max(0, int(token_budget)) if token_budget is not None else int(sw.get("default_token_budget") or 0)
        launches, ws_root, sp_err = _spawn_workers_in_tx(
            conn, sw, swarm_id=swarm_id, names=[child_name], briefs=[brief_s], parents_in=[parent_name],
            parent_rows=[prow], parent_call_id=parent_name, wave=int(prow["wave"]) + 1, depth=child_depth,
            max_depth=eff_max_depth, eff_budget=eff_budget, eff_mode=(workspace_mode or ("branch" if write else "inherit")),
            req_harness=(harness or "").strip().lower(), fallback_harness=str(sw.get("default_harness") or prow.get("harness") or "pi"),
            model=model, write=write, verify_cmd=verify_cmd, context_refs=(context_refs or []), suspend=suspend,
            auto_rework=auto_rework, fast=fast, effort=effort, ir_contract=ir_contract, write_scope=write_scope,
            protect_paths=protect_paths, tier=tier, auto_escalate=auto_escalate, timeout_sec=timeout_sec, req=req,
            post_spawn_board=False, default_fast_src=(prow.get("fast_mode") if prow.get("fast_mode") is not None else sw.get("default_fast")),
            default_effort_src=str(prow.get("effort") or sw.get("default_effort") or ""),
            default_ir_src=str(prow.get("ir_contract") or sw.get("ir_contract") or "").strip(),
        )
        if sp_err or ws_root is None:
            return sp_err or _err("INTERNAL_ERROR", "call failed", swarm_id=swarm_id)
    return _launch_and_snapshot(
        dbp, swarm_id, launches, ws_root=ws_root, command="swarm.call",
        extra={"called": child_name, "parent_call_id": parent_name, "depth": child_depth},
        sync=sync, runner=runner, verifier_fn=verifier_fn, spawn_fn=spawn_fn,
    )


def swarm_resume(
    swarm_id: str, *, worker: str, message: str, context_refs: list[Any] | None = None, suspend: bool | None = None,
    write: bool | None = None, verify_cmd: str = "", auto_rework: int | None = None, fast: bool | None = None,
    effort: str = "", timeout_sec: int | None = None, request_id: str = "",
    project_root: str | Path | None = None, db_path: str | Path | None = None,
    sync: bool = False, runner=None, verifier_fn=None, spawn_fn=None, pid_alive_fn=None,
) -> dict[str, Any]:
    """Wake a `suspended` (or `done`) coroutine in-place via native harness session ID + lossless delta refs."""
    wname, msg_s = (worker or "").strip(), (message or "").strip()
    if not wname or not msg_s:
        return _err("INVALID_ARGUMENT", "worker and non-empty message are required", swarm_id=swarm_id)
    if auto_rework is not None and (int(auto_rework) < 0 or int(auto_rework) > 10):
        return _err("INVALID_ARGUMENT", "auto_rework must be between 0 and 10", swarm_id=swarm_id)
    if timeout_sec is not None and int(timeout_sec) < 1:
        return _err("INVALID_ARGUMENT", "timeout_sec must be >= 1", swarm_id=swarm_id)
    dbp, req, rpc_scope = _db_for(project_root, db_path), (request_id or "").strip(), f"{swarm_id}:resume:{wname}"
    with _open_db(dbp) as conn:
        sw, b_err = _begin_active_swarm(conn, swarm_id, pid_alive_fn=pid_alive_fn, check_budget=True, rpc_scope=rpc_scope, request_id=req)
        if b_err or sw is None:
            return b_err or _err("NOT_FOUND", "swarm not found", swarm_id=swarm_id)
        if not (w := store.get_worker(conn, swarm_id, wname)):
            return _rb_err(conn, "NOT_FOUND", f"worker not found: {wname}", swarm_id=swarm_id, revision=sw["revision"])
        if w["state"] not in store.RESUMABLE_STATES:
            return _rb_err(conn, "CONFLICT", f"worker '{wname}' cannot be resumed from state '{w['state']}'", swarm_id=swarm_id, revision=sw["revision"])
        t_budget, t_used = int(w.get("token_budget") or 0), int(w.get("tokens_used") or 0)
        if t_budget > 0 and t_used >= t_budget:
            return _rb_err(conn, "BUDGET_EXCEEDED", f"worker '{wname}' exhausted token_budget ({t_used}/{t_budget})", swarm_id=swarm_id, revision=sw["revision"])
        if sum(1 for r in store.list_workers(conn, swarm_id) if r["state"] in store.ACTIVE_STATES) + 1 > int(sw["max_parallel"]):
            return _rb_err(conn, "CAPACITY", "max_parallel reached", swarm_id=swarm_id, revision=sw["revision"], retry_after_sec=12)
        eff_write = bool(int(w.get("write_enabled") or 0)) if write is None else bool(write)
        pend = [*store._loads_json(w.get("pending_mentions"), []), f"[resume] {msg_s}"]
        ws_root = Path(sw["workspace_root"])
        merged_refs = rt.merge_context_refs(
            store._loads_json(w.get("context_refs_json"), []), context_refs or [],
            overflow_index_path=ws_root / "receipts" / f"{wname}_refs_index.json",
        )
        lid, now = store.new_launch_id(), time.time()
        conn.execute(
            "UPDATE workers SET state='waiting', cancel_requested=0, launch_id=?, resume_count=resume_count+1, "
            "pending_mentions=?, context_refs_json=?, write_enabled=?, suspend_on_finish=?, fast_mode=?, effort=?, "
            "verify_cmd=?, auto_rework_max=?, timeout_sec=?, updated_at=? WHERE swarm_id=? AND worker_name=?",
            (
                lid, json.dumps(pend, ensure_ascii=False), json.dumps(merged_refs, ensure_ascii=False), int(eff_write),
                (int(w.get("suspend_on_finish") or 0) if suspend is None else int(bool(suspend))),
                (w.get("fast_mode") if fast is None else int(bool(fast))),
                ((effort or "").strip() or str(w.get("effort") or "")),
                ((verify_cmd or "").strip() or w.get("verify_cmd")),
                (int(w.get("auto_rework_max") or 0) if auto_rework is None else max(0, int(auto_rework))),
                (int(timeout_sec) if timeout_sec is not None else w.get("timeout_sec")), now, swarm_id, wname,
            ),
        )
        store.bump_revision(conn, swarm_id, now=now)
        if req:
            store.record_rpc_request(conn, rpc_scope, req, {"ok": True, "command": "swarm.resume", "swarm_id": swarm_id, "resumed": wname, "launch_id": lid}, now=now)
        conn.execute("COMMIT")
    return _launch_and_snapshot(
        dbp, swarm_id, [(wname, lid, eff_write)], ws_root=ws_root, command="swarm.resume", extra={"resumed": wname},
        sync=sync, runner=runner, verifier_fn=verifier_fn, spawn_fn=spawn_fn, rpc_scope=rpc_scope, req=req,
    )


def swarm_a2a(
    swarm_id: str, *, to_worker: str, message: str, from_worker: str = "coordinator",
    context_refs: list[Any] | None = None, wake: bool = True, request_id: str = "",
    project_root: str | Path | None = None, db_path: str | Path | None = None,
    sync: bool = False, runner=None, verifier_fn=None, spawn_fn=None, pid_alive_fn=None,
) -> dict[str, Any]:
    """Point-to-point agent-to-agent delivery with lossless `context_refs` (never broadcasts to global board)."""
    target, sender, msg_s = (to_worker or "").strip(), (from_worker or "coordinator").strip() or "coordinator", (message or "").strip()
    if not target or not msg_s:
        return _err("INVALID_ARGUMENT", "to_worker and non-empty message are required", swarm_id=swarm_id)
    norm_refs = rt.normalize_context_refs(context_refs or [])
    dbp, req, rpc_scope = _db_for(project_root, db_path), (request_id or "").strip(), f"{swarm_id}:a2a:{target}"
    launches, woken, deferred = [], False, False
    with _open_db(dbp) as conn:
        sw, b_err = _begin_active_swarm(conn, swarm_id, pid_alive_fn=pid_alive_fn, check_budget=False, rpc_scope=rpc_scope, request_id=req)
        if b_err or sw is None:
            return b_err or _err("NOT_FOUND", "swarm not found", swarm_id=swarm_id)
        if sender != "coordinator" and not store.get_worker(conn, swarm_id, sender):
            return _rb_err(conn, "NOT_FOUND", f"sender worker not found: {sender}", swarm_id=swarm_id, revision=sw["revision"])
        if not (w := store.get_worker(conn, swarm_id, target)):
            return _rb_err(conn, "NOT_FOUND", f"target worker not found: {target}", swarm_id=swarm_id, revision=sw["revision"])
        if w["state"] in store.TERMINAL_STATES:
            return _rb_err(conn, "CONFLICT", f"target worker '{target}' is terminal ({w['state']})", swarm_id=swarm_id, revision=sw["revision"])
        now, ws_root = time.time(), Path(sw["workspace_root"])
        msg_id = store.record_a2a_message(conn, swarm_id, from_worker=sender, to_worker=target, message=msg_s, context_refs=norm_refs, now=now)
        merged_refs = rt.merge_context_refs(
            store._loads_json(w.get("context_refs_json"), []), norm_refs,
            overflow_index_path=ws_root / "receipts" / f"{target}_refs_index.json",
        )
        refs_j = json.dumps(merged_refs, ensure_ascii=False)
        t_budget, t_used = int(w.get("token_budget") or 0), int(w.get("tokens_used") or 0)
        budget_ok = (not (t_budget > 0 and t_used >= t_budget)) and (not store.check_swarm_budget(conn, swarm_id)["exceeded"])
        if wake and w["state"] in store.RESUMABLE_STATES:
            active_cnt = sum(1 for r in store.list_workers(conn, swarm_id) if r["state"] in store.ACTIVE_STATES)
            if not budget_ok or active_cnt + 1 > int(sw["max_parallel"]):
                conn.execute("UPDATE workers SET context_refs_json=?, updated_at=? WHERE swarm_id=? AND worker_name=?", (refs_j, now, swarm_id, target))
                deferred = True
            else:
                lid = store.new_launch_id()
                conn.execute(
                    "UPDATE workers SET state='waiting', cancel_requested=0, launch_id=?, resume_count=resume_count+1, "
                    "context_refs_json=?, updated_at=? WHERE swarm_id=? AND worker_name=?",
                    (lid, refs_j, now, swarm_id, target),
                )
                launches.append((target, lid, bool(int(w.get("write_enabled") or 0))))
                woken = True
        else:
            conn.execute("UPDATE workers SET context_refs_json=?, updated_at=? WHERE swarm_id=? AND worker_name=?", (refs_j, now, swarm_id, target))
        rev = store.bump_revision(conn, swarm_id, now=now)
        res_out = {
            "ok": True, "command": "swarm.a2a", "swarm_id": swarm_id, "revision": rev, "a2a_id": msg_id,
            "from_worker": sender, "to_worker": target, "context_refs": norm_refs, "woken": woken, "deferred": deferred,
        }
        if req:
            store.record_rpc_request(conn, rpc_scope, req, res_out, now=now)
        conn.execute("COMMIT")
    launch_batch(dbp, swarm_id, launches, ws_root=ws_root, sync=sync, runner=runner, verifier_fn=verifier_fn, spawn_fn=spawn_fn)
    return res_out


def swarm_status(
    swarm_id: str, *, wave: int | None = None, project_root: str | Path | None = None, db_path: str | Path | None = None, pid_alive_fn=None
) -> dict[str, Any]:
    with _open_db(_db_for(project_root, db_path)) as conn:
        if not (sw := store.get_swarm(conn, swarm_id)):
            return _err("NOT_FOUND", "swarm not found", swarm_id=swarm_id)
        store.reap_dead_workers(conn, swarm_id, pid_alive_fn=pid_alive_fn)
        return _snapshot(conn, sw, command="swarm.status", wave=wave)


def swarm_health(
    swarm_id: str, *, stall_sec: int = 180, auto_trip_budget: bool = True,
    project_root: str | Path | None = None, db_path: str | Path | None = None,
    pid_alive_fn=None, kill_runner=None, now_ts: float | None = None,
) -> dict[str, Any]:
    """Headless AI-coordinator health & budget guard (0-token, stdlib-only)."""
    if int(stall_sec) < 1:
        return _err("INVALID_ARGUMENT", "stall_sec must be >= 1", swarm_id=swarm_id)
    with _open_db(_db_for(project_root, db_path)) as conn:
        if not (sw := store.get_swarm(conn, swarm_id)):
            return _err("NOT_FOUND", "swarm not found", swarm_id=swarm_id)
        reaped_cnt = store.reap_dead_workers(conn, swarm_id, pid_alive_fn=pid_alive_fn)
        now = float(now_ts) if now_ts is not None else time.time()
        budget, workers, tripped = store.check_swarm_budget(conn, swarm_id), store.list_workers(conn, swarm_id), []
        if budget["exceeded"] and auto_trip_budget:
            gb_txt = f"{budget['tokens_used']}/{budget['global_token_budget']}"
            for w in (r for r in workers if r["state"] in store.ACTIVE_STATES):
                wname = str(w["worker_name"])
                conn.execute("BEGIN IMMEDIATE")
                _, alive, matched = _stop_active_worker_pids(conn, swarm_id, wname, kill_runner=kill_runner, pid_alive_fn=pid_alive_fn, now=now)
                if matched and not alive:
                    conn.execute("BEGIN IMMEDIATE")
                    cur = conn.execute(
                        "UPDATE workers SET state='killed', pid=NULL, child_pid=NULL, error=?, finished_at=?, updated_at=? "
                        "WHERE swarm_id=? AND worker_name=? AND state IN ('working','waiting')",
                        (f"SWARM_BUDGET_EXCEEDED ({gb_txt})", now, now, swarm_id, wname),
                    )
                    if cur.rowcount:
                        tripped.append(wname)
                    conn.execute("COMMIT")
            if tripped:
                conn.execute("BEGIN IMMEDIATE")
                cb_msg = f"Circuit breaker tripped SWARM_BUDGET_EXCEEDED ({gb_txt}): killed {', '.join(tripped)}"
                store.record_board_post(conn, swarm_id, author="system", kind="system", now=now, body=cb_msg)
                store.bump_revision(conn, swarm_id, now=now)
                conn.execute("COMMIT")
            workers, budget = store.list_workers(conn, swarm_id), store.check_swarm_budget(conn, swarm_id)
        fresh, stalled, failed = store.get_swarm(conn, swarm_id) or sw, [], []
        counts = store.counts_by_state([store.worker_projection(w) for w in workers])
        for w in workers:
            if w["state"] == "working":
                hb = w.get("last_heartbeat_at")
                silent = max(0.0, now - (float(hb) if hb is not None else float(w.get("started_at") or w.get("updated_at") or now)))
                if silent >= float(stall_sec):
                    stalled.append({
                        "worker_name": str(w["worker_name"]), "harness": str(w.get("harness") or "pi"), "model": str(w.get("model") or ""),
                        "silent_sec": round(silent, 1), "last_heartbeat_at": float(hb) if hb is not None else None, "last_line": w.get("last_line"),
                    })
            elif w["state"] == "failed":
                failed.append({"worker_name": str(w["worker_name"]), "error": w.get("error")})
        gb_pair = f"{budget['tokens_used']}/{budget['global_token_budget']}"
        alerts = [
            *([f"global token budget exceeded ({gb_pair}), killed {', '.join(tripped)}"] if tripped else []),
            *([f"global token budget exceeded ({gb_pair})"] if (not tripped and budget["exceeded"]) else []),
            *([f"global token budget at {int(round(budget['ratio'] * 100))}% ({gb_pair})"] if (not budget["exceeded"] and budget["warning"]) else []),
            *(["stalled worker(s): " + ", ".join(f"{x['worker_name']} ({x['silent_sec']:.0f}s)" for x in stalled)] if stalled else []),
            *(["failed worker(s): " + ", ".join(x["worker_name"] for x in failed)] if failed else []),
            *([f"reaped {reaped_cnt} dead supervisor(s)"] if reaped_cnt else []),
        ]
        b_row = conn.execute("SELECT COUNT(*) AS n FROM board_posts WHERE swarm_id=? AND kind!='system'", (swarm_id,)).fetchone()
        b_cnt = int(b_row["n"]) if b_row else 0
        return {
            "ok": True, "command": "swarm.health", "swarm_id": swarm_id, "status": fresh["status"],
            "ir_contract": str(fresh.get("ir_contract") or ""), "revision": int(fresh["revision"]), "counts": counts, "budget": budget,
            "board_chatter": {"non_system_posts": b_cnt, "workers": len(workers), "posts_per_worker": round(b_cnt / max(1, len(workers)), 2)},
            "circuit_breaker_tripped": bool(budget["exceeded"]), "tripped_workers": tripped, "reaped_count": int(reaped_cnt),
            "stalled_workers": stalled, "failed_workers": failed, "needs_user_alert": bool(alerts), "alert_summary": "; ".join(alerts),
        }


def swarm_board(swarm_id: str, *, after: int = 0, limit: int = 50, project_root: str | Path | None = None, db_path: str | Path | None = None) -> dict[str, Any]:
    with _open_db(_db_for(project_root, db_path)) as conn:
        if not (sw := store.get_swarm(conn, swarm_id)):
            return _err("NOT_FOUND", "swarm not found", swarm_id=swarm_id)
        posts = [store.board_projection(r) for r in store.list_board_posts(conn, swarm_id, after=after, limit=limit)]
        return {
            "ok": True, "command": "swarm.board", "swarm_id": swarm_id, "revision": int(sw["revision"]),
            "after": int(after), "next_cursor": (posts[-1]["id"] if posts else int(after)), "board": posts,
        }


def swarm_post(
    swarm_id: str, *, body: str, author: str = "coordinator", artifacts: list[str] | None = None,
    project_root: str | Path | None = None, db_path: str | Path | None = None,
    sync: bool = False, runner=None, verifier_fn=None, spawn_fn=None, pid_alive_fn=None,
) -> dict[str, Any]:
    if not (body_s := (body or "").strip()):
        return _err("INVALID_ARGUMENT", "body is required", swarm_id=swarm_id)
    mentions, arts = store.extract_mentions(body_s), [str(a).strip() for a in (artifacts or []) if str(a).strip()]
    dbp, launches, woken, queued_for_working, deferred_capacity = _db_for(project_root, db_path), [], [], [], []
    with _open_db(dbp) as conn:
        sw, b_err = _begin_active_swarm(conn, swarm_id, pid_alive_fn=pid_alive_fn, check_budget=False)
        if b_err or sw is None:
            return b_err or _err("NOT_FOUND", "swarm not found", swarm_id=swarm_id)
        active_cnt = sum(1 for r in store.list_workers(conn, swarm_id) if r["state"] in store.ACTIVE_STATES)
        slots, now, ws_root = max(0, int(sw["max_parallel"]) - active_cnt), time.time(), Path(sw["workspace_root"])
        post_id = store.record_board_post(conn, swarm_id, author=author or "coordinator", kind="status", body=body_s, mentions=mentions, artifact_paths=arts, now=now)
        gb_ok = not store.check_swarm_budget(conn, swarm_id)["exceeded"]
        for target in mentions:
            if not (w := store.get_worker(conn, swarm_id, target)):
                continue
            pend_j = json.dumps([*store._loads_json(w.get("pending_mentions"), []), f"[{author}] {body_s}"], ensure_ascii=False)
            t_budget, t_used = int(w.get("token_budget") or 0), int(w.get("tokens_used") or 0)
            budget_ok = gb_ok and not (t_budget > 0 and t_used >= t_budget)
            if w["state"] in store.RESUMABLE_STATES:
                if slots <= 0 or not budget_ok:
                    conn.execute("UPDATE workers SET pending_mentions=?, updated_at=? WHERE swarm_id=? AND worker_name=?", (pend_j, now, swarm_id, target))
                    deferred_capacity.append(target)
                    continue
                slots -= 1
                lid = store.new_launch_id()
                conn.execute(
                    "UPDATE workers SET state='waiting', cancel_requested=0, launch_id=?, resume_count=resume_count+1, "
                    "pending_mentions=?, updated_at=? WHERE swarm_id=? AND worker_name=?",
                    (lid, pend_j, now, swarm_id, target),
                )
                launches.append((target, lid, bool(int(w.get("write_enabled") or 0))))
                woken.append(target)
            elif w["state"] == "working":
                conn.execute("UPDATE workers SET pending_mentions=?, updated_at=? WHERE swarm_id=? AND worker_name=?", (pend_j, now, swarm_id, target))
                queued_for_working.append(target)
        rev = store.bump_revision(conn, swarm_id, now=now)
        conn.execute("COMMIT")
    launch_batch(dbp, swarm_id, launches, ws_root=ws_root, sync=sync, runner=runner, verifier_fn=verifier_fn, spawn_fn=spawn_fn)
    return {
        "ok": True, "command": "swarm.post", "swarm_id": swarm_id, "revision": rev, "post_id": post_id,
        "mentions": mentions, "woken": woken, "queued_for_working": queued_for_working, "deferred_capacity": deferred_capacity,
    }


def swarm_prune(
    swarm_id: str, *, worker: str, reason: str, evidence: str, do_not_retry: bool = True, cleanup: bool = False,
    project_root: str | Path | None = None, db_path: str | Path | None = None, kill_runner=None, pid_alive_fn=None,
) -> dict[str, Any]:
    r_s, e_s = (reason or "").strip(), (evidence or "").strip()
    if not r_s or not e_s:
        return _err("INVALID_ARGUMENT", "prune requires non-empty reason and evidence", swarm_id=swarm_id)
    with _open_db(_db_for(project_root, db_path)) as conn:
        if not (sw := store.get_swarm(conn, swarm_id)):
            return _err("NOT_FOUND", "swarm not found", swarm_id=swarm_id)
        conn.execute("BEGIN IMMEDIATE")
        if not (w := store.get_worker(conn, swarm_id, worker)):
            return _rb_err(conn, "NOT_FOUND", f"worker not found: {worker}", swarm_id=swarm_id, revision=sw["revision"])
        killed_pids: list[int] = []
        if w["state"] in store.ACTIVE_STATES:
            killed_pids, still_alive, _ = _stop_active_worker_pids(conn, swarm_id, worker, kill_runner=kill_runner, pid_alive_fn=pid_alive_fn)
            if still_alive:
                return _err("KILL_FAILED", f"failed to terminate active PID(s): {still_alive}", swarm_id=swarm_id, revision=sw["revision"])
        else:
            conn.execute("COMMIT")
        conn.execute("BEGIN IMMEDIATE")
        now, branch_key = time.time(), str(w.get("branch") or worker)
        conn.execute(
            "UPDATE workers SET state='pruned', pid=NULL, child_pid=NULL, cancel_requested=1, error=?, "
            "finished_at=COALESCE(finished_at, ?), updated_at=? WHERE swarm_id=? AND worker_name=?",
            (f"PRUNED: {r_s[:160]}", now, now, swarm_id, worker),
        )
        store.record_tombstone(conn, swarm_id, branch=branch_key, reason=r_s, evidence=e_s, do_not_retry=do_not_retry, created_by="coordinator", now=now)
        msg = f"Pruned {worker} (branch={branch_key}, do_not_retry={bool(do_not_retry)}): {r_s}"
        store.record_board_post(conn, swarm_id, worker_name=worker, author="coordinator", kind="system", body=msg, now=now)
        store.bump_revision(conn, swarm_id, now=now)
        conn.execute("COMMIT")
        arch = (
            store.archive_and_cleanup_workspace(
                worker_name=worker, mode=w["workspace_mode"], project_root=Path(sw["project_root"]),
                workspace_root=Path(sw["workspace_root"]), workdir=Path(w["workdir"]), finalize=False,
            ) if cleanup else None
        )
        return _snapshot(conn, sw, command="swarm.prune", extra={"pruned": worker, "killed_pids": killed_pids, "archive": arch})


def swarm_kill(
    swarm_id: str, *, worker: str, reason: str = "killed by coordinator",
    project_root: str | Path | None = None, db_path: str | Path | None = None, kill_runner=None, pid_alive_fn=None,
) -> dict[str, Any]:
    with _open_db(_db_for(project_root, db_path)) as conn:
        if not (sw := store.get_swarm(conn, swarm_id)):
            return _err("NOT_FOUND", "swarm not found", swarm_id=swarm_id)
        conn.execute("BEGIN IMMEDIATE")
        if not (w := store.get_worker(conn, swarm_id, worker)):
            return _rb_err(conn, "NOT_FOUND", f"worker not found: {worker}", swarm_id=swarm_id, revision=sw["revision"])
        if w["state"] not in store.ACTIVE_STATES:
            return _rb_err(conn, "CONFLICT", f"worker '{worker}' is not active (state={w['state']})", swarm_id=swarm_id, revision=sw["revision"])
        target_lid = w.get("launch_id")
        killed_pids, still_alive, matched = _stop_active_worker_pids(
            conn, swarm_id, worker, expected_launch_id=(target_lid or ""), kill_runner=kill_runner, pid_alive_fn=pid_alive_fn,
        )
        if not matched:
            return _err("CONFLICT", f"worker '{worker}' finished concurrently", swarm_id=swarm_id, revision=sw["revision"])
        if still_alive:
            return _err("KILL_FAILED", f"failed to terminate active PID(s): {still_alive}", swarm_id=swarm_id, revision=sw["revision"])
        conn.execute("BEGIN IMMEDIATE")
        now = time.time()
        cur = conn.execute(
            "UPDATE workers SET state='killed', pid=NULL, child_pid=NULL, error=?, finished_at=?, updated_at=? "
            "WHERE swarm_id=? AND worker_name=? AND state IN ('working','waiting') AND COALESCE(launch_id,'')=COALESCE(?,'')",
            ((reason or "CANCELLED")[:180], now, now, swarm_id, worker, target_lid),
        )
        if cur.rowcount == 0:
            conn.execute(
                "UPDATE workers SET cancel_requested=0, updated_at=? WHERE swarm_id=? AND worker_name=? "
                "AND state NOT IN ('working','waiting') AND COALESCE(launch_id,'')=COALESCE(?,'')",
                (now, swarm_id, worker, target_lid),
            )
            conn.execute("COMMIT")
            return _err("CONFLICT", f"worker '{worker}' transitioned concurrently", swarm_id=swarm_id, revision=sw["revision"])
        store.record_board_post(conn, swarm_id, worker_name=worker, author="coordinator", kind="system", body=f"Killed {worker}: {reason}", now=now)
        store.bump_revision(conn, swarm_id, now=now)
        conn.execute("COMMIT")
        return _snapshot(conn, sw, command="swarm.kill", extra={"killed": worker, "killed_pids": killed_pids})


def _collect_protected_hashes(wd: Path, proj_root: Path, explicit: Any) -> tuple[dict[str, str], list[str]]:
    from rds.kernel import fs as _fs  # noqa: PLC0415

    rels = [str(p).replace("\\", "/").strip() for p in (explicit or ()) if str(p).strip()]
    same = wd.resolve() == proj_root.resolve()
    for base in ((wd,) if same else (proj_root, wd)):
        if (base / "conftest.py").exists() or _fs.is_reparse_or_link(base / "conftest.py"):
            rels.append("conftest.py")
        if (tdir := base / "tests").is_dir() or _fs.is_reparse_or_link(tdir):
            if _fs.is_reparse_or_link(tdir):
                return {}, ["PROTECTED_FILE_TAMPERED:tests:symlink"]
            rels.extend(sorted(p.relative_to(base).as_posix() for p in tdir.rglob("*.py") if p.is_file() or _fs.is_reparse_or_link(p)))
    hashes, errs = {}, []
    for rel in dict.fromkeys(rels):
        wp, cur_p, bad_par = wd / rel, wd, False
        for part in Path(rel).parts[:-1]:
            cur_p = cur_p / part
            if _fs.is_reparse_or_link(cur_p):
                errs.append(f"PROTECTED_FILE_TAMPERED:{rel}:symlink_parent"); bad_par = True; break
        if bad_par: continue
        if _fs.is_reparse_or_link(wp): errs.append(f"PROTECTED_FILE_TAMPERED:{rel}:symlink"); continue
        if not wp.is_file(): errs.append(f"PROTECTED_FILE_TAMPERED:{rel}:missing"); continue
        wh = _fs.sha256_file(wp)
        if not same and (pp := proj_root / rel).is_file() and _fs.sha256_file(pp) != wh:
            errs.append(f"PROTECTED_FILE_TAMPERED:{rel}:diverged_from_root"); continue
        hashes[rel] = wh
    return hashes, errs


def swarm_verify(
    swarm_id: str, *, worker: str, cmd: str = "", protected_paths: list[str] | tuple[str, ...] = (),
    project_root: str | Path | None = None, db_path: str | Path | None = None, verifier_fn=None,
) -> dict[str, Any]:
    with _open_db(_db_for(project_root, db_path)) as conn:
        if not (sw := store.get_swarm(conn, swarm_id)):
            return _err("NOT_FOUND", "swarm not found", swarm_id=swarm_id)
        if not (w := store.get_worker(conn, swarm_id, worker)):
            return _err("NOT_FOUND", f"worker not found: {worker}", swarm_id=swarm_id, revision=sw["revision"])
        if not (eff_cmd := (cmd or w.get("verify_cmd") or sw.get("verify_cmd") or "").strip()):
            return _err("INVALID_ARGUMENT", "no verify command configured or supplied", swarm_id=swarm_id, revision=sw["revision"])
        wd, pr = Path(w["workdir"]), Path(sw["project_root"])
        prot = list(protected_paths or w.get("protected_paths") or sw.get("protected_paths") or ())
        pre_h, tamper = _collect_protected_hashes(wd, pr, prot)
        if tamper:
            ver = {"status": "failed", "returncode": 2, "metrics": {}, "stderr_tail": "; ".join(tamper)}
        else:
            ver = (verifier_fn or rt.run_verifier)(eff_cmd, wd, timeout_sec=min(int(sw["timeout_sec"]), 180))
            post_h, post_errs = _collect_protected_hashes(wd, pr, prot)
            tamper.extend(post_errs)
            for rel, old_h in pre_h.items():
                if post_h.get(rel) != old_h and f"PROTECTED_FILE_TAMPERED:{rel}" not in "; ".join(tamper):
                    tamper.append(f"PROTECTED_FILE_TAMPERED:{rel}:modified")
            for rel in sorted(set(post_h) - set(pre_h)):
                tamper.append(f"PROTECTED_FILE_TAMPERED:{rel}:added")
            if tamper:
                tail = (ver.get("stderr_tail") or "").strip()
                ver = {**ver, "status": "failed", "returncode": 2, "stderr_tail": ("; ".join(tamper) + (f"\n{tail}" if tail else ""))[:1600]}
        conn.execute("BEGIN IMMEDIATE")
        now, m_txt = time.time(), json.dumps(ver.get("metrics") or {}, ensure_ascii=False)
        conn.execute(
            "UPDATE workers SET verifier_status=?, verifier_returncode=?, verifier_metric_json=?, last_verifier_stderr=?, updated_at=? WHERE swarm_id=? AND worker_name=?",
            (ver["status"], ver.get("returncode"), m_txt, (ver.get("stderr_tail") or "")[:1600] or None, now, swarm_id, worker),
        )
        v_body = f"{worker} verifier={ver['status']} rc={ver.get('returncode')} metrics={m_txt}"
        store.record_board_post(conn, swarm_id, worker_name=worker, author="verifier", kind="verifier", body=v_body, now=now)
        store.bump_revision(conn, swarm_id, now=now)
        conn.execute("COMMIT")
        snap = _snapshot(conn, sw, command="swarm.verify", extra={"worker": worker, "verifier": ver})
        if ver["status"] != "passed":
            ec = "PROTECTED_FILE_TAMPERED" if tamper else "VERIFIER_FAILED"
            emsg = "; ".join(tamper) if tamper else f"verifier exited {ver.get('returncode')}"
            snap.update(ok=False, error_code=ec, error=emsg)
        return snap


def swarm_summary(swarm_id: str, *, project_root: str | Path | None = None, db_path: str | Path | None = None) -> dict[str, Any]:
    snap = swarm_status(swarm_id, project_root=project_root, db_path=db_path)
    if snap.get("ok"):
        winners = [w for w in snap["workers"] if w["state"] in store.RESUMABLE_STATES]
        snap.update(command="swarm.summary", winners=winners, pruned=[w for w in snap["workers"] if w["state"] == "pruned"])
    return snap


def swarm_model(swarm_id: str, *, model: str = "", project_root: str | Path | None = None, db_path: str | Path | None = None) -> dict[str, Any]:
    with _open_db(_db_for(project_root, db_path)) as conn:
        if not (sw := store.get_swarm(conn, swarm_id)):
            return _err("NOT_FOUND", "swarm not found", swarm_id=swarm_id)
        if m_s := (model or "").strip():
            conn.execute("BEGIN IMMEDIATE")
            now = time.time()
            conn.execute("UPDATE swarms SET default_model=?, updated_at=? WHERE swarm_id=?", (m_s, now, swarm_id))
            store.bump_revision(conn, swarm_id, now=now)
            conn.execute("COMMIT")
            sw = store.get_swarm(conn, swarm_id) or sw
        return {"ok": True, "command": "swarm.model", "swarm_id": swarm_id, "revision": int(sw["revision"]), "default_model": sw["default_model"]}


def swarm_finalize(swarm_id: str, *, cleanup: bool = False, project_root: str | Path | None = None, db_path: str | Path | None = None, pid_alive_fn=None) -> dict[str, Any]:
    with _open_db(_db_for(project_root, db_path)) as conn:
        if not (sw := store.get_swarm(conn, swarm_id)):
            return _err("NOT_FOUND", "swarm not found", swarm_id=swarm_id)
        conn.execute("BEGIN IMMEDIATE")
        store.reap_dead_workers(conn, swarm_id, pid_alive_fn=pid_alive_fn, in_tx=True)
        if active := [w["worker_name"] for w in store.list_workers(conn, swarm_id) if w["state"] in store.ACTIVE_STATES]:
            return _rb_err(conn, "CONFLICT", f"cannot finalize while active workers exist: {', '.join(active)}", swarm_id=swarm_id, revision=sw["revision"])
        now = time.time()
        conn.execute("UPDATE swarms SET status='finalized', updated_at=? WHERE swarm_id=?", (now, swarm_id))
        store.record_board_post(conn, swarm_id, author="coordinator", kind="system", body=f"Finalized swarm (cleanup={bool(cleanup)})", now=now)
        store.bump_revision(conn, swarm_id, now=now)
        conn.execute("COMMIT")
        archives, seen_dirs = [], set()
        if cleanup:
            for w in store.list_workers(conn, swarm_id):
                if (wd := str(w["workdir"])) not in seen_dirs:
                    seen_dirs.add(wd)
                    if arch := store.archive_and_cleanup_workspace(
                        worker_name=w["worker_name"], mode=w["workspace_mode"], project_root=Path(sw["project_root"]),
                        workspace_root=Path(sw["workspace_root"]), workdir=Path(wd), finalize=True,
                    ):
                        archives.append(arch)
        return _snapshot(conn, sw, command="swarm.finalize", extra={"archives": archives})


install_pi = store.install_pi


def __getattr__(name: str) -> Any:
    if name == "main":
        import importlib

        fn = importlib.import_module("rds.compute.swarm_iface").main
        globals()["main"] = fn
        return fn
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
