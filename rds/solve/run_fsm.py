"""3-state crash-safe experiment runtime receipt FSM (`SEALED -> ACTIVE -> TERMINAL`) + CLI (`rds program run`).

Consolidates `run_fsm.py` + `run_fsm_cli.py`, using `rds.solve.leases` and `rds.solve.program`.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

sys.dont_write_bytecode = True

from rds.solve import leases as _l  # noqa: E402
from rds.solve import program as _prog  # noqa: E402

DEFAULT_TTL_SEC = _l.DEFAULT_TTL_SEC
STATE_FILE = _l.STATE_FILE
META_FILE = _l.META_FILE
LOCK_FILE = _l.LOCK_FILE
STATES = _l.STATES
TERMINAL_STATUSES = _l.TERMINAL_STATUSES
FsmError = _l.FsmError

_DETACH_WRAPPER = "\n".join((
    "import json, os, subprocess, uuid",
    "cmd = os.environ.pop('RDS_DETACH_CMD')",
    "rdir = os.environ['RDS_RUN_DIR']",
    "ftok = os.environ['RDS_FENCING_TOKEN']",
    "cs = os.environ.get('ComSpec') or 'cmd.exe'",
    "pcmd = ('\"' + cs + '\" /d /s /c \"' + cmd + '\"') if os.name == 'nt' else ['/bin/sh', '-c', cmd]",
    "try: rc = int(subprocess.Popen(pcmd, shell=False).wait())",
    "except OSError: rc = 127",
    "tmp = os.path.join(rdir, '.exit_code.' + str(os.getpid()) + '.' + uuid.uuid4().hex[:6] + '.tmp')",
    "dst = os.path.join(rdir, '.exit_code.json')",
    "with open(tmp, 'w', encoding='utf-8', newline='\\n') as fh: fh.write(json.dumps({'fencing_token': ftok, 'rc': rc}) + '\\n'); fh.flush(); os.fsync(fh.fileno())",
    "os.replace(tmp, dst)",
))


def _verify_spec_sha(run_dir: Path, eff_root: Path | None, expected_sha: str | None = None) -> tuple[bool, dict[str, Any], list[str]]:
    ver = _prog.verify_run_spec(run_dir, root=eff_root)
    ok, errs = bool(ver.get("ok")), list(ver.get("errors") or [])
    if expected_sha and ok and ver.get("sha256") != expected_sha:
        ok, errs = False, [*errs, "run_spec sha256 changed after sealing"]
    return ok, ver, errs


def _require_active(rdir: Path, *, fencing_token: str | None = None, action: str = "operate on") -> dict[str, Any]:
    if not (rdir / STATE_FILE).is_file():
        raise FsmError("UNVERIFIABLE_INTEGRITY", f"missing {STATE_FILE} in {rdir}")
    st = _l._read_json_strict(rdir / STATE_FILE)
    if st.get("state") != "ACTIVE":
        raise FsmError("ILLEGAL_TRANSITION", f"cannot {action} run in state {st.get('state')!r}")
    if fencing_token is not None and str(fencing_token) != str(st.get("fencing_token") or ""):
        raise FsmError("FENCING_TOKEN_MISMATCH", "fencing_token does not match active run receipt")
    return st


def _clean_overrides(overrides: list[str] | str | None) -> list[str]:
    return [str(x).strip() for x in ([overrides] if isinstance(overrides, str) else list(overrides or [])) if str(x).strip()]


_kill_process_tree = _l._kill_process_tree


def _lease_path_for(eff_root: Path, lease_store: Path | str | None) -> Path:
    return Path(lease_store).expanduser().resolve() if lease_store is not None else (eff_root / ".rds" / "run_leases.json")


def seal_run(
    run_dir: Path | str, *, proposition: str, pass_line: str, falsify_line: str, command: str = "",
    eval_files: list[Path | str] | None = None, repo_root: Path | str | None = None, goal_link: str = "",
    intent: str = "ceiling_lift", stage: str = "", degraded_from: str = "",
    proofline_ratio: float | None = None, est_total_min: float | None = None, shortcut_ok: bool | None = None,
    overrides: list[str] | str | None = None, force: bool = False, strict: bool = False,
    run_id: str = "", expected_lift: str = "",
) -> dict[str, Any]:
    rdir = Path(run_dir).expanduser().resolve()
    try:
        pr_val, et_val = _l._validate_proofline_inputs(proofline_ratio, est_total_min)
        clean_ov = _clean_overrides(overrides)
        advisories = _l._build_seal_advisories(pr_val=pr_val, et_val=et_val, shortcut_ok=shortcut_ok, strict=strict, overridden=bool(clean_ov))
        if strict and advisories and not clean_ov:
            msgs = [a["message"] for a in advisories]
            raise FsmError("STRICT_ADVISORY_BLOCK", "strict mode blocked soft advisories: " + "; ".join(msgs), errors=msgs)
        with _l._file_lock(rdir / LOCK_FILE):
            if (rdir / META_FILE).exists():
                raise FsmError("ILLEGAL_TRANSITION", f"cannot seal run with existing {META_FILE}")
            if (rdir / STATE_FILE).is_file():
                cur_st = str(_l._read_json_strict(rdir / STATE_FILE).get("state") or "")
                if cur_st in ("ACTIVE", "TERMINAL") or (cur_st == "SEALED" and not force):
                    raise FsmError("ILLEGAL_TRANSITION", f"cannot seal run in state {cur_st}")
            eff_root = _l._infer_project_root(rdir, repo_root=repo_root)
            rid = (run_id or rdir.name).strip() or "run"
            try:
                sealed = _prog.seal_run_spec(
                    rdir, run_id=rid, proposition=proposition, pass_line=pass_line, falsify_line=falsify_line,
                    command=command, repo_root=eff_root, proofline_ratio=pr_val, est_total_min=et_val,
                    eval_files=[Path(p) for p in eval_files] if eval_files else None,
                    goal_link=goal_link, intent=intent, expected_lift=expected_lift,
                    degraded_from=degraded_from, stage=stage, force=force,
                )
            except (FileExistsError, FileNotFoundError, ValueError) as exc:
                raise FsmError("ILLEGAL_TRANSITION" if isinstance(exc, FileExistsError) else "SEAL_INTEGRITY_FAILED", str(exc)) from exc
            ok, ver, errs = _verify_spec_sha(rdir, eff_root)
            if not ok:
                raise FsmError("SEAL_INTEGRITY_FAILED", "post-seal verification failed", errors=errs)
            payload, now_iso = ver["payload"], _l._iso(time.time())
            state_obj = _l._make_state(
                run_id=str(payload.get("run_id") or rid), state="SEALED", spec_sha256=ver["sha256"],
                eval_hash=payload.get("eval_hash"), repo_root=str(eff_root), command=str(payload.get("command") or ""),
                sealed_at=str(payload.get("sealed_at") or now_iso), advisories=advisories, overrides=clean_ov, updated_at=now_iso,
            )
            _l._atomic_write_json(rdir / STATE_FILE, state_obj)
            return {
                "ok": True,
                "rc": 0,
                "state": "SEALED",
                "run_id": state_obj["run_id"],
                "run_dir": str(rdir),
                "spec": sealed["spec"],
                "spec_sha256": ver["sha256"],
                "advisories": advisories,
                "overrides": clean_ov,
                "run_state": state_obj,
            }
    except FsmError as exc:
        return exc.to_dict(run_dir=str(rdir))


def exec_run(
    run_dir: Path | str, *, command: str | None = None, detach: bool = False,
    timeout_sec: float | None = None, ttl_sec: int = DEFAULT_TTL_SEC,
    resource_key: str = "local:default", owner: str = "", repo_root: Path | str | None = None,
    lease_store: Path | str | None = None, seal_kwargs: dict[str, Any] | None = None,
    env_extra: dict[str, Any] | None = None, resume: bool = False,
    overrides: list[str] | str | None = None, strict: bool = False,
    now: float | None = None, pid_alive_fn: Callable[[int], bool] | None = None,
) -> dict[str, Any]:
    rdir = Path(run_dir).expanduser().resolve()
    spec_path, state_path, meta_path = rdir / "run_spec.sealed.json", rdir / STATE_FILE, rdir / META_FILE
    try:
        extra_ov = _clean_overrides(overrides)
        if not spec_path.is_file() and not state_path.is_file() and not meta_path.exists() and seal_kwargs is not None:
            sk = dict(seal_kwargs)
            if command and not str(sk.get("command") or "").strip():
                sk["command"] = command
            if repo_root is not None and sk.get("repo_root") is None:
                sk["repo_root"] = repo_root
            if extra_ov and not sk.get("overrides"):
                sk["overrides"] = extra_ov
            if strict and "strict" not in sk:
                sk["strict"] = strict
            sres = seal_run(rdir, **sk)
            if not sres.get("ok"):
                return sres
        cur_now = _l._now_ts(now)
        with _l._file_lock(rdir / LOCK_FILE, pid_alive_fn=pid_alive_fn):
            cur_state = _l._read_json_strict(state_path) if state_path.is_file() else None
            if cur_state is None and meta_path.exists():
                raise FsmError("UNVERIFIABLE_INTEGRITY", f"{META_FILE} exists without {STATE_FILE}")
            if repo_root is not None:
                v_root = Path(repo_root).expanduser().resolve()
            elif cur_state and str(cur_state.get("repo_root") or "").strip():
                v_root = Path(str(cur_state["repo_root"])).expanduser().resolve()
            else:
                v_root = None
            ok, ver, errs = _verify_spec_sha(rdir, v_root, (cur_state or {}).get("spec_sha256"))
            if not ok:
                raise FsmError("SEAL_INTEGRITY_FAILED", "pre-launch sealed spec/eval verification failed", errors=errs or ["verification failed"])
            payload, spec_sha = ver["payload"], ver["sha256"]
            eff_root = _l._infer_project_root(rdir, repo_root=repo_root, hint=payload)
            if cur_state is not None:
                st = str(cur_state.get("state") or "")
                if st not in STATES or st == "TERMINAL" or (st == "ACTIVE" and not resume):
                    raise FsmError("ILLEGAL_TRANSITION", f"illegal transition {st!r} -> ACTIVE")
                if st == "ACTIVE" and not _l._lease_dead(cur_state, now_ts=cur_now, pid_alive_fn=pid_alive_fn)[0]:
                    raise FsmError("LEASE_CONFLICT", f"active attempt PID {cur_state.get('pid')} still live")
                if strict and cur_state.get("advisories") and not (cur_state.get("overrides") or extra_ov):
                    raise FsmError("STRICT_ADVISORY_BLOCK", "strict mode blocked un-overridden soft advisories")
                attempt, advisories = int(cur_state.get("attempt") or 0) + 1, list(cur_state.get("advisories") or [])
                merged_ov = list(dict.fromkeys([*list(cur_state.get("overrides") or []), *extra_ov]))
            else:
                attempt, advisories, merged_ov = 1, [], extra_ov
            sealed_cmd = str(payload.get("command") or "").strip()
            if isinstance(command, (list, tuple)):
                req_cmd = subprocess.list2cmdline(command) if os.name == "nt" else " ".join(str(x) for x in command)
            else:
                req_cmd = str(command or "").strip()
            if sealed_cmd and req_cmd and req_cmd != sealed_cmd:
                raise FsmError("SEAL_INTEGRITY_FAILED", "exec command does not match sealed run_spec command")
            eff_cmd = req_cmd or sealed_cmd
            if not eff_cmd:
                raise FsmError("UNVERIFIABLE_INTEGRITY", "no command specified")
            run_id = str((cur_state or {}).get("run_id") or payload.get("run_id") or rdir.name)
            lease_path = _lease_path_for(eff_root, lease_store)
            lease = _l._acquire_lease(
                lease_path, run_id=run_id, run_dir=rdir, resource_key=resource_key,
                owner=owner, attempt=attempt, ttl_sec=ttl_sec, now_ts=cur_now,
                pid_alive_fn=pid_alive_fn,
            )
            ftok, now_iso = lease["lease_token"], _l._iso(cur_now)
            if detach:
                with contextlib.suppress(OSError):
                    (rdir / ".exit_code.json").unlink(missing_ok=True)
            env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "RDS_RUN_DIR": str(rdir), "RDS_RUN_ID": run_id, "RDS_FENCING_TOKEN": ftok, "RDS_ATTEMPT": str(attempt)}
            if detach:
                env["RDS_DETACH_CMD"] = eff_cmd
            if env_extra:
                env.update({str(k): str(v) for k, v in env_extra.items()})
            out_fh = err_fh = None
            try:
                out_fh, err_fh = open(rdir / "run.stdout.log", "ab"), open(rdir / "run.stderr.log", "ab")
                if detach:
                    pcmd: list[str] | str = [sys.executable, "-E", "-s", "-X", "utf8", "-B", "-c", _DETACH_WRAPPER]
                elif os.name == "nt":
                    cs = os.environ.get("ComSpec") or "cmd.exe"
                    pcmd = f'"{cs}" /d /s /c "{eff_cmd}"'
                else:
                    pcmd = ["/bin/sh", "-c", eff_cmd]
                pkw: dict[str, Any] = (
                    {"creationflags": _l._WIN_NO_WINDOW | _l._WIN_NEW_GROUP}
                    if os.name == "nt"
                    else {"start_new_session": True}
                )
                proc = subprocess.Popen(
                    pcmd,
                    cwd=str(eff_root if eff_root.is_dir() else rdir),
                    stdout=out_fh,
                    stderr=err_fh,
                    stdin=subprocess.DEVNULL,
                    shell=False,
                    env=env,
                    **pkw,
                )
            except OSError as exc:
                if out_fh:
                    out_fh.close()
                if err_fh:
                    err_fh.close()
                _l._release_lease(lease_path, ftok, pid_alive_fn=pid_alive_fn)
                raise FsmError("SPAWN_FAILED", f"spawn failed: {exc}", rc=1) from exc
            cpid, cstart = int(proc.pid), _l._proc_info(int(proc.pid))[1]
            active_state = _l._make_state(
                cur_state,
                run_id=run_id,
                state="ACTIVE",
                spec_sha256=spec_sha,
                eval_hash=payload.get("eval_hash"),
                repo_root=str(eff_root),
                attempt=attempt,
                fencing_token=ftok,
                lease_token=ftok,
                resource_key=lease["resource_key"],
                owner=lease["owner"],
                executor="detached" if detach else "local",
                host=lease["host"],
                pid=cpid,
                process_start_time=cstart,
                command=eff_cmd,
                ttl_sec=lease["ttl_sec"],
                sealed_at=str((cur_state or {}).get("sealed_at") or payload.get("sealed_at") or now_iso),
                started_at=now_iso,
                expires_at=lease["expires_at"],
                heartbeat_at=now_iso,
                ended_at="",
                terminal_status="",
                rc=None,
                eval_intact=True,
                advisories=advisories,
                overrides=merged_ov,
                updated_at=now_iso,
            )
            try:
                def _stamp(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], None, bool]:
                    dirty = False
                    for rec in rows:
                        if rec.get("lease_token") == ftok:
                            rec.update(pid=cpid, process_start_time=cstart, heartbeat_at=now_iso)
                            dirty = True
                    return rows, None, dirty

                _l._mutate_leases(lease_path, _stamp, pid_alive_fn=pid_alive_fn)
                _l._atomic_write_json(state_path, active_state)
            except BaseException:
                _l._kill_process_tree(cpid)
                out_fh.close()
                err_fh.close()
                _l._release_lease(lease_path, ftok, pid_alive_fn=pid_alive_fn)
                raise

        if detach:
            out_fh.close()
            err_fh.close()
            return {
                "ok": True,
                "rc": 0,
                "state": "ACTIVE",
                "executor": "detached",
                "run_id": run_id,
                "run_dir": str(rdir),
                "pid": cpid,
                "process_start_time": cstart,
                "attempt": attempt,
                "fencing_token": ftok,
                "lease_token": ftok,
                "resource_key": lease["resource_key"],
                "run_state": active_state,
            }

        timed_out, proc_rc, eff_ttl = False, 1, int(lease["ttl_sec"])
        renew_every, last_renew = max(1.0, min(60.0, eff_ttl / 3.0)), time.monotonic()
        wait_dl = None if timeout_sec is None else (time.monotonic() + max(0.05, float(timeout_sec)))
        try:
            while True:
                step_t = renew_every if wait_dl is None else min(renew_every, max(0.0, wait_dl - time.monotonic()))
                try:
                    proc_rc = int(proc.wait(timeout=step_t))
                    break
                except subprocess.TimeoutExpired:
                    if wait_dl is not None and time.monotonic() >= wait_dl:
                        raise
                    if now is None and (time.monotonic() - last_renew) >= renew_every:
                        _l._renew_lease_best_effort(rdir, lease_path, ftok, ttl_sec=eff_ttl, pid_alive_fn=pid_alive_fn)
                        last_renew = time.monotonic()
        except subprocess.TimeoutExpired:
            timed_out, proc_rc = True, 124
            _l._kill_process_tree(cpid)
            with contextlib.suppress(Exception):
                proc.wait(timeout=3)
        except BaseException:
            _l._kill_process_tree(cpid)
            _l._release_lease(lease_path, ftok, pid_alive_fn=pid_alive_fn)
            raise
        finally:
            out_fh.close()
            err_fh.close()

        end_ts = cur_now if now is not None else time.time()
        eval_intact, _, post_errors = _verify_spec_sha(rdir, eff_root, spec_sha)
        t_status, exit_rc, reason = _l._classify_terminal(eval_intact, proc_rc, timed_out=timed_out, timeout_sec=timeout_sec)
        with _l._file_lock(rdir / LOCK_FILE, pid_alive_fn=pid_alive_fn):
            try:
                st_cur = _require_active(rdir, fencing_token=ftok, action="finalize")
            except FsmError:
                _l._release_lease(lease_path, ftok, pid_alive_fn=pid_alive_fn)
                raise FsmError("FENCING_TOKEN_MISMATCH", "run was reaped or superseded before completion")
            end_st, meta = _l._write_terminal_locked(
                rdir, st_cur, rc=exit_rc, terminal_status=t_status, eval_intact=eval_intact,
                lease_path=lease_path, now_ts=end_ts, reason=reason, errors=post_errors,
                require_lease=True, pid_alive_fn=pid_alive_fn,
            )
        return _l._term_res(
            rdir, end_st, meta, ok=(exit_rc == 0), rc=exit_rc,
            code="" if exit_rc == 0 else ("EVAL_TAMPERED" if not eval_intact else t_status.upper()),
            errors=post_errors,
        )
    except FsmError as exc:
        return exc.to_dict(run_dir=str(rdir))


def start_run(run_dir: Path | str, **kwargs: Any) -> dict[str, Any]:
    return exec_run(run_dir, **{**kwargs, "detach": True})


def heartbeat_run(
    run_dir: Path | str, *, repo_root: Path | str | None = None,
    lease_store: Path | str | None = None, fencing_token: str | None = None,
    ttl_sec: int | None = None, now: float | None = None,
    pid_alive_fn: Callable[[int], bool] | None = None,
) -> dict[str, Any]:
    rdir = Path(run_dir).expanduser().resolve()
    try:
        cur_now = _l._now_ts(now)
        with _l._file_lock(rdir / LOCK_FILE, pid_alive_fn=pid_alive_fn):
            st_cur = _require_active(rdir, fencing_token=fencing_token, action="heartbeat")
            eff_root = _l._infer_project_root(rdir, repo_root=repo_root, hint=st_cur)
            lease_path = _lease_path_for(eff_root, lease_store)
            _l._verify_active_lease(lease_path, st_cur, now_ts=cur_now, pid_alive_fn=pid_alive_fn)
            eff_ttl = max(1, int(ttl_sec if ttl_sec is not None else (st_cur.get("ttl_sec") or DEFAULT_TTL_SEC)))
            now_iso, exp_iso = _l._iso(cur_now), _l._iso(cur_now + eff_ttl)

            def _op(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], bool, bool]:
                for rec in rows:
                    if _l._lease_matches(rec, st_cur):
                        rec.update(ttl_sec=eff_ttl, heartbeat_at=now_iso, expires_at=exp_iso)
                        return rows, True, True
                return rows, False, False

            if not _l._mutate_leases(lease_path, _op, pid_alive_fn=pid_alive_fn):
                raise FsmError("FENCING_TOKEN_MISMATCH", "active lease missing during heartbeat")
            new_state = {**st_cur, "ttl_sec": eff_ttl, "heartbeat_at": now_iso, "expires_at": exp_iso, "updated_at": now_iso}
            _l._atomic_write_json(rdir / STATE_FILE, new_state)
        return {
            "ok": True,
            "rc": 0,
            "state": "ACTIVE",
            "run_id": new_state["run_id"],
            "run_dir": str(rdir),
            "fencing_token": new_state["fencing_token"],
            "heartbeat_at": now_iso,
            "expires_at": exp_iso,
            "ttl_sec": eff_ttl,
        }
    except FsmError as exc:
        return exc.to_dict(run_dir=str(rdir))


def finish_run(
    run_dir: Path | str, *, rc: int | None = None, repo_root: Path | str | None = None,
    lease_store: Path | str | None = None, fencing_token: str | None = None,
    force_kill: bool = False, pid_alive_fn: Callable[[int], bool] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    rdir = Path(run_dir).expanduser().resolve()
    try:
        cur_now = _l._now_ts(now)
        with _l._file_lock(rdir / LOCK_FILE, pid_alive_fn=pid_alive_fn):
            st_cur, killed = _require_active(rdir, fencing_token=fencing_token, action="finish"), False
            eff_root = _l._infer_project_root(rdir, repo_root=repo_root, hint=st_cur)
            lease_path = _lease_path_for(eff_root, lease_store)
            _l._verify_active_lease(lease_path, st_cur, now_ts=cur_now, pid_alive_fn=pid_alive_fn)
            if _l._local_pid_alive(st_cur, pid_alive_fn=pid_alive_fn):
                if not force_kill or _l._kill_process_tree(int(st_cur["pid"]))[1]:
                    raise FsmError("PROCESS_STILL_RUNNING", f"detached process {st_cur.get('pid')} still running")
                killed = True
            if rc is not None:
                if isinstance(rc, bool) or not isinstance(rc, int):
                    raise FsmError("UNVERIFIABLE_INTEGRITY", f"invalid rc: {rc!r}")
                eff_rc = int(rc)
            elif killed:
                eff_rc = 137
            else:
                ec_path = rdir / ".exit_code.json"
                if not ec_path.is_file() or ec_path.is_symlink():
                    raise FsmError("UNVERIFIABLE_INTEGRITY", "missing detached .exit_code.json")
                ec_obj = _l._read_json_strict(ec_path)
                if ec_obj.get("fencing_token") != st_cur.get("fencing_token") or not isinstance(ec_obj.get("rc"), int) or isinstance(ec_obj.get("rc"), bool):
                    raise FsmError("UNVERIFIABLE_INTEGRITY", "detached .exit_code.json invalid")
                eff_rc = int(ec_obj["rc"])
            eval_intact, _, post_errors = _verify_spec_sha(rdir, eff_root, st_cur.get("spec_sha256"))
            t_status, out_rc, reason = _l._classify_terminal(eval_intact, eff_rc, killed=killed)
            end_st, meta = _l._write_terminal_locked(
                rdir, st_cur, rc=out_rc, terminal_status=t_status, eval_intact=eval_intact,
                lease_path=lease_path, now_ts=cur_now, reason=reason, errors=post_errors,
                require_lease=True, pid_alive_fn=pid_alive_fn,
            )
        ok = bool(eval_intact and out_rc == 0)
        return _l._term_res(
            rdir, end_st, meta, ok=ok, rc=(1 if not eval_intact else out_rc),
            code="" if ok else ("EVAL_TAMPERED" if not eval_intact else t_status.upper()),
            errors=post_errors,
        )
    except FsmError as exc:
        return exc.to_dict(run_dir=str(rdir))


def attach_run(
    run_dir: Path | str, *, repo_root: Path | str | None = None,
    lease_store: Path | str | None = None, fencing_token: str | None = None,
    timeout_sec: float | None = None, poll_sec: float = 0.2,
    pid_alive_fn: Callable[[int], bool] | None = None,
) -> dict[str, Any]:
    rdir = Path(run_dir).expanduser().resolve()
    try:
        st = _require_active(rdir, fencing_token=fencing_token, action="attach to")
        eff_root = _l._infer_project_root(rdir, repo_root=repo_root, hint=st)
        lease_path = _lease_path_for(eff_root, lease_store)
        eff_ttl = max(1, int(st.get("ttl_sec") or DEFAULT_TTL_SEC))
        renew_every, last_renew = max(1.0, min(60.0, eff_ttl / 3.0)), time.monotonic()
        deadline = None if timeout_sec is None else (time.monotonic() + max(0.05, float(timeout_sec)))
        while _l._process_matches(st.get("pid"), st.get("process_start_time"), pid_alive_fn=pid_alive_fn)[0]:
            if deadline is not None and time.monotonic() >= deadline:
                return {"ok": False, "rc": 124, "code": "ATTACH_TIMEOUT", "state": "ACTIVE", "run_dir": str(rdir)}
            if (time.monotonic() - last_renew) >= renew_every:
                _l._renew_lease_best_effort(rdir, lease_path, str(st.get("fencing_token") or ""), ttl_sec=eff_ttl, pid_alive_fn=pid_alive_fn)
                last_renew = time.monotonic()
            time.sleep(max(0.02, float(poll_sec)))
        return finish_run(rdir, repo_root=repo_root, lease_store=lease_store, fencing_token=st.get("fencing_token"), pid_alive_fn=pid_alive_fn)
    except FsmError as exc:
        return exc.to_dict(run_dir=str(rdir))


def inspect_run(
    run_dir: Path | str, *, repo_root: Path | str | None = None,
    pid_alive_fn: Callable[[int], bool] | None = None, now: float | None = None,
    strict: bool = False,
) -> dict[str, Any]:
    rdir = Path(run_dir).expanduser().resolve()
    try:
        if not (rdir / STATE_FILE).is_file():
            raise FsmError("UNVERIFIABLE_INTEGRITY", f"missing {STATE_FILE} in {rdir}")
        st = _l._read_json_strict(rdir / STATE_FILE)
        if st.get("state") not in STATES:
            raise FsmError("ILLEGAL_TRANSITION", f"invalid state: {st.get('state')!r}")
        meta = _l._read_json_strict(rdir / META_FILE) if (rdir / META_FILE).is_file() else None
        eff_root = _l._infer_project_root(rdir, repo_root=repo_root, hint=st)
        spec_intact, _, errs = _verify_spec_sha(rdir, eff_root, st.get("spec_sha256"))
        reapable, reap_reason = (
            _l._lease_dead(st, now_ts=_l._now_ts(now), pid_alive_fn=pid_alive_fn)
            if st["state"] == "ACTIVE"
            else (False, "")
        )
        pid_alive = (
            _l._process_matches(st.get("pid"), st.get("process_start_time"), pid_alive_fn=pid_alive_fn)[0]
            if (st["state"] == "ACTIVE" and st.get("pid") is not None)
            else None
        )
        calibrated, advisories = (rdir / "calibration.json").is_file(), list(st.get("advisories") or [])
        if st["state"] == "TERMINAL" and not calibrated and not any(a.get("code") == "UNCALIBRATED_RUN" for a in advisories):
            advisories.append({"code": "UNCALIBRATED_RUN", "message": "Terminal run lacks calibration.json receipt."})
        ok = spec_intact and not (strict and any(not a.get("overridden") for a in advisories))
        return {
            "ok": ok,
            "rc": 0 if ok else 1,
            "run_id": st.get("run_id") or rdir.name,
            "run_dir": str(rdir),
            "state": st["state"],
            "terminal_status": st.get("terminal_status") or "",
            "spec_intact": spec_intact,
            "calibrated": calibrated,
            "pid_alive": pid_alive,
            "reapable": reapable,
            "reap_reason": reap_reason,
            "advisories": advisories,
            "overrides": list(st.get("overrides") or []),
            "errors": errs,
            "run_state": st,
            "run_meta": meta,
        }
    except FsmError as exc:
        return exc.to_dict(run_dir=str(rdir))


def reap_runs(
    runs_root_or_dir: Path | str, *, lease_store: Path | str | None = None,
    now: Any = None, pid_alive_fn: Callable[[int], bool] | None = None,
    kill_expired: bool = False,
) -> dict[str, Any]:
    target = Path(runs_root_or_dir).expanduser().resolve()
    try:
        cur_now = _l._now_ts(now)
        if (target / STATE_FILE).is_file() and not (target / STATE_FILE).is_symlink():
            cands = [target]
        elif target.is_dir():
            cands = [sp.parent for sp in sorted(target.rglob(STATE_FILE)) if not sp.is_symlink()]
        else:
            cands = []
        reaped, active, skipped = [], [], []
        for rdir in cands:
            try:
                if _l._read_json_strict(rdir / STATE_FILE).get("state") != "ACTIVE":
                    skipped.append(str(rdir))
                    continue
            except FsmError:
                skipped.append(str(rdir))
                continue
            with _l._file_lock(rdir / LOCK_FILE, pid_alive_fn=pid_alive_fn):
                st_cur = _l._read_json_strict(rdir / STATE_FILE)
                if st_cur.get("state") != "ACTIVE":
                    skipped.append(str(rdir))
                    continue
                should_reap, reason = _l._lease_dead(st_cur, now_ts=cur_now, pid_alive_fn=pid_alive_fn)
                if not should_reap:
                    active.append(str(st_cur.get("run_id") or rdir.name))
                    continue
                if reason != "ttl_expired" and _l._has_valid_exit_receipt(st_cur, run_dir_override=rdir):
                    skipped.append(str(rdir))
                    continue
                if reason == "ttl_expired" and _l._local_pid_alive(st_cur, pid_alive_fn=pid_alive_fn):
                    if not kill_expired or (pid_alive_fn is None and _l._kill_process_tree(st_cur.get("pid"))[1]):
                        active.append(str(st_cur.get("run_id") or rdir.name))
                        continue
                eff_root = _l._infer_project_root(rdir, hint=st_cur)
                lpath = _lease_path_for(eff_root, lease_store)
                eval_intact, _, errs = _verify_spec_sha(rdir, eff_root, st_cur.get("spec_sha256"))
                end_st, meta = _l._write_terminal_locked(
                    rdir, st_cur, rc=None, terminal_status="abandoned", eval_intact=eval_intact,
                    lease_path=lpath, now_ts=cur_now, reason=reason, errors=errs, pid_alive_fn=pid_alive_fn,
                )
                reaped.append({"run_id": end_st["run_id"], "run_dir": str(rdir), "reason": reason, "run_meta": meta})
        return {"ok": True, "rc": 0, "reaped": reaped, "count": len(reaped), "active": active, "skipped": skipped, "pruned_leases": 0}
    except FsmError as exc:
        return exc.to_dict(target=str(target))


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="rds program run", description="3-state crash-safe experiment runtime FSM.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("seal", "exec", "start", "attach", "heartbeat", "finish", "status", "inspect", "reap"):
        p = sub.add_parser(name)
        p.add_argument("runs_root" if name == "reap" else "run_dir", type=Path)
        p.add_argument("--json", action="store_true")
        if name != "reap":
            p.add_argument("--repo-root", type=Path, default=None)
        if name in ("exec", "start", "attach", "heartbeat", "finish", "reap"):
            p.add_argument("--lease-store", type=Path, default=None)
        if name in ("seal", "exec", "start"):
            req = name == "seal"
            p.add_argument("--command", default="" if req else None)
            p.add_argument("--run-id", default="")
            p.add_argument("--proposition", required=req, default="")
            p.add_argument("--pass-line", required=req, default="")
            p.add_argument("--falsify-line", required=req, default="")
            p.add_argument("--eval-file", action="append", type=Path, default=[])
            p.add_argument("--goal-link", default="")
            p.add_argument("--intent", choices=_prog.VALID_RUN_INTENTS, default="ceiling_lift")
            p.add_argument("--expected-lift", default="")
            p.add_argument("--stage", default="")
            p.add_argument("--degraded-from", default="")
            p.add_argument("--proofline-ratio", type=float, default=None)
            p.add_argument("--est-total-min", type=float, default=None)
            p.add_argument("--shortcut-ok", choices=("true", "false"), default=None)
            p.add_argument("--override", action="append", default=[])
            p.add_argument("--strict", action="store_true")
            if req:
                p.add_argument("--force", action="store_true")
            else:
                if name == "exec":
                    p.add_argument("--detach", action="store_true")
                p.add_argument("--resume", action="store_true")
                p.add_argument("--timeout-sec", type=float, default=None)
                p.add_argument("--ttl-sec", type=int, default=DEFAULT_TTL_SEC)
                p.add_argument("--resource-key", default="local:default")
                p.add_argument("--owner", default="")
                p.add_argument("--env", action="append", default=[])
        elif name in ("attach", "heartbeat", "finish"):
            p.add_argument("--fencing-token", default=None)
            if name == "attach":
                p.add_argument("--timeout-sec", type=float, default=None)
                p.add_argument("--poll-sec", type=float, default=0.2)
            elif name == "heartbeat":
                p.add_argument("--ttl-sec", type=int, default=None)
            else:
                p.add_argument("--rc", type=int, default=None)
                p.add_argument("--force-kill", action="store_true")
        elif name in ("status", "inspect"):
            p.add_argument("--strict", action="store_true")
        else:
            p.add_argument("--now", type=float, default=None)
            p.add_argument("--kill-expired", action="store_true")
    return ap


def main(argv: list[str] | None = None) -> int:
    a = build_parser().parse_args(argv)
    if a.cmd == "seal":
        res = seal_run(
            a.run_dir,
            proposition=a.proposition,
            pass_line=a.pass_line,
            falsify_line=a.falsify_line,
            command=a.command or "",
            eval_files=a.eval_file or None,
            repo_root=a.repo_root,
            goal_link=a.goal_link,
            intent=a.intent,
            stage=a.stage,
            degraded_from=a.degraded_from,
            proofline_ratio=a.proofline_ratio,
            est_total_min=a.est_total_min,
            shortcut_ok=None if a.shortcut_ok is None else (a.shortcut_ok == "true"),
            overrides=a.override,
            force=a.force,
            strict=a.strict,
            run_id=a.run_id,
            expected_lift=a.expected_lift,
        )
    elif a.cmd in ("exec", "start"):
        sk = (
            {
                "proposition": a.proposition,
                "pass_line": a.pass_line,
                "falsify_line": a.falsify_line,
                "command": a.command or "",
                "eval_files": a.eval_file or None,
                "repo_root": a.repo_root,
                "goal_link": a.goal_link,
                "intent": a.intent,
                "stage": a.stage,
                "degraded_from": a.degraded_from,
                "proofline_ratio": a.proofline_ratio,
                "est_total_min": a.est_total_min,
                "shortcut_ok": None if a.shortcut_ok is None else (a.shortcut_ok == "true"),
                "overrides": a.override,
                "strict": a.strict,
                "run_id": a.run_id,
                "expected_lift": a.expected_lift,
            }
            if (a.proposition or a.pass_line or a.falsify_line)
            else None
        )
        env_extra = {k.strip(): v for it in a.env if "=" in it for k, v in [it.split("=", 1)]} or None
        res = exec_run(
            a.run_dir,
            command=a.command,
            detach=(a.cmd == "start" or a.detach),
            timeout_sec=a.timeout_sec,
            ttl_sec=a.ttl_sec,
            resource_key=a.resource_key,
            owner=a.owner,
            repo_root=a.repo_root,
            lease_store=a.lease_store,
            seal_kwargs=sk,
            env_extra=env_extra,
            resume=a.resume,
            overrides=a.override,
            strict=a.strict,
        )
    elif a.cmd == "attach":
        res = attach_run(a.run_dir, repo_root=a.repo_root, lease_store=a.lease_store, fencing_token=a.fencing_token, timeout_sec=a.timeout_sec, poll_sec=a.poll_sec)
    elif a.cmd == "heartbeat":
        res = heartbeat_run(a.run_dir, repo_root=a.repo_root, lease_store=a.lease_store, fencing_token=a.fencing_token, ttl_sec=a.ttl_sec)
    elif a.cmd == "finish":
        res = finish_run(a.run_dir, rc=a.rc, repo_root=a.repo_root, lease_store=a.lease_store, fencing_token=a.fencing_token, force_kill=a.force_kill)
    elif a.cmd in ("status", "inspect"):
        res = inspect_run(a.run_dir, repo_root=a.repo_root, strict=a.strict)
    else:
        res = reap_runs(a.runs_root, lease_store=a.lease_store, now=a.now, kill_expired=a.kill_expired)
    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(f"RUN FSM [{'OK' if res.get('ok') else 'ERR'}] {res.get('state') or res.get('code')}")
        if not res.get("ok") and res.get("error"):
            print(f"  ERROR: {res['error']}")
        for adv in res.get("advisories") or []:
            suffix = " (overridden)" if adv.get("overridden") else ""
            print(f"  ADVISORY [{adv.get('code', 'ADVISORY')}]{suffix}: {adv.get('message', '')}")
    return 0 if res.get("ok") else (int(res["rc"]) if res.get("rc") else 1)


if __name__ == "__main__":
    raise SystemExit(main())
