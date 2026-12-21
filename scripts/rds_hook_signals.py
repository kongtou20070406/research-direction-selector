"""Stdlib-only single-source hook signal patterns shared by skill_router, experience_brief & rds_frontier_align."""

from __future__ import annotations

import re
import sys

sys.dont_write_bytecode = True

CONFIRM_TOK = (
    r"(?:选\s*[a-d]|[a-d]|ok(?:ay)?|yes|no|go|done|"
    r"继续(?:吧)?|好的?|行|可以|确认|收到|执行|"
    r"去做吧|开始吧|下一步|就这样|没问题|按这个来|按方案来|同意)"
)
CONFIRM_RE = re.compile(
    rf"{CONFIRM_TOK}(?:[\s,，、;；.!。！？~～]+{CONFIRM_TOK})*[\s,，、;；.!。！？~～]*",
    re.I,
)
COMPACT_RE = re.compile(r"^\s*/compact(?:\s|$)", re.I)
FRONTIER_CONTINUATION_RE = re.compile(
    r"^\s*(?:继续|下一步|(?:continue|next|proceed|go\s+on)\b)",
    re.I,
)
