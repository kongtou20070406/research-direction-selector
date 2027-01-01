"""Thin CLI and compatibility facade delegating to `extras.ops.hub.collector`."""

from __future__ import annotations

from pathlib import Path
import sys

sys.dont_write_bytecode = True

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from extras.ops.hub import collector as _impl  # noqa: E402
from extras.ops.hub.collector import (  # noqa: E402, F401
    PAGE_HTML, _find_pdfs, _load_ai_quota, _load_colab, _load_knowledge, _load_programs,
    _load_projects, _read_json, _safe_json_for_html, collect_hub_payload,
    format_ai_quota, main, rds_profile, render_hub_html, write_dashboard, write_hub,
)

if __name__ not in {"__main__", "<run_path>"}:
    sys.modules[__name__] = _impl

if __name__ == "__main__":
    raise SystemExit(main())
