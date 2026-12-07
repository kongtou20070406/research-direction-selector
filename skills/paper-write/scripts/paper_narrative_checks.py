"""Deterministic bilingual (EN + ZH) narrative, contribution, spine, and hygiene checks for paper_gate.

Low-false-positive, zero-LLM-token guardrails inspired by best-paper empirical laws:
  - High-confidence defects (warning in draft, blocking ERROR under --no-sorry):
      * narr-4dec: 4+ decimal-place numbers in Abstract, Introduction, or Conclusion
      * narr-abs-ci: CI brackets, 95% CI, or p-values inside Abstract
      * narr-nested-brackets: nested (...(...)...) / (...[...]...) / （...（...）...） in story zones
      * narr-paren-bomb: >= 3 top-level non-enumerator parentheticals in a single story sentence
      * story-defensive-contrib: baseline-sufficiency concession / self-sabotage / CI inside Intro contributions
      * story-contrib-bloat: Intro contribution bullet > 2 sentences (or extreme word/char sprawl)
      * unescaped-percent: unescaped '%' immediately after a digit (e.g. `95%` instead of `95\\%`)
  - Advisory craft warnings (always visible in milestone output; opt-in strict via `strict_narrative_warnings`):
      * narr-abs-words / narr-abs-numerals, story-contrib-count, story-toc-header,
        story-defensive-accretion, disclaim-story-hedge, limitations-bloat,
        spine-math-first, title-guardrail, concept-clash.
"""

from __future__ import annotations

import re
from pathlib import Path

from latex_text import mask_tex_comments
from paper_gate_checks import ACR_RE, DEFAULT_WHITELIST, MASK_RES, Report, Src, _split_prose_sentences, line_of, masked

_FOUR_DEC_RE = re.compile(r"(?<![A-Za-z0-9_.\\])(?:\d+\.\d{4,}|\.\d{4,})(?![0-9])")
_ABS_CI_BRACKET_RE = re.compile(
    r"\[\s*[+-]?(?:\\llap\{[^}]*\})?(?:\d+\.\d+|\d+|\.\d+)\s*,\s*"
    r"(?:\\[a-zA-Z,;!]|\s)*[+-]?(?:\d+\.\d+|\d+|\.\d+)\s*\]"
)
_ABS_CI_TEXT_RE = re.compile(
    r"\b\d{2}\s*\\?%\s*(?:bootstrap\s+|cluster\s+|paired\s+)?CIs?\b|\bconfidence\s+intervals?\b|置信区间",
    re.I,
)
_ABS_PVAL_RE = re.compile(
    r"(?<![A-Za-z\\])p(?:\s*_\{[^}]*\}|\s*_[A-Za-z0-9]+)?\s*(?:=|<|\\le|\\leq)\s*(?:\d*\.\d+|\d+\s*\\times\s*10)"
    r"|\bp-values?\b",
    re.I,
)
_NON_STAT_TOKENS_RE = re.compile(
    r"\b(?:Top-\d+|v\d+(?:\.\d+)*|float(?:16|32|64)|bf16|fp(?:8|16|32|64)|int[48]|"
    r"GPT-[2345](?:o)?|Llama-[234]|Qwen[0-9.]*|Phi-[0-9.]*|ResNet-?\d+|CIFAR-?\d+|"
    r"A100|H100|L4|T4|G4|RTX\s*\d+|2D|3D|1D|L\d+)\b",
    re.I,
)
_ENUM_MARKER_RE = re.compile(r"^(?:[a-z]|[ivx]{1,4}|\d{1,2}|[一二三四五六七八九十])$", re.I)
_HAN_RE = re.compile(r"[\u4e00-\u9fff]")
_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9'-]*")

_CONTRIB_CUE_RE = re.compile(
    r"\b(?:contributions?|we\s+contribute|we\s+make|we\s+find|we\s+found|what\s+we\s+find|"
    r"our\s+(?:main\s+|key\s+|central\s+)?(?:findings|results)|in\s+summary|to\s+summari[sz]e)\b|"
    r"(?:本文|我们)(?:的)?(?:主要|核心)?(?:贡献|发现|工作)|贡献(?:如下|包括|总结|概括)",
    re.I,
)
_DEF_LEAD_RE = re.compile(
    r"\b(?:defin(?:e|es|ed|ing|ition|itions)|propert(?:y|ies)|characteristics?|assumptions?)\b|"
    r"(?:定义|性质|假设)(?:如下|包括|为)",
    re.I,
)
_TOC_LABELS = {
    "diagnosis", "empirical diagnosis", "diagnostic", "observation", "observations", "motivation",
    "problem", "problem formulation", "formulation", "identification", "method", "methodology",
    "methods", "framework", "approach", "algorithm", "architecture", "model", "theory",
    "theoretical analysis", "guarantees", "analysis", "boundaries", "boundary", "scope",
    "limitations", "experiments", "empirical evaluation", "evaluation", "validation", "results",
    "empirical results", "protocol", "benchmark", "dataset", "summary", "takeaways",
    "诊断", "现象诊断", "问题定义", "方法", "框架", "算法", "架构", "模型", "理论", "理论分析",
    "实验", "实验验证", "实验结果", "边界", "局限", "局限性", "总结",
}
_EN_CLAIM_VERB_RE = re.compile(
    r"\b(?:is|are|was|were|has|have|can|cannot|must|drives?|causes?|distorts?|breaks?|fails?|"
    r"recovers?|restores?|raises?|improves?|reduces?|cuts?|eliminates?|mitigates?|resolves?|"
    r"outperforms?|matches?|beats?|exceeds?|doubles?|halves?|accelerates?|identifies?|proves?|"
    r"establishes?|shows?|reveals?|demonstrates?|enables?|yields?|provides?|achieves?|suffices?|"
    r"requires?|prevents?|preserves?|unlocks?|decouples?|separates?|stabilizes?|introduces?|proposes?)\b",
    re.I,
)
_DEFENSIVE_CONTRIB_RES = (
    (
        re.compile(
            r"\b(?:already|alone)\s+(?:drives?|captures?|accounts?\s+for|achieves?|provides?|explains?)\s+"
            r"(?:most|nearly\s+all|the\s+bulk|the\s+majority)\b",
            re.I,
        ),
        "credits an existing baseline with already capturing most of the gain inside a headline contribution",
    ),
    (
        re.compile(
            r"\b(?:existing|standard|off-the-shelf|vanilla|binary)\s+[A-Za-z0-9\-]+\s+"
            r"(?:models?\s+|baselines?\s+|methods?\s+)?(?:already|suffices?\s+to)\b",
            re.I,
        ),
        "highlights baseline sufficiency inside a contribution bullet; move regime concessions to Experiments/Limitations",
    ),
    (
        re.compile(r"^\s*(?:While|Although|Though|Even\s+though)\s+[^,]{8,90},\s*(?:our|we)\b", re.I),
        "opens a contribution bullet with a defensive concession clause ('While/Although...'); lead with the positive finding",
    ),
    (
        re.compile(r"\b(?:adds?\s+little|offers?\s+(?:only\s+)?(?:marginal|limited|modest)|is\s+not\s+our\s+contribution|we\s+do\s+not\s+claim)\b", re.I),
        "self-deprecating disclaimer inside a contribution bullet",
    ),
    (
        re.compile(r"(?:现有|已有|标准|简单)[^，。！？]{0,16}(?:已足够|已经足够|已覆盖大部分|已占大部分)|^(?:虽然|尽管)[^，。！？]{4,40}，\s*(?:但)?(?:我们|本文)|(?:仅带来微弱|不是本文(?:的)?贡献|我们不声称)"),
        "defensive concession or self-deprecation inside a Chinese contribution bullet",
    ),
)
_DEFENSIVE_PROSE_RE = re.compile(
    r"\b(?:although|albeit)\b[^.]{12,}|"
    r"\bcaveat\b|"
    r"\b(?:one|readers?|reviewers?)\s+(?:might|may|could)\s+(?:worry|ask|wonder|object|question)\b|"
    r"\bto\s+(?:rule\s+out|address|forestall|guard\s+against)\s+(?:the\s+)?(?:concern|possibility|worry|objection)\b|"
    r"\bwe\s+(?:emphasize|stress|caution|note)\s+that\s+[^.]{0,50}\b(?:not|neither|cannot|only)\b|"
    r"\bthis\s+does\s+not\s+(?:imply|mean|establish)\b|"
    r"(?:需要注意|需要强调|必须指出)[^。！？]{0,20}(?:并非|不是|仅限于|不代表|不能保证)|"
    r"(?:尽管如此|诚然)[^。！？]{4,35}(?:但|仍|尚)",
    re.I,
)
_STORY_HEDGE_PAREN_RE = re.compile(
    r"[\(（]\s*(?:though|although|while|albeit|caveat:|note\s+that|except\s+when|excluding|"
    r"尽管|虽然|注意(?:仅|这)|仅在[^\)）]{2,18}下|除[^\)）]{1,14}外)[^()（）]{8,}[\)）]",
    re.I,
)
_TITLE_HYPE_RE = re.compile(
    r"^\s*(?:beyond\b|towards?\b|rethinking\b|all\s+you\s+need\b|超越|迈向|重新思考)|\bsuffices?\b",
    re.I,
)
_MATH_OPEN_RE = re.compile(r"^\s*(?:\\begin\{(?:equation|align|gather|multline|eqnarray)\*?\}|\\\[|\$\$)")
_LET_OPEN_RE = re.compile(r"^\s*(?:Let|Given|Denote|Formally,?|Consider)\s+\$|^\s*(?:设|令|给定|记)\s*\$", re.I)
_SECTION_CMD_RE = re.compile(r"\\section\*?(?:\[[^\]]*\])?\{((?:[^{}]|\{[^{}]*\})*)\}")
_SUBSEC_CMD_RE = re.compile(r"\\(?:subsection|subsubsection)\*?(?:\[[^\]]*\])?\{((?:[^{}]|\{[^{}]*\})*)\}")
_UNESCAPED_DIGIT_PCT_RE = re.compile(r"(?<!\\)(?:\\\\)*\d%")

_SENSE_CLASH_PROSE = (
    (
        re.compile(r"\bpre-?regist(?:er|ered|ration)\b", re.I),
        re.compile(r"osf\.io|aspredicted|clinicaltrials|registry", re.I),
        "'pre-registered' implies a public timestamped registry; write 'fixed in advance' unless citing a registry URL",
    ),
    (
        re.compile(r"\bseed[- ]noise\b", re.I),
        None,
        "'seed noise' is ambiguous between weight-init and sampling randomness; name the exact variance source",
    ),
)
_SENSE_CLASH_ACRONYMS = (
    ("LR", re.compile(r"likelihood[- ]ratio|linear\s+rank|low[- ]rank", re.I),
     "'LR' clashes with learning rate / logistic regression in ML; spell out custom sense in prose"),
    ("CE", re.compile(r"calibration\s+error|conditional\s+error|causal\s+effect", re.I),
     "'CE' clashes with cross-entropy in ML; spell out custom sense in prose"),
    ("ZS", re.compile(r"zero[- ]solve", re.I),
     "'ZS' clashes with zero-shot in ML; spell out custom sense in prose"),
)


def _trim_appendix(text: str, cfg: dict) -> str:
    cutoff = len(text)
    markers = [str(cfg["main_text_end_marker"])] if cfg.get("main_text_end_marker") else (
        "\\label{en:main-text-end}", "\\label{zh:main-text-end}", "\\label{main-text-end}",
    )
    for mk in markers:
        pos = text.find(mk)
        if 0 <= pos < cutoff:
            cutoff = pos
    if m := re.search(r"\\appendix\b", text[:cutoff]):
        cutoff = m.start()
    return text[:cutoff]


def _classify_section(title: str, stem: str) -> str:
    t = re.sub(r"\\[A-Za-z]+\*?|[{}]", " ", title).lower().strip()
    s = stem.lower()
    if any(k in t for k in ("introduction", "引言", "导言")) or (not t and "intro" in s):
        return "introduction"
    if any(k in t for k in ("limitation", "局限")) or (not t and "limitation" in s):
        return "limitations"
    if any(k in t for k in ("conclusion", "结论", "总结")) or (not t and "conclusion" in s):
        return "conclusion"
    if any(k in t for k in ("related work", "相关工作")) or (not t and "related" in s):
        return "related"
    return "body"


def _iter_sections(srcs: list[Src], cfg: dict):
    """Yield (kind, title, src, base_offset, raw_slice) for main-text abstract and sections."""
    for s in srcs:
        if s.scope not in ("abstract", "body"):
            continue
        trimmed = _trim_appendix(s.text, cfg)
        no_cmt = mask_tex_comments(trimmed)
        abs_m = re.search(r"\\begin\{abstract\}([\s\S]*?)\\end\{abstract\}", no_cmt)
        if abs_m:
            yield "abstract", "Abstract", s, abs_m.start(1), trimmed[abs_m.start(1):abs_m.end(1)]
        elif s.scope == "abstract" or "abstract" in s.path.stem.lower():
            yield "abstract", "Abstract", s, 0, trimmed
            continue

        sec_matches = list(_SECTION_CMD_RE.finditer(no_cmt))
        if not sec_matches:
            if not abs_m:
                kind = _classify_section("", s.path.stem)
                yield kind, s.path.stem, s, 0, trimmed
            continue
        for idx, m in enumerate(sec_matches):
            end = sec_matches[idx + 1].start() if idx + 1 < len(sec_matches) else len(trimmed)
            title = re.sub(r"\s+", " ", re.sub(r"\\[A-Za-z]+\*?|[{}]", " ", m.group(1))).strip()
            kind = _classify_section(title, s.path.stem)
            yield kind, title or s.path.stem, s, m.end(), trimmed[m.end():end]


def _prep_bracket_scan(raw: str) -> str:
    """Mask LaTeX commands, citations, options, and inline math so only visible prose brackets remain."""
    s = mask_tex_comments(raw)
    s = re.sub(r"\\begin\{(?:equation|align|gather|multline|eqnarray|algorithmic|tabular\*?|tabularx|verbatim)\*?\}.*?\\end\{(?:equation|align|gather|multline|eqnarray|algorithmic|tabular\*?|tabularx|verbatim)\*?\}", " ", s, flags=re.S)
    s = re.sub(r"\\\[.*?\\\]|\$\$.*?\$\$", " ", s, flags=re.S)
    s = re.sub(r"(?<!\\)\$[^$]*(?<!\\)\$", " MATH ", s)
    s = re.sub(r"~?\\(?:cite[a-zA-Z]*|[cC]ref|ref|eqref|Eqref|autoref|label|url|href|includegraphics|input)\*?(?:\[[^\]]*\])*\{[^}]*\}", " ", s)
    s = re.sub(r"\\(?:begin|end)\{[^}]*\}(?:\[[^\]]*\])?", " ", s)
    s = re.sub(r"\\(?:item|section|subsection|subsubsection|caption|usepackage|documentclass|paragraph)\*?(?:\[[^\]]*\])", " ", s)
    return s


def _find_nested_brackets(text: str) -> list[str]:
    opens = {"(": ")", "[": "]", "（": "）"}
    closes = {v: k for k, v in opens.items()}
    stack: list[tuple[str, int]] = []
    outer_flagged: set[int] = set()
    spans: list[str] = []
    for idx, ch in enumerate(text):
        if ch in opens:
            if stack and stack[0][1] not in outer_flagged:
                outer_flagged.add(stack[0][1])
            stack.append((ch, idx))
        elif ch in closes:
            if stack and stack[-1][0] == closes[ch]:
                _, st = stack.pop()
                if not stack and st in outer_flagged:
                    spans.append(re.sub(r"\s+", " ", text[st:idx + 1]).strip())
            else:
                stack.clear()
    return spans


def _top_level_parens(sentence: str) -> list[str]:
    opens = {"(": ")", "[": "]", "（": "）"}
    closes = {v: k for k, v in opens.items()}
    stack: list[tuple[str, int]] = []
    groups: list[str] = []
    for idx, ch in enumerate(sentence):
        if ch in opens:
            stack.append((ch, idx))
        elif ch in closes and stack and stack[-1][0] == closes[ch]:
            _, st = stack.pop()
            if not stack:
                inner = sentence[st + 1:idx].strip()
                if not inner or _ENUM_MARKER_RE.fullmatch(inner):
                    continue
                groups.append(sentence[st:idx + 1])
    return groups


def _extract_stat_numerals(prose_text: str) -> list[str]:
    s = _NON_STAT_TOKENS_RE.sub(" ", prose_text)
    s = re.sub(r"(\d)\{,\}(\d{3})", r"\1,\2", s)
    return re.findall(r"(?<![A-Za-z_\\])(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|(?<![A-Za-z0-9_\\])\.\d+", s)


def _extract_contrib_bullets(raw_intro: str, base_offset: int) -> list[dict]:
    """Extract cue-scoped Introduction contribution bullets, excluding definition lists."""
    no_cmt = mask_tex_comments(raw_intro)
    items: list[dict] = []
    for m in re.finditer(r"\\begin\{(itemize|enumerate)\}([\s\S]*?)\\end\{\1\}", no_cmt):
        lead = no_cmt[max(0, m.start() - 420):m.start()]
        if not _CONTRIB_CUE_RE.search(lead) or _DEF_LEAD_RE.search(lead):
            continue
        body = m.group(2)
        body_base = base_offset + m.start(2)
        item_matches = list(re.finditer(r"\\item(?:\[[^\]]*\])?\s*", body))
        for idx, im in enumerate(item_matches):
            end = item_matches[idx + 1].start() if idx + 1 < len(item_matches) else len(body)
            seg = body[im.end():end].strip()
            if not seg:
                continue
            hdr_m = re.match(r"^\\textbf\{([^{}]*(?:\{[^{}]*\}[^{}]*)*)\}\s*([\s\S]*)$", seg)
            header = hdr_m.group(1).strip() if hdr_m else None
            rest = hdr_m.group(2).strip() if hdr_m else seg
            plain_all = re.sub(r"\s+", " ", masked(seg)).strip()
            plain_rest = re.sub(r"\s+", " ", masked(rest)).strip()
            sents = _split_prose_sentences(rest if header else seg)
            items.append({
                "offset": body_base + im.start(),
                "raw": seg,
                "header": re.sub(r"\\[A-Za-z]+\*?|[{}]", " ", header).strip() if header else None,
                "plain": plain_all,
                "rest_plain": plain_rest,
                "sentences": len(sents),
                "en_words": len(_WORD_RE.findall(plain_all)),
                "zh_chars": len(_HAN_RE.findall(plain_all)),
            })
    return items


def _is_toc_header(header: str) -> bool:
    norm = re.sub(r"[.:：。;；,，!！?？\s]+$", "", header).strip()
    low = re.sub(r"\s+", " ", re.sub(r"[^A-Za-z0-9\u4e00-\u9fff\s\-]", " ", norm)).strip().lower()
    if low in _TOC_LABELS:
        return True
    if _HAN_RE.search(norm):
        return False
    words = low.split()
    return 1 <= len(words) <= 6 and not _EN_CLAIM_VERB_RE.search(header)


def check_narrative_craft(srcs: list[Src], cfg: dict, paper: Path, rep: Report, *, strict_freeze: bool = False) -> None:
    """Run bilingual narrative-craft, contribution, spine, and hygiene checks."""
    if cfg.get("disable_narrative_checks"):
        return
    try:
        allowed = [re.compile(p) for p in cfg.get("narrative_checks_allow", [])]
    except re.error as exc:
        raise ValueError(f"invalid narrative_checks_allow regular expression: {exc}") from exc

    strict_all = bool(cfg.get("strict_narrative_warnings"))
    is_neg = bool(cfg.get("negative_result"))

    def emit(check_id: str, loc: str, msg: str, *, hard_on_freeze: bool = False, match_text: str = "") -> None:
        if any(p.search(f"{check_id} {loc} {msg} {match_text}") for p in allowed):
            return
        line = f"{check_id}  {loc}: {msg}"
        if (hard_on_freeze and strict_freeze) or strict_all:
            rep.errors.append(line)
        else:
            rep.warnings.append(line)

    # 1. Title clinical guardrail (check main_tex + sources)
    title_sources: list[tuple[str, str]] = []
    if cfg.get("main_tex"):
        mp = paper / cfg["main_tex"]
        if mp.is_file():
            title_sources.append((mp.name, mp.read_text(encoding="utf-8-sig", errors="replace")))
    title_sources.extend((s.path.name, s.text) for s in srcs if s.scope in ("abstract", "body"))
    seen_title = False
    for fname, raw_t in title_sources:
        if seen_title:
            break
        no_cmt = mask_tex_comments(raw_t)
        if tm := re.search(r"\\title(?:\[[^\]]*\])?\{((?:[^{}]|\{[^{}]*\})*)\}", no_cmt, re.S):
            seen_title = True
            t_plain = " ".join(re.sub(r"\\[A-Za-z]+\*?|[{}]", " ", tm.group(1)).split())
            if hm := _TITLE_HYPE_RE.search(t_plain):
                emit(
                    "title-guardrail",
                    f"{fname}:{line_of(raw_t, tm.start())}",
                    f"title uses promotional/overbroad framing ('{hm.group(0)}'); prefer plain clinical nouns naming objects and domain",
                    match_text=t_plain,
                )

    # 2. Unescaped digit + '%' across all abstract/body sources (catches `95%` commenting out rest of line)
    for s in srcs:
        if s.scope not in ("abstract", "body"):
            continue
        for ln_no, raw_ln in enumerate(s.text.splitlines(), start=1):
            if raw_ln.lstrip().startswith("%"):
                continue
            if m := _UNESCAPED_DIGIT_PCT_RE.search(raw_ln):
                # Skip if an earlier unescaped '%' already started a comment before this match
                pre = raw_ln[:m.start()]
                if re.search(r"(?<!\\)(?:\\\\)*%", pre):
                    continue
                emit(
                    "unescaped-percent",
                    f"{s.path.name}:{ln_no}",
                    f"unescaped '%' after digit ('{m.group(0)}') comments out the rest of the LaTeX line; write '\\%'",
                    hard_on_freeze=True,
                    match_text=raw_ln.strip()[:80],
                )

    # 3. Section-scoped narrative, contribution, spine, and hygiene checks
    joined_body = "\n".join(mask_tex_comments(_trim_appendix(s.text, cfg)) for s in srcs if s.scope in ("abstract", "body"))
    max_abs_en = int(cfg.get("max_abstract_words", 250))
    max_abs_zh = int(cfg.get("max_abstract_zh_chars", 450))
    max_abs_nums = int(cfg.get("max_abstract_numerals", 6))
    max_lim_en = int(cfg.get("max_limitations_words", 350))
    max_lim_zh = int(cfg.get("max_limitations_zh_chars", 650))

    for kind, title, s, base_off, seg in _iter_sections(srcs, cfg):
        prose_masked = masked(seg)
        brack_scan = _prep_bracket_scan(seg)
        is_story = kind in ("abstract", "introduction", "conclusion")

        # 3a. Abstract checks: CI/p-value, length, numeral count, acronym load
        if kind == "abstract":
            no_cmt_seg = mask_tex_comments(seg)
            for rx, label in ((_ABS_CI_BRACKET_RE, "CI bracket"), (_ABS_CI_TEXT_RE, "CI mention"), (_ABS_PVAL_RE, "p-value")):
                for m in rx.finditer(no_cmt_seg):
                    emit(
                        "narr-abs-ci",
                        f"{s.path.name}:{line_of(s.text, base_off + m.start())}",
                        f"{label} '{m.group(0)}' inside Abstract; move CIs/p-values to Experiments and keep clean magnitude anchors",
                        hard_on_freeze=True,
                        match_text=m.group(0),
                    )
            han_n = len(_HAN_RE.findall(prose_masked))
            en_n = len(_WORD_RE.findall(prose_masked))
            if han_n >= 40 and han_n > max_abs_zh:
                emit("narr-abs-words", f"{s.path.name}:{line_of(s.text, base_off)}", f"Chinese Abstract has {han_n} Han chars (guide <= {max_abs_zh})")
            elif han_n < 40 and en_n > max_abs_en:
                emit("narr-abs-words", f"{s.path.name}:{line_of(s.text, base_off)}", f"Abstract has {en_n} words (guide <= {max_abs_en})")

            abs_nums = _extract_stat_numerals(prose_masked)
            if len(abs_nums) > max_abs_nums:
                emit(
                    "narr-abs-numerals",
                    f"{s.path.name}:{line_of(s.text, base_off)}",
                    f"Abstract contains {len(abs_nums)} numerals (target <= {max_abs_nums}: {', '.join(abs_nums[:8])}); keep 2-3 headline anchors",
                )
            abs_acrs = {t for t in ACR_RE.findall(prose_masked) if sum(c.isupper() for c in t) >= 2 and t not in DEFAULT_WHITELIST}
            if len(abs_acrs) > 4:
                emit(
                    "concept-clash",
                    f"{s.path.name}:{line_of(s.text, base_off)}",
                    f"Abstract introduces {len(abs_acrs)} custom acronyms ({', '.join(sorted(abs_acrs)[:6])}); keep <= 4 for cold readers",
                )

        # 3b. Story zones (Abstract / Intro / Conclusion): 4-decimal wall, nested brackets, paren bombing, paren hedges
        if is_story:
            for m in _FOUR_DEC_RE.finditer(prose_masked):
                emit(
                    "narr-4dec",
                    f"{s.path.name}:{line_of(s.text, base_off + m.start())}",
                    f"4+ decimal number '{m.group(0)}' in {title}; round to clean magnitude anchors and keep exact precision in Experiments tables",
                    hard_on_freeze=True,
                    match_text=m.group(0),
                )
            for off_s, sent in _split_prose_sentences(brack_scan, base_offset=base_off):
                nested = _find_nested_brackets(sent)
                if nested:
                    emit(
                        "narr-nested-brackets",
                        f"{s.path.name}:{line_of(s.text, off_s)}",
                        f"nested brackets '{nested[0][:70]}' in {title}; unroll stacked parentheticals",
                        hard_on_freeze=True,
                        match_text=nested[0],
                    )
                top_p = _top_level_parens(sent)
                if len(top_p) >= 3:
                    emit(
                        "narr-paren-bomb",
                        f"{s.path.name}:{line_of(s.text, off_s)}",
                        f"sentence in {title} packs {len(top_p)} parentheticals (max 2); split or drop side notes",
                        hard_on_freeze=True,
                        match_text=sent[:90],
                    )
            for m in _STORY_HEDGE_PAREN_RE.finditer(brack_scan):
                emit(
                    "disclaim-story-hedge",
                    f"{s.path.name}:{line_of(s.text, base_off + m.start())}",
                    f"defensive parenthetical hedge '{m.group(0)[:70]}' in {title}; state scope once in Limitations",
                    match_text=m.group(0),
                )

        # 3c. Introduction contribution list checks
        if kind == "introduction":
            bullets = _extract_contrib_bullets(seg, base_off)
            if len(bullets) > 3:
                emit(
                    "story-contrib-count",
                    f"{s.path.name}:{line_of(s.text, bullets[3]['offset'])}",
                    f"Introduction lists {len(bullets)} contribution bullets (target <= 3); merge into a 3-step causal chain",
                )
            for idx, b in enumerate(bullets, start=1):
                loc = f"{s.path.name}:{line_of(s.text, b['offset'])}"
                if b["header"] and _is_toc_header(b["header"]):
                    emit(
                        "story-toc-header",
                        loc,
                        f"contribution #{idx} header '{b['header']}' is a TOC label; lead with the concrete consequence/claim",
                        match_text=b["header"],
                    )
                if not is_neg:
                    for rx, why in _DEFENSIVE_CONTRIB_RES:
                        if dm := rx.search(b["plain"]):
                            emit("story-defensive-contrib", loc, f"contribution #{idx} {why}", hard_on_freeze=True, match_text=dm.group(0))
                            break
                    if ci_m := (_ABS_CI_TEXT_RE.search(b["raw"]) or _ABS_CI_BRACKET_RE.search(b["raw"])):
                        emit(
                            "story-defensive-contrib",
                            loc,
                            f"contribution #{idx} stuffs CI '{ci_m.group(0)}' into Intro; keep 95% CIs in Experiments",
                            hard_on_freeze=True,
                            match_text=ci_m.group(0),
                        )
                if b["sentences"] > 2 or b["en_words"] > 65 or b["zh_chars"] > 110:
                    emit(
                        "story-contrib-bloat",
                        loc,
                        f"contribution #{idx} has {b['sentences']} sentence(s) ({b['en_words']}w/{b['zh_chars']}zh; limit <= 2 sentences); tighten to one crisp claim",
                        hard_on_freeze=True,
                        match_text=b["plain"][:90],
                    )

        # 3d. Limitations bloat
        if kind == "limitations":
            han_n = len(_HAN_RE.findall(prose_masked))
            en_n = len(_WORD_RE.findall(prose_masked))
            if han_n >= 40 and han_n > max_lim_zh:
                emit("limitations-bloat", f"{s.path.name}:{line_of(s.text, base_off)}", f"Chinese Limitations has {han_n} Han chars (target <= {max_lim_zh}); trim defensive dump")
            elif han_n < 40 and en_n > max_lim_en:
                emit("limitations-bloat", f"{s.path.name}:{line_of(s.text, base_off)}", f"Limitations has {en_n} words (target <= {max_lim_en}); trim defensive rebuttal dump")

        # 3e. Defensive accretion in non-Limitations main sections
        if kind in ("introduction", "body", "conclusion"):
            hits = list(_DEFENSIVE_PROSE_RE.finditer(prose_masked))
            en_n = len(_WORD_RE.findall(prose_masked))
            han_n = len(_HAN_RE.findall(prose_masked))
            denom = (han_n / 800.0) if han_n >= 80 else (en_n / 500.0)
            if len(hits) >= 3 and denom > 0.15 and (len(hits) / denom) > 3.0:
                emit(
                    "story-defensive-accretion",
                    f"{s.path.name}:{line_of(s.text, base_off + hits[0].start())}",
                    f"section '{title}' stacks {len(hits)} defensive caveat/concession clauses; state scope once in Limitations",
                    match_text=hits[0].group(0)[:80],
                )

        # 3f. Math-first subsection opener (consequence before formalism)
        if kind == "body":
            no_cmt_seg = mask_tex_comments(seg)
            sub_spans = [(0, no_cmt_seg)]
            sub_ms = list(_SUBSEC_CMD_RE.finditer(no_cmt_seg))
            if sub_ms:
                sub_spans = [(0, no_cmt_seg[:sub_ms[0].start()])] + [
                    (m.end(), no_cmt_seg[m.end():sub_ms[i + 1].start() if i + 1 < len(sub_ms) else len(no_cmt_seg)])
                    for i, m in enumerate(sub_ms)
                ]
            for sub_off, sub_txt in sub_spans:
                for raw_ln in sub_txt.splitlines():
                    st = raw_ln.strip()
                    if not st or re.match(r"^\\(?:label|vspace|noindent|centering|clearpage|begin\{(?:figure|table)|end\{(?:figure|table)|caption|includegraphics|paragraph)", st):
                        continue
                    if _MATH_OPEN_RE.match(st) or _LET_OPEN_RE.match(st):
                        emit(
                            "spine-math-first",
                            f"{s.path.name}:{line_of(s.text, base_off + sub_off)}",
                            f"section '{title}' opens directly with math/notation ('{st[:50]}'); lead with consequence before formalism",
                            match_text=st[:60],
                        )
                    break

        # 3g. Sense-clash terms & acronyms
        for rx, exempt_rx, why in _SENSE_CLASH_PROSE:
            if m := rx.search(prose_masked):
                if exempt_rx is None or not exempt_rx.search(joined_body):
                    emit("concept-clash", f"{s.path.name}:{line_of(s.text, base_off + m.start())}", why, match_text=m.group(0))
        for acr, clash_rx, why in _SENSE_CLASH_ACRONYMS:
            if re.search(rf"\b{acr}\b", prose_masked) and clash_rx.search(joined_body):
                emit("concept-clash", f"{s.path.name}:{line_of(s.text, base_off)}", why, match_text=acr)
