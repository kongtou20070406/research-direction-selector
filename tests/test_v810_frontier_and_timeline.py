#!/usr/bin/env python3
"""v8.10.0 dual positive + negative tests for External Frontier Timeline,
Rolling 72h Timeline, upgraded rds_freshness, and Anti-Reinvention Pre-Check.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
if str(REPO_ROOT / "extras" / "ops") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "extras" / "ops"))

import doctor  # noqa: E402
from rds.memory import taste as experience_brief  # noqa: E402  # noqa: E402
import rds_cli  # noqa: E402
from rds.kernel import status as rds_freshness  # noqa: E402  # noqa: E402
from rds.memory import frontier as rds_frontier  # noqa: E402  # noqa: E402
from rds.kernel import profile as rds_profile  # noqa: E402  # noqa: E402
from rds.kernel import status as rds_status  # noqa: E402  # noqa: E402
from extras.ops.hub import markdown as research_hub_md  # noqa: E402  # noqa: E402


def _make_project(tmp_path: Path) -> Path:
    proj = tmp_path / "demo_proj"
    proj.mkdir(parents=True, exist_ok=True)
    (proj / ".rds").mkdir(exist_ok=True)
    (proj / "GOAL.md").write_text("# Demo Goal\nVerify recurrence stability.\n", encoding="utf-8")
    (proj / "STATUS.md").write_text("# Status\nBaseline ready.\n", encoding="utf-8")
    return proj


def test_frontier_crud_dedup_and_staleness(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    proj = _make_project(tmp_path)
    tgt = proj / ".rds" / "frontier.jsonl"
    profile = {"vault": None}
    monkeypatch.setattr(rds_profile, "load_profile", lambda *a, **k: dict(profile))

    # Empty state -> not stale, total=0
    empty_fr = rds_frontier.frontier_freshness(proj, profile=profile, today=_dt.date(2026, 12, 10))
    assert empty_fr["total"] == 0
    assert empty_fr["stale"] is False

    # Add paper + duplicate with arXiv version suffix -> must deduplicate to 1 row
    rds_frontier.add_frontier_entry(
        tgt,
        paper_id="arXiv:2612.13385",
        title="Recurrent 2-Step MoE",
        finding="2-step residual loop already scaled.",
        date="2026-12-08",
        track="demo",
        mechanism="2-step recurrent residual",
        impact="threat",
    )
    rds_frontier.add_frontier_entry(
        tgt,
        paper_id="2612.13385v2",
        title="Recurrent 2-Step MoE (v2)",
        finding="Updated verdict after v2 revision.",
        date="2026-12-08",
        track="demo",
        mechanism="2-step recurrent residual",
        impact="threat",
    )
    rows = rds_frontier.load_frontier(proj, profile=profile)
    assert len(rows) == 1
    assert rows[0]["title"] == "Recurrent 2-Step MoE (v2)"

    # Negative mutation: invalid impact raises ValueError
    with pytest.raises(ValueError):
        rds_frontier.add_frontier_entry(
            tgt, paper_id="arXiv:2612.99999", title="Bad", finding="Bad", impact="invalid_tag"
        )

    # Positive freshness within 14d
    fr_ok = rds_frontier.frontier_freshness(proj, profile=profile, stale_days=14, today=_dt.date(2026, 12, 10))
    assert fr_ok["stale"] is False
    assert fr_ok["total"] == 1

    # Negative staleness mutation: >14d old triggers STALE_FRONTIER
    stale_row = dict(rows[0])
    stale_row["date"] = "2026-11-10"
    stale_row["recorded_at"] = "2026-11-10"
    tgt.write_text(json.dumps(stale_row, ensure_ascii=False) + "\n", encoding="utf-8")
    fr_stale = rds_frontier.frontier_freshness(proj, profile=profile, stale_days=14, today=_dt.date(2026, 12, 10))
    assert fr_stale["stale"] is True
    assert fr_stale["age_days"] == 30

    # rds_status surfaces STALE_FRONTIER advisory
    st = rds_status.collect_status(proj)
    assert st["frontier"]["stale"] is True
    assert any("STALE_FRONTIER" in a for a in st["advisories"])


def test_scan_external_frontier_dedup_and_error_resilience(tmp_path: Path) -> None:
    proj = _make_project(tmp_path)
    tgt = proj / ".rds" / "frontier.jsonl"
    profile = {"vault": None}
    rds_frontier.add_frontier_entry(
        tgt,
        paper_id="arXiv:2612.11111",
        title="Known Paper",
        finding="Already tracked.",
        date="2026-11-01",
    )
    # Force stale recorded_at before scan
    row = rds_frontier.load_jsonl([tgt])[0]
    row["recorded_at"] = "2026-11-01"
    tgt.write_text(json.dumps(row, ensure_ascii=False) + "\n", encoding="utf-8")

    def fake_fetcher(query: str, *, days: int, max_results: int) -> list[dict]:
        return [
            {"id": "2612.11111v2", "title": "Known Paper v2", "date": "2026-12-09", "url": "https://arxiv.org/abs/2612.11111"},
            {"id": "arXiv:2612.22222", "title": "Brand New Trust Region", "date": "2026-12-10", "url": "https://arxiv.org/abs/2612.22222"},
        ]

    res = rds_frontier.scan_external_frontier("trust region", days=30, max_papers=5, project_root=proj, profile=profile, fetcher=fake_fetcher)
    assert res["backend"] == "custom"
    assert res["fetched_total"] == 2
    assert res["new_count"] == 1
    assert res["new_papers"][0]["id"] == "arXiv:2612.22222"
    assert not res["error"]
    # Scanning stamps frontier_meta.json so staleness clears
    fr_after = rds_frontier.frontier_freshness(proj, profile=profile)
    assert fr_after["stale"] is False

    # Negative: failing fetcher does not crash and reports error
    def broken_fetcher(query: str, *, days: int, max_results: int):
        raise RuntimeError("network offline")

    err_res = rds_frontier.scan_external_frontier("trust region", project_root=proj, profile=profile, fetcher=broken_fetcher)
    assert err_res["new_count"] == 0
    assert "network offline" in str(err_res["error"])


def test_freshness_nested_experiments_headline_and_turn1_brief(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    proj = _make_project(tmp_path)
    monkeypatch.setattr(rds_profile, "load_profile", lambda *a, **k: {"vault": None})
    status_p = proj / "STATUS.md"
    old_t = time.time() - 7200
    os.utime(status_p, (old_t, old_t))

    # Nested experiment JSON + markdown card newer than STATUS.md
    res_dir = proj / "experiments" / "20261210_recurrence" / "results"
    res_dir.mkdir(parents=True, exist_ok=True)
    res_json = res_dir / "probe_s42.json"
    res_json.write_text(json.dumps({"summary": "1-step 100%, 8-step 99.6% extrapolation"}), encoding="utf-8")

    cards_dir = proj / "cards"
    cards_dir.mkdir(exist_ok=True)
    card_md = cards_dir / "001_microscope.md"
    card_md.write_text("# Microscope Probe: 5-Layer Recurrence Diagnostics\nBody.\n", encoding="utf-8")

    rds_frontier.add_frontier_entry(
        proj / ".rds" / "frontier.jsonl",
        paper_id="arXiv:2612.33333",
        title="Isotropic Trust Region",
        finding="Soft trust region beats hard sphere projection.",
        date="2026-12-09",
        impact="reuse",
    )

    fr = rds_freshness.scan_freshness(proj)
    assert fr["stale"] is True
    rels = {a["path"]: a for a in fr["newer_artifacts"]}
    assert "experiments/20261210_recurrence/results/probe_s42.json" in rels
    assert "99.6%" in rels["experiments/20261210_recurrence/results/probe_s42.json"]["headline"]
    assert "cards/001_microscope.md" in rels
    assert "Microscope Probe" in rels["cards/001_microscope.md"]["headline"]

    # Turn-1 brief shows headline and external frontier timeline
    brief = experience_brief.build_brief(proj)
    assert "99.6%" in brief
    assert "前沿时间线" in brief
    assert "arXiv:2612.33333" in brief

    # Negative: once STATUS.md is touched newer than artifacts, stale becomes False
    now_t = time.time() + 10
    os.utime(status_p, (now_t, now_t))
    fr_clean = rds_freshness.scan_freshness(proj)
    assert fr_clean["stale"] is False
    assert fr_clean["newer_artifacts"] == []


def test_anti_reinvention_precheck_positive_and_negative(tmp_path: Path) -> None:
    proj = _make_project(tmp_path)
    vault = tmp_path / "vault"
    kb_dir = vault / "知识库" / "_数据"
    kb_dir.mkdir(parents=True, exist_ok=True)
    profile = {"vault": str(vault)}

    # Negative: empty project+vault emits NO_FRONTIER_LOG
    empty_chk = rds_frontier.check_anti_reinvention("soft trust region", project_root=proj, profile=profile)
    assert any("NO_FRONTIER_LOG" in a for a in empty_chk["advisories"])
    assert empty_chk["external_matches"] == []

    # Populate external frontier, internal KB dead-end, reusable package + experiments script, and tests/ (ignored)
    rds_frontier.add_frontier_entry(
        proj / ".rds" / "frontier.jsonl",
        paper_id="arXiv:2612.44444",
        title="Soft Trust Region for Deep Loops",
        finding="Outperforms hard sphere projection on deep recurrence.",
        mechanism="soft trust region isotropic regularizer",
        date="2026-12-09",
        impact="reuse",
    )
    (kb_dir / "demo_proj.jsonl").write_text(
        json.dumps({"id": "K-001", "kind": "dead_end", "statement": "Hard sphere projection collapses soft trust region gain", "status": "active"}) + "\n",
        encoding="utf-8",
    )
    exp_py = proj / "experiments" / "trust_region_probe.py"
    exp_py.parent.mkdir(parents=True, exist_ok=True)
    exp_py.write_text("# probe\n", encoding="utf-8")
    pkg_py = proj / "my_core_pkg" / "trust_region_core.py"
    pkg_py.parent.mkdir(parents=True, exist_ok=True)
    (pkg_py.parent / "__init__.py").write_text("", encoding="utf-8")
    pkg_py.write_text("# core\n", encoding="utf-8")
    test_py = proj / "tests" / "test_trust_region_dummy.py"
    test_py.parent.mkdir(parents=True, exist_ok=True)
    test_py.write_text("# test\n", encoding="utf-8")

    chk = rds_frontier.check_anti_reinvention("soft trust region", project_root=proj, profile=profile)
    assert len(chk["external_matches"]) == 1
    assert chk["external_matches"][0]["id"] == "arXiv:2612.44444"
    assert any(k["id"] == "K-001" for k in chk["internal_kb_matches"])
    assert "experiments/trust_region_probe.py" in chk["existing_scripts"]
    assert "my_core_pkg/trust_region_core.py" in chk["existing_scripts"]
    assert "tests/test_trust_region_dummy.py" not in chk["existing_scripts"]


def test_timeline_cli_colab_merge_and_hub_markdown(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    proj = _make_project(tmp_path)
    profile = {"vault": None}

    # CLI add with explicit --ts + exact duplicate suppression
    now_iso = _dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    rc1 = rds_cli.main([
        "timeline", "add", "Killed safe 350M scaling pivot",
        "--track", "demo", "--kind", "pivot", "--ts", now_iso, "--scope", "project", "--root", str(proj),
    ])
    rc2 = rds_cli.main([
        "timeline", "add", "Killed safe 350M scaling pivot",
        "--track", "demo", "--kind", "pivot", "--ts", now_iso, "--scope", "project", "--root", str(proj),
    ])
    assert rc1 == 0 and rc2 == 0
    tl_rows = rds_frontier.load_jsonl([proj / ".rds" / "timeline.jsonl"])
    assert len(tl_rows) == 1

    # Mock colab hub.db with real colab_hub schema and a recently finished job
    fake_hub = tmp_path / "colab_hub_home"
    fake_hub.mkdir()
    db_path = fake_hub / "hub.db"
    con = sqlite3.connect(str(db_path))
    con.execute(
        "CREATE TABLE jobs (id TEXT, name TEXT, project TEXT, status TEXT, allocated_gpu TEXT, "
        "gpus TEXT, finished_at TEXT, started_at TEXT, created_at TEXT, last_note TEXT)"
    )
    con.execute(
        "INSERT INTO jobs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("j1", "exp_probe_l4", "demo", "done", "L4", "L4", now_iso, now_iso, now_iso, "eval ok"),
    )
    con.commit()
    con.close()

    # Add frontier paper and build timeline
    rds_frontier.add_frontier_entry(
        proj / ".rds" / "frontier.jsonl",
        paper_id="arXiv:2612.55555",
        title="R>=2 Loop Bound",
        finding="Lower bound R>=2 prevents gate collapse.",
        date=_dt.date.today().isoformat(),
        impact="dead_end",
    )
    tl = rds_frontier.build_timeline(proj, hours=72, profile=profile, hub_home=fake_hub)
    sources = {e["source"] for e in tl["events"]}
    assert "timeline" in sources
    assert "external_frontier" in sources
    assert "colab" in sources

    # Hub Markdown overview renders frontier timeline section
    payload = {
        "generated_at": "2026-12-10 10:30",
        "projects": [],
        "colab": {"active": 0, "queued": 0, "gpu_running": [], "recent_finished": []},
        "frontier": tl,
        "quota": {},
        "kb_count": 0,
        "sessions": {},
    }
    md = research_hub_md.render_global_overview_md(payload)
    assert "## 前沿时间线" in md
    assert "arXiv:2612.55555" in md
    assert "Killed safe 350M scaling pivot" in md

    # CLI list & doctor check
    capsys.readouterr()
    rc3 = rds_cli.main(["frontier", "list", "--root", str(proj), "--json"])
    assert rc3 == 0
    out_data = json.loads(capsys.readouterr().out)
    assert out_data["freshness"]["total"] >= 1
    doc_status, doc_msg = doctor._check_frontier()
    assert doc_status in ("OK", "WARN")
    assert isinstance(doc_msg, str) and doc_msg
