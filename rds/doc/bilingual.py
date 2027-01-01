"""Single-column Easy-Read Chinese ctexart PDF builder from single-source EN LaTeX (`rds.doc.bilingual`).

Keeps EN `.tex` as sole source (`single_tex_source`), binds translatable spans by macro-expanded and
`.bib`-fingerprinted SHA-1 in `zh_cache.json`, preserves math/figures/tables/cites/labels verbatim,
and compiles in an isolated ASCII sandbox.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Any

from rds.doc import tex_parse
from rds.kernel import fs as _fs

_VERB_BLK_RE = re.compile(r"\\begin\{(verbatim\*?|Verbatim|lstlisting|minted)\}[\s\S]*?\\end\{\1\}")
_VERB_INL_RE = re.compile(r"\\verb\*?(?P<vd>[^\sA-Za-z\r\n])[^\r\n]*?(?P=vd)")
_VERB_ANY_RE = re.compile(_VERB_BLK_RE.pattern + "|" + _VERB_INL_RE.pattern)
_LOAD_MASK_RE = re.compile(_VERB_ANY_RE.pattern + r"|\\begin\{comment\}[\s\S]*?\\end\{comment\}")
_INPUT_RE = re.compile(r"\\(?:input|include)(?![A-Za-z@])\s*(?:\{([^}]*)\}|(\\(?:[A-Za-z@]+|.)|[^\s%\\{}]+))")
_LABEL_RE = re.compile(r"\\label\{[^{}]*\}")
_IMG_CMD_RE = re.compile(r"\\includegraphics\*?(?![A-Za-z@])\s*(?:\[([^\]]*)\])?\s*\{([^}]*)\}")
_BIB_CMD_RE = re.compile(r"\\(?:bibliography|addbibresource)(?![A-Za-z@])\s*(?:\[[^\]]*\])?\s*\{([^}]+)\}")
_SCAN_RE = re.compile(
    r"(?P<vblk>@@RDSVBLK\d+@@)|\\begin\{(?P<env>[A-Za-z]+\*?)\}|"
    r"\\(?P<sec>section|subsection|subsubsection|paragraph)\*?(?![A-Za-z@])|(?<!\\)(?:\\\\)*(?P<math>\\\[|\$\$)"
)
_MACRO_DECL_RE = re.compile(
    r"\\(newcommand|renewcommand|providecommand|DeclareMathOperator|newtheorem|definecolor|usetikzlibrary)\*?(?![A-Za-z@])"
)
_DANGEROUS_TEX_RE = re.compile(
    r"\^\^|\\@*(?:input|include|openin|openout|closein|closeout|read|write|immediate|catcode|def|edef|gdef|xdef|let|"
    r"futurelet|csname|endcsname|typeout|message|errmessage|special|directlua|luaexec|ShellEscape|newwrite|newread|"
    r"usepackage|documentclass|newcommand|renewcommand|providecommand|loop|repeat|every[a-z]+|output|shipout|"
    r"lowercase|uppercase|expandafter|noexpand|string|meaning|jobname|font|scantokens|detokenize|unexpanded|"
    r"XeTeX|pdf[a-z]+)(?![A-Za-z])",
    re.I,
)
_SAFE_OPT_S = r"(?:\s*(?:\([A-Za-z0-9_.,:;!?~\s\u4e00-\u9fff-]*\)|\[[A-Za-z0-9_.,:;!?~\s\u4e00-\u9fff-]*\]))*"
_SAFE_KEY_S = r"\s*\{[A-Za-z0-9_.:,+/@\s-]+\}"
_SAFE_REF_RE = re.compile(
    r"~?(?<!\\)\\(?:(?:label|(?:ref|eqref|cref|Cref|autoref|pageref)\*?)(?![A-Za-z@])" + _SAFE_OPT_S + _SAFE_KEY_S
    + r"|(?:(?:[Pp]aren|[Tt]ext|[Aa]uto|[Ff]oot|[Ss]mart|[Ss]uper|[Ff]ull)?[Cc]ites\*?)(?![A-Za-z@])"
    + r"(?:" + _SAFE_OPT_S + _SAFE_KEY_S + r")+"
    + r"|(?:(?:[Pp]aren|[Tt]ext|[Aa]uto|[Ff]oot|[Ss]mart|[Ss]uper|[Ff]ull|[Nn]o)?[Cc]ite[a-zA-Z]*\*?)(?![A-Za-z@])"
    + r"(?:\s*\[[A-Za-z0-9_.,:;!?~\s\u4e00-\u9fff-]*\])*" + _SAFE_KEY_S + r")"
)
_SAFE_MATH_RE = re.compile(
    r"(?<!\\)\$\$(?:\\[\s\S]|[^$\\])+\$\$|(?<!\\)\\\[(?:\\[\s\S]|[^\\])*?\\\]|"
    r"(?<!\\)\$(?!\$)(?:\\[\s\S]|[^$\\])+\$|(?<!\\)\\\((?:\\[\s\S]|[^\\])*?\\\)"
)
_SAFE_FMT_RE = re.compile(r"(?<!\\)\\(textbf|textit|emph|textsc|texttt|paragraph)(?![A-Za-z@])")
_STRUCT_TOK_RE = re.compile(
    r"\\includegraphics\*?(?![A-Za-z@])\s*(?:\[[^\]]*\])?\s*\{[^}]*\}"
    r"|\\(?:label|bibliography|bibliographystyle|addbibresource|nocite|vspace\*?|hspace\*?|pagestyle|thispagestyle)\{[^{}]*\}"
    r"|\\(?:setlength|addtolength|setcounter|addtocounter)\{[^{}]*\}\{[^{}]*\}|\\(?:maketitle|clearpage|cleardoublepage|"
    r"newpage|pagebreak|onecolumn|twocolumn|appendix|tableofcontents|printbibliography|centering|raggedright|small|"
    r"footnotesize|normalsize|medskip|bigskip|smallskip|par|noindent|hfill)(?![A-Za-z@])"
)
_TEX_ESC = {
    "\\": r"\textbackslash{}", "&": r"\&", "%": r"\%", "$": r"\$", "#": r"\#",
    "_": r"\_", "{": r"\{", "}": r"\}", "^": r"\textasciicircum{}", "~": r"\textasciitilde{}",
}
_THM_ENVS = frozenset({"theorem", "lemma", "proposition", "corollary", "definition", "remark", "assumption", "example", "proof"})
_UNSAFE_MACROS = frozenset({
    "baselinestretch", "headrulewidth", "footrulewidth", "rmdefault", "sfdefault", "ttdefault", "familydefault",
    "encodingdefault", "thepage", "thesection", "thesubsection", "figurename", "tablename", "abstractname",
    "refname", "bibname", "contentsname", "maketitle", "cite", "citep", "citet", "section", "subsection",
    "subsubsection", "caption", "includegraphics",
})
_PENDING_TAG = r"\erpend{[待译]}"
_QUIET_TAG = r"\ergray{\textsf{\footnotesize [EN]}}\,"
_REF_KEY_RE = re.compile(r"(?<!\\)\\(?:eq|c|C|auto|page)?ref\*?(?![A-Za-z@])\s*\{([^{}]+)\}")
_MD_BLK_RE = re.compile(r"<!--\s*RDS_BLOCK\s+hash=([0-9a-fA-F]+)\s+kind=([^\s>]+)\s*-->")
_PRE_HEAD = (
    "\\documentclass[zihao=5,a4paper,UTF8]{ctexart}\n"
    "\\usepackage[top=2.5cm,bottom=2.5cm,left=1.8cm,right=1.8cm]{geometry}\n"
    "\\linespread{1.45}\\setlength{\\parskip}{0.4em}\\emergencystretch=2em\\pagestyle{plain}\n"
    "\\usepackage{amsmath,amssymb,amsthm,mathtools,booktabs,multirow,array,graphicx,xcolor,enumitem,xurl}"
)
_PRE_TAIL = (
    "\\usepackage[colorlinks=true,linkcolor=blue!60!black,citecolor=teal!60!black,urlcolor=blue!60!black]{hyperref}\n"
    "\\theoremstyle{plain}\\newtheorem{theorem}{定理}\\newtheorem{lemma}{引理}\\newtheorem{proposition}{命题}\\newtheorem{corollary}{推论}\n"
    "\\theoremstyle{definition}\\newtheorem{definition}{定义}\\newtheorem{assumption}{假设}\\newtheorem{example}{例}\n"
    "\\theoremstyle{remark}\\newtheorem{remark}{注}\\renewcommand{\\proofname}{证明}\n"
    "\\protected\\def\\erpend#1{{\\color{orange!70!black}\\textsf{\\footnotesize #1}}\\,}\\protected\\def\\ergray#1{{\\color{black!55}#1}}\n"
    "\\newenvironment{easyreaden}{\\par\\begingroup\\small\\color{black!55}}{\\par\\endgroup\\smallskip}"
    "\\def\\And{\\ifmmode\\mathbin{\\&}\\else\\quad\\fi}"
)
_OPT_PKGS = (
    (("tabularx",), "tabularx"), (("longtable",), "longtable"), (("tikzpicture",), "tikz"), (("subfigure",), "subcaption"),
    (("\\begin{algorithm}",), "algorithm"), (("lstlisting",), "listings"), (("\\mathbbm",), "bbm"), (("\\bm{",), "bm"),
    (("\\adjustbox", "\\begin{adjustbox}"), "adjustbox"), (("\\rowcolor", "\\cellcolor"), "colortbl"),
    (("\\FloatBarrier",), "placeins"), (("\\needspace",), "needspace"), (("\\makecell",), "makecell"), (("\\ding",), "pifont"),
)
_IMG_EXTS = (".pdf", ".png", ".jpg", ".jpeg", ".eps")


def _is_safe_rel(ref: str) -> bool:
    s = ref.strip().strip('"').strip("'")
    return bool(s) and not re.match(r"^[A-Za-z]:", s) and not s.startswith(("/", "\\")) and not Path(s).is_absolute() and ".." not in Path(s).parts


def _is_within(path: Path, roots: list[Path]) -> bool:
    try:
        rp = path.resolve()
        return any(rp == (rr := r.resolve()) or rr in rp.parents for r in roots)
    except OSError:
        return False


_is_link = _fs.is_reparse_or_link


def _check_safe_output(dest: Path, protected: set[Path], *, must_stay_in: Path | None = None) -> None:
    if _is_link(dest) or (dest.parent.name == "_easyread" and _is_link(dest.parent)):
        raise ValueError(f"Refusing to write through symlink/junction: {dest}")
    if must_stay_in is not None and (_is_link(dest.parent) or not _is_within(dest, [must_stay_in])):
        raise ValueError(f"Default output escapes paper root: {dest}")
    if dest.resolve() in protected or (dest.exists() and any(p.exists() and os.path.samefile(dest, p) for p in protected)):
        raise ValueError(f"Refusing to overwrite protected input file: {dest}")


def _mask_verb(text: str, rx: re.Pattern[str], tag: str) -> tuple[str, list[str]]:
    st: list[str] = []
    return rx.sub(lambda m: (st.append(m.group(0)) or f"@@{tag}{len(st) - 1}@@"), text), st


def _unmask_verb(text: str, st: list[str], tag: str) -> str:
    return re.sub(rf"@@{tag}(\d+)@@", lambda m: st[int(m.group(1))], text) if st else text


def _load_tex(
    source: Path,
    seen: set[Path] | None = None,
    *,
    root_dir: Path | None = None,
    loaded: set[Path] | None = None,
    missing_inputs: list[str] | None = None,
) -> str:
    base = (root_dir or (source if source.is_dir() else source.parent)).resolve()
    if source.is_dir():
        texs = sorted(source.glob("*.tex"))
        bad = next((p for p in texs if not _is_within(p, [base])), None)
        if bad is not None:
            raise ValueError(f"Symlink escapes paper root: {bad}")
        return "\n\n".join(_load_tex(p, seen, root_dir=base, loaded=loaded, missing_inputs=missing_inputs) for p in texs if p.is_file())
    if not _is_within(source, [base]):
        raise ValueError(f"Input file escapes paper root: {source}")
    visited, rp = (seen if seen is not None else set()), source.resolve()
    if rp in visited or not rp.is_file():
        return ""
    visited.add(rp)
    try:
        if loaded is not None:
            loaded.add(rp)
        masked, vstash = _mask_verb(rp.read_text(encoding="utf-8-sig", errors="replace"), _LOAD_MASK_RE, "RDSVANY")

        def _repl(m: re.Match[str]) -> str:
            rel = (m.group(1) if m.group(1) is not None else (m.group(2) or "")).strip()
            if "#" in rel or "\\" in rel:
                if missing_inputs is not None:
                    missing_inputs.append(rel or m.group(0))
                return m.group(0)
            cands = (rp.parent / rel, rp.parent / f"{rel}.tex", base / rel, base / f"{rel}.tex")
            hit = None if not _is_safe_rel(rel) else next((c for c in cands if _is_within(c, [base]) and c.is_file()), None)
            if hit is not None:
                return "\n" + _load_tex(hit, visited, root_dir=base, loaded=loaded, missing_inputs=missing_inputs) + "\n"
            if missing_inputs is not None:
                missing_inputs.append(rel or m.group(0))
            return ""

        return _unmask_verb(_INPUT_RE.sub(_repl, tex_parse.strip_tex_comments(masked)), vstash, "RDSVANY")
    finally:
        visited.discard(rp)


def discover_bilingual_sources(target: Path, *, zh_path: Path | None = None, en_path: Path | None = None) -> tuple[Path, Path | None, Path]:
    """Return `(paper_root, zh_source_or_None, en_source)`. English `.tex` is always authoritative."""
    root = (target if target.is_dir() else target.parent).resolve()
    auto_cands = (
        root / "main_en.tex", root / "main.tex", root / "paper_en.tex", root / "paper.tex",
        root / "latex" / "main_en.tex", root / "latex" / "main.tex", root / "sections_en", root / "latex" / "sections_en",
    )
    en = en_path if en_path is not None else (target if target.is_file() else next((c for c in auto_cands if c.exists() or c.is_symlink()), None))
    if en is None:
        raise FileNotFoundError(f"Could not locate English LaTeX source under {root}")
    if target.is_dir() and en_path is None and not _is_within(en, [root]):
        raise ValueError(f"Auto-discovered source escapes paper root via symlink: {en}")
    pr = en.parent.parent if en.name in ("sections_en", "sections_zh") else en.parent
    return (root if (target.is_dir() and _is_within(en, [root])) else pr), zh_path, en


def _load_bibs(en_tex: str, search_roots: list[Path], allowed_roots: list[Path], explicit_bib: Path | None = None) -> tuple[list[Path], dict[str, str]]:
    bibs: list[Path] = [explicit_bib.resolve()] if (explicit_bib and explicit_bib.is_file()) else []
    refs = [x.strip() for m in _BIB_CMD_RE.finditer(_VERB_BLK_RE.sub("", en_tex)) for x in m.group(1).split(",") if _is_safe_rel(x)]
    cands = [r / f for name in refs for r in search_roots for f in (name, f"{name}.bib")] or [p for r in search_roots if r.is_dir() for p in sorted(r.glob("*.bib"))]
    for c in cands:
        if _is_within(c, allowed_roots) and c.is_file() and (rc := c.resolve()) not in bibs:
            bibs.append(rc)
    str_defs: dict[str, str] = {}
    entries: list[tuple[str, str, str]] = []
    for bp in bibs:
        raw = bp.read_text(encoding="utf-8-sig", errors="replace")
        for m in re.finditer(r"@([A-Za-z]+)\s*([{(])", raw):
            et, op, pos = m.group(1).lower(), m.group(2), m.end() - 1
            if op == "{":
                grp = tex_parse._group(raw, pos, "{")
                inner = grp[0] if grp else None
            else:
                d, i = 1, pos + 1
                while i < len(raw) and d > 0:
                    d += 1 if raw[i] == "(" else (-1 if raw[i] == ")" else 0)
                    i += 1
                inner = raw[pos + 1 : i - 1] if d == 0 else None
            if inner is None:
                continue
            if et == "string" and "=" in inner:
                sk, sv = inner.split("=", 1)
                str_defs[sk.strip().lower()] = re.sub(r"\s+", " ", sv.strip())
            elif et not in ("comment", "preamble") and "," in inner and (k := inner.split(",", 1)[0].strip()):
                entries.append((et, k, re.sub(r"\s+", " ", inner.split(",", 1)[1].strip())))
    sfp = "|".join(f"{k}={v}" for k, v in sorted(str_defs.items()))
    return bibs, {k: hashlib.sha1((f"{et}|{b}" + (f"|STR:{sfp}" if sfp else "")).encode("utf-8")).hexdigest()[:12] for et, k, b in entries}


def _extract_preamble_macros(pre: str) -> tuple[dict[str, str], dict[str, str], list[str], list[str]]:
    m0: dict[str, str] = {}
    m1: dict[str, str] = {}
    defs: list[str] = []
    tikz: list[str] = []
    guard = 0
    for m in _MACRO_DECL_RE.finditer(pre):
        if m.start() < guard:
            continue
        cmd, pos = m.group(1), m.end()
        if cmd in ("newcommand", "renewcommand", "providecommand"):
            if sp := tex_parse.brace_span(pre, pos):
                name, pos = pre[sp[0] : sp[1]].strip().lstrip("\\"), sp[2]
            elif nm := re.match(r"\s*\\([A-Za-z@]+)", pre[pos:]):
                name, pos = nm.group(1), pos + nm.end()
            else:
                continue
            nargs, has_opt = 0, False
            if (o1 := tex_parse._group(pre, pos, "[")) and o1[0].strip().isdigit():
                nargs, pos = int(o1[0].strip()), o1[1]
                if o2 := tex_parse._group(pre, pos, "["):
                    has_opt, pos = True, o2[1]
            if not (bsp := tex_parse.brace_span(pre, pos)):
                continue
            guard, body = bsp[2], pre[bsp[0] : bsp[1]]
            if not _DANGEROUS_TEX_RE.search(body):
                if not has_opt and nargs in (0, 1):
                    (m0 if nargs == 0 else m1)[name] = body
                if name not in _UNSAFE_MACROS and not name.startswith("theH"):
                    defs.append(("\\providecommand" + pre[m.start() + 11 : guard]) if cmd == "newcommand" else pre[m.start() : guard])
        elif cmd == "DeclareMathOperator" and (s1 := tex_parse.brace_span(pre, pos)) and (s2 := tex_parse.brace_span(pre, s1[2])):
            guard = s2[2]
            if not _DANGEROUS_TEX_RE.search(pre[s2[0] : s2[1]]):
                defs.append(pre[m.start() : guard])
        elif cmd == "newtheorem" and (s1 := tex_parse.brace_span(pre, pos)) and (s2 := tex_parse.brace_span(pre, tex_parse._skip_options(pre, s1[2]))):
            guard = tex_parse._skip_options(pre, s2[2])
            if pre[s1[0] : s1[1]].strip() not in (_THM_ENVS - {"proof"}):
                defs.append(pre[m.start() : guard])
        elif cmd == "definecolor":
            guard = tex_parse._skip_args(pre, pos, 3)
            defs.append(pre[m.start() : guard])
        elif cmd == "usetikzlibrary" and (s1 := tex_parse.brace_span(pre, pos)):
            guard = s1[2]
            tikz.append(pre[m.start() : guard])
    return m0, m1, defs, tikz


def _expand_macros(text: str, m0: dict[str, str], m1: dict[str, str]) -> str:
    budget, seen = max(65_536, len(text) * 8), {text}
    specs = [
        (n, b, re.compile(rf"\\{re.escape(n)}\{{((?:[^{{}}]|\{{[^{{}}]*\}})*)\}}"), True) for n, b in m1.items()
    ] + [
        (n, b, re.compile(rf"\\{re.escape(n)}(?![A-Za-z])(?:\{{\}})?"), False) for n, b in m0.items()
    ]
    for _ in range(6):
        prev = text
        for n, b, rx, has_arg in specs:
            if f"\\{n}" not in text:
                continue
            if len(text) + len(rx.findall(text)) * max(1, len(b)) > budget:
                return text[:budget]
            text = rx.sub((lambda m, body=b: body.replace("#1", m.group(1))) if has_arg else (lambda _m, body=b: body), text)
        if text == prev or text in seen:
            break
        seen.add(text)
    return text


def _block_hash(raw_en: str, *, bib_map: dict[str, str] | None = None, m0: dict[str, str] | None = None, m1: dict[str, str] | None = None) -> str:
    m0, m1 = m0 or {}, m1 or {}
    exp = _expand_macros(raw_en, m0, m1)
    norm = re.sub(r"\s+", " ", exp.strip())
    all_m = {**m0, **m1}
    if all_m:
        used = {n for n in all_m if re.search(rf"\\{re.escape(n)}(?![A-Za-z])", raw_en)}
        frontier = list(used)
        while frontier:
            cur = all_m[frontier.pop()]
            for n in all_m:
                if n not in used and re.search(rf"\\{re.escape(n)}(?![A-Za-z])", cur):
                    used.add(n)
                    frontier.append(n)
        if used:
            norm += "||MAC:" + hashlib.sha1("|".join(f"{n}={all_m[n]}" for n in sorted(used)).encode("utf-8")).hexdigest()[:12]
    if bib_map and (cited := sorted({k for k in tex_parse.cite_keys(exp) if k in bib_map})):
        norm += "||BIB:" + ",".join(f"{k}={bib_map[k]}" for k in cited)
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()[:12]


def _is_safe_math(span: str) -> bool:
    if _DANGEROUS_TEX_RE.search(span) or re.search(r"(?<!\\)(?:\\\\)*%", span):
        return False
    if "\\begin{" not in span and re.search(r"(?<!\\)(?:\\\\)*&", span):
        return False
    d, i = 0, 0
    while i < len(span):
        if span[i] == "\\":
            i += 2
            continue
        d += 1 if span[i] == "{" else (-1 if span[i] == "}" else 0)
        if d < 0:
            return False
        i += 1
    return d == 0


def _sanitize_zh_tex(text: str, *, safe_macros: set[str] | frozenset[str] = frozenset(), allow_markup: bool = True, _stash: list[str] | None = None) -> str:
    top, stash = (_stash is None), ([] if _stash is None else _stash)

    def _hold(tok: str) -> str:
        stash.append(tok)
        return f"\x01ST{len(stash) - 1}\x02"

    src = text.replace("\x01", "").replace("\x02", "") if top else text
    work = _SAFE_MATH_RE.sub(lambda m: _hold(m.group(0)) if _is_safe_math(m.group(0)) else m.group(0), src)
    work = _SAFE_REF_RE.sub(lambda m: _hold(m.group(0)), work)
    if allow_markup:
        out, pos = [], 0
        while m := _SAFE_FMT_RE.search(work, pos):
            if sp := tex_parse.brace_span(work, m.end()):
                inner = _sanitize_zh_tex(work[sp[0] : sp[1]], safe_macros=safe_macros, allow_markup=True, _stash=stash)
                out.extend([work[pos : m.start()], _hold(f"\\{m.group(1)}{{{inner}}}")])
                pos = sp[2]
            else:
                out.append(work[pos : m.end()])
                pos = m.end()
        work = "".join(out) + work[pos:]
    if safe_macros:
        mac_alt = "|".join(re.escape(k) for k in sorted(safe_macros, key=len, reverse=True))
        work = re.sub(rf"(?<!\\)\\(?:{mac_alt})(?![A-Za-z@])(?:\{{\}})?", lambda m: _hold(m.group(0)), work)
    work = re.sub(r"(?<!\\)\\([%_&#$,{}])", lambda m: _hold(m.group(0)), work)
    work = re.sub(r"[\\&%#$^~_{}]", lambda m: _TEX_ESC[m.group(0)], work)
    while top and "\x01ST" in work:
        work = re.sub(r"\x01ST(\d+)\x02", lambda m: stash[int(m.group(1))], work)
    return work


def _peel_structural(text: str, s: int, e: int) -> tuple[int, int] | None:
    while mt := re.search(r"\S(?:[\s\S]*\S)?", text[s:e]):
        s, e = s + mt.start(), s + mt.end()
        if m := _STRUCT_TOK_RE.match(text, s, e):
            s = m.end()
        elif tm := next((x for x in _STRUCT_TOK_RE.finditer(text, s, e) if x.end() == e), None):
            e = tm.start()
        else:
            return (s, e) if re.search(r"[A-Za-z]{2,}|[\u4e00-\u9fff]", _STRUCT_TOK_RE.sub("", text[s:e])) else None
    return None


def _scan_region(text: str, start: int, end: int, state: dict[str, int], *, kind_hint: str = "para") -> list[dict[str, Any]]:
    spans: list[dict[str, Any]] = []
    pos = gap_s = start

    def _trim(a: int, b: int) -> tuple[int, int] | None:
        mt = re.search(r"\S(?:[\s\S]*\S)?", text[a:b])
        return (a + mt.start(), a + mt.end()) if mt else None

    def _emit_gap(gs: int, ge: int) -> None:
        cur = gs
        for sep in [*re.finditer(r"\n[ \t]*\n+", text[gs:ge]), None]:
            if p := _peel_structural(text, cur, (gs + sep.start()) if sep else ge):
                spans.append({"start": p[0], "end": p[1], "kind": kind_hint, "raw": text[p[0] : p[1]], "fmt": "block"})
            cur = (gs + sep.end()) if sep else ge

    while pos < end and (m := _SCAN_RE.search(text, pos, end)):
        if m.group("vblk"):
            _emit_gap(gap_s, m.start())
            pos = gap_s = m.end()
        elif m.group("math"):
            closer = r"\]" if m.group("math") == r"\[" else "$$"
            stop = re.search(r"(?<!\\)(?:\\\\)*" + re.escape(closer), text[m.end() : end])
            if not stop:
                pos = m.end()
                continue
            _emit_gap(gap_s, m.start("math"))
            pos = gap_s = m.end() + stop.end()
        elif m.group("sec"):
            _emit_gap(gap_s, m.start())
            sp = tex_parse.brace_span(text, tex_parse._skip_options(text, m.end()))
            if not sp:
                pos = gap_s = m.end()
                continue
            is_par = m.group("sec") == "paragraph"
            if not is_par:
                state["sec"] += 1
            if tr := _trim(sp[0], sp[1]):
                extra = {} if is_par else {"cmd_start": m.start(), "cmd": text[m.start() : m.end()], "cmd_end": sp[2]}
                spans.append({
                    "start": tr[0], "end": tr[1], "kind": "paragraph" if is_par else f"section_{state['sec']}",
                    "raw": text[tr[0] : tr[1]], "fmt": "paragraph" if is_par else "heading", **extra,
                })
            pos = gap_s = sp[2]
        else:
            env, base, depth, ee = m.group("env"), m.group("env").rstrip("*").lower(), 1, None
            for em in re.finditer(rf"\\(begin|end)\{{{re.escape(env)}\}}", text[m.end() : end]):
                depth += 1 if em.group(1) == "begin" else -1
                if depth == 0:
                    ee = (m.end() + em.start(), m.end() + em.end())
                    break
            if not ee:
                pos = m.end()
                continue
            gtxt = text[gap_s : m.start()]
            if (
                len(re.findall(r"(?<!\\)(?:\\\\)*\$(?!\$)", gtxt)) % 2 == 1
                or len(re.findall(r"(?<!\\)(?:\\\\)*\\\(", gtxt)) > len(re.findall(r"(?<!\\)(?:\\\\)*\\\)", gtxt))
            ):
                pos = ee[1]
                continue
            _emit_gap(gap_s, m.start())
            in_s, in_e, full_e = m.end(), ee[0], ee[1]
            if base == "abstract":
                spans.extend(_scan_region(text, in_s, in_e, state, kind_hint="abstract"))
            elif base in ("figure", "table"):
                state[base] += 1
                for cm in re.finditer(r"\\caption(?![A-Za-z@])", text[in_s:in_e]):
                    sp_c = tex_parse.brace_span(text, tex_parse._skip_options(text, in_s + cm.end()))
                    if sp_c and sp_c[1] <= in_e and (tr := _trim(sp_c[0], sp_c[1])):
                        spans.append({"start": tr[0], "end": tr[1], "kind": f"{base}_caption", "raw": text[tr[0] : tr[1]], "fmt": "caption"})
            elif base in _THM_ENVS:
                spans.extend(_scan_region(text, tex_parse._skip_options(text, in_s), in_e, state, kind_hint=("proof" if base == "proof" else "theorem")))
            elif base in ("itemize", "enumerate", "description"):
                ld, starts = 0, []
                for im in re.finditer(r"\\(begin|end)\{[^}]+\}|\\item(?![A-Za-z@])", text[in_s:in_e]):
                    if im.group(1) == "begin":
                        ld += 1
                    elif im.group(1) == "end":
                        ld = max(0, ld - 1)
                    elif ld == 0:
                        starts.append((in_s + im.start(), tex_parse._skip_options(text, in_s + im.end())))
                for idx, (_, bs) in enumerate(starts):
                    spans.extend(_scan_region(text, bs, starts[idx + 1][0] if idx + 1 < len(starts) else in_e, state, kind_hint="list_item"))
            elif base in ("quote", "quotation", "center"):
                spans.extend(_scan_region(text, in_s, in_e, state, kind_hint=kind_hint))
            pos = gap_s = full_e
    _emit_gap(gap_s, end)
    return spans


def _strip_icml_front(body: str, meta: dict[str, str]) -> str:
    while m := re.search(r"\\twocolumn(?![A-Za-z@])", body):
        if grp := tex_parse._group(body, m.end(), "["):
            if (tm := re.search(r"\\icmltitle(?![A-Za-z@])", grp[0])) and (sp := tex_parse.brace_span(grp[0], tm.end())):
                kept = "\n\n".join(re.findall(r"\\begin\{abstract\}[\s\S]*?\\end\{abstract\}", grp[0]))
                meta["title"] = meta["title"] or grp[0][sp[0] : sp[1]].strip()
                body = body[: m.start()] + (f"\n{kept}\n" if kept else "") + body[grp[1] :]
            else:
                body = body[: m.start()] + grp[0] + body[grp[1] :]
        else:
            body = body[: m.start()] + body[m.end() :]
    body = re.sub(r"\\begin\{icmlauthorlist\}[\s\S]*?\\end\{icmlauthorlist\}", "", body)
    icml_cmds = (
        ("icmltitle", 1), ("icmlsetsymbol", 2), ("icmlaffiliation", 2),
        ("icmlcorrespondingauthor", 2), ("icmlkeywords", 1), ("icmltitlerunning", 1), ("printAffiliationsAndNotice", 1),
    )
    for cmd, n in icml_cmds:
        while m := re.search(rf"\\{cmd}(?![A-Za-z@])", body):
            if cmd == "icmltitle" and not meta["title"] and (sp := tex_parse.brace_span(body, tex_parse._skip_options(body, m.end()))):
                meta["title"] = body[sp[0] : sp[1]].strip()
            body = body[: m.start()] + body[tex_parse._skip_args(body, m.end(), n) :]
    return body


def _parse_document(en_tex: str, *, bib_map: dict[str, str]) -> dict[str, Any]:
    masked, verb_stash = _mask_verb(en_tex, _VERB_BLK_RE, "RDSVBLK")
    mall, istash = _mask_verb(masked, _VERB_INL_RE, "RDSVINL")
    md, me = re.search(r"\\begin\{document\}", mall), re.search(r"\\end\{document\}", mall)
    preamble = _unmask_verb(mall[: md.start()] if md else "", istash, "RDSVINL")
    body = _unmask_verb(mall[md.end() : (me.start() if me else len(mall))] if md else mall, istash, "RDSVINL")
    m0, m1, safe_defs, tikz_libs = _extract_preamble_macros(preamble)
    meta = {"title": "", "author": "", "date": ""}
    body = _strip_icml_front(body, meta)
    for cmd in meta:
        for in_body, src in ((False, preamble), (True, body)):
            cm = re.search(rf"\\{cmd}\*?(?![A-Za-z@])", src)
            sp = tex_parse.brace_span(src, tex_parse._skip_options(src, cm.end())) if cm else None
            if cm and sp:
                meta[cmd] = src[sp[0] : sp[1]].strip()
                if in_body:
                    body = body[: cm.start()] + body[sp[2] :]
                break
    state = {"sec": 0, "figure": 0, "table": 0}
    return {
        "body": body, "verb_stash": verb_stash, "title_raw": meta["title"], "author_raw": meta["author"],
        "date_raw": meta["date"], "spans": _scan_region(body, 0, len(body), state), "counts": state,
        "bib_map": bib_map, "m0": m0, "m1": m1, "safe_defs": safe_defs, "tikz_libs": tikz_libs,
        "has_begin_document": bool(md), "is_biblatex": bool(re.search(r"\\(?:addbibresource|printbibliography)\b", mall)),
    }


def collect_translatable_units(en_doc: dict[str, Any]) -> list[dict[str, str]]:
    bm, m0, m1 = en_doc.get("bib_map"), en_doc.get("m0") or {}, en_doc.get("m1") or {}
    items = ([("title", en_doc["title_raw"])] if en_doc.get("title_raw") else []) + [(s["kind"], s["raw"]) for s in en_doc.get("spans") or []]
    return [{"hash": _block_hash(raw, bib_map=bm, m0=m0, m1=m1), "kind": k, "en": _expand_macros(raw, m0, m1)} for k, raw in items]


def _load_zh_cache(cache_path: Path, *, strict: bool = False) -> dict[str, dict[str, str]]:
    if not cache_path.is_file():
        return {}
    try:
        obj = json.loads(cache_path.read_text(encoding="utf-8-sig"))
        if not isinstance(obj, dict) or not isinstance(obj.get("blocks"), dict):
            raise ValueError("missing 'blocks' object")
        return dict(obj["blocks"])
    except (OSError, ValueError) as exc:
        if strict:
            raise ValueError(f"Malformed zh_cache.json ({cache_path}): {exc}") from exc
        return {}


def _cache_zh_value(cache: dict[str, Any], h: str) -> str:
    ent = cache.get(h)
    return str(ent.get("zh") or "").strip() if isinstance(ent, dict) else (str(ent).strip() if isinstance(ent, str) else "")


def _format_span(raw_en: str, zh_raw: str | None, fmt: str, *, bilingual: bool, safe_macros: set[str], quiet_pending: bool = False) -> str:
    if not zh_raw:
        return ((_QUIET_TAG if quiet_pending else _PENDING_TAG) + raw_en) if fmt in ("block", "caption") else raw_en
    zh = _sanitize_zh_tex(zh_raw, safe_macros=safe_macros, allow_markup=True)
    zh += "".join(lbl for lbl in _LABEL_RE.findall(raw_en) if lbl not in zh)
    if not bilingual:
        return zh
    en = _LABEL_RE.sub("", raw_en).strip()
    if fmt == "title":
        return rf"{zh}\\[0.3em]{{\large\normalfont\ergray{{{en}}}}}"
    if fmt == "heading":
        return rf"{zh}\texorpdfstring{{\ {{\small\normalfont\ergray{{({en})}}}}}}{{}}"
    if fmt == "paragraph":
        return rf"{zh}\ {{\small\normalfont\ergray{{({en})}}}}"
    if fmt == "caption":
        return rf"{zh}\ {{\footnotesize\ergray{{({en})}}}}"
    return f"{zh}\n\\begin{{easyreaden}}\n{en}\n\\end{{easyreaden}}"


def _rewrite_floats_and_images(
    tex: str, *, search_roots: list[Path], allowed_roots: list[Path], stage_dir: Path | None, verb_stash: list[str], found_assets: set[Path] | None = None
) -> tuple[str, int]:
    work = re.sub(r"\\twocolumn(?![A-Za-z@])", "", re.sub(r"\\(begin|end)\{(figure|table)\*\}", r"\\\1{\2}", tex))
    missing, idx = 0, 0

    def _img_repl(m: re.Match[str]) -> str:
        nonlocal missing, idx
        opts, ref = (m.group(1) or "").strip(), m.group(2).strip().strip('"').strip("'")
        chosen: Path | None = None
        if _is_safe_rel(ref):
            cands = [
                c for r in search_roots for p in (r / ref,)
                for c in (p, *(Path(f"{p}{e}") for e in _IMG_EXTS), *((p.with_suffix(e) for e in _IMG_EXTS) if p.suffix.lower() in _IMG_EXTS else ()))
            ]
            chosen = next((c for c in cands if _is_within(c, allowed_roots) and c.is_file()), None)
        if chosen is None:
            missing += 1
            lbl = re.sub(r"[^A-Za-z0-9._/-]", "", Path(ref).name or "asset").replace("_", r"\_")
            return rf"\fbox{{\parbox{{0.85\linewidth}}{{\centering\small\color{{gray}}[图件缺失或路径受限: \texttt{{{lbl}}}]}}}}"
        if found_assets is not None:
            found_assets.add(chosen.resolve())
        if not re.search(r"\b(?:width|height|scale)\s*=", opts):
            opts = (opts + "," if opts else "") + r"width=0.92\linewidth,height=0.68\textheight,keepaspectratio"
        if stage_dir is not None:
            (stage_dir / "assets").mkdir(exist_ok=True)
            dst = stage_dir / "assets" / f"fig_{idx}{chosen.suffix.lower()}"
            idx += 1
            shutil.copy2(chosen, dst)
            return f"\\includegraphics[{opts}]{{assets/{dst.name}}}"
        return f"\\includegraphics[{opts}]{{{ref}}}"

    return _unmask_verb(_IMG_CMD_RE.sub(_img_repl, work), verb_stash, "RDSVBLK"), missing


def _render_easyread_tex(
    en_doc: dict[str, Any], *, cache: dict[str, dict[str, str]], title_override: str = "", bilingual: bool = False, quiet_pending: bool = False, bib_files: list[Path] = ()
) -> tuple[str, dict[str, int]]:
    bm, m0, m1, sm, translated, pending = en_doc["bib_map"], en_doc["m0"], en_doc["m1"], set(en_doc["m0"]), 0, 0

    def _lookup(raw_en: str) -> str | None:
        nonlocal translated, pending
        zh = _cache_zh_value(cache, _block_hash(raw_en, bib_map=bm, m0=m0, m1=m1))
        if zh:
            translated += 1
        else:
            pending += 1
        return zh or None

    t_raw = en_doc["title_raw"]
    t_tex = (
        _sanitize_zh_tex(title_override, safe_macros=sm, allow_markup=False) if title_override
        else (_format_span(t_raw, _lookup(t_raw), "title", bilingual=bilingual, safe_macros=sm, quiet_pending=quiet_pending) if t_raw else "")
    )
    body, parts, cur = en_doc["body"], [], 0
    for sp in en_doc["spans"]:
        if sp["fmt"] == "heading" and sp["cmd_start"] >= cur:
            zh_h = _lookup(sp["raw"])
            full = _format_span(sp["raw"], zh_h, "heading", bilingual=bilingual, safe_macros=sm, quiet_pending=quiet_pending)
            sc = re.sub(r"\\\\(?:\[[^\]]*\])?", " ", _LABEL_RE.sub("", _sanitize_zh_tex(zh_h, safe_macros=sm, allow_markup=True) if zh_h else sp["raw"])).strip()
            opt = "" if sp["cmd"].endswith("*") else (f"[{{{sc}}}]" if "]" in sc else f"[{sc}]")
            parts.extend([body[cur : sp["cmd_start"]], f"{sp['cmd']}{opt}{{{full}}}"])
            cur = sp["cmd_end"]
        elif sp["start"] >= cur:
            parts.extend([body[cur : sp["start"]], _format_span(sp["raw"], _lookup(sp["raw"]), sp["fmt"], bilingual=bilingual, safe_macros=sm, quiet_pending=quiet_pending)])
            cur = sp["end"]
    out_body = ("\\maketitle\n" if (t_tex and not re.search(r"\\maketitle(?![A-Za-z@])", body)) else "") + "".join([*parts, body[cur:]])
    out_body = re.sub(r"\\resizebox(?![A-Za-z@])\s*\{\s*\\(?:columnwidth|linewidth|textwidth)\s*\}\s*\{\s*!\s*\}", r"\\adjustbox{max width=\\textwidth}", out_body)
    if not en_doc["is_biblatex"]:
        out_body = re.sub(r"\\bibliographystyle(?![A-Za-z@])\s*\{[^{}]*\}", "", out_body)
        if re.search(r"\\bibliography(?![A-Za-z@])\s*\{[^{}]*\}", out_body):
            out_body = re.sub(r"(\\bibliography(?![A-Za-z@])\s*\{[^{}]*\})", r"\\bibliographystyle{plainnat}\n\1", out_body, count=1)
        elif bib_files and tex_parse.cite_keys(out_body):
            out_body += f"\n\\bibliographystyle{{plainnat}}\n\\bibliography{{{','.join(p.stem for p in bib_files)}}}\n"
    pkg_haystack = out_body + "".join(en_doc["verb_stash"])
    opt_pkgs = [f"\\usepackage{{{p}}}" for ks, p in _OPT_PKGS if any(k in pkg_haystack for k in ks)] + (en_doc["tikz_libs"] if "tikzpicture" in pkg_haystack else [])
    if any(k in pkg_haystack for k in ("\\begin{algorithmic}", "\\State", "\\STATE")):
        opt_pkgs.append("\\usepackage{algorithmic}" if ("\\STATE" in pkg_haystack and "\\State" not in pkg_haystack) else "\\usepackage{algpseudocode}")
    bib_pre = [r"\usepackage[backend=biber]{biblatex}", *(f"\\addbibresource{{{p.name}}}" for p in bib_files)] if en_doc["is_biblatex"] else [r"\usepackage[round]{natbib}"]
    row_cols = [f"\\providecolor{{{c}}}{{gray}}{{0.94}}" for c in dict.fromkeys(re.findall(r"\\(?:row|cell)color(?:\[[^\]]*\])?\{([A-Za-z][A-Za-z0-9_-]*)\}", out_body))]
    auth = (("\\def\\AND{\\\\}" if "\\AND" in en_doc["author_raw"] else "") + en_doc["author_raw"]) if en_doc["author_raw"] else ""
    lines = [
        _PRE_HEAD, *opt_pkgs, *bib_pre, _PRE_TAIL, *en_doc["safe_defs"], *row_cols, *([f"\\title{{{t_tex}}}"] if t_tex else []),
        f"\\author{{{auth}}}", f"\\date{{{en_doc['date_raw']}}}" if en_doc["date_raw"] else r"\date{}",
        r"\begin{document}", out_body.strip(), r"\end{document}", "",
    ]
    return "\n".join(lines), {"sections": en_doc["counts"]["sec"], "figures": en_doc["counts"]["figure"], "tables": en_doc["counts"]["table"], "translated": translated, "pending": pending}


def _extract_tex_error(log_path: Path, fallback: str) -> str:
    for txt in (log_path.read_text(encoding="utf-8", errors="replace") if log_path.is_file() else "", fallback):
        lines = txt.splitlines()
        idx = next((i for i, ln in enumerate(lines) if ln.startswith("!")), None)
        if idx is not None:
            return "\n".join(lines[max(0, idx - 3) : min(len(lines), idx + 12)])
    return fallback[-1200:]


def _compile_in_sandbox(
    tex_src: str, *, search_roots: list[Path], allowed_roots: list[Path], bib_files: list[Path], is_biblatex: bool, verb_stash: list[str], out_pdf: Path
) -> tuple[bool, str]:
    if shutil.which("xelatex") is None:
        return False, "xelatex not found on PATH (pass --no-compile to emit Easy-Read .tex only)"
    cands = [Path(tempfile.gettempdir()), (Path(os.environ["SystemRoot"]) / "Temp") if (os.name == "nt" and os.environ.get("SystemRoot")) else Path("/tmp")]
    tmp_base = next((str(c) for c in cands if c.is_dir() and c.as_posix().isascii() and os.access(c, os.W_OK)), None)
    if tmp_base is None:
        return False, "No writable ASCII temp directory available for xelatex sandbox"
    env = {**os.environ, "openin_any": "p", "openout_any": "p"}
    with tempfile.TemporaryDirectory(prefix="rds_er_", dir=tmp_base) as td:
        work = Path(td)
        staged, _ = _rewrite_floats_and_images(tex_src, search_roots=search_roots, allowed_roots=allowed_roots, stage_dir=work, verb_stash=verb_stash)
        sb = [f"bib_{i}" for i, bp in enumerate(bib_files) if shutil.copy2(bp, work / f"bib_{i}.bib")]
        if sb:
            if is_biblatex:
                staged = re.sub(r"\\addbibresource(?![A-Za-z@])\s*(?:\[[^\]]*\])?\s*\{[^{}]*\}", "", staged).replace(
                    r"\begin{document}", "".join(f"\\addbibresource{{{s}.bib}}\n" for s in sb) + r"\begin{document}", 1
                )
            else:
                staged = re.sub(r"\\bibliography(?![A-Za-z@])\s*\{[^{}]*\}", rf"\\bibliography{{{','.join(sb)}}}", staged)
        (work / "paper.tex").write_text(staged, encoding="utf-8")

        def _run(cmd: list[str]) -> tuple[int, str]:
            try:
                r = subprocess.run(cmd, cwd=td, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
                return r.returncode, (r.stdout or r.stderr)
            except subprocess.TimeoutExpired:
                return 124, f"{cmd[0]} timed out after 120s"

        xe = ["xelatex", "-no-shell-escape", "-interaction=nonstopmode", "-halt-on-error", "paper.tex"]
        r1 = _run(xe)
        if r1[0] != 0:
            return False, r1[1] if r1[0] == 124 else _extract_tex_error(work / "paper.log", r1[1])
        aux = (work / "paper.aux").read_text(encoding="utf-8", errors="replace") if (work / "paper.aux").is_file() else ""
        bib_tool = "biber" if (is_biblatex and (work / "paper.bcf").is_file()) else ("bibtex" if ((not is_biblatex) and r"\bibdata" in aux and r"\citation" in aux) else None)
        if bib_tool:
            if not sb:
                return False, f"Missing .bib file referenced by bibliography ({bib_tool} cannot resolve citations)"
            if shutil.which(bib_tool) is None:
                return False, f"{bib_tool} not found on PATH (required to resolve citations)"
            br = _run([bib_tool, "paper"])
            if br[0] != 0:
                return False, f"{bib_tool} failed (rc={br[0]}): {br[1][-800:]}"
        for _ in range(2 if bib_tool else 1):
            rn = _run(xe)
            if rn[0] != 0:
                return False, rn[1] if rn[0] == 124 else _extract_tex_error(work / "paper.log", rn[1])
        if not (work / "paper.pdf").is_file() or (work / "paper.pdf").stat().st_size == 0:
            return False, "xelatex exited 0 but paper.pdf was not created"
        out_pdf.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".er_pdf_", dir=str(out_pdf.parent))
        os.close(fd)
        try:
            shutil.copy2(work / "paper.pdf", tmp)
            os.replace(tmp, out_pdf)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        return True, ""


def _load_project(en_source: Path, *, paper_root: Path | None = None, bib_path: Path | None = None) -> dict[str, Any]:
    root = (paper_root or (en_source if en_source.is_dir() else en_source.parent)).resolve()
    allowed = [root] if _is_within(en_source, [root]) else [root, en_source.parent.resolve()]
    loaded: set[Path] = set()
    missing_inputs: list[str] = []
    en_tex = _load_tex(en_source, root_dir=root, loaded=loaded, missing_inputs=missing_inputs)
    bib_files, bib_map = _load_bibs(en_tex, list(dict.fromkeys([en_source.parent.resolve(), root])), allowed, explicit_bib=bib_path)
    gp_dirs = [
        cand for gpm in re.finditer(r"\\graphicspath\s*\{((?:\{[^{}]*\}\s*)+)\}", en_tex)
        for dm in re.finditer(r"\{([^{}]+)\}", gpm.group(1)) for base in (en_source.parent.resolve(), root)
        if (cand := (base / dm.group(1).strip()).resolve()).is_dir() and _is_within(cand, allowed)
    ]
    return {
        "root": root, "allowed": allowed, "bib_files": bib_files, "bib_map": bib_map, "en_doc": _parse_document(en_tex, bib_map=bib_map),
        "missing_inputs": missing_inputs, "protected": loaded | ({en_source.resolve()} if en_source.is_file() else set()) | {bp.resolve() for bp in bib_files},
        "search": list(dict.fromkeys([p for p in (root, en_source.parent, *gp_dirs, root / "figures", root / "figs", root / "images") if p.exists()])),
    }


def _auth_root_in(d: Path, en_res: Path, *, include_latex: bool = False) -> Path | None:
    if (cfg_c := tex_parse.resolve_cfg_main_tex(d)) is not None and _is_within(cfg_c, [d]):
        return cfg_c
    names = ("main_en.tex", "main.tex", "paper_en.tex", "paper.tex", "manuscript.tex") + (("latex/main_en.tex", "latex/main.tex") if include_latex else ())
    for n in names:
        c = d / n
        if c.is_file() and _is_within(c, [d]) and tex_parse._is_doc_root(raw := c.read_text(encoding="utf-8-sig", errors="replace")) and "\\newenvironment{easyreaden}" not in raw:
            return c.resolve()
    for p in sorted(d.glob("*.tex")):
        if not (p.is_file() and p.resolve() != en_res and _is_within(p, [d]) and not p.name.lower().endswith(("_zh.tex", "-zh.tex"))):
            continue
        if tex_parse._is_doc_root(raw := p.read_text(encoding="utf-8-sig", errors="replace")) and "\\newenvironment{easyreaden}" not in raw:
            loaded: set[Path] = set()
            _load_tex(p, root_dir=d, loaded=loaded)
            if en_res in loaded or (en_res.parent != d.resolve() and _INPUT_RE.search(tex_parse.strip_tex_comments(raw))):
                return p.resolve()
    return None


def _check_zh_integrity(en_src: str, zh: str) -> str | None:
    z, e = _VERB_ANY_RE.sub("", zh), _VERB_ANY_RE.sub("", en_src)
    bad_math = (
        len(re.findall(r"(?<!\\)(?:\\\\)*\$\$", z)) % 2
        or len(re.findall(r"(?<!\\)(?:\\\\)*\$", re.sub(r"(?<!\\)(?:\\\\)*\$\$", "", z))) % 2
        or len(re.findall(r"(?<!\\)(?:\\\\)*\\\(", z)) != len(re.findall(r"(?<!\\)(?:\\\\)*\\\)", z))
        or len(re.findall(r"(?<!\\)(?:\\\\)*\\\[", z)) != len(re.findall(r"(?<!\\)(?:\\\\)*\\\]", z))
    )
    if bad_math:
        return "unbalanced math delimiters"
    z_safe = " ".join(m.group(0) for m in _SAFE_REF_RE.finditer(z))
    if miss_c := sorted(set(tex_parse.cite_keys(e)) - set(tex_parse.cite_keys(z_safe))):
        return f"dropped cite keys: {','.join(miss_c)}"
    miss_r = sorted(
        {k.strip() for m in _REF_KEY_RE.finditer(e) for k in m.group(1).split(",") if k.strip()}
        - {k.strip() for m in _REF_KEY_RE.finditer(z_safe) for k in m.group(1).split(",") if k.strip()}
    )
    return f"dropped ref keys: {','.join(miss_r)}" if miss_r else None


def _parse_zh_input(src: Path) -> list[dict[str, str]]:
    if src.is_dir() or src.suffix.lower() == ".md":
        items: list[dict[str, str]] = []
        for fp in (sorted(src.glob("*.md")) if src.is_dir() else [src]):
            txt = fp.read_text(encoding="utf-8-sig")
            ms = list(_MD_BLK_RE.finditer(txt))
            for i, m in enumerate(ms):
                body = re.sub(r"<!--[\s\S]*?-->", "", txt[m.end() : (ms[i + 1].start() if i + 1 < len(ms) else len(txt))]).strip()
                if body:
                    items.append({"hash": m.group(1), "kind": m.group(2), "zh": body})
        return items
    raw = json.loads(src.read_text(encoding="utf-8-sig"))
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict) and isinstance(raw.get("pending"), list):
        return raw["pending"]
    if isinstance(raw, dict):
        src_map = raw["blocks"] if isinstance(raw.get("blocks"), dict) else raw
        return [{"hash": k, "zh": v.get("zh") if isinstance(v, dict) else (v if isinstance(v, str) else "")} for k, v in src_map.items()]
    return []


def _export_pending_out(
    dest: Path, pending: list[dict[str, str]], cache: dict[str, Any], live_h: set[str], cache_p: Path, chunk_chars: int, protected: set[Path]
) -> str | None:
    stale = [
        (str(v.get("en") or v.get("en_preview") or "")[:600], _cache_zh_value(cache, h))
        for h, v in cache.items()
        if h not in live_h and isinstance(v, dict) and _cache_zh_value(cache, h) and (v.get("en") or v.get("en_preview"))
    ]
    for u in pending:
        if stale and (se := u["en"][:600]):
            best = max(((difflib.SequenceMatcher(None, se, oe).ratio(), ozh) for oe, ozh in stale if 0.5 <= len(se) / max(1, len(oe)) <= 2.0), default=(0.0, ""))
            if best[0] >= 0.75:
                u["fuzzy_zh"] = best[1]
    is_dir = (str(dest) != "-") and (dest.is_dir() or (chunk_chars > 0) or (not dest.exists() and dest.suffix == ""))
    if is_dir or (str(dest) != "-" and dest.suffix.lower() == ".md"):
        def _fmt(blks: list[dict[str, str]]) -> str:
            out_b = [
                f"<!-- RDS_BLOCK hash={u['hash']} kind={u['kind']} -->\n"
                + (f"<!-- FUZZY_ZH: {u['fuzzy_zh'].replace('-->', '-- >').replace(chr(10), ' ')} -->\n" if u.get("fuzzy_zh") else "")
                + u["en"]
                for u in blks
            ]
            return "\n\n".join(out_b) + ("\n" if blks else "")

        if not is_dir:
            _check_safe_output(dest, protected)
            _fs.atomic_write_text(dest, _fmt(pending))
            return None
        out_d = dest.with_suffix("") if dest.suffix.lower() == ".md" else dest
        _check_safe_output(out_d, protected)
        lim, chunks, cur, csz = (chunk_chars or 8000), [], [], 0
        for u in pending:
            if cur and csz + len(u["en"]) > lim:
                chunks.append(cur)
                cur, csz = [], 0
            cur.append(u)
            csz += len(u["en"])
        for idx, grp in enumerate(chunks + ([cur] if cur else ([[]] if not chunks else [])), 1):
            fp = out_d / f"chunk_{idx:02d}.md"
            _check_safe_output(fp, protected)
            _fs.atomic_write_text(fp, _fmt(grp))
        return None
    txt = json.dumps({"pending_count": len(pending), "cache_path": str(cache_p), "pending": pending}, ensure_ascii=False, indent=2) + "\n"
    if str(dest) == "-":
        return txt
    _check_safe_output(dest, protected)
    _fs.atomic_write_text(dest, txt)
    return None


def build_easyread_pdf(
    en_source: Path, *, out_pdf: Path | None = None, out_dir: Path | None = None, paper_root: Path | None = None,
    title_override: str = "", cache_path: Path | None = None, bib_path: Path | None = None,
    bilingual: bool = False, quiet_pending: bool = False, compile_pdf: bool = True, emit_tex: Path | bool | None = None,
) -> dict[str, Any]:
    """Build single-column Easy-Read `ctexart` Chinese PDF (and optional `.tex`) from single-source EN LaTeX."""
    ctx = _load_project(en_source, paper_root=paper_root, bib_path=bib_path)
    root, en_doc, bib_files, bib_map = ctx["root"], ctx["en_doc"], ctx["bib_files"], ctx["bib_map"]
    cache_p = cache_path or (root / "zh_cache.json")
    raw_out = out_pdf or ((out_dir or (root / "_easyread")) / f"{en_source.stem if en_source.is_file() else (root.name or 'paper')}_ZH_EasyRead.pdf")
    target_pdf, emit_tex = (raw_out.with_suffix(".pdf"), raw_out if emit_tex is None else emit_tex) if raw_out.suffix.lower() == ".tex" else (raw_out, emit_tex)
    auto_tex = emit_tex in (None, True) or str(emit_tex) == "AUTO"
    tex_dest = (target_pdf.with_suffix(".tex") if auto_tex else emit_tex) if (not compile_pdf or (emit_tex is not None and emit_tex is not False)) else None
    raw_tex, stats = _render_easyread_tex(en_doc, cache=_load_zh_cache(cache_p), title_override=title_override, bilingual=bilingual, quiet_pending=quiet_pending, bib_files=bib_files)
    found_assets: set[Path] = set()
    clean_tex, missing = _rewrite_floats_and_images(raw_tex, search_roots=ctx["search"], allowed_roots=ctx["allowed"], stage_dir=None, verb_stash=en_doc["verb_stash"], found_assets=found_assets)
    protected = ctx["protected"] | found_assets | ({cache_p.resolve()} if cache_p.exists() else set())
    dscope = root if (out_pdf is None and out_dir is None) else None
    for dest, scope in ((raw_out, dscope), (target_pdf, dscope), (tex_dest, dscope if auto_tex else None)):
        if dest is not None:
            _check_safe_output(dest, protected, must_stay_in=scope)
    if tex_dest is not None:
        _fs.atomic_write_text(tex_dest, clean_tex)
    compiled, err = (
        _compile_in_sandbox(raw_tex, search_roots=ctx["search"], allowed_roots=ctx["allowed"], bib_files=bib_files, is_biblatex=en_doc["is_biblatex"], verb_stash=en_doc["verb_stash"], out_pdf=target_pdf)
        if compile_pdf else (False, "")
    )
    return {
        "ok": compiled if compile_pdf else True, "mode": "easyread_pdf", "compiled": compiled,
        "out_pdf": str(target_pdf), "out_tex": str(tex_dest) if tex_dest else None,
        "sections": stats["sections"], "translated_blocks": stats["translated"], "pending_blocks": stats["pending"],
        "figures": stats["figures"], "tables": stats["tables"], "missing_assets": missing, "bib_entries": len(bib_map),
        "bytes": target_pdf.stat().st_size if (compiled and target_pdf.is_file()) else len(clean_tex.encode("utf-8")),
        **({"error": err} if err else {}),
    }


def run_cli(
    target: Path, *, en: Path | None = None, bib: Path | None = None, cache: Path | None = None,
    apply_zh: Path | None = None, export_pending: Path | None = None, prune_cache: bool = False,
    chunk_chars: int = 0, out: Path | None = None, out_dir: Path | None = None, title: str = "",
    bilingual: bool = False, quiet_pending: bool = False, compile_pdf: bool = True, emit_tex: Path | bool | None = None,
) -> tuple[int, dict[str, Any]]:
    """Programmatic CLI action handler for `rds.doc.cli` (`rds bilingual`)."""
    paper_root, _, en_src = discover_bilingual_sources(target, en_path=en)
    cache_p = cache or (paper_root / "zh_cache.json")
    cscope = paper_root if cache is None else None
    rejected: list[dict[str, str]] = []
    if apply_zh is not None or export_pending is not None or prune_cache:
        ctx, found_assets = _load_project(en_src, paper_root=paper_root, bib_path=bib), set()
        _rewrite_floats_and_images(ctx["en_doc"]["body"], search_roots=ctx["search"], allowed_roots=ctx["allowed"], stage_dir=None, verb_stash=ctx["en_doc"]["verb_stash"], found_assets=found_assets)
        protected, en_units = ctx["protected"] | found_assets, collect_translatable_units(ctx["en_doc"])
        en_by_hash, live_h = {u["hash"]: u["en"] for u in en_units}, {u["hash"] for u in en_units}
        if prune_cache:
            if not en_src.is_file() or not ctx["en_doc"].get("has_begin_document"):
                raise ValueError("Refusing --prune-cache on partial source without \\begin{document} (pass full main .tex)")
            if ctx["missing_inputs"]:
                raise ValueError("Refusing --prune-cache with unresolved \\input/\\include: " + ", ".join(ctx["missing_inputs"][:5]))
            en_res = en_src.resolve()
            for d, inc_l in ((paper_root.resolve(), True), (cache_p.resolve().parent, True), *((a, False) for a in en_res.parent.parents[:2])):
                if (ar := _auth_root_in(d, en_res, include_latex=inc_l)) is not None and ar != en_res:
                    raise ValueError(f"Refusing --prune-cache on non-authoritative source {en_src.name} (authoritative root: {ar})")
    if apply_zh is not None:
        _check_safe_output(cache_p, protected, must_stay_in=cscope)
        zcache, is_md_in = _load_zh_cache(cache_p, strict=True), (apply_zh.is_dir() or apply_zh.suffix.lower() == ".md")
        for it in _parse_zh_input(apply_zh):
            if not isinstance(it, dict):
                rejected.append({"hash": "", "reason": "non-dict item"})
                continue
            h, zh = str(it.get("hash") or "").strip(), str(it.get("zh") or "").strip()
            if not h or not zh or (is_md_in and h in en_by_hash and zh == en_by_hash[h].strip()):
                continue
            if h not in en_by_hash:
                rejected.append({"hash": h, "reason": "unknown hash"})
                continue
            en_snip = en_by_hash[h]
            if err := _check_zh_integrity(en_snip, zh):
                rejected.append({"hash": h, "reason": err})
                continue
            zcache[h] = {"zh": zh, **({"en": en_snip[:600]} if en_snip else {})}
        _check_safe_output(cache_p, protected, must_stay_in=cscope)
        _fs.atomic_write_json(cache_p, {"schema": "rds_bilingual_cache_v1", "blocks": zcache})
    if export_pending is not None:
        zcache, seen_h = _load_zh_cache(cache_p), set()
        pending = [u for u in en_units if not _cache_zh_value(zcache, u["hash"]) and not (u["hash"] in seen_h or seen_h.add(u["hash"]))]
        stdout_json = _export_pending_out(export_pending, pending, zcache, live_h, cache_p, chunk_chars, protected | ({cache_p.resolve()} if cache_p.exists() else set()))
        if not prune_cache:
            return 0, {"ok": True, "exported": len(pending), **({"stdout": stdout_json} if stdout_json else {})}
    if prune_cache:
        if cache_p.is_file():
            pruned = {k: v for k, v in _load_zh_cache(cache_p, strict=True).items() if k in live_h}
            _check_safe_output(cache_p, protected, must_stay_in=cscope)
            _fs.atomic_write_json(cache_p, {"schema": "rds_bilingual_cache_v1", "blocks": pruned})
        if export_pending is not None:
            return 0, {"ok": True, "pruned": True}
    res = build_easyread_pdf(
        en_src, out_pdf=out, out_dir=out_dir, paper_root=paper_root, title_override=title,
        cache_path=cache_p, bib_path=bib, bilingual=bilingual, quiet_pending=quiet_pending,
        compile_pdf=compile_pdf, emit_tex=emit_tex,
    )
    if rejected:
        res["rejected_translations"] = rejected
    return (0 if res["ok"] else 2), res


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="bilingual_html", description="Build bilingual / Chinese easy-read PDF.")
    ap.add_argument("target", nargs="?", type=Path, default=Path("."))
    ap.add_argument("--en", type=Path, default=None)
    ap.add_argument("--bib", type=Path, default=None)
    ap.add_argument("--cache", type=Path, default=None)
    ap.add_argument("--apply-zh", type=Path, default=None)
    ap.add_argument("--export-pending", type=Path, default=None)
    ap.add_argument("--prune-cache", action="store_true")
    ap.add_argument("--chunk-chars", type=int, default=0)
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--out-dir", type=Path, default=None)
    ap.add_argument("--title", default="")
    ap.add_argument("--bilingual", action="store_true")
    ap.add_argument("--quiet-pending", action="store_true")
    ap.add_argument("--no-pdf", "--no-compile", dest="compile_pdf", action="store_false")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--emit-tex", type=Path, default=None)
    args = ap.parse_args(argv)
    try:
        rc, payload = run_cli(
            args.target, en=args.en, bib=args.bib, cache=args.cache, apply_zh=args.apply_zh,
            export_pending=args.export_pending, prune_cache=args.prune_cache, chunk_chars=args.chunk_chars,
            out=args.out, out_dir=args.out_dir, title=args.title, bilingual=args.bilingual,
            quiet_pending=args.quiet_pending, compile_pdf=args.compile_pdf, emit_tex=args.emit_tex,
        )
    except (OSError, ValueError) as exc:
        print(f"bilingual_html: {exc}", file=sys.stderr)
        return 2
    if rej := payload.get("rejected_translations"):
        print("bilingual_html: rejected " + "; ".join(f"{r.get('hash')}: {r.get('reason')}" for r in rej), file=sys.stderr)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return int(rc)
