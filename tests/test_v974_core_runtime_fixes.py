"""Regression tests for v9.7.4 core runtime, swarm, CLI, routing, and hygiene fixes."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPTS = REPO / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import bootstrap  # noqa: E402
from rds.kernel import setup as bootstrap_profile  # noqa: E402  # noqa: E402
import dispatch_gpt  # noqa: E402
import doctor  # noqa: E402
from rds.memory import obelisk as obelisk_bridge  # noqa: E402  # noqa: E402
from rds.memory import obelisk as obelisk_cli  # noqa: E402  # noqa: E402
from rds.compute import quota as quota_router  # noqa: E402  # noqa: E402
from rds.compute import quota as quota_store  # noqa: E402  # noqa: E402
import rds_cli  # noqa: E402
from rds.compute import fleet as cf  # noqa: E402  # noqa: E402
from rds.compute import fleet as cl  # noqa: E402  # noqa: E402
from rds.memory import frontier as rds_frontier  # noqa: E402  # noqa: E402
from rds.memory import frontier_align as fa  # noqa: E402  # noqa: E402
from rds.memory import frontier_align as rds_frontier_cli  # noqa: E402  # noqa: E402
from rds.kernel import fs as rds_fs_util  # noqa: E402  # noqa: E402
from rds.compute import harness as rds_harness  # noqa: E402  # noqa: E402
from rds.compute import harness_route as hr  # noqa: E402  # noqa: E402
from rds.kernel import profile as rds_profile  # noqa: E402  # noqa: E402
from rds.compute import swarm_engine as rds_swarm  # noqa: E402  # noqa: E402
from rds.compute import swarm_iface as rds_swarm_cli  # noqa: E402  # noqa: E402
import rds_swarm_mcp  # noqa: E402
from rds.compute import swarm_runner as rds_swarm_runner  # noqa: E402  # noqa: E402
from rds.compute import swarm_store as sw_store  # noqa: E402  # noqa: E402
from rds.compute import swarm_engine as rds_swarm_tree  # noqa: E402  # noqa: E402
from rds.kernel import update as rds_update  # noqa: E402  # noqa: E402
from rds.kernel import workspace as rds_workspace  # noqa: E402  # noqa: E402
import sync_skills  # noqa: E402


# P0: sync_skills.auto_upgrade_local_profile -> rds_profile.POINTER_FILE

def test_p0_sync_skills_auto_upgrade_uses_pointer_file_and_skips_dev_branch(tmp_path: Path, monkeypatch):
    prof_p = tmp_path / "profile.json"
    ptr_p = tmp_path / "profile_path.txt"
    prof_p.write_text(json.dumps({"rds_version": "9.7.0", "vault": "/v"}), encoding="utf-8")
    ptr_p.write_text(str(prof_p) + "\n", encoding="utf-8")

    monkeypatch.setattr(rds_profile, "POINTER_FILE", ptr_p)
    monkeypatch.setattr(rds_profile, "_is_on_dev_branch", lambda _repo=None: False)
    monkeypatch.setattr(rds_profile, "auto_upgrade_profile_if_safe", lambda **_kw: None)
    monkeypatch.setattr(rds_profile, "resolve_profile_path", lambda: prof_p)
    monkeypatch.setattr(rds_profile, "check_upgrade_reinit", lambda **_kw: {"needed": True, "severity": "minor"})
    monkeypatch.setattr(rds_profile, "current_rds_version", lambda: "9.7.4")

    # Positive: upgrades via POINTER_FILE without AttributeError
    rc = sync_skills.auto_upgrade_local_profile(repo=REPO)
    assert rc == 0
    upgraded = json.loads(prof_p.read_text(encoding="utf-8"))
    assert upgraded["rds_version"] == "9.7.4"
    assert "local_resource_guard" in upgraded
    assert upgraded["vault"] == "/v"

    # Negative: dev branch skips upgrade cleanly
    prof_p.write_text(json.dumps({"rds_version": "9.7.0"}), encoding="utf-8")
    monkeypatch.setattr(rds_profile, "_is_on_dev_branch", lambda _repo=None: True)
    assert sync_skills.auto_upgrade_local_profile(repo=REPO) == 0
    assert json.loads(prof_p.read_text(encoding="utf-8")) == {"rds_version": "9.7.0"}


# P1: rds_harness_route triple quota bug

def test_p1_harness_route_alias_boundary_and_quota_envelope(monkeypatch):
    # Negative: substring "pi" inside "magpie" or "copilot" must NOT penalize pi
    assert hr._pair_quota_penalty("pi", "step-5", cooldowns={"magpie": 100, "copilot": 100}, providers={}) == 0
    # Positive: exact/delimited "pi" or "pi:default" triggers cooldown penalty 2
    assert hr._pair_quota_penalty("pi", "step-5", cooldowns={"pi": 100}, providers={}) == 2
    assert hr._pair_quota_penalty("pi", "step-5", cooldowns={"pi:default": 100}, providers={}) == 2

    # Positive: summarize_providers envelope {"providers": ...} unwrapped + pace_status/available/cooled_down
    env_exhausted = {"providers": {"codex": {"pace_status": "EXHAUSTED", "available": True}}}
    env_conserve = {"providers": {"codex": {"pace_status": "CONSERVE", "available": True}}}
    env_balanced = {"providers": {"codex": {"pace_status": "BALANCED", "available": True}}}
    env_unavail = {"providers": {"codex": {"pace_status": "BALANCED", "available": False}}}
    env_cooled = {"providers": {"codex": {"pace_status": "BALANCED", "cooled_down": True}}}

    assert hr._pair_quota_penalty("codex", "gpt-5.4", cooldowns={}, providers=env_exhausted) == 2
    assert hr._pair_quota_penalty("codex", "gpt-5.4", cooldowns={}, providers=env_conserve) == 1
    assert hr._pair_quota_penalty("codex", "gpt-5.4", cooldowns={}, providers=env_balanced) == 0
    assert hr._pair_quota_penalty("codex", "gpt-5.4", cooldowns={}, providers=env_unavail) == 2
    assert hr._pair_quota_penalty("codex", "gpt-5.4", cooldowns={}, providers=env_cooled) == 2

    # End-to-end select_harness deprioritizes exhausted codex, keeps pi unaffected by magpie cooldown
    class _FakeQR:
        def load_cooldowns(self):
            return {"magpie": {"until": 9e12}}

        def fetch_gateway_state(self, allow_network=False, fresh_only=True, **_kw):
            return {"ok": True}, False

        def summarize_providers(self, _q):
            return {
                "providers": {
                    "codex": {"pace_status": "EXHAUSTED", "available": False},
                    "claude": {"pace_status": "BALANCED", "available": True},
                    "pi": {"pace_status": "BALANCED", "available": True},
                }
            }

    monkeypatch.setattr(hr, "_quota", _FakeQR())
    avail = {
        "codex": {"available": True},
        "claude": {"available": True},
        "pi": {"available": True},
        "gemini": {"available": False},
    }
    prof = {
        "quota_pools": {"coding": ["gpt-5.4", "claude-sonnet-4-6"], "research": ["step-5"]},
        "models": {"engineering-worker": "gpt-5.4", "editorial-reviewer": "claude-sonnet-4-6"},
    }
    sel = hr.select_harness("auto", role="coding", write_enabled=True, available=avail, profile=prof)
    assert sel["harness"] != "codex"
    assert sel["harness"] in ("claude", "pi")


# P1: bootstrap.upgrade_local_profile fail-closed + atomic write

def test_p1_bootstrap_upgrade_local_profile_fail_closed_and_atomic(tmp_path: Path):
    ptr = tmp_path / "ptr.txt"
    prof = tmp_path / "profile.json"
    orig = {
        "rds_version": "9.0.0",
        "vault": "/my/vault",
        "models": {"engineering-worker": "gpt-5.4"},
        "quota_pools": {"coding": ["gpt-5.4"]},
    }
    prof.write_text(json.dumps(orig), encoding="utf-8")

    # Positive: valid JSON upgraded atomically without losing existing fields
    st, out_p, added = bootstrap.upgrade_local_profile(prof, pointer_path=ptr)
    assert st == "upgraded"
    assert out_p == prof.resolve()
    assert "local_resource_guard" in added
    saved = json.loads(prof.read_text(encoding="utf-8"))
    assert saved["vault"] == "/my/vault"
    assert saved["models"]["engineering-worker"] == "gpt-5.4"
    assert list(tmp_path.glob("*.tmp")) == []

    # Negative 1: corrupt JSON raises ValueError and preserves original bytes
    corrupt_bytes = "{broken json"
    prof.write_text(corrupt_bytes, encoding="utf-8")
    with pytest.raises(ValueError, match="corrupt|unreadable"):
        bootstrap.upgrade_local_profile(prof, pointer_path=ptr)
    assert prof.read_text(encoding="utf-8") == corrupt_bytes
    assert list(tmp_path.glob("*.tmp")) == []

    # Negative 2: non-dict JSON root raises ValueError and preserves original bytes
    prof.write_text("[1, 2, 3]", encoding="utf-8")
    with pytest.raises(ValueError, match="JSON object"):
        bootstrap.upgrade_local_profile(prof, pointer_path=ptr)
    assert prof.read_text(encoding="utf-8") == "[1, 2, 3]"


# P1: rds_workspace Chinese STATUS.md colon + brief["project"] + git OSError

def test_p1_workspace_status_colon_brief_project_and_git_oserror(tmp_path: Path, monkeypatch):
    status_p = tmp_path / "STATUS.md"
    status_p.write_text(
        "# Status\n- 当前主攻：Exp-A Phase-2 (12:30, D:\\work\\proj)\n",
        encoding="utf-8",
    )
    parsed = rds_workspace._parse_status_md(status_p)
    assert parsed["focus"] == "Exp-A Phase-2 (12:30, D:\\work\\proj)"

    status_en = tmp_path / "STATUS_en.md"
    status_en.write_text("- Current Focus: task:v2:alpha\n", encoding="utf-8")
    assert rds_workspace._parse_status_md(status_en)["focus"] == "task:v2:alpha"

    # Positive: brief["project"] preferred over folder name
    proj_dir = tmp_path / "folder_fallback"
    (proj_dir / ".agents").mkdir(parents=True)
    (proj_dir / ".agents" / "brief.json").write_text(json.dumps({"project": "alpha-proj"}), encoding="utf-8")
    ws = rds_workspace.discover_workspace(proj_dir)
    assert ws["project_name"] == "alpha-proj"

    # Negative/fallback: brief["name"] then folder name when brief is non-dict
    (proj_dir / ".agents" / "brief.json").write_text(json.dumps({"name": "legacy-name"}), encoding="utf-8")
    assert rds_workspace.discover_workspace(proj_dir)["project_name"] == "legacy-name"

    (proj_dir / ".agents" / "brief.json").write_text("[]", encoding="utf-8")
    assert rds_workspace.discover_workspace(proj_dir)["project_name"] == "folder_fallback"

    # Negative: missing git binary raising OSError returns [] cleanly
    def _boom(*_a, **_kw):
        raise FileNotFoundError("git not found")

    monkeypatch.setattr(rds_workspace.subprocess, "run", _boom)
    assert rds_workspace._git_dirty_files(proj_dir) == []


# P1: rds_compute_fleet exclusive CPU lease not shadowed by additive lease

def test_p1_compute_fleet_exclusive_cpu_lease_not_shadowed(tmp_path: Path):
    lpath = tmp_path / "leases.json"
    fleet = [{
        "name": "local", "transport": "local", "reachable": True,
        "cpu_logical": 16, "load_1m": 1.0, "ram_avail_gb": 64.0, "gpus": [],
    }]
    # Exclusive CPU lease (cpu_cores=0, ram_gb=0) followed by additive CPU lease (cpu_cores=2)
    r1 = cl.reserve_slot("local", None, task="excl", owner="owner-a", cpu_cores=0, ram_gb=0.0, lease_path=lpath, pid=None)
    assert r1["ok"]
    # Simulate an existing additive lease alongside the exclusive lease in the same file
    leases = cl.load_leases(lease_path=lpath)
    add_lease = dict(leases[0], lease_id="add-1", owner="owner-b", task="additive", cpu_cores=2, ram_gb=2.0)
    leases.append(add_lease)
    cl._save_raw_leases(lpath, leases)

    # Positive: third owner MUST still be blocked by owner-a's exclusive lease
    blocked = cf.preflight_compute(
        gpus_needed=0, min_cpu=1, owner="owner-c", reserve=False, lease_path=lpath, fleet_override=fleet,
    )
    assert not blocked["ok"]
    assert any("owner-a" in c for c in blocked["conflicts"])

    # Negative control 1: same owner (owner-a) is NOT self-blocked
    same_owner = cf.preflight_compute(
        gpus_needed=0, min_cpu=1, owner="owner-a", reserve=False, lease_path=lpath, fleet_override=fleet,
    )
    assert same_owner["ok"]

    # Negative control 2: after releasing exclusive lease, additive lease alone leaves capacity for owner-c
    cl.release_slot(r1["lease"]["lease_id"], lease_path=lpath)
    allowed = cf.preflight_compute(
        gpus_needed=0, min_cpu=2, owner="owner-c", reserve=False, lease_path=lpath, fleet_override=fleet,
    )
    assert allowed["ok"]


# P1: rds_swarm 3 races (kill/prune/health pid re-read, launch_id guard, pending_mentions drain)

def test_p1_swarm_kill_prune_health_reread_fresh_pids(tmp_path: Path, monkeypatch):
    dbp = tmp_path / "swarm.db"
    st = rds_swarm.swarm_init(
        title="pid-race", project_root=tmp_path, db_path=dbp,
        workspace_mode="inherit", global_token_budget=100,
    )
    sid = st["swarm_id"]

    # Add 3 workers without launching real subprocesses
    for wname, brief in (("w_kill", "a"), ("w_prune", "b"), ("w_health", "c")):
        res_a = rds_swarm.swarm_add(
            sid, name=wname, brief=brief, project_root=tmp_path, db_path=dbp,
            spawn_fn=lambda *_a, **_kw: None,
        )
        assert res_a["ok"], res_a

    # Simulate supervisor populating pid/child_pid right when cancel_requested is set inside BEGIN IMMEDIATE
    real_get_worker = sw_store.get_worker
    injected = set()

    def _racy_get_worker(conn, s_id, wname):
        row = real_get_worker(conn, s_id, wname)
        if row and wname not in injected and int(row.get("cancel_requested") or 0) == 1:
            injected.add(wname)
            conn.execute(
                "UPDATE workers SET pid = 41001, child_pid = 41002 WHERE swarm_id = ? AND worker_name = ?",
                (s_id, wname),
            )
            return real_get_worker(conn, s_id, wname)
        return row

    monkeypatch.setattr(sw_store, "get_worker", _racy_get_worker)
    killed_seen: list[int] = []

    def _fake_kill_runner(pid):
        killed_seen.append(int(pid))

    # 1) swarm_kill sees freshly populated pid/child_pid
    res_k = rds_swarm.swarm_kill(
        sid, worker="w_kill", db_path=dbp, kill_runner=_fake_kill_runner, pid_alive_fn=lambda _p: False,
    )
    assert res_k["ok"]
    assert 41002 in res_k["killed_pids"] and 41001 in res_k["killed_pids"]

    # Negative: killing already-killed worker returns CONFLICT
    res_k2 = rds_swarm.swarm_kill(sid, worker="w_kill", db_path=dbp)
    assert not res_k2["ok"] and res_k2["error_code"] == "CONFLICT"

    # 2) swarm_prune sees freshly populated pid/child_pid
    res_p = rds_swarm.swarm_prune(
        sid, worker="w_prune", reason="bad", evidence="ev", db_path=dbp,
        kill_runner=_fake_kill_runner, pid_alive_fn=lambda _p: False,
    )
    assert res_p["ok"]
    assert 41002 in res_p["killed_pids"] and 41001 in res_p["killed_pids"]

    # 3) swarm_health budget trip sees freshly populated pid/child_pid
    conn = sw_store.connect(dbp)
    conn.execute("UPDATE workers SET tokens_used = 200 WHERE swarm_id = ? AND worker_name = 'w_health'", (sid,))
    conn.commit()
    conn.close()
    killed_before = len(killed_seen)
    res_h = rds_swarm_tree.swarm_health(
        sid, db_path=dbp, kill_runner=_fake_kill_runner, pid_alive_fn=lambda _p: False,
    )
    assert res_h["ok"]
    assert "w_health" in res_h["tripped_workers"]
    assert len(killed_seen) > killed_before


def test_p1_swarm_runner_launch_id_guard_and_pending_mentions_drain(tmp_path: Path):
    dbp = tmp_path / "swarm_runner.db"
    st = rds_swarm.swarm_init(title="runner-races", project_root=tmp_path, db_path=dbp, workspace_mode="inherit")
    sid = st["swarm_id"]
    for wname, brief in (("w_stale", "first"), ("w_drain", "work")):
        res_a = rds_swarm.swarm_add(
            sid, name=wname, brief=brief, project_root=tmp_path, db_path=dbp,
            spawn_fn=lambda *_a, **_kw: None,
        )
        assert res_a["ok"], res_a

    conn = sw_store.connect(dbp)
    lid_stale = sw_store.get_worker(conn, sid, "w_stale")["launch_id"]
    lid_drain = sw_store.get_worker(conn, sid, "w_drain")["launch_id"]
    conn.close()

    # Race 2: while w_stale is running, another launch supersedes launch_id -> stale commit must NOT clobber
    def _stale_runner(cmd, **_kw):
        c = sw_store.connect(dbp)
        c.execute(
            "UPDATE workers SET launch_id = 'newer_lid', state = 'done', gist = 'NEW_GIST' "
            "WHERE swarm_id = ? AND worker_name = 'w_stale'",
            (sid,),
        )
        c.commit()
        c.close()
        out = json.dumps({"type": "message_end", "message": {"role": "assistant", "content": "STALE_GIST"}})
        return subprocess.CompletedProcess(cmd, 0, stdout=out + "\n", stderr="")

    rc_stale = rds_swarm_runner.run_worker_once(dbp, sid, "w_stale", lid_stale, runner=_stale_runner)
    assert rc_stale == 0
    conn = sw_store.connect(dbp)
    w_s = sw_store.get_worker(conn, sid, "w_stale")
    conn.close()
    assert w_s["launch_id"] == "newer_lid"
    assert w_s["gist"] == "NEW_GIST"

    # Race 3: while w_drain is working on turn 1, swarm_post queues a @w_drain mention -> drained in turn 2
    seen_prompts: list[str] = []

    def _drain_runner(cmd, **kw):
        prompt = kw.get("input") or (cmd[-1] if cmd else "")
        seen_prompts.append(str(prompt))
        if len(seen_prompts) == 1:
            post_res = rds_swarm.swarm_post(
                sid, author="coordinator", body="@w_drain please address follow-up",
                db_path=dbp, spawn_fn=lambda *_a, **_kw: None,
            )
            assert "w_drain" in post_res["queued_for_working"]
        out = json.dumps({
            "type": "message_end",
            "message": {"role": "assistant", "content": f"TURN_{len(seen_prompts)}_OK"},
        })
        return subprocess.CompletedProcess(cmd, 0, stdout=out + "\n", stderr="")

    rc_drain = rds_swarm_runner.run_worker_once(dbp, sid, "w_drain", lid_drain, runner=_drain_runner)
    assert rc_drain == 0
    assert len(seen_prompts) == 2
    assert "please address follow-up" in seen_prompts[1]
    conn = sw_store.connect(dbp)
    w_d = sw_store.get_worker(conn, sid, "w_drain")
    conn.close()
    assert w_d["state"] == "done"
    assert json.loads(w_d["pending_mentions"] or "[]") == []
    assert w_d["gist"] == "TURN_2_OK"

    # Negative: failed worker does NOT drain queued pending_mentions
    res_af = rds_swarm.swarm_add(
        sid, name="w_fail", brief="fail", project_root=tmp_path, db_path=dbp,
        spawn_fn=lambda *_a, **_kw: None,
    )
    assert res_af["ok"], res_af
    conn = sw_store.connect(dbp)
    lid_fail = sw_store.get_worker(conn, sid, "w_fail")["launch_id"]
    conn.close()
    fail_turns = 0

    def _fail_runner(cmd, **_kw):
        nonlocal fail_turns
        fail_turns += 1
        rds_swarm.swarm_post(
            sid, author="coordinator", body="@w_fail extra note",
            db_path=dbp, spawn_fn=lambda *_a, **_kw: None,
        )
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="fatal failure")

    rc_f = rds_swarm_runner.run_worker_once(dbp, sid, "w_fail", lid_fail, runner=_fail_runner)
    assert rc_f == 1
    assert fail_turns == 1


# P1: dispatch_gpt verify_cmd timeout + sanitized task_id + git OSError

def test_p1_dispatch_gpt_verify_timeout_task_id_and_git_oserror(tmp_path: Path, monkeypatch):
    _rds_exec = __import__("rds.compute.exec", fromlist=["*"])
    monkeypatch.setattr(_rds_exec, "detect_provider_backend", lambda: "codex")
    monkeypatch.setattr(_rds_exec, "build_codex_exec_cmd", lambda *a, **kw: ["fake-cli"])
    monkeypatch.setattr(fa, "record_offload_event", lambda *a, **kw: None)

    def _fake_exec(_cmd, *, out_file, **_kw):
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_text("worker reply body", encoding="utf-8")
        p = subprocess.CompletedProcess(["fake-cli"], 0, stdout="", stderr="")
        p.actual_model = "gpt-5.4"
        return p

    monkeypatch.setattr(_rds_exec, "run_agent_exec", _fake_exec)
    monkeypatch.setattr(dispatch_gpt.awd, "git_changed_files", lambda _r: [])
    monkeypatch.setattr(dispatch_gpt.awd, "hash_paths", lambda _r, _p: {})
    dispatch_gpt.register_taste_provider(lambda **_kw: "")
    monkeypatch.setattr(
        dispatch_gpt.awd, "accept_deliverable",
        lambda *_a, **_kw: {"ok": True, "changed": [], "all_changed": [], "protected_files": [], "errors": []},
    )

    # Positive: sanitized task_id with "/" and ":" + passing verify_cmd
    out_p = tmp_path / "reply.txt"
    ledger_p = tmp_path / "ledger.jsonl"
    try:
        res_ok = dispatch_gpt.dispatch_worker(
            repo=tmp_path, task_id="exp/a:b*c", prompt="hello", sandbox="read-only",
            pure_reasoning=False, verify_cmd="echo ok", out_path=out_p, ledger=ledger_p,
            verifier_fn=lambda *_a, **_kw: (True, "passed", "ok"),
        )
    finally:
        dispatch_gpt.register_taste_provider(None)
    assert res_ok["ok"] is True
    assert res_ok["verify_ok"] is True
    assert res_ok["verify_status"] == "passed"
    assert out_p.read_text(encoding="utf-8").strip() == "worker reply body"

    # Negative: verify_cmd timeout returns structured result instead of crashing
    def _timeout_run(cmd, **_kw):
        raise subprocess.TimeoutExpired(cmd, 180)

    monkeypatch.setattr(dispatch_gpt.subprocess, "run", _timeout_run)
    res_to = dispatch_gpt.dispatch_worker(
        repo=tmp_path, task_id="exp/timeout:1", prompt="hello", sandbox="read-only",
        pure_reasoning=False, verify_cmd="sleep 999", out_path=out_p, ledger=ledger_p,
    )
    assert res_to["ok"] is False
    assert res_to["verify_ok"] is False
    assert res_to["verify_status"] == "timeout"
    assert ledger_p.is_file() and len(ledger_p.read_text(encoding="utf-8").splitlines()) == 2

    # Negative: git rev-parse raising OSError in workspace-write returns structured rc=2
    def _git_missing(*_a, **_kw):
        raise FileNotFoundError("git missing")

    monkeypatch.setattr(dispatch_gpt.subprocess, "run", _git_missing)
    res_git = dispatch_gpt.dispatch_worker(
        repo=tmp_path, task_id="git_err", prompt="edit", sandbox="workspace-write",
    )
    assert res_git["ok"] is False
    assert res_git["returncode"] == 2
    assert "git" in res_git["stderr"].lower()


# P1: rds_frontier_align `--` before query & rds_frontier digest `--query=`

def test_p1_frontier_leading_dash_query_align_and_digest(tmp_path: Path, monkeypatch):
    captured: list[list[str]] = []

    class _FakeProc:
        pid = 12345

    def _fake_popen(cmd, **_kw):
        captured.append(list(cmd))
        return _FakeProc()

    monkeypatch.setattr(fa.subprocess, "Popen", _fake_popen)
    info = fa.spawn_async_align("-new-arch attention", project_root=tmp_path, days=30, max_papers=5)
    assert info["pid"] == 12345
    cmd = captured[0]
    dd_idx = cmd.index("--")
    assert cmd[dd_idx + 1] == "-new-arch attention"
    assert "--days" in cmd[:dd_idx] and "--root" in cmd[:dd_idx]

    # Verify rds_frontier CLI parses the spawned align argv cleanly with leading dash
    seen_q: list[str] = []
    monkeypatch.setattr(
        fa, "align_frontier",
        lambda q, **_kw: seen_q.append(q) or {"align_id": "x", "alignment": {}, "saved_ids": []},
    )
    rc = __import__('rds.memory.frontier_align', fromlist=['main_frontier']).main_frontier(cmd[cmd.index("align") :])
    assert rc == 0
    assert seen_q == ["-new-arch attention"]

    # Negative: align without query/--latest/--status returns exit 2
    assert __import__('rds.memory.frontier_align', fromlist=['main_frontier']).main_frontier(["align", "--root", str(tmp_path)]) == 2

    # Positive: digest --async forwards --query=<val> (works with leading dash)
    from rds.memory import frontier_align as fw

    fwd_seen: list[list[str]] = []
    monkeypatch.setattr(
        fw, "spawn_async_job",
        lambda _kind, fwd, **_kw: fwd_seen.append(list(fwd)) or {"pid": 77, "log_path": "x.log"},
    )
    rc_d = __import__('rds.memory.frontier_align', fromlist=['main_frontier']).main_frontier(["digest", "--async", "--query=-leading-dash"])
    assert rc_d == 0
    assert "--query=-leading-dash" in fwd_seen[0]


# P1: rds_harness Gemini delta:true stream + full stderr classification/tail

def test_p1_harness_gemini_delta_stream_and_stderr_tail_classification(tmp_path: Path, monkeypatch):
    # Positive: concatenates delta:true chunks
    stream_deltas = "\n".join([
        json.dumps({"type": "message", "role": "assistant", "content": "Hello ", "delta": True}),
        json.dumps({"type": "message", "role": "assistant", "content": "world!", "delta": True}),
        json.dumps({"type": "result", "stats": {"total_tokens": 12}}),
    ])
    parsed = rds_harness.parse_stream("gemini", stream_deltas)
    assert parsed["text"] == "Hello world!"
    assert parsed["token_usage"]["total_tokens"] == 12

    # Positive: result.response still wins over preceding deltas
    stream_with_resp = "\n".join([
        json.dumps({"type": "message", "role": "assistant", "content": "part1 ", "delta": True}),
        json.dumps({"type": "message", "role": "assistant", "content": "part2", "delta": True}),
        json.dumps({"type": "result", "response": "FINAL_RESPONSE"}),
    ])
    assert rds_harness.parse_stream("gemini", stream_with_resp)["text"] == "FINAL_RESPONSE"

    # Negative: non-delta messages do NOT concatenate
    stream_non_delta = "\n".join([
        json.dumps({"type": "message", "role": "assistant", "content": "first"}),
        json.dumps({"type": "message", "role": "assistant", "content": "second"}),
    ])
    assert rds_harness.parse_stream("gemini", stream_non_delta)["text"] == "second"

    # Positive: 429 buried after >700 chars of stderr noise still triggers fallback + keeps tail
    monkeypatch.setattr(rds_harness, "harness_executable", lambda h, **_kw: [h])
    monkeypatch.setattr(quota_router, "record_rate_limit", lambda *_a, **_kw: None)
    calls: list[str] = []

    def _noisy_rl_runner(cmd, **_kw):
        calls.append(cmd[0])
        if len(calls) == 1:
            noisy = ("WARN init line\n" * 60) + "HTTP 429 Too Many Requests: quota_tail_marker"
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr=noisy)
        out = json.dumps({"type": "message_end", "message": {"role": "assistant", "content": "FALLBACK_OK"}})
        return subprocess.CompletedProcess(cmd, 0, stdout=out + "\n", stderr="")

    res = rds_harness.spawn(
        "codex", "hi", cwd=tmp_path, model="gpt-5.4",
        fallback_pairs=[("pi", "step-5")], runner=_noisy_rl_runner,
    )
    assert res["ok"] is True
    assert res["text"] == "FALLBACK_OK"
    assert len(res["attempts"]) == 2
    assert "quota_tail_marker" in (res["attempts"][0]["error"] or "")

    # Negative: non-retryable generic error does NOT trigger fallback
    calls.clear()

    def _generic_fail(cmd, **_kw):
        calls.append(cmd[0])
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="syntax error in user script")

    res_no_fb = rds_harness.spawn(
        "codex", "hi", cwd=tmp_path, model="gpt-5.4",
        fallback_pairs=[("pi", "step-5")], runner=_generic_fail,
    )
    assert res_no_fb["ok"] is False
    assert len(res_no_fb["attempts"]) == 1


# P1: rds_swarm_mcp._read_message arbitrary header order

def test_p1_swarm_mcp_read_message_header_order_and_validation():
    payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode("utf-8")

    # Positive 1: Content-Type before lowercase content-length
    raw_ct_first = (
        b"Content-Type: application/vscode-jsonrpc; charset=utf-8\r\n"
        + f"content-length: {len(payload)}\r\n\r\n".encode("ascii")
        + payload
    )
    msg, framed = rds_swarm_mcp._read_message(io.BytesIO(raw_ct_first))
    assert framed is True and msg == {"jsonrpc": "2.0", "id": 1, "method": "ping"}

    # Positive 2: Content-Length first
    raw_cl_first = f"Content-Length: {len(payload)}\r\nContent-Type: application/json\r\n\r\n".encode("ascii") + payload
    msg2, framed2 = rds_swarm_mcp._read_message(io.BytesIO(raw_cl_first))
    assert framed2 is True and msg2 == msg

    # Positive 3: unframed JSONL
    msg3, framed3 = rds_swarm_mcp._read_message(io.BytesIO(payload + b"\n"))
    assert framed3 is False and msg3 == msg

    # Negative: missing Content-Length raises ValueError
    raw_missing = b"Content-Type: application/json\r\n\r\n" + payload
    with pytest.raises(ValueError, match="Content-Length"):
        rds_swarm_mcp._read_message(io.BytesIO(raw_missing))

    # Negative: negative Content-Length raises ValueError
    raw_neg = b"Content-Length: -5\r\n\r\n"
    with pytest.raises(ValueError, match="Content-Length"):
        rds_swarm_mcp._read_message(io.BytesIO(raw_neg))


# P1: rds_update _probe_self + branch guard + sync_commands_cli

def test_p1_rds_update_probe_self_branch_guard_and_sync_hooks(tmp_path: Path, monkeypatch):
    fake_repo = tmp_path / "rds_repo"
    fake_repo.mkdir()
    (fake_repo / "pyproject.toml").write_text('[project]\nname = "rds"\nversion = "99.0.0"\n', encoding="utf-8")
    (fake_repo / "companions.json").write_text(
        json.dumps({"self": {"name": "rds", "branch": "main"}, "companions": {}}),
        encoding="utf-8",
    )

    def _mk_git_runner(branch: str):
        def _run(cmd, **_kw):
            if "rev-parse" in cmd and "--is-inside-work-tree" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout="true\n", stderr="")
            if "rev-parse" in cmd and "--abbrev-ref" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout=f"{branch}\n", stderr="")
            if "rev-parse" in cmd and "--short" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout="abc1234\n", stderr="")
            if "status" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            if "pull" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout="Already up to date.\n", stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        return _run

    # Positive: _probe_self uses caller profile + fake_repo pyproject version
    rep_old = rds_update.check_updates(
        repo_root=fake_repo, only=["rds"], profile={"rds_version": "1.0.0"}, runner=_mk_git_runner("main"),
    )
    assert rep_old["components"][0]["profile_upgrade"]["needed"] is True

    # Negative: matching profile version reports needed=False
    rep_cur = rds_update.check_updates(
        repo_root=fake_repo, only=["rds"], profile={"rds_version": "99.0.0"}, runner=_mk_git_runner("main"),
    )
    assert rep_cur["components"][0]["profile_upgrade"]["needed"] is False

    # Negative: apply_updates fails closed on clean feature branch
    res_wrong = rds_update.apply_updates(
        repo_root=fake_repo, only=["rds"], profile={"rds_version": "99.0.0"},
        sync_comp_skills=False, runner=_mk_git_runner("feat/topic"),
    )
    assert res_wrong["ok"] is False
    assert res_wrong["actions"][0]["action"] == "skipped_wrong_branch"

    # Positive: apply_updates on main invokes sync_copies + sync_commands_cli + auto_upgrade_local_profile
    called: list[str] = []
    monkeypatch.setattr(sync_skills, "sync_copies", lambda **_kw: called.append("sync_copies"))
    monkeypatch.setattr(sync_skills, "sync_commands_cli", lambda **_kw: called.append("sync_commands_cli") or 0)
    monkeypatch.setattr(sync_skills, "auto_upgrade_local_profile", lambda **_kw: called.append("auto_upgrade") or 0)

    res_ok = rds_update.apply_updates(
        repo_root=fake_repo, only=["rds"], profile={"rds_version": "99.0.0"},
        home=tmp_path, sync_comp_skills=False, runner=_mk_git_runner("main"),
    )
    assert res_ok["ok"] is True
    assert called == ["sync_copies", "sync_commands_cli", "auto_upgrade"]


# P2 regressions + cliff split facade re-exports

def test_p2_polish_done_polish_check_and_kb_non_dict_brief(tmp_path: Path, monkeypatch, capsys):
    pdir = tmp_path / "paper"
    pdir.mkdir()
    (pdir / "main.tex").write_text("\\documentclass{article}\n", encoding="utf-8")

    # _cmd_polish_done: negative (missing snapshot) vs positive (existing snapshot)
    assert rds_cli._cmd_polish_done([str(pdir)]) == 0
    assert "No active polish snapshot" in capsys.readouterr().out

    snap = pdir / ".gate_cache" / "polish_snapshot.json"
    snap.parent.mkdir(parents=True)
    snap.write_text("{}", encoding="utf-8")
    assert rds_cli._cmd_polish_done([str(pdir)]) == 0
    assert "POLISH SNAPSHOT CLEARED" in capsys.readouterr().out
    assert not snap.exists()

    # cmd_polish_check: invalid --scope-allowance and trailing --stage return exit 2
    assert rds_cli._cmd_polish_check([str(pdir), "--scope-allowance=abc"]) == 2
    capsys.readouterr()
    assert rds_cli._cmd_polish_check([str(pdir), "--stage"]) == 2
    capsys.readouterr()

    # cmd_polish_check positive: = form flags parsed cleanly
    seen_kw: dict = {}

    class _FakePD:
        def compare_git_ref(self, _eff, ref, **kw):
            seen_kw["ref"] = ref
            seen_kw.update(kw)
            return {"passed": True, "errors": [], "warnings": []}

    monkeypatch.setattr(__import__("rds.doc.audit_behavior", fromlist=["compare_git_ref"]), "compare_git_ref", _FakePD().compare_git_ref)
    rc = rds_cli._cmd_polish_check([str(pdir), "--stage=story", "--since=HEAD~1", "--scope-allowance=2", "--json"])
    assert rc == 0
    capsys.readouterr()
    assert seen_kw["ref"] == "HEAD~1"
    assert seen_kw["stage"] == "story"
    assert seen_kw["scope_allowance"] == 2

    # Non-dict .agents/brief.json does not crash _cmd_kb or doctor
    proj = tmp_path / "proj"
    (proj / ".agents").mkdir(parents=True)
    (proj / ".agents" / "brief.json").write_text("[]", encoding="utf-8")
    (proj / "cards").mkdir(parents=True)
    (proj / "cards" / "card1.md").write_text("# card\n", encoding="utf-8")
    monkeypatch.setattr(rds_workspace, "discover_workspace", lambda *_a, **_kw: {"project_root": str(proj)})
    assert rds_cli._cmd_kb(["query"]) in (0, 2)
    capsys.readouterr()
    doc_rows = doctor.run_project_retro(proj)
    assert isinstance(doc_rows, list) and any(k == "records" for k, _, _ in doc_rows)


def test_p2_quota_lock_openai_http_failover_obelisk_newest_and_fs_util(tmp_path: Path, monkeypatch):
    # quota_router.record_rate_limit atomic write under lock with zero leftover .tmp
    monkeypatch.setenv("RDS_QUOTA_CACHE_DIR", str(tmp_path))
    cd_path = tmp_path / "quota_cooldowns.json"
    quota_router.record_rate_limit("gpt-5.4", reason="429 test")
    assert cd_path.is_file()
    assert "gpt-5.4" in json.loads(cd_path.read_text(encoding="utf-8"))
    assert list(tmp_path.glob("*.tmp")) == []

    # rds_profile.run_agent_exec openai-http 429 failover (positive) & non-429 stop (negative)
    out_f = tmp_path / "http_out.txt"
    prof = {"quota_pools": {"review": ["model-a", "model-b"]}}
    monkeypatch.setattr(rds_profile, "load_profile", lambda *_a, **_kw: prof)
    monkeypatch.setattr(quota_router, "load_cooldowns", lambda **_kw: {})
    monkeypatch.setattr(quota_router, "fetch_gateway_state", lambda **_kw: ({}, False))
    seen_models: list[str] = []

    def _fake_http(prompt, *, model, sandbox, out_file, timeout, **_kw):
        seen_models.append(model)
        if len(seen_models) == 1:
            return subprocess.CompletedProcess(["openai-http"], 1, stdout="", stderr="HTTP 429 rate limit")
        out_file.write_text("ok", encoding="utf-8")
        return subprocess.CompletedProcess(["openai-http"], 0, stdout="ok", stderr="")

    _rds_exec2 = __import__("rds.compute.exec", fromlist=["*"])
    monkeypatch.setattr(_rds_exec2, "run_openai_http", _fake_http)
    p_ok = _rds_exec2.run_agent_exec(
        ["x"], prompt="hi", cwd=tmp_path, model="model-a", out_file=out_f, backend="openai-http",
    )
    assert p_ok.returncode == 0
    assert seen_models == ["model-a", "model-b"]
    assert getattr(p_ok, "attempts", 0) == 2

    seen_models.clear()
    monkeypatch.setattr(
        _rds_exec2, "run_openai_http",
        lambda *_a, **kw: seen_models.append(kw["model"]) or subprocess.CompletedProcess(["openai-http"], 1, stdout="", stderr="bad request 400"),
    )
    p_err = _rds_exec2.run_agent_exec(
        ["x"], prompt="hi", cwd=tmp_path, model="model-a", out_file=out_f, backend="openai-http",
    )
    assert p_err.returncode == 1
    assert seen_models == ["model-a"]
    assert getattr(p_err, "attempts", 0) == 1

    # obelisk_bridge.memory_sync_plan keeps newest active memory (DESC order -> first wins)
    nb = tmp_path / "NOTEBOOK.md"
    nb.write_text("# NB\n", encoding="utf-8")
    fake_rows = {
        "total_active": 2,
        "memories": [
            {"id": "mem-new", "path": str(nb), "summary": "newest", "anchors": [], "created_at": "2026-02-02"},
            {"id": "mem-old", "path": str(nb), "summary": "oldest", "anchors": [], "created_at": "2026-01-01"},
        ],
    }
    monkeypatch.setattr(
        obelisk_bridge, "run_obelisk_script",
        lambda *_a, **_kw: {"ok": True, "parsed": fake_rows, "stderr": ""},
    )
    plan = obelisk_bridge.memory_sync_plan(project_root=tmp_path, include_vault=False)
    assert len(plan["synced"]) == 1
    assert plan["synced"][0]["memory_id"] == "mem-new"

    # bootstrap.install_global_cli_shim tolerates bad PATH entry raising OSError
    real_resolve = Path.resolve

    def _racy_resolve(self, *a, **kw):
        if "bad_path_entry" in str(self):
            raise OSError("invalid path syntax")
        return real_resolve(self, *a, **kw)

    monkeypatch.setattr(Path, "resolve", _racy_resolve)
    monkeypatch.setenv("PATH", f"bad_path_entry{os.pathsep}{tmp_path / 'bin'}")
    shim_res = bootstrap.install_global_cli_shim(repo=REPO, bin_dir=tmp_path / "bin", home=tmp_path)
    assert shim_res["ok"] is True
    assert shim_res["on_path"] is True

    # rds_fs_util.atomic_write_text cleans up .tmp on os.replace failure
    def _fail_replace(_src, _dst):
        raise OSError("disk full")

    monkeypatch.setattr(rds_fs_util.os, "replace", _fail_replace)
    with pytest.raises(OSError, match="disk full"):
        rds_fs_util.atomic_write_text(tmp_path / "target.txt", "abc")
    assert list(tmp_path.glob("*.tmp")) == []


def test_cliff_split_facades_reexport_symbols():
    assert bootstrap.upgrade_local_profile is bootstrap_profile.upgrade_local_profile
    assert bootstrap.init_project is bootstrap_profile.init_project
    assert rds_swarm.main is rds_swarm_cli.main
    assert obelisk_bridge.memory_sync_plan is obelisk_cli.memory_sync_plan
    assert quota_router.record_rate_limit is quota_store.record_rate_limit
    assert __import__('rds.memory.frontier_align', fromlist=['main_frontier']).main_frontier is rds_frontier_cli.main_frontier
    # Cold-process rds_cli._load_domain uses canonical module names (no circular double-load on splits)
    code = (
        f"import sys; sys.path.insert(0, {str(REPO)!r}); sys.path.insert(0, {str(SCRIPTS)!r}); import rds_cli; "
        "m1 = rds_cli._load_domain('rds.compute.swarm_engine'); m2 = rds_cli._load_domain('rds.doc.ledger'); "
        "assert m1.__name__ == 'rds.compute.swarm_engine' and m2.__name__ == 'rds.doc.ledger'"
    )
    proc = subprocess.run(
        [sys.executable, "-E", "-s", "-X", "utf8", "-B", "-c", code],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert proc.returncode == 0, proc.stderr
