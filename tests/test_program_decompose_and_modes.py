"""Tests for program.py decompose, solve-vs-paper mode calibration, anti-theater checks, and doctor --retro."""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
from pathlib import Path

import numpy as np
import pytest

from scripts import dispatch_gpt, doctor

ROOT = Path(__file__).resolve().parents[1]


def _load_gate_script(name: str):
    path = ROOT / "skills" / "research-gate" / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"test_{name}", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


program = _load_gate_script("program")
probe = _load_gate_script("data_shortcut_probe")


def _sample_program() -> dict:
    return {
        "schema": "research-program/v1",
        "program": "demo-program",
        "focus": {"active": ["W3"]},
        "north_star": {
            "current": "S@1",
            "versions": [
                {"id": "S@1", "date": "2026-11-20", "statement": "Contractive latent world model under open-loop actions."}
            ],
            "amendments": [],
        },
        "propositions": [
            {
                "id": "W1",
                "statement": "1-step zero-residual identity holds",
                "anchored_to": "S@1",
                "depends_on": [],
                "status": "supported",
                "claims": ["C1"],
            },
            {
                "id": "W3",
                "statement": "Multi-step rollout remains bounded up to H=64 under contact perturbations",
                "anchored_to": "S@1",
                "depends_on": ["W1"],
                "status": "partial",
                "claims": ["C_fail"],
            },
        ],
        "claims": [
            {
                "id": "C1",
                "statement": "f(c, 0) == 0 verified in FP32",
                "strength": "observed",
                "status": "supported",
                "evidence": ["ledger:exp-001"],
                "propositions": ["W1"],
                "anchored_to": "S@1",
            },
            {
                "id": "C_fail",
                "statement": "Undamped step diverges at H=32",
                "strength": "observed",
                "status": "refuted",
                "evidence": ["ledger:exp-002"],
                "refuted_by": ["ledger:exp-003"],
                "propositions": ["W3"],
                "anchored_to": "S@1",
            },
        ],
        "routes": [
            {
                "id": "R-naive",
                "question": "Direct H=64 training without damping",
                "targets": ["W3"],
                "status": "retired",
                "opened": "2026-11-21",
                "retired_reason": "diverged past H=32",
                "kill": {"falsifier": "H=64 diverges"},
                "cards": ["002"],
            }
        ],
        "papers": [],
        "contributors": [{"id": "lead", "kind": "person", "scope": "internal"}],
    }


def test_program_decompose_generates_valid_3_angle_pack_and_dispatch_dry_runs(tmp_path: Path, capsys) -> None:
    prog = _sample_program()
    prog_path = tmp_path / "program.json"
    prog_path.write_text(json.dumps(prog, ensure_ascii=False, indent=2), encoding="utf-8")
    out_dir = tmp_path / "decomp_w3"

    rc = program.main([
        "decompose",
        str(prog_path),
        "--id",
        "W3",
        "--out-dir",
        str(out_dir),
        "--repo",
        str(tmp_path),
        "--apply",
        "--json",
    ])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["epistemic_mode"] == "solve"
    assert payload["proposition_id"] == "W3"
    assert len(payload["angles"]) == 3
    assert [a["id"] for a in payload["angles"]] == [
        "counterexample_premise_search",
        "weakened_subproposition_split",
        "competing_bottleneck_diagnosis",
    ]
    assert (out_dir / "attack_pack.json").is_file()
    assert (out_dir / "README.md").is_file()

    # Verify every generated dispatch_argv is 100% executable by dispatch_gpt.py (--dry-run) in read-only mode
    for angle in payload["angles"]:
        brief_path = Path(angle["brief_file"])
        assert brief_path.is_file()
        btxt = brief_path.read_text(encoding="utf-8")
        assert "C_fail" in btxt and "solve" in btxt
        assert dispatch_gpt.main([*angle["dispatch_argv"], "--dry-run"]) == 0
        dry = json.loads(capsys.readouterr().out)
        assert "--ephemeral" in dry["codex"]
        assert "read-only" in dry["codex"]

    # Verify default --apply (without authored --child statements) lands draft=true, tractable=false
    # so invented placeholder text never masquerades as ready_leaves!
    updated = program.load(prog_path)
    errors, warnings = program.check(updated)
    assert errors == []
    assert any("draft proposition W3.1" in w for w in warnings)
    agenda_draft = program.review(updated, today="2026-12-03")
    assert "W3.1" not in agenda_draft["ready_leaves"]
    assert "W3" not in agenda_draft["too_big"]

    # Once Lead/reviewer-authored --child statements are supplied, W3.1 lands tractable=true and enters ready_leaves
    authored_path = tmp_path / "authored_program.json"
    authored_path.write_text(json.dumps(_sample_program(), ensure_ascii=False), encoding="utf-8")
    assert program.main([
        "decompose",
        str(authored_path),
        "--id",
        "W3",
        "--child",
        "W3.1=1-step contraction holds under zero contact noise",
        "--child",
        "W3.2=Contraction composes across H=64 steps under bounded disturbance",
        "--apply",
        "--json",
    ]) == 0
    capsys.readouterr()
    authored_prog = program.load(authored_path)
    errs_auth, warns_auth = program.check(authored_prog)
    assert errs_auth == [] and not any("draft proposition" in w for w in warns_auth)
    assert "W3.1" in program.review(authored_prog, today="2026-12-03")["ready_leaves"]

    # Demoting a previously tractable leaf when --apply splits it also passes check()
    leaf_prog = _sample_program()
    leaf_prog["propositions"][1]["tractable"] = True
    pack_leaf = program.decompose(leaf_prog, "W3")
    assert pack_leaf["readiness"]["requires_tractable_demotion"] is True
    applied_leaf = program.apply_decomposition(leaf_prog, pack_leaf)
    assert program.check(applied_leaf)[0] == []

    # Unknown proposition id returns exit code 1 cleanly
    assert program.main(["decompose", str(prog_path), "--id", "W999", "--json"]) == 1
    err_json = json.loads(capsys.readouterr().out)
    assert err_json["ok"] is False and "W999" in err_json["error"]


def test_program_anti_theater_lean_sorry_anchor_refuted_and_split_contradiction(tmp_path: Path) -> None:
    # 1. Free-form prose evidence ("trust me") is rejected even without --root
    p_bad_ev = _sample_program()
    p_bad_ev["claims"][0]["evidence"] = ["trust me"]
    errs_ev, _ = program.check(p_bad_ev)
    assert any("C1" in e and "trust me" in e for e in errs_ev)

    # 2. Proved claim citing a .lean file containing sorryAx / admit / axiom is rejected under --root
    proofs = tmp_path / "proofs"
    proofs.mkdir()
    (proofs / "FakeProof.lean").write_text(
        "theorem fake_bound : 1 = 2 := by exact sorryAx _ false\n",
        encoding="utf-8",
    )
    p_lean = _sample_program()
    p_lean["claims"][0]["strength"] = "proved"
    p_lean["claims"][0]["evidence"] = ["proofs/FakeProof.lean"]
    errs_lean, _ = program.check(p_lean, root=tmp_path)
    assert any("sorryAx" in e for e in errs_lean)

    (proofs / "RealProof.lean").write_text("theorem real_bound : 1 + 1 = 2 := rfl\n", encoding="utf-8")
    p_lean["claims"][0]["evidence"] = ["proofs/RealProof.lean"]
    assert program.check(p_lean, root=tmp_path)[0] == []

    # String-literal "--" before sorry and modifier-prefixed `private axiom` MUST be caught;
    # nested Lean 4 block comments `/- a /- b -/ sorry -/` MUST pass without false positives!
    (proofs / "StringDashSorry.lean").write_text(
        'theorem t : ("--" : String) = "--" := by sorry\n',
        encoding="utf-8",
    )
    p_lean["claims"][0]["evidence"] = ["proofs/StringDashSorry.lean"]
    assert any("sorry" in e for e in program.check(p_lean, root=tmp_path)[0])

    (proofs / "PrivateAxiom.lean").write_text(
        "private axiom cheat : 1 = 2\ntheorem bad_ax : 1 = 2 := cheat\n",
        encoding="utf-8",
    )
    p_lean["claims"][0]["evidence"] = ["proofs/PrivateAxiom.lean"]
    assert any("cheat" in e or "axiom" in e for e in program.check(p_lean, root=tmp_path)[0])

    (proofs / "NestedComment.lean").write_text(
        "/- outer /- inner -/ sorry -/\ntheorem nested_ok : True := trivial\n",
        encoding="utf-8",
    )
    p_lean["claims"][0]["evidence"] = ["proofs/NestedComment.lean"]
    assert program.check(p_lean, root=tmp_path)[0] == []

    # Released papers (submitted/accepted/published) reject solve-grade or ungraded empirical primary claims
    p_grade = _sample_program()
    p_grade["claims"][0]["evidence_grade"] = "solve"
    p_grade["papers"].append({
        "id": "P-Sub",
        "title": "Submitted Paper",
        "status": "submitted",
        "anchored_to": "S@1",
        "propositions": ["W1"],
        "primary_claims": ["C1"],
        "background_claims": [],
        "contributors": [{"who": "lead", "roles": ["writing"]}],
    })
    assert any("evidence_grade='paper'" in e for e in program.check(p_grade)[0])
    p_grade["claims"][0]["evidence_grade"] = "paper"
    assert program.check(p_grade)[0] == []

    # 3. Supported parent with a refuted child on its active split route (and no supported split route) fails
    p_split = program.apply_decomposition(_sample_program(), program.decompose(_sample_program(), "W3"))
    p_split["propositions"][1]["status"] = "supported"
    p_split["propositions"][1]["claims"] = ["C1", "C_fail"]
    for item in p_split["propositions"]:
        if item["id"] == "W3.1":
            item["status"] = "refuted"
            item["claims"] = ["C_fail"]
    errs_split, _ = program.check(p_split)
    assert any("W3" in e and "W3.1" in e for e in errs_split)

    # 4. Honest negative findings in papers: refuted_claims passes while relying on refuted in background_claims fails
    p_neg = _sample_program()
    p_neg["papers"].append({
        "id": "P-Neg",
        "title": "Boundary of Undamped Rollouts",
        "status": "drafting",
        "anchored_to": "S@1",
        "propositions": ["W1", "W3"],
        "primary_claims": ["C1"],
        "background_claims": [],
        "refuted_claims": ["C_fail"],
        "contributors": [{"who": "lead", "roles": ["writing"]}],
    })
    assert program.check(p_neg)[0] == []
    exported = program.export_for(p_neg, "lead")
    assert "C_fail" in {c["id"] for c in exported["claims"]}


def test_shortcut_probe_no_false_positive_on_open_loop_amplitude_shift_and_rejects_tiny_n() -> None:
    rng = np.random.default_rng(123)
    n, t, d = 240, 14, 2

    # Honest open-loop controllable system where train uses wide std=1.0 and eval uses narrow std=0.05
    s_tr = np.zeros((n, t + 1, d))
    a_tr = rng.normal(scale=1.0, size=(n, t, d))
    s_tr[:, 0] = rng.normal(size=(n, d))
    for k in range(t):
        s_tr[:, k + 1] = s_tr[:, k] + 0.5 * a_tr[:, k] + rng.normal(scale=0.1, size=(n, d))

    s_ev = np.zeros((n, t + 1, d))
    a_ev = rng.normal(scale=0.05, size=(n, t, d))
    s_ev[:, 0] = rng.normal(size=(n, d))
    for k in range(t):
        s_ev[:, k + 1] = s_ev[:, k] + 0.5 * a_ev[:, k] + rng.normal(scale=0.1, size=(n, d))

    rep_honest = probe.probe_arrays(s_tr, a_tr, s_ev, a_ev)
    assert rep_honest["ok"] is True, rep_honest

    # Tiny n < 8 raises ValueError rather than silently returning 0.0 (pass)
    with pytest.raises(ValueError, match="at least 8 trajectories"):
        probe.probe_arrays(s_tr[:4], a_tr[:4], s_ev[:4], a_ev[:4])


def test_solve_vs_paper_modes_typed_table_plan_mse_gap_and_stall_decomposition(tmp_path: Path, capsys) -> None:
    # 1. Solve/explore mode never blocks --check-table-plan or --check-oof-gap
    stub_card = tmp_path / "stub.md"
    stub_card.write_text("# Toy probe\nQuick 1-seed causal test.\n", encoding="utf-8")
    assert probe.main([
        "--mode", "solve",
        "--check-table-plan", str(stub_card),
        "--check-oof-gap", "--train-score", "0.99", "--val-score", "0.50",
    ]) == 0
    solve_out = json.loads(capsys.readouterr().out)
    assert solve_out["ok"] is True
    assert all(c["exempt"] is True and c["epistemic_mode"] == "solve" for c in solve_out["checks"])
    assert solve_out["checks"][1]["would_fail_paper_gate"] is True

    # Paper mode blocks the exact same stub card and OOF leak
    assert probe.main([
        "--mode", "paper",
        "--check-table-plan", str(stub_card),
        "--check-oof-gap", "--train-score", "0.99", "--val-score", "0.50",
    ]) == 1
    capsys.readouterr()

    # 2. Direction-symmetric near-zero generalization gap (MSE 0.02/0.03 and rare-AP 0.03/0.02) passes in paper mode
    mse_ok = probe.check_stage2_oof_leak(0.02, 0.03, higher_is_better=False, mode="paper")
    ap_ok = probe.check_stage2_oof_leak(0.03, 0.02, higher_is_better=True, mode="paper")
    assert mse_ok["ok"] is True and ap_ok["ok"] is True

    # 3. Typed JSON table plan requires n_seeds>=3 and precision='fp32'; 1-seed bf16 and 1-line stubs fail
    one_line_stub = tmp_path / "keyword_stub.md"
    one_line_stub.write_text("Table 1 baseline ↑ seed\n", encoding="utf-8")
    assert probe.check_stage2_table_plan(one_line_stub, stage="stage2")["ok"] is False

    bf16_plan = tmp_path / "bf16_1seed.json"
    bf16_plan.write_text(
        json.dumps({
            "id": "Table 1",
            "metric": "rmse",
            "direction": "min",
            "methods": ["ZeroAction", "MLP", "Ours"],
            "n_seeds": 1,
            "precision": "bf16",
        }),
        encoding="utf-8",
    )
    bf16_rep = probe.check_stage2_table_plan(bf16_plan, stage="stage2")
    assert bf16_rep["ok"] is False and "seed_or_compute_protocol" in bf16_rep["missing"]

    typed_plan = tmp_path / "TABLE_PLAN.json"
    typed_plan.write_text(
        json.dumps({
            "id": "Table 1",
            "metric": "rmse",
            "direction": "min",
            "methods": ["ZeroAction", "MLP", "Ours"],
            "n_seeds": 3,
            "precision": "fp32",
        }),
        encoding="utf-8",
    )
    assert probe.check_stage2_table_plan(typed_plan, stage="stage2")["ok"] is True

    incomplete_json = tmp_path / "bad_plan.json"
    incomplete_json.write_text(json.dumps({"metric": "rmse"}), encoding="utf-8")
    bad_json_rep = probe.check_stage2_table_plan(incomplete_json, stage="stage2")
    assert bad_json_rep["ok"] is False
    assert {"matched_baselines", "metric_direction", "seed_or_compute_protocol"} <= set(bad_json_rep["missing"])

    # 4. Stall check ignores deliberate ablations, and on genuine mainline stall emits decomposition pack
    runs_jsonl = tmp_path / "runs.jsonl"
    runs_jsonl.write_text(
        "\n".join([
            json.dumps({"val_score": 0.80, "route": "R-main", "proposition": "W3"}),
            json.dumps({"val_score": 0.62, "kind": "ablation", "route": "R-main", "proposition": "W3"}),
            json.dumps({"val_score": 0.59, "ablation": True, "route": "R-main", "proposition": "W3"}),
            json.dumps({"val_score": 0.85, "route": "R-main", "proposition": "W3"}),
        ]) + "\n",
        encoding="utf-8",
    )
    # Because the 2 worse rows are ablations, mainline improved 0.80 -> 0.85 (no stall!)
    assert probe.main(["--check-stall-history", str(runs_jsonl), "--route", "R-main"]) == 0
    capsys.readouterr()

    # Append 2 genuinely stalled mainline tweaks -> triggers stall + emits 3-angle decomposition pack!
    prog_path = tmp_path / "program.json"
    prog_path.write_text(json.dumps(_sample_program(), ensure_ascii=False), encoding="utf-8")
    with runs_jsonl.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"val_score": 0.851, "route": "R-main", "proposition": "W3"}) + "\n")
        fh.write(json.dumps({"val_score": 0.850, "route": "R-main", "proposition": "W3"}) + "\n")

    decomp_dir = tmp_path / "stall_pack"
    rc_stall = probe.main([
        "--check-stall-history", str(runs_jsonl),
        "--min-delta", "0.01",
        "--route", "R-main",
        "--program", str(prog_path),
        "--prop-id", "W3",
        "--decompose-out-dir", str(decomp_dir),
    ])
    assert rc_stall == 1
    stall_rep = json.loads(capsys.readouterr().out)
    assert stall_rep["ok"] is False
    assert "program.py decompose" in stall_rep["solve_action"]
    assert stall_rep["decomposition"]["proposition_id"] == "W3"
    assert len(stall_rep["decomposition"]["angles"]) == 3
    assert (decomp_dir / "attack_pack.json").is_file()


def test_doctor_retro_surfaces_formal_coverage_and_program_bottlenecks(tmp_path: Path) -> None:
    proj = tmp_path / "proj_formal"
    (proj / "reference").mkdir(parents=True)
    (proj / "reference" / "model.py").write_text("def step(x):\n    return x\n", encoding="utf-8")

    # Model code with 0 formal checks triggers Hilbert formalization proposal
    st0, det0 = doctor._retro(proj, today=dt.date(2026, 12, 3))
    joined0 = "\n".join(det0)
    assert st0 == "WARN"
    assert "formal verification: 0/4 layers" in joined0
    assert "formal_check.py --mode solve" in joined0

    # Add Hypothesis, Z3, Lean 4, Proofline checks + a program.json with an undecomposed rung (W5)
    (proj / "tests").mkdir()
    (proj / "tests" / "test_props.py").write_text(
        "from hypothesis import given\nimport z3\n# formal_check.py + proofline\n",
        encoding="utf-8",
    )
    (proj / "proofs").mkdir()
    (proj / "proofs" / "Bound.lean").write_text("theorem bound_ok : True := trivial\n", encoding="utf-8")
    prog = _sample_program()
    prog["propositions"].append({
        "id": "W5",
        "statement": "Open-world adaptation",
        "anchored_to": "S@1",
        "depends_on": [],
        "status": "open",
        "claims": [],
    })
    (proj / "program.json").write_text(json.dumps(prog, ensure_ascii=False), encoding="utf-8")

    st1, det1 = doctor._retro(proj, today=dt.date(2026, 12, 3))
    joined1 = "\n".join(det1)
    assert st1 == "WARN"
    assert "formal verification: 4/4 layers (hypothesis=1, z3_sympy=1, lean4=1, proofline=1, formal_check=1)" in joined1
    assert "program tree: 3 propositions" in joined1
    assert "too_big=2" in joined1
    assert "program.py decompose" in joined1
    assert "never auto-rewrite SKILL.md" in joined1
