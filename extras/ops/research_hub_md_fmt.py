"""Obsidian-safe Markdown formatting, sanitization, clipping, and knowledge parsing helpers for RDS."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

_CODE_OR_MATH_RE = re.compile(r"(`[^`\n]+`|\$\$[\s\S]*?\$\$|\$(?!\s)[^$\n]+?(?<!\s)\$)")
_ATOM_RE = re.compile(r"(`[^`\n]+`|\$(?!\s)[^$\n]+?(?<!\s)\$|\*\*[^*\n]+\*\*|\[\[[^\]]+\]\]|\[[^\]]+\]\([^)]+\))")
_HTML_COMMENT_RE = re.compile(r"<!--[\s\S]*?-->")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
_WIN_PATH_RE = re.compile(r"[A-Za-z]:[/\\][^\s,，；;、）)】`]+")
_GENERIC_FILENAMES = frozenset({"readme.md", "survey.md", "scaling_results.json", "results.json", "summary.md", "panel_summary.md"})
_PATH_SECTION_RE = re.compile(r"入口|路径|交付|Artifacts|禁区|护栏", re.I)
_NUMBERED_SUBITEM_RE = re.compile(r"(?:^|[；;：:]\s*)\(([1-9a-f])\)\s+")


def short_path_label(raw_path: str) -> str:
    """Shorten a long local filesystem path into a clean Obsidian-friendly filename/parent label."""
    cleaned = raw_path.strip().strip("`'\"").replace("\\", "/").rstrip("/")
    parts = [p for p in cleaned.split("/") if p]
    if not parts:
        return raw_path.strip()
    base = parts[-1]
    if base.lower() in _GENERIC_FILENAMES and len(parts) >= 2:
        return f"{parts[-2]}/{base}"
    return base


def shorten_abs_paths(text: str) -> str:
    """Replace verbose local drive paths (`D:/.../file`) with compact parent/filename labels."""
    def _repl(m: re.Match) -> str:
        raw = m.group(0)
        trail = ""
        while raw and raw[-1] in ".,;:)）】。，；":
            trail = raw[-1] + trail
            raw = raw[:-1]
        return short_path_label(raw) + trail

    return _WIN_PATH_RE.sub(_repl, text)


def format_evidence_chip(ev: str) -> str:
    """Format one evidence reference into a clean clickable link or short inline-code chip."""
    s = str(ev or "").strip()
    if not s:
        return ""
    m_ax = re.match(r"https?://arxiv\.org/(?:abs|pdf)/([^\s/?#]+)", s, re.I)
    if m_ax:
        return f"[arXiv:{m_ax.group(1).removesuffix('.pdf')}]({s})"
    m_or = re.match(r"https?://openreview\.net/forum\?id=([A-Za-z0-9_-]+)", s, re.I)
    if m_or:
        return f"[OpenReview:{m_or.group(1)}]({s})"
    if s.startswith(("http://", "https://")):
        return f"[link]({s})"
    if "/" in s or "\\" in s:
        return f"`{short_path_label(s)}`"
    return f"`{s}`"


def sanitize_markdown_links(text: str) -> str:
    """Convert repo-relative `[label](src/foo.py)` links into clean inline code so Vault has 0 broken links."""
    def _repl(m: re.Match) -> str:
        label, href = m.group(1).strip(), m.group(2).strip()
        if href.startswith(("http://", "https://", "file://", "#")):
            return m.group(0)
        base = short_path_label(href)
        if label.strip("`") in (base, href):
            return f"`{base}`"
        return f"{label}（`{base}`）"

    return _MD_LINK_RE.sub(_repl, text)


def _wrap_bare_math_tokens(seg: str) -> str:
    """Protect bare TeX-like formulas (`h_{t+1}=F_theta(h_t; E)`, `||h_{t+1}-h_t||`) from italic misfires."""
    seg = re.sub(
        r"(?<![`$\w])((?:\|\|)?[A-Za-zλρσθ][A-Za-z0-9_^{}()+\-\s=;,]*_\{[^}\n]+\}[A-Za-z0-9_^{}()+\-\s=;,|]*)",
        lambda m: f"`{m.group(1).strip()}`",
        seg,
    )
    seg = re.sub(r"(\d)--(\d)", r"\1–\2", seg)
    seg = re.sub(r"(?<![0-9A-Za-z_])(\d+)\^2(?![0-9A-Za-z_])", r"\1²", seg)
    return seg


def escape_obsidian_inline(text: Any) -> str:
    """Escape bare `<`, stray currency `$`, and clean arrows outside inline code / paired math."""
    raw = str(text or "")
    parts = _CODE_OR_MATH_RE.split(raw)
    for i in range(0, len(parts), 2):
        seg = _wrap_bare_math_tokens(parts[i])
        seg = seg.replace("<=", "≤").replace(">=", "≥")
        seg = seg.replace(" -> ", " → ").replace("->", "→")
        seg = seg.replace("<", "&lt;")
        seg = re.sub(r"(?<!\\)\$", r"\\$", seg)
        parts[i] = seg
    return "".join(parts)


def _trim_dangling_parens(text: str) -> str:
    """Remove any trailing unclosed `(` or `（` fragment left behind after truncation."""
    res = text
    for op, cl in (("（", "）"), ("(", ")")):
        if res.count(op) > res.count(cl):
            idx = res.rfind(op)
            if idx > 8:
                res = res[:idx]
    return res.rstrip(" ,，；;:：([（·-")


def safe_clip(text: str, limit: int) -> str:
    """Clip Markdown text at a natural boundary without splitting inline code, math, bold, links, or parens."""
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(s) <= limit:
        return s
    out: list[str] = []
    cur_len = 0
    for tok in _ATOM_RE.split(s):
        if not tok:
            continue
        is_atom = bool(_ATOM_RE.fullmatch(tok))
        if cur_len + len(tok) <= limit:
            out.append(tok)
            cur_len += len(tok)
            continue
        if is_atom:
            break
        rem = limit - cur_len
        if rem > 10:
            chunk = tok[:rem]
            for sep in ("。", "；", ". ", "，", ", ", " "):
                pos = chunk.rfind(sep)
                if pos >= max(6, rem // 2):
                    chunk = chunk[: pos + (1 if sep in ("。", "；") else 0)]
                    break
            out.append(chunk)
        break
    res = _trim_dangling_parens("".join(out))
    if not res:
        res = s[: max(1, limit - 1)].rstrip()
    return res + "…" if len(res) < len(s) else res


def esc_cell(text: Any, limit: int = 80) -> str:
    return safe_clip(escape_obsidian_inline(text), limit).replace("|", "\\|")


def first_complete_clause(text: str, max_len: int = 210) -> str:
    """Return the first complete top-level sentence/clause (ignoring separators inside parens)."""
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(s) <= max_len:
        return s.rstrip(" ；;")
    # Scan top-level (depth == 0) sentence boundaries so we never split inside `（...；...）`
    depth = 0
    best_semi = -1
    for i, ch in enumerate(s[: max_len + 1]):
        if ch in "（(":
            depth += 1
        elif ch in "）)":
            depth = max(0, depth - 1)
        elif depth == 0 and i >= 18:
            if ch == "。":
                return s[: i + 1].strip()
            if ch == "." and (i + 1 >= len(s) or s[i + 1] == " "):
                return s[: i + 1].strip()
            if ch == "；" and best_semi == -1:
                best_semi = i
    if best_semi >= 18:
        return s[:best_semi].rstrip(" ；;，,").strip()
    return safe_clip(s, max_len)


def split_numbered_clauses(text: str) -> tuple[str, list[str]]:
    """Split dense multi-point prose `(1) ...; (2) ...` or `(a) ...; (b) ...` into (lead, subitems)."""
    s = str(text or "").strip()
    if len(s) < 160:
        return s, []
    matches = list(_NUMBERED_SUBITEM_RE.finditer(s))
    if len(matches) < 2:
        return s, []
    lead = s[: matches[0].start()].strip(" ：:；;-")
    items: list[str] = []
    for idx, m in enumerate(matches):
        start = m.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(s)
        chunk = s[start:end].strip(" ；;。")
        if chunk:
            items.append(f"({m.group(1)}) {chunk}")
    return lead, items


def clean_notebook_line(line: str) -> str:
    """Clean one NOTEBOOK.md bullet into Vault-safe, non-overflowing Markdown."""
    s = re.sub(r"^[-*+]\s+", "", line.strip())
    s = re.sub(r"^\d+[.)]\s+", "", s).strip()
    s = sanitize_markdown_links(s)
    s = re.sub(r"`([^`\n]{48,})`", lambda m: "`" + re.sub(r",(?!\s)", ", ", m.group(1)) + "`", s)
    s = shorten_abs_paths(s)
    return s.strip()


def extract_goal_line(root: Path) -> str:
    """Extract the first real substantive goal statement from GOAL.md (skipping headings & quote banners)."""
    gp = root / "GOAL.md"
    if not gp.is_file():
        return ""
    raw_txt = _HTML_COMMENT_RE.sub("", gp.read_text(encoding="utf-8-sig", errors="replace"))
    for raw in raw_txt.splitlines():
        s = raw.strip()
        if not s or s.startswith(("#", ">", "---", "|", "$$")):
            continue
        cleaned = re.sub(r"^(?:[-*+]|\d+[.)])\s+", "", s).strip()
        if len(cleaned) >= 12:
            return safe_clip(sanitize_markdown_links(cleaned), 180)
    return ""


def extract_notebook_sections(root: Path | None, *, max_items_per_sec: int = 6, max_total: int = 12) -> list[dict[str, Any]]:
    """Extract cleanly grouped, Vault-safe sections from NOTEBOOK.md / BELIEFS.md without mid-sentence cuts."""
    if not root or not root.is_dir():
        return []
    for fname in ("NOTEBOOK.md", "BELIEFS.md"):
        fp = root / fname
        if not fp.is_file():
            continue
        raw_txt = _HTML_COMMENT_RE.sub("", fp.read_text(encoding="utf-8-sig", errors="replace"))
        sections: list[dict[str, Any]] = []
        cur_title = "核心要点"
        cur_items: list[str] = []
        in_code = False
        total = 0

        def _flush() -> None:
            if cur_items:
                sections.append({
                    "title": cur_title,
                    "is_secondary": bool(_PATH_SECTION_RE.search(cur_title)),
                    "items": list(cur_items),
                })

        for raw in raw_txt.splitlines():
            s = raw.strip()
            if s.startswith("```"):
                in_code = not in_code
                continue
            if in_code or not s or s.startswith("---") or s.startswith("|") or s.startswith("# "):
                continue
            if s.startswith(("## ", "### ")):
                _flush()
                cur_items = []
                cur_title = sanitize_markdown_links(s.lstrip("#").strip())
                continue
            cleaned = clean_notebook_line(s)
            if len(cleaned) < 10 or cleaned.rstrip("*").endswith((":", "：")):
                continue
            if len(cur_items) < max_items_per_sec and total < max_total:
                cur_items.append(safe_clip(cleaned, 1200))
                total += 1
        _flush()
        if sections:
            return sections
    return []


def parse_knowledge_statement(stmt: str) -> dict[str, str]:
    """Parse structured anti-default or `Title：Detail` knowledge statement into clean fields."""
    raw = str(stmt or "").strip()
    tag_badge = ""
    m_tag = re.match(r"^\[([^\]]+)\]\s*", raw)
    if m_tag:
        tag_badge = m_tag.group(1).strip()
        raw = raw[m_tag.end() :].strip()

    if "默认直觉：" in raw and "最新认知：" in raw:
        before_def, after_def = raw.split("默认直觉：", 1)
        title = before_def.strip(" —-：:")
        intuition, after_new = after_def.split("最新认知：", 1)
        premise, replace = "", ""
        finding = after_new
        if "前提：" in finding:
            finding, rest = finding.split("前提：", 1)
            if "替换条件：" in rest:
                premise, replace = rest.split("替换条件：", 1)
            else:
                premise = rest
        elif "替换条件：" in finding:
            finding, replace = finding.split("替换条件：", 1)
        return {
            "structured": "anti",
            "badge": tag_badge,
            "title": title.strip(),
            "intuition": intuition.strip(" 。；;"),
            "finding": finding.strip(" 。；;"),
            "premise": premise.strip(" 。；;"),
            "replace": replace.strip(" 。；;"),
        }

    for sep in ("——", "："):
        if sep in raw:
            head, tail = raw.split(sep, 1)
            if 4 <= len(head.strip()) <= 96 and tail.strip():
                return {"structured": "kv", "badge": tag_badge, "title": head.strip(), "body": tail.strip()}
    return {"structured": "plain", "badge": tag_badge, "title": safe_clip(raw, 72), "body": raw}


def expand_focus_ids(focus_raw: Any, props_raw: list[dict[str, Any]]) -> tuple[list[str], str]:
    """Extract focus IDs (plus descendants) and optional focus note from str, list, or dict `focus`."""
    note = ""
    if isinstance(focus_raw, dict):
        note = str(focus_raw.get("note") or "").strip()
        seeds_raw = focus_raw.get("active") or focus_raw.get("ids") or []
    else:
        seeds_raw = focus_raw
    if isinstance(seeds_raw, str):
        seeds = [seeds_raw.strip()] if seeds_raw.strip() else []
    elif isinstance(seeds_raw, list):
        seeds = [str(x).strip() for x in seeds_raw if str(x).strip()]
    else:
        seeds = []
    if not seeds:
        return [], note
    expanded = list(dict.fromkeys(seeds))
    seen = set(expanded)
    changed = True
    while changed:
        changed = False
        for p in props_raw:
            if not isinstance(p, dict):
                continue
            pid = str(p.get("id") or "")
            if pid and pid not in seen and str(p.get("parent") or "") in seen:
                seen.add(pid)
                expanded.append(pid)
                changed = True
    return expanded, note
