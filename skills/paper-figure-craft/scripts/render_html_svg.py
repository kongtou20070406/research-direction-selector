"""Headless-browser HTML/CSS + inline SVG -> pure-vector PDF schematic engine.

Complements render_tikz.py for Type I mechanism figures and Figure 1 composites:
1. CSS flexbox/grid layout + inline SVG exported as 1-page pure vector PDF at 1:1 print width.
2. Injected JS DOM/SVG probe checks viewport/parent overflow, clipped/spilled text, SVG
   getScreenCTM() & CSS-transform printed font floor, character-level text overlap, text-on-mark
   (stroke crossing / shape straddling), data-nowrap wrapping, CSS rasterizers (box-shadow/filter/
   opacity<1), SVG <pattern> rasterization, and paint-order:stroke Type-3 font traps.
3. Single source of truth for figure PDF byte hygiene (multipage, Type 3, raster, metadata/path, CJK).
4. Equal-length byte blanking scrubs PDF Info metadata without invalidating xref offsets.

Usage:
    python skills/paper-figure-craft/scripts/render_html_svg.py fig.html --out fig.pdf --venue icml --span full --png
"""

from __future__ import annotations

import argparse
import html as _html
import json as _json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable

sys.dont_write_bytecode = True

VENUE_WIDTHS_CM: dict[str, dict[str, float]] = {
    "icml": {"col": 8.25, "full": 17.15},
    "neurips": {"col": 6.80, "full": 13.97},
    "iclr": {"col": 6.80, "full": 13.97},
    "acl": {"col": 7.70, "full": 16.00},
}
DEFAULT_MIN_PT = 5.5

_INFO_KEYS = rb"(?:CreationDate|ModDate|Producer|Creator|Title|Author|Subject|Keywords)"
_INFO_KEY_RE = re.compile(rb"/" + _INFO_KEYS + rb"\s*")
_PAGE_RE = re.compile(rb"/Type\s*/Page(?!s)\b")
_IMAGE_RE = re.compile(rb"/Subtype\s*/Image\b|/DCTDecode\b")
_TYPE3_RE = re.compile(rb"/Subtype\s*/Type3\b")
_META_LEAK_RE = re.compile(rb"(?:HeadlessChrome|Skia/PDF|/Creator\s*\(\s*(?:Google Chrome|Chromium|Mozilla))")
_AUTHOR_RE = re.compile(rb"/Author\s*\(([^)]{1,200})\)")
_PATH_LEAK_RE = re.compile(rb"(?:/(?:Users|home|private/tmp|var/folders)/[^\s()<>\[\]/\\]{1,80}|[A-Za-z]:\\+Users\\+[^\s()<>\[\]/\\]{1,80})")
_CJK_FONT_RE = re.compile(rb"(?:STSong|Songti|PingFang|Heiti|Kaiti|SimSun|SimHei|MicrosoftYaHei|NotoSansCJK|SourceHan)")

_PROBE = r"""<script>
(function () {
function runProbe() {
  const MIN_PX = __MIN_PX__;
  const body = document.body;
  const nonBox = ['style','script','link','template','meta','noscript','title','base'];
  const root = Array.from(body.children).find((c) => !nonBox.includes(c.tagName.toLowerCase())) || body;
  const r = root.getBoundingClientRect();
  const bodyBox = body.getBoundingClientRect();
  const rootMb = parseFloat(getComputedStyle(root).marginBottom) || 0;
  body.setAttribute('data-hpx', String(Math.max(bodyBox.bottom, r.bottom + rootMb) - Math.min(0, bodyBox.top)));
  const page = body.getBoundingClientRect();
  const issues = [];
  const lab = (el) => {
    const c = (el.getAttribute && el.getAttribute('class')) || '';
    return `${el.tagName.toLowerCase()}${c ? '.' + c.trim().split(/\s+/).join('.') : ''}[${(el.textContent||'').trim().replace(/\s+/g,' ').slice(0,28)}]`;
  };
  const hit = (a, b, tol) => Math.min(a.right, b.right) - Math.max(a.left, b.left) > tol &&
                             Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) > tol;
  const printScale = (el) => {
    let m = new DOMMatrix();
    for (let e = el; e && e !== document.documentElement; e = e.parentElement) {
      if (e.tagName && e.tagName.toLowerCase() === 'foreignobject') {
        const c = e.getScreenCTM && e.getScreenCTM();
        if (c) m = new DOMMatrix([c.a, c.b, c.c, c.d, 0, 0]).multiply(m);
        break;
      }
      const t = getComputedStyle(e).transform;
      if (t && t !== 'none') { try { m = new DOMMatrix(t).multiply(m); } catch (err) {} }
    }
    return Math.sqrt(Math.abs(m.a * m.d - m.b * m.c));
  };
  const ownText = (el) => Array.from(el.childNodes).some((n) => n.nodeType === 3 && n.textContent.trim());
  const lineCount = (el) => {
    const range = document.createRange(); range.selectNodeContents(el);
    const lines = [];
    Array.from(range.getClientRects()).filter((q) => q.width > 0.5 && q.height > 0.5).forEach((q) => {
      const mid = (q.top + q.bottom) / 2;
      if (!lines.some((l) => mid > l[0] && mid < l[1])) lines.push([q.top, q.bottom]);
    });
    return lines.length;
  };
  const skip = ['html','head','meta','title','style','script','link','body','br','template'];
  document.querySelectorAll('*').forEach((el) => {
    const tag = el.tagName.toLowerCase();
    if (skip.includes(tag)) return;
    const inSvg = (el instanceof SVGElement) && tag !== 'svg';
    if (inSvg) return;
    if (el.parentElement && el.parentElement.closest('.katex')) return;
    const cs = getComputedStyle(el);
    if (cs.boxShadow !== 'none' || cs.textShadow !== 'none' || cs.filter !== 'none' || parseFloat(cs.opacity) < 0.999) {
      issues.push(`raster_css:${lab(el)}`);
    }
    if (ownText(el) && !el.closest('[data-overlap-ok]')) {
      const printedPx = parseFloat(cs.fontSize) * printScale(el);
      if (printedPx < MIN_PX - 0.01) {
        issues.push(`text_too_small:${lab(el)}(${(printedPx*0.75).toFixed(2)}pt<${(MIN_PX*0.75).toFixed(2)}pt)`);
      }
    }
    if (el.hasAttribute('data-nowrap') && lineCount(el) > 1) {
      issues.push(`wrapped:${lab(el)}(${lineCount(el)} lines)`);
    }
    const er = el.getBoundingClientRect();
    if (er.width === 0 && er.height === 0) return;
    if (er.right > page.right + 0.75 || er.left < page.left - 0.75) {
      issues.push(`viewport_overflow:${lab(el)}(L=${er.left.toFixed(1)},R=${er.right.toFixed(1)},VW=${page.width.toFixed(1)})`);
    }
    const p = el.parentElement;
    if (p && p !== body && p !== document.documentElement && cs.position !== 'absolute' && cs.position !== 'fixed' && !el.classList.contains('katex')) {
      const pr = p.getBoundingClientRect();
      const ps = getComputedStyle(p);
      const cR = pr.right - (parseFloat(ps.borderRightWidth)||0) - (parseFloat(ps.paddingRight)||0);
      const cL = pr.left + (parseFloat(ps.borderLeftWidth)||0) + (parseFloat(ps.paddingLeft)||0);
      const cB = pr.bottom - (parseFloat(ps.borderBottomWidth)||0) - (parseFloat(ps.paddingBottom)||0);
      const cT = pr.top + (parseFloat(ps.borderTopWidth)||0) + (parseFloat(ps.paddingTop)||0);
      if (er.right > cR + 0.75) issues.push(`right_overflow:${lab(el)}->${lab(p)}(+${(er.right-cR).toFixed(1)}px)`);
      if (er.left < cL - 0.75) issues.push(`left_overflow:${lab(el)}->${lab(p)}(${(er.left-cL).toFixed(1)}px)`);
      const block = cs.display !== 'inline';
      if (block && er.bottom > cB + 0.75) issues.push(`bottom_overflow:${lab(el)}->${lab(p)}(+${(er.bottom-cB).toFixed(1)}px)`);
      if (block && er.top < cT - 0.75) issues.push(`top_overflow:${lab(el)}->${lab(p)}(${(er.top-cT).toFixed(1)}px)`);
    }
    if (tag === 'svg') {
      if (el.querySelector('pattern')) {
        issues.push('svg_pattern_raster:use clipPath vector lines instead of <pattern>');
      }
      const texts = Array.from(el.querySelectorAll('text')).filter((t) => !t.closest('defs, marker, clipPath'));
      texts.forEach((t) => {
        const tr = t.getBoundingClientRect();
        if (tr.right > er.right + 0.75 || tr.left < er.left - 0.75 || tr.top < er.top - 0.75 || tr.bottom > er.bottom + 0.75) {
          issues.push(`svg_text_clip:[${(t.textContent||'').trim().slice(0,28)}]`);
        }
        const tcs = getComputedStyle(t);
        if ((tcs.paintOrder || '').includes('stroke') && tcs.stroke && tcs.stroke !== 'none') {
          issues.push(`svg_paint_order_type3:[${(t.textContent||'').trim().slice(0,24)}]`);
        }
        if (parseFloat(tcs.opacity) < 0.999) {
          issues.push(`raster_css:svg text[${(t.textContent||'').trim().slice(0,24)}]`);
        }
        const m = t.getScreenCTM();
        const scale = m ? Math.sqrt(Math.abs(m.a * m.d - m.b * m.c)) : 1;
        const px = parseFloat(tcs.fontSize) * scale;
        if (!t.closest('[data-overlap-ok]') && px < MIN_PX - 0.01) {
          issues.push(`text_too_small:svg[${(t.textContent||'').trim().slice(0,20)}](${(px*0.75).toFixed(2)}pt<${(MIN_PX*0.75).toFixed(2)}pt)`);
        }
      });
      const glyphBoxes = (t) => {
        const n = t.getNumberOfChars ? t.getNumberOfChars() : 0, m = t.getScreenCTM(), out = [];
        if (!n || !m) return [t.getBoundingClientRect()];
        for (let c = 0; c < n; c++) {
          let ext, st;
          try { ext = t.getExtentOfChar(c); st = t.getStartPositionOfChar(c); } catch (e) { continue; }
          if (ext.width <= 0) continue;
          const fs = parseFloat(getComputedStyle(t).fontSize) || 0;
          const pt = (x, y) => new DOMPoint(x, y).matrixTransform(m);
          const a = pt(ext.x, st.y - 0.75 * fs), b = pt(ext.x + ext.width, st.y + 0.22 * fs);
          out.push({ left: Math.min(a.x, b.x), right: Math.max(a.x, b.x), top: Math.min(a.y, b.y), bottom: Math.max(a.y, b.y) });
        }
        return out.length ? out : [t.getBoundingClientRect()];
      };
      const gb = texts.map(glyphBoxes);
      for (let i = 0; i < texts.length; i++) for (let j = i + 1; j < texts.length; j++) {
        if (texts[i].closest('[data-overlap-ok]') || texts[j].closest('[data-overlap-ok]')) continue;
        if (texts[i].contains(texts[j]) || texts[j].contains(texts[i])) continue;
        if (gb[i].some((a) => gb[j].some((b) => hit(a, b, 1.0)))) {
          issues.push(`text_overlap:svg[${(texts[i].textContent||'').trim().slice(0,20)}]x[${(texts[j].textContent||'').trim().slice(0,20)}]`);
        }
      }
    }
  });
  const textBoxes = [];
  document.querySelectorAll('svg text').forEach((t) => {
    if (t.closest('defs, marker, clipPath, [data-overlap-ok]') || !(t.textContent || '').trim()) return;
    const b = t.getBoundingClientRect();
    if (b.width > 0.5 && b.height > 0.5) {
      textBoxes.push({ b, label: (t.textContent || '').trim().slice(0, 24), halo: t.hasAttribute('data-rds-halo') || !!t.closest('.rds-halo, .fk-halo, [data-fk-halo]'), svg: t.ownerSVGElement, el: t });
    }
  });
  const walker = document.createTreeWalker(body, NodeFilter.SHOW_TEXT);
  for (let n = walker.nextNode(); n; n = walker.nextNode()) {
    const pe = n.parentElement;
    if (!n.textContent.trim() || !pe || pe.closest('svg, script, style, .katex, [data-overlap-ok]')) continue;
    const range = document.createRange(); range.selectNodeContents(n);
    Array.from(range.getClientRects()).filter((q) => q.width > 0.5 && q.height > 0.5).forEach((b) => {
      textBoxes.push({ b, label: n.textContent.trim().slice(0, 24), halo: !!pe.closest('.rds-halo, [data-rds-halo], .fk-halo'), svg: null, el: pe });
    });
    const cs = getComputedStyle(pe);
    if (cs.overflow !== 'visible' && (pe.scrollWidth - pe.clientWidth > 1 || pe.scrollHeight - pe.clientHeight > 1)) {
      issues.push(`clipped_text:${lab(pe)}`);
    }
  }
  for (let i = 0; i < textBoxes.length; i++) for (let j = i + 1; j < textBoxes.length; j++) {
    const A = textBoxes[i], B = textBoxes[j];
    if (A.svg && A.svg === B.svg) continue;
    if (A.el === B.el || A.el.contains(B.el) || B.el.contains(A.el)) continue;
    if (hit(A.b, B.b, 1.0)) issues.push(`text_overlap:[${A.label}]x[${B.label}]`);
  }
  const marks = [];
  document.querySelectorAll('svg').forEach((s) => {
    s.querySelectorAll('rect, circle, ellipse, line, path, polyline, polygon').forEach((m) => {
      if (m.closest('defs, marker, clipPath, [data-overlap-ok], [data-rds-bg], .rds-bg, [data-fk-bg]')) return;
      const cs = getComputedStyle(m);
      if (cs.visibility === 'hidden' || cs.display === 'none') return;
      const fillOn = cs.fill !== 'none' && !/rgba\(.*,\s*0\)/.test(cs.fill) && parseFloat(cs.fillOpacity) * parseFloat(cs.opacity) >= 0.5;
      const strokeOn = cs.stroke !== 'none' && parseFloat(cs.strokeWidth) > 0 && parseFloat(cs.strokeOpacity) > 0.3;
      if (!fillOn && !strokeOn) return;
      if (fillOn && /rgb\(255,\s*255,\s*255\)/.test(cs.fill) && !strokeOn) return;
      const bb = m.getBoundingClientRect();
      if (bb.width < 0.01 && bb.height < 0.01) return;
      marks.push({ m, bb, fillOn, strokeOn });
    });
  });
  const samplePts = (b) => { const pts = []; for (let u = 0; u <= 4; u++) for (let v = 0; v <= 2; v++) pts.push([b.left + 1 + (b.width - 2) * u / 4, b.top + 1 + (b.height - 2) * v / 2]); return pts; };
  const seenMark = new Set();
  textBoxes.forEach((t) => {
    if (t.halo) return;
    const b = t.b;
    const inner = { left: b.left + 1, right: b.right - 1, top: b.top + 1.2, bottom: b.bottom - 1.2 };
    marks.forEach((k) => {
      const bb = k.bb;
      if (bb.right < inner.left || bb.left > inner.right || bb.bottom < inner.top || bb.top > inner.bottom) return;
      const m = k.m, ctm = m.getScreenCTM();
      if (!ctm) return;
      const inv = ctm.inverse();
      const key = `${t.label}|${m.tagName}`;
      let bad = '';
      if (k.fillOn && typeof m.isPointInFill === 'function') {
        let inside = 0; const pts = samplePts(b);
        pts.forEach(([px, py]) => { if (m.isPointInFill(new DOMPoint(px, py).matrixTransform(inv))) inside += 1; });
        if (inside > 0 && inside < pts.length) bad = 'straddles';
      }
      if (!bad && k.strokeOn && typeof m.getTotalLength === 'function') {
        let L = 0; try { L = m.getTotalLength(); } catch (e) { L = 0; }
        const n = Math.min(400, Math.max(8, Math.ceil(L / 1.5)));
        for (let s = 0; s <= n && !bad; s++) {
          const p = m.getPointAtLength((L * s) / n).matrixTransform(ctm);
          if (p.x > inner.left && p.x < inner.right && p.y > inner.top && p.y < inner.bottom) bad = 'crossed_by_stroke';
        }
      }
      if (bad && !seenMark.has(key)) { seenMark.add(key); issues.push(`text_on_mark:[${t.label}] ${bad}(${m.tagName.toLowerCase()})`); }
    });
  });
  body.setAttribute('data-overflow-count', String(issues.length));
  const mplCells = {};
  document.querySelectorAll('[data-mpl]').forEach((el) => {
    const k = (el.getAttribute('data-mpl') || '').trim();
    const cr = el.getBoundingClientRect();
    if (k && cr.width > 1 && cr.height > 1) {
      mplCells[k] = [+(cr.width * 72 / 96).toFixed(2), +(cr.height * 72 / 96).toFixed(2)];
    }
  });
  body.setAttribute('data-mpl-cells', JSON.stringify(mplCells));
  body.setAttribute('data-overflow', issues.slice(0, 12).join(' | ').replace(/"/g, "'"));
}
window.addEventListener('load', function () {
  if (document.fonts && document.fonts.status !== 'loaded' && document.fonts.ready) {
    document.fonts.ready.then(runProbe);
  } else {
    runProbe();
  }
});
})();
</script>"""


def resolve_width_cm(*, width_cm: float | None = None, venue: str = "", span: str = "col") -> float:
    """Resolve print width from explicit --width-cm or venue/span table."""
    if width_cm is not None:
        return float(width_cm)
    v = (venue or "").strip().lower()
    return VENUE_WIDTHS_CM[v].get(span, VENUE_WIDTHS_CM[v]["col"]) if v in VENUE_WIDTHS_CM else 8.5


def _playwright_chromium_candidates() -> list[Path]:
    if sys.platform == "win32":
        roots = [Path(la) / "ms-playwright"] if (la := os.environ.get("LOCALAPPDATA")) else []
        globs = ("chromium-*/chrome-win64/chrome.exe", "chromium-*/chrome-win/chrome.exe")
    elif sys.platform == "darwin":
        roots = [Path.home() / "Library" / "Caches" / "ms-playwright"]
        globs = ("chromium-*/chrome-mac*/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
                 "chromium-*/chrome-mac*/Chromium.app/Contents/MacOS/Chromium")
    else:
        roots = [Path.home() / ".cache" / "ms-playwright"]
        globs = ("chromium-*/chrome-linux/chrome", "chromium-*/chrome-linux64/chrome")
    return [p for r in roots if r.is_dir() for g in globs for p in sorted(r.glob(g), reverse=True)]


def find_browser() -> str:
    """Locate headless Chrome, Chromium (incl. Playwright cache), or Edge across OSes."""
    for env_key in ("RDS_BROWSER_BIN", "CHROME_BIN"):
        if (env_val := os.environ.get(env_key, "").strip()) and Path(env_val).is_file():
            return env_val
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome"):
        if hit := shutil.which(name):
            return hit
    candidates: list[Path] = []
    if sys.platform == "win32":
        roots = [Path(v) for k in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA") if (v := os.environ.get(k))]
        candidates = [r / sub for r in roots for sub in ("Google/Chrome/Application/chrome.exe", "Chromium/Application/chrome.exe")]
        candidates.extend(_playwright_chromium_candidates())
        candidates.extend(r / "Microsoft/Edge/Application/msedge.exe" for r in roots)
    elif sys.platform == "darwin":
        app = Path("/Applications")
        candidates = [app / "Google Chrome.app/Contents/MacOS/Google Chrome", app / "Chromium.app/Contents/MacOS/Chromium",
                      *_playwright_chromium_candidates(), app / "Microsoft Edge.app/Contents/MacOS/Microsoft Edge"]
    else:
        candidates = _playwright_chromium_candidates()
    for cand in candidates:
        if cand.is_file():
            return str(cand)
    if edge := shutil.which("msedge"):
        return edge
    raise FileNotFoundError("Chrome/Chromium/Edge not found; set RDS_BROWSER_BIN or CHROME_BIN.")


def _find_local_katex() -> Path | None:
    for raw in (os.environ.get("KATEX_DIR", ""), "node_modules/katex/dist"):
        if raw and (p := Path(raw).expanduser()).is_dir() and (p / "katex.min.js").is_file():
            return p.resolve()
    return None


def _inject_katex(html: str) -> str:
    kdir = _find_local_katex()
    if kdir is None:
        raise FileNotFoundError("Local KaTeX not found; set KATEX_DIR or install katex under node_modules/katex/dist.")
    head_snip = (
        f'<link rel="stylesheet" href="{(kdir / "katex.min.css").as_uri()}">'
        f'<script src="{(kdir / "katex.min.js").as_uri()}"></script>'
        f'<script src="{(kdir / "contrib" / "auto-render.min.js").as_uri()}"></script>'
        "<script>window.addEventListener('DOMContentLoaded',function(){"
        "if(window.renderMathInElement)renderMathInElement(document.body,{delimiters:[{left:'$$',right:'$$',display:true},{left:'$',right:'$',display:false}]});"
        "});</script>"
    )
    return html.replace("</head>", head_snip + "</head>") if "</head>" in html else (head_snip + html)


def _blank_pdf_info_bytes(raw: bytes) -> bytes:
    """Blank PDF Info key/value entries (balanced nested parens or hex strings) with exact byte length."""
    buf, n = bytearray(raw), len(raw)
    for m in _INFO_KEY_RE.finditer(raw):
        j = m.end()
        if j >= n:
            continue
        if raw[j : j + 1] == b"(":
            depth, j = 1, j + 1
            while j < n and depth > 0:
                b = raw[j]
                if b == 92 and j + 1 < n:
                    j += 2
                    continue
                depth += 1 if b == 40 else (-1 if b == 41 else 0)
                j += 1
            if depth == 0:
                buf[m.start() : j] = b" " * (j - m.start())
        elif raw[j : j + 1] == b"<" and raw[j + 1 : j + 2] != b"<":
            end_hex = raw.find(b">", j + 1)
            if end_hex != -1 and all(c in b"0123456789ABCDEFabcdef \t\r\n" for c in raw[j + 1 : end_hex]):
                buf[m.start() : end_hex + 1] = b" " * (end_hex + 1 - m.start())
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
    check_meta: bool = False,
    allow_zero_pages: bool = False,
) -> list[str]:
    """Return objective vector/font/page/metadata defects found in raw PDF bytes."""
    issues: list[str] = []
    n_pages = len(_PAGE_RE.findall(data))
    if (n_pages > 1) if allow_zero_pages else (n_pages != 1):
        issues.append(f"multipage_pdf: {name} has {n_pages} page(s) (expected 1); check figure page height")
    if not allow_raster and _IMAGE_RE.search(data):
        issues.append(f"raster_in_vector: {name} embeds raster /Image streams; remove CSS box-shadow/filter/opacity<1 or SVG <pattern>")
    if _TYPE3_RE.search(data):
        issues.append(f"type3_font: {name} embeds Type 3 bitmap fonts (set pdf.fonttype=42; avoid SVG paint-order:stroke)")
    if check_meta:
        if m := _META_LEAK_RE.search(data):
            issues.append(f"pdf_metadata_leak: {name} leaks generator metadata ({m.group(0)[:36].decode('latin-1', errors='replace')!r}); scrub PDF Info")
        if (m := _AUTHOR_RE.search(data)) and (a := m.group(1).decode("latin-1", errors="replace").strip()) and not re.match(r"(?i)^anonymous\b", a):
            issues.append(f"pdf_metadata_leak: {name} leaks non-anonymous Author ({a!r}); clear PDF metadata")
        if m := _PATH_LEAK_RE.search(data):
            issues.append(f"pdf_metadata_leak: {name} leaks host path ({m.group(0)[:40].decode('latin-1', errors='replace')!r})")
    if not allow_cjk and (cjk := _CJK_FONT_RE.search(data)):
        font_name = cjk.group(0).decode("latin-1", errors="replace")
        issues.append(f"locale_font_leak: {name} embeds OS CJK fallback font {font_name!r} (pass --allow-cjk for Chinese figures)")
    return issues


def parse_mpl_cells(dom: str) -> dict[str, list[float]]:
    """Extract `[width_pt, height_pt]` for every `[data-mpl="..."]` cell measured by _PROBE."""
    if not (m := re.search(r'data-mpl-cells="([^"]*)"', dom)):
        return {}
    try:
        raw = _json.loads(_html.unescape(m.group(1)))
    except ValueError:
        return {}
    return {str(k): [float(v[0]), float(v[1])] for k, v in raw.items() if isinstance(v, list) and len(v) == 2} if isinstance(raw, dict) else {}


def _probe_script(min_pt: float = DEFAULT_MIN_PT) -> str:
    return _PROBE.replace("__MIN_PX__", f"{min_pt * 96.0 / 72.0:.4f}")


def _run_browser(args: list[str], tdp: Path, browser: str | None = None) -> subprocess.CompletedProcess[str]:
    cmd = [
        browser or find_browser(), "--headless", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
        "--hide-scrollbars", "--disable-extensions", "--font-render-hinting=none", "--allow-file-access-from-files",
        "--virtual-time-budget=2000", f"--user-data-dir={tdp / 'profile'}", *args,
    ]
    outs = [Path(a.split("=", 1)[1]) for a in args if a.startswith("--print-to-pdf=")]
    last_proc: subprocess.CompletedProcess[str] | None = None
    for _ in range(3):
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
        last_proc = proc
        dom_ok = "--dump-dom" not in args or "data-hpx=" in proc.stdout
        pdf_ok = not outs or all(o.is_file() and o.stat().st_size > 0 for o in outs)
        if dom_ok and pdf_ok and (proc.returncode == 0 or ("--dump-dom" in args and "</html>" in proc.stdout) or outs):
            return proc
    assert last_proc is not None
    raise subprocess.CalledProcessError(last_proc.returncode, cmd, last_proc.stdout, last_proc.stderr)


def _dump_probe_dom(html: str, *, browser: str | None = None, min_pt: float = DEFAULT_MIN_PT, prefix: str = "rds_htmlfig_") -> str:
    with tempfile.TemporaryDirectory(prefix=prefix, ignore_cleanup_errors=True) as td:
        tdp = Path(td)
        src = tdp / "probe.html"
        script = _probe_script(min_pt)
        src.write_text(html.replace("</body>", script + "</body>") if "</body>" in html else (html + script), encoding="utf-8")
        return _run_browser(["--dump-dom", src.as_uri()], tdp, browser=browser).stdout


def measure_mpl_cells_html(html: str, *, browser: str | None = None, min_pt: float = DEFAULT_MIN_PT) -> dict[str, list[float]]:
    """Measure printed `[width_pt, height_pt]` of all `[data-mpl]` chart cells in `html`."""
    return parse_mpl_cells(_dump_probe_dom(html, browser=browser, min_pt=min_pt, prefix="rds_mplcells_"))


def parse_probe_dom(dom: str, label: str = "html_figure") -> float:
    """Parse injected _PROBE attributes from headless-browser DOM output and return height in cm."""
    if (mc := re.search(r'data-overflow-count="([0-9]+)"', dom)) and int(mc.group(1)) > 0:
        md = re.search(r'data-overflow="([^"]*)"', dom)
        raise AssertionError(f"[{label}] HTML/SVG layout overflow ({mc.group(1)} issue(s)): {md.group(1) if md else 'unknown overflow'}")
    if not (m := re.search(r'data-hpx="([0-9.]+)"', dom)):
        raise RuntimeError(f"[{label}] Could not measure HTML figure height (missing data-hpx)")
    return float(m.group(1)) * 2.54 / 96.0


def measure_and_verify_html(html: str, label: str = "html_figure", *, browser: str | None = None, min_pt: float = DEFAULT_MIN_PT) -> float:
    """Lay out `html` in a headless browser, assert zero probe issues, and return height in cm."""
    return parse_probe_dom(_dump_probe_dom(html, browser=browser, min_pt=min_pt), label=label)


def render_html_pdf(
    build_html: Callable[[float], str],
    out_pdf: str | Path,
    *,
    pad_cm: float = 0.06,
    allow_cjk: bool = False,
    allow_raster: bool = False,
    png_dpi: int | None = None,
    browser: str | None = None,
    min_pt: float = DEFAULT_MIN_PT,
    use_katex: bool = False,
) -> dict[str, object]:
    """Measure HTML height, verify zero DOM/SVG/font/mark defects, export 1-page vector PDF, scrub metadata."""
    fitz_mod = None
    if png_dpi is not None:
        try:
            import fitz as fitz_mod  # type: ignore[import-not-found]
        except ImportError as exc:
            raise ImportError("PyMuPDF (fitz) is required when png_dpi/--png is set (`pip install pymupdf`).") from exc
    out_p = Path(out_pdf).resolve()
    out_p.parent.mkdir(parents=True, exist_ok=True)
    _wrap = (lambda h: _inject_katex(build_html(h))) if use_katex else build_html
    h_cm = measure_and_verify_html(_wrap(60.0), label=out_p.name, browser=browser, min_pt=min_pt) + pad_cm
    html = _wrap(h_cm)
    measure_and_verify_html(html, label=out_p.name, browser=browser, min_pt=min_pt)
    with tempfile.TemporaryDirectory(prefix="rds_htmlfig_", ignore_cleanup_errors=True) as td:
        tdp = Path(td)
        src, tmp_pdf = tdp / "figure.html", tdp / "figure.pdf"
        src.write_text(html, encoding="utf-8")
        _run_browser(["--no-pdf-header-footer", f"--print-to-pdf={tmp_pdf}", src.as_uri()], tdp, browser=browser)
        if not tmp_pdf.is_file():
            raise RuntimeError(f"[{out_p.name}] Headless browser did not produce a PDF")
        data = tmp_pdf.read_bytes()
        if issues := inspect_vector_pdf_bytes(data, out_p.name, allow_cjk=allow_cjk, allow_raster=allow_raster):
            raise AssertionError("; ".join(issues))
        scrub_pdf_metadata(tmp_pdf)
        out_p.write_bytes(tmp_pdf.read_bytes())
    out_png: Path | None = None
    if png_dpi is not None and fitz_mod is not None:
        out_png = out_p.with_suffix(".png")
        with fitz_mod.open(out_p) as doc:
            doc[0].get_pixmap(dpi=png_dpi, alpha=False).save(out_png)
    return {"pdf": str(out_p), "png": str(out_png) if out_png else None, "height_cm": round(h_cm, 3)}


def base_css(width_cm: float, height_cm: float, *, card_name: str = "science_steel") -> str:
    """Shared print-exact CSS bound to RDS COLOR_CARDS (pure-vector layout primitives, >=7pt typography)."""
    templates_dir = str(Path(__file__).resolve().parents[1] / "templates")
    if templates_dir not in sys.path:
        sys.path.insert(0, templates_dir)
    import mpl_nature_style  # type: ignore[import-not-found]

    card = mpl_nature_style.get_color_card(card_name)
    ours = card.get("ours") or card.get("trainable_edge", "#2E6B9E")
    ours_fill = card.get("ours_fill") or card.get("trainable_fill", "#E3EEF7")
    ours_alt = card.get("ours_alt") or card.get("frozen_edge", "#3D8577")
    focal, focal_fill = card.get("focal", "#C85A3B"), card.get("focal_fill", "#F9E8E2")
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
.rds-grid, .grid-2 {{ display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 6pt; }}
.rds-panel {{ position: relative; background: #FFFFFF; }}
.rds-title {{ font-size: 8.0pt; font-weight: 400; margin: 0 0 3pt 0; }}
.rds-letter {{ font-weight: 700; margin-right: 2pt; }}
.rds-math {{ font-family: "STIXGeneral", "Times New Roman", Georgia, serif; font-style: italic; }}
.rds-halo {{ background: #FFFFFF; padding: 0 1.5pt; }}
.rds-swatch-bar {{ display: flex; flex-wrap: wrap; gap: 10pt; font-size: 7.2pt; padding-top: 3pt; }}
.card {{ border: 0.75pt solid #B0B0B0; border-radius: 3pt; padding: 4pt 5pt; background: #FFFFFF; }}
.pill {{ display: inline-block; border-radius: 3pt; padding: 1pt 4pt; font-size: 7.0pt; font-weight: 700; white-space: nowrap; }}
"""


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("html_file", type=Path, help="Input .html file (optional `{HEIGHT_CM}` placeholder)")
    ap.add_argument("--out", type=Path, required=True, help="Output .pdf path")
    ap.add_argument("--width-cm", type=float, default=None, help="Target print width in cm (overrides --venue/--span)")
    ap.add_argument("--venue", choices=tuple(VENUE_WIDTHS_CM), default="", help="Venue width preset")
    ap.add_argument("--span", choices=("col", "full"), default="col", help="Single-column (col) or double-column (full)")
    ap.add_argument("--min-pt", type=float, default=DEFAULT_MIN_PT, help="Minimum printed font size in pt (default 5.5)")
    ap.add_argument("--pad-cm", type=float, default=0.06, help="Bottom padding in cm added to measured height")
    ap.add_argument("--png", action="store_true", help="Also render sibling PNG preview via PyMuPDF")
    ap.add_argument("--dpi", type=int, default=300, help="PNG preview DPI when --png is set")
    ap.add_argument("--allow-cjk", action="store_true", help="Allow OS CJK fonts (for Chinese-language figures)")
    ap.add_argument("--allow-raster", action="store_true", help="Allow embedded raster images inside the HTML figure")
    ap.add_argument("--katex", action="store_true", help="Render $...$ math with local KaTeX (KATEX_DIR / node_modules)")
    args = ap.parse_args(argv)

    eff_w = resolve_width_cm(width_cm=args.width_cm, venue=args.venue, span=args.span)
    src_text = args.html_file.read_text(encoding="utf-8")

    def _builder(h_cm: float) -> str:
        if "{HEIGHT_CM}" in src_text:
            return src_text.replace("{HEIGHT_CM}", f"{h_cm:.2f}")
        page_rule = f"<style>@page {{ size: {eff_w:.2f}cm {h_cm:.2f}cm; margin: 0; }}</style>"
        return src_text.replace("</head>", page_rule + "</head>") if "</head>" in src_text else (page_rule + src_text)

    res = render_html_pdf(_builder, args.out, pad_cm=args.pad_cm, allow_cjk=args.allow_cjk, allow_raster=args.allow_raster, png_dpi=(args.dpi if args.png else None), min_pt=args.min_pt, use_katex=args.katex)
    print(f"[ok] {res['pdf']} ({eff_w:.2f}cm x {res['height_cm']:.2f}cm, pure vector, 0 probe issues)")
    if res["png"]:
        print(f"     preview -> {res['png']} ({args.dpi} dpi)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
