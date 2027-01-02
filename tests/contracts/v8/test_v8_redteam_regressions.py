"""Red-team negative regression tests locking all P0 findings from Phase 3 blind audit."""

from __future__ import annotations

import importlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def test_p0_1_p0_2_state_broker_and_cas_double_commit(tmp_path: Path) -> None:
    st_mod = importlib.import_module("rds.kernel.state")
    proj = tmp_path / "p_cas"
    proj.mkdir()

    base = {
        "schema": "rds.state.v1",
        "state_rev": 0,
        "updated_at": "2027-01-01T12:00:00Z",
        "mode": "research",
        "project_id": "demo",
        "domain_slug": "demo-domain",
        "active_main_track": {"track_id": "t1", "title": "Main Track", "goal_ref": "GOAL.md", "round_id": 1},
        "side_quests": [],
        "slots": {"champion": None, "baseline": None, "challengers": []},
        "anonymous_probes": [],
        "tombstones": [],
    }
    st_mod.save_state(proj, base)
    loaded0 = st_mod.load_state(proj)
    assert loaded0["state_rev"] >= 1

    # CAS double-commit with stale expected_revision=0 MUST fail
    with pytest.raises((ValueError, RuntimeError, PermissionError)):
        st_mod.save_state(proj, {**loaded0, "project_id": "hijack"}, expected_revision=0)

    # Unverified hint cannot be granted deterministic_verifier capability or bypass broker via llm_agent
    cap = st_mod.issue_capability("llm_agent", "promote_slot") if hasattr(st_mod, "issue_capability") else None
    if isinstance(cap, dict):
        assert cap.get("principal") != "deterministic_verifier"
    elif cap is not None:
        assert getattr(cap, "principal", None) != "deterministic_verifier"
    assert st_mod.authorize_mutation("llm_agent", "grant_paper_basis") is False


def test_p0_3_p0_4_zero_to_one_traversal_and_duplicate_probes() -> None:
    z2o = importlib.import_module("rds.solve.zero_to_one")

    # P0-3: path traversal into protected improver file MUST be rejected
    trav = z2o.evaluate_task_consolidation(
        modified_files=["src/../AGENTS.md"],
        probes=[{"input": f"i{i}", "cur_action": "a", "cand_action": "b"} for i in range(10)],
        s_cand=0.9,
        s_cur=0.8,
    )
    assert trav["accepted"] is False

    # P0-4: 10 duplicate probes must NOT be fabricated into 10 distinct behavioral checks
    dup_probes = [{"id": "same_probe", "input": "x", "cur_action": "a", "cand_action": "b"} for _ in range(10)]
    dup_res = z2o.evaluate_task_consolidation(
        modified_files=["src/model.py"],
        probes=dup_probes,
        s_cand=0.9,
        s_cur=0.8,
    )
    assert dup_res["accepted"] is False

    # P0-4: tiny regression (0.9999999 vs 1.0) MUST be rejected, never rounded to tie -0.0
    reg_res = z2o.evaluate_task_consolidation(
        modified_files=["src/model.py"],
        probes=[{"id": f"p{i}", "input": f"x{i}", "cur_action": "a", "cand_action": "b" if i == 0 else "a"} for i in range(10)],
        s_cand=0.9999999,
        s_cur=1.0,
    )
    assert reg_res["accepted"] is False


def test_p0_5_sim_consolidate_receipt_schema_and_protected_casing() -> None:
    sim = importlib.import_module("rds.solve.sim")
    cons = importlib.import_module("rds.memory.consolidate")

    # Exact producer -> consumer receipt parity
    assert hasattr(sim, "emit_simulation_receipt")
    sim_res = sim.run_historical_simulation()
    receipt = sim.emit_simulation_receipt(sim_res)
    dec = cons.assess_improver(
        candidate={"id": "c1", "domains": ["proj-alpha", "proj-beta"], "loc": 100, "changed_paths": ["rds/memory/ctx_sig.py"]},
        receipt=receipt,
        offspring={"v_cand": 0.9, "q_cand": 0.8, "v_cur": 0.8, "q_cur": 0.7, "loc_cur": 100},
        charter={"frozen_suite_digest": str(receipt.get("suite_digest") or "")},
    )
    assert dec["accepted"] is True, f"Valid sim.py receipt rejected by consolidate.py: {receipt} -> {dec}"

    # Protected-file path traversal / Windows lowercase MUST NOT silently accept as task-only
    for bad_path in ("agents.md", "src/../CHARTER.md"):
        dec_bad = cons.assess_improver(
            candidate={"id": "c2", "domains": ["proj-alpha", "proj-beta"], "loc": 100, "changed_paths": [bad_path]},
            receipt=receipt,
            offspring={"v_cand": 0.9, "q_cand": 0.8, "v_cur": 0.8, "q_cur": 0.7, "loc_cur": 100},
        )
        assert dec_bad.get("human_review_required") is True or dec_bad.get("accepted") is False, (bad_path, dec_bad)
        assert dec_bad.get("accepted") is False, (bad_path, dec_bad)


def test_p0_12_p0_13_promote_escape_and_gate_single_tex_file(tmp_path: Path) -> None:
    pb = importlib.import_module("rds.doc.paper_basis")
    gate = importlib.import_module("rds.doc.gate")

    proj = tmp_path / "paper_proj"
    proj.mkdir()
    outside = tmp_path / "escape.tex"
    outside.write_text("\\documentclass{article}\\begin{document}escape\\end{document}\n", encoding="utf-8")

    # P0-12: promote_candidate rejects absolute/escaping draft_id
    res_esc = pb.promote_candidate(proj, str(outside))
    assert res_esc.get("ok") is False and ("INVALID-DRAFT-ID" in res_esc.get("error", "") or "ESCAPE" in res_esc.get("error", "")), res_esc

    # P0-13: gate on a single .tex file must NOT treat the file path as a directory
    tex = proj / "main.tex"
    tex.write_text("\\documentclass{article}\\begin{document}Hello.\\end{document}\n", encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(ROOT / "scripts" / "rds_cli.py"), "gate", str(tex)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
    )
    assert "NotADirectoryError" not in (proc.stderr or "")
    assert tex.is_file()


def test_p0_14_p0_15_dispatch_error_and_agy_gemini_on_pi_blocked(tmp_path: Path, monkeypatch) -> None:
    dispatch = importlib.import_module("rds.compute.dispatch")
    harness = importlib.import_module("rds.compute.harness")
    hroute = importlib.import_module("rds.compute.harness_route")

    # P0-15: provider=agy-cli with bare gemini-* model MUST be rejected on pi
    assert hroute.is_disallowed_pi_bridge_model("gemini-test", provider="agy-cli") is True
    with pytest.raises((PermissionError, ValueError, RuntimeError)):
        harness.build_spawn_cmd("pi", prompt="hi", cwd=tmp_path, model="agy-cli/gemini-test")

    # P0-14: harness ok=False with rc=0 MUST NOT turn into dispatch ok=True
    repo = tmp_path / "d_repo"
    repo.mkdir()
    monkeypatch.setattr(harness, "spawn", lambda *a, **kw: {"ok": False, "rc": 0, "stdout": "", "stderr": "empty", "error": "EMPTY_OUTPUT"})
    if hasattr(dispatch, "dispatch_worker"):
        res = dispatch.dispatch_worker(repo=repo, task_id="t1", prompt="hi", sandbox="read-only", harness="pi", pure_reasoning=True, timeout=5)
        assert res.get("ok") is False, f"dispatch turned harness ok=False/rc=0 into ok=True: {res}"


def test_p0_16_swarm_runner_readonly_mutation_and_git_fail_closed(tmp_path: Path, monkeypatch) -> None:
    sr = importlib.import_module("rds.compute.swarm_runner")
    repo = tmp_path / "sw_repo"
    repo.mkdir()
    tracked = repo / "a.py"
    tracked.write_text("x = 1\n", encoding="utf-8")

    # Non-git directory -> post-turn guard MUST NOT silently return [] (fail closed!)
    if hasattr(sr, "check_post_turn_guards"):
        errs = sr.check_post_turn_guards(repo, write_enabled=False, baseline_sha=None)
        assert errs, "swarm_runner post-turn guard must fail closed when git baseline fails"


def test_p0_9_p0_10_p0_11_cleanroom_dispatch_and_causal_default(tmp_path: Path) -> None:
    import inspect

    cleanroom = importlib.import_module("rds.doc.cleanroom")
    rprefix = importlib.import_module("rds.doc.review_prefix")

    # P0-9: default cleanroom writer must NOT import non-existent rds.compute.exec.dispatch_worker
    cr_src = Path(cleanroom.__file__).read_text(encoding="utf-8")
    assert "exec.dispatch_worker" not in cr_src and 'import_module("rds.compute.exec")' not in cr_src or "dispatch_worker" not in cr_src.split("rds.compute.exec")[1][:120]

    # P0-10: blind Cloze prompt sanitizer must scrub secret-like tokens before sending
    if hasattr(rprefix, "build_cloze_prompt"):
        p_txt = str(rprefix.build_cloze_prompt("Secret key sk-ABCDEFGHIJKLMNOP123456"))
        assert "sk-ABCDEFGHIJKLMNOP123456" not in p_txt

    # P0-11: live causal audit helper must resolve a default dispatch runner instead of failing blindly
    assert "dispatch_fn" in inspect.signature(rprefix.run_causal_masked_audit).parameters


def test_phase4_reaudit_new_p0_1_and_p0_1_hardening(tmp_path: Path) -> None:
    st_mod = importlib.import_module("rds.kernel.state")
    proj = tmp_path / "p_rev"
    proj.mkdir()
    base = {
        "schema": "rds.state.v1",
        "state_rev": 0,
        "updated_at": "2027-01-01T12:00:00Z",
        "mode": "research",
        "project_id": "demo",
        "domain_slug": "demo-domain",
        "active_main_track": {"track_id": "t1", "title": "Main", "goal_ref": "GOAL.md", "round_id": 1},
        "side_quests": [],
        "slots": {"champion": None, "baseline": None, "challengers": []},
        "anonymous_probes": [],
        "tombstones": [],
    }
    st_mod.save_state(proj, base)
    st_mod.save_state(proj, st_mod.load_state(proj))
    st_mod.save_state(proj, st_mod.load_state(proj))
    cur = st_mod.load_state(proj)
    assert cur["state_rev"] == 3

    # NEW-P0-1: stale state_rev=0 or future 99 MUST strictly bump from locked prev (3->4->5)
    st_mod.save_state(proj, {**cur, "state_rev": 0})
    assert st_mod.load_state(proj)["state_rev"] == 4
    st_mod.save_state(proj, {**st_mod.load_state(proj), "state_rev": 99})
    assert st_mod.load_state(proj)["state_rev"] == 5

    # P0-1: forged issue_trusted rejected
    broker = st_mod.StateBroker(proj)
    with pytest.raises(PermissionError):
        broker.issue_trusted("human", broker_secret=b"forged")

    # P0-1: nested list UNVERIFIED_HINT rejected as Evidence
    vcap = broker.issue_trusted("deterministic_verifier", broker_secret=st_mod._BROKER_SECRET)
    res_hint = broker.commit_event(
        vcap,
        record_kind="Evidence",
        operation="append",
        payload={"nested": [{"kind": "UNVERIFIED_HINT", "note": "untrusted"}]},
        verifier_receipt={"ok": True, "artifact_path": str(proj / "a.txt"), "artifact_sha256": "0" * 64, "issued_by": "test"},
    )
    assert res_hint.get("ok") is False and res_hint.get("code") == "DENIED_UNVERIFIED_HINT_AS_EVIDENCE"

    # P0-1: research_controller cannot switch active_main_track without HumanIntent
    ctrl = broker.issue_trusted("research_controller", broker_secret=st_mod._BROKER_SECRET)
    with pytest.raises(PermissionError, match="TRACK_SWITCH_REQUIRES_HUMAN_INTENT"):
        st_mod.save_state(
            proj,
            {**st_mod.load_state(proj), "active_main_track": {"track_id": "t2", "title": "Hijack", "goal_ref": "GOAL.md", "round_id": 1}},
            capability=ctrl,
        )


def test_phase4_reaudit_p0_3_4_5_6_memsolve_and_p1_1(tmp_path: Path, monkeypatch) -> None:
    z2o = importlib.import_module("rds.solve.zero_to_one")
    cons = importlib.import_module("rds.memory.consolidate")
    po = importlib.import_module("rds.solve.program_ops")
    sim = importlib.import_module("rds.solve.sim")

    # P0-3: internal `..` segment rejected BEFORE normpath
    good_probes = [{"probe_id": f"p{i}", "input": f"x{i}", "cur_action": "a", "cand_action": "b"} for i in range(10)]
    r_p03 = z2o.evaluate_task_consolidation(modified_files=["src/x/../m.py"], probes=good_probes, s_cand=0.9, s_cur=0.8)
    assert r_p03["accepted"] is False
    valid_rec = sim.emit_simulation_receipt(sim.run_historical_simulation())
    c_p03 = cons.assess_improver(
        candidate={"id": "c3", "domains": ["d1", "d2"], "loc": 100, "changed_paths": ["src/x/../m.py"]},
        receipt=valid_rec,
        offspring={"v_cand": 0.9, "q_cand": 0.8, "v_cur": 0.8, "q_cur": 0.7, "loc_cur": 100},
    )
    assert c_p03["accepted"] is False

    # P0-4: 10 identical inputs with distinct probe_id values MUST be rejected
    dup_inp = [{"probe_id": f"p{i}", "input": "same_input", "cur_action": "a", "cand_action": "b"} for i in range(10)]
    r_p04 = z2o.evaluate_task_consolidation(modified_files=["src/model.py"], probes=dup_inp, s_cand=0.9, s_cur=0.8)
    assert r_p04["accepted"] is False

    # P0-5: compact assess_improver rejects 1 classic FP w/ fpr_classic=0.0, 0 classic controls, and 5/5 adversarial
    for bad_rec in (
        {**valid_rec, "classic_fp_count": 1, "fpr_classic": 0.0, "classic_fp_rate": 0.0},
        {**valid_rec, "classic_total": 0},
        {**valid_rec, "adversarial_total": 5, "adversarial_caught": 5},
    ):
        d = cons.assess_improver(
            candidate={"id": "cb", "domains": ["d1", "d2"], "loc": 100},
            receipt=bad_rec,
            offspring={"v_cand": 0.9, "q_cand": 0.8, "v_cur": 0.8, "q_cur": 0.7, "loc_cur": 100},
        )
        assert d["accepted"] is False, (bad_rec, d)

    # P0-6: `rds solve consolidate --candidate <json> --json` evaluates candidate (not generic rubric)
    cand_ok = tmp_path / "cand_ok.json"
    cand_ok.write_text(
        json.dumps({"modified_files": ["src/m.py"], "probes": good_probes, "s_cand": 0.9, "s_cur": 0.8}),
        encoding="utf-8",
    )
    proc_ok = subprocess.run(
        [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(ROOT / "scripts" / "rds_cli.py"), "solve", "consolidate", "--candidate", str(cand_ok), "--json"],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert proc_ok.returncode == 0 and json.loads(proc_ok.stdout)["accepted"] is True
    cand_bad = tmp_path / "cand_bad.json"
    cand_bad.write_text(
        json.dumps({"modified_files": ["src/x/../m.py"], "probes": good_probes, "s_cand": 0.9, "s_cur": 0.8}),
        encoding="utf-8",
    )
    proc_bad = subprocess.run(
        [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(ROOT / "scripts" / "rds_cli.py"), "solve", "consolidate", "--candidate", str(cand_bad), "--json"],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert proc_bad.returncode == 1 and json.loads(proc_bad.stdout)["accepted"] is False

    # P1-1: verify_handoff_v2(with_pr=True) emits PR_PROBE_UNAVAILABLE on gh failure even when snapshot probed=False
    hp = tmp_path / "handoff.json"
    hp.write_text(json.dumps({
        "schema": "rds.handoff.v2",
        "project_root": str(tmp_path),
        "git_head": "",
        "dirty_files": [],
        "pr_snapshot": {"probed": False, "open_prs": []},
        "pr": {"probed": False, "number": 42},
        "live_pids": [],
        "obelisk_refs": [],
    }), encoding="utf-8")
    monkeypatch.setattr(po, "_probe_remote_pr", lambda *_a, **_kw: {"probed": False, "error": "timeout"})
    vh = po.verify_handoff_v2(hp, project_root=tmp_path, with_pr=True)
    assert vh["exit_code"] == 1 and "PR_PROBE_UNAVAILABLE" in json.dumps(vh)


def test_phase4_reaudit_p0_7_new_p1_1_p1_4_p1_6_p1_9_p1_17(tmp_path: Path, monkeypatch) -> None:
    import inspect

    kcli = importlib.import_module("rds.kernel.cli")
    kstate = importlib.import_module("rds.kernel.state")
    krouter = importlib.import_module("rds.kernel.router")
    ap = importlib.import_module("rds.doc.audit_prefix")
    cr = importlib.import_module("rds.doc.cleanroom")
    cstate = importlib.import_module("extras.ops.colab.state")

    # P0-7: _default_tracekb_worker_runner passes out_path= (not out_file=)
    src_tk = inspect.getsource(kcli._default_tracekb_worker_runner)
    assert "out_path=" in src_tk and "out_file=Path(" not in src_tk

    # NEW-P1-1: composition root registers cross-layer hooks on DEFAULT_REGISTRAR
    kcli._ensure_default_hooks()
    for hk in ("call_reviewer_json", "dispatch_worker", "audit_human_document", "tracekb_worker_runner", "deliverable_gate", "issue_artifact_receipt"):
        assert kstate.DEFAULT_REGISTRAR.get_hook(hk) is not None, hk

    # P1-4: SessionStart wake followed by distinct PreInvocation prompt at unchanged state_rev emits {}
    proj = tmp_path / "p_wake"
    proj.mkdir()
    (proj / "GOAL.md").write_text("# Goal\nKeep wake dedup clean.\n", encoding="utf-8")
    (proj / "NOTEBOOK.md").write_text("# NB\nStable note.\n", encoding="utf-8")
    sid = "reaudit-p1-4-sid"
    wake = krouter.build_session_start_wake(proj, session_id=sid)
    assert wake.strip()
    pre = krouter.build_hook_output("Analyze convergence rate", cwd=proj, session_id=sid)
    assert pre == "" or pre is None, f"Duplicate wake emitted after SessionStart: {pre!r}"

    # P1-6: standalone check_prefix catches cross-sentence O(q) and undefined $x$ / $q$
    for bad_unit in ("We need $O(q)$. Next for q we choose a value.", "We use $x$ here.", "We use $q$ here."):
        cp = ap.check_prefix("Intro text.", bad_unit)
        assert cp["ok"] is False or cp.get("faults"), (bad_unit, cp)

    # P1-9: verb-less Entity Value swap and reused-value fabrication rejected; prose percentage allowed
    assert cr.verify_fact_parity("A 0.91, B 0.87", "A 0.87, B 0.91")["ok"] is False
    assert cr.verify_fact_parity("A 0.91, B 0.87", "A 0.91, B 0.87, C 0.91")["ok"] is False
    assert cr.verify_fact_parity("A 5% drop occurs under load.", "A 5% drop occurs under load.")["ok"] is True

    # P1-17: sole running leased job without watcher triggers kill_remote_pg and does NOT mark_idle
    act = cstate.decide_cancel_session_action(
        leased=True, job_was_running=True, is_local=False, alive=False,
        is_windows=False, had_watcher_or_reattach=False, other_running=False,
    )
    assert act["kill_remote_pg"] is True and act["mark_idle"] is False


def test_phase4c_redteam_closures(tmp_path: Path, monkeypatch) -> None:
    import sqlite3
    from extras.ops.colab import jobs as cjobs
    from extras.ops.colab import state as cstate

    st_mod = importlib.import_module("rds.kernel.state")
    krouter = importlib.import_module("rds.kernel.router")
    z2o = importlib.import_module("rds.solve.zero_to_one")
    cons = importlib.import_module("rds.memory.consolidate")
    sim = importlib.import_module("rds.solve.sim")

    cli_base = [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(ROOT / "scripts" / "rds_cli.py")]
    good_probes = [{"probe_id": f"p{i}", "input": f"x{i}", "cur_action": "a", "cand_action": "b"} for i in range(10)]

    # NEW-4B-P0-1: candidate JSON cannot weaken min_probes, protected_paths, or pass string "false" for budget_matched
    for idx, bad_payload in enumerate((
        {"modified_files": ["src/m.py"], "probes": good_probes[:1], "s_cand": 0.9, "s_cur": 0.8, "min_probes": 1},
        {"modified_files": ["src/m.py"], "probes": good_probes, "s_cand": 0.9, "s_cur": 0.8, "protected_paths": []},
        {"modified_files": ["src/m.py"], "probes": good_probes, "s_cand": 0.9, "s_cur": 0.8, "budget_matched": "false"},
    )):
        cf = tmp_path / f"bad_cand_{idx}.json"
        cf.write_text(json.dumps(bad_payload), encoding="utf-8")
        pr = subprocess.run([*cli_base, "solve", "consolidate", "--candidate", str(cf), "--json"], capture_output=True, text=True, encoding="utf-8", check=False)
        assert pr.returncode != 0, (bad_payload, pr.stdout, pr.stderr)
        assert json.loads(pr.stdout).get("accepted") is not True

    # P0-6: non-numeric s_cand returns structured JSON error + exit 2 (no unhandled ValueError)
    cf_nan = tmp_path / "nan_cand.json"
    cf_nan.write_text(json.dumps({"modified_files": ["src/m.py"], "probes": good_probes, "s_cand": "not-a-number", "s_cur": 0.8}), encoding="utf-8")
    pr_nan = subprocess.run([*cli_base, "solve", "consolidate", "--candidate", str(cf_nan), "--json"], capture_output=True, text=True, encoding="utf-8", check=False)
    assert pr_nan.returncode == 2 and "Traceback" not in (pr_nan.stderr or "")
    assert json.loads(pr_nan.stdout).get("ok") is False

    # P0-1: apply_intent("explicit-switch", authorized=True) without verified HumanIntent capability fails closed
    proj_sw = tmp_path / "p_sw"
    proj_sw.mkdir()
    st_mod.save_state(proj_sw, {
        "schema": "rds.state.v1", "state_rev": 0, "updated_at": "2027-01-01T12:00:00Z", "mode": "research",
        "project_id": "demo", "domain_slug": "demo-domain",
        "active_main_track": {"track_id": "t1", "title": "Original", "goal_ref": "GOAL.md", "round_id": 1},
        "side_quests": [], "slots": {"champion": None, "baseline": None, "challengers": []},
        "anonymous_probes": [], "tombstones": [],
    })
    res_sw = st_mod.apply_intent(proj_sw, action="explicit-switch", title="Hijacked", authorized=True)
    assert res_sw.get("ok") is False and res_sw.get("mutated") is False
    assert "EXPLICIT_SWITCH_REQUIRES_VERIFIED_HUMAN_INTENT" in str(res_sw.get("error") or "")
    assert st_mod.load_state(proj_sw)["active_main_track"]["track_id"] == "t1"

    # P0-4: direct replay_behavior() rejects 10 distinct probe_ids with missing input/inputs
    no_inp = [{"probe_id": f"p{i}", "cur_action": "a", "cand_action": "b"} for i in range(10)]
    bd = z2o.replay_behavior({"candidate_id": "c1"}, {"baseline_id": "b0"}, no_inp, min_probes=10)
    assert bd["ok"] is False and bd["unique_probe_count"] == 0

    # P0-5: _check_simulation_receipt / assess_improver rejects contradictory aliases & non-integral counts
    valid_rec = sim.emit_simulation_receipt(sim.run_historical_simulation())
    for bad_rec in (
        {**valid_rec, "episodes_passed": 19, "passed": 20},
        {**valid_rec, "fpr_classic": 0.5, "classic_fp_rate": 0.0},
        {**valid_rec, "classic_fp_count": 0.5},
        {**valid_rec, "adversarial_total": 10.5},
    ):
        dec = cons.assess_improver(
            candidate={"id": "c5", "domains": ["d1", "d2"], "loc": 100},
            receipt=bad_rec,
            offspring={"v_cand": 0.9, "q_cand": 0.8, "v_cur": 0.8, "q_cur": 0.7, "loc_cur": 100},
        )
        assert dec["accepted"] is False, (bad_rec, dec)
    dec_ok = cons.assess_improver(
        candidate={"id": "c5_ok", "domains": ["d1", "d2"], "loc": 100, "changed_paths": ["rds/memory/ctx_sig.py"]},
        receipt=valid_rec,
        offspring={"v_cand": 0.9, "q_cand": 0.8, "v_cur": 0.8, "q_cur": 0.7, "loc_cur": 100},
        charter={"frozen_suite_digest": str(valid_rec.get("suite_digest") or "")},
    )
    assert dec_ok["accepted"] is True

    # P1-4: same-turn invocation_num=1 after NOTEBOOK.md edit emits non-empty update; unchanged emits ""
    proj_nb = tmp_path / "p_nb"
    proj_nb.mkdir()
    (proj_nb / "GOAL.md").write_text("# Goal\nTest mid-turn notebook delta.\n", encoding="utf-8")
    (proj_nb / "NOTEBOOK.md").write_text("# NB\nInitial fact.\n", encoding="utf-8")
    sid = "p1-4-midturn-sid"
    krouter.build_session_start_wake(proj_nb, session_id=sid)
    assert krouter.build_hook_output("check status", cwd=proj_nb, session_id=sid, turn_id="t1", invocation_num=0) == ""
    assert krouter.build_hook_output("check status", cwd=proj_nb, session_id=sid, turn_id="t1", invocation_num=1) == ""
    (proj_nb / "NOTEBOOK.md").write_text("# NB\nMid-turn updated fact DELTA42.\n", encoding="utf-8")
    mid_out = krouter.build_hook_output("check status", cwd=proj_nb, session_id=sid, turn_id="t1", invocation_num=1)
    assert "DELTA42" in mid_out, f"Expected mid-turn NOTEBOOK update, got {mid_out!r}"
    assert krouter.build_hook_output("check status", cwd=proj_nb, session_id=sid, turn_id="t1", invocation_num=2) == ""

    # P1-17: two consecutive colab cancellations stay nonterminal (running, NOT cancelled) when kill/stop fail
    hub_dir = tmp_path / "chub"
    with cstate._db(hub_dir) as db:
        db.execute(
            "INSERT INTO jobs (id, name, project, repo_root, script, pack, data_files, pip_packages, script_args, "
            "out_dir, gpus, strategy, status, session, allocated_gpu, runner_pid, attempts, created_at, remote_dir, reattach_pending) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("j1", "solo", "demo", str(tmp_path), "t.py", "", "[]", "[]", "[]",
             str(tmp_path / "out"), "L4", "first", "running", "sess-1", "L4", None, 1, "2027-01-01T00:00:00Z", "", 0),
        )
        db.execute(
            "INSERT INTO leases (session, account, gpu, idle_lease_sec, created_at, idle_since, last_heartbeat, ephemeral) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            ("sess-1", "acct0", "L4", 300, "2027-01-01T00:00:00Z", None, 1000.0, 0),
        )
    monkeypatch.setattr(cjobs, "_kill_remote_job_pg", lambda *_a, **_kw: False)
    monkeypatch.setattr(cstate, "_stop_session", lambda *_a, **_kw: False)
    monkeypatch.setattr(cjobs, "_stop_session", lambda *_a, **_kw: False)

    rc1 = cjobs._cancel(hub_dir, None, "j1")
    assert rc1 != 0
    with cstate._db(hub_dir) as db:
        row1 = db.execute("SELECT status, reattach_pending FROM jobs WHERE id='j1'").fetchone()
    assert row1["status"] == "running" and int(row1["reattach_pending"]) == 1

    rc2 = cjobs._cancel(hub_dir, None, "j1")
    assert rc2 != 0
    with cstate._db(hub_dir) as db:
        row2 = db.execute("SELECT status, reattach_pending FROM jobs WHERE id='j1'").fetchone()
    assert row2["status"] == "running", f"Second cancel retry prematurely marked job {row2['status']}"


def test_phase4d_zero_to_one_strict_numeric_bool_and_llm_calls(tmp_path: Path) -> None:
    z2o = importlib.import_module("rds.solve.zero_to_one")
    cli_base = [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(ROOT / "scripts" / "rds_cli.py"), "solve", "consolidate", "--json"]
    good_probes = [{"probe_id": f"p{i}", "input": f"x{i}", "cur_action": "a", "cand_action": "b"} for i in range(10)]

    # 1. P0-6: 10**400, 1e308 - (-1e308), s_cand="abc", s_cand=True rejected cleanly (CLI exit 2, valid JSON, no Infinity)
    for idx, (sc, scu) in enumerate(((10**400, 0.8), (1e308, -1e308), ("abc", 0.8), (True, 0.8))):
        d_res = z2o.evaluate_task_consolidation(modified_files=["src/m.py"], probes=good_probes, s_cand=sc, s_cur=scu)
        assert d_res["accepted"] is False
        cf = tmp_path / f"num_bad_{idx}.json"
        cf.write_text(json.dumps({"modified_files": ["src/m.py"], "probes": good_probes, "s_cand": sc, "s_cur": scu}), encoding="utf-8")
        pr = subprocess.run([*cli_base, "--candidate", str(cf)], capture_output=True, text=True, encoding="utf-8", check=False)
        assert pr.returncode == 2 and "Infinity" not in pr.stdout and "Traceback" not in (pr.stderr or "")
        assert json.loads(pr.stdout).get("ok") is False

    # 2. NEW-4B-P0-1: direct budget_matched="false" and CLI+direct per-probe repeatable="false" rejected
    d_bm = z2o.evaluate_task_consolidation(
        modified_files=["src/m.py"], probes=good_probes, s_cand=0.9, s_cur=0.8, budget_matched="false",
    )
    assert d_bm["accepted"] is False
    rep_bad = [{**good_probes[0], "repeatable": "false"}, *good_probes[1:]]
    d_rep = z2o.evaluate_task_consolidation(modified_files=["src/m.py"], probes=rep_bad, s_cand=0.9, s_cur=0.8)
    assert d_rep["accepted"] is False
    cf_rep = tmp_path / "rep_bad.json"
    cf_rep.write_text(json.dumps({"modified_files": ["src/m.py"], "probes": rep_bad, "s_cand": 0.9, "s_cur": 0.8}), encoding="utf-8")
    pr_rep = subprocess.run([*cli_base, "--candidate", str(cf_rep)], capture_output=True, text=True, encoding="utf-8", check=False)
    assert pr_rep.returncode == 2 and json.loads(pr_rep.stdout).get("ok") is False

    # 3. NEW-4C-P1-1: per-probe llm_calls="abc" / True / -1 rejected cleanly (CLI exit 2, zero unhandled ValueError)
    for idx, bad_calls in enumerate(("abc", True, -1)):
        lc_bad = [{**good_probes[0], "llm_calls": bad_calls}, *good_probes[1:]]
        d_lc = z2o.evaluate_task_consolidation(modified_files=["src/m.py"], probes=lc_bad, s_cand=0.9, s_cur=0.8)
        assert d_lc["accepted"] is False
        cf_lc = tmp_path / f"lc_bad_{idx}.json"
        cf_lc.write_text(json.dumps({"modified_files": ["src/m.py"], "probes": lc_bad, "s_cand": 0.9, "s_cur": 0.8}), encoding="utf-8")
        pr_lc = subprocess.run([*cli_base, "--candidate", str(cf_lc)], capture_output=True, text=True, encoding="utf-8", check=False)
        assert pr_lc.returncode == 2 and "Traceback" not in (pr_lc.stderr or "")
        assert json.loads(pr_lc.stdout).get("ok") is False

    # 4. #205 NEW-4D-P0-1 / NEW-4B-P0-1: top-level llm_calls, min_probes clamp in replay_behavior, explicit null keys
    assert z2o.evaluate_task_consolidation(modified_files=["src/m.py"], probes=good_probes, s_cand=0.9, s_cur=0.8, llm_calls=1)["accepted"] is False
    cf_tl1 = tmp_path / "tl_llm_1.json"
    cf_tl1.write_text(json.dumps({"modified_files": ["src/m.py"], "probes": good_probes, "s_cand": 0.9, "s_cur": 0.8, "llm_calls": 1}), encoding="utf-8")
    pr_tl1 = subprocess.run([*cli_base, "--candidate", str(cf_tl1)], capture_output=True, text=True, encoding="utf-8", check=False)
    assert pr_tl1.returncode == 1 and json.loads(pr_tl1.stdout).get("accepted") is False

    for idx, bad_tl in enumerate(("abc", None)):
        assert z2o.evaluate_task_consolidation(modified_files=["src/m.py"], probes=good_probes, s_cand=0.9, s_cur=0.8, llm_calls=bad_tl)["accepted"] is False
        cf_tl = tmp_path / f"tl_llm_bad_{idx}.json"
        cf_tl.write_text(json.dumps({"modified_files": ["src/m.py"], "probes": good_probes, "s_cand": 0.9, "s_cur": 0.8, "llm_calls": bad_tl}), encoding="utf-8")
        pr_tl = subprocess.run([*cli_base, "--candidate", str(cf_tl)], capture_output=True, text=True, encoding="utf-8", check=False)
        assert pr_tl.returncode == 2 and json.loads(pr_tl.stdout).get("ok") is False

    assert z2o.replay_behavior({"candidate_id": "c1"}, {"baseline_id": "b0"}, good_probes[:1], min_probes=1)["ok"] is False

    for idx, key in enumerate(("repeatable", "llm_calls")):
        null_probes = [{**good_probes[0], key: None}, *good_probes[1:]]
        assert z2o.evaluate_task_consolidation(modified_files=["src/m.py"], probes=null_probes, s_cand=0.9, s_cur=0.8)["accepted"] is False
        cf_np = tmp_path / f"np_{idx}.json"
        cf_np.write_text(json.dumps({"modified_files": ["src/m.py"], "probes": null_probes, "s_cand": 0.9, "s_cur": 0.8}), encoding="utf-8")
        pr_np = subprocess.run([*cli_base, "--candidate", str(cf_np)], capture_output=True, text=True, encoding="utf-8", check=False)
        assert pr_np.returncode == 2 and json.loads(pr_np.stdout).get("ok") is False

