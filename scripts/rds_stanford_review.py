"""Stanford-style human-first peer review renderer (`rds_stanford_review.py`, stdlib-only, 0 LLM tokens).

Transforms structured RDS review/outline/reader JSON into a calm, decision-oriented peer review report
modeled on Stanford PaperReview.ai & Liang & Zou (NEJM AI 2024):
  1. Paper Summary & Core Bet
  2. Significance, Novelty & Literature Context
  3. Potential Reasons for Acceptance (Strengths)
  4. Potential Reasons for Rejection (Evidence Gaps vs. Paper-vs-Lab-Report Readability Friction)
  5. Actionable Revision Roadmap (AI Auto-Fix Queue vs. <=2 High-Leverage Human Decisions)
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

_DELETE_ACTION_RE = re.compile(
    r"\b(?:delete|remove|drop|cut)\b[^.\n]{0,45}\b(?:sentence|paragraph|claim|line|clause)s?\b", re.I
)
_EXPERIMENT_ACTION_RE = re.compile(
    r"\b(?:train|retrain|fine-?tune|run\s+(?:an?\s+)?(?:additional|matched|new|full)?\s*"
    r"(?:control|ablation|experiment|sweep|seed|probe)|"
    r"add\s+(?:an?\s+)?(?:matched\s+)?(?:baseline|control|ablation|variant|measurement|probe)|"
    r"recomput\w+|measure\s+(?:latency|memory|throughput|erf|runtime)|"
    r"evaluate\s+(?:on|across)\s+(?:additional|held-out|new))\b",
    re.I,
)
_TRAIN_RUN_RE = re.compile(
    r"\b(?:train|retrain|fine-?tune|pretrain|2x2|2×2|factorial|multi-seed|full\s+(?:sweep|run))\b", re.I
)
_ZERO_TRAIN_PROBE_RE = re.compile(
    r"\b(?:measurement|cached|latency|vram|memory|throughput|recomput\w+|erf|gradient|inference|"
    r"probe|audit|check\s+(?:table|checkpoint)|existing\s+checkpoint|without\s+retrain)\b",
    re.I,
)


def _is_delete_proposal(item: dict[str, Any]) -> bool:
    cf = str(item.get("cheapest_fix") or "").strip().lower()
    if cf == "delete":
        return True
    return bool(_DELETE_ACTION_RE.search(f"{item.get('fix') or ''} {item.get('issue') or ''}"))


def _is_scope_reframe(item: dict[str, Any]) -> bool:
    return str(item.get("cheapest_fix") or "").strip().lower() == "amputate-reframe" and not _is_delete_proposal(item)


def _classify_compute_roi(text: str, *, cheapest_fix: str = "") -> tuple[int, str]:
    cf = (cheapest_fix or "").strip().lower()
    if cf in ("reaggregate", "reword-definition", "check-table", "verify", "amputate-reframe"): return (0, "Tier 0 · 0-compute / Table Check")
    if cf == "narrow": return (1, "Tier 0b · Scope/Remark Calibration (keep out of Abstract; prefer 5-min proof/control elevation first)")
    if _TRAIN_RUN_RE.search(text): return (2, "Tier 2 · Training Run (check existing tables first)")
    if _ZERO_TRAIN_PROBE_RE.search(text): return (1, "Tier 1 · ~1-min Zero-Training Probe")
    return (2, "Tier 2 · Experiment / Control") if (cf == "experiment" or _EXPERIMENT_ACTION_RE.search(text)) else (0, "Tier 0 · 0-compute / Scope")


def _atomic_spans(s: str) -> list[tuple[int, int, str]]:
    spans: list[tuple[int, int, str]] = []
    i, n = 0, len(s)
    while i < n:
        if s[i] == "\\" and i + 1 < n:
            i += 2; continue
        if s[i] == "`":
            j = i
            while j < n and s[j] == "`": j += 1
            delim = s[i:j]
            k = s.find(delim, j)
            end = k + len(delim) if k != -1 else n
            spans.append((i, end, delim)); i = end; continue
        if s[i] == "$":
            delim = "$$" if s[i : i + 2] == "$$" else "$"
            j = i + len(delim)
            while j < n:
                if s[j] == "\\" and j + 1 < n: j += 2; continue
                if s.startswith(delim, j): j += len(delim); break
                j += 1
            spans.append((i, j, delim)); i = j; continue
        i += 1
    return spans


def _clean(val: Any, limit: int = 380) -> str:
    s = " ".join(str("" if val is None else val).splitlines()).strip()
    if len(s) <= limit:
        return s
    half, spans = max(24, limit // 2), _atomic_spans(s)
    in_span = lambda pos: any(a < pos < b for a, b, _ in spans)
    best_sent = -1
    for sep in (". ", "! ", "? "):
        hi = limit + 1
        while hi > half:
            pos = s.rfind(sep, half, hi)
            if pos < half:
                break
            if not in_span(pos):
                best_sent = max(best_sent, pos)
                break
            hi = pos
    if best_sent >= half:
        return s[: best_sent + 1].rstrip()
    max_cut = max(1, limit - 3)
    cut = s.rfind(" ", 0, max_cut + 1)
    if cut < max(1, limit // 3):
        cut = max_cut
    for a, b, delim in spans:
        if a < cut < b:
            if a > 0 and (pref := s[:a].rstrip(" ,;:-")):
                return pref + "..."
            return s[: max(1, limit - 3 - len(delim))].rstrip(" ,;:-") + "..." + delim
    return s[:cut].rstrip(" ,;:-") + "..."


def _as_list(val: Any) -> list[Any]:
    return list(val) if isinstance(val, list) else ([] if val in (None, "") else [val])


def _overall_outlook(payload: dict[str, Any], *, ev_gaps: list[dict[str, Any]], exp_frictions: list[dict[str, Any]]) -> str:
    mode = str(payload.get("mode") or "review")
    if payload.get("hard_stop"):
        return f"Paused ({payload['hard_stop']})"
    if payload.get("freeze_allowed") is True and payload.get("ok", True):
        return "Ready for Submission Freeze"
    if ev_gaps:
        return f"Major Revision — Resolve {len(ev_gaps)} Scientific/Evidence Gap(s) First"
    if exp_frictions or not payload.get("ok", True):
        return f"Borderline / Revise Exposition — {max(1, len(exp_frictions))} Readability/Structural Fix(es)"
    if mode in ("outline", "reader"):
        return "Clean Structural & Cold-Read Pass — Ready for Polish"
    return "Strong / Minor Polish"


def _collect_items(payload: dict[str, Any]) -> dict[str, Any]:
    reviews = [r for r in _as_list(payload.get("reviews")) if isinstance(r, dict) and r.get("ok")]
    triage = payload.get("triage") if isinstance(payload.get("triage"), dict) else {}
    prior_art = [p for p in _as_list(payload.get("prior_art")) if isinstance(p, dict)]
    adv = payload.get("advisor") if isinstance(payload.get("advisor"), dict) else {}
    summaries = [_clean(r.get("summary"), 520) for r in reviews if _clean(r.get("summary"))]
    core_bets = [c for r in reviews if (c := _clean(r.get("peak_contribution") or r.get("big_discovery_one_liner"), 400))]
    if not summaries and adv:
        hrv = adv.get("human_reader_verdict") if isinstance(adv.get("human_reader_verdict"), dict) else {}
        if vr := _clean(adv.get("verdict_reason"), 520):
            summaries.append(vr)
        if not core_bets and (cf := _clean(hrv.get("coffee_test_one_liner"), 400)):
            core_bets.append(cf)
    if not summaries:
        gv = (payload.get("global_editor") or {}).get("verdict") if isinstance(payload.get("global_editor"), dict) else {}
        ov = payload.get("verdict") if isinstance(payload.get("verdict"), dict) else {}
        if s0 := _clean(gv.get("narrative_spine") or ov.get("top_structural_defect") or payload.get("message"), 420):
            summaries.append(s0)
    strengths = list(dict.fromkeys(cs for r in reviews for s in _as_list(r.get("strengths")) if (cs := _clean(s, 380))))
    ev_gaps, exp_frictions, auto_fixes, human_decisions = [], [], [], []
    if adv and not reviews:
        for amp in _as_list(adv.get("amputate_list")):
            if isinstance(amp, dict):
                loc, what, why = _clean(amp.get("where_it_lives") or "Advisor", 64), _clean(amp.get("what_to_cut"), 180), _clean(amp.get("why_patching_hurts_spine"), 200)
                exp_frictions.append({"location": loc, "issue": f"Amputate `{what}`: {why}", "destination": "amputate"})
                human_decisions.append((-1, f"[Delete Decision: Keep / Relocate / Delete] [{loc}] {what} — {why}"))
        for tx in _as_list(adv.get("taxonomy_audit")):
            if isinstance(tx, dict) and (tx.get("status") in ("unsupported_claim", "decorative_bloat", "unknown") or tx.get("headline_attribution_ok") is False):
                leg, st_t = _clean(tx.get("leg"), 80), _clean(tx.get("status"), 32)
                exp_frictions.append({"location": f"Taxonomy/{leg}", "issue": f"Taxonomy leg `{leg}` flagged `{st_t}`", "destination": "in_place"})
                auto_fixes.append(f"[Taxonomy/{st_t}] Calibrate attribution for `{leg}`")
        for opt in _as_list(adv.get("reframe_options")):
            if isinstance(opt, dict):
                lbl = _clean(opt.get("label") or opt.get("kind") or "Reframe", 32)
                human_decisions.append((0, f"[Advisor Reframe/{lbl}] {_clean(opt.get('proposed_title'), 100)}: {_clean(opt.get('one_line_spine'), 180)}"))
        for bet in _as_list(adv.get("high_leverage_bets")):
            if isinstance(bet, dict) and (act := _clean(bet.get("action"), 200)):
                rank, tier_lbl = _classify_compute_roi(act, cheapest_fix="experiment")
                human_decisions.append((rank, f"[Advisor Bet | {tier_lbl} | {_clean(bet.get('compute_cost') or '?', 32)}] {act}"))
    for b in _as_list(triage.get("evidence_blockers")):
        if isinstance(b, dict):
            ev_gaps.append(b)
            body = _clean(b.get("fix") or b.get("issue"), 360)
            if body:
                loc = _clean(b.get("location") or "Evidence", 64)
                rank, tier_lbl = _classify_compute_roi(
                    f"{b.get('fix') or ''} {b.get('cheapest_fix_why') or ''}",
                    cheapest_fix=str(b.get("cheapest_fix") or ""),
                )
                human_decisions.append((rank, f"[{tier_lbl}] [{loc}] {body}"))
    for b in _as_list(triage.get("prose_blockers")):
        if isinstance(b, dict):
            exp_frictions.append(b)
            dst = _clean(b.get("destination") or "in_place", 28)
            loc = _clean(b.get("location") or "Prose", 64)
            body = _clean(b.get("fix") or b.get("issue"), 340)
            if _is_delete_proposal(b):
                human_decisions.append((-1, f"[Delete Decision: Keep / Relocate / Delete] [{loc}] {body}"))
            elif _is_scope_reframe(b):
                human_decisions.append((0, f"[Scope Reframe Decision | Tier 0] [{loc}] {body}"))
            else:
                auto_fixes.append(f"[Route -> {dst}] {loc}: {body}")

    # Pull raw weaknesses if triage had no explicit blockers
    if not ev_gaps and not exp_frictions:
        for r in reviews:
            for w in _as_list(r.get("weaknesses")):
                if cw := _clean(w, 360):
                    exp_frictions.append({"location": r.get("persona") or "Review", "issue": cw, "destination": "in_place"})

    # Front-read 2-pass causal semantic findings (from --mode outline)
    fr = payload.get("front_read") if isinstance(payload.get("front_read"), dict) else {}
    four_beat = fr.get("four_beat_funnel") if isinstance(fr.get("four_beat_funnel"), dict) else {}
    missing_beats = [_clean(b, 32) for b in _as_list(four_beat.get("missing_beats")) if _clean(b, 32)]
    if missing_beats:
        mb_s = ", ".join(missing_beats)
        exp_frictions.append({
            "location": "Abstract/Intro", "destination": "introduction",
            "issue": f"4-Beat Outsider Funnel missing {mb_s} (reader with zero background may lose thread)",
        })
        auto_fixes.append(f"[4-Beat Outsider Funnel] Restore missing beat(s) ({mb_s}) in Abstract/Intro")
    for u in _as_list(fr.get("undefined_forward_refs")):
        if not isinstance(u, dict):
            continue
        loc_u, q_u = _clean(u.get("location") or "Intro", 48), _clean(u.get("quote"), 120)
        req_h = bool(u.get("requires_human_commitment"))
        exp_frictions.append({
            "location": loc_u, "destination": "introduction", "requires_human_commitment": req_h,
            "issue": f"Undefined forward reference `{q_u}`: {_clean(u.get('why_confusing'), 240)}",
        })
        if req_h:
            human_decisions.append((0, f"[{loc_u}] Clarify scientific scope of `{q_u}`"))
        else:
            auto_fixes.append(f"[Intro Cold-Read] Introduce `{q_u}` before use in {loc_u}")
    for e in _as_list(fr.get("page1_evictions")):
        if isinstance(e, dict):
            ev_to, q_e, loc_e = _clean(e.get("evict_to") or "method", 24), _clean(e.get("quote"), 60), _clean(e.get("location") or "Intro", 28)
            auto_fixes.append(f"[Page-1 Firewall -> {ev_to}] Move `{q_e}` out of {loc_e}")
    for lt in _as_list(fr.get("lab_report_tells")):
        if isinstance(lt, dict):
            q_lt = _clean(lt.get("quote"), 60)
            exp_frictions.append({
                "location": _clean(lt.get("location") or "Prose", 32), "destination": "in_place",
                "issue": f"Lab-report register `{q_lt}`: {_clean(lt.get('why_lab_report'), 140)}",
            })
            auto_fixes.append(f"[Paper Register] Reframe `{_clean(q_lt, 55)}` around scientific insight rather than run log")
    for rp_item in _as_list(payload.get("rewrite_plan")):
        if isinstance(rp_item, dict):
            act = _clean(rp_item.get("action") or "rewrite_paragraph", 24)
            sec, gd = _clean(rp_item.get("section") or "Section", 32), _clean(rp_item.get("guidance") or "", 160)
            if act == "verify_source":
                human_decisions.append((0, f"[{sec}] Verify provenance/source: {gd}"))
            else:
                auto_fixes.append(f"[{act}] {sec}: {gd}")
    ca = payload.get("claim_audit") if isinstance(payload.get("claim_audit"), dict) else {}
    for uc in _as_list(ca.get("unsupported_claims"))[:4]:
        if isinstance(uc, dict):
            cid, prop = str(uc.get("claim_id") or "").strip(), _clean(uc.get("proposition"), 220)
            if prop or cid not in ("", "?"):
                ev_gaps.append({"location": _clean(uc.get("location") or "Claim", 48), "issue": f"Claim `{cid or '?'}` ({uc.get('verdict')}/{uc.get('grounding')}): {prop}"})
                human_decisions.append((0, f"[{cid or 'Claim'}] Confirm scope or supply missing evidence for: {prop}"))
    buried = list(dict.fromkeys(cb for r in reviews for ba in _as_list(r.get("buried_assets")) if (cb := _clean(ba, 340))))
    for r in reviews:
        for mu in _as_list(r.get("method_upgrade_ideas"))[:3]:
            if isinstance(mu, dict) and (sug := _clean(mu.get("suggestion"), 260)):
                kind_u, cost_u = _clean(mu.get("kind") or "elevate_theory", 24), _clean(mu.get("cost") or "~5-15m", 24)
                if _TRAIN_RUN_RE.search(f"{sug} {cost_u}"):
                    human_decisions.append((-2, f"[Elevate Science/Proof First ({kind_u} | {cost_u}) — GPU Budget Fork] {sug}"))
                else:
                    auto_fixes.insert(0, f"[AI Autonomous Decision · Elevate Science/Proof First ({kind_u} | {cost_u})] {sug}")
    for am in _as_list(triage.get("amplify_moves"))[:4]:
        if isinstance(am, dict) and (act_raw := str(am.get("action") or "").strip()):
            lev, act_clean = _clean(am.get("lever") or "framing", 20), _clean(act_raw, 340)
            if lev.lower() in ("experiment", "control", "ablation") or _EXPERIMENT_ACTION_RE.search(act_raw):
                rank, tier_lbl = _classify_compute_roi(act_raw, cheapest_fix="experiment")
                human_decisions.append((rank, f"[Elevate/{lev} | {tier_lbl}] {act_clean}"))
            else:
                auto_fixes.append(f"[Elevate/{lev}] {act_clean}")

    ordered_hd = [txt for _, txt in sorted(human_decisions, key=lambda x: x[0])]
    return {
        "summaries": summaries, "core_bets": core_bets, "prior_art": prior_art, "strengths": strengths,
        "ev_gaps": ev_gaps, "exp_frictions": exp_frictions, "auto_fixes": list(dict.fromkeys(auto_fixes)),
        "human_decisions": list(dict.fromkeys(ordered_hd)), "buried_assets": buried,
        "front_read": fr, "four_beat_funnel": four_beat,
    }


def _format_four_beat_line(four_beat: dict[str, Any], payload: dict[str, Any]) -> str:
    beats = (("importance_clear", "1. Importance"), ("prior_landscape_clear", "2. Prior Landscape"), ("pain_point_clear", "3. Pain Point"), ("solution_clear", "4. Resolution"))
    if four_beat:
        return " -> ".join(f"{lbl} [{'OK' if four_beat.get(k, True) else 'MISSING'}]" for k, lbl in beats)
    front_v = (payload.get("front") or {}).get("verdict") if isinstance(payload.get("front"), dict) else {}
    if isinstance(front_v, dict) and "can_follow_without_peeking" in front_v:
        st = "readable cold" if front_v.get("can_follow_without_peeking") else "cold-read gap detected"
        return f"1. Importance -> 2. Prior Landscape -> 3. Pain Point -> 4. Resolution (reader front check: {st})"
    return "1. Importance -> 2. Prior Landscape -> 3. Pain Point -> 4. Resolution (run `--mode outline` for cold-read check)"


def _format_baseline_delta_line(payload: dict[str, Any]) -> str:
    sb = payload.get("scoreboard") if isinstance(payload.get("scoreboard"), dict) else {}
    subs = payload.get("subscores") if isinstance(payload.get("subscores"), dict) else {}
    parts: list[str] = []
    for k, lbl in (
        ("method", "Method"), ("novelty", "Novelty"), ("exposition", "Exposition"),
        ("evidence_validity", "Evidence"), ("question_tension", "Question"),
    ):
        val = subs.get(k, sb.get(k))
        if isinstance(val, (int, float)):
            parts.append(f"{lbl}={val:g}")
    for key, lbl in (("delta_vs_prior_summary", "vs_prior"), ("delta_vs_best", "vs_best")):
        dv = payload.get(key, sb.get(key))
        if isinstance(dv, (int, float)):
            parts.append(f"{lbl}={dv:+.2f}")
    return " | ".join(parts)


def _auto_behavior(payload: dict[str, Any], *, raw_text: str = "") -> dict[str, Any] | None:
    """Safely compute 0-token behavioral + L5->L1 experience scorecard for a review target."""
    try:
        import rds_paper_behavior as _rpb
    except Exception:
        return None
    rt = str(payload.get("resolved_target") or "").strip()
    if rt:
        p = Path(rt)
        if p.exists() and (p.is_dir() or p.suffix.lower() in (".tex", ".md", ".txt")):
            try:
                return _rpb.check_manuscript_behavior(p, record=False)
            except Exception:
                pass
    if raw_text and len(raw_text) >= 120:
        try:
            exp = _rpb.audit_prose_experience(raw_text)
            return {"errors": [], "warnings": list(exp.get("warnings") or []), "experience": exp}
        except Exception:
            pass
    return None


def _auto_abstract_gauge(payload: dict[str, Any], *, raw_text: str = "") -> dict[str, Any]:
    if isinstance(payload.get("abstract_gauge"), dict): return dict(payload["abstract_gauge"])
    try:
        import rds_paper_cockpit as _rpc, rds_paper_theory_ml as _rptm
        rt = str(payload.get("resolved_target") or "").strip()
        if rt and (p := Path(rt)).exists():
            txt = _rpc.build_manuscript_view(p if p.is_dir() else p.parent)["expanded"] if p.is_dir() else p.read_text(encoding="utf-8-sig", errors="replace")
            return _rptm.measure_abstract(txt)
        if raw_text: return _rptm.measure_abstract(raw_text)
    except Exception: pass
    return {"present": False}


def _format_experience_scorecard(exp: dict[str, Any] | None) -> str:
    if not isinstance(exp, dict):
        return ""
    lv, tel = exp.get("levels") or {}, exp.get("telemetry") or {}
    if not (isinstance(lv, dict) and isinstance(tel, dict) and (lv or tel)):
        return ""
    st = lambda k: _clean((lv.get(k) or {}).get("status") if isinstance(lv.get(k), dict) else "ok", 16) or "ok"
    nums = tel.get("nums_per_100w", (lv.get("L4_inquiry") or {}).get("nums_per_100w", "?"))
    return (
        f"L5 Funnel={st('L5_funnel')} | L4 Inquiry={st('L4_inquiry')} ({nums} nums/100w) | "
        f"L3 Para={st('L3_paragraph')} (hollow={int(tel.get('hollow_ending_count') or 0)}, weak_bridge={int(tel.get('weak_bridge_count') or 0)}) | "
        f"L2 Sent={st('L2_sentence')} (crisp={tel.get('crisp_anchor_ratio', '?')}, std={tel.get('sent_len_std', '?')}w, run3={int(tel.get('monotone_run3_count') or 0)}) | "
        f"L1 Lex={st('L1_lexical')} (nom_pass={int(tel.get('nominal_passive_count') or 0)})"
    )


def format_stanford_review(
    payload: dict[str, Any],
    *,
    behavior: dict[str, Any] | None = None,
    cadence: dict[str, Any] | None = None,
    out_dir: Path | None = None,
) -> str:
    """Render a calm, decision-oriented Stanford-style peer review report in Markdown."""
    info = _collect_items(payload)
    ev_gaps = list(info["ev_gaps"])
    exp_frictions = list(info["exp_frictions"])
    auto_fixes = list(info["auto_fixes"])
    human_decisions = list(info["human_decisions"])

    eff_exp = (
        behavior.get("experience")
        if isinstance(behavior, dict) and isinstance(behavior.get("experience"), dict)
        else (
            payload.get("behavior_experience")
            if isinstance(payload.get("behavior_experience"), dict)
            else (payload.get("experience") if isinstance(payload.get("experience"), dict) else None)
        )
    )
    eff_cad = cadence if isinstance(cadence, dict) else (payload.get("cadence") if isinstance(payload.get("cadence"), dict) else None)

    # Fold optional 0-token behavioral & advisory cadence signals into Exposition Friction (never inflating evidence gaps)
    if isinstance(behavior, dict):
        for err in _as_list(behavior.get("errors")):
            exp_frictions.insert(0, {"location": "Edit Trajectory", "issue": _clean(err, 220), "destination": "in_place"})
            auto_fixes.insert(0, f"[Restore Definition] {_clean(err, 180)}")
        for ds in _as_list(behavior.get("deleted_sentences"))[:5]:
            if isinstance(ds, dict) and ds.get("sentence"):
                human_decisions.append(
                    f"[Delete Decision: Keep / Relocate / Delete] [{_clean(ds.get('pid') or 'Text', 24)}] "
                    f"\"{_clean(ds.get('sentence'), 120)}\""
                )
        has_exp_rx = isinstance(eff_exp, dict) and bool(eff_exp.get("prescriptions"))
        for wrn in _as_list(behavior.get("warnings")):
            cw = _clean(wrn, 220)
            exp_frictions.append({"location": "Register/Behavior", "issue": cw, "destination": "in_place"})
            if cw.startswith("BEHAV-SENTENCE-DELETED"):
                if not behavior.get("deleted_sentences"):
                    human_decisions.append(f"[Delete Decision: Keep / Relocate / Delete] {_clean(wrn, 180)}")
            elif not (has_exp_rx and cw.startswith("EXP-")):
                auto_fixes.append(f"[Register/Hygiene] {_clean(wrn, 180)}")

    for rx in _as_list(eff_exp.get("prescriptions"))[:4] if isinstance(eff_exp, dict) else ():
        if isinstance(rx, dict):
            m_s = f" ({_clean(rx.get('metric'), 48)})" if _clean(rx.get("metric"), 48) else ""
            auto_fixes.append(
                f"[{_clean(rx.get('level') or 'L3', 8)}/{_clean(rx.get('code') or 'EXP', 24)}] "
                f"{_clean(rx.get('pid') or 'Para', 24)}{m_s}: {_clean(rx.get('fix'), 160)} (claim-locked)"
            )

    cadence_line = "not run"
    if isinstance(eff_cad, dict):
        if eff_cad.get("document_ai_prob") is not None:
            p = eff_cad["document_ai_prob"]
            sw = len(_as_list(eff_cad.get("switch_points")))
            cadence_line = f"advisory doc_ai_prob={p} (switches={sw}; pre-2023 human band 0.05-0.15; never a hard gate)"
            cad_rxs = _as_list(eff_cad.get("rewrite_prescriptions"))
            for crx in cad_rxs[:3]:
                if isinstance(crx, dict):
                    lvl = _clean(crx.get("level") or crx.get("channel") or "L2", 24)
                    tgt = _clean(crx.get("target") or crx.get("pid") or crx.get("location"), 28)
                    act = _clean(crx.get("fix") or crx.get("action") or crx.get("prescription") or crx.get("message"), 160)
                    t_s = f" {tgt}:" if tgt else ""
                    if act:
                        auto_fixes.append(f"[Cadence/{lvl}]{t_s} {act} (claim-locked)")
                elif isinstance(crx, str) and crx.strip():
                    auto_fixes.append(f"[Cadence Prescription] {_clean(crx, 180)}")
            if not cad_rxs:
                for tp in _as_list(eff_cad.get("top_paragraphs"))[:2]:
                    if isinstance(tp, dict):
                        auto_fixes.append(
                            f"[Cadence Polish P{tp.get('paragraph', '?')}] Vary uniform sentence rhythm (score={tp.get('score')})"
                        )
        elif eff_cad.get("warning"):
            cadence_line = f"advisory skipped ({_clean(eff_cad['warning'], 100)})"
        elif eff_cad.get("installed") is False:
            cadence_line = "companion not installed (advisory skipped)"
    auto_fixes = list(dict.fromkeys(auto_fixes))
    human_decisions = list(dict.fromkeys(human_decisions))
    abs_g = _auto_abstract_gauge(payload)
    if abs_g.get("present") and abs_g.get("band") in ("warn", "overlong"):
        auto_fixes.insert(
            0,
            f"[AI Autonomous Decision · Trim Abstract ({abs_g['words']}w/{abs_g['arxiv_chars']}c -> 140-190w)] "
            "Relocate parenthetical sub-extensions & secondary clauses to §1/Body (keep 1 para, 4-6 crisp sents, max <=42w, <=1920 arXiv chars)",
        )

    outlook = _overall_outlook(payload, ev_gaps=ev_gaps, exp_frictions=exp_frictions)
    mode = _clean(payload.get("mode") or "review", 24)
    arch = _clean(payload.get("archetype") or "auto", 24)
    score = payload.get("consensus_score_6")
    score_s = f"{score}/6.0" if score is not None else "formative (no numeric score)"

    fr = info["front_read"]
    ch = fr.get("challenge") if isinstance(fr, dict) and isinstance(fr.get("challenge"), dict) else {}
    dropped_fps = _as_list(fr.get("dropped_false_positives")) if isinstance(fr, dict) else []
    chal_note = ""
    if ch.get("challenged"):
        chal_note = f" | 2-Pass Challenger dropped {int(ch.get('dropped_count') or len(dropped_fps))} false positive(s)"

    lines = [
        "# Peer Review Report (Human-First Stanford Format)",
        "",
        f"- **Overall Outlook**: {outlook}",
        f"- **Mode / Archetype / Score**: `{mode}` | `{arch}` | {score_s}{chal_note}",
    ]
    base_line = _format_baseline_delta_line(payload)
    if base_line:
        lines.append(f"- **Subscores & Baseline Delta**: {base_line}")
    if abs_g.get("present"):
        lines.append(f"- **Abstract Gauge**: {abs_g['gauge']}")
    lines.extend([
        f"- **Cadence Signal (Advisory Only)**: {cadence_line}",
        "",
        "## 1. Paper Summary & Core Bet",
    ])
    if info["summaries"]:
        lines.append(info["summaries"][0])
    else:
        lines.append("No narrative summary recorded; inspect source review artifacts.")
    if info["core_bets"]:
        lines.append(f"- **Core Bet**: {info['core_bets'][0]}")
    lines.append(f"- **4-Beat Outsider Front-Door Check**: {_format_four_beat_line(info['four_beat_funnel'], payload)}")
    peak_q = _clean(fr.get("open_question_peak"), 200) if isinstance(fr, dict) else ""
    if peak_q:
        lines.append(f"- **Open Question Peak**: {peak_q}")

    lines.extend(["", "## 2. Significance, Novelty & Literature Context"])
    if info["prior_art"]:
        for pa in info["prior_art"][:4]:
            pid = f"[{pa['id']}] " if pa.get("id") else ""
            lines.append(f"- {pid}**{_clean(pa.get('title'), 140)}**: {_clean(pa.get('finding'), 240)}")
    elif int(payload.get("prior_art_count") or 0) > 0:
        lines.append(
            f"- {int(payload['prior_art_count'])} local prior-art dossier entries injected into review sandbox "
            "(inspect `prior_art_dossier.md` in artifact directory)."
        )
    else:
        lines.append("- No local prior-art dossier entries matched; verify closest baseline contrast manually.")
    for ba in info["buried_assets"][:3]:
        lines.append(f"- **Buried Asset to Elevate**: {ba}")

    lines.extend(["", "## 3. Potential Reasons for Acceptance (Strengths)"])
    if info["strengths"]:
        for s in info["strengths"][:5]:
            lines.append(f"- {s}")
    else:
        lines.append("- Structural check run (no scored strengths list emitted in this mode).")

    lines.extend(["", "## 4. Potential Reasons for Rejection (Weaknesses)", "### 4a. Scientific & Evidence Gaps"])
    lines.extend([f"- **[{_clean(g.get('location') or 'Evidence', 64)}]** {_clean(g.get('issue'), 380)}" for g in ev_gaps[:6]] if ev_gaps else ["- None detected."])
    lines.append("### 4b. Paper-vs-Lab-Report & Readability Friction")
    if exp_frictions:
        for f in exp_frictions[:6]:
            dst = f" *(route -> {f['destination']})*" if f.get("destination") else ""
            lines.append(f"- **[{_clean(f.get('location') or 'Exposition', 64)}]** {_clean(f.get('issue'), 380)}{dst}")
    else:
        lines.append("- None detected; Pages 1-2 and prose register read cleanly.")
    if ch.get("challenged"):
        d_cnt = int(ch.get("dropped_count") or len(dropped_fps))
        grounds = sorted({str(d.get("ground") or "") for d in dropped_fps if isinstance(d, dict) and d.get("ground")})
        g_s = f" ({', '.join(grounds[:4])})" if grounds else ""
        lines.append(f"- *2-Pass Challenger Audit*: filtered {d_cnt} false positive(s){g_s} so only verified blockers remain.")
    if sc_line := _format_experience_scorecard(eff_exp):
        lines.append(f"- **Prose Style & Reader-Experience Scorecard (L5->L1)** *(advisory)*: {sc_line}")
    if isinstance(eff_cad, dict) and eff_cad.get("top_channel_drivers"):
        drv_parts = [
            f"{_clean(d.get('channel') or d.get('name'), 28)}={d.get('attribution', d.get('score', ''))}" if isinstance(d, dict) else _clean(d, 40)
            for d in _as_list(eff_cad.get("top_channel_drivers"))[:3]
        ]
        lines.append(f"- **Cadence IG Channel Drivers** *(advisory)*: {', '.join(p for p in drv_parts if p)}")

    lines.extend(["", "## 5. Actionable Revision Roadmap (Zero-Cognitive-Load Split)"])
    import rds_research_audit as _rra
    if mu_lines := _rra.render_method_upgrade_section(payload): lines.extend(mu_lines)
    lines.append("### AI Auto-Fix Queue (Zero Human Effort Needed)")
    lines.extend([f"- {af}" for af in auto_fixes[:9]] if auto_fixes else ["- No automated prose or relocation edits required."])
    lines.append("### Human Decisions Needed (<= 2 High-Leverage Questions Only)")
    del_decs = [hd for hd in human_decisions if hd.startswith("[Delete Decision")]
    sci_decs = [hd for hd in human_decisions if not hd.startswith("[Delete Decision")]
    shown_hd = sci_decs[:2] + del_decs[:5]
    if shown_hd:
        if sci_decs:
            lines.append("- *ROI Protocol*: Check existing tables first to refute redundant demands -> "
                         "run ~1-min zero-training probes before committing GPU training; hold Abstract/Intro until approved.")
        lines.extend(f"- {hd}" for hd in shown_hd)
        if len(sci_decs) > 2: lines.append(f"- *(+{len(sci_decs) - 2} additional scientific item(s) logged in full JSON)*")
    else:
        lines.append("- None — no scientific commitment or sentence deletion requires human sign-off.")
    if out_dir is not None: lines.extend(["", f"*Full machine artifacts: `{out_dir}`*"])
    return "\n".join(lines).rstrip() + "\n"


def write_stanford_report(
    payload: dict[str, Any], out_dir: Path, *, behavior: dict[str, Any] | None = None,
    cadence: dict[str, Any] | None = None, raw_text: str = "",
) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    eff_beh = behavior if behavior is not None else _auto_behavior(payload, raw_text=raw_text)
    dest = out_dir / "review_stanford.md"
    dest.write_text(format_stanford_review(payload, behavior=eff_beh, cadence=cadence, out_dir=out_dir), encoding="utf-8")
    return dest


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Render Stanford-style human-first review report from an RDS summary JSON.")
    ap.add_argument("summary_json", type=Path, help="Path to panel_summary.json, outline_summary.json, or reader_summary.json")
    ap.add_argument("--out", type=Path, default=None, help="Optional Markdown output path")
    args = ap.parse_args(argv)
    payload = json.loads(args.summary_json.expanduser().resolve().read_text(encoding="utf-8-sig"))
    md = format_stanford_review(payload, behavior=_auto_behavior(payload), out_dir=args.summary_json.parent)
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(md, encoding="utf-8")
    else:
        print(md, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
