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
    for until, extra_boost, personas, effort, planned_calls in [
        ("2099-01-01", {}, ["calibrated"], "xhigh", 1),
        ("2099-01-01", {"full_review_panel": True}, ["friendly", "fair", "hostile"], "xhigh", 4),
        ("2020-01-01", {}, ["calibrated"], "high", 1),
    ]:
        profile = tmp_path / f"profile-{until}-{len(personas)}.json"
        profile.write_text(json.dumps({"gpt_boost": {"until": until, **extra_boost}}), encoding="utf-8")
        monkeypatch.setenv("RDS_PROFILE", str(profile))
        assert rp.main(args) == 0
        plan = json.loads(capsys.readouterr().out)
        assert plan["personas"] == personas and plan["effort"] == effort
        assert plan["llm_calls_planned"] == planned_calls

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

    assert rp.main([str(paper), "--out-dir", str(out_dir), "--venue", "ICML", "--personas", "fair,hostile", "--dry-run"]) == 0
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

    rc = rp.main([str(paper), "--out-dir", str(out_dir), "--venue", "ICML", "--personas", "fair,hostile"], runner=fake_runner)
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

    rc = rp.main([str(paper), "--out-dir", str(out_dir), "--personas", "fair,hostile", "--prior-panel", str(prior)], runner=fake_runner)
    assert rc == 0  # advisory by default so honest overclaim fixes / LLM jitter never hard-block!
    assert rp.main([str(paper), "--out-dir", str(out_dir), "--personas", "fair,hostile", "--prior-panel", str(prior), "--strict-ratchet"], runner=fake_runner) == 2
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
    rc_v2 = rp.main([str(zh_paper), "--out-dir", str(v2_dir), "--personas", "fair,hostile"], runner=fake_runner)
    assert rc_v2 == 0  # auto-discovered v1 recorded as advisory FAIL without blocking exit code
    assert rp.main([str(zh_paper), "--out-dir", str(v2_dir), "--personas", "fair,hostile", "--strict-ratchet"], runner=fake_runner) == 2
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
    assert rp.main([str(zh_paper), "--out-dir", str(v3_dir), "--personas", "fair,hostile", "--no-ratchet"], runner=fake_runner) == 0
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
    rc_v4 = rp.main([str(zh_paper), "--out-dir", str(v4_dir), "--personas", "fair,hostile", "--prior-panel", str(prior_dir / "panel_summary.json")], runner=fail_fair_runner)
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

    rc_crash = rp.main([str(paper_a), "--out-dir", str(out_reuse), "--personas", "fair,hostile", "--no-ratchet"], runner=crash_runner)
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
    rc_b = rp.main([str(paper_b), "--out-dir", str(out_b), "--venue", "ICML", "--personas", "fair,hostile"], runner=ok_b_runner)
    assert rc_b == 0
    s_b = json.loads((out_b / "panel_summary.json").read_text(encoding="utf-8"))
    assert s_b["score_ratchet"] is None


def test_stage2_ac_calibrator_filters_nitpicks_vetoes_prose_scars_and_calibrates_venue_score(tmp_path):
    paper = tmp_path / "icme_paper"
    paper.mkdir()
    (paper / "main.tex").write_text("Bounded local attention gains +1.55 pp F1 on Roads.\n", encoding="utf-8")
    (paper / "NOTEBOOK.md").write_text("Story Spine: 1) Bounded local score; 2) +1.55 pp Roads F1; 3) Complete-operator scope.\n", encoding="utf-8")
    out_dir = tmp_path / "panel_v1"

    stage1 = {
        "friendly": {
            "score_10": 6,
            "decision": "Weak Accept",
            "confidence_5": 4,
            "one_line_summary": "I would champion this paper for its clean local operator and Roads gain.",
            "contribution_balance": {"overclaim_risk": "low", "overdefense_risk": "low", "motivation_impact": "Clear."},
            "objections": [
                {
                    "severity": "major",
                    "issue": "Ablation changes Q/K normalization, scale, and radial decay together rather than isolating decay.",
                    "location": "Table 2, Roads ablation ladder",
                    "defense_or_exp": "Attribute the +1.35 pp gain to the combined score change in Experiments.",
                }
            ],
        },
        "fair": {
            "score_10": 6,
            "decision": "Weak Accept",
            "confidence_5": 4,
            "one_line_summary": "Credible 3-seed gain, but one AP ranking is reversed in prose.",
            "contribution_balance": {"overclaim_risk": "low", "overdefense_risk": "low", "motivation_impact": "Solid."},
            "objections": [
                {
                    "severity": "major",
                    "issue": "Prose states Cosine-Decay+Null beats Cosine-Decay in AP, contradicting 76.59% vs 76.74% in Table 2.",
                    "location": "§4.2 Roads results",
                    "defense_or_exp": "Fix the AP comparison to identify Cosine-Decay (76.74%) as the AP leader.",
                },
                {
                    "severity": "major",
                    "issue": "Ablation changes Q/K normalization, logit scale, and radial decay together on Table 2 Roads.",
                    "location": "Table 2, Roads ablation ladder",
                    "defense_or_exp": "State once in §4.2 that the ladder measures the combined score operator.",
                },
            ],
        },
        "hostile": {
            "score_10": 4,
            "decision": "Reject",
            "confidence_5": 4,
            "one_line_summary": "Missing separate decay control and test-frame ranking.",
            "contribution_balance": {"overclaim_risk": "high", "overdefense_risk": "high", "motivation_impact": "Device caveats clutter prose."},
            "objections": [
                {
                    "severity": "major",
                    "issue": "Test frames were used to rank variants and +Null CI spans zero.",
                    "location": "00_abstract.tex",
                    "defense_or_exp": "Report both variants together in the abstract and call the ranking exploratory at first mention.",
                },
                {
                    "severity": "major",
                    "issue": "Cross-device training difference between G4 and L4 window baselines.",
                    "location": "Abstract and Tables 2-4",
                    "defense_or_exp": "Label the G4/L4 training-device difference wherever it appears throughout the manuscript.",
                },
                {
                    "severity": "minor",
                    "issue": "Evaluate 3D volumetric medical segmentation as well.",
                    "location": "§4",
                    "defense_or_exp": "Train 3D UNet baselines.",
                },
            ],
        },
    }

    seen_ac_prompt: list[str] = []

    def two_stage_runner(cmd, *, input, **kwargs):
        out_path = Path(cmd[cmd.index("-o") + 1])
        role_key = out_path.stem.removeprefix("review_")
        if role_key in stage1:
            out_path.write_text(json.dumps(stage1[role_key]), encoding="utf-8")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        assert role_key == "ac_calibrator"
        seen_ac_prompt.append(input)
        assert "Story Spine" in input
        # Deliberately pass one toxic prescription as CLARITY_SHIELD to verify Python's mechanical Human-Readability Veto!
        ac_reply = {
            "venue": "ICME",
            "calibrated_score_10": 7.3,
            "projected_score_after_fixes_10": 7.8,
            "calibrated_decision": "Accept",
            "ai_misread_risk": "medium",
            "human_prose_health": "crisp",
            "calibration_rationale": "Solid ICME accept once the single AP reversal typo is corrected; hostile nitpicks quarantined.",
            "descar_directives": [],
            "triaged_objections": [
                {
                    "id": "OB-1",
                    "bucket": "REAL_DEFECT",
                    "severity": "major",
                    "persona": "fair",
                    "issue": "AP ranking typo (76.59% vs 76.74%)",
                    "canonical_home": "§4.2 Roads results",
                    "surgical_action_or_reason": "Correct prose to state Cosine-Decay leads pooled AP (76.74% vs 76.59%).",
                },
                {
                    "id": "OB-2",
                    "bucket": "CLARITY_SHIELD",
                    "severity": "major",
                    "persona": "fair",
                    "issue": "Combined score operator vs isolated radial decay",
                    "canonical_home": "§4.2 Roads ablation ladder",
                    "surgical_action_or_reason": "Tighten one sentence in §4.2 attributing +1.35 pp to the complete score operator.",
                    "net_word_delta_cap": 0,
                },
                {
                    "id": "OB-3",
                    "bucket": "CLARITY_SHIELD",
                    "severity": "major",
                    "persona": "hostile",
                    "issue": "Test-frame variant ranking",
                    "canonical_home": "Abstract",
                    "surgical_action_or_reason": "In the abstract call the ranking exploratory and note CI spans zero.",
                },
                {
                    "id": "OB-4",
                    "bucket": "CLARITY_SHIELD",
                    "severity": "major",
                    "persona": "hostile",
                    "issue": "G4/L4 device tag",
                    "canonical_home": "Experiments",
                    "surgical_action_or_reason": "Label G4/L4 training difference wherever it appears in the manuscript.",
                },
                {
                    "id": "OB-5",
                    "bucket": "HUMAN_TOXIC_NITPICK",
                    "severity": "minor",
                    "persona": "hostile",
                    "issue": "3D volumetric medical segmentation",
                    "canonical_home": "Out of scope",
                    "surgical_action_or_reason": "Out-of-paper scope creep.",
                },
            ],
        }
        out_path.write_text(json.dumps(ac_reply), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    rc = rp.main(
        [str(paper), "--out-dir", str(out_dir), "--venue", "ICME", "--personas", "friendly,fair,hostile"],
        runner=two_stage_runner,
    )
    assert rc == 0 and len(seen_ac_prompt) == 1
    summary = json.loads((out_dir / "panel_summary.json").read_text(encoding="utf-8"))
    ac = summary["ac_triage"]
    assert ac["source"] == "llm_ac_calibrator"
    assert ac["calibrated_score_10"] == 7.3 and ac["projected_score_after_fixes_10"] == 7.8
    assert ac["verdict"] == "SURGICAL_FIX_ONLY"
    # Mechanical Human-Readability Veto MUST quarantine OB-3 ("in the abstract ... exploratory") and OB-4 ("wherever it appears")!
    approved_ids = [x["id"] for x in ac["approved_actions"]]
    quarantined_ids = [x["id"] for x in ac["quarantined_nitpicks"]]
    assert approved_ids == ["OB-1", "OB-2"]
    assert "OB-3" in quarantined_ids and "OB-4" in quarantined_ids and "OB-5" in quarantined_ids
    md = (out_dir / "panel_summary.md").read_text(encoding="utf-8")
    assert "AC Calibrated" in md and "7.3/10" in md
    assert "Approved Surgical Action List" in md and "Quarantined AI Nitpicks" in md


def test_convergence_stop_gate_and_triage_only_recalibration(tmp_path):
    paper = tmp_path / "converged_paper"
    paper.mkdir()
    (paper / "main.tex").write_text("Clean converged manuscript.\n", encoding="utf-8")
    panel_dir = tmp_path / "panels" / "v3"
    panel_dir.mkdir(parents=True)

    # Seed existing Stage-1 persona JSONs (raw hostile=4/10 barking nitpicks, raw fair=6/10)
    (panel_dir / "review_fair.json").write_text(
        json.dumps({"score_10": 6, "decision": "Weak Accept", "one_line_summary": "Sound and well-supported.", "objections": []}),
        encoding="utf-8",
    )
    (panel_dir / "review_hostile.json").write_text(
        json.dumps({
            "score_10": 4,
            "decision": "Reject",
            "one_line_summary": "Still wants extra domains.",
            "objections": [
                {
                    "severity": "major",
                    "issue": "Also test autonomous driving LiDAR.",
                    "location": "§5",
                    "defense_or_exp": "Add LiDAR benchmark.",
                }
            ],
        }),
        encoding="utf-8",
    )

    calls: list[str] = []

    def triage_only_runner(cmd, *, input, **kwargs):
        out_path = Path(cmd[cmd.index("-o") + 1])
        calls.append(out_path.name)
        assert out_path.name == "review_ac_calibrator.json", "Stage-1 personas must NOT re-run under --triage-only"
        out_path.write_text(
            json.dumps({
                "venue": "ICML",
                "calibrated_score_10": 7.4,
                "projected_score_after_fixes_10": 7.4,
                "calibrated_decision": "Accept",
                "ai_misread_risk": "low",
                "human_prose_health": "crisp",
                "calibration_rationale": "All objective claims match tables; single hostile comment is out-of-scope.",
                "descar_directives": [],
                "triaged_objections": [
                    {
                        "id": "OB-1",
                        "bucket": "HUMAN_TOXIC_NITPICK",
                        "severity": "major",
                        "persona": "hostile",
                        "issue": "Also test autonomous driving LiDAR.",
                        "canonical_home": "Out of scope",
                        "surgical_action_or_reason": "Out-of-scope domain demand.",
                    }
                ],
            }),
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    rc = rp.main([str(paper), "--out-dir", str(panel_dir), "--venue", "ICML", "--triage-only"], runner=triage_only_runner)
    assert rc == 0 and calls == ["review_ac_calibrator.json"]
    ac = json.loads((panel_dir / "ac_triage.json").read_text(encoding="utf-8"))
    assert ac["verdict"] == "CONVERGED_STOP_REVISING"
    assert ac["counts"]["real_defects"] == 0 and ac["counts"]["quarantined_nitpicks"] == 1
    md = (panel_dir / "panel_summary.md").read_text(encoding="utf-8")
    assert "CONVERGED — STOP REVISING" in md

    # Also verify DESCAR_ONLY when 0 real defects remain but prose is scarred
    scarred_dir = tmp_path / "panels" / "v4_scarred"
    scarred_dir.mkdir(parents=True)
    (scarred_dir / "review_fair.json").write_text((panel_dir / "review_fair.json").read_text(encoding="utf-8"), encoding="utf-8")

    def descar_runner(cmd, *, input, **kwargs):
        out_path = Path(cmd[cmd.index("-o") + 1])
        out_path.write_text(
            json.dumps({
                "venue": "ICML",
                "calibrated_score_10": 6.8,
                "projected_score_after_fixes_10": 7.3,
                "calibrated_decision": "Accept",
                "ai_misread_risk": "low",
                "human_prose_health": "scarred",
                "calibration_rationale": "Empirical evidence is solid, but 4 repeated G4/L4 disclaimers clutter prose.",
                "descar_directives": ["Delete repeated '(G4 vs L4)' parentheticals outside §4.1 Setup."],
                "triaged_objections": [],
            }),
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    assert rp.main([str(paper), "--out-dir", str(scarred_dir), "--triage-only", "--no-ratchet"], runner=descar_runner) == 0
    ac_scar = json.loads((scarred_dir / "ac_triage.json").read_text(encoding="utf-8"))
    assert ac_scar["verdict"] == "DESCAR_ONLY"
    assert "De-Scar Directive" in (scarred_dir / "panel_summary.md").read_text(encoding="utf-8")


def test_evidence_exceeds_claim_one_vote_veto_and_restore_strength_gate(tmp_path):
    paper = tmp_path / "undersold_paper"
    paper.mkdir()
    # Place a strong Table 4 past 55,000 chars to verify full-paper table extraction never truncates late evidence!
    filler = "Detailed experimental analysis paragraph with clean methodology.\n" * 900
    (paper / "main.tex").write_text(
        "\\begin{abstract}\n"
        "We present an implementation lemma that provides an exploratory ranking on the tested checkpoints.\n"
        "\\end{abstract}\n"
        + filler
        + "\\begin{table}[t]\n\\caption{HRF 3504x2336 3-seed results: +2.25 pp F1, 2.0x speedup, 2.7x lower VRAM.}\n"
        "\\begin{tabular}{lcc} Ours & 82.40 & 3.0 GB \\\\ UNet & 80.15 & 8.25 GB \\end{tabular}\n\\end{table}\n",
        encoding="utf-8",
    )
    out_dir = tmp_path / "panel_undersold"
    seen_prompts: list[str] = []

    def shrink_runner(cmd, *, input, **kwargs):
        out_path = Path(cmd[cmd.index("-o") + 1])
        role = out_path.stem.removeprefix("review_")
        if role in ("fair", "hostile"):
            out_path.write_text(
                json.dumps({
                    "score_10": 6 if role == "fair" else 4,
                    "decision": "Weak Accept",
                    "one_line_summary": "Solid HRF numbers.",
                    "objections": [
                        {
                            "severity": "major",
                            "issue": "Score bound is elementary.",
                            "location": "Proposition 1",
                            "defense_or_exp": "Present Proposition 1 as an implementation lemma for tile scheduling.",
                        }
                    ],
                }),
                encoding="utf-8",
            )
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        seen_prompts.append(input)
        # Verify Table 4 past char 55k was extracted into [VERIFIED EVIDENCE CEILING]
        assert "+2.25 pp F1, 2.0x speedup, 2.7x lower VRAM" in input
        out_path.write_text(
            json.dumps({
                "venue": "ICML",
                "value_alignment": "undersold",
                "calibrated_score_10": 7.1,
                "projected_score_after_fixes_10": 7.9,
                "calibrated_decision": "Accept",
                "ai_misread_risk": "low",
                "human_prose_health": "crisp",
                "calibration_rationale": "Table 4 establishes +2.25 pp / 2.0x / 2.7x on gigapixel HRF, which Abstract severely undersells.",
                "undersold_claims": [
                    {
                        "id": "US-HRF",
                        "issue": "Table 4 proves +2.25 pp F1, 2.0x speedup, and 2.7x lower VRAM on 3504x2336 HRF, omitted from Abstract.",
                        "canonical_home": "Abstract & Introduction Contributions",
                        "surgical_action_or_reason": "Foreground the 3-seed HRF accuracy+speed+memory win directly in Abstract.",
                    }
                ],
                "triaged_objections": [
                    {
                        "id": "OB-1",
                        "bucket": "CLARITY_SHIELD",
                        "severity": "major",
                        "persona": "hostile",
                        "issue": "Score bound framing",
                        "canonical_home": "Proposition 1",
                        "surgical_action_or_reason": "Present Proposition 1 as an implementation lemma for tile scheduling.",
                    }
                ],
            }),
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    assert rp.main([str(paper), "--out-dir", str(out_dir), "--venue", "ICML", "--personas", "fair,hostile"], runner=shrink_runner) == 0
    assert len(seen_prompts) == 1
    ac = json.loads((out_dir / "ac_triage.json").read_text(encoding="utf-8"))
    assert ac["verdict"] == "UNDERSOLD_RESTORE_STRENGTH"
    assert ac["value_alignment"] == "undersold"
    # OB-1 ("present Proposition 1 as an implementation lemma") MUST be one-vote vetoed!
    assert ac["counts"]["vetoed_undershrink"] >= 1
    assert all(x["bucket"] == "RESTORE_STRENGTH" for x in ac["approved_actions"])
    assert any(x["id"] == "US-HRF" for x in ac["approved_actions"])
    md = (out_dir / "panel_summary.md").read_text(encoding="utf-8")
    assert "UNDERSOLD_RESTORE_STRENGTH" in md and "RESTORE_STRENGTH" in md and "VETO_UNDERSHRINK" in md


def test_single_pass_calibrated_6pt_review_and_pdf_input(tmp_path, monkeypatch):
    import fitz

    monkeypatch.setenv("RDS_LOCAL_OVERRIDES", str(tmp_path / "no_overrides.json"))
    pdf_path = tmp_path / "ICME2027_Elliptical.pdf"
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text(
        (50, 72),
        "Oriented Elliptical Attention for Gigapixel Retinal Segmentation\n"
        "Abstract: Trained on 128x128 patches, full-frame 3504x2336 inference\n"
        "reaches 76.56% FOV F1 vs 75.44% disk (+1.12 pp),\n"
        "with ShellRot90 isolating +0.93 pp reach and +0.19 pp orientation.",
    )
    doc.save(str(pdf_path))
    doc.close()

    calls: list[str] = []

    def single_call_runner(cmd, *, input, **kwargs):
        out_path = Path(cmd[cmd.index("-o") + 1])
        calls.append(out_path.name)
        assert "3504x2336" in input and "ShellRot90" in input
        payload = {
            "persona": "calibrated",
            "venue": "ICME",
            "score_6": 5,
            "decision": "Accept",
            "confidence_5": 4,
            "plain_essence": (
                "Trained only on 128x128 crops, the model segments full 8.2-MP retinal images in one pass "
                "using elongated oriented ellipses, per-pixel normalization, and Triton block pruning."
            ),
            "one_line_summary": "Clear deployment value with ShellRot90 cleanly decomposing reach vs orientation.",
            "why_this_score": "ShellRot90 separates +0.93 pp radial reach from +0.19 pp directional alignment plus 2.9%-5.7% lower latency.",
            "de_packaged_audit": {
                "true_core_contributions": [
                    "ShellRot90 intermediate control decomposing radial reach (+0.93 pp) vs coherent orientation (+0.19 pp + sparser tiles)."
                ],
                "packaging_or_distractions": [
                    "Abstract lists geometry, normalization, pruning, and speedups all at once, burying the ShellRot90 takeaway."
                ],
            },
            "value_alignment": "matched",
            "human_prose_health": "crisp",
            "top_focus_edit": "Condense Abstract around the single takeaway: reach drives most F1 gain while orientation cuts sparse compute.",
            "one_lever_for_plus_one": "Pre-fix an anatomical scale rule on held-out datasets to explain/fix the CHASE_DB1 reversal.",
            "ceiling_blockers": [
                {
                    "bucket": "CLARITY_SHIELD",
                    "severity": "major",
                    "issue": "CHASE_DB1 cross-dataset transfer reverses by -1.29 pp under fixed HRF ellipse scale.",
                    "location": "§IV-C",
                    "defense_or_exp": "Clarify vessel-width vs fixed major-axis regime boundary in §IV-C.",
                },
                {
                    "bucket": "CLARITY_SHIELD",
                    "severity": "major",
                    "issue": "Downgrade Proposition 1",
                    "location": "§III",
                    "defense_or_exp": "Present Proposition 1 as an implementation lemma.",
                },
            ],
        }
        out_path.write_text(json.dumps(payload), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    out_dir = tmp_path / "panel_pdf_1call"
    rc = rp.main([str(pdf_path), "--out-dir", str(out_dir), "--venue", "ICME"], runner=single_call_runner)
    assert rc == 0
    # Default MUST execute strictly 1 LLM call total (no separate Stage-2 LLM call)!
    assert calls == ["review_calibrated.json"]
    ac = json.loads((out_dir / "ac_triage.json").read_text(encoding="utf-8"))
    assert ac["source"] == "single_pass_calibrated"
    assert ac["score_6"] == 5 and ac["calibrated_score_10"] == 7.4
    assert ac["counts"]["approved_total"] == 1
    assert ac["counts"]["vetoed_undershrink"] == 1  # second ceiling_blocker vetoed mechanically!
    md = (out_dir / "panel_summary.md").read_text(encoding="utf-8")
    assert "5/6" in md and "De-Packaged 6-Point Venue Review" in md
    assert "Plain-Language Essence" in md and "Top 1 Focus Edit" in md and "Single `+1` Score Lever" in md

    # --triage-only on a single-pass calibrated directory runs in 0 LLM calls!
    assert rp.main([str(pdf_path), "--out-dir", str(out_dir), "--venue", "ICME", "--triage-only"], runner=single_call_runner) == 0
    assert calls == ["review_calibrated.json"]

    # Astra regression checks:
    # (a) Out-of-range scores (9/6, 99/10) are rejected cleanly
    assert rp._normalize_parsed_review({"score_6": 9, "score_10": 99, "decision": "Accept"}, "calibrated") is None
    assert rp._normalize_parsed_review({"score_10": 99, "decision": "Accept"}, "fair") is None
    # (b) 5 RESTORE_STRENGTH wording items MUST NEVER crowd out a REAL_DEFECT (wrong table)!
    triage_overflow = rp._finalize_ac_triage(
        raw_triage={
            "value_alignment": "undersold",
            "calibrated_score_10": 6.2,
            "undersold_claims": [{"id": f"US-{i}", "issue": f"Undersold point {i}"} for i in range(1, 6)],
            "triaged_objections": [
                {
                    "id": "OB-FATAL",
                    "bucket": "REAL_DEFECT",
                    "severity": "fatal",
                    "persona": "calibrated",
                    "issue": "Table 2 mean 76.59% contradicts 76.74% in prose.",
                    "canonical_home": "§4.2",
                    "surgical_action_or_reason": "Fix the reversed AP number.",
                }
            ],
        },
        reviews=[{"persona": "calibrated", "ok": True, "score_10": 6.2}],
        deduped_objections=[],
        venue="ICML",
        tier_key="frontier_ml",
        prior_round_count=0,
        source="single_pass_calibrated",
    )
    assert triage_overflow["counts"]["real_defects"] == 1
    assert triage_overflow["approved_actions"][0]["id"] == "OB-FATAL"
    # (c) --triage-only refuses stale review JSON if manuscript changed
    doc2 = fitz.open()
    p1 = doc2.new_page()
    p1.insert_text((50, 72), "Updated manuscript v2 text.")
    doc2.new_page()  # image-only blank page 2
    doc2.save(str(pdf_path))
    doc2.close()
    extracted_v2, _, _ = rp.collect_manuscript(pdf_path)
    assert "PDF Page 2/2: image-only" in extracted_v2
    assert rp.main([str(pdf_path), "--out-dir", str(out_dir), "--venue", "ICME", "--triage-only"], runner=single_call_runner) == 1


def test_cross_family_default_off_makes_single_call_zero_extra_spend(tmp_path, monkeypatch):
    monkeypatch.setenv("RDS_LOCAL_OVERRIDES", str(tmp_path / "no_overrides.json"))
    prof = tmp_path / "profile.json"
    prof.write_text(
        json.dumps({"models": {"independent-reviewer": "gpt-4o", "cross-family-reviewer": "stepfun/step-5"}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("RDS_PROFILE", str(prof))
    rp.rds_profile._load_cached.cache_clear()

    paper = tmp_path / "paper.md"
    paper.write_text("# Title\n3-seed evaluation achieves +1.8 pp gain over matched baseline.\n", encoding="utf-8")
    out_dir = tmp_path / "out_default"
    calls: list[tuple[str, str]] = []

    def one_call_runner(cmd, *, input, **kwargs):
        model = cmd[cmd.index("-m") + 1]
        out_path = Path(cmd[cmd.index("-o") + 1])
        calls.append((model, out_path.name))
        out_path.write_text(
            json.dumps({
                "persona": "calibrated",
                "venue": "ICML",
                "score_6": 5,
                "decision": "Accept",
                "confidence_5": 4,
                "plain_essence": "Direct 3-seed improvement over matched baseline.",
                "one_line_summary": "Solid empirical result.",
                "why_this_score": "Matched 3-seed baseline with clean formulation.",
                "ceiling_blockers": [],
            }),
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    assert rp.main([str(paper), "--out-dir", str(out_dir), "--venue", "ICML"], runner=one_call_runner) == 0
    assert calls == [("gpt-4o", "review_calibrated.json")]
    assert not (out_dir / "review_cross_family.json").exists()
    summary = json.loads((out_dir / "panel_summary.json").read_text(encoding="utf-8"))
    assert summary["cross_family_comparison"] is None
    assert "Cross-Family Calibration" not in (out_dir / "panel_summary.md").read_text(encoding="utf-8")


def test_cross_family_dual_lineage_comparison_veto_undershrink_and_triage_only(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("RDS_LOCAL_OVERRIDES", str(tmp_path / "no_overrides.json"))
    monkeypatch.delenv("RDS_PROFILE", raising=False)
    monkeypatch.delenv("RDS_CROSS_FAMILY_MODEL", raising=False)
    rp.rds_profile._load_cached.cache_clear()
    # Unresolved role falls back to step-5 (or RDS_CROSS_FAMILY_MODEL when set)
    assert rp._resolve_cross_family_model("cross-family-reviewer") == "step-5"
    monkeypatch.setenv("RDS_CROSS_FAMILY_MODEL", "stepfun/step-5")
    assert rp._resolve_cross_family_model("cross-family-reviewer") == "stepfun/step-5"
    monkeypatch.delenv("RDS_CROSS_FAMILY_MODEL", raising=False)

    prof = tmp_path / "profile.json"
    prof.write_text(
        json.dumps({"models": {"independent-reviewer": "gpt-4o", "cross-family-reviewer": "stepfun/step-5"}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("RDS_PROFILE", str(prof))
    rp.rds_profile._load_cached.cache_clear()

    paper = tmp_path / "paper_cf"
    paper.mkdir()
    (paper / "main.tex").write_text(
        "\\begin{abstract}\n"
        "Recurrent subspace rollout improves 3-seed R2 from 0.71 to 0.89.\n"
        "\\end{abstract}\n"
        "\\begin{table}[t]\\caption{3-seed benchmark: Ours 0.89 vs Baseline 0.71 (+0.18).}\\end{table}\n",
        encoding="utf-8",
    )
    out_dir = tmp_path / "out_cf"

    # Dry-run verifies 2 planned calls and independent openai-gpt vs stepfun lineages
    assert rp.main([str(paper), "--out-dir", str(out_dir), "--venue", "ICML", "--cross-family", "--dry-run"]) == 0
    dry = json.loads(capsys.readouterr().out)
    assert dry["llm_calls_planned"] == 2
    assert dry["cross_family"] is True and dry["cross_model"] == "stepfun/step-5"
    assert dry["lineages"] == {"primary": "openai-gpt", "cross_family": "stepfun"}
    assert dry["lineage_independent"] is True and dry["lineage_warning"] is None

    calls: list[tuple[str, str]] = []

    def dual_family_runner(cmd, *, input, **kwargs):
        model = cmd[cmd.index("-m") + 1]
        out_path = Path(cmd[cmd.index("-o") + 1])
        calls.append((model, out_path.name))
        if out_path.name == "review_calibrated.json":
            payload = {
                "persona": "calibrated",
                "venue": "ICML",
                "score_6": 5,
                "decision": "Accept",
                "confidence_5": 4,
                "plain_essence": "Low-rank recurrent correction lifts multi-step rollout accuracy.",
                "one_line_summary": "Strong 3-seed rollout gain; add wall-clock breakdown in Table 2.",
                "why_this_score": "3-seed +0.18 R2 gain over matched baseline.",
                "ceiling_blockers": [
                    {
                        "bucket": "CLARITY_SHIELD",
                        "severity": "major",
                        "issue": "Table 2 omits per-step wall-clock latency breakdown.",
                        "location": "Table 2",
                        "defense_or_exp": "Report wall-clock latency per rollout step in Table 2.",
                    },
                    {
                        "bucket": "CLARITY_SHIELD",
                        "severity": "minor",
                        "issue": "Clarify damping gamma hyperparameter sensitivity.",
                        "location": "§3.2",
                        "defense_or_exp": "State gamma sensitivity range once in §3.2.",
                    },
                ],
            }
        else:
            assert out_path.name == "review_cross_family.json"
            payload = {
                "persona": "calibrated",
                "venue": "ICML",
                "score_6": 4,
                "decision": "Weak Accept",
                "confidence_5": 4,
                "plain_essence": "Subspace residual loop stabilizes rollout predictions.",
                "one_line_summary": "Credible gain, though Table 2 latency and unseen transfer scope need clarity.",
                "why_this_score": "+0.18 R2 is solid; wall-clock cost and unseen dynamics boundary hold back 5/6.",
                "undersold_claims": [
                    {
                        "id": "US-CF1",
                        "issue": "Abstract omits the 3.2x memory reduction verified in Table 3.",
                        "canonical_home": "Abstract",
                        "surgical_action_or_reason": "Highlight the verified 3.2x memory reduction in Abstract.",
                    }
                ],
                "ceiling_blockers": [
                    {
                        "bucket": "CLARITY_SHIELD",
                        "severity": "major",
                        "issue": "Table 2 lacks per-step wall-clock latency comparison.",
                        "location": "Table 2",
                        "defense_or_exp": "Include per-step wall-clock latency numbers in Table 2.",
                    },
                    {
                        "bucket": "CLARITY_SHIELD",
                        "severity": "major",
                        "issue": "Unseen actuator lag regime underperforms baseline.",
                        "location": "00_abstract.tex",
                        "defense_or_exp": "Note the actuator-lag caveat and baseline gap in the abstract.",
                    },
                    {
                        "bucket": "CLARITY_SHIELD",
                        "severity": "major",
                        "issue": "Isometry proof is elementary.",
                        "location": "Proposition 1",
                        "defense_or_exp": "Present Proposition 1 as an implementation lemma.",
                    },
                    {
                        "bucket": "CLARITY_SHIELD",
                        "severity": "minor",
                        "issue": "Seed note repetition",
                        "location": "§4",
                        "defense_or_exp": "State the 3-seed caveat wherever it appears throughout the manuscript.",
                    },
                ],
            }
        out_path.write_text(json.dumps(payload), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    rc = rp.main([str(paper), "--out-dir", str(out_dir), "--venue", "ICML", "--cross-family", "--no-ratchet"], runner=dual_family_runner)
    assert rc == 0
    capsys.readouterr()
    assert len(calls) == 2
    assert set(calls) == {("gpt-4o", "review_calibrated.json"), ("stepfun/step-5", "review_cross_family.json")}

    cf_raw = json.loads((out_dir / "review_cross_family.json").read_text(encoding="utf-8"))
    assert cf_raw["family_slot"] == "cross_family"
    assert cf_raw["model_used"] == "stepfun/step-5"

    summary = json.loads((out_dir / "panel_summary.json").read_text(encoding="utf-8"))
    cf = summary["cross_family_comparison"]
    assert cf["enabled"] is True and cf["ok"] is True
    assert cf["lineage_independent"] is True
    assert cf["lineages"] == {"primary": "openai-gpt", "cross_family": "stepfun"}
    assert cf["primary"]["score_6"] == 5 and cf["primary"]["score_10"] == 7.4
    assert cf["cross_family"]["score_6"] == 4 and cf["cross_family"]["score_10"] == 6.2
    assert cf["score_delta"] == {"score_6": -1.0, "score_10": -1.2}
    # Shared Table 2 wall-clock blocker matched as consensus; single-family items separated cleanly
    assert cf["counts"]["consensus"] == 1
    assert "wall-clock" in cf["consensus_blockers"][0]["issue"].lower()
    assert cf["counts"]["primary_only"] == 1
    assert cf["counts"]["cross_family_only"] == 2  # US-CF1 (RESTORE_STRENGTH) + rerouted actuator-lag CLARITY_SHIELD
    # VETO_UNDERSHRINK + toxic-prose quarantine + landing-zone isolation enforced on cross_family!
    assert cf["counts"]["cross_vetoed_undershrink"] == 1
    assert cf["counts"]["cross_quarantined_nitpicks"] == 2
    assert any("[VETO_UNDERSHRINK]" in q["surgical_action_or_reason"] for q in cf["quarantined_nitpicks"])
    rerouted_cf = [x for x in cf["cross_family_only_blockers"] if x["bucket"] == "CLARITY_SHIELD"]
    assert len(rerouted_cf) == 1 and rerouted_cf[0]["rerouted_from_high_salience"] is True
    assert len(cf["merged_approved_actions"]) <= rp.MAX_APPROVED_ACTIONS

    md = (out_dir / "panel_summary.md").read_text(encoding="utf-8")
    assert "## Cross-Family Calibration (Primary vs. Secondary Family)" in md
    assert "`openai-gpt`" in md and "`stepfun`" in md
    assert "5/6" in md and "4/6" in md and "score_6: -1" in md
    assert "[VETO_UNDERSHRINK]" in md

    # --triage-only reuses existing review_cross_family.json with zero new LLM calls
    assert rp.main([str(paper), "--out-dir", str(out_dir), "--venue", "ICML", "--triage-only", "--no-ratchet"], runner=dual_family_runner) == 0
    assert len(calls) == 2
    cf_re = json.loads((out_dir / "panel_summary.json").read_text(encoding="utf-8"))["cross_family_comparison"]
    assert cf_re["lineage_independent"] is True and cf_re["counts"]["consensus"] == 1


def test_cross_family_same_lineage_emits_warning(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("RDS_LOCAL_OVERRIDES", str(tmp_path / "no_overrides.json"))
    monkeypatch.delenv("RDS_PROFILE", raising=False)
    rp.rds_profile._load_cached.cache_clear()

    paper = tmp_path / "paper_same.md"
    paper.write_text("# Manuscript\nClean 3-seed evaluation.\n", encoding="utf-8")
    out_dir = tmp_path / "out_same_lineage"

    def same_lineage_runner(cmd, *, input, **kwargs):
        out_path = Path(cmd[cmd.index("-o") + 1])
        out_path.write_text(
            json.dumps({
                "persona": "calibrated",
                "venue": "ICML",
                "score_6": 5,
                "decision": "Accept",
                "confidence_5": 4,
                "plain_essence": "Clean 3-seed method.",
                "one_line_summary": "Accept.",
                "why_this_score": "Solid controls.",
                "ceiling_blockers": [],
            }),
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    rc = rp.main(
        [
            str(paper), "--out-dir", str(out_dir), "--venue", "ICML",
            "--model", "gpt-4o", "--cross-model", "gpt-4.1", "--cross-family", "--no-ratchet",
        ],
        runner=same_lineage_runner,
    )
    captured = capsys.readouterr()
    assert rc == 0
    assert "identical vendor lineage 'openai-gpt'" in captured.err
    summary = json.loads((out_dir / "panel_summary.json").read_text(encoding="utf-8"))
    cf = summary["cross_family_comparison"]
    assert cf["lineage_independent"] is False
    assert cf["lineages"] == {"primary": "openai-gpt", "cross_family": "openai-gpt"}
    assert "openai-gpt" in (cf["warning"] or "")
    assert "Lineage Warning" in (out_dir / "panel_summary.md").read_text(encoding="utf-8")



