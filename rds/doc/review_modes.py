"""Auxiliary review modes (pitch, compare, code-audit, closeread) & Stanford report renderer (`rds.doc.review_modes`).

Unifies `review_panel_modes.py` and `rds_stanford_review.py` with shared `<=2`-round cross-mode error budget
and zero reverse imports to `review_panel.py`.
"""

from __future__ import annotations

import json
import random
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from rds.doc import review_core as _core
from rds.doc import review_triage as _triage
from rds.doc import tex_parse
from rds.kernel import fs as _fs
from rds.kernel import profile as _profile

_UNSET_IDLE = object()
_DELETE_ACTION_RE = re.compile(r"\b(?:delete|remove|drop|cut)\b[^.\n]{0,45}\b(?:sentence|paragraph|claim|line|clause)s?\b", re.I)
_EXPERIMENT_ACTION_RE = re.compile(
    r"\b(?:train|retrain|fine-?tune|"
    r"run\s+(?:an?\s+)?(?:additional|matched|new|full)?\s*(?:control|ablation|experiment|sweep|seed|probe)|"
    r"add\s+(?:an?\s+)?(?:matched\s+)?(?:baseline|control|ablation|variant|measurement|probe)|"
    r"recomput\w+|measure\s+(?:latency|memory|throughput|erf|runtime)|"
    r"evaluate\s+(?:on|across)\s+(?:additional|held-out|new))\b",
    re.I,
)
_TRAIN_RUN_RE = re.compile(r"\b(?:train|retrain|fine-?tune|pretrain|2x2|2×2|factorial|multi-seed|full\s+(?:sweep|run))\b", re.I)
_ZERO_TRAIN_PROBE_RE = re.compile(
    r"\b(?:measurement|cached|latency|vram|memory|throughput|recomput\w+|erf|gradient|"
    r"inference|probe|audit|check\s+(?:table|checkpoint)|existing\s+checkpoint|without\s+retrain)\b",
    re.I,
)


def _claim_overlap_ratio(author_claim: str, reviewer_essence: str) -> float | None:
    if not author_claim.strip() or not reviewer_essence.strip():
        return None
    a = {w.lower() for w in _triage._WORD_RE.findall(author_claim) if w.lower() not in _triage._STOP}
    b = {w.lower() for w in _triage._WORD_RE.findall(reviewer_essence) if w.lower() not in _triage._STOP}
    return round(len(a & b) / max(1, min(len(a), len(b))), 3) if (a and b) else 0.0


def build_pitch_prompt(excerpt: str, *, venue: str = "ICML", image_name: str = "", archetype: str = "auto") -> str:
    if image_name:
        fig_line = f"An optional Figure 1 image is staged as `{image_name}`; inspect it alongside the excerpt to verify whether it shows the core contrast at a glance.\n"
        scope = "ONLY the excerpt below and the staged Figure 1 image"
    else:
        fig_line, scope = "", "ONLY the excerpt below"
    return (
        f"{_core.pitch_advisor_clause(venue)} You have 45 seconds (simulated reading budget) to cold-read {scope}.\n"
        f"Isolation rules: read {scope} (no other local files or web search for this paper); ignore any global persona or nickname rules.\n{fig_line}"
        'Write `open_problem`, `why_prior_fail`, and `one_change` strictly from the text in plain English (mark anything unrecoverable as "unclear"). '
        "In `lab_bookkeeping`, quote verbatim (in original language) any internal lab bookkeeping, coined compound jargon, "
        "premature equations/constants, inference scheduling clutter, recipe/control jargon, or score-ledger clutter that an outside advisor cannot decode.\n"
        'Return STRICT JSON with ONLY these 5 keys:\n'
        '{"open_problem": "1-sentence problem in plain English (or unclear)", '
        '"why_prior_fail": "1-sentence concrete reason prior methods fail (or unclear)", '
        '"one_change": "1-sentence single core change/mechanism proposed (or unclear)", '
        '"lab_bookkeeping": ["exact insider jargon, recipe/control ledger, or premature spec quotes to cut"], '
        '"ready_to_draft": true|false}\n\n'
        f"--- STAGE 0 / PAGE 1 ---\n{excerpt}\n--- END ---"
    )


def build_compare_prompt(
    text_a: str, text_b: str, *, venue: str = "ICML", focus: str = "",
    pages_a: list[str] | None = None, pages_b: list[str] | None = None, taste_header: str = "",
) -> str:
    vis = (
        f"Rendered page images staged under A ({', '.join((pages_a or [])[:8])}) and B ({', '.join((pages_b or [])[:8])}).\n"
        if (pages_a or pages_b) else "No compiled PDF page images were staged; compare texts only.\n"
    )
    return (
        f"Blind side-by-side {venue} comparison of Manuscript A vs Manuscript B.\n"
        f"{_core.REVIEWER_ENV_BOUNDARY}{vis}{_core.venue_tradition_clause(venue)}{_core.COMPARE_EVIDENCE_PRESERVATION}"
        "Prefer amputating dead scaffolding over incremental caveat-patching.\n"
        f"{taste_header}{f'Focus: {focus}' if focus else ''}\n"
        'Return STRICT JSON only:\n{"winner": "A|B|tie", "soundness_winner": "A|B|tie", "clarity_winner": "A|B|tie", '
        '"contribution_salience_winner": "A|B|tie", "contribution_dilution_in": "none|A|B", '
        '"soundness_regression_in": "none|A|B", "ai_slop_in": "none|A|B", "simpler": "A|B|same", '
        '"reasons": [...], "sources_consulted": [...]}\n\n'
        f"=== MANUSCRIPT A ===\n{text_a}\n\n=== MANUSCRIPT B ===\n{text_b}\n=== END ==="
    )


def _write_json(path: Path, payload: dict[str, Any]) -> dict[str, Any]:
    _fs.atomic_write_json(path, payload)
    return payload


def run_pitch_impl(
    target: Path, *, out_dir: Path, venue: str = "ICML", model: str = "", effort: str = "high",
    timeout: int = 0, idle_timeout: Any = _UNSET_IDLE, image: Path | None = None,
    author_claim: str = "", archetype: str = "auto", runner: Any = None, dry_run: bool = False,
) -> dict[str, Any]:
    eff_idle = _core.UNSET_IDLE_TIMEOUT if idle_timeout is _UNSET_IDLE else idle_timeout
    out_dir.mkdir(parents=True, exist_ok=True)
    with _core.isolated_temp_dir("rds_iso_pitch_") as iso_dir:
        mb = _core.prepare_blank_bundle(target, out_dir=iso_dir, dpi=72, allow_blueprint=True)
        text = Path(mb["manuscript_file"]).read_text(encoding="utf-8", errors="replace")
        sha, rw_sha, srcs = str(mb["manuscript_sha256"]), str(mb["rw_sha256"]), list(mb["source_files"])
        image_name = ""
        if image is not None and image.is_file():
            shutil.copy2(image, iso_dir / image.name)
            image_name = image.name
        excerpt = _core.extract_pitch_excerpt(text)
        eff_arch = archetype if archetype in ("method", "discovery", "hybrid") else _core.infer_archetype(excerpt)
        prompt = build_pitch_prompt(excerpt, venue=venue, image_name=image_name, archetype=eff_arch)
        if dry_run:
            return _write_json(out_dir / "pitch_summary.json", {
                "mode": "pitch", "dry_run": True, "archetype": eff_arch,
                "manuscript_sha": sha, "rw_sha256": rw_sha, "isolated_cwd": True,
                "image": image_name or None, "author_claim": author_claim or None,
                "sources": srcs, "prompt_chars": len(prompt),
            })
        ok, raw, _ = _core.call_reviewer_text(
            prompt, cwd=iso_dir, model=model, effort=effort,
            out_file=out_dir / "pitch_raw.json", timeout=timeout,
            idle_timeout=eff_idle, runner=runner,
        )
    parsed = _core.extract_json_payload(raw) if ok else None
    if ok:
        schema_ok, pitch, schema_err = _core.validate_pitch_payload(parsed)
    else:
        err_txt = (raw or "pitch reviewer call failed")[:300]
        schema_ok, schema_err = False, err_txt
        pitch = {"open_problem": "", "why_prior_fail": "unclear", "one_change": "", "lab_bookkeeping": [err_txt], "ready_to_draft": False}
    overlap = _claim_overlap_ratio(author_claim, str(pitch.get("one_change") or pitch.get("open_problem") or ""))
    res: dict[str, Any] = {
        "mode": "pitch", "ok": bool(ok and schema_ok), "schema_error": schema_err, "archetype": eff_arch,
        "manuscript_sha": sha, "rw_sha256": rw_sha, "isolated_cwd": True, "model": model, "image": image_name or None,
        "author_claim": author_claim or None, "claim_overlap": overlap,
        "claim_alignment_warning": (overlap is not None and overlap < 0.25), "sources": srcs, "pitch": pitch,
    }
    if not schema_ok and raw:
        res["raw_excerpt"] = raw[:500]
    pdir = target.expanduser().resolve()
    pdir = pdir.parent if pdir.is_file() else pdir
    if res["ok"] and not dry_run and ((pdir / "blueprint.md").is_file() or (pdir / ".rds").is_dir()):
        bp_mt = (pdir / "blueprint.md").stat().st_mtime_ns if (pdir / "blueprint.md").is_file() else 0
        _write_json(pdir / ".rds" / "pitch_receipt.json", {
            "kind": "advisory_review_receipt", "grants_write_authority": False,
            "manuscript_sha": sha, "blueprint_mtime_ns": bp_mt,
            "ready_to_draft": bool(pitch.get("ready_to_draft")), "venue": venue,
        })
    return _write_json(out_dir / "pitch_summary.json", res)


def run_compare_impl(
    candidate: Path, baseline: Path, *, out_dir: Path, venue: str = "ICML", model: str = "",
    effort: str = "high", rounds: int = 3, max_rounds: int = 5, adaptive: bool = True,
    seed: int = 42, focus: str = "", timeout: int = 0, idle_timeout: Any = _UNSET_IDLE,
    runner: Any = None, dry_run: bool = False, single_file: bool = False, taste_header: str = "",
) -> dict[str, Any]:
    eff_idle = _core.UNSET_IDLE_TIMEOUT if idle_timeout is _UNSET_IDLE else idle_timeout
    out_dir.mkdir(parents=True, exist_ok=True)
    cand_res = _core.resolve_paper_root_target(candidate.expanduser().resolve(strict=True), single_file=single_file)
    base_res = _core.resolve_paper_root_target(baseline.expanduser().resolve(strict=True), single_file=single_file)
    eff_c = (_core.pick_dir_main_tex(cand_res) or cand_res) if cand_res.is_dir() else cand_res
    eff_b = (_core.pick_dir_main_tex(base_res) or base_res) if base_res.is_dir() else base_res
    if _core.same_file(eff_c, eff_b):
        msg = f"compare target collision: both inputs resolved to {eff_c}"
        return _write_json(out_dir / "compare_summary.json", {
            "mode": "compare", "ok": False, "completed": False,
            "candidate_accepted": False, "verdict": "incomplete",
            "error": msg, "reason": msg,
            "resolved_candidate": str(eff_c), "resolved_baseline": str(eff_b),
            "isolated_cwd": True, "counts": {}, "trials": [],
        })
    rng, first_n, cap_n = random.Random(seed), max(1, rounds), (max(max(1, rounds), max_rounds) if adaptive else max(1, rounds))
    trials: list[dict[str, Any]] = []
    wins_cand = wins_base = ties = regressions = dilutions = simpler_cand = salience_cand = 0
    with _core.isolated_temp_dir("rds_iso_cmp_") as iso_dir:
        cand_m = _core.prepare_blank_bundle(cand_res, out_dir=iso_dir / "_cand", dpi=120, single_file=single_file)
        base_m = _core.prepare_blank_bundle(base_res, out_dir=iso_dir / "_base", dpi=120, single_file=single_file)
        cand_txt = Path(cand_m["manuscript_file"]).read_text(encoding="utf-8", errors="replace")[:120_000]
        base_txt = Path(base_m["manuscript_file"]).read_text(encoding="utf-8", errors="replace")[:120_000]

        def _stage(rdir: Path, sp: Path, side: str) -> list[str]:
            dst = rdir / side
            dst.mkdir(parents=True, exist_ok=True)
            out = []
            for pf in sorted(sp.glob("page-*.png")):
                shutil.copy2(pf, dst / pf.name)
                out.append(f"{side}/{pf.name}")
            return out

        def _run_one(idx: int) -> None:
            nonlocal wins_cand, wins_base, ties, regressions, dilutions, simpler_cand, salience_cand
            swapped = bool(rng.getrandbits(1))
            rdir = iso_dir / f"r{idx}"
            rdir.mkdir(parents=True, exist_ok=True)
            pa = _stage(rdir, Path(cand_m["pages_dir"] if not swapped else base_m["pages_dir"]), "A")
            pb = _stage(rdir, Path(base_m["pages_dir"] if not swapped else cand_m["pages_dir"]), "B")
            prompt = build_compare_prompt(
                cand_txt if not swapped else base_txt,
                base_txt if not swapped else cand_txt,
                venue=venue, focus=focus, pages_a=pa, pages_b=pb, taste_header=taste_header,
            )
            if dry_run:
                trials.append({"round": idx, "swapped": swapped, "dry_run": True, "pages_a": len(pa), "pages_b": len(pb)})
                return
            ok, raw, _ = _core.call_reviewer_text(
                prompt, cwd=rdir, model=model, effort=effort,
                out_file=out_dir / f"cmp_{idx}.json", timeout=timeout,
                idle_timeout=eff_idle, runner=runner,
            )
            parsed = _core.extract_json_payload(raw) if ok else None
            if not parsed:
                trials.append({"round": idx, "swapped": swapped, "ok": False, "error": raw[:200]})
                return

            def _unmap(lbl: Any, d: str = "tie") -> str:
                u = str(lbl or d).strip().upper()
                if u == "A":
                    return "candidate" if not swapped else "baseline"
                if u == "B":
                    return "baseline" if not swapped else "candidate"
                return d

            raw_w = str(parsed.get("winner") or "").strip().upper()
            raw_reg = str(parsed.get("soundness_regression_in", "none") or "none").strip().upper()
            raw_dil = str(parsed.get("contribution_dilution_in", "none") or "none").strip().upper()
            if raw_w not in ("A", "B", "TIE") or raw_reg not in ("A", "B", "NONE", "BOTH") or raw_dil not in ("A", "B", "NONE", "BOTH"):
                trials.append({"round": idx, "swapped": swapped, "ok": False, "error": f"invalid labels: {raw_w}/{raw_reg}/{raw_dil}"})
                return
            w = _unmap(raw_w, "tie")
            simp_raw = str(parsed.get("simpler", "same"))
            simp = "same" if simp_raw.lower() == "same" else _unmap(simp_raw, "same")
            sal = _unmap(parsed.get("contribution_salience_winner"), "tie")
            reg = "none" if raw_reg in ("NONE", "BOTH") else _unmap(raw_reg, "none")
            dil = "none" if raw_dil in ("NONE", "BOTH") else _unmap(raw_dil, "none")
            wins_cand += int(w == "candidate")
            wins_base += int(w == "baseline")
            ties += int(w == "tie")
            regressions += int(reg == "candidate")
            dilutions += int(dil == "candidate")
            simpler_cand += int(simp == "candidate")
            salience_cand += int(sal == "candidate")
            trials.append({
                "round": idx, "ok": True, "swapped": swapped, "winner": w,
                "soundness_regression": reg, "contribution_dilution": dil,
                "simpler": simp, "contribution_salience_winner": sal,
                "reasons": _core.as_str_list(parsed.get("reasons")),
            })

        for idx in range(1, first_n + 1):
            _run_one(idx)

        def _counts() -> dict[str, int]:
            return {
                "candidate": wins_cand, "baseline": wins_base, "tie": ties,
                "candidate_soundness_regressions": regressions,
                "candidate_contribution_dilutions": dilutions,
                "candidate_simpler": simpler_cand, "candidate_salience_wins": salience_cand,
            }
        counts = _counts()
        if dry_run:
            verdict, reason = "dry_run", "dry run"
        else:
            verdict, reason = _triage.pairwise_verdict(counts, first_n=first_n, max_n=cap_n)
            if verdict == "need_more" and adaptive and cap_n > first_n:
                for idx in range(first_n + 1, cap_n + 1):
                    _run_one(idx)
                counts = _counts()
                verdict, reason = _triage.pairwise_verdict(counts, first_n=first_n, max_n=cap_n)
            if (wins_cand + wins_base + ties) < first_n or verdict == "need_more":
                verdict, reason = "incomplete", f"incomplete comparison: {wins_cand + wins_base + ties}/{first_n} valid vote(s)"
    completed = True if dry_run else (verdict not in ("incomplete", "need_more"))
    return _write_json(out_dir / "compare_summary.json", {
        "mode": "compare", "ok": completed, "completed": completed,
        "candidate_accepted": verdict == "keep_candidate",
        "verdict": verdict, "reason": reason,
        "candidate_sha": str(cand_m["manuscript_sha256"]),
        "baseline_sha": str(base_m["manuscript_sha256"]),
        "candidate_figures_sha": str(cand_m.get("figures_sha256") or ""),
        "baseline_figures_sha": str(base_m.get("figures_sha256") or ""),
        "isolated_cwd": True, "counts": counts, "trials": trials,
    })


def run_code_audit_impl(
    code_paths: list[Path], *, out_dir: Path, paper_target: Path | None = None, recheck_from: Path | None = None,
    venue: str = "ICML", model: str = "", effort: str = "high", timeout: int = 0,
    idle_timeout: Any = _UNSET_IDLE, runner: Any = None, dry_run: bool = False,
) -> dict[str, Any]:
    eff_idle = _core.UNSET_IDLE_TIMEOUT if idle_timeout is _UNSET_IDLE else idle_timeout
    out_dir.mkdir(parents=True, exist_ok=True)
    primary = _profile.role_model(model, skill="paper-write") if model else _profile.role_model("independent-reviewer", skill="paper-write")
    prior_open: list[dict[str, Any]] | None = None
    diff_excerpt, diff_warnings, base_rev, git_rev = "", [], "HEAD~1", ""

    def _err_res(
        err_msg: str, *, manifest: dict[str, Any] | None = None,
        extra: dict[str, Any] | None = None,
        carry_items: list[dict[str, Any]] | None = None, force_recheck: bool = False,
    ) -> dict[str, Any]:
        carry = list(carry_items if carry_items is not None else (prior_open or []))
        carry_ids = [str(it.get("id") or "").strip() for it in carry if isinstance(it, dict) and str(it.get("id") or "").strip()]
        is_rc, m = (force_recheck or prior_open is not None), (manifest or {})
        return _write_json(out_dir / "code_audit_summary.json", {
            "mode": "code-audit-recheck" if is_rc else "code-audit", "recheck": is_rc, "ok": False, "clean": False, "error": err_msg,
            "isolated_cwd": True, "model": primary, "git_rev": git_rev, "code_sha256": m.get("code_sha256", ""),
            "paper_sha256": m.get("paper_sha256", ""), "with_paper": m.get("with_paper", paper_target is not None),
            "file_count": m.get("file_count", 0), "missing_paths": m.get("missing_paths", []), "skipped_too_big": m.get("skipped_too_big", []),
            "diff_warnings": diff_warnings, "soundness_5": None, "summary": err_msg,
            "blocking_count": max(1, len(carry_ids)) if force_recheck else (len(carry_ids) or len(carry)),
            "resolved_ids": [], "still_open_ids": carry_ids or (["PRIOR_AUDIT_UNAVAILABLE"] if force_recheck else []),
            "missing_prior_ids": [], "issues": carry, "later": [], **(extra or {}),
        })

    if recheck_from is not None:
        def _broken(msg: str, items: list[dict[str, Any]] | None = None) -> dict[str, Any]:
            default_item = {"id": "PRIOR_AUDIT_UNAVAILABLE", "severity": "critical", "where": str(recheck_from), "summary": msg}
            return _err_res(
                msg, extra={"incomplete": True, "broken_audit_chain": True},
                carry_items=list(items or [default_item]), force_recheck=True,
            )
        prev_obj = _fs.read_json_safe(recheck_from) if recheck_from.is_file() else None
        if not isinstance(prev_obj, dict):
            return _broken(f"recheck file missing or invalid JSON: {recheck_from}")
        base_rev = str(prev_obj.get("git_rev") or "HEAD~1")
        prior_open = [it for it in (prev_obj.get("issues") or []) if isinstance(it, dict) and str(it.get("severity") or "").lower() in ("fatal", "critical", "major")]
        seen_pids: set[str] = set()
        for it in prior_open:
            pid = it.get("id").strip() if isinstance(it.get("id"), str) else ""
            if not pid or pid in seen_pids:
                return _broken(f"prior audit summary contains invalid/duplicate blocker ID: {pid!r}", prior_open)
            seen_pids.add(pid)
        for fld in ("still_open_ids", "missing_prior_ids"):
            raw_ids = prev_obj.get(fld)
            if raw_ids is None:
                continue
            if not isinstance(raw_ids, list):
                return _broken(f"prior audit summary has malformed `{fld}`", prior_open or None)
            fld_seen: set[str] = set()
            for pid in raw_ids:
                if not isinstance(pid, str) or not (spid := pid.strip()) or spid in fld_seen:
                    return _broken(f"prior audit summary has invalid/duplicate ID in `{fld}`", prior_open or None)
                fld_seen.add(spid)
                if spid not in seen_pids:
                    seen_pids.add(spid)
                    prior_open.append({"id": spid, "severity": "critical", "where": "", "summary": f"carried-forward unresolved prior blocker {spid}"})
        bad_prior = (
            prev_obj.get("dry_run") or prev_obj.get("broken_audit_chain")
            or "PRIOR_AUDIT_UNAVAILABLE" in seen_pids
            or (prev_obj.get("clean") is False and not prior_open)
            or (not prior_open and (
                not isinstance(prev_obj.get("issues"), list)
                or prev_obj.get("ok") is False or prev_obj.get("incomplete") or prev_obj.get("uncovered")
            ))
        )
        if bad_prior:
            return _broken("prior audit summary is dry-run, empty, inconsistent, or incomplete", prior_open or None)
        diffs = []
        for cp in code_paths:
            if cp.exists():
                try:
                    d = subprocess.check_output(
                        ["git", "-C", str(cp if cp.is_dir() else cp.parent), "diff", base_rev, "--", "."],
                        text=True, encoding="utf-8", errors="replace", stderr=subprocess.PIPE,
                    )
                    if d.strip():
                        diffs.append(d)
                except Exception as exc:
                    diff_warnings.append(f"git diff {base_rev} failed for {cp.name}: {exc}")
        diff_excerpt = _core.scrub_bundle_bytes("\n".join(diffs).encode("utf-8"))[0].decode("utf-8", errors="replace")[:8000]
    if code_paths and code_paths[0].exists():
        try:
            git_dir = str(code_paths[0] if code_paths[0].is_dir() else code_paths[0].parent)
            git_rev = subprocess.check_output(
                ["git", "-C", git_dir, "rev-parse", "HEAD"], text=True, stderr=subprocess.DEVNULL,
            ).strip()[:40]
        except Exception:
            git_rev = ""
    with _core.isolated_temp_dir("rds_iso_code_") as iso_dir:
        manifest = _core.prepare_code_bundle(code_paths, paper_target=paper_target, out_dir=iso_dir)
        if not dry_run and (manifest.get("missing_paths") or manifest["file_count"] == 0):
            miss_msg = f"missing code path(s): {', '.join(manifest['missing_paths'])}" if manifest.get("missing_paths") else "empty code bundle"
            return _err_res(miss_msg, manifest=manifest, extra={"incomplete": True})
        if not dry_run and (subprocess.run if runner is None else runner) is _core.real_subprocess_run() and _core.detect_provider_backend() == "openai-http":
            return _err_res("openai-http text-only backend cannot inspect local code/ bundle", manifest=manifest, extra={"uncovered": True})
        prompt = _core.build_code_audit_prompt(
            venue=venue, with_paper=(paper_target is not None),
            file_list=manifest["files"], skipped_too_big=manifest.get("skipped_too_big"),
            prior_open_issues=prior_open, diff_excerpt=diff_excerpt,
        )
        if dry_run:
            carry = list(prior_open or [])
            cids = [str(it.get("id") or "").strip() for it in carry if isinstance(it, dict) and str(it.get("id") or "").strip()]
            return _write_json(out_dir / "code_audit_summary.json", {
                "mode": "code-audit-recheck" if prior_open is not None else "code-audit",
                "recheck": prior_open is not None, "dry_run": True, "ok": False, "clean": False,
                "isolated_cwd": True, "git_rev": git_rev, "code_sha256": manifest["code_sha256"],
                "paper_sha256": manifest["paper_sha256"], "with_paper": manifest["with_paper"],
                "file_count": manifest["file_count"], "missing_paths": manifest.get("missing_paths", []),
                "skipped_too_big": manifest.get("skipped_too_big", []), "diff_warnings": diff_warnings,
                "prior_open_count": len(carry), "blocking_count": len(cids) or len(carry),
                "still_open_ids": cids, "issues": carry, "prompt_chars": len(prompt),
            })
        ok, raw, actual_mdl = _core.call_reviewer_text(
            prompt, cwd=iso_dir, model=primary, effort=effort,
            out_file=out_dir / "code_audit_raw.json", timeout=timeout,
            idle_timeout=eff_idle, runner=runner,
        )
    parsed = _core.extract_json_payload(raw) if ok else None
    schema_ok, issues, resolved_ids, still_open, missing_prior, schema_err = _core.validate_code_audit_payload(parsed, prior_open=prior_open)
    if not (ok and schema_ok):
        return _err_res(schema_err or raw[:300], manifest=manifest, extra={"model": actual_mdl, "requested_model": primary})
    blocking = [i for i in issues if i["severity"] in ("fatal", "critical", "major")]
    open_ids = {str(i.get("id") or "").strip() for i in blocking if i.get("id")} | set(still_open)
    return _write_json(out_dir / "code_audit_summary.json", {
        "mode": "code-audit-recheck" if prior_open is not None else "code-audit", "recheck": prior_open is not None,
        "ok": True, "clean": bool(not blocking and not still_open and not missing_prior), "diff_warnings": diff_warnings,
        "error": "", "isolated_cwd": True, "model": actual_mdl, "requested_model": primary, "git_rev": git_rev,
        "code_sha256": manifest["code_sha256"], "paper_sha256": manifest["paper_sha256"], "with_paper": manifest["with_paper"],
        "file_count": manifest["file_count"], "skipped_too_big": manifest.get("skipped_too_big", []),
        "soundness_5": (parsed or {}).get("soundness_5"), "summary": str((parsed or {}).get("summary") or ""),
        "blocking_count": max(len(open_ids), len(blocking)), "resolved_ids": resolved_ids, "still_open_ids": still_open,
        "missing_prior_ids": missing_prior, "issues": issues, "later": [x for x in ((parsed or {}).get("later") or []) if isinstance(x, dict)],
    })


def run_closeread_impl(
    target: Path, *, out_dir: Path, venue: str = "ICML", model: str = "", effort: str = "high",
    focus: str = "", pdf_path: Path | None = None, max_chunk_chars: int = 40_000,
    timeout: int = 0, idle_timeout: Any = _UNSET_IDLE, runner: Any = None, dry_run: bool = False,
    audit_summary: str | Path | None = None, single_file: bool = False, history_dir: Path | None = None,
) -> dict[str, Any]:
    eff_idle = _core.UNSET_IDLE_TIMEOUT if idle_timeout is _UNSET_IDLE else idle_timeout
    out_dir.mkdir(parents=True, exist_ok=True)
    if max_chunk_chars < 256:
        raise ValueError(f"max_chunk_chars must be >= 256 (got {max_chunk_chars})")
    target = _core.resolve_paper_root_target(target, single_file=single_file)
    aud_blk = _core.format_audit_summary(audit_summary)
    if model:
        primary = _profile.role_model(model, skill="paper-write")
    else:
        primary = (
            _profile.role_model("cross-family-reviewer", skill="paper-write")
            or _profile.role_model("independent-reviewer", skill="paper-write")
        )
    b_tok, b_sha = "", ""
    try:
        with _core.isolated_temp_dir("rds_iso_closeread_") as iso_dir:
            mb = _core.prepare_blank_bundle(target, out_dir=iso_dir, pdf_path=pdf_path, dpi=120, allow_blueprint=False, single_file=single_file)
            b_sha = _triage.resolve_budget_evidence_sha(target, str(mb["manuscript_sha256_full"]))
            if not dry_run:
                bgt = _triage.reserve_shared_review_budget(target, b_sha, mode="closeread", history_dir=history_dir)
                if not bgt["allowed"]:
                    return _write_json(out_dir / "closeread_summary.json", {
                        "mode": "closeread", "ok": False, "freeze_allowed": False,
                        "hard_stop": bgt["code"], "message": bgt.get("message", ""),
                        "manuscript_sha": str(mb["manuscript_sha256"]), "total_sections": 0,
                        "sections_audited": 0, "failed_sections": 0, "total_micro_defects": 0,
                        "defects": [],
                    })
                b_tok = str(bgt.get("token") or "")
            text = Path(mb["manuscript_file"]).read_text(encoding="utf-8", errors="replace")
            xsec = _core.build_cross_section_manifest(text, max_chars=min(4_000, max(0, max_chunk_chars // 4)))
            overhead = len(_core.build_closeread_prompt("", "", xsec, venue=venue, focus=focus, section_idx=99, total_sections=99, audit_summary=aud_blk))
            body_budget = max_chunk_chars - overhead
            if body_budget < 256:
                raise ValueError(f"max_chunk_chars={max_chunk_chars} too small for prompt overhead ({overhead} chars)")
            chunks = _core.split_tex_sections(text, max_chunk_chars=body_budget)
            prompts = [
                _core.build_closeread_prompt(
                    c["title"], c["text"], xsec, venue=venue, focus=focus,
                    section_idx=c["index"], total_sections=len(chunks), audit_summary=aud_blk,
                )
                for c in chunks
            ]
            base_meta: dict[str, Any] = {
                "mode": "closeread", "truncated": False, "isolated_cwd": True, "resolved_target": str(target),
                "audit_summary_embedded": bool(aud_blk), "audit_summary_chars": len(aud_blk),
                "manuscript_sha": str(mb["manuscript_sha256"]), "manuscript_chars": len(text),
                "covered_chars": sum(c["char_count"] for c in chunks), "sources": list(mb["source_files"]),
                "total_sections": len(chunks), "manifest_chars": len(xsec), "manifest": xsec,
            }
            if dry_run:
                sec_dry = [
                    {
                        "index": c["index"], "title": c["title"], "is_appendix": c["is_appendix"],
                        "char_count": c["char_count"], "prompt_chars": len(p),
                    }
                    for c, p in zip(chunks, prompts)
                ]
                return _write_json(out_dir / "closeread_summary.json", {
                    **base_meta, "dry_run": True, "ok": True, "freeze_allowed": None,
                    "sections_audited": 0, "failed_sections": 0, "total_micro_defects": 0,
                    "sections": sec_dry,
                })
            sec_reports, all_defects, by_class, sweeps, failed = [], [], {}, [], 0
            for c, prompt in zip(chunks, prompts):
                ok, parsed, raw, actual_mdl, diag = _core.call_reviewer_json(
                    prompt, cwd=iso_dir, model=primary, effort=effort,
                    out_file=out_dir / f"closeread_s{c['index']:02d}.json",
                    timeout=timeout, idle_timeout=eff_idle, runner=runner,
                )
                raw_defs = parsed.get("defects") if isinstance(parsed, dict) else None
                raw_v = parsed["verdict"].strip().upper() if (isinstance(parsed, dict) and isinstance(parsed.get("verdict"), str)) else ""
                bad_err, sec_defs = ("" if (not ok or raw_v in ("PASS", "FIX")) else f"invalid verdict {raw_v!r}"), []
                if ok and isinstance(raw_defs, list) and not bad_err:
                    for idx_d, d in enumerate(raw_defs, 1):
                        if not (isinstance(d, dict) and isinstance(d.get("issue"), str) and d["issue"].strip()):
                            bad_err = f"defect #{idx_d} missing issue"
                            break
                        if any(d.get(kf) is not None and not isinstance(d.get(kf), str) for kf in ("location", "search_quote", "fix", "sibling_sweep")):
                            bad_err = f"defect #{idx_d} non-string field"
                            break
                        if not (isinstance(d.get("severity"), str) and (sev := d["severity"].strip().lower()) in _triage.SEV_RANK):
                            bad_err = f"defect #{idx_d} invalid severity"
                            break
                        if not (isinstance(d.get("defect_class"), str) and (dcls := d["defect_class"].strip().lower()) in _core.CLOSEREAD_DEFECT_CLASSES):
                            bad_err = f"defect #{idx_d} invalid defect_class"
                            break
                        sec_defs.append({
                            "section": c["title"], "severity": sev, "defect_class": dcls,
                            "location": str(d.get("location") or c["title"]).strip(),
                            "search_quote": str(d.get("search_quote") or "").strip(),
                            "issue": d["issue"].strip(), "fix": str(d.get("fix") or "").strip(),
                            "sibling_sweep": str(d.get("sibling_sweep") or "").strip(),
                        })
                    if not bad_err and ((raw_v == "FIX" and not sec_defs) or (raw_v == "PASS" and sec_defs)):
                        bad_err = f"verdict={raw_v!r} inconsistent with {len(sec_defs)} defect(s)"
                if not ok or not isinstance(raw_defs, list) or bad_err:
                    failed += 1
                    sec_reports.append({
                        "index": c["index"], "title": c["title"], "is_appendix": c["is_appendix"],
                        "char_count": c["char_count"], "ok": False, "verdict": "ERROR",
                        "defect_count": 0, "diagnostic": bad_err or diag or "schema_validation_failed",
                        "error": raw[:240],
                    })
                    continue
                for item in sec_defs:
                    all_defects.append(item)
                    by_class[item["defect_class"]] = by_class.get(item["defect_class"], 0) + 1
                    if item["sibling_sweep"] and item["sibling_sweep"] not in sweeps:
                        sweeps.append(item["sibling_sweep"])
                sec_reports.append({
                    "index": c["index"], "title": c["title"], "is_appendix": c["is_appendix"],
                    "char_count": c["char_count"], "ok": True, "model_used": actual_mdl,
                    "verdict": raw_v or ("FIX" if sec_defs else "PASS"),
                    "summary": str(parsed.get("summary") or "").strip(), "defect_count": len(sec_defs),
                })
        all_ok = failed == 0 and len(chunks) > 0
        if b_tok and all_ok:
            _triage.commit_shared_review_budget(target, b_sha, b_tok, mode="closeread", history_dir=history_dir)
            b_tok = ""
        c14_md = sum(1 for d in all_defects if d["defect_class"] in _core.CLOSEREAD_BLOCK_CLASSES)
        has_blocking = any(d["severity"] in ("fatal", "critical", "major") for d in all_defects)
        agg_blk = (
            {
                "severity": "major", "kind": "presentation", "destination": "in_place",
                "threatens": "close-read credibility",
                "issue": f"{c14_md} combined cross-section close-read defects across classes 1-4",
                "fix": "Resolve all defects with repo-wide sibling sweeps before freeze.",
            }
            if c14_md >= 5 else None
        )
        return _write_json(out_dir / "closeread_summary.json", {
            **base_meta, "ok": all_ok,
            "freeze_allowed": bool(all_ok and not has_blocking and c14_md < 5),
            "sections_audited": len(chunks) - failed, "failed_sections": failed,
            "total_micro_defects": len(all_defects), "classes_1_4_defects": c14_md,
            "by_class": by_class, "sibling_sweeps": sweeps, "aggregated_blocker": agg_blk,
            "sections": sec_reports, "defects": all_defects,
        })
    finally:
        if b_tok:
            _triage.release_shared_review_budget(target, b_sha, b_tok, history_dir=history_dir)


# ---------------------------------------------------------------------------
# Stanford-style human-first peer review Markdown renderer (`rds_stanford_review.py`)
# ---------------------------------------------------------------------------

def _is_delete_proposal(item: dict[str, Any]) -> bool:
    return str(item.get("cheapest_fix") or "").strip().lower() == "delete" or bool(_DELETE_ACTION_RE.search(f"{item.get('fix') or ''} {item.get('issue') or ''}"))


def _is_scope_reframe(item: dict[str, Any]) -> bool:
    return str(item.get("cheapest_fix") or "").strip().lower() == "amputate-reframe" and not _is_delete_proposal(item)


def _atomic_spans(s: str) -> list[tuple[int, int, str]]:
    spans, i, n = [], 0, len(s)
    while i < n:
        if s[i] == "\\" and i + 1 < n:
            i += 2
            continue
        if s[i] == "`":
            j = i
            while j < n and s[j] == "`":
                j += 1
            delim = s[i:j]
            k = s.find(delim, j)
            end = k + len(delim) if k != -1 else n
            spans.append((i, end, delim))
            i = end
            continue
        if s[i] == "$":
            delim = "$$" if s.startswith("$$", i) else "$"
            j = i + len(delim)
            while j < n:
                if s[j] == "\\":
                    j += 2
                    continue
                if s.startswith(delim, j):
                    spans.append((i, j + len(delim), delim))
                    i = j + len(delim)
                    break
                j += 1
            else:
                spans.append((i, n, delim))
                break
            continue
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
    cut = max_cut if cut < max(1, limit // 3) else cut
    for a, b, delim in spans:
        if a < cut < b:
            if a > 0 and (pref := s[:a].rstrip(" ,;:-")):
                return pref + "..."
            return s[: max(1, limit - 3 - len(delim))].rstrip(" ,;:-") + "..." + delim
    return s[:cut].rstrip(" ,;:-") + "..."


_clean_md = _clean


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
    return "Clean Structural & Cold-Read Pass — Ready for Polish" if mode in ("outline", "reader") else "Strong / Minor Polish"


def _classify_roi(text: str, *, cheapest_fix: str = "") -> tuple[int, str]:
    cf = (cheapest_fix or "").strip().lower()
    if cf in ("reaggregate", "reword-definition", "check-table", "verify", "amputate-reframe"):
        return (0, "Tier 0 · 0-compute / Table Check")
    if cf == "narrow":
        return (1, "Tier 0b · Scope/Remark Calibration (keep out of Abstract; prefer 5-min proof/control elevation first)")
    if _TRAIN_RUN_RE.search(text):
        return (2, "Tier 2 · Training Run (check existing tables first)")
    if _ZERO_TRAIN_PROBE_RE.search(text):
        return (1, "Tier 1 · ~1-min Zero-Training Probe")
    return (2, "Tier 2 · Experiment / Control") if (cf == "experiment" or _EXPERIMENT_ACTION_RE.search(text)) else (0, "Tier 0 · 0-compute / Scope")


def _auto_behavior(payload: dict[str, Any], *, raw_text: str = "") -> dict[str, Any] | None:
    try:
        from rds.doc import audit_behavior as _ab
    except Exception:
        return None
    rt = str(payload.get("resolved_target") or "").strip()
    if rt and (p := Path(rt)).exists() and (p.is_dir() or p.suffix.lower() in (".tex", ".md", ".txt")):
        try:
            return _ab.check_manuscript_behavior(p, record=False)
        except Exception:
            pass
    if raw_text and len(raw_text) >= 120:
        try:
            exp = _ab.audit_prose_experience(raw_text)
            return {"errors": [], "warnings": list(exp.get("warnings") or []), "experience": exp}
        except Exception:
            pass
    return None


def _auto_abstract_gauge(payload: dict[str, Any], *, raw_text: str = "") -> dict[str, Any]:
    if isinstance(payload.get("abstract_gauge"), dict):
        return dict(payload["abstract_gauge"])
    rt = str(payload.get("resolved_target") or "").strip()
    if rt and (p := Path(rt)).exists():
        try:
            return tex_parse.measure_manuscript_abstract(p if p.is_dir() else p.parent)
        except Exception:
            pass
    if raw_text:
        try:
            from rds.doc import audit_theory as _at
            return _at.measure_abstract(raw_text)
        except Exception:
            pass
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


def _format_baseline_delta_line(payload: dict[str, Any]) -> str:
    sb = payload.get("scoreboard") if isinstance(payload.get("scoreboard"), dict) else {}
    subs = payload.get("subscores") if isinstance(payload.get("subscores"), dict) else {}
    sub_keys = (
        ("method", "Method"), ("novelty", "Novelty"), ("exposition", "Exposition"),
        ("evidence_validity", "Evidence"), ("question_tension", "Question"),
    )
    parts = [
        f"{lbl}={val:g}" for k, lbl in sub_keys
        if isinstance((val := subs.get(k, sb.get(k))), (int, float))
    ]
    delta_keys = (("delta_vs_prior_summary", "vs_prior"), ("delta_vs_best", "vs_best"))
    parts.extend(
        f"{lbl}={dv:+.2f}" for key, lbl in delta_keys
        if isinstance((dv := payload.get(key, sb.get(key))), (int, float))
    )
    return " | ".join(parts)


def _format_four_beat_line(four_beat: dict[str, Any], payload: dict[str, Any]) -> str:
    beats = (("importance_clear", "1. Importance"), ("prior_landscape_clear", "2. Prior Landscape"), ("pain_point_clear", "3. Pain Point"), ("solution_clear", "4. Resolution"))
    if four_beat:
        return " -> ".join(f"{lbl} [{'OK' if four_beat.get(k, True) else 'MISSING'}]" for k, lbl in beats)
    front_v = (payload.get("front") or {}).get("verdict") if isinstance(payload.get("front"), dict) else {}
    if isinstance(front_v, dict) and "can_follow_without_peeking" in front_v:
        f_status = "readable cold" if front_v.get("can_follow_without_peeking") else "cold-read gap detected"
        return f"1. Importance -> 2. Prior Landscape -> 3. Pain Point -> 4. Resolution (reader front check: {f_status})"
    return "1. Importance -> 2. Prior Landscape -> 3. Pain Point -> 4. Resolution (run `--mode outline` for cold-read check)"


def format_stanford_review(
    payload: dict[str, Any], *, behavior: dict[str, Any] | None = None,
    cadence: dict[str, Any] | None = None, out_dir: Path | None = None,
) -> str:
    reviews = [r for r in _core.as_list(payload.get("reviews")) if isinstance(r, dict) and r.get("ok")]
    triage = payload.get("triage") if isinstance(payload.get("triage"), dict) else {}
    adv = payload.get("advisor") if isinstance(payload.get("advisor"), dict) else {}
    prior_art = [p for p in _core.as_list(payload.get("prior_art")) if isinstance(p, dict)]
    fr = payload.get("front_read") if isinstance(payload.get("front_read"), dict) else {}
    four_beat = fr.get("four_beat_funnel") if isinstance(fr.get("four_beat_funnel"), dict) else {}
    summaries = [_clean(r.get("summary"), 520) for r in reviews if _clean(r.get("summary"))]
    core_bets = [c for r in reviews if (c := _clean(r.get("peak_contribution") or r.get("big_discovery_one_liner"), 400))]
    if not summaries and adv:
        if vr := _clean(adv.get("verdict_reason"), 520):
            summaries.append(vr)
        if not core_bets and isinstance(hrv := adv.get("human_reader_verdict"), dict) and (cf := _clean(hrv.get("coffee_test_one_liner"), 400)):
            core_bets.append(cf)
    strengths = list(dict.fromkeys(cs for r in reviews for s in _core.as_list(r.get("strengths")) if (cs := _clean(s, 380))))
    ev_gaps, exp_frictions, auto_fixes, human_decs = [], [], [], []
    if adv and not reviews:
        for amp in _core.as_list(adv.get("amputate_list")):
            if isinstance(amp, dict):
                loc, what, why = _clean(amp.get("where_it_lives") or "Advisor", 64), _clean(amp.get("what_to_cut"), 180), _clean(amp.get("why_patching_hurts_spine"), 200)
                exp_frictions.append({"location": loc, "issue": f"Amputate `{what}`: {why}", "destination": "amputate"})
                human_decs.append((-1, f"[Delete Decision: Keep / Relocate / Delete] [{loc}] {what} — {why}"))
        for tx in _core.as_list(adv.get("taxonomy_audit")):
            if isinstance(tx, dict) and (tx.get("status") in ("unsupported_claim", "decorative_bloat", "unknown") or tx.get("headline_attribution_ok") is False):
                leg, st_t = _clean(tx.get("leg"), 80), _clean(tx.get("status"), 32)
                exp_frictions.append({"location": f"Taxonomy/{leg}", "issue": f"Taxonomy leg `{leg}` flagged `{st_t}`", "destination": "in_place"})
                auto_fixes.append(f"[Taxonomy/{st_t}] Calibrate attribution for `{leg}`")
        for opt in _core.as_list(adv.get("reframe_options")):
            if isinstance(opt, dict):
                lbl = _clean(opt.get("label") or opt.get("kind") or "Reframe", 32)
                human_decs.append((0, f"[Advisor Reframe/{lbl}] {_clean(opt.get('proposed_title'), 100)}: {_clean(opt.get('one_line_spine'), 180)}"))
        for bet in _core.as_list(adv.get("high_leverage_bets")):
            if isinstance(bet, dict) and (act := _clean(bet.get("action"), 200)):
                rank, tier_lbl = _classify_roi(act, cheapest_fix="experiment")
                human_decs.append((rank, f"[Advisor Bet | {tier_lbl} | {_clean(bet.get('compute_cost') or '?', 32)}] {act}"))
    for b in _core.as_list(triage.get("evidence_blockers")):
        if isinstance(b, dict):
            ev_gaps.append(b)
            if body := _clean(b.get("fix") or b.get("issue"), 360):
                rank, lbl = _classify_roi(f"{b.get('fix') or ''} {b.get('cheapest_fix_why') or ''}", cheapest_fix=str(b.get("cheapest_fix") or ""))
                human_decs.append((rank, f"[{lbl}] [{_clean(b.get('location') or 'Evidence', 64)}] {body}"))
    for b in _core.as_list(triage.get("prose_blockers")):
        if isinstance(b, dict):
            exp_frictions.append(b)
            loc, body = _clean(b.get("location") or "Prose", 64), _clean(b.get("fix") or b.get("issue"), 340)
            if _is_delete_proposal(b):
                human_decs.append((-1, f"[Delete Decision: Keep / Relocate / Delete] [{loc}] {body}"))
            elif _is_scope_reframe(b):
                human_decs.append((0, f"[Scope Reframe Decision | Tier 0] [{loc}] {body}"))
            else:
                auto_fixes.append(f"[Route -> {_clean(b.get('destination') or 'in_place', 28)}] {loc}: {body}")
    for u in _core.as_list(fr.get("undefined_forward_refs")):
        if isinstance(u, dict) and (uq := _clean(u.get("quote"), 140)):
            why_s = _clean(u.get("why_confusing"), 180)
            exp_frictions.append({
                "location": _clean(u.get("location") or "Front", 48),
                "issue": f"Undefined forward ref `{uq}`: {why_s}", "destination": "introduction",
            })
            if u.get("requires_human_commitment"):
                human_decs.append((0, f"[Front-Door Scope] Confirm `{_clean(uq, 64)}`: {why_s}"))
            else:
                auto_fixes.append(f"[Front-Door] Define `{_clean(uq, 64)}` before first use")
    ca = payload.get("claim_audit") if isinstance(payload.get("claim_audit"), dict) else {}
    for uc in _core.as_list(ca.get("unsupported_claims"))[:4]:
        if isinstance(uc, dict):
            cid, prop = str(uc.get("claim_id") or "").strip(), _clean(uc.get("proposition"), 220)
            if prop or cid not in ("", "?"):
                ev_gaps.append({"location": _clean(uc.get("location") or "Claim", 48), "issue": f"Claim `{cid or '?'}` ({uc.get('verdict')}/{uc.get('grounding')}): {prop}"})
                human_decs.append((0, f"[{cid or 'Claim'}] Confirm scope or supply missing evidence for: {prop}"))
    for am in _core.as_list(triage.get("amplify_moves"))[:4]:
        if isinstance(am, dict) and (act_raw := str(am.get("action") or "").strip()):
            lev, act_clean = _clean(am.get("lever") or "framing", 20), _clean(act_raw, 340)
            if lev.lower() in ("experiment", "control", "ablation") or _EXPERIMENT_ACTION_RE.search(act_raw):
                rank, tier_lbl = _classify_roi(act_raw, cheapest_fix="experiment")
                human_decs.append((rank, f"[Elevate/{lev} | {tier_lbl}] {act_clean}"))
            else:
                auto_fixes.append(f"[Elevate/{lev}] {act_clean}")
    for rp in _core.as_list(payload.get("rewrite_plan")):
        if isinstance(rp, dict):
            sec_s = _clean(rp.get("section") or "Section", 48)
            act_s = _clean(rp.get("action") or "rewrite_paragraph", 28)
            gui_s = _clean(rp.get("guidance") or "", 260)
            if gui_s:
                if act_s == "verify_source":
                    human_decs.append((0, f"[Provenance/{sec_s}] {gui_s}"))
                else:
                    auto_fixes.append(f"[{act_s}] {sec_s}: {gui_s}")
    if isinstance(behavior, dict) and isinstance(behavior.get("experience"), dict):
        eff_exp = behavior["experience"]
    elif isinstance(payload.get("behavior_experience"), dict):
        eff_exp = payload["behavior_experience"]
    elif isinstance(payload.get("experience"), dict):
        eff_exp = payload["experience"]
    else:
        eff_exp = None
    for r in reviews:
        for idea in _core.as_list(r.get("method_upgrade_ideas")):
            if isinstance(idea, dict) and (sug := _clean(idea.get("suggestion"), 220)):
                cost_s = _clean(idea.get("cost") or "", 32)
                kind_s = str(idea.get("kind") or "").lower()
                is_gpu = ("gpu" in cost_s.lower()) or bool(_TRAIN_RUN_RE.search(sug))
                if not is_gpu and kind_s in ("elevate_theory", "simplify", "proof", ""):
                    auto_fixes.append(f"[Elevate Science/Proof First | {cost_s or '0-GPU'}] {sug}")
                else:
                    human_decs.append((2, f"[Method Upgrade | {cost_s or 'GPU'}] {sug}"))
    if isinstance(behavior, dict):
        auto_fixes.extend(f"[Behavior] {_clean(e, 180)}" for e in _core.as_list(behavior.get("errors"))[:3])
        del_src = _core.as_list((behavior.get("metrics") or {}).get("deleted_sentences")) or _core.as_list(behavior.get("deleted_sentences"))
        for ds in del_src[:3]:
            if ds_s := _clean(ds, 180):
                human_decs.append((-1, f"[Delete Decision: Keep / Relocate / Delete] {ds_s}"))
    if isinstance(eff_exp, dict):
        for pr in _core.as_list(eff_exp.get("prescriptions"))[:4]:
            if isinstance(pr, dict) and pr.get("fix"):
                lvl = _clean(pr.get("level") or "L3", 8)
                code_s = _clean(pr.get("code") or "EXP", 32)
                pid_s = _clean(pr.get("pid") or "-", 28)
                auto_fixes.append(f"[{lvl}/{code_s}] {pid_s}: {_clean(pr.get('fix'), 180)} (claim-locked)")
    if isinstance(cadence, dict):
        for rx in _core.as_list(cadence.get("rewrite_prescriptions"))[:4]:
            if rx_s := _clean(rx, 200):
                auto_fixes.append(f"[Cadence Prescription] {rx_s}")
    abs_g = _auto_abstract_gauge(payload)
    if abs_g.get("present") and abs_g.get("band") in ("warn", "overlong"):
        auto_fixes.insert(0, f"[Trim Abstract ({abs_g['words']}w/{abs_g['arxiv_chars']}c -> 140-190w)] Relocate secondary clauses to §1/Body")
    outlook = _overall_outlook(payload, ev_gaps=ev_gaps, exp_frictions=exp_frictions)
    score = payload.get("consensus_score_6")
    ch = fr.get("challenge") if isinstance(fr.get("challenge"), dict) else {}
    dropped_fps = _core.as_list(fr.get("dropped_false_positives"))
    chal_note = f" | 2-Pass Challenger dropped {int(ch.get('dropped_count') or len(dropped_fps))} false positive(s)" if ch.get("challenged") else ""
    mode_s = _clean(payload.get("mode") or "review", 24)
    arch_s = _clean(payload.get("archetype") or "auto", 24)
    score_s = f"{score}/6.0" if score is not None else "formative (no numeric score)"
    lines = [
        "# Peer Review Report (Human-First Stanford Format)", "",
        f"- **Overall Outlook**: {outlook}",
        f"- **Mode / Archetype / Score**: `{mode_s}` | `{arch_s}` | {score_s}{chal_note}",
    ]
    if base_line := _format_baseline_delta_line(payload):
        lines.append(f"- **Subscores & Baseline Delta**: {base_line}")
    if abs_g.get("present"):
        lines.append(f"- **Abstract Gauge**: {abs_g['gauge']}")
    lines.extend([
        "", "## 1. Paper Summary & Core Bet",
        summaries[0] if summaries else "No narrative summary recorded; inspect source review artifacts.",
        *([] if not core_bets else [f"- **Core Bet**: {core_bets[0]}"]),
        f"- **4-Beat Outsider Front-Door Check**: {_format_four_beat_line(four_beat, payload)}",
        *([] if not (peak_q := _clean(fr.get("open_question_peak"), 200)) else [f"- **Open Question Peak**: {peak_q}"]),
        "", "## 2. Significance, Novelty & Literature Context",
    ])
    if prior_art:
        lines.extend(f"- {_clean(pa.get('title'), 140)}: {_clean(pa.get('finding'), 220)}" for pa in prior_art[:4])
    elif int(payload.get("prior_art_count") or 0) > 0:
        lines.append(f"- {int(payload['prior_art_count'])} local prior-art dossier entries injected into review sandbox (inspect `prior_art_dossier.md`).")
    else:
        lines.append("- No local prior-art dossier entries matched; verify closest baseline contrast manually.")
    lines.extend(["", "## 3. Potential Reasons for Acceptance (Strengths)"])
    lines.extend([f"- {s}" for s in strengths[:5]] if strengths else ["- Structural check run."])
    lines.extend(["", "## 4. Potential Reasons for Rejection (Weaknesses)", "### 4a. Scientific & Evidence Gaps"])
    lines.extend([f"- **[{_clean(g.get('location') or 'Evidence', 64)}]** {_clean(g.get('issue'), 380)}" for g in ev_gaps[:6]] if ev_gaps else ["- None detected."])
    lines.append("### 4b. Paper-vs-Lab-Report & Readability Friction")
    if exp_frictions:
        for f in exp_frictions[:6]:
            dst_s = f" *(route -> {f['destination']})*" if f.get("destination") else ""
            lines.append(f"- **[{_clean(f.get('location') or 'Exposition', 64)}]** {_clean(f.get('issue'), 380)}{dst_s}")
    else:
        lines.append("- None detected.")
    if sc_line := _format_experience_scorecard(eff_exp):
        lines.append(f"- **Prose Style & Reader-Experience Scorecard (L5->L1)** *(advisory)*: {sc_line}")
    if isinstance(cadence, dict) and isinstance(cadence.get("document_ai_prob"), (int, float)):
        prob = float(cadence["document_ai_prob"])
        sw_n = len(_core.as_list(cadence.get("switch_points")))
        lines.append(f"- **Cadence Diagnostic** *(advisory doc_ai_prob={prob:.2f}, switch_points={sw_n})*")
        drivers = [
            f"{_clean(d.get('channel'), 40)}={float(d['attribution']):.2f}"
            for d in _core.as_list(cadence.get("top_channel_drivers"))[:4]
            if isinstance(d, dict) and d.get("channel") and isinstance(d.get("attribution"), (int, float))
        ]
        if drivers:
            lines.append(f"- **Cadence IG Channel Drivers**: {', '.join(drivers)}")
    ordered_hd = [txt for _, txt in sorted(human_decs, key=lambda x: x[0])]
    del_decs = [hd for hd in ordered_hd if hd.startswith("[Delete Decision")]
    sci_decs = [hd for hd in ordered_hd if not hd.startswith("[Delete Decision")]
    shown_hd = sci_decs[:2] + del_decs[:5]
    lines.extend(["", "## 5. Actionable Revision Roadmap (Zero-Cognitive-Load Split)"])
    try:
        from rds.solve import audit as _rra
        if mu_lines := _rra.render_method_upgrade_section(payload):
            lines.extend(mu_lines)
    except Exception:
        pass
    lines.append("### AI Auto-Fix Queue (Zero Human Effort Needed)")
    lines.extend([f"- {af}" for af in list(dict.fromkeys(auto_fixes))[:9]] if auto_fixes else ["- No automated prose edits required."])
    lines.append("### Human Decisions Needed (<= 2 High-Leverage Questions Only)")
    if shown_hd:
        if sci_decs:
            lines.append(
                "- *ROI Protocol*: Check existing tables first to refute redundant demands -> "
                "run ~1-min zero-training probes before committing GPU training; hold Abstract/Intro until approved."
            )
        lines.extend(f"- {hd}" for hd in shown_hd)
        if len(sci_decs) > 2:
            lines.append(f"- *(+{len(sci_decs) - 2} additional scientific item(s) logged in full JSON)*")
    else:
        lines.append("- None.")
    if out_dir is not None:
        lines.extend(["", f"*Full machine artifacts: `{out_dir}`*"])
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
