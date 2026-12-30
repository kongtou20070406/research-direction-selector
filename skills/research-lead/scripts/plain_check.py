"""Zero-token plain-language, prose honesty, archive readability & ACL ARR checker (adapted from mizorewww/ml-paper-audit, MIT License).

Four-view zero-token parser (prose, stat, link, sections) + 2-tier prose diagnostics (`blocker` / `warn`, 0% FP on pre-AI classics):
- `prose`: long-sentence cadence runs, unsupported `significantly` claims, evasive spin, boundary honesty, and ACL ARR compliance.
- `chat`: plain-language supervisor check (`CHAT-FORMULA`, `CHAT-ACRONYM-LOAD`, `CHAT-REPORT-WALL`,
  `CHAT-NUMBER-BRICK`, `CHAT-BACKTICK-SPAM`, `CHAT-BOLD-OUTLINE`, `CHAT-HYPE`, `CHAT-ORPHAN-OPTION`).
- `archive`: daily Markdown archive readability (`ARCH-NO-VERDICT-TOP`, `ARCH-LOG-DIARY-WALL`,
  `ARCH-CODENAME-SLUDGE`, `ARCH-DENSE-BRICK`, `ARCH-CLI-NOISE`) via `rds_archive_readability`.

Usage:
    python skills/research-lead/scripts/plain_check.py --mode prose path/to/draft.tex [--venue auto|acl|icml|neurips] [--json]
    python skills/research-lead/scripts/plain_check.py --mode chat path/to/reply.md [--json]
    python skills/research-lead/scripts/plain_check.py --mode archive path/to/note.md [--json]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

# ── Four-view LaTeX / Markdown / Plain parser helpers ────────────────────────

_LATEX_HINT_RE = re.compile(
    r"\\(?:documentclass|usepackage|section\*?|subsection\*?|begin\{(?:document|abstract|equation|align|figure|table|itemize|proof|theorem)\}|cite[tp]?\{|ref\{|textbf\{|emph\{)"
)
_URL_PROTECT_RE = re.compile(r"(?:\\(?:url|href)\{[^{}]*\}|https?://[^\s}]+)")
_BLOCK_ENV_PROSE_RE = re.compile(
    r"\\begin\{(verbatim|lstlisting|minted|algorithm|algorithmic|tabular\*?|tabularx|longtable|"
    r"equation\*?|align\*?|gather\*?|multline\*?|eqnarray\*?|proof|theorem|lemma|proposition|"
    r"corollary|definition|remark)\}.*?\\end\{\1\}",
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

# ── Honesty & ACL ARR patterns ───────────────────────────────────────────────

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
    r"\bp\s*(<=|>=|≤|≥|<|>|=)\s*("
    r"10\^\s*\{?\s*-?\d+\s*\}?"
    r"|[0-9]*\.?[0-9]+(?:[eE][-+]?[0-9]+)?(?:\s*(?:\\times|×)\s*10\^\s*\{?\s*-?\d+\s*\}?)?"
    r")",
    re.I,
)


def _eval_pvalues(window: str) -> tuple[bool, bool]:
    """Return `(has_sig_p, has_nonsig_p)` via numeric float evaluation (handles `8.2e-1`, `p < 0.5`, `10^{-4}`)."""
    has_sig, has_nonsig = False, False
    for op, raw_num in _PVAL_PARSE_RE.findall(window):
        s = raw_num.strip()
        m_pow = re.fullmatch(r"10\^\s*\{?\s*(-?\d+)\s*\}?", s)
        m_sci = re.match(r"([0-9]*\.?[0-9]+)\s*(?:\\times|×)\s*10\^\s*\{?\s*(-?\d+)\s*\}?", s)
        try:
            if m_pow:
                val = 10.0 ** int(m_pow.group(1))
            elif m_sci:
                val = float(m_sci.group(1)) * (10.0 ** int(m_sci.group(2)))
            else:
                val = float(s)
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
_ACK_SECTION_RE = re.compile(r"\\section\*?\{Acknowledge?ments?\}", re.I)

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


_SECTION_KEY_RULES = (
    ("abstract", ("abstract",)), ("introduction", ("intro",)),
    ("related", ("related", "background", "prior work")), ("limitations", ("limitation",)),
    ("acknowledgments", ("acknowledg",)), ("conclusion", ("conclusion", "summary")),
    ("discussion", ("discussion",)), ("experiments", ("experiment", "evaluation", "result", "analysis")),
    ("method", ("method", "approach", "model", "architecture", "setup", "framework")),
    ("appendix", ("appendix", "ethic", "broader")),
)


def _canonical_section_key(raw_title: str) -> str:
    low = re.sub(r"[^a-z\s]", " ", raw_title.lower()).strip()
    for key, cues in _SECTION_KEY_RULES:
        if any(c in low for c in cues):
            return key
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
            sections.append({"key": "preamble", "title": "preamble", "start_line": 1, "end_line": end0,
                "raw": "\n".join(raw_lines[:end0]), "prose": "\n".join(prose_lines[:end0]), "stat": "\n".join(stat_lines[:end0])})
        for idx, (sline, skey, stitle) in enumerate(markers):
            eline = (markers[idx + 1][0] - 1) if idx + 1 < len(markers) else len(raw_lines)
            sections.append({"key": skey, "title": stitle, "start_line": sline, "end_line": eline,
                "raw": "\n".join(raw_lines[sline - 1 : eline]), "prose": "\n".join(prose_lines[sline - 1 : eline]),
                "stat": "\n".join(stat_lines[sline - 1 : eline])})
    else:
        sections.append({"key": "body", "title": "body", "start_line": 1, "end_line": max(1, len(raw_lines)),
            "raw": link_view, "prose": prose_view, "stat": stat_view})
    sec_count = sum(1 for m in markers if m[1] not in ("preamble",))
    has_doc = bool(re.search(r"\\documentclass\b|\\begin\{document\}", link_view))
    doc_scope = "manuscript" if (has_doc or sec_count >= 3) else "snippet"
    return {"is_latex": latex_mode, "doc_scope": doc_scope, "link_view": link_view, "stat_view": stat_view, "prose_view": prose_view, "sections": sections}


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


def _mk_finding(
    code: str, severity: str, axis: str, count: int, prefer: str, rewrite: str, samples: list[dict[str, Any]]
) -> dict[str, Any]:
    first_line = next((int(s["line"]) for s in samples if isinstance(s, dict) and s.get("line")), 1)
    return {"code": code, "severity": severity, "axis": axis, "count": count, "line": first_line, "prefer": prefer, "rewrite": rewrite, "samples": samples[:5]}


def _detect_venue(link_view: str, venue: str) -> str:
    v = (venue or "auto").strip().lower()
    if v != "auto":
        return v
    venue_pats = (
        ("acl", r"\\usepackage(?:\[[^\]]*\])?\{(?:acl|emnlp|naacl|eacl|arr)\b|acl_natbib"),
        ("icml", r"\\usepackage(?:\[[^\]]*\])?\{icml"),
        ("neurips", r"\\usepackage(?:\[[^\]]*\])?\{neurips"),
    )
    for name, pat in venue_pats:
        if re.search(pat, link_view, re.I):
            return name
    return "general"


def check_prose(text: str, *, venue: str = "auto", include_nits: bool = False) -> dict[str, Any]:
    """Run 4-view rhythm, statistical honesty, evasive-spin & ACL ARR audit (`blocker` / `warn`)."""
    del include_nits
    views = build_text_views(text)
    prose, stat, link, sections, doc_scope = views["prose_view"], views["stat_view"], views["link_view"], views["sections"], views["doc_scope"]
    eff_venue = _detect_venue(link, venue)

    findings: list[dict[str, Any]] = []

    # 1. RHYTHM-LONG-RUN (computed across body prose excluding preamble/acks)
    body_sents: list[tuple[int, str]] = []
    for sec in sections:
        if sec["key"] in ("preamble", "acknowledgments"):
            continue
        body_sents.extend(_split_sentences_with_lines(sec["prose"], sec["start_line"]))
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

    words = re.findall(r"[A-Za-z][A-Za-z'-]*", prose)
    valid_sent_lens = [sl for sl in sent_lens if sl >= 4]

    # 2. RHET-UNSUPPORTED-SIGNIFICANT (uses stat_view so `$p < 0.01$` & `95% CI` are preserved!)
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

    # 3. RHET-EVASIVE-SPIN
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

    # 4–7. ACL ARR & Manuscript Honesty Checks (manuscript-scoped only!)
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

    counts = {
        "blocker": sum(1 for f in findings if f["severity"] == "blocker"),
        "warn": sum(1 for f in findings if f["severity"] == "warn"),
        "nit": 0,
    }
    audit_risk = "high" if counts["blocker"] > 0 else ("medium" if counts["warn"] >= 2 else "low")
    return {
        "mode": "prose", "doc_scope": doc_scope, "venue": eff_venue, "is_latex": views["is_latex"],
        "words": len(words), "audit_risk": audit_risk, "audit_counts": counts,
        "metrics": {"sentences": len(valid_sent_lens), "sections": [s["key"] for s in sections]},
        "finding_count": sum(f["count"] for f in findings), "findings": findings,
    }


def load_text_with_inputs(path: Path) -> str:
    """Read a file (expanding local `\\input{}` / `\\include{}` once per file) or aggregate `.tex` files in a directory."""
    if path.is_dir():
        texs = sorted(p for p in path.rglob("*.tex") if ".gate_cache" not in p.parts)
        return "\n\n".join(p.read_text(encoding="utf-8-sig", errors="replace") for p in texs)
    visited: set[Path] = set()

    def _read_rec(p: Path) -> str:
        rp = p.resolve()
        if rp in visited or not rp.is_file(): return ""
        visited.add(rp)
        def _repl(m: re.Match[str]) -> str:
            rel = m.group(1).strip()
            for cand in (rp.parent / rel, rp.parent / f"{rel}.tex"):
                if cand.is_file(): return "\n" + _read_rec(cand) + "\n"
            return m.group(0)
        return _TEX_INPUT_RE.sub(_repl, rp.read_text(encoding="utf-8-sig", errors="replace"))

    return _read_rec(path)


def _max_table_data_rows(text: str) -> int:
    """Return the largest Markdown table data-row count in text (0 if no table)."""
    lines, max_rows, i = text.splitlines(), 0, 0
    while i < len(lines) - 1:
        if lines[i].lstrip().startswith("|") and _CHAT_TABLE_SEP_RE.match(lines[i + 1]):
            j = i + 2
            while j < len(lines) and lines[j].lstrip().startswith("|"): j += 1
            max_rows, i = max(max_rows, j - (i + 2)), j
        else:
            i += 1
    return max_rows


def _find_number_bricks(text: str) -> list[dict[str, Any]]:
    """Flag dense non-table prose paragraphs (>=140 chars with >=8 numeric tokens) that should be a compact table."""
    return [
        {"line": i, "chars": len(s), "numbers": len(nums)}
        for i, ln in enumerate(text.splitlines(), 1)
        if (s := ln.strip()) and not s.startswith("|") and len(s) >= 140 and len(nums := _CHAT_NUM_TOKEN_RE.findall(s)) >= 8
    ]


def _find_backtick_spam(text: str) -> list[dict[str, Any]]:
    """Flag lines packing >=5 short inline backtick chips (creates noisy pill-speckled rendering in dark UIs)."""
    return [
        {"line": i, "count": len(ticks)}
        for i, ln in enumerate(text.splitlines(), 1)
        if (s := ln.strip()) and not s.startswith("```") and len(ticks := _CHAT_INLINE_TICK_RE.findall(s)) >= 5
    ]


def check_chat(text: str, *, max_chars: int | None = None) -> dict[str, Any]:
    """Check a supervisor chat summary against ml-paper-audit's plain-language constraints."""
    del max_chars
    findings: list[dict[str, Any]] = []
    if _CHAT_FORMULA_RE.search(text):
        findings.append({"code": "CHAT-FORMULA", "count": len(_CHAT_FORMULA_RE.findall(text)), "prefer": "explain the relation in plain words without inline LaTeX formulas"})
    acronyms = sorted({m.group(1) for m in _CHAT_ACRONYM_RE.finditer(text) if m.group(1) not in _CHAT_COMMON_ACRONYMS})
    if len(acronyms) >= 3:
        findings.append({"code": "CHAT-ACRONYM-LOAD", "count": len(acronyms), "prefer": f"translate private/niche acronyms into plain words ({', '.join(acronyms[:6])})"})
    headings = _CHAT_HEADING_RE.findall(text)
    max_tbl_rows = _max_table_data_rows(text)
    if _CHAT_NUMBERED_HEADING_RE.search(text) or len(headings) >= 3 or max_tbl_rows > 5:
        findings.append({
            "code": "CHAT-REPORT-WALL", "count": 1,
            "prefer": "use at most one clean card header (`---` + `### HH:MM · topic`) and <=5-row tables; avoid numbered `### 1.` report walls",
        })
    bricks = _find_number_bricks(text)
    if bricks:
        findings.append({
            "code": "CHAT-NUMBER-BRICK", "count": len(bricks),
            "prefer": "do not cram >=8 numbers into a dense prose paragraph; present multi-arm metrics in a compact <=5-row table",
        })
    tick_spam = _find_backtick_spam(text)
    if tick_spam:
        findings.append({
            "code": "CHAT-BACKTICK-SPAM", "count": len(tick_spam),
            "prefer": "reserve inline backticks for commands/paths; write plain metrics, arrows, and short variables without backtick pills",
        })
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
            "code": "CHAT-ORPHAN-OPTION", "count": len(ref_opts),
            "prefer": f"referenced option {missing_str} without listing explicit A/B options; write out each option (action + cost/tradeoff) before recommending one",
        })
    return {"mode": "chat", "chars": len(text.strip()), "finding_count": len(findings), "findings": findings}


def _load_archive_mod():
    sdir = Path(__file__).resolve().parents[3] / "scripts"
    if sdir.is_dir() and str(sdir) not in sys.path:
        sys.path.insert(0, str(sdir))
    import rds_archive_readability
    return rds_archive_readability


def check_archive(text: str, *, name: str = "note.md") -> dict[str, Any]:
    """Check a daily Markdown archive for human readability via `rds_archive_readability`."""
    return _load_archive_mod().audit_archive_markdown(text, name=name)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Four-view plain-language, prose honesty, archive readability & ACL ARR checker (0 LLM tokens).")
    ap.add_argument("file", nargs="?", type=Path, default=None, help="File or directory to inspect (reads stdin if omitted).")
    ap.add_argument("--mode", choices=("prose", "chat", "archive"), default="prose")
    ap.add_argument("--venue", choices=("auto", "acl", "icml", "neurips", "cvpr", "jmlr", "general"), default="auto")
    ap.add_argument("--allow-tex", action="store_true", help="Force running chat/prose plain_check directly on .tex sources")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    if args.file is not None and not args.allow_tex and (
        (args.file.is_file() and args.file.suffix.lower() == ".tex")
        or (args.file.is_dir() and any(args.file.glob("*.tex")) and not any(args.file.glob("*.md")))
    ):
        skip_res = {
            "mode": args.mode, "skipped_tex_use_paper_gate": True, "finding_count": 0,
            "findings": [], "audit_risk": "low", "audit_counts": {"blocker": 0, "warn": 0, "info": 0},
        }
        msg = f"PLAIN_CHECK [{args.mode}] skipped .tex target (use `rds verify`, or `--allow-tex`)"
        print(json.dumps(skip_res, ensure_ascii=False, indent=2) if args.json else msg)
        return 0

    if args.mode == "archive":
        mod = _load_archive_mod()
        if args.file is not None:
            if not args.file.exists():
                print(f"PLAIN_CHECK [archive] error: target not found: {args.file}", file=sys.stderr)
                return 2
            res = mod.audit_archive_path(args.file)
        else:
            res = mod.audit_archive_markdown(sys.stdin.read(), name="<stdin>")
        print(json.dumps(res, ensure_ascii=False, indent=2) if args.json else mod.format_archive_report(res))
        return 0 if res["ok"] else 1

    if args.file is not None and not args.file.exists():
        print(f"PLAIN_CHECK [{args.mode}] error: target not found: {args.file}", file=sys.stderr)
        return 2
    raw = load_text_with_inputs(args.file) if args.file else sys.stdin.read()
    res = check_chat(raw) if args.mode == "chat" else check_prose(raw, venue=args.venue)
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if res["mode"] == "prose":
        c = res["audit_counts"]
        print(f"PLAIN_CHECK [prose] risk={res['audit_risk']} scope={res['doc_scope']} venue={res['venue']} blocker={c['blocker']} warn={c['warn']}")
        for f in res["findings"]:
            if f["severity"] in ("blocker", "warn"):
                print(f"  - [{f['severity'].upper()}][{f['code']}] L{f['line']} ({f['count']}) -> {f['rewrite']}")
    else:
        print(f"PLAIN_CHECK [chat] findings={res['finding_count']}")
        for f in res["findings"]:
            print(f"  - [{f['code']}] ({f['count']}) -> {f['prefer']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
