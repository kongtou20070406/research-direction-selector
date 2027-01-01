"""End-to-end tests for external-user onboarding without Magpie or pre-existing local profiles."""

from __future__ import annotations

import importlib.util
import io
import json
import subprocess
from pathlib import Path

import sys
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from rds.kernel import cli as rds_cli  # noqa: E402
from rds.kernel import profile as rds_profile  # noqa: E402
from rds.kernel import setup as boot  # noqa: E402
from rds.kernel import sync as sync_skills  # noqa: E402


def test_magpie_vs_clean_codex_and_claude_command_routing(tmp_path, monkeypatch):
    out_file = tmp_path / "out.md"

    # 1. Clean machine with native codex: no magpie provider, unmapped role alias omitted from -m
    clean_home = tmp_path / "clean_home"
    clean_home.mkdir()
    monkeypatch.delenv("RDS_PROVIDER_BACKEND", raising=False)
    monkeypatch.delenv("RDS_CODEX_CONFIG", raising=False)
    cmd_clean = __import__('rds.compute.exec', fromlist=['build_codex_exec_cmd']).build_codex_exec_cmd(
        cwd=tmp_path, model="engineering-worker", effort="high",
        sandbox="workspace-write", out_file=out_file, ephemeral=False, backend="codex",
    )
    assert 'model_provider="magpie"' not in cmd_clean
    assert "-m" not in cmd_clean
    assert "--ephemeral" not in cmd_clean

    # Explicit public model IS passed via -m on clean codex
    cmd_explicit = __import__('rds.compute.exec', fromlist=['build_codex_exec_cmd']).build_codex_exec_cmd(
        cwd=tmp_path, model="gpt-4o", effort="medium",
        sandbox="read-only", out_file=out_file, ephemeral=True, backend="codex",
    )
    assert cmd_explicit[cmd_explicit.index("-m") + 1] == "gpt-4o"
    assert "--ephemeral" in cmd_explicit

    # 2. Machine with [model_providers.magpie] in ~/.codex/config.toml auto-selects magpie
    magpie_home = tmp_path / "magpie_home"
    (magpie_home / ".codex").mkdir(parents=True)
    (magpie_home / ".codex" / "config.toml").write_text(
        '[model_providers.magpie]\nname = "magpie"\nbase_url = "http://127.0.0.1:8317/v1"\n',
        encoding="utf-8",
    )
    assert rds_profile.detect_provider_backend(home=magpie_home) == "magpie"
    cmd_magpie = __import__('rds.compute.exec', fromlist=['build_codex_exec_cmd']).build_codex_exec_cmd(
        cwd=tmp_path, model="gpt-4o", effort="high",
        sandbox="read-only", out_file=out_file, ephemeral=True, backend="magpie",
    )
    assert 'model_provider="magpie"' in cmd_magpie
    assert cmd_magpie[cmd_magpie.index("-m") + 1] == "gpt-4o"

    # 3. Claude Code headless backend materializes stdout into out_file
    cmd_claude = __import__('rds.compute.exec', fromlist=['build_codex_exec_cmd']).build_codex_exec_cmd(
        cwd=tmp_path, model="independent-reviewer", effort="high",
        sandbox="read-only", out_file=out_file, ephemeral=True, backend="claude",
    )
    assert "-p" in cmd_claude and "--tools" in cmd_claude and "--model" not in cmd_claude

    def fake_claude_runner(cmd, *, input, timeout, **kwargs):
        return subprocess.CompletedProcess(cmd, 0, stdout='{"verdict": "PASS"}\n', stderr="")

    proc = __import__("rds.compute.exec", fromlist=["run_agent_exec"]).run_agent_exec(
        cmd_claude, prompt="check", cwd=tmp_path, model="independent-reviewer",
        sandbox="read-only", out_file=out_file, runner=fake_claude_runner, backend="claude",
    )
    assert proc.returncode == 0
    assert json.loads(out_file.read_text(encoding="utf-8")) == {"verdict": "PASS"}


def test_openai_http_backend_read_only_and_workspace_write_guard(tmp_path, monkeypatch):
    dotenv = tmp_path / ".env"
    dotenv.write_text("OPENAI_API_KEY=sk-test-dummy\nOPENAI_BASE_URL=https://example.invalid/v1\nOPENAI_MODEL=gpt-4o-mini\n", encoding="utf-8")
    monkeypatch.setenv("RDS_DOTENV_FILE", str(dotenv))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    # Workspace-write is rejected cleanly on raw HTTP backend
    out_w = tmp_path / "write.md"
    blocked = __import__("rds.compute.exec", fromlist=["run_openai_http"]).run_openai_http("edit file", model="engineering-worker", sandbox="workspace-write", out_file=out_w, timeout=5)
    assert blocked.returncode == 2 and "read-only" in blocked.stderr

    # Read-only succeeds and writes response content to out_file
    captured = {}

    class _FakeResp:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return json.dumps({"choices": [{"message": {"content": '{"score_10": 7.5}'}}]}).encode("utf-8")

    def fake_urlopen(req, timeout=0):
        captured["url"] = req.full_url
        captured["body"] = json.loads(req.data.decode("utf-8"))
        return _FakeResp()

    monkeypatch.setattr(__import__("urllib.request", fromlist=["urlopen"]), "urlopen", fake_urlopen)
    out_r = tmp_path / "review.json"
    ok = __import__("rds.compute.exec", fromlist=["run_openai_http"]).run_openai_http("audit draft", model="independent-reviewer", sandbox="read-only", out_file=out_r, timeout=10)
    assert ok.returncode == 0
    assert captured["url"] == "https://example.invalid/v1/chat/completions"
    assert captured["body"]["model"] == "gpt-4o-mini"
    assert json.loads(out_r.read_text(encoding="utf-8")) == {"score_10": 7.5}


def test_agent_report_json_and_fresh_home_setup_with_companions(tmp_path, monkeypatch, capsys):
    # 1. --report-json is non-mutating and includes agent onboarding instructions
    assert boot.main(["setup", "--report-json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert "detected_provider" in report
    assert "python_extras" in report
    assert "companions_catalog" in report
    assert "step_1_inspect" in report["agent_onboarding_guide"]

    # 2. Brand-new external machine without ~/.claude/skills or Magpie auto-creates skill folder & installs requested packages
    repo = tmp_path / "rds_repo"
    (repo / "skills" / "paper-write").mkdir(parents=True)
    (repo / "skills" / "paper-write" / "SKILL.md").write_text("---\nname: paper-write\n---\n", encoding="utf-8")
    (repo / ".git" / "hooks").mkdir(parents=True)
    home = tmp_path / "fresh_user"
    (home / ".claude").mkdir(parents=True)  # Claude Code installed, but skills/ subdir never created yet

    executed_cmds: list[list[str]] = []

    def fake_install_runner(cmd, check=False, **kwargs):
        executed_cmds.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(boot.shutil, "which", lambda name: "/usr/bin/npm" if name == "npm" else None)
    monkeypatch.setattr(boot, "_detect_node_version", lambda: {"ok": True, "version": "22.14.0", "npm": True})
    monkeypatch.setattr(
        boot, "_detect_python_extras",
        lambda: {
            "core": {"installed": ["pytest"], "missing": []},
            "paper": {"installed": [], "missing": ["pymupdf", "matplotlib"]},
            "formal": {"installed": ["sympy"], "missing": ["z3-solver"]},
        },
    )
    monkeypatch.setattr(boot.importlib.util, "find_spec", lambda name: None if name == "proofline" else object())

    res = boot.run_setup(
        home=home,
        repo=repo,
        preset="standard",
        provider_backend="claude",
        extras="paper,formal",
        companions="proofline,obelisk",
        pointer_path=home / ".config" / "rds" / "profile_path",
        non_interactive=True,
        runner=fake_install_runner,
    )
    assert res["ok"] and res["steps"] == 1
    assert (home / ".claude" / "skills" / "paper-write").exists()
    prof_data = json.loads(Path(res["profile_path"]).read_text(encoding="utf-8"))
    assert prof_data["provider_backend"] == "claude"

    flat_cmds = [" ".join(c) for c in executed_cmds]
    assert any("pymupdf" in c and "z3-solver" in c for c in flat_cmds)
    assert any("git+https://github.com/kongtou20070406/proofline.git" in c for c in flat_cmds)
    assert any("@obelisk-apps/cli" in c for c in flat_cmds)

    # sync_skills resolves direct agent links cleanly without Magpie
    links, copies = sync_skills.load_targets(repo=repo, home=home)
    assert copies == {}
    assert links["paper-write"] == [home / ".claude" / "skills" / "paper-write"]
    assert sync_skills.link_state(links["paper-write"][0], repo / "skills" / "paper-write") == "linked"


def test_rds_cli_subcommands(tmp_path, capsys):
    assert rds_cli.main(["--help"]) == 0
    assert "setup" in capsys.readouterr().out

    assert rds_cli.main(["env"]) == 0
    env_json = json.loads(capsys.readouterr().out)
    assert env_json["python"]["ok"]

    proj = tmp_path / "demo_probe"
    assert rds_cli.main(["init", str(proj), "--mode", "probe"]) == 0
    assert (proj / ".agents" / "brief.json").is_file()
    capsys.readouterr()

    assert rds_cli.main(["check", "--repo-only"]) == 0


def test_external_en_user_gets_explicit_only_boost_and_capped_routing(tmp_path, monkeypatch):
    from rds.kernel import router as sr
    from rds.memory import taste as eb

    prof = tmp_path / "ext_profile.json"
    prof.write_text(json.dumps({"locale": "en", "gpt_boost": {"until": "2099-01-01"}}), encoding="utf-8")
    monkeypatch.setenv("RDS_PROFILE", str(prof))
    monkeypatch.delenv("RDS_LOCAL_OVERRIDES", raising=False)
    rds_profile._load_cached.cache_clear()
    assert rds_profile.active_gpt_boost() == {}

    proj = tmp_path / "ext_repo"
    (proj / ".agents").mkdir(parents=True)
    (proj / "STATUS.md").write_text("<!-- START -->\n- Step 1 active\n<!-- END -->\n", encoding="utf-8")
    (proj / ".agents" / "brief.json").write_text(json.dumps({
        "project": "ext_repo",
        "mode": "probe",
        "checklist": "- Run minimal probe",
        "status": {"file": "STATUS.md", "start": "<!-- START", "end": "<!-- END"},
        "knowledge": [],
    }), encoding="utf-8")
    brief = eb.build_brief(proj, prompt="start probe")
    assert "Main: Step 1 active" in brief and "G-03" not in brief
    assert "STATUS 自动区" not in brief

    routed = sr.match_skills("Revise abstract, draw a figure diagram, fix overfull hbox table overflow, and run an experiment")
    assert len(routed) <= 2

