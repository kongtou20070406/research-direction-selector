"""Dual positive + negative tests for v9.8.0 Math + Systems/Infra general-research foundation."""

from __future__ import annotations

import datetime as _dt
import io
import json
import re
import sys
import urllib.error
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
PAPER_SCRIPTS = ROOT / "skills" / "paper-write" / "scripts"
for _p in (str(SCRIPTS), str(PAPER_SCRIPTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import bootstrap  # noqa: E402
import paper_gate  # noqa: E402
import paper_narrative_checks  # noqa: E402
import rds_domains  # noqa: E402
import rds_frontier  # noqa: E402
import rds_frontier_align as fa  # noqa: E402
import rds_status  # noqa: E402
import rds_workspace  # noqa: E402
import section_brief  # noqa: E402


def test_domain_normalization_and_precedence(tmp_path: Path) -> None:
    assert rds_domains.SUPPORTED_DOMAINS == ("ml", "math", "systems", "science", "general")
    assert rds_domains.normalize_domain(None) == "ml"
    assert rds_domains.normalize_domain("") == "ml"
    assert rds_domains.normalize_domain("infra") == "systems"
    assert rds_domains.normalize_domain("compiler") == "systems"
    assert rds_domains.normalize_domain("theory") == "math"
    assert rds_domains.normalize_domain("TCS") == "math"
    assert rds_domains.normalize_domain("physics") == "science"
    assert rds_domains.normalize_domain("dl") == "ml"
    assert rds_domains.normalize_domain("unknown_xyz") == "ml"
    with pytest.raises(ValueError, match="unsupported domain"):
        rds_domains.normalize_domain("astrology", strict=True)

    proj = tmp_path / "proj"
    paper = proj / "paper"
    (proj / ".agents").mkdir(parents=True)
    paper.mkdir(parents=True)
    (proj / ".agents" / "brief.json").write_text(json.dumps({"project": "p", "domain": "math"}), encoding="utf-8")
    assert rds_domains.resolve_project_domain(paper) == "math"
    assert rds_domains.resolve_project_domain(paper, gate_cfg={"domain": "infra"}) == "systems"


def test_init_project_math_systems_and_invalid_domain(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(bootstrap.rds_profile, "profile_str", lambda *a, **k: "")

    # Math domain project
    math_dir = tmp_path / "spectral_proof"
    rc_m = bootstrap.main(["--init-project", str(math_dir), "--mode", "program", "--domain", "math"])
    assert rc_m == 0
    brief_m = json.loads((math_dir / ".agents" / "brief.json").read_text(encoding="utf-8"))
    res_m = json.loads((math_dir / "RESULTS.json").read_text(encoding="utf-8"))
    goal_m = (math_dir / "GOAL.md").read_text(encoding="utf-8")
    nb_m = (math_dir / "NOTEBOOK.md").read_text(encoding="utf-8")
    assert brief_m["domain"] == "math" and res_m["domain"] == "math"
    for field in ("statement", "domain", "quantifier_order", "assumptions", "evidence_standard", "completion_standard"):
        assert f"`{field}`" in goal_m
    assert "What this does NOT prove" in goal_m
    assert "Verified Lemmas & Surviving Invariants" in nb_m
    ws_m = rds_workspace.discover_workspace(math_dir, include_git=False)
    assert ws_m["domain"] == "math"
    st_m = rds_status.collect_status(math_dir)
    assert st_m["domain"] == "math"

    # Systems/Infra alias project
    sys_dir = tmp_path / "kv_scheduler"
    rc_s = bootstrap.main(["--init-project", str(sys_dir), "--mode", "probe", "--domain", "infra"])
    assert rc_s == 0
    brief_s = json.loads((sys_dir / ".agents" / "brief.json").read_text(encoding="utf-8"))
    goal_s = (sys_dir / "GOAL.md").read_text(encoding="utf-8")
    nb_s = (sys_dir / "NOTEBOOK.md").read_text(encoding="utf-8")
    assert brief_s["domain"] == "systems"
    assert "Correctness oracle" in goal_s and "Tail latency" in goal_s
    assert "Verified Bottlenecks" in nb_s

    # Default ML remains 100% backward compatible
    ml_dir = tmp_path / "ml_default"
    rc_ml = bootstrap.main(["--init-project", str(ml_dir), "--mode", "probe"])
    assert rc_ml == 0
    assert json.loads((ml_dir / ".agents" / "brief.json").read_text(encoding="utf-8"))["domain"] == "ml"
    assert "PyTorch" in json.loads((ml_dir / ".agents" / "brief.json").read_text(encoding="utf-8"))["checklist"]

    # Negative: invalid domain fails cleanly with exit 2
    bad_dir = tmp_path / "bad_dom"
    assert bootstrap.main(["--init-project", str(bad_dir), "--domain", "astrology"]) == 2
    assert not (bad_dir / ".agents" / "brief.json").exists()


def test_openalex_stdlib_fetcher_and_cross_domain_scan(tmp_path: Path, monkeypatch) -> None:
    assert rds_frontier.normalize_paper_id("https://doi.org/10.1145/3600006.3613147") == "doi:10.1145/3600006.3613147"
    assert rds_frontier.normalize_paper_id("https://doi.org/10.48550/arXiv.2601.12345") == "arxiv:2601.12345"
    assert rds_frontier.normalize_paper_id("https://openalex.org/W4390123456") == "openalex:w4390123456"
    assert rds_frontier.normalize_paper_id("arXiv:2601.12345v2") == "arxiv:2601.12345"

    recent_d = (_dt.date.today() - _dt.timedelta(days=15)).isoformat()
    stale_d = (_dt.date.today() - _dt.timedelta(days=800)).isoformat()
    payload = {
        "results": [
            {
                "id": "https://openalex.org/W4390123456",
                "doi": "https://doi.org/10.1145/3600006.3613147",
                "title": "Tail-Optimal GPU Memory Allocator",
                "publication_date": recent_d,
                "abstract_inverted_index": {"We": [0], "cut": [1], "p99": [2], "latency.": [3]},
                "primary_location": {"landing_page_url": "https://dl.acm.org/doi/10.1145/3600006.3613147", "source": {"display_name": "SOSP"}},
                "ids": {},
            },
            {
                "id": "https://openalex.org/W4390999999",
                "doi": None,
                "title": "Old Out-of-Window Work",
                "publication_date": stale_d,
                "abstract_inverted_index": {"Old": [0]},
                "primary_location": {},
                "ids": {},
            },
            {
                "id": "https://openalex.org/W4390888888",
                "doi": None,
                "title": "Sharp Spectral Obstruction",
                "publication_date": recent_d,
                "abstract_inverted_index": {"Sharp": [0], "lower": [1], "bound.": [2]},
                "primary_location": {"landing_page_url": "https://openalex.org/W4390888888", "source": {"display_name": "Annals"}},
                "ids": {},
            },
        ]
    }

    class _FakeResp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr("urllib.request.urlopen", lambda req, timeout=20: _FakeResp(json.dumps(payload).encode("utf-8")))
    rows = rds_frontier.fetch_openalex_recent("tail latency allocator", days=180, max_results=5, domain="systems")
    assert len(rows) == 2
    assert rows[0]["id"] == "doi:10.1145/3600006.3613147"
    assert rows[0]["abstract"] == "We cut p99 latency."
    assert rows[0]["venue"] == "SOSP"
    assert rows[1]["id"] == "openalex:w4390888888"

    # Cross-domain scan merges OpenAlex + arXiv cleanly and degrades gracefully if one fails
    monkeypatch.setattr(rds_frontier, "_find_paper_search_script", lambda: None)
    monkeypatch.setattr(
        rds_frontier,
        "fetch_arxiv_recent",
        lambda q, **k: [{"id": "arXiv:2601.55555", "date": recent_d, "title": "ArXiv Systems Paper", "url": "https://arxiv.org/abs/2601.55555", "source": "arxiv"}],
    )
    proj = tmp_path / "sys_proj"
    (proj / ".agents").mkdir(parents=True)
    (proj / ".agents" / "brief.json").write_text(json.dumps({"project": "sys", "domain": "systems"}), encoding="utf-8")
    scan = rds_frontier.scan_external_frontier("gpu allocator", days=180, max_papers=5, project_root=proj, profile={"vault": None})
    assert scan["domain"] == "systems"
    assert scan["backend"] == "openalex+arxiv_stdlib"
    assert scan["error"] == ""
    assert [p["id"] for p in scan["new_papers"]] == ["doi:10.1145/3600006.3613147", "openalex:w4390888888", "arXiv:2601.55555"]

    # Graceful degradation when arXiv errors out while OpenAlex succeeds
    def _boom(*a, **k):
        raise urllib.error.URLError("offline arxiv")

    monkeypatch.setattr(rds_frontier, "fetch_arxiv_recent", _boom)
    scan_oa_only = rds_frontier.scan_external_frontier("gpu allocator", days=180, max_papers=5, project_root=proj, profile={"vault": None})
    assert scan_oa_only["backend"] == "openalex_stdlib"
    assert scan_oa_only["error"] == ""
    assert scan_oa_only["new_count"] == 2


def test_frontier_align_math_systems_triggers_and_doi_allowlist(tmp_path: Path, monkeypatch) -> None:
    assert fa.should_trigger_alignment("证明一个新的下界并检查反例") is True
    assert fa.should_trigger_alignment("propose a new scheduler to cut tail latency on OSDI 2026 baselines") is True
    assert fa.should_trigger_alignment("fix typo in theorem 2") is False

    (tmp_path / ".agents").mkdir(parents=True)
    (tmp_path / ".agents" / "brief.json").write_text(json.dumps({"project": "sys", "domain": "systems"}), encoding="utf-8")
    monkeypatch.setattr(rds_frontier, "fetch_arxiv_recent", lambda *a, **k: [])
    monkeypatch.setattr(
        rds_frontier,
        "scan_external_frontier",
        lambda *a, **k: {
            "new_papers": [
                {
                    "id": "doi:10.1145/3600006.3613147",
                    "title": "Tail-Optimal Allocator",
                    "date": "2026-02-01",
                    "abstract": "Cuts p99 latency.",
                    "url": "https://doi.org/10.1145/3600006.3613147",
                    "source": "openalex",
                }
            ],
            "known_total": 0,
        },
    )

    def _caller(prompt, target, **kw):
        if '"queries"' in prompt:
            assert "Systems & Infrastructure" in prompt
            return json.dumps({"queries": ["tail latency allocator"]}), ""
        return json.dumps({
            "sota_horizon": "doi:10.1145/3600006.3613147 cuts p99 while doi:10.9999/ghost.1 fails.",
            "field_relation": "extendable",
            "must_cite_baselines": [
                {"id": "doi:10.1145/3600006.3613147", "title": "Real"},
                {"id": "openalex:W99999999", "title": "Ghost"},
            ],
            "open_gap_to_win": "Handles dynamic workloads.",
            "new_papers_to_save": [
                {"id": "doi:10.1145/3600006.3613147", "finding": "Real allocator"},
                {"id": "doi:10.9999/ghost.1", "finding": "Hallucinated"},
            ],
        }), ""

    rec = fa.align_frontier("new scheduler for tail latency", project_root=tmp_path, max_papers=4, auto_save=True, caller=_caller, allow_network=True, profile={"vault": None})
    assert rec["domain"] == "systems"
    assert [b["id"] for b in rec["alignment"]["must_cite_baselines"]] == ["doi:10.1145/3600006.3613147"]
    assert rec["saved_ids"] == ["doi:10.1145/3600006.3613147"]
    assert "[unverified-ref]" in rec["alignment"]["sota_horizon"]
    assert "doi:10.9999/ghost.1" in rec["rejected_hallucinated_ids"]
    assert "openalex:w99999999" in rec["rejected_hallucinated_ids"]


def test_domain_aware_paper_gate_and_section_brief(tmp_path: Path) -> None:
    tex = r"""
\documentclass{article}
\begin{document}
\begin{abstract}
We prove a sharp bound with 95\% CI [0.1, 0.3] and p < 0.01 across operators.
\end{abstract}
\section{Introduction}
We evaluate Whole-network ERFs on BenchmarkX and bound convergence in $O(m \log m)$ steps.
\end{document}
"""
    # ML default triggers ALL 5 signals
    ml_res = paper_narrative_checks.check_narrative_texts([("main.tex", tex)], cfg={"domain": "ml"})
    ml_warns = "\n".join(ml_res["warnings"])
    for code in ("NARR-ABS-CI", "NARR-ABS-PVAL", "PAGE1-SUBJECT-ELLIPSIS", "INTRO-DANGLING-SYMBOL", "PAGE1-ORPHAN-CONTRAST"):
        assert code in ml_warns, f"Expected {code} under ml, got:\n{ml_warns}"

    # Math domain exempts ML-only CI/p-val/dataset-owner alerts while preserving dangling symbols & orphan contrasts
    math_res = paper_narrative_checks.check_narrative_texts([("main.tex", tex)], cfg={"domain": "math"})
    math_warns = "\n".join(math_res["warnings"])
    for exempt in ("NARR-ABS-CI", "NARR-ABS-PVAL", "PAGE1-SUBJECT-ELLIPSIS"):
        assert exempt not in math_warns, f"Unexpected {exempt} under math"
    for kept in ("INTRO-DANGLING-SYMBOL", "PAGE1-ORPHAN-CONTRAST"):
        assert kept in math_warns, f"Universal check {kept} must still fire under math"

    # Explicit narrative_checks_enable overrides domain exemption
    ovr_res = paper_narrative_checks.check_narrative_texts(
        [("main.tex", tex)],
        cfg={"domain": "math", "narrative_checks_enable": ["narr-abs-ci"]},
    )
    assert "NARR-ABS-CI" in "\n".join(ovr_res["warnings"])

    # Systems domain exempts p-val & ML dataset-owner heuristic, keeps CI & universal checks
    sys_res = paper_narrative_checks.check_narrative_texts([("main.tex", tex)], cfg={"domain": "systems"})
    sys_warns = "\n".join(sys_res["warnings"])
    assert "NARR-ABS-PVAL" not in sys_warns and "PAGE1-SUBJECT-ELLIPSIS" not in sys_warns
    assert "NARR-ABS-CI" in sys_warns and "INTRO-DANGLING-SYMBOL" in sys_warns

    # paper_gate.load_config automatically inherits workspace domain from .agents/brief.json
    proj = tmp_path / "math_proj"
    pdir = proj / "paper"
    (proj / ".agents").mkdir(parents=True)
    pdir.mkdir(parents=True)
    (proj / ".agents" / "brief.json").write_text(json.dumps({"project": "mp", "domain": "math"}), encoding="utf-8")
    (pdir / "main.tex").write_text(tex, encoding="utf-8")
    cfg = paper_gate.load_config(pdir)
    assert cfg["domain"] == "math"

    # section_brief supports math & systems venue cues
    assert "conditional_on" in section_brief.build_brief("intro", venue="math")["venue_cue"]
    assert "correctness oracle" in section_brief.build_brief("intro", venue="systems")["venue_cue"]


def test_v980_epistemic_docs_budgets_and_version_parity() -> None:
    rg_dir = ROOT / "skills" / "research-gate"
    tc = (rg_dir / "references" / "theory-construction.md").read_text(encoding="utf-8-sig")
    assert len(tc.splitlines()) <= 55
    for phrase in (
        "quantifier_order",
        "evidence_standard",
        "completion_standard",
        "finite checks != universal proof",
        "failed proof != refuted statement",
        "conditional_on",
        "exit 0",
        r"\lvert",
    ):
        assert phrase in tc, f"Missing epistemic anchor {phrase!r} in theory-construction.md"

    dp = rg_dir / "references" / "domain-packs.md"
    assert dp.is_file() and len(dp.read_text(encoding="utf-8-sig").splitlines()) <= 65
    sk = rg_dir / "SKILL.md"
    assert len(sk.read_bytes()) <= 3_584
    assert "[Domains](references/domain-packs.md)" in sk.read_text(encoding="utf-8-sig")

    for rel in (
        "scripts/rds_domains.py",
        "scripts/bootstrap_profile.py",
        "scripts/bootstrap.py",
        "scripts/rds_workspace.py",
        "scripts/rds_status.py",
        "scripts/rds_frontier.py",
        "scripts/rds_frontier_cli.py",
        "scripts/rds_frontier_align.py",
    ):
        over = [(i + 1, len(ln)) for i, ln in enumerate((ROOT / rel).read_text(encoding="utf-8-sig").splitlines()) if len(ln) > 180]
        assert over == [], f"{rel} has lines >180 chars: {over}"

    m_py = re.search(r'^version\s*=\s*"(\d+\.\d+\.\d+)"', (ROOT / "pyproject.toml").read_text(encoding="utf-8"), re.M)
    m_mcp = re.search(r'SERVER_INFO\s*=\s*\{[^}]*"version"\s*:\s*"(\d+\.\d+\.\d+)"', (ROOT / "scripts" / "rds_swarm_mcp.py").read_text(encoding="utf-8"))
    assert m_py and m_mcp and m_py.group(1) == "9.8.0" and m_mcp.group(1) == "9.8.0"
