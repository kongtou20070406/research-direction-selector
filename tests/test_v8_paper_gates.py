"""Positive & negative mutation tests for unified RDS v8 paper-write gates & review panel."""

from __future__ import annotations

import json
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
for _p in (str(ROOT / "skills" / "paper-write" / "scripts"), str(ROOT / "scripts")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from rds.doc import audit_claims as manuscript_formal  # noqa: E402
from rds.doc import gate as paper_gate  # noqa: E402
from rds.doc import review_panel as review_panel  # noqa: E402


def test_paper_gate_autofix_sorry_refs_bundle_and_rebuttal(tmp_path):
    pdir = tmp_path / "paper"
    pdir.mkdir()
    (pdir / "paper_gate.json").write_text(json.dumps({
        "main": "main.tex",
        "sources": ["*.tex"],
        "terms": {"LoopNet": ["Loop-Net"]},
    }), encoding="utf-8")
    (pdir / "refs.bib").write_text("@article{hilbert1900, title={Problems}, author={Hilbert}, year={1900}}\n", encoding="utf-8")
    tex = pdir / "main.tex"
    tex.write_text(
        "\\section{Intro}\\label{sec:intro}\n"
        "We propose Loop-Net \\cite{hilbert1900} as shown in Section~\\ref{sec:intro}.\n"
        "% gate-sorry: pending multi-seed table\n",
        encoding="utf-8",
    )

    # Draft mode with --fix applies term fix and allows gate-sorry (exit 0)
    assert paper_gate.main([str(pdir), "--fix"]) == 0
    assert "LoopNet" in tex.read_text(encoding="utf-8") and "Loop-Net" not in tex.read_text(encoding="utf-8")

    # Negative mutation 1: --no-sorry turns gate-sorry into hard failure (exit 1)
    assert paper_gate.main([str(pdir), "--no-sorry"]) == 1

    # Negative mutation 2: missing ref & missing cite fail hard
    tex.write_text("\\section{Intro}\nSee \\ref{sec:ghost} and \\cite{ghost2026}.\n", encoding="utf-8")
    assert paper_gate.main([str(pdir)]) == 1

    # Submission archive scan: clean zip passes; zip with .git or local path fails
    good_zip = tmp_path / "good.zip"
    with zipfile.ZipFile(good_zip, "w") as zf:
        zf.writestr("main.tex", "\\section{Intro}\nClean text.\n")
    assert paper_gate.check_submission_archive(good_zip)["ok"] is True

    bad_zip = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr(".gate_cache/leak.txt", "internal")
        zf.writestr("main.tex", "See " + "C:" + "/" + "Users" + "/demo/run.json")
    bad_res = paper_gate.check_submission_archive(bad_zip)
    assert bad_res["ok"] is False and len(bad_res["issues"]) >= 2

    # Rebuttal QA: positive vs negative mutation (TODO placeholder)
    reb = tmp_path / "rebuttal.md"
    reb.write_text("[R1-C1] We added the 3-seed matched-FLOP ablation in Table 2. All numbers match RESULTS.json and improve MSE from 0.14 to 0.09.\n", encoding="utf-8")
    assert paper_gate.main(["--rebuttal", str(reb)]) == 0
    reb.write_text("[R1-C1] We will add Table 2 results TODO before camera-ready with enough text to pass length check.\n", encoding="utf-8")
    assert paper_gate.main(["--rebuttal", str(reb)]) == 1


def test_manuscript_formal_results_to_tex_ci_contradiction_and_symbols(tmp_path):
    res_json = tmp_path / "RESULTS.json"
    res_json.write_text(json.dumps({
        "rows": [
            {"method": "Baseline", "mse": 0.1420, "r2": 0.7100},
            {"method": "Ours", "mse": 0.0910, "r2": 0.8450, "r2_ci95": [-0.0120, 0.0310]},
        ]
    }), encoding="utf-8")
    out_tex = tmp_path / "table1.tex"
    out_bind = tmp_path / "bindings.json"
    out_env = tmp_path / "envelope.md"
    r = manuscript_formal.render_results_latex(
        res_json, out_tex, metrics=["mse", "r2"], lower_better={"mse"}, bindings_out=out_bind, envelope_out=out_env,
    )
    assert r["ok"] is True and r["rows"] == 2
    assert "\\textbf{0.0910}" in out_tex.read_text(encoding="utf-8")
    assert "NULL/CROSS-ZERO" in out_env.read_text(encoding="utf-8")

    # Negative mutation 1: prose claiming significant gain when 95% CI crosses zero must fail
    bindings = json.loads(out_bind.read_text(encoding="utf-8"))
    bad_prose = "Ours significantly outperforms Baseline on r2 across all benchmarks."
    errs = manuscript_formal.check_algebraic_claims(bad_prose, bindings)
    assert any("cross-zero CI" in e for e in errs)

    # Positive: honest null reporting passes
    honest_prose = "Ours shows no significant difference on r2 (CI overlaps zero, within noise)."
    assert manuscript_formal.check_algebraic_claims(honest_prose, bindings) == []

    # Negative mutation 2: cross-file LaTeX macro collision & Lean sorry
    pdir = tmp_path / "draft"
    pdir.mkdir()
    (pdir / "a.tex").write_text("\\newcommand{\\State}{s}\n", encoding="utf-8")
    (pdir / "b.tex").write_text("\\newcommand{\\State}{z}\n", encoding="utf-8")
    (pdir / "proof.lean").write_text("theorem t : True := by sorry\n", encoding="utf-8")
    sym_errs = manuscript_formal.check_theory_and_symbols(pdir, no_sorry=True)
    assert any("macro collision" in e for e in sym_errs)
    assert any("sorry" in e for e in sym_errs)


def test_review_panel_blank_bundle_taste_injection_triage_and_ab_veto(tmp_path):
    pdir = tmp_path / "paper"
    pdir.mkdir()
    (pdir / "main.tex").write_text(
        "% SECRET INTERNAL COMMENT\n"
        "\\section{Introduction}\nWe test a minimal recurrent fixed-point update.\n",
        encoding="utf-8",
    )
    m = review_panel.prepare_blank_bundle(pdir, out_dir=tmp_path / "bundle")
    clean = Path(m["manuscript_file"]).read_text(encoding="utf-8")
    assert "SECRET INTERNAL COMMENT" not in clean and "minimal recurrent" in clean

    # Verify Scientific Taste Constitution is injected into reviewer prompts
    prompt = review_panel.build_prompt(clean, venue="ICML")
    assert "David Hilbert" in prompt or "Feynman" in prompt

    # Mock runner for Gate 2 triage ([EVIDENCE] blocker -> return_to_experiment_loop)
    def fake_review_runner(cmd, **kw):
        reply = json.dumps({
            "score_6": 3.5, "confidence": 4, "claim_alignment": "partial",
            "summary": "Solid core but missing 3-seed baseline.",
            "strengths": ["Simple mechanism"], "weaknesses": ["Needs matched baseline"],
            "blockers": [{"severity": "major", "kind": "evidence", "location": "Sec 4", "issue": "Missing matched FLOP baseline", "fix": "Run baseline"}],
        })
        return subprocess.CompletedProcess(cmd, 0, stdout=reply, stderr="")

    res = review_panel.run_panel(pdir, out_dir=tmp_path / "rev_out", runner=fake_review_runner, history_dir=tmp_path / "hist")
    assert res["ok"] is True and res["consensus_score_6"] == 3.5
    assert res["triage"]["recommended_gate"] == "return_to_experiment_loop"

    # Mock runner for Gate 3 AB compare triggering soundness regression veto
    v2 = tmp_path / "v2.tex"
    v2.write_text("\\section{Intro}\nWe thoroughly prove global optimality without proof.\n", encoding="utf-8")
    def fake_cmp_runner(cmd, **kw):
        # Always flag whichever side contains "without proof" as soundness regression
        pr = kw.get("input") or ""
        marker_a = pr.split("=== MANUSCRIPT B ===")[0]
        bad_side = "A" if "without proof" in marker_a else "B"
        good_side = "B" if bad_side == "A" else "A"
        reply = json.dumps({
            "winner": good_side, "soundness_winner": good_side, "clarity_winner": good_side,
            "soundness_regression_in": bad_side, "reasons": ["Unsupported global optimality claim"],
        })
        return subprocess.CompletedProcess(cmd, 0, stdout=reply, stderr="")

    cmp_res = review_panel.run_compare(v2, pdir / "main.tex", out_dir=tmp_path / "cmp_out", rounds=3, runner=fake_cmp_runner)
    assert cmp_res["verdict"] == "revert_soundness_regression"
    assert cmp_res["counts"]["candidate_soundness_regressions"] == 3
