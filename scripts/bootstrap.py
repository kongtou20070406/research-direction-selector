"""First-time setup and project onboarding for RDS (0 LLM tokens).

Recommended first-time commands:
    python scripts/bootstrap.py setup --report-json   # 0-token JSON inspection for coding agents
    python scripts/bootstrap.py setup                 # interactive wizard (detects tools, installs extras/companions, links skills)
    python scripts/bootstrap.py setup --yes --extras paper,formal --install-companions proofline,obelisk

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
from typing import Any

sys.dont_write_bytecode = True
REPO = Path(__file__).resolve().parents[1]
if str(REPO / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO / "scripts"))
import bootstrap_profile  # noqa: E402
import rds_profile  # noqa: E402
import rds_resources  # noqa: E402
import rds_storage  # noqa: E402

_auto_detect_frontier_worker = bootstrap_profile._auto_detect_frontier_worker
write_local_profile = bootstrap_profile.write_local_profile
upgrade_local_profile = bootstrap_profile.upgrade_local_profile
install_global_cli_shim = bootstrap_profile.install_global_cli_shim
init_project = bootstrap_profile.init_project

AGENT_DIRS = (".claude/skills", ".codex/skills", ".gemini/config/skills", ".agents/skills")
PRESETS = ("minimal", "standard", "full")
PYTHON_EXTRAS: dict[str, tuple[tuple[str, str], ...]] = {
    "core": (("pytest", "pytest"),),
    "paper": (("pymupdf", "fitz"), ("matplotlib", "matplotlib"), ("pillow", "PIL")),
    "formal": (("z3-solver", "z3"), ("sympy", "sympy"), ("hypothesis", "hypothesis"), ("numpy", "numpy")),
}
_DEFAULT_COMPANION_SPECS: dict[str, dict[str, str]] = {
    "proofline": {
        "repo": "https://github.com/kongtou20070406/proofline",
        "install": "pip install \"git+https://github.com/kongtou20070406/proofline.git\"",
        "summary": "C++23 / zero-GPU PyTorch Roofline profiler, editable source exporter, and optimization planner",
    },
    "obelisk": {
        "repo": "https://github.com/tommy0103/obelisk",
        "install": "npm install -g @obelisk-apps/cli",
        "summary": "cross-session SQLite transcript & evidence recall CLI (Node >=22.13)",
    },
    "cadence": {
        "repo": "https://github.com/chengqing198-lang/paper-ai-detector",
        "install": "pip install \"git+https://github.com/chengqing198-lang/paper-ai-detector.git\"",
        "summary": "pure-CPU lexicon-blind 1D wavelet paragraph cadence advisory detector (HoloCadence-1D)",
    },
}


def _load_companion_specs(repo: Path = REPO) -> dict[str, dict[str, str]]:
    manifest = repo / "companions.json"
    if manifest.is_file():
        try:
            data = json.loads(manifest.read_text(encoding="utf-8-sig"))
            comps = data.get("companions") if isinstance(data, dict) else None
            if isinstance(comps, dict) and comps:
                return {
                    k: {"repo": str(v.get("repo") or ""), "install": str(v.get("install") or ""), "summary": str(v.get("summary") or "")}
                    for k, v in comps.items()
                    if isinstance(v, dict)
                }
        except (OSError, ValueError):
            pass
    return dict(_DEFAULT_COMPANION_SPECS)


COMPANION_SPECS: dict[str, dict[str, str]] = _load_companion_specs()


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


def _detect_node_version() -> dict:
    node_exe = shutil.which("node")
    npm_exe = shutil.which("npm")
    if not node_exe:
        return {"ok": False, "version": "", "npm": bool(npm_exe)}
    win_kw = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)} if os.name == "nt" else {}
    try:
        proc = subprocess.run(
            [node_exe, "--version"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=3, **win_kw
        )
        raw = (proc.stdout or "").strip().lstrip("vV")
        parts = tuple(int(x) for x in raw.split(".")[:3] if x.isdigit())
        ok = len(parts) >= 2 and parts >= (22, 13)
        return {"ok": ok, "version": raw, "npm": bool(npm_exe)}
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return {"ok": False, "version": "", "npm": bool(npm_exe)}


def _detect_python_extras() -> dict[str, dict[str, list[str]]]:
    out: dict[str, dict[str, list[str]]] = {}
    for group, pairs in PYTHON_EXTRAS.items():
        installed, missing = [], []
        for pip_name, mod_name in pairs:
            if importlib.util.find_spec(mod_name) is not None:
                installed.append(pip_name)
            else:
                missing.append(pip_name)
        out[group] = {"installed": installed, "missing": missing}
    return out


def detect_environment(home: Path | None = None, repo: Path = REPO) -> dict:
    """Inspect local prerequisites and optional companion tools without mutating anything."""
    h = home or Path.home()
    magpie = find_magpie() if home is None else None
    agent_dirs = [d for d in AGENT_DIRS if (h / d).is_dir()]
    agent_roots = [d for d in AGENT_DIRS if (h / Path(d).parts[0]).is_dir()]
    existing_profile = rds_profile.resolve_profile_path() if home is None else None
    if existing_profile is None:
        ptr = h / ".config" / "rds" / "profile_path"
        if ptr.is_file():
            try:
                cand = Path(ptr.read_text(encoding="utf-8-sig").strip()).expanduser()
                if cand.is_file():
                    existing_profile = cand
            except OSError:
                existing_profile = None
    pl_probe: dict | None = None
    ops_dir = repo / "extras" / "ops"
    if ops_dir.is_dir():
        try:
            if str(ops_dir) not in sys.path:
                sys.path.insert(0, str(ops_dir))
            import ops_common  # noqa: PLC0415

            pl_probe = ops_common.probe_proofline_capabilities(repo_root=repo)
        except Exception:
            pl_probe = None
    if isinstance(pl_probe, dict):
        proofline_ok = bool(pl_probe["usable"])
    else:
        proofline_ok = bool(shutil.which("proofline") or importlib.util.find_spec("proofline"))
    obelisk_ok = bool(shutil.which("obelisk"))
    cadence_ok = bool(shutil.which("paper-ai-detector") or importlib.util.find_spec("paper_ai_detector"))
    py_extras = _detect_python_extras()
    node_info = _detect_node_version()
    detected_provider = rds_profile.detect_provider_backend(home=h)
    machine_resources = rds_resources.probe_machine_resources()
    recommended_guard = rds_resources.compute_resource_guard(machine_resources)
    recommended_storage = rds_storage.resolve_storage_guard(scan_scratch=False)
    existing_prof_data = rds_profile.load_profile(existing_profile) if existing_profile else {}
    upgrade_reinit = rds_profile.check_upgrade_reinit(existing_prof_data) if existing_profile else {
        "needed": False, "installed_version": rds_profile.current_rds_version(), "profile_version": "", "reason": "first_install", "missing_keys": [],
    }
    missing_extras = [g for g, info in py_extras.items() if info["missing"]]
    missing_companions = [
        name for name, ok in (("proofline", proofline_ok), ("obelisk", obelisk_ok), ("cadence", cadence_ok)) if not ok
    ]
    return {
        "python": {"ok": sys.version_info >= (3, 11), "version": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"},
        "git": bool(shutil.which("git")),
        "gh": bool(shutil.which("gh")),
        "magpie": str(magpie) if magpie else "",
        "agent_clis": {
            "codex": bool(shutil.which("codex")),
            "claude": bool(shutil.which("claude")),
            "magpie": bool(magpie),
        },
        "detected_provider": detected_provider,
        "agent_dirs": agent_dirs,
        "agent_roots": agent_roots,
        "latex": bool(shutil.which("xelatex")),
        "latexmk": bool(shutil.which("latexmk")),
        "pdftoppm": bool(shutil.which("pdftoppm")),
        "wsl": bool(shutil.which("wsl")) if os.name == "nt" else False,
        "torch": bool(importlib.util.find_spec("torch")),
        "node": node_info,
        "proofline": proofline_ok,
        "proofline_capabilities": pl_probe,
        "obelisk": obelisk_ok,
        "cadence": cadence_ok,
        "machine_resources": machine_resources,
        "recommended_resource_guard": recommended_guard,
        "recommended_storage_guard": recommended_storage,
        "rds_version": rds_profile.current_rds_version(),
        "upgrade_reinit": upgrade_reinit,
        "python_extras": py_extras,
        "missing_extras": missing_extras,
        "missing_companions": missing_companions,
        "companions_catalog": COMPANION_SPECS,
        "profile": str(existing_profile) if existing_profile else "",
        "skills_count": len(skills(repo)),
        "agent_onboarding_guide": {
            "step_1_inspect": "python scripts/bootstrap.py setup --report-json",
            "step_2_confirm_with_human": [
                (
                    "Report the auto-probed CPU/RAM/GPU (`machine_resources`) and confirm the everyday-use CPU & GPU guardrails "
                    "(`recommended_resource_guard`: CPU thread cap + below-normal priority + GPU VRAM cap leaving >=4-6 GB free against WDDM spillover)."
                ),
                (
                    "Confirm the auto-probed SSD/HDD storage tiers (`recommended_storage_guard`: hot weights on non-system SSD, "
                    "cold archives on HDD/bulk drive, OS-drive agent scratch capped <=5 GB with zero checkpoints/caches)."
                ),
                "Which missing Python extras to install (`paper` for PDF/figure gates, `formal` for Z3/SymPy/Hypothesis)?",
                (
                    "Which optional companion tools to install (`proofline` zero-GPU Roofline+Z3 profiler, "
                    "`obelisk` cross-session recall, `cadence` pure-CPU paragraph cadence advisory)?"
                ),
                (
                    "If `upgrade_reinit.needed` is true (RDS major/minor upgrade), walk the researcher through confirming only "
                    "the newly added guardrails/defaults and run `bootstrap.py setup --upgrade --yes` (preserves all existing custom settings)."
                ),
                "Optional notes/Obsidian folder (`--vault`) and first project folder/mode (`probe`, `paper`, or `program`)?",
            ],
            "step_3_apply_non_interactive": (
                "python scripts/bootstrap.py setup --yes "
                "[--extras paper,formal] [--install-companions proofline,obelisk,cadence] [--vault <dir>]"
            ),
            "step_4_verify": "python scripts/doctor.py --env --no-tasks",
        },
    }


def format_env_report(env: dict) -> str:
    """Format a compact capability summary for first-time setup."""
    py = env["python"]
    agents = ", ".join(env["agent_dirs"]) if env["agent_dirs"] else (
        ", ".join(env.get("agent_roots") or []) + " (will create skills/)"
        if env.get("agent_roots")
        else "none yet (setup will create ~/.agents/skills)"
    )
    py_ex = env.get("python_extras") or {}
    ex_parts = []
    for grp in ("core", "paper", "formal"):
        miss = (py_ex.get(grp) or {}).get("missing") or []
        ex_parts.append(f"{grp}:OK" if not miss else f"{grp}:missing({','.join(miss)})")
    pl_cap = env.get("proofline_capabilities") if isinstance(env.get("proofline_capabilities"), dict) else {}
    if env["proofline"]:
        pl_lbl = f"OK (v{pl_cap['version']})" if pl_cap.get("version") else "OK"
    elif pl_cap.get("needs_native_rebuild"):
        pl_lbl = f"REBUILD_NEEDED (v{pl_cap.get('version') or '?'}; run `{pl_cap.get('rebuild_hint')}`)"
    else:
        pl_lbl = "not installed (--install-companions proofline)"
    lines = [
        "=== RDS Environment Check ===",
        f"  [CORE] Python >=3.11 : {'OK' if py['ok'] else 'WARN'} ({py['version']})",
        f"  [CORE] Git           : {'OK' if env['git'] else 'MISSING'}",
        f"  [CORE] Agent folders : {agents}" + (" (via magpie)" if env["magpie"] else ""),
        f"  [CORE] Model backend : {env.get('detected_provider', 'codex')}",
        f"  [DEPS] Python extras : {' | '.join(ex_parts)}",
        f"  [COMP] Proofline     : {pl_lbl}",
        f"  [COMP] Obelisk       : {'OK' if env.get('obelisk') else 'not installed (--install-companions obelisk)'}",
        f"  [COMP] Cadence       : {'OK' if env.get('cadence') else 'not installed (--install-companions cadence)'}",
        f"  [HW  ] Auto Guard    : {rds_resources.format_guard_summary(env.get('machine_resources') or {}, env.get('recommended_resource_guard') or {})}",
        f"  [DISK] Storage Tiers : {rds_storage.format_storage_summary(env.get('recommended_storage_guard') or {})}",
        f"  [OPT ] XeLaTeX/PDF   : {'OK' if env['latex'] else 'not installed (only needed for paper PDF builds)'}",
        f"  [OPT ] GitHub CLI    : {'OK' if env['gh'] else 'not installed (optional)'}",
    ]
    if os.name == "nt":
        lines.append(f"  [OPT ] WSL           : {'OK' if env['wsl'] else 'not installed (optional for Colab pool)'}")
    lines.append(f"  [CONF] Local profile : {env['profile'] or 'not configured yet'}")
    return "\n".join(lines)


def _parse_csv_choices(raw: str, valid: tuple[str, ...]) -> list[str]:
    tokens = [t.strip().lower() for t in (raw or "").replace(";", ",").split(",") if t.strip()]
    if not tokens or tokens == ["none"] or tokens == ["skip"]:
        return []
    if "all" in tokens:
        return list(valid)
    bad = [t for t in tokens if t not in valid]
    if bad:
        raise ValueError(f"unknown option(s) {bad}; expected subset of {valid} or 'all'")
    return list(dict.fromkeys(tokens))


def install_python_extras(
    groups: list[str],
    *,
    env_info: dict | None = None,
    runner=subprocess.run,
) -> list[dict]:
    """Install missing Python packages for selected extra groups (`core`, `paper`, `formal`)."""
    if not groups:
        return []
    detected = (env_info or {}).get("python_extras") or _detect_python_extras()
    results: list[dict] = []
    to_install: list[str] = []
    for grp in groups:
        miss = list((detected.get(grp) or {}).get("missing") or [])
        if not miss:
            results.append({"group": grp, "packages": [], "ok": True, "action": "already-installed"})
        else:
            results.append({"group": grp, "packages": miss, "ok": True, "action": "pending"})
            for pkg in miss:
                if pkg not in to_install:
                    to_install.append(pkg)
    if not to_install:
        return results
    cmd = [sys.executable, "-m", "pip", "install", *to_install]
    proc = runner(cmd, check=False)
    ok = proc.returncode == 0
    for item in results:
        if item["action"] == "pending":
            item["ok"] = ok
            item["action"] = "installed" if ok else "failed"
    return results


def install_companions(
    names: list[str],
    *,
    env_info: dict | None = None,
    cpu_torch: bool = False,
    runner=subprocess.run,
) -> list[dict]:
    """Install requested companion packages (`proofline`, `obelisk`) with clear prerequisite checks."""
    if not names:
        return []
    info = env_info or detect_environment()
    results: list[dict] = []
    for name in names:
        if name == "proofline":
            if info.get("proofline"):
                results.append({"companion": "proofline", "ok": True, "action": "already-installed"})
                continue
            if cpu_torch and not info.get("torch"):
                runner(
                    [sys.executable, "-m", "pip", "install", "torch", "--index-url", "https://download.pytorch.org/whl/cpu"],
                    check=False,
                )
            cmd = [sys.executable, "-m", "pip", "install", "git+https://github.com/kongtou20070406/proofline.git"]
            proc = runner(cmd, check=False)
            results.append({
                "companion": "proofline",
                "ok": proc.returncode == 0,
                "action": "installed" if proc.returncode == 0 else "failed",
            })
        elif name == "obelisk":
            if info.get("obelisk"):
                results.append({"companion": "obelisk", "ok": True, "action": "already-installed"})
                continue
            npm_exe = shutil.which("npm")
            node = info.get("node") or _detect_node_version()
            if not npm_exe or not node.get("ok"):
                ver = node.get("version") or "missing"
                results.append({
                    "companion": "obelisk",
                    "ok": False,
                    "action": "skipped-prerequisite",
                    "detail": f"Requires Node.js >=22.13 and npm (detected node={ver}); see https://github.com/tommy0103/obelisk",
                })
                continue
            proc = runner([npm_exe, "install", "-g", "@obelisk-apps/cli"], check=False)
            results.append({
                "companion": "obelisk",
                "ok": proc.returncode == 0,
                "action": "installed" if proc.returncode == 0 else "failed",
            })
        elif name == "cadence":
            if info.get("cadence"):
                results.append({"companion": "cadence", "ok": True, "action": "already-installed"})
                continue
            cmd = [sys.executable, "-m", "pip", "install", "git+https://github.com/chengqing198-lang/paper-ai-detector.git"]
            proc = runner(cmd, check=False)
            results.append({
                "companion": "cadence",
                "ok": proc.returncode == 0,
                "action": "installed" if proc.returncode == 0 else "failed",
            })
    return results


def _bootstrap_default_skill_dirs(home: Path, *, allow_host_cli_probe: bool) -> list[Path]:
    created: list[Path] = []
    targets = [home / d for d in AGENT_DIRS if (home / Path(d).parts[0]).is_dir()]
    if not targets and allow_host_cli_probe:
        if shutil.which("claude"):
            targets.append(home / ".claude" / "skills")
        if shutil.which("codex"):
            targets.append(home / ".codex" / "skills")
    if not targets:
        targets.append(home / ".agents" / "skills")
    for d in targets:
        d.mkdir(parents=True, exist_ok=True)
        created.append(d)
    return created


def run_setup(
    *,
    home: Path | None = None,
    repo: Path = REPO,
    preset: str | None = None,
    vault: Path | None = None,
    lead_model: str = "",
    worker_model: str = "",
    provider_backend: str = "",
    extras: str = "",
    companions: str = "",
    cpu_torch: bool = False,
    profile_out: Path | None = None,
    pointer_path: Path | None = None,
    enable_frontier_brain: bool = False,
    force_profile: bool = False,
    upgrade: bool = False,
    non_interactive: bool = False,
    apply_links: bool = True,
    input_fn=input,
    runner=subprocess.run,
) -> dict:
    """Guided one-command first-time initialization for RDS."""
    h = home or Path.home()
    ptr = pointer_path or (h / ".config" / "rds" / "profile_path")
    env = detect_environment(h, repo)
    print(format_env_report(env))

    interactive = (not non_interactive) and sys.stdin.isatty()
    chosen_preset = preset or "standard"
    if interactive and preset is None:
        raw = input_fn("1/4 Setup preset [minimal / standard / full] (default: standard): ").strip().lower()
        if raw in PRESETS:
            chosen_preset = raw

    chosen_extras = _parse_csv_choices(extras, ("core", "paper", "formal"))
    chosen_companions = _parse_csv_choices(companions, ("proofline", "obelisk", "cadence"))
    chosen_vault = vault
    chosen_lead = lead_model
    chosen_worker = worker_model
    if chosen_preset != "minimal" and interactive:
        if not extras and env.get("missing_extras"):
            miss_str = ", ".join(env["missing_extras"])
            raw_ex = input_fn(
                f"2/4 Install missing Python extras ({miss_str})? [none / paper / formal / all] (Enter to skip): "
            ).strip()
            if raw_ex:
                chosen_extras = _parse_csv_choices(raw_ex, ("core", "paper", "formal"))
        if not companions and env.get("missing_companions"):
            comp_str = ", ".join(env["missing_companions"])
            raw_cp = input_fn(
                f"3/4 Install optional companions ({comp_str})? [none / proofline / obelisk / cadence / all] (Enter to skip): "
            ).strip()
            if raw_cp:
                chosen_companions = _parse_csv_choices(raw_cp, ("proofline", "obelisk", "cadence"))
        if chosen_vault is None:
            raw_v = input_fn("4/4 Optional Obsidian/notes vault folder (Enter to skip): ").strip()
            if raw_v:
                chosen_vault = Path(raw_v).expanduser()
        if not chosen_worker:
            chosen_worker = input_fn(
                f"    Optional worker model override (Enter to use {env.get('detected_provider', 'codex')} default): "
            ).strip()

    extra_results = install_python_extras(chosen_extras, env_info=env, runner=runner)
    for r in extra_results:
        print(f"extras[{r['group']}]: {r['action']}" + (f" ({', '.join(r['packages'])})" if r["packages"] else ""))

    companion_results = install_companions(chosen_companions, env_info=env, cpu_torch=cpu_torch, runner=runner)
    for r in companion_results:
        detail = f" — {r['detail']}" if r.get("detail") else ""
        print(f"companion[{r['companion']}]: {r['action']}{detail}")

    profile_state, profile_file = "skipped", None
    if chosen_preset != "minimal":
        target_profile = profile_out or (h / ".config" / "rds" / "profile.json")
        if upgrade:
            profile_state, profile_file, added_keys = upgrade_local_profile(target_profile, pointer_path=ptr, vault=chosen_vault)
            print(f"profile: {profile_state} ({profile_file}; updated={added_keys})")
        else:
            profile_state, profile_file = write_local_profile(
                target_profile, pointer_path=ptr, vault=chosen_vault,
                lead_model=chosen_lead, worker_model=chosen_worker,
                provider_backend=provider_backend, enable_frontier_brain=enable_frontier_brain, force=force_profile,
            )
            print(f"profile: {profile_state} ({profile_file})")

    magpie = find_magpie() if home is None else None
    steps = plan(h, repo, magpie)
    if apply_links and not steps and magpie is None:
        created_dirs = _bootstrap_default_skill_dirs(h, allow_host_cli_probe=(home is None))
        print("skills: created " + ", ".join(str(d) for d in created_dirs))
        steps = plan(h, repo, magpie)
    if apply_links and steps:
        apply(steps, magpie, repo)
    elif not steps:
        print("skills: no agent skill folder found yet; create e.g. ~/.claude/skills then rerun `python scripts/bootstrap.py setup --yes`")

    cli_shim = None
    if apply_links:
        cli_shim = install_global_cli_shim(repo=repo, home=h)
        status_note = "on PATH" if cli_shim["on_path"] else f"add {cli_shim['bin_dir']} to PATH"
        print(f"cli: installed {cli_shim['shim_path']} ({status_note})")

    if chosen_preset == "full":
        print("optional hooks (add to your agent settings if desired):")
        print(f"  UserPromptSubmit -> python {(repo / 'scripts/skill_router.py').as_posix()} claude")
        print(f"  PreInvocation    -> python {(repo / 'scripts/skill_router.py').as_posix()} agy")

    vault_hint = f" --vault {chosen_vault.as_posix()}" if chosen_vault else ""
    print(f"next: rds init path/to/your-project --mode probe{vault_hint}")
    install_ok = all(r["ok"] for r in extra_results) and all(
        r["ok"] or r["action"] == "skipped-prerequisite" for r in companion_results
    )
    return {
        "ok": env["python"]["ok"] and install_ok,
        "preset": chosen_preset,
        "detected_provider": env.get("detected_provider", "codex"),
        "profile_state": profile_state,
        "profile_path": str(profile_file) if profile_file else "",
        "cli_shim": cli_shim,
        "extras": extra_results,
        "companions": companion_results,
        "steps": len(steps),
    }


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    setup_mode = False
    if raw_argv and raw_argv[0] == "setup":
        setup_mode = True
        raw_argv = raw_argv[1:]

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--setup", action="store_true", help="run guided first-time setup wizard")
    ap.add_argument("--report-json", action="store_true", help="print non-mutating JSON environment & companion report for coding agents")
    ap.add_argument("--yes", "-y", action="store_true", help="accept non-interactive defaults during setup")
    ap.add_argument("--preset", choices=PRESETS, default=None, help="setup preset (minimal / standard / full)")
    ap.add_argument("--provider", choices=rds_profile.VALID_BACKENDS, default="", help="worker/reviewer backend override for local profile")
    ap.add_argument("--extras", default="", help="comma-separated Python extras to install: core,paper,formal,all")
    ap.add_argument("--install-companions", default="", help="comma-separated companions to install: proofline,obelisk,all")
    ap.add_argument("--cpu-torch", action="store_true", help="install CPU PyTorch before proofline when torch is absent")
    ap.add_argument("--lead-model", default="", help="optional lead model alias for local profile")
    ap.add_argument("--worker-model", default="", help="optional engineering-worker model name for local profile")
    ap.add_argument("--profile-out", type=Path, default=None, help="custom destination path for local profile.json")
    ap.add_argument("--enable-frontier-brain", action="store_true", help="opt in to automated External Frontier Brain PreInvocation alignment (default: off)")
    ap.add_argument("--force-profile", action="store_true", help="overwrite existing local profile pointer during setup")
    ap.add_argument("--upgrade", action="store_true", help="non-destructively backfill new guardrails and bump rds_version on existing profile")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--init-project", type=Path, help="onboard a project directory with zero glue scripts")
    ap.add_argument("--name", help="project name in Obsidian 项目.json")
    ap.add_argument("--mode", choices=("probe", "paper", "program"), default="paper")
    ap.add_argument(
        "--domain",
        default="ml",
        help="research domain pack: ml | math | systems (alias: infra) | science | general (default: ml)",
    )
    ap.add_argument("--role", choices=("research", "tool"), default="research")
    ap.add_argument("--vault", type=Path, default=None, help="optional Obsidian/notes vault root")
    ap.add_argument("--paper-dir", type=Path, default=None)
    ap.add_argument("--shared-repo", type=Path, default=None)
    ap.add_argument("--memory-dir", type=Path, default=None)
    args = ap.parse_args(raw_argv)

    if args.report_json:
        print(json.dumps(detect_environment(repo=REPO), ensure_ascii=False, indent=2))
        return 0

    if setup_mode or args.setup:
        res = run_setup(
            preset=args.preset, vault=args.vault, lead_model=args.lead_model,
            worker_model=args.worker_model, provider_backend=args.provider,
            extras=args.extras, companions=args.install_companions, cpu_torch=args.cpu_torch,
            profile_out=args.profile_out, enable_frontier_brain=args.enable_frontier_brain,
            force_profile=args.force_profile, upgrade=args.upgrade, non_interactive=args.yes,
        )
        rc = subprocess.run([sys.executable, "-B", str(REPO / "scripts/check_routes.py"), "--repo-only"], check=False).returncode
        return 0 if (res["ok"] and rc == 0) else 1

    if args.init_project:
        vault = args.vault
        if vault is None and (configured := rds_profile.profile_str("vault", "").strip()):
            vault = Path(configured).expanduser()
        name = args.name or args.init_project.resolve().name
        try:
            dom = bootstrap_profile.rds_domains.normalize_domain(args.domain, strict=True)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        res = init_project(
            args.init_project, name=name, mode=args.mode, domain=dom, vault=vault, role=args.role,
            paper_dir=args.paper_dir, shared_repo=args.shared_repo, memory_dir=args.memory_dir,
        )
        scope = f"vault={vault}" if vault else "standalone (no vault)"
        dom_tag = f"/{dom}" if dom != "ml" else ""
        print(f"INIT_PROJECT {'OK' if res['ok'] else 'FAIL'} {name} ({args.mode}{dom_tag}, {scope}) -> {res['brief']}")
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
    subprocess.run([sys.executable, "-B", str(REPO / "scripts/check_routes.py"), "--repo-only"])
    print("next: python scripts/bootstrap.py --init-project path/to/your-project --mode probe")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
