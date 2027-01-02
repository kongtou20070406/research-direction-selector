"""Keep installed skills, git hooks, and client wake/delta hooks synced to this repo."""

from __future__ import annotations

import argparse
import contextlib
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
_CLIENT_CHOICES, _BACKUP_DIR_NAME = ("agy", "claude", "codex", "pi"), ".skill-link-backups"


def expand(p: str) -> Path:
    return Path(os.path.expanduser(p))


def _has_magpie_library(home: Path | None = None) -> bool:
    base = home or Path.home()
    if (base / ".config" / "magpie" / "library" / "skills").is_dir():
        return True
    return home is None and bool(shutil.which("magpie") or (Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "magpie" / "magpie.exe").is_file())


is_link = _fs.is_reparse_or_link


def load_targets(path: Path = TARGETS, *, repo: Path = REPO, home: Path | None = None) -> tuple[dict[str, list[Path]], dict[str, list[Path]]]:
    if path == TARGETS and not _has_magpie_library(home):
        base = home or Path.home()
        skills = sorted(p.name for p in (repo / "skills").iterdir() if (p / "SKILL.md").is_file())
        dirs = [base / Path(d[2:]) for d in DIRECT_AGENT_SKILL_DIRS if (base / Path(d[2:])).is_dir()] or [base / ".agents" / "skills"]
        return {s: ([d / s for d in dirs if (d / s).exists() or is_link(d / s)] or [dirs[0] / s]) for s in skills}, {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return {k: [expand(p) for p in v] for k, v in data.get("links", {}).items()}, {k: [expand(p) for p in v] for k, v in data.get("copies", {}).items()}


def make_link(link: Path, target: Path) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
    else:
        os.symlink(target, link, target_is_directory=True)


def _files(root: Path) -> dict[str, Path]:
    return {
        f.relative_to(root).as_posix(): f
        for f in root.rglob("*")
        if f.is_file() and f.suffix != ".pyc" and not any(p in IGNORED_NAMES for p in f.relative_to(root).parts)
    }


def tree_diff(a: Path, b: Path) -> list[str]:
    fa, fb = _files(a), _files(b)
    return [
        *(f"only in install: {r}" for r in sorted(fa.keys() - fb.keys())),
        *(f"only in repo: {r}" for r in sorted(fb.keys() - fa.keys())),
        *(f"differs: {r}" for r in sorted(fa.keys() & fb.keys()) if fa[r].read_bytes().replace(b"\r\n", b"\n") != fb[r].read_bytes().replace(b"\r\n", b"\n")),
    ]


def link_state(link: Path, target: Path) -> str:
    if is_link(link):
        try:
            return "linked" if link.resolve() == target.resolve() else "wrong-target"
        except OSError:
            return "broken-link"
    return "copy" if link.is_dir() else "missing"


def git(*args: str, repo: Path = REPO) -> str:
    win_kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8", **win_kw)
    return r.stdout.strip() if r.returncode == 0 else ""


def _backup_slug(place: Path, n: int = 4) -> str:
    return "__".join(p.strip(":\\/") for p in place.parts[-n:])


def _backup_root(backup_root: Path | None) -> Path:
    return backup_root or Path.home() / _BACKUP_DIR_NAME / _dt.date.today().isoformat()


def status(repo: Path = REPO, targets: Path = TARGETS, fetch: bool = False) -> int:
    links, copies = load_targets(targets)
    bad = 0
    for skill, places in links.items():
        for place in places:
            st = link_state(place, repo / "skills" / skill)
            note = ((f" ({len(d)} differences)" if (d := tree_diff(place, repo / "skills" / skill)) else " (identical; run `link`)") if st == "copy" else "")
            bad += st != "linked"
            print(f"{'OK ' if st == 'linked' else 'BAD'} link  {skill:20s} {st}{note}  {place}")
    for skill, places in copies.items():
        for place in places:
            if not place.is_dir():
                print(f"BAD copy  {skill:20s} missing  {place}")
                bad += 1
                continue
            diffs = tree_diff(place, repo / "skills" / skill)
            bad += bool(diffs)
            st_s = "matches repo" if not diffs else f"{len(diffs)} differences: run `magpie library sync`, or merge edits into repo first"
            print(f"{'OK ' if not diffs else 'BAD'} copy  {skill:20s} {st_s}  {place}")
    if fetch:
        git("fetch", "--quiet", repo=repo)
    branch, dirty = git("rev-parse", "--abbrev-ref", "HEAD", repo=repo), [ln for ln in git("status", "--porcelain", repo=repo).splitlines() if ln]
    behind, ahead = (git("rev-list", "--left-right", "--count", "@{u}...HEAD", repo=repo).split() + ["?", "?"])[:2]
    print(f"git: {branch}, {len(dirty)} uncommitted paths, ahead {ahead} / behind {behind} of upstream")
    print("IN SYNC" if not bad else f"NOT IN SYNC ({bad} problems)")
    return 0 if not bad else 1


def link_all(repo: Path = REPO, targets: Path = TARGETS, backup_root: Path | None = None) -> int:
    broot, refused = _backup_root(backup_root), 0
    for skill, places in load_targets(targets)[0].items():
        target = repo / "skills" / skill
        for place in places:
            if (st := link_state(place, target)) == "linked":
                continue
            if st in ("wrong-target", "broken-link"):
                print(f"REFUSED {place}: {st}; remove the old link by hand after checking it")
                refused += 1
                continue
            if st == "copy":
                if diffs := tree_diff(place, target):
                    print(f"REFUSED {place}: differs from the repo; merge these into skills/{skill} first:\n" + "\n".join(f"    {d}" for d in diffs[:10]))
                    refused += 1
                    continue
                dest = broot / _backup_slug(place)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(place), str(dest))
                print(f"moved identical copy {place} -> {dest}")
            make_link(place, target)
            print(f"linked {place} -> {target}")
    return 1 if refused else 0


def _refresh_copy_dir(src: Path, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    src_f, dst_f = _files(src), _files(dest)
    for rel in sorted(set(dst_f) - set(src_f)):
        with contextlib.suppress(OSError):
            dst_f[rel].unlink()
    for rel, sp in sorted(src_f.items()):
        (dp := dest / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(sp, dp)
    for d in sorted((p for p in dest.rglob("*") if p.is_dir()), reverse=True):
        if not any(part in IGNORED_NAMES for part in d.relative_to(dest).parts):
            with contextlib.suppress(OSError):
                if not any(d.iterdir()):
                    d.rmdir()


def _process_drifted(repo: Path, buckets: tuple[dict[str, list[Path]], ...], backup_root: Path | None, *, refresh: bool) -> int:
    broot, count, seen = _backup_root(backup_root), 0, set()
    for bucket in buckets:
        for skill, places in bucket.items():
            if not (target := repo / "skills" / skill).is_dir():
                continue
            for place in places:
                if not place.is_dir() or (refresh and (is_link(place) or (rp := place.resolve()) in seen)):
                    continue
                if refresh:
                    seen.add(rp)
                if not (diffs := tree_diff(place, target)):
                    continue
                dest = broot / f"copy__{_backup_slug(place)}"
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copytree(place, dest, dirs_exist_ok=True)
                if refresh:
                    _refresh_copy_dir(target, place)
                    print(f"SYNCED copy {place} <- {target} (backed up {len(diffs)} diff(s) -> {dest})")
                else:
                    print(f"BACKED UP drifted copy {place} -> {dest} ({len(diffs)} differences)")
                count += 1
    return count


def backup_drifted_copies(repo: Path = REPO, targets: Path = TARGETS, backup_root: Path | None = None) -> int:
    return _process_drifted(repo, (load_targets(targets)[1],), backup_root, refresh=False)


def sync_copies(repo: Path = REPO, targets: Path = TARGETS, backup_root: Path | None = None, *, home: Path | None = None) -> int:
    links, copies = load_targets(targets, repo=repo, home=home)
    return _process_drifted(repo, (copies, links), backup_root, refresh=True)


HOOK = (
    "#!/bin/sh\n# Installed by rds.kernel.sync hook. Blocks a push when the repo checks fail.\n"
    "unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_COMMON_DIR\nPY=\"${{RDS_PYTHON:-{python}}}\"\nexport PYTHONDONTWRITEBYTECODE=1\n"
    "\"$PY\" -B -m pytest -q -p no:cacheprovider tests/test_doc_hygiene.py && \"$PY\" -B -m pytest -q -p no:cacheprovider tests\n"
)
_BG_BODY = (
    "PY=\"${{RDS_PYTHON:-{python}}}\"\nexport PYTHONDONTWRITEBYTECODE=1\n(\n"
    "  \"$PY\" -B scripts/sync_skills.py pre-sync >/dev/null 2>&1 || true\n"
    "  \"$PY\" -B scripts/sync_skills.py auto-upgrade >/dev/null 2>&1 || true\n"
    "  if command -v magpie >/dev/null 2>&1; then magpie library sync >/dev/null 2>&1 || true\n"
    "  else \"$PY\" -B scripts/sync_skills.py sync-copies >/dev/null 2>&1 || true; fi\n) >/dev/null 2>&1 &\nexit 0\n"
)
SYNC_HOOK = "#!/bin/sh\n# Installed by rds.kernel.sync hook. Refreshes skill copies & minor profile upgrades.\n" + _BG_BODY
CHECKOUT_HOOK = "#!/bin/sh\n# Installed by rds.kernel.sync hook. Syncs skill copies on checkout.\nif [ \"$3\" != \"1\" ]; then exit 0; fi\n" + _BG_BODY


def auto_upgrade_local_profile(repo: Path = REPO) -> int:
    if _profile._is_on_dev_branch(repo):
        return 0
    if res := _profile.auto_upgrade_profile_if_safe():
        print(f"AUTO-UPGRADED profile {res['from']} -> {res['to']} ({res['path']})")
        return 0
    upg = _profile.check_upgrade_reinit()
    if upg.get("needed") and upg.get("severity") == "minor" and (prof_p := _profile.resolve_profile_path()) is not None and prof_p.is_file():
        _, out_p, added = _profile.upgrade_local_profile(prof_p, pointer_path=_profile.POINTER_FILE)
        print(f"AUTO-UPGRADED profile {out_p} ({', '.join(added)})")
    return 0


def install_hook(repo: Path = REPO) -> int:
    common = git("rev-parse", "--git-common-dir", repo=repo)
    hooks = ((Path(common) if Path(common).is_absolute() else (repo / common).resolve()) if common else (repo / ".git")) / "hooks"
    hooks.mkdir(parents=True, exist_ok=True)
    py = Path(sys.executable).as_posix()
    for name, body in (("pre-push", HOOK), ("post-commit", SYNC_HOOK), ("post-merge", SYNC_HOOK), ("post-checkout", CHECKOUT_HOOK)):
        (hook := hooks / name).write_text(body.format(python=py), encoding="utf-8", newline="\n")
        hook.chmod(0o755)
        print(f"installed {hook}")
    return 0


def _backup_before_edit(src: Path, home: Path, *, dry_run: bool) -> str:
    if not src.is_file():
        return ""
    bdir = home / _BACKUP_DIR_NAME / _dt.date.today().isoformat() / "hooks"
    dst = bdir / f"{_backup_slug(src, 3)}.bak"
    if not dry_run and not dst.exists():
        bdir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
    return str(dst)


def _has_cmd_in_entries(entries: list[Any], needle: str) -> bool:
    return any(
        isinstance(it, dict) and (needle in str(it.get("command") or "") or any(isinstance(s, dict) and needle in str(s.get("command") or "") for s in (it.get("hooks") or [])))
        for it in entries
    )


def _sync_claude_hooks(home: Path, *, dry_run: bool) -> dict[str, Any]:
    cfg_p = home / ".claude" / "settings.json"
    if not cfg_p.is_file() and not cfg_p.parent.is_dir():
        return {"client": "claude", "status": "skipped", "reason": "not_installed", "changed": False}
    data = json.loads(cfg_p.read_text(encoding="utf-8-sig")) if cfg_p.is_file() else {}
    if not isinstance(data, dict):
        return {"client": "claude", "status": "error", "reason": "invalid_json_object", "changed": False}
    hooks, changed, actions = (data.get("hooks") if isinstance(data.get("hooks"), dict) else {}), False, []
    wake_cmd, pre_cmd = "rds memory wake --client claude --format hook", "rds hook pre-invocation --client claude"
    ss = list(hooks.get("SessionStart") or []) if isinstance(hooks.get("SessionStart"), list) else []
    if not _has_cmd_in_entries(ss, "rds memory wake"):
        ss.append({"hooks": [{"type": "command", "command": wake_cmd, "timeout": 5}]})
        hooks["SessionStart"], changed = ss, True
        actions.append("added_SessionStart_wake")
    ups = list(hooks.get("UserPromptSubmit") or []) if isinstance(hooks.get("UserPromptSubmit"), list) else []
    upgraded = False
    for entry in ups:
        for h in (entry.get("hooks") if isinstance(entry, dict) and isinstance(entry.get("hooks"), list) else ()):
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
        if esc:
            esc = False
        elif in_q:
            esc, in_q = (ch == "\\" and in_q == '"'), ("" if ch == in_q else in_q)
        elif ch in ('"', "'"):
            in_q = ch
        elif ch == "#":
            break
        elif ch in "[]":
            depth += 1 if ch == "[" else -1
    return depth


def _repair_codex_mcp_toml(toml_text: str) -> tuple[str, bool]:
    try:
        orig_obj = tomllib.loads(toml_text)
    except ValueError:
        return toml_text, False
    srv = (orig_obj.get("mcp_servers") or {}).get("rds_swarm") if isinstance(orig_obj.get("mcp_servers"), dict) else None
    if not isinstance(srv, dict) or not any("rds_swarm_mcp.py" in str(a) for a in (srv.get("args") or [])):
        return toml_text, False
    lines = toml_text.splitlines(keepends=True)
    in_sec, sec_start, sec_end = False, -1, len(lines)
    for idx, ln in enumerate(lines):
        if (st := ln.strip()).startswith("["):
            if in_sec:
                sec_end = idx
                break
            if st == "[mcp_servers.rds_swarm]":
                in_sec, sec_start = True, idx
    if not in_sec:
        return toml_text, False
    nl, rebuilt, saw_cmd, saw_args, skip_d = ("\r\n" if "\r\n" in toml_text else "\n"), [], False, False, 0
    for ln in lines[sec_start:sec_end]:
        if skip_d > 0:
            skip_d = max(0, skip_d + _toml_bracket_delta(ln))
            continue
        if re.match(r"^command\s*=", st := ln.strip()):
            rebuilt.append(f'command = "rds"{nl}')
            saw_cmd = True
        elif re.match(r"^args\s*=", st):
            rebuilt.append(f'args = ["swarm", "mcp", "--slim"]{nl}')
            saw_args, skip_d = True, max(0, _toml_bracket_delta(st.split("=", 1)[1]))
        else:
            rebuilt.append(ln)
    if not saw_cmd:
        rebuilt.insert(1, f'command = "rds"{nl}')
    if not saw_args:
        rebuilt.insert(2 if saw_cmd else 1, f'args = ["swarm", "mcp", "--slim"]{nl}')
    new_text = "".join([*lines[:sec_start], *rebuilt, *lines[sec_end:]])
    try:
        new_obj = tomllib.loads(new_text)
    except ValueError:
        return toml_text, False
    expected = copy.deepcopy(orig_obj)
    expected["mcp_servers"]["rds_swarm"]["command"], expected["mcp_servers"]["rds_swarm"]["args"] = "rds", ["swarm", "mcp", "--slim"]
    return (new_text, True) if (new_obj == expected and new_text != toml_text) else (toml_text, False)


def _sync_codex_hooks(home: Path, *, dry_run: bool) -> dict[str, Any]:
    if not (cdir := home / ".codex").is_dir():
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
    if (tp := cdir / "config.toml").is_file():
        fixed, tc = _repair_codex_mcp_toml(tp.read_text(encoding="utf-8-sig"))
        if tc:
            changed = True
            actions.append("repaired_rds_swarm_mcp")
            if b := _backup_before_edit(tp, home, dry_run=dry_run):
                backups.append(b)
            if not dry_run:
                _fs.atomic_write_text(tp, fixed)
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
    if not (hp := repo / "plugins" / "rds" / "hooks.json").is_file():
        return {"client": "agy", "status": "missing", "path": str(hp), "changed": False}
    txt = hp.read_text(encoding="utf-8-sig")
    return {"client": "agy", "path": str(hp), "status": "ok" if ("rds memory wake" in txt and "rds hook pre-invocation" in txt) else "incomplete", "changed": False, "actions": []}


def install_client_hooks(*, home: Path | None = None, repo: Path = REPO, clients: Sequence[str] = _CLIENT_CHOICES, dry_run: bool = False) -> dict[str, Any]:
    base = (home or Path.home()).expanduser()
    req = _CLIENT_CHOICES if ("all" in clients or not clients) else tuple(dict.fromkeys(c.lower() for c in clients))
    hs = {
        "agy": lambda: _sync_agy_hooks(repo), "claude": lambda: _sync_claude_hooks(base, dry_run=dry_run),
        "codex": lambda: _sync_codex_hooks(base, dry_run=dry_run), "pi": lambda: _sync_pi_hooks(base, repo, dry_run=dry_run),
    }
    res = [hs[cl]() for cl in req if cl in hs]
    return {"ok": all(r.get("status") != "error" for r in res), "dry_run": bool(dry_run), "changed": any(r.get("changed") for r in res), "clients": res}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("command", nargs="?", default="status", choices=["status", "link", "hook", "install-hooks", "pre-sync", "auto-upgrade", "sync-copies"])
    for fl in ("--fetch", "--install-hooks", "--dry-run", "--json"):
        ap.add_argument(fl, action="store_true")
    ap.add_argument("--client", default="all", choices=("all", *_CLIENT_CHOICES))
    args = ap.parse_args(argv)
    if args.install_hooks or args.command == "install-hooks":
        res = install_client_hooks(clients=(args.client,), dry_run=bool(args.dry_run))
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            for it in res["clients"]:
                print(f"[{it['client']}] status={it['status']} changed={it['changed']} ({','.join(it.get('actions') or []) or it.get('reason') or 'in_sync'})")
        return 0 if res["ok"] else 1
    disp = {
        "link": link_all, "hook": install_hook, "auto-upgrade": auto_upgrade_local_profile,
        "pre-sync": lambda: (backup_drifted_copies(), 0)[1], "sync-copies": lambda: (sync_copies(), 0)[1],
    }
    return int(disp[args.command]() or 0) if args.command in disp else status(fetch=args.fetch)


if __name__ == "__main__":
    raise SystemExit(main())
