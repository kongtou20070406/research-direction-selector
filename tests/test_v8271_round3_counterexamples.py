"""Adversarial regression suite closing EVERY Round-3 P0 counterexample across P0-A..P0-E and Peer H1..H7."""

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
    ROOT / "skills" / "research-gate" / "scripts",
    ROOT / "extras" / "ops",
    ROOT / "extras" / "collab",
):
    if str(sub) not in sys.path:
        sys.path.insert(0, str(sub))

import dispatch_gpt  # noqa: E402
import joint_figure_audit as jfa  # noqa: E402
import latex_text  # noqa: E402
import manuscript_formal as mf  # noqa: E402
import program  # noqa: E402
import rds_compute_fleet as cf  # noqa: E402
import rds_compute_leases as cl  # noqa: E402
import rds_frontier  # noqa: E402
import rds_frontier_align as fa  # noqa: E402
import rds_frontier_worker as fw  # noqa: E402
import rds_peer  # noqa: E402
import rds_peer_mcp as mcp  # noqa: E402
import rds_peer_store as pstore  # noqa: E402
import rds_peer_worker as pworker  # noqa: E402
import rds_profile  # noqa: E402
import review_panel as rp  # noqa: E402
import review_triage_lib as rtl  # noqa: E402
import share  # noqa: E402


def _fake_peer_runner(payload: dict | str, *, rc: int = 0, stderr: str = "", seen: list[str] | None = None):
    raw = json.dumps(payload, ensure_ascii=False) if isinstance(payload, dict) else str(payload)

    def _run(cmd, **kw):
        if seen is not None:
            seen.append(str(kw.get("input") or ""))
        if "-o" in cmd:
            Path(cmd[cmd.index("-o") + 1]).write_text(raw, encoding="utf-8")
        return subprocess.CompletedProcess(cmd, rc, stdout=raw, stderr=stderr)

    return _run


def test_p0a_metric_pairing_bindings_coverage_code_audit_conservation_and_rollback(tmp_path: Path) -> None:
    # 1. Bidirectional % check & clause-paired metric/value check + auto-discover non-dict manifest rejection
    assert latex_text.match_numeric_token_in_text("2.5", "Accuracy is 2.5%.") is False
    assert latex_text.match_numeric_token_in_text("2.5%", "Accuracy is 2.5%.") is True
    r_pair = jfa.check_manifest_prose_sync(
        {"headline_numbers": [{"label": "psnr", "metric": "PSNR", "value": 2.5}]},
        "PSNR=31.0, BLEU=2.5.",
    )
    assert r_pair["ok"] is False and any("MANIFEST_METRIC_DRIFT" in e for e in r_pair["errors"])
    mp = tmp_path / "p_auto"
    mp.mkdir()
    (mp / "main.tex").write_text("\\section{Intro}\nPSNR is 31.0.\n", encoding="utf-8")
    (mp / "figure_manifest.json").write_text(json.dumps(["bad_entry"]), encoding="utf-8")
    assert jfa.check_paper_manifests(mp)["ok"] is False

    # 2. Empty binding {} rejected & value mismatch caught in prose
    bp = tmp_path / "p_bind"
    bp.mkdir()
    (bp / "main.tex").write_text("\\section{Results}\nOurs achieves 31.0 dB PSNR.\n", encoding="utf-8")
    (bp / "bindings.json").write_text(json.dumps([{}]), encoding="utf-8")
    errs_empty, _ = mf.verify_manuscript(bp)
    assert any("malformed bindings entry" in e for e in errs_empty)
    (bp / "bindings.json").write_text(json.dumps([{"method": "Ours", "metric": "PSNR", "value": 2.5}]), encoding="utf-8")
    errs_val, _ = mf.verify_manuscript(bp)
    assert any("Binding value mismatch" in e for e in errs_val)

    # 3. Reverse experiment coverage ignores LaTeX comments `% M1` and rejects wrong-run_id / wrong-dataset binding
    cp = tmp_path / "p_cov"
    cp.mkdir()
    (cp / "main.tex").write_text("% M1 on DatasetB\n\\section{Results}\nOther method runs.\n", encoding="utf-8")
    (cp / "bindings.json").write_text(json.dumps([{"run_id": "R1", "method": "M1", "dataset": "DatasetA", "metric": "PSNR", "value": 30.0}]), encoding="utf-8")
    (cp / "experiment_coverage.json").write_text(json.dumps([{"run_id": "R2", "model": "M1", "dataset": "DatasetB", "status": "completed"}]), encoding="utf-8")
    errs_cov, _ = mf.verify_manuscript(cp, no_sorry=True)
    assert any("UNCOVERED-COMPLETED-RUN" in e and "R2" in e for e in errs_cov)

    # 4. Multi-round code-audit conserves C1 across invalid-JSON round 2 so round 3 cannot become clean without resolving C1
    cdir = tmp_path / "src"
    cdir.mkdir()
    (cdir / "a.py").write_text("x = 1\n", encoding="utf-8")
    r1_out, r2_out, r3_out = tmp_path / "ca1", tmp_path / "ca2", tmp_path / "ca3"
    res1 = rp.run_code_audit([cdir], out_dir=r1_out, runner=_fake_peer_runner({"soundness_5": 2.0, "summary": "bug", "issues": [{"id": "C1", "severity": "critical", "summary": "leak"}]}))
    assert res1["blocking_count"] == 1 and res1["clean"] is False
    res2 = rp.run_code_audit([cdir], out_dir=r2_out, recheck_from=r1_out / "code_audit_summary.json", runner=_fake_peer_runner("not valid json"))
    assert res2["ok"] is False and res2["clean"] is False and res2["blocking_count"] >= 1 and "C1" in res2["still_open_ids"]
    res3 = rp.run_code_audit([cdir], out_dir=r3_out, recheck_from=r2_out / "code_audit_summary.json", runner=_fake_peer_runner({"soundness_5": 5.0, "summary": "all clear", "issues": []}))
    assert res3["clean"] is False and "C1" in res3["missing_prior_ids"]

    # 5. Unapproved pending_rollback & cross-SHA stale subscores cannot yield READY_TO_FREEZE
    perfect = rtl.normalize_review({"score_6": 5.0, "subscores": {"method": 5.0, "novelty": 5.0, "exposition": 5.0}, "ai_slop_risk": "low", "summary": "ok", "blockers": []}, "fair")
    perfect["ok"] = True
    t_rb = rtl.build_triage([perfect, perfect], prev_summary={"pending_rollback": "method", "active_tier": "exposition"}, cur_score=5.0, tier="all")
    assert t_rb["decision_state"] == "PENDING_HUMAN_ROLLBACK" and t_rb["recommended_gate"] != "ready_to_freeze"

    exp_only = rtl.normalize_review({"score_6": 5.0, "subscores": {"exposition": 5.0}, "ai_slop_risk": "low", "summary": "ok", "blockers": []}, "fair")
    exp_only["ok"] = True
    t_sha = rtl.build_triage(
        [exp_only],
        prev_summary={"manuscript_sha": "old_sha", "tier_scores": {"method": 5.0, "novelty": 5.0}},
        cur_score=5.0, cur_sha="new_sha", tier="exposition",
    )
    assert t_sha["decision_state"] != "READY_TO_FREEZE" and t_sha["recommended_gate"] != "ready_to_freeze"


def test_p0b_renew_identity_corrupt_release_multigpu_rollback_dynamic_ram_and_colab_isolation(tmp_path: Path, monkeypatch, capsys) -> None:
    import runpy
    lp = tmp_path / "leases.json"
    monkeypatch.setenv("RDS_COMPUTE_LEASE_FILE", str(lp))

    # 1. Cross-owner / cross-slot renew_lease_id rejected
    ra = cl.reserve_slot("local", 0, owner="ownerA", ttl_min=60, lease_path=lp)
    assert ra["ok"] is True
    lid_a = ra["lease"]["lease_id"]
    rb_bad = cl.reserve_slot("local", 1, owner="ownerB", ttl_min=60, renew_lease_id=lid_a, lease_path=lp)
    assert rb_bad["ok"] is False and any("renew_lease_id" in c for c in rb_bad["conflicts"])
    assert len(cl.load_leases(lease_path=lp)) == 1
    cl.release_slot(lid_a, lease_path=lp)

    # 2. release_slot on corrupt JSON fails closed without wiping file
    bad_lp = tmp_path / "corrupt.json"
    bad_lp.write_text("{broken json", encoding="utf-8")
    rel_bad = cl.release_slot("any", lease_path=bad_lp)
    assert rel_bad["ok"] is False and rel_bad.get("corrupt_store") is True
    assert bad_lp.read_text(encoding="utf-8") == "{broken json"

    # 3. Multi-GPU failure rolls back cleanly without re-entrant lock deadlock & leaves 0 leaked leases
    two_gpu = [{
        "name": "srv", "transport": "ssh", "reachable": True, "dedicated": True, "cpu_logical": 32, "load_1m": 0.0, "ram_avail_gb": 128.0,
        "gpus": [
            {"index": 0, "name": "A100", "free_vram_gb": 79.0, "total_vram_gb": 80.0, "used_vram_gb": 0.2, "util_pct": 0.0, "active_apps": []},
            {"index": 1, "name": "A100", "free_vram_gb": 79.0, "total_vram_gb": 80.0, "used_vram_gb": 0.2, "util_pct": 0.0, "active_apps": []},
        ],
    }]
    r_hold = cl.reserve_slot("srv", 1, owner="same_owner", ttl_min=60, lease_path=lp)
    assert r_hold["ok"] is True
    r_2g = cf.preflight_compute(gpus_needed=2, owner="same_owner", reserve=True, fleet_override=two_gpu, lease_path=lp)
    assert r_2g["ok"] is False and len(cl.load_leases(lease_path=lp)) == 1  # GPU0 was NOT leaked!
    cl.release_slot(r_hold["lease"]["lease_id"], lease_path=lp)

    # 4. Dynamic RAM accounting does NOT double-count once Job A actually consumes its 32 GB
    lp_ram = tmp_path / "ram_leases.json"
    host_t0 = [{"name": "box", "transport": "ssh", "reachable": True, "dedicated": True, "cpu_logical": 24, "load_1m": 0.0, "ram_avail_gb": 60.0, "gpus": []}]
    ra_ram = cf.preflight_compute(gpus_needed=0, min_cpu=4, min_ram_gb=32.0, owner="jobA", reserve=True, fleet_override=host_t0, lease_path=lp_ram)
    assert ra_ram["ok"] is True
    # OS live free RAM drops from 60 -> 28 GB as jobA allocates its 32 GB; jobB asking 16 GB MUST succeed!
    host_t1 = [{"name": "box", "transport": "ssh", "reachable": True, "dedicated": True, "cpu_logical": 24, "load_1m": 0.0, "ram_avail_gb": 28.0, "gpus": []}]
    rb_ram = cf.preflight_compute(gpus_needed=0, min_cpu=4, min_ram_gb=16.0, owner="jobB", reserve=True, fleet_override=host_t1, lease_path=lp_ram)
    assert rb_ram["ok"] is True
    # Now jobC asking 20 GB (remaining is 28 - 16 = 12 GB) MUST be rejected!
    rc_ram = cf.preflight_compute(gpus_needed=0, min_cpu=4, min_ram_gb=20.0, owner="jobC", reserve=True, fleet_override=host_t1, lease_path=lp_ram)
    assert rc_ram["ok"] is False

    # 5. Colab Hub: CPU-only fleet lease does NOT block LOCAL GPU; two distinct hub_dirs have isolated pool owners
    lp_ch = tmp_path / "ch_leases.json"
    monkeypatch.setenv("RDS_COMPUTE_LEASE_FILE", str(lp_ch))
    hub = runpy.run_path(str(ROOT / "extras/ops/colab_hub.py"))["main"].__globals__
    r_cpu = cl.reserve_slot("local", None, owner="cpu_only_worker", cpu_cores=4, ram_gb=8.0, host_cpu_cap=20, host_ram_cap_gb=60.0, lease_path=lp_ch)
    assert r_cpu["ok"] is True
    live_local = {"name": "RTX 5090", "gpu_util": 2.0, "mem_util": 3.0, "mem_used_mib": 1000.0, "free_mib": 31000.0, "mem_total_mib": 32607.0, "temp_c": 50.0}
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.py").write_text("print(1)\n", encoding="utf-8")
    h1, h2 = tmp_path / "hub1", tmp_path / "hub2"
    assert hub["main"](["submit", "--hub-dir", str(h1), "--repo-root", str(repo), "--script", "a.py", "--out-dir", str(tmp_path / "o1"), "--name", "j1", "--gpus", "LOCAL", "--no-smoke", "--no-dispatch", "--json"]) == 0
    id1 = json.loads(capsys.readouterr().out)["id"]
    with hub["_db"](h1) as db1, hub["_db"](h2) as db2:
        row1 = db1.execute("SELECT * FROM jobs WHERE id=?", (id1,)).fetchone()
        ok_adm, why = hub["_try_local_allocation"](db1, row1, live_local, hub_dir=h1)
        assert ok_adm is True, f"CPU-only fleet lease must not block Colab GPU: {why}"
        assert hub["_local_pool_owner"](db1, h1) != hub["_local_pool_owner"](db2, h2)


def test_p0c_pure_codex_flag_nongit_precheck_eval_identity_mixed_cycle_frontier_and_share(tmp_path: Path, monkeypatch) -> None:
    # 1. Codex pure mode adds --disable shell_tool
    c_pure = rds_profile.build_codex_exec_cmd(cwd=tmp_path, model="o3", effort="high", sandbox="read-only", out_file=tmp_path / "o.txt", backend="codex", pure_reasoning=True)
    c_norm = rds_profile.build_codex_exec_cmd(cwd=tmp_path, model="o3", effort="high", sandbox="read-only", out_file=tmp_path / "o.txt", backend="codex", pure_reasoning=False)
    assert "--disable" in c_pure and "shell_tool" in c_pure and c_pure != c_norm

    # 2. Non-git workspace-write is refused BEFORE launching worker
    nongit = tmp_path / "nongit_dir"
    nongit.mkdir()
    launched = []
    res_ng = dispatch_gpt.dispatch_worker(
        repo=nongit, task_id="ng", prompt="edit", sandbox="workspace-write", allow=["a.py"],
        runner=lambda *a, **k: launched.append(1),
    )
    assert res_ng["ok"] is False and res_ng["returncode"] == 2 and launched == []

    # 3. Eval file identity keeps in-repo & external same-name files distinct; CLI verify-run uses sealed repo_root
    repo = tmp_path / "repo_p"
    ext = tmp_path / "ext_p"
    repo.mkdir(); ext.mkdir()
    ev_in = repo / "ev.py"; ev_in.write_text("a=1\n", encoding="utf-8")
    ev_out = ext / "ev.py"; ev_out.write_text("a=2\n", encoding="utf-8")
    rdir = repo / "runs" / "r1"
    sealed = program.seal_run_spec(rdir, run_id="r1", proposition="P1", pass_line=">=1", falsify_line="<1", repo_root=repo, eval_files=[ev_in, ev_out])
    assert len(sealed["payload"]["eval_files"]) == 2
    assert program.verify_run_spec(rdir)["ok"] is True
    (rdir / "ev.py").write_text("a=1\n", encoding="utf-8")
    ev_in.unlink()
    assert program.verify_run_spec(rdir)["ok"] is False  # CLI without --root MUST still fail!

    # 4. Unified mixed parent + depends_on cycle caught; parent confirmed with open child NOT ready
    mix_p = tmp_path / "mix.json"
    mix_p.write_text(json.dumps({
        "north_star": "NS",
        "propositions": [
            {"id": "A", "status": "open"},
            {"id": "B", "parent": "A", "status": "open", "depends_on": ["C"]},
            {"id": "C", "status": "open", "depends_on": ["A"]},
        ],
    }), encoding="utf-8")
    assert program.check_program(mix_p)["ok"] is False
    open_ch = {
        "north_star": "NS",
        "propositions": [
            {"id": "A", "status": "confirmed", "evidence": ["x"]},
            {"id": "B", "parent": "A", "status": "open"},
            {"id": "C", "status": "open", "depends_on": ["A"]},
        ],
    }
    assert "C" not in program.rollup_propositions(open_ch)["ready_leaves"]

    # 5. Frontier sanitizes venue_year, new_papers_to_save.finding, and worker finding/mechanism; timeline rejects corrupt JSONL
    monkeypatch.setattr(fa, "_expand_queries", lambda *a, **k: (["q1"], ""))
    fake_fetch = lambda *a, **k: {"unseen": [{"id": "arXiv:2601.12345", "title": "Real", "date": "2026-01-01", "abstract": "real"}], "new_papers": [], "already_known": []}
    monkeypatch.setattr(rds_frontier, "check_anti_reinvention", lambda *a, **k: {"matches": []})
    fake_llm = json.dumps({
        "sota_horizon": "Real arXiv:2601.12345.",
        "field_relation": "extendable",
        "must_cite_baselines": [{"id": "arXiv:2601.12345", "venue_year": "arXiv:9999.99999", "why": "ok"}],
        "new_papers_to_save": [{"id": "arXiv:2601.12345", "finding": "Beats arXiv:9999.99999"}],
    })
    res_fa = fa.align_frontier("q", project_root=tmp_path, max_papers=5, dry_run=True, fetcher=fake_fetch, caller=lambda *a, **k: (fake_llm, ""), allow_network=False)
    assert "9999.99999" not in json.dumps(res_fa["alignment"])
    tl_bad = tmp_path / "tl.jsonl"
    tl_bad.write_text("{bad\n", encoding="utf-8")
    with pytest.raises(ValueError):
        rds_frontier.add_timeline_entry(tl_bad, summary="s", track="t")

    # 6. Share catches JSON-escaped Windows user path and scans CHANGES.md / MANIFEST.json
    sh_proj = tmp_path / "sh_p"
    sh_proj.mkdir()
    escaped_home = "C:\\U" + "sers\\alice\\secret"
    (sh_proj / "ev.json").write_text(json.dumps({"path": escaped_home}), encoding="utf-8")
    (sh_proj / "program.json").write_text(json.dumps({"program": "demo", "north_star": {"current": "NS"}, "propositions": [{"id": "P1", "status": "confirmed", "evidence": ["ev.json"]}]}), encoding="utf-8")
    with pytest.raises(ValueError, match="privacy leak"):
        share.export(sh_proj / "program.json", sh_proj, tmp_path / "sh_out", "2026-12-12", extra_files=())


def test_p0de_peer_h1_to_h7_all_round3_counterexamples(tmp_path: Path) -> None:
    db = tmp_path / "peer_r3.sqlite"
    proj_a, proj_b = tmp_path / "alpha", tmp_path / "beta"
    proj_a.mkdir(); proj_b.mkdir()

    # H7: Cross-project same thread name strictly refused (0 leakage!)
    seen_b: list[str] = []
    rc_a = rds_peer.dispatch_ask_thread(
        thread_id="shared_name", project_root=proj_a, question="SECRET_ALPHA_QUESTION", model="openai/o3-pro",
        pure_mode=True, db_path=db, runner=_fake_peer_runner({"position": "alpha ok"}),
    )
    assert rc_a == 0
    rc_b = rds_peer.dispatch_ask_thread(
        thread_id="shared_name", project_root=proj_b, question="beta question", model="openai/o3-pro",
        pure_mode=True, db_path=db, runner=_fake_peer_runner({"position": "beta"}, seen=seen_b),
    )
    assert rc_b == 1 and seen_b == []
    assert rds_peer.peer_status("shared_name", project_root=proj_b, db_path=db)["error_code"] == "PROJECT_MISMATCH"
    assert rds_peer.peer_cancel("shared_name", project_root=proj_b, db_path=db)["error_code"] == "PROJECT_MISMATCH"
    assert rds_peer.peer_close("shared_name", project_root=proj_b, db_path=db)["error_code"] == "PROJECT_MISMATCH"

    # H1: Terminal turn cannot be overwritten; duplicate sync/async handoff idempotent without KeyError
    t1 = pstore.get_turns("shared_name", db_path=db)[0]
    assert t1["state"] == "completed"
    late = pstore.commit_turn_result(
        t1["turn_id"], thread_id="shared_name", parent_revision=1, generation=1,
        ok=True, reply_text="OVERWRITTEN", db_path=db,
    )
    assert late["applied"] is False
    assert pstore.get_turns("shared_name", db_path=db)[0]["state"] == "completed"
    assert pstore.get_turns("shared_name", db_path=db)[0]["reply_text"] != "OVERWRITTEN"

    ho1 = rds_peer.peer_handoff("shared_name", target_model="anthropic/claude-opus-4", request_id="ho-dup-1", db_path=db, sync=True, runner=_fake_peer_runner({"position": "ho1"}))
    assert ho1["ok"] is True
    ho2_sync = rds_peer.peer_handoff("shared_name", target_model="anthropic/claude-opus-4", request_id="ho-dup-1", db_path=db, sync=True, runner=_fake_peer_runner({"position": "ho2"}))
    assert ho2_sync["ok"] is True and ho2_sync.get("idempotent_replay") is True
    ho2_async = rds_peer.peer_handoff("shared_name", target_model="anthropic/claude-opus-4", request_id="ho-dup-1", db_path=db, sync=False, runner=_fake_peer_runner({"position": "ho2"}))
    assert ho2_async["ok"] is True and ho2_async.get("idempotent_replay") is True

    # H2: Fabricated evidence_used=["table 999 invented"] is NEVER promoted to verified_facts; P1 270-char dedup increments stagnation
    long_cx = "X" * 270
    st = pworker.merge_structured_state({}, {"position": "P", "strongest_counterexample": long_cx, "evidence_used": ["table 999 invented"]}, artifacts=[{"name": "eq.md", "sha256": "deadbeef12345678"}])
    assert st["verified_facts"] == [] and len(st["counterexamples"]) == 1
    st2 = pworker.merge_structured_state(st, {"position": "P", "strongest_counterexample": long_cx, "evidence_used": ["eq.md"]}, artifacts=[{"name": "eq.md", "sha256": "deadbeef12345678"}])
    assert len(st2["counterexamples"]) == 1 and st2["stagnant_rounds"] == 1 and st2["verified_facts"] == ["eq.md"]

    # H3: In-place peer_reply(mode="independent") on non-independent thread refused
    ind_bad = rds_peer.peer_reply("shared_name", question="q", mode="independent", db_path=db, sync=True, runner=_fake_peer_runner({"position": "x"}))
    assert ind_bad["ok"] is False and ind_bad["error_code"] == "INDEPENDENT_REQUIRES_FORK"

    # H4: Oversized artifact #1 + critical artifact #2 triggers explicit CONTEXT_LIMIT instead of silently dropping artifact #2
    big_res = rds_peer.peer_start(
        project_root=proj_a, question="check big", model="openai/o3-pro",
        context=[{"name": "huge.txt", "text": "A" * 19000}, {"name": "critical.txt", "text": "CRITICAL_EVIDENCE"}],
        db_path=db, sync=True, runner=_fake_peer_runner({"position": "never"}),
    )
    assert big_res["ok"] is False and big_res["state"] == "context_limit"

    # H6: MCP non-dict JSON, notification without id, invalid wall_seconds with canary, backend stderr sanitization
    arr_resp = mcp.handle_jsonrpc_message([], db_path=db)
    assert arr_resp is not None and arr_resp["error"]["code"] == -32600
    assert mcp.handle_jsonrpc_message({"jsonrpc": "2.0", "method": "ping"}, db_path=db) is None
    canary = "SECRET_CANARY_XYZ"
    bad_arg = mcp.handle_jsonrpc_message(
        {"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "peer_start", "arguments": {"question": "q", "wall_seconds": f"bad_{canary}"}}},
        db_path=db,
    )
    assert bad_arg is not None and bad_arg["result"]["isError"] is True and canary not in json.dumps(bad_arg)
    fail_res = rds_peer.peer_start(
        project_root=proj_a, question="fail test", model="openai/o3-pro", db_path=db, sync=True,
        runner=_fake_peer_runner("", rc=1, stderr=f"fatal crash leaking {canary}"),
    )
    assert fail_res["ok"] is False and canary not in json.dumps(fail_res)


def test_round4_all_seven_counterexamples(tmp_path: Path, monkeypatch) -> None:
    # 1. P0-A audit conservation: missing round-2 recheck_from cannot allow round-3 clean=True
    cdir = tmp_path / "src4"
    cdir.mkdir()
    (cdir / "a.py").write_text("x = 1\n", encoding="utf-8")
    r2_miss, r3_after = tmp_path / "ca4_2", tmp_path / "ca4_3"
    res2 = rp.run_code_audit([cdir], out_dir=r2_miss, recheck_from=tmp_path / "nonexistent.json", runner=_fake_peer_runner({"soundness_5": 5.0, "issues": []}))
    assert res2["ok"] is False and res2["clean"] is False and res2["blocking_count"] >= 1 and res2.get("broken_audit_chain") is True
    res3 = rp.run_code_audit([cdir], out_dir=r3_after, recheck_from=r2_miss / "code_audit_summary.json", runner=_fake_peer_runner({"soundness_5": 5.0, "issues": []}))
    assert res3["ok"] is False and res3["clean"] is False and res3["blocking_count"] >= 1

    # 2. P0-A decimal sentence period split (`PSNR=31.0. BLEU=2.5.`) AND `vs` shared-metric preservation + protocol coverage
    r_dot = jfa.check_manifest_prose_sync(
        {"headline_numbers": [{"label": "psnr", "metric": "PSNR", "value": 2.5}]},
        "PSNR=31.0. BLEU=2.5.",
    )
    assert r_dot["ok"] is False and any("MANIFEST_METRIC_DRIFT" in e for e in r_dot["errors"])
    r_vs = jfa.check_manifest_prose_sync(
        {"headline_numbers": [{"label": "ours", "metric": "Accuracy", "value": "100.0%"}, {"label": "base", "metric": "Accuracy", "value": "5.5%"}]},
        "Lifts accuracy to 100.0% vs 5.5% baseline.",
    )
    assert r_vs["ok"] is True

    cp = tmp_path / "p_cov4"
    cp.mkdir()
    (cp / "main.tex").write_text("\\section{Results}\nM1 on D1 under P2 achieves 90.0.\n", encoding="utf-8")
    (cp / "bindings.json").write_text(json.dumps([{"method": "M1", "dataset": "D1", "metric": "Acc", "value": 90.0}]), encoding="utf-8")
    (cp / "experiment_coverage.json").write_text(json.dumps([{"run_id": "R1", "model": "M1", "dataset": "D1", "protocol": "P1", "status": "completed"}]), encoding="utf-8")
    errs_cov4, _ = mf.verify_manuscript(cp, no_sorry=True)
    assert any("UNCOVERED-COMPLETED-RUN" in e for e in errs_cov4)

    # 3. H1 idempotency: normal handoff replay preserves original source_revision; independent_fork x3 creates 1 thread
    db = tmp_path / "peer_r4.sqlite"
    pa, pb = tmp_path / "pa4", tmp_path / "pb4"
    pa.mkdir(); pb.mkdir()
    s1 = rds_peer.peer_start(
        project_root=pa, question="q", model="openai/o3-pro",
        context=[{"name": "secret_a_only.md", "text": "IDENTICAL_BLOB_CONTENT"}],
        db_path=db, sync=True, runner=_fake_peer_runner({"position": "p1"}),
    )
    assert s1["ok"] is True
    tid_a = s1["thread_id"]
    ho1 = rds_peer.peer_handoff(tid_a, target_model="anthropic/claude-opus-4", request_id="ho-r4", db_path=db, sync=True, runner=_fake_peer_runner({"position": "ho"}))
    assert ho1["ok"] is True
    orig_src_rev = ho1["handoff"]["source_revision"]
    ho2 = rds_peer.peer_handoff(tid_a, target_model="anthropic/claude-opus-4", request_id="ho-r4", db_path=db, sync=True, runner=_fake_peer_runner({"position": "ho"}))
    assert ho2["idempotent_replay"] is True and ho2["handoff"]["source_revision"] == orig_src_rev

    fk1 = rds_peer.peer_handoff(tid_a, target_model="anthropic/claude-opus-4", independent_fork=True, request_id="fk-r4", db_path=db, sync=True, runner=_fake_peer_runner({"position": "f"}))
    fk2 = rds_peer.peer_handoff(tid_a, target_model="anthropic/claude-opus-4", independent_fork=True, request_id="fk-r4", db_path=db, sync=True, runner=_fake_peer_runner({"position": "f"}))
    fk3 = rds_peer.peer_handoff(tid_a, target_model="anthropic/claude-opus-4", independent_fork=True, request_id="fk-r4", db_path=db, sync=True, runner=_fake_peer_runner({"position": "f"}))
    assert fk1["thread_id"] == fk2["thread_id"] == fk3["thread_id"] and fk2.get("idempotent_replay") is True and fk3.get("idempotent_replay") is True

    # 4. H2 grounding: 1-char attachment "a" does NOT promote "table 999 invented" or "a table 999"; 8-char fake SHA rejected
    real_sha = "abcdef1234567890abcdef1234567890abcdef1234567890abcdef1234567890"
    st_bad = pworker.merge_structured_state(
        {},
        {"position": "p", "evidence_used": ["table 999 invented", "a table 999 invented", "abcdef12deadbeef", "sha256:abcdef12"]},
        artifacts=[{"name": "a", "sha256": real_sha}],
    )
    assert st_bad["verified_facts"] == []
    st_good = pworker.merge_structured_state(
        {},
        {"position": "p", "evidence_used": ["artifact:a confirms x=1", "sha256:abcdef123456 confirms x=1"]},
        artifacts=[{"name": "a", "sha256": real_sha}],
    )
    assert len(st_good["verified_facts"]) == 2

    # 5. H3/H7 cross-project identical blob NEVER leaks Project A filename into Project B prompt; same-SHA handoff+raw preserves raw in independent_fork
    seen_b: list[str] = []
    sb = rds_peer.peer_start(
        project_root=pb, question="qb", model="openai/o3-pro",
        context=[{"name": "public_b.md", "text": "IDENTICAL_BLOB_CONTENT"}],
        db_path=db, sync=True, runner=_fake_peer_runner({"position": "pb"}, seen=seen_b),
    )
    assert sb["ok"] is True and seen_b and "secret_a_only.md" not in seen_b[0] and "public_b.md" in seen_b[0]

    shared_txt = "SAME_SHA_PAYLOAD"
    t_same = pstore.create_thread(
        project_root=pa, question="same sha test", model_requested="openai/o3-pro",
        artifacts=[{"name": "ho_first.json", "text": shared_txt, "source_kind": "handoff"}], db_path=db,
    )
    pstore.enqueue_turn(
        t_same["thread_id"], request_id="add-raw", question="add raw", purpose="challenge", mode="pure",
        model_requested="openai/o3-pro", extra_artifacts=[{"name": "raw_evidence.txt", "text": shared_txt, "source_kind": "inline"}], db_path=db,
    )
    seen_fk: list[str] = []
    fk_same = rds_peer.peer_handoff(
        t_same["thread_id"], target_model="anthropic/claude-opus-4", independent_fork=True, request_id="fk-same",
        db_path=db, sync=True, runner=_fake_peer_runner({"position": "ok"}, seen=seen_fk),
    )
    assert fk_same["ok"] is True and seen_fk and "raw_evidence.txt" in seen_fk[0] and "ho_first.json" not in seen_fk[0]

    # 6. H7 cross-project peer_status refuses BEFORE reaping other project's dead worker turn
    t_dead = pstore.create_thread(project_root=pa, question="dead pid", model_requested="openai/o3-pro", db_path=db)
    enq_d = pstore.enqueue_turn(t_dead["thread_id"], request_id="d1", question="q", purpose="challenge", mode="pure", model_requested="openai/o3-pro", db_path=db)
    pstore.bind_turn_worker_pid(enq_d["turn"]["turn_id"], 999999, db_path=db)
    monkeypatch.setattr(pstore, "_pid_alive", lambda pid: False)
    bad_st = rds_peer.peer_status(t_dead["thread_id"], project_root=pb, db_path=db)
    assert bad_st["error_code"] == "PROJECT_MISMATCH"
    assert pstore.get_turn_by_id(enq_d["turn"]["turn_id"], db_path=db)["state"] == "queued"

    # 7. H6 MCP sanitizes injected ValueError containing secret canary
    canary = "CANARY_VAL_ERR_999"
    monkeypatch.setattr(rds_peer, "peer_status", lambda *a, **k: (_ for _ in ()).throw(ValueError(f"leaked {canary}")))
    v_resp = mcp.handle_jsonrpc_message(
        {"jsonrpc": "2.0", "id": 11, "method": "tools/call", "params": {"name": "peer_status", "arguments": {"thread_id": "x"}}},
        db_path=db,
    )
    assert v_resp is not None and v_resp["result"]["isError"] is True and canary not in json.dumps(v_resp)


def test_round5_four_counterexamples(tmp_path: Path) -> None:
    # 1. P0-A: dry-run summary & empty {} cannot wipe C1 in audit chain
    cdir = tmp_path / "src5"
    cdir.mkdir()
    (cdir / "a.py").write_text("x = 1\n", encoding="utf-8")
    r1_d, r2_dry, r3_after, r3_empty = tmp_path / "r5_1", tmp_path / "r5_dry", tmp_path / "r5_3", tmp_path / "r5_empty"
    r1 = rp.run_code_audit([cdir], out_dir=r1_d, runner=_fake_peer_runner({"soundness_5": 2.0, "summary": "bug", "issues": [{"id": "C1", "severity": "critical", "summary": "leak"}]}))
    assert r1["blocking_count"] == 1
    rdry = rp.run_code_audit([cdir], out_dir=r2_dry, recheck_from=r1_d / "code_audit_summary.json", dry_run=True)
    assert rdry["dry_run"] is True and rdry["blocking_count"] == 1
    r3 = rp.run_code_audit([cdir], out_dir=r3_after, recheck_from=r2_dry / "code_audit_summary.json", runner=_fake_peer_runner({"soundness_5": 5.0, "summary": "ok", "issues": []}))
    assert r3["ok"] is False and r3["clean"] is False and r3["blocking_count"] >= 1
    empty_f = tmp_path / "empty.json"
    empty_f.write_text("{}", encoding="utf-8")
    re_emp = rp.run_code_audit([cdir], out_dir=r3_empty, recheck_from=empty_f, runner=_fake_peer_runner({"soundness_5": 5.0, "summary": "ok", "issues": []}))
    assert re_emp["ok"] is False and re_emp["clean"] is False and re_emp["blocking_count"] >= 1

    # 2. P0-A: mismatched pairs rejected (3/3) AND all valid pairs accepted (6/6); cross-sentence protocol borrow rejected
    for prose in ("PSNR=31.0 vs BLEU=2.5.", "PSNR=31.0 (BLEU=2.5).", "PSNR is 31.0 vs BLEU is 2.5."):
        rr_bad = jfa.check_manifest_prose_sync({"headline_numbers": [{"label": "p", "metric": "PSNR", "value": 2.5}]}, prose)
        assert rr_bad["ok"] is False and any("MANIFEST_METRIC_DRIFT" in e for e in rr_bad["errors"]), prose
        rr_psnr = jfa.check_manifest_prose_sync({"headline_numbers": [{"label": "p", "metric": "PSNR", "value": 31.0}]}, prose)
        assert rr_psnr["ok"] is True, f"valid PSNR=31.0 rejected on {prose}: {rr_psnr}"
        rr_bleu = jfa.check_manifest_prose_sync({"headline_numbers": [{"label": "b", "metric": "BLEU", "value": 2.5}]}, prose)
        assert rr_bleu["ok"] is True, f"valid BLEU=2.5 rejected on {prose}: {rr_bleu}"
        assert mf.check_algebraic_claims(prose, [{"method": "", "metric": "PSNR", "value": 31.0}, {"method": "", "metric": "BLEU", "value": 2.5}]) == []
        assert len(mf.check_algebraic_claims(prose, [{"method": "", "metric": "PSNR", "value": 2.5}])) == 1
    cp5 = tmp_path / "p_cov5"
    cp5.mkdir()
    (cp5 / "main.tex").write_text("\\section{Results}\nM1 on D1 under P2 achieves 90.0. M2 on D2 under P1 achieves 80.0.\n", encoding="utf-8")
    (cp5 / "bindings.json").write_text(json.dumps([{"method": "M1", "dataset": "D1", "metric": "Acc", "value": 90.0}]), encoding="utf-8")
    (cp5 / "experiment_coverage.json").write_text(json.dumps([{"run_id": "R1", "model": "M1", "dataset": "D1", "protocol": "P1", "status": "completed"}]), encoding="utf-8")
    errs5, _ = mf.verify_manuscript(cp5, no_sorry=True)
    assert any("UNCOVERED-COMPLETED-RUN" in e for e in errs5)

    # 3. H1: Cross-operation request_id reuse (handoff <-> independent_fork) strictly rejected with REQUEST_ID_CONFLICT
    db = tmp_path / "peer_r5.sqlite"
    pa = tmp_path / "pa5"
    pa.mkdir()
    s = rds_peer.peer_start(project_root=pa, question="q", model="openai/o3-pro", db_path=db, sync=True, runner=_fake_peer_runner({"position": "p"}))
    tid = s["thread_id"]
    h = rds_peer.peer_handoff(tid, target_model="anthropic/claude-opus-4", request_id="same-op-1", db_path=db, sync=True, runner=_fake_peer_runner({"position": "h"}))
    assert h["ok"] is True
    f_bad = rds_peer.peer_handoff(tid, target_model="anthropic/claude-opus-4", independent_fork=True, request_id="same-op-1", db_path=db, sync=True, runner=_fake_peer_runner({"position": "f"}))
    assert f_bad["ok"] is False and f_bad["error_code"] == "REQUEST_ID_CONFLICT"
    f_ok = rds_peer.peer_handoff(tid, target_model="anthropic/claude-opus-4", independent_fork=True, request_id="same-op-2", db_path=db, sync=True, runner=_fake_peer_runner({"position": "f"}))
    assert f_ok["ok"] is True
    h_bad = rds_peer.peer_handoff(tid, target_model="anthropic/claude-opus-4", request_id="same-op-2", db_path=db, sync=True, runner=_fake_peer_runner({"position": "h"}))
    assert h_bad["ok"] is False and h_bad["error_code"] == "REQUEST_ID_CONFLICT"

    # 4. H2: Truncation-after-validation attack (padded >260 chars with trailing `artifact:a`) strictly rejected
    padded = "table 999 invented" + (" " * 245) + "artifact:a"
    st_pad = pworker.merge_structured_state({}, {"position": "p", "evidence_used": [padded]}, artifacts=[{"name": "a", "sha256": "abcdef1234567890" * 4}])
    assert st_pad["verified_facts"] == []
