"""Positive & negative mutation tests for RDS v8.20.0: Big Discovery Engine, prior weaknesses & edge, fragmentation/boundary gates, and review counterexample checks."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
for _p in (
    str(ROOT / "scripts"),
    str(ROOT / "skills" / "research-gate" / "scripts"),
    str(ROOT / "skills" / "paper-write" / "scripts"),
):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from rds.memory import frontier_align as fa  # noqa: E402


def test_frontier_align_prior_weaknesses_and_our_edge_rendering(tmp_path):
    (tmp_path / "GOAL.md").write_text("# Goal\nAchieve long-horizon O(L) reasoning.\n", encoding="utf-8")

    def fake_fetcher(query: str, *, days: int = 365, max_papers: int = 10, project_root: Path | None = None):
        return {
            "query": query,
            "unseen": [{
                "id": "arXiv:2601.11111",
                "title": "Chunked Cache Folding",
                "date": "2026-01-20",
                "abstract": "Folds KV cache over chunks without retraining, but memory still grows with chunks.",
                "url": "https://arxiv.org/abs/2601.11111",
                "source": "arxiv",
            }],
            "already_known": [],
        }

    calls = 0

    def fake_caller(prompt: str, target: dict, *, cwd: Path, timeout: int = 90, max_tokens: int | None = None):
        nonlocal calls
        calls += 1
        if calls == 1:
            return json.dumps({"queries": ["chunked KV cache folding"]}), ""
        return json.dumps({
            "sota_horizon": "arXiv:2601.11111 (arXiv 2026) folds KV across chunks.",
            "field_relation": "extendable",
            "borrowable_primitives": ["Reuse chunk-boundary evaluation protocol from arXiv:2601.11111."],
            "known_traps_to_skip": ["Appending folded KV linearly still hits O(T) memory wall."],
            "prior_weaknesses_and_our_edge": [
                {
                    "paper_id": "arXiv:2601.11111",
                    "weakness": "Memory still grows linearly across chunks and cannot rewrite earlier states.",
                    "how_we_beat_it": "Maintain a strictly O(L) fixed-size recurrent state with dual-bank update under matched FLOPs.",
                }
            ],
            "open_gap_to_win": "No prior work proves strictly O(L) memory with iterative state rewriting.",
            "must_cite_baselines": [
                {"id": "arXiv:2601.11111", "title": "Chunked Cache Folding", "venue_year": "arXiv 2026", "role": "comparator", "why": "Direct memory-vs-FLOP comparator"}
            ],
            "unifying_lens": "Bounded-memory state stability determines long-horizon extrapolation.",
            "new_papers_to_save": [{"id": "arXiv:2601.11111", "finding": "Chunk folding baseline.", "impact": "reuse"}],
        }), ""

    prof = {"models": {"frontier-worker": "mock/reasoner"}, "frontier_alignment": {"enabled": True}}
    rec = fa.align_frontier("如何做得比现有KV折叠更好？", project_root=tmp_path, profile=prof, fetcher=fake_fetcher, caller=fake_caller, allow_network=False)
    weaks = rec["alignment"]["prior_weaknesses_and_our_edge"]
    assert len(weaks) == 1
    assert weaks[0]["paper_id"] == "arXiv:2601.11111"
    brief_hook = fa.format_compact_brief(rec)
    assert "Borrowable:" in brief_hook and "Frontier Align" in brief_hook
    brief_full = fa.format_compact_brief(rec, max_chars=2400)
    assert "arXiv:2601.11111" in brief_full and "strictly O(L)" in brief_full


def test_gitignore_shields_local_rds_runtime_dir():
    gi = (ROOT / ".gitignore").read_text(encoding="utf-8")
    assert ".rds/" in gi.splitlines()
