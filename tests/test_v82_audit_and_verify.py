"""Dual positive & negative mutation tests for RDS v8.2 audit, isolation, ratchet, bench, and `rds verify`."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
for _p in (
    str(ROOT / "skills" / "paper-write" / "scripts"),
    str(ROOT / "skills" / "paper-figure-craft" / "scripts"),
    str(ROOT / "skills" / "research-gate" / "scripts"),
    str(ROOT / "scripts"),
):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from rds.doc import fig_audit as audit_figure_taste  # noqa: E402
from rds.doc import audit_claims as manuscript_formal  # noqa: E402
from rds.doc import gate as paper_gate  # noqa: E402
from rds.doc import audit_behavior as polish_diff  # noqa: E402
import program  # noqa: E402
import rds_cli  # noqa: E402
import rds_resources  # noqa: E402
from rds.doc import review_panel as review_panel  # noqa: E402


def test_review_panel_true_isolation_bib_copy_and_rw_reuse(tmp_path):
    pdir = tmp_path / "paper"
    pdir.mkdir()
    (pdir / "refs.bib").write_text("@article{a2024, title={T}, author={A}, year={2024}}\n", encoding="utf-8")
    (pdir / "SECRET_NOTES.md").write_text("DO NOT LEAK", encoding="utf-8")
    main_tex = pdir / "main.tex"
    main_tex.write_text(
        "\\begin{abstract}Core result.\\end{abstract}\n"
        "\\section{Introduction}Prior work \\cite{a2024}.\n"
        "\\section{Method}Initial equation.\n",
        encoding="utf-8",
    )

    seen_cwds: list[Path] = []

    def fake_runner(cmd, **kw):
        cwd = Path(kw["cwd"]).resolve()
        seen_cwds.append(cwd)
        # Reviewer MUST run inside isolated temp bundle, never original paper dir
        assert cwd != pdir.resolve()
        assert not (cwd / "SECRET_NOTES.md").exists()
        assert (cwd / "paper.tex").is_file()
        assert (cwd / "refs.bib").is_file()
        reply = json.dumps({
            "score_6": 4.5, "confidence": 4, "claim_alignment": "supported",
            "summary": "Clear.", "strengths": ["Clean"], "weaknesses": [], "blockers": [], "sources_consulted": [],
        })
        return subprocess.CompletedProcess(cmd, 0, stdout=reply, stderr="")

    out_dir = tmp_path / "rev"
    res = review_panel.run_panel(pdir, out_dir=out_dir, runner=fake_runner, history_dir=tmp_path / "hist")
    assert res["ok"] is True and res["isolated_cwd"] is True and len(seen_cwds) == 1
    assert res["rw_sha256"]

    # Editing Method only preserves rw_sha256 (reusable=True)
    main_tex.write_text(
        "\\begin{abstract}Core result.\\end{abstract}\n"
        "\\section{Introduction}Prior work \\cite{a2024}.\n"
        "\\section{Method}Improved equation with extra derivation.\n",
        encoding="utf-8",
    )
    reuse_ok = review_panel.can_reuse_related_work(pdir, out_dir / "panel_summary.json")
    assert reuse_ok["reusable"] is True

    # Adding a citation or editing Abstract invalidates rw_sha256 (reusable=False)
    main_tex.write_text(
        "\\begin{abstract}Changed claim.\\end{abstract}\n"
        "\\section{Introduction}Prior work \\cite{a2024,b2025}.\n"
        "\\section{Method}Improved equation.\n",
        encoding="utf-8",
    )
    reuse_stale = review_panel.can_reuse_related_work(pdir, out_dir / "panel_summary.json")
    assert reuse_stale["reusable"] is False


def test_review_panel_pitch_alignment_and_code_audit_with_paper(tmp_path):
    pdir = tmp_path / "paper"
    pdir.mkdir()
    (pdir / "main.tex").write_text("\\begin{abstract}Zero-residual gating prevents long-horizon drift.\\end{abstract}\n\\section{Intro}Body.\n", encoding="utf-8")
    code_dir = tmp_path / "src"
    code_dir.mkdir()
    (code_dir / "eval.py").write_text("def score(y, yh): return sum(abs(a-b) for a,b in zip(y,yh))\n", encoding="utf-8")
    fig = tmp_path / "fig1.png"
    fig.write_bytes(b"\x89PNG\r\n\x1a\n")

    def fake_pitch_runner(cmd, **kw):
        cwd = Path(kw["cwd"]).resolve()
        assert cwd != pdir.resolve()
        assert (cwd / "fig1.png").is_file()
        reply = json.dumps({
            "open_problem": "Vision transformer inference is slow on ImageNet.",
            "why_prior_fail": "Static token dropping discards salient patches.",
            "one_change": "Unrelated vision transformer token pruning speeds up ImageNet.",
            "lab_bookkeeping": [],
            "ready_to_draft": True,
        })
        return subprocess.CompletedProcess(cmd, 0, stdout=reply, stderr="")

    pres = review_panel.run_pitch(
        pdir, out_dir=tmp_path / "pitch_out", venue="ICML", model="m", effort="high", timeout=30,
        image=fig, author_claim="Zero-residual gating eliminates rollout drift on hydrology.", runner=fake_pitch_runner,
    )
    assert pres["ok"] is True and pres["claim_alignment_warning"] is True

    def fake_code_runner(cmd, **kw):
        cwd = Path(kw["cwd"]).resolve()
        assert cwd != code_dir.resolve()
        assert (cwd / "code" / "src" / "eval.py").is_file()
        assert (cwd / "paper.tex").is_file()
        reply = json.dumps({
            "soundness_5": 2.0, "summary": "Found metric axis bug.",
            "issues": [{"severity": "critical", "fix_type": "code", "where": "code/src/eval.py:1",
                        "summary": "Sum instead of mean", "pattern": "sum(abs", "smoke_assertion": "assert len(y)>0"}],
            "sources_consulted": [],
        })
        return subprocess.CompletedProcess(cmd, 0, stdout=reply, stderr="")

    cres = review_panel.run_code_audit([code_dir], out_dir=tmp_path / "ca_out", paper_target=pdir, runner=fake_code_runner)
    assert cres["ok"] is True and cres["clean"] is False and cres["blocking_count"] == 1 and cres["with_paper"] is True


def test_pairwise_3_to_5_sequential_ratchet_and_simplicity_tiebreak(tmp_path):
    # Direct verdict rules
    assert review_panel.pairwise_verdict({"candidate": 3, "baseline": 0, "tie": 0})[0] == "keep_candidate"
    assert review_panel.pairwise_verdict({"candidate": 2, "baseline": 1, "tie": 0})[0] == "need_more"
    assert review_panel.pairwise_verdict({"candidate": 2, "baseline": 2, "tie": 1, "candidate_simpler": 4, "candidate_soundness_regressions": 0})[0] == "keep_candidate"
    assert review_panel.pairwise_verdict({"candidate": 2, "baseline": 2, "tie": 1, "candidate_simpler": 1, "candidate_soundness_regressions": 0})[0] == "keep_baseline"
    assert review_panel.pairwise_verdict({"candidate": 3, "baseline": 0, "tie": 0, "candidate_soundness_regressions": 2})[0] == "revert_soundness_regression"

    # End-to-end auto-escalation from 3 -> 5 rounds on 2-1 inconclusive split
    a = tmp_path / "cand.tex"
    b = tmp_path / "base.tex"
    a.write_text("CANDIDATE_MARKER short clear claim.\n", encoding="utf-8")
    b.write_text("BASELINE_MARKER verbose old claim.\n", encoding="utf-8")
    calls = {"n": 0}
    outcomes = ["candidate", "baseline", "candidate", "tie", "baseline"]  # 2-1 at 3 -> escalate -> 2-2-1 at 5

    def fake_cmp(cmd, **kw):
        idx = calls["n"]
        calls["n"] += 1
        pr = kw.get("input") or ""
        a_is_cand = "CANDIDATE_MARKER" in pr.split("=== MANUSCRIPT B ===")[0]
        target_side = outcomes[idx]
        if target_side == "tie":
            w = "tie"
        elif target_side == "candidate":
            w = "A" if a_is_cand else "B"
        else:
            w = "B" if a_is_cand else "A"
        simp = "A" if a_is_cand else "B"
        reply = json.dumps({"winner": w, "soundness_winner": "tie", "clarity_winner": w, "soundness_regression_in": "none", "simpler": simp, "reasons": ["Leaner"]})
        return subprocess.CompletedProcess(cmd, 0, stdout=reply, stderr="")

    res = review_panel.run_compare(a, b, out_dir=tmp_path / "cmp", rounds=3, max_rounds=5, adaptive=True, runner=fake_cmp)
    assert calls["n"] == 5
    assert res["verdict"] == "keep_candidate"
    assert res["counts"]["candidate_simpler"] == 5


def test_polish_diff_stage_discipline_and_derived_ratios():
    old = "\\begin{tabular}{lr}Base & 0.40 \\\\ Ours & 0.80 \\\\\\end{tabular}\nWe observe strong gains."
    # Negative science mutation: adding caveats without changing code/results/tables/math fails
    hedged_only = old + " Although in our experimental setting this may not generalize, we acknowledge this caveat."
    sci_bad = polish_diff.compare_texts(old, hedged_only, stage="science")
    assert sci_bad["passed"] is False and any("SCOPE-SCI-DISCLAIMER" in e for e in sci_bad["errors"])

    # Positive science pass: modifying results/table allows adding a scope statement
    sci_ok = polish_diff.compare_texts(old, hedged_only, stage="science", changed_files=["results/exp1.json"])
    assert sci_ok["passed"] is True

    # Negative story mutation: touching code or adding hedge fails
    story_bad = polish_diff.compare_texts(old, hedged_only, stage="story", changed_files=["src/train.py"])
    assert story_bad["passed"] is False and any("SCOPE-STORY-EVIDENCE" in e for e in story_bad["errors"])
    assert any("SCOPE-STORY-HEDGE" in e for e in story_bad["errors"])

    # Positive language pass: derived 2x ratio and +100% change from 0.40 & 0.80 are accepted
    lang_ok = polish_diff.compare_texts(old, old + " This yields a 2x improvement (+100\\%).", stage="language")
    assert lang_ok["passed"] is True


def test_manuscript_formal_ci_provenance_and_paper_gate_percent_and_host_leaks(tmp_path):
    pdir = tmp_path / "paper"
    (pdir / "results").mkdir(parents=True)
    (pdir / "main.tex").write_text(
        "\\section{Results}\nWe evaluate using main_exp and report 95\\% accuracy.\n",
        encoding="utf-8",
    )
    (pdir / "results" / "main_exp.json").write_text(json.dumps({"mean": 0.75, "ci95": [0.70, 0.80], "n": 50}), encoding="utf-8")
    (pdir / "results" / "stale_v0.json").write_text(json.dumps({"mean": 0.50, "ci95": [0.40, 0.60], "n": 50}), encoding="utf-8")

    # Positive CI + advisory stale file warning
    errs, stats = manuscript_formal.verify_manuscript(pdir)
    assert errs == [] and stats["ci_intervals_checked"] == 2
    assert any("PROV-UNREFERENCED-RESULT" in w and "stale_v0.json" in w for w in stats["warnings"])

    # Negative mutation: inverted CI and point outside CI fail hard
    (pdir / "results" / "main_exp.json").write_text(json.dumps({"mean": 0.92, "ci95": [0.80, 0.70], "n": 50}), encoding="utf-8")
    errs_bad, _ = manuscript_formal.verify_manuscript(pdir)
    assert any("PROV-CI-INVERTED" in e for e in errs_bad)
    assert any("PROV-POINT-OUTSIDE-CI" in e for e in errs_bad)

    # paper_gate unescaped % & comment host-path leak mutations
    (pdir / "results" / "main_exp.json").write_text(json.dumps({"mean": 0.75, "ci95": [0.70, 0.80], "n": 50}), encoding="utf-8")
    assert paper_gate.main([str(pdir)]) == 0

    (pdir / "main.tex").write_text(
        "% compiled under /" + "home/alice/secret/\n"
        "\\begin{figure}\\caption{Improves by 12% over baseline}\\end{figure}\n",
        encoding="utf-8",
    )
    assert paper_gate.main([str(pdir)]) == 1
    rep_txt = (pdir / "paper_gate_report.md").read_text(encoding="utf-8")
    assert "host-path-leak" in rep_txt and "unescaped-percent" in rep_txt


def test_audit_figure_excess_margin_and_seal_eval_hash_and_stage_timer(tmp_path):
    # 1. Excess margin advisory warning on PNG (non-blocking PASS)
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (800, 400), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle([20, 20, 300, 380], fill=(20, 40, 80))  # leaves >60% right blank margin
    png = tmp_path / "margin_test.png"
    img.save(png)
    fig_res = audit_figure_taste.audit_figure(png)
    assert fig_res["status"] == "PASS"
    assert any("excess_margin" in w for w in fig_res["warnings"])

    # 2. seal_run_spec with eval_hash integrity
    ev = tmp_path / "eval_metrics.py"
    ev.write_text("def eval_all(): return 1.0\n", encoding="utf-8")
    sealed = program.seal_run_spec(
        tmp_path / "run1", run_id="r1", proposition="P1", pass_line="r2>=0.9", falsify_line="r2<0.7",
        repo_root=tmp_path, eval_files=[ev],
    )
    assert sealed["payload"]["eval_hash"] and len(sealed["payload"]["eval_hash"]) == 64
    assert program.verify_run_spec(tmp_path / "run1")["ok"] is True

    # 3. stage_timer & summarize_stage_timings + micro bench
    tlog = tmp_path / "timing.jsonl"
    with rds_resources.stage_timer("preprocess", work=100, unit="items", resource="cpu", path=tlog):
        _ = sum(range(1000))
    recs = [json.loads(ln) for ln in tlog.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(recs) == 1 and recs[0]["name"] == "preprocess" and recs[0]["ok"] is True
    summ = rds_resources.summarize_stage_timings(
        [{"name": "preprocess", "work": 1000, "peak": 1e9, "unit": "items"}],
        [{"name": "preprocess", "work": 100, "wall_s": 0.5, "ok": True, "gpu_mem_peak_bytes": 90, "gpu_mem_capacity_bytes": 100}],
    )
    assert summ["advisory"] is True
    assert any("profile_stage" in f for f in summ["rows"][0]["flags"])
    assert any("memory_high" in f for f in summ["rows"][0]["flags"])
    disk_res = rds_resources.probe_disk_read(tmp_path, read_mb=1)
    assert disk_res["seq_read_mb_s"] > 0 and "measured" in disk_res["seq_read_source"]


def test_rds_verify_one_shot_cli(tmp_path, capsys):
    proj = tmp_path / "proj"
    (proj / "latex" / "results").mkdir(parents=True)
    (proj / "latex" / "main.tex").write_text("\\section{Intro}\nClean 95\\% result using m1.\n", encoding="utf-8")
    (proj / "latex" / "results" / "m1.json").write_text(json.dumps({"mean": 0.8, "ci95": [0.75, 0.85], "n": 20}), encoding="utf-8")

    rc_ok = rds_cli.main(["verify", str(proj / "latex"), "--json"])
    out_ok = json.loads(capsys.readouterr().out)
    assert rc_ok == 0 and out_ok["ok"] is True and "paper_gate" in out_ok["checks_run"]

    # Negative mutation: bare 95% fails `rds verify` with Exit-1
    (proj / "latex" / "main.tex").write_text("\\section{Intro}\nBroken 95% result using m1.\n", encoding="utf-8")
    rc_bad = rds_cli.main(["verify", str(proj / "latex"), "--json"])
    out_bad = json.loads(capsys.readouterr().out)
    assert rc_bad == 1 and out_bad["ok"] is False and any("unescaped-percent" in e for e in out_bad["errors"])
