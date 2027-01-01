"""Single-source LaTeX & Markdown parser, DocumentView compiler, section splitter, and data loader."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import functools
from importlib import resources as _imp_res
import json
from pathlib import Path
import re
from typing import Any, Sequence

_DATA_DIR = Path(__file__).resolve().parent / "data"


@functools.lru_cache(maxsize=16)
def load_doc_data(name: str) -> dict[str, Any]:
    """Load a declarative JSON asset from `rds/doc/data/<name>.json` (wheel & source-tree safe)."""
    fname = name if name.endswith(".json") else f"{name}.json"
    try:
        raw = _imp_res.files("rds.doc").joinpath("data", fname).read_text(encoding="utf-8-sig")
    except (FileNotFoundError, ModuleNotFoundError, OSError, TypeError):
        raw = (_DATA_DIR / fname).read_text(encoding="utf-8-sig")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError(f"rds.doc data asset {fname} must be a JSON object")
    return data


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
_LABEL_RE = re.compile(r"\\label\s*\{([^}]+)\}")
_REF_RE = re.compile(r"\\(?:ref|eqref|autoref|cref|Cref|pageref|subref|vref|Vref|nameref|Nameref)\*?\s*\{([^}]+)\}")
_INLINE_PAREN_MATH_RE = re.compile(r"(?<!\\)((?:\\\\)*)\\\([\s\S]*?(?<!\\)(?:\\\\)*\\\)")
_DISPLAY_BRACKET_MATH_RE = re.compile(r"(?<!\\)((?:\\\\)*)\\\[[\s\S]*?(?<!\\)(?:\\\\)*\\\]")
_DISPLAY_DOLLAR_MATH_RE = re.compile(r"(?<!\\)((?:\\\\)*)\$\$[\s\S]*?(?<!\\)(?:\\\\)*\$\$")
_INLINE_DOLLAR_MATH_RE = re.compile(r"(?<!\\)((?:\\\\)*)\$(?!\$)(?:\\[\s\S]|[^$\n]|\n(?!\s*\n))+?(?<!\\)(?:\\\\)*\$")
_COMMENT_ENV_PAT = r"\\begin\{comment\}[\s\S]*?\\end\{comment\}"
_VERB_BLK_PAT = r"\\begin\{(verbatim\*?|Verbatim|lstlisting\*?|minted\*?|alltt)\}[\s\S]*?\\end\{\1\}"
_VERB_INL_PAT = r"\\verb\*?(?P<vd>[^\sA-Za-z\r\n])[^\r\n]*?(?P=vd)"
_COMMENT_AND_VERB_RE = re.compile(f"{_VERB_BLK_PAT}|{_VERB_INL_PAT}|{_COMMENT_ENV_PAT}")
_COMMENT_ENV_ONLY_RE = re.compile(_COMMENT_ENV_PAT)
_VERB_ONLY_RE = re.compile(f"{_VERB_BLK_PAT}|{_VERB_INL_PAT}")
_VERB_BLK_RE = re.compile(_VERB_BLK_PAT)
_CAPTION_START_RE = re.compile(r"\\caption\*?(?:\[[^\]]*\])?\s*\{")
_TEX_INPUT_RE = re.compile(r"\\(?:input|include)(?![A-Za-z@])\s*\{([^}]+)\}")
_INPUT_ANY_RE = re.compile(r"\\(?:input|include)(?![A-Za-z@])\s*\{([^}]+)\}|\\input(?![A-Za-z@])[ \t]+([^\s%\\{}]+)")
_SPLIT_MASK_ENV_RE = re.compile(r"\\begin\{(verbatim\*?|Verbatim|lstlisting\*?|minted\*?|comment)\}[\s\S]*?\\end\{\1\}", re.S)
_APP_MARK_RE = re.compile(r"(?<!\\)(?:\\appendix\b|\\begin\{appendices\}|\\section\*?(?:\[[^\]]*\])?\{Appendix\b)", re.I)
_SEC_CMD_RE = re.compile(r"\\section\*?(?:\s*\[[^\]]*\])?")
_SUBSEC_CMD_RE = re.compile(r"\\subsection\*?(?:\s*\[[^\]]*\])?")
_ABSTRACT_RE = re.compile(r"\\begin\{abstract\}(.*?)\\end\{abstract\}", re.S | re.I)
_TABLE_BLOCK_RE = re.compile(r"\\begin\{(table\*?|sidewaystable\*?|longtable|tabular\*?|tabularx|tabulary)\}[\s\S]*?\\end\{\1\}")
_LATEX_HINT_RE = re.compile(r"\\(?:documentclass|begin\{document\}|begin\{abstract\}|section\*?\{|usepackage|cite[a-z]*\{)")
_ABBR_DOT_RE = re.compile(r"\b(?:et\s+al|e\.g|i\.e|vs|figs?|tabs?|eqs?|secs?|app|refs?|pp|cf|approx|prop|thm|lem|cor|alg|def)\.", re.I)
_MD_FENCE_RE = re.compile(r"(?ms)^[ \t]*(`{3,}|~{3,})[^\n]*\n.*?^[ \t]*\1[ \t]*$")
_MD_LINK_RE = re.compile(r"!?\[([^\]]*)\]\(([^)\s]+)(?:\s+[\"'][^\"']*[\"'])?\)")
_SOURCE_TOKEN = re.compile(
    r"\\begin\{(?P<literal>verbatim\*?|Verbatim|lstlisting|minted)\}.*?\\end\{(?P=literal)\}|(?P<comment>%[^\r\n]*)|\\(?P<command>[A-Za-z@]+\*?|[\s\S])", re.S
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
_TEXT_NUM_RE = re.compile(r"(?<![A-Za-z0-9_.])([+\-]?(?:\d+(?:,\d{3})*(?:\.\d+)?|\.\d+)(?:[eE][+\-]?\d+)?)(%?)(?![0-9]|\.\d|[eE][+\-]?\d)")
EXCLUDED_TEX_DIRS = frozenset({".gate_cache", ".gate_backup", "reviews", "review_out", "archive", ".git"})
STANDARD_TEX_PATTERNS = ("*.tex", "sections*/*.tex", "latex/*.tex", "latex/sections*/*.tex")
_ZH_INPUT_RE = re.compile(r"\\(?:input|include)\s*\{[^}]*(?:sections_zh/|_zh(?:\.tex)?\b)", re.I)
_EN_INPUT_RE = re.compile(r"\\(?:input|include)\s*\{[^}]*(?:sections_en/|_en(?:\.tex)?\b)", re.I)
_CTEX_CLASS_RE = re.compile(r"\\documentclass(?:\[[^\]]*\])?\{[^}]*ctex[^}]*\}", re.I)
_CJK_PKG_RE = re.compile(r"\\usepackage(?:\[[^\]]*\])?\{(?:xeCJK|ctex|CJKutf8)\}", re.I)
_MACRO_CMD_RE = re.compile(
    r"\\(?:(?:new|renew|provide)command|DeclareRobustCommand|(?:new|renew)environment|"
    r"DeclareMathOperator|(?:New|Renew|Provide|Declare)(?:Expandable)?Document(?:Command|Environment)|def|edef|gdef|xdef)\b\*?"
)
_DECL_LINE_RE = re.compile(
    r"^\s*\\(?:let|documentclass|usepackage|definecolor|hypersetup|geometry|graphicspath|"
    r"bibliography|bibliographystyle|pagestyle|thispagestyle|set\w+font|input|include|makeatletter|makeatother)\b.*$", re.M
)
_BODY_MARK_RE = re.compile(r"\\(?:begin\{abstract\}|(?:sub)*section\*?|chapter\*?|paragraph\*?)\b")


@dataclass(frozen=True)
class DocumentView:
    raw: str; stripped: str; prose: str; stat: str; link: str
    sections: tuple[dict[str, Any], ...]; abstract: str; main_body: str; appendix_cut: int
    captions: tuple[tuple[int, int, str, bool], ...]; tables: tuple[str, ...]
    labels: tuple[str, ...]; refs: tuple[str, ...]; cites: tuple[str, ...]
    is_tex: bool; is_zh: bool; doc_scope: str


def _mask_url_percents(text: str) -> tuple[str, bool]:
    spans = [(m.start(), m.end()) for m in _URL_CMD_RE.finditer(text)]
    if not spans:
        return text, False
    buf = list(text)
    for a, b in spans:
        for i in range(a, b):
            if buf[i] == "%":
                buf[i] = "\x00"
    return "".join(buf), True


def strip_tex_comments(text: str) -> str:
    """Strip unescaped LaTeX `%` comments preserving `\\\\`, `\\%`, URL `%`, and line count."""
    masked, has_url = _mask_url_percents(text)
    out = TEX_COMMENT_RE.sub(lambda m: m.group(0)[: m.start("cmt") - m.start()], masked)
    return out.replace("\x00", "%") if has_url else out


def mask_tex_comments(text: str, fill: str = " ") -> str:
    masked, has_url = _mask_url_percents(text)
    out = TEX_COMMENT_RE.sub(lambda m: m.group(0)[: m.start("cmt") - m.start()] + fill * len(m.group("cmt")), masked)
    return out.replace("\x00", "%") if has_url else out


def strip_comment_and_verbatim_envs(text: str, *, include_comment: bool = True, include_verbatim: bool = True, preserve_newlines: bool = True) -> str:
    if not text or (not include_comment and not include_verbatim):
        return text
    rx = _COMMENT_AND_VERB_RE if (include_comment and include_verbatim) else (_COMMENT_ENV_ONLY_RE if include_comment else _VERB_ONLY_RE)
    return rx.sub(lambda m: ("\n" * m.group(0).count("\n")) if preserve_newlines else " ", text)


def cite_keys(text: str) -> list[str]:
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


extract_cites = cite_keys
extract_labels = lambda text: [m.group(1).strip() for m in _LABEL_RE.finditer(strip_tex_comments(text)) if m.group(1).strip()]
extract_refs = lambda text: [k.strip() for m in _REF_RE.finditer(strip_tex_comments(text)) for k in m.group(1).split(",") if k.strip()]
strip_cites = lambda text, repl="": _CITE_CMD_RE.sub(repl, _MULTICITE_CMD_RE.sub(repl, text))
has_cite = lambda text: bool(cite_keys(text))


def mask_inline_math(text: str, repl: str = " MATH ") -> str:
    """Mask inline and display math spans while preserving escaped `\\$` and preceding `\\\\`."""
    sub = lambda m: m.group(1) + repl
    out = _DISPLAY_DOLLAR_MATH_RE.sub(sub, text)
    out = _DISPLAY_BRACKET_MATH_RE.sub(sub, out)
    out = _INLINE_PAREN_MATH_RE.sub(sub, out)
    return _INLINE_DOLLAR_MATH_RE.sub(sub, out)


def _group(text: str, pos: int, opener: str, *, skip_ws: bool = True, closer: str | None = None) -> tuple[str, int] | None:
    if skip_ws:
        while pos < len(text) and text[pos].isspace():
            pos += 1
    if pos >= len(text) or text[pos] != opener:
        return None
    pairs = {"{": "}", "[": "]", "(": ")"}
    stack, start, i = [closer or pairs[opener]], pos + 1, pos + 1
    while i < len(text):
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if c == stack[-1]:
            stack.pop()
            if not stack:
                return text[start:i], i + 1
        elif (closer is None and (c == "{" or (c == "[" and stack[-1] == "]") or (c == "(" and stack[-1] == ")"))) or (closer is not None and c == opener):
            stack.append(closer or pairs[c])
        i += 1
    return None


def brace_span(text: str, pos: int) -> tuple[int, int, int] | None:
    while pos < len(text) and text[pos].isspace():
        pos += 1
    grp = _group(text, pos, "{", skip_ws=False)
    return None if grp is None else (pos + 1, grp[1] - 1, grp[1])


def skip_balanced_group(text: str, pos: int, opener: str = "{", closer: str = "}", *, skip_ws: bool = True) -> int | None:
    grp = _group(text, pos, opener, skip_ws=skip_ws, closer=closer)
    return None if grp is None else grp[1]


def extract_captions(tex: str) -> list[tuple[int, int, str, bool]]:
    return [
        (m.start(), len(tex), tex[m.end() :], True) if (end := skip_balanced_group(tex, m.end() - 1, "{", "}", skip_ws=False)) is None
        else (m.start(), end, tex[m.end() : end - 1], False)
        for m in _CAPTION_START_RE.finditer(tex or "")
    ]


def _skip_options(text: str, pos: int) -> int:
    while (arg := _group(text, pos, "[")) is not None:
        pos = arg[1]
    return pos


def _skip_args(text: str, pos: int, count: int) -> int:
    for _ in range(count):
        if (arg := _group(text, _skip_options(text, pos), "{")) is None:
            break
        pos = arg[1]
    return pos


def _without_references(source: str) -> tuple[str, set[str]]:
    masked_src, has_url = _mask_url_percents(source)
    text = _SOURCE_TOKEN.sub(lambda m: "" if m["comment"] is not None else m[0], masked_src)
    text = text.replace("\x00", "%") if has_url else text
    labels, chunks, start = set(), [], 0
    for m in _SOURCE_TOKEN.finditer(text):
        cmd = m["command"]
        if m.start() < start or cmd is None or not _REFERENCE.fullmatch(cmd):
            continue
        if cmd.rstrip("*").lower().endswith("cites"):
            pos = m.end()
            while True:
                p2 = pos
                while (pg := _group(text, p2, "(")) is not None:
                    p2 = pg[1]
                if (arg := _group(text, _skip_options(text, p2), "{")) is None:
                    break
                pos = arg[1]
            stop = pos
        else:
            arg = _group(text, _skip_options(text, m.end()), "{")
            if cmd == "label" and arg is not None:
                labels.add(arg[0].strip())
            stop = arg[1] if arg is not None else _skip_options(text, m.end())
        chunks.extend((text[start : m.start()], "\n" * text[m.start() : stop].count("\n")))
        start = stop
    chunks.append(text[start:])
    return "".join(chunks), labels


_end_pattern = lambda delimiter: re.compile(r"(?<!\\)(?:\\\\)*(" + re.escape(delimiter) + ")")


def _math(text: str, token: str, end: int) -> tuple[str, int, bool] | None:
    if token in ("$", "$$", r"\(", r"\[") and (stop := _end_pattern({r"\(": r"\)", r"\[": r"\]"}.get(token, token)).search(text, end)):
        return text[end : stop.start(1)], stop.end(), token in ("$$", r"\[")
    return None


def _table(body: str, for_checks: bool) -> str:
    rows, cells, start, pos = [], [], 0, 0
    while (m := _TOKEN.search(body, pos)) is not None:
        token, pos = m[0], m.end()
        if math := _math(body, token, pos):
            pos = math[1]
        elif token == "{" and (group := _group(body, m.start(), "{")):
            pos = group[1]
        elif token in ("&", r"\\", r"\tabularnewline", r"\cr"):
            cells.append(_render(body[start : m.start()], False))
            if token != "&":
                rows.append(cells)
                cells, pos = [], _skip_options(body, pos + (body[pos : pos + 1] == "*"))
            start = pos
    if cells or (tail := _render(body[start:], False)).strip():
        rows.append([*cells, _render(body[start:], False)])
    lines = [" | ".join(" ".join(c.split()) for c in r) for r in rows]
    return "\n\n" + "\n".join([f"| {l} |" for l in lines] if for_checks else lines) + "\n\n"


def _render(text: str, for_checks: bool) -> str:
    out, lists, pos = [], [], 0
    while (m := _TOKEN.search(text, pos)) is not None:
        out.append(text[pos : m.start()].replace("~", " "))
        token, command, pos = m[0], m[1], m.end()
        math = _math(text, token, pos)
        if command in ("begin", "end") and (env := _ENV.match(text, pos)):
            pos, raw_env = env.end(), env[1]
            name = raw_env.rstrip("*")
            if name in ("enumerate", "itemize", "description"):
                lists.append(name) if command == "begin" else (lists.pop() if lists else None)
            if command == "begin":
                pos = _skip_options(text, pos)
                stop = _end_pattern(r"\end{" + raw_env + "}").search(text, pos) if name in _DISPLAY | _TABLE | _VERBATIM else None
                if stop and name in _DISPLAY:
                    math = (text[_skip_args(text, pos, int(name in ("alignat", "alignedat"))) : stop.start(1)], stop.end(), True)
                elif stop and name in _TABLE:
                    n_tab = 2 if (name in ("tabularx", "tabulary") or raw_env == "tabular*") else 1
                    out.append(_table(text[_skip_options(text, _skip_args(text, pos, n_tab)) : stop.start(1)], for_checks))
                    pos = stop.end()
                elif stop:
                    body = text[_skip_args(text, pos, int(name == "minted")) : stop.start(1)].strip("\r\n")
                    fence = "```\n" if for_checks else ""
                    out.append(f"\n\n{fence}{body}\n{fence}\n")
                    pos = stop.end()
        elif command in _LITERALS:
            out.append(_LITERALS[command])
        elif command == "item":
            out.append("\n" + ("1. " if for_checks and lists and lists[-1] == "enumerate" else ("- " if for_checks else "")))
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
            if (name in _HEADINGS or name == "caption") and (arg := _group(text, pos, "{")):
                out.append(f"\n\n{(_HEADINGS.get(name, '> ') if for_checks else '')}{_render(arg[0], for_checks)}\n\n")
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
            out.append(f"\n\n$$\n{body.strip()}\n$$\n\n" if (display and for_checks) else (f"\n\n${body.strip()}$\n\n" if display else f"${body}$"))
    out.append(text[pos:].replace("~", " "))
    return "".join(out)


def latex_to_text(source: str, *, for_checks: bool = False) -> str:
    """Convert LaTeX source to readable text, optionally adding structural check markers."""
    text, _ = _without_references(source.replace("\r\n", "\n").replace("\r", "\n"))
    return _render(text, for_checks).strip()


def extract_numeric_tokens(text: str) -> list[tuple[Decimal, bool]]:
    """Extract complete signed Decimal numeric tokens + percent flags from prose/LaTeX (SSOT)."""
    norm = re.sub(r"(?<=\d)\s*(?:--+|[\u2013\u2014])\s*(?=\d)", " ", (text or "").replace(r"\%", "%").replace("\u2212", "-"))
    out: list[tuple[Decimal, bool]] = []
    for m in _TEXT_NUM_RE.finditer(norm):
        try:
            out.append((Decimal(m.group(1).replace(",", "")), bool(m.group(2))))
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
        return norm_tok in (text or "").replace(r"\%", "%").replace("\u2212", "-")
    try:
        target_dec = Decimal(m.group(1).replace(",", ""))
    except InvalidOperation:
        return False
    return any(bool(m.group(2)) == cp and cd == target_dec for cd, cp in extract_numeric_tokens(text))


def mask_macro_defs(
    tex: str, *, parameterized_only: bool = False, preserve_newlines: bool = True, stash: list[str] | None = None, tag: str = "\x00M"
) -> str:
    """Strip or stash balanced-brace macro/environment definitions so their bodies are not parsed as prose."""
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
            if (grp := _group(tex, p, "{")) is not None:
                p = grp[1]
            elif cm := re.match(r"\s*\\(?:[A-Za-z@]+|.)", tex[p:]):
                p += cm.end()
            n_args = 3 if cmd.endswith("DocumentEnvironment") else (2 if cmd.endswith(("DocumentCommand", "environment")) else 1)
            pos = _skip_args(tex, _skip_options(tex, p), n_args)
        span = tex[m.start() : pos]
        if stash is not None:
            stash.append(span)
            out.append(f"{tag}{len(stash) - 1}\x00")
        elif parameterized_only and not re.search(r"#\d", span):
            out.append(span)
        else:
            out.append("\n" * span.count("\n") if preserve_newlines else " ")
    out.append(tex[pos:])
    return "".join(out)


def is_zh_tex(rel_path: Path) -> bool:
    return rel_path.name.lower().endswith("_zh.tex") or any(p.lower() == "sections_zh" for p in rel_path.parts)


def classify_tex_role(rel_path: Path, raw_text: str) -> str:
    """Classify a .tex file as 'zh', 'en', or 'neutral' (shared macros/preamble/wrapper)."""
    if is_zh_tex(rel_path):
        return "zh"
    if rel_path.name.lower().endswith("_en.tex") or any(p.lower() == "sections_en" for p in rel_path.parts):
        return "en"
    clean = mask_macro_defs(strip_tex_comments(raw_text))
    has_zh_in, has_en_in = bool(_ZH_INPUT_RE.search(clean)), bool(_EN_INPUT_RE.search(clean))
    body = clean.split("\\begin{document}", 1)[1] if "\\begin{document}" in clean else clean
    body_clean = _DECL_LINE_RE.sub(" ", body.split("\\end{document}", 1)[0] if "\\end{document}" in body else body)
    plain = latex_to_text(body_clean)
    zh_n, en_n = len(re.findall(r"[\u4e00-\u9fff]", plain)), len(re.findall(r"\b[A-Za-z]{3,}\b", plain))
    if (zh_n >= 6 and zh_n >= en_n) or (zh_n >= 2 and zh_n > en_n and _BODY_MARK_RE.search(body_clean)):
        return "zh"
    if has_zh_in and not has_en_in and en_n < 3:
        return "zh"
    if en_n >= 3 or (has_en_in and not has_zh_in) or (_BODY_MARK_RE.search(body_clean) and zh_n == 0 and not has_zh_in):
        return "en"
    if (has_zh_in and not has_en_in) or _CTEX_CLASS_RE.search(clean) or (_CJK_PKG_RE.search(clean) and zh_n > 0 and zh_n >= en_n):
        return "zh"
    return "neutral"


def discover_tex_candidates(paper_dir: Path, patterns: Sequence[str]) -> list[tuple[Path, Path, str, str]]:
    seen, out = set(), []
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
    return "\\begin{document}" in t and not ("\\begin{tikzpicture}" in t and "\\section" not in t and "\\begin{abstract}" not in t)


def rank_tex(rel: Path | str) -> tuple[int, int, str]:
    p, st = Path(rel), Path(rel).stem.lower()
    return (len(p.parts) - 1, 0 if st in ("main", "paper", "manuscript") else (1 if st.startswith(("main", "paper", "manuscript")) else 2), p.as_posix().lower())


_root_rank = rank_tex


def read_paper_gate_cfg(paper_dir: Path, config_path: Path | None = None) -> dict[str, Any]:
    p = config_path or (paper_dir / "paper_gate.json")
    try:
        loaded = json.loads(p.read_text(encoding="utf-8-sig")) if p.is_file() else {}
    except (OSError, ValueError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _resolve_cfg_file(paper_dir: Path, cfg: dict[str, Any] | None, keys: tuple[str, ...], suffix: str) -> tuple[bool, Path | None]:
    conf = read_paper_gate_cfg(paper_dir) if cfg is None else cfg
    raw_v = next((str(conf.get(k) or "").strip() for k in keys if isinstance(conf, dict) and str(conf.get(k) or "").strip()), "")
    if not raw_v:
        return False, None
    d_res = paper_dir.resolve()
    try:
        cand = (d_res / raw_v).resolve(strict=True)
    except OSError:
        return True, None
    ok = cand.is_file() and cand.suffix.lower() == suffix and cand.is_relative_to(d_res)
    if ok and suffix == ".tex" and (EXCLUDED_TEX_DIRS & set(cand.relative_to(d_res).parts[:-1])):
        return True, None
    return True, (cand if ok else None)


def resolve_cfg_main_tex(paper_dir: Path, *, cfg: dict[str, Any] | None = None) -> Path | None:
    return _resolve_cfg_file(paper_dir, cfg, ("main_tex", "main"), ".tex")[1]


def resolve_cfg_pdf(paper_dir: Path, *, cfg: dict[str, Any] | None = None) -> tuple[bool, Path | None]:
    return _resolve_cfg_file(paper_dir, cfg, ("pdf",), ".pdf")


def resolve_main_tex(
    paper_dir: Path, *, cfg: dict[str, Any] | None = None, include_latex_subdir: bool = True, require_doc_root: bool = False
) -> Path | None:
    cfg_m = resolve_cfg_main_tex(paper_dir, cfg=cfg) or (resolve_cfg_main_tex(paper_dir / "latex") if include_latex_subdir and (paper_dir / "latex").is_dir() else None)
    if cfg_m is not None:
        return cfg_m
    cands = sorted(paper_dir.glob("*.tex")) or (sorted((paper_dir / "latex").glob("*.tex")) if include_latex_subdir and (paper_dir / "latex").is_dir() else [])
    docs = [p for p in cands if _is_doc_root(p.read_text(encoding="utf-8-sig", errors="replace"))]
    base_pool = docs if (docs or require_doc_root) else cands
    if not base_pool:
        return None
    pool = [p for p in base_pool if not p.stem.lower().endswith(("_zh", "-zh"))] or base_pool
    return min(pool, key=lambda p: rank_tex(p.name)).resolve()


def default_main_tex(paper_dir: Path) -> str:
    texs = [(p.name, raw := p.read_text(encoding="utf-8-sig", errors="replace"), classify_tex_role(Path(p.name), raw)) for p in sorted(paper_dir.glob("*.tex")) if p.is_file()]
    docs = [(n, role) for n, raw, role in texs if _is_doc_root(raw)]
    pool = (
        [n for n, r in docs if r != "zh" and not n.lower().endswith("-zh.tex")]
        or [n for n, _ in docs]
        or [n for n, _, r in texs if r != "zh" and not n.lower().endswith("-zh.tex")]
        or [n for n, _, _ in texs]
    )
    return min(pool, key=rank_tex) if pool else "main.tex"


def _resolve_child_tex(
    ref: str, bases: Sequence[Path], allowed_roots: Sequence[Path],
    *, exclude_dirs: frozenset[str] = EXCLUDED_TEX_DIRS, exclude_zh: bool = False,
) -> Path | None:
    rs = ref.strip()
    if not rs or "\\" in rs or "#" in rs or (exclude_zh and ("sections_zh" in rs.replace("\\", "/") or rs.lower().endswith(("_zh", "_zh.tex")))):
        return None
    for bdir in bases:
        for cand in (bdir / rs, bdir / f"{rs}.tex"):
            try:
                rc = cand.resolve(strict=True)
            except OSError:
                continue
            if rc.is_file() and rc.suffix.lower() == ".tex" and any(rc.is_relative_to(r) and not (exclude_dirs & set(rc.relative_to(r).parts[:-1])) for r in allowed_roots):
                return rc
    return None


def select_active_tex_files(
    paper_dir: Path, *, patterns: Sequence[str] | None = None, main_tex: str = ""
) -> list[tuple[Path, Path, str]]:
    """Select active single-language .tex files in document order (excluding inactive ZH & sibling roots)."""
    cands = discover_tex_candidates(paper_dir, patterns or ("*.tex", "sections*/*.tex"))
    if (main_tex or "").lower().endswith("_zh.tex"):
        picked = [(r, p, t) for r, p, t, role in cands if role in ("zh", "neutral")] or [(r, p, t) for r, p, t, _ in cands]
    elif any(role == "en" for _, _, _, role in cands):
        picked = [(r, p, t) for r, p, t, role in cands if role in ("en", "neutral")]
    else:
        picked = [(r, p, t) for r, p, t, _ in cands]
    root_res, m_raw = paper_dir.resolve(), (main_tex or "").strip()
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
    if m_item is None and not m_norm and (doc_roots := [it for it in picked if _is_doc_root(it[2])]):
        m_item = min(doc_roots, key=lambda it: rank_tex(it[0]))
    if m_item is None:
        return picked
    has_doc = "\\begin{document}" in strip_tex_comments(m_item[2])
    if has_doc:
        m_par = m_item[0].parent
        picked = [it for it in picked if it[0] == m_item[0] or ("\\begin{document}" not in strip_tex_comments(it[2]) and (m_par == Path(".") or it[0].is_relative_to(m_par)))]
    by_key = {it[0].as_posix().removesuffix(".tex").lower(): it for it in picked}
    order, seen = [], set()

    def _dfs(it: tuple[Path, Path, str]) -> None:
        seen.add(it[0])
        order.append(it)
        bases = list(dict.fromkeys((m_item[1].parent, it[1].parent, paper_dir)))
        for ref in _TEX_INPUT_RE.findall(mask_macro_defs(strip_tex_comments(strip_comment_and_verbatim_envs(it[2])))):
            if (cand := _resolve_child_tex(ref, bases, [root_res])) is None:
                continue
            rel_c = cand.relative_to(root_res)
            ck = rel_c.as_posix().removesuffix(".tex").lower()
            nxt = by_key.setdefault(ck, (rel_c, cand, cand.read_text(encoding="utf-8-sig", errors="replace")))
            if nxt[0] not in seen:
                _dfs(nxt)

    _dfs(m_item)
    return (order if len(order) >= 2 else picked) if has_doc else (picked + [it for it in order if it[0] not in {x[0] for x in picked}])


def _expand_walk(
    text: str, cur_dir: Path | None, roots: list[Path], allowed: list[Path], visited: set[Path],
    loaded: set[Path] | None, *, strip_comments: bool, mask_macros: bool, strip_comment_envs: bool,
    preserve_verbatim: bool, exclude_dirs: frozenset[str], exclude_zh: bool, max_depth: int, preserve_newlines: bool,
) -> str:
    st_v, st_m = [], []
    work = _VERB_BLK_RE.sub(lambda m: (st_v.append(m.group(0)) or f"\x00V{len(st_v) - 1}\x00"), text) if preserve_verbatim else text
    if strip_comment_envs:
        work = strip_comment_and_verbatim_envs(work, include_comment=True, include_verbatim=False, preserve_newlines=preserve_newlines)
    work = strip_tex_comments(work) if strip_comments else work
    work = mask_macro_defs(work, stash=st_m, tag="\x00M") if mask_macros else work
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
            return "\n" + _expand_walk(
                child.read_text(encoding="utf-8-sig", errors="replace"), child.parent, roots, allowed, visited, loaded,
                strip_comments=strip_comments, mask_macros=mask_macros, strip_comment_envs=strip_comment_envs,
                preserve_verbatim=preserve_verbatim, exclude_dirs=exclude_dirs, exclude_zh=exclude_zh,
                max_depth=max_depth, preserve_newlines=preserve_newlines,
            ) + "\n"
        finally:
            visited.discard(child)

    out = _TEX_INPUT_RE.sub(_repl, work)
    out = re.sub(r"\x00M(\d+)\x00", lambda mm: st_m[int(mm.group(1))], out) if st_m else out
    return re.sub(r"\x00V(\d+)\x00", lambda mv: st_v[int(mv.group(1))], out) if st_v else out


def expand_tex_inputs(
    text_or_path: str | Path, *, base_dirs: Sequence[Path] | None = None, root_dir: Path | None = None,
    seen: set[Path] | None = None, loaded: set[Path] | None = None, strip_comments: bool = True,
    mask_macros: bool = True, strip_comment_envs: bool = True, preserve_verbatim: bool = True,
    exclude_dirs: frozenset[str] = EXCLUDED_TEX_DIRS, exclude_zh: bool = False, max_depth: int = 32,
    collapse_blank_lines: bool = False, preserve_newlines: bool = True,
) -> str:
    visited = seen if seen is not None else set()
    kw = dict(strip_comments=strip_comments, mask_macros=mask_macros, strip_comment_envs=strip_comment_envs,
              preserve_verbatim=preserve_verbatim, exclude_dirs=exclude_dirs, exclude_zh=exclude_zh,
              max_depth=max_depth, preserve_newlines=preserve_newlines)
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
            out = _expand_walk(rp.read_text(encoding="utf-8-sig", errors="replace"), rp.parent, roots, allowed, visited, loaded, **kw)
        finally:
            visited.discard(rp)
    else:
        roots = [d.resolve() for d in (base_dirs or ([root_dir] if root_dir else []))]
        out = _expand_walk(text_or_path, roots[0] if roots else None, roots, [root_dir.resolve()] if root_dir is not None else roots, visited, loaded, **kw)
    return (re.sub(r"\n{3,}", "\n\n", out).strip() + "\n") if collapse_blank_lines else out


def collect_tex_input_files(
    tex_files: Sequence[Path], *, root: Path | None = None, main_dir: Path | None = None,
    exclude_dirs: frozenset[str] = EXCLUDED_TEX_DIRS, missing_out: list[tuple[str, str]] | None = None,
) -> list[Path]:
    """Walk `\\input`/`\\include` graph in document order and return resolved unique `.tex` paths."""
    ordered, seen, seen_miss = [], set(), set()
    root_res = root.resolve() if root is not None else None

    def _visit(fp: Path, bound: Path, eff_main: Path) -> None:
        try:
            rp = fp.resolve(strict=True)
        except OSError:
            return
        if rp in seen or not rp.is_file() or rp.suffix.lower() != ".tex" or not rp.is_relative_to(bound) or (exclude_dirs & set(rp.relative_to(bound).parts[:-1])):
            return
        seen.add(rp)
        ordered.append(rp)
        scan = mask_macro_defs(strip_tex_comments(strip_comment_and_verbatim_envs(rp.read_text(encoding="utf-8-sig", errors="replace"))))
        bases, rel_s = list(dict.fromkeys([eff_main, rp.parent, bound])), rp.relative_to(bound).as_posix()
        for m in _INPUT_ANY_RE.finditer(scan):
            ref = (m.group(1) if m.group(1) is not None else (m.group(2) or "")).strip()
            if not ref:
                continue
            if (child := _resolve_child_tex(ref, bases, [bound], exclude_dirs=exclude_dirs)) is not None:
                _visit(child, bound, eff_main)
            elif missing_out is not None and "\\" not in ref and "#" not in ref and (rel_s, ref) not in seen_miss:
                if Path(ref).suffix.lower() not in ("", ".tex") and any((b / ref).is_file() and (b / ref).resolve().is_relative_to(bound) for b in bases):
                    continue
                seen_miss.add((rel_s, ref))
                missing_out.append((rel_s, ref))

    for p in tex_files:
        try:
            rp = p.resolve(strict=True)
        except OSError:
            continue
        _visit(rp, root_res if root_res is not None else rp.parent, main_dir.resolve() if main_dir is not None else rp.parent)
    return ordered


def _chunk_section(title: str, is_app: bool, seg: str, max_chunk_chars: int) -> list[dict[str, Any]]:
    sec_lim = max_chunk_chars - 2 * len(title) - 40
    if sec_lim < 64:
        raise ValueError(f"max_chunk_chars={max_chunk_chars} too small for section title ({len(title)} chars)")
    subs = [(m.start(), " ".join(g[0].split())) for m in _SUBSEC_CMD_RE.finditer(_SPLIT_MASK_ENV_RE.sub(lambda m: " " * len(m.group(0)), seg)) if (g := _group(seg, m.end(), "{"))] if len(seg) > sec_lim else []
    pieces = (([(f"{title} (lead)", seg[: subs[0][0]])] if subs[0][0] > 0 else []) + [(f"{title} / {st}", seg[sp : (subs[j + 1][0] if j + 1 < len(subs) else len(seg))]) for j, (sp, st) in enumerate(subs)]) if len(subs) >= 2 else [(title, seg)]
    out: list[dict[str, Any]] = []
    for pt, pseg in pieces:
        lim = max_chunk_chars - 2 * len(pt) - 40
        if lim < 64:
            raise ValueError(f"max_chunk_chars={max_chunk_chars} too small for section title ({len(pt)} chars)")
        if len(pseg) <= lim:
            out.append({"index": 0, "title": pt, "is_appendix": is_app, "char_count": len(pseg), "text": pseg})
            continue
        cur, parts = "", []
        for blk in re.split(r"(\n\n+)", pseg):
            if cur and len(cur) + len(blk) > lim:
                parts.append(cur)
                cur = ""
            while len(blk) > lim:
                parts.append(blk[:lim])
                blk = blk[lim:]
            cur += blk
        if cur:
            parts.append(cur)
        out.extend({"index": 0, "title": f"{pt} (part {k}/{len(parts)})", "is_appendix": is_app, "char_count": len(sp), "text": sp} for k, sp in enumerate(parts, 1))
    return out


def split_tex_sections(text: str, *, max_chunk_chars: int = 40_000) -> list[dict[str, Any]]:
    """Split expanded .tex or .md into zero-truncation section/appendix chunks."""
    if max_chunk_chars < 256:
        raise ValueError(f"max_chunk_chars must be >= 256 (got {max_chunk_chars})")
    scan_text = _SPLIT_MASK_ENV_RE.sub(lambda m: " " * len(m.group(0)), text)
    scan_from = max(0, scan_text.find("\\begin{document}"))
    app_pos = am.start() if (am := _APP_MARK_RE.search(scan_text, scan_from)) else len(text)
    markers = [(m.start(), " ".join(g[0].split())) for m in _SEC_CMD_RE.finditer(scan_text, scan_from) if (g := _group(text, m.end(), "{"))]
    if app_pos < len(text) and not any(0 <= p - app_pos <= 160 for p, _ in markers):
        markers = sorted([*markers, (app_pos, "Appendix")], key=lambda x: x[0])
    raw_secs: list[tuple[str, bool, str]] = []
    if markers:
        lead = text[: markers[0][0]]
        if markers[0][0] > 0 and ("\\begin{abstract}" in lead or len(latex_to_text(lead).strip()) >= 80):
            raw_secs.append(("Abstract & Front Matter" if "\\begin{abstract}" in lead else "Front Matter", False, lead))
        elif markers[0][0] > 0:
            markers[0] = (0, markers[0][1])
        for i, (pos, title) in enumerate(markers):
            end = markers[i + 1][0] if i + 1 < len(markers) else len(text)
            if pos < app_pos < end:
                raw_secs.append((title, False, text[pos:app_pos]))
                if len(text[app_pos:end].strip()) > 120 or i + 1 == len(markers):
                    raw_secs.append(("Appendix", True, text[app_pos:end]))
                else:
                    markers[i + 1] = (app_pos, markers[i + 1][1])
                continue
            is_app = pos >= app_pos
            raw_secs.append((f"Appendix: {title}" if (is_app and not title.lower().startswith("appendix")) else title, is_app, text[pos:end]))
    elif md_ms := list(re.finditer(r"(?m)^#{1,2}\s+(.+)$", text)):
        if md_ms[0].start() > 0 and text[: md_ms[0].start()].strip():
            raw_secs.append(("Front Matter", False, text[: md_ms[0].start()]))
        raw_secs.extend((m.group(1).strip(), "appendix" in m.group(1).lower(), text[m.start() : (md_ms[i + 1].start() if i + 1 < len(md_ms) else len(text))]) for i, m in enumerate(md_ms))
    else:
        raw_secs.append(("Full Manuscript", False, text))
    out = [c for title, is_app, seg in raw_secs for c in _chunk_section(title, is_app, seg, max_chunk_chars)]
    for idx, chunk in enumerate(out, 1):
        chunk["index"] = idx
    return out


def build_cross_section_manifest(text: str, *, max_chars: int = 4_000) -> str:
    """Build a compact <=4k-char 0-token Cross-Section Symbol & Exhibit Manifest for isolated section close-reads."""
    app_pos = m.start() if (m := _APP_MARK_RE.search(text)) else len(text)

    def _clean(s: str, lim: int = 80) -> str:
        s = re.sub(r"\\(?:textbf|textit|emph|textsc|mathrm|mathbf|operatorname|shortstack|makecell|texttt)\{([^{}]*)\}", r"\1", s)
        s = re.sub(r"\\(?:toprule|midrule|bottomrule|hline|cmidrule(?:\([^)]*\))?\{[^}]*\}|cline\{[^}]*\}|vspace\{[^}]*\}|centering|small|footnotesize|scriptsize|tiny)", " ", s)
        return " ".join(s.split())[:lim]

    def _tab_hdr(block: str) -> str:
        tm = re.search(r"\\begin\{tabular[x*]?\}(?:\[[^\]]*\])?", block)
        if not tm:
            return ""
        body = block[_skip_args(block, tm.end(), 2 if ("tabularx" in tm.group(0) or "tabular*" in tm.group(0)) else 1) :].split("\\end{tabular", 1)[0]
        row = re.sub(r"\\(?:textbf|textit|emph|textsc|texttt)\{([^{}]*)\}", r"\1", body.split("\\midrule", 1)[0] if "\\midrule" in body else body.split("\\\\", 1)[0])
        row = re.sub(r"\\(?:multicolumn|multirow)\{[^}]*\}\{[^}]*\}\{((?:[^{}]|\{[^{}]*\})*)\}", r"\1", row)
        return " | ".join(dict.fromkeys(c for c in (_clean(x, 22) for x in re.split(r"&|\\\\", row)) if c))[:95]

    _lbl = lambda s, d="unlabeled": (lm.group(1) if (lm := _LABEL_RE.search(s)) else d)
    _cap = lambda b, lim=45: (_clean(cs[0][2], lim) if (cs := extract_captions(b)) else "")
    secs = [f"{'[App] ' if c['is_appendix'] else ''}{c['index']}. {_clean(c['title'], 44)}" for c in split_tex_sections(text)]
    mac_s = ", ".join(sorted({a or b for a, b in re.findall(r"\\(?:new|renew|provide)command\*?\{(\\[A-Za-z@]+)\}|\\DeclareMathOperator\*?\{(\\[A-Za-z@]+)\}", text)}))[:160]
    eq_re = re.compile(r"\\begin\{(equation|align|proposition|theorem|lemma|corollary)\*?\}([\s\S]*?)\\end\{\1\*?\}")
    eqs = sorted([f"{_lbl(em.group(2), em.group(1))}: {_clean(_LABEL_RE.sub('', em.group(2)), 52)}" for em in eq_re.finditer(text)], key=lambda x: x.startswith(("equation:", "align:")))
    idx_s = ", ".join(sorted(set(re.findall(r"\b[tkij]\s*(?:=\s*[01]\b|\{\s*=\s*\}\s*[01]\b|=[01]\.\.)", text)))[:10])
    sym_s = ", ".join(f"{a}_{{{b}}}" for a, b in sorted(set(re.findall(r"(?<![\\A-Za-z])([A-Za-z])_\{([A-Za-z0-9\\|+-]{1,12})\}", text)))[:18])
    main_tabs, app_tabs, app_lbls = [], [], []
    for tm in re.finditer(r"\\begin\{table\*?\}([\s\S]*?)\\end\{table\*?\}", text):
        blk = tm.group(1)
        lbl, cap = _lbl(blk), _cap(blk, 36)
        ent = f"{lbl} [{_tab_hdr(blk)}]" + (f" :: {cap}" if cap else "")
        (app_tabs if tm.start() >= app_pos else main_tabs).append(ent)
        if tm.start() >= app_pos:
            app_lbls.append(lbl)
    figs = [f"{'[App] ' if fm.start() >= app_pos else ''}{_lbl(fm.group(1))}: {_cap(fm.group(1), 50)}" for fm in re.finditer(r"\\begin\{figure\*?\}([\s\S]*?)\\end\{figure\*?\}", text)]

    def _pack(hdr: str, items: list[str], budget: int, overflow_lbls: list[str] | None = None) -> str:
        if not items or budget <= len(hdr) + 4:
            return ""
        more_res = 220 if (overflow_lbls and len(overflow_lbls) > 6) else 0
        out_l, used, shown = [hdr], len(hdr) + 1, 0
        for it in items:
            if used + len(it) + 3 > max(len(hdr) + 20, budget - more_res):
                break
            out_l.append(f"- {it}")
            used += len(it) + 3
            shown += 1
        if overflow_lbls and shown < len(overflow_lbls) and len(more := ("- More: " + ", ".join(overflow_lbls[shown:]))[: max(0, budget - used - 1)]) > 10:
            out_l.append(more)
        return "\n".join(out_l)

    eq_items = ([f"Macros: {mac_s}"] if mac_s else []) + ([f"Indices: {idx_s}"] if idx_s else []) + ([f"Subscripts: {sym_s}"] if sym_s else []) + eqs
    b_sec, b_eq, b_fig = _pack("SECTIONS:", secs, int(max_chars * 0.14)), _pack("EQUATIONS & SYMBOLS:", eq_items, int(max_chars * 0.18)), _pack("FIGURES (label: caption):", figs, int(max_chars * 0.10))
    rem = max(400, max_chars - sum(len(x) + 1 for x in (b_sec, b_eq, b_fig) if x))
    b_mt = _pack("MAIN TABLES (label [headers] :: caption):", main_tabs, int(rem * 0.46))
    b_at = _pack("APPENDIX TABLES (label [headers] :: caption):", app_tabs, max(200, rem - len(b_mt) - 1), app_lbls)
    return "\n".join(b for b in (b_sec, b_eq, b_mt, b_at, b_fig) if b)[:max_chars]


def split_sentences(text: str, *, base_line: int = 1) -> list[tuple[int, str]]:
    """Split prose into `(1-based line, sentence)` pairs while protecting decimals and abbreviations."""
    if not text:
        return []
    safe = re.sub(r"(?<=\d)\.(?=\d)", "\x01", _ABBR_DOT_RE.sub(lambda m: m.group(0)[:-1] + "\x01", text))
    out, pos = [], 0
    for m in re.finditer(r"(?<=[.!?。！？])(?:[\"'”’)\]]*)(?:\s+|$)|\n\s*\n", safe):
        if seg := safe[pos : m.start()].replace("\x01", ".").strip():
            out.append((base_line + text[:pos].count("\n"), seg))
        pos = m.end()
    if tail := safe[pos:].replace("\x01", ".").strip():
        out.append((base_line + text[:pos].count("\n"), tail))
    return out


def parse_document(text: str, *, is_tex: bool | None = None, name: str = "") -> DocumentView:
    """Compile a LaTeX or Markdown document into a single-pass `DocumentView`."""
    raw = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    tex_flag = (name.lower().endswith(".tex") or bool(_LATEX_HINT_RE.search(raw))) if is_tex is None else bool(is_tex)
    if tex_flag:
        stripped = strip_tex_comments(strip_comment_and_verbatim_envs(raw))
        app_cut = m.start() if (m := _APP_MARK_RE.search(stripped)) else len(stripped)
        main_body = stripped[:app_cut]
        abstract = am.group(1).strip() if (am := _ABSTRACT_RE.search(main_body)) else ""
        prose, stat = latex_to_text(mask_inline_math(main_body, " MATH ")), latex_to_text(main_body)
        caps, tabs = tuple(extract_captions(stripped)), tuple(m.group(0) for m in _TABLE_BLOCK_RE.finditer(stripped))
        lbls, refs, cites = tuple(extract_labels(stripped)), tuple(extract_refs(stripped)), tuple(cite_keys(stripped))
        is_zh, scope = classify_tex_role(Path(name or "main.tex"), raw) == "zh", ("full_paper" if "\\begin{document}" in stripped else "tex_fragment")
    else:
        stripped = _MD_FENCE_RE.sub(lambda m: "\n" * m.group(0).count("\n"), raw)
        app_cut = m.start() if (m := re.search(r"(?m)^#{1,3}[ \t]*(?:Appendix\b|附录)", stripped, re.I)) else len(stripped)
        main_body, abstract = stripped[:app_cut], ""
        prose, stat = _MD_LINK_RE.sub(r"\1", mask_inline_math(main_body, " MATH ")), _MD_LINK_RE.sub(r"\1", main_body)
        caps, tabs, lbls, refs, cites = (), (), (), (), tuple(cite_keys(raw))
        is_zh, scope = len(re.findall(r"[\u4e00-\u9fff]", prose)) > len(re.findall(r"\b[A-Za-z]{3,}\b", prose)), "markdown"
    return DocumentView(
        raw=raw, stripped=stripped, prose=prose, stat=stat, link=stripped, sections=tuple(split_tex_sections(stripped)),
        abstract=abstract, main_body=main_body, appendix_cut=app_cut, captions=caps, tables=tabs,
        labels=lbls, refs=refs, cites=cites, is_tex=tex_flag, is_zh=is_zh, doc_scope=scope,
    )


def measure_manuscript_abstract(paper_dir: Path) -> dict[str, Any]:
    """Measure active manuscript abstract gauge (words, sentences, max sentence words, arXiv chars, band)."""
    pdir = Path(paper_dir).expanduser().resolve()
    main_p = resolve_main_tex(pdir) if pdir.is_dir() else (pdir if pdir.is_file() else None)
    if main_p is None or not main_p.is_file() or not (abs_m := _ABSTRACT_RE.search(expand_tex_inputs(main_p, root_dir=main_p.parent))):
        return {"present": False, "words": 0, "sentences": 0, "max_sent_words": 0, "arxiv_chars": 0, "band": "missing", "gauge": "absent"}
    plain = " ".join(latex_to_text(abs_m.group(1)).split())
    words = len(re.findall(r"[A-Za-z0-9]+(?:[-'][A-Za-z0-9]+)*", plain))
    sents = [s for _, s in split_sentences(plain)]
    max_sw = max((len(re.findall(r"[A-Za-z0-9]+(?:[-'][A-Za-z0-9]+)*", s)) for s in sents), default=0)
    cal = load_doc_data("reader_profiles")["causal_caliper"]
    band = "overlong" if (words > cal["abstract_words_fail"] or len(plain) > cal["abstract_arxiv_chars_cap"]) else ("warn" if (words > cal["abstract_words_warn"] or max_sw > cal["abstract_max_sent_words"]) else "ok")
    return {"present": True, "words": words, "sentences": len(sents), "max_sent_words": max_sw, "arxiv_chars": len(plain), "band": band, "gauge": f"{words}w/{len(sents)}s (max {max_sw}w, {len(plain)}c) [{band}]"}
