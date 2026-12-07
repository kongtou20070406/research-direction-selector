import importlib.util
import json
from contextlib import closing
import os
import shlex
import sqlite3
import subprocess
import sys
from pathlib import Path
import runpy
from types import SimpleNamespace

import pytest


REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = REPO_ROOT / "extras/ops"
SHIM_SCRIPTS = REPO_ROOT / "skills/research-gate/scripts"
hub = runpy.run_path(str(SCRIPTS / "colab_hub.py"))["main"].__globals__
center = runpy.run_path(str(SCRIPTS / "command_center.py"))


def _run_colab(bash, repo, shim, script, *flags):
    def shell_path(path):
        if len(bash) == 1:
            return path.as_posix()
        return subprocess.check_output(
            [bash[0], "--exec", "wslpath", "-a", path.as_posix()], text=True, timeout=10
        ).strip()

    python = Path(sys.executable).as_posix() if len(bash) == 1 else "python3"
    setup = (
        'export PATH="/usr/bin:/bin:$PATH" COLAB_POOL="$1" MOCK_POOL="$2" PYTHON_BIN="$3" '
        'MSYS2_ARG_CONV_EXCL="/content/"; '
        'shift 3; exec bash "$@"'
    )
    return subprocess.run(
        [*bash, "-c", setup, "bash", shell_path(shim), shell_path(shim.with_name("pool.py")), python,
         shell_path(SCRIPTS / "colab_runner.sh"), "--repo-root", shell_path(repo), "--script", script,
         "--pack", script, "--out-dir", shell_path(repo / "out"), "--use-pool",
         "--no-notify", "--poll-sec", "1", "--timeout", "15", *flags],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=45,
    )


def pool_state(primary_vms=3):
    return {
        "threshold": 5.0,
        "limits": {"max_per_account": 5, "max_sessions": 16},
        "total": {"assignments": primary_vms},
        "accounts": [
            {"name": "primary_demo", "primary": True, "assignments": primary_vms, "balance": 2241.03, "rate": 21.13},
            {"name": "backup_demo", "assignments": 0, "balance": 2500.0, "rate": 0},
        ],
    }


def submit(tmp_path, name, *options, smoke=False):
    default_script = tmp_path / "train.py"
    if not default_script.exists():
        default_script.write_text("print('train')\n", encoding="utf-8")
    return hub["main"]([
        "--hub-dir", str(tmp_path / "hub"), "submit", "--repo-root", str(tmp_path),
        "--script", "train.py", "--name", name, "--out-dir", str(tmp_path / name),
        "--no-dispatch", *(["--no-smoke"] if not smoke else []), *options,
    ])


def jobs_by_name(tmp_path):
    with closing(sqlite3.connect(tmp_path / "hub/hub.db")) as db:
        db.row_factory = sqlite3.Row
        return {row["name"]: dict(row) for row in db.execute("SELECT * FROM jobs")}


def test_rank_accounts_primary_first_and_balanced():
    rank = hub["rank_accounts"]
    pool = pool_state()
    assert rank(pool) == ["primary_demo", "backup_demo"]
    assert rank(pool, strategy="balanced") == ["backup_demo", "primary_demo"]
    for count in ({"primary_demo": 5}, {"primary_demo": 6}):
        assert rank(pool, hub_running_counts=count) == ["backup_demo"]
    pool["accounts"][0]["assignments"] = 5
    assert rank(pool) == ["backup_demo"]
    pool["accounts"][1:] = [
        {"name": "b1", "assignments": 2, "balance": 2500},
        {"name": "b2", "assignments": 0, "balance": 1800},
        {"name": "disabled", "disabled": True, "balance": 3000},
        {"name": "unstored", "stored": False, "balance": 3000},
        {"name": "low", "balance": 4.99},
        {"name": "full", "pool_sessions": 5, "balance": 3000},
    ]
    assert rank(pool) == ["b2", "b1"]


def test_submit_blocks_broken_smoke_before_entering_queue(tmp_path, capsys):
    train = tmp_path / "train.py"
    train.write_text("import sys\nassert '--smoke' in sys.argv\nraise SystemExit(9)\n", encoding="utf-8")
    assert submit(tmp_path, "broken", smoke=True) == 2
    assert "rc=9" in capsys.readouterr().err
    assert not (tmp_path / "hub/hub.db").exists()
    with hub["_db"](tmp_path / "hub") as db:
        assert db.execute("SELECT count(*) FROM jobs").fetchone()[0] == 0
    train.write_text("import sys\nassert '--smoke' in sys.argv\n", encoding="utf-8")
    assert submit(tmp_path, "missing_json", "--expect-json", smoke=True) == 2
    assert "zero valid non-empty .json" in capsys.readouterr().err
    assert jobs_by_name(tmp_path) == {}


def test_head_of_line_nonblocking_snipe_and_primary_to_backup_overflow(tmp_path, monkeypatch, capsys):
    calls = []
    mock_pool = tmp_path / "pool.json"
    mock_pool.write_text(json.dumps(pool_state(4)), encoding="utf-8")
    monkeypatch.setenv("COLAB_HUB_POOL_JSON_FILE", str(mock_pool))

    def allocate(command):
        args = shlex.split(command)
        session = args[args.index("new") + 1]
        account = args[args.index("--account") + 1]
        gpu = args[args.index("--gpu") + 1]
        calls.append((session.split("_")[1], account, gpu))
        succeeds = (account, gpu) in {("backup_demo", "A100"), ("primary_demo", "L4")}
        return subprocess.CompletedProcess(args, 0 if succeeds else 69, stdout="", stderr="")

    monkeypatch.setitem(hub, "_pool_command", allocate)
    assert submit(tmp_path, "A", "--gpus", "H100,A100", "--priority", "3") == 0
    assert submit(tmp_path, "B", "--gpus", "H100", "--priority", "2", "--no-pack-high-gpu") == 0
    assert submit(tmp_path, "C", "--gpus", "L4", "--priority", "1", "--no-pack-high-gpu") == 0
    assert submit(tmp_path, "D", "--gpus", "L4", "--priority", "0", "--no-pack-high-gpu") == 0
    capsys.readouterr()
    assert hub["main"](["tick", "--hub-dir", str(tmp_path / "hub"), "--no-spawn", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["active"] == 6
    jobs = jobs_by_name(tmp_path)
    assert (jobs["A"]["status"], jobs["A"]["account"], jobs["A"]["allocated_gpu"]) == ("running", "backup_demo", "A100")
    assert jobs["B"]["status"] == "queued" and jobs["B"]["attempts"] == 1
    assert (jobs["C"]["status"], jobs["C"]["account"], jobs["C"]["allocated_gpu"]) == ("running", "primary_demo", "L4")
    assert jobs["D"]["status"] == "queued"
    assert calls == [
        ("A", "primary_demo", "H100"), ("A", "backup_demo", "H100"),
        ("A", "primary_demo", "A100"), ("A", "backup_demo", "A100"),
        ("B", "primary_demo", "H100"), ("B", "backup_demo", "H100"),
        ("C", "primary_demo", "L4"), ("D", pool_state()["accounts"][1]["name"], "L4"),
    ]


def test_obsidian_board_and_command_center_banner(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    monkeypatch.setattr(hub["rds_profile"], "profile_str", lambda key, default: default)
    mock_pool = tmp_path / "pool.json"
    mock_pool.write_text(json.dumps(pool_state(5)), encoding="utf-8")
    monkeypatch.setenv("COLAB_HUB_POOL_JSON_FILE", str(mock_pool))
    monkeypatch.setitem(hub, "_now", lambda: "2026-12-02 19:50:00")
    assert submit(tmp_path, "pending") == 0
    assert submit(tmp_path, "active") == 0
    with hub["_db"](tmp_path / "hub") as db:
        db.execute("UPDATE jobs SET status='running', account='primary_demo', allocated_gpu='T4' WHERE name='active'")
    assert hub["main"](["--hub-dir", str(tmp_path / "hub"), "status", "--vault", str(vault)]) == 0
    board = (vault / hub["BOARD"]).read_text(encoding="utf-8")
    assert len(board.splitlines()) < 45
    assert "| primary_demo | ★主号 | 5/5 | 2241.03 CU | 21.13/hr | 106.1h |" in board
    assert "| backup_demo | 备号 | 0/5 | 2500.00 CU | 0.00/hr | ∞ |" in board
    assert "active · running · T4" in board and "pending · queued · L4,T4" in board

    project = tmp_path / "project"
    data = vault / "知识库/_数据"
    data.mkdir(parents=True)
    (data / "项目.json").write_text(json.dumps({"test": {"root": str(project)}}), encoding="utf-8")
    legacy = project / "ledger/COLAB_LIVE_BOARD.md"
    legacy.parent.mkdir(parents=True)
    legacy.write_text("Updated: `2026-12-01 19:50:00`\n剩余 `100.00 CU` · 活跃实例 `1`\n", encoding="utf-8")
    assert center["main"](["--vault", str(vault)]) == 0
    daily = (vault / center["PAGE"]).read_text(encoding="utf-8")
    assert "Colab 剩余 4741.03 CU · 活跃实例 5 · 排队 1 [[00-Colab任务调度台|调度台]]" in daily
    legacy.write_text("Updated: `2026-12-03 19:50:00`\n剩余 `100.00 CU` · 活跃实例 `1`\n", encoding="utf-8")
    assert center["main"](["--vault", str(vault)]) == 0
    daily = (vault / center["PAGE"]).read_text(encoding="utf-8")
    assert "Colab 剩余 100.00 CU · 活跃实例 1" in daily
    assert "00-Colab任务调度台" not in daily


def test_sniping_job_steers_back_to_primary_when_primary_demo_frees_slot(tmp_path, monkeypatch):
    hub_dir = tmp_path / "hub"
    primary_vms = 5
    refreshes, candidates = [], []

    def fetch(_, *, force_live_usage=False):
        refreshes.append(force_live_usage)
        return pool_state(primary_vms)

    def allocate(command):
        args = shlex.split(command)
        candidates.append(args[args.index("--account") + 1])
        assert args[args.index("--gpu") + 1] == "A100"
        return subprocess.CompletedProcess(args, 69 if primary_vms == 5 else 0, "", "")

    monkeypatch.setitem(hub, "fetch_pool_state", fetch)
    monkeypatch.setitem(hub, "_pool_command", allocate)
    assert submit(tmp_path, "snipe_job", "--gpus", "A100") == 0
    hub["dispatch_tick"](hub_dir, spawn_workers=False)
    assert candidates == [pool_state()["accounts"][1]["name"]]
    assert jobs_by_name(tmp_path)["snipe_job"]["status"] == "queued"

    primary_vms = 4
    candidates.clear()
    hub["dispatch_tick"](hub_dir, spawn_workers=False, force_refresh=True)
    assert refreshes == [False, True]
    assert candidates == ["primary_demo"]
    job = jobs_by_name(tmp_path)["snipe_job"]
    assert (job["status"], job["account"], job["allocated_gpu"]) == ("running", "primary_demo", "A100")


def test_warm_a100_lease_reuse_keepalive_and_2h_idle_release(tmp_path, monkeypatch):
    hub_dir = tmp_path / "hub"
    now = 10000.0
    calls, runner_args, refreshes = [], [], []

    def command(command):
        args = shlex.split(command)
        action = next(action for action in ("new", "exec", "stop") if action in args)
        calls.append((action, args[args.index(action) + 1]))
        if action == "exec":
            assert "KEEPALIVE" in command or "nvidia-smi" in command
            if "nvidia-smi" in command:
                return subprocess.CompletedProcess(args, 0, "0, 0, 39000\n", "")
        return subprocess.CompletedProcess(args, 0, "", "")

    def fetch(_, *, force_live_usage=False):
        refreshes.append(force_live_usage)
        return pool_state(0)

    monkeypatch.setattr(hub["time"], "time", lambda: now)
    monkeypatch.setitem(hub, "fetch_pool_state", fetch)
    monkeypatch.setitem(hub, "_pool_command", command)
    monkeypatch.setitem(hub, "_bash", shlex.split)
    monkeypatch.setattr(subprocess, "Popen", lambda args, **_: runner_args.append(args) or SimpleNamespace(wait=lambda: 0))
    assert submit(tmp_path, "one", "--gpus", "A100") == 0
    state = hub["dispatch_tick"](hub_dir, spawn_workers=False)
    session = state["leases"][0]["session"]
    assert calls == [("new", session)]
    active_release = ["release", session, "--hub-dir", str(hub_dir)]
    assert hub["main"](active_release) == 1
    assert calls == [("new", session)]
    first = jobs_by_name(tmp_path)["one"]
    assert hub["_run_job"](hub_dir, None, first["id"]) == 0
    assert refreshes[-1] is True
    assert {"--keep-session", "--adopt-session", f"/content/{session}/jobs/{first['id']}"} <= set(runner_args[-1])
    with hub["_db"](hub_dir) as db:
        assert db.execute("SELECT idle_since FROM leases").fetchone()[0] == now
    assert calls == [("new", session)]

    now += 500
    state = hub["dispatch_tick"](hub_dir, spawn_workers=False)
    assert calls == [("new", session), ("exec", session)]
    assert state["leases"][0]["last_heartbeat"] == now
    assert submit(tmp_path, "two", "--gpus", "H100,A100") == 0
    state = hub["dispatch_tick"](hub_dir, spawn_workers=False)
    second = jobs_by_name(tmp_path)["two"]
    assert second["session"] == session and second["status"] == "running"
    assert calls == [("new", session), ("exec", session), ("exec", session)]
    assert state["leases"][0]["idle_since"] is None
    assert hub["_run_job"](hub_dir, None, second["id"]) == 0
    now += 7201
    state = hub["dispatch_tick"](hub_dir, spawn_workers=False)
    assert calls == [("new", session), ("exec", session), ("exec", session), ("stop", session)]
    assert state["leases"] == [] and state["active"] == 0


def test_proofline_and_nvidia_smi_copacking_on_active_a100(tmp_path, monkeypatch):
    hub_dir, vault = tmp_path / "hub", tmp_path / "vault"
    allocations, probes = [], []
    live = {"gpu_util": 28.0, "mem_util": 22.0, "free_mib": 31000.0}

    def allocate(command):
        args = shlex.split(command)
        allocations.append(args[args.index("new") + 1])
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setitem(hub, "fetch_pool_state", lambda *args, **kwargs: pool_state(0))
    monkeypatch.setitem(hub, "_pool_command", allocate)
    monkeypatch.setitem(hub, "probe_remote_gpu", lambda session: probes.append(session) or live)
    light = ("--vram-gb", "6.0", "--compute-pct", "25", "--bw-pct", "20")
    assert submit(tmp_path, "one", "--gpus", "A100", *light) == 0
    hub["dispatch_tick"](hub_dir, spawn_workers=False)
    session = allocations[0]
    assert submit(tmp_path, "two", "--gpus", "L4,T4", *light) == 0
    packed = hub["dispatch_tick"](hub_dir, vault=vault, spawn_workers=False)
    assert allocations == [session] and probes == [session]
    assert packed["active"] == 1 and packed["running"] == 2
    assert {job["session"] for job in packed["jobs"]} == {session}
    assert "packed (2 任务合租)" in (vault / hub["BOARD"]).read_text(encoding="utf-8")

    assert submit(tmp_path, "three", "--gpus", "A100", "--vram-gb", "32", "--compute-pct", "85") == 0
    state = hub["dispatch_tick"](hub_dir, spawn_workers=False)
    assert state["active"] == 2 and state["running"] == 3
    assert allocations[1] != session and jobs_by_name(tmp_path)["three"]["session"] == allocations[1]
    assert probes == [session]  # Static VRAM rejection avoids a second live query.
    evaluate = hub["evaluate_lease_packing"]
    assert not evaluate("A100", [{}], {}, live_metrics=dict(live, free_mib=10000))[0]
    assert not evaluate("A100", [{}], {}, live_metrics=dict(live, mem_util=76))[0]


def test_colab_runner_keep_session_and_remote_dir_isolation(tmp_path):
    from test_workflow_defect_guards import _bash_command, _mock_pool, _write

    assert b"\r\n" not in (SCRIPTS / "colab_runner.sh").read_bytes()
    bash = _bash_command()
    if not bash:
        pytest.skip("Bash with Python and coreutils is required")
    shim = _mock_pool(tmp_path)
    mock = shim.with_name("pool.py")
    source = mock.read_text(encoding="utf-8").replace('content / Path(remote).name',
                                                       'content / remote.removeprefix("/content/")')
    _write(mock, source)
    sibling = _write(tmp_path / "remote_content/shared_vm/jobs/j2/keep.txt", "other job")
    _write(tmp_path / "train.py", """
        import argparse
        from pathlib import Path
        parser = argparse.ArgumentParser()
        parser.add_argument('--out-dir', type=Path, required=True)
        parser.add_argument('--fail', action='store_true')
        args = parser.parse_args()
        (args.out_dir / 'weights.pth').write_bytes(b'weights')
        if args.fail:
            raise SystemExit(7)
    """)
    options = ("--session", "shared_vm", "--keep-session", "--adopt-session",
               "--remote-dir", "/content/shared_vm/jobs/j1", "--no-smoke")
    result = _run_colab(bash, tmp_path, shim, "train.py", *options)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (tmp_path / "out/weights.pth").read_bytes() == b"weights"
    result = _run_colab(bash, tmp_path, shim, "train.py", *options, "--script-args", "--fail")
    assert result.returncode == 1, result.stdout + result.stderr
    assert (tmp_path / "out/_salvaged/weights.pth").read_bytes() == b"weights"
    assert not list(sibling.parent.parent.glob("j1*"))
    assert sibling.read_text(encoding="utf-8") == "other job"
    events = (tmp_path / "events.log").read_text(encoding="utf-8").splitlines()
    assert "stop" not in events and "new" not in events


def test_local_gpu_safety_admission_exclusive_lock_and_execution(tmp_path, monkeypatch):
    hub_dir = tmp_path / "hub"
    repo = tmp_path / "repo"
    out_dir = tmp_path / "out"
    repo.mkdir()
    marker = out_dir / "ran.txt"
    (repo / "local_job.py").write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).write_text('ok', encoding='utf-8')\n",
        encoding="utf-8",
    )
    local_json = tmp_path / "local_gpu.json"
    monkeypatch.setenv("COLAB_HUB_LOCAL_GPU_JSON_FILE", str(local_json))

    def _sub(name):
        return hub["main"]([
            "--hub-dir", str(hub_dir), "submit", "--repo-root", str(repo),
            "--script", "local_job.py", "--out-dir", str(out_dir), "--name", name,
            "--gpus", "LOCAL", "--no-smoke", "--no-dispatch", "--no-daemon",
        ])

    # 1. External busy process blocks admission
    local_json.write_text(json.dumps({
        "name": "RTX 5090", "gpu_util": 84.0, "mem_util": 60.0,
        "mem_used_mib": 19000.0, "free_mib": 13000.0, "mem_total_mib": 32607.0, "temp_c": 68.0,
    }), encoding="utf-8")
    assert _sub("loc1") == 0
    hub["dispatch_tick"](hub_dir, spawn_workers=False)
    j1 = jobs_by_name(tmp_path)["loc1"]
    assert j1["status"] == "queued" and "busy" in j1["last_note"]

    # 2. Thermal cap (>=80C) blocks admission even when idle
    local_json.write_text(json.dumps({
        "name": "RTX 5090", "gpu_util": 2.0, "mem_util": 3.0,
        "mem_used_mib": 1200.0, "free_mib": 31000.0, "mem_total_mib": 32607.0, "temp_c": 82.0,
    }), encoding="utf-8")
    hub["dispatch_tick"](hub_dir, spawn_workers=False)
    j1 = jobs_by_name(tmp_path)["loc1"]
    assert j1["status"] == "queued" and "82C" in j1["last_note"]

    # 3. Idle & cool admits first job, exclusive lock blocks second job
    local_json.write_text(json.dumps({
        "name": "RTX 5090", "gpu_util": 3.0, "mem_util": 4.0,
        "mem_used_mib": 1200.0, "free_mib": 31000.0, "mem_total_mib": 32607.0, "temp_c": 52.0,
    }), encoding="utf-8")
    assert _sub("loc2") == 0
    hub["dispatch_tick"](hub_dir, spawn_workers=False)
    jobs = jobs_by_name(tmp_path)
    assert jobs["loc1"]["status"] == "running" and jobs["loc1"]["allocated_gpu"] == "LOCAL"
    assert jobs["loc2"]["status"] == "queued" and "exclusive lock" in jobs["loc2"]["last_note"]

    # 4. Opt-in co-packing admission works only when both jobs allow share_local
    ok_share, _ = hub["evaluate_local_admission"](
        [{"vram_gb": 4.0, "share_local": True, "exclusive": False}],
        {"vram_gb": 4.0, "share_local": True, "exclusive": False},
        {"gpu_util": 20.0, "mem_util": 25.0, "mem_used_mib": 5000.0, "free_mib": 25000.0, "temp_c": 60.0},
    )
    assert ok_share is True

    # 5. Running local job executes locally without WSL and marks done
    assert hub["_run_job"](hub_dir, None, jobs["loc1"]["id"]) == 0
    assert marker.read_text(encoding="utf-8") == "ok"
    assert jobs_by_name(tmp_path)["loc1"]["status"] == "done"


def test_503_cooldown_bypasses_broken_l4_tier_and_exposes_state(tmp_path, monkeypatch):
    hub_dir = tmp_path / "hub"
    vault = tmp_path / "vault"
    (vault / "知识库/_数据").mkdir(parents=True)
    calls = []

    def allocate(command):
        args = shlex.split(command)
        acc = args[args.index("--account") + 1]
        gpu = args[args.index("--gpu") + 1]
        calls.append((acc, gpu))
        if gpu == "L4":
            return subprocess.CompletedProcess(args, 1, "", "HTTP 503 Service Unavailable for L4")
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setitem(hub, "fetch_pool_state", lambda *_, **__: pool_state(0))
    monkeypatch.setitem(hub, "_pool_command", allocate)
    assert submit(tmp_path, "j1", "--gpus", "L4,T4") == 0
    assert submit(tmp_path, "j2", "--gpus", "L4,T4") == 0
    state = hub["dispatch_tick"](hub_dir, vault=vault, spawn_workers=False)
    jobs = jobs_by_name(tmp_path)
    assert jobs["j1"]["status"] == "running" and jobs["j1"]["allocated_gpu"] == "T4"
    assert jobs["j2"]["status"] == "running" and jobs["j2"]["allocated_gpu"] == "T4"
    # L4 failed 503 once per account on j1, then j2 skipped L4 completely without hitting it again!
    assert calls.count(("primary_demo", "L4")) == 1 and calls.count(("backup_demo", "L4")) == 1
    assert len(state["cooldowns"]) == 2
    saved = json.loads((vault / "知识库/_数据/colab_hub_state.json").read_text(encoding="utf-8"))
    assert any(c["gpu"] == "L4" and c["reason"] == "503" for c in saved["cooldowns"])


def test_reconcile_auto_reattaches_live_remote_session_and_attach_cli(tmp_path, monkeypatch):
    hub_dir = tmp_path / "hub"
    out_dir = tmp_path / "attached_out"
    spawned = []
    monkeypatch.setitem(hub, "fetch_pool_state", lambda *_, **__: pool_state(1))
    monkeypatch.setitem(hub, "_pid_alive", lambda pid: False)
    monkeypatch.setitem(hub, "probe_session_alive", lambda sess, rdir="": True)
    monkeypatch.setitem(hub, "_spawn", lambda hd, v, *a: spawned.append(a) or SimpleNamespace(pid=99999))

    assert hub["main"]([
        "--hub-dir", str(hub_dir), "attach",
        "--session", "colab_plan_demo", "--account", "primary_demo", "--gpu", "T4",
        "--out-dir", str(out_dir), "--project", "demo_proj", "--name", "demo_plan", "--no-spawn",
    ]) == 0
    with hub["_db"](hub_dir) as db:
        db.execute("UPDATE jobs SET runner_pid=12345 WHERE session='colab_plan_demo'")
    hub["dispatch_tick"](hub_dir, spawn_workers=True)
    jobs = jobs_by_name(tmp_path)
    assert jobs["demo_plan"]["status"] == "running"
    assert jobs["demo_plan"]["runner_pid"] == 99999
    assert any("--reattach" in call for call in spawned)


def test_colab_runner_signal_detach_preserves_vm_and_reattach_fetches_output(tmp_path):
    from test_workflow_defect_guards import _bash_command, _mock_pool, _write

    assert b"\r\n" not in (SCRIPTS / "colab_runner.sh").read_bytes()
    bash = _bash_command()
    if not bash:
        pytest.skip("Bash with Python and coreutils is required")

    def shell_path(path):
        if len(bash) == 1:
            return path.as_posix()
        return subprocess.check_output(
            [bash[0], "--exec", "wslpath", "-a", path.as_posix()], text=True, timeout=10
        ).strip()

    shim = _mock_pool(tmp_path)
    _write(tmp_path / "slow.py", """
        import argparse, time
        from pathlib import Path
        parser = argparse.ArgumentParser()
        parser.add_argument('--out-dir', type=Path, required=True)
        args = parser.parse_args()
        flag = Path(__file__).resolve().parent / 'proceed.flag'
        for _ in range(150):
            if flag.is_file():
                break
            time.sleep(0.1)
        (args.out_dir / 'final.pth').write_bytes(b'survived-restart')
    """)
    python = Path(sys.executable).as_posix() if len(bash) == 1 else "python3"
    pid_path = tmp_path / "remote_content/survive_vm/worker.pid"
    wrapper = (
        'export PATH="/usr/bin:/bin:$PATH" COLAB_POOL="$1" MOCK_POOL="$2" PYTHON_BIN="$3" '
        'MSYS2_ARG_CONV_EXCL="/content/"; '
        'runner="$4"; repo="$5"; out="$6"; pidfile="$7"; '
        'bash "$runner" --repo-root "$repo" --script slow.py --pack slow.py '
        '--out-dir "$out" --session survive_vm --use-pool --no-smoke --no-notify '
        '--poll-sec 1 --timeout 20 &\n'
        'rpid=$!\n'
        'for _ in $(seq 1 100); do [ -f "$pidfile" ] && break; sleep 0.1; done\n'
        'kill -TERM "$rpid" 2>/dev/null || true\n'
        'wait "$rpid" || true\n'
    )
    proc = subprocess.run(
        [*bash, "-c", wrapper, "bash", shell_path(shim), shell_path(shim.with_name("pool.py")),
         python, shell_path(SCRIPTS / "colab_runner.sh"), shell_path(tmp_path),
         shell_path(tmp_path / "out"), shell_path(pid_path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
    )
    assert pid_path.is_file(), proc.stdout + proc.stderr
    assert not (tmp_path / "remote_content/survive_vm/run.rc").is_file()
    events = (tmp_path / "events.log").read_text(encoding="utf-8").splitlines()
    assert "stop" not in events, f"SIGTERM must not stop live remote VM: {events} {proc.stderr}"

    # Unblock the surviving worker, then reattach and verify outputs + clean stop.
    (tmp_path / "remote_content/survive_vm/proceed.flag").write_text("go", encoding="utf-8")
    re = _run_colab(bash, tmp_path, shim, "slow.py", "--session", "survive_vm", "--reattach", "--no-smoke")
    assert re.returncode == 0, re.stdout + re.stderr
    assert (tmp_path / "out/final.pth").read_bytes() == b"survived-restart"
    events_after = (tmp_path / "events.log").read_text(encoding="utf-8").splitlines()
    assert "stop" in events_after


def test_unmanaged_vms_and_absolute_in_repo_script_path(tmp_path, monkeypatch, capsys):
    hub = runpy.run_path(str(SCRIPTS / "colab_hub.py"))
    repo = tmp_path / "repo"
    (repo / "sub").mkdir(parents=True)
    script_abs = repo / "sub" / "train.py"
    script_abs.write_text("print('ok')\n", encoding="utf-8")
    outside = tmp_path / "outside.py"
    outside.write_text("print('no')\n", encoding="utf-8")
    hub_dir = tmp_path / "hub"

    pool = {
        "limits": {"max_per_account": 5, "max_sessions": 16},
        "total": {"assignments": 1},
        "accounts": [
            {"name": "acct_primary", "primary": True, "assignments": 1, "balance": 2000.0, "rate": 10.0},
            {"name": "acct_backup", "primary": False, "assignments": 0, "balance": 2400.0, "rate": 0.0},
        ],
        "sessions": [
            {"name": "ext_a100_run", "account": "acct_primary", "hardware": "a100",
             "created_at": "2026-12-03T00:00:00+00:00", "endpoint": "gpu-a100-1"},
        ],
    }
    monkeypatch.setitem(hub["main"].__globals__, "fetch_pool_state", lambda *_a, **_k: pool)

    rc_ok = hub["main"]([
        "submit", "--hub-dir", str(hub_dir), "--repo-root", str(repo),
        "--script", str(script_abs), "--out-dir", str(tmp_path / "out1"),
        "--gpus", "LOCAL", "--no-smoke", "--no-dispatch", "--json",
    ])
    assert rc_ok == 0
    sub_row = json.loads(capsys.readouterr().out)
    assert sub_row["script"] == "sub/train.py"

    rc_bad = hub["main"]([
        "submit", "--hub-dir", str(hub_dir), "--repo-root", str(repo),
        "--script", str(outside), "--out-dir", str(tmp_path / "out2"),
        "--gpus", "LOCAL", "--no-smoke", "--no-dispatch",
    ])
    assert rc_bad == 1
    assert "--script must be relative to --repo-root" in capsys.readouterr().err

    assert hub["main"](["status", "--hub-dir", str(hub_dir)]) == 0
    txt = capsys.readouterr().out
    assert "unmanaged  ext_a100_run  account=acct_primary  gpu=A100  endpoint=gpu-a100-1" in txt
    assert hub["main"](["status", "--hub-dir", str(hub_dir), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert len(payload["unmanaged_vms"]) == 1 and payload["unmanaged_vms"][0]["session"] == "ext_a100_run"


def test_g4_high_mem_entitlement_cooldown_rate_guard_warm_and_orphans(tmp_path, monkeypatch, capsys):
    hub = runpy.run_path(str(SCRIPTS / "colab_hub.py"))
    hub_dir = tmp_path / "hub"
    pool = {
        "limits": {"max_per_account": 5, "max_sessions": 16},
        "total": {"assignments": 0},
        "accounts": [
            {"name": "acct_primary", "primary": True, "assignments": 0, "balance": 2000.0, "rate": 0.0},
            {"name": "acct_backup", "primary": False, "assignments": 0, "balance": 2400.0, "rate": 0.0},
        ],
        "sessions": [],
        "orphans": [{"account": "acct_primary", "endpoint": "gpu-a100-orphan-1", "hardware": "a100"}],
    }
    monkeypatch.setitem(hub["main"].__globals__, "fetch_pool_state", lambda *_a, **_k: pool)

    calls = []

    def fake_pool_cmd(command):
        calls.append(command)
        if "--gpu H100" in command:
            return subprocess.CompletedProcess(command, 1, "", "HTTP 400 Backend rejected accelerator H100 (entitlement)")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setitem(hub["main"].__globals__, "_pool_command", fake_pool_cmd)

    # warm falls past 400-entitlement H100 onto G4 with --high-mem and registers an idle lease.
    rc = hub["main"]([
        "warm", "--hub-dir", str(hub_dir), "--gpus", "H100,G4", "--high-mem", "--no-daemon", "--json",
    ])
    assert rc == 0
    warmed = json.loads(capsys.readouterr().out)
    assert warmed["status"] == "warm" and warmed["gpu"] == "G4" and warmed["account"] == "acct_primary"
    assert any("--gpu G4" in c and "--high-mem" in c for c in calls)

    # Check status exposes long entitlement cooldown (6h) and server orphans.
    assert hub["main"](["status", "--hub-dir", str(hub_dir)]) == 0
    st_txt = capsys.readouterr().out
    assert "orphan  gpu-a100-orphan-1  account=acct_primary  gpu=A100" in st_txt
    assert hub["main"](["status", "--hub-dir", str(hub_dir), "--json"]) == 0
    st = json.loads(capsys.readouterr().out)
    assert len(st["leases"]) == 1 and st["leases"][0]["gpu"] == "G4"
    ent_cds = [c for c in st["cooldowns"] if c["gpu"] == "H100" and c["reason"] == "entitlement-400"]
    assert len(ent_cds) == 2 and ent_cds[0]["remaining_sec"] > 20000

    # Anti-ban hourly rate cap blocks further allocation calls once reached.
    monkeypatch.setenv("COLAB_HUB_MAX_ALLOC_PER_HOUR", "2")
    rc_cap = hub["main"]([
        "warm", "--hub-dir", str(hub_dir), "--gpus", "G4", "--account", "acct_primary", "--no-daemon", "--json",
    ])
    assert rc_cap == 1
    cap_out = json.loads(capsys.readouterr().out)
    assert "rate-cap" in cap_out["note"]


def test_daemon_reloads_when_script_mtime_changes(tmp_path, monkeypatch):
    hub = runpy.run_path(str(SCRIPTS / "colab_hub.py"))
    g = hub["_daemon"].__globals__
    mtimes = [{"a": 1}, {"a": 2}]
    monkeypatch.setitem(g, "_daemon_watch_mtimes", lambda: mtimes.pop(0) if len(mtimes) > 1 else mtimes[0])
    monkeypatch.setitem(g, "dispatch_tick", lambda *_a, **_k: {"queued": 1, "running": 0, "leases": []})
    spawned = []
    monkeypatch.setitem(g, "_spawn", lambda hub_dir, vault, *args: spawned.append(args))

    rc = hub["_daemon"](tmp_path / "hub", None, 1.0, 60.0)
    assert rc == 0
    assert spawned == [("daemon", "--tick-sec", "1.0", "--idle-exit", "60.0")]
    assert not (tmp_path / "hub" / "daemon.pid").exists()


def test_job_dependency_chain_cu_estimate_and_install_daemon_dry_run(tmp_path, monkeypatch, capsys):
    hub = runpy.run_path(str(SCRIPTS / "colab_hub.py"))
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "step1.py").write_text("print('s1')\n", encoding="utf-8")
    (repo / "step2.py").write_text("print('s2')\n", encoding="utf-8")
    ext = tmp_path / "external_helper.py"
    ext.write_text("HELPER = 42\n", encoding="utf-8")
    hub_dir = tmp_path / "hub"
    hub_dir.mkdir()
    (hub_dir / "pool_cache.json").write_text(json.dumps({
        "accounts": [{"name": "a1", "balance": 1000.0}, {"name": "a2", "balance": 1000.0}],
    }), encoding="utf-8")

    # Submit step1 (queued) and step2 (--after step1, --extra-pack, --setup-cmd)
    assert hub["main"]([
        "submit", "--hub-dir", str(hub_dir), "--repo-root", str(repo),
        "--script", "step1.py", "--out-dir", str(tmp_path / "o1"),
        "--gpus", "LOCAL", "--no-smoke", "--no-dispatch", "--json",
    ]) == 0
    j1 = json.loads(capsys.readouterr().out)["id"]

    assert hub["main"]([
        "submit", "--hub-dir", str(hub_dir), "--repo-root", str(repo),
        "--script", "step2.py", "--out-dir", str(tmp_path / "o2"),
        "--gpus", "LOCAL", "--after", j1,
        "--extra-pack", f"{ext}::helpers/ext.py",
        "--setup-cmd", "echo cache_ready",
        "--no-smoke", "--no-dispatch", "--json",
    ]) == 0
    j2_row = json.loads(capsys.readouterr().out)
    assert j2_row["depends_on"] == j1
    assert "helpers/ext.py" in j2_row["extra_pack"]
    assert j2_row["setup_cmd"] == "echo cache_ready"

    # While j1 is still queued/running, j2 must wait and not allocate.
    with hub["_db"](hub_dir) as db:
        j2_db = db.execute("SELECT * FROM jobs WHERE id=?", (j2_row["id"],)).fetchone()
        assert hub["_dependency_state"](db, j2_db)[0] == "wait"
        db.execute("UPDATE jobs SET status='done' WHERE id=?", (j1,))
        assert hub["_dependency_state"](db, j2_db)[0] == "ready"
        db.execute("UPDATE jobs SET status='failed' WHERE id=?", (j1,))
        assert hub["_dependency_state"](db, j2_db)[0] == "blocked"

    # CU estimate & install-daemon dry-run
    assert hub["main"](["estimate", "--hub-dir", str(hub_dir), "--gpu", "A100", "--hours", "10", "--jobs", "2", "--json"]) == 0
    est = json.loads(capsys.readouterr().out)
    assert est["total_cu"] == 170.0 and est["pool_balance_cu"] == 2000.0 and est["pct_of_balance"] == 8.5

    assert hub["main"](["install-daemon", "--hub-dir", str(hub_dir), "--dry-run"]) == 0
    inst = json.loads(capsys.readouterr().out)
    assert inst["task_name"] == "RDS_ColabHub_Daemon" and "--idle-exit" in inst["daemon_argv"]


def test_colab_runner_g4_extra_pack_and_setup_cmd(tmp_path):
    from test_workflow_defect_guards import _bash_command, _mock_pool

    bash = _bash_command()
    if not bash:
        pytest.skip("Bash with Python and coreutils is required")

    def shell_path(path):
        if len(bash) == 1:
            return path.as_posix()
        return subprocess.check_output(
            [bash[0], "--exec", "wslpath", "-a", path.as_posix()], text=True, timeout=10
        ).strip()

    ext_dir = tmp_path / "_external_pkg"
    ext_dir.mkdir()
    (ext_dir / "helper_mod.py").write_text("MAGIC = 99\n", encoding="utf-8")
    (tmp_path / "train.py").write_text(
        "import argparse, json, os\nfrom pathlib import Path\nfrom ext_pkg.helper_mod import MAGIC\n"
        "p = argparse.ArgumentParser(); p.add_argument('--out-dir', type=Path, required=True); a = p.parse_args()\n"
        "cache_ok = (Path(os.environ['COLAB_CACHE_DIR']) / 'ready.txt').read_text().strip()\n"
        "(a.out_dir / 'res.json').write_text(json.dumps({'magic': MAGIC, 'cache': cache_ok}))\n",
        encoding="utf-8",
    )
    shim = _mock_pool(tmp_path)
    res = _run_colab(
        bash, tmp_path, shim, "train.py",
        "--gpu", "G4", "--high-mem", "--no-smoke",
        "--extra-pack", f"{shell_path(ext_dir)}::ext_pkg",
        "--setup-cmd", 'python -c "import os, pathlib; pathlib.Path(os.environ[\'COLAB_CACHE_DIR\'], \'ready.txt\').write_text(\'ok\')"',
    )
    assert res.returncode == 0, res.stdout + res.stderr
    out_json = json.loads((tmp_path / "out" / "res.json").read_text(encoding="utf-8"))
    assert out_json == {"magic": 99, "cache": "ok"}


def test_submit_then_eval_chains_warm_eval_job(tmp_path, capsys):
    hub = runpy.run_path(str(SCRIPTS / "colab_hub.py"))
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "train.py").write_text("print('train')\n", encoding="utf-8")
    (repo / "eval.py").write_text("print('eval')\n", encoding="utf-8")
    hub_dir = tmp_path / "hub"

    rc = hub["main"]([
        "submit", "--hub-dir", str(hub_dir),
        "--repo-root", str(repo), "--script", "train.py", "--out-dir", str(tmp_path / "out"),
        "--gpus", "L4,T4", "--then-eval", "eval.py", "--then-eval-args", "--split val",
        "--no-smoke", "--no-dispatch", "--json",
    ])
    assert rc == 0
    row = json.loads(capsys.readouterr().out)
    assert row["keep_session"] == 1
    eval_id = row["chained_eval_id"]
    with hub["_db"](hub_dir) as db:
        ev = dict(db.execute("SELECT * FROM jobs WHERE id=?", (eval_id,)).fetchone())
    assert ev["depends_on"] == row["id"]
    assert ev["script"] == "eval.py" and ev["script_args"] == "--split val"
    assert ev["exclusive"] == 0 and ev["gpus"] == "L4,T4"
    assert "eval.py" in ev["pack"]


def test_submit_stage2_requires_table_plan_while_explore_is_exempt(tmp_path, capsys):
    hub = runpy.run_path(str(SCRIPTS / "colab_hub.py"))
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "train.py").write_text("print('train')\n", encoding="utf-8")
    hub_dir = tmp_path / "hub"

    # Default explore mode submits freely without a table plan.
    assert hub["main"]([
        "submit", "--hub-dir", str(hub_dir), "--repo-root", str(repo),
        "--script", "train.py", "--out-dir", str(tmp_path / "out1"),
        "--gpus", "L4", "--no-smoke", "--no-dispatch", "--json",
    ]) == 0
    capsys.readouterr()

    # Stage-2 formal submit without TABLE_PLAN.md or --table-plan blocks cleanly (exit 2).
    rc_bad = hub["main"]([
        "submit", "--hub-dir", str(hub_dir), "--repo-root", str(repo),
        "--script", "train.py", "--out-dir", str(tmp_path / "out2"),
        "--gpus", "L4", "--stage", "stage2", "--no-smoke", "--no-dispatch",
    ])
    assert rc_bad == 2
    assert "table_plan_file" in capsys.readouterr().err

    # Once a valid main-table plan is provided, Stage-2 submit succeeds.
    plan = repo / "TABLE_PLAN.md"
    plan.write_text(
        "# Table 1 主表骨架\n- 指标：F1 ↑、端到端时延 ms ↓（三种子 FP32）\n- 同配方基线：U-Net、T=1 对照\n",
        encoding="utf-8",
    )
    rc_ok = hub["main"]([
        "submit", "--hub-dir", str(hub_dir), "--repo-root", str(repo),
        "--script", "train.py", "--out-dir", str(tmp_path / "out3"),
        "--gpus", "L4", "--stage", "stage2", "--no-smoke", "--no-dispatch", "--json",
    ])
    assert rc_ok == 0
    assert json.loads(capsys.readouterr().out)["status"] == "queued"


def test_log_only_crash_is_failed_and_blocks_downstream_chains(tmp_path, monkeypatch, capsys):
    hub_mod = runpy.run_path(str(SCRIPTS / "colab_hub.py"))
    g = hub_mod["main"].__globals__
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "train.py").write_text("raise RuntimeError('boom')\n", encoding="utf-8")
    (repo / "eval.py").write_text("print('eval')\n", encoding="utf-8")
    hub_dir = tmp_path / "hub"
    out_dir = tmp_path / "out_train"

    assert hub_mod["main"]([
        "submit", "--hub-dir", str(hub_dir), "--repo-root", str(repo),
        "--script", "train.py", "--out-dir", str(out_dir), "--name", "train1",
        "--gpus", "L4", "--then-eval", "eval.py", "--no-smoke", "--no-dispatch", "--json",
    ]) == 0
    train_row = json.loads(capsys.readouterr().out)
    train_id = train_row["id"]
    eval_id = train_row["chained_eval_id"]

    # Simulate _salvaged containing only run.log and another .log file -> must NOT count as salvaged.
    salv = out_dir / "_salvaged"
    salv.mkdir(parents=True)
    (salv / "run.log").write_text("ModuleNotFoundError: No module named 'missing_mod'\n", encoding="utf-8")
    (salv / "debug.log").write_text("trace\n", encoding="utf-8")
    assert hub_mod["_salvaged"]({"out_dir": str(out_dir)}) == 0

    with hub_mod["_db"](hub_dir) as db:
        db.execute("UPDATE jobs SET status='running', session='s1', account='acct_a', allocated_gpu='L4' WHERE id=?", (train_id,))
        status = hub_mod["_finish"](db, {"id": train_id}, 1, hub_mod["_salvaged"]({"out_dir": str(out_dir)}),
                                    "exit 1: ModuleNotFoundError: No module named 'missing_mod'")
        assert status == "failed"
        ev_row = db.execute("SELECT * FROM jobs WHERE id=?", (eval_id,)).fetchone()
        dep_kind, dep_note = hub_mod["_dependency_state"](db, ev_row)
        assert dep_kind == "blocked" and "failed" in dep_note

        # Even if a real checkpoint makes a crashed job 'salvaged', downstream chains must STILL stay blocked.
        (salv / "last.pth").write_bytes(b"ckpt")
        assert hub_mod["_salvaged"]({"out_dir": str(out_dir)}) == 1
        db.execute("UPDATE jobs SET status='salvaged' WHERE id=?", (train_id,))
        dep_kind2, dep_note2 = hub_mod["_dependency_state"](db, ev_row)
        assert dep_kind2 == "blocked" and "salvaged" in dep_note2


def test_traceback_extracted_into_last_note_and_repeat_crash_breaker(tmp_path, monkeypatch, capsys):
    hub_mod = runpy.run_path(str(SCRIPTS / "colab_hub.py"))
    g = hub_mod["main"].__globals__
    repo = tmp_path / "repo"
    repo.mkdir()
    script_file = repo / "train.py"
    script_file.write_text("import nonexistent_dep\n", encoding="utf-8")
    hub_dir = tmp_path / "hub"

    log_file = tmp_path / "sample.log"
    log_file.write_text(
        "[colab_runner] Allocated L4 on s1\n"
        "[worker] Traceback (most recent call last):\n"
        "[worker]   File \"/content/s1/train.py\", line 1, in <module>\n"
        "[worker]     import nonexistent_dep\n"
        "[worker] ModuleNotFoundError: No module named 'nonexistent_dep'\n"
        "[colab_runner] remote worker exited 1\n"
        "[SALVAGED] /tmp/_salvaged/run.log\n",
        encoding="utf-8",
    )
    extracted = hub_mod["_extract_error_from_log"](log_file, 1)
    assert "ModuleNotFoundError: No module named 'nonexistent_dep'" in extracted
    assert "[SALVAGED]" not in extracted and "remote worker exited" not in extracted

    # Run two failing jobs through _run_job (mocked runner writing traceback to {job_id}.log).
    monkeypatch.setitem(g, "fetch_pool_state", lambda *_, **__: {
        "threshold": 5.0, "limits": {"max_per_account": 5, "max_sessions": 16}, "total": {"assignments": 0},
        "accounts": [{"name": "acct_primary", "primary": True, "assignments": 0, "balance": 1000.0}],
    })
    monkeypatch.setitem(g, "_pool_command", lambda cmd: subprocess.CompletedProcess(cmd, 0, "", ""))
    monkeypatch.setitem(g, "_bash", shlex.split)

    def fake_popen(args, stdout=None, **kwargs):
        if stdout is not None:
            stdout.write(
                b"[worker] Traceback (most recent call last):\n"
                b"[worker] RuntimeError: CUDA out of memory. Tried to allocate 4.00 GiB\n"
                b"[colab_runner] remote worker exited 1\n"
            )
            stdout.flush()
        return SimpleNamespace(wait=lambda: 1)

    monkeypatch.setattr(subprocess, "Popen", fake_popen)

    for idx in (1, 2):
        assert hub_mod["main"]([
            "submit", "--hub-dir", str(hub_dir), "--repo-root", str(repo),
            "--script", "train.py", "--script-args", "--bs 64", "--out-dir", str(tmp_path / f"o{idx}"),
            "--name", f"run{idx}", "--gpus", "L4", "--no-smoke", "--no-dispatch", "--json",
        ]) == 0
        jid = json.loads(capsys.readouterr().out)["id"]
        hub_mod["dispatch_tick"](hub_dir, spawn_workers=False)
        assert hub_mod["_run_job"](hub_dir, None, jid) == 1
        with hub_mod["_db"](hub_dir) as db:
            row = dict(db.execute("SELECT status, last_note FROM jobs WHERE id=?", (jid,)).fetchone())
        assert row["status"] == "failed"
        assert "RuntimeError: CUDA out of memory" in row["last_note"]

    # Third identical submission must be blocked by repeat-crash circuit breaker (exit 2).
    rc_blocked = hub_mod["main"]([
        "submit", "--hub-dir", str(hub_dir), "--repo-root", str(repo),
        "--script", "train.py", "--script-args", "--bs 64", "--out-dir", str(tmp_path / "o3"),
        "--name", "run3", "--gpus", "L4", "--no-smoke", "--no-dispatch",
    ])
    err = capsys.readouterr().err
    assert rc_blocked == 2
    assert "repeat-crash circuit breaker" in err and "CUDA out of memory" in err and "--force" in err

    # Passing --force unblocks submission.
    assert hub_mod["main"]([
        "submit", "--hub-dir", str(hub_dir), "--repo-root", str(repo),
        "--script", "train.py", "--script-args", "--bs 64", "--out-dir", str(tmp_path / "o3_force"),
        "--name", "run3_force", "--gpus", "L4", "--no-smoke", "--no-dispatch", "--force", "--json",
    ]) == 0
    capsys.readouterr()

    # Editing script content changes SHA-256 and unblocks without --force.
    script_file.write_text("print('fixed batch size')\n", encoding="utf-8")
    assert hub_mod["main"]([
        "submit", "--hub-dir", str(hub_dir), "--repo-root", str(repo),
        "--script", "train.py", "--script-args", "--bs 64", "--out-dir", str(tmp_path / "o4"),
        "--name", "run4", "--gpus", "L4", "--no-smoke", "--no-dispatch", "--json",
    ]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "queued"


def test_preflight_missing_script_table_plan_auto_trigger_extra_pack_smoke_and_bundle_cap(tmp_path, capsys):
    hub_mod = runpy.run_path(str(SCRIPTS / "colab_hub.py"))
    repo = tmp_path / "repo"
    repo.mkdir()
    hub_dir = tmp_path / "hub"

    # 1. Missing --script blocked even with --no-smoke (and does not create hub.db).
    rc_miss = hub_mod["main"]([
        "submit", "--hub-dir", str(hub_dir), "--repo-root", str(repo),
        "--script", "does_not_exist.py", "--out-dir", str(tmp_path / "o0"),
        "--gpus", "L4", "--no-smoke", "--no-dispatch",
    ])
    assert rc_miss == 2 and "script not found" in capsys.readouterr().err
    assert not (hub_dir / "hub.db").exists()

    # 2. Missing --then-eval script blocked even with --no-smoke.
    (repo / "train.py").write_text("print('ok')\n", encoding="utf-8")
    rc_miss_eval = hub_mod["main"]([
        "submit", "--hub-dir", str(hub_dir), "--repo-root", str(repo),
        "--script", "train.py", "--then-eval", "missing_eval.py", "--out-dir", str(tmp_path / "o1"),
        "--gpus", "L4", "--no-smoke", "--no-dispatch",
    ])
    assert rc_miss_eval == 2 and "--then-eval script not found" in capsys.readouterr().err

    # 3. Passing --table-plan auto-enforces table-plan gate even under default --stage explore.
    rc_plan = hub_mod["main"]([
        "submit", "--hub-dir", str(hub_dir), "--repo-root", str(repo),
        "--script", "train.py", "--table-plan", "MISSING_PLAN.md", "--out-dir", str(tmp_path / "o2"),
        "--gpus", "L4", "--no-smoke", "--no-dispatch",
    ])
    assert rc_plan == 2 and "table_plan_file" in capsys.readouterr().err

    # 4. --extra-pack is staged into --smoke preflight.
    ext_pkg = tmp_path / "ext_helpers"
    ext_pkg.mkdir()
    (ext_pkg / "mod.py").write_text("VAL = 7\n", encoding="utf-8")
    (repo / "uses_ext.py").write_text(
        "import argparse\nfrom ext_helpers.mod import VAL\n"
        "p = argparse.ArgumentParser(); p.add_argument('--smoke', action='store_true'); p.add_argument('--out-dir')\n"
        "assert p.parse_args().smoke and VAL == 7\n",
        encoding="utf-8",
    )
    rc_smoke_fail = hub_mod["main"]([
        "submit", "--hub-dir", str(hub_dir), "--repo-root", str(repo),
        "--script", "uses_ext.py", "--out-dir", str(tmp_path / "o3"),
        "--gpus", "L4", "--no-dispatch",
    ])
    assert rc_smoke_fail == 2 and "ModuleNotFoundError" in capsys.readouterr().err
    rc_smoke_ok = hub_mod["main"]([
        "submit", "--hub-dir", str(hub_dir), "--repo-root", str(repo),
        "--script", "uses_ext.py", "--extra-pack", f"{ext_pkg}::ext_helpers",
        "--out-dir", str(tmp_path / "o4"), "--gpus", "L4", "--no-dispatch", "--json",
    ])
    assert rc_smoke_ok == 0
    capsys.readouterr()

    # 5. Bundle size cap (> --max-pack-mb) fails fast before GPU alloc; override allows submit.
    big_blob = repo / "big.bin"
    big_blob.write_bytes(b"0" * (2 * 1024 * 1024))
    rc_big = hub_mod["main"]([
        "submit", "--hub-dir", str(hub_dir), "--repo-root", str(repo),
        "--script", "train.py", "--pack", "train.py,big.bin", "--max-pack-mb", "1",
        "--out-dir", str(tmp_path / "o5"), "--gpus", "L4", "--no-smoke", "--no-dispatch",
    ])
    assert rc_big == 2 and "exceeds --max-pack-mb" in capsys.readouterr().err
    rc_big_ok = hub_mod["main"]([
        "submit", "--hub-dir", str(hub_dir), "--repo-root", str(repo),
        "--script", "train.py", "--pack", "train.py,big.bin", "--max-pack-mb", "5",
        "--out-dir", str(tmp_path / "o6"), "--gpus", "L4", "--no-smoke", "--no-dispatch", "--json",
    ])
    assert rc_big_ok == 0
    capsys.readouterr()


def test_then_eval_ephemeral_l4_lease_release_and_idle_gpu_probe(tmp_path, monkeypatch, capsys):
    hub_mod = runpy.run_path(str(SCRIPTS / "colab_hub.py"))
    g = hub_mod["main"].__globals__
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "train.py").write_text("print('train')\n", encoding="utf-8")
    (repo / "eval.py").write_text("print('eval')\n", encoding="utf-8")
    hub_dir = tmp_path / "hub"

    pool = {
        "threshold": 5.0, "limits": {"max_per_account": 5, "max_sessions": 16}, "total": {"assignments": 0},
        "accounts": [{"name": "acct_primary", "primary": True, "assignments": 0, "balance": 1000.0}],
    }
    pool_calls, runner_cmds, probe_calls = [], [], []
    live_probe = {"gpu_util": 0.0, "mem_util": 0.0, "free_mib": 20000.0}

    def fake_pool(cmd):
        args = shlex.split(cmd)
        action = next(a for a in ("new", "exec", "stop") if a in args)
        pool_calls.append((action, args[args.index(action) + 1]))
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setitem(g, "fetch_pool_state", lambda *_, **__: pool)
    monkeypatch.setitem(g, "_pool_command", fake_pool)
    monkeypatch.setitem(g, "probe_remote_gpu", lambda sess: probe_calls.append(sess) or live_probe)
    monkeypatch.setitem(g, "_bash", shlex.split)
    monkeypatch.setattr(subprocess, "Popen", lambda args, **_: runner_cmds.append(args) or SimpleNamespace(wait=lambda: 0))

    assert hub_mod["main"]([
        "submit", "--hub-dir", str(hub_dir), "--repo-root", str(repo),
        "--script", "train.py", "--out-dir", str(tmp_path / "out"),
        "--gpus", "L4", "--then-eval", "eval.py", "--no-smoke", "--no-dispatch", "--json",
    ]) == 0
    row = json.loads(capsys.readouterr().out)
    train_id, eval_id = row["id"], row["chained_eval_id"]

    # Dispatch train -> creates ephemeral L4 lease.
    st1 = hub_mod["dispatch_tick"](hub_dir, spawn_workers=False)
    assert len(st1["leases"]) == 1 and st1["leases"][0]["ephemeral"] == 1
    session = st1["leases"][0]["session"]

    # Finish train -> passes --handoff-dir, keeps ephemeral lease alive while eval is queued,
    # and backfill dispatch_tick activates eval onto the same warm lease (probing live VRAM first).
    monkeypatch.setitem(g, "_spawn", lambda *a, **k: SimpleNamespace(pid=0))
    assert hub_mod["_run_job"](hub_dir, None, train_id) == 0
    assert any("--handoff-dir" in arg for arg in runner_cmds[-1])
    assert ("stop", session) not in pool_calls
    assert probe_calls == [session]

    # Finish eval -> passes --train-out-remote + --cleanup-handoff, then IMMEDIATELY stops ephemeral L4 VM!
    with hub_mod["_db"](hub_dir) as db:
        db.execute("UPDATE jobs SET runner_pid=NULL WHERE id=?", (eval_id,))
    assert hub_mod["_run_job"](hub_dir, None, eval_id) == 0
    assert any("--train-out-remote" in arg for arg in runner_cmds[-1])
    assert any("--cleanup-handoff" in arg for arg in runner_cmds[-1])
    assert ("stop", session) in pool_calls
    with hub_mod["_db"](hub_dir) as db:
        assert db.execute("SELECT count(*) FROM leases").fetchone()[0] == 0

    # Verify idle lease reuse rejects dirty GPU (low live free_mib) when existing==[].
    with hub_mod["_db"](hub_dir) as db:
        db.execute(
            "INSERT INTO leases (session, account, gpu, idle_lease_sec, created_at, idle_since, last_heartbeat, ephemeral) "
            "VALUES ('dirty_vm', 'acct_primary', 'A100', 7200, '2026-12-03 10:00:00', 0, 0, 0)"
        )
        live_probe["free_mib"] = 157.0
        fake_job = {"gpus": "A100", "keep_session": -1, "exclusive": 0, "workload_json": json.dumps({"vram_gb": 6.0})}
        lease, _ = hub_mod["_find_lease"](db, fake_job, {"acct_primary": {"primary": True}})
        assert lease is None


def test_colab_runner_handoff_and_poll_loss_detach_preserves_remote_worker(tmp_path):
    from test_workflow_defect_guards import _bash_command, _mock_pool, _write

    assert b"\r\n" not in (SCRIPTS / "colab_runner.sh").read_bytes()
    bash = _bash_command()
    if not bash:
        pytest.skip("Bash with Python and coreutils is required")

    # 1. Remote handoff survives train's cleanup_remote_workdir and feeds chained eval.
    shim = _mock_pool(tmp_path)
    mock = shim.with_name("pool.py")
    mock.write_text(
        mock.read_text(encoding="utf-8").replace('content / Path(remote).name', 'content / remote.removeprefix("/content/")'),
        encoding="utf-8",
        newline="\n",
    )
    _write(tmp_path / "train_h.py", """
        import argparse
        from pathlib import Path
        p = argparse.ArgumentParser()
        p.add_argument('--out-dir', type=Path, required=True)
        a = p.parse_args()
        (a.out_dir / 'model.pth').write_bytes(b'trained-weights')
    """)
    _write(tmp_path / "eval_h.py", """
        import argparse, json, os
        from pathlib import Path
        p = argparse.ArgumentParser()
        p.add_argument('--out-dir', type=Path, required=True)
        a = p.parse_args()
        ckpt = Path(os.environ['COLAB_TRAIN_OUT_DIR']) / 'model.pth'
        (a.out_dir / 'eval.json').write_text(json.dumps({'bytes': ckpt.read_bytes().decode()}))
    """)
    r1 = _run_colab(
        bash, tmp_path, shim, "train_h.py",
        "--session", "chain_vm", "--keep-session", "--adopt-session",
        "--remote-dir", "/content/chain_vm/jobs/j1",
        "--handoff-dir", "/content/chain_vm/handoff/j1", "--no-smoke",
    )
    assert r1.returncode == 0, r1.stdout + r1.stderr
    assert not (tmp_path / "remote_content/chain_vm/jobs/j1").exists()
    assert (tmp_path / "remote_content/chain_vm/handoff/j1/model.pth").read_bytes() == b"trained-weights"

    r2 = _run_colab(
        bash, tmp_path, shim, "eval_h.py",
        "--session", "chain_vm", "--keep-session", "--adopt-session",
        "--remote-dir", "/content/chain_vm/jobs/j2",
        "--train-out-remote", "/content/chain_vm/handoff/j1",
        "--cleanup-handoff", "/content/chain_vm/handoff/j1", "--no-smoke",
    )
    assert r2.returncode == 0, r2.stdout + r2.stderr
    assert json.loads((tmp_path / "out/eval.json").read_text(encoding="utf-8")) == {"bytes": "trained-weights"}
    assert not (tmp_path / "remote_content/chain_vm/handoff/j1").exists()

    # 2. Persistent poll loss detaches cleanly (rc=75) without stopping VM or SIGKILLing worker.
    poll_dir = tmp_path / "poll_detach"
    poll_dir.mkdir()
    _write(poll_dir / "long_job.py", """
        import argparse, time
        from pathlib import Path
        p = argparse.ArgumentParser()
        p.add_argument('--out-dir', type=Path, required=True)
        p.parse_args()
        time.sleep(6)
    """)
    shim2 = _mock_pool(poll_dir)
    pool_py2 = shim2.with_name("pool.py")
    pool_py2.write_text(
        pool_py2.read_text(encoding="utf-8").replace(
            'source = Path(extra[extra.index("-f") + 1]).read_text(encoding="utf-8")',
            'source = Path(extra[extra.index("-f") + 1]).read_text(encoding="utf-8")\n'
            '    if \'module["control"]("poll"\' in source:\n'
            '        print("RuntimeError: Connection was lost.", flush=True)\n'
            '        sys.exit(1)',
        ),
        encoding="utf-8",
        newline="\n",
    )
    def _sp(p):
        if len(bash) == 1:
            return p.as_posix()
        return subprocess.check_output([bash[0], "--exec", "wslpath", "-a", p.as_posix()], text=True, timeout=10).strip()

    py_bin = Path(sys.executable).as_posix() if len(bash) == 1 else "python3"
    setup = ('export PATH="/usr/bin:/bin:$PATH" COLAB_POOL="$1" MOCK_POOL="$2" PYTHON_BIN="$3" '
             'MSYS2_ARG_CONV_EXCL="/content/" COLAB_RUNNER_MAX_POLL_FAILURES=2; shift 3; exec bash "$@"')
    res = subprocess.run(
        [*bash, "-c", setup, "bash", _sp(shim2), _sp(pool_py2), py_bin,
         _sp(SCRIPTS / "colab_runner.sh"), "--repo-root", _sp(poll_dir), "--script", "long_job.py",
         "--pack", "long_job.py", "--out-dir", _sp(poll_dir / "out"), "--session", "detach_vm",
         "--use-pool", "--no-smoke", "--no-notify", "--poll-sec", "1", "--timeout", "20"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
    )
    assert res.returncode == 75, res.stdout + res.stderr
    assert "detaching for --reattach" in res.stderr
    ev_lines = (poll_dir / "events.log").read_text(encoding="utf-8").splitlines()
    assert "stop" not in ev_lines
    assert (poll_dir / "remote_content/detach_vm/worker.pid").is_file()


def test_command_center_gpu_timestamp_refresh_and_windows_no_popup(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    data = vault / "知识库/_数据"
    data.mkdir(parents=True)
    (data / "local_gpu_status.json").write_text(json.dumps({
        "name": "Local GPU", "status": "ok", "summary": "last run",
        "updated": "2026-12-02 21:57:11",
    }), encoding="utf-8")
    (data / "colab_hub_state.json").write_text(json.dumps({
        "updated": "2026-12-03 11:52:02", "total_cu": 2000.0, "active_vms": 1, "queued": 0, "cap": 5,
        "local_gpu": {"name": "Local GPU", "status": "idle", "util_pct": 2.0, "mem_used_mib": 512.0,
                      "mem_total_mib": 32607.0, "temp_c": 44.0, "active_job": "", "queued": 0},
        "accounts": [], "leases": [], "jobs": [],
    }), encoding="utf-8")

    snap = center["_collect_dashboard"](vault, today=center["date"](2026, 12, 3))["html_snapshot"]
    assert snap["gpu"]["updated"] == "2026-12-03 11:52:02"
    assert snap["gpu"]["util_pct"] == 2.0

    # Verify Windows subprocess calls in command_center.cleanup_oneoff_task & refresh_overviews.notify.
    ro = runpy.run_path(str(Path(__file__).resolve().parents[1] / "extras/collab/refresh_overviews.py"))
    ro_calls = []
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: ro_calls.append((cmd, kw)) or subprocess.CompletedProcess(cmd, 0, "", ""))
    monkeypatch.delenv("RDS_TOAST_NOTIFY", raising=False)
    ro["notify"]("title", "body")
    assert ro_calls == []
    if os.name == "nt":
        monkeypatch.setenv("RDS_TOAST_NOTIFY", "1")
        ro["notify"]("title", "body")
        assert len(ro_calls) == 1
        assert ro_calls[0][1].get("creationflags") == subprocess.CREATE_NO_WINDOW

        cc_kw = []
        def fake_schtasks(cmd, **kw):
            cc_kw.append(kw)
            xml = '<?xml version="1.0" encoding="UTF-16"?><Task><Triggers><TimeTrigger/></Triggers></Task>'
            return subprocess.CompletedProcess(cmd, 0, stdout=xml if "/Query" in cmd else "OK", stderr="")
        assert center["cleanup_oneoff_task"]("Demo_Once", tmp_path / "bak", runner=fake_schtasks) == "deleted"
        assert len(cc_kw) == 2
        assert all(kw.get("creationflags") == subprocess.CREATE_NO_WINDOW for kw in cc_kw)


def test_v752_status_readonly_reattach_copack_cancel_drift_and_local_out_dir(tmp_path, monkeypatch):
    hub_dir = tmp_path / "hub"
    vault = tmp_path / "vault"
    (vault / "知识库/_数据").mkdir(parents=True)
    repo = tmp_path / "repo"
    repo.mkdir()
    out_dir = tmp_path / "out"

    # 1. P0 #1: status is strictly read-only; transient probe timeout keeps reattach_pending=1 for next tick.
    probe_calls = []
    spawned = []
    probe_seq = iter([None, True])
    monkeypatch.setitem(hub, "fetch_pool_state", lambda *_, **__: pool_state(1))
    monkeypatch.setitem(hub, "_pid_alive", lambda pid: False)
    monkeypatch.setitem(hub, "probe_session_alive", lambda s, r="": probe_calls.append(s) or next(probe_seq, True))
    monkeypatch.setitem(hub, "_spawn", lambda hd, v, *a: spawned.append(a) or SimpleNamespace(pid=77777))
    assert hub["main"]([
        "--hub-dir", str(hub_dir), "attach",
        "--session", "sess_reattach", "--account", "primary_demo", "--gpu", "A100",
        "--out-dir", str(out_dir), "--name", "reattach_job", "--no-spawn",
    ]) == 0
    with hub["_db"](hub_dir) as db:
        db.execute("UPDATE jobs SET runner_pid=NULL, reattach_pending=1, last_note='detached; awaiting reattach' WHERE name='reattach_job'")
    # Calling status must NOT call probe_session_alive or alter reattach_pending/last_note.
    hub["_status"](hub_dir, vault=None)
    assert probe_calls == []
    # Tick 1: transient probe timeout (None) -> still keeps reattach_pending=1.
    hub["dispatch_tick"](hub_dir, spawn_workers=True)
    assert len(probe_calls) == 1 and spawned == []
    assert jobs_by_name(tmp_path)["reattach_job"]["reattach_pending"] == 1
    # Tick 2: probe recovers (True) -> spawns --reattach and assigns new PID!
    hub["dispatch_tick"](hub_dir, spawn_workers=True)
    assert len(probe_calls) == 2 and any("--reattach" in a for a in spawned)
    j_re = jobs_by_name(tmp_path)["reattach_job"]
    assert j_re["runner_pid"] == 77777 and j_re["reattach_pending"] == 0

    # 2. P0 #2: Cancelling co-packed job A on a shared lease must NOT stop VM or touch sibling job B.
    stopped_sessions = []
    killed_pgs = []
    monkeypatch.setitem(hub, "_stop_session", lambda s: stopped_sessions.append(s) or True)
    monkeypatch.setitem(hub, "_kill_remote_job_pg", lambda s, r: killed_pgs.append((s, r)) or True)
    with hub["_db"](hub_dir) as db:
        db.execute(
            "INSERT INTO leases (session, account, gpu, idle_lease_sec, created_at, last_heartbeat) VALUES ('shared_a100', 'primary_demo', 'A100', 7200, '2026-12-03', 100.0)"
        )
        for jid, nm, rdir in (("job_a", "copack_a", "/content/shared_a100/jobs/job_a"),
                              ("job_b", "copack_b", "/content/shared_a100/jobs/job_b")):
            db.execute(
                """INSERT INTO jobs (id, name, project, repo_root, script, pack, data_files, pip_packages,
                   script_args, out_dir, gpus, strategy, status, session, account, allocated_gpu, runner_pid,
                   created_at, remote_dir) VALUES (?, ?, 'p', ?, 's.py', 's.py', '', '', '', ?, 'A100',
                   'primary-first', 'running', 'shared_a100', 'primary_demo', 'A100', 11111, '2026-12-03', ?)""",
                (jid, nm, str(repo), str(out_dir / nm), rdir),
            )
    assert hub["_cancel"](hub_dir, None, "job_a") == 0
    assert stopped_sessions == []
    assert killed_pgs == [("shared_a100", "/content/shared_a100/jobs/job_a")]
    jmap = jobs_by_name(tmp_path)
    assert jmap["copack_a"]["status"] == "cancelled"
    assert jmap["copack_b"]["status"] == "running"

    # If remote process-group kill fails on a shared VM, do NOT mark job_c cancelled silently!
    with hub["_db"](hub_dir) as db:
        db.execute(
            """INSERT INTO jobs (id, name, project, repo_root, script, pack, data_files, pip_packages,
               script_args, out_dir, gpus, strategy, status, session, account, allocated_gpu, runner_pid,
               created_at, remote_dir) VALUES ('job_c', 'copack_c', 'p', ?, 's.py', 's.py', '', '', '', ?, 'A100',
               'primary-first', 'running', 'shared_a100', 'primary_demo', 'A100', 11111, '2026-12-03', '/content/shared_a100/jobs/job_c')""",
            (str(repo), str(out_dir / "copack_c")),
        )
    monkeypatch.setitem(hub, "_kill_remote_job_pg", lambda s, r: False)
    assert hub["_cancel"](hub_dir, None, "job_c") == 1
    jmap2 = jobs_by_name(tmp_path)
    assert jmap2["copack_c"]["status"] == "running" and "cancel_failed" in jmap2["copack_c"]["last_note"]
    assert jmap2["copack_c"]["reattach_pending"] == 1

    # Once the remote VM vanishes on Google's side (probe_session_alive -> False), _reconcile reaps cancel_failed -> cancelled!
    monkeypatch.setitem(hub, "probe_session_alive", lambda s, r="": False)
    with hub["_db"](hub_dir) as db:
        hub["_reconcile"](db, hub_dir=hub_dir, spawn_workers=False)
    jmap3 = jobs_by_name(tmp_path)
    assert jmap3["copack_c"]["status"] == "cancelled" and "remote session gone" in jmap3["copack_c"]["last_note"]

    # Real colab-pool Rich-box stderr ("Session '...' is not in the pool.") MUST be recognized by _session_missing!
    rich_err = (
        "╭─── Account operation failed ───╮\n"
        "│ Session 'hub_probe_twophase_s_db69a2' is\n"
        "│ not in the pool. Use 'pool list' to see. │\n"
        "╰────────────────────────────────╯\n"
    )
    assert hub["_session_missing"](subprocess.CompletedProcess(["pool"], 1, "", rich_err)) is True

    # 3. P0 #6 + P1 #1: Local job receives --out-dir automatically, and input drift blocks launch.
    arg_script = repo / "req_out.py"
    arg_script.write_text(
        "import argparse\nfrom pathlib import Path\n"
        "p = argparse.ArgumentParser()\np.add_argument('--out-dir', type=Path, required=True)\n"
        "a = p.parse_args()\n(a.out_dir / 'ok.txt').write_text('ran', encoding='utf-8')\n",
        encoding="utf-8",
    )
    assert hub["main"]([
        "--hub-dir", str(hub_dir), "submit", "--repo-root", str(repo),
        "--script", "req_out.py", "--out-dir", str(out_dir / "loc_ok"), "--name", "loc_arg",
        "--gpus", "LOCAL", "--no-smoke", "--no-dispatch", "--no-daemon",
    ]) == 0
    loc_id = jobs_by_name(tmp_path)["loc_arg"]["id"]
    with hub["_db"](hub_dir) as db:
        db.execute("UPDATE jobs SET status='running', allocated_gpu='LOCAL', account='local' WHERE id=?", (loc_id,))
    assert hub["_run_job"](hub_dir, None, loc_id) == 0
    assert (out_dir / "loc_ok" / "ok.txt").read_text(encoding="utf-8") == "ran"

    # Now submit a second job, mutate req_out.py before launch -> input drift check must fail before running!
    assert hub["main"]([
        "--hub-dir", str(hub_dir), "submit", "--repo-root", str(repo),
        "--script", "req_out.py", "--out-dir", str(out_dir / "loc_drift"), "--name", "loc_drift",
        "--gpus", "LOCAL", "--no-smoke", "--no-dispatch", "--no-daemon",
    ]) == 0
    drift_id = jobs_by_name(tmp_path)["loc_drift"]["id"]
    arg_script.write_text("raise AssertionError('should not execute drifted script')\n", encoding="utf-8")
    with hub["_db"](hub_dir) as db:
        db.execute("UPDATE jobs SET status='running', allocated_gpu='LOCAL', account='local' WHERE id=?", (drift_id,))
    assert hub["_run_job"](hub_dir, None, drift_id) == 2
    j_drift = jobs_by_name(tmp_path)["loc_drift"]
    assert j_drift["status"] == "failed" and "input drift detected" in j_drift["last_note"]

    # 4. P1 #6 + live dashboard fixes: truncated totals, missing telemetry -> unknown/None, stale local summary cleared.
    board_mod = runpy.run_path(str(SCRIPTS / "colab_hub_board.py"))
    many_jobs = [
        {"id": f"j{i}", "project": "p", "name": f"q{i}", "status": "queued", "gpus": "LOCAL",
         "allocated_gpu": None, "account": "", "last_note": ""}
        for i in range(25)
    ]
    board_mod["render_board"](
        vault,
        {"pool": pool_state(0), "jobs": many_jobs, "queued": 25, "running": 0,
         "active": 0, "leases": [], "cooldowns": [], "unmanaged_vms": [], "orphans": []},
        {},
        now_fn=lambda: "2026-12-03 13:45:00",
        probe_local_fn=lambda: None,
        render_dashboard=False,
    )
    saved = json.loads((vault / "知识库/_数据/colab_hub_state.json").read_text(encoding="utf-8"))
    assert saved["queued_total"] == 25 and saved["jobs_total"] == 25 and saved["jobs_truncated"] is True
    assert len(saved["jobs"]) == 20
    assert saved["local_gpu"]["status"] == "unknown" and saved["local_gpu"]["temp_c"] is None

    # Stale local_gpu_status.json "实时监测 ..." summary is stripped when fresh busy metrics arrive; HTML reflects busy lock & activeComputeN.
    (vault / "知识库/_数据/local_gpu_status.json").write_text(json.dumps({
        "name": "RTX 5090", "status": "busy", "summary": "实时监测 util=84% mem=19511MiB",
        "gpu": "NVIDIA GeForce RTX 5090, 84 %, 19511 MiB, 32607 MiB", "updated": "2026-12-02 21:57:11",
    }, ensure_ascii=False), encoding="utf-8")
    (vault / "知识库/_数据/colab_hub_state.json").write_text(json.dumps({
        "updated": "2026-12-03 13:46:00", "total_cu": 4000.0, "active_vms": 3, "queued": 1,
        "running_total": 1, "queued_total": 1, "jobs_total": 12, "jobs_truncated": False, "cap": 5,
        "local_gpu": {"name": "NVIDIA GeForce RTX 5090", "status": "busy", "util_pct": 54.0,
                      "mem_used_mib": 25100.0, "mem_total_mib": 32607.0, "temp_c": 54.0,
                      "active_job": "", "queued": 0, "telemetry_ok": True},
        "accounts": [], "leases": [], "unmanaged_vms": [{"session": "ext1", "account": "a", "gpu": "L4"}], "jobs": [],
    }, ensure_ascii=False), encoding="utf-8")
    snap = center["_collect_dashboard"](vault, today=center["date"](2026, 12, 3))["html_snapshot"]
    assert snap["gpu"]["summary"] == "" and snap["gpu"]["gpu"] == ""
    assert snap["gpu"]["metrics_updated"] == "2026-12-03 13:46:00"
    assert snap["gpu"]["last_run_updated"] == "2026-12-02 21:57:11"
    html_out = center["render_html"](vault, today=center["date"](2026, 12, 3))
    assert "外部占用 · 暂不可提交" in html_out and "activeComputeN" in html_out


def test_v752_colab_runner_preserves_remote_when_download_and_salvage_fail(tmp_path):
    from test_workflow_defect_guards import _bash_command, _mock_pool, _write

    raw = (SCRIPTS / "colab_runner.sh").read_bytes()
    assert b"\r\n" not in raw
    bash = _bash_command()
    if not bash:
        assert b"AWAITING_RECOVERY=1" in raw and b"exit 76" in raw
        return
    shim = _mock_pool(tmp_path)
    pool_py = shim.with_name("pool.py")
    # Force all archive downloads (runs_out, salvage, snapshot) to fail!
    pool_py.write_text(
        pool_py.read_text(encoding="utf-8").replace(
            'elif action == "download":',
            'elif action == "download":\n    log("download_fail:" + Path(extra[0]).name)\n    sys.stderr.write("transient download error\\n")\n    sys.exit(1)\nelif False:',
        ),
        encoding="utf-8",
        newline="\n",
    )
    _write(tmp_path / "ok_job.py", """
        import argparse
        from pathlib import Path
        p = argparse.ArgumentParser()
        p.add_argument('--out-dir', type=Path, required=True)
        a = p.parse_args()
        (a.out_dir / 'final.json').write_text('{"score": 1}', encoding='utf-8')
    """)
    res = _run_colab(bash, tmp_path, shim, "ok_job.py", "--session", "keep_art", "--no-smoke")
    assert res.returncode == 76, res.stdout + res.stderr
    events = (tmp_path / "events.log").read_text(encoding="utf-8").splitlines()
    assert "stop" not in events
    assert (tmp_path / "remote_content/keep_art_runs_out.tar.gz").is_file()


def test_v753_spawn_log_names_and_reattach_cas_note_healing(tmp_path, monkeypatch):
    hub_dir = tmp_path / "hub"
    assert hub["_spawn_log_name"](("daemon", "--tick-sec", "30.0", "--idle-exit", "0.0")) == "daemon.log"
    assert hub["_spawn_log_name"](("_run-job", "job_20261203_abc123", "--reattach")) == "job_20261203_abc123.log"
    assert hub["_spawn_log_name"](("_run-job", "job_20261203_abc123")) == "job_20261203_abc123.log"

    # 1. Live active watcher with stale 'awaiting reattach' note is healed in-place by _reconcile without respawning.
    assert hub["main"]([
        "--hub-dir", str(hub_dir), "attach",
        "--session", "s_heal", "--account", "primary_demo", "--gpu", "A100",
        "--out-dir", str(tmp_path / "out_heal"), "--project", "p", "--name", "heal_job", "--no-spawn",
    ]) == 0
    jid = jobs_by_name(tmp_path)["heal_job"]["id"]
    with hub["_db"](hub_dir) as db:
        db.execute(
            "UPDATE jobs SET runner_pid=88888, reattach_pending=1, "
            "last_note='detached by local signal (143); awaiting reattach' WHERE id=?",
            (jid,),
        )
    spawned = []
    monkeypatch.setitem(hub, "_pid_alive", lambda pid: pid == 88888)
    monkeypatch.setitem(hub, "_spawn", lambda *a: spawned.append(a))
    with hub["_db"](hub_dir) as db:
        hub["_reconcile"](db, hub_dir=hub_dir, vault=None, spawn_workers=True)
    healed = jobs_by_name(tmp_path)["heal_job"]
    assert spawned == []
    assert healed["runner_pid"] == 88888 and healed["reattach_pending"] == 0
    assert healed["last_note"] == "reattached; watching remote session"

    # 2. Stale old watcher exit (owner_pid != current runner_pid) cannot clobber a newly reattached watcher.
    with hub["_db"](hub_dir) as db:
        with db:
            res = hub["_finish"](db, healed, 1, 0, "stale watcher exited 1", owner_pid=11111)
    assert res is None
    still_running = jobs_by_name(tmp_path)["heal_job"]
    assert still_running["status"] == "running" and still_running["runner_pid"] == 88888

    # 3. _run_job(..., reattach=True) clears stale 'awaiting reattach' note on claim and guards detach CAS.
    with hub["_db"](hub_dir) as db:
        db.execute(
            "UPDATE jobs SET runner_pid=NULL, reattach_pending=1, "
            "last_note='detached by local signal (143); awaiting reattach' WHERE id=?",
            (jid,),
        )

    class _FakeProc:
        def wait(self):
            # Simulate a concurrent new watcher (99999) taking over before this old watcher returns 143
            with hub["_db"](hub_dir) as db2:
                assert db2.execute("SELECT last_note FROM jobs WHERE id=?", (jid,)).fetchone()[0] == "reattached; watching remote session"
                db2.execute("UPDATE jobs SET runner_pid=99999, last_note='new watcher active' WHERE id=?", (jid,))
            return 143

    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: _FakeProc())
    assert hub["_run_job"](hub_dir, None, jid, reattach=True) == 143
    after_race = jobs_by_name(tmp_path)["heal_job"]
    assert after_race["runner_pid"] == 99999 and after_race["reattach_pending"] == 0
    assert after_race["last_note"] == "new watcher active"


def test_ansi_rich_error_matchers_and_null_pid_orphan_dead_session_reaping(tmp_path, monkeypatch):
    hub_dir = tmp_path / "hub"
    repo = tmp_path / "repo"
    repo.mkdir()
    out_dir = tmp_path / "out"

    # 1. ANSI escape sequences + Rich box-drawing chars across wrapped stdout/stderr lines.
    ansi_rich_missing = (
        "\x1b[1;31m╭─── Account operation failed ───╮\x1b[0m\n"
        "\x1b[31m│\x1b[0m Session \x1b[1m'hub_probe_twophase_s_\x1b[0m \x1b[31m│\x1b[0m\n"
        "\x1b[31m│\x1b[0m \x1b[1mdb69a2'\x1b[0m is\n"
        "\x1b[31m│\x1b[0m not in the pool.               \x1b[31m│\x1b[0m\n"
        "\x1b[1;31m╰────────────────────────────────╯\x1b[0m\n"
    )
    assert hub["_session_missing"](subprocess.CompletedProcess(["pool"], 1, ansi_rich_missing, "warn\n")) is True

    ansi_heavy_vanished = (
        "\x1b[33m┏━━━ Colab Runtime Error ━━━┓\x1b[0m\n"
        "\x1b[33m┃\x1b[0m Runtime 's_123' vanished  \x1b[33m┃\x1b[0m\n"
        "\x1b[33m┗━━━━━━━━━━━━━━━━━━━━━━━━━━━┛\x1b[0m\n"
    )
    assert hub["_session_missing"](subprocess.CompletedProcess(["pool"], 1, "", ansi_heavy_vanished)) is True

    # Transient network disconnect wrapped in ANSI/Rich box must NOT be misclassified as missing session (I2).
    ansi_transient = "\x1b[31m╭─ Error ─╮\n│ RuntimeError: Connection was lost. │\n╰─────────╯\x1b[0m\n"
    assert hub["_session_missing"](subprocess.CompletedProcess(["pool"], 1, "", ansi_transient)) is False

    # ANSI-colored Python traceback extraction in _extract_error_from_log.
    ansi_log = tmp_path / "ansi_err.log"
    ansi_log.write_text(
        "\x1b[36m[worker]\x1b[0m Traceback (most recent call last):\n"
        "\x1b[1;31m[worker] RuntimeError: CUDA out of memory on device 0\x1b[0m\n",
        encoding="utf-8",
    )
    extracted = hub["_extract_error_from_log"](ansi_log, 1)
    assert "RuntimeError: CUDA out of memory on device 0" in extracted
    assert "\x1b" not in extracted

    # Quota / 400 / 503 / 412 matchers in _allocate with ANSI + Rich box formatting in stdout/stderr.
    alloc_responses = {
        ("primary_demo", "H100"): subprocess.CompletedProcess(
            ["pool"], 1,
            "\x1b[31m╭─ Failed ─╮\n│ Out of compute\n│ units (400) │\n╰──────────╯\x1b[0m",
            "warning: retrying",
        ),
        ("backup_demo", "H100"): subprocess.CompletedProcess(
            ["pool"], 1, "",
            "\x1b[31m╭─ HTTP 503 ─╮\n│ Service\n│ Unavailable │\n╰────────────╯\x1b[0m",
        ),
        ("primary_demo", "A100"): subprocess.CompletedProcess(
            ["pool"], 1, "",
            "\x1b[33m┏─ Refused ─┓\n┃ 412 Allocation\n┃ refused (capacity) ┃\n┗━━━━━━━━━━━┛\x1b[0m",
        ),
        ("backup_demo", "A100"): subprocess.CompletedProcess(["pool"], 0, "", ""),
    }

    def fake_alloc_cmd(command):
        parts = shlex.split(command)
        acc = parts[parts.index("--account") + 1]
        gpu = parts[parts.index("--gpu") + 1]
        return alloc_responses[(acc, gpu)]

    monkeypatch.setitem(hub, "_pool_command", fake_alloc_cmd)
    with hub["_db"](hub_dir) as db:
        acc, tier, note = hub["_allocate"](
            {"gpus": "H100,A100", "high_mem": 0},
            ["primary_demo", "backup_demo"],
            "sess_alloc_test",
            db=db,
            now_ts=1000.0,
        )
        assert (acc, tier) == ("backup_demo", "A100") and "allocated A100" in note
        cds = {(c["account"], c["gpu"]): c["reason"] for c in hub["active_cooldowns"](db, now_ts=1000.0)}
    assert cds[("primary_demo", "H100")] == "entitlement-400"
    assert cds[("backup_demo", "H100")] == "503"
    assert cds[("primary_demo", "A100")] == "412"

    # 2. cancel_failed on a STILL-LIVE shared VM must NOT respawn --reattach or lose cancel_failed note!
    killed_attempts = []
    spawned_reattach = []
    monkeypatch.setitem(hub, "_pid_alive", lambda pid: False)
    monkeypatch.setitem(hub, "probe_session_alive", lambda s, r="": None)
    monkeypatch.setitem(hub, "_spawn", lambda *a: spawned_reattach.append(a) or SimpleNamespace(pid=55555))
    monkeypatch.setitem(hub, "_kill_remote_job_pg", lambda s, r: killed_attempts.append((s, r)) or False)
    with hub["_db"](hub_dir) as db:
        db.execute(
            """INSERT INTO jobs (id, name, project, repo_root, script, pack, data_files, pip_packages,
               script_args, out_dir, gpus, strategy, status, session, account, allocated_gpu, runner_pid,
               reattach_pending, last_note, created_at, started_at, remote_dir)
               VALUES ('cf_live', 'cf_live', 'p', ?, 's.py', 's.py', '', '', '', ?, 'A100', 'primary-first',
               'running', 'live_shared', 'primary_demo', 'A100', NULL, 1,
               'cancel_failed: remote process group could not be verified terminated',
               '2026-12-03 10:00:00', '2026-12-03 10:00:00', '/content/live_shared/jobs/cf_live')""",
            (str(repo), str(out_dir / "cf_live")),
        )
        # Transient probe=None preserves cancel_failed note without overwriting it.
        hub["_reconcile"](db, hub_dir=hub_dir, spawn_workers=True)
    assert jobs_by_name(tmp_path)["cf_live"]["last_note"].startswith("cancel_failed:")
    assert spawned_reattach == []

    # Probe=True with failing kill still does NOT spawn --reattach; once kill succeeds, transitions to cancelled!
    monkeypatch.setitem(hub, "probe_session_alive", lambda s, r="": True)
    with hub["_db"](hub_dir) as db:
        hub["_reconcile"](db, hub_dir=hub_dir, spawn_workers=True)
    assert spawned_reattach == [] and jobs_by_name(tmp_path)["cf_live"]["status"] == "running"
    monkeypatch.setitem(hub, "_kill_remote_job_pg", lambda s, r: True)
    with hub["_db"](hub_dir) as db:
        hub["_reconcile"](db, hub_dir=hub_dir, spawn_workers=True)
    assert jobs_by_name(tmp_path)["cf_live"]["status"] == "cancelled"

    # 3. Dead-session reaping when server_inspection.complete is True + runner_pid IS NULL orphans (>5 min vs <5 min)
    #    while preserving live unmanaged sessions (c080_*, motip_*).
    stopped_sessions = []
    monkeypatch.setitem(hub, "_stop_session", lambda s: stopped_sessions.append(s) or True)
    # Even if probe_session_alive returns None (e.g. lock timeout), server_inspection.complete=True reaps vanished >5m zombies!
    monkeypatch.setitem(hub, "probe_session_alive", lambda s, r="": None)
    complete_pool = {
        "threshold": 5.0,
        "limits": {"max_per_account": 5, "max_sessions": 16},
        "total": {"assignments": 2},
        "server_inspection": {"complete": True, "accounts": ["primary_demo", "backup_demo"], "errors": {}},
        "accounts": [
            {"name": "primary_demo", "primary": True, "assignments": 1, "balance": 1500.0, "rate": 3.5},
            {"name": "backup_demo", "primary": False, "assignments": 1, "balance": 1800.0, "rate": 3.5},
        ],
        "sessions": [
            {"name": "c080_iso_vm1_1206", "account": "backup_demo", "hardware": "l4", "endpoint": "ep-c080"},
            {"name": "motip_vm1_1206", "account": "primary_demo", "hardware": "l4", "endpoint": "ep-motip"},
        ],
        "server": [
            {"session": "c080_iso_vm1_1206", "account": "backup_demo", "hardware": "l4", "endpoint": "ep-c080"},
        ],
    }
    monkeypatch.setitem(hub, "fetch_pool_state", lambda *_, **__: complete_pool)
    fresh_now = hub["_now"]()
    with hub["_db"](hub_dir) as db:
        db.execute(
            "INSERT INTO leases (session, account, gpu, idle_lease_sec, created_at, idle_since, last_heartbeat) "
            "VALUES ('dead_a100_lease', 'primary_demo', 'A100', 7200, '2026-12-03 08:00:00', NULL, 9999999999.0)"
        )
        # >5 min runner_pid IS NULL remote orphan on vanished session -> must be reaped!
        db.execute(
            """INSERT INTO jobs (id, name, project, repo_root, script, pack, data_files, pip_packages,
               script_args, out_dir, gpus, strategy, status, session, account, allocated_gpu, runner_pid,
               reattach_pending, last_note, created_at, started_at, remote_dir)
               VALUES ('orph_rem', 'orph_rem', 'p', ?, 's.py', 's.py', '', '', '', ?, 'A100', 'primary-first',
               'running', 'dead_a100_lease', 'primary_demo', 'A100', NULL, 0, 'allocated A100',
               '2026-12-03 08:00:00', '2026-12-03 08:00:05', '/content/dead_a100_lease/jobs/orph_rem')""",
            (str(repo), str(out_dir / "orph_rem")),
        )
        # >5 min cancel_failed sibling on vanished session -> must be reaped to 'cancelled'!
        db.execute(
            """INSERT INTO jobs (id, name, project, repo_root, script, pack, data_files, pip_packages,
               script_args, out_dir, gpus, strategy, status, session, account, allocated_gpu, runner_pid,
               reattach_pending, last_note, created_at, started_at, remote_dir)
               VALUES ('orph_cf', 'orph_cf', 'p', ?, 's.py', 's.py', '', '', '', ?, 'A100', 'primary-first',
               'running', 'dead_a100_lease', 'primary_demo', 'A100', NULL, 1, 'cancel_failed: timeout',
               '2026-12-03 08:00:00', '2026-12-03 08:00:05', '/content/dead_a100_lease/jobs/orph_cf')""",
            (str(repo), str(out_dir / "orph_cf")),
        )
        # >5 min runner_pid IS NULL local orphan -> must be reaped!
        db.execute(
            """INSERT INTO jobs (id, name, project, repo_root, script, pack, data_files, pip_packages,
               script_args, out_dir, gpus, strategy, status, session, account, allocated_gpu, runner_pid,
               reattach_pending, last_note, created_at, started_at)
               VALUES ('orph_loc', 'orph_loc', 'p', ?, 's.py', 's.py', '', '', '', ?, 'LOCAL', 'primary-first',
               'running', 'local_gpu', 'local', 'LOCAL', NULL, 0, 'allocated local GPU',
               '2026-12-03 08:00:00', '2026-12-03 08:00:05')""",
            (str(repo), str(out_dir / "orph_loc")),
        )
        # <5 min fresh runner_pid IS NULL job -> must NOT be reaped prematurely!
        db.execute(
            """INSERT INTO jobs (id, name, project, repo_root, script, pack, data_files, pip_packages,
               script_args, out_dir, gpus, strategy, status, session, account, allocated_gpu, runner_pid,
               reattach_pending, last_note, created_at, started_at, remote_dir)
               VALUES ('young_null', 'young_null', 'p', ?, 's.py', 's.py', '', '', '', ?, 'L4', 'primary-first',
               'running', 'young_sess', 'backup_demo', 'L4', NULL, 0, 'allocated L4',
               ?, ?, '/content/young_sess')""",
            (str(repo), str(out_dir / "young_null"), fresh_now, fresh_now),
        )

    tick_state = hub["dispatch_tick"](hub_dir, spawn_workers=False)
    after_jobs = jobs_by_name(tmp_path)
    assert after_jobs["orph_rem"]["status"] == "failed"
    assert "remote session vanished" in after_jobs["orph_rem"]["last_note"]
    assert hub["_root_error_signature"](after_jobs["orph_rem"]["last_note"]) == ""
    assert after_jobs["orph_cf"]["status"] == "cancelled"
    assert after_jobs["orph_loc"]["status"] == "failed"
    assert after_jobs["young_null"]["status"] == "running"
    assert tick_state["leases"] == []
    # Unmanaged L4 sessions (c080_*, motip_*) are strictly untouched!
    assert "c080_iso_vm1_1206" not in stopped_sessions
    assert "motip_vm1_1206" not in stopped_sessions
    assert {u["session"] for u in tick_state["unmanaged_vms"]} == {"c080_iso_vm1_1206", "motip_vm1_1206"}


def test_compatibility_shims_forward_cli_and_imports(tmp_path, monkeypatch):
    """Regression: skills/research-gate/scripts/{colab_hub,command_center}.py shims delegate cleanly to extras/ops/."""
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")

    # 1. CLI execution via shim: colab_hub.py estimate
    proc_hub = subprocess.run(
        [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(SHIM_SCRIPTS / "colab_hub.py"),
         "--hub-dir", str(tmp_path / "hub"), "estimate", "--gpu", "A100", "--hours", "2", "--json"],
        capture_output=True, text=True, encoding="utf-8", env=env, check=False,
    )
    assert proc_hub.returncode == 0, proc_hub.stderr
    est = json.loads(proc_hub.stdout)
    assert est["gpu"] == "A100" and est["total_cu"] == 17.0

    # 2. CLI execution via shim: command_center.py dashboard render
    vault = tmp_path / "vault"
    out_md = tmp_path / "dash.md"
    proc_cc = subprocess.run(
        [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(SHIM_SCRIPTS / "command_center.py"),
         "--vault", str(vault), "--out", str(out_md), "--today", "2026-12-06"],
        capture_output=True, text=True, encoding="utf-8", env=env, check=False,
    )
    assert proc_cc.returncode == 0, proc_cc.stderr
    assert "更新 2026-12-06" in out_md.read_text(encoding="utf-8")

    # 3. Python import & runpy forwarding resolve real implementation symbols and __file__ in extras/ops/
    hub_ns = runpy.run_path(str(SHIM_SCRIPTS / "colab_hub.py"))
    assert Path(hub_ns["__file__"]).resolve() == (SCRIPTS / "colab_hub.py").resolve()
    assert callable(hub_ns["rank_accounts"]) and callable(hub_ns["main"])

    cc_spec = importlib.util.spec_from_file_location("shim_command_center_test", SHIM_SCRIPTS / "command_center.py")
    cc_mod = importlib.util.module_from_spec(cc_spec)
    cc_spec.loader.exec_module(cc_mod)
    assert Path(cc_mod.__file__).resolve() == (SCRIPTS / "command_center.py").resolve()
    assert cc_mod.PAGE == "00-今日科研指挥台.md" and callable(cc_mod.write_dashboard)

    # 4. Standalone shim copy resolves extras/ops/ through RDS_ROOT env fallback
    standalone_shim = tmp_path / "copied" / "colab_hub.py"
    standalone_shim.parent.mkdir(parents=True)
    standalone_shim.write_bytes((SHIM_SCRIPTS / "colab_hub.py").read_bytes())
    env_rds = dict(env, RDS_ROOT=str(REPO_ROOT))
    proc_env = subprocess.run(
        [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(standalone_shim),
         "--hub-dir", str(tmp_path / "hub2"), "estimate", "--gpu", "L4", "--hours", "1", "--json"],
        capture_output=True, text=True, encoding="utf-8", env=env_rds, check=False,
    )
    assert proc_env.returncode == 0, proc_env.stderr
    assert json.loads(proc_env.stdout)["gpu"] == "L4"


def test_local_gpu_preset_is_configurable_without_hardcoded_personal_gpu(monkeypatch):
    planning_src = (SCRIPTS / "colab_hub_planning.py").read_text(encoding="utf-8")
    assert "rtx5090" not in planning_src.lower()

    fake_pl = SimpleNamespace(GPU_PRESETS={"a100": "A100_PRESET", "l4": "L4_PRESET", "custom_gpu": "CUSTOM_PRESET"})
    fn = hub["_proofline_gpu_for_tier"]

    monkeypatch.delenv("RDS_LOCAL_GPU_PRESET", raising=False)
    monkeypatch.delenv("PROOFLINE_LOCAL_GPU_PRESET", raising=False)
    monkeypatch.setattr(hub["rds_profile"], "profile_str", lambda key, default="": default)
    assert fn(fake_pl, "LOCAL") == "A100_PRESET"

    monkeypatch.setattr(hub["rds_profile"], "profile_str", lambda key, default="": "custom_gpu" if key == "local_gpu_preset" else default)
    assert fn(fake_pl, "LOCAL") == "CUSTOM_PRESET"

    monkeypatch.setenv("RDS_LOCAL_GPU_PRESET", "l4")
    assert fn(fake_pl, "LOCAL") == "L4_PRESET"
    assert fn(fake_pl, "LOCAL", local_preset="custom_gpu") == "CUSTOM_PRESET"


def test_windows_job_object_escape_and_daemon_wake(tmp_path, monkeypatch):
    import sys as _sys
    import time as _time
    if str(SCRIPTS) not in _sys.path:
        _sys.path.insert(0, str(SCRIPTS))
    import colab_hub_board as board

    # 1. wake_daemon wakes sleep_or_wake immediately instead of blocking for tick_sec
    board.wake_daemon(tmp_path)
    t0 = _time.monotonic()
    assert board.sleep_or_wake(tmp_path, 30.0) is True
    assert (_time.monotonic() - t0) < 1.0
    assert not (tmp_path / "wake").exists()

    # 2. When CREATE_BREAKAWAY_FROM_JOB fails (WinError 5 inside a strict JobObject),
    #    _spawn_detached escapes via WMI Win32_Process.Create instead of trapping inside the JobObject.
    wmi_calls = []
    def fail_breakaway(*_a, **_kw):
        raise OSError(5, "Access is denied")

    monkeypatch.setattr(board, "_is_windows", lambda: True)
    monkeypatch.setattr(board.subprocess, "Popen", fail_breakaway)
    monkeypatch.setattr(board, "_trigger_scheduled_daemon", lambda *_a, **_kw: None)
    monkeypatch.setattr(board, "_spawn_via_wmi_hidden", lambda argv: wmi_calls.append(argv) or 424242)

    handle = board._spawn_detached(tmp_path, None, ("_run-job", "job_test1"), script_path=SCRIPTS / "colab_hub.py")
    assert handle.pid == 424242
    assert len(wmi_calls) == 1
    assert "--log-file" in wmi_calls[0] and "_run-job" in wmi_calls[0] and "job_test1" in wmi_calls[0]

    # 3. For daemon on default hub, Task Scheduler wake is attempted before WMI
    sched_calls = []
    monkeypatch.setattr(board, "_trigger_scheduled_daemon", lambda hd, **_kw: sched_calls.append(hd) or 515151)
    dhandle = board._spawn_detached(tmp_path, None, ("daemon",), script_path=SCRIPTS / "colab_hub.py")
    assert dhandle.pid == 515151 and len(sched_calls) == 1


@pytest.mark.skipif(os.name != "nt", reason="Windows JobObject survival proof")
def test_wmi_hidden_spawn_survives_strict_kill_on_job_close_live(tmp_path):
    import ctypes
    import sys as _sys
    import time as _time
    if str(SCRIPTS) not in _sys.path:
        _sys.path.insert(0, str(SCRIPTS))
    import colab_hub_board as board

    marker = tmp_path / "survived.json"
    grandchild = (
        "import ctypes, json, os, pathlib, time\n"
        "time.sleep(0.8)\n"
        "k32=ctypes.windll.kernel32; j=ctypes.c_int(0)\n"
        "k32.IsProcessInJob(k32.GetCurrentProcess(), None, ctypes.byref(j))\n"
        f"pathlib.Path({str(marker)!r}).write_text(json.dumps({{'pid': os.getpid(), 'in_job': j.value}}))\n"
    )
    helper = (
        f"import sys; sys.path.insert(0, {str(SCRIPTS)!r}); import colab_hub_board as b\n"
        f"pid = b._spawn_via_wmi_hidden([b._hidden_python(), '-E', '-s', '-X', 'utf8', '-B', '-c', {grandchild!r}])\n"
        "assert pid and pid > 0, f'wmi failed: {pid}'\n"
    )

    k32 = ctypes.windll.kernel32
    class _IO(ctypes.Structure):
        _fields_ = [(n, ctypes.c_uint64) for n in ("a", "b", "c", "d", "e", "f")]
    class _BASIC(ctypes.Structure):
        _fields_ = [
            ("u1", ctypes.c_int64), ("u2", ctypes.c_int64), ("LimitFlags", ctypes.c_uint32),
            ("s1", ctypes.c_size_t), ("s2", ctypes.c_size_t), ("u3", ctypes.c_uint32),
            ("s3", ctypes.c_size_t), ("u4", ctypes.c_uint32), ("u5", ctypes.c_uint32),
        ]
    class _EXT(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", _BASIC), ("IoInfo", _IO),
                    ("p1", ctypes.c_size_t), ("p2", ctypes.c_size_t), ("p3", ctypes.c_size_t), ("p4", ctypes.c_size_t)]

    k32.CreateJobObjectW.restype = ctypes.c_void_p
    job = k32.CreateJobObjectW(None, None)
    info = _EXT()
    info.BasicLimitInformation.LimitFlags = 0x2000  # KILL_ON_JOB_CLOSE without BREAKAWAY_OK
    assert k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))
    proc = subprocess.Popen([sys.executable, "-E", "-s", "-X", "utf8", "-B", "-c", helper],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    assert k32.AssignProcessToJobObject(job, int(proc._handle))
    out, _ = proc.communicate(timeout=20)
    assert proc.returncode == 0, out
    k32.CloseHandle(job)  # Terminates everything still in JobObject immediately

    for _ in range(40):
        if marker.is_file():
            data = json.loads(marker.read_text(encoding="utf-8"))
            assert data["pid"] > 0 and data["in_job"] == 0
            return
        _time.sleep(0.1)
    raise AssertionError("WMI-spawned process did not survive JobObject close")

