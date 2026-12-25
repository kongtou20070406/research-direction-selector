"""Distributed update & companion federation engine (`rds ops update` / `rds update`).

Reads declarative `companions.json`, probes local/upstream versions, native-engine health
(including Proofline v2.3+ C++23 extensions), and self-hosted companion skills, and applies
fast-forward-only updates safely (fail-closed on dirty working trees or pinned versions).
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
OPS_DIR = REPO_ROOT / "extras" / "ops"
for _p in (str(SCRIPTS_DIR), str(OPS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import ops_common  # noqa: E402
import rds_fs_util  # noqa: E402
import rds_profile  # noqa: E402
import sync_skills  # noqa: E402

COMPANIONS_MANIFEST = REPO_ROOT / "companions.json"
_WIN_NO_WINDOW = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)} if os.name == "nt" else {}
_VER_NUM_RE = re.compile(r"(\d+)\.(\d+)(?:\.(\d+))?")
_PYPROJECT_VER_RE = re.compile(r'^\s*version\s*=\s*"([^"]+)"', re.M)


def load_companions_manifest(repo_root: Path = REPO_ROOT) -> dict[str, Any]:
    path = repo_root / "companions.json"
    if not path.is_file():
        return {"schema": "rds-companions/v1", "self": {"name": "rds", "branch": "main"}, "companions": {}}
    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(raw, dict):
        raise ValueError(f"companions.json root must be a JSON object: {path}")
    return raw


def _parse_semver(raw: str) -> tuple[int, int, int] | None:
    return rds_fs_util.parse_semver(raw, strict=True)


def _version_meets_min(actual: str, minimum: str) -> bool | None:
    if not minimum:
        return True
    a = _parse_semver(actual)
    b = _parse_semver(minimum)
    if a is None or b is None:
        return None
    return a >= b


def _run_cmd(
    argv: list[str],
    *,
    cwd: Path | None = None,
    timeout: int = 120,
    runner=subprocess.run,
) -> subprocess.CompletedProcess[str]:
    kw: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": timeout,
        "check": False,
        **_WIN_NO_WINDOW,
    }
    if cwd is not None:
        kw["cwd"] = str(cwd)
    return runner(argv, **kw)


def _git_info(repo: Path, *, online: bool = False, branch: str = "", runner=subprocess.run) -> dict[str, Any]:
    info: dict[str, Any] = {
        "is_git": False,
        "branch": "",
        "head": "",
        "dirty": False,
        "dirty_count": 0,
        "remote_head": "",
        "ahead": None,
        "behind": None,
        "online_error": "",
    }
    if not repo.is_dir():
        return info
    chk = _run_cmd(["git", "-C", str(repo), "rev-parse", "--is-inside-work-tree"], timeout=10, runner=runner)
    if chk.returncode != 0 or (chk.stdout or "").strip().lower() != "true":
        return info
    info["is_git"] = True
    br = _run_cmd(["git", "-C", str(repo), "rev-parse", "--abbrev-ref", "HEAD"], timeout=10, runner=runner)
    info["branch"] = (br.stdout or "").strip() if br.returncode == 0 else ""
    hd = _run_cmd(["git", "-C", str(repo), "rev-parse", "--short", "HEAD"], timeout=10, runner=runner)
    info["head"] = (hd.stdout or "").strip() if hd.returncode == 0 else ""
    st = _run_cmd(["git", "-C", str(repo), "status", "--porcelain"], timeout=10, runner=runner)
    dirty_lines = [ln for ln in (st.stdout or "").splitlines() if ln.strip()]
    info["dirty_count"] = len(dirty_lines)
    info["dirty"] = bool(dirty_lines)

    if online:
        target_br = branch or info["branch"] or "main"
        ls = _run_cmd(["git", "-C", str(repo), "ls-remote", "origin", f"refs/heads/{target_br}"], timeout=15, runner=runner)
        if ls.returncode == 0 and (ls.stdout or "").strip():
            remote_full = (ls.stdout or "").strip().splitlines()[0].split()[0]
            info["remote_head"] = remote_full[:7]
            full_local = _run_cmd(["git", "-C", str(repo), "rev-parse", "HEAD"], timeout=10, runner=runner)
            local_full = (full_local.stdout or "").strip()
            if local_full == remote_full:
                info["ahead"] = 0
                info["behind"] = 0
            else:
                fetch = _run_cmd(["git", "-C", str(repo), "fetch", "--quiet", "origin", target_br], timeout=30, runner=runner)
                if fetch.returncode == 0:
                    cnt = _run_cmd(
                        ["git", "-C", str(repo), "rev-list", "--left-right", "--count", "HEAD...FETCH_HEAD"],
                        timeout=10,
                        runner=runner,
                    )
                    parts = (cnt.stdout or "").strip().split()
                    if cnt.returncode == 0 and len(parts) == 2 and all(x.isdigit() for x in parts):
                        info["ahead"] = int(parts[0])
                        info["behind"] = int(parts[1])
                else:
                    info["online_error"] = (fetch.stderr or fetch.stdout or "git fetch failed").strip()[:160]
        elif ls.returncode != 0:
            info["online_error"] = (ls.stderr or ls.stdout or "git ls-remote failed").strip()[:160]
    return info


def _read_pyproject_version(root: Path) -> str:
    pp = root / "pyproject.toml"
    if not pp.is_file():
        return ""
    m = _PYPROJECT_VER_RE.search(pp.read_text(encoding="utf-8-sig", errors="replace"))
    return m.group(1).strip() if m else ""


def _resolve_companion_override(profile: dict[str, Any], name: str) -> dict[str, Any]:
    comps = profile.get("companions")
    if isinstance(comps, dict) and isinstance(comps.get(name), dict):
        return dict(comps[name])
    return {}


def _find_local_companion_root(
    name: str, spec: dict[str, Any], *, repo_root: Path, profile: dict[str, Any]
) -> Path | None:
    ov = _resolve_companion_override(profile, name)
    if ov.get("root"):
        p = Path(str(ov["root"])).expanduser()
        if p.is_dir():
            return p.resolve()
    for env_key in spec.get("env_root_keys") or []:
        raw = os.environ.get(str(env_key), "").strip()
        if raw and raw.lower() not in {"0", "false", "none", "off"}:
            p = Path(raw).expanduser()
            if p.is_dir():
                return p.resolve()
    prof_key = str(spec.get("profile_root_key") or "").strip()
    if prof_key and profile.get(prof_key):
        p = Path(str(profile[prof_key])).expanduser()
        if p.is_dir():
            return p.resolve()
    parent = repo_root.resolve().parent
    for dirname in spec.get("local_dir_names") or []:
        cand = parent / str(dirname)
        if cand.is_dir():
            return cand.resolve()
    return None


def _cli_version(cli_bin: str, *, runner=subprocess.run) -> str:
    if not cli_bin:
        return ""
    try:
        proc = _run_cmd([cli_bin, "--version"], timeout=5, runner=runner)
        out = (proc.stdout or proc.stderr or "").strip()
        m = _VER_NUM_RE.search(out)
        return m.group(0) if m else out[:40]
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _inspect_skill_link(skill_name: str, skill_src: Path, *, home: Path | None = None) -> dict[str, Any]:
    base = home or Path.home()
    agent_dirs = [base / Path(d[2:]) for d in sync_skills.DIRECT_AGENT_SKILL_DIRS if (base / Path(d[2:])).is_dir()]
    if not agent_dirs:
        agent_dirs = [base / ".agents" / "skills"]
    targets: list[dict[str, str]] = []
    for adir in agent_dirs:
        link = adir / skill_name
        state = sync_skills.link_state(link, skill_src)
        targets.append({"path": str(link), "state": state})
    all_linked = bool(targets) and all(t["state"] == "linked" for t in targets)
    return {
        "skill_name": skill_name,
        "source": str(skill_src),
        "all_linked": all_linked,
        "targets": targets,
    }


def sync_companion_skills(
    *,
    repo_root: Path = REPO_ROOT,
    profile: dict[str, Any] | None = None,
    home: Path | None = None,
    dry_run: bool = False,
) -> list[dict[str, Any]]:
    """Link companion-owned self-hosted skills (e.g. `proofline/skills/proofline`) without clobbering custom dirs."""
    manifest = load_companions_manifest(repo_root)
    prof = profile if profile is not None else rds_profile.load_profile()
    base = home or Path.home()
    agent_dirs = [base / Path(d[2:]) for d in sync_skills.DIRECT_AGENT_SKILL_DIRS if (base / Path(d[2:])).is_dir()]
    if not agent_dirs:
        agent_dirs = [base / ".agents" / "skills"]

    results: list[dict[str, Any]] = []
    for name, spec in (manifest.get("companions") or {}).items():
        skill_name = str(spec.get("skill_name") or "").strip()
        skill_rel = str(spec.get("skill_rel_path") or "").strip()
        if not skill_name or not skill_rel:
            continue
        local_root = _find_local_companion_root(name, spec, repo_root=repo_root, profile=prof)
        src: Path | None = None
        if local_root and (local_root / skill_rel / "SKILL.md").is_file():
            src = (local_root / skill_rel).resolve()
        elif name == "proofline":
            probe = ops_common.probe_proofline_capabilities(repo_root=repo_root)
            if probe.get("skill_dir") and (Path(probe["skill_dir"]) / "SKILL.md").is_file():
                src = Path(probe["skill_dir"]).resolve()
        if src is None:
            results.append({"companion": name, "skill": skill_name, "action": "source_missing", "ok": True})
            continue
        for adir in agent_dirs:
            link = adir / skill_name
            state = sync_skills.link_state(link, src)
            if state == "linked":
                results.append({"companion": name, "skill": skill_name, "target": str(link), "action": "already_linked", "ok": True})
            elif state == "missing":
                if not dry_run:
                    sync_skills.make_link(link, src)
                results.append(
                    {
                        "companion": name,
                        "skill": skill_name,
                        "target": str(link),
                        "source": str(src),
                        "action": "would_link" if dry_run else "linked",
                        "ok": True,
                    }
                )
            else:
                results.append(
                    {
                        "companion": name,
                        "skill": skill_name,
                        "target": str(link),
                        "action": f"skipped_{state}",
                        "ok": True,
                    }
                )
    return results


def _probe_self(
    repo_root: Path,
    *,
    online: bool,
    manifest: dict[str, Any],
    profile: dict[str, Any] | None = None,
    runner=subprocess.run,
) -> dict[str, Any]:
    self_spec = manifest.get("self") or {}
    branch = str(self_spec.get("branch") or "main")
    git_st = _git_info(repo_root, online=online, branch=branch, runner=runner)
    ver = _read_pyproject_version(repo_root)
    upg = rds_profile.check_upgrade_reinit(profile=profile, current_version=(ver or None))
    status = "up_to_date"
    if git_st["dirty"]:
        status = "dirty_blocked"
    elif isinstance(git_st["behind"], int) and git_st["behind"] > 0:
        status = "update_available"
    elif upg.get("requires_human") or upg.get("auto_upgradeable"):
        status = "profile_upgrade_pending"
    return {
        "name": "rds",
        "kind": "self",
        "installed": True,
        "usable": True,
        "version": ver,
        "local_root": str(repo_root.resolve()),
        "status": status,
        "git": git_st,
        "profile_upgrade": upg,
    }


def _probe_companion(
    name: str,
    spec: dict[str, Any],
    *,
    repo_root: Path,
    profile: dict[str, Any],
    home: Path | None,
    online: bool,
    runner=subprocess.run,
) -> dict[str, Any]:
    ov = _resolve_companion_override(profile, name)
    pinned = str(ov.get("pin") or "").strip()
    local_root = _find_local_companion_root(name, spec, repo_root=repo_root, profile=profile)
    git_st = _git_info(local_root, online=online, branch=str(spec.get("branch") or "main"), runner=runner) if local_root else None
    cli_name = str(spec.get("cli") or "").strip()
    cli_path = shutil.which(cli_name) if cli_name else None
    py_mod = str(spec.get("python_module") or "").strip()
    min_ver = str(spec.get("min_version") or "").strip()

    installed = False
    usable = False
    version = ""
    extra: dict[str, Any] = {}
    skill_status: dict[str, Any] | None = None

    if name == "proofline":
        probe = ops_common.probe_proofline_capabilities(repo_root=repo_root)
        installed = bool(probe["installed"] or local_root is not None)
        usable = bool(probe["usable"])
        version = str(probe.get("version") or (_read_pyproject_version(local_root) if local_root else ""))
        extra["capabilities"] = probe["capabilities"]
        extra["native_engine"] = probe["native_engine"]
        extra["needs_native_rebuild"] = probe["needs_native_rebuild"]
        extra["rebuild_hint"] = probe["rebuild_hint"]
        if probe.get("error"):
            extra["error"] = probe["error"]
        if probe.get("skill_dir") and (Path(probe["skill_dir"]) / "SKILL.md").is_file():
            skill_status = _inspect_skill_link(str(spec.get("skill_name") or "proofline"), Path(probe["skill_dir"]), home=home)
    else:
        mod_found = bool(py_mod and importlib.util.find_spec(py_mod) is not None)
        installed = bool(cli_path or mod_found or local_root is not None)
        usable = installed
        if local_root:
            version = _read_pyproject_version(local_root)
        if not version and cli_path:
            version = _cli_version(cli_path, runner=runner)

    compat = _version_meets_min(version, min_ver) if installed else None
    if not installed:
        status = "not_installed"
    elif pinned:
        status = "pinned"
    elif extra.get("needs_native_rebuild"):
        status = "rebuild_needed"
    elif not usable:
        status = "unhealthy"
    elif git_st and git_st["dirty"]:
        status = "dirty_blocked"
    elif git_st and isinstance(git_st["behind"], int) and git_st["behind"] > 0:
        status = "update_available"
    elif compat is False:
        status = "below_min_version"
    else:
        status = "up_to_date"

    return {
        "name": name,
        "kind": "companion",
        "repo": str(spec.get("repo") or ""),
        "installed": installed,
        "usable": usable,
        "version": version,
        "min_version": min_ver,
        "version_compatible": compat,
        "pinned": pinned,
        "local_root": str(local_root) if local_root else "",
        "cli_path": cli_path or "",
        "status": status,
        "git": git_st,
        "skill": skill_status,
        **extra,
    }


def check_updates(
    *,
    repo_root: Path = REPO_ROOT,
    only: list[str] | None = None,
    online: bool = False,
    profile: dict[str, Any] | None = None,
    home: Path | None = None,
    runner=subprocess.run,
) -> dict[str, Any]:
    """Inspect RDS and all registered companions without modifying anything."""
    manifest = load_companions_manifest(repo_root)
    prof = profile if profile is not None else rds_profile.load_profile()
    wanted = {x.strip().lower() for x in (only or []) if x.strip()}
    components: list[dict[str, Any]] = []
    if not wanted or "rds" in wanted:
        components.append(_probe_self(repo_root, online=online, manifest=manifest, profile=prof, runner=runner))
    for name, spec in (manifest.get("companions") or {}).items():
        if wanted and name.lower() not in wanted:
            continue
        components.append(
            _probe_companion(
                name, spec, repo_root=repo_root, profile=prof, home=home, online=online, runner=runner
            )
        )
    all_healthy = all(
        c["status"] in ("up_to_date", "pinned", "not_installed", "update_available", "profile_upgrade_pending")
        for c in components
    )
    return {
        "ok": all_healthy,
        "schema": manifest.get("schema", "rds-companions/v1"),
        "online": online,
        "components": components,
    }


def _changed_files_between(repo: Path, old_head: str, new_head: str, *, runner=subprocess.run) -> list[str]:
    if not old_head or not new_head or old_head == new_head:
        return []
    proc = _run_cmd(["git", "-C", str(repo), "diff", "--name-only", f"{old_head}..{new_head}"], timeout=15, runner=runner)
    return [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()] if proc.returncode == 0 else []


def apply_updates(
    *,
    repo_root: Path = REPO_ROOT,
    only: list[str] | None = None,
    sync_comp_skills: bool = True,
    dry_run: bool = False,
    profile: dict[str, Any] | None = None,
    home: Path | None = None,
    runner=subprocess.run,
) -> dict[str, Any]:
    """Safely fast-forward RDS and/or companions; fail closed on dirty trees or pinned versions."""
    manifest = load_companions_manifest(repo_root)
    prof = profile if profile is not None else rds_profile.load_profile()
    state = check_updates(repo_root=repo_root, only=only, online=False, profile=prof, home=home, runner=runner)
    actions: list[dict[str, Any]] = []
    any_fail = False

    for comp in state["components"]:
        name = comp["name"]
        if comp.get("pinned"):
            actions.append({"name": name, "ok": True, "action": "pinned", "detail": f"pinned to {comp['pinned']}"})
            continue
        if comp["kind"] == "self":
            git_st = comp.get("git") or {}
            if not git_st.get("is_git"):
                actions.append({"name": name, "ok": False, "action": "not_git", "detail": "RDS root is not a git repo"})
                any_fail = True
                continue
            if git_st.get("dirty"):
                actions.append(
                    {
                        "name": name,
                        "ok": False,
                        "action": "skipped_dirty",
                        "detail": f"{git_st['dirty_count']} uncommitted path(s); commit or stash first",
                    }
                )
                any_fail = True
                continue
            branch = str((manifest.get("self") or {}).get("branch") or git_st.get("branch") or "main")
            cur_branch = str(git_st.get("branch") or "").strip()
            if cur_branch and cur_branch != branch:
                actions.append(
                    {
                        "name": name,
                        "ok": False,
                        "action": "skipped_wrong_branch",
                        "detail": f"checked out on {cur_branch!r}, expected {branch!r}; switch branch before updating",
                    }
                )
                any_fail = True
                continue
            if dry_run:
                actions.append({"name": name, "ok": True, "action": "would_pull_and_sync", "branch": branch})
                continue
            pull = _run_cmd(["git", "-C", str(repo_root), "pull", "--ff-only", "origin", branch], timeout=60, runner=runner)
            if pull.returncode != 0:
                detail = (pull.stderr or pull.stdout or "git pull --ff-only failed").strip()[:220]
                actions.append({"name": name, "ok": False, "action": "pull_failed", "detail": detail})
                any_fail = True
                continue
            sync_skills.sync_copies(repo=repo_root, home=home)
            sync_skills.sync_commands_cli(repo=repo_root, home=home)
            sync_skills.auto_upgrade_local_profile(repo=repo_root)
            actions.append({"name": name, "ok": True, "action": "updated_and_synced", "branch": branch})
            continue

        spec = (manifest.get("companions") or {}).get(name) or {}
        local_root = Path(comp["local_root"]) if comp.get("local_root") else None
        git_st = comp.get("git") or {}
        if local_root and git_st.get("is_git"):
            if git_st.get("dirty"):
                actions.append(
                    {
                        "name": name,
                        "ok": False,
                        "action": "skipped_dirty",
                        "detail": f"{git_st['dirty_count']} uncommitted path(s) in {local_root}",
                    }
                )
                any_fail = True
                continue
            branch = str(spec.get("branch") or git_st.get("branch") or "main")
            if dry_run:
                actions.append({"name": name, "ok": True, "action": "would_pull_companion", "local_root": str(local_root)})
                continue
            old_head = str(git_st.get("head") or "")
            pull = _run_cmd(["git", "-C", str(local_root), "pull", "--ff-only", "origin", branch], timeout=60, runner=runner)
            if pull.returncode != 0:
                detail = (pull.stderr or pull.stdout or "git pull --ff-only failed").strip()[:220]
                actions.append({"name": name, "ok": False, "action": "pull_failed", "detail": detail})
                any_fail = True
                continue
            new_head_proc = _run_cmd(["git", "-C", str(local_root), "rev-parse", "--short", "HEAD"], timeout=10, runner=runner)
            new_head = (new_head_proc.stdout or "").strip()
            changed = _changed_files_between(local_root, old_head, new_head, runner=runner)
            markers = tuple(spec.get("native_build_markers") or ())
            need_build = bool(comp.get("needs_native_rebuild")) or any(
                Path(f).name in markers or f.endswith((".cpp", ".hpp", ".cc", ".h", ".cu")) for f in changed
            )
            rebuilt = False
            if need_build and spec.get("editable_rebuild_argv"):
                cmd = [
                    str(tok).replace("{python}", sys.executable).replace("{local_root}", str(local_root))
                    for tok in spec["editable_rebuild_argv"]
                ]
                bld = _run_cmd(cmd, cwd=local_root, timeout=300, runner=runner)
                if bld.returncode != 0:
                    detail = (bld.stderr or bld.stdout or "native rebuild failed").strip()[:240]
                    actions.append({"name": name, "ok": False, "action": "rebuild_failed", "detail": detail})
                    any_fail = True
                    continue
                rebuilt = True
            actions.append(
                {
                    "name": name,
                    "ok": True,
                    "action": "updated_and_rebuilt" if rebuilt else "updated",
                    "old_head": old_head,
                    "new_head": new_head,
                }
            )
        elif comp["installed"] and spec.get("upgrade_argv"):
            cmd = [str(tok).replace("{python}", sys.executable) for tok in spec["upgrade_argv"]]
            if dry_run:
                actions.append({"name": name, "ok": True, "action": "would_upgrade_pkg", "cmd": cmd})
                continue
            up = _run_cmd(cmd, timeout=300, runner=runner)
            ok_u = up.returncode == 0
            if not ok_u:
                any_fail = True
            actions.append(
                {
                    "name": name,
                    "ok": ok_u,
                    "action": "upgraded" if ok_u else "upgrade_failed",
                    "detail": "" if ok_u else (up.stderr or up.stdout or "")[-200:],
                }
            )
        else:
            actions.append({"name": name, "ok": True, "action": "skipped_not_installed"})

    skill_actions = (
        sync_companion_skills(repo_root=repo_root, profile=prof, home=home, dry_run=dry_run)
        if sync_comp_skills
        else []
    )
    return {
        "ok": not any_fail,
        "dry_run": dry_run,
        "actions": actions,
        "companion_skills": skill_actions,
    }


def _format_check_text(report: dict[str, Any]) -> str:
    lines = [f"RDS UPDATE CHECK [{'OK' if report['ok'] else 'WARN'}] (online={report['online']})"]
    for c in report["components"]:
        ver = c.get("version") or "-"
        git_s = ""
        if isinstance(c.get("git"), dict) and c["git"].get("is_git"):
            g = c["git"]
            git_s = f" git={g.get('branch') or '?'}@{g.get('head') or '?'}"
            if g.get("dirty"):
                git_s += f" dirty={g['dirty_count']}"
            elif isinstance(g.get("behind"), int):
                git_s += f" behind={g['behind']}"
        extra = ""
        if c.get("needs_native_rebuild"):
            extra = f" | REBUILD: {c.get('rebuild_hint')}"
        elif c.get("pinned"):
            extra = f" | pinned={c['pinned']}"
        elif isinstance(c.get("skill"), dict) and not c["skill"].get("all_linked"):
            extra = f" | skill `{c['skill']['skill_name']}` not linked"
        lines.append(f"  [{c['status']:20s}] {c['name']:10s} v={ver}{git_s}{extra}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="rds ops update",
        description="Distributed read-only check & safe fast-forward updater for RDS and companion tools.",
    )
    ap.add_argument("--check", action="store_true", help="Read-only status check across RDS and companions (default)")
    ap.add_argument("--apply", action="store_true", help="Apply safe fast-forward updates, native rebuilds, and skill sync")
    ap.add_argument("--online", action="store_true", help="Query git remotes during --check to report commits behind")
    ap.add_argument("--only", default="", help="Comma-separated subset of components (e.g. rds,proofline,obelisk,cadence)")
    ap.add_argument("--sync-companion-skills", action="store_true", help="Link companion-owned skills (e.g. proofline) only")
    ap.add_argument("--no-companion-skills", action="store_true", help="Skip companion skill linking during --apply")
    ap.add_argument("--dry-run", action="store_true", help="Preview --apply actions without modifying anything")
    ap.add_argument("--strict", action="store_true", help="Exit non-zero from --check when any component is not healthy")
    ap.add_argument("--json", action="store_true", help="Emit structured JSON output")
    args = ap.parse_args(argv)

    if args.check and args.apply:
        ap.error("--check and --apply are mutually exclusive")

    only_list = [x.strip() for x in args.only.split(",") if x.strip()] or None
    if args.sync_companion_skills and not args.apply:
        sk = sync_companion_skills(dry_run=args.dry_run)
        payload = {"ok": all(r.get("ok", True) for r in sk), "dry_run": args.dry_run, "companion_skills": sk}
        print(json.dumps(payload, ensure_ascii=False, indent=2) if args.json else f"COMPANION SKILLS: {len(sk)} target(s) checked")
        return 0 if payload["ok"] else 1

    if args.apply:
        res = apply_updates(
            only=only_list,
            sync_comp_skills=not args.no_companion_skills,
            dry_run=args.dry_run,
        )
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            lbl = "PASS" if res["ok"] else "WARN"
            print(f"RDS UPDATE APPLY [{lbl}] (dry_run={res['dry_run']})")
            for a in res["actions"]:
                det = f" — {a['detail']}" if a.get("detail") else ""
                print(f"  {a['name']:10s}: {a['action']}{det}")
        return 0 if res["ok"] else 1

    rep = check_updates(only=only_list, online=args.online)
    if args.json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        print(_format_check_text(rep))
    return 0 if (rep["ok"] or not args.strict) else 1


if __name__ == "__main__":
    raise SystemExit(main())
