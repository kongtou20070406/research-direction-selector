"""Thin CLI/import stub for `rds.kernel.routes_check`."""
from __future__ import annotations
import sys
from pathlib import Path
sys.dont_write_bytecode = True
_ROOT = str(Path(__file__).resolve().parents[1])
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
import rds.kernel.routes_check as _impl
globals().update({k: v for k, v in vars(_impl).items() if k != "__name__"})
if __name__ == "__main__":
    raise SystemExit(_impl.main())
sys.modules[__name__] = _impl
