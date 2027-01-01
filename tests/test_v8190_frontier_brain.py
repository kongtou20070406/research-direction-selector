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


def test_frontier_brain_disabled_by_default_zero_hook_intrusion(tmp_path):
    (tmp_path / "GOAL.md").write_text("# Goal\nTest.\n", encoding="utf-8")
    spawned: list[str] = []
    block, updates = fa.hook_frontier_brain(
        "我们想提一个新架构并查文献防闭门造车",
        cwd=tmp_path,
        profile={},
        session_cache={},
        spawner=lambda q, **kw: spawned.append(q) or {"pid": 1},
    )
    assert block == "" and updates == {} and spawned == []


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
    assert "可借力积木" in brief_txt and "可绕过暗坑" in brief_txt and "更进一步切口" in brief_txt and "撞车风险" not in brief_txt
    assert (tmp_path / ".rds" / "frontier_align_latest.json").is_file()
    saved_entries = rds_frontier.load_frontier(tmp_path, profile=prof)
    saved_ids = {rds_frontier.normalize_paper_id(e["id"]) for e in saved_entries}
    assert "arxiv:2505.12345" in saved_ids and "arxiv:9999.00001" not in saved_ids
    stats = fa.summarize_offload_stats(days=7)
    assert stats["total"] == 1 and stats["by_model"]["mock/reasoner-x"] == 1


def test_hook_auto_injects_once_and_respects_cooldown_and_triggers(tmp_path):
    assert fa.should_trigger_alignment("这四项发现太碎片了，怎么找学界最新进展升维？") is True
    assert fa.should_trigger_alignment("这确定是我们的原创贡献吗？查下先例和基线") is True
    assert fa.should_trigger_alignment("A") is False
    assert fa.should_trigger_alignment("git status") is False
    assert fa.should_trigger_alignment("去AI味和科研图艺术美感怎么优化？工作流还有哪些摩擦？") is False
    assert fa.DEFAULT_ALIGNMENT_CFG["auto_spawn"] is False and fa.DEFAULT_ALIGNMENT_CFG["auto_save_papers"] is False

    prof = {
        "models": {"frontier-worker": "mock/reasoner-x"},
        "frontier_alignment": {"enabled": True, "auto_spawn": True, "cooldown_sec": 300, "ttl_hours": 12},
    }
    spawned: list[str] = []

    def fake_spawn(q: str, **kw):
        spawned.append(q)
        fa._fs.atomic_write_json(fa._align_status_path(tmp_path), {"status": "done", "finished_at": "2099-01-01T00:00:00", "pid": 0})
        return {"pid": 123}

    blk1, upd1 = fa.hook_frontier_brain("我们卡在98分瓶颈，怎么查文献找缺口破局？", cwd=tmp_path, profile=prof, session_cache={}, spawner=fake_spawn)
    assert len(spawned) == 1 and "外挂前沿大脑已后台启动" in blk1

    blk2, upd2 = fa.hook_frontier_brain("再设计一个新架构试试", cwd=tmp_path, profile=prof, session_cache=upd1, spawner=fake_spawn)
    assert len(spawned) == 1 and blk2 == ""

    fa._fs.atomic_write_json(
        fa._align_latest_path(tmp_path),
        {
            "align_id": "aid-001",
            "generated_at": fa._dt.datetime.now().isoformat(timespec="seconds"),
            "query": "q",
            "query_sig": "sig",
            "worker_model": "mock/reasoner-x",
            "papers_considered": 6,
            "alignment": {
                "sota_horizon": "arXiv:2505.12345 solves radar association via graph matching.",
                "collision_risk": "low",
                "originality_audit": "Novel equivariant edge loss.",
                "must_cite_baselines": [{"id": "arXiv:2505.12345", "title": "RadarGM", "venue_year": "CVPR 2025", "why": "SOTA"}],
                "unifying_lens": "Geometric invariance prevents track fragmentation.",
                "actionable_transfers": ["Test Sinkhorn temperature annealing."],
            },
        },
    )
    blk3, upd3 = fa.hook_frontier_brain("继续下一步", cwd=tmp_path, profile=prof, session_cache={}, spawner=fake_spawn)
    assert "外挂前沿大脑 · mock/reasoner-x" in blk3 and "arXiv:2505.12345" in blk3
    assert upd3.get("seen_align_id") == "aid-001"
    blk4, _ = fa.hook_frontier_brain("继续下一步2", cwd=tmp_path, profile=prof, session_cache=upd3, spawner=fake_spawn)
    assert blk4 == ""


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
    assert __import__('rds.memory.frontier_align', fromlist=['main_frontier']).main_frontier(["align", "--status", "--root", str(tmp_path)]) == 0
