"""Cross-skill LaTeX text extraction, comment/env stripping, macro masking, and input expansion SSOT."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import re
from typing import Any, Sequence

_TOKEN = re.compile(r"\\([A-Za-z@]+\*?|[\s\S])|\$\$?|[{}&]")
TEX_COMMENT_RE = re.compile(r"(?<!\\)(?:\\\\)*(?P<cmt>%[^\n]*)")
_URL_CMD_RE = re.compile(
    r"\\(?:url|path)\{(?:[^{}]|\{[^{}]*\})*\}|\\href\{(?:[^{}]|\{[^{}]*\})*\}"
)
_CITE_CMD_RE = re.compile(
    r"\\(?:(?:[Pp]aren|[Tt]ext|[Aa]uto|[Ff]oot|[Ss]mart|[Ss]uper|[Ff]ull|[Nn]o)?[Cc]ite[a-zA-Z]*\*?)"
    r"(?:\s*\[[^\]]*\])*\s*\{([^{}]+)\}"
)
_MULTICITE_CMD_RE = re.compile(
    r"\\(?:(?:[Pp]aren|[Tt]ext|[Aa]uto|[Ff]oot|[Ss]mart|[Ss]uper|[Ff]ull)?[Cc]ites\*?)"
    r"((?:\s*(?:\([^)]*\))*(?:\[[^\]]*\])*\s*\{[^{}]+\})+)"
)
_INLINE_PAREN_MATH_RE = re.compile(r"(?<!\\)((?:\\\\)*)\\\([\s\S]*?(?<!\\)(?:\\\\)*\\\)")
_DISPLAY_BRACKET_MATH_RE = re.compile(r"(?<!\\)((?:\\\\)*)\\\[[\s\S]*?(?<!\\)(?:\\\\)*\\\]")
_DISPLAY_DOLLAR_MATH_RE = re.compile(r"(?<!\\)((?:\\\\)*)\$\$[\s\S]*?(?<!\\)(?:\\\\)*\$\$")
_INLINE_DOLLAR_MATH_RE = re.compile(
    r"(?<!\\)((?:\\\\)*)\$(?!\$)(?:\\[\s\S]|[^$\n]|\n(?!\s*\n))+?(?<!\\)(?:\\\\)*\$"
)
_COMMENT_ENV_PAT = r"\\begin\{comment\}[\s\S]*?\\end\{comment\}"
_VERB_BLK_PAT = r"\\begin\{(verbatim\*?|Verbatim|lstlisting\*?|minted\*?|alltt)\}[\s\S]*?\\end\{\1\}"
_VERB_INL_PAT = r"\\verb\*?(?P<vd>[^\sA-Za-z\r\n])[^\r\n]*?(?P=vd)"
_COMMENT_AND_VERB_RE = re.compile(f"{_VERB_BLK_PAT}|{_VERB_INL_PAT}|{_COMMENT_ENV_PAT}")
_COMMENT_ENV_ONLY_RE = re.compile(_COMMENT_ENV_PAT)
_VERB_ONLY_RE = re.compile(f"{_VERB_BLK_PAT}|{_VERB_INL_PAT}")
_VERB_BLK_RE = re.compile(_VERB_BLK_PAT)
_CAPTION_START_RE = re.compile(r"\\caption\*?(?:\[[^\]]*\])?\s*\{")
_TEX_INPUT_RE = re.compile(r"\\(?:input|include)(?![A-Za-z@])\s*\{([^}]+)\}")

_SOURCE_TOKEN = re.compile(
    r"\\begin\{(?P<literal>verbatim\*?|Verbatim|lstlisting|minted)\}.*?\\end\{(?P=literal)\}|(?P<comment>%[^\r\n]*)|\\(?P<command>[A-Za-z@]+\*?|[\s\S])",
    re.S,
)
_REFERENCE = re.compile(r"label|(?:[a-zA-Z]*cite[a-zA-Z]*|ref|pageref|eqref|autoref|cref|Cref|nameref|vref|subref|refstepcounter|nocite)\*?")
_ENV = re.compile(r"\{([A-Za-z]+\*?)\}")
_DISPLAY = {"equation", "align", "alignat", "flalign", "gather", "multline", "displaymath", "eqnarray", "split", "aligned", "alignedat", "gathered"}
_TABLE = {"tabular", "tabular*", "tabularx", "tabulary", "longtable", "array"}
_VERBATIM = {"verbatim", "Verbatim", "lstlisting", "minted"}
_HEADINGS = {"chapter": "# ", "section": "## ", "subsection": "### ", "subsubsection": "#### ", "paragraph": "##### "}
_LAYOUT_ARGS = {
    "includegraphics": 1, "input": 1, "include": 1, "bibliography": 1, "bibliographystyle": 1,
    "hspace": 1, "vspace": 1, "rule": 2, "setlength": 2, "addtolength": 2, "cline": 1, "cmidrule": 1, "specialrule": 3, "draftlabel": 1,
}
_SKIP_LEADING_ARGS = {"href": 1, "hypertarget": 1, "textcolor": 1, "colorbox": 1, "raisebox": 1, "multicolumn": 2, "multirow": 2, "drafttable": 1}
_LITERALS = {
    "%": "%", "&": "&", "#": "#", "_": "_", "{": "{", "}": "}", "$": "$", "textasciitilde": "~", "textbackslash": "\\", "textbar": "|",
    ",": " ", ";": " ", ":": " ", " ": " ", "enspace": " ", "quad": " ", "qquad": " ",
}
_NUM_VAL_RE = re.compile(r"^([+\-]?(?:\d+(?:,\d{3})*(?:\.\d+)?|\.\d+)(?:[eE][+\-]?\d+)?)(%?)$")
_TEXT_NUM_RE = re.compile(
    r"(?<![A-Za-z0-9_.])([+\-]?(?:\d+(?:,\d{3})*(?:\.\d+)?|\.\d+)(?:[eE][+\-]?\d+)?)"
    r"(%?)(?![0-9]|\.\d|[eE][+\-]?\d)"
)
EXCLUDED_TEX_DIRS = frozenset(
    {".gate_cache", ".gate_backup", "reviews", "review_out", "archive", ".git"}
)
STANDARD_TEX_PATTERNS = ("*.tex", "sections*/*.tex", "latex/*.tex", "latex/sections*/*.tex")
_ZH_INPUT_RE = re.compile(r"\\(?:input|include)\s*\{[^}]*(?:sections_zh/|_zh(?:\.tex)?\b)", re.I)
_EN_INPUT_RE = re.compile(r"\\(?:input|include)\s*\{[^}]*(?:sections_en/|_en(?:\.tex)?\b)", re.I)
_CTEX_CLASS_RE = re.compile(r"\\documentclass(?:\[[^\]]*\])?\{[^}]*ctex[^}]*\}", re.I)
_CJK_PKG_RE = re.compile(r"\\usepackage(?:\[[^\]]*\])?\{(?:xeCJK|ctex|CJKutf8)\}", re.I)
_MACRO_CMD_RE = re.compile(
    r"\\(?:(?:new|renew|provide)command|DeclareRobustCommand|(?:new|renew)environment|"
    r"DeclareMathOperator|(?:New|Renew|Provide|Declare)(?:Expandable)?Document(?:Command|Environment)|"
    r"def|edef|gdef|xdef)\b\*?"
)
_DECL_LINE_RE = re.compile(
    r"^\s*\\(?:let|documentclass|usepackage|definecolor|hypersetup|geometry|graphicspath|"
    r"bibliography|bibliographystyle|pagestyle|thispagestyle|set\w+font|input|include|"
    r"makeatletter|makeatother)\b.*$",
    re.M,
)
_BODY_MARK_RE = re.compile(r"\\(?:begin\{abstract\}|(?:sub)*section\*?|chapter\*?|paragraph\*?)\b")


def _mask_url_percents(text: str) -> tuple[str, list[tuple[int, int]]]:
    spans = [(m.start(), m.end()) for m in _URL_CMD_RE.finditer(text)]
    if not spans:
        return text, spans
    buf = list(text)
    for a, b in spans:
        for i in range(a, b):
            if buf[i] == "%":
                buf[i] = "\x00"
    return "".join(buf), spans


def strip_tex_comments(text: str) -> str:
    """Strip unescaped LaTeX `%` comments while preserving `\\\\`, `\\%`, URL `%`, and line count."""
    masked, spans = _mask_url_percents(text)
    out = TEX_COMMENT_RE.sub(lambda m: m.group(0)[: m.start("cmt") - m.start()], masked)
    return out.replace("\x00", "%") if spans else out


def mask_tex_comments(text: str, fill: str = " ") -> str:
    """Replace unescaped LaTeX `%` comments with `fill` characters, preserving offsets and URL `%`."""
    masked, spans = _mask_url_percents(text)
    out = TEX_COMMENT_RE.sub(
        lambda m: m.group(0)[: m.start("cmt") - m.start()] + fill * len(m.group("cmt")),
        masked,
    )
    return out.replace("\x00", "%") if spans else out


def strip_comment_and_verbatim_envs(
    text: str, *, include_comment: bool = True, include_verbatim: bool = True, preserve_newlines: bool = True
) -> str:
    """Remove `\\begin{comment}` and/or verbatim environments, optionally preserving line numbers."""
    if not text or (not include_comment and not include_verbatim):
        return text
    rx = _COMMENT_AND_VERB_RE if (include_comment and include_verbatim) else (_COMMENT_ENV_ONLY_RE if include_comment else _VERB_ONLY_RE)
    return rx.sub(lambda m: ("\n" * m.group(0).count("\n")) if preserve_newlines else " ", text)


def cite_keys(text: str) -> list[str]:
    """Extract all natbib & biblatex citation keys in document order (including multiline & multicite)."""
    clean = strip_tex_comments(text)
    events: list[tuple[int, list[str]]] = []
    covered: list[tuple[int, int]] = []
    for mm in _MULTICITE_CMD_RE.finditer(clean):
        covered.append((mm.start(), mm.end()))
        keys = [
            k.strip()
            for grp in re.findall(r"\{([^{}]+)\}", mm.group(1))
            for k in grp.split(",")
            if k.strip()
        ]
        events.append((mm.start(), keys))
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
    """Mask inline and display math spans while preserving escaped `\\$` and preceding `\\\\`."""
    def _sub(m: re.Match[str]) -> str:
        return m.group(1) + repl

    out = _DISPLAY_DOLLAR_MATH_RE.sub(_sub, text)
    out = _DISPLAY_BRACKET_MATH_RE.sub(_sub, out)
    out = _INLINE_PAREN_MATH_RE.sub(_sub, out)
    return _INLINE_DOLLAR_MATH_RE.sub(_sub, out)


def _group(text: str, pos: int, opener: str) -> tuple[str, int] | None:
    while pos < len(text) and text[pos].isspace():
        pos += 1
    if pos >= len(text) or text[pos] != opener:
        return None
    closer = {"{": "}", "[": "]", "(": ")"}[opener]
    stack = [closer]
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
        elif c == "{" or (c == "[" and stack[-1] == "]") or (c == "(" and stack[-1] == ")"):
            stack.append({"{": "}", "[": "]", "(": ")"}[c])
        pos += 1
    return None


def brace_span(text: str, pos: int) -> tuple[int, int, int] | None:
    """Find balanced `{...}` starting at/after `pos`; return `(inner_start, inner_end, after_close)`."""
    while pos < len(text) and text[pos].isspace():
        pos += 1
    grp = _group(text, pos, "{")
    if grp is None:
        return None
    return (pos + 1, grp[1] - 1, grp[1])


def skip_balanced_group(
    text: str, pos: int, opener: str = "{", closer: str = "}", *, skip_ws: bool = True
) -> int | None:
    """Advance past balanced `opener...closer`; return end offset or None if absent/unclosed."""
    if skip_ws:
        while pos < len(text) and text[pos].isspace():
            pos += 1
    if pos >= len(text) or text[pos] != opener:
        return None
    depth, i = 1, pos + 1
    while i < len(text) and depth > 0:
        if text[i] == "\\" and i + 1 < len(text):
            i += 2
            continue
        if text[i] == opener:
            depth += 1
        elif text[i] == closer:
            depth -= 1
        i += 1
    return i if depth == 0 else None


def extract_captions(tex: str) -> list[tuple[int, int, str, bool]]:
    """Extract all `\\caption` spans as `(start_pos, end_pos, body, is_unclosed)`."""
    out: list[tuple[int, int, str, bool]] = []
    for m in _CAPTION_START_RE.finditer(tex or ""):
        open_pos = m.end() - 1
        end = skip_balanced_group(tex, open_pos, "{", "}", skip_ws=False)
        if end is None:
            out.append((m.start(), len(tex), tex[m.end() :], True))
        else:
            out.append((m.start(), end, tex[m.end() : end - 1], False))
    return out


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
    masked_src, url_spans = _mask_url_percents(source)
    text = _SOURCE_TOKEN.sub(lambda m: "" if m["comment"] is not None else m[0], masked_src)
    if url_spans:
        text = text.replace("\x00", "%")
    labels: set[str] = set()
    chunks: list[str] = []
    start = 0
    for m in _SOURCE_TOKEN.finditer(text):
        command = m["command"]
        if m.start() < start or command is None or not _REFERENCE.fullmatch(command):
            continue
        cmd_base = command.rstrip("*").lower()
        if cmd_base.endswith("cites"):
            pos = m.end()
            while True:
                p2 = pos
                while (pg := _group(text, p2, "(")) is not None:
                    p2 = pg[1]
                p2 = _skip_options(text, p2)
                arg = _group(text, p2, "{")
                if arg is None:
                    break
                pos = arg[1]
            stop = pos
        else:
            arg = _group(text, _skip_options(text, m.end()), "{")
            if command == "label" and arg is not None:
                labels.add(arg[0].strip())
            stop = arg[1] if arg is not None else _skip_options(text, m.end())
        chunks.append(text[start : m.start()])
        chunks.append("\n" * text[m.start() : stop].count("\n"))
        start = stop
    chunks.append(text[start:])
    return "".join(chunks), labels


def _end_pattern(delimiter: str) -> re.Pattern[str]:
    return re.compile(r"(?<!\\)(?:\\\\)*(" + re.escape(delimiter) + ")")


def _math(text: str, token: str, end: int) -> tuple[str, int, bool] | None:
    if token in ("$", "$$", r"\(", r"\["):
        closer = {r"\(": r"\)", r"\[": r"\]"}.get(token, token)
        stop = _end_pattern(closer).search(text, end)
        if stop:
            return text[end : stop.start(1)], stop.end(), token in ("$$", r"\[")
    return None


def _table(body: str, for_checks: bool) -> str:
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
            cells.append(_render(body[start : m.start()], False))
            if token != "&":
                rows.append(cells)
                cells = []
                pos = _skip_options(body, pos + (body[pos : pos + 1] == "*"))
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
        out.append(text[pos : m.start()].replace("~", " "))
        token, command = m[0], m[1]
        pos = m.end()
        math = _math(text, token, pos)
        if command in ("begin", "end") and (env := _ENV.match(text, pos)):
            pos = env.end()
            raw_env = env[1]
            name = raw_env.rstrip("*")
            if name in ("enumerate", "itemize", "description"):
                if command == "begin":
                    lists.append(name)
                elif lists:
                    lists.pop()
            if command == "begin":
                pos = _skip_options(text, pos)
                stop = (
                    _end_pattern(r"\end{" + raw_env + "}").search(text, pos)
                    if name in _DISPLAY | _TABLE | _VERBATIM
                    else None
                )
                if stop and name in _DISPLAY:
                    start = _skip_args(text, pos, int(name in ("alignat", "alignedat")))
                    math = (text[start : stop.start(1)], stop.end(), True)
                elif stop and name in _TABLE:
                    n_tab_args = 2 if (name in ("tabularx", "tabulary") or raw_env == "tabular*") else 1
                    start = _skip_args(text, pos, n_tab_args)
                    start = _skip_options(text, start)
                    out.append(_table(text[start : stop.start(1)], for_checks))
                    pos = stop.end()
                elif stop:
                    start = _skip_args(text, pos, int(name == "minted"))
                    body = text[start : stop.start(1)].strip("\r\n")
                    fence = "```\n" if for_checks else ""
                    out.append("\n\n" + fence + body + "\n" + fence + "\n")
                    pos = stop.end()
        elif command in _LITERALS:
            out.append(_LITERALS[command])
        elif command == "item":
            marker = (
                "1. "
                if for_checks and lists and lists[-1] == "enumerate"
                else ("- " if for_checks else "")
            )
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
                    prefix = _HEADINGS.get(name, "> ") if for_checks else ""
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
    """Convert LaTeX source to readable text, optionally adding structural check markers."""
    source = source.replace("\r\n", "\n").replace("\r", "\n")
    text, _ = _without_references(source)
    return _render(text, for_checks).strip()


def extract_numeric_tokens(text: str) -> list[tuple[Decimal, bool]]:
    """Extract complete signed Decimal numeric tokens + percent flags from prose/LaTeX (SSOT)."""
    norm = (text or "").replace(r"\%", "%").replace("\u2212", "-")
    norm = re.sub(r"(?<=\d)\s*(?:--+|[\u2013\u2014])\s*(?=\d)", " ", norm)
    out: list[tuple[Decimal, bool]] = []
    for m in _TEXT_NUM_RE.finditer(norm):
        raw_num, pct = m.group(1).replace(",", ""), bool(m.group(2))
        try:
            out.append((Decimal(raw_num), pct))
        except InvalidOperation:
            continue
    return out


def match_numeric_token_in_text(token: str, text: str) -> bool:
    """Match a numeric token by exact Decimal value and sign (rejecting -2.5 vs 2.5 or 41.9 vs 41)."""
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
        if target_pct == cand_pct and cand_dec == target_dec:
            return True
    return False


def mask_macro_defs(
    tex: str,
    *,
    parameterized_only: bool = False,
    preserve_newlines: bool = True,
    stash: list[str] | None = None,
    tag: str = "\x00M",
) -> str:
    """Strip or stash balanced-brace macro/environment definitions so their bodies are not parsed as prose."""
    out: list[str] = []
    pos, n = 0, len(tex)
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
            grp = _group(tex, p, "{")
            if grp is not None:
                p = grp[1]
            elif cm := re.match(r"\s*\\(?:[A-Za-z@]+|.)", tex[p:]):
                p += cm.end()
            if cmd.endswith("DocumentEnvironment"):
                n_args = 3
            elif cmd.endswith(("DocumentCommand", "environment")):
                n_args = 2
            else:
                n_args = 1
            pos = _skip_args(tex, _skip_options(tex, p), n_args)
        span = tex[m.start() : pos]
        if stash is not None:
            stash.append(span)
            out.append(f"{tag}{len(stash) - 1}\x00")
        elif parameterized_only and not re.search(r"#\d", span):
            out.append(span)
        elif preserve_newlines:
            out.append("\n" * span.count("\n"))
        else:
            out.append(" ")
    out.append(tex[pos:])
    return "".join(out)


def _strip_macro_defs(tex: str, *, parameterized_only: bool = False) -> str:
    return mask_macro_defs(tex, parameterized_only=parameterized_only, preserve_newlines=True)


def is_zh_tex(rel_path: Path) -> bool:
    return rel_path.name.lower().endswith("_zh.tex") or any(
        p.lower() == "sections_zh" for p in rel_path.parts
    )


def classify_tex_role(rel_path: Path, raw_text: str) -> str:
    """Classify a .tex file as 'zh', 'en', or 'neutral' (shared macros/preamble/wrapper)."""
    if is_zh_tex(rel_path):
        return "zh"
    if rel_path.name.lower().endswith("_en.tex") or any(
        p.lower() == "sections_en" for p in rel_path.parts
    ):
        return "en"
    clean = _strip_macro_defs(strip_tex_comments(raw_text))
    has_zh_in = bool(_ZH_INPUT_RE.search(clean))
    has_en_in = bool(_EN_INPUT_RE.search(clean))
    body = clean.split("\\begin{document}", 1)[1] if "\\begin{document}" in clean else clean
    body_clean = _DECL_LINE_RE.sub(
        " ", body.split("\\end{document}", 1)[0] if "\\end{document}" in body else body
    )
    plain = latex_to_text(body_clean)
    zh_n = len(re.findall(r"[\u4e00-\u9fff]", plain))
    en_n = len(re.findall(r"\b[A-Za-z]{3,}\b", plain))
    if (zh_n >= 6 and zh_n >= en_n) or (zh_n >= 2 and zh_n > en_n and _BODY_MARK_RE.search(body_clean)):
        return "zh"
    if en_n >= 3:
        return "en"
    if has_zh_in and not has_en_in:
        return "zh"
    if has_en_in and not has_zh_in:
        return "en"
    if _BODY_MARK_RE.search(body_clean) and zh_n == 0:
        return "en"
    if _CTEX_CLASS_RE.search(clean) or (_CJK_PKG_RE.search(clean) and zh_n > 0 and zh_n >= en_n):
        return "zh"
    return "neutral"


def discover_tex_candidates(
    paper_dir: Path, patterns: Sequence[str]
) -> list[tuple[Path, Path, str, str]]:
    """Glob `patterns` under `paper_dir`, excluding backup/cache/archive dirs, returning (rel, abs, raw, role)."""
    seen: set[Path] = set()
    out: list[tuple[Path, Path, str, str]] = []
    for pat in patterns:
        for p in sorted(paper_dir.glob(pat)):
            rp = p.resolve()
            if not p.is_file() or rp in seen:
                continue
            rel = p.relative_to(paper_dir)
            if EXCLUDED_TEX_DIRS & set(rel.parts[:-1]):
                continue
            seen.add(rp)
            raw = p.read_text(encoding="utf-8-sig", errors="replace")
            out.append((rel, p, raw, classify_tex_role(rel, raw)))
    return out


def _is_doc_root(raw: str) -> bool:
    t = strip_tex_comments(raw)
    return "\\begin{document}" in t and not (
        "\\begin{tikzpicture}" in t and "\\section" not in t and "\\begin{abstract}" not in t
    )


def _root_rank(rel: Path | str) -> tuple[int, int, str]:
    p, st = Path(rel), Path(rel).stem.lower()
    if st in ("main", "paper", "manuscript"):
        prio = 0
    elif st.startswith(("main", "paper", "manuscript")):
        prio = 1
    else:
        prio = 2
    return (len(p.parts) - 1, prio, p.as_posix().lower())


def read_paper_gate_cfg(paper_dir: Path, config_path: Path | None = None) -> dict[str, Any]:
    """Read `paper_gate.json` safely as a dict (returns `{}` if missing or unreadable)."""
    p = config_path or (paper_dir / "paper_gate.json")
    if not p.is_file():
        return {}
    try:
        loaded = json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def resolve_cfg_main_tex(paper_dir: Path, *, cfg: dict[str, Any] | None = None) -> Path | None:
    """Resolve explicit `main_tex`/`main` from `paper_gate.json` with strict root containment."""
    conf = read_paper_gate_cfg(paper_dir) if cfg is None else cfg
    mt = str(conf.get("main_tex") or conf.get("main") or "").strip() if isinstance(conf, dict) else ""
    if not mt:
        return None
    d_res = paper_dir.resolve()
    try:
        cand = (d_res / mt).resolve(strict=True)
    except OSError:
        return None
    if cand.is_file() and cand.suffix.lower() == ".tex" and cand.is_relative_to(d_res) and not (EXCLUDED_TEX_DIRS & set(cand.relative_to(d_res).parts[:-1])):
        return cand
    return None


def resolve_cfg_pdf(paper_dir: Path, *, cfg: dict[str, Any] | None = None) -> tuple[bool, Path | None]:
    """Resolve optional explicit `pdf` entry from `paper_gate.json` -> `(is_configured, path_or_none)`."""
    conf = read_paper_gate_cfg(paper_dir) if cfg is None else cfg
    pf = str(conf.get("pdf") or "").strip() if isinstance(conf, dict) else ""
    if not pf:
        return False, None
    d_res = paper_dir.resolve()
    try:
        cand = (d_res / pf).resolve(strict=True)
    except OSError:
        return True, None
    return (True, cand) if (cand.is_file() and cand.suffix.lower() == ".pdf" and cand.is_relative_to(d_res)) else (True, None)


def resolve_main_tex(
    paper_dir: Path, *, cfg: dict[str, Any] | None = None, include_latex_subdir: bool = True, require_doc_root: bool = False
) -> Path | None:
    """Resolve the authoritative root `.tex` file inside `paper_dir` (checking `latex/` when enabled)."""
    cfg_m = resolve_cfg_main_tex(paper_dir, cfg=cfg) or (resolve_cfg_main_tex(paper_dir / "latex") if include_latex_subdir and (paper_dir / "latex").is_dir() else None)
    if cfg_m is not None:
        return cfg_m
    cands = sorted(paper_dir.glob("*.tex")) or (sorted((paper_dir / "latex").glob("*.tex")) if include_latex_subdir and (paper_dir / "latex").is_dir() else [])
    docs = [p for p in cands if _is_doc_root(p.read_text(encoding="utf-8-sig", errors="replace"))]
    base_pool = docs if (docs or require_doc_root) else cands
    if not base_pool:
        return None
    pool = [p for p in base_pool if not p.stem.lower().endswith(("_zh", "-zh"))] or base_pool
    return min(pool, key=lambda p: _root_rank(p.name)).resolve()


def default_main_tex(paper_dir: Path) -> str:
    """Select consistent default root .tex filename (exact main/paper/manuscript ahead of main_*)."""
    texs = [
        (p.name, raw := p.read_text(encoding="utf-8-sig", errors="replace"), classify_tex_role(Path(p.name), raw))
        for p in sorted(paper_dir.glob("*.tex"))
        if p.is_file()
    ]
    docs = [(n, role) for n, raw, role in texs if _is_doc_root(raw)]
    pool = (
        [n for n, role in docs if role != "zh" and not n.lower().endswith("-zh.tex")]
        or [n for n, _ in docs]
        or [n for n, _, role in texs if role != "zh" and not n.lower().endswith("-zh.tex")]
        or [n for n, _, _ in texs]
    )
    return min(pool, key=_root_rank) if pool else "main.tex"


def select_active_tex_files(
    paper_dir: Path, *, patterns: Sequence[str] | None = None, main_tex: str = ""
) -> list[tuple[Path, Path, str]]:
    """Select active single-language .tex files in document order (excluding inactive ZH & sibling roots)."""
    cands = discover_tex_candidates(paper_dir, patterns or ("*.tex", "sections*/*.tex"))
    if (main_tex or "").lower().endswith("_zh.tex"):
        picked = [(r, p, t) for r, p, t, role in cands if role in ("zh", "neutral")] or [
            (r, p, t) for r, p, t, _ in cands
        ]
    elif any(role == "en" for _, _, _, role in cands):
        picked = [(r, p, t) for r, p, t, role in cands if role in ("en", "neutral")]
    else:
        picked = [(r, p, t) for r, p, t, _ in cands]

    root_res = paper_dir.resolve()
    m_raw = (main_tex or "").strip()
    m_norm = Path(m_raw).as_posix().lstrip("./").lower() if m_raw else ""
    m_item = next((it for it in picked if it[0].as_posix().lower() == m_norm), None) if m_norm else None
    if m_item is None and m_norm:
        mp = paper_dir / m_raw
        if mp.is_file() and mp.suffix.lower() == ".tex" and mp.resolve().is_relative_to(root_res):
            rel_m = mp.resolve().relative_to(root_res)
            if not (EXCLUDED_TEX_DIRS & set(rel_m.parts[:-1])):
                m_item = (rel_m, mp, mp.read_text(encoding="utf-8-sig", errors="replace"))
                picked = [m_item, *picked]
    if m_item is None and m_norm and "/" not in m_norm:
        m_item = next((it for it in picked if it[0].name.lower() == m_norm), None)
    if m_item is None and not m_norm:
        doc_roots = [it for it in picked if _is_doc_root(it[2])]
        if doc_roots:
            m_item = min(doc_roots, key=lambda it: _root_rank(it[0]))
    if m_item is None:
        return picked

    has_doc = "\\begin{document}" in strip_tex_comments(m_item[2])
    m_par = m_item[0].parent
    if has_doc:
        picked = [
            it
            for it in picked
            if it[0] == m_item[0]
            or (
                "\\begin{document}" not in strip_tex_comments(it[2])
                and (m_par == Path(".") or it[0].is_relative_to(m_par))
            )
        ]

    by_key = {it[0].as_posix().removesuffix(".tex").lower(): it for it in picked}
    order: list[tuple[Path, Path, str]] = []
    seen: set[Path] = set()

    def _dfs(it: tuple[Path, Path, str]) -> None:
        seen.add(it[0])
        order.append(it)
        bases = list(dict.fromkeys((m_item[1].parent, it[1].parent, paper_dir)))
        scan_src = _strip_macro_defs(strip_tex_comments(strip_comment_and_verbatim_envs(it[2])))
        for ref in _TEX_INPUT_RE.findall(scan_src):
            rs = ref.strip()
            if not rs:
                continue
            cand = next(
                (
                    c
                    for b in bases
                    for c in (b / rs, b / f"{rs}.tex")
                    if c.is_file() and c.suffix.lower() == ".tex" and c.resolve().is_relative_to(root_res)
                ),
                None,
            )
            if cand is None:
                continue
            rel_c = cand.resolve().relative_to(root_res)
            if EXCLUDED_TEX_DIRS & set(rel_c.parts[:-1]):
                continue
            ck = rel_c.as_posix().removesuffix(".tex").lower()
            nxt = by_key.get(ck) or (rel_c, cand, cand.read_text(encoding="utf-8-sig", errors="replace"))
            by_key[ck] = nxt
            if nxt[0] not in seen:
                _dfs(nxt)

    _dfs(m_item)
    if has_doc:
        return order if len(order) >= 2 else picked
    return picked + [it for it in order if it[0] not in {x[0] for x in picked}]


def _resolve_child_tex(
    ref: str, bases: Sequence[Path], allowed_roots: Sequence[Path],
    *, exclude_dirs: frozenset[str] = EXCLUDED_TEX_DIRS, exclude_zh: bool = False,
) -> Path | None:
    rs = ref.strip()
    if not rs or "\\" in rs or "#" in rs:
        return None
    if exclude_zh and ("sections_zh" in rs.replace("\\", "/") or rs.lower().endswith(("_zh", "_zh.tex"))):
        return None
    for bdir in bases:
        for cand in (bdir / rs, bdir / f"{rs}.tex"):
            try:
                rc = cand.resolve(strict=True)
            except OSError:
                continue
            if not rc.is_file() or rc.suffix.lower() != ".tex":
                continue
            for root in allowed_roots:
                if rc.is_relative_to(root) and not (exclude_dirs & set(rc.relative_to(root).parts[:-1])):
                    return rc
    return None


def expand_tex_inputs(
    text_or_path: str | Path,
    *,
    base_dirs: Sequence[Path] | None = None,
    root_dir: Path | None = None,
    seen: set[Path] | None = None,
    loaded: set[Path] | None = None,
    strip_comments: bool = True,
    mask_macros: bool = True,
    strip_comment_envs: bool = True,
    preserve_verbatim: bool = True,
    exclude_dirs: frozenset[str] = EXCLUDED_TEX_DIRS,
    exclude_zh: bool = False,
    max_depth: int = 32,
    collapse_blank_lines: bool = False,
    preserve_newlines: bool = True,
) -> str:
    """Expand `\\input`/`\\include` recursively with comment/verbatim/macro safety and `visited.discard`."""
    visited = seen if seen is not None else set()

    def _expand_str(text: str, cur_dir: Path | None, roots: list[Path], allowed: list[Path], top: bool) -> str:
        st_v: list[str] = []
        work = (
            _VERB_BLK_RE.sub(lambda m: (st_v.append(m.group(0)) or f"\x00V{len(st_v) - 1}\x00"), text)
            if preserve_verbatim
            else text
        )
        if strip_comment_envs:
            work = strip_comment_and_verbatim_envs(
                work, include_comment=True, include_verbatim=False, preserve_newlines=preserve_newlines
            )
        if strip_comments:
            work = strip_tex_comments(work)
        st_m: list[str] = []
        if mask_macros:
            work = mask_macro_defs(work, stash=st_m, tag="\x00M")
        search_bases = list(dict.fromkeys([*([cur_dir] if cur_dir else []), *roots]))

        def _repl(m: re.Match[str]) -> str:
            ref = m.group(1).strip()
            if not ref:
                return m.group(0)
            if len(visited) > max_depth:
                return ""
            child = _resolve_child_tex(ref, search_bases, allowed, exclude_dirs=exclude_dirs, exclude_zh=exclude_zh)
            if child is None:
                return m.group(0)
            if child in visited:
                return ""
            visited.add(child)
            if loaded is not None:
                loaded.add(child)
            try:
                child_raw = child.read_text(encoding="utf-8-sig", errors="replace")
                return "\n" + _expand_str(child_raw, child.parent, roots, allowed, False) + "\n"
            finally:
                visited.discard(child)

        out = _TEX_INPUT_RE.sub(_repl, work)
        if st_m:
            out = re.sub(r"\x00M(\d+)\x00", lambda mm: st_m[int(mm.group(1))], out)
        if st_v:
            out = re.sub(r"\x00V(\d+)\x00", lambda mv: st_v[int(mv.group(1))], out)
        if top and collapse_blank_lines:
            return re.sub(r"\n{3,}", "\n\n", out).strip() + "\n"
        return out

    if isinstance(text_or_path, Path):
        try:
            rp = text_or_path.resolve(strict=True)
        except OSError:
            return ""
        if rp in visited or not rp.is_file():
            return ""
        roots = [d.resolve() for d in (base_dirs or ([root_dir] if root_dir else [rp.parent]))]
        allowed = [root_dir.resolve()] if root_dir is not None else roots
        visited.add(rp)
        if loaded is not None:
            loaded.add(rp)
        try:
            return _expand_str(rp.read_text(encoding="utf-8-sig", errors="replace"), rp.parent, roots, allowed, True)
        finally:
            visited.discard(rp)

    roots = [d.resolve() for d in (base_dirs or ([root_dir] if root_dir else []))]
    allowed = [root_dir.resolve()] if root_dir is not None else roots
    return _expand_str(text_or_path, roots[0] if roots else None, roots, allowed, True)


def collect_tex_input_files(
    tex_files: Sequence[Path],
    *,
    root: Path | None = None,
    main_dir: Path | None = None,
    exclude_dirs: frozenset[str] = EXCLUDED_TEX_DIRS,
    missing_out: list[tuple[str, str]] | None = None,
) -> list[Path]:
    """Walk `\\input`/`\\include` graph in document order and return resolved unique `.tex` paths."""
    ordered: list[Path] = []
    seen: set[Path] = set()
    seen_miss: set[tuple[str, str]] = set()
    root_res = root.resolve() if root is not None else None
    input_rx = re.compile(
        r"\\(?:input|include)(?![A-Za-z@])\s*\{([^}]+)\}|\\input(?![A-Za-z@])[ \t]+([^\s%\\{}]+)"
    )

    def _visit(fp: Path, bound: Path, eff_main: Path) -> None:
        try:
            rp = fp.resolve(strict=True)
        except OSError:
            return
        if rp in seen or not rp.is_file() or rp.suffix.lower() != ".tex" or not rp.is_relative_to(bound):
            return
        if exclude_dirs & set(rp.relative_to(bound).parts[:-1]):
            return
        seen.add(rp)
        ordered.append(rp)
        raw = rp.read_text(encoding="utf-8-sig", errors="replace")
        scan = mask_macro_defs(strip_tex_comments(strip_comment_and_verbatim_envs(raw)))
        bases = list(dict.fromkeys([eff_main, rp.parent, bound]))
        rel_s = rp.relative_to(bound).as_posix()
        for m in input_rx.finditer(scan):
            ref = (m.group(1) if m.group(1) is not None else (m.group(2) or "")).strip()
            if not ref:
                continue
            child = _resolve_child_tex(ref, bases, [bound], exclude_dirs=exclude_dirs)
            if child is not None:
                _visit(child, bound, eff_main)
            elif missing_out is not None and "\\" not in ref and "#" not in ref and (rel_s, ref) not in seen_miss:
                if Path(ref).suffix.lower() not in ("", ".tex") and any(
                    (b / ref).is_file() and (b / ref).resolve().is_relative_to(bound) for b in bases
                ):
                    continue
                seen_miss.add((rel_s, ref))
                missing_out.append((rel_s, ref))

    for p in tex_files:
        try:
            rp = p.resolve(strict=True)
        except OSError:
            continue
        bound = root_res if root_res is not None else rp.parent
        eff_main = main_dir.resolve() if main_dir is not None else rp.parent
        _visit(rp, bound, eff_main)
    return ordered
