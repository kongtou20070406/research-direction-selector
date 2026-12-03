"""First-time setup and project onboarding for RDS (0 LLM tokens).

Recommended first-time command:
    python scripts/bootstrap.py setup          # detect tools, configure local profile, link skills, self-check
    python scripts/bootstrap.py setup --yes    # non-interactive defaults

Project onboarding (--vault is optional; omit for a standalone local repo):
    python scripts/bootstrap.py --init-project path/to/project --mode probe
    python scripts/bootstrap.py --init-project path/to/project --mode program --vault path/to/vault

Low-level skill link plan/apply (preserved for compatibility):
    python scripts/bootstrap.py                # print skill link plan only
    python scripts/bootstrap.py --apply        # link skills and install git hooks
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True
REPO = Path(__file__).resolve().parents[1]
if str(REPO / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO / "scripts"))
import rds_profile  # noqa: E402

AGENT_DIRS = (".claude/skills", ".codex/skills", ".gemini/config/skills", ".agents/skills")
PRESETS = ("minimal", "standard", "full")


def _sync():
    spec = importlib.util.spec_from_file_location("sync_skills", REPO / "scripts" / "sync_skills.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def find_magpie() -> Path | None:
    hit = shutil.which("magpie")
    if hit:
        return Path(hit)
    local = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "magpie" / "magpie.exe"
    return local if local.is_file() else None


def skills(repo: Path = REPO) -> list[str]:
    return sorted(p.name for p in (repo / "skills").iterdir() if (p / "SKILL.md").is_file())


def plan(home: Path, repo: Path = REPO, magpie: Path | None = None) -> list[tuple[str, Path, Path]]:
    """(action, link, target) per skill: action is link, ok (already linked here) or skip-existing."""
    sync = _sync()
    dirs = [home / ".agents" / "skills"] if magpie else [home / d for d in AGENT_DIRS if (home / d).is_dir()]
    out = []
    for name in skills(repo):
        target = repo / "skills" / name
        for d in dirs:
            link = d / name
            state = sync.link_state(link, target)
            action = {"linked": "ok", "missing": "link"}.get(state, "skip-existing")
            if magpie and (home / ".config" / "magpie" / "library" / "skills" / name).exists():
                action = "ok"
            out.append((action, link, target))
    return out


def apply(steps: list[tuple[str, Path, Path]], magpie: Path | None, repo: Path = REPO) -> int:
    sync = _sync()
    handed = []
    for action, link, target in steps:
        if action == "link":
            sync.make_link(link, target)
            handed.append(link.name)
            print(f"linked {link} -> {target}")
        elif action == "skip-existing":
            print(f"left alone {link}: a folder with this name exists; compare it with {target} before replacing it")
    if magpie and handed:
        subprocess.run([str(magpie), "library", "skill", "hand-over", *handed], check=False)
        print("magpie: tick the agents that should get these skills on the app's Library page, then run `magpie library sync`")
    sync.install_hook(repo)
    return 0


def _check_brief(project_dir: Path) -> tuple[bool, list[str]]:
    spec = importlib.util.spec_from_file_location("experience_brief", REPO / "scripts" / "experience_brief.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.check_config(project_dir)


def detect_environment(home: Path | None = None, repo: Path = REPO) -> dict:
    """Inspect local prerequisites and optional companion tools without mutating anything."""
    h = home or Path.home()
    magpie = find_magpie()
    agent_dirs = [d for d in AGENT_DIRS if (h / d).is_dir()]
    existing_profile = rds_profile.resolve_profile_path()
    return {
        "python": {"ok": sys.version_info >= (3, 11), "version": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"},
        "git": bool(shutil.which("git")),
        "gh": bool(shutil.which("gh")),
        "magpie": str(magpie) if magpie else "",
        "agent_dirs": agent_dirs,
        "latex": bool(shutil.which("xelatex")),
        "wsl": bool(shutil.which("wsl")) if os.name == "nt" else False,
        "proofline": bool(shutil.which("proofline") or importlib.util.find_spec("proofline")),
        "profile": str(existing_profile) if existing_profile else "",
        "skills_count": len(skills(repo)),
    }


def format_env_report(env: dict) -> str:
    """Format a compact capability summary for first-time setup."""
    py = env["python"]
    agents = ", ".join(env["agent_dirs"]) if env["agent_dirs"] else "none found (create e.g. ~/.claude/skills)"
    lines = [
        "=== RDS Environment Check ===",
        f"  [CORE] Python >=3.11 : {'OK' if py['ok'] else 'WARN'} ({py['version']})",
        f"  [CORE] Git           : {'OK' if env['git'] else 'MISSING'}",
        f"  [CORE] Agent folders : {agents}" + (" (via magpie)" if env["magpie"] else ""),
        f"  [OPT ] GitHub CLI    : {'OK' if env['gh'] else 'not installed (optional)'}",
        f"  [OPT ] XeLaTeX       : {'OK' if env['latex'] else 'not installed (only needed for paper PDF builds)'}",
        f"  [OPT ] Proofline     : {'OK' if env['proofline'] else 'not installed (optional zero-GPU profiler)'}",
    ]
    if os.name == "nt":
        lines.append(f"  [OPT ] WSL           : {'OK' if env['wsl'] else 'not installed (optional for Colab pool)'}")
    lines.append(f"  [CONF] Local profile : {env['profile'] or 'not configured yet'}")
    return "\n".join(lines)


def write_local_profile(
    profile_path: Path,
    *,
    pointer_path: Path = rds_profile.POINTER_FILE,
    vault: Path | None = None,
    lead_model: str = "",
    worker_model: str = "",
    dashboard_format: str = "html",
    force: bool = False,
) -> tuple[str, Path]:
    """Create ~/.config/rds/profile.json and pointer file without clobbering an existing profile unless forced."""
    if not force and pointer_path.is_file():
        existing = Path(pointer_path.read_text(encoding="utf-8-sig").strip()).expanduser()
        if existing.is_file():
            return "kept", existing
    payload: dict = {"id": "local", "dashboard_format": dashboard_format}
    if vault is not None:
        payload["vault"] = vault.resolve().as_posix()
    models: dict[str, str] = {}
    if lead_model.strip():
        models["lead"] = lead_model.strip()
    if worker_model.strip():
        models["engineering-worker"] = worker_model.strip()
    if models:
        payload["models"] = models
    profile_path.parent.mkdir(parents=True, exist_ok=True)
    profile_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    pointer_path.parent.mkdir(parents=True, exist_ok=True)
    pointer_path.write_text(str(profile_path.resolve()) + "\n", encoding="utf-8", newline="\n")
    return "written", profile_path.resolve()


def run_setup(
    *,
    home: Path | None = None,
    repo: Path = REPO,
    preset: str | None = None,
    vault: Path | None = None,
    lead_model: str = "",
    worker_model: str = "",
    profile_out: Path | None = None,
    pointer_path: Path | None = None,
    force_profile: bool = False,
    non_interactive: bool = False,
    apply_links: bool = True,
    input_fn=input,
) -> dict:
    """Guided one-command first-time initialization for RDS."""
    h = home or Path.home()
    ptr = pointer_path or (h / ".config" / "rds" / "profile_path")
    env = detect_environment(h, repo)
    print(format_env_report(env))

    interactive = (not non_interactive) and sys.stdin.isatty()
    chosen_preset = preset or "standard"
    if interactive and preset is None:
        raw = input_fn("1/3 Setup preset [minimal / standard / full] (default: standard): ").strip().lower()
        if raw in PRESETS:
            chosen_preset = raw

    chosen_vault = vault
    chosen_lead = lead_model
    chosen_worker = worker_model
    if chosen_preset != "minimal" and interactive:
        if chosen_vault is None:
            raw_v = input_fn("2/3 Optional Obsidian/notes vault folder (Enter to skip): ").strip()
            if raw_v:
                chosen_vault = Path(raw_v).expanduser()
        if not chosen_worker:
            chosen_worker = input_fn("3/3 Optional engineering-worker model name (Enter to keep default): ").strip()

    profile_state, profile_file = "skipped", None
    if chosen_preset != "minimal":
        target_profile = profile_out or (h / ".config" / "rds" / "profile.json")
        profile_state, profile_file = write_local_profile(
            target_profile, pointer_path=ptr, vault=chosen_vault,
            lead_model=chosen_lead, worker_model=chosen_worker, force=force_profile,
        )
        print(f"profile: {profile_state} ({profile_file})")

    magpie = find_magpie() if home is None else None
    steps = plan(h, repo, magpie)
    if apply_links and steps:
        apply(steps, magpie, repo)
    elif not steps:
        print("skills: no agent skill folder found yet; create e.g. ~/.claude/skills then rerun `python scripts/bootstrap.py setup --yes`")

    if chosen_preset == "full":
        print("optional hooks (add to your agent settings if desired):")
        print(f"  UserPromptSubmit -> python {(repo / 'scripts/skill_router.py').as_posix()} claude")
        print(f"  PreInvocation    -> python {(repo / 'scripts/skill_router.py').as_posix()} agy")

    vault_hint = f" --vault {chosen_vault.as_posix()}" if chosen_vault else ""
    print(f"next: python scripts/bootstrap.py --init-project path/to/your-project --mode probe{vault_hint}")
    return {
        "ok": env["python"]["ok"],
        "preset": chosen_preset,
        "profile_state": profile_state,
        "profile_path": str(profile_file) if profile_file else "",
        "steps": len(steps),
    }


def init_project(
    project_dir: Path,
    *,
    name: str,
    mode: str,
    vault: Path | None = None,
    role: str = "research",
    paper_dir: Path | None = None,
    shared_repo: Path | None = None,
    memory_dir: Path | None = None,
) -> dict:
    """Onboard a project (probe / paper / program) with zero glue scripts; --vault is optional."""
    if mode not in ("probe", "paper", "program"):
        raise ValueError(f"unsupported mode: {mode}")
    if role not in ("research", "tool"):
        raise ValueError(f"unsupported role: {role}")
    proj = project_dir.resolve()
    proj.mkdir(parents=True, exist_ok=True)

    k_paths: list[str] = []
    vroot: Path | None = vault.resolve() if vault is not None else None
    reg_path: Path | None = None
    if vroot is not None:
        data_dir = vroot / "知识库" / "_数据"
        data_dir.mkdir(parents=True, exist_ok=True)
        cross = data_dir / "跨项目.jsonl"
        if not cross.exists():
            cross.write_text("", encoding="utf-8")
        k_paths.append(cross.as_posix())
        local_kb = data_dir / f"{name}.jsonl"
        if local_kb.is_file():
            k_paths.append(local_kb.as_posix())

    checklists = {
        "probe": "- 灵感探针：用 reference/ 下的极简原生 PyTorch 快速验证关键假说，只报告实际跑过的结果。",
        "paper": "- 专题成文：正文与视觉由主模型负责；日常 arXiv 出 PDF，用 % gate-sorry/TBD 记清待补数，定稿前清零。",
        "program": "- 长期科学探索：开训前定好可证伪假说、干净基线和判错线；探索与修错免卡，发现沉淀入知识库。",
    }
    nb_path = proj / "NOTEBOOK.md"
    if not nb_path.exists():
        nb_path.write_text(
            "# Project Notebook\n\n"
            "<!-- Keep <=40 lines; update in place rather than appending logs. -->\n\n"
            "## Verified Core Mechanisms\n"
            "- (Record ablation-verified mechanisms and what breaks when removed.)\n\n"
            "## Reusable Code & Eval Entrypoints\n"
            "- (List canonical reference/, engine/, and eval/ paths; grep and reuse before writing new scripts.)\n\n"
            "## Recent Probe Findings & Pitfalls\n"
            "- (Jot down uncarded probe numbers and ruled-out pitfalls immediately.)\n",
            encoding="utf-8",
        )

    brief_path = proj / ".agents" / "brief.json"
    if not brief_path.is_file() or not brief_path.read_text(encoding="utf-8").strip():
        brief_path.parent.mkdir(parents=True, exist_ok=True)
        cfg = {"project": name, "mode": mode, "notebook": "NOTEBOOK.md", "knowledge": k_paths, "checklist": checklists[mode]}
        if memory_dir is not None:
            cfg["memory_dir"] = memory_dir.resolve().as_posix()
        brief_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    if shared_repo is not None:
        sroot = shared_repo.resolve()
        sroot.mkdir(parents=True, exist_ok=True)
        template = REPO / "skills" / "research-gate" / "assets" / "shared-repo"
        for src in template.rglob("*"):
            if src.is_file():
                dst = sroot / src.relative_to(template)
                if not dst.exists():
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, dst)

    if vroot is not None:
        data_dir = vroot / "知识库" / "_数据"
        lib = f"{name}成果库" if role == "research" else ""
        if lib:
            (vroot / lib / "论文草稿").mkdir(parents=True, exist_ok=True)
            home = vroot / lib / "00-总览（先看这页）.md"
            if not home.exists():
                home.write_text(f"# {name} 成果库总览\n\n- 项目模式：`{mode}`\n", encoding="utf-8")

        reg_path = data_dir / "项目.json"
        try:
            reg = json.loads(reg_path.read_text(encoding="utf-8-sig")) if reg_path.is_file() else {}
        except (OSError, ValueError):
            reg = {}
        if not isinstance(reg, dict):
            reg = {}
        entry = dict(reg.get(name, {})) if isinstance(reg.get(name), dict) else {}
        entry.update({"role": role, "status": "active", "root": proj.as_posix(), "mode": mode})
        if lib:
            entry["library"] = lib
        pdir = paper_dir.resolve() if paper_dir is not None else (proj if (proj / "paper_gate.json").is_file() else None)
        if pdir is not None:
            pdirs = list(entry.get("paper_dirs", [])) if isinstance(entry.get("paper_dirs"), list) else []
            if pdir.as_posix() not in pdirs:
                pdirs.append(pdir.as_posix())
            entry["paper_dirs"] = pdirs
        if shared_repo is not None:
            entry["shared_repo"] = shared_repo.resolve().as_posix()
        reg[name] = entry
        reg_path.write_text(json.dumps(reg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    ok, issues = _check_brief(proj)
    return {"ok": ok, "issues": issues, "brief": brief_path, "registry": reg_path}


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    setup_mode = False
    if raw_argv and raw_argv[0] == "setup":
        setup_mode = True
        raw_argv = raw_argv[1:]

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--setup", action="store_true", help="run guided first-time setup wizard")
    ap.add_argument("--yes", "-y", action="store_true", help="accept non-interactive defaults during setup")
    ap.add_argument("--preset", choices=PRESETS, default=None, help="setup preset (minimal / standard / full)")
    ap.add_argument("--lead-model", default="", help="optional lead model alias for local profile")
    ap.add_argument("--worker-model", default="", help="optional engineering-worker model name for local profile")
    ap.add_argument("--profile-out", type=Path, default=None, help="custom destination path for local profile.json")
    ap.add_argument("--force-profile", action="store_true", help="overwrite existing local profile pointer during setup")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--papers", action="store_true", help="also download the writing-exemplar papers (~120 MB)")
    ap.add_argument("--init-project", type=Path, help="onboard a project directory with zero glue scripts")
    ap.add_argument("--name", help="project name in Obsidian 项目.json")
    ap.add_argument("--mode", choices=("probe", "paper", "program"), default="paper")
    ap.add_argument("--role", choices=("research", "tool"), default="research")
    ap.add_argument("--vault", type=Path, default=None, help="optional Obsidian/notes vault root")
    ap.add_argument("--paper-dir", type=Path, default=None)
    ap.add_argument("--shared-repo", type=Path, default=None)
    ap.add_argument("--memory-dir", type=Path, default=None)
    args = ap.parse_args(raw_argv)

    if setup_mode or args.setup:
        res = run_setup(
            preset=args.preset, vault=args.vault, lead_model=args.lead_model,
            worker_model=args.worker_model, profile_out=args.profile_out,
            force_profile=args.force_profile, non_interactive=args.yes,
        )
        if args.papers:
            subprocess.run([sys.executable, "-B", str(REPO / "skills/paper-write/scripts/fetch_exemplar_papers.py")], check=False)
        rc = subprocess.run([sys.executable, "-B", str(REPO / "scripts/check_routes.py"), "--repo-only"], check=False).returncode
        return 0 if (res["ok"] and rc == 0) else 1

    if args.init_project:
        vault = args.vault
        if vault is None and (configured := rds_profile.profile_str("vault", "").strip()):
            vault = Path(configured).expanduser()
        name = args.name or args.init_project.resolve().name
        res = init_project(
            args.init_project, name=name, mode=args.mode, vault=vault, role=args.role,
            paper_dir=args.paper_dir, shared_repo=args.shared_repo, memory_dir=args.memory_dir,
        )
        scope = f"vault={vault}" if vault else "standalone (no vault)"
        print(f"INIT_PROJECT {'OK' if res['ok'] else 'FAIL'} {name} ({args.mode}, {scope}) -> {res['brief']}")
        for issue in res["issues"]:
            print(f"  - {issue}")
        return 0 if res["ok"] else 1
    magpie = find_magpie()
    steps = plan(Path.home(), REPO, magpie)
    print(f"skills: {', '.join(skills())}; distribution: {'magpie' if magpie else 'links in existing agent folders'}")
    if not steps:
        print("no agent skill folder found; create the one your agent reads (e.g. ~/.claude/skills) and rerun")
    for action, link, _ in steps:
        print(f"  {action:13s} {link}")
    if not args.apply:
        print("plan only; rerun with --apply (or run `python scripts/bootstrap.py setup` for guided setup)")
        return 0
    rc = apply(steps, magpie)
    if args.papers:
        rc |= subprocess.run([sys.executable, "-B", str(REPO / "skills/paper-write/scripts/fetch_exemplar_papers.py")]).returncode
    subprocess.run([sys.executable, "-B", str(REPO / "scripts/check_routes.py"), "--repo-only"])
    print("next: python scripts/bootstrap.py --init-project path/to/your-project --mode probe")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
