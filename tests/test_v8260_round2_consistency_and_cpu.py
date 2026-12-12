"""Round-2 adversarial consistency, state-sequence, CPU+RAM concurrency, and privacy contract tests."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for sub in (
    ROOT / "scripts",
    ROOT / "skills" / "paper-write" / "scripts",
    ROOT / "skills" / "paper-figure-craft" / "scripts",
    ROOT / "skills" / "latex-typeset" / "scripts",
    ROOT / "skills" / "research-gate" / "scripts",
    ROOT / "extras" / "ops",
    ROOT / "extras" / "collab",
):
    if str(sub) not in sys.path:
        sys.path.insert(0, str(sub))

import accept_worker_deliverable as awd  # noqa: E402
import dispatch_gpt  # noqa: E402
import experience_brief  # noqa: E402
import joint_figure_audit as jfa  # noqa: E402
import latex_text  # noqa: E402
import layout_audit  # noqa: E402
import manuscript_formal as mf  # noqa: E402
import paper_gate  # noqa: E402
import program  # noqa: E402
import rds_cli  # noqa: E402
import rds_compute_fleet as cf  # noqa: E402
import rds_compute_leases as cl  # noqa: E402
import rds_exec  # noqa: E402
import rds_frontier  # noqa: E402
import rds_frontier_align as fa  # noqa: E402
import rds_frontier_worker as fw  # noqa: E402
import rds_gpuhub  # noqa: E402
import rds_profile  # noqa: E402
import rds_workspace  # noqa: E402
import review_panel as rp  # noqa: E402
import review_triage_lib as rtl  # noqa: E402
import share  # noqa: E402
import skill_router  # noqa: E402


def test_verify_nested_tex_zero_checked_and_stage_fail_closed(tmp_path: Path, monkeypatch, capsys) -> None:
    # A1: nested other/a.tex discovered recursively but unmatched by default scope must FAIL (0 checked)
    p = tmp_path / "paper_nested"
    (p / "other").mkdir(parents=True)
    (p / "other" / "a.tex").write_text("\\section{Method} Test \\ref{absent}\n", encoding="utf-8")
    rc = rds_cli.main(["verify", str(p), "--json"])
    assert rc == 1
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is False and any("no LaTeX source files matched" in e for e in out["errors"])

    # A2: explicit --stage on non-git repo fails closed; unknown stage & abbreviated flag rejected
    p2 = tmp_path / "paper_stage"
    p2.mkdir()
    (p2 / "main.tex").write_text("\\section{Intro}\nClean text.\n", encoding="utf-8")
    assert rds_cli.main(["verify", str(p2), "--stage", "bogus", "--json"]) == 2
    capsys.readouterr()
    assert rds_cli.main(["verify", str(p2), "--no-s", "--json"]) == 2
    capsys.readouterr()
    rc_st = rds_cli.main(["verify", str(p2), "--stage", "language", "--since", "BAD", "--json"])
    assert rc_st == 1
    out_st = json.loads(capsys.readouterr().out)
    assert out_st["ok"] is False and any("stage_diff failed" in e for e in out_st["errors"])

    # B8: code_audit ok=True but clean=False / blocking_count=1 must fail rds verify
    cdir = tmp_path / "src_dir"
    cdir.mkdir()
    (cdir / "m.py").write_text("x = 1\n", encoding="utf-8")
    orig_load_skill = rds_cli._load_skill
    monkeypatch.setattr(
        rp,
        "run_code_audit",
        lambda *a, **k: {"ok": True, "clean": False, "blocking_count": 1, "issues": [{"id": "C1", "severity": "critical"}]},
    )
    monkeypatch.setattr(rds_cli, "_load_skill", lambda sk, sc: rp if sc == "review_panel" else orig_load_skill(sk, sc))
    rc_ca = rds_cli.main(["verify", str(p2), "--code", str(cdir), "--json"])
    assert rc_ca == 1
    out_ca = json.loads(capsys.readouterr().out)
    assert out_ca["ok"] is False and any("code_audit" in e and "critical/major" in e for e in out_ca["errors"])


def test_decimal_numeric_tokens_metric_drift_bindings_schema_and_layout_strict(tmp_path: Path, monkeypatch) -> None:
    # A3: signed/decimal/scientific token isolation
    assert latex_text.match_numeric_token_in_text("2.5", "Gain is 2.50 points.") is True
    assert latex_text.match_numeric_token_in_text("2.5", "Gain is -2.5 points.") is False
    assert latex_text.match_numeric_token_in_text("2.5", "Gain is \u22122.5 points.") is False
    assert latex_text.match_numeric_token_in_text("41", "Score is 41.9.") is False
    assert latex_text.match_numeric_token_in_text("0", "Error is 0.75.") is False
    assert latex_text.match_numeric_token_in_text("2.5", "LR is 2.5e-4.") is False
    assert latex_text.match_numeric_token_in_text("2.5", "PSNR is 12.50.") is False

    # Metric mismatch rejected in figure manifest sync
    r_m = jfa.check_manifest_prose_sync({"headline_numbers": [{"label": "b", "metric": "BLEU", "value": 2.5}]}, "PSNR is 2.5.")
    assert r_m["ok"] is False and any("MANIFEST_METRIC_DRIFT" in e for e in r_m["errors"])

    # A4: malformed bindings schema & missing explicit bindings file rejected
    p = tmp_path / "paper_bind"
    p.mkdir()
    (p / "main.tex").write_text("\\section{Results}\nOurs wins.\n", encoding="utf-8")
    (p / "bindings.json").write_text(json.dumps({"bindings": "bad"}), encoding="utf-8")
    errs, _ = mf.verify_manuscript(p)
    assert any("malformed bindings schema" in e for e in errs)
    errs_miss, _ = mf.verify_manuscript(p, bindings_path=tmp_path / "no_such_bindings.json")
    assert any("explicit bindings file not found" in e for e in errs_miss)

    # A5: layout_audit malformed list item [None], {"ok": False}, and missing PDF on milestone fail closed
    p5 = tmp_path / "paper_lay"
    p5.mkdir()
    (p5 / "main.tex").write_text("\\section{Intro}\nText.\n", encoding="utf-8")
    (p5 / "paper_gate.json").write_text(json.dumps({"venue": "icml", "page_limit": 8}), encoding="utf-8")
    assert paper_gate.main([str(p5), "--milestone", "--no-compile"]) == 1  # missing PDF fails milestone
    (p5 / "main.pdf").write_bytes(b"%PDF-1.4\n")
    monkeypatch.setitem(sys.modules, "layout_audit", layout_audit)
    seen_kw: dict = {}
    def _mock_bad_list(*a, **k):
        seen_kw.update(k)
        return [None]
    monkeypatch.setattr(layout_audit, "audit_pdf", _mock_bad_list)
    assert paper_gate.main([str(p5), "--layout-check"]) == 1
    assert seen_kw.get("venue") == "icml" and seen_kw.get("page_limit") == 8
    monkeypatch.setattr(layout_audit, "audit_pdf", lambda *a, **k: {"ok": False})
    assert paper_gate.main([str(p5), "--layout-check"]) == 1

    # D6: joint_figure_audit CLI rejects missing manifest/pdf, NaN, missing self_explanatory on PASS, and string "41"
    img = tmp_path / "fig.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n")
    assert jfa.main(["--paper", str(p5), "--manifest", str(tmp_path / "missing.json"), "--offline", "--json"]) == 1
    assert jfa.main(["--paper", str(p5), "--pdf", str(tmp_path / "missing.pdf"), "--offline", "--json"]) == 1
    for bad_vis in (
        {"verdict": "PASS", "self_explanatory": "41", "flags": {}},
        {"verdict": "PASS", "self_explanatory": "NaN", "flags": {}},
        {"verdict": "PASS", "score_0_100": 95, "flags": {}},
    ):
        monkeypatch.setattr(jfa, "run_joint_vision_audit", lambda *a, _v=bad_vis, **k: _v)
        assert jfa.main(["--paper", str(p5), "--image", str(img), "--json"]) == 1


def test_reverse_experiment_to_table_coverage(tmp_path: Path) -> None:
    p = tmp_path / "paper_cov"
    p.mkdir()
    (p / "main.tex").write_text("\\section{Results}\nOurs achieves 31.2 dB PSNR.\n", encoding="utf-8")
    (p / "experiment_coverage.json").write_text(
        json.dumps([
            {"run_id": "baseline_300k", "model": "BaseNet-300K", "dataset": "Bench4K", "protocol": "main", "status": "completed"},
            {"run_id": "old_proto", "model": "OldBase", "status": "completed", "table_disposition": "excluded", "reason": "different resolution"},
        ]),
        encoding="utf-8",
    )
    errs_strict, _ = mf.verify_manuscript(p, no_sorry=True)
    assert any("UNCOVERED-COMPLETED-RUN" in e and "baseline_300k" in e for e in errs_strict)
    assert not any("old_proto" in e for e in errs_strict)


def test_review_single_authority_freeze_same_family_and_subscore_completeness(tmp_path: Path) -> None:
    # B1 + B2: single decision authority eliminates every gate/track/loop contradiction
    r_low_ov = rtl.normalize_review({"score_6": 2.0, "subscores": {"method": 5.0, "novelty": 5.0, "exposition": 5.0}, "summary": "broken", "blockers": []}, "fair")
    r_low_ov["ok"] = True
    t_ov = rtl.build_triage([r_low_ov], cur_score=2.0, tier="all")
    assert t_ov["recommended_gate"] != "ready_to_freeze" and t_ov["scoreboard"]["loop_decision"] == "continue_current_tier"

    r_exp_only = rtl.normalize_review({"score_6": 5.0, "subscores": {"exposition": 5.0}, "ai_slop_risk": "low", "summary": "nice", "blockers": []}, "fair")
    r_exp_only["ok"] = True
    t_exp = rtl.build_triage([r_exp_only], cur_score=5.0, tier="exposition")
    assert t_exp["recommended_gate"] != "ready_to_freeze" and t_exp["scoreboard"]["loop_decision"] == "continue_current_tier"

    prev_cap = {"best_score_6": 5.0, "consensus_score_6": 5.0, "tier_history": {"all": {"best": 5.0, "best_sha": "a", "round": 2}}, "tier_scores": {"method": 5.0, "novelty": 5.0, "exposition": 5.0}}
    r_hi = rtl.normalize_review({"score_6": 5.0, "subscores": {"method": 5.0, "novelty": 5.0, "exposition": 5.0}, "ai_slop_risk": "low", "summary": "ok", "blockers": []}, "fair")
    r_hi["ok"] = True
    t_cap = rtl.build_triage([r_hi], prev_summary=prev_cap, cur_score=5.0, tier="all")
    assert t_cap["recommended_gate"] == "compare_against_best_before_editing" and t_cap["scoreboard"]["loop_decision"] == "pause_for_regression_compare"

    r_rb_reg = rtl.normalize_review({"score_6": 4.0, "subscores": {"exposition": 4.0}, "escalation_needed": "rollback_to_tier1", "escalation_reason": "need method fix", "summary": "drop", "blockers": []}, "fair")
    r_rb_reg["ok"] = True
    t_both = rtl.build_triage([r_rb_reg], prev_summary={"tier_history": {"exposition": {"best": 5.0, "best_sha": "a", "round": 1}}}, cur_score=4.0, tier="exposition")
    assert t_both["recommended_gate"] == "pause_for_human_rollback" and t_both["scoreboard"]["loop_decision"] == "pause_for_human_rollback"

    # B4: old-SHA history CANNOT backfill missing subscores on new manuscript during freeze
    r_nosub = rtl.normalize_review({"score_6": 5.0, "ai_slop_risk": "low", "summary": "ok", "blockers": []}, "fair")
    r_nosub["ok"] = True
    t_old = rtl.build_triage([r_nosub], prev_summary={"manuscript_sha": "old", "tier_scores": {"method": 5.0, "novelty": 5.0, "exposition": 5.0}}, cur_score=5.0, cur_sha="new", tier="all", freeze=True, panel_complete=True)
    assert t_old["recommended_gate"] == "incomplete_panel" and t_old["scoreboard"]["loop_decision"] == "incomplete_panel"

    # B3: 2/2 same-family freeze exits 1 (ok=False) & does NOT save history; 1 reviewer missing subscores fails freeze
    pdir = tmp_path / "paper_frz"
    pdir.mkdir()
    (pdir / "main.tex").write_text("\\section{Method}\nText.\n", encoding="utf-8")
    hdir = tmp_path / "hist_frz"
    def _same_family_runner(cmd, **kw):
        out_p = Path(cmd[cmd.index("-o") + 1])
        out_p.write_text(json.dumps({"score_6": 5.2, "ai_slop_risk": "low", "subscores": {"method": 5.2, "novelty": 5.2, "exposition": 5.2}, "summary": "strong", "blockers": []}), encoding="utf-8")
        p_res = subprocess.CompletedProcess(cmd, 0, "", "")
        setattr(p_res, "actual_model", "openai/o3-pro")
        return p_res
    r_sf = rp.run_panel(pdir, out_dir=tmp_path / "frz_sf", model="openai/o3-pro", cross_model="openai/o3-pro", freeze=True, runner=_same_family_runner, history_dir=hdir)
    assert r_sf["ok"] is False and r_sf["panel_complete"] is False and rtl.load_review_history(pdir, history_dir=hdir) is None

    calls_n = {"i": 0}
    def _partial_sub_runner(cmd, **kw):
        calls_n["i"] += 1
        out_p = Path(cmd[cmd.index("-o") + 1])
        payload = {"score_6": 5.2, "ai_slop_risk": "low", "summary": "strong", "blockers": []}
        if calls_n["i"] == 1:
            payload["subscores"] = {"method": 5.2, "novelty": 5.2, "exposition": 5.2}
        out_p.write_text(json.dumps(payload), encoding="utf-8")
        p_res = subprocess.CompletedProcess(cmd, 0, "", "")
        setattr(p_res, "actual_model", "openai/o3-pro" if calls_n["i"] == 1 else "anthropic/claude-opus-4")
        return p_res
    r_ps = rp.run_panel(pdir, out_dir=tmp_path / "frz_ps", model="openai/o3-pro", cross_model="anthropic/claude-opus-4", freeze=True, runner=_partial_sub_runner, history_dir=hdir)
    assert r_ps["ok"] is False and r_ps["panel_complete"] is False


def test_review_history_peak_sha_unapproved_rollback_pitch_gate_and_run_dir(tmp_path: Path) -> None:
    # B5: 5-round sequence keeps peak best_sha="A" and preserves pending_rollback until manual approval
    pdir = tmp_path / "paper_seq"
    pdir.mkdir()
    hdir = tmp_path / "hist_seq"
    rtl.save_review_history(pdir, {"tier": "method", "manuscript_sha": "A", "consensus_score_6": 5.5, "review_round": 1, "scoreboard": {"method": 5.5, "current_tier": "method", "next_tier": "novelty", "loop_decision": "advance_next_tier"}}, history_dir=hdir)
    rtl.save_review_history(pdir, {"tier": "novelty", "manuscript_sha": "B", "consensus_score_6": 4.8, "review_round": 1, "scoreboard": {"novelty": 4.8, "current_tier": "novelty", "next_tier": "exposition", "loop_decision": "advance_next_tier"}}, history_dir=hdir)
    rtl.save_review_history(pdir, {"tier": "exposition", "manuscript_sha": "C", "consensus_score_6": 5.0, "review_round": 1, "scoreboard": {"exposition": 5.0, "current_tier": "exposition", "next_tier": "method", "loop_decision": "pause_for_human_rollback"}}, history_dir=hdir)
    # Unapproved round 4 in method MUST NOT clear pending_rollback or overwrite best_sha="A"
    rtl.save_review_history(pdir, {"tier": "method", "manuscript_sha": "D", "consensus_score_6": 5.3, "review_round": 2, "scoreboard": {"method": 5.3, "current_tier": "method", "next_tier": "method", "loop_decision": "continue_current_tier"}}, history_dir=hdir)
    h4 = rtl.load_review_history(pdir, history_dir=hdir)
    assert h4 is not None and h4["active_tier"] == "exposition" and h4["pending_rollback"] == "method"
    assert h4["tier_history"]["method"]["best"] == 5.5 and h4["tier_history"]["method"]["best_sha"] == "A"
    reg5 = rtl.detect_score_regression(h4, 4.5, cur_sha="E", cur_tier="method")
    assert reg5["regression"] is True and reg5["prev_best_sha"] == "A" and "sha=A" in reg5["advice"]

    # Concurrent saves do not corrupt JSON
    errs_th: list[Exception] = []
    def _w(k: int) -> None:
        try:
            rtl.save_review_history(pdir, {"tier": "method", "manuscript_sha": f"S{k}", "consensus_score_6": 4.8, "review_round": k, "scoreboard": {"method": 4.8, "current_tier": "method", "next_tier": "method", "loop_decision": "continue_current_tier"}}, history_dir=hdir)
        except Exception as exc:
            errs_th.append(exc)
    ths = [threading.Thread(target=_w, args=(i,)) for i in range(6)]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    assert not errs_th and rtl.load_review_history(pdir, history_dir=hdir) is not None

    # B6: duplicate --mode pitch --mode freeze exits 2; string "false" pitch receipt rejected
    (pdir / "main.tex").write_text("\\section{Intro}\nText.\n", encoding="utf-8")
    p_rcpt = rds_workspace.make_run_dir(pdir, "pitch") / "pitch_summary.json"
    p_rcpt.write_text(json.dumps({"ok": False, "pitch": {"ready_to_draft": "false"}}), encoding="utf-8")
    assert rds_cli.main(["review", str(pdir), "--mode", "pitch", "--mode", "freeze"]) == 2
    assert rds_cli.main(["review", str(pdir), "--mode", "freeze"]) == 2

    # B12: same-second make_run_dir produces distinct dirs, and _call_reviewer_ex strips stale out_file
    d1, d2 = rds_workspace.make_run_dir(pdir, "rev"), rds_workspace.make_run_dir(pdir, "rev")
    assert d1 != d2
    stale = d1 / "reply.json"
    stale.write_text("OLD_STALE", encoding="utf-8")
    ok_r, raw_r, _ = rp._call_reviewer_ex("p", cwd=pdir, model="m", effort="high", out_file=stale, timeout=10, runner=lambda cmd, **k: subprocess.CompletedProcess(cmd, 0, "FRESH_STDOUT", ""))
    assert ok_r is True and raw_r == "FRESH_STDOUT"


def test_ab_compare_invalid_votes_and_multi_round_code_audit_conservation(tmp_path: Path) -> None:
    # B7: 5 invalid/unknown winner replies yield incomplete (ok=False), NOT tie/keep_baseline
    cand = tmp_path / "cand"
    base = tmp_path / "base"
    cand.mkdir(); base.mkdir()
    (cand / "main.tex").write_text("\\section{Intro}\nNew.\n", encoding="utf-8")
    (base / "main.tex").write_text("\\section{Intro}\nOld.\n", encoding="utf-8")
    def _bad_cmp_runner(cmd, **kw):
        out_p = Path(cmd[cmd.index("-o") + 1])
        out_p.write_text(json.dumps({"winner": "X", "summary": "nonsense"}), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, "", "")
    res_c = rp.run_compare(cand, base, out_dir=tmp_path / "cmp_out", rounds=3, max_rounds=5, runner=_bad_cmp_runner)
    assert res_c["ok"] is False and res_c["verdict"] == "incomplete" and res_c["completed"] is False

    # B8: C1 survives 2 consecutive empty rechecks; malformed issue & unknown resolved_id & missing recheck file rejected
    cdir = tmp_path / "code"
    cdir.mkdir()
    (cdir / "train.py").write_text("loss = 0\n", encoding="utf-8")
    r_miss = rp.run_code_audit([cdir], out_dir=tmp_path / "ca_miss", recheck_from=tmp_path / "no_recheck.json")
    assert r_miss["ok"] is False and r_miss["clean"] is False

    ok_bad, *_, err_bad = rtl.validate_code_audit_payload({"soundness_5": 5, "issues": [{"severity": "fatal"}]})
    assert ok_bad is False and "summary" in err_bad
    ok_unk, *_, err_unk = rtl.validate_code_audit_payload({"soundness_5": 5, "issues": [], "resolved_ids": ["NO_SUCH"]}, prior_open=[{"id": "C1"}])
    assert ok_unk is False and "unknown" in err_unk

    r1_dir = tmp_path / "ca1"
    r1 = rp.run_code_audit([cdir], out_dir=r1_dir, runner=lambda cmd, **k: subprocess.CompletedProcess(cmd, 0, json.dumps({"soundness_5": 2, "issues": [{"id": "C1", "severity": "critical", "summary": "leak"}]}), ""))
    assert r1["ok"] is True and r1["clean"] is False
    empty_reply = lambda cmd, **k: subprocess.CompletedProcess(cmd, 0, json.dumps({"soundness_5": 5, "issues": []}), "")
    r2_dir = tmp_path / "ca2"
    r2 = rp.run_code_audit([cdir], out_dir=r2_dir, recheck_from=r1_dir / "code_audit_summary.json", runner=empty_reply)
    assert r2["clean"] is False and "C1" in r2["still_open_ids"] and "C1" in r2["missing_prior_ids"]
    r3_dir = tmp_path / "ca3"
    r3 = rp.run_code_audit([cdir], out_dir=r3_dir, recheck_from=r2_dir / "code_audit_summary.json", runner=empty_reply)
    assert r3["clean"] is False and "C1" in r3["still_open_ids"] and "C1" in r3["missing_prior_ids"]


def test_dirty_union_revert_pure_isolation_and_deadline_meta(tmp_path: Path, monkeypatch) -> None:
    # B9: reverting a pre-existing dirty file outside --allow MUST be caught; non-git write rejected
    non_git = tmp_path / "nongit"
    non_git.mkdir()
    assert awd.accept_deliverable(non_git, allow=["a.py"], read_only=False)["ok"] is False

    repo = tmp_path / "git_b9"
    repo.mkdir()
    for c in (["git", "init"], ["git", "config", "user.email", "t@e.com"], ["git", "config", "user.name", "T"]):
        subprocess.run(c, cwd=repo, check=True, capture_output=True)
    (repo / "a.py").write_text("a=1\n", encoding="utf-8")
    (repo / "b.py").write_text("b=1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
    (repo / "b.py").write_text("b=dirty\n", encoding="utf-8")
    base_hashes = awd.snapshot_dirty_hashes(repo)
    # Worker reverts b.py back to HEAD (no longer in git status)
    (repo / "b.py").write_text("b=1\n", encoding="utf-8")
    g = awd.accept_deliverable(repo, allow=["a.py"], baseline_dirty_hashes=base_hashes, read_only=False)
    assert g["ok"] is False and "b.py" in g["changed"]

    # B10: explicit idle_timeout=300 honored on o3; swap_cmd_model inserts -m when missing; 429 deadline keeps actual_model
    assert rds_exec.effective_idle_timeout("openai/o3-pro", 300, 600, explicit=True) == 300.0
    assert rds_exec.effective_idle_timeout("openai/o3-pro", rds_exec.UNSET_IDLE_TIMEOUT, 600, explicit=False) == 900.0
    swapped = rds_exec.swap_cmd_model(["codex", "exec", "-s", "read-only", "-"], "anthropic/claude-opus-4")
    assert "-m" in swapped and swapped[swapped.index("-m") + 1] == "anthropic/claude-opus-4"

    # B11: --pure --write rejected; missing --context rejected; Claude pure uses --tools ""
    assert rds_cli.main(["ask", "--pure", "--write", "a.py", "--repo", str(repo), "hi"]) == 2
    res_miss = dispatch_gpt.dispatch_worker(repo=repo, task_id="mc", prompt="hi", sandbox="read-only", context_files=[repo / "missing.py"], pure_reasoning=True)
    assert res_miss["ok"] is False and res_miss["returncode"] == 2
    cl_cmd = rds_profile.build_codex_exec_cmd(cwd=repo, model="claude-opus-4", out_file=tmp_path / "o.txt", backend="claude", pure_reasoning=True)
    assert "--tools" in cl_cmd and cl_cmd[cl_cmd.index("--tools") + 1] == ""


def test_compute_leases_corrupt_store_cpu_ram_additive_and_fifo_timeout(tmp_path: Path, monkeypatch) -> None:
    lp = tmp_path / "leases.json"
    # C2: corrupt leases.json fails closed without overwriting
    lp.write_text("{broken", encoding="utf-8")
    r_bad = cl.reserve_slot("local", 0, owner="B", lease_path=lp)
    assert r_bad["ok"] is False and r_bad.get("corrupt_store") is True
    assert lp.read_text(encoding="utf-8") == "{broken"

    # C3: dead PID rejected by bind_lease_pid; same-owner duplicate GPU lease requires renew_lease_id
    lp.unlink()
    r1 = cl.reserve_slot("local", 0, owner="A", ttl_min=60, lease_path=lp)
    assert r1["ok"] is True
    lid = r1["lease"]["lease_id"]
    monkeypatch.setattr(cl, "_pid_alive", lambda pid: False if pid == 999999 else True)
    assert cl.bind_lease_pid(lid, 999999, lease_path=lp)["ok"] is False
    assert cl.reserve_slot("local", 0, owner="A", ttl_min=60, lease_path=lp)["ok"] is False
    assert cl.reserve_slot("local", 0, owner="A", ttl_min=60, renew_lease_id=lid, lease_path=lp)["ok"] is True
    cl.release_slot(lid, lease_path=lp)

    # First-class CPU+RAM additive concurrency on 24-core (85% cap = 20 cores) / 64 GB host
    fleet_cpu = [{"name": "local", "reachable": True, "dedicated": True, "cpu_logical": 24, "load_1m": 1.0, "ram_total_gb": 64.0, "ram_avail_gb": 60.0, "gpus": [{"index": 0, "name": "RTX 5090", "total_vram_gb": 32.0, "used_vram_gb": 0.0, "free_vram_gb": 32.0, "util_pct": 0.0, "active_apps": []}]}]
    c1 = cf.preflight_compute(gpus_needed=0, min_cpu=8, min_ram_gb=16.0, host="local", owner="cpu1", reserve=True, lease_path=lp, fleet_override=fleet_cpu)
    c2 = cf.preflight_compute(gpus_needed=0, min_cpu=8, min_ram_gb=16.0, host="local", owner="cpu2", reserve=True, lease_path=lp, fleet_override=fleet_cpu)
    c3 = cf.preflight_compute(gpus_needed=0, min_cpu=8, min_ram_gb=16.0, host="local", owner="cpu3", reserve=True, lease_path=lp, fleet_override=fleet_cpu)
    assert c1["ok"] is True and c2["ok"] is True and c3["ok"] is False  # 8+8=16 <= 20, +8=24 > 20 blocked!
    # GPU job requesting 4 cores + 20GB RAM fits (16+4=20, 32+20=52 <= 60), while 5 cores blocks
    g_no = cf.preflight_compute(gpus_needed=1, min_vram_gb=8.0, min_cpu=5, min_ram_gb=10.0, host="local", owner="gpu1", reserve=True, lease_path=lp, fleet_override=fleet_cpu)
    g_ok = cf.preflight_compute(gpus_needed=1, min_vram_gb=8.0, min_cpu=4, min_ram_gb=20.0, host="local", owner="gpu1", reserve=True, lease_path=lp, fleet_override=fleet_cpu)
    assert g_no["ok"] is False and g_ok["ok"] is True

    # C5: GPUHub A100 40GB parsing, window_open=False blocked, and 78GB on 80GB (usable 76GB) rejected statically
    norm_cls = rds_gpuhub._normalize_class_list([
        {"class": "a100", "gpu_name": "NVIDIA A100 40GB", "total": 2, "free": 1, "window_open": False},
        {"class": "h100", "gpu_name": "NVIDIA H100 80GB", "total": 2, "free": 0, "window_open": True},
    ])
    assert norm_cls[0]["vram_gb"] == 40.0 and norm_cls[0]["window_open"] is False
    ok_78, _ = cf.check_hardware_feasibility([{"name": "gpuhub:h100", "transport": "gpuhub", "reachable": True, "static_total_gpus": 2, "gpu_vram_gb": 80.0, "vram_known": True, "gpus": []}], min_vram_gb=78.0, gpus_needed=1, host="gpuhub:h100")
    assert ok_78 is False

    # C4: FIFO normal timeout returns WAIT_TIMEOUT (NOT CANCELLED)
    lp2 = tmp_path / "leases_fifo.json"
    busy_fleet = [{"name": "local", "reachable": True, "dedicated": True, "cpu_logical": 8, "load_1m": 0.0, "ram_total_gb": 32.0, "ram_avail_gb": 30.0, "gpus": [{"index": 0, "name": "RTX 5090", "total_vram_gb": 32.0, "used_vram_gb": 28.0, "free_vram_gb": 4.0, "util_pct": 90.0, "active_apps": [{"pid": 1}]}]}]
    w_res = cf.wait_for_compute(min_vram_gb=8.0, gpus_needed=1, host="local", wait_timeout_min=0.002, poll_sec=0.02, settle_sec=0.0, lease_path=lp2, fleet_fn=lambda: busy_fleet)
    assert w_res["ok"] is False and w_res["error_code"] == "WAIT_TIMEOUT"


def test_colab_unified_lease_path_and_share_local_copacking(tmp_path: Path, monkeypatch, capsys) -> None:
    import runpy
    lp = tmp_path / "shared_leases.json"
    monkeypatch.setenv("RDS_COMPUTE_LEASE_FILE", str(lp))
    hub = runpy.run_path(str(ROOT / "extras/ops/colab_hub.py"))["main"].__globals__
    hub_dir = tmp_path / "custom_hub"
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.py").write_text("print('ok')\n", encoding="utf-8")
    ids: list[str] = []
    for idx in (1, 2):
        assert hub["main"]([
            "submit", "--hub-dir", str(hub_dir), "--repo-root", str(repo),
            "--script", "a.py", "--out-dir", str(tmp_path / f"o{idx}"), "--name", f"j{idx}",
            "--gpus", "LOCAL", "--share-local", "--no-smoke", "--no-dispatch", "--json",
        ]) == 0
        ids.append(json.loads(capsys.readouterr().out)["id"])

    with hub["_db"](hub_dir) as db:
        # C6: Fleet reserves local:gpu0 -> custom hub dir MUST see it and refuse LOCAL admission
        r_f = cl.reserve_slot("local", 0, owner="fleet_job", ttl_min=60, lease_path=lp)
        assert r_f["ok"] is True
        live_local = {"name": "RTX 5090", "gpu_util": 2.0, "mem_util": 3.0, "mem_used_mib": 1000.0, "free_mib": 31000.0, "mem_total_mib": 32607.0, "temp_c": 50.0}
        row1 = db.execute("SELECT * FROM jobs WHERE id=?", (ids[0],)).fetchone()
        row2 = db.execute("SELECT * FROM jobs WHERE id=?", (ids[1],)).fetchone()
        ok_adm, why = hub["_try_local_allocation"](db, row1, live_local, hub_dir=hub_dir)
        assert ok_adm is False and "fleet lease" in why
        cl.release_slot(r_f["lease"]["lease_id"], lease_path=lp)

        # C7: Two share-local jobs co-pack cleanly on one colab_hub:local_pool lease; duplicate _activate keeps lease alive; finishing last releases it (even via owner_pid CAS path!)
        assert hub["_activate"](db, hub_dir, None, row1, "LOCAL", "local", "LOCAL", "admit1", False) is True
        assert hub["_activate"](db, hub_dir, None, row2, "LOCAL", "local", "LOCAL", "admit2", False) is True
        assert hub["_activate"](db, hub_dir, None, row1, "LOCAL", "local", "LOCAL", "dup", False) is False
        assert len(cl.load_leases(lease_path=lp)) == 1
        with db:
            db.execute("UPDATE jobs SET runner_pid=4242 WHERE id=?", (ids[0],))
            assert hub["_finish"](db, {"id": ids[0]}, 0, 1, "done1", owner_pid=4242) == "done"
        assert len(cl.load_leases(lease_path=lp)) == 1  # job 2 still running!
        with db:
            db.execute("UPDATE jobs SET runner_pid=4243 WHERE id=?", (ids[1],))
            assert hub["_finish"](db, {"id": ids[1]}, 0, 1, "done2", owner_pid=4243) == "done"
        assert len(cl.load_leases(lease_path=lp)) == 0  # last local job done -> released!


def test_program_seal_permutation_frontier_hooks_and_share_privacy(tmp_path: Path, monkeypatch) -> None:
    # D1: duplicate eval_files seals cleanly; missing original fails even if same-name copy sits in run_dir
    ev = tmp_path / "eval_score.py"
    ev.write_text("score = 1\n", encoding="utf-8")
    rdir = tmp_path / "runs" / "r1"
    program.seal_run_spec(rdir, run_id="r1", proposition="P1", pass_line=">=1", falsify_line="<1", repo_root=tmp_path, eval_files=[ev, ev])
    assert program.verify_run_spec(rdir, root=tmp_path)["ok"] is True
    (rdir / "eval_score.py").write_text("score = 1\n", encoding="utf-8")
    ev.unlink()
    assert program.verify_run_spec(rdir, root=tmp_path)["ok"] is False

    # D2: recursive rollup controls ready_leaves; mixed parent/depends_on deadlock & spaced missing evidence caught
    prog_chain = {
        "north_star": "NS",
        "propositions": [
            {"id": "A", "status": "open"},
            {"id": "B", "parent": "A", "status": "open"},
            {"id": "C", "parent": "B", "status": "confirmed", "evidence": ["e"]},
            {"id": "D", "status": "open", "depends_on": ["A"]},
        ],
    }
    assert "D" in program.rollup_propositions(prog_chain)["ready_leaves"]
    prog_chain["propositions"][2]["status"] = "falsified"
    assert "D" not in program.rollup_propositions(prog_chain)["ready_leaves"]

    bad_p = tmp_path / "bad_prog.json"
    bad_p.write_text(json.dumps({
        "north_star": "NS",
        "propositions": [
            {"id": "A", "status": "open"},
            {"id": "B", "parent": "A", "depends_on": ["A"], "status": "confirmed", "evidence": ["./missing file.json", ""]},
        ],
    }), encoding="utf-8")
    chk = program.check_program(bad_p, root=tmp_path)
    assert chk["ok"] is False and any("deadlock" in e for e in chk["errors"]) and any("missing file.json" in e for e in chk["errors"])

    # D3: fragmentation alert is permutation-invariant
    nodes = [
        {"id": "R1", "status": "confirmed", "evidence": ["x"]}, {"id": "C1", "parent": "R1", "status": "confirmed", "evidence": ["x"]},
        {"id": "R2", "status": "confirmed", "evidence": ["x"]}, {"id": "C2", "parent": "R2", "status": "confirmed", "evidence": ["x"]},
        {"id": "R3", "status": "confirmed", "evidence": ["x"]}, {"id": "C3", "parent": "R3", "status": "confirmed", "evidence": ["x"]},
    ]
    p_a, p_b = tmp_path / "pa.json", tmp_path / "pb.json"
    p_a.write_text(json.dumps({"north_star": "NS", "propositions": nodes}), encoding="utf-8")
    p_b.write_text(json.dumps({"north_star": "NS", "propositions": list(reversed(nodes))}), encoding="utf-8")
    assert program.align_program(p_a)["fragmentation_alert"]["flagged"] is True
    assert program.align_program(p_b)["fragmentation_alert"]["flagged"] is True

    # D4 + D5: frontier strips fake IDs from mixed strings, new_papers_to_save, and free text; max_papers=0 returns 0; non-dict JSONL rejected
    f_bad = tmp_path / "fr.jsonl"
    f_bad.write_text("[]\n", encoding="utf-8")
    with pytest.raises(ValueError):
        rds_frontier.add_frontier_entry(f_bad, paper_id="arXiv:2601.12345", title="T", finding="F")

    monkeypatch.setattr(fa, "_expand_queries", lambda *a, **k: (["q1"], ""))
    fake_fetch = lambda *a, **k: {"unseen": [{"id": "arXiv:2601.12345", "title": "Real Paper", "date": "2026-01-01", "abstract": "real"}], "new_papers": [], "already_known": []}
    monkeypatch.setattr(rds_frontier, "check_anti_reinvention", lambda *a, **k: {"matches": []})
    res0 = fa.align_frontier("new architecture", project_root=tmp_path, max_papers=0, dry_run=True, fetcher=fake_fetch, allow_network=False)
    assert res0["papers_considered"] == 0
    fake_llm = json.dumps({
        "sota_horizon": "Builds on arXiv:2601.12345 and arXiv:9999.99999.",
        "field_relation": "extendable",
        "prior_weaknesses_and_our_edge": [
            {"paper_id": "arXiv:2601.12345 and arXiv:9999.99999", "weakness": "mix", "how_we_beat_it": "better"},
            {"paper_id": "arXiv:2601.12345", "weakness": "slow", "how_we_beat_it": "fast"},
        ],
        "must_cite_baselines": [{"id": "arXiv:2601.12345", "why": "base"}, {"id": "arXiv:9999.99999", "why": "fake"}],
        "new_papers_to_save": [{"id": "arXiv:9999.99999", "finding": "fake"}],
    })
    res1 = fa.align_frontier("new architecture", project_root=tmp_path, max_papers=5, dry_run=True, fetcher=fake_fetch, caller=lambda *a, **k: (fake_llm, ""), allow_network=False)
    al = res1["alignment"]
    assert "9999.99999" not in json.dumps(al) and len(al["new_papers_to_save"]) == 0 and len(al["prior_weaknesses_and_our_edge"]) == 1

    # D7: experience_brief delta detects NOTEBOOK edits when BELIEFS exists; frontier hook skips unrelated formatting prompt; unknown state_trigger fails closed
    proj_h = tmp_path / "proj_h"
    proj_h.mkdir()
    (proj_h / "BELIEFS.md").write_text("# Beliefs\nCore belief 1.\n", encoding="utf-8")
    (proj_h / "NOTEBOOK.md").write_text("# Notebook\nFact A.\n", encoding="utf-8")
    b1 = experience_brief.build_brief(proj_h, session_id="s_d7", delta_only=True)
    assert b1 != ""
    assert experience_brief.build_brief(proj_h, session_id="s_d7", delta_only=True) == ""
    (proj_h / "NOTEBOOK.md").write_text("# Notebook\nFact B updated.\n", encoding="utf-8")
    b3 = experience_brief.build_brief(proj_h, session_id="s_d7", delta_only=True)
    assert "Fact B updated" in b3
    assert skill_router._state_predicate_matches("unknown_predicate", proj_h) is False

    # share.py: supports propositions AND blocks local-home / API-token leaks
    sh_proj = tmp_path / "sh_proj"
    sh_proj.mkdir()
    (sh_proj / "ev.md").write_text("Clean result: 95.0% accuracy.\n", encoding="utf-8")
    (sh_proj / "program.json").write_text(json.dumps({"program": "demo", "north_star": {"current": "NS"}, "propositions": [{"id": "P1", "status": "confirmed", "evidence": ["ev.md"]}]}), encoding="utf-8")
    man = share.export(sh_proj / "program.json", sh_proj, tmp_path / "sh_out", "2026-12-12", extra_files=())
    assert "evidence/ev.md" in man["files"] and share.check_shared(tmp_path / "sh_out") == []
    leaked_home = "C:\\U" + "sers\\alice\\secret"
    (sh_proj / "ev.md").write_text(f"Leaked path {leaked_home} and sk-1234567890abcdefghijklmno\n", encoding="utf-8")
    with pytest.raises(ValueError, match="privacy leak"):
        share.export(sh_proj / "program.json", sh_proj, tmp_path / "sh_out2", "2026-12-12", extra_files=())
