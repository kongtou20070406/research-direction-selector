"""Thin compatibility shim delegating to `rds.solve.supervisor`."""
from __future__ import annotations
import sys
from pathlib import Path
sys.dont_write_bytecode = True
_ROOT = str(Path(__file__).resolve().parents[3])
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
from rds.solve import supervisor as _sup  # noqa: E402
if __name__ == "__main__":
    raise SystemExit(_sup.main_accept())
sys.modules[__name__] = _sup
