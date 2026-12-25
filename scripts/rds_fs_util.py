"""Shared stdlib-only filesystem, process, reparse-point, and Node-CLI helpers for RDS scripts."""

from __future__ import annotations

import contextlib
import ctypes
import importlib.util
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

FILE_ATTRIBUTE_REPARSE_POINT = 0x0400
WIN_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
_IS_JUNCTION = getattr(os.path, "isjunction", None)
_SEMVER_RE = re.compile(r"(\d+)\.(\d+)(?:\.(\d+))?")


def stat_is_reparse_or_link(st: os.stat_result, path: Path | str | None = None) -> bool:
    """Return True if an `os.lstat` result represents a POSIX symlink or Windows reparse/junction."""
    if stat.S_ISLNK(st.st_mode):
        return True
    if getattr(st, "st_reparse_tag", 0) != 0:
        return True
    if os.name == "nt" and bool(getattr(st, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT):
        return True
    if path is not None and _IS_JUNCTION is not None:
        with contextlib.suppress(OSError):
            if _IS_JUNCTION(str(path)):
                return True
    return False


def is_reparse_or_link(path: Path | str) -> bool:
    """True for POSIX symlinks and Windows NTFS directory junctions / reparse points."""
    p = Path(path)
    if _IS_JUNCTION is not None:
        with contextlib.suppress(OSError):
            if _IS_JUNCTION(str(p)):
                return True
    try:
        st = os.lstat(p)
        if stat_is_reparse_or_link(st):
            return True
    except FileNotFoundError:
        return False
    except OSError:
        pass
    if os.name == "nt":
        try:
            attrs = ctypes.windll.kernel32.GetFileAttributesW(str(p))
            if attrs != -1 and bool(attrs & FILE_ATTRIBUTE_REPARSE_POINT):
                return True
        except Exception:
            pass
    try:
        return p.is_symlink()
    except OSError:
        return False


def atomic_write_text(
    path: Path,
    content: str,
    *,
    encoding: str = "utf-8",
    newline: str | None = "\n",
    fsync: bool = False,
) -> None:
    """Atomically write UTF-8 text via sibling staging file + `os.replace`, cleaning up on error."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
    try:
        with open(tmp, "w", encoding=encoding, newline=newline) as fh:
            fh.write(content)
            if fsync:
                fh.flush()
                os.fsync(fh.fileno())
        os.replace(tmp, target)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
        raise


def atomic_write_json(
    path: Path,
    data: Any,
    *,
    indent: int | None = 2,
    fsync: bool = False,
) -> None:
    """Atomically serialize JSON data to disk with staging-file cleanup on failure."""
    payload = json.dumps(data, ensure_ascii=False, indent=indent) + "\n"
    atomic_write_text(path, payload, encoding="utf-8", newline="\n", fsync=fsync)


def read_json_safe(
    path: Path | None,
    *,
    max_bytes: int | None = None,
    reject_links: bool = False,
) -> dict[str, Any] | None:
    """Read a JSON object safely; returns None when missing, non-dict, corrupt, or blocked."""
    if path is None:
        return None
    p = Path(path)
    try:
        if reject_links or max_bytes is not None:
            st = os.lstat(p)
            if reject_links and stat_is_reparse_or_link(st, p):
                return None
            if not stat.S_ISREG(st.st_mode):
                return None
            if max_bytes is not None and st.st_size > max_bytes:
                return None
        elif not p.is_file():
            return None
        obj = json.loads(p.read_text(encoding="utf-8-sig"))
        return obj if isinstance(obj, dict) else None
    except (OSError, ValueError, RecursionError):
        return None


def pid_alive(pid: int | None, *, default_invalid: bool = False) -> bool:
    """Cross-platform process liveness check handling Windows ERROR_ACCESS_DENIED (5) accurately."""
    if not pid or pid <= 0:
        return default_invalid
    if os.name == "nt":
        try:
            k32 = ctypes.windll.kernel32
            handle = k32.OpenProcess(0x1000, False, int(pid))
            if not handle:
                return ctypes.GetLastError() == 5
            try:
                code = ctypes.c_ulong(0)
                if k32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return int(code.value) == 259
                return True
            finally:
                k32.CloseHandle(handle)
        except Exception:
            return default_invalid
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def kill_pid_tree(
    pid: int,
    *,
    sigkill_only: bool = False,
    wait_sigterm: float = 0.2,
    timeout: float = 10.0,
) -> None:
    """Terminate a process tree by PID across Windows (`taskkill /T /F`) and POSIX process groups."""
    if pid <= 0:
        return
    if os.name == "nt":
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True,
                stdin=subprocess.DEVNULL,
                shell=False,
                creationflags=WIN_NO_WINDOW,
                timeout=timeout,
                check=False,
            )
            if not sigkill_only:
                time.sleep(0.05)
        return
    sigs = (signal.SIGKILL,) if sigkill_only else (signal.SIGTERM, signal.SIGKILL)
    for sig in sigs:
        try:
            os.killpg(os.getpgid(pid) if sigkill_only else pid, sig)
        except ProcessLookupError:
            break
        except (OSError, AttributeError):
            try:
                os.kill(pid, sig)
            except OSError:
                break
        if sig == signal.SIGTERM and wait_sigterm > 0:
            time.sleep(wait_sigterm)


def resolve_node_cli(
    name: str,
    rel_entries: tuple[str, ...],
    *,
    env_var: str = "",
    which_fn=None,
    fallback_name: bool = True,
) -> list[str] | None:
    """Resolve a Node-backed CLI, unwrapping Windows `.cmd` shims directly to `[node, entry.js]`."""
    if env_var:
        explicit = os.environ.get(env_var, "").strip()
        if explicit:
            return [explicit]
    wfn = which_fn or shutil.which
    found = wfn(name)
    if not found:
        return [name] if fallback_name else None
    p = Path(found)
    if os.name == "nt" and p.suffix.lower() in {"", ".cmd", ".bat"}:
        base = p.parent
        for rel in rel_entries:
            entry = base / rel
            if entry.is_file():
                local_node = base / "node.exe"
                node = str(local_node) if local_node.is_file() else (wfn("node") or "node")
                return [node, str(entry)]
    return [found]


def parse_semver(raw: str, *, strict: bool = False) -> tuple[int, int, int] | None:
    """Parse a semantic version string into `(major, minor, patch)`."""
    if strict:
        m = _SEMVER_RE.search(str(raw or ""))
        return (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)) if m else None
    parts = [int(x) for x in str(raw or "").strip().lstrip("vV").split(".")[:3] if x.isdigit()]
    while len(parts) < 3:
        parts.append(0)
    return parts[0], parts[1], parts[2]


def load_gate_module(repo_root: Path, name: str, *, prefix: str = "_rds_gate_"):
    """Dynamically load a script from `skills/research-gate/scripts/`."""
    p = Path(repo_root) / "skills" / "research-gate" / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"{prefix}{name}", p)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def load_quota_router():
    """Import `quota_router` lazily from the local scripts directory, returning None on error."""
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    try:
        import quota_router  # noqa: E402

        return quota_router
    except Exception:
        return None
