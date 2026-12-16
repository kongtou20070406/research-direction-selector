"""Pure four-state epistemic calibration, run_spec metadata inheritance, and staged-DAG helpers."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Callable

sys.dont_write_bytecode = True

VALID_EVAL_STAGES = ("", "mechanism_isolation", "system_integration")


def is_truthy_flag(val: object) -> bool:
    """Interpret booleans, numbers, and string flags safely without treating 'false'/'0' as True."""
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return val != 0
    if isinstance(val, str):
        return val.strip().lower() not in ("", "0", "false", "no", "none", "null")
    return bool(val)


def normalize_eval_stage(stage: str | None) -> str:
    """Validate and normalize an optional evaluation stage."""
    eff = str(stage or "").strip().lower()
    if eff not in VALID_EVAL_STAGES:
        raise ValueError(f"invalid stage {stage!r}; expected one of {VALID_EVAL_STAGES}")
    return eff


def has_degraded_marker(obj: dict) -> bool:
    """Return True if a proposition or spec declares a degraded fallback."""
    return is_truthy_flag(obj.get("degraded_fallback")) or bool(str(obj.get("degraded_from") or "").strip())


def is_isolation_only_parent(parent_prop: dict, child_props: list[dict]) -> bool:
    """Block auto-promotion of a non-isolation parent when all confirmed children are mechanism_isolation."""
    par_stage = str((parent_prop or {}).get("stage") or "").strip().lower()
    if par_stage == "mechanism_isolation" or not child_props:
        return False
    ch_stages = {str((c or {}).get("stage") or "").strip().lower() for c in child_props}
    return ch_stages == {"mechanism_isolation"}


def resolve_spec_metadata(
    run_spec: Path | str | dict | None,
    *,
    verify_fn: Callable[[Path], dict],
    degraded_fallback: bool,
    degraded_from: str,
    stage: str,
) -> tuple[bool, dict]:
    """Verify optional sealed run_spec and inherit degradation (logical OR) and stage (conflict-checked)."""
    spec_payload: dict = {}
    if run_spec is not None:
        if isinstance(run_spec, (Path, str)):
            ver = verify_fn(Path(run_spec))
            if not ver.get("ok"):
                return False, {"errors": list(ver.get("errors") or ["run_spec verification failed"])}
            raw_p = ver.get("payload")
            spec_payload = raw_p if isinstance(raw_p, dict) else {}
        elif isinstance(run_spec, dict):
            if "ok" in run_spec:
                if run_spec.get("ok") is not True:
                    errs = run_spec.get("errors")
                    err_list = (
                        [str(e) for e in errs if str(e).strip()]
                        if isinstance(errs, list) and errs
                        else ["run_spec verification failed (ok is not True)"]
                    )
                    return False, {"errors": err_list}
                raw_p = run_spec.get("payload")
                if not isinstance(raw_p, dict):
                    return False, {"errors": ["run_spec verification envelope missing dict `payload`"]}
                spec_payload = raw_p
            elif (
                "payload" in run_spec
                and "schema" not in run_spec
                and "degraded_from" not in run_spec
                and "stage" not in run_spec
            ):
                raw_p = run_spec.get("payload")
                if not isinstance(raw_p, dict):
                    return False, {"errors": ["run_spec envelope has non-dict `payload`"]}
                spec_payload = raw_p
            else:
                spec_payload = run_spec
        else:
            raise ValueError("run_spec must be a Path, dict, or None")

    rt_stage = normalize_eval_stage(stage)
    spec_stage = normalize_eval_stage(spec_payload.get("stage"))
    if rt_stage and spec_stage and rt_stage != spec_stage:
        raise ValueError(f"contradicting stage: runtime {rt_stage!r} != sealed run_spec {spec_stage!r}")
    eff_stage = rt_stage or spec_stage

    spec_deg_from = str(spec_payload.get("degraded_from") or "").strip()
    spec_deg_flag = is_truthy_flag(spec_payload.get("degraded_fallback"))
    rt_deg_from = str(degraded_from or "").strip()
    if spec_deg_from and rt_deg_from and spec_deg_from != rt_deg_from:
        eff_deg_from = f"{spec_deg_from}; {rt_deg_from}"
    else:
        eff_deg_from = spec_deg_from or rt_deg_from
    eff_degraded = bool(degraded_fallback or spec_deg_flag or eff_deg_from)
    return True, {"degraded_fallback": eff_degraded, "degraded_from": eff_deg_from, "stage": eff_stage}


def calibrate_result_impl(
    *,
    met_pass_line: bool | None,
    hit_falsify_line: bool = False,
    in_target_domain: bool = True,
    ci_crosses_zero: bool = False,
    underpowered: bool = False,
    causal_probe_ran: bool = True,
    baseline_compared: bool = True,
    run_spec: Path | str | dict | None = None,
    verify_fn: Callable[[Path], dict],
    degraded_fallback: bool = False,
    degraded_from: str = "",
    unmatched_stabilizers: bool = False,
    stage: str = "",
) -> dict:
    """Map raw experimental observations + sealed spec context into strict four-state epistemic verdicts."""
    missing_diag: list[str] = []
    if not causal_probe_ran:
        missing_diag.append("causal_attribution_probe")
    if not baseline_compared:
        missing_diag.append("matched_baseline_comparison")

    ok_spec, meta = resolve_spec_metadata(
        run_spec,
        verify_fn=verify_fn,
        degraded_fallback=degraded_fallback,
        degraded_from=degraded_from,
        stage=stage,
    )
    if not ok_spec:
        rt_deg_from = str(degraded_from or "").strip()
        return {
            "ok": False,
            "status": "unproven",
            "positive_signal": False,
            "unproven_reason": "invalid_run_spec",
            "missing_diagnostics": missing_diag,
            "claim_ceiling": "unverified_run_spec_no_verdict",
            "control_action": "repair_or_reseal_run_spec",
            "degraded_fallback": bool(degraded_fallback or rt_deg_from),
            "degraded_from": rt_deg_from,
            "unmatched_stabilizers": bool(unmatched_stabilizers),
            "stage": str(stage or "").strip().lower(),
            "errors": meta["errors"],
        }

    tags = {
        "degraded_fallback": meta["degraded_fallback"],
        "degraded_from": meta["degraded_from"],
        "unmatched_stabilizers": bool(unmatched_stabilizers),
        "stage": meta["stage"],
    }

    def _out(
        status: str,
        positive_signal: bool,
        unproven_reason: str | None,
        claim_ceiling: str,
        control_action: str,
        *,
        diag: list[str] | None = None,
    ) -> dict:
        return {
            "ok": True,
            "status": status,
            "positive_signal": positive_signal,
            "unproven_reason": unproven_reason,
            "missing_diagnostics": missing_diag if diag is None else diag,
            "claim_ceiling": claim_ceiling,
            "control_action": control_action,
            **tags,
        }

    if not in_target_domain:
        return _out("out_of_domain", False, None, "boundary_finding_only", "switch_benchmark_or_boundary")
    if meta["degraded_fallback"]:
        return _out(
            "unproven", False, "degraded_fallback",
            "degraded_legacy_run_no_target_verdict", "log_under_legacy_and_unblock_faithful_run",
        )
    if hit_falsify_line and met_pass_line is True:
        return _out(
            "unproven", False, "conflicting_thresholds",
            "inconclusive_conflicting_thresholds", "audit_pass_and_falsify_thresholds",
        )
    if ci_crosses_zero or underpowered:
        return _out("unproven", False, "underpowered", "inconclusive_no_verdict", "run_minimal_diagnostic_probe")
    if unmatched_stabilizers:
        return _out(
            "unproven", met_pass_line is True, "unmatched_stabilizers",
            "confounded_stabilizers_no_causal_verdict", "align_unrelated_stabilizers_before_judging",
        )
    if hit_falsify_line:
        if meta["stage"] == "mechanism_isolation":
            return _out("falsified", False, None, "isolated_mechanism_falsified", "diagnose_mechanism_or_split_leaf")
        return _out("falsified", False, None, "falsified_record_dead_end", "prune_and_split_alternative")
    if met_pass_line is None:
        return _out("unproven", False, "untested", "inconclusive_no_verdict", "run_minimal_diagnostic_probe")
    if met_pass_line is True:
        if missing_diag:
            return _out(
                "unproven", True, "untested",
                "preliminary_signal_pending_attribution", "run_minimal_diagnostic_probe",
            )
        if meta["stage"] == "mechanism_isolation":
            return _out(
                "confirmed", True, None,
                "mechanism_bottleneck_broken_pending_integration", "proceed_to_system_integration", diag=[],
            )
        return _out("confirmed", True, None, "full_causal_claim", "lock_asset_and_rollup", diag=[])
    return _out(
        "unproven", False, "neither_pass_nor_falsify_line_crossed",
        "no_directional_claim", "run_minimal_diagnostic_probe",
    )
