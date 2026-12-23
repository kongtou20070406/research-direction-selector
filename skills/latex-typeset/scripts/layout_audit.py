"""Zero-LLM-token LaTeX layout auditor, prose-preservation guard, and annotated PDF renderer."""

from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
from pathlib import Path

sys.dont_write_bytecode = True

SURFACE_OWNERS: dict[str, str] = {"SHRINK_RESIZEBOX": "layout_geometry", "SHRINK_SCALEBOX": "layout_geometry"}
CANONICAL_DOMAINS: dict[str, str] = {"SHRINK_RESIZEBOX": "tex_table_resizebox", "SHRINK_SCALEBOX": "tex_table_scalebox"}

VENUE_LIMITS: dict[str, int | None] = {"icml": 8, "neurips": 9, "iclr": 10, "cvpr": 8, "iccv": 8, "eccv": 14, "acl": 8, "emnlp": 8, "tacl": 10, "icme": 6, "arxiv": None}

_TEX_FILE_RE = re.compile(r"\(([^()\s\"']+\.tex)\b")
_OVERFULL_HBOX_RE = re.compile(r"Overfull \\hbox \(([0-9.]+)pt too wide\)(?:.*?(?:at lines (\d+)--(\d+)|detected at line (\d+)))?")
_OVERFULL_VBOX_RE = re.compile(r"Overfull \\vbox \(([0-9.]+)pt too high\)(?:.*?(?:at lines (\d+)--(\d+)|detected at line (\d+)))?")
_UNDERFULL_BOX_RE = re.compile(r"Underfull \\([hv]box) \(badness (\d+)\)(?:.*?(?:at lines (\d+)--(\d+)|detected at line (\d+)))?")
_FLOAT_TOO_LARGE_RE = re.compile(r"LaTeX Warning: Float too large for page by ([0-9.]+)pt(?: on input line (\d+))?")
_UNDEF_REF_RE = re.compile(r"LaTeX Warning: (Reference|Citation) `([^']+)' on page \S+ undefined(?: on input line (\d+))?")
_MISSING_CHAR_RE = re.compile(r"Missing character: There is no (.+?) in font ([^!]+)")
_FATAL_LOG_RE = re.compile(r"(?:^!\s*(?:Emergency stop|Fatal error occurred)|.+?:\d+:\s*Emergency stop|\*\*\*\s*\(job aborted|==>\s*Fatal error occurred)")

_VSPACE_HACK_RE = re.compile(r"\\(?:vspace\*?|vskip)\s*\{?\s*-\s*([0-9.]+)\s*(pt|em|ex|cm|mm|in)\s*\}?")
_SPACING_HACK_RE = re.compile(r"\\(?:renewcommand\s*\{\s*\\baselinestretch\s*\}\s*\{([0-9.]+)\}|linespread\s*\{([0-9.]+)\})")
_GEOM_HACK_RE = re.compile(
    r"\\addtolength\s*\{\s*\\(?:(textheight|textwidth)\s*\}\s*\{\s*([+-]?\s*[0-9.]+)|(parskip)\s*\}\s*\{\s*(-\s*[0-9.]+))"
)
_FLOAT_SKIP_HACK_RE = re.compile(
    r"\\(?:setlength|addtolength)\s*\{\s*\\((?:above|below)captionskip|(?:dbl)?textfloatsep|(?:dbl)?floatsep|intextsep)\s*\}"
)
_PDF_PAGE_RE = re.compile(rb"/Type\s*/Page(?!s)\b")
_PDF_TYPE3_RE = re.compile(rb"/Subtype\s*/Type3\b")
_PDF_META_GEN_RE = re.compile(rb"(?:HeadlessChrome|Skia/PDF|/Creator\s*\(\s*(?:Google Chrome|Chromium|Mozilla))")
_PDF_AUTHOR_RE = re.compile(rb"/Author\s*\(([^)]{1,200})\)")
_PDF_CJK_FONT_RE = re.compile(
    rb"(?:STSong|Songti|PingFang|Heiti|Kaiti|SimSun|SimHei|MicrosoftYaHei|NotoSansCJK|SourceHan)"
)
_PDF_PATH_LEAK_RE = re.compile(
    rb"(?:/" + rb"(?:Users|home|private/tmp|var/folders)/[^\s()<>\[\]/\\]{1,80}|"
    rb"[A-Za-z]:\\+" + rb"Users\\+[^\s()<>\[\]/\\]{1,80}|"
    rb"/PTEX\.FileName\s*\([^)]*(?:/" + rb"Users/|/home/|[A-Za-z]:\\+" + rb"Users\\))"
)
_CJK_TEXT_RE = re.compile(r"[\u4e00-\u9fff]")
_TABULAR_BAR_RE = re.compile(r"\\begin\{tabularx?\}(?:\{[^}]*\})?\{([^}]*\|[^}]*)\}")
_SCALEBOX_RE = re.compile(r"\\scalebox\s*\{\s*([0-9.]+)\s*\}")
_RESIZEBOX_TAB_RE = re.compile(r"\\resizebox\s*\{[^}]*\}\s*\{[^}]*\}\s*\{[^{}]*?\\begin\{tabular[x*]?\}")
_FLOAT_H_RE = re.compile(r"\\begin\{(?:figure|table)\*?\}\s*\[(H|h!|!h|h)\]")
_HLINE_RE = re.compile(r"\\hline\b")
_TINY_RE = re.compile(r"\\tiny\b")
_HEADING_TEXT_RE = re.compile(r"^\s*(?:\d+(?:\.\d+)*\.?\s+\S|[A-Z]\.\d*\s+\S|Abstract\b|Introduction\b|Conclusion\b)")
_HARD_BOUNDARY_RE = re.compile(
    r"^\s*(?:(?:[A-Z]\.?\s+)?(?:Appendix|Appendices)(?:\s|$|:|：)|"
    r"(?:Impact Statement|Broader Impact|Ethics Statement|References|Bibliography|参考文献|附录)(?:\s*[:：]?\s*$))",
    re.I,
)
_SOFT_BOUNDARY_RE = re.compile(r"^\s*Limitations(?:\s*[:：]?\s*$)", re.I)
_RESUMED_MAIN_SEC_RE = re.compile(r"^\s*(?:1[0-9]|[1-9])(?:\.\d+)*\.?\s+[A-Z\u4e00-\u9fff][^\n]*$")
_UNNUM_CONCLUSION_RE = re.compile(
    r"^\s*(?:(?:Discussion|Summary)\s+(?:and|&)\s+)?Conclusions?(?:\s+(?:and|&)\s+(?:Future Work|Outlook|Discussion))?(?:\s*[:：]?\s*$)"
    r"|^\s*Concluding Remarks\s*$|^\s*(?:结论|总结(?:与展望)?)\s*$",
    re.I,
)
_FIG_PDF_STEM_RE = re.compile(r"^(?:fig(?:ure)?|tab(?:le)?|plot|chart|diag(?:ram)?|supp)(?:[\d_-]|$)", re.I)
_FLOAT_CAP_RE = re.compile(r"^\s*(?:Figure|Fig\.?|Table|Tab\.?|图|表)\s*\d+[\.:：]", re.I)
_MARGIN_LINENO_RE = re.compile(r"^(?:\d{1,4}\s*)+$")
_MATH_ONLY_RE = re.compile(r"^[\d\s.,;:()\[\]{}|/\\+\-=*<>^_~′'\"√∑∏∫∂∇∞±×÷≤≥≠≈≡∈∉⊂⊃∪∩∀∃·•…α-ωΑ-Ω\x00-\x1f]+$")
_WORD_RE = re.compile(r"[A-Za-z\u4e00-\u9fff]{3,}")
_EQ_NUM_END_RE = re.compile(r"\(\d+\)\s*$")
_SKIP_DIRS = {".gate_backup", ".gate_cache", ".git", ".rds", "sections_zh", "reviews", "archive", "backup"}

_STRIP_LAYOUT_CMDS = re.compile(
    r"\\(?:vspace\*?|hspace\*?|looseness|setlength|addtolength|tabcolsep|arraystretch|baselinestretch|"
    r"linespread|centering|raggedright|raggedleft|small|footnotesize|scriptsize|tiny|normalsize|"
    r"toprule|midrule|bottomrule|cmidrule(?:\([^)]*\))?(?:\{[^}]*\})?|hline|allowbreak|linebreak|"
    r"newline|clearpage|newpage|FloatBarrier|noindent|quad|qquad|label\{[^}]*\})\b"
    r"(?:\s*=\s*-?[0-9.]+\w*|\s*\{[^}]*\})*"
)
_TEXORPDF_RE = re.compile(r"\\texorpdfstring\{([^{}]*)\}\{[^{}]*\}")


def _add(out: list[dict], sev: str, kind: str, fname: str, line: str, msg: str) -> None:
    out.append({"severity": sev, "kind": kind, "file": fname, "line": line, "message": msg})


def _rel_posix(path: Path, root: Path | None) -> str:
    if root is not None:
        try: return path.resolve().relative_to(root.resolve()).as_posix()
        except (OSError, ValueError): pass
    return path.name


def _strip_tex_comment(line: str) -> str:
    out = []
    escaped = False
    for ch in line:
        if ch == "%" and not escaped:
            break
        escaped = (ch == "\\") and not escaped
        out.append(ch)
    return "".join(out)


def _line_tag(m: re.Match[str], start_group: int) -> str:
    g = m.groups()
    if len(g) >= start_group + 2 and g[start_group] and g[start_group + 1]:
        return f"L{g[start_group]}-{g[start_group + 1]}"
    if len(g) >= start_group + 3 and g[start_group + 2]:
        return f"L{g[start_group + 2]}"
    return ""


def parse_tex_log(log_text: str, *, overfull_pt: float = 6.0, error_overfull_pt: float = 12.0) -> list[dict]:
    """Parse a LaTeX .log with file-stack tracking so every overflow names its .tex file and line."""
    findings: list[dict] = []
    file_stack: list[str] = []

    def current_file() -> str:
        return next((f for f in reversed(file_stack) if f != "<group>"), "main.tex")

    for line in log_text.splitlines():
        for pos, ch in enumerate(line):
            if ch == "(":
                m_file = _TEX_FILE_RE.match(line, pos)
                file_stack.append(m_file.group(1) if m_file else "<group>")
            elif ch == ")" and file_stack:
                file_stack.pop()

        if m := _OVERFULL_HBOX_RE.search(line):
            pts = float(m.group(1))
            if pts >= overfull_pt:
                _add(findings, "error" if pts >= error_overfull_pt else "warning", "OVERFULL_HBOX", current_file(), _line_tag(m, 1), f"Overfull \\hbox ({pts:.1f}pt too wide)")
        elif m := _OVERFULL_VBOX_RE.search(line):
            _add(findings, "error", "OVERFULL_VBOX", current_file(), _line_tag(m, 1), f"Overfull \\vbox ({float(m.group(1)):.1f}pt too high)")
        elif m := _UNDERFULL_BOX_RE.search(line):
            if int(m.group(2)) >= 10000:
                _add(findings, "warning", f"UNDERFULL_{m.group(1).upper()}", current_file(), _line_tag(m, 2), f"Underfull \\{m.group(1)} (badness {m.group(2)})")
        elif m := _FLOAT_TOO_LARGE_RE.search(line):
            _add(findings, "error", "FLOAT_TOO_LARGE", current_file(), f"L{m.group(2)}" if m.group(2) else "", f"Float too large for page by {m.group(1)}pt")
        elif m := _UNDEF_REF_RE.search(line):
            _add(findings, "error", "UNDEFINED_REF", current_file(), f"L{m.group(3)}" if m.group(3) else "", f"Undefined {m.group(1).lower()} `{m.group(2)}`")
        elif m := _MISSING_CHAR_RE.search(line):
            _add(findings, "error", "MISSING_CHAR", current_file(), "", f"Missing character `{m.group(1)}` in font {m.group(2).strip()}")
        elif _FATAL_LOG_RE.search(line):
            _add(findings, "error", "COMPILE_ABORTED", current_file(), "", line.strip())
    return findings


def _to_pt(value: float, unit: str) -> float:
    return value * {"pt": 1.0, "em": 10.0, "ex": 4.5, "cm": 28.35, "mm": 2.835, "in": 72.0}.get(unit, 1.0)


def scan_tex_sources(tex_files: list[Path], *, venue: str = "arxiv", root: Path | None = None) -> list[dict]:
    """Scan .tex sources (expanding \\input/\\include children) for desk-reject hacks and anti-patterns."""
    findings: list[dict] = []
    v_low = venue.lower()
    sev_hack = "error" if v_low != "arxiv" else "warning"
    for path in _expand_tex_inputs(tex_files, root=root):
        try:
            raw_lines = path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
        except OSError:
            continue
        fname = _rel_posix(path, root)
        clean_lines = [_strip_tex_comment(ln) for ln in raw_lines]
        for lno, line in enumerate(clean_lines, 1):
            ln_tag = f"L{lno}"
            if (m := _VSPACE_HACK_RE.search(line)) and _to_pt(float(m.group(1)), m.group(2)) >= 4.0:
                _add(findings, sev_hack, "NEGATIVE_VSPACE_HACK", fname, ln_tag, f"Negative vertical space hack (-{m.group(1)}{m.group(2)})")
            if (m := _SPACING_HACK_RE.search(line)) and (val := float(m.group(1) or m.group(2))) < 0.98:
                _add(findings, sev_hack, "SPACING_HACK", fname, ln_tag, f"Line-spacing compression ({val}) risks desk-reject")
            if m := _GEOM_HACK_RE.search(line):
                dim_name, raw_val = m.group(1) or m.group(3), re.sub(r"\s+", "", m.group(2) or m.group(4))
                if abs(float(raw_val)) > 0.0:
                    _add(findings, sev_hack, "GEOMETRY_HACK", fname, ln_tag, f"Margin/geometry modification on \\{dim_name} ({raw_val})")
            if m := _FLOAT_SKIP_HACK_RE.search(line):
                _add(findings, sev_hack, "FLOAT_SKIP_HACK", fname, ln_tag, f"Modifying float/caption skip \\{m.group(1)} violates conference style kits")
            if _TABULAR_BAR_RE.search(line):
                _add(findings, "warning", "TABLE_VERTICAL_RULES", fname, ln_tag, "Vertical rules (|) in tabular; prefer clean booktabs")
            if _HLINE_RE.search(line):
                _add(findings, "warning", "TABLE_HLINE", fname, ln_tag, "Raw \\hline in table; use \\toprule/\\midrule/\\bottomrule")
            if (m := _SCALEBOX_RE.search(line)) and float(m.group(1)) < 0.80:
                _add(findings, "warning", "SHRINK_SCALEBOX", fname, ln_tag, f"\\scalebox{{{m.group(1)}}} shrinks below readable 0.80x")
            if _TINY_RE.search(line):
                _add(findings, "warning", "TINY_FONT", fname, ln_tag, "\\tiny text hurts readability; use \\footnotesize or \\small")
            if m := _FLOAT_H_RE.search(line):
                _add(findings, "warning", "FLOAT_H_SPAM", fname, ln_tag, f"Float specifier [{m.group(1)}] often causes mid-page white voids; prefer [t] or [tp]")

        joined = "\n".join(clean_lines)
        for m_rb in _RESIZEBOX_TAB_RE.finditer(joined):
            lno = joined[: m_rb.start()].count("\n") + 1
            _add(findings, "warning", "SHRINK_RESIZEBOX", fname, f"L{lno}", "\\resizebox wrapping tabular distorts font scale; prefer \\small/\\footnotesize, \\tabcolsep, or routing secondary columns to Appendix")
        if v_low not in ("acl", "emnlp", "tacl", "cvpr", "iccv", "eccv"):
            for m_tab in re.finditer(r"\\begin\{(table\*?)\}(.*?)\\end\{\1\}", joined, re.S):
                body = m_tab.group(2)
                cap_pos = body.find("\\caption")
                end_tab_pos = max(body.rfind("\\end{tabular}"), body.rfind("\\end{tabularx}"))
                if cap_pos != -1 and end_tab_pos != -1 and cap_pos > end_tab_pos:
                    lno = joined[: m_tab.start()].count("\n") + 1
                    _add(findings, "warning", "TABLE_CAPTION_BELOW", fname, f"L{lno}", "Table \\caption sits below tabular; venue style expects captions above tables")
    return findings


_ENV_HEADER_RE = re.compile(
    r"\\(begin|end)\{(aligned|split|multline|gather|align|alignat|alignedat|equation|table\*?|figure\*?|tabular[xy*]?|longtable|adjustbox)\*?\}"
)
_ENV_BRACE_ARGS = {"tabular": 1, "longtable": 1, "adjustbox": 1, "alignat": 1, "alignedat": 1,
                   "tabularx": 2, "tabulary": 2, "tabular*": 2}


def _skip_balanced_group(text: str, pos: int, opener: str, closer: str) -> int | None:
    if pos >= len(text) or text[pos] != opener:
        return None
    depth, i = 1, pos + 1
    while i < len(text) and depth > 0:
        ch = text[i]
        if ch == "\\" and i + 1 < len(text):
            i += 2
            continue
        depth += 1 if ch == opener else (-1 if ch == closer else 0)
        i += 1
    return i if depth == 0 else None


def _strip_env_headers(text: str) -> str:
    out: list[str] = []
    cursor = 0
    for m in _ENV_HEADER_RE.finditer(text):
        if m.start() < cursor:
            continue
        out.append(text[cursor:m.start()])
        pos = m.end()
        if m.group(1) == "begin":
            env = m.group(2)
            while True:
                p = pos
                while p < len(text) and text[p] in " \t":
                    p += 1
                if (end_opt := _skip_balanced_group(text, p, "[", "]")) is not None:
                    pos = end_opt
                else:
                    break
            for _ in range(_ENV_BRACE_ARGS.get(env, 0)):
                p = pos
                while p < len(text) and text[p] in " \t":
                    p += 1
                if (end_arg := _skip_balanced_group(text, p, "{", "}")) is not None:
                    pos = end_arg
                    while True:
                        p2 = pos
                        while p2 < len(text) and text[p2] in " \t":
                            p2 += 1
                        if (end_opt2 := _skip_balanced_group(text, p2, "[", "]")) is not None:
                            pos = end_opt2
                        else:
                            break
                else:
                    break
        out.append(" ")
        cursor = pos
    out.append(text[cursor:])
    return "".join(out)


def _normalize_prose(text: str) -> list[str]:
    cleaned = "\n".join(_strip_tex_comment(ln) for ln in text.splitlines())
    cleaned = _TEXORPDF_RE.sub(r"\1", cleaned)
    cleaned = _STRIP_LAYOUT_CMDS.sub(" ", cleaned)
    cleaned = _strip_env_headers(cleaned)
    cleaned = re.sub(r"\\makecell(?:\[[^\]]*\])?", " ", cleaned)
    cleaned = re.sub(r"\\resizebox\{[^}]*\}\{[^}]*\}", " ", cleaned)
    cleaned = re.sub(r"\\scalebox\{[^}]*\}(?:\[[^\]]*\])?", " ", cleaned)
    cleaned = cleaned.replace("\\\\", " ").replace("&", " ")
    return re.findall(r"[A-Za-z0-9_.\-%]+|[<>=≠≤≥±+\-*/^]+|[\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af\u0370-\u03ff]+", cleaned)


_TEX_INPUT_RE = re.compile(r"\\(?:input|include)\s*\{([^}]+)\}")


def _expand_tex_inputs(tex_files: list[Path], root: Path | None = None) -> list[Path]:
    ordered: list[Path] = []
    seen: set[Path] = set()
    root_res = root.resolve() if root is not None else None
    queue: list[tuple[Path, Path]] = []
    for p in tex_files:
        try: rp = p.resolve(strict=True)
        except OSError: continue
        queue.append((rp, root_res if root_res is not None else rp.parent))
    while queue:
        rp, bound = queue.pop(0)
        if rp in seen or not rp.is_file() or rp.suffix.lower() != ".tex" or not rp.is_relative_to(bound):
            continue
        seen.add(rp)
        ordered.append(rp)
        text = rp.read_text(encoding="utf-8-sig", errors="replace")
        for raw_line in text.splitlines():
            code = _strip_tex_comment(raw_line)
            for m in _TEX_INPUT_RE.finditer(code):
                if not (rel := m.group(1).strip()):
                    continue
                found = False
                for base in ([root_res] if root_res is not None else []) + [rp.parent]:
                    for raw_c in (base / rel, base / f"{rel}.tex"):
                        try: cr = raw_c.resolve(strict=True)
                        except OSError: continue
                        if cr.is_file() and cr.suffix.lower() == ".tex" and cr.is_relative_to(bound):
                            queue.append((cr, bound)); found = True; break
                    if found: break
    return ordered


def extract_prose_fingerprint(tex_files: list[Path], root: Path | None = None) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for p in sorted(_expand_tex_inputs(tex_files, root=root)):
        out[_rel_posix(p, root)] = _normalize_prose(p.read_text(encoding="utf-8-sig", errors="replace"))
    return out


def snapshot_prose(tex_files: list[Path], out_path: Path, root: Path | None = None) -> dict[str, list[str]]:
    fp = extract_prose_fingerprint(tex_files, root=root)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(fp, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return fp


def verify_prose(tex_files: list[Path], snapshot_path: Path, root: Path | None = None) -> list[dict]:
    expected: dict[str, list[str]] = json.loads(snapshot_path.read_text(encoding="utf-8-sig"))
    actual = extract_prose_fingerprint(tex_files, root=root)
    diffs: list[dict] = []
    for key in sorted(set(expected) | set(actual)):
        exp_toks, act_toks = expected.get(key), actual.get(key)
        if exp_toks is None:
            diffs.append({"file": key, "reason": "unexpected new file"})
        elif act_toks is None:
            diffs.append({"file": key, "reason": "missing file from snapshot"})
        elif exp_toks != act_toks:
            pos = next((i for i, (a, b) in enumerate(zip(exp_toks, act_toks)) if a != b), min(len(exp_toks), len(act_toks)))
            diffs.append({"file": key, "reason": f"prose/number drift at token {pos}: expected {exp_toks[pos:pos+4]} != got {act_toks[pos:pos+4]}"})
    return diffs


def _merge_intervals(intervals: list[tuple[float, float]]) -> list[tuple[float, float]]:
    if not intervals:
        return []
    ordered = sorted(intervals)
    merged = [ordered[0]]
    for lo, hi in ordered[1:]:
        if lo <= merged[-1][1] + 2.0:
            merged[-1] = (merged[-1][0], max(merged[-1][1], hi))
        else:
            merged.append((lo, hi))
    return merged


def _extract_page_blocks(page, w: float) -> tuple[list[dict], list[float], list[tuple[float, float, float, float]]]:
    """Extract content blocks with ACL/ICML review margin line-number spans filtered out."""
    blocks: list[dict] = []
    font_sizes: list[float] = []
    img_rects: list[tuple[float, float, float, float]] = []
    for blk in page.get_text("dict").get("blocks", []):
        bbox = tuple(float(v) for v in blk.get("bbox", (0, 0, 0, 0)))
        if bbox[2] - bbox[0] < 2.0 or bbox[3] - bbox[1] < 2.0:
            continue
        btype = blk.get("type", 0)
        if btype != 0:
            if btype == 1:
                img_rects.append(bbox)
            blocks.append({"bbox": bbox, "type": btype, "text": "", "lines": [], "spans": [], "max_size": 0.0})
            continue
        spans: list[tuple[float, float, float, float, str]] = []
        lines_txt: list[str] = []
        max_size = 0.0
        for ln in blk.get("lines", []):
            ln_parts: list[str] = []
            for sp in ln.get("spans", []):
                raw_t = sp.get("text", "")
                st = raw_t.strip()
                if not st:
                    continue
                sx0, sy0, sx1, sy1 = [float(v) for v in sp.get("bbox", (0, 0, 0, 0))]
                if _MARGIN_LINENO_RE.fullmatch(st) and (sx1 < 44.0 or sx0 > w - 44.0):
                    continue
                sz = float(sp.get("size", 0.0))
                if sz > 0:
                    font_sizes.append(sz)
                    max_size = max(max_size, sz)
                if sx1 - sx0 >= 1.0 and sy1 - sy0 >= 1.0:
                    spans.append((sx0, sy0, sx1, sy1, st))
                ln_parts.append(raw_t)
            lt = " ".join("".join(ln_parts).split())
            if lt:
                lines_txt.append(lt)
        if not lines_txt or not spans:
            continue
        cbb = (min(s[0] for s in spans), min(s[1] for s in spans), max(s[2] for s in spans), max(s[3] for s in spans))
        blocks.append({"bbox": cbb, "type": 0, "text": " ".join(lines_txt), "lines": lines_txt, "spans": spans, "max_size": max_size})
    return blocks, font_sizes, img_rects


def _inside_any_rect(bb: tuple[float, float, float, float], rects: list[tuple[float, float, float, float]], pad: float = 6.0) -> bool:
    x0, y0, x1, y1 = bb
    return any(x0 >= rx0 - pad and x1 <= rx1 + pad and y0 >= ry0 - pad and y1 <= ry1 + pad for rx0, ry0, rx1, ry1 in rects)


def _blocks_really_overlap(ba: dict, bb: dict, img_rects: list[tuple[float, float, float, float]]) -> bool:
    if ba["type"] == 1 and bb["type"] == 1:
        return False
    ax0, ay0, ax1, ay1 = ba["bbox"]
    bx0, by0, bx1, by1 = bb["bbox"]
    iw, ih = min(ax1, bx1) - max(ax0, bx0), min(ay1, by1) - max(ay0, by0)
    if iw <= 3.0 or ih <= 3.0:
        return False
    if (iw * ih) / min(max(1.0, (ax1 - ax0) * (ay1 - ay0)), max(1.0, (bx1 - bx0) * (by1 - by0))) <= 0.12:
        return False
    if ba["type"] != bb["type"]:
        t_blk, i_blk = (ba, bb) if ba["type"] == 0 else (bb, ba)
        if len(t_blk["text"]) <= 4 or _inside_any_rect(t_blk["bbox"], [i_blk["bbox"]]):
            return False
        ix0, iy0, ix1, iy1 = i_blk["bbox"]
        return any(
            len(st) > 4 and (siw := min(sx1, ix1) - max(sx0, ix0)) > 3.0 and (sih := min(sy1, iy1) - max(sy0, iy0)) > 3.0
            and (siw * sih) / max(1.0, (sx1 - sx0) * (sy1 - sy0)) > 0.15
            for sx0, sy0, sx1, sy1, st in t_blk["spans"]
        )
    if len(ba["text"]) <= 4 or len(bb["text"]) <= 4 or _inside_any_rect(ba["bbox"], img_rects) or _inside_any_rect(bb["bbox"], img_rects):
        return False
    for sx0, sy0, sx1, sy1, st in ba["spans"]:
        if len(st) <= 4 or _MATH_ONLY_RE.match(st):
            continue
        sa = max(1.0, (sx1 - sx0) * (sy1 - sy0))
        for tx0, ty0, tx1, ty1, tt in bb["spans"]:
            if len(tt) <= 4 or _MATH_ONLY_RE.match(tt):
                continue
            siw, sih = min(sx1, tx1) - max(sx0, tx0), min(sy1, ty1) - max(sy0, ty0)
            if siw > 3.0 and sih > 3.0 and (siw * sih) / min(sa, max(1.0, (tx1 - tx0) * (ty1 - ty0))) > 0.20:
                return True
    return False


def audit_pdf(
    pdf_path: Path,
    *,
    venue: str = "arxiv",
    page_limit: int | None = None,
    margin_pt: float = 24.0,
    render_dir: Path | None = None,
    dpi: int = 150,
    root: Path | None = None,
) -> list[dict]:
    """Audit PDF page limit, margins, box collisions, orphan headings, white voids, and render annotated PNGs."""
    pdf_label = _rel_posix(pdf_path, root)
    try:
        import fitz
    except ImportError:
        return [{"severity": "warning", "kind": "NO_PYMUPDF", "file": pdf_label, "line": "", "message": "PyMuPDF missing; PDF visual audit skipped"}]
    if not pdf_path.is_file():
        return [{"severity": "warning", "kind": "NO_PDF", "file": pdf_label, "line": "", "message": f"PDF not found: {pdf_label}"}]

    findings: list[dict] = []
    limit = page_limit if page_limit is not None else VENUE_LIMITS.get(venue.lower())

    try:
        doc_cm = fitz.open(pdf_path)
    except Exception as exc:
        return [{"severity": "error", "kind": "PDF_CORRUPT", "file": pdf_label, "line": "", "message": f"Failed to open PDF {pdf_label}: {exc}"}]

    with doc_cm as doc:
        page_data = [_extract_page_blocks(page, float(page.rect.width)) for page in doc]
        all_fs = [s for _, fs, _ in page_data for s in fs]
        doc_body_size = statistics.median(all_fs) if all_fs else 10.0
        main_pages, soft_candidate, found_hard = len(doc), None, False
        for idx, page in enumerate(doc):
            if idx == 0:
                continue
            w_pg, h_pg = float(page.rect.width), float(page.rect.height)
            t_blks = [b for b in page_data[idx][0] if b["type"] == 0]
            is_2c = any(b["bbox"][2] < w_pg * 0.55 and (b["bbox"][2] - b["bbox"][0]) <= w_pg * 0.48 for b in t_blks) and any(b["bbox"][0] > w_pg * 0.45 and (b["bbox"][2] - b["bbox"][0]) <= w_pg * 0.48 for b in t_blks)
            txt_blocks = sorted(t_blks, key=(lambda b: (0 if b["bbox"][0] <= w_pg * 0.45 else 1, round(b["bbox"][1], 1), b["bbox"][0])) if is_2c else (lambda b: (round(b["bbox"][1], 1), b["bbox"][0])))
            has_body_above = False
            for blk in txt_blocks:
                y0, y1, lines_txt = blk["bbox"][1], blk["bbox"][3], blk["lines"]
                if y1 <= 60.0 and len(lines_txt) <= 1:
                    continue
                first_ln = lines_txt[0]
                if len(first_ln) <= 60 and len(first_ln.split()) <= 5 and _HARD_BOUNDARY_RE.match(first_ln):
                    main_pages = soft_candidate if soft_candidate is not None else ((idx + 1) if has_body_above else idx)
                    found_hard = True
                    break
                if soft_candidate is None and len(first_ln) <= 60 and len(first_ln.split()) <= 5 and _SOFT_BOUNDARY_RE.match(first_ln):
                    soft_candidate = (idx + 1) if has_body_above else idx
                    continue
                if soft_candidate is not None:
                    btxt, fln = blk["text"].strip(), first_ln.strip()
                    resumed_num = (
                        len(btxt) <= 72 and len(btxt.split()) <= 8 and not btxt.endswith((".", ";", ",", ":"))
                        and bool(_RESUMED_MAIN_SEC_RE.match(btxt))
                        and (blk["max_size"] >= doc_body_size * 1.05 or (len(lines_txt) == 1 and not re.match(r"^\d+\.\s", btxt)))
                    )
                    resumed_concl = len(fln) <= 60 and not fln.endswith((".", ";", ",", ":")) and bool(_UNNUM_CONCLUSION_RE.match(fln))
                    if resumed_num or resumed_concl:
                        soft_candidate = None
                        has_body_above = True
                        continue
                if y0 >= 36.0 and y1 <= h_pg - 36.0:
                    has_body_above = True
            if found_hard:
                break
        if not found_hard and soft_candidate is not None:
            main_pages = soft_candidate
        if limit is not None and main_pages > limit:
            _add(findings, "error", "PAGE_LIMIT", pdf_label, f"p1-p{main_pages}", f"Main body uses {main_pages} pages, exceeding {venue} limit {limit}")

        per_page_boxes: dict[int, list[tuple[str, str, tuple[float, float, float, float]]]] = {}
        main_has_float: list[bool] = []
        for p_idx, page in enumerate(doc):
            w, h = float(page.rect.width), float(page.rect.height)
            blocks, font_sizes, img_rects = page_data[p_idx]
            body_size = statistics.median(font_sizes) if font_sizes else 10.0
            page_marks: list[tuple[str, str, tuple[float, float, float, float]]] = []
            ptag = f"p{p_idx + 1}"

            # 1) Margin breaches (span-filtered content bboxes; skip running headers/footers inside horizontal margins).
            for blk in blocks:
                x0, y0, x1, y1 = blk["bbox"]
                is_running = blk["type"] == 0 and len(blk["text"]) <= 80 and x0 >= margin_pt and x1 <= w - margin_pt and ((y1 <= 60.0 and len(blk["lines"]) <= 1) or y0 >= h - 42.0)
                if not is_running and (x0 < margin_pt or y0 < margin_pt or x1 > w - margin_pt or y1 > h - margin_pt):
                    _add(findings, "error", "MARGIN", pdf_label, ptag, f"{ptag}: block breaches {margin_pt:.0f}pt margin")
                    page_marks.append(("error", "MARGIN", blk["bbox"]))

            # 2) Box overlaps / collisions (skip figure-enclosed text & tiny inline-math fragments).
            for i, ba in enumerate(blocks):
                for bb in blocks[i + 1 :]:
                    if _blocks_really_overlap(ba, bb, img_rects):
                        union = (min(ba["bbox"][0], bb["bbox"][0]), min(ba["bbox"][1], bb["bbox"][1]), max(ba["bbox"][2], bb["bbox"][2]), max(ba["bbox"][3], bb["bbox"][3]))
                        _add(findings, "error", "OVERLAP", pdf_label, ptag, f"{ptag}: overlapping content boxes")
                        page_marks.append(("error", "OVERLAP", union))

            # 3) Orphan headings near bottom of page (exclude page numbers & display-math lines).
            for blk in blocks:
                txt = blk["text"]
                if blk["type"] != 0 or len(txt) > 90 or _MARGIN_LINENO_RE.fullmatch(txt) or "=" in txt or _EQ_NUM_END_RE.search(txt) or not _WORD_RE.search(txt):
                    continue
                x0, y0, x1, y1 = blk["bbox"]
                looks_heading = bool(_HEADING_TEXT_RE.match(txt)) or blk["max_size"] >= body_size * 1.12
                if looks_heading and y0 >= h * 0.85:
                    has_below = any(o is not blk and o["bbox"][1] > y1 - 1.0 and min(x1, o["bbox"][2]) > max(x0, o["bbox"][0]) for o in blocks)
                    if not has_below:
                        _add(findings, "warning", "ORPHAN", pdf_label, ptag, f"{ptag}: orphan heading `{txt[:40]}` near page bottom")
                        page_marks.append(("warning", "ORPHAN", blk["bbox"]))

            # 4) Large mid-page whitespace voids on non-final main pages.
            if p_idx + 1 < main_pages and len(blocks) >= 2:
                merged_y = _merge_intervals([(b["bbox"][1], b["bbox"][3]) for b in blocks])
                for (_, prev_end), (next_start, _) in zip(merged_y, merged_y[1:]):
                    if next_start - prev_end >= h * 0.32:
                        _add(findings, "warning", "VOID", pdf_label, ptag, f"{ptag}: large vertical whitespace void ({next_start - prev_end:.0f}pt)")
                        page_marks.append(("warning", "VOID", (margin_pt, prev_end, w - margin_pt, next_start)))

            # 5) Sparse trailing main-body page on conference venues.
            if venue.lower() != "arxiv" and p_idx + 1 == main_pages and main_pages >= 2 and blocks:
                if (max(b["bbox"][3] for b in blocks) - min(b["bbox"][1] for b in blocks)) < h * 0.15:
                    _add(findings, "warning", "SPARSE", pdf_label, ptag, f"{ptag}: trailing main page uses <15% height")

            # 6) Advisory HYPHEN-SPAM on 2-column main-body pages & float tracking for SPREAD-FIGURE-VOID.
            if p_idx < main_pages:
                t_blks = [b for b in blocks if b["type"] == 0]
                is_two_col = any(s[2] < w * 0.55 and (s[2] - s[0]) <= w * 0.48 for b in t_blks for s in b["spans"]) and any(s[0] > w * 0.45 and (s[2] - s[0]) <= w * 0.48 for b in t_blks for s in b["spans"])
                if is_two_col:
                    hyphens = sum(1 for b in t_blks if not (b["bbox"][3] <= 60.0 and len(b["lines"]) <= 1) for ln in b["lines"] if re.search(r"[A-Za-z]-$", ln))
                    if hyphens >= 15:
                        _add(findings, "warning", "HYPHEN-SPAM", pdf_label, ptag, f"{ptag}: {hyphens} line-end hyphens on 2-col body page (>=15); consider microtype/rewrapping")
                main_has_float.append(bool(img_rects) or any(_FLOAT_CAP_RE.match(b["text"]) for b in t_blks))
            per_page_boxes[p_idx] = page_marks

        # 7) Advisory SPREAD-FIGURE-VOID (>=3 consecutive main-body pages with zero figures/tables).
        run_start: int | None = None
        for idx, has_f in enumerate(main_has_float + [True]):
            if not has_f:
                if run_start is None:
                    run_start = idx + 1
            elif run_start is not None:
                run_end = idx
                if run_end - run_start + 1 >= 3:
                    _add(findings, "warning", "SPREAD-FIGURE-VOID", pdf_label, f"p{run_start}-p{run_end}", f"p{run_start}-p{run_end}: {run_end - run_start + 1} consecutive main-body pages without figures or tables")
                run_start = None

        if render_dir is not None:
            render_dir.mkdir(parents=True, exist_ok=True)
            for p_idx, page in enumerate(doc):
                for sev, label, (x0, y0, x1, y1) in per_page_boxes.get(p_idx, []):
                    color = (0.85, 0.15, 0.15) if sev == "error" else (0.85, 0.55, 0.05)
                    shape = page.new_shape()
                    shape.draw_rect(fitz.Rect(x0, y0, x1, y1))
                    shape.finish(color=color, width=1.5)
                    shape.commit()
                    page.insert_text((x0 + 2, max(12.0, y0 - 3)), label, fontsize=8, color=color)
                page.get_pixmap(dpi=dpi).save(render_dir / f"page_{p_idx + 1:02d}.png")

    return findings


def audit_pdf_hygiene(
    pdf_path: Path,
    *,
    venue: str = "arxiv",
    check_anonymity: bool | None = None,
    allow_cjk: bool | None = None,
    expect_single_page: bool = False,
    root: Path | None = None,
) -> list[dict]:
    """Audit raw PDF bytes & metadata for Type 3 fonts, path leaks, anonymity, and OS CJK font leaks."""
    if not pdf_path.is_file():
        return []
    pdf_label = _rel_posix(pdf_path, root)
    strict = venue.lower() != "arxiv"
    anon = strict if check_anonymity is None else bool(check_anonymity)
    raw = pdf_path.read_bytes()
    findings: list[dict] = []

    if expect_single_page and (n_pages := len(_PDF_PAGE_RE.findall(raw))) > 1:
        _add(findings, "error", "PDF_MULTIPAGE", pdf_label, "", f"Figure PDF has {n_pages} pages (expected 1); content overflowed its page height")

    has_type3 = bool(_PDF_TYPE3_RE.search(raw))
    meta_author, cjk_prose = "", False
    try:
        import fitz  # type: ignore[import-not-found]
        with fitz.open(pdf_path) as doc:
            meta_author = str((doc.metadata or {}).get("author") or "").strip()
            if not has_type3:
                has_type3 = any(f[2] == "Type3" for pg in doc for f in pg.get_fonts(full=True))
            if allow_cjk is None and anon:
                sample = "".join(doc[i].get_text("text") for i in range(min(2, len(doc))))
                cjk_prose = len(_CJK_TEXT_RE.findall(sample)) >= 10
    except Exception:
        pass

    if has_type3:
        _add(findings, "error" if (strict or expect_single_page) else "warning", "PDF_TYPE3_FONT", pdf_label, "", "PDF embeds Type 3 bitmap fonts (set pdf.fonttype=42 / embed TrueType or Type 1 fonts)")
    if m_path := _PDF_PATH_LEAK_RE.search(raw):
        snippet = m_path.group(0)[:48].decode("latin-1", errors="replace")
        _add(findings, "error", "PDF_PATH_LEAK", pdf_label, "", f"PDF binary leaks local filesystem path ({snippet!r}); suppress ptexinfo/metadata")
    if anon:
        if m_gen := _PDF_META_GEN_RE.search(raw):
            tag = m_gen.group(0)[:40].decode("latin-1", errors="replace")
            _add(findings, "error", "PDF_ANON_META", pdf_label, "", f"PDF leaks generator metadata ({tag!r}); scrub PDF Info dictionary")
        raw_author = m_auth.group(1).decode("latin-1", errors="replace").strip() if (m_auth := _PDF_AUTHOR_RE.search(raw)) else ""
        if (author := meta_author or raw_author) and not re.match(r"(?i)^anonymous\b", author):
            _add(findings, "error", "PDF_ANON_META", pdf_label, "", f"PDF Author metadata is non-anonymous ({author!r}); clear for double-blind submission")
        eff_allow_cjk = bool(allow_cjk) if allow_cjk is not None else cjk_prose
        if not eff_allow_cjk and (m_cjk := _PDF_CJK_FONT_RE.search(raw)):
            font_name = m_cjk.group(0).decode("latin-1", errors="replace")
            _add(findings, "error", "PDF_LOCALE_FONT", pdf_label, "", f"English double-blind PDF embeds OS CJK fallback font {font_name!r} (replace Unicode glyphs or pass --allow-cjk)")
    return findings


def _is_skipped_rel(path: Path, root: Path) -> bool:
    try:
        parts = path.relative_to(root).parts[:-1]
    except ValueError:
        return False
    return any(p in _SKIP_DIRS or p.startswith(".") for p in parts)


def _rank_tex(p: Path) -> tuple[int, str]:
    s = p.stem.lower()
    return (0 if s in ("main", "paper", "manuscript") else (1 if s.startswith(("main", "paper", "manuscript")) else 2), p.name.lower())


def _read_gate_cfg(root: Path) -> tuple[Path | None, bool, Path | None]:
    root_res, main_tex, cfg_pdf, cfg_pdf_set = root.resolve(), None, None, False
    if not (pg_file := root / "paper_gate.json").is_file():
        return main_tex, cfg_pdf_set, cfg_pdf
    try:
        cfg = json.loads(pg_file.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return main_tex, cfg_pdf_set, cfg_pdf
    if not isinstance(cfg, dict):
        return main_tex, cfg_pdf_set, cfg_pdf
    if mt := str(cfg.get("main_tex") or cfg.get("main") or "").strip():
        try:
            if (cr := (root / mt).resolve(strict=True)).is_file() and cr.suffix.lower() == ".tex" and cr.is_relative_to(root_res):
                main_tex = root / mt
        except OSError:
            pass
    if pf := str(cfg.get("pdf") or "").strip():
        cfg_pdf_set = True
        try:
            if (pcr := (root / pf).resolve(strict=True)).is_file() and pcr.suffix.lower() == ".pdf" and pcr.is_relative_to(root_res):
                cfg_pdf = pcr
        except OSError:
            pass
    return main_tex, cfg_pdf_set, cfg_pdf


def _discover_inputs(target: Path, tex_args: list[Path] | None, log_arg: Path | None, pdf_arg: Path | None):
    if target.is_file():
        root, t_res = target.parent, target.resolve()
        tex_files = tex_args or ([target] if target.suffix.lower() == ".tex" else [])
        pdf_path = pdf_arg or (target if target.suffix.lower() == ".pdf" else None)
        if pdf_path is None:
            cfg_set, cfg_p = False, None
            for d in (root, root.parent):
                if (d / "paper_gate.json").is_file():
                    cm, cset, cp = _read_gate_cfg(d)
                    if (cm is not None and cm.resolve() == t_res) or (d == root and cm is None):
                        cfg_set, cfg_p = cset, cp
                        if d != root: root = d
                        break
            pdf_path = cfg_p if cfg_set else (target.with_suffix(".pdf") if target.with_suffix(".pdf").is_file() else None)
        log_path = log_arg or (target.with_suffix(".log") if target.with_suffix(".log").is_file() else (pdf_path.with_suffix(".log") if (pdf_path and pdf_path.with_suffix(".log").is_file()) else None))
        return root, tex_files, log_path, pdf_path
    root = target
    main_tex, cfg_pdf_set, cfg_pdf = _read_gate_cfg(root)
    if main_tex is None:
        dc = [p for p in sorted(root.glob("*.tex")) if "\\documentclass" in p.read_text(encoding="utf-8-sig", errors="ignore")[:2000]]
        pool = [p for p in dc if not p.stem.lower().endswith(("_zh", "-zh"))] or dc
        main_tex = min(pool, key=_rank_tex) if pool else ((root / "main.tex") if (root / "main.tex").is_file() else None)
    tex_files = tex_args or ([main_tex] if main_tex else [p for p in sorted(root.rglob("*.tex")) if not _is_skipped_rel(p, root)])
    if pdf_arg is not None:
        pdf_path = pdf_arg
    elif cfg_pdf_set:
        pdf_path = cfg_pdf
    elif main_tex is not None:
        pdf_path = main_tex.with_suffix(".pdf") if main_tex.with_suffix(".pdf").is_file() else None
    else:
        top_pdfs = [p for p in sorted(root.glob("*.pdf")) if not _FIG_PDF_STEM_RE.match(p.stem)]
        std_pdf = next((root / n for n in ("main.pdf", "paper.pdf", "manuscript.pdf") if (root / n).is_file()), None)
        pdf_path = std_pdf or (top_pdfs[0] if len(top_pdfs) == 1 else None)
    log_path = log_arg
    if log_path is None:
        for cand in ([main_tex.with_suffix(".log")] if main_tex else []) + ([pdf_path.with_suffix(".log")] if pdf_path else []):
            if cand.is_file():
                log_path = cand
                break
        if log_path is None and main_tex is None:
            logs = sorted(root.glob("*.log"))
            pref = [l for l in logs if l.name.lower() not in {"bib.log", "texput.log"}]
            log_path = (pref or logs or [None])[0]
    return root, tex_files, log_path, pdf_path


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("target", type=Path, help="paper directory or main .tex file")
    ap.add_argument("--tex", nargs="+", type=Path, default=None)
    ap.add_argument("--log", type=Path, default=None)
    ap.add_argument("--pdf", type=Path, default=None)
    ap.add_argument("--venue", default="arxiv")
    ap.add_argument("--page-limit", type=int, default=None)
    ap.add_argument("--overfull-pt", type=float, default=6.0)
    ap.add_argument("--render-annotated", action="store_true")
    ap.add_argument("--out-dir", type=Path, default=None)
    ap.add_argument("--snapshot-prose", type=Path, default=None)
    ap.add_argument("--verify-prose", type=Path, default=None)
    ap.add_argument("--allow-cjk", action="store_true", help="allow OS CJK fonts in double-blind PDF hygiene checks")
    ap.add_argument("--no-anonymity", action="store_true", help="skip double-blind PDF author/metadata checks")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    root, tex_files, log_path, pdf_path = _discover_inputs(args.target, args.tex, args.log, args.pdf)
    if args.snapshot_prose is not None:
        fp = snapshot_prose(tex_files, args.snapshot_prose, root=root)
        print(f"PROSE SNAPSHOT SAVED ({len(fp)} files) -> {args.snapshot_prose}")
        return 0

    findings: list[dict] = []
    if args.log is not None and not args.log.is_file():
        _add(findings, "error", "MISSING_LOG", str(args.log), "", f"explicit --log file not found: {args.log}")
    elif log_path and log_path.is_file():
        findings.extend(parse_tex_log(log_path.read_text(encoding="utf-8", errors="replace"), overfull_pt=args.overfull_pt))
    findings.extend(scan_tex_sources(tex_files, venue=args.venue, root=root))
    if args.pdf is not None and not args.pdf.is_file():
        _add(findings, "error", "MISSING_PDF", str(args.pdf), "", f"explicit --pdf file not found: {args.pdf}")
    elif pdf_path and pdf_path.is_file():
        render_dir = (args.out_dir or (root / ".gate_cache" / "typeset_preview")) if args.render_annotated else None
        findings.extend(audit_pdf(pdf_path, venue=args.venue, page_limit=args.page_limit, render_dir=render_dir, root=root))
        findings.extend(audit_pdf_hygiene(pdf_path, venue=args.venue, check_anonymity=(False if args.no_anonymity else None), allow_cjk=(True if args.allow_cjk else None), root=root))
    if args.verify_prose is not None:
        for diff in verify_prose(tex_files, args.verify_prose, root=root):
            _add(findings, "error", "PROSE_DRIFT", diff["file"], "", diff["reason"])

    errors = [f for f in findings if f["severity"] == "error"]
    warnings = [f for f in findings if f["severity"] == "warning"]
    if args.json:
        print(json.dumps({"errors": errors, "warnings": warnings}, ensure_ascii=False, indent=2))
    else:
        for item in errors + warnings:
            loc = f":{item['line']}" if item["line"] else ""
            print(f"[{item['severity'].upper()}] {item['kind']} {item['file']}{loc} — {item['message']}")
        print(f"LAYOUT AUDIT: {len(errors)} error(s), {len(warnings)} warning(s)")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
