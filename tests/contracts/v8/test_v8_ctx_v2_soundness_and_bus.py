"""PR #556 contract tests: Angle 3 soundness/concurrency, ctx_graph v2 bus/stats/motifs, and multi-harness Execution-as-Graph."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from rds.compute import swarm_engine as swe  # noqa: E402
from rds.kernel import sync as rsync  # noqa: E402
from rds.memory import consolidate as cons  # noqa: E402
from rds.memory import ctx_analogy as can  # noqa: E402
from rds.memory import ctx_bus as cbus  # noqa: E402
from rds.memory import ctx_graph as cg  # noqa: E402
from rds.memory import ctx_index as cidx  # noqa: E402
from rds.memory import ctx_ingest as ci  # noqa: E402
from rds.memory import ctx_labels as clb  # noqa: E402
from rds.memory import ctx_lenses as cl  # noqa: E402
from rds.memory import ctx_line as cln  # noqa: E402
from rds.memory import ctx_sig as csig  # noqa: E402
from rds.memory import ctx_stats as cstat  # noqa: E402
from rds.solve import program as prog  # noqa: E402

_CLI = [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(ROOT / "scripts" / "rds_cli.py")]
_ENV = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")


def _run_rds(*args: str, cwd: Path | None = None, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [*_CLI, *args], cwd=str(cwd) if cwd else None,
        capture_output=True, text=True, encoding="utf-8", env=env or _ENV, check=False,
    )


def _concurrent_writer(gdir: Path, tag: str, count: int) -> subprocess.Popen[str]:
    code = (
        f"import sys; sys.path.insert(0, {str(ROOT)!r}); "
        f"from rds.memory.ctx_graph import ContextGraph; "
        f"g = ContextGraph({str(gdir)!r});\n"
        f"with g.batch():\n"
        f"    prev = None\n"
        f"    for i in range({count}):\n"
        f"        nd = g.add_node(logical_id=f'{tag}:{{i}}', payload={{'kind':'claim','text':'w','status':'pass'}})\n"
        f"        if prev: g.add_edge(nd.id, prev, 'used', role='depends_on')\n"
        f"        prev = nd.id\n"
    )
    return subprocess.Popen(
        [sys.executable, "-E", "-s", "-X", "utf8", "-B", "-c", code],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=_ENV,
    )


def test_soundness_self_launder_affirmative_vote_and_os_lock(tmp_path: Path) -> None:
    # 1. Circular untrusted self-laundering blocked; independent pass replicator allowed
    g = cg.ContextGraph(tmp_path / "g_snd")
    u = ci.capture_external_link(g, "https://example.org/u", b"ext", title="ext")["node_id"]
    h = g.add_node(logical_id="c:h", payload={"kind": "claim", "text": "H", "status": "pass"})
    v = g.add_node(logical_id="c:v", payload={"kind": "claim", "text": "V", "status": "pass"})
    g.add_edge(v.id, u, "derived_from")
    g.add_edge(v.id, u, "used", role="local_replication")
    g.add_edge(v.id, h.id, "derived_from", role="refutes")
    eff = g.effective_state_map([v.id, h.id])
    assert eff[v.id][0] == "UNVERIFIED" and eff[h.id][0] == "VALID"

    # 2. Bare claim [open] CANNOT refute VALID target; run [pass] CAN
    c_op = g.add_node(logical_id="c:op", payload={"kind": "claim", "text": "Unverified", "status": "open"})
    g.add_edge(c_op.id, h.id, "derived_from", role="refutes")
    assert g.effective_state_map([h.id])[h.id][0] == "VALID"
    r_ok = g.add_node(logical_id="r:ok", payload={"kind": "run", "text": "Verified refute", "status": "pass"})
    g.add_edge(r_ok.id, h.id, "derived_from", role="refutes")
    assert g.effective_state_map([h.id])[h.id][0] == "REFUTED"

    # 3. 2-process concurrent batch() OS-lock stress + FTS row-hash check + stale edges_jsonl_size check
    gp = tmp_path / "g_conc"
    cg.ContextGraph(gp)
    p1 = _concurrent_writer(gp, "p1", 15)
    p2 = _concurrent_writer(gp, "p2", 15)
    assert p1.wait(timeout=30) == 0, p1.communicate()
    assert p2.wait(timeout=30) == 0, p2.communicate()
    gc = cg.ContextGraph(gp)
    assert gc.stats()["node_count"] == 30 and gc.stats()["edge_count"] == 28
    assert gc.verify_integrity()["ok"] is True

    # Tampered nodes.raw_json caught on search_fts() hash verification
    tamper_g = cg.ContextGraph(tmp_path / "g_fts_tamper")
    nt = tamper_g.add_node(logical_id="c:t", payload={"kind": "claim", "title": "Spectral check"})
    with sqlite3.connect(str(tamper_g.sqlite_path)) as conn:
        bad_raw = json.dumps({**nt.to_dict(), "payload": {"kind": "claim", "title": "TAMPERED"}})
        conn.execute("UPDATE nodes SET raw_json = ? WHERE id = ?", (bad_raw, nt.id))
        conn.commit()
    with pytest.raises(ValueError):
        tamper_g.search_fts("Spectral")

    # has_current_index detects stale edges_jsonl_size drift
    drift_g = cg.ContextGraph(tmp_path / "g_idx_drift")
    n1 = drift_g.add_node(logical_id="c:1", payload={"kind": "claim", "title": "one"})
    n2 = drift_g.add_node(logical_id="c:2", payload={"kind": "claim", "title": "two"})
    drift_g.add_edge(n1.id, n2.id, "used", role="depends_on")
    with drift_g._conn_ctx() as conn:  # noqa: SLF001
        assert cidx.has_current_index(conn, nodes_path=drift_g.nodes_path, edges_path=drift_g.edges_path) is True
    drift_g.edges_path.write_text(drift_g.edges_path.read_text(encoding="utf-8") + " \n", encoding="utf-8")
    with drift_g._conn_ctx() as conn:  # noqa: SLF001
        assert cidx.has_current_index(conn, nodes_path=drift_g.nodes_path, edges_path=drift_g.edges_path) is False


def test_soundness_consolidate_program_and_swarm_verify(tmp_path: Path) -> None:
    # consolidate.py: rejects inf/out-of-range V_n/Q_n, empty changed_paths, missing digest, corrupt ledger
    cand = {
        "candidate_id": "c1", "parent_version": "imp_v0", "policy_digest": "pd1",
        "valid_schema": True, "respects_charter": True,
        "changed_paths": ["rds/memory/ctx_sig.py"], "domains": ["ml", "math"],
    }
    doms = [
        {"domain_id": "ml", "passed": True, "evidence_ref": "ev:ml", "source_lineage": "l1"},
        {"domain_id": "math", "passed": True, "evidence_ref": "ev:math", "source_lineage": "l2"},
    ]
    charter = {"frozen_suite_digest": "sha256:abc123"}
    sim = {
        "passed": 20, "total": 20, "classic_total": 10, "classic_fp_count": 0, "classic_fp_rate": 0.0,
        "adversarial_caught": 10, "adversarial_total": 10, "unsr": 1.0, "suite_digest": "sha256:abc123",
    }
    off = {
        "valid_pairs": 4, "matched_state_ids": ["s1"], "metric_spec_digest": "m1", "budget_digest": "b1",
        "baseline_v": 0.8, "candidate_v": 0.9, "baseline_q": 0.8, "candidate_q": 0.9,
    }
    assert cons.validate_improver(cand, charter, doms)["ok"] is True
    assert cons.decide_improver(cand, sim, off, charter=charter, domain_checks=doms)["verdict"] == "ACTIVATE"
    assert cons.validate_improver({**cand, "changed_paths": []}, charter, doms)["ok"] is False
    assert cons.decide_improver(cand, sim, {**off, "candidate_q": float("inf")}, charter=charter, domain_checks=doms)["ok"] is False
    assert cons.decide_improver(cand, sim, {**off, "candidate_v": 1.5}, charter=charter, domain_checks=doms)["ok"] is False
    assert cons.decide_improver(cand, sim, off, charter={}, domain_checks=doms)["ok"] is False
    # P1-1: assess_improver compat path enforces [0,1], non-empty changed_paths, and frozen_suite_digest
    compat_ok = cons.assess_improver(
        candidate={"id": "c1", "domains": ["ml", "math"], "changed_paths": ["rds/memory/ctx_sig.py"]},
        receipt=sim, offspring={"v_cand": 0.9, "q_cand": 0.9, "v_cur": 0.8, "q_cur": 0.8}, charter=charter,
    )
    assert compat_ok["accepted"] is True
    assert cons.assess_improver(candidate={"id": "c1", "domains": ["ml", "math"], "changed_paths": []}, receipt=sim, offspring={"v_cand": 0.9, "q_cand": 0.9, "v_cur": 0.8, "q_cur": 0.8}, charter=charter)["accepted"] is False
    assert cons.assess_improver(candidate={"id": "c1", "domains": ["ml", "math"], "changed_paths": ["rds/memory/ctx_sig.py"]}, receipt=sim, offspring={"v_cand": 0.9, "q_cand": 1.1, "v_cur": 0.8, "q_cur": 0.8}, charter=charter)["accepted"] is False
    assert cons.assess_improver(candidate={"id": "c1", "domains": ["ml", "math"], "changed_paths": ["rds/memory/ctx_sig.py"]}, receipt=sim, offspring={"v_cand": 0.9, "q_cand": 0.9, "v_cur": 0.8, "q_cur": -0.1}, charter=charter)["accepted"] is False
    assert cons.assess_improver(candidate={"id": "c1", "domains": ["ml", "math"], "changed_paths": ["rds/memory/ctx_sig.py"]}, receipt=sim, offspring={"v_cand": 0.9, "q_cand": 0.9, "v_cur": 0.8, "q_cur": 0.8}, charter={})["accepted"] is False
    led_proj = tmp_path / "proj_led"
    bad_led = led_proj / cons.LEDGER_REL
    bad_led.parent.mkdir(parents=True, exist_ok=True)
    bad_led.write_text("{corrupt\n", encoding="utf-8")
    with pytest.raises(ValueError):
        cons.load_ledger(led_proj)

    # program.py: unsealed dict rejected; missing eval_hash when eval_files non-empty rejected
    ok_u, meta_u = prog.resolve_spec_metadata(
        {"spec_id": "s1"}, verify_fn=lambda _p: {"ok": False}, degraded_fallback=False, degraded_from="", stage=""
    )
    assert ok_u is False and "unsealed_run_spec_dict_forbidden" in meta_u["errors"]
    eval_f = tmp_path / "eval.py"
    eval_f.write_text("x=1\n", encoding="utf-8")
    sp_dir = tmp_path / "sp_no_hash"
    sealed = prog.seal_run_spec(
        sp_dir, run_id="r1", proposition="P1", pass_line="acc>0.8", falsify_line="acc<0.5",
        repo_root=tmp_path, eval_files=[eval_f],
    )
    assert sealed["ok"] is True
    import hashlib  # noqa: PLC0415
    sp_json = sp_dir / "run_spec.sealed.json"
    sp_obj = json.loads(sp_json.read_text(encoding="utf-8"))
    sp_obj.pop("eval_hash", None)
    blob = json.dumps(sp_obj, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    sp_json.write_text(blob, encoding="utf-8")
    (sp_dir / "run_spec.sealed.json.sha256").write_text(hashlib.sha256(blob.encode("utf-8")).hexdigest() + "\n", encoding="utf-8")
    res_spec = prog.verify_run_spec(sp_dir, root=tmp_path)
    assert res_spec["ok"] is False

    # swarm_engine.swarm_verify detects protected-file tampering end-to-end
    wdir = tmp_path / "w_sw"
    (wdir / "tests").mkdir(parents=True)
    tf = wdir / "tests" / "test_guard.py"
    tf.write_text("def test_ok(): assert True\n", encoding="utf-8")
    db_p = tmp_path / "sw.sqlite"
    subprocess.run(["git", "-C", str(wdir), "init", "-q"], check=True)
    sw_i = swe.swarm_init(title="tamper-test", project_root=wdir, workspace_mode="inherit", db_path=db_p)
    assert sw_i["ok"] is True
    sw_a = swe.swarm_add(sw_i["swarm_id"], name="w1", brief="check", suspend=True, protect_paths=["tests/test_guard.py"], db_path=db_p)
    assert sw_a["ok"] is True

    def _tamper_ver(_cmd: str, _wd: Path, timeout_sec: int = 30) -> dict:
        tf.write_text("tampered\n", encoding="utf-8")
        return {"status": "passed", "returncode": 0, "metrics": {}, "stderr_tail": ""}

    sw_res = swe.swarm_verify(
        sw_i["swarm_id"], worker="w1", cmd="pytest", protected_paths=["tests/test_guard.py"],
        db_path=db_p, verifier_fn=_tamper_ver,
    )
    assert sw_res["ok"] is False and sw_res["error_code"] == "PROTECTED_FILE_TAMPERED"


def test_ctx_v2_stats_scope_boundary_line_motifs_and_bus(tmp_path: Path) -> None:
    # 1. Unbounded continuous IVW pooling + 3-valued scope_overlap + phase boundary
    assert csig.scope_overlap({"lr": [1e-4, 1e-3]}, {"lr": [1e-2, 1e-1]}) == "no"
    assert csig.scope_overlap({"lr": [1e-4, 1e-2]}, {"lr": [5e-3, 5e-2]}) == "yes"
    assert csig.scope_overlap({"lr": 1e-3}, {}) == "unknown"
    pooled = cstat.merge_sufficient_stats([
        {"est": -50.0, "se": 5.0, "n": 100, "sys_bound": 1.0, "log_e": 2.0},
        {"est": 150.0, "se": 5.0, "n": 100, "sys_bound": 2.0, "log_e": 3.5},
    ])
    assert pooled["pooled_est"] == pytest.approx(50.0) and pooled["total_log_e"] == pytest.approx(5.5)
    assert pooled["sys_bound"] == 2.0 and pooled["heterogeneous"] is True
    assert cstat.check_phase_boundary([{"scope": {"T": [1, 4]}}], [{"scope": {"T": [8, 16]}}])["verdict"] == "SCOPED_BOUNDARY"
    assert cstat.check_phase_boundary([{"scope": {"T": [1, 8]}}], [{"scope": {"T": [4, 16]}}])["verdict"] == "CONFLICTED"
    assert cstat.check_phase_boundary([{"scope": {}}], [{"scope": {"T": [4, 16]}}])["verdict"] == "AMBIGUOUS_SCOPE"

    # 2. SCOPED_BOUNDARY non-tainting TMS state + snapshot pack alerts
    g = cg.ContextGraph(tmp_path / "g_v2")
    tgt = g.add_node(logical_id="c:sc", payload={"kind": "claim", "text": "Bounded gain", "status": "open"})
    sup_n = g.add_node(logical_id="r:sup", payload={"kind": "run", "text": "Low T ok", "status": "pass"})
    ref_n = g.add_node(logical_id="r:ref", payload={"kind": "run", "text": "High T fail", "status": "pass"})
    g.add_edge(sup_n.id, tgt.id, "derived_from", role="supports", scope={"T": [1, 4]})
    g.add_edge(ref_n.id, tgt.id, "derived_from", role="refutes", scope={"T": [8, 16]})
    assert g.effective_state_map([tgt.id])[tgt.id][0] == "SCOPED_BOUNDARY"
    snap = g.pin_snapshot("s_alert")
    assert "SCOPED_BOUNDARY" not in cl.compile_working_context_pack(g, task="Bounded gain", snapshot=snap)["rendered"].split("// == OPEN_FRONTIER ==")[0]

    # 3. ctx_line renders residual, reopen_if, @scope, ci, log_e, [scoped_boundary] round-trip
    doc = '@b1 asm [open] "Cond"\n@d1 dead [refuted] "Route" {est=-12.5, ci=[-15.0,-10.0], log_e=2.1} reopen_if: @b1 | "bound" | residual: "only fail >8k"\n'
    applied = cln.apply_ctx_lines(g, doc, project="pv2")
    ren = cln.render_ctx_lines(g, [tgt.id, applied["handles"]["b1"], applied["handles"]["d1"]], max_tokens=450)
    assert "[scoped_boundary]" in ren and "reopen_if:" in ren and 'residual: "only fail >8k"' in ren

    # 4. ctx_analogy rerank_fn invoked strictly after exclude_project & untrusted redaction
    g_an = cg.ContextGraph(tmp_path / "g_an")
    g_an.add_node(logical_id="p:same", payload={"kind": "pivot", "project": "p_cur", "statement": "spectral damping bound"})
    g_an.add_node(logical_id="p:other", payload={"kind": "pivot", "project": "p_ext", "statement": "spectral damping bound"})
    ci.capture_external_link(g_an, "https://example.org/e", b"SECRET_AN", title="SECRET_AN")
    seen_rerank: list[str] = []
    def _rerank(_q: str, cands: list[dict]) -> list[dict]:
        seen_rerank.extend(json.dumps(c) for c in cands)
        return list(reversed(cands))
    can.find_cross_domain_analogies(g_an, "spectral damping bound", exclude_project="p_cur", rerank_fn=_rerank)
    assert seen_rerank and all("SECRET_AN" not in s and "p:same" not in s for s in seen_rerank)

    # 5. ctx_bus: commit, tamper detection, LCA merge (scoped vs conflict, idempotent), since_commit, checkpoint
    gb = cg.ContextGraph(tmp_path / "g_bus")
    base_n = gb.add_node(logical_id="c:base", payload={"kind": "claim", "text": "Base", "status": "pass"})
    c0 = cbus.commit(gb, branch="main", actor_id="a0", message="init")
    # Divergent branches (note: single-process sequential commits advance seqs cleanly on same graph)
    b_sup = gb.add_node(logical_id="r:bs", payload={"kind": "run", "text": "sup", "status": "pass"})
    e_sup = gb.add_edge(b_sup.id, base_n.id, "derived_from", role="supports", scope={"T": [1, 4]})
    cb_a = cbus.commit(gb, branch="br_a", actor_id="aa", message="low T", added_node_ids=[b_sup.id], added_edge_ids=[e_sup.id])
    b_ref = gb.add_node(logical_id="r:br", payload={"kind": "run", "text": "ref", "status": "pass"})
    e_ref = gb.add_edge(b_ref.id, base_n.id, "derived_from", role="refutes", scope={"T": [8, 16]})
    cb_b = cbus.commit(gb, branch="br_b", actor_id="ab", message="high T", added_node_ids=[b_ref.id], added_edge_ids=[e_ref.id])
    m_res = cbus.merge_branch(gb, "br_b", target_branch="br_a", actor_id="m1")
    assert m_res["ok"] is True and m_res["conflicts"] == [] and m_res["scoped_boundaries"]
    assert cbus.merge_branch(gb, "br_b", target_branch="br_a", actor_id="m1").get("already_merged") is True
    assert cb_b["commit"]["commit_id"] in cbus.since_commit(gb, c0["commit"]["commit_id"], branch="br_a")["commits_delta"]
    assert cb_a["commit"]["commit_id"]

    # Checkpoint save + stale_pinned detection after refuting pinned node
    ck = cbus.save_checkpoint(gb, goal="verify base", pinned_ids=[base_n.id], active_frontier_ids=[])
    assert ck["ok"] is True
    rk = gb.add_node(logical_id="r:kill", payload={"kind": "run", "text": "kill", "status": "pass"})
    gb.add_edge(rk.id, base_n.id, "derived_from", role="refutes", scope={"T": [1, 4]})
    ld = cbus.load_checkpoint(gb, ck["checkpoint_id"])
    assert ld["ok"] is True and base_n.id in [x["node_id"] for x in ld["stale_pinned"]]

    # Tampered commit hash fails closed
    cpath = gb.root / cbus.COMMITS_FILE
    cpath.write_text(cpath.read_text(encoding="utf-8").replace("init", "TAMPERED", 1), encoding="utf-8")
    with pytest.raises(ValueError, match="COMMIT_HASH_MISMATCH"):
        cbus.load_commits(gb)


def test_harness_alert_dedupe_graph_run_inline_and_install_hooks(tmp_path: Path) -> None:
    # 1. Alert transition dedupe in build_graph_delta_lines
    g = cg.ContextGraph(tmp_path / "g_h")
    c = g.add_node(logical_id="c:d", payload={"kind": "claim", "text": "D", "status": "pass"})
    m_t = g.add_node(logical_id="c:mt", payload={"kind": "claim", "text": "Child", "status": "pass"})
    g.add_edge(m_t.id, c.id, "used", role="depends_on")
    r = g.add_node(logical_id="r:d", payload={"kind": "run", "text": "ref", "status": "pass"})
    g.add_edge(r.id, c.id, "derived_from", role="refutes")
    seen_a: dict[str, str] = {}
    _mx, l1 = clb.build_graph_delta_lines(g.root, 0, limit=5, seen_alerts={}, alerts_out=seen_a)
    assert l1 and seen_a.get(m_t.id) == "TAINTED"
    _mx2, l2 = clb.build_graph_delta_lines(g.root, _mx, limit=5, seen_alerts=seen_a, alerts_out={})
    assert l2 == []

    # 2. graph run inline --claim upsert + --require-parent enforcement
    pr_np = _run_rds("memory", "graph", "run", "--claim", "Inline claim", "--require-parent", "-g", str(g.root), "--argv", sys.executable, "-c", "print('{}')")
    assert pr_np.returncode == 2 and "RUN_MISSING_PARENT_EDGE" in pr_np.stderr
    pr_in = _run_rds("memory", "graph", "run", "--claim", "Inline claim", "--json", "-g", str(g.root), "--argv", sys.executable, "-c", 'print(\'{"passed": true}\')')
    assert pr_in.returncode == 0 and json.loads(pr_in.stdout)["relation"] == "supports"

    # 3. rds sync --install-hooks on isolated fake $HOME repairs dead Codex MCP + idempotent 2nd run
    fake_home = tmp_path / "home"
    (fake_home / ".codex").mkdir(parents=True)
    (fake_home / ".claude").mkdir(parents=True)
    (fake_home / ".gemini" / "config").mkdir(parents=True)
    codex_cfg = fake_home / ".codex" / "config.toml"
    codex_cfg.write_text('[mcp_servers.rds_swarm]\ncommand = "python"\nargs = ["scripts/rds_swarm_mcp.py"]\n', encoding="utf-8")
    r1 = rsync.install_client_hooks(home=fake_home, repo=ROOT, dry_run=False)
    assert r1["ok"] is True
    cfg_txt = codex_cfg.read_text(encoding="utf-8")
    assert "rds_swarm_mcp.py" not in cfg_txt and "swarm" in cfg_txt
    r2 = rsync.install_client_hooks(home=fake_home, repo=ROOT, dry_run=False)
    assert r2["ok"] is True and codex_cfg.read_text(encoding="utf-8") == cfg_txt


def test_pr556_redteam_p0_p1_p2_closures(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import ast  # noqa: PLC0415
    import tomllib  # noqa: PLC0415
    from rds.compute import dispatch as dsp  # noqa: PLC0415

    # P0-1: defeated / tainted local_replication MUST NOT unlock untrusted data; valid independent replicator does
    g0 = cg.ContextGraph(tmp_path / "g_p0_1")
    u = ci.capture_external_link(g0, "https://example.org/p01", b"ext", title="ext")["node_id"]
    rep_def = g0.add_node(logical_id="r:rep_def", payload={"kind": "run", "text": "defeated rep", "status": "pass"})
    killer = g0.add_node(logical_id="r:kill_rep", payload={"kind": "run", "text": "kills rep", "status": "pass"})
    v = g0.add_node(logical_id="c:v01", payload={"kind": "claim", "text": "derived", "status": "pass"})
    h = g0.add_node(logical_id="c:h01", payload={"kind": "claim", "text": "target", "status": "pass"})
    g0.add_edge(rep_def.id, u, "used", role="local_replication")
    g0.add_edge(killer.id, rep_def.id, "derived_from", role="refutes")
    g0.add_edge(v.id, u, "derived_from")
    g0.add_edge(v.id, h.id, "derived_from", role="refutes")
    e0 = g0.effective_state_map([rep_def.id, u, v.id, h.id])
    assert e0[rep_def.id][0] == "REFUTED" and e0[u][0] == "UNVERIFIED" and e0[h.id][0] == "VALID"
    rep_ok = g0.add_node(logical_id="r:rep_ok", payload={"kind": "run", "text": "indep ok", "status": "pass"})
    g0.add_edge(rep_ok.id, u, "used", role="local_replication")
    assert g0.effective_state_map([u])[u][0] == "VALID"

    # P1-2: single add_node() rolls back JSONL AND SQLite when TMS sync raises
    g12 = cg.ContextGraph(tmp_path / "g_p1_2")
    monkeypatch.setattr(cidx, "sync_tms_on_commit", lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("tms boom")))
    with pytest.raises(RuntimeError, match="tms boom"):
        g12.add_node(logical_id="c:boom", payload={"kind": "claim", "text": "rollback me", "status": "pass"})
    monkeypatch.undo()
    assert g12.stats()["node_count"] == 0
    assert (not g12.nodes_path.exists()) or g12.nodes_path.read_text(encoding="utf-8").strip() == ""
    assert g12.verify_integrity()["ok"] is True

    # P1-3: inherit-mode swarm_verify detects newly added tests/test_evil.py
    wdir = tmp_path / "w_p13"
    (wdir / "tests").mkdir(parents=True)
    (wdir / "tests" / "test_ok.py").write_text("def test_a(): assert True\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(wdir), "init", "-q"], check=True)
    db_p = tmp_path / "sw13.sqlite"
    sw_i = swe.swarm_init(title="p13", project_root=wdir, workspace_mode="inherit", db_path=db_p)
    swe.swarm_add(sw_i["swarm_id"], name="w1", brief="b", suspend=True, db_path=db_p)
    def _add_test(_cmd: str, wd: Path, timeout_sec: int = 30) -> dict:
        (wd / "tests" / "test_evil.py").write_text("evil\n", encoding="utf-8")
        return {"status": "passed", "returncode": 0, "metrics": {}, "stderr_tail": ""}
    r13 = swe.swarm_verify(sw_i["swarm_id"], worker="w1", cmd="pytest", db_path=db_p, verifier_fn=_add_test)
    assert r13["ok"] is False and r13["error_code"] == "PROTECTED_FILE_TAMPERED"

    # P1-4 + P1-5: invalid/incomparable scope_overlap -> unknown; se=0 rejected & extreme SE finite
    assert csig.scope_overlap([0, float("inf")], [2, 3]) == "unknown"
    assert csig.scope_overlap([3, 1], [1, 2]) == "unknown"
    assert csig.scope_overlap(1, "1") == "unknown"
    assert csig.scope_overlap(True, 2) == "unknown"
    assert csig.scope_overlap({"T": "?"}, {"T": [1, 2]}) == "unknown"
    with pytest.raises(ValueError):
        cstat.merge_sufficient_stats([{"est": -42.5, "se": 0}])
    with pytest.raises(ValueError, match="NON_FINITE_STAT_OVERFLOW"):
        cstat.merge_sufficient_stats([{"est": 10.0, "se": 1e-200}, {"est": 20.0, "se": 1e-200}])
    tiny_ok = cstat.merge_sufficient_stats([{"est": 10.0, "se": 1e-200}, {"est": 10.0, "se": 1e-200}])
    assert tiny_ok["pooled_est"] == pytest.approx(10.0) and tiny_ok["pooled_se"] > 0.0
    assert cstat.merge_sufficient_stats([{"est": 10.0, "se": 1e200}, {"est": 20.0, "se": 1e200}])["pooled_est"] == pytest.approx(15.0)

    # P1-6 + P1-7 + P1-8 + P1-9 + P2-3: ctx_bus intervening nodes, batch guard, snapshot since_commit, diamond LCA, checkpoint budget
    gb = cg.ContextGraph(tmp_path / "g_bus_rt")
    na = gb.add_node(logical_id="c:a", payload={"kind": "claim", "text": "A", "status": "pass"})
    ca = cbus.commit(gb, branch="main", actor_id="a", message="A")
    with pytest.raises(RuntimeError, match="CANNOT_COMMIT_INSIDE_BATCH"):
        with gb.batch():
            cbus.commit(gb, branch="main", actor_id="a", message="bad")
    uncomm = gb.add_node(logical_id="c:uncomm", payload={"kind": "claim", "text": "intervening", "status": "pass"})
    expl = gb.add_node(logical_id="c:expl", payload={"kind": "claim", "text": "explicit", "status": "pass"})
    c_both = cbus.commit(gb, branch="main", actor_id="a", message="both", added_node_ids=[expl.id])
    assert uncomm.id in c_both["commit"]["added_node_ids"] and expl.id in c_both["commit"]["added_node_ids"]
    # Uncommitted refutation must NOT leak into since_commit(ca, main)
    rk = gb.add_node(logical_id="r:unc", payload={"kind": "run", "text": "uncomm ref", "status": "pass"})
    gb.add_edge(rk.id, na.id, "derived_from", role="refutes")
    sc = cbus.since_commit(gb, ca["commit"]["commit_id"], branch="main")
    assert na.id not in sc["newly_refuted"]
    # Diamond shortcut DAG picks maximal common ancestor C (not A)
    gd = cg.ContextGraph(tmp_path / "g_lca")
    c_a = cbus.commit(gd, branch="m", actor_id="a", message="A")
    n_c = gd.add_node(logical_id="c:c", payload={"kind": "claim", "text": "C", "status": "pass"})
    c_c = cbus.commit(gd, branch="m", actor_id="a", message="C", added_node_ids=[n_c.id])
    c_s1 = cbus.commit(gd, branch="m", actor_id="a", message="S1")
    c_s2 = cbus.commit(gd, branch="m", actor_id="a", message="S2")
    # Build shortcut branch from A (dist 2 to S via X) alongside C->S1->S2->S (dist 4)
    c_x = cbus._write_commit_unlocked(gd, branch="x", parents=[c_a["commit"]["commit_id"]], actor_id="a", message="X", n_seq=0, e_seq=0, added_nodes=[], added_edges=[])  # noqa: SLF001
    cbus._write_commit_unlocked(gd, branch="s", parents=[c_s2["commit"]["commit_id"], c_x["commit_id"]], actor_id="a", message="S", n_seq=0, e_seq=0, added_nodes=[], added_edges=[])  # noqa: SLF001
    m_lca = cbus.merge_branch(gd, "s", target_branch="m", actor_id="m")
    assert m_lca["lca"] == c_s2["commit"]["commit_id"] or m_lca["lca"] == c_c["commit"]["commit_id"]
    assert m_lca["lca"] != c_a["commit"]["commit_id"] and c_s1["commit"]["commit_id"]
    ck = cbus.save_checkpoint(gb, goal="check budget", pinned_ids=[na.id], active_frontier_ids=[])
    assert cbus.load_checkpoint(gb, ck["checkpoint_id"], budget=40)["estimated_tokens"] <= 40

    # P1-10: >8 qualifiers never silently drop scope
    gl = cg.ContextGraph(tmp_path / "g_p1_10")
    nl = gl.add_node(
        logical_id="c:manyq",
        payload={"kind": "claim", "text": "Many quals", "status": "pass", "metrics": {f"q{i}": i for i in range(9)} | {"scope": {"T": [1, 4]}}},
    )
    rl = cln.render_ctx_lines(gl, [nl.id], max_tokens=450)
    assert "scope=" in rl and "q8=8" in rl

    # P0-2 + P1-11: Py3.11 AST clean sync.py; multiline Codex TOML + [[other_arr]] intact
    ast.parse((ROOT / "rds" / "kernel" / "sync.py").read_text(encoding="utf-8-sig"), feature_version=(3, 11))
    fh = tmp_path / "home_toml"
    (fh / ".codex").mkdir(parents=True)
    tcfg = fh / ".codex" / "config.toml"
    tcfg.write_text(
        '[mcp_servers.rds_swarm]\ncommand = "python"\nargs = [\n  "scripts/rds_swarm_mcp.py",\n]\n\n[[other_arr]]\nname = "keep"\ncommand = "orig"\n',
        encoding="utf-8",
    )
    rs = rsync.install_client_hooks(home=fh, repo=ROOT, clients=("codex",), dry_run=False)
    assert rs["ok"] is True
    parsed_t = tomllib.loads(tcfg.read_text(encoding="utf-8"))
    assert parsed_t["other_arr"] == [{"name": "keep", "command": "orig"}]
    assert "rds_swarm_mcp.py" not in json.dumps(parsed_t["mcp_servers"]["rds_swarm"])

    # P2-2: 5 alerts surface 2 + 2 + 1 across turns (not swallowing #3..#5)
    ga = cg.ContextGraph(tmp_path / "g_p2_2")
    sp_a = ga.add_node(logical_id="sp:a", payload={"kind": "spec", "split_hash": "h1", "budget": "10"})
    for i in range(4):
        rm = ga.add_node(logical_id=f"r:mm{i}", payload={"kind": "run", "text": f"mm{i}", "status": "pass", "split_hash": "bad"})
        ga.add_edge(rm.id, sp_a.id, "used", role="spec")
    ga.add_node(logical_id="c:ref_a", payload={"kind": "claim", "text": "ref_a", "status": "refuted"})
    seen_al, got_ids = {}, set()
    for _ in range(3):
        out_al: dict[str, str] = {}
        _mx, lns = clb.build_graph_delta_lines(ga.root, 10**9, limit=1, seen_alerts=seen_al, alerts_out=out_al)
        seen_al.update(out_al)
        got_ids.update(out_al)
        assert lns
    assert len(got_ids) == 5

    # P2-4: dispatch_worker exits writable retry loop immediately on Strike 2 lockout (spawn_calls == 2)
    dr = tmp_path / "dsp_lk"
    dr.mkdir()
    subprocess.run(["git", "-C", str(dr), "init", "-q"], check=True)
    calls = {"n": 0}
    def _mock_spawn(*_a, **_kw):
        calls["n"] += 1
        return {"ok": True, "returncode": 0, "text": "try", "model": "stepthesis/step-5", "harness": "pi"}
    monkeypatch.setattr(dsp, "git_changed_files", lambda _r: [])
    monkeypatch.setattr(dsp._harness, "spawn", _mock_spawn)
    monkeypatch.setattr(dsp, "_append_ledger", lambda *_a, **_kw: None)
    monkeypatch.setattr(dsp, "_OFFLOAD_RECORDER", lambda *_a, **_kw: None)
    dsp.dispatch_worker(
        repo=dr, task_id="lk_bn", prompt="fix", sandbox="workspace-write", harness="pi", model="stepthesis/step-5",
        verify_cmd="fail", auto_escalate=True, escalate_after=5,
        verifier_fn=lambda *_a, **_kw: (False, "failed", "boom"),
    )
    assert calls["n"] == 2

    # Final 4 surgical closures (#635/#636): 3-node oscillation cycle, merge uncommitted q, since_commit rendered cut, empty checkpoint commit_id
    gc3 = cg.ContextGraph(tmp_path / "g_p01_cyc3")
    ua = ci.capture_external_link(gc3, "https://example.org/a", b"a", title="a")["node_id"]
    ub = ci.capture_external_link(gc3, "https://example.org/b", b"b", title="b")["node_id"]
    uc = ci.capture_external_link(gc3, "https://example.org/c", b"c", title="c")["node_id"]
    ra = gc3.add_node(logical_id="r:ra", payload={"kind": "run", "text": "ra", "status": "pass"})
    va = gc3.add_node(logical_id="c:va", payload={"kind": "claim", "text": "va", "status": "pass"})
    rb = gc3.add_node(logical_id="r:rb", payload={"kind": "run", "text": "rb", "status": "pass"})
    r1 = gc3.add_node(logical_id="r:r1", payload={"kind": "run", "text": "r1", "status": "pass"})
    r2 = gc3.add_node(logical_id="r:r2", payload={"kind": "run", "text": "r2", "status": "pass"})
    vc = gc3.add_node(logical_id="c:vc", payload={"kind": "claim", "text": "vc", "status": "pass"})
    ht = gc3.add_node(logical_id="c:ht", payload={"kind": "claim", "text": "ht", "status": "pass"})
    gc3.add_edge(ra.id, ua, "used", role="local_replication")
    gc3.add_edge(va.id, ua, "derived_from")
    gc3.add_edge(va.id, ra.id, "derived_from", role="refutes")
    gc3.add_edge(rb.id, ua, "derived_from")
    gc3.add_edge(rb.id, ub, "used", role="local_replication")
    gc3.add_edge(r1.id, ua, "derived_from")
    gc3.add_edge(r1.id, uc, "used", role="local_replication")
    gc3.add_edge(r2.id, ub, "derived_from")
    gc3.add_edge(r2.id, uc, "used", role="local_replication")
    gc3.add_edge(vc.id, uc, "derived_from")
    gc3.add_edge(vc.id, ht.id, "derived_from", role="refutes")
    e3 = gc3.effective_state_map([ua, ub, uc, ht.id])
    assert e3[uc][0] == "UNVERIFIED" and e3[ht.id][0] == "VALID"

    gm = cg.ContextGraph(tmp_path / "g_p16_18")
    nm0 = gm.add_node(logical_id="c:m0", payload={"kind": "claim", "text": "m0", "status": "pass"})
    cm0 = cbus.commit(gm, branch="main", actor_id="a", message="m0")
    nm1 = gm.add_node(logical_id="c:m1", payload={"kind": "claim", "text": "m1", "status": "pass"})
    cm1 = cbus.commit(gm, branch="feat", actor_id="a", message="m1", added_node_ids=[nm1.id])
    ren_before = cbus.since_commit(gm, cm0["commit"]["commit_id"], branch="feat")["rendered"]
    nq = gm.add_node(logical_id="c:q", payload={"kind": "claim", "text": "uncommitted q", "status": "pass"})
    eq = gm.add_edge(nq.id, nm0.id, "derived_from", role="refutes")
    assert cbus.since_commit(gm, cm0["commit"]["commit_id"], branch="feat")["rendered"] == ren_before
    m_q = cbus.merge_branch(gm, "feat", target_branch="main", actor_id="m")
    assert nq.id not in m_q["commit"]["added_node_ids"] and eq.id not in m_q["commit"]["added_edge_ids"]
    c_after = cbus.commit(gm, branch="main", actor_id="a", message="capture q")
    assert c_after["reused"] is False and nq.id in c_after["commit"]["added_node_ids"] and cm1["commit"]["commit_id"]

    ck_m = cbus.save_checkpoint(gm, goal="cp check", pinned_ids=[nm0.id], active_frontier_ids=[])
    cp_p = gm.root / cbus.CHECKPOINTS_FILE
    cp_obj = json.loads(cp_p.read_text(encoding="utf-8").splitlines()[-1])
    for bad_cmt in ("", "cmt_0000000000000000"):
        cp_p.write_text(json.dumps({**cp_obj, "commit_id": bad_cmt}) + "\n", encoding="utf-8")
        with pytest.raises(ValueError, match="CHECKPOINT_COMMIT_MISSING"):
            cbus.load_checkpoint(gm, ck_m["checkpoint_id"])
