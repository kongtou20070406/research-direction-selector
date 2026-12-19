"""Keep the installed skills and this repo as one source.

Magpie distributes these skills. Its library entries are links (Windows junctions) to
``skills/<name>`` in this repo, it links them into the Claude and Codex routers, and it copies
them into the Gemini dir (agy, antigravity). Every location in ``sync_targets.json`` is
checked: ``links`` must resolve to this repo, ``copies`` must match it byte for byte (CRLF
aside), so an edit made anywhere shows up either in ``git status`` or here.

    python scripts/sync_skills.py              status: links, copies, git state (exit 1 if not in sync)
    python scripts/sync_skills.py link         turn missing or identical copies into links
    python scripts/sync_skills.py hook         install a pre-push hook that runs the repo checks

``link`` never overwrites: an install copy that differs from the repo is reported and left
alone until the difference is merged into the repo. Identical copies are moved to
``~/.skill-link-backups/<date>/`` before the link is created.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True

REPO = Path(__file__).resolve().parents[1]
TARGETS = Path(__file__).resolve().parent / "sync_targets.json"
IGNORED_NAMES = {"__pycache__", ".pytest_cache", ".magpie-library", ".git"}


DIRECT_AGENT_SKILL_DIRS = ("~/.claude/skills", "~/.codex/skills", "~/.gemini/config/skills", "~/.agents/skills")


def expand(p: str) -> Path:
    return Path(os.path.expanduser(p))


def _has_magpie_library(home: Path | None = None) -> bool:
    base = home or Path.home()
    if (base / ".config" / "magpie" / "library" / "skills").is_dir():
        return True
    if home is None:
        if shutil.which("magpie"):
            return True
        local = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "magpie" / "magpie.exe"
        if local.is_file():
            return True
    return False


def load_targets(
    path: Path = TARGETS,
    *,
    repo: Path = REPO,
    home: Path | None = None,
) -> tuple[dict[str, list[Path]], dict[str, list[Path]]]:
    if path == TARGETS and not _has_magpie_library(home):
        base = home or Path.home()
        skill_names = sorted(p.name for p in (repo / "skills").iterdir() if (p / "SKILL.md").is_file())
        active_dirs = [base / Path(d[2:]) for d in DIRECT_AGENT_SKILL_DIRS if (base / Path(d[2:])).is_dir()]
        if not active_dirs:
            active_dirs = [base / ".agents" / "skills"]
        links: dict[str, list[Path]] = {}
        for s in skill_names:
            existing = [d / s for d in active_dirs if (d / s).exists() or is_link(d / s)]
            links[s] = existing or [active_dirs[0] / s]
        return links, {}
    data = json.loads(path.read_text(encoding="utf-8"))
    links = {k: [expand(p) for p in v] for k, v in data.get("links", {}).items()}
    copies = {k: [expand(p) for p in v] for k, v in data.get("copies", {}).items()}
    return links, copies


def is_link(p: Path) -> bool:
    if p.is_symlink() or (hasattr(os.path, "isjunction") and os.path.isjunction(p)):
        return True
    if os.name == "nt" and p.exists():
        try:
            return bool(p.lstat().st_file_attributes & 0x400)  # FILE_ATTRIBUTE_REPARSE_POINT
        except OSError:
            return False
    return False


def make_link(link: Path, target: Path) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
    else:
        os.symlink(target, link, target_is_directory=True)


def _files(root: Path) -> dict[str, Path]:
    out = {}
    for f in root.rglob("*"):
        rel = f.relative_to(root)
        if any(part in IGNORED_NAMES for part in rel.parts):
            continue
        if f.suffix == ".pyc" or not f.is_file():
            continue
        out[rel.as_posix()] = f
    return out


def tree_diff(a: Path, b: Path) -> list[str]:
    """Relative paths that differ between two trees, ignoring CRLF and caches."""
    fa, fb = _files(a), _files(b)
    diffs = [f"only in install: {r}" for r in sorted(fa.keys() - fb.keys())]
    diffs += [f"only in repo: {r}" for r in sorted(fb.keys() - fa.keys())]
    for r in sorted(fa.keys() & fb.keys()):
        if fa[r].read_bytes().replace(b"\r\n", b"\n") != fb[r].read_bytes().replace(b"\r\n", b"\n"):
            diffs.append(f"differs: {r}")
    return diffs


def link_state(link: Path, target: Path) -> str:
    if is_link(link):
        try:
            return "linked" if link.resolve() == target.resolve() else "wrong-target"
        except OSError:
            return "broken-link"
    if link.is_dir():
        return "copy"
    return "missing"


def git(*args: str, repo: Path = REPO) -> str:
    win_kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8", **win_kw)
    return r.stdout.strip() if r.returncode == 0 else ""


def status(repo: Path = REPO, targets: Path = TARGETS, fetch: bool = False) -> int:
    links, copies = load_targets(targets)
    bad = 0
    for skill, places in links.items():
        for place in places:
            state = link_state(place, repo / "skills" / skill)
            note = ""
            if state == "copy":
                diffs = tree_diff(place, repo / "skills" / skill)
                note = f" ({len(diffs)} differences)" if diffs else " (identical; run `link`)"
            bad += state != "linked"
            print(f"{'OK ' if state == 'linked' else 'BAD'} link  {skill:20s} {state}{note}  {place}")
    for skill, places in copies.items():
        for place in places:
            if not place.is_dir():
                print(f"BAD copy  {skill:20s} missing  {place}")
                bad += 1
                continue
            diffs = tree_diff(place, repo / "skills" / skill)
            bad += bool(diffs)
            state = "matches repo" if not diffs else f"{len(diffs)} differences: run `magpie library sync`, or merge edits made in the copy into the repo first"
            print(f"{'OK ' if not diffs else 'BAD'} copy  {skill:20s} {state}  {place}")
    if targets == TARGETS:
        scripts_dir = str(repo / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        import rds_commands  # noqa: E402

        cmd_lines, cmd_bad = rds_commands.commands_status(repo)
        for line in cmd_lines:
            print(line)
        bad += cmd_bad
    if fetch:
        git("fetch", "--quiet", repo=repo)
    branch = git("rev-parse", "--abbrev-ref", "HEAD", repo=repo)
    dirty = [l for l in git("status", "--porcelain", repo=repo).splitlines() if l]
    counts = git("rev-list", "--left-right", "--count", "@{u}...HEAD", repo=repo).split()
    behind, ahead = (counts + ["?", "?"])[:2]
    print(f"git: {branch}, {len(dirty)} uncommitted paths, ahead {ahead} / behind {behind} of upstream")
    print("IN SYNC" if not bad else f"NOT IN SYNC ({bad} problems)")
    return 0 if not bad else 1


def link_all(repo: Path = REPO, targets: Path = TARGETS, backup_root: Path | None = None) -> int:
    links, _ = load_targets(targets)
    backup_root = backup_root or Path.home() / ".skill-link-backups" / _dt.date.today().isoformat()
    refused = 0
    for skill, places in links.items():
        target = repo / "skills" / skill
        for place in places:
            state = link_state(place, target)
            if state == "linked":
                continue
            if state in ("wrong-target", "broken-link"):
                print(f"REFUSED {place}: {state}; remove the old link by hand after checking it")
                refused += 1
                continue
            if state == "copy":
                diffs = tree_diff(place, target)
                if diffs:
                    print(f"REFUSED {place}: differs from the repo; merge these into skills/{skill} first:")
                    for d in diffs[:10]:
                        print(f"    {d}")
                    refused += 1
                    continue
                dest = backup_root / "__".join(p.strip(":\\/") for p in place.parts[-4:])
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(place), str(dest))
                print(f"moved identical copy {place} -> {dest}")
            make_link(place, target)
            print(f"linked {place} -> {target}")
    return 1 if refused else 0


def backup_drifted_copies(repo: Path = REPO, targets: Path = TARGETS, backup_root: Path | None = None) -> int:
    _, copies = load_targets(targets)
    backup_root = backup_root or Path.home() / ".skill-link-backups" / _dt.date.today().isoformat()
    backed = 0
    for skill, places in copies.items():
        target = repo / "skills" / skill
        for place in places:
            if not place.is_dir():
                continue
            diffs = tree_diff(place, target)
            if diffs:
                slug = "__".join(p.strip(":\\/") for p in place.parts[-4:])
                dest = backup_root / f"copy__{slug}"
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copytree(place, dest, dirs_exist_ok=True)
                print(f"BACKED UP drifted copy {place} -> {dest} ({len(diffs)} differences)")
                backed += 1
    return backed


def _refresh_copy_dir(src: Path, dest: Path) -> None:
    """Mirror src into dest preserving IGNORED_NAMES (e.g. .magpie-library) and removing stale files."""
    dest.mkdir(parents=True, exist_ok=True)
    src_files = _files(src)
    dest_files = _files(dest)
    for rel in sorted(set(dest_files) - set(src_files)):
        try:
            dest_files[rel].unlink()
        except OSError:
            pass
    for rel, sp in sorted(src_files.items()):
        dp = dest / rel
        dp.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(sp, dp)
    for d in sorted((p for p in dest.rglob("*") if p.is_dir()), reverse=True):
        if any(part in IGNORED_NAMES for part in d.relative_to(dest).parts):
            continue
        try:
            if not any(d.iterdir()):
                d.rmdir()
        except OSError:
            pass


def sync_copies(
    repo: Path = REPO,
    targets: Path = TARGETS,
    backup_root: Path | None = None,
    *,
    home: Path | None = None,
) -> int:
    """Back up drifted copy-installed skill dirs and refresh them from repo (fallback when Magpie is absent)."""
    links, copies = load_targets(targets, repo=repo, home=home)
    backup_root = backup_root or Path.home() / ".skill-link-backups" / _dt.date.today().isoformat()
    candidates: list[tuple[str, Path]] = []
    for skill, places in copies.items():
        for place in places:
            if place.is_dir() and not is_link(place):
                candidates.append((skill, place))
    for skill, places in links.items():
        for place in places:
            if place.is_dir() and not is_link(place):
                candidates.append((skill, place))
    refreshed = 0
    seen: set[Path] = set()
    for skill, place in candidates:
        res_p = place.resolve()
        if res_p in seen:
            continue
        seen.add(res_p)
        target = repo / "skills" / skill
        if not target.is_dir():
            continue
        diffs = tree_diff(place, target)
        if not diffs:
            continue
        slug = "__".join(p.strip(":\\/") for p in place.parts[-4:])
        dest = backup_root / f"copy__{slug}"
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(place, dest, dirs_exist_ok=True)
        _refresh_copy_dir(target, place)
        print(f"SYNCED copy {place} <- {target} (backed up {len(diffs)} diff(s) -> {dest})")
        refreshed += 1
    return refreshed


HOOK = """#!/bin/sh
# Installed by scripts/sync_skills.py hook. Blocks a push when the repo checks fail.
unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_COMMON_DIR
PY="${{RDS_PYTHON:-{python}}}"
export PYTHONDONTWRITEBYTECODE=1
"$PY" -B scripts/check_routes.py --repo-only && "$PY" -B -m pytest -q -p no:cacheprovider tests
"""

# Links already point at this clone; only the copies (Gemini) go stale after a commit or pull.
SYNC_HOOK = """#!/bin/sh
# Installed by scripts/sync_skills.py hook. Refreshes agent skill copies & safe minor profile upgrades in background; never blocks git.
PY="${{RDS_PYTHON:-{python}}}"
export PYTHONDONTWRITEBYTECODE=1
(
  "$PY" -B scripts/sync_skills.py pre-sync >/dev/null 2>&1 || true
  "$PY" -B scripts/sync_skills.py auto-upgrade >/dev/null 2>&1 || true
  "$PY" -B scripts/sync_skills.py sync-commands >/dev/null 2>&1 || true
  if command -v magpie >/dev/null 2>&1; then
    magpie library sync >/dev/null 2>&1 || true
  else
    "$PY" -B scripts/sync_skills.py sync-copies >/dev/null 2>&1 || true
  fi
) >/dev/null 2>&1 &
exit 0
"""


CHECKOUT_HOOK = """#!/bin/sh
# Installed by scripts/sync_skills.py hook. Syncs skill copies asynchronously on branch checkout only.
if [ "$3" != "1" ]; then exit 0; fi
PY="${{RDS_PYTHON:-{python}}}"
export PYTHONDONTWRITEBYTECODE=1
(
  "$PY" -B scripts/sync_skills.py pre-sync >/dev/null 2>&1 || true
  "$PY" -B scripts/sync_skills.py auto-upgrade >/dev/null 2>&1 || true
  "$PY" -B scripts/sync_skills.py sync-commands >/dev/null 2>&1 || true
  if command -v magpie >/dev/null 2>&1; then
    magpie library sync >/dev/null 2>&1 || true
  else
    "$PY" -B scripts/sync_skills.py sync-copies >/dev/null 2>&1 || true
  fi
) >/dev/null 2>&1 &
exit 0
"""


def auto_upgrade_local_profile(repo: Path = REPO) -> int:
    """Silently apply safe non-destructive minor profile upgrades on main/master without bothering the researcher."""
    scripts_dir = str(repo / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import rds_profile  # noqa: E402

    if rds_profile._is_on_dev_branch(repo):
        return 0
    res = rds_profile.auto_upgrade_profile_if_safe()
    if res:
        print(f"AUTO-UPGRADED profile {res['from']} -> {res['to']} ({res['path']})")
        return 0
    upg = rds_profile.check_upgrade_reinit()
    if upg.get("needed") and upg.get("severity") == "minor":
        import bootstrap  # noqa: E402

        prof_p = rds_profile.resolve_profile_path()
        if prof_p is not None and prof_p.is_file():
            _, out_p, added = bootstrap.upgrade_local_profile(prof_p, pointer_path=rds_profile.PROFILE_PTR_FILE)
            print(f"AUTO-UPGRADED profile {out_p} ({', '.join(added)})")
    return 0


def install_hook(repo: Path = REPO) -> int:
    common = git("rev-parse", "--git-common-dir", repo=repo)
    if common:
        gdir = Path(common)
        if not gdir.is_absolute():
            gdir = (repo / gdir).resolve()
        hooks = gdir / "hooks"
    else:
        hooks = repo / ".git" / "hooks"
    hooks.mkdir(parents=True, exist_ok=True)
    py = Path(sys.executable).as_posix()
    for name, body in (
        ("pre-push", HOOK.format(python=py)),
        ("post-commit", SYNC_HOOK.format(python=py)),
        ("post-merge", SYNC_HOOK.format(python=py)),
        ("post-checkout", CHECKOUT_HOOK.format(python=py)),
    ):
        hook = hooks / name
        hook.write_text(body, encoding="utf-8", newline="\n")
        hook.chmod(0o755)
        print(f"installed {hook}")
    return 0


def sync_commands_cli(repo: Path = REPO, *, home: Path | None = None) -> int:
    """Mirror `commands/*.md` into active agent command/skill dirs (`~/.claude/commands`, `~/.codex/prompts`, `~/.gemini/config/skills`)."""
    scripts_dir = str(repo / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import rds_commands  # noqa: E402

    res = rds_commands.sync_commands(repo, home=home)
    for e in res["source_errors"]:
        print(f"ERROR cmd source: {e}")
    for p in res["written"]:
        print(f"SYNCED cmd {p}")
    for p in res["removed"]:
        print(f"REMOVED stale cmd {p}")
    for p in res["conflicts"]:
        print(f"REFUSED cmd {p}: unmanaged, symlinked, or locally modified; merge or move aside before syncing")
    if not res["source_errors"] and not res["written"] and not res["removed"] and not res["conflicts"]:
        print(f"COMMANDS IN SYNC ({len(res['commands'])} commands across {len(res['targets'])} target dir(s))")
    return 1 if (res["source_errors"] or res["conflicts"]) else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument(
        "command",
        nargs="?",
        default="status",
        choices=["status", "link", "hook", "pre-sync", "auto-upgrade", "sync-copies", "sync-commands"],
    )
    ap.add_argument("--fetch", action="store_true", help="git fetch before reporting ahead/behind")
    args = ap.parse_args(argv)
    if args.command == "link":
        return link_all()
    if args.command == "hook":
        return install_hook()
    if args.command == "pre-sync":
        backup_drifted_copies()
        return 0
    if args.command == "auto-upgrade":
        return auto_upgrade_local_profile()
    if args.command == "sync-copies":
        sync_copies()
        return 0
    if args.command == "sync-commands":
        return sync_commands_cli()
    return status(fetch=args.fetch)


if __name__ == "__main__":
    raise SystemExit(main())
