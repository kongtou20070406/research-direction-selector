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
import posixpath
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
_TOC_CONTRIB_LABEL_RE = re.compile(r"^\s*\\(?:textbf|emph|textit)\{\s*(?:method(?:ology)?|approach|framework|architecture|model|algorithm|experiments?|evaluation|results?|theory|theoretical\s+analysis|analysis|ablation|contributions?|方法|实验|理论|分析|框架)\.?\s*\}", re.I)
_CHECKLIST_NEG_RE = re.compile(r"(?:\b(?:without|zero|no|neither|nor|free\s+of)\b|不使用|不依赖|无需|不用|不借助|无须|零[\u4e00-\u9fffA-Za-z])", re.I)
_ZH_LITERAL_TERMS: tuple[tuple[str, str], ...] = (("神谕", "oracle"), ("教师强制", "teacher forcing"), ("切除实验", "消融实验"), ("学得表征", "表征"), ("学得权重", "训练得到的权重"))
_DEFENSIVE_CONTRIB_RE = re.compile(r"^(?:although|despite|while\s+(?:limited|modest|preliminary|not\s+universal))\b", re.I)
_TOST_CLAIM_RE = re.compile(r"\b(?:equivalent|identical|equal\s+performance|no\s+difference|indistinguishable)\b", re.I)
_TOST_PVAL_RE = re.compile(r"\bp\s*(?:>|>=|\\ge|\\geq)\s*0?\.0[15]\b", re.I)
_TOST_EXEMPT_RE = re.compile(r"\b(?:TOST|equivalence\s+test|equivalence\s+bound|non-inferiority|power\s+analysis|confidence\s+interval)\b", re.I)
_UNIVERSAL_CLAIM_RE = re.compile(r"\b(?:always\s+guarantees?|guarantees?\s+zero\s+error|completely\s+eliminates?\s+all|proves?\s+causality)\b", re.I)
_COINAGE_RE = re.compile(r"\b([A-Z][a-z]+(?:\s+[A-Z][a-z]+){1,2}\s+(?:Mechanism|Framework|Module|Architecture|Operator|Pipeline|Engine|Loss|Gate|Router))\b")
_ACRONYM_EXP_RE = re.compile(r"\b([A-Za-z][a-z]+(?:\s+[A-Za-z][a-z]+){1,4})\s*\(([A-Z]{2,4})\)")
_DISPLAY_EQ_RE = re.compile(r"\\begin\{(?:equation|align|gather|multline)\*?\}|\\\[|\$\$")
_TABLE_ENV_RE = re.compile(r"\\begin\{(?:tabular\*?|tabularx|tabulary|longtable)\}.*?\\end\{(?:tabular\*?|tabularx|tabulary|longtable)\}", re.S)
_PANEL_PAREN_RE = re.compile(r"\(\s*(?:[a-h]|left|right|top|bottom|middle|center|inset)\s*\)", re.I)
_CAP_PAREN_RE = re.compile(r"\([^()]{2,}\)|（[^（）]{2,}）")
_CAP_NUM_RE = re.compile(r"(?<![A-Za-z_])(?:\d+\.\d+|\d{2,})(?:\s*(?:%|\\\%|x|×|°))?(?![A-Za-z_])")
_CAP_JARGON_RE = re.compile(r"(?:\b(?:L4|A100|H100|V100|RTX\s*\d+|ns|FP32|BF16)\b|\+\d+\s*/\s*-\d+|\d+\.\d+\s*(?:->|→|\\to)\s*\d+\.\d+)")
# Empirically calibrated on 8 pre-2023 classics (73,794 words -> 0/8 FP across all 3 AI-slop detectors)
_AI_SLOP_EN_VOCAB_RE = re.compile(r"\b(?:delve[sd]?|delving|tapestry|testament|beacon|unveil(?:s|ed|ing)?|meticulous(?:ly)?|underscor(?:e|es|ed|ing)|bolster(?:s|ed|ing)?|pivotal|paramount|multifaceted|groundbreaking|revolutioniz(?:e|es|ed|ing)|game-chang(?:er|ing)|unparalleled|seamlessly|effortlessly|spearhead(?:s|ed|ing)?|synerg(?:y|istic)|cutting-edge|paradigm\s+shift|pave\s+the\s+way|shed\s+light\s+on|a\s+myriad\s+of|plethora\s+of|burgeoning|ever-evolving|intricate\s+interplay)\b", re.I)
_AI_SLOP_EN_CLICHE_RE = re.compile(r"(?:\bit\s+is\s+worth\s+noting\s+that\b|\bplays?\s+a\s+(?:crucial|pivotal|vital|paramount)\s+role\b|\bextensive\s+experiments?\s+(?:demonstrate|show|validate|verify|confirm)\b|\bnot\s+only\b[^.!?]{5,90}\bbut\s+also\b|\bserves?\s+as\s+a\s+(?:crucial|pivotal|powerful|robust|comprehensive)\b|\bin\s+the\s+realm\s+of\b)", re.I)
_AI_SLOP_OPENER_RE = re.compile(r"(?:^|[.!?]\s+)(?:Furthermore|Moreover|Additionally|Notably|Importantly|Crucially|Consequently),")
_AI_SLOP_ZH_HARD_RE = re.compile(r"(?:深度赋能|显著赋能|范式转变|里程碑式|无缝衔接|全方位|打破了.{0,10}瓶颈|开辟了.{0,10}新范式)")
_AI_SLOP_ZH_SOFT_RE = re.compile(r"(?:不仅如此|尤为重要的是|值得注意的是|总而言之|综上所述|前所未有|精准捕捉)")
_INLINE_MATH_RE = re.compile(r"(?<!\\)\$(?!\$)([^$\n]{1,180})(?<!\\)\$|(?<!\\)\\\(([^\n]{1,180}?)(?<!\\)\\\)")
_INLINE_EQ_OP_RE = re.compile(r"(?:=|\\sum|\\prod|\\int|\\frac|\\arg\\min|\\arg\\max|\\min_|\\max_)")
_THEORY_ENV_RE = re.compile(r"\\begin\{(equation|align|gather|multline|theorem|lemma|proposition|corollary|proof|definition)\*?\}.*?\\end\{\1\*?\}", re.S)
_CODE_ENV_RE = re.compile(r"\\begin\{(verbatim|lstlisting|minted|algorithm|algorithmic|tabular\*?|tabularx|longtable)\}.*?\\end\{\1\}", re.S)
_CODE_PKG_VER_RE = re.compile(r"\\texttt\{[^}]*==[^}]*\}|\b[a-z][a-z0-9_-]{2,}==\d+(?:\.\d+)+")
_CODE_TT_SNAKE_RE = re.compile(r"\\texttt\{[a-z][a-z0-9]*(?:_[a-z0-9]+)+\}")
_TABLE_FLOAT_RE = re.compile(r"\\begin\{table\*?\}(.*?)\\end\{table\*?\}", re.S)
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
_GENERIC_TABLE_DECS = frozenset({"0.0", "0.00", "0.000", "0.0000", "1.0", "1.00", "0.5", "0.05", "0.01", "0.001", "0.1", "0.2", "0.9", "0.95", "0.99", "100.0"})
_PROSE_DEC_RE = re.compile(r"(?<![A-Za-z0-9_.-])(-?\d+\.\d+)(?!(?:[A-Za-z0-9_]|\.\d))")
_PROSE_STAT_RE = re.compile(r"(?<![A-Za-z0-9_.])(?:[-+±]?\d+)(?:\.\d+)?(?:\s*(?:%|\\\%|pp|x|×|GB|MB|KB|ms|s|k|M|B|nats))?(?!(?:[A-Za-z0-9_]|\.\d))")
_TEX_REL_OP_RE = re.compile(r"\\(?:leq?|geq?|approx|sim|to|rightarrow|ll|gg|neq?)(?![A-Za-z])")
_TEX_PM_SEP_RE = re.compile(r"\\(?:pm|mp)(?![A-Za-z])|\\[,;:!]")
_THOUSANDS_RE = re.compile(r"(?<![A-Za-z0-9_.,])(\d{1,3}(?:,\d{3})+)(?=\.\d+|(?![A-Za-z0-9_,]))")
_VERBATIM_ENV_RE = re.compile(r"\\begin\{(verbatim|lstlisting|minted)\*?\}.*?\\end\{\1\*?\}", re.S)
_MACRO_LINE_RE = re.compile(r"^\s*\\(?:definecolor|usepackage|hypersetup|geometry|setlength|setcounter)\b[^\n]*$", re.M)
_MACRO_DEF_START_RE = re.compile(r"\\(?:(?:re)?newcommand|providecommand|DeclareMathOperator)\*?(?![A-Za-z])|\\def(?![A-Za-z])")
_APP_OR_INPUT_RE = re.compile(r"(\\appendix\b)|(\\begin\{(?:appendices|tabular\*?|tabularx|tabulary|longtable|table\*?|figure\*?|algorithm|algorithmic)\})|(\\end\{(?:appendices|tabular\*?|tabularx|tabulary|longtable|table\*?|figure\*?|algorithm|algorithmic)\})|\\(?:input|include)\s*\{([^}]+)\}")
_ABBR_DOT_RE = re.compile(r"\b(vs|Fig|Figs|Tab|Sec|Eq|App|Prop|Thm|Lem|Cor|Alg|Def|al|e\.g|i\.e)\.(?:\\?\s+)", re.I)
_APPENDIX_FILE_RE = re.compile(r"(?:^|/)(?:appendi(?:x|ces)|app[_-])", re.I)


def _allowed(code: str, allow: set[str], disabled: set[str]) -> bool:
    cl = code.lower()
    return any(x and cl.startswith(x) for x in allow | disabled)


def _strip_tables_and_math(tex: str) -> str:
    no_tab = _TABLE_ENV_RE.sub(" ", tex)
    no_eq = re.sub(r"\\begin\{(equation|align|gather|multline)\*?\}.*?\\end\{\1\*?\}", " ", no_tab, flags=re.S)
    no_eq = re.sub(r"(?<!\\)\\\[[\s\S]*?(?<!\\)\\\]", " ", no_eq)
    return latex_text.mask_inline_math(no_eq, " MATH ")


def _extract_captions(tex: str) -> list[tuple[int, str, bool, bool]]:
    """Return list of (start_pos, caption_body, is_unclosed, is_table)."""
    out: list[tuple[int, str, bool, bool]] = []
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
        before = tex[max(0, m.start() - 1200) : m.start()]
        last_tab = before.rfind("\\begin{table")
        last_fig = before.rfind("\\begin{figure")
        is_table = last_tab > last_fig and last_tab >= 0
        out.append((m.start(), tex[m.end() : max(m.end(), pos - (1 if depth == 0 else 0))], depth != 0, is_table))
    return out


def _split_main_and_appendix(tex: str) -> tuple[str, str]:
    m = _APPENDIX_RE.search(tex)
    return (tex[: m.start()], tex[m.start() :]) if m else (tex, "")


def _norm_rel_tex(rel: str) -> str:
    s = posixpath.normpath(rel.replace("\\", "/").strip()).removeprefix("./")
    return s[:-4] if s.lower().endswith(".tex") else s


def _skip_group(s: str, i: int, opn: str = "{", cls: str = "}") -> int:
    if i >= len(s) or s[i] != opn: return i
    depth, i = 1, i + 1
    while i < len(s) and depth > 0:
        if s[i] == "\\": i += 2; continue
        depth += (1 if s[i] == opn else (-1 if s[i] == cls else 0)); i += 1
    return i


def _doc_body_no_macros(clean: str) -> str:
    s = _VERBATIM_ENV_RE.sub(" ", clean)
    if "\\begin{document}" in s: s = s.split("\\begin{document}", 1)[1].split("\\end{document}", 1)[0]
    s = _MACRO_LINE_RE.sub("", s)
    out, pos, n = [], 0, len(s)
    for m in _MACRO_DEF_START_RE.finditer(s):
        if m.start() < pos: continue
        out.append(s[pos : m.start()]); i = m.end()
        while i < n and s[i].isspace(): i += 1
        if m.group(0) == "\\def":
            while i < n and s[i] not in "{\n": i += 1
        else:
            if i < n and s[i] == "{": i = _skip_group(s, i)
            elif i < n and s[i] == "\\":
                i += 1
                while i < n and s[i].isalpha(): i += 1
            for _ in range(2):
                while i < n and s[i].isspace(): i += 1
                if i < n and s[i] == "[": i = _skip_group(s, i, "[", "]")
        while i < n and s[i].isspace(): i += 1
        pos = _skip_group(s, i) if (i < n and s[i] == "{") else i
    return "".join(out) + s[pos:]


def _norm_signed_nums(tex: str) -> str:
    s = _TEX_PM_SEP_RE.sub(" ", _TEX_REL_OP_RE.sub(" = ", tex))
    s = _THOUSANDS_RE.sub(lambda m: m.group(1).replace(",", ""), _SCI_NOT_RE.sub(" 1 ", s))
    return re.sub(r"\$\s*-\s*(?:\$\s*)?|−\s*|(?<=[($,;=<>:])\s*-\s+(?=\d)", "-", s)


def _signed_decs(tex: str) -> list[str]:
    return [d for d in _PROSE_DEC_RE.findall(_norm_signed_nums(tex)) if d.lstrip("-") not in _GENERIC_TABLE_DECS]


def _collect_appendix_state(file_texts: list[tuple[str, str]]) -> tuple[dict[str, str], set[str], dict[str, int]]:
    raw_map = {_norm_rel_tex(rel): latex_text.strip_tex_comments(raw) for rel, raw in file_texts}
    body_map = {k: _doc_body_no_macros(v) for k, v in raw_map.items()}
    def _resolve(root_dir: str, owner: str, ref: str) -> str | None:
        rn, od = _norm_rel_tex(ref), posixpath.dirname(owner)
        for cand in ([_norm_rel_tex(f"{root_dir}/{rn}")] if root_dir else []) + [rn] + ([_norm_rel_tex(f"{od}/{rn}")] if od else []):
            if cand in raw_map: return cand
        cands = [k for k in raw_map if k.endswith("/" + rn)]
        return cands[0] if len(cands) == 1 else None
    heur_app: set[str] = {k for k in raw_map if _APPENDIX_FILE_RE.search(k)}
    app_rels, main_seen, main_cuts, memo = set(heur_app), set(), {}, {}
    def _walk(node: str, root_dir: str, in_app: bool, scoped_app: bool, active: set[str]) -> bool:
        key = (node, in_app, scoped_app)
        if key in memo: return memo[key]
        if node in active: return in_app
        active.add(node)
        cur_app, env_d = in_app, 0
        for m in _APP_OR_INPUT_RE.finditer(body_map.get(node, "")):
            if m.group(1):
                if not cur_app and not scoped_app: main_cuts[node] = min(main_cuts.get(node, m.start()), m.start())
                cur_app = True
            elif m.group(2): env_d += 1
            elif m.group(3): env_d = max(0, env_d - 1)
            elif (tgt := _resolve(root_dir, node, m.group(4))):
                eff_app = cur_app or scoped_app or (env_d > 0) or (node in heur_app)
                if eff_app: app_rels.add(tgt)
                else: main_seen.add(tgt)
                nxt_app = _walk(tgt, root_dir, cur_app, eff_app, active)
                if nxt_app and not cur_app and not scoped_app: main_cuts[node] = min(main_cuts.get(node, m.end()), m.end())
                cur_app = nxt_app
        active.discard(node); memo[key] = cur_app
        return cur_app
    roots = [k for k, v in raw_map.items() if "\\begin{document}" in v] or list(raw_map)
    for r in roots: _walk(r, posixpath.dirname(r), False, r in heur_app, set())
    for k in list(app_rels): _walk(k, posixpath.dirname(k), False, True, set())
    return body_map, app_rels - main_seen, main_cuts


def _check_prose_numeric_hygiene(rel: str, body_clean: str, table_decs: set[str], app_rels: set[str], main_cut: int | None, emit: Any) -> None:
    """Advisory warnings for main-body table-cell recitation & prose number stuffing (0% FP on pre-2023 classics)."""
    if _norm_rel_tex(rel) in app_rels: return
    raw_main = body_clean[:main_cut] if main_cut is not None else body_clean
    raw_main = re.sub(r"\\begin\{appendices\}.*?\\end\{appendices\}", " ", raw_main, flags=re.S)
    raw_main = re.split(r"\\appendix\b", raw_main, maxsplit=1)[0]
    body = _TEX_DIM_PROSE_RE.sub(" ", _CITE_REF_ALL_RE.sub(" ", _BRACKET_EQ_ALL_RE.sub(" ", _THEORY_ENV_RE.sub(" ", _TABLE_ENV_RE.sub(" ", _FLOAT_ALL_RE.sub(" ", raw_main))))))
    body = re.sub(r"\\(?:(?:sub)*section|paragraph)\*?(?:\[[^\]]*\])?\{(?:[^{}]|\{[^{}]*\})*\}", " ", body)
    for pos, cap_b, unclosed, _ in reversed(_extract_captions(body)):
        if m_cap := _CAPTION_START_RE.match(body, pos):
            body = body[:pos] + " " + body[min(len(body), m_cap.end() + len(cap_b) + (0 if unclosed else 1)) :]
    body = _norm_signed_nums(body)
    plain = re.sub(r"[{}$~]", " ", re.sub(r"\\[a-zA-Z]+\*?(?:\[[^\]]*\])?", " ", re.sub(r"\\(?:textbf|textit|emph|texttt|mathrm|text|textsc)\{([^{}]*)\}", r"\1", body)))
    plain_n = _BENIGN_NUM_ID_RE.sub(" ", plain)
    prose_units = len(re.findall(r"[A-Za-z]{2,}", plain)) + len(re.findall(r"[\u4e00-\u9fff]", plain)) * 0.5
    if prose_units < 25: return
    num_d, par_d = len(_PROSE_STAT_RE.findall(plain_n)) * 100.0 / prose_units, len(re.findall(r"\([^()]{2,}\)|（[^（）]{2,}）", plain)) * 100.0 / prose_units
    sents = [s.replace("_DOT_", ".").strip() for s in re.split(r"(?<=[.!?])\s+|(?<=[。！？])\s*", _ABBR_DOT_RE.sub(r"\1_DOT_ ", plain_n)) if len(s.strip()) >= 25]
    stuffed, extreme, recited = 0, 0, []
    for s in sents:
        sn, sp = len(_PROSE_STAT_RE.findall(s)), len(re.findall(r"\([^()]{2,}\)|（[^（）]{2,}）", s))
        if sn >= 12: extreme = max(extreme, sn)
        if sn >= 10 or (sn >= 8 and sp >= 3): stuffed += 1
        if table_decs and len(hits := sorted({d for d in _PROSE_DEC_RE.findall(s) if d in table_decs})) >= 4: recited.append(hits)
    if recited:
        worst = max(recited, key=len)
        emit("NARR-TABLE-RECITATION", f"{rel}: {len(recited)} prose sentence(s) repeat >=4 verbatim table decimals (up to {len(worst)}: {', '.join(worst[:6])}); keep cells in Tables/Appendix and state only the decisive comparison + 1-2 anchor numbers")
    reasons = ([f"single sentence packs {extreme} numbers"] if extreme >= 12 else ([f"{stuffed} number-stuffed sentences"] if stuffed >= 2 else []))
    if prose_units >= 150 and ((num_d >= 16.0 and par_d >= 3.5) or num_d >= 19.0): reasons.append(f"{num_d:.1f} nums & {par_d:.1f} parens / 100 words")
    if reasons: emit("NARR-PROSE-NUM-STUFF", f"{rel}: prose numeric/parenthetical clutter ({'; '.join(reasons)}); route full SD/min/CI/VRAM grids to Tables/Appendix first and keep prose conclusion-driven")


def check_narrative_texts(
    file_texts: list[tuple[str, str]],
    *,
    cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run deterministic narrative, concept-hygiene, overclaim & structural-spine checks."""
    conf = cfg or {}
    if conf.get("disable_narrative_checks") is True:
        return {"errors": [], "warnings": [], "checked_files": len(file_texts)}
    disabled = {str(x).strip().lower() for x in (conf.get("disable_narrative_checks") or []) if isinstance(x, str) and str(x).strip()} if isinstance(conf.get("disable_narrative_checks"), list) else set()
    allow = {str(x).strip().lower() for x in (conf.get("narrative_checks_allow") or []) if isinstance(x, str) and str(x).strip()}

    errors: list[str] = []
    warnings: list[str] = []

    def _emit(bucket: list[str], code: str, msg: str) -> None:
        if not _allowed(code, allow, disabled):
            bucket.append(f"{code} {msg}")

    combined_clean = "\n\n".join(latex_text.strip_tex_comments(t) for _, t in file_texts)
    main_body, _ = _split_main_and_appendix(combined_clean)
    table_decs = {d for m in _TABLE_ENV_RE.finditer(combined_clean) for d in _signed_decs(m.group(0))}
    body_map, app_rels, main_cuts = _collect_appendix_state(file_texts)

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
        for pos, body, unclosed, is_table in _extract_captions(clean):
            ln = clean.count("\n", 0, pos) + 1
            if unclosed or len(body) > 1200 or re.search(r"\\section\b|\\end\{(?:figure|table)\*?\}", body):
                _emit(errors, "LEAK-RUNAWAY-CAPTION", f"{rel}:{ln}: caption unclosed, >1200 chars, or swallows section/float end")
            else:
                cap_plain = latex_text.latex_to_text(latex_text.strip_cites(body))
                cap_no_panel = _PANEL_PAREN_RE.sub(" ", cap_plain)
                en_words = len(re.findall(r"[A-Za-z0-9][A-Za-z0-9_'-]*", cap_no_panel))
                han_chars = len(re.findall(r"[\u4e00-\u9fff]", cap_no_panel))
                paren_cnt = len(_CAP_PAREN_RE.findall(cap_no_panel))
                num_cnt = len(_CAP_NUM_RE.findall(cap_no_panel))
                jargon_hits = _CAP_JARGON_RE.findall(body)
                # Empirically calibrated on 82 captions across 8 pre-2023 classics (0% FP on ResNet/ViT/MAE/ConvNeXt/NeRF/DDPM/Transformer/FlashAttention):
                # blocks extreme length (>135w), parenthesis soup (>=6), figure number-dump (>=10), or compound dense soup (>85w + >=4 parens or >=6 nums).
                is_soup = (
                    en_words > 135
                    or han_chars > 240
                    or paren_cnt >= 6
                    or (not is_table and num_cnt >= 10 and en_words > 35)
                    or (en_words > 85 and (paren_cnt >= 4 or (not is_table and num_cnt >= 6)))
                )
                if is_soup:
                    _emit(
                        errors,
                        "CAPTION-UNREADABLE-SOUP",
                        f"{rel}:{ln}: unreadable caption ({en_words}w/{han_chars}zh, {paren_cnt} parens, {num_cnt} nums); "
                        "keep main captions <=120w clean prose (secondary <=60w, <=3 non-panel parens) and never recite plotted numbers or shorthand",
                    )
                elif en_words > 120 or han_chars > 220 or paren_cnt >= 4 or (not is_table and num_cnt >= 6) or jargon_hits:
                    why = []
                    if en_words > 120 or han_chars > 220:
                        why.append(f"{en_words}w/{han_chars}zh")
                    if paren_cnt >= 4:
                        why.append(f"{paren_cnt} parens")
                    if not is_table and num_cnt >= 6:
                        why.append(f"{num_cnt} nums")
                    if jargon_hits:
                        why.append(f"shorthand={jargon_hits[:3]}")
                    _emit(warnings, "CAPTION-DENSE", f"{rel}:{ln}: dense caption ({', '.join(why)}); tighten to crisp takeaway (<=60w secondary; <=120w self-contained hero)")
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

        # Sentence-level checks: 4-dec wall, TOST fallacy, universal overclaim
        _rk = _norm_rel_tex(rel)
        _check_prose_numeric_hygiene(rel, body_map.get(_rk, ""), table_decs, app_rels, main_cuts.get(_rk), lambda c, m: _emit(warnings, c, m))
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
            _emit(warnings, "NARR-NESTED-BRACKETS", f"{rel}: nested parentheses in prose; flatten into separate clauses")
        if _PAREN_CLAUSE_RE.search(prose_plain):
            _emit(warnings, "NARR-PAREN-BOMB", f"{rel}: parenthetical clause >140 chars; split into a standalone sentence")
        if _TOC_FILLER_RE.search(prose_plain):
            _emit(warnings, "STORY-TOC-CONTRIB-HEADER", f"{rel}: generic paper-organization roadmap filler")
        for bad_zh, prefer in _ZH_LITERAL_TERMS:
            if bad_zh in prose_plain:
                _emit(warnings, "NARR-ZH-LITERAL-TERM", f"{rel}: avoid literal translation '{bad_zh}'; keep/use '{prefer}'")

        # AI-slop vocabulary & Chinese buzzwords (rhythm aggregated document-wide below so `\input{}` splits cannot reset it)
        ai_en_vocab = list(dict.fromkeys(m.group(0).lower() for m in _AI_SLOP_EN_VOCAB_RE.finditer(prose_plain)))
        if ai_en_vocab:
            _emit(warnings, "NARR-AI-SLOP-VOCAB", f"{rel}: LLM excess-vocabulary tell(s) ({len(ai_en_vocab)}): {', '.join(ai_en_vocab[:6])}; replace with plain technical verbs/nouns")
        ai_zh_hard = list(dict.fromkeys(m.group(0) for m in _AI_SLOP_ZH_HARD_RE.finditer(prose_plain)))
        ai_zh_soft = list(dict.fromkeys(m.group(0) for m in _AI_SLOP_ZH_SOFT_RE.finditer(prose_plain)))
        if ai_zh_hard or len(ai_zh_soft) >= 2:
            hits_zh = (ai_zh_hard + ai_zh_soft)[:6]
            _emit(warnings, "NARR-AI-SLOP-ZH", f"{rel}: Chinese AI-slop phrasing ({len(hits_zh)}): {', '.join(hits_zh)}; rewrite in plain clinical Chinese")

        # Inline-math soup in non-theory DL prose (0/5 FP on MAE/ViT/ConvNeXt/ResNet/NeRF)
        math_prose = _THEORY_ENV_RE.sub(" ", _TABLE_ENV_RE.sub(" ", clean))
        math_prose = re.sub(r"(?<!\\)\\\[[\s\S]*?(?<!\\)\\\]", " ", math_prose)
        math_prose = re.sub(r"\\caption(?:\[[^\]]*\])?\{[^{}]*\}", " ", math_prose)
        math_prose = re.sub(r"^\s*\\(?:(?:sub)*section\*?|paragraph\*?|label)\b[^\n]*$", "", math_prose, flags=re.M)
        heavy6_sents = 0
        long_eq_sents = 0
        math_wall_paras = 0
        for para in re.split(r"\n\s*\n", math_prose):
            p = para.strip()
            if len(p) < 160 or p.startswith("\\begin{"):
                continue
            sents = [s.strip() for s in re.split(r"(?<=[.!?。！？])\s+", p) if len(s) >= 24]
            if not sents:
                continue
            heavy3_in_para = 0
            for s in sents:
                ms = [m.group(1) if m.group(1) is not None else m.group(2) for m in _INLINE_MATH_RE.finditer(s)]
                if len(ms) >= 6:
                    heavy6_sents += 1
                if any(len(m) >= 48 and _INLINE_EQ_OP_RE.search(m) for m in ms):
                    long_eq_sents += 1
                if len(ms) >= 3:
                    heavy3_in_para += 1
            if len(sents) >= 3 and heavy3_in_para >= 3 and (heavy3_in_para / len(sents)) >= 0.65:
                math_wall_paras += 1
        im_reasons = [r for cond, r in ((heavy6_sents >= 2, f"{heavy6_sents} sentences with >=6 inline $ spans"), (long_eq_sents >= 4, f"{long_eq_sents} long inline equations (>=48 chars)"), (math_wall_paras >= 1, f"{math_wall_paras} math-stuffed prose paragraph(s)")) if cond]
        if im_reasons:
            _emit(warnings, "NARR-INLINE-MATH-SOUP", f"{rel}: pseudo-math inline formula clutter ({', '.join(im_reasons)}); explain in natural language and lift only 1-3 key equations to display blocks")

        # Monospace code identifiers / package pins in running prose (0/8 FP on pre-2023 classics)
        prose_nocode = _CODE_ENV_RE.sub(" ", clean)
        pkg_hits = list(dict.fromkeys(_CODE_PKG_VER_RE.findall(prose_nocode)))
        snake_hits = list(dict.fromkeys(_CODE_TT_SNAKE_RE.findall(prose_nocode)))
        if pkg_hits or len(snake_hits) >= 2:
            _emit(warnings, "NARR-CODE-TOKEN-IN-PROSE", f"{rel}: raw code/version tokens in running prose ({', '.join((pkg_hits + snake_hits)[:5])}); use normal academic prose instead of monospace identifiers")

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
                has_anchor = bool(_REF_KEYS_RE.search(item) or latex_text.has_cite(item) or re.search(r"\b(?:Section|Sec\.|Table|Figure|Fig\.|Theorem|Proposition|Lemma|Corollary|Equation|Eq\.|Algorithm|Appendix)\s*[~.\d]|\d+(?:\.\d+)?\s*(?:%|\\\%|x|×)", item, re.I))
                if not has_anchor and len(it_plain) >= 35:
                    _emit(warnings, "SPINE-CONTRIB-NO-EVIDENCE", f"{rel}: contribution bullet lacks section/theorem/table/figure anchor: {it_plain[:85]}")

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

    # 4a. Document-wide Abstract hygiene (survives `\input{}` splits; 250w ceiling matches NeurIPS/ICLR/ICML/FlashAttention)
    if abs_m := _ABS_RE.search(combined_clean):
        abs_raw = latex_text.strip_cites(abs_m.group(1))
        abs_clean = _UNIT_RANGE_RE.sub("[RANGE]", abs_raw)
        if _ABS_CI_RE.search(abs_clean):
            _emit(warnings, "NARR-ABS-CI", "abstract: raw CI interval in Abstract (keep headline anchor in Abstract, full CI in Results)")
        if _ABS_PVAL_RE.search(abs_raw):
            _emit(warnings, "NARR-ABS-PVAL", "abstract: raw p-value in Abstract (report effect size in Abstract, test stats in Results)")
        if _DEC4_RE.search(abs_raw):
            _emit(warnings, "NARR-ABS-4DEC", "abstract: 4-decimal numeral in Abstract (use concise rounded anchors)")
        abs_plain = latex_text.latex_to_text(abs_raw)
        abs_en_w = len(re.findall(r"[A-Za-z0-9][A-Za-z0-9_'-]*", abs_plain))
        abs_zh_c = len(re.findall(r"[\u4e00-\u9fff]", abs_plain))
        if abs_en_w > 250 or abs_zh_c > 380:
            _emit(warnings, "NARR-ABSTRACT-OVERLONG", f"abstract: Abstract is {abs_en_w}w/{abs_zh_c}zh (>250w/380zh venue ceiling); compress toward 150-200 words")

    # 4b. Document-wide AI rhythm aggregation (invariant to `\input{}` multi-file splitting)
    comb_prose_tex = _strip_tables_and_math(combined_clean)
    comb_prose_plain = latex_text.latex_to_text(re.sub(r"\\(?:ref|cref|Cref|autoref|eqref)\{[^}]+\}\s*\([a-zA-Z0-9]+\)", "REF", comb_prose_tex))
    en_words_all = max(1, len(re.findall(r"[A-Za-z]+", comb_prose_plain)))
    cliche_all = _AI_SLOP_EN_CLICHE_RE.findall(comb_prose_plain)
    opener_all = len(_AI_SLOP_OPENER_RE.findall(comb_prose_plain))
    emdash_all = len(re.findall(r"(?<!-)-{3}(?!-)|—", comb_prose_tex))
    rhythm_all: list[str] = []
    if len(cliche_all) >= (2 if en_words_all < 1500 else 3):
        rhythm_all.append(f"{len(cliche_all)} AI clichés")
    if opener_all >= 4 and (opener_all * 1000.0 / en_words_all) >= 2.5:
        rhythm_all.append(f"{opener_all} formulaic openers ({opener_all * 1000.0 / en_words_all:.1f}/1k words)")
    if emdash_all >= 5 and (emdash_all * 1000.0 / en_words_all) >= 3.0:
        rhythm_all.append(f"{emdash_all} em-dashes ({emdash_all * 1000.0 / en_words_all:.1f}/1k words)")
    if rhythm_all:
        _emit(warnings, "NARR-AI-SLOP-RHYTHM", f"manuscript: AI-like prose rhythm ({', '.join(rhythm_all)}); vary sentence openings and strip formulaic transitions")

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

    # 6. Main-body table discipline: Ours variant fragmentation, uncited baseline comparisons, and explicit ablation separation
    main_tables = _TABLE_FLOAT_RE.findall(main_body)
    if main_tables:
        non_abl_tabs = [t for t in main_tables if not _ABLATION_CUE_RE.search(t)]
        ours_variants: set[str] = set()
        for idx_t, tab in enumerate(non_abl_tabs, 1):
            plain_t = latex_text.latex_to_text(tab)
            for m in _OURS_VARIANT_RE.finditer(plain_t):
                ours_variants.add(" ".join(m.group(0).lower().split()))
            if _COMP_CAP_RE.search(tab) and _METHOD_COL_RE.search(tab) and not latex_text.has_cite(tab):
                rows = [r for r in re.split(r"\\\\", tab) if "&" in r and not re.search(r"\\multicolumn", r)]
                if len(rows) >= 5:
                    _emit(warnings, "TAB-UNCITED-BASELINES", f"main comparison table #{idx_t} lists {len(rows)} rows under a Method/Baseline column with zero \\cite{{}}; cite external baselines or label internal ablations explicitly")
        if len(ours_variants) >= 4:
            _emit(warnings, "TAB-OURS-FRAGMENTATION", f"{len(ours_variants)} distinct 'Ours' method variants across main tables ({', '.join(sorted(ours_variants)[:5])}); unify the method instead of splitting ad-hoc variants")
        if len(main_tables) >= 3 and not _ABLATION_CUE_RE.search(main_body):
            _emit(warnings, "TAB-NO-DEDICATED-ABLATION", f"manuscript has {len(main_tables)} main-body tables but no table or subsection clearly labeled as Ablation/Control; separate Main Results from Ablations explicitly")
    return {"errors": errors, "warnings": warnings, "checked_files": len(file_texts)}


_COMMENT_ENV_RE = re.compile(r"\\begin\{comment\}.*?\\end\{comment\}", re.S)


def _expand_local_inputs(path: Path, seen: set[Path] | None = None, *, root_dir: Path | None = None) -> str:
    visited = seen if seen is not None else set()
    rp = path.resolve()
    if rp in visited or not rp.is_file(): return ""
    visited.add(rp)
    base_root = (root_dir or rp.parent).resolve()
    raw = rp.read_text(encoding="utf-8-sig", errors="replace")
    saved_verbs: list[str] = []
    def _stash_verb(m: re.Match[str]) -> str:
        saved_verbs.append(m.group(0))
        return f"\x00VERB{len(saved_verbs) - 1}\x00"
    masked = latex_text.strip_tex_comments(_COMMENT_ENV_RE.sub(lambda m: "\n" * m.group(0).count("\n"), _VERBATIM_ENV_RE.sub(_stash_verb, raw)))

    def _repl(m: re.Match[str]) -> str:
        rel = m.group(1).strip()
        for cand in (rp.parent / rel, rp.parent / f"{rel}.tex", base_root / rel, base_root / f"{rel}.tex"):
            if not cand.is_file():
                continue
            cr = cand.resolve()
            try:
                rel_parts = cr.relative_to(base_root).parts
            except ValueError:
                continue
            if _EXCLUDED_SCAN_DIRS & set(rel_parts):
                continue
            return "\n" + _expand_local_inputs(cr, visited, root_dir=base_root) + "\n"
        return m.group(0)

    expanded = re.sub(r"\\(?:input|include)\{([^}]+)\}", _repl, masked)
    for idx, blk in enumerate(saved_verbs):
        expanded = expanded.replace(f"\x00VERB{idx}\x00", blk)
    return expanded


_EXCLUDED_SCAN_DIRS = frozenset({".gate_cache", ".gate_backup", "reviews", "review_out", ".git", "build", "dist", "archive"})


def _is_standalone_tikz(raw: str) -> bool:
    return "\\begin{tikzpicture}" in raw and not _SECTION_RE.search(raw) and "\\begin{abstract}" not in raw


def check_paper_dir(paper_dir: Path, *, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    texs = sorted(p for p in paper_dir.rglob("*.tex") if not (_EXCLUDED_SCAN_DIRS & set(p.relative_to(paper_dir).parts)))
    cfg_main = str((cfg or {}).get("main_tex") or "").strip()
    root_texs: list[Path] = []
    if cfg_main and (paper_dir / cfg_main).is_file():
        root_texs = [paper_dir / cfg_main]
    def _top_roots(allow_zh: bool) -> list[Path]:
        cands: list[tuple[int, int, str, Path]] = []
        for p in sorted(paper_dir.glob("*.tex")):
            if not allow_zh and p.name.endswith("_zh.tex"):
                continue
            txt = p.read_text(encoding="utf-8-sig", errors="replace")
            if _is_standalone_tikz(txt):
                continue
            has_doc = "\\begin{document}" in txt
            has_inp = bool(re.search(r"\\(?:input|include)\{", txt))
            if not (has_doc or has_inp):
                continue
            pref = 0 if p.stem.lower() in {"main", "paper", "manuscript"} else 1
            cands.append((0 if has_doc else 1, pref, p.name, p))
        cands.sort()
        return [item[3] for item in cands]

    if not root_texs:
        root_texs = _top_roots(allow_zh=False) or _top_roots(allow_zh=True)
    if root_texs:
        explicit_main = bool(cfg_main and (paper_dir / cfg_main).is_file())
        seen: set[Path] = set()
        expanded = _expand_local_inputs(root_texs[0], seen, root_dir=paper_dir)
        pairs = [(root_texs[0].relative_to(paper_dir).as_posix(), expanded)]
        if not explicit_main and len(seen) <= 1:
            for p in texs:
                rel_parts = p.relative_to(paper_dir).parts
                if p.resolve() in seen or p.name.endswith("_zh.tex") or "sections_zh" in rel_parts:
                    continue
                txt = p.read_text(encoding="utf-8-sig", errors="replace")
                if "\\begin{document}" not in txt and not _is_standalone_tikz(txt):
                    pairs.append((p.relative_to(paper_dir).as_posix(), txt))
        return check_narrative_texts(pairs, cfg=cfg)
    pairs = []
    for p in texs:
        txt = p.read_text(encoding="utf-8-sig", errors="replace")
        if not _is_standalone_tikz(txt):
            pairs.append((p.relative_to(paper_dir).as_posix(), txt))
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
