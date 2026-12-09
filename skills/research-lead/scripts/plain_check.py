"""Zero-token plain-language & machine-draft habit checker adapted from mizorewww/ml-paper-audit (MIT License).

Usage:
    python skills/research-lead/scripts/plain_check.py --mode prose path/to/draft.tex [--json]
    python skills/research-lead/scripts/plain_check.py --mode chat path/to/reply.md [--json]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

# 27 machine-draft habits + foreign connectives from mizorewww/ml-paper-audit (`check_paper.py`, MIT License).
HABITS: tuple[tuple[str, str, int, str], ...] = (
    ("H01-so-clause", r",\s+so\s+(?!that\b|as\b|far\b|on\b|forth\b|much\b|many\b|called\b|-called)[A-Za-z\\$]", 0,
     "split; 'Therefore,' / 'As a result,' / fronted 'Since ...,' / ', thereby V-ing'"),
    ("H02-every", r"\bevery\b", re.I, "'each' / 'for each'"),
    ("H03-motion-verb", r"\b(?:shrinks?|shrinking|grows|beats?|caps|stays|lies within|falls (?:from|to)|lowers|raises)\b", 0,
     "reduces / decreases / increases / remains / outperforms / is within"),
    ("H04-against-compare", r"\bAgainst\b|\bagainst\b(?!\s+(?:\S+\s+)?(?:noise|perturbations?|corruptions?|outliers?|threats?|shifts?))", 0,
     "compared to / compared with / 'with X as ground truth'"),
    ("H05-coined-label", r"\b(?:headline|seed[- ]means?|sweep(?:s|ing)?|by construction|catalogue|arms?|surrogate|analogue|noise floor|stress[- ]tests?)\b", re.I,
     "main result / average over seeds / baselines / plain description"),
    ("H06-draft-label", r"\b(?:ideali[sz](?:ed|ation|e)|regimes?|resolv(?:e|es|ed|able)|additiv(?:e|ity))\b", re.I,
     "simplified / setting / detect, distinguish"),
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

_SENSE_CLASHES: tuple[tuple[str, str, str], ...] = (
    ("CLASH-X-AWARE", r"\b[a-z]{3,}-aware\b", "state what the step does instead of 'X-aware'"),
    ("CLASH-X-LOCKED", r"\b[a-z]{3,}-(?:locked|locking|agnostic|neutral)\b", "use a plain phrase ('fixed X', 'that ignores X')"),
    ("CLASH-SEED-NOISE", r"\bseed\s+noise\b", "use 'run-to-run variation' or 'data-order noise'"),
)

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
    r"(?:(?:^|[\n；;])\s*(?:[-*•]\s*|\d+\.\s*)?(?:\*\*)?(?:(?:方案|选项|路线|Option|Plan)\s*)?([A-D])(?:\s*[\(（][^\)）\n]{1,24}[\)）])?(?:\*\*)?\s*[:：\)）\.]"
    r"|(?<!选)(?<!推荐)(?<!建议)(?:方案|选项|路线|Option|Plan)\s*([A-D])\s*[:：])",
    re.M,
)


def _strip_tex_comments(text: str) -> str:
    return "\n".join(re.sub(r"(?<!\\)%.*$", "", ln) for ln in text.splitlines())


def check_prose(text: str) -> dict[str, Any]:
    """Run ml-paper-audit's 27 machine-draft habit checks + compound/sense-clash scan (advisory)."""
    clean = _strip_tex_comments(text)
    findings: list[dict[str, Any]] = []
    for hid, pat, flags, alt in HABITS:
        hits = []
        for m in re.finditer(pat, clean, flags=flags):
            lineno = clean.count("\n", 0, m.start()) + 1
            snippet = clean[max(0, m.start() - 24) : m.end() + 24].replace("\n", " ").strip()
            hits.append({"line": lineno, "snippet": snippet})
        if hits:
            findings.append({"code": hid, "count": len(hits), "prefer": alt, "samples": hits[:5]})

    for cid, pat, alt in _SENSE_CLASHES:
        hits = [
            {"line": clean.count("\n", 0, m.start()) + 1, "match": m.group(0)}
            for m in re.finditer(pat, clean, flags=re.I)
        ]
        if hits:
            findings.append({"code": cid, "count": len(hits), "prefer": alt, "samples": hits[:5]})

    words = re.findall(r"[A-Za-z][A-Za-z'-]*", clean)
    n_words = max(1, len(words))
    compounds = [w for w in words if "-" in w and not w.startswith("-") and not w.endswith("-")]
    compound_rate = round(1000.0 * len(compounds) / n_words, 1)
    if n_words >= 80 and compound_rate > 41.0:
        findings.append({
            "code": "COIN-HYPHEN-RATE",
            "count": len(compounds),
            "prefer": f"hyphenated compound rate {compound_rate}/1k > 41/1k; rewrite one-off compounds as plain phrases",
            "samples": [{"match": w} for w in compounds[:6]],
        })

    every_n = len(re.findall(r"\bevery\b", clean, re.I))
    each_n = len(re.findall(r"\beach\b", clean, re.I))
    return {
        "mode": "prose",
        "words": len(words),
        "compound_rate_per_1k": compound_rate,
        "every_per_1k": round(1000.0 * every_n / n_words, 2),
        "each_per_1k": round(1000.0 * each_n / n_words, 2),
        "finding_count": sum(f["count"] for f in findings),
        "findings": findings,
    }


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
    """Check a supervisor chat summary against ml-paper-audit's plain-language (大白话) constraints."""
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
    ap = argparse.ArgumentParser(description="Plain-language and 27 machine-draft habit checker (0 LLM tokens).")
    ap.add_argument("file", nargs="?", type=Path, default=None, help="File to inspect (reads stdin if omitted).")
    ap.add_argument("--mode", choices=("prose", "chat"), default="prose")
    ap.add_argument("--max-chars", type=int, default=450, help="Soft length budget for --mode chat.")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    raw = args.file.read_text(encoding="utf-8-sig", errors="replace") if args.file else sys.stdin.read()
    res = check_chat(raw, max_chars=args.max_chars) if args.mode == "chat" else check_prose(raw)
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    print(f"PLAIN_CHECK [{res['mode']}] findings={res['finding_count']}")
    for f in res["findings"]:
        print(f"  - [{f['code']}] ({f['count']}) -> {f['prefer']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
