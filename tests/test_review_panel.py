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


def test_review_panel_applies_active_boost_defaults(tmp_path, capsys, monkeypatch):
    paper = tmp_path / "paper.md"
    paper.write_text("# Manuscript\nAn abstract for review.\n", encoding="utf-8")
    monkeypatch.delenv("RDS_LOCAL_OVERRIDES", raising=False)
    args = [str(paper), "--out-dir", str(tmp_path / "out"), "--dry-run"]
    for until, personas, effort in [
        ("2099-01-01", ["friendly", "fair", "hostile"], "xhigh"),
        ("2020-01-01", ["fair", "hostile"], "high"),
    ]:
        profile = tmp_path / f"profile-{until}.json"
        profile.write_text(json.dumps({"gpt_boost": {"until": until}}), encoding="utf-8")
        monkeypatch.setenv("RDS_PROFILE", str(profile))
        assert rp.main(args) == 0
        plan = json.loads(capsys.readouterr().out)
        assert plan["personas"] == personas and plan["effort"] == effort

    monkeypatch.setenv("RDS_PROFILE", str(tmp_path / "profile-2099-01-01.json"))
    assert rp.main([*args, "--personas", "friendly", "--effort", "medium"]) == 0
    explicit = json.loads(capsys.readouterr().out)
    assert explicit["personas"] == ["friendly"] and explicit["effort"] == "medium"


def test_review_panel_parallel_dual_personas_and_priority_sort(tmp_path, capsys):
    paper = tmp_path / "paper"
    sec = paper / "latex" / "sections_en"
    sec.mkdir(parents=True)
    (sec / "00_abstract.tex").write_text("We propose ModelX for counterfactual rollouts.\n", encoding="utf-8")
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
            "strengths": ["Strong benchmark results"],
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


def test_review_panel_auto_ratchet_fatal_overclaim_input_expand_and_zh_fallback(tmp_path):
    # 1. Expand \input{tables/auto_table} + Chinese-only sections_zh fallback
    zh_paper = tmp_path / "zh_paper"
    sec_zh = zh_paper / "sections_zh"
    tbl_dir = zh_paper / "tables"
    sec_zh.mkdir(parents=True)
    tbl_dir.mkdir(parents=True)
    (tbl_dir / "auto_table.tex").write_text("Ours & 0.912 \\\\\n", encoding="utf-8")
    (sec_zh / "05_experiments.tex").write_text(
        "\\section{实验}\n\\input{tables/auto_table}\n", encoding="utf-8"
    )
    text, files, _ = rp.collect_manuscript(zh_paper)
    assert files == ["sections_zh/05_experiments.tex"]
    assert "Ours & 0.912" in text

    # 2. Invalid --prior-panel fails upfront BEFORE invoking any LLM runner
    calls: list[str] = []

    def never_called(cmd, *, input, **kwargs):
        calls.append("called")
        raise AssertionError("runner should not be invoked on invalid --prior-panel")

    rc_bad = rp.main(
        [str(zh_paper), "--out-dir", str(tmp_path / "panels" / "v1"), "--prior-panel", str(tmp_path / "missing.json")],
        runner=never_called,
    )
    assert rc_bad == 1 and calls == []

    # 3. Auto-discover latest prior panel under out_dir.parent; fatal overclaim NOT rerouted;
    #    05_conclusion.tex plural caveat IS rerouted; fair ranks ahead of hostile at equal severity.
    panels = tmp_path / "panels"
    prior_dir = panels / "v1"
    prior_dir.mkdir(parents=True)
    (prior_dir / "panel_summary.json").write_text(
        json.dumps({
            "target": str(zh_paper.resolve()),
            "venue": "ICML",
            "created_at": "2026-12-03T10:00:00+00:00",
            "reviews": [{"persona": "fair", "ok": True, "score_10": 7}],
        }),
        encoding="utf-8",
    )
    responses = {
        "fair": {
            "score_10": "6/10", "decision": "Weak Accept", "confidence_5": 4,
            "one_line_summary": "Needs clearer scaling ablation.",
            "strengths": ["Clear formulation"],
            "objections": [
                {"severity": "major", "issue": "Add scaling curve", "location": "Table 2", "defense_or_exp": "Plot H=1..32"},
            ],
        },
        "hostile": {
            "score_10": 4, "decision": "Weak Reject", "confidence_5": 5,
            "one_line_summary": "Abstract overclaims speed.",
            "strengths": [],
            "objections": [
                {
                    "severity": "fatal",
                    "issue": "Abstract claims faster than baseline, but Table 3 shows slower.",
                    "location": "00_abstract.tex",
                    "defense_or_exp": "Correct the false speed claim in Abstract.",
                },
                {
                    "severity": "major",
                    "issue": "Add limitations and caveats comparing against stronger baselines where our model underperforms.",
                    "location": "05_conclusion.tex",
                    "defense_or_exp": "Discuss limitations in Conclusions.",
                },
            ],
        },
    }
    captured_kwargs: list[dict] = []

    def fake_runner(cmd, *, input, **kwargs):
        captured_kwargs.append(kwargs)
        out_path = Path(cmd[cmd.index("-o") + 1])
        persona = out_path.stem.removeprefix("review_")
        preamble = "\\section{Abstract}: Here is my JSON review:\n"
        out_path.write_text(preamble + json.dumps(responses[persona]), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    v2_dir = panels / "v2"
    rc_v2 = rp.main([str(zh_paper), "--out-dir", str(v2_dir)], runner=fake_runner)
    assert rc_v2 == 2  # auto-discovered v1 (fair 7 -> 6)
    summary_v2 = json.loads((v2_dir / "panel_summary.json").read_text(encoding="utf-8"))
    assert summary_v2["score_ratchet"]["status"] == "FAIL"
    assert summary_v2["score_ratchet"]["current_scores"]["fair"] == 6.0
    obs = summary_v2["prioritized_objections"]
    assert obs[0]["severity"] == "fatal" and obs[0]["rerouted_from_high_salience"] is False
    # At equal severity ("major"), fair ranks ahead of hostile
    assert [o["persona"] for o in obs[1:]] == ["fair", "hostile"]
    assert obs[2]["rerouted_from_high_salience"] is True
    assert "Experiments / Limitations" in obs[2]["landing_zone"]
    if rp.os.name == "nt":
        assert all(kw.get("creationflags") == getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) for kw in captured_kwargs)

    # 4. --no-ratchet skips auto-discovered prior panel
    v3_dir = panels / "v3"
    assert rp.main([str(zh_paper), "--out-dir", str(v3_dir), "--no-ratchet"], runner=fake_runner) == 0
    assert json.loads((v3_dir / "panel_summary.json").read_text(encoding="utf-8"))["score_ratchet"] is None

    # 5. Missing fair score marks ratchet INCOMPLETE (not PASS) and saves panel_summary.json
    def fail_fair_runner(cmd, *, input, **kwargs):
        out_path = Path(cmd[cmd.index("-o") + 1])
        persona = out_path.stem.removeprefix("review_")
        if persona == "fair":
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="timeout")
        out_path.write_text(json.dumps(responses[persona]), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    v4_dir = panels / "v4"
    rc_v4 = rp.main([str(zh_paper), "--out-dir", str(v4_dir), "--prior-panel", str(prior_dir / "panel_summary.json")], runner=fail_fair_runner)
    assert rc_v4 == 1
    summary_v4 = json.loads((v4_dir / "panel_summary.json").read_text(encoding="utf-8"))
    assert summary_v4["score_ratchet"]["status"] == "INCOMPLETE"
    assert summary_v4["score_ratchet"]["ok"] is False
    assert "INCOMPLETE" in (v4_dir / "panel_summary.md").read_text(encoding="utf-8")


def test_v752_review_panel_rejects_empty_or_stale_and_scopes_auto_ratchet_by_paper(tmp_path):
    paper_a = tmp_path / "paper_a"
    paper_b = tmp_path / "paper_b"
    paper_a.mkdir()
    paper_b.mkdir()
    (paper_a / "main.tex").write_text("Paper A text.\n", encoding="utf-8")
    (paper_b / "main.tex").write_text("Paper B text.\n", encoding="utf-8")

    # 1. P0 #5: non-zero exit with '{}' OR stale prior file in reused out_dir must NOT return PANEL OK.
    out_reuse = tmp_path / "reuse_out"
    out_reuse.mkdir()
    (out_reuse / "review_fair.json").write_text(
        json.dumps({"score_10": 8, "decision": "Accept", "one_line_summary": "Stale prior report"}),
        encoding="utf-8",
    )

    def crash_runner(cmd, *, input, **kwargs):
        out_path = Path(cmd[cmd.index("-o") + 1])
        persona = out_path.stem.removeprefix("review_")
        if persona == "fair":
            # Crash before writing out_path -> stale file was removed, so ok MUST be False!
            return subprocess.CompletedProcess(cmd, 1, stdout="{}", stderr="boom")
        out_path.write_text("{}", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="{}", stderr="")

    rc_crash = rp.main([str(paper_a), "--out-dir", str(out_reuse), "--no-ratchet"], runner=crash_runner)
    assert rc_crash == 1
    s_crash = json.loads((out_reuse / "panel_summary.json").read_text(encoding="utf-8"))
    assert all(r["ok"] is False for r in s_crash["reviews"])
    assert (out_reuse / "review_fair.prev.json").is_file()

    # 2. P1 #5: Sibling panel_summary.json for Paper A (score 7) or without target must NOT block Paper B (score 6).
    panels = tmp_path / "shared_panels"
    (panels / "paper_a_v1").mkdir(parents=True)
    (panels / "paper_a_v1" / "panel_summary.json").write_text(
        json.dumps({
            "target": str(paper_a.resolve()),
            "venue": "ICML",
            "created_at": "2026-12-03T10:00:00+00:00",
            "reviews": [{"persona": "fair", "ok": True, "score_10": 7}],
        }),
        encoding="utf-8",
    )
    (panels / "untagged").mkdir(parents=True)
    (panels / "untagged" / "panel_summary.json").write_text(
        json.dumps({
            "created_at": "2026-12-03T11:00:00+00:00",
            "reviews": [{"persona": "fair", "ok": True, "score_10": 8}],
        }),
        encoding="utf-8",
    )

    def ok_b_runner(cmd, *, input, **kwargs):
        out_path = Path(cmd[cmd.index("-o") + 1])
        persona = out_path.stem.removeprefix("review_")
        payload = {"score_10": 6 if persona == "fair" else 4, "decision": "Weak Accept", "one_line_summary": "Solid."}
        out_path.write_text(json.dumps(payload), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    out_b = panels / "paper_b_v1"
    rc_b = rp.main([str(paper_b), "--out-dir", str(out_b), "--venue", "ICML"], runner=ok_b_runner)
    assert rc_b == 0
    s_b = json.loads((out_b / "panel_summary.json").read_text(encoding="utf-8"))
    assert s_b["score_ratchet"] is None
