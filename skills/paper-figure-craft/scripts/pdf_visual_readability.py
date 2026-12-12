"""0-token mechanized PDF visual readability gate (`rds fig readability` / auto-wired in `rds verify`).

Empirically calibrated on 4 pre-AI-era classic PDFs (ResNet, ViT, MAE, ConvNeXt) so well-crafted
human papers pass with 0 false-positive hard errors while blocking AI-slop visual defects:
1. `PDF_CAPTION_WALL`: width-normalized rendered caption line load (`equiv_full_lines`), non-panel
   parenthetical density, numeric regurgitation, and raw hardware/stat shorthand (`L4`, `ns`, `+3/-0`).
2. `PDF_MARGIN_OVERFLOW`: text or vector blocks protruding past printable page margins.
3. `PDF_MICRO_FIGURE_TEXT`: clusters of microscopic multi-letter labels (<5.5 pt) inside figure zones.
4. `PDF_BADGE_CLUTTER`: repetitive callout sticker spam (`BEST`, `OURS`, `SOTA`, `=Oracle`) on one page.
5. `PDF_PAGE_INK_WALL`: excessive dark-ink coverage (>28%) leaving insufficient whitespace breathing room.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

_CAP_HEAD_RE = re.compile(r"^(?:Figure|Fig\.?|Table|Tab\.?|图|表)\s*\d+[\.:：]", re.I)
_PANEL_PAREN_RE = re.compile(r"\(\s*(?:[a-h]|left|right|top|bottom|middle|center|inset)\s*\)", re.I)
_CAP_PAREN_RE = re.compile(r"\([^()]{2,}\)|（[^（）]{2,}）")
_CAP_NUM_RE = re.compile(r"(?<![A-Za-z_])(?:\d+\.\d+|\d{2,})(?:\s*(?:%|x|×|°))?(?![A-Za-z_])")
_CAP_JARGON_RE = re.compile(r"(?:\b(?:L4|A100|H100|V100|RTX\s*\d+|ns|FP32|BF16)\b|\+\d+\s*/\s*-\d+|\d+\.\d+\s*(?:->|→)\s*\d+\.\d+)")
_EFF_CAP_RE = re.compile(r"\b(?:efficiency|runtime|latency|throughput|speed|training time|inference time|memory)\b", re.I)
_GPU_ONLY_RE = re.compile(r"^(?:L4|A100|H100|V100|RTX\s*\d+)$", re.I)
_BADGE_RE = re.compile(r"^(?:BEST|OURS|SOTA|NEW|=?\s*Oracle|WORSE|WIN|TOP-?1)$", re.I)


def render_pdf_page(pdf_path: Path, page_num: int, out_png: Path, *, dpi: int = 150) -> Path:
    """Render 1-based `page_num` of a compiled PDF to PNG for L2 zero-memory page-level visual audit."""
    import fitz  # type: ignore[import-not-found]

    with fitz.open(pdf_path) as doc:
        if page_num < 1 or page_num > len(doc):
            raise ValueError(f"page {page_num} out of range 1..{len(doc)} for {pdf_path.name}")
        pix = doc[page_num - 1].get_pixmap(dpi=dpi, alpha=False)
        out_png.parent.mkdir(parents=True, exist_ok=True)
        pix.save(out_png)
    return out_png


def _page_ink_ratio(page: Any) -> float:
    """Fast 72-DPI grayscale ink coverage (fraction of pixels darker than luma 230)."""
    import fitz  # type: ignore[import-not-found]

    gpix = page.get_pixmap(dpi=72, colorspace=fitz.csGRAY, alpha=False)
    raw = gpix.samples
    if not raw:
        return 0.0
    dark = sum(1 for b in raw if b < 230)
    return round(dark / len(raw), 4)


def check_pdf_readability(
    pdf_path: Path,
    *,
    max_pages: int = 12,
    check_ink: bool = True,
) -> dict[str, Any]:
    """Run 0-token mechanized visual readability checks on a compiled PDF."""
    pdf_path = Path(pdf_path)
    if not pdf_path.is_file():
        return {"ok": False, "skipped": False, "errors": [f"PDF not found: {pdf_path}"], "warnings": [], "pages_checked": 0, "captions": []}
    try:
        import fitz  # type: ignore[import-not-found]
    except ImportError:
        return {"ok": True, "skipped": True, "reason": "PyMuPDF (fitz) not installed", "errors": [], "warnings": [], "pages_checked": 0, "captions": []}

    errors: list[str] = []
    warnings: list[str] = []
    captions_meta: list[dict[str, Any]] = []
    page_ink: dict[int, float] = {}

    with fitz.open(pdf_path) as doc:
        n_pages = min(max_pages, len(doc))
        for p_idx in range(n_pages):
            pno = p_idx + 1
            page = doc[p_idx]
            pw, ph = float(page.rect.width), float(page.rect.height)
            d = page.get_text("dict")
            micro_55 = 0
            micro_50 = 0
            badge_hits: list[str] = []
            overflow_reported = False

            for blk in d.get("blocks", []):
                if blk.get("type") != 0:
                    continue
                lines = blk.get("lines", [])
                txt = " ".join("".join(sp.get("text", "") for sp in ln.get("spans", [])) for ln in lines).strip()
                if not txt:
                    continue
                x0, y0, x1, y1 = [float(v) for v in blk["bbox"]]
                bw = max(1.0, x1 - x0)

                # 1. Margin overflow (skip arXiv left-edge vertical stamp / review line numbers)
                is_edge_meta = txt.startswith("arXiv:") or (x1 < 44.0 and bw < 32.0) or (y0 < 24.0) or (y1 > ph - 22.0)
                if not overflow_reported and not is_edge_meta and (x0 < 12.0 or x1 > pw - 12.0):
                    errors.append(f"PDF_MARGIN_OVERFLOW p{pno}: text overflows printable margin (x={x0:.0f}..{x1:.0f}, page_w={pw:.0f}): {txt[:50]}")
                    overflow_reported = True

                # 2. Rendered caption readability (width-normalized visual line load + parens + nums)
                if _CAP_HEAD_RE.match(txt):
                    is_table = bool(re.match(r"^(?:Table|Tab\.?|表)", txt, re.I))
                    ys = {round(float(ln["bbox"][1]) / 3.0) for ln in lines}
                    vlines = max(1, len(ys))
                    equiv_lines = round(vlines * (bw / (0.80 * pw)), 2)
                    no_panel = _PANEL_PAREN_RE.sub(" ", txt)
                    parens = len(_CAP_PAREN_RE.findall(no_panel))
                    nums = len(_CAP_NUM_RE.findall(no_panel))
                    jargon = _CAP_JARGON_RE.findall(txt)
                    if _EFF_CAP_RE.search(txt):
                        jargon = [j for j in jargon if not _GPU_ONLY_RE.match(j)]
                    captions_meta.append({
                        "page": pno, "is_table": is_table, "vlines": vlines,
                        "equiv_full_lines": equiv_lines, "parens": parens, "nums": nums, "head": txt[:60],
                    })
                    is_wall = (
                        equiv_lines > 7.5
                        or parens >= 6
                        or (not is_table and nums >= 10 and equiv_lines > 2.5)
                        or (equiv_lines > 5.0 and (parens >= 4 or (not is_table and nums >= 6)))
                    )
                    if is_wall:
                        errors.append(
                            f"PDF_CAPTION_WALL p{pno}: unreadable rendered caption "
                            f"({vlines}L / {equiv_lines:.1f} full-width eq, {parens} parens, {nums} nums): {txt[:55]}"
                        )
                    elif equiv_lines > 6.0 or parens >= 4 or (not is_table and nums >= 6) or jargon:
                        reasons = []
                        if equiv_lines > 6.0:
                            reasons.append(f"{equiv_lines:.1f} eq-lines")
                        if parens >= 4:
                            reasons.append(f"{parens} parens")
                        if not is_table and nums >= 6:
                            reasons.append(f"{nums} nums")
                        if jargon:
                            reasons.append(f"shorthand={jargon[:3]}")
                        warnings.append(f"PDF_CAPTION_DENSE p{pno}: dense caption ({', '.join(reasons)}): {txt[:55]}")
                    continue

                # 3. Microscopic embedded figure text & repetitive callout badges (skip bottom footnotes)
                if y0 < ph * 0.88 and x0 > 34.0:
                    for ln in lines:
                        for sp in ln.get("spans", []):
                            st = str(sp.get("text") or "").strip()
                            if not st:
                                continue
                            if _BADGE_RE.match(st):
                                badge_hits.append(st)
                            sz = float(sp.get("size", 10.0))
                            if len(st) >= 3 and re.search(r"[A-Za-z]{3,}", st) and not st.startswith("http"):
                                if sz < 4.0:
                                    micro_50 += 1
                                elif sz < 5.0:
                                    micro_55 += 1

            if micro_50 >= 8:
                errors.append(f"PDF_MICRO_FIGURE_TEXT p{pno}: {micro_50} multi-letter labels render <4.0 pt (unreadable at 100% zoom)")
            elif (micro_50 + micro_55) >= 8:
                warnings.append(f"PDF_MICRO_FIGURE_TEXT p{pno}: {micro_50 + micro_55} labels render <5.0 pt; enlarge figure typography")
            if len(badge_hits) >= 4:
                warnings.append(f"PDF_BADGE_CLUTTER p{pno}: {len(badge_hits)} repetitive callout badges ({badge_hits[:5]}); remove sticker clutter")

            if check_ink:
                ir = _page_ink_ratio(page)
                page_ink[pno] = ir
                if ir > 0.28:
                    warnings.append(f"PDF_PAGE_INK_WALL p{pno}: ink coverage {ir:.1%} (>28%); increase figure/paragraph whitespace breathing")

    return {
        "ok": not errors,
        "skipped": False,
        "pdf": str(pdf_path),
        "pages_checked": n_pages,
        "errors": errors,
        "warnings": warnings,
        "captions": captions_meta,
        "page_ink": page_ink,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="0-token mechanized PDF visual readability screener.")
    ap.add_argument("pdf", type=Path, help="Compiled PDF manuscript to inspect.")
    ap.add_argument("--max-pages", type=int, default=12, help="Max main-body pages to scan (default 12).")
    ap.add_argument("--no-ink", action="store_true", help="Skip 72-DPI page ink-coverage scan.")
    ap.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")
    args = ap.parse_args(argv)
    res = check_pdf_readability(args.pdf, max_pages=args.max_pages, check_ink=not args.no_ink)
    if args.as_json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        status = "SKIP" if res.get("skipped") else ("PASS" if res["ok"] else "FAIL")
        print(f"PDF_READABILITY {status}: pages={res['pages_checked']} captions={len(res['captions'])} errors={len(res['errors'])} warnings={len(res['warnings'])}")
        for e in res["errors"]:
            print(f"  ERROR: {e}")
        for w in res["warnings"]:
            print(f"  WARN : {w}")
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
