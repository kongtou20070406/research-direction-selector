"""Attach the right skill to a turn without the user naming it (0 LLM tokens).

Each skill may keep a ``triggers.json`` beside its SKILL.md:

    {"keywords": [regex, ...], "paths": [regex on paths mentioned in the prompt or the cwd],
     "exclude": [regex], "must_read": ["SKILL.md", "references/x.md"], "then": "one extra instruction"}

``route(prompt, cwd)`` returns the matching skills. The hook adapters turn that into an instruction the
model sees before it starts: which skill applies, which files to read in full first (exempt from any
"read at most N uncertain files" budget), and the skill's ``then`` line.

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
import sys
import time
from functools import cache
from pathlib import Path

if __package__:
    from . import rds_profile
else:
    _SCRIPT_DIR = str(Path(__file__).resolve().parent)
    if _SCRIPT_DIR not in sys.path:
        sys.path.insert(0, _SCRIPT_DIR)
    import rds_profile

sys.dont_write_bytecode = True

SOURCE_ROOT = Path(__file__).resolve().parents[1] / "skills"
WORKFLOW_UPDATES_FILE = Path(__file__).resolve().parents[1] / "workflow_updates.jsonl"
WORKFLOW_HOT_LOOKBACK_DAYS = 3
WORKFLOW_HOT_MAX_ITEMS = 5
AGY_ROOT = Path.home() / ".gemini" / "config" / "skills"
SHARED_AGENTS_ROOT = Path.home() / ".agents" / "skills"
BRIEF_COOLDOWN_TURNS = 25
BRIEF_COOLDOWN_SECS = 21600.0
STATE_TTL_SECS = 86400.0
MAX_STATE_SESSIONS = 24
WAKEUP_DEDUP_SECS = 600.0
SKILL_COOLDOWN_TURNS = 12
SHORT_ACK_MAX_CHARS = 8
BASE_OVERHEAD_TOKENS = 25000
BYTES_PER_TOKEN = 3.8
DEFAULT_COMPACT_WARN_TOKENS = 250000
COMPACT_RENOTIFY_DELTA_TOKENS = 80000
PARALLEL_TAB_WINDOW_SECS = 900.0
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
_KB_LINE_RE = re.compile(r"^- [A-Z]+-\d+\b")
_OBJECTION_RE = re.compile(
    r"审稿人.{0,8}(?:说|质疑|认为|问|挑战)|如果审稿人|怎么回.{0,8}质疑|\brebuttal\b|"
    r"reviewer.{0,14}(?:say|argue|object|question)|\bR\d-C\d\b",
    re.I,
)
_REVISE_DESCAR_RE = re.compile(
    r"改稿|润色|顺一下|顺一遍|顺平|通读|打磨|定稿|封板|去补丁|补丁感|过度防御|审计腔|心虚|"
    r"挂\s*arxiv|投\s*arxiv|投稿前|准备提交|--no-sorry|freeze_review|"
    r"\b(?:polish|tighten|de-?scar|over-?defen\w*|camera[- ]ready|final\s+pass|read[- ]through)\b",
    re.I,
)
_HANDOFF_WHITEBOX_RE = re.compile(
    r"\bhandoff\b|交接提示词|接力提示词|对我不透明|黑箱|"
    r"(?:模型架构|模型结构).{0,24}(?:训练架构|训练流程|推理架构|推理流程)|"
    r"完整.{0,10}展示.{0,16}(?:方法|架构|流程)",
    re.I,
)


if __package__:
    from . import skill_router_transcript as _srt
else:
    import skill_router_transcript as _srt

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
    if not active_slice:
        return False
    if _srt._DEFAULT_WAKEUP_RE.search(prompt or "") or AUTOMATED.search(prompt or ""):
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
                ucontent = str(rec.get("content") or "")
                if _srt._DEFAULT_WAKEUP_RE.search(ucontent) or AUTOMATED.search(ucontent):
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
            msg_txt = str(_unwrap_tool_arg(args.get("text") or ""))
            if _COORD_DONE_POST_RE.search(msg_txt):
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


def detect_midrun_user_turn(transcript_path: str | Path | None, prompt: str = "", *, prev_checkpoint_offset: int = 0, is_new_prompt: bool = False) -> bool:
    sliced = _read_active_transcript_slice(transcript_path, prev_checkpoint_offset=prev_checkpoint_offset)
    if sliced is None:
        return False
    return _detect_midrun_from_slice(sliced[0], prompt, is_new_prompt=is_new_prompt)

def _is_dynamic_header(line: str) -> bool:
    decisions_label = rds_profile.profile_str("decisions_label", "研究者的决定")
    return line.startswith(("知识库（", "研究者的决定", "过往反馈", decisions_label)) or line.endswith("的决定")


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


def _hits(patterns: list[str], text: str) -> list[str]:
    hits = []
    for pat in patterns:
        try:
            m = re.search(pat, text, re.I)
        except re.error:
            continue
        if m:
            hits.append(m.group(0))
    return hits


_MANUSCRIPT_SKILLS = frozenset({"paper-write", "latex-typeset"})
_WORKFLOW_LOCALE_ID_RE = re.compile(r"^(\d{8})-(?:zh|en)-", re.I)

AUTOMATED = re.compile(
    r"<task-notification>|SYSTEM NOTIFICATION|<SYSTEM_MESSAGE>|<side-sessions-event>|<ci-monitor-event>|"
    r"\[Message\]\s+timestamp=|\[board\]\s+the latest message|^\s*\[(?:swarm|board)\](?:\s|$)|"
    r"^Error:\s+model output error:"
)


def route(prompt: str, triggers: dict[str, dict], cwd: str = "") -> list[dict]:
    text = prompt or ""
    if AUTOMATED.search(text):
        return []  # background-task and CI notices reach the hook too; they are not the user's request
    found = []
    for name, cfg in triggers.items():
        if _hits(cfg.get("exclude", []), text):
            continue
        kw = _hits(cfg.get("keywords", []), text)
        paths = _hits(cfg.get("paths", []), text + "\n" + cwd.replace("\\", "/"))
        if kw or paths:
            found.append({"skill": name, "hits": list(dict.fromkeys(kw + paths))[:4],
                          "must_read": cfg.get("must_read", ["SKILL.md"]), "then": cfg.get("then", ""),
                          "dir": cfg["_dir"]})
    found.sort(key=lambda r: -len(r["hits"]))
    return found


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
        use_shared = bool(read_root and not (read_root / m["skill"]).is_dir() and m["dir"].is_dir() and m["dir"].parent == SHARED_AGENTS_ROOT)
        base = m["dir"] if use_shared else ((read_root / m["skill"]) if read_root else m["dir"])
        file_list = [str(base / rel).replace("\\", "/") for rel in m["must_read"]]
        for extra in rds_profile.skill_extra_refs(m["skill"]):
            es = extra.as_posix()
            if es not in file_list:
                file_list.append(es)
        files = sep.join(file_list)
        copy_note = " (read-only copy; edit source in rds-v7/skills/ and run sync_skills.py)" if read_root else ""
        lines.append(f"- {m['skill']} — {verb}{files}.{copy_note} {m['then'] or ''}{hit_prefix}{hit_sep.join(m['hits'])}{hit_suffix}".rstrip())
    pure_manuscript = all(m.get("skill") in _MANUSCRIPT_SKILLS for m in matches)
    style_note = "" if pure_manuscript else rds_profile.profile_str("plain_style_note", PLAIN_STYLE_NOTE, allow_empty=True)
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


@cache
def _brief_delta_helpers():
    mod = _brief_module()
    return mod.parse_sections, mod.render_delta


def _brief_source_mtime_sig(cwd: str) -> str:
    """Fast (~0.3 ms) mtime/size fingerprint of a project's brief inputs without importing experience_brief."""
    raw = (cwd or "").strip()
    if not raw:
        return ""
    try:
        directory = Path(raw).resolve()
    except OSError:
        return ""
    cfg_path: Path | None = None
    for parent in (directory, *directory.parents):
        cand = parent / ".agents" / "brief.json"
        if cand.is_file():
            cfg_path = cand
            break
    if cfg_path is None:
        return ""
    root = cfg_path.parent.parent
    patches_dir = root / ".agents" / "patches"
    watched: list[Path] = [cfg_path, root / ".agents" / "sessions.json", patches_dir]
    if patches_dir.is_dir():
        try:
            watched.extend(
                sorted(
                    p for p in patches_dir.iterdir()
                    if p.is_file() and not p.name.startswith(".") and p.name.lower() != "readme.md"
                )
            )
        except OSError:
            pass
    try:
        cfg = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        cfg = {}
    if isinstance(cfg, dict):
        for key in ("status", "decisions", "focus"):
            sec = cfg.get(key)
            if isinstance(sec, dict):
                for subk in ("file", "program"):
                    val = sec.get(subk)
                    if isinstance(val, str) and val.strip():
                        p = Path(val.strip())
                        watched.append(p if p.is_absolute() else root / p)
        nb = cfg.get("notebook")
        if isinstance(nb, str) and nb.strip():
            p = Path(nb.strip())
            watched.append(p if p.is_absolute() else root / p)
        elif isinstance(nb, dict) and isinstance(nb.get("file"), str) and nb["file"].strip():
            p = Path(nb["file"].strip())
            watched.append(p if p.is_absolute() else root / p)
        elif nb is not False and (root / "NOTEBOOK.md").is_file():
            watched.append(root / "NOTEBOOK.md")
        for kp in cfg.get("knowledge") or []:
            if isinstance(kp, str) and kp.strip():
                p = Path(kp.strip())
                watched.append(p if p.is_absolute() else root / p)
        mdir = cfg.get("memory_dir")
        if isinstance(mdir, str) and mdir.strip():
            watched.append(root / mdir.strip())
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


def _revise_subroute_line(read_root: Path | None, *, from_state: bool = False) -> str:
    pw_base = (read_root / "paper-write") if read_root else (SOURCE_ROOT / "paper-write")
    rev_path = str(pw_base / "references" / "revision-and-descarring.md").replace("\\", "/")
    tag = "populated draft 1->N" if from_state else "revise & de-scar"
    return (
        f"- paper-write ({tag}) — {rev_path} "
        "(edit claims in place or consolidate protocol specs in Setup, extremes in Appendix, and limits in §7 "
        "instead of stapling disclaimer brackets; before full polish or --no-sorry freeze, run "
        "independent-reviewer + cold-reader research subagent cross-audit)."
    )


def _turn_context(prompt: str, cwd: str, read_root: Path | None = None) -> str:
    try:
        matches = route(prompt, load_triggers(roots_from_env()), cwd)
        skill_text = message(matches, read_root)
        explicit_revise = bool(_REVISE_DESCAR_RE.search(prompt or ""))
        state_revise = any(m["skill"] == "paper-write" for m in matches) and detect_populated_manuscript(cwd)
        if explicit_revise or state_revise:
            rev_line = _revise_subroute_line(read_root, from_state=state_revise and not explicit_revise)
            skill_text = f"{skill_text}\n{rev_line}".strip() if skill_text else rev_line
    except Exception:
        skill_text = ""
    try:
        brief_text = _brief_builder()(prompt, cwd)
    except Exception:
        brief_text = ""
    return "\n\n".join(filter(None, (skill_text, brief_text)))


def _state_path() -> Path:
    override = os.environ.get("SKILL_ROUTER_STATE", "").strip()
    if override:
        return Path(override)
    pid = rds_profile.profile_id()
    suffix = "" if pid == "public" else f"_{pid}"
    tmp_root = os.environ.get("TEMP") or os.environ.get("TMP") or os.environ.get("TMPDIR")
    if not tmp_root:
        import tempfile
        tmp_root = tempfile.gettempdir()
    return Path(tmp_root) / f"rds_skill_router_state{suffix}.json"


def _session_id(payload: dict) -> str:
    for key in ("conversationId", "conversation_id", "session_id", "sessionId", "transcriptPath", "transcript_path"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _safe_float(val: object, default: float = 0.0) -> float:
    try:
        return default if val is None else float(val)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


_HEAVY_BRIEF_KEYS = ("brief_sections", "seen_decisions", "seen_kb", "seen_feedback", "seen_conflicts")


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
    if not isinstance(data, dict):
        return {}
    return _prune_state(data, now)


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
    peers: list[str] = []
    for k, v in state.items():
        if k == session_id or not isinstance(v, dict) or v.get("cwd_hash") != cwd_digest:
            continue
        age = now - _safe_float(v.get("human_active_at"), -1e9)
        if 0.0 <= age <= PARALLEL_TAB_WINDOW_SECS:
            peers.append(_peer_tag(k))
    return sorted(set(peers))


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


def _workflow_update_paths() -> list[Path]:
    env_raw = os.environ.get("RDS_WORKFLOW_UPDATES")
    if env_raw is not None:
        out: list[Path] = []
        for piece in env_raw.split(os.pathsep):
            if piece.strip():
                cand = Path(piece.strip()).expanduser()
                if cand.is_file():
                    out.append(cand.resolve())
        return out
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
            replaces = [str(r).strip() for r in (obj.get("replaces") or []) if isinstance(r, str) and r.strip()]
            for rep in replaces:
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
    if not scoped or "*" in scoped:
        return True
    return bool(project_names and any(p in project_names for p in scoped))


def _current_skill_shas(read_root: Path | None) -> dict[str, str]:
    base = read_root if (read_root is not None and read_root.is_dir()) else SOURCE_ROOT
    out: dict[str, str] = {}
    if not base.is_dir():
        return out
    try:
        for sdir in sorted(p for p in base.iterdir() if p.is_dir()):
            sf = sdir / "SKILL.md"
            if sf.is_file():
                data = sf.read_bytes().replace(b"\r\n", b"\n")
                out[sdir.name] = hashlib.sha256(data).hexdigest()[:12]
    except OSError:
        pass
    return out


def _is_recent_update(date_str: str, now_ts: float, lookback_days: int = WORKFLOW_HOT_LOOKBACK_DAYS) -> bool:
    if not date_str:
        return True
    from datetime import datetime, timezone
    try:
        dt = datetime.strptime(date_str[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
        now_dt = datetime.fromtimestamp(now_ts, tz=timezone.utc)
        return (now_dt - dt).total_seconds() <= (lookback_days + 1) * 86400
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
    unseen: list[dict[str, object]] = []
    if not isinstance(prev_ids_raw, list):
        # Legacy active session created before hot-reload tracking: deliver recent entries once, skip ancient history.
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

    changed_skills: list[str] = []
    if prev_shas:
        for name, sha in cur_shas.items():
            old = prev_shas.get(name)
            if isinstance(old, str) and old and old != sha:
                changed_skills.append(name)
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


def _extract_dynamic_lines(brief_text: str) -> tuple[str, list[str], list[str]]:
    static_blocks: list[str] = []
    kb_lines: list[str] = []
    conflict_lines: list[str] = []
    for block in brief_text.split("\n\n"):
        lines = block.splitlines()
        if not lines:
            continue
        if _is_dynamic_header(lines[0]):
            if lines[0].startswith("知识库（"):
                for ln in lines[1:]:
                    if _KB_LINE_RE.match(ln):
                        kb_lines.append(ln)
            continue
        kept = []
        for ln in lines:
            if "⚠ CONFLICT:" in ln:
                conflict_lines.append(ln)
            else:
                kept.append(re.sub(r"\|\s*(?:just now|\d+[mh] ago)\s*\|", "| <age> |", ln))
        if kept:
            static_blocks.append("\n".join(kept))
    static_sha = hashlib.sha256("\n\n".join(static_blocks).encode("utf-8")).hexdigest()[:16]
    return static_sha, kb_lines, conflict_lines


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
        matches = route(prompt, load_triggers(roots_from_env()), cwd)
    except Exception:
        matches = []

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
        static_sha, kb_lines, conflict_lines = "", [], []
        parsed_brief = None
        render_delta = None
    else:
        try:
            full_brief = _brief_builder()(prompt, cwd)
        except Exception:
            full_brief = ""
        static_sha, kb_lines, conflict_lines = _extract_dynamic_lines(full_brief) if full_brief else ("", [], [])
        if full_brief:
            parse_sections, render_delta = _brief_delta_helpers()
            parsed_brief = parse_sections(full_brief)
        else:
            parsed_brief = None
            render_delta = None

    def _mutate_turn(state: dict[str, dict]) -> tuple[bool, tuple[str, int]]:
        rec = dict(state.get(session_id) or {})
        compacted = False
        if checkpoint_offset is not None:
            prev_cp = int(_safe_float(rec.get("checkpoint_offset"), -1))
            if prev_cp >= 0 and checkpoint_offset != prev_cp:
                compacted = True
                rec["last_brief_at"] = 0.0
                rec["brief_static_sha"] = ""
                rec["brief_sections"] = {}
                rec["skill_turns"] = {}
                rec["seen_kb"] = []
                rec["seen_decisions"] = []
                rec["seen_feedback"] = []
                rec["seen_conflicts"] = []
                rec["seen_peers"] = []
                rec["seen_workflow_ids"] = None
                rec["seen_skill_shas"] = {}
                rec["compact_warned_tokens"] = 0
                rec["last_prompt_sha"] = ""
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
        skill_text = message(fresh_matches, read_root) if fresh_matches else ""
        if _OBJECTION_RE.search(prompt or "") and (turn - int(skill_turns.get("paper-write:objection", -100))) >= 3:
            skill_turns["paper-write:objection"] = turn
            pw_base = (read_root / "paper-write") if read_root else (SOURCE_ROOT / "paper-write")
            reb_path = str(pw_base / "references" / "rebuttal.md").replace("\\", "/")
            obj_line = f"- paper-write (objection) — {reb_path}#hypothetical-or-real-objection (list full table column incl. higher-scoring baselines, test the assumed yardstick, narrow/delete overclaims without letting hostile critiques gut motivation/Abstract/Conclusion, and run a blind read-only reviewer check)."
            skill_text = f"{skill_text}\n{obj_line}".strip() if skill_text else obj_line
        explicit_revise = bool(_REVISE_DESCAR_RE.search(prompt or ""))
        state_revise = any(m["skill"] == "paper-write" for m in fresh_matches) and detect_populated_manuscript(cwd)
        if (explicit_revise or state_revise) and (turn - int(skill_turns.get("paper-write:revise", -100))) >= 3:
            skill_turns["paper-write:revise"] = turn
            rev_line = _revise_subroute_line(read_root, from_state=state_revise and not explicit_revise)
            skill_text = f"{skill_text}\n{rev_line}".strip() if skill_text else rev_line
        if _HANDOFF_WHITEBOX_RE.search(prompt or "") and (turn - int(skill_turns.get("research-gate:handoff", -100))) >= 3:
            skill_turns["research-gate:handoff"] = turn
            rg_base = (read_root / "research-gate") if read_root else (SOURCE_ROOT / "research-gate")
            ho_path = str(rg_base / "references" / "handoff-archive.md").replace("\\", "/")
            ho_line = f"- research-gate (white-box & handoff) — {ho_path}#session-handoff-and-white-box-walkthrough (present full Model + Training + Inference Mermaid diagram with tensor shapes/grad boundaries + plain walkthrough instead of incremental diffs alone, and emit a self-contained 5-part copy-paste handoff prompt)."
            skill_text = f"{skill_text}\n{ho_line}".strip() if skill_text else ho_line

        brief_text = ""
        if full_brief and parsed_brief is not None:
            first_brief_ln = full_brief.splitlines()[0]
            cur_target_tag = (
                first_brief_ln
                if first_brief_ln.startswith(("[工作区错位提示]", "[Workspace Mismatch]"))
                else "local"
            )
            target_switched = cur_target_tag != str(rec.get("brief_target_tag") or "local")
            last_brief_at = _safe_float(rec.get("last_brief_at"), 0.0)
            last_brief_turn = int(_safe_float(rec.get("last_brief_turn"), 0))
            has_sections = isinstance(rec.get("brief_sections"), dict) and bool(rec.get("brief_sections"))
            if checkpoint_offset is not None:
                need_full = last_brief_at == 0.0 or not has_sections or target_switched
            else:
                need_full = (
                    last_brief_at == 0.0
                    or not has_sections
                    or target_switched
                    or (turn - last_brief_turn) >= BRIEF_COOLDOWN_TURNS
                    or (cur_now - last_brief_at) >= BRIEF_COOLDOWN_SECS
                )
            rec["brief_target_tag"] = cur_target_tag
            if need_full:
                brief_text = full_brief
                rec["last_brief_at"] = cur_now
                rec["last_brief_turn"] = turn
                rec["brief_static_sha"] = static_sha
                rec["brief_sections"] = parsed_brief["sections"]
                rec["seen_kb"] = list(parsed_brief["kb"])
                rec["seen_decisions"] = list(parsed_brief["decisions"])
                rec["seen_feedback"] = list(parsed_brief["feedback"])
                rec["seen_conflicts"] = list(parsed_brief["conflicts"])
            else:
                is_short_ack = len((prompt or "").strip()) < SHORT_ACK_MAX_CHARS and not fresh_matches
                prev_delta_state = {
                    "sections": rec.get("brief_sections") or {},
                    "seen_kb": list(rec.get("seen_kb") or []),
                    "seen_decisions": list(rec.get("seen_decisions") or []),
                    "seen_feedback": list(rec.get("seen_feedback") or []),
                    "seen_conflicts": list(rec.get("seen_conflicts") or []),
                }
                brief_text, next_delta = render_delta(
                    prev_delta_state,
                    parsed_brief,
                    delta_header=delta_header,
                    is_short_ack=is_short_ack,
                )
                if brief_text and len(brief_text) >= len(full_brief):
                    brief_text = full_brief
                rec["brief_static_sha"] = static_sha
                rec["brief_sections"] = next_delta["sections"]
                rec["seen_kb"] = next_delta["seen_kb"]
                rec["seen_decisions"] = next_delta["seen_decisions"]
                rec["seen_feedback"] = next_delta["seen_feedback"]
                rec["seen_conflicts"] = next_delta["seen_conflicts"]

        active_peers = _active_workspace_peers(state, session_id, cwd_digest, cur_now)
        prev_peers = set(rec.get("seen_peers") or [])
        new_peers = [p for p in active_peers if p not in prev_peers]

        rec["turn"] = turn
        rec["cwd_hash"] = cwd_digest
        rec["human_active_at"] = cur_now
        rec["seen_peers"] = active_peers
        rec["last_prompt_sha"] = prompt_sha
        rec["last_seen_at"] = cur_now
        rec["skill_turns"] = skill_turns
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
        print(message(route(" ".join(argv[1:]), load_triggers(roots_from_env()))) or "(no skill matched)")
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
