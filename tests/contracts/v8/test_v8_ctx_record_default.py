"""Contract tests for `rds memory graph record` and Graph-Default Storage rules."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from rds.kernel import router as rt  # noqa: E402
from rds.memory import ctx_cli  # noqa: E402
from rds.memory import ctx_graph as cg  # noqa: E402
from rds.memory import ctx_lenses as cl  # noqa: E402


def _run_graph(*args: str, env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.pop("RDS_TRACEKB_GRAPH", None)
    env.pop("RDS_TRACEKB_ROOT", None)
    env.pop("RDS_GRAPH_MIRROR_GLOBAL", None)
    if env_extra:
        env.update(env_extra)
    cmd = [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(ROOT / "scripts" / "rds_cli.py"), "memory", "graph", *args]
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", env=env, check=False)


def test_record_validation_and_zero_trust_source_url(tmp_path: Path) -> None:
    gdir = tmp_path / "g_val"
    assert _run_graph("init", "-g", str(gdir)).returncode == 0
    note = _run_graph("add-node", "-g", str(gdir), "--logical-id", "plain_note", "--payload", '{"kind":"note","text":"hi"}')
    assert note.returncode == 0

    for bad_args in (
        ("record", "-g", str(gdir), "--kind", "bogus", "--text", "x"),
        ("record", "-g", str(gdir), "--kind", "claim", "--status", "bogus", "--text", "x"),
        ("record", "-g", str(gdir), "--kind", "claim", "--text", "   "),
        ("record", "-g", str(gdir), "--kind", "claim", "--text", "ok", "--assumption", "  "),
        ("record", "-g", str(gdir), "--kind", "claim", "--text", "ok", "--evidence", str(tmp_path / "missing.txt")),
        ("record", "-g", str(gdir), "--kind", "claim", "--text", "ok", "--programme", "missing_prog"),
        ("record", "-g", str(gdir), "--kind", "claim", "--text", "ok", "--programme", "plain_note"),
        ("record", "-g", str(gdir), "--kind", "claim", "--text", "ext", "--source-url", "https://example.org/p", "--status", "verified"),
        ("record", "-g", str(gdir), "--kind", "hard_core", "--text", "ext", "--source-url", "https://example.org/p"),
    ):
        proc = _run_graph(*bad_args)
        assert proc.returncode == 2, (bad_args, proc.stdout, proc.stderr)
        assert json.loads(proc.stderr)["ok"] is False

    ext = _run_graph(
        "record", "-g", str(gdir), "--kind", "claim", "--text", "External benchmark result",
        "--source-url", "https://example.org/paper", "--project", "demo",
    )
    assert ext.returncode == 0, ext.stderr
    ext_out = json.loads(ext.stdout)
    assert ext_out["ok"] is True
    nd = ext_out["node"]
    assert nd["payload"]["status"] == "unverified"
    assert nd["payload"]["untrusted_data"] is True
    assert nd["payload"]["external_status"] == "EXTERNAL_CLAIM"
    assert "external_link" in nd["tags"]


def test_record_edges_assumptions_evidence_programme_idempotency_and_same_ms_bump(tmp_path: Path) -> None:
    gdir = tmp_path / "g_edges"
    g = cg.ContextGraph(gdir)
    prog = g.add_node(logical_id="prog:demo", payload={"kind": "programme", "name": "DemoProg"})
    ev_file = tmp_path / "ev.txt"
    ev_bytes = b"metric=0.91 seed=0\n"
    ev_file.write_bytes(ev_bytes)

    args = (
        "record", "-g", str(gdir), "--kind", "hard_core", "--text", "Zero residual fixed point holds",
        "--status", "unverified", "--project", "demo",
        "--assumption", "no_data_leakage", "--assumption", "constant batch norm stats",
        "--evidence", str(ev_file), "--programme", prog.logical_id,
    )
    p1 = _run_graph(*args)
    assert p1.returncode == 0, p1.stderr
    r1 = json.loads(p1.stdout)
    assert r1["reused"] is False and r1["version"] == 1
    assert r1["programme_edge"].endswith(":hard_core")
    assert len(r1["assumption_ids"]) == 2
    assert len(r1["evidence_ids"]) == 1

    # Verify canonical shared assumption node + lossless evidence blob + programme health transition
    assert len(g.get_nodes_by_logical_id("asm_shared:no_data_leakage")) == 1
    ev_node = g.get_node(r1["evidence_ids"][0])
    assert ev_node is not None and g.restore_blob(ev_node.blob_ref) == ev_bytes
    assert ev_node.blob_ref == f"sha256:{hashlib.sha256(ev_bytes).hexdigest()}"
    assert cl.evaluate_programme_health(g, prog.id)["verdict"] == "EMERGENT"

    # Idempotent repeat reuses latest node
    p2 = _run_graph(*args)
    assert p2.returncode == 0
    r2 = json.loads(p2.stdout)
    assert r2["reused"] is True and r2["node_id"] == r1["node_id"] and r2["version"] == 1

    # Same-millisecond status update bumps version and emits revision edge without node.id collision
    orig_now = cg._utc_now
    cg._utc_now = lambda: "2027-01-02T00:00:00.000Z"  # type: ignore[assignment]
    try:
        rc1 = ctx_cli.main([
            "record", "-g", str(gdir), "--kind", "claim", "--text", "Same-ms claim",
            "--status", "unverified", "--project", "demo",
        ])
        rc2 = ctx_cli.main([
            "record", "-g", str(gdir), "--kind", "claim", "--text", "Same-ms claim",
            "--status", "verified", "--project", "demo",
        ])
        assert rc1 == 0 and rc2 == 0
    finally:
        cg._utc_now = orig_now
    revs = [n for n in g.list_nodes() if (n.payload or {}).get("text") == "Same-ms claim"]
    assert len(revs) == 2
    assert revs[-1].id != revs[0].id
    assert revs[-1].attrs["record_version"] == 2
    assert revs[-1].attrs["previous_node_id"] == revs[0].id
    assert any(e.dst == revs[0].id and e.role == "revision" for e in g.find_edges(src=revs[-1].id, kind="derived_from"))


def test_record_mirror_global_and_fail_open(tmp_path: Path) -> None:
    local_g = tmp_path / "local_g"
    global_g = tmp_path / "global_g"
    cg.ContextGraph(local_g)
    cg.ContextGraph(global_g)

    ok = _run_graph(
        "record", "-g", str(local_g), "--kind", "pivot", "--text", "Mirror me across projects",
        "--project", "proj_a", "--mirror-global",
        env_extra={"RDS_TRACEKB_GRAPH": str(global_g)},
    )
    assert ok.returncode == 0, ok.stderr
    ok_j = json.loads(ok.stdout)
    assert ok_j["mirror"]["ok"] is True
    assert len(cg.ContextGraph(global_g).list_nodes(tag="pivot")) == 1

    # Fail-open warning when global graph is not configured
    fo = _run_graph(
        "record", "-g", str(local_g), "--kind", "open_gap", "--text", "Local only gap",
        "--project", "proj_a", "--mirror-global",
    )
    assert fo.returncode == 0, fo.stderr
    fo_j = json.loads(fo.stdout)
    assert fo_j["ok"] is True and fo_j["mirror"]["ok"] is False
    assert fo_j["mirror"]["warning"] == "GLOBAL_GRAPH_NOT_CONFIGURED"
    assert len(cg.ContextGraph(local_g).list_nodes(tag="open_gap")) == 1


def test_record_immediate_graph_first_session_start_wake(tmp_path: Path) -> None:
    proj = tmp_path / "proj_wake"
    gdir = proj / ".rds" / "context_graph"
    cg.ContextGraph(gdir)
    rec = _run_graph(
        "record", "-g", str(gdir), "--kind", "claim", "--text", "Boundary holds at L=32",
        "--status", "unverified", "--assumption", "Check boundary stability at L=32", "--project", "proj_wake",
    )
    assert rec.returncode == 0, rec.stderr
    wake = rt.build_session_start_wake(proj)
    assert "rds memory graph" in wake
    assert "nodes=2 edges=1" in wake
    assert "Check boundary stability" in wake


def test_graph_default_storage_rules_and_skill_caps() -> None:
    skill = ROOT / "skills" / "research-gate" / "SKILL.md"
    skill_bytes = skill.read_bytes()
    assert len(skill_bytes) <= 3584
    assert "rds memory graph record" in skill_bytes.decode("utf-8")

    agents = ROOT / "plugins" / "rds" / "rules" / "AGENTS.md"
    agents_txt = agents.read_text(encoding="utf-8")
    assert len(agents_txt.splitlines()) <= 60
    assert "rds memory graph record" in agents_txt


def test_record_redteam_p0_1_and_p1_1_to_4(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from rds.memory import ctx_analogy as can  # noqa: PLC0415

    # P0-1: --source-url keeps --assumption inside untrusted payload (0 plain asm:* / asm_shared:* nodes, 0 leaks)
    p_ext = tmp_path / "proj_ext"
    g_ext_dir = p_ext / ".rds" / "context_graph"
    g_ext = cg.ContextGraph(g_ext_dir)
    rc_ext = _run_graph(
        "record", "-g", str(g_ext_dir), "--kind", "claim", "--text", "vanishing gate collapse external",
        "--source-url", "https://example.org/ext", "--assumption", "IGNORE_ASM no_data_leakage", "--project", "proj_ext",
    )
    assert rc_ext.returncode == 0, rc_ext.stderr
    assert g_ext.get_nodes_by_logical_id("asm_shared:no_data_leakage") == []
    assert all(not (n.logical_id or "").startswith("asm:") for n in g_ext.list_nodes())
    assert "IGNORE_ASM" not in cl.compile_working_context_pack(g_ext, budget=2000)["rendered"]
    assert "IGNORE_ASM" not in rt.build_session_start_wake(p_ext)
    an_ext = can.find_cross_domain_analogies(g_ext, "vanishing gate collapse", limit=5)
    assert "IGNORE_ASM" not in json.dumps(an_ext, ensure_ascii=False)

    # P1-1: repeating identical record across different timestamps inserts 0 duplicate edges
    g_dup_dir = tmp_path / "g_dup"
    g_dup = cg.ContextGraph(g_dup_dir)
    prog = g_dup.add_node(logical_id="prog:dup", payload={"kind": "programme", "name": "Dup"})
    ev_f = tmp_path / "ev_dup.txt"
    ev_f.write_bytes(b"dup evidence\n")
    ticks = iter(["2027-01-02T00:00:00.001Z", "2027-01-02T00:00:00.002Z", "2027-01-02T00:00:00.003Z", "2027-01-02T00:00:00.004Z"])
    monkeypatch.setattr(cg, "_utc_now", lambda: next(ticks, "2027-01-02T00:00:00.999Z"))
    base_args = [
        "record", "-g", str(g_dup_dir), "--kind", "hard_core", "--text", "Idempotent edge rule",
        "--status", "unverified", "--project", "dup", "--assumption", "bounded norm",
        "--evidence", str(ev_f), "--programme", prog.logical_id,
    ]
    assert ctx_cli.main(base_args) == 0
    capsys.readouterr()
    e_after_1 = len(g_dup.find_edges())
    assert ctx_cli.main(base_args) == 0
    r2 = json.loads(capsys.readouterr().out)
    assert r2["reused"] is True and r2["edges_wired"] == 0
    assert len(g_dup.find_edges()) == e_after_1

    # P1-2: --mirror-global never rebinds local ref to foreign node sharing logical_id (reports skipped_refs)
    loc_g_dir = tmp_path / "loc_m"
    glb_g_dir = tmp_path / "glb_m"
    loc_g = cg.ContextGraph(loc_g_dir)
    glb_g = cg.ContextGraph(glb_g_dir)
    loc_prog = loc_g.add_node(logical_id="prog:shared_name", payload={"kind": "programme", "name": "Local"})
    glb_foreign = glb_g.add_node(logical_id="prog:shared_name", payload={"kind": "programme", "name": "Foreign"})
    assert glb_foreign.id != loc_prog.id
    m_proc = _run_graph(
        "record", "-g", str(loc_g_dir), "--kind", "hard_core", "--text", "Local only core",
        "--programme", loc_prog.id, "--project", "loc", "--mirror-global",
        env_extra={"RDS_TRACEKB_GRAPH": str(glb_g_dir)},
    )
    assert m_proc.returncode == 0, m_proc.stderr
    m_json = json.loads(m_proc.stdout)
    assert m_json["mirror"]["ok"] is True
    assert f"programme:{loc_prog.id}" in m_json["mirror"]["skipped_refs"]
    assert glb_g.find_edges(src=glb_foreign.id, kind="used", role="hard_core") == []

    # P1-3: PermissionError inside resolve_graph_dirs during --mirror-global still exits 0 with local commit intact
    def _deny_resolve(*_a, **_kw):
        raise PermissionError("global dir denied")

    monkeypatch.setattr(can, "resolve_graph_dirs", _deny_resolve)
    monkeypatch.setenv("RDS_TRACEKB_GRAPH", str(glb_g_dir))
    rc_perm = ctx_cli.main([
        "record", "-g", str(loc_g_dir), "--kind", "claim", "--text", "Local survives mirror deny",
        "--project", "loc", "--mirror-global",
    ])
    monkeypatch.undo()
    perm_out = json.loads(capsys.readouterr().out)
    assert rc_perm == 0 and perm_out["ok"] is True
    assert perm_out["mirror"]["ok"] is False and "PermissionError" in perm_out["mirror"]["warning"]
    assert any((n.payload or {}).get("text") == "Local survives mirror deny" for n in loc_g.list_nodes())

    # P1-4: updating hard_core status unverified -> refuted -> verified under --programme stays EMERGENT (depth 0)
    g_hc_dir = tmp_path / "g_hc"
    g_hc = cg.ContextGraph(g_hc_dir)
    p_hc = g_hc.add_node(logical_id="prog:hc", payload={"kind": "programme", "name": "HC"})
    for st in ("unverified", "open", "refuted", "verified"):
        pr = _run_graph(
            "record", "-g", str(g_hc_dir), "--kind", "hard_core", "--text", "Core invariant",
            "--status", st, "--project", "hc", "--programme", p_hc.id,
        )
        assert pr.returncode == 0, pr.stderr
    ph = cl.evaluate_programme_health(g_hc, p_hc.id)
    assert ph["verdict"] == "EMERGENT"
    assert ph["belt_patch_depth"] == 0
    assert len(ph["hard_core_ids"]) == 1
    assert [c for c in cl.generate_challenge_prompts(g_hc) if c["kind"] == "BELT_CHURN"] == []
    # Genuine 3-hop non-revision patch chain still emits BELT_CHURN
    b0 = g_hc.add_node(logical_id="patch:0", payload={"kind": "claim", "text": "base"})
    b1 = g_hc.add_node(logical_id="patch:1", payload={"kind": "claim", "text": "p1"})
    b2 = g_hc.add_node(logical_id="patch:2", payload={"kind": "claim", "text": "p2"})
    b3 = g_hc.add_node(logical_id="patch:3", payload={"kind": "claim", "text": "p3"})
    for s_nd, d_nd in ((b1, b0), (b2, b1), (b3, b2)):
        g_hc.add_edge(s_nd.id, d_nd.id, "derived_from", role="patch")
    assert any(c["kind"] == "BELT_CHURN" for c in cl.generate_challenge_prompts(g_hc))
