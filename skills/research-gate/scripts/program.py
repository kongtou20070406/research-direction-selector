"""Thin compatibility shim delegating to `rds.solve.program` & `rds.solve.program_ops`."""
from __future__ import annotations
import sys
from pathlib import Path
sys.dont_write_bytecode = True
_ROOT = str(Path(__file__).resolve().parents[3])
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
from rds.solve.program import *  # noqa: F401,F403
from rds.solve.program import main  # noqa: F401
from rds.solve.program_ops import (  # noqa: F401
    check_prior_art, decompose_proposition, freeze_handoff,
    pack_handoff, split_goal_or_proposition, verify_handoff,
)
if __name__ == "__main__":
    raise SystemExit(main())
