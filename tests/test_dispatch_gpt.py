import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import pytest

from scripts import dispatch_gpt


@pytest.fixture
def workspace(tmp_path):
    repo = tmp_path / "repo with spaces"
    repo.mkdir()
    (repo / "worker.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo / "protected.py").write_text("READ_ONLY = True\n", encoding="utf-8")
    (repo / "test_worker.py").write_text("def test_smoke():\n    assert True\n", encoding="utf-8")
    prompt = tmp_path / "prompt.md"
    prompt.write_text("机械修改 worker.py。\n", encoding="utf-8")
    for args in (["init", "-q"], ["add", "."],
                 ["-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", "init"]):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    return repo, prompt


def arguments(repo, prompt, *extra):
    return ["--repo", str(repo), "--task-id", "T14", "--allow", "worker.py",
            "--prompt-file", str(prompt), *extra]


@pytest.mark.parametrize("tamper", [False, True])
def test_workspace_write_snapshots_dispatches_accepts_and_publishes(workspace, capsys, tamper):
    repo, prompt = workspace
    (repo / ".pytest_cache").mkdir()
    baseline_paths = []
    report = repo / "receipts/report.md"
    ledger = repo / "receipts/workers.jsonl"

    def runner(command, *, input, encoding, timeout, env, **kwargs):
        expected_note = dispatch_gpt.build_sandbox_note(["worker.py"], ["protected.py"])
        assert "python -m py_compile" not in dispatch_gpt.SANDBOX_NOTE
        assert "python -E -s -X utf8 -B -c" in dispatch_gpt.SANDBOX_NOTE
        assert "Verdict: BLOCKED" in dispatch_gpt.SANDBOX_NOTE
        assert input == f"{expected_note}\n\n{prompt.read_text(encoding='utf-8')}"
        assert encoding == "utf-8" and timeout == 900
        assert env["PYTHONDONTWRITEBYTECODE"] == "1"
        assert env["PATH"].split(os.pathsep)[0] == str(Path(sys.executable).resolve().parent)
        assert "--ephemeral" not in command
        assert 'model_provider="magpie"' in command
        assert 'model_reasoning_effort="high"' in command
        assert command[command.index("-C") + 1] == str(repo)
        assert command[command.index("-s") + 1] == "workspace-write"
        assert command[-1] == "-"
        staged_report = Path(command[command.index("-o") + 1])
        baseline = staged_report.with_name("baseline.json")
        assert not baseline.is_relative_to(repo)
        baseline_paths.append(baseline)
        snapshot = json.loads(baseline.read_text(encoding="utf-8"))
        assert snapshot["protected"] == ["protected.py"]
        assert snapshot["cache_dirs"] == [".pytest_cache"]
        assert not report.exists()
        (repo / "worker.py").write_text("VALUE = 2\n", encoding="utf-8")
        if tamper:
            (repo / "protected.py").write_text("READ_ONLY = False\n", encoding="utf-8")
        staged_report.write_text("Verdict: PASS\n机械修改已完成。\n", encoding="utf-8")
        return subprocess.CompletedProcess(command, 0)

    rc = dispatch_gpt.main(arguments(repo, prompt, "--protect", "protected.py",
                                     "--pytest-target", "test_worker.py", "--ledger", str(ledger),
                                     "--out-report", str(report)), runner=runner)
    out = capsys.readouterr().out.splitlines()
    assert rc == int(tamper)
    assert len(out) == 5 and out[1] == f"Changed: {2 if tamper else 1}"
    assert out[2:4] == ["Pytest: ok", "Hygiene: ok"]
    assert out[4] == f"Report: {report}"
    assert all(not path.exists() for path in baseline_paths)
    assert "机械修改已完成" in report.read_text(encoding="utf-8")
    row = json.loads(ledger.read_text(encoding="utf-8"))
    assert row["verdict"] == ("REJECTED" if tamper else "ACCEPTED")
    assert row["failure_modes"] == (["false_claim", "scope_creep", "test_tampering"] if tamper else [])


@pytest.mark.parametrize(("extra", "with_note"), [
    ([], True),
    (["--sandbox", "read-only"], False),
    (["--no-sandbox-note"], False),
])
def test_sandbox_note_only_changes_worker_input(tmp_path, monkeypatch, extra, with_note):
    prompt = tmp_path / "prompt.md"
    original = b"\xef\xbb\xbfReview the method.\r\n"
    prompt.write_bytes(original)

    def host_gate(command, **kwargs):
        result = {"checks": {"scope": {"changed": []}}, "verdict": "ACCEPTED", "failure_modes": []}
        return subprocess.CompletedProcess(command, 0, stdout=json.dumps(result))

    def runner(command, *, input, **kwargs):
        prefix = f"{dispatch_gpt.build_sandbox_note(['worker.py'], [])}\n\n" if with_note else ""
        assert input == prefix + "Review the method.\n"
        Path(command[command.index("-o") + 1]).write_text("PASS\n", encoding="utf-8")
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(dispatch_gpt.subprocess, "run", host_gate)
    args = arguments(tmp_path, prompt, "--out-report", str(tmp_path / "report.md"), *extra)
    assert dispatch_gpt.main(args, runner=runner) == 0
    assert prompt.read_bytes() == original


def test_read_only_skips_git_snapshot_and_acceptance(tmp_path, capsys):
    prompt = tmp_path / "prompt.md"
    prompt.write_text("Review only", encoding="utf-8")
    report = tmp_path / "report.md"

    def runner(command, **kwargs):
        assert "--ephemeral" in command and "read-only" in command
        output = Path(command[command.index("-o") + 1])
        assert not output.with_name("baseline.json").exists()
        output.write_text("Read-only findings.\n", encoding="utf-8")
        return subprocess.CompletedProcess(command, 0)

    args = arguments(tmp_path, prompt, "--sandbox", "read-only", "--out-report", str(report))
    assert dispatch_gpt.main(args, runner=runner) == 0
    assert "Summary: Read-only findings." in capsys.readouterr().out
    assert report.is_file()


def test_dry_run_resolves_commands_without_worker_or_acceptance(workspace, capsys, monkeypatch):
    repo, prompt = workspace
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(repo))

    def fail(*args, **kwargs):
        pytest.fail("dry-run must not launch a subprocess")

    monkeypatch.setattr(subprocess, "run", fail)
    args = arguments(repo, prompt, "--dry-run", "--skip-pytest", "--effort", "medium")
    assert dispatch_gpt.main(args, runner=fail) == 0
    document = json.loads(capsys.readouterr().out)
    assert 'model_reasoning_effort="medium"' in document["codex"]
    gate = document["acceptance"]
    assert "--skip-pytest" in gate and "accept_worker_deliverable.py" in gate[6]
    assert not Path(gate[gate.index("--baseline") + 1]).is_relative_to(repo)


def test_worker_failure_publishes_partial_report_and_exits_nonzero(workspace, capsys):
    repo, prompt = workspace
    report = repo / "partial.md"

    def runner(command, **kwargs):
        Path(command[command.index("-o") + 1]).write_text("Partial output", encoding="utf-8")
        raise subprocess.TimeoutExpired(command, 1)

    assert dispatch_gpt.main(arguments(repo, prompt, "--out-report", str(report)), runner=runner) == 1
    assert "timed out" in capsys.readouterr().err
    assert report.read_text(encoding="utf-8") == "Partial output"


@pytest.mark.parametrize("tamper_prose", [False, True])
def test_skill_latex_typeset_inlines_contract_and_blocks_prose_drift(tmp_path, capsys, tamper_prose):
    repo = tmp_path / "paper"
    repo.mkdir()
    (repo / "03_method.tex").write_text("We cut MSE from 0.364 to 0.255.\n", encoding="utf-8")
    (repo / "test_dummy.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    for args in (["init", "-q"], ["add", "."],
                 ["-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", "init"]):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    prompt = tmp_path / "prompt.md"
    prompt.write_text("Fix layout.", encoding="utf-8")

    def runner(command, *, input, **kwargs):
        assert "[MANDATORY SKILL CONTRACT: latex-typeset]" in input
        assert "venue-recipes.md" in input and "fix-cookbook.md" in input
        if tamper_prose:
            (repo / "03_method.tex").write_text("We cut MSE from 0.350 to 0.255.\n", encoding="utf-8")
        else:
            (repo / "03_method.tex").write_text("\\looseness=-1\nWe cut MSE from 0.364 to 0.255.\n", encoding="utf-8")
        Path(command[command.index("-o") + 1]).write_text("Verdict: PASS\n", encoding="utf-8")
        return subprocess.CompletedProcess(command, 0)

    rc = dispatch_gpt.main(
        [
            "--repo", str(repo),
            "--task-id", "T-LATEX",
            "--allow", "03_method.tex",
            "--prompt-file", str(prompt),
            "--skill", "latex-typeset",
            "--venue", "icml",
            "--skip-pytest",
            "--out-report", str(tmp_path / "rep.md"),
        ],
        runner=runner,
    )
    out = capsys.readouterr().out
    assert rc == int(tamper_prose)
    if tamper_prose:
        assert "skill_gate_failed" in out and "SkillGate: failed" in out


def test_skill_figure_inlines_contract_and_enforces_verify_cmd(workspace, capsys):
    repo, prompt = workspace

    def runner(command, *, input, **kwargs):
        assert "[MANDATORY SKILL CONTRACT: paper-figure-craft]" in input
        assert "taste-rubric-and-benchmarks.md" in input
        (repo / "worker.py").write_text("VALUE = 2\n", encoding="utf-8")
        Path(command[command.index("-o") + 1]).write_text("Verdict: PASS\n", encoding="utf-8")
        return subprocess.CompletedProcess(command, 0)

    ok_rc = dispatch_gpt.main(
        arguments(repo, prompt, "--skill", "paper-figure-craft", "--skip-pytest", "--verify-cmd", "python -c \"assert True\""),
        runner=runner,
    )
    assert ok_rc == 0
    capsys.readouterr()

    bad_rc = dispatch_gpt.main(
        arguments(repo, prompt, "--skill", "paper-figure-craft", "--skip-pytest", "--verify-cmd", "python -c \"raise SystemExit(2)\""),
        runner=runner,
    )
    assert bad_rc == 1
    assert "VerifyCmd: failed" in capsys.readouterr().out


def test_unknown_skill_fails_before_runner(workspace, capsys):
    repo, prompt = workspace

    def fail(*args, **kwargs):
        pytest.fail("unknown skill must fail before launching worker")

    rc = dispatch_gpt.main(arguments(repo, prompt, "--skill", "nonexistent-skill"), runner=fail)
    assert rc == 1
    assert "unknown skill: nonexistent-skill" in capsys.readouterr().err


def test_directory_allowance_ast_checks_changed_python_descendants(tmp_path):
    import importlib.util

    gate_path = Path(__file__).resolve().parents[1] / "skills/research-gate/scripts/accept_worker_deliverable.py"
    spec = importlib.util.spec_from_file_location("accept_worker_deliverable", gate_path)
    awd = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(awd)

    pkg = tmp_path / "pkg"
    pkg.mkdir()
    bad = pkg / "broken.py"
    bad.write_text("def broken(:\n    pass\n", encoding="utf-8")
    res = awd.check_targets(tmp_path, ["pkg"], ["pkg/broken.py"])
    assert res["ok"] is False
    assert any("pkg/broken.py" in e for e in res["syntax_errors"])


def test_profile_resolves_skill_model_and_extra_refs(workspace, tmp_path, monkeypatch):
    repo, prompt = workspace
    extra_ref = tmp_path / "extra_gallery.md"
    extra_ref.write_text("# Private Gallery Index\n", encoding="utf-8")
    prof_file = tmp_path / "profile.json"
    prof_file.write_text(
        json.dumps({
            "models": {"engineering-worker": "custom-sol-v1", "typeset-worker": "custom-astra-v1"},
            "skill_models": {"latex-typeset": "typeset-worker"},
            "skill_extra_refs": {"latex-typeset": [str(extra_ref)]},
        }),
        encoding="utf-8",
    )
    monkeypatch.setenv("RDS_PROFILE", str(prof_file))
    dispatch_gpt.rds_profile._load_cached.cache_clear()

    seen = {}

    def runner(command, *, input, **kwargs):
        seen["model"] = command[command.index("-m") + 1]
        seen["input"] = input
        (repo / "worker.py").write_text("VALUE = 3\n", encoding="utf-8")
        Path(command[command.index("-o") + 1]).write_text("Verdict: PASS\n", encoding="utf-8")
        return subprocess.CompletedProcess(command, 0)

    rc = dispatch_gpt.main(
        arguments(repo, prompt, "--skill", "latex-typeset", "--skip-pytest", "--out-report", str(tmp_path / "r.md")),
        runner=runner,
    )
    assert rc == 0
    assert seen["model"] == "custom-astra-v1"
    assert "# Private Gallery Index" in seen["input"]


def test_session_begin_retry_after_rejection_then_accept_cleans_up(workspace, tmp_path, capsys):
    repo, prompt = workspace
    sdir = tmp_path / "sessions"
    ledger = tmp_path / "exp.jsonl"

    rc = dispatch_gpt.main([
        "--session-begin", "--session-dir", str(sdir),
        "--repo", str(repo), "--task-id", "multi-1",
        "--allow", "worker.py", "--protect", "test_worker.py",
        "--prompt-file", str(prompt), "--pytest-target", "test_worker.py",
        "--ledger", str(ledger),
    ])
    assert rc == 0
    started = json.loads(capsys.readouterr().out)
    assert started["status"] == "ACTIVE" and started["task_id"] == "multi-1"
    prompt_text = Path(started["prompt_file"]).read_text(encoding="utf-8")
    assert "Scope: allow=[worker.py] | protect=[test_worker.py]" in prompt_text

    assert dispatch_gpt.main(["--session-list", "--session-dir", str(sdir)]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert [item["task_id"] for item in listed] == ["multi-1"]

    extra = repo / "stray.py"
    extra.write_text("X = 1\n", encoding="utf-8")
    (repo / "worker.py").write_text("VALUE = 7\n", encoding="utf-8")
    rc_bad = dispatch_gpt.main(["--session-accept", "--session-dir", str(sdir), "--task-id", "multi-1", "--worker-claim", "PASS"])
    assert rc_bad == 1
    out_bad = capsys.readouterr().out
    assert "Verdict: REJECTED" in out_bad and "Session retained" in out_bad
    assert (sdir / "multi-1" / "meta.json").is_file()

    extra.unlink()
    rc_ok = dispatch_gpt.main(["--session-accept", "--session-dir", str(sdir), "--task-id", "multi-1", "--worker-claim", "PASS"])
    assert rc_ok == 0
    out_ok = capsys.readouterr().out
    assert "Verdict: ACCEPTED" in out_ok
    assert not (sdir / "multi-1").exists()
    rows = [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert rows[-1]["verdict"] == "ACCEPTED" and rows[-1]["task_id"] == "multi-1"
    ev_path = Path(rows[-1]["evidence"])
    assert ev_path.is_file() and "multi-1" in ev_path.read_text(encoding="utf-8")


def test_session_abort_and_protected_tamper(workspace, tmp_path, capsys):
    repo, _ = workspace
    sdir = tmp_path / "sessions"
    assert dispatch_gpt.main([
        "--session-begin", "--session-dir", str(sdir),
        "--repo", str(repo), "--task-id", "multi-2",
        "--allow", "worker.py", "--protect", "test_worker.py", "--skip-pytest",
    ]) == 0
    capsys.readouterr()
    (repo / "test_worker.py").write_text("def test_smoke():\n    assert 1 == 1\n", encoding="utf-8")
    assert dispatch_gpt.main(["--session-accept", "--session-dir", str(sdir), "--task-id", "multi-2"]) == 1
    assert "test_tampering" in capsys.readouterr().out
    assert dispatch_gpt.main(["--session-abort", "--session-dir", str(sdir), "--task-id", "multi-2"]) == 0
    assert "ABORTED multi-2" in capsys.readouterr().out
    assert not (sdir / "multi-2").exists()


def test_session_begin_claims_and_accept_releases_sessions_board(workspace, tmp_path, capsys):
    repo, prompt = workspace
    (repo / ".agents").mkdir(exist_ok=True)
    sdir = tmp_path / "sessions"
    assert dispatch_gpt.main([
        "--session-begin", "--session-dir", str(sdir),
        "--repo", str(repo), "--task-id", "scoped-1",
        "--allow", "worker.py", "--protect", "test_worker.py",
        "--prompt-file", str(prompt), "--skip-pytest",
    ]) == 0
    capsys.readouterr()
    active = dispatch_gpt.sessions.load_active(repo)
    assert any(s["id"] == "worker:scoped-1" and s["scope"] == ["worker.py"] for s in active)
    (repo / "worker.py").write_text("VALUE = 99\n", encoding="utf-8")
    assert dispatch_gpt.main(["--session-accept", "--session-dir", str(sdir), "--task-id", "scoped-1"]) == 0
    assert all(s["id"] != "worker:scoped-1" for s in dispatch_gpt.sessions.load_active(repo))


def test_interface_contract_extracts_ast_signatures_and_tests(workspace, tmp_path, capsys):
    repo, prompt = workspace
    (repo / "worker.py").write_text(
        "class Engine:\n    def step(self, x, gamma=0.25) -> float:\n        return float(x) * gamma\n\n"
        "def compute_score(a, b, *, norm=True) -> float:\n    return float(a + b)\n",
        encoding="utf-8",
    )
    contract = dispatch_gpt.build_interface_contract(
        repo, ["worker.py"], pytest_target="test_worker.py", verify_cmd="python -c 'assert True'"
    )
    assert "[TARGET INTERFACE CONTRACT" in contract
    assert "class Engine  [def step(self, x, gamma) -> float]" in contract
    assert "def compute_score(a, b, *, norm) -> float" in contract
    assert "test_smoke" in contract
    assert "Host verify command: python -c 'assert True'" in contract

    seen = {}

    def runner(command, *, input, **kwargs):
        seen["input"] = input
        Path(command[command.index("-o") + 1]).write_text("Verdict: PASS\n", encoding="utf-8")
        return subprocess.CompletedProcess(command, 0)

    rc = dispatch_gpt.main(
        arguments(repo, prompt, "--pytest-target", "test_worker.py", "--out-report", str(tmp_path / "r.md")),
        runner=runner,
    )
    assert rc == 0
    assert "[TARGET INTERFACE CONTRACT" in seen["input"]
    assert "def compute_score(a, b, *, norm) -> float" in seen["input"]

    seen.clear()
    rc2 = dispatch_gpt.main(
        arguments(repo, prompt, "--no-contract", "--pytest-target", "test_worker.py", "--out-report", str(tmp_path / "r2.md")),
        runner=runner,
    )
    assert rc2 == 0
    assert "[TARGET INTERFACE CONTRACT" not in seen["input"]

