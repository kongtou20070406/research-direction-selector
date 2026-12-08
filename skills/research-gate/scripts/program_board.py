"""Four-state Markdown board renderer for program.json (clean Obsidian-native materialized view)."""

from __future__ import annotations

import datetime as _dt
import json
import re
import sys
from pathlib import Path

sys.dont_write_bytecode = True

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import program as _prog  # noqa: E402

_STATUS_ICON = {
    "confirmed": "✅",
    "unproven": "⏳",
    "falsified": "❌",
    "out_of_domain": "🧭",
    "active": "🔵",
    "open": "⏳",
    "blocked": "🚧",
    "retired": "📦",
}

_CODE_OR_MATH_RE = re.compile(r"(`[^`\n]+`|\$\$[\s\S]*?\$\$|\$(?!\s)[^$\n]+?(?<!\s)\$)")


def _escape_obsidian(text: str) -> str:
    parts = _CODE_OR_MATH_RE.split(str(text or ""))
    for i in range(0, len(parts), 2):
        seg = parts[i].replace("<=", "≤").replace(">=", "≥").replace(" -> ", " → ").replace("->", "→").replace("<", "&lt;")
        seg = re.sub(r"(?<!\\)\$", r"\\$", seg)
        parts[i] = seg
    return "".join(parts)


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


def _render_prop_item(p: dict, *, prefix: str = "") -> list[str]:
    pid = str(p.get("id") or "")
    st = _prog.normalize_status(p.get("status"))
    icon = _STATUS_ICON.get(st, "•")
    stmt = _escape_obsidian(str(p.get("statement") or p.get("title") or p.get("claim") or "").replace("\n", " ").strip())
    deps = [str(d) for d in (p.get("depends_on") or []) if str(d).strip()]
    dep_s = f"（依赖 {', '.join(f'`{d}`' for d in deps)}）" if deps else ""
    out = [f"{prefix}- {icon} **`{pid}`** — {stmt}{dep_s}"]
    res = str(p.get("result") or "").strip()
    if res:
        out.append(f"{prefix}  - *实测*：{_escape_obsidian(res)}")
    return out


def build(program_json: Path, knowledge_dir: Path | None = None) -> str:
    """Render a clean, Obsidian-native four-state Markdown research-tree board (`generated_by:`)."""
    del knowledge_dir
    prog = json.loads(Path(program_json).read_text(encoding="utf-8-sig"))
    now = _dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    roll = _prog.rollup_propositions(prog)
    north_star = roll["north_star"] or "—"
    c = roll["counts"]
    props = [p for p in (prog.get("propositions") or []) if isinstance(p, dict)]
    fset = focus_set(prog) or set()
    focus_note = str(prog.get("focus", {}).get("note") or "").strip() if isinstance(prog.get("focus"), dict) else ""

    pending_total = c["unproven"] + c["open"] + c["active"]
    unproven_detail = f"（待补测 {c['unproven']} · 进行/未开 {c['open'] + c['active']}）" if (c["unproven"] and (c["open"] + c["active"])) else ""

    lines = [
        "---",
        "title: 研究树看板",
        f"updated: \"{now}\"",
        "generated_by: rds/program_board.py",
        f"confirmed: {c['confirmed']}",
        f"unproven: {pending_total}",
        f"falsified: {c['falsified']}",
        f"out_of_domain: {c['out_of_domain']}",
        "tags: [rds/program-board, rds/auto]",
        "---",
        "",
        f"> [!abstract] 研究树速览 · {now}",
        f"> - **北极星**：{_escape_obsidian(north_star)}",
        (
            f"> - **四态汇总**：✅ `CONFIRMED {c['confirmed']}` · "
            f"⏳ `UNPROVEN {pending_total}`{unproven_detail} · "
            f"❌ `FALSIFIED {c['falsified']}` · "
            f"🧭 `OUT_OF_DOMAIN {c['out_of_domain']}`"
        ),
    ]
    if focus_note:
        lines.append(f"> - **当前焦点**：{_escape_obsidian(focus_note)}")

    if roll["ready_leaves"]:
        leaves_s = " · ".join(f"`{x}`" for x in roll["ready_leaves"])
        lines.extend(["", "> [!tip] 可直接开工的叶子命题", f"> {leaves_s}"])

    if roll["unproven_nodes"]:
        # Group repetitive identical probe recommendations so we never spam 6 identical boilerplate lines
        grouped: dict[tuple[str, str], list[str]] = {}
        for item in roll["unproven_nodes"]:
            key = (str(item.get("reason") or "unproven"), str(item.get("next_probe") or ""))
            grouped.setdefault(key, []).append(str(item.get("id") or ""))
        lines.extend(["", "> [!warning] 待补观测（UNPROVEN — 非证伪，优先低成本补测）"])
        for (reason, probe), ids in grouped.items():
            id_pills = " · ".join(f"`{i}`" for i in ids)
            lines.append(f"> - {id_pills}（`{reason}`）：{_escape_obsidian(probe)}")

    if fset:
        focused = [p for p in props if str(p.get("id") or "") in fset]
        if focused:
            lines.extend(["", "## 当前聚焦命题", ""])
            for p in focused:
                lines.extend(_render_prop_item(p))

    remaining = [p for p in props if str(p.get("id") or "") not in fset] if fset else props
    if remaining:
        buckets = {
            "confirmed": ("success", "已证实命题", []),
            "falsified": ("failure", "已证伪命题", []),
            "out_of_domain": ("warning", "超域命题", []),
            "other": ("note", "其余待证命题", []),
        }
        for p in remaining:
            st = _prog.normalize_status(p.get("status"))
            key = st if st in ("confirmed", "falsified", "out_of_domain") else "other"
            buckets[key][2].append(p)
        lines.extend(["", "## 命题分组清单", ""])
        for ctype, label, grp in buckets.values():
            if not grp:
                continue
            # Keep small lists (<=4) directly readable if total remaining <=6, fold larger groups cleanly
            fold = "-" if (len(remaining) > 6 or len(grp) > 4) else "+"
            lines.append(f"> [!{ctype}]{fold} {label}（{len(grp)} 条）")
            for p in grp:
                lines.extend(_render_prop_item(p, prefix="> "))
            lines.append("")

    return "\n".join(lines).rstrip() + "\n"
