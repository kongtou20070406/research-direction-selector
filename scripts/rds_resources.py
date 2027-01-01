#!/usr/bin/env python3
"""Tier-1 compatibility shim for `rds resources` (delegates to `rds.compute.{hardware,fleet}`)."""

from __future__ import annotations

import sys
from pathlib import Path

sys.dont_write_bytecode = True

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from rds.compute.fleet import main  # noqa: E402
from rds.compute.hardware import (  # noqa: E402, F401
    compute_resource_guard,
    format_guard_summary,
    get_local_gpu_pause,
    probe_disk_read,
    probe_machine_resources,
    probe_matmul_tflops,
    resolve_active_guard,
    set_local_gpu_pause,
    stage_timer,
    summarize_stage_timings,
)

if __name__ == "__main__":
    raise SystemExit(main())
