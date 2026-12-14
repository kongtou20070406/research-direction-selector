"""Body-only parenthetical hygiene, engineering spec-clutter, and lead-in-gated contribution checks (0 LLM tokens).

Pure helper module imported by `paper_narrative_checks.py` (never a standalone CLI entry).
Excludes Abstract, floats/captions, tables, theorem/proof/algorithm/code environments, and Appendix
from main-body density while preserving byte-offset stability for accurate span reporting.
"""

from __future__ import annotations

import re
from typing import Any

import latex_text

_APPENDIX_RE = re.compile(r"\\appendix\b|\\begin\{appendices\}")
_SECTION_RE = re.compile(r"\\section\*?(?:\[[^\]]*\])?\{((?:[^{}]|\{(?:[^{}]|\{[^{}]*\})*\})*)\}")
_BODY_ENV_RE = re.compile(
    r"\\begin\{(?P<env>figure\*?|table\*?|tabular\*?|tabularx|tabulary|longtable|"
    r"equation\*?|align\*?|gather\*?|multline\*?|theorem\*?|lemma\*?|proposition\*?|"
    r"corollary\*?|proof\*?|definition\*?|algorithm\*?|algorithmic|verbatim|lstlisting|minted|thebibliography|tikzpicture)\}"
    r".*?\\end\{(?P=env)\}",
    re.S,
)
_CITE_CMD_RE = re.compile(r"\\(?:[Cc]ite[a-zA-Z]*\*?|nocite\*?)(?:\[[^\]]*\])*\{[^{}]*\}")
_REF_SUB_RE = re.compile(r"\\(?:ref|cref|Cref|autoref|eqref)\{[^}]+\}\s*\([a-zA-Z0-9]+\)")
_HEADING_START_RE = re.compile(r"\\(?P<cmd>appendix|section|subsection|subsubsection|paragraph)\*?(?![A-Za-z])")
_BLANK_SEP_RE = re.compile(r"\n[ \t]*\n|\\par\b")

_SPEC_CLUTTER_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "software_pin",
        re.compile(
            r"\b(?:MuJoCo|PyTorch|TensorFlow|JAX|CUDA|cuDNN|Python|NumPy|SciPy|OpenCV)"
            r"\s*(?:version\s*)?\d+(?:\.\d+)+(?:[A-Za-z0-9.+_-]*)?",
            re.I,
        ),
    ),
    (
        "gpu_sku",
        re.compile(
            r"\b(?:(?:NVIDIA\s+)?(?:A100|H100|H800|V100|A6000|RTX\s*\d{3,4})(?:[- ]\d+\s*GB)?"
            r"|NVIDIA\s+L4|L4[- ]24\s*GB|(?:exclusive|single|one|on\s+an?)\s+L4|L4\s+GPUs?)\b",
            re.I,
        ),
    ),
    (
        "tensor_spec",
        re.compile(
            r"\b\d+\s*[x×]\s*\d+\b(?:\s+[A-Za-z0-9_+-]+){0,4}\s+"
            r"(?:patch|tensor|feature|proprio)\b",
            re.I,
        ),
    ),
    (
        "win_loss_tally",
        re.compile(
            r"(?:\+\s*\d+\s*/\s*-\s*\d+\s*wins?"
            r"|\b\d+\s+wins?\s*/\s*\d+\s+loss(?:es)?\b)",
            re.I,
        ),
    ),
)
_SPEC_EXEMPT_SECTION_RE = re.compile(
    r"(?:experimental\s+setup|implementation\s+details|reproducibility|"
    r"实验设置|实现细节|复现实验|实验配置)",
    re.I,
)
_CONTRIB_CUE_RE = re.compile(
    r"\bcontributions?\b"
    r"|\bwe\s+make\b[^.!?。！？]{0,100}\bcontributions?\b"
    r"|\bour\s+main\s+contributions?\b"
    r"|(?:本文|我们的?|主要)贡献",
    re.I,
)
_FINDINGS_CUE_RE = re.compile(
    r"\b(?:main\s+findings|key\s+findings|findings|observations?|takeaways?)\b"
    r"|三项核心发现|核心发现|主要发现",
    re.I,
)
_BOUNDARY_HEADLINE_RE = re.compile(
    r"\b(?:(?:ranking|performance|task-dependent)\s+reversal|(?:operating|failure|applicability|validity)\s+boundar(?:y|ies)|"
    r"failure\s+modes?|limitations?|negative\s+results?|where\s+\w+\s+fails?|breakdown)\b"
    r"|排序反转|失效边界|适用边界|局限性|失败模式|负结果",
    re.I,
)


def _blank_preserve(text: str) -> str:
    return "".join(ch if ch in "\r\n" else " " for ch in text)


def _find_unescaped(text: str, token: str, start: int) -> int:
    pos = start
    while True:
        pos = text.find(token, pos)
        if pos < 0:
            return -1
        bs, cur = 0, pos - 1
        while cur >= 0 and text[cur] == "\\":
            bs += 1
            cur -= 1
        if bs % 2 == 0:
            return pos
        pos += len(token)


def mask_math_preserve(tex: str) -> str:
    """Mask $...$, $$...$$, \\(...\\), \\[...\\] without changing offsets or newlines."""
    chars = list(tex)
    pos, n = 0, len(tex)
    while pos < n:
        if tex[pos] == "\\":
            if tex.startswith(r"\(", pos):
                close = _find_unescaped(tex, r"\)", pos + 2)
                end = n if close < 0 else close + 2
            elif tex.startswith(r"\[", pos):
                close = _find_unescaped(tex, r"\]", pos + 2)
                end = n if close < 0 else close + 2
            else:
                pos += 2
                continue
        elif tex.startswith("$$", pos):
            close = _find_unescaped(tex, "$$", pos + 2)
            end = n if close < 0 else close + 2
        elif tex[pos] == "$":
            close = _find_unescaped(tex, "$", pos + 1)
            end = n if close < 0 else close + 1
        else:
            pos += 1
            continue
        for idx in range(pos, end):
            if chars[idx] not in "\r\n":
                chars[idx] = " "
        pos = end
    return "".join(chars)


def _match_braced_arg(tex: str, open_pos: int) -> tuple[str, int]:
    if open_pos >= len(tex) or tex[open_pos] != "{":
        return "", open_pos
    depth, pos = 0, open_pos
    while pos < len(tex):
        if tex[pos] == "\\":
            pos += 2
            continue
        if tex[pos] == "{":
            depth += 1
        elif tex[pos] == "}":
            depth -= 1
            if depth == 0:
                return tex[open_pos + 1 : pos], pos + 1
        pos += 1
    return tex[open_pos + 1 :], len(tex)


def _mask_braced_commands_preserve(tex: str, names: tuple[str, ...]) -> str:
    pattern = re.compile(r"\\(?:" + "|".join(map(re.escape, names)) + r")\*?(?:\[[^\]]*\])*\{")
    chars = list(tex)
    for m in pattern.finditer(tex):
        _, end = _match_braced_arg(tex, m.end() - 1)
        for idx in range(m.start(), end):
            if chars[idx] not in "\r\n":
                chars[idx] = " "
    return "".join(chars)


def _mask_nonbody_preserve(tex: str) -> str:
    masked = _BODY_ENV_RE.sub(lambda m: _blank_preserve(m.group(0)), tex)
    masked = re.sub(r"\\begin\{abstract\}.*?\\end\{abstract\}", lambda m: _blank_preserve(m.group(0)), masked, flags=re.S)
    masked = _mask_braced_commands_preserve(masked, ("caption", "captionof"))
    masked = _CITE_CMD_RE.sub(lambda m: _blank_preserve(m.group(0)), masked)
    masked = _REF_SUB_RE.sub(lambda m: _blank_preserve(m.group(0)), masked)
    return mask_math_preserve(masked)


def _heading_event(tex: str, pos: int) -> tuple[int, str, str] | None:
    m = _HEADING_START_RE.match(tex, pos)
    if not m:
        return None
    cmd = m.group("cmd")
    if cmd == "appendix":
        return m.end(), cmd, ""
    cur = m.end()
    while cur < len(tex) and tex[cur].isspace():
        cur += 1
    if cur < len(tex) and tex[cur] == "[":
        depth, cur = 1, cur + 1
        while cur < len(tex) and depth:
            if tex[cur] == "\\":
                cur += 2
                continue
            if tex[cur] == "[":
                depth += 1
            elif tex[cur] == "]":
                depth -= 1
            cur += 1
        while cur < len(tex) and tex[cur].isspace():
            cur += 1
    if cur >= len(tex) or tex[cur] != "{":
        return None
    title, end = _match_braced_arg(tex, cur)
    return end, cmd, title


def location_span(tex: str, start: int, end: int, rel: str) -> str:
    start = max(0, min(start, len(tex)))
    end = max(start, min(end, len(tex)))
    last = max(start, end - 1)
    line = tex.count("\n", 0, start) + 1
    col = start - (tex.rfind("\n", 0, start) + 1) + 1
    end_line = tex.count("\n", 0, last) + 1
    end_col = last - (tex.rfind("\n", 0, last) + 1) + 1
    return f"{rel}:{line}:{col}-{end_line}:{end_col}"


def extract_body_paragraphs(raw: str, rel: str) -> list[dict[str, Any]]:
    """Return position-stable body paragraphs; never join across files or headings."""
    clean = latex_text.strip_tex_comments(raw)
    begin_doc = re.search(r"\\begin\{document\}", clean)
    if begin_doc:
        base = begin_doc.end()
    elif re.search(r"\\documentclass\b", clean):
        first_h = _HEADING_START_RE.search(clean)
        base = first_h.start() if first_h else len(clean)
    else:
        base = 0
    if base >= len(clean):
        return []

    masked = _mask_nonbody_preserve(clean)
    events: list[tuple[int, int, str, str, str]] = []
    for m in _HEADING_START_RE.finditer(masked, base):
        ev = _heading_event(masked, m.start())
        if ev:
            events.append((m.start(), ev[0], "heading", ev[1], ev[2]))
    for m in _BLANK_SEP_RE.finditer(masked, base):
        events.append((m.start(), m.end(), "separator", "", ""))
    events.sort(key=lambda item: (item[0], 0 if item[2] == "heading" else 1))

    app_m = _APPENDIX_RE.search(clean)
    app_pos = app_m.start() if app_m else len(clean) + 1
    ctx = {"section": "", "subsection": "", "subsubsection": "", "paragraph": ""}
    paragraphs: list[dict[str, Any]] = []

    def emit(start: int, end: int) -> None:
        if end <= start:
            return
        tex_seg = masked[start:end]
        plain = latex_text.latex_to_text(tex_seg).strip()
        if not plain:
            return
        word_units = len(re.findall(r"[A-Za-z]+", plain)) + len(re.findall(r"[\u4e00-\u9fff]", plain))
        if word_units == 0:
            return
        sec_path = " / ".join(ctx[k] for k in ("section", "subsection", "subsubsection", "paragraph") if ctx[k])
        paragraphs.append({
            "tex": tex_seg,
            "text": plain,
            "word_units": word_units,
            "section_path": sec_path,
            "in_appendix": start >= app_pos,
            "location": location_span(clean, start, end, rel),
        })

    last = base
    for start, end, kind, cmd, title in events:
        if start > last:
            emit(last, start)
        if kind == "heading":
            if cmd == "section":
                ctx.update(section=title, subsection="", subsubsection="", paragraph="")
            elif cmd == "subsection":
                ctx.update(subsection=title, subsubsection="", paragraph="")
            elif cmd == "subsubsection":
                ctx.update(subsubsection=title, paragraph="")
            elif cmd == "paragraph":
                ctx["paragraph"] = title
        last = max(last, end)
    emit(last, len(masked))
    return paragraphs


def scan_parentheticals(text: str) -> list[dict[str, Any]]:
    """Scan complete balanced outer spans; nested content is reported once on the outer span."""
    pairs = {"(": ")", "（": "）"}
    found: list[dict[str, Any]] = []
    pos, n = 0, len(text)
    while pos < n:
        opener = text[pos]
        if opener not in pairs:
            pos += 1
            continue
        closer = pairs[opener]
        depth, cur = 0, pos
        while cur < n:
            if text[cur] == opener:
                depth += 1
            elif text[cur] == closer:
                depth -= 1
                if depth == 0:
                    break
            cur += 1
        if depth == 0:
            inner = text[pos + 1 : cur]
            found.append({"start": pos, "end": cur + 1, "inner": inner, "nested": any(ch in inner for ch in "()（）")})
            pos = cur + 1
        else:
            pos += 1
    return found


def paren_kind(inner: str) -> str:
    """Classify a parenthetical inner span; returns 'clutter' only for explanatory/stuffed spans."""
    val = " ".join(inner.split()).strip()
    if not val or re.fullmatch(r"[\s,;:.]+", val):
        return "empty"
    if re.fullmatch(r"[A-Z][A-Za-z0-9/-]{1,15}", val) and sum(c.isupper() for c in val) >= 2:
        return "acronym"
    if re.fullmatch(r"[A-Za-z]", val):
        return "label"
    if re.fullmatch(r"(?:left|right|top|bottom|middle|center|inset)", val, re.I):
        return "panel"
    if re.fullmatch(r"[-+]?\d+(?:\.\d+)?\s*(?:%|x|×)?", val, re.I):
        return "number"
    if len(val) <= 45 and not any(ch in val for ch in ";；()（）") and re.fullmatch(
        r"(?:n\s*=\s*\d+|p\s*(?:<|>|<=|>=|=|≤|≥)\s*0?\.\d+|95\s*%\s*CI\s*[:=]?\s*[\[\(]?[-+]?\d+(?:\.\d+)?\s*(?:,|–|-|to)\s*[-+]?\d+(?:\.\d+)?[\]\)]?|[-+]?\d+(?:\.\d+)?\s*±\s*\d+(?:\.\d+)?\s*%?)",
        val,
        re.I,
    ):
        return "stat"
    if re.fullmatch(r"(?:e\.g\.?|i\.e\.?)(?:\s*,[^;；]{0,55})?", val, re.I) and not any(ch in val for ch in "()（）;；"):
        return "example"
    if re.fullmatch(r"(?:Eq\.?|Equation|Table|Tab\.?|Fig\.?|Figure|Sec\.?|Section|Appendix)\s*(?:~|\s)\s*[A-Za-z0-9.]+", val, re.I):
        return "crossref"
    if re.fullmatch(r"see\s+(?:Eq\.?|Equation|Fig\.?|Figure|Table|Tab\.?|Sec\.?|Section|Appendix)\s*(?:\(\s*[A-Za-z0-9.]+\s*\)|(?:~|\s)\s*[A-Za-z0-9.]+)", val, re.I):
        return "see_crossref"
    if re.fullmatch(r"(?:see\s+)?[A-Z][A-Za-z-]+(?:\s+(?:and|&)\s+[A-Z][A-Za-z-]+|\s+et\s+al\.)?(?:,\s*(?:19|20)\d{2}[a-z]?|\s*\((?:19|20)\d{2}[a-z]?\))", val):
        return "citation"
    return "clutter"


def is_multi_citation_paren(inner: str) -> bool:
    if ";" not in inner and "；" not in inner:
        return False
    parts = [p.strip() for p in re.split(r"[;；]", inner) if p.strip()]
    if len(parts) < 2:
        return False
    return all(re.search(r"(?:(?:19|20)\d{2}[a-z]?|\bet\s+al\.)", part) for part in parts)


def is_semicolon_stuffed(inner: str) -> bool:
    if (";" not in inner and "；" not in inner) or is_multi_citation_paren(inner):
        return False
    parts = [p.strip() for p in re.split(r"[;；]", inner) if p.strip()]
    return len(parts) >= 3 or (len(parts) >= 2 and len(inner.strip()) >= 75)


def profile_body_parentheticals(paragraphs: list[dict[str, Any]]) -> dict[str, Any]:
    word_units = 0
    hits: list[dict[str, Any]] = []
    type_counts = {"nested": 0, "long": 0, "semicolon": 0, "other": 0}
    for para in paragraphs:
        word_units += para["word_units"]
        for p in scan_parentheticals(para["text"]):
            if paren_kind(p["inner"]) != "clutter" or is_multi_citation_paren(p["inner"]):
                continue
            is_long = len(p["inner"]) >= 140
            is_semi = is_semicolon_stuffed(p["inner"])
            if p["nested"]:
                type_counts["nested"] += 1
            if is_long:
                type_counts["long"] += 1
            if is_semi:
                type_counts["semicolon"] += 1
            if not p["nested"] and not is_long and not is_semi:
                type_counts["other"] += 1
            hits.append({"inner": p["inner"], "location": f"{para['location']}#paren:{p['start']}-{p['end']}"})
    density = len(hits) * 1000.0 / max(1, word_units)
    return {
        "word_units": word_units,
        "count": len(hits),
        "density_per_1k": density,
        "types": type_counts,
        "positions": [h["location"] for h in hits],
        "hits": hits,
    }


def spec_clutter_hits(text: str) -> list[tuple[str, str, int, int]]:
    hits: list[tuple[str, str, int, int]] = []
    for cat, pat in _SPEC_CLUTTER_PATTERNS:
        for m in pat.finditer(text):
            hits.append((cat, m.group(0), m.start(), m.end()))
    deduped: list[tuple[str, str, int, int]] = []
    for h in sorted(hits, key=lambda item: (item[2], -(item[3] - item[2]))):
        if not any(h[2] < old[3] and old[2] < h[3] for old in deduped):
            deduped.append(h)
    return deduped


def is_spec_exempt_section(section_path: str) -> bool:
    return bool(_SPEC_EXEMPT_SECTION_RE.search(section_path or ""))


def _last_sentence_before(tex: str, pos: int) -> str:
    before = tex[max(0, pos - 800) : pos]
    before = re.sub(r"\\(?:section|subsection|subsubsection|paragraph)\*?(?:\[[^\]]*\])?\{[^{}]*\}", " ", before)
    before = latex_text.latex_to_text(before)
    sents = [s.strip() for s in re.split(r"(?<=[.!?。！？])\s+", before) if s.strip()]
    return sents[-1] if sents else before[-300:].strip()


def _headline_from_item(item: str) -> str:
    stripped = item.lstrip()
    for pat in (r"\\(?:textbf|emph|textit)\*?\{", r"\\paragraph\*?\{"):
        m = re.match(pat, stripped) if pat.startswith(r"\\(?:textbf") else re.search(pat, stripped)
        if m:
            head, _ = _match_braced_arg(stripped, m.end() - 1)
            return head.strip()
    return ""


def contribution_boundary_hits(clean: str, rel: str) -> list[dict[str, str]]:
    """Flag boundary/reversal headlines ONLY under a contributions lead-in (hard-exempt findings/observations)."""
    sections = list(_SECTION_RE.finditer(clean))
    if not sections:
        return []
    intro_idx = next((i for i, s in enumerate(sections) if re.search(r"\bintro|引言", s.group(1), re.I)), 0)
    sec = sections[intro_idx]
    intro_end = sections[intro_idx + 1].start() if intro_idx + 1 < len(sections) else len(clean)
    intro = clean[sec.end() : intro_end]
    hits: list[dict[str, str]] = []
    for lm in re.finditer(r"\\begin\{(itemize|enumerate)\}(.*?)\\end\{\1\}", intro, re.S):
        lead_in = _last_sentence_before(clean, sec.end() + lm.start())
        if _FINDINGS_CUE_RE.search(lead_in) or not _CONTRIB_CUE_RE.search(lead_in):
            continue
        body = lm.group(2)
        items = list(re.finditer(r"\\item\b", body))
        for i, im in enumerate(items):
            iend = items[i + 1].start() if i + 1 < len(items) else len(body)
            head = _headline_from_item(body[im.end() : iend])
            if not head or not _BOUNDARY_HEADLINE_RE.search(head):
                continue
            a0 = sec.end() + lm.start(2) + im.start()
            a1 = sec.end() + lm.start(2) + iend
            hits.append({"headline": head, "lead_in": lead_in, "location": location_span(clean, a0, a1, rel)})
    return hits
