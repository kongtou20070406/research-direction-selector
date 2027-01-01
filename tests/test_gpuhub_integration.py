"""Positive & negative unit tests for generic GPU Hub (`gpuctl`) RDS compute fleet integration."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
SCRIPTS = str(ROOT / "scripts")
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

from rds.compute import fleet as cf  # noqa: E402  # noqa: E402
from rds.compute import fleet as rds_gpuhub  # noqa: E402  # noqa: E402


def test_gpuhub_discovery_probe_and_fleet_preflight(tmp_path):
    # 1. Project-local `.gpuhub/bin/gpuctl(.exe)` auto-discovery
    exe = "gpuctl.exe" if sys.platform.startswith("win") else "gpuctl"
    fake_bin = tmp_path / ".gpuhub" / "bin" / exe
    fake_bin.parent.mkdir(parents=True)
    fake_bin.write_text("stub", encoding="utf-8")
    found = rds_gpuhub.find_gpuctl(project_root=tmp_path, profile={})
    assert found == str(fake_bin)

    # 2. Negative: unauthenticated exit 3 produces clear login guidance without crashing
    def unauth_runner(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 3, '{"error":{"code":"not_configured"}}', "")

    st_unauth = rds_gpuhub.probe_gpuhub(
        project_root=tmp_path,
        profile={"gpuhub": {"url": "https://portal.example.org", "bin": str(fake_bin)}},
        runner=unauth_runner,
    )
    assert st_unauth["installed"] is True and st_unauth["authenticated"] is False
    assert "login --url https://portal.example.org" in st_unauth["error"]

    # 3. Positive: authenticated probe normalizes A6000 (open) & A100 (window_closed) into fleet hosts
    def ok_runner(cmd, **kw):
        sub = cmd[1]
        if sub == "whoami":
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"user": "alice", "portal_url": "https://portal.example.org"}), "")
        if sub == "gpus":
            return subprocess.CompletedProcess(
                cmd,
                0,
                json.dumps({
                    "classes": [
                        {"class": "a6000", "vram_gb": 48, "total": 4, "free": 2, "busy": 2, "queued": 0, "max_gpus_per_job": 4, "window_closed": False},
                        {"class": "a100", "vram_gb": 80, "total": 8, "free": 0, "busy": 0, "queued": 3, "max_gpus_per_job": 4, "window_closed": True},
                    ]
                }),
                "",
            )
        return subprocess.CompletedProcess(cmd, 0, "[]", "")

    gh_hosts = rds_gpuhub.probe_gpuhub_as_fleet_hosts(
        project_root=tmp_path,
        profile={"gpuhub": {"url": "https://portal.example.org", "bin": str(fake_bin)}},
        runner=ok_runner,
    )
    assert len(gh_hosts) == 2
    a6 = next(h for h in gh_hosts if h["name"] == "gpuhub:a6000")
    a1 = next(h for h in gh_hosts if h["name"] == "gpuhub:a100")
    assert a6["window_open"] is True and len(a6["gpus"]) == 2
    assert a1["window_open"] is False and a1["error"] == "window_closed"

    # 4. Preflight selects gpuhub:a6000 for >=40GB VRAM when local GPU is too small and skips closed A100 window
    local_small = {
        "name": "local",
        "transport": "local",
        "dedicated": False,
        "reachable": True,
        "cpu_logical": 16,
        "ram_total_gb": 64.0,
        "ram_avail_gb": 48.0,
        "load_1m": 1.0,
        "gpus": [{"index": 0, "name": "RTX 5090", "total_vram_gb": 31.8, "used_vram_gb": 0.5, "free_vram_gb": 31.3, "util_pct": 1.0, "active_apps": []}],
    }
    res = cf.preflight_compute(
        min_vram_gb=40.0,
        gpus_needed=2,
        host="auto",
        reserve=True,
        fleet_override=[local_small, *gh_hosts],
        lease_path=tmp_path / "leases.json",
    )
    assert res["ok"] is True
    assert res["host"] == "gpuhub:a6000" and res["transport"] == "gpuhub"
    assert res["lease_ids"] == []  # central gpuhub scheduler owns queueing; no bogus local lease written
    assert "--class a6000" in res["gpuhub"]["dispatch_hint"]
    assert any("window_closed" in c for c in res["conflicts_avoided"])
