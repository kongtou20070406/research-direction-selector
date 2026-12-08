"""Compatibility shim delegating legacy command_center callers to extras/ops/research_hub.py."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

sys.dont_write_bytecode = True
_TARGET = Path(__file__).resolve().parents[3] / "extras" / "ops" / "research_hub.py"
_SPEC = importlib.util.spec_from_file_location("_rds_research_hub", _TARGET)
_MOD = importlib.util.module_from_spec(_SPEC)
assert _SPEC and _SPEC.loader
_SPEC.loader.exec_module(_MOD)
globals().update({k: getattr(_MOD, k) for k in dir(_MOD) if not k.startswith("__")})

if __name__ == "__main__":
    raise SystemExit(_MOD.main())
