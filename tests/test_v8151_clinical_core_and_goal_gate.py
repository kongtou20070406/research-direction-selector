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


def test_root_cause_and_physical_limit_maxims_hard_coded():
    maxim_root = (
        "Do the hard, right thing. Refuse workarounds, face the pain, fix the root cause. "
        "Caches, timeouts, limits, and caps are crutches until the code is fast enough."
    )
    maxim_perf = (
        "Push performance to physical limits. On hot paths and at scale, never accept the first working result. "
        "Compute hardware limits in bandwidth, cycles, cores, or frame time, iterate aggressively toward them, "
        "and keep only measured wins. Keep rare edge-case bug fixes simple."
    )

    charter = (ROOT / "CHARTER.md").read_text(encoding="utf-8")
    assert maxim_root in charter
    assert maxim_perf in charter
    assert "Root-Cause Engineering & Physical Hardware Limits" in charter

    taste_md = (ROOT / "skills" / "research-gate" / "references" / "scientific-taste.md").read_text(encoding="utf-8")
    assert "## 6. Root-Cause Engineering & Physical Hardware Limits" in taste_md
    assert maxim_root in taste_md and maxim_perf in taste_md

    compact = rds_taste.build_taste_block(compact=True, anchor_limit=0)
    assert "Root-cause & physical limits" in compact
    assert "bandwidth/cycle/core/frame" in compact
    assert len(compact.encode("utf-8")) <= 1400
    full = rds_taste.build_taste_block(compact=False, anchor_limit=0)
    assert maxim_root in full and maxim_perf in full

    plugin_agents = (ROOT / "plugins" / "rds" / "rules" / "AGENTS.md").read_bytes()
    plugin_txt = plugin_agents.decode("utf-8")
    assert len(plugin_agents) <= 2480
    assert len(plugin_txt.splitlines()) <= 60
    assert "8. **Root-cause & physical limits**" in plugin_txt
    assert "workarounds" in plugin_txt and "bandwidth/cycle/core/frame" in plugin_txt and "measured wins" in plugin_txt

    root_agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    assert len(root_agents.splitlines()) <= 60
    assert ".rds/context_graph/" in root_agents and "rds memory graph" in root_agents
    assert "NOTEBOOK.md" not in root_agents and "DECISIONS.md" not in root_agents
    assert "Root-cause engineering & physical limits" in root_agents
