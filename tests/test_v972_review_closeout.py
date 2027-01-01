"""v9.7.2 tests: Stanford review readability, ROI triage, auto-wired L5->L1 behavior, and Conclusion outlook."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
for _p in (ROOT / "scripts", ROOT / "skills" / "paper-write" / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from rds.doc import audit_behavior as rds_paper_behavior  # noqa: E402
from rds.doc import review_panel as rds_stanford_review  # noqa: E402


def test_clean_trims_at_sentence_or_word_boundary_never_midword() -> None:
    multi = (
        "The model establishes a clear distinction between local diffusion and global mixing across vision tasks. "
        "The strongest empirical finding is that augmenting the baseline with coarse exchange yields consistent gains "
        "on every evaluated clip without altering parameter counts or memory bounds."
    )
    out = rds_stanford_review._clean(multi, 160)
    assert out.endswith(".")
    assert "The strongest" not in out  # stops cleanly at Sentence 1 boundary, never mid-word!

    single = (
        "This single continuous clause enumerates architectural choices across convolutional backbones, "
        "recurrent token mixers, coarse pooling heads, spectral filters, and calibrated output gates."
    )
    out2 = rds_stanford_review._clean(single, 110)
    assert out2.endswith("...")
    prefix = out2[:-3]
    # Verify final token before '...' is a complete word from the source string
    last_tok = prefix.split()[-1]
    assert f" {last_tok} " in f" {single} " or single.startswith(last_tok)


def test_stanford_review_routes_experiments_sorts_by_roi_and_skips_ghost_claims(tmp_path: Path) -> None:
    payload = {
        "mode": "freeze",
        "archetype": "hybrid",
        "ok": False,
        "consensus_score_6": 4.0,
        "prior_art_count": 5,
        "delta_vs_prior_summary": 0.5,
        "scoreboard": {"delta_vs_best": 0.0},
        "subscores": {"method": 5.0, "novelty": 4.0, "exposition": 4.0, "evidence_validity": 4.0},
        "claim_audit": {
            "unsupported_claims": [
                {"claim_id": "?", "location": "?", "verdict": "", "grounding": "G0", "proposition": ""},
            ]
        },
        "triage": {
            "evidence_blockers": [
                {
                    "location": "Section 4.1",
                    "cheapest_fix": "experiment",
                    "issue": "Full retraining ablation missing.",
                    "fix": "Train a matched 2x2 factorial control on Dataset A.",
                },
                {
                    "location": "Section 4.3",
                    "cheapest_fix": "experiment",
                    "issue": "Cached backend measurement differs.",
                    "fix": "Add a cached-FFT latency measurement on the existing checkpoint.",
                },
                {
                    "location": "Section 4.2",
                    "cheapest_fix": "reaggregate",
                    "issue": "Per-seed rows missing from table.",
                    "fix": "Expose existing per-seed numbers in the appendix table.",
                },
            ],
            "prose_blockers": [
                {
                    "location": "Abstract",
                    "cheapest_fix": "amputate-reframe",
                    "destination": "abstract",
                    "issue": "Mixed populations compressed into one claim.",
                    "fix": "Rewrite the abstract closing around the two matched comparisons.",
                },
                {
                    "location": "Intro P2",
                    "cheapest_fix": "delete",
                    "destination": "introduction",
                    "issue": "Redundant side motivation.",
                    "fix": "Delete the redundant sentence in Intro P2.",
                },
            ],
            "amplify_moves": [
                {
                    "lever": "framing",
                    "action": "Lead with the empirical separation between local reach and global mixing.",
                },
                {
                    "lever": "contrast",
                    "action": "Train one additional local-only control with identical heads and readout.",
                },
            ],
        },
        "reviews": [{"ok": True, "persona": "fair", "summary": "Solid mechanism with clean stability bounds."}],
    }
    md = rds_stanford_review.format_stanford_review(payload, out_dir=tmp_path)
    # Ghost claim skipped: exact 3 real evidence gaps (not 4)
    assert "Resolve 3 Scientific/Evidence Gap(s) First" in md
    assert "Subscores & Baseline Delta**: Method=5 | Novelty=4 | Exposition=4 | Evidence=4 | vs_prior=+0.50" in md
    assert "5 local prior-art dossier entries injected" in md
    assert "No local prior-art dossier entries matched" not in md

    auto_blk = md.split("### AI Auto-Fix Queue", 1)[1].split("### Human Decisions Needed", 1)[0]
    human_blk = md.split("### Human Decisions Needed", 1)[1]
    # Pure framing amplify move stays in AI Auto-Fix; training amplify move MUST NOT enter AI Auto-Fix!
    assert "Lead with the empirical separation" in auto_blk
    assert "Train one additional local-only control" not in auto_blk
    # Human decisions preserve Delete Decision, distinguish Scope Reframe, and sort Tier 0 ahead of Tier 2
    assert "[Delete Decision: Keep / Relocate / Delete]" in human_blk
    assert "ROI Protocol" in human_blk
    assert "Tier 0" in human_blk
    assert "Train a matched 2x2 factorial control" not in human_blk  # Tier 2 deferred behind Tier 0/1 in top-2 cap


def test_write_stanford_report_auto_wires_behavior_scorecard(tmp_path: Path) -> None:
    sdir = tmp_path / "sections"
    sdir.mkdir()
    (sdir / "intro.tex").write_text(
        "\\section{Introduction}\n"
        "Standard attention scales quadratically with sequence length across 2048 pixels. "
        "Existing sparse kernels trade 1.8 dB PSNR for speed on long inputs. "
        "We introduce a bounded local mixer that preserves exact spatial neighborhoods.\n",
        encoding="utf-8",
    )
    tex = tmp_path / "main.tex"
    tex.write_text("\\begin{document}\n\\input{sections/intro}\n\\end{document}\n", encoding="utf-8")
    out = tmp_path / "rev"
    path = rds_stanford_review.write_stanford_report(
        {"mode": "review", "ok": True, "resolved_target": str(tex)},
        out,
    )
    md = path.read_text(encoding="utf-8")
    assert "Prose Style & Reader-Experience Scorecard (L5->L1)" in md
    assert "(0.0 nums/100w)" not in md  # confirms \input{sections/intro} was expanded!


def test_hollow_closure_exempts_concrete_conclusion_outlook_but_catches_fluff() -> None:
    good_concl = (
        "\\begin{document}\n"
        "\\section{Conclusion and Limitations}\n"
        "We introduced a bounded 2D state propagation mixer for high-resolution image restoration. "
        "Our stability certificates currently assume fixed input controls and single-image inference. "
        "Fused BF16 training kernels, matched hybrid baselines, and streaming video restoration remain for future work.\n"
        "\\end{document}\n"
    )
    exp_good = rds_paper_behavior.audit_prose_experience(good_concl)
    assert not any(p["code"] == "EXP-HOLLOW-CLOSURE" for p in exp_good["prescriptions"])

    bad_fluff_concl = (
        "\\begin{document}\n"
        "\\section{Conclusion}\n"
        "We introduced a bounded 2D state propagation mixer for high-resolution image restoration. "
        "Across three benchmarks the operator reduces MACs by 30 percent at matched quality. "
        "Overall, these findings pave the way for future work across broader domains and applications.\n"
        "\\end{document}\n"
    )
    exp_bad = rds_paper_behavior.audit_prose_experience(bad_fluff_concl)
    assert any(p["code"] == "EXP-HOLLOW-CLOSURE" for p in exp_bad["prescriptions"])

    bad_non_concl = (
        "\\begin{document}\n"
        "\\section{Experiments}\n"
        "On CIFAR-10 the proposed layer cuts wall-clock latency from 12 ms to 7 ms. "
        "Memory footprint stays constant across batch sizes from 16 to 128. "
        "Extending these ideas to broader domains remains an avenue for future work.\n"
        "\\end{document}\n"
    )
    exp_non = rds_paper_behavior.audit_prose_experience(bad_non_concl)
    assert any(p["code"] == "EXP-HOLLOW-CLOSURE" for p in exp_non["prescriptions"])


def test_v972_closeout_and_exemplar_docs_codified() -> None:
    gf = (ROOT / "skills" / "paper-write" / "references" / "gates-and-freeze.md").read_text(encoding="utf-8-sig")
    wc = (ROOT / "skills" / "paper-write" / "references" / "writing-craft.md").read_text(encoding="utf-8-sig")
    mg = (ROOT / "skills" / "paper-write" / "references" / "method-story-guide.md").read_text(encoding="utf-8-sig")
    assert "Review-to-Probe Closeout Protocol" in gf
    assert "check existing tables/controls first" in gf.lower()
    assert "2 section-matched exemplars" in wc.lower()
    assert "identity + killing-evidence lock" in wc.lower()
    assert "a/b/c page-limit cut options" in mg.lower()


def test_dual_read_theory_note_and_ai_state_directory_skip(tmp_path: Path) -> None:
    from rds.doc import audit_prose as ar

    # Positive: Dual-Read Theory Note with clean Top Intuition + dense exact math/CLI/paths in Middle/Bottom MUST PASS!
    theory_md = (
        "---\n"
        "type: theory\n"
        "status: Open Conjecture\n"
        "---\n"
        "# Dual-Phase Contraction Bound\n\n"
        "- **Status**: Open Conjecture (strong numerical support)\n"
        "- **Core Picture**: Bounded local updates contract on flat regions while remaining active along edges.\n"
        "- **Minimal Positive / Counterexample**: Holds on 1D step edges; breaks if group norm omits epsilon floor.\n"
        "- **What this does NOT prove**: Input-dependent Jacobian contraction across arbitrary nonlinear backbones.\n\n"
        "## Exact Skeleton & Explicit Assumptions\n\n"
        "Assume fixed inputs $x \\in \\mathbb{R}^{H \\times W}$ and bounded weights $\\|W\\|_1 < 1$.\n"
        "$$h_{k+1} = (1 - \\alpha) h_k + \\alpha \\mathcal{A}(W) h_k$$\n\n"
        "## AI Continuation Anchors & Dead Ends\n\n"
        "- Script: `python proofs/verify_bounds.py --seed 42 --fp32 --steps 500 --lr 1e-3 --out runs/v2_s42_fp32`\n"
        "- Dead ends: `exp1_v2_no_clip_s42`, `run2_v3_ortho_fp32`, `probe3_s42_ablat_norm`, `sweep4_v1_bf16_lr1e3`\n"
    )
    res_good = ar.audit_archive_markdown(theory_md, name="contraction_theory.md")
    assert res_good["audience"] == "dual_theory"
    assert res_good["ok"] is True, res_good

    # Negative: Theory note whose TOP intuition block dumps a raw log wall MUST STILL FAIL!
    bad_top = (
        "---\ntype: theory\n---\n# Broken Theory Note\n\n"
        "2026-12-24 10:00:01 INFO start\n2026-12-24 10:00:02 INFO step=1 loss=0.9\n"
        "2026-12-24 10:00:03 INFO step=2 loss=0.8\n2026-12-24 10:00:04 INFO step=3 loss=0.7\n"
        "2026-12-24 10:00:05 INFO step=4 loss=0.6\n2026-12-24 10:00:06 INFO step=5 loss=0.5\n\n"
        "## Exact Skeleton\n$$x = y$$\n"
    )
    res_bad = ar.audit_archive_markdown(bad_top, name="bad_theory.md")
    assert res_bad["audience"] == "dual_theory" and res_bad["ok"] is False

    # Directory scan skips pure AI-facing state files (`STATUS.md`, `NOTEBOOK.md`, `90-自动生成/`)
    (tmp_path / "STATUS.md").write_text("run_id: exp1\n" * 10 + "2026-12-24 10:00:01 INFO ok\n" * 8, encoding="utf-8")
    (tmp_path / "NOTEBOOK.md").write_text("2026-12-24 10:00:01 INFO ok\n" * 8, encoding="utf-8")
    auto_dir = tmp_path / "90-自动生成"
    auto_dir.mkdir()
    (auto_dir / "board.md").write_text("2026-12-24 10:00:01 INFO ok\n" * 8, encoding="utf-8")
    (tmp_path / "contraction_theory.md").write_text(theory_md, encoding="utf-8")
    dres = ar.audit_archive_path(tmp_path)
    assert dres["ok"] is True and dres["files_checked"] == 1
    assert set(dres["skipped_ai_state"]) == {"STATUS.md", "NOTEBOOK.md"}

    # Docs codify the 3-audience split and Dual-Read Theory Note
    tc = (ROOT / "skills" / "research-gate" / "references" / "theory-construction.md").read_text(encoding="utf-8-sig")
    rl = (ROOT / "skills" / "research-lead" / "SKILL.md").read_text(encoding="utf-8-sig")
    assert "Dual-Read Theory Note" in tc and "Top — Human Intuition" in tc and "Bottom — AI Continuation Anchors" in tc
    assert "Machine State vs. Persisted Docs" in rl and "Machine state" in rl


def test_skill_system_audit_fixes(tmp_path: Path, monkeypatch) -> None:
    import rds_cli
    from rds.doc import review_readers as section_brief
    import skill_router

    # 1. `rds sync` invokes `sync_commands_cli()` before checking sync status
    calls: list[str] = []

    class _FakeSync:
        def auto_upgrade_local_profile(self):
            calls.append("upgrade")

        def sync_commands_cli(self):
            calls.append("commands")
            return 0

        def sync_copies(self):
            calls.append("copies")

        def main(self, argv):
            calls.append("status")
            return 0

    monkeypatch.setattr(rds_cli, "_sync", _FakeSync())
    monkeypatch.setattr(rds_cli.shutil, "which", lambda _cmd: None)
    assert rds_cli._cmd_sync([]) == 0
    assert calls == ["upgrade", "commands", "copies", "status"]

    # 2. `skill_router.match_skills` honors declarative `subroutes[].exclude`
    sdir = tmp_path / "skills" / "demo"
    sdir.mkdir(parents=True)
    (sdir / "triggers.json").write_text(
        json.dumps({
            "keywords": ["demo-topic"],
            "subroutes": [{
                "id": "sub1", "label": "sub", "keywords": ["sub-key"], "exclude": ["skip-sub"],
                "ref": "SKILL.md", "then": "run sub",
            }],
        }),
        encoding="utf-8",
    )
    h_pos = skill_router.match_skills("demo-topic with sub-key", skills_dir=tmp_path / "skills")
    assert h_pos and [s["id"] for s in h_pos[0]["subroutes"]] == ["sub1"]
    h_exc = skill_router.match_skills("demo-topic with sub-key and skip-sub", skills_dir=tmp_path / "skills")
    assert h_exc and h_exc[0]["subroutes"] == []

    # 3. Bare "压缩包" no longer hijacks `research-gate`, and handoff subroute uses 4-column handoff
    assert not any(h["skill"] == "research-gate" for h in skill_router.match_skills("帮我解开这个压缩包里的照片"))
    rg_trig = json.loads((ROOT / "skills" / "research-gate" / "triggers.json").read_text(encoding="utf-8-sig"))
    ho = next(s for s in rg_trig["subroutes"] if s["id"] == "handoff")
    assert "4-column" in ho["then"] and "5-part" not in ho["then"]

    # 4. Figure 1 caption length matches writing-craft (`<= 120 words main`), and figure-craft checks prose parity
    fig_card = section_brief.build_brief("figure1")["cards"][0]
    assert any("<= 120 words main" in m for m in fig_card["moves"])
    fig_sk = (ROOT / "skills" / "paper-figure-craft" / "SKILL.md").read_text(encoding="utf-8-sig")
    assert "citing prose" in fig_sk and "--tex-root" in fig_sk

    # 5. Track 3 routing works with default formative review (not solely `--scored`)
    pw_sk = (ROOT / "skills" / "paper-write" / "SKILL.md").read_text(encoding="utf-8-sig")
    assert "--scored" in pw_sk and "method & structure hold" in pw_sk
