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
    if cand.is_file() and cand.suffix.lower() == suffix and cand.is_relative_to(base_res):
        return cand
    return None


def cmd_review(cli: Any, rest: list[str]) -> int:
    mode_indices = [i for i, t in enumerate(rest) if t == "--mode" or t.startswith("--mode=")]
    if len(mode_indices) == 1:
        idx = mode_indices[0]
        tok = rest[idx]
        mv = tok.split("=", 1)[1] if "=" in tok else (rest[idx + 1] if idx + 1 < len(rest) else "")
        step = 1 if "=" in tok else 2
        trimmed = rest[:idx] + rest[idx + step :]
        if mv == "causal":
            return int(cli._load_domain("rds.doc.cli").main_causal(trimmed) or 0)
        if mv in ("method-audit", "theory-audit"):
            return int(cli._load_domain("rds.solve.audit").main(["--mode", mv, *trimmed]) or 0)
    if cli._is_help(rest):
        return int(cli._load_domain("rds.doc.review_panel").main(["--help"]) or 0)

    target, flags = cli._pop_target(rest)
    pdir, ws = cli._resolve_paper_dir(target)
    pdir_res = pdir.resolve()
    gate_path = Path(ws["gate_cfg"]) if ws.get("gate_cfg") else (pdir / "paper_gate.json")
    gcfg = _fs.read_json_safe(gate_path) or {}
    main_tex = _safe_child_path(pdir_res, gcfg.get("main_tex") or gcfg.get("main"), ".tex") or _safe_child_path(pdir_res, ws.get("main_tex"), ".tex")
    if target and target.is_file():
        eff = target
    elif main_tex:
        eff = main_tex
    elif any(pdir.glob("*.tex")):
        eff = pdir
    else:
        eff = _safe_child_path(pdir_res, ws.get("pdf"), ".pdf") or pdir

    norm: list[str] = []
    want_blank = False
    for tok in flags:
        if tok == "--blank":
            want_blank = True
            norm.append("--blank-bundle")
        elif tok == "--cross":
            norm.append("--cross-family")
        elif tok != "--skip-pitch":
            norm.append(tok)

    mode_toks = [t for t in norm if t == "--mode" or t.startswith("--mode=")]
    if len(mode_toks) > 1:
        print("rds review: duplicate --mode flag is not allowed.", file=sys.stderr)
        return 2
    if mode_toks and "=" in mode_toks[0]:
        eff_mode = mode_toks[0].split("=", 1)[1]
    elif "--mode" in norm and norm.index("--mode") + 1 < len(norm):
        eff_mode = norm[norm.index("--mode") + 1]
    else:
        eff_mode = "review"

    force_extra_round = "--force-extra-round" in norm
    if force_extra_round:
        norm = [t for t in norm if t != "--force-extra-round"]
    pb_mod = cli._load_domain("rds.doc.paper_basis")
    if hasattr(pb_mod, "check_cli_review_budget"):
        if blk_msg := pb_mod.check_cli_review_budget(
            pdir, eff_mode, norm, want_blank=want_blank, force_extra_round=force_extra_round, eff_target=eff
        ):
            print(blk_msg, file=sys.stderr)
            return 2

    if eff_mode == "review" and not any(f in norm for f in ("--scored", "--formative", "--blank-bundle")):
        norm.append("--formative")
    argv = [str(eff), *norm]
    cfg_pdf = _safe_child_path(pdir_res, gcfg.get("pdf"), ".pdf") if (main_tex and eff.resolve() == main_tex) else None
    cand_pdf = (
        (cfg_pdf or (eff.with_suffix(".pdf") if eff.with_suffix(".pdf").is_file() else None))
        if eff.suffix.lower() == ".tex"
        else _safe_child_path(pdir_res, ws.get("pdf"), ".pdf")
    )
    has_pdf_flag = any(t == "--pdf" or t.startswith("--pdf=") for t in norm)
    if cand_pdf and cand_pdf.is_file() and eff.suffix.lower() != ".pdf" and not has_pdf_flag and (want_blank or eff_mode in ("review", "freeze", "reader", "outline")):
        argv.extend(["--pdf", str(cand_pdf)])
    if not want_blank and "--out-dir" not in norm:
        lbl = eff_mode if eff_mode in ("reader", "outline") else "review"
        argv.extend(["--out-dir", str(_ws.make_run_dir(pdir, lbl))])
    return int(cli._load_domain("rds.doc.review_panel").main(argv) or 0)


def cmd_ask(cli: Any, rest: list[str]) -> int:
    if not rest or rest[0] in ("-h", "--help"):
        print(
            'Usage: rds ask [--fast|--no-fast] [--model M] [--effort E] [--pure] [--context f1,f2] '
            '[--write p1,p2] [--protect p1,p2] [--verify "cmd"] [--repo DIR] [--timeout SEC] '
            '[--allow-dirty] [--json] "<prompt>"'
        )
        return 0
    opts: dict[str, str] = {}
    writes, protects, contexts, prompt_parts, bflags = [], [], [], [], set()
    val_flags = {
        "-m": "model", "--model": "model", "--effort": "effort", "--out": "out",
        "--verify": "verify", "--repo": "repo", "--timeout": "timeout",
        "--idle-timeout": "idle_timeout",
        "--max-context-file-chars": "max_context_file_chars",
        "--max-context-chars": "max_context_chars",
        "--measured-ms": "measured_ms", "--floor-ms": "floor_ms",
        "--floor-spec": "floor_spec", "--failure-log": "failure_log", "--diff-file": "diff_file",
    }
    bool_flags = {
        "--allow-dirty", "--pure", "--no-browse", "--json", "--strict-context",
        "--enforce-tier-guardrails", "--fast", "--no-fast", "--adversary", "--dry-run",
    }
    retired_flags = {"--thread", "--async", "--purpose", "--handoff", "--max-turns"}
    list_flags = {"--write", "--protect", "--context"}
    all_flags = set(val_flags) | bool_flags | retired_flags | list_flags | {"--"}

    def _store_opt(flag_key: str, val: str) -> None:
        if flag_key in val_flags:
            opts[val_flags[flag_key]] = val
        elif flag_key == "--write":
            writes.extend(p.strip() for p in val.split(",") if p.strip())
        elif flag_key == "--protect":
            protects.extend(p.strip() for p in val.split(",") if p.strip())
        else:
            contexts.append(val)

    i = 0
    while i < len(rest):
        tok = rest[i]
        if tok == "--":
            prompt_parts.extend(rest[i + 1 :])
            break
        if tok in val_flags or tok in list_flags:
            if i + 1 >= len(rest) or rest[i + 1] in all_flags or rest[i + 1].startswith("--"):
                print(f"rds ask: {tok} requires a value", file=sys.stderr)
                return 2
            _store_opt(tok, rest[i + 1])
            i += 2
        elif tok.startswith("--") and "=" in tok and tok.split("=", 1)[0] in (set(val_flags) | list_flags):
            k, v = tok.split("=", 1)
            if not v:
                print(f"rds ask: {k} requires a value", file=sys.stderr)
                return 2
            _store_opt(k, v)
            i += 1
        elif tok in bool_flags:
            bflags.add(tok)
            i += 1
        elif (fk := tok.split("=", 1)[0] if tok.startswith("--") else tok) in retired_flags:
            print(f"rds ask: {fk} was retired; use `rds swarm` for multi-turn or one-shot `rds ask`.", file=sys.stderr)
            return 2
        elif tok.startswith("-") and len(tok) > 1:
            print(f"rds ask: unknown option {tok!r} (pass `--` before prompt text starting with `-`)", file=sys.stderr)
            return 2
        else:
            prompt_parts.append(tok)
            i += 1

    if "--fast" in bflags and "--no-fast" in bflags:
        print("rds ask: --fast and --no-fast are mutually exclusive", file=sys.stderr)
        return 2
    pure_mode = bool(bflags & {"--pure", "--no-browse"})
    if pure_mode and writes:
        print("rds ask: --pure cannot be combined with --write", file=sys.stderr)
        return 2
    if "--adversary" in bflags:
        if writes:
            print("rds ask: --adversary is strictly read-only and cannot be combined with --write", file=sys.stderr)
            return 2
        if contexts:
            print("rds ask: --adversary is zero-history and cannot be combined with --context", file=sys.stderr)
            return 2
        repo_root = Path(_ws.discover_workspace(Path(opts["repo"]) if "repo" in opts else None)["project_root"])
        disc = cli._load_domain("rds.solve.discipline")
        try:
            diff_txt = disc.collect_repo_diff(repo_root, diff_file=(Path(opts["diff_file"]) if "diff_file" in opts else None))
            if ("measured_ms" in opts) != ("floor_ms" in opts):
                raise ValueError("ADVERSARY_REQUIRES_BOTH_MEASURED_AND_FLOOR_MS")
            ratio = (
                disc._req_finite(float(opts["measured_ms"]), "measured_ms", positive=True)
                / disc._req_finite(float(opts["floor_ms"]), "floor_ms", positive=True)
                if "measured_ms" in opts
                else None
            )
            flog = Path(opts["failure_log"]).expanduser().read_text(encoding="utf-8-sig", errors="replace") if "failure_log" in opts else ""
            pkt = disc.build_adversary_packet(diff_text=diff_txt, measured_ratio=ratio, floor_spec=opts.get("floor_spec", ""), failure_log=flog)
        except (ValueError, OSError) as exc:
            print(f"rds ask --adversary: {exc}", file=sys.stderr)
            return 2
        if "--dry-run" in bflags:
            print(json.dumps(pkt, ensure_ascii=False, indent=2) if "--json" in bflags else pkt["prompt"])
            return 0
        prompt_text, pure_mode = pkt["prompt"], True
    else:
        prompt_text = " ".join(prompt_parts).strip()
        if not prompt_text:
            print("rds ask: missing prompt text", file=sys.stderr)
            return 2

    repo_root = Path(_ws.discover_workspace(Path(opts["repo"]) if "repo" in opts else None)["project_root"])
    disp = cli._load_domain("rds.compute.dispatch")
    if contexts:
        contexts = disp.resolve_context_tokens(repo_root, contexts)
    td = Path(tempfile.mkdtemp(prefix="rds_ask_"))
    try:
        (td / "prompt.md").write_text(prompt_text + "\n", encoding="utf-8")
        argv = ["--repo", str(repo_root), "--task-id", f"ask-{td.name[-6:]}", "--prompt-file", str(td / "prompt.md"), "--sandbox", "workspace-write" if writes else "read-only"]
        for w in writes:
            argv.extend(["--allow", w])
        for p in protects:
            argv.extend(["--protect", p])
        for c in contexts:
            argv.extend(["--context", c])
        for flag_on, flag_nm in (
            (pure_mode, "--pure"), ("--strict-context" in bflags, "--strict-context"),
            ("--enforce-tier-guardrails" in bflags, "--enforce-tier-guardrails"),
            ("--allow-dirty" in bflags, "--allow-dirty"), ("--json" in bflags, "--json"),
            ("--fast" in bflags, "--fast"), ("--no-fast" in bflags, "--no-fast"),
        ):
            if flag_on:
                argv.append(flag_nm)
        for key, flag in (
            ("model", "--model"), ("effort", "--effort"), ("out", "--out"), ("verify", "--verify-cmd"),
            ("timeout", "--timeout"), ("idle_timeout", "--idle-timeout"),
            ("max_context_file_chars", "--max-context-file-chars"), ("max_context_chars", "--max-context-chars"),
        ):
            if opts.get(key) not in (None, ""):
                argv.extend([flag, opts[key]])
        return disp.main(argv)
    finally:
        shutil.rmtree(td, ignore_errors=True)


def emit_verify_compact(payload: dict, *, base_dir: Path | None = None, want_json: bool = False, tempfile_mod: Any = None) -> None:
    tf_mod = tempfile if tempfile_mod is None else tempfile_mod
    full_path: Path | None = None
    raw = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    if base_dir is not None and base_dir.is_dir():
        try:
            dest = base_dir / ".rds" / "verify_latest.json"
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(raw, encoding="utf-8")
            full_path = dest
        except OSError:
            full_path = None
    if full_path is None:
        try:
            with tf_mod.NamedTemporaryFile("w", encoding="utf-8", prefix="rds_verify_", suffix=".json", delete=False) as tf:
                tf.write(raw)
                full_path = Path(tf.name)
        except OSError:
            full_path = None

    errs, warns = list(payload.get("errors") or []), list(payload.get("warnings") or [])
    shown, shown_w = (errs[:5], warns[:5]) if full_path else (errs, warns)
    if want_json:
        digest = {
            "ok": bool(payload.get("ok")), "checks_run": payload.get("checks_run") or [],
            "check_statuses": payload.get("check_statuses") or {}, "error_count": len(errs), "warning_count": len(warns),
            "errors": [str(e)[:160] if full_path else str(e) for e in shown],
            "warnings": [str(w)[:160] if full_path else str(w) for w in shown_w],
            "full_report": str(full_path) if full_path else None,
        }
        print(json.dumps(digest, ensure_ascii=False, separators=(",", ":")))
        return

    lines = [f"VERIFY_DIGEST [{'PASS' if payload.get('ok') else 'FAIL'}] checks={','.join(payload.get('checks_run') or []) or 'none'} errors={len(errs)} warnings={len(warns)}"]
    for e in shown:
        clean_e = str(e).replace("\n", " ")
        lines.append(f"  ERR : {clean_e[:130] if full_path else clean_e}")
    for w in shown_w:
        clean_w = str(w).replace("\n", " ")
        lines.append(f"  WARN: {clean_w[:130] if full_path else clean_w}")
    if full_path:
        lines.append(f"FULL_REPORT: {full_path}")
    print("\n".join(lines))


def cmd_verify(cli: Any, rest: list[str]) -> int:
    class _QuietParser(argparse.ArgumentParser):
        def error(self, msg: str):
            raise argparse.ArgumentError(None, msg)

    ap = _QuietParser(prog="rds verify", description="One-shot deterministic verifier.", allow_abbrev=False, exit_on_error=False)
    ap.add_argument("target", nargs="?", type=Path, default=None)
    ap.add_argument("--stage", choices=("science", "story", "language", "visual"), default=None)
    ap.add_argument("--since", default=None)
    ap.add_argument("--code", action="append", type=Path, default=[])
    ap.add_argument("--with-paper", action="store_true")
    ap.add_argument("--no-sorry", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--compact", action="store_true")
    ap.add_argument("--json", dest="as_json", action="store_true")
    ap.add_argument("--ai", action="store_true")

    raw_json = any(tok in ("--json", "--ai") for tok in rest)

    def _usage_err(msg: str) -> int:
        if raw_json:
            print(json.dumps({"ok": False, "usage_error": msg, "confirmed": [], "suspicions": [], "unchecked": []}, ensure_ascii=False, separators=(",", ":")))
        else:
            print(f"rds verify: {msg}", file=sys.stderr)
        return 2

    if any(tok == "--repo" or tok.startswith("--repo=") for tok in rest):
        return _usage_err("`--repo` whole-repo scanner was retired; use `rds ask`")
    try:
        args = ap.parse_args(rest)
    except argparse.ArgumentError as exc:
        return _usage_err(str(exc))
    except SystemExit as exc:
        return int(exc.code or 0)

    want_json, target = bool(args.as_json or args.ai), args.target
    if target is not None and not target.exists():
        msg = f"verify target does not exist: {target}"
        if want_json:
            print(json.dumps({"ok": False, "error": msg, "checks_run": [], "errors": [msg], "warnings": []}, ensure_ascii=False, separators=(",", ":")))
        else:
            print(f"rds verify: {msg}", file=sys.stderr)
        return 2

    pdir, ws = cli._resolve_paper_dir(target)
    root = Path(ws["project_root"])
    no_sorry, with_paper, dry_run, stage, since_ref, code_dirs = bool(args.no_sorry), bool(args.with_paper), bool(args.dry_run), args.stage, args.since, list(args.code)
    checks_run, check_statuses, errors, warnings = [], {}, [], []

    if (root / "program.json").is_file():
        checks_run.append("program")
        chk = cli._load_domain("rds.solve.program").check_program(root / "program.json", root=root)
        check_statuses["program"] = "PASS" if chk.get("ok") else "FAIL"
        if not chk.get("ok"):
            errors.extend(f"program: {e}" for e in (chk.get("errors") or []))

    paper_target = (target.parent if (target and target.is_file()) else target) or (Path(ws["paper_dir"]) if ws.get("paper_dir") else None)
    hdoc = cli._load_domain("rds.doc.audit_prose")
    if hasattr(hdoc, "integrate_verify_human_doc"):
        st_snapshot = _state.load_state(root)
        try:
            hdoc.integrate_verify_human_doc(target, checks_run, check_statuses, errors, warnings, root=root, state=st_snapshot)
        except TypeError:
            hdoc.integrate_verify_human_doc(target, checks_run, check_statuses, errors, warnings, root=root)
    pb_mod = cli._load_domain("rds.doc.paper_basis")
    coverage_summary = pb_mod.integrate_verify_checks(paper_target, root, checks_run, check_statuses, errors, warnings) if hasattr(pb_mod, "integrate_verify_checks") else {}

    if paper_target and paper_target.is_dir() and any(paper_target.rglob("*.tex")):
        checks_run.extend(["paper_gate", "manuscript_formal"])
        pg_errs, pg_warns, _ = cli._load_domain("rds.doc.gate").run_readonly_checks(paper_target, no_sorry=no_sorry)
        check_statuses["paper_gate"] = "FAIL" if any(e.startswith("gate:") for e in pg_errs) else "PASS"
        check_statuses["manuscript_formal"] = "FAIL" if any(e.startswith("formal:") for e in pg_errs) else "PASS"
        errors.extend(pg_errs)
        warnings.extend(pg_warns)

        il_mod = cli._load_domain("rds.doc.ledger")
        lpath = il_mod.resolve_ledger_path(paper_target)
        if lpath.exists() or lpath.is_symlink():
            checks_run.append("issue_ledger")
            try:
                lchk = il_mod.check_ledger_deterministic(paper_target)
                il_errs = [
                    *(f"issue_ledger: lock_breach[{b['id']}] {b['rule']}" for b in (lchk.get("lock_breaches") or [])),
                    *(f"issue_ledger: regression[{r['id']}] {r['summary']}" for r in (lchk.get("regressions") or [])),
                    *(f"issue_ledger: claim_breach[{c['id']}] {c['proposition']}" for c in (lchk.get("claim_breaches") or [])),
                ]
                warnings.extend(f"issue_ledger: open_guard[{o['id']}] {o['summary']}" for o in (lchk.get("open_guard_hits") or []))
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
                pr_errs = list(pr.get("errors") or [])
                check_statuses["pdf_readability"] = "FAIL" if (pr_errs or not pr.get("ok", True)) else "PASS"
                errors.extend(f"pdf_readability: {e}" for e in pr_errs)
                warnings.extend(f"pdf_readability: {w}" for w in (pr.get("warnings") or []))
                if not pr.get("ok", True) and not pr_errs:
                    errors.append(f"pdf_readability: failed without error details on {eff_pdf.name}")

        if stage or since_ref:
            st = stage or "language"
            checks_run.append(f"stage_diff({st})")
            try:
                dres = hdoc.compare_git_ref(paper_target, since_ref or "HEAD", stage=st)
                d_errs = list(dres.get("errors") or [])
                check_statuses["stage_diff"] = "FAIL" if d_errs else "PASS"
                errors.extend(f"diff: {e}" for e in d_errs)
                warnings.extend(f"diff: {w}" for w in (dres.get("warnings") or []))
            except (OSError, RuntimeError, ValueError) as exc:
                check_statuses["stage_diff"] = "FAIL"
                errors.append(f"stage_diff failed: {exc}")

    code_audit_info = None
    if code_dirs:
        checks_run.append("code_audit")
        ca_out = _ws.make_run_dir(pdir, "code_audit")
        code_audit_info = cli._load_domain("rds.doc.review_panel").run_code_audit(
            code_dirs, out_dir=ca_out, paper_target=(paper_target if with_paper else None), dry_run=dry_run
        )
        ca_err_before = len(errors)
        if code_audit_info.get("missing_paths") or (dry_run and code_audit_info.get("file_count", 0) == 0):
            miss = code_audit_info.get("missing_paths") or []
            errors.append(f"code_audit: missing code path(s): {', '.join(miss)}" if miss else "code_audit: empty code bundle (0 auditable files found)")
        elif not dry_run and not code_audit_info.get("ok"):
            errors.append(f"code_audit: {code_audit_info.get('error') or 'audit failed or incomplete'}")
        elif not dry_run and (code_audit_info.get("blocking_count", 0) > 0 or not code_audit_info.get("clean", True)):
            errors.append(f"code_audit: {code_audit_info.get('blocking_count', 0)} critical/major issue(s) -> {ca_out / 'code_audit_summary.json'}")
        check_statuses["code_audit"] = "FAIL" if len(errors) > ca_err_before else ("SKIPPED" if dry_run else "PASS")

    if (no_sorry or stage or since_ref) and "paper_gate" not in checks_run:
        errors.append("requested manuscript check (--no-sorry/--stage/--since) but no LaTeX sources were found")
    if not checks_run:
        errors.append("no applicable checks ran (missing program.json, .tex sources, or --code target)")

    if hasattr(pb_mod, "finalize_coverage_summary"):
        coverage_summary = pb_mod.finalize_coverage_summary(coverage_summary, check_statuses)

    payload = {
        "ok": not errors, "project_root": str(root), "paper_dir": str(paper_target) if paper_target else None,
        "checks_run": checks_run, "check_statuses": check_statuses, "coverage_summary": coverage_summary,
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
