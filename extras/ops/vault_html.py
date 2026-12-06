"""Render offline single-file HTML dashboards for Obsidian (html-viewer) and browsers (0 LLM tokens).

Every page is self-contained: no CDN, no web fonts, no third-party code. Data is embedded as an
escaped JSON blob in ``<script type="application/json">`` and drawn client-side by a small inline
script. Pages follow ``prefers-color-scheme`` and offer a light/dark toggle remembered in
``localStorage``.

Public API: ``obsidian_uri``, ``render_command_center_html``, ``render_knowledge_html``,
``render_program_html``.
"""

from __future__ import annotations

import html
import json
from pathlib import Path
from urllib.parse import quote

import sys

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
from vault_html_assets import (  # noqa: E402
    _CORE_JS, _CSS, _DARK_TOKENS, _ICON_BRAND, _ICON_SEARCH, _LIGHT_TOKENS, _THEME_BOOT, _THEME_BTN, _search,
)
from vault_html_views import (  # noqa: E402
    _CC_BODY, _CC_JS, _KB_BODY, _KB_JS, _PG_BODY, _PG_JS,
)

__all__ = [
    "obsidian_uri",
    "render_command_center_html",
    "render_knowledge_html",
    "render_program_html",
]


def obsidian_uri(vault_name: str, rel_path: str) -> str:
    """Build an obsidian://open URI when vault_name is set, else a relative path."""
    rel = rel_path.replace("\\", "/").lstrip("/")
    if not vault_name:
        return quote(rel, safe="/:._-")
    return f"obsidian://open?vault={quote(vault_name, safe='')}&file={quote(rel, safe='')}"


def _safe_json_script(payload: object) -> str:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return raw.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")



def _topbar(title: str, *, back_id: str = "") -> str:
    back = f'<a class="btn lg hide" id="{back_id}" href="#">← 科研指挥台</a>' if back_id else ""
    return (
        '<header class="topbar">'
        f'<div class="brand">{_ICON_BRAND}</div>'
        f'<div class="title-block"><h1 id="page-title">{html.escape(title)}</h1><div class="meta" id="meta"></div></div>'
        f'<div class="top-actions">{back}{_THEME_BTN}</div>'
        '</header>'
    )


def _page(title: str, body: str, data_id: str, payload: object, script: str) -> str:
    return (
        '<!doctype html>\n<html lang="zh-CN">\n<head>\n<meta charset="utf-8"/>\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1"/>\n'
        '<meta name="color-scheme" content="light dark"/>\n'
        f'<title>{html.escape(title)}</title>\n'
        f'<script>{_THEME_BOOT}</script>\n'
        f'<style>{_CSS}</style>\n</head>\n<body>\n<div class="wrap">\n{body}\n'
        '<footer class="foot"><span>离线单文件渲染 · 无外部依赖</span><span>按 / 聚焦搜索</span></footer>\n</div>\n'
        f'<script id="{data_id}" type="application/json">{_safe_json_script(payload)}</script>\n'
        '<script>\n(function () {\n"use strict";\n'
        f'const DATA_ID = "{data_id}";\n{_CORE_JS}\n{script}\n'
        '})();\n</script>\n</body>\n</html>\n'
    )



def render_command_center_html(snapshot: dict) -> str:
    """Render the unified multi-tab HTML research command center."""
    title = str(snapshot.get("title") or "科研指挥台")
    body = _topbar(title) + _CC_BODY
    return _page(title, body, "rds-data", snapshot, _CC_JS)



def render_knowledge_html(
    entries: list[dict],
    projects: dict,
    *,
    vault_name: str = "",
    today: str = "",
    dashboard_rel: str = "00-科研指挥台.html",
) -> str:
    """Render an interactive single-file HTML browser for the knowledge registries."""
    kind_meta = {
        "primitive": ("原语", "b-ok"),
        "dead_end": ("禁区", "b-err"),
        "asset": ("跨项目资产", "b-info"),
        "practice": ("外部实践", "b-purple"),
    }
    rows = []
    proj_set = set()
    roles: dict[str, str] = {}
    for e in entries:
        proj = str(e.get("_project") or "未注明")
        proj_set.add(proj)
        pinfo = projects.get(proj, {}) if isinstance(projects.get(proj), dict) else {}
        role = str(pinfo.get("role") or ("research" if proj in projects else "external"))
        roles[proj] = role
        rows.append({
            "id": e["id"],
            "project": proj,
            "role": role,
            "kind": e["kind"],
            "kind_label": kind_meta.get(e["kind"], (e["kind"], "b-muted"))[0],
            "kind_cls": kind_meta.get(e["kind"], (e["kind"], "b-muted"))[1],
            "status": e["status"],
            "date": e.get("date", ""),
            "statement": e.get("statement", ""),
            "scope": e.get("scope", ""),
            "tags": e.get("tags", []),
            "superseded_by": e.get("superseded_by", ""),
            "note_rel": e.get("_note_rel", ""),
            "evidence": e.get("_evidence_links", []),
            "registry": Path(str(e.get("_registry", ""))).name,
        })
    payload = {
        "vault_name": vault_name,
        "today": today,
        "dashboard_rel": dashboard_rel,
        "projects": sorted(proj_set),
        "project_roles": roles,
        "entries": rows,
    }
    body = _topbar("跨项目知识库浏览器", back_id="back-dash") + _KB_BODY
    return _page("知识库浏览器", body, "kb-data", payload, _KB_JS)



def render_program_html(payload: dict) -> str:
    """Render an interactive proposition tree for one research program (program_board.py --html)."""
    data = dict(payload or {})
    program = str(data.get("program") or "研究计划")
    body = _topbar(f"{program} · 命题树", back_id="back-dash") + _PG_BODY
    return _page(f"{program} · 研究命题树", body, "pg-data", data, _PG_JS)
