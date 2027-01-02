"""Contract tests for RDS v8 Invariant I6 (TraceKB Privacy/Speed & Dual-Loop Looped-RSI).

Covers:
1. `rds/memory/tracekb.py`: `<50ms` recall, zero hardcoded private paths in source, stitched Codex
   `session_id` anchoring, and 12-domain bucket classification.
2. `rds/solve/zero_to_one.py` (`C_task`): all-branch `E_r` incl. zero-reward, scope protection,
   `>=10`-probe behavioral replay (rejects no-op diffs), and `s_cand >= s_cur` acceptance.
3. `rds/memory/consolidate.py` (`C_imp`): `>=2`-domain generalization check, `SimulationReceipt`
   (`20/20`, `0.0%` classic FP, NO direct import of `rds.solve.sim`), exact App C.5 `(V_n, Q_n)`
   dominance + simplicity tie rule, and `<60%` patch-rate / 2-stall auto-rollback.
"""

from __future__ import annotations

import ast
import importlib
import json
import re
import time
from pathlib import Path
from typing import Any

LOCAL_PATH_RE = re.compile(r"[A-Za-z]:[/\\](?:Users|Myfile|ALL IN AI)")
DRIVE_TRACEKB_RE = re.compile(r"[A-Za-z]:[/\\]+reasoning-trace-kb", re.I)

EXPECTED_12_DOMAINS = {
    "proj-alpha", "RDS", "proj-beta", "proj-gamma", "Proofline", "proj-delta",
    "proj-epsilon", "proj-zeta", "proj-eta", "Theory-KB", "proj-theta", "Obelisk",
}


def ref_accept_improver(
    *,
    v_cand: float,
    q_cand: float,
    v_cur: float,
    q_cur: float,
    loc_cand: int,
    loc_cur: int,
    sim_passed: bool,
    classic_fp: float,
    domain_count: int,
) -> tuple[bool, str]:
    """Exact App C.5 `(V_n, Q_n)` dominance + simplicity tie rule + >=2-domain gate."""
    if not sim_passed or classic_fp > 0.0:
        return False, "sim_gate_failed"
    if domain_count < 2:
        return False, "insufficient_domains"
    if v_cand < v_cur or q_cand < q_cur:
        return False, "dominated"
    if v_cand == v_cur and q_cand == q_cur and loc_cand > loc_cur:
        return False, "tie_more_complex"
    return True, "accepted"


def ref_should_rollback(*, patch_rate_after: float, patch_rate_before: float, stalled_rounds: int) -> bool:
    """Exact App C.5 late-degradation rollback rule (<60% patch rate or 2 stalled rounds)."""
    if stalled_rounds >= 2:
        return True
    if patch_rate_before > 0.0 and patch_rate_after < 0.60 * patch_rate_before:
        return True
    return False


def test_reference_c_imp_dominance_and_rollback_math() -> None:
    assert ref_accept_improver(
        v_cand=0.8, q_cand=0.7, v_cur=0.8, q_cur=0.6,
        loc_cand=100, loc_cur=100, sim_passed=True, classic_fp=0.0, domain_count=2,
    )[0] is True
    # Simplicity tie: equal (V, Q) with smaller/equal LOC accepted, larger LOC rejected
    assert ref_accept_improver(
        v_cand=0.8, q_cand=0.7, v_cur=0.8, q_cur=0.7,
        loc_cand=90, loc_cur=100, sim_passed=True, classic_fp=0.0, domain_count=2,
    )[0] is True
    assert ref_accept_improver(
        v_cand=0.8, q_cand=0.7, v_cur=0.8, q_cur=0.7,
        loc_cand=110, loc_cur=100, sim_passed=True, classic_fp=0.0, domain_count=2,
    )[0] is False
    # Single-domain overfitting or classic FP > 0 rejected
    assert ref_accept_improver(
        v_cand=1.0, q_cand=1.0, v_cur=0.5, q_cur=0.5,
        loc_cand=50, loc_cur=100, sim_passed=True, classic_fp=0.0, domain_count=1,
    )[0] is False
    assert ref_accept_improver(
        v_cand=1.0, q_cand=1.0, v_cur=0.5, q_cur=0.5,
        loc_cand=50, loc_cur=100, sim_passed=True, classic_fp=0.05, domain_count=3,
    )[0] is False
    # Rollback boundaries
    assert ref_should_rollback(patch_rate_after=0.59, patch_rate_before=1.0, stalled_rounds=0) is True
    assert ref_should_rollback(patch_rate_after=0.60, patch_rate_before=1.0, stalled_rounds=0) is False
    assert ref_should_rollback(patch_rate_after=0.90, patch_rate_before=1.0, stalled_rounds=2) is True


def test_live_tracekb_privacy_speed_codex_stitch_and_12_domains(tmp_path: Path, monkeypatch) -> None:
    tkb = importlib.import_module("rds.memory.tracekb")
    src = Path(tkb.__file__).read_text(encoding="utf-8")

    # 1. Privacy: ZERO hardcoded local/private TraceKB paths in source
    assert not LOCAL_PATH_RE.search(src), "rds/memory/tracekb.py leaks a local filesystem path"
    assert not DRIVE_TRACEKB_RE.search(src), "rds/memory/tracekb.py hardcodes a drive-letter TraceKB path"

    # 2. Synthetic temp TraceKB root -> <50ms recall
    fake_kb = tmp_path / "kb"
    idx_dir = fake_kb / "index"
    idx_dir.mkdir(parents=True)
    dead_ends = [
        {"id": f"DE-{i:03d}", "domain": "proj-alpha", "mechanism_class": f"mech-{i}", "summary": f"Terminal pooling trap {i}"}
        for i in range(1, 51)
    ]
    (idx_dir / "dead_ends.jsonl").write_text("\n".join(json.dumps(r) for r in dead_ends) + "\n", encoding="utf-8")
    (idx_dir / "heuristics.jsonl").write_text(json.dumps({"id": "H-001", "summary": "Decouple roles before patching"}) + "\n", encoding="utf-8")
    (idx_dir / "primitives.jsonl").write_text(json.dumps({"id": "P-001", "summary": "Prefix fixed-point"}) + "\n", encoding="utf-8")
    (idx_dir / "traces.jsonl").write_text(json.dumps({"id": "T-001", "session_id": "codex_s1+codex_s2", "project": "RDS"}) + "\n", encoding="utf-8")

    monkeypatch.setenv("RDS_TRACEKB_ROOT", str(fake_kb))
    search_fn = getattr(tkb, "search_tracekb", None) or getattr(tkb, "search")
    t0 = time.perf_counter()
    res = search_fn("Terminal pooling", tracekb_root=fake_kb)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 50.0, f"TraceKB recall took {elapsed_ms:.2f}ms >= 50ms SLO"
    hits = res.get("hits", res) if isinstance(res, dict) else res
    assert len(hits) >= 1

    # 3. 12-domain bucket classification (synthetic private domains loaded via temp domains.json)
    classify_fn = getattr(tkb, "classify_project_bucket", None)
    if classify_fn is None:
        distill_mod = importlib.import_module("rds.memory.tracekb_distill")
        classify_fn = distill_mod.classify_project_bucket
        distill_src = Path(distill_mod.__file__).read_text(encoding="utf-8")
        assert not LOCAL_PATH_RE.search(distill_src) and not DRIVE_TRACEKB_RE.search(distill_src)

    custom_domains = {
        "proj-alpha": ["proj-alpha", "alpha-seq"],
        "proj-beta": ["proj-beta", "beta-mesh"],
        "proj-gamma": ["proj-gamma", "gamma-flow"],
        "proj-delta": ["proj-delta", "delta-kernel"],
        "proj-epsilon": ["proj-epsilon", "eps-array"],
        "proj-zeta": ["proj-zeta", "zeta-vit"],
        "proj-eta": ["proj-eta", "eta-pred"],
        "proj-theta": ["proj-theta", "theta-render"],
        "Proofline": ["proofline"],
        "Theory-KB": ["theory-kb"],
        "Obelisk": ["obelisk"],
    }
    (fake_kb / "domains.json").write_text(json.dumps(custom_domains), encoding="utf-8")

    samples = {
        "proj-alpha": "proj-alpha alpha-seq recurrence",
        "RDS": "research-direction-selector rds-v8",
        "proj-beta": "proj-beta beta-mesh compiler",
        "proj-gamma": "proj-gamma gamma-flow restoration",
        "Proofline": "proofline-v3 triton roofline",
        "proj-delta": "proj-delta delta-kernel sram",
        "proj-epsilon": "proj-epsilon eps-array geometry",
        "proj-zeta": "proj-zeta zeta-vit pruning",
        "proj-eta": "proj-eta eta-pred encoder",
        "Theory-KB": "Theory-KB phase transition proofs",
        "proj-theta": "proj-theta theta-render pipeline",
        "Obelisk": "obelisk fts5 telemetry",
    }
    # Pass root=fake_kb (or domains / domains_map / tracekb_root) per classify_project_bucket signature
    import inspect as _inspect
    sig = _inspect.signature(classify_fn)
    if "root" in sig.parameters:
        got_buckets = {classify_fn(label, root=fake_kb) for label in samples.values()}
    elif "domains" in sig.parameters:
        got_buckets = {classify_fn(label, domains=custom_domains) for label in samples.values()}
    elif "domains_map" in sig.parameters:
        got_buckets = {classify_fn(label, domains_map=custom_domains) for label in samples.values()}
    elif "tracekb_root" in sig.parameters:
        got_buckets = {classify_fn(label, tracekb_root=fake_kb) for label in samples.values()}
    else:
        got_buckets = {classify_fn(label) for label in samples.values()}
    assert len(got_buckets) == 12, f"Expected 12 distinct domain buckets from synthetic domains.json, got {len(got_buckets)}: {got_buckets}"
    # Verify public defaults + domains.json classify cleanly
    assert {
        classify_fn("research-direction-selector", root=fake_kb),
        classify_fn("proofline-v3", root=fake_kb),
        classify_fn("obelisk fts5", root=fake_kb),
    } == {"RDS", "Proofline", "Obelisk"}
    assert classify_fn("research-direction-selector") == "RDS"

    # 4. Stitched Codex session_id anchoring supported
    stitched_fn = getattr(tkb, "split_session_ids", None)
    if stitched_fn is not None:
        parts = stitched_fn("codex_aaa+codex_bbb")
        assert "codex_aaa" in parts and "codex_bbb" in parts


def test_live_c_task_zero_to_one_gate() -> None:
    z2o = importlib.import_module("rds.solve.zero_to_one")
    for sym in ("collect_round_evidence", "evaluate_task_consolidation"):
        assert hasattr(z2o, sym), f"rds.solve.zero_to_one missing {sym}"

    # All-branch E_r includes zero-reward / failed branches
    branches = [
        {"id": "b1", "delta": "d1", "reward": 0.0, "status": "failed", "belief": "x", "history": "h1"},
        {"id": "b2", "delta": "d2", "reward": 0.8, "status": "succeeded", "belief": "y", "history": "h2"},
    ]
    er = z2o.collect_round_evidence(branches)
    assert len(er) == 2, "C_task E_r must preserve zero-reward/failed branches"

    # Negative 1: protected improver edit rejected
    bad_scope = z2o.evaluate_task_consolidation(
        modified_files=["rds/memory/consolidate.py"],
        probes=[{"input": i, "cur_action": "a", "cand_action": "b"} for i in range(10)],
        s_cand=0.9,
        s_cur=0.8,
    )
    assert bad_scope["accepted"] is False

    # Negative 2: <10 probes or no-op behavioral replay rejected
    bad_noop = z2o.evaluate_task_consolidation(
        modified_files=["model/layer.py"],
        probes=[{"input": i, "cur_action": "a", "cand_action": "a"} for i in range(10)],
        s_cand=0.9,
        s_cur=0.8,
    )
    assert bad_noop["accepted"] is False

    bad_few = z2o.evaluate_task_consolidation(
        modified_files=["model/layer.py"],
        probes=[{"input": i, "cur_action": "a", "cand_action": "b"} for i in range(9)],
        s_cand=0.9,
        s_cur=0.8,
    )
    assert bad_few["accepted"] is False

    # Positive: valid scope, >=10 probes with behavioral diff, tie s_cand == s_cur accepted
    good = z2o.evaluate_task_consolidation(
        modified_files=["model/layer.py"],
        probes=[{"input": i, "cur_action": "a", "cand_action": "b" if i == 0 else "a"} for i in range(10)],
        s_cand=0.8,
        s_cur=0.8,
    )
    assert good["accepted"] is True


def test_live_c_imp_consolidate_acyclic_and_app_c5() -> None:
    cons = importlib.import_module("rds.memory.consolidate")
    src = Path(cons.__file__).read_text(encoding="utf-8")

    # Acyclic DAG check: rds/memory/consolidate.py MUST NOT import rds.solve.sim
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and "solve.sim" in node.module:
            raise AssertionError("rds.memory.consolidate must not import rds.solve.sim directly")
        if isinstance(node, ast.Import):
            for alias in node.names:
                if "solve.sim" in alias.name:
                    raise AssertionError("rds.memory.consolidate must not import rds.solve.sim directly")

    assert hasattr(cons, "assess_improver"), "rds.memory.consolidate missing assess_improver"
    assert hasattr(cons, "should_rollback_improver"), "rds.memory.consolidate missing should_rollback_improver"

    ok_receipt = {
        "ok": True,
        "episodes_passed": 20,
        "episodes_total": 20,
        "fpr_classic": 0.0,
        "classic_total": 10,
        "classic_fp_count": 0,
        "adversarial_total": 10,
        "adversarial_caught": 10,
        "unsr": 1.0,
        "suite_digest": "sha256:i6_suite",
    }
    bad_receipt = {"ok": False, "episodes_passed": 19, "episodes_total": 20, "fpr_classic": 0.05}
    ch = {"frozen_suite_digest": "sha256:i6_suite"}

    # Accepted when >=2 domains, sim 20/20 + 0% FP, (V_cand >= V_cur, Q_cand >= Q_cur)
    dec_ok = cons.assess_improver(
        candidate={"id": "imp_v2", "domains": ["proj-alpha", "RDS"], "loc": 100, "changed_paths": ["rds/memory/ctx_sig.py"]},
        receipt=ok_receipt,
        offspring={"v_cand": 0.8, "q_cand": 0.7, "v_cur": 0.8, "q_cur": 0.6, "loc_cur": 100},
        charter=ch,
    )
    assert dec_ok["accepted"] is True

    # Rejected on single domain or failed SimulationReceipt
    dec_1dom = cons.assess_improver(
        candidate={"id": "imp_1d", "domains": ["proj-alpha"], "loc": 90, "changed_paths": ["rds/memory/ctx_sig.py"]},
        receipt=ok_receipt,
        offspring={"v_cand": 1.0, "q_cand": 1.0, "v_cur": 0.5, "q_cur": 0.5, "loc_cur": 100},
        charter=ch,
    )
    assert dec_1dom["accepted"] is False

    dec_fp = cons.assess_improver(
        candidate={"id": "imp_fp", "domains": ["proj-alpha", "RDS"], "loc": 90, "changed_paths": ["rds/memory/ctx_sig.py"]},
        receipt=bad_receipt,
        offspring={"v_cand": 1.0, "q_cand": 1.0, "v_cur": 0.5, "q_cur": 0.5, "loc_cur": 100},
        charter=ch,
    )
    assert dec_fp["accepted"] is False

    # Late-degradation rollback (<60% patch rate or 2 stalled rounds)
    assert cons.should_rollback_improver(patch_rate_after=0.5, patch_rate_before=1.0, stalled_rounds=0) is True
    assert cons.should_rollback_improver(patch_rate_after=0.9, patch_rate_before=1.0, stalled_rounds=2) is True
    assert cons.should_rollback_improver(patch_rate_after=0.7, patch_rate_before=1.0, stalled_rounds=1) is False
