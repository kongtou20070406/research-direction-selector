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
    """Build strict zero-lookahead Pages 1-2 cold-read prompt (catches undefined refs & Page-1 zip-archives)."""
    cue = f"Author priority focus: {focus}\n" if focus else ""
    return (
        "ZERO-LOOKAHEAD FRONT-DOOR COLD READ (PAGES 1-2 ONLY — NO METHOD/EXPERIMENTS ACCESS).\n"
        "You are an intelligent outsider researcher from an adjacent area reading ONLY Title, Abstract, and "
        "Section 1 for the very first time. You CANNOT peek ahead into Method or Experiments.\n"
        "STANDARD-BACKGROUND EXEMPTION: Do NOT flag mainstream textbook concepts (Transformer, ViT, CNN, "
        "ResNet, U-Net, LayerNorm/RMSNorm, RoPE, Softmax, AdamW, FLOPs, F1, ImageNet, MMLU) as undefined.\n"
        "Audit strictly these 3 human-readability failure modes (return empty lists if clean):\n"
        "1. `undefined_forward_refs`: EVERY symbol, term, step reference, or comparative foil used in Abstract/Intro "
        "that cannot be understood from strictly preceding sentences alone (e.g. 'before the final step' when no "
        "multi-step loop was introduced, dangling variable 'm' in O(m log m), internal sub-step names like "
        "'damping and readout', or unintroduced baseline strawmen like 'hard RMS'). Mark `impact: block` when a "
        "cold reader cannot picture the mechanism without reading Section 2.\n"
        "2. `page1_evictions`: EVERY Method/Ablation/Rebuttal patch prematurely crammed into Abstract or Section 1 "
        "(complexity/FFT formulas, 'without retraining' defenses, norm inequalities like l_1 < 1, prior-variant "
        "parenthetical citations, ablation foreshadowing) with exact `evict_to` (`method|ablation|setup|limitations|appendix`).\n"
        "3. `zip_paragraphs`: Any Section 1 paragraph packing >2 distinct conceptual jobs or squeezed into a dense "
        "LLM template ('First, ... Second, ... raises a second challenge ... resolves both by ...').\n"
        f"{cue}Return STRICT JSON only (escape LaTeX backslashes as \\\\):\n"
        '{"front_verdict": {"readable_cold": true|false, "zip_archive_risk": "low|medium|high", '
        '"top_front_friction": "1-sentence diagnosis or none"}, '
        '"undefined_forward_refs": [{"location": "Abstract|Intro P3", "quote": "exact phrase", '
        '"why_confusing": "<=22 words", "impact": "block|friction"}], '
        '"page1_evictions": [{"location": "Abstract|Intro P3", "quote": "exact phrase", '
        '"evict_to": "method|ablation|setup|limitations|appendix", "reason": "<=20 words"}], '
        '"zip_paragraphs": [{"location": "Intro P3", "job_count": 5, "summary": "<=20 words"}]}\n\n'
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
            "location": str(item.get("location") or "Intro").strip()[:48],
            "quote": quote[:120],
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
            "location": str(item.get("location") or "Intro").strip()[:48],
            "quote": quote[:120],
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
            "job_count": jc,
            "summary": str(item.get("summary") or "").strip()[:160],
        })

    return True, {
        "verdict": verdict,
        "undefined_forward_refs": undefs,
        "page1_evictions": evicts,
        "zip_paragraphs": zips,
    }, ""


def run_front_read_call(
    rp_mod: Any,
    front_text: str,
    *,
    iso_dir: Path,
    out_dir: Path,
    model: str,
    effort: str,
    focus: str,
    timeout: int,
    idle_timeout: Any,
    runner=None,
) -> dict[str, Any]:
    """Execute one isolated zero-lookahead Pages 1-2 cold-read call."""
    front_cwd = iso_dir / "_front"
    front_cwd.mkdir(parents=True, exist_ok=True)
    prompt = build_front_read_prompt(front_text, focus=focus)
    ok, parsed, raw, actual_mdl, diag = rp_mod._call_reviewer_json(
        prompt,
        cwd=front_cwd,
        model=model,
        effort=effort,
        out_file=out_dir / "front_read_raw.json",
        timeout=timeout,
        idle_timeout=idle_timeout,
        runner=runner,
    )
    vok, clean, verr = (
        validate_front_read_payload(parsed) if ok else (False, {}, diag or (raw or "front cold-read failed")[:240])
    )
    if not (ok and vok):
        return {
            "ok": False,
            "error": verr,
            "model_used": actual_mdl,
            "front_chars": len(front_text),
            "verdict": {},
            "undefined_forward_refs": [],
            "page1_evictions": [],
            "zip_paragraphs": [],
            "blocking_count": 0,
            "eviction_count": 0,
        }
    undefs = clean["undefined_forward_refs"]
    evicts = clean["page1_evictions"]
    zips = clean["zip_paragraphs"]
    blk = sum(1 for u in undefs if u["impact"] == "block") + (1 if clean["verdict"]["zip_archive_risk"] == "high" else 0)
    return {
        "ok": True,
        "model_used": actual_mdl,
        "front_chars": len(front_text),
        "verdict": clean["verdict"],
        "undefined_forward_refs": undefs,
        "page1_evictions": evicts,
        "zip_paragraphs": zips,
        "blocking_count": blk,
        "eviction_count": len(evicts),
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
    f_hdr = f" front_block={f_blk} front_evict={f_ev}" if fr else ""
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


def check_front_door_readability(main_body: str, emit: Any, *, latex_to_text_fn: Any) -> None:
    """0-token Page-1 guard: flag dangling Big-O variables in Abstract/Intro & compressed multi-job Intro zip-archives."""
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
