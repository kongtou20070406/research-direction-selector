"""Zero-lookahead Pages 1-2 cold-read audit & compact outline digest (`rds_paper_front_read.py`, stdlib-only).

Runs concurrently alongside `--mode outline` with physical isolation (ONLY Title, Abstract, and Section 1 —
zero access to Method/Experiments/Appendix) so the auditor cannot backfill undefined symbols, premature
Method/rebuttal patches, or compressed multi-job Intro paragraphs from later sections.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

_INTRO_SEC_RE = re.compile(r"\\section\*?(?:\[[^\]]*\])?\{(?:Introduction|引言|导言)\}", re.I)
_ANY_SEC_RE = re.compile(r"\\section\*?(?:\[[^\]]*\])?\{((?:[^{}]|\{(?:[^{}]|\{[^{}]*\})*\})*)\}")
_ABS_BLOCK_RE = re.compile(r"\\begin\{abstract\}(.*?)\\end\{abstract\}", re.S)
_FLOAT_BLOCK_RE = re.compile(
    r"\\begin\{(?:table|figure|algorithm|algorithmic|verbatim|lstlisting|minted)\*?\}.*?"
    r"\\end\{(?:table|figure|algorithm|algorithmic|verbatim|lstlisting|minted)\*?\}",
    re.S,
)
_TAB_BLOCK_RE = re.compile(r"\\begin\{(?:tabular\*?|tabularx|tabulary|longtable)\}.*?\\end\{(?:tabular\*?|tabularx|tabulary|longtable)\}", re.S)
_MATH_BLOCK_RE = re.compile(r"\\begin\{(equation\*?|align\*?|gather\*?|multline\*?|flalign\*?|eqnarray\*?)\}.*?\\end\{\1\}", re.S)
_BIGO_MATH_RE = re.compile(r"(?<!\\)\$[^$\n]{0,30}(?:\\mathcal\{O\}|(?<![A-Za-z\\])O)\s*\(([^()$\n]{1,40})\)[^$\n]{0,30}(?<!\\)\$")
_BIGO_CMD_RE = re.compile(r"\\(?:text|mathrm|mathit|mathsf|mathbf)\{[^}]*\}|\\[A-Za-z]+")
_BIGO_IMPLICIT_CTX_RE = re.compile(r"\b(?:sequence|input|context|token|pixel|image|spatial|patch|sample|layer|node|edge|length|size)s?\b", re.I)
_INTRO_PREMATURE_MATH_RE = re.compile(
    r"(?:\\mathcal\{O\}|\bO)\s*\([^()\n]{1,36}\)"
    r"|(?<!\\)\$[^$\n]*(?:\\ell_[0-9p]|\\|\s*[^$\n]*\\||\\le|\\ge|<|>|\\ln\b|\\log\b|\\frac|\\sum)[^$\n]*(?<!\\)\$"
    r"|\b(?:2D-?FFT|FFT|Cholesky|Nadaraya|QR\s+projection)\b"
)
_INTRO_BENIGN_PAREN_RE = re.compile(
    r"^(?:e\.g\.|i\.e\.|see\b|cf\.|Fig(?:ure)?\.?|Tab(?:le)?\.?|Sec(?:tion)?\.?|Eq\.?|Appendix\b|seq\.\s*length\b|.*?\betc\.)",
    re.I,
)
_INTRO_PURE_CITE_PAREN_RE = re.compile(
    r"^(?:\\cite[a-z]*\{[^}]+\}|[A-Z][A-Za-z'-]+(?:\s+(?:et\s+al\.|and\s+[A-Z][A-Za-z'-]+))?,?\s*(?:19|20)\d{2}[a-z]?)"
    r"(?:\s*[;,]\s*(?:\\cite[a-z]*\{[^}]+\}|[A-Z][A-Za-z'-]+(?:\s+(?:et\s+al\.|and\s+[A-Z][A-Za-z'-]+))?,?\s*(?:19|20)\d{2}[a-z]?))*$"
)
_INTRO_ZIP_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bFirst,[^.\n]{8,220}\bSecond,", re.S),
    re.compile(r"\b(?:raises?|introduces?|creates?|poses?)\s+a\s+(?:second|further)\s+(?:challenge|issue|problem)\b", re.I),
    re.compile(r"\b(?:resolves?|addresses?|solves?|overcomes?)\s+both\s+by\b", re.I),
    re.compile(r"\bwithout\s+retraining\b", re.I),
    re.compile(r"\([^()]{0,40}\bvariant\s+of\b[^()]{2,60}\)", re.I),
)
_PAGE1_INLINE_MATH_RE = re.compile(r"(?<!\\)\$(?!\$)([^$\n]{1,120})(?<!\\)\$")
_PAGE1_BENIGN_MATH_RE = re.compile(r"^\s*(?:\d+\s*\\times\s*\d+|\d+(?:\.\d+)?\s*(?:\\times|%|\\\%))\s*$")
_PAGE1_PAREN_RE = re.compile(r"\(([^()]{20,})\)")
_PAGE1_INTERNAL_PROP_RE = re.compile(
    r"\b(effective\s+receptive\s+fields?|receptive\s+fields?|ERFs?|attention\s+(?:maps?|weights?|heads?)|"
    r"hidden\s+states?|feature\s+maps?|activations?|Jacobians?|singular\s+values?|KV\s+caches?|token\s+mixing)"
    r"(?:\s*\([A-Za-z0-9-]{2,12}\))?\s+on\s+(?:the\s+)?([A-Z][A-Za-z0-9_-]{2,})\b"
)
_PAGE1_PROP_OWNER_BEFORE_RE = re.compile(
    r"(?:'s|\u2019s|\b(?:our|its|their|his|her|this|these|those|matched|trained|pretrained|"
    r"the\s+(?:model|network|backbone|encoder|decoder|transformer|block|layer|method|system|architecture|mixer)|"
    r"ResNet|ViT|BERT|GPT|Llama|CLIP|Mamba|Transformer|U-?Net|CNN|RNN|MLP|SSM|diffusion)\b)\s*"
    r"(?:[A-Za-z0-9_-]+\s+){0,2}$",
    re.I,
)
_PAGE1_NON_DATASET_ON = frozenset({
    "Table", "Tables", "Figure", "Figures", "Section", "Sections", "Appendix", "Page", "Pages",
    "CPU", "GPU", "GPUs", "TPU", "TPUs", "CUDA", "SRAM", "HBM", "DRAM", "VRAM", "Hardware",
})
_PAGE1_ORPHAN_CONTRAST_SPECS: tuple[tuple[re.Pattern[str], re.Pattern[str], str], ...] = (
    (
        re.compile(r"\bwhole-network\b", re.I),
        re.compile(r"\b(?:single-layer|per-layer|layer-?wise|block-?wise|individual\s+layers?|local\s+layer)\b", re.I),
        "whole-network (contrasts against single-layer/blockwise, never introduced on Page 1)",
    ),
    (
        re.compile(r"\bsingle-route\b", re.I),
        re.compile(r"\b(?:multi-?route|dual-?route|parallel\s+routes?|multiple\s+routes?)\b", re.I),
        "single-route (contrasts against multi-route, never introduced on Page 1)",
    ),
    (
        re.compile(r"\b(?:cross-recipe|same-recipe|matched-recipe)\b", re.I),
        re.compile(r"\b(?:training\s+recipe|recipes?|precision\s+recipe)\b", re.I),
        "cross/same/matched-recipe (internal training-protocol shorthand unexplained on Page 1)",
    ),
)

OUTLINE_FLAGS = frozenset({"ok", "missing_bridge", "redundant", "misplaced", "multi_job"})
CLAIM_VERDICTS = frozenset({"supported", "qualifier_drifted", "partial_evidence", "unsupported"})
GROUNDING_ORDER = ("G0", "G1", "G2", "G3", "G4")
GROUNDING_RANK = {g: i for i, g in enumerate(GROUNDING_ORDER)}
_SEC_HEAD_RE = re.compile(r"\\section\*?(?:\[[^\]]*\])?\{((?:[^{}]|\{(?:[^{}]|\{[^{}]*\})*\})*)\}")
_INTRO_NAME_RE = re.compile(r"^(?:intro(?:duction)?|overview|引言|导言)\b", re.I)
_BODY_STOP_RE = re.compile(
    r"\\section\*?(?:\[[^\]]*\])?\{(?:Related|Background|Preliminar|Method|Approach|Model|Architecture|"
    r"Formulation|Problem|Setup|Experiments|Evaluation|Theory|Analysis|Implicit\s+Clocks|方法|相关工作|实验)",
    re.I,
)
_FRONT_IMPACTS = frozenset({"block", "friction"})
_EVICT_TARGETS = frozenset({"method", "ablation", "setup", "limitations", "appendix"})
_ZIP_RISKS = frozenset({"low", "medium", "high"})
_FOUR_BEATS = ("importance", "prior_landscape", "pain_point", "solution")
_CAUSAL_KINDS = frozenset({"symbol", "process", "relation", "contrast"})
_CAUSAL_STATUSES = frozenset({"resolved", "deferred", "blocking"})
_RHETORICAL_MOVES = frozenset(
    {"importance", "prior_landscape", "pain_point", "solution", "method_preview", "results_preview", "other"}
)
CHALLENGE_GROUNDS = frozenset({
    "defined_earlier", "standard_background", "standard_4beat_convention",
    "legitimate_deferred_preview", "claim_distortion_risk",
})
_CHALLENGE_VERDICTS = frozenset({"confirm", "refute"})


def slice_front_only(full_text: str, *, max_chars: int = 12_000) -> str:
    """Hard-truncate manuscript to Title + Abstract + Section 1 ONLY (physically zero Method lookahead)."""
    txt = full_text or ""
    secs = list(_SEC_HEAD_RE.finditer(txt))
    for idx, m in enumerate(secs):
        if _INTRO_NAME_RE.search(m.group(1).strip()):
            if idx + 1 < len(secs):
                return txt[: secs[idx + 1].start()][:max_chars].strip()
            return txt[:max_chars].strip()
    stop = _BODY_STOP_RE.search(txt)
    if stop and stop.start() > 300:
        return txt[: stop.start()][:max_chars].strip()
    return txt[:max_chars].strip()


def build_front_read_prompt(front_text: str, *, focus: str = "") -> str:
    """Build strict zero-lookahead Pages 1-2 cold-read prompt (4-beat outsider funnel + causal semantics)."""
    cue = f"Author priority focus: {focus}\n" if focus else ""
    return (
        "ZERO-LOOKAHEAD FRONT-DOOR COLD READ (PAGES 1-2 ONLY — NO METHOD/EXPERIMENTS ACCESS).\n"
        "You are an intelligent outsider researcher from an adjacent area reading ONLY Title, Abstract, and "
        "Section 1 for the very first time. You CANNOT peek ahead into Method or Experiments.\n"
        "STANDARD-BACKGROUND EXEMPTION: Do NOT flag mainstream textbook concepts (Transformer, ViT, CNN, "
        "ResNet, U-Net, LayerNorm/RMSNorm, RoPE, Softmax, AdamW, FLOPs, F1, ImageNet, MMLU) as undefined.\n"
        "4-BEAT OUTSIDER CONVENTION (GOOD — NEVER PUNISH): Standard academic introductions follow a clear "
        "4-beat outsider funnel (`1. Importance -> 2. Prior Landscape -> 3. Concrete Pain Point -> 4. What We Solve`) "
        "so readers with zero background understand the paper immediately. NEVER punish this standard 4-beat "
        "structure as 'AI template' or 'generic field history'; flag ONLY empty throat-clearing ('In recent "
        "years...') or premature insider/zip-archive/lab-report dumps.\n"
        "Audit strictly these human-readability dimensions (return empty lists if clean):\n"
        "1. `undefined_forward_refs`: Read sentence by sentence linearly and REFUSE to guess missing context. "
        "Flag EVERY (a) unbound symbol, step reference, or internal sub-step name ('before the final step' without "
        "an introduced loop, dangling 'm' in O(m log m), 'damping and readout'); (b) **literal grammatical subject / "
        "owner ellipsis** compressed to save words (e.g. 'Whole-network ERFs on Dataset-X' — ERFs of WHAT network? "
        "Omitting 'of matched networks trained' turns a dataset into the grammatical owner); and (c) **orphan "
        "internal contrast modifiers** ('Whole-network', 'single-route', 'cross-recipe') used before their contrast "
        "foil ('single-layer', 'multi-route') is introduced. Mark `impact: block` whenever a first-time linear "
        "reader stalls on Page 1 or cannot parse the literal subject without peeking at Method/Experiments.\n"
        "2. `page1_evictions`: EVERY Method/Ablation/Rebuttal patch prematurely crammed into Abstract or Section 1 "
        "(complexity/FFT formulas, 'without retraining' defenses, norm inequalities like l_1 < 1, prior-variant "
        "parenthetical citations, ablation foreshadowing) with exact `evict_to` (`method|ablation|setup|limitations|appendix`).\n"
        "3. `zip_paragraphs`: Any Section 1 paragraph packing >2 distinct conceptual jobs or squeezed into a dense "
        "LLM template ('First, ... Second, ... raises a second challenge ... resolves both by ...'). Do NOT flag "
        "clean 4-beat narrative paragraphs.\n"
        "4. `four_beat_funnel`: Check whether a zero-background outsider gets all 4 beats cleanly (`importance_clear`, "
        "`prior_landscape_clear`, `pain_point_clear`, `solution_clear`, `missing_beats`).\n"
        "5. `causal_nodes`: Track key concept dependencies (`symbol|process|relation|contrast`) with `status` "
        "(`resolved|deferred|blocking`) and `reader_question`.\n"
        "6. `rhetorical_moves` & `open_question_peak`: Label each Intro paragraph's rhetorical move and state the "
        "single concrete scientific question that peaks before the proposed solution.\n"
        "7. `lab_report_tells`: Passages reading like a chronological benchmark/config log rather than a paper.\n"
        f"{cue}Return STRICT JSON only (escape LaTeX backslashes as \\\\):\n"
        '{"front_verdict": {"readable_cold": true|false, "zip_archive_risk": "low|medium|high", '
        '"top_front_friction": "1-sentence diagnosis or none"}, '
        '"four_beat_funnel": {"importance_clear": true|false, "prior_landscape_clear": true|false, '
        '"pain_point_clear": true|false, "solution_clear": true|false, "missing_beats": []}, '
        '"undefined_forward_refs": [{"location": "Abstract|Intro P3", "quote": "exact phrase", '
        '"why_confusing": "<=22 words", "impact": "block|friction"}], '
        '"page1_evictions": [{"location": "Abstract|Intro P3", "quote": "exact phrase", '
        '"evict_to": "method|ablation|setup|limitations|appendix", "reason": "<=20 words"}], '
        '"zip_paragraphs": [{"location": "Intro P3", "job_count": 5, "summary": "<=20 words"}], '
        '"causal_nodes": [{"location": "Intro P2", "kind": "symbol|process|relation|contrast", '
        '"quote": "exact phrase", "status": "resolved|deferred|blocking", "reader_question": "<=20 words"}], '
        '"rhetorical_moves": [{"location": "Intro P1", '
        '"move": "importance|prior_landscape|pain_point|solution|method_preview|results_preview|other", '
        '"summary": "<=16 words"}], "open_question_peak": "1-sentence peak scientific question", '
        '"lab_report_tells": [{"location": "Abstract|Intro P2", "quote": "exact phrase", '
        '"why_lab_report": "<=20 words"}]}\n\n'
        f"--- PAGES 1-2 ONLY (TITLE + ABSTRACT + SECTION 1) ---\n{front_text}\n--- END PAGES 1-2 ---"
    )


def validate_front_read_payload(parsed: Any) -> tuple[bool, dict[str, Any], str]:
    if not isinstance(parsed, dict):
        return False, {}, "front cold-read response is not a JSON object"
    fv = parsed.get("front_verdict")
    raw_u = parsed.get("undefined_forward_refs")
    raw_e = parsed.get("page1_evictions")
    raw_z = parsed.get("zip_paragraphs")
    if not isinstance(fv, dict) or not isinstance(raw_u, list) or not isinstance(raw_e, list):
        return False, {}, "missing front_verdict, undefined_forward_refs, or page1_evictions"
    if raw_z is None:
        raw_z = []
    if not isinstance(raw_z, list):
        return False, {}, "zip_paragraphs must be a list"

    risk = str(fv.get("zip_archive_risk") or "low").strip().lower()
    verdict = {
        "readable_cold": bool(fv.get("readable_cold", True)),
        "zip_archive_risk": risk if risk in _ZIP_RISKS else "low",
        "top_front_friction": str(fv.get("top_front_friction") or "").strip()[:180],
    }

    undefs: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_u, 1):
        if not isinstance(item, dict):
            return False, {}, f"malformed undefined_forward_refs row #{idx}"
        quote = str(item.get("quote") or "").strip()
        if not quote:
            continue
        imp = str(item.get("impact") or "friction").strip().lower()
        undefs.append({
            "location": str(item.get("location") or "Intro").strip()[:48], "quote": quote[:120],
            "why_confusing": str(item.get("why_confusing") or "").strip()[:160],
            "impact": imp if imp in _FRONT_IMPACTS else "friction",
        })

    evicts: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_e, 1):
        if not isinstance(item, dict):
            return False, {}, f"malformed page1_evictions row #{idx}"
        quote = str(item.get("quote") or "").strip()
        if not quote:
            continue
        dest = str(item.get("evict_to") or "method").strip().lower()
        evicts.append({
            "location": str(item.get("location") or "Intro").strip()[:48], "quote": quote[:120],
            "evict_to": dest if dest in _EVICT_TARGETS else "method",
            "reason": str(item.get("reason") or "").strip()[:160],
        })

    zips: list[dict[str, Any]] = []
    for item in raw_z:
        if not isinstance(item, dict):
            continue
        try:
            jc = max(1, int(item.get("job_count") or 3))
        except (TypeError, ValueError):
            jc = 3
        zips.append({
            "location": str(item.get("location") or "Intro").strip()[:48],
            "job_count": jc, "summary": str(item.get("summary") or "").strip()[:160],
        })

    four_beat: dict[str, Any] = {}
    raw_fb = parsed.get("four_beat_funnel")
    if isinstance(raw_fb, dict):
        raw_mb = raw_fb.get("missing_beats")
        mb_list = [str(x).strip()[:40] for x in raw_mb if str(x).strip()] if isinstance(raw_mb, list) else []
        mb_low = {x.lower() for x in mb_list}
        four_beat = {f"{b}_clear": bool(raw_fb[f"{b}_clear"]) if f"{b}_clear" in raw_fb else (b not in mb_low) for b in _FOUR_BEATS}
        for b in _FOUR_BEATS:
            if not four_beat[f"{b}_clear"] and b not in mb_low:
                mb_list.append(b)
                mb_low.add(b)
        four_beat["missing_beats"] = mb_list

    causal_nodes: list[dict[str, Any]] = []
    for item in (parsed.get("causal_nodes") if isinstance(parsed.get("causal_nodes"), list) else []):
        if not isinstance(item, dict) or not str(item.get("quote") or "").strip():
            continue
        knd, st = str(item.get("kind") or "process").strip().lower(), str(item.get("status") or "deferred").strip().lower()
        causal_nodes.append({
            "location": str(item.get("location") or "Intro").strip()[:48],
            "kind": knd if knd in _CAUSAL_KINDS else "process", "quote": str(item["quote"]).strip()[:120],
            "status": st if st in _CAUSAL_STATUSES else "deferred",
            "reader_question": str(item.get("reader_question") or "").strip()[:160],
        })

    rhet_moves: list[dict[str, Any]] = []
    for item in (parsed.get("rhetorical_moves") if isinstance(parsed.get("rhetorical_moves"), list) else []):
        if isinstance(item, dict):
            mv = str(item.get("move") or "other").strip().lower()
            rhet_moves.append({
                "location": str(item.get("location") or "Intro").strip()[:48],
                "move": mv if mv in _RHETORICAL_MOVES else "other", "summary": str(item.get("summary") or "").strip()[:140],
            })
        elif isinstance(item, str) and item.strip():
            rhet_moves.append({"location": "Intro", "move": "other", "summary": item.strip()[:140]})

    lab_tells = [
        {
            "location": str(it.get("location") or "Intro").strip()[:48], "quote": str(it["quote"]).strip()[:120],
            "why_lab_report": str(it.get("why_lab_report") or "").strip()[:160],
        }
        for it in (parsed.get("lab_report_tells") if isinstance(parsed.get("lab_report_tells"), list) else [])
        if isinstance(it, dict) and str(it.get("quote") or "").strip()
    ]

    return True, {
        "verdict": verdict, "four_beat_funnel": four_beat, "undefined_forward_refs": undefs,
        "page1_evictions": evicts, "zip_paragraphs": zips, "causal_nodes": causal_nodes,
        "rhetorical_moves": rhet_moves, "open_question_peak": str(parsed.get("open_question_peak") or "").strip()[:220],
        "lab_report_tells": lab_tells,
    }, ""


def _collect_challenge_candidates(pass1: dict[str, Any]) -> list[dict[str, Any]]:
    cands: list[dict[str, Any]] = []
    specs = (
        ("undefined_forward_refs", "U", "undefined_forward_ref", "quote", lambda r: f"{r.get('impact', 'friction')}: {r.get('why_confusing', '')}"),
        ("page1_evictions", "E", "page1_eviction", "quote", lambda r: f"evict->{r.get('evict_to', 'method')}: {r.get('reason', '')}"),
        ("zip_paragraphs", "Z", "zip_paragraph", "summary", lambda r: f"job_count={r.get('job_count', 3)}"),
        ("lab_report_tells", "L", "lab_report_tell", "quote", lambda r: str(r.get("why_lab_report") or "")),
    )
    for key, pfx, cat, qk, detail_fn in specs:
        for idx, row in enumerate(pass1.get(key) or [], 1):
            cands.append({
                "id": f"{pfx}{idx}", "category": cat, "location": row.get("location", "Intro"),
                "quote": row.get(qk, ""), "detail": detail_fn(row),
            })
    return cands


def build_front_challenge_prompt(full_text: str, pass1: dict[str, Any], *, focus: str = "") -> str:
    """Build Pass 2 Independent Adversarial Challenger prompt to refute false positives against the full body."""
    cue = f"Author priority focus: {focus}\n" if focus else ""
    cands = _collect_challenge_candidates(pass1)
    verdict = pass1.get("verdict") if isinstance(pass1.get("verdict"), dict) else {}
    cand_json = json.dumps(
        {"zip_archive_risk": verdict.get("zip_archive_risk", "low"), "candidates": cands},
        ensure_ascii=False,
        indent=2,
    )
    return (
        "ADVERSARIAL FRONT-READ CHALLENGER (PASS 2 — FULL-PAPER REFUTATION AUDIT).\n"
        "You have the FULL MAIN BODY and Pass 1 cold-read candidate flags. Actively attempt to REFUTE every "
        "false positive so authors are never harassed by cries of wolf, while confirming genuine cold-read blockers.\n"
        "Valid refutation grounds (refute ONLY when textual evidence proves one of these 5 grounds):\n"
        "1. `defined_earlier`: The symbol, loop, or term WAS clearly introduced in preceding Abstract/Intro text.\n"
        "2. `standard_background`: Mainstream ML/CS concept or benchmark adjacent-field readers already know.\n"
        "3. `standard_4beat_convention`: Standard 4-beat outsider funnel (`1. Importance -> 2. Prior Landscape -> "
        "3. Concrete Pain Point -> 4. What We Solve`) — GOOD for outsiders, NEVER an AI template or zip defect.\n"
        "4. `legitimate_deferred_preview`: Self-contained high-level preview cleanly deferred to Method/Experiments. "
        "CRITICAL NON-EXCUSE: NEVER use Ground 4 to refute a missing grammatical subject/owner (e.g. '<model property> "
        "on <Dataset>' omitting 'of <model> trained') or an orphan internal contrast modifier ('Whole-network', "
        "'single-route') on Pages 1-2 — later setup sections cannot repair a sentence that already stalls linear "
        "reading on Page 1.\n"
        "5. `claim_distortion_risk`: Removing/evicting this phrase would drop a load-bearing qualifier or distort "
        "the paper's core scientific claim.\n"
        "For every CONFIRMED issue, set `requires_human_commitment`: `false` if AI can fix exposition/ordering "
        "without altering scientific claims, or `true` ONLY if fixing requires changing a scientific claim, scope, "
        "baseline, or experimental commitment.\n"
        f"{cue}Return STRICT JSON only (escape LaTeX backslashes as \\\\):\n"
        '{"challenge_verdict": {"false_positives_found": 0, '
        '"zip_archive_risk_override": "keep|low|medium|high", "summary": "1-sentence audit summary"}, '
        '"decisions": [{"id": "U1", "quote": "exact candidate quote", "verdict": "confirm|refute", '
        '"ground": "defined_earlier|standard_background|standard_4beat_convention|'
        'legitimate_deferred_preview|claim_distortion_risk|none", '
        '"requires_human_commitment": false, "reason": "<=24 words"}]}\n\n'
        f"--- PASS 1 CANDIDATE FLAGS ---\n{cand_json}\n--- END CANDIDATES ---\n\n"
        f"--- FULL MAIN PAPER (FOR VERIFICATION ONLY) ---\n{(full_text or '')[:65_000]}\n--- END MAIN PAPER ---"
    )


def validate_challenge_payload(parsed: Any) -> tuple[bool, dict[str, Any], str]:
    if not isinstance(parsed, dict):
        return False, {}, "challenge response is not a JSON object"
    raw_dec = parsed.get("decisions")
    if not isinstance(raw_dec, list):
        return False, {}, "missing or non-list `decisions` in challenge response"
    raw_cv = parsed.get("challenge_verdict")
    if raw_cv is not None and not isinstance(raw_cv, dict):
        return False, {}, "challenge_verdict must be an object"
    cv = raw_cv if isinstance(raw_cv, dict) else {}
    ovr = str(cv.get("zip_archive_risk_override") or "keep").strip().lower()
    if ovr not in ("keep", "low", "medium", "high"):
        ovr = "keep"

    decisions: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_dec, 1):
        if not isinstance(item, dict):
            return False, {}, f"malformed challenge decision #{idx}"
        vd = str(item.get("verdict") or "").strip().lower()
        if vd not in _CHALLENGE_VERDICTS:
            return False, {}, f"challenge decision #{idx} invalid verdict {vd!r}"
        cid = str(item.get("id") or "").strip().upper()
        quote = str(item.get("quote") or "").strip()[:120]
        if not (cid or quote):
            return False, {}, f"challenge decision #{idx} missing id and quote"
        gnd = str(item.get("ground") or "none").strip().lower()
        if vd == "refute" and gnd not in CHALLENGE_GROUNDS:
            vd, gnd = "confirm", "none"
        decisions.append({
            "id": cid, "quote": quote, "verdict": vd, "ground": gnd if gnd in CHALLENGE_GROUNDS else "none",
            "requires_human_commitment": bool(item.get("requires_human_commitment", False)),
            "reason": str(item.get("reason") or "").strip()[:180],
        })

    return True, {
        "verdict": {
            "zip_archive_risk_override": ovr, "summary": str(cv.get("summary") or "").strip()[:200],
            "false_positives_found": sum(1 for d in decisions if d["verdict"] == "refute"),
        },
        "decisions": decisions,
    }, ""


def _apply_challenge_decisions(pass1: dict[str, Any], ch_clean: dict[str, Any]) -> dict[str, Any]:
    decs = ch_clean["decisions"]
    by_id = {d["id"]: d for d in decs if d["id"]}
    by_quote = {" ".join(d["quote"].lower().split()): d for d in decs if d["quote"]}
    dropped: list[dict[str, Any]] = []
    confirmed_cnt = 0

    def _filter_bucket(rows: list[dict[str, Any]], pfx: str, cat: str, qk: str = "quote") -> list[dict[str, Any]]:
        nonlocal confirmed_cnt
        kept: list[dict[str, Any]] = []
        for idx, row in enumerate(rows, 1):
            cid, q_val = f"{pfx}{idx}", str(row.get(qk) or "")
            dec = by_id.get(cid) or by_quote.get(" ".join(q_val.lower().split()))
            if dec and dec["verdict"] == "refute" and dec["ground"] in CHALLENGE_GROUNDS:
                dropped.append({
                    "id": cid, "category": cat, "location": str(row.get("location") or "Intro"),
                    "quote": q_val[:120], "ground": dec["ground"], "reason": dec["reason"],
                })
                continue
            item = dict(row)
            if dec:
                confirmed_cnt += 1
                item["requires_human_commitment"] = bool(dec["requires_human_commitment"])
                item["challenge_status"] = "confirmed"
                if dec["reason"]:
                    item["challenge_reason"] = dec["reason"]
            else:
                item.setdefault("requires_human_commitment", False)
            kept.append(item)
        return kept

    orig_zips = list(pass1.get("zip_paragraphs") or [])
    undefs = _filter_bucket(list(pass1.get("undefined_forward_refs") or []), "U", "undefined_forward_ref")
    evicts = _filter_bucket(list(pass1.get("page1_evictions") or []), "E", "page1_eviction")
    zips = _filter_bucket(orig_zips, "Z", "zip_paragraph", qk="summary")
    labs = _filter_bucket(list(pass1.get("lab_report_tells") or []), "L", "lab_report_tell")

    verdict = dict(pass1.get("verdict") or {})
    ovr = ch_clean["verdict"]["zip_archive_risk_override"]
    if ovr in _ZIP_RISKS:
        verdict["zip_archive_risk"] = ovr
    elif orig_zips and not zips and verdict.get("zip_archive_risk") in ("medium", "high"):
        verdict["zip_archive_risk"] = "low"
    blk = sum(1 for u in undefs if u.get("impact") == "block") + (1 if verdict.get("zip_archive_risk") == "high" else 0)
    if blk == 0 and dropped:
        verdict["readable_cold"] = True
    return {
        "verdict": verdict, "undefined_forward_refs": undefs, "page1_evictions": evicts, "zip_paragraphs": zips,
        "lab_report_tells": labs, "dropped_false_positives": dropped, "dropped_count": len(dropped),
        "confirmed_count": confirmed_cnt, "blocking_count": blk, "eviction_count": len(evicts),
    }


def run_front_challenge_call(
    rp_mod: Any, full_text: str, pass1: dict[str, Any], *, iso_dir: Path, out_dir: Path, model: str,
    effort: str, focus: str, timeout: int, idle_timeout: Any, runner=None,
) -> dict[str, Any]:
    """Execute Pass 2 Adversarial Challenger to refute Pass 1 false positives (graceful fallback on mismatch)."""
    chal_cwd = iso_dir / "_front_challenge"
    chal_cwd.mkdir(parents=True, exist_ok=True)
    ok, parsed, raw, actual_mdl, diag = rp_mod._call_reviewer_json(
        build_front_challenge_prompt(full_text, pass1, focus=focus), cwd=chal_cwd, model=model, effort=effort,
        out_file=out_dir / "front_challenge_raw.json", timeout=timeout, idle_timeout=idle_timeout, runner=runner,
    )
    vok, ch_clean, verr = (
        validate_challenge_payload(parsed) if ok else (False, {}, diag or (raw or "front challenge failed")[:240])
    )
    if not (ok and vok):
        return {
            "challenged": False, "status": "skipped", "error": verr, "model_used": actual_mdl,
            "dropped_count": 0, "confirmed_count": 0, "dropped_false_positives": [], "summary": "",
        }
    return {
        "challenged": True, "status": "completed", "model_used": actual_mdl,
        "summary": ch_clean["verdict"]["summary"], **_apply_challenge_decisions(pass1, ch_clean),
    }


def run_front_read_call(
    rp_mod: Any, front_text: str, *, iso_dir: Path, out_dir: Path, model: str, effort: str, focus: str,
    timeout: int, idle_timeout: Any, runner=None, full_text: str = "", enable_challenge: bool = True,
) -> dict[str, Any]:
    """Execute isolated Pass 1 zero-lookahead cold-read + conditional Pass 2 Adversarial Challenger."""
    front_cwd = iso_dir / "_front"
    front_cwd.mkdir(parents=True, exist_ok=True)
    ok, parsed, raw, actual_mdl, diag = rp_mod._call_reviewer_json(
        build_front_read_prompt(front_text, focus=focus), cwd=front_cwd, model=model, effort=effort,
        out_file=out_dir / "front_read_raw.json", timeout=timeout, idle_timeout=idle_timeout, runner=runner,
    )
    vok, clean, verr = (
        validate_front_read_payload(parsed) if ok else (False, {}, diag or (raw or "front cold-read failed")[:240])
    )
    if not (ok and vok):
        return {
            "ok": False, "error": verr, "model_used": actual_mdl, "front_chars": len(front_text), "verdict": {},
            "four_beat_funnel": {}, "undefined_forward_refs": [], "page1_evictions": [], "zip_paragraphs": [],
            "causal_nodes": [], "rhetorical_moves": [], "open_question_peak": "", "lab_report_tells": [],
            "dropped_false_positives": [], "challenge": {"challenged": False, "status": "skipped", "dropped_count": 0},
            "blocking_count": 0, "eviction_count": 0,
        }

    verdict, undefs, evicts = clean["verdict"], clean["undefined_forward_refs"], clean["page1_evictions"]
    zips, labs = clean["zip_paragraphs"], clean["lab_report_tells"]
    blk = sum(1 for u in undefs if u["impact"] == "block") + (1 if verdict["zip_archive_risk"] == "high" else 0)
    ev_cnt, dropped_fps = len(evicts), []
    needs_challenge = blk > 0 or verdict["zip_archive_risk"] in ("medium", "high") or bool(labs)
    if not enable_challenge:
        chal_meta: dict[str, Any] = {"challenged": False, "status": "disabled", "dropped_count": 0}
    elif not needs_challenge:
        chal_meta = {"challenged": False, "status": "not_needed", "dropped_count": 0}
    elif not (full_text or "").strip():
        chal_meta = {"challenged": False, "status": "skipped", "dropped_count": 0}
    else:
        ch_res = run_front_challenge_call(
            rp_mod, full_text, clean, iso_dir=iso_dir, out_dir=out_dir, model=model,
            effort=effort, focus=focus, timeout=timeout, idle_timeout=idle_timeout, runner=runner,
        )
        if ch_res.get("challenged"):
            verdict, undefs, evicts = ch_res["verdict"], ch_res["undefined_forward_refs"], ch_res["page1_evictions"]
            zips, labs, dropped_fps = ch_res["zip_paragraphs"], ch_res["lab_report_tells"], ch_res["dropped_false_positives"]
            blk, ev_cnt = int(ch_res["blocking_count"]), int(ch_res["eviction_count"])
            chal_meta = {
                "challenged": True, "status": "completed", "model_used": ch_res.get("model_used", ""),
                "dropped_count": len(dropped_fps), "confirmed_count": int(ch_res.get("confirmed_count") or 0),
                "summary": str(ch_res.get("summary") or ""),
            }
        else:
            chal_meta = {
                "challenged": False, "status": "skipped", "dropped_count": 0,
                **({"error": ch_res["error"]} if ch_res.get("error") else {}),
            }

    return {
        "ok": True, "model_used": actual_mdl, "front_chars": len(front_text), "verdict": verdict,
        "four_beat_funnel": clean["four_beat_funnel"], "undefined_forward_refs": undefs, "page1_evictions": evicts,
        "zip_paragraphs": zips, "causal_nodes": clean["causal_nodes"], "rhetorical_moves": clean["rhetorical_moves"],
        "open_question_peak": clean["open_question_peak"], "lab_report_tells": labs,
        "dropped_false_positives": dropped_fps, "challenge": chal_meta, "blocking_count": blk, "eviction_count": ev_cnt,
    }


def format_outline_compact(payload: dict[str, Any], *, out_dir: Path | None = None) -> str:
    """Render a <=20 physical-line 30-second structural + zero-lookahead front-read X-ray digest."""
    ok_lbl = "PASS" if payload.get("ok", True) else "FAIL"
    comp_s = "" if payload.get("complete", payload.get("ok", True)) else " INCOMPLETE"
    ro = payload.get("reverse_outline") or []
    cm = payload.get("claim_evidence_matrix") or []
    ca = payload.get("claim_audit") if isinstance(payload.get("claim_audit"), dict) else {}
    fr = payload.get("front_read") if isinstance(payload.get("front_read"), dict) else {}
    f_blk = int(payload.get("front_blocking_count") or 0)
    f_ev = int(payload.get("front_eviction_count") or 0)
    ch_drop = int((fr.get("challenge") or {}).get("dropped_count") or 0) if isinstance(fr.get("challenge"), dict) else 0
    f_hdr = f" front_block={f_blk} front_evict={f_ev}" + (f" chal_drop={ch_drop}" if ch_drop else "") if fr else ""
    lines = [
        f"OUTLINE_DIGEST [{ok_lbl}{comp_s}] paras={len(ro)} flagged={payload.get('flagged_paragraphs', 0)} "
        f"claims={len(cm)} drifted={payload.get('drifted_claim_count', 0)} "
        f"unsupported={payload.get('unsupported_claim_count', 0)} prior_art={payload.get('prior_art_count', 0)}{f_hdr}"
    ]
    if ca.get("drifted_claim_ids"):
        lines.append(f"  CLAIM_DRIFT: {ca['drifted_claim_ids']}")
    if ca.get("missing_claim_ids"):
        lines.append(f"  CLAIMS_OMITTED: {ca['missing_claim_ids']}")
    if int(payload.get("lock_breach_count") or 0) > 0:
        lines.append(f"  LOCK_BREACH={int(payload['lock_breach_count'])}")
    ov = payload.get("verdict") if isinstance(payload.get("verdict"), dict) else {}
    if ov.get("top_structural_defect"):
        lines.append(f"  TOP_DEFECT: {str(ov['top_structural_defect'])[:150]}")
    if ov.get("laundering_risk") in ("medium", "high"):
        lines.append(f"  LAUNDERING_RISK={ov['laundering_risk']} (polished text hides evidence/qualifier gap)")
    fv = fr.get("verdict") if isinstance(fr.get("verdict"), dict) else {}
    if fv.get("zip_archive_risk") in ("medium", "high"):
        lines.append(f"  FRONT_ZIP_RISK={fv['zip_archive_risk']}: {str(fv.get('top_front_friction') or '')[:120]}")
    for u in (fr.get("undefined_forward_refs") or [])[:2]:
        lines.append(f"  [FRONT/undef/{u.get('impact', 'block')}] {u.get('location', '?')}: {u.get('quote', '')[:50]} — {u.get('why_confusing', '')[:65]}")
    for e in (fr.get("page1_evictions") or [])[:2]:
        lines.append(f"  [FRONT/evict->{e.get('evict_to', 'method')}] {e.get('location', '?')}: {e.get('quote', '')[:60]}")
    for row in [r for r in ro if isinstance(r, dict) and r.get("flag") != "ok"][:4]:
        lines.append(
            f"  [OUTLINE/{row['flag']}] {row['section']}§P{row['para']}: {row['actual_argument'][:90]} -> {row['bridge_to_next'][:40]}"
        )
    for crow in (ca.get("unsupported_claims") or [])[:3]:
        lines.append(
            f"  [CLAIM/{crow['verdict']}/{crow['grounding']}] {crow['claim_id']} ({crow['location']}): {crow['proposition'][:90]}"
        )
    footer = f"FULL_REPORT: {out_dir}" if out_dir is not None else None
    phys = [ln for row in lines for ln in (row.splitlines() or [""])][: (19 if footer else 20)]
    if footer:
        phys.append(footer)
    return "\n".join(phys[:20]) + "\n"


def _norm_grounding(raw: Any, default: str = "G2") -> str:
    s = str(raw or "").strip().upper()
    return s if s in GROUNDING_RANK else default


def _norm_qualifiers(raw: Any) -> dict[str, str]:
    d = raw if isinstance(raw, dict) else {}
    return {
        "scope": str(d.get("scope") or "").strip(),
        "quantity": str(d.get("quantity") or "").strip(),
        "comparison_baseline": str(d.get("comparison_baseline") or "").strip(),
        "condition": str(d.get("condition") or "").strip(),
    }


def build_outline_prompt(
    main_text: str,
    *,
    ledger_text: str = "",
    claims_text: str = "",
    prior_art_text: str = "",
    focus: str = "",
) -> str:
    """Single-call 30-second Reverse Outline + Freeze-the-Claim Matrix audit prompt."""
    cue = f"Author priority focus: {focus}\n" if focus else ""
    extra = "\n\n".join(b for b in (prior_art_text, ledger_text, claims_text) if b)
    extra_blk = f"{extra}\n\n" if extra else ""
    return (
        "You are a Developmental Editor building a 30-second structural X-ray BEFORE any prose is rewritten.\n"
        "ANTI-PAPER-LAUNDERING & CALIBRATION RULES:\n"
        "- Ignore cosmetic fluency; judge structural flow, missing causal bridges, claim-evidence grounding "
        "(G0=ungrounded/contradicted, G1=narrative assertion only, G2=citation or qualitative argument, "
        "G3=anchored to an explicit table, figure, ablation, or equation/derivation in the paper, "
        "G4=multi-seed CI/provenance or formal proof), and qualifier preservation.\n"
        "- BACKGROUND EXEMPTION (DO NOT CRY WOLF): Do NOT flag well-known textbook/field facts (e.g. quadratic full "
        "attention memory, downsampling blurring 1-pixel structures) as unsupported G0 claims; audit ONLY the paper's "
        "own contribution, comparison, and mechanism claims.\n"
        "- QUALIFIER DRIFT DEFINITION: Mark `qualifier_drifted` ONLY when the manuscript contradicts, silently drops, "
        "or over-generalizes a frozen `CLM-NNN` qualifier (scope, baseline, condition, quantity) or omits a required "
        "causal bridge. When a frozen `CLM-NNN` retains its qualifiers AND is backed by an explicit equation/table/ablation "
        "matching its recorded grounding floor, mark it `supported`.\n"
        "Produce TWO concise tables in STRICT JSON:\n"
        "  1. `reverse_outline`: ONE row per blank-line-separated LaTeX paragraph (<= 25 rows; NEVER split single "
        "sentences inside the same paragraph into separate rows), stating what the paragraph ACTUALLY argues (<=20 words), "
        "its logical bridge to the next paragraph (or `MISSING` if a genuine logic step is missing), and `flag` "
        "(`ok|missing_bridge|redundant|misplaced|multi_job`). Mark `multi_job` when an Intro paragraph crams >2 distinct "
        "mechanisms or Method-level defenses.\n"
        "  2. `claim_evidence_matrix`: Include EVERY frozen `CLM-NNN` ID listed below PLUS only the 3-8 distinct core "
        "contribution/empirical claims (consolidate repeated mentions across Abstract/Intro/Conclusion into ONE row) "
        "mapped to `qualifiers` (`scope`, `quantity`, `comparison_baseline`, `condition`), `evidence_ref`, "
        "`grounding` (`G0`..`G4`), and `verdict` (`supported|qualifier_drifted|partial_evidence|unsupported`).\n"
        f"{cue}Return STRICT JSON only (escape LaTeX backslashes as \\\\):\n"
        '{"outline_verdict": {"spine_coherent": true|false, "top_structural_defect": "1-sentence diagnosis", '
        '"laundering_risk": "low|medium|high", "ready_to_rewrite_prose": true|false}, '
        '"reverse_outline": [{"section": "Intro", "para": 1, "actual_argument": "...", '
        '"bridge_to_next": "... or MISSING", "flag": "ok|missing_bridge|redundant|misplaced|multi_job"}], '
        '"claim_evidence_matrix": [{"claim_id": "CLM-001 or NEW-01", "location": "Abstract|Intro|Method|Exp|Concl", '
        '"proposition": "...", "qualifiers": {"scope": "...", "quantity": "...", '
        '"comparison_baseline": "...", "condition": "..."}, "evidence_ref": "Table 1 / Eq. (1) / MISSING", '
        '"grounding": "G0|G1|G2|G3|G4", "verdict": "supported|qualifier_drifted|partial_evidence|unsupported", '
        '"note": "1-sentence verification or gap"}]}\n\n'
        f"{extra_blk}--- FULL MAIN PAPER (APPENDIX EXCLUDED) ---\n{main_text[:65_000]}\n--- END MAIN PAPER ---"
    )


def validate_outline_payload(parsed: Any) -> tuple[bool, dict[str, Any], str]:
    if not isinstance(parsed, dict):
        return False, {}, "outline response is not a JSON object"
    ov = parsed.get("outline_verdict")
    raw_ro = parsed.get("reverse_outline")
    raw_cm = parsed.get("claim_evidence_matrix")
    if not isinstance(ov, dict) or not isinstance(raw_ro, list) or not isinstance(raw_cm, list):
        return False, {}, "missing outline_verdict, reverse_outline, or claim_evidence_matrix"

    ro_rows: list[dict[str, Any]] = []
    for idx, r in enumerate(raw_ro, 1):
        if not isinstance(r, dict):
            return False, {}, f"malformed reverse_outline row #{idx}"
        arg = str(r.get("actual_argument") or "").strip()
        if not arg:
            return False, {}, f"reverse_outline row #{idx} missing actual_argument"
        flg = str(r.get("flag") or "ok").strip().lower()
        ro_rows.append(
            {
                "section": str(r.get("section") or "?").strip(),
                "para": int(r.get("para") or idx),
                "actual_argument": arg[:180],
                "bridge_to_next": str(r.get("bridge_to_next") or "").strip()[:140],
                "flag": flg if flg in OUTLINE_FLAGS else "ok",
            }
        )

    cm_rows: list[dict[str, Any]] = []
    for idx, c in enumerate(raw_cm, 1):
        if not isinstance(c, dict):
            return False, {}, f"malformed claim_evidence_matrix row #{idx}"
        prop = str(c.get("proposition") or "").strip()
        vd = str(c.get("verdict") or "").strip().lower()
        if not prop or vd not in CLAIM_VERDICTS:
            return False, {}, f"claim_evidence_matrix row #{idx} invalid proposition or verdict"
        cm_rows.append(
            {
                "claim_id": str(c.get("claim_id") or f"NEW-{idx:02d}").strip(),
                "location": str(c.get("location") or "?").strip(),
                "proposition": prop[:220],
                "qualifiers": _norm_qualifiers(c.get("qualifiers")),
                "evidence_ref": str(c.get("evidence_ref") or "MISSING").strip()[:120],
                "grounding": _norm_grounding(c.get("grounding"), "G0"),
                "verdict": vd,
                "note": str(c.get("note") or "").strip()[:200],
            }
        )
    return True, {"verdict": ov, "reverse_outline": ro_rows, "claim_evidence_matrix": cm_rows}, ""


def _extract_captions(tex: str) -> list[str]:
    """Extract balanced-brace \\caption{...} bodies from float blocks (e.g., Page-1 Figure 1 captions)."""
    out: list[str] = []
    for m in re.finditer(r"\\caption(?:\[[^\]]*\])?\{", tex or ""):
        i, depth = m.end(), 1
        while i < len(tex) and depth > 0:
            ch = tex[i]
            if ch == "\\" and i + 1 < len(tex):
                i += 2
                continue
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
            i += 1
        if depth == 0:
            body = tex[m.end() : i - 1].strip()
            if body:
                out.append(body)
    return out


def check_front_door_readability(main_body: str, emit: Any, *, latex_to_text_fn: Any) -> None:
    """0-token Page-1 guard: dangling symbols, compressed zip-archives, subject ellipsis, and orphan contrast words."""
    abs_m = _ABS_BLOCK_RE.search(main_body)
    abs_txt = abs_m.group(1) if abs_m else ""
    intro_m = _INTRO_SEC_RE.search(main_body)
    intro_txt = ""
    if intro_m:
        tail = main_body[intro_m.end() :]
        nxt = _ANY_SEC_RE.search(tail)
        intro_txt = tail[: nxt.start()] if nxt else tail
    if not (abs_txt or intro_txt):
        return

    front_clean = _FLOAT_BLOCK_RE.sub(" ", _TAB_BLOCK_RE.sub(" ", f"{abs_txt}\n\n{intro_txt}"))
    front_caps = _extract_captions(intro_txt)
    front_plain_all = latex_to_text_fn(front_clean + ("\n\n" + "\n\n".join(front_caps) if front_caps else ""))
    ellip_hits: list[str] = []
    for em in _PAGE1_INTERNAL_PROP_RE.finditer(front_plain_all):
        if em.group(2) in _PAGE1_NON_DATASET_ON:
            continue
        before = front_plain_all[max(0, em.start() - 48) : em.start()]
        if _PAGE1_PROP_OWNER_BEFORE_RE.search(before):
            continue
        ellip_hits.append(em.group(0).strip())
    if ellip_hits:
        emit(
            "PAGE1-SUBJECT-ELLIPSIS",
            f"Abstract/Intro/Fig.1 compresses grammatical owner ({'; '.join(dict.fromkeys(ellip_hits[:3]))}); "
            "name the model/network explicitly (e.g., '<property> of <model/networks> trained on <Dataset>')",
        )
    orphan_hits: list[str] = []
    for mod_re, foil_re, desc in _PAGE1_ORPHAN_CONTRAST_SPECS:
        om = mod_re.search(front_plain_all)
        if om and not foil_re.search(front_plain_all[: om.start() + 140]):
            orphan_hits.append(desc)
    if orphan_hits:
        emit(
            "PAGE1-ORPHAN-CONTRAST",
            f"Abstract/Intro/Fig.1 uses insider contrast modifier without its foil ({'; '.join(orphan_hits[:3])}); "
            "use plain wording or introduce the contrast pair first",
        )
    dangling: list[str] = []
    for bm in _BIGO_MATH_RE.finditer(front_clean):
        inner = _BIGO_CMD_RE.sub(" ", bm.group(1))
        prev_txt = front_clean[: bm.start()]
        after_txt = front_clean[bm.end() : bm.end() + 90]
        ctx_win = front_clean[max(0, bm.start() - 120) : bm.end() + 90]
        for v in dict.fromkeys(re.findall(r"(?<![A-Za-z])([A-Za-z])(?![A-Za-z])", inner)):
            if v in ("a", "I", "e", "i", "o", "O"):
                continue
            if v in ("n", "N", "L") and _BIGO_IMPLICIT_CTX_RE.search(ctx_win):
                continue
            if re.search(rf"(?<![A-Za-z\\]){re.escape(v)}(?![A-Za-z])", prev_txt):
                continue
            if re.search(rf"\b(?:where|with)\s+\$?{re.escape(v)}\$?\b", after_txt, re.I):
                continue
            dangling.append(f"{v} in {bm.group(0).strip()}")
    if dangling:
        emit(
            "INTRO-DANGLING-SYMBOL",
            f"Abstract/Intro uses unbound symbol(s) ({'; '.join(dangling[:4])}); define before use or move complexity bounds to §Method",
        )

    if not intro_txt:
        return
    intro_prose = re.sub(
        r"\\begin\{(?:itemize|enumerate)\}.*?\\end\{(?:itemize|enumerate)\}",
        " ",
        _FLOAT_BLOCK_RE.sub(" ", intro_txt),
        flags=re.S,
    )
    for idx, raw_p in enumerate(re.split(r"\n\s*\n", intro_prose), 1):
        p = raw_p.strip()
        if len(p) < 120 or p.startswith("\\begin{"):
            continue
        plain_p = latex_to_text_fn(p)
        words = len(re.findall(r"[A-Za-z]{2,}", plain_p))
        if words < 45:
            continue
        pm_cnt = len(_INTRO_PREMATURE_MATH_RE.findall(p))
        p_no_ref = re.sub(r"\\(?:ref|cref|Cref|autoref|eqref)\{[^}]+\}", "REF", p)
        parens = [
            m.group(1).strip()
            for m in _PAGE1_PAREN_RE.finditer(p_no_ref)
            if not _INTRO_BENIGN_PAREN_RE.search(m.group(1).strip())
            and not _INTRO_PURE_CITE_PAREN_RE.fullmatch(m.group(1).strip())
        ]
        zip_hits = sum(1 for pat in _INTRO_ZIP_PATTERNS if pat.search(p))
        is_zip = (
            (pm_cnt >= 2 and (len(parens) >= 1 or zip_hits >= 1))
            or (words >= 115 and zip_hits >= 2 and (pm_cnt >= 1 or len(parens) >= 1))
            or (len(parens) >= 3 and words >= 100)
        )
        if is_zip:
            emit(
                "INTRO-ZIP-ARCHIVE",
                f"Intro P{idx} ({words}w) packs premature Method/rebuttal details "
                f"(math={pm_cnt}, parens={len(parens)}, template={zip_hits}); keep Intro to plain visual intuition "
                "and evict complexity/norm/prior-variant defenses to §Method/§Ablation",
            )


def page1_density(text: str, *, strip_cites_fn: Any) -> tuple[int, int]:
    """Count inline math spans & explanatory parentheticals inside Abstract + Section 1 (for PAGE1-CREEP)."""
    secs = list(_ANY_SEC_RE.finditer(text))
    cut = len(text)
    if len(secs) >= 2:
        cut = secs[1].start()
    elif len(secs) == 1 and not re.search(r"intro|引言", secs[0].group(1), re.I):
        cut = secs[0].start()
    front = _TAB_BLOCK_RE.sub(" ", _MATH_BLOCK_RE.sub(" ", text[:cut]))
    m_cnt = sum(1 for m in _PAGE1_INLINE_MATH_RE.finditer(front) if not _PAGE1_BENIGN_MATH_RE.fullmatch(m.group(1)))
    f_no_cite = strip_cites_fn(front, "")
    p_cnt = sum(1 for m in _PAGE1_PAREN_RE.finditer(f_no_cite) if not _INTRO_BENIGN_PAREN_RE.search(m.group(1).strip()))
    return m_cnt, p_cnt


def load_advisor_spine(advisor_path: Path | None, option_idx: int = 1) -> dict[str, Any] | None:
    if advisor_path is None:
        return None
    raw = json.loads(advisor_path.expanduser().resolve(strict=True).read_text(encoding="utf-8-sig"))
    adv = raw.get("advisor") if isinstance(raw.get("advisor"), dict) and raw.get("advisor") else raw
    if not isinstance(adv, dict):
        raise ValueError(f"invalid advisor JSON: {advisor_path}")
    opts = adv.get("reframe_options") if isinstance(adv.get("reframe_options"), list) else []
    picked = opts[max(0, min(option_idx - 1, len(opts) - 1))] if opts else {}
    man = adv.get("amputation_manifest") if isinstance(adv.get("amputation_manifest"), dict) else {}
    return {
        "verdict": str(raw.get("consensus_verdict") or adv.get("patch_verdict") or ""),
        "coffee_test": str((adv.get("human_reader_verdict") or {}).get("coffee_test_one_liner") or ""),
        "option_label": str(picked.get("label") or ""),
        "proposed_title": str(picked.get("proposed_title") or ""),
        "opening_hook_2sent": str(picked.get("opening_hook_2sent") or ""),
        "one_line_spine": str(picked.get("one_line_spine") or ""),
        "safe_cuts": list(man.get("safe_story_stage_cuts") or []),
        "preserved_failure_regimes": list(man.get("preserved_failure_regimes") or []),
    }


def init_paper_basis(paper_dir: Path, *, venue: str = "icml", force: bool = False) -> dict[str, Any]:
    """Scaffold `.rds/paper_basis.json` (2-paper Venue Caliper + auto-seeded Constant Provenance Ledger)."""
    pdir = paper_dir.expanduser().resolve()
    pdir = pdir.parent if pdir.is_file() else pdir
    dest = pdir / ".rds" / "paper_basis.json"
    if dest.exists() and not force:
        return {"ok": True, "created": False, "path": str(dest), "note": "existing paper_basis.json preserved"}

    prov_seed: list[dict[str, str]] = []
    seen_names: set[str] = set()
    cands = (
        pdir / "results" / "number_provenance.json",
        pdir / "number_provenance.json",
        pdir.parent / "RESULTS.json",
        pdir / "RESULTS.json",
    )
    for cand in cands:
        if not cand.is_file():
            continue
        try:
            obj = json.loads(cand.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        rows = obj if isinstance(obj, list) else (obj.get("entries") if isinstance(obj, dict) and isinstance(obj.get("entries"), list) else [])
        for r in rows[:20]:
            if not isinstance(r, dict):
                continue
            nm = str(r.get("metric") or r.get("name") or r.get("id") or "").strip()
            val = str(r.get("value") if r.get("value") is not None else "").strip()
            if nm and nm not in seen_names:
                seen_names.add(nm)
                prov_seed.append({
                    "name": nm,
                    "value": val,
                    "role": "measured_result",
                    "rationale_kind": "measured",
                    "source": str(r.get("source") or cand.name),
                    "status": "verified",
                })
    if not prov_seed:
        prov_seed.append({
            "name": "example_design_constant",
            "value": "",
            "role": "architecture_or_budget",
            "rationale_kind": "unresolved",
            "source": "",
            "status": "unresolved",
        })

    anchor_tmpl = {
        "title": "",
        "year": "",
        "source": "",
        "intro_share": "",
        "first_contrib_page": "",
        "method_exp_ratio": "",
        "fig_page_share": "",
        "setup_style": "",
    }
    payload: dict[str, Any] = {
        "schema": "rds-paper-basis/v1",
        "venue_caliper": {"venue": venue.upper(), "reference_only_not_hard_quota": True, "anchors": [dict(anchor_tmpl), dict(anchor_tmpl)]},
        "provenance_rule": (
            "Config proves WHAT value was used, not WHY; without an ablation or prior citation, "
            "label as fixed_implementation_setting and never fabricate optimality rationales."
        ),
        "provenance": prov_seed,
    }
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"ok": True, "created": True, "path": str(dest), "seeded_provenance": len(prov_seed)}
