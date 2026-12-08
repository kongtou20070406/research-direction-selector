"""Positive and negative unit tests for pi_flow.py (falsify, verify, panel, map, install-pi, resume)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
OPS_DIR = REPO_ROOT / "extras" / "ops"
SCRIPTS_DIR = REPO_ROOT / "scripts"
for _p in (OPS_DIR, SCRIPTS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import pi_flow  # noqa: E402
import rds_cli  # noqa: E402
import rds_profile  # noqa: E402


def _make_pi_jsonl(text: str, *, model: str = "demo-model", tool_calls: int = 1, stop_reason: str = "end") -> str:
    events = [
        {"type": "session", "version": 3, "id": "s1"},
        {"type": "agent_start"},
    ]
    for i in range(tool_calls):
        events.append({"type": "tool_execution_start", "toolName": "read", "toolCallId": f"tc_{i}"})
    events.append({
        "type": "message_end",
        "message": {
            "role": "assistant",
            "provider": "demo",
            "model": model,
            "stopReason": stop_reason,
            "usage": {"input": 100, "output": 50, "cacheRead": 20, "cacheWrite": 0, "totalTokens": 150, "cost": {"total": 0.001}},
            "content": [{"type": "text", "text": text}],
        },
    })
    events.append({"type": "agent_settled", "aborted": False})
    return "\n".join(json.dumps(e, ensure_ascii=False) for e in events) + "\n"


def test_parse_pi_jsonl_and_extract_json():
    raw = _make_pi_jsonl('Here is the JSON:\n```json\n{"verdict": "PASS", "n": 3}\n```', tool_calls=2)
    parsed = pi_flow.parse_pi_jsonl(raw)
    assert parsed["tool_calls"] == 2
    assert parsed["assistant_turns"] == 1
    assert parsed["usage"]["input"] == 100
    obj, err = pi_flow.extract_json_object(parsed["text"])
    assert err == "" and obj == {"verdict": "PASS", "n": 3}

    bad_obj, bad_err = pi_flow.extract_json_object("no json here at all")
    assert bad_obj is None and "no JSON object" in bad_err


def test_falsify_fanout_timeout_isolation_and_resume(tmp_path):
    calls: list[list[str]] = []

    def fake_runner(cmd, **kwargs):
        calls.append(list(cmd))
        prompt = cmd[-1]
        assert kwargs.get("stdin") == subprocess.DEVNULL
        assert "--no-session" in cmd and "--no-context-files" in cmd and "--no-skills" in cmd
        if "rival-hypothesis" in prompt:
            body = json.dumps({"role": "rival-hypothesis", "rival_hypotheses": [{"id": "H1", "statement": "shortcut"}], "weakest_assumption": "x", "minimal_5min_probe": {"setup": "s", "falsifies_if": "f", "supports_if": "p"}, "confidence": "high"})
            return subprocess.CompletedProcess(cmd, 0, _make_pi_jsonl(body), "")
        if "code-auditor" in prompt:
            # First run simulates a straggler timeout on code-auditor; resume should re-run ONLY code-auditor + synthesizer!
            if sum(1 for c in calls if "code-auditor" in c[-1]) == 1:
                raise subprocess.TimeoutExpired(cmd, 10)
            body = json.dumps({"role": "code-auditor", "files_checked": ["a.py"], "defects": [{"severity": "major", "location": "a.py:12", "issue": "sign bug", "trigger": "x<0"}], "verified_invariants": [], "confidence": "high"})
            return subprocess.CompletedProcess(cmd, 0, _make_pi_jsonl(body), "")
        if "prior-art" in prompt:
            body = json.dumps({"role": "prior-art", "closest_baselines": [], "strawman_risks": ["weak baseline"], "known_dead_ends": [], "confidence": "medium"})
            return subprocess.CompletedProcess(cmd, 0, _make_pi_jsonl(body), "")
        # Synthesizer must run with --no-tools
        assert "--no-tools" in cmd
        syn = json.dumps({
            "verdict": "fatal_defect_found",
            "summary": "Found sign bug in a.py:12.",
            "top_rival_hypotheses": ["H1: shortcut"],
            "confirmed_code_defects": [{"severity": "major", "location": "a.py:12", "issue": "sign bug"}],
            "prior_art_risks": ["weak baseline"],
            "crucial_5min_probe": "flip sign on synthetic input",
            "disagreements": [],
        })
        return subprocess.CompletedProcess(cmd, 0, _make_pi_jsonl(syn, tool_calls=0), "")

    # Run 1: code-auditor times out, but the other 2 workers + synthesizer still complete (straggler isolated!)
    r1 = pi_flow.run_falsify("Does residual sign matter?", cwd=tmp_path, timeout_sec=10, runner=fake_runner)
    assert r1["workers_ok"] == 2 and r1["workers"]["code-auditor"]["ok"] is False
    assert r1["ok"] is True
    assert (Path(r1["run_dir"]) / "summary.md").is_file()

    # Run 2: --resume reuses the 2 completed workers + synthesizer without re-running rival/prior-art!
    calls_before = len(calls)
    r2 = pi_flow.run_falsify("Does residual sign matter?", cwd=tmp_path, resume=r1["run_dir"], timeout_sec=10, runner=fake_runner)
    assert r2["workers_ok"] == 3
    assert r2["workers"]["rival-hypothesis"]["reused"] is True
    assert r2["workers"]["prior-art"]["reused"] is True
    assert r2["workers"]["code-auditor"]["reused"] is False
    assert len(calls) - calls_before == 1  # Only the failed code-auditor re-ran!


def test_verify_pipeline_reject_then_pass_and_blind_isolation(tmp_path):
    seen_cmds: list[list[str]] = []
    v_calls = {"n": 0}

    def fake_verify_cmd(_cmd, _cwd, _timeout):
        v_calls["n"] += 1
        return {"ran": True, "ok": v_calls["n"] >= 2, "exit_code": 0 if v_calls["n"] >= 2 else 1, "tail": "ok" if v_calls["n"] >= 2 else "AssertionError: edge case"}

    def fake_runner(cmd, **kwargs):
        seen_cmds.append(list(cmd))
        prompt = cmd[-1]
        if "BLIND adversarial verifier" in prompt:
            # Verify blind isolation: read-only tools, no MCP, no skills, no context files
            assert "--no-mcp" in cmd and "--no-skills" in cmd and "--no-context-files" in cmd
            assert "write" not in cmd[cmd.index("--tools") + 1]
            if v_calls["n"] == 1:
                body = json.dumps({"verdict": "REJECT", "blockers": [{"severity": "major", "location": "m.py:5", "issue": "misses empty input", "minimal_fix": "guard empty"}], "edge_cases_checked": ["empty"], "summary": "Reject round 1"})
            else:
                body = json.dumps({"verdict": "PASS", "blockers": [], "edge_cases_checked": ["empty", "large"], "summary": "All edge cases pass"})
            return subprocess.CompletedProcess(cmd, 0, _make_pi_jsonl(body), "")
        # Coder round
        assert "edit" in cmd[cmd.index("--tools") + 1]
        return subprocess.CompletedProcess(cmd, 0, _make_pi_jsonl('{"changed_files":["m.py"],"summary":"fixed","self_check":"pytest"}'), "")

    res = pi_flow.run_verify(
        "Handle empty input safely",
        cwd=tmp_path,
        verify_cmd="pytest -q",
        max_rounds=2,
        runner=fake_runner,
        verify_runner=fake_verify_cmd,
    )
    assert res["ok"] is True
    assert res["rounds_run"] == 2
    assert res["rounds"][0]["round_ok"] is False and res["rounds"][1]["round_ok"] is True


def test_panel_single_triage_and_compare_randomized_demapping_with_soundness_veto(tmp_path):
    cand = tmp_path / "new.tex"
    base = tmp_path / "old.tex"
    cand.write_text("% SECRET COMMENT MUST BE STRIPPED\n\\section{Intro}\nCandidate text with Table 1.\n", encoding="utf-8")
    base.write_text("% OLD SECRET\n\\section{Intro}\nBaseline text with Table 1.\n", encoding="utf-8")

    # 1. Single-paper panel strips comments, enforces --no-tools blind isolation, and runs build_triage
    def fake_single(cmd, **kwargs):
        prompt = cmd[-1]
        assert "SECRET COMMENT" not in prompt
        assert "--no-tools" in cmd and "--no-mcp" in cmd and "--no-skills" in cmd and "--no-context-files" in cmd
        persona = "fair" if "Evidence-Driven" in prompt else "calibrated"
        body = json.dumps({
            "persona": persona, "venue": "ICML", "manuscript_sha": "abc",
            "plain_essence": "Solves X via Y.",
            "core_contributions": ["C1"], "clutter_or_distractions": [],
            "score_6": 5 if persona == "calibrated" else 4,
            "decision": "Accept" if persona == "calibrated" else "Weak Accept",
            "confidence_5": 4, "why_this_score": "Table 1 shows +2.1.",
            "claim_alignment": "matched", "undersold_points": [],
            "blockers": [{"kind": "clarity", "severity": "minor", "location": "Sec 1", "issue": "trim intro", "minimal_fix": "cut 2 lines"}],
            "top_focus_edit": "tighten abstract", "one_lever_for_plus_one": "None needed",
        })
        return subprocess.CompletedProcess(cmd, 0, _make_pi_jsonl(body, tool_calls=0), "")

    sres = pi_flow.run_panel(cand, venue="ICML", runner=fake_single)
    assert sres["ok"] is True and sres["consensus_score_6"] == 4.5
    assert sres["triage"]["recommended_gate"] == "polish_only"

    # 2. Pairwise compare de-maps randomized AB/BA slots accurately and enforces soundness_regression veto
    def fake_compare(cmd, **kwargs):
        prompt = cmd[-1]
        a_section = prompt.split("=== DRAFT A START ===")[1].split("=== DRAFT A END ===")[0]
        # Always prefer whichever slot holds "Candidate text", but flag soundness regression on it!
        cand_is_a = "Candidate text" in a_section
        pref = "A" if cand_is_a else "B"
        reg = "A" if cand_is_a else "B"
        body = json.dumps({
            "mode": "compare", "preferred": pref, "soundness_regression": reg,
            "confidence_5": 4, "essence_a": "a", "essence_b": "b",
            "reasons": ["smoother but overclaimed"], "human_decision_note": "revert overclaim",
        })
        return subprocess.CompletedProcess(cmd, 0, _make_pi_jsonl(body, tool_calls=0), "")

    cres = pi_flow.run_panel(cand, compare_baseline=base, n_judges=3, seed=7, runner=fake_compare)
    assert cres["ok"] is True
    assert cres["votes"]["candidate"] == 3 and cres["votes"]["baseline"] == 0
    assert cres["candidate_soundness_regressions"] == 3
    assert cres["recommended_action"] == "revert_soundness_regression"
    assert {j["slot_a"] for j in cres["judges"]} == {"candidate", "baseline"}


def test_map_bounded_glob_cap_and_install_pi_and_cli(tmp_path):
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "b.py").write_text("y = 2\n", encoding="utf-8")

    # Exceeding --max-items raises ValueError (bounded fan-out guard)
    with pytest.raises(ValueError, match="max-items"):
        pi_flow.run_map("*.py", "check", cwd=tmp_path, max_items=1)

    def fake_map(cmd, **kwargs):
        prompt = cmd[-1]
        if "Reduce instruction" in prompt:
            body = json.dumps({"summary": "Checked 2 files.", "top_findings": [], "action_items": []})
        else:
            body = json.dumps({"item": "x", "status": "ok", "gist": "clean", "findings": []})
        return subprocess.CompletedProcess(cmd, 0, _make_pi_jsonl(body), "")

    mres = pi_flow.run_map("*.py", "audit", cwd=tmp_path, concurrency=2, reduce_prompt="summarize", runner=fake_map)
    assert mres["ok"] is True and mres["succeeded"] == 2 and mres["reduced"]["summary"] == "Checked 2 files."

    # install-pi copies extension + 5 role cards cleanly
    dst = tmp_path / "pi_agent"
    ires = pi_flow.install_pi_pack(pi_agent_dir=dst)
    assert ires["ok"] is True
    assert (dst / "extensions" / "subagent" / "index.ts").is_file()
    assert (dst / "extensions" / "subagent" / "agents.ts").is_file()
    assert len(list((dst / "agents").glob("*.md"))) == 5

    # CLI dispatch smoke (`rds flow install-pi --dry-run`)
    assert rds_cli.main(["flow", "install-pi", "--target-dir", str(dst), "--dry-run", "--json"]) == 0
    assert rds_profile.pi_executable()


def test_long_prompt_switches_to_stdin_pipe_to_avoid_windows_arg_limit(tmp_path):
    seen: list[tuple[list[str], dict]] = []

    def fake_long(cmd, **kwargs):
        seen.append((list(cmd), dict(kwargs)))
        return subprocess.CompletedProcess(cmd, 0, _make_pi_jsonl('{"ok": true}'), "")

    huge_prompt = "X" * 40000
    res = pi_flow.run_pi_worker(
        worker_id="big", prompt=huge_prompt, cwd=tmp_path, run_dir=tmp_path / "run",
        no_tools=True, runner=fake_long,
    )
    assert res["ok"] is True
    cmd, kw = seen[0]
    assert all(len(arg) < 1000 for arg in cmd)
    assert kw.get("input") == huge_prompt and "stdin" not in kw
