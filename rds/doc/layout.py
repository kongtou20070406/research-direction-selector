"""Zero-token LaTeX layout auditor, PDF hygiene & Revision-Comparison PDF builder (`rds.doc.layout`).

Unifies `skills/latex-typeset/scripts/layout_audit.py` and `scripts/rds_revision_pdf.py` over
`rds.doc.tex_parse` and `rds.kernel.fs`.
"""

from __future__ import annotations

import difflib
import html
import json
import math
import os
from pathlib import Path
import re
import statistics
import tempfile
from typing import Any

from rds.doc import tex_parse
from rds.kernel import fs as _fs

SURFACE_OWNERS: dict[str, str] = {"SHRINK_RESIZEBOX": "layout_geometry", "SHRINK_SCALEBOX": "layout_geometry"}
CANONICAL_DOMAINS: dict[str, str] = {"SHRINK_RESIZEBOX": "tex_table_resizebox", "SHRINK_SCALEBOX": "tex_table_scalebox"}
VENUE_LIMITS: dict[str, int | None] = {
    "icml": 8, "neurips": 9, "iclr": 10, "cvpr": 8, "iccv": 8, "eccv": 14, "acl": 8, "emnlp": 8, "tacl": 10, "icme": 6, "arxiv": None,
}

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
_GEOM_HACK_RE = re.compile(r"\\addtolength\s*\{\s*\\(?:(textheight|textwidth)\s*\}\s*\{\s*([+-]?\s*[0-9.]+)|(parskip)\s*\}\s*\{\s*(-\s*[0-9.]+))")
_FLOAT_SKIP_HACK_RE = re.compile(r"\\(?:setlength|addtolength)\s*\{\s*\\((?:above|below)captionskip|(?:dbl)?textfloatsep|(?:dbl)?floatsep|intextsep)\s*\}")
_PDF_PAGE_RE = re.compile(rb"/Type\s*/Page(?!s)\b")
_PDF_TYPE3_RE = re.compile(rb"/Subtype\s*/Type3\b")
_PDF_META_GEN_RE = re.compile(rb"(?:HeadlessChrome|Skia/PDF|/Creator\s*\(\s*(?:Google Chrome|Chromium|Mozilla))")
_PDF_AUTHOR_RE = re.compile(rb"/Author\s*\(([^)]{1,200})\)")
_PDF_CJK_FONT_RE = re.compile(rb"(?:STSong|Songti|PingFang|Heiti|Kaiti|SimSun|SimHei|MicrosoftYaHei|NotoSansCJK|SourceHan)")
_PDF_CJK_FONT_STR_RE = re.compile(r"(?:STSong|Songti|PingFang|Heiti|Kaiti|SimSun|SimHei|MicrosoftYaHei|NotoSansCJK|SourceHan)")
_PDF_META_GEN_STR_RE = re.compile(r"(?:HeadlessChrome|Skia/PDF|Google Chrome|Chromium|Mozilla)")
_PDF_PATH_LEAK_RE = re.compile(
    rb"(?:/(?:Users|home|private/tmp|var/folders)/[^\s()<>\[\]/\\]{1,80}"
    rb"|[A-Za-z]:\\+Users\\+[^\s()<>\[\]/\\]{1,80}"
    rb"|/PTEX\.FileName\s*\([^)]*(?:/U" + rb"sers/|/ho" + rb"me/|[A-Za-z]:\\+Users\\))"
)
_CJK_TEXT_RE = re.compile(r"[\u4e00-\u9fff]")
_TABULAR_BAR_RE = re.compile(r"\\begin\{tabularx?\}(?:\{[^}]*\})?\{([^}]*\|[^}]*)\}")
_SCALEBOX_RE = re.compile(r"\\scalebox\s*\{\s*([0-9.]+)\s*\}")
_RESIZEBOX_TAB_RE = re.compile(r"\\resizebox\s*\{[^}]*\}\s*\{[^}]*\}\s*\{[^{}]*?\\begin\{tabular[x*]?\}")
_FLOAT_H_RE = re.compile(r"\\begin\{(?:figure|table)\*?\}\s*\[(H|h!|!h|h)\]")
_HLINE_RE = re.compile(r"\\hline\b")
_TINY_RE = re.compile(r"\\tiny\b")
_HEADING_TEXT_RE = re.compile(r"^\s*(?:\d+(?:\.\d+)*\.?\s+\S|[A-Z]\.\d*\s+\S|Abstract\b|Introduction\b|Conclusion\b)")
_HARD_BOUNDARY_RE = re.compile(r"^\s*(?:(?:[A-Z]\.?\s+)?(?:Appendix|Appendices)(?:\s|$|:|：)|(?:Impact Statement|Broader Impact|Ethics Statement|References|Bibliography|参考文献|附录)(?:\s*[:：]?\s*$))", re.I)
_SOFT_BOUNDARY_RE = re.compile(r"^\s*Limitations(?:\s*[:：]?\s*$)", re.I)
_RESUMED_MAIN_SEC_RE = re.compile(r"^\s*(?:1[0-9]|[1-9])(?:\.\d+)*\.?\s+[A-Z\u4e00-\u9fff][^\n]*$")
_UNNUM_CONCLUSION_RE = re.compile(r"^\s*(?:(?:Discussion|Summary)\s+(?:and|&)\s+)?Conclusions?(?:\s+(?:and|&)\s+(?:Future Work|Outlook|Discussion))?(?:\s*[:：]?\s*$)|^\s*Concluding Remarks\s*$|^\s*(?:结论|总结(?:与展望)?)\s*$", re.I)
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
_ENV_HEADER_RE = re.compile(r"\\(begin|end)\{(aligned|split|multline|gather|align|alignat|alignedat|equation|table\*?|figure\*?|tabular[xy*]?|longtable|adjustbox)\*?\}")
_ENV_BRACE_ARGS = {"tabular": 1, "longtable": 1, "adjustbox": 1, "alignat": 1, "alignedat": 1, "tabularx": 2, "tabulary": 2, "tabular*": 2}

# Revision-Comparison PDF constants
_MAX_SPEC_BYTES = 2 * 1024 * 1024
_MAX_PDF_BYTES = 100 * 1024 * 1024
_A4_W, _A4_H, _MARGIN_L, _MARGIN_R = 595.0, 842.0, 38.0, 38.0
_TEAL, _TEAL_HEX, _BURNT, _BURNT_HEX = (0.0, 0.42, 0.36), "#006B5C", (0.706, 0.325, 0.035), "#B45309"
_HAIRLINE, _UNCHANGED_BG, _MINT_BG, _ZERO_AXIS = (0.886, 0.910, 0.941), (0.941, 0.961, 0.980), (0.925, 0.992, 0.961), (0.580, 0.639, 0.722)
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
_FIG_NUM_RE, _TAB_NUM_RE = re.compile(r"\b(?:Figure|Fig\.)\s+(\d+)\s*[:.]"), re.compile(r"\bTable\s+(\d+)\s*[:.]")
_LIGATURE_MAP = str.maketrans({"\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi", "\ufb04": "ffl", "\u00ad": "", "\u2010": "-", "\u2011": "-", "\u2013": "-", "\u2014": "-"})
_BASE_CSS = (
    "body { font-family: 'Microsoft YaHei', 'Noto Sans CJK SC', 'PingFang SC', sans-serif; color: #1F2937; margin: 0; padding: 0; line-height: 1.42; }"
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
        raise RuntimeError("PyMuPDF is required (`pip install pymupdf`).") from exc


def _has_reparse_ancestor(path: Path) -> bool:
    cur = path.expanduser()
    cur = (Path.cwd() / cur) if not cur.is_absolute() else cur
    seen: set[Path] = set()
    while cur not in seen:
        seen.add(cur)
        if not (os.name != "nt" and cur in (Path("/var"), Path("/tmp"), Path("/etc"))) and _fs.is_reparse_or_link(cur):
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


def _add(out: list[dict], sev: str, kind: str, fname: str, line: str, msg: str) -> None:
    out.append({"severity": sev, "kind": kind, "file": fname, "line": line, "message": msg})


def _rel_posix(path: Path, root: Path | None) -> str:
    if root is not None:
        try:
            return path.resolve().relative_to(root.resolve()).as_posix()
        except (OSError, ValueError):
            pass
    return path.name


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
    cur_file = lambda: next((f for f in reversed(file_stack) if f != "<group>"), "main.tex")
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
                _add(findings, "error" if pts >= error_overfull_pt else "warning", "OVERFULL_HBOX", cur_file(), _line_tag(m, 1), f"Overfull \\hbox ({pts:.1f}pt too wide)")
        elif m := _OVERFULL_VBOX_RE.search(line):
            _add(findings, "error", "OVERFULL_VBOX", cur_file(), _line_tag(m, 1), f"Overfull \\vbox ({float(m.group(1)):.1f}pt too high)")
        elif m := _UNDERFULL_BOX_RE.search(line):
            if int(m.group(2)) >= 10000:
                _add(findings, "warning", f"UNDERFULL_{m.group(1).upper()}", cur_file(), _line_tag(m, 2), f"Underfull \\{m.group(1)} (badness {m.group(2)})")
        elif m := _FLOAT_TOO_LARGE_RE.search(line):
            _add(findings, "error", "FLOAT_TOO_LARGE", cur_file(), f"L{m.group(2)}" if m.group(2) else "", f"Float too large for page by {m.group(1)}pt")
        elif m := _UNDEF_REF_RE.search(line):
            _add(findings, "error", "UNDEFINED_REF", cur_file(), f"L{m.group(3)}" if m.group(3) else "", f"Undefined {m.group(1).lower()} `{m.group(2)}`")
        elif m := _MISSING_CHAR_RE.search(line):
            _add(findings, "error", "MISSING_CHAR", cur_file(), "", f"Missing character `{m.group(1)}` in font {m.group(2).strip()}")
        elif _FATAL_LOG_RE.search(line):
            _add(findings, "error", "COMPILE_ABORTED", cur_file(), "", line.strip())
    return findings


def _to_pt(value: float, unit: str) -> float:
    return value * {"pt": 1.0, "em": 10.0, "ex": 4.5, "cm": 28.35, "mm": 2.835, "in": 72.0}.get(unit, 1.0)


def _expand_tex_inputs(tex_files: list[Path], root: Path | None = None) -> list[Path]:
    return tex_parse.collect_tex_input_files(tex_files, root=root, exclude_dirs=frozenset())


def scan_tex_sources(tex_files: list[Path], *, venue: str = "arxiv", root: Path | None = None) -> list[dict]:
    """Scan .tex sources (expanding \\input/\\include children) for desk-reject hacks and anti-patterns."""
    findings: list[dict] = []
    v_low = venue.lower()
    sev_hack = "error" if v_low != "arxiv" else "warning"
    for path in _expand_tex_inputs(tex_files, root=root):
        try:
            raw_text = path.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            continue
        fname = _rel_posix(path, root)
        joined = tex_parse.strip_tex_comments(tex_parse.strip_comment_and_verbatim_envs(raw_text, preserve_newlines=True))
        for lno, line in enumerate(joined.splitlines(), 1):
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
        for m_rb in _RESIZEBOX_TAB_RE.finditer(joined):
            _add(findings, "warning", "SHRINK_RESIZEBOX", fname, f"L{joined[: m_rb.start()].count(chr(10)) + 1}", "\\resizebox wrapping tabular distorts font scale; prefer \\small/\\footnotesize, \\tabcolsep, or routing secondary columns to Appendix")
        if v_low not in ("acl", "emnlp", "tacl", "cvpr", "iccv", "eccv"):
            for m_tab in re.finditer(r"\\begin\{(table\*?)\}(.*?)\\end\{\1\}", joined, re.S):
                body = m_tab.group(2)
                cap_pos, end_tab_pos = body.find("\\caption"), max(body.rfind("\\end{tabular}"), body.rfind("\\end{tabularx}"))
                if cap_pos != -1 and end_tab_pos != -1 and cap_pos > end_tab_pos:
                    _add(findings, "warning", "TABLE_CAPTION_BELOW", fname, f"L{joined[: m_tab.start()].count(chr(10)) + 1}", "Table \\caption sits below tabular; venue style expects captions above tables")
    return findings


def _strip_env_headers(text: str) -> str:
    out, cursor = [], 0
    for m in _ENV_HEADER_RE.finditer(text):
        if m.start() < cursor:
            continue
        out.append(text[cursor : m.start()])
        pos = m.end()
        if m.group(1) == "begin":
            env = m.group(2)
            while True:
                p = pos
                while p < len(text) and text[p] in " \t":
                    p += 1
                if (end_opt := tex_parse.skip_balanced_group(text, p, "[", "]")) is None:
                    break
                pos = end_opt
            for _ in range(_ENV_BRACE_ARGS.get(env, 0)):
                p = pos
                while p < len(text) and text[p] in " \t":
                    p += 1
                if (end_arg := tex_parse.skip_balanced_group(text, p, "{", "}")) is None:
                    break
                pos = end_arg
                while True:
                    p2 = pos
                    while p2 < len(text) and text[p2] in " \t":
                        p2 += 1
                    if (end_opt2 := tex_parse.skip_balanced_group(text, p2, "[", "]")) is None:
                        break
                    pos = end_opt2
        out.append(" ")
        cursor = pos
    out.append(text[cursor:])
    return "".join(out)


def _normalize_prose(text: str) -> list[str]:
    cleaned = tex_parse.strip_tex_comments(tex_parse.strip_comment_and_verbatim_envs(text, preserve_newlines=True))
    cleaned = _STRIP_LAYOUT_CMDS.sub(" ", _TEXORPDF_RE.sub(r"\1", cleaned))
    cleaned = re.sub(r"\\scalebox\{[^}]*\}(?:\[[^\]]*\])?", " ", re.sub(r"\\resizebox\{[^}]*\}\{[^}]*\}", " ", re.sub(r"\\makecell(?:\[[^\]]*\])?", " ", _strip_env_headers(cleaned))))
    return re.findall(r"[A-Za-z0-9_.\-%]+|[<>=≠≤≥±+\-*/^]+|[\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af\u0370-\u03ff]+", cleaned.replace("\\\\", " ").replace("&", " "))


def extract_prose_fingerprint(tex_files: list[Path], root: Path | None = None) -> dict[str, list[str]]:
    return {_rel_posix(p, root): _normalize_prose(p.read_text(encoding="utf-8-sig", errors="replace")) for p in sorted(_expand_tex_inputs(tex_files, root=root))}


def snapshot_prose(tex_files: list[Path], out_path: Path, root: Path | None = None) -> dict[str, list[str]]:
    fp = extract_prose_fingerprint(tex_files, root=root)
    _fs.atomic_write_json(out_path, fp)
    return fp


def verify_prose(tex_files: list[Path], snapshot_path: Path, root: Path | None = None) -> list[dict]:
    expected: dict[str, list[str]] = json.loads(snapshot_path.read_text(encoding="utf-8-sig"))
    actual = extract_prose_fingerprint(tex_files, root=root)
    diffs: list[dict] = []
    for key in sorted(set(expected) | set(actual)):
        exp_t, act_t = expected.get(key), actual.get(key)
        if exp_t is None:
            diffs.append({"file": key, "reason": "unexpected new file"})
        elif act_t is None:
            diffs.append({"file": key, "reason": "missing file from snapshot"})
        elif exp_t != act_t:
            pos = next((i for i, (a, b) in enumerate(zip(exp_t, act_t)) if a != b), min(len(exp_t), len(act_t)))
            diffs.append({"file": key, "reason": f"prose/number drift at token {pos}: expected {exp_t[pos:pos+4]} != got {act_t[pos:pos+4]}"})
    return diffs


def _merge_intervals(intervals: list[tuple[float, float]]) -> list[tuple[float, float]]:
    if not intervals:
        return []
    merged = [sorted(intervals)[0]]
    for lo, hi in sorted(intervals)[1:]:
        if lo <= merged[-1][1] + 2.0:
            merged[-1] = (merged[-1][0], max(merged[-1][1], hi))
        else:
            merged.append((lo, hi))
    return merged


def _extract_page_blocks(page, w: float) -> tuple[list[dict], list[float], list[tuple[float, float, float, float]]]:
    blocks, font_sizes, img_rects = [], [], []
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
        spans, lines_txt, max_size = [], [], 0.0
        for ln in blk.get("lines", []):
            ln_parts = []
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
            if lt := " ".join("".join(ln_parts).split()):
                lines_txt.append(lt)
        if lines_txt and spans:
            blocks.append({"bbox": (min(s[0] for s in spans), min(s[1] for s in spans), max(s[2] for s in spans), max(s[3] for s in spans)), "type": 0, "text": " ".join(lines_txt), "lines": lines_txt, "spans": spans, "max_size": max_size})
    return blocks, font_sizes, img_rects


def _blocks_really_overlap(ba: dict, bb: dict, img_rects: list[tuple[float, float, float, float]]) -> bool:
    if ba["type"] == 1 and bb["type"] == 1:
        return False
    ax0, ay0, ax1, ay1 = ba["bbox"]
    bx0, by0, bx1, by1 = bb["bbox"]
    iw, ih = min(ax1, bx1) - max(ax0, bx0), min(ay1, by1) - max(ay0, by0)
    if iw <= 3.0 or ih <= 3.0 or (iw * ih) / min(max(1.0, (ax1 - ax0) * (ay1 - ay0)), max(1.0, (bx1 - bx0) * (by1 - by0))) <= 0.12:
        return False
    in_any = lambda box, rects: any(box[0] >= r[0] - 6.0 and box[2] <= r[2] + 6.0 and box[1] >= r[1] - 6.0 and box[3] <= r[3] + 6.0 for r in rects)
    if ba["type"] != bb["type"]:
        t_blk, i_blk = (ba, bb) if ba["type"] == 0 else (bb, ba)
        if len(t_blk["text"]) <= 4 or in_any(t_blk["bbox"], [i_blk["bbox"]]):
            return False
        ix0, iy0, ix1, iy1 = i_blk["bbox"]
        return any(len(st) > 4 and (siw := min(sx1, ix1) - max(sx0, ix0)) > 3.0 and (sih := min(sy1, iy1) - max(sy0, iy0)) > 3.0 and (siw * sih) / max(1.0, (sx1 - sx0) * (sy1 - sy0)) > 0.15 for sx0, sy0, sx1, sy1, st in t_blk["spans"])
    if len(ba["text"]) <= 4 or len(bb["text"]) <= 4 or in_any(ba["bbox"], img_rects) or in_any(bb["bbox"], img_rects):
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
    pdf_path: Path, *, venue: str = "arxiv", page_limit: int | None = None,
    margin_pt: float = 24.0, render_dir: Path | None = None, dpi: int = 150, root: Path | None = None,
) -> list[dict]:
    """Audit PDF page limit, margins, box collisions, orphan headings, white voids, and render annotated PNGs."""
    pdf_label = _rel_posix(pdf_path, root)
    try:
        fitz = _import_fitz()
    except RuntimeError:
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
        main_pages, soft_cand, found_hard = len(doc), None, False
        for idx, page in enumerate(doc):
            if idx == 0:
                continue
            w_pg, h_pg = float(page.rect.width), float(page.rect.height)
            t_blks = [b for b in page_data[idx][0] if b["type"] == 0]
            is_2c = any(b["bbox"][2] < w_pg * 0.55 and (b["bbox"][2] - b["bbox"][0]) <= w_pg * 0.48 for b in t_blks) and any(b["bbox"][0] > w_pg * 0.45 and (b["bbox"][2] - b["bbox"][0]) <= w_pg * 0.48 for b in t_blks)
            key_fn = (lambda b: (0 if b["bbox"][0] <= w_pg * 0.45 else 1, round(b["bbox"][1], 1), b["bbox"][0])) if is_2c else (lambda b: (round(b["bbox"][1], 1), b["bbox"][0]))
            has_body_above = False
            for blk in sorted(t_blks, key=key_fn):
                y0, y1, lines_txt = blk["bbox"][1], blk["bbox"][3], blk["lines"]
                if y1 <= 60.0 and len(lines_txt) <= 1:
                    continue
                first_ln = lines_txt[0]
                if len(first_ln) <= 60 and len(first_ln.split()) <= 5 and _HARD_BOUNDARY_RE.match(first_ln):
                    main_pages, found_hard = (soft_cand if soft_cand is not None else ((idx + 1) if has_body_above else idx)), True
                    break
                if soft_cand is None and len(first_ln) <= 60 and len(first_ln.split()) <= 5 and _SOFT_BOUNDARY_RE.match(first_ln):
                    soft_cand = (idx + 1) if has_body_above else idx
                    continue
                if soft_cand is not None:
                    btxt, fln = blk["text"].strip(), first_ln.strip()
                    resumed_num = len(btxt) <= 72 and len(btxt.split()) <= 8 and not btxt.endswith((".", ";", ",", ":")) and bool(_RESUMED_MAIN_SEC_RE.match(btxt)) and (blk["max_size"] >= doc_body_size * 1.05 or (len(lines_txt) == 1 and not re.match(r"^\d+\.\s", btxt)))
                    if resumed_num or (len(fln) <= 60 and not fln.endswith((".", ";", ",", ":")) and bool(_UNNUM_CONCLUSION_RE.match(fln))):
                        soft_cand, has_body_above = None, True
                        continue
                if y0 >= 36.0 and y1 <= h_pg - 36.0:
                    has_body_above = True
            if found_hard:
                break
        if not found_hard and soft_cand is not None:
            main_pages = soft_cand
        if limit is not None and main_pages > limit:
            _add(findings, "error", "PAGE_LIMIT", pdf_label, f"p1-p{main_pages}", f"Main body uses {main_pages} pages, exceeding {venue} limit {limit}")
        per_page_boxes: dict[int, list[tuple[str, str, tuple[float, float, float, float]]]] = {}
        main_has_float: list[bool] = []
        for p_idx, page in enumerate(doc):
            w, h = float(page.rect.width), float(page.rect.height)
            blocks, font_sizes, img_rects = page_data[p_idx]
            body_size = statistics.median(font_sizes) if font_sizes else 10.0
            marks: list[tuple[str, str, tuple[float, float, float, float]]] = []
            ptag = f"p{p_idx + 1}"
            for blk in blocks:
                x0, y0, x1, y1 = blk["bbox"]
                in_run_y = (y1 <= 60.0 and len(blk["lines"]) <= 1) or y0 >= h - 42.0
                if not (blk["type"] == 0 and len(blk["text"]) <= 80 and x0 >= margin_pt and x1 <= w - margin_pt and in_run_y) and (x0 < margin_pt or y0 < margin_pt or x1 > w - margin_pt or y1 > h - margin_pt):
                    _add(findings, "error", "MARGIN", pdf_label, ptag, f"{ptag}: block breaches {margin_pt:.0f}pt margin")
                    marks.append(("error", "MARGIN", blk["bbox"]))
            for i, ba in enumerate(blocks):
                for bb in blocks[i + 1 :]:
                    if _blocks_really_overlap(ba, bb, img_rects):
                        ox0, oy0 = max(ba["bbox"][0], bb["bbox"][0]), max(ba["bbox"][1], bb["bbox"][1])
                        sa = (ba["text"][:24] or "img").strip()
                        sb = (bb["text"][:24] or "img").strip()
                        _add(findings, "error", "OVERLAP", pdf_label, ptag, f"{ptag}: overlapping content boxes at ({ox0:.0f},{oy0:.0f}) ({sa!r} <-> {sb!r})")
                        marks.append(("error", "OVERLAP", (min(ba["bbox"][0], bb["bbox"][0]), min(ba["bbox"][1], bb["bbox"][1]), max(ba["bbox"][2], bb["bbox"][2]), max(ba["bbox"][3], bb["bbox"][3]))))
            for blk in blocks:
                txt = blk["text"]
                if blk["type"] != 0 or len(txt) > 90 or _MARGIN_LINENO_RE.fullmatch(txt) or "=" in txt or _EQ_NUM_END_RE.search(txt) or not _WORD_RE.search(txt):
                    continue
                x0, y0, x1, y1 = blk["bbox"]
                if (bool(_HEADING_TEXT_RE.match(txt)) or blk["max_size"] >= body_size * 1.12) and y0 >= h * 0.85 and not any(o is not blk and o["bbox"][1] > y1 - 1.0 and min(x1, o["bbox"][2]) > max(x0, o["bbox"][0]) for o in blocks):
                    _add(findings, "warning", "ORPHAN", pdf_label, ptag, f"{ptag}: orphan heading `{txt[:40]}` near page bottom")
                    marks.append(("warning", "ORPHAN", blk["bbox"]))
            if p_idx + 1 < main_pages and len(blocks) >= 2:
                merged_y = _merge_intervals([(b["bbox"][1], b["bbox"][3]) for b in blocks])
                for (_, pe), (ns, _) in zip(merged_y, merged_y[1:]):
                    if ns - pe >= h * 0.32:
                        _add(findings, "warning", "VOID", pdf_label, ptag, f"{ptag}: large vertical whitespace void ({ns - pe:.0f}pt)")
                        marks.append(("warning", "VOID", (margin_pt, pe, w - margin_pt, ns)))
            if venue.lower() != "arxiv" and p_idx + 1 == main_pages and main_pages >= 2 and blocks and (max(b["bbox"][3] for b in blocks) - min(b["bbox"][1] for b in blocks)) < h * 0.15:
                _add(findings, "warning", "SPARSE", pdf_label, ptag, f"{ptag}: trailing main page uses <15% height")
            if p_idx < main_pages:
                t_blks = [b for b in blocks if b["type"] == 0]
                is_two_col = any(s[2] < w * 0.55 and (s[2] - s[0]) <= w * 0.48 for b in t_blks for s in b["spans"]) and any(s[0] > w * 0.45 and (s[2] - s[0]) <= w * 0.48 for b in t_blks for s in b["spans"])
                if is_two_col and (hy := sum(1 for b in t_blks if not (b["bbox"][3] <= 60.0 and len(b["lines"]) <= 1) for ln in b["lines"] if re.search(r"[A-Za-z]-$", ln))) >= 15:
                    _add(findings, "warning", "HYPHEN-SPAM", pdf_label, ptag, f"{ptag}: {hy} line-end hyphens on 2-col body page (>=15); consider microtype/rewrapping")
                main_has_float.append(bool(img_rects) or any(_FLOAT_CAP_RE.match(b["text"]) for b in t_blks))
            per_page_boxes[p_idx] = marks
        run_start: int | None = None
        for idx, has_f in enumerate(main_has_float + [True]):
            if not has_f and run_start is None:
                run_start = idx + 1
            elif has_f and run_start is not None:
                if idx - run_start + 1 >= 3:
                    _add(findings, "warning", "SPREAD-FIGURE-VOID", pdf_label, f"p{run_start}-p{idx}", f"p{run_start}-p{idx}: {idx - run_start + 1} consecutive main-body pages without figures or tables")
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
    pdf_path: Path, *, venue: str = "arxiv", check_anonymity: bool | None = None,
    allow_cjk: bool | None = None, expect_single_page: bool = False, root: Path | None = None,
) -> list[dict]:
    """Audit raw PDF bytes & metadata for Type 3 fonts, path leaks, anonymity, and OS CJK font leaks."""
    if not pdf_path.is_file():
        return []
    pdf_label = _rel_posix(pdf_path, root)
    strict = venue.lower() != "arxiv"
    anon = strict if check_anonymity is None else bool(check_anonymity)
    raw = pdf_path.read_bytes()
    findings: list[dict] = []
    has_type3 = bool(_PDF_TYPE3_RE.search(raw))
    meta_author = meta_gen = fitz_cjk_font = ""
    cjk_prose, fitz_pages = False, None
    try:
        fitz = _import_fitz()
        with fitz.open(pdf_path) as doc:
            fitz_pages = len(doc)
            md = doc.metadata or {}
            meta_author = str(md.get("author") or "").strip()
            if mg := _PDF_META_GEN_STR_RE.search(f"{md.get('creator') or ''} {md.get('producer') or ''}".strip()):
                meta_gen = mg.group(0)
            for pg in doc:
                for f in pg.get_fonts(full=True):
                    if f[2] == "Type3":
                        has_type3 = True
                    if not fitz_cjk_font and (mc := _PDF_CJK_FONT_STR_RE.search(str(f[3] or ""))):
                        fitz_cjk_font = mc.group(0)
            if allow_cjk is None and anon:
                cjk_prose = len(_CJK_TEXT_RE.findall("".join(doc[i].get_text("text") for i in range(min(2, len(doc)))))) >= 10
    except Exception:
        pass
    n_pages = fitz_pages if fitz_pages is not None else len(_PDF_PAGE_RE.findall(raw))
    if expect_single_page and n_pages > 1:
        _add(findings, "error", "PDF_MULTIPAGE", pdf_label, "", f"Figure PDF has {n_pages} pages (expected 1); content overflowed its page height")
    if has_type3:
        _add(findings, "error" if (strict or expect_single_page) else "warning", "PDF_TYPE3_FONT", pdf_label, "", "PDF embeds Type 3 bitmap fonts (set pdf.fonttype=42 / embed TrueType or Type 1 fonts)")
    if m_path := _PDF_PATH_LEAK_RE.search(raw):
        _add(findings, "error", "PDF_PATH_LEAK", pdf_label, "", f"PDF binary leaks local filesystem path ({m_path.group(0)[:48].decode('latin-1', errors='replace')!r}); suppress ptexinfo/metadata")
    if anon:
        if m_gen := _PDF_META_GEN_RE.search(raw):
            _add(findings, "error", "PDF_ANON_META", pdf_label, "", f"PDF leaks generator metadata ({m_gen.group(0)[:40].decode('latin-1', errors='replace')!r}); scrub PDF Info dictionary")
        elif meta_gen:
            _add(findings, "error", "PDF_ANON_META", pdf_label, "", f"PDF leaks generator metadata ({meta_gen!r}); scrub PDF Info dictionary")
        raw_author = m_auth.group(1).decode("latin-1", errors="replace").strip() if (m_auth := _PDF_AUTHOR_RE.search(raw)) else ""
        if (author := meta_author or raw_author) and not re.match(r"(?i)^anonymous\b", author):
            _add(findings, "error", "PDF_ANON_META", pdf_label, "", f"PDF Author metadata is non-anonymous ({author!r}); clear for double-blind submission")
        if not (bool(allow_cjk) if allow_cjk is not None else cjk_prose):
            if font_name := fitz_cjk_font or (m_cjk.group(0).decode("latin-1", errors="replace") if (m_cjk := _PDF_CJK_FONT_RE.search(raw)) else ""):
                _add(findings, "error", "PDF_LOCALE_FONT", pdf_label, "", f"English double-blind PDF embeds OS CJK fallback font {font_name!r} (replace Unicode glyphs or pass --allow-cjk)")
    return findings


def _discover_inputs(target: Path, tex_args: list[Path] | None, log_arg: Path | None, pdf_arg: Path | None):
    if target.is_file():
        root, t_res = target.parent, target.resolve()
        tex_files = tex_args or ([target] if target.suffix.lower() == ".tex" else [])
        pdf_path = pdf_arg or (target if target.suffix.lower() == ".pdf" else None)
        if pdf_path is None:
            cfg_set, cfg_p = False, None
            for d in (root, root.parent):
                if (d / "paper_gate.json").is_file():
                    cm, cset, cp = tex_parse.resolve_cfg_main_tex(d), *tex_parse.resolve_cfg_pdf(d)
                    if (cm is not None and cm.resolve() == t_res) or (d == root and cm is None):
                        cfg_set, cfg_p = cset, cp
                        root = d if d != root else root
                        break
            pdf_path = cfg_p if cfg_set else (target.with_suffix(".pdf") if target.with_suffix(".pdf").is_file() else None)
        pdf_log = pdf_path.with_suffix(".log") if (pdf_path and pdf_path.with_suffix(".log").is_file()) else None
        return root, tex_files, log_arg or (target.with_suffix(".log") if target.with_suffix(".log").is_file() else pdf_log), pdf_path
    root = target
    main_tex = tex_parse.resolve_cfg_main_tex(root)
    cfg_set, cfg_pdf = tex_parse.resolve_cfg_pdf(root)
    if main_tex is None:
        main_tex = tex_parse.resolve_main_tex(root, include_latex_subdir=True)
        if not cfg_set and main_tex is not None and main_tex.parent != root and (main_tex.parent / "paper_gate.json").is_file():
            cfg_set, cfg_pdf = tex_parse.resolve_cfg_pdf(main_tex.parent)
    tex_files = tex_args or ([main_tex] if main_tex else [p for p in sorted(root.rglob("*.tex")) if not any(x in _SKIP_DIRS or x.startswith(".") for x in p.relative_to(root).parts[:-1])])
    if pdf_arg is not None:
        pdf_path = pdf_arg
    elif cfg_set:
        pdf_path = cfg_pdf
    elif main_tex is not None:
        pdf_path = main_tex.with_suffix(".pdf") if main_tex.with_suffix(".pdf").is_file() else None
    else:
        top_pdfs = [p for p in sorted(root.glob("*.pdf")) if not _FIG_PDF_STEM_RE.match(p.stem)]
        pdf_path = next((root / n for n in ("main.pdf", "paper.pdf", "manuscript.pdf") if (root / n).is_file()), top_pdfs[0] if len(top_pdfs) == 1 else None)
    log_path = log_arg or next((c for c in ([main_tex.with_suffix(".log")] if main_tex else []) + ([pdf_path.with_suffix(".log")] if pdf_path else []) if c.is_file()), None)
    if log_path is None and main_tex is None:
        logs = sorted(root.glob("*.log"))
        log_path = ([l for l in logs if l.name.lower() not in {"bib.log", "texput.log"}] or logs or [None])[0]
    return root, tex_files, log_path, pdf_path


def _summarize_counts(items: list[dict]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for it in items:
        k = str(it.get("kind") or "UNKNOWN")
        counts[k] = counts.get(k, 0) + 1
    return dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))


def format_layout_summary(res: dict[str, Any], *, max_errors: int = 8, max_warnings: int = 4) -> str:
    """Render a compact, kind-grouped summary instead of dumping 100+ line overflow walls."""
    errs = list(res.get("errors") or [])
    warns = list(res.get("warnings") or [])
    status = "PASS" if res.get("ok", not errs) else "FAIL"
    err_c = res.get("error_counts") or _summarize_counts(errs)
    warn_c = res.get("warning_counts") or _summarize_counts(warns)
    tag = ", ".join(f"{k}={v}" for k, v in list(err_c.items())[:6])
    hdr = f"LAYOUT [{status}] errors={len(errs)} warnings={len(warns)}" + (f" ({tag})" if tag else "")
    lines = [hdr]

    def _pick_diverse(items: list[dict], limit: int) -> list[dict]:
        by_k: dict[str, list[dict]] = {}
        for it in items:
            by_k.setdefault(str(it.get("kind") or "UNKNOWN"), []).append(it)
        picked: list[dict] = []
        idx = 0
        while len(picked) < limit:
            added = False
            for k in sorted(by_k, key=lambda kk: (-len(by_k[kk]), kk)):
                if idx < len(by_k[k]) and len(picked) < limit:
                    picked.append(by_k[k][idx])
                    added = True
            if not added:
                break
            idx += 1
        return picked

    for it in _pick_diverse(errs, max_errors):
        loc = f"{it.get('file', '')}:{it['line']}" if it.get("line") else str(it.get("file") or "")
        lines.append(f"  ERROR [{it.get('kind', '?')}] {loc} {it.get('message', '')}".rstrip())
    if len(errs) > max_errors:
        lines.append(f"  ... (+{len(errs) - max_errors} more errors; pass --json for full list)")
    if not errs and warns:
        wtag = ", ".join(f"{k}={v}" for k, v in list(warn_c.items())[:5])
        lines.append(f"  WARN  summary: {wtag}")
        for it in _pick_diverse(warns, max_warnings):
            loc = f"{it.get('file', '')}:{it['line']}" if it.get("line") else str(it.get("file") or "")
            lines.append(f"  WARN  [{it.get('kind', '?')}] {loc} {it.get('message', '')}".rstrip())
    return "\n".join(lines)


def run_layout_audit(
    target: Path, *, tex: list[Path] | None = None, log: Path | None = None, pdf: Path | None = None,
    venue: str = "arxiv", page_limit: int | None = None, overfull_pt: float = 6.0,
    render_annotated: bool = False, out_dir: Path | None = None, snapshot_prose_path: Path | None = None,
    verify_prose_path: Path | None = None, allow_cjk: bool = False, no_anonymity: bool = False,
) -> dict[str, Any]:
    """Programmatic entrypoint for `rds typeset`."""
    target = Path(target)
    if not target.exists():
        err_f = [{"severity": "error", "kind": "MISSING_TARGET", "file": str(target), "line": "", "message": f"target path not found: {target}"}]
        return {"ok": False, "errors": err_f, "warnings": [], "error_counts": {"MISSING_TARGET": 1}, "warning_counts": {}, "counts_by_kind": {"MISSING_TARGET": 1}, "findings_count": 1}
    root, tex_files, log_path, pdf_path = _discover_inputs(target, tex, log, pdf)
    if snapshot_prose_path is not None:
        if not tex_files:
            err_f = [{"severity": "error", "kind": "NO_TEX_SOURCES", "file": str(target), "line": "", "message": f"no .tex sources found under {target} to snapshot"}]
            return {"ok": False, "errors": err_f, "warnings": [], "error_counts": {"NO_TEX_SOURCES": 1}, "warning_counts": {}, "counts_by_kind": {"NO_TEX_SOURCES": 1}, "findings_count": 1}
        fp = snapshot_prose(tex_files, snapshot_prose_path, root=root)
        return {"ok": True, "snapshot_files": len(fp), "snapshot_path": str(snapshot_prose_path), "errors": [], "warnings": [], "error_counts": {}, "warning_counts": {}, "counts_by_kind": {}, "findings_count": 0}
    findings: list[dict] = []
    if tex:
        for tp in tex:
            if not Path(tp).is_file():
                _add(findings, "error", "MISSING_TEX", str(tp), "", f"explicit --tex file not found: {tp}")
    if log is not None and not log.is_file():
        _add(findings, "error", "MISSING_LOG", str(log), "", f"explicit --log file not found: {log}")
    elif log_path and log_path.is_file():
        findings.extend(parse_tex_log(log_path.read_text(encoding="utf-8", errors="replace"), overfull_pt=overfull_pt))
    findings.extend(scan_tex_sources([p for p in tex_files if p.is_file()], venue=venue, root=root))
    if pdf is not None and not pdf.is_file():
        _add(findings, "error", "MISSING_PDF", str(pdf), "", f"explicit --pdf file not found: {pdf}")
    elif pdf_path and pdf_path.is_file():
        render_dir = (out_dir or (root / ".gate_cache" / "typeset_preview")) if render_annotated else None
        findings.extend(audit_pdf(pdf_path, venue=venue, page_limit=page_limit, render_dir=render_dir, root=root))
        findings.extend(audit_pdf_hygiene(pdf_path, venue=venue, check_anonymity=(False if no_anonymity else None), allow_cjk=(True if allow_cjk else None), root=root))
    if verify_prose_path is not None:
        if not verify_prose_path.is_file():
            _add(findings, "error", "MISSING_PROSE_SNAPSHOT", str(verify_prose_path), "", f"prose snapshot not found: {verify_prose_path} (run --snapshot-prose first)")
        else:
            try:
                for diff in verify_prose([p for p in tex_files if p.is_file()], verify_prose_path, root=root):
                    _add(findings, "error", "PROSE_DRIFT", diff["file"], "", diff["reason"])
            except (ValueError, OSError, TypeError) as exc:
                _add(findings, "error", "INVALID_PROSE_SNAPSHOT", str(verify_prose_path), "", f"invalid prose snapshot JSON: {exc}")
    errors = [f for f in findings if f["severity"] == "error"]
    warnings = [f for f in findings if f["severity"] == "warning"]
    return {
        "ok": not errors, "errors": errors, "warnings": warnings,
        "error_counts": _summarize_counts(errors), "warning_counts": _summarize_counts(warnings),
        "counts_by_kind": _summarize_counts(findings), "findings_count": len(findings),
    }



# Re-export revision-comparison PDF API from `rds.doc.revision_pdf` (split for module size budget).
from rds.doc.revision_pdf import (  # noqa: E402, F401
    HIGHLIGHT_CATEGORIES,
    build_revision_pdf,
    build_starter_spec,
    validate_revision_spec,
)
