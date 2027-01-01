"""Obsidian-safe Markdown formatting, byte-preserving co-owned slot splicer, and job progress parser."""

from __future__ import annotations

import datetime as _dt
import hashlib
from pathlib import Path
import re
import sys
from typing import Any

sys.dont_write_bytecode = True

_CODE_OR_MATH_RE = re.compile(r"(`[^`\n]+`|\$\$[\s\S]*?\$\$|\$(?!\s)[^$\n]+?(?<!\s)\$)")
_ATOM_RE = re.compile(r"(`[^`\n]+`|\$(?!\s)[^$\n]+?(?<!\s)\$|\*\*[^*\n]+\*\*|\[\[[^\]]+\]\]|\[[^\]]+\]\([^)]+\))")
_HTML_COMMENT_RE = re.compile(r"<!--[\s\S]*?-->")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
_WIN_PATH_RE = re.compile(r"[A-Za-z]:[/\\][^\s,，；;、）)】`]+")
_GENERIC_FILENAMES = frozenset({"readme.md", "survey.md", "scaling_results.json", "results.json", "summary.md", "panel_summary.md"})
_PATH_SECTION_RE = re.compile(r"入口|路径|交付|Artifacts|禁区|护栏", re.I)
_NUMBERED_SUBITEM_RE = re.compile(r"(?:^|[；;：:]\s*)\(([1-9a-f])\)\s+")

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

_GOAL_COND_HEAD_RE = re.compile(r"(?:四个条件|核心条件|条件[（(]|Criteria|Conditions)", re.I)
_GOAL_COND_SKIP_RE = re.compile(r"证伪|归档|Archive|Falsif", re.I)
_COND_PROGRESS_RE = re.compile(r"`?([A-Z]\d+)\s+(\d+(?:\.\d+)?)%`?(?:\s*[（(]`?([^）)`]+)`?[）)])?")
_STATUS_METRIC_RE = re.compile(r"^\s*[-*]\s*\*\*(总进度|防自欺双轨拆解|双轨拆解|四条件进度|条件进度)\*\*[:：]\s*(.+)$")

_ETA_UNIT_RE = re.compile(r"\beta\s*[=:]\s*(?:(\d+)\s*h\s*)?(\d+(?:\.\d+)?)\s*(s|sec|m|min|h|hr)\b", re.I)
_ETA_HMS_RE = re.compile(r"\beta\s*[=:]\s*(\d{1,2}):(\d{2})(?::(\d{2}))?", re.I)
_PCT_RE = re.compile(r"\(\s*(\d+(?:\.\d+)?)\s*%\s*\)|\b(\d+(?:\.\d+)?)\s*%")
_ELAPSED_RE = re.compile(r"\belapsed\s*[=:]\s*(\d+(?:\.\d+)?)\s*(s|m|h)?\b", re.I)
_FRAC_RE = re.compile(r"(?:\b(?:step|steps|epoch|epochs|iter|iters|update|updates)\s*[=:]?\s*)?(\d{1,7})\s*/\s*(\d{2,7})\b", re.I)
_STEP_RE = re.compile(r"\[?\bstep\s+(\d+)\b\]?", re.I)
_COOLDOWN_RE = re.compile(r"cooldown:\s*([^\]]+)", re.I)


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


def extract_notebook_sections(
    root: Path | None, *, max_items_per_sec: int = 6, max_total: int = 12
) -> list[dict[str, Any]]:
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


def extract_goal_conditions(goal_md_text: str) -> list[dict[str, str]]:
    """Generically extract structured condition bullets (e.g. C0-C3 / G1-G4) from a GOAL.md criteria section."""
    if not goal_md_text:
        return []
    in_sec = False
    found_any = False
    out: list[dict[str, str]] = []
    for raw in str(goal_md_text).splitlines():
        s = raw.strip()
        if s.startswith("## "):
            if in_sec and found_any:
                break
            head_txt = s[3:].strip()
            in_sec = bool(_GOAL_COND_HEAD_RE.search(head_txt) and not _GOAL_COND_SKIP_RE.search(head_txt))
            continue
        if not in_sec:
            continue
        if raw.startswith(("- ", "* ")) and not raw.startswith("  "):
            item = raw[2:].strip()
            m = re.match(r"^\*\*([^*]+)\*\*[:：]\s*(.*)$", item)
            if not m:
                continue
            head, body = m.group(1).strip(), m.group(2).strip()
            cm = re.match(r"^([A-Z]\d+)\b\s*(.*)$", head)
            code = cm.group(1) if cm else ""
            label = cm.group(2).strip(" -—：:") if cm else head
            out.append({
                "code": code or head[:8],
                "title": head,
                "label": label or head,
                "summary": first_complete_clause(sanitize_markdown_links(body), max_len=140) if body else "",
                "_subs": [],
            })
            found_any = True
        elif raw.startswith("  - ") and out:
            sub = raw.strip()[2:].strip()
            out[-1]["_subs"].append(first_complete_clause(sanitize_markdown_links(sub), max_len=64))
    for item in out:
        subs = item.pop("_subs", [])
        if not item["summary"] and subs:
            item["summary"] = "；".join(subs[:3])
    return out[:8]


def extract_status_criteria_progress(root: Path | None) -> dict[str, Any]:
    """Generically extract overall progress lines and per-criterion percentages from STATUS.md."""
    if not root or not root.is_dir():
        return {}
    sp = root / "STATUS.md"
    if not sp.is_file():
        return {}
    try:
        text = sp.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return {}
    summary_lines: list[dict[str, str]] = []
    by_code: dict[str, dict[str, Any]] = {}
    for raw in text.splitlines():
        m = _STATUS_METRIC_RE.match(raw)
        if not m:
            continue
        k, val = m.group(1).strip(), m.group(2).strip()
        summary_lines.append({"label": k, "text": val.rstrip("。")})
        for pm in _COND_PROGRESS_RE.finditer(val):
            code, pct_s, frac = pm.group(1), pm.group(2), (pm.group(3) or "").strip()
            by_code[code] = {"pct": float(pct_s), "fraction": frac}
    if not summary_lines and not by_code:
        return {}
    return {"summary": summary_lines[:4], "by_code": by_code}


def extract_goal_criteria_with_progress(goal_md_text: str, root: Path | None) -> dict[str, Any]:
    """Combine GOAL.md conditions with STATUS.md percentages into one canonical structure."""
    conds = extract_goal_conditions(goal_md_text)
    prog = extract_status_criteria_progress(root)
    by_code = prog.get("by_code") or {}
    for c in conds:
        hit = by_code.get(c["code"])
        if hit:
            c["pct"] = hit["pct"]
            c["fraction"] = hit["fraction"]
    seen = {c["code"] for c in conds}
    for code, hit in sorted(by_code.items()):
        if code not in seen:
            conds.append({
                "code": code, "title": code, "label": code, "summary": "",
                "pct": hit["pct"], "fraction": hit["fraction"],
            })
    return {"conditions": conds, "summary": prog.get("summary") or []}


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


def format_duration_zh(sec: float) -> str:
    s = max(0.0, float(sec))
    if s < 60:
        return "<1m"
    if s < 3600:
        return f"{round(s / 60):.0f}m"
    if s < 86400:
        return f"{s / 3600:.1f}h"
    return f"{s / 86400:.1f}d"


def format_finish_clock(finish_ts: float, now_dt: _dt.datetime) -> str:
    fin = _dt.datetime.fromtimestamp(finish_ts)
    if fin.date() == now_dt.date():
        return f"约 {fin.strftime('%H:%M')}"
    day_diff = (fin.date() - now_dt.date()).days
    prefix = "明天 " if day_diff == 1 else f"+{day_diff}天 "
    return f"约 {prefix}{fin.strftime('%H:%M')}"


def parse_local_ts(raw: str) -> float | None:
    s = str(raw or "").strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S"):
        try:
            return _dt.datetime.strptime(s[:19], fmt).timestamp()
        except ValueError:
            continue
    return None


def tail_lines(path: Path, max_bytes: int = 20480) -> tuple[list[str], float | None]:
    if not path.is_file():
        return [], None
    try:
        st = path.stat()
        with path.open("rb") as fh:
            if st.st_size > max_bytes:
                fh.seek(st.st_size - max_bytes)
            chunk = fh.read()
        lines = [ln.strip() for ln in chunk.decode("utf-8", errors="replace").splitlines() if ln.strip()]
        return lines, st.st_mtime
    except OSError:
        return [], None


def parse_job_progress(
    log_path: Path | None,
    *,
    started_at: str = "",
    status: str = "running",
    note: str = "",
    now_epoch: float | None = None,
) -> dict:
    """Parse real step/percentage progress and wall-clock ETA from a job's tail log (never fabricates)."""
    now_ts = float(now_epoch) if now_epoch is not None else _dt.datetime.now().timestamp()
    now_dt = _dt.datetime.fromtimestamp(now_ts)
    out: dict = {
        "pct": None, "progress_label": "", "eta_sec": None, "eta_zh": "",
        "eta_clock": "", "eta_finish_ts": None, "eta_warn": False,
    }
    if status == "queued":
        cm = _COOLDOWN_RE.search(note or "")
        if cm:
            cd_txt = cm.group(1).split("(", 1)[0].strip().rstrip(",;:")[:28]
            out["eta_zh"] = f"冷却中 · {cd_txt}" if cd_txt else "冷却中"
        else:
            out["eta_zh"] = "等待分配"
        return out
    if status != "running":
        return out

    lines, mtime = tail_lines(log_path) if log_path else ([], None)
    age_sec = max(0.0, now_ts - mtime) if mtime is not None else 0.0
    started_ts = parse_local_ts(started_at)

    raw_eta_sec: float | None = None
    pct: float | None = None
    prog_label = ""
    pct_elapsed_samples: list[tuple[float, float]] = []
    for line in reversed(lines):
        if line.startswith(("File ", "Traceback", "│", "╰", "╭", "RuntimeError:")):
            continue
        eta_m = _ETA_UNIT_RE.search(line)
        hms_m = _ETA_HMS_RE.search(line)
        pct_m = _PCT_RE.search(line)
        el_m = _ELAPSED_RE.search(line)
        fr_m = _FRAC_RE.search(line)

        line_eta: float | None = None
        if eta_m:
            hrs = float(eta_m.group(1) or 0.0)
            val = float(eta_m.group(2))
            unit = eta_m.group(3).lower()
            mult = 3600.0 if unit.startswith("h") else (60.0 if unit.startswith("m") else 1.0)
            line_eta = hrs * 3600.0 + val * mult
        elif hms_m:
            a, b, c = int(hms_m.group(1)), int(hms_m.group(2)), hms_m.group(3)
            line_eta = float(a * 3600 + b * 60 + int(c)) if c is not None else float(a * 60 + b)

        line_pct: float | None = None
        line_label = ""
        if pct_m:
            pv = float(pct_m.group(1) or pct_m.group(2))
            if 0.0 < pv <= 100.0:
                line_pct = round(pv, 1)
                sm = _STEP_RE.search(line)
                line_label = f"step {int(sm.group(1)):,} · {line_pct:.1f}%" if sm else f"{line_pct:.1f}%"
        if fr_m:
            cur, tot = int(fr_m.group(1)), int(fr_m.group(2))
            if 0 < cur <= tot and tot >= 2 and not re.search(
                r"20\d{2}/\d{2}", line[max(0, fr_m.start() - 4): fr_m.end()]
            ):
                f_pct = round(100.0 * cur / tot, 1)
                if line_pct is None:
                    line_pct = f_pct
                line_label = f"{cur:,}/{tot:,} ({f_pct:.1f}%)"

        line_elapsed: float | None = None
        if el_m:
            ev = float(el_m.group(1))
            eu = (el_m.group(2) or "s").lower()
            line_elapsed = ev * (3600.0 if eu == "h" else (60.0 if eu == "m" else 1.0))

        if pct is None and (line_eta is not None or line_pct is not None):
            raw_eta_sec = line_eta
            pct = line_pct
            prog_label = line_label
            if line_eta is not None:
                break
        if line_pct is not None and line_elapsed is not None and len(pct_elapsed_samples) < 12:
            pct_elapsed_samples.append((line_pct, line_elapsed))
            if len(pct_elapsed_samples) >= 2 and pct_elapsed_samples[0][0] - pct_elapsed_samples[-1][0] >= 1.0:
                break

    if raw_eta_sec is None and pct is not None and 0.5 <= pct < 100.0:
        if len(pct_elapsed_samples) >= 2:
            p_hi, e_hi = pct_elapsed_samples[0]
            p_lo, e_lo = pct_elapsed_samples[-1]
            if p_hi > p_lo + 0.3 and e_hi > e_lo + 1.0:
                raw_eta_sec = (e_hi - e_lo) / (p_hi - p_lo) * (100.0 - p_hi)
        if raw_eta_sec is None:
            elapsed = pct_elapsed_samples[0][1] if pct_elapsed_samples else (
                (mtime - started_ts) if (started_ts is not None and mtime is not None and mtime > started_ts + 15) else None
            )
            if elapsed is not None and elapsed >= 10.0:
                raw_eta_sec = elapsed * (100.0 - pct) / pct

    if pct is not None:
        out["pct"] = pct
        out["progress_label"] = prog_label
    if raw_eta_sec is not None:
        rem = max(0.0, raw_eta_sec - min(age_sec, raw_eta_sec))
        fin_ts = now_ts + rem
        out["eta_sec"] = round(rem)
        out["eta_zh"] = f"剩 {format_duration_zh(rem)}" if rem >= 60 else "即将完成"
        out["eta_clock"] = format_finish_clock(fin_ts, now_dt)
        out["eta_finish_ts"] = round(fin_ts)
    else:
        tail_txt = "\n".join(lines[-8:])
        if any(k in tail_txt for k in ("FileNotFoundError", "Traceback", "CUDA out of memory")):
            out["eta_zh"] = "日志异常 · 需检查"
            out["eta_warn"] = True
        elif started_ts is not None and now_ts >= started_ts:
            out["eta_zh"] = f"启动中 · 已跑 {format_duration_zh(now_ts - started_ts)}"
        else:
            out["eta_zh"] = "启动中"
    return out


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


def _wrap_generated_slots(
    generated_md: str, managed_slots: tuple[tuple[str, str], ...]
) -> tuple[str, dict[str, str]]:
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
        if "[[" in s and s not in gen_pre and not s.startswith(
            ("> - **算力与任务**", "> - **课题与知识**", "[[00-科研总览")
        ):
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
