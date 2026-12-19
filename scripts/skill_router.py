"""Lean PreInvocation hook (`agy` / `claude` / `codex`): declarative subroute matcher + context brief + watermark."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
SKILLS_DIR = REPO_ROOT / "skills"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import rds_hook_signals  # noqa: E402

_PROJECT_MARKERS = (".agents/brief.json", "GOAL.md", "program.json", "NOTEBOOK.md", "STATUS.md", ".git")
_WATCH_REL_FILES = (
    "BELIEFS.md",
    "NOTEBOOK.md",
    "STATUS.md",
    "GOAL.md",
    "program.json",
    ".agents/brief.json",
    ".rds/timeline_digest_last.json",
    ".rds/cold_read_latest.json",
    ".rds/frontier_align_latest.json",
)
_CONFIRM_RE = rds_hook_signals.CONFIRM_RE
_COMPACT_RE = rds_hook_signals.COMPACT_RE


def _find_project_root_fast(start: Path | None) -> Path:
    cur = (start or Path.cwd()).expanduser().resolve()
    if cur.is_file():
        cur = cur.parent
    probe = cur
    for _ in range(7):
        if any((probe / m).exists() for m in _PROJECT_MARKERS):
            return probe
        if probe.parent == probe:
            break
        probe = probe.parent
    return cur


def _resolve_profile_paths_fast(profile_path: Path | None = None) -> tuple[Path | None, Path | None]:
    """Stdlib-only mirror of rds_profile path resolution for fast-path loading & watch invalidation."""
    in_pytest = ("PYTEST_CURRENT_TEST" in os.environ) or ("pytest" in sys.modules)
    p: Path | None = None
    if profile_path is not None:
        cand = Path(profile_path).expanduser()
        p = cand if cand.is_file() else None
    else:
        raw = os.environ.get("RDS_PROFILE", "").strip()
        if not raw and not in_pytest:
            ptr = Path.home() / ".config" / "rds" / "profile_path"
            if ptr.is_file():
                try:
                    raw = ptr.read_text(encoding="utf-8-sig").strip()
                except OSError:
                    raw = ""
        if raw:
            cand = Path(raw).expanduser()
            p = cand if cand.is_file() else None
    ov_raw = os.environ.get("RDS_LOCAL_OVERRIDES", "").strip()
    if ov_raw:
        ov_path: Path | None = Path(ov_raw).expanduser()
    elif not in_pytest:
        ov_path = Path.home() / ".config" / "rds" / "local_overrides.json"
    else:
        ov_path = None
    return p, ov_path


def _watch_files_sig(root: Path, profile_path: Path | None = None) -> str:
    stamps: list[str] = []
    for rel in _WATCH_REL_FILES:
        p = root / rel
        try:
            st = p.stat()
            stamps.append(f"{rel}:{st.st_mtime_ns}:{st.st_size}")
        except OSError:
            pass
    cards_dir = root / "cards"
    try:
        if cards_dir.is_dir():
            cst = cards_dir.stat()
            stamps.append(f"cards:{cst.st_mtime_ns}")
            c_items: list[tuple[str, int, int]] = []
            with os.scandir(cards_dir) as it:
                for ent in it:
                    if ent.is_file(follow_symlinks=False):
                        est = ent.stat(follow_symlinks=False)
                        c_items.append((ent.name, est.st_mtime_ns, est.st_size))
            c_items.sort(key=lambda x: x[0].lower())
            for nm, mt, sz in c_items:
                stamps.append(f"card:{nm}:{mt}:{sz}")
    except OSError:
        pass
    prof_p, ov_p = _resolve_profile_paths_fast(profile_path)
    for label, fp in (("prof", prof_p), ("ov", ov_p)):
        if fp is not None:
            try:
                st = fp.stat()
                stamps.append(f"{label}:{st.st_mtime_ns}:{st.st_size}")
            except OSError:
                pass
    return "|".join(stamps)


def _transcript_sig(transcript_path: Path | None) -> str:
    if transcript_path is None:
        return ""
    try:
        st = transcript_path.stat()
        return f"{st.st_mtime_ns}:{st.st_size}"
    except OSError:
        return ""


def _read_json_dict(path: Path | None) -> dict:
    if path is None or not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _load_profile_fast(profile_path: Path | None = None) -> dict:
    """Stdlib-only mirror of rds_profile.load_profile() for the zero-import fast-path."""
    p, ov_path = _resolve_profile_paths_fast(profile_path)
    return {**_read_json_dict(p), **_read_json_dict(ov_path)}


def _has_fresh_unseen_frontier(root: Path, prof: dict, prev_cache: dict, prompt_norm: str, *, is_confirm: bool = False) -> bool:
    fa_cfg = prof.get("frontier_alignment") if isinstance(prof.get("frontier_alignment"), dict) else {}
    if not bool(fa_cfg.get("enabled", False)):
        return False
    if is_confirm and not rds_hook_signals.FRONTIER_CONTINUATION_RE.search(prompt_norm):
        return False
    latest = _read_json_dict(root / ".rds" / "frontier_align_latest.json")
    aid = str(latest.get("align_id") or "")
    gen_ts = str(latest.get("generated_at") or "")
    if not aid or not gen_ts or prev_cache.get("seen_align_id") == aid:
        return False
    try:
        import datetime as _dt

        dt = _dt.datetime.fromisoformat(gen_ts.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone().replace(tzinfo=None)
        ttl_sec = max(1.0, float(fa_cfg.get("ttl_hours", 12.0))) * 3600.0
        return max(0.0, (_dt.datetime.now() - dt).total_seconds()) <= ttl_sec
    except (ValueError, TypeError):
        return False


def _has_fresh_unseen_cold_read(root: Path, prof: dict, prev_cache: dict) -> bool:
    raw_cfg = prof.get("cold_read_challenge") if isinstance(prof.get("cold_read_challenge"), dict) else {}
    if not bool(raw_cfg.get("enabled", True)):
        return False
    latest = _read_json_dict(root / ".rds" / "cold_read_latest.json")
    if not latest:
        return False
    gen_ts = str(latest.get("generated_at") or "")
    ch = latest.get("challenge") if isinstance(latest.get("challenge"), dict) else {}
    verdict = str(ch.get("verdict") or "proceed")
    if not gen_ts or prev_cache.get("cold_read_injected_ts") == gen_ts or verdict not in ("challenge", "stop_and_diagnose"):
        return False
    try:
        import datetime as _dt

        dt = _dt.datetime.fromisoformat(gen_ts.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone().replace(tzinfo=None)
        ttl_sec = max(1.0, float(raw_cfg.get("ttl_hours", 12.0))) * 3600.0
        return max(0.0, (_dt.datetime.now() - dt).total_seconds()) <= ttl_sec
    except (ValueError, TypeError):
        return False


def _transcript_has_cold_read_hint(transcript_path: Path | None, prof: dict) -> bool:
    raw_cfg = prof.get("cold_read_challenge") if isinstance(prof.get("cold_read_challenge"), dict) else {}
    if not bool(raw_cfg.get("enabled", True)):
        return False
    return rds_hook_signals.transcript_has_cold_read_hint(transcript_path)


def _apply_watermark(
    prof: dict,
    prompt_norm: str,
    *,
    session_id: str,
    same_prompt: bool,
    prev_cache: dict,
    new_cache: dict,
    transcript_path: Path | None,
) -> str:
    raw_limit = prof.get("compact_warn_tokens")
    limit = 384_000 if (raw_limit is None or raw_limit == "") else int(raw_limit)
    est = estimate_transcript_tokens(transcript_path)
    if limit <= 0 or est < limit:
        new_cache.pop("compact_warn_tokens", None)
        return ""
    if _COMPACT_RE.match(prompt_norm):
        return ""
    suppressed = bool(session_id and (same_prompt or (not prompt_norm and bool(prev_cache))))
    last_warn = int(prev_cache.get("compact_warn_tokens") or 0)
    step = max(48_000, limit // 8)
    if not suppressed and (not session_id or last_warn == 0 or est >= last_warn + step):
        banner = str(prof.get("compact_user_banner") or "> Context watermark: ~{active_k}k / {limit_k}k tokens. Consider `/compact`.")
        if session_id:
            new_cache["compact_warn_tokens"] = est
        return banner.format(active_k=est // 1000, limit_k=limit // 1000)
    return ""


def load_skill_triggers(skills_dir: Path = SKILLS_DIR) -> list[dict]:
    out: list[dict] = []
    if not skills_dir.is_dir():
        return out
    for sdir in sorted(p for p in skills_dir.iterdir() if p.is_dir()):
        tf = sdir / "triggers.json"
        if not tf.is_file():
            continue
        try:
            cfg = json.loads(tf.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if isinstance(cfg, dict):
            out.append({"skill": sdir.name, "dir": sdir, "cfg": cfg})
    return out


def _state_predicate_matches(state_name: str, cwd: Path | None) -> bool:
    """Evaluate bounded declarative `state_trigger` predicates (neutral True when cwd is unavailable)."""
    st = (state_name or "").strip().lower()
    if not st or cwd is None:
        return True
    if st == "populated_manuscript":
        try:
            import rds_workspace

            ws = rds_workspace.discover_workspace(cwd, include_git=False)
            pdir = Path(ws["paper_dir"]) if ws.get("paper_dir") else Path(cwd)
            if pdir.is_dir():
                return any(p.is_file() and p.stat().st_size >= 200 for p in pdir.rglob("*.tex") if ".gate_cache" not in p.parts)
        except OSError:
            return False
        return False
    return False


_CJK_LEFT_RE = re.compile(r"([\u4e00-\u9fff])([A-Za-z0-9_])")
_CJK_RIGHT_RE = re.compile(r"([A-Za-z0-9_])([\u4e00-\u9fff])")


def match_trigger_patterns(patterns: list[str] | None, text: str) -> list[str]:
    """Single source of truth for trigger regex matching (shared by runtime router & CI check_routes)."""
    matched: list[str] = []
    spaced: str | None = None
    for pat in patterns or []:
        if not isinstance(pat, str) or not pat:
            continue
        target = text
        if r"\b" in pat:
            if spaced is None:
                spaced = _CJK_RIGHT_RE.sub(r"\1 \2", _CJK_LEFT_RE.sub(r"\1 \2", text))
            target = spaced
        if re.search(pat, target, re.I):
            matched.append(pat)
    return matched


def match_skills(
    prompt: str,
    *,
    skills_dir: Path = SKILLS_DIR,
    max_skills: int = 2,
    cwd: Path | None = None,
    cooldown_state: dict[str, int] | None = None,
    turn_idx: int = 0,
) -> list[dict]:
    """Declaratively match up to `max_skills` skills & subroutes from `skills/*/triggers.json` (zero hardcoded regexes)."""
    text = prompt or ""
    if not text.strip():
        return []
    hits: list[tuple[int, dict]] = []
    for item in load_skill_triggers(skills_dir):
        cfg = item["cfg"]
        if match_trigger_patterns(cfg.get("exclude"), text):
            continue
        matched_kws = match_trigger_patterns(cfg.get("keywords"), text) + match_trigger_patterns(cfg.get("paths"), text)
        sub_hits: list[dict] = []
        for sr in (cfg.get("subroutes") or []):
            if not isinstance(sr, dict):
                continue
            if sr.get("require_skill") and not matched_kws:
                continue
            if sr.get("state_trigger") and not _state_predicate_matches(str(sr.get("state_trigger")), cwd):
                continue
            if cooldown_state is not None:
                sr_key = f"{item['skill']}:{sr.get('id') or sr.get('label') or ''}"
                cd = int(sr.get("cooldown_turns") or 0)
                last_t = cooldown_state.get(sr_key)
                if cd > 0 and isinstance(last_t, int) and (turn_idx - last_t) < cd:
                    continue
            if match_trigger_patterns(sr.get("keywords"), text):
                sub_hits.append(sr)
        if matched_kws or sub_hits:
            score = len(matched_kws) * 2 + len(sub_hits) * 3
            hits.append((score, {
                "skill": item["skill"],
                "dir": item["dir"],
                "must_read": cfg.get("must_read") or [],
                "then": str(cfg.get("then") or ""),
                "subroutes": sub_hits,
                "matched": matched_kws,
            }))
    hits.sort(key=lambda x: (-x[0], x[1]["skill"]))
    return [h[1] for h in hits[:max_skills]]


_USAGE_OR_BOUNDARY_HINTS = (
    b"input_tokens",
    b"cache_read_tokens",
    b"prompt_tokens",
    b"promptTokenCount",
    b"last_token_usage",
    b"CHECKPOINT",
    b"compact_boundary",
    b"COMPACT_BOUNDARY",
    b"microcompact_boundary",
    b"isCompactSummary",
    b'"summary"',
    b'"SUMMARY"',
)


def _pos_int(val: object) -> int:
    return val if isinstance(val, int) and not isinstance(val, bool) and val > 0 else 0


def _is_compaction_boundary(obj: dict) -> bool:
    typ = str(obj.get("type") or "").strip().upper()
    sub = str(obj.get("subtype") or "").strip().lower()
    return (
        typ in ("CHECKPOINT", "COMPACT_BOUNDARY", "SUMMARY")
        or sub in ("compact_boundary", "microcompact_boundary")
        or obj.get("isCompactSummary") is True
    )


def _extract_usage_tokens(obj: dict) -> int:
    """Extract active-context input tokens from Antigravity, Claude Code, Codex, or Gemini JSONL entries."""
    typ = str(obj.get("type") or "").strip().upper()
    if typ == "ERROR_MESSAGE" or str(obj.get("status") or "").strip().upper() == "ERROR":
        return 0
    top_in = _pos_int(obj.get("input_tokens"))
    top_cr = _pos_int(obj.get("cache_read_tokens"))
    top_cc = _pos_int(obj.get("cache_creation_tokens"))
    if top_in or top_cr or top_cc:
        return top_in + top_cr + top_cc
    msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
    usage = obj.get("usage") if isinstance(obj.get("usage"), dict) else (msg.get("usage") if isinstance(msg.get("usage"), dict) else None)
    if isinstance(usage, dict):
        if "cache_read_input_tokens" in usage or "cache_creation_input_tokens" in usage:
            tot = _pos_int(usage.get("input_tokens")) + _pos_int(usage.get("cache_read_input_tokens")) + _pos_int(usage.get("cache_creation_input_tokens"))
            if tot:
                return tot
        if "prompt_tokens" in usage:
            tot = _pos_int(usage.get("prompt_tokens"))
            if tot:
                return tot
        tot = _pos_int(usage.get("input_tokens")) + _pos_int(usage.get("cache_read_tokens")) + _pos_int(usage.get("cache_creation_tokens"))
        if tot:
            return tot
    payload = obj.get("payload") if isinstance(obj.get("payload"), dict) else {}
    info = payload.get("info") if isinstance(payload.get("info"), dict) else {}
    last_u = info.get("last_token_usage") if isinstance(info.get("last_token_usage"), dict) else {}
    if last_u:
        tot = _pos_int(last_u.get("input_tokens")) + _pos_int(last_u.get("cache_read_input_tokens")) + _pos_int(last_u.get("cache_creation_input_tokens"))
        if tot:
            return tot
    um = obj.get("usageMetadata") if isinstance(obj.get("usageMetadata"), dict) else {}
    if um:
        tot = _pos_int(um.get("promptTokenCount"))
        if tot:
            return tot
    return 0


def estimate_transcript_tokens(transcript_path: Path | None) -> int:
    """O(1) active-context token estimate from JSONL usage/compaction tail (never sums pre-compact history)."""
    if not transcript_path or not transcript_path.is_file():
        return 0
    try:
        size = transcript_path.stat().st_size
        if size <= 0:
            return 0
        with transcript_path.open("rb") as fh:
            head = fh.read(16)
            if head.startswith(b"\xef\xbb\xbf"):
                head = head[3:]
            if not head.lstrip().startswith(b"{"):
                return int(size // 4)
            for tail_cap in (512 * 1024, 4 * 1024 * 1024):
                pos = max(0, size - tail_cap)
                fh.seek(pos)
                lines = fh.read().splitlines()
                if pos > 0 and lines:
                    lines = lines[1:]
                post_boundary_bytes = 0
                for raw in reversed(lines):
                    if any(h in raw for h in _USAGE_OR_BOUNDARY_HINTS):
                        try:
                            obj = json.loads(raw.decode("utf-8-sig", errors="replace"))
                        except ValueError:
                            obj = None
                        if isinstance(obj, dict):
                            if _is_compaction_boundary(obj):
                                return max(int(post_boundary_bytes // 4), _pos_int(obj.get("output_tokens")))
                            toks = _extract_usage_tokens(obj)
                            if toks > 0:
                                return toks
                    post_boundary_bytes += len(raw) + 1
                if pos == 0:
                    return int(size // 4)
            return int(min(size, 4 * 1024 * 1024) // 4)
    except OSError:
        return 0


def _router_cache_file(cwd: Path, session_id: str) -> Path:
    cache_dir = Path(tempfile.gettempdir()) / "rds_router_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(f"{cwd.resolve()}:{session_id}".encode("utf-8")).hexdigest()[:16]
    return cache_dir / f"{key}.json"


def _load_router_cache(cwd: Path, session_id: str) -> tuple[Path | None, dict]:
    if not session_id:
        return None, {}
    try:
        cfile = _router_cache_file(cwd, session_id)
        if cfile.is_file():
            data = json.loads(cfile.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return cfile, data
        return cfile, {}
    except (OSError, ValueError):
        return None, {}


def _save_router_cache(cfile: Path | None, state: dict) -> None:
    if cfile is None:
        return
    try:
        cfile.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def _load_workflow_updates(
    *,
    repo_root: Path = REPO_ROOT,
    extra_files: list[Path] | None = None,
    include_repo: bool = True,
) -> list[dict]:
    """Read workflow_updates.jsonl entries (id, date, summary) in chronological order."""
    files: list[Path] = []
    if include_repo:
        repo_u = repo_root / "workflow_updates.jsonl"
        if repo_u.is_file():
            files.append(repo_u)
    for f in (extra_files or []):
        if f.is_file() and f not in files:
            files.append(f)
    entries: list[dict] = []
    seen_ids: set[str] = set()
    for f in files:
        try:
            lines = f.read_text(encoding="utf-8-sig", errors="replace").splitlines()
        except OSError:
            continue
        for ln in lines:
            ln = ln.strip()
            if not ln:
                continue
            try:
                obj = json.loads(ln)
            except ValueError:
                continue
            uid = str(obj.get("id") or "").strip() if isinstance(obj, dict) else ""
            summary = str(obj.get("summary") or "").strip() if isinstance(obj, dict) else ""
            if uid and summary and uid not in seen_ids:
                seen_ids.add(uid)
                entries.append({"id": uid, "date": str(obj.get("date") or "").strip(), "summary": summary})
    entries.sort(key=lambda u: (u["date"], u["id"]))
    return entries


def _build_hook_parts(
    prompt: str,
    *,
    cwd: Path,
    profile_path: Path | None = None,
    session_id: str = "",
    transcript_path: Path | None = None,
    updates_files: list[Path] | None = None,
    commands_dir: Path | None = None,
    turn_id: str = "",
    invocation_num: int | None = None,
    _from_cli: bool = False,
) -> tuple[str, str]:
    cfile, prev_cache = _load_router_cache(cwd, session_id)
    prompt_norm = (prompt or "").strip()
    prompt_sig = hashlib.sha256(prompt_norm.encode("utf-8")).hexdigest()[:16] if prompt_norm else ""
    prompt_eq = bool(session_id and prompt_sig and prev_cache.get("prompt_sig") == prompt_sig)
    prev_tid = str(prev_cache.get("turn_id") or "")
    explicit_turn_changed = bool(turn_id and prev_tid and turn_id != prev_tid)
    has_inv = type(invocation_num) is int and invocation_num >= 0
    prev_inv = prev_cache.get("last_inv_num")
    inv_reset_new_turn = bool(
        has_inv and invocation_num == 0 and isinstance(prev_inv, int) and prev_inv > 0
        and not (turn_id and prev_tid and turn_id == prev_tid)
    )
    # Antigravity PreInvocation fires before every follow-up model call after tool results (`invocationNum >= 1`).
    # Debounce only within an established session on unchanged/empty prompt; rearm watermark if post-compact tokens fell below threshold.
    if has_inv and invocation_num > 0 and session_id and (prompt_eq or not prompt_norm) and not explicit_turn_changed:
        new_deb = dict(prev_cache)
        new_deb["last_inv_num"] = invocation_num
        if "compact_warn_tokens" in new_deb:
            prof_deb = _load_profile_fast(profile_path)
            raw_lim = prof_deb.get("compact_warn_tokens")
            lim = 384_000 if (raw_lim is None or raw_lim == "") else int(raw_lim)
            if lim <= 0 or estimate_transcript_tokens(transcript_path) < lim:
                new_deb.pop("compact_warn_tokens", None)
        if cfile is not None and new_deb != prev_cache:
            _save_router_cache(cfile, new_deb)
        return "", ""
    new_cache = dict(prev_cache)
    if has_inv:
        new_cache["last_inv_num"] = invocation_num

    cur_tsig = _transcript_sig(transcript_path)
    prev_tsig = str(prev_cache.get("transcript_sig") or "")
    transcript_changed = cur_tsig != prev_tsig
    same_prompt = bool(prompt_eq and not transcript_changed and not explicit_turn_changed and not inv_reset_new_turn)
    is_fast_confirm = bool(prompt_norm and (_CONFIRM_RE.fullmatch(prompt_norm) or _COMPACT_RE.match(prompt_norm)))
    matched_cmd: tuple[dict[str, object], str] | None = None
    if prompt_norm.startswith("/") and not is_fast_confirm:
        import rds_commands

        cdir = commands_dir if commands_dir is not None else None
        matched_cmd = rds_commands.match_leading_command(prompt_norm, commands_dir=cdir)
    # Dedicated command-injection watermark prevents empty prompts or intermediate turns from corrupting slash-command dedup.
    last_cmd = prev_cache.get("last_cmd_inj") if isinstance(prev_cache.get("last_cmd_inj"), dict) else {}
    cmd_prompt_eq = bool(session_id and prompt_sig and last_cmd.get("prompt_sig") == prompt_sig)
    if matched_cmd is None or inv_reset_new_turn or explicit_turn_changed:
        cmd_same_turn = False
    elif turn_id:
        cmd_same_turn = bool(cmd_prompt_eq and str(last_cmd.get("turn_id") or "") == turn_id)
    else:
        cmd_same_turn = bool(cmd_prompt_eq and bool(cur_tsig) and str(last_cmd.get("transcript_sig") or "") == cur_tsig)
    fast_root = _find_project_root_fast(cwd)
    pre_watch = _watch_files_sig(fast_root, profile_path)

    # Stdlib-only pre-import fast-path for stateless confirmations, warm-session confirmations, and unchanged same_prompt
    if updates_files is None and (is_fast_confirm or same_prompt or cmd_same_turn):
        has_watch_base = "watch_sig" in prev_cache
        watch_changed = has_watch_base and (prev_cache.get("watch_sig") != pre_watch)
        prof_fast = _load_profile_fast(profile_path)
        unseen_frontier = (
            False
            if matched_cmd is not None
            else _has_fresh_unseen_frontier(fast_root, prof_fast, prev_cache, prompt_norm, is_confirm=is_fast_confirm)
        )
        can_fast_confirm = is_fast_confirm and (not unseen_frontier) and ((not session_id) or (has_watch_base and not watch_changed))
        unchanged_same = False
        if has_watch_base and (not watch_changed) and (not unseen_frontier):
            if matched_cmd is not None:
                unchanged_same = cmd_same_turn
            elif same_prompt:
                if is_fast_confirm:
                    unchanged_same = True
                else:
                    cur_pop = _state_predicate_matches("populated_manuscript", cwd)
                    unchanged_same = ("populated_manuscript" in prev_cache) and (bool(prev_cache.get("populated_manuscript")) == cur_pop)
        if can_fast_confirm or unchanged_same:
            need_cr = (
                False
                if matched_cmd is not None
                else (
                    _has_fresh_unseen_cold_read(fast_root, prof_fast, prev_cache)
                    or (is_fast_confirm and not same_prompt and _transcript_has_cold_read_hint(transcript_path, prof_fast))
                )
            )
            cr_block = ""
            user_banners: list[str] = []
            if need_cr:
                import rds_cold_read

                cr_block, cr_user_md, cr_updates = rds_cold_read.hook_cold_read_challenge(
                    prompt, cwd=cwd, profile=prof_fast, session_cache=new_cache, same_prompt=same_prompt, transcript_path=transcript_path,
                )
                if cr_user_md:
                    user_banners.append(cr_user_md)
                if cr_updates:
                    new_cache.update(cr_updates)
            wm_same = cmd_same_turn if matched_cmd is not None else same_prompt
            wm = _apply_watermark(
                prof_fast, prompt_norm, session_id=session_id, same_prompt=wm_same,
                prev_cache=prev_cache, new_cache=new_cache, transcript_path=transcript_path,
            )
            if wm:
                user_banners.append(wm)
            if session_id:
                if not cmd_same_turn:
                    new_cache["turn_idx"] = int(prev_cache.get("turn_idx") or 0) + 1
                new_cache["prompt_sig"] = prompt_sig
                if matched_cmd is None and prompt_norm:
                    new_cache.pop("last_cmd_inj", None)
                if turn_id:
                    new_cache["turn_id"] = turn_id
                else:
                    new_cache.pop("turn_id", None)
                if cur_tsig:
                    new_cache["transcript_sig"] = cur_tsig
                else:
                    new_cache.pop("transcript_sig", None)
                if cfile is not None and new_cache != prev_cache:
                    _save_router_cache(cfile, new_cache)
            return cr_block, "\n".join(user_banners)

    import experience_brief
    import rds_profile

    if _from_cli and profile_path is not None:
        rds_profile.set_cli_profile(profile_path)
    prof = rds_profile.load_profile(profile_path) if profile_path else rds_profile.load_profile()
    parts: list[str] = []

    brief = experience_brief.build_brief(
        cwd, prompt=prompt, profile_path=profile_path, session_id=session_id,
        delta_only=bool(session_id), same_prompt=same_prompt,
    )
    if brief:
        parts.append(brief)

    default_prof = rds_profile.resolve_profile_path()
    using_live_profile = (profile_path is None) or (
        default_prof is not None and profile_path.expanduser().resolve() == default_prof.resolve()
    )
    on_dev_branch = using_live_profile and (updates_files is None) and rds_profile._is_on_dev_branch()

    # One-shot [Workflow Update] hot-reload into already-open sessions (silent on brand-new sessions)
    if session_id and not on_dev_branch:
        extra_u = updates_files if updates_files is not None else (rds_profile.workflow_updates_files() if using_live_profile else [])
        all_updates = _load_workflow_updates(
            extra_files=extra_u,
            include_repo=(updates_files is None),
        )
        all_ids = [u["id"] for u in all_updates]
        if all_ids:
            if not prev_cache:
                # Brand-new session: already reads fresh SKILL.md on disk; seed seen_updates silently.
                new_cache["seen_updates"] = all_ids
            else:
                prev_seen = prev_cache.get("seen_updates")
                if isinstance(prev_seen, list):
                    unseen = [u for u in all_updates if u["id"] not in set(prev_seen)]
                else:
                    # Existing open session upgrading from pre-v8.9.2 cache: emit only the latest single delta once.
                    unseen = all_updates[-1:]
                if unseen:
                    uhdr = str(prof.get("workflow_update_header") or "[Workflow Update]")
                    ulines = [uhdr] + [f"- {u['id']}: {u['summary']}" for u in unseen[-2:]]
                    parts.append("\n".join(ulines))
                new_cache["seen_updates"] = all_ids

    if not on_dev_branch and any(k in prof for k in ("rds_version", "local_resource_guard", "storage_guard", "vault")):
        upg = rds_profile.check_upgrade_reinit(prof)
        if upg.get("auto_upgradeable"):
            rds_profile.auto_upgrade_profile_if_safe(profile_path, allow_dev_branch=bool(profile_path))
        elif upg.get("requires_human"):
            upg_sig = f"{upg['profile_version']}->{upg['installed_version']}:{','.join(upg.get('missing_keys') or [])}"
            if (not session_id) or (prev_cache.get("upgrade_sig") != upg_sig):
                miss = f" (missing: {', '.join(upg['missing_keys'])})" if upg.get("missing_keys") else ""
                parts.append(
                    f"[RDS Upgrade] {upg['reason']}{miss}. Proactively guide the researcher through confirming new defaults "
                    f"and run `{upg['apply_cmd']}`."
                )
                new_cache["upgrade_sig"] = upg_sig

    prev_turn_idx = int(prev_cache.get("turn_idx") or 0)
    turn_idx = prev_turn_idx if cmd_same_turn else (prev_turn_idx + 1)
    new_cache["turn_idx"] = turn_idx
    sr_last: dict[str, int] = dict(prev_cache.get("subroute_last_turn") or {}) if isinstance(prev_cache.get("subroute_last_turn"), dict) else {}

    cur_pop_ms = _state_predicate_matches("populated_manuscript", cwd) if session_id else False
    pop_ms_changed = ("populated_manuscript" in prev_cache) and (bool(prev_cache.get("populated_manuscript")) != cur_pop_ms)
    if matched_cmd is not None:
        import rds_commands

        if not cmd_same_turn:
            parts.append(rds_commands.format_command_block(matched_cmd[0], matched_cmd[1]))
            if session_id:
                new_cache["last_cmd_inj"] = {
                    "prompt_sig": prompt_sig,
                    "turn_id": turn_id,
                    "transcript_sig": cur_tsig,
                }
        matches = []
    else:
        matches = [] if (same_prompt and not pop_ms_changed) else match_skills(
            prompt, cwd=cwd, cooldown_state=(sr_last if session_id else None), turn_idx=turn_idx,
        )
        if session_id and prompt_norm:
            new_cache.pop("last_cmd_inj", None)
    new_cache["prompt_sig"] = prompt_sig
    if matches:
        hdr = str(prof.get("skill_header") or "[Matched Skills]")
        lines = [hdr]
        for m in matches:
            active_srs: list[dict] = []
            for sr in m["subroutes"]:
                sr_key = f"{m['skill']}:{sr.get('id') or sr.get('label') or ''}"
                cd = int(sr.get("cooldown_turns") or 0)
                last_t = sr_last.get(sr_key)
                if session_id and cd > 0 and isinstance(last_t, int) and (turn_idx - last_t) < cd:
                    continue
                active_srs.append(sr)
                if session_id and cd > 0:
                    sr_last[sr_key] = turn_idx
            refs = [f"skills/{m['skill']}/{r}" for r in m["must_read"]]
            for sr in active_srs:
                if sr.get("ref"):
                    refs.append(f"skills/{m['skill']}/{sr['ref']}")
            lines.append(f"- {m['skill']}: " + ", ".join(dict.fromkeys(refs)))
            if m.get("then"):
                lines.append(f"  -> {m['then']}")
            for sr in active_srs:
                if sr.get("then"):
                    lines.append(f"  -> {sr['then']}")
        parts.append("\n".join(lines))
    if sr_last:
        new_cache["subroute_last_turn"] = sr_last

    fa_cfg = prof.get("frontier_alignment") if isinstance(prof.get("frontier_alignment"), dict) else {}
    if matched_cmd is None and bool(fa_cfg.get("enabled", False)):
        import rds_frontier_align

        align_block, align_updates = rds_frontier_align.hook_frontier_brain(
            prompt, cwd=cwd, profile=prof, session_cache=new_cache, same_prompt=same_prompt,
        )
        if align_block:
            parts.append(align_block)
        if align_updates:
            new_cache.update(align_updates)

    cr_cfg = prof.get("cold_read_challenge") if isinstance(prof.get("cold_read_challenge"), dict) else {}
    cr_user_md = ""
    if matched_cmd is None and bool(cr_cfg.get("enabled", True)):
        import rds_cold_read

        cr_block, cr_user_md, cr_updates = rds_cold_read.hook_cold_read_challenge(
            prompt, cwd=cwd, profile=prof, session_cache=new_cache, same_prompt=same_prompt, transcript_path=transcript_path,
        )
        if cr_block:
            parts.append(cr_block)
        if cr_updates:
            new_cache.update(cr_updates)

    user_banners: list[str] = []
    if cr_user_md:
        user_banners.append(cr_user_md)
    wm_same = cmd_same_turn if matched_cmd is not None else same_prompt
    wm = _apply_watermark(
        prof, prompt_norm, session_id=session_id, same_prompt=wm_same,
        prev_cache=prev_cache, new_cache=new_cache, transcript_path=transcript_path,
    )
    if wm:
        user_banners.append(wm)

    if session_id:
        new_cache["watch_sig"] = pre_watch
        new_cache["populated_manuscript"] = cur_pop_ms
        if turn_id:
            new_cache["turn_id"] = turn_id
        else:
            new_cache.pop("turn_id", None)
        if cur_tsig:
            new_cache["transcript_sig"] = cur_tsig
        else:
            new_cache.pop("transcript_sig", None)

    if cfile is not None and new_cache != prev_cache:
        _save_router_cache(cfile, new_cache)

    user_md = "\n".join(user_banners)

    return "\n\n".join(p for p in parts if p.strip()), user_md


def build_hook_output(
    prompt: str,
    *,
    cwd: Path,
    profile_path: Path | None = None,
    session_id: str = "",
    transcript_path: Path | None = None,
    commands_dir: Path | None = None,
    turn_id: str = "",
    invocation_num: int | None = None,
) -> str:
    combined, user_md = _build_hook_parts(
        prompt,
        cwd=cwd,
        profile_path=profile_path,
        session_id=session_id,
        transcript_path=transcript_path,
        commands_dir=commands_dir,
        turn_id=turn_id,
        invocation_num=invocation_num,
    )
    return "\n\n".join(p for p in (combined, user_md) if p.strip())


def _decode_payload(raw: bytes) -> dict:
    """Decode hook stdin (UTF-8-SIG on POSIX/Claude, GBK fallback on Windows agy)."""
    if not raw or not raw.strip():
        return {}
    for enc in ("utf-8-sig", "gbk"):
        try:
            obj = json.loads(raw.decode(enc))
            return obj if isinstance(obj, dict) else {}
        except (UnicodeDecodeError, ValueError):
            continue
    try:
        obj = json.loads(raw.decode("utf-8", errors="replace"))
        return obj if isinstance(obj, dict) else {}
    except ValueError:
        return {}


def _read_hook_stdin() -> dict:
    if sys.stdin is None or sys.stdin.isatty():
        return {}
    try:
        buf = getattr(sys.stdin, "buffer", None)
        if buf is not None:
            return _decode_payload(buf.read())
        return _decode_payload(sys.stdin.read().encode("utf-8", errors="replace"))
    except OSError:
        return {}


def _extract_invocation_num(payload: dict) -> int | None:
    for key in ("invocationNum", "invocation_num"):
        val = payload.get(key)
        if type(val) is int and val >= 0:
            return val
    return None


def _extract_hook_fields(payload: dict, *, cwd_override: Path | None = None, prompt_override: str = "") -> tuple[str, Path, str, Path | None]:
    prompt = prompt_override or str(payload.get("lastUserInput") or payload.get("prompt") or payload.get("user_message") or "")
    raw_cwd = payload.get("cwd")
    if not raw_cwd and isinstance(payload.get("workspacePaths"), list) and payload["workspacePaths"]:
        raw_cwd = payload["workspacePaths"][0]
    cwd = cwd_override or Path(str(raw_cwd or os.getcwd()))
    session_id = str(payload.get("conversationId") or payload.get("sessionId") or payload.get("session_id") or payload.get("conversation_id") or "")
    tpath_raw = payload.get("transcriptPath") or payload.get("transcript_path")
    tpath = Path(str(tpath_raw)) if isinstance(tpath_raw, str) and tpath_raw.strip() else None
    return prompt, cwd, session_id, tpath


def format_client_response(client: str, combined: str, user_md: str = "") -> dict | str:
    if client == "agy":
        if not combined and not user_md:
            return {}
        step: dict[str, object] = {"systemMessage": combined}
        if user_md:
            step["metadata"] = {"user_markdown": user_md}
        return {"injectSteps": [{"systemMessage": step}]}
    if client == "claude":
        text = "\n\n".join(p for p in (combined, user_md) if p.strip())
        if not text:
            return {}
        return {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": text}}
    return "\n\n".join(p for p in (combined, user_md) if p.strip())


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Lean PreInvocation hook for agy/claude/codex.")
    ap.add_argument("client", nargs="?", default="agy", choices=("agy", "claude", "codex", "cli", "test"))
    ap.add_argument("words", nargs="*", help="Optional prompt words for `test` mode.")
    ap.add_argument("--profile", type=Path, default=None)
    ap.add_argument("--cwd", type=Path, default=None)
    ap.add_argument("--prompt", default="")
    args = ap.parse_args(argv)

    if args.client == "test":
        prompt = args.prompt or " ".join(args.words)
        if prompt.lstrip().startswith("/"):
            import rds_commands

            hit = rds_commands.match_leading_command(prompt)
            if hit is not None:
                print(f"- slash-command: /{hit[0]['name']}")
                return 0
        matches = match_skills(prompt, cwd=args.cwd)
        print("\n".join(f"- {m['skill']}: {', '.join(m['matched'])}" for m in matches) or "(no skill matched)")
        return 0

    try:
        payload = _read_hook_stdin()
        prompt, cwd, session_id, tpath = _extract_hook_fields(payload, cwd_override=args.cwd, prompt_override=args.prompt)
        turn_id = str(payload.get("turnId") or payload.get("turn_id") or "")
        invocation_num = _extract_invocation_num(payload) if args.client == "agy" else None
        combined, user_md = _build_hook_parts(
            prompt, cwd=cwd, profile_path=args.profile, session_id=session_id, transcript_path=tpath,
            turn_id=turn_id, invocation_num=invocation_num, _from_cli=True,
        )
        res = format_client_response(args.client, combined, user_md)
    except Exception:
        if args.client in ("agy", "claude"):
            return 0  # fail-open: a router error must never block the agent
        raise

    if not res:
        return 0
    if isinstance(res, dict):
        sys.stdout.buffer.write(json.dumps(res, ensure_ascii=False).encode("utf-8"))
    else:
        print(res)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
