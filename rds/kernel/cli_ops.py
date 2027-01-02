"""Compound CLI orchestration handlers extracted from `rds.kernel.cli` (`review`, `ask`, `verify`)."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

import rds.kernel.fs as _fs
import rds.kernel.state as _state
import rds.kernel.workspace as _ws


def _safe_child_path(base_res: Path, raw: object, suffix: str) -> Path | None:
    if not isinstance(raw, (str, Path)) or not str(raw).strip():
        return None
    try:
        cand = (base_res / str(raw).strip()).resolve()
    except OSError:
        return None
    return cand if (cand.is_file() and cand.suffix.lower() == suffix and cand.is_relative_to(base_res)) else None


def cmd_review(cli: Any, rest: list[str]) -> int:
    mode_idx = [i for i, t in enumerate(rest) if t == "--mode" or t.startswith("--mode=")]
    if len(mode_idx) == 1:
        idx, tok = mode_idx[0], rest[mode_idx[0]]
        mv = tok.split("=", 1)[1] if "=" in tok else (rest[idx + 1] if idx + 1 < len(rest) else "")
        if mv in ("method-audit", "theory-audit"):
            trimmed = rest[:idx] + rest[idx + (1 if "=" in tok else 2):]
            return int(cli._load_domain("rds.solve.audit").main(["--mode", mv, *trimmed]) or 0)
    if cli._is_help(rest):
        return int(cli._load_domain("rds.doc.review").main(["--help"]) or 0)
    target, flags = cli._pop_target(rest)
    pdir, ws = cli._resolve_paper_dir(target)
    pdir_res = pdir.resolve()
    gcfg = _fs.read_json_safe(Path(ws["gate_cfg"]) if ws.get("gate_cfg") else (pdir / "paper_gate.json")) or {}
    main_tex = _safe_child_path(pdir_res, gcfg.get("main_tex") or gcfg.get("main"), ".tex") or _safe_child_path(pdir_res, ws.get("main_tex"), ".tex")
    eff = target if (target and target.is_file()) else (main_tex or (pdir if any(pdir.glob("*.tex")) else (_safe_child_path(pdir_res, ws.get("pdf"), ".pdf") or pdir)))
    want_blank, force_extra = ("--blank" in flags), ("--force-extra-round" in flags)
    norm = [("--blank-bundle" if t == "--blank" else t) for t in flags if t not in ("--skip-pitch", "--cross", "--force-extra-round")]
    mode_toks = [i for i, t in enumerate(norm) if t == "--mode" or t.startswith("--mode=")]
    if len(mode_toks) > 1:
        print("rds review: duplicate --mode flag is not allowed.", file=sys.stderr)
        return 2
    eff_mode = "panel"
    if mode_toks:
        tok = norm[mode_toks[0]]
        eff_mode = tok.split("=", 1)[1] if "=" in tok else (norm[mode_toks[0] + 1] if mode_toks[0] + 1 < len(norm) else "panel")
    pb_mod = cli._load_domain("rds.doc.paper_basis")
    if hasattr(pb_mod, "check_cli_review_budget"):
        if blk := pb_mod.check_cli_review_budget(pdir, eff_mode, norm, want_blank=want_blank, force_extra_round=force_extra, eff_target=eff):
            print(blk, file=sys.stderr)
            return 2
    argv = [str(eff), *norm]
    if not want_blank and "--out-dir" not in norm:
        argv.extend(["--out-dir", str(_ws.make_run_dir(pdir, eff_mode if eff_mode in ("reader", "outline") else "review"))])
    return int(cli._load_domain("rds.doc.review").main(argv) or 0)


def cmd_ask(cli: Any, rest: list[str]) -> int:
    """Thin `--adversary` preprocessor delegating all dispatch parsing to `rds.compute.dispatch.cmd_ask`."""
    if hasattr(cli, "ensure_hooks_registered"):
        cli.ensure_hooks_registered()
    disp = cli._load_domain("rds.compute.dispatch")
    ask_fn = getattr(disp, "cmd_ask", None) or _state.DEFAULT_REGISTRAR.get_hook("dispatch_cmd_ask")
    ws_fn = getattr(getattr(cli, "rds_workspace", _ws), "discover_workspace", _ws.discover_workspace)
    if "--adversary" not in rest:
        return int(ask_fn(rest, main_fn=disp.main, workspace_fn=ws_fn) or 0)
    adv_vals = {"--measured-ms": "measured_ms", "--floor-ms": "floor_ms", "--floor-spec": "floor_spec", "--failure-log": "failure_log", "--diff-file": "diff_file"}
    opts, fwd, dry_run, want_json, i = {}, [], False, False, 0
    while i < len(rest):
        tok = rest[i]
        if tok == "--adversary":
            i += 1
        elif tok == "--dry-run":
            dry_run, i = True, i + 1
        elif tok in ("--write", "--context") or tok.startswith(("--write=", "--context=")):
            msg = "strictly read-only and cannot be combined with --write" if tok.startswith("--write") else "zero-history and cannot be combined with --context"
            print(f"rds ask: --adversary is {msg}", file=sys.stderr)
            return 2
        elif (k := tok.split("=", 1)[0]) in adv_vals:
            v = tok.split("=", 1)[1] if "=" in tok else (rest[i + 1] if i + 1 < len(rest) else "")
            if not v or v.startswith("--"):
                print(f"rds ask: {k} requires a value", file=sys.stderr)
                return 2
            opts[adv_vals[k]], i = v, i + (1 if "=" in tok else 2)
        else:
            want_json = want_json or (tok == "--json")
            if tok == "--repo" and i + 1 < len(rest):
                opts["repo"] = rest[i + 1]
            elif tok.startswith("--repo="):
                opts["repo"] = tok.split("=", 1)[1]
            fwd.append(tok)
            i += 1
    repo_root, disc = Path(ws_fn(Path(opts["repo"]) if "repo" in opts else None)["project_root"]), cli._load_domain("rds.solve.discipline")
    try:
        diff_txt = disc.collect_repo_diff(repo_root, diff_file=(Path(opts["diff_file"]) if "diff_file" in opts else None))
        if ("measured_ms" in opts) != ("floor_ms" in opts):
            raise ValueError("ADVERSARY_REQUIRES_BOTH_MEASURED_AND_FLOOR_MS")
        ratio = (
            disc._req_finite(float(opts["measured_ms"]), "measured_ms", positive=True)
            / disc._req_finite(float(opts["floor_ms"]), "floor_ms", positive=True)
            if "measured_ms" in opts else None
        )
        flog = Path(opts["failure_log"]).expanduser().read_text(encoding="utf-8-sig", errors="replace") if "failure_log" in opts else ""
        pkt = disc.build_adversary_packet(diff_text=diff_txt, measured_ratio=ratio, floor_spec=opts.get("floor_spec", ""), failure_log=flog)
    except (ValueError, OSError) as exc:
        print(f"rds ask --adversary: {exc}", file=sys.stderr)
        return 2
    if dry_run:
        print(json.dumps(pkt, ensure_ascii=False, indent=2) if want_json else pkt["prompt"])
        return 0
    td = Path(tempfile.mkdtemp(prefix="rds_adv_"))
    try:
        (pf := td / "adversary_prompt.md").write_text(pkt["prompt"], encoding="utf-8")
        return int(ask_fn(["--pure", "--prompt-file", str(pf), *fwd], main_fn=disp.main, workspace_fn=ws_fn) or 0)
    finally:
        shutil.rmtree(td, ignore_errors=True)


def emit_verify_compact(payload: dict, *, base_dir: Path | None = None, want_json: bool = False, tempfile_mod: Any = None) -> None:
    tf_mod, full_path, raw = (tempfile if tempfile_mod is None else tempfile_mod), None, json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    if base_dir is not None and base_dir.is_dir():
        try:
            dest = base_dir / ".rds" / "verify_latest.json"
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(raw, encoding="utf-8")
            full_path = dest
        except OSError:
            pass
    if full_path is None:
        try:
            with tf_mod.NamedTemporaryFile("w", encoding="utf-8", prefix="rds_verify_", suffix=".json", delete=False) as tf:
                tf.write(raw)
                full_path = Path(tf.name)
        except OSError:
            pass
    errs, warns = list(payload.get("errors") or []), list(payload.get("warnings") or [])
    shown, shown_w = (errs[:5], warns[:5]) if full_path else (errs, warns)
    if want_json:
        digest = {
            "ok": bool(payload.get("ok")), "checks_run": payload.get("checks_run") or [],
            "check_statuses": payload.get("check_statuses") or {}, "error_count": len(errs), "warning_count": len(warns),
            "errors": [str(e)[:160] if full_path else str(e) for e in shown],
            "warnings": [str(w)[:160] if full_path else str(w) for w in shown_w], "full_report": str(full_path) if full_path else None,
        }
        print(json.dumps(digest, ensure_ascii=False, separators=(",", ":")))
        return
    hdr = f"VERIFY_DIGEST [{'PASS' if payload.get('ok') else 'FAIL'}] checks={','.join(payload.get('checks_run') or []) or 'none'} errors={len(errs)} warnings={len(warns)}"
    fmt = lambda s: str(s).replace("\n", " ")[:130] if full_path else str(s).replace("\n", " ")
    print("\n".join([hdr, *(f"  ERR : {fmt(e)}" for e in shown), *(f"  WARN: {fmt(w)}" for w in shown_w), *([f"FULL_REPORT: {full_path}"] if full_path else [])]))


def cmd_verify(cli: Any, rest: list[str]) -> int:
    class _QP(argparse.ArgumentParser):
        def error(self, msg: str):
            raise argparse.ArgumentError(None, msg)

    ap = _QP(prog="rds verify", description="One-shot deterministic verifier.", allow_abbrev=False, exit_on_error=False)
    ap.add_argument("target", nargs="?", type=Path, default=None)
    ap.add_argument("--stage", choices=("science", "story", "language", "visual"), default=None)
    ap.add_argument("--since", default=None)
    ap.add_argument("--code", action="append", type=Path, default=[])
    for flg in ("--with-paper", "--no-sorry", "--dry-run", "--compact", "--ai"):
        ap.add_argument(flg, action="store_true")
    ap.add_argument("--json", dest="as_json", action="store_true")
    raw_json = any(tok in ("--json", "--ai") for tok in rest)

    def _uerr(msg: str) -> int:
        out = json.dumps({"ok": False, "usage_error": msg, "confirmed": [], "suspicions": [], "unchecked": []}, ensure_ascii=False, separators=(",", ":"))
        print(out if raw_json else f"rds verify: {msg}", file=sys.stdout if raw_json else sys.stderr)
        return 2

    if any(tok == "--repo" or tok.startswith("--repo=") for tok in rest):
        return _uerr("`--repo` whole-repo scanner was retired; use `rds ask`")
    try:
        args = ap.parse_args(rest)
    except argparse.ArgumentError as exc:
        return _uerr(str(exc))
    except SystemExit as exc:
        return int(exc.code or 0)

    want_json, target = bool(args.as_json or args.ai), args.target
    if target is not None and not target.exists():
        msg = f"verify target does not exist: {target}"
        out = json.dumps({"ok": False, "error": msg, "checks_run": [], "errors": [msg], "warnings": []}, ensure_ascii=False, separators=(",", ":"))
        print(out if want_json else f"rds verify: {msg}", file=sys.stdout if want_json else sys.stderr)
        return 2

    pdir, ws = cli._resolve_paper_dir(target)
    root, no_sorry, dry_run = Path(ws["project_root"]), bool(args.no_sorry), bool(args.dry_run)
    checks_run, check_statuses, errors, warnings = [], {}, [], []
    paper_target = (target.parent if (target and target.is_file()) else target) or (Path(ws["paper_dir"]) if ws.get("paper_dir") else None)

    hyg, st_snap = cli._load_domain("rds.doc.hygiene"), _state.load_state(root)
    if target is not None and target.is_file():
        h_errs, h_warns, audited = hyg.integrate_verify_human_doc(target.parent, files=[target], state=st_snap) if hyg.is_auditable_human_relpath(target.name) else ([], [], [])
    else:
        h_errs, h_warns, audited = hyg.integrate_verify_human_doc(target or root, state=st_snap)
    if audited:
        checks_run.append("doc_hygiene")
        check_statuses["doc_hygiene"] = "FAIL" if h_errs else "PASS"
        errors.extend(f"hygiene: {e}" for e in h_errs)
        warnings.extend(f"hygiene: {w}" for w in h_warns)

    pb_mod = cli._load_domain("rds.doc.paper_basis")
    coverage = pb_mod.integrate_verify_checks(paper_target, root, checks_run, check_statuses, errors, warnings) if hasattr(pb_mod, "integrate_verify_checks") else {}

    if paper_target and paper_target.is_dir() and any(paper_target.rglob("*.tex")):
        checks_run.extend(["paper_gate", "manuscript_formal"])
        pg_errs, pg_warns, _ = cli._load_domain("rds.doc.gate").run_readonly_checks(paper_target, no_sorry=no_sorry)
        check_statuses["paper_gate"] = "FAIL" if any(e.startswith("gate:") for e in pg_errs) else "PASS"
        check_statuses["manuscript_formal"] = "FAIL" if any(e.startswith("formal:") for e in pg_errs) else "PASS"
        errors.extend(pg_errs)
        warnings.extend(pg_warns)
        il_mod = cli._load_domain("rds.doc.ledger")
        if (lp := il_mod.resolve_ledger_path(paper_target)).exists() or lp.is_symlink():
            checks_run.append("issue_ledger")
            try:
                lc = il_mod.check_ledger_deterministic(paper_target)
                il_errs = [
                    *(f"issue_ledger: lock_breach[{b['id']}] {b['rule']}" for b in (lc.get("lock_breaches") or [])),
                    *(f"issue_ledger: regression[{r['id']}] {r['summary']}" for r in (lc.get("regressions") or [])),
                    *(f"issue_ledger: claim_breach[{c['id']}] {c['proposition']}" for c in (lc.get("claim_breaches") or [])),
                ]
                warnings.extend(f"issue_ledger: open_guard[{o['id']}] {o['summary']}" for o in (lc.get("open_guard_hits") or []))
                check_statuses["issue_ledger"] = "FAIL" if il_errs else "PASS"
                errors.extend(il_errs)
            except (OSError, ValueError) as exc:
                check_statuses["issue_ledger"] = "FAIL"
                errors.append(f"issue_ledger: {exc}")
        eff_pdf = target if (target and target.is_file() and target.suffix.lower() == ".pdf") else (Path(ws["pdf"]) if ws.get("pdf") else None)
        if eff_pdf and eff_pdf.is_file():
            pr = cli._load_domain("rds.doc.pdf_visual").check_pdf_readability(eff_pdf)
            if pr.get("skipped"):
                check_statuses["pdf_readability"] = "INCOMPLETE"
                (errors if no_sorry else warnings).append(f"pdf_readability: INCOMPLETE ({pr.get('reason') or 'dependency missing'}) — {eff_pdf.name} was not inspected")
            else:
                checks_run.append("pdf_readability")
                pr_e = list(pr.get("errors") or [])
                check_statuses["pdf_readability"] = "FAIL" if (pr_e or not pr.get("ok", True)) else "PASS"
                errors.extend(f"pdf_readability: {e}" for e in pr_e)
                warnings.extend(f"pdf_readability: {w}" for w in (pr.get("warnings") or []))
                if not pr.get("ok", True) and not pr_e:
                    errors.append(f"pdf_readability: failed without error details on {eff_pdf.name}")

    code_audit_info = None
    if args.code:
        checks_run.append("code_audit")
        ca_out = _ws.make_run_dir(pdir, "code_audit")
        code_audit_info = cli._load_domain("rds.doc.review").run_code_audit(
            list(args.code), out_dir=ca_out, paper_target=(paper_target if args.with_paper else None), dry_run=dry_run,
        )
        before = len(errors)
        if code_audit_info.get("missing_paths") or (dry_run and code_audit_info.get("file_count", 0) == 0):
            miss = code_audit_info.get("missing_paths") or []
            errors.append(f"code_audit: missing code path(s): {', '.join(miss)}" if miss else "code_audit: empty code bundle (0 auditable files found)")
        elif not dry_run and not code_audit_info.get("ok"):
            errors.append(f"code_audit: {code_audit_info.get('error') or 'audit failed or incomplete'}")
        elif not dry_run and (code_audit_info.get("blocking_count", 0) > 0 or not code_audit_info.get("clean", True)):
            errors.append(f"code_audit: {code_audit_info.get('blocking_count', 0)} critical/major issue(s) -> {ca_out / 'code_audit_summary.json'}")
        check_statuses["code_audit"] = "FAIL" if len(errors) > before else ("SKIPPED" if dry_run else "PASS")

    if (no_sorry or args.stage or args.since) and "paper_gate" not in checks_run:
        errors.append("requested manuscript check (--no-sorry/--stage/--since) but no LaTeX sources were found")
    if not checks_run:
        errors.append("no applicable checks ran (missing .tex sources, auditable docs, or --code target)")
    if hasattr(pb_mod, "finalize_coverage_summary"):
        coverage = pb_mod.finalize_coverage_summary(coverage, check_statuses)

    payload = {
        "ok": not errors, "project_root": str(root), "paper_dir": str(paper_target) if paper_target else None,
        "checks_run": checks_run, "check_statuses": check_statuses, "coverage_summary": coverage,
        "errors": errors, "warnings": warnings, "code_audit": code_audit_info,
    }
    if args.compact:
        cli._emit_verify_compact(payload, base_dir=(paper_target if (paper_target and paper_target.is_dir()) else root), want_json=want_json)
    elif want_json:
        print(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
    else:
        print(f"RDS VERIFY [{'PASS' if payload['ok'] else 'FAIL'}] checks={','.join(checks_run) or 'none'} errors={len(errors)} warnings={len(warnings)}")
        for e in errors[:20]:
            print(f"  ERROR: {e}")
        for w in warnings[:15]:
            print(f"  WARN : {w}")
    return 0 if payload["ok"] else 1
