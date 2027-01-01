"""Thin compatibility shim delegating to `rds.memory.tracekb`."""
from __future__ import annotations
import sys
from pathlib import Path
sys.dont_write_bytecode = True
_ROOT = str(Path(__file__).resolve().parents[3])
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
from rds.memory.tracekb import *  # noqa: F401,F403
from rds.memory.tracekb import main  # noqa: F401
if __name__ == "__main__":
    raise SystemExit(main())
