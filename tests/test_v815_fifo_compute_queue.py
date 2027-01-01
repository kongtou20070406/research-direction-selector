#!/usr/bin/env python3
"""v8.15.0 dual positive + concurrency + negative mutation tests for:
1. Kernel-atomic mutex preventing concurrent double-booking of 1 GPU across racing threads.
2. Fail-fast `IMPOSSIBLE_HARDWARE_CAP` rejection BEFORE enqueueing impossible VRAM jobs.
3. Thundering-herd-proof FIFO wait queue promotion + dead-PID zombie head eviction.
4. Read-only `colab_hub` SQLite `LOCAL` job cross-check preventing collision with daemon jobs.
"""
from __future__ import annotations

import json
import sqlite3
import sys
import threading
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
for sub in (REPO_ROOT, REPO_ROOT / "scripts"):
    if str(sub) not in sys.path:
        sys.path.insert(0, str(sub))

import rds_cli  # noqa: E402
from rds.compute import fleet as cf  # noqa: E402  # noqa: E402


def _single_gpu_fleet(*, busy: bool = False, total_gb: float = 24.0, dedicated: bool = True) -> list[dict]:
    return [
        {
            "name": "local" if not dedicated else "gpu-node",
            "transport": "local" if not dedicated else "ssh",
            "dedicated": dedicated,
            "reachable": True,
            "cpu_logical": 16,
            "ram_total_gb": 64.0,
            "ram_avail_gb": 48.0,
            "guard": {"min_free_vram_gb": 6.0, "vram_fraction": 0.5} if not dedicated else None,
            "gpus": [
                {
                    "index": 0,
                    "name": "NVIDIA RTX 4090",
                    "total_vram_gb": total_gb,
                    "used_vram_gb": 18.0 if busy else 0.4,
                    "free_vram_gb": (total_gb - 18.0) if busy else (total_gb - 0.4),
                    "util_pct": 80.0 if busy else 1.0,
                    "perf": cf.estimate_gpu_perf("RTX 4090"),
                    "active_apps": [{"pid": 4242, "used_vram_gb": 18.0}] if busy else [],
                }
            ],
        }
    ]


def test_concurrent_race_mutex_allows_strictly_one_winner(tmp_path: Path) -> None:
    lease_file = tmp_path / "compute_leases.json"
    fleet = _single_gpu_fleet(busy=False, total_gb=24.0, dedicated=True)
    barrier = threading.Barrier(2)
    results: list[dict] = []

    def racer(owner: str) -> None:
        barrier.wait()
        res = cf.preflight_compute(
            min_vram_gb=10.0, gpus_needed=1, task=f"job-{owner}", owner=owner,
            reserve=True, lease_path=lease_file, fleet_override=fleet,
        )
        results.append(res)

    t1 = threading.Thread(target=racer, args=("agent-A",))
    t2 = threading.Thread(target=racer, args=("agent-B",))
    t1.start()
    t2.start()
    t1.join(timeout=5)
    t2.join(timeout=5)
    assert len(results) == 2
    winners = [r for r in results if r["ok"]]
    losers = [r for r in results if not r["ok"]]
    assert len(winners) == 1 and len(losers) == 1
    assert len(cf.load_leases(lease_path=lease_file)) == 1


def test_impossible_vram_rejected_before_enqueue(tmp_path: Path) -> None:
    lease_file = tmp_path / "compute_leases.json"
    queue_file = tmp_path / "compute_queue.json"
    # Local 24 GB GPU with 0.50 everyday-use guardrail -> max usable is 12 GB; asking for 20 GB is impossible!
    res = cf.wait_for_compute(
        min_vram_gb=20.0, gpus_needed=1, host="local", task="oom_job", owner="agent-oom",
        wait_timeout_min=1.0, poll_sec=0.05, settle_sec=0.0,
        lease_path=lease_file, queue_path=queue_file,
        fleet_fn=lambda: _single_gpu_fleet(busy=False, total_gb=24.0, dedicated=False),
    )
    assert res["ok"] is False
    assert res["error_code"] == "IMPOSSIBLE_HARDWARE_CAP"
    assert cf.load_queue(queue_path=queue_file) == []  # zero queue pollution!


def test_fifo_fair_promotion_and_dead_pid_eviction(tmp_path: Path) -> None:
    lease_file = tmp_path / "compute_leases.json"
    queue_file = tmp_path / "compute_queue.json"
    now = time.time()

    # 1. Dead zombie waiter at position 0 is auto-evicted so live waiters are never starved
    queue_file.write_text(
        json.dumps([
            {
                "ticket_id": "q-dead", "owner": "dead-agent", "task": "zombie", "host": "gpu-node",
                "gpus": 1, "min_vram_gb": 8.0, "min_ram_gb": 0.0, "pid": 99999999,
                "enqueued_ts": now - 5.0, "heartbeat_ts": now - 1.0, "deadline_ts": now + 300.0,
            }
        ]),
        encoding="utf-8",
    )
    assert cf.load_queue(queue_path=queue_file) == []

    # 2. FIFO order: pre-hold GPU via holder, enqueue waiter-1 then waiter-2, release holder -> waiter-1 MUST win first!
    fleet = _single_gpu_fleet(busy=False, total_gb=24.0, dedicated=True)
    hold = cf.preflight_compute(min_vram_gb=8.0, owner="holder", reserve=True, lease_path=lease_file, fleet_override=fleet)
    assert hold["ok"] is True

    order: list[str] = []
    w1_res: dict = {}
    w2_res: dict = {}

    def run_waiter(name: str, box: dict) -> None:
        r = cf.wait_for_compute(
            min_vram_gb=8.0, owner=name, task=name,
            wait_timeout_min=0.1, poll_sec=0.03, settle_sec=0.0,
            lease_path=lease_file, queue_path=queue_file, fleet_fn=lambda: fleet,
        )
        box.update(r)
        if r["ok"]:
            order.append(name)
            time.sleep(0.08)
            cf.release_slot(r["lease_ids"][0], lease_path=lease_file)

    t1 = threading.Thread(target=run_waiter, args=("waiter-1", w1_res))
    t1.start()
    time.sleep(0.08)  # ensure waiter-1 is ahead in FIFO queue
    t2 = threading.Thread(target=run_waiter, args=("waiter-2", w2_res))
    t2.start()
    time.sleep(0.08)
    cf.release_slot(hold["lease_ids"][0], lease_path=lease_file)
    t1.join(timeout=5)
    t2.join(timeout=5)

    assert w1_res.get("ok") is True and w2_res.get("ok") is True
    assert order == ["waiter-1", "waiter-2"]


def test_colab_hub_local_crosscheck_and_queue_cli_help(tmp_path: Path) -> None:
    hub_dir = tmp_path / "colab_hub"
    hub_dir.mkdir()
    con = sqlite3.connect(str(hub_dir / "hub.db"))
    con.execute("CREATE TABLE jobs (id TEXT, name TEXT, allocated_gpu TEXT, status TEXT)")
    con.execute("INSERT INTO jobs VALUES ('j9', 'proj_a_local_run', 'LOCAL', 'running')")
    con.commit()
    con.close()

    # Even if nvidia-smi momentarily reports idle, active colab_hub LOCAL job blocks local:gpu0!
    fleet = _single_gpu_fleet(busy=False, total_gb=24.0, dedicated=False)
    pre = cf.preflight_compute(
        min_vram_gb=8.0, host="local", owner="agent-x",
        lease_path=tmp_path / "leases.json", fleet_override=fleet, colab_hub_home=hub_dir,
    )
    assert pre["ok"] is False
    assert any("colab_hub LOCAL job" in c for c in pre["conflicts"])

    try:
        rc = rds_cli.main(["resources", "queue", "--help"])
    except SystemExit as exc:
        rc = exc.code
    assert rc == 0
