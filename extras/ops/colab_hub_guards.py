"""Pure state-machine & Z3/PyBoolOps guards shared between colab_hub runtime and formal verification."""

from __future__ import annotations

SIGNAL_DETACH_CODES = {129, 130, 143}
POLL_DETACH_CODE = 75
RECOVERY_DETACH_CODE = 76
UNACKED_DETACH_CODES = (*sorted(SIGNAL_DETACH_CODES), POLL_DETACH_CODE, RECOVERY_DETACH_CODE)


class _PyBoolOps:
    """Boolean algebra carrier shared between live runtime guards and Z3 symbolic proofs."""

    @staticmethod
    def and_(*xs):
        return all(xs)

    @staticmethod
    def or_(*xs):
        return any(xs)

    @staticmethod
    def not_(x):
        return not x

    @staticmethod
    def eq(a, b):
        return a == b

    @staticmethod
    def ne(a, b):
        return a != b

    @staticmethod
    def lt(a, b):
        return a < b

    @staticmethod
    def ge(a, b):
        return a >= b


def guard_session_stop_or_retire(*, other_running, force=False, ops=_PyBoolOps):
    """I1 guard: never stop a VM or retire a lease while a co-packed sibling job is running (unless --force)."""
    return ops.or_(ops.not_(other_running), force)


def decide_run_job_session_action(
    *, leased, rc, has_session, is_ephemeral, in_retain_tiers, has_chain_dep, other_running, ops=_PyBoolOps,
    _stop_guard=None,
):
    """Multi-branch post-job session/lease transition shared by _run_job and Z3 verification."""
    stop_fn = _stop_guard if _stop_guard is not None else guard_session_stop_or_retire
    can_stop = stop_fn(other_running=other_running, ops=ops)
    fatal_lease = ops.and_(leased, ops.or_(ops.lt(rc, 0), ops.ge(rc, 125)))
    retire_fatal = ops.and_(fatal_lease, can_stop)
    retire_ephemeral = ops.and_(
        leased,
        ops.not_(retire_fatal),
        is_ephemeral,
        ops.not_(in_retain_tiers),
        can_stop,
        ops.not_(has_chain_dep),
    )
    mark_idle = ops.and_(leased, ops.not_(retire_fatal), ops.not_(retire_ephemeral))
    stop_nonleased = ops.and_(ops.not_(leased), ops.ne(rc, 0), has_session, can_stop)
    return {
        "retire_fatal": retire_fatal,
        "retire_ephemeral": retire_ephemeral,
        "mark_idle": mark_idle,
        "stop_nonleased": stop_nonleased,
    }


def decide_cancel_session_action(
    *, leased, job_was_running, is_local, alive, is_windows, had_watcher_or_reattach, other_running, ops=_PyBoolOps,
    _stop_guard=None,
):
    """Multi-branch cancel session/lease transition shared by _cancel and Z3 verification."""
    stop_fn = _stop_guard if _stop_guard is not None else guard_session_stop_or_retire
    can_stop = stop_fn(other_running=other_running, ops=ops)
    defer_signal = ops.and_(leased, alive, ops.not_(is_windows), can_stop)
    immediate = ops.not_(defer_signal)
    kill_remote_pg = ops.and_(immediate, leased, ops.not_(can_stop), ops.not_(is_local))
    mark_idle = ops.and_(immediate, leased, can_stop, ops.not_(had_watcher_or_reattach))
    retire_lease = ops.and_(immediate, leased, can_stop, had_watcher_or_reattach)
    stop_nonleased = ops.and_(
        immediate,
        ops.not_(leased),
        job_was_running,
        ops.not_(is_local),
        can_stop,
        ops.or_(ops.not_(alive), is_windows),
    )
    return {
        "defer_signal": defer_signal,
        "kill_remote_pg": kill_remote_pg,
        "mark_idle": mark_idle,
        "retire_lease": retire_lease,
        "stop_nonleased": stop_nonleased,
    }


def is_unacked_detach_rc(rc, *, ops=_PyBoolOps):
    """I2 classifier: watcher exit codes whose remote worker/artifacts are still unacknowledged."""
    return ops.or_(*(ops.eq(rc, code) for code in UNACKED_DETACH_CODES))


def guard_reconcile_preserves_remote(
    *, is_status_query, pid_alive, is_local, has_session, cancel_requested, probe_is_true, probe_is_none, ops=_PyBoolOps
):
    """I2 guard: status queries, live watchers, and True/None remote probes preserve running state & artifacts."""
    return ops.or_(
        is_status_query,
        pid_alive,
        ops.and_(
            ops.not_(is_local),
            has_session,
            ops.not_(cancel_requested),
            ops.or_(probe_is_true, probe_is_none),
        ),
    )


def guard_watcher_cas(
    *, status_is_running, current_pid_is_null, current_pid_eq_actor, is_initial_claim=False, ops=_PyBoolOps
):
    """I3 guard: initial claim accepts NULL or self; post-claim writes require strict non-NULL self ownership."""
    pid_ok = (
        ops.or_(current_pid_is_null, current_pid_eq_actor)
        if is_initial_claim
        else ops.and_(ops.not_(current_pid_is_null), current_pid_eq_actor)
    )
    return ops.and_(status_is_running, pid_ok)


def make_bound_guards(hub_globals: dict) -> dict[str, object]:
    """Return per-instance decision wrappers bound to hub_globals (safe across repeated runpy loads)."""
    def _decide_run_job(*, leased, rc, has_session, is_ephemeral, in_retain_tiers, has_chain_dep, other_running, ops=_PyBoolOps):
        return decide_run_job_session_action(
            leased=leased, rc=rc, has_session=has_session, is_ephemeral=is_ephemeral,
            in_retain_tiers=in_retain_tiers, has_chain_dep=has_chain_dep, other_running=other_running,
            ops=ops, _stop_guard=hub_globals.get("guard_session_stop_or_retire", guard_session_stop_or_retire),
        )

    def _decide_cancel(*, leased, job_was_running, is_local, alive, is_windows, had_watcher_or_reattach, other_running, ops=_PyBoolOps):
        return decide_cancel_session_action(
            leased=leased, job_was_running=job_was_running, is_local=is_local, alive=alive,
            is_windows=is_windows, had_watcher_or_reattach=had_watcher_or_reattach,
            other_running=other_running, ops=ops,
            _stop_guard=hub_globals.get("guard_session_stop_or_retire", guard_session_stop_or_retire),
        )

    return {
        "decide_run_job_session_action": _decide_run_job,
        "decide_cancel_session_action": _decide_cancel,
    }
