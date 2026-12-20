"""Unified zero-friction research cockpit CLI (`rds`).

Auto-discovers the active project, paper directory, main .tex, .bib, and cache paths
so researchers and agents can drive the full research-to-paper loop with short verbs.
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import rds_workspace  # noqa: E402

USAGE = """Usage: rds <command> [args...]

Core 6 Verbs (Obelisk-style low-friction entry; start here):
  status [dir] [--ai|--json]          10-second Decision Card pulse: GOAL/program/stall/frontier & next step
  frontier <align|check|scan|add|…>   External frontier brain (standing-on-shoulders align, scan, anti-reinvention check)
  ask / peer / flow / swarm           Worker (`rds ask`), peer (`rds peer` / `peer-mcp`), flow (`rds flow`), or swarm (`rds swarm`)
  verify [target|--repo DIR] [flags]  One-shot deterministic audit (manuscript + --code + --repo whole-repo scan & --pack)
  review [target] [flags]             Isolated blind review (`--mode pitch|review|freeze|closeread|advisor|code-audit|challenge`, `--compare`, `--blank`)
  ops <subcmd> [args...]              Grouped infra/ops entry (`install-cli`, `resources`, `colab`, `hub`, `quota`, `doctor`, `sync`, …)

Direct Specialist & Ops Aliases (100% backward compatible):
  Paper    : paper-audit | pitch | brief | polish-start | polish-check | polish-done | gate | typeset | fig | bib | cadence | bilingual | revision-pdf | plain
  Research : program | formal | efficiency | probe | timeline | eta | resources | taste | kb | recall | session | handoff
  Infra    : colab | quota | proxy | hub | migrate | share | setup | env | init | doctor | check | probe-harnesses | sync
"""

OPS_SUBCOMMANDS = frozenset({
    "install-cli", "resources", "colab", "hub", "quota", "proxy", "sync",
    "doctor", "setup", "env", "init", "check", "migrate", "share",
    "eta", "kb", "recall", "session", "handoff", "timeline", "taste",
    "flow", "program", "probe", "formal", "efficiency", "probe-harnesses",
})


def _load_path(mod_name: str, path: Path):
    parent = str(path.parent)
    if parent not in sys.path: sys.path.insert(0, parent)
    spec = importlib.util.spec_from_file_location(mod_name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


def _load_script(stem: str): return _load_path(f"rds_{stem}", SCRIPTS_DIR / f"{stem}.py")
def _load_skill(skill: str, script: str): return _load_path(f"rds_{skill.replace('-', '_')}_{script}", REPO_ROOT / "skills" / skill / "scripts" / f"{script}.py")
def _is_help(rest: list[str]) -> bool: return bool(rest) and any(tok in ("-h", "--help") for tok in rest)


def _run_argv_main(mod, prog: str, argv: list[str]) -> int:
    old = sys.argv
    try:
        sys.argv = [prog, *argv]
        return int(mod.main() or 0)
    except SystemExit as exc: return int(exc.code or 0)
    finally: sys.argv = old


def _pop_target(rest: list[str]) -> tuple[Path | None, list[str]]:
    if rest and not rest[0].startswith("-") and Path(rest[0]).exists(): return Path(rest[0]), rest[1:]
    return None, list(rest)


def _resolve_paper_dir(target: Path | None) -> tuple[Path, dict]:
    ws = rds_workspace.discover_workspace(target)
    pdir = Path(ws["paper_dir"]) if ws["paper_dir"] else (target.resolve() if (target and target.is_dir()) else Path(ws["project_root"]))
    return pdir, ws


def _cmd_pitch(rest: list[str]) -> int:
    target, flags = _pop_target(rest)
    pdir, ws = _resolve_paper_dir(target)
    eff = target if (target and target.is_file()) else (Path(ws["main_tex"]) if ws["main_tex"] else pdir)
    argv = [str(eff), "--mode", "pitch"]
    if "--out-dir" not in flags:
        argv.extend(["--out-dir", str(rds_workspace.make_run_dir(pdir, "pitch"))])
    return _load_skill("paper-write", "review_panel").main([*argv, *flags])


def _cmd_review(rest: list[str]) -> int:
    _ext_modes = {"challenge": "rds_cold_read", "advisor": "rds_paper_advisor"}
    if len([t for t in rest if t == "--mode" or t.startswith("--mode=")]) == 1:
        for _i, _t in enumerate(rest):
            _mv = _t.split("=", 1)[1] if _t.startswith("--mode=") else (rest[_i + 1] if _t == "--mode" and _i + 1 < len(rest) else "")
            if _mv in _ext_modes: return _load_script(_ext_modes[_mv]).main(rest[:_i] + rest[_i + (1 if "=" in _t else 2):])
    if _is_help(rest):
        return _load_skill("paper-write", "review_panel").main(["--help"])
    target, flags = _pop_target(rest)
    pdir, ws = _resolve_paper_dir(target)
    pdir_res = pdir.resolve()
    def _safe_p(raw: object, suf: str) -> Path | None:
        if not isinstance(raw, (str, Path)) or not str(raw).strip(): return None
        try: c = (pdir_res / str(raw).strip()).resolve()
        except OSError: return None
        return c if (c.is_file() and c.suffix.lower() == suf and c.is_relative_to(pdir_res)) else None
    gcfg = rds_workspace._read_json_safe(Path(ws["gate_cfg"]) if ws.get("gate_cfg") else (pdir / "paper_gate.json")) or {}
    main_tex = _safe_p(gcfg.get("main_tex") or gcfg.get("main"), ".tex") or _safe_p(ws.get("main_tex"), ".tex")
    eff = target if (target and target.is_file()) else (main_tex or (pdir if any(pdir.glob("*.tex")) else (_safe_p(ws.get("pdf"), ".pdf") or pdir)))
    norm: list[str] = []
    want_blank = skip_pitch = False
    tmp_snap_tex: Path | None = None
    i = 0
    while i < len(flags):
        tok = flags[i]
        if tok == "--blank": want_blank = True; norm.append("--blank-bundle")
        elif tok == "--skip-pitch": skip_pitch = True; norm.append(tok)
        elif tok == "--cross": norm.append("--cross-family")
        elif tok == "--compare":
            if i + 1 < len(flags) and not flags[i + 1].startswith("-"): norm.extend(["--compare", flags[i + 1]]); i += 1
            else:
                snap_p = Path(ws["polish_snapshot"]) if ws["polish_snapshot"] else None
                if snap_p is None or not snap_p.is_file():
                    print("rds review --compare: pass <prev_target> or run `rds polish-start` before polishing.", file=sys.stderr); return 2
                snap = json.loads(snap_p.read_text(encoding="utf-8-sig"))
                tmp_snap_tex = Path(tempfile.mkdtemp(prefix="rds_cmp_base_")) / "baseline_snapshot.tex"
                tmp_snap_tex.write_text(str(snap.get("raw_text") or ""), encoding="utf-8")
                norm.extend(["--compare", str(tmp_snap_tex)])
        else: norm.append(tok)
        i += 1
    mode_toks = [t for t in norm if t == "--mode" or t.startswith("--mode=")]
    if len(mode_toks) > 1:
        print("rds review: duplicate --mode flag is not allowed.", file=sys.stderr); return 2
    eff_mode = (mode_toks[0].split("=", 1)[1] if (mode_toks and "=" in mode_toks[0]) else (norm[norm.index("--mode") + 1] if ("--mode" in norm and norm.index("--mode") + 1 < len(norm)) else "review"))
    is_full_gate2 = (eff_mode in ("review", "freeze")) and not (want_blank or "--compare" in norm or "--dry-run" in norm or "--prepare-only" in norm)
    if is_full_gate2 and not skip_pitch:
        pitch_p = Path(ws["latest_pitch"]) if ws.get("latest_pitch") else None
        p_raw = rds_workspace._read_json_safe(pitch_p) if pitch_p else None
        p_inner = p_raw.get("pitch") if isinstance(p_raw, dict) else None
        if not (isinstance(p_raw, dict) and p_raw.get("ok") is not False and isinstance(p_inner, dict) and p_inner.get("ready_to_draft") is True):
            print("NOTE (Stage 0 advisory): no ready_to_draft pitch receipt found; consider running `rds pitch` on a 1-page blueprint first.", file=sys.stderr)
    argv = [str(eff), *norm]
    has_pdf_flag = any(t == "--pdf" or t.startswith("--pdf=") for t in norm)
    cfg_pdf = _safe_p(gcfg.get("pdf"), ".pdf") if (main_tex and eff.resolve() == main_tex) else None
    cand_pdf = (cfg_pdf or (eff.with_suffix(".pdf") if eff.with_suffix(".pdf").is_file() else None)) if eff.suffix.lower() == ".tex" else _safe_p(ws.get("pdf"), ".pdf")
    if cand_pdf and cand_pdf.is_file() and eff.suffix.lower() != ".pdf" and not has_pdf_flag and (want_blank or eff_mode in ("review", "freeze", "closeread")):
        argv.extend(["--pdf", str(cand_pdf)])
    if not want_blank and "--out-dir" not in norm:
        argv.extend(["--out-dir", str(rds_workspace.make_run_dir(pdir, "compare" if "--compare" in norm else ("closeread" if eff_mode == "closeread" else "review")))])
    try: return _load_skill("paper-write", "review_panel").main(argv)
    finally:
        if tmp_snap_tex is not None: shutil.rmtree(tmp_snap_tex.parent, ignore_errors=True)


def _cmd_polish_start(rest: list[str]) -> int:
    if _is_help(rest):
        print("Usage: rds polish-start [target] [--allow-with-evidence-blockers]")
        return 0
    target, flags = _pop_target(rest)
    allow_ev = "--allow-with-evidence-blockers" in flags
    clean_flags = [f for f in flags if f != "--allow-with-evidence-blockers"]
    pdir, ws = _resolve_paper_dir(target)
    if not allow_ev and ws.get("latest_panel"):
        try:
            tri = json.loads(Path(ws["latest_panel"]).read_text(encoding="utf-8-sig")).get("triage")
        except (OSError, ValueError, AttributeError):
            tri = None
        if isinstance(tri, dict) and tri.get("recommended_gate") == "return_to_experiment_loop":
            n_ev = len(tri.get("evidence_blockers") or [])
            print(f"GATE 2 BLOCK: latest review has {n_ev} open [EVIDENCE] blocker(s) (`return_to_experiment_loop`). Resolve experiments first or pass `--allow-with-evidence-blockers`.", file=sys.stderr)
            return 2
    eff = target if (target and target.is_file()) else pdir
    return _load_skill("paper-write", "polish_diff").main([str(eff), "--snapshot", str(pdir / ".gate_cache" / "polish_snapshot.json"), *clean_flags])


def _cmd_polish_done(rest: list[str]) -> int:
    if _is_help(rest): print("Usage: rds polish-done [target]  (clears active .gate_cache/polish_snapshot.json)"); return 0
    target, _ = _pop_target(rest)
    snap = _resolve_paper_dir(target)[0] / ".gate_cache" / "polish_snapshot.json"
    if snap.is_file(): snap.unlink()
    print(f"POLISH SNAPSHOT CLEARED -> {snap}" if not snap.exists() else f"No active polish snapshot under {snap.parents[1]}")
    return 0


def _cmd_polish_check(rest: list[str]) -> int:
    """Single-call AI post-polish verifier: fact-lock diff + optional blind A/B compare."""
    if _is_help(rest):
        print("Usage: rds polish-check [target] [--stage science|story|language|visual] [--since REF] [--compare] [--dry-run] [--json]")
        return 0
    target, flags = _pop_target(rest)
    pdir, ws = _resolve_paper_dir(target)
    eff = target if (target and target.is_file()) else pdir
    want_json, want_compare, dry_run = "--json" in flags, "--compare" in flags, "--dry-run" in flags
    allow_cite, allow_math = "--allow-cite-changes" in flags, "--allow-math-changes" in flags
    since_ref, stage, scope_allowance, compare_flags = None, "language", 0, []
    i = 0
    while i < len(flags):
        tok = flags[i]
        if tok in ("--since", "--stage", "--scope-allowance") and i + 1 < len(flags):
            if tok == "--since": since_ref = flags[i + 1]
            elif tok == "--stage": stage = flags[i + 1]
            else: scope_allowance = int(flags[i + 1])
            i += 2
        elif tok in ("--n", "--max-rounds", "--venue", "--seed", "--model", "--effort", "--focus") and i + 1 < len(flags):
            compare_flags.extend([tok, flags[i + 1]]); i += 2
        elif tok in ("--json", "--compare", "--dry-run", "--allow-cite-changes", "--allow-math-changes"):
            i += 1
        else:
            compare_flags.append(tok); i += 1

    pd = _load_skill("paper-write", "polish_diff")
    kw = dict(stage=stage, scope_allowance=scope_allowance, allow_cite_changes=allow_cite, allow_math_changes=allow_math)
    try:
        if since_ref:
            diff_res = pd.compare_git_ref(eff, since_ref, **kw)
        elif ws["polish_snapshot"]:
            diff_res = pd.check_polish_snapshot(eff, Path(ws["polish_snapshot"]), **kw)
        else:
            diff_res = pd.compare_git_ref(eff, "HEAD", **kw)
    except (OSError, RuntimeError, ValueError) as exc:
        err_payload = {"ok": False, "fact_lock_ok": False, "error": str(exc), "requires_human": False}
        print(json.dumps(err_payload, ensure_ascii=False, indent=2) if want_json else f"polish-check: {exc}", file=sys.stderr if not want_json else sys.stdout)
        return 2

    fact_ok = bool(diff_res.get("passed"))
    out: dict = {
        "ok": fact_ok, "fact_lock_ok": fact_ok, "errors": diff_res.get("errors") or [], "warnings": diff_res.get("warnings") or [],
        "compare": None, "requires_human": False, "human_prompt": None,
        "ai_action": "Fact lock passed; summarize polish improvements concisely for the researcher." if fact_ok else "Fix the unintended table/math/cite/number drift silently before showing the draft to the researcher.",
    }
    rc = 0 if fact_ok else 1

    if fact_ok and want_compare:
        import contextlib, io
        cmp_out = rds_workspace.make_run_dir(pdir, "compare")
        cmp_args = [str(eff), "--compare", "--out-dir", str(cmp_out), *compare_flags, *(["--dry-run"] if dry_run else [])]
        with (contextlib.redirect_stdout(io.StringIO()) if want_json else contextlib.nullcontext()):
            rc = _cmd_review(cmp_args)
        out["ok"] = rc == 0
        if not dry_run and (cmp_out / "compare_summary.json").is_file():
            cs = json.loads((cmp_out / "compare_summary.json").read_text(encoding="utf-8-sig"))
            act = cs.get("verdict") or cs.get("recommended_action")
            completed = bool(cs.get("completed", act not in ("incomplete", "need_more")))
            cand_acc = bool(cs.get("candidate_accepted", act == "keep_candidate"))
            out["ok"] = (rc == 0) and completed
            out["compare"] = {"counts": cs.get("counts") or cs.get("votes"), "verdict": act, "recommended_action": act, "completed": completed, "candidate_accepted": cand_acc}
            out["requires_human"] = completed
            out["ai_action"] = "Present the side-by-side summary and blind A/B recommendation in plain language; let the researcher decide keep/revert." if completed else "Blind A/B comparison did not collect enough valid votes; re-run before accepting changes."
            out["human_prompt"] = f"Pairwise blind review recommends `{act}`; confirm whether to keep or revert the polish pass." if completed else None
        elif dry_run:
            out["compare"] = {"dry_run": True, "out_dir": str(cmp_out)}

    if want_json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print(f"POLISH CHECK [{'PASS' if out['fact_lock_ok'] else 'FAIL'}]  errors={len(out['errors'])} warnings={len(out['warnings'])} requires_human={out['requires_human']}")
        for e in out["errors"]:
            print(f"  ERROR: {e}")
        for w in out["warnings"]:
            print(f"  WARN : {w}")
        print(f"  AI   : {out['ai_action']}")
    return rc


def _cmd_gate(rest: list[str]) -> int:
    target, flags = _pop_target(rest)
    pdir, ws = _resolve_paper_dir(target)
    eff = target if (target and target.is_file()) else pdir
    if "--polish" in flags:
        idx = flags.index("--polish")
        has_ref = (idx + 1 < len(flags)) and not flags[idx + 1].startswith("-")
        extra = flags[:idx] + flags[idx + (2 if has_ref else 1):]
        pd = _load_skill("paper-write", "polish_diff")
        if has_ref:
            return pd.main([str(eff), "--since", flags[idx + 1], *extra])
        if ws["polish_snapshot"]:
            return pd.main([str(eff), "--check-snapshot", ws["polish_snapshot"], *extra])
        return pd.main([str(eff), "--since", "HEAD", *extra])
    argv = [str(eff), *([] if any(f in flags for f in ("--milestone", "--polish-diff", "--check-bundle")) else ["--milestone"]), *flags]
    return _run_argv_main(_load_skill("paper-write", "paper_gate"), "paper_gate.py", argv)


def _cmd_typeset(rest: list[str]) -> int:
    target, flags = _pop_target(rest)
    pdir, ws = _resolve_paper_dir(target)
    eff = target if (target and target.is_file()) else (Path(ws["main_tex"]) if ws["main_tex"] else pdir)
    snap = str(pdir / ".gate_cache" / "prose_snapshot.json")
    flag_map = {"--snapshot": ["--snapshot-prose", snap], "--verify": ["--verify-prose", snap], "--render": ["--render-annotated"]}
    norm = [item for tok in flags for item in flag_map.get(tok, [tok])]
    return _load_skill("latex-typeset", "layout_audit").main([str(eff), *norm])


def _cmd_cadence(rest: list[str]) -> int:
    target, flags = _pop_target(rest)
    pdir, ws = _resolve_paper_dir(target)
    eff = target if (target and target.is_file()) else (Path(ws["pdf"]) if ws["pdf"] else (Path(ws["main_tex"]) if ws["main_tex"] else pdir))
    return _load_skill("paper-write", "cadence_audit").main([str(eff), *flags])


def _cmd_fig(rest: list[str]) -> int:
    if not rest or rest[0] in ("-h", "--help"):
        print("Usage: rds fig <audit|compose|set|readability|html|tikz> [args...]")
        return 0
    sub, tail = rest[0].lower(), rest[1:]
    main_subs = {"audit": "audit_figure_taste", "compose": "compose_hybrid_figure", "readability": "pdf_visual_readability", "html": "render_html_svg"}
    if sub == "set":
        has_out = any(t in ("--contact-sheet", "--out") or t.startswith(("--contact-sheet=", "--out=")) for t in tail)
        args = list(tail) if (_is_help(tail) or has_out) else [*tail, "--contact-sheet", "contact_sheet.png"]
        return _load_skill("paper-figure-craft", "audit_figure_taste").main(args)
    if sub == "tikz":
        return _run_argv_main(_load_skill("paper-figure-craft", "render_tikz"), "render_tikz.py", tail)
    if sub in main_subs:
        return _load_skill("paper-figure-craft", main_subs[sub]).main(tail)
    print(f"rds fig: unknown subcommand {sub!r} (expected audit, compose, set, readability, html, or tikz)", file=sys.stderr)
    return 2


def _cmd_bib(rest: list[str]) -> int:
    if _is_help(rest):
        return _load_skill("paper-write", "verify_bib").main(["--help"])
    target, flags = _pop_target(rest)
    _, ws = _resolve_paper_dir(target)
    bib = target or (Path(ws["bib"]) if ws["bib"] else None)
    if bib is None:
        print("rds bib: no .bib file found; pass path explicitly.", file=sys.stderr)
        return 2
    want_dblp = "--fix-dblp" in flags
    norm = [{"--fix-dblp": "--format-dblp", "--offline": "--no-verify"}.get(tok, tok) for tok in flags]
    if want_dblp and "--out" not in norm:
        norm.extend(["--out", str(bib.with_name(f"{bib.stem}_dblp.bib"))])
    return _load_skill("paper-write", "verify_bib").main([str(bib), *norm])


def _cmd_kb(rest: list[str]) -> int:
    if not rest or rest[0] in ("-h", "--help"):
        print("Usage: rds kb <query> [extra knowledge.py search flags]")
        return 0
    root = Path(rds_workspace.discover_workspace()["project_root"])
    brief_p = root / ".agents" / "brief.json"
    kb_files: list[str] = []
    if brief_p.is_file():
        try:
            kb_files = [str(c) for raw in (json.loads(brief_p.read_text(encoding="utf-8-sig")).get("knowledge") or []) for c in [Path(raw) if Path(raw).is_absolute() else (root / raw)] if c.is_file()]
        except (OSError, ValueError):
            pass
    if not kb_files:
        kb_files = [str(p) for p in _load_script("rds_taste").discover_kb_files(project_root=root)]
    if not kb_files:
        print("rds kb: no knowledge JSONL paths configured in .agents/brief.json or profile vault", file=sys.stderr)
        return 2
    return _run_argv_main(_load_skill("research-gate", "knowledge"), "knowledge.py", ["search", *kb_files, "-q", rest[0], *rest[1:]])


def _cmd_sync(rest: list[str] | None = None) -> int:
    if rest and _is_help(rest): print("Usage: rds sync  (auto-upgrades local profile and syncs skills across agents)"); return 0
    sync_mod = _load_script("sync_skills")
    sync_mod.auto_upgrade_local_profile()
    subprocess.run(["magpie", "library", "sync"], check=False) if shutil.which("magpie") else sync_mod.sync_copies()
    return sync_mod.main([])


def _cmd_init(rest: list[str]) -> int:
    if not rest or rest[0] in ("-h", "--help"): return _load_script("bootstrap").main(["--help"])
    return _load_script("bootstrap").main(rest if rest[0].startswith("-") else ["--init-project", rest[0], *rest[1:]])


def _cmd_ask(rest: list[str]) -> int:
    """One-shot or stateful `--thread` external peer/worker dispatch (read-only default)."""
    if not rest or rest[0] in ("-h", "--help"):
        print('Usage: rds ask [--thread ID] [--purpose discuss|challenge|independent] [--handoff M] [--model M] [--pure] [--context f1,f2] [--max-context-file-chars N] [--max-context-chars N] [--strict-context] [--write p1,p2] [--verify "cmd"] [--repo DIR] [--timeout SEC] [--allow-dirty] "<prompt>"')
        return 0
    opts, writes, contexts, prompt_parts, bflags = {}, [], [], [], set()
    val_flags = {"-m": "model", "--model": "model", "--effort": "effort", "--out": "out", "--verify": "verify", "--repo": "repo", "--timeout": "timeout", "--idle-timeout": "idle_timeout", "--thread": "thread", "--purpose": "purpose", "--handoff": "handoff", "--max-turns": "max_turns", "--max-context-file-chars": "max_context_file_chars", "--max-context-chars": "max_context_chars"}
    bool_flags = {"--allow-dirty", "--pure", "--no-browse", "--async", "--json", "--strict-context"}
    all_flags = set(val_flags) | bool_flags | {"--write", "--context"}
    i = 0
    while i < len(rest):
        tok = rest[i]
        if tok in val_flags or tok in ("--write", "--context"):
            if i + 1 >= len(rest) or rest[i + 1] in all_flags: print(f"rds ask: {tok} requires a value", file=sys.stderr); return 2
            (opts.__setitem__(val_flags[tok], rest[i + 1]) if tok in val_flags else (writes.extend(p.strip() for p in rest[i + 1].split(",") if p.strip()) if tok == "--write" else contexts.append(rest[i + 1]))); i += 2
        elif tok in bool_flags: bflags.add(tok); i += 1
        else: prompt_parts.append(tok); i += 1
    allow_dirty, pure_mode, is_async, as_json, strict_context = "--allow-dirty" in bflags, bool(bflags & {"--pure", "--no-browse"}), "--async" in bflags, "--json" in bflags, "--strict-context" in bflags
    if opts.get("thread") and (strict_context or "max_context_file_chars" in opts or "max_context_chars" in opts):
        print("rds ask: --max-context-file-chars / --max-context-chars / --strict-context cannot be combined with --thread", file=sys.stderr); return 2
    if (pure_mode or opts.get("thread")) and writes:
        print("rds ask: --pure / --thread cannot be combined with --write", file=sys.stderr)
        return 2
    prompt_text = " ".join(prompt_parts).strip()
    if not prompt_text and not opts.get("handoff"):
        print("rds ask: missing prompt text", file=sys.stderr)
        return 2
    repo_root = Path(rds_workspace.discover_workspace(Path(opts["repo"]) if "repo" in opts else None)["project_root"])
    contexts = _load_script("dispatch_gpt").resolve_context_tokens(repo_root, contexts) if contexts else []
    if opts.get("thread"):
        return _load_script("rds_peer").dispatch_ask_thread(
            thread_id=opts["thread"], project_root=repo_root, question=prompt_text, model=opts.get("model", ""),
            handoff_model=opts.get("handoff", ""), purpose=opts.get("purpose", "challenge"), pure_mode=pure_mode,
            contexts=contexts, max_turns=int(opts.get("max_turns") or 4), timeout=int(opts.get("timeout") or 600),
            is_async=is_async, as_json=as_json,
        )
    if is_async:
        print("rds ask: --async requires --thread <ID>", file=sys.stderr)
        return 2
    td = Path(tempfile.mkdtemp(prefix="rds_ask_"))
    (td / "prompt.md").write_text(prompt_text + "\n", encoding="utf-8")
    argv = ["--repo", str(repo_root), "--task-id", f"ask-{td.name[-6:]}", "--prompt-file", str(td / "prompt.md"), "--sandbox", "workspace-write" if writes else "read-only"]
    argv.extend(x for w in writes for x in ("--allow", w))
    argv.extend(x for c in contexts for x in ("--context", c))
    for flag_on, flag_nm in ((pure_mode, "--pure"), (strict_context, "--strict-context"), (allow_dirty, "--allow-dirty"), (as_json, "--json")):
        if flag_on: argv.append(flag_nm)
    for k, f in (("model", "--model"), ("effort", "--effort"), ("out", "--out"), ("verify", "--verify-cmd"), ("timeout", "--timeout"), ("idle_timeout", "--idle-timeout"), ("max_context_file_chars", "--max-context-file-chars"), ("max_context_chars", "--max-context-chars")):
        if opts.get(k) not in (None, ""): argv.extend([f, opts[k]])
    try: return _load_script("dispatch_gpt").main(argv)
    finally: shutil.rmtree(td, ignore_errors=True)


def _cmd_verify(rest: list[str]) -> int:
    """Obelisk-style one-shot deterministic verifier auto-orchestrating program, paper, formal/CI, stage diff, and optional code-audit."""
    import argparse
    class _QuietParser(argparse.ArgumentParser):
        def error(self, msg: str): raise argparse.ArgumentError(None, msg)
    ap = _QuietParser(prog="rds verify", description="One-shot deterministic verifier.", allow_abbrev=False, exit_on_error=False)
    for flg, kw in (
        ("target", {"nargs": "?", "type": Path, "default": None}), ("--stage", {"choices": ("science", "story", "language", "visual"), "default": None}),
        ("--since", {"default": None}), ("--code", {"action": "append", "type": Path, "default": []}),
        ("--repo", {"action": "append", "default": []}), ("--pack", {"action": "append", "default": []}),
        ("--run-invariants", {"action": "store_true"}), ("--strict-public", {"action": "store_true"}),
        ("--with-paper", {"action": "store_true"}), ("--no-sorry", {"action": "store_true"}),
        ("--dry-run", {"action": "store_true"}), ("--compact", {"action": "store_true"}), ("--json", {"dest": "as_json", "action": "store_true"}), ("--ai", {"action": "store_true"}),
    ):
        ap.add_argument(flg, **kw)
    raw_json = any(tok in ("--json", "--ai") for tok in rest)
    def _usage_err(msg: str) -> int:
        safe_msg = _load_script("rds_repo_scrub").scrub_secrets(msg)[0]
        print(json.dumps({"ok": False, "usage_error": safe_msg, "confirmed": [], "suspicions": [], "unchecked": []}, ensure_ascii=False, separators=(",", ":")) if raw_json else f"rds verify: {safe_msg}", file=sys.stdout if raw_json else sys.stderr)
        return 2
    try: args = ap.parse_args(rest)
    except argparse.ArgumentError as exc: return _usage_err(str(exc))
    except SystemExit as exc: return int(exc.code or 0)
    want_json, target = bool(args.as_json or args.ai), args.target
    if len(args.repo) > 1 or len(args.pack) > 1: return _usage_err("duplicate --repo or --pack flag is not allowed")
    if (args.repo and not str(args.repo[0]).strip()) or (args.pack and not str(args.pack[0]).strip()): return _usage_err("--repo and --pack paths cannot be empty")
    repo_dir, pack_out = (Path(args.repo[0]) if args.repo else None), (Path(args.pack[0]) if args.pack else None)
    if (pack_out is not None or args.run_invariants or args.strict_public) and repo_dir is None: return _usage_err("--pack/--run-invariants/--strict-public require --repo <DIR>")
    if repo_dir is not None:
        if any((target is not None, args.code, args.stage is not None, args.since is not None, args.no_sorry, args.with_paper, args.dry_run)): return _usage_err("--repo cannot be combined with manuscript/code-audit flags")
        ra = _load_script("rds_repo_audit")
        rep = ra.run_repo_audit(repo_dir, pack_out=pack_out, run_invariants=bool(args.run_invariants), strict_public=bool(args.strict_public))
        return ra._emit_report(rep, want_json=want_json, compact=True)
    if target is not None and not target.exists():
        msg = _load_script("rds_repo_scrub").scrub_secrets(f"verify target does not exist: {target}")[0]
        print(json.dumps({"ok": False, "error": msg, "checks_run": [], "errors": [msg], "warnings": []}, ensure_ascii=False, separators=(",", ":")) if want_json else f"rds verify: {msg}", file=sys.stdout if want_json else sys.stderr)
        return 2
    pdir, ws = _resolve_paper_dir(target)
    root, no_sorry, with_paper, dry_run, stage, since_ref, code_dirs = Path(ws["project_root"]), bool(args.no_sorry), bool(args.with_paper), bool(args.dry_run), args.stage, args.since, list(args.code)
    checks_run, errors, warnings = [], [], []
    if (root / "program.json").is_file():
        checks_run.append("program")
        chk = _load_skill("research-gate", "program").check_program(root / "program.json", root=root)
        if not chk.get("ok"): errors.extend(f"program: {e}" for e in (chk.get("errors") or []))
    paper_target = (target.parent if (target and target.is_file()) else target) or (Path(ws["paper_dir"]) if ws.get("paper_dir") else None)
    if paper_target and paper_target.is_dir() and any(paper_target.rglob("*.tex")):
        checks_run.extend(["paper_gate", "manuscript_formal"])
        pg_errs, pg_warns, _ = _load_skill("paper-write", "paper_gate").run_readonly_checks(paper_target, no_sorry=no_sorry)
        errors.extend(pg_errs); warnings.extend(pg_warns)
        eff_pdf = target if (target and target.is_file() and target.suffix.lower() == ".pdf") else (Path(ws["pdf"]) if ws.get("pdf") else None)
        if eff_pdf and eff_pdf.is_file():
            pr = _load_skill("paper-figure-craft", "pdf_visual_readability").check_pdf_readability(eff_pdf)
            if not pr.get("skipped"):
                checks_run.append("pdf_readability")
                errors.extend(f"pdf_readability: {e}" for e in (pr.get("errors") or []))
                warnings.extend(f"pdf_readability: {w}" for w in (pr.get("warnings") or []))
        if stage or since_ref or ws.get("polish_snapshot"):
            checks_run.append(f"stage_diff({stage or 'language'})")
            pd = _load_skill("paper-write", "polish_diff")
            try:
                st = stage or "language"
                dres = pd.compare_git_ref(paper_target, since_ref or "HEAD", stage=st) if (since_ref or not ws.get("polish_snapshot")) else pd.check_polish_snapshot(paper_target, Path(ws["polish_snapshot"]), stage=st)
                errors.extend(f"diff: {e}" for e in (dres.get("errors") or []))
                warnings.extend(f"diff: {w}" for w in (dres.get("warnings") or []))
            except (OSError, RuntimeError, ValueError) as exc:
                (errors if (stage or since_ref) else warnings).append(f"stage_diff failed: {exc}" if (stage or since_ref) else f"stage_diff skipped: {exc}")

    code_audit_info = None
    if code_dirs:
        checks_run.append("code_audit")
        ca_out = rds_workspace.make_run_dir(pdir, "code_audit")
        code_audit_info = _load_skill("paper-write", "review_panel").run_code_audit(
            code_dirs, out_dir=ca_out, paper_target=(paper_target if with_paper else None), dry_run=dry_run,
        )
        if code_audit_info.get("missing_paths") or (dry_run and code_audit_info.get("file_count", 0) == 0):
            miss = code_audit_info.get("missing_paths") or []
            errors.append(f"code_audit: missing code path(s): {', '.join(miss)}" if miss else "code_audit: empty code bundle (0 auditable files found)")
        elif not dry_run and not code_audit_info.get("ok"):
            errors.append(f"code_audit: {code_audit_info.get('error') or 'audit failed or incomplete'}")
        elif not dry_run and (code_audit_info.get("blocking_count", 0) > 0 or not code_audit_info.get("clean", True)):
            errors.append(f"code_audit: {code_audit_info.get('blocking_count', 0)} critical/major issue(s) -> {ca_out / 'code_audit_summary.json'}")
    if (no_sorry or stage or since_ref) and "paper_gate" not in checks_run:
        errors.append("requested manuscript check (--no-sorry/--stage/--since) but no LaTeX sources were found")
    if not checks_run:
        errors.append("no applicable checks ran (missing program.json, .tex sources, or --code target)")

    payload = _load_script("rds_repo_scrub").scrub_json_obj({
        "ok": not errors, "project_root": str(root),
        "paper_dir": str(paper_target) if paper_target else None,
        "checks_run": checks_run, "errors": errors, "warnings": warnings, "code_audit": code_audit_info,
    })
    if args.compact:
        _emit_verify_compact(payload, base_dir=(paper_target if (paper_target and paper_target.is_dir()) else root), want_json=want_json)
    elif want_json:
        print(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
    else:
        print(f"RDS VERIFY [{'PASS' if payload['ok'] else 'FAIL'}] checks={','.join(checks_run) or 'none'} errors={len(payload['errors'])} warnings={len(payload['warnings'])}")
        for e in payload["errors"][:20]: print(f"  ERROR: {e}")
        for w in payload["warnings"][:15]: print(f"  WARN : {w}")
    return 0 if payload["ok"] else 1


def _emit_verify_compact(payload: dict, *, base_dir: Path | None = None, want_json: bool = False) -> None:
    full_path, raw = None, json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    if base_dir is not None and base_dir.is_dir():
        try:
            p = base_dir / ".rds" / "verify_latest.json"; p.parent.mkdir(parents=True, exist_ok=True); p.write_text(raw, encoding="utf-8"); full_path = p
        except OSError: full_path = None
    if full_path is None:
        try:
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", prefix="rds_verify_", suffix=".json", delete=False) as tf:
                tf.write(raw); full_path = Path(tf.name)
        except OSError: full_path = None
    errs, warns = list(payload.get("errors") or []), list(payload.get("warnings") or [])
    shown, shown_w = (errs[:5], warns[:5]) if full_path else (errs, warns)
    if want_json:
        print(json.dumps({"ok": bool(payload.get("ok")), "checks_run": payload.get("checks_run") or [], "error_count": len(errs), "warning_count": len(warns), "errors": [str(e)[:160] if full_path else str(e) for e in shown], "warnings": [str(w)[:160] if full_path else str(w) for w in shown_w], "full_report": str(full_path) if full_path else None}, ensure_ascii=False, separators=(",", ":"))); return
    lines = [f"VERIFY_DIGEST [{'PASS' if payload.get('ok') else 'FAIL'}] checks={','.join(payload.get('checks_run') or []) or 'none'} errors={len(errs)} warnings={len(warns)}", *(f"  ERR : {str(e).replace(chr(10), ' ')[:130] if full_path else str(e).replace(chr(10), ' ')}" for e in shown), *(f"  WARN: {str(w).replace(chr(10), ' ')[:130] if full_path else str(w).replace(chr(10), ' ')}" for w in shown_w)]
    if full_path: lines.append(f"FULL_REPORT: {full_path}")
    print("\n".join(lines))


def _cmd_ops(rest: list[str]) -> int:
    """Grouped low-friction ops entry (`rds ops <subcmd> [args...]`)."""
    if not rest or rest[0] in ("-h", "--help"): print("Usage: rds ops <subcmd> [args...]\n  Subcommands: " + ", ".join(sorted(OPS_SUBCOMMANDS))); return 0
    sub, tail = rest[0].lower(), rest[1:]
    if sub == "install-cli":
        res = _load_script("bootstrap").install_global_cli_shim()
        print(f"RDS CLI SHIM: {res['shim_path']} ({res['hint']})")
        return 0 if res.get("ok") else 1
    if sub in OPS_SUBCOMMANDS and sub in _ROUTES: return _dispatch(sub, tail)
    print(f"rds ops: unknown subcommand {sub!r} (expected one of: {', '.join(sorted(OPS_SUBCOMMANDS))})", file=sys.stderr)
    return 2


# Declarative verb routing table:
#   ("fn", handler)
#   ("script", stem, func_name, prefix_args, default_if_empty)
#   ("skill", skill_name, script_name, func_name)
#   ("path", mod_name, rel_path, default_if_empty)
_ROUTES: dict[str, tuple] = {
    # Core 6 Obelisk-style verbs (+ flow)
    "status": ("script", "rds_status", "main", (), None),
    "frontier": ("script", "rds_frontier", "main_frontier", (), None),
    "ask": ("fn", _cmd_ask),
    "peer": ("script", "rds_peer", "main", (), None),
    "peer-mcp": ("script", "rds_peer_mcp", "main", (), None),
    "flow": ("path", "rds_pi_flow", "extras/ops/pi_flow.py", None),
    "swarm": ("script", "rds_swarm", "main", (), None),
    "verify": ("fn", _cmd_verify),
    "review": ("fn", _cmd_review),
    "ops": ("fn", _cmd_ops),
    # Paper specialist verbs
    "paper-audit": ("script", "paper_suite", "main", (), None),
    "pitch": ("fn", _cmd_pitch),
    "brief": ("skill", "paper-write", "section_brief", "main"),
    "polish-start": ("fn", _cmd_polish_start),
    "polish-check": ("fn", _cmd_polish_check),
    "polish-done": ("fn", _cmd_polish_done),
    "gate": ("fn", _cmd_gate),
    "typeset": ("fn", _cmd_typeset),
    "fig": ("fn", _cmd_fig),
    "bib": ("fn", _cmd_bib),
    "cadence": ("fn", _cmd_cadence),
    "bilingual": ("skill", "paper-write", "bilingual_html", "main"),
    "revision-pdf": ("script", "rds_revision_pdf", "main", (), None),
    "plain": ("skill", "research-lead", "plain_check", "main"),
    # Research specialist verbs
    "program": ("skill", "research-gate", "program", "main"),
    "formal": ("skill", "research-gate", "formal_check", "main"),
    "efficiency": ("skill", "research-gate", "formal_check", "main"),
    "probe": ("skill", "research-gate", "data_shortcut_probe", "main"),
    "timeline": ("script", "rds_frontier", "main_timeline", (), None),
    "eta": ("script", "rds_eta", "main", (), None),
    "resources": ("script", "rds_resources", "main", (), None),
    "taste": ("script", "rds_taste", "main", (), None),
    "kb": ("fn", _cmd_kb),
    "recall": ("script", "obelisk_bridge", "main", (), None),
    "session": ("script", "sessions", "main", (), None),
    "handoff": ("skill", "research-gate", "program", "main"),
    # Infra/Ops verbs (also reachable via `rds ops <verb>`)
    "colab": ("path", "rds_colab_hub", "extras/ops/colab_hub.py", ["status"]),
    "quota": ("script", "quota_router", "main", (), None),
    "proxy": ("path", "rds_proxy_probe", "extras/ops/proxy_probe.py", None),
    "hub": ("path", "rds_research_hub", "extras/ops/research_hub.py", None),
    "migrate": ("script", "rds_migrate", "main", (), None),
    "share": ("path", "rds_share", "extras/collab/share.py", None),
    "setup": ("script", "bootstrap", "main", ("setup",), None),
    "env": ("script", "bootstrap", "main", ("setup", "--report-json"), None),
    "init": ("fn", _cmd_init),
    "doctor": ("script", "doctor", "main", (), None),
    "check": ("script", "check_routes", "main", (), ["--repo-only"]),
    "probe-harnesses": ("script", "rds_harness", "main", ("probe",), None),
    "sync": ("fn", _cmd_sync),
}


def _dispatch(cmd: str, rest: list[str]) -> int:
    spec = _ROUTES[cmd]
    kind = spec[0]
    if kind == "fn":
        return spec[1](rest)
    if kind == "script":
        _, stem, fn_name, prefix, default_empty = spec
        argv = [*prefix, *(rest or (default_empty if default_empty is not None else []))]
        return getattr(_load_script(stem), fn_name)(argv)
    if kind == "skill":
        _, skill, script, fn_name = spec
        return getattr(_load_skill(skill, script), fn_name)(rest)
    _, mod_name, rel_path, default_empty = spec
    argv = rest or (default_empty if default_empty is not None else [])
    return _load_path(mod_name, REPO_ROOT / rel_path).main(argv)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help", "help"):
        print(USAGE.rstrip())
        return 0
    cmd, rest = args[0].lower(), args[1:]
    if cmd in _ROUTES:
        return _dispatch(cmd, rest)
    print(f"rds: unknown command {cmd!r}\n\n{USAGE.rstrip()}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
