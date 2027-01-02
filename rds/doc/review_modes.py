"""Code-audit backend (`rds.doc.review_modes`).

Retains `run_code_audit_impl` after PR #551 removed unused `pitch`, `compare`, `closeread`,
and Stanford report formatters. Zero reverse imports to `review_panel.py`.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from rds.doc import review_core as _core
from rds.kernel import fs as _fs
from rds.kernel import profile as _profile

_UNSET_IDLE = object()


def _write_json(path: Path, payload: dict[str, Any]) -> dict[str, Any]:
    _fs.atomic_write_json(path, payload)
    return payload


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
            return _err_res(msg, extra={"incomplete": True, "broken_audit_chain": True}, carry_items=list(items or [default_item]), force_recheck=True)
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
            prev_obj.get("dry_run") or prev_obj.get("broken_audit_chain") or "PRIOR_AUDIT_UNAVAILABLE" in seen_pids
            or (prev_obj.get("clean") is False and not prior_open)
            or (not prior_open and (not isinstance(prev_obj.get("issues"), list) or prev_obj.get("ok") is False or prev_obj.get("incomplete") or prev_obj.get("uncovered")))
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
            git_rev = subprocess.check_output(
                ["git", "-C", str(code_paths[0] if code_paths[0].is_dir() else code_paths[0].parent), "rev-parse", "HEAD"],
                text=True, stderr=subprocess.DEVNULL,
            ).strip()[:40]
        except Exception:
            git_rev = ""
    with _core.isolated_temp_dir("rds_iso_code_") as iso_dir:
        manifest = _core.prepare_code_bundle(code_paths, paper_target=paper_target, out_dir=iso_dir)
        if not dry_run and (manifest.get("missing_paths") or manifest["file_count"] == 0):
            miss_msg = (
                f"missing code path(s): {', '.join(manifest['missing_paths'])}"
                if manifest.get("missing_paths") else "empty code bundle"
            )
            return _err_res(miss_msg, manifest=manifest, extra={"incomplete": True})
        if not dry_run and (subprocess.run if runner is None else runner) is _core.real_subprocess_run() and _core.detect_provider_backend() == "openai-http":
            return _err_res("openai-http text-only backend cannot inspect local code/ bundle", manifest=manifest, extra={"uncovered": True})
        prompt = _core.build_code_audit_prompt(
            venue=venue, with_paper=(paper_target is not None), file_list=manifest["files"],
            skipped_too_big=manifest.get("skipped_too_big"), prior_open_issues=prior_open, diff_excerpt=diff_excerpt,
        )
        if dry_run:
            carry = list(prior_open or [])
            cids = [str(it.get("id") or "").strip() for it in carry if isinstance(it, dict) and str(it.get("id") or "").strip()]
            return _write_json(out_dir / "code_audit_summary.json", {
                "mode": "code-audit-recheck" if prior_open is not None else "code-audit", "recheck": prior_open is not None,
                "dry_run": True, "ok": False, "clean": False, "isolated_cwd": True, "git_rev": git_rev,
                "code_sha256": manifest["code_sha256"], "paper_sha256": manifest["paper_sha256"], "with_paper": manifest["with_paper"],
                "file_count": manifest["file_count"], "missing_paths": manifest.get("missing_paths", []),
                "skipped_too_big": manifest.get("skipped_too_big", []), "diff_warnings": diff_warnings,
                "prior_open_count": len(carry), "blocking_count": len(cids) or len(carry), "still_open_ids": cids, "issues": carry, "prompt_chars": len(prompt),
            })
        ok, raw, actual_mdl = _core.call_reviewer_text(
            prompt, cwd=iso_dir, model=primary, effort=effort,
            out_file=out_dir / "code_audit_raw.json", timeout=timeout, idle_timeout=eff_idle, runner=runner,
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
