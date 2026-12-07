"""Attach the right skill to a turn without the user naming it (0 LLM tokens).

Each skill may keep a ``triggers.json`` beside its SKILL.md:

    {"keywords": [regex, ...], "paths": [regex on paths mentioned in the prompt],
     "exclude": [regex], "must_read": ["SKILL.md", "references/x.md"], "then": "one extra instruction",
     "subroutes": [{"id": "...", "label": "...", "keywords": [...], "ref": "references/x.md#anchor",
                    "then": "...", "state_trigger": "populated_manuscript", "cooldown_turns": 3}]}

``route(prompt, triggers, cwd)`` returns matching skills (capped at MAX_MATCHES_PER_TURN unless
the user explicitly names more skills by exact skill name). The hook adapters turn that into an
instruction the model sees before it starts.

    python skill_router.py claude   # Claude Code UserPromptSubmit hook (stdin JSON -> additionalContext)
    python skill_router.py agy      # Antigravity PreInvocation hook (first model call of a turn only)
    python skill_router.py test "把 method_notes.md 整理成摘要"   # print what would be injected

Skill roots: ``--roots`` or env SKILL_ROUTER_ROOTS (";"-separated). The agy adapter points the model at
its own copies under ~/.gemini/config/skills so the reads stay inside paths it may open.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import time
from functools import cache
from pathlib import Path

if __package__:
    from . import rds_profile
    from . import skill_router_transcript as _srt
else:
    _SCRIPT_DIR = str(Path(__file__).resolve().parent)
    if _SCRIPT_DIR not in sys.path:
        sys.path.insert(0, _SCRIPT_DIR)
    import rds_profile
    import skill_router_transcript as _srt

sys.dont_write_bytecode = True

SOURCE_ROOT = Path(__file__).resolve().parents[1] / "skills"
WORKFLOW_UPDATES_FILE = Path(__file__).resolve().parents[1] / "workflow_updates.jsonl"
WORKFLOW_HOT_LOOKBACK_DAYS = 3
WORKFLOW_HOT_MAX_ITEMS = 5
AGY_ROOT = Path.home() / ".gemini" / "config" / "skills"
SHARED_AGENTS_ROOT = Path.home() / ".agents" / "skills"
BRIEF_COOLDOWN_TURNS = 25
BRIEF_COOLDOWN_SECS = _srt.BRIEF_COOLDOWN_SECS
STATE_TTL_SECS = _srt.STATE_TTL_SECS
MAX_STATE_SESSIONS = _srt.MAX_STATE_SESSIONS
WAKEUP_DEDUP_SECS = 600.0
SKILL_COOLDOWN_TURNS = 12
DEFAULT_SUBROUTE_COOLDOWN_TURNS = 3
MAX_MATCHES_PER_TURN = 2
SHORT_ACK_MAX_CHARS = 8
COMPACT_RENOTIFY_DELTA_TOKENS = 80000
PARALLEL_TAB_WINDOW_SECS = _srt.PARALLEL_TAB_WINDOW_SECS
PLAIN_STYLE_NOTE = (
    "Style: state tensor ops, files, and metrics (with direction) directly and gloss jargon; "
    "skip coined names, formula titles, flattery, and hype."
)
DEFAULT_MIDRUN_USER_NOTICE = (
    "[Mid-Run User Message] The user sent a new message while work was in progress. "
    "Reply directly to the user in this turn: if background tasks or swarm workers need updated instructions, "
    "forward them with at most one quick send_message/post_message and end the turn immediately—do not call "
    "swarm_wait, run long blocking commands, or kill active swarm workers until the overall job is finished."
)

# Re-export transcript helpers so existing callers/tests importing from skill_router stay intact.
BASE_OVERHEAD_TOKENS = _srt.BASE_OVERHEAD_TOKENS
BYTES_PER_TOKEN = _srt.BYTES_PER_TOKEN
DEFAULT_COMPACT_WARN_TOKENS = _srt.DEFAULT_COMPACT_WARN_TOKENS
_TAIL_SCAN_BYTES = _srt._TAIL_SCAN_BYTES
_CHECKPOINT_RE = _srt._CHECKPOINT_RE
_SWARM_EVENT_RE = _srt._SWARM_EVENT_RE
_BG_START_RE = _srt._BG_START_RE
_BG_DONE_RE = _srt._BG_DONE_RE
_is_nonneg_int = _srt._is_nonneg_int
_read_active_transcript_slice = _srt._read_active_transcript_slice
_estimate_tokens_from_slice = _srt._estimate_tokens_from_slice
estimate_active_context = _srt.estimate_active_context
should_auto_compact = _srt.should_auto_compact
_is_standing_swarm_daemon = _srt._is_standing_swarm_daemon
_detect_midrun_from_slice = _srt._detect_midrun_from_slice
detect_midrun_user_turn = _srt.detect_midrun_user_turn

AUTOMATED = _srt._DEFAULT_WAKEUP_RE
_MANUSCRIPT_SKILLS = frozenset({"paper-write", "latex-typeset"})
_WORKFLOW_LOCALE_ID_RE = re.compile(r"^(\d{8})-(?:zh|en)-", re.I)
_HEAVY_BRIEF_KEYS = _srt._HEAVY_BRIEF_KEYS
_safe_float = _srt._safe_float
_prune_state = _srt._prune_state
_load_state = _srt._load_state
_cwd_hash = _srt._cwd_hash
_peer_tag = _srt._peer_tag
_active_workspace_peers = _srt._active_workspace_peers
_with_state_lock = _srt._with_state_lock


def load_triggers(roots: list[Path]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for root in roots:
        for f in sorted(root.glob("*/triggers.json")):
            name = f.parent.name
            if name in out:
                continue
            try:
                cfg = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            cfg["_dir"] = f.parent
            out[name] = cfg
    return out


_CJK_ASCII_L = re.compile(r"([\u4e00-\u9fff])([A-Za-z0-9_])")
_ASCII_CJK_R = re.compile(r"([A-Za-z0-9_])([\u4e00-\u9fff])")


def _space_cjk_ascii(text: str) -> str:
    return _ASCII_CJK_R.sub(r"\1 \2", _CJK_ASCII_L.sub(r"\1 \2", text))


def _hits(patterns: list[str], text: str) -> list[str]:
    spaced: str | None = None
    hits = []
    for pat in patterns:
        target = text
        if r"\b" in pat:
            if spaced is None:
                spaced = _space_cjk_ascii(text)
            target = spaced
        try:
            m = re.search(pat, target, re.I)
        except re.error:
            continue
        if m:
            hits.append(m.group(0))
    return hits


@cache
def _explicit_skill_re(name: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![A-Za-z0-9_-]){re.escape(name)}(?![A-Za-z0-9_-])", re.I)


def route(
    prompt: str,
    triggers: dict[str, dict],
    cwd: str = "",
    *,
    max_matches: int | None = MAX_MATCHES_PER_TURN,
) -> list[dict]:
    del cwd  # never match paths against cwd (prevents directory-name hijacking)
    text = prompt or ""
    if AUTOMATED.search(text):
        return []  # background-task and CI notices reach the hook too; they are not the user's request
    found = []
    for name, cfg in triggers.items():
        if _hits(cfg.get("exclude", []), text):
            continue
        explicit = len(name) >= 2 and bool(_explicit_skill_re(name).search(text))
        kw = _hits(cfg.get("keywords", []), text)
        paths = _hits(cfg.get("paths", []), text)
        if explicit or kw or paths:
            hits = list(dict.fromkeys(([name] if explicit else []) + kw + paths))[:4]
            found.append({
                "skill": name,
                "hits": hits,
                "must_read": cfg.get("must_read", ["SKILL.md"]),
                "then": cfg.get("then", ""),
                "dir": cfg["_dir"],
                "_explicit": explicit,
            })
    found.sort(key=lambda r: (not r["_explicit"], -len(r["hits"]), r["skill"]))
    if max_matches is not None and max_matches > 0 and len(found) > max_matches:
        explicit_only = [r for r in found if r["_explicit"]]
        found = explicit_only if len(explicit_only) >= max_matches else found[:max_matches]
    for item in found:
        item.pop("_explicit", None)
    return found


def _skill_base_dir(skill_name: str, skill_dir: Path | None, read_root: Path | None) -> Path:
    use_shared = bool(
        read_root
        and not (read_root / skill_name).is_dir()
        and skill_dir is not None
        and skill_dir.is_dir()
        and skill_dir.parent == SHARED_AGENTS_ROOT
    )
    if use_shared and skill_dir is not None:
        return skill_dir
    if read_root is not None:
        return read_root / skill_name
    return skill_dir if skill_dir is not None else (SOURCE_ROOT / skill_name)


def message(matches: list[dict], read_root: Path | None = None) -> str:
    if not matches:
        return ""
    header = rds_profile.profile_str("skill_header", "[RDS Context Hint] Relevant workflow skill(s) for this turn (advisory):")
    footer = rds_profile.profile_str("skill_footer", "Use what fits the current step; skip freely for quick questions.", allow_empty=True)
    verb = rds_profile.profile_str("skill_read_verb", "Suggested reference: ")
    sep = rds_profile.profile_str("skill_file_sep", "; ")
    hit_prefix = rds_profile.profile_str("skill_hit_prefix", " (matched: ")
    hit_suffix = rds_profile.profile_str("skill_hit_suffix", ")")
    hit_sep = rds_profile.profile_str("skill_hit_sep", ", ")
    lines = [header]
    for m in matches:
        base = _skill_base_dir(m["skill"], m.get("dir"), read_root)
        file_list = [str(base / rel).replace("\\", "/") for rel in m["must_read"]]
        for extra in rds_profile.skill_extra_refs(m["skill"]):
            es = extra.as_posix()
            if es not in file_list:
                file_list.append(es)
        files = sep.join(file_list)
        copy_note = " (read-only copy; edit source in rds-v7/skills/ and run sync_skills.py)" if read_root else ""
        lines.append(
            f"- {m['skill']} — {verb}{files}.{copy_note} {m['then'] or ''}{hit_prefix}{hit_sep.join(m['hits'])}{hit_suffix}".rstrip()
        )
    pure_manuscript = all(m.get("skill") in _MANUSCRIPT_SKILLS for m in matches)
    style_note = "" if pure_manuscript else rds_profile.profile_str("plain_style_note", PLAIN_STYLE_NOTE, allow_empty=True)
    if any(m.get("skill") in ("paper-write", "paper-figure-craft", "latex-typeset", "research-gate") for m in matches):
        rds_bin = "rds" if shutil.which("rds") else f'"{Path(sys.executable).as_posix()}" -B "{(Path(__file__).resolve().parent / "rds_cli.py").as_posix()}"'
        lines.append(f"AI tool belt (run silently; never ask the researcher to type commands): `{rds_bin} status --ai | quota --ai | proxy --ai | pitch | review | polish-start | polish-check | gate | typeset | fig | bib | formal`")
    if footer:
        lines.append(footer)
    if style_note:
        lines.append(style_note)
    return "\n".join(lines)


def roots_from_env() -> list[Path]:
    env = os.environ.get("SKILL_ROUTER_ROOTS", "")
    roots = [Path(p) for p in env.split(";") if p.strip()]
    return roots or [p for p in (SOURCE_ROOT, AGY_ROOT, SHARED_AGENTS_ROOT) if p.is_dir()]


@cache
def _brief_module():
    if __package__:
        from . import experience_brief

        return experience_brief
    import experience_brief

    return experience_brief


@cache
def _brief_builder():
    return _brief_module().build


def _extract_dynamic_lines(brief_text: str) -> tuple[str, list[str], list[str]]:
    mod = _brief_module()
    return mod.extract_brief_fingerprint(mod.parse_sections(brief_text))


def _brief_source_mtime_sig(cwd: str) -> str:
    """Fast (~0.3 ms) mtime/size fingerprint of a project's brief inputs without importing experience_brief."""
    raw = (cwd or "").strip()
    if not raw:
        return ""
    try:
        directory = Path(raw).resolve()
    except OSError:
        return ""
    cfg_path = next((p / ".agents" / "brief.json" for p in (directory, *directory.parents) if (p / ".agents" / "brief.json").is_file()), None)
    if cfg_path is None:
        return ""
    root = cfg_path.parent.parent
    patches_dir = root / ".agents" / "patches"
    watched: list[Path] = [cfg_path, root / ".agents" / "sessions.json", patches_dir]
    if patches_dir.is_dir():
        try:
            watched.extend(
                sorted(p for p in patches_dir.iterdir() if p.is_file() and not p.name.startswith(".") and p.name.lower() != "readme.md")
            )
        except OSError:
            pass
    try:
        cfg = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        cfg = {}

    def _add_path(val: object) -> None:
        if isinstance(val, str) and val.strip():
            p = Path(val.strip())
            watched.append(p if p.is_absolute() else root / p)

    if isinstance(cfg, dict):
        for key in ("status", "decisions", "focus"):
            sec = cfg.get(key)
            if isinstance(sec, dict):
                _add_path(sec.get("file"))
                _add_path(sec.get("program"))
        nb = cfg.get("notebook")
        if isinstance(nb, str):
            _add_path(nb)
        elif isinstance(nb, dict):
            _add_path(nb.get("file"))
        elif nb is not False and (root / "NOTEBOOK.md").is_file():
            watched.append(root / "NOTEBOOK.md")
        for kp in cfg.get("knowledge") or []:
            _add_path(kp)
        _add_path(cfg.get("memory_dir"))

    h = hashlib.sha256()
    for p in watched:
        try:
            st = p.stat()
            h.update(f"{p.as_posix()}|{st.st_mtime_ns}|{st.st_size}\n".encode("utf-8", errors="ignore"))
        except OSError:
            h.update(f"{p.as_posix()}|-\n".encode("utf-8", errors="ignore"))
    return h.hexdigest()[:12]


def detect_populated_manuscript(cwd: str) -> bool:
    """Return True when cwd (or cwd/latex) already holds a drafted multi-section manuscript (1 -> N state)."""
    raw = (cwd or "").strip()
    if not raw:
        return False
    try:
        base = Path(raw)
    except OSError:
        return False
    for cand in (base / "latex", base):
        sec_dir = cand / "sections_en"
        if not sec_dir.is_dir():
            continue
        try:
            files = [p for p in sec_dir.iterdir() if p.is_file() and p.suffix in {".tex", ".md"}]
            total_bytes = sum(p.stat().st_size for p in files)
        except OSError:
            continue
        has_gate_history = any(
            (cand / marker).exists() for marker in (".gate_backup", "paper_gate_report.md", "audit.json")
        )
        if (len(files) >= 4 and total_bytes >= 3200) or (len(files) >= 2 and total_bytes >= 1200 and has_gate_history):
            return True
    return False


_STATE_TRIGGERS = {
    "populated_manuscript": (detect_populated_manuscript, "populated draft 1->N"),
}


def evaluate_subroutes(
    prompt: str,
    triggers: dict[str, dict],
    active_matches: list[dict],
    cwd: str,
    read_root: Path | None = None,
    *,
    all_matches: list[dict] | None = None,
    skill_turns: dict[str, int] | None = None,
    turn: int = 0,
) -> list[str]:
    """Evaluate declarative triggers.json `subroutes` identically for stateless and session turns."""
    text = prompt or ""
    if AUTOMATED.search(text):
        return []
    active_skills = {m["skill"] for m in active_matches}
    matched_skills = {m["skill"] for m in (all_matches if all_matches is not None else active_matches)}
    state_cache: dict[str, bool] = {}
    out: list[str] = []
    for skill_name, cfg in triggers.items():
        subroutes = cfg.get("subroutes")
        if not isinstance(subroutes, list) or not subroutes:
            continue
        if _hits(cfg.get("exclude", []), text):
            continue
        base = _skill_base_dir(skill_name, cfg.get("_dir"), read_root)
        for sub in subroutes:
            if not isinstance(sub, dict):
                continue
            sub_id = str(sub.get("id") or "").strip()
            ref = str(sub.get("ref") or "").strip()
            if not sub_id or not ref:
                continue
            if sub.get("require_skill") and skill_name not in matched_skills:
                continue
            sub_excl = sub.get("exclude")
            if isinstance(sub_excl, list) and _hits(sub_excl, text):
                continue
            kws = sub.get("keywords")
            explicit_hit = bool(_hits(kws, text)) if isinstance(kws, list) else False
            st_name = str(sub.get("state_trigger") or "").strip()
            state_hit = False
            if st_name and st_name in _STATE_TRIGGERS and skill_name in active_skills:
                if st_name not in state_cache:
                    state_cache[st_name] = bool(_STATE_TRIGGERS[st_name][0](cwd))
                state_hit = state_cache[st_name]
            if not (explicit_hit or state_hit):
                continue
            if skill_turns is not None:
                raw_cd = sub.get("cooldown_turns", DEFAULT_SUBROUTE_COOLDOWN_TURNS)
                try:
                    cd = max(1, int(raw_cd))
                except (TypeError, ValueError):
                    cd = DEFAULT_SUBROUTE_COOLDOWN_TURNS
                cd_key = f"{skill_name}:{sub_id}"
                if (turn - int(skill_turns.get(cd_key, -100))) < cd:
                    continue
                skill_turns[cd_key] = turn
            rel_file, sep, frag = ref.partition("#")
            ref_path = str(base / rel_file).replace("\\", "/") + (f"#{frag}" if sep and frag else "")
            label = str(sub.get("label") or sub_id).strip()
            tag = _STATE_TRIGGERS[st_name][1] if (state_hit and not explicit_hit and st_name in _STATE_TRIGGERS) else label
            then_txt = str(sub.get("then") or "").strip()
            suffix = f" ({then_txt})" if then_txt else ""
            out.append(f"- {skill_name} ({tag}) — {ref_path}{suffix}")
    return out


def _compose_skill_text(
    prompt: str,
    triggers: dict[str, dict],
    matches: list[dict],
    cwd: str,
    read_root: Path | None = None,
    *,
    all_matches: list[dict] | None = None,
    skill_turns: dict[str, int] | None = None,
    turn: int = 0,
) -> str:
    skill_text = message(matches, read_root) if matches else ""
    sub_lines = evaluate_subroutes(
        prompt, triggers, matches, cwd, read_root, all_matches=all_matches, skill_turns=skill_turns, turn=turn
    )
    if sub_lines:
        sub_block = "\n".join(sub_lines)
        skill_text = f"{skill_text}\n{sub_block}".strip() if skill_text else sub_block
    return skill_text


def _turn_context(prompt: str, cwd: str, read_root: Path | None = None) -> str:
    try:
        triggers = load_triggers(roots_from_env())
        matches = route(prompt, triggers, cwd)
        skill_text = _compose_skill_text(prompt, triggers, matches, cwd, read_root)
    except Exception:
        skill_text = ""
    try:
        brief_text = _brief_builder()(prompt, cwd)
    except Exception:
        brief_text = ""
    return "\n\n".join(filter(None, (skill_text, brief_text)))


def _state_path() -> Path:
    return _srt._state_path(rds_profile.profile_id())


def _session_id(payload: dict) -> str:
    for key in ("conversationId", "conversation_id", "session_id", "sessionId", "transcriptPath", "transcript_path"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _format_peer_notice(peer_count: int) -> str:
    default_tpl = (
        "[Parallel Tab Active] {n} other session(s) active in this workspace within 15m; "
        "claim write scope via scripts/sessions.py claim <id> --task ... --scope <paths> and check local GPU."
    )
    tpl = rds_profile.profile_str("parallel_tab_notice", default_tpl)
    try:
        return tpl.format(n=peer_count)
    except (KeyError, ValueError):
        return default_tpl.format(n=peer_count)


def _workflow_update_paths() -> list[Path]:
    env_raw = os.environ.get("RDS_WORKFLOW_UPDATES")
    if env_raw is not None:
        return [
            Path(piece.strip()).expanduser().resolve()
            for piece in env_raw.split(os.pathsep)
            if piece.strip() and Path(piece.strip()).expanduser().is_file()
        ]
    paths: list[Path] = []
    if WORKFLOW_UPDATES_FILE.is_file():
        paths.append(WORKFLOW_UPDATES_FILE.resolve())
    for extra in rds_profile.workflow_updates_files():
        if extra not in paths:
            paths.append(extra)
    return paths


def _canonical_update_key(uid: str) -> str:
    return _WORKFLOW_LOCALE_ID_RE.sub(r"\1-", uid.strip().lower())


def _load_workflow_updates() -> list[dict[str, object]]:
    items: list[dict[str, object] | None] = []
    key_to_slot: dict[str, tuple[int, int]] = {}
    id_to_idx: dict[str, int] = {}
    for file_idx, path in enumerate(_workflow_update_paths()):
        try:
            lines = path.read_text(encoding="utf-8-sig").splitlines()
        except OSError:
            continue
        for raw in lines:
            raw = raw.strip()
            if not raw:
                continue
            try:
                obj = json.loads(raw)
            except ValueError:
                continue
            uid = str(obj.get("id") or "").strip()
            summary = str(obj.get("summary") or "").strip()
            if not uid or not summary:
                continue
            ckey = _canonical_update_key(uid)
            entry: dict[str, object] = {
                "id": uid,
                "date": str(obj.get("date") or "").strip(),
                "summary": summary,
                "skills": [str(s).strip() for s in (obj.get("skills") or []) if isinstance(s, str) and s.strip()],
                "projects": [str(p).strip() for p in (obj.get("projects") or []) if isinstance(p, str) and p.strip()],
            }
            for rep in [str(r).strip() for r in (obj.get("replaces") or []) if isinstance(r, str) and r.strip()]:
                for cand_idx in (id_to_idx.get(rep.lower()), key_to_slot.get(_canonical_update_key(rep), (-1, -1))[0]):
                    if cand_idx is not None and 0 <= cand_idx < len(items):
                        items[cand_idx] = None
            prev = key_to_slot.get(ckey)
            if prev is not None:
                prev_idx, prev_file_idx = prev
                if file_idx > prev_file_idx:
                    items[prev_idx] = entry
                    key_to_slot[ckey] = (prev_idx, file_idx)
                    id_to_idx[uid.lower()] = prev_idx
                continue
            idx = len(items)
            items.append(entry)
            key_to_slot[ckey] = (idx, file_idx)
            id_to_idx[uid.lower()] = idx
    return [item for item in items if item is not None]


def _project_identities(cwd: str) -> set[str]:
    names: set[str] = set()
    raw = (cwd or "").strip()
    if not raw:
        return names
    try:
        p = Path(raw).resolve()
    except OSError:
        p = Path(raw)
    if p.name:
        names.add(p.name.lower())
    for parent in (p, *p.parents):
        brief = parent / ".agents" / "brief.json"
        if brief.is_file():
            if parent.name:
                names.add(parent.name.lower())
            try:
                cfg = json.loads(brief.read_text(encoding="utf-8-sig"))
                proj = str(cfg.get("project") or "").strip()
                if proj:
                    names.add(proj.lower())
            except (OSError, ValueError):
                pass
            break
    return names


def _update_matches_project(update: dict[str, object], project_names: set[str]) -> bool:
    scoped = [str(p).strip().lower() for p in (update.get("projects") or []) if isinstance(p, str) and p.strip()]
    return (not scoped or "*" in scoped) or bool(project_names and any(p in project_names for p in scoped))


def _current_skill_shas(read_root: Path | None) -> dict[str, str]:
    base = read_root if (read_root is not None and read_root.is_dir()) else SOURCE_ROOT
    out: dict[str, str] = {}
    if not base.is_dir():
        return out
    try:
        for sdir in sorted(p for p in base.iterdir() if p.is_dir()):
            sf = sdir / "SKILL.md"
            if sf.is_file():
                out[sdir.name] = hashlib.sha256(sf.read_bytes().replace(b"\r\n", b"\n")).hexdigest()[:12]
    except OSError:
        pass
    return out


def _is_recent_update(date_str: str, now_ts: float, lookback_days: int = WORKFLOW_HOT_LOOKBACK_DAYS) -> bool:
    if not date_str:
        return True
    from datetime import datetime, timezone
    try:
        dt = datetime.strptime(date_str[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
        return (datetime.fromtimestamp(now_ts, tz=timezone.utc) - dt).total_seconds() <= (lookback_days + 1) * 86400
    except ValueError:
        return True


def _eval_workflow_hot_updates(
    rec: dict,
    *,
    is_fresh_baseline: bool,
    skill_turns: dict[str, int],
    read_root: Path | None,
    now_ts: float,
    cwd: str = "",
) -> str:
    project_names = _project_identities(cwd)
    updates = [u for u in _load_workflow_updates() if _update_matches_project(u, project_names)]
    cur_shas = _current_skill_shas(read_root)
    prev_ids_raw = rec.get("seen_workflow_ids")
    prev_seen = [str(x) for x in prev_ids_raw] if isinstance(prev_ids_raw, list) else []
    if is_fresh_baseline:
        rec["seen_workflow_ids"] = list(dict.fromkeys([*prev_seen, *(str(u["id"]) for u in updates)]))
        rec["seen_skill_shas"] = cur_shas
        return ""

    prev_shas = rec.get("seen_skill_shas") if isinstance(rec.get("seen_skill_shas"), dict) else {}
    if not isinstance(prev_ids_raw, list):
        recent = [u for u in updates if _is_recent_update(str(u.get("date") or ""), now_ts)]
        recent_ids = {str(u["id"]) for u in recent}
        old_ids = [str(u["id"]) for u in updates if str(u["id"]) not in recent_ids]
        unseen = recent[-3:]
        next_seen = list(dict.fromkeys([*prev_seen, *old_ids, *(str(u["id"]) for u in unseen)]))
    else:
        seen_keys = set(prev_seen) | {_canonical_update_key(x) for x in prev_seen}
        pending = [
            u for u in updates
            if str(u["id"]) not in seen_keys and _canonical_update_key(str(u["id"])) not in seen_keys
        ]
        unseen = pending[:WORKFLOW_HOT_MAX_ITEMS]
        next_seen = list(dict.fromkeys([*prev_seen, *(str(u["id"]) for u in unseen)]))

    changed_skills = [
        name for name, sha in cur_shas.items()
        if isinstance(prev_shas.get(name), str) and prev_shas.get(name) and prev_shas.get(name) != sha
    ]
    for u in unseen:
        for sname in u.get("skills") or []:
            skill_turns.pop(str(sname), None)
    for sname in changed_skills:
        skill_turns.pop(sname, None)

    rec["seen_workflow_ids"] = next_seen
    rec["seen_skill_shas"] = cur_shas
    if not unseen and not changed_skills:
        return ""

    header = rds_profile.profile_str("workflow_update_header", "[Workflow Update]")
    lines = [header]
    for u in unseen:
        d = f"{u['date']} " if u.get("date") else ""
        s_txt = str(u.get("summary") or "").strip()
        s_short = s_txt if len(s_txt) <= 160 else (s_txt[:157].rstrip() + "...")
        lines.append(f"- {d}[{u['id']}] {s_short}")
    base = read_root if (read_root is not None and read_root.is_dir()) else SOURCE_ROOT
    for sname in changed_skills:
        spath = str((base / sname / "SKILL.md").resolve()).replace("\\", "/")
        lines.append(f"- Skill updated (re-read before next use): {sname} — {spath}")
    return "\n".join(lines)


def _turn_context_for_session(
    prompt: str,
    cwd: str,
    read_root: Path | None = None,
    session_id: str = "",
    *,
    now: float | None = None,
    delta_header: str | None = None,
    checkpoint_offset: int | None = None,
    _preloaded_rec: dict | None = None,
) -> str:
    if delta_header is None:
        delta_header = rds_profile.profile_str("delta_header", "[Context Delta]")
    if not session_id:
        return _turn_context(prompt, cwd, read_root)
    if AUTOMATED.search(prompt or ""):
        return ""

    cur_now = time.time() if now is None else now
    state_file = _state_path()
    cwd_digest = _cwd_hash(cwd)
    prompt_sha = hashlib.sha256((prompt or "").strip().encode("utf-8")).hexdigest()[:16]
    try:
        triggers = load_triggers(roots_from_env())
        matches = route(prompt, triggers, cwd)
    except Exception:
        triggers, matches = {}, []

    prev_rec = _preloaded_rec if _preloaded_rec is not None else (_load_state(state_file, cur_now).get(session_id) or {})
    is_short_ack_hint = len((prompt or "").strip()) < SHORT_ACK_MAX_CHARS and not matches
    is_dup_wakeup_hint = (
        prompt_sha == prev_rec.get("last_prompt_sha")
        and (cur_now - _safe_float(prev_rec.get("last_seen_at"), 0.0)) < WAKEUP_DEDUP_SECS
    )
    prev_cp_hint = int(_safe_float(prev_rec.get("checkpoint_offset"), -1))
    will_compact = checkpoint_offset is not None and prev_cp_hint >= 0 and checkpoint_offset != prev_cp_hint
    prev_last_brief_at = _safe_float(prev_rec.get("last_brief_at"), 0.0)
    prev_last_brief_turn = int(_safe_float(prev_rec.get("last_brief_turn"), 0))
    prev_has_sections = isinstance(prev_rec.get("brief_sections"), dict) and bool(prev_rec.get("brief_sections"))
    need_full_hint = (
        will_compact
        or prev_last_brief_at == 0.0
        or not prev_has_sections
        or (
            checkpoint_offset is None
            and (
                (int(prev_rec.get("turn", 0)) + 1 - prev_last_brief_turn) >= BRIEF_COOLDOWN_TURNS
                or (cur_now - prev_last_brief_at) >= BRIEF_COOLDOWN_SECS
            )
        )
    )
    cur_brief_sig = _brief_source_mtime_sig(cwd)
    skip_brief_build = bool(
        not need_full_hint
        and cur_brief_sig
        and cur_brief_sig == prev_rec.get("brief_mtime_sig")
        and (is_short_ack_hint or is_dup_wakeup_hint)
    )

    if skip_brief_build:
        full_brief = ""
        static_sha, conflict_lines = "", []
        parsed_brief = None
    else:
        try:
            full_brief = _brief_builder()(prompt, cwd)
        except Exception:
            full_brief = ""
        if full_brief:
            bmod = _brief_module()
            parsed_brief = bmod.parse_sections(full_brief)
            static_sha, _, conflict_lines = bmod.extract_brief_fingerprint(parsed_brief)
        else:
            static_sha, conflict_lines = "", []
            parsed_brief = None

    def _mutate_turn(state: dict[str, dict]) -> tuple[bool, tuple[str, int]]:
        rec = dict(state.get(session_id) or {})
        compacted = False
        if checkpoint_offset is not None:
            prev_cp = int(_safe_float(rec.get("checkpoint_offset"), -1))
            if prev_cp >= 0 and checkpoint_offset != prev_cp:
                compacted = True
                rec.update(
                    last_brief_at=0.0,
                    brief_static_sha="",
                    brief_sections={},
                    skill_turns={},
                    seen_kb=[],
                    seen_decisions=[],
                    seen_feedback=[],
                    seen_conflicts=[],
                    seen_peers=[],
                    seen_workflow_ids=None,
                    seen_skill_shas={},
                    compact_warned_tokens=0,
                    last_prompt_sha="",
                )
            rec["checkpoint_offset"] = checkpoint_offset

        if prompt_sha == rec.get("last_prompt_sha") and (cur_now - _safe_float(rec.get("last_seen_at"), 0.0)) < WAKEUP_DEDUP_SECS:
            seen_conflicts = list(rec.get("seen_conflicts") or [])
            new_conflicts = [ln for ln in conflict_lines if ln not in seen_conflicts] if full_brief else []
            active_peers = _active_workspace_peers(state, session_id, cwd_digest, cur_now)
            prev_peers = list(rec.get("seen_peers") or [])
            new_peers = [p for p in active_peers if p not in prev_peers]
            dirty = (bool(full_brief) and conflict_lines != seen_conflicts) or active_peers != prev_peers
            if dirty:
                if full_brief:
                    rec["seen_conflicts"] = list(conflict_lines)
                rec["seen_peers"] = active_peers
                state[session_id] = rec
            notices = list(new_conflicts)
            if new_peers and not conflict_lines:
                notices.append(_format_peer_notice(len(new_peers)))
            return dirty, ("\n".join([delta_header, *notices]) if notices else "", len(new_peers))

        turn = int(rec.get("turn", 0)) + 1
        skill_turns = dict(rec.get("skill_turns") or {})
        hot_update_text = _eval_workflow_hot_updates(
            rec,
            is_fresh_baseline=(turn == 1 or compacted),
            skill_turns=skill_turns,
            read_root=read_root,
            now_ts=cur_now,
            cwd=cwd,
        )
        fresh_matches = [m for m in matches if (turn - int(skill_turns.get(m["skill"], -100))) >= SKILL_COOLDOWN_TURNS]
        for m in fresh_matches:
            skill_turns[m["skill"]] = turn
        skill_text = _compose_skill_text(
            prompt, triggers, fresh_matches, cwd, read_root, all_matches=matches, skill_turns=skill_turns, turn=turn
        )

        brief_text = ""
        if full_brief and parsed_brief is not None:
            last_brief_at = _safe_float(rec.get("last_brief_at"), 0.0)
            last_brief_turn = int(_safe_float(rec.get("last_brief_turn"), 0))
            force_full = last_brief_at == 0.0 or (
                checkpoint_offset is None
                and ((turn - last_brief_turn) >= BRIEF_COOLDOWN_TURNS or (cur_now - last_brief_at) >= BRIEF_COOLDOWN_SECS)
            )
            is_short_ack = len((prompt or "").strip()) < SHORT_ACK_MAX_CHARS and not fresh_matches
            brief_text, next_delta, emitted_full = _brief_module().apply_brief_delta(
                rec,
                full_brief,
                parsed=parsed_brief,
                force_full=force_full,
                delta_header=delta_header,
                is_short_ack=is_short_ack,
            )
            if emitted_full:
                rec["last_brief_at"] = cur_now
                rec["last_brief_turn"] = turn
            rec["brief_target_tag"] = next_delta["target_tag"]
            rec["brief_static_sha"] = static_sha
            rec["brief_sections"] = next_delta["sections"]
            rec["seen_kb"] = next_delta["seen_kb"]
            rec["seen_decisions"] = next_delta["seen_decisions"]
            rec["seen_feedback"] = next_delta["seen_feedback"]
            rec["seen_conflicts"] = next_delta["seen_conflicts"]

        active_peers = _active_workspace_peers(state, session_id, cwd_digest, cur_now)
        prev_peers = set(rec.get("seen_peers") or [])
        new_peers = [p for p in active_peers if p not in prev_peers]

        rec.update(
            turn=turn,
            cwd_hash=cwd_digest,
            human_active_at=cur_now,
            seen_peers=active_peers,
            last_prompt_sha=prompt_sha,
            last_seen_at=cur_now,
            skill_turns=skill_turns,
        )
        if cur_brief_sig:
            rec["brief_mtime_sig"] = cur_brief_sig
        state[session_id] = rec
        return True, ("\n\n".join(filter(None, (skill_text, brief_text, hot_update_text))), len(new_peers) if not conflict_lines else 0)

    lock_ok, turn_res = _with_state_lock(state_file, cur_now, _mutate_turn)
    if not lock_ok or turn_res is None:
        return _turn_context(prompt, cwd, read_root)
    base_text, new_peer_count = turn_res  # type: ignore[misc]
    peer_text = _format_peer_notice(new_peer_count) if (new_peer_count > 0 and not base_text.startswith(delta_header)) else ""
    return "\n\n".join(filter(None, (base_text, peer_text)))


def _compact_watermark_notice(session_id: str, active_tokens: int, prompt: str) -> tuple[str, str]:
    warn_limit = rds_profile.profile_int("compact_warn_tokens", DEFAULT_COMPACT_WARN_TOKENS)
    if warn_limit <= 0 or active_tokens < warn_limit or AUTOMATED.search(prompt or ""):
        return "", ""
    cur_now = time.time()
    if session_id:
        def _mutate_warn(state: dict[str, dict]) -> tuple[bool, bool]:
            rec = dict(state.get(session_id) or {})
            warned = int(_safe_float(rec.get("compact_warned_tokens"), 0))
            if warned > 0 and (active_tokens - warned) < COMPACT_RENOTIFY_DELTA_TOKENS:
                return False, False
            rec["compact_warned_tokens"] = active_tokens
            rec["last_seen_at"] = cur_now
            state[session_id] = rec
            return True, True

        lock_ok, should_emit = _with_state_lock(_state_path(), cur_now, _mutate_warn)
        if lock_ok and not should_emit:
            return "", ""
    active_k = max(1, round(active_tokens / 1000))
    limit_k = max(1, round(warn_limit / 1000))
    default_banner = (
        "> ⚡ **Context watermark (~{active_k}k tokens >= {limit_k}k)**: "
        "Start your next message with `/compact <current focus & next step>` "
        "to checkpoint history and continue in one turn (~75% lower per-step token burn)."
    )
    banner_tpl = rds_profile.profile_str("compact_user_banner", default_banner)
    try:
        user_md = banner_tpl.format(active_k=active_k, limit_k=limit_k)
    except (KeyError, ValueError):
        user_md = default_banner.format(active_k=active_k, limit_k=limit_k)
    agent_hint = (
        f"[Context Watermark ~{active_k}k >= {limit_k}k tokens] "
        "Keep command outputs tight, offload multi-file exploration/builds (>4 tool calls) to a built-in subagent "
        "so raw logs stay out of main history, and end your reply with a ready-to-copy `/compact <focus & next step>` command."
    )
    return agent_hint, user_md


def claude_hook(payload: dict) -> dict:
    text = _turn_context_for_session(str(payload.get("prompt", "")), str(payload.get("cwd") or ""), None, _session_id(payload))
    return {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": text}} if text else {}


def agy_hook(payload: dict) -> dict:
    if str(payload.get("invocationNum", "0")) not in ("0", ""):
        return {}  # once per user turn, on the first model call
    cwd = payload.get("cwd")
    paths = payload.get("workspacePaths")
    if not cwd and isinstance(paths, list) and paths:
        cwd = paths[0]
    try:
        read_root = AGY_ROOT if AGY_ROOT.is_dir() else None
    except OSError:
        read_root = None
    sid = _session_id(payload)
    prompt = str(payload.get("lastUserInput", ""))
    prev_cp = 0
    prev_prompt_sha = ""
    prev_rec: dict | None = None
    if sid:
        prev_rec = _load_state(_state_path(), time.time()).get(sid) or {}
        prev_cp = max(0, int(_safe_float(prev_rec.get("checkpoint_offset"), 0)))
        prev_prompt_sha = str(prev_rec.get("last_prompt_sha") or "")
    prompt_sha = hashlib.sha256(prompt.strip().encode("utf-8")).hexdigest()[:16] if prompt.strip() else ""
    is_new_prompt = bool(prev_prompt_sha and prompt_sha and prompt_sha != prev_prompt_sha)
    tpath = payload.get("transcriptPath") or payload.get("transcript_path")
    sliced = _read_active_transcript_slice(tpath, prev_checkpoint_offset=prev_cp)
    est = _estimate_tokens_from_slice(*sliced) if sliced is not None else None
    midrun_notice = ""
    if sliced is not None and _detect_midrun_from_slice(sliced[0], prompt, is_new_prompt=is_new_prompt):
        midrun_notice = rds_profile.profile_str("midrun_user_notice", DEFAULT_MIDRUN_USER_NOTICE, allow_empty=True)
    cp_offset = est[1] if est is not None else None
    text = _turn_context_for_session(
        prompt, str(cwd or ""), read_root, sid, checkpoint_offset=cp_offset, _preloaded_rec=prev_rec
    )
    agent_hint, user_md = _compact_watermark_notice(sid, est[0] if est is not None else 0, prompt)
    combined = "\n\n".join(filter(None, (midrun_notice, text, agent_hint)))
    if not combined and not user_md:
        return {}
    step: dict[str, object] = {"systemMessage": combined}
    if user_md:
        step["metadata"] = {"user_markdown": user_md}
    return {"injectSteps": [{"systemMessage": step}]}


def _decode_payload(raw: bytes) -> dict:
    """agy on Windows pipes hook stdin in the ANSI code page (GBK), Claude Code in UTF-8."""
    if not raw.strip():
        return {}
    for enc in ("utf-8-sig", "gbk"):
        try:
            return json.loads(raw.decode(enc))
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue
    return json.loads(raw.decode("utf-8", errors="replace"))


def main(argv: list[str] | None = None) -> int:
    raw_argv = sys.argv[1:] if argv is None else list(argv)
    filtered: list[str] = []
    i = 0
    while i < len(raw_argv):
        if raw_argv[i] == "--profile" and i + 1 < len(raw_argv):
            rds_profile.set_cli_profile(raw_argv[i + 1])
            i += 2
            continue
        if raw_argv[i].startswith("--profile="):
            rds_profile.set_cli_profile(raw_argv[i].split("=", 1)[1])
            i += 1
            continue
        filtered.append(raw_argv[i])
        i += 1
    argv = filtered
    mode = argv[0] if argv else "test"
    if mode == "test":
        triggers = load_triggers(roots_from_env())
        prompt = " ".join(argv[1:])
        print(_compose_skill_text(prompt, triggers, route(prompt, triggers), "") or "(no skill matched)")
        return 0
    try:
        payload = _decode_payload(sys.stdin.buffer.read())
        out = claude_hook(payload) if mode == "claude" else agy_hook(payload)
    except Exception:  # a router failure must never block the agent
        out = {}
    if out:
        sys.stdout.buffer.write(json.dumps(out, ensure_ascii=False).encode("utf-8"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
