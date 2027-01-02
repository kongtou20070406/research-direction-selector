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
from rds.doc import pdf_visual as pdf_visual_readability  # noqa: E402
from rds.doc import ledger as rds_issue_ledger  # noqa: E402
from rds.doc import tex_parse as rds_latex_lib  # noqa: E402
from rds.doc import ledger as rds_paper_claims  # noqa: E402
from rds.doc import bib as verify_bib  # noqa: E402


# 4. rds_latex_lib / latex_text: \url{%20}, tabular*, mask_inline_math, \parencites, visited.discard
def test_latex_ssot_url_percent_tabular_star_math_and_multicite(tmp_path: Path) -> None:
    src = r"See \url{https://example.com/a%20b} and kept text % real comment"
    plain = latex_text.latex_to_text(src)
    assert "a%20b" in plain and "kept text" in plain and "real comment" not in plain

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


# 13. rds_paper_claims: >30 claims, ingest_batch evidence/status diff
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
