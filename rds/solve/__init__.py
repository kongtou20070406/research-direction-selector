"""RDS v8 Solve package: formal verification, symbolic oracle, mechanical discipline, C_task, supervisor, drift audit."""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

__all__ = [
    "audit",
    "discipline",
    "formal",
    "supervisor",
    "symbolic",
    "zero_to_one",
]
