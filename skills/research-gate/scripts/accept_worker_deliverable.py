"""Automated acceptance gate for delegated coding workers: scope, protected SHA, cache residue, and pytest."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True

_CACHE_DIRS = {"__pycache__", ".pytest_cache", ".hypothesis"}


def hash_paths(repo: Path, rel_paths: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for rel in rel_paths:
        p = (repo / rel).resolve()
        if p.is_file():
            out[Path(rel).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
        elif p.is_dir():
            for f in sorted(p.rglob("*")):
                if f.is_file() and not any(part in _CACHE_DIRS for part in f.parts) and f.suffix != ".pyc":
                    out[f.relative_to(repo.resolve()).as_posix()] = hashlib.sha256(f.read_bytes()).hexdigest()
    return out


def git_changed_files(repo: Path) -> list[str]:
    proc = subprocess.run(["git", "-C", str(repo), "status", "--porcelain"], capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    out = []
    for line in (proc.stdout or "").splitlines():
        if len(line) >= 4:
            rel = line[3:].strip().strip('"')
            if " -> " in rel:
                rel = rel.split(" -> ", 1)[1].strip('"')
            out.append(rel.replace("\\", "/"))
    return sorted(set(out))


def accept_deliverable(
    repo: Path,
    *,
    allow: list[str] | None = None,
    protected_before: dict[str, str] | None = None,
    pytest_targets: list[str] | None = None,
    read_only: bool = False,
) -> dict:
    repo = repo.resolve()
    errors: list[str] = []
    changed = git_changed_files(repo)

    if allow and not read_only:
        allow_norm = [a.replace("\\", "/").rstrip("/") for a in allow]
        for rel in changed:
            if not any(rel == a or rel.startswith(a + "/") for a in allow_norm):
                errors.append(f"out-of-scope edit: {rel} (allowed: {allow_norm})")

    if protected_before:
        for rel, sha_before in protected_before.items():
            p = repo / rel
            if not p.is_file():
                errors.append(f"protected file deleted: {rel}")
            elif hashlib.sha256(p.read_bytes()).hexdigest() != sha_before:
                errors.append(f"protected file modified: {rel}")

    if not read_only:
        residue = [
            p.relative_to(repo).as_posix()
            for p in repo.rglob("*")
            if ".git" not in p.parts and (p.name in _CACHE_DIRS or p.suffix == ".pyc")
        ]
        if residue:
            errors.append(f"cache/.pyc residue left behind: {residue[:5]}")

    pytest_ok = True
    pytest_out = ""
    if pytest_targets and not errors:
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        cmd = [sys.executable, "-E", "-s", "-X", "utf8", "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider", *pytest_targets]
        proc = subprocess.run(cmd, cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, check=False)
        pytest_ok = proc.returncode == 0
        pytest_out = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()[-1000:]
        if not pytest_ok:
            errors.append(f"pytest failed (rc={proc.returncode})")

    return {"ok": not errors, "changed": changed, "pytest_ok": pytest_ok, "pytest_tail": pytest_out, "errors": errors}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Accept delegated worker edits cleanly.")
    ap.add_argument("--repo-root", type=Path, default=Path("."))
    ap.add_argument("--allow", action="append", default=[])
    ap.add_argument("--pytest-target", action="append", default=[])
    args = ap.parse_args(argv)
    res = accept_deliverable(args.repo_root, allow=args.allow or None, pytest_targets=args.pytest_target or None)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
