"""Extract manuscript text from LaTeX source without running TeX."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Sequence

_TOKEN = re.compile(r"\\([A-Za-z@]+\*?|[\s\S])|\$\$?|[{}&]")
TEX_COMMENT_RE = re.compile(r"(?<!\\)(?:\\\\)*(?P<cmt>%[^\n]*)")
_URL_CMD_RE = re.compile(r"\\(?:url|path)\{(?:[^{}]|\{[^{}]*\})*\}|\\href\{(?:[^{}]|\{[^{}]*\})*\}")
_CITE_CMD_RE = re.compile(
    r"\\(?:(?:[Pp]aren|[Tt]ext|[Aa]uto|[Ff]oot|[Ss]mart|[Ss]uper|[Ff]ull|[Nn]o)?[Cc]ite[a-zA-Z]*\*?)"
    r"(?:\s*\[[^\]]*\])*\s*\{([^{}]+)\}"
)
_MULTICITE_CMD_RE = re.compile(
    r"\\(?:(?:[Pp]aren|[Tt]ext|[Aa]uto|[Ff]oot|[Ss]mart|[Ss]uper|[Ff]ull)?[Cc]ites\*?)"
    r"((?:\s*(?:\([^)]*\))*(?:\[[^\]]*\])*\s*\{[^{}]+\})+)"
)
_INLINE_PAREN_MATH_RE = re.compile(r"(?<!\\)\\\((?:\\.|[^\\])*?\\\)")


def _mask_url_percents(text: str) -> tuple[str, list[tuple[int, int]]]:
    spans = [(m.start(), m.end()) for m in _URL_CMD_RE.finditer(text)]
    if not spans:
        return text, spans
    buf = list(text)
    for a, b in spans:
        for i in range(a, b):
            if buf[i] == "%": buf[i] = "\x00"
    return "".join(buf), spans


def strip_tex_comments(text: str) -> str:
    """Strip unescaped LaTeX `%` comments while preserving `\\`, `\\%`, `%` inside \\url/\\href/\\path, and line count."""
    masked, spans = _mask_url_percents(text)
    out = TEX_COMMENT_RE.sub(lambda m: m.group(0)[: m.start("cmt") - m.start()], masked)
    return out.replace("\x00", "%") if spans else out


def mask_tex_comments(text: str, fill: str = " ") -> str:
    """Replace unescaped LaTeX `%` comments with `fill` characters, preserving offsets, `\\`, and URL `%`."""
    masked, spans = _mask_url_percents(text)
    out = TEX_COMMENT_RE.sub(lambda m: m.group(0)[: m.start("cmt") - m.start()] + fill * len(m.group("cmt")), masked)
    return out.replace("\x00", "%") if spans else out


def cite_keys(text: str) -> list[str]:
    """Extract all natbib & biblatex citation keys in document order (including multiline & multicite)."""
    clean = strip_tex_comments(text)
    events, covered = [], []
    for mm in _MULTICITE_CMD_RE.finditer(clean):
        covered.append((mm.start(), mm.end()))
        events.append((mm.start(), [k.strip() for grp in re.findall(r"\{([^{}]+)\}", mm.group(1)) for k in grp.split(",") if k.strip()]))
    for m in _CITE_CMD_RE.finditer(clean):
        if not any(a <= m.start() < b for a, b in covered):
            events.append((m.start(), [k.strip() for k in m.group(1).split(",") if k.strip()]))
    events.sort(key=lambda it: it[0])
    return [k for _, ks in events for k in ks]


def strip_cites(text: str, repl: str = "") -> str:
    return _CITE_CMD_RE.sub(repl, _MULTICITE_CMD_RE.sub(repl, text))


def has_cite(text: str) -> bool:
    return bool(cite_keys(text))


def mask_inline_math(text: str, repl: str = " MATH ") -> str:
    out = _INLINE_PAREN_MATH_RE.sub(repl, text)
    return re.sub(r"(?<!\\)\$[^$\n]+?(?<!\\)\$", repl, re.sub(r"(?<!\\)\$\$[\s\S]*?(?<!\\)\$\$", repl, out))
_SOURCE_TOKEN = re.compile(
    r"\\begin\{(?P<literal>verbatim\*?|Verbatim|lstlisting|minted)\}.*?\\end\{(?P=literal)\}"
    r"|(?P<comment>%[^\r\n]*)|\\(?P<command>[A-Za-z@]+\*?|[\s\S])",
    re.S,
)
_REFERENCE = re.compile(
    r"label|(?:[a-zA-Z]*cite[a-zA-Z]*|ref|pageref|eqref|autoref|cref|Cref|"
    r"nameref|vref|subref|refstepcounter|nocite)\*?"
)
_ENV = re.compile(r"\{([A-Za-z]+\*?)\}")
_DISPLAY = {"equation", "align", "alignat", "flalign", "gather", "multline",
            "displaymath", "eqnarray", "split", "aligned", "alignedat", "gathered"}
_TABLE = {"tabular", "tabularx", "tabulary", "longtable", "array"}
_VERBATIM = {"verbatim", "Verbatim", "lstlisting", "minted"}
_HEADINGS = {"chapter": "# ", "section": "## ", "subsection": "### ",
             "subsubsection": "#### ", "paragraph": "##### "}
_LAYOUT_ARGS = {
    "includegraphics": 1, "input": 1, "include": 1, "bibliography": 1, "bibliographystyle": 1,
    "hspace": 1, "vspace": 1, "rule": 2, "setlength": 2, "addtolength": 2,
    "cline": 1, "cmidrule": 1, "specialrule": 3, "draftlabel": 1,
}
_SKIP_LEADING_ARGS = {
    "href": 1, "hypertarget": 1, "textcolor": 1, "colorbox": 1, "raisebox": 1,
    "multicolumn": 2, "multirow": 2, "drafttable": 1,
}
_LITERALS = {"%": "%", "&": "&", "#": "#", "_": "_", "{": "{", "}": "}", "$": "$",
             "textasciitilde": "~", "textbackslash": "\\", "textbar": "|",
             ",": " ", ";": " ", ":": " ", " ": " ", "enspace": " ", "quad": " ", "qquad": " "}


def _group(text: str, pos: int, opener: str) -> tuple[str, int] | None:
    while pos < len(text) and text[pos].isspace():
        pos += 1
    if pos >= len(text) or text[pos] != opener:
        return None
    stack = ["}" if opener == "{" else "]"]
    start = pos + 1
    pos = start
    while pos < len(text):
        c = text[pos]
        if c == "\\":
            pos += 2
            continue
        if c == stack[-1]:
            stack.pop()
            if not stack:
                return text[start:pos], pos + 1
        elif c == "{" or (c == "[" and stack[-1] == "]"):
            stack.append("}" if c == "{" else "]")
        pos += 1
    return None


def _skip_options(text: str, pos: int) -> int:
    while (arg := _group(text, pos, "[")) is not None:
        pos = arg[1]
    return pos


def _skip_args(text: str, pos: int, count: int) -> int:
    for _ in range(count):
        arg = _group(text, _skip_options(text, pos), "{")
        if arg is None:
            break
        pos = arg[1]
    return pos


def _without_references(source: str) -> tuple[str, set[str]]:
    text = _SOURCE_TOKEN.sub(lambda m: "" if m["comment"] is not None else m[0], source)
    labels = set()
    chunks = []
    start = 0
    for m in _SOURCE_TOKEN.finditer(text):
        command = m["command"]
        if m.start() < start or command is None or not _REFERENCE.fullmatch(command):
            continue
        arg = _group(text, _skip_options(text, m.end()), "{")
        if command == "label" and arg is not None:
            labels.add(arg[0].strip())
        chunks.append(text[start:m.start()])
        stop = arg[1] if arg is not None else _skip_options(text, m.end())
        # Keep line breaks for reviewer context and the checker's diagnostics.
        chunks.append("\n" * text[m.start():stop].count("\n"))
        start = stop
    chunks.append(text[start:])
    return "".join(chunks), labels


def _end_pattern(delimiter: str) -> re.Pattern:
    return re.compile(r"(?<!\\)(?:\\\\)*(" + re.escape(delimiter) + ")")


def _math(text: str, token: str, end: int) -> tuple[str, int, bool] | None:
    if token in ("$", "$$", r"\(", r"\["):
        closer = {r"\(": r"\)", r"\[": r"\]"}.get(token, token)
        stop = _end_pattern(closer).search(text, end)
        if stop:
            return text[end:stop.start(1)], stop.end(), token in ("$$", r"\[")
    return None


def _table(body: str, for_checks: bool) -> str:
    # Split only at top-level alignment tokens. Groups and math keep their own separators.
    rows: list[list[str]] = []
    cells: list[str] = []
    start = pos = 0
    while (m := _TOKEN.search(body, pos)) is not None:
        token = m[0]
        pos = m.end()
        math = _math(body, token, pos)
        if math:
            pos = math[1]
        elif token == "{" and (group := _group(body, m.start(), "{")):
            pos = group[1]
        elif token in ("&", r"\\", r"\tabularnewline", r"\cr"):
            cells.append(_render(body[start:m.start()], False))
            if token != "&":
                rows.append(cells)
                cells = []
                pos = _skip_options(body, pos + (body[pos:pos + 1] == "*"))
            start = pos
    tail = _render(body[start:], False)
    if cells or tail.strip():
        rows.append([*cells, tail])
    lines = [" | ".join(" ".join(cell.split()) for cell in row) for row in rows]
    if for_checks:
        lines = [f"| {line} |" for line in lines]
    return "\n\n" + "\n".join(lines) + "\n\n"


def _render(text: str, for_checks: bool) -> str:
    out: list[str] = []
    lists: list[str] = []
    pos = 0
    while (m := _TOKEN.search(text, pos)) is not None:
        out.append(text[pos:m.start()].replace("~", " "))
        token, command = m[0], m[1]
        pos = m.end()
        math = _math(text, token, pos)
        if command in ("begin", "end") and (env := _ENV.match(text, pos)):
            pos = env.end()
            name = env[1].rstrip("*")
            if name in ("enumerate", "itemize", "description"):
                if command == "begin":
                    lists.append(name)
                elif lists:
                    lists.pop()
            if command == "begin":
                pos = _skip_options(text, pos)
                stop = (_end_pattern(r"\end{" + env[1] + "}").search(text, pos)
                        if name in _DISPLAY | _TABLE | _VERBATIM else None)
                if stop and name in _DISPLAY:
                    start = _skip_args(text, pos, int(name in ("alignat", "alignedat")))
                    math = (text[start:stop.start(1)], stop.end(), True)
                elif stop and name in _TABLE:
                    start = _skip_args(text, pos, 2 if name in ("tabularx", "tabulary") else 1)
                    start = _skip_options(text, start)
                    out.append(_table(text[start:stop.start(1)], for_checks))
                    pos = stop.end()
                elif stop:
                    start = _skip_args(text, pos, int(name == "minted"))
                    body = text[start:stop.start(1)].strip("\r\n")
                    fence = "```\n" if for_checks else ""
                    out.append("\n\n" + fence + body + "\n" + fence + "\n")
                    pos = stop.end()
        elif command in _LITERALS:
            out.append(_LITERALS[command])
        elif command == "item":
            marker = "1. " if for_checks and lists and lists[-1] == "enumerate" else "- " if for_checks else ""
            out.append("\n" + marker)
            if (label := _group(text, pos, "[")) is not None:
                out.append(_render(label[0], for_checks) + " ")
                pos = label[1]
        elif command and command.rstrip("*") in _LAYOUT_ARGS:
            pos = _skip_args(text, _skip_options(text, pos), _LAYOUT_ARGS[command.rstrip("*")])
        elif command in ("par", "\\", "draftseparator"):
            out.append("\n\n")
        elif command is not None:
            name = command.rstrip("*")
            pos = _skip_args(text, _skip_options(text, pos), _SKIP_LEADING_ARGS.get(name, 0))
            if name in _HEADINGS or name == "caption":
                arg = _group(text, pos, "{")
                if arg:
                    prefix = (_HEADINGS.get(name, "> ") if for_checks else "")
                    out.append("\n\n" + prefix + _render(arg[0], for_checks) + "\n\n")
                    pos = arg[1]
        elif token == "&":
            out.append(token)
        elif token == "{" and (group := _group(text, m.start(), "{")):
            out.append(_render(group[0], for_checks))
            pos = group[1]
        elif token.startswith("$") and not math:
            out.append(token)
        if math:
            body, pos, display = math
            if display and for_checks:
                out.append("\n\n$$\n" + body.strip() + "\n$$\n\n")
            elif display:
                out.append("\n\n$" + body.strip() + "$\n\n")
            else:
                out.append("$" + body + "$")
    out.append(text[pos:].replace("~", " "))
    return "".join(out)


def latex_to_text(source: str, *, for_checks: bool = False) -> str:
    """Convert a section to text. Add structure markers for the existing linters on request."""
    source = source.replace("\r\n", "\n").replace("\r", "\n")
    text, _ = _without_references(source)
    return _render(text, for_checks).strip()


_NUM_VAL_RE = re.compile(r"^([+\-]?(?:\d+(?:,\d{3})*(?:\.\d+)?|\.\d+)(?:[eE][+\-]?\d+)?)(%?)$")
_TEXT_NUM_RE = re.compile(
    r"(?<![A-Za-z0-9_.])([+\-]?(?:\d+(?:,\d{3})*(?:\.\d+)?|\.\d+)(?:[eE][+\-]?\d+)?)(%?)(?![0-9]|\.\d|[eE][+\-]?\d)"
)


def extract_numeric_tokens(text: str) -> list[tuple[object, bool]]:
    """Extract complete signed Decimal numeric tokens + percent flags from prose/LaTeX (SSOT)."""
    from decimal import Decimal, InvalidOperation

    norm = (text or "").replace(r"\%", "%").replace("\u2212", "-")
    norm = re.sub(r"(?<=\d)\s*(?:--+|[\u2013\u2014])\s*(?=\d)", " ", norm)
    out: list[tuple[object, bool]] = []
    for m in _TEXT_NUM_RE.finditer(norm):
        raw_num, pct = m.group(1).replace(",", ""), bool(m.group(2))
        try:
            out.append((Decimal(raw_num), pct))
        except InvalidOperation:
            continue
    return out


def match_numeric_token_in_text(token: str, text: str) -> bool:
    """Match a numeric token by exact Decimal value and sign (rejecting -2.5 vs 2.5, 41.9 vs 41, 0.75 vs 0, 2.5e-4 vs 2.5)."""
    from decimal import Decimal, InvalidOperation

    norm_tok = (token or "").strip().replace(r"\%", "%").replace("\u2212", "-")
    if not norm_tok:
        return False
    m = _NUM_VAL_RE.fullmatch(norm_tok)
    if not m:
        norm_text = (text or "").replace(r"\%", "%").replace("\u2212", "-")
        return norm_tok in norm_text
    try:
        target_dec = Decimal(m.group(1).replace(",", ""))
    except InvalidOperation:
        return False
    target_pct = bool(m.group(2))
    for cand_dec, cand_pct in extract_numeric_tokens(text):
        if target_pct != cand_pct:
            continue
        if cand_dec == target_dec:
            return True
    return False


EXCLUDED_TEX_DIRS = frozenset({".gate_cache", ".gate_backup", "reviews", "review_out", "archive", ".git"})
STANDARD_TEX_PATTERNS = ("*.tex", "sections*/*.tex", "latex/*.tex", "latex/sections*/*.tex")
_ZH_INPUT_RE = re.compile(r"\\(?:input|include)\s*\{[^}]*(?:sections_zh/|_zh(?:\.tex)?\b)", re.I)
_EN_INPUT_RE = re.compile(r"\\(?:input|include)\s*\{[^}]*(?:sections_en/|_en(?:\.tex)?\b)", re.I)
_CTEX_CLASS_RE = re.compile(r"\\documentclass(?:\[[^\]]*\])?\{[^}]*ctex[^}]*\}", re.I)
_CJK_PKG_RE = re.compile(r"\\usepackage(?:\[[^\]]*\])?\{(?:xeCJK|ctex|CJKutf8)\}", re.I)
_MACRO_CMD_RE = re.compile(
    r"\\(?:(?:new|renew|provide)command|DeclareRobustCommand|(?:new|renew)environment|DeclareMathOperator|"
    r"(?:New|Renew|Provide|Declare)(?:Expandable)?Document(?:Command|Environment)|def|edef|gdef|xdef)\b\*?"
)
_DECL_LINE_RE = re.compile(r"^\s*\\(?:let|documentclass|usepackage|definecolor|hypersetup|geometry|graphicspath|bibliography|bibliographystyle|pagestyle|thispagestyle|set\w+font|input|include|makeatletter|makeatother)\b.*$", re.M)
_BODY_MARK_RE = re.compile(r"\\(?:begin\{abstract\}|(?:sub)*section\*?|chapter\*?|paragraph\*?)\b")


def _strip_macro_defs(tex: str, *, parameterized_only: bool = False) -> str:
    """Remove balanced-brace macro/environment definitions so macro bodies never masquerade as prose."""
    out, pos, n = [], 0, len(tex)
    for m in _MACRO_CMD_RE.finditer(tex):
        if m.start() < pos or (m.start() - len(tex[: m.start()].rstrip("\\"))) % 2 == 1:
            continue
        out.append(tex[pos : m.start()])
        cmd, p = m.group(0)[1:].rstrip("*"), m.end()
        if cmd in ("def", "edef", "gdef", "xdef"):
            while p < n and tex[p] != "{":
                p += 2 if tex[p] == "\\" else 1
            grp = _group(tex, p, "{")
            pos = grp[1] if grp else m.end()
        else:
            if (g := _group(tex, p, "{")) is not None: p = g[1]
            elif cm := re.match(r"\s*\\(?:[A-Za-z@]+|.)", tex[p:]): p += cm.end()
            n_args = 3 if cmd.endswith("DocumentEnvironment") else (2 if (cmd.endswith("DocumentCommand") or cmd.endswith("environment")) else 1)
            pos = _skip_args(tex, _skip_options(tex, p), n_args)
        span = tex[m.start() : pos]
        out.append(span if (parameterized_only and not re.search(r"#\d", span)) else ("\n" * span.count("\n")))
    out.append(tex[pos:])
    return "".join(out)


def is_zh_tex(rel_path: Path) -> bool:
    return rel_path.name.lower().endswith("_zh.tex") or any(p.lower() == "sections_zh" for p in rel_path.parts)


def classify_tex_role(rel_path: Path, raw_text: str) -> str:
    """Classify a .tex file as 'zh', 'en', or 'neutral' (shared macros/preamble/wrapper)."""
    if is_zh_tex(rel_path): return "zh"
    if rel_path.name.lower().endswith("_en.tex") or any(p.lower() == "sections_en" for p in rel_path.parts): return "en"
    clean = _strip_macro_defs(strip_tex_comments(raw_text))
    has_zh_in, has_en_in = bool(_ZH_INPUT_RE.search(clean)), bool(_EN_INPUT_RE.search(clean))
    body = clean.split("\\begin{document}", 1)[1] if "\\begin{document}" in clean else clean
    body_clean = _DECL_LINE_RE.sub(" ", body.split("\\end{document}", 1)[0] if "\\end{document}" in body else body)
    plain = latex_to_text(body_clean)
    zh_n, en_n = len(re.findall(r"[\u4e00-\u9fff]", plain)), len(re.findall(r"\b[A-Za-z]{3,}\b", plain))
    if (zh_n >= 6 and zh_n >= en_n) or (zh_n >= 2 and zh_n > en_n and _BODY_MARK_RE.search(body_clean)): return "zh"
    if en_n >= 3: return "en"
    if has_zh_in and not has_en_in: return "zh"
    if has_en_in and not has_zh_in: return "en"
    if _BODY_MARK_RE.search(body_clean) and zh_n == 0: return "en"
    if _CTEX_CLASS_RE.search(clean) or (_CJK_PKG_RE.search(clean) and zh_n > 0 and zh_n >= en_n): return "zh"
    return "neutral"

def discover_tex_candidates(paper_dir: Path, patterns: Sequence[str]) -> list[tuple[Path, Path, str, str]]:
    """Glob `patterns` under `paper_dir`, excluding backup/cache/archive dirs, returning (rel, abs, raw, role)."""
    seen, out = set(), []
    for pat in patterns:
        for p in sorted(paper_dir.glob(pat)):
            rp = p.resolve()
            if not p.is_file() or rp in seen or (EXCLUDED_TEX_DIRS & set(p.relative_to(paper_dir).parts[:-1])): continue
            seen.add(rp); rel, raw = p.relative_to(paper_dir), p.read_text(encoding="utf-8-sig", errors="replace")
            out.append((rel, p, raw, classify_tex_role(rel, raw)))
    return out

def _is_doc_root(raw: str) -> bool:
    t = strip_tex_comments(raw)
    return "\\begin{document}" in t and not ("\\begin{tikzpicture}" in t and "\\section" not in t and "\\begin{abstract}" not in t)

def _root_rank(rel: Path | str) -> tuple[int, int, str]:
    p, st = Path(rel), Path(rel).stem.lower()
    return (len(p.parts) - 1, 0 if st in ("main", "paper", "manuscript") else (1 if st.startswith(("main", "paper", "manuscript")) else 2), p.as_posix().lower())

def default_main_tex(paper_dir: Path) -> str:
    """Select consistent default root .tex (exact main/paper/manuscript ahead of main_*)."""
    texs = [(p.name, raw := p.read_text(encoding="utf-8-sig", errors="replace"), classify_tex_role(Path(p.name), raw)) for p in sorted(paper_dir.glob("*.tex")) if p.is_file()]
    docs = [(n, role) for n, raw, role in texs if _is_doc_root(raw)]
    pool = [n for n, role in docs if role != "zh" and not n.lower().endswith("-zh.tex")] or [n for n, _ in docs] or [n for n, _, role in texs if role != "zh" and not n.lower().endswith("-zh.tex")] or [n for n, _, _ in texs]
    return min(pool, key=_root_rank) if pool else "main.tex"

def select_active_tex_files(paper_dir: Path, *, patterns: Sequence[str] | None = None, main_tex: str = "") -> list[tuple[Path, Path, str]]:
    """Select active single-language .tex files in document order (excluding inactive ZH & sibling roots)."""
    cands = discover_tex_candidates(paper_dir, patterns or ("*.tex", "sections*/*.tex"))
    if (main_tex or "").lower().endswith("_zh.tex"): picked = [(r, p, t) for r, p, t, role in cands if role in ("zh", "neutral")] or [(r, p, t) for r, p, t, _ in cands]
    elif any(role == "en" for _, _, _, role in cands): picked = [(r, p, t) for r, p, t, role in cands if role in ("en", "neutral")]
    else: picked = [(r, p, t) for r, p, t, _ in cands]
    root_res, m_raw = paper_dir.resolve(), (main_tex or "").strip()
    m_norm = Path(m_raw).as_posix().lstrip("./").lower() if m_raw else ""
    m_item = next((it for it in picked if it[0].as_posix().lower() == m_norm), None) if m_norm else None
    if m_item is None and m_norm and (mp := paper_dir / m_raw).is_file() and mp.suffix.lower() == ".tex" and mp.resolve().is_relative_to(root_res):
        if not (EXCLUDED_TEX_DIRS & set((rel_m := mp.resolve().relative_to(root_res)).parts[:-1])):
            m_item = (rel_m, mp, mp.read_text(encoding="utf-8-sig", errors="replace")); picked = [m_item, *picked]
    if m_item is None and m_norm and "/" not in m_norm: m_item = next((it for it in picked if it[0].name.lower() == m_norm), None)
    if m_item is None and not m_norm and (doc_roots := [it for it in picked if _is_doc_root(it[2])]): m_item = min(doc_roots, key=lambda it: _root_rank(it[0]))
    if m_item is None: return picked
    has_doc, m_par = "\\begin{document}" in strip_tex_comments(m_item[2]), m_item[0].parent
    if has_doc: picked = [it for it in picked if it[0] == m_item[0] or ("\\begin{document}" not in strip_tex_comments(it[2]) and (m_par == Path(".") or it[0].is_relative_to(m_par)))]
    by_key, order, seen = {it[0].as_posix().removesuffix(".tex").lower(): it for it in picked}, [], set()
    def _dfs(it: tuple[Path, Path, str]) -> None:
        seen.add(it[0]); order.append(it); bases = list(dict.fromkeys((m_item[1].parent, it[1].parent, paper_dir)))
        for ref in re.findall(r"\\(?:input|include)\s*\{([^}]+)\}", _strip_macro_defs(strip_tex_comments(it[2]))):
            if not (rs := ref.strip()): continue
            cand = next((c for b in bases for c in (b / rs, b / f"{rs}.tex") if c.is_file() and c.suffix.lower() == ".tex" and c.resolve().is_relative_to(root_res)), None)
            if cand is None or (EXCLUDED_TEX_DIRS & set((rel_c := cand.resolve().relative_to(root_res)).parts[:-1])): continue
            ck = rel_c.as_posix().removesuffix(".tex").lower()
            nxt = by_key.get(ck) or (rel_c, cand, cand.read_text(encoding="utf-8-sig", errors="replace")); by_key[ck] = nxt
            if nxt[0] not in seen: _dfs(nxt)
    _dfs(m_item)
    return (order if len(order) >= 2 else picked) if has_doc else (picked + [it for it in order if it[0] not in {x[0] for x in picked}])
