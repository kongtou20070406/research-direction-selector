"""Compact chief-editor review digest formatter extracted from `review_rubric_lib.py`."""

from __future__ import annotations

from pathlib import Path
from typing import Any

DESTINATION_ENUM = frozenset(
    {
        "abstract",
        "introduction",
        "method",
        "setup",
        "results",
        "table",
        "limitations",
        "conclusion",
        "appendix",
        "in_place",
        "track1_method",
    }
)
_DEST_ALIASES = {
    "tables": "table",
    "appendices": "appendix",
    "intro": "introduction",
    "exp": "results",
    "experiments": "results",
    "track1": "track1_method",
    "in-place": "in_place",
}


def norm_destination(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    key = raw.strip().lower().replace(" ", "_")
    val = _DEST_ALIASES.get(key, key)
    return val if val in DESTINATION_ENUM else ""


def _one_line(val: Any, limit: int | None = None) -> str:
    s = " ".join(str("" if val is None else val).splitlines()).strip()
    return s if limit is None else s[:limit]


def _as_list(val: Any) -> list[Any]:
    if isinstance(val, list):
        return list(val)
    return [] if val in (None, "") else [val]


def format_review_compact(payload: dict[str, Any], *, out_dir: Path | None = None) -> str:
    """Render a <=20 physical-line chief-editor digest from real panel/pitch/compare/code-audit JSON."""
    mode = _one_line(payload.get("mode") or ("compare" if payload.get("verdict") else "review"), 32)
    ok_lbl = "PASS" if payload.get("ok", True) else "FAIL"
    lines: list[str]
    if mode == "outline":
        import rds_paper_claims as _rpc
        return _rpc.format_outline_compact(payload, out_dir=out_dir)
    if mode == "pitch":
        p = payload.get("pitch") if isinstance(payload.get("pitch"), dict) else {}
        rtd_default = "dry_run" if payload.get("dry_run") else "?"
        lines = [f"PITCH_DIGEST [{ok_lbl}] ready_to_draft={_one_line(p.get('ready_to_draft', rtd_default), 16)}"]
        if payload.get("schema_error"):
            lines.append(f"  schema_error: {_one_line(payload['schema_error'], 160)}")
        for k in ("open_problem", "why_prior_fail", "one_change"):
            if p.get(k):
                lines.append(f"  {k}: {_one_line(p[k], 140)}")
        for x in _as_list(p.get("lab_bookkeeping"))[:5]:
            lines.append(f"  [bookkeeping] {_one_line(x, 130)}")
    elif mode == "reader":
        st_f = payload.get("front") or {}
        st_b = payload.get("body") or {}
        f_ok = "ok" if st_f.get("ok") else "err"
        b_ok = "ok" if st_b.get("ok") else "err"
        comp = payload.get("complete", payload.get("ok", True))
        fams = _as_list(payload.get("defect_families"))
        rplan = _as_list(payload.get("rewrite_plan"))
        uprov = _as_list(payload.get("unresolved_provenance"))
        fam_s = f" families={len(fams)}" if fams else ""
        comp_s = "" if comp else " INCOMPLETE"
        lines = [
            f"READER_DIGEST [{ok_lbl}{comp_s}] model={_one_line(payload.get('model') or '?', 28)} "
            f"blocking={_one_line(payload.get('blocking_count', 0), 8)} "
            f"stalls={_one_line(payload.get('stall_count', 0), 8)}{fam_s} (front={f_ok} body={b_ok})"
        ]
        la = payload.get("ledger_audit") if isinstance(payload.get("ledger_audit"), dict) else {}
        if int(payload.get("regressed_count") or 0) > 0:
            lines.append(f"  REGRESSIONS={int(payload['regressed_count'])} {la.get('regressed_ids') or []}")
        if int(payload.get("lock_breach_count") or 0) > 0:
            lines.append(f"  LOCK_BREACH={int(payload['lock_breach_count'])} {la.get('violated_lock_ids') or []}")
        if la.get("missing_ledger_ids") or la.get("missing_lock_ids"):
            lines.append(f"  LEDGER_OMITTED: issues={la.get('missing_ledger_ids') or []} locks={la.get('missing_lock_ids') or []}")
        ca = payload.get("claim_audit") if isinstance(payload.get("claim_audit"), dict) else {}
        if int(payload.get("drifted_claim_count") or 0) > 0:
            lines.append(f"  CLAIM_DRIFT={int(payload['drifted_claim_count'])} {ca.get('drifted_claim_ids') or []}")
        ge = payload.get("global_editor") if isinstance(payload.get("global_editor"), dict) else {}
        gv = ge.get("verdict") if isinstance(ge.get("verdict"), dict) else {}
        if gv.get("patch_scar_level") in ("medium", "high"):
            lines.append(
                f"  PATCH_SCARS={gv['patch_scar_level']} | {_one_line(gv.get('proportion_note') or gv.get('narrative_spine') or '', 140)}"
            )
        fv = st_f.get("verdict") if isinstance(st_f.get("verdict"), dict) else {}
        if fv:
            if fv.get("feels_like_lab_report"):
                lines.append(
                    "  ALERT: feels_like_lab_report=True — rewrite Abstract/Intro around plain human tension before sharing"
                )
            if fv.get("top_human_friction"):
                lines.append(f"  FRONT_GAP: {_one_line(fv['top_human_friction'], 180)}")
        bv = st_b.get("verdict") if isinstance(st_b.get("verdict"), dict) else {}
        if bv and bv.get("biggest_body_gap"):
            lines.append(f"  BODY_GAP: {_one_line(bv['biggest_body_gap'], 180)}")
        if rplan:
            for item in rplan[:6]:
                if not isinstance(item, dict):
                    continue
                sec_s = _one_line(item.get("section") or "?", 26)
                cnt_s = _one_line(item.get("finding_count", "?"), 4)
                f_lbl = ", ".join(_one_line(x, 32) for x in _as_list(item.get("families"))[:3])
                act_s = _one_line(item.get("action") or "rewrite_paragraph", 18)
                tgt_s = _one_line(item.get("target_scope") or "", 30)
                lines.append(f"  [{sec_s:22s}] {cnt_s} -> {f_lbl or 'findings'} -> {act_s}" + (f" ({tgt_s})" if tgt_s else ""))
        else:
            ordered = sorted(
                [x for x in _as_list(payload.get("stalls")) if isinstance(x, dict)],
                key=lambda x: (
                    0 if x.get("severity") == "blocking" else 1,
                    0 if x.get("stage") == "front" else 1,
                    int(x.get("order") or 99),
                ),
            )
            for st in ordered[:6]:
                sev_s = _one_line(st.get("severity") or "confusing", 10)
                stg_s = _one_line(st.get("stage") or "?", 6)
                chk_s = _one_line(st.get("check") or "?", 22)
                loc_s = _one_line(st.get("location") or "-", 28)
                q_s = _one_line(st.get("human_question") or "", 120)
                lines.append(f"  [{sev_s}/{stg_s}/{chk_s}] {loc_s}: {q_s}")
            if len(ordered) > 6:
                lines.append(f"  ... +{len(ordered) - 6} more stall(s) in full report")
        if uprov:
            items_s = ", ".join(_one_line(u.get("item") or "?", 42) for u in uprov[:4] if isinstance(u, dict))
            lines.append(f"  UNRESOLVED_PROVENANCE ({len(uprov)}): {items_s}")
    else:
        sb = payload.get("scoreboard") if isinstance(payload.get("scoreboard"), dict) else {}
        tri = payload.get("triage") if isinstance(payload.get("triage"), dict) else {}
        if isinstance(payload.get("subscores"), dict):
            subs = payload["subscores"]
        elif sb:
            subs = {k: sb[k] for k in ("method", "novelty", "exposition") if k in sb}
        else:
            subs = {}
        overall = payload.get("consensus_score_6", sb.get("overall_score_6", payload.get("overall_score_6", "?")))
        hstop = _one_line(payload.get("hard_stop"), 32) if payload.get("hard_stop") else ""
        tier_lbl = _one_line(payload.get("tier") or sb.get("current_tier") or "all", 24)
        hdr = f"REVIEW_DIGEST [{'STOP' if hstop else ok_lbl}] mode={mode} tier={tier_lbl}"
        if payload.get("review_round") is not None:
            hdr += f" round={_one_line(payload['review_round'], 12)}"
        if hstop:
            hdr += f" hard_stop={hstop}"
        elif mode in ("review", "freeze"):
            if payload.get("scoring_mode") == "formative":
                hdr += f" (formative/no-score) prior_art={_one_line(payload.get('prior_art_count', 0), 6)}"
            else:
                hdr += (
                    f" overall={_one_line(overall, 12)}/6 "
                    f"(method={_one_line(subs.get('method', '?'), 12)} "
                    f"novelty={_one_line(subs.get('novelty', '?'), 12)} "
                    f"exposition={_one_line(subs.get('exposition', '?'), 12)})"
                )
        elif mode == "compare":
            hdr += f" verdict={_one_line(payload.get('verdict', '?'), 40)}"
        elif "code-audit" in mode:
            hdr += (
                f" clean={_one_line(payload.get('clean', '?'), 12)} "
                f"blocking={_one_line(payload.get('blocking_count', 0), 12)}"
            )
        elif mode == "closeread":
            frz = "dry_run" if payload.get("dry_run") else payload.get("freeze_allowed", "?")
            hdr += (
                f" sections={_one_line(payload.get('sections_audited', '?'), 8)}/"
                f"{_one_line(payload.get('total_sections', '?'), 8)} "
                f"micro_defects={_one_line(payload.get('total_micro_defects', 0), 8)} "
                f"freeze={_one_line(frz, 8)}"
            )
        lines = [hdr]
        esc = sb.get("escalation_needed")
        pacc = tri.get("patch_accumulation") if isinstance(tri.get("patch_accumulation"), dict) else {}
        stall = tri.get("same_claim_stall") if isinstance(tri.get("same_claim_stall"), dict) else {}
        meta_pairs = (
            ("hard_stop", hstop or None),
            ("recommended_track", payload.get("recommended_track") or tri.get("recommended_track")),
            ("ai_slop_risk", tri.get("ai_slop_risk") or payload.get("ai_slop_risk")),
            ("escalation", esc if esc not in (None, "", "none") else None),
            ("patch_alert", "STOP_PATCHING" if pacc.get("triggered") else None),
        )
        meta = [f"{k}={_one_line(v, 48)}" for k, v in meta_pairs if v not in (None, "")]
        if meta:
            lines.append("GATES " + " ".join(meta))
        if payload.get("message"):
            lines.append(f"  ACTION: {_one_line(payload['message'], 220)}")
        if pacc.get("triggered") or stall.get("same_claim_stall"):
            adv = pacc.get("advice") or stall.get("advice") or "run rds review --mode advisor"
            lines.append(f"  STRATEGIC STOP: {_one_line(adv, 180)}")
        esc_rs = [x for x in _as_list(sb.get("escalation_reasons")) if _one_line(x)]
        if esc_rs:
            lines.append(f"  ESCALATION: {_one_line(esc_rs[0], 180)}")
        amp_moves = [a for a in _as_list(tri.get("amplify_moves")) if isinstance(a, dict) and _one_line(a.get("action"))]
        for am in amp_moves[:2]:
            lever = _one_line(am.get("lever") or "framing", 12)
            lines.append(f"  ELEVATE [{lever}]: {_one_line(am.get('action'), 155)}")
        raw_blk = (
            _as_list(tri.get("evidence_blockers")) + _as_list(tri.get("prose_blockers"))
            or _as_list(payload.get("issues"))
            or _as_list(payload.get("defects"))
            or _as_list(payload.get("blockers"))
        )
        for it in raw_blk[:5]:
            if isinstance(it, dict):
                raw_sq = it.get("search_quote")
                dst = norm_destination(it.get("destination"))
                if isinstance(raw_sq, str):
                    sq = max((ln.strip() for ln in raw_sq.splitlines() if ln.strip()), key=len, default="")[:56]
                else:
                    sq = ""
                sev = _one_line(it.get("severity") or "major", 16)
                kind = _one_line(it.get("kind") or it.get("fix_type") or "review", 20)
                dst_s = f" -> {dst}" if dst else ""
                loc = _one_line(it.get("location") or it.get("where") or "-", 48)
                issue = _one_line(it.get("issue") or it.get("summary") or "", 95)
                sq_s = f' [Search: "{sq}"]' if sq else ""
                lines.append(f"  [{sev}/{kind}{dst_s}] {loc}: {issue}{sq_s}")
            else:
                lines.append(f"  - {_one_line(it, 130)}")
        if len(raw_blk) > 5:
            lines.append(f"  ... +{len(raw_blk) - 5} more item(s) in full report")

    footer = f"FULL_REPORT: {_one_line(out_dir)}" if out_dir is not None else None
    phys = [ln for row in lines for ln in (row.splitlines() or [""])][: (19 if footer else 20)]
    if footer:
        phys.append(footer)
    return "\n".join(phys[:20]) + "\n"
