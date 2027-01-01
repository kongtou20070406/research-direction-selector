"""Dual positive & negative tests for RDS v8.7.0 freshness radar, shared-root sub-line KBs, and KB supersession."""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import os
import sys
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
SCRIPTS_DIR = REPO_ROOT / "scripts"
OPS_DIR = REPO_ROOT / "extras" / "ops"
for _d in (SCRIPTS_DIR, OPS_DIR):
    if str(_d) not in sys.path:
        sys.path.insert(0, str(_d))

import doctor  # noqa: E402
from rds.memory import taste as experience_brief  # noqa: E402  # noqa: E402
from rds.kernel import status as rds_freshness  # noqa: E402  # noqa: E402
from rds.kernel import status as rds_status  # noqa: E402  # noqa: E402
from rds.memory import taste as rds_taste  # noqa: E402  # noqa: E402
import research_hub  # noqa: E402
from extras.ops.hub import markdown as research_hub_md  # noqa: E402  # noqa: E402


def _load_knowledge():
    p = REPO_ROOT / "skills" / "research-gate" / "scripts" / "knowledge.py"
    spec = importlib.util.spec_from_file_location("_test_v87_knowledge", p)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _touch_age(path: Path, hours_ago: float) -> Path:
    ts = time.time() - hours_ago * 3600.0
    os.utime(path, (ts, ts))
    return path


def _write_jsonl(path: Path, rows: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8", newline="\n")
    return path


def _make_entry(
    eid: str,
    *,
    statement: str,
    kind: str = "primitive",
    source: str = "alpha-lab",
    date: str | None = None,
    status: str = "active",
    superseded_by: str = "",
    tags: list[str] | None = None,
) -> dict:
    row = {
        "id": eid,
        "kind": kind,
        "statement": statement,
        "scope": "scaling",
        "evidence": ["cards/001.md"],
        "source": source,
        "date": date or dt.date.today().isoformat(),
        "status": status,
        "tags": list(tags or ["scaling", "core"]),
    }
    if superseded_by:
        row["superseded_by"] = superseded_by
    return row


def _build_fixture_repo_and_vault(tmp_path: Path, *, stale: bool = True):
    proj = tmp_path / "alpha-lab"
    proj.mkdir(parents=True, exist_ok=True)
    vault = tmp_path / "vault"
    data_dir = vault / "知识库" / "_数据"
    data_dir.mkdir(parents=True)

    (proj / "GOAL.md").write_text("# Alpha Lab Goal\nMinimize generalization error under fixed compute.\n", encoding="utf-8")
    (proj / "NOTEBOOK.md").write_text("# Notebook\n- Current Focus: scaling core experiments\n", encoding="utf-8")
    status_md = proj / "STATUS.md"
    status_md.write_text("# Status\n- 当前主攻：125M scaling baseline\n", encoding="utf-8")

    # Shared-root registry with primary project + active sub-line + archived sub-line
    reg = {
        "alpha-lab": {"root": str(proj), "status": "active", "library": "alpha-lib"},
        "beta-line": {"root": str(proj), "status": "active", "library": "beta-lib"},
        "gamma-old": {"root": str(proj), "status": "archived", "library": "gamma-lib"},
    }
    (data_dir / "项目.json").write_text(json.dumps(reg, ensure_ascii=False), encoding="utf-8")

    today = dt.date.today().isoformat()
    old_date = (dt.date.today() - dt.timedelta(days=14)).isoformat()

    root_kb = _write_jsonl(
        data_dir / "alpha-lab.jsonl",
        [
            _make_entry("K-001", statement="反默认认知：旧版 125M 方案出现崩溃，需要核验。", kind="dead_end", source="alpha-lab", date=old_date),
            _make_entry(
                "K-002",
                statement="反默认认知：已被新实验推翻的旧结论。",
                kind="dead_end",
                source="alpha-lab",
                date=old_date,
                status="active",
                superseded_by="beta-line:K-001",
            ),
        ],
    )
    sub_kb = _write_jsonl(
        data_dir / "beta-line.jsonl",
        [
            _make_entry("K-001", statement="反默认认知：beta-line 125M 新配方稳定收敛并通过门禁。", kind="primitive", source="beta-line", date=today),
        ],
    )
    _write_jsonl(
        data_dir / "gamma-old.jsonl",
        [_make_entry("K-001", statement="反默认认知：已归档支线不应被自动加载。", kind="dead_end", source="gamma-old", date=today)],
    )

    # Primary artifacts across distinct buckets + burst + noise
    cards_dir = proj / "cards"
    cards_dir.mkdir()
    card = cards_dir / "010_scaling.md"
    card.write_text("# Card 010\n", encoding="utf-8")

    exp_docs = proj / "experiments" / "run_01" / "docs"
    exp_docs.mkdir(parents=True)
    tech_doc = exp_docs / "design_v2.md"
    tech_doc.write_text("# Design v2\n", encoding="utf-8")

    sprint = proj / "research_outputs" / "sprint_a"
    sprint.mkdir(parents=True)
    for i in range(5):
        p = sprint / f"report_{i}.md"
        p.write_text(f"# Report {i}\n", encoding="utf-8")
        _touch_age(p, 0.5 + i * 0.1 if stale else 10.0 + i)
    noise = sprint / "prompt_draft.md"
    noise.write_text("prompt noise", encoding="utf-8")
    _touch_age(noise, 0.1)

    hub_state = vault / ".rds" / "hub_state.json"
    hub_state.parent.mkdir(parents=True, exist_ok=True)
    hub_state.write_text(json.dumps({"generated_at": "2026-12-08 20:00", "vault_root": str(vault), "projects": [], "programs": [], "knowledge": [], "colab": {}, "ai_quota": {}}), encoding="utf-8")

    if stale:
        _touch_age(status_md, 20.0)
        _touch_age(proj / "NOTEBOOK.md", 36.0)
        _touch_age(root_kb, 30.0)
        _touch_age(hub_state, 18.0)
        _touch_age(card, 4.0)
        _touch_age(tech_doc, 2.0)
        _touch_age(sub_kb, 3.0)
    else:
        _touch_age(card, 12.0)
        _touch_age(tech_doc, 12.0)
        _touch_age(sub_kb, 12.0)
        _touch_age(root_kb, 10.0)
        _touch_age(status_md, 0.1)
        _touch_age(proj / "NOTEBOOK.md", 0.1)
        _touch_age(hub_state, 0.05)

    prof = {"vault": str(vault)}
    return proj, vault, prof


def test_freshness_positive_stale_bucket_diversification_and_kb_lag(tmp_path: Path):
    proj, _, prof = _build_fixture_repo_and_vault(tmp_path, stale=True)
    shared = rds_freshness.discover_shared_root_projects(proj, profile=prof)
    names = [e["name"] for e in shared]
    assert names == ["alpha-lab", "beta-line"]  # archived gamma-old excluded

    fr = rds_freshness.scan_freshness(proj, profile=prof, lag_hours=1.0, max_newer=4)
    assert fr["stale"] is True
    assert fr["ref_ledger"] == "STATUS.md"
    assert fr["ref_lag_hours"] >= 18.0
    assert fr["hub_stale"] is True
    assert fr["shared_sublines"] == ["beta-line"]
    assert any("beta-line.jsonl" in x and "alpha-lab.jsonl" in x for x in fr["kb_lag"])

    paths = [a["path"] for a in fr["newer_artifacts"]]
    kinds = {a["kind"] for a in fr["newer_artifacts"]}
    assert len(paths) == 4
    # Bucket diversification ensures sprint burst of 5 reports does not drown out card/doc/sub-line KB
    assert kinds == {"report", "doc", "kb", "card"}
    assert not any("prompt_draft.md" in p for p in paths)
    assert any("010_scaling.md" in p for p in paths)
    assert any("design_v2.md" in p for p in paths)
    assert any("KB/beta-line.jsonl" in p for p in paths)


def test_freshness_negative_when_ledgers_and_hub_are_current(tmp_path: Path):
    proj, _, prof = _build_fixture_repo_and_vault(tmp_path, stale=False)
    fr = rds_freshness.scan_freshness(proj, profile=prof, lag_hours=1.0, max_newer=4)
    assert fr["stale"] is False
    assert fr["hub_stale"] is False
    assert fr["newer_artifacts"] == []
    assert fr["kb_lag"] == []
    assert fr["summary_line"] == ""


def test_taste_discovers_subline_kb_dedups_by_source_and_excludes_superseded(tmp_path: Path):
    proj, _, prof = _build_fixture_repo_and_vault(tmp_path, stale=True)
    kb_files = rds_taste.discover_kb_files(project_root=proj, profile=prof)
    stems = [p.stem for p in kb_files]
    assert "alpha-lab" in stems
    assert "beta-line" in stems
    assert "gamma-old" not in stems

    anchors = rds_taste.select_empirical_anchors(query="125M scaling", project_root=proj, profile=prof, limit=5)
    # Superseded K-002 excluded even though status=="active"
    assert not any(a["id"] == "K-002" for a in anchors)
    # Same numeric ID K-001 across two sources does NOT collide; recent beta-line ranks #1
    pairs = [(a["source"], a["id"]) for a in anchors]
    assert ("beta-line", "K-001") in pairs
    assert ("alpha-lab", "K-001") in pairs
    assert pairs[0] == ("beta-line", "K-001")
    assert anchors[0]["date"] == dt.date.today().isoformat()

    block = rds_taste.build_taste_block(query="125M scaling", project_root=proj, profile=prof, compact=True, anchor_limit=2)
    assert f"beta-line:K-001 [primitive · {dt.date.today().isoformat()}]" in block


def test_experience_brief_freshness_warning_and_delta_positive_and_negative(tmp_path: Path):
    proj, vault, prof = _build_fixture_repo_and_vault(tmp_path, stale=True)
    prof_file = tmp_path / "profile.json"
    prof_file.write_text(json.dumps(prof), encoding="utf-8")

    sid = f"v87-test-{int(time.time() * 1000)}"
    brief = experience_brief.build_brief(proj, prompt="125M scaling", profile_path=prof_file, session_id=sid)
    assert "[台账过期告警]" in brief
    assert "010_scaling.md" in brief
    assert "beta-line:K-001" in brief
    assert "K-002" not in brief

    # Negative delta: unchanged state returns empty string
    assert experience_brief.build_brief(proj, prompt="125M scaling", profile_path=prof_file, session_id=sid, delta_only=True) == ""

    # Positive delta: newer primary artifact triggers freshness delta alert
    newer_card = proj / "cards" / "011_breakthrough.md"
    newer_card.write_text("# Breakthrough\n", encoding="utf-8")
    _touch_age(newer_card, 0.01)
    delta = experience_brief.build_brief(proj, prompt="125M scaling", profile_path=prof_file, session_id=sid, delta_only=True)
    assert "[台账过期告警]" in delta
    assert "011_breakthrough.md" in delta

    # Negative fresh case: fresh repo emits no staleness alert
    fresh_proj, _, fresh_prof = _build_fixture_repo_and_vault(tmp_path / "fresh_case", stale=False)
    fresh_prof_file = tmp_path / "fresh_profile.json"
    fresh_prof_file.write_text(json.dumps(fresh_prof), encoding="utf-8")
    fresh_brief = experience_brief.build_brief(fresh_proj, prompt="125M", profile_path=fresh_prof_file)
    assert "[台账过期告警]" not in fresh_brief


def test_rds_status_doctor_and_hub_md_freshness_positive_and_negative(tmp_path: Path):
    proj, vault, prof = _build_fixture_repo_and_vault(tmp_path, stale=True)
    st = rds_status.collect_status(proj, vault=vault)
    assert st["hub"] is not None  # regression check: _load_hub_md_mod imports research_hub_md_fmt cleanly
    assert st["freshness"]["stale"] is True
    assert any(a.startswith("STALE_LEDGER:") for a in st["advisories"])
    assert any(a.startswith("STALE_HUB:") for a in st["advisories"])
    assert any("Stale top-level ledger" in d for d in st["top_defects"])

    retro_rows = dict((k, (s, d)) for k, s, d in doctor.run_project_retro(proj))
    assert retro_rows["freshness"][0] == "WARN"

    # Obsidian Markdown callout positive & negative
    md_stale = research_hub_md.render_project_md(
        {"name": "alpha-lab", "mode": "solve", "root": str(proj), "freshness": st["freshness"]},
        {"generated_at": "2026-12-09 17:00", "projects": [], "programs": [], "knowledge": [], "colab": {}},
        vault,
        frontmatter={"type": "rds-project"},
    )
    assert "> [!caution] 台账滞后提醒" in md_stale
    assert "子线知识库领先" in md_stale

    fresh_proj, fresh_vault, _ = _build_fixture_repo_and_vault(tmp_path / "fresh_status", stale=False)
    st_ok = rds_status.collect_status(fresh_proj, vault=fresh_vault)
    assert st_ok["freshness"]["stale"] is False
    assert not any(a.startswith("STALE_LEDGER:") for a in st_ok["advisories"])
    assert not any(a.startswith("STALE_HUB:") for a in st_ok["advisories"])
    retro_ok = dict((k, (s, d)) for k, s, d in doctor.run_project_retro(fresh_proj))
    assert retro_ok["freshness"][0] == "OK"

    md_ok = research_hub_md.render_project_md(
        {"name": "alpha-lab", "mode": "solve", "root": str(fresh_proj), "freshness": st_ok["freshness"]},
        {"generated_at": "2026-12-09 17:00", "projects": [], "programs": [], "knowledge": [], "colab": {}},
        fresh_vault,
        frontmatter={"type": "rds-project"},
    )
    assert "台账滞后提醒" not in md_ok


def test_knowledge_supersede_cli_and_hub_filtering_positive_and_negative(tmp_path: Path):
    km = _load_knowledge()
    kb_path = _write_jsonl(
        tmp_path / "demo.jsonl",
        [
            _make_entry("K-010", statement="Old dead-end claim for 125M baseline.", kind="dead_end", source="demo"),
            _make_entry("K-011", statement="Current active primitive for 125M scaling.", kind="primitive", source="demo"),
        ],
    )

    # Negative: unknown ID raises KeyError and leaves file untouched
    before = kb_path.read_text(encoding="utf-8")
    with pytest.raises(KeyError):
        km.supersede_entry(kb_path, "K-999", superseded_by="beta:K-001")
    assert kb_path.read_text(encoding="utf-8") == before

    # Positive: CLI supersede marks entry superseded, passes check, hides from search & hub loader
    rc = km.main(["supersede", str(kb_path), "K-010", "--by", "beta:K-001", "--reason", "replaced by v3 milestone"])
    assert rc == 0
    rows = km.load(kb_path)
    assert km.check(rows) == []
    k10 = next(r for r in rows if r["id"] == "K-010")
    assert k10["status"] == "superseded"
    assert k10["superseded_by"] == "beta:K-001"
    assert k10["superseded_reason"] == "replaced by v3 milestone"

    hits = km.search([kb_path], "125M")
    assert [h["id"] for h in hits] == ["K-011"]

    # research_hub._load_knowledge also filters out superseded_by entries
    vault = tmp_path / "hub_vault"
    dd = vault / "知识库" / "_数据"
    dd.mkdir(parents=True)
    (dd / "demo.jsonl").write_text(kb_path.read_text(encoding="utf-8"), encoding="utf-8")
    hub_items = research_hub._load_knowledge(vault)
    assert [it["id"] for it in hub_items] == ["K-011"]
