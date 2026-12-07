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

Daily Cockpit (auto-discovers project & paper paths from CWD):
  status [dir] [--json]               One-screen project pulse + single recommended next step
  pitch [target] [args...]            Gate 1: Page-1 cold-read pitch check (auto output dir)
  review [target] [flags]             Gate 2/3: blind review (`--blank`, `--compare [old]`, `--cross`, `--n 3`)
  polish-start [target]               Save pre-polish fact snapshot (zero git commit needed)
  polish-done [target]                Clear active polish snapshot after human sign-off
  gate [target] [flags]               Run paper_gate (`--fix`, `--compile`, `--no-sorry`, `--polish [ref]`)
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
    tmp_snap_tex: Path | None = None
    i = 0
    while i < len(flags):
        tok = flags[i]
        if tok == "--blank":
            want_blank = True
            norm.append("--blank-bundle")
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
    pdir, _ = _resolve_paper_dir(target)
    eff = target if (target and target.is_file()) else pdir
    snap = pdir / ".gate_cache" / "polish_snapshot.json"
    return _load_skill("paper-write", "polish_diff").main([str(eff), "--snapshot", str(snap), *flags])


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
        print("rds kb: no knowledge JSONL paths configured in .agents/brief.json", file=sys.stderr)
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


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help", "help"):
        print(USAGE.rstrip())
        return 0
    cmd, rest = args[0].lower(), args[1:]
    if cmd == "status":
        return _load_script("rds_status").main(rest)
    if cmd == "pitch":
        return _cmd_pitch(rest)
    if cmd == "review":
        return _cmd_review(rest)
    if cmd == "polish-start":
        return _cmd_polish_start(rest)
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
    if cmd == "kb":
        return _cmd_kb(rest)
    if cmd == "session":
        return _load_script("sessions").main(rest)
    if cmd == "handoff":
        return _load_skill("research-gate", "handoff").main(rest)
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
