"""Readable command handlers extracted from `rds_cli.py` (review, polish-check, ask, verify)."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True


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
        if mv == "advisor":
            step = 1 if "=" in tok else 2
            return cli._load_script("rds_paper_advisor").main(rest[:idx] + rest[idx + step :])
        if mv == "causal":
            step = 1 if "=" in tok else 2
            return cli._load_script("rds_causal_prefix").main(rest[:idx] + rest[idx + step :])
        if mv in ("method-audit", "theory-audit"):
            step = 1 if "=" in tok else 2
            return cli._load_script("rds_research_audit").main(["--mode", mv, *(rest[:idx] + rest[idx + step :])])
        if mv == "challenge":
            print(
                "rds review: `--mode challenge` was retired; use `rds ask` or `rds review --mode advisor`.",
                file=sys.stderr,
            )
            return 2
    if cli._is_help(rest):
        return cli._load_skill("paper-write", "review_panel").main(["--help"])

    target, flags = cli._pop_target(rest)
    pdir, ws = cli._resolve_paper_dir(target)
    pdir_res = pdir.resolve()
    gate_path = Path(ws["gate_cfg"]) if ws.get("gate_cfg") else (pdir / "paper_gate.json")
    gcfg = cli.rds_workspace._read_json_safe(gate_path) or {}
    main_tex = (
        _safe_child_path(pdir_res, gcfg.get("main_tex") or gcfg.get("main"), ".tex")
        or _safe_child_path(pdir_res, ws.get("main_tex"), ".tex")
    )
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
    skip_pitch = False
    tmp_snap_dirs: list[Path] = []
    i = 0
    try:
        while i < len(flags):
            tok = flags[i]
            if tok == "--blank":
                want_blank = True
                norm.append("--blank-bundle")
            elif tok == "--skip-pitch":
                skip_pitch = True
                norm.append(tok)
            elif tok == "--cross":
                norm.append("--cross-family")
            elif tok in ("--stanford", "--no-challenge"):
                norm.append(tok)
            elif tok == "--compare":
                if i + 1 < len(flags) and not flags[i + 1].startswith("-"):
                    norm.extend(["--compare", flags[i + 1]])
                    i += 1
                else:
                    snap_p = Path(ws["polish_snapshot"]) if ws["polish_snapshot"] else None
                    if snap_p is None or not snap_p.is_file():
                        print(
                            "rds review --compare: pass <prev_target> or run `rds polish-start` before polishing.",
                            file=sys.stderr,
                        )
                        return 2
                    try:
                        snap = json.loads(snap_p.read_text(encoding="utf-8-sig"))
                        if not isinstance(snap, dict):
                            raise ValueError("polish_snapshot.json root must be a JSON object")
                    except (OSError, ValueError) as exc:
                        print(
                            f"rds review --compare: unreadable polish snapshot ({exc}); re-run `rds polish-start`.",
                            file=sys.stderr,
                        )
                        return 2
                    snap_dir = Path(tempfile.mkdtemp(prefix="rds_cmp_base_"))
                    tmp_snap_dirs.append(snap_dir)
                    tmp_snap_tex = snap_dir / "baseline_snapshot.tex"
                    tmp_snap_tex.write_text(str(snap.get("raw_text") or ""), encoding="utf-8")
                    norm.extend(["--compare", str(tmp_snap_tex)])
            else:
                norm.append(tok)
            i += 1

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
        if force_extra_round: norm = [t for t in norm if t != "--force-extra-round"]
        skip_advisory = want_blank or skip_pitch or any(f in norm for f in ("--compare", "--dry-run", "--prepare-only"))
        if blk_msg := cli._load_script("rds_paper_ir_pack").check_cli_review_budget(
            pdir, eff_mode, norm, want_blank=want_blank, force_extra_round=force_extra_round, eff_target=eff
        ):
            print(blk_msg, file=sys.stderr)
            return 2
        if eff_mode in ("review", "freeze") and not skip_advisory:
            p_raw = (
                cli.rds_workspace._read_json_safe(Path(ws["latest_pitch"]))
                if ws.get("latest_pitch")
                else None
            )
            p_inner = p_raw.get("pitch") if isinstance(p_raw, dict) else None
            ready = (
                isinstance(p_raw, dict)
                and p_raw.get("ok") is not False
                and isinstance(p_inner, dict)
                and p_inner.get("ready_to_draft") is True
            )
            if not ready:
                print(
                    "NOTE (Stage 0 advisory): no ready_to_draft pitch receipt found; "
                    "consider running `rds pitch` on a 1-page blueprint first.",
                    file=sys.stderr,
                )

        if eff_mode == "review" and not any(f in norm for f in ("--scored", "--formative", "--compare", "--blank-bundle")):
            norm.append("--formative")
        argv = [str(eff), *norm]
        cfg_pdf = (
            _safe_child_path(pdir_res, gcfg.get("pdf"), ".pdf")
            if (main_tex and eff.resolve() == main_tex)
            else None
        )
        if eff.suffix.lower() == ".tex":
            cand_pdf = cfg_pdf or (eff.with_suffix(".pdf") if eff.with_suffix(".pdf").is_file() else None)
        else:
            cand_pdf = _safe_child_path(pdir_res, ws.get("pdf"), ".pdf")
        has_pdf_flag = any(t == "--pdf" or t.startswith("--pdf=") for t in norm)
        want_pdf = want_blank or eff_mode in ("review", "freeze", "closeread", "reader", "outline")
        if cand_pdf and cand_pdf.is_file() and eff.suffix.lower() != ".pdf" and not has_pdf_flag and want_pdf:
            argv.extend(["--pdf", str(cand_pdf)])
        if not want_blank and "--out-dir" not in norm:
            lbl = "compare" if "--compare" in norm else (eff_mode if eff_mode in ("closeread", "reader", "outline") else "review")
            argv.extend(["--out-dir", str(cli.rds_workspace.make_run_dir(pdir, lbl))])
        return cli._load_skill("paper-write", "review_panel").main(argv)
    finally:
        for d in tmp_snap_dirs:
            shutil.rmtree(d, ignore_errors=True)


def cmd_polish_check(cli: Any, rest: list[str]) -> int:
    """Single-call AI post-polish verifier: fact-lock diff + optional blind A/B compare."""
    if cli._is_help(rest):
        print(
            "Usage: rds polish-check [target] [--stage science|story|language|visual] "
            "[--since REF] [--compare] [--dry-run] [--json]"
        )
        return 0
    target, flags = cli._pop_target(rest)
    pdir, ws = cli._resolve_paper_dir(target)
    eff = target if (target and target.is_file()) else pdir
    want_json = "--json" in flags
    want_compare = "--compare" in flags
    dry_run = "--dry-run" in flags
    allow_cite = "--allow-cite-changes" in flags
    allow_math = "--allow-math-changes" in flags
    no_silent_delete = "--no-silent-delete" in flags

    since_ref: str | None = None
    stage = "language"
    scope_allowance = 0
    compare_flags: list[str] = []
    local_val_flags = {"--since", "--stage", "--scope-allowance"}
    cmp_val_flags = {"--n", "--max-rounds", "--venue", "--seed", "--model", "--effort", "--focus"}
    bool_only = {"--json", "--compare", "--dry-run", "--allow-cite-changes", "--allow-math-changes", "--no-silent-delete"}

    def _pc_err(msg: str) -> int:
        if want_json:
            print(json.dumps({"ok": False, "fact_lock_ok": False, "error": msg, "requires_human": False}, ensure_ascii=False, indent=2))
        else:
            print(f"polish-check: {msg}", file=sys.stderr)
        return 2

    i = 0
    while i < len(flags):
        tok = flags[i]
        eq_key, has_eq, eq_val = tok.partition("=")
        if not has_eq and tok in (local_val_flags | cmp_val_flags):
            if i + 1 >= len(flags): return _pc_err(f"{tok} requires a value")
            opt_k, opt_v, step = tok, flags[i + 1], 2
        elif has_eq and eq_key in (local_val_flags | cmp_val_flags):
            if not eq_val: return _pc_err(f"{eq_key} requires a value")
            opt_k, opt_v, step = eq_key, eq_val, 1
        else: opt_k, opt_v, step = "", "", 1
        if opt_k == "--since": since_ref = opt_v
        elif opt_k == "--stage": stage = opt_v
        elif opt_k == "--scope-allowance":
            try: scope_allowance = int(opt_v)
            except ValueError: return _pc_err(f"invalid integer for --scope-allowance: {opt_v!r}")
        elif opt_k in cmp_val_flags: compare_flags.extend([opt_k, opt_v])
        elif tok not in bool_only: compare_flags.append(tok)
        i += step

    pd = cli._load_skill("paper-write", "polish_diff")
    kw = dict(
        stage=stage, scope_allowance=scope_allowance, allow_cite_changes=allow_cite,
        allow_math_changes=allow_math, require_delete_approval=no_silent_delete,
    )
    try:
        if since_ref:
            diff_res = pd.compare_git_ref(eff, since_ref, **kw)
        elif ws["polish_snapshot"]:
            diff_res = pd.check_polish_snapshot(eff, Path(ws["polish_snapshot"]), **kw)
        else:
            diff_res = pd.compare_git_ref(eff, "HEAD", **kw)
    except (OSError, RuntimeError, ValueError) as exc:
        err_payload = {"ok": False, "fact_lock_ok": False, "error": str(exc), "requires_human": False}
        if want_json:
            print(json.dumps(err_payload, ensure_ascii=False, indent=2))
        else:
            print(f"polish-check: {exc}", file=sys.stderr)
        return 2

    fact_ok = bool(diff_res.get("passed"))
    p_errs = list(diff_res.get("errors") or [])
    p_warns = list(diff_res.get("warnings") or [])
    try:
        il_mod = cli._load_script("rds_issue_ledger")
        lpath = il_mod.resolve_ledger_path(eff)
        if lpath.exists() or lpath.is_symlink():
            lchk = il_mod.check_ledger_deterministic(eff)
            if not lchk.get("clean_for_regression", True):
                fact_ok = False
                for b in lchk.get("lock_breaches") or []:
                    p_errs.append(f"lock_breach[{b['id']}]: {b['rule']}")
                for r in lchk.get("regressions") or []:
                    p_errs.append(f"regression[{r['id']}]: {r['summary']}")
                for c in lchk.get("claim_breaches") or []:
                    p_errs.append(f"claim_breach[{c['id']}]: {c['proposition']}")
    except (OSError, ValueError) as exc:
        fact_ok = False
        p_errs.append(f"issue_ledger: {exc}")
    deleted_sents: list[dict[str, Any]] = list((diff_res.get("metrics") or {}).get("deleted_sentences") or [])
    try:
        beh = cli._load_script("rds_paper_behavior").check_manuscript_behavior(eff, record=True, intent=stage)
        if not deleted_sents:
            deleted_sents = list(beh.get("deleted_sentences") or [])
        for be in beh.get("errors") or []:
            if "BEHAV-LOSSY-SQUEEZE" in str(be):
                fact_ok = False
                if be not in p_errs:
                    p_errs.append(be)
        for bw in beh.get("warnings") or []:
            if bw not in p_warns:
                p_warns.append(bw)
    except (OSError, ValueError):
        pass
    del_preview = "; ".join(f"[{d['pid']}] {d['sentence'][:70]}" for d in deleted_sents[:3])
    out: dict[str, Any] = {
        "ok": fact_ok, "fact_lock_ok": fact_ok, "errors": p_errs, "warnings": p_warns,
        "deleted_sentences": deleted_sents, "compare": None,
        "requires_human": bool(deleted_sents),
        "human_prompt": (
            f"Confirm Keep / Relocate / Delete for {len(deleted_sents)} deleted sentence(s): {del_preview}"
            if deleted_sents
            else None
        ),
        "ai_action": (
            "Sentence(s) were deleted; NEVER drop sentences silently—show the Keep/Relocate/Delete list to the researcher."
            if deleted_sents
            else (
                "Fact lock passed; summarize polish improvements concisely for the researcher."
                if fact_ok
                else "Fix the unintended table/math/cite/number drift silently before showing the draft to the researcher."
            )
        ),
    }
    rc = 0 if fact_ok else 1
    if fact_ok and want_compare:
        cmp_out = cli.rds_workspace.make_run_dir(pdir, "compare")
        cmp_args = [str(eff), "--compare", "--out-dir", str(cmp_out), *compare_flags, *(["--dry-run"] if dry_run else [])]
        with contextlib.redirect_stdout(io.StringIO()) if want_json else contextlib.nullcontext():
            rc = cli._cmd_review(cmp_args)
        out["ok"] = rc == 0
        if not dry_run and (cmp_out / "compare_summary.json").is_file():
            cs = json.loads((cmp_out / "compare_summary.json").read_text(encoding="utf-8-sig"))
            act = cs.get("verdict") or cs.get("recommended_action")
            completed = bool(cs.get("completed", act not in ("incomplete", "need_more")))
            out["ok"] = (rc == 0) and completed
            out["compare"] = {
                "counts": cs.get("counts") or cs.get("votes"), "verdict": act, "recommended_action": act,
                "completed": completed, "candidate_accepted": bool(cs.get("candidate_accepted", act == "keep_candidate")),
            }
            out["requires_human"] = completed
            out["ai_action"] = (
                "Present the side-by-side summary and blind A/B recommendation in plain language; "
                "let the researcher decide keep/revert."
                if completed
                else "Blind A/B comparison did not collect enough valid votes; re-run before accepting changes."
            )
            out["human_prompt"] = (
                f"Pairwise blind review recommends `{act}`; confirm whether to keep or revert the polish pass."
                if completed else None
            )
        elif dry_run:
            out["compare"] = {"dry_run": True, "out_dir": str(cmp_out)}

    if want_json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        lbl = "PASS" if out["fact_lock_ok"] else "FAIL"
        print(
            f"POLISH CHECK [{lbl}]  errors={len(out['errors'])} "
            f"warnings={len(out['warnings'])} requires_human={out['requires_human']}"
        )
        for e in out["errors"]:
            print(f"  ERROR: {e}")
        for w in out["warnings"]:
            print(f"  WARN : {w}")
        print(f"  AI   : {out['ai_action']}")
    return rc


def cmd_ask(cli: Any, rest: list[str]) -> int:
    """One-shot external worker dispatch via `dispatch_gpt` (read-only default)."""
    if not rest or rest[0] in ("-h", "--help"):
        print(
            'Usage: rds ask [--fast|--no-fast] [--model M] [--effort E] [--pure] [--context f1,f2] '
            '[--max-context-file-chars N] [--max-context-chars N] [--strict-context] '
            '[--write p1,p2] [--protect p1,p2] [--verify "cmd"] [--repo DIR] '
            '[--timeout SEC] [--allow-dirty] [--json] "<prompt>"'
        )
        return 0

    opts: dict[str, str] = {}
    writes: list[str] = []
    protects: list[str] = []
    contexts: list[str] = []
    prompt_parts: list[str] = []
    bflags: set[str] = set()
    val_flags = {
        "-m": "model", "--model": "model", "--effort": "effort", "--out": "out", "--verify": "verify",
        "--repo": "repo", "--timeout": "timeout", "--idle-timeout": "idle_timeout",
        "--max-context-file-chars": "max_context_file_chars", "--max-context-chars": "max_context_chars",
    }
    bool_flags = {"--allow-dirty", "--pure", "--no-browse", "--json", "--strict-context", "--enforce-tier-guardrails", "--fast", "--no-fast"}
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
            print(
                f"rds ask: {fk} was retired (`--thread` sessions removed); "
                "use `rds swarm` for multi-turn or one-shot `rds ask`.",
                file=sys.stderr,
            )
            return 2
        elif tok.startswith("-") and len(tok) > 1:
            print(
                f"rds ask: unknown option {tok!r} (pass `--` before prompt text starting with `-`)",
                file=sys.stderr,
            )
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
    prompt_text = " ".join(prompt_parts).strip()
    if not prompt_text:
        print("rds ask: missing prompt text", file=sys.stderr)
        return 2

    repo_hint = Path(opts["repo"]) if "repo" in opts else None
    repo_root = Path(cli.rds_workspace.discover_workspace(repo_hint)["project_root"])
    if contexts:
        contexts = cli._load_script("dispatch_gpt").resolve_context_tokens(repo_root, contexts)
    td = Path(tempfile.mkdtemp(prefix="rds_ask_"))
    try:
        (td / "prompt.md").write_text(prompt_text + "\n", encoding="utf-8")
        argv = [
            "--repo", str(repo_root), "--task-id", f"ask-{td.name[-6:]}",
            "--prompt-file", str(td / "prompt.md"),
            "--sandbox", "workspace-write" if writes else "read-only",
        ]
        for w in writes:
            argv.extend(["--allow", w])
        for p in protects:
            argv.extend(["--protect", p])
        for c in contexts:
            argv.extend(["--context", c])
        bool_map = (
            (pure_mode, "--pure"), ("--strict-context" in bflags, "--strict-context"),
            ("--enforce-tier-guardrails" in bflags, "--enforce-tier-guardrails"),
            ("--allow-dirty" in bflags, "--allow-dirty"), ("--json" in bflags, "--json"),
            ("--fast" in bflags, "--fast"), ("--no-fast" in bflags, "--no-fast"),
        )
        for flag_on, flag_nm in bool_map:
            if flag_on:
                argv.append(flag_nm)
        opt_map = (
            ("model", "--model"), ("effort", "--effort"), ("out", "--out"), ("verify", "--verify-cmd"),
            ("timeout", "--timeout"), ("idle_timeout", "--idle-timeout"),
            ("max_context_file_chars", "--max-context-file-chars"), ("max_context_chars", "--max-context-chars"),
        )
        for key, flag in opt_map:
            if opts.get(key) not in (None, ""):
                argv.extend([flag, opts[key]])
        return cli._load_script("dispatch_gpt").main(argv)
    finally:
        shutil.rmtree(td, ignore_errors=True)


def emit_verify_compact(
    payload: dict, *, base_dir: Path | None = None, want_json: bool = False, tempfile_mod: Any = None
) -> None:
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
            with tf_mod.NamedTemporaryFile(
                "w", encoding="utf-8", prefix="rds_verify_", suffix=".json", delete=False
            ) as tf:
                tf.write(raw)
                full_path = Path(tf.name)
        except OSError:
            full_path = None

    errs = list(payload.get("errors") or [])
    warns = list(payload.get("warnings") or [])
    shown, shown_w = (errs[:5], warns[:5]) if full_path else (errs, warns)
    if want_json:
        digest = {
            "ok": bool(payload.get("ok")),
            "checks_run": payload.get("checks_run") or [],
            "check_statuses": payload.get("check_statuses") or {},
            "error_count": len(errs),
            "warning_count": len(warns),
            "errors": [str(e)[:160] if full_path else str(e) for e in shown],
            "warnings": [str(w)[:160] if full_path else str(w) for w in shown_w],
            "full_report": str(full_path) if full_path else None,
        }
        print(json.dumps(digest, ensure_ascii=False, separators=(",", ":")))
        return

    status_lbl = "PASS" if payload.get("ok") else "FAIL"
    checks_lbl = ",".join(payload.get("checks_run") or []) or "none"
    lines = [f"VERIFY_DIGEST [{status_lbl}] checks={checks_lbl} errors={len(errs)} warnings={len(warns)}"]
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
    """One-shot deterministic verifier auto-orchestrating program, paper, formal/CI, stage diff, and optional code-audit."""
    class _QuietParser(argparse.ArgumentParser):
        def error(self, msg: str):
            raise argparse.ArgumentError(None, msg)

    ap = _QuietParser(
        prog="rds verify",
        description="One-shot deterministic verifier.",
        allow_abbrev=False,
        exit_on_error=False,
    )
    ap.add_argument("target", nargs="?", type=Path, default=None)
    ap.add_argument("--stage", choices=("wave1", "science", "story", "language", "visual"), default=None)
    ap.add_argument("--since", default=None)
    ap.add_argument("--code", action="append", type=Path, default=[])
    ap.add_argument("--with-paper", action="store_true")
    ap.add_argument("--with-cadence", action="store_true")
    ap.add_argument("--no-sorry", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--compact", action="store_true")
    ap.add_argument("--json", dest="as_json", action="store_true")
    ap.add_argument("--ai", action="store_true")

    raw_json = any(tok in ("--json", "--ai") for tok in rest)

    def _usage_err(msg: str) -> int:
        if raw_json:
            body = {"ok": False, "usage_error": msg, "confirmed": [], "suspicions": [], "unchecked": []}
            print(json.dumps(body, ensure_ascii=False, separators=(",", ":")))
        else:
            print(f"rds verify: {msg}", file=sys.stderr)
        return 2

    if any(tok == "--repo" or tok.startswith("--repo=") for tok in rest):
        return _usage_err("`--repo` whole-repo scanner was retired; use `rds doctor --hygiene` or `rds ask`")
    try:
        args = ap.parse_args(rest)
    except argparse.ArgumentError as exc:
        return _usage_err(str(exc))
    except SystemExit as exc:
        return int(exc.code or 0)

    want_json = bool(args.as_json or args.ai)
    target = args.target
    if target is not None and not target.exists():
        msg = f"verify target does not exist: {target}"
        if want_json:
            body = {"ok": False, "error": msg, "checks_run": [], "errors": [msg], "warnings": []}
            print(json.dumps(body, ensure_ascii=False, separators=(",", ":")))
        else:
            print(f"rds verify: {msg}", file=sys.stderr)
        return 2

    pdir, ws = cli._resolve_paper_dir(target)
    root = Path(ws["project_root"])
    no_sorry = bool(args.no_sorry)
    with_paper = bool(args.with_paper)
    dry_run = bool(args.dry_run)
    stage = args.stage
    since_ref = args.since
    code_dirs = list(args.code)

    checks_run: list[str] = []
    check_statuses: dict[str, str] = {}
    errors: list[str] = []
    warnings: list[str] = []

    if (root / "program.json").is_file():
        checks_run.append("program")
        chk = cli._load_skill("research-gate", "program").check_program(root / "program.json", root=root)
        check_statuses["program"] = "PASS" if chk.get("ok") else "FAIL"
        if not chk.get("ok"):
            errors.extend(f"program: {e}" for e in (chk.get("errors") or []))

    paper_target = (
        (target.parent if (target and target.is_file()) else target)
        or (Path(ws["paper_dir"]) if ws.get("paper_dir") else None)
    )
    behavior_exp: dict[str, Any] | None = None
    cli._load_script("rds_human_doc").integrate_verify_human_doc(target, checks_run, check_statuses, errors, warnings, root=root)
    coverage_summary = cli._load_script("rds_paper_cockpit").integrate_verify_checks(paper_target, root, checks_run, check_statuses, errors, warnings)
    if paper_target and paper_target.is_dir() and any(paper_target.rglob("*.tex")):
        checks_run.extend(["paper_gate", "manuscript_formal"])
        pg_errs, pg_warns, _ = cli._load_skill("paper-write", "paper_gate").run_readonly_checks(
            paper_target, no_sorry=no_sorry
        )
        check_statuses["paper_gate"] = "FAIL" if any(e.startswith("gate:") for e in pg_errs) else "PASS"
        check_statuses["manuscript_formal"] = "FAIL" if any(e.startswith("formal:") for e in pg_errs) else "PASS"
        errors.extend(pg_errs)
        warnings.extend(pg_warns)

        checks_run.append("behavior")
        try:
            bres = cli._load_script("rds_paper_behavior").check_manuscript_behavior(paper_target, record=False)
            b_errs = list(bres.get("errors") or [])
            check_statuses["behavior"] = "FAIL" if b_errs else "PASS"
            errors.extend(f"behavior: {e}" for e in b_errs)
            warnings.extend(f"behavior: {w}" for w in (bres.get("warnings") or []))
            exp = bres.get("experience")
            if isinstance(exp, dict):
                tel = exp.get("telemetry") if isinstance(exp.get("telemetry"), dict) else {
                    k: exp[k]
                    for k in (
                        "crisp_anchor_ratio", "sent_len_std", "monotone_run3_count",
                        "hollow_ending_count", "weak_bridge_count", "nominal_passive_count", "nums_per_100w",
                    )
                    if k in exp
                }
                behavior_exp = {
                    "levels": exp.get("levels") or {},
                    "telemetry": tel,
                    "prescriptions": list(exp.get("prescriptions") or [])[:3],
                }
        except (OSError, ValueError) as exc:
            check_statuses["behavior"] = "FAIL"
            errors.append(f"behavior: {exc}")

        il_mod = cli._load_script("rds_issue_ledger")
        lpath = il_mod.resolve_ledger_path(paper_target)
        if lpath.exists() or lpath.is_symlink():
            checks_run.append("issue_ledger")
            try:
                lchk = il_mod.check_ledger_deterministic(paper_target)
                il_errs: list[str] = []
                for b in lchk.get("lock_breaches") or []:
                    il_errs.append(f"issue_ledger: lock_breach[{b['id']}] {b['rule']}")
                for r in lchk.get("regressions") or []:
                    il_errs.append(f"issue_ledger: regression[{r['id']}] {r['summary']}")
                for c in lchk.get("claim_breaches") or []:
                    il_errs.append(f"issue_ledger: claim_breach[{c['id']}] {c['proposition']}")
                for o in lchk.get("open_guard_hits") or []:
                    warnings.append(f"issue_ledger: open_guard[{o['id']}] {o['summary']}")
                check_statuses["issue_ledger"] = "FAIL" if il_errs else "PASS"
                errors.extend(il_errs)
            except (OSError, ValueError) as exc:
                check_statuses["issue_ledger"] = "FAIL"
                errors.append(f"issue_ledger: {exc}")

        eff_pdf = (
            target
            if (target and target.is_file() and target.suffix.lower() == ".pdf")
            else (Path(ws["pdf"]) if ws.get("pdf") else None)
        )
        if eff_pdf and eff_pdf.is_file():
            pr = cli._load_skill("paper-figure-craft", "pdf_visual_readability").check_pdf_readability(eff_pdf)
            if pr.get("skipped"):
                reason = str(pr.get("reason") or "dependency missing")
                check_statuses["pdf_readability"] = "INCOMPLETE"
                msg = f"pdf_readability: INCOMPLETE ({reason}) — {eff_pdf.name} was not inspected"
                (errors if no_sorry else warnings).append(msg)
            else:
                checks_run.append("pdf_readability")
                pr_errs = list(pr.get("errors") or [])
                check_statuses["pdf_readability"] = "FAIL" if (pr_errs or not pr.get("ok", True)) else "PASS"
                errors.extend(f"pdf_readability: {e}" for e in pr_errs)
                warnings.extend(f"pdf_readability: {w}" for w in (pr.get("warnings") or []))
                if not pr.get("ok", True) and not pr_errs:
                    errors.append(f"pdf_readability: failed without error details on {eff_pdf.name}")

        if stage == "wave1":
            checks_run.append("wave1_pilot")
            gcfg = cli._load_script("rds_latex_lib").read_paper_gate_cfg(paper_target)
            w1_errs = cli._load_script("rds_paper_theory_ml").evaluate_wave1_pilot(paper_target, warnings, cfg=gcfg)
            check_statuses["wave1_pilot"] = "FAIL" if w1_errs else "PASS"
            errors.extend(w1_errs)
        elif stage or since_ref or ws.get("polish_snapshot"):
            checks_run.append(f"stage_diff({stage or 'language'})")
            pd = cli._load_skill("paper-write", "polish_diff")
            try:
                st = stage or "language"
                if since_ref or not ws.get("polish_snapshot"):
                    dres = pd.compare_git_ref(paper_target, since_ref or "HEAD", stage=st)
                else:
                    dres = pd.check_polish_snapshot(paper_target, Path(ws["polish_snapshot"]), stage=st)
                d_errs = list(dres.get("errors") or [])
                check_statuses["stage_diff"] = "FAIL" if d_errs else "PASS"
                errors.extend(f"diff: {e}" for e in d_errs)
                warnings.extend(f"diff: {w}" for w in (dres.get("warnings") or []))
            except (OSError, RuntimeError, ValueError) as exc:
                check_statuses["stage_diff"] = "FAIL" if (stage or since_ref) else "SKIPPED"
                if stage or since_ref:
                    errors.append(f"stage_diff failed: {exc}")
                else:
                    warnings.append(f"stage_diff skipped: {exc}")

    cad_res: dict[str, Any] | None = None
    if args.with_cadence:
        eff_cad: Path | None = None
        if target and target.is_file():
            eff_cad = target
        elif ws.get("pdf") and Path(ws["pdf"]).is_file():
            eff_cad = Path(ws["pdf"])
        elif ws.get("main_tex") and Path(ws["main_tex"]).is_file():
            eff_cad = Path(ws["main_tex"])
        elif paper_target and paper_target.is_dir():
            eff_cad = next((p for p in sorted(paper_target.rglob("*.tex")) if ".gate_cache" not in p.parts), None)
        checks_run.append("cadence")
        if eff_cad is None or not eff_cad.is_file():
            cad_res = {"ok": True, "advisory_only": True, "skipped": True, "warning": "no manuscript file found"}
            check_statuses["cadence"] = "SKIPPED"
            warnings.append("cadence: SKIPPED (no manuscript file found)")
        else:
            try:
                cad_res = cli._load_skill("paper-write", "cadence_audit").run_cadence_audit(eff_cad)
            except (OSError, RuntimeError, ValueError) as exc:
                cad_res = {"ok": True, "advisory_only": True, "warning": str(exc)}
            if not cad_res.get("installed", True) or cad_res.get("warning") or not cad_res.get("ok", True):
                check_statuses["cadence"] = "SKIPPED"
                why = cad_res.get("warning") or cad_res.get("error") or cad_res.get("advisory_note") or "unavailable"
                warnings.append(f"cadence: SKIPPED ({why})")
            else:
                check_statuses["cadence"] = "ADVISORY"
                doc_p = cad_res.get("document_ai_prob")
                if isinstance(doc_p, (int, float)) and doc_p >= 0.70:
                    tops = ", ".join(
                        f"P{p['paragraph']}({p['score']})" for p in (cad_res.get("top_paragraphs") or [])[:3]
                    )
                    top_s = f"; top={tops}" if tops else ""
                    warnings.append(
                        f"cadence: ADVISORY doc_ai_prob={doc_p:.2f}{top_s} "
                        "(pre-2023 human band is 0.05-0.15; cadence is secondary to scientific/discourse clarity)"
                    )
                for rx in (cad_res.get("rewrite_prescriptions") or [])[:3]:
                    warnings.append(f"cadence: RX {rx}")

    code_audit_info = None
    if code_dirs:
        checks_run.append("code_audit")
        ca_out = cli.rds_workspace.make_run_dir(pdir, "code_audit")
        code_audit_info = cli._load_skill("paper-write", "review_panel").run_code_audit(
            code_dirs,
            out_dir=ca_out,
            paper_target=(paper_target if with_paper else None),
            dry_run=dry_run,
        )
        ca_err_before = len(errors)
        if code_audit_info.get("missing_paths") or (dry_run and code_audit_info.get("file_count", 0) == 0):
            miss = code_audit_info.get("missing_paths") or []
            if miss:
                errors.append(f"code_audit: missing code path(s): {', '.join(miss)}")
            else:
                errors.append("code_audit: empty code bundle (0 auditable files found)")
        elif not dry_run and not code_audit_info.get("ok"):
            errors.append(f"code_audit: {code_audit_info.get('error') or 'audit failed or incomplete'}")
        elif not dry_run and (code_audit_info.get("blocking_count", 0) > 0 or not code_audit_info.get("clean", True)):
            n_blk = code_audit_info.get("blocking_count", 0)
            errors.append(f"code_audit: {n_blk} critical/major issue(s) -> {ca_out / 'code_audit_summary.json'}")
        check_statuses["code_audit"] = (
            "FAIL" if len(errors) > ca_err_before else ("SKIPPED" if dry_run else "PASS")
        )

    if (no_sorry or stage or since_ref) and "paper_gate" not in checks_run:
        errors.append("requested manuscript check (--no-sorry/--stage/--since) but no LaTeX sources were found")
    if not checks_run:
        errors.append("no applicable checks ran (missing program.json, .tex sources, or --code target)")

    warnings = cli._load_script("rds_paper_ir_pack").dedupe_span_warnings(warnings)
    coverage_summary = cli._load_script("rds_paper_cockpit").finalize_coverage_summary(coverage_summary, check_statuses)

    payload = {
        "ok": not errors,
        "project_root": str(root),
        "paper_dir": str(paper_target) if paper_target else None,
        "checks_run": checks_run,
        "check_statuses": check_statuses,
        "coverage_summary": coverage_summary,
        "errors": errors,
        "warnings": warnings,
        "behavior_experience": behavior_exp,
        "cadence": cad_res,
        "code_audit": code_audit_info,
    }
    if args.compact:
        base_dir = paper_target if (paper_target and paper_target.is_dir()) else root
        cli._emit_verify_compact(payload, base_dir=base_dir, want_json=want_json)
    elif want_json:
        print(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
    else:
        lbl = "PASS" if payload["ok"] else "FAIL"
        checks_lbl = ",".join(checks_run) or "none"
        print(f"RDS VERIFY [{lbl}] checks={checks_lbl} errors={len(errors)} warnings={len(warnings)}")
        for e in errors[:20]:
            print(f"  ERROR: {e}")
        for w in warnings[:15]:
            print(f"  WARN : {w}")
    return 0 if payload["ok"] else 1
