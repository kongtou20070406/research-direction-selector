"""Dual positive + negative tests for v9.8.1 undivided projects & composable modular toolkits."""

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
import check_routes  # noqa: E402
import paper_narrative_checks  # noqa: E402
import rds_frontier  # noqa: E402
import rds_frontier_align as fa  # noqa: E402
import rds_status  # noqa: E402
import rds_toolkits  # noqa: E402
import rds_workspace  # noqa: E402
import section_brief  # noqa: E402
import skill_router  # noqa: E402


def test_projects_remain_undivided_without_domain_silos(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(bootstrap.rds_profile, "profile_str", lambda *a, **k: "")
    proj = tmp_path / "cross_disciplinary_proj"
    rc = bootstrap.main(["--init-project", str(proj), "--mode", "program"])
    assert rc == 0

    brief = json.loads((proj / ".agents" / "brief.json").read_text(encoding="utf-8"))
    results = json.loads((proj / "RESULTS.json").read_text(encoding="utf-8"))
    ws = rds_workspace.discover_workspace(proj, include_git=False)
    st = rds_status.collect_status(proj)
    assert "domain" not in brief
    assert "domain" not in results
    assert "domain" not in ws
    assert "domain" not in st
    assert not (ROOT / "scripts" / "rds_domains.py").exists()
    assert not (ROOT / "skills" / "research-gate" / "references" / "domain-packs.md").exists()

    # Deprecated project-level --domain flag is rejected
    with pytest.raises(SystemExit) as exc:
        bootstrap.main(["--init-project", str(tmp_path / "bad"), "--domain", "math"])
    assert exc.value.code == 2


def test_toolkit_normalization_and_intersection_exemption_law() -> None:
    assert rds_toolkits.SUPPORTED_TOOLKITS == ("math", "ml", "systems")
    assert rds_toolkits.normalize_toolkits(None) == ()
    assert rds_toolkits.normalize_toolkits("infra") == ("systems",)
    assert rds_toolkits.normalize_toolkits("theory, infra, ai") == ("math", "ml", "systems")
    assert rds_toolkits.normalize_toolkits(["tcs", "compiler"]) == ("math", "systems")
    assert rds_toolkits.normalize_toolkits("cross-disciplinary") == ()
    with pytest.raises(ValueError, match="unsupported toolkit"):
        rds_toolkits.normalize_toolkits("astrology", strict=True)

    # Strict intersection law: hybrid papers with `ml` NEVER silently drop empirical checks
    assert "narr-abs-ci" in rds_toolkits.paper_gate_exempt_checks(("math",))
    assert "narr-abs-pval" in rds_toolkits.paper_gate_exempt_checks(("systems",))
    assert rds_toolkits.paper_gate_exempt_checks(("math", "systems")) == ("narr-abs-pval", "page1-subject-ellipsis")
    assert rds_toolkits.paper_gate_exempt_checks(("math", "ml")) == ()
    assert rds_toolkits.paper_gate_exempt_checks(("math", "ml", "systems")) == ()
    assert rds_toolkits.paper_gate_exempt_checks(()) == ()


def test_four_manuscript_profiles_auto_inferred_without_project_config() -> None:
    # 1. Pure theorem / math paper -> auto-infers ["math"], exempts ML-only CI/p-val while keeping universal guards
    pure_math_tex = r"""
\documentclass{article}
\begin{document}
\begin{abstract}
We prove a sharp contraction bound with 95\% CI [0.1, 0.3] and p < 0.01 for non-normal semigroups.
\end{abstract}
\section{Introduction}
We analyze whole-network operators and establish convergence in $O(m \log m)$ steps.
\begin{theorem}
Every contractive semigroup admits a unique fixed point.
\end{theorem}
\begin{proof}
Apply Banach contraction directly.
\end{proof}
\end{document}
"""
    r_math = paper_narrative_checks.check_narrative_texts([("math.tex", pure_math_tex)], cfg={})
    w_math = "\n".join(r_math["warnings"])
    assert r_math["toolkits"] == ["math"]
    assert "NARR-ABS-CI" not in w_math and "NARR-ABS-PVAL" not in w_math
    assert "INTRO-DANGLING-SYMBOL" in w_math and "PAGE1-ORPHAN-CONTRAST" in w_math

    # Explicit narrative_checks_enable overrides exemption
    r_math_ovr = paper_narrative_checks.check_narrative_texts(
        [("math.tex", pure_math_tex)],
        cfg={"narrative_checks_enable": ["narr-abs-ci"]},
    )
    assert "NARR-ABS-CI" in "\n".join(r_math_ovr["warnings"])

    # 2. Pure empirical ML paper -> auto-infers ["ml"], fires ALL empirical + universal checks
    pure_ml_tex = r"""
\documentclass{article}
\begin{document}
\begin{abstract}
We evaluate transformer benchmarks with 95\% CI [0.1, 0.3] and p < 0.01 across datasets.
\end{abstract}
\section{Introduction}
We evaluate Whole-network ERFs on BenchmarkX and bound cost in $O(m \log m)$ steps.
\begin{table}\begin{tabular}{lr}Method & Acc \\ Base & 80.1\end{tabular}\end{table}
\end{document}
"""
    r_ml = paper_narrative_checks.check_narrative_texts([("ml.tex", pure_ml_tex)], cfg={})
    w_ml = "\n".join(r_ml["warnings"])
    assert r_ml["toolkits"] == ["ml"]
    for code in ("NARR-ABS-CI", "NARR-ABS-PVAL", "PAGE1-SUBJECT-ELLIPSIS", "INTRO-DANGLING-SYMBOL", "PAGE1-ORPHAN-CONTRAST"):
        assert code in w_ml, f"Expected {code} on pure ML paper"

    # 3. Pure systems/infra paper -> auto-infers ["systems"], exempts p-val while keeping CI & universal guards
    pure_sys_tex = r"""
\documentclass{article}
\begin{document}
\begin{abstract}
Our lock-free memory allocator reduces tail latency p99 by 38\% with 95\% CI [0.1, 0.3] and p < 0.01 under high QPS.
\end{abstract}
\section{Introduction}
We redesign the kernel scheduler to cut cache miss stalls and bound overhead in $O(m \log m)$ operations across whole-network routes.
\begin{table}\begin{tabular}{lr}Allocator & p99 \\ Base & 4.2\end{tabular}\end{table}
\end{document}
"""
    r_sys = paper_narrative_checks.check_narrative_texts([("sys.tex", pure_sys_tex)], cfg={})
    w_sys = "\n".join(r_sys["warnings"])
    assert r_sys["toolkits"] == ["systems"]
    assert "NARR-ABS-PVAL" not in w_sys
    assert "NARR-ABS-CI" in w_sys and "INTRO-DANGLING-SYMBOL" in w_sys and "PAGE1-ORPHAN-CONTRAST" in w_sys

    # 4. Hybrid ML + Math + Systems paper -> auto-infers all 3, ZERO silent exemptions!
    hybrid_tex = r"""
\documentclass{article}
\begin{document}
\begin{abstract}
We prove a recurrent depth theorem and cut HBM tail latency p99 on transformer benchmarks with 95\% CI [0.1, 0.3] and p < 0.01.
\end{abstract}
\section{Introduction}
We evaluate Whole-network ERFs on BenchmarkX, fuse a Triton kernel, and bound steps in $O(m \log m)$.
\begin{theorem}
The shared operator contracts under bounded spectral radius.
\end{theorem}
\begin{proof}
Follows by induction on recurrent steps.
\end{proof}
\begin{table}\begin{tabular}{lr}Model & BPB \\ Ours & 1.04\end{tabular}\end{table}
\end{document}
"""
    r_hyb = paper_narrative_checks.check_narrative_texts([("hybrid.tex", hybrid_tex)], cfg={})
    w_hyb = "\n".join(r_hyb["warnings"])
    assert r_hyb["toolkits"] == ["math", "ml", "systems"]
    for code in ("NARR-ABS-CI", "NARR-ABS-PVAL", "PAGE1-SUBJECT-ELLIPSIS", "INTRO-DANGLING-SYMBOL", "PAGE1-ORPHAN-CONTRAST"):
        assert code in w_hyb, f"Hybrid paper must NOT silently exempt {code}"

    # Per-manuscript explicit override works without project tags
    r_ovr = paper_narrative_checks.check_narrative_texts([("hybrid.tex", hybrid_tex)], cfg={"toolkits": ["math"]})
    assert r_ovr["toolkits"] == ["math"]
    assert "NARR-ABS-CI" not in "\n".join(r_ovr["warnings"])

    assert "conditional_on" in section_brief.build_brief("intro", venue="math")["venue_cue"]
    assert "correctness oracle" in section_brief.build_brief("intro", venue="systems")["venue_cue"]


def test_cross_disciplinary_openalex_and_frontier_align(tmp_path: Path, monkeypatch) -> None:
    assert rds_frontier.normalize_paper_id("https://doi.org/10.1145/3600006.3613147") == "doi:10.1145/3600006.3613147"
    assert rds_frontier.normalize_paper_id("https://doi.org/10.48550/arXiv.2601.12345") == "arxiv:2601.12345"
    assert rds_frontier.normalize_paper_id("https://openalex.org/W4390123456") == "openalex:w4390123456"

    recent_d = (_dt.date.today() - _dt.timedelta(days=12)).isoformat()
    stale_d = (_dt.date.today() - _dt.timedelta(days=700)).isoformat()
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
                "title": "Stale Paper",
                "publication_date": stale_d,
                "abstract_inverted_index": {"Old": [0]},
                "primary_location": {},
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
    monkeypatch.setattr(rds_frontier, "_find_paper_search_script", lambda: None)
    monkeypatch.setattr(
        rds_frontier,
        "fetch_arxiv_recent",
        lambda q, **k: [{"id": "arXiv:2601.55555", "date": recent_d, "title": "ArXiv Work", "url": "https://arxiv.org/abs/2601.55555", "source": "arxiv"}],
    )

    # Default cross-disciplinary scan merges arXiv + OpenAlex with no project domain needed
    scan_cross = rds_frontier.scan_external_frontier("gpu allocator", days=180, max_papers=5, project_root=tmp_path, profile={"vault": None})
    assert scan_cross["toolkits"] == []
    assert scan_cross["backend"] == "arxiv+openalex_stdlib"
    assert [p["id"] for p in scan_cross["new_papers"]] == ["arXiv:2601.55555", "doi:10.1145/3600006.3613147"]

    # Isolated --toolkit systems prioritizes OpenAlex first
    scan_sys = rds_frontier.scan_external_frontier("gpu allocator", days=180, max_papers=5, project_root=tmp_path, profile={"vault": None}, toolkits="infra")
    assert scan_sys["toolkits"] == ["systems"]
    assert scan_sys["backend"] == "openalex+arxiv_stdlib"
    assert [p["id"] for p in scan_sys["new_papers"]] == ["doi:10.1145/3600006.3613147", "arXiv:2601.55555"]

    # Graceful degradation when arXiv fails
    monkeypatch.setattr(rds_frontier, "fetch_arxiv_recent", lambda *a, **k: (_ for _ in ()).throw(urllib.error.URLError("offline")))
    scan_oa = rds_frontier.scan_external_frontier("gpu allocator", days=180, max_papers=5, project_root=tmp_path, profile={"vault": None})
    assert scan_oa["backend"] == "openalex_stdlib" and scan_oa["error"] == "" and scan_oa["new_count"] == 1

    # align_frontier: cross-disciplinary default prompt + DOI/OpenAlex hallucination filtering
    def _caller(prompt, target, **kw):
        if '"queries"' in prompt:
            assert "Cross-disciplinary" in prompt
            return json.dumps({"queries": ["tail latency allocator"]}), ""
        return json.dumps({
            "sota_horizon": "doi:10.1145/3600006.3613147 leads while doi:10.9999/ghost.1 fails.",
            "field_relation": "extendable",
            "must_cite_baselines": [
                {"id": "doi:10.1145/3600006.3613147", "title": "Real"},
                {"id": "openalex:W99999999", "title": "Ghost"},
            ],
            "open_gap_to_win": "Handles dynamic workloads.",
            "new_papers_to_save": [
                {"id": "doi:10.1145/3600006.3613147", "finding": "Real"},
                {"id": "doi:10.9999/ghost.1", "finding": "Fake"},
            ],
        }), ""

    rec = fa.align_frontier("new scheduler for tail latency", project_root=tmp_path, max_papers=4, auto_save=True, caller=_caller, allow_network=True, profile={"vault": None})
    assert rec["toolkits"] == []
    assert rec["saved_ids"] == ["doi:10.1145/3600006.3613147"]
    assert "[unverified-ref]" in rec["alignment"]["sota_horizon"]
    assert "doi:10.9999/ghost.1" in rec["rejected_hallucinated_ids"]
    assert "openalex:w99999999" in rec["rejected_hallucinated_ids"]


def test_systems_subroute_isolation_and_v981_doc_budgets() -> None:
    rg_dir = ROOT / "skills" / "research-gate"
    trig = json.loads((rg_dir / "triggers.json").read_text(encoding="utf-8-sig"))
    assert check_routes.validate_trigger_subroutes(rg_dir, rg_dir / "triggers.json", trig) == []
    sys_sr = next(s for s in trig["subroutes"] if s["id"] == "systems")
    assert sys_sr["require_skill"] is True
    assert len(sys_sr["then"].encode("utf-8")) <= 221

    # Positive: research-gate + systems/kernel intent activates `systems` subroute
    for prompt in (
        "先评审这个手写融合算子和 Triton kernel 的优化方案，核对 Roofline 与数值等价",
        "Vet this proposal: optimize tail latency with a custom CUDA kernel and parity gate",
    ):
        hits = skill_router.match_skills(prompt, skills_dir=ROOT / "skills", max_skills=4)
        rg = next((h for h in hits if h["skill"] == "research-gate"), None)
        assert rg is not None and "systems" in [sr["id"] for sr in rg["subroutes"]], prompt

    # Negative: paper-prose prompts mentioning systems terms must NOT trigger research-gate/systems
    for prompt in (
        "请润色论文中关于尾延迟和内存分配器的段落",
        "Polish the tail latency and roofline comparison paragraph in our paper",
    ):
        hits = skill_router.match_skills(prompt, skills_dir=ROOT / "skills", max_skills=4)
        rg = next((h for h in hits if h["skill"] == "research-gate"), None)
        assert rg is None, f"research-gate hijacked paper prompt {prompt!r}: {rg}"

    # Doc budgets, epistemic anchors, <=180c line width, and v9.8.1 version parity
    tc = (rg_dir / "references" / "theory-construction.md").read_text(encoding="utf-8-sig")
    st = (rg_dir / "references" / "systems-toolkit.md").read_text(encoding="utf-8-sig")
    sk = rg_dir / "SKILL.md"
    assert len(tc.splitlines()) <= 55
    assert len(st.splitlines()) <= 45 and "Oracle before speed" in st and "Proofline" in st
    assert len(sk.read_bytes()) <= 3_584 and "[Systems](references/systems-toolkit.md)" in sk.read_text(encoding="utf-8-sig")
    for phrase in ("quantifier_order", "finite checks != universal proof", "failed proof != refuted statement", "conditional_on", "exit 0", r"\lvert"):
        assert phrase in tc

    for rel in (
        "scripts/rds_toolkits.py",
        "scripts/bootstrap.py",
        "scripts/bootstrap_profile.py",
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
    assert m_py and m_mcp and m_py.group(1) == "9.8.1" and m_mcp.group(1) == "9.8.1"
