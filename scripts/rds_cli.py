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

AI-First Tool Belt (AI agents invoke silently; researchers converse naturally):
  status [dir] [--ai|--json]          10-second Decision Card pulse: GOAL/BELIEFS, defects, requires_human & next step
  hub [--vault DIR] [--open]          Build unified 4-tab local Research Hub webpage (00-科研指挥台.html, 0 LLM tokens)
  taste [-q QUERY] [--compact]        Show primary-source Scientific Taste Constitution + un-truncated empirical anchors
  ask [--model M] [--write p1,p2] "…" One-shot external worker dispatch (wraps dispatch_gpt; read-only default)
  flow <falsify|split|verify|panel|map> Headless multi-agent workflows over pi CLI (isolated, bounded & resumable)
  program <check|rollup|split|seal-run|calibrate|…>  Proposition DAG, GOAL split, atomic run_spec & 4-state calibrator
  probe [args...]                     Data shortcut, tuning-stall, OOF gap & TABLE_PLAN probe
  efficiency [args...]                Zero-GPU Proofline 3x pre-run efficiency & optimization feedback gate
  resources [--json]                  Auto-probe device CPU/RAM/GPU and print everyday-use guardrails
  migrate [dir] [--report-json|--apply]  Inspect or safely upgrade an existing project to RDS v8.1
  share [args...]                     Export/verify lightweight collaborator share repo (`extras/collab/share.py`)
  cadence [target] [flags]            Non-blocking paragraph cadence advisory via optional paper-ai-detector
  recall [query] [--global] [--ai]    Cross-session Obelisk evidence recall (recent sessions/memories or scoped search)
  colab [status|submit|warm|…]        Multi-account GPU scheduler & auto-snipe hub (wraps colab_hub.py; 503/412 fallback)
  quota [--tier T] [--refresh] [--ai] Live multi-subscription burn-rate observer & 429 cooldown status
  proxy [list|switch|heal] [--ai]     Clash/Mihomo per-domain route tracer & opt-in Selector node switcher/healer
  pitch [target] [--image fig.png]    Gate 1: Page-1 cold-read pitch check (auto output dir; required before Gate 2)
  review [target] [flags]             Gate 2/3: blind review (`--blank`, `--compare [old]`, `--cross`, `--skip-pitch`, `--n 3`)
  polish-start [target]               Save pre-polish fact snapshot (blocks on Gate 2 [EVIDENCE] blockers unless `--allow-with-evidence-blockers`)
  polish-check [target] [--compare] [--json]  Single-call fact lock + optional blind A/B compare for AI
  polish-done [target]                Clear active polish snapshot after human sign-off
  gate [target] [flags]               Run paper_gate (`--milestone`, `--fix`, `--compile`, `--no-sorry`, `--polish [ref]`)
  typeset [target] [flags]            LaTeX layout audit & prose lock (`--snapshot`, `--verify`, `--render`)
  fig <audit|html|tikz> [args...]     Figure gate (`audit`), HTML/SVG vector PDF (`html`), or TikZ (`tikz`)
  bib [file.bib] [--fix-dblp] [--offline]  Verify citations and optionally format to DBLP style
  formal [args...]                    Run 4-layer formal_check.py (`--mode solve|paper`, Z3/Lean/PyTorch)
  kb <query> [args...]                Search project & cross-project knowledge registries
  session [args...]                   Manage parallel chats / swarm scopes (`list`, `claim`, `release`)
  handoff [args...]                   Freeze or inspect handoff archives (`handoff.py`)

Setup & Maintenance:
  setup [args...]                     Guided setup (`--report-json`, `--yes`, `--extras`, `--install-companions`)
  env                                 Print 0-token JSON environment & companion report
  init <dir> [args...]                Initialize a research project (`--mode probe|paper|program`)
  doctor [args...]                    Verify skill links, routes, project briefs, and environment (`--env`)
  check [args...]                     Run repository & routing contract checks (`--repo-only`)
  sync                                Sync installed skill mirrors (`magpie library sync` + `sync_skills.py`)
"""


def _load_path(mod_name: str, path: Path):
    parent = str(path.parent)
    if parent not in sys.path:
        sys.path.insert(0, parent)
    spec = importlib.util.spec_from_file_location(mod_name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


def _load_script(stem: str):
    return _load_path(f"rds_{stem}", SCRIPTS_DIR / f"{stem}.py")


def _load_skill(skill: str, script: str):
    return _load_path(f"rds_{skill.replace('-', '_')}_{script}", REPO_ROOT / "skills" / skill / "scripts" / f"{script}.py")


def _pop_target(rest: list[str]) -> tuple[Path | None, list[str]]:
    if rest and not rest[0].startswith("-"):
        p = Path(rest[0])
        if p.exists():
            return p, rest[1:]
    return None, list(rest)


def _resolve_paper_dir(target: Path | None) -> tuple[Path, dict]:
    ws = rds_workspace.discover_workspace(target)
    pdir = Path(ws["paper_dir"]) if ws["paper_dir"] else (target.resolve() if (target and target.is_dir()) else Path(ws["project_root"]))
    return pdir, ws


def _cmd_pitch(rest: list[str]) -> int:
    target, flags = _pop_target(rest)
    pdir, ws = _resolve_paper_dir(target)
    eff_target = target if (target and target.is_file()) else (Path(ws["main_tex"]) if ws["main_tex"] else pdir)
    argv = [str(eff_target), "--mode", "pitch"]
    if "--out-dir" not in flags:
        argv.extend(["--out-dir", str(rds_workspace.make_run_dir(pdir, "pitch"))])
    argv.extend(flags)
    return _load_skill("paper-write", "review_panel").main(argv)


def _cmd_review(rest: list[str]) -> int:
    target, flags = _pop_target(rest)
    pdir, ws = _resolve_paper_dir(target)
    eff_target = target if (target and target.is_file()) else (Path(ws["pdf"]) if ws["pdf"] else (Path(ws["main_tex"]) if ws["main_tex"] else pdir))
    norm: list[str] = []
    want_blank = False
    skip_pitch = False
    tmp_snap_tex: Path | None = None
    i = 0
    while i < len(flags):
        tok = flags[i]
        if tok == "--blank":
            want_blank = True
            norm.append("--blank-bundle")
            i += 1
        elif tok == "--skip-pitch":
            skip_pitch = True
            norm.append("--skip-pitch")
            i += 1
        elif tok == "--cross":
            norm.append("--cross-family")
            i += 1
        elif tok == "--compare":
            has_arg = (i + 1 < len(flags)) and not flags[i + 1].startswith("-")
            if has_arg:
                norm.extend(["--compare", flags[i + 1]])
                i += 2
            else:
                # Zero-arg --compare: auto-use active polish snapshot text if available
                snap_p = Path(ws["polish_snapshot"]) if ws["polish_snapshot"] else None
                if snap_p is None or not snap_p.is_file():
                    print("rds review --compare: pass <prev_target> or run `rds polish-start` before polishing.", file=sys.stderr)
                    return 2
                snap = json.loads(snap_p.read_text(encoding="utf-8-sig"))
                tmp_dir = Path(tempfile.mkdtemp(prefix="rds_cmp_base_"))
                tmp_snap_tex = tmp_dir / "baseline_snapshot.tex"
                tmp_snap_tex.write_text(str(snap.get("raw_text") or ""), encoding="utf-8")
                norm.extend(["--compare", str(tmp_snap_tex)])
                i += 1
        else:
            norm.append(tok)
            i += 1

    is_full_gate2 = (not want_blank) and ("--compare" not in norm) and ("--dry-run" not in norm) and ("--mode" not in norm)
    if is_full_gate2 and not skip_pitch:
        pitch_p = Path(ws["latest_pitch"]) if ws.get("latest_pitch") else None
        if pitch_p is None or not pitch_p.is_file():
            print(
                "GATE 1 REQUIRED: no Gate 1 pitch receipt (pitch_summary.json) found. "
                "Run `rds pitch` first to verify Page-1 framing, or pass `--skip-pitch` to bypass explicitly.",
                file=sys.stderr,
            )
            return 2
        try:
            p_obj = json.loads(pitch_p.read_text(encoding="utf-8-sig"))
            p_inner = p_obj.get("pitch") if isinstance(p_obj, dict) else None
        except (OSError, ValueError):
            p_inner = None
        if isinstance(p_inner, dict) and (not p_inner.get("ready_to_draft", False)) and (p_inner.get("exhibit_gaps") or []):
            gaps = len(p_inner.get("exhibit_gaps") or [])
            print(
                f"GATE 1 OPEN: latest pitch marked ready_to_draft=false with {gaps} unresolved exhibit gap(s). "
                "Close gaps and re-run `rds pitch`, or pass `--skip-pitch` to override explicitly.",
                file=sys.stderr,
            )
            return 2

    argv = [str(eff_target), *norm]
    if not want_blank and "--out-dir" not in norm:
        prefix = "compare" if "--compare" in norm else "review"
        argv.extend(["--out-dir", str(rds_workspace.make_run_dir(pdir, prefix))])
    try:
        return _load_skill("paper-write", "review_panel").main(argv)
    finally:
        if tmp_snap_tex is not None:
            shutil.rmtree(tmp_snap_tex.parent, ignore_errors=True)


def _cmd_polish_start(rest: list[str]) -> int:
    target, flags = _pop_target(rest)
    allow_ev = "--allow-with-evidence-blockers" in flags
    clean_flags = [f for f in flags if f != "--allow-with-evidence-blockers"]
    pdir, ws = _resolve_paper_dir(target)
    if not allow_ev and ws.get("latest_panel"):
        try:
            pan = json.loads(Path(ws["latest_panel"]).read_text(encoding="utf-8-sig"))
            tri = pan.get("triage") if isinstance(pan, dict) else None
        except (OSError, ValueError):
            tri = None
        if isinstance(tri, dict) and tri.get("recommended_gate") == "return_to_experiment_loop":
            n_ev = len(tri.get("evidence_blockers") or [])
            print(
                f"GATE 2 BLOCK: latest review has {n_ev} open [EVIDENCE] blocker(s) (`return_to_experiment_loop`). "
                "Resolve experiments before prose polish instead of papering over with caveats "
                "(pass `--allow-with-evidence-blockers` to override explicitly).",
                file=sys.stderr,
            )
            return 2
    eff = target if (target and target.is_file()) else pdir
    snap = pdir / ".gate_cache" / "polish_snapshot.json"
    return _load_skill("paper-write", "polish_diff").main([str(eff), "--snapshot", str(snap), *clean_flags])


def _cmd_polish_done(rest: list[str]) -> int:
    target, _ = _pop_target(rest)
    pdir, _ = _resolve_paper_dir(target)
    snap = pdir / ".gate_cache" / "polish_snapshot.json"
    if snap.is_file():
        snap.unlink()
        print(f"POLISH SNAPSHOT CLEARED -> {snap}")
    else:
        print(f"No active polish snapshot under {pdir}")
    return 0


def _cmd_polish_check(rest: list[str]) -> int:
    """Single-call AI post-polish verifier: fact-lock diff + optional blind A/B compare."""
    target, flags = _pop_target(rest)
    pdir, ws = _resolve_paper_dir(target)
    eff = target if (target and target.is_file()) else pdir
    want_json = "--json" in flags
    want_compare = "--compare" in flags
    dry_run = "--dry-run" in flags
    allow_cite = "--allow-cite-changes" in flags
    allow_math = "--allow-math-changes" in flags
    since_ref = None
    compare_flags: list[str] = []
    i = 0
    while i < len(flags):
        tok = flags[i]
        if tok == "--since" and i + 1 < len(flags):
            since_ref = flags[i + 1]
            i += 2
        elif tok in ("--n", "--venue", "--seed", "--model", "--effort", "--focus") and i + 1 < len(flags):
            compare_flags.extend([tok, flags[i + 1]])
            i += 2
        elif tok in ("--json", "--compare", "--dry-run", "--allow-cite-changes", "--allow-math-changes"):
            i += 1
        else:
            compare_flags.append(tok)
            i += 1

    pd = _load_skill("paper-write", "polish_diff")
    try:
        if since_ref:
            diff_res = pd.compare_git_ref(eff, since_ref, allow_cite_changes=allow_cite, allow_math_changes=allow_math)
        elif ws["polish_snapshot"]:
            diff_res = pd.check_polish_snapshot(eff, Path(ws["polish_snapshot"]), allow_cite_changes=allow_cite, allow_math_changes=allow_math)
        else:
            diff_res = pd.compare_git_ref(eff, "HEAD", allow_cite_changes=allow_cite, allow_math_changes=allow_math)
    except (OSError, RuntimeError, ValueError) as exc:
        err_payload = {"ok": False, "fact_lock_ok": False, "error": str(exc), "requires_human": False}
        print(json.dumps(err_payload, ensure_ascii=False, indent=2) if want_json else f"polish-check: {exc}", file=sys.stderr if not want_json else sys.stdout)
        return 2

    fact_ok = bool(diff_res.get("passed"))
    out: dict = {
        "ok": fact_ok,
        "fact_lock_ok": fact_ok,
        "errors": diff_res.get("errors") or [],
        "warnings": diff_res.get("warnings") or [],
        "compare": None,
        "requires_human": False,
        "ai_action": (
            "Fix the unintended table/math/cite/number drift silently before showing the draft to the researcher."
            if not fact_ok
            else "Fact lock passed; summarize polish improvements concisely for the researcher."
        ),
        "human_prompt": None,
    }
    rc = 0 if fact_ok else 1

    if fact_ok and want_compare:
        cmp_out = rds_workspace.make_run_dir(pdir, "compare")
        cmp_args = [str(eff), "--compare", "--out-dir", str(cmp_out), *compare_flags]
        if dry_run:
            cmp_args.append("--dry-run")
        cmp_rc = _cmd_review(cmp_args)
        rc = cmp_rc
        out["ok"] = cmp_rc == 0
        if not dry_run and (cmp_out / "compare_summary.json").is_file():
            cs = json.loads((cmp_out / "compare_summary.json").read_text(encoding="utf-8-sig"))
            act = cs.get("verdict") or cs.get("recommended_action")
            out["compare"] = {
                "counts": cs.get("counts") or cs.get("votes"),
                "verdict": act,
                "recommended_action": act,
            }
            out["requires_human"] = True
            out["ai_action"] = "Present the side-by-side summary and blind A/B recommendation in plain language; let the researcher decide keep/revert."
            out["human_prompt"] = f"Pairwise blind review recommends `{act}`; confirm whether to keep or revert the polish pass."
        elif dry_run:
            out["compare"] = {"dry_run": True, "out_dir": str(cmp_out)}

    if want_json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        status = "PASS" if out["fact_lock_ok"] else "FAIL"
        print(f"POLISH CHECK [{status}]  errors={len(out['errors'])} warnings={len(out['warnings'])} requires_human={out['requires_human']}")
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
        extra = flags[:idx] + flags[idx + (2 if has_ref else 1) :]
        pd = _load_skill("paper-write", "polish_diff")
        if has_ref:
            return pd.main([str(eff), "--since", flags[idx + 1], *extra])
        if ws["polish_snapshot"]:
            return pd.main([str(eff), "--check-snapshot", ws["polish_snapshot"], *extra])
        return pd.main([str(eff), "--since", "HEAD", *extra])

    pg = _load_skill("paper-write", "paper_gate")
    argv = [str(eff)]
    if not any(f in flags for f in ("--milestone", "--polish-diff", "--check-bundle")):
        argv.append("--milestone")
    argv.extend(flags)
    old_argv = sys.argv
    try:
        sys.argv = ["paper_gate.py", *argv]
        return pg.main()
    finally:
        sys.argv = old_argv


def _cmd_typeset(rest: list[str]) -> int:
    target, flags = _pop_target(rest)
    pdir, ws = _resolve_paper_dir(target)
    eff = target if (target and target.is_file()) else (Path(ws["main_tex"]) if ws["main_tex"] else pdir)
    snap = pdir / ".gate_cache" / "prose_snapshot.json"
    norm: list[str] = []
    for tok in flags:
        if tok == "--snapshot":
            norm.extend(["--snapshot-prose", str(snap)])
        elif tok == "--verify":
            norm.extend(["--verify-prose", str(snap)])
        elif tok == "--render":
            norm.append("--render-annotated")
        else:
            norm.append(tok)
    return _load_skill("latex-typeset", "layout_audit").main([str(eff), *norm])


def _cmd_cadence(rest: list[str]) -> int:
    target, flags = _pop_target(rest)
    pdir, ws = _resolve_paper_dir(target)
    eff = target if (target and target.is_file()) else (Path(ws["pdf"]) if ws["pdf"] else (Path(ws["main_tex"]) if ws["main_tex"] else pdir))
    return _load_skill("paper-write", "cadence_audit").main([str(eff), *flags])


def _cmd_fig(rest: list[str]) -> int:
    if not rest or rest[0] in ("-h", "--help"):
        print("Usage: rds fig <audit|html|tikz> [args...]")
        return 0
    sub, tail = rest[0].lower(), rest[1:]
    if sub == "audit":
        mod = _load_skill("paper-figure-craft", "audit_figure_taste")
        old_argv = sys.argv
        try:
            sys.argv = ["audit_figure_taste.py", *tail]
            mod.main()
            return 0
        except SystemExit as exc:
            return int(exc.code or 0)
        finally:
            sys.argv = old_argv
    if sub == "html":
        return _load_skill("paper-figure-craft", "render_html_svg").main(tail)
    if sub == "tikz":
        mod = _load_skill("paper-figure-craft", "render_tikz")
        old_argv = sys.argv
        try:
            sys.argv = ["render_tikz.py", *tail]
            return int(mod.main() or 0)
        except SystemExit as exc:
            return int(exc.code or 0)
        finally:
            sys.argv = old_argv
    print(f"rds fig: unknown subcommand {sub!r} (expected audit, html, or tikz)", file=sys.stderr)
    return 2


def _cmd_bib(rest: list[str]) -> int:
    target, flags = _pop_target(rest)
    _, ws = _resolve_paper_dir(target)
    bib = target or (Path(ws["bib"]) if ws["bib"] else None)
    if bib is None:
        print("rds bib: no .bib file found; pass path explicitly.", file=sys.stderr)
        return 2
    norm: list[str] = []
    want_dblp = False
    for tok in flags:
        if tok == "--fix-dblp":
            want_dblp = True
            norm.append("--format-dblp")
        elif tok == "--offline":
            norm.append("--no-verify")
        else:
            norm.append(tok)
    if want_dblp and "--out" not in norm:
        norm.extend(["--out", str(bib.with_name(f"{bib.stem}_dblp.bib"))])
    return _load_skill("paper-write", "verify_bib").main([str(bib), *norm])


def _cmd_kb(rest: list[str]) -> int:
    if not rest or rest[0] in ("-h", "--help"):
        print("Usage: rds kb <query> [extra knowledge.py search flags]")
        return 0
    ws = rds_workspace.discover_workspace()
    root = Path(ws["project_root"])
    brief_p = root / ".agents" / "brief.json"
    kb_files: list[str] = []
    if brief_p.is_file():
        try:
            cfg = json.loads(brief_p.read_text(encoding="utf-8-sig"))
            for raw in cfg.get("knowledge") or []:
                cand = Path(raw) if Path(raw).is_absolute() else (root / raw)
                if cand.is_file():
                    kb_files.append(str(cand))
        except (OSError, ValueError):
            pass
    if not kb_files:
        kb_files = [str(p) for p in _load_script("rds_taste").discover_kb_files(project_root=root)]
    if not kb_files:
        print("rds kb: no knowledge JSONL paths configured in .agents/brief.json or profile vault", file=sys.stderr)
        return 2
    query, tail = rest[0], rest[1:]
    mod = _load_skill("research-gate", "knowledge")
    old_argv = sys.argv
    try:
        sys.argv = ["knowledge.py", "search", *kb_files, "-q", query, *tail]
        return int(mod.main() or 0)
    except SystemExit as exc:
        return int(exc.code or 0)
    finally:
        sys.argv = old_argv


def _cmd_sync() -> int:
    if shutil.which("magpie"):
        subprocess.run(["magpie", "library", "sync"], check=False)
    return _load_script("sync_skills").main([])


def _cmd_ask(rest: list[str]) -> int:
    """One-shot low-friction wrapper over dispatch_gpt.py (inline prompt, auto repo, read-only default)."""
    if not rest or rest[0] in ("-h", "--help"):
        print('Usage: rds ask [--model auto:coding|auto:review|...] [--write path1,path2] [--verify "cmd"] [--repo DIR] [--timeout SEC] "<prompt>"')
        return 0
    model = verify = repo_arg = timeout = ""
    writes: list[str] = []
    prompt_parts: list[str] = []
    i = 0
    while i < len(rest):
        tok = rest[i]
        if tok in ("-m", "--model") and i + 1 < len(rest):
            model, i = rest[i + 1], i + 2
        elif tok == "--write" and i + 1 < len(rest):
            writes.extend(p.strip() for p in rest[i + 1].split(",") if p.strip())
            i += 2
        elif tok == "--verify" and i + 1 < len(rest):
            verify, i = rest[i + 1], i + 2
        elif tok == "--repo" and i + 1 < len(rest):
            repo_arg, i = rest[i + 1], i + 2
        elif tok == "--timeout" and i + 1 < len(rest):
            timeout, i = rest[i + 1], i + 2
        else:
            prompt_parts.append(tok)
            i += 1
    prompt_text = " ".join(prompt_parts).strip()
    if not prompt_text:
        print("rds ask: missing prompt text", file=sys.stderr)
        return 2
    ws = rds_workspace.discover_workspace(Path(repo_arg) if repo_arg else None)
    repo_root = Path(ws["project_root"])
    td = Path(tempfile.mkdtemp(prefix="rds_ask_"))
    pfile = td / "prompt.md"
    pfile.write_text(prompt_text + "\n", encoding="utf-8")
    argv = [
        "--repo", str(repo_root),
        "--task-id", f"ask-{td.name[-6:]}",
        "--prompt-file", str(pfile),
        "--sandbox", "workspace-write" if writes else "read-only",
    ]
    if writes:
        argv.extend(["--allow", *writes])
    if model:
        argv.extend(["--model", model])
    if verify:
        argv.extend(["--verify-cmd", verify])
    if timeout:
        argv.extend(["--timeout", timeout])
    try:
        return _load_script("dispatch_gpt").main(argv)
    finally:
        shutil.rmtree(td, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help", "help"):
        print(USAGE.rstrip())
        return 0
    cmd, rest = args[0].lower(), args[1:]
    if cmd == "status":
        return _load_script("rds_status").main(rest)
    if cmd == "hub":
        return _load_path("rds_research_hub", REPO_ROOT / "extras" / "ops" / "research_hub.py").main(rest)
    if cmd == "taste":
        return _load_script("rds_taste").main(rest)
    if cmd == "ask":
        return _cmd_ask(rest)
    if cmd == "flow":
        return _load_path("rds_pi_flow", REPO_ROOT / "extras" / "ops" / "pi_flow.py").main(rest)
    if cmd == "recall":
        return _load_script("obelisk_bridge").main(rest)
    if cmd == "colab":
        return _load_path("rds_colab_hub", REPO_ROOT / "extras" / "ops" / "colab_hub.py").main(rest or ["status"])
    if cmd == "quota":
        return _load_script("quota_router").main(rest)
    if cmd == "proxy":
        return _load_script("proxy_probe").main(rest)
    if cmd == "pitch":
        return _cmd_pitch(rest)
    if cmd == "review":
        return _cmd_review(rest)
    if cmd == "polish-start":
        return _cmd_polish_start(rest)
    if cmd == "polish-check":
        return _cmd_polish_check(rest)
    if cmd == "polish-done":
        return _cmd_polish_done(rest)
    if cmd == "gate":
        return _cmd_gate(rest)
    if cmd == "typeset":
        return _cmd_typeset(rest)
    if cmd == "fig":
        return _cmd_fig(rest)
    if cmd == "bib":
        return _cmd_bib(rest)
    if cmd == "formal":
        return _load_skill("research-gate", "formal_check").main(rest)
    if cmd == "efficiency":
        return _load_skill("research-gate", "formal_check").main(rest)
    if cmd == "resources":
        return _load_script("rds_resources").main(rest)
    if cmd == "cadence":
        return _cmd_cadence(rest)
    if cmd == "program":
        return _load_skill("research-gate", "program").main(rest)
    if cmd == "probe":
        return _load_skill("research-gate", "data_shortcut_probe").main(rest)
    if cmd == "migrate":
        return _load_script("rds_migrate").main(rest)
    if cmd == "share":
        return _load_path("rds_share", REPO_ROOT / "extras" / "collab" / "share.py").main(rest)
    if cmd == "kb":
        return _cmd_kb(rest)
    if cmd == "session":
        return _load_script("sessions").main(rest)
    if cmd == "handoff":
        return _load_skill("research-gate", "program").main(rest)
    if cmd == "sync":
        return _cmd_sync()
    if cmd == "setup":
        return _load_script("bootstrap").main(["setup", *rest])
    if cmd == "env":
        return _load_script("bootstrap").main(["setup", "--report-json", *rest])
    if cmd == "init":
        if not rest or rest[0] in ("-h", "--help"):
            return _load_script("bootstrap").main(["--help"])
        if rest[0].startswith("-"):
            return _load_script("bootstrap").main(rest)
        return _load_script("bootstrap").main(["--init-project", rest[0], *rest[1:]])
    if cmd == "doctor":
        return _load_script("doctor").main(rest)
    if cmd == "check":
        return _load_script("check_routes").main(rest or ["--repo-only"])
    print(f"rds: unknown command {cmd!r}\n\n{USAGE.rstrip()}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
