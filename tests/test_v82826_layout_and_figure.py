"""v8.28.26 dual positive & negative mutation tests for layout_audit and paper-figure-craft gates."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import fitz
import pytest

ROOT = Path(__file__).resolve().parents[1]
LATEX_SCRIPTS = ROOT / "skills" / "latex-typeset" / "scripts"
FIG_SCRIPTS = ROOT / "skills" / "paper-figure-craft" / "scripts"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _save_clean_png(path: Path, size: tuple[int, int] = (900, 560)) -> None:
    from PIL import Image, ImageDraw
    im = Image.new("RGB", size, (255, 255, 255))
    draw = ImageDraw.Draw(im)
    draw.rectangle([50, 45, size[0] - 50, size[1] - 45], outline=(0, 0, 0), width=2)
    draw.line([70, size[1] // 2, size[0] - 70, size[1] // 3], fill=(46, 107, 158), width=3)
    im.save(path)


def _make_pdf(path: Path, lines: list[str], *, width: float = 420, height: float = 220) -> Path:
    doc = fitz.open()
    pg = doc.new_page(width=width, height=height)
    y = 32.0
    for ln in lines:
        pg.insert_text((28, y), ln, fontsize=9.0)
        y += 18.0
    doc.save(path)
    doc.close()
    return path


# ---------------------------------------------------------------------------
# Part 1: rds/doc/layout.py
# ---------------------------------------------------------------------------
def test_discover_inputs_honors_paper_gate_and_skips_auxiliary_dirs(tmp_path: Path) -> None:
    la = _load("layout_audit", ROOT / "rds" / "doc" / "layout.py")

    # 1) paper_gate.json takes precedence over alphabetically earlier decoy files
    (tmp_path / "paper_gate.json").write_text(json.dumps({"main_tex": "main_conf.tex", "pdf": "main_conf.pdf"}), encoding="utf-8")
    (tmp_path / "main_conf.tex").write_text("\\documentclass{article}\\begin{document}ok\\end{document}\n", encoding="utf-8")
    (tmp_path / "main_conf.log").write_text("(./main_conf.tex)\n", encoding="utf-8")
    (tmp_path / "main_conf.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")
    (tmp_path / "bib.log").write_text("! Emergency stop\n", encoding="utf-8")
    (tmp_path / "main_en.log").write_text("! Emergency stop\n", encoding="utf-8")
    (tmp_path / "main_en.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")
    for sub in (".gate_backup", "sections_zh", "reviews"):
        d = tmp_path / sub
        d.mkdir()
        (d / "decoy.tex").write_text("\\vspace{-20pt}\\begin{figure}[H]\\end{figure}\n", encoding="utf-8")

    _root, texs, log_p, pdf_p = la._discover_inputs(tmp_path, None, None, None)
    assert texs == [tmp_path / "main_conf.tex"]
    assert log_p == tmp_path / "main_conf.log"
    assert pdf_p == tmp_path / "main_conf.pdf"
    assert la.scan_tex_sources(texs, venue="icml", root=tmp_path) == []

    # 2) Without paper_gate.json, main.tex matches main.log (not bib.log) and fallback skips aux dirs
    d2 = tmp_path / "no_cfg"
    d2.mkdir()
    (d2 / "main.tex").write_text("\\documentclass{article}\\begin{document}ok\\end{document}\n", encoding="utf-8")
    (d2 / "bib.log").write_text("bib\n", encoding="utf-8")
    (d2 / "main.log").write_text("(./main.tex)\n", encoding="utf-8")
    _, texs2, log2, _ = la._discover_inputs(d2, None, None, None)
    assert texs2 == [d2 / "main.tex"] and log2 == d2 / "main.log"

    # 3) Fragment-only dir still skips .gate_backup/sections_zh/reviews
    d3 = tmp_path / "frags"
    (d3 / "sections").mkdir(parents=True)
    (d3 / "sections" / "body.tex").write_text("clean text\n", encoding="utf-8")
    (d3 / "reviews").mkdir()
    (d3 / "reviews" / "bad.tex").write_text("\\vspace{-15pt}\n", encoding="utf-8")
    _, texs3, _, _ = la._discover_inputs(d3, None, None, None)
    assert [p.name for p in texs3] == ["body.tex"]


def test_parse_tex_log_never_returns_group_placeholder() -> None:
    la = _load("layout_audit", ROOT / "rds" / "doc" / "layout.py")
    log = "\n".join([
        "(./main.tex (./sections/experiments.tex (some nested group",
        "Underfull \\hbox (badness 10000) in paragraph at lines 10--15",
        "Overfull \\hbox (14.5pt too wide) in paragraph at lines 22--24",
        ")))",
    ])
    findings = la.parse_tex_log(log)
    assert len(findings) == 2
    assert all(f["file"] == "./sections/experiments.tex" for f in findings)


def test_acl_icml_geometry_zero_fp_and_negative_mutations(tmp_path: Path) -> None:
    la = _load("layout_audit", ROOT / "rds" / "doc" / "layout.py")
    assert la.VENUE_LIMITS["acl"] == 8

    # Positive: 8-page ACL [review] PDF + p9 running header (y<=60pt) + Limitations + References,
    # margin line numbers (x<44 & x>w-44), text inside figure image, tiny math frags, page numbers & display math.
    good = tmp_path / "acl_good.pdf"
    doc = fitz.open()
    for i in range(8):
        pg = doc.new_page(width=595, height=842)
        pg.insert_text((180, 50), "Anonymous Submission Running Header", fontsize=9)
        pg.insert_text((12, 200), f"{i * 40 + 1:03d}", fontsize=8)
        pg.insert_text((568, 200), f"{i * 40 + 44:03d}", fontsize=8)
        pg.insert_text((72, 120), "Clean two-column body text with no collision.", fontsize=10)
        pg.insert_text((310, 120), "Right column body text staying inside margins.", fontsize=10)
        if i % 2 == 0:
            pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 140, 90), False)
            pix.clear_with(210)
            pg.insert_image(fitz.Rect(72, 180, 212, 270), pixmap=pix)
            pg.insert_text((110, 220), "84", fontsize=8)  # text strictly inside figure image
            pg.insert_text((72, 286), f"Figure {i // 2 + 1}: Clean embedded figure.", fontsize=9)
        pg.insert_text((294, 800), str(i + 1), fontsize=11)  # bottom page number
        pg.insert_text((120, 755), "erank(h) = exp(x) (11)", fontsize=12)  # display math near bottom
    p9 = doc.new_page(width=595, height=842)
    p9.insert_text((180, 52), "Anonymous Submission Running Header", fontsize=9)  # y1 <= 60pt
    p9.insert_text((72, 78), "Limitations", fontsize=12)
    p9.insert_text((72, 102), "Our method has clear scope limits.", fontsize=10)
    p9.insert_text((310, 78), "References", fontsize=12)
    doc.save(good)
    doc.close()

    res_acl = la.audit_pdf(good, venue="acl")
    assert [f for f in res_acl if f["severity"] == "error"] == [], res_acl
    assert not any(f["kind"] == "ORPHAN" for f in res_acl), res_acl

    # Negative 1: Main body prose on p9 BEFORE Impact Statement -> PAGE_LIMIT on ICML
    over = tmp_path / "icml_over.pdf"
    doc2 = fitz.open()
    for i in range(8):
        pg = doc2.new_page(width=612, height=792)
        pg.insert_text((180, 50), "ICML Running Header", fontsize=9)
        pg.insert_text((60, 100), f"Main body page {i + 1} content.", fontsize=10)
    p9b = doc2.new_page(width=612, height=792)
    p9b.insert_text((180, 50), "ICML Running Header", fontsize=9)
    p9b.insert_text((60, 82), "Spilled conclusion paragraph exceeding eight pages.", fontsize=10)
    p9b.insert_text((60, 120), "Impact Statement", fontsize=12)
    doc2.save(over)
    doc2.close()
    assert any(f["kind"] == "PAGE_LIMIT" and f["severity"] == "error" for f in la.audit_pdf(over, venue="icml"))

    # Negative 2: Real margin breach + colliding prose/image + bottom orphan heading
    bad = tmp_path / "real_defects.pdf"
    doc3 = fitz.open()
    pg = doc3.new_page(width=595, height=842)
    pg.insert_text((6, 140), "Real left margin breach text", fontsize=10)
    pg.insert_text((72, 220), "Colliding body paragraph protruding over figure", fontsize=10)
    pix2 = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 100, 30), False)
    pix2.clear_with(200)
    pg.insert_image(fitz.Rect(72, 208, 172, 238), pixmap=pix2)
    pg.insert_text((72, 760), "3.2 Real Orphan Section Heading", fontsize=12)
    doc3.save(bad)
    doc3.close()
    bad_kinds = {f["kind"] for f in la.audit_pdf(bad, venue="acl")}
    assert {"MARGIN", "OVERLAP", "ORPHAN"} <= bad_kinds


def test_tex_scan_float_h_acl_caption_and_resizebox_tabular(tmp_path: Path) -> None:
    la = _load("layout_audit", ROOT / "rds" / "doc" / "layout.py")
    good_acl = tmp_path / "good_acl.tex"
    good_acl.write_text(
        "\\begin{figure}[!htbp]\\resizebox{\\linewidth}{!}{\\includegraphics{a.pdf}}\\caption{Ok}\\end{figure}\n"
        "\\begin{table}[htbp]\\begin{tabular}{lc}\\toprule a & b \\\\\\bottomrule\\end{tabular}\\caption{ACL bottom cap}\\end{table}\n",
        encoding="utf-8",
    )
    assert la.scan_tex_sources([good_acl], venue="acl") == []
    icml_cap = la.scan_tex_sources([good_acl], venue="icml")
    assert any(f["kind"] == "TABLE_CAPTION_BELOW" for f in icml_cap)
    assert not any(f["kind"] == "FLOAT_H_SPAM" for f in icml_cap)
    assert not any(f["kind"] == "SHRINK_RESIZEBOX" for f in icml_cap)

    bad = tmp_path / "bad_float_resize.tex"
    bad.write_text(
        "\\begin{figure}[H]\\end{figure}\n"
        "\\begin{figure}[h!]\\end{figure}\n"
        "\\begin{table}[h]\\resizebox{\\columnwidth}{!}{\\begin{tabular}{lc}a & b\\end{tabular}}\\end{table}\n",
        encoding="utf-8",
    )
    bf = la.scan_tex_sources([bad], venue="acl")
    assert sum(1 for f in bf if f["kind"] == "FLOAT_H_SPAM") == 3
    assert sum(1 for f in bf if f["kind"] == "SHRINK_RESIZEBOX") == 1


def test_advisory_hyphen_spam_and_spread_figure_void(tmp_path: Path) -> None:
    la = _load("layout_audit", ROOT / "rds" / "doc" / "layout.py")
    pdf = tmp_path / "dense_void.pdf"
    doc = fitz.open()
    for p_idx in range(4):
        pg = doc.new_page(width=595, height=842)
        for row in range(18):
            suffix = "-" if (p_idx == 0 and row < 16) else "."
            pg.insert_text((55, 80 + row * 16), f"Left column text line {row} hyphen{suffix}", fontsize=9.5)
            pg.insert_text((315, 80 + row * 16), f"Right column text line {row} normal.", fontsize=9.5)
    doc.save(pdf)
    doc.close()
    findings = la.audit_pdf(pdf, venue="acl")
    assert [f for f in findings if f["severity"] == "error"] == []
    assert any(f["kind"] == "HYPHEN-SPAM" and f["line"] == "p1" for f in findings)
    assert not any(f["kind"] == "HYPHEN-SPAM" and f["line"] == "p2" for f in findings)
    assert any(f["kind"] == "SPREAD-FIGURE-VOID" and f["line"] == "p1-p4" for f in findings)


# ---------------------------------------------------------------------------
# Part 2: skills/paper-figure-craft/
# ---------------------------------------------------------------------------
def test_smart_source_manifest_discovery_and_pdf_byte_dedup(tmp_path: Path) -> None:
    aft = _load("audit_figure_taste", ROOT / "rds" / "doc" / "fig_audit.py")

    # 1) Direct prefixed builder `make_<stem>.py` + `<stem>.manifest.json`
    figs = tmp_path / "figures"
    scripts = tmp_path / "scripts"
    figs.mkdir(); scripts.mkdir()
    img1 = figs / "phase_plot.png"
    _save_clean_png(img1)
    (figs / "make_phase_plot.py").write_text("apply_nature_rcparams()\nax.set_xlabel('Step')\n", encoding="utf-8")
    (figs / "phase_plot.manifest.json").write_text(json.dumps({
        "figure_id": "phase_plot", "eye_flow": "ltr",
        "panels": {"a": {"x": 0.05, "y": 0.1, "w": 0.4, "h": 0.8}, "b": {"x": 0.52, "y": 0.1, "w": 0.4, "h": 0.8}},
    }), encoding="utf-8")
    r1 = aft.audit_figure(img1)
    assert r1["source"] == str(figs / "make_phase_plot.py")
    assert r1["manifest"] == str(figs / "phase_plot.manifest.json")
    assert r1["status"] == "PASS", r1["blocking_issues"]

    # 2) Parent `scripts/build_<other>.py` referencing figure stem inside script
    img2 = figs / "scaling_curve.png"
    _save_clean_png(img2)
    (scripts / "build_fig3.py").write_text(
        "plt.rcParams['font.sans-serif'] = ['DejaVu Sans']\nfig.savefig('scaling_curve.png')\n", encoding="utf-8"
    )
    r2 = aft.audit_figure(img2)
    assert r2["source"] == str(scripts / "build_fig3.py")
    assert r2["status"] == "FAIL" and any(b.startswith("dejavu_font:") for b in r2["blocking_issues"])

    # 3) Deduplicated PDF byte check via render_html_svg SSOT
    bad_pdf = figs / "phase_plot.pdf"
    bad_pdf.write_bytes(b"%PDF-1.4\n/Type /Page\n/Type /Page\n/Subtype /Type3\n/Author (Bob)\n/BaseFont /SimSun\n%%EOF\n")
    iss = aft._inspect_pdf_bytes(bad_pdf)
    assert {"multipage_pdf", "type3_font", "pdf_metadata_leak", "locale_font_leak"} <= {i.split(":", 1)[0] for i in iss}
    assert not any(i.startswith("locale_font_leak:") for i in aft._inspect_pdf_bytes(bad_pdf, allow_cjk=True))


def test_eye_flow_hero_mass_html_font_median_and_diagram_word_budget(tmp_path: Path) -> None:
    aft = _load("audit_figure_taste", ROOT / "rds" / "doc" / "fig_audit.py")

    # Positive eye_flow cases
    ok_hero = {
        "eye_flow": "hero_left_stack_right",
        "panels": {
            "a": {"x": 0.05, "y": 0.10, "w": 0.50, "h": 0.80},
            "b": {"x": 0.62, "y": 0.10, "w": 0.33, "h": 0.36},
            "c": {"x": 0.62, "y": 0.54, "w": 0.33, "h": 0.36},
        },
    }
    assert aft._validate_manifest_layout(ok_hero) == []
    assert aft._validate_manifest_layout({"eye_flow": "ttb", "panels": {"a": {"x": 0.05, "y": 0.1, "w": 0.4, "h": 0.3}, "b": {"x": 0.05, "y": 0.5, "w": 0.4, "h": 0.3}}}) == []
    assert aft._validate_manifest_layout({"eye_flow": "z_pattern", "panels": {"a": {"x": 0.05, "y": 0.1, "w": 0.4, "h": 0.3}, "b": {"x": 0.55, "y": 0.1, "w": 0.4, "h": 0.3}, "c": {"x": 0.05, "y": 0.55, "w": 0.4, "h": 0.3}, "d": {"x": 0.55, "y": 0.55, "w": 0.4, "h": 0.3}}}) == []

    # Negative: Hero < 45% area + inverted right stack + broken ltr/z_pattern
    bad_hero = {
        "eye_flow": "hero_left_stack_right",
        "panels": {
            "a": {"x": 0.05, "y": 0.10, "w": 0.25, "h": 0.40},  # 0.10 / (0.10 + 0.16 + 0.16) = 23.8% < 45%
            "b": {"x": 0.45, "y": 0.55, "w": 0.40, "h": 0.40},
            "c": {"x": 0.45, "y": 0.10, "w": 0.40, "h": 0.40},  # sits above b!
        },
    }
    errs = aft._validate_manifest_layout(bad_hero)
    assert any(e.startswith("hero_mass_low:") for e in errs)
    assert any(e.startswith("eye_flow_violation:") for e in errs)
    assert any(e.startswith("eye_flow_violation:") for e in aft._validate_manifest_layout({"eye_flow": "ltr", "panels": {"a": {"x": 0.6, "y": 0.1, "w": 0.3, "h": 0.5}, "b": {"x": 0.1, "y": 0.1, "w": 0.3, "h": 0.5}}}))

    # Advisory HTML body-font median < 6.8pt & Type-I diagram word budget > 90 words
    img = tmp_path / "diag.png"
    _save_clean_png(img)
    verbose_words = " ".join(f"component{i} description" for i in range(55))
    html_bad = tmp_path / "diag.html"
    html_bad.write_text(
        f"<html><head><style>@page {{ size: 17.15cm 8cm; }} body {{ width: 486pt; font-size: 6.0pt; }}</style></head>"
        f"<body><svg viewBox='0 0 486 180'><text x='10' y='20' font-size='6.0'>{verbose_words}</text></svg></body></html>",
        encoding="utf-8",
    )
    r_bad = aft.audit_figure(img, source_path=html_bad)
    assert any(w.startswith("html_font_median_low:") for w in r_bad["warnings"]), r_bad["warnings"]
    assert any(w.startswith("diagram_word_budget:") for w in r_bad["warnings"]), r_bad["warnings"]

    html_ok = tmp_path / "diag_ok.html"
    html_ok.write_text(
        "<html><head><style>@page { size: 17.15cm 8cm; } body { width: 486pt; font-size: 7.8pt; }</style></head>"
        "<body><svg viewBox='0 0 486 180'><text x='10' y='20' font-size='8.0'>Input Encoder Core Output</text></svg></body></html>",
        encoding="utf-8",
    )
    r_ok = aft.audit_figure(img, source_path=html_ok)
    assert not any(w.startswith(("html_font_median_low:", "diagram_word_budget:")) for w in r_ok["warnings"])


def test_figure_to_caption_equation_and_manifest_parity_gate(tmp_path: Path) -> None:
    pvr = _load("pdf_visual_readability", ROOT / "rds" / "doc" / "pdf_visual.py")
    aft = _load("audit_figure_taste", ROOT / "rds" / "doc" / "fig_audit.py")

    (tmp_path / "sections").mkdir()
    (tmp_path / "figures").mkdir()
    (tmp_path / "main.tex").write_text("\\documentclass{article}\\begin{document}\\input{sections/method}\\end{document}\n", encoding="utf-8")
    (tmp_path / "sections" / "method.tex").write_text(
        "\\begin{figure*}[t]\\includegraphics{figures/arch.pdf}"
        "\\caption{\\textbf{Architecture.} (a) Macro loop. (b) Anchor update in Eq.~\\ref{eq:one}.}\\end{figure*}\n"
        "\\begin{equation}\\label{eq:one}\ns_{t+1} = x_0 + \\|x_0\\|_{\\mathrm{rms}} W_h \\mathrm{RMSNorm}(h_t),\n\\end{equation}\n",
        encoding="utf-8",
    )
    mf = tmp_path / "figures" / "arch.manifest.json"
    mf.write_text(json.dumps({"figure_id": "arch", "symbols": ["x_0", "h_t"], "headline_numbers": {"ratio": 4.37}}), encoding="utf-8")
    png = tmp_path / "figures" / "arch.png"
    _save_clean_png(png)

    # Positive: matching Eq. 1 LHS `s_{t+1}`, both panels `(a)` and `(b)`, symbols & number present
    pdf = _make_pdf(
        tmp_path / "figures" / "arch.pdf",
        ["(a) Macro Loop x0 ht", "(b) Anchor: st+1 = x0 + ||x0||rms Wh RMSNorm(ht) (Eq. 1)", "Drift ratio 4.37x"],
    )
    ok_p = pvr.check_figure_parity(pdf, manifest=json.loads(mf.read_text(encoding="utf-8")))
    assert ok_p["ok"] and ok_p["errors"] == [] and ok_p["warnings"] == [] and ok_p["equations_checked"] == 1

    # Negative: Eq. 1 LHS mismatch (`st` vs `s_{t+1}`) + missing panel `(b)` + missing manifest symbol/number
    _make_pdf(tmp_path / "figures" / "arch.pdf", ["(a) Macro Loop x0", "st = x0 + Wh RMSNorm(ht) (Eq. 1)"])
    mf.write_text(json.dumps({"figure_id": "arch", "symbols": ["x_0", "z_k"], "headline_numbers": {"ratio": 99.9}}), encoding="utf-8")
    res = aft.audit_figure(png)
    assert res["status"] == "FAIL"
    assert any(b.startswith("eq_parity_mismatch:") and "Eq. 1" in b for b in res["blocking_issues"]), res["blocking_issues"]
    assert any(b.startswith("panel_parity_mismatch:") and "(b)" in b for b in res["blocking_issues"]), res["blocking_issues"]
    assert any(w.startswith("manifest_symbol_missing:") for w in res["warnings"]), res["warnings"]
    assert any(w.startswith("manifest_number_missing:") for w in res["warnings"]), res["warnings"]


def test_skill_caps_cold_read_and_panel_isolation_contract() -> None:
    skill_md = ROOT / "skills" / "paper-figure-craft" / "SKILL.md"
    workflow_md = ROOT / "skills" / "paper-figure-craft" / "references" / "narrative-and-show-workflow.md"
    raw_skill = skill_md.read_text(encoding="utf-8-sig")
    raw_wf = workflow_md.read_text(encoding="utf-8-sig")

    assert len(raw_skill.encode("utf-8")) <= 2560
    assert len(skill_md.read_bytes()) <= 2560
    for phrase in ("3 rough layouts in one HTML page", "Quick brief before plotting", "Fix only the flagged panel in place"):
        assert phrase in raw_skill, f"missing human-lock phrase {phrase!r} in SKILL.md"
    for txt in (raw_skill, raw_wf):
        assert "PNG-only" in txt and "flash" in txt and ("3s" in txt.lower() or "3-second" in txt.lower())
    assert "Panel-Isolation" in raw_wf and "never redraw approved sibling panels" in raw_skill

    def _skill_loc(name: str) -> int:
        return sum(
            len(f.read_text(encoding="utf-8").splitlines())
            for f in (ROOT / "skills" / name).rglob("*")
            if f.is_file() and "__pycache__" not in str(f)
        )

    assert _skill_loc("latex-typeset") <= 950
    assert _skill_loc("paper-figure-craft") <= 2700


# ---------------------------------------------------------------------------
# Part 3: Astra R1 Fix Regression Tests (Dual Positive + Negative)
# ---------------------------------------------------------------------------
def test_r1_audit_figure_safety_boundary_hero_and_manifest_errors(tmp_path: Path) -> None:
    aft = _load("audit_figure_taste", ROOT / "rds" / "doc" / "fig_audit.py")

    figs, scripts = tmp_path / "figures", tmp_path / "scripts"
    figs.mkdir(); scripts.mkdir()
    img = figs / "fig1.png"
    _save_clean_png(img)

    # 1) Boundary matching in _discover_source: fig1 MUST NOT bind to make_fig10.py or make_fig1_v2.py
    (scripts / "make_fig10.py").write_text("fig.savefig('figures/fig10.png')\n", encoding="utf-8")
    (scripts / "make_fig1_v2.py").write_text("fig.savefig('figures/fig1_v2.png')\n", encoding="utf-8")
    assert aft._discover_source(img) is None

    builder = scripts / "make_fig1.py"
    builder.write_text("apply_nature_rcparams()\nfig.savefig('figures/fig1.png')\n", encoding="utf-8")
    assert aft._discover_source(img) == builder

    # Also verify non-direct boundary match works when stem is delimited by quotes/slashes/dots
    img_b = figs / "curve1.png"
    _save_clean_png(img_b)
    (scripts / "build_curve10.py").write_text("fig.savefig('curve10.png')\n", encoding="utf-8")
    assert aft._discover_source(img_b) is None
    b_all = scripts / "build_curves.py"
    b_all.write_text("apply_nature_rcparams()\nfig.savefig('figures/curve1.png')\n", encoding="utf-8")
    assert aft._discover_source(img_b) == b_all

    # 2) Auto-discovered builder & manifest + explicit --manifest protected against --json-out clobber
    auto_mf = figs / "fig1.manifest.json"
    auto_mf.write_text(json.dumps({"figure_id": "fig1", "eye_flow": "ltr", "panels": {"a": {"x": 0.05, "y": 0.1, "w": 0.4, "h": 0.8}, "b": {"x": 0.55, "y": 0.1, "w": 0.4, "h": 0.8}}}), encoding="utf-8")
    custom_mf = tmp_path / "custom_manifest.json"
    custom_mf.write_text(json.dumps({"figure_id": "fig1"}), encoding="utf-8")

    for target_p, extra in (
        (builder, []),
        (auto_mf, []),
        (custom_mf, ["--manifest", str(custom_mf)]),
    ):
        before = target_p.read_bytes()
        try:
            rc = __import__('rds.doc.cli', fromlist=['main_fig']).main_fig([str(img), *extra, "--json-out", str(target_p)])
        except SystemExit as exc:
            rc = exc.code
        assert rc == 2 and target_p.read_bytes() == before

    # Positive: safe --json-out succeeds and writes valid JSON
    safe_out = tmp_path / "audit_out.json"
    assert __import__('rds.doc.cli', fromlist=['main_fig']).main_fig([str(img), "--json-out", str(safe_out)]) == 0
    assert json.loads(safe_out.read_text(encoding="utf-8"))[0]["status"] == "PASS"

    # 3) Consistent hero selection in hero_left_stack_right (explicit hero=True at index != 0)
    ok_nonfirst_hero = {
        "eye_flow": "hero_left_stack_right",
        "panels": {
            "top_right": {"x": 0.62, "y": 0.10, "w": 0.33, "h": 0.36},
            "main_hero": {"x": 0.05, "y": 0.10, "w": 0.50, "h": 0.80, "hero": True},
            "bot_right": {"x": 0.62, "y": 0.54, "w": 0.33, "h": 0.36},
        },
    }
    assert aft._validate_manifest_layout(ok_nonfirst_hero) == []

    bad_nonfirst_hero = {
        "eye_flow": "hero_left_stack_right",
        "panels": {
            "left_small": {"x": 0.05, "y": 0.10, "w": 0.25, "h": 0.35},
            "right_hero": {"x": 0.40, "y": 0.10, "w": 0.55, "h": 0.80, "hero": True},
        },
    }
    bad_errs = aft._validate_manifest_layout(bad_nonfirst_hero)
    assert any(e.startswith("eye_flow_violation:") and "right_hero" in e for e in bad_errs), bad_errs

    # 4) Explicit malformed / non-dict / missing --manifest raises explicit error (never silently degrades to None)
    malformed_mf = tmp_path / "bad_manifest.json"
    malformed_mf.write_text("{not valid json", encoding="utf-8")
    list_mf = tmp_path / "list_manifest.json"
    list_mf.write_text("[1, 2, 3]", encoding="utf-8")

    with pytest.raises(ValueError, match="invalid --manifest"):
        aft.audit_figure(img, manifest_path=malformed_mf)
    with pytest.raises(ValueError, match="must be an object"):
        aft.audit_figure(img, manifest_path=list_mf)
    with pytest.raises(FileNotFoundError, match="--manifest"):
        aft.audit_figure(img, manifest_path=tmp_path / "missing_manifest.json")
    with pytest.raises(SystemExit) as exc_mf:
        __import__('rds.doc.cli', fromlist=['main_fig']).main_fig([str(img), "--manifest", str(malformed_mf)])
    assert exc_mf.value.code == 2


def test_r1_parity_eq_envs_nested_order_unknown_pdf_panels_and_sign(tmp_path: Path) -> None:
    pvr = _load("pdf_visual_readability", ROOT / "rds" / "doc" / "pdf_visual.py")

    (tmp_path / "sections").mkdir()
    (tmp_path / "figures").mkdir()
    # Interleaved \input / main.tex / \include in document order + gather/multline/flalign + nested bmatrix/cases/split + unnumbered align*
    (tmp_path / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\n"
        "\\input {sections/s1}\n"
        "\\begin{multline}\n"
        "m_t \\\\\n"
        "= x_0 + c\n"
        "\\end{multline}\n"
        "\\include {sections/s2}\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    (tmp_path / "sections" / "s1.tex").write_text(
        "\\begin{gather}\n"
        "A = \\begin{bmatrix} 1 & 2 \\\\ 3 & 4 \\end{bmatrix} \\\\\n"
        "B = \\begin{pmatrix} 5 \\\\ 6 \\end{pmatrix}\n"
        "\\end{gather}\n"
        "\\begin{align*} u &= v \\\\ w &= z \\end{align*}\n",
        encoding="utf-8",
    )
    (tmp_path / "sections" / "s2.tex").write_text(
        "\\begin{flalign}\n"
        "C &= \\begin{cases} x & x > 0 \\\\ 0 & \\text{else} \\end{cases} &\n"
        "\\end{flalign}\n"
        "\\begin{align}\n"
        "\\begin{split} D &= e \\\\ &= f \\end{split}\n"
        "\\end{align}\n",
        encoding="utf-8",
    )

    # Positive: exact document-order numbering Eq. 1=A, Eq. 2=B, Eq. 3=m_t, Eq. 4=C, Eq. 5=D
    ok_pdf = _make_pdf(
        tmp_path / "figures" / "eq_ok.pdf",
        [
            "A = mat (Eq. 1)",
            "B = vec (Eq. 2)",
            "mt = x0 + c (Eq. 3)",
            "C = cases (Eq. 4)",
            "D = f (Eq. 5)",
        ],
    )
    res_ok = pvr.check_figure_parity(ok_pdf, tex_root=tmp_path)
    assert res_ok["ok"] and res_ok["errors"] == [] and res_ok["equations_checked"] == 5, res_ok

    # Negative: wrong LHS on Eq. 3 (document-order multline) + out-of-range Eq. 99
    bad_eq_pdf = _make_pdf(
        tmp_path / "figures" / "eq_bad.pdf",
        ["wrong_lhs = x0 + c (Eq. 3)", "See Eq. 99 for details"],
    )
    res_bad_eq = pvr.check_figure_parity(bad_eq_pdf, tex_root=tmp_path)
    assert not res_bad_eq["ok"]
    assert any(e.startswith("eq_parity_mismatch:") and "Eq. 3" in e for e in res_bad_eq["errors"]), res_bad_eq
    assert any(e.startswith("eq_parity_unknown:") and "Eq. 99" in e for e in res_bad_eq["errors"]), res_bad_eq

    # Negative: missing PDF and unreadable corrupt PDF MUST return ok=False (never silently ok=True)
    res_missing = pvr.check_figure_parity(tmp_path / "figures" / "does_not_exist.pdf", tex_root=tmp_path)
    assert not res_missing["ok"] and any(e.startswith("figure_pdf_missing:") for e in res_missing["errors"])
    corrupt_pdf = tmp_path / "figures" / "corrupt.pdf"
    corrupt_pdf.write_bytes(b"not a valid pdf")
    res_corrupt = pvr.check_figure_parity(corrupt_pdf, tex_root=tmp_path)
    assert not res_corrupt["ok"] and any(e.startswith("figure_pdf_unreadable:") for e in res_corrupt["errors"])

    # Panel-letter tightening: standalone English "A"/"a" MUST NOT satisfy panel (a), while (A) / Panel a pass
    cap_ab = "(a) Overview of method. (b) Ablation results."
    res_article_fp = pvr.check_figure_parity(
        caption_tex=cap_ab,
        fig_text="A baseline model using a linear probe without panel marker.\n(b) Ablation results",
    )
    assert not res_article_fp["ok"]
    assert any(e.startswith("panel_parity_mismatch:") and "(a)" in e for e in res_article_fp["errors"]), res_article_fp

    for good_panel_txt in (
        "(A) Overview of method.\n(B) Ablation results.",
        "Panel a: Overview of method.\nPanel b: Ablation results.",
        "a Overview of method\nb Ablation results",
    ):
        rp = pvr.check_figure_parity(caption_tex=cap_ab, fig_text=good_panel_txt)
        assert rp["ok"] and rp["errors"] == [], (good_panel_txt, rp)

    # Headline number sign preservation: +2.0 != -2.0 (and Unicode minus −3.5 matches -3.5)
    mf = {"headline_numbers": {"gain": 2.0, "drop": -3.5}}
    res_sign_flip = pvr.check_figure_parity(manifest=mf, fig_text="Observed delta -2.0 and +3.5 across seeds")
    assert len([w for w in res_sign_flip["warnings"] if w.startswith("manifest_number_missing:")]) == 2, res_sign_flip
    res_sign_ok = pvr.check_figure_parity(manifest=mf, fig_text="Observed delta +2.0 and \u22123.5 across seeds")
    assert res_sign_ok["warnings"] == [], res_sign_ok


def test_r1_compose_hybrid_collision_free_panel_prefixes(tmp_path: Path) -> None:
    chf = _load("compose_hybrid_figure", ROOT / "rds" / "doc" / "fig_render.py")
    svg_body = '<defs><clipPath id="clip0"><rect width="10" height="10"/></clipPath></defs><g clip-path="url(#clip0)"/>'
    out_dash = chf._namespace_svg_ids(svg_body, "p_a-b")
    out_under = chf._namespace_svg_ids(svg_body, "p_a_b")
    out_escaped = chf._namespace_svg_ids(svg_body, "p_a_x2d_b")

    ids = [
        (m[0] if isinstance(m, tuple) else m)
        for m in (
            next(iter(chf._ID_DECL_ANY_RE.findall(out_dash))),
            next(iter(chf._ID_DECL_ANY_RE.findall(out_under))),
            next(iter(chf._ID_DECL_ANY_RE.findall(out_escaped))),
        )
    ]
    assert len(set(ids)) == 3, f"panel prefixes collided: {ids}"
    assert out_under.count(f'id="{ids[1]}"') == 1 and f'url(#{ids[1]})' in out_under
    assert f'url(#{ids[0]})' in out_dash and f'url(#{ids[2]})' in out_escaped


def test_r1_render_html_svg_checks_fitz_before_writing_artifacts(tmp_path: Path, monkeypatch) -> None:
    rhs = _load("render_html_svg", ROOT / "rds" / "doc" / "fig_render.py")
    out_pdf = tmp_path / "nested" / "fig.pdf"
    browser_called = {"n": 0}

    monkeypatch.setattr(rhs, "measure_and_verify_html", lambda *a, **k: (browser_called.__setitem__("n", browser_called["n"] + 1) or 4.0))
    monkeypatch.setattr(rhs, "_run_browser", lambda *a, **k: (_ for _ in ()).throw(AssertionError("browser must not run when fitz is missing")))

    # Negative: missing fitz with png_dpi raises ImportError BEFORE creating dirs/PDF/PNG
    monkeypatch.setitem(sys.modules, "fitz", None)
    with pytest.raises(ImportError, match="PyMuPDF"):
        rhs.render_html_pdf(lambda h: f"<html><body>{h}</body></html>", out_pdf, png_dpi=150)
    assert browser_called["n"] == 0
    assert not out_pdf.exists() and not out_pdf.with_suffix(".png").exists() and not out_pdf.parent.exists()

    # Positive: PDF-only mode (png_dpi=None) works cleanly even when fitz is unavailable
    sample_pdf = b"%PDF-1.4\n1 0 obj<< /Type /Page >>endobj\n/Creator (HeadlessChrome)\n%%EOF\n"

    def _fake_browser(args, tdp, browser=None):
        for a in args:
            if a.startswith("--print-to-pdf="):
                Path(a.split("=", 1)[1]).write_bytes(sample_pdf)

    monkeypatch.setattr(rhs, "_run_browser", _fake_browser)
    res = rhs.render_html_pdf(lambda h: f"<html><body>{h}</body></html>", out_pdf, png_dpi=None)
    assert out_pdf.is_file() and res["png"] is None and b"HeadlessChrome" not in out_pdf.read_bytes()


def test_r1_layout_audit_whitespace_input_and_midpaper_limitations(tmp_path: Path) -> None:
    la = _load("layout_audit", ROOT / "rds" / "doc" / "layout.py")

    # 1) Whitespace in \input {foo} / \include {bar} expansion
    (tmp_path / "sec").mkdir()
    (tmp_path / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\n"
        "\\input {sec/clean}\n"
        "\\include   {sec/hack}\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    (tmp_path / "sec" / "clean.tex").write_text("Clean body text with accuracy 91.2.\n", encoding="utf-8")
    (tmp_path / "sec" / "hack.tex").write_text("\\vspace{-10pt}\nCompressed paragraph.\n", encoding="utf-8")

    expanded = la._expand_tex_inputs([tmp_path / "main.tex"], root=tmp_path)
    assert [p.name for p in expanded] == ["main.tex", "clean.tex", "hack.tex"]
    findings_tex = la.scan_tex_sources([tmp_path / "main.tex"], venue="icml", root=tmp_path)
    assert any(f["kind"] == "NEGATIVE_VSPACE_HACK" and f["file"] == "sec/hack.tex" for f in findings_tex)
    assert "sec/clean.tex" in la.extract_prose_fingerprint([tmp_path / "main.tex"], root=tmp_path)

    # 2) Negative: mid-paper Limitations on p6 followed by numbered main \section (6 Conclusion) on p7..p9 + p10 References -> PAGE_LIMIT on ACL/ICML (limit 8)
    mid_lim = tmp_path / "mid_limitations.pdf"
    doc = fitz.open()
    for i in range(9):
        pg = doc.new_page(width=595, height=842)
        if i == 5:
            pg.insert_text((72, 90), "Limitations", fontsize=12)
            pg.insert_text((72, 115), "Mid-paper scope discussion before final experiments.", fontsize=10)
        elif i == 6:
            pg.insert_text((72, 90), "6 Conclusion", fontsize=12)
            pg.insert_text((72, 115), "Main body resumes on page 7 and continues through page 9.", fontsize=10)
        else:
            pg.insert_text((72, 90), f"Main body page {i + 1} content.", fontsize=10)
    p10 = doc.new_page(width=595, height=842)
    p10.insert_text((72, 90), "References", fontsize=12)
    doc.save(mid_lim); doc.close()

    res_acl_bad = la.audit_pdf(mid_lim, venue="acl")
    assert any(f["kind"] == "PAGE_LIMIT" and f["severity"] == "error" and "9 pages" in f["message"] for f in res_acl_bad), res_acl_bad

    # 3) Positive: post-body ACL Limitations on p9 (even with numbered bullet list) + p10 References -> 8 main pages, PASS on ACL
    post_lim = tmp_path / "post_limitations.pdf"
    doc2 = fitz.open()
    for i in range(8):
        pg = doc2.new_page(width=595, height=842)
        pg.insert_text((72, 90), f"Main body page {i + 1} content.", fontsize=10)
    p9 = doc2.new_page(width=595, height=842)
    p9.insert_text((72, 90), "Limitations", fontsize=12)
    p9.insert_text((72, 115), "1. Our evaluation assumes static benchmarks.", fontsize=10)
    p9.insert_text((72, 135), "2. Multilingual transfer remains future work.", fontsize=10)
    p10b = doc2.new_page(width=595, height=842)
    p10b.insert_text((72, 90), "References", fontsize=12)
    doc2.save(post_lim); doc2.close()

    res_acl_ok = la.audit_pdf(post_lim, venue="acl")
    assert not any(f["kind"] == "PAGE_LIMIT" for f in res_acl_ok), res_acl_ok


# ---------------------------------------------------------------------------
# Part 4: Astra R2 Fix Regression Tests (Dual Positive + Negative)
# ---------------------------------------------------------------------------
def test_r2_pdf_visual_readability_expansion_macro_containment_and_cycles(tmp_path: Path) -> None:
    pvr = _load("pdf_visual_readability", ROOT / "rds" / "doc" / "pdf_visual.py")

    paper = tmp_path / "paper"
    (paper / "sections").mkdir(parents=True)
    (paper / "figures").mkdir(parents=True)
    # Outside-root files and non-.tex file inside root that MUST NEVER be expanded
    (tmp_path / "outside.tex").write_text("\\begin{equation} leak = 99 \\end{equation}\n", encoding="utf-8")
    (paper / "secret.txt").write_text("\\begin{equation} txt_leak = 88 \\end{equation}\n", encoding="utf-8")
    (paper / "sections" / "real.tex").write_text("\\begin{equation} y_t = W x_t \\end{equation}\n", encoding="utf-8")
    (paper / "sections" / "shared.tex").write_text("\\begin{equation} z_k = f(z_{k-1}) \\end{equation}\n", encoding="utf-8")
    (paper / "paper_gate.json").write_text(json.dumps({"main_tex": "../outside.tex"}), encoding="utf-8")
    outside_abs = (tmp_path / "outside.tex").as_posix()
    (paper / "main.tex").write_text(
        "\\documentclass{article}\n"
        "\\newcommand{\\unused}{\\input{sections/real}\\begin{equation} fake = 1 \\end{equation}}\n"
        "\\def\\unuseddef#1{\\input{sections/shared}}\n"
        "\\begin{document}\n"
        "\\input{../outside}\n"
        f"\\input{{{outside_abs}}}\n"
        "\\input{secret.txt}\n"
        "\\input{sections/real}\n"
        "\\input{sections/shared}\n"
        "\\input{sections/shared}\n"
        "\\end{document}\n",
        encoding="utf-8",
    )

    expanded = pvr._expand_paper_tex(paper)
    assert "leak" not in expanded and "txt_leak" not in expanded and "fake" not in expanded
    assert expanded.count("y_t = W x_t") == 1
    assert expanded.count("z_k = f(z_{k-1})") == 2

    # Positive: Eq. 1 = y_t (real.tex), Eq. 2 = z_k (1st shared), Eq. 3 = z_k (2nd shared)
    ok_pdf = _make_pdf(
        paper / "figures" / "ok.pdf",
        ["yt = W xt (Eq. 1)", "zk = f(zk-1) (Eq. 2)", "zk = f(zk-1) (Eq. 3)"],
    )
    res_ok = pvr.check_figure_parity(ok_pdf, tex_root=paper)
    assert res_ok["ok"] and res_ok["errors"] == [] and res_ok["equations_checked"] == 3, res_ok

    # Negative: wrong LHS on Eq. 3 (repeated \input) is caught
    bad_pdf = _make_pdf(paper / "figures" / "bad.pdf", ["wrong = f(zk-1) (Eq. 3)"])
    res_bad = pvr.check_figure_parity(bad_pdf, tex_root=paper)
    assert not res_bad["ok"] and any("Eq. 3" in e for e in res_bad["errors"]), res_bad

    # Cycle safety: mutual \input cycle terminates cleanly without RecursionError
    cyc = tmp_path / "cycle_paper"
    cyc.mkdir()
    (cyc / "main.tex").write_text("\\documentclass{article}\\begin{document}\\input{a}\\end{document}\n", encoding="utf-8")
    (cyc / "a.tex").write_text("A \\input{b}\n", encoding="utf-8")
    (cyc / "b.tex").write_text("B \\input{a}\n", encoding="utf-8")
    cyc_exp = pvr._expand_paper_tex(cyc)
    assert "A" in cyc_exp and "B" in cyc_exp


def test_r2_pdf_visual_readability_eq_boundary_alignat_and_sign(tmp_path: Path) -> None:
    pvr = _load("pdf_visual_readability", ROOT / "rds" / "doc" / "pdf_visual.py")

    (tmp_path / "figures").mkdir()
    (tmp_path / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\n"
        "\\begin{alignat*}{2}\n"
        "u &= 1 & v &= 2\n"
        "\\end{alignat*}\n"
        "\\begin{alignat}{2}\n"
        "s_{t+1} &= x_0 & \\quad &\\text{anchor} \\\\\n"
        "h_t &= W s_t & &\\text{state}\n"
        "\\end{alignat}\n"
        "\\end{document}\n",
        encoding="utf-8",
    )

    # Positive (M-R2-10): "Seq. 1" / "Freq. 2" / "subequation 9" NEVER match as Eq. N; real alignat Eq. 1 & 2 pass
    res_seq = pvr.check_figure_parity(
        tex_root=tmp_path,
        fig_text="Seq. 1 length = 128; Freq. 9 = 0.5; subequation 99 = ok",
    )
    assert res_seq["ok"] and res_seq["errors"] == [] and res_seq["equations_checked"] == 0, res_seq

    res_alignat_ok = pvr.check_figure_parity(
        tex_root=tmp_path,
        fig_text="st+1 = x0 (Eq. 1)\nht = W st (Equation 2)",
    )
    assert res_alignat_ok["ok"] and res_alignat_ok["errors"] == [] and res_alignat_ok["equations_checked"] == 2, res_alignat_ok

    # Negative (M-R2-10): alignat Eq. 1 LHS mismatch and out-of-range Eq. 3 (since alignat* is unnumbered) are caught
    res_alignat_bad = pvr.check_figure_parity(
        tex_root=tmp_path,
        fig_text="wrong = x0 (Eq. 1)\nSee Eq. 3",
    )
    assert not res_alignat_bad["ok"]
    assert any(e.startswith("eq_parity_mismatch:") and "Eq. 1" in e for e in res_alignat_bad["errors"]), res_alignat_bad
    assert any(e.startswith("eq_parity_unknown:") and "Eq. 3" in e for e in res_alignat_bad["errors"]), res_alignat_bad

    # M-R2-11: Explicit sign agreement on small non-zero headline numbers (+0.005 MUST NOT match -0.005 or 0.000)
    res_pos_flip = pvr.check_figure_parity(manifest={"headline_numbers": {"gain": 0.005}}, fig_text="Observed delta -0.005 across runs")
    assert len([w for w in res_pos_flip["warnings"] if w.startswith("manifest_number_missing:")]) == 1, res_pos_flip
    res_neg_flip = pvr.check_figure_parity(manifest={"headline_numbers": {"loss": -0.005}}, fig_text="Observed delta +0.005 across runs")
    assert len([w for w in res_neg_flip["warnings"] if w.startswith("manifest_number_missing:")]) == 1, res_neg_flip

    res_zero_miss = pvr.check_figure_parity(manifest={"headline_numbers": {"gain": 0.005}}, fig_text="Observed delta 0.000 across runs")
    assert len([w for w in res_zero_miss["warnings"] if w.startswith("manifest_number_missing:")]) == 1, res_zero_miss

    # Positive (M-R2-11): matching signs (+0.005, Unicode minus −0.005, and exact 0.0) pass cleanly
    res_ok_small = pvr.check_figure_parity(
        manifest={"headline_numbers": {"gain": 0.005, "loss": -0.005, "zero": 0.0}},
        fig_text="Observed delta +0.005, \u22120.005, and 0.00",
    )
    assert res_ok_small["warnings"] == [], res_ok_small


def test_r2_audit_figure_taste_hyphen_boundary_and_area_ratio(tmp_path: Path) -> None:
    aft = _load("audit_figure_taste", ROOT / "rds" / "doc" / "fig_audit.py")

    figs, scripts = tmp_path / "figures", tmp_path / "scripts"
    figs.mkdir(); scripts.mkdir()
    img2 = figs / "fig2.png"
    img2_alt = figs / "fig2-alt.png"
    _save_clean_png(img2); _save_clean_png(img2_alt)

    # Negative (M-R2-12): fig2 MUST NOT bind to builder referencing fig2-alt.pdf or alt-fig2.pdf
    alt_builder = scripts / "make_variants.py"
    alt_builder.write_text("fig.savefig('figures/fig2-alt.pdf')\nfig.savefig('figures/alt-fig2.pdf')\n", encoding="utf-8")
    assert aft._discover_source(img2) is None
    # Positive: fig2-alt DOES bind to alt_builder, and fig2 binds once exact fig2.pdf reference exists
    assert aft._discover_source(img2_alt) == alt_builder
    exact_builder = scripts / "make_main_figs.py"
    exact_builder.write_text("apply_nature_rcparams()\nfig.savefig('figures/fig2.pdf')\n", encoding="utf-8")
    assert aft._discover_source(img2) == exact_builder

    # Negative (M-R2-12): non-numeric area_ratio (None/bool/str/list/dict/negative) emits clean error instead of TypeError
    for bad_val in (None, True, False, "0.6", [0.6], {"v": 0.6}, -0.2):
        mf = {"eye_flow": "ltr", "panels": {"a": {"cx": 0.2, "cy": 0.5, "area_ratio": bad_val}, "b": {"cx": 0.7, "cy": 0.5, "area_ratio": 0.4}}}
        errs = aft._validate_manifest_layout(mf)
        assert any(e.startswith("invalid_manifest_area_ratio:") for e in errs), (bad_val, errs)

    assert any(e.startswith("invalid_manifest_area_ratio:") for e in aft._validate_manifest_layout({"hero_area_ratio": "0.6"}))
    assert any(e.startswith("invalid_manifest_area_ratio:") for e in aft._validate_manifest_layout({"hero_area_ratio": True}))

    # End-to-end audit_figure returns FAIL cleanly (never raises TypeError) on invalid manifest area_ratio
    bad_mf_p = figs / "bad_ar.manifest.json"
    bad_mf_p.write_text(json.dumps({"panels": {"a": {"cx": 0.2, "cy": 0.5, "area_ratio": {"bad": 1}}}}), encoding="utf-8")
    res_fail = aft.audit_figure(img2, manifest_path=bad_mf_p)
    assert res_fail["status"] == "FAIL" and any(b.startswith("invalid_manifest_area_ratio:") for b in res_fail["blocking_issues"])

    # Positive (M-R2-12): valid numeric int/float area_ratio passes cleanly
    ok_mf = {"eye_flow": "hero_left_stack_right", "panels": {"a": {"cx": 0.25, "cy": 0.5, "area_ratio": 0.6, "hero": True}, "b": {"cx": 0.75, "cy": 0.25, "area_ratio": 0.2}, "c": {"cx": 0.75, "cy": 0.75, "area_ratio": 0.2}}}
    assert aft._validate_manifest_layout(ok_mf) == []
    assert aft._validate_manifest_layout({"hero_area_ratio": 0.55}) == []


def test_r2_layout_audit_relpath_pdf_fallback_unnum_conclusion_and_containment(tmp_path: Path) -> None:
    la = _load("layout_audit", ROOT / "rds" / "doc" / "layout.py")

    # 1) M-R2-04 + M-R2-15: paper-relative POSIX paths (distinguishing identical basenames) + root containment & .tex suffix
    paper = tmp_path / "paper"
    (paper / "sec1").mkdir(parents=True)
    (paper / "sec2").mkdir(parents=True)
    (tmp_path / "outside.tex").write_text("\\vspace{-20pt}\n", encoding="utf-8")
    (paper / "notes.txt").write_text("\\vspace{-20pt}\n", encoding="utf-8")
    out_abs = (tmp_path / "outside.tex").as_posix()
    (paper / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\n"
        "\\input{../outside}\n"
        f"\\input{{{out_abs}}}\n"
        "\\input{notes.txt}\n"
        "\\input{sec1/tables}\n"
        "\\input{sec2/tables}\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    tbl_tex = "\\vspace{-10pt}\n\\begin{table}[t]\\resizebox{\\linewidth}{!}{\\begin{tabular}{lc}a & b\\end{tabular}}\\end{table}\n"
    (paper / "sec1" / "tables.tex").write_text(tbl_tex, encoding="utf-8")
    (paper / "sec2" / "tables.tex").write_text(tbl_tex, encoding="utf-8")

    exp = la._expand_tex_inputs([paper / "main.tex"], root=paper)
    exp_rels = [la._rel_posix(p, paper) for p in exp]
    assert exp_rels == ["main.tex", "sec1/tables.tex", "sec2/tables.tex"]

    tex_findings = la.scan_tex_sources([paper / "main.tex"], venue="icml", root=paper)
    vs_files = sorted(f["file"] for f in tex_findings if f["kind"] == "NEGATIVE_VSPACE_HACK")
    rb_files = sorted(f["file"] for f in tex_findings if f["kind"] == "SHRINK_RESIZEBOX")
    assert vs_files == ["sec1/tables.tex", "sec2/tables.tex"]
    assert rb_files == ["sec1/tables.tex", "sec2/tables.tex"]

    # 2) M-R2-06: _discover_inputs MUST NOT fall back to unrelated figure or wrong-stem PDF when main PDF is missing
    d_miss = tmp_path / "missing_main_pdf"
    (d_miss / "figures").mkdir(parents=True)
    (d_miss / "paper_gate.json").write_text(json.dumps({"main_tex": "main_conf.tex", "pdf": "main_conf.pdf"}), encoding="utf-8")
    (d_miss / "main_conf.tex").write_text("\\documentclass{article}\\begin{document}ok\\end{document}\n", encoding="utf-8")
    (d_miss / "fig1.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")
    (d_miss / "other.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")
    (d_miss / "figures" / "fig2.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")
    _, _, _, pdf_miss1 = la._discover_inputs(d_miss, None, None, None)
    assert pdf_miss1 is None

    # Same when paper_gate.json omits "pdf" and main_conf.pdf is missing
    (d_miss / "paper_gate.json").write_text(json.dumps({"main_tex": "main_conf.tex"}), encoding="utf-8")
    _, _, _, pdf_miss2 = la._discover_inputs(d_miss, None, None, None)
    assert pdf_miss2 is None

    # Positive: once configured PDF exists in nested build/ dir, it is discovered and findings preserve relative POSIX path
    (d_miss / "build").mkdir()
    built_pdf = _make_pdf(d_miss / "build" / "main_conf.pdf", ["1. Intro"])
    (d_miss / "paper_gate.json").write_text(json.dumps({"main_tex": "main_conf.tex", "pdf": "build/main_conf.pdf"}), encoding="utf-8")
    _, _, _, pdf_found = la._discover_inputs(d_miss, None, None, None)
    assert pdf_found == built_pdf
    bad_rel_pdf = d_miss / "build" / "bad_margin.pdf"
    doc_m = fitz.open()
    pg_m = doc_m.new_page(width=595, height=842)
    pg_m.insert_text((4, 140), "Margin breach", fontsize=10)
    doc_m.save(bad_rel_pdf); doc_m.close()
    rel_findings = la.audit_pdf(bad_rel_pdf, venue="acl", root=d_miss)
    assert any(f["kind"] == "MARGIN" and f["file"] == "build/bad_margin.pdf" for f in rel_findings), rel_findings

    # 3) M-R2-09: Unnumbered Conclusion after mid-paper Limitations resumes PAGE_LIMIT counting
    unnum_bad = tmp_path / "mid_lim_unnum_conclusion.pdf"
    doc_u = fitz.open()
    for i in range(9):
        pg = doc_u.new_page(width=595, height=842)
        if i == 5:
            pg.insert_text((72, 90), "Limitations", fontsize=12)
            pg.insert_text((72, 115), "Mid-paper scope constraints.", fontsize=10)
        elif i == 6:
            pg.insert_text((72, 90), "Conclusion", fontsize=12)
            pg.insert_text((72, 115), "Unnumbered conclusion resumes main body through page 9.", fontsize=10)
        else:
            pg.insert_text((72, 90), f"Main body page {i + 1} content.", fontsize=10)
    p10_u = doc_u.new_page(width=595, height=842)
    p10_u.insert_text((72, 90), "References", fontsize=12)
    doc_u.save(unnum_bad); doc_u.close()
    res_u_bad = la.audit_pdf(unnum_bad, venue="acl")
    assert any(f["kind"] == "PAGE_LIMIT" and f["severity"] == "error" and "9 pages" in f["message"] for f in res_u_bad), res_u_bad

    # Positive (M-R2-09): Post-body Limitations on p9 containing prose mentioning "Conclusions" + Acknowledgments still PASSES ACL
    post_ok = tmp_path / "post_lim_ack_ok.pdf"
    doc_ok = fitz.open()
    for i in range(8):
        pg = doc_ok.new_page(width=595, height=842)
        pg.insert_text((72, 90), f"Main body page {i + 1} content.", fontsize=10)
    p9_ok = doc_ok.new_page(width=595, height=842)
    p9_ok.insert_text((72, 90), "Limitations", fontsize=12)
    p9_ok.insert_text((72, 115), "Conclusions from our limitation analysis remain bounded.", fontsize=10)
    p9_ok.insert_text((72, 145), "Acknowledgments", fontsize=12)
    p9_ok.insert_text((72, 165), "We thank anonymous reviewers.", fontsize=10)
    p10_ok = doc_ok.new_page(width=595, height=842)
    p10_ok.insert_text((72, 90), "References", fontsize=12)
    doc_ok.save(post_ok); doc_ok.close()
    res_u_ok = la.audit_pdf(post_ok, venue="acl")
    assert not any(f["kind"] == "PAGE_LIMIT" for f in res_u_ok), res_u_ok


def test_r2_compose_hybrid_prefix_id_boundary_collision_free() -> None:
    chf = _load("compose_hybrid_figure", ROOT / "rds" / "doc" / "fig_render.py")
    def _ns(prefix: str, old_id: str) -> tuple[str, str]:
        svg = f'<defs><clipPath id="{old_id}"><rect width="4" height="4"/></clipPath></defs><g clip-path="url(#{old_id})"/>'
        out = chf._namespace_svg_ids(svg, prefix)
        m = next(iter(chf._ID_DECL_ANY_RE.findall(out)))
        new_id = m[0] or m[1] if isinstance(m, tuple) else m
        assert f'url(#{new_id})' in out
        return new_id, out

    # Negative (collision cases MUST produce distinct IDs)
    pairs = [
        ("a", "b_c"), ("a_b", "c"),
        ("p_a", "b_c"), ("p_a_b", "c"),
        ("a", "_c"), ("a_", "c"),
        ("p", "b_p0"), ("p_b", "p0"),
    ]
    out_ids = [_ns(p, i)[0] for p, i in pairs]
    assert len(set(out_ids)) == len(pairs), f"prefix/id boundary collision: {list(zip(pairs, out_ids))}"

    # Positive (legacy simple namespace compatibility preserved)
    assert _ns("p_b", "p0")[0] == "p_b_p0"
    assert _ns("mpl_loss", "c0")[0] == "mpl_loss_c0"


def test_r3_exact_stem_ranking_direct_tex_pdf_and_nested_input_precedence(tmp_path: Path) -> None:
    """H-R3-06 + M-R2-06: layout_audit & pdf_visual_readability rank exact stems ahead of main_*, honor gate pdf on direct .tex, and prefer rp.parent."""
    la = _load("layout_audit", ROOT / "rds" / "doc" / "layout.py")
    pvr = _load("pdf_visual_readability", ROOT / "rds" / "doc" / "pdf_visual.py")

    # 1) H-R3-06: paper.tex beats main_old.tex in BOTH layout_audit and pdf_visual_readability (no config and empty {})
    rk = tmp_path / "r3_rank"
    rk.mkdir()
    (rk / "main_old.tex").write_text("\\documentclass{article}\\begin{document}\\begin{equation}z = 1\\end{equation}\\end{document}\n", encoding="utf-8")
    (rk / "paper.tex").write_text("\\documentclass{article}\\begin{document}\\begin{equation}y = 2\\end{equation}\\end{document}\n", encoding="utf-8")
    for write_empty in (False, True):
        if write_empty:
            (rk / "paper_gate.json").write_text("{}", encoding="utf-8")
        _, la_texs, _, _ = la._discover_inputs(rk, None, None, None)
        assert [p.name for p in la_texs] == ["paper.tex"]
        exp_pvr = pvr._expand_paper_tex(rk)
        assert "y = 2" in exp_pvr and "z = 1" not in exp_pvr

    # 2) M-R2-06: direct .tex target honors explicit paper_gate.json "pdf" ahead of same-stem main.pdf (and rejects escaping pdf)
    dp = tmp_path / "r3_direct_pdf"
    dp.mkdir()
    (dp / "main.tex").write_text("\\documentclass{article}\\begin{document}Hi.\\end{document}\n", encoding="utf-8")
    _make_pdf(dp / "main.pdf", ["Stale main"])
    final_pdf = _make_pdf(dp / "final.pdf", ["Final build"])
    _make_pdf(tmp_path / "outside_r3.pdf", ["Outside"])
    (dp / "paper_gate.json").write_text(json.dumps({"pdf": "final.pdf"}), encoding="utf-8")
    _, _, _, got_pdf = la._discover_inputs(dp / "main.tex", None, None, None)
    assert got_pdf == final_pdf.resolve()
    (dp / "paper_gate.json").write_text(json.dumps({"pdf": "../outside_r3.pdf"}), encoding="utf-8")
    _, _, _, esc_pdf = la._discover_inputs(dp / "main.tex", None, None, None)
    assert esc_pdf is None

    # 3) H-R3-06: nested latex/main.tex with duplicate body.tex expands latex/body.tex ahead of top-level body.tex in pdf_visual_readability
    nd = tmp_path / "r3_nested_dup"
    (nd / "latex").mkdir(parents=True)
    (nd / "body.tex").write_text("\\begin{equation}x = 1\\end{equation}\n", encoding="utf-8")
    (nd / "latex" / "body.tex").write_text("\\begin{equation}y = 2\\end{equation}\n", encoding="utf-8")
    (nd / "latex" / "main.tex").write_text("\\documentclass{article}\\begin{document}\\input{body}\\end{document}\n", encoding="utf-8")
    (nd / "paper_gate.json").write_text(json.dumps({"main_tex": "latex/main.tex"}), encoding="utf-8")
    exp_nd = pvr._expand_paper_tex(nd)
    assert "y = 2" in exp_nd and "x = 1" not in exp_nd
    res_ok = pvr.check_figure_parity(tex_root=nd, fig_text="y = 2 (Eq. 1)")
    assert res_ok["ok"] is True and res_ok["equations_checked"] == 1, res_ok
    res_bad = pvr.check_figure_parity(tex_root=nd, fig_text="x = 1 (Eq. 1)")
    assert any(e.startswith("eq_parity_mismatch:") for e in res_bad["errors"]), res_bad
