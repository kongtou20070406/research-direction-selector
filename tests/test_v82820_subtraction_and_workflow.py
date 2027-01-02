"""End-to-end positive & negative regression suite for RDS v8.28.20 subtraction and 6 live workflow fixes."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
for sub in (
    ROOT / "scripts",
    ROOT / "skills" / "paper-write" / "scripts",
    ROOT / "skills" / "paper-figure-craft" / "scripts",
    ROOT / "skills" / "research-lead" / "scripts",
    ROOT / "tests",
):
    if str(sub) not in sys.path:
        sys.path.insert(0, str(sub))

from rds.doc import fig_audit as aft  # noqa: E402
from rds.memory import taste as experience_brief  # noqa: E402
from rds.doc import audit_claims as mf  # noqa: E402
from rds.doc import gate as pg  # noqa: E402
import rds_cli  # noqa: E402
from rds.kernel import status as rds_freshness  # noqa: E402
from rds.memory import frontier as rds_frontier  # noqa: E402
from rds.kernel import workspace as rds_hook_signals  # noqa: E402
from rds.kernel import profile as rds_profile  # noqa: E402
import skill_router  # noqa: E402
import test_doc_hygiene  # noqa: E402


# ── Fix 2: Clean Deletions & Verify Compact ──────────────────────────────────


def test_fix2_deleted_bloat_absent_and_verify_compact(tmp_path: Path, capsys) -> None:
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

    pdir = tmp_path / "vpaper"
    pdir.mkdir()
    (pdir / "main.tex").write_text("\\section{Intro}\nClean text with 95\\% score.\n", encoding="utf-8")
    assert rds_cli.main(["verify", str(pdir), "--compact"]) == 0
    txt_out = capsys.readouterr().out
    assert txt_out.startswith("VERIFY_DIGEST [PASS]") and (pdir / ".rds" / "verify_latest.json").is_file()
    assert rds_cli.main(["verify", str(pdir), "--compact", "--json"]) == 0
    js_out = json.loads(capsys.readouterr().out)
    assert js_out["ok"] is True and js_out["full_report"]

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


# ── Fix 6: skill_router Fast-Path, Zero Duplicate Scans & Caps ──────────────


def test_fix6_skill_router_fast_path_zero_duplicate_scans_and_budgets(tmp_path: Path, monkeypatch) -> None:
    # 1. Subprocess proof: pre-import fast-path imports ZERO heavy modules AND still checks O(1) watermark!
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
        "heavy = [m for m in ('experience_brief', 'rds_frontier', 'rds_frontier_worker', 'urllib.request') if m in sys.modules]\n"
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

    assert tuple(int(p) for p in rds_profile.current_rds_version().split(".")[:3]) >= (8, 28, 20)
    assert test_doc_hygiene.check_skill_total_loc_budget(ROOT) == []
    assert skill_router._ws.COMPACT_RE is rds_hook_signals.COMPACT_RE


def test_fix6_router_non_swallow_transcript_dedup_watch_invalidation_and_compact_fallback(
    tmp_path: Path, capsys, monkeypatch
) -> None:
    import time as _t

    # 1. Slimmed router dedups duplicate `"继续"` prompts while still triggering context watermark growth
    prof_p = tmp_path / "prof.json"
    prof_p.write_text(json.dumps({"compact_warn_tokens": 384_000}, ensure_ascii=False), encoding="utf-8")
    proj_tr = tmp_path / "tr_proj"
    proj_tr.mkdir()
    (proj_tr / "GOAL.md").write_text("# Goal\nTranscript dedup check.\n", encoding="utf-8")
    tr_p = tmp_path / "chat.jsonl"
    tr_p.write_text(json.dumps({"role": "assistant", "content": "Initial clean step completed without issues."}) + "\n", encoding="utf-8")
    sid_tr = f"v82820-tr-{int(_t.time() * 1000)}"
    _c1, u1 = skill_router._build_hook_parts("继续", cwd=proj_tr, profile_path=prof_p, session_id=sid_tr, transcript_path=tr_p)
    assert u1 == ""
    cfile = skill_router._cache_file(proj_tr, sid_tr)
    assert cfile is not None and cfile.is_file()
    c_dup, u_dup = skill_router._build_hook_parts("继续", cwd=proj_tr, profile_path=prof_p, session_id=sid_tr, transcript_path=tr_p)
    assert c_dup == "" and u_dup == ""
    # Assistant crosses watermark -> next non-duplicate prompt MUST trigger watermark!
    _t.sleep(0.02)
    with tr_p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"type": "PLANNER_RESPONSE", "status": "DONE", "input_tokens": 410_000}) + "\n")
    _c2, u2 = skill_router._build_hook_parts("再查一下", cwd=proj_tr, profile_path=prof_p, session_id=sid_tr, transcript_path=tr_p)
    assert "~410k / 384k" in u2, u2

    # 2. _nb_files_sig invalidates on NOTEBOOK.md and .rds/state.json edits
    proj = tmp_path / "nb_proj"
    (proj / ".rds").mkdir(parents=True)
    (proj / "NOTEBOOK.md").write_text("# NB\nv1\n", encoding="utf-8")
    sig0 = skill_router._nb_files_sig(proj)
    _t.sleep(0.02)
    (proj / "NOTEBOOK.md").write_text("# NB\nv2 updated\n", encoding="utf-8")
    sig1 = skill_router._nb_files_sig(proj)
    assert sig1 != sig0
    (proj / ".rds" / "state.json").write_text('{"state_rev": 1}\n', encoding="utf-8")
    assert skill_router._nb_files_sig(proj) != sig1

    # 3. _emit_verify_compact OSError fallback: falls back to writable temp report, and if ALL writes fail prints ALL >5 errors & warnings UNTRUNCATED!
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


def test_r2_tex_parse_and_manuscript_formal_recursive_scope(tmp_path: Path) -> None:
    from rds.doc import tex_parse as lt

    # latex_text macro-brace stripping + xeCJK weak hint + manuscript_formal recursive scope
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
