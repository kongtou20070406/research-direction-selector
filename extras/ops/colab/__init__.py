"""Colab Hub & direct HTTPS runtime package facade."""

from __future__ import annotations

from . import cli, jobs, plan, runtime, state
from .cli import main, print_status, render_board
from .plan import (
    PROOFLINE_FIELDS,
    build_colab_alloc_args,
    build_workload_profile,
    evaluate_lease_packing,
    evaluate_local_admission,
    lease_tier_admits,
    rank_accounts,
)
from .runtime import download_file, ping_session, resolve_session_endpoint, upload_file
from .state import dispatch_tick, read_hub_snapshot

__all__ = [
    "cli", "jobs", "plan", "runtime", "state",
    "main", "print_status", "render_board",
    "dispatch_tick", "read_hub_snapshot",
    "PROOFLINE_FIELDS", "build_colab_alloc_args", "build_workload_profile",
    "evaluate_lease_packing", "evaluate_local_admission", "lease_tier_admits", "rank_accounts",
    "ping_session", "upload_file", "download_file", "resolve_session_endpoint",
]
