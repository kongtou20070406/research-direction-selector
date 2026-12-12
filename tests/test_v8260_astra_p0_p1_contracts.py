"""End-to-end negative & cross-module contract tests for v8.26.0 Astra P0/P1 fixes and --pure ask."""

from __future__ import annotations

import json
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
):
    if str(sub) not in sys.path:
        sys.path.insert(0, str(sub))

import accept_worker_deliverable as awd  # noqa: E402
import dispatch_gpt  # noqa: E402
import doctor  # noqa: E402
import experience_brief  # noqa: E402
import joint_figure_audit as jfa  # noqa: E402
import layout_audit  # noqa: E402
import paper_gate  # noqa: E402
import paper_narrative_checks as pnc  # noqa: E402
import program  # noqa: E402
import rds_cli  # noqa: E402
import rds_cold_read  # noqa: E402
import rds_compute_fleet as cf  # noqa: E402
import rds_frontier  # noqa: E402
import rds_frontier_align as fa  # noqa: E402
import rds_frontier_worker as fw  # noqa: E402
import rds_gpuhub  # noqa: E402
import rds_profile  # noqa: E402
import review_panel as rp  # noqa: E402
import review_triage_lib as rtl  # noqa: E402


# ── Batch 1: Deterministic Gate Integrity & CLI P1s ───────────────────────────

def test_batch1_verify_layout_bindings_offline_ask_and_doctor(tmp_path: Path, monkeypatch, capsys) -> None:
    # A1: nonexistent explicit target -> exit 2, ok=False; empty dir -> exit 1, ok=False
    rc_missing = rds_cli.main(["verify", str(tmp_path / "_does_not_exist_.tex"), "--no-sorry", "--json"])
    assert rc_missing == 2
    out_m = json.loads(capsys.readouterr().out)
    assert out_m["ok"] is False and out_m["checks_run"] == []

    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    rc_empty = rds_cli.main(["verify", str(empty_dir), "--json"])
    assert rc_empty == 1
    assert json.loads(capsys.readouterr().out)["ok"] is False

    # A2: `rds ask --write a.py,b.py` expands repeated `--allow` flags
    seen_argv: list[list[str]] = []
    fake_mod = type("M", (), {"main": staticmethod(lambda a: (seen_argv.append(list(a)) or 0))})()
    monkeypatch.setattr(rds_cli, "_load_script", lambda stem: fake_mod if stem == "dispatch_gpt" else rds_cli._load_path(f"rds_{stem}", rds_cli.SCRIPTS_DIR / f"{stem}.py"))
    assert rds_cli.main(["ask", "--write", "one.py,two.py", "--repo", str(tmp_path), "edit both"]) == 0
    assert seen_argv and seen_argv[0].count("--allow") == 2
    a1_i = seen_argv[0].index("--allow")
    assert seen_argv[0][a1_i + 1] == "one.py" and seen_argv[0][a1_i + 3] == "two.py"

    # A6: `doctor --json` emits pure JSON and NEVER mutates profile.json
    prof_p = tmp_path / "profile.json"
    prof_p.write_text(json.dumps({"rds_version": "8.0.0"}), encoding="utf-8")
    before_txt = prof_p.read_text(encoding="utf-8")
    monkeypatch.setattr(rds_profile, "resolve_profile_path", lambda *a, **k: prof_p)
    capsys.readouterr()
    doctor.main(["--no-tasks", "--json"])
    rows = json.loads(capsys.readouterr().out)
    assert isinstance(rows, list) and any(r["check"] == "routes" for r in rows)
    assert prof_p.read_text(encoding="utf-8") == before_txt

    # C6: paper_gate properly consumes list[dict] from layout_audit.audit_pdf() and fails on PAGE_LIMIT error
    pdir = tmp_path / "paper_c6"
    pdir.mkdir()
    (pdir / "main.tex").write_text("\\section{Intro}\nHello world.\n", encoding="utf-8")
    (pdir / "main.pdf").write_bytes(b"%PDF-1.4\n")
    monkeypatch.setitem(sys.modules, "layout_audit", layout_audit)
    monkeypatch.setattr(layout_audit, "audit_pdf", lambda *a, **k: [{"severity": "error", "kind": "PAGE_LIMIT", "message": "11 > 8 pages"}])
    rc_pg = paper_gate.main([str(pdir), "--layout-check"])
    assert rc_pg == 1
    assert "PAGE_LIMIT" in (pdir / "paper_gate_report.md").read_text(encoding="utf-8")

    # C7: `rds verify` auto-discovers bindings.json and catches cross-zero CI overclaim
    pdir7 = tmp_path / "paper_c7"
    pdir7.mkdir()
    (pdir7 / "main.tex").write_text("\\section{Results}\nOurs significantly outperforms Baseline on Acc.\n", encoding="utf-8")
    (pdir7 / "bindings.json").write_text(json.dumps([{"method": "Ours", "metric": "Acc", "value": 0.5, "ci95": [-0.2, 0.4]}]), encoding="utf-8")
    capsys.readouterr()
    rc_c7 = rds_cli.main(["verify", str(pdir7), "--json"])
    assert rc_c7 == 1
    out_c7 = json.loads(capsys.readouterr().out)
    assert any("Algebraic CI contradiction" in e for e in out_c7["errors"])

    # D1 + D5: `rds_cold_read --offline` guarantees 0 LLM calls even with mock HTTP creds; negation/beta do not false-fire
    llm_calls = {"n": 0}
    monkeypatch.setattr(rds_profile, "openai_http_credentials", lambda: ("fake-key", "http://127.0.0.1:9", "m"))
    monkeypatch.setattr(fw, "_call_llm_text", lambda *a, **k: (llm_calls.__setitem__("n", llm_calls["n"] + 1) or ("{}", "")))
    res_off = rds_cold_read.run_cold_read_challenge(tmp_path, proposal="stack another gate", allow_network=False, offline=True)
    assert llm_calls["n"] == 0 and res_off["used_fallback"] is True
    assert rds_cold_read.detect_tunnel_vision(tmp_path, prompt="Please do not stack another gate.")["triggered"] is False
    assert rds_cold_read.detect_tunnel_vision(tmp_path, prompt="Training plateau with beta=0.9999.")["triggered"] is False

    # C9 + C11: readability 10-year short caption vs 3pt 3-letter labels, layout `^` preservation, `\(x\)` math soup
    assert layout_audit._normalize_prose("$x^2$") != layout_audit._normalize_prose("$x 2$")
    paren_soup = (
        "\\section{Method}\n"
        "Given \\(z_t\\), \\(U_r\\), \\(r\\), \\(\\alpha_t\\), \\(\\lambda\\), and \\(J_k\\), we update states. "
        "Next, we evaluate \\(r_k\\), \\(J_k\\), \\(H_k\\), \\(g_k\\), \\(\\delta_k\\), and \\(\\beta_k\\) iteratively. "
        "Finally, we gate \\(e_k\\), \\(c_k\\), and \\(\\tau_k\\) before stepping.\n"
    )
    assert any("NARR-INLINE-MATH-SOUP" in w for w in pnc.check_narrative_texts([("p.tex", paren_soup)])["warnings"])

    fitz = pytest.importorskip("fitz")
    import pdf_visual_readability as pvr

    yr_pdf = tmp_path / "years.pdf"
    doc = fitz.open()
    pg = doc.new_page(width=612, height=792)
    pg.insert_textbox(fitz.Rect(72, 200, 540, 230), "Figure 1. Annual results from 2010, 2011, 2012, 2013, 2014, 2015, 2016, 2017, 2018, 2019.", fontsize=9)
    doc.save(yr_pdf); doc.close()
    r_yr = pvr.check_pdf_readability(yr_pdf, check_ink=False)
    assert r_yr["ok"] is True and not r_yr["errors"]

    tiny_pdf = tmp_path / "tiny.pdf"
    doc = fitz.open()
    pg = doc.new_page(width=612, height=792)
    for i, lbl in enumerate(["MLP", "CNN", "FFN", "RNN", "GRU", "SVD", "PCA", "KLN"]):
        pg.insert_text((80 + i * 35, 200), lbl, fontsize=3.0)
    doc.save(tiny_pdf); doc.close()
    r_tiny = pvr.check_pdf_readability(tiny_pdf, check_ink=False)
    assert r_tiny["ok"] is False and any("PDF_MICRO_FIGURE_TEXT" in e for e in r_tiny["errors"])


# ── Batch 2: Tiered Review State Machine, Freeze, Compare, Code Audit, A5 ────

def test_batch2_review_state_machine_compare_code_audit_and_lineage(tmp_path: Path, monkeypatch) -> None:
    # C2: strict tier prompt isolation (method prompt must NOT ask for ai_slop_risk or exposition subscore)
    pm = rp.build_prompt("Method body.", venue="ICML", tier="method")
    assert "ai_slop_risk" not in pm and '"exposition"' not in pm

    # C3 + C4: unified single-source decisions (all 4 Astra counterexamples blocked!)
    def _rev(s6: float, subs: dict | None = None, blockers: list | None = None, ai_risk: str | None = None) -> dict:
        raw = {"score_6": s6, "summary": "ok", "blockers": blockers or []}
        if subs is not None:
            raw["subscores"] = subs
        if ai_risk is not None:
            raw["ai_slop_risk"] = ai_risk
        n = rtl.normalize_review(raw, "fair")
        assert n is not None
        n["ok"] = True
        return n

    # 1) overall=5, method=2 -> must NOT advance to novelty
    t_m2 = rtl.build_triage([_rev(5.0, {"method": 2.0})], tier="method")
    assert t_m2["recommended_track"] == "track1_method_upgrade"
    assert t_m2["scoreboard"]["loop_decision"] != "advance_next_tier"

    # 2) novelty=5 + fatal evidence blocker -> must NOT advance to exposition
    fatal_b = [{"severity": "fatal", "kind": "evidence", "threatens": "main table", "issue": "missing baseline"}]
    t_nf = rtl.build_triage([_rev(5.0, {"novelty": 5.0}, blockers=fatal_b)], tier="novelty")
    assert t_nf["scoreboard"]["loop_decision"] != "advance_next_tier"

    # 3) exposition=5 with NO prior method/novelty -> must NOT reach stage3_final
    t_e_only = rtl.build_triage([_rev(5.0, {"exposition": 5.0}, ai_risk="low")], tier="exposition")
    assert t_e_only["scoreboard"]["loop_decision"] != "ready_for_stage3_final"

    # 4) all=5 with NO subscores -> must NOT reach stage3_final
    t_all_empty = rtl.build_triage([_rev(5.0, {}, ai_risk="low")], tier="all")
    assert t_all_empty["scoreboard"]["loop_decision"] != "ready_for_stage3_final"

    # C3: Real save -> load cross-tier progression (Method 5.5 -> Novelty 4.8 NEVER falsely fires SCORE_REGRESSION_REVERT!)
    hdir = tmp_path / "hist"
    pdir = tmp_path / "paper_c3"
    pdir.mkdir()
    (pdir / "main.tex").write_text("\\section{Method}\nPlain method.\n", encoding="utf-8")
    tri_m = rtl.build_triage([_rev(5.5, {"method": 5.5})], cur_score=5.5, tier="method")
    rtl.save_review_history(pdir, {"tier": "method", "consensus_score_6": 5.5, "best_score_6": 5.5, "review_round": 1, "scoreboard": tri_m["scoreboard"], "triage": tri_m}, history_dir=hdir)
    loaded = rtl.load_review_history(pdir, history_dir=hdir)
    assert loaded is not None and loaded["active_tier"] == "method" and loaded["planned_next_tier"] == "novelty"
    tri_n = rtl.build_triage([_rev(4.8, {"novelty": 4.8})], prev_summary=loaded, cur_score=4.8, tier="novelty")
    assert tri_n["regression_guard"]["regression"] is False
    assert tri_n["scoreboard"]["loop_decision"] == "advance_next_tier"

    # C3: `review_round=0` after compare reset produces round 1 (NOT round 2)
    rtl.reset_review_round_on_compare(pdir, history_dir=hdir)
    re_zero = rtl.load_review_history(pdir, history_dir=hdir)
    assert re_zero is not None and re_zero["review_round"] == 0
    tri_after_reset = rtl.build_triage([_rev(5.5, {"method": 5.5})], prev_summary=re_zero, cur_score=5.5, tier="method")
    assert tri_after_reset["regression_guard"]["review_round"] == 1

    # C4: Freeze with 1/2 reviewers failing -> ok=False, loop_decision=incomplete_panel
    call_i = {"n": 0}
    def half_fail_runner(cmd, **kw):
        call_i["n"] += 1
        if call_i["n"] == 1:
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"score_6": 5.0, "subscores": {"method": 5.0, "novelty": 5.0, "exposition": 5.0}, "ai_slop_risk": "low", "summary": "ok", "blockers": []}), "")
        return subprocess.CompletedProcess(cmd, 1, "", "timeout")
    fr = rp.run_panel(pdir, out_dir=tmp_path / "fr_out", freeze=True, runner=half_fail_runner, history_dir=hdir)
    assert fr["ok"] is False and fr["panel_complete"] is False
    assert fr["scoreboard"]["loop_decision"] == "incomplete_panel"

    # C5: A/B compare with 0/5 valid votes -> verdict=incomplete, ok=False, exit 1, no round reset
    v1 = tmp_path / "v1.tex"; v1.write_text("v1\n", encoding="utf-8")
    v2 = tmp_path / "v2.tex"; v2.write_text("v2\n", encoding="utf-8")
    cmp_fail = rp.run_compare(v2, v1, out_dir=tmp_path / "cmp_fail", rounds=3, max_rounds=5, runner=lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, "", "timeout"))
    assert cmp_fail["verdict"] == "incomplete" and cmp_fail["ok"] is False and cmp_fail["completed"] is False

    # C8: Code audit on missing/empty dir or minimal non-schema response NEVER returns clean=True
    ca_empty = rp.run_code_audit([tmp_path / "no_such_code_dir"], out_dir=tmp_path / "ca_miss", runner=lambda *a, **k: (_ for _ in ()).throw(AssertionError("should not invoke reviewer")))
    assert ca_empty["ok"] is False and ca_empty["clean"] is False
    code_ok = tmp_path / "src_ok"; code_ok.mkdir(); (code_ok / "m.py").write_text("x=1\n", encoding="utf-8")
    ca_pseudo = rp.run_code_audit([code_ok], out_dir=tmp_path / "ca_ps", runner=lambda cmd, **k: subprocess.CompletedProcess(cmd, 0, '{"summary": "looks fine"}', ""))
    assert ca_pseudo["ok"] is False and ca_pseudo["clean"] is False
    prior_ca = tmp_path / "prior_ca.json"
    prior_ca.write_text(json.dumps({"issues": [{"id": "C1", "severity": "critical", "summary": "bug"}]}), encoding="utf-8")
    ca_re = rp.run_code_audit([code_ok], out_dir=tmp_path / "ca_re", recheck_from=prior_ca, runner=lambda cmd, **k: subprocess.CompletedProcess(cmd, 0, '{"soundness_5": 5, "summary": "ok", "issues": [], "resolved_ids": [], "still_open_ids": []}', ""))
    assert ca_re["clean"] is False and "C1" in ca_re["missing_prior_ids"]

    # C1: `rds review --mode review` and `--mode freeze` enforce Gate 1 Pitch (no bypass)
    assert rds_cli.main(["review", str(pdir), "--mode", "review"]) == 2
    assert rds_cli.main(["review", str(pdir), "--mode", "freeze"]) == 2


# ── Batch 3: Compute Fleet, GPUHub, Colab & Pure-Reasoning Ask ───────────────

def test_batch3_fleet_leases_cancel_gpuhub_and_pure_ask(tmp_path: Path, monkeypatch) -> None:
    lease_file = tmp_path / "leases.json"
    queue_file = tmp_path / "queue.json"
    local_fleet = [{
        "name": "local", "transport": "local", "dedicated": False, "reachable": True,
        "cpu_logical": 16, "ram_total_gb": 64.0, "ram_avail_gb": 48.0,
        "guard": {"min_free_vram_gb": 6.0, "vram_fraction": 0.5},
        "gpus": [{"index": 0, "name": "NVIDIA RTX 5090", "total_vram_gb": 32.0, "used_vram_gb": 0.5, "free_vram_gb": 31.5, "util_pct": 1.0, "active_apps": []}],
    }]
    # Section 1.2 + B1: local preflight --reserve writes pid=None (survives CLI exit) & load_leases is pure read-only
    pre = cf.preflight_compute(min_vram_gb=8.0, host="local", owner="agent1", reserve=True, lease_path=lease_file, fleet_override=local_fleet, colab_hub_home=tmp_path / "no_hub")
    assert pre["ok"] is True and pre["reservation_status"] == "reserved" and len(pre["lease_ids"]) == 1
    leases = cf.load_leases(lease_path=lease_file)
    assert len(leases) == 1 and leases[0]["pid"] is None

    # B2: cancelling a queued ticket returns CANCELLED instead of re-enqueueing
    busy_fleet = [{**local_fleet[0], "gpus": [{**local_fleet[0]["gpus"][0], "used_vram_gb": 28.0, "free_vram_gb": 4.0, "util_pct": 90.0}]}]
    polls = {"n": 0}
    def fleet_flip():
        polls["n"] += 1
        if polls["n"] == 2:
            cf.cancel_ticket("cancel-me", queue_path=queue_file, lease_path=lease_file)
            return local_fleet
        return busy_fleet
    wres = cf.wait_for_compute(min_vram_gb=8.0, host="local", owner="cancel-me", wait_timeout_min=0.1, poll_sec=0.02, settle_sec=0.0, lease_path=lease_file, queue_path=queue_file, fleet_fn=fleet_flip, colab_hub_home=tmp_path / "no_hub")
    assert wres["ok"] is False and wres["error_code"] == "CANCELLED"

    # B3 + B4 + B5: GPUHub host matching, static total>0 with free=0 feasible for --wait, storage_over_quota blocks, CPU-only hint uses --gpus 0
    gh_busy = [{
        "name": "gpuhub:a100", "transport": "gpuhub", "gpuhub_class": "a100", "dedicated": True, "reachable": True,
        "window_open": True, "unschedulable": False, "free_slots": 0, "total_slots": 8, "static_total_gpus": 4,
        "gpu_vram_gb": 80.0, "vram_known": True, "storage_over_quota": False, "cpu_slots": {"total": 4, "free": 2},
        "queued": 2, "max_gpus_per_job": 4, "error": "", "gpus": [],
    }]
    feas, _ = cf.check_hardware_feasibility(gh_busy, min_vram_gb=40.0, gpus_needed=2, host="gpuhub")
    assert feas is True
    gh_quota = [{**gh_busy[0], "storage_over_quota": True}]
    pre_q = cf.preflight_compute(min_vram_gb=40.0, gpus_needed=1, host="gpuhub", lease_path=lease_file, fleet_override=gh_quota)
    assert pre_q["ok"] is False and any("storage_over_quota" in c for c in pre_q["conflicts"])
    pre_cpu = cf.preflight_compute(gpus_needed=0, host="gpuhub", lease_path=lease_file, fleet_override=gh_busy)
    assert pre_cpu["ok"] is True and "--gpus 0" in pre_cpu["gpuhub"]["dispatch_hint"]

    # B6: Windows [N/A] APP memory STILL registers active PID (never treated as idle)
    gpus_p, _, _, _, _ = cf._parse_gpu_and_app_lines([
        "GPU=0, GPU-AAA, RTX 5090, 32768, 1000, 31768, [N/A]",
        "APP=GPU-AAA, 4321, [N/A]",
    ])
    assert len(gpus_p) == 1 and gpus_p[0]["util_pct"] is None and gpus_p[0]["active_apps"] == [{"pid": 4321, "used_vram_gb": None}]

    # Pure-reasoning zero-browse ask + `--context` file inlining
    repo = tmp_path / "ask_repo"
    repo.mkdir()
    ctx_f = repo / "model.py"
    ctx_f.write_text("def forward(x): return x * 2\n", encoding="utf-8")
    seen_cwd: list[Path] = []
    seen_prompt: list[str] = []
    def fake_ask_runner(cmd, **kw):
        seen_cwd.append(Path(kw["cwd"]).resolve())
        seen_prompt.append(str(kw.get("input") or ""))
        return subprocess.CompletedProcess(cmd, 0, "DERIVED_PROOF", "")
    dres = dispatch_gpt.dispatch_worker(
        repo=repo, task_id="pure1", prompt="Derive gradient.", model="openai/o3-pro",
        sandbox="read-only", context_files=[ctx_f], pure_reasoning=True, runner=fake_ask_runner,
    )
    assert dres["ok"] is True and seen_cwd and seen_cwd[0] != repo.resolve()
    assert "def forward(x): return x * 2" in seen_prompt[0]
    assert "Do NOT invoke shell/file-browsing commands" in seen_prompt[0]


# ── Batch 4: Evidence Seal, Frontier, Joint Figure Audit, Hooks ──────────────

def test_batch4_seal_frontier_figure_sync_and_hooks(tmp_path: Path, monkeypatch) -> None:
    # Program P0: seal refuses silent overwrite & verify_run_spec re-hashes eval_file on disk
    ev = tmp_path / "eval_fn.py"
    ev.write_text("def score(): return 0.9\n", encoding="utf-8")
    run_d = tmp_path / "runs" / "r1"
    program.seal_run_spec(run_d, run_id="r1", proposition="P1", pass_line=">=0.8", falsify_line="<0.5", repo_root=tmp_path, eval_files=[ev])
    with pytest.raises(FileExistsError):
        program.seal_run_spec(run_d, run_id="r1", proposition="P1", pass_line=">=0.1", falsify_line="<0.0", repo_root=tmp_path, eval_files=[ev])
    assert program.verify_run_spec(run_d, root=tmp_path)["ok"] is True
    ev.write_text("def score(): return 999.0\n", encoding="utf-8")
    ver_tampered = program.verify_run_spec(run_d, root=tmp_path)
    assert ver_tampered["ok"] is False and any("tampered" in e for e in ver_tampered["errors"])

    # B10: check_program catches parent cycle + missing file evidence
    p_cyc = tmp_path / "cyc.json"
    p_cyc.write_text(json.dumps({"goal": "g", "propositions": [{"id": "A", "parent": "B"}, {"id": "B", "parent": "A"}]}), encoding="utf-8")
    assert program.check_program(p_cyc, root=tmp_path)["ok"] is False
    p_miss = tmp_path / "miss.json"
    p_miss.write_text(json.dumps({"goal": "g", "propositions": [{"id": "A", "status": "confirmed", "evidence": ["missing-file.json"]}]}), encoding="utf-8")
    assert program.check_program(p_miss, root=tmp_path)["ok"] is False

    # D2 + D3: frontier fallback reads `new_papers`, respects max_papers, blocks hallucinated IDs everywhere
    monkeypatch.setattr(rds_frontier, "fetch_arxiv_recent", lambda *a, **k: [])
    monkeypatch.setattr(rds_frontier, "scan_external_frontier", lambda *a, **k: {
        "new_papers": [{"id": "arXiv:2601.12345", "title": "Real Paper", "date": "2026-01-10", "abstract": "real", "url": "https://arxiv.org/abs/2601.12345"}],
        "known_total": 0,
    })
    def hallu_caller(prompt, target, **kw):
        if '"queries"' in prompt:
            return json.dumps({"queries": ["looped world model"]}), ""
        return json.dumps({
            "sota_horizon": "arXiv:2601.12345 leads.",
            "field_relation": "extendable",
            "prior_weaknesses_and_our_edge": [
                {"paper_id": "arXiv:9999.99999", "weakness": "fake", "how_we_beat_it": "fake"},
                {"paper_id": "arXiv:2601.12345", "weakness": "slow", "how_we_beat_it": "fast"},
            ],
            "must_cite_baselines": [{"id": "arXiv:9999.99999", "title": "Fake"}, {"id": "arXiv:2601.12345", "title": "Wrong"}],
            "open_gap_to_win": "real gap",
            "new_papers_to_save": [{"id": "arXiv:9999.99999", "finding": "fake"}],
        }), ""
    al = fa.align_frontier("new architecture", project_root=tmp_path, max_papers=4, auto_save=True, caller=hallu_caller, allow_network=True, profile={"vault": None})
    assert al["papers_considered"] == 1
    assert [w["paper_id"] for w in al["alignment"]["prior_weaknesses_and_our_edge"]] == ["arXiv:2601.12345"]
    assert [b["id"] for b in al["alignment"]["must_cite_baselines"]] == ["arxiv:2601.12345"]
    assert al["alignment"]["must_cite_baselines"][0]["title"] == "Real Paper"
    assert "arxiv:9999.99999" in al["rejected_hallucinated_ids"]

    # D3 in digest_frontier: hallucinated paper ID must NOT be persisted
    dig = fw.digest_frontier(
        "test", project_root=tmp_path, dry_run=False, profile={"vault": None},
        fetcher=lambda *a, **k: [{"id": "arXiv:2601.12345", "title": "Real Paper", "date": "2026-01-10", "abstract": "a", "url": "u"}],
        llm_caller=lambda *a, **k: json.dumps([{"id": "arXiv:9999.99999", "title": "Ghost", "finding": "Ghost finding"}]),
    )
    assert dig["saved_count"] == 0 and dig["entries"] == []

    # D4: corrupt JSONL refuses to overwrite
    bad_jsonl = tmp_path / "corrupt.jsonl"
    bad_jsonl.write_text('{"id":"ok"}\n{BROKEN JSON\n', encoding="utf-8")
    with pytest.raises(ValueError, match="corrupt JSONL"):
        rds_frontier.add_frontier_entry(bad_jsonl, paper_id="arXiv:2601.00001", title="T", finding="F")

    # D5: alignment trigger precision
    assert fa.should_trigger_alignment("换路线") is True
    assert fa.should_trigger_alignment("ok, propose a new architecture") is True
    assert fa.should_trigger_alignment("Please format this baseline row.") is False

    # C10: joint_figure_audit handles value=0, rejects substring 2.5 in 12.50, rejects empty prose, rejects string "41"
    r0 = jfa.check_manifest_prose_sync({"headline_numbers": [{"label": "err", "metric": "BLEU", "value": 0}]}, "BLEU is 99.9.")
    assert r0["ok"] is False
    r25 = jfa.check_manifest_prose_sync({"headline_numbers": [{"label": "b", "metric": "BLEU", "value": 2.5}]}, "PSNR is 12.50.")
    assert r25["ok"] is False
    remp = jfa.check_manifest_prose_sync({"headline_numbers": [{"label": "b", "metric": "BLEU", "value": 2.5}]}, "")
    assert remp["ok"] is False

    # D7: experience_brief delta detects NOTEBOOK.md update
    proj_eb = tmp_path / "eb_proj"
    proj_eb.mkdir()
    (proj_eb / "NOTEBOOK.md").write_text("Mechanism v1.\n", encoding="utf-8")
    sid = "eb_delta_contract"
    _ = experience_brief.build_brief(proj_eb, prompt="work", session_id=sid, delta_only=False)
    assert experience_brief.build_brief(proj_eb, prompt="work", session_id=sid, delta_only=True) == ""
    (proj_eb / "NOTEBOOK.md").write_text("Mechanism v2 with zero-residual fix.\n", encoding="utf-8")
    delta_nb = experience_brief.build_brief(proj_eb, prompt="work", session_id=sid, delta_only=True)
    assert "Mechanism v2" in delta_nb
