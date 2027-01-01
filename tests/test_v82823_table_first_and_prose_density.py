"""Tests for v8.28.23: destination routing end-to-end & advisory NARR-TABLE-RECITATION / NARR-PROSE-NUM-STUFF gates."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
PW_SCRIPTS = ROOT / "skills" / "paper-write" / "scripts"
TESTS_DIR = ROOT / "tests"
for _p in (str(PW_SCRIPTS), str(TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from rds.doc import audit_narrative as pnc  # noqa: E402
from rds.doc import review_rubrics as rrl  # noqa: E402
from rds.doc import review_triage as rtl  # noqa: E402
import test_doc_hygiene  # noqa: E402


def test_destination_routing_preserved_normalized_and_surfaced_in_compact(tmp_path: Path) -> None:
    for tier in ("method", "novelty", "exposition", "all"):
        tail = rrl.build_tier_prompt_tail(tier)
        assert "table|appendix" in tail
        if tier in ("exposition", "all"):
            assert "table recitation" in tail.lower()
        else:
            assert "table recitation" not in tail.lower()

    raw = {
        "score_6": 4.3,
        "confidence": 4,
        "subscores": {"method": 4.5, "novelty": 4.4, "exposition": 4.0},
        "summary": "Move 4-run SD/min grid into Table 4.",
        "blockers": [
            {
                "severity": "major",
                "kind": "evidence",
                "destination": "Tables",
                "location": "Section 4.2",
                "search_quote": "Frozen-KV averages +0.1 pp",
                "threatens": "Multi-seed robustness",
                "cheapest_fix": "reaggregate",
                "issue": "Add 4-run mean, SD, and worst-run floor to Table 4",
                "fix": "Append summary rows to Table 4 instead of prose",
            },
            {
                "severity": "minor",
                "kind": "presentation",
                "destination": "in-place",
                "location": "Section 4.3",
                "issue": "Cut verbatim Table 5 recitation in prose",
                "fix": "State only the 137x KV reduction anchor",
            },
            {
                "severity": "minor",
                "kind": "presentation",
                "destination": ["hostile_list"],
                "location": "Section 4.3",
                "issue": "Malformed destination must normalize safely to blank",
                "fix": "Ignore safely",
            },
            {
                "severity": "minor",
                "kind": "presentation",
                "destination": "unknown_bucket",
                "location": "Section 4.3",
                "issue": "Unknown destination must normalize to blank",
                "fix": "Ignore safely",
            },
        ],
    }
    norm = rtl.normalize_review(raw, "strict", enforce_threatens=True)
    assert norm is not None
    assert [b["destination"] for b in norm["blockers"]] == ["table", "in_place", "", ""]

    norm["ok"] = True
    triage = rtl.build_triage([norm], cur_score=4.3, tier="all")
    assert triage["evidence_blockers"][0]["destination"] == "table"
    assert triage["prose_blockers"][0]["destination"] == "in_place"

    digest = rrl.format_review_compact(
        {"ok": True, "mode": "review", "tier": "all", "review_round": 1, "consensus_score_6": 4.3, "scoreboard": triage["scoreboard"], "triage": triage},
        out_dir=tmp_path / "out",
    )
    assert len(digest.splitlines()) <= 20
    assert "[major/evidence -> table]" in digest
    assert "[minor/presentation -> in_place]" in digest
    assert "[minor/presentation -> ]" not in digest

    # Direct raw payload to format_review_compact enforces the SAME destination enum (rejects unknown_bucket & non-strings)
    raw_compact = rrl.format_review_compact(
        {
            "ok": True,
            "mode": "review",
            "blockers": [
                {"severity": "major", "kind": "evidence", "destination": "unknown_bucket", "location": "Sec 4", "issue": "Unknown string"},
                {"severity": "major", "kind": "evidence", "destination": {"bad": 1}, "location": "Sec 4", "issue": "Hostile dict"},
                {"severity": "minor", "kind": "presentation", "destination": "Tables", "location": "Sec 4", "issue": "Alias normalized"},
            ],
        },
        out_dir=tmp_path / "h_out",
    )
    assert "unknown_bucket" not in raw_compact
    assert "[minor/presentation -> table]" in raw_compact
    assert "[major/evidence] Sec 4: Unknown string" in raw_compact
    assert len(raw_compact.splitlines()) <= 20


def test_table_recitation_prose_density_edge_cases_and_budgets() -> None:
    app_tex = (
        r"\begin{table}\begin{tabular}{lrrrr}"
        r"Model & D4 & SD & Min & S4 \\ "
        r"Frozen & 18.2 & 3.8 & 12.9 & 5.9 \\ "
        r"Full & 60.3 & 10.1 & 48.0 & 51.6 \\ "
        r"Ours & 67.0 & 5.9 & 63.3 & 50.8 \\ "
        r"Delta & $-$1.23 & $-$2.34 & $-$3.45 & $-$4.56 \\ "
        r"\end{tabular}\end{table}"
    )

    # 1. Exact sentence-final decimal ("...and 48.0.") + "87.5 in the final evaluation" (NOT eaten by `in` unit)
    boundary_recite = (
        r"\section{Experiments} "
        r"Across held-out seeds our evaluation compares four models against strong baselines across all regimes. "
        r"The table values are 18.2, 60.3, 67.0, and 48.0. "
        r"Further analysis confirms the primary trend across every tested task and dataset split cleanly."
    )
    res_end = pnc.check_narrative_texts([("sections/experiments.tex", boundary_recite), ("appendices/tables.tex", app_tex)])
    assert res_end["errors"] == []
    assert any(w.startswith("NARR-TABLE-RECITATION") and "48.0" in w for w in res_end["warnings"]), res_end["warnings"]

    # 1b. "in" preposition after number must NOT be stripped as TeX inch unit (exact 12-number sentence still fires!)
    in_prep = (
        r"\section{Experiments} "
        r"Across repeated benchmark evaluations comparing all baselines on held-out test sets, "
        r"accuracy reached 87.5 in the first split, 88.1 in the second split, 89.2 in the third split, "
        r"90.3 in the fourth split, 91.4 in the fifth split, 92.5 in the sixth split, "
        r"93.6 in the seventh split, 94.7 in the eighth split, 95.8 in the ninth split, "
        r"96.9 in the tenth split, 97.1 in the eleventh split, and 98.2 in the final split."
    )
    res_in = pnc.check_narrative_texts([("sections/experiments.tex", in_prep)])
    assert any(w.startswith("NARR-PROSE-NUM-STUFF") and "12 numbers" in w for w in res_in["warnings"]), res_in["warnings"]

    # 2. Signed decimals: opposite-sign (+1.23, +2.34, +3.45, +4.56) must NOT match table's negative (-1.23..-4.56)
    opp_sign = (
        r"\section{Experiments} "
        r"Our diagnostic probe measures positive shifts of +1.23, +2.34, +3.45, and +4.56 across the four synthetic controls, "
        r"confirming opposite directionality from the negative degradation regime reported in the appendix table."
    )
    res_sign = pnc.check_narrative_texts([("sections/experiments.tex", opp_sign), ("appendices/tables.tex", app_tex)])
    assert not any(w.startswith("NARR-TABLE-RECITATION") for w in res_sign["warnings"]), res_sign["warnings"]

    # Same negative sign DOES match verbatim table recitation
    same_sign = (
        r"\section{Experiments} "
        r"Our diagnostic probe repeats the exact table shifts of $-$1.23, $-$2.34, $-$3.45, and $-$4.56 across the four controls, "
        r"copying every cell directly out of the appendix table into running text."
    )
    res_same = pnc.check_narrative_texts([("sections/experiments.tex", same_sign), ("appendices/tables.tex", app_tex)])
    assert any(w.startswith("NARR-TABLE-RECITATION") and "-4.56" in w for w in res_same["warnings"]), res_same["warnings"]

    # 2b. Spaced ASCII minus in math mode ($- 18.2$, $\Delta = - 18.2$, $\Delta \le - 18.2$) must NOT match positive table values
    spaced_neg = (
        r"\section{Experiments} "
        r"Across four adversarial perturbations evaluated on our held-out validation splits, the measured loss changes satisfy $\Delta \le - 18.2$, $\Delta \le - 60.3$, $\Delta = - 67.0$, and $- 48.0$ relative to the frozen reference baseline, "
        r"demonstrating negative directional drift opposite to the positive accuracy figures reported in the appendix table across all tested settings."
    )
    res_sneg = pnc.check_narrative_texts([("sections/experiments.tex", spaced_neg), ("appendices/tables.tex", app_tex)])
    assert not any(w.startswith("NARR-TABLE-RECITATION") for w in res_sneg["warnings"]), res_sneg["warnings"]

    # 2c. Table & prose scientific notation incl. tight \pm ($\pm1.8\times 10^{-3}$) must NOT leak mantissas
    sci_tab = (
        r"\begin{table}\begin{tabular}{lrrrr}"
        r"Budget & $1.8\cdot 10^{16}$ & $5.4\,\times 10^{16}$ & $1.6\times 10^{17}$ & $4.8\times 10^{17}$ \\ "
        r"Plain & 1.8 & 5.4 & 1.6 & 4.8 \\ "
        r"\end{tabular}\end{table}"
    )
    pm_sci_prose = (
        r"\section{Experiments} "
        r"Across four independent uncertainty probes evaluated on held-out decoding batches, perturbation bounds stayed within $\pm1.8\times 10^{-3}$, $\pm5.4\times 10^{-3}$, $\pm1.6\times 10^{-3}$, and $\pm4.8\times 10^{-3}$ across small evaluation runs, "
        r"which are milliscale bounds rather than the plain order-one table numbers reported elsewhere."
    )
    res_pmsci = pnc.check_narrative_texts([("sections/experiments.tex", pm_sci_prose), ("appendices/sci.tex", sci_tab)])
    assert not any(w.startswith("NARR-TABLE-RECITATION") for w in res_pmsci["warnings"]), res_pmsci["warnings"]
    sci_only_tab = (
        r"\begin{table}\begin{tabular}{lrrrr}"
        r"Budget & $1.8\cdot 10^{16}$ & $5.4\,\times 10^{16}$ & $1.6\times 10^{17}$ & $4.8\times 10^{17}$ \\ "
        r"\end{tabular}\end{table}"
    )
    plain_mantissas = (
        r"\section{Experiments} "
        r"Across four independent latency probes measured in milliseconds on held-out decoding batches, memory overhead stayed at 1.8, 5.4, 1.6, and 4.8 across small evaluation runs, "
        r"which represent unrelated timing quantities rather than pretraining compute budgets reported in the appendix table."
    )
    res_scitab = pnc.check_narrative_texts([("sections/experiments.tex", plain_mantissas), ("appendices/sci.tex", sci_only_tab)])
    assert not any(w.startswith("NARR-TABLE-RECITATION") for w in res_scitab["warnings"]), res_scitab["warnings"]

    # 2d. Thousands-grouped table decimals + compact math list ($18.2,60.3,67.0,48.0$) + tight \pm ($18.2\pm3.8$)
    commas_tab = (
        r"\begin{table}\begin{tabular}{lrrrr}"
        r"Count & 1,234.56 & 2,345.67 & 3,456.78 & 4,567.89 \\ "
        r"Spread & $18.2\pm3.8$ & $12.9\pm5.9$ & --- & --- \\ "
        r"\end{tabular}\end{table}"
    )
    false_tails = (
        r"\section{Experiments} "
        r"Independent timing checks across four separate hardware evaluation setups yielded 234.56, 345.67, 456.78, and 567.89 milliseconds respectively on our benchmark suite, "
        r"which are order-of-magnitude distinct from the thousand-scale token counts reported in the appendix table across seeds."
    )
    res_tails = pnc.check_narrative_texts([("sections/experiments.tex", false_tails), ("appendices/commas.tex", commas_tab)])
    assert not any(w.startswith("NARR-TABLE-RECITATION") for w in res_tails["warnings"]), res_tails["warnings"]
    true_uncomma = (
        r"\section{Experiments} "
        r"Across all evaluated checkpoints, repeating every appendix table cell verbatim without comma separators gives 1234.56, 2345.67, 3456.78, and 4567.89 in a single prose sentence, "
        r"which directly duplicates the thousand-scale counts already presented cleanly in the appendix table."
    )
    res_uncomma = pnc.check_narrative_texts([("sections/experiments.tex", true_uncomma), ("appendices/commas.tex", commas_tab)])
    assert any(w.startswith("NARR-TABLE-RECITATION") and "4567.89" in w for w in res_uncomma["warnings"]), res_uncomma["warnings"]

    compact_math_list = (
        r"\section{Experiments} "
        r"Across all evaluated checkpoints on held-out sequences, repeating the compact table scores $18.2,60.3,67.0,48.0$ in running prose directly copies four table cells "
        r"instead of letting the main table carry exact per-model accuracy values."
    )
    res_cml = pnc.check_narrative_texts([("sections/experiments.tex", compact_math_list), ("appendices/tables.tex", app_tex)])
    assert any(w.startswith("NARR-TABLE-RECITATION") and "67.0" in w and "48.0" in w for w in res_cml["warnings"]), res_cml["warnings"]
    pm_only_prose = (
        r"\section{Experiments} "
        r"Across our held-out benchmarks on all evaluated seeds, the model duplicates tight spread entries 18.2, 3.8, 12.9, and 5.9 directly from the table, "
        r"which should remain inside the table rather than being read back cell by cell."
    )
    res_pm = pnc.check_narrative_texts([("sections/experiments.tex", pm_only_prose), ("appendices/commas.tex", commas_tab)])
    assert any(w.startswith("NARR-TABLE-RECITATION") and "3.8" in w and "5.9" in w for w in res_pm["warnings"]), res_pm["warnings"]

    # 3. Scientific notation ($1.8\cdot 10^{16}$, $5.4\,\times 10^{16}$..) counts as 1 number each (6 values -> 0 FP!)
    sci_prose = (
        r"\section{Experiments} "
        r"We scale pretraining compute across six Iso-FLOP budgets of $1.8\cdot 10^{16}$, $5.4\,\times 10^{16}$, "
        r"$1.6\times 10^{17}$, $4.8\cdot 10^{17}$, $1.4\,\times 10^{18}$, and $4.2\times 10^{18}$ FLOPs while holding architecture depth fixed across every seed. "
        r"All curves follow a smooth power law with constant memory overhead and clear convergence."
    )
    res_sci = pnc.check_narrative_texts([("sections/experiments.tex", sci_prose)])
    assert not any(w.startswith("NARR-PROSE-NUM-STUFF") for w in res_sci["warnings"]), res_sci["warnings"]

    # 4. Non-vacuous Appendix exemption: EXACT SAME >=40-word dense payload fires in main body, exempt in appendix path AND via \appendix \input{sections/repro}
    dense_payload = (
        r"\section{Hyperparameters} "
        r"Across all training sweeps and reproducibility runs we evaluate exact table configurations spanning "
        r"18.2, 60.3, 67.0, 48.0, 63.3, 51.6, 12.9, 1.5, 2.5, 3.5, 4.5, 5.5, 6.5, and 7.5 across matched schedules "
        r"to document every hyperparameter sensitivity curve cleanly for readers reproducing the full benchmark suite."
    )
    res_as_main = pnc.check_narrative_texts([("sections/repro.tex", dense_payload), ("appendices/tables.tex", app_tex)])
    assert any(w.startswith("NARR-TABLE-RECITATION") for w in res_as_main["warnings"])
    assert any(w.startswith("NARR-PROSE-NUM-STUFF") for w in res_as_main["warnings"])

    res_as_app_path = pnc.check_narrative_texts([("appendices/repro.tex", dense_payload), ("appendices/tables.tex", app_tex)])
    assert not any(w.startswith(("NARR-TABLE-RECITATION", "NARR-PROSE-NUM-STUFF")) for w in res_as_app_path["warnings"])

    main_with_app_input = "\\begin{document}\n\\section{Intro} Clean intro text.\n\\appendix\n\\input {sections/supplement}\n\\end{document}\n"
    supp_nested = "\\input{sections/repro}\n\\input{sections/supplement}\n"  # nested + cycle guard
    res_cross_app = pnc.check_narrative_texts([
        ("main.tex", main_with_app_input),
        ("sections/supplement.tex", supp_nested),
        ("sections/repro.tex", dense_payload),
        ("appendices/tables.tex", app_tex),
    ])
    assert not any(w.startswith(("NARR-TABLE-RECITATION", "NARR-PROSE-NUM-STUFF")) for w in res_cross_app["warnings"])

    # 4b. Root-first LaTeX resolution: supplement under sections/ calling \input{results} resolves root `results.tex`, NEVER main `sections/results.tex`!
    main_collision = "\\begin{document}\n\\input{sections/results}\n\\appendix\n\\input{sections/supplement}\n\\end{document}\n"
    res_coll = pnc.check_narrative_texts([
        ("main.tex", main_collision),
        ("sections/results.tex", dense_payload),
        ("sections/supplement.tex", "\\input{results}\n"),
        ("results.tex", dense_payload),
        ("appendices/tables.tex", app_tex),
    ])
    assert any(w.startswith("NARR-TABLE-RECITATION") and "sections/results.tex" in w for w in res_coll["warnings"]), res_coll["warnings"]
    assert any(w.startswith("NARR-PROSE-NUM-STUFF") and "sections/results.tex" in w for w in res_coll["warnings"]), res_coll["warnings"]
    assert not any(" results.tex:" in w for w in res_coll["warnings"])

    # 4c. Stateful \appendix propagation across sibling \input files: endmain ends with \appendix -> sibling repro is exempt!
    main_sibling_app = "\\begin{document}\n\\input{sections/endmain}\n\\input{sections/repro}\n\\end{document}\n"
    res_sib = pnc.check_narrative_texts([
        ("main.tex", main_sibling_app),
        ("sections/endmain.tex", "\\section{Conclusion} Clean conclusion text.\n\\appendix\n"),
        ("sections/repro.tex", dense_payload),
        ("appendices/tables.tex", app_tex),
    ])
    assert not any(w.startswith(("NARR-TABLE-RECITATION", "NARR-PROSE-NUM-STUFF")) for w in res_sib["warnings"]), res_sib["warnings"]

    # 4d. Unexecuted preamble macro `\newcommand{\startappendices}{\appendix}` must NOT exempt main body!
    main_macro_app = "\\newcommand{\\startappendices}{\\appendix}\n\\begin{document}\n\\input{sections/results}\n\\end{document}\n"
    res_mapp = pnc.check_narrative_texts([("main.tex", main_macro_app), ("sections/results.tex", dense_payload), ("appendices/tables.tex", app_tex)])
    assert any(w.startswith("NARR-TABLE-RECITATION") and "sections/results.tex" in w for w in res_mapp["warnings"]), res_mapp["warnings"]

    # 4e. Heuristic filename `sections/app_overview.tex` must NOT leak appendix state to following sibling `sections/results.tex`!
    main_heur_leak = "\\begin{document}\n\\input{sections/app_overview}\n\\input{sections/results}\n\\end{document}\n"
    res_hleak = pnc.check_narrative_texts([
        ("main.tex", main_heur_leak),
        ("sections/app_overview.tex", "\\section{Application Overview} Brief application overview.\n"),
        ("sections/results.tex", dense_payload),
        ("appendices/tables.tex", app_tex),
    ])
    assert any(w.startswith("NARR-TABLE-RECITATION") and "sections/results.tex" in w for w in res_hleak["warnings"]), res_hleak["warnings"]

    # 4f. Scoped `\begin{appendices}...\end{appendices}` restores main-body state after `\end{appendices}`!
    main_scoped_app = "\\begin{document}\n\\begin{appendices}\n\\input{sections/repro}\n\\end{appendices}\n\\input{sections/discussion}\n\\end{document}\n"
    res_scoped = pnc.check_narrative_texts([
        ("main.tex", main_scoped_app),
        ("sections/repro.tex", dense_payload),
        ("sections/discussion.tex", dense_payload),
        ("appendices/tables.tex", app_tex),
    ])
    assert any(w.startswith("NARR-TABLE-RECITATION") and "sections/discussion.tex" in w for w in res_scoped["warnings"]), res_scoped["warnings"]
    assert not any("sections/repro.tex" in w for w in res_scoped["warnings"]), res_scoped["warnings"]

    # 4g. Multiline \newcommand{\supplement}{\n \appendix\n \input{supp}\n}, verbatim \appendix, shared appendix-then-main file, child \appendix->inline cut, and $L=18.2$ decimals
    main_ml = (
        "\\begin{document}\n"
        "\\newcommand{\\supplement}{%\n  \\appendix\n  \\input{supp}\n}\n"
        "\\begin{verbatim}\n\\appendix\n\\input{supp}\n\\end{verbatim}\n"
        "\\begin{appendices}\n\\input{shared}\n\\end{appendices}\n"
        "\\input{shared}\n\\input{results}\n\\end{document}\n"
    )
    res_ml = pnc.check_narrative_texts([
        ("main.tex", main_ml),
        ("shared.tex", dense_payload),
        ("results.tex", dense_payload),
        ("appendices/tables.tex", app_tex),
    ])
    assert any(w.startswith("NARR-TABLE-RECITATION") and "results.tex" in w for w in res_ml["warnings"]), res_ml["warnings"]
    assert any(w.startswith("NARR-TABLE-RECITATION") and "shared.tex" in w for w in res_ml["warnings"]), res_ml["warnings"]

    # Child file executes \appendix -> inline appendix prose right after \input{switch} in main.tex is exempt
    main_inline_cut = "\\begin{document}\n\\section{Intro} Clean introduction text.\n\\input{switch}\n" + dense_payload + "\n\\end{document}\n"
    res_icut = pnc.check_narrative_texts([("main.tex", main_inline_cut), ("switch.tex", "\\appendix\n"), ("appendices/tables.tex", app_tex)])
    assert not any(w.startswith(("NARR-TABLE-RECITATION", "NARR-PROSE-NUM-STUFF")) for w in res_icut["warnings"]), res_icut["warnings"]

    # $L=18.2$ decimal values must NOT be truncated to `.2` by integer benign-ID filter!
    l_dec_prose = (
        r"\section{Experiments} "
        r"Across all evaluated benchmarks on held-out sequences, the measured losses were $L=18.2$, $L=60.3$, $L=67.0$, and $L=48.0$, "
        r"which repeat four exact values already shown cleanly in the appendix table."
    )
    res_ldec = pnc.check_narrative_texts([("sections/experiments.tex", l_dec_prose), ("appendices/tables.tex", app_tex)])
    assert any(w.startswith("NARR-TABLE-RECITATION") and "18.2" in w and "48.0" in w for w in res_ldec["warnings"]), res_ldec["warnings"]

    # 4h. Auto-generated table-rows file `\input{tables/main_rows}` inside `\begin{tabular}` is skipped (0 FP), while normal prose after `\end{table}` is still checked!
    main_tab_input = (
        "\\begin{document}\n\\begin{table}\\begin{tabular}{lrrrr}\n\\input{tables/main_rows}\n\\end{tabular}\\end{table}\n"
        "\\input{sections/results}\n\\end{document}\n"
    )
    tab_rows_tex = "\n".join(f"Baseline Model {i} & 18.{i} & 60.{i} & 67.{i} & 48.{i} \\\\" for i in range(1, 11))
    res_trows = pnc.check_narrative_texts([
        ("main.tex", main_tab_input),
        ("tables/main_rows.tex", tab_rows_tex),
        ("sections/results.tex", dense_payload),
        ("appendices/tables.tex", app_tex),
    ])
    assert not any("tables/main_rows.tex" in w for w in res_trows["warnings"]), res_trows["warnings"]
    assert any(w.startswith("NARR-PROSE-NUM-STUFF") and "sections/results.tex" in w for w in res_trows["warnings"]), res_trows["warnings"]

    # 5. Positive controls: Chinese prose & LaTeX preamble/macros never false-fire
    zh_prose = (
        "在多组受控实验与跨骨干验证中，我们观察到残差锚定能够消除深层迭代过程中的尺度漂移，并且在不增加额外门控分支的前提下保持恒定显存开销。"
        "表 1 给出了三种子均值与最差运行结果，正文仅聚焦核心对比：我们的方法在长程外推上较冻结缓存提升 34.1 个百分点，同时将深层显存降低 137 倍。"
    )
    res_zh = pnc.check_narrative_texts([("sections/experiments.tex", zh_prose)])
    assert not any(w.startswith(("NARR-TABLE-RECITATION", "NARR-PROSE-NUM-STUFF")) for w in res_zh["warnings"])

    macros_tex = "\n".join([r"\definecolor{c1}{RGB}{12, 34, 56}", r"\newcommand{\vecA}{1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13}", r"\def\myconst{18.2 60.3 67.0 48.0}"] * 5)
    res_mac = pnc.check_narrative_texts([("math_commands.tex", macros_tex), ("main.tex", macros_tex + "\n\\begin{document}\n\\input{sections/experiments}\n\\end{document}\n"), ("appendices/tables.tex", app_tex)])
    assert not any(w.startswith(("NARR-TABLE-RECITATION", "NARR-PROSE-NUM-STUFF")) for w in res_mac["warnings"])

    # 6. Hard budgets: writing-craft <= 4,608B AND 4-skill aggregate LOC <= 12,500 (paper-write <= 7,800)
    wc_raw = (ROOT / "skills" / "paper-write" / "references" / "writing-craft.md").read_bytes()
    assert len(wc_raw) <= 4_608, f"writing-craft.md exceeded 4,608B: {len(wc_raw)}B"
    assert "Table-first remediation" in wc_raw.decode("utf-8")
    assert test_doc_hygiene.check_skill_total_loc_budget(ROOT) == []
