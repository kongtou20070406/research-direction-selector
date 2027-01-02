"""PR #552 contract tests: rds.ctx_line.v1, grounded defeasible TMS, universal pack/wake/handoff, receipt run & dispatch isolation."""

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

from rds.compute import dispatch as dsp  # noqa: E402
from rds.kernel import cli as kcli  # noqa: E402
from rds.memory import ctx_graph as cg  # noqa: E402
from rds.memory import ctx_ingest as ci  # noqa: E402
from rds.memory import ctx_labels as clb  # noqa: E402
from rds.memory import ctx_lenses as cl  # noqa: E402
from rds.memory import ctx_line as cln  # noqa: E402
from rds.memory import taste as tst  # noqa: E402
from rds.solve import program_ops as pops  # noqa: E402

_CLI = [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(ROOT / "scripts" / "rds_cli.py"), "memory", "graph"]
_ENV = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")


def _run_cli(*args: str, stdin_text: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [*_CLI, *args], input=stdin_text, capture_output=True, text=True, encoding="utf-8", env=_ENV, check=False
    )


def test_ctx_line_parse_apply_handles_statuses_and_redaction(tmp_path: Path) -> None:
    doc = "\n".join([
        "// comment line should be ignored",
        '@s1 spec [pass] "Main split" {split_hash="sh1", budget="100"} #proto',
        '@a1 asm [open] "Lipschitz bound holds" #theory',
        '@c1 claim [open] "Contraction beats baseline" <- @a1,@s1 {n=256, val=0.9844, ci=[0.97, 0.99], base=0.055, dir=up, domain="cv"} #core',
        '@r1 run [pass] "Seed 0 eval \\"ok\\"" <- @s1 {split_hash="sh1", budget="100", val=0.9844} -> supports @c1',
        '@d1 dead [refuted] "Unscaled step" reopen_if: @a1 | "reopen if bound fails" #dead',
        '@g1 gap [open] "Need multi-seed variance"',
        '@o1 obs [disputed] "Revised bound" => @a1',
        '@dc dec [pass] "Adopt damped update"',
    ])
    parsed = cln.parse_ctx_lines(doc)
    assert [p["kind"] for p in parsed] == ["spec", "asm", "claim", "run", "dead", "gap", "obs", "dec"]
    assert parsed[2]["metrics"] == {"n": 256, "val": 0.9844, "ci": [0.97, 0.99], "base": 0.055, "dir": "up", "domain": "cv"}
    assert parsed[3]["text"] == 'Seed 0 eval "ok"'
    assert parsed[4]["reopen_ref"] == "a1" and parsed[4]["reopen_cond"] == "reopen if bound fails"
    assert parsed[6]["status"] == "disputed" and parsed[6]["revision_of"] == "a1"
    assert "disputed" in cln.CTX_STATUSES

    for bad in (
        'claim "bad" {val=NaN}',
        'claim "bad" {val=Infinity}',
        'claim "bad" {val=-Infinity}',
        'claim "dup" {n=1, n=2}',
        'bogus "invalid kind"',
        'claim [bogus] "invalid status"',
        'claim "deep" {a={b={c={d={e={f=1}}}}}}',
        'obs [untrusted] "evil" -> refutes @c1',
    ):
        with pytest.raises(ValueError, match="line 1:"):
            cln.parse_ctx_lines(bad)

    g = cg.ContextGraph(tmp_path / "g_line")
    res1 = cln.apply_ctx_lines(g, doc, project="proj_x")
    assert res1["ok"] is True and res1["created"] == 8 and res1["reused"] == 0 and res1["edges_wired"] == 6
    s1_id = res1["handles"]["s1"]
    s1_nd = g.get_node(s1_id)
    assert s1_nd is not None and s1_nd.payload["split_hash"] == "sh1" and s1_nd.payload["budget"] == "100"

    # Repeat apply is strictly idempotent; persistent @<nid[:8]> prefix resolves cleanly
    res2 = cln.apply_ctx_lines(g, doc, project="proj_x")
    assert res2["created"] == 0 and res2["reused"] == 8 and res2["edges_wired"] == 0
    res_pfx = cln.apply_ctx_lines(g, f'@p1 obs "Follow-up" <- @{s1_id[:8]}', project="proj_x")
    assert res_pfx["created"] == 1 and res_pfx["edges_wired"] == 1

    # CJK / TraceKB status mapping in render_ctx_lines
    zh_pass = g.add_node(logical_id="c:zh_p", payload={"kind": "claim", "text": "ZH pass", "status": "已验证"})
    zh_ref = g.add_node(logical_id="c:zh_r", payload={"kind": "claim", "text": "ZH ref", "status": "已证伪"})
    zh_op = g.add_node(logical_id="c:zh_o", payload={"kind": "claim", "text": "ZH open", "status": "附条件"})
    zh_unv = g.add_node(logical_id="c:zh_u", payload={"kind": "claim", "text": "ZH unv", "status": "unverified"})
    zh_txt = cln.render_ctx_lines(g, [zh_pass.id, zh_ref.id, zh_op.id, zh_unv.id], max_tokens=450)
    assert f"@{zh_pass.id[:8]} claim [pass]" in zh_txt
    assert f"@{zh_ref.id[:8]} claim [refuted]" in zh_txt
    assert f"@{zh_op.id[:8]} claim [open]" in zh_txt
    assert f"@{zh_unv.id[:8]} claim [open]" in zh_txt

    # Atomic rollback on unresolved handle mid-batch
    pre_nodes = g.stats()["node_count"]
    with pytest.raises(ValueError, match="unresolved handle"):
        cln.apply_ctx_lines(g, '@tmp claim "partial"\n@bad run "oops" -> supports @missing_ref', project="proj_x")
    assert g.stats()["node_count"] == pre_nodes

    # Cross-section persistent handles + snapshot isolation + direct/transitive untrusted redaction
    snap = g.pin_snapshot("v1")
    nfut = g.add_node(logical_id="c:future", payload={"kind": "claim", "text": "FUTURE_ONLY", "status": "pass"})
    ext = ci.capture_external_link(g, "https://example.org/evil", b"EVIL_DIRECT_PAYLOAD", title="EVIL_DIRECT_TITLE")
    ext_child = g.add_node(
        logical_id="obs:ext_child",
        payload={"kind": "obs", "text": "EVIL_TRANS_TEXT", "metrics": {"leak": "EVIL_METRIC"}, "residual": "EVIL_RES"},
        tags=("EVIL_TAG",),
    )
    g.add_edge(ext_child.id, ext["node_id"], "derived_from")
    sec_txt, emitted = cln.render_ctx_sections(
        g,
        [("SEC_A", [res1["handles"]["c1"], nfut.id]), ("SEC_B", [s1_id, ext["node_id"], ext_child.id])],
        max_tokens=450,
        snapshot=snap,
    )
    assert nfut.id not in emitted and "FUTURE_ONLY" not in sec_txt
    assert f"@{res1['handles']['c1'][:8]}" in sec_txt and "<- @" in sec_txt
    assert s1_id[:8] in sec_txt and "UNTRUSTED_EXTERNAL_DATA" not in sec_txt
    live_txt, _live_em = cln.render_ctx_sections(
        g, [("SEC_B", [s1_id, ext["node_id"], ext_child.id])], max_tokens=450
    )
    assert "UNTRUSTED_EXTERNAL_DATA" in live_txt
    for banned in ("EVIL_DIRECT_PAYLOAD", "EVIL_DIRECT_TITLE", "EVIL_TRANS_TEXT", "EVIL_METRIC", "EVIL_RES", "EVIL_TAG"):
        assert banned not in live_txt
    assert cln.parse_ctx_lines(live_txt)
    assert len(cln.render_ctx_lines(g, res1["node_ids"], max_tokens=40)) <= 164


def test_grounded_defeasible_tms_reinstatement_invariance_and_tamper(tmp_path: Path) -> None:
    g = cg.ContextGraph(tmp_path / "g_tms")

    # 1. Chain propagation + canonical parity (incl. multi-root graph that broke pre-refinement incremental BFS)
    a = g.add_node(logical_id="c:a", payload={"kind": "claim", "text": "A", "status": "refuted"})
    b = g.add_node(logical_id="c:b", payload={"kind": "claim", "text": "B", "status": "refuted"})
    m = g.add_node(logical_id="c:m", payload={"kind": "claim", "text": "M", "status": "pass"})
    c = g.add_node(logical_id="c:c", payload={"kind": "claim", "text": "C", "status": "pass"})
    g.add_edge(m.id, a.id, "used", role="depends_on")
    g.add_edge(c.id, m.id, "used", role="depends_on")
    g.add_edge(c.id, b.id, "used", role="depends_on")
    assert g.verify_integrity()["ok"] is True
    assert g.effective_state_map([m.id, c.id])[m.id] == ("TAINTED", a.id)
    assert g.effective_state_map([c.id])[c.id][0] == "TAINTED"

    # 2. Defeasible reinstatement: defeating a refuter reinstates the target to VALID
    h = g.add_node(logical_id="c:h", payload={"kind": "claim", "text": "Hypothesis", "status": "pass"})
    ref1 = g.add_node(logical_id="r:ref1", payload={"kind": "run", "text": "Refuter 1", "status": "pass"})
    g.add_edge(ref1.id, h.id, "derived_from", role="refutes")
    assert g.effective_state_map([h.id])[h.id][0] == "REFUTED"
    ref2 = g.add_node(logical_id="r:ref2", payload={"kind": "run", "text": "Defeat ref1", "status": "pass"})
    g.add_edge(ref2.id, ref1.id, "derived_from", role="refutes")
    assert g.effective_state_map([ref1.id, h.id])[ref1.id][0] == "REFUTED"
    assert g.effective_state_map([h.id])[h.id][0] == "VALID"

    # 3. Permutation invariance: support->refute and refute->support both yield DISPUTED; mutual-refute cycle -> DISPUTED
    for tag, order in (("sr", ("supports", "refutes")), ("rs", ("refutes", "supports"))):
        tgt = g.add_node(logical_id=f"c:perm_{tag}", payload={"kind": "claim", "text": tag, "status": "open"})
        for i, role in enumerate(order):
            rn = g.add_node(logical_id=f"r:perm_{tag}_{i}", payload={"kind": "run", "text": role, "status": "pass"})
            g.add_edge(rn.id, tgt.id, "derived_from", role=role)
        assert g.effective_state_map([tgt.id])[tgt.id][0] == "DISPUTED"
    cyc1 = g.add_node(logical_id="c:cyc1", payload={"kind": "claim", "text": "Cyc1", "status": "pass"})
    cyc2 = g.add_node(logical_id="c:cyc2", payload={"kind": "claim", "text": "Cyc2", "status": "pass"})
    g.add_edge(cyc1.id, cyc2.id, "derived_from", role="refutes")
    g.add_edge(cyc2.id, cyc1.id, "derived_from", role="refutes")
    cyc_eff = g.effective_state_map([cyc1.id, cyc2.id])
    assert cyc_eff[cyc1.id][0] == "DISPUTED" and cyc_eff[cyc2.id][0] == "DISPUTED"

    # 4. Fixed reopen_if polarity: ONLY REFUTED blocker triggers REOPENED (NEVER supports!)
    blk = g.add_node(logical_id="a:blk", payload={"kind": "asm", "text": "Blocker", "status": "open"})
    dead = g.add_node(logical_id="d:dead", payload={"kind": "dead", "text": "Shelved route", "status": "dead"})
    g.add_edge(dead.id, blk.id, "used", role="reopen_if")
    sup_b = g.add_node(logical_id="r:sup_b", payload={"kind": "run", "text": "Supports blocker", "status": "pass"})
    g.add_edge(sup_b.id, blk.id, "derived_from", role="supports")
    assert g.effective_state_map([dead.id])[dead.id][0] != "REOPENED"
    ref_b = g.add_node(logical_id="r:ref_b", payload={"kind": "run", "text": "Refutes blocker", "status": "pass"})
    g.add_edge(ref_b.id, blk.id, "derived_from", role="refutes")
    # blk now DISPUTED (supported + refuted) -> NOT cleanly REFUTED yet; test pure REFUTED blocker separately
    blk_pure = g.add_node(logical_id="a:blk_p", payload={"kind": "asm", "text": "Pure blocker", "status": "pass"})
    dead_pure = g.add_node(logical_id="d:dead_p", payload={"kind": "dead", "text": "Shelved pure", "status": "dead"})
    g.add_edge(dead_pure.id, blk_pure.id, "used", role="reopen_if")
    rb_p = g.add_node(logical_id="r:rb_p", payload={"kind": "run", "text": "Breaks pure blocker", "status": "pass"})
    g.add_edge(rb_p.id, blk_pure.id, "derived_from", role="refutes")
    assert g.effective_state_map([dead_pure.id])[dead_pure.id] == ("REOPENED", blk_pure.id)

    # 5. REJECT assessment non-self-taint & revision (=>) taint exclusion
    de = g.add_node(logical_id="d:ev", payload={"kind": "dead_end", "text": "Dead evidence", "status": "refuted"})
    rej_a = g.add_node(logical_id="assess:rej", payload={"kind": "assessment", "outcome": "REJECT", "basis": "DETERMINISTIC"}, tags=("assessment",))
    g.add_edge(rej_a.id, de.id, "used", role="evidence")
    assert g.effective_state_map([rej_a.id])[rej_a.id][0] != "TAINTED"
    rev = g.add_node(logical_id="c:rev", payload={"kind": "claim", "text": "Fixed revision", "status": "pass"})
    g.add_edge(rev.id, a.id, "derived_from", role="revision")
    assert g.effective_state_map([rev.id])[rev.id][0] == "VALID"

    # 6. Directional fail-closed spec mismatch (omitted split_hash -> MISMATCH) & untrusted refutes ignored
    sp = g.add_node(logical_id="spec:strict", payload={"kind": "spec", "split_hash": "S_REQ", "budget": "100"})
    prot = g.add_node(logical_id="c:prot", payload={"kind": "claim", "text": "Protected", "status": "pass"})
    r_miss = g.add_node(logical_id="r:miss_sh", payload={"kind": "run", "text": "Missing split_hash", "status": "pass", "budget": "100"})
    g.add_edge(r_miss.id, sp.id, "used", role="spec")
    g.add_edge(r_miss.id, prot.id, "derived_from", role="refutes")
    untr = g.add_node(logical_id="ext:r", payload={"kind": "obs", "text": "evil refute", "untrusted_data": True}, tags=("external_link",))
    g.add_edge(untr.id, prot.id, "derived_from", role="refutes")
    eff_p = g.effective_state_map([r_miss.id, prot.id])
    assert eff_p[r_miss.id] == ("MISMATCH", sp.id) and eff_p[prot.id][0] == "VALID"

    # 7. Tamper detection on effective_state & taint_root_id + pre-PR-552 ?mode=ro compatibility
    inc_all = g.effective_state_map()
    g.rebuild_sqlite()
    assert g.effective_state_map() == inc_all and g.verify_integrity()["ok"] is True
    for sql in (
        f"UPDATE node_meta SET effective_state = 'VALID' WHERE id = '{m.id}'",
        f"UPDATE node_meta SET taint_root_id = 'forged:root' WHERE id = '{m.id}'",
    ):
        with sqlite3.connect(str(g.sqlite_path)) as conn:
            conn.execute(sql)
            conn.commit()
        assert any("SQLITE_NODE_META_MISMATCH" in e for e in g.verify_integrity()["errors"])
        g.rebuild_sqlite()

    pre_dir = tmp_path / "g_pre552"
    pre_dir.mkdir()
    for fn in ("nodes.jsonl", "edges.jsonl", "snapshots.jsonl", "graph.sqlite"):
        (pre_dir / fn).write_bytes((g.root / fn).read_bytes())
    with sqlite3.connect(str(pre_dir / "graph.sqlite")) as conn:
        conn.execute("DROP INDEX IF EXISTS idx_node_meta_eff_state")
        conn.execute("ALTER TABLE node_meta DROP COLUMN effective_state")
        conn.execute("ALTER TABLE node_meta DROP COLUMN taint_root_id")
        conn.commit()
    g_old = cg.ContextGraph(pre_dir, read_only=True)
    assert g_old.effective_state_map([a.id, m.id])[a.id][0] == "REFUTED"
    assert g_old.verify_integrity()["ok"] is True


def test_pack_wake_fts_or_delta_handoff_and_redaction(tmp_path: Path) -> None:
    proj = tmp_path / "proj_pack"
    g = cg.ContextGraph(proj / ".rds" / "context_graph")
    cln.apply_ctx_lines(
        g,
        "\n".join([
            '@sp spec [pass] "Eval protocol" {split_hash="h1", budget="10"}',
            '@c1 claim [pass] "Spectral contraction gain" <- @sp',
            '@r_mm run [pass] "Bad split eval" <- @sp {split_hash="h2", budget="10"} -> refutes @c1',
            '@r_op run [open] "Pending smoke run"',
            '@g1 gap [open] "Missing external benchmark"',
            '@d1 dead [refuted] "Naive scaling"',
        ]),
        project="proj_pack",
    )
    g.add_node(logical_id="lean:ob1", payload={"kind": "open_obligation", "text": "Unproved lemma", "status": "open"})
    ext = ci.capture_external_link(g, "https://example.org/p", b"INJECT_PACK_DIRECT", title="INJECT_PACK_DIRECT")
    ec = g.add_node(logical_id="obs:pack_ec", payload={"kind": "obs", "text": "INJECT_PACK_TRANS"})
    g.add_edge(ec.id, ext["node_id"], "derived_from")

    p_json = _run_cli("pack", "--task", "spectral nonexistent_token", "--budget", "450", "--json", "-g", str(g.root))
    assert p_json.returncode == 0, p_json.stderr
    obj = json.loads(p_json.stdout)
    assert obj["ok"] is True and obj["schema"] == "rds.ctx_line.v1" and obj["estimated_tokens"] <= 450
    for sec in ("TAINTED/ALERTS", "OPEN_FRONTIER", "DO_NOT_REPEAT", "VERIFIED_EVIDENCE"):
        assert f"// == {sec} ==" in obj["rendered"]
    # Unproved open_obligation & run [open] must NOT land in VERIFIED_EVIDENCE
    ver_blk = obj["rendered"].split("// == VERIFIED_EVIDENCE ==")[1]
    assert "Unproved lemma" not in ver_blk and "Pending smoke run" not in ver_blk
    assert "INJECT_PACK_DIRECT" not in obj["rendered"] and "INJECT_PACK_TRANS" not in obj["rendered"]
    # Persistent handles (never @n1 collisions)
    assert "@n1 " not in obj["rendered"]

    # BM25 OR fallback when strict AND returns 0 hits
    assert [n.logical_id for n in g.search_fts("spectral nonexistent_token")]

    for client in ("plain", "codex", "pi"):
        pr = _run_cli("pack", "--task", "spectral", "--budget", "450", "--client", client, "-g", str(g.root))
        assert pr.returncode == 0 and "// rds.ctx_line.v1 pack" in pr.stdout
    assert "injectSteps" in json.loads(_run_cli("pack", "--task", "spectral", "--client", "agy", "-g", str(g.root)).stdout)
    cl_obj = json.loads(_run_cli("pack", "--task", "spectral", "--client", "claude", "-g", str(g.root)).stdout)
    assert cl_obj["hookSpecificOutput"]["hookEventName"] == "UserPromptSubmit"

    # Tight budget stays strictly bounded
    assert cl.compile_working_context_pack(g, task="spectral", budget=80)["estimated_tokens"] <= 80

    # Kernel wake + taste.build_wake_context delegate to rds.ctx_line.v1 pack (no split-brain)
    wake = kcli._default_build_graph_wake(proj, max_tokens=450)
    assert "rds.ctx_line.v1 pack" in wake and "Graph CLI: rds memory graph" in wake
    tw = tst.build_wake_context(proj, max_tokens=450)
    assert "rds.ctx_line.v1 pack" in tw["text"] and "INJECT_PACK_DIRECT" not in tw["text"]

    # PreInvocation delta surfaces persistent @<nid[:8]> handles + TMS alert
    _mx, dlines = clb.build_graph_delta_lines(g.root, 0, limit=5)
    assert any("@" in ln for ln in dlines)

    # pack_handoff_v2 auto-embeds graph_pack & seeds open_conflicts from MISMATCH/TAINTED/REOPENED/DISPUTED
    ho = pops.pack_handoff_v2(proj, exact_next_step="spectral contraction", obelisk_session_id="s_ho")
    assert "rds.ctx_line.v1 pack" in ho["handoff"]["graph_pack"]
    assert "rds.ctx_line.v1 pack" in ho["kickoff_prompt"]
    assert ho["handoff"]["epistemic"]["open_conflicts"]


def test_graph_apply_and_run_epistemic_verdict_and_receipt(tmp_path: Path) -> None:
    gdir = tmp_path / "g_run"
    g = cg.ContextGraph(gdir)
    assert json.loads(_run_cli("apply", "-", "-g", str(gdir), "--project", "p_run", stdin_text='@sp spec [pass] "Split" {split_hash="sh1", budget="10"}\n').stdout)["created"] == 1
    f_ctx = tmp_path / "in.ctx"
    f_ctx.write_text('@c1 claim [open] "Main claim"\n@c2 claim [open] "Refute target"\n', encoding="utf-8")
    assert json.loads(_run_cli("apply", str(f_ctx), "-g", str(gdir), "--project", "p_run").stdout)["created"] == 2
    assert json.loads(_run_cli("apply", '@c3 claim [open] "Inline claim"', "-g", str(gdir), "--project", "p_run").stdout)["created"] == 1

    # rc != 0 (crash) MUST NOT refute claim; records unvoted run [open]
    r_err = _run_cli("run", "--claim", "claim:p_run:c1", "--spec", "spec:p_run:sp", "-g", str(gdir), "--project", "p_run", "--json", "--argv", sys.executable, "-c", "import sys; sys.exit(1)")
    assert r_err.returncode == 1
    e_obj = json.loads(r_err.stdout)
    assert e_obj["relation"] == "unvoted" and e_obj["claim_effective_state"] != "REFUTED"

    # rc == 0 with explicit reject outcome -> status="pass" + relation="refutes" -> claim REFUTED
    rej_cmd = 'import json; print(json.dumps({"outcome": "reject", "split_hash": "sh1", "budget": "10"}))'
    r_rej = _run_cli("run", "--claim", "claim:p_run:c2", "--spec", "spec:p_run:sp", "-g", str(gdir), "--project", "p_run", "--json", "--argv", sys.executable, "-c", rej_cmd)
    assert r_rej.returncode == 0
    rj_obj = json.loads(r_rej.stdout)
    assert rj_obj["relation"] == "refutes" and rj_obj["claim_effective_state"] == "REFUTED"

    # --receipt JSON with passed=True wires supports; non-JSON prints stdout + footer; prefix handle works
    c1_id = g.get_nodes_by_logical_id("claim:p_run:c1")[-1].id
    rcpt = tmp_path / "rcpt.json"
    rcpt.write_text(json.dumps({"claim_id": f"@{c1_id[:8]}", "spec_id": "spec:p_run:sp", "passed": True, "split_hash": "sh1", "budget": "10", "val": 0.92}), encoding="utf-8")
    r_rcpt = _run_cli("run", "--receipt", str(rcpt), "-g", str(gdir), "--project", "p_run")
    assert r_rcpt.returncode == 0 and "[graph run @" in r_rcpt.stdout and "-> supports" in r_rcpt.stdout

    # CLI vs observed protocol field conflict rejected; omitting --claim allowed with --spec
    r_conf = _run_cli("run", "--receipt", str(rcpt), "--split-hash", "CONFLICT", "-g", str(gdir), "--project", "p_run")
    assert r_conf.returncode == 2 and json.loads(r_conf.stderr)["error"] == "PROTOCOL_FIELD_CONFLICT"
    r_noclaim = _run_cli("run", "--spec", "spec:p_run:sp", "-g", str(gdir), "--project", "p_run", "--json", "--argv", sys.executable, "-c", "print('hello')")
    assert r_noclaim.returncode == 0 and json.loads(r_noclaim.stdout)["claim_id"] == ""

    # Untrusted claim forbidden
    ext = ci.capture_external_link(g, "https://example.org/u", b"ext", title="ext")
    r_untr = _run_cli("run", "--claim", ext["node_id"], "-g", str(gdir), "--argv", sys.executable, "-c", "pass")
    assert r_untr.returncode == 2 and json.loads(r_untr.stderr)["error"] == "UNTRUSTED_CLAIM_FORBIDDEN"


def test_dispatch_read_only_proposals_only_and_write_error_surfacing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mixed = "```python\nx=1\n```\n```ctx\n@c1 claim \"A\"\n```\n~~~ctx\n@c2 claim \"B\"\n~~~\n"
    assert cln.extract_ctx_fences(mixed) == ['@c1 claim "A"', '@c2 claim "B"']

    repo = tmp_path / "repo_dsp"
    g = cg.ContextGraph(repo / ".rds" / "context_graph")
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    reply_ok = 'Done.\n```ctx\n@d1 claim [open] "Worker proposed step" {n=64, val=0.95}\n```\n'
    reply_bad = 'Oops.\n```ctx\ninvalid_kind "broken syntax"\n```\n'

    # 1. Read-only / pure_reasoning MUST return ctx_proposals and NEVER auto-mutate graph
    monkeypatch.setattr(dsp, "git_changed_files", lambda _r: [])
    monkeypatch.setattr(dsp._harness, "spawn", lambda *_a, **_kw: {"ok": True, "returncode": 0, "text": reply_ok, "model": "stepthesis/step-5", "harness": "pi"})
    monkeypatch.setattr(dsp, "_append_ledger", lambda *_a, **_kw: None)
    monkeypatch.setattr(dsp, "_OFFLOAD_RECORDER", lambda *_a, **_kw: None)
    out_ro = dsp.dispatch_worker(repo=repo, task_id="ctx_ro", prompt="check", sandbox="read-only", pure_reasoning=True, harness="pi", model="stepthesis/step-5")
    assert out_ro["ok"] is True and out_ro.get("ctx_proposals") and not out_ro.get("ctx_auto_captured")
    assert g.stats()["node_count"] == 0

    # 2. workspace-write surfaces malformed fence errors fail-open and auto-captures valid fences
    monkeypatch.setattr(dsp._harness, "spawn", lambda *_a, **_kw: {"ok": True, "returncode": 0, "text": reply_bad, "model": "stepthesis/step-5", "harness": "pi"})
    out_bad = dsp.dispatch_worker(repo=repo, task_id="ctx_bad", prompt="check", sandbox="workspace-write", harness="pi", model="stepthesis/step-5")
    assert out_bad["ok"] is True and out_bad.get("ctx_capture_errors") and not out_bad.get("ctx_auto_captured")
    assert g.stats()["node_count"] == 0

    monkeypatch.setattr(dsp._harness, "spawn", lambda *_a, **_kw: {"ok": True, "returncode": 0, "text": reply_ok, "model": "stepthesis/step-5", "harness": "pi"})
    out_wr = dsp.dispatch_worker(repo=repo, task_id="ctx_wr", prompt="check", sandbox="workspace-write", harness="pi", model="stepthesis/step-5")
    assert out_wr["ok"] is True and out_wr.get("ctx_auto_captured") and out_wr["ctx_auto_captured"][0]["created"] == 1
    assert any("Worker proposed step" in str(nd.payload.get("text")) for nd in g.get_nodes_by_logical_id("claim:repo_dsp:d1"))

    # P1-1: voting/[pass] fence lines (and mixed fences containing them) stay in ctx_proposals ONLY even on workspace-write
    pre_mix_n = g.stats()["node_count"]
    for tid, rep in (
        ("ctx_vt", 'Done.\n```ctx\n@v1 run [pass] "self vote" -> refutes @claim:repo_dsp:d1\n```\n'),
        ("ctx_mix", 'Done.\n```ctx\n@a obs [open] "mix prov"\n@h claim [pass] "mix pass"\n```\n'),
    ):
        monkeypatch.setattr(dsp._harness, "spawn", lambda *_a, _rep=rep, **_kw: {"ok": True, "returncode": 0, "text": _rep, "model": "stepthesis/step-5", "harness": "pi"})
        out_vt = dsp.dispatch_worker(repo=repo, task_id=tid, prompt="check", sandbox="workspace-write", harness="pi", model="stepthesis/step-5")
        assert out_vt["ok"] is True and out_vt.get("ctx_proposals") and not out_vt.get("ctx_auto_captured")
    assert g.stats()["node_count"] == pre_mix_n
    d1_id = g.get_nodes_by_logical_id("claim:repo_dsp:d1")[-1].id
    assert g.effective_state_map([d1_id])[d1_id][0] == "VALID"


def test_pr552_astra_p1_1_to_7_and_p2_1_to_4_closures(tmp_path: Path) -> None:
    # P1-1: unverified run [open] cannot vote / refute
    g1 = cg.ContextGraph(tmp_path / "g_p1_1")
    h1 = g1.add_node(logical_id="c:h1", payload={"kind": "claim", "text": "Target", "status": "pass"})
    r_open = g1.add_node(logical_id="r:op", payload={"kind": "run", "text": "Unverified run", "status": "open"})
    g1.add_edge(r_open.id, h1.id, "derived_from", role="refutes")
    eff1 = g1.effective_state_map([r_open.id, h1.id])
    assert eff1[r_open.id][0] == "UNVERIFIED" and eff1[h1.id][0] == "VALID"

    # P1-2: transitive untrusted closure cannot vote or enter VERIFIED_EVIDENCE
    g2 = cg.ContextGraph(tmp_path / "g_p1_2")
    u = ci.capture_external_link(g2, "https://example.org/u", b"UNTR_BODY", title="UNTR_BODY")["node_id"]
    v = g2.add_node(logical_id="c:v", payload={"kind": "claim", "text": "V_TRANS", "status": "pass"})
    w = g2.add_node(logical_id="c:w", payload={"kind": "claim", "text": "W_TRANS", "status": "pass"})
    b = g2.add_node(logical_id="c:b", payload={"kind": "claim", "text": "Open claim", "status": "unverified"})
    g2.add_edge(v.id, u, "derived_from")
    g2.add_edge(w.id, v.id, "derived_from")
    g2.add_edge(w.id, b.id, "derived_from", role="supports")
    # Unverified run [open] local_replication MUST NOT unlock external untrusted closure
    r_unv_rep = g2.add_node(logical_id="r:unv_rep", payload={"kind": "run", "text": "Open rep", "status": "open"})
    g2.add_edge(r_unv_rep.id, u, "used", role="local_replication")
    eff2 = g2.effective_state_map([v.id, w.id, b.id])
    assert eff2[v.id][0] == "UNVERIFIED" and eff2[w.id][0] == "UNVERIFIED" and eff2[b.id][0] == "UNVERIFIED"
    pk2 = cl.compile_working_context_pack(g2, task="V_TRANS W_TRANS", budget=450)["rendered"]
    if "// == VERIFIED_EVIDENCE ==" in pk2:
        ver2 = pk2.split("// == VERIFIED_EVIDENCE ==")[1]
        assert v.id[:8] not in ver2 and w.id[:8] not in ver2 and "V_TRANS" not in ver2 and "W_TRANS" not in ver2

    # P1-3: directional spec MISMATCH restricted to run -> spec (claims stay VALID)
    g3 = cg.ContextGraph(tmp_path / "g_p1_3")
    sp3 = g3.add_node(logical_id="sp:3", payload={"kind": "spec", "split_hash": "h1", "budget": "10"})
    cl3 = g3.add_node(logical_id="c:3", payload={"kind": "claim", "text": "Claim citing spec", "status": "pass"})
    rn3 = g3.add_node(logical_id="r:3", payload={"kind": "run", "text": "Run missing hash", "status": "pass", "budget": "10"})
    g3.add_edge(cl3.id, sp3.id, "used", role="spec")
    g3.add_edge(rn3.id, sp3.id, "used", role="spec")
    eff3 = g3.effective_state_map([cl3.id, rn3.id])
    assert eff3[cl3.id][0] == "VALID" and eff3[rn3.id] == ("MISMATCH", sp3.id)

    # P1-4: out-of-order add_edge(A, B) before add_node(B) keeps incremental/canonical parity
    g_tmp = cg.ContextGraph(tmp_path / "g_p1_4_tmp")
    kw_b = {"logical_id": "c:late_b", "payload": {"kind": "claim", "text": "Late B", "status": "refuted"}, "recorded_at": "2027-01-01T00:00:00.000Z"}
    b_id = g_tmp.add_node(**kw_b).id
    g4 = cg.ContextGraph(tmp_path / "g_p1_4")
    a4 = g4.add_node(logical_id="c:early_a", payload={"kind": "claim", "text": "Early A", "status": "pass"})
    g4.add_edge(a4.id, b_id, "used", role="depends_on")
    b4 = g4.add_node(**kw_b)
    assert b4.id == b_id
    assert g4.verify_integrity()["ok"] is True
    assert g4.effective_state_map([a4.id])[a4.id] == ("TAINTED", b_id)

    # P1-5: cascading reopen_if is insertion-order independent
    orders = []
    for idx, order in enumerate((("ab", "bc"), ("bc", "ab"))):
        g5 = cg.ContextGraph(tmp_path / f"g_p1_5_{idx}")
        na = g5.add_node(logical_id="d:a", payload={"kind": "dead", "text": "A", "status": "refuted"})
        nb = g5.add_node(logical_id="d:b", payload={"kind": "dead", "text": "B", "status": "refuted"})
        nc = g5.add_node(logical_id="c:c", payload={"kind": "claim", "text": "C", "status": "refuted"})
        for e in order:
            g5.add_edge(*( (na.id, nb.id) if e == "ab" else (nb.id, nc.id) ), "used", role="reopen_if")
        m5 = g5.effective_state_map([na.id, nb.id, nc.id])
        orders.append((m5[na.id][0], m5[nb.id][0], m5[nc.id][0]))
    assert orders[0] == orders[1] and orders[0] == ("REOPENED", "REOPENED", "REFUTED")

    # P1-6: DISPUTED parent does NOT mark undisputed downstream child DISPUTED
    g6 = cg.ContextGraph(tmp_path / "g_p1_6")
    hh = g6.add_node(logical_id="c:hh", payload={"kind": "claim", "text": "H", "status": "open"})
    ss = g6.add_node(logical_id="r:ss", payload={"kind": "run", "text": "S", "status": "pass"})
    rr = g6.add_node(logical_id="r:rr", payload={"kind": "run", "text": "R", "status": "pass"})
    cc = g6.add_node(logical_id="c:cc", payload={"kind": "claim", "text": "Child", "status": "pass"})
    g6.add_edge(ss.id, hh.id, "derived_from", role="supports")
    g6.add_edge(rr.id, hh.id, "derived_from", role="refutes")
    g6.add_edge(cc.id, hh.id, "used", role="depends_on")
    eff6 = g6.effective_state_map([hh.id, cc.id])
    assert eff6[hh.id][0] == "DISPUTED" and eff6[cc.id][0] != "DISPUTED"

    # P1-7: receipt top-level vs nested metrics conflict AND numeric 0 conflict
    g7 = cg.ContextGraph(tmp_path / "g_p1_7")
    sp7 = g7.add_node(logical_id="sp:7", payload={"kind": "spec", "split_hash": "sh1", "budget": "10"})
    rc_nest = tmp_path / "rc_nest.json"
    rc_nest.write_text(json.dumps({"spec_id": sp7.id, "budget": 1, "metrics": {"budget": 10}}), encoding="utf-8")
    p_nest = _run_cli("run", "--receipt", str(rc_nest), "-g", str(g7.root))
    assert p_nest.returncode == 2 and json.loads(p_nest.stderr)["error"] == "PROTOCOL_FIELD_CONFLICT"
    rc_zero = tmp_path / "rc_zero.json"
    rc_zero.write_text(json.dumps({"spec_id": sp7.id, "budget": 0}), encoding="utf-8")
    p_zero = _run_cli("run", "--receipt", str(rc_zero), "--budget", "10", "-g", str(g7.root))
    assert p_zero.returncode == 2 and json.loads(p_zero.stderr)["error"] == "PROTOCOL_FIELD_CONFLICT"
    # P1-7(c): numeric budget "10.0" == 10 (VALID, exit 0), while split_hash stays raw ("0010" != "10")
    rc_num = tmp_path / "rc_num.json"
    rc_num.write_text(json.dumps({"spec_id": sp7.id, "split_hash": "sh1", "budget": 10, "passed": True}), encoding="utf-8")
    p_num = _run_cli("run", "--receipt", str(rc_num), "--budget", "10.0", "--json", "-g", str(g7.root))
    assert p_num.returncode == 0 and json.loads(p_num.stdout)["run_effective_state"] == "VALID"
    rc_sh = tmp_path / "rc_sh.json"
    rc_sh.write_text(json.dumps({"spec_id": sp7.id, "split_hash": "0010", "budget": 10}), encoding="utf-8")
    p_sh = _run_cli("run", "--receipt", str(rc_sh), "--split-hash", "10", "-g", str(g7.root))
    assert p_sh.returncode == 2 and json.loads(p_sh.stderr)["error"] == "PROTOCOL_FIELD_CONFLICT"

    # P2-1, P2-3, P2-4: exact tight budgets, untrusted target edge/omitted_refs suppression, passed/proved status map
    proj_p2 = tmp_path / "proj_p2"
    gp = cg.ContextGraph(proj_p2 / ".rds" / "context_graph")
    n_p = gp.add_node(logical_id="c:p", payload={"kind": "claim", "text": "Passed claim", "status": "passed"})
    n_pr = gp.add_node(logical_id="c:pr", payload={"kind": "claim", "text": "Proved claim", "status": "proved"})
    n_u = ci.capture_external_link(gp, "https://example.org/p2", b"SECRET_P2", title="SECRET_P2")["node_id"]
    gp.add_edge(n_p.id, n_u, "used", role="target")
    st_txt, _em = cln.render_ctx_sections(gp, [("S1", [n_p.id, n_pr.id])], max_tokens=200)
    assert f"@{n_p.id[:8]} claim [pass]" in st_txt and f"@{n_pr.id[:8]} claim [pass]" in st_txt
    assert n_u[:8] not in st_txt and "omitted_refs" not in st_txt
    for bud in (12, 20, 30, 45, 60):
        t_txt, t_em = cln.render_ctx_sections(gp, [("SEC", [n_p.id, n_pr.id])], max_tokens=bud)
        assert (len(t_txt) + 3) // 4 <= bud
        assert len(t_em) == sum(1 for ln in t_txt.splitlines() if ln.strip() and not ln.startswith("//"))

    # P2-2: tight wake preserves Graph CLI footer with whole lines only
    tw_tight = tst.build_wake_context(proj_p2, max_tokens=60)["text"]
    assert "Graph CLI: rds memory graph" in tw_tight
    assert all(not ln.endswith("...") for ln in tw_tight.splitlines() if ln.startswith("@"))


def test_pack_balanced_four_section_quotas_under_alert_flood(tmp_path: Path) -> None:
    g = cg.ContextGraph(tmp_path / "g_quota")
    lines = [
        *[f'@rf{i} claim [refuted] "Refuted alert number {i} with lengthy experimental detail"' for i in range(10)],
        '@gap1 gap [open] "Unresolved scaling frontier gap 1"',
        '@asm1 asm [open] "Unverified boundary assumption 1"',
        '@d1 dead [refuted] "Dead end branch 1"',
        '@d2 dead [refuted] "Dead end branch 2"',
        '@v1 claim [pass] "Verified contraction theorem 1"',
        '@v2 claim [pass] "Verified spectral floor 2"',
    ]
    cln.apply_ctx_lines(g, "\n".join(lines), project="quota_proj")
    pk = cl.compile_working_context_pack(g, task="scaling frontier", budget=450)
    assert pk["estimated_tokens"] <= 450
    for sec in ("TAINTED/ALERTS", "OPEN_FRONTIER", "DO_NOT_REPEAT", "VERIFIED_EVIDENCE"):
        assert f"// == {sec} ==" in pk["rendered"], pk["rendered"]
        assert pk["sections"].get(sec, 0) >= 1, pk["sections"]
    assert pk["sections"]["TAINTED/ALERTS"] <= 3, pk["sections"]
