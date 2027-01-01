#!/usr/bin/env python3
"""v8.11.0 dual positive + negative tests for portable async frontier/timeline worker,
cross-device auto-configuration, and generic balance-provider quota parsing.
"""
from __future__ import annotations

import datetime as _dt
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
for sub in (REPO_ROOT, REPO_ROOT / "scripts", REPO_ROOT / "extras" / "ops"):
    if str(sub) not in sys.path:
        sys.path.insert(0, str(sub))

import bootstrap  # noqa: E402
from rds.memory import taste as experience_brief  # noqa: E402  # noqa: E402
from rds.compute import quota as quota_router  # noqa: E402  # noqa: E402
import rds_cli  # noqa: E402
from rds.memory import frontier as rds_frontier  # noqa: E402  # noqa: E402
from rds.memory import frontier_align as fw  # noqa: E402  # noqa: E402
from rds.kernel import profile as rds_profile  # noqa: E402  # noqa: E402
import research_hub  # noqa: E402


def _make_project(tmp_path: Path) -> Path:
    proj = tmp_path / "portable_proj"
    proj.mkdir(parents=True, exist_ok=True)
    (proj / ".rds").mkdir(exist_ok=True)
    (proj / "GOAL.md").write_text("# Goal\nTest portable async frontier worker.\n", encoding="utf-8")
    (proj / "STATUS.md").write_text("# Status\nActive.\n", encoding="utf-8")
    return proj


def test_generic_balance_remaining_pct_and_surplus_routing() -> None:
    now = _dt.datetime(2026, 12, 10, 10, 0, tzinfo=_dt.timezone.utc)

    # Positive: generic balance provider with balanceParts `used` percent -> real remaining_pct & SURPLUS
    grant_entry = {
        "provider": "my-grant",
        "kind": "balance",
        "balance": "剩余 ¥4762.08 · 已用 4.8%",
        "balanceParts": [{"label": "剩余", "text": "¥4762.08"}, {"label": "已用", "text": "4.8%", "percent": 4.7585}],
    }
    assert quota_router.extract_balance_remaining_pct(grant_entry) == pytest.approx(95.2)
    sc = quota_router.score_account_entry(grant_entry, now=now)
    assert sc["available"] is True
    assert sc["remaining_pct"] == pytest.approx(95.2)
    assert sc["pace_status"] == "SURPLUS"
    assert sc["score"] == pytest.approx(105.0)

    # Positive: text-only English balance string ("used 20%")
    text_entry = {"provider": "openrouter", "kind": "balance", "balance": "$80.00 (used 20%)"}
    assert quota_router.extract_balance_remaining_pct(text_entry) == pytest.approx(80.0)

    # Negative: low-remaining balance (25% left) stays BALANCED, not SURPLUS; zero balance is EXHAUSTED
    low_entry = {"provider": "low-bal", "kind": "balance", "balance": "$25 · used 75%"}
    sc_low = quota_router.score_account_entry(low_entry, now=now)
    assert sc_low["pace_status"] == "BALANCED"
    assert sc_low["remaining_pct"] == pytest.approx(25.0)

    zero_entry = {"provider": "empty-bal", "kind": "balance", "balance": "¥0.00 · 已用 100%"}
    sc_zero = quota_router.score_account_entry(zero_entry, now=now)
    assert sc_zero["available"] is False
    assert sc_zero["pace_status"] == "EXHAUSTED"

    # Research tier selects surplus balance model ahead of slower balanced subscription
    prof = {
        "quota_pools": {
            "research": ["my-grant/research-xl", "other/std-model"],
        }
    }
    quotas = [
        grant_entry,
        {"provider": "other", "kind": "subscription", "windows": [{"name": "7d", "remaining": 50.0, "resetsAt": "2026-12-16T00:00:00Z"}]},
    ]
    sel = quota_router.select_model(
        "auto:research",
        profile=prof,
        quotas=quotas,
        online_models={"my-grant/research-xl", "other/std-model"},
        cooldowns={},
        now=now,
        allow_network=False,
    )
    assert sel["tier"] == "research"
    assert sel["selected"] == "my-grant/research-xl"

    # Hub formatting exposes real remaining_pct for balance progress bar
    rep = quota_router.build_quota_report(profile=prof, quotas=quotas, online_models={"my-grant/research-xl"}, cooldowns={}, now=now, allow_network=False)
    hub_q = research_hub.format_ai_quota(quotas, rep)
    grant_row = next(r for r in hub_q["accounts"] if r["provider"] == "my-grant")
    assert grant_row["remaining_pct"] == pytest.approx(95.2)
    assert grant_row["used_pct"] == pytest.approx(4.8)


def test_portable_worker_resolution_and_bootstrap_autoconfig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(rds_profile, "openai_http_credentials", lambda *a, **k: ("", "https://api.openai.com/v1", "gpt-4o-mini"))
    monkeypatch.setattr(rds_profile, "detect_provider_backend", lambda *a, **k: "openai-http")

    # 1. Offline / zero-config user degrades cleanly to deterministic fallback (no crash)
    tgt_off = fw.resolve_worker_target(profile={"models": {}, "quota_pools": {}}, allow_network=False)
    assert tgt_off["transport"] == "deterministic"

    # 2. Any user with OPENAI_API_KEY gets portable openai_http transport + profile.models.frontier-worker
    monkeypatch.setattr(rds_profile, "openai_http_credentials", lambda *a, **k: ("sk-test", "https://example.invalid/v1", "custom/small-model"))
    tgt_http = fw.resolve_worker_target(profile={"models": {"frontier-worker": "custom/research-model"}}, allow_network=False)
    assert tgt_http["transport"] == "openai_http"
    assert tgt_http["model"] == "custom/research-model"
    assert tgt_http["reason"] == "profile.models.frontier-worker"

    # 3. Bootstrap auto-configures models.frontier-worker & quota_pools.research without overwriting custom values
    prof_p = tmp_path / "profile.json"
    ptr_p = tmp_path / "profile_path"
    prof_p.write_text(
        json.dumps({
            "models": {"independent-reviewer": "vendor-x/model-r"},
            "quota_pools": {"review": ["vendor-x/model-r", "vendor-y/model-b"]},
            "local_resource_guard": {"auto_probed": True},
            "storage_guard": {"auto_probed": True},
        }),
        encoding="utf-8",
    )
    ptr_p.write_text(str(prof_p), encoding="utf-8")
    st, _, added = bootstrap.upgrade_local_profile(prof_p, pointer_path=ptr_p)
    assert st == "upgraded"
    saved = json.loads(prof_p.read_text(encoding="utf-8"))
    assert saved["models"]["frontier-worker"] == "vendor-x/model-r"
    assert saved["quota_pools"]["research"][0] == "vendor-x/model-r"
    assert any("frontier-worker" in a for a in added)

    # Re-running upgrade preserves custom override
    saved["models"]["frontier-worker"] = "user-custom/model-z"
    prof_p.write_text(json.dumps(saved), encoding="utf-8")
    bootstrap.upgrade_local_profile(prof_p, pointer_path=ptr_p)
    saved2 = json.loads(prof_p.read_text(encoding="utf-8"))
    assert saved2["models"]["frontier-worker"] == "user-custom/model-z"


def test_digest_frontier_and_timeline_positive_and_negative(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    proj = _make_project(tmp_path)
    profile = {"vault": None, "models": {"frontier-worker": "mock/research-model"}}
    monkeypatch.setattr(rds_profile, "load_profile", lambda *a, **k: dict(profile))

    def fake_fetcher(query: str, *, days: int, max_results: int) -> list[dict]:
        return [
            {
                "id": "arXiv:2612.77777",
                "date": "2026-12-09",
                "title": "Adaptive Halting on Deep Loops",
                "url": "https://arxiv.org/abs/2612.77777",
                "abstract": "Shows autonomous halting prevents latent drift across T=64 steps.",
            }
        ]

    # Positive: mocked LLM returns structured JSON -> saved into frontier.jsonl + status json
    def good_llm(prompt: str, target: dict) -> str:
        return json.dumps([
            {
                "id": "arXiv:2612.77777",
                "title": "Adaptive Halting on Deep Loops",
                "date": "2026-12-09",
                "url": "https://arxiv.org/abs/2612.77777",
                "impact": "reuse",
                "mechanism": "autonomous halting gate on fixed-evidence loop",
                "finding": "Prevents drift at T=64; directly reusable for halting design.",
            }
        ])

    res = fw.digest_frontier(
        "adaptive halting",
        days=30,
        project_root=proj,
        profile=profile,
        scope="project",
        fetcher=fake_fetcher,
        llm_caller=good_llm,
    )
    assert res["saved_count"] == 1
    assert res["entries"][0]["impact"] == "reuse"
    loaded = rds_frontier.load_frontier(proj, profile=profile)
    assert len(loaded) == 1 and loaded[0]["id"] == "arXiv:2612.77777"
    st = fw.read_digest_status(proj, "frontier")
    assert st["status"] == "done" and st["saved_count"] == 1

    # Negative: LLM raises exception + dry_run=True -> deterministic fallback, zero writes
    def bad_llm(prompt: str, target: dict) -> str:
        raise RuntimeError("upstream 503")

    def fake_fetcher2(query: str, *, days: int, max_results: int) -> list[dict]:
        return [{"id": "arXiv:2612.88888", "date": "2026-12-10", "title": "Fallback Paper", "url": "https://arxiv.org/abs/2612.88888", "abstract": "Concrete abstract."}]

    dry_res = fw.digest_frontier(
        "fallback",
        days=30,
        project_root=proj,
        profile=profile,
        scope="project",
        dry_run=True,
        fetcher=fake_fetcher2,
        llm_caller=bad_llm,
    )
    assert "503" in dry_res["llm_error"]
    assert dry_res["saved_count"] == 0
    assert len(dry_res["entries"]) == 1  # deterministic fallback kept candidate
    assert len(rds_frontier.load_frontier(proj, profile=profile)) == 1  # untouched by dry-run

    # Timeline digest positive + Turn-1 experience_brief surfaces async headline
    def tl_llm(prompt: str, target: dict) -> str:
        return json.dumps({
            "headline": "Adaptive halting paper matches our T=64 stability target.",
            "counter_intuitive": ["Halting outperforms hard norm clipping."],
            "collisions": ["Check arXiv:2612.77777 before new halting loss."],
            "next_checks": ["Run 1-seed halting probe on 5090."],
        })

    tl_res = fw.digest_timeline(hours=72, project_root=proj, profile=profile, llm_caller=tl_llm)
    assert "Adaptive halting" in tl_res["digest"]["headline"]
    brief = experience_brief.build_brief(proj)
    assert "[异步摘要" in brief
    assert "Adaptive halting" in brief

    # CLI status check returns exit 0
    capsys.readouterr()
    assert rds_cli.main(["frontier", "digest", "--status", "--root", str(proj), "--json"]) == 0
    st_out = json.loads(capsys.readouterr().out)
    assert st_out["status"] == "done"

    # Regression: dense today internal timeline entries must NOT crowd out older external frontier papers
    now_ts = _dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    for idx in range(15):
        rds_frontier.add_timeline_entry(proj / ".rds" / "timeline.jsonl", summary=f"dense event {idx}", track="demo", ts=now_ts)
    tl_balanced = rds_frontier.build_timeline(proj, hours=72, limit=6, profile=profile)
    assert any(e["source"] == "external_frontier" for e in tl_balanced["events"])
    assert any(e["source"] == "timeline" for e in tl_balanced["events"])

    # Pulse end-to-end (positive with vault rebuild + negative dry_run)
    vault = tmp_path / "pulse_vault"
    (vault / "知识库" / "_数据").mkdir(parents=True)
    pulse_res = fw.run_frontier_pulse(
        vault=vault,
        project_root=proj,
        topics=["demo:fallback"],
        profile={"vault": str(vault), "models": {"frontier-worker": "mock/research-model"}},
        fetcher=fake_fetcher2,
        llm_caller=lambda p, t: tl_llm(p, t) if "dual-track" in p else json.dumps([{
            "id": "arXiv:2612.88888", "title": "Fallback Paper", "date": "2026-12-10",
            "url": "https://arxiv.org/abs/2612.88888", "impact": "anchor",
            "mechanism": "pulse test mechanism", "finding": "Saved cleanly by pulse.",
        }]),
    )
    assert pulse_res["topics_run"] == 1
    assert pulse_res["papers_saved"] == 1
    assert pulse_res["hub_html"] and Path(pulse_res["hub_html"]).is_file()
    assert (vault / ".rds" / "frontier_pulse_last.json").is_file()

    pulse_dry = fw.run_frontier_pulse(
        vault=vault,
        project_root=proj,
        topics=["demo:fallback"],
        profile={"vault": str(vault)},
        dry_run=True,
        fetcher=fake_fetcher2,
        llm_caller=bad_llm,
    )
    assert pulse_dry["dry_run"] is True and pulse_dry["papers_saved"] == 0 and pulse_dry["hub_html"] == ""
