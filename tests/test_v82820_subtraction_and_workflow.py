"""End-to-end positive & negative regression suite for RDS v8.28.20 subtraction and 6 live workflow fixes."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for sub in (
    ROOT / "scripts",
    ROOT / "skills" / "paper-write" / "scripts",
    ROOT / "skills" / "paper-figure-craft" / "scripts",
    ROOT / "skills" / "research-lead" / "scripts",
    ROOT / "tests",
):
    if str(sub) not in sys.path:
        sys.path.insert(0, str(sub))

import audit_figure_taste as aft  # noqa: E402
import experience_brief  # noqa: E402
import manuscript_formal as mf  # noqa: E402
import paper_gate as pg  # noqa: E402
import plain_check as pc  # noqa: E402
import rds_cli  # noqa: E402
import rds_cold_read  # noqa: E402
import rds_freshness  # noqa: E402
import rds_frontier  # noqa: E402
import rds_hook_signals  # noqa: E402
import rds_profile  # noqa: E402
import review_panel as rp  # noqa: E402
import review_rubric_lib as rrl  # noqa: E402
import review_triage_lib as rtl  # noqa: E402
import section_brief as sb  # noqa: E402
import skill_router  # noqa: E402
import test_doc_hygiene  # noqa: E402


# ── Fix 1: Stage 0 0-.tex Blueprint Pitch & Non-Blocking Gate-1 Advisory ─────


def test_fix1_stage0_zero_tex_blueprint_pitch_and_advisory_review(tmp_path: Path, capsys) -> None:
    bp_dir = tmp_path / "stage0_proj"
    bp_dir.mkdir()
    (bp_dir / "blueprint.md").write_text(
        "# Title: Zero-Residual State Projection\n\n"
        "## Abstract\nUnconstrained recurrent steps drift off-manifold over long horizons. "
        "We enforce exact zero-residual cancellation so the identity fixed point holds without extra parameters.\n\n"
        "## Figure 1 Storyboard\nHero: 3D manifold trajectory comparing drift vs cancellation.\n",
        encoding="utf-8",
    )

    # 1. prepare_blank_bundle accepts 0-.tex Stage 0 dir ONLY with allow_blueprint=True (blocked in review/freeze!)
    with pytest.raises(ValueError):
        rp.prepare_blank_bundle(bp_dir, out_dir=tmp_path / "bundle_blocked")
    bundle = rp.prepare_blank_bundle(bp_dir, out_dir=tmp_path / "bundle_out", allow_blueprint=True)
    assert bundle["source_files"] == ["blueprint.md"]
    assert Path(bundle["manuscript_file"]).name == "paper.md"

    # 1b. In allow_blueprint=True, blueprint.md beats stray fig1.pdf (and does NOT auto-render stray fig1.pdf as manuscript pages!); repo meta docs & ambiguous .md rejected
    (bp_dir / "fig1.pdf").write_bytes(b"%PDF-1.4\n")
    bundle_vs_pdf = rp.prepare_blank_bundle(bp_dir, out_dir=tmp_path / "bundle_bp_pdf", allow_blueprint=True)
    assert bundle_vs_pdf["source_files"] == ["blueprint.md"] and bundle_vs_pdf["rendered_pages"] == 0

    meta_only = tmp_path / "meta_only"
    meta_only.mkdir()
    (meta_only / "AGENTS.md").write_text("# Agents\n", encoding="utf-8")
    (meta_only / "README.md").write_text("# Readme\n", encoding="utf-8")
    (meta_only / "NOTEBOOK.md").write_text("# Notebook\n", encoding="utf-8")
    with pytest.raises(ValueError):
        rp.prepare_blank_bundle(meta_only, out_dir=tmp_path / "meta_out", allow_blueprint=True)

    ambig_md = tmp_path / "ambig_md"
    ambig_md.mkdir()
    (ambig_md / "draft_a.md").write_text("# Draft A\n", encoding="utf-8")
    (ambig_md / "draft_b.md").write_text("# Draft B\n", encoding="utf-8")
    with pytest.raises(ValueError):
        rp.prepare_blank_bundle(ambig_md, out_dir=tmp_path / "ambig_out", allow_blueprint=True)

    # 2. `rds pitch <dir> --dry-run` succeeds cleanly on 0-.tex blueprint dir
    rc_pitch = rds_cli.main(["pitch", str(bp_dir), "--dry-run"])
    _ = capsys.readouterr()
    assert rc_pitch == 0

    # 3. 45s Cold-Advisor prompt asks for Mamba and ViT advisor and exact 5 JSON keys
    prompt = rp.build_pitch_prompt("Blueprint excerpt", venue="ICML")
    assert "Mamba and ViT" in prompt
    for key in ("open_problem", "why_prior_fail", "one_change", "lab_bookkeeping", "ready_to_draft"):
        assert f'"{key}"' in prompt
    for removed_key in ("memorable_hook", "exhibit_gaps", "abstract_four_beats"):
        assert removed_key not in prompt

    # 4. Negative: empty directory with 0 .tex/.pdf/.md still fails cleanly with ValueError
    empty_dir = tmp_path / "empty_paper"
    empty_dir.mkdir()
    with pytest.raises(ValueError):
        rp.prepare_blank_bundle(empty_dir, out_dir=tmp_path / "empty_bundle")

    # 5. Late Gate-1 check in `rds review` is a non-blocking advisory (no exit 2 on missing pitch)
    pdir = tmp_path / "draft"
    pdir.mkdir()
    (pdir / "main.tex").write_text("\\section{Intro}\nClean draft.\n", encoding="utf-8")
    rc_rev = rds_cli.main(["review", str(pdir), "--dry-run"])
    _ = capsys.readouterr()
    assert rc_rev == 0

    # 6. Strict 5-key pitch schema validation rejects malformed LLM replies (`ok=False`, `schema_error`, `ready_to_draft=False`)
    for bad_reply in (
        {"open_problem": "P", "why_prior_fail": "W", "one_change": "C", "lab_bookkeeping": [], "ready_to_draft": "true"},
        {"open_problem": "", "why_prior_fail": "W", "one_change": "C", "lab_bookkeeping": [], "ready_to_draft": True},
        {"open_problem": "P", "why_prior_fail": "W", "one_change": "C", "lab_bookkeeping": "not-a-list", "ready_to_draft": True},
        {"open_problem": "P", "why_prior_fail": "W", "one_change": "C", "extra": 1, "lab_bookkeeping": [], "ready_to_draft": True},
    ):
        def _bad_runner(cmd, _rep=bad_reply, **kw):
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(_rep), stderr="")

        bad_res = rp.run_pitch(
            bp_dir,
            out_dir=tmp_path / f"bad_pitch_{abs(hash(json.dumps(bad_reply, sort_keys=True))) % 10000}",
            venue="ICML",
            model="m",
            effort="high",
            timeout=30,
            runner=_bad_runner,
        )
        assert bad_res["ok"] is False and bad_res.get("schema_error") and bad_res["pitch"]["ready_to_draft"] is False


# ── Fix 2: Real panel_summary Compact Formatting & Clean Deletions ───────────


def test_fix2_real_compact_digest_and_deleted_bloat_absent(tmp_path: Path, capsys) -> None:
    # 1. All 7 deleted bloated/broken scripts stay absent
    deleted = (
        "skills/paper-write/scripts/paper_prose_ratchet.py",
        "skills/paper-write/scripts/paper_numeric_profile.py",
        "skills/paper-write/scripts/paper_body_hygiene.py",
        "skills/paper-write/scripts/paper_subagent_pack.py",
        "skills/paper-figure-craft/scripts/figure_eye_flow.py",
        "skills/paper-figure-craft/scripts/figure_views.py",
        "skills/paper-figure-craft/scripts/joint_figure_audit.py",
    )
    for rel in deleted:
        assert not (ROOT / rel).exists(), f"Deleted script reappeared: {rel}"

    # 2. format_review_compact reads REAL panel_summary.json keys (never method=? or 0 blockers)
    real_panel = {
        "ok": True,
        "mode": "review",
        "tier": "all",
        "review_round": 2,
        "consensus_score_6": 4.6,
        "subscores": {"method": 5.0, "novelty": 4.5, "exposition": 4.2},
        "triage": {
            "recommended_track": "track3_bounded_polish",
            "ai_slop_risk": "low",
            "evidence_blockers": [{"severity": "major", "issue": "Missing seed variance on Task B"}],
            "prose_blockers": [{"severity": "minor", "issue": "Unclear symbol gamma in Sec 3"}],
        },
    }
    digest = rp.format_review_compact(real_panel, out_dir=tmp_path / "rev_out")
    assert "method=5.0" in digest and "novelty=4.5" in digest and "exposition=4.2" in digest
    assert "method=?" not in digest
    assert "Missing seed variance on Task B" in digest
    assert "round=2" in digest

    real_pitch = {
        "ok": True,
        "mode": "pitch",
        "pitch": {
            "open_problem": "Long-horizon drift",
            "why_prior_fail": "Unconstrained residuals accumulate off-manifold error",
            "one_change": "Zero-residual cancellation",
            "lab_bookkeeping": ["internal-run-42"],
            "ready_to_draft": False,
        },
    }
    p_digest = rp.format_review_compact(real_pitch, out_dir=tmp_path / "pitch_out")
    assert "ready_to_draft=False" in p_digest and "internal-run-42" in p_digest

    # 2b. Hardened format_review_compact: collapses embedded newlines, guards non-list lab_bookkeeping, guarantees <=20 physical lines + FULL_REPORT
    noisy_panel = {
        "ok": True,
        "mode": "review",
        "tier": "all",
        "review_round": 2,
        "consensus_score_6": 4.1,
        "subscores": {"method": 4.0, "novelty": 4.2, "exposition": 4.0},
        "triage": {
            "recommended_track": "track2_structural_refactor\nEXTRA_LINE",
            "ai_slop_risk": "low",
            "evidence_blockers": [
                {"severity": "major", "location": "Sec 3\n" + ("X" * 90), "issue": f"Line1\nLine2\nIssue {i}"}
                for i in range(12)
            ],
            "prose_blockers": [
                {"severity": "minor", "location": "Sec 4\nY", "issue": f"Prose\nLine {i}"}
                for i in range(12)
            ],
        },
    }
    noisy_out = rp.format_review_compact(noisy_panel, out_dir=tmp_path / "noisy_out")
    noisy_lines = noisy_out.splitlines()
    assert len(noisy_lines) <= 20, f"format_review_compact exceeded 20 lines ({len(noisy_lines)})"
    assert any("FULL_REPORT:" in ln for ln in noisy_lines)

    bad_bk_pitch = {
        "ok": False,
        "mode": "pitch",
        "pitch": {
            "open_problem": "Line1\nLine2",
            "why_prior_fail": "Why1\nWhy2",
            "one_change": "Change1\nChange2",
            "lab_bookkeeping": "not-a-list\nline2",
            "ready_to_draft": False,
        },
    }
    bad_bk_out = rp.format_review_compact(bad_bk_pitch, out_dir=tmp_path / "bk_out")
    assert len(bad_bk_out.splitlines()) <= 20 and "ready_to_draft=False" in bad_bk_out

    # 3. `rds verify --compact` and `--compact --json` work cleanly without paper_subagent_pack
    pdir = tmp_path / "vpaper"
    pdir.mkdir()
    (pdir / "main.tex").write_text("\\section{Intro}\nClean text with 95\\% score.\n", encoding="utf-8")
    assert rds_cli.main(["verify", str(pdir), "--compact"]) == 0
    txt_out = capsys.readouterr().out
    assert txt_out.startswith("VERIFY_DIGEST [PASS]") and (pdir / ".rds" / "verify_latest.json").is_file()
    assert rds_cli.main(["verify", str(pdir), "--compact", "--json"]) == 0
    js_out = json.loads(capsys.readouterr().out)
    assert js_out["ok"] is True and js_out["full_report"]

    # 4. Deleted `rds fig views` / `rds fig joint` return exit 2 cleanly
    assert rds_cli.main(["fig", "views"]) == 2
    assert rds_cli.main(["fig", "joint"]) == 2
    _ = capsys.readouterr()


# ── Fix 3: Figure Gray-Text Hierarchy Bug & Contact Sheet ────────────────────


def test_fix3_gray_text_palette_hierarchy_and_contact_sheet(tmp_path: Path, capsys) -> None:
    PIL = pytest.importorskip("PIL")
    from PIL import Image, ImageDraw

    img1 = tmp_path / "fig1.png"
    img2 = tmp_path / "fig2.png"
    for p, col in ((img1, (46, 107, 158)), (img2, (192, 90, 59))):
        im = Image.new("RGB", (600, 400), (255, 255, 255))
        ImageDraw.Draw(im).rectangle([50, 50, 550, 350], outline=col, width=4)
        im.save(p)

    # Positive: mpl_nature_style's own baseline & muted palette colors PASS in per-call text/direct labels
    good_py = tmp_path / "good_hierarchy.py"
    good_py.write_text(
        "ax.text(0.1, 0.2, 'Baseline A', color='#7A828A', fontsize=8)\n"
        "ax.text(0.1, 0.4, 'Baseline B', color='#76716C', fontsize=8)\n"
        "ax.text(0.1, 0.6, 'Baseline C', color='#8A929A', fontsize=8)\n"
        "add_direct_label(ax, 0.8, 0.2, 'Muted 1', color='#A0A8B0', fontsize=8)\n"
        "add_direct_label(ax, 0.8, 0.4, 'Muted 2', color='#A39E98', fontsize=8)\n"
        "add_direct_label(ax, 0.8, 0.6, 'Muted 3', color='#B2B8BF', fontsize=8)\n",
        encoding="utf-8",
    )
    ok_res = aft.audit_figure(img1, source_path=good_py)
    assert ok_res["status"] == "PASS", ok_res["blocking_issues"]

    # Negative: rcParams axis/tick/text global ink set to light gray STILL blocks with low_contrast_gray_text
    bad_rc = tmp_path / "bad_rc_gray.py"
    bad_rc.write_text("plt.rcParams['axes.labelcolor'] = '#64748B'\n", encoding="utf-8")
    bad_res = aft.audit_figure(img1, source_path=bad_rc)
    assert bad_res["status"] == "FAIL"
    assert any(b.startswith("low_contrast_gray_text:") for b in bad_res["blocking_issues"])

    # Contact sheet: build_contact_sheet & `rds fig set` (--out, --out=, 0-arg, RGBA white composite, overwrite guard)
    sheet = tmp_path / "set_sheet.png"
    rc = rds_cli.main(["fig", "set", str(img1), str(img2), "--out", str(sheet), "--json"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0 and sheet.is_file() and out["figure_count"] == 2
    assert out["status"] == "CREATED" and out["audit_performed"] is False

    # `--out=<path>` equals form MUST NOT be clobbered by default contact_sheet.png
    sheet_eq = tmp_path / "custom_eq.png"
    rc_eq = rds_cli.main(["fig", "set", str(img1), f"--out={sheet_eq}", "--json"])
    out_eq = json.loads(capsys.readouterr().out)
    assert rc_eq == 0 and sheet_eq.is_file() and Path(out_eq["contact_sheet"]).resolve() == sheet_eq.resolve()

    # 0-arg `rds fig set` auto-discovers figures/ dir & writes contact_sheet.png
    fig_proj = tmp_path / "zero_arg_proj"
    (fig_proj / "figures").mkdir(parents=True)
    Image.new("RGB", (200, 150), (255, 255, 255)).save(fig_proj / "figures" / "fig_a.png")
    orig_cwd = os.getcwd()
    try:
        os.chdir(fig_proj)
        rc_zero = rds_cli.main(["fig", "set", "--json"])
        out_zero = json.loads(capsys.readouterr().out)
    finally:
        os.chdir(orig_cwd)
    assert rc_zero == 0 and (fig_proj / "contact_sheet.png").is_file() and out_zero["figure_count"] == 1
    assert out_zero["status"] == "CREATED" and out_zero["audit_performed"] is False

    # RGBA transparent-black PNG composites cleanly onto white (not black!) in BOTH contact sheet and audit_figure
    rgba_png = tmp_path / "rgba_fig.png"
    im_rgba = Image.new("RGBA", (300, 200), (0, 0, 0, 0))
    ImageDraw.Draw(im_rgba).rectangle([40, 40, 260, 160], outline=(20, 20, 20, 255), width=4)
    im_rgba.save(rgba_png)
    rgba_sheet = aft.build_contact_sheet([rgba_png], tmp_path / "rgba_sheet.png", cols=1, thumb_w=300)
    with Image.open(rgba_sheet) as sh_im:
        assert sh_im.getpixel((5, 5)) == (255, 255, 255)
    rgba_audit = aft.audit_figure(rgba_png)
    assert rgba_audit["metrics"]["border_white_ratio"] == 1.0 and rgba_audit["metrics"]["ink_ratio"] < 0.2

    # Guard rails: empty list, cols/thumb_w strict int >=1 (reject bool/float/str/<1), self-overwrite, hardlink & --json-out collisions, mixing --source
    with pytest.raises(ValueError):
        aft.build_contact_sheet([], tmp_path / "empty_sheet.png")
    for bad_val in (0, -1, True, 1.5, "2"):
        with pytest.raises(ValueError):
            aft.build_contact_sheet([img1], tmp_path / "bad_cols.png", cols=bad_val)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            aft.build_contact_sheet([img1], tmp_path / "bad_w.png", thumb_w=bad_val)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        aft.build_contact_sheet([img1], img1)
    # Hardlink collision guard (output path is a hardlink to an input image)
    hl_img = tmp_path / "fig1_hardlink.png"
    try:
        os.link(img1, hl_img)
    except OSError:
        hl_img = None
    if hl_img is not None:
        with pytest.raises(ValueError):
            aft.build_contact_sheet([img1], hl_img)
    # CLI --json-out collisions with --contact-sheet or input image MUST exit 2 before writing anything
    with pytest.raises(SystemExit) as exc_jc:
        aft.main([str(img1), "--contact-sheet", str(tmp_path / "coll.png"), "--json-out", str(tmp_path / "coll.png")])
    assert exc_jc.value.code == 2 and not (tmp_path / "coll.png").exists()
    with pytest.raises(SystemExit) as exc_ji:
        aft.main([str(img1), "--contact-sheet", str(tmp_path / "ok_sh.png"), "--json-out", str(img1)])
    assert exc_ji.value.code == 2 and not (tmp_path / "ok_sh.png").exists()
    with pytest.raises(SystemExit) as exc_mix:
        aft.main([str(img1), "--contact-sheet", str(tmp_path / "mix.png"), "--source", str(good_py)])
    assert exc_mix.value.code == 2
    _ = capsys.readouterr()

    # Plain-language habits doc count matches H01-H28 (28 empirical habits)
    habits_doc = (ROOT / "skills" / "research-lead" / "references" / "plain-language-and-habits.md").read_text(encoding="utf-8")
    assert "28 empirical habits" in habits_doc and "27 empirical habits" not in habits_doc


# ── Fix 4: Single-Source EN .tex Gate & Deleted check_bilingual_parity ───────


def test_fix4_single_tex_source_gate_and_pure_zh_preservation(tmp_path: Path) -> None:
    assert not hasattr(mf, "check_bilingual_parity")

    # 1. Negative mutation: BOTH EN and ZH .tex trees -> hard single_tex_source error
    dual = tmp_path / "dual_paper"
    (dual / "sections_en").mkdir(parents=True)
    (dual / "sections_zh").mkdir(parents=True)
    (dual / "main.tex").write_text("\\section{Intro}\n\\input{sections_en/intro}\n", encoding="utf-8")
    (dual / "sections_en" / "intro.tex").write_text("\\label{sec:intro}English intro.\n", encoding="utf-8")
    (dual / "sections_zh" / "intro.tex").write_text("\\label{sec:intro}中文引言。\n", encoding="utf-8")
    errs_dual, _, _ = pg.run_readonly_checks(dual, no_sorry=True)
    assert any("single_tex_source" in e for e in errs_dual), errs_dual

    # 2. Positive: `allow_legacy_zh_tex: true` defers cleanly AND sections_zh/ excluded from EN glob (0 dup labels!)
    (dual / "paper_gate.json").write_text(json.dumps({"allow_legacy_zh_tex": True}), encoding="utf-8")
    errs_legacy, _, _ = pg.run_readonly_checks(dual, no_sorry=True)
    assert not any("single_tex_source" in e for e in errs_legacy), errs_legacy
    assert not any("duplicate" in e.lower() and "sec:intro" in e for e in errs_legacy), errs_legacy

    # 3. Positive: `% gate-sorry: single_tex_source` defers cleanly when allow_sorry=True (default)
    (dual / "paper_gate.json").unlink()
    (dual / "main.tex").write_text("% gate-sorry: single_tex_source\n\\section{Intro}\n\\input{sections_en/intro}\n", encoding="utf-8")
    errs_sorry, _, _ = pg.run_readonly_checks(dual, no_sorry=False)
    assert not any("single_tex_source" in e for e in errs_sorry), errs_sorry

    # 4. Positive: pure-Chinese manuscripts (0 EN .tex) MUST PASS single_tex_source & keep wrapper/macros!
    zh_only = tmp_path / "zh_only_paper"
    (zh_only / "sections_zh").mkdir(parents=True)
    (zh_only / "main_zh.tex").write_text("\\section{引言}\n\\input{sections_zh/intro}\n", encoding="utf-8")
    (zh_only / "macros.tex").write_text("\\newcommand{\\ours}{ZeroRes}\n\\newcommand{\\R}{\\mathbb{R}}\n", encoding="utf-8")
    (zh_only / "sections_zh" / "intro.tex").write_text("纯中文论文正文，验证中性宏文件共存不误报。\n", encoding="utf-8")
    errs_zh, _, _ = pg.run_readonly_checks(zh_only, no_sorry=True)
    assert not any("single_tex_source" in e for e in errs_zh), errs_zh
    zh_loaded = {s.rel for s in pg.load_sources(zh_only, {})}
    assert "main_zh.tex" in zh_loaded and "macros.tex" in zh_loaded and "sections_zh/intro.tex" in zh_loaded

    zh_wrapper = tmp_path / "zh_wrapper_paper"
    (zh_wrapper / "sections_zh").mkdir(parents=True)
    (zh_wrapper / "main.tex").write_text(
        "\\documentclass{ctexart}\n\\usepackage{xeCJK}\n\\begin{document}\n\\input{sections_zh/intro}\n\\end{document}\n",
        encoding="utf-8",
    )
    (zh_wrapper / "sections_zh" / "intro.tex").write_text("\\section{引言}\n纯中文正文内容。\n", encoding="utf-8")
    errs_zhw, _, _ = pg.run_readonly_checks(zh_wrapper, no_sorry=True)
    assert not any("single_tex_source" in e for e in errs_zhw), errs_zhw
    zhw_loaded = {s.rel for s in pg.load_sources(zh_wrapper, {})}
    assert "main.tex" in zhw_loaded and "sections_zh/intro.tex" in zhw_loaded

    # 5. Negative: custom `sources` cannot bypass single_tex_source; string `"false"`/`"true"` rejected; substring gate-sorry rejected
    custom_dual = tmp_path / "custom_dual"
    (custom_dual / "manuscript").mkdir(parents=True)
    (custom_dual / "manuscript" / "paper_en.tex").write_text("\\section{Intro}\nThis English draft studies state drift.\n", encoding="utf-8")
    (custom_dual / "manuscript" / "paper_zh.tex").write_text("\\section{引言}\n这是一篇重复的中文手稿正文。\n", encoding="utf-8")
    (custom_dual / "paper_gate.json").write_text(json.dumps({"sources": ["manuscript/*.tex"], "allow_legacy_zh_tex": "false"}), encoding="utf-8")
    errs_c1, _, _ = pg.run_readonly_checks(custom_dual, no_sorry=True)
    assert any("single_tex_source" in e for e in errs_c1), errs_c1

    # String `"true"` must NOT satisfy strict `is True` check!
    (custom_dual / "paper_gate.json").write_text(json.dumps({"sources": ["manuscript/*.tex"], "allow_legacy_zh_tex": "true"}), encoding="utf-8")
    errs_c2, _, _ = pg.run_readonly_checks(custom_dual, no_sorry=True)
    assert any("single_tex_source" in e for e in errs_c2), errs_c2

    # Non-leading substring `% gate-sorry: other_check about single_tex_source` must NOT defer single_tex_source!
    (custom_dual / "paper_gate.json").write_text(json.dumps({"sources": ["manuscript/*.tex"]}), encoding="utf-8")
    (custom_dual / "manuscript" / "paper_en.tex").write_text(
        "% gate-sorry: other_check mention of single_tex_source\n\\section{Intro}\nThis English draft studies state drift.\n",
        encoding="utf-8",
    )
    errs_c3, _, _ = pg.run_readonly_checks(custom_dual, no_sorry=False)
    assert any("single_tex_source" in e for e in errs_c3), errs_c3

    # 6. manuscript_formal.verify_manuscript excludes sections_zh/ and archive/ when EN is active
    scoped = tmp_path / "mf_scoped"
    (scoped / "sections_en").mkdir(parents=True)
    (scoped / "sections_zh").mkdir(parents=True)
    (scoped / "archive").mkdir(parents=True)
    (scoped / "main.tex").write_text("\\section{Intro}\n\\input{sections_en/intro}\n", encoding="utf-8")
    (scoped / "sections_en" / "intro.tex").write_text("Our method achieves 91.2\\% accuracy.\n", encoding="utf-8")
    (scoped / "sections_zh" / "intro.tex").write_text("\\begin{theorem}未证明的旧定理\\end{theorem}\nTODO_PLACEHOLDER\n", encoding="utf-8")
    (scoped / "archive" / "old.tex").write_text("\\begin{theorem}Archived broken theorem\\end{theorem}\n", encoding="utf-8")
    (scoped / "paper_gate.json").write_text(json.dumps({"allow_legacy_zh_tex": True}), encoding="utf-8")
    mf_errs, mf_stats = mf.verify_manuscript(scoped)
    assert all("sections_zh" not in str(e) and "archive" not in str(e) for e in list(mf_errs) + list(mf_stats.get("warnings") or []))
    assert mf_stats["source_files"] == 2 and mf_stats["sections"] == 1


# ── Fix 5: Unified Paper-Root Hash, Hard 2-Round Stop & Single-Pass Rubric ───


def test_fix5_unified_hash_hard_2round_stop_and_single_pass_rubric(tmp_path: Path, capsys, monkeypatch) -> None:
    assert not hasattr(rtl, "reset_review_round_on_compare")
    assert not hasattr(rrl, "run_blind_reconstruction")
    assert not hasattr(rrl, "BLIND_READ_PROMPTS")
    assert "[missing_inference]" in rrl.REVIEW_RUBRIC

    # 1. Unified canonical paper-root hash across main_en.tex, Paper_EN.pdf, sections/intro.tex, plans/blueprint.md, AND paper/latex/ layouts!
    pdir = tmp_path / "paper_ab"
    (pdir / "sections").mkdir(parents=True)
    (pdir / "plans").mkdir(parents=True)
    main_en = pdir / "main_en.tex"
    pdf_en = pdir / "Paper_EN.pdf"
    sub_sec = pdir / "sections" / "intro.tex"
    bp_md = pdir / "plans" / "blueprint.md"
    main_en.write_text("\\section{Intro}\nBody.\n", encoding="utf-8")
    pdf_en.write_bytes(b"%PDF-1.4\n")
    sub_sec.write_text("\\section{Introduction}\nSub.\n", encoding="utf-8")
    bp_md.write_text("# Blueprint\n", encoding="utf-8")

    hdir = tmp_path / "hist"
    hashes = {rtl.history_file_for_target(t, history_dir=hdir) for t in (pdir, main_en, pdf_en, sub_sec, bp_md)}
    assert len(hashes) == 1, hashes

    # 1b. Nested paper/latex/ layout: paper/, blueprint.md, main_en.pdf, paper/latex/, paper/latex/main_en.tex, paper/latex/sections/method.tex all hash identically!
    lproj = tmp_path / "paper_latex_layout"
    (lproj / "latex" / "sections").mkdir(parents=True)
    (lproj / "blueprint.md").write_text("# Blueprint\n", encoding="utf-8")
    (lproj / "main_en.pdf").write_bytes(b"%PDF-1.4\n")
    (lproj / "latex" / "main_en.tex").write_text("\\section{Method}\n", encoding="utf-8")
    (lproj / "latex" / "sections" / "method.tex").write_text("Method body.\n", encoding="utf-8")
    l_hashes = {
        rtl.history_file_for_target(t, history_dir=hdir)
        for t in (
            lproj,
            lproj / "blueprint.md",
            lproj / "main_en.pdf",
            lproj / "latex",
            lproj / "latex" / "main_en.tex",
            lproj / "latex" / "sections" / "method.tex",
        )
    }
    assert len(l_hashes) == 1, l_hashes

    # 2. Hard 2-Round Stop: R1 & R2 run; 0-reviewer API failure does NOT burn a round; R3 exits 2 pre-call with 0 LLM calls!
    calls = {"n": 0}

    def ok_runner(cmd, **kw):
        calls["n"] += 1
        reply = json.dumps({
            "score_6": 4.5, "confidence": 4, "summary": "Good.",
            "subscores": {"method": 4.5, "novelty": 4.5, "exposition": 4.5, "question_tension": 4.5, "evidence_validity": 4.5},
            "ai_slop_risk": "low", "blockers": [],
        })
        return subprocess.CompletedProcess(cmd, 0, stdout=reply, stderr="")

    def fail_runner(cmd, **kw):
        calls["n"] += 1
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="API 503")

    r1 = rp.run_panel(main_en, out_dir=tmp_path / "r1", runner=ok_runner, history_dir=hdir)
    assert r1["ok"] is True and r1["review_round"] == 1

    # Failed API call (valid_reviewers=0) MUST NOT burn Round 2!
    r_fail = rp.run_panel(main_en, out_dir=tmp_path / "rfail", runner=fail_runner, history_dir=hdir)
    assert r_fail["ok"] is False and r_fail["valid_reviewers"] == 0
    assert rtl.get_prev_review_round(rtl.load_review_history(main_en, history_dir=hdir)) == 1

    # Round 2 via subdir target (sections/intro.tex) increments unified manuscript counter to 2
    r2 = rp.run_panel(sub_sec, out_dir=tmp_path / "r2", runner=ok_runner, history_dir=hdir)
    assert r2["ok"] is True and r2["review_round"] == 2

    # Round 3 MUST hard-stop PRE-CALL with 0 LLM calls, exit_code=2, write review_stop.json, and NEVER overwrite existing panel_summary.json!
    calls_before_r3 = calls["n"]
    r3_dir = tmp_path / "r3"
    r3_dir.mkdir()
    sentinel_summary = r3_dir / "panel_summary.json"
    sentinel_summary.write_text('{"sentinel": "keep_me_intact"}\n', encoding="utf-8")
    r3 = rp.run_panel(main_en, out_dir=r3_dir, runner=ok_runner, history_dir=hdir)
    assert calls["n"] == calls_before_r3, "Hard 2-round stop must fire pre-call with 0 LLM calls!"
    assert r3["ok"] is False and r3["hard_stop"] == "ROUND_2_CAP" and r3["exit_code"] == 2
    assert (r3_dir / "review_stop.json").is_file()
    assert json.loads(sentinel_summary.read_text(encoding="utf-8")) == {"sentinel": "keep_me_intact"}

    # Negative bypass check: passing an older Round-0 `--prior-summary` MUST NOT bypass disk Round 2!
    stale_prior = tmp_path / "stale_r0.json"
    stale_prior.write_text(json.dumps({"review_round": 0, "consensus_score_6": 3.0}), encoding="utf-8")
    r3_bypass = rp.run_panel(main_en, out_dir=tmp_path / "r3_bypass", prior_summary=stale_prior, runner=ok_runner, history_dir=hdir)
    assert calls["n"] == calls_before_r3 and r3_bypass["hard_stop"] == "ROUND_2_CAP"

    # Concurrent Round-2 race: two threads launching Round 2 simultaneously -> only 1 runs, 1 hard-stops pre-call!
    import threading

    race_dir = tmp_path / "race_paper"
    race_dir.mkdir()
    race_tex = race_dir / "main.tex"
    race_tex.write_text("\\section{Intro}\nRace test.\n", encoding="utf-8")
    race_hist = tmp_path / "race_hist"
    r_seed = rp.run_panel(race_tex, out_dir=tmp_path / "race_r1", runner=ok_runner, history_dir=race_hist)
    assert r_seed["ok"] is True and r_seed["review_round"] == 1

    started = threading.Event()
    release = threading.Event()
    race_calls = {"n": 0}
    race_results: list[dict] = []

    def slow_runner(cmd, **kw):
        race_calls["n"] += 1
        started.set()
        release.wait(timeout=5.0)
        return ok_runner(cmd, **kw)

    t1 = threading.Thread(target=lambda: race_results.append(rp.run_panel(race_tex, out_dir=tmp_path / "race_a", runner=slow_runner, history_dir=race_hist)))
    t1.start()
    assert started.wait(timeout=5.0)
    r_second = rp.run_panel(race_tex, out_dir=tmp_path / "race_b", runner=ok_runner, history_dir=race_hist)
    release.set()
    t1.join(timeout=5.0)
    assert r_second["ok"] is False and r_second["hard_stop"] == "ROUND_2_CAP"
    assert len(race_results) == 1 and race_results[0]["ok"] is True and race_results[0]["review_round"] == 2
    assert race_calls["n"] == 1, f"Expected exactly 1 concurrent runner call, got {race_calls['n']}"

    # CLI exits 2 instructing --mode freeze or --rollback tier1|tier2
    _orig_hist_fn = rtl.history_file_for_target
    monkeypatch.setattr(rtl, "history_file_for_target", lambda target_path, history_dir=None: _orig_hist_fn(target_path, history_dir or hdir))
    rc_cli = rp.main([str(main_en), "--out-dir", str(tmp_path / "r3_cli")])
    err_txt = capsys.readouterr().err
    assert rc_cli == 2 and "--mode freeze" in err_txt and "--rollback" in err_txt

    # Exemptions: --dry-run and --mode freeze are NEVER blocked by Round 2 cap (and freeze preserves review_round >= 2!)
    assert rp.main([str(main_en), "--out-dir", str(tmp_path / "r_dry"), "--dry-run"]) == 0
    _ = capsys.readouterr()
    r_frz = rp.run_panel(main_en, out_dir=tmp_path / "r_frz", freeze=True, runner=ok_runner, history_dir=hdir)
    assert r_frz.get("hard_stop") is None and calls["n"] > calls_before_r3
    assert rtl.get_prev_review_round(rtl.load_review_history(main_en, history_dir=hdir)) >= 2


# ── Fix 6: skill_router Fast-Path, Zero Duplicate Scans, Plain Check & Caps ──


def test_fix6_skill_router_fast_path_zero_duplicate_scans_and_budgets(tmp_path: Path, monkeypatch) -> None:
    # 1. Chained confirmations match both experience_brief & skill_router; substantive prompts do NOT
    for confirm in ("好，去做吧", "行，开始吧", "好的，继续", "OK, go", "选A，继续吧！", "确认，执行"):
        assert experience_brief._CONFIRM_RE.fullmatch(confirm), confirm
        assert skill_router._CONFIRM_RE.fullmatch(confirm), confirm
    for non_confirm in ("好，帮我分析世界模型 TTA", "继续修改 model.py 梯度截断", "ab", "god", "hello"):
        assert not experience_brief._CONFIRM_RE.fullmatch(non_confirm), non_confirm
        assert not skill_router._CONFIRM_RE.fullmatch(non_confirm), non_confirm

    # 2. Subprocess proof: pre-import fast-path imports ZERO heavy modules AND still checks O(1) watermark!
    proj = tmp_path / "fast_proj"
    proj.mkdir()
    (proj / "GOAL.md").write_text("# Goal\nFast path check.\n", encoding="utf-8")
    tr_hi = tmp_path / "hi.jsonl"
    tr_hi.write_text(json.dumps({"type": "PLANNER_RESPONSE", "status": "DONE", "input_tokens": 390_000}) + "\n", encoding="utf-8")

    probe_code = (
        "import json, sys\n"
        f"sys.path.insert(0, {str(ROOT / 'scripts')!r})\n"
        "import skill_router\n"
        f"c1, u1 = skill_router._build_hook_parts('好，去做吧', cwd=skill_router.Path({str(proj)!r}))\n"
        f"c2, u2 = skill_router._build_hook_parts('好，去做吧', cwd=skill_router.Path({str(proj)!r}), transcript_path=skill_router.Path({str(tr_hi)!r}))\n"
        "heavy = [m for m in ('experience_brief', 'rds_frontier', 'rds_cold_read', 'rds_frontier_worker', 'urllib.request') if m in sys.modules]\n"
        "print(json.dumps({'c1': c1, 'u1': u1, 'c2': c2, 'u2': u2, 'heavy': heavy}))\n"
    )
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    proc = subprocess.run(
        [sys.executable, "-E", "-s", "-X", "utf8", "-B", "-c", probe_code],
        capture_output=True, text=True, encoding="utf-8", env=env, check=True,
    )
    res = json.loads(proc.stdout)
    assert res["heavy"] == [], f"Fast-path imported heavy modules: {res['heavy']}"
    assert res["c1"] == "" and res["u1"] == ""
    assert res["c2"] == "" and "~390k / 384k" in res["u2"]

    # 3. rds_frontier.build_timeline(..., include_artifacts=False) skips scan_freshness completely
    fresh_calls = {"n": 0}
    orig_scan = rds_freshness.scan_freshness

    def _spy_scan(*a, **k):
        fresh_calls["n"] += 1
        return orig_scan(*a, **k)

    monkeypatch.setattr(rds_freshness, "scan_freshness", _spy_scan)
    rds_frontier.build_timeline(proj, profile={}, include_artifacts=False)
    assert fresh_calls["n"] == 0
    rds_frontier.build_timeline(proj, profile={}, include_artifacts=True)
    assert fresh_calls["n"] == 1

    # 4. plain_check: CHAT-TOO-LONG deleted; dead ternary fixed (warn==1 -> low, warn>=2 -> medium)
    long_chat = "核对完这批实验，误差下降且三组种子一致。" * 80
    assert not any(f["code"] == "CHAT-TOO-LONG" for f in pc.check_chat(long_chat)["findings"])
    r_w1 = pc.check_prose("Our method significantly outperforms the baseline.")
    assert r_w1["audit_counts"]["warn"] == 1 and r_w1["audit_risk"] == "low"
    r_w2 = pc.check_prose("Our method significantly outperforms the baseline, while Task B is slightly lower yet competitive.")
    assert r_w2["audit_counts"]["warn"] >= 2 and r_w2["audit_risk"] == "medium"

    # 5. Zero private hardcoded benchmark literals in section_brief.py
    sb_txt = (ROOT / "skills" / "paper-write" / "scripts" / "section_brief.py").read_text(encoding="utf-8")
    for forbidden in ("2.01M", "CUDA Graph", "297-offset", "DRIVE", "31.8 dB", "0.942 SSIM"):
        assert forbidden not in sb_txt, forbidden

    # 6. Version bump, rds_cli <= 650L, and 4-skill aggregate LOC ceiling <= 12,500L
    assert tuple(int(p) for p in rds_profile.current_rds_version().split(".")[:3]) >= (8, 28, 20)
    assert len((ROOT / "scripts" / "rds_cli.py").read_text(encoding="utf-8-sig").splitlines()) <= 650
    assert test_doc_hygiene.check_skill_total_loc_budget(ROOT) == []

    # 7. Single-source hook signals (CHARTER Rule 2/4: zero duplicated regex objects)
    assert skill_router._CONFIRM_RE is rds_hook_signals.CONFIRM_RE
    assert experience_brief._CONFIRM_RE is rds_hook_signals.CONFIRM_RE
    assert skill_router._COMPACT_RE is rds_hook_signals.COMPACT_RE
    assert experience_brief._COMPACT_RE is rds_hook_signals.COMPACT_RE
    assert rds_cold_read._PATCHWORK_RE is rds_hook_signals.PATCHWORK_RE
    assert rds_cold_read._STACKING_RE is rds_hook_signals.STACKING_RE


def test_fix6_router_non_swallow_transcript_dedup_watch_invalidation_and_compact_fallback(
    tmp_path: Path, capsys, monkeypatch
) -> None:
    import datetime as _dt
    import time as _t

    # 1. Fresh frontier_align_latest.json arriving before confirmation MUST NOT be swallowed!
    proj = tmp_path / "frontier_proj"
    (proj / ".rds").mkdir(parents=True)
    (proj / "GOAL.md").write_text("# Goal\nTest frontier non-swallow.\n", encoding="utf-8")
    (proj / "STATUS.md").write_text("- 当前主攻：测试前沿对齐不吞更新\n", encoding="utf-8")
    prof_p = tmp_path / "prof.json"
    prof_p.write_text(json.dumps({"frontier_alignment": {"enabled": True, "auto_spawn": False, "ttl_hours": 12}}, ensure_ascii=False), encoding="utf-8")
    sid = f"v82820-fr-{int(_t.time() * 1000)}"

    # Turn 1: full path seeds watch_sig
    skill_router.build_hook_output("测试前沿对齐", cwd=proj, profile_path=prof_p, session_id=sid)
    # Background worker writes fresh frontier_align_latest.json
    (proj / ".rds" / "frontier_align_latest.json").write_text(
        json.dumps({
            "align_id": "al-v82820-1",
            "generated_at": _dt.datetime.now().isoformat(timespec="seconds"),
            "query": "zero residual cancellation",
            "alignment": {"open_gap_to_win": "Test zero-residual fixed point on long horizons."},
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    out_fr = skill_router.build_hook_output("继续", cwd=proj, profile_path=prof_p, session_id=sid)
    assert "Test zero-residual fixed point" in out_fr, out_fr

    # 2. Turn-1 stateful confirm establishes consumed watch_sig baseline; duplicate dedups; grown transcript triggers cold-read + watermark!
    proj_tr = tmp_path / "tr_proj"
    proj_tr.mkdir()
    (proj_tr / "GOAL.md").write_text("# Goal\nTranscript dedup check.\n", encoding="utf-8")
    tr_p = tmp_path / "chat.jsonl"
    tr_p.write_text(json.dumps({"role": "assistant", "content": "Initial clean step completed without issues."}) + "\n", encoding="utf-8")
    sid_tr = f"v82820-tr-{int(_t.time() * 1000)}"
    c1, u1 = skill_router._build_hook_parts("继续", cwd=proj_tr, profile_path=prof_p, session_id=sid_tr, transcript_path=tr_p)
    assert u1 == ""
    _, cache_after_t1 = skill_router._load_router_cache(proj_tr, sid_tr)
    assert "watch_sig" in cache_after_t1
    # Duplicate delivery with unchanged transcript -> deduped cleanly on fast-path
    c_dup, u_dup = skill_router._build_hook_parts("继续", cwd=proj_tr, profile_path=prof_p, session_id=sid_tr, transcript_path=tr_p)
    assert c_dup == "" and u_dup == ""
    # Assistant appends a patchwork trap AND crosses watermark -> repeated `"继续"` MUST trigger BOTH!
    _t.sleep(0.02)
    with tr_p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"role": "assistant", "content": "我们总结了 4 项独立原创学术发现，并且再叠一个第二互补骨干来做 patchwork 融合。"}) + "\n")
        fh.write(json.dumps({"type": "PLANNER_RESPONSE", "status": "DONE", "input_tokens": 410_000}) + "\n")
    c2, u2 = skill_router._build_hook_parts("继续", cwd=proj_tr, profile_path=prof_p, session_id=sid_tr, transcript_path=tr_p)
    assert "RDS Auto Tunnel-Vision Alert" in c2, c2
    assert "~410k / 384k" in u2, u2

    # 3. _watch_files_sig invalidates on GOAL.md, profile.json, and in-place cards/ edits;
    #    nested paper/sections/method.tex invalidates same_prompt via exact populated_manuscript state predicate!
    (proj / "cards").mkdir(exist_ok=True)
    card_f = proj / "cards" / "001_probe.md"
    card_f.write_text("# Probe 1\n", encoding="utf-8")
    sig0 = skill_router._watch_files_sig(proj, prof_p)
    _t.sleep(0.02)
    (proj / "GOAL.md").write_text("# Goal\nUpdated north star objective.\n", encoding="utf-8")
    sig_goal = skill_router._watch_files_sig(proj, prof_p)
    assert sig_goal != sig0
    _t.sleep(0.02)
    prof_p.write_text(json.dumps({"frontier_alignment": {"enabled": True, "ttl_hours": 6}}, ensure_ascii=False), encoding="utf-8")
    sig_prof = skill_router._watch_files_sig(proj, prof_p)
    assert sig_prof != sig_goal
    _t.sleep(0.02)
    card_f.write_text("# Probe 1\nIn-place metric update.\n", encoding="utf-8")
    sig_card = skill_router._watch_files_sig(proj, prof_p)
    assert sig_card != sig_prof

    ms_proj = tmp_path / "nested_ms_proj"
    (ms_proj / "paper" / "sections").mkdir(parents=True)
    (ms_proj / "GOAL.md").write_text("# Goal\nManuscript test.\n", encoding="utf-8")
    sid_ms = f"v82820-ms-{int(_t.time() * 1000)}"
    ms_out1 = skill_router.build_hook_output("审稿前检查一下论文和润色", cwd=ms_proj, profile_path=prof_p, session_id=sid_ms)
    _, ms_c1 = skill_router._load_router_cache(ms_proj, sid_ms)
    assert ms_c1.get("populated_manuscript") is False
    (ms_proj / "paper" / "sections" / "method.tex").write_text("\\section{Method}\n" + ("Nested manuscript body sentence. " * 15) + "\n", encoding="utf-8")
    ms_out2 = skill_router.build_hook_output("审稿前检查一下论文和润色", cwd=ms_proj, profile_path=prof_p, session_id=sid_ms)
    _, ms_c2 = skill_router._load_router_cache(ms_proj, sid_ms)
    assert ms_c2.get("populated_manuscript") is True and "[Matched Skills]" in ms_out2

    # 3b. Pre-consumption watch snapshot: if NOTEBOOK.md changes mid-turn AFTER experience_brief ran, next confirm turn MUST NOT swallow it!
    mid_proj = tmp_path / "mid_turn_proj"
    mid_proj.mkdir(parents=True)
    (mid_proj / "GOAL.md").write_text("# Goal\nMid-turn test.\n", encoding="utf-8")
    (mid_proj / "NOTEBOOK.md").write_text("Initial notebook note.\n", encoding="utf-8")
    sid_mid = f"v82820-mid-{int(_t.time() * 1000)}"
    orig_build_brief = experience_brief.build_brief
    injected_mid = {"done": False}

    def _mid_turn_brief(*a, **k):
        res_b = orig_build_brief(*a, **k)
        if not injected_mid["done"]:
            injected_mid["done"] = True
            _t.sleep(0.02)
            (mid_proj / "NOTEBOOK.md").write_text("Mid-turn NOTEBOOK update must survive.\n", encoding="utf-8")
        return res_b

    monkeypatch.setattr(experience_brief, "build_brief", _mid_turn_brief)
    skill_router.build_hook_output("测试 mid-turn race", cwd=mid_proj, profile_path=prof_p, session_id=sid_mid)
    monkeypatch.setattr(experience_brief, "build_brief", orig_build_brief)
    out_mid_next = skill_router.build_hook_output("继续", cwd=mid_proj, profile_path=prof_p, session_id=sid_mid)
    assert "Mid-turn NOTEBOOK update must survive." in out_mid_next, out_mid_next

    # 4. _emit_verify_compact OSError fallback: falls back to writable temp report, and if ALL writes fail prints ALL >5 errors & warnings UNTRUNCATED!
    long_tail = "TAIL_SENTINEL_" + ("X" * 210) + "_END_UNCLIPPED"
    many_errs = [f"error_{i}" for i in range(7)] + [f"error_7_{long_tail}"]
    many_warns = [f"warn_{i}" for i in range(6)] + [f"warn_6_{long_tail}"]
    payload = {"ok": False, "checks_run": ["paper_gate"], "errors": many_errs, "warnings": many_warns}
    bad_base = tmp_path / "not_a_dir_file"
    bad_base.write_text("blocker", encoding="utf-8")
    rds_cli._emit_verify_compact(payload, base_dir=bad_base, want_json=True)
    fb_js = json.loads(capsys.readouterr().out)
    assert fb_js["full_report"] and Path(fb_js["full_report"]).is_file()
    Path(fb_js["full_report"]).unlink(missing_ok=True)

    # Double-write failure: temp write also raises OSError -> ALL errors & warnings emitted UNTRUNCATED in both text and JSON!
    def _boom_tmp(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(rds_cli.tempfile, "NamedTemporaryFile", _boom_tmp)
    rds_cli._emit_verify_compact(payload, base_dir=bad_base, want_json=False)
    fb_txt = capsys.readouterr().out
    assert "error_7_" in fb_txt and "warn_6_" in fb_txt and fb_txt.count("_END_UNCLIPPED") == 2 and "FULL_REPORT:" not in fb_txt
    rds_cli._emit_verify_compact(payload, base_dir=bad_base, want_json=True)
    fb_js2 = json.loads(capsys.readouterr().out)
    assert fb_js2["full_report"] is None and len(fb_js2["errors"]) == 8 and len(fb_js2["warnings"]) == 7
    assert fb_js2["errors"][-1].endswith("_END_UNCLIPPED") and fb_js2["warnings"][-1].endswith("_END_UNCLIPPED")


# ── Round-2 Astra 6.3 + Step-5 Hardening Regressions ─────────────────────────


def test_r2_astra_step5_hardening_regressions(tmp_path: Path) -> None:
    import threading
    import latex_text as lt

    def _ok_runner(cmd, **kw):
        reply = json.dumps({
            "score_6": 4.6, "confidence": 4, "summary": "Solid.",
            "subscores": {"method": 4.6, "novelty": 4.6, "exposition": 4.6, "question_tension": 4.6, "evidence_validity": 4.6},
            "ai_slop_risk": "low", "blockers": [],
        })
        return subprocess.CompletedProcess(cmd, 0, stdout=reply, stderr="")

    # 1. Option A Read-Only --prior-summary contract: canonical disk history is SSOT; --prior-summary NEVER mutates disk review_round/peaks/reservations!
    pr_dir = tmp_path / "prior_ro"
    pr_dir.mkdir()
    pr_tex = pr_dir / "main.tex"
    pr_tex.write_text("\\section{Intro}\nPrior read-only contract.\n", encoding="utf-8")
    pr_hist = tmp_path / "prior_hist"
    prior_r2 = tmp_path / "prior_r2.json"
    prior_r2.write_text(json.dumps({"review_round": 2, "best_score_6": 5.8, "consensus_score_6": 5.8}), encoding="utf-8")
    r_pr1 = rp.run_panel(pr_tex, out_dir=tmp_path / "pr_a", prior_summary=prior_r2, runner=_ok_runner, history_dir=pr_hist)
    assert r_pr1["ok"] is True and r_pr1["review_round"] == 1
    disk_pr1 = rtl.load_review_history(pr_tex, history_dir=pr_hist)
    assert disk_pr1["review_round"] == 1 and disk_pr1["best_score_6"] == 4.6
    # Concurrent admission cap is still strictly enforced from disk (committed=1 + 1 active = 2 -> concurrent 3rd stops pre-call!)
    ev_start, ev_go = threading.Event(), threading.Event()
    calls_pr = {"n": 0}
    res_t1: list[dict] = []

    def _slow_pr(cmd, **kw):
        calls_pr["n"] += 1
        ev_start.set()
        ev_go.wait(timeout=5.0)
        return _ok_runner(cmd, **kw)

    t1 = threading.Thread(target=lambda: res_t1.append(rp.run_panel(pr_tex, out_dir=tmp_path / "pr_b", runner=_slow_pr, history_dir=pr_hist)))
    t1.start()
    assert ev_start.wait(timeout=5.0)
    r_pr3 = rp.run_panel(pr_tex, out_dir=tmp_path / "pr_c", runner=_ok_runner, history_dir=pr_hist)
    ev_go.set()
    t1.join(timeout=5.0)
    assert r_pr3["ok"] is False and r_pr3["hard_stop"] == "ROUND_2_CAP"
    assert len(res_t1) == 1 and res_t1[0]["ok"] is True and res_t1[0]["review_round"] == 2
    assert calls_pr["n"] == 1

    # 2. Legacy per-file history migration + markerless paper/main_en.pdf & paper/latex/sections/method.tex unification
    ml_root = tmp_path / "markerless_paper"
    (ml_root / "latex" / "sections").mkdir(parents=True)
    ml_pdf = ml_root / "main_en.pdf"
    ml_sec = ml_root / "latex" / "sections" / "method.tex"
    ml_pdf.write_bytes(b"%PDF-1.4\n")
    ml_sec.write_text("\\section{Method}\nMarkerless method.\n", encoding="utf-8")
    mig_hist = tmp_path / "mig_hist"
    assert rtl.history_file_for_target(ml_pdf, history_dir=mig_hist) == rtl.history_file_for_target(ml_sec, history_dir=mig_hist)
    mig_hist.mkdir(parents=True)
    (mig_hist / "legacy_old_key.json").write_text(
        json.dumps({"target": str(ml_sec.resolve()), "review_round": 2, "best_score_6": 4.4}), encoding="utf-8"
    )
    r_mig = rp.run_panel(ml_sec, out_dir=tmp_path / "mig_out", runner=_ok_runner, history_dir=mig_hist)
    assert r_mig["ok"] is False and r_mig["hard_stop"] == "ROUND_2_CAP"

    # 3. Corrupt canonical history fails closed (CORRUPT_REVIEW_HISTORY, exit 2) and leaves corrupt file untouched!
    cor_dir = tmp_path / "corrupt_paper"
    cor_dir.mkdir()
    cor_tex = cor_dir / "main.tex"
    cor_tex.write_text("\\section{Intro}\nCorrupt test.\n", encoding="utf-8")
    cor_hist = tmp_path / "cor_hist"
    cor_file = rtl.history_file_for_target(cor_tex, history_dir=cor_hist)
    cor_file.parent.mkdir(parents=True, exist_ok=True)
    cor_file.write_text("{corrupt json", encoding="utf-8")
    r_cor = rp.run_panel(cor_tex, out_dir=tmp_path / "cor_out", runner=_ok_runner, history_dir=cor_hist)
    assert r_cor["ok"] is False and r_cor["hard_stop"] == "CORRUPT_REVIEW_HISTORY" and r_cor["exit_code"] == 2
    assert cor_file.read_text(encoding="utf-8") == "{corrupt json"

    # 4. Rollback generation rejects stale commit; freeze preserves disk_round (ignores inflated prior-summary); review_stop.json non-overwrite
    rb_dir = tmp_path / "rb_paper"
    rb_dir.mkdir()
    rb_tex = rb_dir / "main.tex"
    rb_tex.write_text("\\section{Intro}\nRollback test.\n", encoding="utf-8")
    rb_hist = tmp_path / "rb_hist"
    r_rb1 = rp.run_panel(rb_tex, out_dir=tmp_path / "rb_r1", runner=_ok_runner, history_dir=rb_hist)
    assert r_rb1["ok"] is True and r_rb1["review_round"] == 1
    admitted, tok, _, _, _, gen0 = rtl.acquire_review_slot(rb_tex, history_dir=rb_hist)
    assert admitted and tok
    rtl.record_manual_rollback(rb_tex, "tier1", reason="rethink", history_dir=rb_hist)
    meta_stale: dict = {}
    rtl.save_review_history(rb_tex, {"review_round": 2, "consensus_score_6": 5.0}, history_dir=rb_hist, reservation_token=tok, expected_gen=gen0, out_meta=meta_stale)
    assert meta_stale.get("committed") is False
    inflated_prior = tmp_path / "inflated_r5.json"
    inflated_prior.write_text(json.dumps({"review_round": 5, "consensus_score_6": 4.9}), encoding="utf-8")
    r_frz = rp.run_panel(
        rb_tex,
        out_dir=tmp_path / "rb_frz",
        model="openai/o3-pro",
        cross_model="anthropic/claude-opus-4",
        freeze=True,
        prior_summary=inflated_prior,
        runner=_ok_runner,
        history_dir=rb_hist,
    )
    assert r_frz["ok"] is True and rtl.get_prev_review_round(rtl.load_review_history(rb_tex, history_dir=rb_hist)) == 0
    # Existing review_stop.json MUST NOT be overwritten via open("x")
    stop_out = tmp_path / "stop_preserve"
    stop_out.mkdir()
    (stop_out / "review_stop.json").write_text('{"prior_stop": true}\n', encoding="utf-8")
    rp.run_panel(cor_tex, out_dir=stop_out, runner=_ok_runner, history_dir=cor_hist)
    assert json.loads((stop_out / "review_stop.json").read_text(encoding="utf-8")) == {"prior_stop": True}

    # 5. Stage 0 multi-blueprint ambiguity raises ValueError; explicit pdf_path still yields rendered_pages=0 for .md
    mbp = tmp_path / "multi_bp"
    mbp.mkdir()
    (mbp / "blueprint_a.md").write_text("# A\n", encoding="utf-8")
    (mbp / "blueprint_b.md").write_text("# B\n", encoding="utf-8")
    with pytest.raises(ValueError):
        rp.prepare_blank_bundle(mbp, out_dir=tmp_path / "mbp_out", allow_blueprint=True)
    one_bp = tmp_path / "one_bp"
    one_bp.mkdir()
    (one_bp / "blueprint.md").write_text("# Blueprint\n", encoding="utf-8")
    stub_pdf = one_bp / "extra.pdf"
    stub_pdf.write_bytes(b"%PDF-1.4\n")
    b_md = rp.prepare_blank_bundle(one_bp, out_dir=tmp_path / "one_bp_out", pdf_path=stub_pdf, allow_blueprint=True)
    assert b_md["source_files"] == ["blueprint.md"] and b_md["rendered_pages"] == 0

    # 6. format_review_compact: hostile non-list blocker fields & untruncated >200-char FULL_REPORT path
    long_dir = tmp_path / ("very_long_review_segment_" * 9)
    hostile_sum = {
        "ok": True, "mode": "review", "tier": "all", "review_round": 1, "consensus_score_6": 4.0,
        "subscores": {"method": "4.0\nBAD", "novelty": 4.0, "exposition": 4.0},
        "triage": {"evidence_blockers": "string_not_list", "prose_blockers": 123, "recommended_track": "track2"},
    }
    h_out = rp.format_review_compact(hostile_sum, out_dir=long_dir)
    h_lines = h_out.splitlines()
    assert len(h_lines) <= 20 and any(str(long_dir) in ln for ln in h_lines if ln.startswith("FULL_REPORT:"))

    # 7. latex_text macro-brace stripping + xeCJK weak hint + manuscript_formal recursive scope
    assert lt.classify_tex_role(Path("macros.tex"), "\\newcommand{\\myhdr}{\\section{Method}}\n\\def\\foo{\\begin{abstract}Text\\end{abstract}}\n") == "neutral"
    en_xecjk = "\\documentclass{article}\n\\usepackage{xeCJK}\n\\begin{document}\n\\section{Introduction}\nWe study long-horizon recurrent drift across three benchmarks.\n\\input{sections_en/intro}\n\\end{document}\n"
    assert lt.classify_tex_role(Path("main.tex"), en_xecjk) == "en"

    rec_paper = tmp_path / "recursive_formal"
    (rec_paper / "sections" / "method").mkdir(parents=True)
    (rec_paper / "appendix").mkdir(parents=True)
    (rec_paper / "sections_zh").mkdir(parents=True)
    (rec_paper / "archive").mkdir(parents=True)
    (rec_paper / "main.tex").write_text("\\section{Intro}\nEnglish main text.\n", encoding="utf-8")
    (rec_paper / "sections" / "method" / "details.tex").write_text("Equation $x = 1$ with TBD placeholder.\n", encoding="utf-8")
    (rec_paper / "appendix" / "proof.tex").write_text("\\begin{equation}\\label{eq:a}x = 1\\end{equation}\n", encoding="utf-8")
    (rec_paper / "sections_zh" / "intro.tex").write_text("中文附录 TODO_ZH\n", encoding="utf-8")
    (rec_paper / "archive" / "old.tex").write_text("Archived TBD\n", encoding="utf-8")
    (rec_paper / "paper_gate.json").write_text(json.dumps({"allow_legacy_zh_tex": True}), encoding="utf-8")
    rec_errs, rec_stats = mf.verify_manuscript(rec_paper, allow_placeholders=False)
    assert rec_stats["source_files"] == 3 and rec_stats["pending_markers"] == 1 and rec_stats["display_eqs"] == 1
    assert any("placeholder" in e.lower() for e in rec_errs)
    assert all("sections_zh" not in e and "archive" not in e for e in rec_errs)
