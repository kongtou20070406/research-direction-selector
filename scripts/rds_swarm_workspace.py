"""Windows-safe workspace isolation, Git worktrees, multi-parent patches, and archive cleanup."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

_WIN_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)


def _run_git(argv: list[str], cwd: Path, *, text: bool = True, timeout: int = 30) -> subprocess.CompletedProcess:
    kw: dict[str, Any] = {
        "cwd": str(cwd),
        "capture_output": True,
        "stdin": subprocess.DEVNULL,
        "shell": False,
        "timeout": timeout,
        "check": False,
    }
    if text:
        kw.update(text=True, encoding="utf-8", errors="replace")
    if os.name == "nt":
        kw["creationflags"] = _WIN_NO_WINDOW
    return subprocess.run(["git", *argv], **kw)


def is_git_repo(path: Path) -> bool:
    if not path.is_dir():
        return False
    proc = _run_git(["rev-parse", "--is-inside-work-tree"], path)
    return proc.returncode == 0 and (proc.stdout or "").strip().lower() == "true"


def resolve_base_ref(project_root: Path, requested: str = "") -> str:
    req = (requested or "").strip()
    if req:
        return req
    if not is_git_repo(project_root):
        return "none"
    proc = _run_git(["rev-parse", "--verify", "HEAD"], project_root)
    return (proc.stdout or "").strip() if proc.returncode == 0 and (proc.stdout or "").strip() else "HEAD"


def _branch_name(swarm_id: str, worker_name: str) -> str:
    short = swarm_id.replace("sw_", "")[:8] or "swarm"
    return f"rds-swarm/{short}/{worker_name}"


def _rmtree_safe(target: Path) -> None:
    if not target.exists():
        return

    def _onerr(func, path_str, _exc):
        try:
            os.chmod(path_str, stat.S_IWRITE | stat.S_IREAD)
            func(path_str)
        except OSError:
            pass

    if sys.version_info >= (3, 12):
        shutil.rmtree(target, onexc=_onerr)
    else:
        shutil.rmtree(target, onerror=_onerr)


def _write_parent_patches(
    *,
    project_root: Path,
    base_ref: str,
    target_workdir: Path,
    parent_rows: list[dict[str, Any]],
    git_enabled: bool,
) -> list[str]:
    if not parent_rows:
        return []
    patch_dir = target_workdir / ".rds-swarm" / "parents"
    patch_dir.mkdir(parents=True, exist_ok=True)
    written: list[str] = []
    for parent in parent_rows:
        pname = str(parent["worker_name"])
        pbranch = str(parent.get("branch") or "").strip()
        pdir = Path(str(parent.get("workdir") or ""))
        chunks: list[bytes] = []
        if git_enabled and pbranch and base_ref and base_ref != "none":
            d1 = _run_git(["diff", "--binary", f"{base_ref}..{pbranch}"], project_root, text=False)
            if d1.returncode == 0 and d1.stdout:
                chunks.append(d1.stdout)
        if git_enabled and pdir.is_dir() and is_git_repo(pdir):
            d2 = _run_git(["diff", "--binary", "HEAD"], pdir, text=False)
            if d2.returncode == 0 and d2.stdout:
                chunks.append(d2.stdout)
        if not chunks:
            header = (
                f"# Parent worker: {pname} (wave {parent.get('wave')})\n"
                f"# Gist: {(parent.get('gist') or '').strip()}\n"
            ).encode("utf-8")
            chunks.append(header)
        pfile = patch_dir / f"{pname}.patch"
        pfile.write_bytes(b"\n".join(chunks))
        written.append(str(pfile))
    return written


def prepare_workspace(
    *,
    swarm_id: str,
    worker_name: str,
    mode: str,
    project_root: Path,
    workspace_root: Path,
    base_ref: str,
    parent_rows: list[dict[str, Any]] = (),
) -> tuple[Path, str | None, list[str]]:
    """Create or locate worker workdir; returns `(workdir, branch_or_none, parent_patch_paths)`."""
    project_root = Path(project_root).resolve()
    workspace_root = Path(workspace_root).resolve()
    workspace_root.mkdir(parents=True, exist_ok=True)
    parents = list(parent_rows)
    git_ok = is_git_repo(project_root)

    if mode == "inherit":
        if parents and Path(str(parents[0]["workdir"])).is_dir():
            return Path(str(parents[0]["workdir"])).resolve(), parents[0].get("branch"), []
        return project_root, None, []

    if mode == "share":
        shared_dir = workspace_root / "shared"
        shared_branch = _branch_name(swarm_id, "shared") if git_ok else None
        if not shared_dir.exists():
            if git_ok:
                proc = _run_git(
                    ["worktree", "add", "-B", shared_branch, str(shared_dir), base_ref],
                    project_root,
                )
                if proc.returncode != 0:
                    raise RuntimeError(f"git worktree add failed: {(proc.stderr or proc.stdout).strip()[:200]}")
            else:
                shared_dir.mkdir(parents=True, exist_ok=True)
        patches = _write_parent_patches(
            project_root=project_root, base_ref=base_ref, target_workdir=shared_dir,
            parent_rows=parents, git_enabled=git_ok,
        )
        return shared_dir.resolve(), shared_branch, patches

    if mode == "branch":
        if git_ok:
            wt_dir = workspace_root / "worktrees" / worker_name
            wt_dir.parent.mkdir(parents=True, exist_ok=True)
            branch = _branch_name(swarm_id, worker_name)
            start_ref = str(parents[0].get("branch") or "").strip() if parents else ""
            if not start_ref:
                start_ref = base_ref
            if not wt_dir.exists():
                proc = _run_git(["worktree", "add", "-B", branch, str(wt_dir), start_ref], project_root)
                if proc.returncode != 0:
                    raise RuntimeError(f"git worktree add failed: {(proc.stderr or proc.stdout).strip()[:200]}")
            patches = _write_parent_patches(
                project_root=project_root, base_ref=base_ref, target_workdir=wt_dir,
                parent_rows=parents, git_enabled=True,
            )
            return wt_dir.resolve(), branch, patches

        stage_dir = workspace_root / worker_name
        stage_dir.mkdir(parents=True, exist_ok=True)
        patches = _write_parent_patches(
            project_root=project_root, base_ref=base_ref, target_workdir=stage_dir,
            parent_rows=parents, git_enabled=False,
        )
        return stage_dir.resolve(), None, patches

    raise ValueError(f"unsupported workspace_mode: {mode}")


def _archive_workdir(workdir: Path, archive_zip: Path, *, git_ok: bool) -> None:
    archive_zip.parent.mkdir(parents=True, exist_ok=True)
    tmp_zip = archive_zip.with_name(f".{archive_zip.name}.{os.getpid()}.tmp")
    try:
        with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            if git_ok and is_git_repo(workdir):
                diff = _run_git(["diff", "--binary", "HEAD"], workdir, text=False)
                if diff.returncode != 0:
                    err = (diff.stderr or diff.stdout or b"").decode("utf-8", errors="replace").strip()[:200]
                    raise RuntimeError(f"backup aborted: git diff failed (rc={diff.returncode}): {err}")
                untracked = _run_git(["ls-files", "-z", "--others", "--exclude-standard"], workdir, text=False)
                if untracked.returncode != 0:
                    err = (untracked.stderr or untracked.stdout or b"").decode("utf-8", errors="replace").strip()[:200]
                    raise RuntimeError(f"backup aborted: git ls-files failed (rc={untracked.returncode}): {err}")
                zf.writestr("changes.patch", diff.stdout or b"")
                for raw_name in (untracked.stdout or b"").split(b"\x00"):
                    if not raw_name:
                        continue
                    rel = raw_name.decode("utf-8", errors="surrogateescape")
                    fp = workdir / rel
                    if fp.is_file():
                        zf.write(fp, arcname=f"untracked/{rel}")
            else:
                count = 0
                for fp in sorted(workdir.rglob("*")):
                    if fp.is_file():
                        zf.write(fp, arcname=fp.relative_to(workdir).as_posix())
                        count += 1
                if count == 0:
                    zf.writestr("EMPTY.txt", b"empty staging dir\n")
        with zipfile.ZipFile(tmp_zip, "r") as zf:
            bad = zf.testzip()
            if bad is not None:
                raise RuntimeError(f"backup aborted: archive CRC verification failed on {bad}")
            if not zf.namelist():
                raise RuntimeError("backup aborted: archive contains zero entries")
        if tmp_zip.stat().st_size <= 0:
            raise RuntimeError("backup aborted: archive file is empty")
        os.replace(tmp_zip, archive_zip)
    except BaseException:
        try:
            tmp_zip.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def archive_and_cleanup_workspace(
    *,
    worker_name: str,
    mode: str,
    project_root: Path,
    workspace_root: Path,
    workdir: Path,
    finalize: bool = False,
) -> str | None:
    """Archive uncommitted/untracked changes to zip and safely remove worktree/staging dir (never deletes Git branch)."""
    if mode == "inherit":
        return None
    if mode == "share" and not finalize:
        return None
    project_root = Path(project_root).resolve()
    workspace_root = Path(workspace_root).resolve()
    workdir = Path(workdir).resolve()
    if workdir == project_root or not workdir.exists():
        return None
    try:
        workdir.relative_to(workspace_root)
    except ValueError:
        return None

    git_ok = is_git_repo(project_root)
    ts = int(time.time() * 1000)
    archive_zip = workspace_root / "archive" / f"{worker_name}-{ts}.zip"
    _archive_workdir(workdir, archive_zip, git_ok=git_ok)
    if not archive_zip.is_file() or archive_zip.stat().st_size <= 0:
        raise RuntimeError(f"backup aborted: verified archive missing at {archive_zip}")

    if git_ok and is_git_repo(workdir):
        proc = _run_git(["worktree", "remove", "--force", str(workdir)], project_root)
        if proc.returncode != 0 and workdir.exists():
            _rmtree_safe(workdir)
        _run_git(["worktree", "prune"], project_root)
    else:
        _rmtree_safe(workdir)
    return str(archive_zip)
