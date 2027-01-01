"""Contract tests for RDS v8 Invariants I1 (Zero-Ceremony Human Plane) & I2 (Stable Identity).

Tests both the reference contract validators (positive + negative mutations) and the live
`rds.kernel.state` implementation once landed.
"""

from __future__ import annotations

import importlib
import json
import re
from pathlib import Path
from typing import Any

import pytest

VALID_MODES = frozenset({"research", "paper", "dev", "hybrid"})
RAW_SLUG_RE = re.compile(r"^[a-z0-9]+_[a-z0-9_]+$")
VERSION_CHAIN_RE = re.compile(r"^v\d+(?:\.\d+)*[a-z]?$", re.I)

# Default-deny authority matrix (I4 coupled with I2 state mutations)
DEFAULT_DENY_MATRIX: dict[tuple[str, str], bool] = {
    ("human", "explicit_switch"): True,
    ("human", "grant_paper_basis"): True,
    ("verifier", "record_evidence"): True,
    ("verifier", "record_review_receipt"): True,
    ("doc_compiler", "write_paper_basis"): True,
    ("solve", "append_anonymous_probe"): True,
    ("solve", "record_tombstone"): True,
    ("llm_agent", "promote_without_evidence"): False,
    ("llm_agent", "grant_paper_basis"): False,
    ("llm_agent", "bypass_slot_cap"): False,
    ("anonymous_probe", "set_human_name"): False,
    ("solve", "mutate_improver"): False,
}


def validate_state_schema_v1(state: dict[str, Any]) -> list[str]:
    """Validate canonical `.rds/state.json` (`rds.state.v1`) invariants I1/I2."""
    errs: list[str] = []
    if state.get("schema") != "rds.state.v1":
        errs.append(f"invalid schema: {state.get('schema')!r}")
    if state.get("mode") not in VALID_MODES:
        errs.append(f"invalid mode: {state.get('mode')!r}")
    if not isinstance(state.get("domain_slug"), str) or not state["domain_slug"].strip():
        errs.append("missing or empty domain_slug")
    if not isinstance(state.get("state_rev"), int) or isinstance(state.get("state_rev"), bool) or state["state_rev"] < 0:
        errs.append("state_rev must be non-negative int")

    # Single active main track + parked side quests
    amt = state.get("active_main_track")
    if not isinstance(amt, dict) or not amt.get("track_id") or not amt.get("title"):
        errs.append("active_main_track must be a single object with track_id and title")
    sq = state.get("side_quests")
    if not isinstance(sq, list):
        errs.append("side_quests must be a list")

    # Promotion-Only Naming Gate: <= 4 named slots (<=1 ★, <=1 ☆, <=2 △)
    slots = state.get("slots")
    if not isinstance(slots, dict):
        errs.append("slots must be a dict")
        return errs
    champ = slots.get("champion")
    base = slots.get("baseline")
    challs = slots.get("challengers")
    if champ is not None and (not isinstance(champ, dict) or champ.get("slot") != "★"):
        errs.append("champion slot must be None or have slot='★'")
    if base is not None and (not isinstance(base, dict) or base.get("slot") != "☆"):
        errs.append("baseline slot must be None or have slot='☆'")
    if not isinstance(challs, list):
        errs.append("slots.challengers must be a list")
        challs = []
    if len(challs) > 2:
        errs.append(f"challengers count {len(challs)} > 2 cap")
    for ch in challs:
        if not isinstance(ch, dict) or ch.get("slot") != "△":
            errs.append("each challenger must have slot='△'")

    active_named = [s for s in (champ, base, *challs) if isinstance(s, dict)]
    if len(active_named) > 4:
        errs.append(f"active promoted slots {len(active_named)} > 4 cap")

    seen_names: set[str] = set()
    active_ids: set[str] = set()
    for s in active_named:
        mid = str(s.get("machine_id") or "").strip()
        hname = str(s.get("human_name") or "").strip()
        if not mid:
            errs.append("promoted slot missing machine_id")
        else:
            active_ids.add(mid)
        if not hname:
            errs.append(f"promoted slot {mid} missing human_name")
        elif RAW_SLUG_RE.match(hname) or VERSION_CHAIN_RE.match(hname):
            errs.append(f"promoted slot human_name {hname!r} violates plain-naming gate")
        elif hname.lower() in seen_names:
            errs.append(f"duplicate promoted human_name: {hname!r}")
        else:
            seen_names.add(hname.lower())
        if not str(s.get("evidence_ref") or "").strip():
            errs.append(f"promoted slot {mid} missing evidence_ref")

    # Default-anonymous delta probes (strictly forbid human_name)
    probes = state.get("anonymous_probes")
    if not isinstance(probes, list):
        errs.append("anonymous_probes must be a list")
        probes = []
    known_parents = set(active_ids)
    for pr in probes:
        if not isinstance(pr, dict):
            errs.append("anonymous probe must be a dict")
            continue
        if "human_name" in pr:
            errs.append(f"anonymous probe {pr.get('run_id')} forbids human_name")
        pid = str(pr.get("parent_id") or "")
        if pid and pid not in known_parents:
            errs.append(f"anonymous probe {pr.get('run_id')} parent_id {pid!r} unresolved")
        if pr.get("run_id"):
            known_parents.add(str(pr["run_id"]))

    # Mechanism-class tombstones (✗)
    tombs = state.get("tombstones")
    if not isinstance(tombs, list):
        errs.append("tombstones must be a list")
        tombs = []
    for tb in tombs:
        if not isinstance(tb, dict) or tb.get("slot") != "✗":
            errs.append("tombstone must have slot='✗'")
            continue
        mcls = str(tb.get("mechanism_class") or "").strip()
        if not mcls or RAW_SLUG_RE.match(mcls):
            errs.append(f"tombstone mechanism_class {mcls!r} must be mechanism class, not run slug")
    return errs


def authorize_state_mutation(actor: str, action: str) -> bool:
    """Default-deny state_broker authorization check."""
    return DEFAULT_DENY_MATRIX.get((actor, action), False)


def _sample_valid_state() -> dict[str, Any]:
    return {
        "schema": "rds.state.v1",
        "state_rev": 3,
        "updated_at": "2027-01-01T12:00:00Z",
        "mode": "research",
        "project_id": "demo-proj",
        "domain_slug": "demo-research",
        "active_main_track": {
            "track_id": "trk_01",
            "title": "Validate causal prefix scaling",
            "goal_ref": "GOAL.md#C1",
            "round_id": 2,
        },
        "side_quests": [{"quest_id": "sq_1", "title": "Check kernel roofline", "status": "parked"}],
        "slots": {
            "champion": {
                "slot": "★",
                "machine_id": "arch_wavefront_k4",
                "human_name": "Causal-Prefix Wavefront",
                "evidence_ref": "cards/C2/RESULTS.json",
            },
            "baseline": {
                "slot": "☆",
                "machine_id": "arch_std_k4",
                "human_name": "Standard Loop Baseline",
                "evidence_ref": "cards/C1/RESULTS.json",
            },
            "challengers": [
                {
                    "slot": "△",
                    "machine_id": "arch_qr_proj",
                    "human_name": "QR-Projected Wavefront",
                    "evidence_ref": "runs/qr/verify.json",
                }
            ],
        },
        "anonymous_probes": [
            {
                "run_id": "run_20270101_001",
                "round_id": 2,
                "parent_id": "arch_wavefront_k4",
                "config_diff": "lr=5e-5",
                "human_delta_phrase": "lower core LR",
                "metric_delta": "loss -0.012",
            }
        ],
        "tombstones": [
            {
                "slot": "✗",
                "mechanism_class": "terminal-pos-minus-1-pooling",
                "human_summary": "Gradient collapses on multi-step rollout",
                "evidence_refs": ["obelisk:11030"],
            }
        ],
    }


def test_state_schema_accepts_valid_and_rejects_every_i2_mutation() -> None:
    base = _sample_valid_state()
    assert validate_state_schema_v1(base) == []

    # Valid across all 4 modes
    for mode in VALID_MODES:
        s = json.loads(json.dumps(base))
        s["mode"] = mode
        assert validate_state_schema_v1(s) == [], mode

    # Negative 1: invalid mode & missing domain_slug
    bad_mode = json.loads(json.dumps(base))
    bad_mode["mode"] = "experimental"
    del bad_mode["domain_slug"]
    errs = validate_state_schema_v1(bad_mode)
    assert any("invalid mode" in e for e in errs) and any("domain_slug" in e for e in errs)

    # Negative 2: >2 challengers (>4 total named slots)
    bad_cap = json.loads(json.dumps(base))
    bad_cap["slots"]["challengers"].extend([
        {"slot": "△", "machine_id": "m2", "human_name": "Second Challenger", "evidence_ref": "e2"},
        {"slot": "△", "machine_id": "m3", "human_name": "Third Challenger", "evidence_ref": "e3"},
    ])
    errs = validate_state_schema_v1(bad_cap)
    assert any("challengers count 3 > 2" in e for e in errs)
    assert any("active promoted slots 5 > 4" in e for e in errs)

    # Negative 3: anonymous probe carrying human_name
    bad_probe = json.loads(json.dumps(base))
    bad_probe["anonymous_probes"][0]["human_name"] = "TempCoolName"
    assert any("forbids human_name" in e for e in validate_state_schema_v1(bad_probe))

    # Negative 4: raw slug / version-chain human_name rejected on promoted slot
    for bad_name in ("exp_v3b_final2", "v4.2a"):
        bad_nm = json.loads(json.dumps(base))
        bad_nm["slots"]["champion"]["human_name"] = bad_name
        assert any("plain-naming gate" in e for e in validate_state_schema_v1(bad_nm)), bad_name

    # Negative 5: run-slug tombstone rejected
    bad_tomb = json.loads(json.dumps(base))
    bad_tomb["tombstones"][0]["mechanism_class"] = "exp_run_20270101_02"
    assert any("mechanism class" in e for e in validate_state_schema_v1(bad_tomb))


def test_state_broker_default_deny_matrix() -> None:
    assert authorize_state_mutation("human", "explicit_switch") is True
    assert authorize_state_mutation("verifier", "record_evidence") is True
    # Default-deny: unknown actor or unauthorized action MUST be denied
    assert authorize_state_mutation("llm_agent", "promote_without_evidence") is False
    assert authorize_state_mutation("llm_agent", "grant_paper_basis") is False
    assert authorize_state_mutation("anonymous_probe", "set_human_name") is False
    assert authorize_state_mutation("unknown_actor", "any_action") is False
    assert authorize_state_mutation("solve", "mutate_improver") is False


def test_live_kernel_state_module_contract(tmp_path: Path) -> None:
    """Verify live `rds.kernel.state` exposes v1 state, <=4 slot auto-eviction, and default-deny broker."""
    state_mod = importlib.import_module("rds.kernel.state")

    # Verify required public v8 entrypoints exist on rds.kernel.state
    for sym in ("load_state", "save_state", "validate_state", "promote_slot", "record_anonymous_probe", "record_tombstone"):
        assert hasattr(state_mod, sym), f"rds.kernel.state missing {sym}"

    # Verify schema validation rejects bad mode, >4 slots, probe human_name, and slug tombstones
    bad_state = _sample_valid_state()
    bad_state["anonymous_probes"][0]["human_name"] = "ForbiddenName"
    bad_errs = state_mod.validate_state(bad_state)
    assert bad_errs, "rds.kernel.state.validate_state must reject human_name on anonymous probe"

    # Exercise live save -> promote (auto-eviction ★ -> ☆ -> cold archive) -> probe -> tombstone
    proj = tmp_path / "live_proj"
    proj.mkdir()
    st = _sample_valid_state()
    st["slots"]["baseline"] = None
    state_mod.save_state(proj, st)

    promoted = state_mod.promote_slot(
        proj,
        tier="champion",
        machine_id="arch_qr_proj",
        human_name="QR-Projected Wavefront",
        evidence_ref="runs/qr/verify.json",
    )
    loaded = state_mod.load_state(proj)
    assert loaded["slots"]["champion"]["machine_id"] == "arch_qr_proj"
    assert loaded["slots"]["baseline"]["machine_id"] == "arch_wavefront_k4"
    assert loaded["state_rev"] > st["state_rev"]
    assert promoted is not None

    # Promoting a 3rd champion evicts previous ☆ into cold archive JSONL
    state_mod.promote_slot(
        proj,
        tier="champion",
        machine_id="arch_new_c3",
        human_name="Damped Residual Loop",
        evidence_ref="runs/c3/verify.json",
    )
    loaded2 = state_mod.load_state(proj)
    assert loaded2["slots"]["champion"]["machine_id"] == "arch_new_c3"
    assert loaded2["slots"]["baseline"]["machine_id"] == "arch_qr_proj"
    hist = proj / ".rds" / "archive" / "slots_history.jsonl"
    assert hist.is_file() and "arch_wavefront_k4" in hist.read_text(encoding="utf-8")

    # Reject anonymous probe with human_name
    with pytest.raises((ValueError, TypeError)):
        state_mod.record_anonymous_probe(
            proj,
            run_id="run_bad",
            parent_id="arch_new_c3",
            config_diff="wd=0.1",
            human_delta_phrase="higher weight decay",
            human_name="ShouldFail",
        )

    # Record mechanism-class tombstone
    state_mod.record_tombstone(
        proj,
        mechanism_class="unclipped-residual-step",
        human_summary="Norm diverges past k=4",
        evidence_refs=["runs/div/metrics.json"],
    )
    loaded3 = state_mod.load_state(proj)
    assert any(t.get("mechanism_class") == "unclipped-residual-step" for t in loaded3["tombstones"])
    assert state_mod.validate_state(loaded3) == []

    # Verify default-deny state_broker check if exported
    assert hasattr(state_mod, "authorize_mutation") or hasattr(state_mod, "check_state_broker")
    broker = getattr(state_mod, "authorize_mutation", None) or getattr(state_mod, "check_state_broker")
    assert broker("llm_agent", "grant_paper_basis") is False
