"""Three-layer Causal Front-to-Back Linear Reading Engine (`rds_causal_prefix.py`, 0-token core + Cloze prompts).

Enforces strict front-to-back human reading order so reviewer LLMs cannot use bidirectional
full-document attention or `PaperBasis` cheat-sheets to mentally backfill missing Page-1 subjects,
orphan complexity symbols, or inverted theorem-before-intuition jumps:
  1. Layer 1 (`scan_causal_prefix_dag`): 0-token paragraph-by-paragraph left-to-right compiler
     tracking causal `defined_vars` and `seen_exhibits` across `[Title + Abstract -> §1 -> ... -> §N]`.
  2. Layer 2 (`build_causal_prefix_slices`): physical byte-truncation producing zero-lookahead
     slices (`abstract_only`, `front_intro`, and optional `prefix_sec_k` under `mode="all_sections"`)
     with proportional PDF page caps (never leaking §5/§6 rendered PNGs into §2) and zero `PaperBasis`.
  3. Layer 3 (`build_blind_cloze_prompt`): Referent Cloze / State-Tracking Reconstruction prompt
     forcing a blind reader model to map every technical noun/symbol to its visible prefix antecedent
     or flag `UNDEFINED_FORWARD_JUMP`.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import math
import re
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

_SCRIPTS_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _SCRIPTS_DIR.parent
_PW_SCRIPTS = _REPO_ROOT / "skills" / "paper-write" / "scripts"
for _p in (str(_SCRIPTS_DIR), str(_PW_SCRIPTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import latex_text  # noqa: E402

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


def _mask_currency_dollars(text: str) -> str:
    return _CURRENCY_DOLLAR_RE.sub(lambda m: " " + m.group(0)[1:], text)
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
        sbody = clean[hm.end() : end].strip()
        is_front = (i == 0 and not pre) or (
            i == 0 and bool(re.search(r"^(?:\d+[.、\s]*)?(?:intro(?:duction)?\b|overview\b|motivation\b|引言|导言|背景|概述|总览)", stitle, re.I))
        )
        blocks.append((stitle, sbody, is_front))
    return blocks


def _strip_main_only(tex_text: str) -> str:
    no_comm = latex_text.strip_tex_comments(tex_text or "")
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
    for m in _TEXT_COUNT_VAR_RE.finditer(masked):
        found.add(m.group(1))
    for m in _ZH_COUNT_VAR_RE.finditer(masked):
        found.add(m.group(1))
    for m in re.finditer(r"\b(?:where|for|let|given)\s+\$?([a-zA-Z])\$?\s*(?:,|and)\s*\$?([a-zA-Z])\$?\b", masked, re.I):
        found.update((m.group(1), m.group(2)))
    spans = [m.group(1) for m in _INLINE_MATH_VAR_RE.finditer(masked)]
    for raw_math in spans:
        for dim_m in re.finditer(r"\\mathbb\{[RCZNQ]\}\^\{([^}]+)\}", raw_math):
            for vm in re.finditer(r"(?<![\\A-Za-z])([a-zA-Z])(?![A-Za-z])", re.sub(r"\\[A-Za-z]+", " ", dim_m.group(1))):
                found.add(vm.group(1))
        for prod_m in re.finditer(r"(?<![\\A-Za-z])([a-zA-Z])(?:_[A-Za-z0-9]+)?\s*\\times\s*([a-zA-Z])(?![A-Za-z])", raw_math):
            found.update((prod_m.group(1), prod_m.group(2)))
        body = _MATH_REL_MACRO_RE.sub(" = ", raw_math)
        body = re.sub(r"\\[A-Za-z]+", " ", body)
        for vm in re.finditer(
            r"(?<![\\A-Za-z])([a-zA-Z])(?:_(?:\{[^{}]*\}|[A-Za-z0-9]+))?(?:\^(?:\{[^{}]*\}|[A-Za-z0-9+-]+))?\s*(?:=|:=|<|>|,|\))",
            body,
        ):
            found.add(vm.group(1))
        m_solo = re.fullmatch(r"\s*([a-zA-Z])(?:_(?:\{[^{}]*\}|[A-Za-z0-9]+))?\s*", body)
        if m_solo:
            found.add(m_solo.group(1))
    return found


def scan_causal_prefix_dag(tex_text: str) -> dict[str, Any]:
    """Zero-token strictly left-to-right causal prefix check across LaTeX (`.tex`) and Markdown (`.md`)."""
    doc_fmt = _detect_doc_format(tex_text or "")
    faults: list[dict[str, Any]] = []
    defined_vars: set[str] = set()
    max_table_seen = 0
    max_fig_seen = 0

    if doc_fmt == "latex":
        main = _strip_main_only(tex_text)
        sec_matches = list(_SEC_HEAD_RE.finditer(main))
        blocks: list[tuple[str, str, bool]] = []
        if sec_matches:
            pre = main[: sec_matches[0].start()].strip()
            if pre:
                blocks.append(("Front (Title & Abstract)", pre, True))
            for idx, sm in enumerate(sec_matches):
                stitle = sm.group(1).strip()
                end = sec_matches[idx + 1].start() if idx + 1 < len(sec_matches) else len(main)
                sbody = main[sm.end() : end].strip()
                is_front = idx == 0 and bool(re.search(r"intro(?:duction)?|overview|引言|导言|概述", stitle, re.I))
                blocks.append((stitle, sbody, is_front))
        else:
            blocks.append(("Front", main.strip(), True))

        abs_m = _ABSTRACT_RE.search(main)
        if abs_m:
            abs_raw = abs_m.group(1)
            abs_plain = latex_text.latex_to_text(abs_raw)
            abs_words = len(re.findall(r"[A-Za-z0-9]+(?:[-'][A-Za-z0-9]+)*", abs_plain))
            abs_no_math = re.sub(r"\$[^$\n]*\$", " ", abs_raw)
            abs_parens = len(re.findall(r"\([^()\n]{8,}\)", abs_no_math))
            if abs_words > 260 or abs_parens >= 5:
                faults.append({
                    "code": "PREFIX_ABSTRACT_CALIPER_BREACH",
                    "section": "Abstract",
                    "paragraph": 1,
                    "detail": f"Abstract ({abs_words}w, {abs_parens} parentheticals) exceeds exemplar caliper (<=220w, 0-2 parens).",
                })
    else:
        blocks = _split_markdown_blocks(tex_text, mask_code=True)

    p_global = 0
    for stitle, sbody, is_front in blocks:
        for tm_full in _THM_FULL_RE.finditer(sbody):
            tbody = tm_full.group(2)
            tlines = len([ln for ln in tbody.splitlines() if ln.strip()])
            titems = len(re.findall(r"\\item\b", tbody))
            if tlines >= 22 or titems >= 4:
                faults.append({
                    "code": "PREFIX_JUMBO_OMNIBUS_THEOREM",
                    "section": stitle,
                    "paragraph": p_global + 1,
                    "detail": f"`{stitle}` packs a {tlines}-line / {titems}-item omnibus `{tm_full.group(1)}`; split into 3-8 line atomic Definitions/Lemmas/Theorems.",
                })
        if _SETUP_TITLE_RE.search(stitle):
            tab_iter = list(_TABLE_ENV_RE.finditer(sbody)) if doc_fmt == "latex" else list(_MD_PIPE_TABLE_RE.finditer(sbody))
            for tab_m in tab_iter:
                pre_tab_vars = defined_vars | _extract_vars_outside_spans(sbody[: tab_m.start()], [])
                tab_src = tab_m.group(1) if doc_fmt == "latex" else tab_m.group(0)
                tab_vars: set[str] = set()
                for im in _INLINE_MATH_VAR_RE.finditer(_mask_currency_dollars(tab_src)):
                    clean_m = re.sub(r"\\[A-Za-z]+", " ", im.group(1))
                    for vm in _SINGLE_VAR_RE.finditer(clean_m):
                        if vm.group(1) not in _STD_FUNC_TOKS:
                            tab_vars.add(vm.group(1))
                unseen_tab = sorted(tab_vars - pre_tab_vars)
                if len(unseen_tab) >= 3:
                    faults.append({
                        "code": "PREFIX_SETUP_SPOILER_TABLE",
                        "section": stitle,
                        "paragraph": p_global + 1,
                        "symbols": unseen_tab[:8],
                        "detail": f"Table inside `{stitle}` previews {len(unseen_tab)} undefined symbols ({', '.join(unseen_tab[:6])}); relocate summary table after main claims.",
                    })
        thm_m = _THM_START_RE.search(sbody) if doc_fmt == "latex" else _MD_THM_START_RE.search(sbody)
        def_re = _DEF_OR_EX_RE if doc_fmt == "latex" else _MD_DEF_OR_EX_RE
        if thm_m and not is_front and len(blocks) >= 2:
            lead = sbody[: thm_m.start()]
            lead_words = re.findall(r"[A-Za-z0-9]+|[\u4e00-\u9fff]", latex_text.latex_to_text(lead) if doc_fmt == "latex" else lead)
            if len(lead_words) < 15 and not def_re.search(lead):
                faults.append({
                    "code": "PREFIX_THEOREM_BEFORE_INTUITION",
                    "section": stitle,
                    "paragraph": p_global + 1,
                    "detail": f"Section `{stitle}` opens directly with a formal theorem after only {len(lead_words)} tokens of setup/intuition.",
                })

        paras = [p.strip() for p in re.split(r"\n\s*\n+", sbody) if p.strip()]
        for para in paras:
            p_global += 1
            if fm_dep := _FWD_SEC_DEP_RE.search(para):
                faults.append({
                    "code": "PREFIX_FORWARD_SECTION_DEPENDENCY",
                    "section": stitle,
                    "paragraph": p_global,
                    "detail": f"`{stitle}` (¶{p_global}) relies on a later section's definition (`{fm_dep.group(0)[:60]}`); define or intuit before use.",
                })
            if is_front:
                if doc_fmt == "markdown":
                    slugs = sorted({m.group(0) for m in _MD_INSIDER_SLUG_RE.finditer(para)})
                    if len(slugs) >= 2:
                        faults.append({
                            "code": "PREFIX_UNGLOSSED_INSIDER_SLUG",
                            "section": stitle,
                            "paragraph": p_global,
                            "detail": f"Opening `{stitle}` (¶{p_global}) leaks internal run/script slugs ({', '.join(slugs[:4])}) before plain explanation.",
                        })
                for bm in _BIG_O_RE.finditer(para):
                    trailing = para[bm.end() : bm.end() + 96]
                    where_vars = set(re.findall(r"\b(?:where|with|for)\s+\$?([a-zA-Z])\$?\b|(?:其中|这里)\s*\$?([a-zA-Z])\$?", trailing))
                    flat_where = {v for pair in where_vars for v in (pair if isinstance(pair, tuple) else (pair,)) if v}
                    causal_vars = defined_vars | _extract_vars_outside_spans(para[: bm.start()], []) | flat_where
                    expr = re.sub(r"\\(?:log|ln|sqrt|poly|tilde|mathcal|mathrm|operatorname)\b", " ", bm.group(1))
                    expr = re.sub(r"\b(?:log|ln|exp|sin|cos|max|min|poly)\b", " ", expr)
                    for vm in _SINGLE_VAR_RE.finditer(expr):
                        v = vm.group(1)
                        if v not in _STD_FUNC_TOKS and v not in causal_vars:
                            faults.append({
                                "code": "PREFIX_ORPHAN_SYMBOL",
                                "section": stitle,
                                "paragraph": p_global,
                                "symbol": v,
                                "detail": f"Complexity/bound `{bm.group(0)}` in `{stitle}` (¶{p_global}) uses symbol `{v}` with 0 prior definition in prefix.",
                            })
                for tm in _TABLE_REF_RE.finditer(para):
                    tnum = int(tm.group(1) or tm.group(2))
                    if tnum >= 3 and max_table_seen == 0:
                        faults.append({
                            "code": "PREFIX_FORWARD_EXHIBIT_JUMP",
                            "section": stitle,
                            "paragraph": p_global,
                            "detail": f"`{stitle}` (¶{p_global}) jumps to Table {tnum} on first read before introducing Table 1 or setup.",
                        })
                    max_table_seen = max(max_table_seen, tnum)
                for fm in _FIG_REF_RE.finditer(para):
                    fnum = int(fm.group(1) or fm.group(2))
                    if fnum >= 3 and max_fig_seen == 0:
                        faults.append({
                            "code": "PREFIX_FORWARD_EXHIBIT_JUMP",
                            "section": stitle,
                            "paragraph": p_global,
                            "detail": f"`{stitle}` (¶{p_global}) jumps to Figure {fnum} on first read before Figure 1.",
                        })
                    max_fig_seen = max(max_fig_seen, fnum)
            else:
                for tm in _TABLE_REF_RE.finditer(para):
                    max_table_seen = max(max_table_seen, int(tm.group(1) or tm.group(2)))
                for fm in _FIG_REF_RE.finditer(para):
                    max_fig_seen = max(max_fig_seen, int(fm.group(1) or fm.group(2)))

            defined_vars |= _extract_vars_outside_spans(para, [])

    return {
        "ok": len(faults) == 0,
        "doc_format": doc_fmt,
        "paragraphs_scanned": p_global,
        "fault_count": len(faults),
        "faults": faults,
    }


def build_causal_prefix_slices(
    full_tex: str,
    *,
    mode: str = "front2",
    total_main_pages: int = 9,
) -> list[dict[str, Any]]:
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
            s0 = clean_md.strip()
            return [{
                "key": "p00_abstract_only",
                "title": "Gate A: Opening Document Only",
                "visible_prefix": s0,
                "focus_span": s0,
                "max_pdf_pages": 1,
                "includes_paper_basis": False,
            }] if s0 else []
        md_slices: list[dict[str, Any]] = []
        pre_md = clean_md[: heads[0].start()].strip()
        if pre_md:
            md_slices.append({
                "key": "p00_abstract_only",
                "title": "Gate A: Opening Lead Only (0 bytes of §1+)",
                "visible_prefix": pre_md,
                "focus_span": pre_md,
                "max_pdf_pages": 1,
                "includes_paper_basis": False,
            })
        end_first = heads[1].start() if len(heads) > 1 else len(clean_md)
        md_slices.append({
            "key": "p01_front_intro" if pre_md else "p00_abstract_only",
            "title": f"Gate {'B' if pre_md else 'A'}: {heads[0].group(1).strip()} (0 bytes of later sections)",
            "visible_prefix": clean_md[:end_first].strip(),
            "focus_span": clean_md[heads[0].start() : end_first].strip(),
            "max_pdf_pages": 2,
            "includes_paper_basis": False,
        })
        if str(mode).strip().lower() == "all_sections":
            for idx in range(1, len(heads)):
                end_k = heads[idx + 1].start() if idx + 1 < len(heads) else len(clean_md)
                md_slices.append({
                    "key": f"p{idx + 1:02d}_sec_{idx + 1}",
                    "title": f"Prefix §1..§{idx + 1}: {heads[idx].group(1).strip()} (0 bytes of §{idx + 2}+)",
                    "visible_prefix": clean_md[:end_k].strip(),
                    "focus_span": clean_md[heads[idx].start() : end_k].strip(),
                    "max_pdf_pages": min(max(1, total_main_pages), idx + 2),
                    "includes_paper_basis": False,
                })
        return md_slices

    main = _strip_main_only(full_tex)
    total_chars = max(1, len(main))
    sec_matches = list(_SEC_HEAD_RE.finditer(main))
    slices: list[dict[str, Any]] = []

    abs_m = _ABSTRACT_RE.search(main)
    pre_sec = main[: sec_matches[0].start()].strip() if sec_matches else main.strip()
    if abs_m:
        abs_only = main[: abs_m.end()].strip()
        slices.append({
            "key": "p00_abstract_only",
            "title": "Gate A: Title & Abstract Only (0 bytes of §1+)",
            "visible_prefix": abs_only,
            "focus_span": abs_m.group(0).strip(),
            "max_pdf_pages": 1,
            "includes_paper_basis": False,
        })
    elif pre_sec:
        slices.append({
            "key": "p00_abstract_only",
            "title": "Gate A: Opening Front Matter Only",
            "visible_prefix": pre_sec,
            "focus_span": pre_sec,
            "max_pdf_pages": 1,
            "includes_paper_basis": False,
        })

    if sec_matches:
        end_s1 = sec_matches[1].start() if len(sec_matches) > 1 else len(main)
        front_s1 = main[:end_s1].strip()
        s1_only = main[sec_matches[0].start() : end_s1].strip()
        slices.append({
            "key": "p01_front_intro",
            "title": f"Gate B: Title + Abstract + {sec_matches[0].group(1).strip()} (0 bytes of §2+)",
            "visible_prefix": front_s1,
            "focus_span": s1_only,
            "max_pdf_pages": min(max(1, total_main_pages), 2),
            "includes_paper_basis": False,
        })
        if str(mode).strip().lower() == "all_sections":
            for idx in range(1, len(sec_matches)):
                end_k = sec_matches[idx + 1].start() if idx + 1 < len(sec_matches) else len(main)
                prefix_k = main[:end_k].strip()
                sec_k = main[sec_matches[idx].start() : end_k].strip()
                est_pages = min(
                    max(1, total_main_pages),
                    max(2, int(math.ceil(total_main_pages * (len(prefix_k) / total_chars)))),
                )
                slices.append({
                    "key": f"p{idx + 1:02d}_sec_{idx + 1}",
                    "title": f"Prefix §1..§{idx + 1}: {sec_matches[idx].group(1).strip()} (0 bytes of §{idx + 2}+)",
                    "visible_prefix": prefix_k,
                    "focus_span": sec_k,
                    "max_pdf_pages": est_pages,
                    "includes_paper_basis": False,
                })
    return slices


def build_blind_cloze_prompt(slice_obj: dict[str, Any]) -> str:
    """Build zero-cheat-sheet Referent Cloze prompt forcing explicit antecedent reconstruction from prefix bytes only."""
    return (
        f"You are a first-time linear reader at `{slice_obj['title']}`.\n"
        "CRITICAL CONSTRAINT: All later sections, Appendix, and author blueprints have been physically deleted. "
        "Do NOT use domain guesswork to fill in missing definitions or subjects.\n"
        "Complete 3 strict Referent Cloze tasks using ONLY the visible prefix below:\n"
        "1. `referent_cloze`: For every technical noun phrase, modified subject, acronym, or math symbol in `FOCUS SPAN`, "
        "write `DEFINED_IN_PREFIX: <exact antecedent>` or `UNDEFINED_FORWARD_JUMP: <what is missing right here>`.\n"
        "2. `reconstructed_dataflow`: Write the 1-line causal/dataflow chain `Input -> Op -> Output` reconstructible so far "
        "(insert `[BROKEN_JUMP]` wherever a step relies on an undefined concept).\n"
        "3. `stranger_stalls`: List concrete sentences where a linear reader stops because subject, symbol, or order is inverted.\n"
        "Return STRICT JSON only:\n"
        '{"slice": "' + slice_obj["key"] + '", '
        '"can_follow_linearly": true|false, '
        '"referent_cloze": [{"term": "...", "status": "DEFINED_IN_PREFIX|UNDEFINED_FORWARD_JUMP", "detail": "..."}], '
        '"reconstructed_dataflow": "...", '
        '"stranger_stalls": [{"quote": "...", "why_linear_reader_stops": "..."}]}\n\n'
        f"--- VISIBLE CUMULATIVE PREFIX ---\n{slice_obj['visible_prefix']}\n--- END VISIBLE PREFIX ---\n\n"
        f"--- FOCUS SPAN TO RECONSTRUCT ---\n{slice_obj['focus_span']}\n--- END FOCUS SPAN ---"
    )


def run_causal_prefix_cloze(
    rp_mod: Any,
    full_tex: str,
    *,
    mode: str = "front2",
    out_dir: Path,
    model: str = "",
    effort: str = "high",
    timeout: int = 0,
    idle_timeout: Any = None,
    runner: Any = None,
    total_main_pages: int = 9,
) -> dict[str, Any]:
    """Execute physical byte-truncated Referent Cloze calls across prefix cutpoints in independent temp dirs."""
    import concurrent.futures

    dag = scan_causal_prefix_dag(full_tex)
    eff_mode = str(mode or "front2").strip().lower()
    if eff_mode == "off":
        return {"ok": dag["ok"], "mode": "off", "dag": dag, "slices": [], "stall_count": 0}
    slices = build_causal_prefix_slices(full_tex, mode=eff_mode, total_main_pages=total_main_pages)
    eff_mdl = (
        model
        or rp_mod.rds_profile.role_model("pi-worker", skill="paper-write")
        or rp_mod.rds_profile.role_model("independent-reviewer", skill="paper-write")
        or "stepthesis/step-5"
    )

    def _run_one(sl: dict[str, Any]) -> dict[str, Any]:
        with rp_mod.rds_profile.isolated_temp_dir(f"rds_iso_cloze_{sl['key']}_") as cdir:
            ok, parsed, raw, used_mdl, diag = rp_mod._call_reviewer_json(
                build_blind_cloze_prompt(sl), cwd=cdir, model=eff_mdl, effort=effort,
                out_file=out_dir / f"cloze_{sl['key']}.json", timeout=timeout, idle_timeout=idle_timeout, runner=runner,
            )
            valid = bool(ok and isinstance(parsed, dict))
            stalls = list(parsed.get("stranger_stalls") or []) if valid else []
            jumps = [
                r for r in (parsed.get("referent_cloze") or [])
                if isinstance(r, dict) and str(r.get("status") or "").upper() == "UNDEFINED_FORWARD_JUMP"
            ] if valid else []
            return {
                "key": sl["key"], "title": sl["title"], "ok": valid,
                "model_used": used_mdl,
                "can_follow_linearly": (parsed.get("can_follow_linearly") is True) if valid else False,
                "undefined_jumps": jumps, "stranger_stalls": stalls,
                **({"error": (diag or raw or "cloze failed")[:200]} if not valid else {}),
            }

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, max(1, len(slices)))) as ex:
        rows = list(ex.map(_run_one, slices)) if slices else []
    stall_cnt = sum(len(r["undefined_jumps"]) + len(r["stranger_stalls"]) for r in rows)
    all_linear = bool(rows) and all(r["ok"] and r["can_follow_linearly"] for r in rows)
    return {"ok": dag["ok"] and stall_cnt == 0 and all_linear, "mode": eff_mode, "dag": dag, "slices": rows, "stall_count": stall_cnt}


def _extract_exemplar_text(exemplar_path: Path) -> str:
    suf = exemplar_path.suffix.lower()
    if suf == ".pdf":
        try:
            import fitz  # type: ignore[import-not-found]
            doc = fitz.open(str(exemplar_path))
            pages = [f"\n=== PAGE {i + 1} ===\n" + doc[i].get_text("text") for i in range(min(len(doc), 25))]
            doc.close()
            raw = "\n".join(pages)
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
        secs = list(_SEC_HEAD_RE.finditer(txt))
        abs_m = _ABSTRACT_RE.search(txt)
        out: dict[str, str] = {"P1": (abs_m.group(0) if abs_m else (txt[: secs[0].start()] if secs else txt[:2500])).strip()[:6000]}
        for i, sm in enumerate(secs):
            end = secs[i + 1].start() if i + 1 < len(secs) else len(txt)
            out[f"P{i + 2}"] = txt[sm.start() : end].strip()[:12000]
        return out
    sec_re = re.compile(r"(?:^|\n)\s*(\d+)\s*(?:[.\n])\s*([A-Z][A-Za-z0-9 ,:\-]{2,70})\n")
    matches = [m for m in sec_re.finditer(txt) if 1 <= int(m.group(1)) <= 12]
    if not matches:
        return {"P1": txt[:3500].strip()}
    out = {"P1": txt[: matches[0].start()].strip()[:5000]}
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(txt)
        out[f"P{i + 2}"] = txt[m.start() : end].strip()[:12000]
    return out


def generate_causal_packets(
    full_tex: str,
    out_dir: Path,
    *,
    waves: str = "all",
    exemplar_path: Path | None = None,
    exemplar_label: str = "Target-Venue Exemplar",
) -> list[dict[str, Any]]:
    """Materialize `P1..Pk` physically causally-masked `.md` packets (`0` bytes of later sections or Appendix)."""
    pkt_dir = out_dir / "packets"
    pkt_dir.mkdir(parents=True, exist_ok=True)
    slices = build_causal_prefix_slices(full_tex, mode="all_sections")
    ex_map = slice_exemplar_sections(exemplar_path)
    w_mode = str(waves or "all").strip().lower()
    packets: list[dict[str, Any]] = []
    for idx, sl in enumerate(slices, 1):
        pid = f"P{idx}"
        if w_mode == "wave1" and idx > 3:
            continue
        if w_mode == "wave2" and idx <= 3:
            continue
        is_p1 = idx == 1
        prior_len = max(0, len(sl["visible_prefix"]) - len(sl["focus_span"]))
        prior_txt = sl["visible_prefix"][:prior_len].strip() if not is_p1 else ""
        ex_sec = ex_map.get(pid) or (ex_map.get(f"P{min(idx, max(1, len(ex_map)))}") if ex_map else "")
        ex_blk = (
            f"## BENCHMARK EXEMPLAR ({exemplar_label}) — Matched {pid}\n{ex_sec}\n\n"
            if ex_sec
            else (
                "## EXEMPLAR STRUCTURAL CALIPER (Venue Gold Baseline)\n"
                "- Abstract: 160–210 words, <= 3 symbols defined in-line, 0 defensive parentheticals, 0 display formulas.\n"
                "- Setup & Body: 3–8 line standalone `Definition` / `Lemma` / `Theorem` blocks (1–2 sentences plain intuition before & after); "
                "never pack 4+ subclaims into 30–45 line omnibus theorems; place summary result tables AFTER main theorems.\n\n"
            )
        )
        hdr = f"# CAUSAL MASKING LEVEL {idx} ({pid}): {sl['title']} (All Later Sections & Appendices PHYSICALLY MASKED)\n\n"
        if is_p1:
            body = f"{hdr}{ex_blk}## TARGET MANUSCRIPT — {pid} (Title + Abstract ONLY)\n{sl['visible_prefix']}\n"
            desc = "Title + Abstract ONLY（§1–§N 与附录全部物理遮挡）"
        else:
            body = (
                f"{hdr}{ex_blk}"
                f"## ALREADY-READ CUMULATIVE PREFIX (Read-Only Prior Context)\n{prior_txt}\n\n"
                f"## TARGET SECTION TO AUDIT — {pid} ({sl['title']})\n{sl['focus_span']}\n"
            )
            desc = f"已读前序章节 -> 逐段评估 {sl['title']}（后续所有章节与附录全部物理遮挡）"
        pfile = pkt_dir / f"{pid}_{sl['key']}.md"
        pfile.write_text(body, encoding="utf-8")
        packets.append({"id": pid, "key": sl["key"], "title": sl["title"], "is_p1": is_p1, "desc": desc, "packet_path": pfile})
    return packets


def build_causal_masked_prompt(
    pid: str,
    desc: str,
    *,
    is_p1: bool,
    exemplar_label: str = "标杆论文",
    doc_format: str = "latex",
) -> str:
    """Build the strict causal-masking Chinese audit prompt calibrated against the exemplar caliper."""
    if doc_format == "markdown":
        return (
            "你是一位严厉、诚实、绝不客套的陌生技术读者，正在执行**严格物理因果遮挡（Causal Masking）的人类顺序阅读审计**。\n"
            f"当前阅读进度：{desc}。后续章节已物理剥离——凡本节依赖但未在已读前缀交代的概念、缩写、符号、内部实验代号或跳号图表，"
            "一律判为**顺序阅读断链**；同时严查 AI 腔（空泛时代开场、`不是A而是B` 造势排比、`构建闭环/经验沉淀` 抽象包装、括号免责堆砌、空心口号收尾）。\n"
            "请直接给证据（禁任何客套开头）：\n"
            "1. **总体裁决**：首行必须给出 `可读性裁决：X/10`（1–10 分），并用 3–4 行小表总结：前向跳步数、未铺垫术语/代号、AI 套话/括号炸弹数、陌生人能否一次顺读复述。\n"
            "2. **顺序断链与 AI 味清单（从上到下）**：位置 | 类型（未定义前向跳步/内部黑话/聊天残留/抽象包装/括号补丁） | 原文短引 | 读者卡点。\n"
            "3. **从最早断裂处顺流重铸处方**：指出最早发生理解断裂的位置，给出补齐前置铺垫后的自然顺写示范（严禁靠往旧句塞括号打补丁）。\n"
        )
    extra = (
        "4. **重写示范（P1 专属）**：对标标杆摘要卡尺（约 150–180 英文词、符号 <= 3 个、零防御性括号、零公式堆砌，"
        "按「核心问题 -> 两极困境 -> 本文主问 -> 核心结论直觉人话 -> 整体图景」因果流），给出完整**英文精简摘要 + 忠实中文译文**并标英文词数。\n"
        if is_p1
        else "4. **因果重构处方（逐段可执行）**：给出本节改写的新段落骨架（如何把巨无霸定理拆成 3–8 行原子 Definition/Lemma/Theorem、"
        "哪些前向剧透表/防御括号应删或后移到后文/附录、段间缺哪句过渡人话）。\n"
    )
    return (
        "你是一位严厉、诚实、绝不客套的顶会审稿人，正在执行**严格物理因果遮挡（Causal Masking）的人类线性阅读审计**。\n"
        f"当前阅读进度：{desc}。后续任何章节与附录均已物理剥离——凡本节使用却未在已读前缀清晰定义或铺垫直觉的符号、术语、常量、前向图表引用，"
        "一律判为**因果断链 / 遮挡违规**。\n"
        f"请严格对照上下文顶部的 **{exemplar_label}** 对应章节/卡尺，用中文（数学/ML 熟词保持英文）直接给证据（禁任何夸奖或客套开头）：\n"
        "1. **总体裁决与硬指标对照表**：首行必须给出 `可读性裁决：X/10`（1–10 分），并用 4–5 行小表对比「标杆 vs. 本稿当前节」在篇幅/句长、"
        "未铺垫符号数、定义/定理原子粒度（3–8 行原子块 vs. 打包巨定理）、防御括号/提前剧透表上的硬差距。\n"
        "2. **因果遮挡违规清单（按从上到下阅读顺序逐段抓）**：位置 | 违规类型（未定义符号/符号冲突/前向剧透/缺直觉跳步/括号补丁/巨型打包） | 原文短引 | 读者卡点。\n"
        "3. **逐段结构诊断**：标杆如何先立需求再给形式定义？本稿哪几处属于审稿补丁堆砌（patch accumulation）或隐含数学外推/下标漏洞？\n"
        f"{extra}总字数控制在 800–1200 字，刀刀见骨。"
    )


def parse_causal_score_10(text: str) -> float | None:
    m = _SCORE10_RE.search(text or "")
    if not m:
        return None
    try:
        val = float(m.group(1) or m.group(2))
        return val if 0.0 <= val <= 10.0 else None
    except ValueError:
        return None


def run_causal_masked_audit(
    target: Path,
    *,
    out_dir: Path,
    waves: str = "all",
    exemplar: Path | None = None,
    models: list[str] | None = None,
    dual_family: bool = False,
    min_score_10: float = 7.0,
    timeout: int = 300,
    dry_run: bool = False,
    dispatch_fn: Any = None,
) -> dict[str, Any]:
    """Run physically causally-masked `--pure --strict-context` prefix audits (`P1..Pk`) across 1 or 2 model families."""
    import os
    import dispatch_gpt
    import rds_fs_util
    import rds_paper_cockpit as _rpc
    import rds_paper_ir_pack as _rpip
    import rds_profile
    import rds_workspace

    out_dir.mkdir(parents=True, exist_ok=True)
    ws = rds_workspace.discover_workspace(target)
    proj_root = Path(ws["project_root"]).resolve()
    is_md_file = bool(target.is_file() and target.suffix.lower() in (".md", ".markdown", ".txt"))
    pdir = (target.parent if is_md_file else (Path(ws["paper_dir"]) if ws.get("paper_dir") else (target if target.is_dir() else target.parent))).resolve()
    if waves == "all" and not dry_run and not is_md_file:
        if blk_msg := _rpip.check_cli_review_budget(pdir, "causal", [], want_blank=False, force_extra_round=False):
            return {"mode": "causal", "ok": False, "complete": False, "hard_stop": "REVIEW_ERROR_BUDGET_EXHAUSTED", "error": blk_msg, "dag": {"ok": True, "fault_count": 0, "faults": []}, "slices": []}
    if target.is_file() and target.suffix.lower() in (".tex", ".md", ".markdown", ".txt"):
        full_tex = target.read_text(encoding="utf-8-sig", errors="replace")
    else:
        full_tex = str(_rpc.build_manuscript_view(pdir).get("expanded") or "")

    manuscript_files = {p.resolve() for p in _rpc._collect_tex_files(pdir)} | {p.resolve() for p in pdir.glob("*.pdf")}
    if target.is_file():
        manuscript_files.add(target.resolve())

    def _safe_exemplar(cand: Path | None, *, from_config: bool) -> Path | None:
        if cand is None or not cand.exists() or cand.is_dir():
            return None
        try:
            st = os.lstat(cand)
            res_c = cand.resolve()
        except OSError:
            return None
        if cand.is_symlink() or rds_fs_util.stat_is_reparse_or_link(st, str(cand)):
            return None
        if from_config and not res_c.is_relative_to(proj_root):
            return None
        if res_c in manuscript_files or any(os.path.samefile(res_c, mf) for mf in manuscript_files if mf.exists()):
            return None
        return res_c

    ex_path = _safe_exemplar(exemplar, from_config=False)
    if ex_path is None and exemplar is None:
        for cfg_p in (pdir / ".rds" / "paper_basis.json", pdir / "paper_gate.json"):
            if cfg_p.is_file():
                try:
                    raw_c = json.loads(cfg_p.read_text(encoding="utf-8-sig"))
                    ep = raw_c.get("exemplar_path") if isinstance(raw_c, dict) else None
                    if ep and (safe_c := _safe_exemplar(pdir / str(ep), from_config=True)) is not None:
                        ex_path = safe_c
                        break
                except (OSError, ValueError):
                    pass
    ex_label = ex_path.stem if (ex_path and ex_path.is_file()) else "Venue Gold Exemplar"
    dag = scan_causal_prefix_dag(full_tex)
    packets = generate_causal_packets(full_tex, out_dir, waves=waves, exemplar_path=ex_path, exemplar_label=ex_label)

    if models:
        eff_models = [m.strip() for m in models if m.strip()]
    elif dual_family:
        m1 = rds_profile.role_model("pi-worker", skill="paper-write") or "stepthesis/step-5"
        m2 = rds_profile.role_model("cross-family-reviewer", skill="paper-write") or "gpt-6.3-astra"
        if m2 == m1 or m2.split("/")[-1] == m1.split("/")[-1]:
            m2 = "gpt-6.3-astra" if "step-5" in m1 else "stepthesis/step-5"
        eff_models = [m1, m2]
    else:
        eff_models = [rds_profile.role_model("pi-worker", skill="paper-write") or "stepthesis/step-5"]

    if dry_run:
        summary = {
            "mode": "causal", "dry_run": True, "ok": dag["ok"], "waves": waves,
            "exemplar": str(ex_path) if ex_path else None, "models": eff_models,
            "dag": dag, "packets": [{"id": p["id"], "title": p["title"], "path": str(p["packet_path"])} for p in packets],
        }
        (out_dir / "causal_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return summary

    dfn = dispatch_fn or dispatch_gpt.dispatch_worker
    jobs = [(mdl, re.sub(r"[^a-zA-Z0-9]+", "_", mdl.split("/")[-1]).strip("_").lower()[:16], pkt) for pkt in packets for mdl in eff_models]

    def _exec_job(job: tuple[str, str, dict[str, Any]]) -> dict[str, Any]:
        mdl, tag, pkt = job
        prompt = build_causal_masked_prompt(
            pkt["id"], pkt["desc"], is_p1=pkt["is_p1"], exemplar_label=ex_label, doc_format=dag.get("doc_format", "latex")
        )
        with rds_profile.isolated_temp_dir(f"rds_causal_{tag}_{pkt['id']}_") as iso_repo:
            iso_pkt = iso_repo / pkt["packet_path"].name
            iso_pkt.write_bytes(pkt["packet_path"].read_bytes())
            res = dfn(
                repo=iso_repo, task_id=f"causal-{tag}-{pkt['id']}", prompt=prompt, model=mdl,
                sandbox="read-only", pure_reasoning=True, strict_context=True,
                context_files=[iso_pkt.name], per_file_cap=75_000, total_cap=75_000, timeout=timeout,
            )
        reply = str(res.get("reply") or res.get("stdout") or res.get("error") or "").strip()
        md_out = out_dir / f"{tag}_{pkt['id']}.md"
        md_out.write_text(f"<!-- model={mdl} slice={pkt['id']} ok={res.get('ok')} -->\n{reply}\n", encoding="utf-8")
        score = parse_causal_score_10(reply)
        return {
            "slice": pkt["id"], "title": pkt["title"], "model": mdl, "tag": tag,
            "ok": bool(res.get("ok")), "score_10": score, "report_path": str(md_out),
            "excerpt": " ".join(reply.splitlines()[:4])[:220],
        }

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, max(1, len(jobs)))) as ex:
        raw_rows = list(ex.map(_exec_job, jobs)) if jobs else []

    by_slice: list[dict[str, Any]] = []
    scores_all = [r["score_10"] for r in raw_rows if isinstance(r.get("score_10"), (int, float))]
    for pkt in packets:
        srows = [r for r in raw_rows if r["slice"] == pkt["id"]]
        svals = [r["score_10"] for r in srows if r.get("ok") and isinstance(r.get("score_10"), (int, float))]
        complete_slice = len(svals) == len(eff_models) and all(r["ok"] for r in srows)
        min_s = min(svals) if svals else None
        by_slice.append({
            "id": pkt["id"], "title": pkt["title"], "packet_path": str(pkt["packet_path"]),
            "min_score_10": min_s, "passes_bar": bool(complete_slice and min_s is not None and min_s >= min_score_10),
            "reviews": srows,
        })
    if waves == "all" and raw_rows and not is_md_file and (pdir / ".rds" / "paper_basis.json").is_file():
        _rpc.record_critique_pass(pdir, mode="causal", manuscript_sha=_rpc.canonical_tex_digest(pdir))

    all_completed = bool(raw_rows) and all(r["ok"] for r in raw_rows)
    all_pass_bar = all(s["passes_bar"] for s in by_slice) if by_slice else False
    md_lines = [
        f"# 因果遮挡前缀盲评总表 (`waves={waves}`, `exemplar={ex_label}`, `bar={min_score_10}/10`)",
        "",
        "| 前缀切片（物理遮挡后续章节） | " + " | ".join(eff_models) + " | 最低分 | 状态 |",
        "| :--- | " + " | ".join(":---:" for _ in eff_models) + " | :---: | :---: |",
    ]
    for s in by_slice:
        by_m = {r["model"]: r for r in s["reviews"]}
        cells = [f"{by_m[m]['score_10']}/10" if (m in by_m and by_m[m]["score_10"] is not None) else ("ERR" if m in by_m and not by_m[m]["ok"] else "?") for m in eff_models]
        st_lbl = "PASS" if s["passes_bar"] else "BLOCK"
        md_lines.append(f"| **{s['id']}** · {s['title'][:44]} | " + " | ".join(cells) + f" | {s['min_score_10'] if s['min_score_10'] is not None else '?'} | {st_lbl} |")
    if dag["faults"]:
        md_lines.extend(["", "## 0-Token 因果前缀 DAG 硬违规", *[f"- `{f['code']}` ({f['section']}): {f['detail']}" for f in dag["faults"][:10]]])
    report_md = "\n".join(md_lines) + "\n"
    (out_dir / "causal_report.md").write_text(report_md, encoding="utf-8")
    summary = {
        "schema": "rds.causal_masked_audit.v1", "mode": "causal",
        "ok": bool(all_completed and all_pass_bar and dag["ok"]),
        "complete": all_completed, "waves": waves, "exemplar": str(ex_path) if ex_path else None,
        "models": eff_models, "min_score_bar": min_score_10,
        "mean_score_10": round(sum(scores_all) / len(scores_all), 2) if scores_all else None,
        "dag": dag, "slices": by_slice, "report_markdown_path": str(out_dir / "causal_report.md"),
    }
    (out_dir / "causal_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return summary


def main(argv: list[str] | None = None) -> int:
    import rds_workspace

    ap = argparse.ArgumentParser(prog="rds review --mode causal", description="Physically causally-masked front-to-back prefix audit.")
    ap.add_argument("target", nargs="?", type=Path, default=None)
    ap.add_argument("--out-dir", type=Path, default=None)
    ap.add_argument("--waves", choices=("wave1", "wave2", "all"), default="all", help="wave1=P1..P3 (Abstract+§1+§2), wave2=P4..Pk, all=P1..Pk")
    ap.add_argument("--exemplar", type=Path, default=None, help="Optional target-venue benchmark paper (.pdf/.tex/.txt/.md)")
    ap.add_argument("--models", default="", help="Comma-separated models (e.g. stepthesis/step-5,gpt-6.3-astra)")
    ap.add_argument("--dual-family", "--cross", "--cross-family", dest="dual_family", action="store_true", help="Run dual-family step-5 + gpt-6.3-astra consensus")
    ap.add_argument("--min-score", type=float, default=7.0)
    ap.add_argument("--timeout", type=int, default=300)
    ap.add_argument("--dry-run", "--prepare-only", dest="dry_run", action="store_true")
    ap.add_argument("--compact", action="store_true")
    ap.add_argument("--json", action="store_true")
    args, _ = ap.parse_known_args(argv)

    ws = rds_workspace.discover_workspace(args.target)
    pdir = Path(ws["paper_dir"]) if ws.get("paper_dir") else (args.target or Path(ws["project_root"]))
    out_dir = args.out_dir or rds_workspace.make_run_dir(pdir if pdir.is_dir() else pdir.parent, "causal")
    mlist = [m.strip() for m in args.models.split(",") if m.strip()] or None
    res = run_causal_masked_audit(
        args.target or pdir, out_dir=out_dir, waves=args.waves, exemplar=args.exemplar,
        models=mlist, dual_family=args.dual_family, min_score_10=args.min_score,
        timeout=args.timeout, dry_run=args.dry_run,
    )
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif (out_dir / "causal_report.md").is_file():
        print((out_dir / "causal_report.md").read_text(encoding="utf-8").rstrip())
    else:
        print(f"CAUSAL PREFIX AUDIT [{'PASS' if res['ok'] else 'BLOCK'}] packets={len(res.get('packets', res.get('slices', [])))} dag_faults={res['dag']['fault_count']} out={out_dir}")
    return 0 if (args.dry_run or res["ok"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
