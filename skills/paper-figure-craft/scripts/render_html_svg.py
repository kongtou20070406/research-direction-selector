"""Headless-browser HTML/CSS + inline SVG -> pure-vector PDF schematic engine.

Complements render_tikz.py for Type I mechanism figures and Figure 1 contrasts:
1. CSS flexbox/grid layout + inline SVG exported as 1-page pure vector PDF at 1:1 print width.
2. Injected JS DOM/SVG bounding-box probe rejects element or SVG text overflow (> 0.75 px).
3. Guards against multi-page spill, Type 3 bitmap fonts, accidental rasterization, and CJK
   OS fallback font leaks on double-blind English submissions.
4. Equal-length byte blanking scrubs PDF Info metadata without invalidating xref offsets.

Usage:
    python skills/paper-figure-craft/scripts/render_html_svg.py fig.html --out fig.pdf --width-cm 8.5 [--png]
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable

sys.dont_write_bytecode = True

_INFO_KEYS = rb"(?:CreationDate|ModDate|Producer|Creator|Title|Author|Subject|Keywords)"
_INFO_KEY_RE = re.compile(rb"/" + _INFO_KEYS + rb"\s*")
_PAGE_RE = re.compile(rb"/Type\s*/Page(?!s)\b")
_IMAGE_RE = re.compile(rb"/Subtype\s*/Image\b|/DCTDecode\b")
_TYPE3_RE = re.compile(rb"/Subtype\s*/Type3\b")
_CJK_FONT_RE = re.compile(
    rb"(?:STSong|Songti|PingFang|Heiti|Kaiti|SimSun|SimHei|MicrosoftYaHei|NotoSansCJK|SourceHan)"
)

_PROBE = r"""<script>
window.addEventListener('load', function() {
  const root = document.body.firstElementChild || document.body;
  const r = root.getBoundingClientRect();
  document.body.setAttribute('data-hpx', String(r.height));
  const vw = document.documentElement.clientWidth;
  const issues = [];
  document.querySelectorAll('*').forEach((el) => {
    const tag = el.tagName.toLowerCase();
    if (['html','head','meta','title','style','script','body','br','tspan','line','polyline','path','rect','circle','g','defs','marker','lineargradient','stop'].includes(tag)) return;
    const er = el.getBoundingClientRect();
    if (er.width === 0 && er.height === 0) return;
    if (er.right > vw + 0.75 || er.left < -0.75) {
      issues.push(`viewport_overflow:${tag}.${el.className}[${(el.textContent||'').trim().slice(0,28)}](L=${er.left.toFixed(1)},R=${er.right.toFixed(1)},VW=${vw})`);
    }
    const p = el.parentElement;
    if (p && p !== document.body && p !== document.documentElement) {
      const pr = p.getBoundingClientRect();
      const ps = getComputedStyle(p);
      if (ps.position !== 'relative' && getComputedStyle(el).position !== 'absolute') {
        const contentRight = pr.right - (parseFloat(ps.borderRightWidth)||0) - (parseFloat(ps.paddingRight)||0);
        const contentLeft = pr.left + (parseFloat(ps.borderLeftWidth)||0) + (parseFloat(ps.paddingLeft)||0);
        if (er.right > contentRight + 0.75) {
          issues.push(`right_overflow:${tag}.${el.className}->${p.tagName.toLowerCase()}.${p.className}[${(el.textContent||'').trim().slice(0,28)}](+${(er.right-contentRight).toFixed(1)}px)`);
        }
        if (er.left < contentLeft - 0.75) {
          issues.push(`left_overflow:${tag}.${el.className}->${p.tagName.toLowerCase()}.${p.className}[${(el.textContent||'').trim().slice(0,28)}](${(er.left-contentLeft).toFixed(1)}px)`);
        }
      }
    }
    if (tag === 'svg') {
      el.querySelectorAll('text').forEach((t) => {
        const tr = t.getBoundingClientRect();
        if (tr.right > er.right + 0.75 || tr.left < er.left - 0.75 || tr.top < er.top - 0.75 || tr.bottom > er.bottom + 0.75) {
          issues.push(`svg_text_clip:[${(t.textContent||'').trim()}]`);
        }
      });
    }
  });
  document.body.setAttribute('data-overflow-count', String(issues.length));
  document.body.setAttribute('data-overflow', issues.slice(0, 8).join(' | '));
});
</script>"""


def find_browser() -> str:
    """Locate headless Chrome, Chromium, or Edge across Windows, macOS, and Linux."""
    for env_key in ("RDS_BROWSER_BIN", "CHROME_BIN"):
        env_val = os.environ.get(env_key, "").strip()
        if env_val and Path(env_val).is_file():
            return env_val
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "msedge", "chrome"):
        hit = shutil.which(name)
        if hit:
            return hit
    candidates: list[Path] = []
    if sys.platform == "win32":
        roots = [Path(v) for k in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA") if (v := os.environ.get(k))]
        rel_bins = (
            ("Google", "Chrome", "Application", "chrome.exe"),
            ("Microsoft", "Edge", "Application", "msedge.exe"),
            ("Chromium", "Application", "chrome.exe"),
        )
        candidates.extend(r.joinpath(*parts) for r in roots for parts in rel_bins)
    elif sys.platform == "darwin":
        app_root = Path("/") / "Applications"
        candidates.extend([
            app_root / "Google Chrome.app/Contents/MacOS/Google Chrome",
            app_root / "Chromium.app/Contents/MacOS/Chromium",
            app_root / "Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        ])
    for cand in candidates:
        if cand.is_file():
            return str(cand)
    raise FileNotFoundError("Chrome/Chromium/Edge not found; set RDS_BROWSER_BIN or CHROME_BIN.")


def _blank_pdf_info_bytes(raw: bytes) -> bytes:
    """Blank PDF Info key/value entries (balanced nested parens or hex strings) with exact byte length."""
    buf = bytearray(raw)
    n = len(raw)
    for m in _INFO_KEY_RE.finditer(raw):
        j = m.end()
        if j >= n:
            continue
        if raw[j : j + 1] == b"(":
            depth = 1
            j += 1
            while j < n and depth > 0:
                b = raw[j]
                if b == 92 and j + 1 < n:  # backslash escape
                    j += 2
                    continue
                if b == 40:  # '('
                    depth += 1
                elif b == 41:  # ')'
                    depth -= 1
                j += 1
            if depth == 0:
                buf[m.start() : j] = b" " * (j - m.start())
        elif raw[j : j + 1] == b"<" and raw[j + 1 : j + 2] != b"<":
            end_hex = raw.find(b">", j + 1)
            if end_hex != -1 and all(c in b"0123456789ABCDEFabcdef \t\r\n" for c in raw[j + 1 : end_hex]):
                end_pos = end_hex + 1
                buf[m.start() : end_pos] = b" " * (end_pos - m.start())
    return bytes(buf)


def scrub_pdf_metadata(pdf_fp: Path) -> None:
    """Blank PDF document-info entries in place with equal-length spaces so xref offsets stay exact."""
    raw = pdf_fp.read_bytes()
    clean = _blank_pdf_info_bytes(raw)
    if len(clean) != len(raw):
        raise AssertionError("PDF metadata scrub changed byte length")
    for bad in (b"CreationDate", b"ModDate", b"HeadlessChrome", b"Skia/PDF"):
        if bad in clean:
            raise AssertionError(f"PDF metadata scrub left {bad!r} in {pdf_fp.name}")
    pdf_fp.write_bytes(clean)


def inspect_vector_pdf_bytes(
    data: bytes,
    name: str = "figure.pdf",
    *,
    allow_cjk: bool = False,
    allow_raster: bool = False,
) -> list[str]:
    """Return objective vector/font/page defects found in raw PDF bytes."""
    issues: list[str] = []
    n_pages = len(_PAGE_RE.findall(data))
    if n_pages != 1:
        issues.append(f"multipage_pdf: {name} has {n_pages} page(s) (expected 1); check @page height")
    if not allow_raster and _IMAGE_RE.search(data):
        issues.append(f"raster_in_vector: {name} embeds raster /Image streams; remove CSS box-shadow/filter/opacity<1")
    if _TYPE3_RE.search(data):
        issues.append(f"type3_font: {name} embeds Type 3 bitmap fonts; avoid SVG paint-order:stroke on <text>")
    if not allow_cjk and (cjk := _CJK_FONT_RE.search(data)):
        font_name = cjk.group(0).decode("latin-1", errors="ignore")
        issues.append(f"locale_font_leak: {name} embeds OS CJK fallback font {font_name!r}; use inline SVG shapes")
    return issues


def parse_probe_dom(dom: str, label: str = "html_figure") -> float:
    """Parse injected _PROBE attributes from headless-browser DOM output and return height in cm."""
    mc = re.search(r'data-overflow-count="([0-9]+)"', dom)
    if mc and int(mc.group(1)) > 0:
        md = re.search(r'data-overflow="([^"]*)"', dom)
        detail = md.group(1) if md else "unknown overflow"
        raise AssertionError(f"[{label}] HTML/SVG layout overflow ({mc.group(1)} issue(s)): {detail}")
    m = re.search(r'data-hpx="([0-9.]+)"', dom)
    if not m:
        raise RuntimeError(f"[{label}] Could not measure HTML figure height (missing data-hpx)")
    return float(m.group(1)) * 2.54 / 96.0


def _run_browser(args: list[str], tdp: Path, browser: str | None = None) -> subprocess.CompletedProcess[str]:
    exe = browser or find_browser()
    cmd = [
        exe,
        "--headless",
        "--disable-gpu",
        "--no-first-run",
        "--no-default-browser-check",
        "--hide-scrollbars",
        "--disable-extensions",
        f"--user-data-dir={tdp / 'profile'}",
        *args,
    ]
    return subprocess.run(cmd, check=True, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)


def measure_and_verify_html(html: str, label: str = "html_figure", *, browser: str | None = None) -> float:
    """Lay out `html` in a headless browser, assert zero DOM/SVG overflow, and return height in cm."""
    with tempfile.TemporaryDirectory(prefix="rds_htmlfig_") as td:
        tdp = Path(td)
        src = tdp / "measure.html"
        injected = html.replace("</body>", _PROBE + "</body>") if "</body>" in html else (html + _PROBE)
        src.write_text(injected, encoding="utf-8")
        dom = _run_browser(["--dump-dom", src.as_uri()], tdp, browser=browser).stdout
    return parse_probe_dom(dom, label=label)


def render_html_pdf(
    build_html: Callable[[float], str],
    out_pdf: str | Path,
    *,
    pad_cm: float = 0.06,
    allow_cjk: bool = False,
    allow_raster: bool = False,
    png_dpi: int | None = None,
    browser: str | None = None,
) -> dict[str, object]:
    """Measure HTML height, verify zero DOM overflow, export 1-page vector PDF, scrub metadata, and optionally render PNG."""
    out_p = Path(out_pdf).resolve()
    out_p.parent.mkdir(parents=True, exist_ok=True)
    h_cm = measure_and_verify_html(build_html(60.0), label=out_p.name, browser=browser) + pad_cm
    html = build_html(h_cm)
    measure_and_verify_html(html, label=out_p.name, browser=browser)
    with tempfile.TemporaryDirectory(prefix="rds_htmlfig_") as td:
        tdp = Path(td)
        src = tdp / "figure.html"
        src.write_text(html, encoding="utf-8")
        tmp_pdf = tdp / "figure.pdf"
        _run_browser(["--no-pdf-header-footer", f"--print-to-pdf={tmp_pdf}", src.as_uri()], tdp, browser=browser)
        if not tmp_pdf.is_file():
            raise RuntimeError(f"[{out_p.name}] Headless browser did not produce a PDF")
        data = tmp_pdf.read_bytes()
        issues = inspect_vector_pdf_bytes(data, out_p.name, allow_cjk=allow_cjk, allow_raster=allow_raster)
        if issues:
            raise AssertionError("; ".join(issues))
        out_p.write_bytes(data)
    scrub_pdf_metadata(out_p)
    out_png: Path | None = None
    if png_dpi is not None:
        import fitz  # type: ignore[import-not-found]

        out_png = out_p.with_suffix(".png")
        with fitz.open(out_p) as doc:
            doc[0].get_pixmap(dpi=png_dpi, alpha=False).save(out_png)
    return {"pdf": str(out_p), "png": str(out_png) if out_png else None, "height_cm": round(h_cm, 3)}


def base_css(width_cm: float, height_cm: float, *, card_name: str = "science_steel") -> str:
    """Shared print-exact CSS bound to RDS COLOR_CARDS with >=7pt Arial/Helvetica typography."""
    templates_dir = str(Path(__file__).resolve().parents[1] / "templates")
    if templates_dir not in sys.path:
        sys.path.insert(0, templates_dir)
    import mpl_nature_style  # type: ignore[import-not-found]

    card = mpl_nature_style.get_color_card(card_name)
    ours = card.get("ours") or card.get("trainable_edge", "#2E6B9E")
    ours_fill = card.get("ours_fill") or card.get("trainable_fill", "#E3EEF7")
    ours_alt = card.get("ours_alt") or card.get("frozen_edge", "#3D8577")
    focal = card.get("focal", "#C85A3B")
    focal_fill = card.get("focal_fill", "#F9E8E2")
    baseline = card.get("baseline") or card.get("frozen_edge", "#4A525A")
    return f"""
:root {{
  --ours: {ours}; --ours-fill: {ours_fill}; --ours-alt: {ours_alt};
  --focal: {focal}; --focal-fill: {focal_fill}; --baseline: {baseline}; --ink: #000000;
}}
@page {{ size: {width_cm:.2f}cm {height_cm:.2f}cm; margin: 0; }}
* {{ box-sizing: border-box; -webkit-print-color-adjust: exact; print-color-adjust: exact; }}
html, body {{ margin: 0; padding: 0; background: #FFFFFF; }}
body {{ width: {width_cm:.2f}cm; font-family: Arial, Helvetica, "Liberation Sans", sans-serif;
        color: var(--ink); font-size: 7.8pt; line-height: 1.2; }}
.grid-2 {{ display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 3pt; }}
.card {{ border: 0.75pt solid #B0B0B0; border-radius: 4pt; padding: 4pt 5pt; background: #FFFFFF; }}
.pill {{ display: inline-block; border-radius: 5pt; padding: 1pt 4pt; font-size: 7.0pt; font-weight: 700; white-space: nowrap; }}
"""


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("html_file", type=Path, help="Input .html file (optional `{HEIGHT_CM}` placeholder)")
    ap.add_argument("--out", type=Path, required=True, help="Output .pdf path")
    ap.add_argument("--width-cm", type=float, default=8.5, help="Target print width in cm (8.5 1-col, 17.4 2-col)")
    ap.add_argument("--pad-cm", type=float, default=0.06, help="Bottom padding in cm added to measured height")
    ap.add_argument("--png", action="store_true", help="Also render sibling PNG preview via PyMuPDF")
    ap.add_argument("--dpi", type=int, default=300, help="PNG preview DPI when --png is set")
    ap.add_argument("--allow-cjk", action="store_true", help="Allow OS CJK fonts (for Chinese-language figures)")
    ap.add_argument("--allow-raster", action="store_true", help="Allow embedded raster images inside the HTML figure")
    args = ap.parse_args(argv)

    src_text = args.html_file.read_text(encoding="utf-8")

    def _builder(h_cm: float) -> str:
        if "{HEIGHT_CM}" in src_text:
            return src_text.replace("{HEIGHT_CM}", f"{h_cm:.2f}")
        page_rule = f"<style>@page {{ size: {args.width_cm:.2f}cm {h_cm:.2f}cm; margin: 0; }}</style>"
        return src_text.replace("</head>", page_rule + "</head>") if "</head>" in src_text else (page_rule + src_text)

    res = render_html_pdf(
        _builder,
        args.out,
        pad_cm=args.pad_cm,
        allow_cjk=args.allow_cjk,
        allow_raster=args.allow_raster,
        png_dpi=(args.dpi if args.png else None),
    )
    print(f"[ok] {res['pdf']} ({args.width_cm:.2f}cm x {res['height_cm']:.2f}cm, pure vector, 0 DOM overflows)")
    if res["png"]:
        print(f"     preview -> {res['png']} ({args.dpi} dpi)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
