"""0-token positive & negative mutation suite for RDS v9.1.0 (3-state run FSM, belief evolution, 4-col handoff, status scan)."""

from __future__ import annotations

import ast
import concurrent.futures
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
SCRIPTS = ROOT / "scripts"
GATE_SCRIPTS = ROOT / "skills" / "research-gate" / "scripts"
for _p in (SCRIPTS, GATE_SCRIPTS):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from rds.solve import belief as be  # noqa: E402  # noqa: E402
import program  # noqa: E402
from rds.kernel import status as rds_status  # noqa: E402  # noqa: E402


def _py_exec_cmd(script_path: Path) -> str:
    return f'"{sys.executable}" -E -s -X utf8 -B "{script_path}"'


def _run_rds(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    return subprocess.run(
        [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(SCRIPTS / "rds_cli.py"), *args],
        cwd=str(cwd or ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=30,
        check=False,
    )


def _make_project(tmp_path: Path) -> tuple[Path, Path, Path]:
    proj = tmp_path / "proj"
    (proj / ".rds").mkdir(parents=True)
    (proj / "eval").mkdir()
    eval_file = proj / "eval" / "metric.py"
    eval_file.write_text("def score(x):\n    return float(x)\n", encoding="utf-8")
    (proj / "GOAL.md").write_text("# Goal\nAchieve >= 0.90 accuracy on benchmark.\n", encoding="utf-8")
    (proj / "STATUS.md").write_text("# Status\nActive v9.1.0 test workspace.\n", encoding="utf-8")
    leases = proj / ".rds" / "run_leases.json"
    return proj, eval_file, leases


def _base_seal_kwargs(eval_file: Path, proj: Path, **extra) -> dict:
    return {
        "proposition": "P1",
        "pass_line": "acc >= 0.90",
        "falsify_line": "acc < 0.80",
        "eval_files": [eval_file],
        "repo_root": proj,
        **extra,
    }


# ---------------------------------------------------------------------------
# 1. run_fsm: 3-state crash-safe experiment runtime receipt FSM
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 2. belief_evolution: non-destructive edges & 4-column anti-fossilization
# ---------------------------------------------------------------------------


def _write_program(path: Path, propositions: list[dict]) -> Path:
    data = {
        "schema": "rds-program/v1",
        "goal": "Lift benchmark accuracy >= 0.90",
        "propositions": propositions,
    }
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return path


def test_belief_evolution_non_destructive_replaces_and_program_compat(tmp_path: Path) -> None:
    for rname, acc in (("r0", 0.85), ("r1", 0.91), ("r2", 0.92)):
        (tmp_path / "runs" / rname).mkdir(parents=True)
        (tmp_path / "runs" / rname / "RESULTS.json").write_text(json.dumps({"acc": acc}) + "\n", encoding="utf-8")
    prog_path = _write_program(
        tmp_path / "program.json",
        [
            {"id": "P1", "claim": "Baseline attention suffices", "status": "confirmed", "evidence": ["runs/r0/RESULTS.json"]},
            {"id": "P2", "claim": "Damped recurrence beats baseline", "status": "open", "evidence": []},
        ],
    )

    res = be.evolve_proposition(
        prog_path,
        "P2",
        "P1",
        "replaces",
        evidence=["runs/r1/RESULTS.json", "runs/r2/RESULTS.json"],
        note="Two independent 3-seed replications supersede P1",
    )
    assert res["ok"] is True and res["downgraded"] is False and res["superseded_target"] is True
    assert res["edge"]["relation"] == "replaces" and res["edge"]["evidence_sources"] == 2

    saved = json.loads(prog_path.read_text(encoding="utf-8"))
    by_id = {p["id"]: p for p in saved["propositions"]}
    assert "P1" in by_id and by_id["P1"]["evidence"] == ["runs/r0/RESULTS.json"]
    assert by_id["P1"]["superseded_by"] == "P2" and by_id["P1"]["superseded_at"]
    assert len(saved["belief_edges"]) == 1

    # 100% backward compatible with program.check_program and rollup_propositions
    chk = program.check_program(prog_path, root=tmp_path)
    assert chk["ok"] is True, chk
    roll = program.rollup_propositions(program.load(prog_path))
    assert roll["counts"]["confirmed"] == 1


def test_belief_evolution_disputed_replace_anti_poisoning_and_concurrency(tmp_path: Path) -> None:
    for rname in ("r1", "r2", "r3"):
        (tmp_path / "runs" / rname).mkdir(parents=True)
        (tmp_path / "runs" / rname / "RESULTS.json").write_text('{"acc": 0.70}\n', encoding="utf-8")
    # Hardlink alias to r1/RESULTS.json (must deduplicate to 1 source by inode!)
    r1_alias = tmp_path / "runs" / "r1" / "RESULTS_alias.json"
    os.link(tmp_path / "runs" / "r1" / "RESULTS.json", r1_alias)

    prog_path = _write_program(
        tmp_path / "program.json",
        [
            {"id": "P1", "claim": "Confirmed baseline", "status": "confirmed", "evidence": ["runs/r0/RESULTS.json"]},
            {"id": "P2", "claim": "Challenger A", "status": "open", "evidence": []},
            {"id": "P3", "claim": "Unrelated prop", "status": "open", "evidence": []},
        ],
    )

    # (a) 1 distinct source (same file at two line numbers) -> auto-downgrade to challenges
    r_one = be.evolve_proposition(
        prog_path, "P2", "P1", "replaces", evidence=["runs/r1/RESULTS.json:10", "runs/r1/RESULTS.json:25"]
    )
    assert r_one["ok"] is True and r_one["downgraded"] is True and r_one["superseded_target"] is False
    assert r_one["edge"]["relation"] == "challenges" and r_one["edge"]["evidence_sources"] == 1

    # (b) H-04 regression: nonexistent fake files & hardlink aliases MUST NOT spoof 2 independent sources
    r_fake = be.evolve_proposition(prog_path, "P2", "P1", "replaces", evidence=["missing_a.json", "missing_b.json"])
    assert r_fake["ok"] is True and r_fake["downgraded"] is True and r_fake["edge"]["evidence_sources"] == 0
    r_hl = be.evolve_proposition(
        prog_path, "P2", "P1", "replaces", evidence=["runs/r1/RESULTS.json", "runs/r1/RESULTS_alias.json"]
    )
    assert r_hl["ok"] is True and r_hl["downgraded"] is True and r_hl["edge"]["evidence_sources"] == 1

    # (c) 2 real sources + degraded=True / unmatched_stabilizers=True -> auto-downgrade
    r_deg = be.evolve_proposition(
        prog_path, "P2", "P1", "replaces", evidence=["runs/r1/RESULTS.json", "runs/r2/RESULTS.json"], degraded=True
    )
    assert r_deg["ok"] is True and r_deg["downgraded"] is True and "degraded_run" in r_deg["downgrade_reason"]
    r_unst = be.evolve_proposition(
        prog_path, "P2", "P1", "replaces", evidence=["runs/r1/RESULTS.json", "runs/r2/RESULTS.json"], unmatched_stabilizers=True
    )
    assert r_unst["ok"] is True and r_unst["downgraded"] is True and "unmatched_stabilizers" in r_unst["downgrade_reason"]

    # (d) H-04 regression: unbound or wrong-target falsification_receipt rejected (downgrades to challenges)
    cal_unbound = tmp_path / "cal_unbound.json"
    cal_unbound.write_text(json.dumps({"ok": True, "status": "falsified"}), encoding="utf-8")
    r_unb = be.evolve_proposition(
        prog_path, "P2", "P1", "replaces", evidence=["runs/r3/RESULTS.json"], falsification_receipt=cal_unbound
    )
    assert r_unb["ok"] is True and r_unb["downgraded"] is True and "unbound" in r_unb["downgrade_reason"]

    cal_wrong = tmp_path / "cal_wrong.json"
    cal_wrong.write_text(json.dumps({"ok": True, "status": "falsified", "proposition": "P3"}), encoding="utf-8")
    r_wrg = be.evolve_proposition(
        prog_path, "P2", "P1", "replaces", evidence=["runs/r3/RESULTS.json"], falsification_receipt=cal_wrong
    )
    assert r_wrg["ok"] is True and r_wrg["downgraded"] is True

    # Confirm P1 was NEVER superseded by any downgraded edge
    p1 = next(p for p in json.loads(prog_path.read_text(encoding="utf-8"))["propositions"] if p["id"] == "P1")
    assert "superseded_by" not in p1

    # (e) M-09 regression: non-existent from_id -> Exit-1 UNKNOWN_SOURCE_PROPOSITION
    bad_src = be.evolve_proposition(prog_path, "P999", "P1", "challenges", evidence=["runs/r1/RESULTS.json"])
    assert bad_src["ok"] is False and bad_src["code"] == "UNKNOWN_SOURCE_PROPOSITION"

    # (f) Missing raw evidence pointer for replaces / confirms / challenges -> MISSING_EVIDENCE_POINTER
    for rel in ("replaces", "confirms", "challenges"):
        bad = be.evolve_proposition(prog_path, "P2", "P1", rel, evidence=["trust me bro, no file or url here"])
        assert bad["ok"] is False and bad["code"] == "MISSING_EVIDENCE_POINTER"

    # (g) 1 source + properly target-bound verified falsification receipt -> allowed to supersede
    cal_ok = tmp_path / "cal_p1.json"
    cal_ok.write_text(json.dumps({"ok": True, "status": "falsified", "proposition": "P1"}), encoding="utf-8")
    r_ok = be.evolve_proposition(
        prog_path, "P2", "P1", "replaces", evidence=["runs/r3/RESULTS.json"], falsification_receipt=cal_ok
    )
    assert r_ok["ok"] is True and r_ok["downgraded"] is False and r_ok["superseded_target"] is True

    # (h) H-05 + M-1 regression: hardlinked program.json rejected; concurrent writes lose 0 edges and 0 dup BE-XXXX
    prog_hl = _write_program(
        tmp_path / "program_hl.json",
        [{"id": "P1", "claim": "Base", "status": "open"}, {"id": "P2", "claim": "Obs", "status": "open"}],
    )
    os.link(prog_hl, tmp_path / "program_hl_alias.json")
    r_hl_prog = be.evolve_proposition(prog_hl, "P2", "P1", "supplements", note="hardlink-blocked")
    assert r_hl_prog["ok"] is False and r_hl_prog["code"] == "INVALID_PROGRAM"

    prog_conc = _write_program(
        tmp_path / "program_conc.json",
        [{"id": "P1", "claim": "Base", "status": "open"}, {"id": "P2", "claim": "Obs", "status": "open"}],
    )
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        futs = [
            pool.submit(be.evolve_proposition, prog_conc, "P2", "P1", "supplements", note=f"w{i}")
            for i in range(6)
        ]
        results = [f.result() for f in futs]
    assert all(r["ok"] for r in results)
    edges = json.loads(prog_conc.read_text(encoding="utf-8"))["belief_edges"]
    assert len(edges) == 6 and len({e["id"] for e in edges}) == 6


def test_belief_evolution_handoff_valid_and_negative_mutations(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    (proj / "runs" / "r1").mkdir(parents=True)
    (proj / "runs" / "r2").mkdir(parents=True)
    (proj / "src").mkdir()
    (proj / "runs" / "r1" / "RESULTS.json").write_text('{"acc": 0.91}\n', encoding="utf-8")
    (proj / "runs" / "r2" / "RESULTS.json").write_text('{"acc": 0.93}\n', encoding="utf-8")
    (proj / "src" / "model.py").write_text("x = 1\n", encoding="utf-8")
    (proj / "result.py").write_text("decoy = True\n", encoding="utf-8")
    (proj / "fake_dir.json").mkdir()
    outside = tmp_path / "outside.json"
    outside.write_text('{"leak": true}\n', encoding="utf-8")

    # Positive: valid 4-column Markdown (via template renderer) + JSON
    md_good = be.render_handoff_template(
        verified_facts=["Validation acc=0.91 vs 0.85 baseline (runs/r1/RESULTS.json)", "LOCKED DESIGN: residual norm (src/model.py:1)"],
        agent_inferences=["Cosine warmup likely stabilizes OOD generalization"],
        open_conflicts=["Seed 3 variance still high vs seed 1"],
        unverified_criteria=["Held-out OOD split not yet run"],
        next_step="Run 3-seed OOD eval",
    )
    chk_md = be.check_handoff_fossilization(md_good, root=proj)
    assert chk_md["ok"] is True and chk_md["defects"] == []
    assert any("OPEN_CONFLICT:" in a for a in chk_md["advisories"])

    js_good = be.render_handoff_template(
        verified_facts=["Accuracy lifted to 0.91 (runs/r1/RESULTS.json)", "Prior art checked (arxiv:2501.01234)"],
        agent_inferences=["Batch size 64 may reduce noise"],
        open_conflicts=[],
        unverified_criteria=["FP32 parity pending"],
        as_json=True,
    )
    chk_js = be.check_handoff_fossilization(js_good, root=proj)
    assert chk_js["ok"] is True and chk_js["defects"] == []

    # Negative 1: ungrounded verified_facts -> UNGROUNDED_VERIFIED_FACT
    bad_ungrounded = {"verified_facts": ["Model converges faster with cosine schedule"], "agent_inferences": [], "open_conflicts": [], "unverified_criteria": []}
    r1 = be.check_handoff_fossilization(bad_ungrounded, root=proj)
    assert r1["ok"] is False and "UNGROUNDED_VERIFIED_FACT" in r1["defect_codes"]

    # Negative 2: dangling file path, directory spoofing, ../outside traversal, and Unicode basename spoofing (H-06)
    for bad_fact in (
        "Acc reached 0.95 (runs/nonexistent/RESULTS.json)",
        "Dir spoof (fake_dir.json)",
        "Traversal spoof (../outside.json)",
        r"Unicode basename spoof (C:\实验结果\真实证据\result.py)",
    ):
        r_d = be.check_handoff_fossilization(
            {"verified_facts": [bad_fact], "agent_inferences": [], "open_conflicts": [], "unverified_criteria": []},
            root=proj,
        )
        assert r_d["ok"] is False and "DANGLING_EVIDENCE_POINTER" in r_d["defect_codes"], (bad_fact, r_d)

    # Negative 3: H-07 regression — missing 3 of 4 sections MUST fail with MISSING_HANDOFF_SECTIONS
    r_incomplete = be.check_handoff_fossilization("## Verified Facts\n- Fact (runs/r1/RESULTS.json)\n", root=proj)
    assert r_incomplete["ok"] is False and "MISSING_HANDOFF_SECTIONS" in r_incomplete["defect_codes"]

    # Negative 4: previous.agent_inferences copied into current.verified_facts without new evidence -> INFERENCE_FOSSILIZED
    prev_h = {
        "verified_facts": ["Initial run completed (runs/r1/RESULTS.json)"],
        "agent_inferences": ["Cosine warmup stabilizes OOD generalization"],
        "open_conflicts": [],
        "unverified_criteria": [],
    }
    cur_fossil = {
        "verified_facts": ["Cosine warmup stabilizes OOD generalization (runs/r1/RESULTS.json)"],
        "agent_inferences": [],
        "open_conflicts": [],
        "unverified_criteria": [],
    }
    r3 = be.check_handoff_fossilization(cur_fossil, previous=prev_h, root=proj)
    assert r3["ok"] is False and "INFERENCE_FOSSILIZED" in r3["defect_codes"]

    # Positive control 1 (M-03 + M-3 regression): opposite-polarity & predicate-level inversions are NOT fossilization
    cur_refuted = {
        "verified_facts": ["Cosine warmup does not stabilize OOD generalization (runs/r1/RESULTS.json)"],
        "agent_inferences": [],
        "open_conflicts": [],
        "unverified_criteria": [],
    }
    r3_ref = be.check_handoff_fossilization(cur_refuted, previous=prev_h, root=proj)
    assert r3_ref["ok"] is True and "INFERENCE_FOSSILIZED" not in r3_ref["defect_codes"]

    prev_fail = {
        "verified_facts": ["Baseline run completed (runs/r1/RESULTS.json)"],
        "agent_inferences": ["Method fails on held-out eval split", "该方法在验证集上失败"],
        "open_conflicts": [],
        "unverified_criteria": [],
    }
    cur_not_fail = {
        "verified_facts": [
            "Method does not fail on held-out eval split (runs/r1/RESULTS.json)",
            "该方法在验证集上没有失败 (runs/r1/RESULTS.json)",
        ],
        "agent_inferences": [],
        "open_conflicts": [],
        "unverified_criteria": [],
    }
    r3_pred = be.check_handoff_fossilization(cur_not_fail, previous=prev_fail, root=proj)
    assert r3_pred["ok"] is True and "INFERENCE_FOSSILIZED" not in r3_pred["defect_codes"]

    # Negative M-3 control: same-polarity copy of failure inference STILL caught as INFERENCE_FOSSILIZED
    cur_same_fail = {
        "verified_facts": ["Method fails on held-out eval split (runs/r1/RESULTS.json)"],
        "agent_inferences": [],
        "open_conflicts": [],
        "unverified_criteria": [],
    }
    r3_same = be.check_handoff_fossilization(cur_same_fail, previous=prev_fail, root=proj)
    assert r3_same["ok"] is False and "INFERENCE_FOSSILIZED" in r3_same["defect_codes"]

    # Positive control 2: promoting the SAME inference WITH a genuinely new existing evidence file passes
    cur_promoted = {
        "verified_facts": ["Cosine warmup stabilizes OOD generalization (runs/r2/RESULTS.json)"],
        "agent_inferences": [],
        "open_conflicts": [],
        "unverified_criteria": [],
    }
    r3_ok = be.check_handoff_fossilization(cur_promoted, previous=prev_h, root=proj)
    assert r3_ok["ok"] is True and r3_ok["defects"] == []

    # Negative 5: ungrounded LOCKED DESIGN -> UNGROUNDED_LOCKED_CLAIM
    bad_locked = {"verified_facts": ["LOCKED DESIGN: keep 4-layer encoder"], "agent_inferences": [], "open_conflicts": [], "unverified_criteria": []}
    r4 = be.check_handoff_fossilization(bad_locked, root=proj)
    assert r4["ok"] is False and "UNGROUNDED_LOCKED_CLAIM" in r4["defect_codes"]


def test_belief_evolution_cli_dispatch_via_rds_program(tmp_path: Path) -> None:
    (tmp_path / "runs" / "r1").mkdir(parents=True)
    (tmp_path / "runs" / "r1" / "RESULTS.json").write_text('{"acc": 0.91}\n', encoding="utf-8")
    prog_path = _write_program(
        tmp_path / "program.json",
        [
            {"id": "P1", "claim": "Old claim", "status": "confirmed", "evidence": ["runs/r0/RESULTS.json"]},
            {"id": "P2", "claim": "New claim", "status": "open", "evidence": []},
        ],
    )

    p_ev = _run_rds(
        "program", "evolve", str(prog_path),
        "--from-id", "P2", "--to-id", "P1", "--relation", "replaces",
        "--evidence", "runs/r1/RESULTS.json", "--root", str(tmp_path), "--json",
    )
    assert p_ev.returncode == 0, p_ev.stderr or p_ev.stdout
    ev_out = json.loads(p_ev.stdout)
    assert ev_out["ok"] is True and ev_out["downgraded"] is True and ev_out["edge"]["relation"] == "challenges"

    # CLI handoff-check: valid passes (and surfaces active challenge advisory from program.json); invalid fails Exit-1
    good_md = tmp_path / "handoff_ok.md"
    good_md.write_text(
        be.render_handoff_template(verified_facts=["Verified acc=0.91 (runs/r1/RESULTS.json)"]),
        encoding="utf-8",
    )
    p_ok = _run_rds("program", "handoff-check", str(good_md), "--root", str(tmp_path), "--program", str(prog_path), "--json")
    assert p_ok.returncode == 0, p_ok.stderr or p_ok.stdout
    ok_out = json.loads(p_ok.stdout)
    assert ok_out["ok"] is True and any("ACTIVE_CHALLENGE: P2 challenges P1" in a for a in ok_out["advisories"])

    bad_md = tmp_path / "handoff_bad.md"
    bad_md.write_text("## Verified Facts\n- LOCKED DESIGN: no pointer here\n", encoding="utf-8")
    p_bad = _run_rds("program", "handoff-check", str(bad_md), "--root", str(tmp_path), "--json")
    assert p_bad.returncode == 1
    bad_out = json.loads(p_bad.stdout)
    assert "UNGROUNDED_VERIFIED_FACT" in bad_out["defect_codes"]
    assert "UNGROUNDED_LOCKED_CLAIM" in bad_out["defect_codes"]
    assert "MISSING_HANDOFF_SECTIONS" in bad_out["defect_codes"]


# ---------------------------------------------------------------------------
# 3. rds_status: bounded run_state scan & <= 300B --ai --brief
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 4. Charter caps, Python 3.11 syntax, version bump, and zero privacy leaks
# ---------------------------------------------------------------------------


def test_v910_charter_caps_py311_and_zero_privacy_leaks() -> None:
    doc_line_caps = {
        "skills/research-gate/SKILL.md": 30,
        "AGENTS.md": 60,
        "commands/handoff.md": 30,
    }
    for rel, cap in doc_line_caps.items():
        txt = (ROOT / rel).read_text(encoding="utf-8-sig")
        n_lines = len(txt.splitlines())
        assert n_lines <= cap, f"{rel} has {n_lines}L > {cap}L cap"

    # commands/handoff.md <= 1800B CRLF
    handoff_txt = (ROOT / "commands" / "handoff.md").read_text(encoding="utf-8-sig")
    handoff_crlf = len(handoff_txt.replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-8"))
    assert handoff_crlf <= 1800, f"commands/handoff.md CRLF bytes {handoff_crlf} > 1800"

    # Python 3.11 syntax: zero backslashes inside f-string expressions
    py_targets = (
        "rds/solve/belief.py",
        "skills/research-gate/scripts/program.py",
        "rds/kernel/status.py",
    )
    for rel in py_targets:
        src = (ROOT / rel).read_text(encoding="utf-8-sig")
        tree = ast.parse(src, filename=rel)
        if sys.version_info >= (3, 12):
            for node in ast.walk(tree):
                if isinstance(node, ast.JoinedStr):
                    for val in node.values:
                        if isinstance(val, ast.FormattedValue):
                            seg = ast.get_source_segment(src, val) or ""
                            assert "\\" not in seg, f"Py3.11 f-string backslash in {rel}:{val.lineno}: {seg}"

    # Zero private model codenames or local user home paths across v9.1.0 files
    leak_pats = (
        re.compile(r"[A-Za-z]:\\Users\\[^\\\s]+", re.I),
        re.compile(r"/(?:Users|home)/[A-Za-z0-9._-]+/"),
        re.compile(r"\b(?:gpt-6\.[0-9]|claude-4\.[0-9]|gemini-3)\b", re.I),
    )
    audit_files = (
        *py_targets,
        "skills/research-gate/SKILL.md",
        "skills/research-gate/references/handoff-archive.md",
        "AGENTS.md",
        "CHARTER.md",
        "commands/handoff.md",
    )
    for rel in audit_files:
        txt = (ROOT / rel).read_text(encoding="utf-8-sig")
        for pat in leak_pats:
            m = pat.search(txt)
            assert m is None, f"Privacy/codename leak in {rel}: {m.group(0)!r}"

    # Version parity enforced centrally by tests/contracts/v8/test_v8_version_parity.py
