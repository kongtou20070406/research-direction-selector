"""Dual positive + negative tests for v8.28.13 Astra-vetted Option A epistemic guards."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _sub in (ROOT / "scripts", ROOT / "skills" / "research-gate" / "scripts"):
    if str(_sub) not in sys.path:
        sys.path.insert(0, str(_sub))

import data_shortcut_probe as dsp  # noqa: E402
import doctor  # noqa: E402
import program  # noqa: E402
import rds_cold_read  # noqa: E402
import rds_status  # noqa: E402
import rds_taste  # noqa: E402


# ── 1. Clinical Core, Skill Priors & Budgets ──────────────────────────────────

def test_epistemic_priors_docs_and_context_budgets() -> None:
    taste_path = ROOT / "skills" / "research-gate" / "references" / "scientific-taste.md"
    taste_txt = taste_path.read_text(encoding="utf-8-sig")
    assert "**Fidelity.** Judge the computation actually executed." in taste_txt
    assert "**Isolation before integration.** Change the proposed mechanism while holding unrelated stabilizers fixed." in taste_txt
    assert "**Symmetric stopping.** Bound further tuning of a demonstrated legacy ceiling." in taste_txt
    assert "Default to clean subtraction" not in taste_txt
    assert "Remove unsupported auxiliary components in dedicated ablations; preserve unrelated stabilizers when isolating a mechanism." in taste_txt

    # Compact Clinical Core must include all 3 operational rules AND stay <= 1380B UTF-8
    compact = rds_taste.build_taste_block(compact=True, anchor_limit=0)
    assert len(compact.encode("utf-8")) <= 1380
    assert "venue-tier anxiety" in compact
    assert "**Fidelity:**" in compact and "**Isolation before integration:**" in compact and "**Symmetric stopping:**" in compact

    # Primary-source aphorism parser still extracts primary quotes cleanly without misparsing the 3 bullets
    quotes = rds_taste.parse_aphorisms(taste_txt)
    authors = {q["author"] for q in quotes}
    assert {"Karl Popper", "Donald T. Campbell & Julian C. Stanley", "Richard P. Feynman"} <= authors
    assert not ({"Fidelity.", "Isolation before integration.", "Symmetric stopping."} & authors)

    skill_dir = ROOT / "skills" / "research-gate"
    skill_md = skill_dir / "SKILL.md"
    skill_txt = skill_md.read_text(encoding="utf-8-sig")
    assert "--degraded-from" in skill_txt and "--degraded-fallback" in skill_txt
    assert "--unmatched-stabilizers" in skill_txt
    assert "mechanism_isolation" in skill_txt and "system_integration" in skill_txt
    assert len(skill_txt.splitlines()) <= 60

    trig = json.loads((skill_dir / "triggers.json").read_text(encoding="utf-8-sig"))
    must_read_bytes = sum(len((skill_dir / rel).read_text(encoding="utf-8-sig").encode("utf-8")) for rel in trig["must_read"])
    assert must_read_bytes <= 12_288

    lead_ref = (ROOT / "skills" / "research-lead" / "references" / "plain-language-and-habits.md").read_text(encoding="utf-8-sig")
    assert 'evidence-supported ceilings (or "unknown")' in lead_ref
    assert "remaining uncertainties, incremental costs, and explicit stopping conditions" in lead_ref


# ── 2. seal_run_spec, Spec Inheritance & Full 9-Step Calibration Precedence ──

def test_seal_run_spec_backward_compat_validation_and_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Default seal omits empty degraded_from/stage keys (100% legacy hash compatibility)
    d_default = tmp_path / "run_default"
    s_def = program.seal_run_spec(
        d_default, run_id="r0", proposition="P1", pass_line=">=0.8", falsify_line="<0.5", repo_root=tmp_path,
    )
    assert s_def["ok"] is True
    assert "degraded_from" not in s_def["payload"] and "stage" not in s_def["payload"]
    assert program.verify_run_spec(d_default)["ok"] is True

    # Invalid stage raises ValueError
    with pytest.raises(ValueError, match="invalid stage"):
        program.seal_run_spec(
            tmp_path / "run_bad", run_id="rb", proposition="P1",
            pass_line=">=0.8", falsify_line="<0.5", stage="bogus_stage", repo_root=tmp_path,
        )

    # CLI seal-run writes degraded_from & stage and verifies cleanly
    d_cli = tmp_path / "run_cli"
    rc = program.main([
        "seal-run", "--out-dir", str(d_cli), "--run-id", "rc1", "--proposition", "P1",
        "--pass-line", ">=0.8", "--falsify-line", "<0.5", "--repo-root", str(tmp_path),
        "--degraded-from", "end_to_end", "--stage", "mechanism_isolation",
    ])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["payload"]["degraded_from"] == "end_to_end"
    assert out["payload"]["stage"] == "mechanism_isolation"
    assert program.verify_run_spec(d_cli)["ok"] is True


def test_calibrate_result_spec_inheritance_and_all_precedence_rules(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    # 1. Sealed degraded_from CANNOT be erased by omitting runtime degraded flags
    d_deg = tmp_path / "run_deg"
    program.seal_run_spec(
        d_deg, run_id="rd1", proposition="P1", pass_line=">=0.8", falsify_line="<0.5",
        degraded_from="end_to_end", stage="mechanism_isolation", repo_root=tmp_path,
    )
    res_inh = program.calibrate_result(met_pass_line=True, run_spec=d_deg)
    assert res_inh["ok"] is True
    assert res_inh["status"] == "unproven"
    assert res_inh["unproven_reason"] == "degraded_fallback"
    assert res_inh["positive_signal"] is False
    assert res_inh["claim_ceiling"] == "degraded_legacy_run_no_target_verdict"
    assert res_inh["control_action"] == "log_under_legacy_and_unblock_faithful_run"
    assert res_inh["degraded_fallback"] is True and res_inh["degraded_from"] == "end_to_end"
    assert res_inh["stage"] == "mechanism_isolation"

    # Tampered or missing run_spec Path fails closed (ok=False)
    missing_res = program.calibrate_result(met_pass_line=True, run_spec=tmp_path / "no_such_run")
    assert missing_res["ok"] is False and missing_res["status"] == "unproven" and missing_res["errors"]
    spec_f = d_deg / "run_spec.sealed.json"
    orig_blob = spec_f.read_text(encoding="utf-8")
    spec_f.write_text(orig_blob.replace("0.8", "0.1"), encoding="utf-8")
    tampered_res = program.calibrate_result(met_pass_line=True, run_spec=d_deg)
    assert tampered_res["ok"] is False and tampered_res["unproven_reason"] == "invalid_run_spec"

    # Pre-verified failed/malformed dict envelopes (e.g. verify_run_spec(tampered_dir)) MUST also fail closed
    tampered_env = program.verify_run_spec(d_deg)
    assert tampered_env["ok"] is False and isinstance(tampered_env.get("payload"), dict)
    env_fail = program.calibrate_result(met_pass_line=True, run_spec=tampered_env)
    assert env_fail["ok"] is False and env_fail["status"] == "unproven" and env_fail["unproven_reason"] == "invalid_run_spec"
    missing_env = program.verify_run_spec(tmp_path / "no_such_run")
    env_miss = program.calibrate_result(met_pass_line=True, run_spec=missing_env)
    assert env_miss["ok"] is False and env_miss["unproven_reason"] == "invalid_run_spec"
    for bad_env in (
        {"ok": "true", "payload": {"stage": "system_integration"}},
        {"ok": True, "payload": None},
        {"ok": True},
        {"payload": "not-a-dict"},
    ):
        r_bad_env = program.calibrate_result(met_pass_line=True, run_spec=bad_env)
        assert r_bad_env["ok"] is False and r_bad_env["unproven_reason"] == "invalid_run_spec"

    spec_f.write_text(orig_blob, encoding="utf-8")
    # Valid verify_run_spec() dict envelope unwraps cleanly and inherits degradation
    valid_env = program.verify_run_spec(d_deg)
    assert valid_env["ok"] is True
    env_ok = program.calibrate_result(met_pass_line=True, run_spec=valid_env)
    assert env_ok["ok"] is True and env_ok["status"] == "unproven" and env_ok["unproven_reason"] == "degraded_fallback"

    # Contradicting non-empty stage is rejected (Python ValueError & CLI ok=False rc=1)
    with pytest.raises(ValueError, match="contradicting stage"):
        program.calibrate_result(met_pass_line=True, run_spec=d_deg, stage="system_integration")
    rc_bad = program.main([
        "calibrate", "--met-pass-line", "true", "--run-spec", str(d_deg), "--stage", "system_integration",
    ])
    assert rc_bad == 1
    assert json.loads(capsys.readouterr().out)["ok"] is False

    # Faithful sealed spec + runtime fallback (logical OR) neither confirms nor falsifies target
    d_faith = tmp_path / "run_faithful"
    program.seal_run_spec(
        d_faith, run_id="rf1", proposition="P1", pass_line=">=0.8", falsify_line="<0.5",
        stage="mechanism_isolation", repo_root=tmp_path,
    )
    rt_deg_pass = program.calibrate_result(met_pass_line=True, run_spec=d_faith, degraded_fallback=True)
    rt_deg_fail = program.calibrate_result(met_pass_line=False, hit_falsify_line=True, run_spec=d_faith, degraded_from="full_loop")
    assert rt_deg_pass["status"] == "unproven" and rt_deg_pass["unproven_reason"] == "degraded_fallback"
    assert rt_deg_fail["status"] == "unproven" and rt_deg_fail["unproven_reason"] == "degraded_fallback"
    assert rt_deg_fail["degraded_from"] == "full_loop"
    assert program.verify_run_spec(d_faith)["ok"] is True  # sealed spec untouched!

    # Precedence (1): out_of_domain beats degraded_fallback and preserves factual tags
    ood = program.calibrate_result(
        met_pass_line=True, in_target_domain=False, degraded_fallback=True,
        degraded_from="e2e", unmatched_stabilizers=True, stage="mechanism_isolation",
    )
    assert ood["status"] == "out_of_domain"
    assert ood["degraded_fallback"] is True and ood["degraded_from"] == "e2e"
    assert ood["unmatched_stabilizers"] is True and ood["stage"] == "mechanism_isolation"

    # Precedence (3): conflicting thresholds
    conf = program.calibrate_result(met_pass_line=True, hit_falsify_line=True)
    assert conf["status"] == "unproven" and conf["unproven_reason"] == "conflicting_thresholds" and conf["positive_signal"] is False

    # Precedence (4): uncertainty check beats unmatched_stabilizers & suppresses positive_signal
    unc = program.calibrate_result(met_pass_line=True, ci_crosses_zero=True, unmatched_stabilizers=True)
    assert unc["status"] == "unproven" and unc["unproven_reason"] == "underpowered" and unc["positive_signal"] is False

    # Precedence (5): bidirectional unmatched_stabilizers
    stab_pos = program.calibrate_result(met_pass_line=True, unmatched_stabilizers=True)
    assert stab_pos["status"] == "unproven" and stab_pos["unproven_reason"] == "unmatched_stabilizers"
    assert stab_pos["positive_signal"] is True
    assert stab_pos["claim_ceiling"] == "confounded_stabilizers_no_causal_verdict"
    assert stab_pos["control_action"] == "align_unrelated_stabilizers_before_judging"

    stab_neg = program.calibrate_result(met_pass_line=False, hit_falsify_line=True, unmatched_stabilizers=True)
    assert stab_neg["status"] == "unproven" and stab_neg["unproven_reason"] == "unmatched_stabilizers"
    assert stab_neg["positive_signal"] is False

    # Precedence (6): scoped falsification in mechanism_isolation vs default/system_integration (incl. met_pass_line=None)
    iso_fail = program.calibrate_result(met_pass_line=None, hit_falsify_line=True, stage="mechanism_isolation")
    assert iso_fail["status"] == "falsified"
    assert iso_fail["claim_ceiling"] == "isolated_mechanism_falsified"
    assert iso_fail["control_action"] == "diagnose_mechanism_or_split_leaf"

    sys_fail = program.calibrate_result(met_pass_line=False, hit_falsify_line=True, stage="system_integration")
    assert sys_fail["status"] == "falsified"
    assert sys_fail["claim_ceiling"] == "falsified_record_dead_end"
    assert sys_fail["control_action"] == "prune_and_split_alternative"

    # Precedence (7), (8), (9): untested, isolation confirmed, system confirmed, neither line crossed
    assert program.calibrate_result(met_pass_line=None)["unproven_reason"] == "untested"
    iso_ok = program.calibrate_result(met_pass_line=True, run_spec=d_faith)
    assert iso_ok["status"] == "confirmed"
    assert iso_ok["claim_ceiling"] == "mechanism_bottleneck_broken_pending_integration"
    assert iso_ok["control_action"] == "proceed_to_system_integration"

    sys_ok = program.calibrate_result(met_pass_line=True, stage="system_integration")
    assert sys_ok["status"] == "confirmed" and sys_ok["claim_ceiling"] == "full_causal_claim"
    assert sys_ok["control_action"] == "lock_asset_and_rollup"

    neither = program.calibrate_result(met_pass_line=False, hit_falsify_line=False)
    assert neither["status"] == "unproven" and neither["unproven_reason"] == "neither_pass_nor_falsify_line_crossed"

    # CLI calibrate with --unmatched-stabilizers and --run-spec
    rc_cli = program.main([
        "calibrate", "--met-pass-line", "true", "--run-spec", str(d_faith), "--unmatched-stabilizers",
    ])
    assert rc_cli == 0
    cli_cal = json.loads(capsys.readouterr().out)
    assert cli_cal["status"] == "unproven" and cli_cal["unproven_reason"] == "unmatched_stabilizers" and cli_cal["stage"] == "mechanism_isolation"


# ── 3. DAG Rollup Isolation Boundary & check_program Degraded Guard ──────────

def test_dag_rollup_blocks_isolation_auto_promotion_and_check_program_blocks_degraded(tmp_path: Path) -> None:
    # A. Parent with ONLY confirmed mechanism_isolation child(ren) stays unproven (pending integration)
    prog_iso_only = {
        "north_star": "End-to-end system gain",
        "propositions": [
            {"id": "P", "statement": "Full paradigm beats matched baseline", "status": "open"},
            {"id": "P1", "parent": "P", "stage": "mechanism_isolation", "status": "confirmed", "evidence": ["runs/r1"]},
            {"id": "Q", "statement": "Downstream dependent on full P", "status": "open", "depends_on": ["P"]},
        ],
    }
    roll1 = program.rollup_propositions(prog_iso_only)
    assert roll1["parent_rollups"]["P"] == "unproven"
    assert "Q" not in roll1["ready_leaves"]
    p_unp = [u for u in roll1["unproven_nodes"] if u["id"] == "P"]
    assert len(p_unp) == 1 and p_unp[0]["reason"] == "mechanism_isolation_pending_integration"

    # B. Confirming P1 (mechanism_isolation) DOES unblock sibling P2 (system_integration, depends_on=["P1"])
    prog_staged = {
        "north_star": "End-to-end system gain",
        "propositions": [
            {"id": "P", "statement": "Full paradigm beats matched baseline", "status": "open"},
            {"id": "P1", "parent": "P", "stage": "mechanism_isolation", "status": "confirmed", "evidence": ["runs/r1"]},
            {"id": "P2", "parent": "P", "stage": "system_integration", "status": "open", "depends_on": ["P1"]},
            {"id": "Q", "statement": "Downstream dependent on full P", "status": "open", "depends_on": ["P"]},
        ],
    }
    roll2 = program.rollup_propositions(prog_staged)
    assert "P2" in roll2["ready_leaves"]
    assert roll2["parent_rollups"]["P"] == "unproven"
    assert "Q" not in roll2["ready_leaves"]

    # Once P2 (system_integration) is confirmed, P rolls up to confirmed and Q unblocks
    prog_staged["propositions"][2]["status"] = "confirmed"
    prog_staged["propositions"][2]["evidence"] = ["runs/r2"]
    roll3 = program.rollup_propositions(prog_staged)
    assert roll3["parent_rollups"]["P"] == "confirmed"
    assert "Q" in roll3["ready_leaves"]

    # C. A parent explicitly scoped to mechanism_isolation CAN roll up to confirmed from isolation children
    prog_iso_par = {
        "north_star": "Mechanism check",
        "propositions": [
            {"id": "M", "stage": "mechanism_isolation", "status": "open"},
            {"id": "M1", "parent": "M", "stage": "mechanism_isolation", "status": "confirmed", "evidence": ["r1"]},
        ],
    }
    assert program.rollup_propositions(prog_iso_par)["parent_rollups"]["M"] == "confirmed"

    # D. check_program rejects confirmed/falsified propositions carrying degraded_fallback or degraded_from
    p_bad = tmp_path / "prog_deg.json"
    p_bad.write_text(json.dumps({
        "north_star": "NS",
        "propositions": [
            {"id": "D1", "status": "confirmed", "degraded_fallback": True, "evidence": ["r1"]},
            {"id": "D2", "status": "falsified", "degraded_from": "end_to_end", "evidence": ["r2"]},
            {"id": "D3", "status": "proved", "degraded_from": "e2e", "evidence": ["r3"]},
            {"id": "D4", "status": "unproven", "degraded_fallback": True, "degraded_from": "e2e"},
        ],
    }), encoding="utf-8")
    chk = program.check_program(p_bad, root=tmp_path)
    assert chk["ok"] is False
    assert any("D1" in e and "degraded" in e for e in chk["errors"])
    assert any("D2" in e and "degraded" in e for e in chk["errors"])
    assert any("D3" in e and "degraded" in e for e in chk["errors"])
    assert not any("D4" in e for e in chk["errors"])

    # P2 cut verification: align_program must NOT emit DEGRADED_FALLBACK_STREAK even with consecutive degraded runs
    p_clean = tmp_path / "prog_ok.json"
    p_clean.write_text(json.dumps({
        "north_star": "NS",
        "propositions": [{"id": "P1", "status": "open"}],
    }), encoding="utf-8")
    for idx in (1, 2, 3):
        program.seal_run_spec(
            tmp_path / "runs" / f"deg_{idx}", run_id=f"deg_{idx}", proposition="P1",
            pass_line=">=0.8", falsify_line="<0.5", goal_link="C1", degraded_from="e2e", repo_root=tmp_path,
        )
    al = program.align_program(p_clean, runs_dir=tmp_path / "runs")
    assert not any("DEGRADED_FALLBACK_STREAK" in a for a in al["advisories"])


# ── 4. Dual-Track Boomerang Detector & ALL Astra Section III.D Counterexamples ─

def test_boomerang_detector_positives_and_all_astra_counterexamples() -> None:
    # Pos 1: F, F, C(0.42, challenger), F -> old stall=False, boomerang=True
    r_pos1 = dsp.check_stall_history([
        {"id": "1", "family": "Legacy", "metric": 0.800},
        {"id": "2", "family": "Legacy", "metric": 0.802},
        {"id": "3", "family": "NewLoop", "metric": 0.420, "role": "challenger"},
        {"id": "4", "family": "Legacy", "metric": 0.801},
    ])
    assert r_pos1["flagged"] is False
    assert r_pos1["boomerang"] is True
    assert r_pos1["pattern"] == "comfort_zone_boomerang"
    assert r_pos1["family"] == "Legacy" and r_pos1["challenger"] == "NewLoop"

    # Pos 2: F, F, C(OOM, metric=None), F -> BOTH old stall=True AND boomerang=True!
    r_pos2 = dsp.check_stall_history([
        {"id": "1", "family": "Legacy", "metric": 0.800},
        {"id": "2", "family": "Legacy", "metric": 0.802},
        {"id": "3", "family": "NewLoop", "metric": None, "status": "oom"},
        {"id": "4", "family": "Legacy", "metric": 0.801},
    ])
    assert r_pos2["flagged"] is True
    assert r_pos2["boomerang"] is True
    assert r_pos2["pattern"] == "comfort_zone_boomerang"
    assert r_pos2["challenger"] == "NewLoop"

    # Pos 3: F, C1, F, C2, F (2 distinct 1-shot unfalsified challengers) -> stall=False, boomerang=True
    r_pos3 = dsp.check_stall_history([
        {"id": "1", "family": "Legacy", "metric": 0.800},
        {"id": "2", "family": "CandA", "metric": 0.420},
        {"id": "3", "family": "Legacy", "metric": 0.802},
        {"id": "4", "family": "CandB", "metric": 0.450},
        {"id": "5", "family": "Legacy", "metric": 0.801},
    ])
    assert r_pos3["flagged"] is False and r_pos3["boomerang"] is True and r_pos3["challenger"] == "CandB"

    # Pos 4: intent="ceiling_lift" with goal_link/proposition -> boomerang=True
    r_pos4 = dsp.check_stall_history([
        {"id": "1", "family": "Legacy", "metric": 0.800},
        {"id": "2", "family": "Legacy", "metric": 0.802},
        {"id": "3", "family": "NewLoop", "metric": 0.400, "intent": "ceiling_lift", "goal_link": "C1"},
        {"id": "4", "family": "Legacy", "metric": 0.801},
    ])
    assert r_pos4["boomerang"] is True

    # Pos 5: Falsification marked degraded_fallback or unmatched_stabilizers is NOT a valid scientific falsification
    for bad_tag in ({"degraded_fallback": True}, {"unmatched_stabilizers": True}):
        r_inv_f = dsp.check_stall_history([
            {"id": "1", "family": "Legacy", "metric": 0.800},
            {"id": "2", "family": "Legacy", "metric": 0.802},
            {"id": "3", "family": "NewLoop", "metric": 0.410, "role": "challenger", "status": "falsified", **bad_tag},
            {"id": "4", "family": "Legacy", "metric": 0.801},
        ])
        assert r_inv_f["boomerang"] is True

    # Pos 6: Subsequent normal ablation does NOT wash away earlier unfalsified 1-shot challenger
    r_pos6 = dsp.check_stall_history([
        {"id": "1", "family": "Legacy", "metric": 0.800},
        {"id": "2", "family": "Legacy", "metric": 0.802},
        {"id": "3", "family": "NewLoop", "metric": None, "status": "oom"},
        {"id": "4", "family": "Legacy", "metric": 0.801},
        {"id": "5", "family": "AblDrop", "metric": 0.780, "role": "ablation"},
        {"id": "6", "family": "Legacy", "metric": 0.801},
    ])
    assert r_pos6["boomerang"] is True and r_pos6["challenger"] == "NewLoop"

    # Neg 1: World A vs World B (no challenger identity on single C with numeric metric) -> False
    assert dsp.check_stall_history([
        {"id": "1", "family": "Legacy", "metric": 0.800},
        {"id": "2", "family": "Legacy", "metric": 0.802},
        {"id": "3", "family": "Other", "metric": 0.420},
        {"id": "4", "family": "Legacy", "metric": 0.801},
    ])["boomerang"] is False

    # Neg 2: Normal ablation / control / diagnostic / sanity -> False (even if 2 distinct families or metric=None)
    assert dsp.check_stall_history([
        {"id": "1", "family": "Legacy", "metric": 0.800},
        {"id": "2", "family": "AblA", "metric": None, "role": "ablation"},
        {"id": "3", "family": "Legacy", "metric": 0.802},
        {"id": "4", "family": "CtrlB", "metric": 0.500, "kind": "control"},
        {"id": "5", "family": "Legacy", "metric": 0.801},
    ])["boomerang"] is False

    # Neg 3: Valid scientific falsification -> False
    assert dsp.check_stall_history([
        {"id": "1", "family": "Legacy", "metric": 0.800},
        {"id": "2", "family": "Legacy", "metric": 0.802},
        {"id": "3", "family": "NewLoop", "metric": 0.420, "role": "challenger", "status": "falsified"},
        {"id": "4", "family": "Legacy", "metric": 0.801},
    ])["boomerang"] is False

    # Neg 4: Strictly monotonically increasing (0.800 -> 0.802 -> 0.804) -> False!
    assert dsp.check_stall_history([
        {"id": "1", "family": "Legacy", "metric": 0.800},
        {"id": "2", "family": "Legacy", "metric": 0.802},
        {"id": "3", "family": "NewLoop", "metric": 0.420, "role": "challenger"},
        {"id": "4", "family": "Legacy", "metric": 0.804},
    ])["boomerang"] is False

    # Neg 5: Dynamic eval distribution -> False
    for dyn in ({"dynamic_eval": True}, {"distribution": "dynamic"}):
        assert dsp.check_stall_history([
            {"id": "1", "family": "Legacy", "metric": 0.800, **dyn},
            {"id": "2", "family": "Legacy", "metric": 0.802, **dyn},
            {"id": "3", "family": "NewLoop", "metric": 0.420, "role": "challenger"},
            {"id": "4", "family": "Legacy", "metric": 0.801, **dyn},
        ])["boomerang"] is False

    # Neg 6: Mismatched eval_hash / eval_split -> False; matching -> True
    assert dsp.check_stall_history([
        {"id": "1", "family": "Legacy", "metric": 0.800, "eval_hash": "H1"},
        {"id": "2", "family": "Legacy", "metric": 0.802, "eval_hash": "H1"},
        {"id": "3", "family": "NewLoop", "metric": 0.420, "role": "challenger"},
        {"id": "4", "family": "Legacy", "metric": 0.801, "eval_hash": "H2"},
    ])["boomerang"] is False
    assert dsp.check_stall_history([
        {"id": "1", "family": "Legacy", "metric": 0.800, "eval_hash": "H1", "eval_split": "val"},
        {"id": "2", "family": "Legacy", "metric": 0.802, "eval_hash": "H1", "eval_split": "val"},
        {"id": "3", "family": "NewLoop", "metric": 0.420, "role": "challenger"},
        {"id": "4", "family": "Legacy", "metric": 0.801, "eval_hash": "H1", "eval_split": "val"},
    ])["boomerang"] is True

    # Neg 7: Missing or "default" family -> False
    for bad_fam in ("", "default"):
        assert dsp.check_stall_history([
            {"id": "1", "family": bad_fam, "metric": 0.800},
            {"id": "2", "family": bad_fam, "metric": 0.802},
            {"id": "3", "family": "NewLoop", "metric": 0.420, "role": "challenger"},
            {"id": "4", "family": bad_fam, "metric": 0.801},
        ])["boomerang"] is False

    # Neg 8: NaN / Inf metrics -> False
    for bad_num in (float("nan"), float("inf")):
        assert dsp.check_stall_history([
            {"id": "1", "family": "Legacy", "metric": 0.800},
            {"id": "2", "family": "Legacy", "metric": bad_num},
            {"id": "3", "family": "NewLoop", "metric": 0.420, "role": "challenger"},
            {"id": "4", "family": "Legacy", "metric": 0.801},
        ])["boomerang"] is False

    # Neg 9: Resumed challenger (2 contiguous tries OR later resume) -> False
    assert dsp.check_stall_history([
        {"id": "1", "family": "Legacy", "metric": 0.800},
        {"id": "2", "family": "Legacy", "metric": 0.802},
        {"id": "3", "family": "NewLoop", "metric": 0.420, "role": "challenger"},
        {"id": "4", "family": "NewLoop", "metric": 0.610, "role": "challenger"},
        {"id": "5", "family": "Legacy", "metric": 0.801},
    ])["boomerang"] is False
    assert dsp.check_stall_history([
        {"id": "1", "family": "Legacy", "metric": 0.800},
        {"id": "2", "family": "NewLoop", "metric": 0.420, "role": "challenger"},
        {"id": "3", "family": "Legacy", "metric": 0.802},
        {"id": "4", "family": "NewLoop", "metric": 0.650, "role": "challenger"},
        {"id": "5", "family": "Legacy", "metric": 0.801},
    ])["boomerang"] is False

    # Neg 10: Return to F is tagged as repro / baseline_check / defensive_fix -> False
    for ret_role in ("repro", "baseline_check", "control", "diagnostic", "defensive_fix"):
        assert dsp.check_stall_history([
            {"id": "1", "family": "Legacy", "metric": 0.800},
            {"id": "2", "family": "Legacy", "metric": 0.802},
            {"id": "3", "family": "NewLoop", "metric": 0.420, "role": "challenger"},
            {"id": "4", "family": "Legacy", "metric": 0.801, "role": ret_role},
        ])["boomerang"] is False

    # Neg 11: Bare intent="ceiling_lift" without goal_link/proposition is insufficient alone
    assert dsp.check_stall_history([
        {"id": "1", "family": "Legacy", "metric": 0.800},
        {"id": "2", "family": "Legacy", "metric": 0.802},
        {"id": "3", "family": "NewLoop", "metric": 0.420, "intent": "ceiling_lift"},
        {"id": "4", "family": "Legacy", "metric": 0.801},
    ])["boomerang"] is False


# ── 5. Wiring: rds_status, doctor, and rds_cold_read (No Text Regex!) ────────

def test_status_doctor_and_cold_read_boomerang_wiring(tmp_path: Path) -> None:
    proj = tmp_path / "boom_proj"
    (proj / "ledger").mkdir(parents=True)
    (proj / "GOAL.md").write_text("# Goal\nBreak OOD plateau.\n", encoding="utf-8")

    # 1. Pure boomerang (flagged=False, boomerang=True) -> advisory ONLY, NEVER defect!
    pure_boom_rows = [
        {"id": "r1", "family": "LegacyAR", "metric": 0.800},
        {"id": "r2", "family": "LegacyAR", "metric": 0.802},
        {"id": "r3", "family": "NewLoop", "metric": 0.420, "role": "challenger"},
        {"id": "r4", "family": "LegacyAR", "metric": 0.801},
    ]
    (proj / "ledger" / "experiments.jsonl").write_text(
        "\n".join(json.dumps(r) for r in pure_boom_rows) + "\n", encoding="utf-8",
    )
    st = rds_status.collect_status(proj)
    assert st["stall"] is None
    assert not any("stall" in d.lower() or "boomerang" in d.lower() for d in st["top_defects"])
    assert any("ASYMMETRIC_PATIENCE_CHECK" in a and "NewLoop" in a for a in st["advisories"])
    assert st["cold_read"] is not None
    assert st["cold_read"]["signals"] == ["ASYMMETRIC_PATIENCE_CHECK"]
    q_txt = st["cold_read"]["pi_questions"][0]
    assert "LegacyAR" in q_txt and "NewLoop" in q_txt and "有效证伪" in q_txt and "分别在什么条件下停止" in q_txt

    retro = dict((k, (s, d)) for k, s, d in doctor.run_project_retro(proj))
    assert retro["stall"][0] == "OK"
    assert retro["boomerang"][0] == "INFO" and "ASYMMETRIC_PATIENCE_CHECK" in retro["boomerang"][1]

    # 2. Dual stall + boomerang (F, F, C(OOM), F): cold_read prioritizes ASYMMETRIC_PATIENCE_CHECK over generic STACKING_OR_STALL
    oom_rows = [
        {"id": "r1", "family": "LegacyAR", "metric": 0.800},
        {"id": "r2", "family": "LegacyAR", "metric": 0.802},
        {"id": "r3", "family": "NewLoop", "metric": None, "status": "oom"},
        {"id": "r4", "family": "LegacyAR", "metric": 0.801},
    ]
    (proj / "ledger" / "experiments.jsonl").write_text(
        "\n".join(json.dumps(r) for r in oom_rows) + "\n", encoding="utf-8",
    )
    st_oom = rds_status.collect_status(proj)
    assert st_oom["stall"] and st_oom["stall"]["flagged"] is True and st_oom["stall"]["boomerang"] is True
    assert st_oom["cold_read"]["signals"] == ["ASYMMETRIC_PATIENCE_CHECK"]
    retro_oom = dict((k, (s, d)) for k, s, d in doctor.run_project_retro(proj))
    assert retro_oom["stall"][0] == "WARN" and retro_oom["boomerang"][0] == "INFO"

    # 3. P2 cut verification: NO PREMATURE_RETREAT text regex in rds_cold_read!
    for benign_txt in (
        "先回旧架构做个对照复测，确认刚才的数据切分无误。",
        "Returning to legacy baseline to restore production benchmark.",
    ):
        det = rds_cold_read.detect_tunnel_vision(proj, prompt=benign_txt)
        assert det["triggered"] is False and det["signals"] == []
