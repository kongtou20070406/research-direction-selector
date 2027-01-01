"""Research Hub offline cockpit & Obsidian Markdown projection package facade."""

from __future__ import annotations

from . import collector, format, markdown
from .collector import PAGE_HTML, collect_hub_payload, format_ai_quota, main, render_hub_html, write_dashboard, write_hub
from .format import KB_INDEX_MANAGED_SLOTS, OVERVIEW_MANAGED_SLOTS, merge_coowned_hub_markdown, parse_job_progress
from .markdown import load_hub_state, summarize_hub_for_ai, write_hub_state, write_markdown_views

__all__ = [
    "collector",
    "format",
    "markdown",
    "PAGE_HTML",
    "collect_hub_payload",
    "format_ai_quota",
    "main",
    "render_hub_html",
    "write_dashboard",
    "write_hub",
    "KB_INDEX_MANAGED_SLOTS",
    "OVERVIEW_MANAGED_SLOTS",
    "merge_coowned_hub_markdown",
    "parse_job_progress",
    "load_hub_state",
    "summarize_hub_for_ai",
    "write_hub_state",
    "write_markdown_views",
]
