"""0-token positive & negative unit suite for v9.0.1 auth-aware probing and joint `(harness, model)` pairing."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from rds.compute import quota as quota_router  # noqa: E402  # noqa: E402
from rds.compute import harness as rds_harness  # noqa: E402  # noqa: E402
from rds.compute import harness_route as hroute  # noqa: E402  # noqa: E402
from rds.kernel import profile as rds_profile  # noqa: E402  # noqa: E402
from rds.compute import swarm_engine as rds_swarm  # noqa: E402  # noqa: E402


def _synthetic_profile() -> dict:
    return {
        "models": {
            "engineering-worker": "codex/gpt-coder-x",
            "cross-family-reviewer": "codex/gpt-reason-x",
            "independent-reviewer": "gateway/step-model-a",
            "research-worker": "gateway/step-model-a",
            "pi-worker": "gateway/step-model-a",
        },
        "quota_pools": {
            "coding": ["gateway/fast-coder-a", "codex/gpt-coder-x", "gateway/step-model-a"],
            "math": ["codex/gpt-reason-x", "gateway/step-model-a"],
            "review": ["gateway/step-model-a", "codex/gpt-reason-x", "gateway/wide-reader@256k"],
            "research": ["gateway/step-model-a", "codex/gpt-coder-x"],
            "fast": ["gateway/light-fast-a", "gateway/light-fast-b"],
        },
    }


def _codex_ok(tid: str, gist: str = "ok", inp: int = 30, out: int = 10) -> str:
    return "\n".join([
        json.dumps({"type": "thread.started", "thread_id": tid}),
        json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps({"gist": gist})}}),
        json.dumps({"type": "turn.completed", "usage": {"input_tokens": inp, "output_tokens": out}}),
    ]) + "\n"


def _pi_ok(sid: str, gist: str = "ok", inp: int = 20, out: int = 10) -> str:
    return "\n".join([
        json.dumps({"type": "session", "id": sid}),
        json.dumps({"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": json.dumps({"gist": gist})}], "usage": {"input": inp, "output": out}}}),
    ]) + "\n"


def test_unauthenticated_claude_marked_unauth_and_skipped_by_auto(monkeypatch) -> None:
    which_map = {"pi": "/bin/pi", "codex": "/bin/codex", "claude": "/bin/claude", "gemini": None}
    fake_which = lambda name: which_map.get(name)
    prof = _synthetic_profile()
    monkeypatch.setattr(quota_router, "load_cooldowns", lambda: {})

    def fake_auth(h: str, exe: list[str]):
        if h == "claude":
            return False, "not_logged_in(none)", []
        if h == "pi":
            return True, "pi_models(3)", ["gateway/step-model-a", "gateway/wide-reader@256k", "gateway/light-fast-a"]
        return True, "codex_config_provider", ["codex/gpt-reason-x"]

    ver_runner = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout=f"{Path(cmd[0]).name} 1.0\n", stderr="")
    rep = rds_harness.probe_harnesses(include_version=True, which_fn=fake_which, runner=ver_runner, auth_fn=fake_auth, profile=prof)

    assert rep["harnesses"]["claude"]["installed"] is True
    assert rep["harnesses"]["claude"]["auth_ok"] is False
    assert rep["harnesses"]["claude"]["available"] is False
    assert rep["harnesses"]["claude"]["status"] == "UNAUTH"
    assert rep["unauthenticated_harnesses"] == ["claude"]
    assert rep["available_harnesses"] == ["pi", "codex"]

    # Review auto-routing skips UNAUTH claude and picks pi x gateway/step-model-a (fallback codex x codex/gpt-reason-x)
    sel_rev = rds_harness.select_harness("auto", role="reviewer", available=rep["harnesses"], profile=prof)
    assert sel_rev["harness"] == "pi" and sel_rev["model"] == "gateway/step-model-a"
    assert ("codex", "codex/gpt-reason-x") in sel_rev["fallback_pairs"]
    assert all(h != "claude" for h, _ in [(sel_rev["harness"], sel_rev["model"]), *sel_rev["fallback_pairs"]])


def test_claude_real_auth_probe_parses_logged_in_false(monkeypatch) -> None:
    for env_k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX"):
        monkeypatch.delenv(env_k, raising=False)

    def unauth_runner(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 1, stdout='{"loggedIn": false, "authMethod": "none"}\n', stderr="")

    ok, detail, _ = hroute._probe_harness_auth("claude", ["claude"], runner=unauth_runner)
    assert ok is False and "not_logged_in" in detail

    def ok_runner(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 0, stdout='{"loggedIn": true, "authMethod": "oauth"}\n', stderr="")

    ok2, detail2, _ = hroute._probe_harness_auth("claude", ["claude"], runner=ok_runner)
    assert ok2 is True and "oauth" in detail2


def test_joint_six_bucket_harness_model_pairing_and_cooldown(monkeypatch) -> None:
    prof = _synthetic_profile()
    monkeypatch.setattr(quota_router, "load_cooldowns", lambda: {})
    avail = {
        "pi": {"available": True, "configured_models": ["gateway/step-model-a", "gateway/wide-reader@256k", "gateway/light-fast-a"]},
        "codex": {"available": True, "configured_models": ["codex/gpt-reason-x"]},
        "claude": {"available": False, "configured_models": []},
        "gemini": {"available": False, "configured_models": []},
    }

    s_code = rds_harness.select_harness("auto", role="coder", write_enabled=True, available=avail, profile=prof)
    assert s_code["harness"] == "codex" and s_code["model"] == "codex/gpt-coder-x"
    assert ("pi", "gateway/fast-coder-a") in s_code["fallback_pairs"]

    s_math = rds_harness.select_harness("auto", role="math-redteam", available=avail, profile=prof)
    assert s_math["harness"] == "codex" and s_math["model"] == "codex/gpt-reason-x"

    s_rev = rds_harness.select_harness("auto", role="reviewer", available=avail, profile=prof)
    assert s_rev["harness"] == "pi" and s_rev["model"] == "gateway/step-model-a"

    s_long = rds_harness.select_harness("auto", role="whole-repo-closeread", available=avail, profile=prof)
    assert s_long["harness"] == "pi" and s_long["model"] == "gateway/wide-reader@256k"

    s_fast = rds_harness.select_harness("auto", role="fast-map", available=avail, profile=prof)
    assert s_fast["harness"] == "pi" and s_fast["model"] == "gateway/light-fast-a"

    # Cooldown on codex/gpt-coder-x automatically shifts coding to pi x gateway/fast-coder-a
    monkeypatch.setattr(quota_router, "load_cooldowns", lambda: {"codex/gpt-coder-x": {"until": 9e9}})
    s_cd = rds_harness.select_harness("auto", role="coder", write_enabled=True, available=avail, profile=prof)
    assert s_cd["harness"] == "pi" and s_cd["model"] == "gateway/fast-coder-a"


def test_spawn_fails_over_on_auth_error_across_pairs(tmp_path: Path, monkeypatch) -> None:
    recorded: list[str] = []
    monkeypatch.setattr(quota_router, "record_rate_limit", lambda m, **kw: recorded.append(str(m)) or {})
    calls: list[list[str]] = []

    def auth_fail_then_ok(cmd, **kw):
        calls.append(list(cmd))
        if len(calls) == 1:
            return subprocess.CompletedProcess(cmd, 1, stdout='{"loggedIn": false}', stderr="401 Unauthorized: Please log in")
        return subprocess.CompletedProcess(cmd, 0, stdout=_pi_ok("pi_ok_1", "Fallback succeeded", inp=45, out=15), stderr="")

    res = rds_harness.spawn(
        "claude", "audit module", cwd=tmp_path, model="claude-sonnet-4",
        fallback_pairs=[("pi", "gateway/step-model-a")],
        runner=auth_fail_then_ok, which_fn=lambda n: f"/bin/{n}",
    )
    assert res["ok"] is True and res["harness"] == "pi" and res["model"] == "gateway/step-model-a"
    assert res["tokens_used"] == 60 and len(res["attempts"]) == 2 and recorded


def test_swarm_init_auto_and_homogeneous_multi_branch_lock(tmp_path: Path, monkeypatch) -> None:
    prof = _synthetic_profile()
    monkeypatch.setattr(rds_profile, "load_profile", lambda: prof)
    monkeypatch.setattr(quota_router, "load_cooldowns", lambda: {})
    fake_probe = {
        "ok": True,
        "harnesses": {
            "pi": {"available": True, "configured_models": ["gateway/step-model-a", "gateway/fast-coder-a"]},
            "codex": {"available": True, "configured_models": ["codex/gpt-coder-x"]},
            "claude": {"available": False, "configured_models": []},
            "gemini": {"available": False, "configured_models": []},
        },
    }
    monkeypatch.setattr(hroute, "probe_harnesses", lambda **kw: fake_probe)

    db = tmp_path / "auto.db"
    proj = tmp_path / "proj"
    proj.mkdir()

    # swarm_init(harness="auto") must NOT poison default_model with pi's stepthesis/step-5
    sw = rds_swarm.swarm_init(title="AutoPair", project_root=proj, harness="auto", workspace_mode="inherit", db_path=db)
    assert sw["ok"] and sw["default_harness"] == "auto" and sw["default_model"] == "auto"

    # Single coding worker resolves cleanly to codex x codex/gpt-coder-x
    calls: list[list[str]] = []
    codex_r = lambda cmd, **kw: (calls.append(list(cmd)) or subprocess.CompletedProcess(cmd, 0, stdout=_codex_ok(f"th_{len(calls)}"), stderr=""))
    r_code = rds_swarm.swarm_add(sid := sw["swarm_id"], name="coder", brief="Implement fn", write=True, db_path=db, sync=True, runner=codex_r)
    assert r_code["ok"]
    wc = next(w for w in r_code["workers"] if w["worker_name"] == "coder")
    assert wc["harness"] == "codex" and wc["model"] == "codex/gpt-coder-x"

    # Homogeneous multi-branch (n=3) locks ALL 3 siblings to the exact same (harness, model) pair
    r_multi = rds_swarm.swarm_add(
        sid, name="hunt", n=3, tasks=["Route A", "Route B", "Route C"],
        harness="auto", db_path=db, sync=True,
        runner=lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout=_pi_ok("pi_h"), stderr=""),
    )
    assert r_multi["ok"]
    hunts = [w for w in r_multi["workers"] if w["worker_name"].startswith("hunt")]
    assert len(hunts) == 3
    assert len({(w["harness"], w["model"]) for w in hunts}) == 1
    assert hunts[0]["harness"] == "pi" and hunts[0]["model"] == "gateway/step-model-a"


def test_harness_modules_under_charter_600l_target() -> None:
    for rel in ("rds/compute/harness.py", "rds/compute/harness_route.py"):
        lines = len((ROOT / rel).read_text(encoding="utf-8").splitlines())
        assert lines <= 1_000, f"{rel} has {lines} lines > 1,000 Charter cap"
