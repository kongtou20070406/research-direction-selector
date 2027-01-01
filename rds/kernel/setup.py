"""First-time setup, global CLI shim installer, and zero-glue project onboarding for RDS (0 LLM tokens)."""

from __future__ import annotations

import argparse
import importlib
import importlib.util
import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

import rds.kernel.fs as _fs
import rds.kernel.profile as _profile
import rds.kernel.routes_check as _routes_check
import rds.kernel.sync as _sync_mod

rds_profile = _profile


def _sync():
    return _sync_mod

REPO = Path(__file__).resolve().parents[2]
_auto_detect_frontier_worker = _profile._auto_detect_frontier_worker
write_local_profile = _profile.write_local_profile
upgrade_local_profile = _profile.upgrade_local_profile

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
        "install": 'pip install "git+https://github.com/kongtou20070406/proofline.git"',
        "summary": "C++23 / zero-GPU PyTorch Roofline profiler, editable source exporter, and optimization planner",
    },
    "obelisk": {
        "repo": "https://github.com/tommy0103/obelisk",
        "install": "npm install -g @obelisk-apps/cli",
        "summary": "cross-session SQLite transcript & evidence recall CLI (Node >=22.13)",
    },
    "cadence": {
        "repo": "https://github.com/chengqing198-lang/paper-ai-detector",
        "install": 'pip install "git+https://github.com/chengqing198-lang/paper-ai-detector.git"',
        "summary": "pure-CPU lexicon-blind 1D wavelet paragraph cadence advisory detector (HoloCadence-1D)",
    },
}


def _try_import(mod_name: str) -> Any | None:
    try:
        return importlib.import_module(mod_name)
    except Exception:
        return None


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


def find_magpie() -> Path | None:
    hit = shutil.which("magpie")
    if hit:
        return Path(hit)
    local = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "magpie" / "magpie.exe"
    return local if local.is_file() else None


def skills(repo: Path = REPO) -> list[str]:
    return sorted(p.name for p in (repo / "skills").iterdir() if (p / "SKILL.md").is_file())


def plan(home: Path, repo: Path = REPO, magpie: Path | None = None) -> list[tuple[str, Path, Path]]:
    dirs = [home / ".agents" / "skills"] if magpie else [home / d for d in AGENT_DIRS if (home / d).is_dir()]
    out = []
    for name in skills(repo):
        target = repo / "skills" / name
        for d in dirs:
            link = d / name
            state = _sync_mod.link_state(link, target)
            action = {"linked": "ok", "missing": "link"}.get(state, "skip-existing")
            if magpie and (home / ".config" / "magpie" / "library" / "skills" / name).exists():
                action = "ok"
            out.append((action, link, target))
    return out


def apply(steps: list[tuple[str, Path, Path]], magpie: Path | None, repo: Path = REPO) -> int:
    handed = []
    for action, link, target in steps:
        if action == "link":
            _sync_mod.make_link(link, target)
            handed.append(link.name)
            print(f"linked {link} -> {target}")
        elif action == "skip-existing":
            print(f"left alone {link}: a folder with this name exists; compare it with {target} before replacing it")
    if magpie and handed:
        subprocess.run([str(magpie), "library", "skill", "hand-over", *handed], check=False)
        print("magpie: tick the agents that should get these skills on the app's Library page, then run `magpie library sync`")
    _sync_mod.install_hook(repo)
    return 0


def install_global_cli_shim(
    repo: Path = REPO,
    bin_dir: Path | None = None,
    *,
    home: Path | None = None,
    platform_name: str | None = None,
    python_exe: str | None = None,
) -> dict[str, Any]:
    """Install a portable global `rds` CLI shim into ~/.local/bin (Windows .cmd / POSIX sh)."""
    h = Path(home) if home is not None else Path.home()
    target_dir = Path(bin_dir) if bin_dir is not None else (h / ".local" / "bin")
    target_dir.mkdir(parents=True, exist_ok=True)
    is_win = (platform_name if platform_name is not None else os.name) == "nt"
    py = str(python_exe or sys.executable)
    cli_path = str((Path(repo).resolve() / "scripts" / "rds_cli.py"))
    if is_win:
        shim = target_dir / "rds.cmd"
        body = f'@echo off\r\nset PYTHONDONTWRITEBYTECODE=1\r\n"{py}" -E -s -X utf8 -B "{cli_path}" %*\r\n'
        shim.write_bytes(body.encode("utf-8"))
    else:
        shim = target_dir / "rds"
        body = (
            "#!/bin/sh\n"
            "export PYTHONDONTWRITEBYTECODE=1\n"
            f'exec {shlex.quote(py)} -E -s -X utf8 -B {shlex.quote(cli_path)} "$@"\n'
        )
        shim.write_text(body, encoding="utf-8", newline="\n")
        try:
            shim.chmod(0o755)
        except OSError:
            pass
    raw_path = os.environ.get("PATH", "")
    norm_target = os.path.normcase(str(target_dir.resolve()))
    on_path = False
    for entry in raw_path.split(os.pathsep):
        if not entry.strip():
            continue
        try:
            if os.path.normcase(str(Path(entry).expanduser().resolve())) == norm_target:
                on_path = True
                break
        except OSError:
            continue
    hint = f"add {target_dir} to your PATH to run `rds` from any directory" if not on_path else f"`rds` is ready on PATH ({shim})"
    return {"ok": True, "shim_path": str(shim), "bin_dir": str(target_dir), "on_path": on_path, "hint": hint}


def _check_brief(project_dir: Path) -> tuple[bool, list[str]]:
    bp = project_dir / ".agents" / "brief.json"
    if not bp.is_file():
        return False, [f"missing {bp}"]
    cfg = _fs.read_json_safe(bp)
    if not isinstance(cfg, dict):
        return False, [f"unreadable JSON object in {bp}"]
    issues: list[str] = []
    for k in ("project", "mode"):
        if not str(cfg.get(k) or "").strip():
            issues.append(f"brief.json missing `{k}`")
    if cfg.get("notebook") and not (project_dir / str(cfg["notebook"])).is_file():
        issues.append(f"missing notebook file: {cfg['notebook']}")
    return not issues, issues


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
    repo: Path = REPO,
) -> dict[str, Any]:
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
        "probe": "- 灵感探针：用最简可复现实验、小反例或预言机基准快速验证关键假说，只报告实际跑过的结果。",
        "paper": "- 专题成文：正文与视觉由主模型负责；日常 arXiv 出 PDF，用 % gate-sorry/TBD 记清待补数，定稿前清零。",
        "program": "- 长期科学探索：开干前定好可证伪假说、干净基线和判错线；探索与修错免卡，正负发现沉淀入知识库。",
    }
    nb_path = proj / "NOTEBOOK.md"
    if not nb_path.exists():
        nb_path.write_text(
            "# Project Notebook\n\n"
            "<!-- Keep <=40 lines; update in place rather than appending logs. -->\n\n"
            "## Verified Core Mechanisms & Lemmas\n"
            "- (Record ablation-verified mechanisms, proved invariants, and what breaks when removed.)\n\n"
            "## Reusable Code, Formal & Eval Entrypoints\n"
            "- (List canonical reference/, engine/, eval/, or proof/benchmark paths; reuse before writing new scripts.)\n\n"
            "## Recent Probe Findings & Ruled-Out Pitfalls\n"
            "- (Jot down uncarded probe numbers, counterexamples, and dead ends immediately.)\n",
            encoding="utf-8",
        )

    brief_path = proj / ".agents" / "brief.json"
    if not brief_path.is_file() or not brief_path.read_text(encoding="utf-8").strip():
        brief_path.parent.mkdir(parents=True, exist_ok=True)
        cfg: dict[str, Any] = {
            "project": name, "mode": mode, "notebook": "NOTEBOOK.md",
            "knowledge": k_paths, "checklist": checklists[mode],
        }
        if memory_dir is not None:
            cfg["memory_dir"] = memory_dir.resolve().as_posix()
        brief_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    if shared_repo is not None:
        sroot = shared_repo.resolve()
        sroot.mkdir(parents=True, exist_ok=True)
        template = repo / "skills" / "research-gate" / "assets" / "shared-repo"
        if template.is_dir():
            for src in template.rglob("*"):
                if src.is_file():
                    dst = sroot / src.relative_to(template)
                    if not dst.exists():
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(src, dst)

    if role == "research":
        starters = {
            "GOAL.md": (
                f"# {name} — Research Goal\n\n- Mode: `{mode}`\n"
                "- Core problem & falsifiable criterion:\n"
                "  - (Define what counts as a real advance and what would falsify the current direction.)\n"
            ),
            "BELIEFS.md": (
                f"# {name} — Working Beliefs & Falsification Log\n\n"
                "| ID | Claim | Status | Evidence / Falsifier |\n|---|---|---|---|\n"
                "| B1 | (State first testable assumption) | open | (Link probe or run) |\n"
            ),
            "RESULTS.json": json.dumps({"project": name, "mode": mode, "metrics": {}}, ensure_ascii=False, indent=2) + "\n",
        }
        for fname, content in starters.items():
            fp = proj / fname
            if not fp.exists():
                fp.write_text(content, encoding="utf-8")

    reg_issues: list[str] = []
    if vroot is not None:
        data_dir = vroot / "知识库" / "_数据"
        lib = f"{name}成果库" if role == "research" else ""
        if lib:
            (vroot / lib / "论文草稿").mkdir(parents=True, exist_ok=True)
            home_md = vroot / lib / "00-总览（先看这页）.md"
            if not home_md.exists():
                home_md.write_text(f"# {name} 成果库总览\n\n- 项目模式：`{mode}`\n", encoding="utf-8")

        reg_path = data_dir / "项目.json"
        reg: dict[str, Any] | None = {}
        if reg_path.is_file():
            try:
                loaded = json.loads(reg_path.read_text(encoding="utf-8-sig"))
                if not isinstance(loaded, dict):
                    reg = None
                    reg_issues.append(f"registry {reg_path} root is {type(loaded).__name__} (expected JSON object); refused to overwrite")
                else:
                    reg = loaded
            except (OSError, ValueError) as exc:
                reg = None
                reg_issues.append(f"registry {reg_path} is corrupt or unreadable ({exc}); refused to overwrite")
        if reg is not None:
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
            _fs.atomic_write_json(reg_path, reg, indent=2, fsync=True)

    ok, issues = _check_brief(proj)
    return {"ok": ok and not reg_issues, "issues": [*issues, *reg_issues], "brief": brief_path, "registry": reg_path}


def _detect_node_version() -> dict:
    node_exe, npm_exe = shutil.which("node"), shutil.which("npm")
    if not node_exe:
        return {"ok": False, "version": "", "npm": bool(npm_exe)}
    win_kw = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)} if os.name == "nt" else {}
    try:
        proc = subprocess.run([node_exe, "--version"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=3, **win_kw)
        raw = (proc.stdout or "").strip().lstrip("vV")
        parts = tuple(int(x) for x in raw.split(".")[:3] if x.isdigit())
        return {"ok": len(parts) >= 2 and parts >= (22, 13), "version": raw, "npm": bool(npm_exe)}
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return {"ok": False, "version": "", "npm": bool(npm_exe)}


def _detect_python_extras() -> dict[str, dict[str, list[str]]]:
    out: dict[str, dict[str, list[str]]] = {}
    for group, pairs in PYTHON_EXTRAS.items():
        installed = [pip_n for pip_n, mod_n in pairs if importlib.util.find_spec(mod_n) is not None]
        missing = [pip_n for pip_n, mod_n in pairs if importlib.util.find_spec(mod_n) is None]
        out[group] = {"installed": installed, "missing": missing}
    return out


def _probe_resources_and_guard() -> tuple[dict[str, Any], dict[str, Any], str]:
    hw = _try_import("rds.compute.hardware")
    if hw is not None and hasattr(hw, "probe_machine_resources"):
        res = hw.probe_machine_resources()
        guard = hw.compute_resource_guard(res)
        return res, guard, hw.format_guard_summary(res, guard)
    ncpu = os.cpu_count() or 4
    res = {"cpu_count": ncpu}
    guard = {"max_cpu_threads": max(2, ncpu // 2), "process_priority": "below_normal", "vram_fraction": 0.75, "min_free_vram_gb": 4.0, "min_free_ram_gb": 4.0}
    return res, guard, f"cpu_threads<={guard['max_cpu_threads']}/{ncpu}"


def detect_environment(home: Path | None = None, repo: Path = REPO) -> dict:
    """Inspect local prerequisites and optional companion tools without mutating anything."""
    h = home or Path.home()
    magpie = find_magpie() if home is None else None
    agent_dirs = [d for d in AGENT_DIRS if (h / d).is_dir()]
    agent_roots = [d for d in AGENT_DIRS if (h / Path(d).parts[0]).is_dir()]
    existing_profile = _profile.resolve_profile_path() if home is None else None
    if existing_profile is None and (ptr := h / ".config" / "rds" / "profile_path").is_file():
        try:
            cand = Path(ptr.read_text(encoding="utf-8-sig").strip()).expanduser()
            if cand.is_file():
                existing_profile = cand
        except OSError:
            existing_profile = None

    pl_probe: dict | None = None
    has_proofline_hint = bool(shutil.which("proofline") or importlib.util.find_spec("proofline"))
    if has_proofline_hint or (repo / "rds" / "compute" / "proofline.py").is_file():
        pl_mod = _try_import("rds.compute.proofline")
        if pl_mod is not None and hasattr(pl_mod, "probe_proofline_capabilities"):
            try:
                pl_probe = pl_mod.probe_proofline_capabilities(repo_root=repo)
            except Exception:
                pl_probe = None
    proofline_ok = bool(pl_probe["usable"]) if isinstance(pl_probe, dict) else has_proofline_hint
    obelisk_ok = bool(shutil.which("obelisk"))
    cadence_ok = bool(shutil.which("paper-ai-detector") or importlib.util.find_spec("paper_ai_detector"))
    py_extras = _detect_python_extras()
    node_info = _detect_node_version()
    detected_provider = _profile.detect_provider_backend(home=h)
    machine_resources, recommended_guard, _ = _probe_resources_and_guard()
    recommended_storage = _fs.resolve_storage_guard(scan_scratch=False)
    existing_prof_data = _profile.load_profile(existing_profile) if existing_profile else {}
    upgrade_reinit = _profile.check_upgrade_reinit(existing_prof_data) if existing_profile else {
        "needed": False, "installed_version": _profile.current_rds_version(), "profile_version": "", "reason": "first_install", "missing_keys": [],
    }
    return {
        "python": {"ok": sys.version_info >= (3, 11), "version": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"},
        "git": bool(shutil.which("git")),
        "gh": bool(shutil.which("gh")),
        "magpie": str(magpie) if magpie else "",
        "agent_clis": {"codex": bool(shutil.which("codex")), "claude": bool(shutil.which("claude")), "magpie": bool(magpie)},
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
        "rds_version": _profile.current_rds_version(),
        "upgrade_reinit": upgrade_reinit,
        "python_extras": py_extras,
        "missing_extras": [g for g, info in py_extras.items() if info["missing"]],
        "missing_companions": [n for n, ok in (("proofline", proofline_ok), ("obelisk", obelisk_ok), ("cadence", cadence_ok)) if not ok],
        "companions_catalog": COMPANION_SPECS,
        "profile": str(existing_profile) if existing_profile else "",
        "skills_count": len(skills(repo)),
        "agent_onboarding_guide": {
            "step_1_inspect": "rds env",
            "step_2_confirm_with_human": [
                "Report auto-probed CPU/RAM/GPU and confirm resource guardrails.",
                "Confirm auto-probed SSD/HDD storage tiers and OS-drive scratch <=5 GB cap.",
                "Choose Python extras (paper, formal) and optional companions (proofline, obelisk, cadence).",
                "Optional vault folder (--vault) and first project folder/mode (probe, paper, or program).",
            ],
            "step_3_apply_non_interactive": "rds setup --yes [--extras paper,formal] [--install-companions proofline,obelisk,cadence] [--vault <dir>]",
            "step_4_verify": "rds doctor --env --no-tasks",
        },
    }


def format_env_report(env: dict) -> str:
    py = env["python"]
    agents = ", ".join(env["agent_dirs"]) if env["agent_dirs"] else (
        ", ".join(env.get("agent_roots") or []) + " (will create skills/)" if env.get("agent_roots") else "none yet (setup will create ~/.agents/skills)"
    )
    py_ex = env.get("python_extras") or {}
    ex_parts = [
        f"{g}:OK"
        if not (py_ex.get(g) or {}).get("missing")
        else f"{g}:missing({','.join((py_ex.get(g) or {}).get('missing') or [])})"
        for g in ("core", "paper", "formal")
    ]
    pl_cap = env.get("proofline_capabilities") if isinstance(env.get("proofline_capabilities"), dict) else {}
    if env["proofline"]:
        pl_lbl = f"OK (v{pl_cap['version']})" if pl_cap.get("version") else "OK"
    elif pl_cap.get("needs_native_rebuild"):
        pl_lbl = f"REBUILD_NEEDED (v{pl_cap.get('version') or '?'}; run `{pl_cap.get('rebuild_hint')}`)"
    else:
        pl_lbl = "not installed (--install-companions proofline)"
    _, _, guard_summary = _probe_resources_and_guard()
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
        f"  [HW  ] Auto Guard    : {guard_summary}",
        f"  [DISK] Storage Tiers : {_fs.format_storage_summary(env.get('recommended_storage_guard') or {})}",
        f"  [OPT ] XeLaTeX/PDF   : {'OK' if env['latex'] else 'not installed (only needed for paper PDF builds)'}",
        f"  [OPT ] GitHub CLI    : {'OK' if env['gh'] else 'not installed (optional)'}",
    ]
    if os.name == "nt":
        lines.append(f"  [OPT ] WSL           : {'OK' if env['wsl'] else 'not installed (optional for Colab pool)'}")
    lines.append(f"  [CONF] Local profile : {env['profile'] or 'not configured yet'}")
    return "\n".join(lines)


def _parse_csv_choices(raw: str, valid: tuple[str, ...]) -> list[str]:
    tokens = [t.strip().lower() for t in (raw or "").replace(";", ",").split(",") if t.strip()]
    if not tokens or tokens in (["none"], ["skip"]):
        return []
    if "all" in tokens:
        return list(valid)
    bad = [t for t in tokens if t not in valid]
    if bad:
        raise ValueError(f"unknown option(s) {bad}; expected subset of {valid} or 'all'")
    return list(dict.fromkeys(tokens))


def install_python_extras(groups: list[str], *, env_info: dict | None = None, runner=subprocess.run) -> list[dict]:
    if not groups:
        return []
    detected = (env_info or {}).get("python_extras") or _detect_python_extras()
    results, to_install = [], []
    for grp in groups:
        miss = list((detected.get(grp) or {}).get("missing") or [])
        if not miss:
            results.append({"group": grp, "packages": [], "ok": True, "action": "already-installed"})
        else:
            results.append({"group": grp, "packages": miss, "ok": True, "action": "pending"})
            to_install.extend(pkg for pkg in miss if pkg not in to_install)
    if not to_install:
        return results
    ok = runner([sys.executable, "-m", "pip", "install", *to_install], check=False).returncode == 0
    for item in results:
        if item["action"] == "pending":
            item["ok"] = ok
            item["action"] = "installed" if ok else "failed"
    return results


def install_companions(names: list[str], *, env_info: dict | None = None, cpu_torch: bool = False, runner=subprocess.run) -> list[dict]:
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
                runner([sys.executable, "-m", "pip", "install", "torch", "--index-url", "https://download.pytorch.org/whl/cpu"], check=False)
            ok = runner([sys.executable, "-m", "pip", "install", "git+https://github.com/kongtou20070406/proofline.git"], check=False).returncode == 0
            results.append({"companion": "proofline", "ok": ok, "action": "installed" if ok else "failed"})
        elif name == "obelisk":
            if info.get("obelisk"):
                results.append({"companion": "obelisk", "ok": True, "action": "already-installed"})
                continue
            npm_exe, node = shutil.which("npm"), info.get("node") or _detect_node_version()
            if not npm_exe or not node.get("ok"):
                results.append({
                    "companion": "obelisk", "ok": False, "action": "skipped-prerequisite",
                    "detail": f"Requires Node.js >=22.13 and npm (detected node={node.get('version') or 'missing'})",
                })
                continue
            ok = runner([npm_exe, "install", "-g", "@obelisk-apps/cli"], check=False).returncode == 0
            results.append({"companion": "obelisk", "ok": ok, "action": "installed" if ok else "failed"})
        elif name == "cadence":
            if info.get("cadence"):
                results.append({"companion": "cadence", "ok": True, "action": "already-installed"})
                continue
            ok = runner([sys.executable, "-m", "pip", "install", "git+https://github.com/chengqing198-lang/paper-ai-detector.git"], check=False).returncode == 0
            results.append({"companion": "cadence", "ok": ok, "action": "installed" if ok else "failed"})
    return results


def _bootstrap_default_skill_dirs(home: Path, *, allow_host_cli_probe: bool) -> list[Path]:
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
    return targets


def run_setup(
    *, home: Path | None = None, repo: Path = REPO, preset: str | None = None, vault: Path | None = None,
    lead_model: str = "", worker_model: str = "", provider_backend: str = "", extras: str = "",
    companions: str = "", cpu_torch: bool = False, profile_out: Path | None = None, pointer_path: Path | None = None,
    enable_frontier_brain: bool = False, force_profile: bool = False, upgrade: bool = False,
    non_interactive: bool = False, apply_links: bool = True, input_fn=input, runner=subprocess.run,
) -> dict:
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
    chosen_vault, chosen_lead, chosen_worker = vault, lead_model, worker_model
    if chosen_preset != "minimal" and interactive:
        if not extras and env.get("missing_extras"):
            if raw_ex := input_fn(f"2/4 Install missing Python extras ({', '.join(env['missing_extras'])})? [none / paper / formal / all]: ").strip():
                chosen_extras = _parse_csv_choices(raw_ex, ("core", "paper", "formal"))
        if not companions and env.get("missing_companions"):
            if raw_cp := input_fn(f"3/4 Install optional companions ({', '.join(env['missing_companions'])})? [none / proofline / obelisk / cadence / all]: ").strip():
                chosen_companions = _parse_csv_choices(raw_cp, ("proofline", "obelisk", "cadence"))
        if chosen_vault is None:
            if raw_v := input_fn("4/4 Optional Obsidian/notes vault folder (Enter to skip): ").strip():
                chosen_vault = Path(raw_v).expanduser()
        if not chosen_worker:
            chosen_worker = input_fn(f"    Optional worker model override (Enter for {env.get('detected_provider', 'codex')} default): ").strip()

    extra_results = install_python_extras(chosen_extras, env_info=env, runner=runner)
    for r in extra_results:
        print(f"extras[{r['group']}]: {r['action']}" + (f" ({', '.join(r['packages'])})" if r["packages"] else ""))
    companion_results = install_companions(chosen_companions, env_info=env, cpu_torch=cpu_torch, runner=runner)
    for r in companion_results:
        print(f"companion[{r['companion']}]: {r['action']}" + (f" — {r['detail']}" if r.get("detail") else ""))

    profile_state, profile_file = "skipped", None
    if chosen_preset != "minimal":
        target_profile = profile_out or (h / ".config" / "rds" / "profile.json")
        if upgrade:
            profile_state, profile_file, added_keys = upgrade_local_profile(target_profile, pointer_path=ptr, vault=chosen_vault)
            print(f"profile: {profile_state} ({profile_file}; updated={added_keys})")
        else:
            profile_state, profile_file = write_local_profile(
                target_profile, pointer_path=ptr, vault=chosen_vault, lead_model=chosen_lead, worker_model=chosen_worker,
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
        print("skills: no agent skill folder found yet; create e.g. ~/.claude/skills then rerun `rds setup --yes`")

    cli_shim = install_global_cli_shim(repo=repo, home=h) if apply_links else None
    if cli_shim:
        status_note = "on PATH" if cli_shim["on_path"] else f"add {cli_shim['bin_dir']} to PATH"
        print(f"cli: installed {cli_shim['shim_path']} ({status_note})")
    if chosen_preset == "full":
        print("optional hooks (add to your agent settings if desired):")
        print("  SessionStart  -> rds memory wake --client agy --format hook")
        print("  PreInvocation -> rds hook pre-invocation --client agy")

    vault_hint = f" --vault {chosen_vault.as_posix()}" if chosen_vault else ""
    print(f"next: rds init path/to/your-project --mode probe{vault_hint}")
    install_ok = all(r["ok"] for r in extra_results) and all(r["ok"] or r["action"] == "skipped-prerequisite" for r in companion_results)
    return {
        "ok": env["python"]["ok"] and install_ok, "preset": chosen_preset,
        "detected_provider": env.get("detected_provider", "codex"), "profile_state": profile_state,
        "profile_path": str(profile_file) if profile_file else "", "cli_shim": cli_shim,
        "extras": extra_results, "companions": companion_results, "steps": len(steps),
    }


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    setup_mode = False
    if raw_argv and raw_argv[0] == "setup":
        setup_mode = True
        raw_argv = raw_argv[1:]

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--setup", action="store_true")
    ap.add_argument("--report-json", action="store_true")
    ap.add_argument("--yes", "-y", action="store_true")
    ap.add_argument("--preset", choices=PRESETS, default=None)
    ap.add_argument("--provider", choices=_profile.VALID_BACKENDS, default="")
    ap.add_argument("--extras", default="")
    ap.add_argument("--install-companions", default="")
    ap.add_argument("--cpu-torch", action="store_true")
    ap.add_argument("--lead-model", default="")
    ap.add_argument("--worker-model", default="")
    ap.add_argument("--profile-out", type=Path, default=None)
    ap.add_argument("--enable-frontier-brain", action="store_true")
    ap.add_argument("--force-profile", action="store_true")
    ap.add_argument("--upgrade", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--init-project", type=Path)
    ap.add_argument("--name")
    ap.add_argument("--mode", choices=("probe", "paper", "program"), default="paper")
    ap.add_argument("--role", choices=("research", "tool"), default="research")
    ap.add_argument("--vault", type=Path, default=None)
    ap.add_argument("--paper-dir", type=Path, default=None)
    ap.add_argument("--shared-repo", type=Path, default=None)
    ap.add_argument("--memory-dir", type=Path, default=None)
    args = ap.parse_args(raw_argv)

    if args.report_json:
        print(json.dumps(detect_environment(repo=REPO), ensure_ascii=False, indent=2))
        return 0
    if setup_mode or args.setup:
        res = run_setup(
            preset=args.preset, vault=args.vault, lead_model=args.lead_model, worker_model=args.worker_model,
            provider_backend=args.provider, extras=args.extras, companions=args.install_companions,
            cpu_torch=args.cpu_torch, profile_out=args.profile_out, enable_frontier_brain=args.enable_frontier_brain,
            force_profile=args.force_profile, upgrade=args.upgrade, non_interactive=args.yes,
        )
        rc = _routes_check.main(["--repo-only"])
        return 0 if (res["ok"] and rc == 0) else 1
    if args.init_project:
        vault = args.vault
        if vault is None and (configured := _profile.profile_str("vault", "").strip()):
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
        print("plan only; rerun with --apply (or run `rds setup` for guided setup)")
        return 0
    rc = apply(steps, magpie)
    _routes_check.main(["--repo-only"])
    print("next: rds init path/to/your-project --mode probe")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
