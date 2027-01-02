"""Lean PreInvocation & SessionStart hook (`agy` / `claude` / `codex`): declarative subroute matcher + delta brief + watermark."""

from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import importlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

import rds.kernel.profile as _profile
import rds.kernel.state as _state
import rds.kernel.workspace as _ws

REPO_ROOT = Path(__file__).resolve().parents[2]
SKILLS_DIR = REPO_ROOT / "skills"

_PROJECT_MARKERS = (".agents/brief.json", "GOAL.md", "program.json", "NOTEBOOK.md", "STATUS.md", ".rds/state.json", ".git")
_WATCH_REL_FILES = (
    "BELIEFS.md", "NOTEBOOK.md", "STATUS.md", "GOAL.md", "program.json",
    ".agents/brief.json", ".rds/state.json",
    ".rds/context_graph/nodes.jsonl", ".rds/context_graph/edges.jsonl",
    ".rds/graph/nodes.jsonl", ".rds/graph/edges.jsonl",
    ".rds/timeline_digest_last.json", ".rds/frontier_align_latest.json",
)
_CONFIRM_RE = _ws.CONFIRM_RE
_COMPACT_RE = _ws.COMPACT_RE
_CJK_LEFT_RE = re.compile(r"([\u4e00-\u9fff])([A-Za-z0-9_])")
_CJK_RIGHT_RE = re.compile(r"([A-Za-z0-9_])([\u4e00-\u9fff])")
_USAGE_OR_BOUNDARY_HINTS = (
    b"input_tokens", b"cache_read_tokens", b"prompt_tokens", b"promptTokenCount", b"last_token_usage",
    b"CHECKPOINT", b"compact_boundary", b"COMPACT_BOUNDARY", b"microcompact_boundary",
    b"isCompactSummary", b'"summary"', b'"SUMMARY"',
)
WAKE_MAX_CHARS = 1_800


def _try_import(mod_name: str) -> Any | None:
    try:
        return importlib.import_module(mod_name)
    except Exception:
        return None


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
    ov_path = Path(ov_raw).expanduser() if ov_raw else (None if in_pytest else Path.home() / ".config" / "rds" / "local_overrides.json")
    return p, ov_path


def _stat_tag(label: str, path: Path | None) -> str:
    if path is None:
        return ""
    try:
        st = path.stat()
        return f"{label}:{st.st_mtime_ns}:{st.st_size}"
    except OSError:
        return ""


def _local_graph_dir(root: Path) -> Path | None:
    for sub in ("context_graph", "graph"):
        cand = root / ".rds" / sub
        try:
            if (cand / "nodes.jsonl").is_file():
                return cand
        except OSError:
            continue
    return None


def _nb_files_sig(root: Path) -> str:
    if (gdir := _local_graph_dir(root)) is not None:
        return "|".join(
            t for lbl, p in (("g_nodes", gdir / "nodes.jsonl"), ("g_edges", gdir / "edges.jsonl"), (".rds/state.json", root / ".rds" / "state.json"))
            if (t := _stat_tag(lbl, p))
        )
    return "|".join(t for rel in ("NOTEBOOK.md", "BELIEFS.md", ".rds/state.json") if (t := _stat_tag(rel, root / rel)))


def _project_files_sig(root: Path) -> str:
    skip_prose = {"BELIEFS.md", "NOTEBOOK.md", ".rds/timeline_digest_last.json"} if _local_graph_dir(root) is not None else set()
    stamps = [t for rel in _WATCH_REL_FILES if rel not in skip_prose and (t := _stat_tag(rel, root / rel))]
    cards_dir = root / "cards"
    try:
        if cards_dir.is_dir():
            stamps.append(f"cards:{cards_dir.stat().st_mtime_ns}")
            c_items = []
            with os.scandir(cards_dir) as it:
                for ent in it:
                    if ent.is_file(follow_symlinks=False):
                        est = ent.stat(follow_symlinks=False)
                        c_items.append((ent.name, est.st_mtime_ns, est.st_size))
            for nm, mt, sz in sorted(c_items, key=lambda x: x[0].lower()):
                stamps.append(f"card:{nm}:{mt}:{sz}")
    except OSError:
        pass
    return "|".join(stamps)


def _watch_files_sig(root: Path, profile_path: Path | None = None) -> str:
    base = _project_files_sig(root)
    stamps = [base] if base else []
    prof_p, ov_p = _resolve_profile_paths_fast(profile_path)
    for label, fp in (("prof", prof_p), ("ov", ov_p)):
        if (t := _stat_tag(label, fp)):
            stamps.append(t)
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
    p, ov_path = _resolve_profile_paths_fast(profile_path)
    return {**_read_json_dict(p), **_read_json_dict(ov_path)}


def _has_fresh_unseen_frontier(root: Path, prof: dict, prev_cache: dict, prompt_norm: str, *, is_confirm: bool = False) -> bool:
    fa_cfg = prof.get("frontier_alignment") if isinstance(prof.get("frontier_alignment"), dict) else {}
    if not bool(fa_cfg.get("enabled", False)):
        return False
    if is_confirm and not _ws.FRONTIER_CONTINUATION_RE.search(prompt_norm):
        return False
    latest = _read_json_dict(root / ".rds" / "frontier_align_latest.json")
    aid, gen_ts = str(latest.get("align_id") or ""), str(latest.get("generated_at") or "")
    if not aid or not gen_ts or prev_cache.get("seen_align_id") == aid:
        return False
    try:
        dt = _dt.datetime.fromisoformat(gen_ts.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone().replace(tzinfo=None)
        return max(0.0, (_dt.datetime.now() - dt).total_seconds()) <= max(1.0, float(fa_cfg.get("ttl_hours", 12.0))) * 3600.0
    except (ValueError, TypeError):
        return False


def _cooldown_turns(val: object) -> int:
    if val is None or isinstance(val, bool):
        return 0
    try:
        return max(0, int(val))
    except (TypeError, ValueError, OverflowError):
        return 0


def _watermark_limit(prof: dict) -> int:
    raw = prof.get("compact_warn_tokens")
    if raw is None or raw == "" or isinstance(raw, bool):
        return 384_000
    try:
        return int(raw)
    except (TypeError, ValueError, OverflowError):
        return 384_000


def _apply_watermark(
    prof: dict, prompt_norm: str, *, session_id: str, same_prompt: bool,
    prev_cache: dict, new_cache: dict, transcript_path: Path | None,
) -> str:
    limit = _watermark_limit(prof)
    est = estimate_transcript_tokens(transcript_path)
    if limit <= 0 or est < limit:
        new_cache.pop("compact_warn_tokens", None)
        return ""
    if _COMPACT_RE.match(prompt_norm):
        return ""
    suppressed = bool(session_id and (same_prompt or (not prompt_norm and bool(prev_cache))))
    last_warn = _cooldown_turns(prev_cache.get("compact_warn_tokens"))
    step = max(48_000, limit // 8)
    if not suppressed and (not session_id or last_warn == 0 or est >= last_warn + step):
        banner = str(prof.get("compact_user_banner") or "> Context watermark: ~{active_k}k / {limit_k}k tokens. Consider `/compact`.")
        if session_id:
            new_cache["compact_warn_tokens"] = est
        return banner.format(active_k=est // 1000, limit_k=limit // 1000)
    return ""


def load_skill_triggers(skills_dir: Path = SKILLS_DIR) -> list[dict]:
    if not skills_dir.is_dir():
        return []
    out: list[dict] = []
    for sdir in sorted(p for p in skills_dir.iterdir() if p.is_dir()):
        cfg = _read_json_dict(sdir / "triggers.json")
        if cfg:
            out.append({"skill": sdir.name, "dir": sdir, "cfg": cfg})
    return out


def _state_predicate_matches(state_name: str, cwd: Path | None) -> bool:
    st = (state_name or "").strip().lower()
    if not st or cwd is None:
        return True
    if st == "populated_manuscript":
        try:
            ws = _ws.discover_workspace(cwd, include_git=False)
            pdir = Path(ws["paper_dir"]) if ws.get("paper_dir") else Path(cwd)
            return pdir.is_dir() and any(p.is_file() and p.stat().st_size >= 200 for p in pdir.rglob("*.tex") if ".gate_cache" not in p.parts)
        except OSError:
            return False
    return False


def match_trigger_patterns(patterns: list[str] | None, text: str) -> list[str]:
    """Single source of truth for trigger regex matching (shared by runtime router & CI routes_check)."""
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
    prompt: str, *, skills_dir: Path = SKILLS_DIR, max_skills: int = 2,
    cwd: Path | None = None, cooldown_state: dict[str, int] | None = None, turn_idx: int = 0,
) -> list[dict]:
    """Declaratively match up to `max_skills` skills & subroutes from `skills/*/triggers.json`."""
    text = prompt or ""
    if not text.strip():
        return []
    turn_idx = _cooldown_turns(turn_idx)
    hits: list[tuple[int, dict]] = []
    for item in load_skill_triggers(skills_dir):
        cfg = item["cfg"]
        if match_trigger_patterns(cfg.get("exclude"), text):
            continue
        matched_kws = match_trigger_patterns(cfg.get("keywords"), text) + match_trigger_patterns(cfg.get("paths"), text)
        sub_hits: list[dict] = []
        for sr in (cfg.get("subroutes") or []):
            if not isinstance(sr, dict) or (sr.get("require_skill") and not matched_kws):
                continue
            if sr.get("exclude") and match_trigger_patterns(sr.get("exclude"), text):
                continue
            if sr.get("state_trigger") and not _state_predicate_matches(str(sr.get("state_trigger")), cwd):
                continue
            if cooldown_state is not None:
                sr_key = f"{item['skill']}:{sr.get('id') or sr.get('label') or ''}"
                cd, last_t = _cooldown_turns(sr.get("cooldown_turns")), cooldown_state.get(sr_key)
                if cd > 0 and isinstance(last_t, int) and not isinstance(last_t, bool) and (turn_idx - last_t) < cd:
                    continue
            if match_trigger_patterns(sr.get("keywords"), text):
                sub_hits.append(sr)
        if matched_kws or sub_hits:
            hits.append((len(matched_kws) * 2 + len(sub_hits) * 3, {
                "skill": item["skill"], "dir": item["dir"], "must_read": cfg.get("must_read") or [],
                "then": str(cfg.get("then") or ""), "subroutes": sub_hits, "matched": matched_kws,
            }))
    hits.sort(key=lambda x: (-x[0], x[1]["skill"]))
    return [h[1] for h in hits[:max_skills]]


def _pos_int(val: object) -> int:
    return val if isinstance(val, int) and not isinstance(val, bool) and val > 0 else 0


def _is_compaction_boundary(obj: dict) -> bool:
    typ = str(obj.get("type") or "").strip().upper()
    sub = str(obj.get("subtype") or "").strip().lower()
    return typ in ("CHECKPOINT", "COMPACT_BOUNDARY", "SUMMARY") or sub in ("compact_boundary", "microcompact_boundary") or obj.get("isCompactSummary") is True


def _extract_usage_tokens(obj: dict) -> int:
    if str(obj.get("type") or "").strip().upper() == "ERROR_MESSAGE" or str(obj.get("status") or "").strip().upper() == "ERROR":
        return 0
    if (tot := _pos_int(obj.get("input_tokens")) + _pos_int(obj.get("cache_read_tokens")) + _pos_int(obj.get("cache_creation_tokens"))):
        return tot
    msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
    usage = obj.get("usage") if isinstance(obj.get("usage"), dict) else (msg.get("usage") if isinstance(msg.get("usage"), dict) else None)
    if isinstance(usage, dict):
        if "cache_read_input_tokens" in usage or "cache_creation_input_tokens" in usage:
            if (tot := _pos_int(usage.get("input_tokens")) + _pos_int(usage.get("cache_read_input_tokens")) + _pos_int(usage.get("cache_creation_input_tokens"))):
                return tot
        if "prompt_tokens" in usage and (tot := _pos_int(usage.get("prompt_tokens"))):
            return tot
        if (tot := _pos_int(usage.get("input_tokens")) + _pos_int(usage.get("cache_read_tokens")) + _pos_int(usage.get("cache_creation_tokens"))):
            return tot
    payload = obj.get("payload") if isinstance(obj.get("payload"), dict) else {}
    info = payload.get("info") if isinstance(payload.get("info"), dict) else {}
    last_u = info.get("last_token_usage") if isinstance(info.get("last_token_usage"), dict) else {}
    if last_u and (tot := _pos_int(last_u.get("input_tokens")) + _pos_int(last_u.get("cache_read_input_tokens")) + _pos_int(last_u.get("cache_creation_input_tokens"))):
        return tot
    um = obj.get("usageMetadata") if isinstance(obj.get("usageMetadata"), dict) else {}
    return _pos_int(um.get("promptTokenCount")) if um else 0


def estimate_transcript_tokens(transcript_path: Path | None) -> int:
    """O(1) active-context token estimate from JSONL usage/compaction tail."""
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
                post_bytes = 0
                for raw in reversed(lines):
                    if any(h in raw for h in _USAGE_OR_BOUNDARY_HINTS):
                        try:
                            obj = json.loads(raw.decode("utf-8-sig", errors="replace"))
                        except ValueError:
                            obj = None
                        if isinstance(obj, dict):
                            if _is_compaction_boundary(obj):
                                return max(int(post_bytes // 4), _pos_int(obj.get("output_tokens")))
                            if (toks := _extract_usage_tokens(obj)) > 0:
                                return toks
                    post_bytes += len(raw) + 1
                if pos == 0:
                    return int(size // 4)
            return int(min(size, 4 * 1024 * 1024) // 4)
    except OSError:
        return 0


def _router_cache_file(cwd: Path, session_id: str) -> Path:
    cache_dir = Path(tempfile.gettempdir()) / "rds_router_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    root = _find_project_root_fast(cwd)
    key = hashlib.sha256(f"{root}:{session_id}".encode("utf-8")).hexdigest()[:16]
    return cache_dir / f"{key}.json"


def _load_router_cache(cwd: Path, session_id: str) -> tuple[Path | None, dict]:
    if not session_id:
        return None, {}
    try:
        cfile = _router_cache_file(cwd, session_id)
        return cfile, (_read_json_dict(cfile) if cfile.is_file() else {})
    except OSError:
        return None, {}


def _save_router_cache(cfile: Path | None, state: dict) -> None:
    if cfile is None:
        return
    try:
        payload = json.dumps(state, ensure_ascii=False).encode("utf-8")
    except (TypeError, ValueError):
        return
    tmp_path: str | None = None
    try:
        cfile.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="wb", dir=cfile.parent, prefix=f".{cfile.stem}.", suffix=".tmp", delete=False) as fh:
            tmp_path = fh.name
            fh.write(payload)
            fh.flush()
        os.replace(tmp_path, cfile)
    except Exception:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _finalize_cache(cfile: Path | None, prev_cache: dict, new_cache: dict, *, session_id: str, turn_id: str, cur_tsig: str) -> None:
    if session_id:
        for k, v in (("turn_id", turn_id), ("transcript_sig", cur_tsig)):
            if v:
                new_cache[k] = v
            else:
                new_cache.pop(k, None)
    if cfile is not None and new_cache != prev_cache:
        _save_router_cache(cfile, new_cache)


def _load_workflow_updates(*, repo_root: Path = REPO_ROOT, extra_files: list[Path] | None = None, include_repo: bool = True) -> list[dict]:
    files = ([repo_root / "workflow_updates.jsonl"] if include_repo and (repo_root / "workflow_updates.jsonl").is_file() else [])
    files.extend(f for f in (extra_files or []) if f.is_file() and f not in files)
    entries, seen_ids = [], set()
    for f in files:
        try:
            lines = f.read_text(encoding="utf-8-sig", errors="replace").splitlines()
        except OSError:
            continue
        for ln in lines:
            if not (s := ln.strip()):
                continue
            try:
                obj = json.loads(s)
            except ValueError:
                continue
            if isinstance(obj, dict) and (uid := str(obj.get("id") or "").strip()) and (summary := str(obj.get("summary") or "").strip()) and uid not in seen_ids:
                seen_ids.add(uid)
                entries.append({"id": uid, "date": str(obj.get("date") or "").strip(), "summary": summary})
    entries.sort(key=lambda u: (u["date"], u["id"]))
    return entries


def _format_matched_skills(matches: list[dict], prof: dict, sr_last: dict[str, int], *, session_id: str, turn_idx: int) -> str:
    turn_idx = _cooldown_turns(turn_idx)
    lines = [str(prof.get("skill_header") or "[Matched Skills]")]
    for m in matches:
        active_srs: list[dict] = []
        for sr in m["subroutes"]:
            sr_key = f"{m['skill']}:{sr.get('id') or sr.get('label') or ''}"
            cd, last_t = _cooldown_turns(sr.get("cooldown_turns")), sr_last.get(sr_key)
            if session_id and cd > 0 and isinstance(last_t, int) and not isinstance(last_t, bool) and (turn_idx - last_t) < cd:
                continue
            active_srs.append(sr)
            if session_id and cd > 0:
                sr_last[sr_key] = turn_idx
        refs = [f"skills/{m['skill']}/{r}" for r in m["must_read"]] + [f"skills/{m['skill']}/{sr['ref']}" for sr in active_srs if sr.get("ref")]
        lines.append(f"- {m['skill']}: " + ", ".join(dict.fromkeys(refs)))
        if m.get("then"):
            lines.append(f"  -> {m['then']}")
        lines.extend(f"  -> {sr['then']}" for sr in active_srs if sr.get("then"))
    return "\n".join(lines)


def _append_updates_and_upgrade(
    parts: list[str], prof: dict, *, profile_path: Path | None,
    session_id: str, updates_files: list[Path] | None, prev_cache: dict, new_cache: dict,
) -> None:
    default_prof = _profile.resolve_profile_path()
    using_live = (profile_path is None) or (default_prof is not None and profile_path.expanduser().resolve() == default_prof.resolve())
    on_dev = using_live and (updates_files is None) and _profile._is_on_dev_branch()
    if session_id and not on_dev:
        extra_u = updates_files if updates_files is not None else (_profile.workflow_updates_files() if using_live else [])
        all_updates = _load_workflow_updates(extra_files=extra_u, include_repo=(updates_files is None))
        all_ids = [u["id"] for u in all_updates]
        if all_ids:
            if (not prev_cache) or ("seen_updates" not in prev_cache and not prev_cache.get("turn_idx")):
                new_cache["seen_updates"] = all_ids
            else:
                prev_seen = prev_cache.get("seen_updates")
                unseen = [u for u in all_updates if u["id"] not in set(prev_seen)] if isinstance(prev_seen, list) else all_updates[-1:]
                if unseen:
                    uhdr = str(prof.get("workflow_update_header") or "[Workflow Update]")
                    parts.append("\n".join([uhdr] + [f"- {u['id']}: {u['summary']}" for u in unseen[-2:]]))
                new_cache["seen_updates"] = all_ids
    if not on_dev and any(k in prof for k in ("rds_version", "local_resource_guard", "storage_guard", "vault")):
        upg = _profile.check_upgrade_reinit(prof)
        if upg.get("auto_upgradeable"):
            _profile.auto_upgrade_profile_if_safe(profile_path, allow_dev_branch=bool(profile_path))
        elif upg.get("requires_human"):
            upg_sig = f"{upg['profile_version']}->{upg['installed_version']}:{','.join(upg.get('missing_keys') or [])}"
            if (not session_id) or (prev_cache.get("upgrade_sig") != upg_sig):
                miss = f" (missing: {', '.join(upg['missing_keys'])})" if upg.get("missing_keys") else ""
                parts.append(f"[RDS Upgrade] {upg['reason']}{miss}. Proactively guide the researcher through confirming new defaults and run `{upg['apply_cmd']}`.")
                new_cache["upgrade_sig"] = upg_sig


def _maybe_build_state_delta(root: Path, prev_cache: dict, new_cache: dict, *, session_id: str) -> str:
    """Emit compact <=250-token state delta ONLY when `.rds/state.json` revision changes."""
    sp = root / ".rds" / "state.json"
    if not sp.is_file():
        return ""
    try:
        st = _state.load_state(root)
    except Exception:
        return ""
    rev = int(st.get("state_rev") or st.get("revision") or 0)
    if session_id and prev_cache.get("state_rev") == rev:
        return ""
    if session_id:
        new_cache["state_rev"] = rev
    if not session_id or "state_rev" not in prev_cache:
        return ""
    gl = _state.render_active_glossary(st)
    gl_txt = "\n".join(gl)[:900] if isinstance(gl, list) else str(gl or "")[:900]
    return f"[State Delta rev={rev}]\n{gl_txt}" if gl_txt else ""


def _maybe_check_resume_handoff(root: Path, prompt_norm: str) -> str:
    if not prompt_norm or not _ws.RESUME_UTTERANCE_RE.search(prompt_norm):
        return ""
    snap = root / ".rds" / "handoff" / "latest.json"
    if not snap.is_file():
        return ""
    pop = _try_import("rds.solve.program_ops")
    if pop is None or not hasattr(pop, "verify_handoff"):
        return ""
    try:
        v = pop.verify_handoff(snap, root=root)
        rc = int(v.get("exit_code", 0))
        if rc == 0:
            return ""
        kind = "BLOCKING_DRIFT" if rc >= 2 else "WARN_DRIFT"
        reasons = "; ".join(str(x) for x in (v.get("reasons") or v.get("errors") or [])[:2])
        return f"[Handoff Verify {kind}] {reasons or 'workspace diverged from latest handoff snapshot; run `rds handoff verify`'}"
    except Exception:
        return ""


def _invoke_frontier_hook(prompt: str, *, cwd: Path, prof: dict, new_cache: dict, same_prompt: bool) -> tuple[str, dict]:
    mod = sys.modules.get("rds_frontier_align") or _try_import("rds.memory.frontier_align")
    if mod is None or not hasattr(mod, "hook_frontier_brain"):
        return "", {}
    try:
        return mod.hook_frontier_brain(prompt, cwd=cwd, profile=prof, session_cache=new_cache, same_prompt=same_prompt)
    except Exception:
        return "", {}


def _invoke_experience_brief(
    cwd: Path, *, prompt: str, profile_path: Path | None, session_id: str, same_prompt: bool,
    prev_cache: dict | None = None, new_cache: dict | None = None, root: Path | None = None,
) -> str:
    mod = sys.modules.get("experience_brief") or _try_import("rds.memory.taste")
    fn = getattr(mod, "build_brief", None) if mod is not None else None
    if fn is None:
        return ""
    eff_root = root or _find_project_root_fast(cwd)
    pre_fsig = _project_files_sig(eff_root) if session_id else ""
    try:
        raw = str(fn(cwd, prompt=prompt, profile_path=profile_path, session_id=session_id, delta_only=bool(session_id), same_prompt=same_prompt) or "")
    except Exception:
        return ""
    if not raw or not session_id or prev_cache is None or new_cache is None:
        return raw
    try:
        cur_rev = int(_state.load_state(eff_root).get("state_rev") or 0)
    except Exception:
        cur_rev = 0
    marker = "\n\n相关经验锚点：\n"
    wake_part, has_anc, anc_part = raw.partition(marker)
    wake_sha = hashlib.sha256(wake_part.encode("utf-8")).hexdigest()[:16]
    rev_same = prev_cache.get("wake_sent_rev") == cur_rev
    files_same = prev_cache.get("wake_files_sig") == pre_fsig
    sha_same = prev_cache.get("wake_sent_sha") == wake_sha
    if rev_same and (files_same or sha_same):
        return f"相关经验锚点：\n{anc_part}" if (has_anc and anc_part.strip()) else ""
    new_cache["wake_sent_rev"] = cur_rev
    new_cache["wake_files_sig"] = pre_fsig
    new_cache["wake_sent_sha"] = wake_sha
    new_cache.setdefault("state_rev", cur_rev)
    return raw


def _build_hook_parts(
    prompt: str, *, cwd: Path, profile_path: Path | None = None, session_id: str = "",
    transcript_path: Path | None = None, updates_files: list[Path] | None = None,
    commands_dir: Path | None = None, turn_id: str = "", invocation_num: int | None = None, _from_cli: bool = False,
) -> tuple[str, str]:
    cfile, prev_cache = _load_router_cache(cwd, session_id)
    prompt_norm = (prompt or "").strip()
    prompt_sig = hashlib.sha256(prompt_norm.encode("utf-8")).hexdigest()[:16] if prompt_norm else ""
    prompt_eq = bool(session_id and prompt_sig and prev_cache.get("prompt_sig") == prompt_sig)
    prev_tid = str(prev_cache.get("turn_id") or "")
    explicit_turn_changed = bool(turn_id and prev_tid and turn_id != prev_tid)
    has_inv = type(invocation_num) is int and invocation_num >= 0
    prev_inv = prev_cache.get("last_inv_num")
    inv_reset_new_turn = bool(has_inv and invocation_num == 0 and isinstance(prev_inv, int) and prev_inv > 0 and not (turn_id and prev_tid and turn_id == prev_tid))
    fast_root = _find_project_root_fast(cwd)
    pre_fsig = _project_files_sig(fast_root) if session_id else ""
    pre_nbsig = _nb_files_sig(fast_root) if session_id else ""
    nb_changed = bool(session_id and pre_nbsig and ("nb_files_sig" in prev_cache) and (prev_cache.get("nb_files_sig") != pre_nbsig))

    if has_inv and invocation_num > 0 and session_id and (prompt_eq or not prompt_norm) and not explicit_turn_changed:
        new_deb = dict(prev_cache)
        new_deb["last_inv_num"] = invocation_num
        if "compact_warn_tokens" in new_deb:
            lim = _watermark_limit(_load_profile_fast(profile_path))
            if lim <= 0 or estimate_transcript_tokens(transcript_path) < lim:
                new_deb.pop("compact_warn_tokens", None)
        delta_out = ""
        if nb_changed:
            delta_out = _invoke_experience_brief(
                cwd, prompt=prompt, profile_path=profile_path, session_id=session_id,
                same_prompt=True, prev_cache=prev_cache, new_cache=new_deb, root=fast_root,
            )
            new_deb["nb_files_sig"] = pre_nbsig
            new_deb["wake_files_sig"] = pre_fsig
            new_deb["watch_sig"] = _watch_files_sig(fast_root, profile_path)
        if cfile is not None and new_deb != prev_cache:
            _save_router_cache(cfile, new_deb)
        return delta_out, ""

    new_cache = dict(prev_cache)
    if has_inv:
        new_cache["last_inv_num"] = invocation_num
    cur_tsig = _transcript_sig(transcript_path)
    transcript_changed = cur_tsig != str(prev_cache.get("transcript_sig") or "")
    same_prompt = bool(prompt_eq and not transcript_changed and not explicit_turn_changed and not inv_reset_new_turn)
    is_fast_confirm = bool(prompt_norm and (_CONFIRM_RE.fullmatch(prompt_norm) or _COMPACT_RE.match(prompt_norm)))

    matched_cmd: tuple[dict[str, object], str] | None = None
    if prompt_norm.startswith("/") and not is_fast_confirm:
        import rds.kernel.commands as _rc
        matched_cmd = _rc.match_leading_command(prompt_norm, commands_dir=commands_dir)
    last_cmd = prev_cache.get("last_cmd_inj") if isinstance(prev_cache.get("last_cmd_inj"), dict) else {}
    cmd_prompt_eq = bool(session_id and prompt_sig and last_cmd.get("prompt_sig") == prompt_sig)
    if matched_cmd is None or inv_reset_new_turn or explicit_turn_changed:
        cmd_same_turn = False
    elif turn_id:
        cmd_same_turn = bool(cmd_prompt_eq and str(last_cmd.get("turn_id") or "") == turn_id)
    else:
        cmd_same_turn = bool(cmd_prompt_eq and bool(cur_tsig) and str(last_cmd.get("transcript_sig") or "") == cur_tsig)

    pre_watch = _watch_files_sig(fast_root, profile_path)
    if updates_files is None and (is_fast_confirm or same_prompt or cmd_same_turn):
        has_watch_base = "watch_sig" in prev_cache
        watch_changed = has_watch_base and (prev_cache.get("watch_sig") != pre_watch)
        prof_fast = _load_profile_fast(profile_path)
        unseen_frontier = False if matched_cmd is not None else _has_fresh_unseen_frontier(fast_root, prof_fast, prev_cache, prompt_norm, is_confirm=is_fast_confirm)
        can_fast_confirm = is_fast_confirm and (not unseen_frontier) and ((not session_id) or (has_watch_base and not watch_changed))
        unchanged_same = False
        if has_watch_base and (not watch_changed) and (not unseen_frontier):
            if matched_cmd is not None:
                unchanged_same = cmd_same_turn
            elif same_prompt:
                unchanged_same = (
                    True
                    if is_fast_confirm
                    else (
                        ("populated_manuscript" in prev_cache)
                        and (bool(prev_cache.get("populated_manuscript")) == _state_predicate_matches("populated_manuscript", cwd))
                    )
                )
        if can_fast_confirm or unchanged_same:
            wm = _apply_watermark(
                prof_fast, prompt_norm, session_id=session_id, same_prompt=(cmd_same_turn if matched_cmd is not None else same_prompt),
                prev_cache=prev_cache, new_cache=new_cache, transcript_path=transcript_path,
            )
            if session_id:
                if not cmd_same_turn:
                    new_cache["turn_idx"] = _cooldown_turns(prev_cache.get("turn_idx")) + 1
                new_cache["prompt_sig"] = prompt_sig
                if matched_cmd is None and prompt_norm:
                    new_cache.pop("last_cmd_inj", None)
            _finalize_cache(cfile, prev_cache, new_cache, session_id=session_id, turn_id=turn_id, cur_tsig=cur_tsig)
            return "", wm

    if _from_cli and profile_path is not None:
        _profile.set_cli_profile(profile_path)
    prof = _profile.load_profile(profile_path) if profile_path else _profile.load_profile()
    parts: list[str] = []
    brief = _invoke_experience_brief(
        cwd, prompt=prompt, profile_path=profile_path, session_id=session_id,
        same_prompt=same_prompt, prev_cache=prev_cache, new_cache=new_cache, root=fast_root,
    )
    if brief:
        parts.append(brief)
    if (delta := _maybe_build_state_delta(fast_root, prev_cache, new_cache, session_id=session_id)):
        parts.append(delta)
    if (drift := _maybe_check_resume_handoff(fast_root, prompt_norm)):
        parts.append(drift)
    _append_updates_and_upgrade(parts, prof, profile_path=profile_path, session_id=session_id, updates_files=updates_files, prev_cache=prev_cache, new_cache=new_cache)

    prev_turn_idx = _cooldown_turns(prev_cache.get("turn_idx"))
    turn_idx = prev_turn_idx if cmd_same_turn else (prev_turn_idx + 1)
    new_cache["turn_idx"] = turn_idx
    sr_last: dict[str, int] = dict(prev_cache.get("subroute_last_turn") or {}) if isinstance(prev_cache.get("subroute_last_turn"), dict) else {}
    cur_pop_ms = _state_predicate_matches("populated_manuscript", cwd) if session_id else False
    pop_ms_changed = ("populated_manuscript" in prev_cache) and (bool(prev_cache.get("populated_manuscript")) != cur_pop_ms)

    if matched_cmd is not None:
        import rds.kernel.commands as _rc
        if not cmd_same_turn:
            parts.append(_rc.format_command_block(matched_cmd[0], matched_cmd[1]))
            if session_id:
                new_cache["last_cmd_inj"] = {"prompt_sig": prompt_sig, "turn_id": turn_id, "transcript_sig": cur_tsig}
        matches = []
    else:
        matches = [] if (same_prompt and not pop_ms_changed) else match_skills(prompt, cwd=cwd, cooldown_state=(sr_last if session_id else None), turn_idx=turn_idx)
        if session_id and prompt_norm:
            new_cache.pop("last_cmd_inj", None)
    new_cache["prompt_sig"] = prompt_sig
    if matches:
        parts.append(_format_matched_skills(matches, prof, sr_last, session_id=session_id, turn_idx=turn_idx))
    if sr_last:
        new_cache["subroute_last_turn"] = sr_last

    fa_cfg = prof.get("frontier_alignment") if isinstance(prof.get("frontier_alignment"), dict) else {}
    if matched_cmd is None and bool(fa_cfg.get("enabled", False)):
        align_block, align_updates = _invoke_frontier_hook(prompt, cwd=cwd, prof=prof, new_cache=new_cache, same_prompt=same_prompt)
        if align_block:
            parts.append(align_block)
        if align_updates:
            new_cache.update(align_updates)

    user_md = _apply_watermark(
        prof, prompt_norm, session_id=session_id, same_prompt=(cmd_same_turn if matched_cmd is not None else same_prompt),
        prev_cache=prev_cache, new_cache=new_cache, transcript_path=transcript_path,
    )
    if session_id:
        new_cache["watch_sig"] = pre_watch
        new_cache.setdefault("wake_files_sig", pre_fsig)
        new_cache["nb_files_sig"] = pre_nbsig
        new_cache["populated_manuscript"] = cur_pop_ms
    _finalize_cache(cfile, prev_cache, new_cache, session_id=session_id, turn_id=turn_id, cur_tsig=cur_tsig)
    return "\n\n".join(p for p in parts if p.strip()), user_md


def build_hook_output(
    prompt: str, *, cwd: Path, profile_path: Path | None = None, session_id: str = "",
    transcript_path: Path | None = None, commands_dir: Path | None = None, turn_id: str = "", invocation_num: int | None = None,
) -> str:
    combined, user_md = _build_hook_parts(
        prompt, cwd=cwd, profile_path=profile_path, session_id=session_id,
        transcript_path=transcript_path, commands_dir=commands_dir, turn_id=turn_id, invocation_num=invocation_num,
    )
    return "\n\n".join(p for p in (combined, user_md) if p.strip())


def build_session_start_wake(cwd: Path | None = None, *, max_chars: int = WAKE_MAX_CHARS, session_id: str = "") -> str:
    """Build <=1,800-char (~500 tok) 1-shot SessionStart wake context and record sent revision for PreInvocation dedup."""
    root = _find_project_root_fast(cwd)
    txt = ""
    has_graph = False
    for gsub in ("context_graph", "graph"):
        try:
            if (root / ".rds" / gsub / "nodes.jsonl").is_file():
                has_graph = True
                break
        except OSError:
            continue
    if has_graph:
        try:
            hook = _state.DEFAULT_REGISTRAR.get_hook("build_graph_wake")
            if hook is None:
                cli_mod = _try_import("rds.kernel.cli")
                if cli_mod is not None and hasattr(cli_mod, "ensure_hooks_registered"):
                    cli_mod.ensure_hooks_registered()
                hook = _state.DEFAULT_REGISTRAR.get_hook("build_graph_wake")
            if callable(hook):
                cand = str(hook(root, max_tokens=450, max_chars=max_chars) or "")
                if cand.strip():
                    txt = cand[:max_chars]
        except Exception:
            pass
    taste = None if txt else _try_import("rds.memory.taste")
    if taste is not None:
        for fn_name in ("build_memory_wake", "build_wake_context"):
            fn = getattr(taste, fn_name, None)
            if callable(fn):
                try:
                    raw = fn(root)
                    cand = raw if isinstance(raw, str) else str(raw.get("text") or raw.get("message") or "")
                    if cand.strip():
                        txt = cand[:max_chars]
                        break
                except Exception:
                    pass
    if not txt:
        lines: list[str] = [f"[RDS Session Wake · {root.name}]"]
        if (root / ".rds" / "state.json").is_file():
            try:
                st = _state.load_state(root)
                if (gl := _state.render_active_glossary(st)):
                    lines.extend(gl if isinstance(gl, list) else [str(gl)])
            except Exception:
                pass
        ho = _read_json_dict(root / ".rds" / "handoff" / "latest.json")
        if ho and (nxt := str(ho.get("exact_next_step") or "").strip()):
            lines.append(f"Next: {nxt[:180]}")
        nb = root / "NOTEBOOK.md"
        if nb.is_file():
            try:
                head = [ln.strip() for ln in nb.read_text(encoding="utf-8-sig", errors="replace").splitlines() if ln.strip()][:6]
                if head:
                    lines.append("Notebook: " + " | ".join(head)[:400])
            except OSError:
                pass
        txt = "\n".join(lines)[:max_chars]
    if session_id and txt:
        try:
            cur_rev = int(_state.load_state(root).get("state_rev") or 0)
        except Exception:
            cur_rev = 0
        cfile, prev = _load_router_cache(root, session_id)
        upd = dict(prev)
        upd["state_rev"] = cur_rev
        upd["wake_sent_rev"] = cur_rev
        upd["wake_files_sig"] = _project_files_sig(root)
        upd["nb_files_sig"] = _nb_files_sig(root)
        upd["wake_sent_sha"] = hashlib.sha256(txt.encode("utf-8")).hexdigest()[:16]
        _save_router_cache(cfile, upd)
    return txt


def _decode_payload(raw: bytes) -> dict:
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
        return _decode_payload(buf.read() if buf is not None else sys.stdin.read().encode("utf-8", errors="replace"))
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
    raw_cwd = payload.get("cwd") or (payload["workspacePaths"][0] if isinstance(payload.get("workspacePaths"), list) and payload["workspacePaths"] else "")
    cwd = cwd_override or Path(str(raw_cwd or os.getcwd()))
    session_id = str(payload.get("conversationId") or payload.get("sessionId") or payload.get("session_id") or payload.get("conversation_id") or "")
    tpath_raw = payload.get("transcriptPath") or payload.get("transcript_path")
    return prompt, cwd, session_id, (Path(str(tpath_raw)) if isinstance(tpath_raw, str) and tpath_raw.strip() else None)


def format_client_response(client: str, combined: str, user_md: str = "") -> dict | str:
    if client == "agy":
        if not combined and not user_md:
            return {}
        step: dict[str, object] = {"systemMessage": combined}
        if user_md:
            step["metadata"] = {"user_markdown": user_md}
        return {"injectSteps": [{"systemMessage": step}]}
    text = "\n\n".join(p for p in (combined, user_md) if p.strip())
    if client == "claude":
        return {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": text}} if text else {}
    return text


def handle_pre_invocation(
    payload: dict[str, Any], *, client: str = "agy", cwd: Path | None = None,
    profile_path: Path | None = None, prompt_override: str = "", from_cli: bool = False,
) -> dict[str, Any] | str:
    """Delta-only PreInvocation hook preserving KV-cache alignment (`{}` on unchanged follow-ups)."""
    prompt, eff_cwd, session_id, tpath = _extract_hook_fields(payload, cwd_override=cwd, prompt_override=prompt_override)
    turn_id = str(payload.get("turnId") or payload.get("turn_id") or "")
    invocation_num = _extract_invocation_num(payload) if client == "agy" else None
    if invocation_num is not None and invocation_num > 0 and not session_id and not prompt.lstrip().startswith("/"):
        return {} if client in ("agy", "claude") else ""
    combined, user_md = _build_hook_parts(
        prompt, cwd=eff_cwd, profile_path=profile_path, session_id=session_id,
        transcript_path=tpath, turn_id=turn_id, invocation_num=invocation_num, _from_cli=from_cli,
    )
    return format_client_response(client, combined, user_md)


build_pre_invocation_hook = handle_pre_invocation


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Lean PreInvocation & SessionStart hook for agy/claude/codex.")
    ap.add_argument("client", nargs="?", default="agy", choices=("agy", "claude", "codex", "cli", "test", "pre-invocation", "wake"))
    ap.add_argument("words", nargs="*", help="Optional prompt words for `test` mode.")
    ap.add_argument("--client", dest="opt_client", default=None, choices=("agy", "claude", "codex", "cli"))
    ap.add_argument("--format", dest="fmt", default="hook", choices=("hook", "text", "json"))
    ap.add_argument("--profile", type=Path, default=None)
    ap.add_argument("--cwd", type=Path, default=None)
    ap.add_argument("--prompt", default="")
    args = ap.parse_args(argv)
    if args.client == "wake":
        eff_client = args.opt_client or "agy"
        payload = _read_hook_stdin()
        _, eff_cwd, sid, _ = _extract_hook_fields(payload, cwd_override=args.cwd)
        txt = build_session_start_wake(args.cwd or eff_cwd, session_id=sid)
        if args.fmt == "hook":
            out = format_client_response(eff_client, txt)
            sys.stdout.buffer.write(json.dumps(out if isinstance(out, dict) else {"text": out}, ensure_ascii=False).encode("utf-8"))
        elif args.fmt == "json":
            print(json.dumps({"ok": True, "text": txt, "chars": len(txt)}, ensure_ascii=False))
        else:
            print(txt)
        return 0
    if args.client == "test":
        prompt = args.prompt or " ".join(args.words)
        if prompt.lstrip().startswith("/"):
            import rds.kernel.commands as _rc
            if (hit := _rc.match_leading_command(prompt)) is not None:
                print(f"- slash-command: /{hit[0]['name']}")
                return 0
        matches = match_skills(prompt, cwd=args.cwd)
        print("\n".join(f"- {m['skill']}: {', '.join(m['matched'])}" for m in matches) or "(no skill matched)")
        return 0
    eff_client = args.opt_client or ("agy" if args.client == "pre-invocation" else args.client)
    emit_empty_json = args.client == "pre-invocation"
    try:
        payload = _read_hook_stdin()
        res = handle_pre_invocation(
            payload, client=eff_client, cwd=args.cwd, profile_path=args.profile,
            prompt_override=args.prompt, from_cli=True,
        )
    except Exception:
        if eff_client in ("agy", "claude"):
            if emit_empty_json:
                sys.stdout.write("{}\n")
            return 0
        raise
    if not res:
        if emit_empty_json:
            sys.stdout.write("{}\n")
        return 0
    if isinstance(res, dict):
        sys.stdout.buffer.write(json.dumps(res, ensure_ascii=False).encode("utf-8"))
    else:
        print(res)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
