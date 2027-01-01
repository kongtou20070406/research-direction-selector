"""RDS v8 Human Artifact Compiler (`rds.doc`).

Exposes lazy submodule lookup via `__getattr__` so importing `rds.doc` creates zero static
circular AST edges while making all front-end, auditor, review, and publish submodules discoverable.
"""

from __future__ import annotations

import importlib
import sys
from typing import Any

sys.dont_write_bytecode = True

__all__ = [
    "tex_parse",
    "audit_theory",
    "audit_prefix",
    "audit_plain",
    "audit_prose",
    "audit_behavior",
    "audit_narrative",
    "audit_claims",
    "cleanroom",
    "paper_pack",
    "paper_basis",
    "gate",
    "suite",
    "cli",
    "ledger",
    "review_rubrics",
    "review_core",
    "review_triage",
    "review_prefix",
    "review_readers",
    "review_advisor",
    "review_modes",
    "review_panel",
    "layout",
    "revision_pdf",
    "bib",
    "fig_audit",
    "pdf_visual",
    "fig_render",
    "bilingual",
]


def __getattr__(name: str) -> Any:
    if name in __all__:
        return importlib.import_module(f"rds.doc.{name}")
    raise AttributeError(f"module 'rds.doc' has no attribute {name!r}")
