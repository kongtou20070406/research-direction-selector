"""Check LaTeX theory, cross-file symbol collisions, Lean/AST bindings, and claim framing (0 LLM tokens)."""

import argparse
import ast
from bisect import bisect_right
import json
import os
from os import walk
from os.path import normpath
from pathlib import Path
import re
import shutil
import subprocess
import sys
from types import SimpleNamespace

sys.dont_write_bytecode = True
_SCRIPTS = str(Path(__file__).resolve().parent)
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)
from latex_text import _group, _skip_options, latex_to_text

CHECKS = (
    "intuition", "symbol_budget", "proof_sketch", "method_equations",
    "abstract_lead", "lean_bindings", "zh_glossary", "defensive_hedge",
    "abstract_budget", "title_alignment", "table_cell_budget", "unexplained_shorthand",
    "section_separation", "empty_theorem_body", "symbol_aliases", "symbol_collision",
    "verbatim_algorithm", "single_tex_source",
)
NON_CODE = re.compile(
    r"(?<!\\)(?P<escapes>(?:\\\\)*)%[^\n]*|\\begin\{(?P<literal>verbatim\*?|Verbatim\*?|lstlisting|minted)\}(?P<contents>.*?)\\end\{(?P=literal)\}",
    re.S,
)
INPUT = re.compile(r"\\(?:input|include)\s*\{([^{}]+)\}")
THEOREM = re.compile(r"\\begin\{(theorem|proposition)\*?\}(?:\s*\[[^\]]*\])?(.*?)\\end\{\1\*?\}", re.S)
THEOREM_BODY = re.compile(THEOREM.pattern.replace("theorem|proposition", "theorem|proposition|lemma"), re.S)
PROOF = re.compile(r"\\begin\{proof\*?\}(?:\s*\[[^\]]*\])?(.*?)\\end\{proof\*?\}", re.S)
ROW_ENVS = {"align", "alignat", "flalign", "gather", "eqnarray"}
DISPLAY_ENVS = "|".join(sorted(ROW_ENVS | {"equation", "multline", "displaymath"}))
DISPLAY_PATTERN = r"\\begin\{(?P<environment>(?:" + DISPLAY_ENVS + r")\*?)\}(?P<body>.*?)\\end\{(?P=environment)\}|\\\[.*?\\\]|(?<!\\)\$\$.*?(?<!\\)\$\$"
DISPLAY = re.compile(DISPLAY_PATTERN, re.S)
MATH = re.compile(DISPLAY_PATTERN + r"|\\\(.*?\\\)|(?<![\\$])\$(?!\$).*?(?<!\\)\$", re.S)
PROSE_COMMAND = re.compile(r"\\(?:begin|end|label|cite\w*|ref|eqref|cref|Cref|autoref|url|includegraphics)\*?(?:\s*\[[^\]]*\]){0,2}\s*\{[^{}]*\}|\\[a-zA-Z]+\*?|[{}]")
SECTION = re.compile(
    r"\\(?P<abstract>begin|end)\{abstract\}|(?P<appendix>\\appendix\b|\\begin\{appendices\})"
    r"|\\(?P<level>(?:sub){0,2}section)\b\*?(?:\s*\[[^\]]*\])?\s*\{(?P<title>(?:[^{}]|\{[^{}]*\})*)\}"
)
HEADINGS = {
    "excluded": re.compile(r"\b(?:discussion|limitations?|append(?:ix|ices)|supplement\w*)\b|讨论|局限|局限性|附录|补充材料", re.I),
    "abstract": re.compile(r"\babstract\b|摘要", re.I),
    "intro": re.compile(r"\bintro(?:duction)?\b|引言|绪论", re.I),
    "method": re.compile(r"\bmethod(?:s|ology)?\b|方法", re.I),
    "experiments": re.compile(r"\b(?:experiments?|results?|evaluation)\b|实验|结果|评测", re.I),
    "other": re.compile(r"\b(?:related work|conclusions?|references)\b|相关工作|结论", re.I),
}
HEDGES = (
    "merely a testbed", "only a diagnostic tool", "narrow conclusion", "only a preliminary attempt",
    "cannot conclude", "仅作为测试工具", "窄结论", "只能视为初步尝试", "尚不足以证明", "仅是初步探索",
)
HEDGE = re.compile("|".join(r"\b" + r"\s+".join(map(re.escape, p.split())) + r"\b" if p.isascii() else re.escape(p) for p in HEDGES), re.I)
HAN = re.compile(r"[\u3400-\u9fff]")
ITEM = re.compile(r"\\item\b(?:\s*\[[^\]]*\])?")
ABBREVIATION = re.compile(r"\b(?:e\.g\.|i\.e\.|et al\.|(?:Fig|Eq|Sec|Tab|Thm|Dr|vs)\.)", re.I)
SENTENCE_END = re.compile(r"[.!?]+(?=\s|$)|[。！？]+")
MATH_TOKEN = re.compile(r"\\(?:[a-zA-Z]+|.)|[^\W\d_]|[_^{}]")
MATH_TEXT = re.compile(r"\\(?:text|operatorname)\*?\s*\{(?:[^{}]|\{[^{}]*\})*\}")
OPERATORS = set(r"""
\frac \dfrac \tfrac \sqrt \left \right \middle \big \Big \bigg \Bigg \bigl \bigr \Bigl \Bigr \biggl \biggr \Biggl \Biggr \binom
\mathbb \mathcal \mathscr \mathfrak \mathbf \mathrm \mathsf \mathit \mathtt \bm \boldsymbol
\hat \widehat \bar \overline \underline \tilde \widetilde \vec \dot \ddot \overbrace \underbrace
\cdot \times \div \pm \mp \sum \prod \int \iint \oint \lim \log \ln \exp \sin \cos \tan \min \max \inf \sup \arg \det \ker \gcd \mod \bmod \pmod
\in \notin \subset \subseteq \supset \supseteq \cup \cap \setminus \wedge \vee \neg \le \leq \ge \geq \ne \neq \equiv \sim \simeq \approx \propto \cong
\to \gets \mapsto \rightarrow \leftarrow \leftrightarrow \Rightarrow \Leftarrow \Leftrightarrow \implies \iff \forall \exists \colon \mid \vert \Vert \lvert \rvert \lVert \rVert
\langle \rangle \ldots \cdots \dots \vdots \ddots \quad \qquad \enspace \displaystyle \textstyle \scriptstyle \scriptscriptstyle \phantom \hspace \vphantom \notag \nonumber \limits \nolimits
""".split())


def blank(value: str) -> str:
    return re.sub(r"[^\n]", " ", value)


def masked(pattern, text: str) -> str:
    return pattern.sub(lambda m: blank(m[0]), text)


def tex_code(text: str, *, keep_verbatim: bool = False) -> str:
    def clean(m):
        if m["escapes"] is not None:
            return m["escapes"] + blank(m[0][len(m["escapes"]):])
        if keep_verbatim and m["literal"].lower().startswith("verbatim"):
            s, e = m.span("contents")
            return text[m.start():s] + blank(m["contents"]) + text[e:m.end()]
        return blank(m[0])
    return NON_CODE.sub(clean, text)


def names(value):
    return [value] if isinstance(value, str) else value or []


def input_path(path: Path, target: str, sources) -> Path:
    t = Path(target)
    if t.suffix != ".tex":
        t = t.with_name(t.name + ".tex")
    for cand in (Path(normpath(path.parent / t)), Path(normpath(t))):
        if cand in sources:
            return cand
    return Path(normpath(path.parent / t))


def load_sources(paper: Path, cfg: dict, *, overrides=None) -> dict[Path, str]:
    """Read configured LaTeX files and their local inputs in declaration order."""
    paper, overrides, found = paper.resolve(), overrides or {}, {}
    main_tex = cfg.get("main_tex")
    if not cfg.get("sources") and main_tex and (paper / main_tex).is_file():
        found[Path(main_tex)] = None
    for pattern in [*names(cfg.get("sources") or ["sections_en/*.tex", "sections_zh/*.tex", "*.tex"]), *names(cfg.get("method_files"))]:
        p = Path(pattern)
        if p.is_absolute():
            p = p.relative_to(paper)
        for src in sorted(paper.glob(p.as_posix())):
            if src.is_file() and src.suffix == ".tex":
                found[src.relative_to(paper)] = None
    texts: dict[Path, str] = {}

    def load(rel: Path):
        abs_p = (paper / rel).resolve()
        if not abs_p.is_relative_to(paper):
            return
        rel = abs_p.relative_to(paper)
        if rel in texts or not abs_p.is_file():
            return
        texts[rel] = overrides[rel] if rel in overrides else abs_p.read_text(encoding="utf-8-sig")
        for m in INPUT.finditer(tex_code(texts[rel])):
            target = input_path(rel, m[1], found | texts)
            if not (paper / target).is_file():
                target = input_path(Path("."), m[1], {})
            load(target)

    for rel in found:
        load(rel)
    return texts


def heading(title: str):
    return next((k for k, pat in HEADINGS.items() if pat.search(title)), None)


def is_figure_source(path: Path, raw: str) -> bool:
    if path.stem.casefold().startswith(("fig", "tikz")) or any(part.casefold() == "figures" for part in path.parts[:-1]):
        return True
    text = tex_code(raw)
    return r"\begin{tikzpicture}" in text and not re.search(r"\\section\b", text)


class Document:
    """An input-expanded document with diagnostics mapped to the original files."""

    def __init__(self, paths, sources, inputs):
        self.offsets, self.segments, self.starts, parts, size = [], [], [], [], 0

        def append(path, start, end):
            nonlocal size
            if end > start:
                self.offsets.append(size)
                self.segments.append((path, start, sources[path]))
                val = sources[path][start:end]
                parts.append(val)
                size += len(val)

        def emit(path, stack):
            nonlocal size
            self.starts.append((size, path))
            start = 0
            for match, target in inputs[path]:
                if target not in sources or target in stack:
                    continue
                append(path, start, match.start())
                emit(target, {*stack, target})
                start = match.end()
            append(path, start, len(sources[path]))
            parts.append("\n\n")
            size += 2

        for path in paths:
            emit(path, {path})
        self.text = "".join(parts)

    def locate(self, offset: int):
        idx = max(0, bisect_right(self.offsets, offset) - 1)
        path, start, text = self.segments[idx]
        return path, text.count("\n", 0, start + offset - self.offsets[idx]) + 1


def documents(sources, *, keep_verbatim=False):
    code = {p: tex_code(t, keep_verbatim=keep_verbatim) for p, t in sources.items()}
    inputs = {p: [(m, input_path(p, m[1], code)) for m in INPUT.finditer(t)] for p, t in code.items()}
    referenced = {target for edges in inputs.values() for _, target in edges}
    groups: dict = {}
    for p, t in code.items():
        if p in referenced:
            continue
        is_main = bool(inputs[p]) or r"\begin{document}" in t
        groups.setdefault((p if is_main else p.parent, is_main), []).append(p)
    roots = groups.values() if groups else [[p] for p in code]
    return [Document(paths, code, inputs) for paths in roots]


def regions(document, cfg):
    method_files = names(cfg.get("method_files"))
    events = []
    for start, path in document.starts:
        stem = path.stem.lower()
        configured = stem.startswith("03_method") or any(path.match(pat) for pat in method_files)
        scope = "method" if configured else "intro" if stem.startswith("01_introduction") else heading(path.stem.replace("_", " "))
        events.append((start, "method_file" if configured else "file", scope))
    for m in SECTION.finditer(document.text):
        if m["appendix"]:
            events.append((m.start(), "appendix", "excluded"))
        elif m["abstract"]:
            events.append((m.end() if m["abstract"] == "begin" else m.start(),
                           "abstract" if m["abstract"] == "begin" else "end_abstract",
                           "abstract" if m["abstract"] == "begin" else None))
        else:
            events.append((m.start(), m["level"], heading(m["title"])))
    scopes, previous, scope, in_abstract, appendix = [], 0, None, False, len(document.text)
    file_scope = section_scope = None
    for offset, event, next_scope in sorted(events, key=lambda e: e[0]):
        if appendix < len(document.text):
            break
        if event in {"file", "method_file"}:
            file_scope = next_scope
            if in_abstract or next_scope is None:
                continue
        elif event == "section" and next_scope is None:
            next_scope = file_scope
        if event in {"subsection", "subsubsection"}:
            next_scope = "excluded" if next_scope == "excluded" else section_scope
        else:
            section_scope = next_scope
        if offset > previous:
            scopes.append((previous, offset, scope))
        previous, scope = offset, next_scope
        if event in {"abstract", "end_abstract"}:
            in_abstract = event == "abstract"
        if event == "appendix":
            appendix = offset
    scopes.append((previous, len(document.text), scope))
    return scopes, appendix


def prose(text: str) -> str:
    return masked(PROSE_COMMAND, masked(MATH, text))


def sentence_spans(text: str):
    start = 0
    for m in SENTENCE_END.finditer(masked(ABBREVIATION, text)):
        if re.search(r"[^\W\d_]", text[start:m.end()]):
            yield start, m.end(), True
        start = m.end()
    if re.search(r"[^\W\d_]", text[start:]):
        yield start, len(text), False


def has_intuition(prefix: str) -> bool:
    para = re.split(
        r"\n[ \t]*\n|\\par\b|\\(?:begin|end)\{(?:proof|theorem|proposition)\*?\}|\\(?:sub){0,2}section\b\*?(?:\s*\[[^\]]*\])?\s*\{[^{}]*\}",
        prefix.rstrip(),
    )[-1].strip()
    visible = prose(para)
    for start, end, completed in sentence_spans(visible):
        sent = visible[start:end]
        if not completed or (len(re.findall(r"[A-Za-z]+", sent)) < 3 and len(HAN.findall(sent)) < 4):
            continue
        orig = para[start:end].strip()
        if sum(len(m[0]) for m in MATH.finditer(orig)) < 0.35 * len(orig):
            return True
    return False


def theorem_symbols(body: str):
    active, nested = set(), 0
    for m in MATH.finditer(body):
        formula = re.sub(r"\\(?:begin|end|label|tag)\{[^{}]*\}", "", m["body"] if m["body"] is not None else m[0])
        depth, groups, pending = 0, [], False
        for token in MATH_TOKEN.findall(MATH_TEXT.sub("", formula)):
            if token in {"^", "_"}:
                pending, nested = True, max(nested, len(groups) + 1)
                continue
            if token == "{":
                depth += 1
                if pending:
                    groups.append(depth)
            elif token == "}":
                if groups and groups[-1] == depth:
                    groups.pop()
                depth -= 1
            elif token not in OPERATORS and token[-1].isalpha():
                active.add(token)
            pending = False
    return sorted(active), nested


def proof_length(body: str):
    parts = ITEM.split(body)
    counts = [sum(1 for _ in sentence_spans(prose(part))) for part in parts]
    return counts[0] + sum(max(1, c) for c in counts[1:]), len(list(DISPLAY.finditer(body)))


def numbered_rows(display) -> int:
    env = display["environment"]
    if env is None or env.endswith("*") or env == "displaymath":
        return 0
    body = display["body"]
    if env not in ROW_ENVS:
        return int(not re.search(r"\\(?:notag|nonumber)\b", body))
    body = re.sub(r"\\begin\{([^{}]+)\}.*?\\end\{\1\}", "<inner layout>", body, flags=re.S)
    return sum(bool(row.strip()) and not re.search(r"\\(?:notag|nonumber)\b", row) for row in re.split(r"\\\\(?:\s*\[[^\]]*\])?", body))


ABSTRACT_WORD = re.compile(r"[A-Za-z0-9]+(?:[-'/][A-Za-z0-9]+)*")
SCORE = re.compile(r"(?<![\w.])(?:\d+\.\d+(?:\s*\\?%)?|\d+\s*\\?%)")
PRECISE_SCORE = re.compile(r"(?<![\w.])\d+\.\d{3,}(?!\d)")
TABLE = re.compile(r"\\begin\{(table\*?)\}(.*?)\\end\{\1\}", re.S)
TABULAR = re.compile(r"\\begin\{(tabular\*?|tabularx|tabulary|longtable)\}")
CAPTION = re.compile(r"\\caption\b\*?")
SHORTHAND = re.compile(r"\bmode\s+[A-Z]\d+\b")
SHORTHAND_DEFINITION = re.compile(r"(?:[\w\u3400-\u9fff][ \t]*\(\s*(?P<inside>mode\s+[A-Z]\d+)\s*\)|(?P<before>mode\s+[A-Z]\d+)\s*\([^()\n]*[^()\s\d][^()\n]*\))")


def captions(text: str):
    for m in CAPTION.finditer(text):
        if arg := _group(text, _skip_options(text, m.end()), "{"):
            yield arg


def numeric_cells(text: str):
    for m in TABULAR.finditer(text):
        start = _skip_options(text, m.end())
        for _ in range(1 if m[1] in {"tabular", "longtable"} else 2):
            if arg := _group(text, start, "{"):
                start = _skip_options(text, arg[1])
        if (end := text.find(r"\end{" + m[1] + "}", start)) < 0:
            continue
        body = re.sub(r"\\(?:cmidrule|cline)(?:\([^)]*\))?\s*\{[^{}]*\}", "", text[start:end])
        cells = re.split(r"(?<!\\)&|\\\\(?:\s*\[[^\]]*\])?|\\tabularnewline\b", body)
        yield m.start(), sum(bool(re.search(r"(?<!\w)\d", latex_to_text(cell))) for cell in cells)


def check_structure(document, cfg, scopes, appendix, error, warn=None):
    warn = warn or error
    text = document.text
    introduction, abstract_regions = set(), []
    main_tables = list(TABLE.finditer(text, 0, appendix))
    for start, end, scope in scopes:
        region = text[start:end]
        if scope == "intro":
            introduction.update(PRECISE_SCORE.findall(region))
        elif scope == "abstract" and region.strip():
            if abstract_regions and abstract_regions[-1][1] == start:
                abstract_regions[-1] = (abstract_regions[-1][0], end)
            else:
                abstract_regions.append((start, end))
    emit_dec = error if "max_abstract_decimals" in cfg else warn
    for start, end in abstract_regions:
        region = text[start:end]
        visible = latex_to_text(region)
        loc = document.locate(start + len(region) - len(region.lstrip()))
        for count, limit, label, emit_fn in (
            (len(ABSTRACT_WORD.findall(visible)), cfg.get("max_abstract_words", 220), "EN words", error),
            (len(HAN.findall(visible)), cfg.get("max_abstract_zh_chars", 380), "ZH Han characters", error),
            (len(SCORE.findall(visible)), cfg.get("max_abstract_decimals", 6), "decimals/percentages", emit_dec),
        ):
            if count > limit:
                emit_fn("abstract_budget", *loc, f"{count} {label} exceeds {limit}")
        if len(overlap := sorted(set(PRECISE_SCORE.findall(visible)) & introduction)) >= 4:
            error("abstract_budget", *loc, "Abstract and Introduction repeat: " + ", ".join(overlap))

    main = cfg.get("main_tex")
    if cfg.get("title_pillars") and document.offsets and (not main or Path(main) == document.starts[0][1] or cfg.get("sources")):
        exp_tables = [t for t in main_tables if any(sc == "experiments" and s <= t.start() < e for s, e, sc in scopes)]
        tbl_caps = [[latex_to_text(body).casefold() for body, _ in captions(m[2])] for m in exp_tables]
        anchor = exp_tables[0].start() if exp_tables else document.offsets[0]
        for pillar in cfg["title_pillars"]:
            kws = [r"\s+".join(map(re.escape, kw.casefold().split())) for kw in pillar["keywords"]]
            count = sum(any(re.search(r"(?<![a-z0-9])(?:" + kw + r")(?![a-z0-9])", cap) for cap in caps for kw in kws) for caps in tbl_caps)
            if count < (minimum := pillar.get("min_tables", 1)):
                error("title_alignment", *document.locate(anchor), f"{pillar['name']}: {count} Experiments tables, requires {minimum}")

    limit = cfg.get("max_table_numeric_cells", 48)
    emit_table = error if "max_table_numeric_cells" in cfg else warn
    tables, cursor = [], 0
    for table in main_tables:
        tables.extend((cursor + off, cnt) for off, cnt in numeric_cells(text[cursor:table.start()]))
        tables.append((table.start(), sum(cnt for _, cnt in numeric_cells(table[2]))))
        cursor = table.end()
    tables.extend((cursor + off, cnt) for off, cnt in numeric_cells(text[cursor:appendix]))
    for off, cnt in tables:
        if cnt > limit:
            emit_table("table_cell_budget", *document.locate(off), f"{cnt} numeric cells exceeds {limit}")

    visible = prose(text)
    allowed = {" ".join(item.split()) for item in names(cfg.get("allowed_shorthands"))}
    defs = [(m.start(), " ".join((m["inside"] or m["before"]).split())) for m in SHORTHAND_DEFINITION.finditer(visible)]
    for m in SHORTHAND.finditer(visible):
        label = " ".join(m[0].split())
        if label not in allowed and label.split()[1] not in allowed and not any(n == label and abs(o - m.start()) <= 160 for o, n in defs):
            error("unexplained_shorthand", *document.locate(m.start()), f"define {label} at first use")

    for m in THEOREM_BODY.finditer(text):
        if not any(re.search(r"\w", mm["body"] if mm["body"] is not None else mm[0]) for mm in MATH.finditer(m[2])):
            error("empty_theorem_body", *document.locate(m.start()), f"{m[1]} needs a math expression")


def symbol_pattern(symbol: str):
    return re.compile(r"(?<![\w\\])" + r"\s*".join(map(re.escape, re.findall(r"\\[A-Za-z]+|[^\s]", symbol))) + r"(?![\w{])")


def check_section_separation(all_documents, sources, cfg, error):
    from paper_gate import norm_eq

    setups = [p for p in sources if p.stem.lower().startswith("02_setup")]
    methods = [p for p in sources if p.stem.lower().startswith("03_method")]
    if not (setups and methods):
        return
    doc_paths = [{p for _, p in d.starts} for d in all_documents]
    pairs = {m: [s for s in setups if s.parent == m.parent or any({s, m} <= ps for ps in doc_paths)] for m in methods}

    def equations(text):
        for m in DISPLAY.finditer(text):
            body = re.sub(r"(?<!\\)&|\\tag\*?\s*\{[^{}]*\}", "", m["body"] if m["body"] is not None else m[0][2:-2])
            yield norm_eq(body).removesuffix(r"\\"), text.count("\n", 0, m.start()) + 1

    setup_eqs = {}
    for p in dict.fromkeys(s for ms in pairs.values() for s in ms):
        text = tex_code(sources[p])
        setup_eqs[p] = {}
        for norm, ln in equations(text):
            setup_eqs[p].setdefault(norm, ln)
        for sym in names(cfg.get("method_only_symbols")):
            if m := symbol_pattern(sym).search(text):
                error("section_separation", p, text.count("\n", 0, m.start()) + 1, f"Method-only symbol {sym} appears in Setup")
    for p, matching in pairs.items():
        for norm, ln in equations(tex_code(sources[p])):
            if norm and (other := next((s for s in matching if norm in setup_eqs[s]), None)) is not None:
                error("section_separation", p, ln, f"display duplicates Setup equation at {other.as_posix()}:{setup_eqs[other][norm]}")


def check_symbol_roles(sources, cfg, error):
    aliases = [(c, a, symbol_pattern(a)) for c, vs in cfg.get("symbol_aliases", {}).items() for a in names(vs)]
    reserved = [(s, {r.casefold() for r in names(rs)}, symbol_pattern(s)) for s, rs in cfg.get("reserved_symbols", {}).items()]
    if not (aliases or reserved):
        return
    for path, raw in sources.items():
        text = tex_code(raw)
        for canonical, alias, pat in aliases:
            for m in pat.finditer(text):
                error("symbol_aliases", path, text.count("\n", 0, m.start()) + 1, f"use {canonical} consistently in place of {alias}")
        for symbol, roles, pat in reserved:
            for m in pat.finditer(text):
                after = text[m.end():].lstrip(" $")
                before = text[max(0, m.start() - 100):m.start()].rstrip(" $")
                defn = re.match(r"(?:denotes\s+|represents\s+|(?:is|be)\s+(?:the|a|an)\s+)(?:(?:the|a|an)\s+)?([^.;,。；，\n]+)|(?:表示|代表|是)\s*([^。；，\n]+)", after, re.I)
                named = re.search(r"\b(?:(?:let|define)\s+(?:the\s+)?([\w -]+?)\s+as|the\s+([\w -]+?)\s+is)$", before, re.I)
                role = next((g for g in defn.groups() if g is not None), "") if defn else ((named[1] or named[2]) if named else "")
                if role and not any(re.search(r"(?<![a-z])" + re.escape(n) + r"(?![a-z])", role.casefold()) for n in roles):
                    error("symbol_aliases", path, text.count("\n", 0, m.start()) + 1, f"{symbol} is reserved for {' / '.join(sorted(roles))}, found {role.strip()!r}")


_SYM_ATOM = r"(?:\\(?:hat|widehat|tilde|widetilde|bar|overline|vec|dot|ddot|bm|mathbf|mathrm|mathcal|mathbb|mathsf|boldsymbol)\s*\{(?:\\[A-Za-z]+|[A-Za-z])\}|\\[A-Za-z]+|[A-Za-z])"
_SYM_SCRIPT = r"(?:[_^](?:\{[^{}\s=<>+,;]{1,18}\}|\\[A-Za-z]+|[A-Za-z0-9'*]))"
_SINGLE_SYMBOL_RE = re.compile(rf"^{_SYM_ATOM}{_SYM_SCRIPT}{{0,2}}$")
_EN_POST_DEF_RE = re.compile(
    r"(?:\$([^$\n]{1,32})\$|\\\(([^\n]{1,32})\\\))\s*(?:(?:denotes?|represents?|stands\s+for|refers\s+to)\s+(?:the\s+|a\s+|an\s+)?|(?:is|be)\s+(?:the|a|an)\s+)"
    r"([A-Za-z][A-Za-z0-9\- ]{1,55}?)(?=[.,;:()\[\]\n$]|(?:\s+(?:at|in|of|for|on|with|where|which|that|and|or|when|after|before|from|to|under|over|by|into)\b))",
    re.I,
)
_EN_PRE_DEF_RE = re.compile(r"\b(?:let|define|denote)\s+(?:the\s+|a\s+|an\s+)?([A-Za-z][A-Za-z0-9\- ]{1,45}?)\s+(?:as|by|to\s+be|be)\s*(?:\$([^$\n]{1,32})\$|\\\(([^\n]{1,32})\\\))", re.I)
_ZH_POST_DEF_RE = re.compile(r"(?:\$([^$\n]{1,32})\$|\\\(([^\n]{1,32})\\\))\s*(?:表示|代表|记为|定义为|为)\s*([\u3400-\u9fffA-Za-z0-9\-]{2,20}?)(?=[，。；：、（）\(\)\n$]|(?:并|且|其中|用于|在|随|对|与|和|时|后|前))")
_ZH_PRE_DEF_RE = re.compile(r"(?:记|令|定义|将)\s*([\u3400-\u9fffA-Za-z0-9\-]{2,18}?)\s*(?:为|记为|记作)\s*(?:\$([^$\n]{1,32})\$|\\\(([^\n]{1,32})\\\))")
_GENERIC_EN_ROLE_WORDS = frozenset(
    "the a an scalar vector matrix tensor constant variable parameter quantity value term number real positive nonnegative "
    "negative integer natural finite bounded fixed free given corresponding respective current next previous initial final "
    "updated true observed predicted estimated learned learnable trainable function map mapping operator set index indices dimension dimensional".split()
)
_GENERIC_ZH_ROLE_MODS = re.compile(r"标量|向量|矩阵|张量|常数|常量|变量|参数|数值|非负|正实数|实数|整数|当前|下一|初始|最终|真实|预测|可学习|的")
_SECTION_BREAK_RE = re.compile(r"\\(?:section\*?(?:\[[^\]]*\])?\{|appendix\b|begin\{appendices\})")


def _canonical_math_symbol(expr: str) -> str | None:
    s = re.sub(r"\s+", "", expr.strip())
    if not s or any(ch in s for ch in "=<>+,;|:&"):
        return None
    s = re.sub(r"([_^])\{([A-Za-z0-9])\}", r"\1\2", s)
    if s.startswith("{") and s.endswith("}") and "{" not in s[1:-1]:
        s = s[1:-1]
    return s if _SINGLE_SYMBOL_RE.fullmatch(s) else None


def _source_lang(path: Path, text: str) -> str:
    m = re.search(r"(?:^|[_-])(en|zh|cn)$", path.stem, re.I)
    if "sections_zh" in path.parts or (m and m.group(1).lower() in {"zh", "cn"}):
        return "zh"
    if "sections_en" in path.parts or (m and m.group(1).lower() == "en"):
        return "en"
    return "zh" if len(HAN.findall(text)) > 40 else "en"


def _role_tokens(role: str, lang: str) -> set[str]:
    if lang == "zh":
        han = "".join(HAN.findall(_GENERIC_ZH_ROLE_MODS.sub("", role)))
        return {han[i:i + 2] for i in range(len(han) - 1)} if len(han) >= 2 else set()
    return {
        w for raw in re.findall(r"[a-z]{3,}", role.casefold())
        if (w := (raw[:-1] if len(raw) >= 4 and raw.endswith("s") and not raw.endswith("ss") else raw)) not in _GENERIC_EN_ROLE_WORDS
        and raw not in _GENERIC_EN_ROLE_WORDS
    }


def check_symbol_collisions(sources, cfg, error):
    """Automatically catch when the same math symbol is defined with conflicting roles across files/sections."""
    skip_syms = {
        c for raw_s in (*names(cfg.get("symbol_collision_allow")), *(cfg.get("reserved_symbols") or ()))
        if (c := _canonical_math_symbol(str(raw_s))) is not None
    }
    defs: dict[tuple[str, str], list[tuple[Path, int, int, str, set[str]]]] = {}
    for path, raw in sorted(sources.items(), key=lambda kv: kv[0].as_posix()):
        text = masked(DISPLAY, tex_code(raw))
        lang = _source_lang(path, text)
        breaks = [m.start() for m in _SECTION_BREAK_RE.finditer(text)]
        post_re, pre_re = (_ZH_POST_DEF_RE, _ZH_PRE_DEF_RE) if lang == "zh" else (_EN_POST_DEF_RE, _EN_PRE_DEF_RE)
        raw_hits = [((m.group(1) or m.group(2)), m.group(3), m.start()) for m in post_re.finditer(text)]
        raw_hits += [((m.group(2) or m.group(3)), m.group(1), m.start()) for m in pre_re.finditer(text)]
        for sym_expr, role_str, off in sorted(raw_hits, key=lambda x: x[2]):
            if not sym_expr or (sym := _canonical_math_symbol(sym_expr)) is None or sym in skip_syms:
                continue
            role = " ".join(role_str.split()).strip(" -")
            if toks := _role_tokens(role, lang):
                defs.setdefault((lang, sym), []).append((path, bisect_right(breaks, off), text.count("\n", 0, off) + 1, role, toks))

    for (_, sym), entries in sorted(defs.items()):
        if len(entries) < 2:
            continue
        p0, s0, l0, r0, t0 = entries[0]
        reported: set[tuple[Path, str]] = set()
        for path, sec_idx, line, role, toks in entries[1:]:
            if (path == p0 and sec_idx == s0) or (t0 & toks) or (sig := (path, role.casefold())) in reported:
                continue
            reported.add(sig)
            error("symbol_collision", path, line, f"{sym} defined as {role!r}, conflicting with {r0!r} at {p0.as_posix()}:{l0}")


ALGORITHM = re.compile(r"\\begin\{(algorithm\*?)\}(.*?)\\end\{\1\}", re.S)
ALGORITHM_CAPTION = re.compile(r"^\s*(?:Algorithm\b|算法)", re.I)
ALGORITHM_CAPTION_OF = re.compile(r"\\captionof\*?\s*\{algorithm\}")
VERBATIM_BEGIN = re.compile(r"\\begin\{(?:[Vv]erbatim)\*?\}")
AFTER_CAPTION = re.compile(r"\s*(?:\\label\s*\{[^{}]*\}\s*|\\end\{algorithm\*?\}\s*)*")


def check_verbatim_algorithms(sources, error):
    if not any(VERBATIM_BEGIN.search(raw) for raw in sources.values()):
        return
    for document in documents(sources, keep_verbatim=True):
        text = document.text
        algs = list(ALGORITHM.finditer(text))
        offsets = {m.start(2) + b.start() for m in algs for b in VERBATIM_BEGIN.finditer(m[2])}
        cap_ends = [end for body, end in captions(text) if ALGORITHM_CAPTION.match(latex_to_text(body)) or any(m.start() < end < m.end() for m in algs)]
        cap_ends.extend(arg[1] for m in ALGORITHM_CAPTION_OF.finditer(text) if (arg := _group(text, _skip_options(text, m.end()), "{")))
        for end in cap_ends:
            if VERBATIM_BEGIN.match(text, start := AFTER_CAPTION.match(text, end).end()):
                offsets.add(start)
        for off in sorted(offsets):
            error("verbatim_algorithm", *document.locate(off), "typeset pseudocode in the algorithm")


DOCUMENTCLASS = re.compile(r"\\documentclass\b")


def single_tex_source_errors(paper, cfg):
    paper, ignored, allowed = Path(paper).resolve(), {"_archive", "archive", "figures"}, names(cfg.get("allowed_tex_trees"))
    excluded = lambda p: p.name.casefold() in ignored or any(p.match(pat) or p == (paper / pat).resolve() for pat in allowed)

    def has_main(path: Path, *, recursive=False) -> bool:
        for directory, folders, files in walk(path):
            folders[:] = [n for n in folders if recursive and not excluded(Path(directory) / n)]
            if any(n.endswith(".tex") and DOCUMENTCLASS.search(tex_code((Path(directory) / n).read_text(encoding="utf-8-sig"))) for n in files):
                return True
        return False

    active_children = lambda parent, recursive=False: [p for p in sorted(parent.iterdir()) if p.is_dir() and not excluded(p) and has_main(p, recursive=recursive)]
    trees = ([paper] if has_main(paper) else []) + active_children(paper, recursive=True) if cfg.get("single_tex_source") else []
    if len(trees) <= 1 and has_main(paper) and not excluded(paper):
        trees = active_children(paper.parent)
    if len(trees) > 1:
        loc = Path(cfg.get("main_tex") or "paper_gate.json").as_posix()
        return [f"single_tex_source  {loc}:1: competing LaTeX source trees: " + ", ".join(t.name for t in trees)]
    return []


_HEDGE_WIN_RE = re.compile(r"\b(?:significant(?:ly)?|clearly|consistently|strictly)\s+(?:outperforms?|surpasses?|beats?|improves?|exceeds?)\b|(?:显著|明显|全面)(?:优于|超过|领先|提升)", re.I)
_STANDARD_LEAN_AXIOMS = frozenset({"propext", "Classical.choice", "Quot.sound"})
_LEAN_AXIOMS_OUT_RE = re.compile(r"'([^']+)' depends on axioms: \[([^\]]*)\]")


def _ast_num(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return float(node.value)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        return None if (v := _ast_num(node.operand)) is None else (-v if isinstance(node.op, ast.USub) else v)
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div)):
        l, r = _ast_num(node.left), _ast_num(node.right)
        if l is not None and r is not None:
            if isinstance(node.op, ast.Add): return l + r
            if isinstance(node.op, ast.Sub): return l - r
            if isinstance(node.op, ast.Mult): return l * r
            if r != 0.0: return l / r
    return None


def _python_ast_symbols_and_constants(code_path: Path) -> tuple[set[str], dict[str, float]]:
    tree = ast.parse(code_path.read_text(encoding="utf-8-sig"), filename=str(code_path))
    symbols, constants = set(), {}

    def rec_target(tgt, val_node, prefix=""):
        name = tgt.id if isinstance(tgt, ast.Name) else (
            tgt.attr if isinstance(tgt, ast.Attribute) and isinstance(tgt.value, ast.Name) and tgt.value.id == "self" else None
        )
        if name is None:
            return
        symbols.add(name)
        if prefix:
            symbols.add(f"{prefix}.{name}")
        if (num := _ast_num(val_node)) is not None:
            constants.setdefault(name, num)
            if prefix:
                constants[f"{prefix}.{name}"] = num

    def rec_fn(fn, prefix=""):
        qual = f"{prefix}.{fn.name}" if prefix else fn.name
        symbols.update((fn.name, qual))
        pos = list(fn.args.posonlyargs) + list(fn.args.args)
        pairs = list(zip(pos[-len(fn.args.defaults):] if fn.args.defaults else [], fn.args.defaults)) + list(zip(fn.args.kwonlyargs, fn.args.kw_defaults))
        for arg, dnode in pairs:
            if (num := _ast_num(dnode)) is not None:
                constants.setdefault(arg.arg, num)
                constants[f"{fn.name}.{arg.arg}"] = constants[f"{qual}.{arg.arg}"] = num
        for sub in ast.walk(fn):
            if isinstance(sub, ast.Assign):
                for t in sub.targets:
                    rec_target(t, sub.value, prefix)
            elif isinstance(sub, ast.AnnAssign):
                rec_target(sub.target, sub.value, prefix)

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            rec_fn(node)
        elif isinstance(node, ast.ClassDef):
            symbols.add(node.name)
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    rec_fn(item, prefix=node.name)
                elif isinstance(item, ast.Assign):
                    for t in item.targets:
                        rec_target(t, item.value, prefix=node.name)
                elif isinstance(item, ast.AnnAssign):
                    rec_target(item.target, item.value, prefix=node.name)
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                rec_target(t, node.value)
        elif isinstance(node, ast.AnnAssign):
            rec_target(node.target, node.value)
    return symbols, constants


def check_document(document, cfg, error, warn=None):
    warn = warn or error
    text = document.text
    scopes, appendix = regions(document, cfg)
    max_symbols, declared = cfg.get("max_theorem_symbols", 5), cfg.get("symbols")
    strict_sym = ("max_theorem_symbols" in cfg) or (declared is not None)
    for m in THEOREM.finditer(text):
        start = m.start()
        if start < appendix and not has_intuition(text[:start]):
            error("intuition", *document.locate(start), "add a prose intuition sentence in the preceding paragraph")
        active, depth = theorem_symbols(m[2])
        cnt_probs = ([f"{len(active)} active symbols exceeds {max_symbols}: {', '.join(active)}"] if len(active) > max_symbols else []) + (
            [f"subscript/superscript nesting reaches {depth} levels"] if depth >= 3 else []
        )
        hard_probs = (["undeclared symbols: " + ", ".join(missing)] if declared is not None and (
            missing := [s for s in active if s not in declared and s.lstrip("\\") not in declared]
        ) else [])
        if strict_sym:
            if cnt_probs or hard_probs:
                error("symbol_budget", *document.locate(start), ". ".join(cnt_probs + hard_probs))
        else:
            if hard_probs:
                error("symbol_budget", *document.locate(start), ". ".join(hard_probs))
            if cnt_probs:
                warn("symbol_budget", *document.locate(start), ". ".join(cnt_probs))

    max_steps, max_displays = cfg.get("max_proof_steps", 5), cfg.get("max_proof_equations", 2)
    for m in PROOF.finditer(text, 0, appendix):
        steps, displays = proof_length(m[1])
        if steps > max_steps or displays > max_displays:
            error("proof_sketch", *document.locate(m.start()), f"{steps} steps (max {max_steps}), {displays} display environments (max {max_displays})")

    max_eq, min_eq = cfg.get("max_method_equations", 4), int(cfg.get("min_method_equations", 0))
    method_eqs = abstracts = 0
    method_at = excess_at = None
    method_name, strict_hedges = cfg.get("method_name"), bool(cfg.get("strict_hedges", False))
    for start, end, scope in scopes:
        chunk = text[start:end]
        if scope == "method" and chunk.strip():
            method_at = method_at or document.locate(start + len(chunk) - len(chunk.lstrip()))
            for m in DISPLAY.finditer(text, start, end):
                count = numbered_rows(m)
                if method_eqs <= max_eq < method_eqs + count:
                    excess_at = document.locate(m.start())
                method_eqs += count
        if scope == "abstract" and chunk.strip():
            abstracts += 1
            if method_name:
                visible = prose(chunk)
                ends = [stop for _, stop, _ in sentence_spans(visible)]
                lead = visible[:ends[min(2, len(ends) - 1)]] if ends else ""
                if not re.search(r"(?<![A-Za-z0-9_])" + r"\s+".join(map(re.escape, method_name.split())) + r"(?![A-Za-z0-9_])", lead, re.I):
                    error("abstract_lead", *document.locate(start + len(chunk) - len(chunk.lstrip())), f"mention {method_name} in the first three sentences")
        if scope in {"abstract", "intro", "method"}:
            vis = prose(chunk)
            sents = [(s0, s1, vis[s0:s1]) for s0, s1, _ in sentence_spans(vis)]
            for m in HEDGE.finditer(vis):
                sent_txt = next((st for s0, s1, st in sents if s0 <= m.start() < s1), "")
                (error if (strict_hedges or _HEDGE_WIN_RE.search(sent_txt)) else warn)(
                    "defensive_hedge", *document.locate(start + m.start()), f"state the supported claim directly: {m[0].strip()!r}"
                )
    if method_eqs > max_eq:
        error("method_equations", *excess_at, f"{method_eqs} numbered equations exceeds {max_eq}")
    elif method_at is not None and not method_eqs:
        (error if min_eq >= 1 else warn)("method_equations", *method_at, "Method needs at least one numbered equation")
    check_structure(document, cfg, scopes, appendix, error, warn)
    return abstracts


LEAN_TOKEN = re.compile(r'"(?:\\.|[^"\\])*"|--[^\n]*|/-')
LEAN_COMMENT = re.compile(r"/-|-/")


def lean_code(raw: str) -> str:
    """Remove Lean comments and strings, including nested block comments."""
    depth, cursor, parts = 0, 0, []
    while match := (LEAN_COMMENT if depth else LEAN_TOKEN).search(raw, cursor):
        if not depth:
            parts.append(raw[cursor:match.start()])
        tok = match[0]
        if tok == "/-":
            depth += 1
        elif tok == "-/" and depth:
            depth -= 1
            if not depth:
                parts.append(" ")
        else:
            parts.append(" ")
        cursor = match.end()
    if not depth:
        parts.append(raw[cursor:])
    return "".join(parts)


def _find_lake_root(lean_file: Path) -> Path | None:
    cur = lean_file.resolve().parent
    for _ in range(5):
        if (cur / "lakefile.lean").is_file() or (cur / "lakefile.toml").is_file():
            return cur
        if cur.parent == cur:
            break
        cur = cur.parent
    return None


def check_bindings(paper, sources, bindings, error, warn=None, *, cfg=None, no_sorry=False):
    warn, cfg = warn or error, cfg or {}
    labels = {
        m[1]: (path, raw.count("\n", 0, m.start()) + 1)
        for path, raw in sources.items() for m in re.finditer(r"\\label\s*\{([^{}]+)\}", tex_code(raw))
    }
    lean_bin, lake_bin = shutil.which("lean"), shutil.which("lake")
    verify_kernel = bool(no_sorry or cfg.get("verify_lean_axioms")) and not bool(cfg.get("skip_lean_compiler"))
    for binding in bindings:
        label = binding.get("tex_label")
        path, line = labels.get(label, (next(iter(sources), Path("paper_gate.json")), 1))
        problems = [] if label in labels else [f"TeX label {label!r} is missing"]
        lean, name = binding.get("lean_file"), binding.get("lean_theorem")
        lean_path = (paper / lean) if lean else None
        if not lean or not lean_path.is_file():
            problems.append(f"Lean file {lean!r} is missing")
        else:
            raw_lean = lean_path.read_text(encoding="utf-8-sig")
            code = lean_code(raw_lean)
            has_thm = bool(name and re.search(r"\b(?:theorem|lemma)\s+" + re.escape(name) + r"(?![\w'.])", code))
            if not has_thm:
                problems.append(f"theorem or lemma {name!r} is missing from {lean}")
            elif re.search(r"\b(?:theorem|lemma)\s+" + re.escape(name) + r"(?![\w'.])(?:(?!:=).)*:\s*True\s*:=", code, re.S):
                t_msg = f"{lean}:{name} proves trivial placeholder proposition 'True'"
                problems.append(t_msg) if no_sorry else warn("lean_bindings", path, line, t_msg)
            gaps = sorted(
                set(re.findall(r"\b(?:sorryAx|sorry|admit|native_decide|axiom)\b", code))
                | set(re.findall(r"@\[\s*(implemented_by|extern)\b", code))
                | set(re.findall(r"\b(unsafe)\s+(?:def|theorem|lemma|abbrev)\b", code))
            )
            lean_type = str(binding.get("lean_type") or "").strip()
            if gaps:
                problems.append(f"{lean} contains " + " and ".join(gaps))
            elif (verify_kernel or bool(lean_type)) and has_thm:
                if lean_bin:
                    lake_root = _find_lake_root(lean_path) if lake_bin else None
                    cmd = ([lake_bin, "env", "lean"] if (lake_root and lake_bin) else [lean_bin]) + ["-DwarningAsError=true", "--stdin"]
                    win_kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
                    extra = f"\n#print axioms {name}\n" + (f"#check @{name}\n" if lean_type else "")
                    try:
                        proc = subprocess.run(cmd, cwd=str(lake_root or lean_path.resolve().parent), input=raw_lean + extra,
                                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, check=False, **win_kw)
                        out_txt = (proc.stdout or "") + "\n" + (proc.stderr or "")
                        if proc.returncode != 0:
                            problems.append(f"{lean} failed Lean kernel check: {next((ln.strip() for ln in out_txt.splitlines() if ln.strip()), 'compile failed')}")
                        for thm_n, ax_csv in _LEAN_AXIOMS_OUT_RE.findall(out_txt):
                            if non_std := [a.strip() for a in ax_csv.split(",") if a.strip() and a.strip() not in _STANDARD_LEAN_AXIOMS]:
                                problems.append(f"{lean}:{thm_n} depends on non-standard axiom(s): {', '.join(non_std)}")
                        if lean_type and " ".join(lean_type.split()) not in " ".join(out_txt.split()):
                            problems.append(f"{lean}:{name} `#check @{name}` type does not match {lean_type!r}")
                    except subprocess.TimeoutExpired:
                        problems.append(f"{lean} timed out during Lean kernel check")
                else:
                    msg = f"unverified: lean binary not on PATH for {lean}:{name}"
                    problems.append(msg) if cfg.get("require_lean_bin") else warn("lean_bindings", path, line, msg)
        for key in ("method_eq", "probe_evidence"):
            if not binding.get(key) or (isinstance(binding.get(key), str) and not binding[key].strip()):
                problems.append(f"{key} is empty")
        if code_ref := binding.get("code_ref"):
            code_path = Path(code_ref) if Path(code_ref).is_absolute() else (paper / code_ref)
            if not code_path.is_file():
                problems.append(f"code_ref {code_ref!r} is missing")
            else:
                try:
                    ast_syms, ast_consts = _python_ast_symbols_and_constants(code_path)
                    for sym in names(binding.get("code_symbols")):
                        if sym not in ast_syms:
                            problems.append(f"code_symbol {sym!r} is missing from AST of {code_ref}")
                    for cname, cexp in (binding.get("code_constants") or {}).items():
                        if cname not in ast_consts:
                            problems.append(f"code_constant {cname!r} is missing from AST of {code_ref}")
                        elif abs(ast_consts[cname] - float(cexp)) > 1e-9:
                            problems.append(f"code_constant {cname!r}={ast_consts[cname]!r} in {code_ref} != {float(cexp)!r}")
                except SyntaxError as exc:
                    problems.append(f"code_ref {code_ref!r} has invalid Python syntax: {exc}")
        if problems:
            error("lean_bindings", path, line, ". ".join(problems))


def check_glossary(sources, glossary, error):
    for path, raw in sources.items():
        text = tex_code(raw)
        m_lang = re.search(r"(?:^|[_-])(en|zh|cn)$", path.stem, re.I)
        lang = m_lang[1].lower() if m_lang else None
        if "sections_en" in path.parts or lang == "en" or ("sections_zh" not in path.parts and lang not in {"zh", "cn"} and not HAN.search(text)):
            continue
        for canonical, variants in glossary.items():
            for variant in names(variants):
                if variant and variant != canonical:
                    for m in re.finditer(re.escape(variant), text):
                        error("zh_glossary", path, text.count("\n", 0, m.start()) + 1, f"use {canonical!r} in place of {variant!r}")


def check_paper(paper, cfg=None, *, no_sorry=False, sources=None, defer_sorries=False):
    """Return errors, warnings, and acknowledged gaps. Pass parsed config and source overrides from paper_gate."""
    paper, cfg = Path(paper).resolve(), cfg or {}
    if isinstance(cfg.get("theory_gate"), dict):
        cfg = {**cfg, **cfg["theory_gate"]}
    sources = load_sources(paper, cfg) if sources is None else sources
    report = SimpleNamespace(errors=[], sorries=[], warnings=[])
    error = lambda check, path, line, msg: report.errors.append(f"{check}  {path.as_posix()}:{line}: {msg}")
    warn = lambda check, path, line, msg: report.warnings.append(f"{check}  {path.as_posix()}:{line}: {msg}")

    prose_sources = {p: r for p, r in sources.items() if not is_figure_source(p, r)}
    all_docs = documents(prose_sources)
    abstract_count = sum(check_document(doc, cfg, error, warn) for doc in all_docs)
    check_section_separation(all_docs, prose_sources, cfg, error)
    check_symbol_roles(sources, cfg, error)
    check_symbol_collisions(prose_sources, cfg, error)
    check_verbatim_algorithms(sources, error)
    report.errors.extend(single_tex_source_errors(paper, cfg))
    if cfg.get("method_name") and not abstract_count:
        error("abstract_lead", next(iter(sources), Path("paper_gate.json")), 1, "no Abstract text found")
    check_bindings(paper, sources, cfg.get("theorems", []), error, warn, cfg=cfg, no_sorry=no_sorry)
    check_glossary(sources, cfg.get("zh_glossary", {}), error)
    if not defer_sorries:
        from paper_gate import Src, apply_sorries
        apply_sorries([Src(p, "", r) for p, r in sources.items()], report, allow=not no_sorry, relative_paths=True, checks=CHECKS)
    return vars(report)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paper_dir", type=Path)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--no-sorry", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    config = args.config or args.paper_dir / "paper_gate.json"
    try:
        cfg = json.loads(config.read_text(encoding="utf-8-sig")) if args.config or config.is_file() else {}
        result = check_paper(args.paper_dir, cfg, no_sorry=args.no_sorry)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"theory_gate  errors {len(result['errors'])} | warnings {len(result['warnings'])} | sorry {len(result['sorries'])}")
        for check, items in result.items():
            for item in items:
                print(f"{check}: {item}")
    return int(bool(result["errors"]))


if __name__ == "__main__":
    raise SystemExit(main())
