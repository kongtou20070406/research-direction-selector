"""Tests for RDS v8.19.0: Automated External Frontier Brain, anti-hallucination filter, opt-in Hook injection, and read-only worker routing."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import bootstrap  # noqa: E402
import dispatch_gpt  # noqa: E402
from rds.memory import frontier as rds_frontier  # noqa: E402  # noqa: E402
from rds.memory import frontier_align as fa  # noqa: E402  # noqa: E402
from rds.kernel import profile as rds_profile  # noqa: E402  # noqa: E402


def test_align_frontier_3step_pipeline_and_anti_hallucination_filter(tmp_path, monkeypatch):
    (tmp_path / "GOAL.md").write_text("# Goal\nTime-homogeneous recurrent reasoning with fixed O(L) KV.\n", encoding="utf-8")
    monkeypatch.setenv("RDS_QUOTA_CACHE_DIR", str(tmp_path / "cache"))

    def fake_fetcher(query: str, *, days: int = 365, max_papers: int = 10, project_root: Path | None = None):
        return {
            "query": query,
            "unseen": [
                {
                    "id": "arXiv:2505.12345",
                    "title": "Looped Transformers for State Tracking",
                    "date": "2025-05-18",
                    "summary": "Shows recurrent depth solves NC1 state tracking with O(L) KV.",
                    "url": "https://arxiv.org/abs/2505.12345",
                    "source": "arxiv",
                }
            ],
            "already_known": [],
        }

    calls: list[str] = []

    def fake_caller(prompt: str, target: dict, *, cwd: Path, timeout: int = 90, max_tokens: int = 2400):
        calls.append(prompt)
        if len(calls) == 1:
            return json.dumps({"queries": ["looped transformer state tracking", "recurrent depth KV cache"]}), ""
        return json.dumps({
            "sota_horizon": "arXiv:2505.12345 (ICLR 2025) shows looped transformers track NC1 states.",
            "field_relation": "extendable",
            "borrowable_primitives": ["Adopt S4/A5 permutation benchmark and norm-control trick from arXiv:2505.12345."],
            "known_traps_to_skip": ["Unbounded depth recurrence drifts radially beyond 16 steps."],
            "open_gap_to_win": "arXiv:2505.12345 keeps growing KV; our strictly O(L) dual-bank update pushes past that wall.",
            "must_cite_baselines": [
                {"id": "arXiv:2505.12345", "title": "Looped Transformers", "venue_year": "ICLR 2025", "role": "shoulder", "why": "Direct depth-sharing shoulder & benchmark"}
            ],
            "unifying_lens": "Fixed-memory state capacity governs long-horizon extrapolation.",
            "new_papers_to_save": [
                {"id": "arXiv:2505.12345", "finding": "Direct NC1 benchmark.", "impact": "reuse"},
                {"id": "arXiv:9999.00001", "finding": "Hallucinated paper must be blocked.", "impact": "anchor"},
            ],
        }), ""

    prof = {"models": {"frontier-worker": "mock/reasoner-x"}, "frontier_alignment": {"enabled": True}}
    rec = fa.align_frontier(
        "双库循环核在冻结KV下能不能破局？这确定是原创吗？",
        project_root=tmp_path,
        profile=prof,
        fetcher=fake_fetcher,
        caller=fake_caller,
        allow_network=False,
    )
    assert len(calls) == 2
    assert rec["expanded_queries"] == ["looped transformer state tracking", "recurrent depth KV cache"]
    assert rec["saved_ids"] == ["arxiv:2505.12345"]
    assert rec["rejected_hallucinated_ids"] == ["arxiv:9999.00001"]
    assert rec["alignment"]["field_relation"] == "extendable"
    assert len(rec["alignment"]["borrowable_primitives"]) == 1
    assert len(rec["alignment"]["known_traps_to_skip"]) == 1
    brief_txt = fa.format_compact_brief(rec)
    assert "Borrowable:" in brief_txt and "arXiv:2505.12345" in brief_txt
    assert (tmp_path / ".rds" / "frontier_align_latest.json").is_file()
    saved_entries = rds_frontier.load_frontier(tmp_path, profile=prof)
    saved_ids = {rds_frontier.normalize_paper_id(e["id"]) for e in saved_entries}
    assert "arxiv:2505.12345" in saved_ids and "arxiv:9999.00001" not in saved_ids
    stats = fa.summarize_offload_stats(days=7)
    assert stats["total"] == 1 and stats["by_model"]["mock/reasoner-x"] == 1


def test_dispatch_readonly_vs_write_model_routing_and_setup_opt_in(tmp_path):
    prof_file = tmp_path / "profile.json"
    prof_file.write_text(
        json.dumps({
            "models": {
                "engineering-worker": "mock/coder",
                "research-worker": "mock/reasoner",
                "frontier-worker": "mock/reasoner",
            },
            "quota_routing": False,
        }),
        encoding="utf-8",
    )
    rds_profile.set_cli_profile(prof_file)
    try:
        assert dispatch_gpt._resolve_default_worker_model("read-only") == "mock/reasoner"
        assert dispatch_gpt._resolve_default_worker_model("workspace-write") == "mock/coder"
    finally:
        rds_profile.set_cli_profile(None)

    p_out = tmp_path / "optin_profile.json"
    ptr = tmp_path / "pointer"
    bootstrap.write_local_profile(p_out, pointer_path=ptr, worker_model="mock/w", enable_frontier_brain=True, force=True)
    written = json.loads(p_out.read_text(encoding="utf-8"))
    assert written["frontier_alignment"]["enabled"] is True
    assert written["models"]["research-worker"] == "mock/w"

    assert __import__('rds.memory.frontier_align', fromlist=['main_frontier']).main_frontier(["align", "--latest", "--root", str(tmp_path)]) == 0
