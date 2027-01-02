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
for _p in (str(SCRIPTS), str(RG_SCRIPTS), str(PW_SCRIPTS), str(ROOT / "tests" / "helpers")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import routes_check as check_routes  # noqa: E402
import rds_cli  # noqa: E402
from rds.kernel import profile as rds_profile  # noqa: E402
from rds.doc import review as rp  # noqa: E402
from rds.kernel import state as sessions  # noqa: E402
import skill_router as sr  # noqa: E402
import torch_guard  # noqa: E402


def test_torch_guard_blocks_detached_grad_and_signed_causal_cancellation():
    torch = pytest.importorskip("torch")
    # P0-2: signed-cancellation causal leak [a_{t+1}, -a_{t+1}] has zero .sum() grad but MUST FAIL via random probes! (`check_parity` retired in PR #551)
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
    for rel in man["files"]:
        txt = (tmp_path / "bundle" / "code" / rel).read_text(encoding="utf-8")
        assert "sk-1234567890" not in txt and fake_home not in txt
        assert "<REDACTED_SECRET>" in txt or "<HOST_PATH>" in txt

    # `rds verify --code <missing> --dry-run` MUST fail (nonzero exit + ok=False)
    rc = rds_cli.main(["verify", str(tmp_path), "--code", str(tmp_path / "does_not_exist"), "--dry-run", "--json"])
    assert rc != 0


def test_cli_ask_flags_sessions_flags_brief_beliefs_delta_and_unified_routing(tmp_path: Path, capsys):
    # 1. One-shot `rds ask --async` rejects cleanly instead of silently ignoring
    rc_async = rds_cli.main(["ask", "--repo", str(tmp_path), "--async", "hello"])
    assert rc_async == 2
    assert "retired" in capsys.readouterr().err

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

    # 4. Unified routing: CJK-ASCII boundary (`帮我改latex排版`) matches identically in skill_router and check_routes
    assert sr.match_trigger_patterns([r"\blatex\b"], "帮我改latex排版")
    assert check_routes.check_trigger_non_collisions(ROOT / "skills") == []

    # 5. Version metadata synced with pyproject.toml and >= 8.28.1
    import tomllib
    rds_profile.current_rds_version.cache_clear()
    ver = rds_profile.current_rds_version(str(ROOT))
    pyproj_ver = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    assert ver == pyproj_ver and tuple(int(x) for x in ver.split(".")[:3]) >= (8, 28, 1)
