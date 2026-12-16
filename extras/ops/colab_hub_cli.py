"""CLI, job runner, daemon, cancel, release, submit, and warm handlers for colab_hub.py."""

from __future__ import annotations

import types

_EXPORTED = (
    "_check_repeat_crash_breaker", "_reap_vanished_hub_sessions", "_record_copack_overlap", "_dependency_state",
    "_summary", "_run_job", "_finalize_remote_watcher", "_run_local_job",
    "_resolve_vault", "_status", "_attach", "_daemon_alive", "_daemon",
    "_kill_remote_job_pg", "_cancel", "_release", "_submit", "_warm", "main",
)


def bind_hub(hub_ns: dict) -> None:
    """Bind CLI & runner functions directly to colab_hub's live global namespace."""
    for name in _EXPORTED:
        fn = globals()[name]
        bound = types.FunctionType(fn.__code__, hub_ns, fn.__name__, fn.__defaults__, fn.__closure__)
        bound.__kwdefaults__ = fn.__kwdefaults__
        bound.__doc__ = fn.__doc__
        hub_ns[name] = bound


def _check_repeat_crash_breaker(hub_dir: Path, repo: Path, script: str, script_args: str, script_sha256: str):
    if not script_sha256 or not (hub_dir / "hub.db").is_file(): return False, "", 0
    with _db(hub_dir) as db:
        rows = db.execute(
            """SELECT status, script_sha256, last_note FROM jobs WHERE repo_root=? AND script=? AND script_args=?
               AND status IN ('done', 'failed', 'salvaged') ORDER BY COALESCE(finished_at, created_at) DESC, rowid DESC LIMIT 2""",
            (str(repo), script, script_args),
        ).fetchall()
    if len(rows) < 2 or any(r["status"] != "failed" or r["script_sha256"] != script_sha256 for r in rows): return False, "", 0
    sigs = [_root_error_signature(r["last_note"]) for r in rows]
    return (True, sigs[0], len(rows)) if (sigs[0] and sigs[0] == sigs[1]) else (False, "", 0)


def _reap_vanished_hub_sessions(db, pool, *, now_ts=None, skip_sessions=None):
    """Deregister vanished hub_* / hub-owned zombie sessions still occupying colab-pool slots."""
    if not _pool_inspection_complete(pool):
        return False
    raw_vanished = pool.get("vanished") or []
    if isinstance(raw_vanished, dict):
        items = []
        for k, v in raw_vanished.items():
            if isinstance(v, list):
                items.extend(v)
            elif isinstance(v, dict):
                items.append(v if (v.get("name") or v.get("session")) else dict(v, name=k))
            elif isinstance(k, str):
                items.append(k)
        raw_vanished = items
    if not raw_vanished:
        return False
    now_ts = time.time() if now_ts is None else now_ts
    skip = set(skip_sessions or ())
    sess_meta = {
        str(s.get("name") or s.get("session") or "").strip(): s
        for s in (pool.get("sessions") or []) if isinstance(s, dict)
    }
    known_accounts: dict[str, str] = {}
    for r in db.execute(
        "SELECT session, account FROM jobs WHERE session IS NOT NULL AND allocated_gpu != 'LOCAL' "
        "UNION SELECT session, account FROM leases"
    ).fetchall():
        if r[0]:
            known_accounts[r[0]] = str(r[1] or "").strip()
    lease_created = {
        r[0]: str(r[1] or "").strip()
        for r in db.execute("SELECT session, created_at FROM leases").fetchall() if r[0]
    }
    reaped = False
    for item in raw_vanished:
        name = str(item.get("name") or item.get("session") or "").strip() if isinstance(item, dict) else str(item or "").strip()
        if not name or name in skip or (not name.startswith("hub_") and name not in known_accounts):
            continue
        meta = item if isinstance(item, dict) else (sess_meta.get(name) or {})
        smeta = sess_meta.get(name) or {}
        account = str(meta.get("account") or smeta.get("account") or known_accounts.get(name) or "").strip() or None
        if not _pool_inspection_complete(pool, account):
            continue
        created = str(
            meta.get("created_at") or meta.get("created") or smeta.get("created_at") or smeta.get("created")
            or lease_created.get(name) or ""
        ).strip()
        age = _timestamp_age_sec(created, now_ts=now_ts) if created else None
        if age is not None and age < ORPHAN_GRACE_SEC:
            continue
        other_running = bool(db.execute("SELECT 1 FROM jobs WHERE session=? AND status='running'", (name,)).fetchone())
        if guard_session_stop_or_retire(other_running=other_running):
            if _stop_session(name):
                with db:
                    db.execute("DELETE FROM leases WHERE session=?", (name,))
                reaped = True
                skip.add(name)
    return reaped


def _record_copack_overlap(db, session, new_job_id):
    if not session:
        return
    sib_rows = db.execute(
        "SELECT id, copacked_siblings FROM jobs WHERE session=? AND status='running' AND id != ?",
        (session, new_job_id),
    ).fetchall()
    if not sib_rows:
        return
    new_cur = db.execute("SELECT copacked_siblings FROM jobs WHERE id=?", (new_job_id,)).fetchone()
    own_sibs = set(json.loads((new_cur["copacked_siblings"] if new_cur else "[]") or "[]"))
    for row in sib_rows:
        sid = row["id"]
        own_sibs.add(sid)
        their_sibs = set(json.loads(row["copacked_siblings"] or "[]"))
        if new_job_id not in their_sibs:
            their_sibs.add(new_job_id)
            db.execute("UPDATE jobs SET copacked_siblings=? WHERE id=?", (json.dumps(sorted(their_sibs)), sid))
    db.execute("UPDATE jobs SET copacked_siblings=? WHERE id=?", (json.dumps(sorted(own_sibs)), new_job_id))


def _dependency_state(db, job):
    deps = parse_depends_on(job["depends_on"] if "depends_on" in job.keys() else "")
    if not deps:
        return "ready", ""
    for mode, dep_id in deps:
        row = db.execute("SELECT status FROM jobs WHERE id=?", (dep_id,)).fetchone()
        if row is None:
            return "blocked", f"dependency {dep_id} not found"
        st = row["status"]
        if st in {"queued", "running"}:
            return "wait", f"waiting on {dep_id} ({st})"
        if mode == "ok" and st != "done":
            return "blocked", f"dependency {dep_id} {st}"
    return "ready", ""


def _summary(db, pool, vault, *, running=None, total=0, render_dashboard=True):
    jobs = [dict(j) for j in db.execute(
        """SELECT * FROM jobs ORDER BY CASE status WHEN 'running' THEN 0 WHEN 'queued' THEN 1 ELSE 2 END,
           CASE WHEN status='queued' THEN priority END DESC,
           CASE WHEN status='queued' THEN created_at END, finished_at DESC, rowid""")]
    counts = Counter(j["status"] for j in jobs)
    if running is None:
        running = _vm_counts(db)
    active = max(total, _total_vms(pool, running))
    active_jobs = Counter(j["session"] for j in jobs if j["status"] == "running")
    leases = [dict(row, active_jobs=active_jobs[row["session"]])
              for row in db.execute("SELECT * FROM leases ORDER BY account, session")]
    cooldowns = active_cooldowns(db)
    unmanaged = _unmanaged_vms(pool, jobs, leases)
    orphans = [dict(o) for o in (pool.get("orphans") or []) if isinstance(o, dict)]
    state = dict(pool=pool, jobs=jobs, queued=counts["queued"], running=counts["running"],
                 active=active, leases=leases, cooldowns=cooldowns, unmanaged_vms=unmanaged, orphans=orphans)
    if vault:
        render_board(vault, state, running, render_dashboard=render_dashboard)
    return state


def _run_job(hub_dir, vault, job_id, *, reattach=False):
    my_pid = os.getpid()
    with _db(hub_dir) as db:
        cur_row = db.execute("SELECT status, runner_pid FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not cur_row or not guard_watcher_cas(
            status_is_running=(cur_row["status"] == "running"),
            current_pid_is_null=(cur_row["runner_pid"] is None),
            current_pid_eq_actor=(cur_row["runner_pid"] == my_pid),
            is_initial_claim=True,
        ):
            return 0
        if reattach:
            claimed = db.execute(
                """UPDATE jobs SET runner_pid=?, reattach_pending=0,
                          last_note=CASE
                              WHEN last_note LIKE '%awaiting reattach%'
                                OR last_note LIKE '%awaiting remote probe%'
                                OR last_note LIKE '%awaiting artifact recovery%'
                                OR last_note LIKE 'local watcher lost%'
                              THEN 'reattached; watching remote session'
                              ELSE last_note
                          END
                   WHERE id=? AND status='running' AND (runner_pid IS NULL OR runner_pid=?)""",
                (my_pid, job_id, my_pid),
            ).rowcount
        else:
            claimed = db.execute(
                """UPDATE jobs SET runner_pid=?, reattach_pending=0 WHERE id=? AND status='running'
                   AND (runner_pid IS NULL OR runner_pid=?)""",
                (my_pid, job_id, my_pid),
            ).rowcount
        if not claimed:
            return 0
        job = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        leased = _keep_gpu(job, job["allocated_gpu"]) or bool(
            db.execute("SELECT 1 FROM leases WHERE session=?", (job["session"],)).fetchone())
        remote_dir = job["remote_dir"] or (f"/content/{job['session']}/jobs/{job_id}" if leased else f"/content/{job['session']}")
        if job["remote_dir"] != remote_dir:
            db.execute("UPDATE jobs SET remote_dir=? WHERE id=? AND runner_pid=?", (remote_dir, job_id, my_pid))
        has_dep = _has_queued_dependent(db, job_id)
        parent_dep = _done_dependency(db, job)
        cleanup_parent_handoff = (
            parent_dep is not None
            and not _has_queued_dependent(db, parent_dep["id"], exclude_job_id=job_id)
        )
    if not reattach:
        drift_err = _check_launch_input_drift(job)
        if drift_err:
            release_ephemeral_now = False
            stop_nonleased = False
            with _db(hub_dir) as db:
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    final_status = _finish(db, job, 2, 0, drift_err, owner_pid=my_pid)
                    if final_status is not None and job["allocated_gpu"] != "LOCAL" and job["session"]:
                        other_running = bool(
                            db.execute("SELECT 1 FROM jobs WHERE session=? AND status='running'", (job["session"],)).fetchone()
                        )
                        lease_row = db.execute("SELECT gpu, ephemeral FROM leases WHERE session=?", (job["session"],)).fetchone() if leased else None
                        act = decide_run_job_session_action(
                            leased=bool(leased),
                            rc=2,
                            has_session=bool(job["session"]),
                            is_ephemeral=bool(lease_row and lease_row["ephemeral"]),
                            in_retain_tiers=bool(lease_row and lease_row["gpu"] in RETAIN_TIERS),
                            has_chain_dep=_has_pending_chain_dependent(db, job["session"]) if leased else False,
                            other_running=other_running,
                        )
                        if act["retire_ephemeral"] or act["retire_fatal"]:
                            db.execute("UPDATE leases SET idle_since=? WHERE session=?", (RETIRING_LEASE, job["session"]))
                            release_ephemeral_now = bool(act["retire_ephemeral"])
                        elif act["mark_idle"]:
                            _mark_lease_idle(db, job["session"])
                        elif act["stop_nonleased"]:
                            stop_nonleased = True
            if final_status is None:
                return 2
            if stop_nonleased:
                _stop_session(job["session"])
            elif release_ephemeral_now:
                with _db(hub_dir) as db:
                    _retire_lease(db, job["session"])
            _notify_completion(dict(job), final_status, 2, drift_err)
            return 2
    if job["allocated_gpu"] == "LOCAL":
        return _run_local_job(hub_dir, vault, job, parent_dep=parent_dep)
    handoff_dir = f"/content/{job['session']}/handoff/{job_id}" if (leased and has_dep) else ""
    same_session_dep = (
        parent_dep is not None
        and leased
        and parent_dep["allocated_gpu"] != "LOCAL"
        and parent_dep["session"] == job["session"]
    )
    train_out_remote = f"/content/{job['session']}/handoff/{parent_dep['id']}" if same_session_dep else ""
    cleanup_handoff = train_out_remote if (same_session_dep and cleanup_parent_handoff) else ""
    args = _build_colab_runner_args(
        job, reattach=reattach, leased=leased, remote_dir=remote_dir, handoff_dir=handoff_dir,
        train_out_remote=train_out_remote, cleanup_handoff=cleanup_handoff,
        parent_dep=parent_dep, same_session_dep=same_session_dep,
        runner_script=HERE / "colab_runner.sh",
    )
    log = hub_dir / "logs" / f"{job_id}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    launch_err = False
    with log.open("ab") as stream:
        try:
            proc = subprocess.Popen(_bash("exec " + shlex.join(args)), stdin=subprocess.DEVNULL,
                                    stdout=stream, stderr=subprocess.STDOUT, **_WIN_KW)
            previous = signal.signal(signal.SIGTERM, lambda *_: proc.terminate()) if os.name != "nt" else None
            try:
                rc = proc.wait()
            finally:
                if previous is not None:
                    signal.signal(signal.SIGTERM, previous)
        except OSError as exc:
            rc, note, launch_err = 1, f"cannot launch Colab runner: {exc}", True
            stream.write((note + "\n").encode("utf-8"))
    if not launch_err:
        note = _extract_error_from_log(log, rc, prefix="runner")
    return _finalize_remote_watcher(hub_dir, vault, job, my_pid, rc, note, leased=leased)


def _finalize_remote_watcher(hub_dir, vault, job, my_pid, rc, note, *, leased):
    job_id = job["id"]
    if is_unacked_detach_rc(rc):
        # Local signal/server restart, poll loss, or unacknowledged archive download detached watcher;
        # keep remote VM and artifacts alive for auto-reattach / recovery retry.
        if rc == RECOVERY_DETACH_CODE:
            detach_note = f"final download & salvage failed ({rc}); awaiting artifact recovery"
        elif rc == POLL_DETACH_CODE:
            detach_note = f"detached after persistent poll loss ({rc}); awaiting reattach"
        else:
            detach_note = f"detached by local signal ({rc}); awaiting reattach"
        with _db(hub_dir) as db:
            with db:
                db.execute("BEGIN IMMEDIATE")
                cur_row = db.execute("SELECT status, runner_pid FROM jobs WHERE id=?", (job_id,)).fetchone()
                if cur_row:
                    observed_pid = cur_row["runner_pid"]
                    if guard_watcher_cas(
                        status_is_running=(cur_row["status"] == "running"),
                        current_pid_is_null=(observed_pid is None),
                        current_pid_eq_actor=(observed_pid == my_pid),
                        is_initial_claim=False,
                    ):
                        db.execute(
                            "UPDATE jobs SET runner_pid=NULL, reattach_pending=1, last_note=? "
                            "WHERE id=? AND status='running' AND runner_pid IS ?",
                            (detach_note, job_id, observed_pid),
                        )
        return rc
    prelaunch_fails = int(job["prelaunch_failures"] or 0) if "prelaunch_failures" in job.keys() else 0
    if rc == PRELAUNCH_RETRY_CODE and prelaunch_fails < MAX_PRELAUNCH_RETRIES:
        requeue_note = f"prelaunch transport/start failed ({rc}); auto-requeued ({prelaunch_fails + 1}/{MAX_PRELAUNCH_RETRIES}): {note}"[:240]
        stop_broken = False
        with _db(hub_dir) as db:
            with db:
                db.execute("BEGIN IMMEDIATE")
                cur_row = db.execute("SELECT status, runner_pid FROM jobs WHERE id=?", (job_id,)).fetchone()
                if cur_row and guard_watcher_cas(
                    status_is_running=(cur_row["status"] == "running"),
                    current_pid_is_null=(cur_row["runner_pid"] is None),
                    current_pid_eq_actor=(cur_row["runner_pid"] == my_pid),
                    is_initial_claim=False,
                ):
                    changed = db.execute(
                        "UPDATE jobs SET status='queued', session=NULL, account=NULL, allocated_gpu=NULL, "
                        "runner_pid=NULL, reattach_pending=0, started_at=NULL, prelaunch_failures=prelaunch_failures+1, last_note=? "
                        "WHERE id=? AND status='running' AND runner_pid IS ?",
                        (requeue_note, job_id, cur_row["runner_pid"]),
                    ).rowcount
                    if changed and job["session"] and job["allocated_gpu"] != "LOCAL":
                        other_running = bool(
                            db.execute("SELECT 1 FROM jobs WHERE session=? AND status='running'", (job["session"],)).fetchone()
                        )
                        if guard_session_stop_or_retire(other_running=other_running):
                            if leased:
                                db.execute("UPDATE leases SET idle_since=? WHERE session=?", (RETIRING_LEASE, job["session"]))
                            else:
                                stop_broken = True
        if stop_broken:
            _stop_session(job["session"])
        return rc
    with _db(hub_dir) as db:
        cur_owner = db.execute("SELECT runner_pid, status FROM jobs WHERE id=?", (job_id,)).fetchone()
    if not cur_owner or not guard_watcher_cas(
        status_is_running=(cur_owner["status"] == "running"),
        current_pid_is_null=(cur_owner["runner_pid"] is None),
        current_pid_eq_actor=(cur_owner["runner_pid"] == my_pid),
        is_initial_claim=False,
    ):
        return rc
    release_ephemeral_now = False
    stop_nonleased = False
    with _db(hub_dir) as db:
        with db:
            db.execute("BEGIN IMMEDIATE")
            final_status = _finish(db, job, rc, _salvaged(job), note, owner_pid=my_pid)
            if final_status is not None:
                other_running = bool(
                    db.execute("SELECT 1 FROM jobs WHERE session=? AND status='running'", (job["session"],)).fetchone()
                ) if job["session"] else False
                lease_row = (
                    db.execute("SELECT gpu, ephemeral FROM leases WHERE session=?", (job["session"],)).fetchone()
                    if (leased and job["session"])
                    else None
                )
                act = decide_run_job_session_action(
                    leased=bool(leased),
                    rc=rc,
                    has_session=bool(job["session"]),
                    is_ephemeral=bool(lease_row and lease_row["ephemeral"]),
                    in_retain_tiers=bool(lease_row and lease_row["gpu"] in RETAIN_TIERS),
                    has_chain_dep=(_has_pending_chain_dependent(db, job["session"]) if (leased and job["session"]) else False),
                    other_running=other_running,
                )
                if act["retire_fatal"]:
                    db.execute("UPDATE leases SET idle_since=? WHERE session=?", (RETIRING_LEASE, job["session"]))
                elif act["retire_ephemeral"]:
                    db.execute("UPDATE leases SET idle_since=? WHERE session=?", (RETIRING_LEASE, job["session"]))
                    release_ephemeral_now = True
                elif act["mark_idle"]:
                    _mark_lease_idle(db, job["session"])
                elif act["stop_nonleased"]:
                    stop_nonleased = True
        if final_status == "done":
            _write_job_provenance(db, job_id)
    if final_status is None:
        return rc
    if stop_nonleased:
        _stop_session(job["session"])  # Release non-leased VMs when the runner aborts and no sibling is running.
    elif release_ephemeral_now:
        with _db(hub_dir) as db:
            _retire_lease(db, job["session"])
    _notify_completion(dict(job), final_status, rc, note)
    try:
        dispatch_tick(hub_dir, vault=vault, force_refresh=True)
    except HUB_ERRORS as exc:
        print(f"Colab backfill failed: {exc}", file=sys.stderr)
    return rc


def _run_local_job(hub_dir, vault, job, *, parent_dep=None):
    rc, note = _exec_local_process(job, hub_dir / "logs" / f"{job['id']}.log", parent_dep=parent_dep)
    with _db(hub_dir) as db:
        with db:
            db.execute("BEGIN IMMEDIATE")
            final_status = _finish(db, job, rc, 0, note, owner_pid=os.getpid())
        if final_status == "done":
            _write_job_provenance(db, job["id"])
    if final_status is None:
        return rc
    _notify_completion(dict(job), final_status, rc, note)
    try:
        dispatch_tick(hub_dir, vault=vault)
    except HUB_ERRORS as exc:
        print(f"Local hub backfill failed: {exc}", file=sys.stderr)
    return rc


def _resolve_vault(vault):
    raw = vault or rds_profile.profile_str("vault", "")
    return Path(raw).expanduser().resolve() if raw else None


def _status(hub_dir, vault, *, refresh=False, render_dashboard=True):
    # Strictly read-only: never call _reconcile() or mutate runner_pid/last_note during status queries.
    with _db(hub_dir) as db:
        pool = fetch_pool_state(hub_dir, force_live_usage=True) if refresh else fetch_pool_state(hub_dir)
        return _summary(db, pool, vault, render_dashboard=render_dashboard) | ({"colab_proxy": p} if (p := _colab_proxy_tag()) else {})


def _attach(args, hub_dir, vault):
    return _attach_impl(args, hub_dir, vault, valid_gpus=(GPUS - {"LOCAL"}), spawn_fn=_spawn, now_fn=_now)


def _daemon_alive(pid_file):
    try:
        return _pid_alive(int(pid_file.read_text(encoding="ascii")))
    except FileNotFoundError:
        return False
    except ValueError as exc:
        print(f"Invalid daemon PID file: {exc}", file=sys.stderr)
        return False


def _daemon(hub_dir, vault, tick_sec, idle_exit):
    if tick_sec <= 0 or idle_exit < 0:
        raise ValueError("--tick-sec must be positive and --idle-exit nonnegative")
    hub_dir.mkdir(parents=True, exist_ok=True)
    pid_file = hub_dir / "daemon.pid"
    boot_mtimes = _daemon_watch_mtimes()
    reload_needed = False
    with _lock(hub_dir / "daemon.lock") as acquired:
        if not acquired or _daemon_alive(pid_file):
            return 0
        _write_atomic(pid_file, str(os.getpid()))
        idle_since = None
        try:
            while True:
                try:
                    state = dispatch_tick(hub_dir, vault=vault)
                    now = time.monotonic()
                    if state["queued"] or state["running"] or state["leases"]:
                        idle_since = None
                    else:
                        idle_since = now if idle_since is None else idle_since
                        if now - idle_since >= idle_exit:
                            return 0
                except HUB_ERRORS as exc:
                    print(f"Colab hub tick failed: {exc}", file=sys.stderr)
                    idle_since = None
                if _daemon_watch_mtimes() != boot_mtimes:
                    reload_needed = True
                    break
                sleep_or_wake(hub_dir, tick_sec)
        finally:
            pid_file.unlink(missing_ok=True)
    if reload_needed:
        _spawn(hub_dir, vault, "daemon", "--tick-sec", str(tick_sec), "--idle-exit", str(idle_exit))
    return 0


def _kill_remote_job_pg(session, remote_dir):
    """Terminate only one co-packed job's remote worker process group without stopping the shared VM."""
    if not session or not remote_dir:
        return False
    kill_py = (
        "import os, signal\n"
        "from pathlib import Path\n"
        f"p = Path({remote_dir!r}) / 'worker.pid'\n"
        "if p.is_file():\n"
        "    pid = int(p.read_text(encoding='utf-8').strip())\n"
        "    if pid > 1:\n"
        "        try:\n"
        "            os.killpg(pid, signal.SIGKILL)\n"
        "        except ProcessLookupError:\n"
        "            pass\n"
    )
    try:
        res = _remote_python(session, kill_py)
        return res.returncode == 0 or _session_missing(res)
    except (OSError, subprocess.TimeoutExpired):
        return False


def _cancel(hub_dir, vault, job_id):
    kill_remote: tuple[str, str] | None = None
    retire_session = ""
    stop_session = ""
    with _db(hub_dir) as db, _lock(hub_dir / "dispatch.lock", wait=True):
        db.execute("BEGIN IMMEDIATE")
        job = db.execute(
            "SELECT status, runner_pid, reattach_pending, session, remote_dir, allocated_gpu FROM jobs WHERE id=?",
            (job_id,),
        ).fetchone()
        if not job or job["status"] not in {"queued", "running"}:
            raise ValueError(f"job is not queued or running: {job_id}")
        leased = bool(job["session"] and db.execute("SELECT 1 FROM leases WHERE session=?", (job["session"],)).fetchone())
        other_running = (
            db.execute(
                "SELECT count(*) FROM jobs WHERE session=? AND status='running' AND id != ?",
                (job["session"], job_id),
            ).fetchone()[0]
            if job["session"] else 0
        )
        alive = _pid_alive(job["runner_pid"])
        if alive:
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(job["runner_pid"]), "/T", "/F"], check=True, **_WIN_KW)
            else:
                os.kill(job["runner_pid"], signal.SIGTERM)
        act = decide_cancel_session_action(
            leased=leased,
            job_was_running=(job["status"] == "running"),
            is_local=(job["allocated_gpu"] == "LOCAL"),
            alive=alive,
            is_windows=(os.name == "nt"),
            had_watcher_or_reattach=bool(job["runner_pid"] or job["reattach_pending"]),
            other_running=bool(other_running),
        )
        if act["defer_signal"]:
            db.execute("UPDATE jobs SET last_note=? WHERE id=?", (CANCEL_REQUESTED, job_id))
        elif act["kill_remote_pg"]:
            kill_remote = (job["session"], job["remote_dir"] or "")
            db.execute("UPDATE jobs SET runner_pid=NULL, reattach_pending=0, last_note='cancelling remote process...' WHERE id=?", (job_id,))
            db.commit()
        else:
            db.execute(
                "UPDATE jobs SET status='cancelled', runner_pid=NULL, reattach_pending=0, finished_at=?, last_note='cancelled by user' WHERE id=?",
                (_now(), job_id),
            )
            if job["allocated_gpu"] == "LOCAL":
                _release_local_pool_if_idle(db, "LOCAL", hub_dir=hub_dir)
            if act["mark_idle"]:
                _mark_lease_idle(db, job["session"])
            elif act["retire_lease"]:
                db.execute("UPDATE leases SET idle_since=? WHERE session=?", (RETIRING_LEASE, job["session"]))
                retire_session = job["session"]
            elif act["stop_nonleased"]:
                stop_session = job["session"] or ""
            db.commit()
    if kill_remote:
        killed_ok = _kill_remote_job_pg(*kill_remote)
        with _db(hub_dir) as db, _lock(hub_dir / "dispatch.lock", wait=True):
            if killed_ok:
                db.execute(
                    "UPDATE jobs SET status='cancelled', finished_at=?, last_note='cancelled by user' WHERE id=?",
                    (_now(), job_id),
                )
                still_running = bool(
                    db.execute("SELECT 1 FROM jobs WHERE session=? AND status='running'", (kill_remote[0],)).fetchone()
                )
                if not still_running:
                    _mark_lease_idle(db, kill_remote[0])
            else:
                db.execute(
                    "UPDATE jobs SET reattach_pending=1, last_note='cancel_failed: remote process group could not be verified terminated' WHERE id=?",
                    (job_id,),
                )
            db.commit()
        if not killed_ok:
            if vault:
                _status(hub_dir, vault)
            return 1
    elif retire_session:
        with _db(hub_dir) as db:
            _retire_lease(db, retire_session)
    elif stop_session:
        _stop_session(stop_session)
    if vault:
        _status(hub_dir, vault)
    return 0


def _release(hub_dir, vault, session, *, force):
    with _db(hub_dir) as db, _lock(hub_dir / "dispatch.lock") as acquired:
        if not acquired:
            raise RuntimeError("Colab dispatch is busy; retry release")
        _reconcile(db)
        active = _active_by_session(db)
        leases = db.execute("SELECT session FROM leases WHERE ? IS NULL OR session=? ORDER BY session",
                            (session, session)).fetchall()
        if session is not None and not leases:
            raise ValueError(f"unknown lease: {session}")
        rc = 0
        for (name,) in leases:
            has_running = bool(
                active.get(name)
                or db.execute("SELECT 1 FROM jobs WHERE session=? AND status='running'", (name,)).fetchone()
            )
            if not guard_session_stop_or_retire(other_running=has_running, force=force):
                print(f"Lease {name} has running jobs; use --force to release it", file=sys.stderr)
                rc = 1
            elif _stop_session(name):
                with db:
                    db.execute("DELETE FROM leases WHERE session=?", (name,))
                    if force:
                        db.execute("""UPDATE jobs SET status='failed', runner_pid=NULL, reattach_pending=0,
                                                     finished_at=?, last_note=?
                                      WHERE session=? AND status='running'""",
                                   (_now(), "lease forcibly released", name))
                print(f"Released {name}")
            else:
                rc = 1
    if vault:
        _status(hub_dir, vault, refresh=True)
    return rc


def _submit(args, hub_dir, vault):
    repo = args.repo_root.expanduser().resolve()
    raw_script = args.script
    if ".." in raw_script.parts:
        raise ValueError("--script must be relative to --repo-root")
    if raw_script.is_absolute() or raw_script.anchor:
        resolved_script = raw_script.expanduser().resolve()
        if not resolved_script.is_relative_to(repo):
            raise ValueError("--script must be relative to --repo-root")
        script = resolved_script.relative_to(repo).as_posix()
    else:
        script = raw_script.as_posix()
    script_path = (repo / script).resolve()
    if not script_path.is_file():
        print(f"script not found: {script_path}", file=sys.stderr)
        return 2
    eval_script = ""
    eval_sha256 = ""
    if getattr(args, "then_eval", None) is not None:
        raw_eval = args.then_eval
        if ".." in raw_eval.parts:
            raise ValueError("--then-eval must be relative to --repo-root")
        if raw_eval.is_absolute() or raw_eval.anchor:
            resolved_eval = raw_eval.expanduser().resolve()
            if not resolved_eval.is_relative_to(repo):
                raise ValueError("--then-eval must be relative to --repo-root")
            eval_script = resolved_eval.relative_to(repo).as_posix()
        else:
            eval_script = raw_eval.as_posix()
        eval_path = (repo / eval_script).resolve()
        if not eval_path.is_file():
            print(f"--then-eval script not found: {eval_path}", file=sys.stderr)
            return 2
        eval_sha256 = hashlib.sha256(eval_path.read_bytes()).hexdigest()
    pack = args.pack or script
    if os.name == "nt":
        pack, args.data_files = pack.replace("\\", "/"), args.data_files.replace("\\", "/")
    if getattr(args, "cpu", False):
        if args.gpus is None:
            tiers = ["CPU_HIGHMEM", "CPU"]
        else:
            tiers = [tier.strip().upper() for tier in args.gpus.split(",") if tier.strip()]
            if not tiers or any(t not in (CPU_TIERS | {"LOCAL"}) for t in tiers):
                raise ValueError("cannot combine --cpu with GPU tiers in --gpus")
    else:
        tiers = [tier.strip().upper() for tier in (args.gpus or "L4,T4").split(",") if tier.strip()]
    args.gpus = ",".join(tiers)
    max_pack_mb = float(getattr(args, "max_pack_mb", DEFAULT_MAX_PACK_MB))
    if not tiers or any(tier not in GPUS for tier in tiers) or args.timeout < 0 or max_pack_mb < 0:
        raise ValueError("invalid --gpus, --timeout, or --max-pack-mb")
    raw_plan = getattr(args, "table_plan", None)
    if getattr(args, "stage", "explore") == "stage2" or raw_plan is not None:
        plan_path = None
        if raw_plan is not None:
            plan_path = raw_plan.expanduser().resolve() if raw_plan.is_absolute() else (repo / raw_plan).resolve()
        checker = runpy.run_path(str(ops_common.GATE_SCRIPTS / "data_shortcut_probe.py"))["check_stage2_table_plan"]
        rep = checker(plan_path, stage="stage2", repo_root=repo)
        if not rep["ok"]:
            print(f"stage2 table-plan gate failed ({', '.join(rep['missing'])}): {rep['action']}", file=sys.stderr)
            return 2
    script_sha256 = hashlib.sha256(script_path.read_bytes()).hexdigest()
    if not getattr(args, "force", False):
        tripped, root_err, count = _check_repeat_crash_breaker(hub_dir, repo, script, args.script_args, script_sha256)
        if tripped:
            print(
                f"repeat-crash circuit breaker: {script} ({args.script_args or 'no args'}) failed {count}x "
                f"consecutively with identical sha256={script_sha256[:12]} and root error: {root_err}\n"
                f"Fix the script/args or pass --force to override.",
                file=sys.stderr,
            )
            return 2
    extra_pack_serialized = _serialize_extra_pack(args.extra_pack, repo)
    if any(tier != "LOCAL" for tier in tiers) and max_pack_mb > 0:
        pack_bytes, top_items = _estimate_pack_bytes(repo, pack, extra_pack_serialized, args.data_files)
        limit_bytes = int(max_pack_mb * 1024 * 1024)
        if pack_bytes > limit_bytes:
            top_hint = ", ".join(f"{name} ({sz / (1024 * 1024):.1f} MB)" for sz, name in top_items)
            print(
                f"bundle size {pack_bytes / (1024 * 1024):.1f} MB exceeds --max-pack-mb {max_pack_mb:g} MB"
                + (f" (largest: {top_hint})" if top_hint else "")
                + "; move large data/checkpoints out of --pack/--extra-pack or pass --max-pack-mb <MB> to override",
                file=sys.stderr,
            )
            return 2
    smoke_res = None
    if args.smoke:
        try:
            smoke_res = _run_preflight_smoke(
                script, repo, pack, extra_pack_serialized, args.data_files,
                shlex.split(args.smoke_args), expect_ckpt=args.expect_ckpt, expect_json=args.expect_json,
            )
        except (OSError, RuntimeError, ValueError) as exc:
            print(f"smoke failed: {exc}", file=sys.stderr)
            return 2
    stage = getattr(args, "stage", "explore") or "explore"
    exclusive_val = 1 if (args.exclusive or stage == "stage2") else 0
    workload = build_workload_profile(args)
    workload["stage"] = stage
    eff_smoke_ms = getattr(args, "smoke_step_ms", None)
    if eff_smoke_ms is None and isinstance(smoke_res, dict):
        eff_smoke_ms = smoke_res.get("step_ms")
    if not getattr(args, "skip_efficiency_gate", False) and eff_smoke_ms is not None and workload.get("t_floor_ms"):
        eff_fn = runpy.run_path(str(ops_common.GATE_SCRIPTS / "formal_check.py"))["evaluate_efficiency_gate"]
        eff_rep = eff_fn(
            smoke_step_ms=float(eff_smoke_ms),
            floor_step_ms=float(workload["t_floor_ms"]),
            est_total_min=float(getattr(args, "est_total_min", 0.0) or 0.0),
            max_floor_ratio=float(getattr(args, "max_floor_ratio", 3.0) or 3.0),
            external_bottleneck=str(getattr(args, "external_bottleneck", "") or ""),
        )
        workload["efficiency_gate"] = eff_rep
        if not eff_rep["ok"]:
            recs = "\n  - ".join(eff_rep.get("recommendations") or [])
            print(
                f"efficiency gate blocked: step {eff_rep['smoke_step_ms']} ms is {eff_rep['ratio']}x Proofline floor "
                f"{eff_rep['floor_step_ms']} ms (> {eff_rep['max_floor_ratio']}x). Optimize before queueing:\n  - {recs}",
                file=sys.stderr,
            )
            return 2
    dep_tokens = [d.strip() for d in (args.after or "").split(",") if d.strip()]
    dep_tokens.extend(f"any:{d.strip()}" for d in (getattr(args, "after_any", "") or "").split(",") if d.strip())
    depends_on = ",".join(dep_tokens)
    if depends_on:
        with _db(hub_dir) as db:
            for _, dep_id in parse_depends_on(depends_on):
                if not db.execute("SELECT 1 FROM jobs WHERE id=?", (dep_id,)).fetchone():
                    raise ValueError(f"--after dependency job not found: {dep_id}")
    keep_session = -1 if args.keep_gpu is None else int(args.keep_gpu)
    if eval_script and args.keep_gpu is None:
        # Keep the training VM warm only until the chained eval finishes (ephemeral on non-retain GPUs).
        keep_session = 1
        workload["ephemeral_lease"] = True
    inputs_sha256 = _compute_inputs_sha256(repo, script, pack, extra_pack_serialized, args.data_files)
    job_id = f"job_{datetime.now():%Y%m%d_%H%M%S}_{uuid4().hex[:6]}"
    eval_job_id = ""
    with _db(hub_dir) as db:
        db.execute("""INSERT INTO jobs (id, name, project, repo_root, script, pack, data_files, pip_packages,
                      script_args, out_dir, gpus, strategy, priority, timeout_sec, max_wait_sec, status, created_at,
                      keep_session, idle_lease_sec, exclusive, workload_json, high_mem, extra_pack, setup_cmd,
                      depends_on, script_sha256, inputs_sha256, stage)
                      VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                   (job_id, args.name or args.script.stem, args.project or repo.name, str(repo), script, pack,
                    args.data_files, args.pip, args.script_args, str(args.out_dir.expanduser().resolve()),
                    ",".join(tiers), args.strategy, args.priority, args.timeout, args.max_wait_sec, _now(),
                    keep_session, args.idle_lease_sec, exclusive_val, json.dumps(workload), int(bool(args.high_mem)),
                    extra_pack_serialized, args.setup_cmd, depends_on, script_sha256, inputs_sha256, stage))
        if eval_script:
            eval_job_id = f"job_{datetime.now():%Y%m%d_%H%M%S}_{uuid4().hex[:6]}"
            eval_pack_items = [p.strip() for p in pack.split(",") if p.strip()]
            if eval_script not in eval_pack_items:
                eval_pack_items.append(eval_script)
            eval_pack_csv = ",".join(eval_pack_items)
            eval_inputs_sha256 = _compute_inputs_sha256(repo, eval_script, eval_pack_csv, extra_pack_serialized, args.data_files)
            eval_out = (args.then_eval_out_dir.expanduser().resolve()
                        if getattr(args, "then_eval_out_dir", None) is not None
                        else (args.out_dir.expanduser().resolve() / "eval"))
            eval_name = (getattr(args, "then_eval_name", "") or f"{args.name or args.script.stem}_eval")
            eval_keep = -1 if args.keep_gpu is None else int(args.keep_gpu)
            eval_exclusive = 1 if stage == "stage2" else 0
            eval_workload = dict(workload, vram_gb=min(float(workload.get("vram_gb", 6.0)), 4.0), pack_high_gpu=True)
            eval_workload.pop("ephemeral_lease", None)
            db.execute("""INSERT INTO jobs (id, name, project, repo_root, script, pack, data_files, pip_packages,
                          script_args, out_dir, gpus, strategy, priority, timeout_sec, max_wait_sec, status, created_at,
                          keep_session, idle_lease_sec, exclusive, workload_json, high_mem, extra_pack, setup_cmd,
                          depends_on, script_sha256, inputs_sha256, stage)
                          VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                       (eval_job_id, eval_name, args.project or repo.name, str(repo), eval_script, eval_pack_csv,
                        args.data_files, args.pip, getattr(args, "then_eval_args", ""), str(eval_out),
                        ",".join(tiers), args.strategy, args.priority, args.timeout, args.max_wait_sec, _now(),
                        eval_keep, args.idle_lease_sec, eval_exclusive, json.dumps(eval_workload), int(bool(args.high_mem)),
                        extra_pack_serialized, args.setup_cmd, job_id, eval_sha256, eval_inputs_sha256, stage))
    if not args.no_dispatch:
        try:
            dispatch_tick(hub_dir, vault=vault)
        except HUB_ERRORS as exc:
            print(f"Queued {job_id}; initial dispatch failed: {exc}", file=sys.stderr)
        with _db(hub_dir) as db:
            pending = db.execute("SELECT 1 FROM jobs WHERE status='queued' UNION ALL SELECT 1 FROM leases LIMIT 1").fetchone()
        if pending and not args.no_daemon:
            if not _daemon_alive(hub_dir / "daemon.pid"):
                _spawn(hub_dir, vault, "daemon")
            else:
                wake_daemon(hub_dir)
    with _db(hub_dir) as db:
        job = dict(db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())
    if eval_job_id:
        job["chained_eval_id"] = eval_job_id
    chain_note = f" + CHAINED_EVAL {eval_job_id} after={job_id}" if eval_job_id else ""
    print(json.dumps(job, ensure_ascii=False) if args.json else
          f"SUBMITTED {job_id} status={job['status']} account={job['account'] or '-'} gpu={job['allocated_gpu'] or job['gpus']}{chain_note}")
    return 0


def _warm(args, hub_dir, vault):
    if getattr(args, "cpu", False):
        if args.gpus is None:
            tiers = ["CPU_HIGHMEM", "CPU"]
        else:
            tiers = [t.strip().upper() for t in args.gpus.split(",") if t.strip()]
            if not tiers or any(t not in CPU_TIERS for t in tiers):
                raise ValueError("cannot combine --cpu with GPU tiers in --gpus")
    else:
        tiers = [t.strip().upper() for t in (args.gpus or "H100,A100,G4").split(",") if t.strip()]
    if not tiers or any(t not in (GPUS - {"LOCAL"}) for t in tiers):
        raise ValueError(f"invalid --gpus for warm lease: {args.gpus}")
    if args.idle_lease_sec <= 0:
        raise ValueError("--idle-lease-sec must be positive")
    with _db(hub_dir) as db, _lock(hub_dir / "dispatch.lock", wait=True):
        pool = fetch_pool_state(hub_dir)
        running = _vm_counts(db)
        cap = int((pool.get("limits") or {}).get("max_sessions") or 16)
        if _total_vms(pool, running) >= cap:
            raise RuntimeError(f"global session cap {cap} reached")
        candidates = rank_accounts(pool, hub_running_counts=running, strategy=args.strategy)
        if args.account:
            candidates = [a for a in candidates if a == args.account]
        session = args.session or f"hub_warm_{tiers[0].lower()}_{uuid4().hex[:6]}"
        pseudo_job = {"gpus": ",".join(tiers), "high_mem": int(bool(args.high_mem))}
        account, gpu, note = _allocate(pseudo_job, candidates, session, db=db)
        if not account:
            print(json.dumps({"status": "unavailable", "note": note}, ensure_ascii=False) if args.json else f"WARM UNAVAILABLE: {note}")
            return 1
        now_ts = time.time()
        with db:
            db.execute("""INSERT INTO leases (session, account, gpu, idle_lease_sec, created_at, idle_since, last_heartbeat)
                          VALUES (?, ?, ?, ?, ?, ?, ?)
                          ON CONFLICT(session) DO UPDATE SET account=excluded.account, gpu=excluded.gpu,
                          idle_lease_sec=excluded.idle_lease_sec, idle_since=excluded.idle_since,
                          last_heartbeat=excluded.last_heartbeat""",
                       (session, account, gpu, args.idle_lease_sec, _now(), now_ts, now_ts))
        if not args.no_daemon and not _daemon_alive(hub_dir / "daemon.pid"):
            _spawn(hub_dir, vault, "daemon")
        payload = {"status": "warm", "session": session, "account": account, "gpu": gpu,
                   "idle_lease_sec": args.idle_lease_sec, "note": note}
    if vault:
        _status(hub_dir, vault)
    print(json.dumps(payload, ensure_ascii=False) if args.json else
          f"WARMED {session} account={account} gpu={gpu} idle_lease={args.idle_lease_sec}s")
    return 0


def main(argv=None):
    args = _parser().parse_args(argv)
    hub_dir = rds_profile.resolve_colab_hub_dir(getattr(args, "hub_dir", None))
    _redirect_log_file(hub_dir, args)
    vault = _resolve_vault(getattr(args, "vault", None))
    try:
        if args.command == "submit":
            return _submit(args, hub_dir, vault)
        if args.command == "attach":
            return _attach(args, hub_dir, vault)
        if args.command == "warm":
            return _warm(args, hub_dir, vault)
        if args.command == "estimate":
            return _estimate(args, hub_dir)
        if args.command == "install-daemon":
            return _install_daemon(args, hub_dir, vault)
        if args.command == "daemon":
            return _daemon(hub_dir, vault, args.tick_sec, args.idle_exit)
        if args.command == "release":
            return _release(hub_dir, vault, args.session, force=args.force)
        if args.command in {"logs", "cancel", "_run-job"}:
            if not re.fullmatch(r"[A-Za-z0-9_-]+", args.job_id):
                raise ValueError("invalid job id")
            if args.command == "cancel":
                return _cancel(hub_dir, vault, args.job_id)
            if args.command == "_run-job":
                return _run_job(hub_dir, vault, args.job_id, reattach=args.reattach)
            with (hub_dir / "logs" / f"{args.job_id}.log").open(encoding="utf-8", errors="replace") as log:
                print("".join(deque(log, maxlen=max(0, args.tail))), end="")
            return 0
        if args.command == "tick":
            state = dispatch_tick(hub_dir, vault=vault, spawn_workers=not args.no_spawn)
        else:
            state = _status(hub_dir, vault, refresh=args.refresh_usage,
                            render_dashboard=not getattr(args, "no_render_dashboard", False))
            state["jobs"] = [j for j in state["jobs"] if not args.project or j["project"] == args.project][:max(0, args.limit)]
        print_status(state, as_json=args.json)
        return 0
    except HUB_ERRORS as exc:
        print(f"Colab hub: {exc}", file=sys.stderr)
        return 1
