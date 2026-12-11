"""Deterministic manuscript narrative, concept hygiene, overclaim & structural spine checks (0 LLM tokens).

Follows RDS CHARTER Rule 3:
- Hard errors (`errors`): objective, decidable structural/semantic defects (runaway captions,
  unreferenced main-body floats, conflicting ML acronym expansions, TOST null-as-equivalence
  fallacies, and caption-vs-body deprecated-symbol drift).
- Advisory warnings (`warnings`): prose/rhythm/story craft signals (4-decimal walls, raw CIs in
  abstracts, nested brackets, parenthetical bombs, TOC/defensive contribution filler, excessive
  Title-Case coinages, unanchored contribution bullets, math-first Method openings, late float refs).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import latex_text  # noqa: E402

_AMBIGUOUS_ACRONYMS = frozenset({"LR", "CE", "CI", "EM", "HT", "ZS", "KL", "RL", "LM", "QA", "KD", "PE"})
_SECTION_RE = re.compile(r"\\section\*?(?:\[[^\]]*\])?\{((?:[^{}]|\{(?:[^{}]|\{[^{}]*\})*\})*)\}")
_APPENDIX_RE = re.compile(r"\\appendix\b|\\begin\{appendices\}")
_CAPTION_START_RE = re.compile(r"\\caption(?:\[[^\]]*\])?\{")
_FLOAT_LABEL_RE = re.compile(r"\\label\{((?:fig|tab|table|figure):[^}]+)\}", re.I)
_REF_KEYS_RE = re.compile(r"\\(?:ref|eqref|autoref|cref|Cref|pageref|subref)\{([^}]+)\}")
_ABS_RE = re.compile(r"\\begin\{abstract\}(.*?)\\end\{abstract\}", re.S)
_DEC4_RE = re.compile(r"\b\d+\.\d{4,}\b")
_ABS_CI_RE = re.compile(r"\b(?:95\s*\\%|95%|CI)\s*(?:CI)?\s*[:=]?\s*\[\s*[-+]?\d+(?:\.\d+)?\s*,\s*[-+]?\d+(?:\.\d+)?\s*\]")
_ABS_PVAL_RE = re.compile(r"(?<![-\w\\])[pP]\s*(?:(?:<|\\le|\\leq|\\ll)\s*(?:0?\.\d+|\d+\s*\\times\s*10)|=\s*(?:0?\.0\d*|0?\.10*\b))")
_CONCLUSION_SEC_RE = re.compile(r"\\section\*?(?:\[[^\]]*\])?\{[^}]*(?:conclusion|concluding|discussion\s+and\s+conclusion|总结|结论)[^}]*\}", re.I)
_STAT_NUM_RE = re.compile(r"(?<![A-Za-z0-9_.])(\d+\.\d+)(?:(?:\s*\\%|\s*%|[x×])(?![A-Za-z0-9_.])|(?![A-Za-z0-9_.]))")
_LET_MATH_START_RE = re.compile(r"^\s*(?:Let|Suppose|Given|Consider)\s+\$[^$]{1,40}\$", re.I)
_UNIT_RANGE_RE = re.compile(r"\[\s*0(?:\.0+)?\s*,\s*1(?:\.0+)?\s*\]")
_NESTED_PAREN_RE = re.compile(r"\([^()]*\([^()]+\)[^()]*\)|（[^（）]*（[^（）]+）[^（）]*）")
_PAREN_CLAUSE_RE = re.compile(r"\(([^()]{140,})\)")
_TOC_FILLER_RE = re.compile(r"\b(?:the\s+rest\s+of\s+(?:this|the)\s+paper\s+is\s+organized|remainder\s+of\s+the\s+paper\s+is\s+structured)\b", re.I)
_TOC_CONTRIB_LABEL_RE = re.compile(
    r"^\s*\\(?:textbf|emph|textit)\{\s*(?:method(?:ology)?|approach|framework|architecture|model|algorithm|experiments?|evaluation|results?|theory|theoretical\s+analysis|analysis|ablation|contributions?|方法|实验|理论|分析|框架)\.?\s*\}",
    re.I,
)
_CHECKLIST_NEG_RE = re.compile(
    r"(?:\b(?:without|zero|no|neither|nor|free\s+of)\b|不使用|不依赖|无需|不用|不借助|无须|零[\u4e00-\u9fffA-Za-z])",
    re.I,
)
_DEFENSIVE_CONTRIB_RE = re.compile(r"^(?:although|despite|while\s+(?:limited|modest|preliminary|not\s+universal))\b", re.I)
_TOST_CLAIM_RE = re.compile(r"\b(?:equivalent|identical|equal\s+performance|no\s+difference|indistinguishable)\b", re.I)
_TOST_PVAL_RE = re.compile(r"\bp\s*(?:>|>=|\\ge|\\geq)\s*0?\.0[15]\b", re.I)
_TOST_EXEMPT_RE = re.compile(r"\b(?:TOST|equivalence\s+test|equivalence\s+bound|non-inferiority|power\s+analysis|confidence\s+interval)\b", re.I)
_UNIVERSAL_CLAIM_RE = re.compile(r"\b(?:always\s+guarantees?|guarantees?\s+zero\s+error|completely\s+eliminates?\s+all|proves?\s+causality)\b", re.I)
_COINAGE_RE = re.compile(r"\b([A-Z][a-z]+(?:\s+[A-Z][a-z]+){1,2}\s+(?:Mechanism|Framework|Module|Architecture|Operator|Pipeline|Engine|Loss|Gate|Router))\b")
_ACRONYM_EXP_RE = re.compile(r"\b([A-Za-z][a-z]+(?:\s+[A-Za-z][a-z]+){1,4})\s*\(([A-Z]{2,4})\)")
_DISPLAY_EQ_RE = re.compile(r"\\begin\{(?:equation|align|gather|multline)\*?\}|\\\[|\$\$")
_TABLE_ENV_RE = re.compile(r"\\begin\{(?:tabular\*?|tabularx|tabulary|longtable)\}.*?\\end\{(?:tabular\*?|tabularx|tabulary|longtable)\}", re.S)


def _allowed(code: str, allow: set[str], disabled: set[str]) -> bool:
    cl = code.lower()
    return any(cl.startswith(x) for x in allow | disabled)


def _strip_tables_and_math(tex: str) -> str:
    no_tab = _TABLE_ENV_RE.sub(" ", tex)
    no_eq = re.sub(r"\\begin\{(equation|align|gather|multline)\*?\}.*?\\end\{\1\*?\}", " ", no_tab, flags=re.S)
    no_eq = re.sub(r"(?<!\\)\\\[[\s\S]*?(?<!\\)\\\]", " ", no_eq)
    return latex_text.mask_inline_math(no_eq, " MATH ")


def _extract_captions(tex: str) -> list[tuple[int, str, bool]]:
    """Return list of (start_pos, caption_body, is_unclosed)."""
    out: list[tuple[int, str, bool]] = []
    for m in _CAPTION_START_RE.finditer(tex):
        depth, pos = 1, m.end()
        while pos < len(tex) and depth > 0:
            if tex[pos] == "\\":
                pos += 2
                continue
            if tex[pos] == "{":
                depth += 1
            elif tex[pos] == "}":
                depth -= 1
            pos += 1
        out.append((m.start(), tex[m.end() : max(m.end(), pos - (1 if depth == 0 else 0))], depth != 0))
    return out


def _split_main_and_appendix(tex: str) -> tuple[str, str]:
    m = _APPENDIX_RE.search(tex)
    return (tex[: m.start()], tex[m.start() :]) if m else (tex, "")


def check_narrative_texts(
    file_texts: list[tuple[str, str]],
    *,
    cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run deterministic narrative, concept-hygiene, overclaim & structural-spine checks."""
    conf = cfg or {}
    if conf.get("disable_narrative_checks") is True:
        return {"errors": [], "warnings": [], "checked_files": len(file_texts)}
    disabled = {str(x).strip().lower() for x in (conf.get("disable_narrative_checks") or []) if isinstance(x, str)} if isinstance(conf.get("disable_narrative_checks"), list) else set()
    allow = {str(x).strip().lower() for x in (conf.get("narrative_checks_allow") or []) if isinstance(x, str)}

    errors: list[str] = []
    warnings: list[str] = []

    def _emit(bucket: list[str], code: str, msg: str) -> None:
        if not _allowed(code, allow, disabled):
            bucket.append(f"{code} {msg}")

    combined_clean = "\n\n".join(latex_text.strip_tex_comments(t) for _, t in file_texts)
    main_body, _ = _split_main_and_appendix(combined_clean)

    # 1. Runaway captions (objective error) + caption-vs-term drift
    deprecated_terms: list[tuple[str, str]] = []
    raw_terms = conf.get("terms") or {}
    if isinstance(raw_terms, dict):
        for canon, bads in raw_terms.items():
            for b in ([bads] if isinstance(bads, str) else list(bads or [])):
                if b and b != canon:
                    deprecated_terms.append((str(b), str(canon)))

    for rel, raw in file_texts:
        clean = latex_text.strip_tex_comments(raw)
        for pos, body, unclosed in _extract_captions(clean):
            ln = clean.count("\n", 0, pos) + 1
            if unclosed or len(body) > 1200 or re.search(r"\\section\b|\\end\{(?:figure|table)\*?\}", body):
                _emit(errors, "LEAK-RUNAWAY-CAPTION", f"{rel}:{ln}: caption unclosed, >1200 chars, or swallows section/float end")
            for bad, canon in deprecated_terms:
                if re.search(rf"(?<![A-Za-z0-9_-]){re.escape(bad)}(?![A-Za-z0-9_-])", body):
                    _emit(errors, "CONCEPT-FIG-TEXT-DRIFT", f"{rel}:{ln}: caption uses stale term {bad!r} instead of canonical {canon!r}")

    # 2. Structural spine: unreferenced main-body floats (error) & late refs (warning)
    all_refs: dict[str, int] = {}
    for m in _REF_KEYS_RE.finditer(combined_clean):
        for k in (x.strip() for x in m.group(1).split(",")):
            if k and k not in all_refs:
                all_refs[k] = m.start()

    sec_offsets = [m.start() for m in _SECTION_RE.finditer(main_body)]

    def _sec_idx(pos: int) -> int:
        return sum(1 for s in sec_offsets if s <= pos)

    for m in _FLOAT_LABEL_RE.finditer(main_body):
        lbl = m.group(1).strip()
        if lbl not in all_refs:
            _emit(errors, "SPINE-FLOAT-UNREFERENCED", f"main-body float \\label{{{lbl}}} is never referenced in text")
        else:
            ref_pos = all_refs[lbl]
            if ref_pos > m.start() and (_sec_idx(ref_pos) - _sec_idx(m.start())) >= 2:
                _emit(warnings, "SPINE-FLOAT-LATE-REF", f"float \\label{{{lbl}}} appears >=2 sections before its first \\ref")

    # 3. Concept hygiene: ambiguous ML acronym sense clash (objective error) & >4 Title-Case coinages (warning)
    acro_senses: dict[str, set[str]] = defaultdict(set)
    plain_all = latex_text.latex_to_text(combined_clean)
    for m in _ACRONYM_EXP_RE.finditer(plain_all):
        phrase, acr = " ".join(m.group(1).lower().split()), m.group(2)
        if acr in _AMBIGUOUS_ACRONYMS:
            words = phrase.split()
            tail = " ".join(words[-len(acr):]) if len(words) >= len(acr) else phrase
            acro_senses[acr].add(tail)
    for acr, senses in sorted(acro_senses.items()):
        if len(senses) > 1:
            _emit(errors, f"CONCEPT-SENSE-CLASH-{acr}", f"acronym {acr} expanded to conflicting senses: {', '.join(sorted(senses))}")

    coinages = {m.group(1).strip() for m in _COINAGE_RE.finditer(plain_all)}
    if len(coinages) > 4:
        _emit(warnings, "CONCEPT-TITLECASE-COINAGE", f"{len(coinages)} coined framework names (>4): {', '.join(sorted(coinages)[:6])}")

    # 4. Per-file prose, abstract, overclaim, contribution & math-first checks
    for rel, raw in file_texts:
        clean = latex_text.strip_tex_comments(raw)
        prose_tex = _strip_tables_and_math(clean)
        # Remove \ref{...}(b) panel sub-references before nested-paren check
        prose_no_ref = re.sub(r"\\(?:ref|cref|Cref|autoref|eqref)\{[^}]+\}\s*\([a-zA-Z0-9]+\)", "REF", prose_tex)
        prose_plain = latex_text.latex_to_text(prose_no_ref)

        # Abstract hygiene: raw CI, p-values, and 4-decimal precision noise
        if abs_m := _ABS_RE.search(clean):
            abs_raw = latex_text.strip_cites(abs_m.group(1))
            abs_clean = _UNIT_RANGE_RE.sub("[RANGE]", abs_raw)
            if _ABS_CI_RE.search(abs_clean):
                _emit(warnings, "NARR-ABS-CI", f"{rel}: raw CI interval in Abstract (keep headline anchor in Abstract, full CI in Results)")
            if _ABS_PVAL_RE.search(abs_raw):
                _emit(warnings, "NARR-ABS-PVAL", f"{rel}: raw p-value in Abstract (report effect size in Abstract, test stats in Results)")
            if _DEC4_RE.search(abs_raw):
                _emit(warnings, "NARR-ABS-4DEC", f"{rel}: 4-decimal numeral in Abstract (use concise rounded anchors)")

        # Sentence-level checks: 4-dec wall, TOST fallacy, universal overclaim
        for sent in re.split(r"(?<=[.!?。！？])\s+", prose_plain):
            s = sent.strip()
            if len(s) < 12:
                continue
            if len(_DEC4_RE.findall(s)) >= 3:
                _emit(warnings, "NARR-4DEC-WALL", f"{rel}: >=3 4-decimal numbers in one prose sentence: {s[:95]}")
            if _TOST_PVAL_RE.search(s) and _TOST_CLAIM_RE.search(s) and not _TOST_EXEMPT_RE.search(s):
                _emit(errors, "OVERCLAIM-TOST-FALLACY", f"{rel}: equivalence claimed from p>0.05 without TOST/equivalence bound: {s[:100]}")
            if _UNIVERSAL_CLAIM_RE.search(s):
                _emit(warnings, "OVERCLAIM-UNIVERSAL", f"{rel}: absolute/causal overclaim: {s[:100]}")
            if s.endswith(("?", "？")) and len(_CHECKLIST_NEG_RE.findall(s)) >= 3:
                _emit(warnings, "NARR-CHECKLIST-QUESTION", f"{rel}: question packs >=3 negative/zero constraints into a checklist sentence: {s[:100]}")

        if _NESTED_PAREN_RE.search(prose_plain):
            _emit(warnings, "NARR-NESTED-BRACKETS", f"{rel}: nested parentheticals in prose; split into plain sentences")
        if _PAREN_CLAUSE_RE.search(prose_plain):
            _emit(warnings, "NARR-PAREN-BOMB", f"{rel}: parenthetical clause >140 chars; promote to a standalone sentence")
        if _TOC_FILLER_RE.search(prose_plain):
            _emit(warnings, "STORY-TOC-CONTRIB-HEADER", f"{rel}: generic paper-organization roadmap filler")

        # Contribution bullets: defensive hedges & missing evidence anchor
        for cm in re.finditer(r"(?:contributions?|summariz\w+\s+as\s+follows)[^\\]*\\begin\{(?:itemize|enumerate)\}(.*?)\\end\{(?:itemize|enumerate)\}", clean, re.S | re.I):
            for item in re.split(r"\\item\b", cm.group(1))[1:]:
                it_plain = latex_text.latex_to_text(item).strip()
                if not it_plain:
                    continue
                if _TOC_CONTRIB_LABEL_RE.search(item.lstrip()):
                    _emit(warnings, "STORY-TOC-CONTRIB-LABEL", f"{rel}: contribution bullet opens with zero-info section label instead of claim/mechanism: {it_plain[:85]}")
                if _DEFENSIVE_CONTRIB_RE.search(it_plain) and "a simple fix" not in it_plain.lower():
                    _emit(warnings, "STORY-DEFENSIVE-CONTRIB", f"{rel}: contribution bullet opens defensively: {it_plain[:85]}")
                has_anchor = bool(_REF_KEYS_RE.search(item) or latex_text.has_cite(item) or re.search(r"\b(?:Section|Sec\.|Table|Figure|Fig\.|Theorem|Proposition|Lemma)\s*\d|\d+(?:\.\d+)?\s*(?:%|\\\%|x|×)", item, re.I))
                if not has_anchor and len(it_plain) >= 35:
                    _emit(warnings, "SPINE-CONTRIB-NO-EVIDENCE", f"{rel}: contribution bullet lacks section/table/figure/numeric anchor: {it_plain[:85]}")

        # Method opening with raw display math or "Let $x$..." before motivating consequence
        for sm in _SECTION_RE.finditer(clean):
            title = sm.group(1).strip()
            if re.search(r"\b(?:method|approach|framework|model|formulation)\b|方法", title, re.I):
                after = clean[sm.end() : sm.end() + 450]
                if _LET_MATH_START_RE.search(after.lstrip()):
                    _emit(warnings, "SPINE-MATH-FIRST", f"{rel}: section '{title}' opens with 'Let $...$' before stating the motivating consequence")
                else:
                    eq_m = _DISPLAY_EQ_RE.search(after)
                    if eq_m:
                        lead_words = len(latex_text.latex_to_text(after[: eq_m.start()]).split())
                        if lead_words < 15:
                            _emit(warnings, "SPINE-MATH-FIRST", f"{rel}: section '{title}' opens with display math after only {lead_words} words")

    # 5. Conclusion introducing new decimal numbers absent from body/tables/captions
    concl_m = _CONCLUSION_SEC_RE.search(main_body)
    if concl_m:
        before_concl = main_body[: concl_m.start()]
        after_start = main_body[concl_m.end() :]
        next_sec = _SECTION_RE.search(after_start)
        concl_body = after_start[: next_sec.start()] if next_sec else after_start
        body_nums = {round(float(m.group(1)), 2) for m in _STAT_NUM_RE.finditer(before_concl)}
        new_nums: list[str] = []
        for m in _STAT_NUM_RE.finditer(concl_body):
            v = round(float(m.group(1)), 2)
            if v not in body_nums and round(v * 100.0, 2) not in body_nums and round(v / 100.0, 2) not in body_nums:
                if m.group(1) not in new_nums:
                    new_nums.append(m.group(1))
        if new_nums:
            _emit(warnings, "SPINE-CONCLUSION-NEW-NUM", f"Conclusion introduces decimal number(s) never reported in body: {', '.join(new_nums[:6])}")

    return {"errors": errors, "warnings": warnings, "checked_files": len(file_texts)}


def check_paper_dir(paper_dir: Path, *, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    texs = sorted(p for p in paper_dir.rglob("*.tex") if ".gate_cache" not in p.parts)
    pairs = [(p.relative_to(paper_dir).as_posix(), p.read_text(encoding="utf-8-sig", errors="replace")) for p in texs]
    return check_narrative_texts(pairs, cfg=cfg)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Deterministic manuscript narrative, concept & structural-spine checker.")
    ap.add_argument("paper_dir", type=Path, help="Manuscript directory")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    cfg_p = args.paper_dir / "paper_gate.json"
    cfg = json.loads(cfg_p.read_text(encoding="utf-8-sig")) if cfg_p.is_file() else {}
    res = check_paper_dir(args.paper_dir, cfg=cfg)
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(f"NARRATIVE_CHECKS {'PASS' if not res['errors'] else 'FAIL'}: files={res['checked_files']} errors={len(res['errors'])} warnings={len(res['warnings'])}")
        for e in res["errors"]:
            print(f"  - [ERROR] {e}")
        for w in res["warnings"]:
            print(f"  - [WARN]  {w}")
    return 1 if res["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
