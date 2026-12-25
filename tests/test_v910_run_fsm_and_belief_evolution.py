"""0-token positive & negative mutation suite for RDS v9.1.0 (3-state run FSM, belief evolution, 4-col handoff, status scan)."""

from __future__ import annotations

import ast
import concurrent.futures
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
GATE_SCRIPTS = ROOT / "skills" / "research-gate" / "scripts"
for _p in (SCRIPTS, GATE_SCRIPTS):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import belief_evolution as be  # noqa: E402
import program  # noqa: E402
import rds_status  # noqa: E402
import run_fsm  # noqa: E402


def _py_exec_cmd(script_path: Path) -> str:
    return f'"{sys.executable}" -E -s -X utf8 -B "{script_path}"'


def _run_rds(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    return subprocess.run(
        [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(SCRIPTS / "rds_cli.py"), *args],
        cwd=str(cwd or ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=30,
        check=False,
    )


def _make_project(tmp_path: Path) -> tuple[Path, Path, Path]:
    proj = tmp_path / "proj"
    (proj / ".rds").mkdir(parents=True)
    (proj / "eval").mkdir()
    eval_file = proj / "eval" / "metric.py"
    eval_file.write_text("def score(x):\n    return float(x)\n", encoding="utf-8")
    (proj / "GOAL.md").write_text("# Goal\nAchieve >= 0.90 accuracy on benchmark.\n", encoding="utf-8")
    (proj / "STATUS.md").write_text("# Status\nActive v9.1.0 test workspace.\n", encoding="utf-8")
    leases = proj / ".rds" / "run_leases.json"
    return proj, eval_file, leases


def _base_seal_kwargs(eval_file: Path, proj: Path, **extra) -> dict:
    return {
        "proposition": "P1",
        "pass_line": "acc >= 0.90",
        "falsify_line": "acc < 0.80",
        "eval_files": [eval_file],
        "repo_root": proj,
        **extra,
    }


# ---------------------------------------------------------------------------
# 1. run_fsm: 3-state crash-safe experiment runtime receipt FSM
# ---------------------------------------------------------------------------


def test_run_fsm_sync_auto_seal_exec_terminal_and_lease_release(tmp_path: Path) -> None:
    proj, eval_file, leases = _make_project(tmp_path)
    rdir = proj / "runs" / "r_sync_ok"
    marker = proj / "ran_sync.txt"
    worker = tmp_path / "ok_worker.py"
    worker.write_text(
        f"import os, pathlib\npathlib.Path({str(marker)!r}).write_text(os.environ.get('RDS_FENCING_TOKEN', ''), encoding='utf-8')\nprint('sync-ok')\n",
        encoding="utf-8",
    )

    res = run_fsm.exec_run(
        rdir,
        command=_py_exec_cmd(worker),
        repo_root=proj,
        lease_store=leases,
        resource_key="local:gpu0",
        owner="tester",
        seal_kwargs=_base_seal_kwargs(eval_file, proj),
    )
    assert res["ok"] is True and res["rc"] == 0
    assert res["state"] == "TERMINAL" and res["terminal_status"] == "succeeded"
    assert res["eval_intact"] is True and res["lease_released"] is True
    assert (rdir / "run_spec.sealed.json").is_file()
    assert (rdir / "run_state.json").is_file()
    assert (rdir / "run_meta.json").is_file()
    assert marker.read_text(encoding="utf-8") == res["fencing_token"]

    meta = json.loads((rdir / "run_meta.json").read_text(encoding="utf-8"))
    assert meta["terminal_status"] == "succeeded" and meta["rc"] == 0 and meta["lease_released"] is True
    assert json.loads(leases.read_text(encoding="utf-8")) == []

    insp_before = run_fsm.inspect_run(rdir, repo_root=proj)
    assert insp_before["ok"] is True and insp_before["state"] == "TERMINAL" and insp_before["calibrated"] is False
    assert any(a.get("code") == "UNCALIBRATED_RUN" for a in insp_before["advisories"])

    (rdir / "calibration.json").write_text(json.dumps({"ok": True, "status": "confirmed"}), encoding="utf-8")
    insp_after = run_fsm.inspect_run(rdir, repo_root=proj)
    assert insp_after["calibrated"] is True
    assert not any(a.get("code") == "UNCALIBRATED_RUN" for a in insp_after["advisories"])


def test_run_fsm_detach_active_finish_exit_integrity_and_force_kill(tmp_path: Path) -> None:
    proj, eval_file, leases = _make_project(tmp_path)

    # (a) Positive detached lifecycle: ACTIVE -> wait -> finish -> TERMINAL (succeeded)
    rdir = proj / "runs" / "r_detach_ok"
    quick = tmp_path / "quick_worker.py"
    quick.write_text("import time; time.sleep(0.15); print('detached-done')\n", encoding="utf-8")
    start_res = run_fsm.exec_run(
        rdir,
        command=_py_exec_cmd(quick),
        detach=True,
        repo_root=proj,
        lease_store=leases,
        resource_key="local:cpu0",
        seal_kwargs=_base_seal_kwargs(eval_file, proj),
    )
    assert start_res["ok"] is True and start_res["state"] == "ACTIVE" and start_res["executor"] == "detached"
    assert isinstance(start_res["pid"], int) and start_res["pid"] > 0
    assert len(json.loads(leases.read_text(encoding="utf-8"))) == 1

    fin_res = run_fsm.attach_run(
        rdir,
        repo_root=proj,
        lease_store=leases,
        fencing_token=start_res["fencing_token"],
        timeout_sec=10.0,
        poll_sec=0.05,
    )
    assert fin_res["ok"] is True and fin_res["rc"] == 0
    assert fin_res["state"] == "TERMINAL" and fin_res["terminal_status"] == "succeeded"
    assert fin_res["lease_released"] is True and (rdir / "run_meta.json").is_file()
    assert json.loads(leases.read_text(encoding="utf-8")) == []

    # (b) H-01 regression: detached non-zero exit (rc=7) MUST NOT silently become succeeded/ok=True
    rdir_fail = proj / "runs" / "r_detach_fail7"
    fail7 = tmp_path / "fail7.py"
    fail7.write_text("import sys; sys.exit(7)\n", encoding="utf-8")
    st_f7 = run_fsm.start_run(
        rdir_fail,
        command=_py_exec_cmd(fail7),
        repo_root=proj,
        lease_store=leases,
        resource_key="local:cpu0",
        seal_kwargs=_base_seal_kwargs(eval_file, proj),
    )
    assert st_f7["ok"] is True
    fin_f7 = run_fsm.attach_run(
        rdir_fail, repo_root=proj, lease_store=leases, fencing_token=st_f7["fencing_token"], timeout_sec=10.0, poll_sec=0.05
    )
    assert fin_f7["ok"] is False and fin_f7["rc"] == 7 and fin_f7["terminal_status"] == "failed" and fin_f7["code"] == "FAILED"
    assert fin_f7["lease_released"] is True

    # (c) H-01 regression: detached process killed externally (missing/corrupt .exit_code.json) -> Exit-1 UNVERIFIABLE_INTEGRITY
    rdir_crash = proj / "runs" / "r_detach_crash"
    sleeper = tmp_path / "sleep_worker.py"
    sleeper.write_text("import time; time.sleep(30)\n", encoding="utf-8")
    st_cr = run_fsm.start_run(
        rdir_crash,
        command=_py_exec_cmd(sleeper),
        repo_root=proj,
        lease_store=leases,
        resource_key="local:cpu1",
        seal_kwargs=_base_seal_kwargs(eval_file, proj),
    )
    assert st_cr["ok"] is True
    run_fsm._kill_process_tree(st_cr["pid"])
    time.sleep(0.1)
    bad_miss = run_fsm.finish_run(rdir_crash, repo_root=proj, lease_store=leases, fencing_token=st_cr["fencing_token"])
    assert bad_miss["ok"] is False and bad_miss["rc"] == 1 and bad_miss["code"] == "UNVERIFIABLE_INTEGRITY"
    (rdir_crash / ".exit_code.json").write_text('{"fencing_token": "ft-wrong", "rc": 0}\n', encoding="utf-8")
    bad_tok_ec = run_fsm.finish_run(rdir_crash, repo_root=proj, lease_store=leases, fencing_token=st_cr["fencing_token"])
    assert bad_tok_ec["ok"] is False and bad_tok_ec["rc"] == 1 and bad_tok_ec["code"] == "UNVERIFIABLE_INTEGRITY"
    assert run_fsm.reap_runs(rdir_crash, lease_store=leases)["count"] == 1

    # (d) Still-running detached worker: finish without force_kill -> Exit-1; with force_kill -> ok=False, rc=137, failed
    rdir_long = proj / "runs" / "r_detach_kill"
    st_long = run_fsm.start_run(
        rdir_long,
        command=_py_exec_cmd(sleeper),
        repo_root=proj,
        lease_store=leases,
        resource_key="local:cpu2",
        seal_kwargs=_base_seal_kwargs(eval_file, proj),
    )
    assert st_long["ok"] is True and st_long["state"] == "ACTIVE"
    try:
        refused = run_fsm.finish_run(rdir_long, repo_root=proj, lease_store=leases, fencing_token=st_long["fencing_token"])
        assert refused["ok"] is False and refused["rc"] == 1 and refused["code"] == "PROCESS_STILL_RUNNING"

        killed = run_fsm.finish_run(
            rdir_long, repo_root=proj, lease_store=leases, fencing_token=st_long["fencing_token"], force_kill=True
        )
        assert killed["ok"] is False and killed["rc"] == 137
        assert killed["state"] == "TERMINAL" and killed["terminal_status"] == "failed" and killed["lease_released"] is True
        assert json.loads(leases.read_text(encoding="utf-8")) == []
    finally:
        run_fsm._kill_process_tree(st_long["pid"])


def test_run_fsm_negative_tamper_before_and_during_exec(tmp_path: Path) -> None:
    proj, eval_file, leases = _make_project(tmp_path)

    # (a) Tamper eval_file BEFORE exec -> Exit-1 SEAL_INTEGRITY_FAILED, never runs (even with --override)
    r_pre = proj / "runs" / "r_pre_tamper"
    ran_flag = tmp_path / "should_not_run.txt"
    noop = tmp_path / "noop.py"
    noop.write_text(f"import pathlib\npathlib.Path({str(ran_flag)!r}).write_text('ran', encoding='utf-8')\n", encoding="utf-8")
    s1 = run_fsm.seal_run(r_pre, command=_py_exec_cmd(noop), **_base_seal_kwargs(eval_file, proj))
    assert s1["ok"] is True

    eval_file.write_text("def score(x):\n    return 999.0  # tampered\n", encoding="utf-8")
    e1 = run_fsm.exec_run(r_pre, repo_root=proj, lease_store=leases, overrides=["ignore_all"])
    assert e1["ok"] is False and e1["rc"] == 1 and e1["code"] == "SEAL_INTEGRITY_FAILED"
    assert not ran_flag.exists() and not (r_pre / "run_meta.json").exists()
    assert json.loads((r_pre / "run_state.json").read_text(encoding="utf-8"))["state"] == "SEALED"

    # (b) Tamper eval_file DURING exec -> TERMINAL (tampered) + Exit-1 + lease released
    eval_file.write_text("def score(x):\n    return float(x)\n", encoding="utf-8")
    r_mid = proj / "runs" / "r_mid_tamper"
    tamperer = tmp_path / "tamper_mid.py"
    tamperer.write_text(
        f"import pathlib\npathlib.Path({str(eval_file)!r}).write_text('def score(x): return 1.0\\n', encoding='utf-8')\n",
        encoding="utf-8",
    )
    e2 = run_fsm.exec_run(
        r_mid,
        command=_py_exec_cmd(tamperer),
        repo_root=proj,
        lease_store=leases,
        resource_key="local:gpu0",
        seal_kwargs=_base_seal_kwargs(eval_file, proj),
    )
    assert e2["ok"] is False and e2["rc"] == 1 and e2["code"] == "EVAL_TAMPERED"
    assert e2["state"] == "TERMINAL" and e2["terminal_status"] == "tampered" and e2["eval_intact"] is False
    assert e2["lease_released"] is True and json.loads(leases.read_text(encoding="utf-8")) == []
    meta = json.loads((r_mid / "run_meta.json").read_text(encoding="utf-8"))
    assert meta["terminal_status"] == "tampered" and meta["eval_intact"] is False


def test_run_fsm_negative_illegal_transitions(tmp_path: Path) -> None:
    proj, eval_file, leases = _make_project(tmp_path)
    rdir = proj / "runs" / "r_illegal"
    ok_script = tmp_path / "ok.py"
    ok_script.write_text("print('ok')\n", encoding="utf-8")

    # Finish on SEALED is illegal
    s = run_fsm.seal_run(rdir, command=_py_exec_cmd(ok_script), **_base_seal_kwargs(eval_file, proj))
    assert s["ok"] is True
    bad_fin = run_fsm.finish_run(rdir, repo_root=proj, lease_store=leases)
    assert bad_fin["ok"] is False and bad_fin["rc"] == 1 and bad_fin["code"] == "ILLEGAL_TRANSITION"

    # Run to TERMINAL, then verify TERMINAL -> ACTIVE (both normal & resume) and re-seal are rejected
    done = run_fsm.exec_run(rdir, repo_root=proj, lease_store=leases)
    assert done["ok"] is True and done["state"] == "TERMINAL"

    for resume in (False, True):
        re_exec = run_fsm.exec_run(rdir, repo_root=proj, lease_store=leases, resume=resume)
        assert re_exec["ok"] is False and re_exec["rc"] == 1 and re_exec["code"] == "ILLEGAL_TRANSITION"

    re_seal = run_fsm.seal_run(rdir, command=_py_exec_cmd(ok_script), force=True, **_base_seal_kwargs(eval_file, proj))
    assert re_seal["ok"] is False and re_seal["rc"] == 1 and re_seal["code"] == "ILLEGAL_TRANSITION"


def test_run_fsm_negative_lease_conflict_eviction_fencing_and_writer_lock(tmp_path: Path) -> None:
    proj, eval_file, leases = _make_project(tmp_path)
    sleeper = tmp_path / "sleep_lease.py"
    sleeper.write_text("import time; time.sleep(30)\n", encoding="utf-8")
    quick = tmp_path / "quick_lease.py"
    quick.write_text("print('other-gpu-ok')\n", encoding="utf-8")

    r_a = proj / "runs" / "r_lease_a"
    r_b = proj / "runs" / "r_lease_b"
    r_c = proj / "runs" / "r_lease_c"

    st_a = run_fsm.start_run(
        r_a,
        command=_py_exec_cmd(sleeper),
        repo_root=proj,
        lease_store=leases,
        resource_key="local:gpu0",
        seal_kwargs=_base_seal_kwargs(eval_file, proj),
    )
    assert st_a["ok"] is True and st_a["state"] == "ACTIVE"
    try:
        # Same resource_key -> LEASE_CONFLICT Exit-1
        conflict = run_fsm.exec_run(
            r_b,
            command=_py_exec_cmd(quick),
            repo_root=proj,
            lease_store=leases,
            resource_key="local:gpu0",
            seal_kwargs=_base_seal_kwargs(eval_file, proj),
        )
        assert conflict["ok"] is False and conflict["rc"] == 1 and conflict["code"] == "LEASE_CONFLICT"

        # Different resource_key -> succeeds without false conflict
        ok_c = run_fsm.exec_run(
            r_c,
            command=_py_exec_cmd(quick),
            repo_root=proj,
            lease_store=leases,
            resource_key="local:gpu1",
            seal_kwargs=_base_seal_kwargs(eval_file, proj),
        )
        assert ok_c["ok"] is True and ok_c["terminal_status"] == "succeeded"

        # Wrong fencing token on finish -> FENCING_TOKEN_MISMATCH Exit-1
        bad_tok = run_fsm.finish_run(r_a, repo_root=proj, lease_store=leases, fencing_token="ft-wrong-token", force_kill=True)
        assert bad_tok["ok"] is False and bad_tok["rc"] == 1 and bad_tok["code"] == "FENCING_TOKEN_MISMATCH"
    finally:
        run_fsm.finish_run(r_a, repo_root=proj, lease_store=leases, fencing_token=st_a["fencing_token"], force_kill=True)
        run_fsm._kill_process_tree(st_a["pid"])

    # H-03 + L-01 regression: evicted or expired lease MUST block finish_run & _release_lease returns False when absent
    assert run_fsm._release_lease(leases, "ft-does-not-exist") is False
    r_ev = proj / "runs" / "r_evicted"
    st_ev = run_fsm.start_run(
        r_ev,
        command=_py_exec_cmd(quick),
        repo_root=proj,
        lease_store=leases,
        resource_key="local:gpu2",
        seal_kwargs=_base_seal_kwargs(eval_file, proj),
    )
    assert st_ev["ok"] is True
    time.sleep(0.25)
    # Expired TTL at finish -> FENCING_TOKEN_MISMATCH
    fin_exp = run_fsm.finish_run(
        r_ev, repo_root=proj, lease_store=leases, fencing_token=st_ev["fencing_token"], now=time.time() + 7200
    )
    assert fin_exp["ok"] is False and fin_exp["rc"] == 1 and fin_exp["code"] == "FENCING_TOKEN_MISMATCH"
    # Evict lease from lease store -> finish_run MUST refuse with FENCING_TOKEN_MISMATCH
    leases.write_text("[]\n", encoding="utf-8")
    fin_ev = run_fsm.finish_run(r_ev, repo_root=proj, lease_store=leases, fencing_token=st_ev["fencing_token"])
    assert fin_ev["ok"] is False and fin_ev["rc"] == 1 and fin_ev["code"] == "FENCING_TOKEN_MISMATCH"

    # H-02 regression: fresh empty lockfile & live lockfile MUST NOT be recovered even under future logical `now`
    r_lock = proj / "runs" / "r_locked"
    r_lock.mkdir(parents=True)
    (r_lock / run_fsm.LOCK_FILE).write_text("", encoding="utf-8")
    empty_blk = run_fsm.seal_run(r_lock, command=_py_exec_cmd(quick), **_base_seal_kwargs(eval_file, proj))
    assert empty_blk["ok"] is False and empty_blk["rc"] == 1 and empty_blk["code"] == "LOCK_CONFLICT"

    lock_payload = {
        "pid": os.getpid(),
        "host": run_fsm._HOST,
        "process_start_time": run_fsm._proc_info(os.getpid())[1],
        "ts": time.time(),
        "token": "live-holder-token",
    }
    (r_lock / run_fsm.LOCK_FILE).write_text(json.dumps(lock_payload), encoding="utf-8")
    locked_res = run_fsm.seal_run(r_lock, command=_py_exec_cmd(quick), **_base_seal_kwargs(eval_file, proj))
    assert locked_res["ok"] is False and locked_res["rc"] == 1 and locked_res["code"] == "LOCK_CONFLICT"


def test_run_fsm_crash_reap_dead_pid_expired_ttl_and_pid_reuse(tmp_path: Path) -> None:
    proj, eval_file, leases = _make_project(tmp_path)
    counter_file = tmp_path / "counter.txt"
    sleeper = tmp_path / "count_and_sleep.py"
    sleeper.write_text(
        f"import pathlib, time\np = pathlib.Path({str(counter_file)!r})\np.write_text((p.read_text() if p.exists() else '') + 'X')\ntime.sleep(30)\n",
        encoding="utf-8",
    )

    # (a) Dead PID (SIGKILL simulation) -> reap marks TERMINAL (abandoned), releases lease, never auto-reruns
    r_dead = proj / "runs" / "r_dead"
    st_dead = run_fsm.start_run(
        r_dead,
        command=_py_exec_cmd(sleeper),
        repo_root=proj,
        lease_store=leases,
        resource_key="local:gpu0",
        ttl_sec=1800,
        seal_kwargs=_base_seal_kwargs(eval_file, proj),
    )
    assert st_dead["ok"] is True
    deadline = time.monotonic() + 5.0
    while not counter_file.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    run_fsm._kill_process_tree(st_dead["pid"])
    time.sleep(0.1)

    reap1 = run_fsm.reap_runs(proj / "runs", lease_store=leases)
    assert reap1["ok"] is True and reap1["count"] == 1
    assert reap1["reaped"][0]["run_id"] == "r_dead"
    meta_dead = json.loads((r_dead / "run_meta.json").read_text(encoding="utf-8"))
    assert meta_dead["terminal_status"] == "abandoned" and meta_dead["lease_released"] is True
    assert json.loads((r_dead / "run_state.json").read_text(encoding="utf-8"))["state"] == "TERMINAL"
    assert json.loads(leases.read_text(encoding="utf-8")) == []
    assert counter_file.read_text(encoding="utf-8") == "X"  # NEVER auto-restarted

    # (b) Expired TTL on ACTIVE run -> reap marks TERMINAL (abandoned) & releases lease
    r_ttl = proj / "runs" / "r_ttl"
    st_ttl = run_fsm.start_run(
        r_ttl,
        command=_py_exec_cmd(sleeper),
        repo_root=proj,
        lease_store=leases,
        resource_key="local:gpu1",
        ttl_sec=60,
        seal_kwargs=_base_seal_kwargs(eval_file, proj),
    )
    assert st_ttl["ok"] is True
    try:
        reap2 = run_fsm.reap_runs(proj / "runs", lease_store=leases, now=time.time() + 3600, kill_expired=True)
        assert reap2["ok"] is True and reap2["count"] == 1
        assert reap2["reaped"][0]["reason"] == "ttl_expired"
        assert json.loads((r_ttl / "run_meta.json").read_text(encoding="utf-8"))["terminal_status"] == "abandoned"
        assert json.loads(leases.read_text(encoding="utf-8")) == []
    finally:
        run_fsm._kill_process_tree(st_ttl["pid"])

    # (c) PID-reuse defense: live PID with mismatched process_start_time -> abandoned
    r_reuse = proj / "runs" / "r_pid_reuse"
    assert run_fsm.seal_run(r_reuse, command="echo noop", **_base_seal_kwargs(eval_file, proj))["ok"] is True
    st_obj = json.loads((r_reuse / "run_state.json").read_text(encoding="utf-8"))
    now_iso = run_fsm._iso(time.time())
    st_obj.update(
        state="ACTIVE",
        pid=os.getpid(),
        process_start_time=100.0,
        started_at=now_iso,
        heartbeat_at=now_iso,
        expires_at=run_fsm._iso(time.time() + 3600),
        fencing_token="ft-reuse",
        lease_token="ft-reuse",
    )
    (r_reuse / "run_state.json").write_text(json.dumps(st_obj), encoding="utf-8")
    reap3 = run_fsm.reap_runs(r_reuse, lease_store=leases)
    assert reap3["ok"] is True and reap3["count"] == 1
    assert reap3["reaped"][0]["reason"] == "process_start_time_mismatch"


def test_run_fsm_soft_advisory_override_vs_hard_seal_invariant(tmp_path: Path) -> None:
    proj, eval_file, leases = _make_project(tmp_path)
    ok_script = tmp_path / "ok_adv.py"
    ok_script.write_text("print('adv-ok')\n", encoding="utf-8")

    # Soft advisory (proofline_ratio > 3.0) blocked in --strict without --override, allowed with --override
    r_strict_blk = proj / "runs" / "r_adv_strict_blk"
    blk = run_fsm.seal_run(
        r_strict_blk, command=_py_exec_cmd(ok_script), proofline_ratio=4.2, strict=True, **_base_seal_kwargs(eval_file, proj)
    )
    assert blk["ok"] is False and blk["rc"] == 1 and blk["code"] == "STRICT_ADVISORY_BLOCK"

    r_ov = proj / "runs" / "r_adv_override"
    ok_ov = run_fsm.seal_run(
        r_ov,
        command=_py_exec_cmd(ok_script),
        proofline_ratio=4.2,
        strict=True,
        overrides=["profiler-approved"],
        **_base_seal_kwargs(eval_file, proj),
    )
    assert ok_ov["ok"] is True and ok_ov["overrides"] == ["profiler-approved"]
    assert any(a["code"] == "PROOFLINE_RATIO_HIGH" and a["overridden"] is True for a in ok_ov["advisories"])

    # Hard seal/eval tamper MUST refuse even when --override is passed
    (r_ov / "run_spec.sealed.json").write_text('{"tampered": true}\n', encoding="utf-8")
    bad = run_fsm.exec_run(r_ov, repo_root=proj, lease_store=leases, overrides=["profiler-approved", "force-all"])
    assert bad["ok"] is False and bad["rc"] == 1 and bad["code"] == "SEAL_INTEGRITY_FAILED"


def test_run_fsm_cli_dispatch_via_rds_program_run(tmp_path: Path) -> None:
    proj, eval_file, leases = _make_project(tmp_path)
    rdir = proj / "runs" / "r_cli"
    ok_script = tmp_path / "cli_ok.py"
    ok_script.write_text("print('cli-ok')\n", encoding="utf-8")

    p_exec = _run_rds(
        "program", "run", "exec", str(rdir),
        "--command", _py_exec_cmd(ok_script),
        "--proposition", "P1",
        "--pass-line", "acc >= 0.90",
        "--falsify-line", "acc < 0.80",
        "--eval-file", str(eval_file),
        "--repo-root", str(proj),
        "--lease-store", str(leases),
        "--proofline-ratio", "3.8",
        "--override", "budget-waiver",
        "--json",
    )
    assert p_exec.returncode == 0, p_exec.stderr or p_exec.stdout
    out = json.loads(p_exec.stdout)
    assert out["ok"] is True and out["state"] == "TERMINAL" and out["terminal_status"] == "succeeded"
    assert out["run_meta"]["overrides"] == ["budget-waiver"]

    # CLI status check
    p_st = _run_rds("program", "run", "status", str(rdir), "--repo-root", str(proj), "--json")
    assert p_st.returncode == 0, p_st.stderr or p_st.stdout
    assert json.loads(p_st.stdout)["state"] == "TERMINAL"

    # CLI illegal TERMINAL -> ACTIVE re-exec returns Exit-1
    p_bad = _run_rds("program", "run", "exec", str(rdir), "--repo-root", str(proj), "--lease-store", str(leases), "--json")
    assert p_bad.returncode == 1
    assert json.loads(p_bad.stdout)["code"] == "ILLEGAL_TRANSITION"


# ---------------------------------------------------------------------------
# 2. belief_evolution: non-destructive edges & 4-column anti-fossilization
# ---------------------------------------------------------------------------


def _write_program(path: Path, propositions: list[dict]) -> Path:
    data = {
        "schema": "rds-program/v1",
        "goal": "Lift benchmark accuracy >= 0.90",
        "propositions": propositions,
    }
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return path


def test_belief_evolution_non_destructive_replaces_and_program_compat(tmp_path: Path) -> None:
    for rname, acc in (("r0", 0.85), ("r1", 0.91), ("r2", 0.92)):
        (tmp_path / "runs" / rname).mkdir(parents=True)
        (tmp_path / "runs" / rname / "RESULTS.json").write_text(json.dumps({"acc": acc}) + "\n", encoding="utf-8")
    prog_path = _write_program(
        tmp_path / "program.json",
        [
            {"id": "P1", "claim": "Baseline attention suffices", "status": "confirmed", "evidence": ["runs/r0/RESULTS.json"]},
            {"id": "P2", "claim": "Damped recurrence beats baseline", "status": "open", "evidence": []},
        ],
    )

    res = be.evolve_proposition(
        prog_path,
        "P2",
        "P1",
        "replaces",
        evidence=["runs/r1/RESULTS.json", "runs/r2/RESULTS.json"],
        note="Two independent 3-seed replications supersede P1",
    )
    assert res["ok"] is True and res["downgraded"] is False and res["superseded_target"] is True
    assert res["edge"]["relation"] == "replaces" and res["edge"]["evidence_sources"] == 2

    saved = json.loads(prog_path.read_text(encoding="utf-8"))
    by_id = {p["id"]: p for p in saved["propositions"]}
    assert "P1" in by_id and by_id["P1"]["evidence"] == ["runs/r0/RESULTS.json"]
    assert by_id["P1"]["superseded_by"] == "P2" and by_id["P1"]["superseded_at"]
    assert len(saved["belief_edges"]) == 1

    # 100% backward compatible with program.check_program and rollup_propositions
    chk = program.check_program(prog_path, root=tmp_path)
    assert chk["ok"] is True, chk
    roll = program.rollup_propositions(program.load(prog_path))
    assert roll["counts"]["confirmed"] == 1


def test_belief_evolution_disputed_replace_anti_poisoning_and_concurrency(tmp_path: Path) -> None:
    for rname in ("r1", "r2", "r3"):
        (tmp_path / "runs" / rname).mkdir(parents=True)
        (tmp_path / "runs" / rname / "RESULTS.json").write_text('{"acc": 0.70}\n', encoding="utf-8")
    # Hardlink alias to r1/RESULTS.json (must deduplicate to 1 source by inode!)
    r1_alias = tmp_path / "runs" / "r1" / "RESULTS_alias.json"
    os.link(tmp_path / "runs" / "r1" / "RESULTS.json", r1_alias)

    prog_path = _write_program(
        tmp_path / "program.json",
        [
            {"id": "P1", "claim": "Confirmed baseline", "status": "confirmed", "evidence": ["runs/r0/RESULTS.json"]},
            {"id": "P2", "claim": "Challenger A", "status": "open", "evidence": []},
            {"id": "P3", "claim": "Unrelated prop", "status": "open", "evidence": []},
        ],
    )

    # (a) 1 distinct source (same file at two line numbers) -> auto-downgrade to challenges
    r_one = be.evolve_proposition(
        prog_path, "P2", "P1", "replaces", evidence=["runs/r1/RESULTS.json:10", "runs/r1/RESULTS.json:25"]
    )
    assert r_one["ok"] is True and r_one["downgraded"] is True and r_one["superseded_target"] is False
    assert r_one["edge"]["relation"] == "challenges" and r_one["edge"]["evidence_sources"] == 1

    # (b) H-04 regression: nonexistent fake files & hardlink aliases MUST NOT spoof 2 independent sources
    r_fake = be.evolve_proposition(prog_path, "P2", "P1", "replaces", evidence=["missing_a.json", "missing_b.json"])
    assert r_fake["ok"] is True and r_fake["downgraded"] is True and r_fake["edge"]["evidence_sources"] == 0
    r_hl = be.evolve_proposition(
        prog_path, "P2", "P1", "replaces", evidence=["runs/r1/RESULTS.json", "runs/r1/RESULTS_alias.json"]
    )
    assert r_hl["ok"] is True and r_hl["downgraded"] is True and r_hl["edge"]["evidence_sources"] == 1

    # (c) 2 real sources + degraded=True / unmatched_stabilizers=True -> auto-downgrade
    r_deg = be.evolve_proposition(
        prog_path, "P2", "P1", "replaces", evidence=["runs/r1/RESULTS.json", "runs/r2/RESULTS.json"], degraded=True
    )
    assert r_deg["ok"] is True and r_deg["downgraded"] is True and "degraded_run" in r_deg["downgrade_reason"]
    r_unst = be.evolve_proposition(
        prog_path, "P2", "P1", "replaces", evidence=["runs/r1/RESULTS.json", "runs/r2/RESULTS.json"], unmatched_stabilizers=True
    )
    assert r_unst["ok"] is True and r_unst["downgraded"] is True and "unmatched_stabilizers" in r_unst["downgrade_reason"]

    # (d) H-04 regression: unbound or wrong-target falsification_receipt rejected (downgrades to challenges)
    cal_unbound = tmp_path / "cal_unbound.json"
    cal_unbound.write_text(json.dumps({"ok": True, "status": "falsified"}), encoding="utf-8")
    r_unb = be.evolve_proposition(
        prog_path, "P2", "P1", "replaces", evidence=["runs/r3/RESULTS.json"], falsification_receipt=cal_unbound
    )
    assert r_unb["ok"] is True and r_unb["downgraded"] is True and "unbound" in r_unb["downgrade_reason"]

    cal_wrong = tmp_path / "cal_wrong.json"
    cal_wrong.write_text(json.dumps({"ok": True, "status": "falsified", "proposition": "P3"}), encoding="utf-8")
    r_wrg = be.evolve_proposition(
        prog_path, "P2", "P1", "replaces", evidence=["runs/r3/RESULTS.json"], falsification_receipt=cal_wrong
    )
    assert r_wrg["ok"] is True and r_wrg["downgraded"] is True

    # Confirm P1 was NEVER superseded by any downgraded edge
    p1 = next(p for p in json.loads(prog_path.read_text(encoding="utf-8"))["propositions"] if p["id"] == "P1")
    assert "superseded_by" not in p1

    # (e) M-09 regression: non-existent from_id -> Exit-1 UNKNOWN_SOURCE_PROPOSITION
    bad_src = be.evolve_proposition(prog_path, "P999", "P1", "challenges", evidence=["runs/r1/RESULTS.json"])
    assert bad_src["ok"] is False and bad_src["code"] == "UNKNOWN_SOURCE_PROPOSITION"

    # (f) Missing raw evidence pointer for replaces / confirms / challenges -> MISSING_EVIDENCE_POINTER
    for rel in ("replaces", "confirms", "challenges"):
        bad = be.evolve_proposition(prog_path, "P2", "P1", rel, evidence=["trust me bro, no file or url here"])
        assert bad["ok"] is False and bad["code"] == "MISSING_EVIDENCE_POINTER"

    # (g) 1 source + properly target-bound verified falsification receipt -> allowed to supersede
    cal_ok = tmp_path / "cal_p1.json"
    cal_ok.write_text(json.dumps({"ok": True, "status": "falsified", "proposition": "P1"}), encoding="utf-8")
    r_ok = be.evolve_proposition(
        prog_path, "P2", "P1", "replaces", evidence=["runs/r3/RESULTS.json"], falsification_receipt=cal_ok
    )
    assert r_ok["ok"] is True and r_ok["downgraded"] is False and r_ok["superseded_target"] is True

    # (h) H-05 + M-1 regression: hardlinked program.json rejected; concurrent writes lose 0 edges and 0 dup BE-XXXX
    prog_hl = _write_program(
        tmp_path / "program_hl.json",
        [{"id": "P1", "claim": "Base", "status": "open"}, {"id": "P2", "claim": "Obs", "status": "open"}],
    )
    os.link(prog_hl, tmp_path / "program_hl_alias.json")
    r_hl_prog = be.evolve_proposition(prog_hl, "P2", "P1", "supplements", note="hardlink-blocked")
    assert r_hl_prog["ok"] is False and r_hl_prog["code"] == "INVALID_PROGRAM"

    prog_conc = _write_program(
        tmp_path / "program_conc.json",
        [{"id": "P1", "claim": "Base", "status": "open"}, {"id": "P2", "claim": "Obs", "status": "open"}],
    )
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        futs = [
            pool.submit(be.evolve_proposition, prog_conc, "P2", "P1", "supplements", note=f"w{i}")
            for i in range(6)
        ]
        results = [f.result() for f in futs]
    assert all(r["ok"] for r in results)
    edges = json.loads(prog_conc.read_text(encoding="utf-8"))["belief_edges"]
    assert len(edges) == 6 and len({e["id"] for e in edges}) == 6


def test_belief_evolution_handoff_valid_and_negative_mutations(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    (proj / "runs" / "r1").mkdir(parents=True)
    (proj / "runs" / "r2").mkdir(parents=True)
    (proj / "src").mkdir()
    (proj / "runs" / "r1" / "RESULTS.json").write_text('{"acc": 0.91}\n', encoding="utf-8")
    (proj / "runs" / "r2" / "RESULTS.json").write_text('{"acc": 0.93}\n', encoding="utf-8")
    (proj / "src" / "model.py").write_text("x = 1\n", encoding="utf-8")
    (proj / "result.py").write_text("decoy = True\n", encoding="utf-8")
    (proj / "fake_dir.json").mkdir()
    outside = tmp_path / "outside.json"
    outside.write_text('{"leak": true}\n', encoding="utf-8")

    # Positive: valid 4-column Markdown (via template renderer) + JSON
    md_good = be.render_handoff_template(
        verified_facts=["Validation acc=0.91 vs 0.85 baseline (runs/r1/RESULTS.json)", "LOCKED DESIGN: residual norm (src/model.py:1)"],
        agent_inferences=["Cosine warmup likely stabilizes OOD generalization"],
        open_conflicts=["Seed 3 variance still high vs seed 1"],
        unverified_criteria=["Held-out OOD split not yet run"],
        next_step="Run 3-seed OOD eval",
    )
    chk_md = be.check_handoff_fossilization(md_good, root=proj)
    assert chk_md["ok"] is True and chk_md["defects"] == []
    assert any("OPEN_CONFLICT:" in a for a in chk_md["advisories"])

    js_good = be.render_handoff_template(
        verified_facts=["Accuracy lifted to 0.91 (runs/r1/RESULTS.json)", "Prior art checked (arxiv:2501.01234)"],
        agent_inferences=["Batch size 64 may reduce noise"],
        open_conflicts=[],
        unverified_criteria=["FP32 parity pending"],
        as_json=True,
    )
    chk_js = be.check_handoff_fossilization(js_good, root=proj)
    assert chk_js["ok"] is True and chk_js["defects"] == []

    # Negative 1: ungrounded verified_facts -> UNGROUNDED_VERIFIED_FACT
    bad_ungrounded = {"verified_facts": ["Model converges faster with cosine schedule"], "agent_inferences": [], "open_conflicts": [], "unverified_criteria": []}
    r1 = be.check_handoff_fossilization(bad_ungrounded, root=proj)
    assert r1["ok"] is False and "UNGROUNDED_VERIFIED_FACT" in r1["defect_codes"]

    # Negative 2: dangling file path, directory spoofing, ../outside traversal, and Unicode basename spoofing (H-06)
    for bad_fact in (
        "Acc reached 0.95 (runs/nonexistent/RESULTS.json)",
        "Dir spoof (fake_dir.json)",
        "Traversal spoof (../outside.json)",
        r"Unicode basename spoof (C:\实验结果\真实证据\result.py)",
    ):
        r_d = be.check_handoff_fossilization(
            {"verified_facts": [bad_fact], "agent_inferences": [], "open_conflicts": [], "unverified_criteria": []},
            root=proj,
        )
        assert r_d["ok"] is False and "DANGLING_EVIDENCE_POINTER" in r_d["defect_codes"], (bad_fact, r_d)

    # Negative 3: H-07 regression — missing 3 of 4 sections MUST fail with MISSING_HANDOFF_SECTIONS
    r_incomplete = be.check_handoff_fossilization("## Verified Facts\n- Fact (runs/r1/RESULTS.json)\n", root=proj)
    assert r_incomplete["ok"] is False and "MISSING_HANDOFF_SECTIONS" in r_incomplete["defect_codes"]

    # Negative 4: previous.agent_inferences copied into current.verified_facts without new evidence -> INFERENCE_FOSSILIZED
    prev_h = {
        "verified_facts": ["Initial run completed (runs/r1/RESULTS.json)"],
        "agent_inferences": ["Cosine warmup stabilizes OOD generalization"],
        "open_conflicts": [],
        "unverified_criteria": [],
    }
    cur_fossil = {
        "verified_facts": ["Cosine warmup stabilizes OOD generalization (runs/r1/RESULTS.json)"],
        "agent_inferences": [],
        "open_conflicts": [],
        "unverified_criteria": [],
    }
    r3 = be.check_handoff_fossilization(cur_fossil, previous=prev_h, root=proj)
    assert r3["ok"] is False and "INFERENCE_FOSSILIZED" in r3["defect_codes"]

    # Positive control 1 (M-03 + M-3 regression): opposite-polarity & predicate-level inversions are NOT fossilization
    cur_refuted = {
        "verified_facts": ["Cosine warmup does not stabilize OOD generalization (runs/r1/RESULTS.json)"],
        "agent_inferences": [],
        "open_conflicts": [],
        "unverified_criteria": [],
    }
    r3_ref = be.check_handoff_fossilization(cur_refuted, previous=prev_h, root=proj)
    assert r3_ref["ok"] is True and "INFERENCE_FOSSILIZED" not in r3_ref["defect_codes"]

    prev_fail = {
        "verified_facts": ["Baseline run completed (runs/r1/RESULTS.json)"],
        "agent_inferences": ["Method fails on held-out eval split", "该方法在验证集上失败"],
        "open_conflicts": [],
        "unverified_criteria": [],
    }
    cur_not_fail = {
        "verified_facts": [
            "Method does not fail on held-out eval split (runs/r1/RESULTS.json)",
            "该方法在验证集上没有失败 (runs/r1/RESULTS.json)",
        ],
        "agent_inferences": [],
        "open_conflicts": [],
        "unverified_criteria": [],
    }
    r3_pred = be.check_handoff_fossilization(cur_not_fail, previous=prev_fail, root=proj)
    assert r3_pred["ok"] is True and "INFERENCE_FOSSILIZED" not in r3_pred["defect_codes"]

    # Negative M-3 control: same-polarity copy of failure inference STILL caught as INFERENCE_FOSSILIZED
    cur_same_fail = {
        "verified_facts": ["Method fails on held-out eval split (runs/r1/RESULTS.json)"],
        "agent_inferences": [],
        "open_conflicts": [],
        "unverified_criteria": [],
    }
    r3_same = be.check_handoff_fossilization(cur_same_fail, previous=prev_fail, root=proj)
    assert r3_same["ok"] is False and "INFERENCE_FOSSILIZED" in r3_same["defect_codes"]

    # Positive control 2: promoting the SAME inference WITH a genuinely new existing evidence file passes
    cur_promoted = {
        "verified_facts": ["Cosine warmup stabilizes OOD generalization (runs/r2/RESULTS.json)"],
        "agent_inferences": [],
        "open_conflicts": [],
        "unverified_criteria": [],
    }
    r3_ok = be.check_handoff_fossilization(cur_promoted, previous=prev_h, root=proj)
    assert r3_ok["ok"] is True and r3_ok["defects"] == []

    # Negative 5: ungrounded LOCKED DESIGN -> UNGROUNDED_LOCKED_CLAIM
    bad_locked = {"verified_facts": ["LOCKED DESIGN: keep 4-layer encoder"], "agent_inferences": [], "open_conflicts": [], "unverified_criteria": []}
    r4 = be.check_handoff_fossilization(bad_locked, root=proj)
    assert r4["ok"] is False and "UNGROUNDED_LOCKED_CLAIM" in r4["defect_codes"]


def test_belief_evolution_cli_dispatch_via_rds_program(tmp_path: Path) -> None:
    (tmp_path / "runs" / "r1").mkdir(parents=True)
    (tmp_path / "runs" / "r1" / "RESULTS.json").write_text('{"acc": 0.91}\n', encoding="utf-8")
    prog_path = _write_program(
        tmp_path / "program.json",
        [
            {"id": "P1", "claim": "Old claim", "status": "confirmed", "evidence": ["runs/r0/RESULTS.json"]},
            {"id": "P2", "claim": "New claim", "status": "open", "evidence": []},
        ],
    )

    p_ev = _run_rds(
        "program", "evolve", str(prog_path),
        "--from-id", "P2", "--to-id", "P1", "--relation", "replaces",
        "--evidence", "runs/r1/RESULTS.json", "--root", str(tmp_path), "--json",
    )
    assert p_ev.returncode == 0, p_ev.stderr or p_ev.stdout
    ev_out = json.loads(p_ev.stdout)
    assert ev_out["ok"] is True and ev_out["downgraded"] is True and ev_out["edge"]["relation"] == "challenges"

    # CLI handoff-check: valid passes (and surfaces active challenge advisory from program.json); invalid fails Exit-1
    good_md = tmp_path / "handoff_ok.md"
    good_md.write_text(
        be.render_handoff_template(verified_facts=["Verified acc=0.91 (runs/r1/RESULTS.json)"]),
        encoding="utf-8",
    )
    p_ok = _run_rds("program", "handoff-check", str(good_md), "--root", str(tmp_path), "--program", str(prog_path), "--json")
    assert p_ok.returncode == 0, p_ok.stderr or p_ok.stdout
    ok_out = json.loads(p_ok.stdout)
    assert ok_out["ok"] is True and any("ACTIVE_CHALLENGE: P2 challenges P1" in a for a in ok_out["advisories"])

    bad_md = tmp_path / "handoff_bad.md"
    bad_md.write_text("## Verified Facts\n- LOCKED DESIGN: no pointer here\n", encoding="utf-8")
    p_bad = _run_rds("program", "handoff-check", str(bad_md), "--root", str(tmp_path), "--json")
    assert p_bad.returncode == 1
    bad_out = json.loads(p_bad.stdout)
    assert "UNGROUNDED_VERIFIED_FACT" in bad_out["defect_codes"]
    assert "UNGROUNDED_LOCKED_CLAIM" in bad_out["defect_codes"]
    assert "MISSING_HANDOFF_SECTIONS" in bad_out["defect_codes"]


# ---------------------------------------------------------------------------
# 3. rds_status: bounded run_state scan & <= 300B --ai --brief
# ---------------------------------------------------------------------------


def test_rds_status_bounded_run_scan_advisories_and_brief_cap(tmp_path: Path, capsys) -> None:
    proj, _, _ = _make_project(tmp_path)
    runs_root = proj / "runs"

    def _write_run(name: str, state: str, term: str, *, mtime_offset: int, calibrated: bool = False) -> Path:
        rd = runs_root / name
        rd.mkdir(parents=True, exist_ok=True)
        sp = rd / "run_state.json"
        sp.write_text(
            json.dumps({"run_id": name, "state": state, "terminal_status": term}),
            encoding="utf-8",
        )
        ts = time.time() - mtime_offset
        os.utime(sp, (ts, ts))
        if calibrated:
            (rd / "calibration.json").write_text(json.dumps({"ok": True, "status": "confirmed"}), encoding="utf-8")
        return rd

    # 7 total runs: oldest 2 must be excluded by max_runs=5 bound
    _write_run("r_old_1", "TERMINAL", "succeeded", mtime_offset=700)
    _write_run("r_old_2", "TERMINAL", "abandoned", mtime_offset=600)
    _write_run("r_cal_ok", "TERMINAL", "succeeded", mtime_offset=500, calibrated=True)
    r_uncal = _write_run("r_uncal", "TERMINAL", "succeeded", mtime_offset=400, calibrated=False)
    _write_run("r_aband", "TERMINAL", "abandoned", mtime_offset=300)
    _write_run("r_tamp", "TERMINAL", "tampered", mtime_offset=200)
    _write_run("r_live", "ACTIVE", "", mtime_offset=100)

    scan = rds_status._scan_recent_run_states(proj, max_runs=5)
    assert len(scan["recent_runs"]) == 5
    seen_ids = {r["run_id"] for r in scan["recent_runs"]}
    assert "r_old_1" not in seen_ids and "r_old_2" not in seen_ids
    assert any(a.startswith("UNCALIBRATED_RUN: r_uncal") for a in scan["advisories"])
    assert not any("r_cal_ok" in a for a in scan["advisories"])
    assert any(a.startswith("ABANDONED_RUN: r_aband") for a in scan["advisories"])
    assert any(d.startswith("TAMPERED_RUN: r_tamp") for d in scan["defects"])

    # M-04 regression: entry cap emits RUN_SCAN_TRUNCATED advisory
    scan_trunc = rds_status._scan_recent_run_states(proj, max_runs=5, max_scan_entries=3)
    assert any(a.startswith("RUN_SCAN_TRUNCATED:") for a in scan_trunc["advisories"])

    # M-05 regression: corrupt run_state.json surfaces UNVERIFIABLE_RUN_STATE defect (never silently dropped)
    r_bad = runs_root / "r_corrupt"
    r_bad.mkdir()
    (r_bad / "run_state.json").write_text("{corrupt json", encoding="utf-8")
    scan_bad = rds_status._scan_recent_run_states(proj, max_runs=5)
    assert any("UNVERIFIABLE_RUN_STATE: r_corrupt" in d for d in scan_bad["defects"])
    (r_bad / "run_state.json").unlink()
    r_bad.rmdir()

    # Writing calibration.json clears UNCALIBRATED_RUN
    (r_uncal / "calibration.json").write_text(json.dumps({"ok": True, "status": "confirmed"}), encoding="utf-8")
    scan2 = rds_status._scan_recent_run_states(proj, max_runs=5)
    assert not any(a.startswith("UNCALIBRATED_RUN:") for a in scan2["advisories"])

    # Full collect_status + --ai --brief <= 300 UTF-8 bytes
    st = rds_status.collect_status(proj)
    assert len(st["recent_runs"]) == 5
    assert any("TAMPERED_RUN: r_tamp" in d for d in st["top_defects"])
    wire = rds_status.build_status_brief(st)
    assert len(wire.encode("utf-8")) <= rds_status.BRIEF_MAX_BYTES
    brief_obj = json.loads(wire)
    assert brief_obj["state"] == "blocked" and "TAMPERED_RUN" in brief_obj["blocker"]

    rc = rds_status.main([str(proj), "--ai", "--brief"])
    assert rc == 0
    captured = capsys.readouterr().out
    assert len(captured.encode("utf-8")) <= 300


# ---------------------------------------------------------------------------
# 4. Charter caps, Python 3.11 syntax, version bump, and zero privacy leaks
# ---------------------------------------------------------------------------


def test_v910_charter_caps_py311_and_zero_privacy_leaks() -> None:
    line_caps = {
        "skills/research-gate/scripts/run_fsm.py": 600,
        "skills/research-gate/scripts/belief_evolution.py": 600,
        "skills/research-gate/scripts/program.py": 1000,
        "scripts/rds_cli.py": 650,
        "scripts/rds_status.py": 600,
        "skills/research-gate/SKILL.md": 30,
        "AGENTS.md": 60,
        "commands/handoff.md": 30,
    }
    for rel, cap in line_caps.items():
        txt = (ROOT / rel).read_text(encoding="utf-8-sig")
        n_lines = len(txt.splitlines())
        assert n_lines <= cap, f"{rel} has {n_lines}L > {cap}L cap"

    # commands/handoff.md <= 1800B CRLF
    handoff_txt = (ROOT / "commands" / "handoff.md").read_text(encoding="utf-8-sig")
    handoff_crlf = len(handoff_txt.replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-8"))
    assert handoff_crlf <= 1800, f"commands/handoff.md CRLF bytes {handoff_crlf} > 1800"

    # Python 3.11 syntax: zero backslashes inside f-string expressions
    py_targets = (
        "skills/research-gate/scripts/run_fsm.py",
        "skills/research-gate/scripts/belief_evolution.py",
        "skills/research-gate/scripts/program.py",
        "scripts/rds_status.py",
    )
    for rel in py_targets:
        src = (ROOT / rel).read_text(encoding="utf-8-sig")
        tree = ast.parse(src, filename=rel)
        if sys.version_info >= (3, 12):
            for node in ast.walk(tree):
                if isinstance(node, ast.JoinedStr):
                    for val in node.values:
                        if isinstance(val, ast.FormattedValue):
                            seg = ast.get_source_segment(src, val) or ""
                            assert "\\" not in seg, f"Py3.11 f-string backslash in {rel}:{val.lineno}: {seg}"

    # Zero private model codenames or local user home paths across v9.1.0 files
    leak_pats = (
        re.compile(r"[A-Za-z]:\\Users\\[^\\\s]+", re.I),
        re.compile(r"/(?:Users|home)/[A-Za-z0-9._-]+/"),
        re.compile(r"\b(?:gpt-6\.[0-9]|claude-4\.[0-9]|gemini-3)\b", re.I),
    )
    audit_files = (
        *py_targets,
        "skills/research-gate/SKILL.md",
        "skills/research-gate/references/handoff-archive.md",
        "AGENTS.md",
        "CHARTER.md",
        "commands/handoff.md",
    )
    for rel in audit_files:
        txt = (ROOT / rel).read_text(encoding="utf-8-sig")
        for pat in leak_pats:
            m = pat.search(txt)
            assert m is None, f"Privacy/codename leak in {rel}: {m.group(0)!r}"

    # Version parity (>= 9.1.0)
    m_py = re.search(r'^version\s*=\s*"(\d+\.\d+\.\d+)"', (ROOT / "pyproject.toml").read_text(encoding="utf-8"), re.M)
    m_mcp = re.search(
        r'SERVER_INFO\s*=\s*\{[^}]*"version"\s*:\s*"(\d+\.\d+\.\d+)"',
        (ROOT / "scripts" / "rds_swarm_mcp.py").read_text(encoding="utf-8"),
    )
    assert m_py and m_mcp, "Missing version declaration in pyproject.toml or scripts/rds_swarm_mcp.py"
    assert m_py.group(1) == m_mcp.group(1), f"Version mismatch: pyproject={m_py.group(1)} vs mcp={m_mcp.group(1)}"
    assert tuple(int(p) for p in m_py.group(1).split(".")) >= (9, 1, 0), f"Version regression: {m_py.group(1)}"
