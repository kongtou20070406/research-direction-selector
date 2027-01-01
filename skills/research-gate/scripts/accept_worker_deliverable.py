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


def git_changed_files(repo: Path, *, strict: bool = False) -> list[str]:
    proc = subprocess.run(
        ["git", "-C", str(repo), "status", "--porcelain", "-z", "-uall"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
    )
    if proc.returncode != 0:
        if strict:
            raise RuntimeError(f"git status failed (rc={proc.returncode}): {(proc.stderr or proc.stdout).strip()[:160]}")
        return []
    out: list[str] = []
    entries = (proc.stdout or "").split("\0")
    i = 0
    while i < len(entries):
        ent = entries[i]
        if len(ent) >= 4:
            code, rel = ent[:2], ent[3:].replace("\\", "/")
            out.append(rel)
            if ("R" in code or "C" in code) and i + 1 < len(entries) and entries[i + 1]:
                out.append(entries[i + 1].replace("\\", "/"))
                i += 1
        i += 1
    return sorted(set(out))


def snapshot_dirty_hashes(repo: Path) -> dict[str, str]:
    """Capture SHA-256 content digests of all currently dirty files so `--allow-dirty` attributes only new/modified edits."""
    repo = repo.resolve()
    out: dict[str, str] = {}
    for rel in git_changed_files(repo):
        p = repo / rel
        if p.is_file():
            try:
                out[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
            except OSError:
                out[rel] = "__unreadable__"
        else:
            out[rel] = "__deleted__"
    return out


def accept_deliverable(
    repo: Path,
    *,
    allow: list[str] | None = None,
    protected_before: dict[str, str] | None = None,
    baseline_dirty_hashes: dict[str, str] | None = None,
    pytest_targets: list[str] | None = None,
    canonical_ir_globs: list[str] | None = None,
    read_only: bool = False,
    check_human_docs: bool = True,
) -> dict:
    repo = repo.resolve()
    errors: list[str] = []
    try:
        changed = git_changed_files(repo, strict=not read_only)
    except RuntimeError as exc:
        changed = []
        if not read_only:
            errors.append(str(exc))

    effective_changed = changed
    if baseline_dirty_hashes is not None:
        changed_set = set(changed)
        effective_changed = []
        for rel in sorted(changed_set | set(baseline_dirty_hashes.keys())):
            if rel not in baseline_dirty_hashes:
                effective_changed.append(rel)
                continue
            p = repo / rel
            if p.is_file():
                try:
                    cur_h = hashlib.sha256(p.read_bytes()).hexdigest()
                except OSError:
                    cur_h = "__unreadable__"
            else:
                cur_h = "__deleted__"
            if cur_h != baseline_dirty_hashes[rel] or rel not in changed_set:
                effective_changed.append(rel)

    if read_only and effective_changed:
        errors.append(f"read-only worker modified files: {effective_changed[:5]}")

    if allow and not read_only:
        allow_norm = [a.replace("\\", "/").rstrip("/") for a in allow]
        for rel in effective_changed:
            if not any(rel == a or rel.startswith(a + "/") for a in allow_norm):
                errors.append(f"out-of-scope edit: {rel} (allowed: {allow_norm})")

    if protected_before:
        for rel, sha_before in protected_before.items():
            p = repo / rel
            if not p.is_file():
                errors.append(f"protected file deleted: {rel}")
            else:
                try:
                    cur_sha = hashlib.sha256(p.read_bytes()).hexdigest()
                except OSError:
                    errors.append(f"protected file unreadable: {rel}")
                else:
                    if cur_sha != sha_before:
                        errors.append(f"protected file modified: {rel}")

    if not read_only:
        residue = [
            p.relative_to(repo).as_posix()
            for p in repo.rglob("*")
            if ".git" not in p.parts and (p.name in _CACHE_DIRS or p.suffix == ".pyc")
        ]
        if residue:
            errors.append(f"cache/.pyc residue left behind: {residue[:5]}")

    if canonical_ir_globs and not read_only and effective_changed:
        scripts_dir = str(Path(__file__).resolve().parents[3] / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        import rds_supervisor as _rsv
        mod_map = {
            rel: (repo / rel).read_text(encoding="utf-8-sig", errors="replace")
            for rel in effective_changed
            if rel.endswith(".py") and (repo / rel).is_file()
        }
        ir_chk = _rsv.check_worker_ir_boundary(mod_map, canonical_ir_globs=canonical_ir_globs, owned_write_globs=allow)
        errors.extend(ir_chk["errors"])

    pytest_ok: bool | None = None
    pytest_status = "skipped"
    pytest_out = ""
    if pytest_targets and not errors:
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        cmd = [sys.executable, "-E", "-s", "-X", "utf8", "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider", *pytest_targets]
        proc = subprocess.run(cmd, cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, check=False)
        pytest_ok = proc.returncode == 0
        pytest_status = "passed" if pytest_ok else "failed"
        pytest_out = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()[-1000:]
        if not pytest_ok:
            errors.append(f"pytest failed (rc={proc.returncode})")

    human_docs_checked: list[str] = []
    if check_human_docs and not read_only and effective_changed:
        live_changed_set = set(changed)
        scripts_dir = str(Path(__file__).resolve().parents[3] / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        import rds_human_doc as _rhd
        for rel in effective_changed:
            if rel not in live_changed_set or not _rhd.is_auditable_human_relpath(rel, include_tex=True):
                continue
            cand = repo / rel
            if not os.path.lexists(str(cand)):
                continue
            try:
                _rhd.assert_no_symlink_or_reparse(cand)
            except ValueError as exc:
                errors.append(f"human_doc_gate[{rel}]: {exc}")
                continue
            if not cand.resolve().is_relative_to(repo):
                errors.append(f"human_doc_gate[{rel}]: resolved path escapes repository root")
                continue
            if not cand.is_file():
                continue
            human_docs_checked.append(rel)
            aud = _rhd.audit_human_document(cand, name=rel)
            if not aud["ok"]:
                rep = aud.get("upstream_repair") or {}
                brk = rep.get("earliest_break_title") or "unit #1"
                codes = [
                    *(f["code"] for f in aud["sequential_dag"]["faults"]),
                    *(f["code"] for f in aud["ai_smell"]["findings"]),
                    *(f["code"] for f in aud["archive_readability"]["findings"]),
                ]
                errors.append(
                    f"human_doc_gate failed on {rel} ({', '.join(codes[:4])}; break@{brk}): "
                    "regenerate sequentially via `rds doc rewrite` / upstream repair without parenthetical stuffing"
                )

    return {
        "ok": not errors,
        "changed": effective_changed,
        "all_changed": changed,
        "protected_files": sorted(protected_before.keys()) if protected_before else [],
        "human_docs_checked": human_docs_checked,
        "pytest_ok": pytest_ok,
        "pytest_status": pytest_status,
        "pytest_tail": pytest_out,
        "errors": errors,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Accept delegated worker edits cleanly.")
    ap.add_argument("--repo-root", type=Path, default=Path("."))
    ap.add_argument("--allow", action="append", default=[])
    ap.add_argument("--pytest-target", action="append", default=[])
    ap.add_argument("--skip-human-doc-gate", action="store_true", help="Bypass automatic sequential/AI-smell check on human docs")
    args = ap.parse_args(argv)
    res = accept_deliverable(
        args.repo_root,
        allow=args.allow or None,
        pytest_targets=args.pytest_target or None,
        check_human_docs=not args.skip_human_doc_gate,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
