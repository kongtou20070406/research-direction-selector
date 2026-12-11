"""Claim-first review triage, blocker normalization, repeated-claim stall detection & 3->5 pairwise verdict."""

from __future__ import annotations

import json
import re
from typing import Any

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
MAX_MAJOR_BLOCKERS = 5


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
    ai_risk_raw = str(obj.get("ai_slop_risk") or "low").strip().lower()
    ai_slop_risk = ai_risk_raw if ai_risk_raw in ("low", "medium", "high") else "low"
    ai_slop_tells = as_str_list(obj.get("ai_slop_tells"))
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


def build_triage(reviews: list[dict], *, prev_summary: dict | None = None) -> dict:
    """Split defects (`[EVIDENCE]` vs `[STORY/PROSE]`), surface amplification moves & cheapest-fix priority."""
    ev, prose, amplifies, buried, big_discs, cs_counters, ai_tells = [], [], [], [], [], [], []
    undersold = 0
    patchwork_bloat_votes = 0
    ai_risk_rank = {"low": 0, "medium": 1, "high": 2}
    max_ai_risk = "low"
    ai_slop_votes = 0
    for r in reviews:
        if not r.get("ok"):
            continue
        if str(r.get("claim_alignment") or "").lower() == "undersold":
            undersold += 1
        if r.get("patchwork_bloat_flag") is True:
            patchwork_bloat_votes += 1
        r_ai = str(r.get("ai_slop_risk") or "low").lower()
        if ai_risk_rank.get(r_ai, 0) > ai_risk_rank[max_ai_risk]:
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
    if fatal_ev:
        gate = "claim_before_code_triage" if len(non_exp_fixes) == len(fatal_ev) and non_exp_fixes else "return_to_experiment_loop"
    else:
        gate = "prose_polish" if (prose or has_amp or ai_slop_votes > 0) else "ready_to_freeze"
    triage = {
        "recommended_gate": gate,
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
            "evidence": len(ev),
            "prose": len(prose),
            "fatal_or_major_evidence": len(fatal_ev),
            "claim_first_cheapest_fixes": len(non_exp_fixes),
            "amplify_moves": len(amplifies),
            "undersold": undersold,
            "patchwork_bloat": patchwork_bloat_votes,
            "common_sense_counterexamples": len(cs_counters),
            "ai_slop_flagged": ai_slop_votes,
        },
    }
    stall = detect_repeated_claim_stall(prev_summary, triage)
    triage["same_claim_stall"] = stall
    if stall["same_claim_stall"]:
        triage["recommended_gate"] = "stop_rethink_claim"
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
