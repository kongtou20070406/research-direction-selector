"""Contract tests for RDS v8 Invariant I3 (Unified Human Artifact Compiler & Projection).

Covers:
1. Single clean-room compiler across genres (`Prereq <= Known` forward-reference detection).
2. Layer-1 deterministic slot/delta projection rejecting raw promoted `machine_id` and probe `run_id`.
3. Cross-mode `<= 2` self-review budget enforcement.
4. `0.0%` classic false-positive control parity.
"""

from __future__ import annotations

import importlib
import re
from typing import Any

MAX_CROSS_MODE_REVIEW_ROUNDS = 2


def check_prereq_dag(units: list[dict[str, Any]], audience_known: set[str]) -> list[str]:
    """Reference validator for `Prereq(s_{t+1}) <= Known(s_1..s_t) U K_audience`."""
    known = set(audience_known)
    violations: list[str] = []
    for idx, unit in enumerate(units, 1):
        prereqs = set(unit.get("prereqs") or ())
        missing = sorted(prereqs - known)
        if missing:
            violations.append(f"unit {idx} ({unit.get('id', '?')}) uses undefined prerequisites: {missing}")
        known.update(unit.get("introduces") or ())
    return violations


def check_layer1_projection_leaks(rendered_text: str, state: dict[str, Any]) -> list[str]:
    """Reject raw promoted `machine_id` or anonymous probe `run_id` leaked into human-facing views."""
    leaks: list[str] = []
    slots = state.get("slots") or {}
    for entry in (slots.get("champion"), slots.get("baseline"), *(slots.get("challengers") or [])):
        if isinstance(entry, dict):
            mid = str(entry.get("machine_id") or "")
            if mid and re.search(rf"\b{re.escape(mid)}\b", rendered_text):
                leaks.append(f"leaked raw promoted machine_id: {mid}")
    for probe in state.get("anonymous_probes") or []:
        if isinstance(probe, dict):
            rid = str(probe.get("run_id") or "")
            if rid and re.search(rf"\b{re.escape(rid)}\b", rendered_text):
                leaks.append(f"leaked raw anonymous probe run_id: {rid}")
    return leaks


def _sample_state() -> dict[str, Any]:
    return {
        "schema": "rds.state.v1",
        "mode": "research",
        "domain_slug": "loop-research",
        "slots": {
            "champion": {
                "slot": "★",
                "machine_id": "arch_wavefront_k4_fp32",
                "human_name": "Causal-Prefix Wavefront",
            },
            "baseline": {
                "slot": "☆",
                "machine_id": "arch_fernr_std_k4",
                "human_name": "Standard Loop Baseline",
            },
            "challengers": [],
        },
        "anonymous_probes": [
            {
                "run_id": "run_20270101_1602",
                "parent_id": "arch_wavefront_k4_fp32",
                "human_delta_phrase": "lower core LR + 8-step full TBPTT",
            }
        ],
    }


def test_reference_prereq_dag_and_layer1_projection_contracts() -> None:
    good_units = [
        {"id": "u1", "prereqs": ["loss"], "introduces": ["prefix_state"]},
        {"id": "u2", "prereqs": ["prefix_state"], "introduces": ["wavefront_update"]},
        {"id": "u3", "prereqs": ["wavefront_update", "loss"], "introduces": []},
    ]
    assert check_prereq_dag(good_units, {"loss"}) == []

    bad_units = [
        {"id": "u1", "prereqs": ["wavefront_update"], "introduces": ["prefix_state"]},
        {"id": "u2", "prereqs": ["prefix_state"], "introduces": ["wavefront_update"]},
    ]
    errs = check_prereq_dag(bad_units, {"loss"})
    assert len(errs) == 1 and "wavefront_update" in errs[0]

    st = _sample_state()
    clean = "★ Causal-Prefix Wavefront beats ☆ Standard Loop Baseline; probe: ★ + lower core LR + 8-step full TBPTT."
    assert check_layer1_projection_leaks(clean, st) == []

    dirty = "arch_wavefront_k4_fp32 vs run_20270101_1602 improved loss."
    leaks = check_layer1_projection_leaks(dirty, st)
    assert any("arch_wavefront_k4_fp32" in e for e in leaks)
    assert any("run_20270101_1602" in e for e in leaks)


def test_live_doc_cleanroom_projection_and_tex_parser() -> None:
    tex_parse = importlib.import_module("rds.doc.tex_parse")
    cleanroom = importlib.import_module("rds.doc.cleanroom")
    paper_basis = importlib.import_module("rds.doc.paper_basis")
    audit_prose = importlib.import_module("rds.doc.audit_prose")
    audit_prefix = importlib.import_module("rds.doc.audit_prefix")
    audit_claims = importlib.import_module("rds.doc.audit_claims")

    # 1. All 6 declarative doc data JSON assets load cleanly
    for name in (
        "prose_rules.json",
        "terminology.json",
        "review_rubrics.json",
        "format_profiles.json",
        "figure_styles.json",
        "reader_profiles.json",
    ):
        data = tex_parse.load_doc_data(name)
        assert isinstance(data, dict) and data, f"rds/doc/data/{name} must be non-empty dict"

    # 2. Layer-1 deterministic projection converts raw machine_id/run_id -> human_name / delta phrase
    st = _sample_state()
    raw_doc = "Compared arch_wavefront_k4_fp32 against arch_fernr_std_k4 and run_20270101_1602 on T6."
    proj_md = cleanroom.project_public_identities(raw_doc, state=st, for_tex=False)
    assert "Causal-Prefix Wavefront" in proj_md
    assert "Standard Loop Baseline" in proj_md
    assert "lower core LR" in proj_md
    assert check_layer1_projection_leaks(proj_md, st) == []

    proj_tex = cleanroom.project_public_identities(raw_doc, state=st, for_tex=True)
    assert "Causal-Prefix Wavefront" in proj_tex
    assert "★" not in proj_tex and "☆" not in proj_tex
    assert check_layer1_projection_leaks(proj_tex, st) == []

    # 3. Unified clean-room DAG checker catches undefined forward prerequisites
    bad_sheet = [
        {"id": "s1", "claim": "Uses undefined symbol", "prereqs": ["later_sym"], "introduces": ["a"]},
        {"id": "s2", "claim": "Defines later symbol", "prereqs": ["a"], "introduces": ["later_sym"]},
    ]
    dag_errs = cleanroom.validate_fact_sheet_dag(bad_sheet)
    assert dag_errs, "cleanroom.validate_fact_sheet_dag must reject forward prerequisite edge"

    # 4. Cross-mode review budget strictly capped at MAX_SELF_REVIEW_ROUNDS == 2
    assert paper_basis.MAX_SELF_REVIEW_ROUNDS == MAX_CROSS_MODE_REVIEW_ROUNDS
    assert hasattr(audit_prose, "audit_human_document")
    assert hasattr(audit_prefix, "scan_causal_prefix_dag")
    assert hasattr(audit_claims, "audit_claims_parity") or hasattr(audit_claims, "check_prose_table_parity")

    # 5. Zero classic false positives on clean scientific prose control
    classic_prose = (
        "We consider a discrete-time Markov chain with finite state space and stationary distribution. "
        "Under standard mixing assumptions, the empirical average converges to the expectation at rate "
        "proportional to the inverse square root of the sample size."
    )
    rep = audit_prose.audit_human_document(classic_prose, genre="paper")
    if isinstance(rep, dict):
        blocking = rep.get("blocking") or rep.get("blocking_issues") or []
        assert len(blocking) == 0, f"Classic prose triggered false positive: {rep}"
    else:
        assert not rep, f"Classic prose triggered false positive: {rep}"
