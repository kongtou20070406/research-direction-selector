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

import program  # noqa: E402
from rds.memory import frontier_align as fa  # noqa: E402
from rds.kernel import status as rds_status  # noqa: E402
from rds.doc import review_panel as review_panel  # noqa: E402
from rds.doc import review_triage as rtl  # noqa: E402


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
    assert "他人短板与超越" in brief_hook and "可做得更好" in brief_hook
    brief_full = fa.format_compact_brief(rec, max_chars=2400)
    assert "arXiv:2601.11111" in brief_full and "strictly O(L)" in brief_full


def test_program_fragmentation_and_unexplained_boundary_gates_positive_and_negative(tmp_path):
    # Positive case: 3 confirmed leaves unified under parent P0 + out_of_domain has mechanism_reason -> ZERO alerts!
    clean_prog = tmp_path / "program_clean.json"
    clean_prog.write_text(json.dumps({
        "schema": "research-program/v1",
        "north_star": "Unify long-horizon inference",
        "propositions": [
            {"id": "P0", "statement": "Unified principle", "status": "confirmed", "evidence": ["r0"]},
            {"id": "P1", "parent": "P0", "statement": "Leaf 1", "status": "confirmed", "evidence": ["r1"]},
            {"id": "P2", "parent": "P0", "statement": "Leaf 2", "status": "confirmed", "evidence": ["r2"]},
            {"id": "P3", "parent": "P0", "statement": "Leaf 3", "status": "confirmed", "evidence": ["r3"]},
            {"id": "P4", "parent": "P0", "statement": "Discontinuous contact", "status": "out_of_domain", "mechanism_reason": "Jacobian undefined across contact impulse; requires sampling solver"},
        ],
    }), encoding="utf-8")
    res_clean = program.align_program(clean_prog)
    assert res_clean["fragmentation_alert"]["flagged"] is False
    assert res_clean["unexplained_boundaries"] == []
    assert not any("FRAGMENTATION_ALERT" in a or "UNEXPLAINED_BOUNDARY" in a for a in res_clean["advisories"])

    # Negative mutation: 3 disconnected confirmed branches + out_of_domain WITHOUT root cause -> BOTH alerts fire & propagate into rds status!
    proj = tmp_path / "dirty_proj"
    proj.mkdir()
    (proj / "GOAL.md").write_text("# Goal\nAchieve one big unifying discovery.\n", encoding="utf-8")
    dirty_prog = proj / "program.json"
    dirty_prog.write_text(json.dumps({
        "schema": "research-program/v1",
        "north_star": "Achieve one big unifying discovery",
        "propositions": [
            {"id": "A1", "statement": "Patch A", "status": "confirmed", "evidence": ["r1"]},
            {"id": "B1", "statement": "Patch B", "status": "confirmed", "evidence": ["r2"]},
            {"id": "C1", "statement": "Patch C", "status": "confirmed", "evidence": ["r3"]},
            {"id": "D1", "statement": "Hard regime failed", "status": "out_of_domain"},
        ],
    }), encoding="utf-8")
    res_dirty = program.align_program(dirty_prog)
    assert res_dirty["fragmentation_alert"]["flagged"] is True
    assert set(res_dirty["fragmentation_alert"]["independent_confirmed_ids"]) == {"A1", "B1", "C1"}
    assert res_dirty["unexplained_boundaries"] == ["D1"]
    assert any("FRAGMENTATION_ALERT" in a for a in res_dirty["advisories"])
    assert any("UNEXPLAINED_BOUNDARY" in a for a in res_dirty["advisories"])

    # Verify automatic propagation into rds_status.collect_status
    st = rds_status.collect_status(proj)
    assert any("FRAGMENTATION_ALERT" in a for a in st["advisories"])
    assert any("UNEXPLAINED_BOUNDARY" in a for a in st["advisories"])


def test_review_big_discovery_patchwork_and_common_sense_counterexample():
    # Prompt exposes all 3 new fields
    p = review_panel.build_prompt("Sample manuscript text.", venue="ICML")
    assert "big_discovery_one_liner" in p and "patchwork_bloat_flag" in p and "common_sense_counterexample" in p

    # Positive: crisp unified discovery, no bloat, counterexample="none" -> filtered clean
    ok_rev = rtl.normalize_review({
        "score_6": 5.0,
        "confidence": 4,
        "claim_alignment": "supported",
        "summary": "Clean unifying principle.",
        "peak_contribution": "Single-step operator replaces 4 heuristics.",
        "big_discovery_one_liner": "One normalization invariant explains both stability and scaling.",
        "patchwork_bloat_flag": False,
        "common_sense_counterexample": "none",
        "strengths": ["Clear proof"],
        "weaknesses": [],
        "blockers": [],
    }, "calibrated")
    assert ok_rev is not None
    assert ok_rev["patchwork_bloat_flag"] is False
    assert ok_rev["common_sense_counterexample"] == ""
    t_ok = rtl.build_triage([{"ok": True, **ok_rev}])
    assert t_ok["patchwork_bloat_flagged"] is False
    assert t_ok["common_sense_counterexamples"] == []
    assert t_ok["big_discovery_one_liners"] == ["One normalization invariant explains both stability and scaling."]

    # Negative mutation: patchwork bloat + genuine 2-point numerical counterexample caught & surfaced!
    bad_rev = rtl.normalize_review({
        "score_6": 3.0,
        "confidence": 4,
        "claim_alignment": "overclaimed",
        "summary": "Four disconnected tricks.",
        "big_discovery_one_liner": "Four loosely coupled heuristics without a shared law.",
        "patchwork_bloat_flag": True,
        "common_sense_counterexample": "Target=0.9: A=0, B=2 -> A wins; shift -0.5 gives A=-0.5, B=1.5 -> B wins, refuting offset-invariance.",
        "strengths": [],
        "weaknesses": ["Bloated pipeline"],
        "blockers": [],
    }, "calibrated")
    assert bad_rev is not None
    t_bad = rtl.build_triage([{"ok": True, **bad_rev}])
    assert t_bad["patchwork_bloat_flagged"] is True
    assert t_bad["counts"]["patchwork_bloat"] == 1
    assert t_bad["counts"]["common_sense_counterexamples"] == 1
    assert "Target=0.9" in t_bad["common_sense_counterexamples"][0]


def test_gitignore_shields_local_rds_runtime_dir():
    gi = (ROOT / ".gitignore").read_text(encoding="utf-8")
    assert ".rds/" in gi.splitlines()
