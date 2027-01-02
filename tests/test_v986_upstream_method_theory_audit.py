"""Tests for v9.8.6 upstream method-unity & Lakatos theory-elevation audits + 0-token drift hooks."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
for _p in (ROOT / "scripts", ROOT / "skills" / "paper-write" / "scripts", ROOT / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from rds.memory import taste as experience_brief  # noqa: E402
import rds_cli  # noqa: E402
from rds.solve import audit as rra  # noqa: E402
import skill_router  # noqa: E402
import test_doc_hygiene  # noqa: E402


def test_scan_upstream_drift_positive_and_negative(tmp_path: Path) -> None:
    now = 1_700_000_000.0
    # 1. Clean repo -> zero drift signals
    clean = tmp_path / "clean_proj"
    (clean / "models").mkdir(parents=True)
    (clean / "GOAL.md").write_text("# Goal\nSolve X.\n", encoding="utf-8")
    (clean / "models" / "core.py").write_text(
        "class Core:\n    def forward(self, x, use_gate=True):\n        return x\n",
        encoding="utf-8",
    )
    d_clean = rra.scan_upstream_drift(clean, now=now)
    assert d_clean["signals"] == [] and d_clean["drift_sig"] == ""

    # 2. Patchwork bloat + baroque theory drift + zero falsification smell
    dirty = tmp_path / "dirty_proj"
    (dirty / "models").mkdir(parents=True)
    (dirty / "theory").mkdir(parents=True)
    (dirty / "ledger").mkdir(parents=True)
    (dirty / "GOAL.md").write_text("# Goal\nUnify recurrence.\n", encoding="utf-8")
    (dirty / "models" / "bloated.py").write_text(
        "class BloatedModel:\n"
        "    def __init__(self, use_aux_head=True, use_extra_gate=True, enable_clip=True):\n"
        "        self.use_aux_head = use_aux_head\n"
        "    def forward(self, x, with_fallback=False, aux_loss=False, add_skip=True, enable_decay=True):\n"
        "        return x\n",
        encoding="utf-8",
    )
    emp = dirty / "ledger" / "eval_report.json"
    emp.write_text('{"acc": 0.8}\n', encoding="utf-8")
    os.utime(emp, (now - 10_000, now - 10_000))
    for i in range(4):
        tf = dirty / "theory" / f"formula_{i}.lean"
        tf.write_text(f"theorem thm_{i} : True := trivial\n", encoding="utf-8")
        os.utime(tf, (now - 100 + i, now - 100 + i))
    (dirty / "program.json").write_text(
        json.dumps({"propositions": [{"id": f"P{i}", "status": "unproven"} for i in range(5)]}),
        encoding="utf-8",
    )
    d_dirty = rra.scan_upstream_drift(dirty, now=now)
    joined = "\n".join(d_dirty["signals"])
    assert "[PATCHWORK_BLOAT]" in joined
    assert "[BAROQUE_THEORY_DRIFT]" in joined
    assert "[ZERO_FALSIFICATION_SMELL]" in joined
    assert d_dirty["drift_sig"]

    # Negative: fresh empirical receipt clears BAROQUE_THEORY_DRIFT; 1 falsified clears ZERO_FALSIFICATION_SMELL
    os.utime(emp, (now - 10, now - 10))
    (dirty / "program.json").write_text(
        json.dumps({"propositions": [{"id": "P0", "status": "falsified"}] + [{"id": f"P{i}", "status": "unproven"} for i in range(1, 5)]}),
        encoding="utf-8",
    )
    d_fixed = rra.scan_upstream_drift(dirty, now=now)
    assert d_fixed["baroque_theory_drift"]["triggered"] is False
    assert d_fixed["zero_falsification_smell"]["triggered"] is False


def test_audit_module_charter_caps() -> None:
    for rel, max_l in (
        ("rds/solve/audit.py", 1_000),
        ("rds/kernel/cli_ops.py", 830),
        ("rds/doc/review.py", 1_000),
        ("rds/memory/taste.py", 1_000),
    ):
        lines = (ROOT / rel).read_text(encoding="utf-8-sig").splitlines()
        assert len(lines) <= max_l, (rel, len(lines), max_l)

    over = [
        (i + 1, len(ln))
        for i, ln in enumerate((ROOT / "rds" / "solve" / "audit.py").read_text(encoding="utf-8-sig").splitlines())
        if len(ln) > 180
    ]
    assert over == [], f"rds/solve/audit.py lines >180c: {over}"

    rg_skill = ROOT / "skills" / "research-gate" / "SKILL.md"
    assert len(rg_skill.read_bytes()) <= 3_584
    assert len(rg_skill.read_text(encoding="utf-8-sig").splitlines()) <= 60
    assert test_doc_hygiene.check_skill_total_loc_budget(ROOT) == []


def test_zero_falsification_smell_respects_notebook(tmp_path: Path) -> None:
    nb_proj = tmp_path / "nb_falsif"
    nb_proj.mkdir()
    bullets = "\n".join(f"- Hypothesis H{i} open." for i in range(6))
    (nb_proj / "NOTEBOOK.md").write_text(f"# Notes\n{bullets}\n## Dead Ends\n- Auxiliary head falsified.\n", encoding="utf-8")
    assert rra.scan_upstream_drift(nb_proj)["zero_falsification_smell"]["triggered"] is False
    # Negative counterpart: 6+ bullets with zero falsification cues triggers smell
    nb_bad = tmp_path / "nb_no_falsif"
    nb_bad.mkdir()
    (nb_bad / "NOTEBOOK.md").write_text(f"# Notes\n{bullets}\n", encoding="utf-8")
    assert rra.scan_upstream_drift(nb_bad)["zero_falsification_smell"]["triggered"] is True
