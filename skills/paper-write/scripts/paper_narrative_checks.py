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
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True
_HERE = Path(__file__).resolve().parent
_REPO_SCRIPTS = _HERE.parents[2] / "scripts"
for _sp in (str(_HERE), str(_REPO_SCRIPTS)):
    if _sp not in sys.path:
        sys.path.insert(0, _sp)

import latex_text  # noqa: E402
import rds_paper_behavior  # noqa: E402
import rds_paper_front_read  # noqa: E402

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
CANONICAL_DOMAINS: dict[str, str] = {"TAB-RESIZEBOX-CRAM": "tex_table_resizebox"}
SURFACE_OWNERS: dict[str, str] = {"TAB-RESIZEBOX-CRAM": "layout_geometry:SHRINK_RESIZEBOX"}
# Empirically calibrated on 8 pre-2023 classics (73,794 words -> 0/8 FP across all 3 AI-slop detectors)
_AI_SLOP_EN_VOCAB_RE = re.compile(r"\b(?:delve[sd]?|delving|tapestry|testament|beacon|unveil(?:s|ed|ing)?|meticulous(?:ly)?|underscor(?:e|es|ed|ing)|bolster(?:s|ed|ing)?|pivotal|paramount|multifaceted|groundbreaking|revolutioniz(?:e|es|ed|ing)|game-chang(?:er|ing)|unparalleled|seamlessly|effortlessly|spearhead(?:s|ed|ing)?|synerg(?:y|istic)|cutting-edge|paradigm\s+shift|pave\s+the\s+way|shed\s+light\s+on|a\s+myriad\s+of|plethora\s+of|burgeoning|ever-evolving|intricate\s+interplay)\b", re.I)
_AI_SLOP_EN_CLICHE_RE = re.compile(r"(?:\bit\s+is\s+worth\s+noting\s+that\b|\bplays?\s+a\s+(?:crucial|pivotal|vital|paramount)\s+role\b|\bextensive\s+experiments?\s+(?:demonstrate|show|validate|verify|confirm)\b|\bnot\s+only\b[^.!?]{5,90}\bbut\s+also\b|\bserves?\s+as\s+a\s+(?:crucial|pivotal|powerful|robust|comprehensive)\b|\bin\s+the\s+realm\s+of\b)", re.I)
_AI_SLOP_OPENER_RE = re.compile(r"(?:^|[.!?]\s+)(?:Furthermore|Moreover|Additionally|Notably|Importantly),")
_AI_SLOP_ZH_HARD_RE = re.compile(r"(?:深度赋能|显著赋能|范式转变|里程碑式|无缝衔接|全方位|打破了.{0,10}瓶颈|开辟了.{0,10}新范式)")
_AI_SLOP_ZH_SOFT_RE = re.compile(r"(?:不仅如此|尤为重要的是|值得注意的是|总而言之|综上所述|前所未有|精准捕捉)")
_ING_TAIL_RE = re.compile(r",\s+(?:demonstrating|highlighting|underscoring|ensuring|confirming|fostering)\s+that\b", re.I)
_BLOG_REG_RE = re.compile(r"\b(?:let(?:'s|\s+us)\s+pause|here(?:'s|\s+is)\s+the\s+catch|have\s+you\s+ever\s+wondered|in\s+a\s+nutshell)\b", re.I)
_TWO_COL_RE = re.compile(r"\\documentclass\[[^\]]*\btwocolumn\b|\\twocolumn\b|\\usepackage(?:\[[^\]]*\])?\{(?:acl|emnlp|naacl|eacl|icml\d*|cvpr|iccv|eccv|aaai\d*|ieee\w*)\}", re.I)
_TABLE_SPAN_RE = re.compile(r"\\begin\{(table\*?|sidewaystable\*?|longtable)\}.*?\\end\{\1\}", re.S)
_STD_HDR_ALLOW = frozenset("nll ppl psnr ssim f1 em auc macs flops kv mmlu acc mse mae rmse iou bleu rouge gpu vram ram oom sd ci se id ood rl qa mb gb kb tb gib mib kib ms ns px db pp fp32 fp16 bf16 tf32 int8 int4 lm llm mlp cnn rnn sft pe kl ce bce l1 l2 erf nlp cv asr mt ir cpu tpu ddp cuda sram hbm avg std min max tot all top vs na tok seq len dim pos neg step run seed task model method metric score loss cost time size rate gain drop params mem speed ratio mass norm rank ii iii iv vi bs lr wd gt cg".split())
_BENCH_TOK_RE = re.compile(r"\b(?:[A-Z][A-Za-z]*-\d+[A-Za-z0-9]*|[A-Z]{2,}\d+|[A-Z][a-z]+[A-Z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)?|[a-z]+[A-Z][A-Za-z0-9]*)\b")
_BENCH_LEX_RE = re.compile(r"(?:Bench|Suite|Eval|QA|Corpus|Text|Bank|Glue|Swag|Grande|Code|Math)(?:-\d+|\d+[A-Za-z]?)?$|^[A-Z][A-Za-z]+-\d+$|^(?:GSM8K|MMLU|CIFAR|MNIST|SVHN|COCO|SQuAD|GLUE|RACE|DROP|PIQA|BOOLQ|PG19|RULER|MBPP|AIME|GPQA|BBH|ImageNet|PushT|BlueROV2?)$", re.I)
_BENCH_CTX_RE = re.compile(r"\b(?:benchmarks?|datasets?|corpora|corpus|suites?|tasks?|splits?|evaluat(?:e|es|ed|ing|ion)\s+on|tested\s+on|results?\s+on)\b(?:(?!\b(?:using|with|via|under|for|where|which|against|over|than)\b)[^.,;\n]){0,45}|[A-Za-z][A-Za-z0-9-]+\s+(?:benchmark|dataset|corpus|suite|task|split|test\s+set|validation\s+set)s?\b", re.I)
_NON_BENCH_ALLOW = frozenset("fp32 fp16 bf16 tf32 int8 int4 latex bibtex pytorch tensorflow numpy scipy triton cuda flexattention flashattention rope alibi softrms rmsnorm layernorm groupnorm batchnorm swiglu gelu relu silu adamw lora cot ieee gpu tpu cpu vram sram hbm sdpa ddp kv mhz ghz gib mib kib hz db pp ms px ns oom sft rlhf dpo ppo mlp cnn rnn lstm gru gnn vit dit vae gan llm llms vlm lm lms nlp cv rl qa ir asr mt nll ppl psnr ssim macs flops gmacs gflops iso-flop iso-tok top-1 top-5 stage-1 stage-2 bank-1 bank-2 clock-1 clock-2 clock-3 seed-42 q1 q2 q3 q4 lm-eval xla t4 l4 a100 h100 v100 rtx".split())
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


def _strip_table_caption_defs(text: str) -> str:
    """Exempt concise table header abbreviation/symbol definitions (X: ..., X = ..., (X), arrows) from CAPTION-DENSE."""
    def _safe(m: re.Match[str]) -> str:
        return m.group(0) if _CAP_HARD_SHORTHAND_RE.search(m.group(0)) else " "
    def _safe_gloss(m: re.Match[str]) -> str:
        g = m.group(2)
        return m.group(0) if (_CAP_HARD_SHORTHAND_RE.search(g) or len(_CAP_NUM_RE.findall(g)) >= 2) else m.group(1)
    return _TAB_DEF_INLINE_RE.sub(_safe, _TAB_DEF_GLOSS_RE.sub(_safe_gloss, _TAB_DEF_PAREN_RE.sub(_safe, text)))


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
    tab_spans = [(tm.start(), tm.end()) for tm in _TABLE_SPAN_RE.finditer(tex)]
    out: list[tuple[int, str, bool, bool]] = []
    for m in _CAPTION_START_RE.finditer(tex):
        depth, pos = 1, m.end()
        while pos < len(tex) and depth > 0:
            if tex[pos] == "\\":
                pos += 2; continue
            depth += (1 if tex[pos] == "{" else (-1 if tex[pos] == "}" else 0)); pos += 1
        is_table = any(a <= m.start() < b for a, b in tab_spans)
        if not is_table and depth != 0:
            pre = tex[: m.start()]
            is_table = pre.rfind("\\begin{table") > max(pre.rfind("\\end{table"), pre.rfind("\\begin{figure"))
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
    s = re.sub(r"(?<![A-Za-z0-9_.])\d+\s*\^\s*\{?\s*\d+\s*\}?", " 1 ", _SCI_NOT_RE.sub(" 1 ", s))
    s = _THOUSANDS_RE.sub(lambda m: m.group(1).replace(",", ""), s)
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
    plain_n = _PROSE_RANGE_RE.sub(r"\1", _BENIGN_NUM_ID_RE.sub(" ", plain))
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
        emit("NARR-TABLE-RECITATION", f"{rel}: {len(recited)} prose sentence(s) repeat >=4 verbatim table decimals (up to {len(worst)}: {', '.join(worst[:6])}); Main Prose owns causal claim + 1-2 anchors, Main Table owns primary comparison (<=1 metric/cell), Appendix owns full grids")
    reasons = ([f"single sentence packs {extreme} numbers"] if extreme >= 12 else ([f"{stuffed} number-stuffed sentences"] if stuffed >= 2 else []))
    if prose_units >= 150 and ((num_d >= 16.0 and par_d >= 3.5) or num_d >= 19.0): reasons.append(f"{num_d:.1f} nums & {par_d:.1f} parens / 100 words")
    if reasons: emit("NARR-PROSE-NUM-STUFF", f"{rel}: prose numeric/parenthetical clutter ({'; '.join(reasons)}); Main Prose owns causal claim + 1-2 anchors; route full SD/min/CI/hardware grids to Appendix and primary comparison to Main Table")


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

    clean_files = [(rel, latex_text.strip_tex_comments(t)) for rel, t in file_texts]
    combined_clean = "\n\n".join(c for _, c in clean_files)
    table_decs = {d for m in _TABLE_ENV_RE.finditer(combined_clean) for d in _signed_decs(m.group(0))}
    body_map, app_rels, main_cuts = _collect_appendix_state(file_texts)
    raw_by_norm = {_norm_rel_tex(r): c for r, c in clean_files}
    main_chunks = [(_APPENDIX_RE.split(c, 1)[0] if _APPENDIX_RE.search(c) else c) for r, c in clean_files if _norm_rel_tex(r) not in app_rels]
    main_body = "\n\n".join(main_chunks)
    app_chunks = [c for r, c in clean_files if _norm_rel_tex(r) in app_rels] + [_APPENDIX_RE.split(c, 1)[1] for r, c in clean_files if _norm_rel_tex(r) not in app_rels and _APPENDIX_RE.search(c)]
    ordered_clean = main_body + ("\n\n\\appendix\n\n" + "\n\n".join(app_chunks) if app_chunks else "")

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
        rk = _norm_rel_tex(rel)
        app_m = _APPENDIX_RE.search(clean)
        app_pos = 0 if rk in app_rels else (app_m.start() if app_m else len(clean))
        for pos, body, unclosed, is_table in _extract_captions(clean):
            ln = clean.count("\n", 0, pos) + 1
            if unclosed or len(body) > 1200 or re.search(r"\\section\b|\\end\{(?:figure|table)\*?\}", body):
                _emit(errors, "LEAK-RUNAWAY-CAPTION", f"{rel}:{ln}: caption unclosed, >1200 chars, or swallows section/float end")
            else:
                cap_no_panel = _PANEL_PAREN_RE.sub(" ", latex_text.latex_to_text(latex_text.strip_cites(body)))
                cap_eval = _strip_table_caption_defs(cap_no_panel) if is_table else cap_no_panel
                en_words = len(re.findall(r"[A-Za-z0-9][A-Za-z0-9_'-]*", cap_eval))
                han_chars = len(re.findall(r"[\u4e00-\u9fff]", cap_eval))
                paren_cnt, num_cnt = len(_CAP_PAREN_RE.findall(cap_eval)), len(_CAP_NUM_RE.findall(cap_eval))
                body_eff = _strip_table_caption_defs(_PANEL_PAREN_RE.sub(" ", body)) if is_table else body
                jargon_hits = [] if pos >= app_pos else _CAP_JARGON_RE.findall(body_eff)
                is_soup = (
                    en_words > 135 or han_chars > 240 or paren_cnt >= 6
                    or (not is_table and num_cnt >= 10 and en_words > 35)
                    or (en_words > 85 and (paren_cnt >= 4 or (not is_table and num_cnt >= 6)))
                )
                if is_soup:
                    _emit(errors, "CAPTION-UNREADABLE-SOUP", f"{rel}:{ln}: unreadable caption ({en_words}w/{han_chars}zh, {paren_cnt} parens, {num_cnt} nums); keep main captions <=120w clean prose (secondary <=60w, <=3 non-panel parens) and never recite plotted numbers or shorthand")
                elif en_words > 120 or han_chars > 220 or paren_cnt >= 4 or (not is_table and num_cnt >= 6) or jargon_hits:
                    why = [x for cond, x in ((en_words > 120 or han_chars > 220, f"{en_words}w/{han_chars}zh"), (paren_cnt >= 4, f"{paren_cnt} parens"), (not is_table and num_cnt >= 6, f"{num_cnt} nums"), (bool(jargon_hits), f"shorthand={jargon_hits[:3]}")) if cond]
                    _emit(warnings, "CAPTION-DENSE", f"{rel}:{ln}: dense caption ({', '.join(why)}); tighten to crisp takeaway (<=60w secondary; <=120w hero; concise table header defs exempt; route hardware/SD specs to Appendix)")
            for bad, canon in deprecated_terms:
                if re.search(rf"(?<![A-Za-z0-9_-]){re.escape(bad)}(?![A-Za-z0-9_-])", body):
                    _emit(errors, "CONCEPT-FIG-TEXT-DRIFT", f"{rel}:{ln}: caption uses stale term {bad!r} instead of canonical {canon!r}")

    # 2. Structural spine: unreferenced main-body floats (error) & late refs (warning), strictly in main_body coordinates
    main_refs: dict[str, int] = {}
    for m in _REF_KEYS_RE.finditer(main_body):
        for k in (x.strip() for x in m.group(1).split(",")):
            if k and k not in main_refs:
                main_refs[k] = m.start()

    sec_offsets = [m.start() for m in _SECTION_RE.finditer(main_body)]

    def _sec_idx(pos: int) -> int:
        return sum(1 for s in sec_offsets if s <= pos)

    for m in _FLOAT_LABEL_RE.finditer(main_body):
        lbl = m.group(1).strip()
        if lbl not in main_refs:
            _emit(errors, "SPINE-FLOAT-UNREFERENCED", f"main-body float \\label{{{lbl}}} is never referenced in main text")
        else:
            ref_pos = main_refs[lbl]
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

        # Inline-math soup in main-body non-theory DL prose (appendix theory excluded)
        if _rk not in app_rels:
            raw_im = body_map.get(_rk, clean)
            if (mc := main_cuts.get(_rk)) is not None:
                raw_im = raw_im[:mc]
            raw_im = _APPENDIX_RE.split(re.sub(r"\\begin\{appendices\}.*?\\end\{appendices\}", " ", raw_im, flags=re.S), maxsplit=1)[0]
            math_prose = re.sub(r"(?<!\\)\\\[[\s\S]*?(?<!\\)\\\]|\\caption(?:\[[^\]]*\])?\{[^{}]*\}", " ", _THEORY_ENV_RE.sub(" ", _TABLE_ENV_RE.sub(" ", raw_im)))
            math_prose = re.sub(r"^\s*\\(?:(?:sub)*section\*?|paragraph\*?|label)\b[^\n]*$", "", math_prose, flags=re.M)
            heavy6_sents = long_eq_sents = math_wall_paras = 0
            for para in re.split(r"\n\s*\n", math_prose):
                p = para.strip()
                if len(p) < 160 or p.startswith("\\begin{"):
                    continue
                sents = [s.strip() for s in re.split(r"(?<=[.!?。！？])\s+", p) if len(s) >= 24]
                heavy3 = 0
                for s in sents:
                    ms = [m.group(1) if m.group(1) is not None else m.group(2) for m in _INLINE_MATH_RE.finditer(s)]
                    heavy6_sents += int(len(ms) >= 6)
                    long_eq_sents += int(any(len(m) >= 48 and _INLINE_EQ_OP_RE.search(m) for m in ms))
                    heavy3 += int(len(ms) >= 3)
                math_wall_paras += int(len(sents) >= 3 and heavy3 >= 3 and (heavy3 / len(sents)) >= 0.65)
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

    # 4a. Document-wide Abstract hygiene (survives `\input{}` splits)
    if abs_m := _ABS_RE.search(combined_clean):
        abs_inner = re.sub(r"\\(?:input|include)\s*\{([^}]+)\}", lambda m: raw_by_norm.get(_norm_rel_tex(m.group(1)), m.group(0)), abs_m.group(1))
        abs_raw = latex_text.strip_cites(abs_inner)
        if _ABS_CI_RE.search(_UNIT_RANGE_RE.sub("[RANGE]", abs_raw)):
            _emit(warnings, "NARR-ABS-CI", "abstract: raw CI interval in Abstract (keep headline anchor in Abstract, full CI in Results)")
        if _ABS_PVAL_RE.search(abs_raw):
            _emit(warnings, "NARR-ABS-PVAL", "abstract: raw p-value in Abstract (report effect size in Abstract, test stats in Results)")
        if _DEC4_RE.search(abs_raw):
            _emit(warnings, "NARR-ABS-4DEC", "abstract: 4-decimal numeral in Abstract (use concise rounded anchors)")
        abs_plain = latex_text.latex_to_text(abs_raw)
        abs_en_w, abs_zh_c = len(re.findall(r"[A-Za-z0-9][A-Za-z0-9_'-]*", abs_plain)), len(re.findall(r"[\u4e00-\u9fff]", abs_plain))
        if abs_en_w > 250 or abs_zh_c > 380:
            _emit(warnings, "NARR-ABSTRACT-OVERLONG", f"abstract: Abstract is {abs_en_w}w/{abs_zh_c}zh (>250w/380zh venue ceiling); compress toward 150-200 words")
        elif _TWO_COL_RE.search(combined_clean) and abs_en_w > 200:
            _emit(warnings, "NARR-ABS-2COL-LONG", f"abstract: 2-column Abstract is {abs_en_w}w (>200w target); trim bookkeeping/secondary numbers to <=200w while keeping 4-beat zero-math flow")
    rds_paper_front_read.check_front_door_readability(
        main_body, lambda c, m: _emit(warnings, c, m), latex_to_text_fn=latex_text.latex_to_text
    )
    for lh in rds_paper_behavior.check_lab_report_register(main_body):
        _emit(warnings, "LAB-REPORT-REGISTER", str(lh.get("message") or "").removeprefix("LAB-REPORT-REGISTER ").strip())

    # 4b. Document-wide AI rhythm, prose tells, Limitations & Related Work advisories
    comb_prose_tex = _strip_tables_and_math(combined_clean)
    comb_prose_plain = latex_text.latex_to_text(re.sub(r"\\(?:ref|cref|Cref|autoref|eqref)\{[^}]+\}\s*\([a-zA-Z0-9]+\)", "REF", comb_prose_tex))
    en_words_all = max(1, len(re.findall(r"[A-Za-z]+", comb_prose_plain)))
    cliche_all, opener_all = _AI_SLOP_EN_CLICHE_RE.findall(comb_prose_plain), len(_AI_SLOP_OPENER_RE.findall(comb_prose_plain))
    dash_safe = re.sub(r"(?<=\d)\s*(?:%|\\\%|k|M|B)?\s*(?:--+|[\u2013\u2014])\s*(?=\d)", " ", _VERBATIM_ENV_RE.sub(" ", _CITE_REF_ALL_RE.sub(" ", comb_prose_tex)))
    emdash_all = len(re.findall(r"(?<!-)-{3}(?!-)|—", dash_safe))
    rhythm_all = [x for cond, x in ((len(cliche_all) >= (2 if en_words_all < 1500 else 3), f"{len(cliche_all)} AI clichés"), (opener_all >= 4 and (opener_all * 1000.0 / en_words_all) >= 2.5, f"{opener_all} formulaic openers ({opener_all * 1000.0 / en_words_all:.1f}/1k words)"), (emdash_all >= 5 and (emdash_all * 1000.0 / en_words_all) >= 3.0, f"{emdash_all} em-dashes ({emdash_all * 1000.0 / en_words_all:.1f}/1k words)")) if cond]
    if rhythm_all:
        _emit(warnings, "NARR-AI-SLOP-RHYTHM", f"manuscript: AI-like prose rhythm ({', '.join(rhythm_all)}); vary openings/trim excess em-dashes (keep -- ranges and compound hyphens)")
    if len(ing_hits := _ING_TAIL_RE.findall(comb_prose_plain)) >= 2:
        _emit(warnings, "NARR-ING-TAIL", f"manuscript: {len(ing_hits)} trailing participial clauses (', demonstrating/highlighting/... that'); state the consequence in a direct finite verb")
    if blog_hits := list(dict.fromkeys(m.group(0) for m in _BLOG_REG_RE.finditer(comb_prose_plain))):
        _emit(warnings, "NARR-BLOG-REGISTER", f"manuscript: blog/lecture phrasing ({', '.join(blog_hits[:4])}); rewrite in direct academic prose")
    if lim_m := re.search(r"\\section\*?(?:\[[^\]]*\])?\{[^}]*limitations[^}]*\}", combined_clean, re.I):
        lim_tail = re.split(r"\\section\*?\b|\\appendix\b|\\bibliography\b|\\end\{document\}", combined_clean[lim_m.end() :], maxsplit=1)[0]
        lim_w = len(re.findall(r"[A-Za-z0-9][A-Za-z0-9_'-]*", latex_text.latex_to_text(latex_text.strip_cites(lim_tail))))
        lim_subs = len(re.findall(r"\\paragraph\*?(?:\[[^\]]*\])?\{|\\noindent\s*\\textbf\{", lim_tail))
        if lim_w > 300 and lim_subs >= 3:
            _emit(warnings, "NARR-LIMIT-KNIFE", f"Limitations: {lim_w}w with {lim_subs} bold subheadings (>300w, >=3 subheadings); consolidate into 1-2 crisp scope paragraphs")
    if rw_m := re.search(r"\\section\*?(?:\[[^\]]*\])?\{[^}]*related\s+work[^}]*\}", combined_clean, re.I):
        rw_tail = re.split(r"\\section\*?\b|\\appendix\b|\\bibliography\b|\\end\{document\}", combined_clean[rw_m.end() :], maxsplit=1)[0]
        rw_sents = [s.replace("_DOT_", ".") for s in re.split(r"(?<=[.!?])\s+", _ABBR_DOT_RE.sub(r"\1_DOT_ ", rw_tail))]
        if bad_rw := [len(set(latex_text.cite_keys(s))) for s in rw_sents if len(set(latex_text.cite_keys(s))) >= 6]:
            _emit(warnings, "NARR-CITE-LAUNDRY", f"Related Work: {len(bad_rw)} sentence(s) pack >=6 distinct citations (max {max(bad_rw)}); group prior work by mechanism instead of laundry-listing")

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
    _check_tables_and_parity(ordered_clean, len(main_body), lambda c, m: _emit(warnings, c, m))
    return {"errors": errors, "warnings": warnings, "checked_files": len(file_texts)}


def _extract_tab_body(tab_raw: str) -> str:
    if not (m := re.search(r"\\begin\{(tabular\*?|tabularx|tabulary|longtable)\}", tab_raw)): return ""
    env = m.group(1)
    pos = latex_text._skip_args(tab_raw, latex_text._skip_options(tab_raw, m.end()), 2 if env in ("tabular*", "tabularx", "tabulary") else 1)
    end_m = re.search(r"\\end\{" + re.escape(env) + r"\}", tab_raw[pos:])
    return tab_raw[pos : pos + end_m.start()] if end_m else tab_raw[pos:]


def _split_tab_hdr_body(tb: str) -> tuple[str, str]:
    if m := re.search(r"\\midrule\b", tb): return tb[: m.start()], tb[m.end() :]
    if (amp := tb.find("&")) >= 0 and (m := re.search(r"\\hline\b", tb[amp:])): return tb[: amp + m.start()], tb[amp + m.end() :]
    return tb, ""


def _tok_initials(tok: str) -> str:
    parts = re.split(r"[-_]", tok)
    return "".join(c for c in parts[0] if c.isupper()) + (f"-{parts[1]}" if len(parts) > 1 and parts[1].isdigit() else "")


def _tok_in_blob(tok: str, blob: str) -> bool:
    if re.search(rf"(?<![a-z0-9]){re.escape(tok.lower())}(?![a-z0-9])", blob.lower()): return True
    init = _tok_initials(tok)
    if len(init) >= 2 and re.search(rf"(?<![A-Za-z0-9]){re.escape(init)}(?![A-Za-z0-9])", blob): return True
    p0 = re.split(r"[-_]", tok)[0]
    return len(p0) >= 6 and bool(re.search(rf"(?<![A-Za-z0-9]){re.escape(p0[:5])}(?![A-Za-z0-9])", blob, re.I))


def _check_tables_and_parity(combined_clean: str, main_end: int, emit: Any) -> None:
    """Advisory table hygiene (resizebox, slash-cram, undefined headers, sparse voids, boilerplate) & exhibit parity."""
    title_toks = {t.lower() for m in re.finditer(r"\\(?:title|icmltitle)\{([^}]*)\}", combined_clean) for t in re.findall(r"[A-Za-z0-9-]+", m.group(1))}
    rb_hits, slash_hits, undef_hits, parsed = [], [], [], []
    cap_sents: dict[str, set[str]] = defaultdict(set)
    tab_meta: dict[str, tuple[str, str, set[str]]] = {}
    first_col_toks: set[str] = set()
    for idx, tm in enumerate(_TABLE_SPAN_RE.finditer(combined_clean), 1):
        tab_raw, in_main = tm.group(0), tm.start() < main_end
        lbl = lm.group(1).strip() if (lm := re.search(r"\\label\{([^}]+)\}", tab_raw)) else f"table#{idx}"
        cap_raw = caps[0][1] if (caps := _extract_captions(tab_raw)) else ""
        cap_plain = latex_text.latex_to_text(latex_text.strip_cites(cap_raw))
        tab_body = _extract_tab_body(tab_raw)
        body_plain = latex_text.latex_to_text(latex_text.strip_cites(tab_body)) if tab_body else ""
        parsed.append((tm.start(), lbl, in_main, tab_raw, cap_raw, cap_plain, tab_body))
        if tab_body:
            _, tb_data = _split_tab_hdr_body(tab_body)
            for row in re.split(r"\\\\", tb_data):
                if "&" in row and not re.match(r"^\s*\\multicolumn\b", row.strip()):
                    first_col_toks.update(t.lower() for t in _BENCH_TOK_RE.findall(latex_text.latex_to_text(row.split("&", 1)[0])))
        tab_meta[lbl] = (cap_plain, body_plain, set())
    ignore_bench = _NON_BENCH_ALLOW | title_toks | first_col_toks
    def _bench_in(s: str) -> list[str]:
        return list(dict.fromkeys(t for t in _BENCH_TOK_RE.findall(s) if t.lower() not in ignore_bench and (not re.fullmatch(r"[A-Za-z]+-\d+[a-z]*", t) or re.fullmatch(r"[A-Z][A-Za-z]+-\d+", t))))
    global_bench: dict[str, set[str]] = defaultdict(set)
    for lbl, (cp, bp, _) in list(tab_meta.items()):
        bt = set(_bench_in(bp))
        tab_meta[lbl] = (cp, bp, bt)
        for t in bt: global_bench[t.lower()].add(lbl)
    for start_pos, lbl, in_main, tab_raw, cap_raw, cap_plain, tab_body in parsed:
        for s in re.split(r"(?<=[.!?])\s+", _ABBR_DOT_RE.sub(r"\1_DOT_ ", cap_plain)):
            if len(ns := re.sub(r"\s+", " ", s.replace("_DOT_", ".")).strip()) >= 40: cap_sents[ns].add(lbl)
        if not tab_body: continue
        tb_hdr, tb_data = _split_tab_hdr_body(tab_body)
        hdr_rows = [r for r in re.split(r"\\\\", tb_hdr) if "&" in r]
        data_rows = [r for r in re.split(r"\\\\", tb_data) if "&" in r and not re.match(r"^\s*\\multicolumn\b", r.strip())]
        ncols = max((r.count("&") + 1 for r in (data_rows or hdr_rows)[:6]), default=0)
        if (rb := re.search(r"\\resizebox\s*\{([^}]+)\}", tab_raw)) and "\\columnwidth" in rb.group(1) and ncols >= 6:
            rb_hits.append((lbl, ncols))
        sh = sum(1 for r in hdr_rows for c in r.split("&") if re.search(r"[A-Za-z0-9}\]]\s*/\s*[A-Za-z0-9\\$\[]", re.sub(r"\\\|[^|]+\\\|\s*/\s*\\\|[^|]+\\\||\b(?:ms|s|tok|MB|GB|samples|iter|px)/(?:img|s|step|token)\b|(?<![A-Za-z])[A-Za-z]/[A-Za-z](?![A-Za-z])", "", c, flags=re.I)))
        sc = sum(1 for r in data_rows for c in r.split("&") if re.search(r"(?:\d+\.\d+|---|\d+\s*(?:%|\\\%|MB|GB|ms|s))\s*/\s*(?:[$+\-−\s]*\d+\.\d+|---|[$+\-−\s]*\d+\s*(?:%|\\\%|MB|GB|ms|s))", c))
        if sh >= 2 or sc >= 4: slash_hits.append(f"{lbl} ({sh} hdr/{sc} cells)")
        if in_main and (voids := sum(1 for r in data_rows for c in r.split("&") if re.fullmatch(r"(?:--|---|—|–|N/?A|\$[-−]\$|-)", re.sub(r"\\(?:toprule|midrule|bottomrule|hline|cmidrule(?:\([^)]*\))?\{[^}]*\}|cline\{[^}]*\}|textbf|textit|emph)\{?|\}|\s+", "", c), re.I))) >= 4:
            emit("TAB-SPARSE-VOID", f"{lbl}: main-body table has {voids} missing (--/N/A) cells; keep Main Table to clean primary comparison and route sparse/incompatible regimes to Appendix")
        hdr_blob = " ".join(hdr_rows + [r for r in re.split(r"\\\\", tb_data) if "\\multicolumn" in r and "\\textit" in r])
        hdr_clean = re.sub(r"\\(?:textbf|textit|emph|text|mathrm|mathit|textsc|multicolumn\{[^}]*\}\{[^}]*\})|[$~{}]|\\(?:up|down)arrow", " ", hdr_blob)
        prec_prose = _TABLE_SPAN_RE.sub(" ", combined_clean[:start_pos]) + "\n" + cap_plain
        cap_inits = {_tok_initials(w).upper() for w in re.findall(r"\b[A-Za-z][A-Za-z0-9-]{3,}\b", cap_plain)}
        cand_u = list(dict.fromkeys(m.group(0).strip("|") for m in re.finditer(r"\|[A-Z]{2,5}\||\b[A-Z][a-z]{2,8}/[A-Z][a-z]{2,8}\b|\b[A-Z]{2,6}(?:-\d+)?\b", hdr_clean)))
        if undef := [t for t in cand_u if t.lower() not in _STD_HDR_ALLOW and t.lower() not in title_toks and t.upper() not in cap_inits and not _tok_in_blob(t, prec_prose)]:
            undef_hits.append(f"{lbl}: {', '.join(undef[:4])}")
        cp, bp, bt = tab_meta[lbl]
        if len(bt) >= 2:
            cap_no_xref = re.sub(r"\([^()]*\\ref\{[^}]+\}[^()]*\)", " ", cap_raw)
            cap_txt = latex_text.latex_to_text(latex_text.strip_cites(cap_no_xref))
            cap_b = [t for t in _bench_in(cap_txt) if not _tok_in_blob(t, bp) and not re.search(rf"\b{re.escape(t)}\s+(?:NLL|PPL|loss|tokens?|shards?|data(?:set)?|corpus|pretraining)\b", cap_txt, re.I)]
            if cap_b: emit("PARITY-CAPTION-COL", f"{lbl}: caption names benchmark/task token(s) absent from table columns/rows: {', '.join(cap_b[:5])}")
    if rb_hits:
        sev = [f"{l} ({n} cols)" for l, n in rb_hits[:4]]
        emit("TAB-RESIZEBOX-CRAM", f"{len(rb_hits)} table(s) cram >=6 cols into \\columnwidth via \\resizebox [severe \\columnwidth >=6 cols: {', '.join(sev)}]; keep Main Table clean (<=1 metric/cell) and route secondary columns to Appendix")
    if slash_hits: emit("TAB-SLASH-CRAM", f"{len(slash_hits)} table(s) cram '/' multi-metrics ({', '.join(slash_hits[:5])}); keep Main Table <=1 metric/cell (no \\resizebox cramming) and route secondary metrics/SD/CI grids to Appendix")
    if undef_hits: emit("TAB-HEADER-UNDEFINED", f"undefined non-standard table header abbreviation(s) ({'; '.join(undef_hits[:5])}); define concisely in table caption (exempt from CAPTION-DENSE) or preceding prose")
    for sent, lbls in sorted(cap_sents.items()):
        if len(lbls) >= 2: emit("TAB-CAPTION-BOILERPLATE", f"identical caption sentence repeated across {len(lbls)} tables ({', '.join(sorted(lbls)[:4])}): {sent[:75]}")
    ms_plain = latex_text.latex_to_text(latex_text.strip_cites(combined_clean))
    ms_tok_counts, ctx_bench = Counter(t.lower() for t in _BENCH_TOK_RE.findall(ms_plain)), {t.lower() for m in _BENCH_CTX_RE.finditer(ms_plain) for t in _bench_in(m.group(0))}
    for sent in re.split(r"(?<=[.!?])\s+", _ABBR_DOT_RE.sub(r"\1_DOT_ ", _TABLE_SPAN_RE.sub(" ", combined_clean))):
        trefs = list(dict.fromkeys(m.group(1).strip() for m in re.finditer(r"\b(?:Table|Tab\.?)\s*~?\\ref\{([^}]+)\}", sent, re.I)))
        if len(trefs) != 1 or trefs[0] not in tab_meta: continue
        tlbl = trefs[0]
        par_m = re.search(rf"\([^()]*\\ref\{{{re.escape(tlbl)}\}}[^()]*\)", sent)
        scope = par_m.group(0) if (par_m and re.sub(r"\([^()]*\)", "", sent).find(f"\\ref{{{tlbl}}}") < 0) else sent
        _, bp, _ = tab_meta[tlbl]
        if not bp: continue
        scope_plain = latex_text.latex_to_text(latex_text.strip_cites(scope.replace("_DOT_", ".")))
        s_bench, scope_cnt = _bench_in(scope_plain), Counter(t.lower() for t in _BENCH_TOK_RE.findall(scope_plain))
        has_in_tab = any(_tok_in_blob(t, bp) for t in s_bench)
        if missing := [t for t in s_bench if not _tok_in_blob(t, bp) and (t.lower() in global_bench or has_in_tab or (ms_tok_counts[t.lower()] > scope_cnt[t.lower()] and (t.lower() in ctx_bench or bool(_BENCH_LEX_RE.search(t)))))]:
            where = [f"{t} (in {next(iter(sorted(global_bench[t.lower()])))})" if t.lower() in global_bench else f"{t} (nowhere in tables)" for t in missing[:4]]
            emit("PARITY-PROSE-TABLE", f"prose citing Table~\\ref{{{tlbl}}} mentions benchmark(s) absent from that table: {', '.join(where)}")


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

    expanded = re.sub(r"\\(?:input|include)\s*\{([^}]+)\}", _repl, masked)
    for idx, blk in enumerate(saved_verbs):
        expanded = expanded.replace(f"\x00VERB{idx}\x00", blk)
    return expanded


_EXCLUDED_SCAN_DIRS = frozenset({".gate_cache", ".gate_backup", "reviews", "review_out", ".git", "build", "dist", "archive"})


def _is_standalone_tikz(raw: str) -> bool:
    return "\\begin{tikzpicture}" in raw and not _SECTION_RE.search(raw) and "\\begin{abstract}" not in raw


def check_paper_dir(paper_dir: Path, *, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    texs = sorted(p for p in paper_dir.rglob("*.tex") if not (_EXCLUDED_SCAN_DIRS & set(p.relative_to(paper_dir).parts)))
    cfg_main = str((cfg or {}).get("main_tex") or (cfg or {}).get("main") or "").strip()
    root_texs = [paper_dir / cfg_main] if (cfg_main and (paper_dir / cfg_main).is_file()) else []
    def _top_roots(allow_zh: bool) -> list[Path]:
        cands = []
        for p in sorted(paper_dir.glob("*.tex")):
            if not allow_zh and p.name.endswith("_zh.tex"): continue
            txt = p.read_text(encoding="utf-8-sig", errors="replace")
            if _is_standalone_tikz(txt): continue
            has_doc, has_inp = "\\begin{document}" in txt, bool(re.search(r"\\(?:input|include)\s*\{", txt))
            if has_doc or has_inp:
                cands.append((0 if has_doc else 1, 0 if p.stem.lower() in {"main", "paper", "manuscript"} else 1, p.name, p))
        return [item[3] for item in sorted(cands)]
    if not root_texs:
        root_texs = _top_roots(allow_zh=False) or _top_roots(allow_zh=True)
    if root_texs:
        seen: set[Path] = set()
        pairs = [(root_texs[0].relative_to(paper_dir).as_posix(), _expand_local_inputs(root_texs[0], seen, root_dir=paper_dir))]
        if not (cfg_main and (paper_dir / cfg_main).is_file()) and len(seen) <= 1:
            for p in texs:
                if p.resolve() in seen or p.name.endswith("_zh.tex") or "sections_zh" in p.relative_to(paper_dir).parts: continue
                txt = p.read_text(encoding="utf-8-sig", errors="replace")
                if "\\begin{document}" not in txt and not _is_standalone_tikz(txt):
                    pairs.append((p.relative_to(paper_dir).as_posix(), txt))
        return check_narrative_texts(pairs, cfg=cfg)
    return check_narrative_texts([(p.relative_to(paper_dir).as_posix(), txt) for p in texs if not _is_standalone_tikz(txt := p.read_text(encoding="utf-8-sig", errors="replace"))], cfg=cfg)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Deterministic manuscript narrative, concept & structural-spine checker.")
    ap.add_argument("paper_dir", type=Path, help="Manuscript directory")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    cfg_p = args.paper_dir / "paper_gate.json"
    res = check_paper_dir(args.paper_dir, cfg=json.loads(cfg_p.read_text(encoding="utf-8-sig")) if cfg_p.is_file() else {})
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(f"NARRATIVE_CHECKS {'PASS' if not res['errors'] else 'FAIL'}: files={res['checked_files']} errors={len(res['errors'])} warnings={len(res['warnings'])}")
        for e in res["errors"]: print(f"  - [ERROR] {e}")
        for w in res["warnings"]: print(f"  - [WARN]  {w}")
    return 1 if res["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
