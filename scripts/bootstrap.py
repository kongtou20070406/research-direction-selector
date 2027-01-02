"""Thin CLI/import stub for `rds.kernel.doctor` onboarding helpers."""
from __future__ import annotations
import sys
from pathlib import Path
sys.dont_write_bytecode = True
_ROOT = str(Path(__file__).resolve().parents[1])
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
import rds.kernel.doctor as _impl
globals().update({k: v for k, v in vars(_impl).items() if k not in ("__name__", "main")})
main = _impl.main_bootstrap
if __name__ == "__main__":
    raise SystemExit(main())
