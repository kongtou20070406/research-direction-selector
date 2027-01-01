"""Thin CLI and compatibility facade delegating to `extras.ops.colab`."""

from __future__ import annotations

from pathlib import Path
import sys

sys.dont_write_bytecode = True

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from extras.ops.colab import cli as _cli, jobs as _jobs, plan as _plan, runtime as colab_runtime, state as _state  # noqa: E402, F401
from extras.ops.colab.cli import (  # noqa: E402, F401
    _attach_impl, _install_daemon, _parser, _submit, _warm, main, print_status, render_board, wake_daemon,
)
from extras.ops.colab.jobs import (  # noqa: E402, F401
    _cancel, _daemon, _daemon_alive, _exec_local_process, _finalize_remote_watcher,
    _release, _run_job, _status, _write_job_provenance,
)
from extras.ops.colab.plan import (  # noqa: E402, F401
    CU_RATES, PROOFLINE_FIELDS, _load_proofline, active_cooldowns, build_colab_alloc_args,
    build_workload_profile, clear_gpu_cooldown, evaluate_lease_packing, evaluate_local_admission,
    is_gpu_cooled_down, lease_tier_admits, parse_depends_on, rank_accounts, record_gpu_failure,
)
from extras.ops.colab.state import (  # noqa: E402, F401
    CANCEL_REQUESTED, GPUS, HUB_ERRORS, LOCAL_ACCOUNT, LOCAL_SESSION, RETIRING_LEASE,
    _PyBoolOps, _activate, _allocate, _db, _find_lease, _finish, _lock, _maintain_leases,
    _reconcile, _retire_lease, _stop_session, _try_local_allocation,
    decide_cancel_session_action, decide_run_job_session_action, dispatch_tick,
    fetch_pool_state, guard_reconcile_preserves_remote, guard_session_stop_or_retire,
    guard_watcher_cas, is_unacked_detach_rc, make_bound_guards,
    probe_local_gpu, probe_remote_gpu, probe_session_alive, read_hub_snapshot,
)

if __name__ == "__main__":
    raise SystemExit(main())
