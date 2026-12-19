"""Dual positive + negative tests for v8.28.26 metric conflict resolution, single-owner surfaces & 3-tier routing."""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _sub in (
    ROOT / "scripts",
    ROOT / "skills" / "paper-write" / "scripts",
    ROOT / "skills" / "research-lead" / "scripts",
    ROOT / "tests",
):
    if str(_sub) not in sys.path:
        sys.path.insert(0, str(_sub))

import check_routes  # noqa: E402
import paper_narrative_checks as pnc  # noqa: E402
import plain_check as pc  # noqa: E402
import rds_commands  # noqa: E402
import review_rubric_lib as rrl  # noqa: E402
import test_doc_hygiene as tdh  # noqa: E402
import test_readme_contract as trc  # noqa: E402


def _load_layout_audit():
    spec = importlib.util.spec_from_file_location("layout_audit", ROOT / "skills" / "latex-typeset" / "scripts" / "layout_audit.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_conflict1_caption_definition_trap_dual_pos_neg() -> None:
    tab_hdr = (
        "\\begin{table}[t]\\begin{tabular}{lrrrrr}\\toprule\n"
        "Model & |ZX| & RV & QAS & DR & Raw/Unit \\\\\\midrule\n"
        "Base & 0.14 & 0.32 & 61.2 & 1.80 & 0.72 \\\\\n"
        "Ours & 0.06 & 0.18 & 68.5 & 1.12 & 0.91 \\\\\n\\bottomrule\\end{tabular}\n"
    )
    # Positive 1a: 5 parenthetical (X) header definitions pass BOTH TAB-HEADER-UNDEFINED and CAPTION-DENSE/SOUP
    doc_paren = (
        "\\documentclass{article}\\begin{document}\\section{Experiments}\nSee Table~\\ref{tab:p}.\n"
        + tab_hdr
        + "\\caption{Main evaluation across suites reporting Zero-Crossing (ZX), Residual Variance (RV), "
          "Quality-Aware Score (QAS), Drift Ratio (DR), and Normalized Ratio (Raw/Unit) with higher ($\\uparrow$) or lower ($\\downarrow$) better.}"
          "\\label{tab:p}\\end{table}\n\\end{document}\n"
    )
    r_p = pnc.check_narrative_texts([("main.tex", doc_paren)])
    assert r_p["errors"] == [], r_p["errors"]
    assert not any(w.startswith(("TAB-HEADER-UNDEFINED", "CAPTION-DENSE", "CAPTION-UNREADABLE-SOUP")) for w in r_p["warnings"]), r_p["warnings"]

    # Positive 1b: 105-word hero caption + 30w inline X: .../X = ... definitions (raw >135w) + ns:/L4: defs pass cleanly
    hero_105 = " ".join(["Clean benchmark evaluation across held-out domains compares matched models under identical training budgets."] * 8)
    doc_inline = (
        "\\documentclass{article}\\begin{document}\\section{Experiments}\nSee Table~\\ref{tab:i}.\n"
        + tab_hdr
        + f"\\caption{{{hero_105} ZX: zero-crossing rate ($\\downarrow$); RV: residual variance ($\\downarrow$); "
          "QAS = quality-aware score ($\\uparrow$); DR = drift ratio ($\\downarrow$); Raw/Unit: normalized ratio ($\\uparrow$); "
          "ns: not significant; L4: Layer-4 score.}\\label{tab:i}\\end{table}\n\\end{document}\n"
    )
    r_i = pnc.check_narrative_texts([("main.tex", doc_inline)])
    assert r_i["errors"] == [], r_i["errors"]
    assert not any(w.startswith(("TAB-HEADER-UNDEFINED", "CAPTION-DENSE", "CAPTION-UNREADABLE-SOUP")) for w in r_i["warnings"]), r_i["warnings"]

    # Positive 1c: X (gloss) and parenthetical legend (X: ...; Y = ...) both pass cleanly
    doc_gloss = (
        "\\documentclass{article}\\begin{document}\\section{Experiments}\nSee Table~\\ref{tab:g} and Table~\\ref{tab:l}.\n"
        + tab_hdr
        + "\\caption{Main comparison reporting ZX (zero-crossing rate), RV (residual variance), QAS (quality score), DR (drift ratio), and Raw/Unit (normalized ratio).}\\label{tab:g}\\end{table}\n"
        + tab_hdr
        + "\\caption{Matched evaluation (ZX: zero-crossing rate; RV = residual variance; QAS: quality score; DR = drift ratio; Raw/Unit: normalized ratio; lower is better).}\\label{tab:l}\\end{table}\n\\end{document}\n"
    )
    r_g = pnc.check_narrative_texts([("main.tex", doc_gloss)])
    assert r_g["errors"] == [], r_g["errors"]
    assert not any(w.startswith(("TAB-HEADER-UNDEFINED", "CAPTION-DENSE", "CAPTION-UNREADABLE-SOUP")) for w in r_g["warnings"]), r_g["warnings"]

    # Negative 1a: removing definitions still fires TAB-HEADER-UNDEFINED
    doc_undef = (
        "\\documentclass{article}\\begin{document}\\section{Experiments}\nSee Table~\\ref{tab:u}.\n"
        + tab_hdr + "\\caption{Main evaluation across held-out suites.}\\label{tab:u}\\end{table}\\end{document}\n"
    )
    assert any(w.startswith("TAB-HEADER-UNDEFINED") for w in pnc.check_narrative_texts([("main.tex", doc_undef)])["warnings"])

    # Negative 1b: real hardware/delta shorthand (even disguised with ':') still fires CAPTION-DENSE
    for bad_cap in (
        "Pure IEEE FP32 throughput on RTX 5090 hardware.",
        "Main results (RTX 5090: GPU used; +3/-0: win delta).",
        "Main results (note seed two diverged slightly) (we tuned decay) (excluding diverged trials) (see section four).",
    ):
        doc_hw = (
            "\\documentclass{article}\\begin{document}\\section{Experiments}\\begin{table}\\begin{tabular}{lr}\\toprule M & V \\\\\\midrule A & 1 \\\\\\bottomrule\\end{tabular}"
            f"\\caption{{{bad_cap}}}\\label{{tab:hw}}\\end{{table}} See Table~\\ref{{tab:hw}}.\\end{{document}}\n"
        )
        assert any(w.startswith("CAPTION-DENSE") for w in pnc.check_narrative_texts([("main.tex", doc_hw)])["warnings"]), bad_cap

    # Negative 1c: 145w rambling table caption without defs still triggers CAPTION-UNREADABLE-SOUP
    ramble = " ".join(["verbose"] * 145)
    doc_soup = (
        "\\documentclass{article}\\begin{document}\\begin{table}\\begin{tabular}{lr}\\toprule M & V \\\\\\midrule A & 1 \\\\\\bottomrule\\end{tabular}"
        f"\\caption{{{ramble}.}}\\label{{tab:s}}\\end{{table}} See Table~\\ref{{tab:s}}.\\end{{document}}\n"
    )
    assert any(e.startswith("CAPTION-UNREADABLE-SOUP") for e in pnc.check_narrative_texts([("main.tex", doc_soup)])["errors"])

    # Negative 1d: figure captions remain strict (exemption is table-only)
    fig_4p = "\\begin{figure}\\caption{Overview of (ZX) and (RV) and (QAS) and (DR) plots.}\\label{fig:f}\\end{figure} See Fig.~\\ref{fig:f}."
    assert any(w.startswith("CAPTION-DENSE") for w in pnc.check_narrative_texts([("main.tex", fig_4p)])["warnings"])

    # ReDoS guard: _TAB_DEF_PAREN_RE stays linear (<50ms) on 30 unclosed parens / comma-delimited def items
    import time
    for evil in ("(" + "AA: bb, " * 30, "(" * 30 + "AA: bb, " * 30, "(AA: b c d, " * 30, "(" + "AA: bb; " * 30):
        t0 = time.perf_counter()
        assert pnc._TAB_DEF_PAREN_RE.search(evil) is None
        _ = pnc._strip_table_caption_defs(evil)
        assert (time.perf_counter() - t0) < 0.05, f"ReDoS regression on {evil[:40]!r}"
    # Positive control: valid closed legend still matches and strips cleanly
    valid_leg = "(ZX: zero-crossing rate; RV = residual variance; lower is better)"
    assert pnc._TAB_DEF_PAREN_RE.fullmatch(valid_leg) is not None
    assert pnc._strip_table_caption_defs(valid_leg).strip() == ""


def test_conflict2_resizebox_single_owner_surface_boundary(tmp_path: Path) -> None:
    la = _load_layout_audit()
    assert la.SURFACE_OWNERS["SHRINK_RESIZEBOX"] == "layout_geometry"
    assert la.CANONICAL_DOMAINS["SHRINK_RESIZEBOX"] == pnc.CANONICAL_DOMAINS["TAB-RESIZEBOX-CRAM"] == "tex_table_resizebox"
    assert pnc.SURFACE_OWNERS["TAB-RESIZEBOX-CRAM"] == "layout_geometry:SHRINK_RESIZEBOX"

    # Positive: mild/moderate \resizebox (\textwidth 5 cols or \columnwidth 4 cols) owned ONLY by layout_audit (0 double-count!)
    mild_tex = (
        "\\documentclass{article}\\begin{document}\\section{Experiments}\nSee Table~\\ref{tab:w} and Table~\\ref{tab:c}.\n"
        "\\begin{table*}[t]\\resizebox{\\textwidth}{!}{\\begin{tabular}{lrrrr}\\toprule\n"
        "Model & NLL & PPL & Acc & Time \\\\\\midrule Base & 3.1 & 22.0 & 70.1 & 1.0 \\\\\\bottomrule\\end{tabular}}"
        "\\caption{Wide summary.}\\label{tab:w}\\end{table*}\n"
        "\\begin{table}[t]\\resizebox{\\columnwidth}{!}{\\begin{tabular}{lrrr}\\toprule\n"
        "Model & NLL & PPL & Acc \\\\\\midrule Base & 3.1 & 22.0 & 70.1 \\\\\\bottomrule\\end{tabular}}"
        "\\caption{Compact summary.}\\label{tab:c}\\end{table}\\end{document}\n"
    )
    mild_p = tmp_path / "mild.tex"
    mild_p.write_text(mild_tex, encoding="utf-8")
    la_mild = [f for f in la.scan_tex_sources([mild_p], venue="acl") if f["kind"] == "SHRINK_RESIZEBOX"]
    pnc_mild = [w for w in pnc.check_narrative_texts([("mild.tex", mild_tex)])["warnings"] if w.startswith("TAB-RESIZEBOX-CRAM")]
    assert len(la_mild) == 2
    assert pnc_mild == [], f"Unexpected double-fire on non-severe resizebox: {pnc_mild}"

    # Negative: severe \columnwidth with >=6 columns triggers TAB-RESIZEBOX-CRAM with Appendix routing
    sev_tex = (
        "\\documentclass{article}\\begin{document}\\section{Experiments}\nSee Table~\\ref{tab:sev}.\n"
        "\\begin{table}[t]\\resizebox{\\columnwidth}{!}{\\begin{tabular}{lrrrrrr}\\toprule\n"
        "Model & NLL & PPL & Acc & F1 & AUC & Time \\\\\\midrule Base & 3.1 & 22.0 & 70.1 & 69.0 & 0.81 & 1.0 \\\\\\bottomrule\\end{tabular}}"
        "\\caption{Severe cram.}\\label{tab:sev}\\end{table}\\end{document}\n"
    )
    sev_p = tmp_path / "sev.tex"
    sev_p.write_text(sev_tex, encoding="utf-8")
    pnc_sev = [w for w in pnc.check_narrative_texts([("sev.tex", sev_tex)])["warnings"] if w.startswith("TAB-RESIZEBOX-CRAM")]
    assert len(pnc_sev) == 1 and "severe \\columnwidth >=6 cols" in pnc_sev[0] and "Appendix" in pnc_sev[0]
    assert any(f["kind"] == "SHRINK_RESIZEBOX" for f in la.scan_tex_sources([sev_p], venue="acl"))


def test_conflict3_three_tier_routing_and_rubric_precedence_contract() -> None:
    # 1. paper_narrative_checks warnings enforce mutually consistent 3-tier routing
    tab_and_prose = (
        "\\documentclass{article}\\begin{document}\\section{Experiments}\n"
        "Across all evaluated benchmarks and held-out dataset splits under matched compute schedules, our evaluation compares strong baselines across every regime. "
        "Repeating exact cells 18.2, 60.3, 67.0, and 48.0 alongside 1.1, 2.2, 3.3, 4.4, 5.5, 6.6, 7.7, and 8.8 clutters main prose instead of relying on exhibits.\n"
        "\\begin{table}[t]\\resizebox{\\columnwidth}{!}{\\begin{tabular}{lrrrrrr}\\toprule\n"
        "Model & NLL/PPL & F1/AUC & Acc & Time & Mem & Cost \\\\\\midrule\n"
        "Base & 18.2 / 60.3 & 67.0 / 48.0 & --- & --- & --- & --- \\\\\n"
        "Ours & 12.1 / 41.0 & 71.2 / 59.4 & 81.0 & 1.2 & 4.0 & 0.9 \\\\\n\\bottomrule\\end{tabular}}"
        "\\caption{Main results.}\\label{tab:t3}\\end{table} See Table~\\ref{tab:t3}.\\end{document}\n"
    )
    warns = pnc.check_narrative_texts([("main.tex", tab_and_prose)])["warnings"]
    by_code = {w.split(" ", 1)[0]: w for w in warns}
    for code in ("NARR-TABLE-RECITATION", "NARR-PROSE-NUM-STUFF", "TAB-RESIZEBOX-CRAM", "TAB-SLASH-CRAM", "TAB-SPARSE-VOID"):
        assert code in by_code, f"Missing {code} in {warns}"
        assert "Appendix" in by_code[code] and "Main Table" in by_code[code], by_code[code]

    # 2. review_rubric_lib embeds Deterministic-Scorecard Precedence & Non-Contradiction Contract in BOTH macro & closeread
    sample_summary = {"overall_status": "WARN", "table_exhibit_parity": {"warnings": 1, "codes": ["TAB-SLASH-CRAM"]}}
    for tier in ("method", "novelty", "exposition", "all"):
        no_sum = rrl.build_tier_prompt_tail(tier)
        with_sum = rrl.build_tier_prompt_tail(tier, audit_summary=sample_summary)
        for p in (no_sum, with_sum):
            assert "Deterministic-scorecard precedence & non-contradiction" in p
            assert "Main Prose owns causal claim + 1-2 load-bearing anchors" in p
            assert "Main Table owns clean primary comparison (<=1 metric/cell, no \\resizebox cramming)" in p
            assert "Appendix owns full grids, SD/min/CI chains, hardware specs, and secondary ablations" in p
            assert "NEVER contradict verified deterministic findings" in p
            assert "NEVER tell authors to stuff SD/min/CI chains" in p
            assert "whole-repo consistency" in p
        assert "DETERMINISTIC FULL-REPO AUDIT SUMMARY" not in no_sum
        assert "DETERMINISTIC FULL-REPO AUDIT SUMMARY" in with_sum and "TAB-SLASH-CRAM" in with_sum
        if tier in ("method", "novelty"):
            assert "close-read credibility" not in with_sum and "table recitation" not in with_sum.lower()

    cr_none = rrl.build_closeread_prompt("Experiments", "Body text.", "SECTIONS: 1. Experiments")
    cr_with = rrl.build_closeread_prompt("Experiments", "Body text.", "SECTIONS: 1. Experiments", audit_summary="overall=PASS errors=0 warnings=1")
    assert "DETERMINISTIC FULL-REPO AUDIT SUMMARY" not in cr_none
    assert "NEVER contradict verified deterministic findings" in cr_none
    assert "DETERMINISTIC FULL-REPO AUDIT SUMMARY" in cr_with and "overall=PASS errors=0 warnings=1" in cr_with
    assert "NEVER tell authors to stuff SD/min/CI chains" in cr_with

    # Negative/boundary: oversized audit_summary clips cleanly to <= 1,500 chars payload
    clipped = rrl.format_audit_summary_block("x" * 3000)
    assert len(clipped) < 1_650 and "…" in clipped
    assert rrl.format_audit_summary_block("") == "" and rrl.format_audit_summary_block(None) == ""


def test_conflict4_abstract_2col_ranges_dash_safety_and_plain_check_non_overlap() -> None:
    # 1. Clean 185w 4-beat 2-col ACL manuscript with ranges, compound proper names, URLs/verbatim dashes & honest Limitations
    abs_185 = " ".join(["We address long-horizon drift in recurrent layers by anchoring updates cleanly."] * 16)  # 176w
    clean_acl = (
        "\\documentclass{article}\\usepackage[review]{acl}\\begin{document}\n"
        f"\\begin{{abstract}}{abs_185} Accuracy rises by 6.7 points while memory drops 12x within bounded step lengths.\\end{{abstract}}\n"
        "\\section{Method}\nWe compare Gauss-Newton and Navier-Stokes updates across budgets 64--512, batch sizes 16--64, depths 4--16, "
        "seeds 1--5, and noise rates 10\\%--20\\% while scaling horizons 1k—8k without extra gating branches. "
        "Code references appear at \\url{https://example.com/a---b---c---d---e---f} and Section~\\ref{sec:a---b---c---d---e}.\\label{sec:a---b---c---d---e}\n"
        "\\begin{verbatim}\n--- --- --- --- --- ---\n\\end{verbatim}\n"
        "\\section{Experiments}\nAcross baselines, accuracy spans 18.2--60.3 on split one and improves to 48.0–67.0 on split two (Table~\\ref{tab:m}).\n"
        "\\begin{table}[t]\\begin{tabular}{lrr}\\toprule Model & SplitA & SplitB \\\\\\midrule Base & 18.2 & 48.0 \\\\ Strong & 60.3 & 67.0 \\\\\\bottomrule\\end{tabular}"
        "\\caption{Primary comparison on SplitA and SplitB.}\\label{tab:m}\\end{table}\n"
        "\\section*{Limitations}\nOur bound degrades under severe out-of-distribution shifts and assumes bounded input norm across every step.\n"
        "\\end{document}\n"
    )
    r_ok = pnc.check_narrative_texts([("main.tex", clean_acl)])
    assert r_ok["errors"] == [], r_ok["errors"]
    assert not any(
        w.startswith(("NARR-ABS-2COL-LONG", "NARR-ABSTRACT-OVERLONG", "NARR-AI-SLOP-RHYTHM", "NARR-PROSE-NUM-STUFF", "NARR-TABLE-RECITATION"))
        for w in r_ok["warnings"]
    ), r_ok["warnings"]

    # plain_check --mode prose agrees cleanly (0 blockers, 0 warnings, completely disjoint codes)
    pc_ok = pc.check_prose(clean_acl, venue="acl")
    assert pc_ok["audit_counts"]["blocker"] == 0 and pc_ok["audit_counts"]["warn"] == 0, pc_ok["findings"]

    # Negative mutations: >200w 2-col abstract, genuine 4-decimal recitation, and real em-dash spam STILL fire
    abs_215 = " ".join(["simple"] * 215)
    bad_2col = f"\\documentclass{{article}}\\usepackage[review]{{acl}}\\begin{{document}}\\begin{{abstract}}{abs_215}.\\end{{abstract}}\\end{{document}}"
    r_2col = pnc.check_narrative_texts([("main.tex", bad_2col)])
    assert any(w.startswith("NARR-ABS-2COL-LONG") and "4-beat" in w for w in r_2col["warnings"])
    assert not any(w.startswith("NARR-ABSTRACT-OVERLONG") for w in r_2col["warnings"])

    bad_recite = (
        "\\section{Experiments}\nAcross all evaluated benchmarks and held-out splits under matched training budgets, our comparison evaluates baselines cleanly. "
        "Verbatim table cells are 18.2, 60.3, 67.0, and 48.0 in a single sentence across all tested evaluation runs.\n"
        "\\begin{table}\\begin{tabular}{lrrrr}M & 18.2 & 60.3 & 67.0 & 48.0 \\\\\\end{tabular}\\end{table}"
    )
    assert any(w.startswith("NARR-TABLE-RECITATION") for w in pnc.check_narrative_texts([("exp.tex", bad_recite)])["warnings"])

    bad_em = "\\section{Method}\nOur approach---fast---clean---bounded---stable---simple---improves convergence across tasks.\n"
    assert any(w.startswith("NARR-AI-SLOP-RHYTHM") for w in pnc.check_narrative_texts([("em.tex", bad_em)])["warnings"])


def test_conflict5_slash_commands_whole_repo_scope_snapshot_lock_and_budgets() -> None:
    assert rds_commands.validate_commands(ROOT) == []
    cmd_paths = [ROOT / "commands" / f"{n}.md" for n in ("unslop", "abstract", "aicheck", "closeread")]
    assert tdh.check_cli_invocations(ROOT, cmd_paths) == []

    for cname, crlf_cap in (("unslop", 1_700), ("abstract", 1_700), ("closeread", 1_700), ("aicheck", 1_750)):
        p = ROOT / "commands" / f"{cname}.md"
        raw_b = p.read_bytes()
        lf = raw_b.decode("utf-8").replace("\r\n", "\n")
        crlf = lf.replace("\n", "\r\n")
        assert len(lf.splitlines()) <= 28, cname
        assert len(raw_b) <= crlf_cap and len(crlf.encode("utf-8")) <= crlf_cap, (cname, len(crlf.encode("utf-8")))
        assert len(crlf.encode("utf-8")) <= 1_800, cname

    # Whole-repo scope in /aicheck & /closeread
    ac_txt = (ROOT / "commands" / "aicheck.md").read_text(encoding="utf-8")
    cr_txt = (ROOT / "commands" / "closeread.md").read_text(encoding="utf-8")
    assert "rds paper-audit <paper_dir>" in ac_txt and "entire paper repo" in ac_txt and "never single-file tunnel vision" in ac_txt
    assert "rds paper-audit <paper_dir>" in cr_txt and "full-repo manifest" in cr_txt and "never single-file tunnel vision" in cr_txt

    # Anti-regression snapshot bracketing in /unslop & /abstract
    for cname in ("unslop", "abstract"):
        txt = (ROOT / "commands" / f"{cname}.md").read_text(encoding="utf-8")
        assert "rds paper-audit <paper_dir> --snapshot <tmp.json>" in txt, cname
        assert "rds paper-audit <paper_dir> --diff-baseline <tmp.json>" in txt, cname

    # LOC caps, routes, and zero private leaks across ALL 8 owned files
    assert tdh.check_skill_total_loc_budget(ROOT) == []
    assert check_routes.main(["--repo-only"]) == 0
    owned = [
        ROOT / "skills" / "paper-write" / "scripts" / "paper_narrative_checks.py",
        ROOT / "skills" / "paper-write" / "scripts" / "review_rubric_lib.py",
        ROOT / "skills" / "latex-typeset" / "scripts" / "layout_audit.py",
        *cmd_paths,
        Path(__file__).resolve(),
    ]
    for p in owned:
        txt = p.read_text(encoding="utf-8")
        assert not trc.LOCAL_PATH_RE.search(txt), f"{p.name} leaks local path"
        low = txt.lower()
        for tok in set(trc.TOKEN_RE.findall(low)) | set(re.findall(r"[a-z0-9]+", low)):
            dig = trc._sha24(tok)
            assert dig not in trc.FORBIDDEN_TOKEN_SHA24, f"{p.name} leaks private token sha24={dig}"
        for run in trc.CJK_RUN_RE.findall(txt):
            for i in range(len(run) - 1):
                dig = trc._sha24(run[i : i + 2])
                assert dig not in trc.FORBIDDEN_TOKEN_SHA24, f"{p.name} leaks private CJK token sha24={dig}"
