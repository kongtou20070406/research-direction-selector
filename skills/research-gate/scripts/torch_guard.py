"""Thin compatibility shim delegating to `rds.solve.formal` (Layer 1 torch_guard)."""
from __future__ import annotations
import sys
from pathlib import Path
sys.dont_write_bytecode = True
_ROOT = str(Path(__file__).resolve().parents[3])
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
from rds.solve.formal import *  # noqa: F401,F403
from rds.solve.formal import _copy_pack, _run_smoke, main_torch_guard as main  # noqa: F401
if __name__ == "__main__":
    raise SystemExit(main())
