"""Positive & negative mutation tests for RDS v8 formal checks, program/shortcut/knowledge, dispatch, and pi_flow."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (str(ROOT / "skills" / "research-gate" / "scripts"), str(ROOT / "scripts"), str(ROOT / "extras" / "ops")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import accept_worker_deliverable as awd  # noqa: E402
import data_shortcut_probe  # noqa: E402
import dispatch_gpt  # noqa: E402
import formal_check  # noqa: E402
import knowledge  # noqa: E402
import pi_flow  # noqa: E402
import program  # noqa: E402
import rds_status  # noqa: E402
import sessions  # noqa: E402
import symbolic_checks  # noqa: E402
import torch_guard  # noqa: E402


def test_symbolic_lean_scanner_ignores_comments_and_catches_real_bypass(tmp_path):
    clean = tmp_path / "clean.lean"
    clean.write_text(
        '-- sorry in line comment\n'
        '/- nested /- sorry axiom native_decide -/ still comment -/\n'
        'def msg : String := "sorry admit axiom"\n'
        'theorem ok : True := trivial\n',
        encoding="utf-8",
    )
    assert symbolic_checks.scan_lean_file(clean) == []

    dirty = tmp_path / "dirty.lean"
    dirty.write_text("axiom fake : False\ntheorem bad : True := by sorry\n", encoding="utf-8")
    hits = symbolic_checks.scan_lean_file(dirty)
    assert {h["token"] for h in hits} == {"axiom", "sorry"}

    # solve mode warns on sorry but still blocks axiom; paper mode blocks both
    solve_rep = formal_check.run_formal_gate(mode="solve", lean_files=[dirty])
    assert solve_rep["ok"] is False and any("axiom" in e for e in solve_rep["errors"])

    sorry_only = tmp_path / "sorry_only.lean"
    sorry_only.write_text("theorem wip : True := by sorry\n", encoding="utf-8")
    assert formal_check.run_formal_gate(mode="solve", lean_files=[sorry_only])["ok"] is True
    assert formal_check.run_formal_gate(mode="paper", lean_files=[sorry_only])["ok"] is False


def test_torch_guard_parity_anti_zero_causal_blindness_and_zero_residual():
    torch = pytest.importorskip("torch")
    x = torch.randn(4, 8)
    ref = lambda t: t * 2.0 + 1.0
    cand_ok = lambda t: (t + 0.5) * 2.0
    cand_bad = lambda t: t * 2.1 + 1.0
    zero_fn = lambda t: t * 0.0

    assert torch_guard.check_parity(ref, cand_ok, (x,))["ok"] is True
    assert torch_guard.check_parity(ref, cand_bad, (x,))["ok"] is False
    # Anti-zero guard rejects degenerate all-zero outputs (X-010)
    z_res = torch_guard.check_parity(zero_fn, zero_fn, (x,), check_backward=False)
    assert z_res["ok"] is False and any("near-zero" in e for e in z_res["errors"])

    # Causal blindness: causal prefix passes, future-leaking conv fails
    s = torch.randn(2, 4)
    a = torch.randn(2, 5, 3)
    causal_fn = lambda st, act: torch.cumsum(act, dim=1)
    leaky_fn = lambda st, act: act + torch.roll(act, shifts=-1, dims=1)
    assert torch_guard.check_causal_blindness(causal_fn, s, a)["ok"] is True
    assert torch_guard.check_causal_blindness(leaky_fn, s, a)["ok"] is False

    # Zero-residual fixed point: g(c, e) - g(c, 0) passes, raw g(c, e) with bias fails
    c = torch.randn(3, 4)
    good_step = lambda ctx, err: torch.tanh(ctx + err) - torch.tanh(ctx)
    bad_step = lambda ctx, err: torch.tanh(ctx + err) + 0.5
    assert torch_guard.check_zero_residual_fixed_point(good_step, c)["ok"] is True
    assert torch_guard.check_zero_residual_fixed_point(bad_step, c)["ok"] is False


def test_program_dag_handoff_tamper_shortcut_stall_and_knowledge(tmp_path):
    prog = tmp_path / "program.json"
    prog.write_text(json.dumps({
        "north_star": "Minimize rollout error",
        "propositions": [
            {"id": "P1", "title": "Base", "status": "proved", "evidence": ["card/001"]},
            {"id": "P2", "title": "Next", "status": "active", "depends_on": ["P1"]},
        ],
    }), encoding="utf-8")
    assert program.check_program(prog)["ok"] is True

    # Cycle mutation must fail
    prog.write_text(json.dumps({
        "north_star": "Cycle",
        "propositions": [
            {"id": "A", "status": "active", "depends_on": ["B"]},
            {"id": "B", "status": "active", "depends_on": ["A"]},
        ],
    }), encoding="utf-8")
    assert any("cycle" in e for e in program.check_program(prog)["errors"])

    # SHA-256 handoff freeze & tamper detection
    art = tmp_path / "results.json"
    art.write_text('{"mse": 0.09}\n', encoding="utf-8")
    plan = tmp_path / "PLAN.json"
    plan.write_text(json.dumps({"files": ["results.json"]}), encoding="utf-8")
    frozen = tmp_path / "PLAN.frozen.json"
    assert program.freeze_handoff(plan, frozen)["ok"] is True
    assert program.verify_handoff(frozen)["ok"] is True
    art.write_text('{"mse": 0.01}\n', encoding="utf-8")  # tamper!
    assert program.verify_handoff(frozen)["ok"] is False

    # Tuning stall detection
    rows = [{"id": f"r{i}", "family": "ours", "metric": 0.800 + i * 0.0005} for i in range(4)]
    assert data_shortcut_probe.check_stall_history(rows)["flagged"] is True

    # Knowledge registry check/add/search
    kfile = tmp_path / "kb.jsonl"
    e1 = knowledge.add_entry(kfile, kind="dead_end", statement="Linear kernel fails on nonlinear rollout", scope="wm", evidence=["card/001"])
    assert e1["id"] == "K-001"
    assert knowledge.check(knowledge.load(kfile)) == []
    assert len(knowledge.search([kfile], "nonlinear rollout")) == 1


def test_sessions_status_dispatch_and_pi_flow_inject_taste(tmp_path):
    # Parallel session scope conflict detection
    assert sessions.claim(tmp_path, "s1", scopes=["src/a.py"], gpu="gpu0")["ok"] is True
    conflict = sessions.claim(tmp_path, "s2", scopes=["src/a.py"], gpu="gpu0")
    assert conflict["ok"] is False and len(conflict["conflicts"]) == 2
    assert sessions.release(tmp_path, "s1")["released"] is True

    # 3-file surface status pulse
    (tmp_path / "GOAL.md").write_text("Beat 0-step baseline by >=10%.\n", encoding="utf-8")
    (tmp_path / "BELIEFS.md").write_text("- 当前主攻：检验零残差对消\n", encoding="utf-8")
    st = rds_status.collect_status(tmp_path)
    assert "零残差对消" in st["surface"]["beliefs"]

    # Dispatch worker & pi_flow both inject primary-source Scientific Taste into prompts
    captured_prompts: list[str] = []

    def fake_pi_runner(cmd, **kw):
        captured_prompts.append(kw.get("input") or " ".join(str(c) for c in cmd))
        ev = json.dumps({"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": "Audit finding: checked."}]}})
        return subprocess.CompletedProcess(cmd, 0, stdout=ev + "\n", stderr="")

    target = tmp_path / "mod.py"
    target.write_text("def f(x): return x\n", encoding="utf-8")
    res = pi_flow.flow_map([target], prompt="Audit mod.py", out_dir=tmp_path / "map_out", runner=fake_pi_runner)
    assert res["ok"] is True
    assert any("David Hilbert" in p or "Feynman" in p for p in captured_prompts)
