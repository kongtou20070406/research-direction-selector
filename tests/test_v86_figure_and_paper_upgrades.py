"""Dual positive & negative mutation tests for RDS v8.6.0 figure craft (A1-A3) and paper gates (B1-B2)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (
    str(ROOT / "skills" / "paper-figure-craft" / "scripts"),
    str(ROOT / "skills" / "paper-write" / "scripts"),
    str(ROOT / "scripts"),
):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import audit_figure_taste  # noqa: E402
import figure_views  # noqa: E402
import latex_text  # noqa: E402
import manuscript_formal  # noqa: E402
import paper_narrative_checks  # noqa: E402
import polish_diff  # noqa: E402
import render_html_svg  # noqa: E402
import review_panel  # noqa: E402
import verify_bib  # noqa: E402


# ---------------------------------------------------------------------------
# A1 + A3: render_html_svg upgraded probe & 3 pure-vector starter templates
# ---------------------------------------------------------------------------
def test_render_html_svg_v86_probe_catches_viewbox_shrink_pattern_paint_order_and_stroke_crossing(tmp_path: Path):
    assert render_html_svg.resolve_width_cm(venue="icml", span="full") == 17.15
    assert render_html_svg.resolve_width_cm(width_cm=9.2, venue="icml", span="full") == 9.2
    try:
        browser = render_html_svg.find_browser()
    except FileNotFoundError:
        pytest.skip("No headless Chrome/Chromium/Edge binary installed")

    # Positive: all 3 starter templates render pure-vector with 0 probe issues
    tdir = ROOT / "skills" / "paper-figure-craft" / "templates"
    for name in ("html_macro_micro_mechanism.html", "html_training_swimlane.html", "html_composite_payoff.html"):
        raw = (tdir / name).read_text(encoding="utf-8")
        out_pdf = tmp_path / f"{Path(name).stem}.pdf"
        res = render_html_svg.render_html_pdf(lambda h, src=raw: src.replace("{HEIGHT_CM}", f"{h:.2f}"), out_pdf, png_dpi=150, browser=browser)
        assert Path(res["pdf"]).is_file() and Path(res["png"]).is_file()
        chk = audit_figure_taste.audit_figure(res["png"], source_path=tdir / name)
        assert chk["status"] == "PASS", (name, chk["blocking_issues"])

    # Negative 1: SVG viewBox downscale shrinks font-size="8.0" below 5.5pt printed
    shrunk_html = (
        "<!doctype html><html><head><meta charset='utf-8'><style>"
        "@page{size:17.15cm 6cm;margin:0;}body{margin:0;width:17.15cm;}"
        "</style></head><body>"
        "<svg width='486pt' height='120pt' viewBox='0 0 1040 260'>"
        "<text x='60' y='80' font-size='8.0'>Tiny Scaled Label</text></svg></body></html>"
    )
    with pytest.raises(AssertionError, match="text_too_small"):
        render_html_svg.measure_and_verify_html(shrunk_html, "shrunk", browser=browser)

    # Negative 2: SVG <pattern> triggers svg_pattern_raster
    pat_html = (
        "<!doctype html><html><head><meta charset='utf-8'><style>body{margin:0;width:8.5cm;}</style></head><body>"
        "<svg width='240pt' height='80pt' viewBox='0 0 240 80'><defs><pattern id='p' width='4' height='4' patternUnits='userSpaceOnUse'>"
        "<line x1='0' y1='0' x2='4' y2='4' stroke='#000'/></pattern></defs><rect x='4' y='4' width='60' height='40' fill='url(#p)'/></svg></body></html>"
    )
    with pytest.raises(AssertionError, match="svg_pattern_raster"):
        render_html_svg.measure_and_verify_html(pat_html, "pat", browser=browser)

    # Negative 3: stroke crossing un-haloed text fails text_on_mark; data-rds-halo="1" clears it
    cross_base = (
        "<!doctype html><html><head><meta charset='utf-8'><style>body{margin:0;width:8.5cm;}</style></head><body>"
        "<svg width='240pt' height='80pt' viewBox='0 0 240 80'>"
        "<line x1='10' y1='40' x2='230' y2='40' stroke='#000' stroke-width='1.5'/>"
        "<text x='120' y='43' text-anchor='middle' font-size='8.0'{HALO}>Crossing</text></svg></body></html>"
    )
    with pytest.raises(AssertionError, match="text_on_mark"):
        render_html_svg.measure_and_verify_html(cross_base.replace("{HALO}", ""), "cross", browser=browser)
    h_ok = render_html_svg.measure_and_verify_html(cross_base.replace("{HALO}", ' data-rds-halo="1"'), "cross_ok", browser=browser)
    assert h_ok > 0


# ---------------------------------------------------------------------------
# A2: audit_figure_taste .html auditing + figure_views colour/squint/crops
# ---------------------------------------------------------------------------
def test_audit_figure_taste_html_source_and_diagnostic_views(tmp_path: Path):
    PIL = pytest.importorskip("PIL")
    from PIL import Image, ImageDraw

    # Build a clean 2-panel PNG separated by a wide white gutter
    png = tmp_path / "dual_panel.png"
    im = Image.new("RGB", (1200, 500), (255, 255, 255))
    draw = ImageDraw.Draw(im)
    draw.rectangle([40, 40, 540, 450], outline=(46, 107, 158), width=4)
    draw.rectangle([660, 40, 1160, 450], outline=(200, 90, 59), width=4)
    im.save(png, dpi=(300, 300))

    # Negative HTML source: viewBox shrink + <pattern> + paint-order + box-shadow + #64748B + ASCII math
    bad_html = tmp_path / "dual_panel.html"
    bad_html.write_text(
        "<style>@page{size:17.15cm 7cm;} .b{box-shadow:0 2px 4px #000;}</style>"
        "<svg viewBox='0 0 1040 420'><defs><pattern id='d' width='4' height='4'/></defs>"
        "<text x='20' y='40' font-size='8.0' fill='#64748B' style='paint-order:stroke'>Linear (W_kv) &lt;= 1</text></svg>",
        encoding="utf-8",
    )
    bad_res = audit_figure_taste.audit_figure(png, views_dir=tmp_path / "views")
    assert bad_res["status"] == "FAIL" and bad_res["source"] == str(bad_html)
    prefixes = {b.split(":", 1)[0] for b in bad_res["blocking_issues"]}
    assert {"tiny_font_pt", "svg_pattern_raster", "svg_paint_order_type3", "raster_css", "low_contrast_gray_text", "ascii_math"} <= prefixes
    assert bad_res["views"] is not None and Path(bad_res["views"]["squint"]).is_file()
    assert len(bad_res["views"]["panel_crops"]) == 2
    assert bad_res["metrics"]["white_share"] > 0.90

    # Positive HTML source: 1:1 pt coordinate space, clean ink, no rasterizers or raw ASCII math
    bad_html.write_text(
        "<style>@page{size:17.15cm 7cm;}</style>"
        "<svg viewBox='0 0 486 200'><text x='20' y='40' font-size='8.0' fill='#000000'>Shared Core</text></svg>",
        encoding="utf-8",
    )
    ok_res = audit_figure_taste.audit_figure(png)
    assert ok_res["status"] == "PASS", ok_res["blocking_issues"]

    sheet = figure_views.contact_sheet([("Fig 1", png), ("Fig 2", png)], tmp_path / "sheet.png")
    assert sheet is not None and sheet.is_file()


# ---------------------------------------------------------------------------
# B1: latex_text SSOT + manuscript_formal provenance/ci_of + paper_narrative_checks
# ---------------------------------------------------------------------------
def test_latex_text_biblatex_and_url_percent_ssot():
    src = (
        "See \\parencite[p.~3]{alpha2024,\n  beta2025} and \\textcite{gamma2026} and \\parencites{d2023}{e2024}.\n"
        "Link: \\url{https://example.com/my%20file} % real comment\n"
    )
    assert latex_text.cite_keys(src) == ["alpha2024", "beta2025", "gamma2026", "d2023", "e2024"]
    stripped_cmt = latex_text.strip_tex_comments(src)
    assert "https://example.com/my%20file" in stripped_cmt and "real comment" not in stripped_cmt
    assert "alpha2024" not in latex_text.strip_cites(src)


def test_manuscript_formal_ci_of_and_number_provenance(tmp_path: Path):
    pdir = tmp_path / "paper"
    (pdir / "results").mkdir(parents=True)
    # Paired-diff CI uses ci_of="delta" beside raw mean=0.85 -> MUST PASS
    (pdir / "results" / "exp.json").write_text(
        json.dumps({"mean": 0.85, "delta": 0.04, "ci95": [0.01, 0.07], "ci_of": "delta", "n": 50}),
        encoding="utf-8",
    )
    (pdir / "results" / "number_provenance.json").write_text(
        json.dumps({"entries": [{"key": "main_acc", "source": "results/exp.json", "json_path": "mean", "value": 0.85, "formatted": "0.85"}]}),
        encoding="utf-8",
    )
    (pdir / "main.tex").write_text("\\section{Results}Using exp, accuracy reaches 0.85.\n", encoding="utf-8")
    errs, stats = manuscript_formal.verify_manuscript(pdir)
    assert errs == [], errs
    assert stats["provenance_bound"] == 1

    # Negative 1: hand-editing .tex value triggers PROV-DRIFT
    (pdir / "main.tex").write_text("\\section{Results}Using exp, accuracy reaches 0.91.\n", encoding="utf-8")
    errs_drift, _ = manuscript_formal.verify_manuscript(pdir)
    assert any("PROV-DRIFT" in e for e in errs_drift)

    # Negative 2: invalid ci_of target triggers PROV-CI-OF-MISSING
    (pdir / "results" / "exp.json").write_text(
        json.dumps({"mean": 0.85, "ci95": [0.01, 0.07], "ci_of": "nonexistent_metric", "n": 50}),
        encoding="utf-8",
    )
    errs_ciof, _ = manuscript_formal.verify_manuscript(pdir)
    assert any("PROV-CI-OF-MISSING" in e for e in errs_ciof)


def test_paper_narrative_checks_positive_and_negative():
    # Positive: valid academic prose with [0, 1] range, \ref{fig:1}(b), TOST equivalence test, "a simple fix"
    clean_tex = (
        "\\begin{abstract}Scores lie in [0, 1] and improve by 8\\%.\\end{abstract}\n"
        "\\section{Introduction}As shown in Fig.~\\ref{fig:1}(b), we study residual drift.\n"
        "Our contributions:\\begin{itemize}\n"
        "\\item A simple fix that cuts drift by 12\\% (Sec.~\\ref{sec:method}).\n"
        "\\end{itemize}\n"
        "\\section{Method}\\label{sec:method}\n"
        "We decouple memory construction from recurrent updates before introducing any equations so the reader sees why cost stays linear in context length.\n"
        "\\begin{equation}h_{t+1} = f(x_0, h_t).\\end{equation}\n"
        "\\begin{figure}\\caption{Overview of the method.}\\label{fig:1}\\end{figure}\n"
        "\\section{Results}We run a TOST equivalence test (p > 0.05; equivalence bound 0.01) showing no practical difference.\n"
    )
    ok = paper_narrative_checks.check_narrative_texts([("main.tex", clean_tex)])
    assert ok["errors"] == [] and ok["warnings"] == [], ok

    # Negative: runaway caption, unreferenced float, acronym clash (LR), TOST fallacy, 4-dec wall, nested brackets, math-first
    bad_tex = (
        "\\begin{abstract}Accuracy is 0.8123 with 95\\% CI [0.80, 0.82].\\end{abstract}\n"
        "\\section{Introduction}We tune learning rate (LR) and fit logistic regression (LR).\n"
        "The rest of this paper is organized as follows.\n"
        "We report 0.8123, 0.7234, and 0.6345 across benchmarks (with nested (extra) detail).\n"
        "Our contributions:\\begin{itemize}\n"
        "\\item Although limited to small runs, we propose an approach without any concrete anchor here.\n"
        "\\end{itemize}\n"
        "\\section{Method}\n\\begin{equation}y = Wx.\\end{equation}\n"
        "\\begin{figure}\\caption{Broken caption \\section{Leak}}\\label{fig:orphan}\\end{figure}\n"
        "\\section{Results}The baselines achieve equivalent performance (p > 0.05).\n"
    )
    bad = paper_narrative_checks.check_narrative_texts([("main.tex", bad_tex)])
    err_str = "\n".join(bad["errors"])
    warn_str = "\n".join(bad["warnings"])
    for code in ("LEAK-RUNAWAY-CAPTION", "SPINE-FLOAT-UNREFERENCED", "CONCEPT-SENSE-CLASH-LR", "OVERCLAIM-TOST-FALLACY"):
        assert code in err_str, (code, bad["errors"])
    for code in ("NARR-ABS-CI", "NARR-4DEC-WALL", "NARR-NESTED-BRACKETS", "STORY-TOC-CONTRIB-HEADER", "STORY-DEFENSIVE-CONTRIB", "SPINE-CONTRIB-NO-EVIDENCE", "SPINE-MATH-FIRST"):
        assert code in warn_str, (code, bad["warnings"])


# ---------------------------------------------------------------------------
# B2: polish_diff layout stripping, verify_bib S2/offline/by-hand, review_panel visuals
# ---------------------------------------------------------------------------
def test_polish_diff_visual_layout_settings_and_biblatex_cites():
    old = (
        "\\section{Results}We cite \\parencite{smith2020} and achieve 0.82 accuracy.\n"
        "\\includegraphics[width=0.80\\linewidth]{fig1.pdf}\n"
    )
    # Positive: changing layout width/spacing & multiline biblatex cite passes visual stage
    new_layout = (
        "\\section{Results}We cite \\parencite{\n  smith2020\n} and achieve 0.82 accuracy.\n"
        "\\setlength{\\tabcolsep}{4pt}\\vspace{3pt}\\includegraphics[width=0.95\\linewidth]{fig1.pdf}\n"
    )
    ok = polish_diff.compare_texts(old, new_layout, stage="visual")
    assert ok["passed"] is True, ok["errors"]

    # Negative: sneaking an unexplained prose number still fails visual stage
    new_bad = new_layout + "This yields 87.3 improvement.\n"
    bad = polish_diff.compare_texts(old, new_bad, stage="visual")
    assert bad["passed"] is False and any("PROSE_NEW_UNEXPLAINED_NUM" in e for e in bad["errors"])


def test_verify_bib_by_hand_offline_unchecked_and_semantic_scholar_fallback(tmp_path: Path):
    assert verify_bib.surname("John Smith Jr.") == "smith"
    bib = tmp_path / "refs.bib"
    bib.write_text(
        "@article{hand2025,\n  author={Jane Doe},\n  title={Verified Reprint},\n  year={2025},\n  bibcheck={by hand: ACL anthology}\n}\n"
        "@article{uncached2026,\n  author={Bob Lee},\n  title={Uncached Paper Title},\n  year={2026}\n}\n",
        encoding="utf-8",
    )
    # Offline mode: by-hand resolves, uncached -> CITE-UNCHECKED & exit code 3
    rc_off = verify_bib.main([str(bib), "--offline"])
    assert rc_off == 3

    # Semantic Scholar fallback resolves when OpenAlex returns empty
    class FakeResolver:
        def title(self, _t):
            return []

        def semantic_scholar(self, _t):
            return [{"title": "Uncached Paper Title", "authors": ["Bob Lee"]}]

    entries = verify_bib.load(bib)
    rep = verify_bib.run(entries, FakeResolver())
    assert rep["passed"] is True and rep["counts"]["resolved"] == 2
    by_id = {e["id"]: e for e in rep["entries"]}
    assert by_id["hand2025"]["via"] == "by_hand"
    assert by_id["uncached2026"]["via"] == "semantic_scholar"


def test_review_panel_figures_sha_page_staging_and_scientisttwo_code_audit(tmp_path: Path):
    fitz = pytest.importorskip("fitz")
    pdir = tmp_path / "paper"
    pdir.mkdir()
    (pdir / "main.tex").write_text("\\begin{abstract}Clean result.\\end{abstract}\n\\section{Intro}\\parencite{\n a2024\n}.\n", encoding="utf-8")
    doc = fitz.open()
    pg = doc.new_page(width=300, height=200)
    pg.insert_text((40, 60), "Figure 1 Visual Proof", fontsize=12)
    doc.save(pdir / "main.pdf")
    doc.close()

    seen_prompts: list[str] = []

    def fake_runner(cmd, **kw):
        cwd = Path(kw["cwd"])
        seen_prompts.append(kw.get("input", ""))
        assert (cwd / "pages" / "page-01.png").is_file()
        reply = json.dumps({"score_6": 4.5, "confidence": 4, "claim_alignment": "supported", "summary": "Ok", "strengths": ["Clear"], "weaknesses": [], "blockers": [], "sources_consulted": []})
        return subprocess.CompletedProcess(cmd, 0, stdout=reply, stderr="")

    res = review_panel.run_panel(pdir, out_dir=tmp_path / "out", runner=fake_runner)
    assert res["ok"] is True and res["rendered_pages"] == 1 and len(res["figures_sha256"]) == 16
    assert "pages/page-01.png" in seen_prompts[0]

    # ScientistTwo items 10 & 11 present in code-audit prompt
    ca_prompt = review_panel.build_code_audit_prompt(with_paper=True, file_list=["src/train.py"])
    assert "Method-to-code parity" in ca_prompt and "Scoring symmetry" in ca_prompt
