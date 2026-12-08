"""Dual positive & negative tests for RDS v8.3 canonical hub_state.json -> Obsidian MD + HTML + AI `rds status`."""

from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _p in (str(ROOT / "extras" / "ops"), str(ROOT / "scripts")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import rds_status  # noqa: E402
import research_hub  # noqa: E402
import research_hub_md  # noqa: E402


def _make_sample_vault(tmp_path: Path) -> tuple[Path, Path, Path]:
    vault = tmp_path / "vault"
    data = vault / "知识库" / "_数据"
    data.mkdir(parents=True)

    proj_a = tmp_path / "proj_alpha"
    (proj_a / "runs" / "r01").mkdir(parents=True)
    (proj_a / "GOAL.md").write_text("# Goal\nProve recurrent stability under O(L) memory.\n", encoding="utf-8")
    (proj_a / "STATUS.md").write_text("- 当前主攻：核验 50M 因果干预探针\n", encoding="utf-8")
    (proj_a / "program.json").write_text(json.dumps({
        "north_star": {"id": "NS-01", "statement": "Shared recurrent core generalizes across depth"},
        "focus": ["P1"],
        "propositions": [
            {"id": "P1", "title": "Zero-residual fixed point (rho < 1)", "status": "confirmed"},
            {"id": "P2", "title": "50M causal intervention (<2% params)", "status": "partial"},
            {"id": "P3", "title": "Dense unconstrained MLP", "status": "falsified"},
            {"id": "P4", "title": "Synthetic toy OOD", "status": "out_of_domain"},
        ],
    }, ensure_ascii=False), encoding="utf-8")
    (proj_a / "runs" / "r01" / "run_spec.sealed.json").write_text(json.dumps({
        "run_id": "r01", "proposition": "P2", "sealed_at": "2026-12-08T10:00:00Z",
        "eval_hash": "abc12345def67890", "pass_line": "r2>=0.90", "falsify_line": "r2<0.70",
    }), encoding="utf-8")

    proj_b = tmp_path / "proj_beta"
    proj_b.mkdir()
    (proj_b / "NOTEBOOK.md").write_text("# Notebook\n- Base BetaModel reaches 35.51 dB on Bench-S.\n- Next: verify cross-backbone transfer.\n", encoding="utf-8")
    (proj_b / "paper_gate_report.md").write_text("# paper_gate\nerrors 0 | sorry 1 | warnings 2 | fixes 0\n", encoding="utf-8")

    # Existing stale agent-written overview (MUST be cleanly overwritten with zero stale residue)
    lib_b = vault / "Beta成果库"
    lib_b.mkdir()
    (lib_b / research_hub_md.PROJECT_HOME_MD).write_text(
        "# Beta 旧版摘要\n\n这是过时的 Agent 旧摘要，刷新后不应继续残留。\n",
        encoding="utf-8",
    )
    # Existing legacy machine-generated overview (should be replaced cleanly by fenced block)
    lib_a = vault / "Alpha成果库"
    lib_a.mkdir()
    (lib_a / research_hub_md.PROJECT_HOME_MD).write_text(
        "---\ngenerated_by: demo-proj/scripts/merge_obsidian_achievements.py\n---\n旧机器碎片内容。\n",
        encoding="utf-8",
    )

    (data / "项目.json").write_text(json.dumps({
        "alpha": {"role": "research", "status": "active", "mode": "program", "root": str(proj_a), "library": "Alpha成果库", "description": "Alpha study"},
        "beta": {"role": "research", "status": "active", "mode": "paper", "deadline": "2026-12-30", "root": str(proj_b), "library": "Beta成果库", "description": "Beta paper"},
    }, ensure_ascii=False), encoding="utf-8")
    (data / "colab_hub_state.json").write_text(json.dumps({
        "updated": "2026-12-08 20:00:00", "total_cu": 1234.5, "active_vms": 1, "running_total": 1, "queued_total": 0,
        "accounts": [{"name": "acct1", "primary": True, "vms": 1, "balance": 1234.5, "rate": 10.0}],
        "jobs": [{"id": "j1", "project": "alpha", "name": "50m_probe", "status": "running", "gpu": "L4", "account": "acct1"}],
    }, ensure_ascii=False), encoding="utf-8")
    (data / "alpha.jsonl").write_text(json.dumps({
        "id": "K-100", "kind": "dead_end",
        "statement": "[反默认认知] 去掉零残差对消会漂移——默认直觉：靠门控就够了。最新认知：必须显式对消（成本 $/1M tok）。",
        "evidence": ["r01"], "date": "2026-12-08", "status": "active",
    }, ensure_ascii=False) + "\n", encoding="utf-8")
    return vault, proj_a, proj_b


def test_single_snapshot_projects_identically_to_md_html_and_ai_status(tmp_path):
    vault, proj_a, proj_b = _make_sample_vault(tmp_path)
    out_html = research_hub.write_hub(vault, today=dt.date(2026, 12, 8))
    assert out_html.is_file()

    # 1. Canonical hub_state.json exists and normalizes versioned north_star + four-state counts
    state = research_hub_md.load_hub_state(vault)
    assert state is not None and state["schema"] == "rds-hub-state/v1"
    pg = state["programs"][0]
    assert pg["north_star"] == "Shared recurrent core generalizes across depth"
    assert pg["counts"] == {"confirmed": 1, "unproven": 1, "falsified": 1, "out_of_domain": 1, "retired": 0}

    # 2. Global Obsidian Markdown views exist with wiki-links, YAML frontmatter, and anti-default tags
    ov_md = (vault / research_hub_md.OVERVIEW_MD).read_text(encoding="utf-8")
    kb_md = (vault / research_hub_md.KB_INDEX_MD).read_text(encoding="utf-8")
    assert "type: rds-hub" in ov_md and "[[Alpha成果库/00-总览（先看这页）\\|alpha]]" in ov_md
    assert "✅1 ⏳1 ❌1 🧭1" in ov_md and "1234.5 CU" in ov_md and "`50m_probe`" in ov_md
    assert "#rds/anti-default" in kb_md and "K-100" in kb_md and r"\$/1M tok" in kb_md

    # 3. Pure-overwrite projection + valid Obsidian syntax (foldable callout, no raw <details>, escaped bare `<`)
    beta_md = (vault / "Beta成果库" / research_hub_md.PROJECT_HOME_MD).read_text(encoding="utf-8")
    assert "generated_by: rds/hub" in beta_md
    assert "这是过时的 Agent 旧摘要" not in beta_md
    assert "Base BetaModel reaches 35.51 dB" in beta_md
    assert "errors 0 | sorry 1 | warnings 2 | fixes 0" in beta_md

    alpha_md = (vault / "Alpha成果库" / research_hub_md.PROJECT_HOME_MD).read_text(encoding="utf-8")
    assert "旧机器碎片内容" not in alpha_md
    assert "<details>" not in alpha_md and "> [!note]- 展开其余 3 条命题" in alpha_md
    assert "(rho &lt; 1)" in alpha_md and "(&lt;2% params)" in alpha_md
    assert "eval_hash=abc12345def67890" in alpha_md and "✅ 已证实" in alpha_md and "⏳ 待证" in alpha_md

    # 4. Second refresh stays idempotent and drops any transient edits cleanly
    beta_path = vault / "Beta成果库" / research_hub_md.PROJECT_HOME_MD
    beta_path.write_text(beta_md + "\n## 过期临时内容\n不应保留。\n", encoding="utf-8")
    research_hub.write_hub(vault, today=dt.date(2026, 12, 8))
    beta_after = beta_path.read_text(encoding="utf-8")
    assert "过期临时内容" not in beta_after and "Base BetaModel reaches 35.51 dB" in beta_after

    # 5. HTML renders four-state labels and guard summary
    html_txt = out_html.read_text(encoding="utf-8")
    assert "已证实" in html_txt and "待证" in html_txt and "超域" in html_txt

    # 6. AI `rds status --ai --all` reads the EXACT same hub_state.json
    st = rds_status.collect_status(proj_a, vault=vault, include_all=True)
    assert st["hub"] is not None
    assert st["hub"]["compute"]["colab_cu"] == 1234.5
    assert st["hub"]["compute"]["running_total"] == 1
    assert st["hub"]["current_project"]["name"] == "alpha"
    assert st["hub"]["current_project"]["four_state"]["confirmed"] == 1
    assert len(st["hub"]["all_projects"]) == 2
    assert Path(st["hub"]["vault_overview_md"]).name == research_hub_md.OVERVIEW_MD


def test_rds_status_degrades_gracefully_on_corrupt_or_missing_hub_state(tmp_path):
    proj = tmp_path / "p"
    proj.mkdir()
    vault = tmp_path / "bad_vault"
    (vault / ".rds").mkdir(parents=True)
    (vault / ".rds" / "hub_state.json").write_text("{not valid json", encoding="utf-8")

    st = rds_status.collect_status(proj, vault=vault)
    assert st["hub"] is None and st["project_root"] == str(proj.resolve())
