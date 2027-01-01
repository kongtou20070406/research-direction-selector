"""Plain-language prose/chat/ARR checker, process-leak scanner, and optional cadence advisor (`rds.doc.audit_plain`).

Zero LLM tokens by default. Loads pattern specs from `rds/doc/data/prose_rules.json` via `rds.doc.tex_parse`.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

import rds.doc.tex_parse as tex_parse
import rds.kernel.fs as kfs

_PR = tex_parse.load_doc_data("prose_rules")
_PC = _PR["plain_check"]
_PCP = _PC["patterns"]
_PL = _PR["process_leak"]

_DISPLAY_MATH_RE = re.compile(r"(?<!\\)\$\$[\s\S]*?(?<!\\)\$\$|(?<!\\)\\\[[\s\S]*?(?<!\\)\\\]")
_INLINE_MATH_RE = re.compile(r"(?<!\\)\$(?!\$|\d+\b\s+(?:to|and|or|-)\s+\$)(?:\\.|[^$\\\n])+(?<!\\)\$")


def _blank_keep_newlines(m: re.Match[str]) -> str:
    return "\n" * m.group(0).count("\n") or " "


def _line_of(text: str, pos: int) -> int:
    return text.count("\n", 0, max(0, pos)) + 1

# ── Plain Check (Prose + Chat + ACL ARR) Regexes ─────────────────────────────

_LATEX_HINT_RE = re.compile(
    r"\\(?:documentclass|usepackage|section\*?|subsection\*?|begin\{(?:document|abstract|equation|align|figure|table|itemize|proof|theorem)\}"
    r"|cite[tp]?\{|ref\{|textbf\{|emph\{)"
)
_URL_PROTECT_RE = re.compile(r"(?:\\(?:url|href)\{[^{}]*\}|https?://[^\s}]+)")
_BLOCK_ENV_PROSE_RE = re.compile(
    r"\\begin\{(verbatim|lstlisting|minted|algorithm|algorithmic|tabular\*?|tabularx|longtable|equation\*?|align\*?"
    r"|gather\*?|multline\*?|eqnarray\*?|proof|theorem|lemma|proposition|corollary|definition|remark)\}.*?\\end\{\1\}",
    re.S | re.I,
)
_BLOCK_ENV_STAT_RE = re.compile(r"\\begin\{(verbatim|lstlisting|minted|algorithm|algorithmic|tabular\*?|tabularx|longtable)\}.*?\\end\{\1\}", re.S | re.I)
_CODE_FENCE_RE = re.compile(r"```[\s\S]*?```")
_CITE_REF_RE = re.compile(r"\\(?:cite[a-zA-Z*]*|ref|eqref|cref|Cref|autoref|label|url|href|bibliography|bibliographystyle)(?:\[[^\]]*\])*\{[^{}]*\}")
_TEX_INPUT_RE = re.compile(r"\\(?:input|include)\{([^}]+)\}")
_SEC_HEADING_RE = re.compile(r"^\s*(?:\\(section|subsection)\*?\{([^}\n]+)\}|(#{1,3})\s+([^\n]+)|\\begin\{(abstract)\})", re.M)
_SIGNIFICANT_CLAIM_RE = re.compile(_PCP["significant_claim"], re.I)
_STAT_EVIDENCE_RE = re.compile(_PCP["stat_evidence"], re.I)
_PVAL_PARSE_RE = re.compile(r"\bp\s*(<=|>=|≤|≥|<|>|=)\s*(10\^\s*\{?\s*-?\d+\s*\}?|[0-9]*\.?[0-9]+(?:[eE][-+]?[0-9]+)?(?:\s*(?:\\times|×)\s*10\^\s*\{?\s*-?\d+\s*\}?)?)", re.I)
_EVASIVE_SPIN_RE = re.compile(_PCP["evasive_spin"], re.I)
_BOUNDARY_HONESTY_RE = re.compile(_PCP["boundary_honesty"], re.I)
_CAMERA_READY_RE = re.compile(_PCP["camera_ready"], re.I)
_ANON_REPO_URL_RE = re.compile(_PCP["anon_repo_url"], re.I)
_SELF_CITE_LEAK_RE = re.compile(_PCP["self_cite_leak"], re.I)
_ACK_SECTION_RE = re.compile(r"\\section\*?\{Acknowledge?ments?\}", re.I)
_CHAT_COMMON_ACRONYMS: frozenset[str] = frozenset(_PC["chat_common_acronyms"])
_CHAT_FORMULA_RE = re.compile(r"\$[^$\n]{2,}\$|\\(?:frac|sum|mathbb|mathcal|alpha|beta|gamma|theta|lambda)\b")
_CHAT_ACRONYM_RE = re.compile(r"\b([A-Z]{2,5})\b")
_CHAT_HEADING_RE = re.compile(r"^\s*#{1,4}\s+\S", re.M)
_CHAT_NUMBERED_HEADING_RE = re.compile(r"^\s*#{1,4}\s+\d+[.、\s]", re.M)
_CHAT_TABLE_SEP_RE = re.compile(r"^\s*\|[\s:|-]+\|\s*$")
_CHAT_NUM_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_])[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?%?(?![A-Za-z0-9_])")
_CHAT_INLINE_TICK_RE = re.compile(r"`[^`\n]{1,24}`")
_CHAT_BOLD_COLON_RE = re.compile(r"^\s*(?:[-*]|\d+\.)\s+\*\*[^*\n]{2,24}\*\*\s*[:：]", re.M)
_CHAT_HYPE_RE = re.compile(_PCP["chat_hype"], re.I)
_CHAT_OPTION_REF_RE = re.compile(_PCP["chat_option_ref"], re.I)
_CHAT_OPTION_DEF_RE = re.compile(_PCP["chat_option_def"], re.M)

# ── Process Leak Regexes ─────────────────────────────────────────────────────

_PL_OBJECTS = {lang: re.compile(pat, re.I if lang == "en" else 0) for lang, pat in _PL["objects"].items()}
_PL_CUES = {
    lang: {k: re.compile(p, re.I if lang == "en" else 0) for k, p in mp.items()}
    for lang, mp in _PL["cues"].items()
}
_PL_FUTURE_WORK = {lang: re.compile(pat, re.I if lang == "en" else 0) for lang, pat in _PL["future_work"].items()}
_PL_DIRECT_CUES = {
    lang: {k: re.compile(p, re.I if lang == "en" else 0) for k, p in mp.items()}
    for lang, mp in _PL["direct_cues"].items()
}
_PL_FUTURE_PLAN = {lang: re.compile(pat, re.I if lang == "en" else 0) for lang, pat in _PL["future_plan"].items()}
_PL_INLINE_PROSE: frozenset[str] = frozenset(_PL["inline_prose"])
_PL_DISCUSSION = re.compile(r"\b(?:discussion|conclusions?)\b|讨论|结论|总结", re.I)
_PL_ABBREV = re.compile(r"\b(?:et al|e\.g|i\.e|vs|figs?|tabs?|eqs?|secs?|app|refs?|pp|cf|approx)\.", re.I)
_PL_BOUNDARY = re.compile(r"(?<=[。！？])|(?<=[.!?])[\"'”’)\]]*(?=[ \t\r\n\x1e\u4e00-\u9fff]|$)|(?P<separator>\n[ \t\r]*\n|\x1e)")
_PL_MD_STRUCT = re.compile(
    r"\A---[ \t]*\r?\n[\s\S]*?^---[ \t]*(?:\r?\n|$)|^[ \t]*(?P<fence>```|~~~|\$\$)[^\n]*\n[\s\S]*?^[ \t]*(?P=fence)[ \t]*$|"
    r"^[ \t]*(?P<level>#{1,6})[ \t]+(?P<title>[^\n]+)|^[ \t]*[>|][^\n]*", re.M,
)
_CODENAME_ID_RE = re.compile(r"(?:^|[\s:/_{-]|\\_)(track(?:[a-z]|\d+)(?:\\?_[a-z0-9]+|(?=[./}-]|$))|phase\d+\\?_[a-z0-9]+|v\d+\\?_[a-z][a-z0-9]*)", re.I)
_LABEL_GFX_RE = re.compile(r"\\(label|includegraphics(?:\[[^\]]*\])?)\s*\{([^}]+)\}")
_TAB_ENV_RE = re.compile(r"\\begin\{tabular\*?\}.*?\\end\{tabular\*?\}", re.S)
_CAMEL_EXP_RE = re.compile(r"\b([A-Z][a-z]{2,}[A-Z][a-z]+[A-Za-z0-9]*(?:[-+][A-Z][A-Za-z0-9]*)+)\b")
_SIZE_SUFFIX_RE = re.compile(r"-(?:Tiny|Small|Base|Large|Huge|Mini|Nano|Pro|Plus|Flash|Lite|Full|Only|Short|Long|Fast|Slow)$")

# ── Cadence Advisor Constants ────────────────────────────────────────────────

INSTALL_HINT = "python scripts/bootstrap.py setup --yes --install-companions cadence"
ADVISORY_BOUNDARY = (
    "Advisory diagnostic only (never an Exit-1 gate): use top paragraphs and switch points solely to "
    "tighten repetitive cadence or splice seams while preserving exact claims/math/citations behind `rds polish-check`."
)
_L1_CHANNELS = frozenset({"nominalization_suffix_rate", "passive_aux_participle_rate", "quant_citation_density"})
_L3_CHANNELS = frozenset({"bare_demonstrative_opener", "discourse_connective_opener", "sentence_tail_closure_phase"})
_LVL_FALLBACK_FIX = {
    "L1": "Replace abstract nominal/passive chains with concrete domain subjects and active verbs.",
    "L2": "Break uniform 20-32w runs with a crisp <=16w anchor paired with an evidence sentence.",
    "L3": "Replace generic openers or closers with domain-entity bridges and concrete endings.",
}


# ── Part 3: Plain-Language, Honesty & ACL ARR Checker ────────────────────────

def _eval_pvalues(window: str) -> tuple[bool, bool]:
    has_sig = has_nonsig = False
    for op, raw_num in _PVAL_PARSE_RE.findall(window):
        s = raw_num.strip()
        try:
            if m_pow := re.fullmatch(r"10\^\s*\{?\s*(-?\d+)\s*\}?", s):
                val = 10.0 ** int(m_pow.group(1))
            elif m_sci := re.match(r"([0-9]*\.?[0-9]+)\s*(?:\\times|×)\s*10\^\s*\{?\s*(-?\d+)\s*\}?", s):
                val = float(m_sci.group(1)) * (10.0 ** int(m_sci.group(2)))
            else:
                val = float(s)
        except ValueError:
            continue
        if op in ("<", "<=", "≤"):
            has_sig = has_sig or (val <= 0.05 + 1e-12)
            has_nonsig = has_nonsig or (val > 0.05 + 1e-12)
        else:
            has_sig = has_sig or (op == "=" and val < 0.05)
            has_nonsig = has_nonsig or not (op == "=" and val < 0.05)
    return has_sig, has_nonsig


def build_text_views(text: str, *, is_latex: bool | None = None) -> dict[str, Any]:
    """Build 4 line-preserving text views (`prose`, `stat`, `link`, `sections`) plus `doc_scope`."""
    latex_mode = bool(_LATEX_HINT_RE.search(text)) if is_latex is None else bool(is_latex)
    if latex_mode:
        out_lines = []
        for ln in text.splitlines():
            prot = [m.span() for m in _URL_PROTECT_RE.finditer(ln)]
            cut = next((i for i, ch in enumerate(ln) if ch == "%" and not (i > 0 and ln[i - 1] == "\\") and not any(a <= i < b for a, b in prot)), len(ln))
            out_lines.append(ln[:cut])
        link_view = "\n".join(out_lines)
    else:
        link_view = text
    stat_view = _CITE_REF_RE.sub(_blank_keep_newlines, _BLOCK_ENV_STAT_RE.sub(_blank_keep_newlines, _CODE_FENCE_RE.sub(_blank_keep_newlines, link_view)))
    prose_base = _CODE_FENCE_RE.sub(_blank_keep_newlines, link_view)
    prose_base = _BLOCK_ENV_PROSE_RE.sub(_blank_keep_newlines, prose_base)
    prose_base = _INLINE_MATH_RE.sub(_blank_keep_newlines, _DISPLAY_MATH_RE.sub(_blank_keep_newlines, prose_base))
    prose_view = _CITE_REF_RE.sub(_blank_keep_newlines, prose_base)
    raw_lines, prose_lines, stat_lines = link_view.splitlines(), prose_view.splitlines(), stat_view.splitlines()
    sec_rules = (
        ("abstract", ("abstract",)), ("introduction", ("intro",)), ("related", ("related", "background", "prior work")),
        ("limitations", ("limitation",)), ("acknowledgments", ("acknowledg",)), ("conclusion", ("conclusion", "summary")),
        ("discussion", ("discussion",)), ("experiments", ("experiment", "evaluation", "result", "analysis")),
        ("method", ("method", "approach", "model", "architecture", "setup", "framework")), ("appendix", ("appendix", "ethic", "broader")),
    )
    markers = []
    for m in _SEC_HEADING_RE.finditer(link_view):
        title = (m.group(2) or m.group(4) or m.group(5) or "").strip()
        if title:
            low = re.sub(r"[^a-z\s]", " ", title.lower()).strip()
            skey = next((k for k, cues in sec_rules if any(c in low for c in cues)), (low.split()[0] if low else "body"))
            markers.append((link_view.count("\n", 0, m.start()) + 1, skey, title))
    sections: list[dict[str, Any]] = []
    if markers:
        if markers[0][0] > 1:
            e0 = markers[0][0] - 1
            sections.append({
                "key": "preamble", "title": "preamble", "start_line": 1, "end_line": e0,
                "raw": "\n".join(raw_lines[:e0]), "prose": "\n".join(prose_lines[:e0]), "stat": "\n".join(stat_lines[:e0]),
            })
        for idx, (sl, sk, st) in enumerate(markers):
            el = (markers[idx + 1][0] - 1) if idx + 1 < len(markers) else len(raw_lines)
            sections.append({
                "key": sk, "title": st, "start_line": sl, "end_line": el,
                "raw": "\n".join(raw_lines[sl - 1 : el]),
                "prose": "\n".join(prose_lines[sl - 1 : el]),
                "stat": "\n".join(stat_lines[sl - 1 : el]),
            })
    else:
        sections.append({"key": "body", "title": "body", "start_line": 1, "end_line": max(1, len(raw_lines)), "raw": link_view, "prose": prose_view, "stat": stat_view})
    doc_scope = "manuscript" if (re.search(r"\\documentclass\b|\\begin\{document\}", link_view) or sum(1 for m in markers if m[1] != "preamble") >= 3) else "snippet"
    return {"is_latex": latex_mode, "doc_scope": doc_scope, "link_view": link_view, "stat_view": stat_view, "prose_view": prose_view, "sections": sections}


def _split_sents_lines(text: str, base_line: int = 1) -> list[tuple[int, str]]:
    stripped_h = re.sub(r"\\(?:section|subsection|subsubsection|paragraph|caption|title|author)\*?\{[^{}]*\}", "\n", text)
    clean = re.sub(r"[{}]", " ", re.sub(r"\\[a-zA-Z]+\*?(?:\[[^\]]*\])?", " ", stripped_h))
    guarded = re.sub(r"\b(e\.g|i\.e|et al|Fig|Tab|Eq|Sec|vs|Dr|Prof)\.", r"\1<DOT>", clean, flags=re.I)
    out, pos = [], 0
    for m in re.finditer(r"(?:(?<!\d)\.(?!\d)|[!?。！？])(?:\s+|$)|\n{2,}", guarded):
        if seg := guarded[pos : m.end()].replace("<DOT>", ".").strip():
            out.append((base_line + clean.count("\n", 0, pos), re.sub(r"\s+", " ", seg)))
        pos = m.end()
    if tail := guarded[pos:].replace("<DOT>", ".").strip():
        out.append((base_line + clean.count("\n", 0, pos), re.sub(r"\s+", " ", tail)))
    return out


def check_prose(text: str, *, venue: str = "auto", include_nits: bool = False) -> dict[str, Any]:
    """Run 4-view rhythm, statistical honesty, evasive-spin & ACL ARR audit (`blocker` / `warn`)."""
    del include_nits
    views = build_text_views(text)
    prose, stat, link, sections, doc_scope = views["prose_view"], views["stat_view"], views["link_view"], views["sections"], views["doc_scope"]
    eff_venue = (venue or "auto").strip().lower()
    if eff_venue == "auto":
        v_pats = (
            ("acl", r"\\usepackage(?:\[[^\]]*\])?\{(?:acl|emnlp|naacl|eacl|arr)\b|acl_natbib"),
            ("icml", r"\\usepackage(?:\[[^\]]*\])?\{icml"),
            ("neurips", r"\\usepackage(?:\[[^\]]*\])?\{neurips"),
        )
        eff_venue = next((n for n, p in v_pats if re.search(p, link, re.I)), "general")
    findings: list[dict[str, Any]] = []

    def _mk(code: str, sev: str, axis: str, cnt: int, prefer: str, rewrite: str, samples: list[dict[str, Any]]) -> None:
        fl = next((int(s["line"]) for s in samples if isinstance(s, dict) and s.get("line")), 1)
        findings.append({"code": code, "severity": sev, "axis": axis, "count": cnt, "line": fl, "prefer": prefer, "rewrite": rewrite, "samples": samples[:5]})

    body_sents = [item for sec in sections if sec["key"] not in ("preamble", "acknowledgments") for item in _split_sents_lines(sec["prose"], sec["start_line"])]
    sent_lens = [len(re.findall(r"[A-Za-z][A-Za-z'-]*", s)) for _, s in body_sents]
    long_runs, run_start = [], -1
    for idx, sl in enumerate(sent_lens + [0]):
        if sl >= 32:
            if run_start == -1:
                run_start = idx
        elif run_start != -1:
            if idx - run_start >= 3:
                long_runs.append({"line": body_sents[run_start][0], "run_len": idx - run_start, "snippet": body_sents[run_start][1][:80]})
            run_start = -1
    if long_runs:
        _mk(
            "RHYTHM-LONG-RUN", "warn", "rhythm", len(long_runs),
            "break runs of >=3 consecutive long sentences (>=32 words)",
            "Split one overloaded sentence into two shorter sentences.", long_runs,
        )

    stat_sents = _split_sents_lines(stat, 1)
    unsup_sig = []
    for idx, (ln, s) in enumerate(stat_sents):
        if _SIGNIFICANT_CLAIM_RE.search(s):
            win = " ".join(stat_sents[j][1] for j in range(max(0, idx - 1), min(len(stat_sents), idx + 2)))
            has_sig, has_nonsig = _eval_pvalues(win)
            if has_nonsig or (not has_sig and not _STAT_EVIDENCE_RE.search(win)):
                unsup_sig.append({"line": ln, "snippet": s[:90]})
    if unsup_sig:
        _mk(
            "RHET-UNSUPPORTED-SIGNIFICANT", "warn", "honesty", len(unsup_sig),
            "'significantly' without nearby statistical test",
            "Add p-value/95% CI/paired test or report the exact numeric difference.", unsup_sig,
        )

    spin_hits = [
        {"line": ln, "snippet": m.group(0)} for ln, s in stat_sents
        if (m := _EVASIVE_SPIN_RE.search(s)) and not (re.search(r"negligible|acceptable", m.group(0), re.I) and re.search(r"\d+(?:\.\d+)?\s*(?:%|dB|ms|pt|x|×)", s))
    ]
    if spin_hits:
        _mk("RHET-EVASIVE-SPIN", "warn", "honesty", len(spin_hits), "evasive euphemism hides a measured gap", "State the exact delta and failure regime directly.", spin_hits)

    words = re.findall(r"[A-Za-z][A-Za-z'-]*", prose)
    lim_secs = [s for s in sections if s["key"] == "limitations"]
    if doc_scope == "manuscript":
        if eff_venue == "acl" and not lim_secs:
            _mk(
                "ARR-LIMITATIONS-MISSING", "blocker", "arr", 1,
                "ACL ARR requires a dedicated Limitations section",
                "Add `\\section{Limitations}` before references.", [{"line": 1, "snippet": "missing \\section{Limitations}"}],
            )
        for lsec in lim_secs:
            if re.search(r"\\begin\{(?:figure|table)\*?\}|\\includegraphics\b", lsec["raw"], re.I):
                _mk(
                    "ARR-LIMITATIONS-CONTAMINATED", "blocker", "arr", 1,
                    "Limitations section must not contain figures/tables",
                    "Move figures/tables out of Limitations.", [{"line": lsec["start_line"], "snippet": lsec["title"]}],
                )
        if len(words) >= 250 and not _BOUNDARY_HONESTY_RE.search(prose):
            _mk(
                "ARR-NO-BOUNDARY-HONESTY", "warn", "honesty", 1,
                "manuscript contains no discussion of failure modes or assumptions",
                "State at least one concrete boundary condition or failure regime.", [{"line": 1, "snippet": "no boundary/failure cues found"}],
            )
        if not _CAMERA_READY_RE.search(link):
            anon_hits = [
                {"line": _line_of(link, m.start()), "snippet": m.group(0)} for m in _ANON_REPO_URL_RE.finditer(link)
                if not re.fullmatch(r"(?:anon(?:ymous)?(?:[-_][a-z0-9_-]+)?|placeholder|example|your[-_][a-z0-9_-]+)", m.group(1).lower())
            ]
            anon_hits.extend({"line": _line_of(link, m.start()), "snippet": m.group(0)} for m in _SELF_CITE_LEAK_RE.finditer(link))
            anon_hits.extend(
                {"line": _line_of(link, m.start()), "snippet": m.group(0)}
                for m in _ACK_SECTION_RE.finditer(link)
                if not re.search(r"\\if[a-z]*final", link[max(0, m.start() - 120) : m.start()], re.I)
            )
            if anon_hits:
                _mk(
                    "ARR-ANONYMITY-LEAK", "blocker", "arr", len(anon_hits),
                    "double-blind anonymity leak",
                    "Anonymize repo links, guard Acknowledgments, and cite prior work in third person.", anon_hits,
                )

    counts = {"blocker": sum(1 for f in findings if f["severity"] == "blocker"), "warn": sum(1 for f in findings if f["severity"] == "warn"), "nit": 0}
    return {
        "mode": "prose", "doc_scope": doc_scope, "venue": eff_venue, "is_latex": views["is_latex"], "words": len(words),
        "audit_risk": "high" if counts["blocker"] > 0 else ("medium" if counts["warn"] >= 2 else "low"), "audit_counts": counts,
        "metrics": {"sentences": sum(1 for sl in sent_lens if sl >= 4), "sections": [s["key"] for s in sections]},
        "finding_count": sum(f["count"] for f in findings), "findings": findings,
    }


def check_chat(text: str, *, max_chars: int | None = None) -> dict[str, Any]:
    """Lightweight advisory check for live chat replies (never a blocking Route-B gate)."""
    del max_chars
    findings: list[dict[str, Any]] = []
    if _CHAT_FORMULA_RE.search(text):
        findings.append({"code": "CHAT-FORMULA", "count": len(_CHAT_FORMULA_RE.findall(text)), "prefer": "explain the relation in plain words without inline LaTeX formulas"})
    if len(acronyms := sorted({m.group(1) for m in _CHAT_ACRONYM_RE.finditer(text) if m.group(1) not in _CHAT_COMMON_ACRONYMS})) >= 3:
        findings.append({"code": "CHAT-ACRONYM-LOAD", "count": len(acronyms), "prefer": f"translate private acronyms into plain words ({', '.join(acronyms[:6])})"})
    lines, max_rows, i = text.splitlines(), 0, 0
    while i < len(lines) - 1:
        if lines[i].lstrip().startswith("|") and _CHAT_TABLE_SEP_RE.match(lines[i + 1]):
            j = i + 2
            while j < len(lines) and lines[j].lstrip().startswith("|"):
                j += 1
            max_rows, i = max(max_rows, j - (i + 2)), j
        else:
            i += 1
    if _CHAT_NUMBERED_HEADING_RE.search(text) or len(_CHAT_HEADING_RE.findall(text)) >= 3 or max_rows > 5:
        findings.append({"code": "CHAT-REPORT-WALL", "count": 1, "prefer": "use at most one clean card header and <=5-row tables"})
    bricks = [
        {"line": idx, "chars": len(s), "numbers": len(nums)}
        for idx, ln in enumerate(lines, 1)
        if (s := ln.strip()) and not s.startswith("|") and len(s) >= 140 and len(nums := _CHAT_NUM_TOKEN_RE.findall(s)) >= 8
    ]
    if bricks:
        findings.append({"code": "CHAT-NUMBER-BRICK", "count": len(bricks), "prefer": "present multi-arm metrics in a compact <=5-row table"})
    spam = [
        {"line": idx, "count": len(t)}
        for idx, ln in enumerate(lines, 1)
        if (s := ln.strip()) and not s.startswith("```") and len(t := _CHAT_INLINE_TICK_RE.findall(s)) >= 5
    ]
    if spam:
        findings.append({"code": "CHAT-BACKTICK-SPAM", "count": len(spam), "prefer": "reserve inline backticks for commands/paths"})
    if len(bc := _CHAT_BOLD_COLON_RE.findall(text)) >= 3:
        findings.append({"code": "CHAT-BOLD-OUTLINE", "count": len(bc), "prefer": "avoid multi-item '**Heading**:' outline lists in routine chat"})
    if hype := _CHAT_HYPE_RE.findall(text):
        findings.append({"code": "CHAT-HYPE", "count": len(hype), "prefer": f"replace hype ({', '.join(hype[:4])}) with concrete numbers and baselines"})
    ref_opts = {next(g for g in m.groups() if g).upper() for m in _CHAT_OPTION_REF_RE.finditer(text)}
    def_opts = {next(g for g in m.groups() if g).upper() for m in _CHAT_OPTION_DEF_RE.finditer(text)}
    if ref_opts and (not (ref_opts <= def_opts) or len(def_opts) < 2):
        findings.append({"code": "CHAT-ORPHAN-OPTION", "count": len(ref_opts), "prefer": f"list explicit A/B options before recommending {'/'.join(sorted(ref_opts))}"})
    return {"mode": "chat", "advisory_only": True, "chars": len(text.strip()), "finding_count": len(findings), "findings": findings}


def load_text_with_inputs(path: Path) -> str:
    if path.is_dir():
        return "\n\n".join(p.read_text(encoding="utf-8-sig", errors="replace") for p in sorted(p for p in path.rglob("*.tex") if ".gate_cache" not in p.parts))
    visited: set[Path] = set()
    def _rec(p: Path) -> str:
        rp = p.resolve()
        if rp in visited or not rp.is_file():
            return ""
        visited.add(rp)
        def _repl(m: re.Match[str]) -> str:
            rel = m.group(1).strip()
            for cand in (rp.parent / rel, rp.parent / f"{rel}.tex"):
                if cand.is_file():
                    return "\n" + _rec(cand) + "\n"
            return m.group(0)
        return _TEX_INPUT_RE.sub(_repl, rp.read_text(encoding="utf-8-sig", errors="replace"))
    return _rec(path)


# ── Part 4: Process-Leak & Codename-Leak Scanners ────────────────────────────

def _classify_process_leak(sentence: str, lang: str, discussion: bool) -> dict[str, Any] | None:
    for kind, pat in _PL_DIRECT_CUES[lang].items():
        if matches := list(pat.finditer(sentence)):
            return {"sentence": sentence, "cues": list(dict.fromkeys(m[0] for m in matches)), "kind": kind}
    if not _PL_OBJECTS[lang].search(sentence):
        return None
    fw = list(_PL_FUTURE_WORK[lang].finditer(sentence))
    for kind, pat in _PL_CUES[lang].items():
        matches = list(pat.finditer(sentence))
        if kind == "plan" and not (discussion and fw):
            matches.extend(_PL_FUTURE_PLAN[lang].finditer(sentence))
            matches.extend(fw)
        if matches:
            return {"sentence": sentence, "cues": list(dict.fromkeys(m[0] for m in sorted(matches, key=lambda m: m.start()))), "kind": kind}
    return None


def _scan_process(text: str, raw: str, lang: str | None, structures: Any):
    def _seg(start: int, end: int, disc: bool):
        segment = text[start:end]
        safe, left = _PL_ABBREV.sub(lambda m: m[0].replace(".", "\0"), segment), 0
        for b in [*_PL_BOUNDARY.finditer(safe), None]:
            right = len(segment) if b is None else (b.start() if b["separator"] else b.end())
            chunk = segment[left:right]
            cand = re.sub(r"\s+", " ", chunk).strip()
            for lg in ((lang,) if lang else _PL_OBJECTS):
                if hit := _classify_process_leak(cand, lg, disc):
                    beg = start + left + len(chunk) - len(chunk.lstrip())
                    fin = start + left + len(chunk.rstrip())
                    hit["sentence"] = re.sub(r"\s+", " ", raw[beg:fin]).strip()
                    yield beg, hit
                    break
            if b is not None:
                left = b.end()
    sections, cursor = {}, 0
    for start, end, level, title in structures:
        yield from _seg(cursor, start, any(sections.values()))
        if level is not None:
            sections = {d: ok for d, ok in sections.items() if d < level}
            sections[level] = bool(_PL_DISCUSSION.search(title))
        cursor = end
    yield from _seg(cursor, len(text), any(sections.values()))


def find_process_leaks(text: str, lang: str | None = None) -> list[dict[str, Any]]:
    """Return process-leak sentence findings for plain text or Markdown."""
    structs = ((m.start(), m.end(), len(m["level"]) if m["level"] else None, m["title"]) for m in _PL_MD_STRUCT.finditer(text))
    return [hit for _, hit in _scan_process(text, text, lang.lower() if lang else None, structs)]


def find_latex_process_leaks(source: str, lang: str | None = None) -> list[dict[str, Any]]:
    """Return process-leak findings for LaTeX with original 1-based line numbers."""
    src = re.sub(r"\\textcolor\s*(?:\[[^\]]*\])?\s*\{[^}]*\}", lambda m: re.sub(r"[^\r\n]", " ", m.group(0)), source)
    masked_src, url_spans = tex_parse._mask_url_percents(src)
    comment_lines: list[int] = []
    def _omit(m: re.Match[str]) -> str:
        if m["comment"] is None:
            return m[0]
        if not masked_src[masked_src.rfind("\n", 0, m.start()) + 1 : m.start()].strip():
            comment_lines.append(m.start())
        return re.sub(r"[^\r\n]", " ", m[0])
    raw = tex_parse._SOURCE_TOKEN.sub(_omit, masked_src)
    if url_spans:
        raw = raw.replace("\x00", "%")
    visible = list(raw.replace("~", " "))
    for pos in comment_lines:
        visible[pos] = "\v"
    headings, pos = [], 0
    while (tok := tex_parse._TOKEN.search(raw, pos)) is not None:
        start, pos = tok.span()
        sym, cmd = tok[0], tok[1]
        name, sep = (cmd.rstrip("*") if cmd else ""), False
        if math_m := tex_parse._math(raw, sym, pos):
            _, pos, sep = math_m
        elif name in {"begin", "end"} and (env := tex_parse._ENV.match(raw, pos)):
            pos = tex_parse._skip_options(raw, env.end())
            if name == "begin" and env[1].rstrip("*") in tex_parse._DISPLAY | tex_parse._TABLE | tex_parse._VERBATIM:
                if stop := tex_parse._end_pattern(r"\end{" + env[1] + "}").search(raw, pos):
                    pos = stop.end()
            sep = True
        elif name in tex_parse._HEADINGS or name == "caption":
            pos = tex_parse._skip_options(raw, pos)
            if arg := tex_parse._group(raw, pos, "{"):
                if name in tex_parse._HEADINGS:
                    headings.append((start, arg[1], len(tex_parse._HEADINGS[name].strip()), arg[0]))
                    pos = arg[1]
                else:
                    sep, visible[arg[1] - 1] = True, "\x1e"
        elif name in _PL_INLINE_PROSE or name in {"item", "par", "\\"}:
            pos = tex_parse._skip_options(raw, pos)
            sep = name in {"item", "par", "\\"}
        elif cmd in tex_parse._LITERALS:
            lit = tex_parse._LITERALS[cmd]
            visible[start:pos] = lit + " " * (pos - start - len(lit))
            continue
        elif cmd:
            pos = tex_parse._skip_options(raw, pos)
            if tex_parse._REFERENCE.fullmatch(cmd):
                if arg := tex_parse._group(raw, pos, "{"):
                    pos = arg[1]
            else:
                while arg := tex_parse._group(raw, pos, "{"):
                    pos = tex_parse._skip_options(raw, arg[1])
        if visible[start] != "\x1e":
            visible[start:pos] = re.sub(r"[^\r\n]", " ", raw[start:pos])
        if sep:
            visible[start] = "\x1e"
    return [{**hit, "line": source.count("\n", 0, start) + 1} for start, hit in _scan_process("".join(visible), raw, lang.lower() if lang else None, headings)]


def find_codename_leaks(sources: list[tuple[str, str]] | str) -> list[dict[str, Any]]:
    """Advisory scan for internal-experiment codenames in labels, graphics paths, and uncited table method labels."""
    cleaned = [(rel, tex_parse.strip_tex_comments(raw)) for rel, raw in ([("manuscript.tex", sources)] if isinstance(sources, str) else list(sources))]
    prose_blob = "\n".join(_TAB_ENV_RE.sub(" ", t) for _, t in cleaned)
    hits, seen = [], set()
    for rel, txt in cleaned:
        for m in _LABEL_GFX_RE.finditer(txt):
            val = m.group(2).strip()
            if (cm := _CODENAME_ID_RE.search(val)) and (key := (rel, cm.group(1).lower(), val)) not in seen:
                seen.add(key)
                hits.append({"file": rel, "line": _line_of(txt, m.start()), "kind": "codename_id", "token": val, "cue": cm.group(1)})
        for tm in _TAB_ENV_RE.finditer(txt):
            ln = _line_of(txt, tm.start())
            for row in re.split(r"\\\\", tm.group(0)):
                if "&" not in row or "\\cite" in row:
                    continue
                row_cell0 = row.split("&", 1)[0]
                first = re.sub(
                    r"\\(?:toprule|midrule|bottomrule|hline|textbf|textit|emph|texttt|textsc"
                    r"|multirow\*?(?:\[[^\]]*\])?\{[^}]*\}\{[^}]*\})|\s+",
                    " ", row_cell0,
                )
                for pat, kind in ((_CODENAME_ID_RE, "codename_table"), (_CAMEL_EXP_RE, "codename_camel")):
                    for cm in pat.finditer(first):
                        tok = cm.group(1)
                        if kind == "codename_camel" and (_SIZE_SUFFIX_RE.search(tok) or re.search(rf"(?<![A-Za-z0-9]){re.escape(tok)}(?![A-Za-z0-9])", prose_blob)):
                            continue
                        if (key := (rel, kind, tok.lower())) not in seen:
                            seen.add(key)
                            hits.append({"file": rel, "line": ln, "kind": kind, "token": tok, "cue": tok})
    return hits


# ── Part 5: Optional Cadence Advisor ─────────────────────────────────────────

def is_cadence_installed() -> bool:
    return bool(shutil.which("paper-ai-detector") or importlib.util.find_spec("paper_ai_detector"))


def _first_num(cast: Any, default: Any, *vals: Any) -> Any:
    for v in vals:
        if v is not None and not isinstance(v, bool):
            try:
                return cast(v)
            except (TypeError, ValueError):
                pass
    return default


def summarize_cadence_payload(raw: dict[str, Any], *, top_k: int = 3) -> dict[str, Any]:
    """Extract document score, Top-K paragraphs, sections, switches, rhythm, IG drivers, and prescriptions."""
    doc = raw.get("document_level") if isinstance(raw.get("document_level"), dict) else {}
    loc = raw.get("segment_localization") if isinstance(raw.get("segment_localization"), dict) else {}
    _ff = lambda *xs: _first_num(lambda x: round(float(x), 4), None, *xs)
    _fi = lambda d, *xs: _first_num(int, d, *xs)
    _cp = lambda v, n=120: str(v or "").strip().replace("\n", " ")[:n]
    doc_prob_f = _ff(doc.get("routed_ai_prob"), raw.get("routed_ai_prob"), raw.get("ai_prob"), raw.get("document_ai_prob"))
    splice_alert = bool(doc.get("hybrid_splice_alert", raw.get("hybrid_splice_alert", False)))
    sents_raw = loc.get("sentences") if isinstance(loc.get("sentences"), list) else []
    sent_prev = {
        (str(s.get("section") or ""), pid): txt
        for s in sents_raw
        if isinstance(s, dict)
        and (pid := _fi(-1, s.get("paragraph_idx"), s.get("paragraph_index"))) >= 0
        and (txt := _cp(s.get("text") or s.get("preview")))
    }
    para_keys = ("para_fused_nonhuman_prob", "fused_nonhuman_prob", "nonhuman_prob", "score", "ai_prob", "routed_ai_prob")
    ranked: list[dict[str, Any]] = []
    for idx, item in enumerate(raw.get("paragraphs") or raw.get("paragraph_scores") or loc.get("paragraphs") or [], 1):
        if isinstance(item, dict) and (sf := _ff(*(item.get(k) for k in para_keys))) is not None:
            p_num = _fi(idx, *(item.get(k) for k in ("index", "paragraph_index", "paragraph_order", "paragraph_idx")))
            fb_prev = sent_prev.get((str(item.get("section") or ""), _fi(p_num, item.get("paragraph_idx"))), "")
            ranked.append({"paragraph": p_num, "score": sf, "preview": _cp(item.get("preview") or item.get("text") or fb_prev)})
        elif isinstance(item, (int, float)) and not isinstance(item, bool):
            ranked.append({"paragraph": idx, "score": round(float(item), 4), "preview": ""})
    if not ranked and sents_raw:
        sent_keys = ("para_fused_nonhuman_prob", "v30_peak_prob", "peak_ai_prob", "mean_ai_prob", "nonhuman_prob", "score", "ai_prob")
        buckets: dict[tuple[str, int], tuple[list[float], str]] = {}
        for idx, s in enumerate(sents_raw, 1):
            if isinstance(s, dict) and (sf := _ff(*(s.get(k) for k in sent_keys))) is not None:
                bkey = (str(s.get("section") or ""), _fi(idx, s.get("paragraph_idx"), s.get("paragraph_index")))
                sc, pr = buckets.setdefault(bkey, ([], ""))
                sc.append(sf)
                if not pr:
                    buckets[bkey] = (sc, _cp(s.get("text") or s.get("preview")))
        ranked = [{"paragraph": pid, "score": round(sum(sc) / len(sc), 4), "preview": pr} for (_, pid), (sc, pr) in buckets.items()]
    ranked.sort(key=lambda r: r["score"], reverse=True)
    raw_secs = loc.get("section_scores") or raw.get("section_scores") or []
    sec_scores = [
        {"section": str(it.get("section") or ""), "score": sf, "risk_tier": it.get("risk_tier")}
        for it in raw_secs
        if isinstance(it, dict) and (sf := _ff(it.get("routed_ai_prob"), it.get("v30_section_prob"), it.get("score"))) is not None
    ]
    sp_raw = raw.get("switch_points") if raw.get("switch_points") is not None else loc.get("switch_points")
    mp = (sp_raw.get("multi_peak_nms") or sp_raw.get("peaks") or []) if isinstance(sp_raw, dict) else sp_raw
    switches = list(mp[:6]) if isinstance(mp, list) else []
    rhy_raw = next((d for d in (doc.get("rhythm_profile"), raw.get("rhythm_profile"), loc.get("paragraph_metrics"), raw.get("paragraph_metrics")) if isinstance(d, dict)), {})
    rhythm = {
        "monotone_run3_rate": _ff(rhy_raw.get("monotone_run3_rate")),
        "hollow_ending_rate": _ff(rhy_raw.get("hollow_ending_rate")),
        "paragraph_dag_sink_grounding": _ff(rhy_raw.get("paragraph_dag_sink_grounding"), rhy_raw.get("dag_sink_grounding")),
    }
    drivers = [
        {"sentence": _fi(i, r.get("sentence_idx"), r.get("sentence")), "paragraph": _fi(0, r.get("paragraph_idx"), r.get("paragraph")),
         "channel": str(r.get("dominant_channel") or r.get("channel") or ""), "magnitude": (mag := _ff(r.get("magnitude"), r.get("attribution"), r.get("score"))),
         "attribution": mag, "advice": _cp(r.get("explanation") or r.get("advice"), 160)}
        for i, r in enumerate((loc.get("integrated_gradients_top5") or raw.get("integrated_gradients_top5") or [])[:5], 1)
        if isinstance(r, dict) and (r.get("dominant_channel") or r.get("channel"))
    ]
    rx: list[str] = []
    for d in drivers[:4]:
        lvl = "L1" if d["channel"] in _L1_CHANNELS else ("L3" if d["channel"] in _L3_CHANNELS else "L2")
        coord = f"P{d['paragraph']}/S{d['sentence']}" if d["paragraph"] > 0 else f"S{d['sentence']}"
        rx.append(f"[{lvl} {coord} · {d['channel']}] {d['advice'] or _LVL_FALLBACK_FIX[lvl]}")
    if (mr := rhythm.get("monotone_run3_rate")) is not None and mr >= 0.35:
        rx.append(f"[L2 · monotone_run3={mr}] Break 3+ medium-sentence runs with a crisp <=16w claim anchor.")
    if (he := rhythm.get("hollow_ending_rate")) is not None and he > 0:
        rx.append(f"[L3 · hollow_ending={he}] Close paragraphs on a concrete measured entity, mechanism, or boundary.")
    if (sg := rhythm.get("paragraph_dag_sink_grounding")) is not None and sg < 0.50:
        rx.append(f"[L3 · sink_grounding={sg}] Ground paragraph endings in entities or metrics introduced earlier.")
    if switches or splice_alert:
        sw_s = ", ".join(str(x.get("sentence_idx", x) if isinstance(x, dict) else x) for x in switches[:4]) or "detected"
        rx.append(f"[L3 · splice_seam] Smooth abrupt cadence transition near {sw_s} while preserving exact claims.")
    return {
        "ok": True, "advisory_only": True, "installed": True, "document_ai_prob": doc_prob_f, "hybrid_splice_alert": splice_alert,
        "top_paragraphs": ranked[: max(1, int(top_k))], "section_scores": sec_scores, "switch_points": switches,
        "rhythm_profile": rhythm, "top_channel_drivers": drivers, "rewrite_prescriptions": list(dict.fromkeys(rx))[:6], "advisory_note": ADVISORY_BOUNDARY,
    }


def run_cadence_audit(target: Path, *, window_mode: str = "paragraph_adaptive", lexical_addon: bool = False, top_k: int = 3, runner=subprocess.run) -> dict[str, Any]:
    """Run optional HoloCadence-1D CPU scan on an English .pdf/.tex/.md manuscript and return advisory summary."""
    t = Path(target).expanduser().resolve()
    if not t.is_file():
        return {"ok": False, "advisory_only": True, "error": f"manuscript file not found: {t}"}
    if not is_cadence_installed() and runner is subprocess.run:
        return {
            "ok": True, "advisory_only": True, "installed": False, "target": str(t),
            "install_hint": INSTALL_HINT,
            "advisory_note": "Optional companion `paper-ai-detector` is not installed; skipping cadence scan.",
        }
    with tempfile.TemporaryDirectory(prefix="rds_cadence_") as tmp:
        out_json = Path(tmp) / "cadence.json"
        cmd = [
            sys.executable, "-B", "-m", "paper_ai_detector", "scan", str(t),
            "--window-mode", window_mode, "--json-out", str(out_json),
        ] + (["--lexical-addon"] if lexical_addon else [])
        win_kw = {"creationflags": kfs.WIN_NO_WINDOW} if os.name == "nt" else {}
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", CUDA_VISIBLE_DEVICES="")
        proc = runner(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, check=False, env=env, **win_kw)
        if proc.returncode != 0 or not out_json.is_file():
            err_tail = (proc.stderr or proc.stdout or "").strip()[:300]
            crlf_hint = (
                " (Windows CRLF checkout detected: normalize paper-ai-detector artifacts/ line endings to LF)"
                if "checksum mismatch" in err_tail.lower() else ""
            )
            return {
                "ok": True, "advisory_only": True, "installed": True, "target": str(t),
                "warning": f"cadence scan exited {proc.returncode}: {err_tail}{crlf_hint}",
                "advisory_note": ADVISORY_BOUNDARY,
            }
        try:
            raw = json.loads(out_json.read_text(encoding="utf-8-sig"))
        except ValueError as exc:
            return {"ok": True, "advisory_only": True, "installed": True, "target": str(t), "warning": f"invalid JSON: {exc}"}
        summary = summarize_cadence_payload(raw if isinstance(raw, dict) else {}, top_k=top_k)
        summary["target"], summary["window_mode"] = str(t), window_mode
        return summary


def main(argv: list[str] | None = None) -> int:
    """Standalone CLI entry point for `plain_check` (`prose | chat | archive`)."""
    import argparse
    ap = argparse.ArgumentParser(prog="plain_check", description="Four-view plain-language, prose honesty & ACL ARR checker.")
    ap.add_argument("file", nargs="?", type=Path, default=None)
    ap.add_argument("--mode", choices=("prose", "chat", "archive"), default="prose")
    ap.add_argument("--venue", choices=("auto", "acl", "icml", "neurips", "cvpr", "jmlr", "general"), default="auto")
    ap.add_argument("--allow-tex", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if args.file is not None and not args.file.exists():
        print(f"plain_check: input path not found: {args.file}", file=sys.stderr)
        return 2
    if args.file is not None and not args.allow_tex and (
        (args.file.is_file() and args.file.suffix.lower() == ".tex")
        or (args.file.is_dir() and any(args.file.glob("*.tex")) and not any(args.file.glob("*.md")))
    ):
        skip = {
            "mode": args.mode, "skipped_tex_use_paper_gate": True, "finding_count": 0,
            "findings": [], "audit_risk": "low", "audit_counts": {"blocker": 0, "warn": 0, "info": 0},
        }
        print(json.dumps(skip, ensure_ascii=False, indent=2) if args.json else f"PLAIN_CHECK [{args.mode}] skipped .tex target (use `rds verify`, or `--allow-tex`)")
        return 0
    if args.mode == "archive":
        ap_mod = __import__("rds.doc.audit_prose", fromlist=["audit_archive_path", "audit_archive_markdown", "format_archive_report"])
        res = ap_mod.audit_archive_path(args.file) if args.file is not None else ap_mod.audit_archive_markdown(sys.stdin.read(), name="<stdin>")
        print(json.dumps(res, ensure_ascii=False, indent=2) if args.json else ap_mod.format_archive_report(res))
        return 0 if res["ok"] else 1
    raw = load_text_with_inputs(args.file) if args.file is not None else sys.stdin.read()
    res = check_chat(raw) if args.mode == "chat" else check_prose(raw, venue=args.venue)
    print(json.dumps(res, ensure_ascii=False, indent=2) if args.json else f"PLAIN_CHECK [{res['mode']}] findings={res['finding_count']}")
    return 0



