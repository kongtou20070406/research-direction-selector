"""Compatibility shim for knowledge_sync.py: refreshes the unified v8 Research Hub webpage."""

from __future__ import annotations

import sys
from pathlib import Path

sys.dont_write_bytecode = True

_REPO = Path(__file__).resolve().parents[3]
_OPS = _REPO / "extras" / "ops"
if str(_OPS) not in sys.path:
    sys.path.insert(0, str(_OPS))

import research_hub  # noqa: E402


def build(data_dir: Path, out_dir: Path) -> dict:
    """Rebuild the unified local Research Hub HTML from the vault containing `out_dir`."""
    vault = out_dir.parent if out_dir.name == "知识库" else out_dir
    out_html = research_hub.write_hub(vault)
    entries = sum(1 for p in data_dir.glob("*.jsonl") for ln in p.read_text(encoding="utf-8-sig", errors="replace").splitlines() if ln.strip()) if data_dir.is_dir() else 0
    return {"pages": 1, "changed": 1, "entries": entries, "output": str(out_html), "problems": []}
