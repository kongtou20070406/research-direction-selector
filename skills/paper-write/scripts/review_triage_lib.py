"""Claim-first review triage, blocker normalization, repeated-claim stall detection & 3->5 pairwise verdict."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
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
    raw_sub = obj.get("subscores") if isinstance(obj.get("subscores"), dict) else {}
    subscores: dict[str, float] = {}
    for k in ("method", "novelty", "exposition"):
        try:
            v = float(raw_sub[k])
            if 1.0 <= v <= 6.0:
                subscores[k] = round(v, 2)
        except (KeyError, TypeError, ValueError):
            pass
    esc_raw = str(obj.get("escalation_needed") or "none").strip().lower()
    escalation_needed = esc_raw if esc_raw in ESCALATION_ENUM else "none"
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
    norm = str(target_path.expanduser().resolve()).lower()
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


def save_review_history(target_path: Path, summary: dict, *, history_dir: Path | None = None) -> None:
    p = history_file_for_target(target_path, history_dir)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        prev = load_review_history(target_path, history_dir=history_dir) or {}
        sb = summary.get("scoreboard") or (summary.get("triage") or {}).get("scoreboard") or {}
        snap = {
            "target": str(target_path.expanduser().resolve()),
            "manuscript_sha": summary.get("manuscript_sha", ""),
            "consensus_score_6": summary.get("consensus_score_6"),
            "composite_score_6": sb.get("composite_score_6", summary.get("consensus_score_6")),
            "best_score_6": summary.get("best_score_6"),
            "best_manuscript_sha": summary.get("best_manuscript_sha", ""),
            "review_round": int(summary.get("review_round") or 1),
            "current_tier": str(sb.get("next_tier") or summary.get("tier") or "all"),
            "tier_scores": {k: sb[k] for k in ("method", "novelty", "exposition") if isinstance(sb.get(k), (int, float))},
            "rollback_history": list(prev.get("rollback_history") or []),
            "triage": {"evidence_blockers": (summary.get("triage") or {}).get("evidence_blockers") or []},
        }
        p.write_text(json.dumps(snap, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass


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
    prev = load_review_history(target_path, history_dir=history_dir) or {}
    from_tier = str(prev.get("current_tier") or "exposition")
    hist = list(prev.get("rollback_history") or [])
    hist.append({"from_tier": from_tier, "to_tier": dest, "reason": reason.strip() or "author requested rollback"})
    snap = {
        "target": str(target_path.expanduser().resolve()),
        "manuscript_sha": prev.get("manuscript_sha", ""),
        "consensus_score_6": prev.get("consensus_score_6"),
        "composite_score_6": prev.get("composite_score_6"),
        "best_score_6": prev.get("best_score_6"),
        "best_manuscript_sha": prev.get("best_manuscript_sha", ""),
        "review_round": 0,
        "current_tier": dest,
        "tier_scores": dict(prev.get("tier_scores") or {}),
        "rollback_history": hist[-20:],
        "triage": prev.get("triage") or {"evidence_blockers": []},
    }
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(snap, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"ok": True, "action": "manual_rollback", "from_tier": from_tier, "current_tier": dest, "best_score_6": snap["best_score_6"], "reason": hist[-1]["reason"]}


def reset_review_round_on_compare(target_path: Path, *, history_dir: Path | None = None) -> None:
    p = history_file_for_target(target_path, history_dir)
    if not p.is_file():
        return
    try:
        obj = json.loads(p.read_text(encoding="utf-8-sig"))
        if isinstance(obj, dict):
            obj["review_round"] = 0
            p.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except (OSError, ValueError):
        pass


def detect_score_regression(
    prev_summary: dict | None,
    cur_score: float | None,
    *,
    cur_sha: str = "",
    cur_tier: str = "all",
) -> dict[str, Any]:
    """Brake on >=0.5 score drop from a >=4.0 peak or >=3 consecutive rounds in the same tier without `--compare`."""
    prev_best: float | None = None
    prev_best_sha = ""
    prev_round = 0
    prev_tier = ""
    if isinstance(prev_summary, dict):
        prev_tier = str(prev_summary.get("current_tier") or prev_summary.get("tier") or "")
        prev_ts = prev_summary.get("tier_scores") if isinstance(prev_summary.get("tier_scores"), dict) else {}
        same_scope = (cur_tier == "all") or (not prev_tier) or (prev_tier == cur_tier)
        if same_scope:
            cands = [prev_summary.get("best_score_6"), prev_summary.get("consensus_score_6")]
            vals = [float(x) for x in cands if isinstance(x, (int, float))]
            if vals:
                prev_best = max(vals)
            prev_round = int(prev_summary.get("review_round") or (1 if prev_best is not None else 0))
        else:
            t_val = prev_ts.get(cur_tier)
            prev_best = float(t_val) if isinstance(t_val, (int, float)) else None
            prev_round = 0
        prev_best_sha = str(prev_summary.get("best_manuscript_sha") or prev_summary.get("manuscript_sha") or "")

    cur_round = prev_round + 1
    # Overall historical best stays monotonic across tiers so baseline anchor is never lost
    hist_best_vals = [float(x) for x in ([prev_summary.get("best_score_6"), prev_summary.get("consensus_score_6")] if isinstance(prev_summary, dict) else []) if isinstance(x, (int, float))]
    overall_prev_best = max(hist_best_vals) if hist_best_vals else None
    new_best = overall_prev_best
    new_best_sha = prev_best_sha
    if cur_score is not None and (new_best is None or cur_score >= new_best):
        new_best = round(float(cur_score), 2)
        new_best_sha = cur_sha or prev_best_sha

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
) -> dict:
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
    ok_scores = [float(r["score_6"]) for r in reviews if r.get("ok") and isinstance(r.get("score_6"), (int, float))]
    eff_score = cur_score if cur_score is not None else (round(sum(ok_scores) / len(ok_scores), 2) if ok_scores else None)
    eff_tier = (tier or "all").strip().lower()
    if eff_tier not in REVIEW_TIERS:
        eff_tier = "all"
    reg = detect_score_regression(prev_summary, eff_score, cur_sha=cur_sha, cur_tier=eff_tier)
    triage["regression_guard"] = reg
    sub_avg: dict[str, float] = {}
    for k in ("method", "novelty", "exposition"):
        vals = [float((r.get("subscores") or {})[k]) for r in reviews if r.get("ok") and isinstance((r.get("subscores") or {}).get(k), (int, float))]
        if vals:
            sub_avg[k] = round(sum(vals) / len(vals), 2)
    triage["subscores"] = sub_avg
    merged_tiers: dict[str, float] = {}
    if isinstance(prev_summary, dict):
        prev_ts = prev_summary.get("tier_scores") or prev_summary.get("subscores") or {}
        for k in ("method", "novelty", "exposition"):
            if isinstance(prev_ts.get(k), (int, float)):
                merged_tiers[k] = round(float(prev_ts[k]), 2)
    merged_tiers.update(sub_avg)
    if eff_tier in ("method", "novelty", "exposition") and eff_tier not in sub_avg and eff_score is not None:
        merged_tiers[eff_tier] = round(float(eff_score), 2)
    tier_vals = [merged_tiers[k] for k in ("method", "novelty", "exposition") if k in merged_tiers]
    composite_score = round(sum(tier_vals) / len(tier_vals), 2) if tier_vals else eff_score

    esc_rank = {"none": 0, "rollback_to_tier2": 1, "rollback_to_tier1": 2}
    esc_target = "none"
    esc_reasons: list[str] = []
    for r in reviews:
        if not r.get("ok"):
            continue
        en = str(r.get("escalation_needed") or "none").lower()
        if esc_rank.get(en, 0) > esc_rank[esc_target]:
            esc_target = en
        er = str(r.get("escalation_reason") or "").strip()
        if en != "none" and er:
            esc_reasons.append(er)

    if fatal_ev or (merged_tiers.get("method") is not None and merged_tiers["method"] < 4.5):
        rec_track = "track1_method_upgrade"
    elif patchwork_bloat_votes > 0 or (merged_tiers.get("novelty") is not None and merged_tiers["novelty"] < 4.5):
        rec_track = "track2_structural_refactor"
    elif prose or has_amp or ai_slop_votes > 0 or (merged_tiers.get("exposition") is not None and merged_tiers["exposition"] < 4.5):
        rec_track = "track3_bounded_polish"
    else:
        rec_track = "ready_to_freeze"
    triage["recommended_track"] = rec_track

    if esc_target != "none":
        loop_dec = "pause_for_human_rollback"
        next_tier = "method" if esc_target == "rollback_to_tier1" else "novelty"
    elif stall["same_claim_stall"] or reg["regression"] or reg["round_cap_exceeded"]:
        loop_dec = "pause_for_regression_compare"
        next_tier = eff_tier
    elif eff_tier == "method" and eff_score is not None and eff_score >= 4.5 and not fatal_ev:
        loop_dec = "advance_next_tier"
        next_tier = "novelty"
    elif eff_tier == "novelty" and eff_score is not None and eff_score >= 4.5 and patchwork_bloat_votes == 0:
        loop_dec = "advance_next_tier"
        next_tier = "exposition"
    elif (
        eff_tier in ("exposition", "all")
        and eff_score is not None
        and eff_score >= 4.5
        and not fatal_ev
        and max_ai_risk == "low"
        and all(v >= 4.5 for v in tier_vals)
    ):
        loop_dec = "ready_for_stage3_final"
        next_tier = "stage3_final"
    else:
        loop_dec = "continue_current_tier"
        next_tier = eff_tier

    triage["scoreboard"] = {
        "overall_score_6": eff_score,
        "composite_score_6": composite_score,
        "best_score_6": reg["best_score_6"],
        "delta_vs_best": reg["delta_vs_best"],
        "method": merged_tiers.get("method"),
        "novelty": merged_tiers.get("novelty"),
        "exposition": merged_tiers.get("exposition"),
        "current_tier": eff_tier,
        "next_tier": next_tier,
        "loop_decision": loop_dec,
        "escalation_needed": esc_target,
        "escalation_reasons": list(dict.fromkeys(esc_reasons)),
    }
    if stall["same_claim_stall"]:
        triage["recommended_gate"] = "stop_rethink_claim"
    elif reg["regression"]:
        triage["recommended_gate"] = "revert_or_compare_baseline"
    elif esc_target != "none":
        triage["recommended_gate"] = "pause_for_human_rollback"
    elif reg["round_cap_exceeded"] and triage["recommended_gate"] in ("prose_polish", "claim_before_code_triage"):
        triage["recommended_gate"] = "compare_against_best_before_editing"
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
