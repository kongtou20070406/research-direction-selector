"""Claim-first review triage, blocker normalization, repeated-claim stall detection & 3->5 pairwise verdict."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

_HERE_RTL = Path(__file__).resolve().parent
if str(_HERE_RTL) not in sys.path:
    sys.path.insert(0, str(_HERE_RTL))
import review_rubric_lib as _rubric  # noqa: E402

_WORD_RE = re.compile(r"[a-zA-Z0-9_]{3,}|[\u4e00-\u9fff]{2,}")
_STOP = frozenset({"the", "and", "for", "with", "that", "this", "from", "are", "was", "have", "not", "paper", "section"})
SEV_RANK = {"fatal": 0, "critical": 0, "major": 1, "minor": 2}
KIND_RANK = {"evidence": 0, "presentation": 1}
CHEAPEST_FIX_ENUM = frozenset({
    "change-premise",
    "narrow",
    "delete",
    "reword-definition",
    "reaggregate",
    "experiment",
})
REVIEW_TIERS = ("all", "method", "novelty", "exposition")
ESCALATION_ENUM = ("none", "rollback_to_tier2", "rollback_to_tier1")
MAX_MAJOR_BLOCKERS = 5


def archetype_rubric_clause(arch: str, *, mode: str) -> str:
    if arch == "method":
        if mode == "pitch":
            return (
                "Archetype=method (Method-First Pitch): judge this as a Method paper. Put the method name cleanly in the title (`Name: Mechanism...`), "
                "open with paradigm value -> concrete prior structural failure -> named method flip -> 1-to-1 coupled components. "
                "NEVER penalize a Method paper for lacking a coined 'empirical law' or Discovery-style framing. "
                "Flag wooden checklist central questions (>=3 negative/zero constraints stuffed into one question) and internal lab-slogan lecturing in `framing_risks`; keep `exhibit_gaps` minimal and constructive.\n"
            )
        return (
            "Archetype=method (Method-First Review): evaluate this manuscript as a Method paper. "
            "NEVER penalize it for lacking a coined 'empirical law' or 2-point metric counterexample; set `common_sense_counterexample` to `'none'` unless a claimed mathematical bound/invariance fails a concrete edge case. "
            "Use `big_discovery_one_liner` for the 1-sentence core technical mechanism & structural root cause solved, and set `patchwork_bloat_flag: true` ONLY if components do not trace 1-to-1 to the diagnosed failure. "
            "Check: (1) concrete prior structural failure (no strawman), (2) 1-to-1 causal alignment (`failure <-> component <-> ablation`), (3) matched-budget baselines & component ablations, (4) clinical scholarly tone (flag wooden checklist central questions and internal research slogan lecturing). "
            "In `amplify_moves`, help tighten structural alignment and elevate buried empirical wins.\n"
        )
    if arch == "discovery":
        return "Archetype=discovery: verify the empirical phenomenon, operational measurement, rival-explanation control, and boundary conditions.\n"
    return "Archetype=hybrid: verify both the diagnosed failure mechanism/control AND the 1-to-1 link to the proposed fix.\n"


def tier_rubric_clause(tier: str) -> str:
    t = (tier or "all").strip().lower()
    if t == "method":
        return (
            "Review Tier=method (Method & Scientific Soundness ONLY): evaluate strictly algorithmic unity (whether the method relies on ad-hoc per-regime switches or optional add-ons), "
            "causal attribution, matched-budget baselines, 1-to-1 ablations, failure regimes, and numerical consistency. "
            "IGNORE prose style, punctuation, caption length, and layout polish; score `score_6` and `subscores.method` strictly on methodological soundness.\n"
        )
    if t == "novelty":
        return (
            "Review Tier=novelty (Novelty, Positioning & Scope Structure ONLY): evaluate differentiation from the closest published work, "
            "clarity of the central technical advance without strawmanning, contribution salience, exhibit hierarchy (one question per table, pruning superseded legacy tasks), "
            "and buried high-value evidence. IGNORE sentence-level copyediting and minor layout polish; report overall `score_6` (1-6) and `subscores.novelty`. "
            "If structural analysis exposes an ununified method or missing decisive control, set `escalation_needed` to `rollback_to_tier1` with a concise `escalation_reason`.\n"
        )
    if t == "exposition":
        return (
            "Review Tier=exposition (Human Readability, Tables & Presentation ONLY): evaluate plain scholarly prose, natural-language Method exposition "
            "(flag inline-math clutter and stray monospace code tokens), separation of Main Results vs. Ablation tables, concise captions, visual clarity, AI-slop tells, "
            "and accurate claim-to-evidence wording. Report overall `score_6` (1-6) and `subscores.exposition`. Do NOT prescribe new experiments directly; "
            "if a passage cannot be stated cleanly because the underlying framing/table structure or method itself is flawed, set `escalation_needed` to `rollback_to_tier2` or `rollback_to_tier1` with `escalation_reason` so the author can approve rollback.\n"
        )
    return (
        "Review Tier=all (Full Separated Evaluation): score Method & Soundness (`subscores.method`), Novelty & Positioning (`subscores.novelty`), "
        "and Exposition & Readability (`subscores.exposition`) independently on 1-6 scales alongside overall `score_6`, keeping method defects, novelty gaps, and prose issues strictly separated. "
        "Set `escalation_needed` (`none|rollback_to_tier2|rollback_to_tier1`) if prose or framing defects stem from deeper structural or methodological flaws.\n"
    )


def build_tier_prompt_tail(tier: str, *, taste_header: str = "", focus: str = "") -> str:
    """Emit strictly tier-scoped instructions and JSON schema so Method/Novelty rounds never mix prose checks."""
    t = (tier or "all").strip().lower()
    blocker_rule = (
        "Blocker discipline (at most 5 major/fatal blockers): every critical/major blocker MUST name `threatens` "
        "(exact main claim invalidated), `destination` (`abstract|introduction|method|setup|results|table|limitations|conclusion|appendix|track1_method`), "
        "and `cheapest_fix` (`change-premise|narrow|delete|reword-definition|reaggregate|experiment`—"
        "propose `experiment` ONLY when no publishable narrowed claim survives without it).\n"
    )
    ai_slop_rule = (
        _rubric.EVIDENCE_PLACEMENT_CONSTITUTION
        + "AI-slop & readability audit: inspect for LLM tells (delve/pivotal/seamlessly/paradigm shift, mechanical transitions, "
        "blog/lecture theatrics, pseudo-math inline `$...$` soup, raw monospace code identifiers, mixed-purpose tables, "
        "result-ledger abstracts/conclusions, prose reciting tables, literal Chinese translations, dense caption walls) and report `ai_slop_risk` (`low|medium|high`) + concrete `ai_slop_tells` quotes.\n"
    )
    focus_line = f"Extra focus: {focus}\n" if focus else ""
    blocker_schema = (
        '"blockers": [{"severity": "fatal|major|minor", "kind": "evidence|presentation", "destination": "table|setup|limitations|appendix|in_place|track1_method", '
        '"threatens": "exact main claim invalidated", "cheapest_fix": "change-premise|narrow|delete|reword-definition|reaggregate|experiment", '
        '"cheapest_fix_why": "...", "location": "...", "issue": "...", "fix": "..."}], '
    )
    if t == "method":
        return (
            _rubric.REVIEW_ROUTING + blocker_rule + taste_header + focus_line
            + "Return STRICT JSON only:\n"
            + '{"score_6": 1-6, "subscores": {"method": 1-6}, "confidence": 1-5, "claim_alignment": "supported|partial|overclaimed|undersold", '
            + '"summary": "...", "peak_contribution": "1-sentence sharpest verified contribution", '
            + '"big_discovery_one_liner": "1-sentence core technical mechanism/discovery", "patchwork_bloat_flag": false, '
            + '"common_sense_counterexample": "minimal 2-point counterexample or \'none\'", '
            + '"strengths": [...], "weaknesses": [...], ' + blocker_schema + '"sources_consulted": [...]}\n\n'
        )
    if t == "novelty":
        return (
            _rubric.REVIEW_ROUTING + "Flag both overclaiming AND timid underselling of verified wins; identify buried high-value evidence and concrete amplification moves.\n"
            + blocker_rule + taste_header + focus_line
            + "Return STRICT JSON only:\n"
            + '{"score_6": 1-6, "subscores": {"novelty": 1-6}, "confidence": 1-5, "claim_alignment": "supported|partial|overclaimed|undersold", '
            + '"summary": "...", "peak_contribution": "1-sentence sharpest verified contribution", '
            + '"big_discovery_one_liner": "1-sentence core technical mechanism/discovery", "patchwork_bloat_flag": false, '
            + '"escalation_needed": "none|rollback_to_tier1", "escalation_reason": "empty if none; concrete method defect requiring rollback", '
            + '"strengths": [...], "weaknesses": [...], "buried_assets": [...], '
            + '"amplify_moves": [{"lever": "framing|exhibit|contrast|scope", "location": "...", "action": "...", "why_5_to_6": "..."}], '
            + blocker_schema + '"sources_consulted": [...]}\n\n'
        )
    if t == "exposition":
        return (
            ai_slop_rule + _rubric.REVIEW_ROUTING + blocker_rule + taste_header + focus_line
            + "Return STRICT JSON only:\n"
            + '{"score_6": 1-6, "subscores": {"exposition": 1-6}, "confidence": 1-5, "claim_alignment": "supported|partial|overclaimed|undersold", '
            + '"summary": "...", "ai_slop_risk": "low|medium|high", "ai_slop_tells": ["exact quote or layout tell"], '
            + '"escalation_needed": "none|rollback_to_tier2|rollback_to_tier1", "escalation_reason": "empty if none; deeper framing/method root cause", '
            + '"strengths": [...], "weaknesses": [...], "buried_assets": [...], '
            + '"amplify_moves": [{"lever": "framing|exhibit|contrast|scope", "location": "...", "action": "...", "why_5_to_6": "..."}], '
            + blocker_schema + '"sources_consulted": [...]}\n\n'
        )
    return (
        _rubric.REVIEW_RUBRIC + _rubric.REVIEW_ROUTING
        + "Apply readable clinical precision: flag both hype/overclaiming AND timid underselling of verified wins; identify buried high-value evidence and concrete 4/6->5-6/6 amplification moves grounded strictly in evidence.\n"
        + ai_slop_rule + blocker_rule + taste_header + focus_line
        + "Return STRICT JSON only:\n"
        + '{"score_6": 1-6, "subscores": {"method": 1-6, "novelty": 1-6, "exposition": 1-6, "question_tension": 1-6, "evidence_validity": 1-6}, "confidence": 1-5, "claim_alignment": "supported|partial|overclaimed|undersold", '
        + '"summary": "...", "peak_contribution": "1-sentence sharpest verified contribution", '
        + '"big_discovery_one_liner": "1-sentence stripped-down core mechanism/discovery (flag patchwork_bloat_flag only if components are disconnected)", '
        + '"patchwork_bloat_flag": false, "common_sense_counterexample": "minimal 2-point counterexample or \'none\'", '
        + '"ai_slop_risk": "low|medium|high", "ai_slop_tells": ["exact quote or caption/layout readability tell if medium/high"], '
        + '"escalation_needed": "none|rollback_to_tier2|rollback_to_tier1", "escalation_reason": "empty if none; concrete root cause requiring author rollback", '
        + '"strengths": [...], "weaknesses": [...], "buried_assets": [...], '
        + '"amplify_moves": [{"lever": "framing|exhibit|contrast|scope", "location": "...", "action": "...", "why_5_to_6": "..."}], '
        + blocker_schema + '"sources_consulted": [...]}\n\n'
    )


def build_code_audit_prompt(
    *,
    env_boundary: str = "",
    venue: str = "ICML",
    with_paper: bool = False,
    file_list: list[str] | None = None,
    skipped_too_big: list[dict] | None = None,
    prior_open_issues: list[dict] | None = None,
    diff_excerpt: str = "",
) -> str:
    files_preview = ", ".join((file_list or [])[:40])
    skipped_clause = ""
    if skipped_too_big:
        sk_list = ", ".join(f"{s['path']} ({s['size_mb']} MB)" for s in skipped_too_big[:15])
        skipped_clause = f"SKIPPED OVER-SIZE FILES (not in bundle; never assume clean): {sk_list}\n"
    paper_clause = (
        "\nAlso inspect `paper.tex` in the current directory and verify the code computes exactly what the paper defines "
        "(formulas, metric averaging axis/denominator, baseline budgets/settings, splits, seeds, CI calculation); report each mismatch with both code line and paper section.\n"
        if with_paper
        else "\nNo paper is provided; evaluate whether the code and result files are scientifically trustworthy on their own.\n"
    )
    if prior_open_issues is not None:
        prior_lines = "\n".join(
            f"- [{it.get('id', f'C{i}')}] ({it.get('severity')}) {it.get('where')}: {it.get('summary')}"
            for i, it in enumerate(prior_open_issues, 1)
        ) or "(none)"
        diff_block = f"\nRecent diff excerpt:\n{diff_excerpt[:8000]}\n" if diff_excerpt else ""
        return (
            f"You are performing an INCREMENTAL CODE-AUDIT RE-CHECK for {venue} under `code/`.\n"
            f"{env_boundary}Available files (first 40): {files_preview}\n{skipped_clause}"
            f"Prior open critical/major findings to verify:\n{prior_lines}\n{diff_block}{paper_clause}"
            "Rules: mark each prior ID as `resolved` or `still_open`; raise NEW critical/major issues ONLY in changed code; put any unrelated discoveries in non-blocking `later`.\n"
            "Return STRICT JSON only:\n"
            '{"soundness_5": 1-5, "summary": "...", "resolved_ids": [...], "still_open_ids": [...], '
            '"issues": [{"id": "C1", "severity": "critical|major|minor", "fix_type": "code|experiment|paper_mismatch", '
            '"where": "code/file.py:line", "summary": "...", "pattern": "...", "smoke_assertion": "..."}], '
            '"later": [{"where": "...", "summary": "..."}], "sources_consulted": [...]}\n'
        )
    return (
        f"You are auditing the experiment code and result files behind an ML paper for {venue} under `code/` in the current directory.\n"
        f"{env_boundary}Available files (first 40): {files_preview}\n{skipped_clause}"
        "Check these 11 high-damage failure classes (most damaging first):\n"
        "1. Leakage (train/test/tuning overlap, future info, full-dataset preprocessing).\n"
        "2. Unfair comparison (mismatched budgets/tuning/operating points, missing trivial baseline).\n"
        "3. Metric errors (wrong averaging axis/denominator, dropped failures, best-of-N reported as mean).\n"
        "4. Statistics (single seed as trend, wrong CI unit, seeds not actually changing runs).\n"
        "5. Compute/FLOP/param/token accounting asymmetry across methods.\n"
        "6. Result provenance (hard-coded numbers, stale unreferenced JSONs, self-certified flags instead of recomputation).\n"
        "7. Silent failures (caught exceptions dropping samples, NaNs->0, asymmetric truncation).\n"
        "8. Two paths (`--smoke` mocking/skipping full path; diverging reference vs table-generating code).\n"
        "9. Hidden winning controls (a baseline/control in results beating the presented main method).\n"
        "10. Method-to-code parity (every equation, module, and hyperparameter described in paper.tex must map to exact code lines; flag missing or differing implementations).\n"
        "11. Scoring symmetry (verify main method and every baseline pass through identical scoring scripts, metric settings, judge prompts/inputs, and evaluation splits).\n"
        f"{paper_clause}"
        "For every issue include `pattern` (how to grep for the whole class) and `smoke_assertion` (1-line check).\n"
        "Return STRICT JSON only:\n"
        '{"soundness_5": 1-5, "summary": "...", '
        '"issues": [{"id": "C1", "severity": "critical|major|minor", "fix_type": "code|experiment|paper_mismatch", '
        '"where": "code/file.py:line", "summary": "...", "pattern": "...", "smoke_assertion": "..."}], '
        '"sources_consulted": [...]}\n'
    )


def validate_code_audit_payload(
    parsed: dict | None,
    *,
    prior_open: list[dict] | None = None,
) -> tuple[bool, list[dict], list[str], list[str], list[str], str]:
    """Validate structured code-audit response schema and persistent prior-blocker set O_{t+1} = (O_t \\ R_t) U N_t."""
    prior_ids: list[str] = []
    for idx, it in enumerate(prior_open or [], 1):
        pid = str(it.get("id") or f"C{idx}").strip() if isinstance(it, dict) else str(it).strip()
        if pid and pid not in prior_ids:
            prior_ids.append(pid)
    def _fail(msg: str) -> tuple[bool, list[dict], list[str], list[str], list[str], str]:
        return False, list(prior_open or []), [], list(prior_ids), [], msg
    if not isinstance(parsed, dict):
        return _fail("missing or non-JSON code-audit response")
    if "issues" not in parsed or not isinstance(parsed.get("issues"), list):
        return _fail("incomplete code-audit schema: missing required `issues` list")
    s5 = parsed.get("soundness_5")
    if not isinstance(s5, (int, float)) or isinstance(s5, bool) or not (1.0 <= float(s5) <= 5.0):
        return _fail("incomplete code-audit schema: missing valid numeric `soundness_5` (1-5)")
    issues: list[dict] = []
    for idx, it in enumerate(parsed.get("issues") or [], 1):
        if not isinstance(it, dict) or not str(it.get("summary") or "").strip():
            return _fail(f"malformed code-audit issue #{idx}: expected object with non-empty `summary`")
        sev = str(it.get("severity") or "major").lower()
        issues.append({
            "id": str(it.get("id") or f"C{idx}").strip(),
            "severity": sev if sev in SEV_RANK else "major",
            "fix_type": str(it.get("fix_type") or "code"),
            "where": str(it.get("where") or "").strip(),
            "summary": str(it.get("summary") or "").strip(),
            "pattern": str(it.get("pattern") or "").strip(),
            "smoke_assertion": str(it.get("smoke_assertion") or "").strip(),
        })
    resolved_ids = as_str_list(parsed.get("resolved_ids"))
    still_open_raw = as_str_list(parsed.get("still_open_ids"))
    if len(resolved_ids) != len(set(resolved_ids)) or len(still_open_raw) != len(set(still_open_raw)):
        return _fail("duplicate IDs in `resolved_ids` or `still_open_ids`")
    overlap = set(resolved_ids) & set(still_open_raw)
    if overlap:
        return _fail(f"contradictory blocker ID(s) in both resolved_ids and still_open_ids: {sorted(overlap)}")
    if prior_ids:
        unknown_res = [rid for rid in resolved_ids if rid not in set(prior_ids)]
        if unknown_res:
            return _fail(f"unknown resolved blocker ID(s) absent from prior open set: {unknown_res}")
    elif resolved_ids:
        return _fail(f"resolved_ids provided without prior open blockers: {resolved_ids}")
    still_open = list(still_open_raw)
    missing_prior: list[str] = []
    if prior_ids:
        accounted = set(resolved_ids) | set(still_open)
        for pid in prior_ids:
            if pid not in accounted:
                missing_prior.append(pid)
                still_open.append(pid)
    return True, issues, resolved_ids, still_open, missing_prior, ""


def as_str_list(val: Any) -> list[str]:
    if isinstance(val, list):
        return [str(x).strip() for x in val if str(x).strip()]
    return [str(val).strip()] if isinstance(val, str) and val.strip() else []


def extract_json_payload(raw: str) -> dict | None:
    raw = (raw or "").strip()
    if not raw:
        return None
    for cand in (raw, *(m.group(1) for m in re.finditer(r"```(?:json)?\s*(\{.*?\})\s*```", raw, re.S))):
        try:
            obj = json.loads(cand)
            if isinstance(obj, dict):
                return obj
        except ValueError:
            pass
    # Also tolerate an unclosed trailing ```json fence
    m_open = re.search(r"```(?:json)?\s*(\{[\s\S]*\})\s*$", raw)
    if m_open:
        try:
            obj = json.loads(m_open.group(1))
            if isinstance(obj, dict):
                return obj
        except ValueError:
            pass
    s, e = raw.find("{"), raw.rfind("}")
    if s >= 0 and e > s:
        try:
            obj = json.loads(raw[s : e + 1])
            return obj if isinstance(obj, dict) else None
        except ValueError:
            return None
    return None


def _norm_cheapest_fix(raw: Any) -> str:
    val = str(raw or "").strip().lower().replace("_", "-")
    return val if val in CHEAPEST_FIX_ENUM else ""


def normalize_review(obj: dict, persona: str, *, enforce_threatens: bool = False) -> dict | None:
    try:
        s6 = float(obj.get("score_6"))
    except (TypeError, ValueError):
        return None
    if not (1.0 <= s6 <= 6.0):
        return None
    blockers: list[dict[str, Any]] = []
    demoted: list[dict[str, Any]] = []
    kept_major_count = 0
    for b in (obj.get("blockers") or []):
        if not (isinstance(b, dict) and str(b.get("issue") or "").strip()):
            continue
        raw_sev = str(b.get("severity") or "major").lower()
        sev = raw_sev if raw_sev in SEV_RANK else "major"
        kind = str(b.get("kind") or "evidence").lower()
        has_threatens_key = "threatens" in b
        threatens = str(b.get("threatens") or "").strip()
        cheapest = _norm_cheapest_fix(b.get("cheapest_fix"))
        cheapest_why = str(b.get("cheapest_fix_why") or "").strip()

        demote_reason = ""
        if sev in ("fatal", "critical", "major"):
            if (enforce_threatens or has_threatens_key) and not threatens:
                demote_reason = "empty_threatens"
            elif kept_major_count >= MAX_MAJOR_BLOCKERS:
                demote_reason = "over_5_cap"
            else:
                kept_major_count += 1

        eff_sev = "minor" if demote_reason else sev
        entry: dict[str, Any] = {
            "severity": eff_sev,
            "severity_given": sev,
            "kind": kind if kind in KIND_RANK else "evidence",
            "location": str(b.get("location") or "").strip(),
            "issue": str(b.get("issue") or "").strip(),
            "fix": str(b.get("fix") or "").strip(),
            "threatens": threatens,
            "cheapest_fix": cheapest,
            "cheapest_fix_why": cheapest_why,
        }
        if demote_reason:
            entry["demote_reason"] = demote_reason
            demoted.append(entry)
        blockers.append(entry)

    summary = str(obj.get("summary") or "").strip()
    strengths = as_str_list(obj.get("strengths"))
    weaknesses = as_str_list(obj.get("weaknesses"))
    peak = str(obj.get("peak_contribution") or "").strip()
    big_disc = str(obj.get("big_discovery_one_liner") or "").strip()
    patchwork_bloat = bool(obj.get("patchwork_bloat_flag") is True)
    cs_raw = str(obj.get("common_sense_counterexample") or "").strip()
    cs_counter = "" if cs_raw.lower() in ("", "none", "n/a", "null", "na") else cs_raw
    ai_risk_raw = str(obj.get("ai_slop_risk") or "").strip().lower()
    ai_slop_risk = ai_risk_raw if ai_risk_raw in ("low", "medium", "high") else "unknown"
    ai_slop_tells = as_str_list(obj.get("ai_slop_tells"))
    raw_sub = obj.get("subscores") if isinstance(obj.get("subscores"), dict) else {}
    subscores: dict[str, float] = {}
    for k in ("method", "novelty", "exposition", "question_tension", "evidence_validity"):
        try:
            v = float(raw_sub[k])
            if 1.0 <= v <= 6.0:
                subscores[k] = round(v, 2)
        except (KeyError, TypeError, ValueError):
            pass
    esc_raw = str(obj.get("escalation_needed") or "").strip().lower()
    escalation_needed = esc_raw if esc_raw in ESCALATION_ENUM else ("none" if not esc_raw else "invalid")
    escalation_reason = str(obj.get("escalation_reason") or "").strip()
    buried = as_str_list(obj.get("buried_assets"))
    amplifies = []
    for a in (obj.get("amplify_moves") or []):
        if isinstance(a, dict) and str(a.get("action") or "").strip():
            lv = str(a.get("lever") or "framing").lower()
            amplifies.append({
                "lever": lv if lv in {"framing", "exhibit", "contrast", "scope"} else "framing",
                "location": str(a.get("location") or "").strip(),
                "action": str(a.get("action") or "").strip(),
                "why_5_to_6": str(a.get("why_5_to_6") or "").strip(),
            })
    if not (summary or strengths or weaknesses or blockers):
        return None
    return {
        "persona": persona,
        "score_6": round(s6, 2),
        "confidence": int(obj.get("confidence") or 3),
        "claim_alignment": str(obj.get("claim_alignment") or "partial").lower(),
        "summary": summary,
        "peak_contribution": peak,
        "big_discovery_one_liner": big_disc,
        "patchwork_bloat_flag": patchwork_bloat,
        "common_sense_counterexample": cs_counter,
        "ai_slop_risk": ai_slop_risk,
        "ai_slop_tells": ai_slop_tells,
        "subscores": subscores,
        "escalation_needed": escalation_needed,
        "escalation_reason": escalation_reason,
        "strengths": strengths,
        "weaknesses": weaknesses,
        "buried_assets": buried,
        "amplify_moves": amplifies,
        "blockers": blockers,
        "demoted_count": len(demoted),
        "manuscript_sha": str(obj.get("manuscript_sha") or ""),
    }


def _content_words(text: str) -> set[str]:
    return {w.lower() for w in _WORD_RE.findall(text or "") if w.lower() not in _STOP}


def detect_repeated_claim_stall(prev_summary: dict | None, cur_triage: dict) -> dict[str, Any]:
    """Flag STOP when consecutive rounds leave open science blockers threatening the same main claim."""
    if not isinstance(prev_summary, dict):
        return {"same_claim_stall": False, "matched_claims": []}
    prev_ev = (prev_summary.get("triage") or {}).get("evidence_blockers") or []
    prev_open = [b for b in prev_ev if isinstance(b, dict) and b.get("severity") in ("fatal", "critical", "major")]
    cur_ev = cur_triage.get("evidence_blockers") or []
    cur_open = [b for b in cur_ev if isinstance(b, dict) and b.get("severity") in ("fatal", "critical", "major")]
    matched: list[str] = []
    for cb in cur_open:
        c_txt = str(cb.get("threatens") or cb.get("issue") or "").strip()
        c_words = _content_words(c_txt)
        if not c_words:
            continue
        for pb in prev_open:
            p_txt = str(pb.get("threatens") or pb.get("issue") or "").strip()
            p_words = _content_words(p_txt)
            if not p_words:
                continue
            shared = c_words & p_words
            shorter = min(len(c_words), len(p_words))
            if len(shared) >= 3 and (len(shared) * 2 >= shorter):
                if c_txt not in matched:
                    matched.append(c_txt)
                break
    return {
        "same_claim_stall": bool(matched),
        "matched_claims": matched,
        "advice": (
            "STOP: consecutive rounds carry open blockers on the same claim; narrow or change the premise instead of running more defensive experiments."
            if matched
            else ""
        ),
    }


def history_file_for_target(target_path: Path, history_dir: Path | None = None) -> Path:
    root = history_dir if history_dir is not None else (Path.home() / ".rds" / "review_history")
    rp = target_path.expanduser().resolve()
    if rp.is_file() and rp.name.lower() in ("main.tex", "main.pdf"):
        rp = rp.parent
    norm = str(rp).lower() if (os.name == "nt" or sys.platform == "darwin") else str(rp)
    key = hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]
    return root / f"{key}.json"


def load_review_history(
    target_path: Path, *, prior_summary: Path | None = None, history_dir: Path | None = None
) -> dict | None:
    cand = prior_summary if (prior_summary and prior_summary.is_file()) else history_file_for_target(target_path, history_dir)
    if not cand.is_file():
        return None
    try:
        obj = json.loads(cand.read_text(encoding="utf-8-sig"))
        return obj if isinstance(obj, dict) else None
    except (OSError, ValueError):
        return None


def _atomic_write_json(path: Path, obj: dict) -> None:
    import os
    import uuid
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _with_history_lock(path: Path):
    import contextlib
    import os
    import threading
    import time as _t

    @contextlib.contextmanager
    def _cm():
        path.parent.mkdir(parents=True, exist_ok=True)
        lp = path.with_suffix(path.suffix + ".lock")
        key = str(lp.resolve()).lower()
        tlock = _HIST_LOCKS.setdefault(key, threading.Lock())
        with tlock:
            fh = open(lp, "a+b")
            try:
                deadline = _t.monotonic() + 10.0
                while True:
                    try:
                        if os.name == "nt":
                            import msvcrt
                            fh.seek(0)
                            if fh.tell() == 0 and lp.stat().st_size == 0:
                                fh.write(b"\0")
                                fh.flush()
                            fh.seek(0)
                            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                        else:
                            import fcntl
                            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except OSError:
                        if _t.monotonic() >= deadline:
                            raise TimeoutError(f"timed out locking review history {lp}")
                        _t.sleep(0.02)
                yield
            finally:
                try:
                    if os.name == "nt":
                        import msvcrt
                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
                fh.close()
    return _cm()


_HIST_LOCKS: dict[str, Any] = {}


def save_review_history(target_path: Path, summary: dict, *, history_dir: Path | None = None) -> None:
    p = history_file_for_target(target_path, history_dir)
    with _with_history_lock(p):
        prev = load_review_history(target_path, history_dir=history_dir) or {}
        sb = summary.get("scoreboard") or (summary.get("triage") or {}).get("scoreboard") or {}
        rg = (summary.get("triage") or {}).get("regression_guard") or {}
        eval_tier = str(summary.get("tier") or sb.get("current_tier") or "all").strip().lower()
        if eval_tier not in REVIEW_TIERS:
            eval_tier = "all"
        planned_next = str(sb.get("next_tier") or eval_tier)
        loop_dec = str(sb.get("loop_decision") or "")
        prev_pending = str(prev.get("pending_rollback") or "").strip()
        if loop_dec == "pause_for_human_rollback":
            pending_rb = planned_next
            active_tier = str(prev.get("active_tier") or prev.get("current_tier") or eval_tier) if prev_pending else eval_tier
        elif prev_pending:
            # Unapproved rollback cannot be silently bypassed by running another tier review.
            pending_rb = prev_pending
            active_tier = str(prev.get("active_tier") or prev.get("current_tier") or eval_tier)
        else:
            pending_rb = ""
            active_tier = eval_tier
        prev_th = prev.get("tier_history") if isinstance(prev.get("tier_history"), dict) else {}
        tier_hist: dict[str, dict[str, Any]] = {k: dict(v) for k, v in prev_th.items() if isinstance(v, dict)}
        raw_rr = summary.get("review_round")
        rr_val = int(raw_rr) if isinstance(raw_rr, (int, float)) else 1
        cur_t_score = sb.get(eval_tier) if eval_tier in ("method", "novelty", "exposition") else summary.get("consensus_score_6")
        cur_sha = str(summary.get("manuscript_sha") or "")
        prev_slot = tier_hist.get(eval_tier) or {}
        prev_t_best = prev_slot.get("best") if isinstance(prev_slot.get("best"), (int, float)) else None
        prev_t_best_sha = str(prev_slot.get("best_sha") or prev_slot.get("sha") or "")
        new_t_best, new_t_best_sha = prev_t_best, prev_t_best_sha
        if isinstance(cur_t_score, (int, float)) and (new_t_best is None or float(cur_t_score) >= float(new_t_best)):
            new_t_best = round(float(cur_t_score), 2)
            new_t_best_sha = cur_sha or prev_t_best_sha
        tier_hist[eval_tier] = {
            "best": new_t_best,
            "best_sha": new_t_best_sha,
            "last": round(float(cur_t_score), 2) if isinstance(cur_t_score, (int, float)) else prev_slot.get("last"),
            "last_sha": cur_sha or str(prev_slot.get("last_sha") or ""),
            "round": rr_val,
            "sha": new_t_best_sha,
            "passed": bool(loop_dec in ("advance_next_tier", "ready_for_stage3_final")),
        }
        snap = {
            "target": str(target_path.expanduser().resolve()),
            "manuscript_sha": cur_sha,
            "consensus_score_6": summary.get("consensus_score_6"),
            "composite_score_6": sb.get("composite_score_6", summary.get("consensus_score_6")),
            "best_score_6": summary.get("best_score_6", rg.get("best_score_6")),
            "best_manuscript_sha": summary.get("best_manuscript_sha", rg.get("best_manuscript_sha", "")),
            "review_round": rr_val,
            "active_tier": active_tier,
            "current_tier": active_tier,
            "planned_next_tier": planned_next,
            "pending_rollback": pending_rb,
            "tier_history": tier_hist,
            "tier_scores": {k: sb[k] for k in ("method", "novelty", "exposition") if isinstance(sb.get(k), (int, float))},
            "rollback_history": list(prev.get("rollback_history") or []),
            "triage": {"evidence_blockers": (summary.get("triage") or {}).get("evidence_blockers") or []},
        }
        _atomic_write_json(p, snap)


def record_manual_rollback(
    target_path: Path,
    to_tier: str,
    *,
    reason: str = "",
    history_dir: Path | None = None,
) -> dict[str, Any]:
    """Record explicit human rollback from a higher tier (e.g., Tier 3 exposition -> Tier 1 method or Tier 2 novelty)."""
    t_map = {"tier1": "method", "method": "method", "tier2": "novelty", "novelty": "novelty"}
    dest = t_map.get((to_tier or "").strip().lower(), "method")
    p = history_file_for_target(target_path, history_dir)
    with _with_history_lock(p):
        prev = load_review_history(target_path, history_dir=history_dir) or {}
        from_tier = str(prev.get("active_tier") or prev.get("current_tier") or "exposition")
        hist = list(prev.get("rollback_history") or [])
        hist.append({"from_tier": from_tier, "to_tier": dest, "reason": reason.strip() or "author requested rollback"})
        prev_th = prev.get("tier_history") if isinstance(prev.get("tier_history"), dict) else {}
        tier_hist: dict[str, dict[str, Any]] = {k: dict(v) for k, v in prev_th.items() if isinstance(v, dict)}
        slot = dict(tier_hist.get(dest) or {})
        slot["round"] = 0
        tier_hist[dest] = slot
        snap = {
            "target": str(target_path.expanduser().resolve()),
            "manuscript_sha": prev.get("manuscript_sha", ""),
            "consensus_score_6": prev.get("consensus_score_6"),
            "composite_score_6": prev.get("composite_score_6"),
            "best_score_6": prev.get("best_score_6"),
            "best_manuscript_sha": prev.get("best_manuscript_sha", ""),
            "review_round": 0,
            "active_tier": dest,
            "current_tier": dest,
            "planned_next_tier": dest,
            "pending_rollback": "",
            "tier_history": tier_hist,
            "tier_scores": dict(prev.get("tier_scores") or {}),
            "rollback_history": hist[-20:],
            "triage": prev.get("triage") or {"evidence_blockers": []},
        }
        _atomic_write_json(p, snap)
    return {"ok": True, "action": "manual_rollback", "from_tier": from_tier, "current_tier": dest, "active_tier": dest, "best_score_6": snap["best_score_6"], "reason": hist[-1]["reason"]}


def reset_review_round_on_compare(target_path: Path, *, history_dir: Path | None = None) -> None:
    p = history_file_for_target(target_path, history_dir)
    if not p.is_file():
        return
    with _with_history_lock(p):
        if not p.is_file():
            return
        try:
            obj = json.loads(p.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return
        if isinstance(obj, dict):
            obj["review_round"] = 0
            if isinstance(obj.get("tier_history"), dict):
                for slot in obj["tier_history"].values():
                    if isinstance(slot, dict):
                        slot["round"] = 0
            _atomic_write_json(p, obj)


def detect_score_regression(
    prev_summary: dict | None,
    cur_score: float | None,
    *,
    cur_sha: str = "",
    cur_tier: str = "all",
) -> dict[str, Any]:
    """Brake on >=0.5 score drop from a >=4.0 peak or >=3 consecutive rounds within the SAME review tier."""
    prev_best: float | None = None
    prev_best_sha = ""
    prev_round = 0
    if isinstance(prev_summary, dict):
        th = prev_summary.get("tier_history") if isinstance(prev_summary.get("tier_history"), dict) else None
        if th is not None:
            slot = th.get(cur_tier) if isinstance(th.get(cur_tier), dict) else None
            if slot is not None:
                if isinstance(slot.get("best"), (int, float)):
                    prev_best = float(slot["best"])
                if isinstance(slot.get("round"), (int, float)):
                    prev_round = int(slot["round"])
                prev_best_sha = str(slot.get("best_sha") or slot.get("sha") or prev_summary.get("best_manuscript_sha") or "")
            else:
                prev_best = None
                prev_round = 0
                prev_best_sha = str(prev_summary.get("best_manuscript_sha") or prev_summary.get("manuscript_sha") or "")
        else:
            prev_tier = str(prev_summary.get("active_tier") or prev_summary.get("current_tier") or prev_summary.get("tier") or "")
            prev_ts = prev_summary.get("tier_scores") if isinstance(prev_summary.get("tier_scores"), dict) else {}
            same_scope = (cur_tier == "all") or (not prev_tier) or (prev_tier == cur_tier)
            if same_scope:
                cands = [prev_summary.get("best_score_6"), prev_summary.get("consensus_score_6")]
                vals = [float(x) for x in cands if isinstance(x, (int, float))]
                if vals:
                    prev_best = max(vals)
                raw_rr = prev_summary.get("review_round")
                prev_round = int(raw_rr) if isinstance(raw_rr, (int, float)) else (1 if prev_best is not None else 0)
            else:
                t_val = prev_ts.get(cur_tier)
                prev_best = float(t_val) if isinstance(t_val, (int, float)) else None
                prev_round = 0
            prev_best_sha = str(prev_summary.get("best_manuscript_sha") or prev_summary.get("manuscript_sha") or "")

    cur_round = prev_round + 1
    hist_best_vals = [float(x) for x in ([prev_summary.get("best_score_6"), prev_summary.get("consensus_score_6")] if isinstance(prev_summary, dict) else []) if isinstance(x, (int, float))]
    overall_prev_best = max(hist_best_vals) if hist_best_vals else None
    overall_prev_sha = str((prev_summary or {}).get("best_manuscript_sha") or (prev_summary or {}).get("manuscript_sha") or "") if isinstance(prev_summary, dict) else ""
    new_best = overall_prev_best
    new_best_sha = overall_prev_sha
    if cur_score is not None and (new_best is None or cur_score >= new_best):
        new_best = round(float(cur_score), 2)
        new_best_sha = cur_sha or overall_prev_sha

    delta = round(float(cur_score) - prev_best, 2) if (cur_score is not None and prev_best is not None) else None
    regressed = bool(prev_best is not None and cur_score is not None and prev_best >= 4.0 and (prev_best - cur_score) >= 0.5)
    round_cap = bool(cur_round >= 3 and prev_best is not None and cur_score is not None and (cur_score - prev_best) < 0.5)
    code = "SCORE_REGRESSION_REVERT" if regressed else ("REVIEW_ROUND_CAP" if round_cap else "")
    advice = ""
    if regressed:
        advice = (
            f"STOP (SCORE_REGRESSION_REVERT): score dropped from peak {prev_best:.1f} (sha={prev_best_sha or '?'}) "
            f"to {cur_score:.1f} ({delta:+.1f}). Stop stacking single-review patches — run `rds review <draft> --compare <best_snapshot>` "
            "to audit contribution dilution and revert if the baseline wins."
        )
    elif round_cap:
        advice = (
            f"STOP (REVIEW_ROUND_CAP): {cur_round} consecutive single-review rounds without gaining >=0.5 over peak "
            f"{prev_best:.1f}. Freeze headline rewrites and run `rds review --compare` against the best draft first."
        )
    return {
        "regression": regressed,
        "round_cap_exceeded": round_cap,
        "code": code,
        "prev_best_score_6": prev_best,
        "prev_best_sha": prev_best_sha,
        "best_score_6": new_best,
        "best_manuscript_sha": new_best_sha,
        "review_round": cur_round,
        "delta_vs_best": delta,
        "advice": advice,
    }


def build_triage(
    reviews: list[dict],
    *,
    prev_summary: dict | None = None,
    cur_score: float | None = None,
    cur_sha: str = "",
    tier: str = "all",
    freeze: bool = False,
    panel_complete: bool = True,
) -> dict:
    """Split defects (`[EVIDENCE]` vs `[STORY/PROSE]`), surface amplification moves & single-authority tier routing."""
    ev, prose, amplifies, buried, big_discs, cs_counters, ai_tells = [], [], [], [], [], [], []
    undersold = patchwork_bloat_votes = ai_slop_votes = 0
    ai_risk_rank = {"unknown": -1, "low": 0, "medium": 1, "high": 2}
    max_ai_risk = "unknown"
    valid_reviews = [r for r in reviews if r.get("ok")]
    for r in valid_reviews:
        if str(r.get("claim_alignment") or "").lower() == "undersold":
            undersold += 1
        if r.get("patchwork_bloat_flag") is True:
            patchwork_bloat_votes += 1
        r_ai = str(r.get("ai_slop_risk") or "unknown").lower()
        r_ai = r_ai if r_ai in ai_risk_rank else "unknown"
        if ai_risk_rank[r_ai] > ai_risk_rank[max_ai_risk]:
            max_ai_risk = r_ai
        if r_ai in ("medium", "high"):
            ai_slop_votes += 1
        ai_tells.extend(as_str_list(r.get("ai_slop_tells")))
        if str(r.get("big_discovery_one_liner") or "").strip():
            big_discs.append(str(r["big_discovery_one_liner"]).strip())
        if str(r.get("common_sense_counterexample") or "").strip():
            cs_counters.append(str(r["common_sense_counterexample"]).strip())
        for b in (r.get("blockers") or []):
            (ev if b.get("kind") == "evidence" else prose).append(b)
        amplifies.extend(r.get("amplify_moves") or [])
        buried.extend(r.get("buried_assets") or [])
    fatal_ev = [b for b in ev if b.get("severity") in ("fatal", "critical", "major")]
    non_exp_fixes = [b for b in fatal_ev if b.get("cheapest_fix") in ("change-premise", "narrow", "delete", "reword-definition", "reaggregate")]
    has_amp = bool(amplifies or buried or undersold)
    triage: dict[str, Any] = {
        "recommended_gate": "continue_revision",
        "decision_state": "CONTINUE_CURRENT_TIER",
        "decision_reasons": [],
        "revision_order": ["amplify_first", "fix_blockers"] if has_amp else ["fix_blockers"],
        "evidence_blockers": ev,
        "prose_blockers": prose,
        "amplify_moves": amplifies,
        "buried_assets": list(dict.fromkeys(buried)),
        "big_discovery_one_liners": list(dict.fromkeys(big_discs)),
        "patchwork_bloat_flagged": patchwork_bloat_votes > 0,
        "common_sense_counterexamples": list(dict.fromkeys(cs_counters)),
        "ai_slop_risk": max_ai_risk,
        "ai_slop_tells": list(dict.fromkeys(ai_tells)),
        "counts": {
            "evidence": len(ev), "prose": len(prose), "fatal_or_major_evidence": len(fatal_ev),
            "claim_first_cheapest_fixes": len(non_exp_fixes), "amplify_moves": len(amplifies),
            "undersold": undersold, "patchwork_bloat": patchwork_bloat_votes,
            "common_sense_counterexamples": len(cs_counters), "ai_slop_flagged": ai_slop_votes,
        },
    }
    stall = detect_repeated_claim_stall(prev_summary, triage)
    triage["same_claim_stall"] = stall
    ok_scores = [float(r["score_6"]) for r in valid_reviews if isinstance(r.get("score_6"), (int, float))]
    eff_score = cur_score if cur_score is not None else (round(sum(ok_scores) / len(ok_scores), 2) if ok_scores else None)
    eff_tier = (tier or "all").strip().lower()
    if eff_tier not in REVIEW_TIERS:
        eff_tier = "all"
    sub_avg: dict[str, float] = {}
    dim_votes: dict[str, int] = {}
    for k in ("method", "novelty", "exposition", "question_tension", "evidence_validity"):
        vals = [float((r.get("subscores") or {})[k]) for r in valid_reviews if isinstance((r.get("subscores") or {}).get(k), (int, float))]
        dim_votes[k] = len(vals)
        if vals:
            sub_avg[k] = round(sum(vals) / len(vals), 2)
    triage["subscores"] = sub_avg
    triage["dimension_votes"] = dim_votes
    reg_metric = sub_avg.get(eff_tier) if eff_tier in ("method", "novelty", "exposition") and eff_tier in sub_avg else eff_score
    reg = detect_score_regression(prev_summary, reg_metric, cur_sha=cur_sha, cur_tier=eff_tier)
    triage["regression_guard"] = reg

    merged_tiers: dict[str, float] = {}
    prev_sha = str((prev_summary or {}).get("manuscript_sha") or "") if isinstance(prev_summary, dict) else ""
    same_sha = (not cur_sha) or (not prev_sha) or (cur_sha == prev_sha)
    allow_inherit = (not freeze) and same_sha
    if allow_inherit and isinstance(prev_summary, dict):
        prev_ts = prev_summary.get("tier_scores") or prev_summary.get("subscores") or {}
        for k in ("method", "novelty", "exposition"):
            if isinstance(prev_ts.get(k), (int, float)):
                merged_tiers[k] = round(float(prev_ts[k]), 2)
    if eff_tier in ("method", "novelty", "exposition"):
        if eff_tier in sub_avg:
            merged_tiers[eff_tier] = sub_avg[eff_tier]
    else:
        merged_tiers.update(sub_avg)
    tier_vals = [merged_tiers[k] for k in ("method", "novelty", "exposition") if k in merged_tiers]
    composite_score = round(sum(tier_vals) / len(tier_vals), 2) if tier_vals else eff_score

    esc_rank = {"none": 0, "rollback_to_tier2": 1, "rollback_to_tier1": 2}
    esc_target = "none"
    esc_reasons: list[str] = []
    for r in valid_reviews:
        en = str(r.get("escalation_needed") or "none").lower()
        if esc_rank.get(en, 0) > esc_rank[esc_target]:
            esc_target = en
        er = str(r.get("escalation_reason") or "").strip()
        if en in ("rollback_to_tier1", "rollback_to_tier2") and er:
            esc_reasons.append(er)
    prev_pending_rb = str((prev_summary or {}).get("pending_rollback") or "").strip().lower() if isinstance(prev_summary, dict) else ""
    if prev_pending_rb in ("method", "novelty") and esc_target == "none":
        esc_target = "rollback_to_tier1" if prev_pending_rb == "method" else "rollback_to_tier2"
        esc_reasons.append(f"unapproved pending_rollback={prev_pending_rb} in review history")

    m_sc, n_sc, e_sc = merged_tiers.get("method"), merged_tiers.get("novelty"), merged_tiers.get("exposition")
    qt_sc, ev_sc = merged_tiers.get("question_tension"), merged_tiers.get("evidence_validity")
    all_three_pass = all(isinstance(v, (int, float)) and v >= 4.5 for v in (m_sc, n_sc, e_sc)) and (qt_sc is None or qt_sc >= 4.5) and (ev_sc is None or ev_sc >= 4.5)
    req_freeze_dims = ("method", "novelty", "exposition", "question_tension", "evidence_validity")
    freeze_dims_ok = bool(valid_reviews) and all(dim_votes[k] == len(valid_reviews) for k in req_freeze_dims)
    if freeze:
        all_three_pass = all(isinstance(v, (int, float)) and v >= 4.5 for v in (m_sc, n_sc, e_sc, qt_sc, ev_sc))
    reasons: list[str] = []
    if not valid_reviews:
        reasons.append("no_valid_reviews")
    if freeze and not panel_complete:
        reasons.append("incomplete_freeze_panel")
    if freeze and not freeze_dims_ok:
        reasons.append("missing_freeze_subscores")
    if esc_target != "none":
        reasons.append(f"escalation:{esc_target}")
    if stall["same_claim_stall"]:
        reasons.append("same_claim_stall")
    if reg["regression"]:
        reasons.append("score_regression")
    if reg["round_cap_exceeded"]:
        reasons.append("round_cap_exceeded")
    if fatal_ev:
        reasons.append("fatal_or_major_evidence")
    if m_sc is not None and m_sc < 4.5:
        reasons.append("method_below_threshold")
    if ev_sc is not None and ev_sc < 4.5:
        reasons.append("evidence_validity_below_threshold")
    if patchwork_bloat_votes > 0:
        reasons.append("patchwork_bloat")
    if n_sc is not None and n_sc < 4.5:
        reasons.append("novelty_below_threshold")
    if qt_sc is not None and qt_sc < 4.5:
        reasons.append("question_tension_below_threshold")
    if prose or has_amp or ai_slop_votes > 0 or (e_sc is not None and e_sc < 4.5):
        reasons.append("exposition_or_prose_work")
    if eff_score is not None and eff_score < 4.5:
        reasons.append("overall_below_threshold")

    # Single authoritative state machine (all gate/track/loop outputs derive strictly from `state`).
    if not valid_reviews or (freeze and (not panel_complete or not freeze_dims_ok)):
        state = "INCOMPLETE_PANEL"
        rec_gate, rec_track, loop_dec, next_tier = "incomplete_panel", "incomplete_panel", "incomplete_panel", eff_tier
    elif esc_target != "none":
        state = "PENDING_HUMAN_ROLLBACK"
        rb_dest = "method" if esc_target == "rollback_to_tier1" else "novelty"
        rec_gate, rec_track, loop_dec, next_tier = "pause_for_human_rollback", f"rollback_{rb_dest}", "pause_for_human_rollback", rb_dest
    elif stall["same_claim_stall"] or reg["regression"] or reg["round_cap_exceeded"]:
        state = "REGRESSION_OR_ROUND_CAP"
        rec_gate = "stop_rethink_claim" if stall["same_claim_stall"] else ("revert_or_compare_baseline" if reg["regression"] else "compare_against_best_before_editing")
        rec_track = "pause_for_regression_compare"
        loop_dec, next_tier = "pause_for_regression_compare", eff_tier
    elif fatal_ev or (m_sc is not None and m_sc < 4.5) or (ev_sc is not None and ev_sc < 4.5):
        state = "EVIDENCE_BLOCKED"
        rec_gate = "claim_before_code_triage" if (fatal_ev and len(non_exp_fixes) == len(fatal_ev)) else "return_to_experiment_loop"
        rec_track, loop_dec, next_tier = "track1_method_upgrade", "continue_current_tier", eff_tier
    elif patchwork_bloat_votes > 0 or (n_sc is not None and n_sc < 4.5) or (qt_sc is not None and qt_sc < 4.5):
        state = "STRUCTURE_REVISION"
        rec_gate, rec_track, loop_dec, next_tier = "prose_polish", "track2_structural_refactor", "continue_current_tier", eff_tier
    elif eff_tier == "method" and m_sc is not None and m_sc >= 4.5 and (eff_score is None or eff_score >= 4.5):
        state = "ADVANCE_TIER"
        rec_gate, rec_track, loop_dec, next_tier = "advance_next_tier", "advance_to_novelty", "advance_next_tier", "novelty"
    elif eff_tier == "novelty" and n_sc is not None and n_sc >= 4.5 and (eff_score is None or eff_score >= 4.5):
        state = "ADVANCE_TIER"
        rec_gate, rec_track, loop_dec, next_tier = "advance_next_tier", "advance_to_exposition", "advance_next_tier", "exposition"
    elif prose or has_amp or ai_slop_votes > 0 or (e_sc is not None and e_sc < 4.5):
        state = "PROSE_REVISION"
        rec_gate, rec_track, loop_dec, next_tier = "prose_polish", "track3_bounded_polish", "continue_current_tier", eff_tier
    elif eff_tier in ("exposition", "all") and eff_score is not None and eff_score >= 4.5 and all_three_pass and (all(str(r.get("ai_slop_risk") or "unknown").lower() == "low" for r in valid_reviews) if freeze else max_ai_risk in ("low", "unknown")):
        state = "READY_TO_FREEZE"
        rec_gate, rec_track, loop_dec, next_tier = "ready_to_freeze", "ready_to_freeze", "ready_for_stage3_final", "stage3_final"
    else:
        state = "CONTINUE_CURRENT_TIER"
        rec_gate, rec_track, loop_dec, next_tier = "continue_revision", f"continue_{eff_tier}", "continue_current_tier", eff_tier

    triage["decision_state"] = state
    triage["decision_reasons"] = reasons
    triage["recommended_gate"] = rec_gate
    triage["recommended_track"] = rec_track
    triage["scoreboard"] = {
        "overall_score_6": eff_score,
        "composite_score_6": composite_score,
        "best_score_6": reg["best_score_6"],
        "delta_vs_best": reg["delta_vs_best"],
        "method": m_sc, "novelty": n_sc, "exposition": e_sc, "question_tension": qt_sc, "evidence_validity": ev_sc,
        "current_tier": eff_tier,
        "next_tier": next_tier,
        "loop_decision": loop_dec,
        "decision_state": state,
        "panel_complete": bool(panel_complete and valid_reviews and (freeze_dims_ok if freeze else True)),
        "escalation_needed": esc_target,
        "escalation_reasons": list(dict.fromkeys(esc_reasons)),
    }
    return triage


def pairwise_verdict(votes: dict[str, int], *, first_n: int = 3, max_n: int = 5) -> tuple[str, str]:
    """3->5 sequential blind pairwise ratchet with contribution-salience & simplicity tie-break."""
    w = int(votes.get("candidate", 0))
    l = int(votes.get("baseline", 0))
    t = int(votes.get("tie", 0))
    n = w + l + t
    regress = int(votes.get("candidate_soundness_regressions", 0))
    dilutions = int(votes.get("candidate_contribution_dilutions", 0))
    simpler = int(votes.get("candidate_simpler", 0))
    salience = int(votes.get("candidate_salience_wins", 0))
    tally = f"{w}W/{l}L/{t}T"
    if n < first_n:
        return "need_more", f"only {n} judge(s); need >= {first_n}"
    if regress * 2 > n:
        return "revert_soundness_regression", f"majority ({regress}/{n}) flagged soundness regression in candidate"
    if dilutions * 2 > n:
        return "revert_contribution_dilution", f"majority ({dilutions}/{n}) flagged contribution dilution in candidate"
    if w - l >= 2:
        return "keep_candidate", f"candidate ahead by >= 2 votes ({tally})"
    if l - w >= 2:
        return "keep_baseline", f"baseline ahead by >= 2 votes ({tally})"
    if n < max_n:
        return "need_more", f"inconclusive after {n} judges ({tally}); run up to {max_n}"
    if (simpler * 2 > n or salience * 2 > n) and regress == 0 and dilutions == 0:
        basis = f"{salience}/{n} sharper contribution" if salience * 2 > n else f"{simpler}/{n} simpler"
        return "keep_candidate", f"tie after {n} judges ({tally}) broken by {basis} (0 regressions, 0 dilutions)"
    return "keep_baseline", f"inconclusive after {n} judges ({tally}) without clean win ({simpler}/{n} simpler, {salience}/{n} salience, {regress} reg, {dilutions} dil)"
