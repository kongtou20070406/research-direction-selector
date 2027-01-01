"""Colab Hub remote/local job watcher, provenance sealing, cancellation, lease release, and daemon loop."""

from __future__ import annotations

from collections import Counter
import json
import os
from pathlib import Path
import shlex
import signal
import subprocess
import sys
import time

sys.dont_write_bytecode = True

REPO_ROOT = Path(__file__).resolve().parents[3]
OPS_DIR = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from rds.compute import hardware as _hw  # noqa: E402
from rds.kernel import fs as _kfs  # noqa: E402
from rds.kernel import profile as rds_profile  # noqa: E402
from . import plan as _plan  # noqa: E402
from . import state as _state  # noqa: E402

_WIN_KW = _hw.WIN_NO_WINDOW
RETIRING_LEASE = _state.RETIRING_LEASE
CANCEL_REQUESTED = _state.CANCEL_REQUESTED
HUB_ERRORS = _state.HUB_ERRORS

_LOCAL_GUARD_BOOTSTRAP = (
    "import os, runpy, sys; from pathlib import Path; "
    "script = sys.argv[1]; sys.argv = sys.argv[1:]; "
    "sys.path[:0] = [str(Path(script).resolve().parent), str(Path.cwd())]; "
    "cpu_cap = int(os.environ.get('RDS_MAX_CPU_THREADS', '0') or '0'); "
    "max_f = float(os.environ.get('RDS_LOCAL_VRAM_FRACTION', '0.50')); "
    "min_free = float(os.environ.get('RDS_LOCAL_VRAM_MIN_FREE_GB', '6.0')); "
    "\ntry:\n"
    "    import torch\n"
    "    if cpu_cap > 0:\n"
    "        torch.set_num_threads(cpu_cap)\n"
    "    if torch.cuda.is_available():\n"
    "        tot = torch.cuda.get_device_properties(0).total_memory / (1024.0 ** 3)\n"
    "        frac = max(0.10, min(max_f, (tot - min_free) / tot)) if tot > min_free else max(0.10, min(max_f, 0.50))\n"
    "        torch.cuda.set_per_process_memory_fraction(round(frac, 4), 0)\n"
    "except Exception:\n"
    "    pass\n"
    "runpy.run_path(script, run_name='__main__')"
)


# Dynamic thin forwarders preserving bare-name AST guard obligations and _state monkeypatch seams.
def _stop_session(session):
    return _state._stop_session(session)


def guard_session_stop_or_retire(*, other_running, force=False, ops=_state._PyBoolOps):
    return _state.guard_session_stop_or_retire(other_running=other_running, force=force, ops=ops)


def decide_run_job_session_action(**kwargs):
    return _state.decide_run_job_session_action(**kwargs)


def decide_cancel_session_action(**kwargs):
    return _state.decide_cancel_session_action(**kwargs)


def guard_watcher_cas(**kwargs):
    return _state.guard_watcher_cas(**kwargs)


def is_unacked_detach_rc(rc, *, ops=_state._PyBoolOps):
    return _state.is_unacked_detach_rc(rc, ops=ops)


def _kill_remote_job_pg(session, remote_dir):
    return _state._kill_remote_job_pg(session, remote_dir)


def _check_repeat_crash_breaker(hub_dir: Path, repo: Path, script: str, script_args: str, script_sha256: str):
    if not script_sha256 or not (hub_dir / "hub.db").is_file():
        return False, "", 0
    with _state._db(hub_dir) as db:
        rows = db.execute(
            """SELECT status, script_sha256, last_note FROM jobs WHERE repo_root=? AND script=? AND script_args=?
               AND status IN ('done', 'failed', 'salvaged') ORDER BY COALESCE(finished_at, created_at) DESC, rowid DESC LIMIT 2""",
            (str(repo), script, script_args),
        ).fetchall()
    if len(rows) < 2 or any(r["status"] != "failed" or r["script_sha256"] != script_sha256 for r in rows):
        return False, "", 0
    sigs = [_plan._root_error_signature(r["last_note"]) for r in rows]
    return (True, sigs[0], len(rows)) if (sigs[0] and sigs[0] == sigs[1]) else (False, "", 0)


def _reap_vanished_hub_sessions(db, pool, *, now_ts=None, skip_sessions=None):
    """Deregister vanished hub_* / hub-owned zombie sessions still occupying colab-pool slots."""
    if not _plan._pool_inspection_complete(pool):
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
        if not _plan._pool_inspection_complete(pool, account):
            continue
        created = str(
            meta.get("created_at") or meta.get("created") or smeta.get("created_at") or smeta.get("created")
            or lease_created.get(name) or ""
        ).strip()
        age = _plan._timestamp_age_sec(created, now_ts=now_ts) if created else None
        if age is not None and age < _state.ORPHAN_GRACE_SEC:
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
    deps = _plan.parse_depends_on(job["depends_on"] if "depends_on" in job.keys() else "")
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
    from . import cli as _cli  # noqa: PLC0415

    jobs = [dict(j) for j in db.execute(
        """SELECT * FROM jobs ORDER BY CASE status WHEN 'running' THEN 0 WHEN 'queued' THEN 1 ELSE 2 END,
           CASE WHEN status='queued' THEN priority END DESC,
           CASE WHEN status='queued' THEN created_at END, finished_at DESC, rowid"""
    )]
    counts = Counter(j["status"] for j in jobs)
    if running is None:
        running = _state._vm_counts(db)
    active = max(total, _plan._total_vms(pool, running))
    active_jobs = Counter(j["session"] for j in jobs if j["status"] == "running")
    leases = [dict(row, active_jobs=active_jobs[row["session"]])
              for row in db.execute("SELECT * FROM leases ORDER BY account, session")]
    cooldowns = _plan.active_cooldowns(db)
    unmanaged = _plan._unmanaged_vms(pool, jobs, leases)
    orphans = [dict(o) for o in (pool.get("orphans") or []) if isinstance(o, dict)]
    state = dict(
        pool=pool, jobs=jobs, queued=counts["queued"], running=counts["running"],
        active=active, leases=leases, cooldowns=cooldowns, unmanaged_vms=unmanaged, orphans=orphans,
    )
    if vault:
        _cli.render_board(vault, state, running, render_dashboard=render_dashboard)
    return state


def _write_job_provenance(db, job_id: str) -> None:
    row = db.execute(
        "SELECT id, repo_root, stage, exclusive, copacked_siblings, session, account, allocated_gpu, out_dir FROM jobs WHERE id=?",
        (job_id,),
    ).fetchone()
    if not row or not row["out_dir"]:
        return
    out_dir = Path(row["out_dir"])
    if not out_dir.is_dir():
        return
    try:
        sibs = json.loads(row["copacked_siblings"] or "[]")
        if not isinstance(sibs, list):
            sibs = []
    except ValueError:
        sibs = []
    prov = {
        "job_id": row["id"], "stage": row["stage"] or "explore", "exclusive": bool(row["exclusive"]),
        "co_packed": bool(sibs), "copacked_siblings": sibs, "session": row["session"] or "",
        "account": row["account"] or "", "allocated_gpu": row["allocated_gpu"] or "",
    }
    try:
        _state._write_atomic(out_dir / "hub_provenance.json", json.dumps(prov, ensure_ascii=False, indent=2) + "\n")
        done_file = out_dir / "DONE"
        done_seals_meta = done_file.is_file() and "run_meta.json" in done_file.read_text(encoding="utf-8", errors="ignore")
        if not done_seals_meta:
            meta_path = out_dir / "run_meta.json"
            meta = {}
            if meta_path.is_file():
                parsed = json.loads(meta_path.read_text(encoding="utf-8"))
                if isinstance(parsed, dict):
                    meta = parsed
            meta["hub_provenance"] = prov
            meta.setdefault("stage", prov["stage"])
            meta.setdefault("exclusive", prov["exclusive"])
            meta.setdefault("copacked_siblings", sibs)
            _state._write_atomic(meta_path, json.dumps(meta, ensure_ascii=False, indent=2) + "\n")
    except (OSError, ValueError):
        pass
    _maybe_ingest_colab_run_artifact(Path(row["repo_root"]), out_dir, job_id=row["id"])


def _maybe_ingest_colab_run_artifact(repo_root: Path, out_dir: Path, *, job_id: str) -> bool:
    """Silently ingest finished Colab run_meta.json / RESULTS.json when `.rds/graph/nodes.jsonl` exists."""
    graph_dir = repo_root / ".rds" / "graph"
    meta_p, res_p = out_dir / "run_meta.json", out_dir / "RESULTS.json"
    if not (graph_dir / "nodes.jsonl").is_file() or (not meta_p.is_file() and not res_p.is_file()):
        return False
    mode = "exploratory"
    if meta_p.is_file():
        try:
            raw_m = json.loads(meta_p.read_text(encoding="utf-8-sig"))
            if isinstance(raw_m, dict) and str(raw_m.get("mode") or "").strip().lower() == "confirmatory":
                mode = "confirmatory"
        except (OSError, ValueError):
            pass
    try:
        from rds.memory import ctx_graph, ctx_ingest  # noqa: PLC0415

        ctx_ingest.ingest_run_artifact(
            ctx_graph.ContextGraph(graph_dir), repo_root=repo_root,
            run_meta_path=(meta_p if meta_p.is_file() else None),
            results_path=(res_p if res_p.is_file() else None),
            mode=mode, logical_prefix=f"colab:{job_id}",
        )
        return True
    except Exception:
        return False


def _split_script_args(raw: str) -> list[str]:
    """Windows-safe script_args tokenizer preserving backslashes without stripping paths."""
    if not raw or not raw.strip():
        return []
    if os.name != "nt" and "\\" not in raw:
        return shlex.split(raw, posix=True)
    toks, cur, quote, has_tok = [], [], "", False
    for ch in raw:
        if quote:
            quote = "" if ch == quote else quote
            if quote:
                cur.append(ch)
        elif ch in ("'", '"'):
            quote, has_tok = ch, True
        elif ch.isspace():
            if has_tok:
                toks.append("".join(cur))
                cur, has_tok = [], False
        else:
            cur.append(ch)
            has_tok = True
    if quote:
        raise ValueError("unclosed quote in script_args")
    return [*toks, "".join(cur)] if has_tok else toks


def _build_colab_runner_args(
    job, *, reattach: bool, leased: bool, remote_dir: str, handoff_dir: str,
    train_out_remote: str, cleanup_handoff: str, parent_dep, same_session_dep: bool,
    runner_script: Path | None = None,
) -> list[str]:
    runner = _plan._shell_path(runner_script or (OPS_DIR / "colab_runner.sh"))
    if reattach:
        args = [
            "bash", runner, "--reattach",
            "--out-dir", _plan._shell_path(Path(job["out_dir"])),
            "--session", job["session"], "--account", job["account"],
            "--timeout", str(job["timeout_sec"]), "--notify-label", job["name"],
            "--no-notify", "--remote-dir", remote_dir,
        ]
        if leased:
            args.extend(["--keep-session", "--adopt-session"])
        if handoff_dir:
            args.extend(["--handoff-dir", handoff_dir])
        if cleanup_handoff:
            args.extend(["--cleanup-handoff", cleanup_handoff])
        return args
    args = [
        "bash", runner, "--repo-root", _plan._shell_path(Path(job["repo_root"])),
        "--script", job["script"], "--pack", job["pack"], "--out-dir", _plan._shell_path(Path(job["out_dir"])),
        "--session", job["session"], "--account", job["account"], "--gpu", job["allocated_gpu"],
        "--strict-gpu", "--no-smoke", "--no-notify", "--timeout", str(job["timeout_sec"]), "--notify-label", job["name"],
    ]
    if leased:
        args.extend(["--keep-session", "--adopt-session", "--remote-dir", remote_dir])
    if handoff_dir:
        args.extend(["--handoff-dir", handoff_dir])
    if train_out_remote:
        args.extend(["--train-out-remote", train_out_remote])
    if cleanup_handoff:
        args.extend(["--cleanup-handoff", cleanup_handoff])
    if (bool(job["high_mem"]) if "high_mem" in job.keys() else False) or job["allocated_gpu"] == "CPU_HIGHMEM":
        args.append("--high-mem")
    extra_pack_raw = job["extra_pack"] if "extra_pack" in job.keys() else ""
    if parent_dep is not None and not same_session_dep and parent_dep["out_dir"]:
        extra_pack_raw = _plan._append_train_out_extra_pack(extra_pack_raw, Path(parent_dep["out_dir"]), Path(job["out_dir"]))
    if extra_pack_val := _plan._shell_extra_pack(extra_pack_raw):
        args.extend(["--extra-pack", extra_pack_val])
    if setup_cmd_val := (job["setup_cmd"] if "setup_cmd" in job.keys() else ""):
        args.extend(["--setup-cmd", setup_cmd_val])
    script_args_val = job["script_args"] or ""
    if parent_dep is not None and "{train_out}" in script_args_val:
        script_args_val = script_args_val.replace("{train_out}", "train_out")
    for flag, val in (("--data-files", job["data_files"]), ("--pip", job["pip_packages"]), ("--script-args", script_args_val)):
        if val:
            args.extend([flag, val])
    return args


def _exec_local_process(job, log: Path, *, parent_dep=None) -> tuple[int, str]:
    repo_root, out_dir = Path(job["repo_root"]), Path(job["out_dir"])
    out_dir.mkdir(parents=True, exist_ok=True)
    log.parent.mkdir(parents=True, exist_ok=True)
    script_abs = str(repo_root / job["script"])
    if not repo_root.is_dir() or not Path(script_abs).is_file():
        note = f"local repo_root not found: {repo_root}" if not repo_root.is_dir() else f"local script not found: {script_abs} (repo_root={repo_root})"
        with log.open("ab") as stream:
            stream.write((note + "\n").encode("utf-8"))
        return 2, note
    guard_enabled = os.environ.get("RDS_DISABLE_LOCAL_RESOURCE_GUARD") != "1" and os.environ.get("RDS_DISABLE_LOCAL_VRAM_GUARD") != "1"
    cmd = [sys.executable, "-E", "-s", "-X", "utf8", "-B", *(["-c", _LOCAL_GUARD_BOOTSTRAP] if guard_enabled else []), script_abs]
    try:
        extra_args = _split_script_args(job["script_args"] or "")
    except ValueError as exc:
        note = f"invalid script_args: {exc}"
        with log.open("ab") as stream:
            stream.write((note + "\n").encode("utf-8"))
        return 2, note
    if parent_dep is not None and parent_dep["out_dir"]:
        extra_args = [a.replace("{train_out}", parent_dep["out_dir"]) for a in extra_args]
    if not any(a == "--out-dir" or a.startswith("--out-dir=") for a in extra_args):
        cmd.extend(["--out-dir", str(out_dir)])
    cmd.extend(extra_args)
    env = dict(
        os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONUNBUFFERED="1",
        RDS_OUT_DIR=str(out_dir), COLAB_OUT_DIR=str(out_dir),
    )
    if guard_enabled:
        try:
            active_guard = _hw.resolve_active_guard(rds_profile.load_profile(), include_storage=False)["guard"]
            for k, v in active_guard["env_overrides"].items():
                env.setdefault(k, v)
        except Exception:
            env.setdefault("RDS_LOCAL_VRAM_FRACTION", "0.50")
            env.setdefault("RDS_LOCAL_VRAM_MIN_FREE_GB", "6.0")
    if parent_dep is not None and parent_dep["out_dir"]:
        env["COLAB_TRAIN_OUT_DIR"] = parent_dep["out_dir"]
        env["RDS_TRAIN_OUT_DIR"] = parent_dep["out_dir"]
    log.parent.mkdir(parents=True, exist_ok=True)
    popen_kw = dict(_WIN_KW)
    if os.name == "nt":
        if guard_enabled:
            popen_kw["creationflags"] = int(popen_kw.get("creationflags", 0)) | 0x00004000
    else:
        popen_kw["start_new_session"] = True
    with log.open("ab") as stream:
        try:
            proc = subprocess.Popen(
                cmd, cwd=repo_root, env=env, stdin=subprocess.DEVNULL,
                stdout=stream, stderr=subprocess.STDOUT, **popen_kw,
            )
            previous = signal.signal(signal.SIGTERM, lambda *_: proc.terminate()) if os.name != "nt" else None
            try:
                rc = proc.wait(timeout=job["timeout_sec"] or None)
            except subprocess.TimeoutExpired:
                _kfs.kill_pid_tree(proc.pid, wait_sigterm=3.0, timeout=10.0)
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
                rc = 124
            finally:
                if previous is not None:
                    signal.signal(signal.SIGTERM, previous)
        except OSError as exc:
            note = f"cannot launch local job: {exc}"
            stream.write((note + "\n").encode("utf-8"))
            return 1, note
    return rc, _plan._extract_error_from_log(log, rc, prefix="local")


def _notify_job_completion(job_dict, final_status, rc, note):
    from . import cli as _cli  # noqa: PLC0415

    return _cli._notify_completion(job_dict, final_status, rc, note)


def _run_job(hub_dir, vault, job_id, *, reattach=False):
    my_pid = os.getpid()
    with _state._db(hub_dir) as db:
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
        leased = _state._keep_gpu(job, job["allocated_gpu"]) or bool(
            db.execute("SELECT 1 FROM leases WHERE session=?", (job["session"],)).fetchone()
        )
        remote_dir = job["remote_dir"] or (
            f"/content/{job['session']}/jobs/{job_id}" if leased else f"/content/{job['session']}"
        )
        if job["remote_dir"] != remote_dir:
            db.execute("UPDATE jobs SET remote_dir=? WHERE id=? AND runner_pid=?", (remote_dir, job_id, my_pid))
        has_dep = _state._has_queued_dependent(db, job_id)
        parent_dep = _state._done_dependency(db, job)
        cleanup_parent_handoff = (
            parent_dep is not None and not _state._has_queued_dependent(db, parent_dep["id"], exclude_job_id=job_id)
        )
    if not reattach:
        drift_err = _plan._check_launch_input_drift(job)
        if drift_err:
            release_ephemeral_now = False
            stop_nonleased = False
            with _state._db(hub_dir) as db:
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    final_status = _state._finish(db, job, 2, 0, drift_err, owner_pid=my_pid)
                    if final_status is not None and job["allocated_gpu"] != "LOCAL" and job["session"]:
                        other_running = bool(
                            db.execute("SELECT 1 FROM jobs WHERE session=? AND status='running'", (job["session"],)).fetchone()
                        )
                        lease_row = (
                            db.execute("SELECT gpu, ephemeral FROM leases WHERE session=?", (job["session"],)).fetchone()
                            if leased else None
                        )
                        act = decide_run_job_session_action(
                            leased=bool(leased),
                            rc=2,
                            has_session=bool(job["session"]),
                            is_ephemeral=bool(lease_row and lease_row["ephemeral"]),
                            in_retain_tiers=bool(lease_row and lease_row["gpu"] in _plan.RETAIN_TIERS),
                            has_chain_dep=_state._has_pending_chain_dependent(db, job["session"]) if leased else False,
                            other_running=other_running,
                        )
                        if act["retire_ephemeral"] or act["retire_fatal"]:
                            db.execute("UPDATE leases SET idle_since=? WHERE session=?", (RETIRING_LEASE, job["session"]))
                            release_ephemeral_now = bool(act["retire_ephemeral"])
                        elif act["mark_idle"]:
                            _state._mark_lease_idle(db, job["session"])
                        elif act["stop_nonleased"]:
                            stop_nonleased = True
            if final_status is None:
                return 2
            if stop_nonleased:
                _stop_session(job["session"])
            elif release_ephemeral_now:
                with _state._db(hub_dir) as db:
                    _state._retire_lease(db, job["session"])
            _notify_job_completion(dict(job), final_status, 2, drift_err)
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
        runner_script=OPS_DIR / "colab_runner.sh",
    )
    log = hub_dir / "logs" / f"{job_id}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    launch_err = False
    with log.open("ab") as stream:
        try:
            proc = subprocess.Popen(
                _state._bash("exec " + shlex.join(args)), stdin=subprocess.DEVNULL,
                stdout=stream, stderr=subprocess.STDOUT, **_WIN_KW,
            )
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
        note = _plan._extract_error_from_log(log, rc, prefix="runner")
    return _finalize_remote_watcher(hub_dir, vault, job, my_pid, rc, note, leased=leased)


def _finalize_remote_watcher(hub_dir, vault, job, my_pid, rc, note, *, leased):
    job_id = job["id"]
    cancel_signal = False
    if is_unacked_detach_rc(rc):
        if rc == _state.RECOVERY_DETACH_CODE:
            detach_note = f"final download & salvage failed ({rc}); awaiting artifact recovery"
        elif rc == _state.POLL_DETACH_CODE:
            detach_note = f"detached after persistent poll loss ({rc}); awaiting reattach"
        else:
            detach_note = f"detached by local signal ({rc}); awaiting reattach"
        with _state._db(hub_dir) as db:
            with db:
                db.execute("BEGIN IMMEDIATE")
                cur_row = db.execute("SELECT status, runner_pid, last_note FROM jobs WHERE id=?", (job_id,)).fetchone()
                if cur_row:
                    observed_pid = cur_row["runner_pid"]
                    if guard_watcher_cas(
                        status_is_running=(cur_row["status"] == "running"),
                        current_pid_is_null=(observed_pid is None),
                        current_pid_eq_actor=(observed_pid == my_pid),
                        is_initial_claim=False,
                    ):
                        if cur_row["last_note"] == CANCEL_REQUESTED and rc in _state.SIGNAL_DETACH_CODES:
                            cancel_signal = True
                        else:
                            db.execute(
                                "UPDATE jobs SET runner_pid=NULL, reattach_pending=1, last_note=? "
                                "WHERE id=? AND status='running' AND runner_pid IS ?",
                                (detach_note, job_id, observed_pid),
                            )
        if not cancel_signal:
            return rc
        note = "cancelled by user"
    prelaunch_fails = int(job["prelaunch_failures"] or 0) if "prelaunch_failures" in job.keys() else 0
    if rc == _plan.PRELAUNCH_RETRY_CODE and prelaunch_fails < _plan.MAX_PRELAUNCH_RETRIES:
        requeue_note = (
            f"prelaunch transport/start failed ({rc}); auto-requeued "
            f"({prelaunch_fails + 1}/{_plan.MAX_PRELAUNCH_RETRIES}): {note}"
        )[:240]
        stop_broken = False
        with _state._db(hub_dir) as db:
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
    with _state._db(hub_dir) as db:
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
    kill_sibling_pg: tuple[str, str] | None = None
    with _state._db(hub_dir) as db:
        with db:
            db.execute("BEGIN IMMEDIATE")
            salvaged_cnt = 0 if cancel_signal else _plan._salvaged(job)
            final_status = _state._finish(db, job, rc, salvaged_cnt, note, owner_pid=my_pid)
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
                    in_retain_tiers=bool(lease_row and lease_row["gpu"] in _plan.RETAIN_TIERS),
                    has_chain_dep=(_state._has_pending_chain_dependent(db, job["session"]) if (leased and job["session"]) else False),
                    other_running=other_running,
                )
                if act["retire_fatal"]:
                    db.execute("UPDATE leases SET idle_since=? WHERE session=?", (RETIRING_LEASE, job["session"]))
                    if cancel_signal:
                        release_ephemeral_now = True
                elif act["retire_ephemeral"]:
                    db.execute("UPDATE leases SET idle_since=? WHERE session=?", (RETIRING_LEASE, job["session"]))
                    release_ephemeral_now = True
                elif act["mark_idle"]:
                    _state._mark_lease_idle(db, job["session"])
                    if cancel_signal and leased and other_running and job["session"]:
                        kill_sibling_pg = (job["session"], job["remote_dir"] or "")
                elif act["stop_nonleased"]:
                    stop_nonleased = True
        if final_status == "done":
            _write_job_provenance(db, job_id)
    if final_status is None:
        return rc
    if kill_sibling_pg:
        _kill_remote_job_pg(*kill_sibling_pg)
    if stop_nonleased:
        _stop_session(job["session"])
    elif release_ephemeral_now:
        with _state._db(hub_dir) as db:
            _state._retire_lease(db, job["session"])
    _notify_job_completion(dict(job), final_status, rc, note)
    try:
        _state.dispatch_tick(hub_dir, vault=vault, force_refresh=True)
    except HUB_ERRORS as exc:
        print(f"Colab backfill failed: {exc}", file=sys.stderr)
    return rc


def _run_local_job(hub_dir, vault, job, *, parent_dep=None):
    rc, note = _exec_local_process(job, hub_dir / "logs" / f"{job['id']}.log", parent_dep=parent_dep)
    with _state._db(hub_dir) as db:
        with db:
            db.execute("BEGIN IMMEDIATE")
            final_status = _state._finish(db, job, rc, 0, note, owner_pid=os.getpid())
        if final_status == "done":
            _write_job_provenance(db, job["id"])
    if final_status is None:
        return rc
    _notify_job_completion(dict(job), final_status, rc, note)
    try:
        _state.dispatch_tick(hub_dir, vault=vault)
    except HUB_ERRORS as exc:
        print(f"Local hub backfill failed: {exc}", file=sys.stderr)
    return rc


def _status(hub_dir, vault, *, refresh=False, render_dashboard=True):
    """Strictly read-only status query: never calls _reconcile() or mutates DB rows."""
    with _state._db(hub_dir) as db:
        pool = _state.fetch_pool_state(hub_dir, force_live_usage=True) if refresh else _state.fetch_pool_state(hub_dir)
        return _summary(db, pool, vault, render_dashboard=render_dashboard)


def _attach(args, hub_dir, vault):
    from . import cli as _cli  # noqa: PLC0415

    return _cli._attach_impl(
        args, hub_dir, vault, valid_gpus=(_state.GPUS - {"LOCAL"}), spawn_fn=_state._spawn, now_fn=_state._now
    )


def _daemon_alive(pid_file):
    try:
        return _state._pid_alive(int(pid_file.read_text(encoding="ascii")))
    except FileNotFoundError:
        return False
    except ValueError as exc:
        print(f"Invalid daemon PID file: {exc}", file=sys.stderr)
        return False


def _daemon(hub_dir, vault, tick_sec, idle_exit):
    from . import cli as _cli  # noqa: PLC0415

    if tick_sec <= 0 or idle_exit < 0:
        raise ValueError("--tick-sec must be positive and --idle-exit nonnegative")
    hub_dir.mkdir(parents=True, exist_ok=True)
    pid_file = hub_dir / "daemon.pid"
    boot_mtimes = _cli._daemon_watch_mtimes()
    reload_needed = False
    with _state._lock(hub_dir / "daemon.lock") as acquired:
        if not acquired or _daemon_alive(pid_file):
            return 0
        _state._write_atomic(pid_file, str(os.getpid()))
        idle_since = None
        try:
            while True:
                try:
                    state = _state.dispatch_tick(hub_dir, vault=vault)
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
                if _cli._daemon_watch_mtimes() != boot_mtimes:
                    reload_needed = True
                    break
                _cli.sleep_or_wake(hub_dir, tick_sec)
        finally:
            pid_file.unlink(missing_ok=True)
    if reload_needed:
        _state._spawn(hub_dir, vault, "daemon", "--tick-sec", str(tick_sec), "--idle-exit", str(idle_exit))
    return 0


def _cancel(hub_dir, vault, job_id):
    kill_remote: tuple[str, str] | None = None
    retire_session = ""
    stop_session = ""
    with _state._db(hub_dir) as db, _state._lock(hub_dir / "dispatch.lock", wait=True):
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
        alive = _state._pid_alive(job["runner_pid"])
        if alive:
            try:
                if os.name == "nt":
                    tk = subprocess.run(
                        ["taskkill", "/PID", str(job["runner_pid"]), "/T", "/F"],
                        capture_output=True, check=False, **_WIN_KW,
                    )
                    if tk.returncode != 0:
                        if _state._pid_alive(job["runner_pid"]):
                            raise subprocess.CalledProcessError(tk.returncode, tk.args, tk.stdout, tk.stderr)
                        alive = False
                else:
                    os.kill(job["runner_pid"], signal.SIGTERM)
            except ProcessLookupError:
                alive = False
        act = decide_cancel_session_action(
            leased=leased,
            job_was_running=(job["status"] == "running"),
            is_local=(job["allocated_gpu"] == "LOCAL"),
            alive=alive,
            is_windows=(os.name == "nt"),
            had_watcher_or_reattach=bool(job["runner_pid"]),
            other_running=bool(other_running),
        )
        if act["defer_signal"]:
            db.execute("UPDATE jobs SET last_note=? WHERE id=?", (CANCEL_REQUESTED, job_id))
        elif act["kill_remote_pg"]:
            eff_rdir = job["remote_dir"] or (
                f"/content/{job['session']}/jobs/{job_id}" if (leased and job["session"]) else ""
            )
            kill_remote = (job["session"], eff_rdir)
            db.execute(
                "UPDATE jobs SET runner_pid=NULL, reattach_pending=0, last_note='cancelling remote process...' WHERE id=?",
                (job_id,),
            )
            db.commit()
        elif act["retire_lease"] and job["status"] == "running" and job["allocated_gpu"] != "LOCAL":
            retire_session = job["session"]
            db.execute(
                "UPDATE jobs SET runner_pid=NULL, reattach_pending=0, last_note='cancelling remote process...' WHERE id=?",
                (job_id,),
            )
            db.commit()
        elif act["stop_nonleased"] and job["status"] == "running" and job["allocated_gpu"] != "LOCAL":
            stop_session = job["session"] or ""
            db.execute(
                "UPDATE jobs SET runner_pid=NULL, reattach_pending=0, last_note='cancelling remote process...' WHERE id=?",
                (job_id,),
            )
            db.commit()
        else:
            db.execute(
                "UPDATE jobs SET status='cancelled', runner_pid=NULL, reattach_pending=0, "
                "finished_at=?, last_note='cancelled by user' WHERE id=?",
                (_state._now(), job_id),
            )
            if job["allocated_gpu"] == "LOCAL":
                _state._release_local_pool_if_idle(db, "LOCAL", hub_dir=hub_dir)
            if act["mark_idle"]:
                _state._mark_lease_idle(db, job["session"])
            elif act["retire_lease"]:
                db.execute("UPDATE leases SET idle_since=? WHERE session=?", (RETIRING_LEASE, job["session"]))
                retire_session = job["session"]
            elif act["stop_nonleased"]:
                stop_session = job["session"] or ""
            db.commit()
    if kill_remote:
        killed_ok = _kill_remote_job_pg(*kill_remote)
        with _state._db(hub_dir) as db, _state._lock(hub_dir / "dispatch.lock", wait=True):
            if killed_ok:
                db.execute(
                    "UPDATE jobs SET status='cancelled', finished_at=?, last_note='cancelled by user' "
                    "WHERE id=? AND status='running'",
                    (_state._now(), job_id),
                )
                still_running = bool(
                    db.execute("SELECT 1 FROM jobs WHERE session=? AND status='running'", (kill_remote[0],)).fetchone()
                )
                if not still_running:
                    _state._mark_lease_idle(db, kill_remote[0])
            else:
                db.execute(
                    "UPDATE jobs SET reattach_pending=1, "
                    "last_note='cancel_failed: remote process group could not be verified terminated' "
                    "WHERE id=? AND status='running'",
                    (job_id,),
                )
            db.commit()
        if not killed_ok:
            if vault:
                _status(hub_dir, vault)
            return 1
    elif retire_session:
        with _state._db(hub_dir) as db:
            stopped = _state._retire_lease(db, retire_session, exclude_job_id=job_id)
        with _state._db(hub_dir) as db, _state._lock(hub_dir / "dispatch.lock", wait=True):
            if stopped:
                db.execute(
                    "UPDATE jobs SET status='cancelled', runner_pid=NULL, reattach_pending=0, "
                    "finished_at=?, last_note='cancelled by user' WHERE id=? AND status='running'",
                    (_state._now(), job_id),
                )
            else:
                db.execute(
                    "UPDATE jobs SET runner_pid=NULL, reattach_pending=1, "
                    "last_note='cancel_failed: remote session stop could not be confirmed' "
                    "WHERE id=? AND status='running'",
                    (job_id,),
                )
            db.commit()
        if not stopped:
            if vault:
                _status(hub_dir, vault)
            return 1
    elif stop_session:
        stopped = _stop_session(stop_session)
        with _state._db(hub_dir) as db, _state._lock(hub_dir / "dispatch.lock", wait=True):
            if stopped:
                db.execute(
                    "UPDATE jobs SET status='cancelled', runner_pid=NULL, reattach_pending=0, "
                    "finished_at=?, last_note='cancelled by user' WHERE id=? AND status='running'",
                    (_state._now(), job_id),
                )
            else:
                db.execute(
                    "UPDATE jobs SET runner_pid=NULL, reattach_pending=1, "
                    "last_note='cancel_failed: remote session stop could not be confirmed' "
                    "WHERE id=? AND status='running'",
                    (job_id,),
                )
            db.commit()
        if not stopped:
            if vault:
                _status(hub_dir, vault)
            return 1
    if vault:
        _status(hub_dir, vault)
    return 0


def _release(hub_dir, vault, session, *, force):
    with _state._db(hub_dir) as db, _state._lock(hub_dir / "dispatch.lock") as acquired:
        if not acquired:
            raise RuntimeError("Colab dispatch is busy; retry release")
        _state._reconcile(db)
        active = _state._active_by_session(db)
        leases = db.execute(
            "SELECT session FROM leases WHERE ? IS NULL OR session=? ORDER BY session",
            (session, session),
        ).fetchall()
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
                        db.execute(
                            "UPDATE jobs SET status='failed', runner_pid=NULL, reattach_pending=0, "
                            "finished_at=?, last_note=? WHERE session=? AND status='running'",
                            (_state._now(), "lease forcibly released", name),
                        )
                print(f"Released {name}")
            else:
                rc = 1
    if vault:
        _status(hub_dir, vault, refresh=True)
    return rc
