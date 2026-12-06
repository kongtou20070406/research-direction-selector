"""O(1) tail transcript slicing, token-watermark estimation, wakeup patterns, and mid-run detection."""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path

BASE_OVERHEAD_TOKENS = 25000
BYTES_PER_TOKEN = 3.8
DEFAULT_COMPACT_WARN_TOKENS = 250000
BRIEF_COOLDOWN_SECS = 21600.0
STATE_TTL_SECS = 86400.0
MAX_STATE_SESSIONS = 24
PARALLEL_TAB_WINDOW_SECS = 900.0
_HEAVY_BRIEF_KEYS = ("brief_sections", "seen_decisions", "seen_kb", "seen_feedback", "seen_conflicts")
_TAIL_SCAN_BYTES = 4 * 1024 * 1024
_CHECKPOINT_RE = re.compile(rb'"type"\s*:\s*"CHECKPOINT"')
_SWARM_EVENT_RE = re.compile(
    rb'\\?"status\\?"\s*:\s*\\?"(added|killed)\\?"\s*,\s*\\?"name\\?"\s*:\s*\\?"([a-z0-9_-]+)\\?"'
)
_BG_START_RE = re.compile(rb'Tool is running as a background task with task id:\s*([^\s\\"]+)')
_BG_DONE_RE = re.compile(rb'(?:Task id \\?"([^\\"\s]+)\\?" finished|Killed task\s+([^\s\\"]+))')
_DEFAULT_WAKEUP_RE = re.compile(
    r"<task-notification>|SYSTEM NOTIFICATION|<SYSTEM_MESSAGE>|<side-sessions-event>|<ci-monitor-event>|"
    r"\[Message\]\s+timestamp=|\[board\]\s+the latest message|^\s*\[(?:swarm|board)\](?:\s|$)|"
    r"^Error:\s+model output error:"
)

_STANDING_SWARM_NAME_RE = re.compile(
    r"^(?:(?:swarm[_-])?(?:monitor|narrator)|stall[_-]?monitor)(?:-\d+)?$", re.I
)
_STANDING_SWARM_ROLE_RE = re.compile(
    r"(?:^|[\s(])(?:(?:swarm[_-])?(?:monitor|narrator)|stall[\s_-]+monitor)(?:-\d+)?(?:$|[\s)])", re.I
)
_SWARM_WORKER_ROLE_RE = re.compile(r"swarm\s+worker\s*\(\s*([a-z0-9_-]+)\s*\)", re.I)
_STANDING_SWARM_PROMPT_RE = re.compile(
    r"\b(?:stall\s+monitor|swarm_monitor|swarm_narrator)\b|"
    r"You\s+are\s+(?:this\s+swarm's\s+)?(?:stall\s+)?(?:monitor|narrator)(?:-\d+)?\b",
    re.I,
)
_QUOTED_SPAN_RE = re.compile(r"`[^`\r\n]*`|\"[^\"\r\n]*\"")
_COORD_DONE_POST_RE = re.compile(r"^\s*(?:@[A-Za-z0-9_-]+\s+)*\[done\](?:\s|:|$)", re.I)
_SUBAGENT_ID_RE = re.compile(r'"conversation(?:Id|_id)"\s*:\s*"([^"\s]+)"')
_MSG_SENDER_RE = re.compile(r"\bsender=([^\s]+)")
_SWARM_KILLED_INLINE_RE = re.compile(
    r'"name"\s*:\s*"([a-z0-9_-]+)"[^{}]{0,200}?"killed"\s*:\s*true|'
    r'"killed"\s*:\s*true[^{}]{0,200}?"name"\s*:\s*"([a-z0-9_-]+)"',
    re.I,
)
_BG_TASK_START_STR_RE = re.compile(r'Tool is running as a background task with task id:\s*([^\s"]+)')
_BG_TASK_DONE_STR_RE = re.compile(
    r'(?:Task id "?([^"\s]+)"? finished|Killed task\s+([^\s"]+)|Task "?([^"\s]+)"? cancelled)'
)
_NON_BLOCKING_TOOLS = frozenset({"update_steps", "update_focus"})
_MIDRUN_LINE_HINTS = (
    b'"PLANNER_RESPONSE"',
    b'"USER_INPUT"',
    b'"SYSTEM_MESSAGE"',
    b'"TOOL_CALL"',
    b"status",
    b"members",
    b"messages",
    b"subagent",
    b"background task",
    b"finished",
    b"Killed task",
    b"cancelled",
    b"killed",
)


def _is_nonneg_int(val: object) -> bool:
    return isinstance(val, int) and not isinstance(val, bool) and val >= 0


def _read_active_transcript_slice(
    transcript_path: str | Path | None,
    *,
    prev_checkpoint_offset: int = 0,
) -> tuple[bytes, int, int] | None:
    """Return (active_slice_bytes, active_total_bytes, last_checkpoint_byte_offset) in O(1) tail I/O."""
    if not transcript_path:
        return None
    p = Path(transcript_path)
    if not p.is_file():
        return None
    try:
        with p.open("rb") as f:
            size = f.seek(0, os.SEEK_END)
            start = max(0, size - _TAIL_SCAN_BYTES)
            f.seek(start)
            tail = f.read()
    except OSError:
        return None
    records_start = 0
    if start > 0:
        first_nl = tail.find(b"\n")
        records_start = len(tail) if first_nl == -1 else first_nl + 1
    complete_tail = tail[records_start:]
    last_m = None
    for m in _CHECKPOINT_RE.finditer(complete_tail):
        last_m = m
    if last_m is not None:
        nl = complete_tail.rfind(b"\n", 0, last_m.start())
        cp_in_complete = 0 if nl == -1 else nl + 1
        cp_offset = start + records_start + cp_in_complete
        active_slice = complete_tail[cp_in_complete:]
        active_bytes = max(0, size - cp_offset)
    elif start > 0 and 0 < prev_checkpoint_offset <= size and prev_checkpoint_offset < start + records_start:
        cp_offset = prev_checkpoint_offset
        active_slice = complete_tail
        active_bytes = max(0, size - cp_offset)
    else:
        cp_offset = 0
        active_slice = complete_tail
        active_bytes = size
    return active_slice, active_bytes, cp_offset


def _estimate_tokens_from_slice(active_slice: bytes, active_bytes: int, cp_offset: int) -> tuple[int, int]:
    pos = len(active_slice)
    for raw_line in reversed(active_slice.splitlines(keepends=True)):
        line_end = pos
        pos -= len(raw_line)
        if b'"PLANNER_RESPONSE"' not in raw_line or b'"input_tokens"' not in raw_line:
            continue
        try:
            rec_obj = json.loads(raw_line)
        except ValueError:
            continue
        if not isinstance(rec_obj, dict) or rec_obj.get("type") != "PLANNER_RESPONSE":
            continue
        if rec_obj.get("subagent_id") or rec_obj.get("parent_conversation_id"):
            continue
        inp = rec_obj.get("input_tokens")
        if _is_nonneg_int(inp):
            total = int(inp)  # type: ignore[arg-type]
            for extra_key in ("cache_read_tokens", "output_tokens"):
                val = rec_obj.get(extra_key)
                if _is_nonneg_int(val):
                    total += int(val)  # type: ignore[arg-type]
            trailing_bytes = max(0, len(active_slice) - line_end)
            return total + int(trailing_bytes / BYTES_PER_TOKEN), cp_offset
    return BASE_OVERHEAD_TOKENS + int(active_bytes / BYTES_PER_TOKEN), cp_offset


def estimate_active_context(
    transcript_path: str | Path | None,
    *,
    prev_checkpoint_offset: int = 0,
) -> tuple[int, int] | None:
    """Return (telemetry_backed_active_tokens, last_checkpoint_byte_offset) from transcript.jsonl in O(1) tail I/O."""
    sliced = _read_active_transcript_slice(transcript_path, prev_checkpoint_offset=prev_checkpoint_offset)
    if sliced is None:
        return None
    return _estimate_tokens_from_slice(*sliced)


def should_auto_compact(transcript_path: str | Path | None, limit_tokens: int = DEFAULT_COMPACT_WARN_TOKENS) -> bool:
    """Check whether active context since the last compaction checkpoint reached limit_tokens."""
    est = estimate_active_context(transcript_path)
    return bool(est is not None and limit_tokens > 0 and est[0] >= limit_tokens)


def _unwrap_tool_arg(val: object) -> object:
    if isinstance(val, str):
        s = val.strip()
        if len(s) >= 2 and s[0] == s[-1] and s[0] in ('"', "'"):
            try:
                return json.loads(s) if s[0] == '"' else s[1:-1]
            except ValueError:
                return s[1:-1]
        if s.startswith(("{", "[")):
            try:
                return json.loads(s)
            except ValueError:
                return s
    return val


def _is_standing_swarm_daemon(name: str = "", role: str = "", prompt_text: str = "") -> bool:
    clean_name = (name or "").strip()
    if clean_name:
        return bool(_STANDING_SWARM_NAME_RE.match(clean_name))
    clean_role = (role or "").strip()
    if clean_role:
        if _STANDING_SWARM_NAME_RE.match(clean_role) or _STANDING_SWARM_ROLE_RE.search(clean_role):
            return True
        worker_m = _SWARM_WORKER_ROLE_RE.search(clean_role)
        if worker_m:
            return bool(_STANDING_SWARM_NAME_RE.match(worker_m.group(1)))
    lead = _QUOTED_SPAN_RE.sub(" ", (prompt_text or "").lstrip()[:320])
    return bool(lead and _STANDING_SWARM_PROMPT_RE.search(lead))


def _extract_trailing_json_obj(text: str) -> dict | None:
    if "{" not in text or len(text) > 131072:
        return None
    for ln in reversed(text.splitlines()):
        s = ln.strip()
        if s.startswith("{") and s.endswith("}"):
            try:
                obj = json.loads(s)
                if isinstance(obj, dict):
                    return obj
            except ValueError:
                continue
    return None


def _detect_midrun_from_slice(active_slice: bytes, prompt: str = "", *, is_new_prompt: bool = False) -> bool:
    """Return True when an explicit user message arrived while non-daemon swarm/subagent/bg work was in flight."""
    if not active_slice or _DEFAULT_WAKEUP_RE.search(prompt or ""):
        return False
    lines = active_slice.splitlines()
    curr_user_idx: int | None = None
    trailing_system_wakeup = False
    for idx in range(len(lines) - 1, -1, -1):
        raw_line = lines[idx]
        if (
            b'"USER_INPUT"' not in raw_line
            and b'"PLANNER_RESPONSE"' not in raw_line
            and b'"SYSTEM_MESSAGE"' not in raw_line
        ):
            continue
        try:
            rec = json.loads(raw_line)
        except ValueError:
            continue
        if not isinstance(rec, dict):
            continue
        rtype = rec.get("type")
        if rtype == "USER_INPUT":
            if rec.get("source") == "USER_EXPLICIT":
                if _DEFAULT_WAKEUP_RE.search(str(rec.get("content") or "")):
                    return False
                curr_user_idx = idx
            break
        if rtype == "SYSTEM_MESSAGE":
            trailing_system_wakeup = True
            break
        if rtype == "PLANNER_RESPONSE" and not rec.get("subagent_id") and not rec.get("parent_conversation_id"):
            break

    if curr_user_idx is not None:
        before_end = curr_user_idx
    elif is_new_prompt and not trailing_system_wakeup:
        before_end = len(lines)
    else:
        return False

    prior_lines = lines[:before_end]
    if not prior_lines:
        return False

    live_workers: set[str] = set()
    open_subagents: list[str] = []
    subagent_started_idx: dict[str, int] = {}
    pending_subagent_daemons: list[bool] = []
    task_started_idx: dict[str, int] = {}
    finished_tasks: set[str] = set()
    prev_user_idx = 0
    last_planner_idx = -1
    last_planner_tools: list[dict] = []

    def _handle_tool_call(tc: dict, line_idx: int) -> None:
        tname = str(tc.get("name") or "")
        raw_args = _unwrap_tool_arg(tc.get("args") if "args" in tc else tc.get("arguments"))
        args = raw_args if isinstance(raw_args, dict) else {}
        if tname == "swarm":
            action = str(_unwrap_tool_arg(args.get("action") or "")).strip().lower()
            wname = str(_unwrap_tool_arg(args.get("name") or "")).strip()
            if action == "kill" and wname:
                live_workers.discard(wname)
        elif tname == "post_message":
            if _COORD_DONE_POST_RE.search(str(_unwrap_tool_arg(args.get("text") or ""))):
                live_workers.clear()
        elif tname == "invoke_subagent":
            s_name = str(_unwrap_tool_arg(args.get("Name") or args.get("name") or tc.get("subagent_name") or ""))
            s_role = str(_unwrap_tool_arg(args.get("Role") or args.get("role") or tc.get("role") or ""))
            s_prompt = str(_unwrap_tool_arg(args.get("Prompt") or args.get("prompt") or tc.get("prompt") or ""))
            is_daemon = _is_standing_swarm_daemon(s_name, s_role, s_prompt)
            pending_subagent_daemons.append(is_daemon)
            if not is_daemon:
                anon = f"__anon_sub_{line_idx}_{len(open_subagents)}"
                open_subagents.append(anon)
                subagent_started_idx[anon] = line_idx

    for idx, raw_line in enumerate(prior_lines):
        if not any(h in raw_line for h in _MIDRUN_LINE_HINTS):
            continue
        try:
            rec = json.loads(raw_line)
        except ValueError:
            continue
        if not isinstance(rec, dict):
            continue
        rtype = rec.get("type")

        if rtype == "USER_INPUT" and rec.get("source") == "USER_EXPLICIT":
            prev_user_idx = idx
            continue

        if rtype == "PLANNER_RESPONSE":
            if rec.get("subagent_id") or rec.get("parent_conversation_id"):
                continue
            last_planner_idx = idx
            tcs = rec.get("tool_calls")
            last_planner_tools = [tc for tc in tcs if isinstance(tc, dict)] if isinstance(tcs, list) else []
            for tc in last_planner_tools:
                _handle_tool_call(tc, idx)
            continue

        if rtype == "TOOL_CALL":
            _handle_tool_call(rec, idx)
            continue

        if rtype == "SYSTEM_MESSAGE":
            scontent = str(rec.get("content") or "")
            for dm in _BG_TASK_DONE_STR_RE.finditer(scontent):
                tid = dm.group(1) or dm.group(2) or dm.group(3)
                if tid:
                    finished_tasks.add(tid)
            sm = _MSG_SENDER_RE.search(scontent)
            if sm:
                sender_id = sm.group(1).strip()
                if sender_id in open_subagents:
                    open_subagents.remove(sender_id)
                elif sender_id != "system" and "/" not in sender_id:
                    anon_match = next((s for s in open_subagents if s.startswith("__anon_sub_")), None)
                    if anon_match is not None:
                        open_subagents.remove(anon_match)
            continue

        if rtype == "GENERIC":
            gcontent = str(rec.get("content") or "")
            if "Showing lines " in gcontent or "Partial read (" in gcontent:
                continue
            gstatus = str(rec.get("status") or "")
            if gstatus == "RUNNING" and "background task" in gcontent and "Task Description: Timer:" not in gcontent:
                for bm in _BG_TASK_START_STR_RE.finditer(gcontent):
                    task_started_idx[bm.group(1)] = idx
            if "finished" in gcontent or "Killed task" in gcontent or "cancelled" in gcontent:
                for dm in _BG_TASK_DONE_STR_RE.finditer(gcontent):
                    tid = dm.group(1) or dm.group(2) or dm.group(3)
                    if tid:
                        finished_tasks.add(tid)
            if "subagent" in gcontent or "conversationId" in gcontent or "conversation_id" in gcontent:
                cid_m = _SUBAGENT_ID_RE.search(gcontent)
                if cid_m and ("Created the following subagent" in gcontent or pending_subagent_daemons):
                    cid = cid_m.group(1)
                    is_daemon = pending_subagent_daemons.pop(0) if pending_subagent_daemons else False
                    if not is_daemon:
                        anon_slot = next((i for i, s in enumerate(open_subagents) if s.startswith("__anon_sub_")), None)
                        if anon_slot is not None:
                            old_anon = open_subagents[anon_slot]
                            open_subagents[anon_slot] = cid
                            subagent_started_idx[cid] = subagent_started_idx.pop(old_anon, idx)
                        elif cid not in open_subagents:
                            open_subagents.append(cid)
                            subagent_started_idx[cid] = idx
            elif gstatus == "ERROR" and pending_subagent_daemons:
                was_daemon = pending_subagent_daemons.pop(0)
                if not was_daemon:
                    anon_last = next((s for s in reversed(open_subagents) if s.startswith("__anon_sub_")), None)
                    if anon_last is not None:
                        open_subagents.remove(anon_last)

            jobj = _extract_trailing_json_obj(gcontent)
            if jobj is not None:
                jstatus = jobj.get("status")
                jname = jobj.get("name")
                if jstatus == "added":
                    if isinstance(jname, str) and jname and not _is_standing_swarm_daemon(jname):
                        live_workers.add(jname)
                    if isinstance(jobj.get("names"), list):
                        for wn in jobj["names"]:
                            if isinstance(wn, str) and wn and not _is_standing_swarm_daemon(wn):
                                live_workers.add(wn)
                elif jstatus == "killed" or jobj.get("killed") is True:
                    if isinstance(jname, str) and jname:
                        live_workers.discard(jname)
                    jcid = jobj.get("conversationId") or jobj.get("conversation_id")
                    if isinstance(jcid, str) and jcid in open_subagents:
                        open_subagents.remove(jcid)
                if isinstance(jobj.get("members"), list):
                    for mem in jobj["members"]:
                        if not isinstance(mem, dict):
                            continue
                        mname = str(mem.get("name") or "").strip()
                        mrole = str(mem.get("role") or "").strip()
                        if not mname or mrole == "coordinator" or _is_standing_swarm_daemon(mname, mrole):
                            live_workers.discard(mname)
                            continue
                        mstate = str(mem.get("state") or "").strip().lower()
                        if mem.get("killed") is True or mstate == "killed":
                            live_workers.discard(mname)
                        elif mstate in {"working", "waiting"}:
                            live_workers.add(mname)
                if isinstance(jobj.get("messages"), list):
                    for msg in jobj["messages"]:
                        if isinstance(msg, dict) and msg.get("agent") == "coordinator":
                            if _COORD_DONE_POST_RE.search(str(msg.get("text") or "")):
                                live_workers.clear()
            elif len(raw_line) <= 8192 and (b"status" in raw_line or b'"killed"' in raw_line):
                for m in _SWARM_EVENT_RE.finditer(raw_line):
                    op_b, wname_b = m.group(1), m.group(2)
                    wname_s = wname_b.decode("utf-8", errors="ignore")
                    if op_b == b"added":
                        if not _is_standing_swarm_daemon(wname_s):
                            live_workers.add(wname_s)
                    else:
                        live_workers.discard(wname_s)
                for km in _SWARM_KILLED_INLINE_RE.finditer(gcontent):
                    kw = km.group(1) or km.group(2)
                    if kw:
                        live_workers.discard(kw)

    if live_workers:
        return True
    if any(not s.startswith("__anon_sub_") or subagent_started_idx.get(s, -1) >= prev_user_idx for s in open_subagents):
        return True
    if any(s_idx >= prev_user_idx and tid not in finished_tasks for tid, s_idx in task_started_idx.items()):
        return True

    if last_planner_tools and last_planner_idx >= prev_user_idx:
        def _is_idle_closing_call(tc: dict) -> bool:
            tname = str(tc.get("name") or "")
            if tname in _NON_BLOCKING_TOOLS or tname == "swarm_wait":
                return True
            raw_args = _unwrap_tool_arg(tc.get("args") if "args" in tc else tc.get("arguments"))
            args = raw_args if isinstance(raw_args, dict) else {}
            if tname == "swarm" and str(_unwrap_tool_arg(args.get("action") or "")).strip().lower() == "kill":
                return True
            if tname == "post_message" and _COORD_DONE_POST_RE.search(str(_unwrap_tool_arg(args.get("text") or ""))):
                return True
            if tname == "invoke_subagent":
                s_name = str(_unwrap_tool_arg(args.get("Name") or args.get("name") or ""))
                s_role = str(_unwrap_tool_arg(args.get("Role") or args.get("role") or ""))
                s_prompt = str(_unwrap_tool_arg(args.get("Prompt") or args.get("prompt") or ""))
                return _is_standing_swarm_daemon(s_name, s_role, s_prompt)
            return False

        if not all(_is_idle_closing_call(tc) for tc in last_planner_tools):
            return True
    return False


def detect_midrun_user_turn(
    transcript_path: str | Path | None,
    prompt: str = "",
    *,
    prev_checkpoint_offset: int = 0,
    is_new_prompt: bool = False,
) -> bool:
    sliced = _read_active_transcript_slice(transcript_path, prev_checkpoint_offset=prev_checkpoint_offset)
    if sliced is None:
        return False
    return _detect_midrun_from_slice(sliced[0], prompt, is_new_prompt=is_new_prompt)


def _safe_float(val: object, default: float = 0.0) -> float:
    try:
        return default if val is None else float(val)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _state_path(profile_id: str) -> Path:
    override = os.environ.get("SKILL_ROUTER_STATE", "").strip()
    if override:
        return Path(override)
    suffix = "" if profile_id == "public" else f"_{profile_id}"
    tmp_root = os.environ.get("TEMP") or os.environ.get("TMP") or os.environ.get("TMPDIR")
    if not tmp_root:
        import tempfile
        tmp_root = tempfile.gettempdir()
    return Path(tmp_root) / f"rds_skill_router_state{suffix}.json"


def _prune_state(data: dict, now: float) -> dict[str, dict]:
    """Drop stale sessions, cap session count, and strip expired brief caches."""
    kept: list[tuple[float, str, dict]] = []
    for k, v in data.items():
        if not isinstance(v, dict):
            continue
        last_seen = _safe_float(v.get("last_seen_at"), 0.0)
        if now - last_seen >= STATE_TTL_SECS:
            continue
        rec = dict(v)
        last_brief = _safe_float(rec.get("last_brief_at"), 0.0)
        if last_brief > 0.0 and (now - last_brief) >= BRIEF_COOLDOWN_SECS:
            for hk in _HEAVY_BRIEF_KEYS:
                rec.pop(hk, None)
        kept.append((last_seen, str(k), rec))
    kept.sort(key=lambda item: item[0], reverse=True)
    return {k: rec for _, k, rec in kept[:MAX_STATE_SESSIONS]}


def _load_state(path: Path, now: float) -> dict[str, dict]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return _prune_state(data, now) if isinstance(data, dict) else {}


def _cwd_hash(cwd: str) -> str:
    raw = (cwd or "").strip()
    if not raw:
        return ""
    try:
        p = Path(raw).resolve()
    except OSError:
        p = Path(raw)
    norm = p.as_posix().rstrip("/")
    if os.name == "nt":
        norm = norm.lower()
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]


def _peer_tag(session_id: str) -> str:
    return hashlib.sha256(session_id.encode("utf-8")).hexdigest()[:12]


def _active_workspace_peers(state: dict[str, dict], session_id: str, cwd_digest: str, now: float) -> list[str]:
    if not cwd_digest or not session_id:
        return []
    peers = [
        _peer_tag(k)
        for k, v in state.items()
        if k != session_id
        and isinstance(v, dict)
        and v.get("cwd_hash") == cwd_digest
        and 0.0 <= (now - _safe_float(v.get("human_active_at"), -1e9)) <= PARALLEL_TAB_WINDOW_SECS
    ]
    return sorted(set(peers))


def _with_state_lock(path: Path, now: float, mutator) -> tuple[bool, object]:
    """Atomically load, mutate, and persist state under a single exclusive lock."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        lock = path.with_suffix(".lock")
        deadline = time.monotonic() + 1.0
        acquired = False
        while True:
            try:
                fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.close(fd)
                acquired = True
                break
            except FileExistsError:
                try:
                    if time.time() - lock.stat().st_mtime > 60.0:
                        lock.unlink(missing_ok=True)
                        continue
                except OSError:
                    pass
                if time.monotonic() >= deadline:
                    return False, None
                time.sleep(0.01)
        try:
            state = _load_state(path, now)
            dirty, result = mutator(state)
            if not dirty:
                return True, result
            pruned = _prune_state(state, now)
            tmp = path.parent / f".router.{os.getpid()}.{time.time_ns()}.tmp"
            tmp.write_text(json.dumps(pruned, ensure_ascii=False), encoding="utf-8")
            for attempt in range(4):
                try:
                    os.replace(tmp, path)
                    return True, result
                except PermissionError:
                    if attempt == 3:
                        break
                    time.sleep(0.015)
            if tmp.exists():
                tmp.unlink()
        finally:
            if acquired:
                lock.unlink(missing_ok=True)
    except OSError:
        pass
    return False, None
