"""Safe locked mirror sync, strict manifest verification, skill-dir sync, and rollback for RDS slash commands."""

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

import rds.kernel.commands as _rc

MANIFEST_FILENAME = ".rds-commands-manifest.json"
LOCK_FILENAME = ".rds-commands.lock"
MANIFEST_SCHEMA_VERSION = 1
MANIFEST_MAX_BYTES = 65_536
SYNC_CLIENT_TARGETS: tuple[tuple[str, str], ...] = ((".claude", "commands"), (".codex", "prompts"))
SYNC_SKILL_DIR_TARGETS: tuple[tuple[str, str], ...] = ((".gemini/config", "skills"),)

_MANIFEST_KEY_RE = re.compile(r"^[a-z][a-z0-9-]{0,31}\.md$")
_SKILL_MANIFEST_KEY_RE = re.compile(r"^[a-z][a-z0-9-]{0,31}/SKILL\.md$")
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")


def _is_reparse_st(st: os.stat_result) -> bool:
    return stat.S_ISLNK(st.st_mode) or (os.name == "nt" and bool(getattr(st, "st_file_attributes", 0) & 0x400))


def _is_reparse_or_link(p: Path) -> bool:
    """True for symlinks, broken symlinks, and Windows junctions/reparse points."""
    try:
        return _is_reparse_st(os.lstat(p))
    except OSError:
        return False


def _lstat_id_nlink(p: Path) -> tuple[tuple[int, int] | None, int]:
    try:
        st = os.lstat(p)
        return ((int(st.st_dev), int(st.st_ino)) if st.st_ino else None), int(getattr(st, "st_nlink", 1) or 0)
    except OSError:
        return None, 0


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


def is_real_dir(p: Path, is_reparse_st=_is_reparse_st) -> bool:
    try:
        st = os.lstat(p)
    except OSError:
        return False
    return (not is_reparse_st(st)) and stat.S_ISDIR(st.st_mode)


def _dir_ok(tdir: Path, tdir_ident: tuple[int, int] | None, mod=None) -> bool:
    m = sys.modules[__name__] if mod is None else mod
    if tdir_ident is None:
        return True
    return (not m._is_reparse_or_link(tdir)) and m._file_identity(tdir) == tdir_ident


def _inspect_target_dir(base: Path, parent_rel: str, sub: str) -> tuple[str, Path]:
    """Inspect `<base>/<parent_rel>/<sub>` component-by-component without following symlinks or junctions."""
    def _dstate(p: Path) -> str:
        try:
            st = os.lstat(p)
        except FileNotFoundError:
            return "missing"
        except OSError:
            return "conflict"
        return "conflict" if (_is_reparse_st(st) or not stat.S_ISDIR(st.st_mode)) else "ok"

    cur, tdir = base, base / Path(parent_rel) / sub
    for part in Path(parent_rel).parts:
        cur = cur / part
        if (ps := _dstate(cur)) != "ok":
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


def _read_manifest_with_meta(
    tdir: Path, *, layout: str = "flat",
) -> tuple[dict[str, str], tuple[tuple[int, int] | None, str] | None, str | None]:
    mpath = tdir / MANIFEST_FILENAME
    try:
        mst = os.lstat(mpath)
    except FileNotFoundError:
        return {}, None, None
    except OSError as exc:
        return {}, None, f"unreadable manifest: {exc}"
    if _is_reparse_st(mst) or not stat.S_ISREG(mst.st_mode) or int(getattr(mst, "st_nlink", 1) or 0) > 1:
        return {}, None, "manifest path is a symlink, junction, hardlink, or non-regular file"
    if mst.st_size > MANIFEST_MAX_BYTES:
        return {}, None, f"manifest exceeds {MANIFEST_MAX_BYTES} bytes"
    try:
        raw_bytes = mpath.read_bytes()
        if len(raw_bytes) > MANIFEST_MAX_BYTES:
            return {}, None, f"manifest exceeds {MANIFEST_MAX_BYTES} bytes"
        raw_text = raw_bytes.decode("utf-8-sig")
        data = json.loads(raw_text, object_pairs_hook=_strict_json_pairs)
        resolved_tdir = tdir.resolve()
    except (OSError, UnicodeError, ValueError, RecursionError) as exc:
        return {}, None, f"malformed manifest JSON: {exc}"
    if (
        not isinstance(data, dict) or set(data.keys()) != {"schema", "files"}
        or type(data["schema"]) is not int or data["schema"] != MANIFEST_SCHEMA_VERSION
        or not isinstance(data["files"], dict)
    ):
        return {}, None, "invalid manifest schema"
    files: dict[str, str] = {}
    key_re = _SKILL_MANIFEST_KEY_RE if layout == "skill_dir" else _MANIFEST_KEY_RE
    for k, v in data["files"].items():
        stem = k.split("/", 1)[0] if layout == "skill_dir" else k[:-3]
        if not isinstance(k, str) or not key_re.fullmatch(k) or stem in _rc._WINDOWS_RESERVED_STEMS:
            return {}, None, f"invalid manifest entry: {k!r}"
        if not isinstance(v, str) or not _SHA256_HEX_RE.fullmatch(v):
            return {}, None, f"invalid manifest sha256 for {k!r}"
        cand, expected_parent = resolved_tdir / k, (resolved_tdir / stem if layout == "skill_dir" else resolved_tdir)
        if cand.parent != expected_parent or not cand.is_relative_to(resolved_tdir) or cand.relative_to(resolved_tdir) != Path(k):
            return {}, None, f"manifest entry escapes target dir: {k!r}"
        files[k] = v
    ident = (int(mst.st_dev), int(mst.st_ino)) if mst.st_ino else None
    return files, (ident, _rc._sha256_lf(raw_text)), None


def _read_manifest(tdir: Path, *, layout: str = "flat") -> tuple[dict[str, str], str | None]:
    files, _, err = _read_manifest_with_meta(tdir, layout=layout)
    return files, err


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
    match = next((c for c in by_id.get(ident, ()) if c.name.lower() == fname.lower()), None) if ident is not None else None
    return (match or probe), ident, nlink


def _read_disk_sha(disk_p: Path, ident: tuple[int, int] | None, nlink: int, multi_ids: set[tuple[int, int]]) -> str | None:
    if _is_reparse_or_link(disk_p) or not disk_p.is_file() or nlink > 1 or (ident is not None and ident in multi_ids):
        return None
    try:
        return _rc._sha256_lf(disk_p.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError):
        return None


def inspect_skill_subdir(
    tdir: Path, stem: str, by_name: dict[str, Path], by_id: dict[tuple[int, int], list[Path]], mod=None,
    low_by_name: dict[str, list[Path]] | None = None,
) -> tuple[str, Path, Path | None, tuple[int, int] | None, int]:
    """Inspect `<tdir>/<stem>/SKILL.md` without following symlinks/junctions (case-safe on Windows and POSIX)."""
    m = sys.modules[__name__] if mod is None else mod
    sdir, _, _ = m._resolve_target_entry(tdir, stem, by_name, by_id)
    if sdir is None and low_by_name:
        case_hits = low_by_name.get(stem.lower(), [])
        if len(case_hits) > 1:
            return "case_collision", case_hits[0], None, None, 0
        if len(case_hits) == 1:
            sdir = case_hits[0]
    if sdir is None:
        return "missing", tdir / stem, None, None, 0
    if not is_real_dir(sdir, m._is_reparse_st):
        return "unsafe_dir", sdir, None, None, 0
    try:
        s_by_name, s_by_id, _ = m._scan_target_index(sdir)
    except OSError:
        return "unsafe_dir", sdir, None, None, 0
    skill_p, f_ident, f_nlink = m._resolve_target_entry(sdir, "SKILL.md", s_by_name, s_by_id)
    if skill_p is None:
        return "dir_no_skill", sdir, None, None, 0
    return "ok", sdir, skill_p, f_ident, f_nlink


def _find_shadowed_agent_skill(base: Path | None, name: str) -> Path | None:
    if base is None:
        return None
    adir = base / ".agents" / "skills"
    try:
        if not adir.is_dir():
            return None
        with os.scandir(adir) as it:
            for ent in it:
                if ent.name.lower() == name.lower():
                    return Path(ent.path)
    except OSError:
        return None
    return None


def plan_skill_dir_entries(
    tdir: Path, cmds: dict[str, dict[str, object]], rendered: dict[str, str], expected_sha: dict[str, str],
    manifest: dict[str, str], by_name: dict[str, Path], by_id: dict[tuple[int, int], list[Path]],
    plan: dict[str, object], mod=None, *, base: Path | None = None,
) -> None:
    """Populate `plan` for a skill-directory target (`<tdir>/<name>/SKILL.md`) with zero silent takeover."""
    m = sys.modules[__name__] if mod is None else mod
    low_by_name: dict[str, list[Path]] = {}
    for k, p in sorted(by_name.items()):
        low_by_name.setdefault(k.lower(), []).append(p)
    stems = sorted(set(cmds.keys()) | {k.split("/", 1)[0] for k in manifest})
    inspected: dict[str, tuple[str, Path, Path | None, tuple[int, int] | None, int]] = {}
    file_buckets: dict[tuple[int, int], list[Path]] = {}
    file_multi: set[tuple[int, int]] = set()
    for st in stems:
        info = inspect_skill_subdir(tdir, st, by_name, by_id, m, low_by_name)
        inspected[st] = info
        if info[0] == "ok" and info[2] is not None and info[3] is not None:
            bucket = file_buckets.setdefault(info[3], [])
            bucket.append(info[2])
            if info[4] > 1 or len(bucket) > 1:
                file_multi.add(info[3])

    mf_by_low = {k.lower(): (k, v) for k, v in manifest.items()}
    active_mf_keys: set[str] = set()
    for name in sorted(cmds):
        mf_key = f"{name}/SKILL.md"
        dstate, sdir, skill_p, f_ident, f_nlink = inspected[name]
        mf_hit = (mf_key, manifest[mf_key]) if mf_key in manifest else mf_by_low.get(mf_key.lower())
        if dstate == "missing":
            if mf_hit is None:
                shadowed = _find_shadowed_agent_skill(base, name)
                if shadowed is not None:
                    plan["conflicts"].append(str(shadowed))
                    continue
            plan["writes"].append((name, tdir / name / "SKILL.md", rendered[name], expected_sha[name]))
            active_mf_keys.add(mf_key)
            continue
        if mf_hit is None:
            plan["conflicts"].append(str(sdir))
            continue
        orig_key, rec_sha = mf_hit
        active_mf_keys.add(orig_key)
        if os.name != "nt" and sdir.name != name:
            plan["conflicts"].append(str(sdir))
            continue
        if dstate != "ok" or skill_p is None:
            plan["conflicts"].append(str(sdir))
            continue
        cur_sha = m._read_disk_sha(skill_p, f_ident, f_nlink, file_multi)
        if cur_sha is None:
            plan["conflicts"].append(str(skill_p))
        elif cur_sha == expected_sha[name]:
            plan["unchanged"].append((name, skill_p, orig_key, expected_sha[name]))
        elif cur_sha == rec_sha:
            plan["updates"].append((name, skill_p, orig_key, f_ident, rec_sha, rendered[name], expected_sha[name]))
        else:
            plan["conflicts"].append(str(skill_p))

    for mf_key, rec_sha in sorted(manifest.items()):
        if mf_key in active_mf_keys:
            continue
        old_stem = mf_key.split("/", 1)[0]
        dstate, sdir, skill_p, f_ident, f_nlink = inspected[old_stem]
        if dstate in ("missing", "dir_no_skill"):
            plan["prune_manifest"].append(mf_key)
        elif dstate == "ok" and skill_p is not None and (os.name == "nt" or sdir.name == old_stem) and m._read_disk_sha(skill_p, f_ident, f_nlink, file_multi) == rec_sha:
            plan["removes"].append((mf_key, skill_p, f_ident, rec_sha))
        else:
            plan["conflicts"].append(str(skill_p or sdir))


def write_skill_entry(tdir: Path, tdir_ident: tuple[int, int] | None, dest: Path, content: str, mod=None) -> bool:
    m = sys.modules[__name__] if mod is None else mod
    if not _dir_ok(tdir, tdir_ident, m):
        return False
    try:
        os.mkdir(dest.parent, 0o755)
    except OSError:
        return False
    if _dir_ok(tdir, tdir_ident, m) and is_real_dir(dest.parent, m._is_reparse_st) and m._exclusive_write_new(dest, content):
        return True
    with contextlib.suppress(OSError):
        dest.parent.rmdir()
    return False


def replace_skill_entry(
    tdir: Path, tdir_ident: tuple[int, int] | None, dest: Path, ident: tuple[int, int] | None,
    rec_sha: str, content: str | bytes, mod=None, *, mode: int | None = None,
) -> bool:
    m = sys.modules[__name__] if mod is None else mod
    if not _dir_ok(tdir, tdir_ident, m) or not is_real_dir(dest.parent, m._is_reparse_st):
        return False
    ok = m._write_temp_atomic_replace(
        dest.parent,
        dest,
        content,
        pre_replace=lambda: _dir_ok(tdir, tdir_ident, m) and is_real_dir(dest.parent, m._is_reparse_st) and m._verify_live_target(dest, ident, rec_sha),
    )
    if ok and mode is not None and os.name != "nt":
        with contextlib.suppress(OSError):
            os.chmod(dest, stat.S_IMODE(mode))
    return ok


def remove_skill_entry(
    tdir: Path, tdir_ident: tuple[int, int] | None, dest: Path, ident: tuple[int, int] | None, rec_sha: str, mod=None,
) -> tuple[bool, bool, tuple[int, int] | None, int | None, int | None]:
    """Remove `SKILL.md` + empty dir safely; returns `(ok, dir_removed, parent_ident, dir_mode, file_mode)`."""
    m = sys.modules[__name__] if mod is None else mod
    if not _dir_ok(tdir, tdir_ident, m) or not is_real_dir(dest.parent, m._is_reparse_st):
        return False, False, None, None, None
    try:
        pst, fst = os.lstat(dest.parent), os.lstat(dest)
        p_ident = (int(pst.st_dev), int(pst.st_ino)) if pst.st_ino else None
        p_mode, f_mode = stat.S_IMODE(pst.st_mode), stat.S_IMODE(fst.st_mode)
    except OSError:
        return False, False, None, None, None
    if not m._checked_unlink(dest, ident, rec_sha):
        return False, False, None, None, None
    dir_removed = False
    try:
        dest.parent.rmdir()
        dir_removed = True
    except OSError:
        pass
    return True, dir_removed, p_ident, p_mode, f_mode


def restore_removed_skill_entry(
    tdir: Path, tdir_ident: tuple[int, int] | None, dest: Path, orig: bytes,
    dir_removed: bool, parent_ident: tuple[int, int] | None, dir_mode: int | None, file_mode: int | None, mod=None,
) -> bool:
    """Restore removed `SKILL.md` without populating an unrelated replacement directory or aborting on OSError."""
    m = sys.modules[__name__] if mod is None else mod
    try:
        if not _dir_ok(tdir, tdir_ident, m):
            return False
        if dir_removed:
            os.mkdir(dest.parent, dir_mode if dir_mode is not None else 0o755)
            if dir_mode is not None and os.name != "nt":
                with contextlib.suppress(OSError):
                    os.chmod(dest.parent, dir_mode)
        else:
            if not is_real_dir(dest.parent, m._is_reparse_st):
                return False
            if parent_ident is not None and m._file_identity(dest.parent) != parent_ident:
                return False
        if not is_real_dir(dest.parent, m._is_reparse_st) or not m._exclusive_write_new(dest, orig):
            if dir_removed:
                with contextlib.suppress(OSError):
                    dest.parent.rmdir()
            return False
        if file_mode is not None and os.name != "nt":
            with contextlib.suppress(OSError):
                os.chmod(dest, file_mode)
        return True
    except OSError:
        return False


def rollback_locked_target(
    tdir: Path, dir_ident: tuple[int, int] | None, is_skill: bool,
    created_new: list, updated_old: list, removed_old: list,
    w_out: list[str], r_out: list[str], c_out: list[str], mod=None,
) -> tuple[list[str], list[str]]:
    """Best-effort rollback of created/updated/removed entries when manifest commit fails."""
    m = sys.modules[__name__] if mod is None else mod
    rb_w, rb_r = set(), set()
    tdir_ok = lambda: _dir_ok(tdir, dir_ident, m)
    for d, ident, sha in created_new:
        ok_rb = remove_skill_entry(tdir, dir_ident, d, ident, sha, m)[0] if is_skill else (tdir_ok() and m._checked_unlink(d, ident, sha))
        (rb_w.add(str(d)) if ok_rb else c_out.append(f"rollback_failed: {d}"))
    for d, pid, nsha, orig, omode in updated_old:
        ok_rb = replace_skill_entry(tdir, dir_ident, d, pid, nsha, orig, m, mode=omode) if is_skill else (tdir_ok() and m._atomic_replace_checked(tdir, d, pid, nsha, orig))
        if ok_rb and not is_skill and omode is not None and os.name != "nt":
            with contextlib.suppress(OSError):
                os.chmod(d, omode)
        (rb_w.add(str(d)) if ok_rb else c_out.append(f"rollback_failed: {d}"))
    for p, orig, drm, pid, dmode, fmode in removed_old:
        ok_rb = restore_removed_skill_entry(tdir, dir_ident, p, orig, drm, pid, dmode, fmode, m) if is_skill else (tdir_ok() and m._exclusive_write_new(p, orig))
        if ok_rb and not is_skill and fmode is not None and os.name != "nt":
            with contextlib.suppress(OSError):
                os.chmod(p, fmode)
        (rb_r.add(str(p)) if ok_rb else c_out.append(f"rollback_failed: {p}"))
    return [w for w in w_out if w not in rb_w], [r for r in r_out if r not in rb_r]


def _plan_single_target(
    base: Path, parent_rel: str, sub: str, cmds: dict[str, dict[str, object]],
    rendered: dict[str, str], expected_sha: dict[str, str], *, layout: str = "flat",
) -> dict[str, object] | None:
    state, tdir = _inspect_target_dir(base, parent_rel, sub)
    if state == "absent":
        return None
    plan: dict[str, object] = {
        "parent_rel": parent_rel, "sub": sub, "layout": layout, "dir": tdir, "dir_state": state, "manifest": {}, "manifest_meta": None,
        "writes": [], "updates": [], "unchanged": [], "removes": [], "prune_manifest": [], "conflicts": [],
    }
    if state == "conflict":
        plan["conflicts"] = [f"unsafe target directory (symlink/junction/non-dir): {tdir}"]
        return plan
    manifest, mf_meta, mf_err = _read_manifest_with_meta(tdir, layout=layout) if state == "ready" else ({}, None, None)
    if mf_err:
        plan["conflicts"] = [f"{tdir / MANIFEST_FILENAME}: {mf_err}"]
        return plan
    plan["manifest"], plan["manifest_meta"] = dict(manifest), mf_meta
    try:
        by_name, by_id, multi_ids = _scan_target_index(tdir) if state == "ready" else ({}, {}, set())
    except OSError as exc:
        plan["conflicts"] = [f"unreadable target directory {tdir}: {exc}"]
        return plan

    if layout == "skill_dir":
        plan_skill_dir_entries(tdir, cmds, rendered, expected_sha, manifest, by_name, by_id, plan, sys.modules[__name__], base=base)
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
    specs = [(*t, "flat") for t in SYNC_CLIENT_TARGETS] + [(*t, "skill_dir") for t in SYNC_SKILL_DIR_TARGETS]
    targets = [tp for pr, sub, lay in specs if (tp := _plan_single_target(base, pr, sub, cmds, rendered, expected_sha, layout=lay)) is not None]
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
    if not _is_reparse_st(st) and stat.S_ISREG(st.st_mode) and int(getattr(st, "st_nlink", 1) or 0) <= 1:
        live_ident = (int(st.st_dev), int(st.st_ino)) if st.st_ino else None
        if expected_ident is None or live_ident == expected_ident:
            try:
                return _rc._sha256_lf(dest.read_text(encoding="utf-8-sig")) == expected_sha
            except (OSError, UnicodeError):
                return False
    return False


def _atomic_replace_checked(
    tdir: Path, dest: Path, expected_ident: tuple[int, int] | None, expected_rec_sha: str, content: str | bytes,
) -> bool:
    """Write temp file first, then re-verify live target immediately before `os.replace()`."""
    return _write_temp_atomic_replace(tdir, dest, content, pre_replace=lambda: _verify_live_target(dest, expected_ident, expected_rec_sha))


def _snapshot_verified_bytes(path: Path, expected_sha: str) -> bytes | None:
    try:
        raw = path.read_bytes()
        return raw if _rc._sha256_lf(raw.decode("utf-8-sig")) == expected_sha else None
    except (OSError, UnicodeError):
        return None


def _checked_unlink(dest: Path, expected_ident: tuple[int, int] | None, expected_rec_sha: str) -> bool:
    try:
        if _verify_live_target(dest, expected_ident, expected_rec_sha):
            dest.unlink()
            return True
    except OSError:
        pass
    return False


def _apply_locked_target(
    tdir: Path, tp: dict[str, object], *, dir_ident: tuple[int, int] | None = None,
) -> tuple[list[str], list[str], list[str], list[str]]:
    w_out, u_out, r_out, c_out = [], [], [], list(tp["conflicts"])
    new_mf: dict[str, str] = dict(tp["manifest"])
    created_new, updated_old, removed_old = [], [], []
    is_skill, mod = str(tp.get("layout") or "flat") == "skill_dir", sys.modules[__name__]
    key_for = (lambda n: f"{n}/SKILL.md") if is_skill else (lambda n: f"{n}.md")
    tdir_ok = lambda: dir_ident is None or (not _is_reparse_or_link(tdir) and _file_identity(tdir) == dir_ident)
    for name, dest, content, sha in tp["writes"]:
        ok = write_skill_entry(tdir, dir_ident, dest, content, mod) if is_skill else (tdir_ok() and _exclusive_write_new(dest, content))
        if ok:
            new_mf[key_for(name)] = sha
            created_new.append((dest, _file_identity(dest), sha))
            w_out.append(str(dest))
        else:
            c_out.append(str(dest))
    for name, dest, mf_key, ident, rec_sha, content, sha in tp["updates"]:
        orig = _snapshot_verified_bytes(dest, rec_sha) if (tdir_ok() and ((not is_skill) or is_real_dir(dest.parent, _is_reparse_st))) else None
        orig_mode = (stat.S_IMODE(os.lstat(dest).st_mode) if orig is not None else None)
        ok = orig is not None and (
            replace_skill_entry(tdir, dir_ident, dest, ident, rec_sha, content, mod)
            if is_skill
            else _write_temp_atomic_replace(
                tdir, dest, content,
                pre_replace=lambda d=dest, i=ident, s=rec_sha: tdir_ok() and _verify_live_target(d, i, s),
            )
        )
        if ok:
            new_mf.pop(mf_key, None)
            new_mf[key_for(name)] = sha
            updated_old.append((dest, _file_identity(dest), sha, orig, orig_mode))
            w_out.append(str(dest))
        else:
            c_out.append(str(dest))
    for name, dest, mf_key, sha in tp["unchanged"]:
        if new_mf.get(key_for(name)) != sha and (not tdir_ok() or not _verify_live_target(dest, None, sha)):
            c_out.append(str(dest))
            continue
        new_mf.pop(mf_key, None)
        new_mf[key_for(name)] = sha
        u_out.append(str(dest))
    for mf_key, disk_p, ident, rec_sha in tp["removes"]:
        orig = _snapshot_verified_bytes(disk_p, rec_sha) if (tdir_ok() and ((not is_skill) or is_real_dir(disk_p.parent, _is_reparse_st))) else None
        if is_skill and orig is not None:
            sync_mod = sys.modules.get("rds.kernel.sync")
            rm_fn = getattr(sync_mod, "remove_skill_entry", remove_skill_entry) if sync_mod is not None else remove_skill_entry
            ok, drm, pid, dmode, fmode = rm_fn(tdir, dir_ident, disk_p, ident, rec_sha, mod)
        elif orig is not None and tdir_ok():
            fmode = stat.S_IMODE(os.lstat(disk_p).st_mode)
            ok, drm, pid, dmode = _checked_unlink(disk_p, ident, rec_sha), False, None, None
        else:
            ok, drm, pid, dmode, fmode = False, False, None, None, None
        if ok:
            new_mf.pop(mf_key, None)
            removed_old.append((disk_p, orig, drm, pid, dmode, fmode))
            r_out.append(str(disk_p))
        else:
            c_out.append(str(disk_p))
    for mf_key in tp["prune_manifest"]:
        new_mf.pop(mf_key, None)
    if new_mf != tp["manifest"]:
        mpath, mf_meta = tdir / MANIFEST_FILENAME, tp.get("manifest_meta")
        if not tdir_ok():
            commit_ok = False
        elif new_mf:
            mbody = json.dumps({"schema": MANIFEST_SCHEMA_VERSION, "files": dict(sorted(new_mf.items()))}, indent=2) + "\n"
            commit_ok = (
                len(mbody.encode("utf-8")) <= MANIFEST_MAX_BYTES
                and (
                    _exclusive_write_new(mpath, mbody)
                    if mf_meta is None
                    else _write_temp_atomic_replace(
                        tdir, mpath, mbody,
                        pre_replace=lambda: tdir_ok() and _verify_live_target(mpath, mf_meta[0], mf_meta[1]),
                    )
                )
            )
        elif mf_meta is not None:
            commit_ok = _checked_unlink(mpath, mf_meta[0], mf_meta[1])
        else:
            commit_ok = not mpath.exists() and not _is_reparse_or_link(mpath)
        if not commit_ok:
            c_out.append(str(mpath))
            w_out, r_out = rollback_locked_target(tdir, dir_ident, is_skill, created_new, updated_old, removed_old, w_out, r_out, c_out, mod)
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
                cur_st = _inspect_target_dir(base, str(tp0["parent_rel"]), str(tp0["sub"]))[0]
                if cur_st == "conflict":
                    conflicts.append(f"unsafe target directory (symlink/junction/non-dir): {tdir}")
                    continue
                if cur_st == "absent":
                    continue
                if cur_st == "ready_missing":
                    tdir.mkdir(parents=False, exist_ok=True)
            with _target_dir_lock(tdir):
                dir_ident = _file_identity(tdir)
                tp = _plan_single_target(base, str(tp0["parent_rel"]), str(tp0["sub"]), cmds, rendered, expected_sha, layout=str(tp0.get("layout") or "flat"))
                if tp is None or tp["dir_state"] == "conflict":
                    conflicts.extend(tp["conflicts"] if tp else [f"target vanished: {tdir}"])
                    continue
                w, u, r, c = _apply_locked_target(tdir, tp, dir_ident=dir_ident)
                written, unchanged, removed, conflicts = written + w, unchanged + u, removed + r, conflicts + c
        except OSError as exc:
            conflicts.append(f"{tdir}: {exc}")
    return {
        "source_state": "ok", "source_errors": [], "targets": target_dirs,
        "commands": sorted(cmds.keys()), "written": written,
        "unchanged": unchanged, "removed": removed, "conflicts": conflicts,
    }


def commands_status(repo_root: Path = _rc.REPO_ROOT, *, home: Path | None = None) -> tuple[list[str], int]:
    """Return `(status_lines, problem_count)` directly from the shared read-only sync plan."""
    plan = plan_command_sync(repo_root, home=home)
    if plan["source_state"] != "ok":
        return [f"BAD cmds  source {plan['source_state']}: {e}" for e in plan["source_errors"]], len(plan["source_errors"])
    cmds, lines, bad = plan["commands"], [], 0
    for tp in plan["targets"]:
        tdir, mf, is_sk = tp["dir"], tp["manifest"], str(tp.get("layout") or "flat") == "skill_dir"
        exp_key = (lambda n: f"{n}/SKILL.md") if is_sk else (lambda n: f"{n}.md")
        key_stem = (lambda k: k.split("/", 1)[0]) if is_sk else (lambda k: Path(k).stem)
        mf_drifted = [n for n, _, k, sha in tp["unchanged"] if k != exp_key(n) or mf.get(k) != sha]
        missing, drifted = [n for n, *_ in tp["writes"]], sorted([n for n, *_ in tp["updates"]] + mf_drifted)
        stale = [key_stem(k) for k, *_ in tp["removes"]] + [key_stem(k) for k in tp["prune_manifest"]]
        probs = len(missing) + len(drifted) + len(stale) + len(tp["conflicts"])
        bad += probs
        if probs == 0:
            lines.append(f"OK  cmds  {len(cmds):2d} synced   {tdir}")
        else:
            parts = [
                p for p in (
                    f"missing={','.join(missing)}" if missing else "",
                    f"drifted={','.join(drifted)}" if drifted else "",
                    f"stale={','.join(stale)}" if stale else "",
                    f"conflict={len(tp['conflicts'])}" if tp["conflicts"] else "",
                )
                if p
            ]
            lines.append(f"BAD cmds  {', '.join(parts)} (run `python scripts/sync_skills.py sync-commands`)  {tdir}")
    return lines, bad
