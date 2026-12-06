"""Compatibility shim: delegates CLI and Python imports to extras/ops/knowledge_vault.py."""
from __future__ import annotations

import os
from pathlib import Path
import sys

sys.dont_write_bytecode = True
_HERE = Path(__file__).resolve()
_ROOTS = [_HERE.parents[3]] if len(_HERE.parents) > 3 else []
_ROOTS += [Path(os.environ[k]).expanduser() for k in ("RDS_ROOT", "RESEARCHING_ROOT") if os.environ.get(k, "").strip()]
_TARGET = next((r / "extras" / "ops" / _HERE.name for r in _ROOTS if (r / "extras" / "ops" / _HERE.name).is_file()), None)
if _TARGET is None:
    raise FileNotFoundError(f"extras/ops/{_HERE.name} not found; set RDS_ROOT to your rds-v7 repo root")
if str(_TARGET.parent) not in sys.path:
    sys.path.insert(0, str(_TARGET.parent))
__file__ = str(_TARGET)
exec(compile(_TARGET.read_text(encoding="utf-8"), str(_TARGET), "exec", dont_inherit=True), globals())
