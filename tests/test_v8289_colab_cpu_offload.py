"""Tests for v8.28.9 Colab CPU / CPU_HIGHMEM runtime tiers, single reusable CPU lease & opt-in cpu_offload routing."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from extras.ops.colab import cli as _colab_cli  # noqa: E402
from extras.ops.colab import jobs as _colab_jobs  # noqa: E402
from extras.ops.colab import plan as plan  # noqa: E402
from extras.ops.colab import state as _colab_state  # noqa: E402
from rds.compute import fleet  # noqa: E402
from rds.compute import hardware as res_mod  # noqa: E402


def test_build_colab_alloc_args_and_tier_isolation() -> None:
    # CPU never passes --gpu and never leaves dangling `--`
    args_cpu = plan.build_colab_alloc_args("s1", "acctA", "CPU")
    assert "--gpu" not in args_cpu and "--" not in args_cpu and "--high-mem" not in args_cpu
    args_cpu_hm = plan.build_colab_alloc_args("s1", "acctA", "CPU", high_mem=True)
    assert "--gpu" not in args_cpu_hm and args_cpu_hm[-2:] == ["--", "--high-mem"]
    args_hm = plan.build_colab_alloc_args("s1", "acctA", "CPU_HIGHMEM")
    assert "--gpu" not in args_hm and args_hm[-2:] == ["--", "--high-mem"]
    args_l4 = plan.build_colab_alloc_args("s1", "acctA", "L4")
    assert args_l4[-3:] == ["--", "--gpu", "L4"]
    args_a100_hm = plan.build_colab_alloc_args("s1", "acctA", "A100", high_mem=True)
    assert args_a100_hm[-4:] == ["--", "--gpu", "A100", "--high-mem"]

    # Strict CPU vs GPU isolation in lease_tier_admits
    assert plan.lease_tier_admits("CPU_HIGHMEM", ["CPU_HIGHMEM"]) is True
    assert plan.lease_tier_admits("CPU_HIGHMEM", ["CPU"]) is True
    assert plan.lease_tier_admits("CPU", ["CPU"]) is True
    assert plan.lease_tier_admits("CPU", ["CPU_HIGHMEM"]) is False
    assert plan.lease_tier_admits("CPU_HIGHMEM", ["L4", "T4"]) is False
    assert plan.lease_tier_admits("CPU", ["L4"]) is False
    assert plan.lease_tier_admits("H100", ["CPU_HIGHMEM", "CPU"]) is False
    assert plan.lease_tier_admits("A100", ["CPU"]) is False

    # Packing rules on CPU tiers (never raises KeyError on GPU_LIMITS)
    assert plan.evaluate_lease_packing("CPU", [], {"vram_gb": 1.0})[0] is True
    assert plan.evaluate_lease_packing("CPU", [{"vram_gb": 1.0}], {"vram_gb": 1.0})[0] is False
    assert plan.evaluate_lease_packing("CPU_HIGHMEM", [{"vram_gb": 1.0}], {"vram_gb": 1.0})[0] is True
    assert plan.evaluate_lease_packing("CPU_HIGHMEM", [{"vram_gb": 1.0}, {"vram_gb": 1.0}], {"vram_gb": 1.0})[0] is False
    assert plan.evaluate_lease_packing("CPU_HIGHMEM", [{"vram_gb": 1.0, "exclusive": True}], {"vram_gb": 1.0})[0] is False


def test_colab_hub_cpu_submit_reuse_single_lease_and_estimate(tmp_path: Path, monkeypatch, capsys) -> None:
    hub_dir = tmp_path / "hub"
    repo = tmp_path / "repo"
    repo.mkdir()
    script = repo / "cpu_job.py"
    script.write_text("print('ok')\n", encoding="utf-8")

    # --cpu + explicit GPU tiers rejected (including default GPU strings on both submit and warm)
    for bad_gpus in ("L4", "L4,T4"):
        with pytest.raises(ValueError, match="cannot combine --cpu"):
            _colab_cli._submit(
                _colab_cli._parser().parse_args([
                    "submit", "--repo-root", str(repo), "--script", "cpu_job.py",
                    "--out-dir", str(tmp_path / "o_bad"), "--cpu", "--gpus", bad_gpus, "--no-smoke", "--no-dispatch", "--no-daemon",
                ]),
                hub_dir, None,
            )
    with pytest.raises(ValueError, match="cannot combine --cpu"):
        _colab_cli._warm(
            _colab_cli._parser().parse_args(["warm", "--cpu", "--gpus", "H100,A100,G4", "--no-daemon"]),
            hub_dir, None,
        )

    # Mock pool, proxy, alloc, and session probes
    alloc_cmds: list[str] = []
    gpu_probe_called = False

    def fake_pool_cmd(cmd: str, timeout: int = 120):
        alloc_cmds.append(cmd)
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="allocated\n", stderr="")

    def fake_gpu_probe(_session: str):
        nonlocal gpu_probe_called
        gpu_probe_called = True
        return None

    fake_pool = {
        "threshold": 5.0,
        "limits": {"max_sessions": 16, "max_per_account": 5},
        "accounts": [{"name": "acct1", "primary": True, "balance": 100.0, "assignments": 0, "pool_sessions": 0}],
        "sessions": {},
        "_complete": True,
    }
    monkeypatch.setattr(_colab_state, "_pool_command", fake_pool_cmd)
    monkeypatch.setattr(_colab_state, "fetch_pool_state", lambda *_a, **_kw: fake_pool)
    monkeypatch.setattr(_colab_state, "probe_remote_gpu", fake_gpu_probe)
    monkeypatch.setattr(_colab_state, "probe_session_alive", lambda _s: True)
    monkeypatch.setattr(_colab_state.colab_runtime, "check_colab_proxy_health", lambda: {"ok": True})
    monkeypatch.setenv("COLAB_HUB_MAX_CPU_LEASES", "1")
    monkeypatch.setenv("RDS_COMPUTE_LEASE_FILE", str(tmp_path / "_leases.json"))

    # Submit 3 CPU jobs via --cpu shorthand
    for i in range(1, 4):
        rc = _colab_cli.main([
            "--hub-dir", str(hub_dir), "submit", "--repo-root", str(repo), "--script", "cpu_job.py",
            "--out-dir", str(tmp_path / f"out_{i}"), "--name", f"cpu_{i}",
            "--cpu", "--no-smoke", "--no-dispatch", "--no-daemon",
        ])
        assert rc == 0
        _ = capsys.readouterr()

    # Single dispatch tick: Job 1 allocates 1 CPU_HIGHMEM VM (no --gpu), Job 2 reuses it (2/2 cap), Job 3 waits instead of spawning VM #2!
    state = _colab_state.dispatch_tick(hub_dir, vault=None, spawn_workers=False)
    assert len(alloc_cmds) == 1, alloc_cmds
    assert "--gpu" not in alloc_cmds[0] and "--high-mem" in alloc_cmds[0], alloc_cmds[0]
    assert gpu_probe_called is False  # CPU lease MUST NOT run nvidia-smi GPU probe!

    by_name = {j["name"]: j for j in state["jobs"]}
    assert by_name["cpu_1"]["status"] == "running" and by_name["cpu_1"]["allocated_gpu"] == "CPU_HIGHMEM"
    assert by_name["cpu_2"]["status"] == "running" and by_name["cpu_2"]["session"] == by_name["cpu_1"]["session"]
    assert by_name["cpu_3"]["status"] == "queued"
    assert "reusable CPU lease" in (by_name["cpu_3"]["last_note"] or "")

    # P1-2 regression: named session CPU job also respects COLAB_HUB_MAX_CPU_LEASES=1 (cannot spawn a 2nd CPU VM)
    with _colab_state._db(hub_dir) as db:
        db.execute("UPDATE jobs SET session='custom_cpu_sess' WHERE name='cpu_3'")
        db.commit()
    state2 = _colab_state.dispatch_tick(hub_dir, vault=None, spawn_workers=False)
    assert len(alloc_cmds) == 1
    by_name2 = {j["name"]: j for j in state2["jobs"]}
    assert by_name2["cpu_3"]["status"] == "queued"

    # P1-1 regression: warm --cpu with no --gpus allocates CPU_HIGHMEM (never --gpu H100)
    warm_hub = tmp_path / "warm_hub"
    rc_w = _colab_cli.main(["--hub-dir", str(warm_hub), "warm", "--cpu", "--no-daemon", "--json"])
    warm_out = json.loads(capsys.readouterr().out)
    assert rc_w == 0 and warm_out["gpu"] == "CPU_HIGHMEM"
    assert "--gpu" not in alloc_cmds[-1] and "--high-mem" in alloc_cmds[-1]

    # Runner args for CPU_HIGHMEM include --high-mem and colab_runner.sh supports CPU tiers cleanly
    rargs = _colab_jobs._build_colab_runner_args(
        by_name["cpu_1"], reattach=False, leased=True, remote_dir="/content/r", handoff_dir="",
        train_out_remote="", cleanup_handoff="", parent_dep=None, same_session_dep=False,
    )
    assert "--high-mem" in rargs and "CPU_HIGHMEM" in rargs

    # Cost estimate for CPU_HIGHMEM & CPU
    rc_est = _colab_cli.main(["--hub-dir", str(hub_dir), "estimate", "--gpu", "CPU_HIGHMEM", "--hours", "2", "--json"])
    est = json.loads(capsys.readouterr().out)
    assert rc_est == 0 and est["cu_per_hour"] == 0.5 and est["total_cu"] == 1.0


def test_colab_runner_sh_supports_cpu_without_gpu_flag() -> None:
    sh = (ROOT / "extras" / "ops" / "colab_runner.sh").read_text(encoding="utf-8")
    assert 'if [[ "$tier" == "CPU_HIGHMEM" ]]; then' in sh
    assert 'elif [[ "$tier" == "CPU" ]]; then' in sh
    assert "CPU_HIGHMEM) tiers=(CPU_HIGHMEM CPU) ;;" in sh
    assert "H100|A100|G4|L4|T4|CPU_HIGHMEM|CPU)" in sh


def test_rds_resources_and_preflight_opt_in_cpu_offload(monkeypatch) -> None:
    # Default profile (no cpu_offload) stays strictly local
    g_def = res_mod.resolve_active_guard({}, include_storage=False)
    assert g_def["guard"]["cpu_offload"] == "local"
    assert g_def["guard"]["cpu_offload_hint"] == ""
    assert "Heavy CPU" not in res_mod.format_guard_summary(g_def["resources"], g_def["guard"])

    # Opt-in colab_cpu_highmem profile exposes hint and summary
    prof = {"local_resource_guard": {"cpu_offload": "colab_cpu_highmem", "cpu_offload_min_sec": 120}}
    g_opt = res_mod.resolve_active_guard(prof, include_storage=False)
    assert g_opt["guard"]["cpu_offload"] == "colab_cpu_highmem"
    assert "CPU_HIGHMEM,CPU" in g_opt["guard"]["cpu_offload_hint"]
    assert "Heavy CPU (>120s) -> colab_cpu_highmem" in res_mod.format_guard_summary(g_opt["resources"], g_opt["guard"])

    # preflight_compute(gpus_needed=0) attaches advisory cpu_offload ONLY when opted in
    fake_local = [{
        "name": "local", "transport": "local", "dedicated": False, "reachable": True,
        "cpu_logical": 16, "load_1m": 1.0, "ram_total_gb": 64.0, "ram_avail_gb": 48.0, "gpus": [],
    }]
    monkeypatch.setattr(fleet, "probe_fleet", lambda **_kw: fake_local)
    monkeypatch.setattr(fleet, "load_leases", lambda **_kw: [])
    r_local = fleet.preflight_compute(gpus_needed=0, host="local", profile={})
    assert r_local["ok"] is True and "cpu_offload" not in r_local

    r_off = fleet.preflight_compute(gpus_needed=0, host="local", profile=prof)
    assert r_off["ok"] is True and r_off["cpu_offload"]["target"] == "colab_cpu_highmem"
    assert "rds colab submit --gpus CPU_HIGHMEM,CPU" in r_off["cpu_offload"]["dispatch_hint"]
