"""Core data types and LaTeX audit-scar, layout, hygiene, bibliography, and archive checks for paper_gate."""

from __future__ import annotations

import importlib.util
import io
import re
import tarfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from latex_text import TEX_COMMENT_RE, _group, _skip_options, mask_tex_comments

ENV_MASK = r"equation|align|gather|multline|eqnarray|algorithmic|tabular|verbatim"
MASK_RES = [
    TEX_COMMENT_RE,
    re.compile(r"\\begin\{(" + ENV_MASK + r")\*?\}.*?\\end\{\1\*?\}", re.S),
    re.compile(r"\\\[.*?\\\]", re.S),
    re.compile(r"\$\$.*?\$\$", re.S),
    re.compile(r"(?<!\\)\$.*?(?<!\\)\$", re.S),
    re.compile(r"\\(?:label|ref|eqref|cref|Cref|autoref|cite[pt]?|citeyear|citeauthor|includegraphics|url|href|texttt|input|bibliography\w*)\*?(?:\[[^\]]*\])?\{[^}]*\}"),
    re.compile(r"\\[A-Za-z]+"),
]
TERM_MASK_RES = MASK_RES[:5] + [
    re.compile(r"\\\(.*?\\\)", re.S),
    re.compile(r"\\verb\*?([^\w\s]).*?\1"),
    re.compile(r"\\(?:label|ref|eqref|cref|Cref|autoref|cite[pt]?|citeyear|citeauthor|includegraphics|url|href|input|bibliography\w*)\*?(?:\[[^\]]*\])?\{[^}]*\}"),
]
ACR_RE = re.compile(r"\b[A-Z][A-Z0-9]{1,7}s?\b")
DEFAULT_WHITELIST = set("""PSNR SSIM MAC MACs FLOP FLOPs GPU GPUs CPU CUDA RGB FP16 FP32 FP64 BF16 TF32 IEEE RTX
FFT FFTs CNN CNNs MLP MLPs ICML ICLR CVPR ICCV ECCV AAAI IJCAI TPAMI NeurIPS SO AI ID OOD SGD TBD TODO URL PDF
LLM LLMs RNN RNNs LSTM GRU RMS ODE ODEs PDE PDEs SSM SSMs USA UK API JSON SOTA HDR SiLU ReLU GELU""".split())


@dataclass
class Src:
    path: Path
    scope: str  # abstract | body | back
    text: str
    orig: str = ""


@dataclass
class AppliedEdit:
    path: Path
    start: int
    end: int
    kind: str
    before: str
    after: str


@dataclass
class Report:
    errors: list = field(default_factory=list)
    sorries: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    infos: list = field(default_factory=list)
    fixes: list = field(default_factory=list)
    edits: list[AppliedEdit] = field(default_factory=list)

    def replace(self, src, start, end, new, kind):
        """Keep every edit attached to its final location, even if a later fix expands an acronym."""
        delta = len(new) - (end - start)
        for edit in self.edits:
            if edit.path != src.path or edit.end <= start:
                continue
            if edit.start >= end:
                edit.start += delta
                edit.end += delta
            else:
                edit.start = min(start, edit.start)
                edit.end = max(start + len(new), edit.end + delta)
        self.edits.append(AppliedEdit(src.path, start, start + len(new), kind, src.text[start:end], new))
        src.text = src.text[:start] + new + src.text[end:]


def masked(text: str, rxs=None, fill=" ") -> str:
    out = list(text)
    for rx in (rxs or MASK_RES):
        has_cmt = "cmt" in rx.groupindex
        for m in rx.finditer(text):
            s, e = m.span("cmt") if has_cmt else (m.start(), m.end())
            out[s:e] = [fill] * (e - s)
    return "".join(out)


def _strip_comments(text: str) -> str:
    return mask_tex_comments(text)


def line_of(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


def aliases(label: str) -> set[str]:
    out = {re.sub(r"\(.*?\)", "", label).strip(" ,")}
    for inner in re.findall(r"\((.*?)\)", label):
        out |= {p.strip() for p in inner.split(",") if p.strip()[:1].isupper() and p.strip().lower() != "ours"}
    return {a for a in out if len(a) >= 2}


_DISPLAY_EQ_START_RE = re.compile(r"\\begin\{(?:equation|align|gather|multline|eqnarray)\*?\}|\\\[|\$\$")
_EQ_CITE_RE = re.compile(r"\bEqs?\.|\bEquations?\b|\\eqref\{|\\cref\{eq:|式\s*[(\（\\]")
_REPEATED_PROTOCOL_SPECS = (
    (
        re.compile(r"\b(?:pure|strict)\s+IEEE\s+FP32\b|\bFP32\s+forward\s+evaluation\b|(?:纯|严格)\s*IEEE\s*FP32|FP32\s*前向评测", re.I),
        "IEEE FP32 / FP32 forward evaluation",
        3,
    ),
    (
        re.compile(r"\bnot\s+an?\s+(?:end-to-end|global|tight|full)\b|\bnot\s+a\s+\w+\s+bound\b|并非端到端|不是端到端", re.I),
        "not-an-end-to-end/bound disclaimer",
        2,
    ),
)
_EN_SELF = (
    r"\b(?:our(?:\s+[a-z0-9\-]+){0,3}|we|this\s+(?:method|model|approach|paper|work|design)|it)\b"
    r"(?:\s+(?:still|currently|slightly|marginally|often|sometimes|can|may|does|do|is|are|remains?|nonetheless|nevertheless|yet|also))*"
)
_HIGH_SALIENCE_SELF_SABOTAGE_RE = re.compile(
    r"\b(?:closes\s+most\s+of\s+the\b[^.!?]{0,60}\bgap|"
    r"(?:rival|baseline|competitor)\w*\s+(?:is|are|remains?)\s+(?:faster|better|stronger|more\s+accurate))\b|"
    + _EN_SELF + r"\s+(?:outperformed\s+by|falls?\s+short|lags?\s+behind|still\s+trails?|underperforms?|slower\s+than)\b|"
    r"(?:本文(?:方法|模型|框架|方案)?|本方法|本模型|我们(?:的方法|的模型)?)[^，。！？；\n]{0,12}(?:仍|依然|尚|略|明显)?(?:落后于|弱于|慢于|逊于)",
    re.I,
)
_HIGH_SALIENCE_ADVISORY_RE = re.compile(
    r"\b(?:(?:CI|confidence\s+interval)\s+(?:crosses|includes|spans)\s+zero|plateaus?\s+near|not\s+an?\s+end-to-end|only\s+marginally)\b|"
    r"置信区间(?:跨零|包含零)|未达统计显著|并非端到端|不是端到端|仅微弱",
    re.I,
)
_SIGNIFICANT_WIN_RE = re.compile(
    r"\b(?:significant(?:ly)?|clearly|consistently|reliably)\s+(?:outperforms?|improves?|beats?|exceeds?|gains?)\b|(?:显著|明显)(?:优于|提升|超过|领先)",
    re.I,
)
_POSITIVE_PITCH_RE = re.compile(
    r"\b(?:we\s+(?:introduce|propose|present|develop|design)|our\s+(?:[a-z0-9\-]+\s+){0,3}(?:achieves?|reaches?|outperforms?|surpasses?|beats?)|"
    r"\d+(?:\.\d+)?\s*(?:x|\\times|×)\s*(?:speedup|faster))\b|(?:我们|本文)(?:提出|设计|构建|实现|达到)",
    re.I,
)
_DEFENSIVE_WALKBACK_RE = re.compile(r"\b(?:however|yet|still|nonetheless|nevertheless|although|though)\b|closes\s+most\s+of\s+the\b|(?:然而|但|不过|尽管)", re.I)
_HIGH_SALIENCE_UNDERSOLD_RE = re.compile(
    r"\b(?:exploratory\s+(?:ranking|study|comparison|evaluation|result)|(?:in|on|for)\s+the\s+tested\s+checkpoints\b|"
    r"implementation\s+(?:lemma|note|trick)\b|we\s+(?:merely\s+)?attempt\s+to\b|"
    r"provides?\s+a\s+(?:modest|preliminary|tentative)\s+(?:gain|improvement))\b|探索性(?:排序|对比|观察)|仅在所测权重下|实现引理",
    re.I,
)
_NEG_CHECKLIST_RE = re.compile(
    r"(?:\bzero\s+[A-Za-z][A-Za-z0-9\- ]{1,26}\s*(?:/|,|;)\s*){2,}(?:and\s+|or\s+)?zero\s+[A-Za-z][A-Za-z0-9\- ]{1,26}\b|"
    r"(?:\bno\s+[A-Za-z][A-Za-z0-9\- ]{1,24}\s*(?:/|,|;)\s*){2,}(?:and\s+|or\s+)?no\s+[A-Za-z][A-Za-z0-9\- ]{1,24}\b",
    re.I,
)
_PROSE_ABBREV_RE = re.compile(r"\b(?:et\s+al|e\.g|i\.e|vs|Figs?|Tabs?|Eqs?|Secs?|App|Refs?|No|pp|cf|approx|resp)\.", re.I)


def _split_prose_sentences(text: str, *, base_offset: int = 0) -> list[tuple[int, str]]:
    """Split LaTeX prose into (char_offset, sentence) pairs preserving exact offsets."""
    clean = _strip_comments(text)
    clean = re.sub(r"\\(?:section|subsection|subsubsection|paragraph|label)\*?(?:\[[^\]]*\])?\{[^}]*\}|\\(?:begin|end)\{abstract\}",
                   lambda m: " " * len(m.group(0)), clean)
    safe = re.sub(r"(?<=\d)\.(?=\d)", "\x01", clean)
    safe = _PROSE_ABBREV_RE.sub(lambda m: m.group(0).replace(".", "\x01"), safe)
    safe = re.sub(r"\b([A-Za-z])\.(?=\s*[A-Za-z])", lambda m: m.group(1) + "\x01", safe)

    out: list[tuple[int, str]] = []
    start = 0
    for m in re.finditer(r"(?<=[。！？])[”’」』）\)\]]*\s*|(?<=[.!?])[\"'”’\)\]]*\s+|\n\s*\n", safe):
        if seg := clean[start:m.start()].strip():
            off = start + len(clean[start:m.start()]) - len(clean[start:m.start()].lstrip())
            out.append((base_offset + off, seg))
        start = m.end()
    if tail := clean[start:].strip():
        off = start + len(clean[start:]) - len(clean[start:].lstrip())
        out.append((base_offset + off, tail))
    return out


def _paren_eq_disclaimers(text: str):
    """Yield (start_offset, span) for outer parentheticals containing an equation disclaimer."""
    i, n = 0, len(text)
    while i < n:
        if text[i] in "(（":
            depth, j, limit = 1, i + 1, min(n, i + 320)
            while j < limit and depth > 0:
                depth += 1 if text[j] in "(（" else (-1 if text[j] in ")）" else 0)
                j += 1
            if depth == 0:
                span = text[i:j]
                inner = span[1:-1].strip()
                if (len(inner.split()) >= 4 or len(re.findall(r"[\u4e00-\u9fff]", inner)) >= 5) and _EQ_CITE_RE.search(inner):
                    yield i, span
                    i = j
                    continue
        i += 1


def _caption_spans(text: str, stop_at: int):
    sub = text[:stop_at]
    for m in re.finditer(r"\\caption(?:\[[^\]]*\])?", sub):
        if arg := _group(sub, _skip_options(sub, m.end()), "{"):
            yield arg[1] - len(arg[0]) - 1, arg[0]


def check_audit_scars(srcs, cfg, rep, *, strict_high_salience: bool = False):
    """Advisory warnings (blocking on --no-sorry only for genuine contradictions or blatant self-sabotage)."""
    try:
        allowed = [re.compile(pattern) for pattern in cfg.get("audit_scar_allow", [])]
    except re.error as exc:
        raise ValueError(f"invalid audit_scar_allow regular expression: {exc}") from exc

    joined = "\n".join(masked(s.text, TERM_MASK_RES) for s in srcs if s.scope in ("abstract", "body"))
    for rx, label, threshold in _REPEATED_PROTOCOL_SPECS:
        hits = list(rx.finditer(joined))
        if len(hits) >= threshold and not any(p.search(label) for p in allowed):
            rep.warnings.append(
                f"audit-scar  repeated protocol qualifier '{label}' ({len(hits)}x in abstract/body); "
                "state once in Experimental Setup — see references/writing-craft.md#calm-revision-discipline"
            )

    seen_eq = False
    concl_name = str(cfg.get("conclusion_file") or "conclusion.tex").lower()
    for s in srcs:
        if s.scope not in ("abstract", "body"):
            continue
        no_cmt = _strip_comments(s.text)
        if not seen_eq:
            eq_m = _DISPLAY_EQ_START_RE.search(no_cmt)
            cutoff = eq_m.start() if eq_m else len(no_cmt)
            if s.scope == "abstract":
                for off, span in _paren_eq_disclaimers(no_cmt[:cutoff]):
                    if not any(p.search(span) for p in allowed):
                        rep.warnings.append(
                            f"audit-scar  {s.path.name}:{line_of(s.text, off)}: parenthetical equation disclaimer "
                            "before equations are defined; defer notation to Method — see references/writing-craft.md#calm-revision-discipline"
                        )
            else:
                for cap_start, cap_body in _caption_spans(no_cmt, cutoff):
                    for off, span in _paren_eq_disclaimers(cap_body):
                        if not any(p.search(span) for p in allowed):
                            rep.warnings.append(
                                f"audit-scar  {s.path.name}:{line_of(s.text, cap_start + off)}: parenthetical equation "
                                "disclaimer in pre-Method caption; explain geometrically and defer notation to Method — see "
                                "references/writing-craft.md#calm-revision-discipline"
                            )
            if eq_m:
                seen_eq = True

        for m in _NEG_CHECKLIST_RE.finditer(no_cmt):
            if not any(p.search(m.group(0)) for p in allowed):
                rep.warnings.append(
                    f"audit-scar  {s.path.name}:{line_of(s.text, m.start())}: piled non-feature checklist "
                    f"('{m.group(0)[:60]}'); replace with one positive design sentence or move to Limitations — "
                    "see references/writing-craft.md#calm-revision-discipline"
                )

        is_abs = s.scope == "abstract" or "abstract" in s.path.stem.lower() or "\\begin{abstract}" in no_cmt
        concl_m = re.search(r"\\section\*?(?:\[[^\]]*\])?\{[^}]*(?:conclusion|结论)[^}]*\}", no_cmt, re.I)
        is_concl = s.path.name.lower() == concl_name or "conclusion" in s.path.stem.lower() or bool(concl_m)
        checked: list[tuple[str, str, list[tuple[int, str]]]] = []
        if is_abs:
            abs_m = re.search(r"\\begin\{abstract\}([\s\S]*?)\\end\{abstract\}", no_cmt)
            abs_full = s.text[abs_m.start(1):abs_m.end(1)] if abs_m else s.text
            abs_sents = _split_prose_sentences(abs_full, base_offset=abs_m.start(1) if abs_m else 0)
            if abs_sents:
                checked.append(("abstract ending", abs_full, abs_sents[-2:]))
                if not cfg.get("negative_result"):
                    for off_u, seg_u in abs_sents:
                        if not any(p.search(seg_u) for p in allowed) and (um := _HIGH_SALIENCE_UNDERSOLD_RE.search(seg_u)):
                            rep.warnings.append(
                                f"audit-scar  {s.path.name}:{line_of(s.text, off_u)}: undersold abstract pitch "
                                f"('{um.group(0)}') shrinks contribution below verified evidence (`Claim < Evidence`); "
                                "state the full verified result directly and move protocol scope once to Setup"
                            )
                            break
        if is_concl:
            concl_full = s.text[concl_m.end():] if concl_m else s.text
            concl_sents = _split_prose_sentences(concl_full, base_offset=concl_m.end() if concl_m else 0)
            if concl_sents:
                checked.append(("conclusion opening", concl_full, concl_sents[:2]))
        for slot_label, slot_full, segs in checked:
            for off, seg in segs:
                if any(p.search(seg) for p in allowed):
                    continue
                hard_m, adv_m = _HIGH_SALIENCE_SELF_SABOTAGE_RE.search(seg), _HIGH_SALIENCE_ADVISORY_RE.search(seg)
                if not hard_m and not adv_m:
                    continue
                is_contra = bool((hard_m or adv_m) and _SIGNIFICANT_WIN_RE.search(seg))
                is_honest_neg = bool(hard_m and not is_contra and (
                    cfg.get("negative_result") or (not _DEFENSIVE_WALKBACK_RE.search(seg) and not _POSITIVE_PITCH_RE.search(slot_full))
                ))
                hit = (hard_m or adv_m).group(0)
                if (hard_m and not is_honest_neg) or is_contra:
                    msg = (
                        f"audit-scar  {s.path.name}:{line_of(s.text, off)}: high-salience {slot_label} "
                        f"anchors on caveat/rival stat ('{hit}'); move trade-off to Experiments/Limitations "
                        "and anchor on core contribution — see references/writing-craft.md#calm-revision-discipline"
                    )
                    (rep.errors if strict_high_salience else rep.warnings).append(msg)
                else:
                    rep.warnings.append(
                        f"audit-scar  {s.path.name}:{line_of(s.text, off)}: advisory high-salience {slot_label} "
                        f"caveat ('{hit}'); if this is not your primary null/negative result, move to Experiments/Limitations"
                    )
                break


_SECTION_START_RE = re.compile(r"\\section\*?")
_VENUE_PREFIX_RE = re.compile(r"^(icml|neurips|iclr|icme|cvpr|iccv|eccv)(?:\b|[\s\-_]*\d{2,4}\b)", re.I)


def _iter_section_headings(text: str, cfg: dict):
    cutoff = len(text)
    markers = [str(cfg["main_text_end_marker"])] if cfg.get("main_text_end_marker") else (
        "\\label{en:main-text-end}", "\\label{zh:main-text-end}", "\\label{main-text-end}",
    )
    for marker in markers:
        if 0 <= (pos := text.find(marker)) < cutoff:
            cutoff = pos
    if app_m := re.search(r"\\appendix\b", text[:cutoff]):
        cutoff = app_m.start()
    sub = text[:cutoff]
    for m in _SECTION_START_RE.finditer(sub):
        if arg := _group(sub, _skip_options(sub, m.end()), "{"):
            plain = " ".join(re.sub(r"\\[A-Za-z]+\*?|[{}]", " ", arg[0]).split()).lower()
            if plain:
                yield m.start(), plain


def check_section_order(srcs, cfg, rep):
    """Catch obvious venue section misplacement (e.g. Related Work between Method and Experiments)."""
    vm = _VENUE_PREFIX_RE.match(str(cfg.get("venue") or "").strip())
    if not vm:
        return
    venue = vm.group(1).lower()
    pos: dict[str, int] = {}
    loc: dict[str, str] = {}
    seen_count = 0
    for s in srcs:
        if s.scope != "body":
            continue
        for off, title in _iter_section_headings(_strip_comments(s.text), cfg):
            role = (
                "related" if ("related" in title or "相关工作" in title)
                else "method" if any(k in title for k in ("method", "approach", "framework", "方法"))
                else "experiments" if any(k in title for k in ("experiment", "evaluation", "result", "实验"))
                else "conclusion" if any(k in title for k in ("conclusion", "结论"))
                else None
            )
            if role is not None:
                pos.setdefault(role, seen_count)
                loc.setdefault(role, f"{s.path.name}:{line_of(s.text, off)}")
                seen_count += 1
    if "related" in pos and "method" in pos and "experiments" in pos and pos["method"] < pos["related"] < pos["experiments"]:
        rep.warnings.append(
            f"section-order  {loc['related']}: Related Work placed between Method and Experiments "
            f"(for {venue.upper()}, place Related Work before Method or after Experiments)"
        )
    if "related" in pos and "conclusion" in pos and pos["related"] > pos["conclusion"]:
        rep.warnings.append(f"section-order  {loc['related']}: Related Work placed after Conclusion")
    if "experiments" in pos and "conclusion" in pos and pos["experiments"] > pos["conclusion"]:
        rep.warnings.append(f"section-order  {loc['experiments']}: Experiments placed after Conclusion")


STOP_WORDS = set("""introduce introduced propose proposed present presented achieve achieves achieving reach reaches
reaching complete completing completed replace replaces replaced conclusion conclude evaluation evaluations design
designs capture capturing strong stronger progress retain retains remain remains show shows shown demonstrate
however therefore moreover finally overall future""".split())


def stem(w: str) -> str:
    for suf in ("ations", "ation", "ings", "ing", "ies", "es", "ed", "ly", "s"):
        if w.endswith(suf) and len(w) - len(suf) >= 4:
            return w[:-len(suf)]
    return w


def check_new_words(srcs, cfg, rep):
    stop = set(cfg.get("new_word_allowlist", [])) | STOP_WORDS
    concl_name = cfg.get("conclusion_file", "conclusion.tex")
    words = lambda t: {w for w in re.findall(r"[a-z][a-z\-]{4,}", masked(t).lower()) if not w.endswith("-")}
    inner = {stem(w) for s in srcs if s.scope in ("body", "back") and s.path.name != concl_name for w in words(s.text)}
    for s in srcs:
        if s.scope == "abstract" or s.path.name == concl_name:
            if new := sorted(w for w in words(s.text) if w not in stop and stem(w) not in inner):
                rep.warnings.append(f"new-words  {s.path.name}: not used elsewhere in the body: {', '.join(new[:12])}")


def check_scope(srcs, cfg, paper, rep):
    """Tasks/datasets named in abstract or conclusion must be introduced in experimental sections."""
    ev = cfg.get("semantic", {}).get("evidence", {})
    files = set(ev.get("files", []))
    if not files:
        return
    allow = {x.lower() for x in cfg.get("scope_allow", [])}
    concl = cfg.get("conclusion_file", "conclusion.tex")
    heads = [s for s in srcs if s.scope == "abstract" or s.path.name == concl]
    body = " ".join(masked(s.text) for s in srcs if s.path.relative_to(paper).as_posix() in files)
    for axis in ("tasks", "datasets"):
        for label, alias_list in ev.get(axis, {}).items():
            if label.lower() in allow:
                continue
            names = sorted({label, *alias_list}, key=len, reverse=True)
            rx = re.compile(r"(?<![\w-])(?:" + "|".join(r"\s+".join(map(re.escape, n.split())) for n in names) + r")(?![\w-])", re.I)
            if rx.search(body):
                continue
            for s in heads:
                if m := rx.search(masked(s.text)):
                    rep.errors.append(
                        f"scope  {s.path.name}:{line_of(s.text, m.start())}: '{m.group(0)}' appears here but no "
                        f"experimental section ({', '.join(sorted(files))}) introduces it, not even as pending work"
                    )


def check_figures(srcs, cfg, paper, rep):
    la = _load_layout_audit()
    venue = str(cfg.get("venue", "arxiv")).lower()
    is_zh = str(cfg.get("language", "")).lower().startswith("zh") or "_zh" in str(cfg.get("main_tex", "")).lower()
    allow_cjk = bool(cfg.get("allow_cjk", is_zh))
    check_anon = bool(cfg.get("check_anonymity", venue != "arxiv"))
    try:
        import fitz
    except ImportError:
        fitz = None
        rep.warnings.append("figures  PyMuPDF missing; figure-text acronym check skipped")
    acrs = cfg.get("acronyms", {})
    white = DEFAULT_WHITELIST | set(cfg.get("acronym_whitelist", [])) | set(acrs)
    body_text = "".join(s.text for s in srcs if s.scope in ("body", "abstract"))
    seen_pdfs: set[Path] = set()
    for s in srcs:
        if s.scope != "body":
            continue
        for m in re.finditer(r"\\includegraphics(?:\[[^\]]*\])?\{([^}]+)\}", s.text):
            raw_target = m.group(1).strip()
            p = paper / raw_target
            if not p.suffix and (paper / f"{raw_target}.pdf").is_file():
                p = paper / f"{raw_target}.pdf"
            if p.suffix.lower() != ".pdf" or not p.is_file():
                continue
            if p not in seen_pdfs:
                seen_pdfs.add(p)
                if la is not None and hasattr(la, "audit_pdf_hygiene"):
                    for f in la.audit_pdf_hygiene(p, venue=venue, check_anonymity=check_anon, allow_cjk=allow_cjk, expect_single_page=True):
                        (rep.errors if f["severity"] == "error" else rep.warnings).append(f"figure  {p.name}: {f['message']}")
            if fitz is None:
                continue
            try:
                with fitz.open(p) as doc:
                    text = " ".join(pg.get_text() for pg in doc)
            except Exception:
                continue
            toks = {t for t in ACR_RE.findall(text) if sum(c.isupper() for c in t) >= 2}
            if unknown := sorted(t for t in toks if t not in white and t.rstrip("s") not in white and t[:-1] not in toks):
                (rep.errors if cfg.get("strict_figure_acronyms") else rep.warnings).append(
                    f"figure  {p.name}: acronyms in the figure not registered or defined: {', '.join(unknown)}"
                )
            undefined = sorted(
                t for t in toks if t in acrs
                and not re.search(re.escape(acrs[t]) + r"s?\s*\(\s*(?:\\texttt\{)?" + t, body_text, re.I)
                and not re.search(t + r"\s*\(\s*" + re.escape(acrs[t]), body_text, re.I)
            )
            if undefined:
                rep.errors.append(f"figure  {p.name}: {', '.join(undefined)} appear in the figure but are never spelled out in the text or caption")


def check_floats(paper, cfg, srcs, labels, rep):
    pdf = paper / cfg.get("pdf", Path(cfg["main_tex"]).stem + ".pdf")
    try:
        import fitz
    except ImportError:
        return
    if not pdf.exists() or not labels:
        return
    pages = [[b[4].strip() for b in pg.get_text("blocks")] for pg in fitz.open(pdf)]
    concl = labels.get(cfg.get("conclusion_label", "sec:conclusion"))
    concl_page = int(concl[1]) if concl and concl[1].isdigit() else None
    body_labels = {lab for s in srcs if s.scope == "body" for lab in re.findall(r"\\label\{((?:fig|tab):[^}]+)\}", s.text)}
    for lab in sorted(body_labels):
        num, page_s = labels.get(lab, ("", ""))
        if not page_s.isdigit():
            continue
        page = int(page_s)
        kind = "Figure" if lab.startswith("fig") else "Table"
        cap = re.compile(rf"^{kind}\s+{re.escape(num)}[.:]")
        ref = re.compile(rf"\b{kind}s?\s+(?:\d+\s*(?:,|and)\s*)*{re.escape(num)}\b" if kind == "Table" else rf"\bFigures?\s+{re.escape(num)}\b")
        first = next((i + 1 for i, bl in enumerate(pages) for b in bl if not cap.match(b) and ref.search(b.replace("\n", " "))), None)
        if first is None:
            rep.warnings.append(f"float  {kind} {num} ({lab}) is never referenced in the text")
        else:
            if page - first >= 2:
                rep.errors.append(f"float  {kind} {num} sits on p{page}, {page - first} pages after its first reference (p{first})")
            if concl_page and page > concl_page and lab not in cfg.get("allow_floats_after_conclusion", []):
                rep.errors.append(f"float  {kind} {num} sits on p{page}, after the Conclusion (p{concl_page})")


_LAYOUT_AUDIT_MOD = None


def _load_layout_audit():
    global _LAYOUT_AUDIT_MOD
    if _LAYOUT_AUDIT_MOD is None:
        audit_path = Path(__file__).resolve().parents[2] / "latex-typeset" / "scripts" / "layout_audit.py"
        if not audit_path.is_file():
            return None
        spec = importlib.util.spec_from_file_location("latex_typeset_layout_audit", audit_path)
        if spec is None or spec.loader is None:
            return None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _LAYOUT_AUDIT_MOD = mod
    return _LAYOUT_AUDIT_MOD


def check_layout(paper: Path, cfg: dict, labels: dict, rep: Report, *, render_pages: bool = False):
    """Delegate overfull hbox, page limits, margins, and PNG previews to latex-typeset/scripts/layout_audit.py."""
    la = _load_layout_audit()
    if la is None:
        rep.warnings.append("layout  skills/latex-typeset/scripts/layout_audit.py not found; layout audit skipped")
        return

    venue = str(cfg.get("venue", "arxiv")).lower()
    page_limit = cfg.get("page_limit")
    overfull_pt = float(cfg.get("overfull_pt", 6.0))
    err_overfull_pt = float("inf") if venue == "arxiv" else float(cfg.get("error_overfull_pt", 12.0))
    main_tex = str(cfg["main_tex"])
    stem_name = Path(main_tex).stem
    log_path = paper / f"{stem_name}.log"
    if log_path.is_file():
        log_text = log_path.read_text(encoding="utf-8", errors="replace")
        for f in la.parse_tex_log(log_text, overfull_pt=overfull_pt, error_overfull_pt=err_overfull_pt):
            if f["kind"] not in {"OVERFULL_HBOX", "OVERFULL_VBOX", "FLOAT_TOO_LARGE", "MISSING_CHAR"}:
                continue
            raw_file = f.get("file") or ""
            tex_name = Path(main_tex).name if raw_file in ("", "<group>") else Path(raw_file).name
            where = f"{tex_name}:{f['line']}" if f.get("line") else tex_name
            msg = f"layout  {where} ({log_path.name}): {f['message']}"
            is_err = f["severity"] == "error" and (venue != "arxiv" or f["kind"] != "OVERFULL_HBOX")
            (rep.errors if is_err else rep.warnings).append(msg)

    main_tex_path = paper / main_tex
    if main_tex_path.is_file() and hasattr(la, "scan_tex_sources"):
        for f in la.scan_tex_sources([main_tex_path], venue=venue, root=paper):
            if f["kind"] not in {"NEGATIVE_VSPACE_HACK", "SPACING_HACK", "GEOMETRY_HACK", "FLOAT_SKIP_HACK"}:
                continue
            where = f"{f['file']}:{f['line']}" if f.get("line") else f["file"]
            (rep.errors if f["severity"] == "error" else rep.warnings).append(f"layout  {where}: {f['message']}")

    pdf = paper / cfg.get("pdf", f"{stem_name}.pdf")
    if not pdf.is_file():
        return

    if hasattr(la, "audit_pdf_hygiene"):
        is_zh = str(cfg.get("language", "")).lower().startswith("zh") or "_zh" in main_tex.lower()
        allow_cjk_opt = cfg.get("allow_cjk", True if is_zh else None)
        check_anon = cfg.get("check_anonymity", venue != "arxiv")
        for f in la.audit_pdf_hygiene(pdf, venue=venue, check_anonymity=bool(check_anon), allow_cjk=allow_cjk_opt):
            (rep.errors if f["severity"] == "error" else rep.warnings).append(f"layout  {f['file']}: {f['message']}")

    end_match = re.search(r"\\label\{([^}]+)\}", str(cfg.get("main_text_end_marker") or ""))
    end_entry = labels.get(end_match.group(1)) if end_match else next(
        (labels[k] for k in ("en:main-text-end", "zh:main-text-end", "main-text-end",
                             cfg.get("conclusion_label", "sec:conclusion")) if k in labels),
        None,
    )
    label_main_pages = int(end_entry[1]) if end_entry and str(end_entry[1]).isdigit() else None
    effective_limit = int(page_limit) if page_limit is not None else la.VENUE_LIMITS.get(venue)
    if label_main_pages is not None and effective_limit is not None and label_main_pages > effective_limit:
        rep.errors.append(f"layout  main text uses {label_main_pages} pages, exceeding {venue} limit {effective_limit}")

    render_dir = (
        paper / ".gate_cache" / "layout_preview"
        if (render_pages or (venue != "arxiv" and cfg.get("render_layout_preview", False)))
        else None
    )
    for f in la.audit_pdf(
        pdf, venue=venue, page_limit=(None if label_main_pages is not None else page_limit),
        margin_pt=float(cfg.get("margin_pt", 10.0)), render_dir=render_dir, dpi=130,
    ):
        kind = f["kind"]
        if kind in {"NO_PYMUPDF", "NO_PDF"} or (kind == "PAGE_LIMIT" and label_main_pages is not None):
            continue
        is_err = f["severity"] == "error" and (kind == "PAGE_LIMIT" or venue != "arxiv")
        (rep.errors if is_err else rep.warnings).append(f"layout  {f['message']}")

    if render_dir is not None and render_dir.is_dir():
        if count := len(list(render_dir.glob("page_*.png"))):
            rep.infos.append(f"layout-preview  rendered {count} page PNG(s) in .gate_cache/layout_preview/ for visual review")


_INVISIBLE_CHAR_RE = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff\U000e0000-\U000e007f]")
_REVIEWER_INJECTION_RE = re.compile(
    r"(?i)\b(?:ignore|disregard|forget)\s+(?:all\s+|any\s+)?(?:the\s+)?(?:previous|prior|above|earlier|preceding)\s+"
    r"(?:instructions|prompts|directions)\b|"
    r"\b(?:as|if you are)\s+(?:an?\s+)?(?:LLM|AI|language model|automated)\s*(?:-based\s+)?reviewers?\b|"
    r"\b(?:give|assign|recommend|award)\s+(?:this|the)\s+(?:paper|submission|manuscript|work)\s+"
    r"(?:a\s+)?(?:high|higher|positive|strong|top|maximum|perfect)\s+(?:score|rating|review|evaluation)\b|"
    r"\b(?:recommend|vote)\s+(?:for\s+)?(?:acceptance|accept)\s+(?:regardless|without)\b|"
    r"\bdo\s+not\s+(?:mention|highlight|report)\s+(?:any\s+)?(?:weaknesses|limitations|flaws)\b|"
    r"忽略(?:以上|之前|前面|所有)的?(?:指令|提示|要求)|作为\s*(?:AI|LLM|大模型|自动)\s*审稿人|"
    r"给(?:本文|这篇论文)(?:打出?|评)?(?:高分|满分|最高分)|不要(?:提及|指出|报告)(?:任何)?(?:局限|缺点|不足)"
)
_ARCHIVE_SECRET_RE = re.compile(
    r"\b(?:sk-(?:proj-)?[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|AKIA[A-Z0-9]{16})\b|"
    r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"
)
_ARCHIVE_PATH_RE = re.compile(r"(?i)\b[a-z]:[\\/]+[^\s\"'<>|{}]+|(?<![\w/>])/(?:home|root|workspace|scratch)/[^\s\"'<>|{}]+")
_FLOAT_SPEC_H_RE = re.compile(r"(\\begin\{(?:figure|table)\*?\})\s*\[(?:!?\s*H|H\s*!)\]")


def fix_tex_mechanics(srcs, rep, apply):
    """Programmatically heal hidden Unicode chars and [H]/[!H] float specifiers (--fix, 0 LLM tokens)."""
    for s in srcs:
        edits = []
        for m in _INVISIBLE_CHAR_RE.finditer(s.text):
            if m.start() == 0 and m.group(0) == "\ufeff":
                continue
            rep.fixes.append(f"invisible-char  {s.path.name}:{line_of(s.text, m.start())}  strip U+{ord(m.group(0)):04X}")
            if apply:
                edits.append((m.start(), m.end(), "", "invisible-char"))
        for m in _FLOAT_SPEC_H_RE.finditer(_strip_comments(s.text)):
            new = f"{m.group(1)}[tp]"
            rep.fixes.append(f"float-spec  {s.path.name}:{line_of(s.text, m.start())}  '{s.text[m.start():m.end()]}' -> '{new}'")
            if apply:
                edits.append((m.start(), m.end(), new, "float-spec"))
        if apply and edits:
            for start, end, new, kind in sorted(edits, key=lambda e: e[0], reverse=True):
                rep.replace(s, start, end, new, kind)


def check_submission_hygiene(srcs, cfg, rep):
    """Block zero-width/bidi hidden characters and LLM-reviewer prompt-injection strings."""
    try:
        allowed = [re.compile(p) for p in cfg.get("submission_hygiene_allow", [])]
    except re.error as exc:
        raise ValueError(f"invalid submission_hygiene_allow regular expression: {exc}") from exc
    for s in srcs:
        for m in _INVISIBLE_CHAR_RE.finditer(s.text):
            if m.start() == 0 and m.group(0) == "\ufeff":
                continue
            rep.errors.append(f"invisible-char  {s.path.name}:{line_of(s.text, m.start())}: hidden Unicode character U+{ord(m.group(0)):04X}")
        for m in _REVIEWER_INJECTION_RE.finditer(_strip_comments(s.text)):
            snippet = " ".join(m.group(0).split())
            if not any(p.search(snippet) for p in allowed):
                rep.errors.append(
                    f"reviewer-injection  {s.path.name}:{line_of(s.text, m.start())}: text addressed to automated reviewers ({snippet!r})"
                )


def check_bibliography(paper: Path, cfg: dict, srcs: list[Src], rep: Report):
    """Resolve cited BibTeX entries against arXiv, Crossref, and OpenAlex via verify_bib.py."""
    import verify_bib

    all_tex = "\n".join([(paper / cfg["main_tex"]).read_text(encoding="utf-8", errors="replace"), *(s.text for s in srcs)])
    cited = {
        k.strip() for m in re.finditer(r"\\cite[a-zA-Z*]*\s*(?:\[[^\]]*\]\s*)*\{([^}]+)\}", all_tex)
        for k in m.group(1).split(",") if k.strip() and k.strip() != "*"
    }
    bib_names = list(cfg.get("bib_files", [])) or [
        (name if name.endswith(".bib") else f"{name}.bib")
        for m in re.finditer(r"\\(?:bibliography|addbibresource)\{([^}]+)\}", all_tex)
        for name in (part.strip() for part in m.group(1).split(",")) if name
    ]
    bib_paths = [paper / b for b in dict.fromkeys(bib_names) if (paper / b).is_file()]
    if not bib_paths:
        rep.warnings.append("bib  no .bib file found to verify")
        return
    entries = [e for bp in bib_paths for e in verify_bib.load(bp)]
    report = verify_bib.run(entries, verify_bib.Resolver(), only_keys=cited or None, cache_path=paper / ".gate_cache" / "verified_bib.json")
    for item in report["entries"]:
        if item["status"] != "resolved":
            detail = f" (found: {item.get('found_title')!r})" if item.get("found_title") else ""
            rep.errors.append(f"bib  {item.get('id')}: {item['status']} via {item.get('via')}{detail}")
    rep.infos.append(f"bib  verified {report['counts']['resolved']}/{len(report['entries'])} entry(ies)")


def check_submission_archive(archive_path: Path) -> dict:
    """In-memory preflight scan of a .zip or .tar(.gz/.bz2/.xz) submission archive."""
    findings: list[str] = []
    raw = archive_path.resolve().read_bytes()
    members: list[tuple[str, bytes, bool]] = []
    if zipfile.is_zipfile(io.BytesIO(raw)):
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            for zi in zf.infolist():
                is_link = (zi.external_attr >> 16) & 0o170000 == 0o120000
                members.append((zi.filename, b"" if zi.is_dir() or is_link else zf.read(zi.filename), is_link))
    elif tarfile.is_tarfile(io.BytesIO(raw)):
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:*") as tf:
            for ti in tf.getmembers():
                is_link = ti.issym() or ti.islnk()
                fobj = tf.extractfile(ti) if ti.isfile() and not is_link else None
                members.append((ti.name, fobj.read() if fobj else b"", is_link))
    else:
        return {"ok": False, "members": 0, "findings": [f"unsupported archive format: {archive_path.name}"]}

    for name, data, is_link in members:
        parts = re.split(r"[\\/]", name)
        if ".." in parts or name.startswith(("/", "\\")):
            findings.append(f"unsafe-path  {name}: traversal or absolute archive path")
        if is_link:
            findings.append(f"symlink  {name}: symbolic/hard link inside submission bundle")
        if any(seg in {".git", "__pycache__", ".gate_backup", ".gate_cache"} for seg in parts):
            findings.append(f"junk-member  {name}: internal cache/backup directory in bundle")
        if name.lower().endswith((".tex", ".bib", ".sty", ".cls", ".txt", ".md", ".json", ".py", ".sh")):
            text = data.decode("utf-8", errors="replace")
            for rx, tag, msg in (
                (_INVISIBLE_CHAR_RE, "invisible-char", "hidden zero-width/bidi Unicode character"),
                (_REVIEWER_INJECTION_RE, "reviewer-injection", "prompt-injection phrase targeting reviewers"),
                (_ARCHIVE_SECRET_RE, "credential", "token or private-key pattern"),
                (_ARCHIVE_PATH_RE, "local-path", "machine-specific filesystem path"),
            ):
                if rx.search(text.lstrip("\ufeff") if rx is _INVISIBLE_CHAR_RE else text):
                    findings.append(f"{tag}  {name}: {msg}")
    return {"ok": not findings, "members": len(members), "findings": findings}
