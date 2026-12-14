"""Anti-regression prose locks, 4 anti-whack-a-mole detectors, clean scan boundary & monotonic ratchet tests."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for sub in (ROOT / "scripts", ROOT / "skills" / "paper-write" / "scripts", ROOT / "tests"):
    if str(sub) not in sys.path:
        sys.path.insert(0, str(sub))

import paper_body_hygiene as pbh  # noqa: E402
import paper_narrative_checks as pnc  # noqa: E402
import paper_prose_ratchet as ppr  # noqa: E402
import rds_cli  # noqa: E402
from test_plain_check_calibration import PRE_AI_ABSTRACTS  # noqa: E402


def _clean_paragraph(n_words: int = 180) -> str:
    base = (
        "The model processes local patches through a shared spatial kernel and passes coarse context "
        "through a single low-resolution branch. Under matched compute, separating global mixing from "
        "local filtering stabilizes optimization and preserves sharp edges across unseen resolutions. "
    )
    out = []
    while len(" ".join(out).split()) < n_words:
        out.append(base)
    return " ".join(out)


def test_zero_false_positives_on_all_12_pre_ai_classics() -> None:
    assert len(PRE_AI_ABSTRACTS) == 12
    fps = []
    for name, text in PRE_AI_ABSTRACTS.items():
        for sec in ("Introduction", "Experiments", "Analysis"):
            diags, _ = ppr.check_anti_regression_prose([("classic.tex", f"\\section{{{sec}}}\n{text}\n")])
            for d in diags:
                fps.append((name, sec, d["code"], d["observed"]))
    assert fps == [], f"Unexpected false positives on pre-AI classics: {fps}"


def test_four_anti_whackamole_detectors_and_exemptions() -> None:
    # 1. Method: excessive Appendix~\ref escape pointers + dense non-theory inline math
    math_block = " ".join(
        f"The operator updates $x_{i} = f(z_{i})$ with weight $\\alpha_{i}$ and scale $\\beta_{i}$ "
        f"producing residual $r_{i}$ under bound $\\gamma_{i}$ and step $\\eta_{i}$ across layer $l_{i}$."
        for i in range(1, 12)
    )
    app_refs = " ".join(f"Details appear in Appendix~\\ref{{app:s{i}}}." for i in range(1, 7))
    method_sec = (
        "\\section{Method}\n"
        f"{_clean_paragraph(140)} {math_block} {app_refs}\n"
        "\\subsection{Stability Analysis}\n"
        + " ".join(f"Given $u_{i} \\in \\mathbb{{R}}^d$, $\\|T(u_{i})\\|_2 \\le \\rho_{i} \\|u_{i}\\|_2$." for i in range(1, 20))
        + "\n"
    )

    # 2. Experiments: em-dash caveat sprawl + audit-speak
    exp_sec = (
        "\\section{Experiments}\n"
        "On the first dataset---where prior scans overfit---our block leads in 4/5 scenes with a paired bootstrap 95\\% CI "
        "above zero---and the worst scene--seed remains positive---offering no evidence that extra directions help. "
        "Across recipes---even when the baseline was untimed---the minimum margin stays stable---and CIs span zero on noisy splits---"
        "matching 9/11 clips cleanly. "
        + _clean_paragraph(140)
        + "\n"
    )

    # 3. Analysis / Mechanism (previously invisible section title): result number wall + audit-speak + table readback
    analysis_sec = (
        "\\section{Mechanism, Receptive Fields, and Module Trade-Off}\n"
        "\\begin{table}\\begin{tabular}{lcc}Method & A & B\\\\ Ours & 9.01 & 569.2\\\\ Base & 1.80 & 109.42\\\\ Small & 1.08 & 31.39\\\\ \\end{tabular}\\end{table}\n"
        "Comparing table rows directly across receptive-field sweeps, our block obtains 9.01, 569.2, 1.80, 109.42, 1.08, and 31.39 "
        "in the measured spatial profile without changing the overall kernel topology.\n\n"
        "Follow-up sweeps report 32.14 dB, 31.85 dB, 30.92 dB, 33.41 dB, 34.12 dB, 0.941 SSIM, 0.935 SSIM, "
        "0.928 SSIM, +0.42 dB, +0.35 dB, +0.29 dB, 1.45x speedup, 1.62x speedup, 2.10x reach, 4.18 ms, 5.22 ms, "
        "6.11 ms, 8.04 ms, 9.15 ms, and 10.32 ms in 11/11 scenes with worst seed positive, minimum margin positive, "
        "and CIs span zero within noise. "
        + _clean_paragraph(110)
        + "\n"
    )

    # 4. Theory & Setup sections MUST be exempt
    theory_sec = (
        "\\section{Theoretical Stability Analysis}\n"
        + " ".join(f"For all $x_{i} \\in \\mathcal{{X}}$, $\\|g(x_{i})\\| \\le L_{i}\\|x_{i}\\| + \\epsilon_{i}$." for i in range(1, 45))
        + "\n"
    )
    setup_sec = (
        "\\section{Experimental Setup}\n"
        "We evaluate 4/5 scenes, 9/11 clips, worst seed splits, across recipes with 32.1 dB, 31.8 dB, 30.9 dB, "
        "33.4 dB, 34.1 dB, 35.2 dB---and Appendix~\\ref{app:a} Appendix~\\ref{app:b} Appendix~\\ref{app:c} "
        "Appendix~\\ref{app:d} Appendix~\\ref{app:e} Appendix~\\ref{app:f}.\n"
        + _clean_paragraph(120)
        + "\n"
    )

    full = "\n".join([method_sec, exp_sec, analysis_sec, theory_sec, setup_sec])
    res = pnc.check_narrative_texts([("main.tex", full)])
    codes = {d["code"] for d in res["diagnostics"]}
    for expected in (
        "NARR-PROSE-NUM-WALL",
        "NARR-AUDIT-SPEAK-IN-PROSE",
        "NARR-WHACKAMOLE-DEFENSE",
        "NARR-SECTION-MATH-DENSITY",
        "NARR-RESULTS-READBACK",
    ):
        assert expected in codes, (expected, codes)

    # Every new diagnostic carries all 6 guided fields and never flags Theory or Setup
    for d in res["diagnostics"]:
        for field in ("code", "severity", "observed", "move_to", "rewrite_move", "guardrail"):
            assert d.get(field), (field, d)
        loc = str(d.get("location") or "")
        assert "theoretical_stability" not in loc, d
        assert "experimental_setup" not in loc, d

    # Pure theory subsection inside an otherwise prose-only Method section must NOT trigger math density
    clean_method = (
        "\\section{Method}\n"
        + _clean_paragraph(260)
        + "\n\\subsection{Stability Analysis}\n"
        + " ".join(f"For $x_{i}$, $\\|T(x_{i})\\| \\le \\rho_{i} \\|x_{i}\\| + \\delta_{i}$." for i in range(1, 50))
        + "\n"
    )
    cm_diags, _ = ppr.check_anti_regression_prose([("m.tex", clean_method)])
    assert not any(d["code"] == "NARR-SECTION-MATH-DENSITY" for d in cm_diags), cm_diags


def test_clean_scan_boundary_excludes_backups_reviews_and_standalone_tikz(tmp_path: Path) -> None:
    (tmp_path / "sections").mkdir()
    (tmp_path / ".gate_backup").mkdir()
    (tmp_path / "reviews").mkdir()

    # Standalone TikZ file sorting alphabetically before main_icml.tex
    tikz_coords = " ".join(f"\\draw ({i}.10, {i}.25) -- ({i+1}.30, {i+1}.45);" for i in range(1, 25))
    (tmp_path / "a_fig_arch.tex").write_text(
        f"\\documentclass{{standalone}}\n\\begin{{document}}\n\\begin{{tikzpicture}}\n{tikz_coords}\n\\end{{tikzpicture}}\n\\end{{document}}\n",
        encoding="utf-8",
    )
    # Noisy backup, review, and ZH files that MUST be ignored
    noisy = (
        "\\section{Experiments}\n"
        "In 4/5 scenes and 9/11 clips, paired bootstrap 95\\% CI shows worst seed and minimum margin "
        "(clause one; clause two; clause three) (note a) (note b) (note c) (note d).\n"
    )
    (tmp_path / ".gate_backup" / "old.tex").write_text(noisy, encoding="utf-8")
    (tmp_path / "reviews" / "v0.tex").write_text(noisy, encoding="utf-8")
    (tmp_path / "main_zh.tex").write_text(f"\\begin{{document}}\n{noisy}\n\\end{{document}}\n", encoding="utf-8")

    # Clean main manuscript with an inline TikZ block too
    (tmp_path / "sections" / "intro.tex").write_text(
        "\\section{Introduction}\n"
        + _clean_paragraph(220)
        + f"\n\\begin{{tikzpicture}}\n{tikz_coords}\n\\end{{tikzpicture}}\n",
        encoding="utf-8",
    )
    (tmp_path / "main_icml.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\n\\input{sections/intro}\n\\end{document}\n",
        encoding="utf-8",
    )

    # 1. Auto-discovery (without paper_gate.json) skips standalone TikZ and picks main_icml.tex
    res_auto = pnc.check_paper_dir(tmp_path)
    assert res_auto["checked_files"] == 1
    assert res_auto["warnings"] == [], res_auto["warnings"]
    assert res_auto["parse_coverage"]["body_parenthetical_profile"]["eligible_count"] == 0

    # 2. Explicit cfg["main_tex"] takes precedence
    res_cfg = pnc.check_paper_dir(tmp_path, cfg={"main_tex": "main_icml.tex"})
    assert res_cfg["checked_files"] == 1
    assert res_cfg["warnings"] == []

    # 3. Embedded tikzpicture inside a section file produces zero body parenthetical hits
    paras = pbh.extract_body_paragraphs((tmp_path / "sections" / "intro.tex").read_text(encoding="utf-8"), "intro.tex")
    assert pbh.profile_body_parentheticals(paras)["count"] == 0


def test_monotonic_ratchet_blocks_shrink_whackamole_and_regressions(tmp_path: Path) -> None:
    base = {
        "schema": "rds.prose_ratchet.v1",
        "main_word_units": 1000,
        "composite_clutter_index": 20.0,
        "totals": {
            "result_num_per_1k": 20.0,
            "inline_math_per_1k": 20.0,
            "paren_per_1k": 10.0,
            "emdash_per_1k": 1.0,
            "audit_speak_count": 0,
            "appendix_ref_count": 2,
        },
        "sections": {
            "analysis": {
                "title": "Analysis",
                "words": 400,
                "result_num_per_1k": 22.0,
                "inline_math_per_1k": 18.0,
                "audit_speak_count": 0,
            },
        },
    }

    # Identical or improved passes
    improved = json.loads(json.dumps(base))
    improved["totals"]["paren_per_1k"] = 5.0
    improved["totals"]["result_num_per_1k"] = 16.0
    assert ppr.compare_ratchet(base, improved)["ok"] is True

    # Scope shrink blocks (<70% of baseline words)
    shrunk = json.loads(json.dumps(base))
    shrunk["main_word_units"] = 500
    r_shrink = ppr.compare_ratchet(base, shrunk)
    assert not r_shrink["ok"] and any("RATCHET-SCOPE-SHRINK" in e for e in r_shrink["errors"])

    # Whack-a-mole transfer blocks (parens down, em-dashes + Appendix refs up)
    whack = json.loads(json.dumps(base))
    whack["totals"]["paren_per_1k"] = 2.0
    whack["totals"]["emdash_per_1k"] = 4.5
    whack["totals"]["appendix_ref_count"] = 6
    r_whack = ppr.compare_ratchet(base, whack)
    assert not r_whack["ok"] and any("RATCHET-WHACKAMOLE-TRANSFER" in e for e in r_whack["errors"])

    # Section-level regression blocks
    sec_reg = json.loads(json.dumps(base))
    sec_reg["sections"]["analysis"]["result_num_per_1k"] = 60.0
    sec_reg["sections"]["analysis"]["audit_speak_count"] = 3
    r_sec = ppr.compare_ratchet(base, sec_reg)
    assert not r_sec["ok"] and any("RATCHET-SECTION-REGRESSION" in e for e in r_sec["errors"])

    # Same-path guard: failing --ratchet must NOT overwrite baseline when save_path == baseline_path
    pdir = tmp_path / "paper"
    pdir.mkdir()
    tex = pdir / "main.tex"
    tex.write_text(f"\\documentclass{{article}}\n\\begin{{document}}\n\\section{{Analysis}}\n{_clean_paragraph(260)}\n\\end{{document}}\n", encoding="utf-8")
    snap = tmp_path / "ratchet.json"
    saved = ppr.run_ratchet_cli(pdir, save_path=snap)
    assert saved["ok"] and snap.is_file()
    orig_snap = snap.read_text(encoding="utf-8")

    tex.write_text(
        "\\documentclass{article}\n\\begin{document}\n\\section{Analysis}\n"
        + _clean_paragraph(260)
        + " In 4/5 scenes and 9/11 clips, paired bootstrap 95\\% CI gives worst seed and minimum margin "
        + "with Appendix~\\ref{a} Appendix~\\ref{b} Appendix~\\ref{c} Appendix~\\ref{d}.\n\\end{document}\n",
        encoding="utf-8",
    )
    failed = ppr.run_ratchet_cli(pdir, baseline_path=snap, save_path=snap)
    assert not failed["ok"]
    assert snap.read_text(encoding="utf-8") == orig_snap


def test_rds_verify_ratchet_cli_end_to_end_and_budgets(tmp_path: Path, capsys) -> None:
    pdir = tmp_path / "manuscript"
    pdir.mkdir()
    (pdir / "main.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\n"
        f"\\section{{Introduction}}\n{_clean_paragraph(220)}\n"
        f"\\section{{Analysis}}\n{_clean_paragraph(220)}\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    snap = tmp_path / "baseline_ratchet.json"

    # Save baseline via rds verify --save-ratchet
    rc_save = rds_cli.main(["verify", str(pdir), "--save-ratchet", str(snap), "--json"])
    out_save = json.loads(capsys.readouterr().out)
    assert rc_save == 0 and out_save["ok"] is True
    assert "prose_ratchet" in out_save["checks_run"]
    assert snap.is_file()

    # Unchanged draft passes --ratchet
    rc_pass = rds_cli.main(["verify", str(pdir), "--ratchet", str(snap), "--json"])
    out_pass = json.loads(capsys.readouterr().out)
    assert rc_pass == 0 and out_pass["ok"] is True

    # Regressed draft fails --ratchet with exit 1
    (pdir / "main.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\n"
        f"\\section{{Introduction}}\n{_clean_paragraph(220)}\n"
        f"\\section{{Analysis}}\n{_clean_paragraph(220)} "
        "In 4/5 scenes and 9/11 clips---across recipes---paired bootstrap 95\\% CI shows worst seed and minimum margin "
        "with Appendix~\\ref{a} Appendix~\\ref{b} Appendix~\\ref{c} Appendix~\\ref{d}.\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    rc_fail = rds_cli.main(["verify", str(pdir), "--ratchet", str(snap), "--json"])
    out_fail = json.loads(capsys.readouterr().out)
    assert rc_fail == 1 and out_fail["ok"] is False
    assert any("RATCHET-" in e for e in out_fail["errors"]), out_fail["errors"]

    # --repo + --ratchet mutual exclusion -> exit 2
    rc_excl = rds_cli.main(["verify", "--repo", str(tmp_path), "--ratchet", str(snap), "--json"])
    _ = capsys.readouterr()
    assert rc_excl == 2

    # Missing LaTeX + --ratchet -> exit 1
    empty = tmp_path / "empty_dir"
    empty.mkdir()
    rc_empty = rds_cli.main(["verify", str(empty), "--ratchet", str(snap), "--json"])
    out_empty = json.loads(capsys.readouterr().out)
    assert rc_empty == 1 and any("no LaTeX sources" in e for e in out_empty["errors"])

    # Line & Charter byte budgets
    cli_lines = len((ROOT / "scripts" / "rds_cli.py").read_text(encoding="utf-8").splitlines())
    must_read_bytes = sum(
        len((ROOT / "skills" / "paper-write" / rel).read_bytes())
        for rel in ("SKILL.md", "references/writing-craft.md")
    )
    assert cli_lines <= 650, f"rds_cli.py grew to {cli_lines}L (>650)"
    assert must_read_bytes <= 12288, f"paper-write must_read grew to {must_read_bytes}B (>12288)"


def test_cold_review_p1_fixes_commented_inputs_renames_cfg_and_corrupt_json(tmp_path: Path, capsys) -> None:
    # P1-1: commented-out \input, \begin{comment}\input, verbatim \input, and .gate_backup \input are NOT expanded
    p1_dir = tmp_path / "p1_comments"
    (p1_dir / "sections").mkdir(parents=True)
    (p1_dir / ".gate_backup").mkdir(parents=True)
    poison = (
        "\\section{Old}\nIn 4/5 scenes and 9/11 clips, paired bootstrap 95\\% CI shows worst seed, "
        "minimum margin, and within noise.\n"
    )
    (p1_dir / "sections" / "old.tex").write_text(poison, encoding="utf-8")
    (p1_dir / ".gate_backup" / "old.tex").write_text(poison, encoding="utf-8")
    (p1_dir / "sections" / "intro.tex").write_text(f"\\section{{Introduction}}\n{_clean_paragraph(200)}\n", encoding="utf-8")
    (p1_dir / "main.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\n"
        "\\input{sections/intro}\n"
        "% \\input{sections/old}\n"
        "\\begin{comment}\n\\input{sections/old}\n\\end{comment}\n"
        "\\begin{verbatim}\n\\input{sections/old}\n\\end{verbatim}\n"
        "\\input{.gate_backup/old}\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    r_p1 = pnc.check_paper_dir(p1_dir)
    assert r_p1["parse_coverage"]["prose_ratchet_profile"]["totals"]["audit_speak_count"] == 0, r_p1["warnings"]

    # P1-2: renaming Analysis -> Diagnostics cannot bypass section regression lock
    base_ren = {
        "schema": "rds.prose_ratchet.v1",
        "main_word_units": 600,
        "totals": {
            "result_num_per_1k": 15.0, "inline_math_per_1k": 10.0, "paren_per_1k": 5.0,
            "emdash_per_1k": 0.5, "audit_speak_count": 0, "appendix_ref_count": 1,
        },
        "sections": {
            "introduction": {"order_index": 0, "title": "Introduction", "words": 300, "result_num_per_1k": 5.0, "inline_math_per_1k": 5.0, "audit_speak_count": 0},
            "analysis": {"order_index": 1, "title": "Analysis", "words": 300, "result_num_per_1k": 25.0, "inline_math_per_1k": 15.0, "audit_speak_count": 0},
        },
    }
    renamed_bad = json.loads(json.dumps(base_ren))
    del renamed_bad["sections"]["analysis"]
    renamed_bad["sections"]["diagnostics"] = {
        "order_index": 1, "title": "Diagnostics", "words": 300,
        "result_num_per_1k": 58.0, "inline_math_per_1k": 15.0, "audit_speak_count": 2,
    }
    r_ren = ppr.compare_ratchet(base_ren, renamed_bad)
    assert not r_ren["ok"] and any("analysis->diagnostics" in e for e in r_ren["errors"]), r_ren

    # P1-3: rds verify --save-ratchet / --ratchet honors paper_gate.json main_tex over decoy main.tex
    p3_dir = tmp_path / "p3_cfg"
    p3_dir.mkdir()
    (p3_dir / "paper_gate.json").write_text(json.dumps({"main_tex": "camera_ready.tex"}), encoding="utf-8")
    (p3_dir / "main.tex").write_text(f"\\documentclass{{article}}\n\\begin{{document}}\n{poison}\n\\end{{document}}\n", encoding="utf-8")
    (p3_dir / "camera_ready.tex").write_text(
        f"\\documentclass{{article}}\n\\begin{{document}}\n\\section{{Analysis}}\n{_clean_paragraph(220)}\n\\end{{document}}\n",
        encoding="utf-8",
    )
    snap_p3 = tmp_path / "p3_snap.json"
    rc3 = rds_cli.main(["verify", str(p3_dir), "--save-ratchet", str(snap_p3), "--json"])
    _ = capsys.readouterr()
    assert rc3 == 0
    saved_p3 = json.loads(snap_p3.read_text(encoding="utf-8"))
    assert saved_p3["totals"]["audit_speak_count"] == 0, saved_p3

    # P1-4: corrupt / non-dict / negative / bad-schema baseline JSON fails gracefully with RATCHET-INVALID-BASELINE
    for idx, raw_bad in enumerate(("{not json", "[]", json.dumps({"schema": "wrong"}), json.dumps({"schema": "rds.prose_ratchet.v1", "main_word_units": -5, "totals": {}}))):
        bad_snap = tmp_path / f"bad_{idx}.json"
        bad_snap.write_text(raw_bad, encoding="utf-8")
        rc_bad = rds_cli.main(["verify", str(p3_dir), "--ratchet", str(bad_snap), "--json"])
        out_bad = json.loads(capsys.readouterr().out)
        assert rc_bad == 1 and not out_bad["ok"]
        assert any("RATCHET-INVALID-BASELINE" in e for e in out_bad["errors"]), (raw_bad, out_bad)

