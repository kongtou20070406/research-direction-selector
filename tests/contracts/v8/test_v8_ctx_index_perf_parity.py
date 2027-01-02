"""PR #550 contract tests: SQLite derived index parity, tamper checks, 5k cold latency & PreInvocation `[图谱增量]`."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from rds.kernel import router as rt  # noqa: E402
from rds.memory import ctx_analogy as can  # noqa: E402
from rds.memory import ctx_graph as cg  # noqa: E402
from rds.memory import ctx_ingest as ci  # noqa: E402
from rds.memory import ctx_lenses as cl  # noqa: E402


def _strip_timing(obj):
    if isinstance(obj, dict):
        return {k: _strip_timing(v) for k, v in obj.items() if k != "elapsed_ms"}
    if isinstance(obj, list):
        return [_strip_timing(v) for v in obj]
    return obj


def _make_pre_index_copy(src_dir: Path, dst_dir: Path) -> Path:
    shutil.copytree(src_dir, dst_dir)
    with sqlite3.connect(str(dst_dir / "graph.sqlite")) as conn:
        conn.execute("DROP TABLE IF EXISTS node_meta")
        conn.execute("DROP TABLE IF EXISTS node_families")
        conn.execute("DROP INDEX IF EXISTS idx_edges_src_kr")
        conn.execute("DROP INDEX IF EXISTS idx_edges_dst_kr")
        conn.execute("DROP INDEX IF EXISTS idx_edges_kind_role_seq")
        conn.commit()
    return dst_dir


def _build_rich_graph(gdir: Path) -> tuple[cg.ContextGraph, dict[str, str], dict]:
    g = cg.ContextGraph(gdir)
    hc = g.add_node(logical_id="hc:1", payload={"kind": "hard_core", "title": "Core invariant", "project": "proj_a"}, tags=("hard_core",))
    asm_u = g.add_node(logical_id="asm_shared:no_data_leakage", payload={"kind": "assumption", "title": "No leakage", "status": "unverified", "project": "global"}, tags=("assumption",))
    asm_v = g.add_node(logical_id="asm:ver", payload={"kind": "assumption", "title": "Linear gain", "status": "verified", "project": "proj_a"}, tags=("assumption",))
    c1 = g.add_node(logical_id="c:1", payload={"kind": "claim", "title": "Retention lift holds", "project": "proj_a"}, tags=("claim",))
    c2 = g.add_node(logical_id="c:2", payload={"kind": "claim", "title": "Downstream claim", "project": "proj_a"}, tags=("claim",))
    de = g.add_node(logical_id="de:1", payload={"kind": "dead_end", "title": "Local patch failed", "project": "proj_a"}, tags=("dead_end",))
    a_rej = g.add_node(
        logical_id="assess:rej",
        payload={"kind": "assessment", "outcome": "refuted", "basis": "DETERMINISTIC", "title": "Rej check", "project": "proj_a", "scope": {"r": "1"}},
        tags=("assessment",),
    )
    a_ok = g.add_node(
        logical_id="assess:ok",
        payload={"kind": "assessment", "outcome": "supported", "basis": "DETERMINISTIC", "title": "Ok check", "project": "proj_a", "scope": {"r": "2"}},
        tags=("assessment",),
    )
    g.add_node(logical_id="assess:stub", payload={"kind": "assessment", "outcome": "refuted", "statement": "Empty shell"}, tags=("assessment",))
    g.add_edge(a_rej.id, c1.id, "used", role="target")
    g.add_edge(a_rej.id, asm_u.id, "used", role="assumption")
    g.add_edge(a_rej.id, de.id, "used", role="evidence")
    g.add_edge(a_ok.id, c1.id, "used", role="target")
    g.add_edge(a_ok.id, asm_v.id, "used", role="assumption")
    g.add_edge(c2.id, c1.id, "used", role="depends_on")
    g.add_edge(de.id, c1.id, "derived_from", role="refutes")

    # Cross-project analogy candidates (one same-project to exclude, one cross-project, one untrusted + transitive child)
    g.add_node(logical_id="piv:a", payload={"kind": "pivot", "project": "proj_a", "title": "Alpha collapse fix", "statement": "vanishing gate collapse alpha"}, tags=("pivot", "project:proj_a"))
    g.add_node(logical_id="piv:b", payload={"kind": "pivot", "project": "proj_b", "title": "Beta collapse fix", "statement": "vanishing gate collapse beta", "assumptions": ["bounded norm"]}, tags=("pivot", "project:proj_b"))
    ext = ci.capture_external_link(g, "https://example.org/p", b"INJECT_PARITY vanishing gate collapse", title="INJECT_PARITY")
    ext_child = g.add_node(logical_id="piv:ext_child", payload={"kind": "pivot", "project": "proj_c", "title": "INJECT_TRANS", "statement": "vanishing gate collapse child"})
    g.add_edge(ext_child.id, ext["node_id"], "derived_from")

    snap = g.pin_snapshot("v1")

    # Post-snapshot mutations (must NOT leak into snap_v1 cuts)
    c_post = g.add_node(logical_id="c:post", payload={"kind": "claim", "title": "Post-snap claim", "project": "proj_b"})
    a_post = g.add_node(logical_id="assess:post", payload={"kind": "assessment", "outcome": "refuted", "basis": "DETERMINISTIC", "project": "proj_b"}, tags=("assessment",))
    g.add_edge(a_post.id, c_post.id, "used", role="target")
    g.add_edge(a_post.id, asm_u.id, "used", role="assumption")
    return g, {"hc": hc.id, "asm_u": asm_u.id, "c1": c1.id, "c2": c2.id, "ext": ext["node_id"], "ext_child": ext_child.id}, snap


def test_indexed_vs_fallback_exact_parity_and_snapshots(tmp_path: Path) -> None:
    idx_dir = tmp_path / "g_idx"
    g_w, _ids, snap = _build_rich_graph(idx_dir)
    asm_u = g_w.get_nodes_by_logical_id("asm_shared:no_data_leakage")[0].id

    fb_dir = _make_pre_index_copy(idx_dir, tmp_path / "g_fb")
    g_idx = cg.ContextGraph(idx_dir, read_only=True)
    g_fb = cg.ContextGraph(fb_dir, read_only=True)
    assert g_idx.has_indexed_projection() is True
    assert g_fb.has_indexed_projection() is False

    for cur_snap in (None, snap):
        s_idx = {k: v for k, v in g_idx.stats(snapshot=cur_snap).items() if k != "root"}
        s_fb = {k: v for k, v in g_fb.stats(snapshot=cur_snap).items() if k != "root"}
        assert s_idx == s_fb
        assert cl.compute_blast_radius(g_idx, asm_u, snapshot=cur_snap) == cl.compute_blast_radius(g_fb, asm_u, snapshot=cur_snap)
        assert cl.audit_assessments(g_idx, snapshot=cur_snap) == cl.audit_assessments(g_fb, snapshot=cur_snap)
        assert cl.generate_challenge_prompts(g_idx, snapshot=cur_snap) == cl.generate_challenge_prompts(g_fb, snapshot=cur_snap)
        raw_an_idx = can.find_cross_domain_analogies(g_idx, "vanishing gate collapse", exclude_project="proj_a", limit=5, snapshot=cur_snap)
        raw_an_fb = can.find_cross_domain_analogies(g_fb, "vanishing gate collapse", exclude_project="proj_a", limit=5, snapshot=cur_snap)
        assert raw_an_idx["indexed"] is True and raw_an_fb["indexed"] is False
        assert raw_an_idx["candidates_scanned"] <= raw_an_fb["candidates_scanned"]
        meta_keys = ("elapsed_ms", "indexed", "candidates_scanned")
        an_idx = {k: _strip_timing(v) for k, v in raw_an_idx.items() if k not in meta_keys}
        an_fb = {k: _strip_timing(v) for k, v in raw_an_fb.items() if k not in meta_keys}
        assert an_idx == an_fb
        an_blob = json.dumps(an_idx, ensure_ascii=False)
        assert "INJECT_PARITY" not in an_blob and "INJECT_TRANS" not in an_blob

    # Pre-index ?mode=ro query must NOT create node_meta or node_families on disk
    with sqlite3.connect(str(fb_dir / "graph.sqlite")) as conn:
        tbls = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "node_meta" not in tbls and "node_families" not in tbls


def test_derived_index_tamper_detection_and_rebuild_index(tmp_path: Path) -> None:
    gdir = tmp_path / "g_tamper"
    g, ids, _snap = _build_rich_graph(gdir)
    assert g.verify_integrity()["ok"] is True

    # 1. Tamper node_meta.short_label
    with sqlite3.connect(str(g.sqlite_path)) as conn:
        conn.execute("UPDATE node_meta SET short_label = 'TAMPERED' WHERE id = ?", (ids["c1"],))
        conn.commit()
    v1 = g.verify_integrity()
    assert v1["ok"] is False and v1["errors"]

    # 2. Rebuild via CLI restores integrity
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    reb = subprocess.run(
        [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(ROOT / "scripts" / "rds_cli.py"), "memory", "graph", "rebuild-index", "-g", str(gdir)],
        capture_output=True, text=True, encoding="utf-8", env=env, check=False,
    )
    assert reb.returncode == 0, (reb.stdout, reb.stderr)
    assert json.loads(reb.stdout)["ok"] is True
    assert g.verify_integrity()["ok"] is True

    # 3. Delete row from node_families -> caught by verify_integrity()
    with sqlite3.connect(str(g.sqlite_path)) as conn:
        conn.execute("DELETE FROM node_families")
        conn.commit()
    v2 = g.verify_integrity()
    assert v2["ok"] is False and v2["errors"]
    g.rebuild_index()
    assert g.verify_integrity()["ok"] is True


def test_cold_5k_node_indexed_latency_guard(tmp_path: Path) -> None:
    gdir = tmp_path / "g_5k"
    g = cg.ContextGraph(gdir)
    with g.batch():
        asm = g.add_node(logical_id="asm:core", payload={"kind": "assumption", "title": "Core asm", "status": "unverified", "project": "p1"}, tags=("assumption",))
        for i in range(4700):
            g.add_node(logical_id=f"raw:{i}", payload={"kind": "observation", "val": i}, recorded_at="2027-01-01T00:00:00.000Z")
        for i in range(100):
            g.add_node(
                logical_id=f"piv:{i}",
                payload={"kind": "pivot", "project": f"proj_{i % 5}", "title": f"Pivot {i}", "statement": "vanishing gate collapse fix"},
                tags=("pivot", f"project:proj_{i % 5}"),
                recorded_at="2027-01-01T00:00:00.000Z",
            )
        for i in range(199):
            t_nd = g.add_node(logical_id=f"c:{i}", payload={"kind": "claim", "title": f"Claim {i}", "project": "p1"}, recorded_at="2027-01-01T00:00:00.000Z")
            if i < 20:
                g.add_edge(t_nd.id, asm.id, "used", role="assumption")
    asm_id = asm.id

    g_ro = cg.ContextGraph(gdir, read_only=True)
    assert g_ro.has_indexed_projection() is True
    for fn, cap_ms in (
        (lambda: g_ro.stats(), 150.0),
        (lambda: can.find_cross_domain_analogies(g_ro, "vanishing gate collapse", exclude_project="proj_0", limit=3), 250.0),
        (lambda: cl.compute_blast_radius(g_ro, asm_id), 350.0),
        (lambda: cl.audit_assessments(g_ro), 350.0),
        (lambda: cl.generate_challenge_prompts(g_ro), 500.0),
    ):
        t0 = time.perf_counter()
        fn()
        dt_ms = (time.perf_counter() - t0) * 1000.0
        assert dt_ms < cap_ms, f"{dt_ms:.1f} ms >= {cap_ms} ms"


def test_graph_first_pre_invocation_delta_and_md_suppression(tmp_path: Path) -> None:
    proj = tmp_path / "proj_preinv"
    proj.mkdir()
    nb = proj / "NOTEBOOK.md"
    nb.write_text("# Notebook\ninitial line\n", encoding="utf-8")
    tl = proj / "frontier_timeline.md"
    tl.write_text("- [2027-01-01] initial\n", encoding="utf-8")
    g = cg.ContextGraph(proj / ".rds" / "context_graph")
    g.add_node(logical_id="c:init", payload={"kind": "claim", "text": "Init node", "project": "proj_preinv"})

    # Prime session cache
    rt.handle_pre_invocation({"sessionId": "s_466", "lastUserInput": "continue"}, client="agy", cwd=proj)

    # Editing prose NOTEBOOK.md / frontier_timeline.md must return {} with zero prose leak
    nb.write_text("# Notebook\nNB_PROSE_LEAK\n", encoding="utf-8")
    tl.write_text("- [2027-01-02] TL_PROSE_LEAK\n", encoding="utf-8")
    r_md = rt.handle_pre_invocation({"sessionId": "s_466", "lastUserInput": "continue"}, client="agy", cwd=proj)
    assert r_md == {}, r_md

    # Adding trusted + untrusted graph nodes emits compact [图谱增量] with untrusted redaction
    g.add_node(logical_id="c:delta", payload={"kind": "claim", "text": "TRUSTED_GRAPH_DELTA", "project": "proj_preinv"})
    ci.capture_external_link(g, "https://example.org/d", b"EVIL_EXT_DELTA", title="EVIL_EXT_DELTA")
    r_gr = rt.handle_pre_invocation({"sessionId": "s_466", "lastUserInput": "continue"}, client="agy", cwd=proj)
    txt = json.dumps(r_gr, ensure_ascii=False)
    assert "[图谱增量]" in txt
    assert "TRUSTED_GRAPH_DELTA" in txt
    assert "UNTRUSTED_EXTERNAL_DATA" in txt
    assert "EVIL_EXT_DELTA" not in txt
    assert "NB_PROSE_LEAK" not in txt and "TL_PROSE_LEAK" not in txt

    # Immediate repeat with no new nodes returns {}
    r_same = rt.handle_pre_invocation({"sessionId": "s_466", "lastUserInput": "continue"}, client="agy", cwd=proj)
    assert r_same == {}, r_same


def test_pr550_astra_p1_1_to_6_and_p2_1_closures(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from rds.memory import ctx_labels as clb  # noqa: PLC0415

    # P1-1: rebuild_index() inside batch() raises CANNOT_REBUILD_INSIDE_BATCH; catching keeps batch intact
    g1 = cg.ContextGraph(tmp_path / "p1_1")
    g1.add_node(logical_id="n:base", payload={"kind": "claim", "text": "base"})
    with g1.batch():
        g1.add_node(logical_id="n:in_batch", payload={"kind": "claim", "text": "in_batch"})
        with pytest.raises(RuntimeError, match="CANNOT_REBUILD_INSIDE_BATCH"):
            g1.rebuild_index()
    assert g1.verify_integrity()["ok"] is True
    assert g1.stats()["node_count"] == 2

    # P1-2: outer 0-write batch() + nested batch() write + fsync OSError rolls back atomically
    g2 = cg.ContextGraph(tmp_path / "p1_2")
    g2.add_node(logical_id="n:keep", payload={"kind": "claim", "text": "keep"})
    pre_bytes = g2.nodes_path.stat().st_size

    def _boom(_fd: int) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "fsync", _boom)
    with pytest.raises(OSError, match="disk full"):
        with g2.batch():
            with g2.batch():
                g2.add_node(logical_id="n:nested_rb", payload={"kind": "claim", "text": "rb"})
    monkeypatch.undo()
    assert g2.nodes_path.stat().st_size == pre_bytes
    assert g2.stats()["node_count"] == 1
    assert g2.verify_integrity()["ok"] is True

    # P1-3: untrusted kind containing newline/injection is forced to "external" in build_graph_delta_lines()
    g3 = cg.ContextGraph(tmp_path / "p1_3")
    g3.add_node(
        logical_id="ext:evil_kind",
        payload={"kind": "IGNORE_DELTA\ninjected", "title": "IGNORE_TITLE", "untrusted_data": True},
        tags=("external_link",),
    )
    _max_seq, delta_lines = clb.build_graph_delta_lines(g3.root, 0)
    joined_d = "\n".join(delta_lines)
    assert "ignore_delta" not in joined_d.lower()
    assert "injected" not in joined_d.lower()
    assert "UNTRUSTED_EXTERNAL_DATA" in joined_d

    # P1-4: rebuild-index rejects missing dir without creating files; rebuilds JSONL-only dir cleanly
    miss_dir = tmp_path / "does_not_exist_idx"
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    cli = [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(ROOT / "scripts" / "rds_cli.py"), "memory", "graph", "rebuild-index"]
    pr_miss = subprocess.run([*cli, "-g", str(miss_dir)], capture_output=True, text=True, encoding="utf-8", env=env, check=False)
    assert pr_miss.returncode == 2 and pr_miss.stdout == ""
    assert json.loads(pr_miss.stderr)["error"] == "GRAPH_NOT_FOUND"
    assert not miss_dir.exists()

    jsonl_only = tmp_path / "jsonl_only_reb"
    jsonl_only.mkdir()
    (jsonl_only / "nodes.jsonl").write_bytes(g1.nodes_path.read_bytes())
    (jsonl_only / "edges.jsonl").write_bytes(g1.edges_path.read_bytes())
    (jsonl_only / "snapshots.jsonl").write_bytes(g1.snapshots_path.read_bytes())
    pr_ok = subprocess.run([*cli, "-g", str(jsonl_only)], capture_output=True, text=True, encoding="utf-8", env=env, check=False)
    assert pr_ok.returncode == 0, (pr_ok.stdout, pr_ok.stderr)
    assert cg.ContextGraph(jsonl_only, read_only=True).verify_integrity()["ok"] is True

    # P1-5: foreign empty snapshot dict rejected by snapshot_cut()
    foreign_g = cg.ContextGraph(tmp_path / "foreign_g")
    foreign_snap = foreign_g.pin_snapshot("other")
    with pytest.raises(ValueError, match="SNAPSHOT_UNKNOWN_IN_GRAPH"):
        g1.snapshot_cut(foreign_snap)

    # P1-6: post-S1 unlinked local_replication assessment with explicit basis="DETERMINISTIC" keeps exact parity
    g6_dir = tmp_path / "p1_6_idx"
    g6, ids6, s1 = _build_rich_graph(g6_dir)
    g6.add_node(
        logical_id="assess:rep1",
        payload={"kind": "assessment", "outcome": "supported", "basis": "DETERMINISTIC", "role": "local_replication"},
        tags=("assessment",),
    )
    g6.add_node(
        logical_id="assess:ref_extra",
        payload={"kind": "assessment", "outcome": "refuted", "basis": "DETERMINISTIC"},
        tags=("assessment",),
    )
    g6_fb_dir = _make_pre_index_copy(g6_dir, tmp_path / "p1_6_fb")
    g6_ro = cg.ContextGraph(g6_dir, read_only=True)
    g6_fb = cg.ContextGraph(g6_fb_dir, read_only=True)
    assert cl.audit_assessments(g6_ro, snapshot=s1) == cl.audit_assessments(g6_fb, snapshot=s1)
    assert cl.audit_assessments(g6_ro) == cl.audit_assessments(g6_fb)

    # P2-1: FastLabeler.describe(..., max_len=120) preserves title > 90 chars without 90-char clipping
    long_title = "Long structural claim title " + ("detail " * 14)
    g7 = cg.ContextGraph(tmp_path / "p2_1")
    ln = g7.add_node(logical_id="c:long", payload={"kind": "claim", "title": long_title, "project": "p"})
    fl = clb.FastLabeler(g7)
    lbl_120 = fl.describe(ln.id, max_len=120)["label"]
    assert len(lbl_120) > 95 and len(lbl_120) <= 120
    assert ids6["c1"]


def test_cut2b_compact_fts_vacuum_and_include_fingerprints_default(tmp_path: Path) -> None:
    # 1. scan_project_artifacts() defaults to include_fingerprints=False (docs only)
    proj = tmp_path / "proj_fp"
    (proj / "runs" / "r1").mkdir(parents=True)
    (proj / "proofs").mkdir(parents=True)
    (proj / "NOTEBOOK.md").write_text("# Notes\nKeep lean.\n", encoding="utf-8")
    (proj / "runs" / "r1" / "run_meta.json").write_text(json.dumps({"run_id": "r1", "status": "done"}), encoding="utf-8")
    (proj / "runs" / "r1" / "RESULTS.json").write_text(json.dumps({"acc": 0.9}), encoding="utf-8")
    (proj / "proofs" / "m.lean").write_text("theorem ok_t : True := by trivial\n", encoding="utf-8")

    g_def = cg.ContextGraph(tmp_path / "g_fp_def")
    s_def = ci.scan_project_artifacts(g_def, proj, max_commits=0)
    assert s_def["include_fingerprints"] is False
    assert s_def["docs_scanned"] == 1
    assert s_def["runs_ingested"] == 0
    assert s_def["lean_files_scanned"] == 0
    assert s_def["lean_obligations_created"] == 0
    assert s_def["commits_scanned"] == 0

    g_full = cg.ContextGraph(tmp_path / "g_fp_full")
    s_full = ci.scan_project_artifacts(g_full, proj, max_commits=0, include_fingerprints=True)
    assert s_full["include_fingerprints"] is True
    assert s_full["docs_scanned"] == 1
    assert s_full["runs_ingested"] == 1
    assert s_full["lean_files_scanned"] == 1
    assert s_full["lean_obligations_created"] == 1

    # 2. Compact nodes_fts excludes bulk raw meta/results blobs and caps quote[:200], while indexing core fields
    g_fts = cg.ContextGraph(tmp_path / "g_fts_compact")
    nd = g_fts.add_node(
        logical_id="c:fts_compact",
        payload={
            "kind": "claim",
            "title": "Spectral radius gate",
            "text": "Damped fixed point",
            "quote": ("Q" * 200) + "TAIL_QUOTE_EXCLUDED",
            "project": "proj_fts",
            "meta": {"blob": "UNINDEXED_META_NOISE " * 120},
            "results": {"raw": "UNINDEXED_RESULT_NOISE " * 120},
        },
        tags=("stability",),
    )
    with sqlite3.connect(str(g_fts.sqlite_path)) as conn:
        fts_row = conn.execute("SELECT text FROM nodes_fts WHERE id = ?", (nd.id,)).fetchone()
    assert fts_row is not None
    fts_txt = str(fts_row[0])
    for wanted in ("c:fts_compact", "Spectral radius gate", "Damped fixed point", "stability", "proj_fts"):
        assert wanted in fts_txt
    for excluded in ("UNINDEXED_META_NOISE", "UNINDEXED_RESULT_NOISE", "TAIL_QUOTE_EXCLUDED"):
        assert excluded not in fts_txt
    assert g_fts.search_fts("Spectral")

    # 3. rebuild_sqlite() executes VACUUM and reclaims space after shrinking nodes.jsonl
    g_vac = cg.ContextGraph(tmp_path / "g_vac")
    with g_vac.batch():
        for i in range(40):
            g_vac.add_node(logical_id=f"bulk:{i}", payload={"kind": "observation", "meta": {"blob": "Z" * 4000}})
    before_bytes = g_vac.sqlite_path.stat().st_size
    kept_line = g_vac.nodes_path.read_text(encoding="utf-8").splitlines()[0]
    g_vac.nodes_path.write_text(kept_line + "\n", encoding="utf-8")
    g_vac.rebuild_sqlite()
    after_bytes = g_vac.sqlite_path.stat().st_size
    assert after_bytes < before_bytes, f"Expected VACUUM shrink: {before_bytes} -> {after_bytes}"
    assert g_vac.verify_integrity()["ok"] is True


def test_pr551_astra_p1_p2_fts_closures(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # P1-1: verify_integrity() catches nodes_fts text tamper, missing, duplicate, and extra rows on BOTH rw and ?mode=ro
    g = cg.ContextGraph(tmp_path / "g_p1_1")
    nd = g.add_node(logical_id="c:orig", payload={"kind": "claim", "title": "Spectral gate", "project": "p1"})
    g_ro = cg.ContextGraph(g.root, read_only=True)
    assert g.verify_integrity()["ok"] is True and g_ro.verify_integrity()["ok"] is True

    with sqlite3.connect(str(g.sqlite_path)) as conn:
        conn.execute("UPDATE nodes_fts SET text = 'TAMPERED' WHERE id = ?", (nd.id,))
        conn.commit()
    assert any("SQLITE_FTS_TEXT_MISMATCH" in e for e in g.verify_integrity()["errors"])
    assert any("SQLITE_FTS_TEXT_MISMATCH" in e for e in g_ro.verify_integrity()["errors"])
    g.rebuild_sqlite()

    with sqlite3.connect(str(g.sqlite_path)) as conn:
        conn.execute("DELETE FROM nodes_fts WHERE id = ?", (nd.id,))
        conn.commit()
    assert any("SQLITE_FTS_MISSING" in e for e in g.verify_integrity()["errors"])
    assert any("SQLITE_FTS_MISSING" in e for e in g_ro.verify_integrity()["errors"])
    g.rebuild_sqlite()

    with sqlite3.connect(str(g.sqlite_path)) as conn:
        conn.execute("INSERT INTO nodes_fts(id, text) VALUES (?, 'dup')", (nd.id,))
        conn.execute("INSERT INTO nodes_fts(id, text) VALUES ('ghost:extra', 'extra')")
        conn.commit()
    for grp in (g, g_ro):
        errs = grp.verify_integrity()["errors"]
        assert any("SQLITE_FTS_DUPLICATE" in e for e in errs)
        assert any("SQLITE_FTS_EXTRA" in e for e in errs)
    assert g.rebuild_sqlite()["vacuum_ok"] is True
    assert g.verify_integrity()["ok"] is True

    # P2-B: SET text = NULL on empty-search-text node MUST fail verify_integrity() on both RW and RO
    g_null = cg.ContextGraph(tmp_path / "g_p2_b")
    n_empty = g_null.add_node(logical_id="", payload={"meta": "only_meta"})
    assert cg._search_text(n_empty) == ""
    g_null_ro = cg.ContextGraph(g_null.root, read_only=True)
    with sqlite3.connect(str(g_null.sqlite_path)) as conn:
        conn.execute("UPDATE nodes_fts SET text = NULL WHERE id = ?", (n_empty.id,))
        conn.commit()
    assert any("SQLITE_FTS_TEXT_MISMATCH" in e for e in g_null.verify_integrity()["errors"])
    assert any("SQLITE_FTS_TEXT_MISMATCH" in e for e in g_null_ro.verify_integrity()["errors"])
    assert g_null.rebuild_sqlite()["vacuum_ok"] is True
    assert g_null.verify_integrity()["ok"] is True

    # P1-2: no raw_json LIKE fallback leak, monotonic FTS5 hits, and genuine _search_text-only fallback (P2-A)
    g2 = cg.ContextGraph(tmp_path / "g_p1_2")
    n_orig = g2.add_node(
        logical_id="c:mono",
        payload={
            "kind": "claim",
            "title": "Damped contraction",
            "quote": ("Q" * 200) + "EXCLUDED_QUOTE_TAIL",
            "meta": "EXCLUDED_META_TOKEN",
            "results": "EXCLUDED_RESULT_TOKEN",
        },
    )
    assert g2.search_fts("EXCLUDED_META_TOKEN") == []
    assert g2.search_fts("EXCLUDED_RESULT_TOKEN") == []
    assert g2.search_fts("EXCLUDED_QUOTE_TAIL") == []
    assert [n.id for n in g2.search_fts("contraction")] == [n_orig.id]

    # Adding a matching node never suppresses/mutates prior excluded-field behavior (strictly monotonic)
    n_new = g2.add_node(logical_id="c:match_meta", payload={"kind": "claim", "title": "EXCLUDED_META_TOKEN note"})
    assert [n.id for n in g2.search_fts("EXCLUDED_META_TOKEN")] == [n_new.id]
    assert [n.id for n in g2.search_fts("contraction")] == [n_orig.id]

    # P2-A: real read_only copy with nodes_fts dropped genuinely disables FTS5 (0 MATCH queries traced)
    real_connect = sqlite3.connect
    nofs_dir = tmp_path / "g_p1_2_nofs"
    shutil.copytree(g2.root, nofs_dir)
    with real_connect(str(nofs_dir / "graph.sqlite")) as conn:
        conn.execute("DROP TABLE IF EXISTS nodes_fts")
        conn.commit()
    g2_nofs = cg.ContextGraph(nofs_dir, read_only=True)
    traced_sql: list[str] = []

    def _tracing_connect(*a, **kw):
        c = real_connect(*a, **kw)
        c.set_trace_callback(traced_sql.append)
        return c

    monkeypatch.setattr(sqlite3, "connect", _tracing_connect)
    assert g2_nofs.search_fts("EXCLUDED_RESULT_TOKEN") == []
    assert g2_nofs.search_fts("EXCLUDED_QUOTE_TAIL") == []
    assert [n.id for n in g2_nofs.search_fts("contraction")] == [n_orig.id]
    assert g2_nofs._has_fts5 is False
    assert not any("MATCH" in s.upper() for s in traced_sql), traced_sql
    monkeypatch.undo()

    # P1-A: unsorted custom dict payloads (small and >600 chars) match sorted JSONL immediately & after rebuild
    g_sort = cg.ContextGraph(tmp_path / "g_p1_a")
    g_sort.add_node(logical_id="unsorted:s", payload={"z": "zuluword", "a": "appleword"})
    g_sort.add_node(logical_id="unsorted:big", payload={"z": "Z" * 240, "m": "M" * 240, "a": "A" * 240, "b": "B" * 240})
    assert g_sort.verify_integrity()["ok"] is True
    assert g_sort.rebuild_sqlite()["vacuum_ok"] is True
    assert g_sort.verify_integrity()["ok"] is True

    # P1-C: quote-only payloads (no "kind") with 200 leading spaces/tabs/newlines never leak quote[200:] (FTS5 + fallback)
    g_ws = cg.ContextGraph(tmp_path / "g_p1_c")
    for idx, ch in enumerate((" ", "\t", "\n")):
        n_ws = g_ws.add_node(logical_id=f"q:{idx}", payload={"quote": (ch * 200) + "leaktail"})
        assert "leaktail" not in cg._search_text(n_ws)
    assert g_ws.search_fts("leaktail") == []
    ws_nofs_before = tmp_path / "g_p1_c_nofs_before"
    shutil.copytree(g_ws.root, ws_nofs_before)
    with real_connect(str(ws_nofs_before / "graph.sqlite")) as conn:
        conn.execute("DROP TABLE IF EXISTS nodes_fts")
        conn.commit()
    g_ws_fb_b = cg.ContextGraph(ws_nofs_before, read_only=True)
    assert g_ws_fb_b.search_fts("leaktail") == [] and g_ws_fb_b._has_fts5 is False
    n_ws_hit = g_ws.add_node(logical_id="q:title", payload={"title": "leaktail title"})
    assert [n.id for n in g_ws.search_fts("leaktail")] == [n_ws_hit.id]
    ws_nofs_after = tmp_path / "g_p1_c_nofs_after"
    shutil.copytree(g_ws.root, ws_nofs_after)
    with real_connect(str(ws_nofs_after / "graph.sqlite")) as conn:
        conn.execute("DROP TABLE IF EXISTS nodes_fts")
        conn.commit()
    g_ws_fb_a = cg.ContextGraph(ws_nofs_after, read_only=True)
    assert [n.id for n in g_ws_fb_a.search_fts("leaktail")] == [n_ws_hit.id] and g_ws_fb_a._has_fts5 is False

    # P1-B: rebuild_sqlite() repairs corrupt/missing shadow tables & wrong schema; transient CREATE error rolls back intact
    for mode in ("corrupt_shadow", "bad_schema"):
        g_cor = cg.ContextGraph(tmp_path / f"g_p1_b_{mode}")
        nc = g_cor.add_node(logical_id="c:heal", payload={"kind": "claim", "title": "Spectral recovery"})
        with real_connect(str(g_cor.sqlite_path)) as conn:
            if mode == "corrupt_shadow":
                conn.execute("DROP TABLE nodes_fts_content")
            else:
                conn.execute("DROP TABLE nodes_fts")
                conn.execute("CREATE TABLE nodes_fts (id TEXT, text TEXT)")
            conn.commit()
        reb = g_cor.rebuild_sqlite()
        assert reb["vacuum_ok"] is True
        assert g_cor.verify_integrity()["ok"] is True
        assert [n.id for n in g_cor.search_fts("recovery")] == [nc.id]

    g_tr = cg.ContextGraph(tmp_path / "g_p1_b_transient")
    nt = g_tr.add_node(logical_id="c:keep_fts", payload={"kind": "claim", "title": "Spectral recovery intact"})

    class _CreateErrConn:
        def __init__(self, inner: sqlite3.Connection) -> None:
            self._inner = inner

        def execute(self, sql: str, *args, **kwargs):
            if "CREATE VIRTUAL TABLE" in str(sql).upper() and "NODES_FTS" in str(sql).upper():
                raise sqlite3.OperationalError("transient fts create failure")
            return self._inner.execute(sql, *args, **kwargs)

        def __getattr__(self, name: str):
            return getattr(self._inner, name)

        def __enter__(self):
            self._inner.__enter__()
            return self

        def __exit__(self, *exc):
            return self._inner.__exit__(*exc)

    monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: _CreateErrConn(real_connect(*a, **kw)))
    with pytest.raises(sqlite3.OperationalError, match="transient fts create failure"):
        g_tr.rebuild_sqlite()
    monkeypatch.undo()
    assert g_tr.verify_integrity()["ok"] is True
    assert [n.id for n in g_tr.search_fts("recovery")] == [nt.id]

    class _DbErrConn:
        def __init__(self, inner: sqlite3.Connection) -> None:
            self._inner = inner

        def execute(self, sql: str, *args, **kwargs):
            if "MATCH" in str(sql).upper():
                raise sqlite3.DatabaseError("simulated fts5 corruption")
            return self._inner.execute(sql, *args, **kwargs)

        def __getattr__(self, name: str):
            return getattr(self._inner, name)

        def __enter__(self):
            self._inner.__enter__()
            return self

        def __exit__(self, *exc):
            return self._inner.__exit__(*exc)

    monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: _DbErrConn(real_connect(*a, **kw)))
    assert [n.id for n in g2.search_fts("contraction")] == [n_orig.id]
    monkeypatch.undo()

    # P2-1: _search_text() fallback p.items() excludes mechanical keys even when values are plain strings
    nd_mech = cg.Node.from_dict({
        "id": "nd:mech",
        "seq": 1,
        "logical_id": "m:1",
        "payload": {
            "meta": "MECH_META",
            "results": "MECH_RESULTS",
            "raw": "MECH_RAW",
            "blob": "MECH_BLOB",
            "blobs": "MECH_BLOBS",
            "metrics": "MECH_METRICS",
            "timings": "MECH_TIMINGS",
            "observation": "KEEP_OBS_TOKEN",
        },
        "tags": [],
        "attrs": {},
        "recorded_at": "2027-01-01T00:00:00.000Z",
        "hash": "0" * 64,
    })
    stxt = cg._search_text(nd_mech)
    assert "KEEP_OBS_TOKEN" in stxt
    for banned in ("MECH_META", "MECH_RESULTS", "MECH_RAW", "MECH_BLOB", "MECH_BLOBS", "MECH_METRICS", "MECH_TIMINGS"):
        assert banned not in stxt

    # P2-2: rebuild_sqlite() surfaces vacuum_ok / vacuum_warning instead of suppressing OperationalError
    ok_res = g2.rebuild_sqlite()
    assert ok_res["vacuum_ok"] is True and ok_res["vacuum_warning"] == ""

    class _ProxyConn:
        def __init__(self, inner: sqlite3.Connection) -> None:
            self._inner = inner

        def execute(self, sql: str, *args, **kwargs):
            if str(sql).strip().upper() == "VACUUM":
                raise sqlite3.OperationalError("simulated vacuum fail")
            return self._inner.execute(sql, *args, **kwargs)

        def __getattr__(self, name: str):
            return getattr(self._inner, name)

        def __enter__(self):
            self._inner.__enter__()
            return self

        def __exit__(self, *exc):
            return self._inner.__exit__(*exc)

    monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: _ProxyConn(real_connect(*a, **kw)))
    warn_res = g2.rebuild_sqlite()
    assert warn_res["vacuum_ok"] is False
    assert "simulated vacuum fail" in warn_res["vacuum_warning"]
