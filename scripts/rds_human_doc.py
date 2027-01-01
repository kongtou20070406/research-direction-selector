"""Universal Route-B Clean-Room Human Document Pipeline & Sequential Readability Gate (`rds doc`).

Ensures every persisted document produced for humans (`.md` READMEs, Obsidian/theory notes, decision
memos, handoffs, PR summaries, and `.tex` sections) has zero AI smell and strict front-to-back
sequential readability (`Prereq(unit_k) <= Known_{k-1}`), while keeping machine state in `.rds/*.json`:
  1. `TopologicalFactSheet`: sanitized Canonical IR stripping host paths, secrets, chat residue, and
     unglossed run slugs, mechanically checked for topological prerequisite order before drafting.
  2. `audit_human_document`: 0-token cross-format sequential prefix DAG (`rds_causal_prefix`) +
     bilingual AI-smell & voice detector + archive readability + optional physical-prefix Cloze.
  3. `run_cleanroom_write` / `run_cleanroom_rewrite`: isolated `--pure --strict-context` writer seeing
     ONLY the sanitized Fact-Sheet & genre funnel (0 bytes of internal `NOTEBOOK.md` or review fights),
     paired with Semantic-Sentinel Fact-Parity locks and Upstream-First regeneration from earliest break.
"""

from __future__ import annotations

import collections
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

_SCRIPTS_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _SCRIPTS_DIR.parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import rds_archive_readability as _rar  # noqa: E402
import rds_causal_prefix as _rcp  # noqa: E402
import rds_fs_util  # noqa: E402
import rds_paper_ir_pack as _rpip  # noqa: E402
import rds_workspace  # noqa: E402

VALID_GENRES = ("auto", "readme", "decision_memo", "theory_note", "essay", "handoff", "paper_section", "general")
FRONTIER_DEFAULT_GENRES = frozenset({"theory_note", "essay", "paper_section"})
_SKIP_SCAN_DIRS = frozenset({
    ".git", ".rds", ".gate_cache", ".venv", "venv", "node_modules", "__pycache__",
    ".pytest_cache", ".hypothesis", "dist", "build", "90-自动生成", "auto_generated",
    "auto-generated", "scratch", "runs", "commands", "skills", "prompts",
})
_INTERNAL_STATE_DOCS = frozenset({"status.md", "notebook.md"})
_INTERNAL_VERIFY_SKIP_NAMES = frozenset({
    "status.md", "notebook.md", "beliefs.md", "goal.md", "table_plan.md", "blueprint.md",
    "review_stanford.md", "next.md", "agents.md", "charter.md", "skill.md", "vendored.md",
    "notice.md", "changelog.md",
})

GENRE_FUNNELS: dict[str, dict[str, Any]] = {
    "readme": {
        "label": "Consumer Cognitive Funnel (noffle Art of README)",
        "sequence": [
            "1. Name & 1-sentence concrete purpose (let an outsider evaluate fit or bail out in 30s)",
            "2. Copy-pasteable runnable Usage example showing the real interaction shape",
            "3. Minimal Install / Setup prerequisites",
            "4. Compact reference table or links to deep docs + explicit caveats & license",
        ],
        "anti_patterns": "Never dump maintainer CI secrets, release runbooks, or internal file trees ahead of runnable Usage.",
    },
    "decision_memo": {
        "label": "3-Line Verdict-First Decision Memo",
        "sequence": [
            "1. Opening 3-line plain verdict: what changed, measured result vs baseline (with ↑/↓), and next decision",
            "2. Concrete mechanism / concrete failure or counterexample that motivated the test",
            "3. Compact <=5-row comparison table (human-readable labels, zero unglossed script slugs)",
            "4. Explicit validity boundary or rollback/falsification condition",
        ],
        "anti_patterns": "Never open with chronological timestamp logs, CLI flag walls, or raw JSON/traceback dumps.",
    },
    "theory_note": {
        "label": "Dual-Read Theory Note (Intuition -> Toy Example -> Atomic Claims -> Anchors)",
        "sequence": [
            "1. Concrete phenomenon or paradox + 1 hand-calculable toy example in plain words (zero undefined symbols)",
            "2. Minimal canonical object & standing assumptions defined once before any theorem",
            "3. Short 3-8 line single-claim propositions/theorems with 1-2 sentence proof idea before formal algebra",
            "4. Counterexample / scope boundary + bottom verification script/Lean anchors",
        ],
        "anti_patterns": "Never drop a 30-line multi-part theorem before intuition, coin metaphorical nouns, or use unregistered calligraphic class codes.",
    },
    "essay": {
        "label": "Concrete-First Analytical Essay / Research Note",
        "sequence": [
            "1. Start from something that actually happened, failed, or can be tested (never broad era clichés)",
            "2. Trace the concrete cause/action/trade-off using ordinary action verbs (`做/试/查/改/卡住/换个问题`)",
            "3. Develop at most one structural analogy with explicit part-to-part correspondence",
            "4. Close on a direct verdict, remaining uncertainty, or concrete next check (zero generic optimism)",
        ],
        "anti_patterns": "Ban `不是A，也不是B，而是C` padding, `我逐渐意识到` filler, `构建闭环/经验沉淀` packaging, and `未来可期` endings.",
    },
    "handoff": {
        "label": "Cold-Start Research Handoff Document",
        "sequence": [
            "1. Cold-start problem statement & current verified headline conclusion in 3 plain sentences",
            "2. Confirmed mechanisms/claims with exact baseline metrics and validity conditions",
            "3. Falsified dead ends & exact un-prune triggers so the receiver never repeats failed routes",
            "4. Canonical repo-relative entrypoints and next falsifiable step (zero host-specific paths)",
        ],
        "anti_patterns": "Never open with raw SHA-256 hashes or leak host paths and unglossed run IDs.",
    },
    "paper_section": {
        "label": "Zero-Lookahead Academic Section (4-Beat / Insight Loop)",
        "sequence": [
            "1. Anchor on already-introduced prefix concepts or zero-background domain problem",
            "2. State concrete failure/bottleneck of prior approaches before introducing new notation",
            "3. Introduce minimal mechanism/definition at first use -> crisp single-claim result -> boundary",
        ],
        "anti_patterns": "Never presuppose symbols defined in later sections or stack defensive reviewer-rebuttal parentheses.",
    },
    "general": {
        "label": "Top-to-Bottom Sequential Human Document",
        "sequence": [
            "1. Concrete problem or main takeaway upfront in plain language",
            "2. Introduce every non-trivial concept, acronym, or symbol before first reliance",
            "3. Concrete evidence / comparison -> honest boundary or next action",
        ],
        "anti_patterns": "Ban chat residue, abstract bureaucratic packaging, forward jumps, and defensive bracket bombs.",
    },
}

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_FENCED_BLOCK_RE = re.compile(r"(?ms)^[ \t]*(`{3,}|~{3,})[^\n]*\n.*?^[ \t]*\1[ \t]*$")
_OUTER_FENCE_OPEN_RE = re.compile(r"^\s*(`{3,}|~{3,})[ \t]*(?:markdown|md|latex|tex|text|plain)?[ \t]*\n", re.I)
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_DISPLAY_MATH_RE = re.compile(r"(?<!\\)\$\$[\s\S]*?(?<!\\)\$\$|(?<!\\)\\\[[\s\S]*?(?<!\\)\\\]")
_INLINE_MATH_RE = re.compile(r"(?<!\\)\$(?!\$|\d+\b\s+(?:to|and|or|-)\s+\$)(?:\\.|[^$\\\n])+(?<!\\)\$")
_MD_LINK_FULL_RE = re.compile(r"!?\[[^\]]*\]\(([^)\s]+)(?:\s+[\"'][^\"']*[\"'])?\)")
_WIKILINK_RE = re.compile(r"!?\[\[([^\]|\n]+)(?:\|[^\]]*)?\]\]")
_TEX_URL_RE = re.compile(r"\\(?:href|url)\{([^{}\s]+)\}")
_BARE_HTTP_RE = re.compile(r"https?://[^\s)>\]\"'`]+")
_MD_LINK_URL_RE = re.compile(r"(\]\()([^)\n]+)(\))")
_HTML_COMMENT_RE = re.compile(r"<!--[\s\S]*?-->")
_ANTI_EXAMPLE_LINE_RE = re.compile(
    r"^\s*(?:>\s*[“\"'`]|[-*•]?\s*(?:\*\*)?(?:Avoid|Bad|Wrong|Anti[- ]?pattern|Do\s+not\s+write|坏写法|反例|禁用?|忌|错误示范)\b"
    r"|\|\s*\*?(?:Avoid|Bad|刚才自造的词|抽象包装|模板反转|问句造势)\b)",
    re.I,
)
_CHAT_RESIDUE_RE = re.compile(
    r"(?:你刚才问|正如你刚才|上一轮对话|当前对话中|希望这(?:对你|能)(?:有帮助|帮到你)|如果你(?:需要|愿意)我(?:继续|补充)|"
    r"这个词可以直白理解为|turn\d+(?:search|image|news|file)\d+|oai_citation|contentReference|attributableIndex|:::writing|"
    r"\b(?:as\s+an\s+ai\s+language\s+model|hope\s+this\s+helps!|feel\s+free\s+to\s+ask\s+if\s+you\s+would\s+like|certainly!\s+here\s+is)\b)",
    re.I,
)
_THROAT_CLEARING_RE = re.compile(
    r"(?:(?:^|\n)\s*(?:在当今|随着)[^。！？\n]{1,28}(?:飞速发展|日新月异|蓬勃发展|浪潮下|大背景下)[^。！？\n]{0,20}[，,]|"
    r"(?:^|\n)\s*(?:下面我们将|接下来让我们|在本文中，我们将全面)(?:详细|系统|深入)?(?:探讨|阐述|剖析|介绍)|"
    r"(?:^|\n)\s*In\s+recent\s+years,\s+[^.\n]{3,65}\bhas\s+(?:witnessed|experienced)\s+(?:remarkable|explosive|unprecedented|rapid)\b|"
    r"(?:^|\n)\s*In\s+this\s+(?:document|note|article),\s+we\s+will\s+(?:comprehensively\s+)?(?:delve\s+into|explore\s+the\s+intricate)\b)",
    re.I,
)
_BUREAUCRATIC_ZH_RE = re.compile(
    r"(?:构建了?(?:完整|高效|一套)?反馈闭环|实现了?经验(?:的)?沉淀|能力(?:结构)?的?结构性跃迁|全方位(?:深度)?赋能|"
    r"打通(?:了)?全链路|标志着重要转折|彰显了?深远意义|形成了?可持续的迭代闭环)"
)
_BUREAUCRATIC_EN_RE = re.compile(
    r"\b(?:delve[sd]?\s+into\s+the\s+(?:intricate\s+)?tapestry|pivotal\s+paradigm\s+shift|"
    r"seamlessly\s+leverages?\s+a\s+(?:holistic|synergistic|multifaceted)|testament\s+to\s+the\s+transformative\s+power)\b",
    re.I,
)
_TECH_CONTROL_EXEMPT_RE = re.compile(r"控制系统|反馈控制|状态反馈|通信链路|数据链路|时钟同步|control\s+loop|feedback\s+controller", re.I)
_STAGED_CONTRAST_RE = re.compile(
    r"(?:不是[^。；！？\n]{1,48}(?:也不是|更不是|并非)[^。；！？\n]{1,64}(?:而是|而在于|关键在于)|"
    r"不要[^。；！？\n]{1,48}(?:也不要|更不要)[^。；！？\n]{1,64}(?:而要|而应该)|"
    r"(?:我越来越感觉到|我逐渐意识到)[，,]\s*(?:真正|核心在于))"
)
_QCHAIN_3_RE = re.compile(r"(?:[^。！？\n]{2,26}？[ \t]*){3,}")
_DIAGNOSTIC_FOLLOWUP_RE = re.compile(r"计算|核对|实测|验证|实验|测试|反例|比较|test|measure|verify|check|compute|experiment", re.I)
_HOLLOW_ENDING_RE = re.compile(
    r"(?:未来可期|开启(?:了)?崭?新的篇章|迈出了坚实(?:而重要)?的一步|值得我们共同期待|"
    r"\bpaving\s+the\s+way\s+for\s+(?:exciting\s+)?future\s+(?:avenues|endeavors|breakthroughs)\b)",
    re.I,
)
_LONG_PAREN_RE = re.compile(r"\(([^()\n]{80,})\)|（([^（）\n]{60,})）")
_NESTED_PROSE_PAREN_RE = re.compile(r"\([^()\n]{10,}\([^()\n]{18,}\)[^()\n]{10,}\)|（[^（）\n]{6,}（[^（）\n]{14,}）[^（）\n]{6,}）")
_README_USAGE_CUE_RE = re.compile(
    r"(?:^\s*#{1,3}\s+.*\b(?:quickstart|quick\s+start|usage|getting\s+started|install(?:ation)?|example|overview)\b|"
    r"^\s*#{1,3}\s+.*(?:快速开始|用法|安装|上手|示例|简介)|^\s*```)",
    re.I | re.M,
)
_README_MAINTAINER_FIRST_RE = re.compile(
    r"^\s*#{1,3}\s+.*\b(?:release\s+runbook|ci\s+secrets?|publishing\s+checklist|maintainer\s+only)\b",
    re.I | re.M,
)
_CODENAME_SLUG_RE = re.compile(
    r"\b(?:exp\d*|run\d*|job\d*|abl(?:ation)?\d*|arm\d*|sweep\d*|trial\d*|ckpt\d*|variant\d*|cand\d*)"
    r"_[A-Za-z0-9]+(?:_[A-Za-z0-9]+)+\b",
    re.I,
)
_HEADING_NUM_STRIP_RE = re.compile(
    r"(?m)^\s*#{1,6}\s+\d+(?:\.\d+)*\b|^\s*\d+[.)]\s+|\b(?:Section|Sec\.|Table|Tab\.|Figure|Fig\.|Theorem|Lemma|Step|Phase)\s*\d+(?:\.\d+)*\b"
    r"|第\s*\d+\s*(?:节|章|步|表|图|条)",
    re.I,
)
_NUM_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_./\\-])[-+]?(?:\d+\.\d+(?:[eE][-+]?\d+)?%?|\d+[eE][-+]?\d+|\d+\s*(?:%|pp|ms|GB|MB|x|×)|\b(?:n|k|N|T|S)\s*=\s*\d+)(?![A-Za-z0-9_.])"
)
_UNCERTAINTY_RE = re.compile(
    r"(?:尚不明确|未必|可能|或许|推测|待证|不一定|\b(?:may|might|plausibly|unclear|unproven|conjecture|tentative)\b)", re.I
)
_NEGATION_RE = re.compile(
    r"(?:不(?:能|会|再|足|支持|成立|收敛|显著|改善|提高)|未(?:能|见|过|证实)|无法|零增益|无显著|"
    r"\b(?:not|no|never|neither|cannot|without|fails?\s+to|does\s+not|did\s+not)\b)",
    re.I,
)
_CITE_KEY_RE = re.compile(r"\\cite[a-zA-Z*]*\{([^}]+)\}")
_PLACEHOLDER_TOKEN_RE = re.compile(r"<(?:HOST_PATH|PROJECT_ROOT|USER_HOME|REDACTED_SECRET)(?:_\d+)?>")


def assert_no_symlink_or_reparse(path: Path, *, check_leaf: bool = True) -> None:
    """Reject symlinks and Windows reparse points on ancestors (and leaf if `check_leaf`) before `.resolve()`."""
    raw = Path(path).expanduser()
    abs_p = Path(os.path.abspath(str(raw)))
    chain = [abs_p, *abs_p.parents] if check_leaf else list(abs_p.parents)
    for cur in chain:
        if not os.path.lexists(str(cur)):
            continue
        try:
            st = os.lstat(cur)
        except OSError:
            continue
        if cur.is_symlink() or rds_fs_util.stat_is_reparse_or_link(st, str(cur)):
            raise ValueError(f"SYMLINK_OR_REPARSE_REFUSED: refusing symlink/junction path `{cur}`")


def unwrap_outer_markdown_fence(text: str) -> str:
    """Strip a whole-document LLM Markdown/LaTeX wrapper fence while leaving internal code blocks intact."""
    s = (text or "").strip()
    m = _OUTER_FENCE_OPEN_RE.match(s)
    if not m:
        return text or ""
    fence = m.group(1)
    fchar, flen = fence[0], len(fence)
    rest = s[m.end() :]
    lines = rest.splitlines()
    if not lines:
        return text or ""
    last = lines[-1].strip()
    if not (len(last) >= flen and set(last) == {fchar}):
        return text or ""
    inner_lines = lines[:-1]
    for ln in inner_lines:
        st = ln.strip()
        if len(st) >= flen and set(st) == {fchar}:
            return text or ""
    return "\n".join(inner_lines).strip() + "\n"


def infer_genre(text: str = "", *, name: str = "doc.md", explicit: str = "auto") -> str:
    g = (explicit or "auto").strip().lower()
    if g in VALID_GENRES and g != "auto":
        return g
    low_name = Path(name).name.lower()
    if low_name.startswith("readme"):
        return "readme"
    if low_name.endswith(".tex") or "\\documentclass" in text or "\\section{" in text:
        return "paper_section"
    if "decisions" in low_name or "verdict" in low_name:
        return "decision_memo"
    if "handoff" in low_name or "semantic_ir_pack" in low_name or "start_here" in low_name:
        return "handoff"
    if re.search(r"^\s*(?:type|kind|audience)\s*:\s*(?:theory|dual|theorem|proof)\b", text, re.I | re.M):
        return "theory_note"
    if sum(1 for _ in _CJK_RE.finditer(text)) >= 350 and "$$" not in text:
        return "essay"
    return "general"


def _blank_keep_newlines(m: re.Match[str]) -> str:
    return "\n" * m.group(0).count("\n") or " "


def _mask_protected_spans(text: str) -> str:
    """Mask code blocks, inline code, math, link URLs, and anti-pattern quote lines preserving line numbers."""
    s = _HTML_COMMENT_RE.sub(_blank_keep_newlines, text or "")
    s = _FENCED_BLOCK_RE.sub(_blank_keep_newlines, s)
    s = _DISPLAY_MATH_RE.sub(_blank_keep_newlines, s)
    s = _rcp._mask_currency_dollars(s)
    s = _INLINE_MATH_RE.sub(_blank_keep_newlines, s)
    s = _INLINE_CODE_RE.sub(_blank_keep_newlines, s)
    s = _MD_LINK_URL_RE.sub(r"\1\3", s)
    return "\n".join("" if _ANTI_EXAMPLE_LINE_RE.match(ln) else ln for ln in s.splitlines())


def _line_of(text: str, pos: int) -> int:
    return text.count("\n", 0, max(0, pos)) + 1


def _split_prose_units(masked: str) -> list[tuple[int, str, bool]]:
    units: list[tuple[int, str, bool]] = []
    cur_ln, cur_is_struct, buf = 0, False, []
    list_or_head_re = re.compile(r"^\s*(?:#{1,6}\s+|[-*+•]\s+|\d+[.)]\s+|\|)")
    for lineno, raw_ln in enumerate(masked.splitlines(), 1):
        st = raw_ln.strip()
        if not st:
            if buf:
                units.append((cur_ln, " ".join(buf), cur_is_struct))
                cur_ln, cur_is_struct, buf = 0, False, []
        elif list_or_head_re.match(raw_ln):
            if buf:
                units.append((cur_ln, " ".join(buf), cur_is_struct))
            cur_ln, cur_is_struct, buf = lineno, True, [st]
        else:
            if not buf:
                cur_ln, cur_is_struct = lineno, False
            buf.append(st)
    if buf:
        units.append((cur_ln, " ".join(buf), cur_is_struct))
    return units


def scan_human_ai_smell(text: str, *, genre: str = "auto", name: str = "doc.md") -> dict[str, Any]:
    """Zero-token bilingual AI-smell, chat-leak, compression-bomb & funnel check (0% FP on classics)."""
    unwrapped = unwrap_outer_markdown_fence(text or "")
    eff_genre = infer_genre(unwrapped, name=name, explicit=genre)
    masked = _mask_protected_spans(unwrapped)
    findings: list[dict[str, Any]] = []

    def _add(code: str, line: int, snippet: str, prescription: str, severity: str = "error") -> None:
        findings.append({
            "code": code, "severity": severity, "line": line,
            "snippet": " ".join(snippet.split())[:110], "prescription": prescription,
        })

    for m in _CHAT_RESIDUE_RE.finditer(masked):
        _add("DOC_CHAT_OR_TOOL_RESIDUE", _line_of(masked, m.start()), m.group(0),
             "Strip interactive chat/tool correspondence so the document reads self-contained to a future cold reader.")
    head_window = "\n".join(masked.splitlines()[:25])
    if m := _THROAT_CLEARING_RE.search(head_window):
        _add("DOC_EMPTY_THROAT_CLEARING", _line_of(head_window, m.start()), m.group(0),
             "Open directly with the concrete problem, failure case, or main verdict instead of era clichés or meta-announcements.")
    for pat in (_BUREAUCRATIC_ZH_RE, _BUREAUCRATIC_EN_RE):
        for m in pat.finditer(masked):
            if not _TECH_CONTROL_EXEMPT_RE.search(masked[max(0, m.start() - 24) : min(len(masked), m.end() + 24)]):
                _add("DOC_BUREAUCRATIC_PACKAGING", _line_of(masked, m.start()), m.group(0),
                     "Replace abstract project/slop packaging with who did what concrete operation on which object and what changed.")
    for m in _STAGED_CONTRAST_RE.finditer(masked):
        _add("DOC_FORMULAIC_CONTRAST_OR_QCHAIN", _line_of(masked, m.start()), m.group(0),
             "State the positive claim or concrete distinction directly instead of staged `不是A，也不是B，而是C` or perception padding.")
    for m in _QCHAIN_3_RE.finditer(masked):
        after_q = masked[m.end() : min(len(masked), m.end() + 140)]
        if not _DIAGNOSTIC_FOLLOWUP_RE.search(after_q):
            _add("DOC_FORMULAIC_CONTRAST_OR_QCHAIN", _line_of(masked, m.start()), m.group(0),
                 "Collapse 3+ unanswered rhetorical questions into a diagnostic statement tied to a concrete test or calculation.")

    prose_units = _split_prose_units(masked)
    if prose_units and (m := _HOLLOW_ENDING_RE.search(prose_units[-1][1])):
        _add("DOC_HOLLOW_OPTIMISTIC_ENDING", prose_units[-1][0], m.group(0),
             "Delete empty optimistic slogans; close on a verified result, scope boundary, or concrete next verification step.")
    for ln, unit_txt, is_struct in prose_units:
        if not is_struct and (len(_LONG_PAREN_RE.findall(unit_txt)) >= 3 or _NESTED_PROSE_PAREN_RE.search(unit_txt)):
            _add("DOC_COMPRESSION_PAREN_BOMB", ln, unit_txt[:100],
                 "Unpack or relocate defensive parenthetical disclaimers to their proper section instead of bracket-stuffing one paragraph.")
    if eff_genre == "readme":
        raw_lines = unwrapped.splitlines()
        if len(raw_lines) >= 55 and (
            _README_MAINTAINER_FIRST_RE.search("\n".join(raw_lines[:50])) or not _README_USAGE_CUE_RE.search("\n".join(raw_lines[:75]))
        ):
            _add("DOC_README_FUNNEL_INVERSION", 1, raw_lines[0] if raw_lines else "README",
                 "Follow consumer funnel order: Name -> 1-liner -> runnable Usage/Quickstart within top lines; move maintainer internals down.")
    return {"ok": len(findings) == 0, "genre": eff_genre, "finding_count": len(findings), "findings": findings}


def _norm_concept(tok: str) -> str:
    return re.sub(r"\s+", " ", str(tok or "").strip().lower())


def sanitize_with_vault(
    text: str,
    *,
    project_root: Path | None = None,
    glossary: dict[str, str] | None = None,
) -> tuple[str, dict[str, str]]:
    """Replace host paths and secrets with reversible indexed placeholders so LLMs never see secrets and local `--in-place` restores them."""
    out = str(text or "")
    vault: dict[str, str] = {}
    counter = 0

    def _stash(tag: str, raw_val: str) -> str:
        nonlocal counter
        for k, v in vault.items():
            if v == raw_val:
                return k
        counter += 1
        tok = f"<{tag}_{counter}>"
        vault[tok] = raw_val
        return tok

    if project_root is not None:
        for root_s in sorted({str(project_root.resolve()), project_root.resolve().as_posix()}, key=len, reverse=True):
            if len(root_s) >= 4 and root_s in out:
                out = out.replace(root_s, _stash("PROJECT_ROOT", root_s))
    home_s = str(Path.home().resolve())
    for hs in sorted({home_s, Path(home_s).as_posix()}, key=len, reverse=True):
        if len(hs) >= 4 and hs in out:
            out = out.replace(hs, _stash("USER_HOME", hs))
    out = _rpip._INLINE_SECRET_RE.sub(lambda m: _stash("REDACTED_SECRET", m.group(0)), out)
    out = _rpip._KV_SECRET_RE.sub(lambda m: f"{m.group(1)}{_stash('REDACTED_SECRET', m.group(0)[len(m.group(1)):len(m.group(0))-len(m.group(2))])}{m.group(2)}", out)
    out = _rpip._HOST_PATH_SANITIZE_RE.sub(lambda m: _stash("HOST_PATH", m.group(0)), out)
    for slug, plain in (glossary or {}).items():
        if slug and plain:
            out = re.sub(rf"\b{re.escape(slug)}\b", plain, out)
    return out, vault


def restore_from_vault(text: str, vault: dict[str, str]) -> tuple[bool, str, list[str]]:
    """Restore reversible local placeholders after clean-room `--in-place` rewrite; fail closed if any placeholder was lost."""
    out = str(text or "")
    missing: list[str] = []
    for tok, orig_val in vault.items():
        if tok not in out:
            missing.append(tok)
        else:
            out = out.replace(tok, orig_val)
    return len(missing) == 0, out, missing


def sanitize_text_for_cleanroom(text: str, *, project_root: Path | None = None, glossary: dict[str, str] | None = None) -> str:
    """One-way clean-room sanitizer stripping host paths, secrets, and glossed slugs."""
    out = str(text or "")
    if project_root is not None:
        for root_s in sorted({str(project_root.resolve()), project_root.resolve().as_posix()}, key=len, reverse=True):
            if len(root_s) >= 4:
                out = out.replace(root_s, "<PROJECT_ROOT>")
    home_s = str(Path.home().resolve())
    for hs in sorted({home_s, Path(home_s).as_posix()}, key=len, reverse=True):
        if len(hs) >= 4:
            out = out.replace(hs, "<USER_HOME>")
    out = _rpip._HOST_PATH_SANITIZE_RE.sub("<HOST_PATH>", out)
    out = _rpip._INLINE_SECRET_RE.sub("<REDACTED_SECRET>", out)
    out = _rpip._KV_SECRET_RE.sub(r"\1<REDACTED_SECRET>\2", out)
    for slug, plain in (glossary or {}).items():
        if slug and plain:
            out = re.sub(rf"\b{re.escape(slug)}\b", plain, out)
    return out


def canonicalize_fact_sheet(sheet: dict[str, Any]) -> dict[str, Any]:
    """Allowlist strictly canonical `TopologicalFactSheet` fields so arbitrary unvalidated metadata never leaks to writers."""
    raw_gloss = sheet.get("term_glossary") if isinstance(sheet.get("term_glossary"), dict) else {}
    gloss = {str(k): str(v) for k, v in raw_gloss.items() if str(k).strip() and str(v).strip()}
    units_out: list[dict[str, Any]] = []
    for idx, u in enumerate(sheet.get("units") or []):
        if not isinstance(u, dict):
            continue
        units_out.append({
            "id": str(u.get("id") or f"U{idx + 1}"),
            "heading": str(u.get("heading") or f"Section {idx + 1}"),
            "role": str(u.get("role") or "mechanism"),
            "requires": [str(x) for x in (u.get("requires") or []) if str(x).strip()],
            "provides": [str(x) for x in (u.get("provides") or []) if str(x).strip()],
            "concrete_anchor": str(u.get("concrete_anchor") or ""),
            "facts": [str(f) for f in (u.get("facts") or []) if str(f).strip()],
        })
    return {
        "schema": "rds.human_doc_factsheet.v1",
        "genre": infer_genre(explicit=str(sheet.get("genre") or "general")),
        "title": str(sheet.get("title") or "Document"),
        "reader_baseline": [str(x) for x in (sheet.get("reader_baseline") or []) if str(x).strip()],
        "term_glossary": gloss,
        "units": units_out,
    }


def _check_sensitive_blob(label: str, blob: str, glossed_low: set[str], errors: list[str]) -> None:
    if _rpip._HOST_PATH_SANITIZE_RE.search(blob):
        errors.append(f"FACT_SHEET_HOST_PATH_LEAK[{label}]: sanitize local host paths before clean-room writing")
    if _rpip._INLINE_SECRET_RE.search(blob) or _rpip._KV_SECRET_RE.search(blob):
        errors.append(f"FACT_SHEET_SECRET_LEAK[{label}]: redact credentials/API tokens before clean-room writing")
    for sm in _CODENAME_SLUG_RE.finditer(blob):
        if _norm_concept(sm.group(0)) not in glossed_low:
            errors.append(
                f"FACT_SHEET_UNGLOSSED_CODENAME[{label}]: internal slug `{sm.group(0)}` must be replaced or mapped in `term_glossary`"
            )


def validate_fact_sheet_dag(sheet: dict[str, Any]) -> dict[str, Any]:
    """Mechanically verify `Prereq(U_k) <= reader_baseline U union_{j<k} Provides(U_j)` and zero insider/secret leaks."""
    errors: list[str] = []
    if not isinstance(sheet, dict):
        return {"ok": False, "errors": ["INVALID_FACT_SHEET: root must be a JSON object"], "unit_count": 0}
    raw_units = sheet.get("units")
    if not isinstance(raw_units, list) or not raw_units:
        return {"ok": False, "errors": ["EMPTY_FACT_SHEET: `units` must be a non-empty ordered list"], "unit_count": 0}
    if sheet.get("toposort_cycle_detected"):
        errors.append("TOPOLOGICAL_DEPENDENCY_CYCLE: circular prerequisite dependencies among units")

    raw_rb = sheet.get("reader_baseline")
    if raw_rb is not None and not isinstance(raw_rb, list):
        errors.append("MALFORMED_LIST_FIELD[reader_baseline]: `reader_baseline` must be a list of strings")
        raw_rb = []
    glossary = sheet.get("term_glossary") if isinstance(sheet.get("term_glossary"), dict) else {}
    glossed_low = {_norm_concept(k) for k in glossary}
    meta_blob = " ".join([
        str(sheet.get("title") or ""),
        *[str(x) for x in (raw_rb or [])],
        *[str(v) for v in glossary.values()],
    ])
    _check_sensitive_blob("META", meta_blob, glossed_low, errors)

    baseline = {_norm_concept(x) for x in (raw_rb or []) if str(x).strip()}
    all_providers: dict[str, int] = {}
    for idx, u in enumerate(raw_units):
        if not isinstance(u, dict):
            errors.append(f"MALFORMED_UNIT[{idx + 1}]: unit must be an object")
            continue
        uid_i = str(u.get("id") or f"U{idx + 1}")
        for lfield in ("requires", "provides", "facts"):
            fval = u.get(lfield)
            if fval is not None and not isinstance(fval, list):
                errors.append(f"MALFORMED_LIST_FIELD[{uid_i}.{lfield}]: `{lfield}` must be a list of strings, not `{type(fval).__name__}`")
        if isinstance(u.get("provides"), list):
            for p in u["provides"]:
                np = _norm_concept(p)
                if np and np not in all_providers:
                    all_providers[np] = idx

    known = set(baseline)
    for idx, u in enumerate(raw_units):
        if not isinstance(u, dict):
            continue
        uid = str(u.get("id") or f"U{idx + 1}")
        if idx == 0 and not str(u.get("concrete_anchor") or "").strip():
            errors.append(f"MISSING_OPENING_ANCHOR[{uid}]: Unit 1 must declare a `concrete_anchor` (problem, failure, example, or verdict)")
        reqs_l = u.get("requires") if isinstance(u.get("requires"), list) else []
        provs_l = u.get("provides") if isinstance(u.get("provides"), list) else []
        facts_l = u.get("facts") if isinstance(u.get("facts"), list) else []
        for req in reqs_l:
            nr = _norm_concept(req)
            if not nr or nr in known:
                continue
            prov_idx = all_providers.get(nr)
            if prov_idx is not None and prov_idx > idx:
                errors.append(
                    f"TOPOLOGICAL_PREREQ_INVERSION[{uid}]: requires `{req}` at unit #{idx + 1}, "
                    f"but `{req}` is only introduced later at unit #{prov_idx + 1}"
                )
            elif prov_idx == idx:
                errors.append(f"SELF_PREREQ_CYCLE[{uid}]: unit cannot both require and first provide `{req}`")
            else:
                errors.append(
                    f"TOPOLOGICAL_MISSING_PREREQ[{uid}]: requires `{req}` which is neither in `reader_baseline` nor provided by any prior unit"
                )
        blob = " ".join([str(u.get("heading") or ""), str(u.get("concrete_anchor") or ""), *[str(f) for f in facts_l]])
        _check_sensitive_blob(uid, blob, glossed_low, errors)
        for p in provs_l:
            if np := _norm_concept(p):
                known.add(np)

    return {"ok": len(errors) == 0, "errors": errors, "unit_count": len(raw_units)}


def toposort_fact_sheet(sheet: dict[str, Any]) -> dict[str, Any]:
    """Deterministically reorder `sheet['units']` via stable Kahn topological sort; flag cycles explicitly."""
    if not isinstance(sheet, dict) or not isinstance(sheet.get("units"), list):
        return dict(sheet) if isinstance(sheet, dict) else {}
    if any(not isinstance(u, dict) for u in sheet["units"]):
        return dict(sheet)
    units = [dict(u) for u in sheet["units"]]
    if len(units) <= 1:
        return dict(sheet)
    baseline = {_norm_concept(x) for x in (sheet.get("reader_baseline") or []) if str(x).strip()}
    providers: dict[str, int] = {}
    for idx, u in enumerate(units):
        for p in (u.get("provides") or []):
            np = _norm_concept(p)
            if np and np not in baseline and np not in providers:
                providers[np] = idx
    adj: dict[int, set[int]] = {i: set() for i in range(len(units))}
    indeg: dict[int, int] = {i: 0 for i in range(len(units))}
    has_self_cycle = False
    for idx, u in enumerate(units):
        for req in (u.get("requires") or []):
            nr = _norm_concept(req)
            p_idx = providers.get(nr)
            if p_idx == idx:
                has_self_cycle = True
            elif p_idx is not None and idx not in adj[p_idx]:
                adj[p_idx].add(idx)
                indeg[idx] += 1
    ready = sorted(i for i, d in indeg.items() if d == 0)
    order: list[int] = []
    while ready:
        cur = ready.pop(0)
        order.append(cur)
        for nxt in sorted(adj[cur]):
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                ready.append(nxt)
                ready.sort()
    out = dict(sheet)
    if has_self_cycle or len(order) != len(units):
        out["toposort_cycle_detected"] = True
        return out
    out.pop("toposort_cycle_detected", None)
    out["units"] = [units[i] for i in order]
    return out


def _norm_num_tok(tok: str) -> str:
    return re.sub(r"\s+", "", tok.strip())


def _extract_links_structural(raw: str) -> set[str]:
    no_code = _FENCED_BLOCK_RE.sub(" ", raw)
    targets: set[str] = set()
    for m in _MD_LINK_FULL_RE.finditer(no_code):
        t = m.group(1).strip().rstrip(".,;:")
        if t:
            targets.add(t)
    for m in _WIKILINK_RE.finditer(no_code):
        t = m.group(1).strip()
        if t:
            targets.add(t)
    for m in _TEX_URL_RE.finditer(no_code):
        t = m.group(1).strip().rstrip(".,;:")
        if t:
            targets.add(t)
    masked_md = _MD_LINK_FULL_RE.sub(" ", _TEX_URL_RE.sub(" ", no_code))
    for m in _BARE_HTTP_RE.finditer(masked_md):
        targets.add(m.group(0).rstrip(".,;:)]"))
    return targets


def extract_semantic_sentinels(text: str) -> dict[str, Any]:
    """Extract parsed factual token sets (numbers, math formulas, structural links, citations, polarity, modality)."""
    raw = unwrap_outer_markdown_fence(text or "")
    no_code = _FENCED_BLOCK_RE.sub(" ", raw)
    no_links = _BARE_HTTP_RE.sub(" ", _MD_LINK_FULL_RE.sub(" ", no_code))
    no_sec_nums = _HEADING_NUM_STRIP_RE.sub(" ", no_links)
    nums = sorted({_norm_num_tok(m.group(0)) for m in _NUM_TOKEN_RE.finditer(no_sec_nums)})
    no_curr = _rcp._mask_currency_dollars(no_code)
    maths = sorted({
        re.sub(r"\s+", "", m.group(0).strip("$"))
        for m in list(_DISPLAY_MATH_RE.finditer(no_curr)) + list(_INLINE_MATH_RE.finditer(no_curr))
        if len(m.group(0).strip("$").strip()) >= 2
    })
    links = sorted(_extract_links_structural(raw))
    cites = sorted({c.strip() for m in _CITE_KEY_RE.finditer(no_code) for c in m.group(1).split(",") if c.strip()})
    masked = _mask_protected_spans(raw)
    sents = [s.strip() for s in re.split(r"(?:(?<!\d)\.(?!\d)|[!?。！？\n])+", masked) if len(s.strip()) >= 12]
    unc_cnt = len(_UNCERTAINTY_RE.findall(no_code))
    neg_cnt = len(_NEGATION_RE.findall(no_code))
    return {
        "numbers": nums,
        "math_exprs": maths,
        "links": links,
        "citations": cites,
        "uncertainty_count": unc_cnt,
        "negation_count": neg_cnt,
        "has_uncertainty": unc_cnt > 0,
        "clause_count": len(sents),
    }


def verify_fact_parity(
    source: str | dict[str, Any],
    candidate_text: str,
    *,
    allow_sentence_delete: bool = False,
) -> dict[str, Any]:
    """Fail-closed parsed-token parity check guarding numbers, math, links, citations, negation, and modality."""
    if isinstance(source, dict):
        blob_parts: list[str] = [str(source.get("title") or "")]
        for u in (source.get("units") or []):
            if isinstance(u, dict):
                blob_parts.append(str(u.get("concrete_anchor") or ""))
                blob_parts.extend(str(f) for f in (u.get("facts") or []))
        src_sent = extract_semantic_sentinels("\n".join(blob_parts))
        is_rewrite = False
    else:
        src_sent = extract_semantic_sentinels(str(source or ""))
        is_rewrite = True

    cand_unwrapped = unwrap_outer_markdown_fence(candidate_text or "")
    cand_sent = extract_semantic_sentinels(cand_unwrapped)
    errors: list[str] = []

    cand_nums = set(cand_sent["numbers"])
    missing_nums = [n for n in src_sent["numbers"] if n not in cand_nums]
    if missing_nums:
        errors.append(f"FACT_NUMBER_LOST: missing numeric sentinel(s) {', '.join(missing_nums[:6])}")

    cand_maths = set(cand_sent["math_exprs"])
    missing_math = [m for m in src_sent["math_exprs"] if m not in cand_maths]
    if missing_math:
        errors.append(f"FACT_MATH_LOST: missing formula sentinel(s) {', '.join(missing_math[:4])}")

    cand_links = set(cand_sent["links"])
    missing_links = [lk for lk in src_sent["links"] if lk not in cand_links]
    if missing_links:
        errors.append(f"FACT_LINK_LOST: missing link/wikilink target(s) {', '.join(missing_links[:4])}")

    cand_cites = set(cand_sent["citations"])
    missing_cites = [c for c in src_sent["citations"] if c not in cand_cites]
    if missing_cites:
        errors.append(f"FACT_CITATION_LOST: missing citation key(s) {', '.join(missing_cites[:4])}")

    if src_sent["uncertainty_count"] > 0 and cand_sent["uncertainty_count"] == 0:
        errors.append("FACT_EPISTEMIC_OVERCLAIM: source expressed uncertainty/tentative scope, but candidate dropped all uncertainty qualifiers")

    if is_rewrite and src_sent["negation_count"] > 0 and cand_sent["negation_count"] == 0:
        errors.append("FACT_NEGATION_POLARITY_LOST: source contained explicit negation/non-claim boundary, but candidate dropped all negations")

    if is_rewrite and not allow_sentence_delete and src_sent["clause_count"] >= 4:
        if cand_sent["clause_count"] < int(src_sent["clause_count"] * 0.65):
            errors.append(
                f"SILENT_CONTENT_DROP: clause count dropped from {src_sent['clause_count']} to {cand_sent['clause_count']} "
                "without explicit human Keep/Relocate/Delete approval (`--allow-delete`)"
            )

    return {"ok": len(errors) == 0, "errors": errors, "source_sentinels": src_sent, "candidate_sentinels": cand_sent}


def build_upstream_repair_plan(
    text: str,
    *,
    dag: dict[str, Any],
    smell: dict[str, Any],
    archive: dict[str, Any] | None = None,
    cloze: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Locate the earliest broken reading unit and prescribe upstream-first regeneration (banning bracket patches)."""
    unwrapped = unwrap_outer_markdown_fence(text or "")
    slices = _rcp.build_causal_prefix_slices(unwrapped, mode="all_sections")
    total_lines = max(1, len(unwrapped.splitlines()))

    def _sec_idx_for_line(line_no: int) -> int:
        if not slices:
            return 1
        approx_ratio = min(1.0, max(0.0, float(line_no) / total_lines))
        cum_chars = max(1, len(slices[-1]["visible_prefix"]))
        target_char = approx_ratio * cum_chars
        for idx, sl in enumerate(slices, 1):
            if len(sl["visible_prefix"]) >= target_char:
                return idx
        return len(slices)

    sec_faults: dict[int, list[str]] = collections.defaultdict(list)
    earliest_line = total_lines + 1

    for f in (dag.get("faults") or []):
        stitle = str(f.get("section") or "")
        s_idx = 1
        for idx, sl in enumerate(slices, 1):
            if stitle and stitle.lower() in sl["title"].lower():
                s_idx = idx
                break
        sec_faults[s_idx].append(f"{f['code']}: {f['detail']}")
        earliest_line = min(earliest_line, max(1, int(f.get("paragraph") or 1)))

    for f in (smell.get("findings") or []):
        ln = int(f.get("line") or 1)
        sec_faults[_sec_idx_for_line(ln)].append(f"{f['code']} (L{ln}): {f['prescription']}")
        earliest_line = min(earliest_line, ln)

    if archive and not archive.get("ok", True):
        for f in (archive.get("findings") or []):
            ln = int(f.get("line") or 1)
            sec_faults[_sec_idx_for_line(ln)].append(f"{f['code']} (L{ln}): {f['prefer']}")
            earliest_line = min(earliest_line, ln)

    if cloze and not cloze.get("ok", True):
        for idx, sl_row in enumerate(cloze.get("slices") or [], 1):
            jumps = sl_row.get("undefined_jumps") or []
            stalls = sl_row.get("stranger_stalls") or []
            if jumps or stalls or not sl_row.get("can_follow_linearly", True):
                terms = [str(j.get("term") or "?") for j in jumps[:4] if isinstance(j, dict)]
                sec_faults[idx].append(f"BLIND_CLOZE_STALL: undefined forward jumps {terms or len(stalls)}")

    if not sec_faults:
        return None
    k_star = min(sec_faults)
    sec_title = slices[k_star - 1]["title"] if (slices and k_star <= len(slices)) else f"Unit #{k_star}"
    return {
        "earliest_break_section": k_star,
        "earliest_break_title": sec_title,
        "earliest_line": 1 if earliest_line > total_lines else earliest_line,
        "issues_at_break": sec_faults[k_star][:6],
        "downstream_sections_affected": max(0, len(slices) - k_star + 1) if slices else 1,
        "strategy": "UPSTREAM_REGENERATE_FROM_BREAK",
        "forbidden_bandaids": [
            "inline_parenthetical_disclaimer_stuffing",
            "grammatical_subject_deletion_for_brevity",
            "mechanical_synonym_swap_without_restoring_prerequisite",
        ],
        "instruction": (
            f"Restore missing prerequisite or concrete motivation at `{sec_title}` (unit #{k_star}) and regenerate "
            "affected paragraph(s) forward in natural reading order; NEVER stuff parenthetical caveats into existing sentences."
        ),
    }


def audit_human_document(
    target_or_text: Path | str,
    *,
    name: str = "doc.md",
    genre: str = "auto",
    blind_cloze: bool = False,
    model: str = "",
    out_dir: Path | None = None,
    runner: Any = None,
) -> dict[str, Any]:
    """Run unified Sequential Prefix DAG + AI-Smell + Archive Readability (+ optional blind Cloze) on `.md` or `.tex`."""
    if isinstance(target_or_text, Path):
        assert_no_symlink_or_reparse(target_or_text)
        p = target_or_text.expanduser().resolve()
        raw_text = p.read_text(encoding="utf-8-sig", errors="replace")
        eff_name = p.name
        path_str: str | None = str(p)
    else:
        raw_text = str(target_or_text or "")
        eff_name = name
        path_str = None

    text = unwrap_outer_markdown_fence(raw_text)
    dag = _rcp.scan_causal_prefix_dag(text)
    doc_fmt = dag.get("doc_format") or ("latex" if eff_name.lower().endswith(".tex") else "markdown")
    eff_genre = infer_genre(text, name=eff_name, explicit=genre)
    smell = scan_human_ai_smell(text, genre=eff_genre, name=eff_name)
    archive = _rar.audit_archive_markdown(text, name=eff_name) if doc_fmt == "markdown" else {
        "ok": True, "finding_count": 0, "findings": [], "audience": "manuscript",
    }

    cloze_res: dict[str, Any] | None = None
    if blind_cloze:
        pw_dir = _REPO_ROOT / "skills" / "paper-write" / "scripts"
        if str(pw_dir) not in sys.path:
            sys.path.insert(0, str(pw_dir))
        import review_panel as _rp

        c_out = out_dir or rds_workspace.make_run_dir(_REPO_ROOT, "doc_cloze")
        c_out.mkdir(parents=True, exist_ok=True)
        cloze_res = _rcp.run_causal_prefix_cloze(_rp, text, mode="all_sections", out_dir=c_out, model=model, runner=runner)

    ok = bool(dag["ok"] and smell["ok"] and archive["ok"] and (cloze_res is None or cloze_res["ok"]))
    repair = None if ok else build_upstream_repair_plan(text, dag=dag, smell=smell, archive=archive, cloze=cloze_res)
    return {
        "schema": "rds.human_doc_audit.v1", "ok": ok, "name": eff_name, "path": path_str,
        "doc_format": doc_fmt, "genre": eff_genre, "sequential_dag": dag, "ai_smell": smell,
        "archive_readability": {
            "ok": archive["ok"], "audience": archive.get("audience", "human_note"),
            "finding_count": archive["finding_count"], "findings": archive["findings"],
        },
        "blind_cloze": cloze_res, "upstream_repair": repair,
    }


def audit_human_doc_path(
    target: Path,
    *,
    genre: str = "auto",
    include_state_docs: bool = False,
    blind_cloze: bool = False,
    model: str = "",
) -> dict[str, Any]:
    """Audit a single `.md`/`.tex` file or recursively audit all human-facing docs in a directory."""
    assert_no_symlink_or_reparse(target)
    p = Path(target).expanduser().resolve()
    if not p.exists():
        raise FileNotFoundError(f"human document target not found: {p}")
    if p.is_file():
        return audit_human_document(p, genre=genre, blind_cloze=blind_cloze, model=model)

    files: list[Path] = []
    skipped_state: list[str] = []
    for dirpath, dirnames, filenames in os.walk(p, followlinks=False):
        cur_d = Path(dirpath)
        kept_d: list[str] = []
        for dn in sorted(dirnames):
            if dn in _SKIP_SCAN_DIRS or dn.startswith("."):
                continue
            dp = cur_d / dn
            try:
                dst = os.lstat(dp)
            except OSError:
                continue
            if dp.is_symlink() or rds_fs_util.stat_is_reparse_or_link(dst, str(dp)):
                continue
            kept_d.append(dn)
        dirnames[:] = kept_d
        for fn in sorted(filenames):
            if not fn.lower().endswith((".md", ".markdown", ".tex")):
                continue
            cand = cur_d / fn
            try:
                fst = os.lstat(cand)
            except OSError:
                continue
            if cand.is_symlink() or rds_fs_util.stat_is_reparse_or_link(fst, str(cand)):
                continue
            if not include_state_docs and fn.lower() in _INTERNAL_STATE_DOCS:
                skipped_state.append(cand.relative_to(p).as_posix())
                continue
            files.append(cand)

    rows: list[dict[str, Any]] = []
    failed_files: list[str] = []
    for f in files:
        rel = f.relative_to(p).as_posix()
        sub = audit_human_document(f, name=rel, genre=genre, blind_cloze=blind_cloze, model=model)
        if not sub["ok"]:
            failed_files.append(rel)
        rows.append({
            "file": rel, "ok": sub["ok"], "genre": sub["genre"],
            "dag_faults": sub["sequential_dag"]["fault_count"],
            "ai_smell_findings": sub["ai_smell"]["finding_count"],
            "archive_findings": sub["archive_readability"]["finding_count"],
            "upstream_repair": sub["upstream_repair"],
        })
    return {
        "schema": "rds.human_doc_dir_audit.v1", "ok": len(failed_files) == 0, "path": str(p),
        "files_checked": len(rows), "skipped_internal_state_docs": skipped_state,
        "failed_count": len(failed_files), "failed_files": failed_files, "files": rows,
    }


def is_auditable_human_relpath(rel_path: str, *, include_tex: bool = True) -> bool:
    """Return True iff `rel_path` is a persisted human-facing `.md`/`.tex` document (not AI state, skill prompts, or tests)."""
    norm = str(rel_path or "").replace("\\", "/").strip("/")
    if not norm:
        return False
    parts = [pt for pt in norm.split("/") if pt]
    leaf_low = parts[-1].lower()
    allowed_exts = (".md", ".markdown", ".tex") if include_tex else (".md", ".markdown")
    if not leaf_low.endswith(allowed_exts) or leaf_low in _INTERNAL_VERIFY_SKIP_NAMES:
        return False
    skip_dirs = _SKIP_SCAN_DIRS | {"tests", "fixtures"}
    return not any(pt.startswith(".") or pt in skip_dirs for pt in parts[:-1])


import rds_human_doc_writer as _writer  # noqa: E402

compile_fact_sheet_from_source = _writer.compile_fact_sheet_from_source
integrate_verify_human_doc = _writer.integrate_verify_human_doc
check_handoff_human_readability = _writer.check_handoff_human_readability
build_cleanroom_writer_prompt = _writer.build_cleanroom_writer_prompt
run_cleanroom_write = _writer.run_cleanroom_write
run_cleanroom_rewrite = _writer.run_cleanroom_rewrite
format_audit_report = _writer.format_audit_report
main = _writer.main


if __name__ == "__main__":
    raise SystemExit(main())
