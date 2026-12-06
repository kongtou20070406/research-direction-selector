"""O(1) tail transcript slicing, token-watermark estimation, and wakeup patterns for skill_router."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

BASE_OVERHEAD_TOKENS = 25000
BYTES_PER_TOKEN = 3.8
DEFAULT_COMPACT_WARN_TOKENS = 250000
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
