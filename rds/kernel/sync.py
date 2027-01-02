"""Keep installed skills and this repo as one source."""

from __future__ import annotations

import argparse
import copy
import datetime as _dt
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any, Sequence

sys.dont_write_bytecode = True

import rds.kernel.fs as _fs
import rds.kernel.profile as _profile

REPO = Path(__file__).resolve().parents[2]
TARGETS = REPO / "scripts" / "sync_targets.json"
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


def is_link(p: Path) -> bool:
    return _fs.is_reparse_or_link(p)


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


def make_link(link: Path, target: Path) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            check=True,
            capture_output=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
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
    if fetch:
        git("fetch", "--quiet", repo=repo)
    branch = git("rev-parse", "--abbrev-ref", "HEAD", repo=repo)
    dirty = [ln for ln in git("status", "--porcelain", repo=repo).splitlines() if ln]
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
    """Back up drifted copy-installed skill dirs and refresh them from repo."""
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
# Installed by rds.kernel.sync hook. Blocks a push when the repo checks fail.
unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_COMMON_DIR
PY="${{RDS_PYTHON:-{python}}}"
export PYTHONDONTWRITEBYTECODE=1
"$PY" -B scripts/check_routes.py --repo-only && "$PY" -B -m pytest -q -p no:cacheprovider tests
"""

SYNC_HOOK = """#!/bin/sh
# Installed by rds.kernel.sync hook. Refreshes agent skill copies & safe minor profile upgrades in background; never blocks git.
PY="${{RDS_PYTHON:-{python}}}"
export PYTHONDONTWRITEBYTECODE=1
(
  "$PY" -B scripts/sync_skills.py pre-sync >/dev/null 2>&1 || true
  "$PY" -B scripts/sync_skills.py auto-upgrade >/dev/null 2>&1 || true
  if command -v magpie >/dev/null 2>&1; then
    magpie library sync >/dev/null 2>&1 || true
  else
    "$PY" -B scripts/sync_skills.py sync-copies >/dev/null 2>&1 || true
  fi
) >/dev/null 2>&1 &
exit 0
"""

CHECKOUT_HOOK = """#!/bin/sh
# Installed by rds.kernel.sync hook. Syncs skill copies asynchronously on branch checkout only.
if [ "$3" != "1" ]; then exit 0; fi
PY="${{RDS_PYTHON:-{python}}}"
export PYTHONDONTWRITEBYTECODE=1
(
  "$PY" -B scripts/sync_skills.py pre-sync >/dev/null 2>&1 || true
  "$PY" -B scripts/sync_skills.py auto-upgrade >/dev/null 2>&1 || true
  if command -v magpie >/dev/null 2>&1; then
    magpie library sync >/dev/null 2>&1 || true
  else
    "$PY" -B scripts/sync_skills.py sync-copies >/dev/null 2>&1 || true
  fi
) >/dev/null 2>&1 &
exit 0
"""


def auto_upgrade_local_profile(repo: Path = REPO) -> int:
    """Silently apply safe non-destructive minor profile upgrades on main/master."""
    if _profile._is_on_dev_branch(repo):
        return 0
    res = _profile.auto_upgrade_profile_if_safe()
    if res:
        print(f"AUTO-UPGRADED profile {res['from']} -> {res['to']} ({res['path']})")
        return 0
    upg = _profile.check_upgrade_reinit()
    if upg.get("needed") and upg.get("severity") == "minor":
        prof_p = _profile.resolve_profile_path()
        if prof_p is not None and prof_p.is_file():
            _, out_p, added = _profile.upgrade_local_profile(prof_p, pointer_path=_profile.POINTER_FILE)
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


_CLIENT_CHOICES = ("agy", "claude", "codex", "pi")
_BACKUP_DIR_NAME = ".skill-link-backups"


def _backup_before_edit(src: Path, home: Path, *, dry_run: bool) -> str:
    if not src.is_file():
        return ""
    bdir = home / _BACKUP_DIR_NAME / _dt.date.today().isoformat() / "hooks"
    slug = "__".join(p.strip(":\\/") for p in src.parts[-3:])
    dst = bdir / f"{slug}.bak"
    if not dry_run and not dst.exists():
        bdir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
    return str(dst)


def _has_cmd_in_entries(entries: list[Any], needle: str) -> bool:
    for item in entries:
        if isinstance(item, dict):
            if needle in str(item.get("command") or ""):
                return True
            if any(isinstance(s, dict) and needle in str(s.get("command") or "") for s in (item.get("hooks") or [])):
                return True
    return False


def _sync_claude_hooks(home: Path, *, dry_run: bool) -> dict[str, Any]:
    cfg_p = home / ".claude" / "settings.json"
    if not cfg_p.is_file() and not cfg_p.parent.is_dir():
        return {"client": "claude", "status": "skipped", "reason": "not_installed", "changed": False}
    data = json.loads(cfg_p.read_text(encoding="utf-8-sig")) if cfg_p.is_file() else {}
    if not isinstance(data, dict):
        return {"client": "claude", "status": "error", "reason": "invalid_json_object", "changed": False}
    hooks = data.get("hooks") if isinstance(data.get("hooks"), dict) else {}
    changed, actions, wake_cmd, pre_cmd = False, [], "rds memory wake --client claude --format hook", "rds hook pre-invocation --client claude"
    ss = list(hooks.get("SessionStart") or []) if isinstance(hooks.get("SessionStart"), list) else []
    if not _has_cmd_in_entries(ss, "rds memory wake"):
        ss.append({"hooks": [{"type": "command", "command": wake_cmd, "timeout": 5}]})
        hooks["SessionStart"], changed = ss, True
        actions.append("added_SessionStart_wake")
    ups = list(hooks.get("UserPromptSubmit") or []) if isinstance(hooks.get("UserPromptSubmit"), list) else []
    upgraded = False
    for entry in ups:
        if isinstance(entry, dict) and isinstance(entry.get("hooks"), list):
            for h in entry["hooks"]:
                if isinstance(h, dict) and "skill_router.py" in str(h.get("command") or ""):
                    h["command"], h["timeout"], upgraded = pre_cmd, 5, True
    if upgraded:
        hooks["UserPromptSubmit"], changed = ups, True
        actions.append("upgraded_UserPromptSubmit_router")
    elif not _has_cmd_in_entries(ups, "rds hook pre-invocation"):
        ups.append({"hooks": [{"type": "command", "command": pre_cmd, "timeout": 5}]})
        hooks["UserPromptSubmit"], changed = ups, True
        actions.append("added_UserPromptSubmit_pre_invocation")
    backup = ""
    if changed:
        data["hooks"] = hooks
        backup = _backup_before_edit(cfg_p, home, dry_run=dry_run)
        if not dry_run:
            _fs.atomic_write_json(cfg_p, data, indent=2)
    return {"client": "claude", "path": str(cfg_p), "status": "ok", "changed": changed, "actions": actions, "backup": backup}


def _toml_bracket_delta(line: str) -> int:
    depth, in_q, esc = 0, "", False
    for ch in line:
        if esc: esc = False
        elif in_q:
            if ch == "\\" and in_q == '"': esc = True
            elif ch == in_q: in_q = ""
        elif ch in ('"', "'"): in_q = ch
        elif ch == "#": break
        elif ch in "[]": depth += (1 if ch == "[" else -1)
    return depth


def _repair_codex_mcp_toml(toml_text: str) -> tuple[str, bool]:
    """Surgically repair ONLY `[mcp_servers.rds_swarm]` dead `rds_swarm_mcp.py` with `tomllib` verification."""
    try: orig_obj = tomllib.loads(toml_text)
    except ValueError: return toml_text, False
    srv = (orig_obj.get("mcp_servers") or {}).get("rds_swarm") if isinstance(orig_obj.get("mcp_servers"), dict) else None
    if not isinstance(srv, dict) or not any("rds_swarm_mcp.py" in str(a) for a in (srv.get("args") or [])):
        return toml_text, False
    lines, in_sec, sec_start, sec_end = toml_text.splitlines(keepends=True), False, -1, 0
    sec_end = len(lines)
    for idx, ln in enumerate(lines):
        if (st := ln.strip()).startswith("["):
            if in_sec:
                sec_end = idx
                break
            if st == "[mcp_servers.rds_swarm]":
                in_sec, sec_start = True, idx
    if not in_sec: return toml_text, False
    nl, rebuilt, saw_cmd, saw_args, skip_depth = ("\r\n" if "\r\n" in toml_text else "\n"), [], False, False, 0
    for ln in lines[sec_start:sec_end]:
        if skip_depth > 0:
            skip_depth = max(0, skip_depth + _toml_bracket_delta(ln))
            continue
        st = ln.strip()
        if re.match(r"^command\s*=", st):
            rebuilt.append(f'command = "rds"{nl}')
            saw_cmd = True
        elif re.match(r"^args\s*=", st):
            rebuilt.append(f'args = ["swarm", "mcp", "--slim"]{nl}')
            saw_args, skip_depth = True, max(0, _toml_bracket_delta(st.split("=", 1)[1]))
        else: rebuilt.append(ln)
    if not saw_cmd: rebuilt.insert(1, f'command = "rds"{nl}')
    if not saw_args: rebuilt.insert(2 if saw_cmd else 1, f'args = ["swarm", "mcp", "--slim"]{nl}')
    new_text = "".join([*lines[:sec_start], *rebuilt, *lines[sec_end:]])
    try: new_obj = tomllib.loads(new_text)
    except ValueError: return toml_text, False
    expected = copy.deepcopy(orig_obj)
    expected["mcp_servers"]["rds_swarm"]["command"] = "rds"
    expected["mcp_servers"]["rds_swarm"]["args"] = ["swarm", "mcp", "--slim"]
    return (new_text, True) if (new_obj == expected and new_text != toml_text) else (toml_text, False)


def _sync_codex_hooks(home: Path, *, dry_run: bool) -> dict[str, Any]:
    cdir = home / ".codex"
    if not cdir.is_dir():
        return {"client": "codex", "status": "skipped", "reason": "not_installed", "changed": False}
    changed, actions, backups, hp = False, [], [], cdir / "hooks.json"
    hdata = json.loads(hp.read_text(encoding="utf-8-sig")) if hp.is_file() else {"hooks": {}}
    if isinstance(hdata, dict):
        hooks = hdata.get("hooks") if isinstance(hdata.get("hooks"), dict) else {}
        ss = list(hooks.get("SessionStart") or []) if isinstance(hooks.get("SessionStart"), list) else []
        if not _has_cmd_in_entries(ss, "rds memory wake"):
            ss.append({"matcher": "^(startup|resume|clear|compact)$", "hooks": [{"type": "command", "command": "rds memory wake --client codex --format hook", "timeout": 5}]})
            hooks["SessionStart"], hdata["hooks"], changed = ss, hooks, True
            actions.append("added_SessionStart_wake")
            if b := _backup_before_edit(hp, home, dry_run=dry_run):
                backups.append(b)
            if not dry_run:
                _fs.atomic_write_json(hp, hdata, indent=2)
    tp = cdir / "config.toml"
    if tp.is_file():
        fixed_toml, toml_changed = _repair_codex_mcp_toml(tp.read_text(encoding="utf-8-sig"))
        if toml_changed:
            changed = True
            actions.append("repaired_rds_swarm_mcp")
            if b := _backup_before_edit(tp, home, dry_run=dry_run):
                backups.append(b)
            if not dry_run:
                _fs.atomic_write_text(tp, fixed_toml)
    return {"client": "codex", "path": str(cdir), "status": "ok", "changed": changed, "actions": actions, "backups": backups}


def _sync_pi_hooks(home: Path, repo: Path, *, dry_run: bool) -> dict[str, Any]:
    src, ext_root = repo / "extras" / "pi" / "extensions" / "swarm" / "index.ts", home / ".pi" / "agent" / "extensions"
    if not src.is_file() or not ext_root.is_dir():
        return {"client": "pi", "status": "skipped", "reason": "not_installed", "changed": False}
    dst = ext_root / "swarm" / "index.ts"
    if dst.is_file() and dst.read_bytes().replace(b"\r\n", b"\n") == src.read_bytes().replace(b"\r\n", b"\n"):
        return {"client": "pi", "path": str(dst), "status": "ok", "changed": False, "actions": []}
    backup = _backup_before_edit(dst, home, dry_run=dry_run)
    if not dry_run:
        dst.parent.mkdir(parents=True, exist_ok=True)
        _fs.atomic_write_text(dst, src.read_text(encoding="utf-8"))
    return {"client": "pi", "path": str(dst), "status": "ok", "changed": True, "actions": ["synced_swarm_extension"], "backup": backup}


def _sync_agy_hooks(repo: Path) -> dict[str, Any]:
    hp = repo / "plugins" / "rds" / "hooks.json"
    if not hp.is_file():
        return {"client": "agy", "status": "missing", "path": str(hp), "changed": False}
    txt = hp.read_text(encoding="utf-8-sig")
    ok = ("rds memory wake" in txt) and ("rds hook pre-invocation" in txt)
    return {"client": "agy", "path": str(hp), "status": "ok" if ok else "incomplete", "changed": False, "actions": []}


def install_client_hooks(
    *, home: Path | None = None, repo: Path = REPO, clients: Sequence[str] = _CLIENT_CHOICES, dry_run: bool = False,
) -> dict[str, Any]:
    """Idempotently install/repair RDS wake + delta hooks across agy/claude/codex/pi without touching secrets."""
    base_home = (home or Path.home()).expanduser()
    req = _CLIENT_CHOICES if ("all" in clients or not clients) else tuple(dict.fromkeys(c.lower() for c in clients))
    handlers = {
        "agy": lambda: _sync_agy_hooks(repo),
        "claude": lambda: _sync_claude_hooks(base_home, dry_run=dry_run),
        "codex": lambda: _sync_codex_hooks(base_home, dry_run=dry_run),
        "pi": lambda: _sync_pi_hooks(base_home, repo, dry_run=dry_run),
    }
    results = [handlers[cl]() for cl in req if cl in handlers]
    return {"ok": all(r.get("status") != "error" for r in results), "dry_run": bool(dry_run), "changed": any(r.get("changed") for r in results), "clients": results}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", nargs="?", default="status", choices=["status", "link", "hook", "install-hooks", "pre-sync", "auto-upgrade", "sync-copies"])
    ap.add_argument("--fetch", action="store_true", help="git fetch before reporting ahead/behind")
    ap.add_argument("--install-hooks", action="store_true", help="Install/repair client hooks across agy/claude/codex/pi")
    ap.add_argument("--client", default="all", choices=("all", *_CLIENT_CHOICES), help="Target client for --install-hooks")
    ap.add_argument("--dry-run", action="store_true", help="Preview hook changes without writing files")
    ap.add_argument("--json", action="store_true", help="Emit JSON output")
    args = ap.parse_args(argv)
    if args.install_hooks or args.command == "install-hooks":
        res = install_client_hooks(clients=(args.client,), dry_run=bool(args.dry_run))
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            for item in res["clients"]:
                act = ",".join(item.get("actions") or []) or item.get("reason") or "in_sync"
                print(f"[{item['client']}] status={item['status']} changed={item['changed']} ({act})")
        return 0 if res["ok"] else 1
    dispatch = {
        "link": link_all, "hook": install_hook, "auto-upgrade": auto_upgrade_local_profile,
        "pre-sync": lambda: (backup_drifted_copies(), 0)[1], "sync-copies": lambda: (sync_copies(), 0)[1],
    }
    return int(dispatch[args.command]() or 0) if args.command in dispatch else status(fetch=args.fetch)


if __name__ == "__main__":
    raise SystemExit(main())
