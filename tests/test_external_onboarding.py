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
from rds.kernel import doctor as boot  # noqa: E402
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


def test_rds_cli_subcommands(tmp_path, capsys):
    assert rds_cli.main(["--help"]) == 0
    assert "init" in capsys.readouterr().out

    proj = tmp_path / "demo_probe"
    assert rds_cli.main(["init", str(proj), "--mode", "probe"]) == 0
    assert (proj / ".agents" / "brief.json").is_file()
    capsys.readouterr()

    assert rds_cli.main(["check", "--repo-only"]) == 0


def test_external_en_user_gets_explicit_only_boost_and_capped_routing(tmp_path, monkeypatch):
    from rds.kernel import router as sr

    prof = tmp_path / "ext_profile.json"
    prof.write_text(json.dumps({"locale": "en", "gpt_boost": {"until": "2099-01-01"}}), encoding="utf-8")
    monkeypatch.setenv("RDS_PROFILE", str(prof))
    monkeypatch.delenv("RDS_LOCAL_OVERRIDES", raising=False)
    rds_profile._load_cached.cache_clear()
    assert rds_profile.active_gpt_boost() == {}

    routed = sr.match_skills("Revise abstract, draw a figure diagram, fix overfull hbox table overflow, and run an experiment")
    assert len(routed) <= 2

