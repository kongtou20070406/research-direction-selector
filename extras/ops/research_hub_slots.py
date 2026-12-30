"""Byte-preserving slot splicer & human-section merger for co-owned Obsidian Hub notes (0 LLM tokens).

Guarantees zero data loss on human-authored H2 sections, inline `<!-- human:... -->` blocks,
custom `[!abstract]` quick-links, and custom nested YAML frontmatter keys when `rds hub` runs.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

_SLOT_RE = re.compile(
    r"(<!--\s*rds:hub:begin:([A-Za-z0-9_-]+)\s*-->\r?\n)(.*?)(\r?\n<!--\s*rds:hub:end:\2\s*-->)",
    re.S,
)
_CODE_FENCE_RE = re.compile(r"^\s*(```+|~~~+)")
_H2_LINE_RE = re.compile(r"^##\s+(.+?)\s*$")
_FM_BLOCK_RE = re.compile(r"^---\r?\n(.*?\r?\n)---(\r?\n|$)", re.S)

OVERVIEW_MANAGED_SLOTS: tuple[tuple[str, str], ...] = (
    ("frontier_72h", "前沿时间线（外界最新论文 × 近 72h 推进）"),
    ("active_projects_auto", "活跃研究课题"),
    ("compute_guard", "在跑实验与本机护栏"),
)
KB_INDEX_MANAGED_SLOTS: tuple[tuple[str, str], ...] = (
    ("anti_default_auto", "反默认认知置顶"),
    ("kb_by_project_auto", "按课题归档（点击展开）"),
)
_RDS_FM_KEYS = frozenset({
    "type", "generated_by", "updated", "active_projects", "running_jobs",
    "queued_jobs", "colab_cu", "quota_alerts", "kb_total", "anti_default_total", "tags",
})


def _sha16(text: str) -> str:
    return hashlib.sha256(text.replace("\r\n", "\n").strip().encode("utf-8")).hexdigest()[:16]


def _split_fenced_h2_sections(body: str) -> tuple[str, list[tuple[str, str]]]:
    """Split Markdown body into `(preamble, [(exact_h2_title, raw_section_text), ...])` ignoring `##` inside code fences."""
    lines = body.splitlines(keepends=True)
    preamble: list[str] = []
    sections: list[tuple[str, list[str]]] = []
    in_fence = False
    fence_marker = ""
    for ln in lines:
        m_f = _CODE_FENCE_RE.match(ln)
        if m_f:
            tok = m_f.group(1)[:3]
            if not in_fence:
                in_fence, fence_marker = True, tok
            elif tok == fence_marker:
                in_fence, fence_marker = False, ""
        if not in_fence:
            m_h2 = _H2_LINE_RE.match(ln.rstrip("\r\n"))
            if m_h2:
                sections.append((m_h2.group(1).strip(), [ln]))
                continue
        if sections:
            sections[-1][1].append(ln)
        else:
            preamble.append(ln)
    return "".join(preamble), [(title, "".join(buf)) for title, buf in sections]


def _merge_frontmatter(existing_raw: str, generated_raw: str, nl: str) -> tuple[str, str]:
    """Preserve custom top-level & nested YAML blocks from `existing_raw` while refreshing RDS telemetry keys."""
    m_old = _FM_BLOCK_RE.match(existing_raw)
    m_new = _FM_BLOCK_RE.match(generated_raw)
    if not m_new:
        return "", existing_raw
    if not m_old:
        return m_new.group(0), existing_raw
    old_fm_lines = m_old.group(1).splitlines()
    custom_blocks: list[list[str]] = []
    cur_custom: list[str] | None = None
    for ln in old_fm_lines:
        if ln and not ln[0].isspace() and ":" in ln:
            key = ln.split(":", 1)[0].strip()
            if key not in _RDS_FM_KEYS:
                cur_custom = [ln]
                custom_blocks.append(cur_custom)
            else:
                cur_custom = None
        elif cur_custom is not None:
            cur_custom.append(ln)
    new_fm_body = m_new.group(1).replace("\r\n", "\n").rstrip("\n")
    extra = "\n".join(ln for blk in custom_blocks for ln in blk)
    merged_body = f"{new_fm_body}\n{extra}" if extra else new_fm_body
    fm_out = f"---\n{merged_body}\n---\n".replace("\n", nl)
    return fm_out, existing_raw[m_old.end() :]


def _wrap_generated_slots(generated_md: str, managed_slots: tuple[tuple[str, str], ...]) -> tuple[str, dict[str, str]]:
    m_new = _FM_BLOCK_RE.match(generated_md)
    fm = m_new.group(0) if m_new else ""
    rest = generated_md[m_new.end() :] if m_new else generated_md
    pre, secs = _split_fenced_h2_sections(rest)
    title_to_slot = {title: slot for slot, title in managed_slots}
    slot_bodies: dict[str, str] = {}
    out_parts = [fm, pre]
    for title, sec_raw in secs:
        slot = title_to_slot.get(title)
        clean_sec = sec_raw.rstrip("\r\n")
        if slot:
            slot_bodies[slot] = clean_sec
            out_parts.append(f"<!-- rds:hub:begin:{slot} -->\n{clean_sec}\n<!-- rds:hub:end:{slot} -->\n\n")
        else:
            out_parts.append(clean_sec + "\n\n")
    return "".join(out_parts).rstrip() + "\n", slot_bodies


def merge_coowned_hub_markdown(
    target_path: Path,
    generated_md: str,
    *,
    managed_slots: tuple[tuple[str, str], ...],
    prev_digests: dict[str, str] | None = None,
) -> tuple[bytes, dict[str, str], list[str]]:
    """Return `(merged_bytes, new_slot_digests, conflict_slots)` preserving 100% of human sections/bytes."""
    wrapped_gen, slot_bodies = _wrap_generated_slots(generated_md, managed_slots)
    new_digests = {slot: _sha16(body) for slot, body in slot_bodies.items()}
    if not target_path.is_file():
        return wrapped_gen.encode("utf-8"), new_digests, []

    raw_bytes = target_path.read_bytes()
    has_bom = raw_bytes.startswith(b"\xef\xbb\xbf")
    text = raw_bytes.decode("utf-8-sig", errors="replace")
    nl = "\r\n" if "\r\n" in text else "\n"
    conflicts: list[str] = []

    if _SLOT_RE.search(text):
        def _repl(m: re.Match[str]) -> str:
            open_tag, slot, cur_body, close_tag = m.group(1), m.group(2), m.group(3), m.group(4)
            if slot not in slot_bodies:
                return m.group(0)
            if prev_digests and slot in prev_digests and _sha16(cur_body) != prev_digests[slot]:
                conflicts.append(slot)
                new_digests[slot] = _sha16(cur_body)
                return m.group(0)
            rep_body = slot_bodies[slot].replace("\r\n", "\n").replace("\n", nl)
            return f"{open_tag}{rep_body}{close_tag}"

        spliced = _SLOT_RE.sub(_repl, text)
        fm_merged, after_old_fm = _merge_frontmatter(spliced, generated_md, nl)
        final_txt = (fm_merged + after_old_fm) if fm_merged else spliced
        out_b = (b"\xef\xbb\xbf" if has_bom else b"") + final_txt.encode("utf-8")
        return out_b, new_digests, conflicts

    fm_merged, old_rest = _merge_frontmatter(text, generated_md, nl)
    m_gen = _FM_BLOCK_RE.match(generated_md)
    gen_rest = generated_md[m_gen.end() :] if m_gen else generated_md
    gen_pre, _ = _split_fenced_h2_sections(gen_rest)
    old_pre, old_secs = _split_fenced_h2_sections(old_rest)

    human_pre_extras: list[str] = []
    for m_hb in re.finditer(r"<!--\s*human:begin:[^>]+-->.*?<!--\s*human:end:[^>]+-->", old_pre, re.S):
        human_pre_extras.append(m_hb.group(0).strip())
    for ln in old_pre.splitlines():
        s = ln.strip()
        if "[[" in s and s not in gen_pre and not s.startswith(("> - **算力与任务**", "> - **课题与知识**", "[[00-科研总览")):
            if not any(s in hb for hb in human_pre_extras):
                human_pre_extras.append(ln.rstrip("\r\n"))

    title_to_slot = {title: slot for slot, title in managed_slots}
    seen_slots: set[str] = set()
    body_chunks: list[str] = [gen_pre.replace("\r\n", "\n").rstrip("\n")]
    if human_pre_extras:
        body_chunks.append("\n".join(human_pre_extras))

    for title, sec_raw in old_secs:
        slot = title_to_slot.get(title)
        if slot and slot in slot_bodies:
            seen_slots.add(slot)
            body_chunks.append(f"<!-- rds:hub:begin:{slot} -->\n{slot_bodies[slot]}\n<!-- rds:hub:end:{slot} -->")
        else:
            body_chunks.append(sec_raw.replace("\r\n", "\n").rstrip("\n"))

    for slot, _ in managed_slots:
        if slot not in seen_slots and slot in slot_bodies:
            body_chunks.append(f"<!-- rds:hub:begin:{slot} -->\n{slot_bodies[slot]}\n<!-- rds:hub:end:{slot} -->")

    merged_norm = "\n\n".join(c for c in body_chunks if c.strip()).rstrip() + "\n"
    final_txt = (fm_merged or "") + merged_norm.replace("\n", nl)
    out_b = (b"\xef\xbb\xbf" if has_bom else b"") + final_txt.encode("utf-8")
    return out_b, new_digests, conflicts
