"""v7.12.0 tests: quota-aware multi-subscription router, 429 automatic failover & lean-swarm brief."""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

_TEST_HYP_TMP = tempfile.TemporaryDirectory(prefix="rds_v712_hyp_")
os.environ["HYPOTHESIS_STORAGE_DIRECTORY"] = _TEST_HYP_TMP.name
hypothesis = pytest.importorskip("hypothesis")
from hypothesis import configuration as _hc, given, settings, strategies as st  # noqa: E402

_hc.set_hypothesis_home_dir(Path(_TEST_HYP_TMP.name))

ROOT = Path(__file__).resolve().parents[1]
_PROP_SETTINGS = settings(max_examples=50, derandomize=True, database=None, deadline=None)


def _load(rel: str, name: str):
    path = ROOT / rel
    parent = str(path.parent)
    if parent not in sys.path:
        sys.path.insert(0, parent)
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


qr = _load("scripts/quota_router.py", "v712_quota_router")
rds_profile = _load("scripts/rds_profile.py", "v712_rds_profile")
rds_cli = _load("scripts/rds_cli.py", "v712_rds_cli")

_NOW = dt.datetime(2026, 12, 7, 13, 30, 0, tzinfo=dt.timezone.utc)


def _sample_quotas() -> list[dict]:
    return [
        {
            "provider": "cursor",
            "kind": "subscription",
            "plan": "Premium",
            "user": "u1",
            "windows": [{"name": "Weekly", "remaining": 92.3, "resetsAt": "2026-12-09T02:55:00Z", "aside": True}],
            "lastServedAt": "2026-12-07T01:00:00Z",
        },
        {
            "provider": "codex",
            "kind": "subscription",
            "plan": "prolite",
            "user": "u1",
            "windows": [{"name": "7 days", "remaining": 19.0, "resetsAt": "2026-12-10T07:00:00Z"}],
            "lastServedAt": "2026-12-07T05:00:00Z",
        },
        {
            "provider": "codex",
            "kind": "subscription",
            "plan": "plus",
            "user": "u2",
            "windows": [
                {"name": "5 hours", "remaining": 100.0, "resetsAt": "2026-12-07T18:00:00Z"},
                {"name": "7 days", "remaining": 100.0, "resetsAt": "2026-12-14T05:00:00Z"},
            ],
            "lastServedAt": "2026-11-13T08:00:00Z",
        },
        {
            "provider": "workbuddy",
            "kind": "subscription",
            "plan": "Free",
            "user": "u_free",
            "windows": [{"name": "Total credits", "remaining": 0.0, "resetsAt": "2026-12-31T00:00:00Z"}],
            "lastServedAt": "2026-12-07T05:00:00Z",
        },
        {
            "provider": "workbuddy",
            "kind": "subscription",
            "plan": "Pro",
            "user": "u_pro",
            "windows": [{"name": "Total credits", "remaining": 55.4, "resetsAt": "2026-12-26T04:00:00Z"}],
            "lastServedAt": "2026-11-29T11:00:00Z",
        },
        {
            "provider": "stepthesis",
            "kind": "balance",
            "balance": "¥999.30",
            "balanceSplit": [{"text": "¥999.30", "expires": "2027-01-07T00:00:00+08:00"}],
            "lastServedAt": "2026-12-06T05:00:00Z",
        },
    ]


def _sample_profile() -> dict:
    return {
        "quota_routing": True,
        "quota_pools": {
            "coding": ["cursor/model-code", "codex/model-code", "stepthesis/model-rev", "workbuddy/model-fast"],
            "review": ["stepthesis/model-rev", "codex/model-code", "cursor/model-rev", "workbuddy/model-fast"],
            "math": ["codex/model-math", "stepthesis/model-rev", "codex/model-code"],
            "fast": ["workbuddy/model-fast", "cursor/model-code"],
        },
    }


def test_quota_router_prioritizes_expiring_subscriptions_and_flags_idle_accounts():
    prof = _sample_profile()
    quotas = _sample_quotas()
    online = {
        "cursor/model-code", "cursor/model-rev", "codex/model-code",
        "codex/model-math", "stepthesis/model-rev", "workbuddy/model-fast",
    }

    sel_code = qr.select_model("auto:coding", profile=prof, quotas=quotas, online_models=online, cooldowns={}, now=_NOW, allow_network=False)
    assert sel_code["selected"] == "cursor/model-code"
    assert "codex/model-code" in sel_code["fallbacks"]

    sel_rev = qr.select_model("auto:review", profile=prof, quotas=quotas, online_models=online, cooldowns={}, now=_NOW, allow_network=False)
    assert sel_rev["selected"] == "stepthesis/model-rev"
    assert "codex/model-code" in sel_rev["fallbacks"]

    sel_math = qr.select_model("auto:math", profile=prof, quotas=quotas, online_models=online, cooldowns={}, now=_NOW, allow_network=False)
    assert sel_math["selected"] == "codex/model-math"

    # Multi-account aggregation uses healthy sibling (WorkBuddy Pro 55.4% beats Free 0%) & flags idle accounts
    summary = qr.summarize_providers(quotas, cooldowns={}, now=_NOW)
    assert summary["providers"]["workbuddy"]["available"] is True
    assert summary["providers"]["workbuddy"]["remaining_pct"] == pytest.approx(55.4)
    idle_provs = {a["provider"] for a in summary["idle_high_quota_accounts"]}
    assert {"codex", "workbuddy"} <= idle_provs
    exp_provs = {e["provider"] for e in summary["expiring_soon"]}
    assert {"cursor", "stepthesis"} <= exp_provs


@_PROP_SETTINGS
@given(
    rem_soon=st.floats(min_value=35.0, max_value=100.0, allow_nan=False, allow_infinity=False),
    rem_far=st.floats(min_value=35.0, max_value=100.0, allow_nan=False, allow_infinity=False),
)
def test_prop_expiring_subscription_outranks_same_or_lower_far_subscription(rem_soon: float, rem_far: float):
    """Invariant: a zero-remaining provider is NEVER available; expiring <=2d beats equal far-horizon remaining."""
    zero_entry = {"provider": "empty", "kind": "subscription", "windows": [{"name": "7d", "remaining": 0.0}]}
    assert qr.score_account_entry(zero_entry, now=_NOW)["available"] is False

    soon_entry = {
        "provider": "soon",
        "kind": "subscription",
        "windows": [{"name": "Weekly", "remaining": rem_soon, "resetsAt": "2026-12-09T00:00:00Z"}],
    }
    far_entry = {
        "provider": "far",
        "kind": "subscription",
        "windows": [{"name": "Monthly", "remaining": min(rem_soon, rem_far), "resetsAt": "2026-12-30T00:00:00Z"}],
    }
    s_soon = qr.score_account_entry(soon_entry, now=_NOW)
    s_far = qr.score_account_entry(far_entry, now=_NOW)
    assert s_soon["available"] is True and s_far["available"] is True
    assert s_soon["score"] > s_far["score"]


def test_run_agent_exec_automatic_429_failover_and_cooldown(tmp_path, monkeypatch):
    cache_dir = tmp_path / "quota_cache"
    monkeypatch.setenv("RDS_QUOTA_CACHE_DIR", str(cache_dir))
    prof_path = tmp_path / "profile.json"
    prof_path.write_text(json.dumps(_sample_profile()), encoding="utf-8")
    monkeypatch.setenv("RDS_PROFILE", str(prof_path))

    # Populate cached quotas/models so failover resolves offline cleanly
    cache_dir.mkdir(parents=True)
    (cache_dir / "quota_cache.json").write_text(
        json.dumps({
            "ts": 9999999999.0,
            "quotas": _sample_quotas(),
            "models": ["cursor/model-code", "codex/model-code", "stepthesis/model-rev"],
        }),
        encoding="utf-8",
    )

    seen_models: list[str] = []

    def fake_runner(cmd, **kwargs):
        m = cmd[cmd.index("-m") + 1]
        seen_models.append(m)
        if m == "cursor/model-code":
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="HTTP 429 RESOURCE_EXHAUSTED")
        out_p = Path(cmd[cmd.index("-o") + 1])
        out_p.write_text("ok-from-fallback\n", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

    out_file = tmp_path / "out.md"
    base_cmd = ["codex", "exec", "-m", "cursor/model-code", "-o", str(out_file), "-"]
    proc = rds_profile.run_agent_exec(
        base_cmd,
        prompt="hello",
        cwd=tmp_path,
        model="cursor/model-code",
        sandbox="workspace-write",
        out_file=out_file,
        runner=fake_runner,
        backend="magpie",
    )
    assert proc.returncode == 0
    assert seen_models == ["cursor/model-code", "codex/model-code"]
    assert out_file.read_text(encoding="utf-8").strip() == "ok-from-fallback"

    # Cooldown persisted: subsequent selection skips 429'd cursor provider automatically
    cd = qr.load_cooldowns()
    assert "cursor" in cd
    next_pick = qr.select_model(
        "auto:coding",
        profile=_sample_profile(),
        quotas=_sample_quotas(),
        online_models={"cursor/model-code", "codex/model-code", "stepthesis/model-rev"},
        cooldowns=cd,
        now=_NOW,
        allow_network=False,
    )
    assert next_pick["selected"] == "codex/model-code"


def test_rds_quota_cli_ai_json_and_zero_cache_residue(capsys):
    assert qr._unwrap_quota_payload({"data": [{"provider": "cursor"}]}) == [{"provider": "cursor"}]
    assert qr._unwrap_quota_payload([{"provider": "codex"}]) == [{"provider": "codex"}]
    assert rds_cli.main(["quota", "--ai"]) == 0
    parsed = json.loads(capsys.readouterr().out)
    assert "recommended" in parsed and "swarm_policy" in parsed and "mode" in parsed
    assert not (ROOT / ".hypothesis").exists()


def test_burn_rate_pacing_three_states_and_burst_velocity_override():
    quotas = _sample_quotas()
    summary = qr.summarize_providers(quotas, cooldowns={}, now=_NOW, snapshots=[])

    # Codex ProLite (19% left, 2.7d of 7d left at _NOW) -> active over-burn CONSERVE with pace ~2.7x
    prolite = next(a for a in summary["conserve_alerts"] if a["provider"] == "codex" and a["plan"] == "prolite")
    assert prolite["pace_ratio"] is not None and prolite["pace_ratio"] > 2.5
    assert prolite["eta_empty_days"] is not None and prolite["eta_empty_days"] < 1.5

    # Cursor (92.3% left, 1.9d of 7d left) -> SURPLUS with ~90% projected waste
    assert summary["providers"]["cursor"]["pace_status"] == "SURPLUS"
    assert summary["providers"]["cursor"]["projected_waste_pct"] >= 85.0

    # StepThesis prepaid balance (30d left) -> SURPLUS with daily target
    assert summary["providers"]["stepthesis"]["pace_status"] == "SURPLUS"
    assert summary["providers"]["stepthesis"]["daily_target"] is not None

    # WorkBuddy Pro (55.4% left, idle 7.8d) -> dormant account is BALANCED, not false CONSERVE
    assert summary["providers"]["workbuddy"]["pace_status"] == "BALANCED"

    # Short-term burst override: exact midpoint 7d cycle (50% left, 3.5d to reset -> pace 1.0x BALANCED),
    # but burned 12% in last 1h -> burst velocity overrides to CONSERVE!
    calm_entry = {
        "provider": "burstprov",
        "kind": "subscription",
        "user": "u1",
        "windows": [{"name": "7 days", "used": 50.0, "remaining": 50.0, "resetsAt": "2026-12-11T01:30:00Z"}],
    }
    assert qr.score_account_entry(calm_entry, now=_NOW, snapshots=[])["pace_status"] == "BALANCED"
    one_hr_ago = _NOW.timestamp() - 3600.0
    burst_snap = [{
        "ts": one_hr_ago,
        "accounts": {"burstprov|u1|7 days": {"rem": 62.0, "resetsAt": "2026-12-11T01:30:00Z"}},
    }]
    burst_scored = qr.score_account_entry(calm_entry, now=_NOW, snapshots=burst_snap)
    assert burst_scored["pace_status"] == "CONSERVE"
    assert burst_scored["recent_pct_per_hour"] == pytest.approx(12.0, rel=0.05)
    assert burst_scored["recent_eta_hours"] == pytest.approx(4.2, abs=0.2)

    # Reset-boundary guard: mismatched resetsAt must NOT fabricate burn rate
    stale_cycle_snap = [{
        "ts": one_hr_ago,
        "accounts": {"burstprov|u1|7 days": {"rem": 90.0, "resetsAt": "2026-12-07T13:00:00Z"}},
    }]
    assert qr.score_account_entry(calm_entry, now=_NOW, snapshots=stale_cycle_snap)["recent_pct_per_hour"] is None


def test_advisory_default_preserves_static_models_and_stays_quiet_when_balanced(tmp_path, monkeypatch):
    prof_advisory = {
        "quota_routing": False,
        "models": {"engineering-worker": "static-gold-model"},
        "quota_pools": {"coding": ["cursor/model-code", "codex/model-code"]},
    }
    prof_path = tmp_path / "profile.json"
    prof_path.write_text(json.dumps(prof_advisory), encoding="utf-8")
    monkeypatch.setenv("RDS_PROFILE", str(prof_path))
    # Plan A: default advisory mode NEVER silently swaps static role model
    assert qr.routing_mode(prof_advisory) == "advisory"
    assert rds_profile.role_model("engineering-worker") == "static-gold-model"
    # Quiet-when-balanced: zero prompt lines when all providers are BALANCED with no alerts
    balanced_q = [{
        "provider": "codex",
        "kind": "subscription",
        "user": "u1",
        "windows": [{"name": "7 days", "used": 50.0, "remaining": 50.0, "resetsAt": "2026-12-11T01:30:00Z"}],
        "lastServedAt": "2026-12-07T12:00:00Z",
    }]
    assert qr.brief_quota_lines(prof_advisory, quotas=balanced_q, online_models={"codex/model-code"}, cooldowns={}, now=_NOW, snapshots=[]) == []
    # Actionable signal emits 1 concise advisory telemetry line
    lines = qr.brief_quota_lines(prof_advisory, quotas=_sample_quotas(), online_models={"cursor/model-code", "codex/model-code"}, cooldowns={}, now=_NOW, snapshots=[])
    assert len(lines) == 1 and "建议模式" in lines[0] and "过速告警" in lines[0] and "富裕待消纳" in lines[0]


@_PROP_SETTINGS
@given(
    rem=st.floats(min_value=5.0, max_value=95.0, allow_nan=False, allow_infinity=False),
    days_left=st.floats(min_value=1.0, max_value=6.0, allow_nan=False, allow_infinity=False),
)
def test_prop_pacing_classification_matches_burn_budget_invariant(rem: float, days_left: float):
    """Invariant: active 7-day account burning >1.35x sustainable pace is CONSERVE; <0.45x with >=35% waste is SURPLUS."""
    resets_at = (_NOW + dt.timedelta(days=days_left)).isoformat()
    entry = {
        "provider": "p",
        "kind": "subscription",
        "user": "u",
        "windows": [{"name": "7 days", "used": 100.0 - rem, "remaining": rem, "resetsAt": resets_at}],
        "lastServedAt": _NOW.isoformat(),
    }
    scored = qr.score_account_entry(entry, now=_NOW, snapshots=[])
    pr = scored["pace_ratio"]
    pw = scored["projected_waste_pct"]
    assert pr is not None and pw is not None
    if pr > 1.35:
        assert scored["pace_status"] == "CONSERVE"
    elif pr < 0.45 and pw >= 35.0:
        assert scored["pace_status"] == "SURPLUS"
