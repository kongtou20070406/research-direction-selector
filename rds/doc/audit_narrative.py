"""Manuscript narrative spine, prose numeric hygiene, and table-exhibit parity checks (`rds.doc.audit_narrative`).

Zero LLM tokens. Loads calibrated AI-slop and terminology allowlists from `rds/doc/data/{prose_rules,terminology}.json`.
"""

from __future__ import annotations

import posixpath
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

import rds.doc.audit_prefix as audit_prefix
import rds.doc.tex_parse as tex_parse
import rds.kernel.workspace as kws

_PR = tex_parse.load_doc_data("prose_rules")
_TERM = tex_parse.load_doc_data("terminology")
_NP = _PR["narrative_prose"]
_NPP = _NP["patterns"]

CANONICAL_DOMAINS: dict[str, str] = {"TAB-RESIZEBOX-CRAM": "tex_table_resizebox"}
SURFACE_OWNERS: dict[str, str] = {"TAB-RESIZEBOX-CRAM": "layout_geometry:SHRINK_RESIZEBOX"}

_AMBIGUOUS_ACRONYMS: frozenset[str] = frozenset(_TERM["ambiguous_acronyms"])
_STD_HDR_ALLOW: frozenset[str] = frozenset(_TERM["std_hdr_allow"])
_NON_BENCH_ALLOW: frozenset[str] = frozenset(_TERM["non_bench_allow"])
_GENERIC_TABLE_DECS: frozenset[str] = frozenset(_NP["generic_table_decs"])

_TABLE_ENV_RE = re.compile(r"\\begin\{(?:tabular\*?|tabularx|tabulary|longtable)\}.*?\\end\{(?:tabular\*?|tabularx|tabulary|longtable)\}", re.S)
_APPENDIX_RE = re.compile(r"\\appendix\b|\\begin\{appendices\}")
_TABLE_FLOAT_RE = re.compile(r"\\begin\{table\*?\}(.*?)\\end\{table\*?\}", re.S)
_TABLE_SPAN_RE = re.compile(r"\\begin\{(table\*?|sidewaystable\*?|longtable)\}.*?\\end\{\1\}", re.S)

# ── Narrative & Parity Regexes ───────────────────────────────────────────────

_SECTION_RE = re.compile(r"\\section\*?(?:\[[^\]]*\])?\{((?:[^{}]|\{(?:[^{}]|\{[^{}]*\})*\})*)\}")
_CAPTION_START_RE = re.compile(r"\\caption(?:\[[^\]]*\])?\{")
_FLOAT_LABEL_RE = re.compile(r"\\label\{((?:fig|tab|table|figure):[^}]+)\}", re.I)
_REF_KEYS_RE = re.compile(r"\\(?:ref|eqref|autoref|cref|Cref|pageref|subref|vref|Vref|nameref|Nameref|cpageref|Cpageref)\*?\{([^}]+)\}")
_REF_RANGE_RE = re.compile(r"\\(?:crefrange|Crefrange|vrefrange|Vrefrange|cpagerefrange|Cpagerefrange)\*?\{([^}]+)\}\{([^}]+)\}")
_ABS_RE = re.compile(r"\\begin\{abstract\}(.*?)\\end\{abstract\}", re.S)
_DEC4_RE = re.compile(r"\b\d+\.\d{4,}\b")
_ABS_CI_RE = re.compile(r"\b(?:95\s*\\%|95%|CI)\s*(?:CI)?\s*[:=]?\s*\[\s*[-+]?\d+(?:\.\d+)?\s*,\s*[-+]?\d+(?:\.\d+)?\s*\]")
_ABS_PVAL_RE = re.compile(r"(?<![-\w\\])[pP]\s*(?:(?:<|\\le|\\leq|\\ll)\s*(?:0?\.\d+|\d+\s*\\times\s*10)|=\s*(?:0?\.0\d*|0?\.10*\b))")
_CONCLUSION_SEC_RE = re.compile(r"\\section\*?(?:\[[^\]]*\])?\{[^}]*(?:conclusion|concluding|discussion\s+and\s+conclusion|总结|结论)[^}]*\}", re.I)
_STAT_NUM_RE = re.compile(r"(?<![A-Za-z0-9_.])(\d+\.\d+)(?:(?:\s*\\%|\s*%|[x×])(?![A-Za-z0-9_.])|(?![A-Za-z0-9_.]))")
_LET_MATH_START_RE = re.compile(r"^\s*(?:Let|Suppose|Given|Consider)\s+\$[^$]{1,40}\$", re.I)
_UNIT_RANGE_RE = re.compile(r"\[\s*0(?:\.0+)?\s*,\s*1(?:\.0+)?\s*\]")
_NESTED_PAREN_RE = re.compile(_NPP["nested_paren"])
_PAREN_CLAUSE_RE = re.compile(_NPP["paren_clause"])
_TOC_FILLER_RE = re.compile(_NPP["toc_filler"], re.I)
_TOC_CONTRIB_LABEL_RE = re.compile(r"^\s*\\(?:textbf|emph|textit)\{\s*(?:method(?:ology)?|approach|framework|architecture|model|algorithm|experiments?|evaluation|results?|theory|theoretical\s+analysis|analysis|ablation|contributions?|方法|实验|理论|分析|框架)\.?\s*\}", re.I)
_CHECKLIST_NEG_RE = re.compile(_NPP["checklist_neg"], re.I)
_ZH_LITERAL_TERMS: tuple[tuple[str, str], ...] = (("神谕", "oracle"), ("教师强制", "teacher forcing"), ("切除实验", "消融实验"), ("学得表征", "表征"), ("学得权重", "训练得到的权重"))
_DEFENSIVE_CONTRIB_RE = re.compile(_NPP["defensive_contrib"], re.I)
_TOST_CLAIM_RE = re.compile(_NPP["tost_claim"], re.I)
_TOST_PVAL_RE = re.compile(_NPP["tost_pval"], re.I)
_TOST_EXEMPT_RE = re.compile(_NPP["tost_exempt"], re.I)
_UNIVERSAL_CLAIM_RE = re.compile(_NPP["universal_claim"], re.I)
_COINAGE_RE = re.compile(r"\b([A-Z][a-z]+(?:\s+[A-Z][a-z]+){1,2}\s+(?:Mechanism|Framework|Module|Architecture|Operator|Pipeline|Engine|Loss|Gate|Router))\b")
_ACRONYM_EXP_RE = re.compile(r"\b([A-Za-z][a-z]+(?:\s+[A-Za-z][a-z]+){1,4})\s*\(([A-Z]{2,4})\)")
_DISPLAY_EQ_RE = re.compile(r"\\begin\{(?:equation|align|gather|multline)\*?\}|\\\[|\$\$")
_PANEL_PAREN_RE = re.compile(r"\(\s*(?:[a-h]|left|right|top|bottom|middle|center|inset|[^()]{0,18}(?:\\(?:up|down)arrow|[↑↓])[^()]{0,6}|\$?\s*(?:\^\{?)?\\(?:ddagger|dagger)\}?\$?)\s*\)", re.I)
_CAP_PAREN_RE = re.compile(r"\([^()]{2,}\)|（[^（）]{2,}）")
_CAP_NUM_RE = re.compile(r"(?<![A-Za-z_])(?:\d+\.\d+|\d{2,})(?:\s*(?:%|\\\%|x|×|°))?(?![A-Za-z_])")
_CAP_JARGON_RE = re.compile(r"(?:\b(?:L4|A100|H100|V100|RTX\s*\d+|ns|FP32|BF16)\b|\+\d+\s*/\s*-\d+|\d+\.\d+\s*(?:->|→|\\to)\s*\d+\.\d+)")
_CAP_HARD_SHORTHAND_RE = re.compile(r"\b(?:A100|H100|V100|RTX\s*\d+)\b|\+\d+\s*/\s*-\d+|\d+\.\d+\s*(?:->|→|\\to)\s*\d+\.\d+")
_TAB_SYM = r"(?:\|[A-Z]{2,5}\||[A-Z][A-Z0-9]{1,5}(?:[-/][A-Za-z0-9]+)?|[A-Z][a-z]{1,8}/[A-Z][a-z]{1,8}|\$[^$\n]{1,24}\$)"
_TAB_DEF_ITEM = rf"(?:(?:{_TAB_SYM}|\bns\b)\s*(?::|=)\s*[^\s();,][^();,]{{0,54}}[^\s();,])"
_TAB_TAG_ITEM = rf"(?:{_TAB_SYM}|(?i:(?:higher|lower)\s+is\s+better)|\\(?:up|down)arrow|[↑↓])"
_TAB_DEF_PAREN_RE = re.compile(rf"\(\s*(?:{_TAB_DEF_ITEM}|{_TAB_TAG_ITEM})(?:\s*[;,]\s*(?:{_TAB_DEF_ITEM}|{_TAB_TAG_ITEM}))*\s*,?\s*\)")
_TAB_DEF_GLOSS_RE = re.compile(rf"({_TAB_SYM})\s*\(([^()]{{2,48}})\)")
_TAB_DEF_INLINE_RE = re.compile(rf"(?:(?<=^)|(?<=[.;,\s]))(?:{_TAB_SYM}|\bns\b)\s*(?::|=)\s*[^.;()\n]{{2,56}}(?=[.;,\n]|$)")
_PROSE_RANGE_RE = re.compile(r"(?<![A-Za-z0-9_.])(-?\d+(?:\.\d+)?)(?:\s*(?:%|\\\%|k|M|B))?\s*(?:--+|[\u2013\u2014])\s*(-?\d+(?:\.\d+)?)(?!(?:[A-Za-z0-9_]|\.\d))")
_AI_SLOP_EN_VOCAB_RE = re.compile(_NPP["ai_slop_en_vocab"], re.I)
_AI_SLOP_EN_CLICHE_RE = re.compile(_NPP["ai_slop_en_cliche"], re.I)
_AI_SLOP_OPENER_RE = re.compile(_NPP["ai_slop_opener"])
_AI_SLOP_ZH_HARD_RE = re.compile(_NPP["ai_slop_zh_hard"])
_AI_SLOP_ZH_SOFT_RE = re.compile(_NPP["ai_slop_zh_soft"])
_ING_TAIL_RE = re.compile(_NPP["ing_tail"], re.I)
_BLOG_REG_RE = re.compile(_NPP["blog_reg"], re.I)
_BENCH_TOK_RE = re.compile(r"\b(?:[A-Z][A-Za-z]*-\d+[A-Za-z0-9]*|[A-Z]{2,}\d+|[A-Z][a-z]+[A-Z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)?|[a-z]+[A-Z][A-Za-z0-9]*)\b")
_BENCH_LEX_RE = re.compile(r"(?:Bench|Suite|Eval|QA|Corpus|Text|Bank|Glue|Swag|Grande|Code|Math)(?:-\d+|\d+[A-Za-z]?)?$|^[A-Z][A-Za-z]+-\d+$|^(?:GSM8K|MMLU|CIFAR|MNIST|SVHN|COCO|SQuAD|GLUE|RACE|DROP|PIQA|BOOLQ|PG19|RULER|MBPP|AIME|GPQA|BBH|ImageNet|PushT|BlueROV2?)$", re.I)
_BENCH_CTX_RE = re.compile(r"\b(?:benchmarks?|datasets?|corpora|corpus|suites?|tasks?|splits?|evaluat(?:e|es|ed|ing|ion)\s+on|tested\s+on|results?\s+on)\b(?:(?!\b(?:using|with|via|under|for|where|which|against|over|than)\b)[^.,;\n]){0,45}|[A-Za-z][A-Za-z0-9-]+\s+(?:benchmark|dataset|corpus|suite|task|split|test\s+set|validation\s+set)s?\b", re.I)
_INLINE_MATH_RE = re.compile(r"(?<!\\)\$(?!\$)([^$\n]{1,180})(?<!\\)\$|(?<!\\)\\\(([^\n]{1,180}?)(?<!\\)\\\)")
_INLINE_EQ_OP_RE = re.compile(r"(?:=|\\sum|\\prod|\\int|\\frac|\\arg\\min|\\arg\\max|\\min_|\\max_)")
_THEORY_ENV_RE = re.compile(r"\\begin\{(equation|align|gather|multline|theorem|lemma|proposition|corollary|proof|definition)\*?\}.*?\\end\{\1\*?\}", re.S)
_CODE_ENV_RE = re.compile(r"\\begin\{(verbatim|lstlisting|minted|algorithm|algorithmic|tabular\*?|tabularx|longtable)\}.*?\\end\{\1\}", re.S)
_CODE_PKG_VER_RE = re.compile(r"\\texttt\{[^}]*==[^}]*\}|\b[a-z][a-z0-9_-]{2,}==\d+(?:\.\d+)+")
_CODE_TT_SNAKE_RE = re.compile(r"\\texttt\{[a-z][a-z0-9]*(?:_[a-z0-9]+)+\}")
_OURS_VARIANT_RE = re.compile(r"\b(?:Ours|Our\s+method)\s*(?:\([^)]{1,35}\)|[-+]\s*[A-Za-z0-9_/-]{2,24})", re.I)
_ABLATION_CUE_RE = re.compile(r"(?:ablation|消融|variations\s+on|component\s+(?:analysis|study)|mechanistic\s+control|design\s+choice|sensitivity|架构变体|控制实验)", re.I)
_COMP_CAP_RE = re.compile(r"\\caption(?:\[[^\]]*\])?\{[^}]*(?:comparison|compare|baseline|against|main\s+result|主结果|基线|对比)[^}]*\}", re.I | re.S)
_METHOD_COL_RE = re.compile(r"(?:\\textbf\{)?(?:Method|Model|Baseline|Approach|System|方法|模型|基线)\}?\s*&", re.I)
_FLOAT_ALL_RE = re.compile(r"\\begin\{(?:table|figure|algorithm|algorithmic|verbatim|lstlisting|minted)\*?\}.*?\\end\{(?:table|figure|algorithm|algorithmic|verbatim|lstlisting|minted)\*?\}", re.S)
_BRACKET_EQ_ALL_RE = re.compile(r"(?<!\\)\\\[[\s\S]*?(?<!\\)\\\]|\$\$[\s\S]*?\$\$")
_CITE_REF_ALL_RE = re.compile(r"\\(?:cite[a-z]*|ref|cref|Cref|autoref|eqref|pageref|label|url|href|input|include)\*?(?:\[[^\]]*\])*\{[^}]*\}")
_TEX_DIM_PROSE_RE = re.compile(r"(?<![A-Za-z0-9_.])[-+]?\d+(?:\.\d+)?(?:\s*(?:pt|bp|pc|em|ex|cm|mm|\\linewidth|\\textwidth|\\columnwidth)|in)\b", re.I)
_SCI_NOT_RE = re.compile(r"(?<![A-Za-z0-9_.])[-+]?\d+(?:\.\d+)?(?:\\[,;:!]|[\s~])*(?:\\times|\\cdot|×|\*)(?:\\[,;:!]|[\s~])*10\^\{?[-+]?\d+\}?|\b10\^\{?[-+]?\d+\}?|(?<![A-Za-z0-9_.])[-+]?\d+(?:\.\d+)?e[-+]?\d+\b", re.I)
_BENIGN_NUM_ID_RE = re.compile(r"(?:\b(?:19|20)\d{2}\b|\b(?:Table|Tab\.|Figure|Fig\.|Section|Sec\.|Appendix|App\.|Equation|Eq\.|Theorem|Thm\.|Proposition|Prop\.|Lemma|Algorithm|Alg\.|Stage|Phase|Bank|Seed|Tier|Track|Round|Step|Run|Part|Group|Layer|Block|Head)\s*[~.\-–—]?\s*\d+(?:\.\d+)*\b|\b[A-Za-z][A-Za-z0-9]*[-_]\d+[A-Za-z]?\b|\b(?:FP|BF|INT)\d+\b|\b[1234]D\b|\b\d+[MBLK]\b|\b(?:A100|A6000|H100|H200|V100|L4|T4|RTX\s*\d+|s\d+|Q\d+)\b|(?:^|[\s($])(?:[A-Za-z]|\\[a-zA-Z]+)_\{?[0-9a-zA-Z,]+\}?|\b[LTNDBK]\s*(?:=|\{=\}|\\le|\\ge|<|>)\s*\d+(?!\d|\.\d))", re.I)
_PROSE_DEC_RE = re.compile(r"(?<![A-Za-z0-9_.-])(-?\d+\.\d+)(?!(?:[A-Za-z0-9_]|\.\d))")
_PROSE_STAT_RE = re.compile(r"(?<![A-Za-z0-9_.])(?:[-+±]?\d+)(?:\.\d+)?(?:\s*(?:%|\\\%|pp|x|×|GB|MB|KB|ms|s|k|M|B|nats))?(?!(?:[A-Za-z0-9_]|\.\d))")
_TEX_REL_OP_RE = re.compile(r"\\(?:leq?|geq?|approx|sim|to|rightarrow|ll|gg|neq?)(?![A-Za-z])")
_TEX_PM_SEP_RE = re.compile(r"\\(?:pm|mp)(?![A-Za-z])|\\[,;:!]")
_THOUSANDS_RE = re.compile(r"(?<![A-Za-z0-9_.,])(\d{1,3}(?:,\d{3})+)(?=\.\d+|(?![A-Za-z0-9_,]))")
_VERBATIM_ENV_RE = re.compile(r"\\begin\{(verbatim|lstlisting|minted)\*?\}.*?\\end\{\1\*?\}", re.S)
_MACRO_LINE_RE = re.compile(r"^\s*\\(?:definecolor|usepackage|hypersetup|geometry|setlength|setcounter)\b[^\n]*$", re.M)
_APP_OR_INPUT_RE = re.compile(r"(\\appendix\b)|(\\begin\{(?:appendices|tabular\*?|tabularx|tabulary|longtable|table\*?|figure\*?|algorithm|algorithmic)\})|(\\end\{(?:appendices|tabular\*?|tabularx|tabulary|longtable|table\*?|figure\*?|algorithm|algorithmic)\})|\\(?:input|include)\s*\{([^}]+)\}")
_ABBR_DOT_RE = re.compile(r"\b(vs|Fig|Figs|Tab|Sec|Eq|App|Prop|Thm|Lem|Cor|Alg|Def|al|e\.g|i\.e)\.(?:\\?\s+)", re.I)
_APPENDIX_FILE_RE = re.compile(r"(?:^|/)(?:appendi(?:x|ces)|app[_-])", re.I)
_EXCLUDED_SCAN_DIRS = tex_parse.EXCLUDED_TEX_DIRS | frozenset({"reviews", "review_out", ".git", "build", "dist"})


# ── Shared Appendix & Normalization Helpers ──────────────────────────────────

def _clean_tex_no_envs(raw: str) -> str:
    return tex_parse.strip_tex_comments(tex_parse.strip_comment_and_verbatim_envs(raw, preserve_newlines=True))


def _norm_rel_tex(rel: str) -> str:
    s = posixpath.normpath(rel.replace("\\", "/").strip()).removeprefix("./")
    return s[:-4] if s.lower().endswith(".tex") else s


def _doc_body_no_macros(clean: str) -> str:
    s = _VERBATIM_ENV_RE.sub(" ", clean)
    if "\\begin{document}" in s:
        s = s.split("\\begin{document}", 1)[1].split("\\end{document}", 1)[0]
    return tex_parse.mask_macro_defs(_MACRO_LINE_RE.sub("", s))


def _collect_appendix_state(file_texts: list[tuple[str, str]]) -> tuple[dict[str, str], set[str], dict[str, int]]:
    raw_map = {_norm_rel_tex(rel): _clean_tex_no_envs(raw) for rel, raw in file_texts}
    body_map = {k: _doc_body_no_macros(v) for k, v in raw_map.items()}
    def _resolve(root_dir: str, owner: str, ref: str) -> str | None:
        rn, od = _norm_rel_tex(ref), posixpath.dirname(owner)
        for cand in ([_norm_rel_tex(f"{root_dir}/{rn}")] if root_dir else []) + [rn] + ([_norm_rel_tex(f"{od}/{rn}")] if od else []):
            if cand in raw_map:
                return cand
        cands = [k for k in raw_map if k.endswith("/" + rn)]
        return cands[0] if len(cands) == 1 else None
    heur_app = {k for k in raw_map if _APPENDIX_FILE_RE.search(k)}
    app_rels, main_seen, main_cuts, memo = set(heur_app), set(), {}, {}
    def _walk(node: str, root_dir: str, in_app: bool, scoped_app: bool, active: set[str]) -> bool:
        if (key := (node, in_app, scoped_app)) in memo:
            return memo[key]
        if node in active:
            return in_app
        active.add(node)
        cur_app, env_d = in_app, 0
        for m in _APP_OR_INPUT_RE.finditer(body_map.get(node, "")):
            if m.group(1):
                if not cur_app and not scoped_app:
                    main_cuts[node] = min(main_cuts.get(node, m.start()), m.start())
                cur_app = True
            elif m.group(2): env_d += 1
            elif m.group(3): env_d = max(0, env_d - 1)
            elif tgt := _resolve(root_dir, node, m.group(4)):
                eff_app = cur_app or scoped_app or (env_d > 0) or (node in heur_app)
                (app_rels if eff_app else main_seen).add(tgt)
                nxt_app = _walk(tgt, root_dir, cur_app, eff_app, active)
                if nxt_app and not cur_app and not scoped_app:
                    main_cuts[node] = min(main_cuts.get(node, m.end()), m.end())
                cur_app = nxt_app
        active.discard(node)
        memo[key] = cur_app
        return cur_app
    for r in ([k for k, v in raw_map.items() if "\\begin{document}" in v] or list(raw_map)):
        _walk(r, posixpath.dirname(r), False, r in heur_app, set())
    for k in list(app_rels):
        _walk(k, posixpath.dirname(k), False, True, set())
    return body_map, app_rels - main_seen, main_cuts


# ── Part 2: Prose Numeric Hygiene, Table Parity & Narrative Spine ────────────

def _strip_table_caption_defs(text: str) -> str:
    _safe = lambda m: m.group(0) if _CAP_HARD_SHORTHAND_RE.search(m.group(0)) else " "
    _sg = lambda m: m.group(0) if (_CAP_HARD_SHORTHAND_RE.search(m.group(2)) or len(_CAP_NUM_RE.findall(m.group(2))) >= 2) else m.group(1)
    return _TAB_DEF_INLINE_RE.sub(_safe, _TAB_DEF_GLOSS_RE.sub(_sg, _TAB_DEF_PAREN_RE.sub(_safe, text)))


def _extract_captions_with_table_flag(tex: str) -> list[tuple[int, str, bool, bool]]:
    tab_spans = [(m.start(), m.end()) for m in _TABLE_SPAN_RE.finditer(tex)]
    return [(s, b, u, any(a <= s < e for a, e in tab_spans) or bool(re.search(r"\\captionof\s*\{\s*table\s*\}", tex[max(0, s - 32) : s + 32]))) for s, _, b, u in tex_parse.extract_captions(tex)]


_extract_captions = _extract_captions_with_table_flag


def _norm_signed_nums(tex: str) -> str:
    s = _TEX_PM_SEP_RE.sub(" ", _TEX_REL_OP_RE.sub(" = ", tex))
    s = re.sub(r"(?<![A-Za-z0-9_.])\d+\s*\^\s*\{?\s*\d+\s*\}?", " 1 ", _SCI_NOT_RE.sub(" 1 ", s))
    s = _THOUSANDS_RE.sub(lambda m: m.group(1).replace(",", ""), s)
    return re.sub(r"\$\s*-\s*(?:\$\s*)?|−\s*|(?<=[($,;=<>:])\s*-\s+(?=\d)", "-", s)


def _check_prose_numeric_hygiene(rel: str, body_clean: str, table_decs: set[str], app_rels: set[str], main_cut: int | None, emit: Any) -> None:
    if _norm_rel_tex(rel) in app_rels:
        return
    raw_main = body_clean[:main_cut] if main_cut is not None else body_clean
    raw_main = re.split(r"\\appendix\b", re.sub(r"\\begin\{appendices\}.*?\\end\{appendices\}", " ", raw_main, flags=re.S), maxsplit=1)[0]
    body = _TEX_DIM_PROSE_RE.sub(" ", _CITE_REF_ALL_RE.sub(" ", _BRACKET_EQ_ALL_RE.sub(" ", _THEORY_ENV_RE.sub(" ", _TABLE_ENV_RE.sub(" ", _FLOAT_ALL_RE.sub(" ", raw_main))))))
    body = re.sub(r"\\(?:(?:sub)*section|paragraph)\*?(?:\[[^\]]*\])?\{(?:[^{}]|\{[^{}]*\})*\}", " ", body)
    for pos, cap_b, unclosed, _ in reversed(_extract_captions_with_table_flag(body)):
        if m_cap := _CAPTION_START_RE.match(body, pos):
            body = body[:pos] + " " + body[min(len(body), m_cap.end() + len(cap_b) + (0 if unclosed else 1)) :]
    plain = re.sub(r"[{}$~]", " ", re.sub(r"\\[a-zA-Z]+\*?(?:\[[^\]]*\])?", " ", re.sub(r"\\(?:textbf|textit|emph|texttt|mathrm|text|textsc)\{([^{}]*)\}", r"\1", _norm_signed_nums(body))))
    plain_n = _PROSE_RANGE_RE.sub(r"\1", _BENIGN_NUM_ID_RE.sub(" ", plain))
    prose_units = len(re.findall(r"[A-Za-z]{2,}", plain)) + len(re.findall(r"[\u4e00-\u9fff]", plain)) * 0.5
    if prose_units < 25:
        return
    num_d, par_d = len(_PROSE_STAT_RE.findall(plain_n)) * 100.0 / prose_units, len(re.findall(r"\([^()]{2,}\)|（[^（）]{2,}）", plain)) * 100.0 / prose_units
    sents = [s.replace("_DOT_", ".").strip() for s in re.split(r"(?<=[.!?])\s+|(?<=[。！？])\s*", _ABBR_DOT_RE.sub(r"\1_DOT_ ", plain_n)) if len(s.strip()) >= 25]
    stuffed = extreme = 0
    recited = []
    for s in sents:
        sn, sp = len(_PROSE_STAT_RE.findall(s)), len(re.findall(r"\([^()]{2,}\)|（[^（）]{2,}）", s))
        if sn >= 12: extreme = max(extreme, sn)
        if sn >= 10 or (sn >= 8 and sp >= 3): stuffed += 1
        if table_decs and len(hits := sorted({d for d in _PROSE_DEC_RE.findall(s) if d in table_decs})) >= 4: recited.append(hits)
    if recited:
        worst = max(recited, key=len)
        emit("NARR-TABLE-RECITATION", f"{rel}: {len(recited)} prose sentence(s) repeat >=4 verbatim table decimals (up to {len(worst)}: {', '.join(worst[:6])}); cite Main Table for primary results and move full grids to Appendix")
    reasons = [f"single sentence packs {extreme} numbers"] if extreme >= 12 else ([f"{stuffed} number-stuffed sentences"] if stuffed >= 2 else [])
    if prose_units >= 150 and ((num_d >= 16.0 and par_d >= 3.5) or num_d >= 19.0):
        reasons.append(f"{num_d:.1f} nums & {par_d:.1f} parens / 100 words")
    if reasons:
        emit("NARR-PROSE-NUM-STUFF", f"{rel}: prose numeric/parenthetical clutter ({'; '.join(reasons)}); keep Main Table for primary comparison and move secondary breakdowns to Appendix")


def _tok_initials(tok: str) -> str:
    parts = re.split(r"[-_]", tok)
    return "".join(c for c in parts[0] if c.isupper()) + (f"-{parts[1]}" if len(parts) > 1 and parts[1].isdigit() else "")


def _tok_in_blob(tok: str, blob: str) -> bool:
    if re.search(rf"(?<![a-z0-9]){re.escape(tok.lower())}(?![a-z0-9])", blob.lower()): return True
    if len(init := _tok_initials(tok)) >= 2 and re.search(rf"(?<![A-Za-z0-9]){re.escape(init)}(?![A-Za-z0-9])", blob): return True
    p0 = re.split(r"[-_]", tok)[0]
    return len(p0) >= 6 and bool(re.search(rf"(?<![A-Za-z0-9]){re.escape(p0[:5])}(?![A-Za-z0-9])", blob, re.I))


def _check_tables_and_parity(combined_clean: str, main_end: int, emit: Any) -> None:
    title_toks = {t.lower() for m in re.finditer(r"\\(?:title|icmltitle)\{([^}]*)\}", combined_clean) for t in re.findall(r"[A-Za-z0-9-]+", m.group(1))}
    rb_hits, slash_hits, undef_hits, parsed, cap_sents, tab_meta, first_col_toks = [], [], [], [], defaultdict(set), {}, set()
    for idx, tm in enumerate(_TABLE_SPAN_RE.finditer(combined_clean), 1):
        tab_raw, in_main = tm.group(0), tm.start() < main_end
        lbl = lm.group(1).strip() if (lm := re.search(r"\\label\{([^}]+)\}", tab_raw)) else f"table#{idx}"
        cap_raw = caps[0][1] if (caps := _extract_captions_with_table_flag(tab_raw)) else ""
        cap_plain = tex_parse.latex_to_text(tex_parse.strip_cites(cap_raw))
        tab_body = ""
        if m := re.search(r"\\begin\{(tabular\*?|tabularx|tabulary|longtable)\}", tab_raw):
            pos = tex_parse._skip_args(tab_raw, tex_parse._skip_options(tab_raw, m.end()), 2 if m.group(1) in ("tabular*", "tabularx", "tabulary") else 1)
            em = re.search(r"\\end\{" + re.escape(m.group(1)) + r"\}", tab_raw[pos:])
            tab_body = tab_raw[pos : pos + em.start()] if em else tab_raw[pos:]
        body_plain = tex_parse.latex_to_text(tex_parse.strip_cites(tab_body)) if tab_body else ""
        parsed.append((tm.start(), lbl, in_main, tab_raw, cap_raw, cap_plain, tab_body))
        if tab_body:
            tb_data = tab_body[m.end() :] if (m := re.search(r"\\midrule\b", tab_body)) else (tab_body[amp + m.end() :] if (amp := tab_body.find("&")) >= 0 and (m := re.search(r"\\hline\b", tab_body[amp:])) else "")
            for row in re.split(r"\\\\", tb_data):
                if "&" in row and not re.match(r"^\s*\\multicolumn\b", row.strip()):
                    first_col_toks.update(t.lower() for t in _BENCH_TOK_RE.findall(tex_parse.latex_to_text(row.split("&", 1)[0])))
        tab_meta[lbl] = (cap_plain, body_plain, set())
    ignore_bench = _NON_BENCH_ALLOW | title_toks | first_col_toks
    _bench_in = lambda s: list(dict.fromkeys(t for t in _BENCH_TOK_RE.findall(s) if t.lower() not in ignore_bench and (not re.fullmatch(r"[A-Za-z]+-\d+[a-z]*", t) or re.fullmatch(r"[A-Z][A-Za-z]+-\d+", t))))
    global_bench: dict[str, set[str]] = defaultdict(set)
    for lbl, (cp, bp, _) in list(tab_meta.items()):
        bt = set(_bench_in(bp)); tab_meta[lbl] = (cp, bp, bt)
        for t in bt: global_bench[t.lower()].add(lbl)
    slash_ex = r"\\\|[^|]+\\\|\s*/\s*\\\|[^|]+\\\||\b(?:ms|s|tok|MB|GB|samples|iter|px)/(?:img|s|step|token)\b|(?<![A-Za-z])[A-Za-z]/[A-Za-z](?![A-Za-z])"
    slash_cell = r"(?:\d+\.\d+|---|\d+\s*(?:%|\\\%|MB|GB|ms|s))\s*/\s*(?:[$+\-−\s]*\d+\.\d+|---|[$+\-−\s]*\d+\s*(?:%|\\\%|MB|GB|ms|s))"
    void_strip = r"\\(?:toprule|midrule|bottomrule|hline|cmidrule(?:\([^)]*\))?\{[^}]*\}|cline\{[^}]*\}|textbf|textit|emph)\{?|\}|\s+"
    for start_pos, lbl, in_main, tab_raw, cap_raw, cap_plain, tab_body in parsed:
        for s in re.split(r"(?<=[.!?])\s+", _ABBR_DOT_RE.sub(r"\1_DOT_ ", cap_plain)):
            if len(ns := re.sub(r"\s+", " ", s.replace("_DOT_", ".")).strip()) >= 40: cap_sents[ns].add(lbl)
        if not tab_body: continue
        if m := re.search(r"\\midrule\b", tab_body): tb_hdr, tb_data = tab_body[: m.start()], tab_body[m.end() :]
        elif (amp := tab_body.find("&")) >= 0 and (m := re.search(r"\\hline\b", tab_body[amp:])): tb_hdr, tb_data = tab_body[: amp + m.start()], tab_body[amp + m.end() :]
        else: tb_hdr, tb_data = tab_body, ""
        hdr_rows = [r for r in re.split(r"\\\\", tb_hdr) if "&" in r]
        data_rows = [r for r in re.split(r"\\\\", tb_data) if "&" in r and not re.match(r"^\s*\\multicolumn\b", r.strip())]
        ncols = max((r.count("&") + 1 for r in (data_rows or hdr_rows)[:6]), default=0)
        if (rb := re.search(r"\\resizebox\s*\{([^}]+)\}", tab_raw)) and "\\columnwidth" in rb.group(1) and ncols >= 6: rb_hits.append((lbl, ncols))
        sh = sum(1 for r in hdr_rows for c in r.split("&") if re.search(r"[A-Za-z0-9}\]]\s*/\s*[A-Za-z0-9\\$\[]", re.sub(slash_ex, "", c, flags=re.I)))
        sc = sum(1 for r in data_rows for c in r.split("&") if re.search(slash_cell, c))
        if sh >= 2 or sc >= 4: slash_hits.append(f"{lbl} ({sh} hdr/{sc} cells)")
        if in_main and (voids := sum(1 for r in data_rows for c in r.split("&") if re.fullmatch(r"(?:--|---|—|–|N/?A|\$[-−]\$|-)", re.sub(void_strip, "", c), re.I))) >= 4:
            emit("TAB-SPARSE-VOID", f"{lbl}: Main Table has {voids} missing (--/N/A) cells; relocate sparse splits to Appendix")
        hdr_clean = re.sub(r"\\(?:textbf|textit|emph|text|mathrm|mathit|textsc|multicolumn\{[^}]*\}\{[^}]*\})|[$~{}]|\\(?:up|down)arrow", " ", " ".join(hdr_rows + [r for r in re.split(r"\\\\", tb_data) if "\\multicolumn" in r and "\\textit" in r]))
        prec_prose = _TABLE_SPAN_RE.sub(" ", combined_clean[:start_pos]) + "\n" + cap_plain
        cap_inits = {_tok_initials(w).upper() for w in re.findall(r"\b[A-Za-z][A-Za-z0-9-]{3,}\b", cap_plain)}
        cand_u = list(dict.fromkeys(m.group(0).strip("|") for m in re.finditer(r"\|[A-Z]{2,5}\||\b[A-Z][a-z]{2,8}/[A-Z][a-z]{2,8}\b|\b[A-Z]{2,6}(?:-\d+)?\b", hdr_clean)))
        if undef := [t for t in cand_u if t.lower() not in _STD_HDR_ALLOW and t.lower() not in title_toks and t.upper() not in cap_inits and not _tok_in_blob(t, prec_prose)]:
            undef_hits.append(f"{lbl}: {', '.join(undef[:4])}")
        cp, bp, bt = tab_meta[lbl]
        if len(bt) >= 2:
            cap_txt = tex_parse.latex_to_text(tex_parse.strip_cites(re.sub(r"\([^()]*\\ref\{[^}]+\}[^()]*\)", " ", cap_raw)))
            if cap_b := [t for t in _bench_in(cap_txt) if not _tok_in_blob(t, bp) and not re.search(rf"\b{re.escape(t)}\s+(?:NLL|PPL|loss|tokens?|shards?|data(?:set)?|corpus|pretraining)\b", cap_txt, re.I)]:
                emit("PARITY-CAPTION-COL", f"{lbl}: caption names benchmark/task token(s) absent from table: {', '.join(cap_b[:5])}")
    if rb_hits: emit("TAB-RESIZEBOX-CRAM", f"{len(rb_hits)} Main Table(s) cram >=6 cols into \\columnwidth via \\resizebox [severe \\columnwidth >=6 cols: {', '.join(f'{l} ({n} cols)' for l, n in rb_hits[:4])}]; move extra cols to Appendix")
    if slash_hits: emit("TAB-SLASH-CRAM", f"{len(slash_hits)} Main Table(s) cram '/' multi-metrics ({', '.join(slash_hits[:5])}); split secondary metrics into Appendix")
    if undef_hits: emit("TAB-HEADER-UNDEFINED", f"undefined non-standard table header abbreviation(s) ({'; '.join(undef_hits[:5])})")
    for sent, lbls in sorted(cap_sents.items()):
        if len(lbls) >= 2: emit("TAB-CAPTION-BOILERPLATE", f"identical caption sentence repeated across {len(lbls)} tables ({', '.join(sorted(lbls)[:4])}): {sent[:75]}")
    ms_plain = tex_parse.latex_to_text(tex_parse.strip_cites(combined_clean))
    ms_tok_counts, ctx_bench = Counter(t.lower() for t in _BENCH_TOK_RE.findall(ms_plain)), {t.lower() for m in _BENCH_CTX_RE.finditer(ms_plain) for t in _bench_in(m.group(0))}
    for sent in re.split(r"(?<=[.!?])\s+", _ABBR_DOT_RE.sub(r"\1_DOT_ ", _TABLE_SPAN_RE.sub(" ", combined_clean))):
        trefs = list(dict.fromkeys(m.group(1).strip() for m in re.finditer(r"\b(?:Table|Tab\.?)\s*~?\\ref\{([^}]+)\}", sent, re.I)))
        if len(trefs) != 1 or trefs[0] not in tab_meta: continue
        tlbl = trefs[0]
        par_m = re.search(rf"\([^()]*\\ref\{{{re.escape(tlbl)}\}}[^()]*\)", sent)
        scope = par_m.group(0) if (par_m and re.sub(r"\([^()]*\)", "", sent).find(f"\\ref{{{tlbl}}}") < 0) else sent
        if not (bp := tab_meta[tlbl][1]): continue
        scope_plain = tex_parse.latex_to_text(tex_parse.strip_cites(scope.replace("_DOT_", ".")))
        s_bench, scope_cnt = _bench_in(scope_plain), Counter(t.lower() for t in _BENCH_TOK_RE.findall(scope_plain))
        has_in_tab = any(_tok_in_blob(t, bp) for t in s_bench)
        if missing := [t for t in s_bench if not _tok_in_blob(t, bp) and (t.lower() in global_bench or has_in_tab or (ms_tok_counts[t.lower()] > scope_cnt[t.lower()] and (t.lower() in ctx_bench or bool(_BENCH_LEX_RE.search(t)))))]:
            where = [f"{t} (in {next(iter(sorted(global_bench[t.lower()])))})" if t.lower() in global_bench else f"{t} (nowhere in tables)" for t in missing[:4]]
            emit("PARITY-PROSE-TABLE", f"prose citing Table~\\ref{{{tlbl}}} mentions benchmark(s) absent from that table: {', '.join(where)}")


def check_prose_table_parity(tex_text: str) -> dict[str, Any]:
    """Check prose-vs-table benchmark/caption parity and table hygiene on one `.tex` blob."""
    clean = _clean_tex_no_envs(tex_text or "")
    main_end = app_m.start() if (app_m := _APPENDIX_RE.search(clean)) else len(clean)
    findings: list[str] = []
    _check_tables_and_parity(clean, main_end, lambda c, m: findings.append(f"{c} {m}"))
    return {"ok": not findings, "finding_count": len(findings), "findings": findings}


_HEAVY_INLINE_OP_RE = re.compile(r"(?:=|\\le\b|\\leq\b|\\ge\b|\\geq\b|\\sum\b|\\int\b|\\prod\b|\\implies\b|\\iff\b|\\to\b|\\mapsto\b)")
_TRIVIAL_ABS_MATH_RE = re.compile(r"^\d+(?:\.\d+)?\s*(?:\\times\s*\d+|%|\\\%|\^\{\\circ\})?$")
_ABS_TWO_COL_RE = re.compile(
    r"\\documentclass\s*\[[^\]]*\btwocolumn\b[^\]]*\]"
    r"|\\usepackage(?:\[[^\]]*\])?\{[^}]*\b(?:icml\d*|cvpr|iccv|aaai\d*|acl|emnlp|naacl|kdd|siggraph|ieee\w*)\b[^}]*\}", re.I,
)
_ABS_ABBR_RE = re.compile(r"\b(et al|e\.g|i\.e|vs|Eq|Eqs|Fig|Figs|Tab|Sec|Thm|Prop|Lem|Def|App|cf)\.", re.I)


def scan_abstract_math_soup(abs_raw: str) -> str:
    """Return diagnostic reason when an Abstract packs display math or heavy inline formula soup."""
    if _DISPLAY_EQ_RE.search(abs_raw):
        return "display math inside Abstract"
    spans = [(m.group(1) if m.group(1) is not None else m.group(2)).strip() for m in _INLINE_MATH_RE.finditer(abs_raw)]
    non_triv = [s for s in spans if not _TRIVIAL_ABS_MATH_RE.fullmatch(s)]
    long_eqs = [s for s in non_triv if len(s) >= 24 and _HEAVY_INLINE_OP_RE.search(s)]
    return f"{len(non_triv)} inline math spans ({len(long_eqs)} inline equations >=24c)" if (len(non_triv) >= 5 or len(long_eqs) >= 2) else ""


def measure_abstract(raw_tex: str) -> dict[str, Any]:
    """Single-source Abstract gauge: hyphen-split words, sentence lengths, side-clause stuffing & arXiv 1,920-char budget."""
    clean = tex_parse.strip_tex_comments(raw_tex or "")
    if not (m_abs := _ABS_RE.search(clean)):
        return {"present": False, "words": 0, "band": "none", "gauge": "no \\begin{abstract} found"}
    abs_inner = tex_parse.strip_cites(m_abs.group(1)).strip()
    paras = [p.strip() for p in re.split(r"(?:\r?\n\s*){2,}|\\par\b", abs_inner) if tex_parse.latex_to_text(p).strip()]
    n_paras = max(1, len(paras))
    em_dashes = len(re.findall(r"(?<!-)-{3}(?!-)|—|\u2014", abs_inner))
    plain_s = re.sub(r"\\(?:textbf|textit|emph|textsc|texttt)\*?(?:\[[^\]]*\])?\{", " {", abs_inner)
    abs_plain = " ".join(tex_parse.latex_to_text(re.sub(r"\\\\", " ", plain_s)).split())
    dash_split = re.sub(r"--+|—|\u2014", " ", abs_plain)
    side_ins = len(re.findall(r"\([^()]{20,}\)", abs_plain)) + (em_dashes + 1) // 2
    words = len(re.findall(r"[A-Za-z0-9][A-Za-z0-9_'-]*", dash_split))
    lex_w = len(re.findall(r"[A-Za-z0-9]+(?:'[A-Za-z]+)?", abs_plain))
    zh_c, arxiv_c = len(re.findall(r"[\u4e00-\u9fff]", abs_plain)), len(abs_plain)
    sents = [s.replace("_DOT_", ".").strip() for s in re.split(r"(?<=[.!?。！？])\s+", _ABS_ABBR_RE.sub(lambda m: m.group(1) + "_DOT_", dash_split)) if s.strip()]
    max_sw = max((len(re.findall(r"[A-Za-z0-9][A-Za-z0-9_'-]*", s)) for s in sents), default=0)
    two_col = bool(_ABS_TWO_COL_RE.search(clean))
    overlong = bool(words > 250 or zh_c > 380 or arxiv_c > 1_920 or n_paras > 1 or (lex_w > 268 and arxiv_c > 1_750) or (two_col and words > 235))
    stuffed = bool(max_sw >= 52 or (words >= 185 and side_ins >= 4))
    band = "overlong" if overlong else ("warn" if (words > 200 or stuffed or arxiv_c > 1_700) else "crisp")
    tag = "OVERLONG — relocate sub-extensions to §1/Body" if band == "overlong" else ("TRIM -> 130-190w target" if band == "warn" else "OK: 130-190w target")
    p_note = f" | {n_paras} paras" if n_paras > 1 else ""
    return {
        "present": True, "words": words, "lexical_words": lex_w, "zh_chars": zh_c, "arxiv_chars": arxiv_c,
        "paragraphs": n_paras, "sentences": len(sents), "max_sent_words": max_sw, "side_insertions": side_ins,
        "is_two_col": two_col, "band": band,
        "gauge": f"{words}w | {len(sents)} sents (max {max_sw}w){p_note} | {arxiv_c}/1920 arXiv chars [{tag}]",
    }


def scan_abstract_length(raw_tex: str) -> list[tuple[str, str]]:
    """Emit calibrated Abstract length, paragraph, arXiv 1,920-char & clause-stuffing diagnostics."""
    g = measure_abstract(raw_tex)
    if not g.get("present"):
        return []
    out: list[tuple[str, str]] = []
    w, lw, zh, ac, np_, msw, si = g["words"], g["lexical_words"], g["zh_chars"], g["arxiv_chars"], g["paragraphs"], g["max_sent_words"], g["side_insertions"]
    if ac > 1_920:
        out.append(("NARR-ABS-ARXIV-CHAR-CAP", f"abstract: Abstract is {ac} plain-text chars (>1,920 arXiv submission cap, {w}w); relocate side extensions to <=185w"))
    if np_ > 1:
        out.append(("NARR-ABS-MULTIPARA", f"abstract: Abstract spans {np_} paragraphs; top venues require a single 4-6 sentence paragraph"))
    if w > 250 or zh > 380 or (lw > 268 and ac > 1_750):
        out.append(("NARR-ABSTRACT-OVERLONG", f"abstract: Abstract is {w}w/{zh}zh ({ac} chars; >250w/380zh ceiling); compress toward 140-190 words by moving sub-extensions to §1/Body"))
    elif g["is_two_col"] and w > 200:
        out.append(("NARR-ABS-2COL-LONG", f"abstract: 2-column Abstract is {w}w (>200w target); trim bookkeeping/secondary numbers to <=200w while keeping 4-beat zero-math flow"))
    if msw >= 52 or (w >= 185 and si >= 4):
        out.append(("NARR-ABS-STUFFING", f"abstract: Abstract packs a {msw}w sentence / {si} parenthetical-or-dash side clauses; keep 4-6 crisp sentences (max <=42w) without `(including ...)` lists"))
    return out


def check_narrative_texts(file_texts: list[tuple[str, str]], *, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """Run deterministic narrative, concept-hygiene, overclaim & structural-spine checks."""
    conf = cfg or {}
    if conf.get("disable_narrative_checks") is True:
        return {"errors": [], "warnings": [], "checked_files": len(file_texts)}
    raw_dis = conf.get("disable_narrative_checks")
    disabled = {str(x).strip().lower() for x in raw_dis if isinstance(x, str) and str(x).strip()} if isinstance(raw_dis, list) else set()
    active_toolkits = kws.resolve_manuscript_toolkits(file_texts, cfg=conf)
    force_on = {str(x).strip().lower() for x in (conf.get("narrative_checks_enable") or []) if isinstance(x, str) and str(x).strip()}
    disabled |= {c for c in kws.paper_gate_exempt_checks(active_toolkits) if c not in force_on}
    allow = {str(x).strip().lower() for x in (conf.get("narrative_checks_allow") or []) if isinstance(x, str) and str(x).strip()}
    errors, warnings = [], []
    def _emit(bucket: list[str], code: str, msg: str) -> None:
        if not any(x and code.lower().startswith(x) for x in allow | disabled):
            bucket.append(f"{code} {msg}")

    clean_files = [(rel, _clean_tex_no_envs(t)) for rel, t in file_texts]
    combined_clean = "\n\n".join(c for _, c in clean_files)
    table_decs = {d for m in _TABLE_ENV_RE.finditer(combined_clean) for d in _PROSE_DEC_RE.findall(_norm_signed_nums(m.group(0))) if d.lstrip("-") not in _GENERIC_TABLE_DECS}
    body_map, app_rels, main_cuts = _collect_appendix_state(file_texts)
    raw_by_norm = {_norm_rel_tex(r): c for r, c in clean_files}
    main_body = "\n\n".join((_APPENDIX_RE.split(c, 1)[0] if _APPENDIX_RE.search(c) else c) for r, c in clean_files if _norm_rel_tex(r) not in app_rels)
    app_chunks = [c for r, c in clean_files if _norm_rel_tex(r) in app_rels] + [_APPENDIX_RE.split(c, 1)[1] for r, c in clean_files if _norm_rel_tex(r) not in app_rels and _APPENDIX_RE.search(c)]
    ordered_clean = main_body + ("\n\n\\appendix\n\n" + "\n\n".join(app_chunks) if app_chunks else "")
    deprecated_terms = [(str(b), str(canon)) for canon, bads in (conf.get("terms") or {}).items() if isinstance(conf.get("terms"), dict) for b in ([bads] if isinstance(bads, str) else list(bads or [])) if b and b != canon]

    for rel, clean in clean_files:
        rk, app_m = _norm_rel_tex(rel), _APPENDIX_RE.search(clean)
        app_pos = 0 if rk in app_rels else (app_m.start() if app_m else len(clean))
        for pos, body, unclosed, is_table in _extract_captions_with_table_flag(clean):
            ln = clean.count("\n", 0, pos) + 1
            if unclosed or len(body) > 1200 or re.search(r"\\section\b|\\end\{(?:figure|table)\*?\}", body):
                _emit(errors, "LEAK-RUNAWAY-CAPTION", f"{rel}:{ln}: caption unclosed, >1200 chars, or swallows section/float end")
            else:
                cap_no_panel = _PANEL_PAREN_RE.sub(" ", tex_parse.latex_to_text(tex_parse.strip_cites(body)))
                cap_eval = _strip_table_caption_defs(cap_no_panel) if is_table else cap_no_panel
                en_w, han_c, p_cnt, n_cnt = len(re.findall(r"[A-Za-z0-9][A-Za-z0-9_'-]*", cap_eval)), len(re.findall(r"[\u4e00-\u9fff]", cap_eval)), len(_CAP_PAREN_RE.findall(cap_eval)), len(_CAP_NUM_RE.findall(cap_eval))
                jargon = [] if (pos >= app_pos or "systems" in active_toolkits) else _CAP_JARGON_RE.findall(_strip_table_caption_defs(_PANEL_PAREN_RE.sub(" ", body)) if is_table else body)
                if en_w > 135 or han_c > 240 or p_cnt >= 6 or (not is_table and n_cnt >= 10 and en_w > 35) or (en_w > 85 and (p_cnt >= 4 or (not is_table and n_cnt >= 6))):
                    _emit(errors, "CAPTION-UNREADABLE-SOUP", f"{rel}:{ln}: unreadable caption ({en_w}w/{han_c}zh, {p_cnt} parens, {n_cnt} nums; trim to <=120w)")
                elif en_w > 120 or han_c > 220 or p_cnt >= 4 or (not is_table and n_cnt >= 6) or jargon:
                    _emit(warnings, "CAPTION-DENSE", f"{rel}:{ln}: dense caption ({en_w}w/{han_c}zh, {p_cnt} parens, {n_cnt} nums)")
            for bad, canon in deprecated_terms:
                if re.search(rf"(?<![A-Za-z0-9_-]){re.escape(bad)}(?![A-Za-z0-9_-])", body):
                    _emit(errors, "CONCEPT-FIG-TEXT-DRIFT", f"{rel}:{ln}: caption uses stale term {bad!r} instead of {canon!r}")

    main_refs: dict[str, int] = {}
    for m in _REF_KEYS_RE.finditer(main_body):
        for k in (x.strip() for x in m.group(1).split(",")):
            if k: main_refs.setdefault(k, m.start())
    for m in _REF_RANGE_RE.finditer(main_body):
        for k in (x.strip() for g in (m.group(1), m.group(2)) for x in g.split(",")):
            if k: main_refs.setdefault(k, m.start())
    sec_offsets = [m.start() for m in _SECTION_RE.finditer(main_body)]
    for m in _FLOAT_LABEL_RE.finditer(main_body):
        lbl = m.group(1).strip()
        if lbl not in main_refs: _emit(errors, "SPINE-FLOAT-UNREFERENCED", f"main-body float \\label{{{lbl}}} is never referenced in main text")
        elif main_refs[lbl] > m.start() and (sum(1 for s in sec_offsets if s <= main_refs[lbl]) - sum(1 for s in sec_offsets if s <= m.start())) >= 2:
            _emit(warnings, "SPINE-FLOAT-LATE-REF", f"float \\label{{{lbl}}} appears >=2 sections before its first \\ref")

    acro_senses: dict[str, set[str]] = defaultdict(set)
    plain_all = tex_parse.latex_to_text(combined_clean)
    for m in _ACRONYM_EXP_RE.finditer(plain_all):
        if (acr := m.group(2)) in _AMBIGUOUS_ACRONYMS:
            words = " ".join(m.group(1).lower().split()).split()
            acro_senses[acr].add(" ".join(words[-len(acr) :]) if len(words) >= len(acr) else " ".join(words))
    for acr, senses in sorted(acro_senses.items()):
        if len(senses) > 1: _emit(errors, f"CONCEPT-SENSE-CLASH-{acr}", f"acronym {acr} expanded to conflicting senses: {', '.join(sorted(senses))}")
    if len(coinages := {m.group(1).strip() for m in _COINAGE_RE.finditer(plain_all)}) > 4:
        _emit(warnings, "CONCEPT-TITLECASE-COINAGE", f"{len(coinages)} coined framework names (>4): {', '.join(sorted(coinages)[:6])}")

    for rel, clean in clean_files:
        rk = _norm_rel_tex(rel)
        prose_tex = tex_parse.mask_inline_math(re.sub(r"(?<!\\)\\\[[\s\S]*?(?<!\\)\\\]", " ", re.sub(r"\\begin\{(equation|align|gather|multline)\*?\}.*?\\end\{\1\*?\}", " ", _TABLE_ENV_RE.sub(" ", clean), flags=re.S)), " MATH ")
        prose_plain = tex_parse.latex_to_text(re.sub(r"\\(?:ref|cref|Cref|autoref|eqref)\*?\{[^}]+\}\s*\([a-zA-Z0-9]+\)", "REF", prose_tex))
        _check_prose_numeric_hygiene(rel, body_map.get(rk, ""), table_decs, app_rels, main_cuts.get(rk), lambda c, m: _emit(warnings, c, m))
        for s in (x.strip() for x in re.split(r"(?<=[.!?。！？])\s+", prose_plain) if len(x.strip()) >= 12):
            if len(_DEC4_RE.findall(s)) >= 3: _emit(warnings, "NARR-4DEC-WALL", f"{rel}: >=3 4-decimal numbers in one sentence: {s[:95]}")
            if _TOST_PVAL_RE.search(s) and _TOST_CLAIM_RE.search(s) and not _TOST_EXEMPT_RE.search(s): _emit(errors, "OVERCLAIM-TOST-FALLACY", f"{rel}: equivalence claimed from p>0.05 without TOST: {s[:100]}")
            if _UNIVERSAL_CLAIM_RE.search(s): _emit(warnings, "OVERCLAIM-UNIVERSAL", f"{rel}: absolute/causal overclaim: {s[:100]}")
            if s.endswith(("?", "？")) and len(_CHECKLIST_NEG_RE.findall(s)) >= 3: _emit(warnings, "NARR-CHECKLIST-QUESTION", f"{rel}: checklist question packs >=3 negative constraints: {s[:100]}")
        if _NESTED_PAREN_RE.search(prose_plain): _emit(warnings, "NARR-NESTED-BRACKETS", f"{rel}: nested parentheses in prose")
        if _PAREN_CLAUSE_RE.search(prose_plain): _emit(warnings, "NARR-PAREN-BOMB", f"{rel}: parenthetical clause >140 chars")
        if _TOC_FILLER_RE.search(prose_plain): _emit(warnings, "STORY-TOC-CONTRIB-HEADER", f"{rel}: generic paper-organization roadmap filler")
        for bad_zh, prefer in _ZH_LITERAL_TERMS:
            if bad_zh in prose_plain: _emit(warnings, "NARR-ZH-LITERAL-TERM", f"{rel}: avoid literal translation '{bad_zh}'; use '{prefer}'")
        if ai_v := list(dict.fromkeys(m.group(0).lower() for m in _AI_SLOP_EN_VOCAB_RE.finditer(prose_plain))): _emit(warnings, "NARR-AI-SLOP-VOCAB", f"{rel}: LLM excess-vocabulary tell(s) ({len(ai_v)}): {', '.join(ai_v[:6])}")
        ai_zh_h, ai_zh_s = list(dict.fromkeys(m.group(0) for m in _AI_SLOP_ZH_HARD_RE.finditer(prose_plain))), list(dict.fromkeys(m.group(0) for m in _AI_SLOP_ZH_SOFT_RE.finditer(prose_plain)))
        if ai_zh_h or len(ai_zh_s) >= 2: _emit(warnings, "NARR-AI-SLOP-ZH", f"{rel}: Chinese AI-slop phrasing: {', '.join((ai_zh_h + ai_zh_s)[:6])}")
        if rk not in app_rels:
            raw_im = body_map.get(rk, clean)[: main_cuts[rk]] if rk in main_cuts else body_map.get(rk, clean)
            raw_im = _APPENDIX_RE.split(re.sub(r"\\begin\{appendices\}.*?\\end\{appendices\}", " ", raw_im, flags=re.S), maxsplit=1)[0]
            math_prose = re.sub(r"^\s*\\(?:(?:sub)*section\*?|paragraph\*?|label)\b[^\n]*$", "", re.sub(r"(?<!\\)\\\[[\s\S]*?(?<!\\)\\\]|\\caption(?:\[[^\]]*\])?\{[^{}]*\}", " ", _THEORY_ENV_RE.sub(" ", _TABLE_ENV_RE.sub(" ", raw_im))), flags=re.M)
            h6 = leq = mwp = 0
            for para in re.split(r"\n\s*\n", math_prose):
                if len(p := para.strip()) < 160 or p.startswith("\\begin{"): continue
                sents = [s.strip() for s in re.split(r"(?<=[.!?。！？])\s+", p) if len(s) >= 24]
                h3 = 0
                for s in sents:
                    ms = [m.group(1) if m.group(1) is not None else m.group(2) for m in _INLINE_MATH_RE.finditer(s)]
                    h6 += int(len(ms) >= 6); leq += int(any(len(m) >= 48 and _INLINE_EQ_OP_RE.search(m) for m in ms)); h3 += int(len(ms) >= 3)
                mwp += int(len(sents) >= 3 and h3 >= 3 and (h3 / len(sents)) >= 0.65)
            if im_r := [r for c, r in ((h6 >= 2, f"{h6} sents >=6 $ spans"), (leq >= 4, f"{leq} long inline eqs"), (mwp >= 1, f"{mwp} math-wall para(s)")) if c]:
                _emit(warnings, "NARR-INLINE-MATH-SOUP", f"{rel}: pseudo-math inline formula clutter ({', '.join(im_r)})")
        prose_nc = _CODE_ENV_RE.sub(" ", clean)
        pkg_h, sn_h = list(dict.fromkeys(_CODE_PKG_VER_RE.findall(prose_nc))), list(dict.fromkeys(_CODE_TT_SNAKE_RE.findall(prose_nc)))
        if pkg_h or len(sn_h) >= 2: _emit(warnings, "NARR-CODE-TOKEN-IN-PROSE", f"{rel}: raw code/version tokens in prose ({', '.join((pkg_h + sn_h)[:5])})")
        anchor_rx = r"\b(?:Section|Sec\.|Table|Figure|Fig\.|Theorem|Proposition|Lemma|Corollary|Equation|Eq\.|Algorithm|Appendix)\s*[~.\d]|\d+(?:\.\d+)?\s*(?:%|\\\%|x|×)"
        for cm in re.finditer(r"(?:contributions?|summariz\w+\s+as\s+follows)[^\\]*\\begin\{(?:itemize|enumerate)\}(.*?)\\end\{(?:itemize|enumerate)\}", clean, re.S | re.I):
            for item in re.split(r"\\item\b", cm.group(1))[1:]:
                if not (it_p := tex_parse.latex_to_text(item).strip()): continue
                if _TOC_CONTRIB_LABEL_RE.search(item.lstrip()): _emit(warnings, "STORY-TOC-CONTRIB-LABEL", f"{rel}: contribution bullet opens with section label: {it_p[:85]}")
                if _DEFENSIVE_CONTRIB_RE.search(it_p) and "a simple fix" not in it_p.lower(): _emit(warnings, "STORY-DEFENSIVE-CONTRIB", f"{rel}: defensive contribution bullet: {it_p[:85]}")
                if not (_REF_KEYS_RE.search(item) or _REF_RANGE_RE.search(item) or tex_parse.has_cite(item) or re.search(anchor_rx, item, re.I)) and len(it_p) >= 35:
                    _emit(warnings, "SPINE-CONTRIB-NO-EVIDENCE", f"{rel}: contribution bullet lacks anchor: {it_p[:85]}")
        for sm in _SECTION_RE.finditer(clean):
            if re.search(r"\b(?:method|approach|framework|model|formulation)\b|方法", title := sm.group(1).strip(), re.I):
                after = clean[sm.end() : sm.end() + 450]
                if _LET_MATH_START_RE.search(after.lstrip()): _emit(warnings, "SPINE-MATH-FIRST", f"{rel}: section '{title}' opens with 'Let $...$'")
                elif (eq_m := _DISPLAY_EQ_RE.search(after)) and len(tex_parse.latex_to_text(after[: eq_m.start()]).split()) < 15:
                    _emit(warnings, "SPINE-MATH-FIRST", f"{rel}: section '{title}' opens with display math before motivation")

    if abs_m := _ABS_RE.search(combined_clean):
        abs_inner = re.sub(r"\\(?:input|include)\s*\{([^}]+)\}", lambda m: raw_by_norm.get(_norm_rel_tex(m.group(1)), m.group(0)), abs_m.group(1))
        abs_raw = tex_parse.strip_cites(abs_inner)
        if _ABS_CI_RE.search(_UNIT_RANGE_RE.sub("[RANGE]", abs_raw)): _emit(warnings, "NARR-ABS-CI", "abstract: raw CI interval in Abstract")
        if _ABS_PVAL_RE.search(abs_raw): _emit(warnings, "NARR-ABS-PVAL", "abstract: raw p-value in Abstract")
        if _DEC4_RE.search(abs_raw): _emit(warnings, "NARR-ABS-4DEC", "abstract: 4-decimal numeral in Abstract")
        if abs_soup := scan_abstract_math_soup(abs_raw): _emit(warnings, "NARR-ABS-MATH-SOUP", f"abstract: formula clutter ({abs_soup})")
        for ac, am in scan_abstract_length(combined_clean[: abs_m.start()] + f"\\begin{{abstract}}{abs_raw}\\end{{abstract}}" + combined_clean[abs_m.end() :]):
            _emit(warnings, ac, am)
    audit_prefix.check_front_door_readability(main_body, lambda c, m: _emit(warnings, c, m), latex_to_text_fn=tex_parse.latex_to_text)

    comb_prose = tex_parse.mask_inline_math(re.sub(r"(?<!\\)\\\[[\s\S]*?(?<!\\)\\\]", " ", re.sub(r"\\begin\{(equation|align|gather|multline)\*?\}.*?\\end\{\1\*?\}", " ", _TABLE_ENV_RE.sub(" ", combined_clean), flags=re.S)), " MATH ")
    comb_plain = tex_parse.latex_to_text(re.sub(r"\\(?:ref|cref|Cref|autoref|eqref)\*?\{[^}]+\}\s*\([a-zA-Z0-9]+\)", "REF", comb_prose))
    en_w_all = max(1, len(re.findall(r"[A-Za-z]+", comb_plain)))
    cliche_n, opener_n = len(_AI_SLOP_EN_CLICHE_RE.findall(comb_plain)), len(_AI_SLOP_OPENER_RE.findall(comb_plain))
    emdash_n = len(re.findall(r"(?<!-)-{3}(?!-)|—", re.sub(r"(?<=\d)\s*(?:%|\\\%|k|M|B)?\s*(?:--+|[\u2013\u2014])\s*(?=\d)", " ", _VERBATIM_ENV_RE.sub(" ", _CITE_REF_ALL_RE.sub(" ", comb_prose)))))
    if rhy := [x for c, x in ((cliche_n >= (2 if en_w_all < 1500 else 3), f"{cliche_n} AI cliches"), (opener_n >= 4 and opener_n * 1000.0 / en_w_all >= 2.5, f"{opener_n} formulaic openers"), (emdash_n >= 5 and emdash_n * 1000.0 / en_w_all >= 3.0, f"{emdash_n} em-dashes")) if c]:
        _emit(warnings, "NARR-AI-SLOP-RHYTHM", f"manuscript: AI-like prose rhythm ({', '.join(rhy)})")
    if len(ing_h := _ING_TAIL_RE.findall(comb_plain)) >= 2: _emit(warnings, "NARR-ING-TAIL", f"manuscript: {len(ing_h)} trailing participial clauses")
    if blog_h := list(dict.fromkeys(m.group(0) for m in _BLOG_REG_RE.finditer(comb_plain))): _emit(warnings, "NARR-BLOG-REGISTER", f"manuscript: blog/lecture phrasing ({', '.join(blog_h[:4])})")
    if lim_m := re.search(r"\\section\*?(?:\[[^\]]*\])?\{[^}]*limitations[^}]*\}", combined_clean, re.I):
        lim_t = re.split(r"\\section\*?\b|\\appendix\b|\\bibliography\b|\\end\{document\}", combined_clean[lim_m.end() :], maxsplit=1)[0]
        if len(re.findall(r"[A-Za-z0-9][A-Za-z0-9_'-]*", tex_parse.latex_to_text(tex_parse.strip_cites(lim_t)))) > 300 and len(re.findall(r"\\paragraph\*?(?:\[[^\]]*\])?\{|\\noindent\s*\\textbf\{", lim_t)) >= 3:
            _emit(warnings, "NARR-LIMIT-KNIFE", "Limitations: >300w with >=3 bold subheadings")
    if rw_m := re.search(r"\\section\*?(?:\[[^\]]*\])?\{[^}]*related\s+work[^}]*\}", combined_clean, re.I):
        rw_t = re.split(r"\\section\*?\b|\\appendix\b|\\bibliography\b|\\end\{document\}", combined_clean[rw_m.end() :], maxsplit=1)[0]
        if bad_rw := [len(set(tex_parse.cite_keys(s))) for s in re.split(r"(?<=[.!?])\s+", _ABBR_DOT_RE.sub(r"\1_DOT_ ", rw_t)) if len(set(tex_parse.cite_keys(s))) >= 6]:
            _emit(warnings, "NARR-CITE-LAUNDRY", f"Related Work: {len(bad_rw)} sentence(s) pack >=6 distinct citations (max {max(bad_rw)})")
    if concl_m := _CONCLUSION_SEC_RE.search(main_body):
        after_c = main_body[concl_m.end() :]
        concl_b = after_c[: nxt.start()] if (nxt := _SECTION_RE.search(after_c)) else after_c
        body_nums = {round(float(m.group(1)), 2) for m in _STAT_NUM_RE.finditer(main_body[: concl_m.start()])}
        if new_n := list(dict.fromkeys(m.group(1) for m in _STAT_NUM_RE.finditer(concl_b) if (v := round(float(m.group(1)), 2)) not in body_nums and round(v * 100, 2) not in body_nums and round(v / 100, 2) not in body_nums)):
            _emit(warnings, "SPINE-CONCLUSION-NEW-NUM", f"Conclusion introduces new decimals: {', '.join(new_n[:6])}")
    if main_tables := _TABLE_FLOAT_RE.findall(main_body):
        ours_v: set[str] = set()
        for idx_t, tab in enumerate((t for t in main_tables if not _ABLATION_CUE_RE.search(t)), 1):
            ours_v.update(" ".join(m.group(0).lower().split()) for m in _OURS_VARIANT_RE.finditer(tex_parse.latex_to_text(tab)))
            if _COMP_CAP_RE.search(tab) and _METHOD_COL_RE.search(tab) and not tex_parse.has_cite(tab) and len([r for r in re.split(r"\\\\", tab) if "&" in r and not re.search(r"\\multicolumn", r)]) >= 5:
                _emit(warnings, "TAB-UNCITED-BASELINES", f"main comparison table #{idx_t} lists >=5 rows with zero \\cite{{}}")
        if len(ours_v) >= 4: _emit(warnings, "TAB-OURS-FRAGMENTATION", f"{len(ours_v)} distinct 'Ours' method variants across main tables")
        if len(main_tables) >= 3 and not _ABLATION_CUE_RE.search(main_body): _emit(warnings, "TAB-NO-DEDICATED-ABLATION", f"{len(main_tables)} main tables but no dedicated Ablation/Control table")
    _check_tables_and_parity(ordered_clean, len(main_body), lambda c, m: _emit(warnings, c, m))
    w_codes, up_sugs = {w.split(" ", 1)[0] for w in warnings}, []
    if conf.get("deadline_freeze") is not True:
        if "TAB-OURS-FRAGMENTATION" in w_codes:
            up_sugs.append({"kind": "simplify_method", "trigger": "TAB-OURS-FRAGMENTATION", "suggestion": "Run `rds review --mode method-audit` to unify ad-hoc variants.", "why": "Fragmented method rows hurt both method and story."})
        if t2 := (w_codes & {"CONCEPT-TITLECASE-COINAGE"}):
            up_sugs.append({"kind": "align_canonical_terms", "trigger": ",".join(sorted(t2)), "suggestion": "Replace coined metaphors/class codes with canonical textbook terms.", "why": "Canonical terminology removes reviewer friction."})
    return {"errors": errors, "warnings": warnings, "checked_files": len(file_texts), "toolkits": list(active_toolkits), "exposition_ml": {}, "upstream_suggestions": up_sugs}


def check_paper_dir(paper_dir: Path, *, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    texs = sorted(p for p in paper_dir.rglob("*.tex") if not (_EXCLUDED_SCAN_DIRS & set(p.relative_to(paper_dir).parts)))
    cfg_main = str((cfg or {}).get("main_tex") or (cfg or {}).get("main") or "").strip()
    _is_tikz = lambda raw: "\\begin{tikzpicture}" in raw and not _SECTION_RE.search(raw) and "\\begin{abstract}" not in raw
    root_texs = [paper_dir / cfg_main] if (cfg_main and (paper_dir / cfg_main).is_file()) else []
    if not root_texs:
        for allow_zh in (False, True):
            cands = []
            for p in sorted(paper_dir.glob("*.tex")):
                if not allow_zh and p.name.endswith("_zh.tex"): continue
                txt = p.read_text(encoding="utf-8-sig", errors="replace")
                if _is_tikz(txt): continue
                nc = _clean_tex_no_envs(txt)
                if "\\begin{document}" in nc or re.search(r"\\(?:input|include)\s*\{", nc):
                    cands.append((0 if "\\begin{document}" in nc else 1, 0 if p.stem.lower() in {"main", "paper", "manuscript"} else 1, p.name, p))
            if cands:
                root_texs = [item[3] for item in sorted(cands)]
                break
    if root_texs:
        seen: set[Path] = set()
        exp = tex_parse.expand_tex_inputs(root_texs[0], root_dir=paper_dir, loaded=seen, strip_comments=True, mask_macros=True, strip_comment_envs=True, preserve_verbatim=True, exclude_dirs=_EXCLUDED_SCAN_DIRS, preserve_newlines=True)
        pairs = [(root_texs[0].relative_to(paper_dir).as_posix(), exp)]
        if not (cfg_main and (paper_dir / cfg_main).is_file()) and len(seen) <= 1:
            for p in texs:
                if p.resolve() in seen or p.name.endswith("_zh.tex") or "sections_zh" in p.relative_to(paper_dir).parts: continue
                txt = p.read_text(encoding="utf-8-sig", errors="replace")
                if "\\begin{document}" not in _clean_tex_no_envs(txt) and not _is_tikz(txt): pairs.append((p.relative_to(paper_dir).as_posix(), txt))
        out = check_narrative_texts(pairs, cfg=cfg)
    else:
        out = check_narrative_texts([(p.relative_to(paper_dir).as_posix(), txt) for p in texs if not _is_tikz(txt := p.read_text(encoding="utf-8-sig", errors="replace"))], cfg=cfg)
    return out
