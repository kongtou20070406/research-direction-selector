#!/usr/bin/env python3
"""v8.15.1 positive & negative tests for 3-Anchor Clinical Core (`rds_taste`) and negated GOAL gate detection (`doctor`)."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
for _p in (ROOT, ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import doctor  # noqa: E402
from rds.memory import taste as rds_taste  # noqa: E402  # noqa: E402


def test_compact_taste_emits_3_anchor_clinical_core_under_budget(tmp_path: Path):
    compact = rds_taste.build_taste_block(compact=True, anchor_limit=0)
    assert "3-anchor clinical core" in compact
    assert "Karl Popper" in compact
    assert "Donald T. Campbell" in compact
    assert "Richard P. Feynman" in compact
    assert "venue-tier anxiety" in compact
    # Must NOT dump the full 17-aphorism constitution in compact mode
    assert "George Orwell" not in compact
    assert "John von Neumann" not in compact
    assert len(compact.encode("utf-8")) <= 1400

    # Full mode still returns the complete constitution
    full = rds_taste.build_taste_block(compact=False, anchor_limit=0)
    assert "George Orwell" in full and "Donald T. Campbell" in full

    # Custom project TASTE.md without Clinical Core falls back gracefully to its own aphorisms
    (tmp_path / "TASTE.md").write_text("## Local\n- **Carl Friedrich Gauss**: *Pauca sed matura.*\n", encoding="utf-8")
    custom = rds_taste.build_taste_block(project_root=tmp_path, compact=True, anchor_limit=0)
    assert "Carl Friedrich Gauss" in custom


def test_find_goal_gate_lines_ignores_negated_disclaimers_and_project_ids():
    clean_goal = "\n".join([
        "# Project North Star",
        "- **C0 diagnostic calibrator**: 用于标定结论强度，不作为早期探索的阻断门禁。",
        "- Keep GOAL pure (no workflow gates).",
        "| 验收关键（均含 C0 旁路检验） |",
    ])
    assert doctor.find_goal_gate_lines(clean_goal) == []

    # Negative mutation: real workflow gate tokens or positive gate requirements MUST still flag
    dirty_goal = "\n".join([
        "# Project North Star",
        "- Must pass card_gate and prereg.launch.sealed before any training.",
        "- 实验必须满足 80% 准确率硬门槛才能合并。",
        "- Even if noted as 不作为门禁, running pytest here is a process gate.",
    ])
    hits = doctor.find_goal_gate_lines(dirty_goal)
    assert [h["line"] for h in hits] == [2, 3, 4]
