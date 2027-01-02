"""Lean global CLI shim installer, skill linker, and zero-glue project onboarding (`rds init`)."""

from __future__ import annotations

import argparse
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
REPO = Path(__file__).resolve().parents[2]
_auto_detect_frontier_worker = _profile._auto_detect_frontier_worker
write_local_profile = _profile.write_local_profile
upgrade_local_profile = _profile.upgrade_local_profile
AGENT_DIRS = (".claude/skills", ".codex/skills", ".gemini/config/skills", ".agents/skills")


def _sync():
    return _sync_mod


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
    repo: Path = REPO, bin_dir: Path | None = None, *, home: Path | None = None,
    platform_name: str | None = None, python_exe: str | None = None,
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
        shim.write_bytes(f'@echo off\r\nset PYTHONDONTWRITEBYTECODE=1\r\n"{py}" -E -s -X utf8 -B "{cli_path}" %*\r\n'.encode("utf-8"))
    else:
        shim = target_dir / "rds"
        shim.write_text(f"#!/bin/sh\nexport PYTHONDONTWRITEBYTECODE=1\nexec {shlex.quote(py)} -E -s -X utf8 -B {shlex.quote(cli_path)} \"$@\"\n", encoding="utf-8", newline="\n")
        try:
            shim.chmod(0o755)
        except OSError:
            pass
    norm_target = os.path.normcase(str(target_dir.resolve()))
    on_path = False
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        if entry.strip():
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
    issues = [f"brief.json missing `{k}`" for k in ("project", "mode") if not str(cfg.get(k) or "").strip()]
    if cfg.get("notebook") and not (project_dir / str(cfg["notebook"])).is_file():
        issues.append(f"missing notebook file: {cfg['notebook']}")
    return not issues, issues


def init_project(
    project_dir: Path, *, name: str, mode: str, vault: Path | None = None, role: str = "research",
    paper_dir: Path | None = None, shared_repo: Path | None = None, memory_dir: Path | None = None, repo: Path = REPO,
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
        if (local_kb := data_dir / f"{name}.jsonl").is_file():
            k_paths.append(local_kb.as_posix())

    checklists = {
        "probe": "- 灵感探针：用最简可复现实验、小反例或预言机基准快速验证关键假说，只报告实际跑过的结果。",
        "paper": "- 专题成文：正文与视觉由主模型负责；日常 arXiv 出 PDF，用 % gate-sorry/TBD 记清待补数，定稿前清零。",
        "program": "- 长期科学探索：开干前定好可证伪假说、干净基线和判错线；探索与修错免卡，正负发现沉淀入知识库。",
    }
    nb_path = proj / "NOTEBOOK.md"
    if not nb_path.exists():
        nb_path.write_text(
            "# Project Notebook\n\n<!-- Keep <=40 lines; update in place rather than appending logs. -->\n\n"
            "## Verified Core Mechanisms & Lemmas\n- (Record ablation-verified mechanisms, proved invariants, and what breaks when removed.)\n\n"
            "## Reusable Code, Formal & Eval Entrypoints\n- (List canonical reference/, engine/, eval/, or proof/benchmark paths; reuse before writing new scripts.)\n\n"
            "## Recent Probe Findings & Ruled-Out Pitfalls\n- (Jot down uncarded probe numbers, counterexamples, and dead ends immediately.)\n",
            encoding="utf-8",
        )
    brief_path = proj / ".agents" / "brief.json"
    if not brief_path.is_file() or not brief_path.read_text(encoding="utf-8").strip():
        brief_path.parent.mkdir(parents=True, exist_ok=True)
        cfg: dict[str, Any] = {"project": name, "mode": mode, "notebook": "NOTEBOOK.md", "knowledge": k_paths, "checklist": checklists[mode]}
        if memory_dir is not None:
            cfg["memory_dir"] = memory_dir.resolve().as_posix()
        brief_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if shared_repo is not None:
        sroot = shared_repo.resolve()
        sroot.mkdir(parents=True, exist_ok=True)
        template = repo / "skills" / "research-gate" / "assets" / "shared-repo"
        if template.is_dir():
            for src in template.rglob("*"):
                if src.is_file() and not (dst := sroot / src.relative_to(template)).exists():
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, dst)
    if role == "research":
        starters = {
            "GOAL.md": f"# {name} — Research Goal\n\n- Mode: `{mode}`\n- Core problem & falsifiable criterion:\n  - (Define what counts as a real advance and what would falsify the current direction.)\n",
            "BELIEFS.md": f"# {name} — Working Beliefs & Falsification Log\n\n| ID | Claim | Status | Evidence / Falsifier |\n|---|---|---|---|\n| B1 | (State first testable assumption) | open | (Link probe or run) |\n",
            "RESULTS.json": json.dumps({"project": name, "mode": mode, "metrics": {}}, ensure_ascii=False, indent=2) + "\n",
        }
        for fname, content in starters.items():
            if not (fp := proj / fname).exists():
                fp.write_text(content, encoding="utf-8")
    reg_issues: list[str] = []
    if vroot is not None:
        data_dir = vroot / "知识库" / "_数据"
        lib = f"{name}成果库" if role == "research" else ""
        if lib:
            (vroot / lib / "论文草稿").mkdir(parents=True, exist_ok=True)
            if not (home_md := vroot / lib / "00-总览（先看这页）.md").exists():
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


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--init-project", type=Path)
    ap.add_argument("--name")
    ap.add_argument("--mode", choices=("probe", "paper", "program"), default="paper")
    ap.add_argument("--role", choices=("research", "tool"), default="research")
    ap.add_argument("--vault", type=Path, default=None)
    ap.add_argument("--paper-dir", type=Path, default=None)
    ap.add_argument("--shared-repo", type=Path, default=None)
    ap.add_argument("--memory-dir", type=Path, default=None)
    args = ap.parse_args(argv)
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
    for action, link, _ in steps:
        print(f"  {action:13s} {link}")
    if not args.apply:
        print("plan only; rerun with --apply")
        return 0
    rc = apply(steps, magpie)
    _routes_check.main(["--repo-only"])
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
