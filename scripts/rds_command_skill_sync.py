"""Skill-directory command mirror helpers (`~/.gemini/config/skills/<name>/SKILL.md`) for Antigravity `/` menu."""

from __future__ import annotations

import contextlib
import os
import stat
import sys
from pathlib import Path

sys.dont_write_bytecode = True


def is_real_dir(p: Path, is_reparse_st) -> bool:
    try:
        st = os.lstat(p)
    except OSError:
        return False
    return (not is_reparse_st(st)) and stat.S_ISDIR(st.st_mode)


def _dir_ok(tdir: Path, tdir_ident: tuple[int, int] | None, mod) -> bool:
    if tdir_ident is None:
        return True
    return (not mod._is_reparse_or_link(tdir)) and mod._file_identity(tdir) == tdir_ident


def inspect_skill_subdir(
    tdir: Path, stem: str, by_name: dict[str, Path], by_id: dict[tuple[int, int], list[Path]], mod,
    low_by_name: dict[str, list[Path]] | None = None,
) -> tuple[str, Path, Path | None, tuple[int, int] | None, int]:
    """Inspect `<tdir>/<stem>/SKILL.md` without following symlinks/junctions (case-safe on Windows and POSIX)."""
    sdir, _, _ = mod._resolve_target_entry(tdir, stem, by_name, by_id)
    if sdir is None and low_by_name:
        case_hits = low_by_name.get(stem.lower(), [])
        if len(case_hits) > 1:
            return "case_collision", case_hits[0], None, None, 0
        if len(case_hits) == 1:
            sdir = case_hits[0]
    if sdir is None:
        return "missing", tdir / stem, None, None, 0
    if not is_real_dir(sdir, mod._is_reparse_st):
        return "unsafe_dir", sdir, None, None, 0
    try:
        s_by_name, s_by_id, _ = mod._scan_target_index(sdir)
    except OSError:
        return "unsafe_dir", sdir, None, None, 0
    skill_p, f_ident, f_nlink = mod._resolve_target_entry(sdir, "SKILL.md", s_by_name, s_by_id)
    if skill_p is None:
        return "dir_no_skill", sdir, None, None, 0
    return "ok", sdir, skill_p, f_ident, f_nlink


def _find_shadowed_agent_skill(base: Path | None, name: str) -> Path | None:
    """Return existing `<home>/.agents/skills/<name>` (case-insensitive) that would be shadowed."""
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
    plan: dict[str, object], mod, *, base: Path | None = None,
) -> None:
    """Populate `plan` for a skill-directory target (`<tdir>/<name>/SKILL.md`) with zero silent takeover."""
    low_by_name: dict[str, list[Path]] = {}
    for k, p in sorted(by_name.items()):
        low_by_name.setdefault(k.lower(), []).append(p)
    stems = sorted(set(cmds.keys()) | {k.split("/", 1)[0] for k in manifest})
    inspected: dict[str, tuple[str, Path, Path | None, tuple[int, int] | None, int]] = {}
    file_buckets: dict[tuple[int, int], list[Path]] = {}
    file_multi: set[tuple[int, int]] = set()
    for st in stems:
        info = inspect_skill_subdir(tdir, st, by_name, by_id, mod, low_by_name)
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
        # On case-sensitive POSIX, a renamed case-variant directory (`Bro/` vs `bro/`) is a conflict (never silently duplicated).
        if os.name != "nt" and sdir.name != name:
            plan["conflicts"].append(str(sdir))
            continue
        if dstate != "ok" or skill_p is None:
            plan["conflicts"].append(str(sdir))
            continue
        cur_sha = mod._read_disk_sha(skill_p, f_ident, f_nlink, file_multi)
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
        elif dstate == "ok" and skill_p is not None and (os.name == "nt" or sdir.name == old_stem) and mod._read_disk_sha(skill_p, f_ident, f_nlink, file_multi) == rec_sha:
            plan["removes"].append((mf_key, skill_p, f_ident, rec_sha))
        else:
            plan["conflicts"].append(str(skill_p or sdir))


def write_skill_entry(tdir: Path, tdir_ident: tuple[int, int] | None, dest: Path, content: str, mod) -> bool:
    if not _dir_ok(tdir, tdir_ident, mod):
        return False
    try:
        os.mkdir(dest.parent, 0o755)
    except OSError:
        return False
    if _dir_ok(tdir, tdir_ident, mod) and is_real_dir(dest.parent, mod._is_reparse_st) and mod._exclusive_write_new(dest, content):
        return True
    with contextlib.suppress(OSError):
        dest.parent.rmdir()
    return False


def replace_skill_entry(
    tdir: Path, tdir_ident: tuple[int, int] | None, dest: Path, ident: tuple[int, int] | None,
    rec_sha: str, content: str | bytes, mod, *, mode: int | None = None,
) -> bool:
    if not _dir_ok(tdir, tdir_ident, mod) or not is_real_dir(dest.parent, mod._is_reparse_st):
        return False
    ok = mod._write_temp_atomic_replace(
        dest.parent,
        dest,
        content,
        pre_replace=lambda: _dir_ok(tdir, tdir_ident, mod) and is_real_dir(dest.parent, mod._is_reparse_st) and mod._verify_live_target(dest, ident, rec_sha),
    )
    if ok and mode is not None and os.name != "nt":
        with contextlib.suppress(OSError):
            os.chmod(dest, stat.S_IMODE(mode))
    return ok


def remove_skill_entry(
    tdir: Path, tdir_ident: tuple[int, int] | None, dest: Path, ident: tuple[int, int] | None, rec_sha: str, mod,
) -> tuple[bool, bool, tuple[int, int] | None, int | None, int | None]:
    """Remove `SKILL.md` + empty dir safely; returns `(ok, dir_removed, parent_ident, dir_mode, file_mode)`."""
    if not _dir_ok(tdir, tdir_ident, mod) or not is_real_dir(dest.parent, mod._is_reparse_st):
        return False, False, None, None, None
    try:
        pst, fst = os.lstat(dest.parent), os.lstat(dest)
        p_ident = (int(pst.st_dev), int(pst.st_ino)) if pst.st_ino else None
        p_mode, f_mode = stat.S_IMODE(pst.st_mode), stat.S_IMODE(fst.st_mode)
    except OSError:
        return False, False, None, None, None
    if not mod._checked_unlink(dest, ident, rec_sha):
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
    dir_removed: bool, parent_ident: tuple[int, int] | None, dir_mode: int | None, file_mode: int | None, mod,
) -> bool:
    """Restore removed `SKILL.md` without populating an unrelated replacement directory or aborting on OSError."""
    try:
        if not _dir_ok(tdir, tdir_ident, mod):
            return False
        if dir_removed:
            os.mkdir(dest.parent, dir_mode if dir_mode is not None else 0o755)
            if dir_mode is not None and os.name != "nt":
                with contextlib.suppress(OSError):
                    os.chmod(dest.parent, dir_mode)
        else:
            if not is_real_dir(dest.parent, mod._is_reparse_st):
                return False
            if parent_ident is not None and mod._file_identity(dest.parent) != parent_ident:
                return False
        if not is_real_dir(dest.parent, mod._is_reparse_st) or not mod._exclusive_write_new(dest, orig):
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
    w_out: list[str], r_out: list[str], c_out: list[str], mod,
) -> tuple[list[str], list[str]]:
    """Best-effort rollback of created/updated/removed entries when manifest commit fails."""
    rb_w, rb_r = set(), set()
    tdir_ok = lambda: _dir_ok(tdir, dir_ident, mod)
    for d, ident, sha in created_new:
        ok_rb = remove_skill_entry(tdir, dir_ident, d, ident, sha, mod)[0] if is_skill else (tdir_ok() and mod._checked_unlink(d, ident, sha))
        (rb_w.add(str(d)) if ok_rb else c_out.append(f"rollback_failed: {d}"))
    for d, pid, nsha, orig, omode in updated_old:
        ok_rb = replace_skill_entry(tdir, dir_ident, d, pid, nsha, orig, mod, mode=omode) if is_skill else (tdir_ok() and mod._atomic_replace_checked(tdir, d, pid, nsha, orig))
        if ok_rb and not is_skill and omode is not None and os.name != "nt":
            with contextlib.suppress(OSError):
                os.chmod(d, omode)
        (rb_w.add(str(d)) if ok_rb else c_out.append(f"rollback_failed: {d}"))
    for p, orig, drm, pid, dmode, fmode in removed_old:
        ok_rb = restore_removed_skill_entry(tdir, dir_ident, p, orig, drm, pid, dmode, fmode, mod) if is_skill else (tdir_ok() and mod._exclusive_write_new(p, orig))
        if ok_rb and not is_skill and fmode is not None and os.name != "nt":
            with contextlib.suppress(OSError):
                os.chmod(p, fmode)
        (rb_r.add(str(p)) if ok_rb else c_out.append(f"rollback_failed: {p}"))
    return [w for w in w_out if w not in rb_w], [r for r in r_out if r not in rb_r]

