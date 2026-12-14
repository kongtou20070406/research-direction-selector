"""Shared semantic numeric classifier, evidence-placement detectors, anti-blog-tone check & guided diagnostic helpers (0 LLM tokens).

Pure helper module imported by `paper_narrative_checks.py` (never a standalone CLI entry).
Zero overlap with `plain_check.py`: handles chapter evidence placement, semantic result classification,
and high-precision EN/ZH performative blog-tone detection with actionable `rewrite_move` + `guardrail`.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

# ── Unified 6-field Guided Diagnostic helper ─────────────────────────────────

_DEFAULT_GUIDANCE: dict[str, tuple[str, str, str]] = {
    "CAPTION-UNREADABLE-SOUP": (
        "in_place",
        "Keep the caption <=60 words and <=3 non-panel parentheses: one bold takeaway plus plain panel reading guides; move numeric breakdowns to the table/body.",
        "Preserve panel definitions, units, and the main visual observation so the figure stays interpretable standalone.",
    ),
    "CAPTION-DENSE": (
        "in_place",
        "Trim hardware/statistical shorthand (L4, ns, +3/-0) and plotted bar recitations from the caption; keep units and panel descriptions.",
        "Do not remove essential conditions or sample definitions needed to read the figure.",
    ),
    "NARR-ABS-CI": (
        "results",
        "Move raw 95% confidence intervals out of the Abstract into Results/Tables; keep only the headline finding in the Abstract.",
        "Preserve the full CI in Results/Tables and never upgrade a cross-zero CI into a win.",
    ),
    "NARR-ABS-PVAL": (
        "results",
        "Move raw p-values out of the Abstract into Results; report the substantive effect size and scope in the Abstract.",
        "Keep the exact test statistic and p-value in Experiments.",
    ),
    "NARR-ABS-4DEC": (
        "table",
        "Round headline prose numbers to 1-2 decimals and keep 4-decimal precision in Tables.",
        "Ensure rounding never flips a comparison or overstates a margin.",
    ),
    "NARR-ABSTRACT-OVERLONG": (
        "abstract",
        "Compress the Abstract toward 150-200 words by removing secondary variants and protocol details.",
        "Preserve the core discrepancy, mechanism, primary outcome, and holding condition.",
    ),
    "NARR-CHECKLIST-QUESTION": (
        "introduction",
        "Replace the multi-constraint checklist question with a direct statement of the structural bottleneck.",
        "Preserve the genuine constraints that define the problem scope.",
    ),
    "STORY-TOC-CONTRIB-LABEL": (
        "introduction",
        "Replace empty section labels ('Method.', 'Experiments.') with concrete claims, mechanisms, or findings.",
        "Keep each bullet anchored to a verifiable section, theorem, or table.",
    ),
    "NARR-INLINE-MATH-SOUP": (
        "method",
        "Explain data flow and intuition in natural language; lift only 1-3 defining equations into display blocks.",
        "Keep exact symbol definitions consistent with equations and implementation.",
    ),
    "NARR-CODE-TOKEN-IN-PROSE": (
        "in_place",
        "Replace raw monospace identifiers and version pins with plain technical terms in running prose.",
        "Keep exact package versions and config keys in Setup or Appendix reproducibility tables.",
    ),
    "NARR-ZH-LITERAL-TERM": (
        "in_place",
        "Use standard English ML proper nouns (oracle, token, teacher forcing) or idiomatic academic Chinese.",
        "Maintain consistent terminology across all Chinese sections.",
    ),
    "SPINE-CONCLUSION-NEW-NUM": (
        "results",
        "Move any new quantitative measurement out of Conclusion into Experiments/Tables, or remove it from Conclusion.",
        "Ensure every numeric claim in Conclusion traces directly to an earlier Results table or body section.",
    ),
    "NARR-PAREN-SEMICOLON-STUFF": (
        "in_place",
        "Unpack semicolon-separated parenthetical clauses into plain prose sentences or move detailed breakdowns to a Table/Appendix.",
        "Preserve multi-citations, mathematical shorthand, sample size n, 95% CIs, and negative/failure boundaries.",
    ),
    "NARR-PAREN-PARA-STACK": (
        "in_place",
        "Keep at most 1-2 essential inline parentheticals per paragraph; promote defensive qualifiers and side-by-side numbers into sentences or tables.",
        "Preserve acronym definitions, cross-references, citations, n, 95% CIs, and failure boundaries.",
    ),
    "NARR-PAREN-DENSE-BODY": (
        "in_place",
        "Reduce document-wide explanatory parenthetical density below 15/1k word-units by promoting parenthetical clauses into direct prose or Appendix tables.",
        "Preserve mathematical shorthand, multi-citations, acronym definitions, sample size n, 95% CIs, and negative/failure boundaries.",
    ),
    "NARR-PROSE-SPEC-CLUTTER": (
        "experiments",
        "Move software pins, GPU SKUs, tensor-shape stacks, and per-run win/loss tallies to Experimental Setup, Implementation Details, or Appendix tables; keep only the decisive contrast in prose.",
        "Never remove sample size n, key 95% CIs, negative results, failure boundaries, or conditions needed to interpret a comparison.",
    ),
    "NARR-CONTRIB-BOUNDARY-HEADLINE": (
        "introduction",
        "If the lead-in says contributions, retitle the bullet around the positive mechanism or reframe the list as findings/observations; keep the boundary in the item body.",
        "If the thesis diagnoses prior methods, preserve that diagnosis and its evidence; do not delete the failure mode or operating boundary.",
    ),
    "NARR-PROSE-NUM-WALL": (
        "table",
        "Keep prose conclusion-driven with 1-2 anchor numbers per paragraph; move dense multi-metric breakdowns, per-dataset deltas, and auxiliary margins into Tables or Appendix.",
        "Preserve all verified measurements in Tables/Appendix and retain the decisive comparison direction and any material reversal.",
    ),
    "NARR-AUDIT-SPEAK-IN-PROSE": (
        "appendix",
        "Move rebuttal/audit phrasing (per-clip/scene/image win tallies, 2-df t-CI, worst scene--seed, bootstrap protocol caveats, 'within noise'/'do not prove') to Tables or Appendix; state the scientific conclusion and 1-sentence scope cleanly in prose.",
        "Never delete statistical uncertainty or failure boundaries from the paper—relocate full CIs and worst-case audits to Tables/Appendix and cite them once.",
    ),
    "NARR-WHACKAMOLE-DEFENSE": (
        "appendix",
        "Replace repeated inline Appendix~\\ref escape pointers and stacked em-dash caveat clauses with one clean section-level pointer to Setup/Appendix and plain declarative sentences.",
        "Keep every required reproducibility pointer and assumption verifiable in Appendix without fragmenting main-body reading flow.",
    ),
    "NARR-SECTION-MATH-DENSITY": (
        "method",
        "Explain tensor operations and empirical contrasts in plain natural language; lift only 1-3 defining equations into standalone display blocks and move auxiliary symbol specs to Appendix.",
        "Keep symbol definitions exact and consistent with displayed equations and implementation.",
    ),
}


def make_diagnostic(
    code: str,
    severity: str,
    observed: str,
    *,
    move_to: str = "",
    rewrite_move: str = "",
    guardrail: str = "",
    location: str = "",
) -> dict[str, Any]:
    """Build a compact guided diagnostic dict with actionable rewrite move and anti-Goodhart guardrail."""
    d_move, d_rew, d_guard = _DEFAULT_GUIDANCE.get(
        code,
        (
            "in_place",
            "Revise the flagged passage directly to address the observed defect without adding filler.",
            "Preserve verified numerical values, comparison scope, negative findings, and qualifiers.",
        ),
    )
    diag: dict[str, Any] = {
        "code": code,
        "severity": severity,
        "observed": observed[:180],
        "move_to": move_to or d_move,
        "rewrite_move": rewrite_move or d_rew,
        "guardrail": guardrail or d_guard,
    }
    if location:
        diag["location"] = location
    return diag


_CANONICAL_ISSUE_GROUPS: dict[str, str] = {
    "NARR-AI-SLOP-VOCAB": "ai_vocab",
    "RHET-AI-VOCAB": "ai_vocab",
    "NARR-AI-SLOP-RHYTHM": "ai_rhythm",
    "RHYTHM-UNIFORM-CADENCE": "ai_rhythm",
    "RHYTHM-SYMMETRY-CRUTCH": "ai_rhythm",
    "NARR-ABSTRACT-LEDGER": "abstract_density",
    "NARR-ABS-NUMWALL": "abstract_density",
    "CAPTION-UNREADABLE-SOUP": "caption_density",
    "CAPTION_TOO_LONG": "caption_density",
    "RHET-EVASIVE-SPIN": "evasive_spin",
    "RHET-UNSUPPORTED-SIGNIFICANT": "unsupported_significance",
    "OVERCLAIM-UNQUALIFIED": "unqualified_overclaim",
    "NARR-PAREN-DENSE-BODY": "body_parenthetical_density",
    "NARR-PAREN-SEMICOLON-STUFF": "body_parenthetical_density",
    "NARR-PAREN-PARA-STACK": "body_parenthetical_density",
    "NARR-NESTED-BRACKETS": "body_parenthetical_density",
    "NARR-PAREN-BOMB": "body_parenthetical_density",
    "NARR-PROSE-CLUTTER": "prose_clutter",
    "NARR-PROSE-SPEC-CLUTTER": "prose_clutter",
    "NARR-CONTRIB-BOUNDARY-HEADLINE": "contrib_boundary_headline",
}
_EXACT_SPAN_MERGE_GROUPS = frozenset({"body_parenthetical_density", "prose_clutter", "contrib_boundary_headline"})
_SPECIFIC_DEDUPE_CODES = frozenset({
    "NARR-PAREN-DENSE-BODY",
    "NARR-PAREN-SEMICOLON-STUFF",
    "NARR-PAREN-PARA-STACK",
    "NARR-PROSE-SPEC-CLUTTER",
    "NARR-CONTRIB-BOUNDARY-HEADLINE",
})
_SEV_RANK = {"nit": 0, "info": 0, "warn": 1, "warning": 1, "error": 2, "blocker": 3}
_BOILERPLATE_TOKS = frozenset({
    "line", "warn", "warning", "error", "replace", "rewrite", "buzzword", "break", "passage",
    "manuscript", "plain", "prose", "tell", "tells", "word", "words", "sentence", "sentences",
    "formulaic", "excess", "vocabulary", "technical", "verbs", "nouns", "vary", "strip", "with",
    "avoid", "remove", "drop", "overuse", "prefer", "consider", "using", "used", "instead",
    "without", "found", "should", "must", "could", "would", "please", "direct", "directly",
    "phrase", "phrases", "term", "terms", "style", "tone", "paper", "section", "cliche",
    "cliches", "generic", "filler", "empty", "vague", "weak", "strong", "claim", "claims",
    "check", "flag", "flagged", "issue", "issues", "defect", "defects", "from", "that", "this",
    "into", "more", "less", "very", "like", "such", "does", "keep", "make", "only", "also",
    "repetitive", "openers", "transitions",
})


def _content_tokens(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z]{4,}", (text or "").lower()) if t not in _BOILERPLATE_TOKS}


def dedupe_cross_checker_diagnostics(
    narr_diags: list[dict[str, Any]],
    plain_findings: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Merge same-source findings across `paper_narrative_checks` & `plain_check` into 1 single-voice directive per issue."""
    normalized: list[tuple[str, dict[str, Any], str]] = []
    for d in narr_diags or []:
        if isinstance(d, dict) and d.get("code"):
            normalized.append(("narr", dict(d), str(d.get("observed") or "")))
    for f in plain_findings or []:
        if not isinstance(f, dict) or not f.get("code"):
            continue
        sev = str(f.get("severity") or "warn").lower()
        if sev == "nit":
            continue
        code = str(f["code"])
        prefer = str(f.get("prefer") or code)
        obs = prefer
        snips = [str(s.get("snippet") or "").strip() for s in (f.get("samples") or []) if isinstance(s, dict) and str(s.get("snippet") or "").strip()]
        if snips:
            obs = f"line {f.get('line', 1)}: {snips[0]} ({prefer})"
        match_basis = " ".join(snips) if snips else prefer
        normalized.append(("plain", {
            "code": code,
            "severity": "error" if sev == "blocker" else "warning",
            "observed": obs,
            "move_to": "in_place",
            "rewrite_move": str(f.get("rewrite") or "Revise the flagged passage directly to address the observed defect without adding filler."),
            "guardrail": "Preserve verified numerical values, comparison scope, negative findings, and qualifiers.",
            "location": str(f.get("location") or f"line:{f.get('line', 1)}"),
        }, match_basis))

    merged_rows: list[dict[str, Any]] = []
    merged_meta: list[tuple[str, str, set[str], set[str], set[str]]] = []  # (grp, loc, sources, codes, tokens)
    for src, item, match_basis in normalized:
        code = str(item["code"])
        grp = _CANONICAL_ISSUE_GROUPS.get(code, code)
        loc = str(item.get("location") or "")
        toks = _content_tokens(match_basis)
        match_idx: int | None = None
        for idx, (m_grp, m_loc, m_srcs, m_codes, m_toks) in enumerate(merged_meta):
            if m_grp != grp:
                continue
            cross_src = src not in m_srcs
            same_exact_span = bool(loc and m_loc and loc == m_loc)
            # Merge distinct codes from the same checker ONLY on identical exact spans within exact-span merge groups.
            if not cross_src and code not in m_codes and not (same_exact_span and grp in _EXACT_SPAN_MERGE_GROUPS):
                continue
            if loc and m_loc and loc != m_loc:
                continue
            if not same_exact_span and (not loc or not m_loc):
                if not cross_src:
                    continue
            has_tok_overlap = bool(toks and m_toks and (toks & m_toks))
            is_summary_group = grp in ("abstract_density", "caption_density") and cross_src
            exact_group_match = same_exact_span and grp in _EXACT_SPAN_MERGE_GROUPS
            if has_tok_overlap or is_summary_group or exact_group_match:
                match_idx = idx
                break
        if match_idx is None:
            entry = dict(item)
            entry["merged_codes"] = [code]
            merged_rows.append(entry)
            merged_meta.append((grp, loc, {src}, {code}, set(toks)))
        else:
            prev = merged_rows[match_idx]
            codes = list(prev.get("merged_codes") or [prev["code"]])
            if code not in codes:
                codes.append(code)
            prev_rank = (
                _SEV_RANK.get(str(prev.get("severity", "")).lower(), 1),
                1 if str(prev.get("code")) in _SPECIFIC_DEDUPE_CODES else 0,
                len(str(prev.get("rewrite_move") or "")) + len(str(prev.get("guardrail") or "")),
            )
            cur_rank = (
                _SEV_RANK.get(str(item.get("severity", "")).lower(), 1),
                1 if str(item.get("code")) in _SPECIFIC_DEDUPE_CODES else 0,
                len(str(item.get("rewrite_move") or "")) + len(str(item.get("guardrail") or "")),
            )
            if cur_rank > prev_rank:
                winner = dict(item)
                winner["merged_codes"] = codes
                if not winner.get("location") and prev.get("location"):
                    winner["location"] = prev["location"]
                if not winner.get("rewrite_move") and prev.get("rewrite_move"):
                    winner["rewrite_move"] = prev["rewrite_move"]
                if not winner.get("guardrail") and prev.get("guardrail"):
                    winner["guardrail"] = prev["guardrail"]
                merged_rows[match_idx] = winner
            else:
                prev["merged_codes"] = codes
                if not prev.get("location") and loc:
                    prev["location"] = loc
            m_grp, m_loc, m_srcs, m_codes, m_toks = merged_meta[match_idx]
            m_srcs.add(src)
            m_codes.add(code)
            m_toks.update(toks)
            merged_meta[match_idx] = (m_grp, m_loc or loc, m_srcs, m_codes, m_toks)
    return merged_rows


# ── Shared Semantic Numeric Classifier (zero-Goodhart) ───────────────────────

_NUM_EXPR_RE = re.compile(
    r"(?:"
    r"[-+]?\d+(?:\.\d+)?\s*(?:%|\\\%|dB|ms|sec(?:s|onds?)?\b|pts?\b|points?\b|BLEU|PSNR|SSIM|LPIPS|FID|IoU|F1|NSE|RMSE|MAE|MSE|PPL)"
    r"|[-+]?\d+(?:\.\d+)?\s*\$?\s*(?:x|×|\\times|\s*倍)(?![A-Za-z0-9_])"
    r"|\b(?:twofold|threefold|fourfold|fivefold|tenfold)\b"
    r"|(?<![A-Za-z0-9_\\^])[-+]?\d+\.\d+(?![A-Za-z0-9_])"
    r")",
    re.I,
)
_NON_RESULT_CTX_RE = re.compile(
    r"(?:\b(?:Table|Tab\.|Figure|Fig\.|Section|Sec\.|Eq\.|Equation|Theorem|Prop\.|Lemma|Algorithm|Appendix|Card|Step|Layer|Epoch|Seed|Dataset|Split|Benchmark|ImageNet|CIFAR|MNIST|COCO|WMT|MLPerf|GPT|BERT|ViT|ResNet|FP\d+|BF\d+|INT\d+|L4|A100|H100|V100|RTX)\s*$"
    r"|^\s*(?:D\b|-D\b|layers?|heads?|tokens?|patches?|epochs?|steps?|seeds?|GPUs?|days?|hours?|minutes?|datasets?|benchmarks?|tasks?|classes?|dims?|dimensions?|channels?|parameters?|params|M\b|B\b|K\b|GB\b|GiB\b|MB\b|MiB\b|bits?\b|bytes?\b|hop(?:s)?\b|x\s*\d+))",
    re.I,
)
_PARAM_PRE_RE = re.compile(
    r"\b(?:mask(?:ing|ed)?|dropout|split|subset|resolution|size|depth|width|batch|window|horizon|length|seq\.?\s*length|rank|stride|kernel|lr|learning\s+rate|weight\s+decay|temperature|gamma|alpha|beta|epsilon|sigma|top|n|k|t|h)\s*(?:=|of|is|at|to|up\s+to|ratio|proportion|rate|e\.g\.,?)?\s*$",
    re.I,
)
_MATH_SUB_SUPER_RE = re.compile(r"(?:[_^]\{?\d|\b[rgknt]\s*(?:<=|>=|\\le|\\ge|=)\s*\d|\b256\^2|\b\d+\s*\\times\s*\d+\b)")
_WORD_MULT_RE = re.compile(r"\b(?:twofold|threefold|fourfold|fivefold|tenfold)\b", re.I)


def classify_numeric_spans(text: str) -> dict[str, Any]:
    """Classify numeric expressions into empirical result scalars vs non-result structural/protocol numerals."""
    clean = re.sub(r"\\(?:cite[a-z*]*|ref|eqref|label)\{[^}]*\}", " ", text)
    # Strip math subscripts/superscripts like r_{90}, 256^2, g \le 4, 16x16 before result counting
    masked = re.sub(r"[A-Za-z]_\{?\d+\}?|\b\d+\^\d+|\b\d+\s*[x×]\s*\d+\b|\b\d+-?D\b|\b(?:FP|BF|INT)\d+\b|\b[A-Za-z]\s*(?:\\le|\\ge|<=|>=)\s*\d+", " ", clean)
    result_scalars: list[str] = []
    excluded: list[str] = []
    for m in _NUM_EXPR_RE.finditer(masked):
        tok = m.group(0).strip()
        pre = masked[max(0, m.start() - 48) : m.start()]
        post = masked[m.end() : min(len(masked), m.end() + 36)]
        if re.search(r"\b(?:Table|Tab\.|Fig\.|Figure|Sec\.|Section|Eq\.|Theorem|Lemma|Appendix|MLPerf|WMT|CIFAR|ImageNet|GPT|BERT|ViT|ResNet)\s*[-~]?\s*$", pre, re.I):
            excluded.append(tok)
            continue
        if _NON_RESULT_CTX_RE.search(post) and not re.search(r"(?:%|\\\%|dB|ms|BLEU|PSNR|SSIM|FID|F1|IoU|RMSE|MAE|MSE|NSE|x|×|\\times|倍|fold)", tok, re.I):
            excluded.append(tok)
            continue
        if _PARAM_PRE_RE.search(pre) and not re.search(r"(?:gain|improv|reduc|drop|lift|cut|accelerat|speedup|error|accuracy|bleu|psnr|ssim|f1|iou|rmse|mae|mse|ppl|perplexity|nse|vs\.?|over)", pre + " " + post, re.I):
            excluded.append(tok)
            continue
        # Normalize year / bare version numbers
        if re.fullmatch(r"(?:19|20)\d\d", tok):
            excluded.append(tok)
            continue
        result_scalars.append(tok)
    # Count distinct result events (numbers separated by non-pair words; `a -> b` or `a vs b` counts as 1 event)
    events = max(0, len(result_scalars) - len(re.findall(r"\d(?:\.\d+)?\s*(?:%|\\\%|dB|x|×)?\s*(?:->|→|\\to|vs\.?|to)\s*\d", masked, re.I)))
    return {
        "result_scalars": result_scalars,
        "result_count": len(result_scalars),
        "result_events": events,
        "excluded": excluded,
    }


def extract_table_numbers(tex: str) -> set[str]:
    """Extract normalized decimal/percentage numbers appearing inside LaTeX tabular bodies."""
    nums: set[str] = set()
    for m in re.finditer(r"\\begin\{tabular\*?\}.*?\\end\{tabular\*?\}", tex, re.S):
        for nm in re.finditer(r"(?<![A-Za-z0-9_])(\d+\.\d+)(?![A-Za-z0-9_])", m.group(0)):
            nums.add(nm.group(1))
    return nums


# ── Five Evidence-Placement Detectors ────────────────────────────────────────

_BENCH_RESULT_CUE_RE = re.compile(
    r"\b(?:PSNR|SSIM|LPIPS|BLEU|ROUGE|FID|IoU|F1|top-1|accuracy|perplexity|RMSE|MAE|NSE|SOTA|outperforms?|achieves?|obtains?|reaches?)\b",
    re.I,
)
_BOUNDARY_SYNTH_RE = re.compile(
    r"\b(?:limitation|boundary|remains?|open\s+question|unresolved|assumption|fails?|degrades?|scope|condition|requires?)\b",
    re.I,
)


def _split_sections_map(tex: str) -> dict[str, str]:
    """Extract canonical section bodies from LaTeX text."""
    out: dict[str, str] = {}
    abs_m = re.search(r"\\begin\{abstract\}(.*?)\\end\{abstract\}", tex, re.S)
    if abs_m:
        out["abstract"] = abs_m.group(1)
    secs = list(re.finditer(r"\\section\*?(?:\[[^\]]*\])?\{((?:[^{}]|\{[^{}]*\})*)\}", tex))
    for idx, m in enumerate(secs):
        title = m.group(1).lower()
        start = m.end()
        end = secs[idx + 1].start() if idx + 1 < len(secs) else len(tex)
        body = tex[start:end]
        key = None
        if "intro" in title:
            key = "introduction"
        elif any(k in title for k in ("method", "approach", "model", "architecture", "framework", "formulation", "方法")):
            key = "method"
        elif any(k in title for k in ("experiment", "result", "evaluation", "empirical", "实验", "结果")):
            key = "experiments"
        elif any(k in title for k in ("conclusion", "concluding", "summary", "结论", "总结")):
            key = "conclusion"
        elif any(k in title for k in ("analysis", "ablation", "mechanism", "discussion", "diagnostic", "trade-off", "trade off", "study", "消融", "分析", "机理", "讨论")):
            key = "analysis"
        if key:
            out[key] = (out.get(key, "") + "\n\n" + body).strip()
    return out


def _strip_tables_and_math_light(tex: str) -> str:
    s = re.sub(r"\\begin\{(tabular\*?|tabularx|longtable|table\*?|figure\*?|equation\*?|align\*?|gather\*?|multline\*?|proof|theorem|lemma|verbatim|lstlisting|minted|algorithm|algorithmic)\}.*?\\end\{\1\}", " ", tex, flags=re.S)
    s = re.sub(r"(?<!\\)\\\[[\s\S]*?(?<!\\)\\\]|(?<!\\)\$\$[\s\S]*?(?<!\\)\$\$", " ", s)
    return s


def _strip_floats_and_code_only(tex: str) -> str:
    """Strip floats/code/tables while keeping display math so result ledgers cannot hide inside `\\[...\\]`."""
    return re.sub(
        r"\\begin\{(tabular\*?|tabularx|longtable|table\*?|figure\*?|verbatim|lstlisting|minted|algorithm|algorithmic)\}.*?\\end\{\1\}",
        " ", tex, flags=re.S,
    )


def check_evidence_placement(combined_clean: str, main_body: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Run the 5 chapter-aware evidence-placement detectors + return parse coverage summary."""
    secs = _split_sections_map(main_body)
    table_nums = extract_table_numbers(combined_clean)
    diags: list[dict[str, Any]] = []
    abs_prof: dict[str, Any] = {}

    # 1. NARR-ABSTRACT-LEDGER (0/12 FP on ResNet, Transformer, ViT, MAE, ConvNeXt, FlashAttention, ACL classics)
    if "abstract" in secs:
        abs_txt = _strip_floats_and_code_only(secs["abstract"])
        abs_prof = classify_numeric_spans(abs_txt)
        abs_sents = [x for x in re.split(r"(?<=[.!?。！？])\s+", abs_txt.strip()) if len(x.split()) >= 4]
        if abs_prof["result_count"] >= 9 or (abs_prof["result_count"] >= 7 and len(abs_sents) <= 4):
            diags.append(make_diagnostic(
                "NARR-ABSTRACT-LEDGER", "warning",
                f"Abstract packs {abs_prof['result_count']} empirical result numbers ({abs_prof['result_events']} events): {', '.join(abs_prof['result_scalars'][:6])}",
                move_to="results",
                rewrite_move="Keep only the 1-3 decisive measurements that establish the central answer; move per-dataset breakdowns, seeds, and auxiliary deltas to Results/Tables.",
                guardrail="Preserve the primary comparison direction, evaluation scope, and any material exception.",
                location="abstract",
            ))

    # 2. NARR-INTRO-LEADERBOARD (dense multi-result ranking paragraph in Introduction)
    if "introduction" in secs:
        intro_txt = _strip_tables_and_math_light(secs["introduction"])
        for para in re.split(r"\n\s*\n", intro_txt):
            if len(para.strip()) < 100:
                continue
            p_prof = classify_numeric_spans(para)
            if p_prof["result_count"] >= 6 and len(_BENCH_RESULT_CUE_RE.findall(para)) >= 2:
                diags.append(make_diagnostic(
                    "NARR-INTRO-LEADERBOARD", "warning",
                    f"Introduction paragraph lists {p_prof['result_count']} result numbers ({', '.join(p_prof['result_scalars'][:5])})",
                    move_to="results",
                    rewrite_move="Keep only the minimal contrast that establishes the open problem; move full multi-baseline scoreboards to Experiments.",
                    guardrail="Retain the baseline identity and failure condition that motivate the question.",
                    location="introduction",
                ))
                break

    # 3. NARR-METHOD-RESULTS (final test benchmark scores recited inside Method)
    if "method" in secs:
        meth_txt = _strip_tables_and_math_light(secs["method"])
        for para in re.split(r"\n\s*\n", meth_txt):
            if len(para.strip()) < 80:
                continue
            m_prof = classify_numeric_spans(para)
            if m_prof["result_count"] >= 4 and len(_BENCH_RESULT_CUE_RE.findall(para)) >= 2:
                diags.append(make_diagnostic(
                    "NARR-METHOD-RESULTS", "warning",
                    f"Method paragraph recites {m_prof['result_count']} benchmark scores ({', '.join(m_prof['result_scalars'][:5])})",
                    move_to="results",
                    rewrite_move="Move final benchmark scores to Experiments; keep Method focused on the operation, assumptions, and expected consequences.",
                    guardrail="Keep parameter settings or complexity bounds required to define the operation.",
                    location="method",
                ))
                break

    # 4. NARR-RESULTS-READBACK (Experiments/Analysis prose recites table cells row-by-row; abstains if 0 tables)
    if table_nums:
        for sec_key in ("experiments", "analysis"):
            if sec_key not in secs:
                continue
            exp_txt = _strip_tables_and_math_light(secs[sec_key])
            for para in re.split(r"\n\s*\n", exp_txt):
                if len(para.strip()) < 100:
                    continue
                p_nums = re.findall(r"(?<![A-Za-z0-9_])(\d+\.\d+)(?![A-Za-z0-9_])", para)
                matched = [n for n in p_nums if n in table_nums]
                if len(matched) >= 4 and (len(matched) / max(1, len(p_nums))) >= 0.60:
                    diags.append(make_diagnostic(
                        "NARR-RESULTS-READBACK", "warning",
                        f"{sec_key.capitalize()} paragraph repeats {len(matched)}/{len(p_nums)} table numbers ({', '.join(matched[:6])})",
                        move_to="table",
                        rewrite_move="Organize the paragraph around one scientific question: keep the discriminating contrast, explain what it teaches, and cite the table for full cells.",
                        guardrail="Preserve any baseline win, cross-dataset reversal, or uncertainty interval that alters the conclusion.",
                        location=sec_key,
                    ))
                    break

    # 5. NARR-CONCLUSION-REPLAY (Conclusion replays Abstract result inventory / scorecard)
    if "conclusion" in secs:
        concl_txt = _strip_floats_and_code_only(secs["conclusion"])
        c_prof = classify_numeric_spans(concl_txt)
        abs_set = set(abs_prof.get("result_scalars") or [])
        overlap = [n for n in c_prof["result_scalars"] if n in abs_set]
        if c_prof["result_count"] >= 5 or (len(overlap) >= 3 and c_prof["result_count"] >= 4 and not _BOUNDARY_SYNTH_RE.search(concl_txt)):
            diags.append(make_diagnostic(
                "NARR-CONCLUSION-REPLAY", "warning",
                f"Conclusion packs {c_prof['result_count']} empirical result numbers ({len(overlap)} overlapping Abstract): {', '.join(c_prof['result_scalars'][:6])}",
                move_to="conclusion",
                rewrite_move="Replace the replayed scorecard with what the work resolves, the conditions under which it holds, and the material remaining boundary.",
                guardrail="Do not fabricate future work or delete essential scope qualifiers.",
                location="conclusion",
            ))

    coverage = {
        "parsed_sections": sorted(secs.keys()),
        "tables_indexed": len(re.findall(r"\\begin\{tabular\*?\}", combined_clean)),
        "table_numbers_indexed": len(table_nums),
        "abstract_result_count": abs_prof.get("result_count", 0) if abs_prof else None,
    }
    return diags, coverage


# ── High-Precision EN/ZH Anti-Blog-Tone Detector (`NARR-BLOG-TONE`) ─────────

_BLOG_STRONG = {
    "invite": re.compile(
        r"^(?:(?:let's|let us) (?:pause|stop)(?: here| for a moment)? (?:and|to) ask ourselves\b"
        r"|have you ever (?:wondered|asked yourself) (?:why|how|what|whether|if)\b"
        r"|(?:让我们|咱们)(?:先|不妨)?(?:停下来|停一下|停一停|暂停一下)[,， ]*(?:再|来)?(?:问问|问一问)自己"
        r"|你(?:有没有|是否曾经|可曾)想过[,， ]*(?:为什么|为何|如果))"
    ),
    "reveal": re.compile(
        r"^(?:(?:but\s+)?here(?:'s| is) (?:the catch|the kicker|the twist)(?=\s*[:.!…]|$)"
        r"|(?:surprisingly,\s*)?the answer (?:is )?(?:hiding|hidden) in plain sight\b"
        r"|(?:接下来|现在)?(?:见证奇迹|揭晓谜底)的时刻到了"
        r"|(?:好戏|重头戏)才刚刚开始"
        r"|答案就藏在(?:我们|你)(?:的)?眼皮底下)"
    ),
}
_BLOG_READER = re.compile(r"^(?:you (?:might|may|would) think\b|你(?:或许|可能|也许)(?:会)?(?:认为|以为))")
_BLOG_RECAP = re.compile(r"^(?:in a nutshell(?=\s*[,.:!…]|$)|(?:说白了|一句话搞懂|通俗点儿?说)(?=[,，.:!…]|$))")
_BLOG_PIVOT = re.compile(r"(?:\b(?:but|yet|actually|think again|as it turns out)\b|(?:然而|但是|可惜|恰恰相反|事实却是|你错了))")
_BLOG_ANSWER = re.compile(r"^(?:(?:the answer is|of course|you guessed it|absolutely)(?=\s|[,.!:]|$)|(?:答案(?:是|很简单)|当然|没错|猜对了|你猜对了))")
_BLOG_STAGE = re.compile(r"(?:\b(?:you guessed it|think again|as it turns out)\b|(?:你猜对了|猜猜看|你猜怎么着|答案很简单)|!|！)")

_BLOG_GUIDANCE: dict[str, tuple[str, str]] = {
    "invite": ("Delete the audience-directed prompt and state the research question and its conditions directly.", "Preserve the underlying scientific question."),
    "reveal": ("Delete the staged reveal phrase and state the exact incompatibility or empirical observation directly.", "Preserve the original qualification and direction; do not inflate surprise."),
    "reader": ("Replace mind-reading of the reader with the concrete prior assumption or baseline expectation.", "Do not fabricate field consensus or drop the baseline condition."),
    "recap": ("Replace conversational summary filler with the verifiable proposition directly.", "Keep all scope qualifiers intact."),
    "dialogue": ("Collapse staged self-Q&A into hypothesis, discriminating test, and observed outcome.", "Preserve genuine standalone research questions."),
}
_QUOTE_ENV_RE = re.compile(r"\\begin\{(quote|quotation|dialogue|verbatim|lstlisting|minted|tabular\*?|table\*?|figure\*?|equation\*?|align\*?|algorithm|algorithmic)\}.*?\\end\{\1\}", re.S | re.I)
_DIRECT_QUOTE_RE = re.compile(r'``[^`]{0,300}\'\'|"[^"\n]{1,300}"|“[^”\n]{1,300}”')


def _norm_blog_sentence(s: str) -> str:
    txt = unicodedata.normalize("NFKC", s)
    txt = txt.replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')
    txt = re.sub(r"\s+", " ", txt).strip().lower()
    return txt


def check_blog_tone(raw_tex: str, *, rel: str = "") -> list[dict[str, Any]]:
    """Detect performative blog/lecture register in author prose (0% FP on pre-AI academic classics)."""
    # Strip environments, captions, section headers, and direct quoted speech before checking author prose
    body = _QUOTE_ENV_RE.sub("\n\n", raw_tex)
    body = re.sub(r"\\caption(?:\[[^\]]*\])?\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}", "\n\n", body)
    body = re.sub(r"^\s*\\(?:(?:sub)*section|paragraph|title)\*?\{[^\n]*$", "", body, flags=re.M)
    body = re.sub(r"\\(?:cite[a-z*]*|ref|eqref|label)\{[^}]*\}", " ", body)
    body = re.sub(r"\\[a-zA-Z]+\*?(?:\[[^\]]*\])?", " ", body)
    body = re.sub(r"[{}]", " ", body)
    body = _DIRECT_QUOTE_RE.sub(" ", body)

    diags: list[dict[str, Any]] = []
    for para in re.split(r"\n\s*\n", body):
        raw_sents = [x.strip() for x in re.split(r"(?<=[.!?。！？])\s+|(?<=[。！？])", para.strip()) if x.strip()]
        if not raw_sents:
            continue
        sents = [_norm_blog_sentence(x) for x in raw_sents]
        i = 0
        while i < len(sents):
            s = sents[i]
            nxt = sents[i + 1] if i + 1 < len(sents) else ""
            grp = next((k for k, rx in _BLOG_STRONG.items() if rx.match(s)), None)
            span_end = i + 1
            if grp is None and _BLOG_READER.match(s) and _BLOG_PIVOT.search(s + " " + nxt):
                grp = "reader"
                span_end = i + (1 if _BLOG_PIVOT.search(s) else 2)
            elif grp is None and _BLOG_RECAP.match(s) and _BLOG_STAGE.search(s + " " + nxt):
                grp = "recap"
                span_end = i + (1 if _BLOG_STAGE.search(s) else 2)
            elif grp is None and i + 3 < len(sents):
                q1, a1, q2, a2 = sents[i : i + 4]
                if q1.endswith(("?", "？")) and q2.endswith(("?", "？")) and _BLOG_ANSWER.match(a1) and _BLOG_ANSWER.match(a2) and _BLOG_STAGE.search(a1 + " " + a2):
                    grp = "dialogue"
                    span_end = i + 4
            if grp is not None:
                rew, guard = _BLOG_GUIDANCE[grp]
                obs = " ".join(raw_sents[i:span_end])[:120]
                diags.append(make_diagnostic(
                    "NARR-BLOG-TONE", "warning", f"[{grp}] {obs}",
                    move_to="in_place", rewrite_move=rew, guardrail=guard, location=rel,
                ))
                i = span_end
            else:
                i += 1
    return diags
