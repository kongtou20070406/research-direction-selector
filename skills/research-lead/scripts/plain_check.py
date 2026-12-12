"""Zero-token plain-language, prose audit & machine-draft habit checker (adapted from mizorewww/ml-paper-audit, MIT License).

Four-view zero-token parser (prose, stat, link, sections) + 3-tier diagnostics (`blocker` / `warn` / `nit`):
- `blocker` / `warn`: structure, cadence rhythm, rhetoric/honesty, and ACL ARR compliance (0% FP on pre-AI classics).
- `nit`: original 28 machine-draft habits (`H01-H28`), sense clashes, and hyphenated compound rate (never elevates `audit_risk`).

Usage:
    python skills/research-lead/scripts/plain_check.py --mode prose path/to/draft.tex [--venue auto|acl|icml|neurips] [--no-nits] [--json]
    python skills/research-lead/scripts/plain_check.py --mode chat path/to/reply.md [--json]
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

# 28 machine-draft habits + foreign connectives from mizorewww/ml-paper-audit (`check_paper.py`, MIT License).
# Downgraded to `nit` with context-aware exclusions (proofs/math/citations stripped; standard ML terms exempted).
HABITS: tuple[tuple[str, str, int, str], ...] = (
    ("H01-so-clause", r",\s+so\s+(?!that\b|as\b|far\b|on\b|forth\b|much\b|many\b|called\b|-called)[A-Za-z\\$]", 0,
     "split; 'Therefore,' / 'As a result,' / fronted 'Since ...,' / ', thereby V-ing'"),
    ("H02-every", r"\bevery\b", re.I, "'each' / 'for each'"),
    ("H03-motion-verb", r"\b(?:shrinks?|shrinking|grows|beats?|caps|stays|lies within|falls (?:from|to)|lowers|raises)\b", 0,
     "reduces / decreases / increases / remains / outperforms / is within"),
    ("H04-against-compare", r"\bAgainst\b|\bagainst\b(?!\s+(?:\S+\s+)?(?:noise|perturbations?|corruptions?|outliers?|threats?|shifts?|adversarial|attacks?))", 0,
     "compared to / compared with / 'with X as ground truth'"),
    ("H05-coined-label",
     r"(?<!bandit\s)(?<!multi-armed\s)\barms?\b"
     r"|(?<!hyperparameter\s)(?<!grid\s)\bsweep(?:s|ing)?\b"
     r"|\bsurrogate\b(?!\s+(?:loss|objective|model|gradient|reward|function)s?\b)"
     r"|\b(?:headline|seed[- ]means?|by construction|catalogue|analogue|stress[- ]tests?)\b",
     re.I, "main result / average over seeds / baselines / plain description"),
    ("H06-draft-label",
     r"\badditiv(?:e|ity)\b(?!\s+(?:Gaussian|white|uniform|Laplace|isotropic|observation|measurement|process|channel)?\s*(?:noise|perturbation|bias|term|offset|constant|model|composition|attention)s?\b)"
     r"|\b(?:ideali[sz](?:ed|ation|e)|regimes?|resolv(?:e|es|ed|able))\b",
     re.I, "simplified / setting / detect, distinguish"),
    ("H07-proof-register", r"\b(?:recovers?|reduces? to|amounts? to|coincides?|speciali[sz](?:ing|ation)|in place of|iterates|inductively|whenever|rests? on)\b", re.I,
     "is equivalent to / corresponds to / replacing X with Y / relies on / when / yields"),
    ("H08-bare-appendix", r"\(\s*Appendix\s*~?\s*\\ref", 0, "'(see Appendix~\\ref{})'"),
    ("H09-needs-extra", r"\bneeds\b|\bextra\b", re.I, "requires / additional / without additional"),
    ("H10-derivation-gives", r"\b(?:which gives|gives|giving)\b", 0, "'yields:' for derivation steps"),
    ("H11-metaphor-verb", r"\b(?:pays?|buys?|one-time cost|trades?\b[^.]{0,40}\bagainst|carr(?:y|ies))\b", re.I,
     "requires / reduces / share the same / contains / improves / affects"),
    ("H12-prediction-wording", r"\bis (?:expected|predicted) to\b|\b(?:makes|gives|carries) no prediction", re.I,
     "should / may / is likely to / 'the analysis does not predict'"),
    ("H13-mid-therefore", r"(?<=[a-z,])\s+therefore\b", 0, "sentence-initial 'Therefore,'"),
    ("H14-initial-its", r"(?:^|[.!?]\s+)Its\s", re.M, "name the referent explicitly"),
    ("H15-stance-predicate", r"\bis (?:standard|established)\b|\bstandard practice\b|\bwe claim\b|\bnot a (?:claimed )?contribution\b", re.I,
     "'is widely adopted' / '..., rather than a contribution of this paper'"),
    ("H16-table-agent", r"(?:Table|Figure)~?\s*\\ref\{[^}]*\}\s+(?:lists|compares|measures|gives|scores|recomputes)\b", 0,
     "'We report ... in Table X' / 'Table X reports / summarizes / shows'"),
    ("H17-theory-subject", r"\b[Tt]he theory (?:checks?|predicts?|does|shows|says)\b|What the theory predicts", 0,
     "'our analysis ...' / 'we do not predict ...'"),
    ("H18-scope-limit", r"\bdoes not cover\b|\blies outside\b|\bcovers only\b", re.I, "beyond / 'is (still) limited to'"),
    ("H19-question-runin", r"\\textbf\{(?:What|Why|How|When|Which|Where)\b[^}]{0,60}\.\}", 0, "noun-phrase heads: 'Impact of X.'"),
    ("H20-we-write", r"\b[Ww]e write\b", 0, "'..., where X denotes ...' / 'denoted as'"),
    ("H21-not-y-tail", r",\s+not\s+(?:a|an|the|on|in|by|for|to)\b", 0, "'rather than'"),
    ("H22-is-called", r"\b(?:is|are) called\b|\bcalls? a tie\b|\btie called\b", 0, "'is considered X if ...'"),
    ("H23-mid-however", r",\s*however\b", 0, "sentence-initial 'However,'"),
    ("H24-latter-former", r"\b[Tt]he (?:latter|former)\b", 0, "repeat the noun"),
    ("H25-next-to", r"\bnext to\b", re.I, "'together with'"),
    ("H26-flagged", r"\bflag(?:s|ged|ging)?\b", re.I, "'mark(ed)'"),
    ("H27-into-context", r"\b(?:put|puts|placed?) [^.]{0,40}\binto context\b|\bin context\b", re.I, "'serves as a reference for'"),
    ("H28-foreign-connective", r"\bIdeally,|(?:^|[.!?]\s+)Nor\s|\blikewise\b|\bis not free\b|\bempirical question\b|\bAs a direct corollary\b", re.M,
     "'Intuitively' / 'It also does not' / 'Moreover,' / 'requires additional' / 'we test whether'"),
)
_TEX_CMD_HABITS = frozenset({"H08-bare-appendix", "H16-table-agent", "H19-question-runin"})

_SENSE_CLASHES: tuple[tuple[str, str, str], ...] = (
    ("CLASH-X-AWARE", r"\b[a-z]{3,}-aware\b", "state what the step does instead of 'X-aware'"),
    ("CLASH-X-LOCKED", r"\b[a-z]{3,}-(?:locked|locking|agnostic|neutral)\b", "use a plain phrase ('fixed X', 'that ignores X')"),
    ("CLASH-SEED-NOISE", r"\bseed\s+noise\b", "use 'run-to-run variation' or 'data-order noise'"),
)

# ── Four-view LaTeX / Markdown / Plain parser helpers ────────────────────────

_LATEX_HINT_RE = re.compile(
    r"\\(?:documentclass|usepackage|section\*?|subsection\*?|begin\{(?:document|abstract|equation|align|figure|table|itemize|proof|theorem)\}|cite[tp]?\{|ref\{|textbf\{|emph\{)"
)
_URL_PROTECT_RE = re.compile(r"(?:\\(?:url|href)\{[^{}]*\}|https?://[^\s}]+)")
_BLOCK_ENV_PROSE_RE = re.compile(
    r"\\begin\{(verbatim|lstlisting|minted|algorithm|algorithmic|tabular\*?|tabularx|longtable|equation\*?|align\*?|gather\*?|multline\*?|eqnarray\*?|proof|theorem|lemma|proposition|corollary|definition|remark)\}.*?\\end\{\1\}",
    re.S | re.I,
)
_BLOCK_ENV_STAT_RE = re.compile(
    r"\\begin\{(verbatim|lstlisting|minted|algorithm|algorithmic|tabular\*?|tabularx|longtable)\}.*?\\end\{\1\}",
    re.S | re.I,
)
_CODE_FENCE_RE = re.compile(r"```[\s\S]*?```")
_DISPLAY_MATH_RE = re.compile(r"(?<!\\)\$\$[\s\S]*?(?<!\\)\$\$|(?<!\\)\\\[[\s\S]*?(?<!\\)\\\]")
_INLINE_MATH_RE = re.compile(r"(?<!\\)\$(?!\$)(?:\\.|[^$\\])+(?<!\\)\$")
_CITE_REF_RE = re.compile(r"\\(?:cite[a-zA-Z*]*|ref|eqref|cref|Cref|autoref|label|url|href|bibliography|bibliographystyle)(?:\[[^\]]*\])*\{[^{}]*\}")
_TEX_INPUT_RE = re.compile(r"\\(?:input|include)\{([^}]+)\}")
_SEC_HEADING_RE = re.compile(
    r"^\s*(?:\\(section|subsection)\*?\{([^}\n]+)\}|(#{1,3})\s+([^\n]+)|\\begin\{(abstract)\})",
    re.M,
)

# ── Structural, rhythm, rhetoric, honesty & ACL ARR patterns ─────────────────

_INTRO_CLICHE_RE = re.compile(
    r"\b(?:in recent years|remarkable breakthroughs?|wide range of (?:applications|tasks|domains)|"
    r"plays? an? increasingly (?:important|vital|crucial) role|has (?:attracted|garnered) (?:increasing|widespread|growing) attention|"
    r"rapid (?:advancement|development|progress) of)\b",
    re.I,
)
_RIGID_CONTRIB_PROSE_RE = re.compile(
    r"\bfirst,\s+we\s+(?:propose|introduce|present|design)\b[\s\S]{0,450}?\bsecond,\s+we\s+(?:propose|introduce|present|design|develop)\b[\s\S]{0,450}?\bthird,\s+(?:we\s+(?:conduct|perform)|extensive\s+experiments)\b",
    re.I,
)
_ITEM_RE = re.compile(r"\\item\s+([^\n]{6,140})")
_ACRONYM_DEF_RE = re.compile(r"\b([A-Z][a-z]+(?:[\s-]+[A-Za-z][a-z]+){1,5})\s*\(([A-Z][A-Z0-9-]{1,7})\)")
_STANDARD_ACRONYMS = frozenset({
    "NLP", "ML", "AI", "DL", "RL", "CV", "LLM", "LM", "LSTM", "GRU", "RNN", "CNN", "MLP", "FFN", "GAN", "VAE",
    "BERT", "GPT", "VIT", "MAE", "CLIP", "BLIP", "T5", "BART", "BLEU", "ROUGE", "METEOR", "GLUE", "SUPERGLUE",
    "SQuAD", "MMLU", "GSM", "CFG", "PCFG", "POS", "NER", "NLI", "MT", "QA", "ASR", "TTS", "OCR", "IR",
    "SGD", "ADAM", "KL", "MSE", "RMSE", "PSNR", "SSIM", "LPIPS", "FID", "IOU", "MAP", "AUC", "ROC", "F1", "EM",
    "GPU", "CPU", "TPU", "RAM", "VRAM", "FLOP", "FLOPS", "FP32", "FP16", "BF16", "INT8", "OOD", "IID", "SVD",
    "PCA", "EMA", "KV", "ROPE", "LORA", "PEFT", "RLHF", "DPO", "PPO", "MPC", "CEM", "ODE", "PDE", "SDE", "API",
    "ARR", "ACL", "EMNLP", "NAACL", "TACL", "ICML", "NEURIPS", "ICLR", "CVPR", "ICCV", "ECCV", "JMLR", "TPAMI",
})
_AI_VOCAB_RE = re.compile(
    r"\b(?:delve(?:s|d|ing)?|tapestry|seamlessly|holistically|paradigm shift|intricate interplay|"
    r"pivotal role|ever[- ]evolving|testament to|meticulously crafted|burgeoning|underscores? the importance|"
    r"game[- ]changing|groundbreaking|unparalleled performance|revolutioniz(?:e|es|ed|ing))\b",
    re.I,
)
_BOOSTER_RE = re.compile(
    r"\b(?:notably|moreover|furthermore|crucially|fundamentally|remarkably|compellingly|dramatically|"
    r"seamlessly|holistically|impressively|substantially|tremendously)\b",
    re.I,
)
_PARTICIPLE_TAIL_RE = re.compile(
    r"(?:,\s+(?:thereby\s+)?|\band\s+)(?:demonstrating|highlighting|confirming|underscoring|showcasing|revealing|validating|"
    r"illustrating|reaffirming|substantiating|paving\s+the\s+way(?:\s+for)?)\s+(?:that|the|its|our|this|a|how|why)\b",
    re.I,
)
_HIGH_CONF_TAIL_RE = re.compile(
    r"(?:,\s+(?:thereby\s+)?|\band\s+)(?:underscoring|showcasing|reaffirming|substantiating|paving\s+the\s+way)\b",
    re.I,
)
_SYMMETRY_EN_RE = re.compile(
    r"(?:\bnot\s+only\b[^.!?;\n]{3,90}\bbut\s+(?:also\b)?|\brather\s+than\b[^.!?;\n]{3,80},|"
    r"\binstead\s+of\b[^.!?;\n]{3,80},|(?:^|[.!?]\s+)while\b[^.!?;\n]{5,90},)",
    re.I,
)
_SYMMETRY_ZH_RE = re.compile(r"(?:不是[^。！？\n]{2,35}而是|并非[^。！？\n]{2,35}而是|既[^。！？\n]{2,25}又|不仅[^。！？\n]{2,35}而且)")
_SIGNIFICANT_CLAIM_RE = re.compile(
    r"\bsignificantly\s+(?:outperforms?|improves?|surpasses?|exceeds?|beats?|reduces?|enhances?|boosts?)\b",
    re.I,
)
_STAT_EVIDENCE_RE = re.compile(
    r"(?:\b9[059]\s*%?\s*(?:ci|confidence\s+interval)\b|\bt-?test\b|\bwilcoxon\b|\bmann[- ]whitney\b|"
    r"\bbootstrap(?:ped|ping)?\b|\bpaired\b|\bpermutation\s+test\b|\banova\b|\bstatistically\s+significant\b|"
    r"±|\\pm\b|\bstd\b|\bs\.d\.\b|\bstandard\s+(?:error|deviation)\b|\berror\s+bars?\b)",
    re.I,
)
_PVAL_PARSE_RE = re.compile(
    r"\bp\s*(<=|>=|≤|≥|<|>|=)\s*([0-9]*\.?[0-9]+(?:[eE][-+]?[0-9]+)?(?:\s*\\times\s*10\^\{?-?\d+\}?)?)",
    re.I,
)


def _eval_pvalues(window: str) -> tuple[bool, bool]:
    """Return `(has_sig_p, has_nonsig_p)` via numeric float evaluation (handles `8.2e-1`, `p < 0.5`, `10^{-4}`)."""
    has_sig, has_nonsig = False, False
    for op, raw_num in _PVAL_PARSE_RE.findall(window):
        s = raw_num.strip()
        m_sci = re.match(r"([0-9]*\.?[0-9]+)\s*\\times\s*10\^\{?(-?\d+)\}?", s)
        try:
            val = float(m_sci.group(1)) * (10.0 ** int(m_sci.group(2))) if m_sci else float(s)
        except ValueError:
            continue
        if op in ("<", "<=", "≤"):
            if val <= 0.05 + 1e-12:
                has_sig = True
            else:
                has_nonsig = True
        else:
            if op == "=" and val < 0.05:
                has_sig = True
            else:
                has_nonsig = True
    return has_sig, has_nonsig
_EVASIVE_SPIN_RE = re.compile(
    r"\b(?:slightly\s+lower\s+(?:yet|but)\s+(?:still\s+)?competitive|"
    r"marginally\s+(?:behind|lower)\s+while\s+remaining\s+competitive|"
    r"comparable\s+(?:performance\s+)?despite\s+slightly\s+lower|"
    r"competitive\s+despite\s+(?:a\s+)?(?:slightly|marginally)\s+lower|"
    r"negligible\s+(?:degradation|drop|loss)|acceptable\s+trade[- ]?off)\b",
    re.I,
)
_BOUNDARY_HONESTY_RE = re.compile(
    r"\b(?:limitation|limitations|fail(?:s|ed|ure|ures)?|degrad(?:e|es|ed|ation)|worse\s+than|underperform|"
    r"negative\s+result|does\s+not\s+(?:generalize|hold|improve|scale)|break(?:s|down)|trade[- ]?off|assumption|"
    r"out[- ]of[- ]distribution|failure\s+(?:mode|case)|boundary|caveat|unresolved)\b",
    re.I,
)
_MONOTONOUS_OPENER_RE = re.compile(
    r"^(?:moreover|furthermore|additionally|in addition|notably|importantly|consequently)\b",
    re.I,
)
_CAMERA_READY_RE = re.compile(
    r"\\(?:aclfinalcopy|icmlaccepted|iclrfinalcopy|neuripsfinalcopy|finalcopy)\b"
    r"|\\usepackage\[[^\]]*\bfinal\b[^\]]*\]\{(?:acl|emnlp|naacl|eacl|neurips|icml|iclr|cvpr|iccv|eccv)[^}]*\}",
    re.I,
)
_ANON_REPO_URL_RE = re.compile(
    r"https?://(?:www\.)?(?:github\.com|gitlab\.com|huggingface\.co)/([A-Za-z0-9_.-]+)(?:/[A-Za-z0-9_.-]+)?",
    re.I,
)
_SELF_CITE_LEAK_RE = re.compile(
    r"\bin\s+our\s+(?:previous|earlier|prior)\s+(?:work|paper|study)\s*(?:\([^)]*\)|~?\\cite[a-z*]*\{)",
    re.I,
)
_ACK_SECTION_RE = re.compile(r"\\section\*?\{Acknowledg?ments?\}", re.I)

# ── Chat mode regexes (preserved from v8.9, Chinese A/B fixed) ───────────────

_CHAT_FORMULA_RE = re.compile(r"\$[^$\n]{2,}\$|\\(?:frac|sum|mathbb|mathcal|alpha|beta|gamma|theta|lambda)\b")
_CHAT_ACRONYM_RE = re.compile(r"\b([A-Z]{2,5})\b")
_CHAT_COMMON_ACRONYMS = frozenset({
    "AI", "ML", "GPU", "CPU", "RAM", "VRAM", "SSD", "HDD", "API", "CLI", "PR", "CI", "PDF", "CSV", "JSON", "OOM",
    "URL", "ETA", "OK", "P0", "P1", "P2", "L4", "A100", "H100", "RTX",
    "KV", "FFN", "MLP", "NLL", "OOD", "LR", "KL", "LM", "LLM", "RMSE", "MSE", "BF16", "FP16", "FP32", "SVD", "QR",
    "CUDA", "EMA", "RL", "QA", "MPC", "CEM", "ROPE", "TOK",
})
_CHAT_HEADING_RE = re.compile(r"^\s*#{1,4}\s+\S", re.M)
_CHAT_NUMBERED_HEADING_RE = re.compile(r"^\s*#{1,4}\s+\d+[.、\s]", re.M)
_CHAT_TABLE_SEP_RE = re.compile(r"^\s*\|[\s:|-]+\|\s*$")
_CHAT_NUM_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_])[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?%?(?![A-Za-z0-9_])")
_CHAT_INLINE_TICK_RE = re.compile(r"`[^`\n]{1,24}`")
_CHAT_BOLD_COLON_RE = re.compile(r"^\s*(?:[-*]|\d+\.)\s+\*\*[^*\n]{2,24}\*\*\s*[:：]", re.M)
_CHAT_HYPE_RE = re.compile(r"重大突破|彻底解决|完美闭环|遥遥领先|太棒了|绝佳|massive breakthrough|crushed the baseline|game[- ]?changer", re.I)
_CHAT_OPTION_REF_RE = re.compile(
    r"(?:(?:建议|推荐|倾向|优先|直接|还是)?选\s*([A-D])(?![A-Za-z0-9]|榜|类|级|组|股|型)"
    r"|(?:建议|推荐|优先|走|按)\s*(?:方案|选项|路线)\s*([A-D])(?![A-Za-z0-9])"
    r"|(?:建议|推荐)\s*([A-D])\s*(?:方案|选项|路线)"
    r"|\b(?:recommend|prefer|pick|choose|select|go\s+with)\s+(?:option\s+|plan\s+)?([A-D])\b(?!\d))",
    re.I,
)
_CHAT_OPTION_DEF_RE = re.compile(
    r"(?:(?:^|[\n；;：:])\s*(?:[-*•]\s*|\d+\.\s*)?(?:\*\*)?(?:(?:方案|选项|路线|Option|Plan)\s*)?([A-D])(?:\s*[\(（][^\)）\n]{1,24}[\)）])?(?:\*\*)?\s*[:：\)）\.]"
    r"|(?<!选)(?<!推荐)(?<!建议)(?:方案|选项|路线|Option|Plan)\s*([A-D])\s*[:：])",
    re.M,
)


def _blank_preserve_lines(m: re.Match[str]) -> str:
    return "\n" * m.group(0).count("\n") or " "


def _is_latex_doc(text: str) -> bool:
    return bool(_LATEX_HINT_RE.search(text))


def _strip_tex_comments(text: str, *, is_latex: bool | None = None) -> str:
    """Strip `%` comments ONLY in LaTeX documents while preserving `\\%` and `%` inside URLs."""
    if is_latex is None:
        is_latex = _is_latex_doc(text)
    if not is_latex:
        return text
    out_lines: list[str] = []
    for ln in text.splitlines():
        protected: list[tuple[int, int]] = [m.span() for m in _URL_PROTECT_RE.finditer(ln)]
        cut = len(ln)
        for idx, ch in enumerate(ln):
            if ch != "%":
                continue
            if idx > 0 and ln[idx - 1] == "\\":
                continue
            if any(a <= idx < b for a, b in protected):
                continue
            cut = idx
            break
        out_lines.append(ln[:cut])
    return "\n".join(out_lines)


def _canonical_section_key(raw_title: str) -> str:
    low = re.sub(r"[^a-z\s]", " ", raw_title.lower()).strip()
    if "abstract" in low:
        return "abstract"
    if "intro" in low:
        return "introduction"
    if "related" in low or "background" in low or "prior work" in low:
        return "related"
    if "limitation" in low:
        return "limitations"
    if "acknowledg" in low:
        return "acknowledgments"
    if "conclusion" in low or "summary" in low:
        return "conclusion"
    if "discussion" in low:
        return "discussion"
    if "experiment" in low or "evaluation" in low or "result" in low or "analysis" in low:
        return "experiments"
    if "method" in low or "approach" in low or "model" in low or "architecture" in low or "setup" in low or "framework" in low:
        return "method"
    if "appendix" in low or "ethic" in low or "broader" in low:
        return "appendix"
    return low.split()[0] if low else "body"


def build_text_views(text: str, *, is_latex: bool | None = None) -> dict[str, Any]:
    """Build 4 line-preserving text views (`prose`, `stat`, `link`, `sections`) plus `doc_scope`."""
    latex_mode = _is_latex_doc(text) if is_latex is None else bool(is_latex)
    link_view = _strip_tex_comments(text, is_latex=latex_mode)

    # Stat view: removes code/tables/citations/refs/urls/display-math-cmds, keeps inline math & stat tokens.
    stat_base = _CODE_FENCE_RE.sub(_blank_preserve_lines, link_view)
    stat_base = _BLOCK_ENV_STAT_RE.sub(_blank_preserve_lines, stat_base)
    stat_view = _CITE_REF_RE.sub(_blank_preserve_lines, stat_base)

    # Prose view: additionally strips equations, inline math, and theorem/proof environments.
    prose_base = _CODE_FENCE_RE.sub(_blank_preserve_lines, link_view)
    prose_base = _BLOCK_ENV_PROSE_RE.sub(_blank_preserve_lines, prose_base)
    prose_tex_cmds = _DISPLAY_MATH_RE.sub(_blank_preserve_lines, prose_base)
    prose_tex_cmds = _INLINE_MATH_RE.sub(_blank_preserve_lines, prose_tex_cmds)
    prose_view = _CITE_REF_RE.sub(_blank_preserve_lines, prose_tex_cmds)

    # Section segmentation preserving exact 1-based line numbers
    raw_lines = link_view.splitlines()
    prose_lines = prose_view.splitlines()
    stat_lines = stat_view.splitlines()
    markers: list[tuple[int, str, str]] = []
    for m in _SEC_HEADING_RE.finditer(link_view):
        line_no = link_view.count("\n", 0, m.start()) + 1
        title = (m.group(2) or m.group(4) or m.group(5) or "").strip()
        if title:
            markers.append((line_no, _canonical_section_key(title), title))
    sections: list[dict[str, Any]] = []
    if markers:
        if markers[0][0] > 1:
            end0 = markers[0][0] - 1
            sections.append({
                "key": "preamble", "title": "preamble", "start_line": 1, "end_line": end0,
                "raw": "\n".join(raw_lines[:end0]),
                "prose": "\n".join(prose_lines[:end0]),
                "stat": "\n".join(stat_lines[:end0]),
            })
        for idx, (sline, skey, stitle) in enumerate(markers):
            eline = (markers[idx + 1][0] - 1) if idx + 1 < len(markers) else len(raw_lines)
            sections.append({
                "key": skey, "title": stitle, "start_line": sline, "end_line": eline,
                "raw": "\n".join(raw_lines[sline - 1 : eline]),
                "prose": "\n".join(prose_lines[sline - 1 : eline]),
                "stat": "\n".join(stat_lines[sline - 1 : eline]),
            })
    else:
        sections.append({
            "key": "body", "title": "body", "start_line": 1, "end_line": max(1, len(raw_lines)),
            "raw": link_view, "prose": prose_view, "stat": stat_view,
        })
    sec_count = sum(1 for m in markers if m[1] not in ("preamble",))
    has_doc = bool(re.search(r"\\documentclass\b|\\begin\{document\}", link_view))
    doc_scope = "manuscript" if (has_doc or sec_count >= 3) else "snippet"
    return {
        "is_latex": latex_mode,
        "doc_scope": doc_scope,
        "link_view": link_view,
        "stat_view": stat_view,
        "prose_tex_cmds": prose_tex_cmds,
        "prose_view": prose_view,
        "sections": sections,
    }


def _split_sentences_with_lines(text: str, base_line: int = 1) -> list[tuple[int, str]]:
    """Split text into `(1-based line, sentence)` pairs while keeping decimal numbers and `et al.` intact."""
    clean = re.sub(r"\\(?:section|subsection|subsubsection|paragraph|caption|title|author)\*?\{[^{}]*\}", "\n", text)
    clean = re.sub(r"\\[a-zA-Z]+\*?(?:\[[^\]]*\])?", " ", clean)
    clean = re.sub(r"[{}]", " ", clean)
    # Protect common abbreviations from sentence splitting
    guarded = re.sub(r"\b(e\.g|i\.e|et al|Fig|Tab|Eq|Sec|Sec\.|vs|Dr|Prof)\.", r"\1<DOT>", clean, flags=re.I)
    out: list[tuple[int, str]] = []
    pos = 0
    for m in re.finditer(r"(?:(?<!\d)\.(?!\d)|[!?。！？])(?:\s+|$)|\n{2,}", guarded):
        seg = guarded[pos : m.end()].replace("<DOT>", ".").strip()
        if seg:
            line = base_line + clean.count("\n", 0, pos)
            out.append((line, re.sub(r"\s+", " ", seg)))
        pos = m.end()
    tail = guarded[pos:].replace("<DOT>", ".").strip()
    if tail:
        out.append((base_line + clean.count("\n", 0, pos), re.sub(r"\s+", " ", tail)))
    return out


def _cv(vals: list[int]) -> float:
    if len(vals) < 2:
        return 1.0
    mean = sum(vals) / len(vals)
    if mean <= 0:
        return 1.0
    var = sum((x - mean) ** 2 for x in vals) / len(vals)
    return math.sqrt(var) / mean


def _mk_finding(
    code: str, severity: str, axis: str, count: int, prefer: str, rewrite: str, samples: list[dict[str, Any]]
) -> dict[str, Any]:
    first_line = next((int(s["line"]) for s in samples if isinstance(s, dict) and s.get("line")), 1)
    return {
        "code": code,
        "severity": severity,
        "axis": axis,
        "count": count,
        "line": first_line,
        "prefer": prefer,
        "rewrite": rewrite,
        "samples": samples[:5],
    }


def _detect_venue(link_view: str, venue: str) -> str:
    v = (venue or "auto").strip().lower()
    if v != "auto":
        return v
    if re.search(r"\\usepackage(?:\[[^\]]*\])?\{(?:acl|emnlp|naacl|eacl|arr)\b|acl_natbib", link_view, re.I):
        return "acl"
    if re.search(r"\\usepackage(?:\[[^\]]*\])?\{icml", link_view, re.I):
        return "icml"
    if re.search(r"\\usepackage(?:\[[^\]]*\])?\{neurips", link_view, re.I):
        return "neurips"
    return "general"


def check_prose(text: str, *, venue: str = "auto", include_nits: bool = True) -> dict[str, Any]:
    """Run 4-view structural/rhythm/rhetoric/honesty/ARR audit + downgraded H01-H28 nits."""
    views = build_text_views(text)
    prose = views["prose_view"]
    stat = views["stat_view"]
    link = views["link_view"]
    tex_cmds = views["prose_tex_cmds"]
    sections = views["sections"]
    doc_scope = views["doc_scope"]
    eff_venue = _detect_venue(link, venue)

    findings: list[dict[str, Any]] = []

    # 1. STRUCT-INTRO-CLICHE (Abstract + first 2 paragraphs of Introduction, or body snippet if no sections)
    intro_secs = [s for s in sections if s["key"] in ("abstract", "introduction")]
    if not intro_secs and doc_scope == "snippet":
        intro_secs = [s for s in sections if s["key"] == "body"]
    cliche_hits: list[dict[str, Any]] = []
    for sec in intro_secs:
        paras = [p for p in re.split(r"\n\s*\n", sec["prose"]) if p.strip()][:2]
        head_txt = "\n\n".join(paras)
        for m in _INTRO_CLICHE_RE.finditer(head_txt):
            ln = sec["start_line"] + head_txt.count("\n", 0, m.start())
            cliche_hits.append({"line": ln, "snippet": m.group(0)})
    if cliche_hits:
        findings.append(_mk_finding(
            "STRUCT-INTRO-CLICHE", "warn", "structure", len(cliche_hits),
            "open with the concrete unresolved problem or tension rather than generic progress clichés",
            "Delete the opening cliché and state the specific technical constraint or failure in sentence 1.",
            cliche_hits,
        ))

    # 2. STRUCT-RIGID-CONTRIB (rigid First/Second/Third or >=3 boilerplate \item openers in Intro)
    contrib_secs = [s for s in sections if s["key"] in ("introduction", "body")]
    rigid_hits: list[dict[str, Any]] = []
    for sec in contrib_secs:
        for m in _RIGID_CONTRIB_PROSE_RE.finditer(sec["prose"]):
            ln = sec["start_line"] + sec["prose"].count("\n", 0, m.start())
            rigid_hits.append({"line": ln, "snippet": re.sub(r"\s+", " ", m.group(0))[:80]})
        items = list(_ITEM_RE.finditer(sec["raw"]))
        if len(items) >= 3:
            openers = [re.sub(r"\\textbf\{|\}|[^a-z\s]", "", it.group(1).lower()).split()[:2] for it in items]
            tpl_cnt = sum(1 for op in openers if op and op[0] in ("first", "second", "third", "method", "experiments", "theory", "we"))
            same_first = len({op[0] for op in openers if op}) == 1
            if (same_first and len(items) >= 3 and openers[0] and openers[0][0] in ("we", "first")) or tpl_cnt >= 3 and any(op and op[0] in ("first", "method") for op in openers):
                ln = sec["start_line"] + sec["raw"].count("\n", 0, items[0].start())
                rigid_hits.append({"line": ln, "snippet": items[0].group(1)[:80]})
    if rigid_hits:
        findings.append(_mk_finding(
            "STRUCT-RIGID-CONTRIB", "warn", "structure", len(rigid_hits),
            "replace formulaic First/Second/Third contribution lists with specific mechanisms or findings",
            "Merge boilerplate contribution bullets into 1-2 direct sentences or lead each bullet with the concrete mechanism/finding.",
            rigid_hits,
        ))

    # 3. STRUCT-ACRONYM-INFLATION (>=3 newly defined custom acronyms in a single section)
    acr_hits: list[dict[str, Any]] = []
    for sec in sections:
        if sec["key"] in ("preamble", "acknowledgments"):
            continue
        defined: list[tuple[int, str]] = []
        seen_acr: set[str] = set()
        for m in _ACRONYM_DEF_RE.finditer(sec["prose"]):
            acr = m.group(2).upper()
            if acr in _STANDARD_ACRONYMS or acr in seen_acr:
                continue
            seen_acr.add(acr)
            ln = sec["start_line"] + sec["prose"].count("\n", 0, m.start())
            defined.append((ln, f"{m.group(1)} ({acr})"))
        if len(defined) >= 3:
            acr_hits.append({"line": defined[0][0], "section": sec["title"], "snippet": ", ".join(x[1] for x in defined[:4])})
    if acr_hits:
        findings.append(_mk_finding(
            "STRUCT-ACRONYM-INFLATION", "warn", "structure", len(acr_hits),
            "keep newly coined acronyms <=2 per section; refer to secondary modules by plain descriptive phrases",
            "Keep at most 1-2 central method acronyms and spell out secondary components in plain words.",
            acr_hits,
        ))

    # 4 & 5. RHYTHM-LONG-RUN & RHYTHM-UNIFORM-CADENCE (computed across body prose excluding references/acks)
    body_sents: list[tuple[int, str]] = []
    para_word_counts: list[int] = []
    for sec in sections:
        if sec["key"] in ("preamble", "acknowledgments"):
            continue
        body_sents.extend(_split_sentences_with_lines(sec["prose"], sec["start_line"]))
        for p in re.split(r"\n\s*\n", sec["prose"]):
            pw = len(re.findall(r"[A-Za-z][A-Za-z'-]*", p))
            if pw >= 15:
                para_word_counts.append(pw)
    sent_lens = [len(re.findall(r"[A-Za-z][A-Za-z'-]*", s)) for _, s in body_sents]
    long_runs: list[dict[str, Any]] = []
    run_start = -1
    for idx, sl in enumerate(sent_lens):
        if sl >= 32:
            if run_start == -1:
                run_start = idx
        else:
            if run_start != -1 and idx - run_start >= 3:
                long_runs.append({"line": body_sents[run_start][0], "run_len": idx - run_start, "snippet": body_sents[run_start][1][:80]})
            run_start = -1
    if run_start != -1 and len(sent_lens) - run_start >= 3:
        long_runs.append({"line": body_sents[run_start][0], "run_len": len(sent_lens) - run_start, "snippet": body_sents[run_start][1][:80]})
    if long_runs:
        findings.append(_mk_finding(
            "RHYTHM-LONG-RUN", "warn", "rhythm", len(long_runs),
            "break runs of >=3 consecutive long sentences (>=32 words) with a short declarative transition",
            "Split one overloaded sentence into two shorter sentences so the key claim stands alone.",
            long_runs,
        ))

    valid_sent_lens = [sl for sl in sent_lens if sl >= 4]
    sent_cv = round(_cv(valid_sent_lens), 3) if len(valid_sent_lens) >= 12 else None
    para_cv = round(_cv(para_word_counts), 3) if len(para_word_counts) >= 5 else None
    mono_openers = sum(1 for _, s in body_sents if _MONOTONOUS_OPENER_RE.match(s))
    has_2_long = any(sent_lens[i] >= 30 and sent_lens[i + 1] >= 30 for i in range(max(0, len(sent_lens) - 1)))
    secondary_mech = bool(long_runs or has_2_long or mono_openers >= 3)
    if secondary_mech and ((sent_cv is not None and sent_cv < 0.25) or (para_cv is not None and para_cv < 0.16)):
        findings.append(_mk_finding(
            "RHYTHM-UNIFORM-CADENCE", "warn", "rhythm", 1,
            f"uniform sentence/paragraph cadence (sent_cv={sent_cv}, para_cv={para_cv}) paired with mechanical transitions",
            "Vary sentence length by letting core findings occupy short 10-16 word sentences and trim repetitive connective openers.",
            [{"line": body_sents[0][0] if body_sents else 1, "sent_cv": sent_cv, "para_cv": para_cv, "mono_openers": mono_openers}],
        ))

    # 6. RHET-AI-VOCAB (high-precision pre-2023 0%-FP AI buzzwords)
    ai_hits = [
        {"line": prose.count("\n", 0, m.start()) + 1, "snippet": m.group(0)}
        for m in _AI_VOCAB_RE.finditer(prose)
    ]
    if ai_hits:
        findings.append(_mk_finding(
            "RHET-AI-VOCAB", "warn", "rhetoric", len(ai_hits),
            "replace LLM cliché vocabulary with concrete technical verbs and nouns",
            "Replace each flagged buzzword with the exact mechanism, measurement, or comparison.",
            ai_hits,
        ))

    # 7. RHET-BOOSTER-DENSITY (>=4 empty booster adverbs AND >=5.0/1k words on >=120 words)
    words = re.findall(r"[A-Za-z][A-Za-z'-]*", prose)
    n_words = max(1, len(words))
    booster_hits = [
        {"line": prose.count("\n", 0, m.start()) + 1, "snippet": m.group(0)}
        for m in _BOOSTER_RE.finditer(prose)
    ]
    booster_density = round(1000.0 * len(booster_hits) / n_words, 2)
    if len(words) >= 120 and len(booster_hits) >= 4 and booster_density >= 5.0:
        findings.append(_mk_finding(
            "RHET-BOOSTER-DENSITY", "warn", "rhetoric", len(booster_hits),
            f"empty booster adverb density {booster_density}/1k (>=5.0/1k); cut filler adverbs",
            "Delete empty transition/emphasis adverbs (notably/moreover/furthermore/crucially) and let the contrast carry the emphasis.",
            booster_hits,
        ))

    # 7b. RHET-PARTICIPLE-TAIL (trailing participial self-commentary: `, demonstrating/highlighting/underscoring that...`)
    pt_hits = [{"line": prose.count("\n", 0, m.start()) + 1, "snippet": m.group(0).strip()} for m in _PARTICIPLE_TAIL_RE.finditer(prose)]
    hc_hits = [{"line": prose.count("\n", 0, m.start()) + 1, "snippet": m.group(0).strip()} for m in _HIGH_CONF_TAIL_RE.finditer(prose)]
    if len(pt_hits) >= 2 or len(hc_hits) >= 1:
        merged_pt = pt_hits or hc_hits
        findings.append(_mk_finding(
            "RHET-PARTICIPLE-TAIL", "warn", "rhetoric", max(len(pt_hits), len(hc_hits)),
            "trailing participial self-commentary tells the reader how to interpret a stated observation",
            "End the sentence after the concrete observation or measurement and drop the trailing `, demonstrating/highlighting/underscoring ...` clause.",
            merged_pt,
        ))

    # 7c. RHYTHM-SYMMETRY-CRUTCH (metronome antithesis chains: Rather than/While/Instead of/Not only or 不是…而是/既…又)
    sym_hits = [{"line": prose.count("\n", 0, m.start()) + 1, "snippet": m.group(0).strip()[:75]} for m in _SYMMETRY_EN_RE.finditer(prose)]
    sym_hits.extend({"line": prose.count("\n", 0, m.start()) + 1, "snippet": m.group(0).strip()[:75]} for m in _SYMMETRY_ZH_RE.finditer(prose))
    sym_hits.sort(key=lambda x: x["line"])
    sym_rate = 1000.0 * len(sym_hits) / n_words
    if len(sym_hits) >= 3 and (len(words) <= 350 or sym_rate >= 8.0):
        findings.append(_mk_finding(
            "RHYTHM-SYMMETRY-CRUTCH", "warn", "rhythm", len(sym_hits),
            "repeated binary antithesis templates create a mechanical LLM cadence",
            "Break consecutive `Rather than/While/Not only` or `不是…而是/既…又` seesaws into direct asymmetric declarative sentences.",
            sym_hits,
        ))

    # 8. RHET-UNSUPPORTED-SIGNIFICANT (uses stat_view so `$p < 0.01$` & `95% CI` are preserved!)
    stat_sents = _split_sentences_with_lines(stat, 1)
    unsup_sig: list[dict[str, Any]] = []
    for idx, (ln, s) in enumerate(stat_sents):
        if _SIGNIFICANT_CLAIM_RE.search(s):
            window = " ".join(stat_sents[j][1] for j in range(max(0, idx - 1), min(len(stat_sents), idx + 2)))
            has_sig_p, has_nonsig_p = _eval_pvalues(window)
            if has_nonsig_p or (not has_sig_p and not _STAT_EVIDENCE_RE.search(window)):
                unsup_sig.append({"line": ln, "snippet": s[:90]})
    if unsup_sig:
        findings.append(_mk_finding(
            "RHET-UNSUPPORTED-SIGNIFICANT", "warn", "honesty", len(unsup_sig),
            "'significantly outperforms/improves' without nearby statistical test (p-value, CI, paired test, or error bar)",
            "Either add the statistical test (p-value / 95% CI / paired test) or replace 'significantly' with the exact numeric difference.",
            unsup_sig,
        ))

    # 9. RHET-EVASIVE-SPIN
    spin_hits: list[dict[str, Any]] = []
    for ln, s in stat_sents:
        m = _EVASIVE_SPIN_RE.search(s)
        if not m:
            continue
        # Allow "negligible degradation" / "acceptable trade-off" when an explicit numeric delta is given in the same sentence
        if re.search(r"negligible|acceptable", m.group(0), re.I) and re.search(r"\d+(?:\.\d+)?\s*(?:%|dB|ms|pt|x|\u00d7)", s):
            continue
        spin_hits.append({"line": ln, "snippet": m.group(0)})
    if spin_hits:
        findings.append(_mk_finding(
            "RHET-EVASIVE-SPIN", "warn", "honesty", len(spin_hits),
            "evasive euphemism hides a measured gap; report the actual delta and regime directly",
            "State the exact gap against the baseline and explain the condition under which it occurs rather than calling it 'competitive' or 'negligible'.",
            spin_hits,
        ))

    # 10–13. ACL 2027 ARR & Manuscript Honesty Checks (manuscript-scoped only!)
    lim_secs = [s for s in sections if s["key"] == "limitations"]
    if doc_scope == "manuscript":
        if eff_venue == "acl" and not lim_secs:
            findings.append(_mk_finding(
                "ARR-LIMITATIONS-MISSING", "blocker", "arr", 1,
                "ACL ARR requires a dedicated Limitations section before references",
                "Add a dedicated `\\section{Limitations}` summarizing failure regimes, assumptions, and scope bounds.",
                [{"line": 1, "snippet": "missing \\section{Limitations}"}],
            ))
        for lsec in lim_secs:
            if re.search(r"\\begin\{(?:figure|table)\*?\}|\\includegraphics\b", lsec["raw"], re.I):
                findings.append(_mk_finding(
                    "ARR-LIMITATIONS-CONTAMINATED", "blocker", "arr", 1,
                    "Limitations section must not contain new figures, tables, or main experimental results",
                    "Move the figure/table out of `\\section{Limitations}` into Experiments or Appendix.",
                    [{"line": lsec["start_line"], "snippet": lsec["title"]}],
                ))
        if len(words) >= 250 and not _BOUNDARY_HONESTY_RE.search(prose):
            findings.append(_mk_finding(
                "ARR-NO-BOUNDARY-HONESTY", "warn", "honesty", 1,
                "manuscript contains no discussion of failure modes, assumptions, or negative regimes",
                "State at least one concrete boundary condition or failure regime where the method degrades or does not apply.",
                [{"line": 1, "snippet": "no boundary/failure cues found"}],
            ))
        is_camera_ready = bool(_CAMERA_READY_RE.search(link))
        if not is_camera_ready:
            anon_hits: list[dict[str, Any]] = []
            for m in _ANON_REPO_URL_RE.finditer(link):
                owner = m.group(1).lower()
                if re.fullmatch(r"(?:anon(?:ymous)?(?:[-_][a-z0-9_-]+)?|placeholder|example|your[-_][a-z0-9_-]+)", owner):
                    continue
                anon_hits.append({"line": link.count("\n", 0, m.start()) + 1, "snippet": m.group(0)})
            for m in _SELF_CITE_LEAK_RE.finditer(link):
                anon_hits.append({"line": link.count("\n", 0, m.start()) + 1, "snippet": m.group(0)})
            for m in _ACK_SECTION_RE.finditer(link):
                before = link[max(0, m.start() - 120) : m.start()]
                if not re.search(r"\\if[a-z]*final", before, re.I):
                    anon_hits.append({"line": link.count("\n", 0, m.start()) + 1, "snippet": m.group(0)})
            if anon_hits:
                findings.append(_mk_finding(
                    "ARR-ANONYMITY-LEAK", "blocker", "arr", len(anon_hits),
                    "double-blind anonymity leak (non-anonymous repository URL, unguarded Acknowledgments, or first-person self-citation)",
                    "Replace personal repo links with an anonymous link, guard Acknowledgments behind camera-ready flag, and cite prior work in third person.",
                    anon_hits,
                ))

    # 14. Downgraded legacy H01-H28 + sense clashes + hyphenated compound rate (`nit`, never raises audit_risk)
    compounds = [w for w in words if "-" in w and not w.startswith("-") and not w.endswith("-")]
    compound_rate = round(1000.0 * len(compounds) / n_words, 1)
    if include_nits:
        for hid, pat, flags, alt in HABITS:
            hay = tex_cmds if hid in _TEX_CMD_HABITS else prose
            hits = []
            for m in re.finditer(pat, hay, flags=flags):
                lineno = hay.count("\n", 0, m.start()) + 1
                snippet = hay[max(0, m.start() - 24) : m.end() + 24].replace("\n", " ").strip()
                hits.append({"line": lineno, "snippet": snippet})
            if hits:
                findings.append(_mk_finding(hid, "nit", "habit", len(hits), alt, f"Prefer {alt}.", hits))
        for cid, pat, alt in _SENSE_CLASHES:
            hits = [
                {"line": prose.count("\n", 0, m.start()) + 1, "match": m.group(0)}
                for m in re.finditer(pat, prose, flags=re.I)
            ]
            if hits:
                findings.append(_mk_finding(cid, "nit", "clash", len(hits), alt, f"Rewrite: {alt}.", hits))
        if n_words >= 80 and compound_rate > 41.0:
            findings.append(_mk_finding(
                "COIN-HYPHEN-RATE", "nit", "habit", len(compounds),
                f"hyphenated compound rate {compound_rate}/1k > 41/1k; rewrite one-off compounds as plain phrases",
                "Unpack ad-hoc hyphenated modifiers into plain noun or prepositional phrases.",
                [{"line": 1, "match": w} for w in compounds[:6]],
            ))

    every_n = len(re.findall(r"\bevery\b", prose, re.I))
    each_n = len(re.findall(r"\beach\b", prose, re.I))
    counts = {
        "blocker": sum(1 for f in findings if f["severity"] == "blocker"),
        "warn": sum(1 for f in findings if f["severity"] == "warn"),
        "nit": sum(1 for f in findings if f["severity"] == "nit"),
    }
    audit_risk = "high" if counts["blocker"] > 0 else ("medium" if counts["warn"] >= 2 else ("low" if counts["warn"] == 0 else "medium"))
    return {
        "mode": "prose",
        "doc_scope": doc_scope,
        "venue": eff_venue,
        "is_latex": views["is_latex"],
        "words": len(words),
        "compound_rate_per_1k": compound_rate,
        "every_per_1k": round(1000.0 * every_n / n_words, 2),
        "each_per_1k": round(1000.0 * each_n / n_words, 2),
        "audit_risk": audit_risk,
        "audit_counts": counts,
        "metrics": {
            "sentences": len(valid_sent_lens),
            "sent_cv": sent_cv,
            "para_cv": para_cv,
            "booster_per_1k": booster_density,
            "sections": [s["key"] for s in sections],
        },
        "finding_count": sum(f["count"] for f in findings),
        "findings": findings,
    }


def load_text_with_inputs(path: Path) -> str:
    """Read a file (expanding local `\\input{}` / `\\include{}` once per file) or aggregate `.tex` files in a directory."""
    if path.is_dir():
        texs = sorted(p for p in path.rglob("*.tex") if ".gate_cache" not in p.parts)
        return "\n\n".join(p.read_text(encoding="utf-8-sig", errors="replace") for p in texs)
    visited: set[Path] = set()

    def _read_rec(p: Path) -> str:
        rp = p.resolve()
        if rp in visited or not rp.is_file():
            return ""
        visited.add(rp)
        raw = rp.read_text(encoding="utf-8-sig", errors="replace")

        def _repl(m: re.Match[str]) -> str:
            rel = m.group(1).strip()
            for cand in (rp.parent / rel, rp.parent / f"{rel}.tex"):
                if cand.is_file():
                    return "\n" + _read_rec(cand) + "\n"
            return m.group(0)

        return _TEX_INPUT_RE.sub(_repl, raw)

    return _read_rec(path)


def _max_table_data_rows(text: str) -> int:
    """Return the largest Markdown table data-row count in text (0 if no table)."""
    lines = text.splitlines()
    max_rows = 0
    i = 0
    while i < len(lines) - 1:
        if lines[i].lstrip().startswith("|") and _CHAT_TABLE_SEP_RE.match(lines[i + 1]):
            j = i + 2
            rows = 0
            while j < len(lines) and lines[j].lstrip().startswith("|"):
                rows += 1
                j += 1
            max_rows = max(max_rows, rows)
            i = j
        else:
            i += 1
    return max_rows


def _find_number_bricks(text: str) -> list[dict[str, Any]]:
    """Flag dense non-table prose paragraphs (>=140 chars with >=8 numeric tokens) that should be a compact table."""
    bricks: list[dict[str, Any]] = []
    for lineno, ln in enumerate(text.splitlines(), 1):
        s = ln.strip()
        if not s or s.startswith("|"):
            continue
        nums = _CHAT_NUM_TOKEN_RE.findall(s)
        if len(s) >= 140 and len(nums) >= 8:
            bricks.append({"line": lineno, "chars": len(s), "numbers": len(nums)})
    return bricks


def _find_backtick_spam(text: str) -> list[dict[str, Any]]:
    """Flag lines packing >=5 short inline backtick chips (creates noisy pill-speckled rendering in dark UIs)."""
    hits: list[dict[str, Any]] = []
    for lineno, ln in enumerate(text.splitlines(), 1):
        s = ln.strip()
        if not s or s.startswith("```"):
            continue
        ticks = _CHAT_INLINE_TICK_RE.findall(s)
        if len(ticks) >= 5:
            hits.append({"line": lineno, "count": len(ticks)})
    return hits


def check_chat(text: str, *, max_chars: int = 450) -> dict[str, Any]:
    """Check a supervisor chat summary against ml-paper-audit's plain-language constraints."""
    findings: list[dict[str, Any]] = []
    if _CHAT_FORMULA_RE.search(text):
        findings.append({"code": "CHAT-FORMULA", "count": len(_CHAT_FORMULA_RE.findall(text)), "prefer": "explain the relation in plain words without inline LaTeX formulas"})
    acronyms = sorted({m.group(1) for m in _CHAT_ACRONYM_RE.finditer(text) if m.group(1) not in _CHAT_COMMON_ACRONYMS})
    if len(acronyms) >= 3:
        findings.append({"code": "CHAT-ACRONYM-LOAD", "count": len(acronyms), "prefer": f"translate private/niche acronyms into plain words ({', '.join(acronyms[:6])})"})
    headings = _CHAT_HEADING_RE.findall(text)
    max_tbl_rows = _max_table_data_rows(text)
    if _CHAT_NUMBERED_HEADING_RE.search(text) or len(headings) >= 3 or max_tbl_rows > 5:
        findings.append({"code": "CHAT-REPORT-WALL", "count": 1, "prefer": "use at most one clean card header (`---` + `### HH:MM · topic`) and <=5-row tables; avoid numbered `### 1.` report walls"})
    bricks = _find_number_bricks(text)
    if bricks:
        findings.append({"code": "CHAT-NUMBER-BRICK", "count": len(bricks), "prefer": "do not cram >=8 numbers into a dense prose paragraph; present multi-arm metrics in a compact <=5-row table"})
    tick_spam = _find_backtick_spam(text)
    if tick_spam:
        findings.append({"code": "CHAT-BACKTICK-SPAM", "count": len(tick_spam), "prefer": "reserve inline backticks for commands/paths; write plain metrics, arrows, and short variables without backtick pills"})
    bold_colons = _CHAT_BOLD_COLON_RE.findall(text)
    if len(bold_colons) >= 3:
        findings.append({"code": "CHAT-BOLD-OUTLINE", "count": len(bold_colons), "prefer": "avoid multi-item '**Heading**:' outline lists in routine chat"})
    hype = _CHAT_HYPE_RE.findall(text)
    if hype:
        findings.append({"code": "CHAT-HYPE", "count": len(hype), "prefer": f"replace evaluative hype ({', '.join(hype[:4])}) with concrete numbers and baselines"})
    ref_opts = {next(g for g in m.groups() if g).upper() for m in _CHAT_OPTION_REF_RE.finditer(text)}
    def_opts = {next(g for g in m.groups() if g).upper() for m in _CHAT_OPTION_DEF_RE.finditer(text)}
    if ref_opts and (not (ref_opts <= def_opts) or len(def_opts) < 2):
        missing_str = "/".join(sorted(ref_opts))
        findings.append({
            "code": "CHAT-ORPHAN-OPTION",
            "count": len(ref_opts),
            "prefer": f"referenced option {missing_str} without listing explicit A/B options; write out each option (action + cost/tradeoff) before recommending one",
        })
    if len(text.strip()) > max_chars:
        findings.append({"code": "CHAT-TOO-LONG", "count": len(text.strip()), "prefer": f"trim routine chat summary toward <= {max_chars} chars and move detail behind links"})
    return {
        "mode": "chat",
        "chars": len(text.strip()),
        "finding_count": len(findings),
        "findings": findings,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Four-view plain-language, prose audit & machine-draft habit checker (0 LLM tokens).")
    ap.add_argument("file", nargs="?", type=Path, default=None, help="File or directory to inspect (reads stdin if omitted).")
    ap.add_argument("--mode", choices=("prose", "chat"), default="prose")
    ap.add_argument("--venue", choices=("auto", "acl", "icml", "neurips", "cvpr", "jmlr", "general"), default="auto")
    ap.add_argument("--no-nits", action="store_true", help="Suppress low-priority H01-H28 / sense-clash / hyphen nits.")
    ap.add_argument("--max-chars", type=int, default=450, help="Soft length budget for --mode chat.")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    raw = load_text_with_inputs(args.file) if args.file else sys.stdin.read()
    res = check_chat(raw, max_chars=args.max_chars) if args.mode == "chat" else check_prose(raw, venue=args.venue, include_nits=not args.no_nits)
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if res["mode"] == "prose":
        c = res["audit_counts"]
        print(f"PLAIN_CHECK [prose] risk={res['audit_risk']} scope={res['doc_scope']} venue={res['venue']} blocker={c['blocker']} warn={c['warn']} nit={c['nit']}")
        for f in res["findings"]:
            if f["severity"] in ("blocker", "warn"):
                print(f"  - [{f['severity'].upper()}][{f['code']}] L{f['line']} ({f['count']}) -> {f['rewrite']}")
        if c["nit"]:
            print(f"  + {c['nit']} advisory nit(s) (pass --json for line-level details, or --no-nits to hide)")
    else:
        print(f"PLAIN_CHECK [chat] findings={res['finding_count']}")
        for f in res["findings"]:
            print(f"  - [{f['code']}] ({f['count']}) -> {f['prefer']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
