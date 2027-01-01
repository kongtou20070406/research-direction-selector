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

import rds_cli_commands  # noqa: E402
import rds_fs_util  # noqa: E402
import rds_workspace  # noqa: E402

USAGE = """Usage: rds <command> [args...]

Core 6 Verbs (Obelisk-style low-friction entry; start here):
  status [dir] [--ai|--json]          10-second Decision Card pulse: GOAL/program/stall/paper NEXT & next step
  frontier <align|check|scan|add|…>   External frontier brain (standing-on-shoulders align, scan, anti-reinvention check)
  ask / swarm [--fast]                Worker (`rds ask`) or multi-harness swarm (`rds swarm`)
  verify [target] [flags]             One-shot deterministic audit (program, PaperBasis, manuscript, PDF, --code)
  review [target] [flags]             Blind review (`--mode pitch|outline|reader|review|freeze|closeread|advisor|code-audit|method-audit|theory-audit`, `--compare`)
  ops <subcmd> [args...]              Grouped infra/ops entry (`update`, `install-cli`, `resources`, `colab`, `hub`, `quota`, `doctor`, `sync`, …)

Direct Specialist & Ops Aliases (100% backward compatible):
  Paper    : doc | paper | paper-audit | issues | pitch | brief | polish-start | polish-check | polish-done | gate | typeset
             fig | bib | behavior | cadence | bilingual | revision-pdf | plain
  Research : pin | decide | zero-to-one | program | formal | efficiency | probe | timeline | resources | taste | kb | recall | session | handoff
  Infra    : sim | update | colab | quota | hub | setup | env | init | doctor | check | probe-harnesses | sync
"""

OPS_SUBCOMMANDS = frozenset(
    {
        "update",
        "doc",
        "zero-to-one",
        "install-cli",
        "resources",
        "colab",
        "hub",
        "quota",
        "sync",
        "doctor",
        "setup",
        "env",
        "init",
        "check",
        "kb",
        "recall",
        "session",
        "pin",
        "decide",
        "sim",
        "handoff",
        "timeline",
        "taste",
        "program",
        "probe",
        "formal",
        "efficiency",
        "probe-harnesses",
    }
)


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
    if stem in sys.modules:
        return sys.modules[stem]
    return _load_path(stem, SCRIPTS_DIR / f"{stem}.py")


def _load_skill(skill: str, script: str):
    mod_name = f"rds_{skill.replace('-', '_')}_{script}"
    return _load_path(mod_name, REPO_ROOT / "skills" / skill / "scripts" / f"{script}.py")


def _is_help(rest: list[str]) -> bool:
    return bool(rest) and any(tok in ("-h", "--help") for tok in rest)


def _run_argv_main(mod, prog: str, argv: list[str]) -> int:
    old = sys.argv
    try:
        sys.argv = [prog, *argv]
        return int(mod.main() or 0)
    except SystemExit as exc:
        return int(exc.code or 0)
    finally:
        sys.argv = old


def _pop_target(rest: list[str]) -> tuple[Path | None, list[str]]:
    if rest and not rest[0].startswith("-") and Path(rest[0]).exists():
        return Path(rest[0]), rest[1:]
    return None, list(rest)


def _resolve_paper_dir(target: Path | None) -> tuple[Path, dict]:
    ws = rds_workspace.discover_workspace(target)
    if ws["paper_dir"]:
        pdir = Path(ws["paper_dir"])
    elif target and target.is_dir():
        pdir = target.resolve()
    else:
        pdir = Path(ws["project_root"])
    return pdir, ws


def _cmd_pitch(rest: list[str]) -> int:
    target, flags = _pop_target(rest)
    pdir, ws = _resolve_paper_dir(target)
    eff = target if (target and target.is_file()) else (Path(ws["main_tex"]) if ws["main_tex"] else pdir)
    out_flags = [] if "--out-dir" in flags else ["--out-dir", str(rds_workspace.make_run_dir(pdir, "pitch"))]
    return _load_skill("paper-write", "review_panel").main([str(eff), "--mode", "pitch", *out_flags, *flags])


def _cmd_review(rest: list[str]) -> int:
    return rds_cli_commands.cmd_review(sys.modules[__name__], rest)


def _cmd_polish_start(rest: list[str]) -> int:
    if _is_help(rest):
        print("Usage: rds polish-start [target] [--allow-with-evidence-blockers]")
        return 0
    target, flags = _pop_target(rest)
    allow_ev = "--allow-with-evidence-blockers" in flags
    clean_flags = [f for f in flags if f != "--allow-with-evidence-blockers"]
    pdir, ws = _resolve_paper_dir(target)
    if not allow_ev and ws.get("latest_panel"):
        panel_obj = rds_fs_util.read_json_safe(Path(ws["latest_panel"]))
        tri = panel_obj.get("triage") if isinstance(panel_obj, dict) else None
        if isinstance(tri, dict) and tri.get("recommended_gate") == "return_to_experiment_loop":
            n_blk = len(tri.get("evidence_blockers") or [])
            print(
                f"GATE 2 BLOCK: latest review has {n_blk} open [EVIDENCE] blocker(s) "
                "(`return_to_experiment_loop`). Resolve experiments first or pass `--allow-with-evidence-blockers`.",
                file=sys.stderr,
            )
            return 2
    eff = target if (target and target.is_file()) else pdir
    snap = str(pdir / ".gate_cache" / "polish_snapshot.json")
    try:
        _load_script("rds_paper_behavior").record_snapshot(pdir, intent="polish-start")
    except (OSError, ValueError):
        pass
    return _load_skill("paper-write", "polish_diff").main([str(eff), "--snapshot", snap, *clean_flags])


def _cmd_polish_done(rest: list[str]) -> int:
    if _is_help(rest):
        print("Usage: rds polish-done [target]  (clears active .gate_cache/polish_snapshot.json)")
        return 0
    target, _ = _pop_target(rest)
    snap = _resolve_paper_dir(target)[0] / ".gate_cache" / "polish_snapshot.json"
    if snap.is_file():
        snap.unlink()
        print(f"POLISH SNAPSHOT CLEARED -> {snap}")
    else:
        print(f"No active polish snapshot under {snap.parents[1]}")
    return 0


def _cmd_polish_check(rest: list[str]) -> int:
    return rds_cli_commands.cmd_polish_check(sys.modules[__name__], rest)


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
    has_mode = any(f in flags for f in ("--milestone", "--polish-diff", "--check-bundle"))
    argv = [str(eff), *([] if has_mode else ["--milestone"]), *flags]
    return _run_argv_main(_load_skill("paper-write", "paper_gate"), "paper_gate.py", argv)


def _cmd_typeset(rest: list[str]) -> int:
    target, flags = _pop_target(rest)
    pdir, ws = _resolve_paper_dir(target)
    eff = target if (target and target.is_file()) else (Path(ws["main_tex"]) if ws["main_tex"] else pdir)
    snap = str(pdir / ".gate_cache" / "prose_snapshot.json")
    flag_map = {
        "--snapshot": ["--snapshot-prose", snap],
        "--verify": ["--verify-prose", snap],
        "--render": ["--render-annotated"],
    }
    mapped = [item for tok in flags for item in flag_map.get(tok, [tok])]
    return _load_skill("latex-typeset", "layout_audit").main([str(eff), *mapped])


def _cmd_cadence(rest: list[str]) -> int:
    target, flags = _pop_target(rest)
    pdir, ws = _resolve_paper_dir(target)
    if target and target.is_file():
        eff = target
    elif ws["pdf"]:
        eff = Path(ws["pdf"])
    elif ws["main_tex"]:
        eff = Path(ws["main_tex"])
    else:
        eff = pdir
    return _load_skill("paper-write", "cadence_audit").main([str(eff), *flags])


def _cmd_fig(rest: list[str]) -> int:
    if not rest or rest[0] in ("-h", "--help"):
        print("Usage: rds fig <audit|compose|set|readability|html|tikz> [args...]")
        return 0
    sub, tail = rest[0].lower(), rest[1:]
    main_subs = {
        "audit": "audit_figure_taste",
        "compose": "compose_hybrid_figure",
        "readability": "pdf_visual_readability",
        "html": "render_html_svg",
    }
    if sub == "set":
        has_out = any(t in ("--contact-sheet", "--out") or t.startswith(("--contact-sheet=", "--out=")) for t in tail)
        argv = list(tail) if (_is_help(tail) or has_out) else [*tail, "--contact-sheet", "contact_sheet.png"]
        return _load_skill("paper-figure-craft", "audit_figure_taste").main(argv)
    if sub == "tikz":
        return _run_argv_main(_load_skill("paper-figure-craft", "render_tikz"), "render_tikz.py", tail)
    if sub in main_subs:
        return _load_skill("paper-figure-craft", main_subs[sub]).main(tail)
    print(
        f"rds fig: unknown subcommand {sub!r} (expected audit, compose, set, readability, html, or tikz)",
        file=sys.stderr,
    )
    return 2


def _cmd_bib(rest: list[str]) -> int:
    if _is_help(rest):
        return _load_skill("paper-write", "verify_bib").main(["--help"])
    target, flags = _pop_target(rest)
    if target:
        bib: Path | None = target
    else:
        ws = _resolve_paper_dir(target)[1]
        bib = Path(ws["bib"]) if ws["bib"] else None
    if bib is None:
        print("rds bib: no .bib file found; pass path explicitly.", file=sys.stderr)
        return 2
    want_dblp = "--fix-dblp" in flags
    norm = [{"--fix-dblp": "--format-dblp"}.get(tok, tok) for tok in flags]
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
        brief_obj = rds_fs_util.read_json_safe(brief_p)
        if isinstance(brief_obj, dict) and isinstance(brief_obj.get("knowledge"), list):
            for raw in brief_obj["knowledge"]:
                if not isinstance(raw, (str, Path)) or not str(raw).strip():
                    continue
                cand = Path(raw) if Path(raw).is_absolute() else (root / raw)
                if cand.is_file():
                    kb_files.append(str(cand))
    if not kb_files:
        kb_files = [str(p) for p in _load_script("rds_taste").discover_kb_files(project_root=root)]
    if not kb_files:
        print("rds kb: no knowledge JSONL paths configured in .agents/brief.json or profile vault", file=sys.stderr)
        return 2
    argv = ["search", *kb_files, "-q", rest[0], *rest[1:]]
    return _run_argv_main(_load_skill("research-gate", "knowledge"), "knowledge.py", argv)


def _cmd_sync(rest: list[str] | None = None) -> int:
    if rest and _is_help(rest):
        print("Usage: rds sync  (auto-upgrades local profile and syncs skills across agents)")
        return 0
    sync_mod = _load_script("sync_skills")
    sync_mod.auto_upgrade_local_profile()
    sync_mod.sync_commands_cli()
    if shutil.which("magpie"):
        subprocess.run(["magpie", "library", "sync"], check=False)
    else:
        sync_mod.sync_copies()
    return sync_mod.main([])


def _cmd_init(rest: list[str]) -> int:
    if not rest or rest[0] in ("-h", "--help"):
        return _load_script("bootstrap").main(["--help"])
    argv = rest if rest[0].startswith("-") else ["--init-project", rest[0], *rest[1:]]
    return _load_script("bootstrap").main(argv)


def _cmd_ask(rest: list[str]) -> int:
    return rds_cli_commands.cmd_ask(sys.modules[__name__], rest)


def _cmd_verify(rest: list[str]) -> int:
    return rds_cli_commands.cmd_verify(sys.modules[__name__], rest)


def _emit_verify_compact(payload: dict, *, base_dir: Path | None = None, want_json: bool = False) -> None:
    rds_cli_commands.emit_verify_compact(payload, base_dir=base_dir, want_json=want_json, tempfile_mod=tempfile)


def _cmd_ops(rest: list[str]) -> int:
    """Grouped low-friction ops entry (`rds ops <subcmd> [args...]`)."""
    if not rest or rest[0] in ("-h", "--help"):
        print("Usage: rds ops <subcmd> [args...]\n  Subcommands: " + ", ".join(sorted(OPS_SUBCOMMANDS)))
        return 0
    sub, tail = rest[0].lower(), rest[1:]
    if sub == "install-cli":
        res = _load_script("bootstrap").install_global_cli_shim()
        print(f"RDS CLI SHIM: {res['shim_path']} ({res['hint']})")
        return 0 if res.get("ok") else 1
    if sub in OPS_SUBCOMMANDS and sub in _ROUTES:
        return _dispatch(sub, tail)
    print(
        f"rds ops: unknown subcommand {sub!r} (expected one of: {', '.join(sorted(OPS_SUBCOMMANDS))})",
        file=sys.stderr,
    )
    return 2


_ROUTES: dict[str, tuple] = {
    "status": ("script", "rds_status", "main", (), None),
    "doc": ("script", "rds_human_doc", "main", (), None),
    "zero-to-one": ("script", "rds_zero_to_one", "main", (), None),
    "paper": ("script", "rds_paper_cockpit", "main", (), None),
    "frontier": ("script", "rds_frontier", "main_frontier", (), None),
    "ask": ("fn", _cmd_ask),
    "swarm": ("script", "rds_swarm", "main", (), None),
    "verify": ("fn", _cmd_verify),
    "review": ("fn", _cmd_review),
    "ops": ("fn", _cmd_ops),
    "paper-audit": ("script", "paper_suite", "main", (), None),
    "issues": ("script", "rds_issue_ledger", "main", (), None),
    "pitch": ("fn", _cmd_pitch),
    "brief": ("skill", "paper-write", "section_brief", "main"),
    "polish-start": ("fn", _cmd_polish_start),
    "polish-check": ("fn", _cmd_polish_check),
    "polish-done": ("fn", _cmd_polish_done),
    "gate": ("fn", _cmd_gate),
    "typeset": ("fn", _cmd_typeset),
    "fig": ("fn", _cmd_fig),
    "bib": ("fn", _cmd_bib),
    "behavior": ("script", "rds_paper_behavior", "main", (), None),
    "cadence": ("fn", _cmd_cadence),
    "bilingual": ("skill", "paper-write", "bilingual_html", "main"),
    "revision-pdf": ("script", "rds_revision_pdf", "main", (), None),
    "plain": ("skill", "research-lead", "plain_check", "main"),
    "program": ("skill", "research-gate", "program", "main"),
    "formal": ("skill", "research-gate", "formal_check", "main"),
    "efficiency": ("skill", "research-gate", "formal_check", "main"),
    "probe": ("skill", "research-gate", "data_shortcut_probe", "main"),
    "timeline": ("script", "rds_frontier", "main_timeline", (), None),
    "resources": ("script", "rds_resources", "main", (), None),
    "taste": ("script", "rds_taste", "main", (), None),
    "kb": ("fn", _cmd_kb),
    "recall": ("script", "obelisk_bridge", "main", (), None),
    "session": ("script", "sessions", "main", (), None),
    "pin": ("script", "rds_session_pins", "main", (), None),
    "decide": ("script", "rds_supervisor", "main", (), None),
    "sim": ("script", "rds_historical_sim", "main", (), None),
    "handoff": ("skill", "research-gate", "program", "main"),
    "colab": ("path", "rds_colab_hub", "extras/ops/colab_hub.py", ["status"]),
    "quota": ("script", "quota_router", "main", (), None),
    "hub": ("path", "rds_research_hub", "extras/ops/research_hub.py", None),
    "setup": ("script", "bootstrap", "main", ("setup",), None),
    "env": ("script", "bootstrap", "main", ("setup", "--report-json"), None),
    "init": ("fn", _cmd_init),
    "doctor": ("script", "doctor", "main", (), None),
    "check": ("script", "check_routes", "main", (), ["--repo-only"]),
    "probe-harnesses": ("script", "rds_harness", "main", ("probe",), None),
    "update": ("script", "rds_update", "main", (), None),
    "sync": ("fn", _cmd_sync),
}


def _dispatch(cmd: str, rest: list[str]) -> int:
    spec = _ROUTES[cmd]
    if spec[0] == "fn":
        return spec[1](rest)
    if spec[0] == "script":
        eff_rest = rest or (spec[4] if spec[4] is not None else [])
        return getattr(_load_script(spec[1]), spec[2])([*spec[3], *eff_rest])
    if spec[0] == "skill":
        return getattr(_load_skill(spec[1], spec[2]), spec[3])(rest)
    eff_rest = rest or (spec[3] if spec[3] is not None else [])
    return _load_path(spec[1], REPO_ROOT / spec[2]).main(eff_rest)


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
