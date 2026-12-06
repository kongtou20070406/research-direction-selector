"""Positive and negative mutation tests for v7.8.0 paper, figure, blind-review, and BibTeX upgrades."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RENDER_HTML_SVG = ROOT / "skills" / "paper-figure-craft" / "scripts" / "render_html_svg.py"
MPL_STYLE = ROOT / "skills" / "paper-figure-craft" / "templates" / "mpl_nature_style.py"
AUDIT_FIG = ROOT / "skills" / "paper-figure-craft" / "scripts" / "audit_figure_taste.py"
LAYOUT_AUDIT = ROOT / "skills" / "latex-typeset" / "scripts" / "layout_audit.py"
PAPER_GATE_CHECKS = ROOT / "skills" / "paper-write" / "scripts" / "paper_gate_checks.py"
REVIEW_PANEL = ROOT / "skills" / "paper-write" / "scripts" / "review_panel.py"
VERIFY_BIB = ROOT / "skills" / "paper-write" / "scripts" / "verify_bib.py"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _save_clean_png(path: Path, size: tuple[int, int] = (960, 600)) -> None:
    pytest.importorskip("PIL")
    from PIL import Image, ImageDraw

    im = Image.new("RGB", size, (255, 255, 255))
    draw = ImageDraw.Draw(im)
    draw.rectangle([60, 50, size[0] - 60, size[1] - 50], outline=(0, 0, 0), width=2)
    draw.line([90, size[1] // 2, size[0] - 90, size[1] // 3], fill=(46, 107, 158), width=3)
    im.save(path)


def _write_simple_pdf(path: Path, text: str = "Hello clean paper", *, author: str = "") -> None:
    fitz = pytest.importorskip("fitz")
    doc = fitz.open()
    page = doc.new_page(width=400, height=300)
    page.insert_text((72, 72), text, fontsize=10)
    if author:
        doc.set_metadata({"author": author})
    doc.save(path)
    doc.close()


# ---------------------------------------------------------------------------
# 1. HTML/CSS + inline SVG vector figure engine (render_html_svg.py)
# ---------------------------------------------------------------------------
def test_render_html_svg_probe_css_scrub_and_vector_guards(tmp_path: Path) -> None:
    mod = _load("render_html_svg", RENDER_HTML_SVG)

    # Positive: 0 DOM overflow returns accurate height in cm
    h_cm = mod.parse_probe_dom('<body data-hpx="192" data-overflow-count="0" data-overflow=""></body>', "fig1")
    assert abs(h_cm - 5.08) < 0.02

    # Positive: base_css binds RDS COLOR_CARDS and enforces Arial/Helvetica
    css = mod.base_css(8.5, 4.2, card_name="icml_sage")
    assert "#4A7C6F" in css and "minmax(0, 1fr)" in css and "8.50cm 4.20cm" in css

    # Negative: DOM/SVG overflow raises AssertionError
    with pytest.raises(AssertionError, match="HTML/SVG layout overflow"):
        mod.parse_probe_dom(
            '<body data-hpx="120" data-overflow-count="1" data-overflow="right_overflow:div.pill(+4.2px)"></body>',
            "fig1",
        )

    # Positive: equal-length metadata scrub blanks generator/author without shifting byte offsets
    raw_pdf = (
        b"%PDF-1.4\n1 0 obj << /Type /Page >> endobj\n"
        b"2 0 obj << /Producer (Skia/PDF m131) /Creator (HeadlessChrome) /Author (Jane Doe) /CreationDate (D:20260101) >> endobj\n"
        b"%%EOF\n"
    )
    fp = tmp_path / "scrub.pdf"
    fp.write_bytes(raw_pdf)
    mod.scrub_pdf_metadata(fp)
    scrubbed = fp.read_bytes()
    assert len(scrubbed) == len(raw_pdf)
    for forbidden in (b"Skia/PDF", b"HeadlessChrome", b"Jane Doe", b"CreationDate"):
        assert forbidden not in scrubbed

    # Positive & negative vector byte guards
    clean_bytes = b"%PDF-1.4\n<< /Type /Page /Subtype /TrueType >>\n%%EOF\n"
    assert mod.inspect_vector_pdf_bytes(clean_bytes) == []

    bad_bytes = (
        b"%PDF-1.4\n/Type /Page\n/Type /Page\n/Subtype /Type3\n/Subtype /Image\n/BaseFont /MicrosoftYaHei\n"
    )
    issues = mod.inspect_vector_pdf_bytes(bad_bytes)
    prefixes = {i.split(":", 1)[0] for i in issues}
    assert prefixes == {"multipage_pdf", "type3_font", "raster_in_vector", "locale_font_leak"}
    # Allowing CJK + raster clears those two while keeping multipage + type3
    relaxed = {i.split(":", 1)[0] for i in mod.inspect_vector_pdf_bytes(bad_bytes, allow_cjk=True, allow_raster=True)}
    assert relaxed == {"multipage_pdf", "type3_font"}


def test_render_html_svg_live_browser_roundtrip(tmp_path: Path) -> None:
    mod = _load("render_html_svg", RENDER_HTML_SVG)
    audit = _load("audit_figure_taste", AUDIT_FIG)
    try:
        browser = mod.find_browser()
    except FileNotFoundError:
        pytest.skip("No headless Chrome/Edge binary installed on this runner")

    def _build_clean(h_cm: float) -> str:
        css = mod.base_css(8.5, h_cm, card_name="science_steel")
        return (
            f"<!doctype html><html><head><meta charset='utf-8'><style>{css}</style></head><body>"
            "<div style='padding:4pt;'><div class='grid-2'>"
            "<div class='card'><span class='pill' style='background:var(--ours-fill);color:var(--ours);'>Input</span>"
            "<div style='margin-top:3pt;'>State <i>x</i><sub>0</sub></div></div>"
            "<div class='card'><span class='pill' style='background:var(--focal-fill);color:var(--focal);'>Output</span>"
            "<div style='margin-top:3pt;'>Rollout y</div></div>"
            "</div></div></body></html>"
        )

    out_pdf = tmp_path / "live_fig.pdf"
    res = mod.render_html_pdf(_build_clean, out_pdf, png_dpi=300, browser=browser)
    assert Path(res["pdf"]).is_file() and Path(res["png"]).is_file()
    raw = out_pdf.read_bytes()
    assert b"HeadlessChrome" not in raw and b"Skia/PDF" not in raw and b"/Subtype /Type3" not in raw
    chk = audit.audit_figure(res["png"])
    assert chk["status"] == "PASS", chk["blocking_issues"]


# ---------------------------------------------------------------------------
# 2. Matplotlib TrueType font lock & render-time text-overlap guard
# ---------------------------------------------------------------------------
def test_mpl_nature_style_fonttype_and_save_clean_pdf(tmp_path: Path) -> None:
    matplotlib = pytest.importorskip("matplotlib")
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np

    style = _load("mpl_nature_style", MPL_STYLE)
    audit = _load("audit_figure_taste", AUDIT_FIG)

    style.apply_nature_rcparams()
    assert plt.rcParams["pdf.fonttype"] == 42
    assert plt.rcParams["ps.fonttype"] == 42

    # Positive: clean figure saves anonymous vector PDF + 300 DPI PNG and passes audit_figure
    x = np.linspace(0, 5, 20)
    fig, ax = plt.subplots(figsize=(style.W1_IN, 2.2), dpi=300)
    ax.plot(x, np.exp(-0.3 * x), color=style.get_color_card("science_steel")["ours"])
    ax.set_xlabel("Step $k$")
    ax.set_ylabel("Error")
    style.add_direct_label(ax, 3.2, 0.55, "Ours", color=style.get_color_card("science_steel")["ours"])
    fig.tight_layout()
    out_pdf = style.save_clean_pdf(fig, tmp_path / "clean_plot.pdf", png_dpi=300)
    assert out_pdf.is_file() and out_pdf.with_suffix(".png").is_file()
    raw = out_pdf.read_bytes()
    assert b"/Subtype /Type3" not in raw
    res = audit.audit_figure(out_pdf.with_suffix(".png"))
    assert res["status"] == "PASS", res["blocking_issues"]

    # Negative 1: overlapping labels raise AssertionError
    fig2, ax2 = plt.subplots(figsize=(style.W1_IN, 2.2), dpi=150)
    ax2.plot([0, 1], [0, 1])
    ax2.text(0.5, 0.5, "Method Alpha", fontsize=8)
    ax2.text(0.5, 0.5, "Method Beta", fontsize=8)
    with pytest.raises(AssertionError, match="Text overlap"):
        style.assert_no_text_overlaps(fig2, "overlap_demo")
    plt.close(fig2)

    # Negative 2: sub-7pt text raises AssertionError
    fig3, ax3 = plt.subplots(figsize=(style.W1_IN, 2.2), dpi=150)
    ax3.text(0.5, 0.5, "Tiny label", fontsize=6.0)
    with pytest.raises(AssertionError, match="legibility floor"):
        style.assert_no_text_overlaps(fig3, "tiny_demo")
    plt.close(fig3)

    # Negative 3: text spilling outside canvas raises AssertionError
    fig4, ax4 = plt.subplots(figsize=(style.W1_IN, 2.2), dpi=150)
    fig4.text(1.06, 0.5, "Off-canvas text", fontsize=8)
    with pytest.raises(AssertionError, match="spills outside figure canvas"):
        style.assert_no_text_overlaps(fig4, "spill_demo")
    plt.close(fig4)


# ---------------------------------------------------------------------------
# 3. PDF anonymity, Type 3, OS CJK fallback & venue squeeze hard gates
# ---------------------------------------------------------------------------
def test_pdf_hygiene_and_squeeze_gates_positive_and_negative(tmp_path: Path) -> None:
    la = _load("layout_audit", LAYOUT_AUDIT)
    audit = _load("audit_figure_taste", AUDIT_FIG)

    # Squeeze hacks: error on ICML, warning on arXiv
    tex_hack = tmp_path / "hack.tex"
    tex_hack.write_text(
        "\\documentclass{article}\n\\setlength{\\abovecaptionskip}{-2pt}\n\\setlength{\\textfloatsep}{2pt}\n"
        "\\begin{document}Hi\\end{document}\n",
        encoding="utf-8",
    )
    icml_f = la.scan_tex_sources([tex_hack], venue="icml", root=tmp_path)
    arxiv_f = la.scan_tex_sources([tex_hack], venue="arxiv", root=tmp_path)
    assert any(f["kind"] == "FLOAT_SKIP_HACK" and f["severity"] == "error" for f in icml_f)
    assert any(f["kind"] == "FLOAT_SKIP_HACK" and f["severity"] == "warning" for f in arxiv_f)

    # Clean PDF passes ICML hygiene
    clean_pdf = tmp_path / "clean.pdf"
    _write_simple_pdf(clean_pdf, "Clean English submission body.")
    assert la.audit_pdf_hygiene(clean_pdf, venue="icml") == []

    # Mutated PDF with Type 3, non-anonymous Author, host path, and OS CJK font fails on English ICML
    win_leak = b"C:" + b"\\Users\\alice\\paper.tex"
    dirty_pdf = tmp_path / "dirty_fig.pdf"
    dirty_pdf.write_bytes(
        b"%PDF-1.4\n/Type /Page\n/Type /Page\n/Subtype /Type3\n"
        b"/Author (Alice Researcher)\n/Creator (HeadlessChrome)\n"
        b"/BaseFont /MicrosoftYaHei\n(" + win_leak + b")\n%%EOF\n"
    )
    hygiene = la.audit_pdf_hygiene(dirty_pdf, venue="icml", expect_single_page=True)
    kinds = {f["kind"] for f in hygiene}
    assert {"PDF_MULTIPAGE", "PDF_TYPE3_FONT", "PDF_PATH_LEAK", "PDF_ANON_META", "PDF_LOCALE_FONT"} <= kinds

    # Positive exemption: allow_cjk=True clears PDF_LOCALE_FONT (Chinese manuscripts)
    zh_hygiene = la.audit_pdf_hygiene(dirty_pdf, venue="icml", allow_cjk=True)
    assert "PDF_LOCALE_FONT" not in {f["kind"] for f in zh_hygiene}

    # audit_figure_taste detects sibling PDF defects and respects --allow-cjk
    fig_png = tmp_path / "dirty_fig.png"
    _save_clean_png(fig_png)
    fig_res = audit.audit_figure(fig_png)
    assert fig_res["status"] == "FAIL"
    prefixes = {b.split(":", 1)[0] for b in fig_res["blocking_issues"]}
    assert {"multipage_pdf", "type3_font", "pdf_metadata_leak", "locale_font_leak"} <= prefixes
    fig_zh = audit.audit_figure(fig_png, allow_cjk=True)
    assert not any(b.startswith("locale_font_leak:") for b in fig_zh["blocking_issues"])

    # paper_gate_checks integrates figure PDF hygiene + layout squeeze/PDF checks
    sys.path.insert(0, str(PAPER_GATE_CHECKS.parent))
    pgc = _load("paper_gate_checks", PAPER_GATE_CHECKS)
    rep = pgc.Report()
    src = pgc.Src(tmp_path / "s1.tex", "body", "\\includegraphics{dirty_fig.pdf}\n", "")
    pgc.check_figures([src], {"venue": "icml", "main_tex": "main.tex"}, tmp_path, rep)
    assert any("Type 3" in e or "Author" in e or "CJK" in e for e in rep.errors)


# ---------------------------------------------------------------------------
# 4. Isolated blank-context review bundle (review_panel.py --blank-bundle)
# ---------------------------------------------------------------------------
def test_review_panel_blank_bundle_strips_comments_and_renders_pages(tmp_path: Path) -> None:
    rp = _load("review_panel", REVIEW_PANEL)

    (tmp_path / "sec1.tex").write_text(
        "% gate-sorry: secret internal note\n"
        "Accuracy reaches 95\\% on holdout. % inline author memo\n"
        "Line break \\\\ % trailing comment after double backslash\n",
        encoding="utf-8",
    )
    main_tex = tmp_path / "main.tex"
    main_tex.write_text(
        "% top secret draft comment\n\\input{sec1}\n",
        encoding="utf-8",
    )
    _write_simple_pdf(tmp_path / "main.pdf", "Rendered review page 1")

    bundle_out = tmp_path / "isolated_bundle"
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    proc = subprocess.run(
        [
            sys.executable, "-E", "-s", "-X", "utf8", "-B",
            str(REVIEW_PANEL), str(main_tex), "--blank-bundle", "--out-dir", str(bundle_out), "--dpi", "120",
        ],
        capture_output=True, text=True, encoding="utf-8", env=env, check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    info = json.loads(proc.stdout)
    paper_txt = Path(info["manuscript_file"]).read_text(encoding="utf-8")
    assert "95\\%" in paper_txt
    assert "Line break \\\\" in paper_txt
    assert "gate-sorry" not in paper_txt
    assert "inline author memo" not in paper_txt
    assert "top secret" not in paper_txt
    assert info["rendered_pages"] == 1
    assert (Path(info["pages_dir"]) / "page-01.png").is_file()

    # Negative: missing target returns exit code 1
    bad = subprocess.run(
        [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(REVIEW_PANEL), str(tmp_path / "missing.tex"), "--blank-bundle"],
        capture_output=True, text=True, encoding="utf-8", env=env, check=False,
    )
    assert bad.returncode != 0


# ---------------------------------------------------------------------------
# 5. BibTeX DBLP style formatter (verify_bib.py --format-dblp)
# ---------------------------------------------------------------------------
def test_verify_bib_format_dblp_positive_and_negative(tmp_path: Path) -> None:
    vb = _load("verify_bib", VERIFY_BIB)

    raw_bib = """
@inproceedings{icml_paper,
  author = {M\u00fcller, Hans and Doe, Jane},
  title = {{Fast BlueROV2 Control with PyTorch and 3D LoRA}},
  booktitle = {Proceedings of the 41st International Conference on Machine Learning},
  year = {2024}
}
@article{tmlr_paper,
  author = {Smith, Alice and others},
  title = {Scaling Laws for LLM Agents},
  journal = {Transactions on Machine Learning Research},
  eprint = {2401.12345},
  archivePrefix = {arXiv},
  year = {2025}
}
@article{preprint_paper,
  author = {Lee, Bob},
  title = {Open World Dynamics},
  journal = {arXiv preprint arXiv:2502.54321},
  year = {2025}
}
@inproceedings{custom_venue,
  author = {Chen, Wei},
  title = {Benchmarks for Custom Robotics},
  booktitle = {Workshop on Marine Autonomy},
  year = {2026}
}
"""
    entries = vb.parse_bibtex(raw_bib)
    assert len(entries) == 4

    class _FakeResolver:
        def arxiv(self, ident: str):
            return [{"title": "Scaling Laws for LLM Agents", "authors": ["Alice Smith", "Bob Jones", "Carol Wu"]}]

    formatted = vb.format_dblp_bibtex(entries, expand_arxiv_authors=True, resolver=_FakeResolver())
    assert r'author       = {Hans M{\"u}ller and' in formatted
    assert "Jane Doe}" in formatted
    assert "title        = {Fast {BlueROV2} Control with {PyTorch} and {3D} {LoRA}}" in formatted
    assert "booktitle    = {{ICML}}" in formatted
    assert "journal      = {Trans. Mach. Learn. Res.}" in formatted
    assert "volume       = {2025}" in formatted
    assert "Carol Wu}" in formatted
    assert "journal      = {CoRR}" in formatted
    assert "volume       = {abs/2502.54321}" in formatted
    # Unknown workshop preserved verbatim (zero false failure)
    assert "booktitle    = {Workshop on Marine Autonomy}" in formatted

    # CLI offline formatting succeeds cleanly
    in_bib = tmp_path / "in.bib"
    out_bib = tmp_path / "out.bib"
    in_bib.write_text(raw_bib, encoding="utf-8")
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    proc = subprocess.run(
        [
            sys.executable, "-E", "-s", "-X", "utf8", "-B",
            str(VERIFY_BIB), str(in_bib), "--format-dblp", "--no-verify", "--out", str(out_bib),
        ],
        capture_output=True, text=True, encoding="utf-8", env=env, check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert out_bib.is_file() and "{{ICML}}" in out_bib.read_text(encoding="utf-8")
