"""Dual positive & negative regression suite for v8.28.26 whole-repo paper suite, anti-regression lock & review integration."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _sub in (ROOT / "scripts", ROOT / "skills" / "paper-write" / "scripts", ROOT / "tests"):
    if str(_sub) not in sys.path:
        sys.path.insert(0, str(_sub))

import check_routes  # noqa: E402
import paper_suite as ps  # noqa: E402
import rds_cli  # noqa: E402
import review_panel as rp  # noqa: E402
import test_doc_hygiene as tdh  # noqa: E402
import test_readme_contract as trc  # noqa: E402


def _make_mini_png(path: Path, size: tuple[int, int] = (720, 420)) -> None:
    from PIL import Image, ImageDraw

    im = Image.new("RGB", size, (255, 255, 255))
    draw = ImageDraw.Draw(im)
    draw.rectangle([80, 70, size[0] - 80, size[1] - 70], outline=(30, 60, 120), width=4)
    draw.line([120, size[1] - 110, size[0] - 120, 110], fill=(200, 60, 50), width=5)
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path, format="PNG")


def _build_synthetic_repo(
    base: Path,
    *,
    with_blog_tell: bool = True,
    with_resizebox: bool = True,
    with_sparse_table: bool = False,
    with_bad_fig: bool = False,
    with_codename: bool = False,
    custom_main: str = "main.tex",
    with_gate_json: bool = False,
) -> dict[str, Path]:
    (base / "sections").mkdir(parents=True, exist_ok=True)
    (base / "figures").mkdir(parents=True, exist_ok=True)
    (base / "references.bib").write_text(
        "@inproceedings{smith2024, title={Alpha}, author={Smith, A.}, year={2024}}\n"
        "@inproceedings{jones2025, title={Beta}, author={Jones, B.}, year={2025}}\n",
        encoding="utf-8",
    )
    if with_gate_json:
        (base / "paper_gate.json").write_text(json.dumps({"main_tex": custom_main, "venue": "acl"}), encoding="utf-8")

    main_p = base / custom_main
    main_p.write_text(
        "\\documentclass[11pt]{article}\n\\usepackage[review]{acl}\n\\usepackage{booktabs}\n\\usepackage{graphicx}\n"
        "\\title{Compact Study of Recurrent Decoders}\n"
        "\\begin{document}\n\\begin{abstract}\n"
        "We evaluate a recurrent decoder across three length regimes and measure perplexity and accuracy "
        "on standard benchmarks.\n\\end{abstract}\n"
        "\\input{sections/intro}\n\\input{sections/method}\n\\input{sections/experiments}\n\\input{sections/limitations}\n"
        "\\bibliography{references}\n\\end{document}\n",
        encoding="utf-8",
    )
    (base / "sections" / "intro.tex").write_text(
        "\\section{Introduction}\\label{sec:intro}\n"
        "Prior sequence models rely on fixed attention windows \\cite{smith2024}. "
        "Earlier work also analyzed bounded memory states \\cite{jones2025}. "
        "Our method fails under extreme sequence truncation and degrades when state rank collapses.\n",
        encoding="utf-8",
    )
    fig_block = ""
    if with_bad_fig:
        fig_png = base / "figures" / "fig_probe.png"
        _make_mini_png(fig_png)
        (base / "figures" / "make_fig_probe.py").write_text(
            "import matplotlib.pyplot as plt\nplt.rcParams['font.size'] = 5.0\nplt.plot([1,2],[3,4])\nplt.savefig('fig_probe.png')\n",
            encoding="utf-8",
        )
        fig_block = "\\begin{figure}[t]\\centering\\includegraphics[width=0.8\\linewidth]{figures/fig_probe.png}\\caption{Probe curve.}\\label{fig:probe}\\end{figure}\nSee Figure~\\ref{fig:probe}.\n"
    code_lbl = "\\label{app:trackb_audit}" if with_codename else "\\label{sec:method}"
    (base / "sections" / "method.tex").write_text(
        f"\\section{{Method}}{code_lbl}\n"
        "We update the hidden state linearly with a bounded decay factor and normalized residual input.\n"
        + fig_block,
        encoding="utf-8",
    )

    blog_line = "Here is the catch: naive training stalls early. " if with_blog_tell else ""
    if with_resizebox:
        tab_block = (
            "\\begin{table}[t]\\centering\\caption{Primary comparison across six metrics.}\\label{tab:main}\n"
            "\\resizebox{\\columnwidth}{!}{\\begin{tabular}{lccccccc}\\toprule\n"
            "Model & PPL & Acc & F1 & Latency & Mem & Gain & Drop \\\\\\midrule\n"
            "Base & 18.4 & 74.1 & 72.3 & 12.1 & 4.2 & 0.0 & 0.0 \\\\\n"
            "Ours & 16.2 & 78.6 & 76.9 & 11.4 & 3.9 & 4.5 & 2.2 \\\\\\bottomrule\n"
            "\\end{tabular}}\\end{table}\n"
        )
    elif with_sparse_table:
        tab_block = (
            "\\begin{table}[t]\\centering\\caption{Primary comparison.}\\label{tab:main}\n"
            "\\begin{tabular}{lccc}\\toprule\nModel & PPL & Acc & F1 \\\\\\midrule\n"
            "BaseA & -- & -- & 72.3 \\\\\nBaseB & -- & -- & 73.1 \\\\\n"
            "Ours & 16.2 & 78.6 & 76.9 \\\\\\bottomrule\\end{tabular}\\end{table}\n"
        )
    else:
        tab_block = (
            "\\begin{table}[t]\\centering\\caption{Primary comparison.}\\label{tab:main}\n"
            "\\begin{tabular}{lcc}\\toprule\nModel & PPL & Acc \\\\\\midrule\n"
            "Base & 18.4 & 74.1 \\\\\nOurs & 16.2 & 78.6 \\\\\\bottomrule\\end{tabular}\\end{table}\n"
        )

    exp_p = base / "sections" / "experiments.tex"
    exp_p.write_text(
        "\\section{Experiments}\\label{sec:exp}\n"
        f"{blog_line}Table~\\ref{{tab:main}} summarizes results across 3 seeds and 4 tasks. "
        "We obtain 16.2 perplexity versus 18.4 for the baseline, reaching 78.6 accuracy at 11.4 ms latency and 3.9 GB memory. "
        "Across 256 steps the error remains 0.14 with 95\\% CI [0.11, 0.17].\n"
        + tab_block,
        encoding="utf-8",
    )
    (base / "sections" / "limitations.tex").write_text(
        "\\section{Limitations}\\label{sec:limit}\n"
        "Our evaluation covers English corpora up to 8k tokens; behavior on multilingual streams remains untested.\n",
        encoding="utf-8",
    )
    return {"root": base, "main": main_p, "exp": exp_p, "sections_dir": base / "sections"}


def test_auto_rooting_from_section_file_in_paper_suite_and_review_panel(tmp_path: Path) -> None:
    paths = _build_synthetic_repo(tmp_path / "paper_auto", custom_main="paper_acl.tex", with_gate_json=True)

    # 1. Positive: paper_suite resolves sections/experiments.tex AND sections/ subdir upward to paper root
    root_from_file, main_from_file = ps.resolve_paper_root(paths["exp"])
    assert root_from_file == paths["root"].resolve()
    assert main_from_file == paths["main"].resolve()
    root_from_dir, main_from_dir = ps.resolve_paper_root(paths["sections_dir"])
    assert root_from_dir == paths["root"].resolve() and main_from_dir == paths["main"].resolve()

    rep_whole = ps.run_paper_suite(paths["exp"], venue="ACL")
    assert Path(rep_whole["paper_root"]).resolve() == paths["root"].resolve()
    assert len(rep_whole["active_tex_files"]) == 5
    assert "sec:intro" in rep_whole["factual_anchors"]["labels"]
    assert "smith2024" in rep_whole["factual_anchors"]["cites"]

    # 2. Negative/opt-out: --single-file stays scoped to sections/experiments.tex only
    rep_single = ps.run_paper_suite(paths["exp"], venue="ACL", single_file=True)
    assert rep_single["active_tex_files"] == ["experiments.tex"]
    assert "sec:intro" not in rep_single["factual_anchors"]["labels"]

    # 3. Positive: review_panel auto-climbs sections/experiments.tex -> paper_acl.tex (whole manuscript!)
    assert rp.resolve_paper_root_target(paths["exp"]) == paths["main"].resolve()
    cr_whole = rp.run_closeread(paths["exp"], out_dir=tmp_path / "cr_whole", venue="ACL", dry_run=True)
    titles = [s["title"] for s in cr_whole["sections"]]
    assert any("Introduction" in t for t in titles) and any("Experiments" in t for t in titles) and any("Limitations" in t for t in titles)
    assert cr_whole["sources"] == ["paper_acl.tex"]

    # 4. Negative/compat: --single-file opts out; standalone .tex without parent root stays standalone
    assert rp.resolve_paper_root_target(paths["exp"], single_file=True) == paths["exp"].resolve()
    cr_single = rp.run_closeread(paths["exp"], out_dir=tmp_path / "cr_single", venue="ACL", dry_run=True, single_file=True)
    assert all("Introduction" not in s["title"] for s in cr_single["sections"])

    standalone = tmp_path / "solo" / "draft.tex"
    standalone.parent.mkdir()
    standalone.write_text("\\section{Solo}\nStandalone draft.\n", encoding="utf-8")
    assert rp.resolve_paper_root_target(standalone) == standalone.resolve()


def test_six_dimension_scorecard_and_resizebox_deduplication(tmp_path: Path, capsys) -> None:
    paths = _build_synthetic_repo(
        tmp_path / "paper_dedup",
        with_blog_tell=True,
        with_resizebox=True,
        with_bad_fig=True,
        with_codename=True,
    )
    rc = rds_cli.main(["paper-audit", str(paths["exp"]), "--venue", "ACL", "--json"])
    assert rc == 1  # figure_craft fails on tiny_font_pt=5.0
    data = json.loads(capsys.readouterr().out)

    assert set(data["dimensions"].keys()) == set(ps.DIMENSIONS)
    assert data["overall_status"] == "FAIL"
    assert "CODENAME-LEAK" in data["dimensions"]["formal_integrity"]["codes"]
    assert not any(c.startswith(("NARR-", "TAB-")) for c in data["dimensions"]["formal_integrity"]["codes"])
    assert "NARR-BLOG-REGISTER" in data["dimensions"]["prose_ai_flavor"]["codes"]

    # Crucial single-owner deduplication: \resizebox owned ONLY by layout_geometry, NEVER double-counted in table_exhibit_parity
    assert "SHRINK_RESIZEBOX" in data["dimensions"]["layout_geometry"]["codes"]
    assert "TAB-RESIZEBOX-CRAM" not in data["dimensions"]["table_exhibit_parity"]["codes"]
    assert any(
        d["code"] == "TAB-RESIZEBOX-CRAM" and d["canonical_owner"] == "layout_geometry" and d["canonical_code"] == "SHRINK_RESIZEBOX"
        for d in data["conflicts_deduped"]
    )
    assert any(d["code"] == "GATE-NARRATIVE-BRIDGE" for d in data["conflicts_deduped"])

    # Active figure craft caught builder script's tiny_font_pt=5.0
    assert data["dimensions"]["figure_craft"]["status"] == "FAIL"
    assert "TINY_FONT_PT" in data["dimensions"]["figure_craft"]["codes"]
    assert data["dimensions"]["simulated_review"]["status"] == "SKIPPED"


def test_snapshot_and_diff_baseline_positive_and_negative_regressions(tmp_path: Path) -> None:
    paths = _build_synthetic_repo(tmp_path / "paper_reg", with_blog_tell=True, with_resizebox=False)
    snap_p = tmp_path / "baseline.json"
    orig_exp = paths["exp"].read_text(encoding="utf-8")
    orig_intro = (paths["root"] / "sections" / "intro.tex").read_text(encoding="utf-8")
    orig_main = paths["main"].read_text(encoding="utf-8")

    # 0. Take baseline snapshot (rc=0 even with warnings)
    assert ps.main([str(paths["root"]), "--venue", "ACL", "--snapshot", str(snap_p)]) == 0
    snap = json.loads(snap_p.read_text(encoding="utf-8"))
    assert "code_fingerprints" in snap and "factual_anchors" in snap
    assert "smith2024" in snap["factual_anchors"]["cites"] and "sec:intro" in snap["factual_anchors"]["labels"]

    # 1. Positive: clean improvement (remove blog tell, keep all labels/cites/refs/numbers) -> rc=0, regression_free=True
    paths["exp"].write_text(orig_exp.replace("Here is the catch: naive training stalls early. ", ""), encoding="utf-8")
    res_clean = ps.diff_against_baseline(ps.run_paper_suite(paths["root"], venue="ACL"), snap)
    assert res_clean["regression_free"] is True and res_clean["exit_code"] == 0
    assert "prose_ai_flavor:NARR-BLOG-REGISTER" in res_clean["fixed_codes"]
    assert ps.main([str(paths["root"]), "--venue", "ACL", "--diff-baseline", str(snap_p)]) == 0

    # 2. Positive: moving >50% of Experiments numbers into an Appendix table keeps total/relocated anchors intact -> rc=0
    moved_exp = (
        "\\section{Experiments}\\label{sec:exp}\n"
        "Table~\\ref{tab:main} summarizes the main comparison (16.2 vs 18.4 perplexity); full grids move to Appendix.\n"
        "\\begin{table}[t]\\centering\\caption{Primary comparison.}\\label{tab:main}\n"
        "\\begin{tabular}{lcc}\\toprule\nModel & PPL & Acc \\\\\\midrule\nBase & 18.4 & 74.1 \\\\\nOurs & 16.2 & 78.6 \\\\\\bottomrule\\end{tabular}\\end{table}\n"
    )
    paths["exp"].write_text(moved_exp, encoding="utf-8")
    paths["main"].write_text(
        orig_main.replace(
            "\\end{document}",
            "\\appendix\n\\section{Detailed Grids}\n"
            "\\begin{table}[t]\\centering\\caption{Extended runs with 95\\% CI.}\\label{tab:app_ext}\n"
            "\\begin{tabular}{lccccc}\\toprule\nSeeds & Tasks & Lat & Mem & Steps & CI \\\\\\midrule\n"
            "3 & 4 & 11.4 & 3.9 & 256 & 0.14 [0.11, 0.17] \\\\\n3 & 4 & 12.1 & 4.2 & 256 & 0.17 \\\\\\bottomrule\\end{tabular}\\end{table}\n\\end{document}",
        ),
        encoding="utf-8",
    )
    assert ps.main([str(paths["root"]), "--venue", "ACL", "--diff-baseline", str(snap_p)]) == 0
    paths["main"].write_text(orig_main, encoding="utf-8")

    # 3. Negative: METRIC_TRADEOFF_REGRESSION (fix blog tell, introduce SPARSE table void) -> rc=1
    sparse_exp = orig_exp.replace("Here is the catch: naive training stalls early. ", "").replace(
        "Base & 18.4 & 74.1 \\\\\nOurs & 16.2 & 78.6",
        "BaseA & -- & -- \\\\\nBaseB & -- & -- \\\\\nOurs & 16.2 & 78.6",
    )
    paths["exp"].write_text(sparse_exp, encoding="utf-8")
    res_trade = ps.diff_against_baseline(ps.run_paper_suite(paths["root"], venue="ACL"), snap)
    assert res_trade["regression_free"] is False and res_trade["exit_code"] == 1
    kinds = {r["kind"] for r in res_trade["regressions"]}
    assert "WARNING_REGRESSION" in kinds and "METRIC_TRADEOFF_REGRESSION" in kinds
    assert ps.main([str(paths["root"]), "--venue", "ACL", "--diff-baseline", str(snap_p)]) == 1
    paths["exp"].write_text(orig_exp, encoding="utf-8")

    # 4. Negative: dropping \cite{} or \label{} fails rc=1; --allow-anchor-drop downgrades to advisory & passes rc=0
    (paths["root"] / "sections" / "intro.tex").write_text(
        orig_intro.replace("\\label{sec:intro}", "").replace("\\cite{jones2025}", ""), encoding="utf-8"
    )
    res_drop = ps.diff_against_baseline(ps.run_paper_suite(paths["root"], venue="ACL"), snap)
    assert res_drop["regression_free"] is False
    drop_kinds = {r["kind"] for r in res_drop["regressions"]}
    assert "ANCHOR_LABEL_DROP" in drop_kinds and "ANCHOR_CITE_DROP" in drop_kinds
    assert ps.main([str(paths["root"]), "--venue", "ACL", "--diff-baseline", str(snap_p)]) == 1
    assert ps.main([str(paths["root"]), "--venue", "ACL", "--diff-baseline", str(snap_p), "--allow-anchor-drop"]) == 0
    (paths["root"] / "sections" / "intro.tex").write_text(orig_intro, encoding="utf-8")

    # 5. Negative: sharp numeric anchor drop without table/appendix relocation -> NUMERIC_ANCHOR_DROP (rc=1)
    paths["exp"].write_text(
        "\\section{Experiments}\\label{sec:exp}\n"
        "Table~\\ref{tab:main} shows qualitative gains with lower error.\n"
        "\\begin{table}[t]\\centering\\caption{Primary comparison.}\\label{tab:main}\n"
        "\\begin{tabular}{lc}\\toprule\nModel & Note \\\\\\midrule\nBase & low \\\\\nOurs & high \\\\\\bottomrule\\end{tabular}\\end{table}\n",
        encoding="utf-8",
    )
    res_num = ps.diff_against_baseline(ps.run_paper_suite(paths["root"], venue="ACL"), snap)
    assert res_num["regression_free"] is False
    assert any(r["kind"] == "NUMERIC_ANCHOR_DROP" for r in res_num["regressions"])
    assert ps.main([str(paths["root"]), "--venue", "ACL", "--diff-baseline", str(snap_p)]) == 1
    paths["exp"].write_text(orig_exp, encoding="utf-8")

    # 6. Negative: introducing a broken \ref error -> ERROR_REGRESSION (rc=1, no spurious WARNING_REGRESSION)
    paths["exp"].write_text(orig_exp + "\nSee Section~\\ref{sec:does_not_exist}.\n", encoding="utf-8")
    res_err = ps.diff_against_baseline(ps.run_paper_suite(paths["root"], venue="ACL"), snap)
    assert res_err["regression_free"] is False
    err_kinds = [r["kind"] for r in res_err["regressions"]]
    assert "ERROR_REGRESSION" in err_kinds and "WARNING_REGRESSION" not in err_kinds
    assert ps.main([str(paths["root"]), "--venue", "ACL", "--diff-baseline", str(snap_p)]) == 1

    # 7. Negative: missing baseline path returns rc=2
    assert ps.main([str(paths["root"]), "--diff-baseline", str(tmp_path / "missing.json")]) == 2


def test_prepare_review_and_audit_summary_embedding_in_review_panel(tmp_path: Path) -> None:
    paths = _build_synthetic_repo(tmp_path / "paper_rev", with_blog_tell=True, with_resizebox=True)

    # 1. Positive: --prepare-review runs offline closeread and embeds <=1,500-char deterministic scorecard
    rep = ps.run_paper_suite(paths["exp"], venue="ACL", prepare_review=True)
    sim = rep["dimensions"]["simulated_review"]
    assert sim["status"] == "PREPARED" and sim["truncated"] is False
    assert sim["total_sections"] >= 4 and sim["audit_summary_embedded"] is True
    assert 0 < sim["audit_summary_chars"] <= 1_500
    assert "DETERMINISTIC FULL-REPO AUDIT SUMMARY" in sim["audit_summary"]
    assert "do NOT contradict" in sim["audit_summary"]
    assert "secondary decimals/SD/CI" in sim["audit_summary"]
    assert "SHRINK_RESIZEBOX" in sim["audit_summary"]

    # 2. Positive: live/mocked closeread AND macro run_panel receive the embedded summary in every prompt
    seen_cr_prompts: list[str] = []

    def _cr_runner(cmd, **kw):
        seen_cr_prompts.append(str(kw.get("input") or ""))
        return subprocess.CompletedProcess(cmd, 0, json.dumps({"section": "S", "verdict": "PASS", "summary": "ok", "defects": []}), "")

    rep_live = ps.run_paper_suite(paths["exp"], venue="ACL", with_review=True, review_runner=_cr_runner)
    assert rep_live["dimensions"]["simulated_review"]["status"] == "PASS"
    assert len(seen_cr_prompts) >= 4
    for pr in seen_cr_prompts:
        assert "DETERMINISTIC FULL-REPO AUDIT SUMMARY" in pr and "SHRINK_RESIZEBOX" in pr

    aud_json = tmp_path / "audit.json"
    aud_json.write_text(json.dumps(rep, ensure_ascii=False), encoding="utf-8")
    seen_panel_prompts: list[str] = []

    def _panel_runner(cmd, **kw):
        seen_panel_prompts.append(str(kw.get("input") or ""))
        return subprocess.CompletedProcess(
            cmd, 0,
            json.dumps({
                "score_6": 4.5, "confidence": 4, "summary": "Solid.",
                "subscores": {"method": 4.5, "novelty": 4.5, "exposition": 4.5, "question_tension": 4.5, "evidence_validity": 4.5},
                "ai_slop_risk": "low", "blockers": [],
            }),
            "",
        )

    res_p = rp.run_panel(
        paths["exp"], out_dir=tmp_path / "panel_out", venue="ACL", model="gpt-5.4",
        runner=_panel_runner, history_dir=tmp_path / "hist", audit_summary=aud_json,
    )
    assert res_p["ok"] is True and len(seen_panel_prompts) == 1
    assert "DETERMINISTIC FULL-REPO AUDIT SUMMARY" in seen_panel_prompts[0]
    assert "NARR-BLOG-REGISTER" in seen_panel_prompts[0]
    assert "Introduction" in seen_panel_prompts[0]  # confirms auto-rooting included intro.tex!


def test_astra_r1_expansion_dedup_wheel_fallback_and_antiregression_holes(tmp_path: Path, monkeypatch) -> None:
    # 1. In-place expansion: main sections NOT classified as app:*, abstract anchors > 0, \section{}\input{} caught, extra/ included in formal_integrity
    exp_repo = tmp_path / "exp_repo"
    (exp_repo / "sections").mkdir(parents=True)
    (exp_repo / "extra").mkdir(parents=True)
    (exp_repo / "references.bib").write_text(
        "\n".join(f"@inproceedings{{ref{i}, title={{T{i}}}, author={{A{i}}}, year={{2024}}}}" for i in range(1, 9)) + "\n",
        encoding="utf-8",
    )
    (exp_repo / "main.tex").write_text(
        "\\documentclass[11pt]{article}\n\\usepackage[review]{acl}\n\\begin{document}\n"
        "\\begin{abstract}\n\\input {sections/abstract}\n\\end{abstract}\n"
        "\\input{sections/intro}\n"
        "\\section{Related Work}\n\\input{sections/related}\n"
        "\\input{extra/sub}\n"
        "\\section{Limitations}\\label{sec:lim}\nScope covers English benchmarks.\n"
        "\\appendix\n\\input{sections/app}\n"
        "\\bibliography{references}\n\\end{document}\n",
        encoding="utf-8",
    )
    (exp_repo / "sections" / "abstract.tex").write_text(
        "Our decoder reaches 92.4\\% accuracy and 1.8 ms latency on standard suites.\n", encoding="utf-8"
    )
    (exp_repo / "sections" / "intro.tex").write_text(
        "\\section{Introduction}\\label{sec:intro}\nWe evaluate 3 benchmarks with 14.2 perplexity \\cite{ref1} and again \\cite{ref1}.\n",
        encoding="utf-8",
    )
    (exp_repo / "sections" / "related.tex").write_text(
        "Prior approaches span many lines \\cite{ref1,ref2,ref3,ref4,ref5,ref6,ref7}.\n", encoding="utf-8"
    )
    (exp_repo / "extra" / "sub.tex").write_text(
        "\\section{Method}\\label{sec:meth}\nSee Section~\\ref{sec:missing_extra} for details.\n", encoding="utf-8"
    )
    (exp_repo / "sections" / "app.tex").write_text(
        "\\section{Proofs}\\label{app:proofs}\nAppendix bound uses 2048 steps.\n", encoding="utf-8"
    )
    (exp_repo / "main.log").write_text(
        "(./main.tex (./extra/sub.tex\n"
        "LaTeX Warning: Reference `sec:missing_extra' on page 1 undefined on input line 2.\n"
        "LaTeX Warning: Reference `sec:log_only_undef' on page 1 undefined on input line 2.\n"
        "))\n",
        encoding="utf-8",
    )
    rep = ps.run_paper_suite(exp_repo, venue="ACL")
    sec_anc = rep["factual_anchors"]["section_numeric_anchors"]
    assert sec_anc.get("abstract", 0) == 2
    assert "Introduction" in sec_anc and "app:Introduction" not in sec_anc
    assert "Method" in sec_anc and "app:Method" not in sec_anc
    assert "app:Proofs" in sec_anc
    assert rep["factual_anchors"]["table_and_appendix_numeric_anchors"] < rep["factual_anchors"]["total_numeric_anchors"]
    assert "NARR-CITE-LAUNDRY" in rep["dimensions"]["prose_ai_flavor"]["codes"]
    assert "MISSING-REF" in rep["dimensions"]["formal_integrity"]["codes"]
    # UNDEFINED_REF dedup: sec:missing_extra deduped (`key` backticks!), sec:log_only_undef kept!
    assert any(d["code"] == "UNDEFINED_REF" and d["count"] == 1 for d in rep["conflicts_deduped"])
    assert rep["dimensions"]["layout_geometry"]["error_counts"].get("UNDEFINED_REF") == 1

    # 2. Same-file --snapshot X --diff-baseline X rejected (rc=2, preserves file); invalid/empty baseline rejected (rc=2)
    snap_p = tmp_path / "same_snap.json"
    assert ps.main([str(exp_repo), "--venue", "ACL", "--snapshot", str(snap_p)]) == 0
    orig_snap_txt = snap_p.read_text(encoding="utf-8")
    assert ps.main([str(exp_repo), "--venue", "ACL", "--snapshot", str(snap_p), "--diff-baseline", str(snap_p)]) == 2
    assert snap_p.read_text(encoding="utf-8") == orig_snap_txt
    empty_b = tmp_path / "empty_base.json"
    empty_b.write_text("{}\n", encoding="utf-8")
    assert ps.main([str(exp_repo), "--venue", "ACL", "--diff-baseline", str(empty_b)]) == 2
    with pytest.raises(ValueError):
        ps.diff_against_baseline(rep, {})
    with pytest.raises(ValueError):
        ps.diff_against_baseline(rep, {"dimensions": {}})

    # 3. Anti-regression bypass holes: value mutation (92.4->22.4), abstract 1-3 number drop, cite multiset drop (2->1),
    #    plain_check count increase (1->2), swap regression (fix A, break B), and unbaselined simulated_review FAIL!
    base_snap = json.loads(snap_p.read_text(encoding="utf-8"))
    orig_abs = (exp_repo / "sections" / "abstract.tex").read_text(encoding="utf-8")
    orig_intro = (exp_repo / "sections" / "intro.tex").read_text(encoding="utf-8")
    orig_sub = (exp_repo / "extra" / "sub.tex").read_text(encoding="utf-8")

    # 3a. Value mutation 92.4 -> 22.4 (same numeric count!) -> rc=1 NUMERIC_VALUE_MUTATION
    (exp_repo / "sections" / "abstract.tex").write_text(orig_abs.replace("92.4", "22.4"), encoding="utf-8")
    r_mut = ps.diff_against_baseline(ps.run_paper_suite(exp_repo, venue="ACL"), base_snap)
    assert r_mut["exit_code"] == 1 and any(r["kind"] == "NUMERIC_VALUE_MUTATION" for r in r_mut["regressions"])
    # 3b. Deleting all 2 Abstract numbers (bn=2 < 4!) -> rc=1 NUMERIC_ANCHOR_DROP
    (exp_repo / "sections" / "abstract.tex").write_text("Our decoder improves accuracy and latency on standard suites.\n", encoding="utf-8")
    r_abs = ps.diff_against_baseline(ps.run_paper_suite(exp_repo, venue="ACL"), base_snap)
    assert r_abs["exit_code"] == 1 and any(r["kind"] == "NUMERIC_ANCHOR_DROP" for r in r_abs["regressions"])
    (exp_repo / "sections" / "abstract.tex").write_text(orig_abs, encoding="utf-8")

    # 3c. Dropping 1 of 2 duplicate \cite{ref1} occurrences -> rc=1 ANCHOR_CITE_DROP
    (exp_repo / "sections" / "intro.tex").write_text(orig_intro.replace(" and again \\cite{ref1}", ""), encoding="utf-8")
    r_cc = ps.diff_against_baseline(ps.run_paper_suite(exp_repo, venue="ACL"), base_snap)
    assert r_cc["exit_code"] == 1 and any(r["kind"] == "ANCHOR_CITE_DROP" for r in r_cc["regressions"])
    (exp_repo / "sections" / "intro.tex").write_text(orig_intro, encoding="utf-8")

    # 3d. Swap regression: fix sec:missing_extra, break sec:missing_other (same MISSING-REF code, count 1->1!) -> rc=1
    (exp_repo / "extra" / "sub.tex").write_text(orig_sub.replace("sec:missing_extra", "sec:missing_other"), encoding="utf-8")
    r_swap = ps.diff_against_baseline(ps.run_paper_suite(exp_repo, venue="ACL"), base_snap)
    assert r_swap["exit_code"] == 1 and any(r["kind"] == "ERROR_REGRESSION" for r in r_swap["regressions"])
    assert any(r["kind"] == "METRIC_TRADEOFF_REGRESSION" for r in r_swap["regressions"])
    (exp_repo / "extra" / "sub.tex").write_text(orig_sub, encoding="utf-8")

    # 3e. plain_check count 1 -> 2 regression
    spin_repo = _build_synthetic_repo(tmp_path / "spin_repo", with_blog_tell=False, with_resizebox=False)
    spin_orig = spin_repo["exp"].read_text(encoding="utf-8")
    spin_repo["exp"].write_text(spin_orig + "\nThis is an acceptable trade-off.\n", encoding="utf-8")
    spin_snap = ps.build_snapshot(ps.run_paper_suite(spin_repo["root"], venue="ACL"))
    spin_repo["exp"].write_text(spin_orig + "\nThis is an acceptable trade-off. Also negligible degradation occurs.\n", encoding="utf-8")
    r_spin = ps.diff_against_baseline(ps.run_paper_suite(spin_repo["root"], venue="ACL"), spin_snap)
    assert r_spin["exit_code"] == 1 and any(r["kind"] == "WARNING_REGRESSION" for r in r_spin["regressions"])

    # 3f. Unbaselined simulated_review FAIL against SKIPPED baseline MUST fail (rc=1); PASS stays rc=0
    rep_fail_rev = ps.run_paper_suite(
        exp_repo, venue="ACL", with_review=True,
        review_runner=lambda cmd, **kw: subprocess.CompletedProcess(
            cmd, 0, json.dumps({"section": "S", "verdict": "FIX", "defects": [{"severity": "major", "defect_class": "symbol_index", "issue": "bad symbol"}]}), ""
        ),
    )
    r_urev = ps.diff_against_baseline(rep_fail_rev, base_snap)
    assert r_urev["exit_code"] == 1 and any(r["kind"] == "UNBASELINED_REVIEW_FAIL" for r in r_urev["regressions"])
    rep_pass_rev = ps.run_paper_suite(
        exp_repo, venue="ACL", with_review=True,
        review_runner=lambda cmd, **kw: subprocess.CompletedProcess(
            cmd, 0, json.dumps({"section": "S", "verdict": "PASS", "summary": "ok", "defects": []}), ""
        ),
    )
    assert rep_pass_rev["dimensions"]["simulated_review"]["audit_summary_embedded"] is True
    assert ps.diff_against_baseline(rep_pass_rev, base_snap)["exit_code"] == 0

    # 4. Scoped clarity/rhythm dedup: RHYTHM-LONG-RUN in intro.tex dedups intro.tex clarity but does NOT suppress CLARITY-LONG-SENTENCE in method.tex
    rhy_repo = _build_synthetic_repo(tmp_path / "rhy_repo", with_blog_tell=False, with_resizebox=False)
    long_35 = " ".join(["sequence"] * 35) + "."
    (rhy_repo["root"] / "sections" / "intro.tex").write_text(
        f"\\section{{Introduction}}\\label{{sec:intro}}\n{long_35} {long_35} {long_35} \\cite{{smith2024}} \\cite{{jones2025}}\n",
        encoding="utf-8",
    )
    long_300 = "Analytical mechanism sentence " + ("describing bounded recurrent dynamics across contexts " * 6) + "cleanly."
    (rhy_repo["root"] / "sections" / "method.tex").write_text(
        f"\\section{{Method}}\\label{{sec:method}}\n{long_300}\n\n{long_300}\n",
        encoding="utf-8",
    )
    rep_rhy = ps.run_paper_suite(rhy_repo["root"], venue="ACL")
    assert "RHYTHM-LONG-RUN" in rep_rhy["dimensions"]["prose_ai_flavor"]["codes"]
    assert "CLARITY-LONG-SENTENCE" in rep_rhy["dimensions"]["prose_ai_flavor"]["codes"]
    assert any("method.tex" in s for s in rep_rhy["dimensions"]["prose_ai_flavor"]["warning_samples"] if "CLARITY-LONG-SENTENCE" in s)
    assert any(d["code"] == "CLARITY-LONG-SENTENCE" and d["count"] == 1 for d in rep_rhy["conflicts_deduped"])

    # 4b. Benign line-shift above untouched \resizebox table does NOT trigger swap regression
    shift_repo = _build_synthetic_repo(tmp_path / "shift_repo", with_blog_tell=False, with_resizebox=True)
    shift_snap = ps.build_snapshot(ps.run_paper_suite(shift_repo["root"], venue="ACL"))
    shift_repo["exp"].write_text("\n\n\n" + shift_repo["exp"].read_text(encoding="utf-8"), encoding="utf-8")
    assert ps.diff_against_baseline(ps.run_paper_suite(shift_repo["root"], venue="ACL"), shift_snap)["exit_code"] == 0

    # 5. Wheel-only lazy import: paper_suite --help succeeds with NO skills/ directory on disk!
    wheel_only = tmp_path / "wheel_only" / "scripts"
    wheel_only.mkdir(parents=True)
    (wheel_only / "paper_suite.py").write_text((ROOT / "scripts" / "paper_suite.py").read_text(encoding="utf-8"), encoding="utf-8")
    proc_h = subprocess.run(
        [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(wheel_only / "paper_suite.py"), "--help"],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert proc_h.returncode == 0 and "--diff-baseline" in proc_h.stdout
    proc_run = subprocess.run(
        [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(wheel_only / "paper_suite.py"), str(exp_repo)],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert proc_run.returncode == 2 and "requires RDS skill scripts" in proc_run.stderr

    # 6. Missing Pillow/NumPy fallback in _run_figure_craft still runs PDF-byte + figure parity checks!
    fb_repo = _build_synthetic_repo(tmp_path / "fb_repo", with_blog_tell=False, with_resizebox=False)
    fig_pdf = fb_repo["root"] / "figures" / "fig_arch.pdf"
    fig_pdf.write_bytes(b"%PDF-1.4\n/Subtype /Type3\n%%EOF\n")
    _make_mini_png(fb_repo["root"] / "figures" / "fig_arch.png")
    (fb_repo["root"] / "sections" / "method.tex").write_text(
        "\\section{Method}\\label{sec:method}\n\\begin{figure}[t]\\includegraphics{figures/fig_arch.pdf}\\caption{Arch.}\\label{fig:arch}\\end{figure}\nSee Figure~\\ref{fig:arch}.\n",
        encoding="utf-8",
    )
    aft = ps._mod("audit_figure_taste")
    pvr = ps._mod("pdf_visual_readability")
    monkeypatch.setattr(aft, "audit_figure", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("audit_figure requires Pillow and NumPy")))
    monkeypatch.setattr(pvr, "check_figure_parity", lambda *a, **k: {"errors": ["eq_parity_mismatch: Eq. 1 mismatch"], "warnings": []})
    rep_fb = ps.run_paper_suite(fb_repo["root"], venue="ACL")
    assert rep_fb["dimensions"]["figure_craft"]["status"] == "FAIL"
    assert "EQ_PARITY_MISMATCH" in rep_fb["dimensions"]["figure_craft"]["codes"]
    assert any("type3" in s.lower() for s in rep_fb["dimensions"]["figure_craft"]["error_samples"])
    assert "FIGURE_FALLBACK" in rep_fb["dimensions"]["figure_craft"]["codes"]


def test_astra_r2_paper_suite_bypasses_protection_and_dedup(tmp_path: Path) -> None:
    # 1. H-R2-02: _DIM_UNIT_RE keeps "92.4 in Table 1." while stripping "3.5in"; swapped prose, abstract drop masked by body,
    #    body mutation masked by unrelated appendix growth, and \ref* / \ref {k} all caught!
    nv_c = ps._extract_num_values("We score 92.4 in Table 1 with width=3.5in and vspace{-4 pt}.")
    assert nv_c["92.4"] == 1 and nv_c["1"] == 1 and "3.5" not in nv_c and "-4" not in nv_c

    r2_repo = _build_synthetic_repo(tmp_path / "r2_num", with_blog_tell=False, with_resizebox=False)
    (r2_repo["root"] / "main.tex").write_text(
        "\\documentclass[11pt]{article}\n\\usepackage[review]{acl}\n\\usepackage{booktabs}\n\\usepackage{graphicx}\n"
        "\\begin{document}\n\\begin{abstract}\nOur decoder reaches 92.4\\% accuracy on standard suites.\n\\end{abstract}\n"
        "\\input{sections/intro}\n\\input{sections/method}\n\\input{sections/experiments}\n\\input{sections/limitations}\n"
        "\\bibliography{references}\n\\end{document}\n",
        encoding="utf-8",
    )
    (r2_repo["root"] / "sections" / "intro.tex").write_text(
        "\\section{Introduction}\\label{sec:intro}\nWe score 92.4 in Table 1 \\cite{smith2024} and cite \\cite{jones2025}. "
        "See Section~\\ref*{sec:method} and Section~\\ref {sec:exp}.\n",
        encoding="utf-8",
    )
    (r2_repo["root"] / "sections" / "method.tex").write_text(
        "\\section{Method}\\label{sec:method}\nOur baseline loss starts at 22.4 before annealing.\n",
        encoding="utf-8",
    )
    orig_main = (r2_repo["root"] / "main.tex").read_text(encoding="utf-8")
    orig_intro = (r2_repo["root"] / "sections" / "intro.tex").read_text(encoding="utf-8")
    orig_method = (r2_repo["root"] / "sections" / "method.tex").read_text(encoding="utf-8")
    r2_base_rep = ps.run_paper_suite(r2_repo["root"], venue="ACL")
    r2_snap = ps.build_snapshot(r2_base_rep)
    assert "sec:method" in r2_snap["factual_anchors"]["refs"] and "sec:exp" in r2_snap["factual_anchors"]["refs"]
    assert r2_snap["factual_anchors"]["numeric_values"].get("92.4") == 1

    # 1a. Mutate "92.4 in Table 1" -> "22.4 in Table 1" -> caught!
    (r2_repo["root"] / "sections" / "intro.tex").write_text(orig_intro.replace("92.4 in Table 1", "22.4 in Table 1"), encoding="utf-8")
    r_in = ps.diff_against_baseline(ps.run_paper_suite(r2_repo["root"], venue="ACL"), r2_snap)
    assert r_in["exit_code"] == 1 and any(r["kind"] == "NUMERIC_VALUE_MUTATION" for r in r_in["regressions"])

    # 1b. Swapped prose values across sections (Intro 92.4 <-> Method 22.4) -> caught!
    (r2_repo["root"] / "sections" / "intro.tex").write_text(orig_intro.replace("92.4", "22.4"), encoding="utf-8")
    (r2_repo["root"] / "sections" / "method.tex").write_text(orig_method.replace("22.4", "92.4"), encoding="utf-8")
    r_swp = ps.diff_against_baseline(ps.run_paper_suite(r2_repo["root"], venue="ACL"), r2_snap)
    assert r_swp["exit_code"] == 1 and any(r["kind"] == "NUMERIC_VALUE_MUTATION" for r in r_swp["regressions"])
    (r2_repo["root"] / "sections" / "intro.tex").write_text(orig_intro, encoding="utf-8")
    (r2_repo["root"] / "sections" / "method.tex").write_text(orig_method, encoding="utf-8")

    # 1c. Abstract value drop masked by identical body number (add 92.4% to body, drop 92.4% from Abstract) -> caught!
    (r2_repo["root"] / "sections" / "method.tex").write_text(orig_method + "Body repeats 92.4\\% here.\n", encoding="utf-8")
    (r2_repo["root"] / "main.tex").write_text(orig_main.replace("reaches 92.4\\% accuracy", "improves accuracy"), encoding="utf-8")
    r_absm = ps.diff_against_baseline(ps.run_paper_suite(r2_repo["root"], venue="ACL"), r2_snap)
    assert r_absm["exit_code"] == 1 and any(r["kind"] == "NUMERIC_VALUE_MUTATION" for r in r_absm["regressions"])
    (r2_repo["root"] / "main.tex").write_text(orig_main, encoding="utf-8")
    (r2_repo["root"] / "sections" / "method.tex").write_text(orig_method, encoding="utf-8")

    # 1d. Body mutation masked by unrelated appendix growth -> caught!
    (r2_repo["root"] / "sections" / "method.tex").write_text(orig_method.replace("22.4", "33.9"), encoding="utf-8")
    (r2_repo["root"] / "main.tex").write_text(
        orig_main.replace("\\end{document}", "\\appendix\n\\section{Unrelated}\nValues: 101, 102, 103, 104, 105, 106, 107, 108.\n\\end{document}"),
        encoding="utf-8",
    )
    r_appm = ps.diff_against_baseline(ps.run_paper_suite(r2_repo["root"], venue="ACL"), r2_snap)
    assert r_appm["exit_code"] == 1 and any(r["kind"] == "NUMERIC_VALUE_MUTATION" for r in r_appm["regressions"])
    (r2_repo["root"] / "main.tex").write_text(orig_main, encoding="utf-8")
    (r2_repo["root"] / "sections" / "method.tex").write_text(orig_method, encoding="utf-8")

    # 1e. Dropping \ref* or spaced \ref {k} -> ANCHOR_REF_DROP!
    (r2_repo["root"] / "sections" / "intro.tex").write_text(orig_intro.replace("\\ref*{sec:method}", "Method"), encoding="utf-8")
    r_rf = ps.diff_against_baseline(ps.run_paper_suite(r2_repo["root"], venue="ACL"), r2_snap)
    assert r_rf["exit_code"] == 1 and any(r["kind"] == "ANCHOR_REF_DROP" for r in r_rf["regressions"])
    (r2_repo["root"] / "sections" / "intro.tex").write_text(orig_intro, encoding="utf-8")

    # 2. H-R2-03: configured nested latex/main.tex beats top-level main.tex across paper_suite + paper_gate + manuscript_formal; paper.tex beats main_old.tex
    nest = tmp_path / "r2_nest"
    (nest / "latex" / "sections").mkdir(parents=True)
    (nest / "main.tex").write_text(
        "\\newcommand{\\dup}{STALE}\\begin{document}\n\\section{StaleTop}\\label{sec:stale}\nTop 11.1.\\end{document}\n",
        encoding="utf-8",
    )
    (nest / "latex" / "main.tex").write_text(
        "\\newcommand{\\dup}{REAL}\\begin{document}\n\\input{sections/body}\n\\end{document}\n",
        encoding="utf-8",
    )
    (nest / "latex" / "sections" / "body.tex").write_text("\\section{NestedBody}\\label{sec:nested}\nValue 88.8.\n", encoding="utf-8")
    (nest / "paper_gate.json").write_text(json.dumps({"main_tex": "latex/main.tex"}), encoding="utf-8")
    rep_nest = ps.run_paper_suite(nest, venue="ACL")
    assert rep_nest["active_tex_files"] == ["latex/main.tex", "latex/sections/body.tex"]
    assert "sec:nested" in rep_nest["factual_anchors"]["labels"] and "sec:stale" not in rep_nest["factual_anchors"]["labels"]
    # Shared active set prevents stale top-level main.tex macro from colliding with latex/main.tex in manuscript_formal!
    assert rep_nest["dimensions"]["formal_integrity"]["errors"] == 0
    pg_mod = ps._mod("paper_gate")
    pg_rels = [s.rel for s in pg_mod.load_sources(nest, pg_mod.load_config(nest))]
    assert pg_rels == rep_nest["active_tex_files"]
    # Auto-rooting from deeply nested latex/sections/body.tex honors paper_root/paper_gate.json
    assert ps.resolve_paper_root(nest / "latex" / "sections" / "body.tex") == (nest.resolve(), (nest / "latex" / "main.tex").resolve())

    rank_dir = tmp_path / "r2_rank"
    rank_dir.mkdir()
    (rank_dir / "main_old.tex").write_text("\\begin{document}\\section{Old}A.\\end{document}\n", encoding="utf-8")
    (rank_dir / "paper.tex").write_text("\\begin{document}\\section{Real}B.\\end{document}\n", encoding="utf-8")
    assert ps._pick_root_tex(rank_dir) == (rank_dir / "paper.tex").resolve()

    # 3. H-R2-04: macro-contained \input masked + repeated \input expanded + cycle safe in paper_suite
    mac_repo = tmp_path / "r2_mac"
    (mac_repo / "extra").mkdir(parents=True)
    (mac_repo / "references.bib").write_text("@inproceedings{k1, title={T}, author={A}, year={2024}}\n", encoding="utf-8")
    (mac_repo / "extra" / "sub.tex").write_text("\\section{Sub}\\label{sec:sub}\nScore 77.7 \\cite{k1}.\n", encoding="utf-8")
    (mac_repo / "extra" / "ca.tex").write_text("CA \\input{extra/cb}\n", encoding="utf-8")
    (mac_repo / "extra" / "cb.tex").write_text("CB \\input{extra/ca}\n", encoding="utf-8")
    (mac_repo / "main.tex").write_text(
        "\\documentclass{article}\n\\newcommand{\\unused}{\\input{extra/sub}}\n\\begin{document}\n"
        "\\input{extra/sub}\n\\input{extra/sub}\n\\input{extra/ca}\n\\bibliography{references}\n\\end{document}\n",
        encoding="utf-8",
    )
    rep_mac = ps.run_paper_suite(mac_repo, venue="ACL")
    assert rep_mac["factual_anchors"]["numeric_values"].get("77.7") == 2
    assert rep_mac["factual_anchors"]["cite_counts"].get("k1") == 2

    # 4. H-R2-08: --snapshot protects .tex, paper_gate.json, .bib, figures (rc=2, preserves bytes) + atomic write clean
    prot_repo = _build_synthetic_repo(tmp_path / "r2_prot", with_blog_tell=False, with_resizebox=False, with_bad_fig=True, with_gate_json=True)
    for target_prot in (
        prot_repo["main"],
        prot_repo["exp"],
        prot_repo["root"] / "paper_gate.json",
        prot_repo["root"] / "references.bib",
        prot_repo["root"] / "figures" / "fig_probe.png",
    ):
        before_b = target_prot.read_bytes()
        assert ps.main([str(prot_repo["root"]), "--venue", "ACL", "--snapshot", str(target_prot)]) == 2
        assert target_prot.read_bytes() == before_b
    good_snap = tmp_path / "atomic_snap.json"
    assert ps.main([str(prot_repo["root"]), "--venue", "ACL", "--snapshot", str(good_snap)]) == 0
    assert good_snap.is_file() and json.loads(good_snap.read_text(encoding="utf-8"))["schema_version"] == 2
    assert not list(tmp_path.glob(".paper_suite_snap_*.tmp"))

    # 5. H-R2-09: missing referenced figure emits blocking MISSING_FIGURE_ASSET (FAIL); macro/commented ref does not
    mf_repo = _build_synthetic_repo(tmp_path / "r2_mfig", with_blog_tell=False, with_resizebox=False)
    (mf_repo["root"] / "sections" / "method.tex").write_text(
        "\\section{Method}\\label{sec:method}\n\\newcommand{\\myfig}[1]{\\includegraphics{#1}}\n"
        "% \\includegraphics{figures/commented_out.pdf}\n"
        "\\begin{figure}[t]\\includegraphics{figures/missing_asset.pdf}\\caption{Missing.}\\label{fig:m}\\end{figure}\nSee Fig.~\\ref{fig:m}.\n",
        encoding="utf-8",
    )
    rep_mf = ps.run_paper_suite(mf_repo["root"], venue="ACL")
    assert rep_mf["dimensions"]["figure_craft"]["status"] == "FAIL"
    assert "MISSING_FIGURE_ASSET" in rep_mf["dimensions"]["figure_craft"]["codes"]
    assert rep_mf["overall_status"] == "FAIL"

    # Positive: when the referenced figure exists, no MISSING_FIGURE_ASSET
    _make_mini_png(mf_repo["root"] / "figures" / "ok_fig.png")
    (mf_repo["root"] / "sections" / "method.tex").write_text(
        "\\section{Method}\\label{sec:method}\n\\newcommand{\\myfig}[1]{\\includegraphics{#1}}\n"
        "% \\includegraphics{figures/commented_out.pdf}\n"
        "\\begin{figure}[t]\\includegraphics{figures/ok_fig.png}\\caption{Exists.}\\label{fig:ok}\\end{figure}\nSee Fig.~\\ref{fig:ok}.\n",
        encoding="utf-8",
    )
    rep_okf = ps.run_paper_suite(mf_repo["root"], venue="ACL")
    assert "MISSING_FIGURE_ASSET" not in rep_okf["dimensions"]["figure_craft"]["codes"]

    # 6. M-R2-02: nested baseline type validation rejects malformed dicts/lists -> rc=2 (no TypeError!)
    assert ps.validate_baseline_snapshot(r2_snap) is None
    for idx_b, mutator in enumerate((
        lambda b: b["factual_anchors"].__setitem__("section_numeric_anchors", {"Intro": "bad"}),
        lambda b: b["factual_anchors"].__setitem__("labels", [123]),
        lambda b: b["factual_anchors"].__setitem__("numeric_values", {"92.4": None}),
        lambda b: b["factual_anchors"].__setitem__("section_numeric_values", {"Intro": "bad"}),
        lambda b: b["dimensions"]["formal_integrity"].__setitem__("error_counts", {"X": "bad"}),
    )):
        bad_snap = json.loads(json.dumps(r2_snap))
        mutator(bad_snap)
        assert ps.validate_baseline_snapshot(bad_snap) is not None
        bp = tmp_path / f"bad_base_{idx_b}.json"
        bp.write_text(json.dumps(bad_snap), encoding="utf-8")
        assert ps.main([str(r2_repo["root"]), "--venue", "ACL", "--diff-baseline", str(bp)]) == 2

    # 7. M-R2-03 + M-R2-04: unlabelled 6-col table#1 resizebox deduplicates cleanly (1 SHRINK_RESIZEBOX, 0 TAB-RESIZEBOX-CRAM) & preserves paper-relative paths across duplicate basenames
    unlbl_repo = _build_synthetic_repo(tmp_path / "r2_unlbl", with_blog_tell=False, with_resizebox=True)
    unlbl_repo["exp"].write_text(
        unlbl_repo["exp"].read_text(encoding="utf-8").replace("\\label{tab:main}", "").replace("Table~\\ref{tab:main}", "The table"),
        encoding="utf-8",
    )
    rep_unlbl = ps.run_paper_suite(unlbl_repo["root"], venue="ACL")
    assert rep_unlbl["dimensions"]["layout_geometry"]["warning_counts"].get("SHRINK_RESIZEBOX") == 1
    assert "TAB-RESIZEBOX-CRAM" not in rep_unlbl["dimensions"]["table_exhibit_parity"]["codes"]
    assert any("sections/experiments.tex" in sig for sig in rep_unlbl["dimensions"]["layout_geometry"]["warning_signatures"])

    dup_bn = tmp_path / "r2_dup_bn"
    (dup_bn / "sec1").mkdir(parents=True); (dup_bn / "sec2").mkdir(parents=True)
    tab_rb = "\\begin{table}[t]\\resizebox{\\columnwidth}{!}{\\begin{tabular}{lcccccc}\\toprule A&B&C&D&E&F&G\\\\\\midrule 1&2&3&4&5&6&7\\\\\\bottomrule\\end{tabular}}\\end{table}\n"
    (dup_bn / "sec1" / "tables.tex").write_text("\\section{S1}\n" + tab_rb, encoding="utf-8")
    (dup_bn / "sec2" / "tables.tex").write_text("\\section{S2}\n" + tab_rb, encoding="utf-8")
    (dup_bn / "main.tex").write_text("\\begin{document}\n\\input{sec1/tables}\n\\input{sec2/tables}\n\\end{document}\n", encoding="utf-8")
    rep_dup = ps.run_paper_suite(dup_bn, venue="ACL")
    sigs_dup = rep_dup["dimensions"]["layout_geometry"]["warning_signatures"]
    assert rep_dup["dimensions"]["layout_geometry"]["warning_counts"].get("SHRINK_RESIZEBOX") == 2
    assert any("sec1/tables.tex" in s for s in sigs_dup) and any("sec2/tables.tex" in s for s in sigs_dup)

    # 8. M-R2-14: --with-review and --prepare-review are mutually exclusive -> rc=2 / ValueError
    assert ps.main([str(r2_repo["root"]), "--with-review", "--prepare-review"]) == 2
    with pytest.raises(ValueError):
        ps.run_paper_suite(r2_repo["root"], with_review=True, prepare_review=True)


def test_astra_r3_tail_fixes_suite_workspace_and_paper_gate(tmp_path: Path) -> None:
    """Regression suite for all Astra R3 HIGH/MEDIUM fixes in paper_suite, rds_workspace, and paper_gate."""
    import fitz  # type: ignore[import-not-found]
    rw = ps._mod("rds_workspace")
    pg = ps._mod("paper_gate")

    # 1. H-R3-02: nested paper/latex/main.tex -> ../figures/plot.png & photo.jpg protected against --snapshot overwrite
    nfig = tmp_path / "r3_nested_fig"
    (nfig / "latex").mkdir(parents=True)
    (nfig / "figures").mkdir(parents=True)
    plot_png = nfig / "figures" / "plot.png"
    _make_mini_png(plot_png)
    photo_jpg = nfig / "figures" / "photo.jpg"
    photo_jpg.write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9")
    (nfig / "latex" / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\n"
        "\\begin{figure}[t]\\includegraphics{../figures/plot.png}\\includegraphics{../figures/photo.jpg}\\caption{Nested.}\\end{figure}\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    for asset in (plot_png, photo_jpg):
        orig_b = asset.read_bytes()
        assert ps.main([str(nfig / "latex"), "--venue", "ACL", "--snapshot", str(asset)]) == 2
        assert ps.main([str(nfig), "--venue", "ACL", "--snapshot", str(asset)]) == 2
        assert asset.read_bytes() == orig_b

    # 2. H-R3-04: \includegraphics* and spaced \includegraphics[width=2in] {..} + strict explicit suffix (missing.pdf.jpg must NOT match missing.pdf)
    ig = tmp_path / "r3_ig"
    (ig / "figures").mkdir(parents=True)
    (ig / "figures" / "missing.pdf.jpg").write_bytes(b"\xff\xd8\xff\xd9")
    (ig / "figures" / "missing.svg.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (ig / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\n"
        "\\includegraphics*{figures/missing.pdf}\n"
        "\\includegraphics[width=2in] {figures/missing2.pdf}\n"
        "\\includegraphics {figures/missing.svg}\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    rep_ig = ps.run_paper_suite(ig, venue="ACL")
    assert rep_ig["dimensions"]["figure_craft"]["status"] == "FAIL"
    assert rep_ig["dimensions"]["figure_craft"]["error_counts"].get("MISSING_FIGURE_ASSET") == 3
    # Positive: valid explicit/starred/spaced & multi-dot stem resolve cleanly
    _make_mini_png(ig / "figures" / "ok.png")
    _make_mini_png(ig / "figures" / "fig1.v2.png")
    (ig / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\n"
        "\\includegraphics*{figures/ok.png}\n\\includegraphics[width=2in] {figures/fig1.v2}\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    rep_ig_ok = ps.run_paper_suite(ig, venue="ACL")
    assert "MISSING_FIGURE_ASSET" not in rep_ig_ok["dimensions"]["figure_craft"]["codes"]

    # 3. H-R3-05: unbraced \input body.tex expands AND unresolved literal \input/\include emits blocking MISSING_INPUT_TEX
    inp = tmp_path / "r3_inp"
    inp.mkdir()
    (inp / "body.tex").write_text("\\section{Body}\\label{sec:body}\nAccuracy reaches 93.4\\%.\n", encoding="utf-8")
    (inp / "main.tex").write_text(
        "\\documentclass{article}\\newcommand{\\mac}{\\input{ghost_macro}}\n\\begin{document}\n"
        "% \\input{ghost_cmt}\n\\verb|\\input{ghost_verb}|\n"
        "\\input body.tex\n\\input{missing_lit}\n\\include{missing_inc}\n\\end{document}\n",
        encoding="utf-8",
    )
    rep_inp = ps.run_paper_suite(inp, venue="ACL")
    assert "body.tex" in rep_inp["active_tex_files"]
    assert "sec:body" in rep_inp["factual_anchors"]["labels"]
    assert "93.4%" in rep_inp["factual_anchors"]["numeric_values"]
    assert rep_inp["dimensions"]["formal_integrity"]["status"] == "FAIL"
    assert rep_inp["dimensions"]["formal_integrity"]["error_counts"].get("MISSING_INPUT_TEX") == 2
    assert rep_inp["overall_status"] == "FAIL"
    # Restoring without missing inputs clears MISSING_INPUT_TEX while keeping unbraced \input body.tex
    (inp / "main.tex").write_text(
        "\\documentclass{article}\\newcommand{\\mac}{\\input{ghost_macro}}\n\\begin{document}\n"
        "% \\input{ghost_cmt}\n\\verb|\\input{ghost_verb}|\n\\input body.tex\n\\end{document}\n",
        encoding="utf-8",
    )
    rep_inp_ok = ps.run_paper_suite(inp, venue="ACL")
    assert "MISSING_INPUT_TEX" not in rep_inp_ok["dimensions"]["formal_integrity"]["codes"]
    assert "93.4%" in rep_inp_ok["factual_anchors"]["numeric_values"]

    # 4. M-R2-02: malformed error_signatures / warning_signatures keys rejected -> rc=2 (no IndexError!)
    base_snap = ps.build_snapshot(rep_inp_ok)
    for idx_s, mut in enumerate((
        lambda b: b["dimensions"]["formal_integrity"].__setitem__("error_signatures", {"invalid": 1}),
        lambda b: b["dimensions"]["formal_integrity"].__setitem__("error_signatures", {"E:NOPIPE": 1}),
        lambda b: b["dimensions"]["formal_integrity"].__setitem__("error_signatures", {"E:|empty": 1}),
        lambda b: b["dimensions"]["formal_integrity"].__setitem__("error_signatures", {"W:WRONG|x": 1}),
        lambda b: b["dimensions"]["layout_geometry"].__setitem__("warning_signatures", {"invalid": 1}),
    )):
        bad_s = json.loads(json.dumps(base_snap))
        mut(bad_s)
        assert ps.validate_baseline_snapshot(bad_s) is not None
        sp = tmp_path / f"r3_badsig_{idx_s}.json"
        sp.write_text(json.dumps(bad_s), encoding="utf-8")
        assert ps.main([str(inp), "--venue", "ACL", "--diff-baseline", str(sp)]) == 2

    # 5. M-R2-04: paper_suite passes root=la_root to audit_pdf/audit_pdf_hygiene preserving build/ prefix
    bp = tmp_path / "r3_build_pdf"
    (bp / "build").mkdir(parents=True)
    (bp / "main.tex").write_text("\\documentclass{article}\\begin{document}\\section{Intro}\nHi.\\end{document}\n", encoding="utf-8")
    (bp / "paper_gate.json").write_text(json.dumps({"main_tex": "main.tex", "pdf": "build/main.pdf"}), encoding="utf-8")
    doc_b = fitz.open()
    pg_b = doc_b.new_page(width=595, height=842)
    pg_b.insert_text((4, 140), "Margin breach", fontsize=10)
    doc_b.save(bp / "build" / "main.pdf"); doc_b.close()
    rep_bp = ps.run_paper_suite(bp, venue="ACL")
    assert any("build/main.pdf" in sig for sig in rep_bp["dimensions"]["layout_geometry"]["error_signatures"]), rep_bp["dimensions"]["layout_geometry"]

    # 6. M-R2-07: paper_gate _REF_RE catches \ref*{none} and \ref {none} even with 0 labels
    rf_dir = tmp_path / "r3_refstar"
    rf_dir.mkdir()
    (rf_dir / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\nSee \\ref*{none1} and \\ref {none2} and \\subref{none3}.\n\\end{document}\n",
        encoding="utf-8",
    )
    rep_pg = pg.Report()
    pg.check_refs_and_cites(rf_dir, [pg.Src("main.tex", rf_dir / "main.tex", (rf_dir / "main.tex").read_text(encoding="utf-8"), "")], rep_pg)
    assert sum("missing-ref" in e for e in rep_pg.errors) == 3, rep_pg.errors
    rep_rf_suite = ps.run_paper_suite(rf_dir, venue="ACL")
    assert rep_rf_suite["dimensions"]["formal_integrity"]["error_counts"].get("MISSING-REF") == 3

    # 7. H-R3-03 + H-R3-06: rds_workspace enforces root containment + .tex suffix & ranks exact stems ahead of main_*
    outside = tmp_path / "r3_outside.txt"
    outside.write_text("OUTSIDE_SECRET\n", encoding="utf-8")
    outside_pdf = tmp_path / "r3_outside.pdf"
    outside_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
    ws_dir = tmp_path / "r3_ws"
    ws_dir.mkdir()
    (ws_dir / "notes.txt").write_text("NON_TEX\n", encoding="utf-8")
    for bad_gate in (
        {"main_tex": "../r3_outside.txt"},
        {"main": "../r3_outside.txt"},
        {"main_tex": "notes.txt"},
        {"pdf": "../r3_outside.pdf"},
    ):
        (ws_dir / "paper_gate.json").write_text(json.dumps(bad_gate), encoding="utf-8")
        ws = rw.discover_workspace(ws_dir, include_git=False)
        assert ws["main_tex"] is None and ws["pdf"] is None, (bad_gate, ws)

    (ws_dir / "main_old.tex").write_text("\\documentclass{article}\\begin{document}Old.\\end{document}\n", encoding="utf-8")
    (ws_dir / "paper.tex").write_text("\\documentclass{article}\\begin{document}Real.\\end{document}\n", encoding="utf-8")
    (ws_dir / "paper_gate.json").write_text("{}", encoding="utf-8")
    ws_rk = rw.discover_workspace(ws_dir, include_git=False)
    assert Path(ws_rk["main_tex"]).name == "paper.tex"
    (ws_dir / "paper_gate.json").unlink()
    ws_rk2 = rw.discover_workspace(ws_dir, include_git=False)
    assert Path(ws_rk2["main_tex"]).name == "paper.tex"


def test_wave2_fullrepo_budgets_cli_hygiene_and_zero_private_leaks() -> None:
    ps_p = ROOT / "scripts" / "paper_suite.py"
    cli_p = ROOT / "scripts" / "rds_cli.py"
    rp_p = ROOT / "skills" / "paper-write" / "scripts" / "review_panel.py"

    assert len(ps_p.read_text(encoding="utf-8").splitlines()) <= 780
    assert len(cli_p.read_text(encoding="utf-8").splitlines()) <= 650
    assert len(rp_p.read_text(encoding="utf-8").splitlines()) <= 935

    assert tdh.find_noop_argparse_flags(ps_p) == []
    assert tdh.find_noop_argparse_flags(rp_p) == []
    assert check_routes.main(["--repo-only"]) == 0

    for p in (ps_p, cli_p, rp_p, Path(__file__).resolve()):
        txt = p.read_text(encoding="utf-8")
        assert not trc.LOCAL_PATH_RE.search(txt), f"{p.name} leaks a local path"
        low = txt.lower()
        for tok in set(trc.TOKEN_RE.findall(low)) | set(re.findall(r"[a-z0-9]+", low)):
            dig = trc._sha24(tok)
            assert dig not in trc.FORBIDDEN_TOKEN_SHA24, f"{p.name} leaks private token sha24={dig}"
        for run in trc.CJK_RUN_RE.findall(txt):
            for i in range(len(run) - 1):
                dig = trc._sha24(run[i : i + 2])
                assert dig not in trc.FORBIDDEN_TOKEN_SHA24, f"{p.name} leaks private CJK token sha24={dig}"
