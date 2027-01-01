"""Isolate pytest runs from the user's host RDS_PROFILE, real vault, and slow WMI probes."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

_ROOT_DIR = str(Path(__file__).resolve().parents[1])
if _ROOT_DIR not in sys.path:
    sys.path.insert(0, _ROOT_DIR)

from rds.compute import hardware as _rds_hardware  # noqa: E402
from rds.kernel import fs as _rds_fs  # noqa: E402

_ORIG_SCAN_AGENT_SCRATCH = _rds_fs.scan_agent_scratch


@pytest.fixture(autouse=True)
def _isolate_host_rds_profile(monkeypatch):
    monkeypatch.delenv("RDS_PROFILE", raising=False)


@pytest.fixture(autouse=True)
def _stub_slow_host_probes(request, monkeypatch):
    nodeid = request.node.nodeid.lower()
    if any(tok in nodeid for tok in ("test_rds_resources", "rds_resources", "probe_host")):
        return

    def _fast_machine_resources():
        os_name = "windows" if os.name == "nt" else ("macos" if sys.platform == "darwin" else "linux")
        return {
            "os": os_name,
            "arch": "x86_64",
            "cpu_logical": max(4, int(os.cpu_count() or 8)),
            "ram_total_gb": 32.0,
            "ram_avail_gb": 16.0,
            "gpu": {"vendor": "none", "backend": "cpu", "name": "none", "vram_gb": 0.0, "count": 0},
        }

    def _fast_storage_volumes():
        mnt = "C:/" if os.name == "nt" else "/"
        return [{"mount": mnt, "media": "SSD", "bus": "NVMe", "total_gb": 500.0, "free_gb": 200.0, "is_system": True}]

    def _fast_scan_scratch(*, brain_root=None, heavy_mb: float = 50.0):
        if brain_root is not None:
            return _ORIG_SCAN_AGENT_SCRATCH(brain_root=brain_root, heavy_mb=heavy_mb)
        return {"root": "", "total_gb": 0.0, "heavy_files": 0, "top_dirs": []}

    monkeypatch.setattr(_rds_hardware, "probe_machine_resources", _fast_machine_resources)
    monkeypatch.setattr(_rds_fs, "probe_storage_volumes", _fast_storage_volumes)
    monkeypatch.setattr(_rds_fs, "scan_agent_scratch", _fast_scan_scratch)
