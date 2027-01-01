"""Option-A Structured Scientific Context Graph contract tests (RDS v8).

Covers all 9 invariants from the flat immutable substrate + stateless derived lenses design:
1. Flat immutable capture (`restore(capture(b)) == b`), permissive untyped writes, versioned re-extraction, FTS5 search.
2. Unified Proposition identity (`P1` as `target` in calibration `T1` and `assumption` in assay `T2`).
3. Physical gain drift demo (`[0.99, 1.01] -> [1.19, 1.21]`): `H2: x>10 -> INVALIDATED`, `H1: x<=10 -> REOPEN_CANDIDATE`, raw `record_status == INTACT`.
4. ML 10-task betting e-process (`E_10 = 1.5^10 = 57.665 > 40`, LOO `E_9 = 38.443 < 40` + unverified `no_leakage` -> `premise_eligible == False`), plus `used[role=selection]` blocking `confirmatory` (`DATA_SELECTION_CONTAMINATION`).
5. Hierarchical `n_eff` (`B=3, m=100, rho=0.9 -> 3.333...`), separate `[L-B, U+B]` systematic bounds, persistent `alpha_j = alpha/(j*(j+1))`, and disjunctive multi-path survival `(O1 & A1) | (O3 & A2)`.
6. Duhem-Quine `REFUTED_MODULO` vs `REFUTED_UNDER_VERIFIED` + minimal conflict hitting sets.
7. `<1k`-token active context budget overflow -> `coverage == "incomplete"` and `decision_allowed == False`.
8. Fail-closed exports (`PROV-JSON`, `RO-Crate`, `Lean` obligations, `causal_stub == BLOCKED`) + synthetic TraceKB lossless import round-trip + `rds memory graph` CLI smoke.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import math
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from rds.memory import ctx_adapters as ca  # noqa: E402
from rds.memory import ctx_graph as cg  # noqa: E402
from rds.memory import ctx_lenses as cl  # noqa: E402
from rds.memory import ctx_stats as cs  # noqa: E402


def test_flat_immutable_capture_reextraction_and_fts5(tmp_path: Path) -> None:
    g = cg.ContextGraph(tmp_path / "g1")
    raw = b"timestamp,voltage\n0,12.01\n1,11.98\nweird-glitch:spike\n"
    n_raw = g.add_node(
        logical_id="raw_run_0",
        media_type="text/csv",
        raw_bytes=raw,
        tags=("raw", "untyped"),
    )
    assert g.restore_blob(n_raw.blob_ref) == raw
    assert g.restore_blob(n_raw.blob_ref, span=(18, 25)) == b"0,12.01"

    # Permissive capture: untyped note and missing-role edge are accepted without schema rejection
    n_hunch = g.add_node(logical_id="hunch_1", payload="Unexplained baseline oscillation at high temp.")
    e_untyped = g.add_edge(n_hunch.id, n_raw.id, "derived_from")
    assert e_untyped.kind == "derived_from"

    snap_v1 = g.pin_snapshot("v1")
    # Re-extraction appends a new node + derived_from edge without mutating old IDs
    n_v2, e_re = g.reextract_node(
        n_raw.id,
        payload={"reading": 12.0, "anomaly": "spike"},
        extractor="parser_v2",
        tags=("extracted",),
    )
    assert n_v2.id != n_raw.id and e_re.kind == "derived_from" and e_re.dst == n_raw.id
    assert g.get_node(n_raw.id, snapshot=snap_v1) is not None
    assert g.get_node(n_v2.id, snapshot=snap_v1) is None
    assert g.get_node(n_v2.id) is not None

    # FTS5 search + rebuild from append-only JSONL + integrity check
    hits = g.search_fts("oscillation")
    assert any(h["id"] == n_hunch.id for h in hits)
    reb = g.rebuild_sqlite()
    assert reb["nodes"] >= 3 and reb["edges"] >= 2
    assert g.verify_integrity()["ok"] is True


def test_unified_proposition_identity_and_duhem_quine_hitting_sets(tmp_path: Path) -> None:
    g = cg.ContextGraph(tmp_path / "g_dq")
    p_lin = g.add_node(logical_id="P_lin", payload={"statement": "Sensor response is linear", "status": "verified"})
    p_cal = g.add_node(logical_id="P_cal", payload={"statement": "Zero offset drift", "status": "unverified"})
    p_h = g.add_node(logical_id="H_main", payload={"statement": "Treatment raises output"})
    p_aux = g.add_node(logical_id="A_env", payload={"statement": "Ambient temperature constant", "status": "unverified"})
    obs_cal = g.add_node(logical_id="O_cal", payload={"value": 0.999})
    obs_a1 = g.add_node(logical_id="O_a1", payload={"value": 0.1})
    obs_a2 = g.add_node(logical_id="O_a2", payload={"value": 0.2})

    # Same node P_lin acts as target in T1 and assumption in T2
    t1 = g.add_node(logical_id="T1_cal", payload={"outcome": "supported", "basis": "DETERMINISTIC"})
    g.add_edge(t1.id, p_lin.id, "used", role="target")
    g.add_edge(t1.id, obs_cal.id, "used", role="evidence")

    t2 = g.add_node(logical_id="T2_assay", payload={"outcome": "refuted", "basis": "DETERMINISTIC"})
    g.add_edge(t2.id, p_h.id, "used", role="target")
    g.add_edge(t2.id, p_lin.id, "used", role="assumption")
    g.add_edge(t2.id, p_cal.id, "used", role="assumption")
    g.add_edge(t2.id, obs_a1.id, "used", role="evidence")

    assert g.find_edges(dst=p_lin.id, role="target")[0].src == t1.id
    assert g.find_edges(dst=p_lin.id, role="assumption")[0].src == t2.id

    dq_mod = cl.evaluate_duhem_quine(g, t2.id)
    assert dq_mod["status"] == "REFUTED_MODULO"
    assert p_cal.id in dq_mod["unverified_assumptions"]

    # Verified-assumptions refutation -> REFUTED_UNDER_VERIFIED
    t3 = g.add_node(logical_id="T3_clean", payload={"outcome": "refuted", "basis": "DETERMINISTIC"})
    g.add_edge(t3.id, p_h.id, "used", role="target")
    g.add_edge(t3.id, p_lin.id, "used", role="assumption")
    g.add_edge(t3.id, obs_a2.id, "used", role="evidence")
    dq_ver = cl.evaluate_duhem_quine(g, t3.id)
    assert dq_ver["status"] == "REFUTED_UNDER_VERIFIED"

    # Second failed run sharing p_cal produces minimal conflict hitting sets ranking p_cal / p_h
    t4 = g.add_node(logical_id="T4_rep", payload={"outcome": "refuted", "basis": "DETERMINISTIC"})
    g.add_edge(t4.id, p_h.id, "used", role="target")
    g.add_edge(t4.id, p_cal.id, "used", role="assumption")
    g.add_edge(t4.id, p_aux.id, "used", role="assumption")
    g.add_edge(t4.id, obs_a2.id, "used", role="evidence")
    hs = cl.minimal_conflict_hitting_sets(g, [t2.id, t4.id])
    flat_hs = [set(s) for s in hs["hitting_sets"]]
    assert {p_h.id} in flat_hs
    assert {p_cal.id} in flat_hs


def test_physical_gain_drift_blast_radius_and_disjunctive_survival(tmp_path: Path) -> None:
    g = cg.ContextGraph(tmp_path / "g_phys")
    sc = {"setup": "bench_1"}
    g_gain = g.add_node(logical_id="A_gain", payload={"statement": "Instrument gain", "interval": [0.99, 1.01], "status": "verified", "scope": sc})
    o1 = g.add_node(logical_id="O1", payload={"value": 12.0, "unit": "V", "kind": "observation"})
    h1 = g.add_node(logical_id="H1", payload={"statement": "x <= 10", "constraint": "x <= 10"})
    h2 = g.add_node(logical_id="H2", payload={"statement": "x > 10", "constraint": "x > 10"})

    a_h1 = g.add_node(logical_id="A_h1", payload={"outcome": "refuted", "basis": "DETERMINISTIC", "scope": sc})
    a_h2 = g.add_node(logical_id="A_h2", payload={"outcome": "supported", "basis": "DETERMINISTIC", "scope": sc})
    for a_node, tgt in ((a_h1, h1), (a_h2, h2)):
        g.add_edge(a_node.id, tgt.id, "used", role="target", scope=sc)
        g.add_edge(a_node.id, o1.id, "used", role="evidence", scope=sc)
        g.add_edge(a_node.id, g_gain.id, "used", role="assumption", scope=sc)

    # Decisive gain drift [1.22, 1.24] -> 12/[1.22,1.24]=[9.677,9.836] <= 10 -> H2 INVALIDATED, H1 REOPEN_CANDIDATE
    br = cl.compute_blast_radius(g, g_gain.id, scope=sc, revision_payload={"gain_interval": [1.22, 1.24], "error_bound": 0.0})
    assert br["record_status"][o1.id] == "INTACT"
    assert br["proposition_states"][h2.id]["state"] == "INVALIDATED"
    assert br["proposition_states"][h1.id]["state"] == "REOPEN_CANDIDATE"
    assert set(br["coverage"].keys()) >= {"software", "calibration", "data_selection"}

    # Missing scope stays 3-valued "unknown" -> DEGRADED (unknown != no, never falsely invalidates)
    br_unk = cl.compute_blast_radius(g, g_gain.id, scope={}, revision_payload={"gain_interval": [1.22, 1.24], "error_bound": 0.0})
    assert br_unk["proposition_states"][h2.id]["state"] == "DEGRADED"

    # Disjunctive multi-path survival: (O1 & A1) | (O3 & A2) survives tainting O1
    g2 = cg.ContextGraph(tmp_path / "g_disj")
    d_o1 = g2.add_node(logical_id="D_O1", payload={"value": 1.0})
    d_a1 = g2.add_node(logical_id="D_A1", payload={"status": "verified"})
    d_o3 = g2.add_node(logical_id="D_O3", payload={"value": 1.1})
    d_a2 = g2.add_node(logical_id="D_A2", payload={"status": "verified"})
    d_h = g2.add_node(logical_id="D_H", payload={"statement": "Disjunctive claim"})

    path1 = g2.add_node(logical_id="Path1", payload={"outcome": "supported", "basis": "DETERMINISTIC"})
    g2.add_edge(path1.id, d_h.id, "used", role="target")
    g2.add_edge(path1.id, d_o1.id, "used", role="evidence")
    g2.add_edge(path1.id, d_a1.id, "used", role="assumption")

    path2 = g2.add_node(logical_id="Path2", payload={"outcome": "supported", "basis": "DETERMINISTIC"})
    g2.add_edge(path2.id, d_h.id, "used", role="target")
    g2.add_edge(path2.id, d_o3.id, "used", role="evidence")
    g2.add_edge(path2.id, d_a2.id, "used", role="assumption")

    br2 = cl.compute_blast_radius(g2, d_o1.id)
    assert br2["proposition_states"][d_h.id]["state"] in ("DEGRADED", "UNAFFECTED")
    assert br2["proposition_states"][d_h.id]["state"] != "INVALIDATED"


def test_ml_e_process_loo_fragility_selection_contamination_and_bounds(tmp_path: Path) -> None:
    # 1. ML 10-task betting e-process: E_10 = 1.5^10 = 57.665 > 40, LOO E_9 = 38.443 < 40 -> premise_eligible == False
    g = cg.ContextGraph(tmp_path / "g_stat")
    ds_clean = g.add_node(logical_id="D_eval_clean", payload={"split": "test_v1"})
    a_leak = g.add_node(logical_id="A_no_leak", payload={"statement": "No leakage", "status": "unverified"})
    h_ml = g.add_node(logical_id="H_ml", payload={"statement": "Accuracy > 0.5"})
    assess = g.add_node(
        logical_id="Eval_10",
        payload={
            "mode": "confirmatory",
            "observations": [1.0] * 10,
            "mu0": 0.5,
            "lam": 1.0,
            "alpha": 0.025,
        },
    )
    g.add_edge(assess.id, h_ml.id, "used", role="target")
    g.add_edge(assess.id, ds_clean.id, "used", role="confirmation", scope={"split": "test_v1"})
    g.add_edge(assess.id, a_leak.id, "used", role="assumption")

    res = cs.evaluate_statistical_lens(g, assess.id)
    assert math.isclose(res["e_value"], 1.5**10, rel_tol=1e-6)
    assert math.isclose(res["loo_min_e"], 1.5**9, rel_tol=1e-6)
    assert math.isclose(res["lower_cs"], 0.553874, abs_tol=1e-4)
    assert res["fragile"] is True
    assert res["premise_eligible"] is False

    # 2. Selection contamination blocks confirmatory certification regardless of huge e-value
    search_act = g.add_node(logical_id="Search_5000", payload={"mode": "exploratory"})
    g.add_edge(search_act.id, ds_clean.id, "used", role="selection", scope={"split": "test_v1"})
    elig = cs.check_evidence_eligibility(g, assess.id)
    assert elig["selection_clean"] is False
    assert elig["confirmatory_eligible"] is False
    assert "DATA_SELECTION_CONTAMINATION" in json.dumps(elig["reasons"])

    # 3. Hierarchical n_eff, separate [L-B, U+B] systematic bounds, persistent alpha-spending
    ne = cs.effective_sample_size(3, 100, 0.9)
    assert math.isclose(ne["n_eff"], 300.0 / (1.0 + 99 * 0.9), rel_tol=1e-6)
    comb = cs.combine_stat_sys_interval(10.0, 0.3, 0.4)
    assert math.isclose(comb["combined_interval"][0], 9.3, abs_tol=1e-9)
    assert math.isclose(comb["combined_interval"][1], 10.7, abs_tol=1e-9)
    assert math.isclose(cs.alpha_spending(0.05, 1), 0.025, abs_tol=1e-12)
    assert math.isclose(cs.alpha_spending(0.05, 2), 0.05 / 6.0, abs_tol=1e-12)


def test_active_context_overflow_fail_closed(tmp_path: Path) -> None:
    g = cg.ContextGraph(tmp_path / "g_ctx")
    for i in range(25):
        h = g.add_node(logical_id=f"H_{i}", payload={"statement": f"Conflict claim {i}: " + ("detail " * 40)})
        a = g.add_node(logical_id=f"A_{i}", payload={"outcome": "conflicted", "basis": "DETERMINISTIC"})
        g.add_edge(a.id, h.id, "used", role="target")

    pack = cl.build_active_context(g, max_tokens=180)
    assert pack["coverage"] == "incomplete"
    assert pack["decision_allowed"] is False


def test_fail_closed_exports_tracekb_roundtrip_and_cli_smoke(tmp_path: Path) -> None:
    # 1. Exports on provenance-only graph: causal_stub must BLOCK; PROV/RO-Crate/Lean emit honest manifests
    g = cg.ContextGraph(tmp_path / "g_exp")
    o = g.add_node(logical_id="Obs_1", payload={"value": 3.14})
    h = g.add_node(logical_id="Prop_1", payload={"statement": "Open lemma without proof"})
    t = g.add_node(logical_id="Act_1", payload={"outcome": "inconclusive", "basis": "STATISTICAL"})
    g.add_edge(t.id, h.id, "used", role="target")
    g.add_edge(t.id, o.id, "used", role="evidence")

    prov = ca.export_prov_json(g)
    assert prov["manifest"]["overall"] in ("EXACT", "PARTIAL", "SIDECAR")
    roc = ca.export_ro_crate(g)
    assert roc["manifest"]["overall"] in ("EXACT", "PARTIAL", "SIDECAR")
    lean = ca.export_lean_obligations(g)
    assert "artifact" in lean and "manifest" in lean
    causal = ca.export_causal_stub(g)
    assert causal["manifest"]["overall"] == "BLOCKED" and causal["artifact"] is None

    # 2. Synthetic TraceKB lossless import round-trip (zero private names)
    tk = tmp_path / "fake_tk"
    (tk / "factsheets").mkdir(parents=True)
    (tk / "traces").mkdir(parents=True)
    (tk / "index").mkdir(parents=True)
    fs_bytes = json.dumps({
        "trace_id": "001",
        "slug": "synth-demo",
        "claims": [{"id": "C1", "statement": "Synthetic mechanism fails at high lr", "status": "refuted"}],
        "dead_ends": [{"id": "DE-001", "summary": "High lr diverged"}],
        "assumptions": [{"id": "A1", "statement": "Fixed batch size"}],
    }, indent=2).encode("utf-8")
    tr_bytes = b"# Trace 001\nSynthetic autopsy markdown body.\n"
    idx_bytes = (json.dumps({"id": "DE-001", "trace_id": "001", "summary": "High lr diverged"}) + "\n").encode("utf-8")
    (tk / "factsheets" / "001_synth.json").write_bytes(fs_bytes)
    (tk / "traces" / "001_synth.md").write_bytes(tr_bytes)
    (tk / "index" / "dead_ends.jsonl").write_bytes(idx_bytes)

    g_tk = cg.ContextGraph(tmp_path / "g_tk")
    imp = ca.import_tracekb_dir(g_tk, tk)
    assert imp["verified_byte_hashes"] >= 3
    blob_hashes = {n.blob_ref.removeprefix("sha256:") for n in g_tk.list_nodes() if n.blob_ref}
    for raw in (fs_bytes, tr_bytes, idx_bytes):
        assert hashlib.sha256(raw).hexdigest() in blob_hashes

    # 3. `rds memory graph` CLI smoke (zero new top-level verbs)
    gdir = tmp_path / "g_cli"
    cli = [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(ROOT / "scripts" / "rds_cli.py"), "memory", "graph"]
    for args in (
        ["init", "-g", str(gdir)],
        ["stats", "-g", str(gdir), "--json"],
        ["import-tracekb", str(tk), "-g", str(gdir), "--json"],
        ["search", "autopsy", "-g", str(gdir), "--json"],
        ["export", "--format", "causal-stub", "-g", str(gdir), "--json"],
        ["verify", "-g", str(gdir), "--json"],
    ):
        proc = subprocess.run([*cli, *args], capture_output=True, text=True, encoding="utf-8", check=False)
        assert proc.returncode == 0, (args, proc.stdout, proc.stderr)
        if "--json" in args:
            parsed = json.loads(proc.stdout)
            if "causal-stub" in args:
                assert parsed["manifest"]["overall"] == "BLOCKED"


# --- Phase 2 Red-Team Negative Regressions (7 P0 + 13 P1 from #245) ---


def _confirmatory_fixture(tmp_path: Path, name: str, *, observations: list[float] | None = None, **extra_payload):
    g = cg.ContextGraph(tmp_path / name)
    sc = {"split": "test_v1"}
    ev = g.add_node(logical_id="D_eval", payload={"split": "test_v1"})
    h = g.add_node(logical_id="H_tgt", payload={"statement": "Target claim"})
    asm = g.add_node(logical_id="A_ok", payload={"status": "verified"})
    payload = {
        "mode": "confirmatory",
        "observations": observations if observations is not None else [1.0] * 11,
        "mu0": 0.5,
        "lam": 1.0,
        "alpha": 0.025,
        "scope": sc,
        **extra_payload,
    }
    assess = g.add_node(logical_id="Assess", payload=payload)
    g.add_edge(assess.id, h.id, "used", role="target", scope=sc)
    g.add_edge(assess.id, ev.id, "used", role="confirmation", scope=sc)
    g.add_edge(assess.id, asm.id, "used", role="assumption", scope=sc)
    return g, assess, ev, h, asm, sc


def test_p0_01_transitive_and_sibling_selection_contamination_and_scope(tmp_path: Path) -> None:
    # Transitive chain: Z -> M -> R; selection touches intermediate M
    g, assess, z_node, _h, _asm, sc = _confirmatory_fixture(tmp_path, "p0_01_mid")
    m_node = g.add_node(logical_id="M_mid", payload={"step": "transform"})
    r_node = g.add_node(logical_id="R_root", payload={"step": "raw"})
    g.add_edge(z_node.id, m_node.id, "derived_from", scope=sc)
    g.add_edge(m_node.id, r_node.id, "derived_from", scope=sc)
    search_act = g.add_node(logical_id="Search_mid", payload={"mode": "exploratory"})
    g.add_edge(search_act.id, m_node.id, "used", role="selection", scope=sc)

    res = cs.evaluate_statistical_lens(g, assess.id)
    assert res["selection_clean"] is False
    assert res["premise_eligible"] is False
    assert "DATA_SELECTION_CONTAMINATION" in json.dumps(res["reasons"])

    # Sibling revision sharing logical_id with evidence Z
    g2, assess2, z2, _h2, _asm2, sc2 = _confirmatory_fixture(tmp_path, "p0_01_sib")
    z2_sib = g2.add_node(logical_id=z2.logical_id, payload={"split": "test_v1", "rev": 2})
    search_sib = g2.add_node(logical_id="Search_sib", payload={"mode": "exploratory"})
    g2.add_edge(search_sib.id, z2_sib.id, "used", role="selection", scope=sc2)

    res2 = cs.evaluate_statistical_lens(g2, assess2.id)
    assert res2["selection_clean"] is False
    assert res2["premise_eligible"] is False

    assert cs.scope_overlap("unknown", "test") == "unknown"
    assert cs.scope_overlap({}, {}) == "unknown"
    assert cs.scope_overlap({"x": [1, 3]}, {"x": 2}) == "yes"
    assert cs.scope_overlap({"x": [1, 3]}, {"x": 5}) == "no"
    assert cs.scope_overlap("*", {"x": 1}) == "yes"


def test_p0_02_strict_eligibility_missing_evidence_failed_asm_and_unknown_corr(tmp_path: Path) -> None:
    # Missing evidence node ID
    g1, assess1, _ev1, _h1, _asm1, sc1 = _confirmatory_fixture(tmp_path, "p0_02_miss")
    g1.add_edge(assess1.id, "0" * 64, "used", role="evidence", scope=sc1)
    r1 = cs.evaluate_statistical_lens(g1, assess1.id)
    assert r1["premise_eligible"] is False
    assert "EVIDENCE_NODE_MISSING" in json.dumps(r1["reasons"])

    # Assumptions with status="failed" or "refuted" must fail strict allowlist
    for bad_status in ("failed", "refuted"):
        g, assess, _ev, _h, _asm, sc = _confirmatory_fixture(tmp_path, f"p0_02_{bad_status}")
        bad_a = g.add_node(logical_id=f"A_{bad_status}", payload={"status": bad_status})
        g.add_edge(assess.id, bad_a.id, "used", role="assumption", scope=sc)
        r = cs.evaluate_statistical_lens(g, assess.id)
        assert r["premise_eligible"] is False, bad_status

    # Unknown correlation model (blocks=1, per_block=11, rho=None)
    gc, ac, *_ = _confirmatory_fixture(
        tmp_path, "p0_02_corr", unit_hierarchy={"blocks": 1, "per_block": 11, "rho": None}
    )
    rc = cs.evaluate_statistical_lens(gc, ac.id)
    assert rc["premise_eligible"] is False
    assert "UNKNOWN_CORRELATION_MODEL" in rc["reasons"]


def test_p0_03_betting_cs_coverage_and_predictable_bet_bounds() -> None:
    # n=10 all-ones, lam=2, mu0=0.5, alpha=0.025 -> P(all 1s | mu=0.75) = 5.63% > 2.5%, so lower_cs <= 0.75
    res = cs.betting_e_process([1.0] * 10, 0.5, 2.0, alpha=0.025)
    assert res["lower_cs"] is not None and res["lower_cs"] <= 0.75

    # lam_i > 1/mu0 violates non-negative betting multiplier bound on [0, 1]
    with pytest.raises(ValueError, match="INVALID_PREDICTABLE_BET"):
        cs.betting_e_process([1.0] * 10, 0.5, 2.1, alpha=0.025)


def test_p0_04_final_e_criterion_and_indexed_loo_lam(tmp_path: Path) -> None:
    # [1]*10 + [0]*3 crosses max_e=57.665 but falls back to final_e=7.208 < 40
    g1, a1, *_ = _confirmatory_fixture(tmp_path, "p0_04_drop", observations=[1.0] * 10 + [0.0] * 3)
    r1 = cs.evaluate_statistical_lens(g1, a1.id)
    assert r1["premise_eligible"] is False
    assert r1["statistical_rejection"] is False
    b1 = cs.betting_e_process([1.0] * 10 + [0.0] * 3, 0.5, 1.0, alpha=0.025)
    assert b1["ever_rejected"] is True and b1["rejected"] is False

    # Non-constant lam sequence drops matching index i -> E_loo = 2^5 = 32 < 40
    g2, a2, *_ = _confirmatory_fixture(
        tmp_path, "p0_04_lam", observations=[1.0] * 7, lam=[2.0, 2.0, 2.0, 2.0, 2.0, 2.0, 0.0]
    )
    r2 = cs.evaluate_statistical_lens(g2, a2.id)
    assert math.isclose(r2["loo_min_e"], 32.0, rel_tol=1e-6)
    assert r2["fragile"] is True
    assert r2["premise_eligible"] is False


def test_p0_05_active_context_tiny_and_zero_budgets_fail_closed(tmp_path: Path) -> None:
    g = cg.ContextGraph(tmp_path / "p0_05")
    for budget in (0, 1):
        pack = cl.build_active_context(g, max_tokens=budget)
        assert pack["coverage"] == "incomplete"
        assert pack["decision_allowed"] is False

    g.add_node(logical_id="U1", payload={"status": "unknown", "statement": "First unresolved pivot claim"})
    g.add_node(logical_id="U2", payload={"status": "unknown", "statement": "Second unresolved pivot claim"})
    # Lock cross-module status allowlist check when an assumption node is referenced by an assessment
    asm_u = g.add_node(logical_id="A_unv", payload={"status": "unverified", "statement": "Unverified assumption"})
    act_u = g.add_node(logical_id="Act_u", payload={"outcome": "supported", "basis": "DETERMINISTIC"})
    g.add_edge(act_u.id, asm_u.id, "used", role="assumption")
    tight = cl.build_active_context(g, max_tokens=24)
    assert tight["omitted_count"] >= 1
    assert tight["coverage"] == "incomplete"
    assert tight["decision_allowed"] is False


def test_p0_06_default_queries_unlimited_over_10k_nodes(tmp_path: Path) -> None:
    assert inspect.signature(cg.ContextGraph.list_nodes).parameters["limit"].default is None
    assert inspect.signature(cg.ContextGraph.find_edges).parameters["limit"].default is None

    g = cg.ContextGraph(tmp_path / "p0_06")
    with g.batch():
        for i in range(10000):
            g.add_node(logical_id=f"N_{i}", payload={"i": i}, recorded_at="2027-01-01T00:00:00.000Z")
        last = g.add_node(logical_id="N_10000_unk", payload={"status": "unknown", "statement": "Tail unknown"})

    nodes = g.list_nodes()
    assert len(nodes) == 10001
    assert nodes[-1].id == last.id
    pack = cl.build_active_context(g, max_tokens=1000)
    assert "nodes=10001" in pack["rendered"]
    prov = ca.export_prov_json(g)
    assert prov["manifest"]["exported_objects"] == 10001


def test_p0_07_lean_obligations_rejects_missing_receipt_sorry_blob_and_unverified_asm(tmp_path: Path) -> None:
    g = cg.ContextGraph(tmp_path / "p0_07")
    hello_blob = g.store_blob(b"hello")
    lean_blob = g.store_blob(b"theorem t_ok : True := by trivial\n")
    u_asm = g.add_node(logical_id="A_open", payload={"kind": "assumption", "status": "unverified"})

    p_miss = g.add_node(
        logical_id="P_miss",
        payload={"kind": "proposition", "formal": {"language": "lean4", "status": "verified", "sorry_count": 0, "expression": "theorem a : True", "receipt_ref": "missing"}},
    )
    p_nosorry = g.add_node(
        logical_id="P_nosorry",
        payload={"kind": "proposition", "formal": {"language": "lean4", "status": "verified", "expression": "theorem b : True", "receipt_ref": lean_blob}},
    )
    p_hello = g.add_node(
        logical_id="P_hello",
        blob_ref=hello_blob,
        payload={"kind": "proposition", "formal": {"language": "lean4", "status": "verified", "sorry_count": 0, "expression": "theorem c : True"}},
    )
    p_unver_asm = g.add_node(
        logical_id="P_uasm",
        blob_ref=lean_blob,
        payload={"kind": "proposition", "formal": {"language": "lean4", "status": "verified", "sorry_count": 0, "expression": "theorem d : True"}},
    )
    g.add_edge(p_unver_asm.id, u_asm.id, "used", role="assumption")

    res = ca.export_lean_obligations(g)
    assert res["manifest"]["overall"] == "BLOCKED"
    assert res["artifact"]["verified_receipts"] == []
    open_ids = {o["id"] for o in res["artifact"]["open_obligations"]}
    assert {p_miss.id, p_nosorry.id, p_hello.id, p_unver_asm.id} <= open_ids


def test_p1_01_02_verify_integrity_and_unicode_jsonl(tmp_path: Path) -> None:
    # P1-02: U+2028 / U+2029 must survive JSONL rebuild_sqlite()
    g_uni = cg.ContextGraph(tmp_path / "p1_02")
    n_uni = g_uni.add_node(logical_id="U_sep", payload={"text": "a\u2028b\u2029c"})
    g_uni.rebuild_sqlite()
    got = g_uni.get_node(n_uni.id)
    assert got is not None and got.payload["text"] == "a\u2028b\u2029c"

    # P1-01: tampered snapshot node_seq, out-of-range span, and dangling edge caught by verify_integrity()
    g = cg.ContextGraph(tmp_path / "p1_01")
    n1 = g.add_node(logical_id="N1", raw_bytes=b"abc")
    n2 = g.add_node(logical_id="N2", payload={"v": 2})
    g.add_edge(n2.id, n1.id, "derived_from")
    snap = g.pin_snapshot("clean")
    g.add_node(logical_id="N3", payload={"v": 3})

    # Tamper snapshot node_seq from 2 -> 3 keeping stale snapshot_id/digest
    snap_obj = json.loads(g.snapshots_path.read_text(encoding="utf-8").strip())
    snap_obj["node_seq"] = 3
    g.snapshots_path.write_text(json.dumps(snap_obj) + "\n", encoding="utf-8")

    # Inject out-of-range span node and dangling edge into JSONL
    bad_rec = {
        "logical_id": "N_badspan", "valid_time": "", "recorded_at": "2027-01-01T00:00:00.000Z",
        "media_type": "text/plain", "payload": None, "blob_ref": n1.blob_ref,
        "tags": [], "span": [0, 99], "attrs": {},
    }
    bad_rec["id"] = cg._node_id(bad_rec)
    bad_edge = {
        "src": "f" * 64, "dst": n1.id, "kind": "derived_from", "role": "",
        "scope": {}, "revision": 1, "recorded_at": "2027-01-01T00:00:00.000Z", "qualifiers": {},
    }
    bad_edge["id"] = cg._edge_id(bad_edge)
    with g.nodes_path.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(bad_rec) + "\n")
    with g.edges_path.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(bad_edge) + "\n")

    ver = g.verify_integrity()
    assert ver["ok"] is False
    joined = "\n".join(ver["errors"])
    assert "SNAPSHOT_HASH_MISMATCH" in joined
    assert "SPAN_OUT_OF_RANGE" in joined
    assert "DANGLING_EDGE_SRC" in joined
    with pytest.raises(ValueError, match="SNAPSHOT_HASH_MISMATCH"):
        g.list_nodes(snapshot=snap_obj)
    assert snap["node_seq"] == 2


def test_p1_03_04_05_06_lens_hardening(tmp_path: Path) -> None:
    # P1-03: string "false" must NOT coerce to True; stat rejection separated from deterministic
    g_dq = cg.ContextGraph(tmp_path / "p1_03")
    tgt = g_dq.add_node(logical_id="T", payload={"statement": "claim"})
    a_str = g_dq.add_node(logical_id="A_str", payload={"outcome": "refuted", "basis": "DETERMINISTIC", "assumptions_reviewed": "false"})
    g_dq.add_edge(a_str.id, tgt.id, "used", role="target")
    dq_str = cl.evaluate_duhem_quine(g_dq, a_str.id)
    assert dq_str["assumptions_reviewed"] is False
    assert dq_str["status"] == "REFUTED_MODULO"

    a_stat_noobs = g_dq.add_node(logical_id="A_sno", payload={"outcome": "refuted", "basis": "STATISTICAL", "assumptions_reviewed": True})
    g_dq.add_edge(a_stat_noobs.id, tgt.id, "used", role="target")
    assert cl.evaluate_duhem_quine(g_dq, a_stat_noobs.id)["status"] == "INCONCLUSIVE"

    # Verified statistical rejection -> REJECTED_AT_LEVEL (not REFUTED_UNDER_VERIFIED)
    g_st, a_st, *_ = _confirmatory_fixture(tmp_path, "p1_03_st", observations=[1.0] * 11, outcome="refuted", basis="STATISTICAL", assumptions_reviewed=True)
    dq_st = cl.evaluate_duhem_quine(g_st, a_st.id)
    assert dq_st["status"] == "REJECTED_AT_LEVEL"

    # P1-04: empty conflict set surfaced explicitly
    a_empty = g_dq.add_node(logical_id="A_empty", payload={"outcome": "inconclusive", "basis": "DETERMINISTIC"})
    hs = cl.minimal_conflict_hitting_sets(g_dq, [a_str.id, a_empty.id])
    assert hs["has_empty_conflict"] is True
    assert a_empty.id in hs["empty_conflict_ids"]

    # P1-05: multi-hop decision chain (D2 -> D1 -> H2, inserted out of order) + generated K -> W
    g_br = cg.ContextGraph(tmp_path / "p1_05")
    sc_br = {"setup": "bench_1"}
    cal = g_br.add_node(logical_id="Cal", payload={"status": "verified", "scope": sc_br})
    a_gen = g_br.add_node(logical_id="A_gen", payload={"outcome": "supported", "basis": "DETERMINISTIC", "scope": sc_br})
    k_ent = g_br.add_node(logical_id="K_ent", payload={"kind": "derived", "scope": sc_br})
    w_act = g_br.add_node(logical_id="W_act", payload={"outcome": "supported", "basis": "DETERMINISTIC", "scope": sc_br})
    h2 = g_br.add_node(logical_id="H2", payload={"statement": "Main", "scope": sc_br})
    d1 = g_br.add_node(logical_id="D1", payload={"statement": "Decision 1", "scope": sc_br})
    d2 = g_br.add_node(logical_id="D2", payload={"statement": "Decision 2", "scope": sc_br})
    g_br.add_edge(d2.id, d1.id, "used", role="premise", scope=sc_br)
    g_br.add_edge(d1.id, h2.id, "used", role="premise", scope=sc_br)
    g_br.add_edge(a_gen.id, cal.id, "used", role="calibration", scope=sc_br)
    g_br.add_edge(a_gen.id, h2.id, "used", role="target", scope=sc_br)
    g_br.add_edge(a_gen.id, k_ent.id, "generated", role="output", scope=sc_br)
    g_br.add_edge(w_act.id, k_ent.id, "used", role="evidence", scope=sc_br)
    br = cl.compute_blast_radius(g_br, cal.id, scope=sc_br)
    assert br["node_states"][d1.id] == "INVALIDATED"
    assert br["node_states"][d2.id] == "INVALIDATED"
    assert br["node_states"][w_act.id] != "UNAFFECTED"

    # P1-06: physical gain [1.0, 1.0] re-confirming original H1/H2 yields RECOMPUTE, not INVALIDATED/REOPEN_CANDIDATE
    g_rc = cg.ContextGraph(tmp_path / "p1_06")
    sc = {"setup": "bench_1"}
    gain = g_rc.add_node(logical_id="Gain", payload={"interval": [1.0, 1.0], "status": "verified", "scope": sc})
    o1 = g_rc.add_node(logical_id="O1", payload={"value": 12.0, "kind": "observation"})
    h1 = g_rc.add_node(logical_id="H1", payload={"constraint": "x <= 10"})
    h2_rc = g_rc.add_node(logical_id="H2", payload={"constraint": "x > 10"})
    ah1 = g_rc.add_node(logical_id="Ah1", payload={"outcome": "refuted", "basis": "DETERMINISTIC", "scope": sc})
    ah2 = g_rc.add_node(logical_id="Ah2", payload={"outcome": "supported", "basis": "DETERMINISTIC", "scope": sc})
    for a_nd, tgt_nd in ((ah1, h1), (ah2, h2_rc)):
        g_rc.add_edge(a_nd.id, tgt_nd.id, "used", role="target", scope=sc)
        g_rc.add_edge(a_nd.id, o1.id, "used", role="evidence", scope=sc)
        g_rc.add_edge(a_nd.id, gain.id, "used", role="assumption", scope=sc)
    br_rc = cl.compute_blast_radius(g_rc, gain.id, scope=sc, revision_payload={"gain_interval": [1.0, 1.0], "error_bound": 0.0})
    assert br_rc["proposition_states"][h1.id]["state"] == "RECOMPUTE"
    assert br_rc["proposition_states"][h2_rc.id]["state"] == "RECOMPUTE"


def test_p1_07_08_09_10_adapters_hardening(tmp_path: Path) -> None:
    # P1-07: single IDENTIFIED node without causal edges/DAG stays BLOCKED
    g_c = cg.ContextGraph(tmp_path / "p1_07")
    g_c.add_node(logical_id="FakeId", payload={"causal_status": "IDENTIFIED"})
    c_res = ca.export_causal_stub(g_c)
    assert c_res["manifest"]["overall"] == "BLOCKED" and c_res["artifact"] is None

    # P1-08: PROV-JSON and RO-Crate preserve derived_from + attrs and report SIDECAR (not EXACT)
    g_m = cg.ContextGraph(tmp_path / "p1_08")
    src = g_m.add_node(logical_id="Src", payload={"v": 1}, attrs={"unit": "mV"})
    dst = g_m.add_node(logical_id="Dst", payload={"v": 2}, attrs={"unit": "mV"})
    g_m.add_edge(dst.id, src.id, "derived_from", role="selection")
    prov = ca.export_prov_json(g_m)
    assert prov["manifest"]["overall"] == "SIDECAR"
    assert prov["artifact"]["entity"][src.id]["rds:attrs"] == {"unit": "mV"}
    roc = ca.export_ro_crate(g_m)
    assert roc["manifest"]["overall"] == "SIDECAR"
    dst_ld = next(it for it in roc["artifact"]["@graph"] if it["@id"] == f"#{dst.id}")
    assert dst_ld["rds:attrs"] == {"unit": "mV"}
    assert {"@id": f"#{src.id}"} in dst_ld["isBasedOn"]

    # P1-09 & P1-10: idempotent re-import + malformed [] / bad JSON / non-UTF-8 factsheets don't crash
    tk = tmp_path / "tk_hard"
    (tk / "factsheets").mkdir(parents=True)
    (tk / "traces").mkdir(parents=True)
    (tk / "factsheets" / "001_good.json").write_text(json.dumps({"trace_id": "001", "slug": "ok", "dead_ends": []}), encoding="utf-8")
    (tk / "traces" / "001_good.md").write_bytes(b"# Good\n")
    (tk / "factsheets" / "002_list.json").write_text("[]", encoding="utf-8")
    (tk / "factsheets" / "003_badjson.json").write_text("{", encoding="utf-8")
    (tk / "factsheets" / "004_badutf8.json").write_bytes(b"\xff\xfe")

    g_tk = cg.ContextGraph(tmp_path / "p1_09")
    imp1 = ca.import_tracekb_dir(g_tk, tk)
    assert len(imp1["errors"]) == 3
    err_files = {e["file"] for e in imp1["errors"]}
    assert err_files == {"002_list.json", "003_badjson.json", "004_badutf8.json"}
    assert len(g_tk.get_nodes_by_logical_id("trace:001")) == 1
    n1, e1 = len(g_tk.list_nodes()), len(g_tk.find_edges())

    imp2 = ca.import_tracekb_dir(g_tk, tk)
    assert imp2["nodes_created"] == 0 and imp2["edges_created"] == 0
    assert imp2["reused_nodes"] >= 1
    assert len(g_tk.list_nodes()) == n1 and len(g_tk.find_edges()) == e1


def test_p1_11_cli_missing_node_exits_2(tmp_path: Path) -> None:
    gdir = tmp_path / "p1_11_cli"
    cli = [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(ROOT / "scripts" / "rds_cli.py"), "memory", "graph"]
    init = subprocess.run([*cli, "init", "-g", str(gdir)], capture_output=True, text=True, encoding="utf-8", check=False)
    assert init.returncode == 0

    ae = subprocess.run(
        [*cli, "add-edge", "-g", str(gdir), "--src", "missing_a", "--dst", "missing_b", "--kind", "derived_from"],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert ae.returncode == 2
    ae_json = json.loads(ae.stderr)
    assert ae_json["ok"] is False and ae_json["error"] == "NODE_NOT_FOUND"

    st = subprocess.run(
        [*cli, "stats", "-g", str(gdir), "--assessment", "missing_assess"],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert st.returncode == 2
    st_json = json.loads(st.stderr)
    assert st_json["ok"] is False and st_json["error"] == "ASSESSMENT_NOT_FOUND"


def test_p1_12_13_single_unit_loo_and_alpha_family_tracking(tmp_path: Path) -> None:
    # P1-12: single-unit assessment must not raise TypeError
    g1, a1, *_ = _confirmatory_fixture(tmp_path, "p1_12", observations=[1.0])
    r1 = cs.evaluate_statistical_lens(g1, a1.id)
    assert r1["fragile"] is True
    assert r1["premise_eligible"] is False
    assert r1["loo_min_e"] is None

    # P1-13: duplicate test_index and missing test_index inside confirmatory test_family fail closed
    g2, a_untracked, *_ = _confirmatory_fixture(tmp_path, "p1_13_u", test_family="fam1")
    r_un = cs.evaluate_statistical_lens(g2, a_untracked.id)
    assert r_un["premise_eligible"] is False
    assert "ALPHA_BUDGET_UNTRACKED" in json.dumps(r_un["reasons"])

    g3, a_f1, ev3, h3, asm3, sc3 = _confirmatory_fixture(tmp_path, "p1_13_d", test_family="fam1", test_index=1)
    a_f2 = g3.add_node(
        logical_id="Assess_dup",
        payload={
            "mode": "confirmatory", "observations": [1.0] * 11, "mu0": 0.5, "lam": 1.0,
            "alpha": 0.025, "scope": sc3, "test_family": "fam1", "test_index": 1,
        },
    )
    g3.add_edge(a_f2.id, h3.id, "used", role="target", scope=sc3)
    g3.add_edge(a_f2.id, ev3.id, "used", role="confirmation", scope=sc3)
    g3.add_edge(a_f2.id, asm3.id, "used", role="assumption", scope=sc3)
    r_dup = cs.evaluate_statistical_lens(g3, a_f2.id)
    assert r_dup["premise_eligible"] is False
    assert "DUPLICATE_TEST_INDEX" in json.dumps(r_dup["reasons"])
    assert a_f1.id in json.dumps(r_dup["reasons"])


# --- Final Closure Regressions (13 blockers from #261 / #265) ---


def test_closure_new_p0_01_correlated_repeats_require_block_aggregation(tmp_path: Path) -> None:
    g, assess, *_ = _confirmatory_fixture(
        tmp_path,
        "cl_new_p0_01",
        observations=[1.0] * 11,
        unit_hierarchy={"blocks": 1, "per_block": 11, "rho": 1.0},
    )
    res = cs.evaluate_statistical_lens(g, assess.id)
    assert res["premise_eligible"] is False
    assert res["e_value"] is None and res["loo_min_e"] is None
    assert "CORRELATED_REPEATS_REQUIRE_BLOCK_AGGREGATION" in res["reasons"]


def test_closure_p0_01_02_03_lineage_depth_empty_id_and_strict_lam(tmp_path: Path) -> None:
    # P0-01: hop-65 ancestor taint caught (no silent max_depth=64 cutoff)
    g, assess, z_node, _h, _asm, sc = _confirmatory_fixture(tmp_path, "cl_p0_01_hop65")
    cur = z_node
    with g.batch():
        for i in range(65):
            nxt = g.add_node(logical_id=f"Hop_{i + 1}", payload={"hop": i + 1})
            g.add_edge(cur.id, nxt.id, "derived_from", scope=sc)
            cur = nxt
        search = g.add_node(logical_id="Search_hop65", payload={"mode": "exploratory"})
        g.add_edge(search.id, cur.id, "used", role="selection", scope=sc)
    r65 = cs.evaluate_statistical_lens(g, assess.id)
    assert r65["selection_clean"] is False
    assert r65["premise_eligible"] is False

    # P0-02: get_node("") returns None; empty dst fails closed
    assert g.get_node("") is None
    assert g.get_node("   ") is None
    ge, ae, _ev, _he, _asme, sce = _confirmatory_fixture(tmp_path, "cl_p0_02_empty")
    ge.add_edge(ae.id, "", "used", role="evidence", scope=sce)
    re_ = cs.evaluate_statistical_lens(ge, ae.id)
    assert re_["premise_eligible"] is False
    assert "EVIDENCE_NODE_MISSING" in json.dumps(re_["reasons"])

    # P0-03: strict 0 <= lam <= 1/mu0 (rejects 2.0000000000005 > 1/0.5)
    with pytest.raises(ValueError, match="INVALID_PREDICTABLE_BET"):
        cs.betting_e_process([1.0] * 10, 0.5, 2.0000000000005, alpha=0.025)


def test_closure_p1_01_13_new_p1_01_sqlite_tamper_unpersisted_idx_and_batch_atomicity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # P1-01: direct SQLite raw_json tampering caught by verify_integrity()
    g = cg.ContextGraph(tmp_path / "cl_p1_01")
    n1 = g.add_node(logical_id="N1", payload={"val": 1})
    with sqlite3.connect(str(g.sqlite_path)) as conn:
        tampered = {**n1.to_dict(), "payload": {"val": 999}}
        conn.execute("UPDATE nodes SET raw_json = ? WHERE id = ?", (json.dumps(tampered), n1.id))
        conn.commit()
    ver = g.verify_integrity()
    assert ver["ok"] is False
    assert ver["errors"]

    # P1-13: two unindexed same-family confirmatory assessments passing runtime test_index=1 both fail
    g_fam, a1, ev, h, asm, sc = _confirmatory_fixture(tmp_path, "cl_p1_13", test_family="fam_rt")
    a2 = g_fam.add_node(
        logical_id="Assess_rt2",
        payload={
            "mode": "confirmatory", "observations": [1.0] * 11, "mu0": 0.5, "lam": 1.0,
            "alpha": 0.025, "scope": sc, "test_family": "fam_rt",
        },
    )
    g_fam.add_edge(a2.id, h.id, "used", role="target", scope=sc)
    g_fam.add_edge(a2.id, ev.id, "used", role="confirmation", scope=sc)
    g_fam.add_edge(a2.id, asm.id, "used", role="assumption", scope=sc)
    for aid in (a1.id, a2.id):
        rr = cs.evaluate_statistical_lens(g_fam, aid, test_index=1)
        assert rr["premise_eligible"] is False
        assert any(r.startswith("ALPHA_BUDGET_UNPERSISTED_INDEX") for r in rr["reasons"])

    # NEW-P1-01: pin_snapshot() forbidden inside batch(); fsync failure rolls back SQLite & JSONL
    gb = cg.ContextGraph(tmp_path / "cl_new_p1_01")
    gb.add_node(logical_id="Base", payload={"v": 0})
    pre_nodes = len(gb.list_nodes())
    pre_size = gb.nodes_path.stat().st_size
    with pytest.raises(RuntimeError, match="CANNOT_PIN_SNAPSHOT_IN_BATCH"):
        with gb.batch():
            gb.pin_snapshot("bad")

    def _boom(_fd: int) -> None:
        raise OSError("simulated fsync failure")

    monkeypatch.setattr(os, "fsync", _boom)
    with pytest.raises(OSError, match="simulated fsync failure"):
        with gb.batch():
            gb.add_node(logical_id="ShouldRollback", payload={"v": 1})
    monkeypatch.undo()
    assert len(gb.list_nodes()) == pre_nodes
    assert gb.nodes_path.stat().st_size == pre_size
    assert gb.verify_integrity()["ok"] is True


def test_closure_p0_07_lean_requires_bound_checker_receipt(tmp_path: Path) -> None:
    g = cg.ContextGraph(tmp_path / "cl_p0_07")
    bad_lean_blob = g.store_blob(b"theorem bogus : False := by trivial\n")
    ok_src_blob = g.store_blob(b"theorem t_good : True := by trivial\n")
    ok_src_hex = ok_src_blob.split(":", 1)[1]
    hello_node = g.add_node(logical_id="FailedHello", payload={"status": "failed", "text": "hello"})

    p_raw = g.add_node(
        logical_id="P_raw_false",
        blob_ref=bad_lean_blob,
        payload={"kind": "proposition", "formal": {"language": "lean4", "status": "verified", "sorry_count": 0, "expression": "theorem bogus : False"}},
    )
    p_hello_ref = g.add_node(
        logical_id="P_hello_ref",
        payload={"kind": "proposition", "formal": {"language": "lean4", "status": "verified", "sorry_count": 0, "expression": "theorem x : True", "receipt_ref": hello_node.id}},
    )
    rcpt_mismatch = g.add_node(
        logical_id="Rcpt_wrong",
        payload={
            "receipt_kind": "lean4_checker_receipt", "checker": "lean4", "status": "verified",
            "exit_code": 0, "sorry_count": 0, "obligation_id": "OTHER_PROP", "source_sha256": ok_src_hex,
        },
    )
    p_mismatch = g.add_node(
        logical_id="P_mismatch",
        blob_ref=ok_src_blob,
        payload={"kind": "proposition", "formal": {"language": "lean4", "status": "verified", "sorry_count": 0, "expression": "theorem t_good : True", "receipt_ref": rcpt_mismatch.id}},
    )
    rcpt_valid = g.add_node(
        logical_id="Rcpt_ok",
        payload={
            "receipt_kind": "lean4_checker_receipt", "checker": "lean4", "status": "verified",
            "exit_code": 0, "sorry_count": 0, "obligation_id": "P_bound_ok", "source_sha256": ok_src_hex,
        },
    )
    p_valid = g.add_node(
        logical_id="P_bound_ok",
        blob_ref=ok_src_blob,
        payload={"kind": "proposition", "formal": {"language": "lean4", "status": "verified", "sorry_count": 0, "expression": "theorem t_good : True", "receipt_ref": rcpt_valid.id}},
    )

    res = ca.export_lean_obligations(g)
    verified_ids = {v["id"] for v in res["artifact"]["verified_receipts"]}
    open_ids = {o["id"] for o in res["artifact"]["open_obligations"]}
    assert verified_ids == {p_valid.id}
    assert {p_raw.id, p_hello_ref.id, p_mismatch.id} <= open_ids
    assert res["manifest"]["overall"] == "PARTIAL"


def test_closure_p1_03_05_08_10_11_remaining_blockers(tmp_path: Path) -> None:
    # P1-03: Duhem-Quine must NOT emit REJECTED_AT_LEVEL when evidence is missing/dangling
    g_dq, a_dq, _ev, _h, _asm, sc = _confirmatory_fixture(
        tmp_path, "cl_p1_03", outcome="refuted", basis="STATISTICAL", assumptions_reviewed=True
    )
    g_dq.add_edge(a_dq.id, "e" * 64, "used", role="evidence", scope=sc)
    assert cs.evaluate_statistical_lens(g_dq, a_dq.id)["premise_eligible"] is False
    assert cl.evaluate_duhem_quine(g_dq, a_dq.id)["status"] != "REJECTED_AT_LEVEL"

    # P1-05: Blast Radius lattice join is insertion-order independent (unknown before explicit -> still INVALIDATED)
    sc_br = {"setup": "bench_1"}
    results = []
    for order in ("unk_first", "yes_first"):
        gb = cg.ContextGraph(tmp_path / f"cl_p1_05_{order}")
        root = gb.add_node(logical_id="Root", payload={"scope": sc_br})
        mid = gb.add_node(logical_id="Mid", payload={"kind": "derived"})
        act = gb.add_node(logical_id="Act", payload={"outcome": "supported", "basis": "DETERMINISTIC", "scope": sc_br})
        tgt = gb.add_node(logical_id="Tgt", payload={"statement": "Claim"})
        e_unk = (mid.id, root.id, "derived_from", {"role": "input", "scope": {}})
        e_yes = (mid.id, root.id, "derived_from", {"role": "calibration", "scope": sc_br})
        for s, d, k, kw in ((e_unk, e_yes) if order == "unk_first" else (e_yes, e_unk)):
            gb.add_edge(s, d, k, **kw)
        gb.add_edge(act.id, mid.id, "used", role="evidence", scope=sc_br)
        gb.add_edge(act.id, tgt.id, "used", role="target", scope=sc_br)
        results.append(cl.compute_blast_radius(gb, root.id, scope=sc_br)["node_states"][act.id])
    assert results == ["INVALIDATED", "INVALIDATED"]

    # P1-08: RO-Crate preserves tags, edge revision, and qualifiers and marks SIDECAR
    gm = cg.ContextGraph(tmp_path / "cl_p1_08")
    n_a = gm.add_node(logical_id="A", tags=("alpha", "raw"))
    n_b = gm.add_node(logical_id="B", tags=("beta",))
    gm.add_edge(n_b.id, n_a.id, "derived_from", revision=3, qualifiers={"method": "parse_v3"})
    roc = ca.export_ro_crate(gm)
    assert roc["manifest"]["overall"] == "SIDECAR"
    b_ld = next(it for it in roc["artifact"]["@graph"] if it["@id"] == f"#{n_b.id}")
    assert b_ld["rds:tags"] == ["beta"]
    assert b_ld["rds:edge_metadata"][0]["revision"] == 3
    assert b_ld["rds:edge_metadata"][0]["qualifiers"] == {"method": "parse_v3"}

    # P1-10: valid JSON object with integer tags / non-iterable dead_ends quarantined cleanly
    tk = tmp_path / "cl_p1_10_tk"
    (tk / "factsheets").mkdir(parents=True)
    (tk / "factsheets" / "001_badtypes.json").write_text(
        json.dumps({"trace_id": "001", "tags": 123, "dead_ends": 456}), encoding="utf-8"
    )
    (tk / "factsheets" / "002_good.json").write_text(
        json.dumps({"trace_id": "002", "slug": "good"}), encoding="utf-8"
    )
    gtk = cg.ContextGraph(tmp_path / "cl_p1_10_g")
    imp = ca.import_tracekb_dir(gtk, tk)
    assert any(e["file"] == "001_badtypes.json" for e in imp["errors"])
    assert len(gtk.get_nodes_by_logical_id("trace:002")) == 1

    # P1-11: CLI unregistered flag & empty IDs emit structured JSON + exit 2
    gdir = tmp_path / "cl_p1_11_cli"
    cli = [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(ROOT / "scripts" / "rds_cli.py"), "memory", "graph"]
    assert subprocess.run([*cli, "init", "-g", str(gdir)], capture_output=True, text=True, check=False).returncode == 0
    bad_flag = subprocess.run([*cli, "blast", "--taint", "missing", "-g", str(gdir)], capture_output=True, text=True, encoding="utf-8", check=False)
    assert bad_flag.returncode == 2
    bf_json = json.loads(bad_flag.stderr)
    assert bf_json["ok"] is False and bf_json["error"] == "CLI_USAGE_ERROR"
    blank_edge = subprocess.run([*cli, "add-edge", "--src", "", "--dst", "", "--kind", "derived_from", "-g", str(gdir)], capture_output=True, text=True, encoding="utf-8", check=False)
    assert blank_edge.returncode == 2
    be_json = json.loads(blank_edge.stderr)
    assert be_json["ok"] is False and be_json["error"] == "NODE_NOT_FOUND"


def test_closure_final_5_edge_cases(tmp_path: Path) -> None:
    # 1. NEW-P0-01: partial unit_hierarchy (missing blocks / missing per_block / missing rho)
    for idx, uh in enumerate(({"per_block": 12, "rho": 1}, {"blocks": 1, "rho": 1}, {"per_block": 12})):
        g_uh, a_uh, *_ = _confirmatory_fixture(
            tmp_path, f"f5_uh_{idx}", observations=[1.0] * 12, unit_hierarchy=uh
        )
        r_uh = cs.evaluate_statistical_lens(g_uh, a_uh.id)
        assert r_uh["premise_eligible"] is False, uh
        assert r_uh["e_value"] is None and r_uh["loo_min_e"] is None, uh

    # 2. P1-01: tampered SQLite indexed column caught on get_nodes_by_logical_id("bad")
    g_sq = cg.ContextGraph(tmp_path / "f5_sq")
    g_sq.add_node(logical_id="orig_lid", payload={"v": 1})
    with sqlite3.connect(str(g_sq.sqlite_path)) as conn:
        conn.execute("UPDATE nodes SET logical_id = 'bad' WHERE logical_id = 'orig_lid'")
        conn.commit()
    with pytest.raises(ValueError, match="SQLITE_INDEX_MISMATCH"):
        g_sq.get_nodes_by_logical_id("bad")

    # 3. P1-13: runtime test_index=True and 1.0 rejected against persisted test_index=1
    g_idx, a_idx, *_ = _confirmatory_fixture(tmp_path, "f5_idx", test_family="fam_strict", test_index=1)
    for bad_rt in (True, 1.0):
        r_rt = cs.evaluate_statistical_lens(g_idx, a_idx.id, test_index=bad_rt)  # type: ignore[arg-type]
        assert r_rt["premise_eligible"] is False, bad_rt
        assert any(r.startswith("TEST_INDEX_OVERRIDE_MISMATCH") for r in r_rt["reasons"])

    # 4. P0-07: receipt with conflicting obligation_id/proposition_id cannot certify matching theorem
    g_ln = cg.ContextGraph(tmp_path / "f5_ln")
    src_b = g_ln.store_blob(b"theorem good : True := by trivial\n")
    src_hex = src_b.split(":", 1)[1]
    rcpt_conflict = g_ln.add_node(
        logical_id="Rcpt_Q",
        payload={
            "receipt_kind": "lean4_checker_receipt", "checker": "lean4", "status": "verified",
            "exit_code": 0, "sorry_count": 0,
            "obligation_id": "Q", "proposition_id": "Q", "theorem": "good", "source_sha256": src_hex,
        },
    )
    p_p = g_ln.add_node(
        logical_id="P",
        blob_ref=src_b,
        payload={
            "kind": "proposition",
            "formal": {
                "language": "lean4", "status": "verified", "sorry_count": 0,
                "theorem": "good", "expression": "theorem good : True", "receipt_ref": rcpt_conflict.id,
            },
        },
    )
    lean = ca.export_lean_obligations(g_ln)
    assert lean["artifact"]["verified_receipts"] == []
    assert p_p.id in {o["id"] for o in lean["artifact"]["open_obligations"]}

    # 5. P1-08: minimal RO-Crate node preserves recorded_at and reports SIDECAR honestly (not EXACT on dropped fields)
    g_ro = cg.ContextGraph(tmp_path / "f5_ro")
    n_min = g_ro.add_node(logical_id="u", payload={}, recorded_at="2027-01-01T00:00:00.000Z")
    roc = ca.export_ro_crate(g_ro)
    item = next(it for it in roc["artifact"]["@graph"] if it["@id"] == f"#{n_min.id}")
    assert item["dateCreated"] == "2027-01-01T00:00:00.000Z"
    assert item["rds:recorded_at"] == "2027-01-01T00:00:00.000Z"
    assert roc["manifest"]["overall"] == "SIDECAR"
