"""Formal Hypothesis state-machine verification, AST call-site & Z3 SMT proofs, and live Proofline tests."""

from __future__ import annotations

import ast
import atexit
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shlex
import shutil
import sqlite3
import subprocess
import tempfile
from types import SimpleNamespace

# Configure Hypothesis storage in an ephemeral temp dir BEFORE using hypothesis (and override pytest's preloaded
# hypothesis entry-point plugin home dir via set_hypothesis_home_dir) so zero .hypothesis touches disk.
_HYP_STORAGE_DIR = tempfile.mkdtemp(prefix="rds_hyp_colab_hub_")
os.environ["HYPOTHESIS_STORAGE_DIRECTORY"] = _HYP_STORAGE_DIR
import hypothesis.configuration as _hc  # noqa: E402

_hc.set_hypothesis_home_dir(_HYP_STORAGE_DIR)
atexit.register(shutil.rmtree, _HYP_STORAGE_DIR, ignore_errors=True)

from hypothesis import settings, strategies as st  # noqa: E402
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule  # noqa: E402
import pytest  # noqa: E402
import z3  # noqa: E402


REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = REPO_ROOT / "extras" / "ops"
COLAB_HUB_PY = SCRIPTS / "colab_hub.py"
from _colab_test_helpers import make_colab_hub_view  # noqa: E402
from extras.ops.colab import cli as _colab_cli  # noqa: E402
HUB_MOD = vars(_colab_cli)
HUB = make_colab_hub_view()


def _demo_pool(active_primary: int = 0) -> dict:
    return {
        "threshold": 5.0,
        "limits": {"max_per_account": 5, "max_sessions": 16},
        "total": {"assignments": active_primary},
        "accounts": [
            {"name": "primary_demo", "primary": True, "assignments": active_primary, "balance": 1500.0, "rate": 0.0},
            {"name": "backup_demo", "primary": False, "assignments": 0, "balance": 1800.0, "rate": 0.0},
        ],
    }


class _Z3BoolOps:
    """Z3 algebra carrier passed into colab_hub.py's live multi-branch decision & guard functions."""

    @staticmethod
    def and_(*xs):
        return z3.And(*xs)

    @staticmethod
    def or_(*xs):
        return z3.Or(*xs)

    @staticmethod
    def not_(x):
        return z3.Not(x)

    @staticmethod
    def eq(a, b):
        return a == b

    @staticmethod
    def ne(a, b):
        return a != b

    @staticmethod
    def lt(a, b):
        return a < b

    @staticmethod
    def ge(a, b):
        return a >= b


@settings(database=None, max_examples=60, stateful_step_count=18, deadline=None)
class ColabHubStateMachine(RuleBasedStateMachine):
    """Interleaved model-check over real SQLite hub_dir: job x lease x watcher x remote_artifacts."""

    def __init__(self):
        super().__init__()
        self._tmp = Path(tempfile.mkdtemp(prefix="rds_hub_sm_"))
        self.repo = self._tmp / "repo"
        self.repo.mkdir(parents=True, exist_ok=True)
        (self.repo / "train.py").write_text("print('train')\n", encoding="utf-8")
        (self.repo / "TABLE_PLAN.md").write_text(
            "# Table 1\n- Metric: RMSE ↓ (3 seeds FP32)\n- Baselines: zero-step, MLP\n",
            encoding="utf-8",
        )
        self.hub_dir = self._tmp / "hub"
        self.next_pid = 10000
        self.job_seq = 0
        self.live_pids: set[int] = set()
        self.latest_owner_pid: dict[str, int] = {}
        self.stale_watchers: list[tuple[str, int]] = []
        self.reattached_pids: set[int] = set()
        self.remote_vms: dict[str, bool] = {}
        self.remote_artifacts: dict[str, dict] = {}
        self.unacked_detach: dict[str, int] = {}
        self.session_probe: dict[str, bool | None] = {}
        self.probe_calls = 0

        self._saved = {
            k: HUB[k]
            for k in (
                "fetch_pool_state",
                "_pool_command",
                "probe_remote_gpu",
                "probe_session_alive",
                "_pid_alive",
                "_spawn",
                "_stop_session",
                "_kill_remote_job_pg",
                "_keepalive_session",
                "_bash",
            )
        }
        self._install_hooks()

    def _install_hooks(self):
        HUB["fetch_pool_state"] = lambda *_a, **_kw: _demo_pool(0)
        HUB["probe_remote_gpu"] = lambda _sess: {"gpu_util": 20.0, "mem_util": 18.0, "free_mib": 34000.0}
        HUB["_pid_alive"] = lambda pid: bool(pid and int(pid) in self.live_pids)
        HUB["_keepalive_session"] = lambda sess: bool(self.remote_vms.get(sess, False))
        HUB["_bash"] = shlex.split

        def fake_pool_cmd(command: str):
            parts = shlex.split(command)
            if "new" in parts:
                sess = parts[parts.index("new") + 1]
                self.remote_vms[sess] = True
                self.session_probe.setdefault(sess, True)
            return subprocess.CompletedProcess(parts, 0, "", "")

        def fake_probe_alive(session: str, _remote_dir: str = ""):
            self.probe_calls += 1
            if not self.remote_vms.get(session, False):
                return False
            return self.session_probe.get(session, True)

        def fake_spawn(_hd, _vault, *args):
            self.next_pid += 1
            pid = self.next_pid
            if args and args[0] == "_run-job" and len(args) >= 2:
                jid = args[1]
                prev = self.latest_owner_pid.get(jid)
                if prev is not None and prev != pid:
                    self.live_pids.discard(prev)
                    self.stale_watchers.append((jid, prev))
                self.latest_owner_pid[jid] = pid
                self.live_pids.add(pid)
                if "--reattach" in args:
                    self.reattached_pids.add(pid)
                with HUB["_db"](self.hub_dir) as db:
                    row = db.execute("SELECT session FROM jobs WHERE id=?", (jid,)).fetchone()
                sess = row["session"] if row else ""
                self.remote_artifacts.setdefault(
                    jid, {"session": sess, "deleted": False, "pg_killed": False}
                )
                if sess:
                    self.remote_artifacts[jid]["session"] = sess
            return SimpleNamespace(pid=pid)

        def fake_stop_session(session: str):
            self.remote_vms[session] = False
            for art in self.remote_artifacts.values():
                if art.get("session") == session:
                    art["deleted"] = True
            return True

        def fake_kill_pg(session: str, remote_dir: str):
            for jid, art in self.remote_artifacts.items():
                if art.get("session") == session and (jid in remote_dir or not remote_dir):
                    art["pg_killed"] = True
            return True

        HUB["_pool_command"] = fake_pool_cmd
        HUB["probe_session_alive"] = fake_probe_alive
        HUB["_spawn"] = fake_spawn
        HUB["_stop_session"] = fake_stop_session
        HUB["_kill_remote_job_pg"] = fake_kill_pg

    def teardown(self):
        for k, v in self._saved.items():
            HUB[k] = v
        shutil.rmtree(self._tmp, ignore_errors=True)

    def _jobs(self) -> list[dict]:
        if not (self.hub_dir / "hub.db").is_file():
            return []
        with closing(sqlite3.connect(self.hub_dir / "hub.db")) as db:
            db.row_factory = sqlite3.Row
            return [dict(r) for r in db.execute("SELECT * FROM jobs ORDER BY rowid")]

    def _leases(self) -> list[dict]:
        if not (self.hub_dir / "hub.db").is_file():
            return []
        with closing(sqlite3.connect(self.hub_dir / "hub.db")) as db:
            db.row_factory = sqlite3.Row
            return [dict(r) for r in db.execute("SELECT * FROM leases ORDER BY session")]

    def _drive_watcher_rc(self, jid: str, pid: int, rc: int, *, reattach: bool = False) -> int:
        orig_getpid = os.getpid
        orig_popen = subprocess.Popen
        os.getpid = lambda: pid
        subprocess.Popen = lambda *_a, **_kw: SimpleNamespace(wait=lambda *_w, **_wk: rc, terminate=lambda: None)
        try:
            return HUB["_run_job"](self.hub_dir, None, jid, reattach=reattach)
        finally:
            os.getpid = orig_getpid
            subprocess.Popen = orig_popen

    @rule(
        gpu=st.sampled_from(["A100", "G4", "H100", "L4"]),
        stage=st.sampled_from(["explore", "explore", "stage2"]),
        exclusive=st.booleans(),
    )
    def submit(self, gpu: str, stage: str, exclusive: bool):
        self.job_seq += 1
        name = f"j_{self.job_seq}"
        argv = [
            "--hub-dir", str(self.hub_dir), "submit",
            "--repo-root", str(self.repo), "--script", "train.py",
            "--out-dir", str(self._tmp / "outs" / name), "--name", name,
            "--gpus", gpu, "--stage", stage,
            "--vram-gb", "4.0", "--compute-pct", "20", "--bw-pct", "20",
            "--no-smoke", "--no-dispatch", "--no-daemon", "--force",
        ]
        if exclusive:
            argv.append("--exclusive")
        assert HUB["main"](argv) == 0

    @rule(gpu=st.sampled_from(["A100", "G4", "H100"]))
    def copack_submit(self, gpu: str):
        leases = [l for l in self._leases() if l["gpu"] in {"A100", "G4", "H100"}]
        target_gpu = leases[0]["gpu"] if leases else gpu
        self.job_seq += 1
        name = f"cp_{self.job_seq}"
        argv = [
            "--hub-dir", str(self.hub_dir), "submit",
            "--repo-root", str(self.repo), "--script", "train.py",
            "--out-dir", str(self._tmp / "outs" / name), "--name", name,
            "--gpus", target_gpu, "--keep-gpu",
            "--vram-gb", "4.0", "--compute-pct", "20", "--bw-pct", "20",
            "--no-smoke", "--no-dispatch", "--no-daemon", "--force",
        ]
        assert HUB["main"](argv) == 0

    @rule()
    def dispatch_tick(self):
        HUB["dispatch_tick"](self.hub_dir, spawn_workers=True)
        for j in self._jobs():
            if j["status"] == "running" and j["session"]:
                self.remote_vms.setdefault(j["session"], True)
                self.remote_artifacts.setdefault(
                    j["id"], {"session": j["session"], "deleted": False, "pg_killed": False}
                )

    @rule()
    def readonly_status(self):
        before_jobs = self._jobs()
        before_leases = self._leases()
        before_vms = dict(self.remote_vms)
        before_arts = json.loads(json.dumps(self.remote_artifacts))
        before_probes = self.probe_calls
        HUB["_status"](self.hub_dir, vault=None)
        assert self._jobs() == before_jobs
        assert self._leases() == before_leases
        assert self.remote_vms == before_vms
        assert self.remote_artifacts == before_arts
        assert self.probe_calls == before_probes

    def _detach_active_job(self, idx: int, code: int):
        active = [j for j in self._jobs() if j["status"] == "running" and j["runner_pid"] in self.live_pids]
        if not active:
            return
        job = active[idx % len(active)]
        pid = int(job["runner_pid"])
        is_re = pid in self.reattached_pids
        rc = self._drive_watcher_rc(job["id"], pid, code, reattach=is_re)
        assert rc == code
        self.live_pids.discard(pid)
        self.stale_watchers.append((job["id"], pid))
        note = str(job.get("last_note") or "")
        if note != HUB["CANCEL_REQUESTED"] and not note.startswith("cancel_failed:"):
            self.unacked_detach[job["id"]] = code
        self.remote_artifacts.setdefault(
            job["id"], {"session": job["session"], "deleted": False, "pg_killed": False}
        )

    @rule(idx=st.integers(min_value=0, max_value=20))
    def signal_detach_143(self, idx: int):
        self._detach_active_job(idx, 143)

    @rule(idx=st.integers(min_value=0, max_value=20))
    def poll_detach_75(self, idx: int):
        self._detach_active_job(idx, 75)

    @rule(idx=st.integers(min_value=0, max_value=20))
    def recovery_detach_76(self, idx: int):
        self._detach_active_job(idx, 76)

    @rule(idx=st.integers(min_value=0, max_value=20))
    def transient_probe_none(self, idx: int):
        running = [j for j in self._jobs() if j["status"] == "running" and j["session"]]
        if not running:
            return
        target = running[idx % len(running)]
        sess = target["session"]
        if target["runner_pid"] in self.live_pids:
            old_pid = int(target["runner_pid"])
            self.live_pids.discard(old_pid)
            self.stale_watchers.append((target["id"], old_pid))
            note = str(target.get("last_note") or "")
            if note != HUB["CANCEL_REQUESTED"] and not note.startswith("cancel_failed:"):
                self.unacked_detach.setdefault(target["id"], 143)
        self.session_probe[sess] = None
        HUB["dispatch_tick"](self.hub_dir, spawn_workers=True)

    @rule(
        idx=st.integers(min_value=0, max_value=20),
        complete_rc=st.sampled_from([None, 0, 137]),
    )
    def probe_alive_true(self, idx: int, complete_rc: int | None):
        running = [j for j in self._jobs() if j["status"] == "running" and j["session"]]
        if not running:
            return
        target = running[idx % len(running)]
        sess = target["session"]
        self.session_probe[sess] = True
        HUB["dispatch_tick"](self.hub_dir, spawn_workers=True)
        if complete_rc is not None:
            refreshed = {j["id"]: j for j in self._jobs()}.get(target["id"])
            if refreshed and refreshed["status"] == "running" and refreshed["runner_pid"] in self.live_pids:
                pid = int(refreshed["runner_pid"])
                self.unacked_detach.pop(target["id"], None)
                self._drive_watcher_rc(target["id"], pid, complete_rc, reattach=(pid in self.reattached_pids))
                self.live_pids.discard(pid)
                self.stale_watchers.append((target["id"], pid))

    @rule(
        idx=st.integers(min_value=0, max_value=20),
        stale_rc=st.sampled_from([0, 1, 137, 143, 75, 76]),
    )
    def stale_watcher_late_exit(self, idx: int, stale_rc: int):
        jobs_map = {j["id"]: j for j in self._jobs()}
        candidates = [
            (jid, spid)
            for (jid, spid) in self.stale_watchers
            if jid in jobs_map and jobs_map[jid]["runner_pid"] != spid
        ]
        if not candidates:
            return
        jid, stale_pid = candidates[idx % len(candidates)]
        before = dict(jobs_map[jid])
        before_vms = dict(self.remote_vms)
        before_leases = self._leases()
        leased_set = {l["session"] for l in before_leases}

        # Drive the real post-claim completion/detach path (_finalize_remote_watcher) on BOTH
        # runner_pid == newer_pid AND runner_pid is None (reattach_pending=1 detached jobs)!
        HUB["_finalize_remote_watcher"](
            self.hub_dir,
            None,
            before,
            stale_pid,
            stale_rc,
            "stale watcher late note",
            leased=(before.get("session") in leased_set),
        )
        if before["runner_pid"] is not None:
            self._drive_watcher_rc(jid, stale_pid, stale_rc, reattach=True)

        after = {j["id"]: j for j in self._jobs()}[jid]
        assert after["runner_pid"] == before["runner_pid"]
        assert after["status"] == before["status"]
        assert after["reattach_pending"] == before["reattach_pending"]
        assert after["last_note"] == before["last_note"]
        assert self.remote_vms == before_vms
        assert self._leases() == before_leases

    @rule(idx=st.integers(min_value=0, max_value=20))
    def cancel_job(self, idx: int):
        cands = [j for j in self._jobs() if j["status"] in {"queued", "running"}]
        if not cands:
            return
        target = cands[idx % len(cands)]
        jid = target["id"]
        old_pid = target["runner_pid"]
        orig_run = subprocess.run
        orig_kill = getattr(os, "kill", None)
        killed_pids: list[int] = []

        def fake_subproc_run(cmd, *a, **kw):
            if isinstance(cmd, list) and cmd and cmd[0] == "taskkill":
                if old_pid:
                    self.live_pids.discard(int(old_pid))
                    killed_pids.append(int(old_pid))
                return subprocess.CompletedProcess(cmd, 0, "", "")
            return orig_run(cmd, *a, **kw)

        def fake_os_kill(pid, _sig):
            killed_pids.append(int(pid))

        subprocess.run = fake_subproc_run
        if orig_kill is not None:
            os.kill = fake_os_kill
        try:
            assert HUB["_cancel"](self.hub_dir, None, jid) == 0
        finally:
            subprocess.run = orig_run
            if orig_kill is not None:
                os.kill = orig_kill
        after_job = {j["id"]: j for j in self._jobs()}.get(jid)
        for kpid in killed_pids:
            # On POSIX, _cancel(defer_signal=True) leaves runner_pid owning the job until SIGTERM handling finishes.
            if not after_job or after_job["status"] != "running" or after_job["runner_pid"] != kpid:
                self.live_pids.discard(kpid)
                self.stale_watchers.append((jid, kpid))
        self.unacked_detach.pop(jid, None)

    @rule(idx=st.integers(min_value=0, max_value=20))
    def release_lease(self, idx: int):
        leases = self._leases()
        if not leases:
            return
        sess = leases[idx % len(leases)]["session"]
        if self.session_probe.get(sess) is None:
            self.session_probe[sess] = True
        has_running = any(j["status"] == "running" and j["session"] == sess for j in self._jobs())
        rc = HUB["_release"](self.hub_dir, None, sess, force=False)
        if has_running:
            assert rc == 1
            assert self.remote_vms.get(sess, False) is True
        else:
            assert rc == 0

    @invariant()
    def check_safety_invariants(self):
        jobs = self._jobs()
        leases = {l["session"]: l for l in self._leases()}
        stale_set = set(self.stale_watchers)

        # I1 (Sibling Safety): Any session with >=1 running job must have a live VM and non-retiring lease.
        running_by_session: dict[str, list[dict]] = {}
        for j in jobs:
            if j["status"] == "running" and j["session"]:
                running_by_session.setdefault(j["session"], []).append(j)
        for sess, rjobs in running_by_session.items():
            assert self.remote_vms.get(sess, False) is True, (
                f"I1 violated: VM {sess} stopped while sibling jobs still running: {[r['id'] for r in rjobs]}"
            )
            if sess in leases:
                assert leases[sess]["idle_since"] != HUB["RETIRING_LEASE"], (
                    f"I1 violated: lease {sess} marked RETIRING_LEASE while jobs running: {[r['id'] for r in rjobs]}"
                )

        # I2 (Artifact Preservation): Unacknowledged detach runs (143, 75, 76) stay running, tracked, & undeleted.
        jobs_by_id = {j["id"]: j for j in jobs}
        for jid, code in list(self.unacked_detach.items()):
            j = jobs_by_id[jid]
            assert j["status"] == "running", f"I2 violated: detached job {jid} ({code}) became {j['status']}"
            assert j["reattach_pending"] == 1 or j["runner_pid"] in self.live_pids, (
                f"I2 violated: detached job {jid} ({code}) dropped out of reattach tracking: {j}"
            )
            sess = j["session"]
            assert self.remote_vms.get(sess, False) is True, f"I2 violated: remote VM {sess} stopped for {jid}"
            assert self.remote_artifacts[jid]["deleted"] is False, (
                f"I2 violated: remote artifacts deleted for unacknowledged job {jid} ({code})"
            )

        # I3 (CAS Ownership) & Stage-2 isolation:
        for j in jobs:
            assert "stale watcher late note" not in (j.get("last_note") or ""), (
                f"I3 violated: stale watcher overwrote last_note on {j['id']}: {j['last_note']}"
            )
            if j["status"] == "running" and j["runner_pid"] is not None:
                assert (j["id"], int(j["runner_pid"])) not in stale_set, (
                    f"I3 violated: stale watcher PID regained ownership on {j['id']}"
                )
            if j.get("stage") == "stage2":
                assert j["exclusive"] == 1, f"stage2 job {j['id']} must enforce exclusive=1"
                assert json.loads(j.get("copacked_siblings") or "[]") == []


TestColabHubStateMachine = ColabHubStateMachine.TestCase


def _prove_unsat(obligation) -> None:
    solver = z3.Solver()
    solver.add(obligation)
    verdict = solver.check()
    assert verdict == z3.unsat, f"Expected unsat, got {verdict} with counterexample: {solver.model()}"


def run_z3_proofs_against_hub(hub_ns: dict) -> None:
    """Symbolically execute colab_hub.py's multi-branch decision & guard functions in Z3 and prove I1-I3 unsat."""
    decide_run = hub_ns["decide_run_job_session_action"]
    decide_cancel = hub_ns["decide_cancel_session_action"]
    guard_stop = hub_ns["guard_session_stop_or_retire"]
    is_detach = hub_ns["is_unacked_detach_rc"]
    guard_reconcile = hub_ns["guard_reconcile_preserves_remote"]
    guard_cas = hub_ns["guard_watcher_cas"]

    # I1 (Sibling Safety): Symbolically execute decide_run_job_session_action, decide_cancel_session_action,
    # and guard_session_stop_or_retire over unconstrained parameters when >=1 co-packed sibling remains running.
    r0_post, r1_post, r2_post = z3.Bools("r0_post r1_post r2_post")
    any_sibling_running = z3.Or(r0_post, r1_post, r2_post)
    leased, has_session, is_ephemeral, in_retain, has_chain = z3.Bools(
        "leased has_session is_ephemeral in_retain has_chain"
    )
    job_was_running, is_local, alive, is_windows, had_watcher = z3.Bools(
        "job_was_running is_local alive is_windows had_watcher"
    )
    rc = z3.Int("rc")

    run_act = decide_run(
        leased=leased,
        rc=rc,
        has_session=has_session,
        is_ephemeral=is_ephemeral,
        in_retain_tiers=in_retain,
        has_chain_dep=has_chain,
        other_running=any_sibling_running,
        ops=_Z3BoolOps,
    )
    cancel_act = decide_cancel(
        leased=leased,
        job_was_running=job_was_running,
        is_local=is_local,
        alive=alive,
        is_windows=is_windows,
        had_watcher_or_reattach=had_watcher,
        other_running=any_sibling_running,
        ops=_Z3BoolOps,
    )
    nonforce_release = guard_stop(other_running=any_sibling_running, force=z3.BoolVal(False), ops=_Z3BoolOps)

    any_stop_or_retire = z3.Or(
        run_act["retire_fatal"],
        run_act["retire_ephemeral"],
        run_act["stop_nonleased"],
        cancel_act["retire_lease"],
        cancel_act["stop_nonleased"],
        cancel_act["defer_signal"],
        nonforce_release,
    )
    _prove_unsat(z3.And(any_sibling_running, any_stop_or_retire))

    # I2 (Artifact Preservation): Symbolically unroll 4 arbitrary status()/probe(None)/probe(True) steps
    # after an unacknowledged detach exit (143, 75, 76).
    detach_rc = z3.Int("detach_rc")
    s_running = is_detach(detach_rc, ops=_Z3BoolOps)
    s_pid_live = z3.BoolVal(False)
    s_pending = is_detach(detach_rc, ops=_Z3BoolOps)
    s_deleted = z3.BoolVal(False)

    for step in range(4):
        is_status = z3.Bool(f"is_status_{step}")
        probe_none = z3.Bool(f"probe_none_{step}")
        probe_true = z3.Not(probe_none)
        spawn_ok = z3.Bool(f"spawn_ok_{step}")
        preserves = guard_reconcile(
            is_status_query=is_status,
            pid_alive=s_pid_live,
            is_local=z3.BoolVal(False),
            has_session=z3.BoolVal(True),
            cancel_requested=z3.BoolVal(False),
            probe_is_true=probe_true,
            probe_is_none=probe_none,
            ops=_Z3BoolOps,
        )
        s_running = z3.And(s_running, preserves)
        s_deleted = z3.Or(s_deleted, z3.Not(preserves))
        next_live = z3.If(is_status, s_pid_live, z3.If(s_pid_live, z3.BoolVal(True), z3.And(probe_true, spawn_ok)))
        next_pend = z3.If(is_status, s_pending, z3.If(s_pid_live, z3.BoolVal(False), z3.Not(z3.And(probe_true, spawn_ok))))
        s_pid_live, s_pending = next_live, next_pend

    _prove_unsat(z3.And(
        z3.Or(detach_rc == 143, detach_rc == 75, detach_rc == 76),
        z3.Or(z3.Not(s_running), s_deleted, z3.Not(z3.Or(s_pending, s_pid_live))),
    ))

    # I3 (CAS Ownership): Symbolically verify post-claim guard_watcher_cas rejects stale_pid across both
    # active newer watcher (cur_pid > 0, cur_pid != stale_pid) and detached NULL state (cur_pid == 0).
    cur_pid = z3.Int("cur_pid")
    stale_pid = z3.Int("stale_pid")
    cur_status = z3.Int("cur_status")
    cur_note, stale_note, stale_status = z3.Ints("cur_note stale_note stale_status")

    cas_ok = guard_cas(
        status_is_running=(cur_status == 1),
        current_pid_is_null=(cur_pid == 0),
        current_pid_eq_actor=(cur_pid == stale_pid),
        is_initial_claim=False,
        ops=_Z3BoolOps,
    )
    post_pid = z3.If(cas_ok, z3.IntVal(0), cur_pid)
    post_status = z3.If(cas_ok, stale_status, cur_status)
    post_note = z3.If(cas_ok, stale_note, cur_note)

    _prove_unsat(z3.And(
        stale_pid > 0,
        cur_pid >= 0,
        cur_pid != stale_pid,
        z3.Or(post_pid != cur_pid, post_status != cur_status, post_note != cur_note),
    ))


def test_z3_smt_proof_i1_i2_i3():
    """Verify live decision & guard functions in colab_hub.py satisfy I1, I2, and I3 via Z3 unsat."""
    run_z3_proofs_against_hub(HUB)


def test_code_level_live_mutations_caught_by_both_z3_and_state_machine(monkeypatch):
    """Anti-theater: mutate live HUB functions in colab_hub.py and verify BOTH Z3 and real SQLite state machine fail."""
    # M1: Code-level mutation dropping sibling safety in guard_session_stop_or_retire -> caught by Z3 AND state machine!
    with monkeypatch.context() as mp:
        mp.setitem(HUB, "guard_session_stop_or_retire", lambda *, other_running, force=False, ops=HUB["_PyBoolOps"]: z3.BoolVal(True) if ops is _Z3BoolOps else True)
        with pytest.raises(AssertionError, match="Expected unsat, got sat"):
            run_z3_proofs_against_hub(HUB)
        sm = ColabHubStateMachine()
        try:
            sm.copack_submit("A100")
            sm.copack_submit("A100")
            sm.dispatch_tick()
            sm.probe_alive_true(0, 137)  # Job 0 crashes with fatal rc=137 while sibling Job 1 still runs
            with pytest.raises(AssertionError, match="I1 violated"):
                sm.check_safety_invariants()
        finally:
            sm.teardown()

    # M2: Code-level mutation dropping probe_is_none protection in guard_reconcile_preserves_remote -> caught by Z3 AND state machine!
    with monkeypatch.context() as mp:
        mp.setitem(
            HUB,
            "guard_reconcile_preserves_remote",
            lambda *, is_status_query, pid_alive, is_local, has_session, cancel_requested, probe_is_true, probe_is_none, ops=HUB["_PyBoolOps"]: (
                ops.or_(is_status_query, pid_alive, ops.and_(ops.not_(is_local), has_session, ops.not_(cancel_requested), probe_is_true))
            ),
        )
        with pytest.raises(AssertionError, match="Expected unsat, got sat"):
            run_z3_proofs_against_hub(HUB)
        sm = ColabHubStateMachine()
        try:
            sm.submit("A100", "explore", False)
            sm.dispatch_tick()
            sm.signal_detach_143(0)
            sm.transient_probe_none(0)
            with pytest.raises(AssertionError, match="I2 violated"):
                sm.check_safety_invariants()
        finally:
            sm.teardown()

    # M3: Code-level mutation weakening guard_watcher_cas to NULL-accepting (the pre-fix bug!) -> caught by Z3 AND state machine!
    with monkeypatch.context() as mp:
        mp.setitem(
            HUB,
            "guard_watcher_cas",
            lambda *, status_is_running, current_pid_is_null, current_pid_eq_actor, is_initial_claim=False, ops=HUB["_PyBoolOps"]: (
                ops.and_(status_is_running, ops.or_(current_pid_is_null, current_pid_eq_actor))
            ),
        )
        with pytest.raises(AssertionError, match="Expected unsat, got sat"):
            run_z3_proofs_against_hub(HUB)
        sm = ColabHubStateMachine()
        try:
            sm.submit("A100", "explore", False)
            sm.dispatch_tick()
            sm.signal_detach_143(0)  # Job is now runner_pid=None, reattach_pending=1
            with pytest.raises(AssertionError):
                sm.stale_watcher_late_exit(0, 1)  # Stale watcher clobbers NULL-pid detached job!
                sm.check_safety_invariants()
        finally:
            sm.teardown()


_STOP_GUARD_NAMES = {
    "guard_session_stop_or_retire",
    "decide_run_job_session_action",
    "decide_cancel_session_action",
}


def _expr_uses_guard(node: ast.AST, guarded_vars: set[str]) -> bool:
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name) and sub.func.id in _STOP_GUARD_NAMES:
            return True
        if isinstance(sub, ast.Name) and sub.id in guarded_vars:
            return True
    return False


def verify_colab_hub_ast_obligations(source: str) -> list[str]:
    """Decidable AST check over colab_hub.py call sites & SQL statements for I1 and I3."""
    tree = ast.parse(source)
    issues: list[str] = []
    funcs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}

    for fn_name, fn in funcs.items():
        # Collect variables tainted by guard_session_stop_or_retire / decide_*_session_action,
        # or assigned True inside an If branch conditioned on such a guard variable.
        guarded_vars: set[str] = set()
        has_early_guard_return = False
        for _ in range(3):
            for stmt in ast.walk(fn):
                if isinstance(stmt, ast.Assign) and _expr_uses_guard(stmt.value, guarded_vars):
                    for tgt in stmt.targets:
                        if isinstance(tgt, ast.Name):
                            guarded_vars.add(tgt.id)
                if isinstance(stmt, ast.If) and _expr_uses_guard(stmt.test, guarded_vars):
                    if any(isinstance(b, ast.Return) for b in stmt.body):
                        has_early_guard_return = True
                    for sub in ast.walk(stmt):
                        if isinstance(sub, ast.Assign):
                            for tgt in sub.targets:
                                if isinstance(tgt, ast.Name):
                                    guarded_vars.add(tgt.id)

        # Track enclosing If conditions for every statement in fn
        parent_map: dict[ast.AST, ast.AST] = {}
        for parent in ast.walk(fn):
            for child in ast.iter_child_nodes(parent):
                parent_map[child] = parent

        def _is_control_guarded(target: ast.AST) -> bool:
            if has_early_guard_return:
                return True
            cur: ast.AST | None = target
            while cur is not None and cur is not fn:
                if isinstance(cur, ast.If) and _expr_uses_guard(cur.test, guarded_vars):
                    return True
                cur = parent_map.get(cur)
            return False

        for node in ast.walk(fn):
            if not isinstance(node, ast.Call):
                continue
            # 1. Every _stop_session(...) call outside _stop_session definition must be control-dependent on I1 guard.
            if isinstance(node.func, ast.Name) and node.func.id == "_stop_session":
                if not _is_control_guarded(node):
                    issues.append(f"{fn_name}:{node.lineno}: unguarded _stop_session() call")

            # 2. Check SQL execute(...) strings for RETIRING_LEASE and watcher-side UPDATE jobs CAS.
            if isinstance(node.func, ast.Attribute) and node.func.attr == "execute" and node.args:
                sql_node = node.args[0]
                sql_str = sql_node.value if (isinstance(sql_node, ast.Constant) and isinstance(sql_node.value, str)) else ""
                uses_retiring = any(
                    isinstance(sub, ast.Name) and sub.id == "RETIRING_LEASE" for sub in ast.walk(node)
                )
                if uses_retiring and "UPDATE leases" in sql_str and not _is_control_guarded(node):
                    issues.append(f"{fn_name}:{node.lineno}: unguarded RETIRING_LEASE update on leases")

                if fn_name in {"_finalize_remote_watcher", "_reconcile"} and "UPDATE jobs" in sql_str:
                    if not re.search(r"\brunner_pid\s*(?:=|\bIS\b)\s*\?", sql_str, flags=re.I):
                        issues.append(f"{fn_name}:{node.lineno}: watcher/reconcile UPDATE jobs missing runner_pid CAS in WHERE")
                    if re.search(r"runner_pid\s+IS\s+NULL\s+OR", sql_str, flags=re.I):
                        issues.append(f"{fn_name}:{node.lineno}: post-claim UPDATE jobs permits runner_pid IS NULL")
                if fn_name == "_finish" and "UPDATE jobs" in sql_str:
                    # The owner_pid branch (inside `if owner_pid is not None:`) must enforce runner_pid CAS.
                    anc = node
                    in_owner_if = False
                    while anc is not None and anc is not fn:
                        if isinstance(anc, ast.If) and any(
                            isinstance(s, ast.Name) and s.id == "owner_pid" for s in ast.walk(anc.test)
                        ):
                            in_owner_if = True
                            break
                        anc = parent_map.get(anc)
                    if in_owner_if:
                        if not re.search(r"\brunner_pid\s*(?:=|\bIS\b)\s*\?", sql_str, flags=re.I):
                            issues.append(f"_finish:{node.lineno}: owner_pid UPDATE jobs missing runner_pid CAS")
                        if re.search(r"runner_pid\s+IS\s+NULL\s+OR", sql_str, flags=re.I):
                            issues.append(f"_finish:{node.lineno}: owner_pid UPDATE jobs permits runner_pid IS NULL")
    return issues


def test_ast_callsite_and_sql_cas_obligations_on_colab_hub():
    src = "\n".join(
        p.read_text(encoding="utf-8")
        for p in sorted((COLAB_HUB_PY.parent / "colab").glob("*.py"))
    )
    assert verify_colab_hub_ast_obligations(src) == []

    # Negative AST test 1: unguarded _stop_session call injected into _finalize_remote_watcher is caught!
    bad_stop = src.replace("job_id = job[\"id\"]", "job_id = job[\"id\"]\n    _stop_session(job[\"session\"])", 1)
    assert any("unguarded _stop_session" in e for e in verify_colab_hub_ast_obligations(bad_stop))

    # Negative AST test 2: unguarded RETIRING_LEASE SQL update is caught!
    bad_retire = src.replace("if act[\"retire_fatal\"]:", "if True:", 1)
    assert any("unguarded RETIRING_LEASE" in e for e in verify_colab_hub_ast_obligations(bad_retire))

    # Negative AST test 3: dropping runner_pid CAS or re-introducing `runner_pid IS NULL OR` in watcher SQL is caught!
    bad_cas = src.replace(
        "WHERE id=? AND status='running' AND runner_pid IS ?",
        "WHERE id=? AND status='running' AND (runner_pid IS NULL OR runner_pid=?)",
        1,
    )
    assert any("permits runner_pid IS NULL" in e for e in verify_colab_hub_ast_obligations(bad_cas))


def test_zero_hypothesis_residue_in_repo():
    assert not (REPO_ROOT / ".hypothesis").exists()
    assert not (Path.cwd() / ".hypothesis").exists()


def test_proofline_graceful_fallback_when_unavailable(tmp_path, monkeypatch, capsys):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "net.py").write_text("import torch\ndef build(): return None\n", encoding="utf-8")
    monkeypatch.setenv("RDS_PROOFLINE_ROOT", "off")

    args = SimpleNamespace(
        vram_gb=5.5,
        compute_pct=35.0,
        bw_pct=25.0,
        max_slowdown=1.2,
        pack_high_gpu=True,
        share_local=False,
        idle_lease_sec=7200,
        model_spec="net.py:build",
        input_shape="4,32",
        dtype="bf16",
        gpus="L4,T4",
        repo_root=repo,
    )
    wl = HUB["build_workload_profile"](args)
    assert wl["vram_gb"] == 5.5 and wl["compute_pct"] == 35.0 and wl["bw_pct"] == 25.0
    assert "bottleneck" not in wl
    assert "Using Colab workload estimates" in capsys.readouterr().err


def test_live_proofline_zero_gpu_roofline_regimes_and_g4_a100_copacking(tmp_path, monkeypatch):
    pytest.importorskip("torch")
    monkeypatch.delenv("RDS_PROOFLINE_ROOT", raising=False)
    monkeypatch.delenv("PROOFLINE_ROOT", raising=False)
    proofline = HUB["_load_proofline"](REPO_ROOT)
    if proofline is None:
        pytest.skip("proofline sibling package not present in this environment")

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "models.py").write_text(
        "import torch.nn as nn\n"
        "def serial_net():\n"
        "    return nn.Sequential(*[nn.Linear(16, 16) for _ in range(16)])\n"
        "class _MemNet(nn.Module):\n"
        "    def __init__(self):\n"
        "        super().__init__()\n"
        "        self.n = nn.LayerNorm(4096)\n"
        "    def forward(self, x):\n"
        "        return self.n(x) * 2.0 + 1.0\n"
        "def memory_net():\n"
        "    return _MemNet()\n"
        "def compute_net():\n"
        "    return nn.Linear(4096, 4096, bias=False)\n",
        encoding="utf-8",
    )

    def _profile(factory: str, shape: str, gpus: str = "L4,T4", vram_gb: float = 0.5):
        return HUB["build_workload_profile"](SimpleNamespace(
            vram_gb=vram_gb, compute_pct=30.0, bw_pct=30.0, max_slowdown=1.25,
            pack_high_gpu=True, share_local=False, idle_lease_sec=7200,
            model_spec=f"models.py:{factory}", input_shape=shape,
            dtype="bf16", gpus=gpus, repo_root=repo,
        ))

    w_serial = _profile("serial_net", "1,16", gpus="L4,T4", vram_gb=0.5)
    w_mem = _profile("memory_net", "256,4096", gpus="A100", vram_gb=0.5)
    w_comp = _profile("compute_net", "4096,4096", gpus="A100", vram_gb=0.5)

    for w in (w_serial, w_mem, w_comp):
        assert HUB["PROOFLINE_FIELDS"] <= w.keys()
        assert w["bottleneck"] in {"compute", "memory", "serial"}
        assert w["t_floor_ms"] > 0.0
        assert 0.0 <= w["compute_pct"] <= 100.0
        assert 0.0 <= w["bw_pct"] <= 100.0
        assert w["vram_gb"] >= 0.5 and w["proofline_vram_gb"] > 0.0

    assert w_serial["bottleneck"] == "serial" and w_serial["profiled_gpu"] == "L4"
    assert w_serial["proofline_vram_gb"] < 0.1
    assert w_mem["bottleneck"] == "memory" and w_mem["bw_pct"] > w_mem["compute_pct"]
    assert w_comp["bottleneck"] == "compute" and w_comp["compute_pct"] > 50.0

    # User explicit larger --vram-gb (e.g. external replay buffer / larger real batch) is preserved via max(user, proofline)!
    w_big_user = _profile("serial_net", "1,16", gpus="A100", vram_gb=24.0)
    assert w_big_user["vram_gb"] == 24.0
    ok_spill, note_spill = HUB["evaluate_lease_packing"]("A100", [w_big_user], w_big_user)
    assert ok_spill is False and "spill" in note_spill

    # Target-tier fidelity: L4 has larger t_floor_ms than H100 on the same compute_net.
    w_comp_l4 = _profile("compute_net", "4096,4096", gpus="L4")
    w_comp_h100 = _profile("compute_net", "4096,4096", gpus="H100")
    assert w_comp_l4["t_floor_ms"] > w_comp_h100["t_floor_ms"] * 3.0

    # Co-packing on G4 admits two tiny serial jobs, while rejecting two heavy compute-saturating jobs on A100.
    ok_g4, note_g4 = HUB["evaluate_lease_packing"]("G4", [w_serial], w_serial)
    assert ok_g4 is True and "co-packed" in note_g4
    ok_heavy, note_heavy = HUB["evaluate_lease_packing"]("A100", [w_comp], w_comp)
    assert ok_heavy is False and "contention" in note_heavy


def test_stage2_exclusive_and_copack_provenance_preserving_done_seal(tmp_path, monkeypatch, capsys):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "train.py").write_text(
        "import argparse\nfrom pathlib import Path\n"
        "p = argparse.ArgumentParser(); p.add_argument('--out-dir', type=Path, required=True)\n"
        "a = p.parse_args()\n(a.out_dir / 'ok.txt').write_text('1', encoding='utf-8')\n",
        encoding="utf-8",
    )
    (repo / "TABLE_PLAN.md").write_text(
        "# Table 1 Main Skeleton\n- Metric: R2 ↑ (3 seeds FP32)\n- Baselines: zero-step, MLP\n",
        encoding="utf-8",
    )
    hub_dir = tmp_path / "hub"
    monkeypatch.setitem(HUB, "fetch_pool_state", lambda *_a, **_kw: _demo_pool(0))
    monkeypatch.setitem(HUB, "_pool_command", lambda cmd: subprocess.CompletedProcess(cmd, 0, "", ""))
    monkeypatch.setitem(HUB, "probe_remote_gpu", lambda _s: {"gpu_util": 10.0, "mem_util": 10.0, "free_mib": 35000.0})
    monkeypatch.setitem(HUB, "_bash", shlex.split)
    monkeypatch.setattr(subprocess, "Popen", lambda *_a, **_kw: SimpleNamespace(wait=lambda: 0))

    # 1. Two explore jobs co-pack onto one A100 and record mutual copacked_siblings + provenance without touching DONE-sealed run_meta.json.
    for nm in ("exp_a", "exp_b"):
        assert HUB["main"]([
            "--hub-dir", str(hub_dir), "submit", "--repo-root", str(repo),
            "--script", "train.py", "--out-dir", str(tmp_path / nm), "--name", nm,
            "--gpus", "A100", "--vram-gb", "4.0", "--compute-pct", "20", "--bw-pct", "20",
            "--no-smoke", "--no-dispatch", "--no-daemon", "--json",
        ]) == 0
        capsys.readouterr()

    HUB["dispatch_tick"](hub_dir, spawn_workers=False)
    with HUB["_db"](hub_dir) as db:
        rows = {r["name"]: dict(r) for r in db.execute("SELECT * FROM jobs")}
    ja, jb = rows["exp_a"], rows["exp_b"]
    assert ja["session"] == jb["session"]
    assert json.loads(ja["copacked_siblings"]) == [jb["id"]]
    assert json.loads(jb["copacked_siblings"]) == [ja["id"]]
    assert ja["stage"] == "explore" and ja["exclusive"] == 0

    out_a = tmp_path / "exp_a"
    out_a.mkdir(parents=True, exist_ok=True)
    sealed_bytes = b'{"metric": 0.95}\n'
    (out_a / "run_meta.json").write_bytes(sealed_bytes)
    sha = hashlib.sha256(sealed_bytes).hexdigest()
    (out_a / "DONE").write_text(f"{sha}  run_meta.json\n", encoding="utf-8")

    out_b = tmp_path / "exp_b"
    out_b.mkdir(parents=True, exist_ok=True)

    assert HUB["_run_job"](hub_dir, None, ja["id"]) == 0
    assert HUB["_run_job"](hub_dir, None, jb["id"]) == 0

    assert (out_a / "run_meta.json").read_bytes() == sealed_bytes
    prov_a = json.loads((out_a / "hub_provenance.json").read_text(encoding="utf-8"))
    assert prov_a["co_packed"] is True and prov_a["copacked_siblings"] == [jb["id"]]

    meta_b = json.loads((out_b / "run_meta.json").read_text(encoding="utf-8"))
    assert meta_b["hub_provenance"]["co_packed"] is True and meta_b["exclusive"] is False

    # 2. Stage-2 submission forces exclusive=1 and refuses to co-pack onto a busy lease.
    assert HUB["main"]([
        "--hub-dir", str(hub_dir), "submit", "--repo-root", str(repo),
        "--script", "train.py", "--out-dir", str(tmp_path / "s2"), "--name", "paper_run",
        "--gpus", "A100", "--stage", "stage2",
        "--no-smoke", "--no-dispatch", "--no-daemon", "--json",
    ]) == 0
    s2 = json.loads(capsys.readouterr().out)
    assert s2["stage"] == "stage2" and s2["exclusive"] == 1
