"""PDF-layout-faithful bilingual (ZH primary + collapsible EN) HTML manuscript builder (0 LLM tokens).

Supports TWO modes cleanly:
1. Single-Source EN Mode (default & recommended from Stage 1 onward): English `.tex` is the sole
   authoritative source; every translatable block is bound by content SHA-1 in `zh_cache.json`
   (`--export-pending` / `--apply-zh`), eliminating parallel `sections_zh/*.tex` drift forever.
2. Legacy Paired Mode: aligns explicit `--zh` + `--en` (or `main_zh.tex` + `main_en.tex`) with
   explicit drift warnings if paragraph counts diverge.
Includes `.bib` author-year citation rendering, preamble `\\newcommand` expansion, embedded figures,
3-line booktabs tables, KaTeX math + V8-verified offline Unicode fallback, and two-column PDF CSS.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import html
import json
import mimetypes
import re
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

_INPUT_RE = re.compile(r"\\(?:input|include)\{([^}]+)\}")
_TITLE_RE = re.compile(r"\\title(?:\[[^\]]*\])?\{((?:[^{}]|\{[^{}]*\})*)\}", re.S)
_AUTHOR_RE = re.compile(r"\\author\{((?:[^{}]|\{[^{}]*\})*)\}", re.S)
_ABS_RE = re.compile(r"\\begin\{abstract\}([\s\S]*?)\\end\{abstract\}", re.I)
_SEC_SPLIT_RE = re.compile(r"(\\(?:section|subsection)\*?(?:\[[^\]]*\])?\{(?:[^{}]|\{[^{}]*\})*\})")
_FIG_RE = re.compile(r"\\begin\{(figure\*?)\}([\s\S]*?)\\end\{\1\}", re.I)
_TAB_RE = re.compile(r"\\begin\{(table\*?)\}([\s\S]*?)\\end\{\1\}", re.I)
_DISP_MATH_RE = re.compile(
    r"(\\begin\{(?:equation|align|gather|multline)\*?\}[\s\S]*?\\end\{(?:equation|align|gather|multline)\*?\}|\\\[[\s\S]*?\\\]|\$\$[\s\S]*?\$\$)",
    re.S,
)
_THM_RE = re.compile(
    r"\\begin\{(theorem|lemma|proposition|corollary|definition|remark)\}(?:\[([^\]]*)\])?([\s\S]*?)\\end\{\1\}",
    re.I,
)
_LIST_RE = re.compile(r"\\begin\{(itemize|enumerate)\}([\s\S]*?)\\end\{\1\}", re.I)
_CAPTION_RE = re.compile(r"\\caption(?:\[[^\]]*\])?\{((?:[^{}]|\{(?:[^{}]|\{[^{}]*\})*\})*)\}", re.S)
_IMG_RE = re.compile(r"\\includegraphics(?:\[[^\]]*\])?\{([^}]+)\}")
_TABULAR_RE = re.compile(r"\\begin\{tabular\*?\}(?:\{[^}]*\})?(?:\[[^\]]*\])?\{[^}]*\}([\s\S]*?)\\end\{tabular\*?\}", re.I)
_NEWCMD0_RE = re.compile(r"\\(?:re)?newcommand\*?\{\\([A-Za-z]+)\}(?:\[0\])?\{((?:[^{}]|\{[^{}]*\})*)\}")
_NEWCMD1_RE = re.compile(r"\\(?:re)?newcommand\*?\{\\([A-Za-z]+)\}\[1\]\{((?:[^{}]|\{[^{}]*\})*)\}")
_BIB_ENTRY_RE = re.compile(r"@\w+\s*\{\s*([^,\s]+)\s*,([\s\S]*?)\n\s*\}", re.M)


def _strip_comments(tex: str) -> str:
    return re.sub(r"(?<!\\)%[^\n]*", "", tex)


def _block_hash(
    raw_en: str,
    *,
    bib_map: dict[str, str] | None = None,
    m0: dict[str, str] | None = None,
    m1: dict[str, str] | None = None,
) -> str:
    """Hash canonical post-macro, post-bib rendered English so macro or .bib edits invalidate stale ZH cache entries."""
    rendered = _render_inline_tex(raw_en, bib_map=bib_map, m0=m0, m1=m1)
    norm = re.sub(r"\s+", " ", rendered.strip())
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()[:12]


def _extract_macros(tex: str) -> tuple[dict[str, str], dict[str, str]]:
    """Extract simple 0-arg and 1-arg `\\newcommand` definitions from preamble."""
    pre = tex.split("\\begin{document}", 1)[0] if "\\begin{document}" in tex else tex[:4000]
    m0 = {m.group(1): m.group(2) for m in _NEWCMD0_RE.finditer(pre)}
    m1 = {m.group(1): m.group(2) for m in _NEWCMD1_RE.finditer(pre)}
    return m0, m1


def _expand_macros(text: str, m0: dict[str, str], m1: dict[str, str]) -> str:
    if not m0 and not m1:
        return text
    out = text
    for name, body in m1.items():
        pat = re.compile(rf"\\{re.escape(name)}\{{((?:[^{{}}]|\{{[^{{}}]*\}})*)\}}")
        out = pat.sub(lambda m, b=body: b.replace("#1", m.group(1)), out)
    for name, body in m0.items():
        pat = re.compile(rf"\\{re.escape(name)}(?![A-Za-z])(?:\{{\}})?")
        out = pat.sub(lambda _m, b=body: b, out)
    return out


def _parse_bib_map(search_roots: list[Path], *, explicit_bib: Path | None = None) -> dict[str, str]:
    """Build `{cite_key: 'Surname et al., Year'}` map from discovered `.bib` files."""
    bibs: list[Path] = []
    if explicit_bib and explicit_bib.is_file():
        bibs.append(explicit_bib)
    for root in search_roots:
        if root.is_dir():
            for p in sorted(root.glob("*.bib")):
                if p not in bibs:
                    bibs.append(p)
    cmap: dict[str, str] = {}
    for bp in bibs:
        raw = bp.read_text(encoding="utf-8-sig", errors="replace")
        for m in _BIB_ENTRY_RE.finditer(raw):
            key = m.group(1).strip()
            body = m.group(2)
            am = re.search(r"\bauthor\s*=\s*(?:\{((?:[^{}]|\{[^{}]*\})*)\}|\"([^\"]*)\")", body, re.I)
            ym = re.search(r"\byear\s*=\s*[\{\"']?(\d{4})", body, re.I)
            yr = ym.group(1) if ym else ""
            auth_raw = (am.group(1) or am.group(2) or "") if am else ""
            auth_clean = re.sub(r"[{}]", "", auth_raw).strip()
            authors = [a.strip() for a in re.split(r"\s+and\s+", auth_clean, flags=re.I) if a.strip()]
            surnames = []
            for a in authors:
                surnames.append(a.split(",", 1)[0].strip() if "," in a else a.split()[-1].strip())
            if not surnames:
                lbl = key
            elif len(surnames) == 1:
                lbl = f"{surnames[0]}, {yr}" if yr else surnames[0]
            elif len(surnames) == 2:
                lbl = f"{surnames[0]} & {surnames[1]}, {yr}" if yr else f"{surnames[0]} & {surnames[1]}"
            else:
                lbl = f"{surnames[0]} et al., {yr}" if yr else f"{surnames[0]} et al."
            cmap[key] = lbl
    return cmap


def _expand_inputs(path: Path, seen: set[Path] | None = None, *, root_dir: Path | None = None) -> str:
    visited = seen if seen is not None else set()
    rp = path.resolve()
    if rp in visited or not rp.is_file():
        return ""
    visited.add(rp)
    base = (root_dir or rp.parent).resolve()
    raw = _strip_comments(rp.read_text(encoding="utf-8-sig", errors="replace"))

    def _repl(m: re.Match[str]) -> str:
        rel = m.group(1).strip()
        for cand in (rp.parent / rel, rp.parent / f"{rel}.tex", base / rel, base / f"{rel}.tex"):
            if cand.is_file():
                return "\n" + _expand_inputs(cand, visited, root_dir=base) + "\n"
        return ""

    return _INPUT_RE.sub(_repl, raw)


def _load_edition_tex(source: Path) -> str:
    if source.is_file():
        return _expand_inputs(source, root_dir=source.parent)
    if source.is_dir():
        texs = sorted(p for p in source.glob("*.tex") if p.is_file())
        return "\n\n".join(_expand_inputs(p, root_dir=source.parent) for p in texs)
    return ""


def discover_bilingual_sources(
    target: Path, *, zh_path: Path | None = None, en_path: Path | None = None
) -> tuple[Path, Path | None, Path]:
    """Return `(paper_root, zh_source_or_None, en_source)`. Supports single-source EN-only repos cleanly."""
    if target.is_file() and en_path is None:
        en_path = target
    root = target if target.is_dir() else target.parent
    zh = zh_path
    en = en_path
    if zh is None:
        for cand in (
            root / "main_zh.tex", root / "paper_zh.tex", root / "latex" / "main_zh.tex",
            root / "sections_zh", root / "latex" / "sections_zh",
        ):
            if cand.exists():
                zh = cand
                break
    if en is None:
        for cand in (
            root / "main_en.tex", root / "main.tex", root / "paper_en.tex", root / "paper.tex",
            root / "latex" / "main_en.tex", root / "latex" / "main.tex",
            root / "sections_en", root / "latex" / "sections_en",
        ):
            if cand.exists():
                en = cand
                break
    if en is None:
        raise FileNotFoundError(f"Could not locate English LaTeX source under {root}")
    paper_root = en.parent.parent if en.name in ("sections_en", "sections_zh") else en.parent
    return paper_root, zh, en


def _render_inline_tex(text: str, *, bib_map: dict[str, str] | None = None, m0: dict[str, str] | None = None, m1: dict[str, str] | None = None) -> str:
    """Convert inline LaTeX markup to clean HTML while keeping `$...$` math intact and resolving `.bib` citations."""
    work = _expand_macros(text, m0 or {}, m1 or {})
    math_tokens: list[str] = []

    def _stash_math(m: re.Match[str]) -> str:
        idx = len(math_tokens)
        math_tokens.append(m.group(0))
        return f"@@MATH{idx}@@"

    s = re.sub(r"(?<!\\)\$\$[\s\S]*?(?<!\\)\$\$|(?<!\\)\$(?!\$)(?:\\.|[^$\\])+(?<!\\)\$", _stash_math, work)
    s = re.sub(r"\\label\{[^}]*\}", "", s)
    s = s.replace("~", " ").replace(r"\%", "%").replace(r"\_", "_").replace(r"\&", "&").replace(r"\#", "#")
    s = s.replace("---", "\u2014").replace("--", "\u2013").replace("``", "\u201c").replace("''", "\u201d")
    s = html.escape(s, quote=False)

    bm = bib_map or {}

    def _fmt_cite(m: re.Match[str]) -> str:
        cmd = m.group(1).lower()
        keys = [k.strip() for k in m.group(2).split(",") if k.strip()]
        if not bm or not any(k in bm for k in keys):
            return f'<span class="cite">[{", ".join(keys)}]</span>'
        resolved = [bm.get(k, k) for k in keys]
        if cmd in ("citet", "textcite") and len(resolved) == 1 and ", " in resolved[0]:
            who, yr = resolved[0].rsplit(", ", 1)
            return f'<span class="cite">{html.escape(who)} ({html.escape(yr)})</span>'
        return f'<span class="cite">({html.escape("; ".join(resolved))})</span>'

    for _ in range(3):
        s = re.sub(r"\\textbf\{([^{}]*)\}", r"<strong>\1</strong>", s)
        s = re.sub(r"\\(?:emph|textit)\{([^{}]*)\}", r"<em>\1</em>", s)
        s = re.sub(r"\\texttt\{([^{}]*)\}", r"<code>\1</code>", s)
        s = re.sub(r"\\(cite[a-zA-Z*]*|textcite)(?:\[[^\]]*\])*\{([^{}]*)\}", _fmt_cite, s)
        s = re.sub(r"\\(?:ref|eqref|cref|Cref|autoref)\{([^{}]*)\}", r'<span class="xref">\1</span>', s)
        s = re.sub(r"\\url\{([^{}]*)\}", r'<a href="\1" target="_blank" rel="noopener">\1</a>', s)
    s = re.sub(r"\\[a-zA-Z]+\*?(?:\[[^\]]*\])?\{([^{}]*)\}", r"\1", s)
    s = re.sub(r"\\(?:par|noindent|vspace\*?\{[^}]*\}|hspace\*?\{[^}]*\}|centering|small|footnotesize|normalsize)\b", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    for idx, tok in enumerate(math_tokens):
        s = s.replace(f"@@MATH{idx}@@", html.escape(tok, quote=False))
    return s


def _resolve_image_src(img_ref: str, search_roots: list[Path], *, embed: bool) -> str:
    clean = img_ref.strip().strip('"').strip("'")
    candidates: list[Path] = []
    for base in search_roots:
        p = base / clean
        if p.suffix:
            candidates.extend([p, p.with_suffix(".png"), p.with_suffix(".svg"), p.with_suffix(".jpg"), p.with_suffix(".pdf")])
        else:
            candidates.extend([p.with_suffix(ext) for ext in (".png", ".svg", ".jpg", ".jpeg", ".pdf")])
    chosen = next((c for c in candidates if c.is_file()), None)
    if chosen is None:
        return ""
    if chosen.suffix.lower() == ".pdf":
        png_sib = chosen.with_suffix(".png")
        if png_sib.is_file():
            chosen = png_sib
        else:
            try:
                import fitz  # type: ignore

                doc = fitz.open(str(chosen))
                pix = doc[0].get_pixmap(dpi=220)
                data = pix.tobytes("png")
                doc.close()
                return "data:image/png;base64," + base64.b64encode(data).decode("ascii")
            except Exception:
                return chosen.as_uri()
    if embed:
        mime = mimetypes.guess_type(chosen.name)[0] or "image/png"
        return f"data:{mime};base64," + base64.b64encode(chosen.read_bytes()).decode("ascii")
    return chosen.as_uri()


def _parse_booktabs_table(tab_body: str, *, bib_map: dict[str, str], m0: dict[str, str], m1: dict[str, str]) -> str:
    m = _TABULAR_RE.search(tab_body)
    if not m:
        return ""
    inner = re.sub(r"\\(?:toprule|midrule|bottomrule|hline|cline\{[^}]*\}|cmidrule(?:\([^)]*\))?\{[^}]*\})", "\n@@RULE@@\n", m.group(1))
    raw_rows = [r.strip() for r in re.split(r"\\\\(?:\[[^\]]*\])?", inner) if r.strip()]
    head_rows: list[str] = []
    body_rows: list[str] = []
    in_body = False
    for r in raw_rows:
        has_rule = "@@RULE@@" in r
        clean_r = r.replace("@@RULE@@", "").strip()
        if not clean_r:
            if head_rows:
                in_body = True
            continue
        cells = [c.strip() for c in clean_r.split("&")]
        tag = "td" if in_body else "th"
        rendered_cells = []
        for c in cells:
            mc = re.match(r"\\multicolumn\{(\d+)\}\{[^}]*\}\{([\s\S]*)\}$", c)
            if mc:
                rendered_cells.append(f'<{tag} colspan="{mc.group(1)}">{_render_inline_tex(mc.group(2), bib_map=bib_map, m0=m0, m1=m1)}</{tag}>')
            else:
                rendered_cells.append(f"<{tag}>{_render_inline_tex(c, bib_map=bib_map, m0=m0, m1=m1)}</{tag}>")
        row_html = "<tr>" + "".join(rendered_cells) + "</tr>"
        (body_rows if in_body else head_rows).append(row_html)
        if has_rule and head_rows and not in_body:
            in_body = True
    if not body_rows and len(head_rows) > 1:
        body_rows = head_rows[1:]
        head_rows = head_rows[:1]
    thead = f"<thead>{''.join(head_rows)}</thead>" if head_rows else ""
    tbody = f"<tbody>{''.join(body_rows)}</tbody>" if body_rows else ""
    return f'<div class="tbl-wrap"><table class="booktabs">{thead}{tbody}</table></div>'


def _extract_blocks(section_body: str, *, bib_map: dict[str, str], m0: dict[str, str], m1: dict[str, str]) -> list[dict[str, Any]]:
    tokens: list[dict[str, Any]] = []
    placeholder_map: dict[str, dict[str, Any]] = {}

    def _stash(kind: str, payload: dict[str, Any]) -> str:
        key = f"@@BLK_{len(placeholder_map)}@@"
        placeholder_map[key] = {"kind": kind, **payload}
        return f"\n\n{key}\n\n"

    work = _FIG_RE.sub(lambda m: _stash("figure", {"wide": m.group(1).endswith("*"), "raw": m.group(2)}), section_body)
    work = _TAB_RE.sub(lambda m: _stash("table", {"wide": m.group(1).endswith("*"), "raw": m.group(2)}), work)
    work = _THM_RE.sub(lambda m: _stash("theorem", {"env": m.group(1).title(), "title": (m.group(2) or "").strip(), "raw": m.group(3)}), work)
    work = _LIST_RE.sub(lambda m: _stash("list", {"ordered": m.group(1).lower() == "enumerate", "raw": m.group(2)}), work)
    work = _DISP_MATH_RE.sub(lambda m: _stash("math", {"raw": _expand_macros(m.group(1), m0, m1)}), work)

    for chunk in re.split(r"\n\s*\n+", work):
        c = chunk.strip()
        if not c:
            continue
        if c in placeholder_map:
            tokens.append(placeholder_map[c])
        else:
            for p in re.split(r"(@@BLK_\d+@@)", c):
                ps = p.strip()
                if not ps:
                    continue
                if ps in placeholder_map:
                    tokens.append(placeholder_map[ps])
                else:
                    rendered = _render_inline_tex(ps, bib_map=bib_map, m0=m0, m1=m1)
                    if rendered:
                        tokens.append({"kind": "para", "html": rendered, "raw": ps, "hash": _block_hash(ps, bib_map=bib_map, m0=m0, m1=m1)})
    return tokens


def _parse_document(tex: str, *, bib_map: dict[str, str]) -> dict[str, Any]:
    m0, m1 = _extract_macros(tex)
    body = tex
    m_doc = re.search(r"\\begin\{document\}([\s\S]*?)\\end\{document\}", tex)
    if m_doc:
        body = m_doc.group(1)
    title_m = _TITLE_RE.search(tex)
    author_m = _AUTHOR_RE.search(tex)
    abs_m = _ABS_RE.search(body)
    abstract = abs_m.group(1).strip() if abs_m else ""
    if abs_m:
        body = body[: abs_m.start()] + "\n" + body[abs_m.end() :]
    body = re.sub(r"\\maketitle\b|\\bibliographystyle\{[^}]*\}|\\bibliography\{[^}]*\}", "", body)

    parts = _SEC_SPLIT_RE.split(body)
    sections: list[dict[str, Any]] = []
    if parts[0].strip():
        pre_blks = _extract_blocks(parts[0], bib_map=bib_map, m0=m0, m1=m1)
        if pre_blks:
            sections.append({"level": 1, "title": "", "title_raw": "", "blocks": pre_blks})
    i = 1
    while i + 1 < len(parts):
        hdr, content = parts[i], parts[i + 1]
        hm = re.match(r"\\(section|subsection)\*?(?:\[[^\]]*\])?\{([\s\S]*)\}$", hdr.strip())
        lvl = 2 if (hm and hm.group(1) == "subsection") else 1
        traw = hm.group(2).strip() if hm else ""
        title = _render_inline_tex(traw, bib_map=bib_map, m0=m0, m1=m1) if traw else ""
        sections.append({"level": lvl, "title": title, "title_raw": traw, "blocks": _extract_blocks(content, bib_map=bib_map, m0=m0, m1=m1)})
        i += 2
    title_raw = title_m.group(1).strip() if title_m else ""
    return {
        "title_raw": title_raw,
        "title": _render_inline_tex(title_raw, bib_map=bib_map, m0=m0, m1=m1) if title_raw else "",
        "author": _render_inline_tex(author_m.group(1), bib_map=bib_map, m0=m0, m1=m1) if author_m else "",
        "abstract": abstract,
        "sections": sections,
        "bib_map": bib_map,
        "m0": m0,
        "m1": m1,
    }


def _load_zh_cache(cache_path: Path) -> dict[str, dict[str, str]]:
    if not cache_path.is_file():
        return {}
    try:
        obj = json.loads(cache_path.read_text(encoding="utf-8-sig"))
        blocks = obj.get("blocks") if isinstance(obj, dict) else None
        return dict(blocks) if isinstance(blocks, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_zh_cache(cache_path: Path, blocks: dict[str, dict[str, str]]) -> None:
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps({"schema": "rds_bilingual_cache_v1", "blocks": blocks}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def collect_translatable_units(en_doc: dict[str, Any]) -> list[dict[str, str]]:
    """Return ordered content-hashed translatable units from the authoritative English document."""
    bm = en_doc.get("bib_map")
    m0 = en_doc.get("m0") or {}
    m1 = en_doc.get("m1") or {}
    units: list[dict[str, str]] = []
    if en_doc["title_raw"]:
        units.append({"hash": _block_hash(en_doc["title_raw"], bib_map=bm, m0=m0, m1=m1), "kind": "title", "en": _expand_macros(en_doc["title_raw"], m0, m1)})
    if en_doc["abstract"]:
        units.append({"hash": _block_hash(en_doc["abstract"], bib_map=bm, m0=m0, m1=m1), "kind": "abstract", "en": _expand_macros(en_doc["abstract"], m0, m1)})
    for s_idx, sec in enumerate(en_doc["sections"], 1):
        if sec["title_raw"]:
            units.append({"hash": _block_hash(sec["title_raw"], bib_map=bm, m0=m0, m1=m1), "kind": f"section_{s_idx}", "en": _expand_macros(sec["title_raw"], m0, m1)})
        for blk in sec["blocks"]:
            k = blk["kind"]
            if k in ("para", "theorem", "list"):
                units.append({"hash": _block_hash(blk["raw"], bib_map=bm, m0=m0, m1=m1), "kind": k, "en": _expand_macros(blk["raw"], m0, m1)})
            elif k in ("figure", "table"):
                cm = _CAPTION_RE.search(blk["raw"])
                if cm:
                    raw_c = cm.group(1).strip()
                    units.append({"hash": _block_hash(raw_c, bib_map=bm, m0=m0, m1=m1), "kind": f"{k}_caption", "en": _expand_macros(raw_c, m0, m1)})
    return units


def _en_fold_html(en_inner_html: str, label: str = "EN 原文") -> str:
    if not en_inner_html.strip():
        return ""
    return f'<details class="en-fold"><summary>{html.escape(label)}</summary><div class="en-body">{en_inner_html}</div></details>'


def _pair_section_blocks(zh_blocks: list[dict[str, Any]], en_blocks: list[dict[str, Any]]) -> tuple[list[tuple[dict[str, Any], dict[str, Any] | None]], int]:
    en_by_kind: dict[str, list[dict[str, Any]]] = {}
    for eb in en_blocks:
        en_by_kind.setdefault(eb["kind"], []).append(eb)
    cursors: dict[str, int] = {}
    paired: list[tuple[dict[str, Any], dict[str, Any] | None]] = []
    for zb in zh_blocks:
        k = zb["kind"]
        idx = cursors.get(k, 0)
        pool = en_by_kind.get(k, [])
        eb = pool[idx] if idx < len(pool) else None
        cursors[k] = idx + 1
        paired.append((zb, eb))
    zh_p = sum(1 for b in zh_blocks if b["kind"] == "para")
    en_p = sum(1 for b in en_blocks if b["kind"] == "para")
    return paired, abs(zh_p - en_p)


_CSS = """
:root { --ink:#111; --muted:#555; --line:#d8dce2; --bg:#f3f4f6; --paper:#fff; --accent:#235789; --fold-bg:#f8fafc; --warn:#b45309; }
* { box-sizing:border-box; }
body { margin:0; background:var(--bg); color:var(--ink); font-family:"Times New Roman","STIX Two Text","Songti SC","Noto Serif CJK SC","SimSun",serif; font-size:9.8pt; line-height:1.58; }
.toolbar { position:sticky; top:0; z-index:20; display:flex; flex-wrap:wrap; align-items:center; gap:10px; padding:9px 18px; background:#fff; border-bottom:1px solid var(--line); font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif; font-size:13px; }
.toolbar .brand { font-weight:700; color:var(--ink); margin-right:auto; }
.toolbar .stats { color:var(--muted); font-size:12px; }
.toolbar .warn-badge { color:var(--warn); background:#fef3c7; border:1px solid #f59e0b; border-radius:4px; padding:2px 7px; font-size:11.5px; }
.toolbar button { border:1px solid #cbd5e1; background:#fff; color:#1e293b; border-radius:6px; padding:5px 11px; cursor:pointer; font-size:12.5px; }
.toolbar button:hover { background:#f1f5f9; border-color:#94a3b8; }
.toolbar button.active { background:var(--accent); color:#fff; border-color:var(--accent); }
.sheet { max-width:210mm; margin:18px auto 40px; padding:18mm 16mm 20mm; background:var(--paper); box-shadow:0 2px 16px rgba(15,23,42,.08); }
.paper-head { text-align:center; border-bottom:1px solid var(--line); padding-bottom:12px; margin-bottom:14px; }
.paper-title { margin:0 0 6px; font-size:16.5pt; line-height:1.28; font-weight:700; }
.paper-title-en { margin:0 0 6px; font-size:11.5pt; color:#334155; font-weight:400; }
.paper-author { margin:4px 0 0; font-size:9.8pt; color:#334155; }
.abstract-box { margin:0 auto 16px; max-width:92%; padding:10px 14px; background:#fafbfc; border-left:2.5px solid var(--accent); }
.abstract-box h2 { margin:0 0 4px; font-size:10.5pt; text-align:center; letter-spacing:.03em; }
.abstract-box p { margin:0; text-align:justify; font-size:9.2pt; }
.paper-body.two-col { column-count:2; column-gap:6.5mm; column-fill:balance; }
.paper-body.one-col { column-count:1; max-width:155mm; margin:0 auto; }
.span-all { column-span:all; }
h2.sec-h { font-size:11.5pt; margin:13px 0 5px; break-after:avoid; page-break-after:avoid; }
h3.sub-h { font-size:10.2pt; margin:10px 0 4px; break-after:avoid; page-break-after:avoid; }
.sec-en { font-weight:400; color:#475569; font-size:.88em; margin-left:6px; }
.block-para p { margin:0 0 7px; text-align:justify; text-indent:1.5em; }
.block-para:first-of-type p { text-indent:0; }
.pending-tag { display:inline-block; margin-right:5px; padding:0 5px; font-family:sans-serif; font-size:7.5pt; color:#92400e; background:#fef3c7; border-radius:3px; vertical-align:middle; }
details.en-fold { margin:2px 0 9px; border-left:2px solid #cbd5e1; padding:2px 0 2px 9px; background:var(--fold-bg); border-radius:0 4px 4px 0; break-inside:avoid; }
details.en-fold > summary { cursor:pointer; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif; font-size:7.8pt; color:var(--accent); user-select:none; list-style:none; }
details.en-fold > summary::-webkit-details-marker { display:none; }
details.en-fold > summary::before { content:"▸ "; }
details.en-fold[open] > summary::before { content:"▾ "; }
details.en-fold .en-body { margin-top:4px; color:#334155; font-size:8.9pt; line-height:1.48; }
details.en-fold .en-body p { margin:0 0 4px; text-indent:0; text-align:justify; }
.paper-fig, .paper-tab { margin:12px 0; break-inside:avoid; page-break-inside:avoid; }
.paper-fig img { display:block; max-width:100%; height:auto; margin:0 auto 6px; }
.paper-fig figcaption, .tab-cap { font-size:8.6pt; line-height:1.45; color:#1f2937; text-align:justify; }
.tbl-wrap { overflow-x:auto; margin-top:5px; }
table.booktabs { width:100%; border-collapse:collapse; font-size:8.3pt; line-height:1.35; border-top:1.3px solid #000; border-bottom:1.3px solid #000; }
table.booktabs thead th { border-bottom:.7px solid #000; padding:4px 6px; text-align:left; font-weight:700; }
table.booktabs tbody td { padding:3.5px 6px; text-align:left; }
.math-block { margin:8px 0; text-align:center; overflow-x:auto; font-size:9.3pt; break-inside:avoid; }
.thm-box { margin:9px 0; padding:7px 10px; border:1px solid #cbd5e1; border-left:2.5px solid #334155; background:#fbfcfd; break-inside:avoid; }
.thm-box p { margin:0; text-indent:0; }
.cite { color:#235789; font-size:.92em; }
.xref { font-weight:600; }
.img-miss { padding:16px; border:1px dashed #94a3b8; text-align:center; color:#64748b; font-size:8.5pt; }
@media (max-width:960px) { .paper-body.two-col { column-count:1; } .sheet { padding:14px 16px; margin:0; } }
@media print { .toolbar { display:none !important; } body { background:#fff; } .sheet { box-shadow:none; margin:0; padding:0; max-width:none; } }
"""

_JS = r"""
<script>
const toggleAllBtn = document.getElementById('btn-toggle-en');
const layoutBtn = document.getElementById('btn-layout');
const bodyEl = document.getElementById('paper-body');
let enOpen = false;
toggleAllBtn.addEventListener('click', () => {
  enOpen = !enOpen;
  document.querySelectorAll('details.en-fold').forEach(d => { d.open = enOpen; });
  toggleAllBtn.textContent = enOpen ? '折叠全部英文' : '展开全部英文';
  toggleAllBtn.classList.toggle('active', enOpen);
});
layoutBtn.addEventListener('click', () => {
  const isTwo = bodyEl.classList.toggle('two-col');
  bodyEl.classList.toggle('one-col', !isTwo);
  layoutBtn.textContent = isTwo ? '切换单栏精读' : '切换 PDF 双栏';
});
document.getElementById('btn-print').addEventListener('click', () => window.print());
function fallbackRenderMath() {
  if (window.renderMathInElement) return;
  const sym = [[/\\times\b/g,'×'],[/\\le\b/g,'≤'],[/\\ge\b/g,'≥'],[/\\pm\b/g,'±'],[/\\to\b|\\rightarrow\b/g,'→'],[/\\approx\b/g,'≈'],[/\\in\b/g,'∈'],[/\\alpha\b/g,'α'],[/\\beta\b/g,'β'],[/\\gamma\b/g,'γ'],[/\\theta\b/g,'θ'],[/\\lambda\b/g,'λ'],[/\\sigma\b/g,'σ'],[/\\Delta\b/g,'Δ'],[/\\sum\b/g,'∑'],[/\\mathbb\{R\}/g,'ℝ'],[/\\text\{([^{}]*)\}/g,'$1']];
  const clean = s => sym.reduce((a,[r,v]) => a.replace(r,v), s).replace(/[{}]/g,'');
  document.querySelectorAll('.math-block').forEach(el => { el.textContent = clean(el.textContent.replace(/^\\\[|\\\]$|^\$\$|\$\$$/g,'').trim()); });
  const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  let n; while ((n = w.nextNode())) { if (n.nodeValue && n.nodeValue.includes('$')) n.nodeValue = n.nodeValue.replace(/\$([^$\n]+)\$/g, (_,m) => clean(m)); }
}
window.addEventListener('load', () => setTimeout(fallbackRenderMath, 450));
</script>
"""


def build_bilingual_html(
    zh_source: Path | None,
    en_source: Path,
    *,
    out_html: Path,
    paper_root: Path | None = None,
    title_override: str = "",
    embed_images: bool = True,
    cache_path: Path | None = None,
    bib_path: Path | None = None,
) -> dict[str, Any]:
    """Build PDF-layout-faithful bilingual ZH+EN HTML in single-source SHA-1 cache mode OR paired-TeX mode."""
    roots = [
        p for p in (paper_root, en_source.parent, zh_source.parent if zh_source else None, (paper_root / "figures") if paper_root else None)
        if p and p.exists()
    ]
    bib_map = _parse_bib_map(roots, explicit_bib=bib_path)
    en_tex = _load_edition_tex(en_source)
    en_doc = _parse_document(en_tex, bib_map=bib_map)
    m0, m1 = en_doc["m0"], en_doc["m1"]

    single_source = zh_source is None
    cache = _load_zh_cache(cache_path or ((paper_root or en_source.parent) / "zh_cache.json")) if single_source else {}
    pending_count = 0
    drift_count = 0

    def _lookup_zh(raw_en: str) -> tuple[str | None, bool]:
        nonlocal pending_count
        h = _block_hash(raw_en, bib_map=bib_map, m0=m0, m1=m1)
        ent = cache.get(h)
        zh_txt = str(ent.get("zh") or "").strip() if isinstance(ent, dict) else (str(ent).strip() if isinstance(ent, str) else "")
        if zh_txt:
            return _render_inline_tex(zh_txt, bib_map=bib_map, m0=m0, m1=m1), False
        pending_count += 1
        return None, True

    if single_source:
        t_zh, _ = _lookup_zh(en_doc["title_raw"]) if en_doc["title_raw"] else (None, False)
        title_zh = html.escape(title_override) if title_override else (t_zh or en_doc["title"] or out_html.stem)
        title_en = en_doc["title"] if (en_doc["title"] and en_doc["title"] != title_zh) else ""
        author = en_doc["author"]
        abs_html = ""
        if en_doc["abstract"]:
            az, is_pend = _lookup_zh(en_doc["abstract"])
            en_abs_h = _render_inline_tex(en_doc["abstract"], bib_map=bib_map, m0=m0, m1=m1)
            main_abs = az if az else f'<span class="pending-tag">待补中文</span>{en_abs_h}'
            fold = _en_fold_html(f"<p>{en_abs_h}</p>", "EN Abstract") if not is_pend else ""
            abs_html = f'<section class="abstract-box"><h2>摘要</h2><p>{main_abs}</p>{fold}</section>'
    else:
        zh_doc = _parse_document(_load_edition_tex(zh_source), bib_map=bib_map)
        title_zh = html.escape(title_override) if title_override else (zh_doc["title"] or en_doc["title"] or out_html.stem)
        title_en = en_doc["title"] if (en_doc["title"] and en_doc["title"] != title_zh) else ""
        author = zh_doc["author"] or en_doc["author"]
        abs_html = ""
        if zh_doc["abstract"] or en_doc["abstract"]:
            zh_abs = _render_inline_tex(zh_doc["abstract"], bib_map=bib_map, m0=m0, m1=m1) if zh_doc["abstract"] else _render_inline_tex(en_doc["abstract"], bib_map=bib_map, m0=m0, m1=m1)
            en_abs_fold = _en_fold_html(f"<p>{_render_inline_tex(en_doc['abstract'], bib_map=bib_map, m0=m0, m1=m1)}</p>", "EN Abstract") if en_doc["abstract"] else ""
            abs_html = f'<section class="abstract-box"><h2>摘要</h2><p>{zh_abs}</p>{en_abs_fold}</section>'

    body_parts: list[str] = []
    sec_num, sub_num = 0, 0
    fig_idx, tab_idx = [0], [0]
    aligned_paras = 0

    def _render_single_block(eb: dict[str, Any]) -> str:
        nonlocal aligned_paras
        k = eb["kind"]
        if k == "para":
            zh_h, is_pend = _lookup_zh(eb["raw"])
            if not is_pend:
                aligned_paras += 1
                eb_h = eb["html"]
                return f'<div class="block-para"><p>{zh_h}</p>{_en_fold_html(f"<p>{eb_h}</p>")}</div>'
            return f'<div class="block-para"><p><span class="pending-tag">待补中文</span>{eb["html"]}</p></div>'
        if k == "math":
            return f'<div class="math-block">{html.escape(eb["raw"].strip(), quote=False)}</div>'
        if k == "theorem":
            en_h = _render_inline_tex(eb["raw"], bib_map=bib_map, m0=m0, m1=m1)
            zh_h, is_pend = _lookup_zh(eb["raw"])
            hdr = f'<strong>{html.escape(eb["env"])}' + (f' ({_render_inline_tex(eb["title"], bib_map=bib_map, m0=m0, m1=m1)})' if eb["title"] else "") + ".</strong> "
            body_h = zh_h if zh_h else f'<span class="pending-tag">待补中文</span>{en_h}'
            fold = _en_fold_html(f"<p>{en_h}</p>") if not is_pend else ""
            return f'<div class="thm-box"><p>{hdr}{body_h}</p>{fold}</div>'
        if k == "list":
            tag = "ol" if eb["ordered"] else "ul"
            eitems = [it.strip() for it in re.split(r"\\item\b", eb["raw"]) if it.strip()]
            en_li = "".join(f"<li>{_render_inline_tex(it, bib_map=bib_map, m0=m0, m1=m1)}</li>" for it in eitems)
            zh_h, is_pend = _lookup_zh(eb["raw"])
            if zh_h:
                zitems = [it.strip() for it in re.split(r"\\item\b|\n+", str(cache.get(_block_hash(eb["raw"], bib_map=bib_map, m0=m0, m1=m1), {}).get("zh", ""))) if it.strip()]
                li_h = "".join(f"<li>{_render_inline_tex(it, bib_map=bib_map, m0=m0, m1=m1)}</li>" for it in zitems) if len(zitems) > 1 else f"<li>{zh_h}</li>"
                return f'<div class="block-list"><{tag}>{li_h}</{tag}>{_en_fold_html(f"<{tag}>{en_li}</{tag}>")}</div>'
            return f'<div class="block-list"><{tag}>{en_li}</{tag}></div>'
        if k == "figure":
            fig_idx[0] += 1
            wide_cls = " span-all" if eb["wide"] else ""
            img_m = _IMG_RE.search(eb["raw"])
            src = _resolve_image_src(img_m.group(1), roots, embed=embed_images) if img_m else ""
            img_tag = f'<img src="{src}" alt="Figure {fig_idx[0]}">' if src else '<div class="img-miss">[Figure image not found]</div>'
            cm = _CAPTION_RE.search(eb["raw"])
            cap_raw = cm.group(1).strip() if cm else ""
            cap_en = _render_inline_tex(cap_raw, bib_map=bib_map, m0=m0, m1=m1) if cap_raw else ""
            cap_zh, is_pend = _lookup_zh(cap_raw) if cap_raw else (None, True)
            main_cap = cap_zh if cap_zh else f'<span class="pending-tag">待补中文</span>{cap_en}'
            fold = _en_fold_html(f"<p><strong>Figure {fig_idx[0]}.</strong> {cap_en}</p>", "EN Caption") if (cap_en and not is_pend) else ""
            return f'<figure class="paper-fig{wide_cls}">{img_tag}<figcaption><strong>图 {fig_idx[0]}.</strong> {main_cap}</figcaption>{fold}</figure>'
        if k == "table":
            tab_idx[0] += 1
            wide_cls = " span-all" if eb["wide"] else ""
            tbl_html = _parse_booktabs_table(eb["raw"], bib_map=bib_map, m0=m0, m1=m1)
            cm = _CAPTION_RE.search(eb["raw"])
            cap_raw = cm.group(1).strip() if cm else ""
            cap_en = _render_inline_tex(cap_raw, bib_map=bib_map, m0=m0, m1=m1) if cap_raw else ""
            cap_zh, is_pend = _lookup_zh(cap_raw) if cap_raw else (None, True)
            main_cap = cap_zh if cap_zh else f'<span class="pending-tag">待补中文</span>{cap_en}'
            fold = _en_fold_html(f"<p><strong>Table {tab_idx[0]}.</strong> {cap_en}</p>", "EN Table Caption") if (cap_en and not is_pend) else ""
            return f'<div class="paper-tab{wide_cls}"><div class="tab-cap"><strong>表 {tab_idx[0]}.</strong> {main_cap}</div>{fold}{tbl_html}</div>'
        return ""

    if single_source:
        secs_count = len(en_doc["sections"])
        for esec in en_doc["sections"]:
            if esec["title_raw"]:
                t_zh, _ = _lookup_zh(esec["title_raw"])
                disp = t_zh or esec["title"]
                en_t = f'<span class="sec-en">{esec["title"]}</span>' if (t_zh and t_zh != esec["title"]) else ""
                if esec["level"] == 1:
                    sec_num += 1
                    sub_num = 0
                    body_parts.append(f'<h2 class="sec-h">{sec_num}. {disp}{en_t}</h2>')
                else:
                    sub_num += 1
                    body_parts.append(f'<h3 class="sub-h">{sec_num}.{sub_num} {disp}{en_t}</h3>')
            for eb in esec["blocks"]:
                body_parts.append(_render_single_block(eb))
    else:
        zh_secs, en_secs = zh_doc["sections"], en_doc["sections"]
        secs_count = len(zh_secs)
        for s_idx, zsec in enumerate(zh_secs):
            esec = en_secs[s_idx] if s_idx < len(en_secs) else None
            if zsec["title"]:
                en_t = f'<span class="sec-en">{esec["title"]}</span>' if (esec and esec["title"] and esec["title"] != zsec["title"]) else ""
                if zsec["level"] == 1:
                    sec_num += 1
                    sub_num = 0
                    body_parts.append(f'<h2 class="sec-h">{sec_num}. {zsec["title"]}{en_t}</h2>')
                else:
                    sub_num += 1
                    body_parts.append(f'<h3 class="sub-h">{sec_num}.{sub_num} {zsec["title"]}{en_t}</h3>')
            paired, d_cnt = _pair_section_blocks(zsec["blocks"], esec["blocks"] if esec else [])
            drift_count += d_cnt
            for zb, eb in paired:
                k = zb["kind"]
                if k == "para":
                    if eb is not None:
                        aligned_paras += 1
                    eb_h = eb.get("html", "") if eb else ""
                    body_parts.append(f'<div class="block-para"><p>{zb["html"]}</p>{_en_fold_html(f"<p>{eb_h}</p>") if eb_h else ""}</div>')
                elif k == "math":
                    body_parts.append(f'<div class="math-block">{html.escape(zb["raw"].strip(), quote=False)}</div>')
                elif k == "theorem":
                    hdr = f'<strong>{html.escape(zb["env"])}' + (f' ({_render_inline_tex(zb["title"], bib_map=bib_map, m0=m0, m1=m1)})' if zb["title"] else "") + ".</strong> "
                    en_h = _en_fold_html(f"<p>{_render_inline_tex(eb['raw'], bib_map=bib_map, m0=m0, m1=m1)}</p>") if (eb and eb.get("raw")) else ""
                    body_parts.append(f'<div class="thm-box"><p>{hdr}{_render_inline_tex(zb["raw"], bib_map=bib_map, m0=m0, m1=m1)}</p>{en_h}</div>')
                elif k == "list":
                    tag = "ol" if zb["ordered"] else "ul"
                    li = "".join(f"<li>{_render_inline_tex(it.strip(), bib_map=bib_map, m0=m0, m1=m1)}</li>" for it in re.split(r"\\item\b", zb["raw"]) if it.strip())
                    en_h = ""
                    if eb and eb.get("raw"):
                        eli = "".join(f"<li>{_render_inline_tex(it.strip(), bib_map=bib_map, m0=m0, m1=m1)}</li>" for it in re.split(r"\\item\b", eb["raw"]) if it.strip())
                        en_h = _en_fold_html(f"<{tag}>{eli}</{tag}>")
                    body_parts.append(f'<div class="block-list"><{tag}>{li}</{tag}>{en_h}</div>')
                elif k == "figure":
                    fig_idx[0] += 1
                    wide_cls = " span-all" if zb["wide"] else ""
                    img_m = _IMG_RE.search(zb["raw"]) or (eb and _IMG_RE.search(eb.get("raw", "")))
                    src = _resolve_image_src(img_m.group(1), roots, embed=embed_images) if img_m else ""
                    img_tag = f'<img src="{src}" alt="Figure {fig_idx[0]}">' if src else '<div class="img-miss">[Figure image not found]</div>'
                    cap_m = _CAPTION_RE.search(zb["raw"])
                    cap_zh = _render_inline_tex(cap_m.group(1), bib_map=bib_map, m0=m0, m1=m1) if cap_m else ""
                    en_cap_m = _CAPTION_RE.search(eb["raw"]) if (eb and eb.get("raw")) else None
                    en_fold = _en_fold_html(f"<p><strong>Figure {fig_idx[0]}.</strong> {_render_inline_tex(en_cap_m.group(1), bib_map=bib_map, m0=m0, m1=m1)}</p>", "EN Caption") if en_cap_m else ""
                    body_parts.append(f'<figure class="paper-fig{wide_cls}">{img_tag}<figcaption><strong>图 {fig_idx[0]}.</strong> {cap_zh}</figcaption>{en_fold}</figure>')
                elif k == "table":
                    tab_idx[0] += 1
                    wide_cls = " span-all" if zb["wide"] else ""
                    tbl_html = _parse_booktabs_table(zb["raw"], bib_map=bib_map, m0=m0, m1=m1) or (eb and _parse_booktabs_table(eb.get("raw", ""), bib_map=bib_map, m0=m0, m1=m1)) or ""
                    cap_m = _CAPTION_RE.search(zb["raw"])
                    cap_zh = _render_inline_tex(cap_m.group(1), bib_map=bib_map, m0=m0, m1=m1) if cap_m else ""
                    en_cap_m = _CAPTION_RE.search(eb["raw"]) if (eb and eb.get("raw")) else None
                    en_fold = _en_fold_html(f"<p><strong>Table {tab_idx[0]}.</strong> {_render_inline_tex(en_cap_m.group(1), bib_map=bib_map, m0=m0, m1=m1)}</p>", "EN Table Caption") if en_cap_m else ""
                    body_parts.append(f'<div class="paper-tab{wide_cls}"><div class="tab-cap"><strong>表 {tab_idx[0]}.</strong> {cap_zh}</div>{en_fold}{tbl_html}</div>')

    warn_badge = ""
    if single_source and pending_count > 0:
        warn_badge = f'<span class="warn-badge">{pending_count} 块待增量翻译</span>'
    elif drift_count > 0:
        warn_badge = f'<span class="warn-badge">段落数差 {drift_count}（建议改用英文单源模式）</span>'

    mode_tag = "英文单源哈希对齐" if single_source else "中英双稿配对"
    doc_html = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{re.sub(r"<[^>]+>", "", title_zh)} — 中英对照版</title>
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/katex.min.css" crossorigin="anonymous">
<style>{_CSS}</style>
</head>
<body>
<div class="toolbar">
  <span class="brand">中英对照精排版（{mode_tag}）</span>
  <span class="stats">{secs_count} 节 · {aligned_paras} 对齐段落 · {fig_idx[0]} 图 · {tab_idx[0]} 表</span>
  {warn_badge}
  <button id="btn-toggle-en" type="button">展开全部英文</button>
  <button id="btn-layout" type="button">切换单栏精读</button>
  <button id="btn-print" type="button">打印 / 导出 PDF</button>
</div>
<article class="sheet">
  <header class="paper-head">
    <h1 class="paper-title">{title_zh}</h1>
    {f'<div class="paper-title-en">{title_en}</div>' if title_en else ''}
    {f'<div class="paper-author">{author}</div>' if author else ''}
  </header>
  {abs_html}
  <main id="paper-body" class="paper-body two-col">
    {"".join(body_parts)}
  </main>
</article>
{_JS}
<script defer src="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/katex.min.js" crossorigin="anonymous"></script>
<script defer src="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/contrib/auto-render.min.js" crossorigin="anonymous"
  onload="if(window.renderMathInElement)renderMathInElement(document.body,{{delimiters:[{{left:'$$',right:'$$',display:true}},{{left:'\\\\[',right:'\\\\]',display:true}},{{left:'\\\\begin{{equation}}',right:'\\\\end{{equation}}',display:true}},{{left:'\\\\begin{{align}}',right:'\\\\end{{align}}',display:true}},{{left:'$',right:'$',display:false}}],throwOnError:false}});"></script>
</body>
</html>
"""
    out_html.parent.mkdir(parents=True, exist_ok=True)
    out_html.write_text(doc_html, encoding="utf-8")
    return {
        "ok": True,
        "mode": "single_source_cache" if single_source else "paired_tex",
        "out_html": str(out_html),
        "sections": secs_count,
        "aligned_paragraphs": aligned_paras,
        "pending_blocks": pending_count,
        "drift_paragraphs": drift_count,
        "figures": fig_idx[0],
        "tables": tab_idx[0],
        "bib_entries": len(bib_map),
        "bytes": len(doc_html.encode("utf-8")),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build a PDF-layout-faithful bilingual (ZH + collapsible EN) HTML from single-source EN or paired LaTeX.")
    ap.add_argument("target", nargs="?", type=Path, default=Path("."), help="Paper directory or main English .tex")
    ap.add_argument("--zh", type=Path, default=None, help="Optional legacy Chinese .tex / sections_zh directory")
    ap.add_argument("--en", type=Path, default=None, help="English .tex / sections_en directory")
    ap.add_argument("--bib", type=Path, default=None, help="Optional .bib path for author-year citations")
    ap.add_argument("--cache", type=Path, default=None, help="Hash-bound zh_cache.json path (default: <paper_root>/zh_cache.json)")
    ap.add_argument("--export-pending", type=Path, nargs="?", const=Path("-"), default=None, help="Export untranslated/changed EN blocks (SHA-1 keyed) as JSON")
    ap.add_argument("--apply-zh", type=Path, default=None, help="Merge translated `{hash: zh}` or `[{hash, zh}]` JSON into zh_cache.json before building")
    ap.add_argument("--out", type=Path, default=None, help="Output HTML path (default: <paper_root>/paper_bilingual_zh_en.html)")
    ap.add_argument("--title", default="", help="Optional title override")
    ap.add_argument("--no-embed-images", action="store_true", help="Link figure images via URI instead of base64")
    ap.add_argument("--json", action="store_true", help="Emit JSON report")
    args = ap.parse_args(argv)
    try:
        paper_root, zh_src, en_src = discover_bilingual_sources(args.target, zh_path=args.zh, en_path=args.en)
    except FileNotFoundError as exc:
        print(f"bilingual_html: {exc}", file=sys.stderr)
        return 2
    cache_p = args.cache or (paper_root / "zh_cache.json")
    if args.apply_zh is not None:
        raw_in = json.loads(args.apply_zh.read_text(encoding="utf-8-sig"))
        cache = _load_zh_cache(cache_p)
        if isinstance(raw_in, list):
            for it in raw_in:
                if isinstance(it, dict) and it.get("hash") and it.get("zh"):
                    cache[str(it["hash"])] = {"zh": str(it["zh"]), "en_preview": str(it.get("en", ""))[:80]}
        elif isinstance(raw_in, dict):
            src_map = raw_in.get("blocks") if isinstance(raw_in.get("blocks"), dict) else raw_in
            for k, v in src_map.items():
                zh_v = v.get("zh") if isinstance(v, dict) else v
                if zh_v:
                    cache[str(k)] = {"zh": str(zh_v)}
        _save_zh_cache(cache_p, cache)
    if args.export_pending is not None:
        bib_map = _parse_bib_map([paper_root, en_src.parent], explicit_bib=args.bib)
        en_doc = _parse_document(_load_edition_tex(en_src), bib_map=bib_map)
        cache = _load_zh_cache(cache_p)
        pending = [u for u in collect_translatable_units(en_doc) if u["hash"] not in cache]
        payload = {"pending_count": len(pending), "cache_path": str(cache_p), "pending": pending}
        txt = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
        if str(args.export_pending) == "-":
            print(txt, end="")
        else:
            args.export_pending.parent.mkdir(parents=True, exist_ok=True)
            args.export_pending.write_text(txt, encoding="utf-8")
        return 0
    out_path = args.out or (paper_root / "paper_bilingual_zh_en.html")
    res = build_bilingual_html(
        zh_src if (args.zh is not None or (zh_src is not None and not cache_p.is_file() and args.apply_zh is None)) else None,
        en_src, out_html=out_path, paper_root=paper_root, title_override=args.title,
        embed_images=not args.no_embed_images, cache_path=cache_p, bib_path=args.bib,
    )
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(f"BILINGUAL_HTML OK [{res['mode']}]: {res['out_html']} (sections={res['sections']} paras={res['aligned_paragraphs']} pending={res['pending_blocks']} figs={res['figures']} tables={res['tables']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
