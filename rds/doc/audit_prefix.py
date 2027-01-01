"""Causal prefix DAG, physical prefix slicing, and Pages 1-2 front-door readability (`rds.doc.audit_prefix`).

Strictly zero-token deterministic core unifying:
  1. Left-to-right causal prefix DAG (`scan_causal_prefix_dag`, `check_prefix`, `build_causal_prefix_slices`,
     `slice_exemplar_sections`, `generate_causal_packets`, `build_blind_cloze_prompt`,
     `build_causal_masked_prompt`, `parse_causal_score_10`).
  2. Pages 1-2 front-door readability (`slice_front_only`, `check_front_door_readability`, `page1_density`,
     `format_outline_compact`, `load_advisor_spine`).
  3. Re-exports theory exposition gates from `rds.doc.audit_theory` for single-import callers.
"""

from __future__ import annotations

import json
import math
import re
import sys
from pathlib import Path
from typing import Any, Callable

sys.dont_write_bytecode = True

import rds.doc.audit_theory as audit_theory
import rds.doc.tex_parse as tex_parse
from rds.doc.audit_theory import (
    CODENAME_FEATURE_NAMES,
    DEFAULT_CODENAME_MODEL,
    DEFAULT_EXPOSITION_MODEL,
    EXPOSITION_FEATURE_NAMES,
    THEORY_SECTION_CARD,
    WAVE1_PILOT_BLOCKING_CODES,
    check_theory_exposition,
    evaluate_wave1_pilot,
    extract_exposition_features,
    fit_logistic_l2,
    group_loocv_logistic,
    measure_abstract,
    predict_logistic,
    scan_abstract_length,
    scan_abstract_math_soup,
    scan_adhoc_class_codes,
    scan_blueprint_hygiene,
    scan_codename_leaks,
    scan_coined_jargon,
    scan_edge_erosion,
    scan_shopping_list_sentences,
    score_codename_token,
    score_exposition_risk,
)

_READER_CFG = tex_parse.load_doc_data("reader_profiles")

OUTLINE_FLAGS = frozenset({"ok", "missing_bridge", "redundant", "misplaced", "multi_job"})
CLAIM_VERDICTS = frozenset({"supported", "qualifier_drifted", "partial_evidence", "unsupported"})
GROUNDING_ORDER = ("G0", "G1", "G2", "G3", "G4")
GROUNDING_RANK = {g: i for i, g in enumerate(GROUNDING_ORDER)}
CHALLENGE_GROUNDS = frozenset({
    "defined_earlier", "standard_background", "standard_4beat_convention",
    "legitimate_deferred_preview", "claim_distortion_risk",
})

# ── Causal Prefix Regexes ────────────────────────────────────────────────────

_APP_CUT_RE = re.compile(r"(?<!\\)(?:\\appendix\b|\\begin\{appendices\}|\\section\s*\*?\s*\{Appendix)", re.I)
_SEC_HEAD_RE = re.compile(r"\\section\s*\*?\s*(?:\[[^\]]*\])?\s*\{((?:[^{}]|\{[^{}]*\})*)\}")
_ABSTRACT_RE = re.compile(r"\\begin\{abstract\}(.*?)\\end\{abstract\}", re.S | re.I)
_BIG_O_RE = re.compile(r"(?<![/\\A-Za-z])(?:\\mathcal\{O\}|\\Theta|\\Omega|O)\s*\(((?:[^()\n]|\([^()\n]{1,32}\)){1,64})\)")
_SINGLE_VAR_RE = re.compile(r"(?<![\\A-Za-z])([a-zA-Z])(?![A-Za-z])")
_STD_FUNC_TOKS = frozenset({"O", "e", "d", "i"})
_INLINE_MATH_VAR_RE = re.compile(r"(?<!\\)\$([^$\n]{1,120})(?<!\\)\$")
_CURRENCY_DOLLAR_RE = re.compile(
    r"(?<!\\)\$\d+(?:,\d{3})*(?:\.\d+)?(?:[kKmMbBtT]\b)?"
    r"(?![0-9A-Za-z$]|(?:\s*(?:[+\-*=<>^_\\$]|,\s*\d|/\s*(?:\d|\(|\\|[A-Za-z](?![A-Za-z])))))"
)
_MATH_REL_MACRO_RE = re.compile(
    r"\\(?:in|ni|le|leq|ge|geq|neq|approx|sim|equiv|subset|subseteq|supset|supseteq|to|mapsto|leftarrow|rightarrow)\b"
)
_TEXT_COUNT_VAR_RE = re.compile(
    r"\b(?:into|over|across|with|for|let|denote|given|where|of)\s+([a-zA-Z])\s+"
    r"(?:coarse\s+|spatial\s+|local\s+|global\s+|distinct\s+|input\s+|output\s+)?"
    r"(?:regions?|chunks?|tokens?|layers?|steps?|heads?|blocks?|channels?|samples?|dimensions?|nodes?|edges?|clusters?|classes?)\b"
)
_ZH_COUNT_VAR_RE = re.compile(
    r"(?:其中|设|令|记|分成|划分为|共|含|给定|取)\s*\$?([a-zA-Z])\$?\s*(?:个|块|步|层|维|项|路|组|为|是|表示|=|:=)"
)
_TABLE_REF_RE = re.compile(r"(?:\bTable|\bTab\.|~\\ref\{tab:)[^0-9\n]{0,12}(\d+)|表\s*(\d+)", re.I)
_FIG_REF_RE = re.compile(r"(?:\bFigure|\bFig\.|~\\ref\{fig:)[^0-9\n]{0,12}(\d+)|图\s*(\d+)", re.I)
_FWD_SEC_DEP_RE = re.compile(
    r"\b(?:as\s+(?:will\s+be\s+)?defined\s+(?:later\s+)?in\s+(?:Section|Sec\.|§)\s*\d+|"
    r"using\s+the\s+[\w-]+\s+defined\s+(?:later\s+)?in\s+(?:Section|Sec\.|§)\s*\d+)\b|"
    r"(?:按|用|依据|采用|见)(?:后文|下文)\s*(?:第\s*\d+\s*[节章]|§\s*\d+)\s*(?:才|将|所)\s*定义的",
    re.I,
)
_MD_FENCE_RE = re.compile(r"(?ms)^[ \t]*(`{3,}|~{3,})[^\n]*\n.*?^[ \t]*\1[ \t]*$")
_MD_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_MD_H2_RE = re.compile(r"(?m)^##[ \t]+([^\n]+?)[ \t]*$")
_MD_H1_RE = re.compile(r"(?m)^#[ \t]+([^\n]+?)[ \t]*$")
_MD_TAIL_CUT_RE = re.compile(r"(?m)^#{1,3}[ \t]*(?:References\b|Bibliography\b|参考文献|Appendix\b|附录)", re.I)
_MD_PIPE_TABLE_RE = re.compile(r"(?m)(?:^[ \t]*\|.+\|[ \t]*$\n?){3,}")
_MD_THM_START_RE = re.compile(r"(?m)^\s*(?:\*\*|#{3,4}\s+)(?:Theorem|Proposition|定理|命题)\s*\d*\b", re.I)
_MD_DEF_OR_EX_RE = re.compile(r"(?m)^\s*(?:\*\*|#{3,4}\s+)(?:Definition|Example|Remark|定义|例|注)\b", re.I)
_MD_INSIDER_SLUG_RE = re.compile(
    r"\b(?:exp\d*|run\d*|job\d*|abl(?:ation)?\d*|arm\d*|sweep\d*|trial\d*|ckpt\d*|variant\d*|cand\d*)"
    r"_[A-Za-z0-9]+(?:_[A-Za-z0-9]+)+\b",
    re.I,
)
_THM_START_RE = re.compile(r"\\begin\{(?:theorem|thm|proposition|prop)\*?\}", re.I)
_THM_FULL_RE = re.compile(r"\\begin\{(theorem|thm|proposition|prop|lemma)\*?\}(.*?)\\end\{\1\*?\}", re.S | re.I)
_TABLE_ENV_RE = re.compile(r"\\begin\{table\*?\}(.*?)\\end\{table\*?\}", re.S | re.I)
_SETUP_TITLE_RE = re.compile(r"\b(?:setup|preliminar|problem\s+setting|notation|formulation)\b|预备|设定", re.I)
_DEF_OR_EX_RE = re.compile(r"\\begin\{(?:definition|example|remark)\*?\}", re.I)
_SCORE10_RE = re.compile(
    r"(?:可读性(?:裁决)?|总评|评分|score)[^\d\n]{0,18}(\d+(?:\.\d+)?)\s*/\s*10(?!\d)|\*\*(\d+(?:\.\d+)?)\s*/\s*10(?!\d)\*\*",
    re.I,
)

# ── Front-Door Readability Regexes ───────────────────────────────────────────

_INTRO_SEC_RE = re.compile(r"\\section\*?(?:\[[^\]]*\])?\{(?:Introduction|引言|导言)\}", re.I)
_INTRO_NAME_RE = re.compile(r"^(?:intro(?:duction)?|overview|引言|导言)\b", re.I)
_BODY_STOP_RE = re.compile(
    r"\\section\*?(?:\[[^\]]*\])?\{(?:Related|Background|Preliminar|Method|Approach|Model|Architecture|"
    r"Formulation|Problem|Setup|Experiments|Evaluation|Theory|Analysis|方法|相关工作|实验)",
    re.I,
)
_FLOAT_BLOCK_RE = re.compile(
    r"\\begin\{(?:table|figure|algorithm|algorithmic|verbatim|lstlisting|minted)\*?\}.*?"
    r"\\end\{(?:table|figure|algorithm|algorithmic|verbatim|lstlisting|minted)\*?\}",
    re.S,
)
_TAB_BLOCK_RE = re.compile(r"\\begin\{(?:tabular\*?|tabularx|tabulary|longtable)\}.*?\\end\{(?:tabular\*?|tabularx|tabulary|longtable)\}", re.S)
_MATH_BLOCK_RE = re.compile(r"\\begin\{(equation\*?|align\*?|gather\*?|multline\*?|flalign\*?|eqnarray\*?)\}.*?\\end\{\1\}", re.S)
_BIGO_MATH_RE = re.compile(r"(?<!\\)\$[^$\n]{0,30}(?:\\mathcal\{O\}|(?<![A-Za-z\\])O)\s*\(([^()$\n]{1,40})\)[^$\n]{0,30}(?<!\\)\$")
_BIGO_CMD_RE = re.compile(r"\\(?:text|mathrm|mathit|mathsf|mathbf)\{[^}]*\}|\\[A-Za-z]+")
_BIGO_IMPLICIT_CTX_RE = re.compile(r"\b(?:sequence|input|context|token|pixel|image|spatial|patch|sample|layer|node|edge|length|size)s?\b", re.I)
_INTRO_PREMATURE_MATH_RE = re.compile(
    r"(?:\\mathcal\{O\}|\bO)\s*\([^()\n]{1,36}\)"
    r"|(?<!\\)\$[^$\n]*(?:\\ell_[0-9p]|\\\|[^$\n]*\\\||\\le|\\ge|<|>|\\ln\b|\\log\b|\\frac|\\sum)[^$\n]*(?<!\\)\$"
    r"|\b(?:2D-?FFT|FFT|Cholesky|Nadaraya|QR\s+projection)\b"
)
_INTRO_BENIGN_PAREN_RE = re.compile(
    r"^(?:e\.g\.|i\.e\.|see\b|cf\.|Fig(?:ure)?\.?|Tab(?:le)?\.?|Sec(?:tion)?\.?|Eq\.?|Appendix\b|seq\.\s*length\b|.*?\betc\.)",
    re.I,
)
_INTRO_PURE_CITE_PAREN_RE = re.compile(
    r"^(?:\\cite[a-z]*\{[^}]+\}|[A-Z][A-Za-z'-]+(?:\s+(?:et\s+al\.|and\s+[A-Z][A-Za-z'-]+))?,?\s*(?:19|20)\d{2}[a-z]?)"
    r"(?:\s*[;,]\s*(?:\\cite[a-z]*\{[^}]+\}|[A-Z][A-Za-z'-]+(?:\s+(?:et\s+al\.|and\s+[A-Z][A-Za-z'-]+))?,?\s*(?:19|20)\d{2}[a-z]?))*$"
)
_INTRO_ZIP_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bFirst,[^.\n]{8,220}\bSecond,", re.S),
    re.compile(r"\b(?:raises?|introduces?|creates?|poses?)\s+a\s+(?:second|further)\s+(?:challenge|issue|problem)\b", re.I),
    re.compile(r"\b(?:resolves?|addresses?|solves?|overcomes?)\s+both\s+by\b", re.I),
    re.compile(r"\bwithout\s+retraining\b", re.I),
    re.compile(r"\([^()]{0,40}\bvariant\s+of\b[^()]{2,60}\)", re.I),
)
_PAGE1_INLINE_MATH_RE = re.compile(r"(?<!\\)\$(?!\$)([^$\n]{1,120})(?<!\\)\$")
_PAGE1_BENIGN_MATH_RE = re.compile(r"^\s*(?:\d+\s*\\times\s*\d+|\d+(?:\.\d+)?\s*(?:\\times|%|\\\%))\s*$")
_PAGE1_PAREN_RE = re.compile(r"\(([^()]{20,})\)")
_PAGE1_INTERNAL_PROP_RE = re.compile(
    r"\b(effective\s+receptive\s+fields?|receptive\s+fields?|ERFs?|attention\s+(?:maps?|weights?|heads?)|"
    r"hidden\s+states?|feature\s+maps?|activations?|Jacobians?|singular\s+values?|KV\s+caches?|token\s+mixing)"
    r"(?:\s*\([A-Za-z0-9-]{2,12}\))?\s+on\s+(?:the\s+)?([A-Z][A-Za-z0-9_-]{2,})\b"
)
_PAGE1_PROP_OWNER_BEFORE_RE = re.compile(
    r"(?:'s|\u2019s|\b(?:our|its|their|his|her|this|these|those|matched|trained|pretrained|"
    r"the\s+(?:model|network|backbone|encoder|decoder|transformer|block|layer|method|system|architecture|mixer)|"
    r"ResNet|ViT|BERT|GPT|Llama|CLIP|Mamba|Transformer|U-?Net|CNN|RNN|MLP|SSM|diffusion)\b)\s*"
    r"(?:[A-Za-z0-9_-]+\s+){0,2}$",
    re.I,
)
_PAGE1_NON_DATASET_ON = frozenset({
    "Table", "Tables", "Figure", "Figures", "Section", "Sections", "Appendix", "Page", "Pages",
    "CPU", "GPU", "GPUs", "TPU", "TPUs", "CUDA", "SRAM", "HBM", "DRAM", "VRAM", "Hardware",
})
_PAGE1_ORPHAN_CONTRAST_SPECS: tuple[tuple[re.Pattern[str], re.Pattern[str], str], ...] = (
    (re.compile(r"\bwhole-network\b", re.I),
     re.compile(r"\b(?:single-layer|per-layer|layer-?wise|block-?wise|individual\s+layers?|local\s+layer)\b", re.I),
     "whole-network (contrasts against single-layer/blockwise, never introduced on Page 1)"),
    (re.compile(r"\bsingle-route\b", re.I),
     re.compile(r"\b(?:multi-?route|dual-?route|parallel\s+routes?|multiple\s+routes?)\b", re.I),
     "single-route (contrasts against multi-route, never introduced on Page 1)"),
    (re.compile(r"\b(?:cross-recipe|same-recipe|matched-recipe)\b", re.I),
     re.compile(r"\b(?:training\s+recipe|recipes?|precision\s+recipe)\b", re.I),
     "cross/same/matched-recipe (internal training-protocol shorthand unexplained on Page 1)"),
)


def _mask_currency_dollars(text: str) -> str:
    return _CURRENCY_DOLLAR_RE.sub(lambda m: " " + m.group(0)[1:], text)


def _detect_doc_format(text: str) -> str:
    masked = _MD_INLINE_CODE_RE.sub(" ", _MD_FENCE_RE.sub(" ", text or ""))
    if re.search(
        r"\\(?:documentclass|begin\{(?:document|abstract|theorem|lemma|proposition|proof|equation|align)\}|(?:sub)*section\*?(?:\[[^\]]*\])?\{)",
        masked,
    ):
        return "latex"
    return "markdown"


def _strip_md_main(md_text: str) -> str:
    lines = (md_text or "").splitlines()
    idx = 0
    if lines and lines[0].strip() == "---":
        for j in range(1, min(len(lines), 45)):
            if lines[j].strip() in ("---", "..."):
                idx = j + 1
                break
    body = re.sub(r"<!--[\s\S]*?-->", " ", "\n".join(lines[idx:]))
    fences = [m.span() for m in _MD_FENCE_RE.finditer(body)]
    for m_cut in _MD_TAIL_CUT_RE.finditer(body):
        if m_cut.start() > 600 and not any(a <= m_cut.start() < b for a, b in fences):
            return body[: m_cut.start()]
    return body


def _unwrap_md_slug_or_blank(m: re.Match[str]) -> str:
    inner = m.group(0)[1:-1].strip()
    return inner if re.fullmatch(r"[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+", inner) else " "


def _split_markdown_blocks(md_text: str, *, mask_code: bool = False) -> list[tuple[str, str, bool]]:
    clean = _strip_md_main(md_text)
    if mask_code:
        clean = _MD_FENCE_RE.sub(lambda m: "\n" * m.group(0).count("\n"), clean)
        clean = _MD_INLINE_CODE_RE.sub(_unwrap_md_slug_or_blank, clean)
    fence_spans = [m.span() for m in _MD_FENCE_RE.finditer(clean)]
    in_fence = lambda pos: any(a <= pos < b for a, b in fence_spans)
    h2s = [m for m in _MD_H2_RE.finditer(clean) if not in_fence(m.start())]
    if not h2s:
        h1s = [m for m in _MD_H1_RE.finditer(clean) if not in_fence(m.start())]
        if len(h1s) >= 2:
            h2s = h1s
    if not h2s:
        return [("Opening", clean.strip(), True)] if clean.strip() else []
    blocks: list[tuple[str, str, bool]] = []
    pre = clean[: h2s[0].start()].strip()
    if pre:
        blocks.append(("Opening (Title & Lead)", pre, True))
    for i, hm in enumerate(h2s):
        stitle = re.sub(r"[ \t]+#+$", "", hm.group(1)).strip()
        end = h2s[i + 1].start() if i + 1 < len(h2s) else len(clean)
        is_front = (i == 0 and not pre) or (
            i == 0 and bool(re.search(r"^(?:\d+[.、\s]*)?(?:intro(?:duction)?\b|overview\b|motivation\b|引言|导言|背景|概述|总览)", stitle, re.I))
        )
        blocks.append((stitle, clean[hm.end() : end].strip(), is_front))
    return blocks


def _strip_main_only(tex_text: str) -> str:
    no_comm = tex_parse.strip_tex_comments(tex_text or "")
    m = _APP_CUT_RE.search(no_comm)
    return no_comm[: m.start()] if m else no_comm


def _extract_vars_outside_spans(text: str, exclude_spans: list[tuple[int, int]]) -> set[str]:
    """Extract math/count single-letter variables introduced in `text` outside `exclude_spans`."""
    chars = list(text)
    for s, e in exclude_spans:
        for idx in range(max(0, s), min(len(chars), e)):
            chars[idx] = " "
    masked = _mask_currency_dollars("".join(chars))
    found: set[str] = set()
    for pat in (_TEXT_COUNT_VAR_RE, _ZH_COUNT_VAR_RE):
        for m in pat.finditer(masked):
            found.add(m.group(1))
    for m in re.finditer(r"\b(?:where|for|let|given)\s+\$?([a-zA-Z])\$?\s*(?:,|and)\s*\$?([a-zA-Z])\$?\b", masked, re.I):
        found.update((m.group(1), m.group(2)))
    for raw_math in (m.group(1) for m in _INLINE_MATH_VAR_RE.finditer(masked)):
        for dim_m in re.finditer(r"\\mathbb\{[RCZNQ]\}\^\{([^}]+)\}", raw_math):
            for vm in re.finditer(r"(?<![\\A-Za-z])([a-zA-Z])(?![A-Za-z])", re.sub(r"\\[A-Za-z]+", " ", dim_m.group(1))):
                found.add(vm.group(1))
        for prod_m in re.finditer(r"(?<![\\A-Za-z])([a-zA-Z])(?:_[A-Za-z0-9]+)?\s*\\times\s*([a-zA-Z])(?![A-Za-z])", raw_math):
            found.update((prod_m.group(1), prod_m.group(2)))
        body = re.sub(r"\\[A-Za-z]+", " ", _MATH_REL_MACRO_RE.sub(" = ", raw_math))
        for vm in re.finditer(
            r"(?<![\\A-Za-z])([a-zA-Z])(?:_(?:\{[^{}]*\}|[A-Za-z0-9]+))?(?:\^(?:\{[^{}]*\}|[A-Za-z0-9+-]+))?\s*(?:=|:=|<|>|,|\))",
            body,
        ):
            found.add(vm.group(1))
        if m_solo := re.fullmatch(r"\s*([a-zA-Z])(?:_(?:\{[^{}]*\}|[A-Za-z0-9]+))?\s*", body):
            found.add(m_solo.group(1))
    return found


_PLAIN_COUNT_NOUNS = (
    r"regions?|chunks?|tokens?|layers?|steps?|heads?|blocks?|channels?|samples?|dimensions?|"
    r"nodes?|edges?|clusters?|classes?|experts?|scales?|stages?|groups?|views?|paths?|branches?|"
    r"tasks?|seeds?|runs?|times?|folds?|bins?|patches?|grids?|cells?|points?|pairs?|vectors?|"
    r"matrices|examples?|items?|units?|parts?|segments?|frames?|modes?|components?|features?|"
    r"queries?|keys?|values?|arms?|slots?|shards?|buckets?|workers?|rounds?"
)


def _scan_unit_symbols(
    unit_s: str, prior_vars: set[str], *, section: str = "", paragraph: int = 0,
) -> list[dict[str, Any]]:
    """Shared left-to-right causal symbol check for Big-O bounds and inline `$v$` references."""
    faults: list[dict[str, Any]] = []
    loc_meta = {"section": section, "paragraph": paragraph} if section else {}
    for bm in _BIG_O_RE.finditer(unit_s):
        trailing = re.split(r"[.!?。！？\n]", unit_s[bm.end() : bm.end() + 96], maxsplit=1)[0]
        where_vars = {
            v for pair in re.findall(
                r"\b(?:where|with|for)\s+\$?([a-zA-Z])\$?\b|(?:其中|这里)\s*\$?([a-zA-Z])\$?", trailing
            )
            for v in (pair if isinstance(pair, tuple) else (pair,)) if v
        }
        causal_vars = prior_vars | _extract_vars_outside_spans(unit_s[: bm.start()], []) | where_vars
        expr = re.sub(
            r"\b(?:log|ln|exp|sin|cos|max|min|poly)\b", " ",
            re.sub(r"\\(?:log|ln|sqrt|poly|tilde|mathcal|mathrm|operatorname)\b", " ", bm.group(1)),
        )
        for vm in _SINGLE_VAR_RE.finditer(expr):
            v = vm.group(1)
            if v not in _STD_FUNC_TOKS and v not in causal_vars:
                det = (
                    f"Complexity/bound `{bm.group(0)}` in `{section}` (¶{paragraph}) "
                    f"uses symbol `{v}` with 0 prior definition in prefix."
                    if section else f"Unbound symbol `{v}` in `{bm.group(0)}`"
                )
                faults.append({"code": "PREFIX_ORPHAN_SYMBOL", **loc_meta, "symbol": v, "detail": det})
    masked_u = _mask_currency_dollars(unit_s)
    for im in re.finditer(r"(?<!\\)\$([a-zA-Z])\$(?!\$)", masked_u):
        v = im.group(1)
        if v in _STD_FUNC_TOKS or v in ("e", "i", "I", "a", "A"):
            continue
        sent_start = max((masked_u.rfind(sep, 0, im.start()) + 1 for sep in ".!?。！？\n"), default=0)
        sent_end_cands = [p for sep in ".!?。！？\n" if (p := masked_u.find(sep, im.end())) != -1]
        sent_end = min(sent_end_cands) if sent_end_cands else len(masked_u)
        cur_sent = masked_u[sent_start:sent_end]
        ev = re.escape(v)
        def_pat = (
            rf"\b(?:let|given|where|denote|define|for\s+(?:any|every|each|all)|parameter|variable|"
            rf"scalar|vector|matrix|dimension|horizon|rank|index|step|size|count|radius|depth|"
            rf"width|length|number|set|budget|window|block|layer|head|channel|class|cluster|"
            rf"region|batch|sample|token|sequence|kernel|order|degree|factor|rate|ratio|threshold|"
            rf"scale|weight|constant|bound|margin|norm)\b[^.!?]{{0,36}}\${ev}\$"
            rf"|\${ev}\$\s*(?:be|denotes?|is\s+(?:a|an|the)|represents?|=|:=|∈|\\in|表示|为|是|定义)"
            rf"|(?:设|令|其中|给定|参数|变量|维度|半径|共|含|取|分成|划分为)[^。！？]{{0,20}}\${ev}\$"
            rf"|\${ev}\$(?:-[A-Za-z]+|\s+(?:[A-Za-z]+-?[A-Za-z]*\s+){{0,2}}(?:{_PLAIN_COUNT_NOUNS})\b)"
        )
        if re.search(def_pat, cur_sent, re.I):
            continue
        causal_prior = prior_vars | _extract_vars_outside_spans(unit_s[: im.start()], [])
        if v not in causal_prior:
            det = (
                f"Inline symbol `${v}$` in `{section}` (¶{paragraph}) has 0 prior definition in prefix."
                if section else f"Unbound inline symbol `${v}$`"
            )
            faults.append({"code": "PREFIX_ORPHAN_SYMBOL", **loc_meta, "symbol": v, "detail": det})
    return faults


def check_prefix(
    prefix: bytes | str, current_unit: bytes | str, audience: str | set[str] = "general",
) -> dict[str, Any]:
    """Check whether `current_unit` depends only on symbols/concepts introduced in `prefix` or `audience`."""
    pfx_s = prefix.decode("utf-8", errors="replace") if isinstance(prefix, bytes) else str(prefix or "")
    unit_s = current_unit.decode("utf-8", errors="replace") if isinstance(current_unit, bytes) else str(current_unit or "")
    aud_known: set[str] = set()
    if isinstance(audience, (set, frozenset, list, tuple)):
        aud_known = {str(x).strip() for x in audience if str(x).strip()}
    elif isinstance(baselines := _READER_CFG.get("audience_baselines"), dict):
        aud_known = {str(x).strip() for x in (baselines.get(str(audience).lower()) or [])}
    known_vars = _extract_vars_outside_spans(pfx_s, []) | {v for v in aud_known if len(v) == 1}
    faults: list[dict[str, Any]] = []
    if fm_dep := _FWD_SEC_DEP_RE.search(unit_s):
        faults.append({"code": "PREFIX_FORWARD_SECTION_DEPENDENCY", "detail": fm_dep.group(0)[:80]})
    faults.extend(_scan_unit_symbols(unit_s, known_vars))
    return {"ok": not faults, "fault_count": len(faults), "faults": faults}


def scan_causal_prefix_dag(tex_text: str, *, state: dict[str, Any] | None = None) -> dict[str, Any]:
    """Zero-token strictly left-to-right causal prefix check across LaTeX (`.tex`) and Markdown (`.md`)."""
    doc_fmt = _detect_doc_format(tex_text or "")
    faults: list[dict[str, Any]] = []
    defined_vars: set[str] = set()
    max_table_seen = max_fig_seen = 0

    raw_forbidden_ids: list[str] = []
    if isinstance(state, dict):
        slots = state.get("slots") or {}
        for entry in (slots.get("champion"), slots.get("baseline"), *(slots.get("challengers") or [])):
            if isinstance(entry, dict):
                for raw_tok in (entry.get("machine_id"), entry.get("run_id"), *(entry.get("aliases") or [])):
                    if raw_tok and str(raw_tok).strip():
                        raw_forbidden_ids.append(str(raw_tok).strip())
        for probe in state.get("anonymous_probes") or []:
            if isinstance(probe, dict) and probe.get("run_id"):
                raw_forbidden_ids.append(str(probe["run_id"]).strip())

    if doc_fmt == "latex":
        main = _strip_main_only(tex_text)
        sec_matches = list(_SEC_HEAD_RE.finditer(main))
        blocks: list[tuple[str, str, bool]] = []
        if sec_matches:
            if pre := main[: sec_matches[0].start()].strip():
                blocks.append(("Front (Title & Abstract)", pre, True))
            for idx, sm in enumerate(sec_matches):
                stitle = sm.group(1).strip()
                end = sec_matches[idx + 1].start() if idx + 1 < len(sec_matches) else len(main)
                is_front = idx == 0 and bool(re.search(r"intro(?:duction)?|overview|引言|导言|概述", stitle, re.I))
                blocks.append((stitle, main[sm.end() : end].strip(), is_front))
        else:
            blocks.append(("Front", main.strip(), True))
        if abs_m := _ABSTRACT_RE.search(main):
            abs_raw = abs_m.group(1)
            abs_words = len(re.findall(r"[A-Za-z0-9]+(?:[-'][A-Za-z0-9]+)*", tex_parse.latex_to_text(abs_raw)))
            abs_parens = len(re.findall(r"\([^()\n]{8,}\)", re.sub(r"\$[^$\n]*\$", " ", abs_raw)))
            if abs_words > 260 or abs_parens >= 5:
                faults.append({
                    "code": "PREFIX_ABSTRACT_CALIPER_BREACH", "section": "Abstract", "paragraph": 1,
                    "detail": f"Abstract ({abs_words}w, {abs_parens} parentheticals) exceeds exemplar caliper (<=220w, 0-2 parens).",
                })
    else:
        blocks = _split_markdown_blocks(tex_text, mask_code=True)

    p_global = 0
    for stitle, sbody, is_front in blocks:
        for tm_full in _THM_FULL_RE.finditer(sbody):
            tbody = tm_full.group(2)
            tlines, titems = len([ln for ln in tbody.splitlines() if ln.strip()]), len(re.findall(r"\\item\b", tbody))
            if tlines >= 22 or titems >= 4:
                faults.append({
                    "code": "PREFIX_JUMBO_OMNIBUS_THEOREM", "section": stitle, "paragraph": p_global + 1,
                    "detail": f"`{stitle}` packs a {tlines}-line / {titems}-item omnibus `{tm_full.group(1)}`; split into 3-8 line atomic Definitions/Lemmas/Theorems.",
                })
        if _SETUP_TITLE_RE.search(stitle):
            tab_iter = list(_TABLE_ENV_RE.finditer(sbody)) if doc_fmt == "latex" else list(_MD_PIPE_TABLE_RE.finditer(sbody))
            for tab_m in tab_iter:
                pre_tab_vars = defined_vars | _extract_vars_outside_spans(sbody[: tab_m.start()], [])
                tab_src = tab_m.group(1) if doc_fmt == "latex" else tab_m.group(0)
                tab_vars = {
                    vm.group(1)
                    for im in _INLINE_MATH_VAR_RE.finditer(_mask_currency_dollars(tab_src))
                    for vm in _SINGLE_VAR_RE.finditer(re.sub(r"\\[A-Za-z]+", " ", im.group(1)))
                    if vm.group(1) not in _STD_FUNC_TOKS
                }
                if len(unseen_tab := sorted(tab_vars - pre_tab_vars)) >= 3:
                    faults.append({
                        "code": "PREFIX_SETUP_SPOILER_TABLE", "section": stitle, "paragraph": p_global + 1,
                        "symbols": unseen_tab[:8],
                        "detail": f"Table inside `{stitle}` previews {len(unseen_tab)} undefined symbols ({', '.join(unseen_tab[:6])}); relocate summary table after main claims.",
                    })
        thm_m = _THM_START_RE.search(sbody) if doc_fmt == "latex" else _MD_THM_START_RE.search(sbody)
        def_re = _DEF_OR_EX_RE if doc_fmt == "latex" else _MD_DEF_OR_EX_RE
        if thm_m and not is_front and len(blocks) >= 2:
            lead = sbody[: thm_m.start()]
            lead_words = re.findall(r"[A-Za-z0-9]+|[\u4e00-\u9fff]", tex_parse.latex_to_text(lead) if doc_fmt == "latex" else lead)
            if len(lead_words) < 15 and not def_re.search(lead):
                faults.append({
                    "code": "PREFIX_THEOREM_BEFORE_INTUITION", "section": stitle, "paragraph": p_global + 1,
                    "detail": f"Section `{stitle}` opens directly with a formal theorem after only {len(lead_words)} tokens of setup/intuition.",
                })
        for para in (p.strip() for p in re.split(r"\n\s*\n+", sbody) if p.strip()):
            p_global += 1
            if fm_dep := _FWD_SEC_DEP_RE.search(para):
                faults.append({
                    "code": "PREFIX_FORWARD_SECTION_DEPENDENCY", "section": stitle, "paragraph": p_global,
                    "detail": f"`{stitle}` (¶{p_global}) relies on a later section's definition (`{fm_dep.group(0)[:60]}`); define or intuit before use.",
                })
            if raw_forbidden_ids and (leaked := [fid for fid in raw_forbidden_ids if re.search(rf"(?<![A-Za-z0-9_]){re.escape(fid)}(?![A-Za-z0-9_])", para)]):
                faults.append({
                    "code": "PREFIX_UNGLOSSED_INSIDER_SLUG", "section": stitle, "paragraph": p_global,
                    "detail": f"`{stitle}` (¶{p_global}) leaks raw machine/probe ID(s) ({', '.join(leaked[:4])}) into human view.",
                })
            if is_front:
                if doc_fmt == "markdown" and len(slugs := sorted({m.group(0) for m in _MD_INSIDER_SLUG_RE.finditer(para)})) >= 2:
                    faults.append({
                        "code": "PREFIX_UNGLOSSED_INSIDER_SLUG", "section": stitle, "paragraph": p_global,
                        "detail": f"Opening `{stitle}` (¶{p_global}) leaks internal run/script slugs ({', '.join(slugs[:4])}) before plain explanation.",
                    })
                faults.extend(_scan_unit_symbols(para, defined_vars, section=stitle, paragraph=p_global))
                for tm in _TABLE_REF_RE.finditer(para):
                    tnum = int(tm.group(1) or tm.group(2))
                    if tnum >= 3 and max_table_seen == 0:
                        faults.append({"code": "PREFIX_FORWARD_EXHIBIT_JUMP", "section": stitle, "paragraph": p_global,
                                       "detail": f"`{stitle}` (¶{p_global}) jumps to Table {tnum} on first read before introducing Table 1 or setup."})
                    max_table_seen = max(max_table_seen, tnum)
                for fm in _FIG_REF_RE.finditer(para):
                    fnum = int(fm.group(1) or fm.group(2))
                    if fnum >= 3 and max_fig_seen == 0:
                        faults.append({"code": "PREFIX_FORWARD_EXHIBIT_JUMP", "section": stitle, "paragraph": p_global,
                                       "detail": f"`{stitle}` (¶{p_global}) jumps to Figure {fnum} on first read before Figure 1."})
                    max_fig_seen = max(max_fig_seen, fnum)
            else:
                for tm in _TABLE_REF_RE.finditer(para):
                    max_table_seen = max(max_table_seen, int(tm.group(1) or tm.group(2)))
                for fm in _FIG_REF_RE.finditer(para):
                    max_fig_seen = max(max_fig_seen, int(fm.group(1) or fm.group(2)))
            defined_vars |= _extract_vars_outside_spans(para, [])

    return {"ok": not faults, "doc_format": doc_fmt, "paragraphs_scanned": p_global, "fault_count": len(faults), "faults": faults}


def build_causal_prefix_slices(full_tex: str, *, mode: str = "front2", total_main_pages: int = 9) -> list[dict[str, Any]]:
    """Construct zero-lookahead cumulative prefix slices (`front2` = Opening + §1; `all_sections` = §1..§k)."""
    if _detect_doc_format(full_tex or "") == "markdown":
        clean_md = _strip_md_main(full_tex)
        fence_spans = [m.span() for m in _MD_FENCE_RE.finditer(clean_md)]
        in_fence = lambda pos: any(a <= pos < b for a, b in fence_spans)
        heads = [m for m in _MD_H2_RE.finditer(clean_md) if not in_fence(m.start())]
        if not heads:
            h1s = [m for m in _MD_H1_RE.finditer(clean_md) if not in_fence(m.start())]
            if len(h1s) >= 2:
                heads = h1s
        if not heads:
            return [{"key": "p00_abstract_only", "title": "Gate A: Opening Document Only",
                     "visible_prefix": s0, "focus_span": s0, "max_pdf_pages": 1, "includes_paper_basis": False}] if (s0 := clean_md.strip()) else []
        md_slices: list[dict[str, Any]] = []
        if pre_md := clean_md[: heads[0].start()].strip():
            md_slices.append({"key": "p00_abstract_only", "title": "Gate A: Opening Lead Only (0 bytes of §1+)",
                              "visible_prefix": pre_md, "focus_span": pre_md, "max_pdf_pages": 1, "includes_paper_basis": False})
        end_first = heads[1].start() if len(heads) > 1 else len(clean_md)
        md_slices.append({
            "key": "p01_front_intro" if pre_md else "p00_abstract_only",
            "title": f"Gate {'B' if pre_md else 'A'}: {heads[0].group(1).strip()} (0 bytes of later sections)",
            "visible_prefix": clean_md[:end_first].strip(), "focus_span": clean_md[heads[0].start() : end_first].strip(),
            "max_pdf_pages": 2, "includes_paper_basis": False,
        })
        if str(mode).strip().lower() == "all_sections":
            for idx in range(1, len(heads)):
                end_k = heads[idx + 1].start() if idx + 1 < len(heads) else len(clean_md)
                md_slices.append({
                    "key": f"p{idx + 1:02d}_sec_{idx + 1}",
                    "title": f"Prefix §1..§{idx + 1}: {heads[idx].group(1).strip()} (0 bytes of §{idx + 2}+)",
                    "visible_prefix": clean_md[:end_k].strip(), "focus_span": clean_md[heads[idx].start() : end_k].strip(),
                    "max_pdf_pages": min(max(1, total_main_pages), idx + 2), "includes_paper_basis": False,
                })
        return md_slices

    main = _strip_main_only(full_tex)
    total_chars, sec_matches, slices = max(1, len(main)), list(_SEC_HEAD_RE.finditer(main)), []
    abs_m, pre_sec = _ABSTRACT_RE.search(main), (main[: sec_matches[0].start()].strip() if sec_matches else main.strip())
    if abs_m:
        slices.append({"key": "p00_abstract_only", "title": "Gate A: Title & Abstract Only (0 bytes of §1+)",
                       "visible_prefix": main[: abs_m.end()].strip(), "focus_span": abs_m.group(0).strip(), "max_pdf_pages": 1, "includes_paper_basis": False})
    elif pre_sec:
        slices.append({"key": "p00_abstract_only", "title": "Gate A: Opening Front Matter Only",
                       "visible_prefix": pre_sec, "focus_span": pre_sec, "max_pdf_pages": 1, "includes_paper_basis": False})
    if sec_matches:
        end_s1 = sec_matches[1].start() if len(sec_matches) > 1 else len(main)
        slices.append({"key": "p01_front_intro", "title": f"Gate B: Title + Abstract + {sec_matches[0].group(1).strip()} (0 bytes of §2+)",
                       "visible_prefix": main[:end_s1].strip(), "focus_span": main[sec_matches[0].start() : end_s1].strip(),
                       "max_pdf_pages": min(max(1, total_main_pages), 2), "includes_paper_basis": False})
        if str(mode).strip().lower() == "all_sections":
            for idx in range(1, len(sec_matches)):
                end_k = sec_matches[idx + 1].start() if idx + 1 < len(sec_matches) else len(main)
                prefix_k = main[:end_k].strip()
                slices.append({
                    "key": f"p{idx + 1:02d}_sec_{idx + 1}",
                    "title": f"Prefix §1..§{idx + 1}: {sec_matches[idx].group(1).strip()} (0 bytes of §{idx + 2}+)",
                    "visible_prefix": prefix_k, "focus_span": main[sec_matches[idx].start() : end_k].strip(),
                    "max_pdf_pages": min(max(1, total_main_pages), max(2, int(math.ceil(total_main_pages * (len(prefix_k) / total_chars))))),
                    "includes_paper_basis": False,
                })
    return slices


def build_blind_cloze_prompt(slice_obj: dict[str, Any]) -> str:
    """Build zero-cheat-sheet Referent Cloze prompt forcing antecedent reconstruction from prefix bytes only."""
    return (
        f"You are a first-time linear reader at `{slice_obj['title']}`.\n"
        "CRITICAL CONSTRAINT: All later sections, Appendix, and author blueprints have been physically deleted. "
        "Do NOT use domain guesswork to fill in missing definitions or subjects.\n"
        "Complete 3 strict tasks using ONLY the visible prefix below:\n"
        "1. `referent_cloze`: For every technical noun phrase, modified subject, acronym, or math symbol in `FOCUS SPAN`, "
        "write `DEFINED_IN_PREFIX: <exact antecedent>` or `UNDEFINED_FORWARD_JUMP: <what is missing right here>`.\n"
        "2. `reconstructed_dataflow`: Write the 1-line dataflow chain `Input -> Op -> Output` reconstructible so far "
        "(insert `[BROKEN_JUMP]` wherever a step relies on an undefined concept).\n"
        "3. `stranger_stalls`: List concrete sentences where a linear reader stops because subject, symbol, or order is inverted.\n"
        "Return STRICT JSON only:\n"
        '{"slice": "' + slice_obj["key"] + '", "can_follow_linearly": true|false, '
        '"referent_cloze": [{"term": "...", "status": "DEFINED_IN_PREFIX|UNDEFINED_FORWARD_JUMP", "detail": "..."}], '
        '"reconstructed_dataflow": "...", "stranger_stalls": [{"quote": "...", "why_linear_reader_stops": "..."}]}\n\n'
        f"--- VISIBLE CUMULATIVE PREFIX ---\n{slice_obj['visible_prefix']}\n--- END VISIBLE PREFIX ---\n\n"
        f"--- FOCUS SPAN TO RECONSTRUCT ---\n{slice_obj['focus_span']}\n--- END FOCUS SPAN ---"
    )


def _extract_exemplar_text(exemplar_path: Path) -> str:
    if exemplar_path.suffix.lower() == ".pdf":
        try:
            import fitz  # type: ignore[import-not-found]
            doc = fitz.open(str(exemplar_path))
            raw = "\n".join(f"\n=== PAGE {i + 1} ===\n" + doc[i].get_text("text") for i in range(min(len(doc), 25)))
            doc.close()
        except Exception:
            from pypdf import PdfReader  # type: ignore[import-not-found]
            reader = PdfReader(str(exemplar_path))
            raw = "\n".join(f"\n=== PAGE {i + 1} ===\n" + (p.extract_text() or "") for i, p in enumerate(reader.pages[:25]))
    else:
        raw = exemplar_path.read_text(encoding="utf-8-sig", errors="replace")
    cut = re.search(r"\n\s*(?:References|Bibliography|Appendix\s+A)\s*\n", raw)
    return raw[: cut.start()] if cut and cut.start() > 1500 else raw


def slice_exemplar_sections(exemplar_path: Path | None) -> dict[str, str]:
    """Slice an exemplar `.pdf`/`.tex`/`.txt`/`.md` into `P1` (Abstract) and `P2..Pk` sections."""
    if exemplar_path is None or not exemplar_path.is_file():
        return {}
    txt = _extract_exemplar_text(exemplar_path)
    if "\\section" in txt:
        secs, abs_m = list(_SEC_HEAD_RE.finditer(txt)), _ABSTRACT_RE.search(txt)
        out: dict[str, str] = {"P1": (abs_m.group(0) if abs_m else (txt[: secs[0].start()] if secs else txt[:2500])).strip()[:6000]}
        for i, sm in enumerate(secs):
            out[f"P{i + 2}"] = txt[sm.start() : (secs[i + 1].start() if i + 1 < len(secs) else len(txt))].strip()[:12000]
        return out
    matches = [m for m in re.finditer(r"(?:^|\n)\s*(\d+)\s*(?:[.\n])\s*([A-Z][A-Za-z0-9 ,:\-]{2,70})\n", txt) if 1 <= int(m.group(1)) <= 12]
    if not matches:
        return {"P1": txt[:3500].strip()}
    out = {"P1": txt[: matches[0].start()].strip()[:5000]}
    for i, m in enumerate(matches):
        out[f"P{i + 2}"] = txt[m.start() : (matches[i + 1].start() if i + 1 < len(matches) else len(txt))].strip()[:12000]
    return out


def generate_causal_packets(
    full_tex: str, out_dir: Path, *, waves: str = "all",
    exemplar_path: Path | None = None, exemplar_label: str = "Target-Venue Exemplar",
) -> list[dict[str, Any]]:
    """Materialize `P1..Pk` physically causally-masked `.md` packets (`0` bytes of later sections or Appendix)."""
    pkt_dir = out_dir / "packets"
    pkt_dir.mkdir(parents=True, exist_ok=True)
    slices, ex_map, w_mode, packets = build_causal_prefix_slices(full_tex, mode="all_sections"), slice_exemplar_sections(exemplar_path), str(waves or "all").strip().lower(), []
    for idx, sl in enumerate(slices, 1):
        pid = f"P{idx}"
        if (w_mode == "wave1" and idx > 3) or (w_mode == "wave2" and idx <= 3):
            continue
        is_p1 = idx == 1
        prior_txt = sl["visible_prefix"][: max(0, len(sl["visible_prefix"]) - len(sl["focus_span"]))].strip() if not is_p1 else ""
        ex_sec = ex_map.get(pid) or (ex_map.get(f"P{min(idx, max(1, len(ex_map)))}") if ex_map else "")
        ex_blk = (
            f"## BENCHMARK EXEMPLAR ({exemplar_label}) — Matched {pid}\n{ex_sec}\n\n" if ex_sec else
            "## EXEMPLAR STRUCTURAL CALIPER (Venue Gold Baseline)\n"
            "- Abstract: 160-210 words, <= 3 symbols defined in-line, 0 defensive parentheticals, 0 display formulas.\n"
            "- Setup & Body: 3-8 line standalone Definition/Lemma/Theorem blocks with plain intuition before and after; "
            "place summary result tables AFTER main theorems.\n\n"
        )
        hdr = f"# CAUSAL MASKING LEVEL {idx} ({pid}): {sl['title']} (All Later Sections & Appendices PHYSICALLY MASKED)\n\n"
        if is_p1:
            body = f"{hdr}{ex_blk}## TARGET MANUSCRIPT — {pid} (Title + Abstract ONLY)\n{sl['visible_prefix']}\n"
            desc = "Title + Abstract ONLY (§1-§N and Appendix physically masked)"
        else:
            body = (
                f"{hdr}{ex_blk}## ALREADY-READ CUMULATIVE PREFIX (Read-Only Prior Context)\n"
                f"{prior_txt}\n\n## TARGET SECTION TO AUDIT — {pid} ({sl['title']})\n{sl['focus_span']}\n"
            )
            desc = f"Read prior prefix -> audit {sl['title']} (later sections physically masked)"
        pfile = pkt_dir / f"{pid}_{sl['key']}.md"
        pfile.write_text(body, encoding="utf-8")
        packets.append({"id": pid, "key": sl["key"], "title": sl["title"], "is_p1": is_p1, "desc": desc, "packet_path": pfile})
    return packets


def build_causal_masked_prompt(
    pid: str, desc: str, *, is_p1: bool, exemplar_label: str = "Venue Exemplar", doc_format: str = "latex",
) -> str:
    """Build strict causal-masking prefix audit prompt calibrated against the exemplar caliper."""
    if doc_format == "markdown":
        return (
            "You are a direct, rigorous technical reader running a physically masked linear-reading audit.\n"
            f"Current visible prefix: {desc}. Later sections are physically deleted: any undefined term, acronym, "
            "symbol, internal run slug, or forward table/figure jump is a sequential-reading break. Also flag AI "
            "filler (era openings, staged contrast padding, abstract packaging, bracket stacks, hollow endings).\n"
            "Output directly with evidence:\n"
            "1. First line must state `可读性裁决：X/10` (1-10) plus a 3-4 row summary table.\n"
            "2. Ordered list of sequential breaks and prose defects (location | type | quote | stall).\n"
            "3. Earliest broken section and a clean forward rewrite starting from that section.\n"
        )
    extra = (
        "4. P1 Abstract rewrite: match the exemplar caliper (150-180 EN words, <=3 inline symbols, 0 defensive parens, "
        "0 display equations, Problem -> Bottleneck -> Question -> Key Result -> Picture) with word count.\n"
        if is_p1
        else "4. Section-level structural prescription: show how to split oversized theorems into 3-8 line blocks, "
             "relocate spoiler tables or defensive parens, and add missing paragraph bridges.\n"
    )
    return (
        "You are a rigorous conference reviewer running a physically masked linear-reading audit.\n"
        f"Current visible prefix: {desc}. Later sections and Appendix are deleted: any undefined symbol, term, "
        "constant, or forward reference is a causal break.\n"
        f"Compare against the **{exemplar_label}** caliper at the top and give direct evidence:\n"
        "1. First line must state `可读性裁决：X/10` (1-10) plus a 4-5 row gap table vs the exemplar.\n"
        "2. Ordered list of causal breaks (location | kind | quote | reader stall).\n"
        "3. Paragraph-level structural diagnosis (intuition order, patch accumulation, index/quantifier bugs).\n"
        f"{extra}Keep the response concise and concrete (800-1200 chars)."
    )


def parse_causal_score_10(text: str) -> float | None:
    if not (m := _SCORE10_RE.search(text or "")):
        return None
    try:
        val = float(m.group(1) or m.group(2))
        return val if 0.0 <= val <= 10.0 else None
    except ValueError:
        return None


def slice_front_only(full_text: str, *, max_chars: int = 12_000) -> str:
    """Hard-truncate manuscript to Title + Abstract + Section 1 ONLY (physically zero Method lookahead)."""
    txt = full_text or ""
    secs = list(_SEC_HEAD_RE.finditer(txt))
    for idx, m in enumerate(secs):
        if _INTRO_NAME_RE.search(m.group(1).strip()):
            return (txt[: secs[idx + 1].start()] if idx + 1 < len(secs) else txt)[:max_chars].strip()
    stop = _BODY_STOP_RE.search(txt)
    return (txt[: stop.start()] if stop and stop.start() > 300 else txt)[:max_chars].strip()


def check_front_door_readability(
    main_body: str, emit: Callable[[str, str], None], *, latex_to_text_fn: Callable[[str], str] | None = None,
) -> None:
    """0-token Page-1 guard: dangling symbols, zip-archives, subject ellipsis, and orphan contrast words."""
    l2t = latex_to_text_fn or tex_parse.latex_to_text
    abs_txt = abs_m.group(1) if (abs_m := _ABSTRACT_RE.search(main_body)) else ""
    intro_txt = ""
    if intro_m := _INTRO_SEC_RE.search(main_body):
        tail = main_body[intro_m.end() :]
        intro_txt = tail[: nxt.start()] if (nxt := _SEC_HEAD_RE.search(tail)) else tail
    if not (abs_txt or intro_txt):
        return
    front_clean = _FLOAT_BLOCK_RE.sub(" ", _TAB_BLOCK_RE.sub(" ", f"{abs_txt}\n\n{intro_txt}"))
    front_caps = [b.strip() for _, _, b, unclosed in tex_parse.extract_captions(intro_txt or "") if not unclosed and b.strip()]
    front_plain_all = l2t(front_clean + ("\n\n" + "\n\n".join(front_caps) if front_caps else ""))
    ellip_hits = [
        em.group(0).strip() for em in _PAGE1_INTERNAL_PROP_RE.finditer(front_plain_all)
        if em.group(2) not in _PAGE1_NON_DATASET_ON
        and not _PAGE1_PROP_OWNER_BEFORE_RE.search(front_plain_all[max(0, em.start() - 48) : em.start()])
    ]
    if ellip_hits:
        emit("PAGE1-SUBJECT-ELLIPSIS", f"Abstract/Intro/Fig.1 compresses grammatical owner ({'; '.join(dict.fromkeys(ellip_hits[:3]))}); name the model/network explicitly")
    if orphan_hits := [
        desc for mod_re, foil_re, desc in _PAGE1_ORPHAN_CONTRAST_SPECS
        if (om := mod_re.search(front_plain_all)) and not foil_re.search(front_plain_all[: om.start() + 140])
    ]:
        emit(
            "PAGE1-ORPHAN-CONTRAST",
            f"Abstract/Intro/Fig.1 uses insider contrast modifier without its foil ({'; '.join(orphan_hits[:3])}); "
            "use plain wording or introduce the contrast pair first",
        )
    dangling: list[str] = []
    for bm in _BIGO_MATH_RE.finditer(front_clean):
        inner = _BIGO_CMD_RE.sub(" ", bm.group(1))
        prev_txt = front_clean[: bm.start()]
        after_txt = front_clean[bm.end() : bm.end() + 90]
        ctx_win = front_clean[max(0, bm.start() - 120) : bm.end() + 90]
        for v in dict.fromkeys(re.findall(r"(?<![A-Za-z])([A-Za-z])(?![A-Za-z])", inner)):
            if v in ("a", "I", "e", "i", "o", "O") or (v in ("n", "N", "L") and _BIGO_IMPLICIT_CTX_RE.search(ctx_win)):
                continue
            if re.search(rf"(?<![A-Za-z\\]){re.escape(v)}(?![A-Za-z])", prev_txt) or re.search(rf"\b(?:where|with)\s+\$?{re.escape(v)}\$?\b", after_txt, re.I):
                continue
            dangling.append(f"{v} in {bm.group(0).strip()}")
    if dangling:
        emit("INTRO-DANGLING-SYMBOL", f"Abstract/Intro uses unbound symbol(s) ({'; '.join(dangling[:4])}); define before use or move complexity bounds to §Method")
    if not intro_txt:
        return
    intro_prose = re.sub(r"\\begin\{(?:itemize|enumerate)\}.*?\\end\{(?:itemize|enumerate)\}", " ", _FLOAT_BLOCK_RE.sub(" ", intro_txt), flags=re.S)
    for idx, raw_p in enumerate(re.split(r"\n\s*\n", intro_prose), 1):
        p = raw_p.strip()
        if len(p) < 120 or p.startswith("\\begin{"):
            continue
        if (words := len(re.findall(r"[A-Za-z]{2,}", l2t(p)))) < 45:
            continue
        pm_cnt = len(_INTRO_PREMATURE_MATH_RE.findall(p))
        p_no_ref = re.sub(r"\\(?:ref|cref|Cref|autoref|eqref)\{[^}]+\}", "REF", p)
        parens = [m.group(1).strip() for m in _PAGE1_PAREN_RE.finditer(p_no_ref)
                  if not _INTRO_BENIGN_PAREN_RE.search(m.group(1).strip()) and not _INTRO_PURE_CITE_PAREN_RE.fullmatch(m.group(1).strip())]
        zip_hits = sum(1 for pat in _INTRO_ZIP_PATTERNS if pat.search(p))
        if (pm_cnt >= 2 and (len(parens) >= 1 or zip_hits >= 1)) or (words >= 115 and zip_hits >= 2 and (pm_cnt >= 1 or len(parens) >= 1)) or (len(parens) >= 3 and words >= 100):
            emit(
                "INTRO-ZIP-ARCHIVE",
                f"Intro P{idx} ({words}w) packs premature Method/rebuttal details "
                f"(math={pm_cnt}, parens={len(parens)}, template={zip_hits}); "
                "keep Intro to plain intuition and evict complexity/norm/prior-variant defenses to §Method/§Ablation",
            )


def page1_density(text: str, *, strip_cites_fn: Callable[[str, str], str] | None = None) -> tuple[int, int]:
    """Count inline math spans & explanatory parentheticals inside Abstract + Section 1 (for PAGE1-CREEP)."""
    sc = strip_cites_fn or tex_parse.strip_cites
    secs = list(_SEC_HEAD_RE.finditer(text))
    cut = secs[1].start() if len(secs) >= 2 else (secs[0].start() if len(secs) == 1 and not re.search(r"intro|引言", secs[0].group(1), re.I) else len(text))
    front = _TAB_BLOCK_RE.sub(" ", _MATH_BLOCK_RE.sub(" ", text[:cut]))
    m_cnt = sum(1 for m in _PAGE1_INLINE_MATH_RE.finditer(front) if not _PAGE1_BENIGN_MATH_RE.fullmatch(m.group(1)))
    p_cnt = sum(1 for m in _PAGE1_PAREN_RE.finditer(sc(front, "")) if not _INTRO_BENIGN_PAREN_RE.search(m.group(1).strip()))
    return m_cnt, p_cnt


def format_outline_compact(payload: dict[str, Any], *, out_dir: Path | None = None) -> str:
    """Render a <=20 physical-line structural + zero-lookahead front-read digest."""
    ok_lbl = "PASS" if payload.get("ok", True) else "FAIL"
    comp_s = "" if payload.get("complete", payload.get("ok", True)) else " INCOMPLETE"
    ro, cm = payload.get("reverse_outline") or [], payload.get("claim_evidence_matrix") or []
    ca = payload.get("claim_audit") if isinstance(payload.get("claim_audit"), dict) else {}
    fr = payload.get("front_read") if isinstance(payload.get("front_read"), dict) else {}
    f_blk, f_ev = int(payload.get("front_blocking_count") or 0), int(payload.get("front_eviction_count") or 0)
    ch_drop = int((fr.get("challenge") or {}).get("dropped_count") or 0) if isinstance(fr.get("challenge"), dict) else 0
    f_hdr = f" front_block={f_blk} front_evict={f_ev}" + (f" chal_drop={ch_drop}" if ch_drop else "") if fr else ""
    lines = [
        f"OUTLINE_DIGEST [{ok_lbl}{comp_s}] paras={len(ro)} flagged={payload.get('flagged_paragraphs', 0)} "
        f"claims={len(cm)} drifted={payload.get('drifted_claim_count', 0)} "
        f"unsupported={payload.get('unsupported_claim_count', 0)} prior_art={payload.get('prior_art_count', 0)}{f_hdr}"
    ]
    if ca.get("drifted_claim_ids"):
        lines.append(f"  CLAIM_DRIFT: {ca['drifted_claim_ids']}")
    if ca.get("missing_claim_ids"):
        lines.append(f"  CLAIMS_OMITTED: {ca['missing_claim_ids']}")
    if int(payload.get("lock_breach_count") or 0) > 0:
        lines.append(f"  LOCK_BREACH={int(payload['lock_breach_count'])}")
    ov = payload.get("verdict") if isinstance(payload.get("verdict"), dict) else {}
    if ov.get("top_structural_defect"):
        lines.append(f"  TOP_DEFECT: {str(ov['top_structural_defect'])[:150]}")
    if ov.get("laundering_risk") in ("medium", "high"):
        lines.append(f"  LAUNDERING_RISK={ov['laundering_risk']} (polished text hides evidence/qualifier gap)")
    fv = fr.get("verdict") if isinstance(fr.get("verdict"), dict) else {}
    if fv.get("zip_archive_risk") in ("medium", "high"):
        lines.append(f"  FRONT_ZIP_RISK={fv['zip_archive_risk']}: {str(fv.get('top_front_friction') or '')[:120]}")
    for u in (fr.get("undefined_forward_refs") or [])[:2]:
        lines.append(f"  [FRONT/undef/{u.get('impact', 'block')}] {u.get('location', '?')}: {u.get('quote', '')[:50]} — {u.get('why_confusing', '')[:65]}")
    for e in (fr.get("page1_evictions") or [])[:2]:
        lines.append(f"  [FRONT/evict->{e.get('evict_to', 'method')}] {e.get('location', '?')}: {e.get('quote', '')[:60]}")
    for row in [r for r in ro if isinstance(r, dict) and r.get("flag") != "ok"][:4]:
        lines.append(f"  [OUTLINE/{row['flag']}] {row['section']}§P{row['para']}: {row['actual_argument'][:90]} -> {row['bridge_to_next'][:40]}")
    for crow in (ca.get("unsupported_claims") or [])[:3]:
        lines.append(f"  [CLAIM/{crow['verdict']}/{crow['grounding']}] {crow['claim_id']} ({crow['location']}): {crow['proposition'][:90]}")
    footer = f"FULL_REPORT: {out_dir}" if out_dir is not None else None
    phys = [ln for row in lines for ln in (row.splitlines() or [""])][: (19 if footer else 20)]
    if footer:
        phys.append(footer)
    return "\n".join(phys[:20]) + "\n"


def load_advisor_spine(advisor_path: Path | None, option_idx: int = 1) -> dict[str, Any] | None:
    if advisor_path is None:
        return None
    raw = json.loads(advisor_path.expanduser().resolve(strict=True).read_text(encoding="utf-8-sig"))
    adv = raw.get("advisor") if isinstance(raw.get("advisor"), dict) and raw.get("advisor") else raw
    if not isinstance(adv, dict):
        raise ValueError(f"invalid advisor JSON: {advisor_path}")
    opts = adv.get("reframe_options") if isinstance(adv.get("reframe_options"), list) else []
    picked = opts[max(0, min(option_idx - 1, len(opts) - 1))] if opts else {}
    man = adv.get("amputation_manifest") if isinstance(adv.get("amputation_manifest"), dict) else {}
    return {
        "verdict": str(raw.get("consensus_verdict") or adv.get("patch_verdict") or ""),
        "coffee_test": str((adv.get("human_reader_verdict") or {}).get("coffee_test_one_liner") or ""),
        "option_label": str(picked.get("label") or ""), "proposed_title": str(picked.get("proposed_title") or ""),
        "opening_hook_2sent": str(picked.get("opening_hook_2sent") or ""),
        "one_line_spine": str(picked.get("one_line_spine") or ""),
        "safe_cuts": list(man.get("safe_story_stage_cuts") or []),
        "preserved_failure_regimes": list(man.get("preserved_failure_regimes") or []),
    }


__all__ = [
    "audit_theory", "CODENAME_FEATURE_NAMES", "DEFAULT_CODENAME_MODEL", "DEFAULT_EXPOSITION_MODEL",
    "EXPOSITION_FEATURE_NAMES", "THEORY_SECTION_CARD", "WAVE1_PILOT_BLOCKING_CODES",
    "OUTLINE_FLAGS", "CLAIM_VERDICTS", "GROUNDING_ORDER", "GROUNDING_RANK", "CHALLENGE_GROUNDS",
    "check_prefix", "scan_causal_prefix_dag", "build_causal_prefix_slices", "build_blind_cloze_prompt",
    "slice_exemplar_sections", "generate_causal_packets", "build_causal_masked_prompt", "parse_causal_score_10",
    "slice_front_only", "check_front_door_readability", "page1_density", "format_outline_compact", "load_advisor_spine",
    "fit_logistic_l2", "predict_logistic", "group_loocv_logistic", "score_codename_token", "scan_codename_leaks",
    "extract_exposition_features", "score_exposition_risk", "scan_coined_jargon", "scan_adhoc_class_codes",
    "scan_edge_erosion", "scan_abstract_math_soup", "measure_abstract", "scan_abstract_length",
    "scan_shopping_list_sentences", "scan_blueprint_hygiene", "evaluate_wave1_pilot", "check_theory_exposition",
]
