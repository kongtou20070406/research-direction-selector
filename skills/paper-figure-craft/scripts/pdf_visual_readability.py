"""0-token mechanized PDF visual readability & figure-to-paper parity gate (`rds fig readability`).

Calibrated on classic pre-AI PDFs (ResNet, ViT, MAE, ConvNeXt) for 0 FP hard errors while blocking:
1. `PDF_CAPTION_WALL`, `PDF_MARGIN_OVERFLOW`, `PDF_MICRO_FIGURE_TEXT`, `PDF_BADGE_CLUTTER`, `PDF_PAGE_INK_WALL`.
2. `check_figure_parity`: checks embedded figure PDF text vs LaTeX `\\caption{}` panels, `Eq. N`, and manifest.
"""

from __future__ import annotations

import argparse, json, re, sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True
_REPO_SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"
if str(_REPO_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_REPO_SCRIPTS))
import rds_latex_lib  # noqa: E402

_CAP_HEAD_RE = re.compile(r"^(?:Figure|Fig\.?|Table|Tab\.?|图|表)\s*\d+[\.:：]", re.I)
_PANEL_PAREN_RE = re.compile(r"\(\s*(?:[a-h]|left|right|top|bottom|middle|center|inset)\s*\)", re.I)
_CAP_PAREN_RE = re.compile(r"\([^()]{2,}\)|（[^（）]{2,}）")
_CAP_NUM_RE = re.compile(r"(?<![A-Za-z_])(?:\d+\.\d+|\d{2,})(?:\s*(?:%|x|×|°))?(?![A-Za-z_])")
_CAP_JARGON_RE = re.compile(r"(?:\b(?:L4|A100|H100|V100|RTX\s*\d+|ns|FP32|BF16)\b|\+\d+\s*/\s*-\d+|\d+\.\d+\s*(?:->|→)\s*\d+\.\d+)")
_EFF_CAP_RE = re.compile(r"\b(?:efficiency|runtime|latency|throughput|speed|training time|inference time|memory)\b", re.I)
_GPU_ONLY_RE = re.compile(r"^(?:L4|A100|H100|V100|RTX\s*\d+)$", re.I)
_BADGE_RE = re.compile(r"^(?:BEST|OURS|SOTA|NEW|=?\s*Oracle|WORSE|WIN|TOP-?1)$", re.I)
_EQ_CITE_RE = re.compile(r"\b(?:Eq\.?|Equation)\s*\(?(\d+)\)?", re.I)
_EQ_ENV_RE = re.compile(r"\\begin\{(equation|align|alignat|gather|multline|flalign)\}([\s\S]*?)\\end\{\1\}")
_ENV_OR_NL_RE = re.compile(r"\\begin\{[^}]+\}|\\end\{[^}]+\}|\\\\(?:\s*\[[^\]]*\])?")
_EQ_SPLIT_RE = re.compile(r"(?::=|&=|\\triangleq|\\equiv|=)")
_LATEX_FMT_RE = re.compile(r"\\(?:mathrm|mathbf|mathit|mathsf|mathcal|mathbb|text|operatorname|left|right|big|Big|bigg|Bigg)\b|\\[,;:! ]")
_CLEAN_EQ_RE = re.compile(
    r"\\label\{[^}]*\}|\\begin\{alignedat\}(?:\[[^\]]*\])?\{[^}]*\}|"
    r"\\(?:begin|end)\{(?:split|aligned|alignedat|gathered)\}(?:\[[^\]]*\])?|\\\\(?:\s*\[[^\]]*\])?"
)
_strip_tex_cmt = rds_latex_lib.strip_tex_comments
_skip_grp = rds_latex_lib.skip_balanced_group
_strip_macro_defs = rds_latex_lib._strip_macro_defs


def _page_ink_ratio(page: Any) -> float:
    import fitz  # type: ignore[import-not-found]
    raw = page.get_pixmap(dpi=72, colorspace=fitz.csGRAY, alpha=False).samples
    return round(sum(1 for b in raw if b < 230) / len(raw), 4) if raw else 0.0


def _extract_brace_arg(text: str, pos: int) -> str:
    end = _skip_grp(text, pos) if (pos < len(text) and text[pos] == "{") else None
    return text[pos + 1 : end - 1] if end is not None else ""


def _norm_math(expr: str) -> str:
    s = _LATEX_FMT_RE.sub("", re.sub(r"\\label\{[^}]*\}", "", expr))
    return re.sub(r"[\s{}_&^]+", "", s.replace("−", "-").replace("–", "-").replace("×", "*").replace("\\|", "||").replace("‖", "||")).lower()


def _split_eq_rows(body: str) -> list[str]:
    rows, depth, start = [], 0, 0
    for m in _ENV_OR_NL_RE.finditer(body):
        tok = m.group(0)
        if tok.startswith("\\begin{"):
            depth += 1
        elif tok.startswith("\\end{"):
            depth = max(0, depth - 1)
        elif depth == 0:
            rows.append(body[start : m.start()])
            start = m.end()
    rows.append(body[start:])
    return [r.strip() for r in rows if r.strip() and not re.search(r"\\(?:nonumber|notag)\b", r)]


def _expand_paper_tex(tex_root: Path) -> str:
    root_res = tex_root.resolve()
    main_tex = rds_latex_lib.resolve_main_tex(tex_root, include_latex_subdir=False)
    main_dir = main_tex.resolve().parent if main_tex is not None else root_res
    seeds = [main_tex] if main_tex is not None else [
        p for p in sorted(tex_root.rglob("*.tex"))
        if not any(x.startswith(".") or x in {"sections_zh", "reviews"} for x in p.relative_to(tex_root).parts[:-1])
    ]
    parts: list[str] = []
    for s in seeds:
        exp = rds_latex_lib.expand_tex_inputs(
            s, base_dirs=[main_dir, root_res], root_dir=root_res,
            strip_comments=True, mask_macros=True, strip_comment_envs=True, preserve_verbatim=True, exclude_dirs=frozenset(),
        )
        if exp:
            parts.append(rds_latex_lib.strip_comment_and_verbatim_envs(_strip_macro_defs(exp), preserve_newlines=True))
    return "\n".join(parts)


def _auto_tex_root(pdf_path: Path | None) -> Path | None:
    if pdf_path is None:
        return None
    cur = pdf_path.resolve().parent
    for _ in range(3):
        has_doc = any("\\documentclass" in p.read_text(encoding="utf-8-sig", errors="ignore")[:1500] for p in cur.glob("*.tex"))
        if (cur / "paper_gate.json").is_file() or (cur / "main.tex").is_file() or has_doc:
            return cur
        if cur.parent == cur:
            break
        cur = cur.parent
    return None


def check_figure_parity(
    pdf_path: Path | None = None, *, tex_root: Path | None = None, fig_stem: str = "",
    caption_tex: str = "", manifest: dict[str, Any] | None = None, fig_text: str | None = None,
) -> dict[str, Any]:
    """Verify figure PDF text against LaTeX caption panel letters, numbered equations (`Eq. N`), and manifest."""
    errors, warnings = [], []
    if fig_text is None:
        if pdf_path is None or not pdf_path.is_file():
            errors.append(f"figure_pdf_missing: figure PDF not found: {pdf_path}")
        else:
            try:
                import fitz  # type: ignore[import-not-found]
                with fitz.open(pdf_path) as doc:
                    if not len(doc):
                        errors.append(f"figure_pdf_unreadable: figure PDF has 0 pages: {pdf_path.name}")
                    else:
                        fig_text = doc[0].get_text("text")
            except Exception as exc:
                errors.append(f"figure_pdf_unreadable: failed to read {pdf_path.name}: {exc}")
    text, stem = str(fig_text or ""), fig_stem or (pdf_path.stem if pdf_path else "")
    root = Path(tex_root) if tex_root else _auto_tex_root(pdf_path)
    equations, cap, has_tex = {}, caption_tex, False
    if root and root.is_dir() and (expanded := _expand_paper_tex(root)):
        has_tex, eq_no = True, 0
        for m in _EQ_ENV_RE.finditer(expanded):
            env, body = m.group(1), m.group(2)
            if env == "alignat" and (end := _skip_grp(body, 0)) is not None:
                body = body[end:]
            parts = ([] if re.search(r"\\(?:nonumber|notag)\b", body) else ([body.strip()] if body.strip() else [])) if env in ("equation", "multline") else _split_eq_rows(body)
            for pt in parts:
                eq_no += 1
                equations[eq_no] = pt
        if not cap and stem and stem in expanded:
            inc_rx = rf"\\includegraphics(?:\[[^\]]*\])?\{{[^}}]*(?<![A-Za-z0-9_-]){re.escape(stem)}(?:\.[A-Za-z0-9]+)?\}}"
            for fm in re.finditer(r"\\begin\{figure\*?\}([\s\S]*?)\\end\{figure\*?\}", expanded):
                blk = fm.group(1)
                if re.search(inc_rx, blk) and (cm := re.search(r"\\caption(?:\[[^\]]*\])?\s*\{", blk)):
                    cap = _extract_brace_arg(blk, cm.end() - 1)
                    break

    eq_checked, unknown_eqs = 0, set()
    if has_tex and text.strip():
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        for idx, ln in enumerate(lines):
            prev_end = 0
            for em in _EQ_CITE_RE.finditer(ln):
                eq_num, seg, prev_end = int(em.group(1)), ln[prev_end : em.start()].strip(), em.end()
                if eq_num not in equations:
                    if eq_num not in unknown_eqs:
                        unknown_eqs.add(eq_num)
                        errors.append(f"eq_parity_unknown: figure cites Eq. {eq_num} absent from paper (found {len(equations)} numbered equation(s))")
                    continue
                expr_ln = seg
                if "=" not in expr_ln and idx > 0 and re.fullmatch(r"\(?\s*(?:Eq\.?|Equation)\s*\(?\d+\)?\s*\)?", ln, re.I) and "=" in lines[idx - 1]:
                    expr_ln = lines[idx - 1]
                if "=" not in expr_ln:
                    continue
                fig_lhs = expr_ln.split("=", 1)[0].rsplit(":", 1)[-1].lstrip(";, ").strip()
                paper_raw = _CLEAN_EQ_RE.sub(" ", equations[eq_num]).strip()
                if not _EQ_SPLIT_RE.search(paper_raw):
                    continue
                paper_lhs = _EQ_SPLIT_RE.split(paper_raw, maxsplit=1)[0].strip()
                f_norm, p_norm = _norm_math(fig_lhs), _norm_math(paper_lhs)
                if f_norm and p_norm and len(f_norm) <= 32 and len(p_norm) <= 32:
                    eq_checked += 1
                    if f_norm != p_norm:
                        errors.append(f"eq_parity_mismatch: figure cites Eq. {eq_num} with LHS {fig_lhs!r} != paper Eq. {eq_num} LHS {paper_lhs!r}")

    if cap and len(text.strip()) >= 20:
        cap_panels = list(dict.fromkeys(re.findall(r"(?<![A-Za-z0-9])\(([a-f])\)(?![A-Za-z0-9])", re.sub(r"\$[^$]*\$|\\label\{[^}]*\}", " ", cap))))
        if len(cap_panels) >= 2 and "a" in cap_panels:
            _has_exp = lambda ch: bool(re.search(rf"(?:(?<![A-Za-z0-9])\(\s*{ch}\s*\)|\bpanel\s+(?:\(\s*{ch}\s*\)|{ch}(?![A-Za-z0-9])))", text, re.I))
            nature_lo = (not any(_has_exp(c) for c in cap_panels)) and any(re.search(rf"(?m)^{c}\s+[A-Za-z0-9]", text) for c in cap_panels if c != "a")
            _has_panel = lambda ch: (_has_exp(ch) or (nature_lo and bool(re.search(rf"(?m)^{ch}\s+[A-Za-z0-9]", text))))
            errors.extend(f"panel_parity_mismatch: caption references panel ({ch}) absent from figure text" for ch in cap_panels if not _has_panel(ch))

    if isinstance(manifest, dict) and len(text.strip()) >= 10:
        flat_txt = re.sub(r"[_^{}\\\s]+", "", text).lower()
        for sym in manifest.get("symbols") or []:
            if isinstance(sym, str) and (sn := re.sub(r"[_^{}\\\s]+", "", sym).lower()) and sn not in flat_txt:
                warnings.append(f"manifest_symbol_missing: manifest symbol {sym!r} absent from figure")
        fig_nums = [float(x.replace(",", "")) for x in re.findall(r"(?<![A-Za-z0-9_])[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?", re.sub(r"[\u2212\u2013](?=\d)", "-", text))]
        hn = manifest.get("headline_numbers")
        for k, v in (list(hn.items()) if isinstance(hn, dict) else (list(enumerate(hn)) if isinstance(hn, list) else [])):
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                fv, tol = float(v), max(0.015, 0.015 * abs(float(v)))
                if not any((fv == 0.0 or (fn > 0.0 and fv > 0.0) or (fn < 0.0 and fv < 0.0)) and abs(fn - fv) <= tol for fn in fig_nums):
                    warnings.append(f"manifest_number_missing: manifest headline number {k}={v} absent from figure")
    return {"ok": not errors, "errors": errors, "warnings": warnings, "caption_found": bool(cap), "equations_checked": eq_checked}


def check_pdf_readability(pdf_path: Path, *, max_pages: int = 12, check_ink: bool = True) -> dict[str, Any]:
    """Run 0-token mechanized visual readability checks on a compiled PDF."""
    pdf_path = Path(pdf_path)
    base = {"pages_checked": 0, "captions": [], "warnings": []}
    if not pdf_path.is_file():
        return {"ok": False, "skipped": False, "status": "FAIL", "errors": [f"PDF not found: {pdf_path}"], **base}
    try:
        import fitz  # type: ignore[import-not-found]
    except ImportError:
        return {"ok": True, "skipped": True, "status": "INCOMPLETE", "reason": "PyMuPDF (fitz) not installed", "errors": [], **base}
    try:
        doc_cm = fitz.open(pdf_path)
    except Exception as exc:
        return {"ok": False, "skipped": False, "status": "FAIL", "errors": [f"PDF_CORRUPT: cannot open {pdf_path.name}: {exc}"], **base}

    errors, warnings, captions_meta, page_ink = [], [], [], {}
    with doc_cm as doc:
        n_pages = min(max_pages, len(doc))
        is_sys_pdf = bool(re.search(r"\b(?:Roofline|CUDA|Triton|HBM|SRAM|compiler\s+pass|tail\s+latency|OSDI|SOSP|ASPLOS|MLSys)\b", "\n".join(doc[i].get_text("text") for i in range(min(3, n_pages))), re.I))
        for p_idx in range(n_pages):
            pno, page = p_idx + 1, doc[p_idx]
            pw, ph = float(page.rect.width), float(page.rect.height)
            micro_55, micro_50, badge_hits, overflow_reported = 0, 0, [], False
            for blk in page.get_text("dict").get("blocks", []):
                if blk.get("type") != 0:
                    continue
                lines = blk.get("lines", [])
                if not (txt := " ".join("".join(sp.get("text", "") for sp in ln.get("spans", [])) for ln in lines).strip()):
                    continue
                x0, y0, x1, y1 = [float(v) for v in blk["bbox"]]
                bw = max(1.0, x1 - x0)
                is_edge_meta = txt.startswith("arXiv:") or (x1 < 44.0 and bw < 32.0) or (y0 < 24.0) or (y1 > ph - 22.0)
                if not overflow_reported and not is_edge_meta and (x0 < 12.0 or x1 > pw - 12.0):
                    errors.append(f"PDF_MARGIN_OVERFLOW p{pno}: text overflows printable margin (x={x0:.0f}..{x1:.0f}, page_w={pw:.0f}): {txt[:50]}")
                    overflow_reported = True
                if _CAP_HEAD_RE.match(txt):
                    is_table = bool(re.match(r"^(?:Table|Tab\.?|表)", txt, re.I))
                    vlines = max(1, len({round(float(ln["bbox"][1]) / 3.0) for ln in lines}))
                    equiv_lines = round(vlines * (bw / (0.80 * pw)), 2)
                    no_panel = _PANEL_PAREN_RE.sub(" ", txt)
                    parens, nums = len(_CAP_PAREN_RE.findall(no_panel)), len(_CAP_NUM_RE.findall(no_panel))
                    jargon = [] if is_sys_pdf else [j for j in _CAP_JARGON_RE.findall(txt) if not (_EFF_CAP_RE.search(txt) and _GPU_ONLY_RE.match(j))]
                    captions_meta.append({"page": pno, "is_table": is_table, "vlines": vlines, "equiv_full_lines": equiv_lines, "parens": parens, "nums": nums, "head": txt[:60]})
                    is_wall = (
                        equiv_lines > 7.5 or parens >= 6 or (not is_table and nums >= 10 and equiv_lines > 2.5)
                        or (equiv_lines > 5.0 and (parens >= 4 or (not is_table and nums >= 6)))
                    )
                    if is_wall:
                        errors.append(
                            f"PDF_CAPTION_WALL p{pno}: unreadable rendered caption "
                            f"({vlines}L / {equiv_lines:.1f} full-width eq, {parens} parens, {nums} nums): {txt[:55]}"
                        )
                    elif equiv_lines > 6.0 or parens >= 4 or (not is_table and nums >= 6) or jargon:
                        rs = [r for r in (
                            f"{equiv_lines:.1f} eq-lines" if equiv_lines > 6.0 else "", f"{parens} parens" if parens >= 4 else "",
                            f"{nums} nums" if (not is_table and nums >= 6) else "", f"shorthand={jargon[:3]}" if jargon else "",
                        ) if r]
                        warnings.append(f"PDF_CAPTION_DENSE p{pno}: dense caption ({', '.join(rs)}): {txt[:55]}")
                    continue
                if y0 < ph * 0.88 and x0 > 34.0:
                    for ln in lines:
                        for sp in ln.get("spans", []):
                            if not (st := str(sp.get("text") or "").strip()):
                                continue
                            if _BADGE_RE.match(st):
                                badge_hits.append(st)
                            if len(st) >= 3 and re.search(r"[A-Za-z]{3,}", st) and not st.startswith("http"):
                                sz = float(sp.get("size", 10.0))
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
                page_ink[pno] = (ir := _page_ink_ratio(page))
                if ir > 0.28:
                    warnings.append(f"PDF_PAGE_INK_WALL p{pno}: ink coverage {ir:.1%} (>28%); increase figure/paragraph whitespace breathing")
    return {
        "ok": not errors, "skipped": False, "pdf": str(pdf_path), "pages_checked": n_pages,
        "errors": errors, "warnings": warnings, "captions": captions_meta, "page_ink": page_ink,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="0-token mechanized PDF visual readability & figure parity screener.")
    ap.add_argument("pdf", type=Path, help="Compiled PDF manuscript (or figure PDF with --figure-parity).")
    ap.add_argument("--max-pages", type=int, default=12)
    for f in ("--no-ink", "--figure-parity"):
        ap.add_argument(f, action="store_true")
    for f in ("--tex-root", "--manifest"):
        ap.add_argument(f, type=Path, default=None)
    ap.add_argument("--json", action="store_true", dest="as_json")
    args = ap.parse_args(argv)
    mdata = json.loads(args.manifest.read_text(encoding="utf-8-sig")) if args.manifest and args.manifest.is_file() else None
    res = (
        check_figure_parity(args.pdf, tex_root=args.tex_root, manifest=mdata) if args.figure_parity
        else check_pdf_readability(args.pdf, max_pages=args.max_pages, check_ink=not args.no_ink)
    )
    if args.as_json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(f"PDF_READABILITY {'SKIP' if res.get('skipped') else ('PASS' if res['ok'] else 'FAIL')}: errors={len(res['errors'])} warnings={len(res['warnings'])}")
        for tag, items in (("ERROR", res["errors"]), ("WARN ", res["warnings"])):
            for msg in items:
                print(f"  {tag}: {msg}")
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
