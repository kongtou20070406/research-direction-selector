"""Unified blind conference review panel & CLI entrypoint (`rds.doc.review_panel`).

Orchestrates `review`, `freeze`, `pitch`, `outline`, `code-audit`, `closeread`, `advisor`, `reader`, and `causal`
modes with a shared cross-mode `<=2`-round self-review error budget keyed by full `evidence_sha256`.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import importlib
import json
import sys
from pathlib import Path
from typing import Any

from rds.doc import ledger as _ledger
from rds.doc import review_advisor as _advisor
from rds.doc import review_core as _core
from rds.doc import review_modes as _modes
from rds.doc import review_prefix as _prefix
from rds.doc import review_readers as _readers
from rds.doc import review_triage as _triage
from rds.kernel import fs as _fs
from rds.kernel import profile as _profile

sys.dont_write_bytecode = True

# Re-export unified surface expected by CLI & callers.
build_cross_section_manifest = _core.build_cross_section_manifest
can_reuse_related_work = _core.can_reuse_related_work
extract_json_payload = _core.extract_json_payload
extract_pitch_excerpt = _core.extract_pitch_excerpt
infer_archetype = _core.infer_archetype
prepare_blank_bundle = _core.prepare_blank_bundle
prepare_code_bundle = _core.prepare_code_bundle
resolve_paper_root_target = _core.resolve_paper_root_target
split_tex_sections = _core.split_tex_sections
format_review_compact = _core.format_review_compact
build_triage = _triage.build_triage
pairwise_verdict = _triage.pairwise_verdict
format_stanford_review = _modes.format_stanford_review
write_stanford_report = _modes.write_stanford_report
_clean = _modes._clean
_overall_outlook = _modes._overall_outlook
_normalize_review = _triage.normalize_review
_call_reviewer_ex = _core.call_reviewer_text
build_pitch_prompt = _modes.build_pitch_prompt
build_compare_prompt = _modes.build_compare_prompt
build_code_audit_prompt = _core.build_code_audit_prompt
build_closeread_prompt = _core.build_closeread_prompt


def _resolve_archetype(text: str, archetype: str = "auto") -> str:
    norm = (archetype or "auto").strip().lower()
    return norm if norm in ("method", "discovery", "hybrid") else infer_archetype(text)


def _taste_header() -> str:
    block = _core.build_taste_block(compact=True, anchor_limit=2)
    return f"\n\nScientific Taste Constitution (apply rigorously):\n{block}\n" if block else ""


def _attach_critique_pass(target: Path, summary: dict[str, Any]) -> None:
    try:
        pb = importlib.import_module("rds.doc.paper_basis")
        if hasattr(pb, "attach_critique_pass"):
            pb.attach_critique_pass(target, summary)
    except (ImportError, AttributeError):
        pass


def build_prompt(
    text: str, *, venue: str = "ICML", persona: str = "calibrated", focus: str = "",
    page_images: list[str] | None = None, archetype: str = "auto", tier: str = "all",
    audit_summary: str | Path | None = None, formative: bool = False, prior_art: str = "",
    claims_text: str = "", deadline_freeze: bool = False,
) -> str:
    arch = _resolve_archetype(text, archetype)
    eff_tier = t if (t := (tier or "all").strip().lower()) in _triage.REVIEW_TIERS else "all"
    vis = (
        f"Rendered manuscript pages are present ({', '.join(page_images[:12])}); inspect figures/tables visually.\n"
        if page_images else "No compiled PDF page images were available in this bundle; note that figures were not visually inspected.\n"
    )
    ctx_parts = [p for p in (_core.format_audit_summary(audit_summary), prior_art, claims_text) if p]
    ctx_blk = ("\n\n".join(ctx_parts) + "\n\n") if ctx_parts else ""
    form_blk = _ledger.FORMATIVE_REVIEW_CLAUSE if formative else ""
    tail = _core.build_tier_prompt_tail(eff_tier, taste_header=_taste_header(), focus=focus, deadline_freeze=deadline_freeze)
    return (
        f"You are an independent blind {venue} reviewer (persona={persona}, archetype={arch}, tier={eff_tier}). "
        f"Evaluate ONLY the manuscript below.\n{_core.REVIEWER_ENV_BOUNDARY}{vis}"
        f"{_core.venue_tradition_clause(venue)}{_core.archetype_rubric_clause(arch, mode='review')}"
        f"{_core.tier_rubric_clause(eff_tier)}{form_blk}{tail}{ctx_blk}--- MANUSCRIPT ---\n{text}\n--- END ---"
    )


def run_pitch(target: Path, **kw: Any) -> dict[str, Any]:
    return _modes.run_pitch_impl(target, **kw)


def run_compare(candidate: Path, baseline: Path, **kw: Any) -> dict[str, Any]:
    kw.setdefault("taste_header", _taste_header())
    return _modes.run_compare_impl(candidate, baseline, **kw)


def run_code_audit(code_paths: list[Path], **kw: Any) -> dict[str, Any]:
    return _modes.run_code_audit_impl(code_paths, **kw)


def run_closeread(target: Path, **kw: Any) -> dict[str, Any]:
    return _modes.run_closeread_impl(target, **kw)


def run_reader(target: Path, **kw: Any) -> dict[str, Any]:
    kw.setdefault("report_fn", write_stanford_report)
    return _readers.run_reader_impl(target, **kw)


def run_outline(target: Path, **kw: Any) -> dict[str, Any]:
    kw.setdefault("report_fn", write_stanford_report)
    return _prefix.run_outline_impl(target, **kw)


def _make_hard_stop(
    out_dir: Path, *, freeze: bool, archetype: str, eff_tier: str, requested_reviewers: int,
    lineage_info: dict[str, Any] | None, stop_code: str, rr: int, ref_obj: dict[str, Any] | None,
    msg: str, write_stop: bool = True,
) -> dict[str, Any]:
    stop_path = out_dir / "review_stop.json"
    best_src = ref_obj if isinstance(ref_obj, dict) else {}
    res_stop: dict[str, Any] = {
        "mode": "freeze" if freeze else "review", "archetype": archetype, "tier": eff_tier,
        "ok": False, "hard_stop": stop_code, "exit_code": 2, "stop_file": str(stop_path),
        "panel_complete": False, "freeze_allowed": False, "valid_reviewers": 0,
        "requested_reviewers": requested_reviewers, "isolated_cwd": True, "manuscript_sha": "",
        "rw_sha256": "", "figures_sha256": "", "rendered_pages": 0, "sources": [],
        "consensus_score_6": None, "scoreboard": {}, "subscores": {},
        "recommended_track": "freeze_or_rollback", "best_score_6": best_src.get("best_score_6"),
        "best_manuscript_sha": str(best_src.get("best_manuscript_sha") or ""), "review_round": rr,
        "message": msg, "lineage": lineage_info, "triage": {}, "reviews": [],
    }
    if write_stop:
        try:
            with open(stop_path, "x", encoding="utf-8") as sfh:
                sfh.write(json.dumps(res_stop, ensure_ascii=False, indent=2) + "\n")
        except FileExistsError:
            pass
    return res_stop


def _prepare_panel_context(
    target: Path, *, out_dir: Path, model: str, cross_family: bool, cross_model: str, freeze: bool,
    prior_summary: Path | None, archetype: str, tier: str, timeout: int, dry_run: bool,
    history_dir: Path | None, audit_summary: str | Path | None, single_file: bool,
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    out_dir.mkdir(parents=True, exist_ok=True)
    target = resolve_paper_root_target(target, single_file=single_file)
    if isinstance(audit_summary, Path) and not audit_summary.is_file():
        stop = _make_hard_stop(
            out_dir, freeze=freeze, archetype=archetype, eff_tier=(tier or "all"),
            requested_reviewers=1, lineage_info=None, stop_code="INVALID_AUDIT_SUMMARY",
            rr=0, ref_obj=None, msg=f"missing --audit-summary: {audit_summary}", write_stop=False,
        )
        return stop, {}
    aud_blk = _core.format_audit_summary(audit_summary)
    _cf = _profile.role_model("cross-family-reviewer", skill="paper-write")
    _ir = _profile.role_model("independent-reviewer", skill="paper-write")
    primary = _profile.role_model(model, skill="paper-write") if model else (_cf or _ir)
    personas: list[tuple[str, str, str]] = [("fair", primary, "primary")]
    lineage_info: dict[str, Any] | None = None
    cm = ""
    if cross_family or freeze:
        cm = cross_model or (_ir if (_ir and _ir != primary) else _cf)
        l1, l2, indep, warn = _core.check_cross_family_lineage(primary, cm)
        lineage_info = {"primary_model": primary, "cross_model": cm, "primary_lineage": l1, "cross_lineage": l2, "independent": indep, "warning": warn}
        personas.append(("strict", cm, "cross_family"))
    eff_tier = t if (t := (tier or "all").strip().lower()) in _triage.REVIEW_TIERS else "all"
    prior_obj = _triage.load_review_history(target, prior_summary=prior_summary, history_dir=history_dir) if prior_summary is not None else None
    def _stop(code: str, rr: int, ref: Any, msg: str, ws: bool = True) -> dict[str, Any]:
        return _make_hard_stop(
            out_dir, freeze=freeze, archetype=archetype, eff_tier=eff_tier,
            requested_reviewers=len(personas), lineage_info=lineage_info,
            stop_code=code, rr=rr, ref_obj=ref, msg=msg, write_stop=ws,
        )

    if prior_summary is not None:
        ps_p = prior_summary.expanduser()
        for dst in (out_dir / "panel_summary.json", out_dir / "review_stop.json"):
            if _core.same_file(ps_p, dst):
                return _stop("PRIOR_SUMMARY_OUTPUT_ALIAS", 0, None, f"HARD STOP: --prior-summary {ps_p} aliases {dst}", False), {}
    if freeze and not dry_run and lineage_info is not None:
        l1, l2 = lineage_info["primary_lineage"], lineage_info["cross_lineage"]
        if (l1 and l2 and l1 == l2) or (primary and cm and primary.strip().lower() == cm.strip().lower()):
            return _stop("SAME_FAMILY_FREEZE", 0, None, f"HARD STOP (SAME_FAMILY_FREEZE): {primary} [{l1}] vs {cm} [{l2}]"), {}

    slot_token, expected_gen, disk_obj, eff_round = "", None, None, 0
    if not freeze and not dry_run:
        ttl_s = max((timeout if timeout > 0 else 1800) * max(1, len(personas)) + 300, 3600)
        admitted, slot_token, eff_round, disk_obj, stop_code, expected_gen = _triage.acquire_review_slot(
            target, max_rounds=_triage.MAX_SELF_REVIEW_ROUNDS, ttl_s=ttl_s, history_dir=history_dir,
        )
        if not admitted:
            hp = _triage.history_file_for_target(target, history_dir)
            msg = (
                f"HARD STOP (CORRUPT_REVIEW_HISTORY): {hp}"
                if stop_code == "CORRUPT_REVIEW_HISTORY"
                else f"HARD STOP (ROUND_2_CAP): {eff_round} review rounds done/active. Run `--mode freeze` for final cross-family gate or `--rollback method|novelty` to restart."
            )
            return _stop(stop_code or "ROUND_2_CAP", eff_round, disk_obj, msg), {}
    elif freeze and not dry_run:
        hist_state, disk_obj, _ = _triage.read_history_state(target, history_dir=history_dir)
        if hist_state == "corrupt":
            return _stop("CORRUPT_REVIEW_HISTORY", 0, None, f"HARD STOP (CORRUPT_REVIEW_HISTORY): {_triage.history_file_for_target(target, history_dir)}"), {}
        eff_round = _triage.get_prev_review_round(disk_obj)
        expected_gen = int((disk_obj or {}).get("rollback_gen") or 0) if isinstance(disk_obj, dict) else 0
        if _triage._prune_reservations((disk_obj or {}).get("active_reservations"), _triage.time.time())[0]:
            return _stop("ACTIVE_REVIEW_IN_PROGRESS", eff_round, disk_obj, "HARD STOP (ACTIVE_REVIEW_IN_PROGRESS): wait for active review slot."), {}
    return None, {
        "target": target, "aud_blk": aud_blk, "primary": primary, "personas": personas, "lineage_info": lineage_info,
        "eff_tier": eff_tier, "prior_obj": prior_obj, "slot_token": slot_token, "expected_gen": expected_gen,
        "disk_obj": disk_obj, "eff_round": eff_round, "out_dir": out_dir, "freeze": freeze, "timeout": timeout, "history_dir": history_dir,
    }


def _apply_history_sync(res: dict[str, Any], triage: dict[str, Any], sync_meta: dict[str, Any], committed_rr: int) -> None:
    if sync_meta.get("committed"):
        res["best_score_6"], res["best_manuscript_sha"] = sync_meta["best_score_6"], sync_meta["best_manuscript_sha"]
        if isinstance(frg := sync_meta.get("regression_guard"), dict):
            triage["regression_guard"] = frg
            if isinstance(triage.get("scoreboard"), dict):
                triage["scoreboard"].update(best_score_6=frg.get("best_score_6"), delta_vs_best=frg.get("delta_vs_best"))
            if sync_meta.get("reconciled"):
                triage.update(decision_state=sync_meta["decision_state"], recommended_gate=sync_meta["recommended_gate"], recommended_track=sync_meta["recommended_track"])
                res.update(freeze_allowed=False, recommended_track=sync_meta["recommended_track"])
                if isinstance(triage.get("scoreboard"), dict):
                    triage["scoreboard"].update(decision_state=sync_meta["decision_state"], loop_decision=sync_meta["loop_decision"], next_tier=sync_meta["next_tier"])
    elif sync_meta.get("error"):
        err_code = str(sync_meta["error"])
        res.update(
            ok=False, panel_complete=False, freeze_allowed=False, hard_stop=err_code, exit_code=2,
            history_commit_skipped=err_code, recommended_track="retry_or_rollback",
            message=f"HISTORY COMMIT REJECTED ({err_code})",
        )
        triage.update(decision_state=err_code, recommended_gate="retry_or_rollback", recommended_track="retry_or_rollback")
        if isinstance(triage.get("regression_guard"), dict):
            triage["regression_guard"]["review_round"] = committed_rr


def run_panel(
    target: Path, *, out_dir: Path, venue: str = "ICML", model: str = "", cross_family: bool = False,
    cross_model: str = "", freeze: bool = False, effort: str = "high", focus: str = "",
    prior_summary: Path | None = None, archetype: str = "auto", tier: str = "all",
    pdf_path: Path | None = None, timeout: int = _core.DEFAULT_EXEC_TIMEOUT,
    idle_timeout: Any = _core.UNSET_IDLE_TIMEOUT, runner: Any = None, dry_run: bool = False,
    history_dir: Path | None = None, audit_summary: str | Path | None = None, single_file: bool = False,
    formative: bool = False, with_prior_art: bool = True, live_prior_art: bool = False,
    with_front_read: bool | None = None, with_challenge: bool = True, deadline_freeze: bool = False,
    prefix_mode: str = "front2", skip_pitch: bool = False,
) -> dict[str, Any]:
    hard_stop, ctx = _prepare_panel_context(
        target, out_dir=out_dir, model=model, cross_family=cross_family, cross_model=cross_model, freeze=freeze,
        prior_summary=prior_summary, archetype=archetype, tier=tier, timeout=timeout, dry_run=dry_run,
        history_dir=history_dir, audit_summary=audit_summary, single_file=single_file,
    )
    if hard_stop is not None:
        return hard_stop
    slot_token, b_tok, b_sha = ctx["slot_token"], "", ""
    try:
        with _core.isolated_temp_dir("rds_iso_panel_") as iso_dir:
            mb = prepare_blank_bundle(ctx["target"], out_dir=iso_dir, pdf_path=pdf_path, dpi=120, allow_blueprint=False, single_file=single_file)
            b_sha = _triage.resolve_budget_evidence_sha(ctx["target"], str(mb["manuscript_sha256_full"]))
            if not freeze and not dry_run:
                bgt = _triage.reserve_shared_review_budget(ctx["target"], b_sha, mode="review", history_dir=history_dir)
                if not bgt["allowed"]:
                    return _make_hard_stop(
                        out_dir, freeze=False, archetype=archetype, eff_tier=ctx["eff_tier"],
                        requested_reviewers=len(ctx["personas"]), lineage_info=ctx["lineage_info"],
                        stop_code=bgt["code"], rr=bgt["used"], ref_obj=ctx["disk_obj"],
                        msg=bgt.get("message", ""),
                    )
                b_tok = str(bgt.get("token") or "")
            text = Path(mb["manuscript_file"]).read_text(encoding="utf-8", errors="replace")[:120_000]
            m_info = {
                "sha": str(mb["manuscript_sha256"]), "full_sha": b_sha, "rw_sha": str(mb["rw_sha256"]),
                "fig_sha": str(mb.get("figures_sha256") or ""), "srcs": list(mb["source_files"]),
                "page_imgs": list(mb.get("page_images") or []), "eff_arch": _resolve_archetype(text, archetype),
            }
            prefix_dag = _prefix.scan_causal_prefix_dag(text)
            eff_formative = bool(formative and not freeze)
            pa_items, pa_text = _ledger.build_prior_art_dossier(ctx["target"], text, live_arxiv=live_prior_art) if with_prior_art else ([], "")
            if pa_text:
                (iso_dir / "prior_art_dossier.md").write_text(pa_text + "\n", encoding="utf-8")
            l_obj, _, _ = _ledger.load_ledger(ctx["target"])
            claims_txt = _ledger.format_claims_for_prompt(l_obj)
            if dry_run:
                payload = {
                    "mode": "review", "dry_run": True, "deadline_freeze": bool(deadline_freeze),
                    "prefix_mode": prefix_mode, "skip_pitch": bool(skip_pitch), "causal_prefix_dag": prefix_dag, "archetype": m_info["eff_arch"],
                    "tier": ctx["eff_tier"], "scoring_mode": "formative" if eff_formative else "scored",
                    "prior_art_count": len(pa_items), "isolated_cwd": True, "resolved_target": str(ctx["target"]),
                    "audit_summary_embedded": bool(ctx["aud_blk"]), "audit_summary_chars": len(ctx["aud_blk"]),
                    "manuscript_sha": m_info["sha"], "rw_sha256": m_info["rw_sha"], "figures_sha256": m_info["fig_sha"],
                    "rendered_pages": len(m_info["page_imgs"]), "bib_files": mb["bib_files"],
                    "sources": m_info["srcs"], "personas": [p[0] for p in ctx["personas"]], "lineage": ctx["lineage_info"],
                }
                _fs.atomic_write_json(out_dir / "panel_summary.json", payload)
                return payload
            eff_front = (runner is None) if with_front_read is None else bool(with_front_read)
            front_pool = concurrent.futures.ThreadPoolExecutor(max_workers=1) if eff_front else None
            fut_front = front_pool.submit(
                _prefix.run_front_read_call, _prefix.slice_front_only(text), out_dir=out_dir,
                model=ctx["primary"], effort=effort, focus=focus, timeout=timeout,
                idle_timeout=idle_timeout, runner=runner, full_text=text, enable_challenge=with_challenge,
            ) if front_pool else None
            reviews, actual_by_slot = [], {}
            try:
                for persona, mdl, slot in ctx["personas"]:
                    prompt = build_prompt(
                        text, venue=venue, persona=persona, focus=focus, page_images=m_info["page_imgs"],
                        archetype=m_info["eff_arch"], tier=ctx["eff_tier"], audit_summary=ctx["aud_blk"],
                        formative=eff_formative, prior_art=pa_text, claims_text=claims_txt, deadline_freeze=deadline_freeze,
                    )
                    ok, parsed, raw, actual_mdl, diag = _core.call_reviewer_json(
                        prompt, cwd=iso_dir, model=mdl, effort=effort, out_file=out_dir / f"review_{persona}.json",
                        timeout=timeout, idle_timeout=idle_timeout, runner=runner,
                    )
                    actual_by_slot[slot] = actual_mdl
                    norm = _triage.normalize_review(parsed, persona, require_blockers=freeze, formative=eff_formative) if (ok and parsed) else None
                    if norm:
                        norm.update(
                            ok=True, requested_model=mdl, model_used=actual_mdl, family_slot=slot,
                            manuscript_sha=m_info["sha"], rw_sha256=m_info["rw_sha"],
                            figures_sha256=m_info["fig_sha"], **({"diagnostic": diag} if diag else {}),
                        )
                        reviews.append(norm)
                    else:
                        reviews.append({
                            "persona": persona, "ok": False, "requested_model": mdl, "model_used": actual_mdl,
                            "family_slot": slot, "diagnostic": diag or "schema_validation_failed", "error": raw[:300],
                        })
                front_res = fut_front.result() if fut_front else {}
            finally:
                if front_pool:
                    front_pool.shutdown(wait=True)
            cloze_res = _prefix.run_causal_prefix_cloze(
                text, mode="all_sections", out_dir=out_dir, model=ctx["primary"], effort=effort,
                timeout=timeout, idle_timeout=idle_timeout, runner=runner,
                total_main_pages=max(1, len(m_info["page_imgs"]) or 9),
            ) if prefix_mode == "all_sections" else None
        lineage_info = ctx["lineage_info"]
        if lineage_info is not None and "primary" in actual_by_slot and "cross_family" in actual_by_slot:
            l1, l2, indep, warn = _core.check_cross_family_lineage(actual_by_slot["primary"], actual_by_slot["cross_family"])
            lineage_info = {
                "primary_model": actual_by_slot["primary"], "cross_model": actual_by_slot["cross_family"],
                "primary_lineage": l1, "cross_lineage": l2, "independent": indep, "warning": warn,
            }
        ok_reviews = [r for r in reviews if r.get("ok")]
        ok_scores = [r["score_6"] for r in ok_reviews if isinstance(r.get("score_6"), (int, float))]
        req_dims = ("method", "novelty", "exposition", "question_tension", "evidence_validity")
        freeze_dims_ok = bool(ok_scores) and all(all(k in (r.get("subscores") or {}) for k in req_dims) for r in ok_reviews)
        panel_complete = (len(ok_reviews) == len(ctx["personas"])) and (not freeze or (freeze_dims_ok and (lineage_info is None or bool(lineage_info.get("independent", False)))))
        consensus = round(sum(ok_scores) / len(ok_scores), 2) if (ok_scores and not eff_formative) else None
        prev_obj = {**ctx["disk_obj"], "review_round": ctx["eff_round"]} if isinstance(ctx["disk_obj"], dict) else None
        triage = build_triage(
            reviews, prev_summary=prev_obj, stall_prior=ctx["prior_obj"], cur_score=consensus,
            cur_sha=m_info["sha"], tier=ctx["eff_tier"], freeze=freeze, panel_complete=panel_complete,
        )
        cm_rows = [c for r in ok_reviews for c in (r.get("claim_evidence_matrix") or []) if isinstance(c, dict)]
        claim_audit = _ledger.reconcile_claims_with_ledger(ctx["target"], claim_rows=cm_rows, main_text=text) if (cm_rows or l_obj.get("claims")) else None
        claim_ok = True if claim_audit is None else bool(claim_audit.get("ok"))
        f_blk = int(front_res.get("blocking_count") or 0) if front_res.get("ok") else 0
        dr_cur = list(triage.get("decision_reasons") or [])
        if f_blk > 0 and "front_cold_read_blocker" not in dr_cur:
            dr_cur.append("front_cold_read_blocker")
        if not claim_ok and triage.get("decision_state") in ("READY_TO_FREEZE", "ADVANCE_TIER", "PROSE_REVISION", "CONTINUE_CURRENT_TIER"):
            triage.update(decision_state="EVIDENCE_BLOCKED", recommended_gate="claim_before_code_triage", recommended_track="track1_method_upgrade")
        if f_blk > 0 and triage.get("decision_state") == "READY_TO_FREEZE":
            triage.update(decision_state="PROSE_REVISION", recommended_gate="prose_polish", recommended_track="track3_bounded_polish")
            if isinstance(triage.get("scoreboard"), dict):
                triage["scoreboard"].update(decision_state="PROSE_REVISION", loop_decision="continue_current_tier")
        triage["decision_reasons"] = dr_cur
        rg = triage.get("regression_guard") or {}
        panel_ok = bool(ok_reviews) and (panel_complete if freeze else True) and claim_ok
        prior_delta = None
        if ctx["disk_obj"] is None and isinstance(ctx["prior_obj"], dict) and consensus is not None:
            p_vals = [float(ctx["prior_obj"][k]) for k in ("best_score_6", "consensus_score_6") if _triage._is_valid_score(ctx["prior_obj"].get(k))]
            prior_delta = round(consensus - max(p_vals), 2) if p_vals else None
        res: dict[str, Any] = {
            "mode": "freeze" if freeze else "review", "scoring_mode": "formative" if eff_formative else "scored",
            "archetype": m_info["eff_arch"], "tier": ctx["eff_tier"], "prior_art_count": len(pa_items), "prior_art": pa_items[:6],
            "ok": panel_ok, "panel_complete": panel_complete,
            "freeze_allowed": bool(freeze and panel_ok and panel_complete and triage.get("decision_state") == "READY_TO_FREEZE" and f_blk == 0),
            "valid_reviewers": len(ok_reviews), "requested_reviewers": len(ctx["personas"]), "isolated_cwd": True,
            "resolved_target": str(ctx["target"]), "audit_summary_embedded": bool(ctx["aud_blk"]), "audit_summary_chars": len(ctx["aud_blk"]),
            "manuscript_sha": m_info["sha"], "rw_sha256": m_info["rw_sha"], "figures_sha256": m_info["fig_sha"],
            "rendered_pages": len(m_info["page_imgs"]), "sources": m_info["srcs"],
            "consensus_score_6": consensus, "delta_vs_prior_summary": prior_delta, "scoreboard": triage.get("scoreboard", {}), "subscores": triage.get("subscores", {}),
            "recommended_track": triage.get("recommended_track", ""), "best_score_6": rg.get("best_score_6"),
            "best_manuscript_sha": rg.get("best_manuscript_sha", ""), "review_round": rg.get("review_round", ctx["eff_round"]),
            "lineage": lineage_info, "claim_audit": claim_audit, "drifted_claim_count": len(claim_audit["drifted_claim_ids"]) if claim_audit else 0,
            "front_read": front_res, "front_blocking_count": f_blk, "triage": triage, "reviews": reviews,
            "deadline_freeze": bool(deadline_freeze), "causal_prefix_dag": prefix_dag,
            **({"diagnostic": str(reviews[0].get("diagnostic") or "")} if (not ok_reviews and reviews) else {}),
        }
        if cloze_res is not None:
            res["causal_prefix_cloze"] = cloze_res
        if panel_ok and ok_reviews:
            if b_tok:
                _triage.commit_shared_review_budget(ctx["target"], b_sha, b_tok, mode="review", history_dir=history_dir)
                b_tok = ""
            sync_meta: dict[str, Any] = {}
            committed_rr = _triage.save_review_history(
                ctx["target"], res, history_dir=history_dir, reservation_token=slot_token,
                expected_gen=ctx["expected_gen"], out_meta=sync_meta,
            )
            res["review_round"], slot_token = committed_rr, ""
            _apply_history_sync(res, triage, sync_meta, committed_rr)
            _attach_critique_pass(ctx["target"], res)
        res["stanford_report"] = str(write_stanford_report(res, out_dir, raw_text=text))
        _fs.atomic_write_json(out_dir / "panel_summary.json", res)
        return res
    finally:
        if b_tok:
            _triage.release_shared_review_budget(ctx["target"], b_sha, b_tok, history_dir=history_dir)
        if slot_token:
            _triage.release_review_slot(ctx["target"], slot_token, history_dir=history_dir)


def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Unified Gate 1-3 blind conference review & code-audit engine.")
    ap.add_argument("target", nargs="?", type=Path, default=None)
    ap.add_argument("--mode", choices=("review", "pitch", "outline", "freeze", "code-audit", "closeread", "advisor", "reader", "causal"), default="review")
    ap.add_argument("--out-dir", type=Path, default=None)
    ap.add_argument("--venue", default="ICML")
    ap.add_argument("--model", default="")
    ap.add_argument("--effort", default="high")
    ap.add_argument("--cross-family", action="store_true")
    ap.add_argument("--cross-model", default="")
    ap.add_argument("--compare", type=Path, default=None)
    ap.add_argument("--n", type=int, default=3)
    ap.add_argument("--max-rounds", type=int, default=5)
    ap.add_argument("--no-adaptive", action="store_true")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--archetype", choices=("auto", "method", "discovery", "hybrid"), default="auto")
    ap.add_argument("--tier", choices=_triage.REVIEW_TIERS, default="all")
    ap.add_argument("--rollback", choices=("tier1", "tier2", "method", "novelty"), default="")
    ap.add_argument("--rollback-reason", default="")
    ap.add_argument("--focus", default="")
    ap.add_argument("--granularity", choices=("section", "coarse"), default="section")
    ap.add_argument("--no-ledger-sync", action="store_true")
    ap.add_argument("--formative", action="store_true")
    ap.add_argument("--scored", action="store_true")
    ap.add_argument("--no-prior-art", action="store_true")
    ap.add_argument("--live-prior-art", action="store_true")
    ap.add_argument("--no-front-read", action="store_true")
    ap.add_argument("--no-challenge", action="store_true")
    ap.add_argument("--prefix-mode", choices=("front2", "all_sections", "off"), default="front2")
    ap.add_argument("--stanford", action="store_true")
    ap.add_argument("--timeout", type=int, default=_core.DEFAULT_EXEC_TIMEOUT)
    ap.add_argument("--idle-timeout", type=int, default=None)
    ap.add_argument("--blank-bundle", action="store_true")
    ap.add_argument("--dpi", type=int, default=180)
    ap.add_argument("--pdf", type=Path, default=None)
    ap.add_argument("--image", type=Path, default=None)
    ap.add_argument("--author-claim", default="")
    ap.add_argument("--code", action="append", type=Path, default=[])
    ap.add_argument("--with-paper", action="store_true")
    ap.add_argument("--recheck", type=Path, default=None)
    ap.add_argument("--prior-summary", type=Path, default=None)
    ap.add_argument("--require-clean", action="store_true")
    ap.add_argument("--check-rw-reuse", type=Path, default=None)
    ap.add_argument("--compact", action="store_true")
    ap.add_argument("--audit-summary", type=Path, default=None)
    ap.add_argument("--single-file", action="store_true")
    ap.add_argument("--deadline", action="store_true")
    ap.add_argument("--skip-pitch", action="store_true")
    ap.add_argument("--prepare-only", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    return ap


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if dup := _core.find_duplicate_singleton_flag(raw_argv):
        print(f"review_panel: {dup}", file=sys.stderr)
        return 2
    ap = _build_parser()
    args = ap.parse_args(raw_argv)
    eff_dry = bool(args.dry_run or args.prepare_only)
    out_dir = args.out_dir or _core.make_isolated_dir("rds_review_")
    eff_idle = _core.UNSET_IDLE_TIMEOUT if args.idle_timeout is None else args.idle_timeout
    model = _profile.role_model(args.model, skill="paper-write") if args.model else _profile.role_model("independent-reviewer", skill="paper-write")

    def _emit(payload: dict[str, Any]) -> None:
        if args.stanford:
            print(format_stanford_review(payload, out_dir=out_dir), end="")
        elif args.compact:
            print(format_review_compact(payload, out_dir=out_dir), end="")
        else:
            print(json.dumps(payload, ensure_ascii=False, indent=2))

    if args.check_rw_reuse is not None:
        if args.target is None:
            ap.error("target is required with --check-rw-reuse")
        print(json.dumps(can_reuse_related_work(args.target, args.check_rw_reuse), ensure_ascii=False, indent=2))
        return 0
    if args.blank_bundle:
        if args.target is None:
            ap.error("target is required with --blank-bundle")
        mb_out = prepare_blank_bundle(args.target, out_dir=args.out_dir, pdf_path=args.pdf, dpi=args.dpi, single_file=args.single_file)
        print(json.dumps(mb_out, ensure_ascii=False, indent=2))
        return 0
    if args.mode == "code-audit":
        code_dirs = list(args.code) + ([args.target] if (not args.with_paper and args.target is not None) else [])
        res = run_code_audit(
            code_dirs, out_dir=out_dir, paper_target=(args.target if (args.with_paper and args.target) else None),
            recheck_from=args.recheck, venue=args.venue, model=model, effort=args.effort,
            timeout=args.timeout, idle_timeout=eff_idle, dry_run=eff_dry,
        )
        _emit(res)
        return 0 if eff_dry else (0 if (res.get("clean") if args.require_clean else res.get("ok")) else 1)
    if args.target is None:
        ap.error("target manuscript is required")
    if args.target.is_file() and args.target.suffix.lower() == ".json" and not args.compare:
        loaded = _fs.read_json_safe(args.target)
        if not isinstance(loaded, dict):
            print(f"review_panel: invalid JSON payload: {args.target}", file=sys.stderr)
            return 2
        print(format_stanford_review(loaded, out_dir=args.out_dir or args.target.parent), end="")
        return 0
    if args.rollback:
        rb = _triage.record_manual_rollback(args.target, args.rollback, reason=args.rollback_reason)
        print(json.dumps(rb, ensure_ascii=False, indent=2))
        return 0 if rb.get("ok") else int(rb.get("exit_code") or 2)
    if args.compare:
        res = run_compare(
            args.target, args.compare, out_dir=out_dir, venue=args.venue, model=model, effort=args.effort,
            rounds=args.n, max_rounds=args.max_rounds, adaptive=not args.no_adaptive, seed=args.seed,
            focus=args.focus, timeout=args.timeout, idle_timeout=eff_idle, dry_run=eff_dry, single_file=args.single_file,
        )
        _emit(res)
        return 1 if (res.get("verdict") in ("revert_soundness_regression", "revert_contribution_dilution", "incomplete") or not res.get("ok", True)) else 0
    if args.mode == "pitch":
        res = run_pitch(
            args.target, out_dir=out_dir, venue=args.venue, model=model, effort=args.effort,
            timeout=args.timeout, idle_timeout=eff_idle, image=args.image,
            author_claim=args.author_claim, archetype=args.archetype, dry_run=eff_dry,
        )
        _emit(res)
        return 0 if (eff_dry or res.get("ok")) else 1
    if args.mode == "advisor":
        res = _advisor.run_advisor(
            args.target, out_dir=out_dir, venue=args.venue, model=args.model, cross_family=True,
            cross_model=args.cross_model, effort=args.effort, focus=args.focus,
            prior_summary=args.prior_summary, pdf_path=args.pdf, audit_summary=args.audit_summary,
            timeout=args.timeout, idle_timeout=eff_idle, dry_run=eff_dry,
            single_file=args.single_file, deadline_freeze=args.deadline,
        )
        print(_advisor.format_advisor_compact(res, out_dir=out_dir), end="") if args.compact else _emit(res)
        return 0 if (eff_dry or res.get("ok")) else 1
    if args.mode == "closeread":
        res = run_closeread(
            args.target, out_dir=out_dir, venue=args.venue, model=model, effort=args.effort,
            focus=args.focus, pdf_path=args.pdf, timeout=args.timeout, idle_timeout=eff_idle,
            dry_run=eff_dry, audit_summary=args.audit_summary, single_file=args.single_file,
        )
        _emit(res)
        return 0 if eff_dry else (0 if (res.get("ok") and (res.get("freeze_allowed") or not args.require_clean)) else 1)
    if args.mode == "outline":
        res = run_outline(
            args.target, out_dir=out_dir, model=args.model, effort=args.effort, focus=args.focus,
            pdf_path=args.pdf, timeout=args.timeout, idle_timeout=eff_idle, dry_run=eff_dry,
            single_file=args.single_file, with_prior_art=not args.no_prior_art,
            live_prior_art=args.live_prior_art, with_front_read=not args.no_front_read,
            with_challenge=not args.no_challenge,
        )
        _emit(res)
        return 0 if eff_dry else (0 if res.get("ok") else 1)
    if args.mode == "causal":
        res = _prefix.run_causal_masked_audit(args.target, out_dir=out_dir, dry_run=eff_dry, timeout=args.timeout or 300)
        _emit(res)
        return 0 if (eff_dry or res.get("ok")) else 1
    if args.mode == "reader":
        res = run_reader(
            args.target, out_dir=out_dir, model=args.model, effort=args.effort, focus=args.focus,
            pdf_path=args.pdf, timeout=args.timeout, idle_timeout=eff_idle, dry_run=eff_dry,
            single_file=args.single_file, granularity=args.granularity, sync_ledger=not args.no_ledger_sync,
        )
        _emit(res)
        return 0 if eff_dry else (0 if (res.get("ok") and (not args.require_clean or res.get("blocking_count", 0) == 0)) else 1)
    res = run_panel(
        args.target, out_dir=out_dir, venue=args.venue, model=args.model, cross_family=args.cross_family,
        cross_model=args.cross_model, freeze=(args.mode == "freeze"), effort=args.effort, focus=args.focus,
        prior_summary=args.prior_summary, archetype=args.archetype, tier=args.tier, pdf_path=args.pdf,
        timeout=args.timeout, idle_timeout=eff_idle, dry_run=eff_dry, audit_summary=args.audit_summary,
        single_file=args.single_file, formative=bool(args.formative and not args.scored),
        with_prior_art=not args.no_prior_art, live_prior_art=args.live_prior_art,
        with_front_read=(False if args.prefix_mode == "off" else not args.no_front_read),
        with_challenge=not args.no_challenge, deadline_freeze=args.deadline,
        prefix_mode=args.prefix_mode, skip_pitch=args.skip_pitch,
    )
    if res.get("hard_stop") and res.get("message"):
        print(str(res["message"]), file=sys.stderr)
    _emit(res)
    return int(res.get("exit_code") or 2) if res.get("hard_stop") else (0 if (eff_dry or res.get("ok")) else 1)
