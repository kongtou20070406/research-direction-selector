"""Stdlib-only single-source hook signal patterns shared by skill_router, experience_brief, rds_cold_read & rds_frontier_align."""

from __future__ import annotations

import re
import sys
from pathlib import Path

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

# Canonical 0-token cold-read tunnel-vision patterns (SSOT for rds_cold_read & skill_router fast-path)
PATCHWORK_RE = re.compile(
    r"(?:[3-9]\s*(?:项|条|个)(?:独立|并列)?(?:原创)?(?:学术)?发现|发现\s*[34]|4\s+independent\s+findings|patchwork)",
    re.I,
)
UNIFIED_WRAPPER_RE = re.compile(
    r"(?:大一统(?:算子|解法|框架)|unified\s+(?:operator|wrapper|framework)|ensemble\s+kalman|uki/eki|bundled\s+gradients)",
    re.I,
)
STACKING_RE = re.compile(
    r"(?:第二(?:互补)?骨干|再(?:加|叠)一个(?:门控|分支|模块|骨干)|256-?D\s*融合|second\s+backbone|stack\s+another\s+(?:gate|module|branch)|双流球面|球面切向门控)",
    re.I,
)
NEGATION_RE = re.compile(
    r"(?:\b(?:do\s+not|don't|never|avoid|without|not\s+to|stop|refuse\s+to)\b|不要|切勿|避免|不再|拒绝|别再?)",
    re.I,
)
UPSTREAM_SAT_RE = re.compile(
    r"(?:(?:auc|acc(?:uracy)?|f1|r\^?2|score|iou|sr|top-?1|precision|recall|上游|准确率|精度|成功率|胜率)[^\n]{0,24}0\.99\d*|100\.0%[^\n]{0,40}(?:卡|停|未过|随机|0\.[012]))",
    re.I,
)
HPARAM_NUM_RE = re.compile(r"\b(?:beta\d*|gamma|decay|momentum|ema|rho|alpha|eps(?:ilon)?)\s*=\s*0\.99\d*", re.I)
DOWNSTREAM_STUCK_RE = re.compile(
    r"(?:卡死|没过|离\s*\d+\s*目标|负增益|停滞|plateau|stuck|still\s+fails|bottleneck|失效)",
    re.I,
)


def text_has_cold_read_hint(text: str) -> bool:
    """Fast O(1)-slice pre-filter mirroring rds_cold_read.detect_tunnel_vision() traps."""
    if not text:
        return False
    return bool(
        PATCHWORK_RE.search(text)
        or UNIFIED_WRAPPER_RE.search(text)
        or STACKING_RE.search(text)
        or UPSTREAM_SAT_RE.search(text)
    )


def transcript_has_cold_read_hint(transcript_path: Path | None, *, max_bytes: int = 16_384) -> bool:
    """Check tail <=16 KB of a transcript file for any cold-read tunnel-vision trigger."""
    if transcript_path is None or not transcript_path.is_file():
        return False
    try:
        size = transcript_path.stat().st_size
        with transcript_path.open("rb") as fh:
            if size > max_bytes:
                fh.seek(size - max_bytes)
            tail = fh.read().decode("utf-8", errors="ignore")
    except OSError:
        return False
    return text_has_cold_read_hint(tail)
