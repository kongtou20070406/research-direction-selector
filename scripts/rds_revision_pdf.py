"""Annotated Revision-Comparison PDF builder (`rds revision-pdf`, 0 LLM tokens).

Prepends crisp vector Chinese guide pages (Page A: 修订概览; optional Page B: 证据复核与校读建议)
onto the exact compiled English manuscript PDF, overlaying unobtrusive top-margin navigation strips,
3-color native PDF highlight annotations with popup notes, clickable GoTo/URI links, and merged TOC.
"""

from __future__ import annotations

import argparse
import difflib
import html
import json
import math
import os
import re
import stat
import sys
import tempfile
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

_MAX_SPEC_BYTES = 2 * 1024 * 1024
_MAX_PDF_BYTES = 100 * 1024 * 1024
_A4_W, _A4_H = 595.0, 842.0
_MARGIN_L, _MARGIN_R = 38.0, 38.0
_CONTENT_W = _A4_W - _MARGIN_L - _MARGIN_R

_TEAL = (0.0, 0.42, 0.36)
_TEAL_HEX = "#006B5C"
_BURNT = (0.706, 0.325, 0.035)
_BURNT_HEX = "#B45309"
_HAIRLINE = (0.886, 0.910, 0.941)
_UNCHANGED_BG = (0.941, 0.961, 0.980)
_MINT_BG = (0.925, 0.992, 0.961)
_ZERO_AXIS = (0.580, 0.639, 0.722)

HIGHLIGHT_CATEGORIES: dict[str, dict[str, Any]] = {
    "added_evidence": {"label": "新增证据", "rgb": (0.416, 0.878, 0.733), "hex": "#6AE0BB", "opacity": 0.36},
    "argument_shift": {"label": "论证调整", "rgb": (0.545, 0.769, 0.984), "hex": "#8BC4FB", "opacity": 0.36},
    "needs_check": {"label": "建议复核", "rgb": (1.0, 0.765, 0.361), "hex": "#FFC35C", "opacity": 0.45},
}
_CAT_ALIASES = {
    "added_evidence": "added_evidence", "新增证据": "added_evidence", "evidence": "added_evidence",
    "argument_shift": "argument_shift", "论证调整": "argument_shift", "argument": "argument_shift",
    "needs_check": "needs_check", "建议复核": "needs_check", "check": "needs_check",
}
_SAFE_URL_RE = re.compile(r"^https?://[^\s<>\"']+$", re.I)
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_FIG_NUM_RE = re.compile(r"\b(?:Figure|Fig\.)\s+(\d+)\s*[:.]")
_TAB_NUM_RE = re.compile(r"\bTable\s+(\d+)\s*[:.]")
_LIGATURE_MAP = str.maketrans({
    "\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi", "\ufb04": "ffl",
    "\u00ad": "", "\u2010": "-", "\u2011": "-", "\u2013": "-", "\u2014": "-",
})
_BASE_CSS = (
    "body { font-family: 'Microsoft YaHei', 'Noto Sans CJK SC', 'PingFang SC', sans-serif; "
    "color: #1F2937; margin: 0; padding: 0; line-height: 1.42; }"
    "table { border-collapse: collapse; width: 100%; font-size: 8.2pt; }"
    "th { background: #1F2937; color: #FFFFFF; font-weight: bold; text-align: left; padding: 4.5pt 6pt; }"
    "td { padding: 4pt 6pt; border-bottom: 0.6pt solid #E2E8F0; color: #1F2937; }"
    "tr.hi td { background: #ECFDF5; color: #006B5C; font-weight: bold; }"
)


def _import_fitz():
    try:
        import fitz  # type: ignore[import-not-found]
        return fitz
    except ImportError as exc:
        raise RuntimeError("rds revision-pdf requires PyMuPDF (`pip install pymupdf`).") from exc


def _is_reparse_or_link(path: Path) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISLNK(st.st_mode) or (os.name == "nt" and bool(getattr(st, "st_file_attributes", 0) & 0x400))


def _has_reparse_ancestor(path: Path) -> bool:
    cur = path.expanduser()
    if not cur.is_absolute():
        cur = Path.cwd() / cur
    seen: set[Path] = set()
    while cur not in seen:
        seen.add(cur)
        if not (sys.platform == "darwin" and cur in (Path("/var"), Path("/tmp"), Path("/etc"))):
            if _is_reparse_or_link(cur):
                return True
        if cur.parent == cur:
            break
        cur = cur.parent
    return False


def _same_file(a: Path, b: Path) -> bool:
    try:
        return a.expanduser().resolve() == b.expanduser().resolve() or (a.exists() and b.exists() and os.path.samefile(a, b))
    except OSError:
        return False


def _clean_text(val: Any, *, lim: int, required: bool = False) -> tuple[bool, str]:
    if val is None and not required:
        return True, ""
    if not isinstance(val, str):
        return False, ""
    s = " ".join(_CTRL_RE.sub("", val).splitlines()).strip()
    if required and not s:
        return False, ""
    return True, s[:lim]


def _strict_page(val: Any, page_count: int) -> int | None:
    if isinstance(val, bool) or not isinstance(val, int):
        return None
    return val if 1 <= val <= page_count else None


def _norm_tok(s: str) -> str:
    return re.sub(r"[^a-z0-9\u4e00-\u9fff.%+-]+", "", s.translate(_LIGATURE_MAP).lower())


def validate_revision_spec(spec: Any, *, page_count: int) -> tuple[bool, dict[str, Any], str]:
    """Fail-closed validation of revision-comparison PDF JSON spec."""
    if not isinstance(spec, dict):
        return False, {}, "revision spec must be a JSON object"
    if isinstance(page_count, bool) or not isinstance(page_count, int) or page_count < 1:
        return False, {}, f"invalid PDF page_count: {page_count!r}"

    ok_pn, paper_name = _clean_text(spec.get("paper_name"), lim=80, required=True)
    ok_vl, version_label = _clean_text(spec.get("version_label", ""), lim=80)
    ok_hl, headline = _clean_text(spec.get("headline"), lim=140, required=True)
    ok_ds, delta_summary = _clean_text(spec.get("delta_summary", ""), lim=280)
    if not (ok_pn and ok_vl and ok_hl and ok_ds):
        return False, {}, "spec requires non-empty strings `paper_name` and `headline` (and string `version_label`/`delta_summary`)"

    raw_items = spec.get("overview_items")
    if not isinstance(raw_items, list) or not (1 <= len(raw_items) <= 8):
        return False, {}, "`overview_items` must be a non-empty list of 1..8 entries"
    overview_items: list[dict[str, Any]] = []
    for idx, it in enumerate(raw_items, 1):
        if not isinstance(it, dict):
            return False, {}, f"`overview_items[{idx}]` must be an object"
        ok_t, title = _clean_text(it.get("title"), lim=110, required=True)
        ok_s, summ = _clean_text(it.get("summary"), lim=420, required=True)
        pg = _strict_page(it.get("page"), page_count)
        if not (ok_t and ok_s) or pg is None:
            return False, {}, f"`overview_items[{idx}]` requires non-empty `title`, `summary`, and valid 1..{page_count} int `page`"
        overview_items.append({"title": title, "summary": summ, "page": pg})

    raw_unch = spec.get("unchanged_summary", [])
    unchanged: list[str] = []
    if isinstance(raw_unch, str):
        if s := _clean_text(raw_unch, lim=600)[1]:
            unchanged.append(s)
    elif isinstance(raw_unch, list):
        for x in raw_unch[:6]:
            ok_x, sx = _clean_text(x, lim=280, required=True)
            if not ok_x:
                return False, {}, "`unchanged_summary` entries must be non-empty strings"
            unchanged.append(sx)
    else:
        return False, {}, "`unchanged_summary` must be a string or list of strings"

    raw_banners = spec.get("page_banners", [])
    if not isinstance(raw_banners, list):
        return False, {}, "`page_banners` must be a list"
    page_banners: dict[int, str] = {}
    for idx, it in enumerate(raw_banners, 1):
        if not isinstance(it, dict):
            return False, {}, f"`page_banners[{idx}]` must be an object"
        pg = _strict_page(it.get("page"), page_count)
        ok_s, summ = _clean_text(it.get("summary"), lim=120, required=True)
        if pg is None or not ok_s:
            return False, {}, f"`page_banners[{idx}]` requires valid 1..{page_count} int `page` and string `summary`"
        page_banners[pg] = summ

    raw_hl = spec.get("highlights", [])
    if not isinstance(raw_hl, list):
        return False, {}, "`highlights` must be a list"
    highlights: list[dict[str, Any]] = []
    for idx, it in enumerate(raw_hl, 1):
        if not isinstance(it, dict):
            return False, {}, f"`highlights[{idx}]` must be an object"
        pg = _strict_page(it.get("page"), page_count)
        ok_q, quote = _clean_text(it.get("quote"), lim=300, required=True)
        ok_n, note = _clean_text(it.get("note"), lim=500, required=True)
        raw_cat = it.get("category")
        cat = _CAT_ALIASES.get(raw_cat.strip(), "") if isinstance(raw_cat, str) else ""
        occ = it.get("occurrence", 1)
        if pg is None or not (ok_q and ok_n) or not cat or isinstance(occ, bool) or not isinstance(occ, int) or occ < 1:
            return False, {}, f"`highlights[{idx}]` requires valid `page` (1..{page_count}), `quote`, `note`, `category` ({sorted(HIGHLIGHT_CATEGORIES)}), and int `occurrence>=1`"
        highlights.append({"page": pg, "quote": quote, "category": cat, "note": note, "occurrence": occ})

    raw_toc = spec.get("toc_highlights")
    toc_highlights: list[dict[str, Any]] = []
    if raw_toc is not None:
        if not isinstance(raw_toc, list):
            return False, {}, "`toc_highlights` must be a list"
        for idx, it in enumerate(raw_toc[:16], 1):
            if not isinstance(it, dict):
                return False, {}, f"`toc_highlights[{idx}]` must be an object"
            ok_t, title = _clean_text(it.get("title"), lim=90, required=True)
            pg = _strict_page(it.get("page"), page_count)
            if not ok_t or pg is None:
                return False, {}, f"`toc_highlights[{idx}]` requires `title` and valid `page`"
            toc_highlights.append({"title": title, "page": pg})
    else:
        toc_highlights = [{"title": it["title"][:60], "page": it["page"]} for it in overview_items]

    review_page: dict[str, Any] | None = None
    if spec.get("review_page") is not None:
        rp = spec["review_page"]
        if not isinstance(rp, dict):
            return False, {}, "`review_page` must be an object or null"
        ok_rt, r_title = _clean_text(rp.get("title"), lim=120, required=True)
        ok_rs, r_sub = _clean_text(rp.get("subtitle", ""), lim=180)
        ok_rl, r_tag = _clean_text(rp.get("header_tag", "证据复核"), lim=60)
        if not (ok_rt and ok_rs and ok_rl):
            return False, {}, "`review_page` requires non-empty string `title`"
        tab_clean = None
        if rp.get("table") is not None:
            tb = rp["table"]
            if not isinstance(tb, dict):
                return False, {}, "`review_page.table` must be an object"
            ok_tt, t_title = _clean_text(tb.get("title"), lim=100, required=True)
            ok_tm, t_meta = _clean_text(tb.get("meta", ""), lim=200)
            ok_sl, s_lbl = _clean_text(tb.get("source_label", ""), lim=40)
            s_pg = _strict_page(tb.get("source_page"), page_count) if tb.get("source_page") is not None else None
            if tb.get("source_page") is not None and s_pg is None:
                return False, {}, "`review_page.table.source_page` out of bounds"
            hdrs, rows = tb.get("headers"), tb.get("rows")
            if not (ok_tt and ok_tm and ok_sl) or not isinstance(hdrs, list) or not hdrs or not all(isinstance(h, str) for h in hdrs):
                return False, {}, "`review_page.table` requires `title` and string list `headers`"
            if not isinstance(rows, list) or not rows or not all(
                isinstance(r, list) and len(r) == len(hdrs)
                and all(isinstance(c, (str, int, float)) and not isinstance(c, bool) for c in r)
                for r in rows[:10]
            ):
                return False, {}, "`review_page.table.rows` must be list of rows matching `headers` length"
            hi_row = tb.get("highlight_row", -1)
            if isinstance(hi_row, bool) or not isinstance(hi_row, int) or not (-1 <= hi_row < len(rows[:10])):
                return False, {}, "`review_page.table.highlight_row` must be int in -1..len(rows)-1"
            tab_clean = {
                "title": t_title, "meta": t_meta, "source_label": s_lbl, "source_page": s_pg,
                "headers": [_clean_text(h, lim=40)[1] for h in hdrs],
                "rows": [[_clean_text(str(c), lim=48)[1] for c in r] for r in rows[:10]],
                "highlight_row": hi_row,
            }
        bars_clean = None
        if rp.get("delta_bars") is not None:
            db = rp["delta_bars"]
            if not isinstance(db, dict):
                return False, {}, "`review_page.delta_bars` must be an object"
            ok_dt, d_title = _clean_text(db.get("title"), lim=110, required=True)
            ok_du, d_unit = _clean_text(db.get("unit", ""), lim=40)
            ok_dn, d_note = _clean_text(db.get("note", ""), lim=240)
            raw_bi = db.get("items")
            if not (ok_dt and ok_du and ok_dn) or not isinstance(raw_bi, list) or not (1 <= len(raw_bi) <= 8):
                return False, {}, "`review_page.delta_bars` requires `title` and 1..8 `items`"
            b_items = []
            for j, bi in enumerate(raw_bi, 1):
                if not isinstance(bi, dict):
                    return False, {}, f"`delta_bars.items[{j}]` must be an object"
                ok_bl, bl = _clean_text(bi.get("label"), lim=48, required=True)
                bv = bi.get("value")
                try:
                    fv = float(bv) if (isinstance(bv, (int, float)) and not isinstance(bv, bool) and not (isinstance(bv, int) and abs(bv) > 10**12)) else float("nan")
                except OverflowError:
                    fv = float("nan")
                if not ok_bl or not math.isfinite(fv) or abs(fv) > 1e12:
                    return False, {}, f"`delta_bars.items[{j}]` requires string `label` and finite numeric `value`"
                b_items.append({"label": bl, "value": fv})
            bars_clean = {"title": d_title, "unit": d_unit, "items": b_items, "note": d_note}
        fb_clean: list[dict[str, Any]] = []
        raw_fb = rp.get("feedback_items", [])
        if not isinstance(raw_fb, list):
            return False, {}, "`review_page.feedback_items` must be a list"
        for j, fb in enumerate(raw_fb[:5], 1):
            if not isinstance(fb, dict):
                return False, {}, f"`feedback_items[{j}]` must be an object"
            ok_ft, ft = _clean_text(fb.get("title"), lim=110, required=True)
            ok_fby, fby = _clean_text(fb.get("body"), lim=360, required=True)
            ok_fs, fsug = _clean_text(fb.get("suggested_text", ""), lim=260)
            raw_pgs = fb.get("pages", [])
            if not isinstance(raw_pgs, list):
                return False, {}, f"`feedback_items[{j}].pages` must be a list of ints"
            pgs: list[int] = []
            for p_raw in raw_pgs[:4]:
                pg_v = _strict_page(p_raw, page_count)
                if pg_v is None:
                    return False, {}, f"`feedback_items[{j}].pages` contains invalid page {p_raw!r}"
                pgs.append(pg_v)
            raw_links = fb.get("links", [])
            if not isinstance(raw_links, list):
                return False, {}, f"`feedback_items[{j}].links` must be a list"
            links: list[dict[str, str]] = []
            for lk in raw_links[:4]:
                if not isinstance(lk, dict):
                    return False, {}, f"`feedback_items[{j}].links` entry must be an object"
                ok_ll, ll = _clean_text(lk.get("label"), lim=60, required=True)
                ok_lu, lu = _clean_text(lk.get("url"), lim=300, required=True)
                if not (ok_ll and ok_lu) or not _SAFE_URL_RE.match(lu):
                    return False, {}, f"`feedback_items[{j}].links` requires `label` and safe http(s) `url`"
                links.append({"label": ll, "url": lu})
            if not (ok_ft and ok_fby and ok_fs):
                return False, {}, f"`feedback_items[{j}]` requires non-empty `title` and `body`"
            fb_clean.append({"title": ft, "body": fby, "suggested_text": fsug, "pages": pgs, "links": links})
        fn_clean = None
        if rp.get("footnote") is not None:
            fn = rp["footnote"]
            if not isinstance(fn, dict):
                return False, {}, "`review_page.footnote` must be an object"
            ok_fl, fl = _clean_text(fn.get("label", "读表提示"), lim=40, required=True)
            ok_fx, fx = _clean_text(fn.get("text"), lim=320, required=True)
            if not (ok_fl and ok_fx):
                return False, {}, "`review_page.footnote` requires `label` and `text`"
            fn_clean = {"label": fl, "text": fx}
        review_page = {
            "title": r_title, "subtitle": r_sub, "header_tag": r_tag,
            "table": tab_clean, "delta_bars": bars_clean, "feedback_items": fb_clean, "footnote": fn_clean,
        }

    return True, {
        "paper_name": paper_name, "version_label": version_label, "headline": headline,
        "delta_summary": delta_summary, "overview_items": overview_items, "unchanged_summary": unchanged,
        "page_banners": page_banners, "highlights": highlights, "toc_highlights": toc_highlights,
        "review_page": review_page,
    }, ""


def _pdf_stats(doc: Any) -> dict[str, Any]:
    figs, tabs, page_texts = set(), set(), []
    for p in doc:
        txt = p.get_text("text") or ""
        page_texts.append(txt)
        figs.update(_FIG_NUM_RE.findall(txt))
        tabs.update(_TAB_NUM_RE.findall(txt))
    return {"pages": len(doc), "figures": len(figs), "tables": len(tabs), "page_texts": page_texts}


def _auto_delta_summary(new_stats: dict[str, Any], old_stats: dict[str, Any] | None) -> str:
    if old_stats is None:
        return f"当前稿共 {new_stats['pages']} 页、{new_stats['figures']} 幅图、{new_stats['tables']} 张表。"
    p_str = f"两稿均为 {new_stats['pages']} 页" if old_stats["pages"] == new_stats["pages"] else f"页数从 {old_stats['pages']} 页变为 {new_stats['pages']} 页"
    f_str = f"{new_stats['figures']} 幅图" if old_stats["figures"] == new_stats["figures"] else f"图从 {old_stats['figures']} 幅变为 {new_stats['figures']} 幅"
    t_str = f"表格均为 {new_stats['tables']} 张" if old_stats["tables"] == new_stats["tables"] else f"表格从 {old_stats['tables']} 张变为 {new_stats['tables']} 张"
    return f"{p_str}、{f_str}；{t_str}。"


def _locate_quote_quads(page: Any, quote: str, occurrence: int = 1) -> list[Any]:
    """Locate the occurrence-th quote preserving word boundaries (handles line-wrap hyphens & ligatures)."""
    fitz = _import_fitz()
    q_words = [t for t in (_norm_tok(w) for w in quote.split()) if t]
    if q_words:
        raw_words = page.get_text("words") or []
        logical: list[tuple[str, str, list[Any]]] = []
        i = 0
        while i < len(raw_words):
            w = raw_words[i]
            ws = str(w[4]).translate(_LIGATURE_MAP)
            if ws.endswith("-") and len(ws) > 1 and i + 1 < len(raw_words):
                nxt = raw_words[i + 1]
                if int(nxt[5]) == int(w[5]) and int(nxt[6]) > int(w[6]):
                    ns = str(nxt[4]).translate(_LIGATURE_MAP)
                    kept = _norm_tok(ws + ns)
                    dehy = _norm_tok(ws[:-1] + ns)
                    if kept or dehy:
                        logical.append((kept, dehy, [w, nxt]))
                    i += 2
                    continue
            nt = _norm_tok(ws)
            if nt:
                logical.append((nt, nt.replace("-", ""), [w]))
            i += 1
        q_dehy = [w.replace("-", "") for w in q_words]
        n_q, matches = len(q_words), []
        for idx in range(0, len(logical) - n_q + 1):
            ok = True
            for j in range(n_q):
                lw_h, lw_d, _ = logical[idx + j]
                if lw_h != q_words[j] and lw_d != q_dehy[j]:
                    ok = False
                    break
            if ok:
                matches.append([wt for k in range(n_q) for wt in logical[idx + k][2]])
        if matches:
            if occurrence > len(matches):
                return []
            picked = matches[occurrence - 1]
            by_line: dict[tuple[int, int], list[Any]] = {}
            for w in picked:
                by_line.setdefault((int(w[5]), int(w[6])), []).append(w)
            return [
                fitz.Rect(min(w[0] for w in grp), min(w[1] for w in grp), max(w[2] for w in grp), max(w[3] for w in grp)).quad
                for grp in by_line.values()
            ]
    hits = page.search_for(quote, quads=True)
    if not hits:
        return []
    q_norm = _norm_tok(quote)
    groups: list[list[Any]] = []
    if q_norm and hasattr(page, "get_textbox"):
        cur_grp: list[Any] = []
        acc = ""
        for h in hits:
            cur_grp.append(h)
            try:
                seg = _norm_tok(page.get_textbox(h.rect))
            except Exception:
                seg = ""
            if not seg:
                groups = []
                break
            acc += seg
            if q_norm in acc or len(acc) >= len(q_norm):
                groups.append(cur_grp)
                cur_grp, acc = [], ""
        else:
            if cur_grp:
                groups.append(cur_grp)
    if not groups:
        cur_grp = [hits[0]]
        for h in hits[1:]:
            prev = cur_grp[-1]
            pr, hr = prev.rect, h.rect
            lh = max(8.0, float(pr.y1 - pr.y0))
            if 0.5 < float(hr.y0 - pr.y0) <= max(24.0, 2.5 * lh) and float(hr.x0) < float(pr.x1):
                cur_grp.append(h)
            else:
                groups.append(cur_grp)
                cur_grp = [h]
        groups.append(cur_grp)
    if occurrence <= len(groups):
        return groups[occurrence - 1]
    return []


def _draw_top_bar(page: Any, left_tag: str, right_tag: str) -> None:
    fitz = _import_fitz()
    page.draw_rect(fitz.Rect(_MARGIN_L, 26, _MARGIN_L + 3.5, 41), color=None, fill=_TEAL)
    page.insert_htmlbox(
        fitz.Rect(_MARGIN_L + 9, 25, 390, 44),
        f"<div style='font-size:9.2pt;font-weight:bold;color:#111827'>{html.escape(left_tag)}</div>",
        css=_BASE_CSS,
    )
    page.insert_htmlbox(
        fitz.Rect(390, 25, _A4_W - _MARGIN_R, 44),
        f"<div style='font-size:8.6pt;color:#6B7280;text-align:right'>{html.escape(right_tag)}</div>",
        css=_BASE_CSS,
    )
    page.draw_line(fitz.Point(_MARGIN_L, 47), fitz.Point(_A4_W - _MARGIN_R, 47), color=_HAIRLINE, width=0.8)


def _draw_footer(page: Any, left_note: str, nav_label: str = "", nav_target: int | None = None) -> None:
    fitz = _import_fitz()
    page.draw_line(fitz.Point(_MARGIN_L, 796), fitz.Point(_A4_W - _MARGIN_R, 796), color=_HAIRLINE, width=0.8)
    page.insert_htmlbox(
        fitz.Rect(_MARGIN_L, 802, 375, 822),
        f"<div style='font-size:7.8pt;color:#6B7280'>{html.escape(left_note)}</div>",
        css=_BASE_CSS,
    )
    if nav_label and nav_target is not None:
        n_rect = fitz.Rect(380, 801, _A4_W - _MARGIN_R, 822)
        page.insert_htmlbox(
            n_rect,
            f"<div style='font-size:8.3pt;font-weight:bold;color:{_TEAL_HEX};text-align:right;text-decoration:underline'>{html.escape(nav_label)}</div>",
            css=_BASE_CSS,
        )
        page.insert_link({"kind": fitz.LINK_GOTO, "from": n_rect, "page": nav_target})


def _render_overview_page(p: Any, spec: dict[str, Any], *, front_pages: int) -> None:
    fitz = _import_fitz()
    ver_right = f"{spec['version_label']}  ·  A" if spec["version_label"] else "修订概览  ·  A"
    _draw_top_bar(p, f"{spec['paper_name']}  /  修订概览", ver_right)

    p.insert_htmlbox(
        fitz.Rect(_MARGIN_L, 55, _A4_W - _MARGIN_R, 108),
        f"<div style='font-size:16pt;font-weight:bold;color:#111827;margin-bottom:4pt'>{html.escape(spec['headline'])}</div>"
        f"<div style='font-size:8.8pt;color:#4B5563'>{html.escape(spec['delta_summary'])}</div>",
        css=_BASE_CSS,
    )

    items = spec["overview_items"]
    has_unch = bool(spec["unchanged_summary"])
    list_top, list_bot = 114.0, (636.0 if has_unch else 744.0)
    max_row_h = min(104.0, (list_bot - list_top) / max(1, len(items)))
    y = list_top
    for idx, it in enumerate(items, 1):
        p.draw_line(fitz.Point(_MARGIN_L, y), fitz.Point(_A4_W - _MARGIN_R, y), color=_HAIRLINE, width=0.6)
        p.insert_htmlbox(
            fitz.Rect(_MARGIN_L, y + 8, _MARGIN_L + 24, y + 28),
            f"<div style='font-size:11pt;font-weight:bold;color:{_TEAL_HEX}'>{idx:02d}</div>",
            css=_BASE_CSS,
        )
        box_h = max(36.0, max_row_h - 14.0)
        spare, _ = p.insert_htmlbox(
            fitz.Rect(_MARGIN_L + 28, y + 7, _A4_W - _MARGIN_R - 64, y + 7 + box_h),
            f"<div style='font-size:9.8pt;font-weight:bold;color:#111827;margin-bottom:3pt'>{html.escape(it['title'])}</div>"
            f"<div style='font-size:8.4pt;color:#374151;line-height:1.42'>{html.escape(it['summary'])}</div>",
            css=_BASE_CSS,
        )
        pg_rect = fitz.Rect(_A4_W - _MARGIN_R - 58, y + 8, _A4_W - _MARGIN_R, y + 24)
        p.insert_htmlbox(
            pg_rect,
            f"<div style='font-size:8.3pt;color:{_TEAL_HEX};text-align:right;text-decoration:underline'>第 {it['page']} 页</div>",
            css=_BASE_CSS,
        )
        p.insert_link({"kind": fitz.LINK_GOTO, "from": pg_rect, "page": front_pages + it["page"] - 1})
        used_h = min(max_row_h, max(44.0, (box_h - max(0.0, float(spare))) + 18.0))
        y += used_h
    p.draw_line(fitz.Point(_MARGIN_L, y), fitz.Point(_A4_W - _MARGIN_R, y), color=_HAIRLINE, width=0.6)

    if has_unch:
        box_y0 = y + 16.0
        est_lines = sum(max(1, (len(ln) + 46) // 47) for ln in spec["unchanged_summary"])
        box_h = min(744.0 - box_y0, max(54.0, 26.0 + est_lines * 14.5 + 10.0))
        box_y1 = box_y0 + box_h
        p.draw_rect(fitz.Rect(_MARGIN_L, box_y0, _A4_W - _MARGIN_R, box_y1), color=None, fill=_UNCHANGED_BG)
        p.draw_rect(fitz.Rect(_MARGIN_L, box_y0, _MARGIN_L + 3.0, box_y1), color=None, fill=_TEAL)
        body_html = "".join(f"<div style='margin-top:2pt'>{html.escape(ln)}</div>" for ln in spec["unchanged_summary"])
        p.insert_htmlbox(
            fitz.Rect(_MARGIN_L + 11, box_y0 + 8, _A4_W - _MARGIN_R - 10, box_y1 - 6),
            f"<div style='font-size:9.2pt;font-weight:bold;color:#111827;margin-bottom:2pt'>沿用旧稿的部分</div>"
            f"<div style='font-size:8.2pt;color:#374151;line-height:1.40'>{body_html}</div>",
            css=_BASE_CSS,
        )
        ly = min(762.0, box_y1 + 18.0)
    else:
        ly = min(762.0, y + 18.0)
    p.insert_htmlbox(fitz.Rect(_MARGIN_L, ly - 1, _MARGIN_L + 54, ly + 15), "<div style='font-size:8.2pt;font-weight:bold;color:#4B5563'>重点标注</div>", css=_BASE_CSS)
    lx = _MARGIN_L + 58
    for cat_key in ("added_evidence", "argument_shift", "needs_check"):
        info = HIGHLIGHT_CATEGORIES[cat_key]
        p.draw_rect(fitz.Rect(lx, ly + 1.5, lx + 10, ly + 11.5), color=None, fill=info["rgb"])
        p.insert_htmlbox(fitz.Rect(lx + 14, ly - 1, lx + 74, ly + 15), f"<div style='font-size:8.2pt;color:#374151'>{info['label']}</div>", css=_BASE_CSS)
        lx += 78

    nav_lbl = "B  查看证据复核与校读建议" if front_pages >= 2 else ""
    _draw_footer(p, "对照阅读本  /  页码沿用新版原稿，点击页码直接跳转。", nav_lbl, (1 if front_pages >= 2 else None))


def _render_review_page(p: Any, spec: dict[str, Any], *, front_pages: int) -> None:
    fitz = _import_fitz()
    rp = spec["review_page"]
    _draw_top_bar(p, f"{spec['paper_name']}  /  证据复核", f"{rp['header_tag']}  ·  B")

    y = 54.0
    p.insert_htmlbox(
        fitz.Rect(_MARGIN_L, y, _A4_W - _MARGIN_R, y + 48),
        f"<div style='font-size:15pt;font-weight:bold;color:#111827;margin-bottom:3pt'>{html.escape(rp['title'])}</div>"
        + (f"<div style='font-size:8.5pt;color:#4B5563'>{html.escape(rp['subtitle'])}</div>" if rp["subtitle"] else ""),
        css=_BASE_CSS,
    )
    y += 52.0

    if tb := rp.get("table"):
        p.insert_htmlbox(
            fitz.Rect(_MARGIN_L, y, 470, y + 18),
            f"<div style='font-size:10pt;font-weight:bold;color:#111827'>{html.escape(tb['title'])}</div>",
            css=_BASE_CSS,
        )
        if tb.get("source_label") and tb.get("source_page"):
            sr = fitz.Rect(475, y, _A4_W - _MARGIN_R, y + 16)
            lbl_s = html.escape(tb["source_label"])
            p.insert_htmlbox(sr, f"<div style='font-size:8.2pt;color:{_TEAL_HEX};text-align:right;text-decoration:underline'>{lbl_s}</div>", css=_BASE_CSS)
            p.insert_link({"kind": fitz.LINK_GOTO, "from": sr, "page": front_pages + tb["source_page"] - 1})
        y += 17.0
        if tb.get("meta"):
            p.insert_htmlbox(fitz.Rect(_MARGIN_L, y, _A4_W - _MARGIN_R, y + 15), f"<div style='font-size:7.8pt;color:#6B7280'>{html.escape(tb['meta'])}</div>", css=_BASE_CSS)
            y += 15.0
        th_html = "".join(f"<th>{html.escape(h)}</th>" for h in tb["headers"])
        hi_cls = ' class="hi"'
        tr_html = "".join(
            f"<tr{hi_cls if idx == tb['highlight_row'] else ''}>" + "".join(f"<td>{html.escape(c)}</td>" for c in r) + "</tr>"
            for idx, r in enumerate(tb["rows"])
        )
        tab_h = 26.0 + 19.5 * len(tb["rows"])
        p.insert_htmlbox(fitz.Rect(_MARGIN_L, y, _A4_W - _MARGIN_R, y + tab_h), f"<table><thead><tr>{th_html}</tr></thead><tbody>{tr_html}</tbody></table>", css=_BASE_CSS)
        y += tab_h + 12.0

    if db := rp.get("delta_bars"):
        p.insert_htmlbox(fitz.Rect(_MARGIN_L, y, 450, y + 16), f"<div style='font-size:9.8pt;font-weight:bold;color:#111827'>{html.escape(db['title'])}</div>", css=_BASE_CSS)
        if db.get("unit"):
            u_s = html.escape(db["unit"])
            p.insert_htmlbox(fitz.Rect(450, y, _A4_W - _MARGIN_R, y + 16), f"<div style='font-size:7.8pt;color:#6B7280;text-align:right'>单位：{u_s}</div>", css=_BASE_CSS)
        y += 20.0
        items = db["items"]
        max_abs = max(max(abs(it["value"]) for it in items), 1e-6)
        has_neg = any(it["value"] < 0 for it in items)
        lbl_x1 = _MARGIN_L + 110.0
        bar_l, bar_r = lbl_x1 + 10.0, _A4_W - _MARGIN_R - 52.0
        zero_x = bar_l + (bar_r - bar_l) * (0.28 if has_neg else 0.02)
        p.draw_line(fitz.Point(zero_x, y - 2), fitz.Point(zero_x, y + len(items) * 20.0 + 2), color=_ZERO_AXIS, width=0.8)
        for it in items:
            val = it["value"]
            p.insert_htmlbox(fitz.Rect(_MARGIN_L, y + 1, lbl_x1, y + 18), f"<div style='font-size:8.4pt;color:#374151'>{html.escape(it['label'])}</div>", css=_BASE_CSS)
            span_r, span_l = (bar_r - zero_x), (zero_x - bar_l)
            bw = (abs(val) / max_abs) * ((span_r if val >= 0 else span_l) * 0.92)
            rect = fitz.Rect(zero_x, y + 3, zero_x + max(2.0, bw), y + 14) if val >= 0 else fitz.Rect(zero_x - max(2.0, bw), y + 3, zero_x, y + 14)
            col, hex_c = (_TEAL, _TEAL_HEX) if val >= 0 else (_BURNT, _BURNT_HEX)
            p.draw_rect(rect, color=None, fill=col)
            sign_s = f"+{val:g}" if val > 0 else f"{val:g}"
            p.insert_htmlbox(
                fitz.Rect(bar_r + 4, y + 1, _A4_W - _MARGIN_R, y + 18),
                f"<div style='font-size:8.5pt;font-weight:bold;color:{hex_c};text-align:right'>{sign_s}</div>",
                css=_BASE_CSS,
            )
            y += 20.0
        if db.get("note"):
            p.insert_htmlbox(fitz.Rect(_MARGIN_L, y + 2, _A4_W - _MARGIN_R, y + 26), f"<div style='font-size:8pt;color:#4B5563'>{html.escape(db['note'])}</div>", css=_BASE_CSS)
            y += 26.0
        y += 6.0

    if fb_items := rp.get("feedback_items"):
        p.draw_line(fitz.Point(_MARGIN_L, y), fitz.Point(_A4_W - _MARGIN_R, y), color=_HAIRLINE, width=0.8)
        y += 8.0
        p.insert_htmlbox(
            fitz.Rect(_MARGIN_L, y, _A4_W - _MARGIN_R, y + 18),
            f"<div style='font-size:10.2pt;font-weight:bold;color:#111827'>校读与修订建议（{len(fb_items)} 处）</div>",
            css=_BASE_CSS,
        )
        y += 22.0
        avail_h = (724.0 if rp.get("footnote") else 784.0) - y
        max_step = max(52.0, min(100.0, avail_h / max(1, len(fb_items))))
        for idx, fb in enumerate(fb_items, 1):
            p.insert_htmlbox(fitz.Rect(_MARGIN_L, y, _MARGIN_L + 22, y + 18), f"<div style='font-size:9.8pt;font-weight:bold;color:{_BURNT_HEX}'>{idx:02d}</div>", css=_BASE_CSS)
            pg_w = 46.0 * len(fb["pages"])
            ft_s = html.escape(fb["title"])
            p.insert_htmlbox(
                fitz.Rect(_MARGIN_L + 24, y, _A4_W - _MARGIN_R - pg_w - 6, y + 18),
                f"<div style='font-size:9.2pt;font-weight:bold;color:#111827'>{ft_s}</div>",
                css=_BASE_CSS,
            )
            px = _A4_W - _MARGIN_R - pg_w
            for pg_num in fb["pages"]:
                pr = fitz.Rect(px, y, px + 44, y + 16)
                p.insert_htmlbox(pr, f"<div style='font-size:8pt;color:{_TEAL_HEX};text-align:right;text-decoration:underline'>第 {pg_num} 页</div>", css=_BASE_CSS)
                p.insert_link({"kind": fitz.LINK_GOTO, "from": pr, "page": front_pages + pg_num - 1})
                px += 46
            sug_html = (
                f"<div style='font-size:7.9pt;color:#0F766E;margin-top:2pt'>建议表述：{html.escape(fb['suggested_text'])}</div>"
                if fb.get("suggested_text") else ""
            )
            body_max_h = max(24.0, max_step - (34.0 if fb["links"] else 20.0))
            spare_b, _ = p.insert_htmlbox(
                fitz.Rect(_MARGIN_L + 24, y + 17, _A4_W - _MARGIN_R, y + 17 + body_max_h),
                f"<div style='font-size:8pt;color:#374151;line-height:1.38'>{html.escape(fb['body'])}</div>{sug_html}",
                css=_BASE_CSS,
            )
            used_b = min(body_max_h, max(16.0, body_max_h - max(0.0, float(spare_b))))
            next_y = y + 17.0 + used_b
            if fb["links"]:
                lx, ly_lk = _MARGIN_L + 24, next_y + 3.0
                for lk in fb["links"]:
                    lw = min(160.0, max(56.0, sum(8.5 if ord(c) > 127 else 4.6 for c in lk["label"]) + 10.0))
                    lr = fitz.Rect(lx, ly_lk, min(_A4_W - _MARGIN_R, lx + lw), ly_lk + 14)
                    p.insert_htmlbox(lr, f"<div style='font-size:7.6pt;color:{_TEAL_HEX};text-decoration:underline'>{html.escape(lk['label'])}</div>", css=_BASE_CSS)
                    p.insert_link({"kind": fitz.LINK_URI, "from": lr, "uri": lk["url"]})
                    lx += lw + 12.0
                next_y = ly_lk + 17.0
            y = next_y + 10.0

    if fn := rp.get("footnote"):
        fy0, fy1 = (fy := min(742.0, max(y + 6.0, 680.0))), min(786.0, fy + 42.0)
        p.draw_rect(fitz.Rect(_MARGIN_L, fy0, _A4_W - _MARGIN_R, fy1), color=None, fill=_MINT_BG)
        p.insert_htmlbox(
            fitz.Rect(_MARGIN_L + 10, fy0 + 9, _MARGIN_L + 58, fy1 - 6),
            f"<div style='font-size:8.4pt;font-weight:bold;color:{_TEAL_HEX}'>{html.escape(fn['label'])}</div>",
            css=_BASE_CSS,
        )
        p.insert_htmlbox(
            fitz.Rect(_MARGIN_L + 60, fy0 + 8, _A4_W - _MARGIN_R - 10, fy1 - 5),
            f"<div style='font-size:7.9pt;color:#374151;line-height:1.38'>{html.escape(fn['text'])}</div>",
            css=_BASE_CSS,
        )

    _draw_footer(p, "对照阅读本  /  页码沿用新版原稿，点击页码直接跳转。", "A  返回修订概览", 0)


def _overlay_manuscript_strip(page: Any, *, paper_name: str, orig_page: int, banner: str, has_review_page: bool) -> None:
    fitz = _import_fitz()
    w = float(page.rect.width)
    strip_l, strip_r = 32.0, w - 32.0
    page.draw_rect(fitz.Rect(strip_l, 4, strip_r, 24), color=None, fill=(1.0, 1.0, 1.0))
    page.draw_rect(fitz.Rect(strip_l, 8, strip_l + 3.0, 19), color=None, fill=_TEAL)
    nav_w = 88.0 if has_review_page else 46.0
    left_txt = f"{paper_name}  /  第 {orig_page} 页" + (f"   {banner}" if banner else "")
    page.insert_htmlbox(
        fitz.Rect(strip_l + 7, 7, strip_r - nav_w - 6, 23),
        f"<div style='font-size:7.4pt;color:#374151;white-space:nowrap;overflow:hidden'>{html.escape(left_txt)}</div>",
        css=_BASE_CSS,
    )
    ax0 = strip_r - nav_w
    a_rect = fitz.Rect(ax0, 7, ax0 + 40, 22)
    page.insert_htmlbox(a_rect, f"<div style='font-size:7.4pt;color:{_TEAL_HEX};text-align:right;text-decoration:underline'>A 概览</div>", css=_BASE_CSS)
    page.insert_link({"kind": fitz.LINK_GOTO, "from": a_rect, "page": 0})
    if has_review_page:
        b_rect = fitz.Rect(ax0 + 44, 7, strip_r, 22)
        page.insert_htmlbox(b_rect, f"<div style='font-size:7.4pt;color:{_TEAL_HEX};text-align:right;text-decoration:underline'>B 复核</div>", css=_BASE_CSS)
        page.insert_link({"kind": fitz.LINK_GOTO, "from": b_rect, "page": 1})
    page.draw_line(fitz.Point(strip_l, 24.5), fitz.Point(strip_r, 24.5), color=_HAIRLINE, width=0.6)


def build_starter_spec(new_pdf: Path, *, old_pdf: Path | None = None, paper_name: str = "") -> dict[str, Any]:
    """Inspect compiled PDF(s) (0 LLM tokens) and emit a starter revision-comparison spec JSON."""
    fitz = _import_fitz()
    for lbl, p in (("new_pdf", new_pdf), ("old_pdf", old_pdf)):
        if p is None:
            continue
        if _has_reparse_ancestor(p):
            raise ValueError(f"refusing symlink/junction {lbl}: {p}")
        rp = p.expanduser().resolve(strict=True)
        if not rp.is_file() or rp.stat().st_size > _MAX_PDF_BYTES:
            raise ValueError(f"unreadable or oversize {lbl}: {p}")
    new_doc = fitz.open(str(new_pdf.expanduser().resolve()))
    try:
        new_st = _pdf_stats(new_doc)
    finally:
        new_doc.close()
    old_st = None
    changed_pages: list[int] = []
    if old_pdf is not None:
        old_doc = fitz.open(str(old_pdf.expanduser().resolve()))
        try:
            old_st = _pdf_stats(old_doc)
        finally:
            old_doc.close()
        for idx in range(new_st["pages"]):
            nt = " ".join(new_st["page_texts"][idx].split())
            ot = " ".join(old_st["page_texts"][idx].split()) if idx < old_st["pages"] else ""
            if difflib.SequenceMatcher(None, ot, nt).ratio() < 0.985:
                changed_pages.append(idx + 1)
    eff_name = paper_name.strip() or new_pdf.stem
    sample_pages = changed_pages[:5] or [1]
    return {
        "paper_name": eff_name,
        "version_label": f"{old_pdf.stem} -> {new_pdf.stem}" if old_pdf else "修订版",
        "headline": f"{eff_name} 本轮修订要点",
        "delta_summary": _auto_delta_summary(new_st, old_st),
        "overview_items": [
            {"title": f"第 {pg} 页改动摘要（待填写）", "page": pg, "summary": "填写旧稿与新稿的核心变化及证据锚点。"}
            for pg in sample_pages
        ],
        "unchanged_summary": ["核心公式与未修改主表结果沿用旧稿（按实际核对填写）。"],
        "page_banners": [{"page": pg, "summary": "本页核心修订一句话摘要"} for pg in sample_pages],
        "highlights": [],
        "changed_pages_detected": changed_pages,
    }


def build_revision_pdf(
    new_pdf: Path,
    spec_data: dict[str, Any],
    *,
    out_pdf: Path,
    old_pdf: Path | None = None,
    strict_quotes: bool = True,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Build lossless annotated revision-comparison PDF with fail-closed quote & path checks."""
    fitz = _import_fitz()
    for lbl, p in (("new_pdf", new_pdf), ("old_pdf", old_pdf), ("out_pdf", out_pdf)):
        if p is not None and _has_reparse_ancestor(p):
            raise ValueError(f"refusing symlink/junction {lbl}: {p}")
    new_res = new_pdf.expanduser().resolve(strict=True)
    if not new_res.is_file() or new_res.stat().st_size > _MAX_PDF_BYTES:
        raise ValueError(f"unreadable or oversize PDF: {new_pdf}")
    if _same_file(out_pdf, new_res) or (old_pdf is not None and _same_file(out_pdf, old_pdf)):
        raise ValueError(f"refusing to overwrite input PDF: {out_pdf}")

    src_doc = fitz.open(str(new_res))
    try:
        orig_pages = len(src_doc)
        ok_s, clean, err_s = validate_revision_spec(spec_data, page_count=orig_pages)
        if not ok_s:
            raise ValueError(f"invalid revision spec: {err_s}")
        new_st = _pdf_stats(src_doc)
        old_st = None
        if old_pdf is not None:
            old_res = old_pdf.expanduser().resolve(strict=True)
            if not old_res.is_file() or old_res.stat().st_size > _MAX_PDF_BYTES:
                raise ValueError(f"unreadable or oversize old PDF: {old_pdf}")
            od = fitz.open(str(old_res))
            try:
                old_st = _pdf_stats(od)
            finally:
                od.close()
        if not clean["delta_summary"]:
            clean["delta_summary"] = _auto_delta_summary(new_st, old_st)

        front_pages = 2 if clean["review_page"] is not None else 1
        out_doc = fitz.open()
        try:
            for _ in range(front_pages):
                out_doc.new_page(width=_A4_W, height=_A4_H)
            out_doc.insert_pdf(src_doc)
            _render_overview_page(out_doc[0], clean, front_pages=front_pages)
            if clean["review_page"] is not None:
                _render_review_page(out_doc[1], clean, front_pages=front_pages)
            hl_by_page: dict[int, list[dict[str, Any]]] = {}
            for hl in clean["highlights"]:
                hl_by_page.setdefault(hl["page"], []).append(hl)
            matched_n, unmatched = 0, []
            for idx, hl in enumerate(clean["highlights"], 1):
                pg = out_doc[front_pages + hl["page"] - 1]
                quads = _locate_quote_quads(pg, hl["quote"], occurrence=hl["occurrence"])
                if not quads:
                    unmatched.append({"index": idx, "page": hl["page"], "quote": hl["quote"]})
                    continue
                cat = HIGHLIGHT_CATEGORIES[hl["category"]]
                annot = pg.add_highlight_annot(quads)
                annot.set_colors(stroke=cat["rgb"])
                annot.set_opacity(cat["opacity"])
                annot.set_info(title=f"{clean['paper_name']}  /  {cat['label']}", subject=cat["label"], content=hl["note"])
                annot.update()
                matched_n += 1

            if strict_quotes and unmatched:
                sample = "; ".join(f"p.{u['page']} {u['quote'][:45]!r}" for u in unmatched[:4])
                raise ValueError(f"{len(unmatched)} highlight quote(s) not found on target PDF page(s): {sample}")

            # Overlay top-margin nav strip AFTER highlight matching so quotes never match injected header text
            strip_pages = set(clean["page_banners"].keys()) | set(hl_by_page.keys()) | {1}
            for orig_p in sorted(strip_pages):
                pg = out_doc[front_pages + orig_p - 1]
                banner = clean["page_banners"].get(orig_p) or next((it["title"] for it in clean["overview_items"] if it["page"] == orig_p), "")
                _overlay_manuscript_strip(pg, paper_name=clean["paper_name"], orig_page=orig_p, banner=banner, has_review_page=(front_pages == 2))
            toc: list[list[Any]] = [[1, "A  修订概览", 1]]
            if front_pages == 2:
                toc.append([1, "B  证据复核与校读建议", 2])
            if clean["toc_highlights"]:
                toc.append([1, "重点对照", front_pages + clean["toc_highlights"][0]["page"]])
                for th in clean["toc_highlights"]:
                    toc.append([2, th["title"], front_pages + th["page"]])
            orig_toc = src_doc.get_toc() or []
            toc.append([1, f"{clean['version_label'] or '新版'} · 原文目录", front_pages + 1])
            for lvl, ttl, pno in orig_toc:
                if isinstance(pno, int) and 1 <= pno <= orig_pages:
                    toc.append([min(lvl + 1, 6), str(ttl), front_pages + pno])
            out_doc.set_toc(toc)
            out_doc.set_metadata({
                "title": f"{clean['paper_name']} | 修订对照（{clean['version_label']}）" if clean["version_label"] else f"{clean['paper_name']} | 修订对照",
                "subject": f"中文导读及三色高亮批注；原稿页码 1–{orig_pages}。",
                "creator": "RDS revision-pdf",
            })

            if not dry_run:
                out_dst = out_pdf.expanduser()
                out_dst.parent.mkdir(parents=True, exist_ok=True)
                fd, tmp_name = tempfile.mkstemp(prefix=".rds_revpdf_", suffix=".pdf", dir=str(out_dst.parent))
                os.close(fd)
                try:
                    out_doc.save(tmp_name, garbage=3, deflate=True)
                    os.replace(tmp_name, out_dst)
                except BaseException:
                    try:
                        os.unlink(tmp_name)
                    except OSError:
                        pass
                    raise

            return {
                "ok": True,
                "dry_run": dry_run,
                "output_pdf": str(out_pdf),
                "front_pages": front_pages,
                "original_pages": orig_pages,
                "total_pages": front_pages + orig_pages,
                "highlights_requested": len(clean["highlights"]),
                "highlights_matched": matched_n,
                "highlights_unmatched": unmatched,
                "toc_entries": len(toc),
            }
        finally:
            out_doc.close()
    finally:
        src_doc.close()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build lossless annotated Revision-Comparison PDF (`rds revision-pdf`).")
    ap.add_argument("new_pdf", type=Path, help="Compiled new manuscript PDF")
    ap.add_argument("--spec", type=Path, default=None, help="JSON spec defining overview, optional review page, and 3-color highlights")
    ap.add_argument("-o", "--out", type=Path, default=None, help="Output annotated PDF path")
    ap.add_argument("--old", type=Path, default=None, help="Optional old manuscript PDF for automatic page/table/figure delta summary")
    ap.add_argument("--init-spec", type=Path, default=None, help="Write a starter revision spec JSON from new_pdf (and optional --old) and exit")
    ap.add_argument("--paper-name", default="", help="Paper short name for --init-spec")
    ap.add_argument("--allow-unmatched-quotes", action="store_true", help="Warn instead of failing closed if a highlight quote is not found")
    ap.add_argument("--dry-run", action="store_true", help="Validate spec, render in memory, and verify all quotes without writing output PDF")
    ap.add_argument("--json", dest="as_json", action="store_true", help="Emit JSON summary")
    args = ap.parse_args(argv)

    if args.init_spec is not None:
        dst = args.init_spec.expanduser()
        if _has_reparse_ancestor(dst):
            print(f"rds revision-pdf: refusing symlink/junction --init-spec: {args.init_spec}", file=sys.stderr)
            return 2
        try:
            starter = build_starter_spec(args.new_pdf, old_pdf=args.old, paper_name=args.paper_name)
        except (ValueError, OSError, RuntimeError) as exc:
            print(f"rds revision-pdf: {exc}", file=sys.stderr)
            return 2
        if _same_file(dst, args.new_pdf) or (args.old is not None and _same_file(dst, args.old)):
            print(f"rds revision-pdf: refusing to overwrite input PDF: {dst}", file=sys.stderr)
            return 2
        dst.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_s = tempfile.mkstemp(prefix=".rds_revspec_", suffix=".tmp", dir=str(dst.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(starter, ensure_ascii=False, indent=2) + "\n")
            os.replace(tmp_s, dst)
        except BaseException:
            try:
                os.unlink(tmp_s)
            except OSError:
                pass
            raise
        print(json.dumps({"ok": True, "init_spec": str(dst), "changed_pages": starter["changed_pages_detected"]}, ensure_ascii=False))
        return 0

    if args.spec is None:
        print("rds revision-pdf: --spec <rev_spec.json> is required (or pass --init-spec <out.json> to scaffold one)", file=sys.stderr)
        return 2
    sp = args.spec.expanduser()
    if _has_reparse_ancestor(sp):
        print(f"rds revision-pdf: refusing symlink/junction --spec: {args.spec}", file=sys.stderr)
        return 2
    try:
        sr = sp.resolve(strict=True)
        if not sr.is_file() or sr.stat().st_size > _MAX_SPEC_BYTES:
            raise ValueError(f"unreadable or oversize --spec: {args.spec}")
        spec_obj = json.loads(sr.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, RecursionError) as exc:
        print(f"rds revision-pdf: invalid --spec ({args.spec}): {exc}", file=sys.stderr)
        return 2

    out_pdf = args.out or args.new_pdf.with_name(f"{args.new_pdf.stem}_revision_diff.pdf")
    if _same_file(out_pdf, sp):
        print(f"rds revision-pdf: refusing to overwrite --spec: {out_pdf}", file=sys.stderr)
        return 2
    try:
        res = build_revision_pdf(
            args.new_pdf, spec_obj, out_pdf=out_pdf, old_pdf=args.old,
            strict_quotes=not args.allow_unmatched_quotes, dry_run=args.dry_run,
        )
    except (ValueError, OSError, RuntimeError) as exc:
        print(f"rds revision-pdf: {exc}", file=sys.stderr)
        return 2
    if args.as_json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(
            f"REVISION_PDF [{'DRY_RUN' if res['dry_run'] else 'OK'}] {res['output_pdf']} "
            f"(pages={res['front_pages']}+{res['original_pages']}={res['total_pages']}, "
            f"highlights={res['highlights_matched']}/{res['highlights_requested']}, toc={res['toc_entries']})"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
