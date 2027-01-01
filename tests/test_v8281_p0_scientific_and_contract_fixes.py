"""Adversarial regression suite for v8.28.1 P0 scientific gates & P1 execution/routing contracts."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
SCRIPTS = ROOT / "scripts"
RG_SCRIPTS = ROOT / "skills" / "research-gate" / "scripts"
PW_SCRIPTS = ROOT / "skills" / "paper-write" / "scripts"
for _p in (str(SCRIPTS), str(RG_SCRIPTS), str(PW_SCRIPTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import check_routes  # noqa: E402
from rds.memory import taste as eb  # noqa: E402
import rds_cli  # noqa: E402
from rds.kernel import profile as rds_profile  # noqa: E402
from rds.doc import review_panel as rp  # noqa: E402
from rds.kernel import state as sessions  # noqa: E402
import skill_router as sr  # noqa: E402
import torch_guard  # noqa: E402


def test_torch_guard_blocks_detached_grad_tuple_divergence_and_signed_causal_cancellation():
    torch = pytest.importorskip("torch")
    x = torch.randn(4, 6)

    # P0-1a: f(x)=2x vs g(x)=(2x).detach() MUST FAIL backward parity (never silently skip!)
    r_det = torch_guard.check_parity(lambda t: 2.0 * t, lambda t: (2.0 * t).detach(), (x,), check_backward=True)
    assert r_det["ok"] is False
    assert any("Detached/mismatched gradient" in e for e in r_det["errors"]), r_det

    # P0-1b: both detached when check_backward=True MUST FAIL instead of silently succeeding
    r_both_det = torch_guard.check_parity(lambda t: (2.0 * t).detach(), lambda t: (2.0 * t).detach(), (x,), check_backward=True)
    assert r_both_det["ok"] is False
    assert any("No differentiable output" in e for e in r_both_det["errors"]), r_both_det

    # P0-1c: tuple outputs MUST check EVERY component (both forward & backward), not just y[0]!
    r_tup_fwd = torch_guard.check_parity(lambda t: (2.0 * t, 3.0 * t), lambda t: (2.0 * t, 4.0 * t), (x,))
    assert r_tup_fwd["ok"] is False and any("output[1]" in e for e in r_tup_fwd["errors"]), r_tup_fwd
    r_tup_bwd = torch_guard.check_parity(lambda t: (2.0 * t, 3.0 * t), lambda t: (2.0 * t, (3.0 * t).detach()), (x,))
    assert r_tup_bwd["ok"] is False and any("output[1]" in e for e in r_tup_bwd["errors"]), r_tup_bwd
    r_tup_ok = torch_guard.check_parity(lambda t: (2.0 * t, 3.0 * t), lambda t: (t + t, t * 3.0), (x,))
    assert r_tup_ok["ok"] is True, r_tup_ok

    # P0-1d: integer-input differentiable module (e.g. Embedding) with detached candidate MUST STILL FAIL!
    w_emb = torch.randn(5, 4, requires_grad=True)
    idx_in = torch.tensor([0, 2, 1], dtype=torch.long)
    r_int_det = torch_guard.check_parity(lambda i: w_emb[i], lambda i: w_emb[i].detach(), (idx_in,), check_backward=True)
    assert r_int_det["ok"] is False and any("Detached/mismatched gradient" in e for e in r_int_det["errors"]), r_int_det

    # P0-2: signed-cancellation causal leak [a_{t+1}, -a_{t+1}] has zero .sum() grad but MUST FAIL via random probes!
    s = torch.randn(2, 4)
    a = torch.randn(2, 5, 3)

    def _cancelling_leak(_st, act):
        nxt = torch.roll(act, shifts=-1, dims=1)
        return torch.cat([nxt, -nxt], dim=-1)

    c_leak = torch_guard.check_causal_blindness(_cancelling_leak, s, a)
    assert c_leak["ok"] is False and c_leak["max_future_grad_leak"] > 0.1, c_leak

    # P0-2b: detached output AND mixed (causal_diff, detached_future_leak) MUST BOTH FAIL!
    c_det = torch_guard.check_causal_blindness(lambda _st, act: act.detach(), s, a)
    assert c_det["ok"] is False and any("Detached time-indexed" in e for e in c_det["errors"]), c_det
    c_mix = torch_guard.check_causal_blindness(lambda _st, act: (act, torch.roll(act, shifts=-1, dims=1).detach()), s, a)
    assert c_mix["ok"] is False and c_mix["max_future_grad_leak"] > 0.1, c_mix
    assert any("Detached time-indexed output[1]" in e for e in c_mix["errors"]), c_mix

    # P0-2c: int/bool threshold future leaks on zero actions MUST FAIL without crashing (paired +/- perturbation + float32 cast)
    a_zero = torch.zeros(1, 2, 1)
    c_int_leak = torch_guard.check_causal_blindness(lambda _st, act: (act, (act.roll(-1, 1) > 0).long()), s[:1], a_zero)
    assert c_int_leak["ok"] is False and c_int_leak["max_future_grad_leak"] >= 1.0, c_int_leak
    c_int64_leak = torch_guard.check_causal_blindness(lambda _st, act: (act, (1 << 24) + (act.roll(-1, 1) > 0).long()), s[:1], a_zero)
    assert c_int64_leak["ok"] is False and c_int64_leak["max_future_grad_leak"] >= 1.0, c_int64_leak
    c_bool_leak = torch_guard.check_causal_blindness(lambda _st, act: (act, act.roll(-1, 1) > 0), s[:1], a_zero)
    assert c_bool_leak["ok"] is False and c_bool_leak["max_future_grad_leak"] >= 1.0, c_bool_leak
    c_bool_ok = torch_guard.check_causal_blindness(lambda _st, act: (act, act > 0), s[:1], a_zero)
    assert c_bool_ok["ok"] is True, c_bool_ok

    # Causal multi-output tuple remains ok=True
    c_ok = torch_guard.check_causal_blindness(lambda _st, act: (torch.cumsum(act, dim=1), act * 2.0), s, a)
    assert c_ok["ok"] is True, c_ok


def test_code_bundle_collision_free_secret_redaction_and_verify_dry_run_missing_fails(tmp_path: Path):
    # Two files with identical basename MUST NOT overwrite each other, and secrets/home paths MUST be redacted
    d1, d2 = tmp_path / "pkg_a", tmp_path / "pkg_b"
    d1.mkdir(); d2.mkdir()
    f1 = d1 / "worker.py"
    f2 = d2 / "worker.py"
    fake_home = "/U" + "sers/alice/secret/run"
    f1.write_text('TOKEN = "sk-1234567890abcdefghij123456"\nX = 1\n', encoding="utf-8")
    f2.write_text(f'HOME = "{fake_home}"\nX = 2\n', encoding="utf-8")
    man = rp.prepare_code_bundle([f1, f2], out_dir=tmp_path / "bundle")
    assert man["file_count"] == 2
    assert len(set(man["files"])) == 2
    assert len(man["redacted_files"]) == 2
    for rel in man["files"]:
        txt = (tmp_path / "bundle" / "code" / rel).read_text(encoding="utf-8")
        assert "sk-1234567890" not in txt and fake_home not in txt
        assert "<REDACTED_" in txt

    # `rds verify --code <missing> --dry-run` MUST fail (nonzero exit + ok=False)
    rc = rds_cli.main(["verify", str(tmp_path), "--code", str(tmp_path / "does_not_exist"), "--dry-run", "--json"])
    assert rc != 0

    # Recheck diff_warnings preserved on real non-dry-run error summary AND git diff secrets scrubbed before runner prompt
    import subprocess as _sp
    prior_f = tmp_path / "prior_audit.json"
    prior_f.write_text(json.dumps({
        "ok": True, "clean": False, "git_rev": "deadbeefdeadbeef",
        "issues": [{"id": "C1", "severity": "critical", "where": "a.py", "summary": "bug"}],
    }), encoding="utf-8")
    non_git = tmp_path / "plain_code_dir"
    non_git.mkdir()
    (non_git / "m.py").write_text("x = 1\n", encoding="utf-8")
    err_runner = lambda cmd, **kw: _sp.CompletedProcess(cmd, 1, "", "runner error")
    re_err = rp.run_code_audit([non_git], out_dir=tmp_path / "re_err_out", recheck_from=prior_f, runner=err_runner, dry_run=False)
    assert re_err["ok"] is False and re_err["diff_warnings"], re_err

    # Real git repo diff containing secret token MUST be redacted before reaching reviewer prompt
    grepo = tmp_path / "git_code"
    grepo.mkdir()
    _sp.run(["git", "-C", str(grepo), "init", "-q"], check=True)
    _sp.run(["git", "-C", str(grepo), "config", "user.email", "t@example.com"], check=True)
    _sp.run(["git", "-C", str(grepo), "config", "user.name", "T"], check=True)
    (grepo / "m.py").write_text("x = 1\n", encoding="utf-8")
    _sp.run(["git", "-C", str(grepo), "add", "m.py"], check=True)
    _sp.run(["git", "-C", str(grepo), "commit", "-q", "-m", "init"], check=True)
    base_sha = _sp.check_output(["git", "-C", str(grepo), "rev-parse", "HEAD"], text=True).strip()
    (grepo / "m.py").write_text('x = 2\nKEY = "sk-abcdefghijklmnopqrstuvwxyz123456"\n', encoding="utf-8")
    prior_g = tmp_path / "prior_git.json"
    prior_g.write_text(json.dumps({
        "ok": True, "clean": False, "git_rev": base_sha,
        "issues": [{"id": "C1", "severity": "critical", "where": "m.py", "summary": "bug"}],
    }), encoding="utf-8")
    seen_prompts: list[str] = []
    def _cap_runner(cmd, **kw):
        seen_prompts.append(str(kw.get("input") or ""))
        out = json.dumps({"soundness_5": 5, "summary": "ok", "resolved_ids": ["C1"], "still_open_ids": [], "issues": [], "later": []})
        return _sp.CompletedProcess(cmd, 0, out, "")
    re_ok = rp.run_code_audit([grepo], out_dir=tmp_path / "re_git_out", recheck_from=prior_g, runner=_cap_runner, dry_run=False)
    assert re_ok["ok"] is True and seen_prompts
    assert "sk-abcdef" not in seen_prompts[0] and "<REDACTED_SECRET>" in seen_prompts[0]


def test_cli_ask_flags_sessions_flags_brief_beliefs_delta_and_unified_routing(tmp_path: Path, capsys):
    # 1. One-shot `rds ask --async` rejects cleanly instead of silently ignoring
    rc_async = rds_cli.main(["ask", "--repo", str(tmp_path), "--async", "hello"])
    assert rc_async == 2
    assert "--thread" in capsys.readouterr().err

    # 2. `sessions.py` honors --project, --task, --owner, and --cascade release
    assert sessions.main(["--repo", str(tmp_path), "claim", "lead", "--project", "p1", "--task", "ablate", "--owner", "pi", "--scope", "src"]) == 0
    assert sessions.main(["--repo", str(tmp_path), "claim", "lead:sub1", "--owner", "lead", "--scope", "eval"]) == 0
    listed = sessions.list_sessions(tmp_path)
    lead_rec = next(r for r in listed if r["session"] == "lead")
    assert lead_rec["project"] == "p1" and lead_rec["task"] == "ablate" and lead_rec["owner"] == "pi"
    capsys.readouterr()
    assert sessions.main(["--repo", str(tmp_path), "release", "lead", "--cascade"]) == 0
    rel = json.loads(capsys.readouterr().out)
    assert set(rel["released_ids"]) == {"lead", "lead:sub1"}
    assert sessions.list_sessions(tmp_path) == []

    # 3. `experience_brief.py` emits updated BELIEFS.md (not unchanged NOTEBOOK.md) when BELIEFS changes
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "BELIEFS.md").write_text("# Beliefs\nInitial belief alpha.\n", encoding="utf-8")
    (proj / "NOTEBOOK.md").write_text("# Notebook\nStatic notebook beta.\n", encoding="utf-8")
    sid = "belief-delta-test"
    b1 = eb.build_brief(proj, prompt="check", session_id=sid, delta_only=True)
    assert "Initial belief alpha" in b1
    (proj / "BELIEFS.md").write_text("# Beliefs\nRevised belief gamma.\n", encoding="utf-8")
    b2 = eb.build_brief(proj, prompt="check", session_id=sid, delta_only=True)
    assert "Revised belief gamma" in b2 and "Static notebook beta" not in b2

    # 4. Unified routing: CJK-ASCII boundary (`帮我改latex排版`) matches identically in skill_router and check_routes
    assert sr.match_trigger_patterns([r"\blatex\b"], "帮我改latex排版")
    assert check_routes.check_trigger_non_collisions(ROOT / "skills") == []

    # 5. Version metadata synced with pyproject.toml and >= 8.28.1
    import tomllib
    rds_profile.current_rds_version.cache_clear()
    ver = rds_profile.current_rds_version(str(ROOT))
    pyproj_ver = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    assert ver == pyproj_ver and tuple(int(x) for x in ver.split(".")[:3]) >= (8, 28, 1)
