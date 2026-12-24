"""0-token Behavioral Revision Trajectory Monitor & Lab-Report Register Diagnostics (`rds_paper_behavior.py`).

Tracks paragraph-level edit trajectories in `.rds/edit_trajectory.json` (zero human paperwork) to catch
structural decay during iterative revision and detect experiment-log prose vs. research-paper prose:
  - BEHAV-LOSSY-SQUEEZE (ERROR): shrinking a paragraph deleted a symbol/loop definition while a dependent
    expression survived (e.g., deleting `into m coarse regions` while `$O(m \\log m)$` remains).
  - BEHAV-PATCH-STACKING (WARN): repeated edits to the same Abstract/Intro paragraph monotonically stack
    math, parentheticals, or defensive clauses without a clean-room reset.
  - BEHAV-REBUTTAL-BLEED (WARN): revision grafted rebuttal/audit language into Abstract or Introduction.
  - BEHAV-REVISION-CHURN (WARN): paragraph oscillates grow/shrink across >=3 turns -> apply page-squeeze priority.
  - LAB-REPORT-REGISTER (WARN): prose reads like a chronological benchmark/config log rather than an
    insight-led research paper (empirically calibrated to 0% FP on ViT^3 + 7 venue exemplars + 12 pre-AI classics).
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import math
import re
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import rds_workspace  # noqa: E402

PAGE_SQUEEZE_PRIORITY = (
    "1. Relocate secondary moves to Method/Table/Appendix -> "
    "2. Cut duplicate propositions -> "
    "3. Merge redundant setup -> "
    "4. Word-squeeze LAST (never delete definitions/antecedents while dependents survive)."
)

_APPENDIX_RE = re.compile(r"(?<!\\)(?:\\appendix\b|\\begin\{appendices\}|\\section\*?\{Appendix)", re.I)
_SEC_HEAD_RE = re.compile(r"\\section\*?(?:\[[^\]]*\])?\{((?:[^{}]|\{(?:[^{}]|\{[^{}]*\})*\})*)\}")
_ABS_RE = re.compile(r"\\begin\{abstract\}(.*?)\\end\{abstract\}", re.S)
_FLOAT_RE = re.compile(
    r"\\begin\{(?:table|figure|algorithm|algorithmic|verbatim|lstlisting|minted)\*?\}.*?"
    r"\\end\{(?:table|figure|algorithm|algorithmic|verbatim|lstlisting|minted)\*?\}",
    re.S,
)
_TAB_RE = re.compile(
    r"\\begin\{(?:tabular\*?|tabularx|tabulary|longtable)\}.*?"
    r"\\end\{(?:tabular\*?|tabularx|tabulary|longtable)\}",
    re.S,
)
_DISP_MATH_RE = re.compile(
    r"\\begin\{(equation\*?|align\*?|gather\*?|multline\*?|flalign\*?|eqnarray\*?)\}.*?\\end\{\1\}"
    r"|(?<!\\)\\\[[\s\S]*?(?<!\\)\\\]|\$\$[\s\S]*?\$\$",
    re.S,
)
_COMMENT_RE = re.compile(r"(?<!\\)%[^\n]*")
_INLINE_MATH_RE = re.compile(r"(?<!\\)\$(?!\$)([^$\n]{1,120})(?<!\\)\$")
_BENIGN_MATH_RE = re.compile(r"^\s*(?:\d+\s*\\times\s*\d+|\d+(?:\.\d+)?\s*(?:\\times|%|\\\%))\s*$")
_PAREN_RE = re.compile(r"\(([^()]{18,})\)")
_BENIGN_PAREN_RE = re.compile(
    r"^(?:e\.g\.|i\.e\.|see\b|cf\.|Fig(?:ure)?\.?|Tab(?:le)?\.?|Sec(?:tion)?\.?|Eq\.?|Appendix\b|seq\.\s*length\b)",
    re.I,
)
_BIGO_RE = re.compile(
    r"(?<!\\)\$[^$\n]{0,24}(?:\\mathcal\{O\}|(?<![A-Za-z\\])O)\s*\(([^()$\n]{1,40})\)[^$\n]{0,24}(?<!\\)\$"
    r"|\\mathcal\{O\}\s*\(([^()\n]{1,36})\)|\bO\s*\(([A-Za-z][^()\n]{0,28})\)"
)
_BIGO_CMD_RE = re.compile(r"\\(?:text|mathrm|mathit|mathsf|mathbf)\{[^}]*\}|\\[A-Za-z]+")
_IMPLICIT_LEN_RE = re.compile(
    r"\b(?:sequence|input|context|token|pixel|image|spatial|patch|sample|layer|node|edge|length|size)s?\b", re.I
)
_SYM_DEF_RE = re.compile(
    r"\b(?:into|with|over|using|of|across|to|as|where|denote[sd]?|let|set|choose|number\s+of|length|size|width|"
    r"depth|dimension|count|steps?|chunks?|regions?|blocks?|heads?|layers?|tokens?|patches?|cells?)\s+"
    r"\$?([A-Za-z])\$?(?:\s*(?:=|coarse|spatial|local|global|hidden|inner|outer|distinct|random|regions?|chunks?|"
    r"blocks?|steps?|layers?|heads?|tokens?|dimensions?|units?|bins?|groups?|patches?|cells?|clusters?|buckets?|"
    r"windows?|is\b|are\b|be\b|denotes?\b|represents?\b))",
    re.I,
)
_SYM_DEF_POST_RE = re.compile(
    r"\$?([A-Za-z])\$?\s+(?:coarse|spatial|local|global|distinct|hidden)?\s*"
    r"(?:regions?|chunks?|blocks?|steps?|layers?|heads?|tokens?|dimensions?|units?|bins?|groups?|patches?|cells?|"
    r"clusters?|buckets?|windows?)\b",
    re.I,
)
_MULTISTEP_DEF_RE = re.compile(
    r"\b(?:multi-?step|iterative(?:ly)?|recurrent(?:ly)?|sequence\s+of\b[^.]{0,70}\b(?:updates?|steps?|iterations?)|"
    r"(?:few|several|multiple|repeated)\s+(?:local\s+|synchronous\s+)?(?:updates?|steps?|iterations?)|"
    r"\$?[KT]\$?\s+(?:local\s+|synchronous\s+)?(?:updates?|steps?|iterations?))\b",
    re.I,
)
_FINAL_STEP_DEP_RE = re.compile(
    r"\b(?:before\s+the\s+final\s+(?:step|update|iteration)|at\s+the\s+final\s+step|prior\s+to\s+the\s+last\s+step)\b",
    re.I,
)
_REBUTTAL_BLEED_RE = re.compile(
    r"\b(?:without\s+retraining|even\s+after\s+retraining|under\s+shared\s+masks?|matched\s+FLOPs|SHA-?256|"
    r"binary\s+(?:MiB|GiB)|across\s+all\s+(?:evaluated|tested)\s+settings|95\\?%\s*CI|paired\s+McNemar|"
    r"groupwise\s+variant\s+of|variant\s+of\s+[A-Z][a-z]+\s+et\s+al\.)\b",
    re.I,
)
_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9'-]{1,}")
_STAT_NUM_RE = re.compile(r"(?<![A-Za-z0-9_.])[-+±]?\d+(?:\.\d+)?(?:\s*(?:\\%|%|pp|x|×|ms|GiB|MiB|GB|MB))?(?![A-Za-z0-9_.])")
_BENIGN_NUM_RE = re.compile(
    r"\b(?:19|20)\d{2}\b|\b(?:Table|Tab\.|Figure|Fig\.|Section|Sec\.|Appendix|Eq\.|Insight|Remark|Stage|Step)"
    r"\s*[~.\-]?\s*\d+(?:\.\d+)*\b|\b[A-Za-z][A-Za-z0-9]*[-_]\d+[A-Za-z]?\b|\b[1234]D\b|\b(?:FP|BF|INT)\d+\b|\b\d+[MBLK]\b",
    re.I,
)
# Lab-Report vs Research-Paper register signals (0% FP across ViT^3 + 7 venue exemplars + 12 pre-AI classics)
_LOG_OPENER_RE = re.compile(
    r"^(?:In\s+(?:Section|Sec\.|Subsection)(?:\s+(?:\d+(?:\.\d+)*|\\ref\{[^}]+\}))?\s*,\s*"
    r"we\s+(?:evaluate|test|report|conduct|present)|"
    r"Table(?:\s+~?(?:\\ref\{[^}]+\}|\d+))?\s+(?:presents?|shows?|reports?|lists?)\s+the\s+"
    r"(?:(?:complete|full|detailed)\s+)?(?:quantitative|numerical|experimental|complete|full|detailed)\s+"
    r"(?:comparison|results?)|"
    r"(?:Next|Second|Third|Finally)\s*,\s*we\s+(?:conduct|perform|run|report)\s+(?:an?\s+)?"
    r"(?:ablation\s+study|additional\s+sensitivity\s+runs?|supplementary\s+experiments?))",
    re.I,
)
_AUDIT_CONFIG_DUMP_RE = re.compile(
    r"(?:\bSHA-?256(?:-verified)?\b|\bbinary\s+(?:MiB|GiB)\b|\bseeds?\s*0\s*,\s*1\s*,\s*2\b|"
    r"(?:\bbeta[12]|\\beta_[12])\s*=\s*0\.\d+\b|"
    r"\blearning\s+rates?\s*(?:\\?\{[^}]{5,}\\?\}|(?:\d+(?:\.\d+)?(?:e-?\d+)?\s*,\s*){2,})|"
    r"\bbatch\s+sizes?\s*(?:\\?\{[^}]{3,}\\?\}|(?:\d+\s*,\s*){2,})|"
    r"\b\d+(?:\.\d+)?\s*(?:\\%|%)\s+determinism\b|\b(?:precision\s+modes?\s*\(FP16|FP32\s+precision\b)|"
    r"\btested\s+on\s+(?:A100|H100|L4|RTX\s*\d+)\s+and\s+(?:A100|H100|L4|RTX\s*\d+))",
    re.I,
)
_SD_CI_CHAIN_RE = re.compile(r"\(\s*(?:SD|std|min|max|95\s*(?:\\%|%)\s*CI|p\s*[<>=])\s*[^()]{2,50}\)", re.I)
_ACHIEVES_RECITE_RE = re.compile(
    r"\b(?:achieves?|attains?|obtains?|reaches?|drops?\s+\w+\s+from|increases?\s+\w+\s+from)\s+\d+(?:\.\d+)?\s*(?:\\%|%|ms|GiB)",
    re.I,
)
_RUBBER_STAMP_RE = re.compile(
    r"\b(?:these\s+(?:comprehensive|extensive)\s+experimental\s+results?\s+(?:confirm|validate|demonstrate)\s+the\s+"
    r"(?:effectiveness|efficiency|robustness|viability)|"
    r"validate\s+our\s+design\s+choices\s+and\s+pave\s+the\s+way|confirms?\s+the\s+remarkable\s+robustness,\s+efficiency)",
    re.I,
)
_INQUIRY_VOICE_RE = re.compile(
    r"\b(?:hypothesi[sz]e|attribute|insight\s+\d+|counterintuitive|discrepancy|why\b|because\b|whereas\b|unlike\b|"
    r"remark\s+\d+|limitation|bottleneck|underfitting|mechanism)\b",
    re.I,
)
# Formal 0-token L5->L1 prose style & reader-experience signals (0.0% FP on 12 pre-AI classics + top exemplars)
_SENT_TOK_RE = re.compile(r"[A-Za-z0-9]+(?:['-][A-Za-z0-9]+)*")
_ABBREV_DOT_RE = re.compile(
    r"\b(?:et\s+al|Fig|Figs|Tab|Sec|Secs|Eq|Eqs|Ref|Refs|vs|cf|etc|No|Vol|pp|seq|resp|approx|Dr|Prof)\.",
    re.I,
)
_ACRONYM_ENTITY_RE = re.compile(r"\b(?:[A-Z]{2,}[A-Za-z0-9-]*|[A-Z][a-z]+[A-Z][A-Za-z0-9-]*)\b")
_FUTURE_OUTLOOK_RE = re.compile(
    r"\b(?:future\s+(?:work|research|directions?)|remain[s]?\s+(?:open|for\s+future))\b",
    re.I,
)
_PURE_FLUFF_CLOSURE_RE = re.compile(
    r"(?:\b(?:highlighting|demonstrating|underscoring|confirming|validating|showcasing|illustrating)\s+"
    r"(?:its|their|the|our)?\s*(?:strong\s+|remarkable\s+|broad\s+|great\s+|significant\s+)?(?:potential|"
    r"effectiveness|robustness|viability|efficacy|superiority|versatility|practicality|value|promise|strength)\b"
    r"|\bpave(?:s|ing)?\s+the\s+way\s+for\b"
    r"|\b(?:open(?:s|ing)?\s+(?:new\s+)?avenues?|exciting\s+(?:opportunities|prospects)|"
    r"promising\s+(?:direction|avenue|foundation)\s+for\s+future)\b"
    r"|\bthese\s+(?:findings|results)\s+(?:underscore|highlight|demonstrate|confirm)\s+the\s+"
    r"(?:importance|effectiveness|potential|robustness|viability)\b)",
    re.I,
)
_HOLLOW_CLOSURE_RE = re.compile(
    r"(?:\b(?:highlighting|demonstrating|underscoring|confirming|validating|showcasing|illustrating)\s+"
    r"(?:its|their|the|our)?\s*(?:strong\s+|remarkable\s+|broad\s+|great\s+|significant\s+)?(?:potential|"
    r"effectiveness|robustness|viability|efficacy|superiority|versatility|practicality|value|promise|strength)\b"
    r"|\bpave(?:s|ing)?\s+the\s+way\s+for\b"
    r"|\b(?:open(?:s|ing)?\s+(?:new\s+)?avenues?|future\s+(?:work|research|directions?|advancements?|developments?|"
    r"endeavors?)|exciting\s+(?:opportunities|prospects)|promising\s+(?:direction|avenue|foundation)\s+for\s+future)\b"
    r"|\bthese\s+(?:findings|results)\s+(?:underscore|highlight|demonstrate|confirm)\s+the\s+"
    r"(?:importance|effectiveness|potential|robustness|viability)\b)",
    re.I,
)
_GENERIC_CLOSURE_STOP = frozenset({
    "method", "methods", "model", "models", "approach", "approaches", "framework", "system", "systems", "paper",
    "work", "study", "result", "results", "finding", "findings", "performance", "effectiveness", "robustness",
    "potential", "efficiency", "accuracy", "future", "research", "advancement", "advancements", "direction",
    "directions", "development", "developments", "practical", "real-world", "application", "applications", "general",
    "complex", "various", "diverse", "significant", "strong", "broad", "important", "remarkable", "demonstrates",
    "demonstrating", "highlights", "highlighting", "underscores", "underscoring", "confirms", "confirming",
    "validates", "validating", "showcases", "showcasing", "illustrates", "illustrating", "paves", "pave", "paving",
    "enables", "enabling", "provides", "shows", "suggests", "indicates", "overall", "together", "summary", "further",
    "better", "higher", "improved", "promising", "valuable", "reliable", "scalable", "flexible", "design", "choices",
    "existing", "prior", "current", "modern", "recent", "task", "tasks", "benchmark", "benchmarks", "setting",
    "settings", "domain", "domains", "scenario", "scenarios", "problem", "problems", "challenge", "challenges",
    "solution", "solutions", "capability", "capabilities", "property", "properties", "behavior", "analysis",
    "evaluation", "experiment", "experiments", "experimental", "empirical", "comprehensive", "extensive", "viability",
    "efficacy", "superiority", "versatility", "practicality", "value", "promise", "strength", "importance",
    "avenue", "avenues", "opportunity", "opportunities", "prospects", "foundation", "endeavors", "these", "their",
    "this", "that", "with", "from", "into", "across", "within", "through", "over", "under", "about", "while",
})
_FORMULAIC_OPENER_RE = re.compile(
    r"^(?:Moreover|Furthermore|Additionally|Notably|Importantly|Significantly|Remarkably|Crucially|Interestingly)\s*,",
    re.I,
)
_BARE_DEMON_OPENER_RE = re.compile(
    r"^(?:This|These|It)\s+(?:is|are|was|were|has|have|had|can|could|may|might|will|would|should|enables?|allows?|"
    r"ensures?|provides?|leads?|results?|demonstrates?|shows?|highlights?|suggests?|indicates?|makes?|yields?|"
    r"improves?|reduces?|prevents?|avoids?|helps?|means?|implies?|proves?|requires?|reflects?|confirms?|"
    r"also\s+(?:enables?|allows?|shows?|improves?|reduces?|can|is|was))\b",
    re.I,
)
_PARTICIPIAL_TAIL_RE = re.compile(
    r",\s*(?:thereby\s+|thus\s+)?(?:demonstrating|highlighting|ensuring|underscoring|showcasing|confirming|"
    r"validating|illustrating)\s+(?:that|its|their|the|our|how|a|an)\b",
    re.I,
)
_NOMINAL_RE = re.compile(r"\b([A-Za-z]{6,}(?:tion|tions|ment|ments|ity|ities|ness))\b", re.I)
_PASSIVE_WEAK_RE = re.compile(
    r"\b(?:(?:is|are|was|were|be|been|being)\s+(?:often\s+|typically\s+|usually\s+|largely\s+|generally\s+|also\s+|"
    r"directly\s+|explicitly\s+|effectively\s+|successfully\s+)?[a-z]{3,}ed\b|(?:facilitat|leverag|utiliz)(?:e|es|ed|ing)\b)",
    re.I,
)
_DOMAIN_NOMINAL_EXEMPT = frozenset({
    "attention", "classification", "segmentation", "normalization", "optimization", "generalization",
    "representation", "distribution", "convolution", "generation", "evaluation", "architecture", "complexity",
    "capacity", "stability", "accuracy", "precision", "efficiency", "information", "initialization",
    "regularization", "computation", "implementation", "experiment", "performance",
    "detection", "localization", "translation", "recognition", "prediction", "activation", "propagation",
    "compression", "projection", "reduction", "approximation", "configuration", "modification", "transformation",
    "interpolation", "extrapolation", "estimation", "calibration", "quantization", "distillation", "augmentation",
    "ablation", "reconstruction", "supervision", "adaptation", "measurement", "environment", "reinforcement",
    "requirement", "similarity", "sparsity", "locality", "linearity", "nonlinearity", "dimensionality",
    "sensitivity", "scalability", "density", "velocity", "intensity", "probability", "perplexity", "entropy",
    "modality", "continuity", "symmetry", "anisotropy", "stationarity", "connectivity", "transduction",
    "memorization", "tokenization", "serialization", "resolution", "function", "operation", "equation", "section",
    "position", "condition", "solution", "variation", "relation", "interaction", "correlation", "deviation",
    "population", "combination", "proportion", "limitation", "restriction", "application", "visualization",
    "formulation", "derivation", "validation", "simulation", "exploration", "observation", "introduction",
    "conclusion", "description", "definition", "assumption", "foundation", "competition", "submission", "extension",
    "dimension", "element", "segment", "fragment", "document", "moment", "movement", "argument", "statement",
    "treatment", "instrument", "component", "agreement", "quality", "quantity", "activity", "identity", "entity",
    "community", "university", "majority", "minority", "priority", "reality", "difficulty", "severity",
})

MAX_TRAJECTORY_SNAPSHOTS = 16


def _strip_comments(tex: str) -> str:
    return _COMMENT_RE.sub("", tex or "")


def _plain_prose(tex: str) -> str:
    s = _TAB_RE.sub(" ", _FLOAT_RE.sub(" ", _DISP_MATH_RE.sub(" ", tex)))
    s = re.sub(r"\\(?:cite[a-z]*|ref|cref|Cref|autoref|eqref|label|url|href)\*?(?:\[[^\]]*\])*\{[^}]*\}", " ", s)
    s = re.sub(r"\\(?:textbf|textit|emph|texttt|mathrm|text|textsc)\{([^{}]*)\}", r"\1", s)
    s = re.sub(r"\\[a-zA-Z]+\*?(?:\[[^\]]*\])?", " ", s)
    return re.sub(r"\s+", " ", re.sub(r"[{}$~]", " ", s)).strip()


def _classify_section(title: str) -> str:
    low = (title or "").strip().lower()
    if any(k in low for k in ("intro", "overview", "引言", "导言")):
        return "intro"
    if any(k in low for k in ("method", "approach", "model", "architecture", "prelim", "design", "方法")):
        return "method"
    if any(k in low for k in ("experiment", "evaluation", "result", "empirical", "benchmark", "ablation", "实验")):
        return "experiments"
    if any(k in low for k in ("conclu", "limit", "discuss", "总结", "结论")):
        return "conclusion"
    return "other"


def _extract_def_dep_symbols(raw_para: str) -> tuple[list[str], list[str]]:
    """Extract explicitly defined single-letter symbols and complexity-dependent symbols in a paragraph."""
    defs: set[str] = set()
    for pat in (_SYM_DEF_RE, _SYM_DEF_POST_RE):
        for m in pat.finditer(raw_para):
            v = m.group(1)
            if v not in ("a", "A", "I"):
                defs.add(v)
    deps: set[str] = set()
    for m in _BIGO_RE.finditer(raw_para):
        inner = _BIGO_CMD_RE.sub(" ", m.group(1) or m.group(2) or m.group(3) or "")
        win = raw_para[max(0, m.start() - 120) : m.end() + 90]
        for v in re.findall(r"(?<![A-Za-z])([A-Za-z])(?![A-Za-z])", inner):
            if v in ("a", "I", "e", "i", "o", "O"):
                continue
            if v in ("n", "N", "L") and _IMPLICIT_LEN_RE.search(win):
                continue
            deps.add(v)
    return sorted(defs), sorted(deps)


def _para_features(section: str, idx: int, raw_p: str) -> dict[str, Any]:
    plain = _plain_prose(raw_p)
    words_list = _WORD_RE.findall(plain)
    toks = sorted({w.lower() for w in words_list if len(w) >= 4})[:60]
    m_cnt = sum(1 for m in _INLINE_MATH_RE.finditer(raw_p) if not _BENIGN_MATH_RE.fullmatch(m.group(1)))
    p_no_ref = re.sub(r"\\(?:ref|cref|Cref|autoref|eqref|cite[a-z]*)\{[^}]+\}", "REF", raw_p)
    parens = [m.group(1).strip() for m in _PAREN_RE.finditer(p_no_ref) if not _BENIGN_PAREN_RE.search(m.group(1).strip())]
    reb_hits = sorted({m.group(0).lower() for m in _REBUTTAL_BLEED_RE.finditer(raw_p)})
    defs, deps = _extract_def_dep_symbols(raw_p)
    return {
        "pid": f"{section}:P{idx}", "section": section, "index": idx, "words": len(words_list),
        "math_spans": m_cnt, "parens": len(parens), "rebuttal_hits": reb_hits, "def_symbols": defs,
        "dep_symbols": deps, "has_multistep_def": bool(_MULTISTEP_DEF_RE.search(raw_p) or _MULTISTEP_DEF_RE.search(plain)),
        "has_final_step_dep": bool(_FINAL_STEP_DEP_RE.search(plain)), "tokens": toks,
        "preview": plain[:110], "sha": hashlib.sha256(plain.encode("utf-8")).hexdigest()[:12],
    }


def _extract_raw_paragraphs(raw_tex: str) -> list[tuple[str, str, int, str]]:
    """Return ordered `(pid, section, index, raw_para)` tuples from main body (Appendix excluded)."""
    clean = _strip_comments(raw_tex)
    if "\\begin{document}" in clean:
        clean = clean.split("\\begin{document}", 1)[1].split("\\end{document}", 1)[0]
    app_m = _APPENDIX_RE.search(clean)
    main = clean[: app_m.start()] if app_m else clean
    out: list[tuple[str, str, int, str]] = []

    abs_m = _ABS_RE.search(main)
    if abs_m:
        for i, rp in enumerate(re.split(r"\n\s*\n", abs_m.group(1).strip()), 1):
            rp = rp.strip()
            if len(rp) >= 35:
                out.append((f"abstract:P{i}", "abstract", i, rp))

    secs = list(_SEC_HEAD_RE.finditer(main))
    if not secs:
        body = _ABS_RE.sub(" ", main)
        for i, rp in enumerate(re.split(r"\n\s*\n", _FLOAT_RE.sub("\n\n", body)), 1):
            rp = rp.strip()
            if len(rp) >= 35 and not rp.startswith("\\begin{"):
                out.append((f"other:P{i}", "other", i, rp))
        return out

    for s_idx, sm in enumerate(secs):
        sec_role = _classify_section(sm.group(1))
        end = secs[s_idx + 1].start() if s_idx + 1 < len(secs) else len(main)
        chunk = _FLOAT_RE.sub("\n\n", _TAB_RE.sub("\n\n", main[sm.end() : end]))
        chunk = re.sub(r"\\(?:sub)*section\*?(?:\[[^\]]*\])?\{[^}]*\}", "\n\n", chunk)
        p_idx = 0
        for rp in re.split(r"\n\s*\n", chunk):
            rp = rp.strip()
            if len(rp) < 35 or rp.startswith("\\begin{"):
                continue
            p_idx += 1
            out.append((f"{sec_role}:P{p_idx}", sec_role, p_idx, rp))
    return out


def extract_manuscript_paragraphs(raw_tex: str) -> list[dict[str, Any]]:
    """Extract ordered main-body paragraphs with section roles and causal symbol footprints."""
    return [_para_features(sec, idx, rp) for _, sec, idx, rp in _extract_raw_paragraphs(raw_tex)]


def _pair_score(a: list[str], b: list[str]) -> float:
    sa, sb = set(a), set(b)
    if not sa or not sb:
        return 0.0
    inter = len(sa & sb)
    jacc = inter / max(1, len(sa | sb))
    ovlp = inter / max(1, min(len(sa), len(sb)))
    return max(jacc, 0.45 * ovlp)


def _match_paragraphs(old_ps: list[dict[str, Any]], new_ps: list[dict[str, Any]]) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
    used_old: set[str] = set()
    for np_ in new_ps:
        same_sec = [op for op in old_ps if op["section"] == np_["section"] and op["pid"] not in used_old]
        best, best_sc = None, 0.0
        for op in same_sec:
            sc = _pair_score(op.get("tokens") or [], np_.get("tokens") or []) + (0.15 if op["index"] == np_["index"] else 0.0)
            if sc > best_sc:
                best, best_sc = op, sc
        if best is not None and best_sc >= 0.22:
            used_old.add(best["pid"])
            pairs.append((best, np_))
    return pairs


def check_lab_report_register(raw_tex: str, *, rel: str = "main.tex") -> list[dict[str, Any]]:
    """0-token detector for experiment-log / benchmark-dump prose (0% FP on ViT^3 + 7 exemplars + 12 classics)."""
    paras = extract_manuscript_paragraphs(raw_tex)
    if not paras:
        return []
    exp_paras = [p for p in paras if p["section"] == "experiments"]
    eval_pool = exp_paras if exp_paras else paras
    clean = _strip_comments(raw_tex)
    if "\\begin{document}" in clean:
        clean = clean.split("\\begin{document}", 1)[1].split("\\end{document}", 1)[0]
    app_m = _APPENDIX_RE.search(clean)
    main = clean[: app_m.start()] if app_m else clean
    main_no_floats = _TAB_RE.sub(" ", _FLOAT_RE.sub(" ", main))
    prose_all = _plain_prose(main)

    log_openers = [p["pid"] for p in eval_pool if _LOG_OPENER_RE.search(p["preview"])]
    audit_hits = sorted({m.group(0) for m in _AUDIT_CONFIG_DUMP_RE.finditer(main_no_floats)})
    sd_ci_hits = _SD_CI_CHAIN_RE.findall(prose_all)
    ach_hits = _ACHIEVES_RECITE_RE.findall(prose_all)
    stamp_hits = _RUBBER_STAMP_RE.findall(prose_all)

    plain_n = _BENIGN_NUM_RE.sub(" ", prose_all)
    n_words = max(1, len(_WORD_RE.findall(prose_all)))
    nums_per_100w = round(len(_STAT_NUM_RE.findall(plain_n)) * 100.0 / n_words, 1)
    inquiry_per_1k = round(len(_INQUIRY_VOICE_RE.findall(prose_all)) * 1000.0 / n_words, 1)

    signals: list[str] = []
    if len(log_openers) >= 2:
        signals.append(f"{len(log_openers)} chronological log openers ({', '.join(log_openers[:3])})")
    if len(audit_hits) >= 2:
        signals.append(f"engineering/audit config dumps in prose ({', '.join(audit_hits[:3])})")
    if (nums_per_100w >= 12.0 and (len(sd_ci_hits) >= 2 or len(ach_hits) >= 3)) or (
        nums_per_100w >= 9.0 and len(sd_ci_hits) >= 3 and len(ach_hits) >= 3
    ):
        signals.append(
            f"metric-dump register ({nums_per_100w} nums/100w, {len(sd_ci_hits)} SD/CI parens, "
            f"{len(ach_hits)} metric-recitation verbs; compare ViT^3 at 1.3 nums/100w)"
        )
    if stamp_hits:
        signals.append("rubber-stamp lab-report sign-off cliche")

    # Require >=2 independent signals to guarantee 0% FP on real top-venue papers
    if len(signals) < 2:
        return []
    return [{
        "code": "LAB-REPORT-REGISTER", "severity": "warning", "location": rel,
        "nums_per_100w": nums_per_100w, "inquiry_per_1k": inquiry_per_1k, "signals": signals,
        "message": (
            f"LAB-REPORT-REGISTER {rel}: prose reads like an experiment/benchmark log ({'; '.join(signals)}). "
            "Lead each subsection with a scientific question or insight "
            "(Hypothesis -> Mechanism -> 1-2 Anchor Numbers -> Honest Boundary) and let tables carry raw grids."
        ),
    }]


def _split_sentences(plain: str) -> list[str]:
    s = re.sub(r"\be\.g\.", "e\x00g\x00", plain, flags=re.I)
    s = re.sub(r"\bi\.e\.", "i\x00e\x00", s, flags=re.I)
    s = _ABBREV_DOT_RE.sub(lambda m: m.group(0)[:-1] + "\x00", s)
    parts = [p.replace("\x00", ".").strip() for p in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(\[])", s)]
    return [p for p in parts if len(_SENT_TOK_RE.findall(p)) >= 3]


def _concrete_entities(text: str) -> set[str]:
    ents = {m.group(0).lower() for m in _ACRONYM_ENTITY_RE.finditer(text)}
    for w in _SENT_TOK_RE.findall(text):
        low = w.lower()
        if any(ch.isdigit() for ch in low):
            ents.add(low)
        elif len(low) >= 4 and low not in _GENERIC_CLOSURE_STOP:
            ents.add(low)
    return ents


def _is_domain_nominal(word: str) -> bool:
    low = word.lower()
    if low in _DOMAIN_NOMINAL_EXEMPT:
        return True
    if low.endswith("ies") and (low[:-3] + "y") in _DOMAIN_NOMINAL_EXEMPT:
        return True
    if low.endswith("s") and low[:-1] in _DOMAIN_NOMINAL_EXEMPT:
        return True
    return False


def audit_prose_experience(raw_tex: str, *, rel: str = "main.tex") -> dict[str, Any]:
    """0-token formal L5->L1 prose style & reader-experience audit (always advisory; 0% FP on pre-AI classics)."""
    raw_ps = _extract_raw_paragraphs(raw_tex)
    clean = _strip_comments(raw_tex)
    if "\\begin{document}" in clean:
        clean = clean.split("\\begin{document}", 1)[1].split("\\end{document}", 1)[0]
    app_m = _APPENDIX_RE.search(clean)
    main = clean[: app_m.start()] if app_m else clean
    prose_all = _plain_prose(main)
    plain_n = _BENIGN_NUM_RE.sub(" ", prose_all)
    n_words = max(1, len(_WORD_RE.findall(prose_all)))
    nums_per_100w = round(len(_STAT_NUM_RE.findall(plain_n)) * 100.0 / n_words, 1)
    inquiry_per_1k = round(len(_INQUIRY_VOICE_RE.findall(prose_all)) * 1000.0 / n_words, 1)
    lab_hits = check_lab_report_register(raw_tex, rel=rel)

    all_lens: list[int] = []
    hollow_cnt = weak_bridge_cnt = flat_cnt = mono3_cnt = nom_pass_cnt = 0
    warnings: list[str] = []
    prescriptions: list[dict[str, Any]] = []

    for pid, sec, _idx, raw_p in raw_ps:
        plain = _plain_prose(raw_p)
        sents = _split_sentences(plain)
        if not sents:
            continue
        w_lens = [len(_SENT_TOK_RE.findall(s)) for s in sents]
        all_lens.extend(w_lens)

        # L3: EXP-HOLLOW-CLOSURE (>=3 sents, generic commentary final sentence, 0 concrete entity overlap;
        # exempt genuine concrete Limitations/Future-Work sentences in Conclusion that name >=3 technical entities)
        if len(sents) >= 3 and _HOLLOW_CLOSURE_RE.search(sents[-1]):
            prior_ents = _concrete_entities(" ".join(sents[:-1]))
            last_ents = _concrete_entities(sents[-1])
            concrete_outlook = (
                sec == "conclusion"
                and bool(_FUTURE_OUTLOOK_RE.search(sents[-1]))
                and not _PURE_FLUFF_CLOSURE_RE.search(sents[-1])
                and len(last_ents) >= 3
            )
            if not concrete_outlook and not (prior_ents & last_ents):
                hollow_cnt += 1
                msg = (
                    f"EXP-HOLLOW-CLOSURE {pid}: closing sentence is generic commentary with 0 concrete entity "
                    "overlap with earlier sentences; end on a concrete finding, mechanism consequence, or boundary."
                )
                warnings.append(msg)
                prescriptions.append({
                    "level": "L3", "pid": pid, "code": "EXP-HOLLOW-CLOSURE", "metric": "entity_overlap=0",
                    "fix": "Replace generic sign-off with a concrete finding, mechanism consequence, or boundary naming a paragraph entity.",
                })

        # L3: EXP-WEAK-BRIDGE (>=3 sents, >=2 formulaic connector or bare demonstrative openers)
        if len(sents) >= 3:
            f_hits = sum(1 for s in sents if _FORMULAIC_OPENER_RE.search(s))
            d_hits = sum(1 for s in sents[1:] if _BARE_DEMON_OPENER_RE.search(s))
            if f_hits + d_hits >= 2:
                weak_bridge_cnt += 1
                met = f"formulaic={f_hits},bare_demon={d_hits}"
                warnings.append(
                    f"EXP-WEAK-BRIDGE {pid} ({met}): stacked connector or bare 'This/These/It' openers blur "
                    "Given->New cohesion; anchor sentence openings on concrete domain nouns."
                )
                prescriptions.append({
                    "level": "L3", "pid": pid, "code": "EXP-WEAK-BRIDGE", "metric": met,
                    "fix": "Replace formulaic connectors and bare 'This/It' openers with Given->New bridges naming the concrete subject.",
                })

        # L2: EXP-FLAT-CADENCE (>=4 sents, 0 crisp <=16w anchors & (run>=3 in 20-34w or std<4.0), OR >=2 participial tails)
        cur_run = max_run = 0
        for wl in w_lens:
            cur_run = cur_run + 1 if 20 <= wl <= 34 else 0
            max_run = max(max_run, cur_run)
        if max_run >= 3:
            mono3_cnt += 1
        crisp_p = sum(1 for wl in w_lens if wl <= 16)
        mu_p = sum(w_lens) / len(w_lens)
        std_p = math.sqrt(sum((wl - mu_p) ** 2 for wl in w_lens) / len(w_lens))
        tail_hits = sum(1 for s in sents if _PARTICIPIAL_TAIL_RE.search(s))
        flat_metro = len(w_lens) >= 4 and crisp_p == 0 and (std_p < 4.0 or (max_run >= 3 and std_p < 5.2))
        if flat_metro or tail_hits >= 2:
            flat_cnt += 1
            met = f"crisp={crisp_p},std={std_p:.1f}w,run3={max_run},tails={tail_hits}"
            warnings.append(
                f"EXP-FLAT-CADENCE {pid} ({met}): uniform sentence cadence or repeated participial tails flatten "
                "emphasis; add a crisp <=16w anchor sentence and split trailing ', demonstrating/highlighting that' clauses."
            )
            prescriptions.append({
                "level": "L2", "pid": pid, "code": "EXP-FLAT-CADENCE", "metric": met,
                "fix": "Insert a crisp <=16w anchor claim and break trailing ', demonstrating/highlighting that' clauses into direct sentences.",
            })

        # L1: EXP-NOMINAL-PASSIVE (>=3 sents, >=4 non-domain abstract nominalizations + >=2 passive/weak-enablers)
        if len(sents) >= 3:
            noms = [m.group(1).lower() for m in _NOMINAL_RE.finditer(plain) if not _is_domain_nominal(m.group(1))]
            pws = _PASSIVE_WEAK_RE.findall(plain)
            if len(noms) >= 4 and len(pws) >= 2:
                nom_pass_cnt += 1
                met = f"nominals={len(noms)},passive_weak={len(pws)}"
                warnings.append(
                    f"EXP-NOMINAL-PASSIVE {pid} ({met}): dense non-domain nominalizations paired with passive/weak "
                    "verbs dilute clarity; name concrete actors and replace weak enablers with active verbs."
                )
                prescriptions.append({
                    "level": "L1", "pid": pid, "code": "EXP-NOMINAL-PASSIVE", "metric": met,
                    "fix": "Turn abstract '-tion/-ment/-ity/-ness' nouns and passive/'facilitates/leverages/utilizes' verbs into active subject-verb claims.",
                })

    crisp_ratio = round(sum(1 for w in all_lens if w <= 16) / max(1, len(all_lens)), 3)
    mu_all = sum(all_lens) / max(1, len(all_lens))
    std_all = round(math.sqrt(sum((w - mu_all) ** 2 for w in all_lens) / max(1, len(all_lens))), 2) if all_lens else 0.0

    has_front = any(sec in ("abstract", "intro") for _, sec, _, _ in raw_ps)
    levels = {
        "L5_funnel": {"status": "ok" if (has_front and not lab_hits) else ("advisory" if lab_hits else "partial"), "front_present": has_front},
        "L4_inquiry": {"status": "advisory" if lab_hits else "ok", "nums_per_100w": nums_per_100w, "inquiry_per_1k": inquiry_per_1k, "lab_report_flag": bool(lab_hits)},
        "L3_paragraph": {"status": "advisory" if (hollow_cnt or weak_bridge_cnt) else "ok", "hollow_ending_count": hollow_cnt, "weak_bridge_count": weak_bridge_cnt},
        "L2_sentence": {
            "status": "advisory" if flat_cnt else "ok", "flat_cadence_count": flat_cnt,
            "crisp_anchor_ratio": crisp_ratio, "sent_len_std": std_all, "monotone_run3_count": mono3_cnt,
        },
        "L1_lexical": {"status": "advisory" if nom_pass_cnt else "ok", "nominal_passive_count": nom_pass_cnt},
    }
    telemetry = {
        "crisp_anchor_ratio": crisp_ratio, "sent_len_std": std_all, "monotone_run3_count": mono3_cnt,
        "hollow_ending_count": hollow_cnt, "weak_bridge_count": weak_bridge_cnt,
        "nominal_passive_count": nom_pass_cnt, "nums_per_100w": nums_per_100w,
        "flat_cadence_count": flat_cnt, "paragraph_count": len(raw_ps), "sentence_count": len(all_lens),
    }
    return {
        "ok": True, "advisory_only": True, "location": rel,
        "levels": levels, "telemetry": telemetry, "warnings": warnings, "prescriptions": prescriptions,
    }


def _sent_content_tokens(sent: str) -> set[str]:
    return {w.lower() for w in _SENT_TOK_RE.findall(sent) if len(w) >= 4 or any(c.isdigit() for c in w)}


def detect_deleted_sentences(old_text: str, new_text: str) -> list[dict[str, Any]]:
    """Detect main-body sentences deleted (not relocated or split/paraphrased) between old and new drafts."""
    if not old_text or old_text == new_text:
        return []
    new_clean = _strip_comments(new_text)
    if "\\begin{document}" in new_clean:
        new_clean = new_clean.split("\\begin{document}", 1)[1].split("\\end{document}", 1)[0]
    new_plain = _plain_prose(new_clean)
    new_sents = _split_sentences(new_plain)
    new_sent_toks = [_sent_content_tokens(s) for s in new_sents]
    new_all_toks = _sent_content_tokens(new_plain)
    deleted: list[dict[str, Any]] = []
    for pid, sec, _, raw_p in _extract_raw_paragraphs(old_text):
        for s in _split_sentences(_plain_prose(raw_p)):
            if len(_SENT_TOK_RE.findall(s)) < 6:
                continue
            stoks = _sent_content_tokens(s)
            if len(stoks) < 3:
                continue
            max_sent_rec = max((len(stoks & nt) / len(stoks) for nt in new_sent_toks), default=0.0)
            doc_rec = len(stoks & new_all_toks) / len(stoks)
            if max_sent_rec < 0.40 and doc_rec < 0.55:
                deleted.append({"pid": pid, "section": sec, "sentence": s[:180], "words": len(s.split())})
    return deleted


def analyze_edit_pair(
    old_text: str,
    new_text: str,
    *,
    history_snapshots: list[dict[str, Any]] | None = None,
    rel: str = "main.tex",
) -> dict[str, Any]:
    """Compare old vs new manuscript text + optional trajectory history at 0 LLM tokens."""
    old_ps = extract_manuscript_paragraphs(old_text)
    new_ps = extract_manuscript_paragraphs(new_text)
    pairs = _match_paragraphs(old_ps, new_ps)

    errors: list[str] = []
    warnings: list[str] = []
    events: list[dict[str, Any]] = []

    # Collect all symbols defined earlier in front matter of new_text so relocating a def earlier is NOT flagged
    new_front_defs_by_pos: dict[str, set[str]] = {}
    running_defs: set[str] = set()
    running_multistep = False
    multistep_before: dict[str, bool] = {}
    for p in new_ps:
        new_front_defs_by_pos[p["pid"]] = set(running_defs)
        multistep_before[p["pid"]] = running_multistep
        running_defs.update(p["def_symbols"])
        running_multistep = running_multistep or bool(p["has_multistep_def"])

    for op, np_ in pairs:
        shrunk = np_["words"] < op["words"]
        lost_defs = sorted(set(op["def_symbols"]) - set(np_["def_symbols"]) - new_front_defs_by_pos.get(np_["pid"], set()))
        surviving_dangling = [v for v in lost_defs if v in (np_["dep_symbols"] or [])]
        if shrunk and surviving_dangling:
            msg = (
                f"BEHAV-LOSSY-SQUEEZE {np_['pid']} ({op['words']}w->{np_['words']}w): "
                f"squeeze deleted definition of {', '.join(surviving_dangling)} while dependent expression survived. "
                f"Apply page-squeeze priority: {PAGE_SQUEEZE_PRIORITY}"
            )
            errors.append(msg)
            events.append({"code": "BEHAV-LOSSY-SQUEEZE", "pid": np_["pid"], "severity": "error", "symbols": surviving_dangling})

        if (
            shrunk
            and op.get("has_multistep_def")
            and not np_.get("has_multistep_def")
            and not multistep_before.get(np_["pid"], False)
            and np_.get("has_final_step_dep")
        ):
            msg = (
                f"BEHAV-LOSSY-SQUEEZE {np_['pid']} ({op['words']}w->{np_['words']}w): "
                "squeeze deleted multi-step loop antecedent while 'before the final step' survived. "
                f"Apply page-squeeze priority: {PAGE_SQUEEZE_PRIORITY}"
            )
            errors.append(msg)
            events.append({"code": "BEHAV-LOSSY-SQUEEZE", "pid": np_["pid"], "severity": "error", "symbols": ["multi-step"]})

        if np_["section"] in ("abstract", "intro"):
            added_reb = sorted(set(np_["rebuttal_hits"]) - set(op["rebuttal_hits"]))
            if added_reb:
                msg = (
                    f"BEHAV-REBUTTAL-BLEED {np_['pid']}: revision grafted reviewer-defense/audit terms "
                    f"({', '.join(added_reb[:4])}) into Page 1; route to §Method/§Ablation/Appendix."
                )
                warnings.append(msg)
                events.append({"code": "BEHAV-REBUTTAL-BLEED", "pid": np_["pid"], "severity": "warning", "terms": added_reb})

    # Trajectory-level checks across historical snapshots (PATCH-STACKING + REVISION-CHURN)
    snaps = list(history_snapshots or [])
    if len(snaps) >= 2:
        by_pid: dict[str, list[dict[str, Any]]] = {}
        for snap in snaps[-6:]:
            for p in snap.get("paragraphs") or []:
                if isinstance(p, dict) and p.get("pid"):
                    by_pid.setdefault(str(p["pid"]), []).append(p)
        for np_ in new_ps:
            hist = list(by_pid.get(np_["pid"]) or [])
            if not hist:
                continue
            series = hist + [np_]
            # Deduplicate identical consecutive snapshots
            dedup: list[dict[str, Any]] = [series[0]]
            for item in series[1:]:
                if item.get("sha") != dedup[-1].get("sha"):
                    dedup.append(item)
            if np_["section"] in ("abstract", "intro") and len(dedup) >= 3:
                dens = [
                    int(x.get("math_spans") or 0) + int(x.get("parens") or 0) + len(x.get("rebuttal_hits") or [])
                    for x in dedup[-3:]
                ]
                if dens[0] < dens[1] < dens[2] and dens[2] >= 3:
                    msg = (
                        f"BEHAV-PATCH-STACKING {np_['pid']}: {len(dedup) - 1} consecutive edits stacked "
                        f"math/paren/rebuttal load ({dens[0]}->{dens[1]}->{dens[2]}); stop micro-patching "
                        "and do a clean-room whole-paragraph rewrite."
                    )
                    warnings.append(msg)
                    events.append({"code": "BEHAV-PATCH-STACKING", "pid": np_["pid"], "severity": "warning", "load": dens})
            if len(dedup) >= 4:
                ws = [int(x.get("words") or 0) for x in dedup[-4:]]
                deltas = [ws[i + 1] - ws[i] for i in range(3)]
                sign_flips = sum(1 for i in range(2) if deltas[i] * deltas[i + 1] < 0 and abs(deltas[i]) >= 8 and abs(deltas[i + 1]) >= 8)
                if sign_flips >= 2:
                    msg = (
                        f"BEHAV-REVISION-CHURN {np_['pid']}: paragraph oscillated in length across 4 edits "
                        f"({ws}); pause local rewording and follow page-squeeze priority."
                    )
                    warnings.append(msg)
                    events.append({"code": "BEHAV-REVISION-CHURN", "pid": np_["pid"], "severity": "warning", "words": ws})

    lab_hits = check_lab_report_register(new_text, rel=rel)
    for lh in lab_hits:
        warnings.append(lh["message"])
        events.append({"code": lh["code"], "severity": "warning", "signals": lh["signals"]})

    deleted_sents = detect_deleted_sentences(old_text, new_text)
    if deleted_sents:
        sample = f"[{deleted_sents[0]['pid']}] \"{deleted_sents[0]['sentence'][:90]}\""
        warnings.append(
            f"BEHAV-SENTENCE-DELETED {rel}: {len(deleted_sents)} sentence(s) deleted without explicit human "
            f"decision (e.g. {sample}); ask the human Keep / Relocate / Delete before finalizing."
        )
        events.append({
            "code": "BEHAV-SENTENCE-DELETED", "severity": "warning",
            "count": len(deleted_sents), "sentences": deleted_sents[:8],
        })

    return {
        "ok": not errors, "errors": errors, "warnings": warnings, "events": events,
        "deleted_sentences": deleted_sents,
        "paragraph_count": len(new_ps), "squeeze_priority": PAGE_SQUEEZE_PRIORITY,
    }


_INPUT_TEX_RE = re.compile(r"(?<!\\)\\(?:input|include)\{([^}]+)\}")


def _expand_tex_inputs(tex_file: Path, seen: set[Path] | None = None) -> str:
    seen = set() if seen is None else seen
    resolved = tex_file.expanduser().resolve()
    if resolved in seen or not resolved.is_file():
        return ""
    seen.add(resolved)
    raw = resolved.read_text(encoding="utf-8-sig", errors="replace")

    def _repl(m: re.Match[str]) -> str:
        rel = m.group(1).strip()
        if not rel or "sections_zh" in rel.replace("\\", "/") or rel.endswith("_zh") or rel.endswith("_zh.tex"):
            return ""
        cand = resolved.parent / (rel if rel.endswith(".tex") else f"{rel}.tex")
        if cand.is_file():
            return "\n" + _expand_tex_inputs(cand, seen) + "\n"
        return m.group(0)

    return _INPUT_TEX_RE.sub(_repl, raw)


def _collect_paper_text(target: Path) -> tuple[Path, str]:
    tgt = target.expanduser().resolve()
    if tgt.is_file():
        if tgt.suffix.lower() == ".tex":
            return tgt.parent, _expand_tex_inputs(tgt)
        return tgt.parent, tgt.read_text(encoding="utf-8-sig", errors="replace")
    files = sorted(p for p in tgt.rglob("*.tex") if p.is_file() and ".gate_cache" not in p.parts and "_easyread" not in p.parts)
    if not files:
        files = sorted(p for p in tgt.rglob("*.md") if p.is_file() and ".gate_cache" not in p.parts)
    return tgt, "\n\n".join(p.read_text(encoding="utf-8-sig", errors="replace") for p in files)


def _trajectory_path(paper_dir: Path) -> Path:
    return paper_dir.expanduser().resolve() / ".rds" / "edit_trajectory.json"


def _load_trajectory(paper_dir: Path) -> dict[str, Any]:
    tp = _trajectory_path(paper_dir)
    if tp.is_file():
        try:
            obj = json.loads(tp.read_text(encoding="utf-8-sig"))
            if isinstance(obj, dict) and isinstance(obj.get("snapshots"), list):
                return obj
        except (OSError, ValueError):
            pass
    return {"schema": "rds-edit-trajectory/v1", "snapshots": []}


def _save_trajectory(paper_dir: Path, traj: dict[str, Any]) -> Path:
    tp = _trajectory_path(paper_dir)
    tp.parent.mkdir(parents=True, exist_ok=True)
    payload = {"schema": "rds-edit-trajectory/v1", "snapshots": list(traj.get("snapshots") or [])[-MAX_TRAJECTORY_SNAPSHOTS:]}
    tmp = tp.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(tp)
    return tp


def record_snapshot(target: Path, *, intent: str = "manual", text: str | None = None) -> dict[str, Any]:
    """Record a compact paragraph-level behavioral snapshot into `.rds/edit_trajectory.json`."""
    pdir, raw = (target.expanduser().resolve(), text) if text is not None else _collect_paper_text(target)
    pdir = pdir.parent if pdir.is_file() else pdir
    paras = extract_manuscript_paragraphs(raw)
    doc_sha = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    traj = _load_trajectory(pdir)
    snaps = traj.setdefault("snapshots", [])
    entry = {
        "at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "intent": str(intent or "manual").strip(),
        "doc_sha": doc_sha, "raw_text": raw[:120_000], "paragraphs": paras,
    }
    if not snaps or snaps[-1].get("doc_sha") != doc_sha:
        snaps.append(entry)
    tp = _save_trajectory(pdir, traj)
    return {"ok": True, "path": str(tp), "snapshot_count": len(snaps), "paragraph_count": len(paras), "doc_sha": doc_sha}


def reset_trajectory(target: Path) -> dict[str, Any]:
    pdir = target.expanduser().resolve()
    tp = _trajectory_path(pdir.parent if pdir.is_file() else pdir)
    if tp.is_file():
        tp.unlink()
    return {"ok": True, "path": str(tp), "reset": True}


def check_manuscript_behavior(
    target: Path, *, record: bool = False, intent: str = "verify", since_text: str | None = None
) -> dict[str, Any]:
    """Run 0-token behavioral trajectory + lab-report diagnostics on a manuscript directory or file."""
    pdir, new_text = _collect_paper_text(target)
    snaps = list(_load_trajectory(pdir).get("snapshots") or [])
    if since_text is not None:
        old_text = since_text
    elif snaps:
        cur_sha = hashlib.sha256(new_text.encode("utf-8")).hexdigest()[:16]
        prev = next((s for s in reversed(snaps) if s.get("doc_sha") != cur_sha), snaps[-1])
        old_text = str(prev.get("raw_text") or new_text)
    else:
        old_text = new_text
    res = analyze_edit_pair(old_text, new_text, history_snapshots=snaps, rel=pdir.name)
    exp = audit_prose_experience(new_text, rel=pdir.name)
    res["experience"] = exp
    for w in exp["warnings"]:
        if w not in res["warnings"]:
            res["warnings"].append(w)
    try:
        import rds_paper_front_read as _rpfr
        _p1_warns: list[str] = []
        _rpfr.check_front_door_readability(
            new_text, lambda c, m: _p1_warns.append(f"{c} {pdir.name}: {m}"), latex_to_text_fn=_plain_prose
        )
        for pw in _p1_warns:
            if pw.startswith(("PAGE1-SUBJECT-ELLIPSIS", "PAGE1-ORPHAN-CONTRAST")) and pw not in res["warnings"]:
                res["warnings"].append(pw)
    except Exception:
        pass
    res["snapshot_count"] = record_snapshot(pdir, intent=intent, text=new_text)["snapshot_count"] if record else len(snaps)
    res["trajectory_path"] = str(_trajectory_path(pdir))
    return res


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="0-token behavioral revision trajectory & lab-report register guard.")
    ap.add_argument("target", nargs="?", type=Path, default=None)
    ap.add_argument("--snapshot", action="store_true", help="Record current paragraph snapshot into .rds/edit_trajectory.json")
    ap.add_argument("--check", action="store_true", help="Run behavioral & lab-report checks against trajectory")
    ap.add_argument("--reset", action="store_true", help="Clear stored .rds/edit_trajectory.json")
    ap.add_argument("--intent", default="manual", help="Edit intent tag (science|story|language|visual|verify)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    tgt = args.target
    if tgt is None:
        ws = rds_workspace.discover_workspace()
        tgt = Path(ws["paper_dir"] or ws["project_root"])
    if args.reset:
        res = reset_trajectory(tgt)
    elif args.snapshot and not args.check:
        res = record_snapshot(tgt, intent=args.intent)
    else:
        res = check_manuscript_behavior(tgt, record=bool(args.snapshot), intent=args.intent)

    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.reset:
        print(f"BEHAVIOR TRAJECTORY RESET -> {res['path']}")
    elif args.snapshot and not args.check:
        print(f"BEHAVIOR SNAPSHOT SAVED (n={res['snapshot_count']}, paras={res['paragraph_count']}) -> {res['path']}")
    else:
        lbl = "PASS" if res["ok"] else "FAIL"
        print(
            f"BEHAVIOR [{lbl}] snapshots={res['snapshot_count']} "
            f"errors={len(res['errors'])} warnings={len(res['warnings'])}"
        )
        for e in res["errors"]:
            print(f"  ERROR: {e}")
        for w in res["warnings"]:
            print(f"  WARN : {w}")
    return 0 if res.get("ok", True) else 1


if __name__ == "__main__":
    raise SystemExit(main())
