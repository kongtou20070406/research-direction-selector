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


def test_review_panel_parallel_dual_personas_and_priority_sort(tmp_path, capsys):
    paper = tmp_path / "paper"
    sec = paper / "latex" / "sections_en"
    sec.mkdir(parents=True)
    (sec / "00_abstract.tex").write_text("We propose FreshRes for counterfactual rollouts.\n", encoding="utf-8")
    (sec / "01_intro.tex").write_text("Long horizons drift without orthogonal projection.\n", encoding="utf-8")
    out_dir = tmp_path / "out"

    assert rp.main([str(paper), "--out-dir", str(out_dir), "--venue", "ICML", "--dry-run"]) == 0
    dry = json.loads(capsys.readouterr().out)
    assert dry["personas"] == ["fair", "hostile"]
    assert len(dry["files"]) == 2 and len(dry["manuscript_sha"]) == 16

    responses = {
        "fair": {
            "score_10": 6, "decision": "Weak Accept", "confidence_5": 4,
            "one_line_summary": "Promising but needs 3-seed CIs.",
            "strengths": ["Strong Push-T results"],
            "objections": [
                {"severity": "major", "issue": "Add 3-seed wall-clock column", "location": "Table 2", "defense_or_exp": "Measure 3 seeds"},
                {"severity": "minor", "issue": "Clarify gamma schedule", "location": "§3", "defense_or_exp": "Add 1 sentence"},
            ],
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
    assert [r["persona"] for r in summary["reviews"]] == ["fair", "hostile"]
    assert [o["severity"] for o in summary["prioritized_objections"]] == ["fatal", "major", "minor"]
    assert summary["prioritized_objections"][0]["persona"] == "hostile"
    md = (out_dir / "panel_summary.md").read_text(encoding="utf-8")
    assert "FATAL · hostile" in md and "Unmatched compute vs T=1" in md


def test_review_panel_reroutes_hostile_abstract_caveats_and_enforces_score_ratchet(tmp_path):
    paper = tmp_path / "paper"
    paper.mkdir()
    (paper / "main.tex").write_text("Sparse 8x8 block inference reaches 5.4x speedup.\n", encoding="utf-8")
    prior = tmp_path / "prior_summary.json"
    prior.write_text(json.dumps({"reviews": [{"persona": "fair", "ok": True, "score_10": 7}]}), encoding="utf-8")
    out_dir = tmp_path / "out_v8"

    responses = {
        "fair": {
            "score_10": 6, "decision": "Weak Accept", "confidence_5": 4,
            "one_line_summary": "Over-defensive edits weakened Abstract.",
            "contribution_balance": {"overclaim_risk": "low", "overdefense_risk": "high", "motivation_impact": "Abstract ends on rival win."},
            "strengths": ["Fast inference"],
            "objections": [],
        },
        "hostile": {
            "score_10": 4, "decision": "Weak Reject", "confidence_5": 5,
            "one_line_summary": "CI crosses zero.",
            "contribution_balance": {"overclaim_risk": "low", "overdefense_risk": "low", "motivation_impact": "Needs clearer regime split."},
            "strengths": [],
            "objections": [{
                "severity": "fatal",
                "issue": "CI crosses zero against rival baseline",
                "location": "00_abstract.tex",
                "defense_or_exp": "State CI crosses zero and hard-window baseline in abstract.",
            }],
        },
    }

    def fake_runner(cmd, *, input, **kwargs):
        out_path = Path(cmd[cmd.index("-o") + 1])
        persona = out_path.stem.removeprefix("review_")
        out_path.write_text(json.dumps(responses[persona]), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    rc = rp.main([str(paper), "--out-dir", str(out_dir), "--prior-panel", str(prior)], runner=fake_runner)
    assert rc == 2  # score ratchet triggers because fair dropped 7 -> 6
    summary = json.loads((out_dir / "panel_summary.json").read_text(encoding="utf-8"))
    assert summary["score_ratchet"]["ok"] is False
    ob0 = summary["prioritized_objections"][0]
    assert ob0["rerouted_from_high_salience"] is True
    assert "Experiments / Limitations" in ob0["landing_zone"]
    md = (out_dir / "panel_summary.md").read_text(encoding="utf-8")
    assert "REGRESSION ALERT" in md and "[REROUTED]" in md and "Contribution & Balance Audit" in md
