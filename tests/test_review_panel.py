"""Dedicated unit tests for the slim single-pass 6-point review_panel.py."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("review_panel", ROOT / "skills/paper-write/scripts/review_panel.py")
rp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rp)


def _sample_review(
    *,
    persona: str = "calibrated",
    score_6: int | float = 5,
    decision: str = "Accept",
    claim_alignment: str = "matched",
    undersold_points: list[str] | None = None,
    blockers: list[dict] | None = None,
) -> dict:
    return {
        "persona": persona,
        "venue": "ICML",
        "plain_essence": "The paper predicts multi-step rollouts with a low-rank recurrent update that stays stable over long horizons.",
        "core_contributions": ["Zero-residual cancellation keeps fixed points exact across 256 rollout steps."],
        "clutter_or_distractions": ["Drop repeated setup disclaimers from figure captions."],
        "score_6": score_6,
        "decision": decision,
        "confidence_5": 4,
        "why_this_score": "Table 1 shows +0.18 R2 over matched 3-seed baselines with identical parameter budget.",
        "claim_alignment": claim_alignment,
        "undersold_points": undersold_points or [],
        "blockers": blockers or [],
        "top_focus_edit": "Open the Abstract with the +0.18 R2 multi-step gain before listing implementation pieces.",
        "one_lever_for_plus_one": "Add a matched-FLOPs non-recurrent baseline on the hardest environment.",
    }


def test_default_single_call_ignores_boost_full_panel_hijack_and_dry_run(tmp_path, capsys, monkeypatch):
    paper = tmp_path / "paper.md"
    paper.write_text("# Manuscript\nAn abstract for review.\n", encoding="utf-8")
    monkeypatch.delenv("RDS_LOCAL_OVERRIDES", raising=False)
    args = [str(paper), "--out-dir", str(tmp_path / "out"), "--dry-run"]

    # Even when boost sets full_review_panel=True, default remains 1 calibrated LLM call.
    for tag, boost_cfg, expected_effort in [
        ("enabled", {"enabled": True, "full_review_panel": True}, "xhigh"),
        ("legacy_date_only", {"until": "2099-01-01", "full_review_panel": True}, "high"),
    ]:
        prof = tmp_path / f"prof_{tag}.json"
        prof.write_text(json.dumps({"gpt_boost": boost_cfg}), encoding="utf-8")
        monkeypatch.setenv("RDS_PROFILE", str(prof))
        rp.rds_profile._load_cached.cache_clear()
        assert rp.main(args) == 0
        plan = json.loads(capsys.readouterr().out)
        assert plan["personas"] == ["calibrated"]
        assert plan["llm_calls_planned"] == 1
        assert plan["effort"] == expected_effort

    assert rp.main([*args, "--personas", "hostile", "--effort", "medium"]) == 0
    explicit = json.loads(capsys.readouterr().out)
    assert explicit["personas"] == ["hostile"]
    assert explicit["effort"] == "medium"
    assert explicit["llm_calls_planned"] == 1


def test_single_pass_6pt_schema_stop_signal_and_round_advisory(tmp_path, monkeypatch):
    monkeypatch.setenv("RDS_LOCAL_OVERRIDES", str(tmp_path / "none.json"))
    monkeypatch.delenv("RDS_PROFILE", raising=False)
    rp.rds_profile._load_cached.cache_clear()

    paper = tmp_path / "paper.md"
    paper.write_text("# Title\n3-seed evaluation achieves +1.8 pp gain over matched baseline.\n", encoding="utf-8")
    panels = tmp_path / "panels"

    # 1. Clean matched review with only a clarity blocker -> ready_to_freeze=True (strictly 1 call).
    calls: list[str] = []

    def make_runner(payload: dict):
        def _run(cmd, *, input, **kwargs):
            assert "-s" in cmd and cmd[cmd.index("-s") + 1] == "read-only"
            out_path = Path(cmd[cmd.index("-o") + 1])
            calls.append(out_path.name)
            out_path.write_text("```json\n" + json.dumps(payload) + "\n```\n", encoding="utf-8")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return _run

    clean_payload = _sample_review(
        score_6=5,
        blockers=[{
            "kind": "clarity",
            "severity": "major",
            "location": "§3.2",
            "issue": "Define gamma once before Eq. 2.",
            "minimal_fix": "Add one phrase defining gamma in §3.2.",
        }],
    )
    out_r1 = panels / "r1"
    assert rp.main([str(paper), "--out-dir", str(out_r1), "--venue", "ICML"], runner=make_runner(clean_payload)) == 0
    assert calls == ["review_calibrated.json"]
    s1 = json.loads((out_r1 / "panel_summary.json").read_text(encoding="utf-8"))
    assert s1["stop_signal"]["ready_to_freeze"] is True
    assert s1["stop_signal"]["action"] == "freeze"
    assert s1["stop_signal"]["round_number"] == 1
    assert s1["reviews"][0]["score_6"] == 5
    assert "score_10" not in s1["reviews"][0]
    md1 = (out_r1 / "panel_summary.md").read_text(encoding="utf-8")
    assert "5/6" in md1 and "Plain Essence" in md1 and "Top Focus Edit" in md1 and "One Lever for +1" in md1

    # 2. Undersold alignment OR major factual_defect blocks ready_to_freeze -> action == "revise".
    undersold_payload = _sample_review(
        score_6=4,
        decision="Weak Accept",
        claim_alignment="undersold",
        undersold_points=["Table 3 verifies 2.7x lower memory, omitted from the Abstract."],
    )
    out_r2 = panels / "r2"
    assert rp.main([str(paper), "--out-dir", str(out_r2), "--venue", "ICML", "--no-ratchet"], runner=make_runner(undersold_payload)) == 0
    s2 = json.loads((out_r2 / "panel_summary.json").read_text(encoding="utf-8"))
    assert s2["stop_signal"]["ready_to_freeze"] is False
    assert s2["stop_signal"]["action"] == "revise"
    assert s2["stop_signal"]["round_number"] == 2
    assert "Round 2" in (s2["stop_signal"]["round_advisory"] or "")

    # 3. Round 3 (2 prior rounds) advises stopping after round 2, and factual_defect blocks freeze.
    defect_payload = _sample_review(
        score_6=4,
        decision="Weak Accept",
        blockers=[{
            "kind": "factual_defect",
            "severity": "major",
            "location": "§4.2",
            "issue": "Prose cites 76.59% as higher than 76.74% in Table 2.",
            "minimal_fix": "Fix the prose comparison in §4.2 to match Table 2.",
        }],
    )
    out_r3 = panels / "r3"
    assert rp.main([str(paper), "--out-dir", str(out_r3), "--venue", "ICML", "--no-ratchet"], runner=make_runner(defect_payload)) == 0
    s3 = json.loads((out_r3 / "panel_summary.json").read_text(encoding="utf-8"))
    assert s3["stop_signal"]["ready_to_freeze"] is False
    assert s3["stop_signal"]["blocking_count"] == 1
    assert s3["stop_signal"]["round_number"] == 3
    assert "stop after round 2" in (s3["stop_signal"]["round_advisory"] or "").lower()

    # 4. Out-of-range scores and empty JSON objects are cleanly rejected.
    assert rp._normalize_review({"score_6": 0, "decision": "Reject"}, "calibrated") is None
    assert rp._normalize_review({"score_6": 7, "decision": "Strong Accept"}, "calibrated") is None
    assert rp._normalize_review({}, "calibrated") is None


def test_cross_family_lineage_comparison_and_same_lineage_warning(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("RDS_LOCAL_OVERRIDES", str(tmp_path / "none.json"))
    monkeypatch.delenv("RDS_PROFILE", raising=False)
    monkeypatch.delenv("RDS_CROSS_FAMILY_MODEL", raising=False)
    rp.rds_profile._load_cached.cache_clear()

    # Unmapped cross-family-reviewer stays portable role alias unless env or profile maps it.
    assert rp._resolve_cross_family_model("cross-family-reviewer") == "cross-family-reviewer"
    monkeypatch.setenv("RDS_CROSS_FAMILY_MODEL", "claude-sonnet-4-5")
    assert rp._resolve_cross_family_model("cross-family-reviewer") == "claude-sonnet-4-5"
    monkeypatch.delenv("RDS_CROSS_FAMILY_MODEL", raising=False)

    prof = tmp_path / "profile.json"
    prof.write_text(
        json.dumps({"models": {"independent-reviewer": "gpt-4o", "cross-family-reviewer": "claude-sonnet-4-5"}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("RDS_PROFILE", str(prof))
    rp.rds_profile._load_cached.cache_clear()

    paper = tmp_path / "paper_cf.tex"
    paper.write_text("\\section{Abstract}\n3-seed rollout improves R2 from 0.71 to 0.89.\n", encoding="utf-8")
    out_dir = tmp_path / "out_cf"

    assert rp.main([str(paper), "--out-dir", str(out_dir), "--venue", "ICML", "--cross-family", "--dry-run"]) == 0
    dry = json.loads(capsys.readouterr().out)
    assert dry["llm_calls_planned"] == 2
    assert dry["cross_family"] is True and dry["cross_model"] == "claude-sonnet-4-5"
    assert dry["lineages"] == {"primary": "openai-gpt", "cross_family": "anthropic-claude"}
    assert dry["lineage_independent"] is True and dry["lineage_warning"] is None

    calls: list[tuple[str, str]] = []

    def dual_runner(cmd, *, input, **kwargs):
        model = cmd[cmd.index("-m") + 1]
        out_path = Path(cmd[cmd.index("-o") + 1])
        calls.append((model, out_path.name))
        if out_path.name == "review_calibrated.json":
            payload = _sample_review(
                score_6=5,
                decision="Accept",
                blockers=[
                    {
                        "kind": "missing_evidence",
                        "severity": "major",
                        "location": "Table 2",
                        "issue": "Table 2 omits per-step wall-clock latency breakdown.",
                        "minimal_fix": "Add per-step wall-clock latency column to Table 2.",
                    },
                    {
                        "kind": "clarity",
                        "severity": "minor",
                        "location": "§3.2",
                        "issue": "Clarify gamma sensitivity range.",
                        "minimal_fix": "State sensitivity range once in §3.2.",
                    },
                ],
            )
        else:
            assert out_path.name == "review_cross_family.json"
            payload = _sample_review(
                score_6=4,
                decision="Weak Accept",
                claim_alignment="undersold",
                undersold_points=["Abstract omits the verified 3.2x memory savings from Table 3."],
                blockers=[
                    {
                        "kind": "missing_evidence",
                        "severity": "major",
                        "location": "Table 2",
                        "issue": "Table 2 lacks per-step wall-clock latency comparison.",
                        "minimal_fix": "Report per-step wall-clock latency in Table 2.",
                    },
                    {
                        "kind": "missing_evidence",
                        "severity": "major",
                        "location": "§5.3",
                        "issue": "Unseen actuator delay regime is not tested.",
                        "minimal_fix": "Add a brief limitation note in §7 Limitations.",
                    },
                ],
            )
        out_path.write_text(json.dumps(payload), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    assert rp.main([str(paper), "--out-dir", str(out_dir), "--venue", "ICML", "--cross-family", "--no-ratchet"], runner=dual_runner) == 0
    capsys.readouterr()
    assert set(calls) == {("gpt-4o", "review_calibrated.json"), ("claude-sonnet-4-5", "review_cross_family.json")}

    summary = json.loads((out_dir / "panel_summary.json").read_text(encoding="utf-8"))
    cf = summary["cross_family_comparison"]
    assert cf["enabled"] is True and cf["ok"] is True
    assert cf["lineage_independent"] is True
    assert cf["consensus_score_6"] == 4.5 and cf["score_delta_6"] == -1.0
    assert len(cf["shared_blockers"]) == 1
    assert "wall-clock" in cf["shared_blockers"][0]["issue"].lower()
    assert len(cf["primary_only_blockers"]) == 1
    assert len(cf["cross_family_only_blockers"]) == 1
    assert any("Score gap" in d for d in cf["divergences"])
    assert any("Claim alignment differs" in d for d in cf["divergences"])
    md = (out_dir / "panel_summary.md").read_text(encoding="utf-8")
    assert "## Cross-Family Comparison" in md and "4.5/6" in md and "`anthropic-claude`" in md

    # Same-lineage pair emits warning to stderr and panel_summary.md.
    out_same = tmp_path / "out_same"

    def same_runner(cmd, *, input, **kwargs):
        out_path = Path(cmd[cmd.index("-o") + 1])
        out_path.write_text(json.dumps(_sample_review(score_6=5)), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    rc_same = rp.main(
        [
            str(paper), "--out-dir", str(out_same), "--venue", "ICML",
            "--model", "gpt-4o", "--cross-model", "gpt-4.1", "--cross-family", "--no-ratchet",
        ],
        runner=same_runner,
    )
    captured = capsys.readouterr()
    assert rc_same == 0
    assert "identical vendor lineage 'openai-gpt'" in captured.err
    cf_same = json.loads((out_same / "panel_summary.json").read_text(encoding="utf-8"))["cross_family_comparison"]
    assert cf_same["lineage_independent"] is False
    assert "Lineage Warning" in (out_same / "panel_summary.md").read_text(encoding="utf-8")


def test_native_6pt_prior_panel_ratchet_scoping_and_stale_file_guard(tmp_path):
    paper_a = tmp_path / "paper_a"
    paper_b = tmp_path / "paper_b"
    paper_a.mkdir()
    paper_b.mkdir()
    (paper_a / "main.tex").write_text("Paper A text.\n", encoding="utf-8")
    (paper_b / "main.tex").write_text("Paper B text.\n", encoding="utf-8")

    # 1. Invalid --prior-panel fails upfront BEFORE invoking any runner.
    called = []
    rc_bad = rp.main(
        [str(paper_a), "--out-dir", str(tmp_path / "p_bad"), "--prior-panel", str(tmp_path / "missing.json")],
        runner=lambda *a, **kw: called.append(1),
    )
    assert rc_bad == 1 and called == []

    # 2. Auto-discovered prior panel triggers advisory FAIL (exit 0), strict exit 2, --allow-regression exit 0.
    panels = tmp_path / "panels"
    v1 = panels / "a_v1"
    v1.mkdir(parents=True)
    (v1 / "panel_summary.json").write_text(
        json.dumps({
            "target": str(paper_a.resolve()),
            "venue": "ICML",
            "created_at": "2026-12-03T10:00:00+00:00",
            "reviews": [{"persona": "calibrated", "ok": True, "score_6": 5}],
        }),
        encoding="utf-8",
    )

    def drop_runner(cmd, *, input, **kwargs):
        out_path = Path(cmd[cmd.index("-o") + 1])
        out_path.write_text(json.dumps(_sample_review(score_6=4, decision="Weak Accept")), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    v2 = panels / "a_v2"
    assert rp.main([str(paper_a), "--out-dir", str(v2), "--venue", "ICML"], runner=drop_runner) == 0
    assert rp.main([str(paper_a), "--out-dir", str(v2), "--venue", "ICML", "--strict-ratchet"], runner=drop_runner) == 2
    assert rp.main([str(paper_a), "--out-dir", str(v2), "--venue", "ICML", "--strict-ratchet", "--allow-regression"], runner=drop_runner) == 0
    s_v2 = json.loads((v2 / "panel_summary.json").read_text(encoding="utf-8"))
    assert s_v2["score_ratchet"]["status"] == "FAIL"
    assert s_v2["score_ratchet"]["deltas"] == {"calibrated": -1.0}
    assert "5/6 -> 4/6" in s_v2["score_ratchet"]["regressions"][0]

    # 3. Sibling panel for Paper A does NOT cross-contaminate Paper B; --no-ratchet skips prior panel.
    b_v1 = panels / "b_v1"
    assert rp.main([str(paper_b), "--out-dir", str(b_v1), "--venue", "ICML"], runner=drop_runner) == 0
    assert json.loads((b_v1 / "panel_summary.json").read_text(encoding="utf-8"))["score_ratchet"] is None

    v3 = panels / "a_v3"
    assert rp.main([str(paper_a), "--out-dir", str(v3), "--venue", "ICML", "--no-ratchet"], runner=drop_runner) == 0
    assert json.loads((v3 / "panel_summary.json").read_text(encoding="utf-8"))["score_ratchet"] is None

    # 4. Stale review_calibrated.json in reused out_dir is unlinked and backed up on crash (never reused).
    reuse = tmp_path / "reuse"
    reuse.mkdir()
    (reuse / "review_calibrated.json").write_text(json.dumps(_sample_review(score_6=6)), encoding="utf-8")

    def crash_runner(cmd, *, input, **kwargs):
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="boom")

    assert rp.main([str(paper_a), "--out-dir", str(reuse), "--prior-panel", str(v1 / "panel_summary.json")], runner=crash_runner) == 1
    s_crash = json.loads((reuse / "panel_summary.json").read_text(encoding="utf-8"))
    assert s_crash["reviews"][0]["ok"] is False
    assert s_crash["score_ratchet"]["status"] == "INCOMPLETE"
    assert (reuse / "review_calibrated.prev.json").is_file()


def test_explicit_personas_use_same_6pt_schema_and_sort_blockers(tmp_path):
    paper = tmp_path / "paper.md"
    paper.write_text("# Manuscript\nBaseline comparison.\n", encoding="utf-8")
    out_dir = tmp_path / "out_multi"

    replies = {
        "fair": _sample_review(persona="fair", score_6=4, decision="Weak Accept"),
        "hostile": _sample_review(
            persona="hostile",
            score_6=2,
            decision="Reject",
            blockers=[
                {"kind": "clarity", "severity": "minor", "location": "§2", "issue": "Clarify term.", "minimal_fix": "Define once."},
                {"kind": "factual_defect", "severity": "fatal", "location": "Table 1", "issue": "Row sum mismatch.", "minimal_fix": "Fix sum."},
            ],
        ),
    }

    def multi_runner(cmd, *, input, **kwargs):
        assert '"score_6":' in input and "score_10" not in input
        out_path = Path(cmd[cmd.index("-o") + 1])
        persona = out_path.stem.removeprefix("review_")
        out_path.write_text(json.dumps(replies[persona]), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    assert rp.main([str(paper), "--out-dir", str(out_dir), "--personas", "fair,hostile", "--no-ratchet"], runner=multi_runner) == 0
    summary = json.loads((out_dir / "panel_summary.json").read_text(encoding="utf-8"))
    assert [r["persona"] for r in summary["reviews"]] == ["fair", "hostile"]
    hostile_blockers = summary["reviews"][1]["blockers"]
    assert [b["severity"] for b in hostile_blockers] == ["fatal", "minor"]
    assert summary["stop_signal"]["ready_to_freeze"] is False

    # Invalid persona name fails cleanly.
    assert rp.main([str(paper), "--out-dir", str(tmp_path / "bad_p"), "--personas", "bogus"]) == 1


def test_multi_backend_rds_profile_forwarding(tmp_path, monkeypatch):
    paper = tmp_path / "paper.md"
    paper.write_text("# Paper\nClean 3-seed numbers.\n", encoding="utf-8")
    monkeypatch.setenv("RDS_LOCAL_OVERRIDES", str(tmp_path / "none.json"))
    monkeypatch.delenv("RDS_PROFILE", raising=False)
    rp.rds_profile._load_cached.cache_clear()

    # 1. magpie backend injects model_provider="magpie"
    seen_cmds: dict[str, list[str]] = {}
    monkeypatch.setenv("RDS_PROVIDER_BACKEND", "magpie")

    def capture_codex(cmd, *, input, **kwargs):
        seen_cmds["magpie"] = list(cmd)
        out_path = Path(cmd[cmd.index("-o") + 1])
        out_path.write_text(json.dumps(_sample_review(score_6=5)), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    assert rp.main([str(paper), "--out-dir", str(tmp_path / "out_magpie"), "--model", "gpt-4o", "--no-ratchet"], runner=capture_codex) == 0
    assert 'model_provider="magpie"' in seen_cmds["magpie"]

    # 2. codex backend omits magpie provider and omits -m for unmapped role alias
    monkeypatch.setenv("RDS_PROVIDER_BACKEND", "codex")

    def capture_clean_codex(cmd, *, input, **kwargs):
        seen_cmds["codex"] = list(cmd)
        out_path = Path(cmd[cmd.index("-o") + 1])
        out_path.write_text(json.dumps(_sample_review(score_6=5)), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    assert rp.main([str(paper), "--out-dir", str(tmp_path / "out_codex"), "--no-ratchet"], runner=capture_clean_codex) == 0
    assert 'model_provider="magpie"' not in seen_cmds["codex"] and "-m" not in seen_cmds["codex"]

    # 3. claude backend uses -p / --tools and materializes stdout into review_calibrated.json
    monkeypatch.setenv("RDS_PROVIDER_BACKEND", "claude")

    def capture_claude(cmd, *, input, **kwargs):
        seen_cmds["claude"] = list(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(_sample_review(score_6=5)), stderr="")

    out_claude = tmp_path / "out_claude"
    assert rp.main([str(paper), "--out-dir", str(out_claude), "--no-ratchet"], runner=capture_claude) == 0
    assert "-p" in seen_cmds["claude"] and "--tools" in seen_cmds["claude"]
    assert json.loads((out_claude / "review_calibrated.json").read_text(encoding="utf-8"))["score_6"] == 5

    # 4. openai-http backend calls /chat/completions via rds_profile.run_agent_exec
    dotenv = tmp_path / ".env"
    dotenv.write_text("OPENAI_API_KEY=sk-test-dummy\nOPENAI_BASE_URL=https://example.invalid/v1\nOPENAI_MODEL=gpt-4o-mini\n", encoding="utf-8")
    monkeypatch.setenv("RDS_PROVIDER_BACKEND", "openai-http")
    monkeypatch.setenv("RDS_DOTENV_FILE", str(dotenv))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    captured_http: dict[str, object] = {}

    class _FakeResp:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return json.dumps({"choices": [{"message": {"content": json.dumps(_sample_review(score_6=5))}}]}).encode("utf-8")

    def fake_urlopen(req, timeout=0):
        captured_http["url"] = req.full_url
        captured_http["model"] = json.loads(req.data.decode("utf-8"))["model"]
        return _FakeResp()

    monkeypatch.setattr(rp.rds_profile.urllib.request, "urlopen", fake_urlopen)
    out_http = tmp_path / "out_http"
    assert rp.main([str(paper), "--out-dir", str(out_http), "--no-ratchet"]) == 0
    assert captured_http["url"] == "https://example.invalid/v1/chat/completions"
    assert captured_http["model"] == "gpt-4o-mini"
    assert json.loads((out_http / "panel_summary.json").read_text(encoding="utf-8"))["reviews"][0]["score_6"] == 5


def test_pdf_and_tex_manuscript_collection_with_input_expansion_and_late_tables(tmp_path):
    import fitz

    # 1. PDF with text page + image-only page
    pdf_path = tmp_path / "paper.pdf"
    doc = fitz.open()
    doc.new_page().insert_text((50, 72), "Oriented Attention achieves 76.56% F1 at 3504x2336.")
    doc.new_page()
    doc.save(str(pdf_path))
    doc.close()

    pdf_text, pdf_files, pdf_sha = rp.collect_manuscript(pdf_path)
    assert pdf_files == ["paper.pdf"] and len(pdf_sha) == 16
    assert "76.56% F1" in pdf_text and "PDF Page 2/2: image-only" in pdf_text

    # 2. TeX \input{} expansion, % comment preservation, sections_zh fallback, and late-table extraction
    zh_paper = tmp_path / "zh_paper"
    (zh_paper / "sections_zh").mkdir(parents=True)
    (zh_paper / "tables").mkdir()
    (zh_paper / "tables" / "main_tbl.tex").write_text("Ours & 0.912 \\\\\n", encoding="utf-8")
    (zh_paper / "sections_zh" / "05_experiments.tex").write_text(
        "% \\input{tables/ignored}\n"
        "\\section{实验}\n"
        + ("常规实验叙述段落。\n" * 60)
        + "\\begin{table}[t]\n\\caption{Late table: +2.25 pp F1.}\n\\input{tables/main_tbl}\n\\end{table}\n",
        encoding="utf-8",
    )
    tex_text, tex_files, _ = rp.collect_manuscript(zh_paper, max_chars=400)
    assert tex_files == ["sections_zh/05_experiments.tex"]
    assert "Ours & 0.912" in tex_text
    assert "+2.25 pp F1" in tex_text
    assert "LATE TABLES & THEOREMS" in tex_text
