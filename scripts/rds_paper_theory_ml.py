"""Zero-forward-ref theory exposition & ML codename/bloat gate (0 LLM tokens, stdlib-only).

Combines deterministic theorem-order/bloat rules with two calibrated pure-Python L2 logistic
classifiers (Group-LOOCV calibrated on 8 classical ML/theory arXiv papers -> 0/8 FP):
  1. `CODE-RUN-CODENAME`: token-level logistic scorer flagging undefined lab/code/run tags
     (e.g., CamelCase code classes, ungrounded `L8`/`NS-5`/`CE 4.1`/`Warm-Fixed`/`Arm-2`/`S2_G1`).
  2. `THEORY-EXPOSITION-RISK`: document-level 8-feature L2 logistic scorer catching multi-axis
     monolithic-theorem / inverted-order / lab-report prose with log-odds `top_drivers`.
"""

from __future__ import annotations

import math
import re
import sys
from pathlib import Path
from typing import Any, Callable

sys.dont_write_bytecode = True
_PW_SCRIPTS = str(Path(__file__).resolve().parents[1] / "skills" / "paper-write" / "scripts")
if _PW_SCRIPTS not in sys.path:
    sys.path.insert(0, _PW_SCRIPTS)

import latex_text  # noqa: E402

THEORY_SECTION_CARD: dict[str, Any] = {
    "title": "Theory & Analysis One-Shot Card (Zero-Forward-Reference Ladder)",
    "moves": [
        "1. Strict 6-step zero-forward-reference ladder: (1) Empirical Phenomenon -> (2) Minimal Toy Object "
        "-> (3) Plain-Language Intuition (WHY the obstruction holds before symbols) -> (4) Single-Claim Theorem "
        "-> (5) Immediate Minimal Counterexample or 4-Line Proof Sketch -> (6) Numerical Verification.",
        "2. One theorem = one clear claim (target <=100w, hard ceiling <=160w): never dump 3-4 part checklist "
        "theorems with dense inline math; split orthogonal claims into separate propositions with plain prose between them.",
        "3. Zero lab/code codenames in running prose: translate internal run tags, counterexample codes, and "
        "code classes (e.g., `Warm-Fixed`, `L8`, `CE 4.1`, `NS-5`, `SoftmaxCoreBlock`, `S2_G1`) into plain descriptive "
        "English (e.g., 'warm-started fixed-horizon variant', '8-layer baseline', 'the two-token counterexample').",
        "4. Breathing equation rhythm: lift load-bearing equations to standalone display blocks (target 1 display "
        "equation per 150-300 prose words in heavy-math sections) instead of packing formulas inside prose sentences.",
        "5. State exact quantifiers, assumptions, and failure boundary directly next to each theorem; put long "
        "algebraic derivations and complete proof chains in the Appendix while keeping a 3-5 line proof idea in main text.",
    ],
    "good_exemplar": (
        "[Yu & Zhang, JMLR 2026 / Telgarsky, COLT 2016] We first exhibit a two-point example showing why shallow "
        "maps fail to separate alternating inputs. Intuitively, each layer can only fold the domain once, so depth "
        "multiplies oscillation count exponentially. Theorem 1 formalizes this lower bound in 55 words, followed "
        "immediately by a four-line proof sketch and an explicit numeric check."
    ),
    "bad_antipattern": (
        "[LLM Inverted Monolith + Codename Leak] Section 2 immediately opens with Theorem 1 (320 words, items (a)-(d)) "
        "referencing SoftmaxCoreBlock, Warm-Fixed, L8, CE 4.1, and NS-5 without prior intuition, followed directly by "
        "Theorem 2 (290 words) and zero main-text proof sketches or counterexamples."
    ),
}

CODENAME_FEATURE_NAMES: tuple[str, ...] = (
    "code_suffix", "deep_camel", "short_id", "sep_digit", "underscore",
    "exp_hyphen", "run_prefix", "std_ml", "grounded",
)

EXPOSITION_FEATURE_NAMES: tuple[str, ...] = (
    "thm_checklist_frac", "thm_mean_excess", "thm_max_excess", "thm_inverted_rate",
    "inline_math_soup", "long_sent_rate", "paren_num_excess", "codename_rate",
)

# Calibrated via `fit_logistic_l2` with Group-LOOCV across 8 classical arXiv papers + 12 pre-AI abstracts (0/8 classic FP).
DEFAULT_CODENAME_MODEL: dict[str, Any] = {
    "w": [0.4534, 0.4534, 0.5712, 0.3840, 0.6140, 0.5146, 0.4318, -1.5621, -1.2675],
    "b": -1.6723,
    "means": [0.0550, 0.0550, 0.1193, 0.1101, 0.0550, 0.0550, 0.1743, 0.6789, 0.1009],
    "stds": [0.2281, 0.2281, 0.3241, 0.3130, 0.2281, 0.2281, 0.3794, 0.4669, 0.3012],
}

# Calibrated via `fit_logistic_l2` with Group-LOOCV across 8 classical arXiv papers (max classic LOOCV prob = 0.137).
DEFAULT_EXPOSITION_MODEL: dict[str, Any] = {
    "w": [0.2909, 0.3023, 0.2708, 0.2711, 0.2520, 0.4178, 0.4477, 0.4113],
    "b": -0.3597,
    "means": [0.1326, 0.3136, 0.2692, 0.2008, 0.2556, 0.1958, 0.2270, 0.3792],
    "stds": [0.2105, 0.4617, 0.4337, 0.2256, 0.3905, 0.2412, 0.3741, 0.6562],
}

_STD_ML_LEX = frozenset(
    (
        "relu gelu silu elu swiglu geglu vit vits resnet resnets alexnet convnet convnets convnext convnexts "
        "fitnet densenet mobilenet unet imagenet wordnet wikitext wikitext103 wikitext2 treebank cifar cifar10 "
        "cifar100 mnist svhn coco squad glue race drop piqa boolq pg19 ruler mbpp aime gpqa bbh hellaswag fineweb "
        "musedata winogrande sciq openbookqa lambada gsm8k humaneval vgg bert roberta gpt llama mistral qwen gemma "
        "pythia mamba adamw rmsprop adagrad layernorm rmsnorm batchnorm groupnorm softmax flashattention "
        "flexattention pytorch tensorflow numpy scipy jax triton cuda cudnn openmp openai github latex bibtex "
        "arxiv sentencepiece wordpiece bpe lora qlora rope alibi kv mmlu bleu rouge psnr ssim mlperf phd ieee "
        "acm neurips icml iclr cvpr iccv eccv acl emnlp tacl jmlr colt aistats aaai uai math l0 l1 l2 a100 h100 "
        "h200 v100 l4 t4 rtx tpu gpu cpu fp16 fp32 bf16 int8 int4 1d 2d 3d 4d top1 top5 mckean"
    ).split()
)

_CLASSIC_HYPHEN_EXEMPT = frozenset(
    (
        "fokker-planck runge-kutta gauss-newton allen-cahn cucker-smale lie-trotter benamou-brenier "
        "gilbert-varshamov hessian-free cahn-hilliard hegselmann-krause patlak-keller-segel graph-structured "
        "self-attention multi-head test-time stick-breaking lock-in self-correction fixed-point warm-start "
        "cold-start long-horizon linear-memory dual-bank paris-saclay jean-baptiste fixed-horizon "
        "recurrent-depth two-tick stale-attractor machine-checked cross-architecture cross-modal multi-hop "
        "off-manifold off-trajectory per-seed coordinate-free dynamical-systems bounded-stack partial-state "
        "mixture-risk global-contraction key-space hidden-coordinate covered-prefix even-support "
        "late-discrimination causal-lightcone access-dependent interchange-intervention verifier-free "
        "fixed-evidence implicit-clock"
    ).split()
)

_METRIC_SPACE_PREFIXES = frozenset(
    (
        "KV NLL PPL SE SD CI F1 AP EM PSNR SSIM BLEU MSE MAE RMSE AUC GPU RAM VRAM FLOP MAC "
        "OR IN ON AT BY TO OF AS IS IF WE IT NO SO DO UP VS AN MY HE US"
    ).split()
)

_EXP_HYPHEN_WORDS = frozenset(
    (
        "warm cold frozen unfrozen fixed abl exp run arm track stage phase seed split bare raw aux "
        "clip clamp core plain drop swap gate loop tick shift mode only full base no zero"
    ).split()
)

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
    r"[A-Z][a-z]+[A-Z][A-Za-z0-9]*"
    r"|[A-Z]{2,4} [1-9]\d*\.\d{1,2}"
    r"|(?:[A-Z]{2,5}|(?:Arm|Run|Exp|Abl|Cfg|Var|Opt|Trk|Mod|Ver))[-_]\d+(?:\.\d+)*[A-Za-z]?"
    r"|[A-Z]\d+(?:[_-][A-Za-z0-9]+)+"
    r"|[A-Z]\d{1,2}(?!\.\d)"
    r"|[A-Z][a-z]+-[A-Z][a-z]+(?:-[A-Z0-9][A-Za-z0-9]*)?"
    r"|[A-Za-z][A-Za-z0-9]*_[A-Za-z0-9_]+"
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
_SEC_HEAD_RE = re.compile(r"\\(?:sub)*section\*?(?:\[[^\]]*\])?\{(?:[^{}]|\{[^{}]*\})*\}")
_XREF_PAREN_RE = re.compile(
    r"\(\s*(?:(?:see\s+|cf\.\s+|e\.g\.,?\s+|i\.e\.,?\s+)?(?:Eq\.?s?|Equations?|Thm\.?s?|Theorems?|Prop\.?s?|"
    r"Propositions?|Lem\.?s?|Lemmas?|Cor\.?s?|Corollaries|Sec\.?s?|Sections?|Fig\.?s?|Figures?|Tab\.?s?|"
    r"Tables?|Alg\.?s?|Algorithms?|App\.?s?|Appendix|Def\.?s?|Definitions?|Assumption|Remark|Example|Part|"
    r"Step|Case)\b[^()]{0,40}|[a-zA-Z0-9]{1,3}|[ivxIVX]{1,4}|(?:19|20)\d{2}[a-z]?|[^()]*\b(?:19|20)\d{2}\b[^()]*)\s*\)",
    re.I,
)
_ABBR_RE = re.compile(r"\b(et al|e\.g|i\.e|vs|Eq|Eqs|Fig|Figs|Tab|Sec|Thm|Prop|Lem|Def|App|cf)\.", re.I)


def _sigmoid(z: float) -> float:
    if z >= 0.0:
        return 1.0 / (1.0 + math.exp(-min(z, 60.0)))
    ez = math.exp(max(z, -60.0))
    return ez / (1.0 + ez)


def fit_logistic_l2(
    xs: list[list[float]],
    ys: list[int],
    *,
    l2: float = 0.1,
    lr: float = 0.35,
    steps: int = 1000,
    sample_weights: list[float] | None = None,
) -> dict[str, Any]:
    """Fit standardized L2-regularized binary logistic regression via deterministic gradient descent."""
    if not xs or len(xs) != len(ys):
        raise ValueError("xs and ys must be non-empty and equal length")
    n, d = len(xs), len(xs[0])
    means = [sum(r[j] for r in xs) / n for j in range(d)]
    stds = [math.sqrt(sum((r[j] - means[j]) ** 2 for r in xs) / max(1, n)) for j in range(d)]
    stds = [s if s > 1e-6 else 1.0 for s in stds]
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
    x: list[float],
    model: dict[str, Any],
    feat_names: tuple[str, ...] | list[str] | None = None,
) -> tuple[float, list[tuple[str, float]]]:
    """Predict calibrated probability and sorted per-feature log-odds contributions."""
    w, b, means, stds = model["w"], float(model["b"]), model["means"], model["stds"]
    parts = [(x[j] - means[j]) / stds[j] * w[j] for j in range(len(w))]
    prob = _sigmoid(b + sum(parts))
    return (prob, sorted(zip(feat_names, parts), key=lambda kv: -kv[1])) if feat_names else (prob, [])


def group_loocv_logistic(
    rows: list[tuple[str, list[float], int]],
    *,
    l2: float = 0.1,
    lr: float = 0.35,
    steps: int = 1000,
    balanced: bool = True,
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
        r"\\(?:(?:sub)*section|paragraph|caption|footnote|title|author|textbf|textit|emph|textsc|texttt|item)"
        r"\*?(?:\[[^\]]*\])?\{",
        " {",
        tex,
    )
    return latex_text.latex_to_text(latex_text.strip_cites(re.sub(r"\\\\", " ", s)))


def _strip_main_body(raw: str) -> tuple[str, str]:
    s = latex_text.strip_tex_comments(latex_text.strip_comment_and_verbatim_envs(raw, preserve_newlines=True))
    title_txt = " ".join(re.findall(r"\\(?:title|icmltitle)(?:\[[^\]]*\])?\{((?:[^{}]|\{[^{}]*\})*)\}", s))
    if "\\begin{document}" in s:
        s = s.split("\\begin{document}", 1)[1].split("\\end{document}", 1)[0]
    s = latex_text._strip_macro_defs(s)
    return _BACKMATTER_RE.split(s, maxsplit=1)[0], latex_text.latex_to_text(title_txt)


def _clean_for_codenames(raw: str) -> tuple[str, str]:
    main, title_txt = _strip_main_body(raw)
    s = _HEADING_CMD_RE.sub(" ", _STRIP_CMDS_RE.sub(" ", _NONPROSE_ENV_RE.sub(" ", main)))
    s = re.sub(r"(?<!\\)\\\[[\s\S]*?(?<!\\)\\\]|\$\$[\s\S]*?\$\$", " ", s)
    s = latex_text.mask_inline_math(s, " ; ")
    s = re.sub(r"\\[a-zA-Z]+(?:\s*[_^]\s*(?:\{[^}]*\}|[A-Za-z0-9]))+", " ", s)
    return _safe_plain(s), title_txt


def _codename_features(tok: str, plain: str, title_txt: str, first_pos: int) -> tuple[list[float], bool]:
    tl = tok.lower()
    if " " in tok and tok.split(" ", 1)[0] in _METRIC_SPACE_PREFIXES:
        return [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0, 1.0], True
    is_grant = bool(re.search(r"\d{5,}", tok))
    is_conv = bool(re.fullmatch(r"conv\d+_\d+", tl))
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
    ctx = plain[max(0, first_pos - 95) : first_pos + len(tok) + 35]
    etok = re.escape(tok)
    in_title = bool(re.search(rf"(?<![A-Za-z0-9]){etok}(?![A-Za-z0-9])", title_txt))
    defined_in_ctx = (
        in_title or bool(re.search(rf"\(\s*{etok}\s*\)", ctx))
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
    tok: str,
    plain: str,
    title_txt: str = "",
    first_pos: int = 0,
    *,
    model: dict[str, Any] | None = None,
) -> tuple[float, list[tuple[str, float]]]:
    """Score a single candidate token for lab/code codename risk using the calibrated logistic model."""
    feats, exempt_grounded = _codename_features(tok, plain, title_txt, first_pos)
    if exempt_grounded:
        return 0.0, [("grounded", -1.0)]
    return predict_logistic(feats, model or DEFAULT_CODENAME_MODEL, CODENAME_FEATURE_NAMES)


def scan_codename_leaks(
    raw_tex: str,
    *,
    threshold: float = 0.70,
    allow_tokens: set[str] | None = None,
    model: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Scan main-body LaTeX prose for high-probability undefined internal code/run codenames."""
    plain, title_txt = _clean_for_codenames(raw_tex)
    allow_l = {a.strip().lower() for a in (allow_tokens or set()) if a and a.strip()}
    seen: dict[str, int] = {}
    for m in _CAND_CODENAME_RE.finditer(plain):
        if m.group(1) not in seen:
            seen[m.group(1)] = m.start()
    hits: list[dict[str, Any]] = []
    for tok, pos in seen.items():
        if tok.lower() in allow_l:
            continue
        prob, drivers = score_codename_token(tok, plain, title_txt, pos, model=model)
        if prob >= threshold:
            top = [k for k, v in drivers if v > 0.15][:3]
            line_no = 1
            if raw_m := re.search(rf"(?<![A-Za-z0-9_]){re.escape(tok)}(?![A-Za-z0-9_])", raw_tex):
                line_no = raw_tex.count("\n", 0, raw_m.start()) + 1
            hits.append({"token": tok, "prob": round(prob, 3), "line": line_no, "drivers": top})
    return sorted(hits, key=lambda h: (-h["prob"], h["line"], h["token"]))


def extract_exposition_features(
    raw_tex: str,
    *,
    allow_tokens: set[str] | None = None,
    tok_model: dict[str, Any] | None = None,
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
        irom = len(re.findall(r"\(\s*(?:i|ii|iii|iv|v)\s*\)", latex_text.mask_inline_math(body, " ")))
        if (items >= 4 and w >= 110) or (items >= 3 and w >= 150) or (irom >= 4 and w >= 140):
            chk += 1
            chk_details.append(f"{m.group(1)}#{idx + 1}({w}w/{max(items, irom)}pts)")
        prev_slice = main[max(0, m.start() - 1200) : m.start()]
        sec_ms = list(_SEC_HEAD_RE.finditer(prev_slice))
        if sec_ms and len(_safe_plain(prev_slice[sec_ms[-1].end() :]).split()) < 30:
            early += 1
        if idx > 0 and len(_safe_plain(main[thms[idx - 1].end() : m.start()]).split()) < 25:
            wall += 1
    n_deq = len(_DISP_EQ_RE.findall(main))
    prose_tex = _SEC_HEAD_RE.sub(" ", _DISP_EQ_RE.sub(" ", _THM_ENV_RE.sub(" ", _FLOAT_ENV_RE.sub(" ", main))))
    n_inm = len(_INLINE_MATH_RE.findall(prose_tex))
    prose_plain = _safe_plain(_INLINE_MATH_RE.sub(" X ", prose_tex))
    words = len(re.findall(r"[A-Za-z]{2,}", prose_plain))
    w_denom = max(1, words)
    inm_k, w_per_eq = n_inm * 1000.0 / w_denom, w_denom / max(1, n_deq)
    sents = [x.strip() for x in re.split(r"(?<=[.!?])\s+", _ABBR_RE.sub(r"\1_", prose_plain)) if len(x.strip()) >= 20]
    l45_pct = sum(1 for x in sents if len(x.split()) >= 45) * 100.0 / max(1, len(sents))
    pn = 0
    for pm in re.finditer(r"\(([^()]{2,200})\)", prose_plain):
        if _XREF_PAREN_RE.fullmatch(pm.group(0)):
            continue
        if any(not re.fullmatch(r"(?:19|20)\d{2}", x) for x in re.findall(r"(?<![A-Za-z0-9_])\d+(?:\.\d+)?(?![A-Za-z0-9_])", pm.group(1))):
            pn += 1
    pn_100 = pn * 100.0 / max(1, len(sents))
    cn_hits = scan_codename_leaks(raw_tex, allow_tokens=allow_tokens, model=tok_model)
    codename_k = min(5.0, len(cn_hits) * 1000.0 / w_denom)
    mean_w = (sum(thm_ws) / n_thm) if n_thm else 0.0
    max_w = max(thm_ws) if n_thm else 0
    f_vec = [
        (chk / n_thm) if n_thm else 0.0,
        max(0.0, mean_w - 90.0) / 100.0,
        max(0.0, max_w - 135.0) / 150.0,
        min(1.0, (early + wall) / max(1, n_thm)) if n_thm >= 2 else 0.0,
        max(0.0, inm_k - 65.0) / 35.0 * (1.0 if w_per_eq > 300.0 else 0.2),
        max(0.0, l45_pct - 11.0) / 15.0,
        max(0.0, pn_100 - 7.0) / 15.0,
        codename_k,
    ]
    meta = {
        "words": words, "n_thm": n_thm, "chk": chk, "chk_details": chk_details, "mean_w": round(mean_w, 1),
        "max_w": max_w, "early": early, "wall": wall, "n_deq": n_deq, "inm_k": round(inm_k, 1),
        "w_per_eq": round(w_per_eq, 1), "l45_pct": round(l45_pct, 1), "pn_100": round(pn_100, 1), "codename_hits": cn_hits,
    }
    return f_vec, meta


def score_exposition_risk(
    raw_tex: str,
    *,
    allow_tokens: set[str] | None = None,
    tok_model: dict[str, Any] | None = None,
    doc_model: dict[str, Any] | None = None,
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


def check_theory_exposition(
    main_files: list[tuple[str, str]],
    main_body: str,
    emit_warn: Callable[[str, str], None],
    *,
    cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run zero-forward-ref theory exposition checks & calibrated ML risk/codename gates."""
    conf = cfg or {}
    allow_toks: set[str] = {str(x).strip() for x in (conf.get("codename_allow") or []) if isinstance(x, str) and x.strip()}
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
            f"main-body theorems are oversized (mean={meta['mean_w']}w, max={meta['max_w']}w across {meta['n_thm']} "
            "statements; classic ceiling <=122w); compress to single-claim statements and move details to Appendix",
        )
    if meta["early"] >= 2 or meta["wall"] >= 2 or (meta["early"] + meta["wall"] >= 3):
        emit_warn(
            "THEOREM-NO-INTUITION",
            f"inverted theory order ({meta['early']} section-opening theorems with <30w lead-in, {meta['wall']} "
            "adjacent theorem walls <25w apart); follow Phenomenon -> Minimal Object -> Intuition -> Theorem -> Sketch",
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
            f"{len(file_cn_hits)} undefined lab/code codename(s) in prose ({preview}); replace with plain descriptive "
            "phrases or explicitly define non-code notation at first use",
        )
    if meta["words"] >= 300 and scored["probability"] >= 0.65:
        drv_s = ", ".join(f"{k}({v:+.2f})" for k, v in scored["top_drivers"]) or "combined_risk"
        emit_warn(
            "THEORY-EXPOSITION-RISK",
            f"calibrated ML exposition risk p={scored['probability']:.2f} (>=0.65; top drivers: {drv_s}); "
            "re-order along Phenomenon -> Minimal Object -> Intuition -> Single-Claim Theorem -> Sketch -> Numerics",
        )
    return {
        "probability": scored["probability"],
        "top_drivers": scored["top_drivers"],
        "codename_count": len(file_cn_hits),
        "n_thm": meta["n_thm"],
        "mean_thm_words": meta["mean_w"],
        "max_thm_words": meta["max_w"],
    }
