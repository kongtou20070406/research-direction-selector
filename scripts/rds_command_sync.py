"""Safe locked mirror sync, strict manifest verification, and rollback for RDS slash commands."""

from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import stat
import sys
import time
from collections.abc import Callable
from pathlib import Path

sys.dont_write_bytecode = True

if __package__:
    from . import rds_commands as _rc
else:
    import rds_commands as _rc  # type: ignore[no-redef]

MANIFEST_FILENAME = ".rds-commands-manifest.json"
LOCK_FILENAME = ".rds-commands.lock"
MANIFEST_SCHEMA_VERSION = 1
MANIFEST_MAX_BYTES = 65_536
SYNC_CLIENT_TARGETS: tuple[tuple[str, str], ...] = ((".claude", "commands"), (".codex", "prompts"))

_MANIFEST_KEY_RE = re.compile(r"^[a-z][a-z0-9-]{0,31}\.md$")
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")


def _is_reparse_st(st: os.stat_result) -> bool:
    return stat.S_ISLNK(st.st_mode) or (os.name == "nt" and bool(getattr(st, "st_file_attributes", 0) & 0x400))


def _is_reparse_or_link(p: Path) -> bool:
    """True for symlinks, broken symlinks, and Windows junctions/reparse points (Python 3.11+)."""
    try:
        return _is_reparse_st(os.lstat(p))
    except OSError:
        return False


def _lstat_id_nlink(p: Path) -> tuple[tuple[int, int] | None, int]:
    try:
        st = os.lstat(p)
    except OSError:
        return None, 0
    return ((int(st.st_dev), int(st.st_ino)) if st.st_ino else None), int(getattr(st, "st_nlink", 1) or 0)


def _file_identity(p: Path) -> tuple[int, int] | None:
    return _lstat_id_nlink(p)[0]


def _unlink_if_real(p: Path) -> None:
    with contextlib.suppress(OSError):
        if not _is_reparse_or_link(p):
            p.unlink()


def _write_all_fd(fd: int, data: bytes) -> bool:
    view, total = memoryview(data), 0
    while total < len(view):
        n = os.write(fd, view[total:])
        if n <= 0:
            return False
        total += n
    return True


def _inspect_target_dir(base: Path, parent_rel: str, sub: str) -> tuple[str, Path]:
    """Inspect `<base>/<parent_rel>/<sub>` without following symlinks or Windows junctions."""
    def _dstate(p: Path) -> str:
        try:
            st = os.lstat(p)
        except FileNotFoundError:
            return "missing"
        except OSError:
            return "conflict"
        return "conflict" if (_is_reparse_st(st) or not stat.S_ISDIR(st.st_mode)) else "ok"

    parent, tdir = base / parent_rel, base / parent_rel / sub
    ps = _dstate(parent)
    if ps != "ok":
        return ("absent" if ps == "missing" else "conflict"), tdir
    ts = _dstate(tdir)
    return ("ready_missing" if ts == "missing" else ("ready" if ts == "ok" else "conflict")), tdir


def _strict_json_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out, seen_low = {}, set()
    for k, v in pairs:
        if k in out or k.lower() in seen_low:
            raise ValueError(f"duplicate or case-alias JSON key: {k!r}")
        seen_low.add(k.lower())
        out[k] = v
    return out


def _read_manifest(tdir: Path) -> tuple[dict[str, str], str | None]:
    mpath = tdir / MANIFEST_FILENAME
    try:
        mst = os.lstat(mpath)
    except FileNotFoundError:
        return {}, None
    except OSError as exc:
        return {}, f"unreadable manifest: {exc}"
    if _is_reparse_st(mst) or not stat.S_ISREG(mst.st_mode) or int(getattr(mst, "st_nlink", 1) or 0) > 1:
        return {}, "manifest path is a symlink, junction, hardlink, or non-regular file"
    if mst.st_size > MANIFEST_MAX_BYTES:
        return {}, f"manifest exceeds {MANIFEST_MAX_BYTES} bytes"
    try:
        raw_bytes = mpath.read_bytes()
        if len(raw_bytes) > MANIFEST_MAX_BYTES:
            return {}, f"manifest exceeds {MANIFEST_MAX_BYTES} bytes"
        data = json.loads(raw_bytes.decode("utf-8-sig"), object_pairs_hook=_strict_json_pairs)
        resolved_tdir = tdir.resolve()
    except (OSError, UnicodeError, ValueError, RecursionError) as exc:
        return {}, f"malformed manifest JSON: {exc}"
    if (
        not isinstance(data, dict) or set(data.keys()) != {"schema", "files"}
        or type(data["schema"]) is not int or data["schema"] != MANIFEST_SCHEMA_VERSION
        or not isinstance(data["files"], dict)
    ):
        return {}, "invalid manifest schema"
    files: dict[str, str] = {}
    for k, v in data["files"].items():
        if not isinstance(k, str) or not _MANIFEST_KEY_RE.fullmatch(k) or k[:-3] in _rc._WINDOWS_RESERVED_STEMS:
            return {}, f"invalid manifest entry: {k!r}"
        if not isinstance(v, str) or not _SHA256_HEX_RE.fullmatch(v):
            return {}, f"invalid manifest sha256 for {k!r}"
        cand = resolved_tdir / k
        try:
            if cand.parent != resolved_tdir or cand.relative_to(resolved_tdir) != Path(k):
                return {}, f"manifest entry escapes target dir: {k!r}"
        except ValueError:
            return {}, f"manifest entry escapes target dir: {k!r}"
        files[k] = v
    return files, None


def _scan_target_index(tdir: Path) -> tuple[dict[str, Path], dict[tuple[int, int], list[Path]], set[tuple[int, int]]]:
    by_name, by_id, multi_ids = {}, {}, set()
    if not tdir.is_dir():
        return by_name, by_id, multi_ids
    with os.scandir(tdir) as it:
        for ent in it:
            p = Path(ent.path)
            by_name[ent.name] = p
            ident, nlink = _lstat_id_nlink(p)
            if ident is not None:
                bucket = by_id.setdefault(ident, [])
                bucket.append(p)
                if nlink > 1 or len(bucket) > 1:
                    multi_ids.add(ident)
    return by_name, by_id, multi_ids


def _resolve_target_entry(
    tdir: Path, fname: str, by_name: dict[str, Path], by_id: dict[tuple[int, int], list[Path]],
) -> tuple[Path | None, tuple[int, int] | None, int]:
    """Resolve `fname` in `tdir` via exact name or same-name case-insensitive inode alias."""
    if fname in by_name:
        return (by_name[fname], *_lstat_id_nlink(by_name[fname]))
    probe = tdir / fname
    try:
        st = os.lstat(probe)
    except FileNotFoundError:
        return None, None, 0
    except OSError:
        return probe, None, 0
    ident = (int(st.st_dev), int(st.st_ino)) if st.st_ino else None
    nlink = int(getattr(st, "st_nlink", 1) or 0)
    if ident is not None and ident in by_id:
        for cand in by_id[ident]:
            if cand.name.lower() == fname.lower():
                return cand, ident, nlink
    return probe, ident, nlink


def _read_disk_sha(disk_p: Path, ident: tuple[int, int] | None, nlink: int, multi_ids: set[tuple[int, int]]) -> str | None:
    if _is_reparse_or_link(disk_p) or not disk_p.is_file() or nlink > 1 or (ident is not None and ident in multi_ids):
        return None
    try:
        return _rc._sha256_lf(disk_p.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError):
        return None


def _plan_single_target(
    base: Path, parent_rel: str, sub: str, cmds: dict[str, dict[str, object]],
    rendered: dict[str, str], expected_sha: dict[str, str],
) -> dict[str, object] | None:
    state, tdir = _inspect_target_dir(base, parent_rel, sub)
    if state == "absent":
        return None
    plan: dict[str, object] = {
        "parent_rel": parent_rel, "sub": sub, "dir": tdir, "dir_state": state, "manifest": {}, "manifest_meta": None,
        "writes": [], "updates": [], "unchanged": [], "removes": [], "prune_manifest": [], "conflicts": [],
    }
    if state == "conflict":
        plan["conflicts"] = [f"unsafe target directory (symlink/junction/non-dir): {tdir}"]
        return plan
    manifest, mf_err = _read_manifest(tdir) if state == "ready" else ({}, None)
    if mf_err:
        plan["conflicts"] = [f"{tdir / MANIFEST_FILENAME}: {mf_err}"]
        return plan
    plan["manifest"] = dict(manifest)
    if state == "ready":
        mpath = tdir / MANIFEST_FILENAME
        try:
            os.lstat(mpath)
        except FileNotFoundError:
            plan["manifest_meta"] = None
        except OSError as exc:
            plan["conflicts"] = [f"{mpath}: {exc}"]
            return plan
        else:
            try:
                plan["manifest_meta"] = (_file_identity(mpath), _rc._sha256_lf(mpath.read_text(encoding="utf-8-sig")))
            except (OSError, UnicodeError) as exc:
                plan["conflicts"] = [f"{mpath}: {exc}"]
                return plan
    try:
        by_name, by_id, multi_ids = _scan_target_index(tdir) if state == "ready" else ({}, {}, set())
    except OSError as exc:
        plan["conflicts"] = [f"unreadable target directory {tdir}: {exc}"]
        return plan

    mf_by_name = {k: (k, v) for k, v in manifest.items()}
    mf_by_id: dict[tuple[tuple[int, int], str], tuple[str, str]] = {}
    for mf_key, rec_sha in manifest.items():
        _, m_ident, m_nlink = _resolve_target_entry(tdir, mf_key, by_name, by_id)
        if m_ident is not None and m_nlink <= 1 and m_ident not in multi_ids:
            mf_by_id[(m_ident, mf_key.lower())] = (mf_key, rec_sha)
    active_names, active_case_ids = set(), set()
    for name in sorted(cmds):
        fname = f"{name}.md"
        active_names.add(fname)
        disk_p, ident, nlink = _resolve_target_entry(tdir, fname, by_name, by_id)
        if disk_p is None:
            plan["writes"].append((name, tdir / fname, rendered[name], expected_sha[name]))
            continue
        low_disk = disk_p.name.lower()
        if ident is not None:
            active_case_ids.add((ident, low_disk))
        cur_sha = _read_disk_sha(disk_p, ident, nlink, multi_ids)
        mf_hit = mf_by_id.get((ident, low_disk)) if ident is not None else None
        if mf_hit is None or low_disk != mf_hit[0].lower():
            mf_hit = mf_by_name.get(disk_p.name) or (mf_by_name.get(fname) if low_disk == fname else None)
        if cur_sha is None or mf_hit is None:
            plan["conflicts"].append(str(disk_p))
            continue
        mf_key, rec_sha = mf_hit
        active_names.update((mf_key, disk_p.name))
        if cur_sha == expected_sha[name]:
            plan["unchanged"].append((name, disk_p, mf_key, expected_sha[name]))
        elif cur_sha == rec_sha:
            plan["updates"].append((name, disk_p, mf_key, ident, rec_sha, rendered[name], expected_sha[name]))
        else:
            plan["conflicts"].append(str(disk_p))
    for mf_key, rec_sha in sorted(manifest.items()):
        if mf_key in active_names:
            continue
        disk_p, ident, nlink = _resolve_target_entry(tdir, mf_key, by_name, by_id)
        if ident is not None and (ident, mf_key.lower()) in active_case_ids:
            continue
        if disk_p is None:
            plan["prune_manifest"].append(mf_key)
        elif _read_disk_sha(disk_p, ident, nlink, multi_ids) == rec_sha:
            plan["removes"].append((mf_key, disk_p, ident, rec_sha))
        else:
            plan["conflicts"].append(str(disk_p))
    return plan


def plan_command_sync(repo_root: Path = _rc.REPO_ROOT, *, home: Path | None = None) -> dict[str, object]:
    """Build the single read-only sync plan consumed identically by `commands_status()` and `sync_commands()`."""
    state, cmds, src_errs = _rc._scan_source_commands(repo_root)
    if state != "ok":
        return {"source_state": state, "source_errors": src_errs, "commands": {}, "targets": []}
    rendered = {n: _rc.render_canonical_command(c) for n, c in sorted(cmds.items())}
    expected_sha = {n: _rc._sha256_lf(t) for n, t in rendered.items()}
    base = home or Path.home()
    targets = [tp for pr, sub in SYNC_CLIENT_TARGETS if (tp := _plan_single_target(base, pr, sub, cmds, rendered, expected_sha)) is not None]
    return {"source_state": "ok", "source_errors": [], "commands": cmds, "rendered": rendered, "expected_sha": expected_sha, "targets": targets}


@contextlib.contextmanager
def _target_dir_lock(tdir: Path, timeout_sec: float = 2.0):
    lock_p, deadline = tdir / LOCK_FILENAME, time.monotonic() + timeout_sec
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    token = f"{os.getpid()}:{secrets.token_hex(8)}\n".encode("ascii")
    lock_ident: tuple[int, int] | None = None
    while True:
        if _is_reparse_or_link(lock_p):
            raise OSError(f"unsafe lock path: {lock_p}")
        try:
            fd = os.open(str(lock_p), flags, 0o600)
        except FileExistsError:
            if time.monotonic() >= deadline:
                raise OSError(f"lock busy: {lock_p}")
            time.sleep(0.02)
            continue
        try:
            try:
                fst = os.fstat(fd)
                lock_ident = (int(fst.st_dev), int(fst.st_ino)) if fst.st_ino else None
                if not _write_all_fd(fd, token):
                    raise OSError(f"short lock write: {lock_p}")
            finally:
                os.close(fd)
        except BaseException:
            if lock_ident is None or _file_identity(lock_p) == lock_ident:
                _unlink_if_real(lock_p)
            raise
        break
    try:
        yield
    finally:
        same_id = lock_ident is None or _file_identity(lock_p) == lock_ident
        same_tok = False
        if same_id and not _is_reparse_or_link(lock_p):
            with contextlib.suppress(OSError):
                same_tok = lock_p.read_bytes() == token
        if same_id and same_tok:
            _unlink_if_real(lock_p)


def _exclusive_write_new(dest: Path, content: str | bytes) -> bool:
    """Create a brand-new file exclusively (`O_EXCL`), writing all bytes or unlinking on partial/failed write."""
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    data = content if isinstance(content, bytes) else content.encode("utf-8")
    try:
        fd = os.open(str(dest), flags, 0o644)
    except OSError:
        return False
    ok = closed = False
    try:
        if _write_all_fd(fd, data):
            os.close(fd)
            closed = ok = True
        return ok
    except OSError:
        return False
    finally:
        if not closed:
            with contextlib.suppress(OSError):
                os.close(fd)
        if not ok:
            _unlink_if_real(dest)


def _write_temp_atomic_replace(
    tdir: Path, dest: Path, content: str | bytes, *, pre_replace: Callable[[], bool] | None = None,
) -> bool:
    tmp = tdir / f".rds-tmp-{os.getpid()}-{secrets.token_hex(6)}.tmp"
    if not _exclusive_write_new(tmp, content):
        return False
    try:
        if _is_reparse_or_link(dest) or (pre_replace is not None and not pre_replace()):
            return False
        os.replace(str(tmp), str(dest))
        return True
    except OSError:
        return False
    finally:
        if tmp.exists():
            _unlink_if_real(tmp)


def _verify_live_target(dest: Path, expected_ident: tuple[int, int] | None, expected_sha: str) -> bool:
    try:
        st = os.lstat(dest)
    except OSError:
        return False
    if _is_reparse_st(st) or not stat.S_ISREG(st.st_mode) or int(getattr(st, "st_nlink", 1) or 0) > 1:
        return False
    live_ident = (int(st.st_dev), int(st.st_ino)) if st.st_ino else None
    if expected_ident is not None and live_ident != expected_ident:
        return False
    try:
        return _rc._sha256_lf(dest.read_text(encoding="utf-8-sig")) == expected_sha
    except (OSError, UnicodeError):
        return False


def _atomic_replace_checked(
    tdir: Path, dest: Path, expected_ident: tuple[int, int] | None, expected_rec_sha: str, content: str | bytes,
) -> bool:
    """Write temp file first, then re-verify live target immediately before `os.replace()`."""
    return _write_temp_atomic_replace(tdir, dest, content, pre_replace=lambda: _verify_live_target(dest, expected_ident, expected_rec_sha))


def _checked_unlink(dest: Path, expected_ident: tuple[int, int] | None, expected_rec_sha: str) -> bool:
    try:
        if _verify_live_target(dest, expected_ident, expected_rec_sha):
            dest.unlink()
            return True
    except OSError:
        pass
    return False


def _snapshot_verified_bytes(path: Path, expected_sha: str) -> bytes | None:
    try:
        raw = path.read_bytes()
        return raw if _rc._sha256_lf(raw.decode("utf-8-sig")) == expected_sha else None
    except (OSError, UnicodeError):
        return None


def _apply_locked_target(tdir: Path, tp: dict[str, object]) -> tuple[list[str], list[str], list[str], list[str]]:
    w_out, u_out, r_out, c_out = [], [], [], list(tp["conflicts"])
    new_mf: dict[str, str] = dict(tp["manifest"])
    created_new, updated_old, removed_old = [], [], []
    for name, dest, content, sha in tp["writes"]:
        if _exclusive_write_new(dest, content):
            new_mf[f"{name}.md"] = sha
            created_new.append((dest, _file_identity(dest), sha))
            w_out.append(str(dest))
        else:
            c_out.append(str(dest))
    for name, dest, mf_key, ident, rec_sha, content, sha in tp["updates"]:
        orig = _snapshot_verified_bytes(dest, rec_sha)
        if orig is not None and _atomic_replace_checked(tdir, dest, ident, rec_sha, content):
            new_mf.pop(mf_key, None)
            new_mf[f"{name}.md"] = sha
            updated_old.append((dest, _file_identity(dest), sha, orig))
            w_out.append(str(dest))
        else:
            c_out.append(str(dest))
    for name, dest, mf_key, sha in tp["unchanged"]:
        new_mf.pop(mf_key, None)
        new_mf[f"{name}.md"] = sha
        u_out.append(str(dest))
    for mf_key, disk_p, ident, rec_sha in tp["removes"]:
        orig = _snapshot_verified_bytes(disk_p, rec_sha)
        if orig is not None and _checked_unlink(disk_p, ident, rec_sha):
            new_mf.pop(mf_key, None)
            removed_old.append((disk_p, orig))
            r_out.append(str(disk_p))
        else:
            c_out.append(str(disk_p))
    for mf_key in tp["prune_manifest"]:
        new_mf.pop(mf_key, None)
    if new_mf != tp["manifest"]:
        mpath, mf_meta = tdir / MANIFEST_FILENAME, tp.get("manifest_meta")
        if new_mf:
            mbody = json.dumps({"schema": MANIFEST_SCHEMA_VERSION, "files": dict(sorted(new_mf.items()))}, indent=2) + "\n"
            if mf_meta is None:
                commit_ok = _exclusive_write_new(mpath, mbody)
            else:
                commit_ok = _atomic_replace_checked(tdir, mpath, mf_meta[0], mf_meta[1], mbody)
        elif mf_meta is not None:
            commit_ok = _checked_unlink(mpath, mf_meta[0], mf_meta[1])
        else:
            commit_ok = not mpath.exists() and not _is_reparse_or_link(mpath)
        if not commit_ok:
            c_out.append(str(mpath))
            rb_w, rb_r = set(), set()
            for d, ident, sha in created_new:
                (rb_w.add(str(d)) if _checked_unlink(d, ident, sha) else c_out.append(f"rollback_failed: {d}"))
            for d, pid, nsha, orig in updated_old:
                (rb_w.add(str(d)) if _atomic_replace_checked(tdir, d, pid, nsha, orig) else c_out.append(f"rollback_failed: {d}"))
            for p, orig in removed_old:
                (rb_r.add(str(p)) if _exclusive_write_new(p, orig) else c_out.append(f"rollback_failed: {p}"))
            w_out, r_out = [w for w in w_out if w not in rb_w], [r for r in r_out if r not in rb_r]
    return w_out, u_out, r_out, c_out


def sync_commands(repo_root: Path = _rc.REPO_ROOT, *, home: Path | None = None, dry_run: bool = False) -> dict[str, object]:
    """Execute the validated sync plan under per-dir lock with exclusive creation and re-verified atomic replacement."""
    plan = plan_command_sync(repo_root, home=home)
    if plan["source_state"] != "ok":
        return {
            "source_state": plan["source_state"], "source_errors": list(plan["source_errors"]),
            "targets": [], "commands": [], "written": [], "unchanged": [], "removed": [], "conflicts": [],
        }
    cmds, rendered, expected_sha, base = plan["commands"], plan["rendered"], plan["expected_sha"], home or Path.home()
    written, unchanged, removed, conflicts, target_dirs = [], [], [], [], []
    for tp0 in plan["targets"]:
        tdir: Path = tp0["dir"]
        target_dirs.append(str(tdir))
        if tp0["dir_state"] == "conflict":
            conflicts.extend(tp0["conflicts"])
            continue
        if dry_run:
            conflicts.extend(tp0["conflicts"])
            written.extend(str(d) for _, d, *_ in tp0["writes"] + tp0["updates"])
            unchanged.extend(str(d) for _, d, *_ in tp0["unchanged"])
            removed.extend(str(p) for _, p, *_ in tp0["removes"])
            continue
        if tp0["dir_state"] == "ready_missing" and not any(tp0[k] for k in ("writes", "updates", "removes", "prune_manifest", "unchanged")):
            continue
        try:
            if tp0["dir_state"] == "ready_missing":
                if _inspect_target_dir(base, str(tp0["parent_rel"]), str(tp0["sub"]))[0] == "conflict":
                    conflicts.append(f"unsafe target directory (symlink/junction/non-dir): {tdir}")
                    continue
                tdir.mkdir(parents=True, exist_ok=True)
            with _target_dir_lock(tdir):
                tp = _plan_single_target(base, str(tp0["parent_rel"]), str(tp0["sub"]), cmds, rendered, expected_sha)
                if tp is None or tp["dir_state"] == "conflict":
                    conflicts.extend(tp["conflicts"] if tp else [f"target vanished: {tdir}"])
                    continue
                w, u, r, c = _apply_locked_target(tdir, tp)
                written, unchanged, removed, conflicts = written + w, unchanged + u, removed + r, conflicts + c
        except OSError as exc:
            conflicts.append(f"{tdir}: {exc}")
    return {
        "source_state": "ok", "source_errors": [], "targets": target_dirs, "commands": sorted(cmds.keys()),
        "written": written, "unchanged": unchanged, "removed": removed, "conflicts": conflicts,
    }


def commands_status(repo_root: Path = _rc.REPO_ROOT, *, home: Path | None = None) -> tuple[list[str], int]:
    """Return `(status_lines, problem_count)` directly from the shared read-only sync plan."""
    plan = plan_command_sync(repo_root, home=home)
    if plan["source_state"] != "ok":
        return [f"BAD cmds  source {plan['source_state']}: {e}" for e in plan["source_errors"]], len(plan["source_errors"])
    cmds, lines, bad = plan["commands"], [], 0
    for tp in plan["targets"]:
        tdir, mf = tp["dir"], tp["manifest"]
        mf_drifted = [n for n, _, k, sha in tp["unchanged"] if k != f"{n}.md" or mf.get(k) != sha]
        missing = [n for n, *_ in tp["writes"]]
        drifted = sorted([n for n, *_ in tp["updates"]] + mf_drifted)
        stale = [Path(k).stem for k, *_ in tp["removes"]] + [Path(k).stem for k in tp["prune_manifest"]]
        n_conf = len(tp["conflicts"])
        probs = len(missing) + len(drifted) + len(stale) + n_conf
        bad += probs
        if probs == 0:
            lines.append(f"OK  cmds  {len(cmds):2d} synced   {tdir}")
        else:
            parts = [p for p in (f"missing={','.join(missing)}" if missing else "", f"drifted={','.join(drifted)}" if drifted else "", f"stale={','.join(stale)}" if stale else "", f"conflict={n_conf}" if n_conf else "") if p]
            lines.append(f"BAD cmds  {', '.join(parts)} (run `python scripts/sync_skills.py sync-commands`)  {tdir}")
    return lines, bad
