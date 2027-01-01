"""Zero-forward-ref theory exposition, calibrated ML codename/bloat classifiers, and Abstract caliper (`rds.doc.audit_theory`).

Zero LLM tokens, stdlib-only. Lexicons and Group-LOOCV calibrated L2 logistic weights are loaded
from `rds/doc/data/terminology.json` via `rds.doc.tex_parse`.
"""

from __future__ import annotations

import json
import math
import re
import sys
from pathlib import Path
from typing import Any, Callable

sys.dont_write_bytecode = True

import rds.doc.tex_parse as tex_parse

_TERM = tex_parse.load_doc_data("terminology")

CODENAME_FEATURE_NAMES: tuple[str, ...] = tuple(_TERM["codename_feature_names"])
EXPOSITION_FEATURE_NAMES: tuple[str, ...] = tuple(_TERM["exposition_feature_names"])
DEFAULT_CODENAME_MODEL: dict[str, Any] = dict(_TERM["codename_ml_weights"])
DEFAULT_EXPOSITION_MODEL: dict[str, Any] = dict(_TERM["exposition_ml_weights"])
WAVE1_PILOT_BLOCKING_CODES: frozenset[str] = frozenset(_TERM["wave1_pilot_blocking_codes"])

_STD_ML_LEX: frozenset[str] = frozenset(_TERM["std_ml_lex"])
_CLASSIC_HYPHEN_EXEMPT: frozenset[str] = frozenset(_TERM["classic_hyphen_exempt"])
_METRIC_SPACE_PREFIXES: frozenset[str] = frozenset(_TERM["metric_space_prefixes"])
_EXP_HYPHEN_WORDS: frozenset[str] = frozenset(_TERM["exp_hyphen_words"])
_CANONICAL_EXACT_TERMS: frozenset[str] = frozenset(_TERM["canonical_exact_terms"])
_EPONYM_TOKENS: frozenset[str] = frozenset(_TERM["eponym_tokens"])
_METAPHOR_HEADS: frozenset[str] = frozenset(_TERM["metaphor_heads"])
_OBJECT_HEADS: frozenset[str] = frozenset(_TERM["object_heads"])
_COINAGE_HEADS: frozenset[str] = frozenset(_TERM["coinage_heads"])
_COINAGE_STOP: frozenset[str] = frozenset(_TERM["coinage_stop"])

THEORY_SECTION_CARD: dict[str, Any] = {
    "title": "Theory & Analysis One-Shot Card (Zero-Forward-Reference Ladder)",
    "moves": [
        "1. Strict 6-step zero-forward-reference ladder with ONE Running Toy Example: (1) Empirical Phenomenon -> "
        "(2) ONE Reusable Minimal Toy Object (climb n=1 -> n=2 -> general n) -> (3) Plain-Language Intuition "
        "(WHY the obstruction holds before symbols) -> (4) Single-Claim Theorem -> (5) 1-Sentence Key Trick + "
        "4-Line Proof Sketch or Counterexample -> (6) Numerical Verification.",
        "2. One theorem = one clear claim (target <=100w, hard ceiling <=160w): split multi-part checklist theorems "
        "into separate propositions with plain prose between them.",
        "3. Zero homemade coinages, lab codenames, or letter-coded taxonomies: check ML, dynamical-systems, "
        "control/system-ID, optimization, and signal textbooks first and adopt canonical names.",
        "4. Breathing equation rhythm: lift load-bearing equations to standalone display blocks (target 1 display "
        "equation per 150-300 prose words in math-heavy sections) instead of packing formulas inside sentences.",
        "5. Proof Roadmap & Sharpness: precede every proof with a 1-sentence Key Trick, state exact quantifiers and "
        "failure boundaries next to each theorem, and keep a 3-5 line proof sketch in main text.",
    ],
    "good_exemplar": (
        "[Yu & Zhang, JMLR 2026 / Telgarsky, COLT 2016] We first exhibit a two-point example showing why shallow "
        "maps fail to separate alternating inputs. Intuitively, each layer can only fold the domain once, so depth "
        "multiplies oscillation count exponentially. Theorem 1 formalizes this lower bound in 55 words, followed "
        "immediately by a four-line proof sketch and an explicit numeric check."
    ),
    "bad_antipattern": (
        "[Inverted Monolith + Codename Leak] Section 2 immediately opens with Theorem 1 (320 words, items (a)-(d)) "
        "referencing SoftmaxCoreBlock, Warm-Fixed, L8, CE 4.1, and NS-5 without prior intuition."
    ),
}

_ABSTRACT_RE = re.compile(r"\\begin\{abstract\}(.*?)\\end\{abstract\}", re.S | re.I)
_SUBSEC_HEAD_RE = re.compile(r"\\(?:sub)*section\*?(?:\[[^\]]*\])?\{(?:[^{}]|\{[^{}]*\})*\}")
_CODE_SUFFIX_RE = re.compile(
    r"(?:Block|Layer|Head|Cell|Core|Module|Kernel|Router|Mixer|Wrapper|Runner|Engine|Config|Gate|Pool|"
    r"Attn|Pipe|Pipeline|Probe|Harness|Tracker|Manager|Builder|Factory|Helper|Cache|State)$"
)
_RUN_PREFIX_RE = re.compile(
    r"^(?:Warm|Cold|Frozen|Unfrozen|Abl|Exp|Run|Arm|Track|Stage|Phase|Seed|Split|No|Bare|Raw|Aux|"
    r"Cfg|Var|Opt|Trk|CE|NS|S\d+|T\d+|R\d+|A\d+|V\d+|L\d+)(?:[-_ ]|$)"
)
_STD_TAG_RE = re.compile(
    r"^(?:CIFAR|VGG|ResNet|ImageNet|WikiText|GPT|BERT|ViT|Path|PG|Text|Top|Stage|Phase|Step|Part|Case|"
    r"Table|Figure|Section|Theorem|Lemma|Proposition|Corollary|Equation|Algorithm|Appendix|Layer|Block|"
    r"Head|Seed|Bank)[-_ ]?\d+[A-Za-z]?$",
    re.I,
)
_STRIP_CMDS_RE = re.compile(
    r"\\(?:setcounter|addtocounter|stepcounter|refstepcounter|newcounter)\{[^}]*\}(?:\{[^}]*\})?|"
    r"\\begin\{(?:wrapfigure|wraptable|subfigure|minipage|figure|table)\*?\}(?:\[[^\]]*\])?(?:\{[^}]*\}){0,2}|"
    r"\\(?:[a-zA-Z]*ref|label|cite[a-z]*|url|href|includegraphics|input|include|bibliographystyle|bibliography|"
    r"definecolor|usepackage|hypersetup|geometry|setlength|newtheorem|theoremstyle|numberwithin|"
    r"DeclareMathOperator|DeclarePairedDelimiter)\*?(?:\[[^\]]*\])*\{[^}]*\}"
)
_HEADING_CMD_RE = re.compile(
    r"\\(?:(?:sub)*section|paragraph|subparagraph|chapter|part)\*?(?:\[[^\]]*\])?\{(?:[^{}]|\{[^{}]*\})*\}"
)
_BACKMATTER_RE = re.compile(
    r"\\appendix\b|\\begin\{appendices\}|\\bibliography\b|\\begin\{thebibliography\}|"
    r"\\(?:(?:sub)*section|paragraph)\*?\{(?:Acknowledgments?|Acknowledgements?|Funding|References|"
    r"Broader\s+Impact|Ethics|Reproducibility)\b",
    re.I,
)
_NONPROSE_ENV_RE = re.compile(
    r"\\begin\{(equation|align|gather|multline|eqnarray|flalign|tabular\*?|tabularx|tabulary|longtable|"
    r"verbatim|lstlisting|minted|tikzpicture|algorithm|algorithmic)\*?\}.*?\\end\{\1\*?\}",
    re.S,
)
_FLOAT_ENV_RE = re.compile(
    r"\\begin\{(table|figure|tabular\*?|tabularx|tabulary|longtable|algorithm|algorithmic|verbatim|"
    r"lstlisting|minted|tikzpicture|wrapfigure|wraptable)\*?\}.*?\\end\{\1\*?\}",
    re.S,
)
_CAND_CODENAME_RE = re.compile(
    r"(?<![A-Za-z0-9_/-])("
    r"[A-Z][a-z]+[A-Z][A-Za-z0-9]*|[A-Z]{2,4} [1-9]\d*\.\d{1,2}"
    r"|(?:[A-Z]{2,5}|(?:Arm|Run|Exp|Abl|Cfg|Var|Opt|Trk|Mod|Ver))[-_]\d+(?:\.\d+)*[A-Za-z]?"
    r"|[A-Z]\d+(?:[_-][A-Za-z0-9]+)+|[A-Z]\d{1,2}(?!\.\d)"
    r"|[A-Z][a-z]+-[A-Z][a-z]+(?:-[A-Z0-9][A-Za-z0-9]*)?|[A-Za-z][A-Za-z0-9]*_[A-Za-z0-9_]+"
    r")(?![A-Za-z0-9_])"
)
_THM_ENV_RE = re.compile(
    r"\\begin\{(theorem|thm|theo|customthm|proposition|prop|lemma|lem|corollary|cor|customcor)\*?\}"
    r"(?:\[[^\]]*\])?(.*?)\\end\{\1\*?\}",
    re.S | re.I,
)
_DISP_EQ_RE = re.compile(
    r"\\begin\{(equation|align|gather|multline|eqnarray|flalign)\*?\}.*?\\end\{\1\*?\}|"
    r"(?<!\\)\\\[[\s\S]*?(?<!\\)\\\]|\$\$[\s\S]*?\$\$",
    re.S,
)
_INLINE_MATH_RE = re.compile(r"(?<!\\)\$(?!\$)([^$\n]{1,200})(?<!\\)\$|(?<!\\)\\\(([^\n]{1,200}?)(?<!\\)\\\)")
_XREF_PAREN_RE = re.compile(
    r"\(\s*(?:(?:see\s+|cf\.\s+|e\.g\.,?\s+|i\.e\.,?\s+)?(?:Eq\.?s?|Equations?|Thm\.?s?|Theorems?|Prop\.?s?|"
    r"Propositions?|Lem\.?s?|Lemmas?|Cor\.?s?|Corollaries|Sec\.?s?|Sections?|Fig\.?s?|Figures?|Tab\.?s?|"
    r"Tables?|Alg\.?s?|Algorithms?|App\.?s?|Appendix|Def\.?s?|Definitions?|Assumption|Remark|Example|Part|"
    r"Step|Case)\b[^()]{0,40}|[a-zA-Z0-9]{1,3}|[ivxIVX]{1,4}|(?:19|20)\d{2}[a-z]?|[^()]*\b(?:19|20)\d{2}\b[^()]*)\s*\)",
    re.I,
)
_ABBR_RE = re.compile(r"\b(et al|e\.g|i\.e|vs|Eq|Eqs|Fig|Figs|Tab|Sec|Thm|Prop|Lem|Def|App|cf)\.", re.I)
_TC_WORD = r"[A-Z][a-z]{1,22}(?:-[A-Z][a-z]{1,22})*"
_CAND_COINAGE_RE = re.compile(rf"\b({_TC_WORD}(?:\s+{_TC_WORD}){{1,4}})\b")
_EMPH_COINAGE_RE = re.compile(
    r"(?:\\(?:textbf|textit|emph)\*?\s*\{([^{}\n]{5,70})\}|``([^`'\n]{5,70})''|“([^”\n]{5,70})”)"
)
_CITE_NEAR_RE = re.compile(
    r"\\cite[a-zA-Z*]*\s*(?:\[[^\]]*\]\s*)*\{[^}]+\}|\([A-Z][A-Za-z]+\s+et\s+al\.,?\s*(?:19|20)\d{2}[a-z]?\)"
)
_CAL_SUB_RE = re.compile(
    r"\\(?:mathcal|mathscr|mathfrak)\{([A-Z])\}\s*_\s*(?:\{([^{}]{1,24})\}|(\\[A-Za-z]+|[A-Za-z0-9+\-]))"
)
_PURE_IDX_SUB_RE = re.compile(r"^(?:[ijklmnopqrstuvwxyzt]|\\[a-zA-Z]+)$")
_REGIME_SUB_RE = re.compile(r"(?:[<>]|\\(?:ge|geq|le|leq|infty|pm|mp)|[+\-]|\\(?:text|mathrm|mathsf)\{)")
_TAXON_WORD_RE = re.compile(
    r"\b(?:class(?:es)?|universality|regimes?|categor(?:y|ies)|taxonom(?:y|ies)|tiers?|partition(?:s|ed|ing)?)\b", re.I,
)
_TOP_THM_RE = re.compile(r"\\begin\{(?:theorem|thm|theo|customthm|proposition|prop)\*?\}", re.I)
_ALL_FORMAL_STMT_RE = re.compile(
    r"\\begin\{(?:theorem|thm|theo|customthm|proposition|prop|lemma|lem|corollary|cor)\*?\}", re.I,
)
_ABS_DISCLAIMER_CUE_RE = re.compile(
    r"\b(?:for\s+all\s+uniformly\s+Lipschitz|or\s+more\s+generally|under\s+the\s+(?:standing\s+)?regularity\s+condition|"
    r"for\s+fixed\s+positive|provided\s+that\s+[^.]{12,}\band\b|input-independent\s+token-local|"
    r"subject\s+to\s+the\s+standing\s+regularity)\b",
    re.I,
)
_BURIED_SUBITEM_RE = re.compile(
    r"\(\d+\)\s*\([a-z]\)\s*\((?:i|ii|iii|iv|v)\)|\\begin\{enumerate\}.*?\\begin\{enumerate\}.*?\((?:i|ii|iii|iv|v)\)",
    re.S | re.I,
)
_APOLOGY_CONCLUSION_RE = re.compile(
    r"\\section\*?(?:\[[^\]]*\])?\{\s*([^}]*\b(?:scope\s+boundaries|caveats\s+and\s+boundaries|discussion\s+and\s+limitations)\b[^}]*)\}",
    re.I,
)
_HEAVY_INLINE_OP_RE = re.compile(r"(?:=|\\le\b|\\leq\b|\\ge\b|\\geq\b|\\sum\b|\\int\b|\\prod\b|\\implies\b|\\iff\b|\\to\b|\\mapsto\b)")
_TRIVIAL_ABS_MATH_RE = re.compile(r"^\d+(?:\.\d+)?\s*(?:\\times\s*\d+|%|\\\%|\^\{\\circ\})?$")
_LIST_SEP_RE = re.compile(r"(?:,|，|、|\band\b|及|与)", re.I)
_ABS_TWO_COL_RE = re.compile(
    r"\\documentclass\s*\[[^\]]*\btwocolumn\b[^\]]*\]"
    r"|\\usepackage(?:\[[^\]]*\])?\{[^}]*\b(?:icml\d*|cvpr|iccv|aaai\d*|acl|emnlp|naacl|kdd|siggraph|ieee\w*)\b[^}]*\}",
    re.I,
)


def _sigmoid(z: float) -> float:
    return (1.0 / (1.0 + math.exp(-min(z, 60.0)))) if z >= 0.0 else ((ez := math.exp(max(z, -60.0))) / (1.0 + ez))


def fit_logistic_l2(
    xs: list[list[float]], ys: list[int], *, l2: float = 0.1, lr: float = 0.35,
    steps: int = 1000, sample_weights: list[float] | None = None,
) -> dict[str, Any]:
    """Fit standardized L2-regularized binary logistic regression via deterministic gradient descent."""
    if not xs or len(xs) != len(ys):
        raise ValueError("xs and ys must be non-empty and equal length")
    n, d = len(xs), len(xs[0])
    means = [sum(r[j] for r in xs) / n for j in range(d)]
    stds = [s if (s := math.sqrt(sum((r[j] - means[j]) ** 2 for r in xs) / max(1, n))) > 1e-6 else 1.0 for j in range(d)]
    zn = [[(r[j] - means[j]) / stds[j] for j in range(d)] for r in xs]
    sw = sample_weights if sample_weights is not None else [1.0] * n
    w_tot = max(1e-9, sum(sw))
    w, b = [0.0] * d, 0.0
    for _ in range(steps):
        gw, gb = [0.0] * d, 0.0
        for i in range(n):
            err = (_sigmoid(b + sum(w[j] * zn[i][j] for j in range(d))) - float(ys[i])) * sw[i]
            gb += err
            for j in range(d):
                gw[j] += err * zn[i][j]
        for j in range(d):
            w[j] -= lr * (gw[j] / w_tot + (l2 / w_tot) * w[j])
        b -= lr * (gb / w_tot)
    return {"w": w, "b": b, "means": means, "stds": stds}


def predict_logistic(
    x: list[float], model: dict[str, Any], feat_names: tuple[str, ...] | list[str] | None = None,
) -> tuple[float, list[tuple[str, float]]]:
    """Predict calibrated probability and sorted per-feature log-odds contributions."""
    w, b, means, stds = model["w"], float(model["b"]), model["means"], model["stds"]
    parts = [(x[j] - means[j]) / stds[j] * w[j] for j in range(len(w))]
    prob = _sigmoid(b + sum(parts))
    return (prob, sorted(zip(feat_names, parts), key=lambda kv: -kv[1])) if feat_names else (prob, [])


def group_loocv_logistic(
    rows: list[tuple[str, list[float], int]], *, l2: float = 0.1, lr: float = 0.35,
    steps: int = 1000, balanced: bool = True,
) -> list[tuple[str, int, float]]:
    """Run leave-one-group-out cross-validation returning `(group, y_true, y_prob)` per row."""
    out: list[tuple[str, int, float]] = []
    for g in sorted({r[0] for r in rows}):
        tr = [r for r in rows if r[0] != g]
        tr_y = [r[2] for r in tr]
        sw = None
        if balanced:
            np_, nn_ = max(1, sum(tr_y)), max(1, len(tr_y) - sum(tr_y))
            sw = [0.5 / np_ if y else 0.5 / nn_ for y in tr_y]
        model = fit_logistic_l2([r[1] for r in tr], tr_y, l2=l2, lr=lr, steps=steps, sample_weights=sw)
        for r in rows:
            if r[0] == g:
                prob, _ = predict_logistic(r[1], model)
                out.append((g, r[2], prob))
    return out


def _safe_plain(tex: str) -> str:
    s = re.sub(
        r"\\(?:(?:sub)*section|paragraph|caption|footnote|title|author|textbf|textit|emph|textsc|texttt|item)\*?(?:\[[^\]]*\])?\{",
        " {", tex,
    )
    return tex_parse.latex_to_text(tex_parse.strip_cites(re.sub(r"\\\\", " ", s)))


def _strip_main_body(raw: str) -> tuple[str, str]:
    s = tex_parse.strip_tex_comments(tex_parse.strip_comment_and_verbatim_envs(raw, preserve_newlines=True))
    title_txt = " ".join(re.findall(r"\\(?:title|icmltitle)(?:\[[^\]]*\])?\{((?:[^{}]|\{[^{}]*\})*)\}", s))
    if "\\begin{document}" in s:
        s = s.split("\\begin{document}", 1)[1].split("\\end{document}", 1)[0]
    s = tex_parse.mask_macro_defs(s)
    return _BACKMATTER_RE.split(s, maxsplit=1)[0], tex_parse.latex_to_text(title_txt)


def _clean_for_codenames(raw: str) -> tuple[str, str]:
    main, title_txt = _strip_main_body(raw)
    s = _HEADING_CMD_RE.sub(" ", _STRIP_CMDS_RE.sub(" ", _NONPROSE_ENV_RE.sub(" ", main)))
    s = tex_parse.mask_inline_math(re.sub(r"(?<!\\)\\\[[\s\S]*?(?<!\\)\\\]|\$\$[\s\S]*?\$\$", " ", s), " ; ")
    s = re.sub(r"\\[a-zA-Z]+(?:\s*[_^]\s*(?:\{[^}]*\}|[A-Za-z0-9]))+", " ", s)
    return _safe_plain(s), title_txt


def _codename_features(tok: str, plain: str, title_txt: str, first_pos: int) -> tuple[list[float], bool]:
    tl = tok.lower()
    if " " in tok and tok.split(" ", 1)[0] in _METRIC_SPACE_PREFIXES:
        return [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0, 1.0], True
    is_grant, is_conv = bool(re.search(r"\d{5,}", tok)), bool(re.fullmatch(r"conv\d+_\d+", tl))
    is_std = (
        tl in _STD_ML_LEX or tl.rstrip("s") in _STD_ML_LEX or tl in _CLASSIC_HYPHEN_EXEMPT
        or re.sub(r"[-_\s]", "", tl) in _STD_ML_LEX or is_grant or is_conv or bool(_STD_TAG_RE.fullmatch(tok))
    )
    camel_words = re.findall(r"[A-Z][a-z]+|[A-Z]+(?=[A-Z][a-z]|$)", tok)
    camel_depth = max(0, len(camel_words) - 1) if re.fullmatch(r"[A-Z][a-z]+[A-Z][A-Za-z0-9]*", tok) else 0
    has_code_suffix = 1.0 if (camel_depth >= 1 and _CODE_SUFFIX_RE.search(tok) and not is_std) else 0.0
    deep_camel = 1.0 if (camel_depth >= 2 and not is_std) else 0.0
    is_short_id = 1.0 if (
        not is_std and (
            bool(re.fullmatch(r"[A-Z]\d{1,2}", tok))
            or bool(re.fullmatch(r"(?:[A-Z]{2,4}|(?:Arm|Run|Exp|Abl|Cfg|Var|Opt|Trk|Mod|Ver))[-_ ]\d+(?:\.\d+)*[A-Za-z]?", tok))
            or bool(re.fullmatch(r"[A-Z]\d+(?:[_-][A-Za-z0-9]+)+", tok))
        )
    ) else 0.0
    has_sep_digit = 1.0 if (not is_std and bool(re.search(r"[-_ ]\d|\d[_-]", tok)) and not is_grant) else 0.0
    has_underscore = 1.0 if ("_" in tok and not is_std) else 0.0
    hyp_parts = tl.split("-") if "-" in tok and re.fullmatch(r"[A-Z][a-z]+-[A-Z][a-z]+(?:-[A-Z0-9][A-Za-z0-9]*)?", tok) else []
    exp_hyp = 1.0 if (
        len(hyp_parts) >= 2 and not is_std and sum(1 for p in hyp_parts if p in _EXP_HYPHEN_WORDS) >= 1
        and (sum(1 for p in hyp_parts if p in _EXP_HYPHEN_WORDS) >= 2
             or hyp_parts[0] in {"warm", "cold", "frozen", "unfrozen", "abl", "exp", "run", "arm", "base", "bare", "raw", "no"})
    ) else 0.0
    has_run_prefix = 1.0 if (not is_std and bool(_RUN_PREFIX_RE.match(tok))) else 0.0
    ctx, etok = plain[max(0, first_pos - 95) : first_pos + len(tok) + 35], re.escape(tok)
    defined_in_ctx = (
        bool(re.search(rf"(?<![A-Za-z0-9]){etok}(?![A-Za-z0-9])", title_txt))
        or bool(re.search(rf"\(\s*{etok}\s*\)", ctx))
        or bool(re.search(rf"\b(?:called|termed|named|denoted|dubbed|abbreviated|referred\s+to\s+as)\s+(?:the\s+|by\s+)?{etok}\b", ctx, re.I))
        or bool(re.search(rf"\b(?:denote|define|abbreviate|write|refer\s+to|label)\b[^.;\n]{{1,55}}\b(?:as|by)\s+(?:the\s+)?{etok}\b", ctx, re.I))
    )
    exempt_grounded = defined_in_ctx and not (has_code_suffix > 0.0 and deep_camel > 0.0)
    feats = [
        has_code_suffix, deep_camel, is_short_id, has_sep_digit, has_underscore,
        exp_hyp, has_run_prefix, 1.0 if is_std else 0.0, 1.0 if exempt_grounded else 0.0,
    ]
    return feats, exempt_grounded


def score_codename_token(
    tok: str, plain: str, title_txt: str = "", first_pos: int = 0, *, model: dict[str, Any] | None = None,
) -> tuple[float, list[tuple[str, float]]]:
    """Score a single candidate token for lab/code codename risk using the calibrated logistic model."""
    feats, exempt_grounded = _codename_features(tok, plain, title_txt, first_pos)
    if exempt_grounded:
        return 0.0, [("grounded", -1.0)]
    return predict_logistic(feats, model or DEFAULT_CODENAME_MODEL, CODENAME_FEATURE_NAMES)


def scan_codename_leaks(
    raw_tex: str, *, threshold: float = 0.70, allow_tokens: set[str] | None = None, model: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Scan main-body LaTeX prose for high-probability undefined internal code/run codenames."""
    plain, title_txt = _clean_for_codenames(raw_tex)
    allow_l = {a.strip().lower() for a in (allow_tokens or set()) if a and a.strip()}
    seen: dict[str, int] = {}
    for m in _CAND_CODENAME_RE.finditer(plain):
        seen.setdefault(m.group(1), m.start())
    hits: list[dict[str, Any]] = []
    for tok, pos in seen.items():
        if tok.lower() in allow_l:
            continue
        prob, drivers = score_codename_token(tok, plain, title_txt, pos, model=model)
        if prob >= threshold:
            line_no = 1
            if raw_m := re.search(rf"(?<![A-Za-z0-9_]){re.escape(tok)}(?![A-Za-z0-9_])", raw_tex):
                line_no = raw_tex.count("\n", 0, raw_m.start()) + 1
            hits.append({"token": tok, "prob": round(prob, 3), "line": line_no, "drivers": [k for k, v in drivers if v > 0.15][:3]})
    return sorted(hits, key=lambda h: (-h["prob"], h["line"], h["token"]))


def extract_exposition_features(
    raw_tex: str, *, allow_tokens: set[str] | None = None, tok_model: dict[str, Any] | None = None,
) -> tuple[list[float], dict[str, Any]]:
    """Extract the 8 standardized theory-exposition features & raw diagnostics from main-body LaTeX."""
    main, _ = _strip_main_body(raw_tex)
    thms = list(_THM_ENV_RE.finditer(main))
    n_thm = len(thms)
    chk = early = wall = 0
    thm_ws: list[int] = []
    chk_details: list[str] = []
    for idx, m in enumerate(thms):
        body = m.group(2)
        w = len(_safe_plain(body).split())
        thm_ws.append(w)
        items = len(re.findall(r"\\item\b", body))
        irom = len(re.findall(r"\(\s*(?:i|ii|iii|iv|v)\s*\)", tex_parse.mask_inline_math(body, " ")))
        if (items >= 4 and w >= 110) or (items >= 3 and w >= 150) or (irom >= 4 and w >= 140):
            chk += 1
            chk_details.append(f"{m.group(1)}#{idx + 1}({w}w/{max(items, irom)}pts)")
        prev_slice = main[max(0, m.start() - 1200) : m.start()]
        if (sec_ms := list(_SUBSEC_HEAD_RE.finditer(prev_slice))) and len(_safe_plain(prev_slice[sec_ms[-1].end() :]).split()) < 30:
            early += 1
        if idx > 0 and len(_safe_plain(main[thms[idx - 1].end() : m.start()]).split()) < 25:
            wall += 1
    n_deq = len(_DISP_EQ_RE.findall(main))
    prose_tex = _SUBSEC_HEAD_RE.sub(" ", _DISP_EQ_RE.sub(" ", _THM_ENV_RE.sub(" ", _FLOAT_ENV_RE.sub(" ", main))))
    n_inm = len(_INLINE_MATH_RE.findall(prose_tex))
    prose_plain = _safe_plain(_INLINE_MATH_RE.sub(" X ", prose_tex))
    words = len(re.findall(r"[A-Za-z]{2,}", prose_plain))
    w_denom = max(1, words)
    inm_k, w_per_eq = n_inm * 1000.0 / w_denom, w_denom / max(1, n_deq)
    sents = [x.strip() for x in re.split(r"(?<=[.!?])\s+", _ABBR_RE.sub(r"\1_", prose_plain)) if len(x.strip()) >= 20]
    l45_pct = sum(1 for x in sents if len(x.split()) >= 45) * 100.0 / max(1, len(sents))
    pn = sum(
        1 for pm in re.finditer(r"\(([^()]{2,200})\)", prose_plain)
        if not _XREF_PAREN_RE.fullmatch(pm.group(0))
        and any(not re.fullmatch(r"(?:19|20)\d{2}", x) for x in re.findall(r"(?<![A-Za-z0-9_])\d+(?:\.\d+)?(?![A-Za-z0-9_])", pm.group(1)))
    )
    pn_100 = pn * 100.0 / max(1, len(sents))
    cn_hits = scan_codename_leaks(raw_tex, allow_tokens=allow_tokens, model=tok_model)
    mean_w, max_w = ((sum(thm_ws) / n_thm) if n_thm else 0.0), (max(thm_ws) if n_thm else 0)
    f_vec = [
        (chk / n_thm) if n_thm else 0.0,
        max(0.0, mean_w - 90.0) / 100.0,
        max(0.0, max_w - 135.0) / 150.0,
        min(1.0, (early + wall) / max(1, n_thm)) if n_thm >= 2 else 0.0,
        max(0.0, inm_k - 65.0) / 35.0 * (1.0 if w_per_eq > 300.0 else 0.2),
        max(0.0, l45_pct - 11.0) / 15.0,
        max(0.0, pn_100 - 7.0) / 15.0,
        min(5.0, len(cn_hits) * 1000.0 / w_denom),
    ]
    meta = {
        "words": words, "n_thm": n_thm, "chk": chk, "chk_details": chk_details, "mean_w": round(mean_w, 1),
        "max_w": max_w, "early": early, "wall": wall, "n_deq": n_deq, "inm_k": round(inm_k, 1),
        "w_per_eq": round(w_per_eq, 1), "l45_pct": round(l45_pct, 1), "pn_100": round(pn_100, 1), "codename_hits": cn_hits,
    }
    return f_vec, meta


def score_exposition_risk(
    raw_tex: str, *, allow_tokens: set[str] | None = None,
    tok_model: dict[str, Any] | None = None, doc_model: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return calibrated ML exposition-risk probability, feature vector, raw stats, and top drivers."""
    f_vec, meta = extract_exposition_features(raw_tex, allow_tokens=allow_tokens, tok_model=tok_model)
    prob, drivers = predict_logistic(f_vec, doc_model or DEFAULT_EXPOSITION_MODEL, EXPOSITION_FEATURE_NAMES)
    return {
        "probability": round(prob, 4),
        "features": {k: round(v, 4) for k, v in zip(EXPOSITION_FEATURE_NAMES, f_vec)},
        "top_drivers": [(k, round(v, 3)) for k, v in drivers if v > 0.05][:3],
        "meta": meta,
    }


def scan_coined_jargon(raw_tex: str, *, allow_terms: set[str] | None = None) -> list[str]:
    """Detect uncited homemade compound metaphors & non-canonical operator coinages in main prose."""
    main, title_txt = _strip_main_body(raw_tex)
    prose_raw = _HEADING_CMD_RE.sub(" ", _NONPROSE_ENV_RE.sub(" ", _FLOAT_ENV_RE.sub(" ", main)))
    prose_raw = tex_parse.mask_inline_math(re.sub(r"(?<!\\)\\\[[\s\S]*?(?<!\\)\\\]|\$\$[\s\S]*?\$\$", " ", prose_raw), " ; ")
    allow_l = {a.strip().lower() for a in (allow_terms or set()) if a and a.strip()}
    title_l = title_txt.lower()
    hits: dict[str, str] = {}

    def _check_phrase(words: list[str], start: int, end: int, src: str, *, require_metaphor: bool = False) -> None:
        while words and words[0].lower() in _COINAGE_STOP:
            words = words[1:]
        if not (2 <= len(words) <= 5):
            return
        head_l = words[-1].lower().split("-")[-1]
        if head_l not in (_METAPHOR_HEADS if require_metaphor else _COINAGE_HEADS):
            return
        if require_metaphor and len(words) < 3 and not any("-" in w for w in words):
            return
        phrase = " ".join(words)
        pl = phrase.lower()
        if pl in _CANONICAL_EXACT_TERMS or pl in allow_l or pl in title_l:
            return
        if len(words) == 2 and words[0].lower() in _EPONYM_TOKENS:
            return
        if _CITE_NEAR_RE.search(src[max(0, start - 45) : min(len(src), end + 95)]):
            return
        hits.setdefault(pl, phrase)

    for em in _EMPH_COINAGE_RE.finditer(prose_raw):
        span_txt = next((g for g in em.groups() if g is not None), "").strip()
        if re.fullmatch(r"[A-Za-z][a-z]{1,22}(?:-[A-Za-z][a-z]{1,22})*(?:\s+[A-Za-z][a-z]{1,22}(?:-[A-Za-z][a-z]{1,22})*){1,4}", span_txt):
            _check_phrase(span_txt.split(), em.start(), em.end(), prose_raw, require_metaphor=True)
    prose_keep = re.sub(r"\\(?:textbf|textit|emph|textsc|underline)\*?\s*\{([^{}]*)\}", r"\1", prose_raw)
    for m in _CAND_COINAGE_RE.finditer(prose_keep):
        _check_phrase(m.group(1).split(), m.start(), m.end(), prose_keep, require_metaphor=False)
    return list(hits.values())


def scan_adhoc_class_codes(raw_tex: str, *, allow_terms: set[str] | None = None) -> list[dict[str, Any]]:
    """Detect ad-hoc calligraphic taxonomy classes (e.g. \\mathcal{U}_0, \\mathcal{U}_{>0}, \\mathcal{U}_\\infty)."""
    main, _ = _strip_main_body(raw_tex)
    allow_u = {a.strip().lstrip("\\") for a in (allow_terms or set()) if a and a.strip()}
    by_letter: dict[str, list[str]] = {}
    positions: dict[str, list[int]] = {}
    for m in _CAL_SUB_RE.finditer(main):
        letter = m.group(1)
        if letter in {"L", "D", "O", "N"} or letter in allow_u or f"mathcal{{{letter}}}" in allow_u:
            continue
        sub = (m.group(2) if m.group(2) is not None else m.group(3)).strip()
        if _PURE_IDX_SUB_RE.fullmatch(sub) and sub != r"\infty":
            continue
        subs = by_letter.setdefault(letter, [])
        if sub not in subs:
            subs.append(sub)
        positions.setdefault(letter, []).append(m.start())
    out: list[dict[str, Any]] = []
    for letter, subs in by_letter.items():
        has_regime = any(_REGIME_SUB_RE.search(s) or s == "0" for s in subs) and any(_REGIME_SUB_RE.search(s) for s in subs)
        if len(subs) < 2 or (len(subs) == 2 and not has_regime):
            continue
        if has_regime or any(_TAXON_WORD_RE.search(main[max(0, p - 200) : min(len(main), p + 200)]) for p in positions[letter]):
            out.append({"symbol": f"\\mathcal{{{letter}}}", "subscripts": subs[:6]})
    return out


def scan_edge_erosion(raw_tex: str) -> list[tuple[str, str]]:
    """Detect 55w+ Abstract disclaimer contracts, buried `(3)(b)(iii)` items, and apology conclusions."""
    main, _ = _strip_main_body(raw_tex)
    warns: list[tuple[str, str]] = []
    if m_abs := _ABSTRACT_RE.search(main):
        for raw_s in re.split(r"(?<=[.!?])\s+", _safe_plain(m_abs.group(1))):
            words, cues = re.findall(r"[A-Za-z0-9]+", raw_s), _ABS_DISCLAIMER_CUE_RE.findall(raw_s)
            if (len(words) >= 38 and len(cues) >= 2) or (len(words) >= 55 and (len(cues) >= 1 or raw_s.count("(") >= 2)):
                warns.append((
                    "EDGE-ABSTRACT-DISCLAIMER-CLAUSE",
                    f"Abstract sentence is {len(words)} words stuffed with technical regularity caveats ({raw_s[:95]!r}); "
                    "state the sharp phenomenon & law in plain words and move regularity constants to Standing Setup / Remark",
                ))
                break
    for m_thm in _THM_ENV_RE.finditer(main):
        if _BURIED_SUBITEM_RE.search(m_thm.group(2)):
            warns.append((
                "EDGE-BURIED-SEPARATION-SUBITEM",
                "Theorem buries claims in 3-level nested sub-items (e.g. `(3)(b)(iii)` / nested enumerate); "
                "promote sharp separations to standalone single-claim theorems and move edge details to a trailing Remark",
            ))
            break
    if m_apol := _APOLOGY_CONCLUSION_RE.search(main):
        warns.append((
            "EDGE-APOLOGY-CONCLUSION-HEADING",
            f"Concluding section titled `{m_apol.group(1).strip()}` reads like a defensive disclaimer contract; "
            "close with `Concluding Remarks and Open Problems`",
        ))
    return warns


def scan_abstract_math_soup(abs_raw: str) -> str:
    """Return diagnostic reason when an Abstract packs display math or heavy inline formula soup."""
    if _DISP_EQ_RE.search(abs_raw):
        return "display math inside Abstract"
    spans = [(m.group(1) if m.group(1) is not None else m.group(2)).strip() for m in _INLINE_MATH_RE.finditer(abs_raw)]
    non_triv = [s for s in spans if not _TRIVIAL_ABS_MATH_RE.fullmatch(s)]
    long_eqs = [s for s in non_triv if len(s) >= 24 and _HEAVY_INLINE_OP_RE.search(s)]
    return f"{len(non_triv)} inline math spans ({len(long_eqs)} inline equations >=24c)" if (len(non_triv) >= 5 or len(long_eqs) >= 2) else ""


def measure_abstract(raw_tex: str) -> dict[str, Any]:
    """Single-source Abstract gauge: hyphen-split words, sentence lengths, side-clause stuffing & arXiv 1,920-char budget."""
    clean = tex_parse.strip_tex_comments(raw_tex or "")
    m_abs = _ABSTRACT_RE.search(clean)
    if not m_abs:
        return {"present": False, "words": 0, "band": "none", "gauge": "no \\begin{abstract} found"}
    abs_inner = tex_parse.strip_cites(m_abs.group(1)).strip()
    paras = [p.strip() for p in re.split(r"(?:\r?\n\s*){2,}|\\par\b", abs_inner) if tex_parse.latex_to_text(p).strip()]
    n_paras = max(1, len(paras))
    em_dashes = len(re.findall(r"(?<!-)-{3}(?!-)|—|\u2014", abs_inner))
    abs_plain = " ".join(_safe_plain(abs_inner).split())
    dash_split_plain = re.sub(r"--+|—|\u2014", " ", abs_plain)
    side_ins = len(re.findall(r"\([^()]{20,}\)", abs_plain)) + (em_dashes + 1) // 2
    words = len(re.findall(r"[A-Za-z0-9][A-Za-z0-9_'-]*", dash_split_plain))
    lex_w = len(re.findall(r"[A-Za-z0-9]+(?:'[A-Za-z]+)?", abs_plain))
    zh_c, arxiv_c = len(re.findall(r"[\u4e00-\u9fff]", abs_plain)), len(abs_plain)
    sent_safe = _ABBR_RE.sub(lambda m: m.group(1) + "_DOT_", dash_split_plain)
    sents = [s.replace("_DOT_", ".").strip() for s in re.split(r"(?<=[.!?。！？])\s+", sent_safe) if s.strip()]
    max_sw = max((len(re.findall(r"[A-Za-z0-9][A-Za-z0-9_'-]*", s)) for s in sents), default=0)
    two_col = bool(_ABS_TWO_COL_RE.search(clean))
    overlong = bool(
        words > 250 or zh_c > 380 or arxiv_c > 1_920 or n_paras > 1
        or (lex_w > 268 and arxiv_c > 1_750) or (two_col and words > 235)
    )
    stuffed = bool(max_sw >= 52 or (words >= 185 and side_ins >= 4))
    band = "overlong" if overlong else ("warn" if (words > 200 or stuffed or arxiv_c > 1_700) else "crisp")
    tag = (
        "OVERLONG — relocate sub-extensions to §1/Body" if band == "overlong"
        else ("TRIM -> 130-190w target" if band == "warn" else "OK: 130-190w target")
    )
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
        out.append((
            "NARR-ABSTRACT-OVERLONG",
            f"abstract: Abstract is {w}w/{zh}zh ({ac} chars; >250w/380zh ceiling); "
            "compress toward 140-190 words by moving sub-extensions to §1/Body",
        ))
    elif g["is_two_col"] and w > 200:
        out.append((
            "NARR-ABS-2COL-LONG",
            f"abstract: 2-column Abstract is {w}w (>200w target); "
            "trim bookkeeping/secondary numbers to <=200w while keeping 4-beat zero-math flow",
        ))
    if msw >= 52 or (w >= 185 and si >= 4):
        out.append((
            "NARR-ABS-STUFFING",
            f"abstract: Abstract packs a {msw}w sentence / {si} parenthetical-or-dash side clauses; "
            "keep 4-6 crisp sentences (max <=42w) without `(including ...)` lists",
        ))
    return out


def scan_shopping_list_sentences(text: str) -> list[str]:
    """Detect Beat-4 / Intro inventory sentences cramming >=2 semicolons and >=6 list separators."""
    hits: list[str] = []
    for raw_s in re.split(r"(?<=[.!?。！？])\s+|\n\s*\n", text or ""):
        s = " ".join(raw_s.strip().split())
        if not s or (s.count(";") + s.count("；")) < 2:
            continue
        if len(_LIST_SEP_RE.findall(s)) >= 6 and (len(re.findall(r"[A-Za-z0-9]+", s)) >= 52 or len(re.findall(r"[\u4e00-\u9fff]", s)) >= 70):
            hits.append(s[:110])
    return hits


def scan_blueprint_hygiene(paper_dir: Path) -> dict[str, Any]:
    """Audit `blueprint.md` for Beat-4 shopping lists, multi-claim figures, and `.rds/pitch_receipt.json` freshness."""
    pdir = paper_dir.expanduser().resolve()
    pdir = pdir.parent if pdir.is_file() else pdir
    bp = pdir / "blueprint.md"
    warns: list[tuple[str, str]] = []
    if not bp.is_file():
        return {"has_blueprint": False, "has_pitch_receipt": False, "warnings": warns}
    txt = bp.read_text(encoding="utf-8-sig", errors="replace")
    if shop := scan_shopping_list_sentences(txt):
        warns.append((
            "BLUEPRINT-SHOPPING-LIST",
            f"blueprint.md packs >=6 sub-claims across semicolon clauses ({shop[0]!r}); "
            "select 3-5 load-bearing main claims, move secondary closures to a Main|Appendix|Cut table, and keep Beat 4 <=2 plain sentences",
        ))
    for ln in txt.splitlines():
        if re.search(r"一眼结论|1-sentence\s+takeaway|takeaway\s*:", ln, re.I) and len(_LIST_SEP_RE.findall(ln)) >= 3:
            if len(re.findall(r"[A-Za-z0-9]+", ln)) >= 35 or len(re.findall(r"[\u4e00-\u9fff]", ln)) >= 45:
                warns.append(("BLUEPRINT-SHOPPING-LIST", "blueprint.md Figure takeaway packs >=3 separate claims into one figure; enforce 1 figure = 1 central visual takeaway"))
                break
    rec_p = pdir / ".rds" / "pitch_receipt.json"
    has_rec = rec_p.is_file()
    if has_rec:
        try:
            rec = json.loads(rec_p.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            rec = {}
        if isinstance(rec, dict):
            if rec.get("ready_to_draft") is False:
                warns.append(("STAGE0-PITCH-UNREADY", "`.rds/pitch_receipt.json` has `ready_to_draft=false`; fix Stage-0 pitch gaps before drafting .tex"))
            rec_mt = int(rec.get("blueprint_mtime_ns") or 0)
            if rec_mt and bp.stat().st_mtime_ns > rec_mt + 1_000_000_000:
                warns.append(("STAGE0-PITCH-STALE", "`blueprint.md` was modified after `.rds/pitch_receipt.json`; re-run `rds review <dir> --mode pitch`"))
    return {"has_blueprint": True, "has_pitch_receipt": has_rec, "warnings": warns}


def evaluate_wave1_pilot(paper_dir: Path, warnings: list[str], *, cfg: dict[str, Any] | None = None) -> list[str]:
    """Promote front-door, Page-1, math-soup, shopping-list & Stage-0 warnings to blocking Wave-1 Pilot errors."""
    conf = cfg or {}
    errs: list[str] = []
    seen: set[str] = set()
    for raw_w in warnings:
        w = re.sub(r"^(?:(?:gate|narrative|behavior|formal):\s*)+", "", raw_w.strip())
        if w.split(" ", 1)[0].rstrip(":") in WAVE1_PILOT_BLOCKING_CODES and w not in seen:
            seen.add(w)
            errs.append(f"wave1_pilot: {w}")
    bp_info = scan_blueprint_hygiene(paper_dir)
    for code, msg in bp_info["warnings"]:
        full = f"{code} {msg}"
        if full not in seen:
            seen.add(full)
            errs.append(f"wave1_pilot: {full}")
    if bp_info["has_blueprint"] and not bp_info["has_pitch_receipt"] and not conf.get("skip_pitch_receipt"):
        errs.append(
            "wave1_pilot: STAGE0-PITCH-MISSING blueprint.md exists without `.rds/pitch_receipt.json`; "
            "run `rds review <dir> --mode pitch` before Wave 2"
        )
    return errs


def check_theory_exposition(
    main_files: list[tuple[str, str]], main_body: str, emit_warn: Callable[[str, str], None], *, cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run zero-forward-ref theory exposition checks & calibrated ML risk/codename/coinage gates."""
    conf = cfg or {}
    allow_toks: set[str] = {
        str(x).strip() for key in ("codename_allow", "terminology_allow")
        for x in (conf.get(key) or []) if isinstance(x, str) and x.strip()
    }
    if isinstance(raw_terms := conf.get("terms") or {}, dict):
        allow_toks.update(str(k).strip() for k in raw_terms if str(k).strip())
    scored = score_exposition_risk(main_body, allow_tokens=allow_toks)
    meta = scored["meta"]
    if meta["chk"] >= 1:
        emit_warn(
            "THEOREM-CHECKLIST",
            f"main body has {meta['chk']}/{meta['n_thm']} monolithic multi-part checklist theorem(s) "
            f"({', '.join(meta['chk_details'][:4])}); split into single-claim propositions preceded by plain intuition",
        )
    if meta["max_w"] > 200 or (meta["n_thm"] >= 2 and meta["mean_w"] > 150.0):
        emit_warn(
            "THEOREM-BLOAT",
            f"main-body theorems are oversized (mean={meta['mean_w']}w, max={meta['max_w']}w across "
            f"{meta['n_thm']} statements; classic ceiling <=122w); compress to single-claim statements and move details to Appendix",
        )
    if meta["early"] >= 2 or meta["wall"] >= 2 or (meta["early"] + meta["wall"] >= 3):
        emit_warn(
            "THEOREM-NO-INTUITION",
            f"inverted theory order ({meta['early']} section-opening theorems with <30w lead-in, "
            f"{meta['wall']} adjacent theorem walls <25w apart); follow Phenomenon -> Minimal Object -> Intuition -> Theorem -> Sketch",
        )
    if meta["words"] >= 400 and meta["inm_k"] > 85.0 and meta["w_per_eq"] > 320.0:
        emit_warn(
            "THEORY-EQ-RHYTHM",
            f"dense inline math ({meta['inm_k']}/1k words) with sparse display equations ({meta['w_per_eq']} w/eq); "
            "lift key formulas to display blocks and explain mechanics in plain prose first",
        )
    title_all = " ".join(re.findall(r"\\(?:title|icmltitle)(?:\[[^\]]*\])?\{((?:[^{}]|\{[^{}]*\})*)\}", main_body))
    seen_cn: set[str] = set()
    file_cn_hits: list[dict[str, Any]] = []
    for rel, raw in main_files:
        probe_raw = (f"\\title{{{title_all}}}\n" + raw) if (title_all and "\\title" not in raw) else raw
        for h in scan_codename_leaks(probe_raw, allow_tokens=allow_toks):
            kl = h["token"].lower()
            if kl in seen_cn:
                continue
            seen_cn.add(kl)
            ln = 1
            if rm := re.search(rf"(?<![A-Za-z0-9_]){re.escape(h['token'])}(?![A-Za-z0-9_])", raw):
                ln = raw.count("\n", 0, rm.start()) + 1
            file_cn_hits.append({"file": rel, "line": ln, **h})
    if file_cn_hits:
        preview = ", ".join(f"{h['token']!r} ({h['file']}:{h['line']}, p={h['prob']:.2f})" for h in file_cn_hits[:6])
        emit_warn(
            "CODE-RUN-CODENAME",
            f"{len(file_cn_hits)} undefined lab/code codename(s) in prose ({preview}); "
            "replace with plain descriptive phrases or explicitly define non-code notation at first use",
        )
    if meta["words"] >= 300 and scored["probability"] >= 0.65:
        drv_s = ", ".join(f"{k}({v:+.2f})" for k, v in scored["top_drivers"]) or "combined_risk"
        emit_warn(
            "THEORY-EXPOSITION-RISK",
            f"calibrated ML exposition risk p={scored['probability']:.2f} (>=0.65; top drivers: {drv_s}); "
            "re-order along Phenomenon -> Minimal Object -> Intuition -> Single-Claim Theorem -> Sketch -> Numerics",
        )
    coined_hits = scan_coined_jargon(main_body, allow_terms=allow_toks)
    if len(coined_hits) >= 2:
        emit_warn(
            "CONCEPT-COINED-JARGON",
            f"{len(coined_hits)} uncited coined compound terms ({', '.join(repr(x) for x in coined_hits[:5])}); "
            "check textbooks (`rds frontier align`) and adopt canonical names",
        )
    class_hits = scan_adhoc_class_codes(main_body, allow_terms=allow_toks)
    if class_hits:
        cls_s = "; ".join(f"{c['symbol']}_{{{', '.join(c['subscripts'])}}}" for c in class_hits[:3])
        emit_warn("CONCEPT-AD-HOC-CLASS-CODE", f"ad-hoc calligraphic taxonomy classes ({cls_s}); name standard operator/regime properties directly in plain words")
    secs = list(_SUBSEC_HEAD_RE.finditer(main_body))
    front_cut = secs[1].start() if len(secs) >= 2 else min(len(main_body), 12_000)
    if shop_hits := scan_shopping_list_sentences(_safe_plain(_FLOAT_ENV_RE.sub(" ", _DISP_EQ_RE.sub(" ", main_body[:front_cut])))):
        emit_warn(
            "INTRO-SHOPPING-LIST",
            f"Abstract/Intro sentence packs >=6 sub-claims across semicolon clauses ({shop_hits[0]!r}); "
            "keep 3-5 load-bearing main claims and write Beat 4 in <=2 plain sentences",
        )
    n_top_thm, n_all_stmt = len(_TOP_THM_RE.findall(main_body)), len(_ALL_FORMAL_STMT_RE.findall(main_body))
    eff_stmt = max(n_top_thm, n_all_stmt if n_all_stmt >= 9 else 0)
    if meta["words"] <= 7_500 and eff_stmt >= 9 and (meta["words"] / max(1, eff_stmt)) < 550.0 and not conf.get("allow_dense_theorems"):
        emit_warn(
            "THEOREM-MAIN-OVERLOAD",
            f"main body packs {eff_stmt} formal statements into {meta['words']} prose words ({meta['words'] // max(1, eff_stmt)}w/statement); "
            "select 3-5 headline theorems for main text and move helper lemmas to Appendix",
        )
    for e_code, e_msg in scan_edge_erosion(main_body):
        emit_warn(e_code, e_msg)
    return {
        "probability": scored["probability"], "top_drivers": scored["top_drivers"],
        "codename_count": len(file_cn_hits), "coined_jargon": coined_hits, "adhoc_class_codes": class_hits,
        "n_thm": meta["n_thm"], "n_top_thm": n_top_thm, "mean_thm_words": meta["mean_w"], "max_thm_words": meta["max_w"],
    }
