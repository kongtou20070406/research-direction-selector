"""Dual positive + negative tests for v8.28.26 zero-FP cleanup, table hygiene, exhibit parity, prose tells & formal scanners."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _sub in (ROOT / "skills" / "paper-write" / "scripts", ROOT / "tests"):
    if str(_sub) not in sys.path:
        sys.path.insert(0, str(_sub))

import latex_text  # noqa: E402
import manuscript_formal as mf  # noqa: E402
import paper_gate as pg  # noqa: E402
import paper_narrative_checks as pnc  # noqa: E402
import process_leak as pl  # noqa: E402
import test_doc_hygiene as tdh  # noqa: E402
import test_readme_contract as trc  # noqa: E402


def test_zero_fp_dual_main_macro_defs_caption_span_appendix_scope_and_safe_dashes(tmp_path: Path) -> None:
    # 1. Dual-main (`main_tex`) excludes sibling \begin{document} + strips \def/\newcommand before _REF_RE & clarity
    pdir = tmp_path / "dual_main"
    (pdir / "sections").mkdir(parents=True)
    (pdir / "paper_gate.json").write_text(json.dumps({"main_tex": "main_conf.tex", "symbol_collision_allow": ["\\R"]}), encoding="utf-8")
    (pdir / "math_commands.tex").write_text(
        "\\newcommand{\\R}{\\mathbb{R}}\n"
        "\\def\\figref#1{figure~\\ref{#1}}\n"
        "\\newcommand{\\secref}[1]{Section~\\ref{#1}}\n"
        "\\newcommand{\\longdef}{" + ("alpha beta gamma delta " * 30) + "}\n",
        encoding="utf-8",
    )
    (pdir / "main_conf.tex").write_text(
        "\\documentclass{article}\n\\newcommand{\\R}{\\mathbb R}\n\\newcommand{\\Ours}{ProtoNet}\n"
        "\\input{math_commands}\n\\begin{document}\n\\input{sections/intro}\n\\label{sec:end}\n\\end{document}\n",
        encoding="utf-8",
    )
    (pdir / "main_alt.tex").write_text(
        "\\documentclass{article}\n\\newcommand{\\Ours}{AltNet}\n\\begin{document}\n\\label{sec:end}\nAlt draft.\n\\end{document}\n",
        encoding="utf-8",
    )
    (pdir / "sections" / "intro.tex").write_text(
        "\\section{Introduction}\\label{sec:intro}\nWe study stable optimization as noted in Section~\\ref{sec:intro}.\n",
        encoding="utf-8",
    )
    errs, warns, _ = pg.run_readonly_checks(pdir, no_sorry=True)
    assert errs == [], errs
    assert not any("clarity math_commands.tex" in w for w in warns), warns

    # Negative mutation: real missing \ref in body STILL fails with accurate 1-based line number
    (pdir / "sections" / "intro.tex").write_text(
        "\\section{Introduction}\\label{sec:intro}\n\\newcommand{\\wrap}[1]{\n  \\ref{#1}\n}\nSee Section~\\ref{sec:ghost}.\n",
        encoding="utf-8",
    )
    errs_bad, _, _ = pg.run_readonly_checks(pdir, no_sorry=True)
    assert any("missing-ref sections/intro.tex:5 \\ref{sec:ghost}" in e for e in errs_bad), errs_bad

    # Negative mutation: removing symbol_collision_allow exposes genuine \R collision between active main_conf.tex & math_commands.tex
    (pdir / "paper_gate.json").write_text(json.dumps({"main_tex": "main_conf.tex"}), encoding="utf-8")
    sym_errs = mf.check_theory_and_symbols(pdir)
    assert any("Cross-file macro collision for \\R" in e for e in sym_errs), sym_errs

    # 2. _extract_captions detects bottom-captioned table even >1,600 chars after \begin{table}
    long_rows = "\n".join(f"Model-{i} & 12.{i} & 34.{i} & 56.{i} & 78.{i} \\\\" for i in range(45))
    assert len(long_rows) > 1500
    long_tab = (
        "\\begin{table}[t]\n\\begin{tabular}{lrrrr}\n\\toprule\nModel & M1 & M2 & M3 & M4 \\\\\n\\midrule\n"
        f"{long_rows}\n\\bottomrule\n\\end{{tabular}}\n"
        "\\caption{Summary across 12, 24, 36, 48, 60, 72, 84, and 96 checkpoints on held-out grids.}\\label{tab:long}\n\\end{table}\n"
        "See Table~\\ref{tab:long}."
    )
    caps = pnc._extract_captions(long_tab)
    assert len(caps) == 1 and caps[0][3] is True
    r_lt = pnc.check_narrative_texts([("main.tex", long_tab)])
    assert not any("CAPTION-" in x for x in r_lt["errors"] + r_lt["warnings"]), r_lt

    # 3. Main-body scoping for CAPTION-DENSE shorthand & NARR-INLINE-MATH-SOUP + arrow/dagger parens + 256^2 normalization
    app_cap_and_math = (
        "\\documentclass{article}\n\\begin{document}\n\\section{Method}\nClean prose describing our model.\n"
        "\\appendix\n\\section{Appendix Theory}\n"
        "Given $a$, $b$, $c$, $d$, $e$, and $f$, we expand $\\sum_{i=1}^n x_i^2 = \\frac{1}{n}\\arg\\min_w \\|Xw-y\\|_2^2 + \\lambda\\|w\\|_2^2$. "
        "Next, we evaluate $r_1$, $r_2$, $r_3$, $r_4$, $r_5$, and $r_6$ via $\\alpha^{(k+1)} = \\alpha^{(k)} - (J^\\top J + \\lambda I)^{-1} J^\\top r_k$. "
        "Finally, we bound $g_1$, $g_2$, and $g_3$ under exact smoothness.\n"
        "\\begin{table}\n\\begin{tabular}{lrr}\\toprule Model & PSNR & VRAM \\\\\\midrule Base & 31.2 & 4.1 \\\\\\bottomrule\\end{tabular}\n"
        "\\caption{Pure IEEE FP32 latency (ms/img$\\downarrow$) and VRAM (GiB$\\downarrow$) on RTX 5090 ($^{\\ddagger}$) reporting PSNR ($\\uparrow$) and SSIM ($\\uparrow$).}\\label{tab:app_hw}\n"
        "\\end{table}\nSee Table~\\ref{tab:app_hw}.\n\\end{document}\n"
    )
    r_app = pnc.check_narrative_texts([("main.tex", app_cap_and_math)])
    assert not any(w.startswith(("CAPTION-DENSE", "NARR-INLINE-MATH-SOUP")) for w in r_app["warnings"]), r_app

    # Negative mutation: hardware shorthand in MAIN-BODY caption STILL warns
    main_hw_cap = (
        "\\begin{table}\\begin{tabular}{lr}\\toprule M & V \\\\\\midrule A & 1 \\\\\\bottomrule\\end{tabular}"
        "\\caption{Pure IEEE FP32 throughput on RTX 5090 hardware.}\\label{tab:mhw}\\end{table} See Table~\\ref{tab:mhw}."
    )
    assert any(w.startswith("CAPTION-DENSE") for w in pnc.check_narrative_texts([("main.tex", main_hw_cap)])["warnings"])

    # 256^2 / 1024^2 count as 1 token each (11 tokens stays under 12-number extreme threshold; genuine 12 tokens still fires)
    pow_prose = (
        "\\section{Experiments}\nAcross $256^2$ and $1024^2$ resolutions on held-out grids, our kernel cuts $256^2$ cost by 27.2\\%, "
        "runs 1.62x faster than baseline A, 1.24x faster than baseline B, 2.55x faster than baseline C, "
        "and lowers $1024^2$ memory by 255 MB while keeping error at 0.31 and 0.42 across both evaluation splits.\n"
    )
    assert not any(w.startswith("NARR-PROSE-NUM-STUFF") for w in pnc.check_narrative_texts([("exp.tex", pow_prose)])["warnings"])

    # 4. Safe-dash exclusion (P7): numeric ranges, math minus, compound proper names NEVER fire; excessive prose em-dashes DO fire
    safe_dashes = (
        "\\section{Method}\nWe compare Gauss-Newton steps across epochs 27--30, 31--40, 41--50, 51--60, 61--70, and 71—80 "
        "using $a - b$ updates and 高斯-牛顿 iterations with zero narrative em-dashes in clean technical prose.\n"
    )
    assert not any("NARR-AI-SLOP-RHYTHM" in w for w in pnc.check_narrative_texts([("safe.tex", safe_dashes)])["warnings"])
    emdash_spam = "\\section{Method}\nOur model---simple---fast---stable---clean---and general---improves validation loss cleanly.\n"
    assert any("NARR-AI-SLOP-RHYTHM" in w for w in pnc.check_narrative_texts([("spam.tex", emdash_spam)])["warnings"])

    # 5. Dead rows pruned from gates-and-freeze.md while symbol_collision_allow remains documented
    gf_txt = (ROOT / "skills" / "paper-write" / "references" / "gates-and-freeze.md").read_text(encoding="utf-8")
    for dead in ("| `acronyms` |", "| `term_context` |", "| `semantic.term_ignore` |"):
        assert dead not in gf_txt
    assert "`symbol_collision_allow`" in gf_txt


def test_table_hygiene_and_exhibit_parity_positive_and_negative() -> None:
    # Positive control: clean booktabs tables, standard ML headers, matched caption/table/prose benchmarks, unique captions
    clean_doc = (
        "\\documentclass{article}\n\\title{CleanBench: Simple Residual Scaling}\n\\begin{document}\n"
        "\\section{Experiments}\nWe define the custom score CustomIndex before reporting results. "
        "Table~\\ref{tab:main} shows strong gains on WikiText-103 and AlphaQA across matched budgets.\n"
        "\\begin{table}[t]\\begin{tabular}{lrrrrr}\\toprule\n"
        "Model & NLL $\\downarrow$ & PPL $\\downarrow$ & WT-103 $\\downarrow$ & AlphaQA $\\uparrow$ & CustomIndex $\\uparrow$ \\\\\n\\midrule\n"
        "Base & 3.41 & 30.2 & 45.1 & 61.2 & 0.81 \\\\\n"
        "Ours & 3.20 & 24.5 & 41.3 & 66.8 & 0.92 \\\\\n\\bottomrule\\end{tabular}\n"
        "\\caption{Main comparison on WikiText-103 and AlphaQA reporting NLL, PPL, and CustomIndex.}\\label{tab:main}\\end{table}\n"
        "\\appendix\n\\section{Extra}\n"
        "\\begin{table}[t]\\begin{tabular}{lrrrr}\\toprule\n"
        "Model & MMLU $\\uparrow$ & GSM8K $\\uparrow$ & PSNR $\\uparrow$ & SSIM $\\uparrow$ \\\\\n\\midrule\n"
        "Base & --- & --- & --- & --- \\\\\n"
        "Ours & 55.0 & 42.1 & 31.2 & 0.89 \\\\\n\\bottomrule\\end{tabular}\n"
        "\\caption{Appendix multi-metric breakdown across MMLU, GSM8K, PSNR, and SSIM benchmarks.}\\label{tab:app}\\end{table}\n"
        "See Table~\\ref{tab:app}.\n\\end{document}\n"
    )
    r_ok = pnc.check_narrative_texts([("main.tex", clean_doc)])
    assert r_ok["errors"] == [], r_ok["errors"]
    assert not any(w.startswith(("TAB-", "PARITY-")) for w in r_ok["warnings"]), r_ok["warnings"]

    # Negative mutations: trigger EVERY table-hygiene and exhibit-parity advisory cleanly
    dup_sent = "All checkpoints are evaluated under identical decoding hyperparameters across three seeds."
    bad_doc = (
        "\\documentclass{article}\n\\begin{document}\n\\section{Experiments}\n"
        "Table~\\ref{tab:cram} shows that our model beats baselines on AlphaBench and BetaSuite cleanly.\n"
        "\\begin{table}[t]\\resizebox{\\columnwidth}{!}{\\begin{tabular}{lrrrrrr}\\toprule\n"
        "Model & Raw/Unit & MetricA / MetricB & Max |ZX| & AlphaBench & M5 & M6 \\\\\n\\midrule\n"
        "Dense & 1.2 / 2.3 & 4.5 / 6.7 & --- & --- & --- & --- \\\\\n"
        "Ours & 1.5 / 2.6 & 4.8 / 6.9 & 0.12 & 72.4 & 10.1 & 20.2 \\\\\n\\bottomrule\\end{tabular}}\n"
        f"\\caption{{Main evaluation on AlphaBench. {dup_sent}}}\\label{{tab:cram}}\\end{{table}}\n"
        "\\begin{table}[t]\\begin{tabular}{lrrrr}\\toprule\n"
        "Model & AlphaBench & BetaSuite & GammaEval & DeltaQA \\\\\n\\midrule\n"
        "Dense & 60.1 & 51.2 & 44.3 & 33.4 \\\\\n"
        "Ours & 72.4 & 63.5 & 55.6 & 45.7 \\\\\n\\bottomrule\\end{tabular}\n"
        f"\\caption{{Breakdown across AlphaBench, BetaSuite, GammaEval, DeltaQA, and OrphanBench-99. {dup_sent}}}\\label{{tab:full}}\\end{{table}}\n"
        "See Table~\\ref{tab:full}.\n\\end{document}\n"
    )
    r_bad = pnc.check_narrative_texts([("main.tex", bad_doc)])
    assert r_bad["errors"] == [], r_bad["errors"]  # strictly advisory!
    w_joined = "\n".join(r_bad["warnings"])
    for code, needle in (
        ("TAB-RESIZEBOX-CRAM", "severe \\columnwidth >=6 cols"),
        ("TAB-SLASH-CRAM", "tab:cram"),
        ("TAB-HEADER-UNDEFINED", "Raw/Unit"),
        ("TAB-HEADER-UNDEFINED", "ZX"),
        ("TAB-SPARSE-VOID", "tab:cram"),
        ("PARITY-CAPTION-COL", "OrphanBench-99"),
        ("PARITY-PROSE-TABLE", "BetaSuite"),
        ("TAB-CAPTION-BOILERPLATE", "identical caption sentence"),
    ):
        assert any(w.startswith(code) and needle in w for w in r_bad["warnings"]), f"Missing {code} ({needle}) in:\n{w_joined}"


def test_prose_advisories_ing_tail_blog_2col_abs_limit_knife_and_cite_laundry() -> None:
    # Positive controls: clean prose passes all 5 advisories
    w180 = " ".join(["simple"] * 180)
    clean_tex = (
        "\\documentclass[twocolumn]{article}\n\\begin{document}\n"
        f"\\begin{{abstract}}{w180}.\\end{{abstract}}\n"
        "\\section{Introduction}\nOur update stabilizes training, demonstrating that variance drops. "
        "Direct verbs explain every mechanism without conversational filler.\n"
        "\\section{Related Work}\nPrior work explores recurrence \\citep{a1,a2,a3,a4,a5}.\n"
        "\\section*{Limitations}\n" + (" ".join(["scope"] * 180)) + ".\n\\end{document}\n"
    )
    r_clean = pnc.check_narrative_texts([("clean.tex", clean_tex)])
    assert not any(w.startswith(("NARR-ING-TAIL", "NARR-BLOG-REGISTER", "NARR-ABS-2COL-LONG", "NARR-LIMIT-KNIFE", "NARR-CITE-LAUNDRY")) for w in r_clean["warnings"]), r_clean["warnings"]

    # Single-column 215w abstract must NOT trigger NARR-ABS-2COL-LONG
    w215 = " ".join(["simple"] * 215)
    r_1col = pnc.check_narrative_texts([("onecol.tex", f"\\documentclass{{article}}\\begin{{document}}\\begin{{abstract}}{w215}.\\end{{abstract}}\\end{{document}}")])
    assert not any(w.startswith("NARR-ABS-2COL-LONG") for w in r_1col["warnings"])

    # Negative mutations: trigger all 5 advisories
    lim_para = " ".join(["limitation"] * 110) + "."
    bad_tex = (
        "\\documentclass{article}\n\\usepackage[review]{acl}\n\\begin{document}\n"
        f"\\begin{{abstract}}{w215}.\\end{{abstract}}\n"
        "\\section{Introduction}\nLet's pause and examine the loss, demonstrating that depth grows cleanly. "
        "Here's the catch: variance also drops, underscoring that normalization works.\n"
        "\\section{Related Work}\nMany studies examine scaling \\citep{k1,k2,k3} and memory \\citep{k4,k5,k6}.\n"
        "\\section*{Limitations}\n"
        f"\\paragraph{{Compute.}} {lim_para}\n\\paragraph{{Data.}} {lim_para}\n\\paragraph{{Transfer.}} {lim_para}\n"
        "\\end{document}\n"
    )
    r_bad = pnc.check_narrative_texts([("bad.tex", bad_tex)])
    assert r_bad["errors"] == []
    for code in ("NARR-ING-TAIL", "NARR-BLOG-REGISTER", "NARR-ABS-2COL-LONG", "NARR-LIMIT-KNIFE", "NARR-CITE-LAUNDRY"):
        assert any(w.startswith(code) for w in r_bad["warnings"]), f"Missing {code} in {r_bad['warnings']}"


def test_index_origin_symbol_role_and_internal_codename_scanners(tmp_path: Path) -> None:
    # 1. Index-origin drift & symbol-role collision in manuscript_formal.py (advisory warnings + symbol_collision_allow exemption)
    pdir = tmp_path / "formal_roles"
    pdir.mkdir()
    (pdir / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\n"
        "\\section{Method}\nGiven an input sequence of length $L$, our recurrent layer iterates $h_t = F(h_{t-1})$ for $t = 1, \\dots, T$.\n"
        "\\begin{table}\\begin{tabular}{lrr}\\toprule\n"
        "Model ($L_{\\text{train}}=16$) & $L_{8192}$ $\\downarrow$ & PPL $\\downarrow$ \\\\\n\\midrule\n"
        "Ours & 3.12 & 22.6 \\\\\n\\bottomrule\\end{tabular}\\end{table}\n"
        "\\appendix\n\\section{Per-Layer Check}\n"
        "\\begin{table}\\begin{tabular}{lr}\\toprule Layer & Ratio vs.\\ $t{=}0$ \\\\\\midrule 0 & 1.00 \\\\\\bottomrule\\end{tabular}\\end{table}\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    errs, stats = mf.verify_manuscript(pdir)
    assert errs == [], errs
    warns = stats["warnings"]
    assert any(w.startswith("INDEX-ORIGIN-DRIFT") and "'t'" in w for w in warns), warns
    assert any(w.startswith("SYMBOL-ROLE-COLLISION") and "$L_{8192}$" in w and "train" not in w for w in warns), warns

    # Positive control: symbol_collision_allow suppresses both cleanly
    (pdir / "paper_gate.json").write_text(json.dumps({"symbol_collision_allow": ["t", "L"]}), encoding="utf-8")
    _, stats_allow = mf.verify_manuscript(pdir)
    assert not any(w.startswith(("INDEX-ORIGIN-DRIFT", "SYMBOL-ROLE-COLLISION")) for w in stats_allow["warnings"])

    # Positive control: 0-based Method (t=0, 1, ..., T) + length qualifier L_{train} produces 0 warnings
    pdir_ok = tmp_path / "formal_clean"
    pdir_ok.mkdir()
    (pdir_ok / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\n"
        "\\section{Method}\nOn input of length $L$, we iterate for $t = 0, 1, \\dots, T$.\n"
        "\\begin{table}\\begin{tabular}{lr}\\toprule Model & $L_{\\text{train}}$ \\\\\\midrule Ours & 16 \\\\\\bottomrule\\end{tabular}\\end{table}\n"
        "\\appendix\\section{Check}\nAt $t=0$ the baseline matches.\n\\end{document}\n",
        encoding="utf-8",
    )
    _, stats_ok = mf.verify_manuscript(pdir_ok)
    assert not any(w.startswith(("INDEX-ORIGIN-DRIFT", "SYMBOL-ROLE-COLLISION")) for w in stats_ok["warnings"])

    # 2. Internal codename scanner (process_leak.py + paper_gate advisory integration)
    leak_tex = (
        "\\section{Method}\nWe introduce CleanArch-Base in Section 3.\n"
        "\\section{Appendix}\\label{app:trackb_audit}\n"
        "\\includegraphics{figs/fig_phase2_sweep.pdf}\n"
        "\\begin{tabular}{lr}\\toprule Model & Acc \\\\\\midrule\n"
        "CleanArch-Base & 80.1 \\\\\n"
        "CitedVariant-Pure \\citep{ref1} & 78.2 \\\\\n"
        "ProtoMorph-Ortho & 74.5 \\\\\n"
        "SpecReg+Clamp & 71.0 \\\\\n"
        "v4_ablation & 69.2 \\\\\n"
        "\\bottomrule\\end{tabular}\n"
    )
    hits = pl.find_codename_leaks([("appendix.tex", leak_tex)])
    toks = {h["token"] for h in hits}
    assert {"app:trackb_audit", "figs/fig_phase2_sweep.pdf", "ProtoMorph-Ortho", "SpecReg+Clamp", "v4_ablation"} <= toks, hits
    assert "CleanArch-Base" not in toks and "CitedVariant-Pure" not in toks

    # Positive control: normal labels/paths (`fig:tracking_curve`), size suffixes (`ConvNext-Small`), & prose-defined names never fire
    clean_code_tex = (
        "\\section{Method}\\label{sec:tracking_curve}\nWe compare ProtoMorph-Ortho and ConvNext-Small.\n"
        "\\includegraphics{figs/tracking_curve.pdf}\n"
        "\\begin{tabular}{lr}\\toprule Model & Acc \\\\\\midrule ProtoMorph-Ortho & 81.0 \\\\ ConvNext-Small & 79.0 \\\\\\bottomrule\\end{tabular}\n"
    )
    assert pl.find_codename_leaks([("clean.tex", clean_code_tex)]) == []

    # Verify paper_gate surfaces codename leaks as advisory warnings (NOT exit-1 errors)
    cdir = tmp_path / "codename_gate"
    cdir.mkdir()
    (cdir / "refs.bib").write_text("@article{ref1, title={Ref}, author={Author}, year={2024}}\n", encoding="utf-8")
    (cdir / "main.tex").write_text("\\documentclass{article}\\begin{document}\n" + leak_tex + "\\end{document}\n", encoding="utf-8")
    g_errs, g_warns, _ = pg.run_readonly_checks(cdir)
    assert g_errs == [], g_errs
    assert any("codename-leak" in w and "ProtoMorph-Ortho" in w for w in g_warns), g_warns


def test_r1_root_selection_input_parity_static_macro_hline_noncircular_appendix_and_escaped_codenames(tmp_path: Path) -> None:
    # 1. Default root selection without paper_gate.json picks real \begin{document} main.tex over alphabetical defs.tex,
    #    and select_active_tex_files never drops sibling \begin{document} roots when main_tex lacks \begin{document}.
    rdir = tmp_path / "defs_and_main"
    (rdir / "extra").mkdir(parents=True)
    (rdir / "defs.tex").write_text("% \\begin{document} commented out\n\\newcommand{\\vecx}{\\mathbf{x}}\n", encoding="utf-8")
    (rdir / "main.tex").write_text(
        "\\documentclass{article}\n\\input{defs}\n\\begin{document}\n"
        "\\section{Intro}\\label{sec:ok}\n\\input {extra/sub}\n\\end{document}\n",
        encoding="utf-8",
    )
    (rdir / "extra" / "sub.tex").write_text(
        "\\newcommand{\\goodref}{Section~\\ref{sec:ok}}\n"
        "\\newcommand{\\figref}[1]{Fig.~\\ref{#1}}\n"
        "\\def\\secref#1{Sec.~\\ref{#1}}\n"
        "See Section~\\ref{sec:missing_extra}.\n",
        encoding="utf-8",
    )
    cfg = pg.load_config(rdir)
    assert cfg["main"] == "main.tex", cfg
    # Direct select_active_tex_files with non-document main_tex="defs.tex" MUST preserve main.tex
    sel_defs = [rel.as_posix() for rel, _, _ in latex_text.select_active_tex_files(rdir, main_tex="defs.tex")]
    assert "main.tex" in sel_defs and "defs.tex" in sel_defs, sel_defs
    # Active file parity: paper_gate follows \input {extra/sub} outside sections*/ and catches broken ref
    errs_e, _, _ = pg.run_readonly_checks(rdir, no_sorry=True)
    assert any("missing-ref extra/sub.tex:4 \\ref{sec:missing_extra}" in e for e in errs_e), errs_e
    assert not any("#1" in e for e in errs_e), errs_e
    # Positive + negative parameterless macro \ref check: static \ref inside parameterless macro IS checked
    (rdir / "extra" / "sub.tex").write_text(
        "\\newcommand{\\figref}[1]{Fig.~\\ref{#1}}\n"
        "\\newcommand{\\badstatic}{Section~\\ref{sec:ghost_static}}\n"
        "See \\badstatic{} and Section~\\ref{sec:ok}.\n",
        encoding="utf-8",
    )
    errs_m, _, _ = pg.run_readonly_checks(rdir, no_sorry=True)
    assert any("missing-ref extra/sub.tex:2 \\ref{sec:ghost_static}" in e for e in errs_m), errs_m
    # Fixing the static label clears all errors cleanly
    (rdir / "extra" / "sub.tex").write_text(
        "\\section{Sub}\\label{sec:ghost_static}\n\\newcommand{\\goodstatic}{Section~\\ref{sec:ghost_static}}\nSee \\goodstatic.\n",
        encoding="utf-8",
    )
    assert pg.run_readonly_checks(rdir, no_sorry=True)[0] == []
    # Prefer paper.tex over alphabetical alpha.tex when both contain \begin{document}; also handle no-\begin{document} dir cleanly
    p2 = tmp_path / "prefer_paper"
    p2.mkdir()
    (p2 / "alpha.tex").write_text("\\documentclass{article}\\begin{document}Alt.\\end{document}\n", encoding="utf-8")
    (p2 / "paper.tex").write_text("\\documentclass{article}\\begin{document}Real.\\end{document}\n", encoding="utf-8")
    assert pg.load_config(p2)["main"] == "paper.tex"
    p3 = tmp_path / "nodoc_dir"
    p3.mkdir()
    (p3 / "sec1.tex").write_text("\\section{Intro}\nSnippet without document env.\n", encoding="utf-8")
    assert pg.load_config(p3)["main"] == "sec1.tex"

    # 2. \hline-delimited tables trigger TAB-SPARSE-VOID in main body (not in appendix or with <4 voids)
    hline_bad = (
        "\\documentclass{article}\\begin{document}\\section{Experiments}\nSee Table~\\ref{tab:hl}.\n"
        "\\begin{table}[t]\\begin{tabular}{lrrrr}\\hline\n"
        "Model & M1 & M2 & M3 & M4 \\\\\\hline\n"
        "Base & --- & --- & --- & --- \\\\\\hline\n"
        "Ours & 1.2 & 2.3 & 3.4 & 4.5 \\\\\\hline\n"
        "\\end{tabular}\\caption{Main results.}\\label{tab:hl}\\end{table}\\end{document}\n"
    )
    assert any(w.startswith("TAB-SPARSE-VOID") and "tab:hl" in w for w in pnc.check_narrative_texts([("main.tex", hline_bad)])["warnings"])
    hline_ok = hline_bad.replace("Base & --- & --- & --- & ---", "Base & 1.0 & --- & --- & ---")
    assert not any(w.startswith("TAB-SPARSE-VOID") for w in pnc.check_narrative_texts([("main.tex", hline_ok)])["warnings"])
    hline_app = hline_bad.replace("\\section{Experiments}", "\\appendix\\section{Extra}")
    assert not any(w.startswith("TAB-SPARSE-VOID") for w in pnc.check_narrative_texts([("main.tex", hline_app)])["warnings"])

    # 3. Non-circular PARITY-PROSE-TABLE: matching against table header/body ONLY (caption cannot mask absent benchmark)
    circ_bad = (
        "\\documentclass{article}\\begin{document}\\section{Experiments}\n"
        "Table~\\ref{tab:circ} evaluates AlphaBench and PhantomSuite under matched compute.\n"
        "\\begin{table}[t]\\begin{tabular}{lr}\\toprule\nModel & AlphaBench \\\\\\midrule\n"
        "Base & 60.1 \\\\\nOurs & 72.4 \\\\\\bottomrule\\end{tabular}\n"
        "\\caption{Evaluation on AlphaBench and PhantomSuite.}\\label{tab:circ}\\end{table}\\end{document}\n"
    )
    w_circ = pnc.check_narrative_texts([("main.tex", circ_bad)])["warnings"]
    assert any(w.startswith("PARITY-PROSE-TABLE") and "PhantomSuite" in w for w in w_circ), w_circ
    circ_ok = circ_bad.replace("Model & AlphaBench", "Model & AlphaBench & PhantomSuite").replace("60.1", "60.1 & 51.0").replace("72.4", "72.4 & 64.0").replace("{lr}", "{lrr}")
    assert not any(w.startswith("PARITY-PROSE-TABLE") for w in pnc.check_narrative_texts([("main.tex", circ_ok)])["warnings"])

    # 4. Whitespace in \input {foo} / \include {bar} expanded by paper_narrative_checks.check_paper_dir
    wdir = tmp_path / "ws_inputs"
    (wdir / "extra").mkdir(parents=True)
    (wdir / "main.tex").write_text("\\documentclass{article}\\begin{document}\n\\input {extra/a}\n\\include {extra/b}\n\\end{document}\n", encoding="utf-8")
    (wdir / "extra" / "a.tex").write_text("\\section{Intro}\nWe delve into hidden dynamics cleanly.\n", encoding="utf-8")
    (wdir / "extra" / "b.tex").write_text("\\section{Method}\nDirect technical prose without hype.\n", encoding="utf-8")
    r_ws = pnc.check_paper_dir(wdir)
    assert any(w.startswith("NARR-AI-SLOP-VOCAB") and "delve" in w for w in r_ws["warnings"]), r_ws
    (wdir / "extra" / "a.tex").write_text("\\section{Intro}\nWe analyze hidden dynamics directly.\n", encoding="utf-8")
    assert not any(w.startswith("NARR-AI-SLOP-VOCAB") for w in pnc.check_paper_dir(wdir)["warnings"])

    # 5. Appendix boundary detection from \appendix\input{proofs} (even alphabetically before main.tex) in manuscript_formal
    adir = tmp_path / "app_flow"
    adir.mkdir()
    (adir / "a_proofs.tex").write_text("\\section{Proofs}\nAt $t=0$ the bound holds trivially.\n", encoding="utf-8")
    (adir / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\n\\section{Method}\n"
        "We iterate $h_t = F(h_{t-1})$ for $t = 1, \\dots, T$.\n\\appendix\\input{a_proofs}\n\\end{document}\n",
        encoding="utf-8",
    )
    _, st_app = mf.verify_manuscript(adir)
    assert any(w.startswith("INDEX-ORIGIN-DRIFT") and "'t'" in w for w in st_app["warnings"]), st_app["warnings"]
    # Positive control: moving \input{a_proofs} BEFORE \appendix places t=0 in main prose (0 drift warning)
    (adir / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\n\\section{Method}\n"
        "We iterate $h_t = F(h_{t-1})$ for $t = 1, \\dots, T$.\n\\input{a_proofs}\n\\appendix\n\\section{End}\nDone.\n\\end{document}\n",
        encoding="utf-8",
    )
    _, st_main = mf.verify_manuscript(adir)
    assert not any(w.startswith("INDEX-ORIGIN-DRIFT") for w in st_main["warnings"]), st_main["warnings"]

    # 6. Escaped TeX underscores \_ matched in process_leak._CODENAME_ID_RE (negative + positive)
    esc_tex = (
        "\\begin{tabular}{lr}\\toprule Model & Acc \\\\\\midrule\n"
        "phase2\\_trial & 71.2 \\\\\n"
        "trackb\\_audit & 70.4 \\\\\n"
        "\\texttt{v4\\_ablation} & 69.1 \\\\\n"
        "tracking\\_curve & 80.0 \\\\\n"
        "phase\\_shift & 79.5 \\\\\n"
        "\\bottomrule\\end{tabular}\n"
    )
    esc_toks = {h["token"] for h in pl.find_codename_leaks([("tab.tex", esc_tex)])}
    assert {"phase2\\_trial", "trackb\\_audit", "v4\\_ablation"} <= esc_toks, esc_toks
    assert not any(t in esc_toks for t in ("tracking\\_curve", "phase\\_shift")), esc_toks


def test_r2_nested_main_default_root_parity_zero_label_ref_single_bench_and_math_voids(tmp_path: Path) -> None:
    # 1. H-R2-03a: nested latex/main.tex MUST beat top-level main.tex across latex_text, paper_gate & manuscript_formal
    ndir = tmp_path / "nested_root"
    (ndir / "sections").mkdir(parents=True)
    (ndir / "latex" / "sections").mkdir(parents=True)
    (ndir / "paper_gate.json").write_text(json.dumps({"main_tex": "latex/main.tex"}), encoding="utf-8")
    (ndir / "main.tex").write_text(
        "\\documentclass{article}\\newcommand{\\Dup}{top}\\begin{document}\\input{sections/intro}\\ref{sec:stale_top}\\end{document}\n",
        encoding="utf-8",
    )
    (ndir / "sections" / "intro.tex").write_text("\\newcommand{\\Dup}{top2}\\section{Stale}\\ref{sec:stale_sec}\n", encoding="utf-8")
    (ndir / "latex" / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\\input{sections/intro}\\end{document}\n",
        encoding="utf-8",
    )
    (ndir / "latex" / "sections" / "intro.tex").write_text(
        "\\section{Nested}\\label{sec:nested}\nClean nested prose in Section~\\ref{sec:nested}.\n",
        encoding="utf-8",
    )
    sel_rel = [r.as_posix() for r, _, _ in latex_text.select_active_tex_files(ndir, main_tex="latex/main.tex")]
    assert sel_rel == ["latex/main.tex", "latex/sections/intro.tex"], sel_rel
    cfg_n = pg.load_config(ndir)
    pg_rel = [s.rel for s in pg.load_sources(ndir, cfg_n)]
    assert pg_rel == sel_rel, pg_rel
    errs_ok, _, stats_ok = pg.run_readonly_checks(ndir, no_sorry=True)
    assert errs_ok == [] and stats_ok["source_files"] == 2 and stats_ok["checked_files"] == 2, (errs_ok, stats_ok)
    mf_errs_ok, mf_stats_ok = mf.verify_manuscript(ndir, no_sorry=True)
    assert mf_errs_ok == [] and mf_stats_ok["source_files"] == 2, (mf_errs_ok, mf_stats_ok)

    # Negative: error inside active nested file IS caught; path-traversal main_tex NEVER reads outside root
    (ndir / "latex" / "sections" / "intro.tex").write_text(
        "\\section{Nested}\\label{sec:nested}\nBroken ref Section~\\ref{sec:missing_nested}.\n",
        encoding="utf-8",
    )
    errs_nested, _, _ = pg.run_readonly_checks(ndir, no_sorry=True)
    assert any("missing-ref latex/sections/intro.tex:2 \\ref{sec:missing_nested}" in e for e in errs_nested), errs_nested
    assert not any("stale_top" in e or "stale_sec" in e for e in errs_nested), errs_nested
    outside = tmp_path / "outside.tex"
    outside.write_text("\\documentclass{article}\\begin{document}Secret.\\end{document}\n", encoding="utf-8")
    esc_sel = [r.as_posix() for r, _, _ in latex_text.select_active_tex_files(ndir, main_tex="../outside.tex")]
    assert all("outside.tex" not in r for r in esc_sel), esc_sel

    # 2. H-R2-03b: consistent default root (paper.tex beats main_old.tex) with no config AND empty paper_gate.json
    cdir = tmp_path / "default_consistency"
    cdir.mkdir()
    (cdir / "main_old.tex").write_text(
        "\\documentclass{article}\\newcommand{\\X}{1}\\begin{document}Old draft \\ref{sec:old_ghost}.\\end{document}\n",
        encoding="utf-8",
    )
    (cdir / "paper.tex").write_text(
        "\\documentclass{article}\\newcommand{\\X}{2}\\begin{document}\\section{Main}\\label{sec:m}See Section~\\ref{sec:m}.\\end{document}\n",
        encoding="utf-8",
    )
    for has_empty_cfg in (False, True):
        if has_empty_cfg:
            (cdir / "paper_gate.json").write_text("{}", encoding="utf-8")
        assert latex_text.default_main_tex(cdir) == "paper.tex"
        assert pg.load_config(cdir)["main"] == "paper.tex"
        assert [r.as_posix() for r, _, _ in latex_text.select_active_tex_files(cdir)] == ["paper.tex"]
        assert [s.rel for s in pg.load_sources(cdir, pg.load_config(cdir))] == ["paper.tex"]
        errs_c, _, st_c = pg.run_readonly_checks(cdir, no_sorry=True)
        assert errs_c == [] and st_c["source_files"] == 1, (errs_c, st_c)
        mf_e, mf_s = mf.verify_manuscript(cdir, no_sorry=True)
        assert mf_e == [] and mf_s["source_files"] == 1, (mf_e, mf_s)

    # 3. H-R2-03c: manuscript_formal.verify_manuscript honors explicit `sources` (both tuple and Src formats)
    mf_e_override, mf_s_override = mf.verify_manuscript(
        cdir,
        sources=[("main_old.tex", cdir / "main_old.tex", "\\newcommand{\\Z}{1}"), ("paper.tex", cdir / "paper.tex", "\\newcommand{\\Z}{2}")],
    )
    assert any("Cross-file macro collision for \\Z" in e for e in mf_e_override) and mf_s_override["source_files"] == 2

    # 4. M-R2-07: missing-ref caught in 0-label documents (negative + positive)
    zdir = tmp_path / "zero_labels"
    zdir.mkdir()
    (zdir / "main.tex").write_text("\\documentclass{article}\\begin{document}\nSee Section~\\ref{sec:ghost0} and Eq.~\\eqref{eq:g0}.\n\\end{document}\n", encoding="utf-8")
    z_errs, _, _ = pg.run_readonly_checks(zdir, no_sorry=True)
    assert any("missing-ref main.tex:2 \\ref{sec:ghost0}" in e for e in z_errs), z_errs
    assert any("missing-ref main.tex:2 \\ref{eq:g0}" in e for e in z_errs), z_errs
    # Positive control: adding matching labels clears errors; 0-label doc without \ref passes
    (zdir / "main.tex").write_text("\\documentclass{article}\\begin{document}\n\\section{Intro}\\label{sec:ghost0}\\begin{equation}\\label{eq:g0}x=1\\end{equation}See Section~\\ref{sec:ghost0} and Eq.~\\eqref{eq:g0}.\n\\end{document}\n", encoding="utf-8")
    assert pg.run_readonly_checks(zdir, no_sorry=True)[0] == []
    (zdir / "main.tex").write_text("\\documentclass{article}\\begin{document}\nClean zero-label text without refs.\n\\end{document}\n", encoding="utf-8")
    assert pg.run_readonly_checks(zdir, no_sorry=True)[0] == []

    # 5. M-R2-08: PARITY-PROSE-TABLE catches single absent benchmark (no co-mentioned table benchmark) without false-firing on method names
    single_bench_bad = (
        "\\documentclass{article}\\begin{document}\n"
        "\\section{Introduction}\nWe introduce ProtoNet and evaluate on the CustomData dataset alongside BetaSuite.\n"
        "\\section{Experiments}\n"
        "Table~\\ref{tab:only} reports BetaSuite results under matched compute. "
        "Table~\\ref{tab:only} also summarizes CustomData accuracy.\n"
        "\\begin{table}[t]\\begin{tabular}{lr}\\toprule\nModel & AlphaBench \\\\\\midrule\n"
        "Base & 60.1 \\\\\nOurs & 72.4 \\\\\\bottomrule\\end{tabular}\n"
        "\\caption{Main results on AlphaBench.}\\label{tab:only}\\end{table}\n\\end{document}\n"
    )
    w_sb = pnc.check_narrative_texts([("main.tex", single_bench_bad)])["warnings"]
    assert any(w.startswith("PARITY-PROSE-TABLE") and "BetaSuite" in w for w in w_sb), w_sb
    assert any(w.startswith("PARITY-PROSE-TABLE") and "CustomData" in w for w in w_sb), w_sb

    # Positive control: method name ProtoNet (appearing elsewhere) and one-off CamelCase token do NOT false-fire
    method_only_ok = (
        "\\documentclass{article}\\begin{document}\n"
        "\\section{Method}\nWe introduce ProtoNet with damped residual updates.\n"
        "\\section{Experiments}\n"
        "Table~\\ref{tab:only} shows that ProtoNet outperforms baselines cleanly. "
        "Table~\\ref{tab:only} also highlights OneOffToken behavior.\n"
        "\\begin{table}[t]\\begin{tabular}{lr}\\toprule\nModel & AlphaBench \\\\\\midrule\n"
        "Base & 60.1 \\\\\nOurs & 72.4 \\\\\\bottomrule\\end{tabular}\n"
        "\\caption{Main results on AlphaBench.}\\label{tab:only}\\end{table}\n\\end{document}\n"
    )
    w_m_ok = pnc.check_narrative_texts([("main.tex", method_only_ok)])["warnings"]
    assert not any(w.startswith("PARITY-PROSE-TABLE") for w in w_m_ok), w_m_ok

    # 6. LOW (L642): unescaped $-$ sparse-cell counting (negative >=4 triggers, positive <4 & negative decimals do not)
    math_void_bad = (
        "\\documentclass{article}\\begin{document}\\section{Experiments}\nSee Table~\\ref{tab:mv}.\n"
        "\\begin{table}[t]\\begin{tabular}{lrrrr}\\toprule\n"
        "Model & M1 & M2 & M3 & M4 \\\\\\midrule\n"
        "Base & $-$ & $ - $ & $-$ & $-$ \\\\\n"
        "Ours & $-0.42$ & 2.3 & 3.4 & 4.5 \\\\\\bottomrule\n"
        "\\end{tabular}\\caption{Main comparison.}\\label{tab:mv}\\end{table}\\end{document}\n"
    )
    assert any(w.startswith("TAB-SPARSE-VOID") and "tab:mv" in w for w in pnc.check_narrative_texts([("main.tex", math_void_bad)])["warnings"])
    math_void_ok = math_void_bad.replace("Base & $-$ & $ - $ & $-$ & $-$", "Base & $-1.2$ & $-$ & $-$ & $-$")
    assert not any(w.startswith("TAB-SPARSE-VOID") for w in pnc.check_narrative_texts([("main.tex", math_void_ok)])["warnings"])


def test_v82826_budgets_doc_hygiene_and_zero_private_leaks() -> None:
    owned = [
        ROOT / "skills" / "paper-write" / "scripts" / "paper_narrative_checks.py",
        ROOT / "skills" / "paper-write" / "scripts" / "manuscript_formal.py",
        ROOT / "skills" / "paper-write" / "scripts" / "process_leak.py",
        ROOT / "skills" / "paper-write" / "scripts" / "paper_gate.py",
        ROOT / "skills" / "paper-write" / "scripts" / "latex_text.py",
        ROOT / "skills" / "paper-write" / "references" / "gates-and-freeze.md",
    ]
    for p in owned:
        if p.suffix == ".py":
            assert len(p.read_text(encoding="utf-8-sig").splitlines()) <= 950, p.name
    assert tdh.check_skill_total_loc_budget(ROOT) == []
    assert tdh.check_cli_invocations(ROOT, [ROOT / "skills" / "paper-write" / "references" / "gates-and-freeze.md"]) == []

    # Zero private leaks across all 6 owned files + this test file
    for p in [*owned, Path(__file__).resolve()]:
        txt = p.read_text(encoding="utf-8-sig")
        assert not trc.LOCAL_PATH_RE.search(txt), f"{p.name} leaks local path"
        low = txt.lower()
        for tok in set(trc.TOKEN_RE.findall(low)) | set(re.findall(r"[a-z0-9]+", low)):
            dig = trc._sha24(tok)
            assert dig not in trc.FORBIDDEN_TOKEN_SHA24, f"{p.name} leaks private token sha24={dig}"
        for run in trc.CJK_RUN_RE.findall(txt):
            for i in range(len(run) - 1):
                dig = trc._sha24(run[i : i + 2])
                assert dig not in trc.FORBIDDEN_TOKEN_SHA24, f"{p.name} leaks private CJK token sha24={dig}"
