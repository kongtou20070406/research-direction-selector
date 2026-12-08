"""Four-state Markdown board renderer for program.json (read-only materialized view)."""

from __future__ import annotations

import datetime as _dt
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import program as _prog  # noqa: E402

_STATUS_LABEL = {
    "confirmed": "CONFIRMED",
    "falsified": "FALSIFIED",
    "unproven": "UNPROVEN (pending probe)",
    "out_of_domain": "OUT_OF_DOMAIN",
    "active": "ACTIVE",
    "open": "OPEN",
    "blocked": "BLOCKED",
    "retired": "RETIRED",
}


def focus_set(prog: dict) -> set[str] | None:
    """Return active focus node IDs + descendants, or None when no focus filter is set."""
    raw = prog.get("focus")
    if not raw:
        return None
    if isinstance(raw, dict):
        raw = raw.get("active") or raw.get("ids")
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
    """Render a clean four-state Markdown research-tree board with `generated_by:` frontmatter."""
    del knowledge_dir
    prog = json.loads(Path(program_json).read_text(encoding="utf-8-sig"))
    now = _dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    roll = _prog.rollup_propositions(prog)
    north_star = roll["north_star"] or "—"
    c = roll["counts"]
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
        (
            f"**四态汇总**：`CONFIRMED {c['confirmed']}` · `UNPROVEN(待补测) {c['unproven']}` · "
            f"`FALSIFIED {c['falsified']}` · `OUT_OF_DOMAIN {c['out_of_domain']}` · "
            f"`OPEN/ACTIVE {c['open'] + c['active']}`"
        ),
        "",
    ]
    if roll["unproven_nodes"]:
        lines.append("### 待补观测（UNPROVEN — 非证伪，优先低成本补测）")
        for item in roll["unproven_nodes"]:
            lines.append(f"- `{item['id']}` ({item['reason']}): {item['next_probe']}")
        lines.append("")
    if roll["ready_leaves"]:
        lines.append(f"**可开工叶子**：{', '.join(f'`{x}`' for x in roll['ready_leaves'])}")
        lines.append("")
    lines.extend([
        "| ID | 四态 | 命题 | 依赖 |",
        "|---|---|---|---|",
    ])
    for p in props:
        pid = str(p.get("id") or "")
        st = _STATUS_LABEL.get(_prog.normalize_status(p.get("status")), str(p.get("status") or "open"))
        stmt = str(p.get("statement") or p.get("title") or p.get("claim") or "").replace("|", "/").replace("\n", " ")[:180]
        deps = ", ".join(str(d) for d in (p.get("depends_on") or [])) or "—"
        lines.append(f"| {pid} | {st} | {stmt} | {deps} |")
    return "\n".join(lines) + "\n"
