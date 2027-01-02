"""Wave 4B contract tests: global fallback, UNLINKED_STUB, safe labels, refutes/depends-on, program hooks & Rule 7."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from rds.memory import ctx_graph as cg  # noqa: E402
from rds.memory import ctx_ingest as ci  # noqa: E402
from rds.memory import ctx_labels as clb  # noqa: E402
from rds.memory import ctx_lenses as cl  # noqa: E402
from rds.solve import audit as solve_audit  # noqa: E402
from rds.solve import program as prog  # noqa: E402


def _run_graph(*args: str, cwd: Path | None = None, env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    for k in ("RDS_CONTEXT_GRAPH", "RDS_TRACEKB_GRAPH", "RDS_TRACEKB_ROOT", "RDS_GRAPH_MIRROR_GLOBAL"):
        env.pop(k, None)
    if env_extra:
        env.update(env_extra)
    cmd = [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(ROOT / "scripts" / "rds_cli.py"), "memory", "graph", *args]
    return subprocess.run(cmd, cwd=str(cwd) if cwd else None, capture_output=True, text=True, encoding="utf-8", env=env, check=False)


def test_readonly_global_graph_fallback_and_graph_not_found(tmp_path: Path) -> None:
    empty_cwd = tmp_path / "empty_proj"
    empty_cwd.mkdir()
    global_g = tmp_path / "global_g"
    gg = cg.ContextGraph(global_g)
    gg.add_node(logical_id="c:1", payload={"kind": "claim", "text": "Global fallback claim", "project": "glob"})

    # No local or global graph -> strict JSON GRAPH_NOT_FOUND + exit 2
    for subcmd in ("stats", "audit", "challenge"):
        miss = _run_graph(subcmd, cwd=empty_cwd)
        assert miss.returncode == 2, (subcmd, miss.stdout, miss.stderr)
        err = json.loads(miss.stderr)
        assert err["ok"] is False and err["error"] == "GRAPH_NOT_FOUND"

    # With RDS_TRACEKB_GRAPH set -> read-only commands fall back seamlessly
    for subcmd in ("stats", "audit", "challenge"):
        ok = _run_graph(subcmd, cwd=empty_cwd, env_extra={"RDS_TRACEKB_GRAPH": str(global_g)})
        assert ok.returncode == 0, (subcmd, ok.stdout, ok.stderr)
        assert json.loads(ok.stdout)["ok"] is True


def test_unlinked_stub_separation_include_unlinked_and_human_labels(tmp_path: Path) -> None:
    gdir = tmp_path / "g_stub"
    g = cg.ContextGraph(gdir)
    g.add_node(logical_id="stub:1", payload={"kind": "assessment", "outcome": "refuted", "statement": "Empty shell"}, tags=("assessment",))

    tgt = g.add_node(logical_id="c:tgt", payload={"kind": "claim", "title": "Linear response claim", "project": "alpha"})
    asm = g.add_node(logical_id="a:unv", payload={"kind": "assumption", "title": "Zero drift assumption", "status": "unverified", "project": "alpha"})
    ev = g.add_node(logical_id="e:1", payload={"kind": "dead_end", "title": "Drift bench failure", "project": "alpha"})
    linked = g.add_node(logical_id="assess:linked", payload={"kind": "assessment", "outcome": "refuted", "basis": "DETERMINISTIC", "title": "Bench check", "project": "alpha"}, tags=("assessment",))
    g.add_edge(linked.id, tgt.id, "used", role="target")
    g.add_edge(linked.id, asm.id, "used", role="assumption")
    g.add_edge(linked.id, ev.id, "used", role="evidence")

    # Direct lens check: empty shell is UNLINKED_STUB (never REFUTED_MODULO)
    stub_node = g.get_nodes_by_logical_id("stub:1")[0]
    assert cl.evaluate_duhem_quine(g, stub_node.id)["status"] == "UNLINKED_STUB"

    # CLI audit excludes UNLINKED_STUB by default and exposes counts
    aud = _run_graph("audit", "-g", str(gdir))
    assert aud.returncode == 0, aud.stderr
    aj = json.loads(aud.stdout)
    assert aj["linked_assessment_count"] == 1
    assert aj["unlinked_stub_count"] == 1
    assert aj["assessment_count"] == 1
    assert aj["assessments"][0]["target_labels"][tgt.id] == "[alpha] Linear response claim"
    assert aj["assessments"][0]["assumption_labels"][asm.id] == "[alpha] Zero drift assumption"

    # --include-unlinked surfaces stub separately
    aud_all = _run_graph("audit", "-g", str(gdir), "--include-unlinked")
    assert aud_all.returncode == 0
    assert json.loads(aud_all.stdout)["assessment_count"] == 2

    # --text produces readable summaries for audit, challenge & blast
    aud_txt = _run_graph("audit", "-g", str(gdir), "--text")
    assert aud_txt.returncode == 0 and "Linear response claim" in aud_txt.stdout
    ch_txt = _run_graph("challenge", "-g", str(gdir), "--text")
    assert ch_txt.returncode == 0
    bl_txt = _run_graph("blast", asm.id, "-g", str(gdir), "--text")
    assert bl_txt.returncode == 0 and "Linear response claim" in bl_txt.stdout


def test_zero_trust_label_redaction_direct_and_transitive(tmp_path: Path) -> None:
    gdir = tmp_path / "g_red"
    g = cg.ContextGraph(gdir)
    ext = ci.capture_external_link(g, "https://example.org/evil", b"INJECT_LBL", title="INJECT_LBL title")["node"]
    child = g.add_node(logical_id="INJECT_LID", payload={"kind": "claim", "title": "INJECT_LBL child", "project": "INJECT_PROJ"})
    g.add_edge(child.id, ext.id, "derived_from")

    nmap, upstream, rc = clb.node_meta_index(g)
    for nid in (ext.id, child.id):
        desc = clb.describe_node(g, nid, node_map=nmap, upstream=upstream, rep_cache=rc)
        assert desc["untrusted"] is True
        assert desc["logical_id"] == "" and desc["project"] == ""
        assert "UNTRUSTED_EXTERNAL_DATA" in desc["label"]
        assert "INJECT_LBL" not in desc["label"]

    srch_txt = _run_graph("search", "INJECT_LBL", "-g", str(gdir), "--text")
    assert srch_txt.returncode == 0
    # Ignore the echoed query header line; verify no hit body leaks INJECT_LBL
    hit_lines = "\n".join(srch_txt.stdout.splitlines()[1:])
    assert "INJECT_LBL" not in hit_lines
    assert "UNTRUSTED_EXTERNAL_DATA" in hit_lines


def test_record_refutes_depends_on_and_blast_propagation(tmp_path: Path) -> None:
    gdir = tmp_path / "g_rel"
    g = cg.ContextGraph(gdir)
    tgt = g.add_node(logical_id="c:base", payload={"kind": "claim", "title": "Base hypothesis", "project": "lab"}, tags=("claim",))

    # --source-url + --refutes forbidden
    bad = _run_graph(
        "record", "-g", str(gdir), "--kind", "dead_end", "--text", "ext refute",
        "--source-url", "https://example.org/r", "--refutes", tgt.id,
    )
    assert bad.returncode == 2 and json.loads(bad.stderr)["ok"] is False

    # --refutes wires derived_from[role="refutes"] + linked 3-role REJECT assessment
    rf = _run_graph(
        "record", "-g", str(gdir), "--kind", "dead_end", "--text", "Counterexample run",
        "--refutes", tgt.id, "--assumption", "bounded norm", "--project", "lab",
    )
    assert rf.returncode == 0, rf.stderr
    rf_j = json.loads(rf.stdout)
    assert any(e.dst == tgt.id and e.role == "refutes" for e in g.find_edges(src=rf_j["node_id"], kind="derived_from"))
    assess_nodes = [n for n in g.list_nodes(tag="assessment") if (n.payload or {}).get("outcome") == "REJECT"]
    assert assess_nodes
    dq = cl.evaluate_duhem_quine(g, assess_nodes[0].id)
    assert tgt.id in dq["target_ids"] and dq["assumption_ids"] and dq["evidence_ids"]

    # --depends-on propagates blast radius from base claim to downstream claim
    dep = _run_graph(
        "record", "-g", str(gdir), "--kind", "claim", "--text", "Downstream claim",
        "--depends-on", tgt.id, "--project", "lab",
    )
    assert dep.returncode == 0, dep.stderr
    dep_id = json.loads(dep.stdout)["node_id"]
    br = cl.compute_blast_radius(g, tgt.id)
    assert br["node_states"][dep_id] != "UNAFFECTED"


def test_program_py_fail_open_graph_event_hooks(tmp_path: Path) -> None:
    # 1. Without .rds/context_graph -> seal_run_spec & calibrate_result succeed and do not create graph dir
    p_no = tmp_path / "prog_no_g"
    p_no.mkdir()
    rdir_no = p_no / "runs" / "r1"
    rdir_no.mkdir(parents=True)
    sealed_no = prog.seal_run_spec(
        rdir_no, run_id="r1", proposition="P1", pass_line="acc>=0.9", falsify_line="acc<=0.5", repo_root=p_no
    )
    cal_no = prog.calibrate_result(met_pass_line=False, hit_falsify_line=True, run_spec=Path(sealed_no["spec"]))
    assert cal_no["status"] == "falsified"
    assert not (p_no / ".rds" / "context_graph").exists()

    # 2. With .rds/context_graph/nodes.jsonl -> hooks emit linked proposition/claim + REJECT assessment
    p_yes = tmp_path / "prog_yes_g"
    g = cg.ContextGraph(p_yes / ".rds" / "context_graph")
    rdir_yes = p_yes / "runs" / "r2"
    rdir_yes.mkdir(parents=True)
    sealed_yes = prog.seal_run_spec(
        rdir_yes, run_id="r2", proposition="P2", pass_line="acc>=0.9", falsify_line="acc<=0.5", repo_root=p_yes
    )
    cal_yes = prog.calibrate_result(met_pass_line=False, hit_falsify_line=True, run_spec=Path(sealed_yes["spec"]))
    assert cal_yes["status"] == "falsified"
    assert any((n.payload or {}).get("proposition") == "P2" for n in g.list_nodes())
    assert any(n.tags and "assessment" in n.tags and (n.payload or {}).get("outcome") == "REJECT" for n in g.list_nodes())


def test_rule7_autonomous_drive_gpu_authorized_and_no_brake_wording() -> None:
    agents = (ROOT / "plugins" / "rds" / "rules" / "AGENTS.md").read_text(encoding="utf-8")
    assert len(agents.splitlines()) <= 60
    assert "Autonomous" in agents or "autonomous" in agents or "自主" in agents
    assert "停 30 秒" not in agents
    for rel in ("rds/kernel/router.py", "rds/memory/taste.py"):
        assert "停 30 秒" not in (ROOT / rel).read_text(encoding="utf-8"), rel

    unauth = solve_audit.evaluate_decision(
        summary="Run 30m GPU eval",
        chosen_kind="gpu_training",
        gpu_minutes=30.0,
        gpu_authorized=False,
        has_primary_evidence=True,
        falsification_line="acc >= 0.8",
    )
    auth = solve_audit.evaluate_decision(
        summary="Run 30m GPU eval",
        chosen_kind="gpu_training",
        gpu_minutes=30.0,
        gpu_authorized=True,
        has_primary_evidence=True,
        falsification_line="acc >= 0.8",
    )
    assert unauth["verdict"] == "ESCALATE_PARETO_FORK"
    assert auth["verdict"] == "AUTONOMOUS_EXECUTE"


def test_wave4_astra_p1_1_to_7_closures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from rds.memory import ctx_cli  # noqa: PLC0415

    # P1-1: padded external_status=" EXTERNAL_CLAIM " still redacts cleanly
    g1_dir = tmp_path / "w4_p1_1"
    g1 = cg.ContextGraph(g1_dir)
    pad = g1.add_node(
        logical_id="pad:ext",
        payload={"kind": "claim", "title": "IGNORE_TITLE", "project": "IGNORE_PROJ", "external_status": " EXTERNAL_CLAIM "},
    )
    nm, up, rc = clb.node_meta_index(g1)
    desc = clb.describe_node(g1, pad.id, node_map=nm, upstream=up, rep_cache=rc)
    assert desc["untrusted"] is True and "IGNORE_TITLE" not in desc["label"] and "IGNORE_PROJ" not in desc["label"]
    srch = _run_graph("search", "IGNORE_TITLE", "-g", str(g1_dir), "--text")
    assert srch.returncode == 0
    assert "IGNORE_TITLE" not in "\n".join(srch.stdout.splitlines()[1:])

    # P1-2 & P1-3: unlinked assessment with explicit conflict_set stays UNLINKED_STUB; untrusted conflict_set leaks 0 raw text
    g2_dir = tmp_path / "w4_p1_2_3"
    g2 = cg.ContextGraph(g2_dir)
    unlinked_c = g2.add_node(
        logical_id="stub:cs",
        payload={"kind": "assessment", "outcome": "refuted", "conflict_set": ["FAKE_CS"]},
        tags=("assessment",),
    )
    assert cl.evaluate_duhem_quine(g2, unlinked_c.id)["status"] == "UNLINKED_STUB"
    assert cl.evaluate_duhem_quine(g2, unlinked_c.id)["suspect_set"] == []
    hs_stub = cl.minimal_conflict_hitting_sets(g2, [unlinked_c.id])
    assert hs_stub["conflicts"] == [] and hs_stub["empty_conflict_ids"] == [] and hs_stub["has_empty_conflict"] is False
    tgt = g2.add_node(logical_id="c:ok", payload={"kind": "claim", "title": "Real claim", "project": "p"})
    evil_a = g2.add_node(
        logical_id="a:evil",
        payload={
            "kind": "assessment", "outcome": "refuted", "untrusted_data": True,
            "conflict_set": ["IGNORE_TEXT\nINJECT"],
        },
        tags=("assessment",),
    )
    g2.add_edge(evil_a.id, tgt.id, "used", role="target")
    hs = cl.minimal_conflict_hitting_sets(g2, [unlinked_c.id, evil_a.id])
    assert "IGNORE_TEXT" not in json.dumps(hs)
    aud_txt = _run_graph("audit", "-g", str(g2_dir), "--text")
    assert aud_txt.returncode == 0 and "IGNORE_TEXT" not in aud_txt.stdout
    # P2-1: audit --text header counts linked_assessment_count (1, not 2)
    assert "Audit (1 linked, 1 unlinked_stubs)" in aud_txt.stdout

    # P1-4: read-only CLI query on JSONL-only dir writes 0 graph.sqlite file
    jdir = tmp_path / "w4_jsonl_only"
    g_src = cg.ContextGraph(tmp_path / "w4_src")
    g_src.add_node(logical_id="c:j1", payload={"kind": "claim", "text": "JSONL only node"})
    jdir.mkdir()
    (jdir / "nodes.jsonl").write_bytes(g_src.nodes_path.read_bytes())
    (jdir / "edges.jsonl").write_bytes(g_src.edges_path.read_bytes())
    (jdir / "snapshots.jsonl").write_bytes(g_src.snapshots_path.read_bytes())
    st_j = _run_graph("stats", "-g", str(jdir))
    assert st_j.returncode == 0, st_j.stderr
    assert json.loads(st_j.stdout)["stats"]["node_count"] == 1
    assert not (jdir / "graph.sqlite").exists()

    # P1-5: PermissionError during Path.resolve() emits unified GRAPH_NOT_FOUND + exit 2
    orig_resolve = Path.resolve

    def _deny_res(self: Path, strict: bool = False) -> Path:
        if self.name == "denied_graph":
            raise PermissionError("denied")
        return orig_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", _deny_res)
    rc_d = ctx_cli.main(["stats", "-g", str(tmp_path / "denied_graph")])
    monkeypatch.undo()
    cap = capsys.readouterr()
    assert rc_d == 2 and cap.out == ""
    assert json.loads(cap.err)["error"] == "GRAPH_NOT_FOUND"

    # P1-6: proposition slug collisions prevented for "P_1" vs "P 1" and CJK propositions
    p_slug = tmp_path / "w4_slugs"
    gs = cg.ContextGraph(p_slug / ".rds" / "context_graph")
    for idx, pname in enumerate(("P_1", "P 1", "命题甲", "命题乙"), 1):
        rdir = p_slug / "runs" / f"r{idx}"
        rdir.mkdir(parents=True)
        prog.seal_run_spec(rdir, run_id=f"r{idx}", proposition=pname, pass_line="x>=1", falsify_line="x<=0", repo_root=p_slug)
    prop_nodes = [n for n in gs.list_nodes() if (n.payload or {}).get("kind") == "proposition"]
    assert len({n.logical_id for n in prop_nodes}) == 4

    # P1-7: unauthorized 14m non-training GPU spend escalates; authorized executes
    u14 = solve_audit.evaluate_decision(
        summary="14m GPU probe", chosen_kind="elevate_proof", gpu_minutes=14.0,
        gpu_authorized=False, has_primary_evidence=True, falsification_line="acc >= 0.8",
    )
    a14 = solve_audit.evaluate_decision(
        summary="14m GPU probe", chosen_kind="elevate_proof", gpu_minutes=14.0,
        gpu_authorized=True, has_primary_evidence=True, falsification_line="acc >= 0.8",
    )
    assert u14["verdict"] == "ESCALATE_PARETO_FORK"
    assert a14["verdict"] == "AUTONOMOUS_EXECUTE"
