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


def _is_delete_proposal(item: dict[str, Any]) -> bool:
    cf = str(item.get("cheapest_fix") or "").strip().lower()
    if cf in ("delete", "amputate-reframe"):
        return True
    return bool(_DELETE_ACTION_RE.search(f"{item.get('fix') or ''} {item.get('issue') or ''}"))


def _clean(val: Any, limit: int = 240) -> str:
    return " ".join(str("" if val is None else val).splitlines()).strip()[:limit]


def _as_list(val: Any) -> list[Any]:
    return list(val) if isinstance(val, list) else ([] if val in (None, "") else [val])


def _overall_outlook(payload: dict[str, Any], *, ev_gaps: list[dict[str, Any]], exp_frictions: list[dict[str, Any]]) -> str:
    mode = str(payload.get("mode") or "review")
    if payload.get("hard_stop"):
        return f"Paused ({payload['hard_stop']})"
    if payload.get("freeze_allowed") is True:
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

    summaries = [_clean(r.get("summary"), 320) for r in reviews if _clean(r.get("summary"))]
    core_bets = [_clean(r.get("peak_contribution") or r.get("big_discovery_one_liner"), 220) for r in reviews]
    core_bets = [c for c in core_bets if c]
    if not summaries:
        gv = (payload.get("global_editor") or {}).get("verdict") if isinstance(payload.get("global_editor"), dict) else {}
        ov = payload.get("verdict") if isinstance(payload.get("verdict"), dict) else {}
        s0 = _clean(gv.get("narrative_spine") or ov.get("top_structural_defect") or payload.get("message"), 280)
        if s0:
            summaries.append(s0)

    strengths: list[str] = []
    for r in reviews:
        for s in _as_list(r.get("strengths")):
            cs = _clean(s, 220)
            if cs and cs not in strengths:
                strengths.append(cs)

    ev_gaps, exp_frictions, auto_fixes, human_decisions = [], [], [], []
    for b in _as_list(triage.get("evidence_blockers")):
        if isinstance(b, dict):
            ev_gaps.append(b)
            if fix := _clean(b.get("fix") or b.get("issue"), 200):
                human_decisions.append(f"[{_clean(b.get('location') or 'Evidence', 32)}] {fix}")
    for b in _as_list(triage.get("prose_blockers")):
        if isinstance(b, dict):
            exp_frictions.append(b)
            dst, loc, body = _clean(b.get("destination") or "in_place", 24), _clean(b.get("location") or "Prose", 32), _clean(b.get("fix") or b.get("issue"), 180)
            if _is_delete_proposal(b):
                human_decisions.append(f"[Delete Decision: Keep / Relocate / Delete] [{loc}] {body}")
            else:
                auto_fixes.append(f"[Route -> {dst}] {loc}: {body}")

    # Pull raw weaknesses if triage had no explicit blockers
    if not ev_gaps and not exp_frictions:
        for r in reviews:
            for w in _as_list(r.get("weaknesses")):
                cw = _clean(w, 220)
                if cw:
                    exp_frictions.append({"location": r.get("persona") or "Review", "issue": cw, "destination": "in_place"})

    # Front-read 2-pass causal semantic findings (from --mode outline)
    fr = payload.get("front_read") if isinstance(payload.get("front_read"), dict) else {}
    four_beat = fr.get("four_beat_funnel") if isinstance(fr.get("four_beat_funnel"), dict) else {}
    missing_beats = [_clean(b, 32) for b in _as_list(four_beat.get("missing_beats")) if _clean(b, 32)]
    if missing_beats:
        exp_frictions.append({
            "location": "Abstract/Intro",
            "issue": (
                f"4-Beat Outsider Funnel missing {', '.join(missing_beats)} "
                "(reader with zero background may lose thread)"
            ),
            "destination": "introduction",
        })
        auto_fixes.append(
            f"[4-Beat Outsider Funnel] Restore missing beat(s) ({', '.join(missing_beats)}) in Abstract/Intro"
        )
    for u in _as_list(fr.get("undefined_forward_refs")):
        if not isinstance(u, dict):
            continue
        loc_u, q_u = _clean(u.get("location") or "Intro", 32), _clean(u.get("quote"), 60)
        item = {
            "location": loc_u, "destination": "introduction",
            "issue": f"Undefined forward reference `{q_u}`: {_clean(u.get('why_confusing'), 140)}",
            "requires_human_commitment": bool(u.get("requires_human_commitment")),
        }
        exp_frictions.append(item)
        if item["requires_human_commitment"]:
            human_decisions.append(f"[{loc_u}] Clarify scientific scope of `{q_u[:50]}`")
        else:
            auto_fixes.append(f"[Intro Cold-Read] Introduce `{q_u[:50]}` before use in {loc_u}")
    for e in _as_list(fr.get("page1_evictions")):
        if isinstance(e, dict):
            auto_fixes.append(
                f"[Page-1 Firewall -> {_clean(e.get('evict_to') or 'method', 24)}] Move "
                f"`{_clean(e.get('quote'), 60)}` out of {_clean(e.get('location') or 'Intro', 28)}"
            )
    for lt in _as_list(fr.get("lab_report_tells")):
        if isinstance(lt, dict):
            q_lt = _clean(lt.get("quote"), 60)
            exp_frictions.append({
                "location": _clean(lt.get("location") or "Prose", 32), "destination": "in_place",
                "issue": f"Lab-report register `{q_lt}`: {_clean(lt.get('why_lab_report'), 140)}",
            })
            auto_fixes.append(f"[Paper Register] Reframe `{q_lt[:55]}` around scientific insight rather than run log")

    # Reader-mode stalls / rewrite_plan
    for rp_item in _as_list(payload.get("rewrite_plan")):
        if isinstance(rp_item, dict):
            act = _clean(rp_item.get("action") or "rewrite_paragraph", 24)
            sec = _clean(rp_item.get("section") or "Section", 32)
            gd = _clean(rp_item.get("guidance") or "", 160)
            if act == "verify_source":
                human_decisions.append(f"[{sec}] Verify provenance/source: {gd}")
            else:
                auto_fixes.append(f"[{act}] {sec}: {gd}")

    # Claim audit & buried assets
    ca = payload.get("claim_audit") if isinstance(payload.get("claim_audit"), dict) else {}
    for uc in _as_list(ca.get("unsupported_claims"))[:4]:
        if isinstance(uc, dict):
            ev_gaps.append({
                "location": _clean(uc.get("location") or "Claim", 32),
                "issue": f"Claim `{uc.get('claim_id')}` ({uc.get('verdict')}/{uc.get('grounding')}): {_clean(uc.get('proposition'), 140)}",
            })
            human_decisions.append(f"[{uc.get('claim_id')}] Confirm scope or supply missing evidence for: {_clean(uc.get('proposition'), 120)}")

    buried = []
    for r in reviews:
        for ba in _as_list(r.get("buried_assets")):
            cb = _clean(ba, 180)
            if cb and cb not in buried:
                buried.append(cb)
    for am in _as_list(triage.get("amplify_moves"))[:3]:
        if isinstance(am, dict) and _clean(am.get("action")):
            auto_fixes.append(f"[Elevate/{_clean(am.get('lever') or 'framing', 16)}] {_clean(am.get('action'), 160)}")

    return {
        "summaries": summaries, "core_bets": core_bets, "prior_art": prior_art, "strengths": strengths,
        "ev_gaps": ev_gaps, "exp_frictions": exp_frictions, "auto_fixes": list(dict.fromkeys(auto_fixes)),
        "human_decisions": list(dict.fromkeys(human_decisions)), "buried_assets": buried,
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
        f"- **Cadence Signal (Advisory Only)**: {cadence_line}",
        "",
        "## 1. Paper Summary & Core Bet",
    ]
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
            lines.append(f"- {pid}**{_clean(pa.get('title'), 110)}**: {_clean(pa.get('finding'), 170)}")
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

    lines.extend(["", "## 4. Potential Reasons for Rejection (Weaknesses)"])
    lines.append("### 4a. Scientific & Evidence Gaps")
    if ev_gaps:
        for g in ev_gaps[:5]:
            lines.append(f"- **[{_clean(g.get('location') or 'Evidence', 32)}]** {_clean(g.get('issue'), 220)}")
    else:
        lines.append("- None detected.")
    lines.append("### 4b. Paper-vs-Lab-Report & Readability Friction")
    if exp_frictions:
        for f in exp_frictions[:6]:
            dst = f" *(route -> {f['destination']})*" if f.get("destination") else ""
            lines.append(f"- **[{_clean(f.get('location') or 'Exposition', 32)}]** {_clean(f.get('issue'), 220)}{dst}")
    else:
        lines.append("- None detected; Pages 1-2 and prose register read cleanly.")
    if ch.get("challenged"):
        d_cnt = int(ch.get("dropped_count") or len(dropped_fps))
        grounds = sorted({str(d.get("ground") or "") for d in dropped_fps if isinstance(d, dict) and d.get("ground")})
        g_s = f" ({', '.join(grounds[:4])})" if grounds else ""
        lines.append(
            f"- *2-Pass Challenger Audit*: filtered {d_cnt} false positive(s){g_s} so only verified blockers remain."
        )
    sc_line = _format_experience_scorecard(eff_exp)
    if sc_line:
        lines.append(f"- **Prose Style & Reader-Experience Scorecard (L5->L1)** *(advisory)*: {sc_line}")
    if isinstance(eff_cad, dict) and eff_cad.get("top_channel_drivers"):
        drv_parts = [
            f"{_clean(d.get('channel') or d.get('name'), 28)}={d.get('attribution', d.get('score', ''))}"
            if isinstance(d, dict)
            else _clean(d, 40)
            for d in _as_list(eff_cad.get("top_channel_drivers"))[:3]
        ]
        lines.append(f"- **Cadence IG Channel Drivers** *(advisory)*: {', '.join(p for p in drv_parts if p)}")

    lines.extend(["", "## 5. Actionable Revision Roadmap (Zero-Cognitive-Load Split)"])
    lines.append("### AI Auto-Fix Queue (Zero Human Effort Needed)")
    if auto_fixes:
        for af in auto_fixes[:9]:
            lines.append(f"- {af}")
    else:
        lines.append("- No automated prose or relocation edits required.")
    lines.append("### Human Decisions Needed (<= 2 High-Leverage Questions Only)")
    del_decs = [hd for hd in human_decisions if hd.startswith("[Delete Decision")]
    sci_decs = [hd for hd in human_decisions if not hd.startswith("[Delete Decision")]
    shown_hd = sci_decs[:2] + del_decs[:5]
    if shown_hd:
        for hd in shown_hd:
            lines.append(f"- {hd}")
        if len(sci_decs) > 2:
            lines.append(f"- *(+{len(sci_decs) - 2} additional scientific item(s) logged in full JSON)*")
    else:
        lines.append("- None — no scientific commitment or sentence deletion requires human sign-off.")

    if out_dir is not None:
        lines.extend(["", f"*Full machine artifacts: `{out_dir}`*"])
    return "\n".join(lines).rstrip() + "\n"


def write_stanford_report(
    payload: dict[str, Any],
    out_dir: Path,
    *,
    behavior: dict[str, Any] | None = None,
    cadence: dict[str, Any] | None = None,
) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    dest = out_dir / "review_stanford.md"
    dest.write_text(format_stanford_review(payload, behavior=behavior, cadence=cadence, out_dir=out_dir), encoding="utf-8")
    return dest


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Render Stanford-style human-first review report from an RDS summary JSON.")
    ap.add_argument("summary_json", type=Path, help="Path to panel_summary.json, outline_summary.json, or reader_summary.json")
    ap.add_argument("--out", type=Path, default=None, help="Optional Markdown output path")
    args = ap.parse_args(argv)
    payload = json.loads(args.summary_json.expanduser().resolve().read_text(encoding="utf-8-sig"))
    md = format_stanford_review(payload, out_dir=args.summary_json.parent)
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(md, encoding="utf-8")
    else:
        print(md, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
