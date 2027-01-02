"""v9.7.2 tests: Dual-Read Theory Note archive audit & skill router subroute exclusions (PR #551 trimmed)."""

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

    bad_top = (
        "---\ntype: theory\n---\n# Broken Theory Note\n\n"
        "2026-12-24 10:00:01 INFO start\n2026-12-24 10:00:02 INFO step=1 loss=0.9\n"
        "2026-12-24 10:00:03 INFO step=2 loss=0.8\n2026-12-24 10:00:04 INFO step=3 loss=0.7\n"
        "2026-12-24 10:00:05 INFO step=4 loss=0.6\n2026-12-24 10:00:06 INFO step=5 loss=0.5\n\n"
        "## Exact Skeleton\n$$x = y$$\n"
    )
    res_bad = ar.audit_archive_markdown(bad_top, name="bad_theory.md")
    assert res_bad["audience"] == "dual_theory" and res_bad["ok"] is False

    (tmp_path / "STATUS.md").write_text("run_id: exp1\n" * 10 + "2026-12-24 10:00:01 INFO ok\n" * 8, encoding="utf-8")
    (tmp_path / "NOTEBOOK.md").write_text("2026-12-24 10:00:01 INFO ok\n" * 8, encoding="utf-8")
    auto_dir = tmp_path / "90-自动生成"
    auto_dir.mkdir()
    (auto_dir / "board.md").write_text("2026-12-24 10:00:01 INFO ok\n" * 8, encoding="utf-8")
    (tmp_path / "contraction_theory.md").write_text(theory_md, encoding="utf-8")
    dres = ar.audit_archive_path(tmp_path)
    assert dres["ok"] is True and dres["files_checked"] == 1
    assert set(dres["skipped_ai_state"]) == {"STATUS.md", "NOTEBOOK.md"}

    tc = (ROOT / "skills" / "research-gate" / "references" / "theory-construction.md").read_text(encoding="utf-8-sig")
    rl = (ROOT / "skills" / "research-lead" / "SKILL.md").read_text(encoding="utf-8-sig")
    assert "Dual-Read Theory Note" in tc and "Top — Human Intuition" in tc and "Bottom — AI Continuation Anchors" in tc
    assert "Machine State vs. Persisted Docs" in rl and "Machine state" in rl


def test_skill_system_audit_fixes(tmp_path: Path) -> None:
    from rds.doc import review_readers as section_brief
    import skill_router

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

    assert not any(h["skill"] == "research-gate" for h in skill_router.match_skills("帮我解开这个压缩包里的照片"))
    rg_trig = json.loads((ROOT / "skills" / "research-gate" / "triggers.json").read_text(encoding="utf-8-sig"))
    ho = next(s for s in rg_trig["subroutes"] if s["id"] == "handoff")
    assert "4-column" in ho["then"] and "5-part" not in ho["then"]

    fig_card = section_brief.build_brief("figure1")["cards"][0]
    assert any("<= 120 words main" in m for m in fig_card["moves"])
    fig_sk = (ROOT / "skills" / "paper-figure-craft" / "SKILL.md").read_text(encoding="utf-8-sig")
    assert "citing prose" in fig_sk and "--tex-root" in fig_sk

    pw_sk = (ROOT / "skills" / "paper-write" / "SKILL.md").read_text(encoding="utf-8-sig")
    assert "--scored" in pw_sk and "method & structure hold" in pw_sk
