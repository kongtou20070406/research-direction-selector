"""Regression tests for freshness 0.0h false positives, pi POSIX nul-guard/transport logging, and swarm harness/breakaway."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import dispatch_gpt  # noqa: E402
from rds.kernel import status as rds_freshness  # noqa: E402  # noqa: E402
from rds.kernel import profile as rds_profile  # noqa: E402  # noqa: E402
from rds.compute import swarm_engine as rds_swarm  # noqa: E402  # noqa: E402
from rds.compute import swarm_runner as rt  # noqa: E402  # noqa: E402
from rds.compute import swarm_store as store  # noqa: E402  # noqa: E402


def _make_vault_and_proj(tmp_path: Path, *, status_newer_than_subkb: bool) -> tuple[Path, dict]:
    proj = tmp_path / "alpha-lab"
    proj.mkdir(parents=True)
    vault = tmp_path / "vault"
    data_dir = vault / "knowledge" / "_data"
    data_dir.mkdir(parents=True)
    (data_dir / "projects.json").write_text(
        json.dumps(
            {
                "alpha-lab": {"root": str(proj), "status": "active"},
                "beta-line": {"root": str(proj), "status": "active"},
            }
        ),
        encoding="utf-8",
    )
    now = time.time()
    primary_kb = data_dir / "alpha-lab.jsonl"
    sub_kb = data_dir / "beta-line.jsonl"
    status_md = proj / "STATUS.md"
    primary_kb.write_text('{"id":"p1"}\n', encoding="utf-8")
    sub_kb.write_text('{"id":"s1"}\n', encoding="utf-8")
    status_md.write_text("# Status\n", encoding="utf-8")

    # Sub-line KB is 7h newer than primary KB (both 7 days old)
    os.utime(primary_kb, (now - 7 * 86400, now - 7 * 86400))
    os.utime(sub_kb, (now - 7 * 86400 + 7 * 3600, now - 7 * 86400 + 7 * 3600))
    if status_newer_than_subkb:
        os.utime(status_md, (now, now))
    else:
        os.utime(status_md, (now - 8 * 86400, now - 8 * 86400))
    return proj, {"vault": str(vault)}


def test_freshness_no_zero_hour_false_alarm_when_status_is_newest(tmp_path: Path) -> None:
    proj, prof = _make_vault_and_proj(tmp_path, status_newer_than_subkb=True)
    fr = rds_freshness.scan_freshness(proj, profile=prof, lag_hours=1.0)
    assert fr["stale"] is False
    assert fr["summary_line"] == ""
    assert fr["newer_artifacts"] == []
    # Diagnostic kb_lag is preserved without triggering a false STATUS.md 0.0h banner
    assert any("beta-line.jsonl" in x for x in fr["kb_lag"])

    # Positive counterpart: when sub-line KB IS newer than STATUS.md, stale stays True
    proj2, prof2 = _make_vault_and_proj(tmp_path / "case2", status_newer_than_subkb=False)
    fr2 = rds_freshness.scan_freshness(proj2, profile=prof2, lag_hours=1.0)
    assert fr2["stale"] is True
    assert "落后 0.0h" not in fr2["summary_line"]
    assert fr2["kb_lag"]


def test_dispatch_pi_timeout_logs_pi_transport_and_injects_posix_null_guard(tmp_path: Path, monkeypatch) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@local"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "t"], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "a.py"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)
    cache_dir = tmp_path / "cache"
    fake_pi = tmp_path / "pi"
    fake_pi.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setenv("RDS_QUOTA_CACHE_DIR", str(cache_dir))
    monkeypatch.setenv("RDS_PI_BIN", str(fake_pi))
    monkeypatch.setattr(rds_profile, "detect_provider_backend", lambda: "magpie")
    monkeypatch.setattr(__import__("rds.compute.exec", fromlist=["*"]), "_has_pi_cli", lambda **kw: True)
    monkeypatch.setattr(rds_profile, "pi_executable", lambda: [str(fake_pi)])

    captured_prompts: list[str] = []

    def _timeout_exec(cmd, *, prompt, **kwargs):
        captured_prompts.append(prompt)
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=5)

    monkeypatch.setattr(__import__("rds.compute.exec", fromlist=["*"]), "run_agent_exec", _timeout_exec)
    res = dispatch_gpt.dispatch_worker(
        repo=repo,
        task_id="t-ro",
        prompt="Inspect logs cleanly.",
        model="stepthesis/step-5",
        sandbox="read-only",
        timeout=5,
        pure_reasoning=False,
    )
    assert res["ok"] is False and res["timed_out_reason"] == "wall_timeout"
    assert captured_prompts and "2>/dev/null" in captured_prompts[0] and "2>nul" in captured_prompts[0]

    stats = [
        json.loads(line)
        for line in (cache_dir / "offload_stats.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert stats and stats[-1]["transport"] == "pi"
    assert stats[-1]["ok"] is False

    # Write mode also carries the POSIX /dev/null guard
    res_w = dispatch_gpt.dispatch_worker(
        repo=repo,
        task_id="t-wr",
        prompt="Edit file cleanly.",
        model="stepthesis/step-5",
        sandbox="workspace-write",
        allow=["a.py"],
        timeout=5,
    )
    assert res_w["ok"] is False
    assert len(captured_prompts) == 2 and "2>/dev/null" in captured_prompts[1] and "2>nul" in captured_prompts[1]


def test_swarm_routes_codex_model_out_of_default_pi_harness(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    db = tmp_path / "swarm.db"
    init = rds_swarm.swarm_init(title="HarnessFix", project_root=proj, workspace_mode="inherit", db_path=db)
    assert init["ok"] and init["default_harness"] == "pi"
    sid = init["swarm_id"]

    # Implicit harness + Codex model -> auto-promotes to codex harness (not pi)
    r_codex = rds_swarm.swarm_add(
        sid,
        name="auditor",
        brief="Review diff",
        model="codex/o3-pro",
        project_root=proj,
        db_path=db,
        spawn_fn=lambda **kw: 99991,
    )
    assert r_codex["ok"]
    w_map = {w["worker_name"]: w for w in r_codex["workers"]}
    assert w_map["auditor"]["harness"] == "codex"

    # Non-Codex model keeps default pi harness
    r_pi = rds_swarm.swarm_add(
        sid,
        name="analyst",
        brief="Scan JSON",
        model="stepthesis/step-5",
        project_root=proj,
        db_path=db,
        spawn_fn=lambda **kw: 99992,
    )
    assert r_pi["ok"]
    w_map2 = {w["worker_name"]: w for w in r_pi["workers"]}
    assert w_map2["analyst"]["harness"] == "pi"

    # Explicit harness="pi" overrides auto-promotion
    r_exp = rds_swarm.swarm_add(
        sid,
        name="forced",
        brief="Forced pi",
        harness="pi",
        model="gpt-5",
        project_root=proj,
        db_path=db,
        spawn_fn=lambda **kw: 99993,
    )
    assert r_exp["ok"]
    w_map3 = {w["worker_name"]: w for w in r_exp["workers"]}
    assert w_map3["forced"]["harness"] == "pi"

    # Recursive swarm_call with implicit harness + Codex model also promotes to codex
    conn = store.connect(db)
    try:
        conn.execute("UPDATE workers SET state = 'working' WHERE swarm_id = ? AND worker_name = 'analyst'", (sid,))
        conn.commit()
    finally:
        conn.close()
    r_child = rds_swarm.swarm_call(
        sid,
        parent_worker="analyst",
        name="sub-auditor",
        brief="Verify proof",
        model="gpt-5",
        project_root=proj,
        db_path=db,
        spawn_fn=lambda **kw: 99994,
    )
    assert r_child["ok"]
    w_map4 = {w["worker_name"]: w for w in r_child["workers"]}
    assert w_map4["sub-auditor"]["harness"] == "codex"


def test_spawn_supervisor_uses_windows_breakaway_with_fallback_and_prompt_guard(tmp_path: Path, monkeypatch) -> None:
    calls: list[dict] = []

    class _DummyProc:
        pid = 4242

    def _fake_popen(argv, **kw):
        calls.append(dict(kw))
        if len(calls) == 1 and "creationflags" in kw:
            raise PermissionError("job forbids breakaway")
        return _DummyProc()

    monkeypatch.setattr(rt, "_is_windows", lambda: True)
    with mock.patch.object(rt.subprocess, "Popen", side_effect=_fake_popen):
        pid = rt.spawn_supervisor(
            db_path=tmp_path / "swarm.db",
            swarm_id="sw_1",
            worker_name="w1",
            launch_id="l1",
            log_path=tmp_path / "logs" / "w1.log",
        )
    assert pid == 4242
    win_breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000)
    assert len(calls) == 2
    assert bool(int(calls[0]["creationflags"]) & win_breakaway) is True
    assert bool(int(calls[1]["creationflags"]) & win_breakaway) is False

    # POSIX branch uses start_new_session=True without touching global os.name
    calls.clear()
    monkeypatch.setattr(rt, "_is_windows", lambda: False)
    with mock.patch.object(rt.subprocess, "Popen", side_effect=_fake_popen):
        pid_posix = rt.spawn_supervisor(
            db_path=tmp_path / "swarm.db",
            swarm_id="sw_1",
            worker_name="w2",
            launch_id="l2",
            log_path=tmp_path / "logs" / "w2.log",
        )
    assert pid_posix == 4242 and len(calls) == 1
    assert calls[0].get("start_new_session") is True and "creationflags" not in calls[0]

    prompt = rt.build_worker_prompt(
        swarm={"swarm_id": "s1", "title": "T", "project_root": str(tmp_path), "default_max_depth": 3, "default_harness": "pi"},
        worker={"worker_name": "w1", "wave": 1, "workdir": str(tmp_path), "workspace_mode": "inherit", "brief": "Check"},
        parent_rows=[],
        tombstones=[],
        pending_mentions=[],
        a2a_messages=[],
    )
    assert "2>/dev/null" in prompt and "2>nul" in prompt


def test_probe_proofline_module_fails_closed_when_lazy_native_export_broken() -> None:
    ops_dir = ROOT / "extras" / "ops"
    if str(ops_dir) not in sys.path:
        sys.path.insert(0, str(ops_dir))
    from rds.compute import hardware as ops_common  # noqa: E402  # noqa: E402

    class _StaleNativeMod:
        GPU_PRESETS = {"A100": {}}

        def __getattr__(self, name: str):
            if name in ("diagnose", "workload_from_module"):
                raise ModuleNotFoundError("No module named 'proofline._native.constraints'")
            raise AttributeError(name)

    class _MinimalMockMod:
        GPU_PRESETS = {"A100": {}}

    assert ops_common._probe_proofline_module(_StaleNativeMod()) is False
    assert ops_common._probe_proofline_module(_MinimalMockMod()) is True
