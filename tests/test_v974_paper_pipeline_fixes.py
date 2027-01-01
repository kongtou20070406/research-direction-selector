"""Regression tests for v9.7.4 paper, figure, and LaTeX pipeline fixes (dual positive + negative coverage)."""

from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPTS = REPO / "scripts"
PW_SCRIPTS = REPO / "skills" / "paper-write" / "scripts"
FC_SCRIPTS = REPO / "skills" / "paper-figure-craft" / "scripts"
LT_SCRIPTS = REPO / "skills" / "latex-typeset" / "scripts"
for _p in (SCRIPTS, PW_SCRIPTS, FC_SCRIPTS, LT_SCRIPTS):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from rds.doc import fig_audit as audit_figure_taste  # noqa: E402
from rds.doc import fig_render as compose_hybrid_figure  # noqa: E402
from rds.doc import tex_parse as latex_text  # noqa: E402
from rds.doc import layout as layout_audit  # noqa: E402
from rds.doc import audit_claims as manuscript_formal  # noqa: E402
from rds.doc import gate as paper_gate  # noqa: E402
from rds.doc import audit_narrative as paper_narrative_checks  # noqa: E402
from rds.doc import pdf_visual as pdf_visual_readability  # noqa: E402
from rds.doc import audit_behavior as polish_diff  # noqa: E402
from rds.doc import audit_prose as process_leak  # noqa: E402
from rds.doc import ledger as rds_issue_ledger  # noqa: E402
from rds.doc import ledger as rds_issue_reconcile  # noqa: E402
from rds.doc import tex_parse as rds_latex_lib  # noqa: E402
from rds.doc import review_advisor as rds_paper_advisor  # noqa: E402
from rds.doc import audit_behavior as rds_paper_behavior  # noqa: E402
from rds.doc import ledger as rds_paper_claims  # noqa: E402
from rds.doc import audit_prefix as rds_paper_front_read  # noqa: E402
from rds.doc import review_readers as rds_paper_reader  # noqa: E402
from rds.doc import revision_pdf as rds_revision_pdf  # noqa: E402
from rds.doc import review_panel as rds_stanford_review  # noqa: E402
from rds.doc import review_core as review_bundle_lib  # noqa: E402
from rds.doc import review_panel as review_panel  # noqa: E402
from rds.doc import bib as verify_bib  # noqa: E402


# 1. rds_paper_reader: pages/pages/ double-prefix + zero-lookahead + Implicit Clocks removal
def test_reader_sandbox_pages_no_double_prefix_and_zero_lookahead(tmp_path: Path) -> None:
    base = tmp_path / "base"
    (base / "pages").mkdir(parents=True)
    (base / "paper.tex").write_text("full", encoding="utf-8")
    for i in (1, 2, 3, 4):
        (base / "pages" / f"page_{i:02d}.png").write_bytes(b"PNG")

    # Positive: prefixed input `pages/page_XX.png` from prepare_blank_bundle
    s1 = tmp_path / "s1"
    kept1 = rds_paper_reader._stage_reader_sandbox(
        s1, base, paper_text="front", max_pages=2, all_pages=[f"pages/page_{i:02d}.png" for i in (1, 2, 3, 4)]
    )
    assert kept1 == ["pages/page_01.png", "pages/page_02.png"]
    assert sorted(p.name for p in (s1 / "pages").glob("*.png")) == ["page_01.png", "page_02.png"]

    # Negative / parity: bare filenames `page_XX.png`
    s2 = tmp_path / "s2"
    kept2 = rds_paper_reader._stage_reader_sandbox(
        s2, base, paper_text="front", max_pages=2, all_pages=[f"page_{i:02d}.png" for i in (1, 2, 3, 4)]
    )
    assert kept2 == ["pages/page_01.png", "pages/page_02.png"]
    assert sorted(p.name for p in (s2 / "pages").glob("*.png")) == ["page_01.png", "page_02.png"]


def test_single_paper_leak_implicit_clocks_removed() -> None:
    intro = "\\section{Introduction}\n" + ("Word " * 120)
    txt = f"{intro}\n\\section{{Implicit Clocks}}\nKeep this text.\n\\section{{Method}}\nMethod body."
    front_r = rds_paper_reader.slice_front_door(txt)
    assert "Keep this text." in front_r
    assert "Method body." not in front_r
    assert rds_paper_front_read._BODY_STOP_RE.search(r"\section{Implicit Clocks}") is None
    assert rds_paper_front_read._BODY_STOP_RE.search(r"\section{Method}") is not None
    txt_abs = (
        "\\begin{abstract}\n" + ("Core problem background and key intuition. " * 10) + "\n\\end{abstract}\n"
        "\\section{Implicit Clocks}\nKeep this text.\n\\section{Method}\nMethod body."
    )
    front_o = rds_paper_front_read.slice_front_only(txt_abs)
    assert "Keep this text." in front_o
    assert "Method body." not in front_o


# 2. review_panel freeze_allowed vs claim_audit/f_blk + rds_stanford_review ok=False
def test_review_panel_freeze_gating_and_stanford_outlook(tmp_path: Path) -> None:
    pdir = tmp_path / "paper_freeze"
    pdir.mkdir()
    (pdir / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\n\\title{Sparse Routing}\n"
        "\\begin{abstract}We cut memory by 2x.\\end{abstract}\n"
        "\\section{Introduction}\n" + ("Clear motivation and mechanism details. " * 20) + "\n"
        "\\section{Method}\n" + ("Algorithmic formulation and complexity proof. " * 20) + "\n"
        "\\section{Experiments}\nTable 1 shows 2x memory reduction.\n\\end{document}\n",
        encoding="utf-8",
    )

    def _make_review(claim_verdict: str | None = None) -> dict:
        d = {
            "score_6": 5.5,
            "ai_slop_risk": "low",
            "subscores": {"method": 5.5, "novelty": 5.5, "exposition": 5.5, "question_tension": 5.5, "evidence_validity": 5.5},
            "summary": "Strong, clean empirical and theoretical contribution.",
            "strengths": ["Clear mechanism", "Solid experiments"],
            "weaknesses": [],
            "blockers": [],
            "fatal_flaws": [],
            "evidence_blockers": [],
            "prose_blockers": [],
            "revision_plan": [],
        }
        if claim_verdict is not None:
            d["claim_evidence_matrix"] = [{"claim_id": "CLM-001", "verdict": claim_verdict, "grounding": "G3"}]
        return d

    def _runner_factory(claim_verdict: str | None = None, front_blocker: bool = False):
        def _runner(cmd, *, input: str = "", **kwargs):
            prompt = str(input or "")
            if "ZERO-LOOKAHEAD FRONT-DOOR" in prompt:
                payload = {
                    "front_verdict": {"readable_cold": not front_blocker, "zip_archive_risk": "low", "top_front_friction": ""},
                    "undefined_forward_refs": (
                        [{"location": "Abstract", "quote": "alpha_k", "impact": "block", "why_confusing": "Undefined symbol"}]
                        if front_blocker else []
                    ),
                    "page1_evictions": [],
                    "zip_paragraphs": [],
                }
                return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(_make_review(claim_verdict)), stderr="")
        return _runner

    # Positive: clean freeze -> READY_TO_FREEZE & freeze_allowed=True
    res_ok = review_panel.run_panel(
        pdir, out_dir=tmp_path / "out_ok", freeze=True, model="gpt-5.4", cross_model="claude-opus-4-6",
        with_prior_art=False, with_front_read=True, with_challenge=False,
        history_dir=tmp_path / "hist_ok", runner=_runner_factory(),
    )
    assert res_ok["ok"] is True
    assert res_ok["freeze_allowed"] is True
    assert res_ok["triage"]["decision_state"] == "READY_TO_FREEZE"

    # Negative 1: front-read blocking issue -> must demote READY_TO_FREEZE & block freeze
    res_front = review_panel.run_panel(
        pdir, out_dir=tmp_path / "out_front", freeze=True, model="gpt-5.4", cross_model="claude-opus-4-6",
        with_prior_art=False, with_front_read=True, with_challenge=False,
        history_dir=tmp_path / "hist_front", runner=_runner_factory(front_blocker=True),
    )
    assert res_front["front_blocking_count"] == 1
    assert res_front["freeze_allowed"] is False
    assert res_front["triage"]["decision_state"] == "PROSE_REVISION"

    # Negative 2: claim_audit drift -> must demote READY_TO_FREEZE -> EVIDENCE_BLOCKED & block freeze
    rds_paper_claims.add_claim(pdir, proposition="Cuts KV memory by 2x", grounding="G3", evidence_ref="Table 1")
    res_claim = review_panel.run_panel(
        pdir, out_dir=tmp_path / "out_claim", freeze=True, model="gpt-5.4", cross_model="claude-opus-4-6",
        with_prior_art=False, with_front_read=False, with_challenge=False,
        history_dir=tmp_path / "hist_claim", runner=_runner_factory(claim_verdict="unsupported"),
    )
    assert res_claim["ok"] is False
    assert res_claim["freeze_allowed"] is False
    assert res_claim["triage"]["decision_state"] == "EVIDENCE_BLOCKED"

    # Stanford outlook must respect ok=False even when freeze_allowed=True
    assert "Ready for Submission Freeze" in rds_stanford_review._overall_outlook(
        {"freeze_allowed": True, "ok": True}, ev_gaps=[], exp_frictions=[]
    )
    assert "Ready for Submission Freeze" not in rds_stanford_review._overall_outlook(
        {"freeze_allowed": True, "ok": False}, ev_gaps=[], exp_frictions=[]
    )


# 3. rds_paper_front_read broken `\\||` regex
def test_front_read_premature_math_regex_no_empty_match() -> None:
    rx = rds_paper_front_read._INTRO_PREMATURE_MATH_RE
    # Negative: plain variable or prose must NOT match
    assert rx.search("Plain prose with no math.") is None
    assert rx.search("Let $x$ denote the input image.") is None
    # Positive: actual norm or big-O bound MUST match
    assert rx.search(r"We minimize $\|x - y\|_2$ over batches.") is not None
    assert rx.search(r"Cost is $\mathcal{O}(n^2)$.") is not None


# 4. rds_latex_lib / latex_text / process_leak: \url{%20}, tabular*, mask_inline_math, \parencites, visited.discard
def test_latex_ssot_url_percent_tabular_star_math_and_multicite(tmp_path: Path) -> None:
    src = r"See \url{https://example.com/a%20b} and kept text % real comment"
    plain = latex_text.latex_to_text(src)
    assert "a%20b" in plain and "kept text" in plain and "real comment" not in plain

    # process_leak must still detect leaks after \url{...%20...} while ignoring real comments
    leak_hits = process_leak.find_latex_process_leaks(
        r"Link \url{https://example.com/a%20b} These experiments are marked as TBD before submission."
    )
    assert leak_hits
    assert not process_leak.find_latex_process_leaks(
        r"Clean line. % These experiments are marked as TBD before submission."
    )

    # tabular* 2-arg handling
    tab_src = r"\begin{tabular*}{\textwidth}{@{\extracolsep{\fill}}lr} Method & Acc \\ Foo & 91.2 \end{tabular*}"
    tab_out = latex_text.latex_to_text(tab_src)
    assert "Method | Acc" in tab_out and "extracolsep" not in tab_out

    # mask_inline_math: literal \$ NOT masked, line-break \\$x+y$ IS masked, \[...\] IS masked
    masked = rds_latex_lib.mask_inline_math(r"Price \$5 then line\\$x+y$ and \[a+b\]")
    assert r"\$5" in masked
    assert "x+y" not in masked
    assert "a+b" not in masked

    # \parencites multi-group stripping
    mc_out = latex_text.latex_to_text(r"Prior work \parencites[p.~1]{k1}[p.~2]{k2} shows gains.")
    assert "k1" not in mc_out and "k2" not in mc_out and "shows gains" in mc_out

    # expand_tex_inputs: repeated \input expands twice (visited.discard), cycle terminates
    (tmp_path / "shared.tex").write_text("SHARED_CHUNK", encoding="utf-8")
    (tmp_path / "main.tex").write_text(r"\input{shared} and \input{shared}", encoding="utf-8")
    exp = rds_latex_lib.expand_tex_inputs(tmp_path / "main.tex")
    assert exp.count("SHARED_CHUNK") == 2

    (tmp_path / "cyc_a.tex").write_text(r"A \input{cyc_b}", encoding="utf-8")
    (tmp_path / "cyc_b.tex").write_text(r"B \input{cyc_a}", encoding="utf-8")
    cyc = rds_latex_lib.expand_tex_inputs(tmp_path / "cyc_a.tex")
    assert "A" in cyc and "B" in cyc


# 5. rds_stanford_review formula/backtick-atomic _clean() & advisor mode
def test_stanford_clean_atomic_and_advisor_mode() -> None:
    def _unescaped_dollars(s: str) -> int:
        cnt, i = 0, 0
        while i < len(s):
            if s[i] == "\\" and i + 1 < len(s):
                i += 2
                continue
            if s[i] == "$":
                cnt += 1
            i += 1
        return cnt

    # Positive: cutting inside $...$ or `...` never leaves unbalanced delimiters
    c_math = rds_stanford_review._clean(r"The loss $\mathcal{L}(\theta) = \sum_{i=1}^n x_i + y_i$ decreases rapidly.", 32)
    assert _unescaped_dollars(c_math) % 2 == 0
    c_tick = rds_stanford_review._clean("Inspect `very_long_function_identifier_name` immediately.", 22)
    assert c_tick.count("`") % 2 == 0
    c_start_math = rds_stanford_review._clean("$alpha_beta_gamma_delta_epsilon_zeta$", 18)
    assert _unescaped_dollars(c_start_math) % 2 == 0

    # Negative: short string passes untouched
    assert rds_stanford_review._clean("Short $x+y$ text.", 80) == "Short $x+y$ text."

    # Advisor mode populates summary, core bet, amputation, taxonomy, reframe & bets
    adv_payload = {
        "mode": "advisor",
        "ok": True,
        "advisor": {
            "patch_verdict": "KEEP_SPINE_CALIBRATE_CLAIMS",
            "verdict_reason": "Spine is sound; calibrate Leg 2 attribution.",
            "human_reader_verdict": {"coffee_test_one_liner": "Sparse routing cuts memory by 3x."},
            "taxonomy_audit": [{"leg": "Leg2", "status": "unsupported_claim", "headline_attribution_ok": False}],
            "amputate_list": [{"where_it_lives": "Sec 2", "what_to_cut": "Legacy lemma", "why_patching_hurts_spine": "Unproved side track"}],
            "reframe_options": [{"label": "Opt A", "proposed_title": "Sharp Title", "one_line_spine": "Prior -> Mechanism -> Gain"}],
            "high_leverage_bets": [{"action": "Measure inference latency on existing checkpoint", "compute_cost": "10 min"}],
        },
    }
    md = rds_stanford_review.format_stanford_review(adv_payload)
    assert "No narrative summary recorded" not in md
    assert "Spine is sound" in md
    assert "Sparse routing cuts memory by 3x." in md
    assert "Legacy lemma" in md
    assert "Sharp Title" in md


# 6. verify_bib: arXiv URLs, case-insensitive AND, @book, escaped quotes, EXCLUDED_TEX_DIRS
def test_verify_bib_arxiv_and_book_and_excluded_dirs(tmp_path: Path) -> None:
    assert verify_bib._arxiv_from("https://arxiv.org/abs/2401.12345v2") == "2401.12345"
    assert verify_bib._arxiv_from("https://arxiv.org/pdf/2401.54321.pdf") == "2401.54321"
    assert verify_bib._arxiv_from("https://example.org/paper.pdf") == ""

    parsed = verify_bib.parse_bibtex(
        '@book{knuth1984,\n  author = "Donald Knuth AND Alice Smith",\n  title = "The \\"TeX\\" {Book}",\n'
        '  publisher = {Addison},\n  edition = {2nd},\n  year = {1984}\n}'
    )
    assert len(parsed) == 1 and parsed[0]["id"] == "knuth1984"
    assert parsed[0]["authors"] == ["Donald Knuth", "Alice Smith"]
    assert "TeX" in parsed[0]["title"] and parsed[0]["fields"]["year"] == "1984"
    assert verify_bib.matches(parsed[0], {"title": "The TeX Book", "authors": ["Donald Knuth", "Alice Smith"]})
    assert not verify_bib.matches(parsed[0], {"title": "The TeX Book", "authors": ["Charlie Brown"]})
    dblp_out = verify_bib.format_dblp_bibtex(parsed)
    assert "@book{knuth1984," in dblp_out and "publisher" in dblp_out and "Addison" in dblp_out

    (tmp_path / "main.tex").write_text(r"\cite{activeKey}", encoding="utf-8")
    (tmp_path / ".gate_backup").mkdir()
    (tmp_path / ".gate_backup" / "old.tex").write_text(r"\cite{staleKey}", encoding="utf-8")
    cited = verify_bib._collect_cited_keys(tmp_path)
    assert "activeKey" in cited and "staleKey" not in cited


# 7. paper_gate: comment/verbatim %, valid caption % \ref & tabular \\ % a & b, --fix safety
def test_paper_gate_syntax_and_fix_safety(tmp_path: Path) -> None:
    tex_ok = (
        "\\begin{document}\n"
        "\\begin{verbatim}\n50% raw\n\\end{verbatim}\n"
        "\\begin{comment}\n60% ignored\n\\end{comment}\n"
        "\\begin{table}\\caption{Results % \\ref{tab:a}\ncontinued.}\\label{tab:a}\n"
        "\\begin{tabular}{lr}\nA & 1 \\\\ % a & b & c\nB & 2 \\\\\n\\end{tabular}\\end{table}\n"
        "\\end{document}\n"
    )
    rep_ok = paper_gate.Report()
    paper_gate.check_tex_syntax_and_host_leaks([paper_gate.Src("main.tex", tmp_path / "main.tex", tex_ok, tex_ok)], rep_ok)
    assert not rep_ok.errors

    # Negative: genuine unescaped percent in prose MUST still be caught
    tex_bad = "\\begin{document}\nAccuracy rose by 15% today.\n\\end{document}\n"
    rep_bad = paper_gate.Report()
    paper_gate.check_tex_syntax_and_host_leaks([paper_gate.Src("main.tex", tmp_path / "main.tex", tex_bad, tex_bad)], rep_bad)
    assert any("unescaped-percent" in e for e in rep_bad.errors)

    # --fix must NOT mutate paths, labels, refs, cites, URLs, while fixing prose
    p = tmp_path / "fixme.tex"
    orig = r"\includegraphics{figs/foo.png}\label{sec:foo}\ref{sec:foo}\cite{foo2024}\url{https://foo.com} The foo method."
    p.write_text(orig, encoding="utf-8")
    src_obj = paper_gate.Src("fixme.tex", p, orig, orig)
    rep_fix = paper_gate.Report()
    paper_gate.fix_terms([src_obj], {"terms": {"bar": ["foo"]}}, rep_fix, apply_fix=True)
    after = src_obj.text
    assert len(rep_fix.edits) == 1
    assert r"\includegraphics{figs/foo.png}" in after
    assert r"\label{sec:foo}" in after and r"\ref{sec:foo}" in after and r"\cite{foo2024}" in after
    assert r"\url{https://foo.com}" in after
    assert "The bar method." in after


# 8. manuscript_formal: \textbf{92.3}\%, 92.3 \pm 0.4, _STD_LAYOUT_MACROS, 3x3, NaN/bool, nested AST
def test_manuscript_formal_fixes(tmp_path: Path) -> None:
    corpus = r"Table cell: \textbf{92.3}\% and $92.3 \pm 0.4$."
    assert manuscript_formal._match_formatted_provenance_token(r"\textbf{92.3}\%", corpus)
    assert manuscript_formal._match_formatted_provenance_token(r"92.3 \pm 0.4", corpus)
    assert not manuscript_formal._match_formatted_provenance_token(r"95.0\%", corpus)

    # _STD_LAYOUT_MACROS exempted, real macro collision caught
    (tmp_path / "a.tex").write_text(r"\renewcommand{\arraystretch}{1.2}\newcommand{\myop}{A}", encoding="utf-8")
    (tmp_path / "b.tex").write_text(r"\renewcommand{\arraystretch}{1.1}\newcommand{\myop}{B}", encoding="utf-8")
    errs_sym = manuscript_formal.check_theory_and_symbols(tmp_path)
    assert not any("arraystretch" in e for e in errs_sym)
    assert any("\\myop" in e for e in errs_sym)

    # 3x3 kernel NOT a ratio mismatch; genuine 4.0x IS a mismatch; bool/NaN rejected
    assert not manuscript_formal.check_algebraic_claims(
        "MethodA uses a 3x3 convolution kernel.", [{"method": "MethodA", "ratio": 2.0}]
    )
    assert manuscript_formal.check_algebraic_claims(
        "MethodA achieves 4.0x speedup.", [{"method": "MethodA", "ratio": 2.0}]
    )
    bad_schema = manuscript_formal.check_algebraic_claims(
        "MethodA text.",
        [{"method": "MethodA", "ci95": [True, 1.0]}, {"method": "MethodA", "ci95": [float("nan"), 1.0]}, {"method": "MethodA", "ratio": float("inf")}],
    )
    assert len(bad_schema) == 3

    # Nested AST lookup
    tree = ast.parse("class Alpha:\n    def forward(self): pass\nclass Beta:\n    def step(self): pass\n")
    assert manuscript_formal._ast_has_symbol(tree, "Alpha.forward")
    assert not manuscript_formal._ast_has_symbol(tree, "Beta.forward")
    assert not manuscript_formal._ast_has_symbol(tree, "Alpha.missing")


# 9. polish_diff: +2.5% -> -2.5% sign-flip & tabular* 2-arg
def test_polish_diff_sign_flip_and_tabular_star() -> None:
    res_flip = polish_diff.compare_texts("Accuracy delta is +2.5\\%.", "Accuracy delta is -2.5\\%.")
    assert not res_flip["passed"]
    assert any("PROSE_NEW_UNEXPLAINED_NUM" in e for e in res_flip["errors"])

    res_round = polish_diff.compare_texts("Score is 0.6214.", "Score is 62\\%.")
    assert res_round["passed"]

    facts = polish_diff.extract_facts(r"\begin{tabular*}{\textwidth}{lr} M1 & 10 \\ M2 & 20 \end{tabular*}")
    assert not any("{lr}" in row for row in facts["table_rows"])
    assert sum(facts["table_rows"].values()) == 2


# 10. paper_narrative_checks: \cref*, \crefrange, \vref, commented float, repeated \input
def test_narrative_checks_ref_variants_and_comment_envs(tmp_path: Path) -> None:
    tex = (
        "\\begin{document}\n"
        "See \\cref*{tab:t1}, \\vref{fig:f1}, and \\crefrange{fig:f2}{fig:f3}.\n"
        "\\begin{table}\\caption{T1.}\\label{tab:t1}\\begin{tabular}{lr}A&1\\end{tabular}\\end{table}\n"
        "\\begin{figure}\\caption{F1.}\\label{fig:f1}\\end{figure}\n"
        "\\begin{figure}\\caption{F2.}\\label{fig:f2}\\end{figure}\n"
        "\\begin{figure}\\caption{F3.}\\label{fig:f3}\\end{figure}\n"
        "\\begin{comment}\\begin{figure}\\caption{Commented.}\\label{fig:ghost}\\end{figure}\\end{comment}\n"
        "\\end{document}\n"
    )
    res = paper_narrative_checks.check_narrative_texts([("main.tex", tex)])
    assert not any("SPINE-FLOAT-UNREFERENCED" in w for w in res["warnings"] + res["errors"])

    # Negative: active unreferenced figure MUST still emit SPINE-FLOAT-UNREFERENCED error
    tex_orphan = "\\begin{document}\nIntro text.\n\\begin{figure}\\caption{Orphan.}\\label{fig:orphan}\\end{figure}\n\\end{document}\n"
    res_o = paper_narrative_checks.check_narrative_texts([("main.tex", tex_orphan)])
    assert any("fig:orphan" in e for e in res_o["errors"])


# 11. rds_issue_ledger + rds_issue_reconcile: fixed_unverified promotion, >50 issues, list claims/voice, \url{%20}
def test_issue_ledger_promotion_over50_and_list(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    pdir = tmp_path / "paper"
    pdir.mkdir()
    (pdir / "main.tex").write_text("\\begin{document}\nClean body text.\n\\end{document}\n", encoding="utf-8")

    # Positive: fixed_unverified -> verified_closed on holds
    r1 = rds_issue_ledger.add_issue(pdir, summary="Clarify setup", kind="setup")
    iid = r1["issue"]["id"]
    rds_issue_ledger.mark_issue(pdir, iid, "fixed_unverified")
    rec_ok = rds_issue_ledger.reconcile_reader_with_ledger(
        pdir, manuscript_sha="abc", main_text="Clean body text.",
        global_raw={"ledger_verdicts": [{"id": iid, "verdict": "holds", "evidence": "Sec 2"}], "lock_verdicts": []},
        defect_families=[], unresolved_provenance=[], sync_ledger=True,
    )
    assert rec_ok["ok"] and iid in rec_ok["closed_ids"]
    led, _, _ = rds_issue_ledger.load_ledger(pdir)
    assert led["issues"][0]["status"] == "verified_closed"

    # Negative: fixed_unverified -> regressed on regressed verdict
    r2 = rds_issue_ledger.add_issue(pdir, summary="Another issue", kind="bridge")
    iid2 = r2["issue"]["id"]
    rds_issue_ledger.mark_issue(pdir, iid2, "fixed_unverified")
    rec_bad = rds_issue_ledger.reconcile_reader_with_ledger(
        pdir, manuscript_sha="def", main_text="Clean body text.",
        global_raw={
            "ledger_verdicts": [{"id": iid, "verdict": "holds"}, {"id": iid2, "verdict": "regressed"}],
            "lock_verdicts": [],
        },
        defect_families=[], unresolved_provenance=[], sync_ledger=True,
    )
    assert not rec_bad["ok"] and iid2 in rec_bad["regressed_ids"]

    # >50 issues: no deadlock when verdicts cover rendered IDs; still fails when a rendered ID is missing
    p55 = tmp_path / "p55"
    p55.mkdir()
    for i in range(55):
        rds_issue_ledger.add_issue(p55, summary=f"Issue number {i + 1}", kind="setup")
    led55, _, _ = rds_issue_ledger.load_ledger(p55)
    _, inc_ids, _ = rds_issue_reconcile.select_ledger_for_reader_prompt(led55)
    assert 0 < len(inc_ids) <= 50
    rec55_ok = rds_issue_ledger.reconcile_reader_with_ledger(
        p55, manuscript_sha="sha55", main_text="body",
        global_raw={"ledger_verdicts": [{"id": x, "verdict": "still_open"} for x in inc_ids], "lock_verdicts": []},
        defect_families=[], unresolved_provenance=[], sync_ledger=False,
    )
    assert rec55_ok["complete"] and rec55_ok["ok"] and len(rec55_ok["omitted_ledger_ids"]) == 55 - len(inc_ids)
    rec55_miss = rds_issue_ledger.reconcile_reader_with_ledger(
        p55, manuscript_sha="sha55", main_text="body",
        global_raw={"ledger_verdicts": [{"id": x, "verdict": "still_open"} for x in inc_ids[:-1]], "lock_verdicts": []},
        defect_families=[], unresolved_provenance=[], sync_ledger=False,
    )
    assert not rec55_miss["complete"] and inc_ids[-1] in rec55_miss["missing_ledger_ids"]

    # list subcommand includes claims & voice_anchors
    rds_paper_claims.add_claim(pdir, proposition="Model cuts memory by 2x", grounding="G3", evidence_ref="Table 1")
    rds_paper_claims.add_voice_anchor(pdir, before="We utilize a novel framework.", after="Our router trims memory.")
    assert rds_issue_ledger.main(["list", str(pdir), "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert len(listed["claims"]) == 1 and len(listed["voice_anchors"]) == 1

    # \url{%20} comment stripping
    stripped = rds_issue_ledger._strip_tex_comments(r"See \url{https://a.com/x%20y} keep % drop")
    assert "keep" in stripped and "drop" not in stripped


# 12. rds_paper_behavior: duplicate other PIDs + % \input + dir ignores sections_zh
def test_behavior_unique_pids_and_dir_collection(tmp_path: Path) -> None:
    tex = (
        "\\begin{document}\n"
        "\\section{Related Work}\n" + ("Prior literature explores dense kernels in detail. " * 4) + "\n\n"
        "\\section{Broader Impact}\n" + ("Societal impact considerations remain carefully bounded here. " * 4) + "\n"
        "\\end{document}\n"
    )
    paras = rds_paper_behavior.extract_manuscript_paragraphs(tex)
    pids = [p["pid"] for p in paras]
    assert pids == ["other:P1", "other_2:P1"]

    pdir = tmp_path / "pbeh"
    (pdir / "sections").mkdir(parents=True)
    (pdir / "sections_zh").mkdir(parents=True)
    (pdir / "sections" / "intro.tex").write_text("ACTIVE_EN_INTRO", encoding="utf-8")
    (pdir / "sections" / "secret.tex").write_text("COMMENTED_SECRET", encoding="utf-8")
    (pdir / "sections_zh" / "intro.tex").write_text("CHINESE_MIRROR", encoding="utf-8")
    (pdir / "main.tex").write_text(
        "\\begin{document}\n% \\input{sections/secret}\n\\input{sections/intro}\n\\end{document}\n",
        encoding="utf-8",
    )
    _, collected = rds_paper_behavior._collect_paper_text(pdir)
    assert "ACTIVE_EN_INTRO" in collected
    assert "COMMENTED_SECRET" not in collected
    assert "CHINESE_MIRROR" not in collected


# 13. rds_paper_claims: single Frozen Claims injection, >30 claims, ingest_batch evidence/status diff, prior-art tiebreak
def test_paper_claims_fixes(tmp_path: Path) -> None:
    pdir = tmp_path / "pclaims"
    pdir.mkdir()
    (pdir / "main.tex").write_text(
        "\\begin{document}\n\\title{Sparse Attention Routing}\n\\section{Introduction}\n"
        + ("Sparse attention routing reduces memory overhead on long sequences. " * 8)
        + "\n\\end{document}\n",
        encoding="utf-8",
    )
    rds_paper_claims.add_claim(pdir, proposition="Cuts KV memory by 2x", grounding="G3", evidence_ref="Table 1")
    captured: list[str] = []
    orig_bop = rds_paper_claims.build_outline_prompt
    try:
        def _spy(*args, **kwargs):
            p = orig_bop(*args, **kwargs)
            captured.append(p)
            return p
        rds_paper_claims.build_outline_prompt = _spy
        out = rds_paper_claims.run_outline_impl(
            review_panel, pdir, out_dir=tmp_path / "out_outline", dry_run=True, with_prior_art=False
        )
    finally:
        rds_paper_claims.build_outline_prompt = orig_bop
    assert out["claims_loaded"] is True
    assert captured and captured[0].count("FROZEN CLAIM-EVIDENCE CONTRACTS") == 1

    # ingest_batch amendment persists evidence_ref & records status diff
    rds_paper_claims.ingest_batch(pdir, {
        "amendments": [{"id": "CLM-001", "reason": "Updated table", "evidence_ref": "Table 2", "status": "amended"}]
    })
    led, _, _ = rds_issue_ledger.load_ledger(pdir)
    clm = led["claims"][0]
    assert clm["evidence_ref"] == "Table 2"
    assert "evidence_ref" in clm["amendments"][-1]["diff"]
    assert "status" in clm["amendments"][-1]["diff"]

    # >30 claims reconciliation: no deadlock when rendered claims are covered; fails if rendered claim omitted
    p34 = tmp_path / "p34"
    p34.mkdir()
    for i in range(34):
        rds_paper_claims.add_claim(p34, proposition=f"Distinct claim statement #{i + 1}", grounding="G2", evidence_ref=f"Tab {i + 1}")
    led34, _, _ = rds_issue_ledger.load_ledger(p34)
    _, inc_cids = rds_paper_claims.select_claims_for_prompt(led34)
    assert 0 < len(inc_cids) <= 30
    rec_c_ok = rds_paper_claims.reconcile_claims_with_ledger(
        p34, claim_rows=[{"claim_id": c, "verdict": "supported", "grounding": "G2"} for c in inc_cids], main_text="body"
    )
    assert rec_c_ok["complete"] and rec_c_ok["ok"] and len(rec_c_ok["omitted_claim_ids"]) == 34 - len(inc_cids)
    rec_c_bad = rds_paper_claims.reconcile_claims_with_ledger(
        p34, claim_rows=[{"claim_id": c, "verdict": "supported", "grounding": "G2"} for c in inc_cids[:-1]], main_text="body"
    )
    assert not rec_c_bad["complete"] and inc_cids[-1] in rec_c_bad["missing_claim_ids"]

    # Prior-art newest-first date tiebreak
    pfront = tmp_path / "pfront"
    (pfront / ".rds").mkdir(parents=True)
    frontier_rows = [
        {"id": "arXiv:2022.0001", "title": "Sparse Attention Routing Old", "date": "2022-01-10", "finding": "old"},
        {"id": "arXiv:2026.0002", "title": "Sparse Attention Routing New", "date": "2026-03-15", "finding": "new"},
        {"id": "arXiv:0000.0000", "title": "Sparse Attention Routing Undated", "date": "", "finding": "none"},
    ]
    (pfront / ".rds" / "frontier.jsonl").write_text("\n".join(json.dumps(r) for r in frontier_rows) + "\n", encoding="utf-8")
    picks, _ = rds_paper_claims.build_prior_art_dossier(pfront, "Sparse attention routing benchmark.")
    assert [p["id"] for p in picks] == ["arXiv:2026.0002", "arXiv:2022.0001", "arXiv:0000.0000"]


# 14. audit_figure_taste: TikZ \\}, multi-col HTML <svg> scaling, ASCII math '<'
def test_audit_figure_taste_tikz_multicol_and_ascii_math(tmp_path: Path) -> None:
    tikz_p = tmp_path / "fig.tex"
    tikz_p.write_text(
        "\\begin{tikzpicture}\n"
        "\\node (a) {Line 1\\\\};\n"
        "\\node (b) at (3,0) {Set $\\{x\\}$};\n"
        "\\end{tikzpicture}\n",
        encoding="utf-8",
    )
    t_nodes, _ = audit_figure_taste._extract_source_text_nodes(tikz_p)
    assert len(t_nodes) == 2 and "Line 1" in t_nodes[0]["text"] and "Set" in t_nodes[1]["text"]
    assert not audit_figure_taste._detect_source_quality_issues(tikz_p, t_nodes)

    # Multi-column CSS grid: @page 170mm (~482pt) -> 2 cols (~241pt) -> 600px viewBox * 0.402 -> 12px = 4.82pt < 5.5pt
    html_bad = tmp_path / "two_col_bad.html"
    html_bad.write_text(
        "<style>@page { size: 170mm 100mm; } .grid{display:grid;grid-template-columns:1fr 1fr;}</style>"
        "<div class='grid'>"
        "<svg viewBox='0 0 600 300'><text x='10' y='20' font-size='12'>Tiny A</text></svg>"
        "<svg viewBox='0 0 600 300'><text x='10' y='20' font-size='12'>Tiny B</text></svg>"
        "</div>",
        encoding="utf-8",
    )
    hb_nodes, hb_stats = audit_figure_taste._extract_source_text_nodes(html_bad)
    assert any("tiny_font_pt" in x for x in audit_figure_taste._detect_source_quality_issues(html_bad, hb_nodes, src_stats=hb_stats))

    html_ok = tmp_path / "two_col_ok.html"
    html_ok.write_text(
        "<style>@page { size: 170mm 100mm; } .grid{display:grid;grid-template-columns:1fr 1fr;}</style>"
        "<div class='grid'>"
        "<svg viewBox='0 0 600 300'><text x='10' y='20' font-size='22'>Readable A</text></svg>"
        "<svg viewBox='0 0 600 300'><text x='10' y='20' font-size='22'>Readable B</text></svg>"
        "</div>",
        encoding="utf-8",
    )
    ho_nodes, ho_stats = audit_figure_taste._extract_source_text_nodes(html_ok)
    assert not any("tiny_font_pt" in x for x in audit_figure_taste._detect_source_quality_issues(html_ok, ho_nodes, src_stats=ho_stats))

    # ASCII math `<` not eaten as HTML tag
    assert audit_figure_taste._detect_ascii_math([{"raw": "<text>a < b and y_2 > 0</text>"}])
    assert not audit_figure_taste._detect_ascii_math([{"raw": "<text>Clean Panel Label</text>"}])


# 15. compose_hybrid_figure: nested <div> & single-quoted SVG refs
def test_compose_hybrid_nested_div_and_single_quoted_svg(tmp_path: Path) -> None:
    svg_p = tmp_path / "panel.svg"
    svg_p.write_text(
        "<svg viewBox='0 0 100 100'><defs><clipPath id='clip0'><rect width='10' height='10'/></clipPath></defs>"
        "<g clip-path=\"url('#clip0')\"><use href='#clip0'/></g></svg>",
        encoding="utf-8",
    )
    html_in = (
        "<div class=\"data-mpl\" data-mpl=\"panel.svg\">"
        "<div class=\"placeholder\">inner</div>"
        "</div><div class=\"after\">KEEP_ME</div>"
    )
    out, count = compose_hybrid_figure.inline_data_mpl_divs(html_in, tmp_path)
    assert count == 1
    assert "placeholder" not in out and "KEEP_ME" in out
    m_id = re.search(r"id='(mpl_[^']+__clip0)'", out)
    assert m_id is not None
    ns_id = m_id.group(1)
    assert f"url('#{ns_id}')" in out and f"href='#{ns_id}'" in out


# 16. pdf_visual_readability: \begin{comment} Eq. N + thousands-comma 1,024
def test_pdf_visual_readability_comment_eq_and_thousands_comma(tmp_path: Path) -> None:
    (tmp_path / "main.tex").write_text(
        "\\begin{document}\n"
        "\\begin{comment}\n\\begin{equation} a = b \\end{equation}\n\\end{comment}\n"
        "\\begin{equation} y = x + 1 \\end{equation}\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    # Positive: Eq. 1 resolves to y = x + 1 (not commented a = b)
    eq_ok = pdf_visual_readability.check_figure_parity(tex_root=tmp_path, fig_text="y = x + 1 (Eq. 1)")
    assert eq_ok["ok"] and eq_ok["equations_checked"] == 1
    # Negative: citing commented equation LHS `a = b` as Eq. 1 MUST trigger mismatch
    eq_bad = pdf_visual_readability.check_figure_parity(tex_root=tmp_path, fig_text="a = b (Eq. 1)")
    assert any("eq_parity_mismatch" in e for e in eq_bad["errors"])

    fitz = pytest.importorskip("fitz")
    pdf_p = tmp_path / "fig_comma.pdf"
    doc = fitz.open()
    pg = doc.new_page(width=300, height=150)
    pg.insert_text((30, 60), "Throughput = 1,024 tokens/s", fontsize=12)
    doc.save(str(pdf_p))
    doc.close()
    res_ok = pdf_visual_readability.check_figure_parity(pdf_p, manifest={"headline_numbers": {"throughput": 1024}})
    assert not any("manifest_number_missing" in w for w in res_ok["warnings"])
    res_bad = pdf_visual_readability.check_figure_parity(pdf_p, manifest={"headline_numbers": {"throughput": 24}})
    assert any("manifest_number_missing" in w for w in res_bad["warnings"])


# 17. layout_audit: \url{%20}, \begin{comment} \vspace, fitz compressed ObjStm PDF, latex/ subdir
def test_layout_audit_comment_env_url_pdf_and_latex_subdir(tmp_path: Path) -> None:
    (tmp_path / "latex").mkdir()
    tex_p = tmp_path / "latex" / "main.tex"
    tex_p.write_text(
        "\\begin{document}\n"
        "\\begin{comment}\n\\vspace{-10pt}\n\\end{comment}\n"
        "See \\url{https://example.com/a%20b} \\vspace{-8pt}\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    _, discovered, _, _ = layout_audit._discover_inputs(tmp_path, None, None, None)
    assert any(p.name == "main.tex" for p in discovered)

    findings = layout_audit.scan_tex_sources([tex_p], venue="icml", root=tmp_path)
    vs_hits = [f for f in findings if f["kind"] == "NEGATIVE_VSPACE_HACK"]
    assert len(vs_hits) == 1 and "-8pt" in vs_hits[0]["message"]

    fitz = pytest.importorskip("fitz")
    pdf_p = tmp_path / "compressed.pdf"
    doc = fitz.open()
    for i in range(2):
        pg = doc.new_page()
        pg.insert_text((72, 72), f"Page {i + 1} clean text")
    doc.save(str(pdf_p), deflate=True, use_objstms=1)
    doc.close()
    hyg = layout_audit.audit_pdf_hygiene(pdf_p, venue="icml", root=tmp_path)
    assert not any(f["severity"] == "error" for f in hyg)


# 18. review_bundle_lib: split_tex_sections verbatim \section{Fake}
def test_bundle_split_ignores_verbatim_section() -> None:
    src = (
        "\\section{Intro}\nIntro body.\n"
        "\\begin{verbatim}\n\\section{Fake}\n\\end{verbatim}\n"
        "\\section{Method}\nMethod body.\n"
    )
    chunks = review_bundle_lib.split_tex_sections(src, max_chunk_chars=20_000)
    titles = [c["title"] for c in chunks]
    assert "Fake" not in titles
    assert any("Intro" in t for t in titles) and any("Method" in t for t in titles)
    assert "".join(c["text"] for c in chunks) == src


# 19. rds_paper_advisor: canonical module import + preflight skip dirs
def test_advisor_canonical_import_and_preflight_skip(tmp_path: Path) -> None:
    from rds.doc import review_triage as review_triage_lib

    assert rds_paper_advisor._load_pw("review_triage_lib") is review_triage_lib

    pdir = tmp_path / "padv"
    (pdir / ".git").mkdir(parents=True)
    (pdir / "main.tex").write_text("\\begin{document}ok\\end{document}", encoding="utf-8")
    # Oversize blob inside .git MUST be ignored by preflight
    (pdir / ".git" / "huge.md").write_bytes(b"x" * (rds_paper_advisor._MAX_MANUSCRIPT_BYTES + 1024))
    rds_paper_advisor._preflight_manuscript_budget(pdir, None)

    # Negative: oversize active .tex file MUST raise ValueError
    (pdir / "huge.tex").write_bytes(b"x" * (rds_paper_advisor._MAX_MANUSCRIPT_BYTES + 1024))
    with pytest.raises(ValueError, match="limit"):
        rds_paper_advisor._preflight_manuscript_budget(pdir, None)


# 20. rds_revision_pdf: multi-line quote fallback returns all line quads per occurrence
def test_revision_pdf_multiline_quote_fallback() -> None:
    fitz = pytest.importorskip("fitz")
    doc = fitz.open()
    pg = doc.new_page(width=220, height=300)
    quote = "alpha beta gamma delta epsilon zeta eta theta iota kappa"
    pg.insert_textbox(fitz.Rect(20, 20, 115, 110), quote, fontsize=11)
    pg.insert_textbox(fitz.Rect(20, 150, 115, 240), quote, fontsize=11)

    class _NoWordsPage:
        def get_text(self, mode: str = "text"):
            return [] if mode == "words" else pg.get_text(mode)
        def search_for(self, *args, **kwargs):
            return pg.search_for(*args, **kwargs)
        def get_textbox(self, rect):
            return pg.get_textbox(rect)

    proxy = _NoWordsPage()
    q1 = rds_revision_pdf._locate_quote_quads(proxy, quote, occurrence=1)
    q2 = rds_revision_pdf._locate_quote_quads(proxy, quote, occurrence=2)
    doc.close()
    assert len(q1) >= 3 and len(q2) >= 3
    assert max(q.rect.y1 for q in q1) < min(q.rect.y0 for q in q2)
