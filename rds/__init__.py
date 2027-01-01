"""RDS v8 — Invariant-centered human-AI research co-creation and deterministic verification toolkit."""

from __future__ import annotations

import sys
import tomllib
from pathlib import Path

sys.dont_write_bytecode = True

REPO_ROOT = Path(__file__).resolve().parents[1]


def _read_version() -> str:
    pp = REPO_ROOT / "pyproject.toml"
    if pp.is_file():
        try:
            data = tomllib.loads(pp.read_text(encoding="utf-8-sig"))
            ver = str(((data.get("project") or {}).get("version")) or "").strip()
            if ver:
                return ver
        except (OSError, ValueError):
            pass
    return "0.0.0"


__version__ = _read_version()
__all__ = ["REPO_ROOT", "__version__"]
