"""Round-3 Astra 6.3 + Step-5 hardening regression suite for RDS v8.28.20."""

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
):
    if str(sub) not in sys.path:
        sys.path.insert(0, str(sub))

from rds.doc import fig_audit as aft  # noqa: E402
import rds_cli  # noqa: E402


def test_r3_figure_dir_scan_and_audit_json_out_collision_guards(tmp_path: Path, capsys) -> None:
    pytest.importorskip("PIL")
    from PIL import Image, ImageDraw

    fdir = tmp_path / "figures"
    fdir.mkdir()
    fa = fdir / "a.png"
    fb = fdir / "b.png"
    for p, col in ((fa, (40, 90, 150)), (fb, (180, 70, 50))):
        im = Image.new("RGB", (600, 400), (255, 255, 255))
        ImageDraw.Draw(im).rectangle([40, 40, 560, 360], outline=col, width=4)
        im.save(p)
    orig_a_bytes = fa.read_bytes()

    # 1. Astra P1-5: `rds fig set figures --out figures/a.png` MUST reject with exit 2 and NOT clobber figures/a.png!
    with pytest.raises(SystemExit) as exc_dir:
        __import__('rds.doc.cli', fromlist=['main_fig']).main_fig([str(fdir), "--out", str(fa)])
    assert exc_dir.value.code == 2 and fa.read_bytes() == orig_a_bytes

    # Hardlink sheet.png -> figures/a.png MUST also reject with exit 2!
    hl_sheet = tmp_path / "sheet_hl.png"
    try:
        os.link(fa, hl_sheet)
    except OSError:
        hl_sheet = None
    if hl_sheet is not None:
        with pytest.raises(SystemExit) as exc_hl:
            __import__('rds.doc.cli', fromlist=['main_fig']).main_fig([str(fdir), "--out", str(hl_sheet)])
        assert exc_hl.value.code == 2 and fa.read_bytes() == orig_a_bytes

    # Hardlinked figures/contact_sheet.png -> figures/a.png MUST reject with exit 2!
    hl_cs = fdir / "contact_sheet.png"
    try:
        os.link(fa, hl_cs)
    except OSError:
        hl_cs = None
    if hl_cs is not None:
        with pytest.raises(SystemExit) as exc_cs:
            __import__('rds.doc.cli', fromlist=['main_fig']).main_fig([str(fdir), "--out", str(hl_cs)])
        assert exc_cs.value.code == 2 and fa.read_bytes() == orig_a_bytes
        hl_cs.unlink(missing_ok=True)

    # Standalone regenerable figures/contact_sheet.png STILL works cleanly!
    standalone_cs = fdir / "contact_sheet.png"
    Image.new("RGB", (100, 100), (255, 255, 255)).save(standalone_cs)
    assert __import__('rds.doc.cli', fromlist=['main_fig']).main_fig([str(fdir), "--out", str(standalone_cs), "--json"]) == 0
    cs_out = json.loads(capsys.readouterr().out)
    assert cs_out["figure_count"] == 2 and cs_out["status"] == "CREATED" and cs_out["audit_performed"] is False

    # 2. Astra P1-6: ordinary audit `--json-out` MUST reject collisions with image, explicit --source, sibling source, and sibling PDF!
    sib_py = fa.with_suffix(".py")
    sib_py.write_text("# clean figure script\n", encoding="utf-8")
    sib_pdf = fa.with_suffix(".pdf")
    sib_pdf.write_bytes(b"%PDF-1.4\n")
    ext_src = tmp_path / "explicit_src.py"
    ext_src.write_text("# explicit source\n", encoding="utf-8")

    for bad_json_out, extra in (
        (fa, []),
        (sib_py, []),
        (sib_pdf, []),
        (ext_src, ["--source", str(ext_src)]),
    ):
        before = bad_json_out.read_bytes()
        with pytest.raises(SystemExit) as exc_jo:
            __import__('rds.doc.cli', fromlist=['main_fig']).main_fig([str(fa), *extra, "--json-out", str(bad_json_out)])
        assert exc_jo.value.code == 2 and bad_json_out.read_bytes() == before

    # 3. Option A: contact-sheet mode ALSO blocks `--out fig.pdf` and `--json-out fig.py` via shared _protected_paths, plus symlink destination rejection!
    with pytest.raises(SystemExit) as exc_cs_pdf:
        __import__('rds.doc.cli', fromlist=['main_fig']).main_fig([str(fa), "--out", str(sib_pdf)])
    assert exc_cs_pdf.value.code == 2 and sib_pdf.read_bytes() == b"%PDF-1.4\n"
    with pytest.raises(SystemExit) as exc_cs_py:
        __import__('rds.doc.cli', fromlist=['main_fig']).main_fig([str(fa), "--out", str(tmp_path / "safe_cs.png"), "--json-out", str(sib_py)])
    assert exc_cs_py.value.code == 2 and not (tmp_path / "safe_cs.png").exists()

    sym_dst = tmp_path / "sym_sheet.png"
    try:
        os.symlink(tmp_path / "target_any.png", sym_dst)
    except OSError:
        sym_dst = None
    if sym_dst is not None:
        with pytest.raises(ValueError):
            aft.build_contact_sheet([fa], sym_dst)
        with pytest.raises(SystemExit) as exc_sym:
            __import__('rds.doc.cli', fromlist=['main_fig']).main_fig([str(fa), "--out", str(sym_dst)])
        assert exc_sym.value.code == 2
        sym_dst.unlink(missing_ok=True)

    # 4. Round-5 Astra P1-3: pre-dedup sibling protection across hardlinked duplicate inputs (figures/result.png + exports/result.png)
    exp_dir = tmp_path / "exports"
    exp_dir.mkdir()
    exp_png = exp_dir / "result.png"
    exp_pdf = exp_dir / "result.pdf"
    exp_pdf.write_bytes(b"%PDF-1.4\n")
    try:
        os.link(fa, exp_png)
    except OSError:
        exp_png = None
    if exp_png is not None:
        with pytest.raises(SystemExit) as exc_dedup_pdf:
            __import__('rds.doc.cli', fromlist=['main_fig']).main_fig([str(fa), str(exp_png), "--out", str(exp_pdf)])
        assert exc_dedup_pdf.value.code == 2 and exp_pdf.read_bytes() == b"%PDF-1.4\n"
        safe_dedup = tmp_path / "safe_dedup_sheet.png"
        assert __import__('rds.doc.cli', fromlist=['main_fig']).main_fig([str(fa), str(exp_png), "--out", str(safe_dedup), "--json"]) == 0
        dedup_out = json.loads(capsys.readouterr().out)
        assert dedup_out["figure_count"] == 1 and safe_dedup.is_file()
    _ = capsys.readouterr()


def test_r3_history_schema_legacy_isolation_and_commit_invalidation(tmp_path: Path) -> None:
    import hashlib
    from rds.doc import review_panel as rp
    from rds.doc import review_rubrics as rrl
    from rds.doc import review_triage as rtl

    def _ok_runner(cmd, **kw):
        reply = json.dumps({
            "score_6": 4.7, "confidence": 4, "summary": "Good.",
            "subscores": {"method": 4.7, "novelty": 4.7, "exposition": 4.7, "question_tension": 4.7, "evidence_validity": 4.7},
            "ai_slop_risk": "low", "blockers": [],
        })
        return subprocess.CompletedProcess(cmd, 0, stdout=reply, stderr="")

    def _fail_runner(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="503")

    # 1. Astra P1-3: Schema validation catches string/bool review_round and malformed active_reservations -> CORRUPT_REVIEW_HISTORY
    for idx, bad_obj in enumerate((
        {"review_round": "2"},
        {"review_round": True},
        {"review_round": 1, "active_reservations": {"t1": {"pid": "bad", "ts": 1.0, "ttl": 60.0}}},
        {"review_round": 1, "tier_history": "not-a-dict"},
    )):
        pdir = tmp_path / f"schema_{idx}"
        pdir.mkdir()
        ptex = pdir / "main.tex"
        ptex.write_text("\\section{Intro}\nSchema test.\n", encoding="utf-8")
        hdir = tmp_path / f"schema_h_{idx}"
        cf = rtl.history_file_for_target(ptex, history_dir=hdir)
        cf.parent.mkdir(parents=True, exist_ok=True)
        cf.write_text(json.dumps(bad_obj), encoding="utf-8")
        r = rp.run_panel(ptex, out_dir=tmp_path / f"schema_out_{idx}", runner=_ok_runner, history_dir=hdir)
        assert r["ok"] is False and r["hard_stop"] == "CORRUPT_REVIEW_HISTORY" and r["exit_code"] == 2

    # 2. Astra P1-2 & P2-2 + Step-5 P2-1 & P2-2: sections_v2/, migrated_v reconciliation, post-rollback non-resurrection, corrupt legacy, nested isolation
    p_iso = tmp_path / "parent_paper"
    (p_iso / "sections_v2").mkdir(parents=True)
    (p_iso / "supplement").mkdir(parents=True)
    p_main = p_iso / "main.tex"
    p_v2 = p_iso / "sections_v2" / "intro.tex"
    p_supp = p_iso / "supplement" / "main.tex"
    p_main.write_text("\\section{Intro}\nParent.\n", encoding="utf-8")
    p_v2.write_text("\\section{Intro}\nV2.\n", encoding="utf-8")
    p_supp.write_text("\\section{Supp}\nIndependent supplement.\n", encoding="utf-8")
    iso_h = tmp_path / "iso_h"
    assert rtl.history_file_for_target(p_main, history_dir=iso_h) == rtl.history_file_for_target(p_v2, history_dir=iso_h)
    assert rtl.history_file_for_target(p_main, history_dir=iso_h) != rtl.history_file_for_target(p_supp, history_dir=iso_h)
    # Seed Round 2 on independent supplement -> parent paper MUST stay Round 0 (not polluted!)
    supp_cf = rtl.history_file_for_target(p_supp, history_dir=iso_h)
    supp_cf.parent.mkdir(parents=True, exist_ok=True)
    supp_cf.write_text(json.dumps({"target": str(p_supp.resolve()), "review_round": 2, "migrated_v": 1}), encoding="utf-8")
    r_parent = rp.run_panel(p_main, out_dir=tmp_path / "iso_out", runner=_ok_runner, history_dir=iso_h)
    assert r_parent["ok"] is True and r_parent["review_round"] == 1

    # Unmigrated canonical file (no migrated_v) reconciles with higher-round legacy file; after rollback (migrated_v=1), legacy never resurrects!
    rec_dir = tmp_path / "reconcile_p"
    rec_dir.mkdir()
    rec_tex = rec_dir / "main.tex"
    rec_tex.write_text("\\section{Intro}\nReconcile.\n", encoding="utf-8")
    rec_h = tmp_path / "reconcile_h"
    rec_cf = rtl.history_file_for_target(rec_tex, history_dir=rec_h)
    rec_cf.parent.mkdir(parents=True, exist_ok=True)
    rec_cf.write_text(json.dumps({"review_round": 1, "best_score_6": 4.0}), encoding="utf-8")
    (rec_h / "legacy_r2.json").write_text(json.dumps({"target": str(rec_tex.resolve()), "review_round": 2, "best_score_6": 5.2}), encoding="utf-8")
    r_rec = rp.run_panel(rec_tex, out_dir=tmp_path / "rec_out1", runner=_ok_runner, history_dir=rec_h)
    assert r_rec["ok"] is False and r_rec["hard_stop"] == "ROUND_2_CAP"
    rtl.record_manual_rollback(rec_tex, "tier1", reason="reset", history_dir=rec_h)
    r_post_rb = rp.run_panel(rec_tex, out_dir=tmp_path / "rec_out2", runner=_ok_runner, history_dir=rec_h)
    assert r_post_rb["ok"] is True and r_post_rb["review_round"] == 1

    # Corrupt deterministic legacy candidate returns CORRUPT_REVIEW_HISTORY (never fails open!)
    cl_dir = tmp_path / "corrupt_leg"
    cl_dir.mkdir()
    cl_tex = cl_dir / "main.tex"
    cl_tex.write_text("\\section{Intro}\nCorrupt legacy.\n", encoding="utf-8")
    cl_h = tmp_path / "corrupt_leg_h"
    cl_h.mkdir()
    norm_t = str(cl_tex.resolve()).lower() if (os.name == "nt" or sys.platform == "darwin") else str(cl_tex.resolve())
    leg_key = hashlib.sha256(norm_t.encode("utf-8")).hexdigest()[:16]
    (cl_h / f"{leg_key}.json").write_text("{broken legacy", encoding="utf-8")
    r_cl = rp.run_panel(cl_tex, out_dir=tmp_path / "cl_out", runner=_ok_runner, history_dir=cl_h)
    assert r_cl["ok"] is False and r_cl["hard_stop"] == "CORRUPT_REVIEW_HISTORY"

    # 3. Option A Read-Only --prior-summary: NEVER mutates disk round/peaks/reservations or resurrects post-rollback counters!
    pk_dir = tmp_path / "peak_persist"
    pk_dir.mkdir()
    pk_tex = pk_dir / "main.tex"
    pk_tex.write_text("\\section{Intro}\nPeak.\n", encoding="utf-8")
    pk_h = tmp_path / "peak_h"
    prior_r2 = tmp_path / "prior_r2.json"
    prior_r2.write_text(json.dumps({"review_round": 2, "best_score_6": 5.5, "best_manuscript_sha": "abc123"}), encoding="utf-8")
    # Failed attempt with --prior-summary MUST NOT persist bogus peak or round onto disk
    r_pk_fail = rp.run_panel(pk_tex, out_dir=tmp_path / "pk_fail", prior_summary=prior_r2, runner=_fail_runner, history_dir=pk_h)
    assert r_pk_fail["ok"] is False
    disk_after_fail = rtl.load_review_history(pk_tex, history_dir=pk_h)
    assert disk_after_fail is None or (disk_after_fail.get("review_round", 0) == 0 and disk_after_fail.get("best_score_6") is None)
    # Two real disk rounds establish committed Round 2 (and rollback + --prior-summary cannot resurrect Round 2!)
    r_pk1 = rp.run_panel(pk_tex, out_dir=tmp_path / "pk_r1", prior_summary=prior_r2, runner=_ok_runner, history_dir=pk_h)
    assert r_pk1["ok"] is True and r_pk1["review_round"] == 1
    assert rtl.load_review_history(pk_tex, history_dir=pk_h)["best_score_6"] == 4.7
    r_pk2 = rp.run_panel(pk_tex, out_dir=tmp_path / "pk_r2", runner=_ok_runner, history_dir=pk_h)
    assert r_pk2["ok"] is True and r_pk2["review_round"] == 2

    # 4. Astra P2-1 (tokenless monotonicity), Astra P1-4 + Step-5 P2-4 (commit-rejection invalidation), Step-5 P2-3 (empty disk blockers preserved)
    rtl.save_review_history(pk_tex, {"review_round": 1, "consensus_score_6": 3.0}, history_dir=pk_h)
    assert rtl.get_prev_review_round(rtl.load_review_history(pk_tex, history_dir=pk_h)) == 2

    mid_rb_dir = tmp_path / "mid_rb"
    mid_rb_dir.mkdir()
    mid_rb_tex = mid_rb_dir / "main.tex"
    mid_rb_tex.write_text("\\section{Intro}\nMid rollback.\n", encoding="utf-8")
    mid_rb_h = tmp_path / "mid_rb_h"
    did_rb = {"done": False}

    def _rollback_mid_runner(cmd, **kw):
        if not did_rb["done"]:
            did_rb["done"] = True
            rtl.record_manual_rollback(mid_rb_tex, "tier1", reason="mid-flight", history_dir=mid_rb_h)
        return _ok_runner(cmd, **kw)

    r_stale = rp.run_panel(mid_rb_tex, out_dir=tmp_path / "stale_out", runner=_rollback_mid_runner, history_dir=mid_rb_h)
    assert r_stale["ok"] is False and r_stale["freeze_allowed"] is False and r_stale["exit_code"] == 2
    assert r_stale["hard_stop"] in ("STALE_ROLLBACK_GEN", "EXPIRED_RESERVATION_TOKEN")

    # Empty disk evidence_blockers [] MUST NOT be overwritten by non-empty prior_summary blockers
    eb_dir = tmp_path / "empty_eb"
    eb_dir.mkdir()
    eb_tex = eb_dir / "main.tex"
    eb_tex.write_text("\\section{Intro}\nEmpty blockers.\n", encoding="utf-8")
    eb_h = tmp_path / "eb_h"
    eb_cf = rtl.history_file_for_target(eb_tex, history_dir=eb_h)
    eb_cf.parent.mkdir(parents=True, exist_ok=True)
    eb_cf.write_text(json.dumps({"review_round": 1, "migrated_v": 1, "triage": {"evidence_blockers": []}}), encoding="utf-8")
    eb_prior = tmp_path / "eb_prior.json"
    eb_prior.write_text(json.dumps({"review_round": 1, "triage": {"evidence_blockers": [{"threatens": "Claim X stability bound", "issue": "Missing seed variance on Claim X stability bound"}]}}), encoding="utf-8")

    def _eb_runner(cmd, **kw):
        reply = json.dumps({
            "score_6": 4.2, "confidence": 4, "summary": "Needs variance.",
            "subscores": {"method": 4.2, "novelty": 4.5, "exposition": 4.5, "question_tension": 4.5, "evidence_validity": 4.2},
            "ai_slop_risk": "low",
            "blockers": [{"severity": "major", "kind": "evidence", "threatens": "Claim X stability bound", "issue": "Missing seed variance on Claim X stability bound", "cheapest_fix": "narrow"}],
        })
        return subprocess.CompletedProcess(cmd, 0, stdout=reply, stderr="")

    r_eb = rp.run_panel(eb_tex, out_dir=tmp_path / "eb_out", prior_summary=eb_prior, runner=_eb_runner, history_dir=eb_h)
    assert r_eb["ok"] is True and r_eb["triage"]["same_claim_stall"]["same_claim_stall"] is False

    # 5. Astra P2-7: Duplicate & blank code-audit finding IDs rejected
    ok_dup, *_, err_dup = rrl.validate_code_audit_payload({
        "soundness_5": 3.0, "summary": "dup",
        "issues": [
            {"id": "C1", "severity": "major", "fix_type": "code", "where": "a.py:1", "summary": "x"},
            {"id": "C1", "severity": "major", "fix_type": "code", "where": "a.py:2", "summary": "y"},
        ],
    })
    assert not ok_dup and "duplicate" in err_dup.lower()
    ok_blk, *_, err_blk = rrl.validate_code_audit_payload({
        "soundness_5": 3.0, "summary": "blank",
        "issues": [{"id": "   ", "severity": "major", "fix_type": "code", "where": "a.py:1", "summary": "x"}],
    })
    assert not ok_blk and "blank" in err_blk.lower()

    recheck_code = tmp_path / "recheck_src"
    recheck_code.mkdir()
    (recheck_code / "m.py").write_text("x = 1\n", encoding="utf-8")
    bad_prior_ca = tmp_path / "bad_prior_ca.json"
    bad_prior_ca.write_text(json.dumps({
        "code_sha256": "deadbeef",
        "issues": [
            {"id": "C1", "severity": "critical", "summary": "a"},
            {"id": "C1", "severity": "major", "summary": "b"},
        ],
    }), encoding="utf-8")
    ca_res = rp.run_code_audit([recheck_code], out_dir=tmp_path / "ca_rc", recheck_from=bad_prior_ca, runner=_ok_runner)
    assert ca_res["ok"] is False and ca_res["clean"] is False


def test_r3_latex_macro_input_neutral_and_recursive_single_tex_source(tmp_path: Path) -> None:
    from rds.doc import tex_parse as lt
    from rds.doc import gate as pg

    # Astra P2-5: \newcommand{\t}[1]{\input{sections_zh/#1}} stays neutral (never misclassified as zh!)
    assert lt.classify_tex_role(Path("macros.tex"), "\\newcommand{\\t}[1]{\\input{sections_zh/#1}}\n") == "neutral"

    # Astra P2-6: Nested sections_zh/method/details.tex triggers single_tex_source hard error!
    nested = tmp_path / "nested_dual"
    (nested / "sections_zh" / "method").mkdir(parents=True)
    (nested / "main.tex").write_text("\\section{Introduction}\nThis English manuscript studies drift.\n", encoding="utf-8")
    (nested / "sections_zh" / "method" / "details.tex").write_text("\\section{方法}\n嵌套子目录中的中文重复手稿正文。\n", encoding="utf-8")
    errs, _, _ = pg.run_readonly_checks(nested, no_sorry=True)
    assert any("single_tex_source" in e for e in errs), errs


def test_option_a_final_hardening_regressions(tmp_path: Path, capsys, monkeypatch) -> None:
    from rds.doc import tex_parse as lt
    from rds.doc import gate as pg
    from rds.doc import review_panel as rp
    from rds.doc import review_rubrics as rrl
    from rds.doc import review_triage as rtl

    def _ok_runner(cmd, **kw):
        reply = json.dumps({
            "score_6": 4.8, "confidence": 4, "summary": "Good.",
            "subscores": {"method": 4.8, "novelty": 4.8, "exposition": 4.8, "question_tension": 4.8, "evidence_validity": 4.8},
            "ai_slop_risk": "low", "blockers": [],
        })
        return subprocess.CompletedProcess(cmd, 0, stdout=reply, stderr="")

    # 1. Strict schema validation: empty {}, null review_round, 401-digit int (no OverflowError), out-of-range score, bad PID -> CORRUPT_REVIEW_HISTORY
    for idx, raw_json in enumerate((
        "{}",
        json.dumps({"migrated_v": 1, "review_round": None}),
        json.dumps({"migrated_v": 1, "review_round": 1, "best_score_6": 9.9}),
        '{"migrated_v": 1, "review_round": 1, "best_score_6": ' + ("9" * 401) + "}",
        json.dumps({"migrated_v": 1, "review_round": 1, "active_reservations": {"t": {"pid": 0, "ts": 1.0, "ttl": 60.0}}}),
    )):
        d = tmp_path / f"opt_schema_{idx}"
        d.mkdir()
        t = d / "main.tex"
        t.write_text("\\section{Intro}\nTest.\n", encoding="utf-8")
        h = tmp_path / f"opt_sh_{idx}"
        cf = rtl.history_file_for_target(t, history_dir=h)
        cf.parent.mkdir(parents=True, exist_ok=True)
        cf.write_text(raw_json, encoding="utf-8")
        r = rp.run_panel(t, out_dir=tmp_path / f"opt_sout_{idx}", runner=_ok_runner, history_dir=h)
        assert r["ok"] is False and r["hard_stop"] == "CORRUPT_REVIEW_HISTORY" and r["exit_code"] == 2

    # 2. Deep canonical_paper_root: paper/build/release/camera/exports/submission.pdf unifies with paper/main.tex AND PDF-only paper/main.pdf
    deep_tex_root = tmp_path / "deep_tex_paper"
    (deep_tex_root / "build" / "release" / "camera" / "exports").mkdir(parents=True)
    (deep_tex_root / "main.tex").write_text("\\section{Intro}\nDeep.\n", encoding="utf-8")
    deep_sub_pdf = deep_tex_root / "build" / "release" / "camera" / "exports" / "submission.pdf"
    deep_sub_pdf.write_bytes(b"%PDF-1.4\n")
    assert rtl.canonical_paper_root(deep_sub_pdf) == deep_tex_root.resolve()

    deep_pdf_root = tmp_path / "deep_pdf_only"
    (deep_pdf_root / "build" / "release" / "camera" / "exports").mkdir(parents=True)
    (deep_pdf_root / "main.pdf").write_bytes(b"%PDF-1.4\n")
    deep_sub2 = deep_pdf_root / "build" / "release" / "camera" / "exports" / "submission.pdf"
    deep_sub2.write_bytes(b"%PDF-1.4\n")
    assert rtl.canonical_paper_root(deep_sub2) == deep_pdf_root.resolve()

    # 3. Per-tier legacy peak merge across two legacy aliases preserves max best + matching SHA per tier
    tm_dir = tmp_path / "tier_merge"
    tm_dir.mkdir()
    tm_tex = tm_dir / "main.tex"
    tm_tex.write_text("\\section{Intro}\nTier merge.\n", encoding="utf-8")
    tm_h = tmp_path / "tier_merge_h"
    tm_h.mkdir()
    (tm_h / "leg_a.json").write_text(json.dumps({
        "target": str(tm_tex.resolve()), "review_round": 1, "best_score_6": 5.8, "best_manuscript_sha": "sha_high",
        "tier_history": {"method": {"round": 1, "best": 5.8, "best_sha": "sha_high"}, "novelty": {"round": 1, "best": 4.2, "best_sha": "sha_n1"}},
    }), encoding="utf-8")
    (tm_h / "leg_b.json").write_text(json.dumps({
        "target": str(tm_tex.resolve()), "review_round": 1, "best_score_6": 4.8, "best_manuscript_sha": "sha_low",
        "tier_history": {"method": {"round": 1, "best": 4.8, "best_sha": "sha_low"}, "novelty": {"round": 1, "best": 5.4, "best_sha": "sha_n2"}},
    }), encoding="utf-8")
    st_tm, obj_tm, _ = rtl.read_history_state(tm_tex, history_dir=tm_h)
    assert st_tm == "ok" and obj_tm["tier_history"]["method"]["best"] == 5.8 and obj_tm["tier_history"]["method"]["best_sha"] == "sha_high"
    assert obj_tm["tier_history"]["novelty"]["best"] == 5.4 and obj_tm["tier_history"]["novelty"]["best_sha"] == "sha_n2"

    # 4. prev_pending rollback precedence blocks freeze (freeze_allowed=False, decision_state=PENDING_HUMAN_ROLLBACK)
    pp_dir = tmp_path / "pending_rb"
    pp_dir.mkdir()
    pp_tex = pp_dir / "main.tex"
    pp_tex.write_text("\\section{Intro}\nPending rollback.\n", encoding="utf-8")
    pp_h = tmp_path / "pending_rb_h"
    pp_cf = rtl.history_file_for_target(pp_tex, history_dir=pp_h)
    pp_cf.parent.mkdir(parents=True, exist_ok=True)
    pp_cf.write_text(json.dumps({"review_round": 1, "migrated_v": 1, "pending_rollback": "method", "active_tier": "exposition"}), encoding="utf-8")
    r_pp = rp.run_panel(
        pp_tex, out_dir=tmp_path / "pp_frz", model="openai/o3-pro", cross_model="anthropic/claude-opus-4",
        freeze=True, runner=_ok_runner, history_dir=pp_h,
    )
    assert r_pp["freeze_allowed"] is False and r_pp["triage"]["decision_state"] == "PENDING_HUMAN_ROLLBACK"

    # 5. record_manual_rollback() & CLI `--rollback` FAIL-CLOSED on corrupt history (exit 2, corrupt file untouched)
    rc_cor_dir = tmp_path / "rb_corrupt"
    rc_cor_dir.mkdir()
    rc_cor_tex = rc_cor_dir / "main.tex"
    rc_cor_tex.write_text("\\section{Intro}\nCorrupt rollback.\n", encoding="utf-8")
    rc_cor_h = tmp_path / "rb_corrupt_h"
    rc_cor_cf = rtl.history_file_for_target(rc_cor_tex, history_dir=rc_cor_h)
    rc_cor_cf.parent.mkdir(parents=True, exist_ok=True)
    rc_cor_cf.write_text("{corrupt_rb", encoding="utf-8")
    rb_res = rtl.record_manual_rollback(rc_cor_tex, "tier1", reason="fix", history_dir=rc_cor_h)
    assert rb_res["ok"] is False and rb_res["hard_stop"] == "CORRUPT_REVIEW_HISTORY" and rb_res["exit_code"] == 2
    assert rc_cor_cf.read_text(encoding="utf-8") == "{corrupt_rb"
    _orig_hf = rtl.history_file_for_target
    monkeypatch.setattr(rtl, "history_file_for_target", lambda tp, hd=None: _orig_hf(tp, hd or rc_cor_h))
    assert rp.main([str(rc_cor_tex), "--rollback", "tier1"]) == 2
    _ = capsys.readouterr()
    monkeypatch.setattr(rtl, "history_file_for_target", _orig_hf)

    # 6. normalize_review() rejects dict blockers & string confidence without crashing or silently dropping fatal blockers in freeze
    nr_dir = tmp_path / "norm_bad"
    nr_dir.mkdir()
    nr_tex = nr_dir / "main.tex"
    nr_tex.write_text("\\section{Intro}\nBad reviewer JSON.\n", encoding="utf-8")

    def _dict_blocker_runner(cmd, **kw):
        reply = json.dumps({
            "score_6": 5.0, "confidence": "high", "summary": "Malformed.",
            "subscores": {"method": 5.0, "novelty": 5.0, "exposition": 5.0, "question_tension": 5.0, "evidence_validity": 5.0},
            "ai_slop_risk": "low", "blockers": {"severity": "fatal", "issue": "Would have been silently dropped"},
        })
        return subprocess.CompletedProcess(cmd, 0, stdout=reply, stderr="")

    r_bad = rp.run_panel(
        nr_tex, out_dir=tmp_path / "nr_frz", model="openai/o3-pro", cross_model="anthropic/claude-opus-4",
        freeze=True, runner=_dict_blocker_runner, history_dir=tmp_path / "nr_h",
    )
    assert r_bad["ok"] is False and r_bad["valid_reviewers"] == 0 and r_bad["freeze_allowed"] is False

    # 7. Code-audit raw blank still_open_ids [" "] & inconsistent blocking_count > 0 with empty recoverable IDs rejected
    ok_so, *_, err_so = rrl.validate_code_audit_payload(
        {"soundness_5": 3.0, "summary": "recheck", "still_open_ids": [" "], "resolved_ids": [], "issues": []},
        prior_open=[{"id": "C1", "severity": "critical", "summary": "bug"}],
    )
    assert not ok_so and ("blank" in err_so.lower() or "still_open" in err_so.lower())
    ca_src = tmp_path / "ca_incons"
    ca_src.mkdir()
    (ca_src / "x.py").write_text("x = 1\n", encoding="utf-8")
    incons_prior = tmp_path / "incons_prior.json"
    incons_prior.write_text(json.dumps({"code_sha256": "abc", "blocking_count": 2, "issues": []}), encoding="utf-8")
    r_incons = rp.run_code_audit([ca_src], out_dir=tmp_path / "ca_incons_out", recheck_from=incons_prior, runner=_ok_runner)
    assert r_incons["ok"] is False and r_incons["clean"] is False

    # 8. latex_text: \newcommand* & \NewDocumentCommand stay neutral; EN prose + \input{sections_zh/intro} triggers single_tex_source!
    assert lt.classify_tex_role(Path("macros.tex"), "\\newcommand*{\\myhdr}{\\section{Method}}\n\\NewDocumentCommand{\\inc}{m}{\\input{sections_zh/#1}}\n") == "neutral"
    mix_dir = tmp_path / "en_prose_zh_input"
    (mix_dir / "sections_zh").mkdir(parents=True)
    (mix_dir / "main.tex").write_text(
        "\\section{Introduction}\nWe analyze long-horizon drift across recurrent state-space architectures in detail.\n\\input{sections_zh/intro}\n",
        encoding="utf-8",
    )
    (mix_dir / "sections_zh" / "intro.tex").write_text("\\section{引言}\n这是一篇重复的中文手稿章节内容。\n", encoding="utf-8")
    errs_mix, _, _ = pg.run_readonly_checks(mix_dir, no_sorry=True)
    assert any("single_tex_source" in e for e in errs_mix), errs_mix


def test_r5_micro_hardening_regressions(tmp_path: Path) -> None:
    from rds.doc import tex_parse as lt
    from rds.doc import gate as pg
    from rds.doc import review_panel as rp
    from rds.doc import review_triage as rtl

    def _ok_runner(cmd, **kw):
        reply = json.dumps({
            "score_6": 4.8, "confidence": 4, "summary": "Good.",
            "subscores": {"method": 4.8, "novelty": 4.8, "exposition": 4.8, "question_tension": 4.8, "evidence_validity": 4.8},
            "ai_slop_risk": "low", "blockers": [],
        })
        return subprocess.CompletedProcess(cmd, 0, stdout=reply, stderr="")

    # 1. Astra P1-1 + Step-5 P2: freeze unaffected by prior_summary peak 6.0, AND display-only delta_vs_prior_summary preserved!
    p_iso = tmp_path / "r5_prior_iso"
    p_iso.mkdir()
    p_tex = p_iso / "main.tex"
    p_tex.write_text("\\section{Intro}\nFreeze isolation.\n", encoding="utf-8")
    p_prior = tmp_path / "prior_peak6.json"
    p_prior.write_text(json.dumps({"review_round": 1, "best_score_6": 6.0, "consensus_score_6": 6.0}), encoding="utf-8")
    r_frz = rp.run_panel(
        p_tex, out_dir=tmp_path / "r5_frz", model="openai/o3-pro", cross_model="anthropic/claude-opus-4",
        freeze=True, prior_summary=p_prior, runner=_ok_runner, history_dir=tmp_path / "r5_h",
    )
    assert r_frz["ok"] is True and r_frz["freeze_allowed"] is True
    assert r_frz.get("delta_vs_prior_summary") == -1.2
    assert r_frz["triage"]["regression_guard"]["regression"] is False

    # 2. Astra P1-2: Legacy pending_rollback preserved across merge (highest rollback_gen, method > novelty tie-break)
    lp_dir = tmp_path / "leg_pending"
    lp_dir.mkdir()
    lp_tex = lp_dir / "main.tex"
    lp_tex.write_text("\\section{Intro}\nLegacy pending.\n", encoding="utf-8")
    lp_h = tmp_path / "leg_pending_h"
    lp_h.mkdir()
    (lp_h / "leg1.json").write_text(json.dumps({"target": str(lp_tex.resolve()), "review_round": 1, "rollback_gen": 1, "pending_rollback": "novelty"}), encoding="utf-8")
    (lp_h / "leg2.json").write_text(json.dumps({"target": str(lp_tex.resolve()), "review_round": 1, "rollback_gen": 1, "pending_rollback": "method"}), encoding="utf-8")
    st_lp, obj_lp, _ = rtl.read_history_state(lp_tex, history_dir=lp_h)
    assert st_lp == "ok" and obj_lp.get("pending_rollback") == "method"

    # 3. Astra P2-4: Score 0.5 (< 1.0 floor) fails closed as CORRUPT_REVIEW_HISTORY on both review & --rollback!
    sf_dir = tmp_path / "score_floor"
    sf_dir.mkdir()
    sf_tex = sf_dir / "main.tex"
    sf_tex.write_text("\\section{Intro}\nScore floor.\n", encoding="utf-8")
    sf_h = tmp_path / "score_floor_h"
    sf_cf = rtl.history_file_for_target(sf_tex, history_dir=sf_h)
    sf_cf.parent.mkdir(parents=True, exist_ok=True)
    sf_cf.write_text(json.dumps({"migrated_v": 1, "review_round": 1, "best_score_6": 0.5}), encoding="utf-8")
    rb_sf = rtl.record_manual_rollback(sf_tex, "tier1", reason="floor", history_dir=sf_h)
    assert rb_sf["ok"] is False and rb_sf["hard_stop"] == "CORRUPT_REVIEW_HISTORY" and rb_sf["exit_code"] == 2

    # 4. Astra P2-5: Dated PDF-only export paper/exports/2026-12-17/main.pdf unifies with paper/main.pdf!
    exp_root = tmp_path / "dated_pdf_paper"
    (exp_root / "exports" / "2026-12-17").mkdir(parents=True)
    (exp_root / "main.pdf").write_bytes(b"%PDF-1.4\n")
    dated_pdf = exp_root / "exports" / "2026-12-17" / "main.pdf"
    dated_pdf.write_bytes(b"%PDF-1.4\n")
    assert rtl.canonical_paper_root(dated_pdf) == exp_root.resolve()

    # 5. Astra P2-6: Nested paper/reference/.git/main.pdf blocked by .git boundary in _belongs_to_canon_root()!
    git_parent = tmp_path / "git_bound_paper"
    (git_parent / "reference" / ".git").mkdir(parents=True)
    (git_parent / "main.tex").write_text("\\section{Intro}\nMain.\n", encoding="utf-8")
    nested_ref_pdf = git_parent / "reference" / "main.pdf"
    nested_ref_pdf.write_bytes(b"%PDF-1.4\n")
    assert rtl._belongs_to_canon_root(nested_ref_pdf, git_parent.resolve()) is False

    # 6. Astra P2-7: Partial blocking_count loss (blocking_count=2 with only ["C1"]) rejected via broken chain!
    ca_dir = tmp_path / "ca_partial"
    ca_dir.mkdir()
    (ca_dir / "a.py").write_text("x = 1\n", encoding="utf-8")
    part_prior = tmp_path / "part_prior.json"
    part_prior.write_text(json.dumps({
        "code_sha256": "abc123", "blocking_count": 2,
        "issues": [{"id": "C1", "severity": "critical", "summary": "only one listed"}],
    }), encoding="utf-8")
    r_part = rp.run_code_audit([ca_dir], out_dir=tmp_path / "ca_part_out", recheck_from=part_prior, runner=_ok_runner)
    assert r_part["ok"] is False and r_part["clean"] is False

    # 7. Astra P2-8: Explicit JSON null for blockers or confidence rejected even in normal review!
    for bad_null in (
        {"score_6": 4.5, "confidence": None, "summary": "ok", "blockers": []},
        {"score_6": 4.5, "confidence": 4, "summary": "ok", "blockers": None},
    ):
        assert rtl.normalize_review(bad_null, "calibrated") is None

    # 8. Astra P2-9: Short EN tech heading + \input{sections_zh/vit} stays pure-ZH ("zh") and passes single_tex_source!
    vit_dir = tmp_path / "vit_zh"
    (vit_dir / "sections_zh").mkdir(parents=True)
    vit_main = "\\section{ViT}\n\\input{sections_zh/vit}\n"
    assert lt.classify_tex_role(Path("main.tex"), vit_main) == "zh"
    (vit_dir / "main.tex").write_text(vit_main, encoding="utf-8")
    (vit_dir / "sections_zh" / "vit.tex").write_text("纯中文视觉模型分析章节正文。\n", encoding="utf-8")
    errs_vit, _, _ = pg.run_readonly_checks(vit_dir, no_sorry=True)
    assert not any("single_tex_source" in e for e in errs_vit), errs_vit


def test_r6_final_option1_micro_regressions(tmp_path: Path) -> None:
    import threading
    from rds.doc import tex_parse as lt
    from rds.doc import review_panel as rp
    from rds.doc import review_triage as rtl

    def _ok_runner(cmd, **kw):
        reply = json.dumps({
            "score_6": 4.8, "confidence": 4, "summary": "Good.",
            "subscores": {"method": 4.8, "novelty": 4.8, "exposition": 4.8, "question_tension": 4.8, "evidence_validity": 4.8},
            "ai_slop_risk": "low", "blockers": [],
        })
        return subprocess.CompletedProcess(cmd, 0, stdout=reply, stderr="")

    # 1. build_triage(): stall_prior populates advisory triage["same_claim_stall"] ONLY (never triggers REGRESSION_OR_ROUND_CAP when disk is absent!)
    st_dir = tmp_path / "r6_stall"
    st_dir.mkdir()
    st_tex = st_dir / "main.tex"
    st_tex.write_text("\\section{Intro}\nStall advisory.\n", encoding="utf-8")
    st_prior = tmp_path / "st_prior.json"
    st_prior.write_text(json.dumps({
        "review_round": 1,
        "triage": {"evidence_blockers": [{"severity": "major", "threatens": "Long horizon drift stability bound", "issue": "Missing ablation on long horizon drift stability bound"}]},
    }), encoding="utf-8")

    def _blk_runner(cmd, **kw):
        reply = json.dumps({
            "score_6": 4.2, "confidence": 4, "summary": "Need ablation.",
            "subscores": {"method": 4.2, "novelty": 4.6, "exposition": 4.6, "question_tension": 4.6, "evidence_validity": 4.2},
            "ai_slop_risk": "low",
            "blockers": [{"severity": "major", "kind": "evidence", "threatens": "Long horizon drift stability bound", "issue": "Missing ablation on long horizon drift stability bound", "cheapest_fix": "narrow"}],
        })
        return subprocess.CompletedProcess(cmd, 0, stdout=reply, stderr="")

    r_st = rp.run_panel(st_tex, out_dir=tmp_path / "r6_st_out", prior_summary=st_prior, runner=_blk_runner, history_dir=tmp_path / "r6_st_h")
    assert r_st["ok"] is True and r_st["triage"]["same_claim_stall"]["same_claim_stall"] is True
    assert r_st["triage"]["decision_state"] != "REGRESSION_OR_ROUND_CAP"

    # 2. canonical_paper_root(): dated PDF-only exports with NO root PDF unify on paper/, AND nested outer/latex/.git stays isolated!
    no_root_pdf = tmp_path / "pdf_only_dated"
    (no_root_pdf / "exports" / "2026-12-17").mkdir(parents=True)
    (no_root_pdf / "exports" / "2026-12-18").mkdir(parents=True)
    d17 = no_root_pdf / "exports" / "2026-12-17" / "main.pdf"
    d18 = no_root_pdf / "exports" / "2026-12-18" / "main.pdf"
    d17.write_bytes(b"%PDF-1.4\n")
    d18.write_bytes(b"%PDF-1.4\n")
    assert rtl.canonical_paper_root(d17) == no_root_pdf.resolve()
    assert rtl.canonical_paper_root(d18) == no_root_pdf.resolve()

    git_iso = tmp_path / "outer_git_iso"
    (git_iso / "latex" / ".git").mkdir(parents=True)
    (git_iso / "main.tex").write_text("\\section{Outer}\n", encoding="utf-8")
    inner_tex = git_iso / "latex" / "main.tex"
    inner_tex.write_text("\\section{Inner}\n", encoding="utf-8")
    assert rtl.canonical_paper_root(inner_tex) == (git_iso / "latex").resolve()

    # 3. _validate_history_schema pending_rollback type guard, method > novelty precedence, and freeze vs active review guard
    bad_pr_dir = tmp_path / "bad_pending_rb"
    bad_pr_dir.mkdir()
    bad_pr_tex = bad_pr_dir / "main.tex"
    bad_pr_tex.write_text("\\section{Intro}\n", encoding="utf-8")
    bad_pr_h = tmp_path / "bad_pr_h"
    bad_pr_cf = rtl.history_file_for_target(bad_pr_tex, history_dir=bad_pr_h)
    bad_pr_cf.parent.mkdir(parents=True, exist_ok=True)
    bad_pr_cf.write_text(json.dumps({"migrated_v": 1, "review_round": 1, "pending_rollback": ["method"]}), encoding="utf-8")
    assert rtl.record_manual_rollback(bad_pr_tex, "tier1", history_dir=bad_pr_h)["hard_stop"] == "CORRUPT_REVIEW_HISTORY"

    # Concurrent method > novelty pending_rollback precedence
    prec_dir = tmp_path / "rb_prec"
    prec_dir.mkdir()
    prec_tex = prec_dir / "main.tex"
    prec_tex.write_text("\\section{Intro}\n", encoding="utf-8")
    prec_h = tmp_path / "rb_prec_h"
    prec_cf = rtl.history_file_for_target(prec_tex, history_dir=prec_h)
    prec_cf.parent.mkdir(parents=True, exist_ok=True)
    prec_cf.write_text(json.dumps({"migrated_v": 1, "review_round": 1, "pending_rollback": "method", "active_tier": "exposition"}), encoding="utf-8")
    out_m: dict = {}
    rtl.save_review_history(
        prec_tex,
        {"review_round": 2, "tier": "exposition", "scoreboard": {"loop_decision": "pause_for_human_rollback", "next_tier": "novelty"}},
        history_dir=prec_h, out_meta=out_m,
    )
    assert rtl.load_review_history(prec_tex, history_dir=prec_h)["pending_rollback"] == "method"
    assert out_m.get("pending_rollback") == "method" and out_m.get("reconciled") is True

    # Freeze while review reservation is active -> ACTIVE_REVIEW_IN_PROGRESS (ok=False, freeze_allowed=False, exit_code=2)
    fr_dir = tmp_path / "frz_active"
    fr_dir.mkdir()
    fr_tex = fr_dir / "main.tex"
    fr_tex.write_text("\\section{Intro}\nFreeze vs active.\n", encoding="utf-8")
    fr_h = tmp_path / "frz_active_h"
    ev_in, ev_rel = threading.Event(), threading.Event()
    rev_res: list[dict] = []

    def _hold_runner(cmd, **kw):
        ev_in.set()
        ev_rel.wait(timeout=5.0)
        return _ok_runner(cmd, **kw)

    th = threading.Thread(target=lambda: rev_res.append(rp.run_panel(fr_tex, out_dir=tmp_path / "fr_rev", runner=_hold_runner, history_dir=fr_h)))
    th.start()
    assert ev_in.wait(timeout=5.0)
    r_frz_blk = rp.run_panel(
        fr_tex, out_dir=tmp_path / "fr_frz", model="openai/o3-pro", cross_model="anthropic/claude-opus-4",
        freeze=True, runner=_ok_runner, history_dir=fr_h,
    )
    ev_rel.set()
    th.join(timeout=5.0)
    assert r_frz_blk["ok"] is False and r_frz_blk["freeze_allowed"] is False and r_frz_blk["hard_stop"] == "ACTIVE_REVIEW_IN_PROGRESS" and r_frz_blk["exit_code"] == 2
    assert len(rev_res) == 1 and rev_res[0]["ok"] is True

    # 4. run_code_audit(): rejects blocking_count: null and clean: false with 0 recoverable IDs
    ca_dir = tmp_path / "r6_ca"
    ca_dir.mkdir()
    (ca_dir / "m.py").write_text("x = 1\n", encoding="utf-8")
    for idx, bad_prior in enumerate((
        {"code_sha256": "abc", "blocking_count": None, "issues": []},
        {"code_sha256": "abc", "clean": False, "issues": []},
    )):
        pf = tmp_path / f"r6_ca_p_{idx}.json"
        pf.write_text(json.dumps(bad_prior), encoding="utf-8")
        res_ca = rp.run_code_audit([ca_dir], out_dir=tmp_path / f"r6_ca_out_{idx}", recheck_from=pf, runner=_ok_runner)
        assert res_ca["ok"] is False and res_ca["clean"] is False

    # 5. latex_text: whitespace in \input {sections_zh/intro} stays pure-ZH ("zh")
    assert lt.classify_tex_role(Path("main.tex"), "\\section{ViT}\n\\input {sections_zh/intro}\n") == "zh"

    # 6. run_panel(): rejects --prior-summary aliasing out_dir/panel_summary.json -> PRIOR_SUMMARY_OUTPUT_ALIAS (exit 2, untouched)
    al_dir = tmp_path / "alias_paper"
    al_dir.mkdir()
    al_tex = al_dir / "main.tex"
    al_tex.write_text("\\section{Intro}\nAlias.\n", encoding="utf-8")
    al_out = tmp_path / "alias_out"
    al_out.mkdir()
    al_prior = al_out / "panel_summary.json"
    al_prior.write_text('{"review_round": 1, "keep": true}\n', encoding="utf-8")
    r_al = rp.run_panel(al_tex, out_dir=al_out, prior_summary=al_prior, runner=_ok_runner, history_dir=tmp_path / "alias_h")
    assert r_al["ok"] is False and r_al["hard_stop"] == "PRIOR_SUMMARY_OUTPUT_ALIAS" and r_al["exit_code"] == 2
    assert json.loads(al_prior.read_text(encoding="utf-8")) == {"review_round": 1, "keep": True}
