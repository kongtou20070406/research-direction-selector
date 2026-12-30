"""Auxiliary review modes (pitch, compare, code-audit, closeread) extracted from `review_panel.py`."""

from __future__ import annotations

import json
import random
import shutil
import subprocess
from pathlib import Path
from typing import Any

_UNSET_IDLE = object()


def run_pitch_impl(
    panel: Any,
    target: Path,
    *,
    out_dir: Path,
    venue: str,
    model: str,
    effort: str,
    timeout: int = 0,
    idle_timeout: Any = _UNSET_IDLE,
    image: Path | None = None,
    author_claim: str = "",
    archetype: str = "auto",
    runner=None,
    dry_run: bool = False,
) -> dict:
    eff_idle = panel.rds_profile.rds_exec.UNSET_IDLE_TIMEOUT if idle_timeout is _UNSET_IDLE else idle_timeout
    out_dir.mkdir(parents=True, exist_ok=True)
    with panel.rds_profile.isolated_temp_dir("rds_iso_pitch_") as iso_dir:
        manifest = panel.prepare_blank_bundle(target, out_dir=iso_dir, dpi=72, allow_blueprint=True)
        text = Path(manifest["manuscript_file"]).read_text(encoding="utf-8", errors="replace")
        sha = str(manifest["manuscript_sha256"])
        rw_sha = str(manifest["rw_sha256"])
        srcs = list(manifest["source_files"])
        image_name = ""
        if image is not None and image.is_file():
            shutil.copy2(image, iso_dir / image.name)
            image_name = image.name
        excerpt = panel.extract_pitch_excerpt(text)
        eff_arch = panel._resolve_archetype(excerpt, archetype)
        prompt = panel.build_pitch_prompt(excerpt, venue=venue, image_name=image_name, archetype=eff_arch)
        if dry_run:
            return panel._write_json(
                out_dir / "pitch_summary.json",
                {
                    "mode": "pitch", "dry_run": True, "archetype": eff_arch, "manuscript_sha": sha,
                    "rw_sha256": rw_sha, "isolated_cwd": True, "image": image_name or None,
                    "author_claim": author_claim or None, "sources": srcs, "prompt_chars": len(prompt),
                },
            )
        ok, raw = panel._call_reviewer(
            prompt, cwd=iso_dir, model=model, effort=effort,
            out_file=out_dir / "pitch_raw.json", timeout=timeout, idle_timeout=eff_idle, runner=runner,
        )
    parsed = panel.extract_json_payload(raw) if ok else None
    if ok:
        schema_ok, pitch, schema_err = panel._rrl.validate_pitch_payload(parsed)
    else:
        err_txt = (raw or "pitch reviewer call failed")[:300]
        schema_ok, schema_err = False, err_txt
        pitch = {
            "open_problem": "", "why_prior_fail": "unclear", "one_change": "",
            "lab_bookkeeping": [err_txt], "ready_to_draft": False,
        }
    overlap = panel._claim_overlap_ratio(author_claim, str(pitch.get("one_change") or pitch.get("open_problem") or ""))
    res: dict[str, Any] = {
        "mode": "pitch", "ok": bool(ok and schema_ok), "schema_error": schema_err, "archetype": eff_arch,
        "manuscript_sha": sha, "rw_sha256": rw_sha, "isolated_cwd": True, "model": model,
        "image": image_name or None, "author_claim": author_claim or None, "claim_overlap": overlap,
        "claim_alignment_warning": (overlap is not None and overlap < 0.25), "sources": srcs, "pitch": pitch,
    }
    if not schema_ok and raw:
        res["raw_excerpt"] = raw[:500]
    pdir = target.expanduser().resolve()
    pdir = pdir.parent if pdir.is_file() else pdir
    if res["ok"] and not dry_run and ((pdir / "blueprint.md").is_file() or (pdir / ".rds").is_dir()):
        (pdir / ".rds").mkdir(parents=True, exist_ok=True)
        bp_mt = (pdir / "blueprint.md").stat().st_mtime_ns if (pdir / "blueprint.md").is_file() else 0
        panel._write_json(
            pdir / ".rds" / "pitch_receipt.json",
            {
                "kind": "advisory_review_receipt",
                "grants_write_authority": False,
                "manuscript_sha": sha,
                "blueprint_mtime_ns": bp_mt,
                "ready_to_draft": bool(pitch.get("ready_to_draft")),
                "venue": venue,
            },
        )
    return panel._write_json(out_dir / "pitch_summary.json", res)


def run_compare_impl(
    panel: Any,
    candidate: Path,
    baseline: Path,
    *,
    out_dir: Path,
    venue: str = "ICML",
    model: str = "",
    effort: str = "high",
    rounds: int = 3,
    max_rounds: int = 5,
    adaptive: bool = True,
    seed: int = 42,
    focus: str = "",
    timeout: int = 0,
    idle_timeout: Any = _UNSET_IDLE,
    runner=None,
    dry_run: bool = False,
    single_file: bool = False,
) -> dict:
    eff_idle = panel.rds_profile.rds_exec.UNSET_IDLE_TIMEOUT if idle_timeout is _UNSET_IDLE else idle_timeout
    out_dir.mkdir(parents=True, exist_ok=True)
    cand_res = panel.resolve_paper_root_target(candidate.expanduser().resolve(strict=True), single_file=single_file)
    base_res = panel.resolve_paper_root_target(baseline.expanduser().resolve(strict=True), single_file=single_file)
    eff_c = (panel._pick_dir_main_tex(cand_res) or cand_res) if cand_res.is_dir() else cand_res
    eff_b = (panel._pick_dir_main_tex(base_res) or base_res) if base_res.is_dir() else base_res
    if panel._same_file(eff_c, eff_b):
        msg = (
            f"compare target collision: inputs {candidate} and {baseline} both resolved to {eff_c}; "
            "pass distinct targets or --single-file"
        )
        return panel._write_json(
            out_dir / "compare_summary.json",
            {
                "mode": "compare", "ok": False, "completed": False, "candidate_accepted": False,
                "verdict": "incomplete", "error": msg, "reason": msg,
                "resolved_candidate": str(eff_c), "resolved_baseline": str(eff_b),
                "isolated_cwd": True, "counts": {}, "trials": [],
            },
        )

    rng = random.Random(seed)
    first_n = max(1, rounds)
    cap_n = max(first_n, max_rounds) if adaptive else first_n
    trials: list[dict[str, Any]] = []
    wins_cand = wins_base = ties = regressions = dilutions = simpler_cand = salience_cand = 0

    with panel.rds_profile.isolated_temp_dir("rds_iso_cmp_") as iso_dir:
        cand_m = panel.prepare_blank_bundle(cand_res, out_dir=iso_dir / "_cand", dpi=120, single_file=single_file)
        base_m = panel.prepare_blank_bundle(base_res, out_dir=iso_dir / "_base", dpi=120, single_file=single_file)
        cand_txt = Path(cand_m["manuscript_file"]).read_text(encoding="utf-8", errors="replace")[:120_000]
        base_txt = Path(base_m["manuscript_file"]).read_text(encoding="utf-8", errors="replace")[:120_000]
        cand_sha, base_sha = str(cand_m["manuscript_sha256"]), str(base_m["manuscript_sha256"])
        cand_fsha, base_fsha = str(cand_m.get("figures_sha256") or ""), str(base_m.get("figures_sha256") or "")

        def _stage_pages(round_dir: Path, src_pages: Path, side: str) -> list[str]:
            dst = round_dir / side
            dst.mkdir(parents=True, exist_ok=True)
            staged: list[str] = []
            for pf in sorted(src_pages.glob("page-*.png")):
                shutil.copy2(pf, dst / pf.name)
                staged.append(f"{side}/{pf.name}")
            return staged

        def _run_one(idx: int) -> None:
            nonlocal wins_cand, wins_base, ties, regressions, dilutions, simpler_cand, salience_cand
            swapped = bool(rng.getrandbits(1))
            a_txt, b_txt = (cand_txt, base_txt) if not swapped else (base_txt, cand_txt)
            rdir = iso_dir / f"r{idx}"
            rdir.mkdir(parents=True, exist_ok=True)
            pa = _stage_pages(rdir, Path(cand_m["pages_dir"] if not swapped else base_m["pages_dir"]), "A")
            pb = _stage_pages(rdir, Path(base_m["pages_dir"] if not swapped else cand_m["pages_dir"]), "B")
            prompt = panel.build_compare_prompt(a_txt, b_txt, venue=venue, focus=focus, pages_a=pa, pages_b=pb)
            if dry_run:
                trials.append({"round": idx, "swapped": swapped, "dry_run": True, "pages_a": len(pa), "pages_b": len(pb)})
                return
            ok, raw = panel._call_reviewer(
                prompt, cwd=rdir, model=model, effort=effort,
                out_file=out_dir / f"cmp_{idx}.json", timeout=timeout, idle_timeout=eff_idle, runner=runner,
            )
            parsed = panel.extract_json_payload(raw) if ok else None
            if not parsed:
                trials.append({"round": idx, "swapped": swapped, "ok": False, "error": raw[:200]})
                return

            def _unmap(lbl: Any, default: str = "tie") -> str:
                u = str(lbl or default).strip().upper()
                if u == "A":
                    return "candidate" if not swapped else "baseline"
                if u == "B":
                    return "baseline" if not swapped else "candidate"
                return default

            raw_w = str(parsed.get("winner") or "").strip().upper()
            raw_reg = str(parsed.get("soundness_regression_in", "none") or "none").strip().upper()
            raw_dil = str(parsed.get("contribution_dilution_in", "none") or "none").strip().upper()
            if raw_w not in ("A", "B", "TIE"):
                trials.append({"round": idx, "swapped": swapped, "ok": False, "error": f"invalid winner label: {parsed.get('winner')!r}"})
                return
            if raw_reg not in ("A", "B", "NONE", "BOTH") or raw_dil not in ("A", "B", "NONE", "BOTH"):
                trials.append({"round": idx, "swapped": swapped, "ok": False, "error": f"invalid regression/dilution label: {raw_reg!r}/{raw_dil!r}"})
                return

            w = _unmap(raw_w, "tie")
            simp_raw = str(parsed.get("simpler", "same"))
            simp = _unmap(simp_raw, "same") if simp_raw.lower() != "same" else "same"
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
            trials.append(
                {
                    "round": idx, "ok": True, "swapped": swapped, "winner": w,
                    "soundness_regression": reg, "contribution_dilution": dil, "simpler": simp,
                    "contribution_salience_winner": sal, "reasons": panel._as_str_list(parsed.get("reasons")),
                }
            )

        def _counts() -> dict[str, int]:
            return {
                "candidate": wins_cand, "baseline": wins_base, "tie": ties,
                "candidate_soundness_regressions": regressions,
                "candidate_contribution_dilutions": dilutions,
                "candidate_simpler": simpler_cand, "candidate_salience_wins": salience_cand,
            }

        for idx in range(1, first_n + 1):
            _run_one(idx)
        counts = _counts()
        if dry_run:
            verdict, reason = "dry_run", "dry run"
        else:
            verdict, reason = panel.pairwise_verdict(counts, first_n=first_n, max_n=cap_n)
            if verdict == "need_more" and adaptive and cap_n > first_n:
                for idx in range(first_n + 1, cap_n + 1):
                    _run_one(idx)
                counts = _counts()
                verdict, reason = panel.pairwise_verdict(counts, first_n=first_n, max_n=cap_n)
        valid_votes = wins_cand + wins_base + ties
        if not dry_run and (valid_votes < first_n or verdict == "need_more"):
            verdict = "incomplete"
            reason = f"incomplete comparison: only {valid_votes}/{first_n} valid vote(s) collected"

    completed = True if dry_run else (verdict not in ("incomplete", "need_more"))
    return panel._write_json(
        out_dir / "compare_summary.json",
        {
            "mode": "compare", "ok": completed, "completed": completed,
            "candidate_accepted": verdict == "keep_candidate", "verdict": verdict, "reason": reason,
            "candidate_sha": cand_sha, "baseline_sha": base_sha,
            "candidate_figures_sha": cand_fsha, "baseline_figures_sha": base_fsha,
            "isolated_cwd": True, "counts": counts, "trials": trials,
        },
    )


def run_code_audit_impl(
    panel: Any,
    code_paths: list[Path],
    *,
    out_dir: Path,
    paper_target: Path | None = None,
    recheck_from: Path | None = None,
    venue: str = "ICML",
    model: str = "",
    effort: str = "high",
    timeout: int = 0,
    idle_timeout: Any = _UNSET_IDLE,
    runner=None,
    dry_run: bool = False,
) -> dict:
    """Isolated blind audit (or incremental --recheck) of experiment code + results."""
    eff_idle = panel.rds_profile.rds_exec.UNSET_IDLE_TIMEOUT if idle_timeout is _UNSET_IDLE else idle_timeout
    out_dir.mkdir(parents=True, exist_ok=True)
    primary = (
        panel.rds_profile.role_model(model, skill="paper-write")
        if model
        else panel.rds_profile.role_model("independent-reviewer", skill="paper-write")
    )
    prior_open: list[dict] | None = None
    diff_excerpt = ""
    diff_warnings: list[str] = []
    base_rev = "HEAD~1"
    git_rev = ""

    def _err_res(
        err_msg: str, *, manifest: dict | None = None, extra: dict | None = None,
        carry_items: list[dict] | None = None, force_recheck: bool = False,
    ) -> dict:
        carry = list(carry_items if carry_items is not None else (prior_open or []))
        carry_ids = [
            str(it.get("id") or "").strip()
            for it in carry
            if isinstance(it, dict) and str(it.get("id") or "").strip()
        ]
        is_rc = force_recheck or (prior_open is not None)
        m = manifest or {}
        blk_count = max(1, len(carry_ids)) if force_recheck else (len(carry_ids) or len(carry))
        return panel._write_json(
            out_dir / "code_audit_summary.json",
            {
                "mode": "code-audit-recheck" if is_rc else "code-audit", "recheck": is_rc,
                "ok": False, "clean": False, "error": err_msg, "isolated_cwd": True,
                "model": primary, "git_rev": git_rev, "code_sha256": m.get("code_sha256", ""),
                "paper_sha256": m.get("paper_sha256", ""), "with_paper": m.get("with_paper", paper_target is not None),
                "file_count": m.get("file_count", 0), "missing_paths": m.get("missing_paths", []),
                "skipped_too_big": m.get("skipped_too_big", []), "diff_warnings": diff_warnings,
                "soundness_5": None, "summary": err_msg, "blocking_count": blk_count,
                "resolved_ids": [], "still_open_ids": carry_ids or (["PRIOR_AUDIT_UNAVAILABLE"] if force_recheck else []),
                "missing_prior_ids": [], "issues": carry, "later": [], **(extra or {}),
            },
        )

    if recheck_from is not None:
        def _broken_chain_res(err_msg: str, carry_items: list[dict] | None = None) -> dict:
            carry = list(
                carry_items
                or [{"id": "PRIOR_AUDIT_UNAVAILABLE", "severity": "critical", "where": str(recheck_from), "summary": err_msg}]
            )
            return _err_res(err_msg, extra={"incomplete": True, "broken_audit_chain": True}, carry_items=carry, force_recheck=True)

        if not recheck_from.is_file():
            return _broken_chain_res(f"recheck file not found: {recheck_from}")
        try:
            prev_obj = json.loads(recheck_from.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            return _broken_chain_res(f"recheck file unreadable: {exc}")
        if not isinstance(prev_obj, dict):
            return _broken_chain_res("recheck file must be a JSON object")

        base_rev = str(prev_obj.get("git_rev") or "HEAD~1")
        prior_open = [
            it
            for it in (prev_obj.get("issues") or [])
            if isinstance(it, dict) and str(it.get("severity") or "").lower() in ("fatal", "critical", "major")
        ]
        seen_pids: set[str] = set()
        for it in prior_open:
            pid = it.get("id").strip() if isinstance(it.get("id"), str) else ""
            if not pid:
                return _broken_chain_res("prior audit summary contains a blocker with blank/missing ID; re-run full code audit", prior_open)
            if pid in seen_pids:
                return _broken_chain_res(f"prior audit summary contains duplicate blocker ID {pid!r}; re-run full code audit", prior_open)
            seen_pids.add(pid)
        for fld in ("still_open_ids", "missing_prior_ids"):
            raw_ids = prev_obj.get(fld)
            if raw_ids is None:
                continue
            if not isinstance(raw_ids, list):
                return _broken_chain_res(f"prior audit summary has malformed `{fld}`; re-run full code audit", prior_open or None)
            fld_seen: set[str] = set()
            for pid in raw_ids:
                if not isinstance(pid, str) or not pid.strip():
                    return _broken_chain_res(f"prior audit summary has blank/non-string ID in `{fld}`; re-run full code audit", prior_open or None)
                spid = pid.strip()
                if spid in fld_seen:
                    return _broken_chain_res(f"prior audit summary has duplicate ID {spid!r} in `{fld}`; re-run full code audit", prior_open or None)
                fld_seen.add(spid)
                if spid not in seen_pids:
                    seen_pids.add(spid)
                    prior_open.append({"id": spid, "severity": "critical", "where": "", "summary": f"carried-forward unresolved prior blocker {spid}"})

        prev_bc = prev_obj.get("blocking_count")
        inconsistent_bc = (
            "blocking_count" in prev_obj and (not panel._rtl._is_nonneg_int(prev_bc) or int(prev_bc) > len(seen_pids))
        ) or (prev_obj.get("clean") is False and not prior_open)
        untrusted_empty = (not prior_open) and (
            not isinstance(prev_obj.get("issues"), list)
            or prev_obj.get("ok") is False
            or prev_obj.get("incomplete")
            or prev_obj.get("uncovered")
            or ("ok" not in prev_obj and "clean" not in prev_obj)
        )
        if (
            prev_obj.get("dry_run")
            or prev_obj.get("broken_audit_chain")
            or "PRIOR_AUDIT_UNAVAILABLE" in seen_pids
            or inconsistent_bc
            or untrusted_empty
        ):
            return _broken_chain_res(
                "prior audit summary is dry-run, empty, inconsistent, or incomplete; "
                "re-run full code audit or pass last valid summary",
                prior_open or None,
            )

        diffs: list[str] = []
        for cp in code_paths:
            if not cp.exists():
                continue
            try:
                cwd_git = str(cp if cp.is_dir() else cp.parent)
                d = subprocess.check_output(
                    ["git", "-C", cwd_git, "diff", base_rev, "--", "."],
                    text=True, encoding="utf-8", errors="replace", stderr=subprocess.PIPE,
                )
                if d.strip():
                    diffs.append(d)
            except Exception as exc:
                diff_warnings.append(f"git diff {base_rev} failed for {cp.name}: {exc}")
        diff_excerpt = panel._rrl.scrub_bundle_bytes("\n".join(diffs).encode("utf-8"))[0].decode("utf-8", errors="replace")[:8000]

    if code_paths and code_paths[0].exists():
        try:
            cwd_git = str(code_paths[0] if code_paths[0].is_dir() else code_paths[0].parent)
            git_rev = subprocess.check_output(
                ["git", "-C", cwd_git, "rev-parse", "HEAD"], text=True, stderr=subprocess.DEVNULL
            ).strip()[:40]
        except Exception:
            git_rev = ""

    with panel.rds_profile.isolated_temp_dir("rds_iso_code_") as iso_dir:
        manifest = panel.prepare_code_bundle(code_paths, paper_target=paper_target, out_dir=iso_dir)
        if not dry_run and (manifest.get("missing_paths") or manifest["file_count"] == 0):
            err_msg = (
                f"missing code path(s): {', '.join(manifest['missing_paths'])}"
                if manifest.get("missing_paths")
                else "empty code bundle (0 auditable files found)"
            )
            return _err_res(err_msg, manifest=manifest, extra={"incomplete": True})
        eff_runner = subprocess.run if runner is None else runner
        if not dry_run and eff_runner is panel.rds_profile._REAL_SUBPROCESS_RUN and panel.rds_profile.detect_provider_backend() == "openai-http":
            return _err_res(
                "openai-http text-only backend cannot inspect local code/ bundle; use a filesystem-capable CLI reviewer",
                manifest=manifest, extra={"uncovered": True},
            )
        prompt = panel.build_code_audit_prompt(
            venue=venue, with_paper=(paper_target is not None), file_list=manifest["files"],
            skipped_too_big=manifest.get("skipped_too_big"), prior_open_issues=prior_open, diff_excerpt=diff_excerpt,
        )
        if dry_run:
            carry = list(prior_open or [])
            cids = [str(it.get("id") or "").strip() for it in carry if isinstance(it, dict) and str(it.get("id") or "").strip()]
            return panel._write_json(
                out_dir / "code_audit_summary.json",
                {
                    "mode": "code-audit-recheck" if prior_open is not None else "code-audit",
                    "recheck": prior_open is not None, "dry_run": True, "ok": False, "clean": False,
                    "isolated_cwd": True, "git_rev": git_rev, "code_sha256": manifest["code_sha256"],
                    "paper_sha256": manifest["paper_sha256"], "with_paper": manifest["with_paper"],
                    "file_count": manifest["file_count"], "missing_paths": manifest.get("missing_paths", []),
                    "skipped_too_big": manifest.get("skipped_too_big", []), "diff_warnings": diff_warnings,
                    "prior_open_count": len(carry), "blocking_count": len(cids) or len(carry),
                    "still_open_ids": cids, "issues": carry, "prompt_chars": len(prompt),
                },
            )
        ok, raw, actual_mdl = panel._call_reviewer_ex(
            prompt, cwd=iso_dir, model=primary, effort=effort,
            out_file=out_dir / "code_audit_raw.json", timeout=timeout, idle_timeout=eff_idle, runner=runner,
        )

    parsed = panel.extract_json_payload(raw) if ok else None
    schema_ok, issues, resolved_ids, still_open, missing_prior, schema_err = panel._rtl.validate_code_audit_payload(
        parsed, prior_open=prior_open
    )
    if not (ok and schema_ok):
        return _err_res(schema_err or raw[:300], manifest=manifest, extra={"model": actual_mdl, "requested_model": primary})
    blocking = [i for i in issues if i["severity"] in ("fatal", "critical", "major")]
    later = [x for x in ((parsed or {}).get("later") or []) if isinstance(x, dict)]
    open_ids = {str(i.get("id") or "").strip() for i in blocking if i.get("id")} | set(still_open)
    return panel._write_json(
        out_dir / "code_audit_summary.json",
        {
            "mode": "code-audit-recheck" if prior_open is not None else "code-audit",
            "recheck": prior_open is not None, "ok": True,
            "clean": bool(not blocking and not still_open and not missing_prior),
            "diff_warnings": diff_warnings, "error": "", "isolated_cwd": True,
            "model": actual_mdl, "requested_model": primary, "git_rev": git_rev,
            "code_sha256": manifest["code_sha256"], "paper_sha256": manifest["paper_sha256"],
            "with_paper": manifest["with_paper"], "file_count": manifest["file_count"],
            "skipped_too_big": manifest.get("skipped_too_big", []),
            "soundness_5": (parsed or {}).get("soundness_5"), "summary": str((parsed or {}).get("summary") or ""),
            "blocking_count": max(len(open_ids), len(blocking)),
            "resolved_ids": resolved_ids, "still_open_ids": still_open,
            "missing_prior_ids": missing_prior, "issues": issues, "later": later,
        },
    )


def run_closeread_impl(
    panel: Any,
    target: Path,
    *,
    out_dir: Path,
    venue: str = "ICML",
    model: str = "",
    effort: str = "high",
    focus: str = "",
    pdf_path: Path | None = None,
    max_chunk_chars: int = 40_000,
    timeout: int = 0,
    idle_timeout: Any = _UNSET_IDLE,
    runner=None,
    dry_run: bool = False,
    audit_summary: str | Path | None = None,
    single_file: bool = False,
) -> dict[str, Any]:
    """Run automated section-by-section hostile close-read with 0 truncation, cross-section manifest & no 5-item cap."""
    eff_idle = panel.rds_profile.rds_exec.UNSET_IDLE_TIMEOUT if idle_timeout is _UNSET_IDLE else idle_timeout
    out_dir.mkdir(parents=True, exist_ok=True)
    if max_chunk_chars < 256:
        raise ValueError(f"max_chunk_chars must be >= 256 (got {max_chunk_chars})")
    target = panel.resolve_paper_root_target(target, single_file=single_file)
    aud_blk = panel._format_audit_summary(audit_summary)
    _cf = panel.rds_profile.role_model("cross-family-reviewer", skill="paper-write")
    _ir = panel.rds_profile.role_model("independent-reviewer", skill="paper-write")
    primary = panel.rds_profile.role_model(model, skill="paper-write") if model else (_cf or _ir)

    with panel.rds_profile.isolated_temp_dir("rds_iso_closeread_") as iso_dir:
        mb = panel.prepare_blank_bundle(
            target, out_dir=iso_dir, pdf_path=pdf_path, dpi=120, allow_blueprint=False, single_file=single_file
        )
        text = Path(mb["manuscript_file"]).read_text(encoding="utf-8", errors="replace")
        xsec_manifest = panel.build_cross_section_manifest(text, max_chars=min(4_000, max(0, max_chunk_chars // 4)))
        overhead = len(
            panel.build_closeread_prompt(
                "", "", xsec_manifest, venue=venue, focus=focus,
                section_idx=99, total_sections=99, audit_summary=aud_blk,
            )
        )
        body_budget = max_chunk_chars - overhead
        if body_budget < 256:
            raise ValueError(
                f"max_chunk_chars={max_chunk_chars} too small for close-read prompt overhead "
                f"({overhead} chars; need >= {overhead + 256})"
            )
        chunks = panel.split_tex_sections(text, max_chunk_chars=body_budget)
        prompts = [
            panel.build_closeread_prompt(
                c["title"], c["text"], xsec_manifest, venue=venue, focus=focus,
                section_idx=c["index"], total_sections=len(chunks), audit_summary=aud_blk,
            )
            for c in chunks
        ]
        base_meta: dict[str, Any] = {
            "mode": "closeread", "truncated": False, "isolated_cwd": True, "resolved_target": str(target),
            "audit_summary_embedded": bool(aud_blk), "audit_summary_chars": len(aud_blk),
            "manuscript_sha": str(mb["manuscript_sha256"]), "manuscript_chars": len(text),
            "covered_chars": sum(c["char_count"] for c in chunks), "sources": list(mb["source_files"]),
            "total_sections": len(chunks), "manifest_chars": len(xsec_manifest), "manifest": xsec_manifest,
        }
        if aud_blk:
            base_meta["audit_summary"] = aud_blk
        if dry_run:
            secs_dry = [
                {
                    "index": c["index"], "title": c["title"], "is_appendix": c["is_appendix"],
                    "char_count": c["char_count"], "prompt_chars": len(p),
                }
                for c, p in zip(chunks, prompts)
            ]
            return panel._write_json(
                out_dir / "closeread_summary.json",
                {
                    **base_meta, "dry_run": True, "ok": True, "freeze_allowed": None,
                    "sections_audited": 0, "total_micro_defects": 0, "sections": secs_dry,
                },
            )

        sec_reports: list[dict[str, Any]] = []
        all_defects: list[dict[str, Any]] = []
        by_class: dict[str, int] = {}
        sweeps: list[str] = []
        failed = 0
        for c, prompt in zip(chunks, prompts):
            ok, parsed, raw, actual_mdl, diag = panel._call_reviewer_json(
                prompt, cwd=iso_dir, model=primary, effort=effort,
                out_file=out_dir / f"closeread_s{c['index']:02d}.json",
                timeout=timeout, idle_timeout=eff_idle, runner=runner,
            )
            raw_defs = parsed.get("defects") if isinstance(parsed, dict) else None
            v_obj = parsed.get("verdict") if isinstance(parsed, dict) else None
            raw_v = v_obj.strip().upper() if isinstance(v_obj, str) else ""
            sec_defs: list[dict[str, Any]] = []
            bad_err = "" if (not ok or raw_v in ("PASS", "FIX")) else f"schema_validation_failed: missing or invalid verdict {v_obj!r}"
            if ok and isinstance(raw_defs, list) and not bad_err:
                for idx_d, d in enumerate(raw_defs, 1):
                    if not (isinstance(d, dict) and isinstance(d.get("issue"), str) and d["issue"].strip()):
                        bad_err = f"schema_validation_failed: defect #{idx_d} missing non-empty `issue`"
                        break
                    rs = d.get("severity")
                    if not (isinstance(rs, str) and (sev := rs.strip().lower()) in panel._rtl.SEV_RANK):
                        bad_err = f"schema_validation_failed: defect #{idx_d} invalid `severity` {rs!r}"
                        break
                    rc = d.get("defect_class")
                    if not (isinstance(rc, str) and (dcls := rc.strip().lower()) in panel._rrl.CLOSEREAD_DEFECT_CLASSES):
                        bad_err = f"schema_validation_failed: defect #{idx_d} invalid `defect_class` {rc!r}"
                        break
                    if any(d.get(k) is not None and not isinstance(d.get(k), str) for k in ("location", "search_quote", "fix", "sibling_sweep")):
                        bad_err = f"schema_validation_failed: defect #{idx_d} has non-string text field"
                        break
                    sec_defs.append(
                        {
                            "section": c["title"], "severity": sev, "defect_class": dcls,
                            "location": (d.get("location") or c["title"]).strip(),
                            "search_quote": (d.get("search_quote") or "").strip(),
                            "issue": d["issue"].strip(), "fix": (d.get("fix") or "").strip(),
                            "sibling_sweep": (d.get("sibling_sweep") or "").strip(),
                        }
                    )
                if not bad_err and ((raw_v == "FIX" and not sec_defs) or (raw_v == "PASS" and sec_defs)):
                    bad_err = f"schema_validation_failed: verdict={raw_v!r} inconsistent with {len(sec_defs)} defect(s)"
            if not ok or not isinstance(raw_defs, list) or bad_err:
                failed += 1
                keys_s = sorted(parsed.keys())[:8] if isinstance(parsed, dict) else "none"
                err_s = bad_err or diag or f"schema_validation_failed: missing `defects` list (keys={keys_s})"
                sec_reports.append(
                    {
                        "index": c["index"], "title": c["title"], "is_appendix": c["is_appendix"],
                        "char_count": c["char_count"], "ok": False, "verdict": "ERROR",
                        "defect_count": 0, "diagnostic": err_s, "error": raw[:240],
                    }
                )
                continue
            for item in sec_defs:
                all_defects.append(item)
                by_class[item["defect_class"]] = by_class.get(item["defect_class"], 0) + 1
                if item["sibling_sweep"] and item["sibling_sweep"] not in sweeps:
                    sweeps.append(item["sibling_sweep"])
            sec_rep: dict[str, Any] = {
                "index": c["index"], "title": c["title"], "is_appendix": c["is_appendix"],
                "char_count": c["char_count"], "ok": True, "model_used": actual_mdl,
                "verdict": raw_v or ("FIX" if sec_defs else "PASS"),
                "summary": str(parsed.get("summary") or "").strip(), "defect_count": len(sec_defs),
            }
            if diag:
                sec_rep["diagnostic"] = diag
            sec_reports.append(sec_rep)

    total_md = len(all_defects)
    c14_md = sum(1 for d in all_defects if d["defect_class"] in panel._CLOSEREAD_BLOCK_CLASSES)
    has_blocking = any(d["severity"] in ("fatal", "critical", "major") for d in all_defects)
    agg_blk = (
        {
            "severity": "major", "kind": "presentation", "destination": "in_place",
            "threatens": "close-read credibility",
            "issue": f"{c14_md} combined cross-section close-read defects across classes 1-4",
            "fix": "Resolve all defects with repo-wide sibling sweeps and whole-paragraph rewrites before freeze.",
        }
        if c14_md >= 5
        else None
    )
    all_ok = failed == 0 and len(chunks) > 0
    ee_info: dict[str, Any] = {}
    if all_ok:
        try:
            import rds_paper_cockpit as _rpc_mod
            ee_info = _rpc_mod.record_critique_pass(target, mode="closeread", manuscript_sha=str(mb["manuscript_sha256"]))
        except Exception:
            ee_info = {}
    return panel._write_json(
        out_dir / "closeread_summary.json",
        {
            **base_meta, "ok": all_ok, "freeze_allowed": bool(all_ok and not has_blocking and c14_md < 5),
            "sections_audited": len(chunks) - failed, "failed_sections": failed,
            "total_micro_defects": total_md, "classes_1_4_defects": c14_md, "by_class": by_class,
            "sibling_sweeps": sweeps, "aggregated_blocker": agg_blk,
            "edge_erosion_guard": ee_info or None,
            "sections": sec_reports, "defects": all_defects,
        },
    )
