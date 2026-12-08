"""Compatibility renderer for program.json -> Obsidian research-tree Markdown board."""

from __future__ import annotations

import datetime as _dt
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True


def focus_set(prog: dict) -> set[str] | None:
    """Return active focus node IDs + descendants, or None when no focus filter is set."""
    raw = prog.get("focus")
    if not raw:
        return None
    seeds = {raw} if isinstance(raw, str) else {str(x) for x in raw if isinstance(x, str)}
    if not seeds:
        return None
    out = set(seeds)
    props = [p for p in (prog.get("propositions") or []) if isinstance(p, dict)]
    changed = True
    while changed:
        changed = False
        for p in props:
            pid = str(p.get("id") or "")
            if pid and pid not in out and str(p.get("parent") or "") in out:
                out.add(pid)
                changed = True
    return out


def build(program_json: Path, knowledge_dir: Path | None = None) -> str:
    """Render a clean Markdown research-tree board with `generated_by:` frontmatter."""
    del knowledge_dir
    prog = json.loads(Path(program_json).read_text(encoding="utf-8-sig"))
    now = _dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    north_star = str(prog.get("north_star") or prog.get("goal") or "—").strip()
    props = [p for p in (prog.get("propositions") or []) if isinstance(p, dict)]
    lines = [
        "---",
        "title: 研究树看板",
        f"updated: {now}",
        "generated_by: rds/program_board.py",
        "---",
        "",
        f"> 本页由 `rds/program_board.py` 自动生成（{now}）；交互视图见根目录 `00-科研指挥台.html`。",
        "",
        f"**北极星**：{north_star}",
        "",
        "| ID | 状态 | 命题 | 依赖 |",
        "|---|---|---|---|",
    ]
    for p in props:
        pid = str(p.get("id") or "")
        st = str(p.get("status") or "open")
        stmt = str(p.get("statement") or p.get("title") or p.get("claim") or "").replace("|", "/").replace("\n", " ")[:180]
        deps = ", ".join(str(d) for d in (p.get("depends_on") or [])) or "—"
        lines.append(f"| {pid} | {st} | {stmt} | {deps} |")
    return "\n".join(lines) + "\n"
