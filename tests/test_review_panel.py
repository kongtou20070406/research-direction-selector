"""Tests for skills/paper-write/scripts/review_panel.py."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("review_panel", ROOT / "skills/paper-write/scripts/review_panel.py")
rp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rp)


def test_review_panel_parallel_three_personas_and_priority_sort(tmp_path, capsys):
    paper = tmp_path / "paper"
    sec = paper / "latex" / "sections_en"
    sec.mkdir(parents=True)
    (sec / "00_abstract.tex").write_text("We propose FreshRes for counterfactual rollouts.\n", encoding="utf-8")
    (sec / "01_intro.tex").write_text("Long horizons drift without orthogonal projection.\n", encoding="utf-8")
    out_dir = tmp_path / "out"

    assert rp.main([str(paper), "--out-dir", str(out_dir), "--venue", "ICML", "--dry-run"]) == 0
    dry = json.loads(capsys.readouterr().out)
    assert dry["personas"] == ["friendly", "fair", "hostile"]
    assert len(dry["files"]) == 2 and len(dry["manuscript_sha"]) == 16

    responses = {
        "friendly": {
            "score_10": 8, "decision": "Accept", "confidence_5": 4,
            "one_line_summary": "Clean mechanism with solid gains.",
            "strengths": ["Clear Fig 1"],
            "objections": [{"severity": "minor", "issue": "Clarify gamma schedule", "location": "§3", "defense_or_exp": "Add 1 sentence"}],
        },
        "fair": {
            "score_10": 6, "decision": "Weak Accept", "confidence_5": 4,
            "one_line_summary": "Promising but needs 3-seed CIs.",
            "strengths": ["Strong Push-T results"],
            "objections": [{"severity": "major", "issue": "Add 3-seed wall-clock column", "location": "Table 2", "defense_or_exp": "Measure 3 seeds"}],
        },
        "hostile": {
            "score_10": 3, "decision": "Reject", "confidence_5": 5,
            "one_line_summary": "Missing matched-FLOPs non-recurrent baseline.",
            "strengths": [],
            "objections": [{"severity": "fatal", "issue": "Unmatched compute vs T=1", "location": "Table 1", "defense_or_exp": "Run 24-layer equal-FLOPs encoder (1.5h)"}],
        },
    }

    def fake_runner(cmd, *, input, **kwargs):
        assert "-s" in cmd and cmd[cmd.index("-s") + 1] == "read-only"
        out_path = Path(cmd[cmd.index("-o") + 1])
        persona = out_path.stem.removeprefix("review_")
        out_path.write_text("```json\n" + json.dumps(responses[persona]) + "\n```\n", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    rc = rp.main([str(paper), "--out-dir", str(out_dir), "--venue", "ICML"], runner=fake_runner)
    assert rc == 0
    summary = json.loads((out_dir / "panel_summary.json").read_text(encoding="utf-8"))
    assert [o["severity"] for o in summary["prioritized_objections"]] == ["fatal", "major", "minor"]
    assert summary["prioritized_objections"][0]["persona"] == "hostile"
    md = (out_dir / "panel_summary.md").read_text(encoding="utf-8")
    assert "FATAL · hostile" in md and "Unmatched compute vs T=1" in md
