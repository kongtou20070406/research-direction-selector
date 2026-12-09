"""Regression tests for RDS v8.5.1: runner=None default in run_agent_exec & Windows sandbox-readable isolated dirs."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _p in (str(ROOT / "scripts"), str(ROOT / "skills" / "paper-write" / "scripts")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import dispatch_gpt  # noqa: E402
import rds_profile  # noqa: E402
import review_panel  # noqa: E402


def test_run_agent_exec_accepts_none_runner_and_preserves_openai_http_fallback(tmp_path, monkeypatch):
    seen_cli: list[list[str]] = []

    def fake_subprocess_run(cmd, **kw):
        seen_cli.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, stdout='{"ok": true}', stderr="")

    monkeypatch.setattr(rds_profile.subprocess, "run", fake_subprocess_run)

    # Positive 1: explicit runner=None falls back to subprocess.run (no TypeError)
    proc = rds_profile.run_agent_exec(
        ["codex", "exec", "-"],
        prompt="hello",
        cwd=tmp_path,
        model="m",
        out_file=tmp_path / "out.txt",
        runner=None,
        backend="codex",
    )
    assert proc.returncode == 0
    assert len(seen_cli) == 1

    # Positive 2: explicit runner=None with openai-http backend still routes through _run_openai_http
    seen_http: list[str] = []

    def fake_http(prompt, *, model, sandbox, out_file, timeout):
        seen_http.append(prompt)
        return subprocess.CompletedProcess(["openai-http", model], 0, stdout="http-ok", stderr="")

    monkeypatch.setattr(rds_profile, "_run_openai_http", fake_http)
    proc_http = rds_profile.run_agent_exec(
        ["codex", "exec", "-"],
        prompt="via-http",
        cwd=tmp_path,
        model="m",
        out_file=tmp_path / "out2.txt",
        runner=None,
        backend="openai-http",
    )
    assert proc_http.returncode == 0 and proc_http.stdout == "http-ok"
    assert seen_http == ["via-http"]

    # Negative: custom non-None runner MUST override _run_openai_http for test isolation
    custom_called: list[str] = []

    def custom_runner(cmd, **kw):
        custom_called.append(kw.get("input", ""))
        return subprocess.CompletedProcess(cmd, 0, stdout="custom-ok", stderr="")

    proc_custom = rds_profile.run_agent_exec(
        ["codex", "exec", "-"],
        prompt="via-custom",
        cwd=tmp_path,
        model="m",
        out_file=tmp_path / "out3.txt",
        runner=custom_runner,
        backend="openai-http",
    )
    assert proc_custom.stdout == "custom-ok"
    assert custom_called == ["via-custom"]
    assert seen_http == ["via-http"]


def test_review_panel_and_dispatch_gpt_cli_work_with_default_none_runner(tmp_path, monkeypatch):
    code_dir = tmp_path / "src"
    code_dir.mkdir()
    (code_dir / "train.py").write_text("x = 1\n", encoding="utf-8")
    out_dir = tmp_path / "audit_out"

    seen_cwds: list[Path] = []
    audit_payload = json.dumps({
        "soundness_5": 5.0,
        "summary": "Clean.",
        "issues": [],
        "sources_consulted": [],
    })

    def fake_subprocess_run(cmd, **kw):
        cwd = Path(kw["cwd"]).resolve()
        seen_cwds.append(cwd)
        assert (cwd / "code" / "src" / "train.py").is_file()
        return subprocess.CompletedProcess(cmd, 0, stdout=audit_payload, stderr="")

    monkeypatch.setattr(rds_profile.subprocess, "run", fake_subprocess_run)
    monkeypatch.setattr(review_panel.subprocess, "run", fake_subprocess_run)
    monkeypatch.setattr(dispatch_gpt.subprocess, "run", fake_subprocess_run)

    # review_panel CLI entry (passes runner=None down to run_code_audit -> _call_reviewer -> run_agent_exec)
    rc = review_panel.main(["--mode", "code-audit", "--code", str(code_dir), "--out-dir", str(out_dir), "--model", "m"])
    assert rc == 0
    assert len(seen_cwds) == 1
    assert seen_cwds[0] != code_dir.resolve()
    assert not seen_cwds[0].exists()  # cleaned up after audit

    # dispatch_gpt with default runner=None (no TypeError)
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setattr(
        dispatch_gpt.awd,
        "accept_deliverable",
        lambda *a, **kw: {"ok": True, "errors": []},
    )
    monkeypatch.setattr(dispatch_gpt.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout="DONE", stderr=""))
    monkeypatch.setattr(rds_profile.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout="DONE", stderr=""))
    res = dispatch_gpt.dispatch_worker(repo=repo, task_id="t1", prompt="check", model="m", sandbox="read-only")
    assert res["ok"] is True and res["returncode"] == 0


def test_isolated_temp_dir_cleanup_and_windows_inherited_acl(tmp_path):
    with rds_profile.isolated_temp_dir("rds_test_iso_", base_dir=tmp_path) as d:
        assert d.is_dir() and d.parent == tmp_path.resolve()
        ro_file = d / "readonly.txt"
        ro_file.write_text("locked\n", encoding="utf-8")
        os.chmod(ro_file, stat.S_IREAD)
        if os.name == "nt":
            parent_acl = subprocess.run(["icacls", str(tmp_path)], capture_output=True, text=True, errors="replace").stdout
            child_acl = subprocess.run(["icacls", str(d)], capture_output=True, text=True, errors="replace").stdout
            if "(OI)" in parent_acl or "(CI)" in parent_acl:
                # Must inherit parent ACEs rather than stripping them with a 0o700 protected DACL
                assert "(I)" in child_acl, f"Expected inherited ACEs on Windows isolated dir, got:\n{child_acl}"
        saved_path = d

    assert not saved_path.exists()
