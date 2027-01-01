"""Dual positive/negative regression tests for v8.28.13 context watermark and Colab zombie session cleanup."""

from __future__ import annotations

import json
import runpy
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
for _p in (ROOT / "scripts", ROOT / "extras" / "ops"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from extras.ops.colab import plan as plan  # noqa: E402  # noqa: E402
import skill_router  # noqa: E402

COLAB_HUB_PY = ROOT / "extras" / "ops" / "colab_hub.py"
COLAB_HUB_PLANNING_PY = ROOT / "extras" / "ops" / "colab" / "plan.py"
SKILL_ROUTER_PY = ROOT / "scripts" / "skill_router.py"


@pytest.fixture(autouse=True)
def _isolate_compute_leases(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("RDS_COMPUTE_LEASE_FILE", str(tmp_path / "_test_compute_leases.json"))


@pytest.fixture()
def hub():
    from _colab_test_helpers import make_colab_hub_view
    return make_colab_hub_view()


def _write_jsonl(path: Path, entries: list[dict | str], *, bom: bool = False) -> Path:
    body = "\n".join(e if isinstance(e, str) else json.dumps(e, ensure_ascii=False) for e in entries) + "\n"
    data = (b"\xef\xbb\xbf" if bom else b"") + body.encode("utf-8")
    path.write_bytes(data)
    return path


def _complete_pool(
    *,
    sessions: list[dict] | None = None,
    server: list[dict] | None = None,
    vanished: list | dict | None = None,
    complete: bool = True,
    accounts: list[str] | None = None,
    errors: dict | None = None,
    primary_assignments: int = 0,
) -> dict:
    return {
        "threshold": 5.0,
        "limits": {"max_per_account": 5, "max_sessions": 16},
        "total": {"assignments": primary_assignments},
        "server_inspection": {
            "complete": complete,
            "accounts": ["acct_primary", "acct_backup"] if accounts is None else accounts,
            "errors": {} if errors is None else errors,
        },
        "accounts": [
            {"name": "acct_primary", "primary": True, "assignments": primary_assignments, "balance": 1500.0, "rate": 3.5},
            {"name": "acct_backup", "primary": False, "assignments": 0, "balance": 1800.0, "rate": 0.0},
        ],
        "sessions": [] if sessions is None else sessions,
        "server": [] if server is None else server,
        "vanished": [] if vanished is None else vanished,
    }


def _insert_job(
    db,
    *,
    jid: str,
    repo: Path,
    out_dir: Path,
    status: str = "running",
    session: str | None = "hub_z_111111",
    account: str | None = "acct_primary",
    gpu: str = "L4",
    runner_pid: int | None = None,
    reattach_pending: int = 0,
    last_note: str = "allocated L4",
    created_at: str = "2026-12-01 08:00:00",
    started_at: str | None = "2026-12-01 08:00:05",
    keep_session: int = 0,
    remote_dir: str = "/content/hub_z_111111",
) -> None:
    db.execute(
        """INSERT INTO jobs (id, name, project, repo_root, script, pack, data_files, pip_packages,
           script_args, out_dir, gpus, strategy, status, session, account, allocated_gpu, runner_pid,
           reattach_pending, last_note, created_at, started_at, keep_session, remote_dir)
           VALUES (?, ?, 'demo', ?, 's.py', 's.py', '', '', '', ?, ?, 'primary-first',
           ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            jid, jid, str(repo), str(out_dir), gpu, status, session, account, gpu,
            runner_pid, reattach_pending, last_note, created_at, started_at, keep_session, remote_dir,
        ),
    )


def _insert_lease(
    db,
    *,
    session: str,
    account: str = "acct_primary",
    gpu: str = "A100",
    idle_lease_sec: int = 7200,
    created_at: str = "2026-12-01 08:00:00",
    idle_since: float | None = 100.0,
    last_heartbeat: float = 100.0,
) -> None:
    db.execute(
        """INSERT INTO leases (session, account, gpu, idle_lease_sec, created_at, idle_since, last_heartbeat)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (session, account, gpu, idle_lease_sec, created_at, idle_since, last_heartbeat),
    )


# ---------------------------------------------------------------------------
# 1. Context Watermark Regression Suite (scripts/skill_router.py)
# ---------------------------------------------------------------------------


def test_watermark_antigravity_planner_checkpoint_and_error_skip(tmp_path: Path) -> None:
    # Massive pre-compact history (>2 MB raw bytes -> would be >500k under naive size//4)
    # followed by a fresh PLANNER_RESPONSE with input_tokens + cache_read_tokens (+ cache_creation_tokens).
    big_padding = "x" * 20_000
    tr = _write_jsonl(
        tmp_path / "ag_planner.jsonl",
        [
            *[{"type": "GENERIC", "content": big_padding} for _ in range(110)],
            {"type": "PLANNER_RESPONSE", "status": "DONE", "input_tokens": 25_412, "cache_read_tokens": 21_975, "output_tokens": 379},
            {"type": "GENERIC", "content": "tool output after response"},
        ],
    )
    assert tr.stat().st_size > 2_000_000
    assert skill_router.estimate_transcript_tokens(tr) == 25_412 + 21_975

    # Immediately after CHECKPOINT carrying 448k pre-compact input_tokens & 4.8k output_tokens:
    # MUST report post-compact 4,800 (NEVER pre-compact 448,000 and NEVER raw file size//4!).
    tr_cp = _write_jsonl(
        tmp_path / "ag_checkpoint.jsonl",
        [
            *[{"type": "GENERIC", "content": big_padding} for _ in range(110)],
            {"type": "PLANNER_RESPONSE", "status": "DONE", "input_tokens": 200_000, "cache_read_tokens": 248_000},
            {"type": "CHECKPOINT", "status": "DONE", "input_tokens": 448_000, "output_tokens": 4_800},
        ],
    )
    assert skill_router.estimate_transcript_tokens(tr_cp) == 4_800

    # After CHECKPOINT + larger post-boundary tool outputs (no next PLANNER_RESPONSE yet):
    # scales with post_boundary_bytes//4 once it exceeds checkpoint output_tokens.
    tr_cp_post = _write_jsonl(
        tmp_path / "ag_checkpoint_post.jsonl",
        [
            {"type": "PLANNER_RESPONSE", "status": "DONE", "input_tokens": 440_000, "cache_read_tokens": 0},
            {"type": "CHECKPOINT", "status": "DONE", "input_tokens": 448_000, "output_tokens": 4_800},
            {"type": "GENERIC", "content": "y" * 28_000},
        ],
    )
    est_post = skill_router.estimate_transcript_tokens(tr_cp_post)
    assert 6_500 <= est_post <= 8_000

    # After CHECKPOINT + subsequent PLANNER_RESPONSE: uses the fresh post-compact usage.
    tr_cp_next = _write_jsonl(
        tmp_path / "ag_checkpoint_next.jsonl",
        [
            {"type": "CHECKPOINT", "status": "DONE", "input_tokens": 448_000, "output_tokens": 4_800},
            {"type": "PLANNER_RESPONSE", "status": "DONE", "input_tokens": 12_000, "cache_read_tokens": 5_000, "cache_creation_tokens": 1_000},
        ],
    )
    assert skill_router.estimate_transcript_tokens(tr_cp_next) == 18_000

    # Negative: ERROR_MESSAGE and status="ERROR" entries with inflated input_tokens must be ignored.
    tr_err = _write_jsonl(
        tmp_path / "ag_error.jsonl",
        [
            {"type": "PLANNER_RESPONSE", "status": "DONE", "input_tokens": 40_000, "cache_read_tokens": 10_000},
            {"type": "ERROR_MESSAGE", "input_tokens": 999_000},
            {"type": "PLANNER_RESPONSE", "status": "ERROR", "input_tokens": 888_000},
        ],
    )
    assert skill_router.estimate_transcript_tokens(tr_err) == 50_000

    # UTF-8 BOM JSONL transcript + standalone cache_read_tokens / uppercase COMPACT_BOUNDARY.
    tr_bom = _write_jsonl(
        tmp_path / "ag_bom.jsonl",
        [
            {"type": "PLANNER_RESPONSE", "status": "DONE", "cache_read_tokens": 64_000},
        ],
        bom=True,
    )
    assert skill_router.estimate_transcript_tokens(tr_bom) == 64_000

    tr_upper = _write_jsonl(
        tmp_path / "ag_upper_boundary.jsonl",
        [
            {"type": "PLANNER_RESPONSE", "status": "DONE", "input_tokens": 410_000},
            {"type": "COMPACT_BOUNDARY", "output_tokens": 3_200},
        ],
    )
    assert skill_router.estimate_transcript_tokens(tr_upper) == 3_200


def test_watermark_claude_codex_gemini_formats_and_non_cumulative_codex(tmp_path: Path) -> None:
    # Claude Code message.usage (input + cache_read_input + cache_creation_input)
    tr_claude = _write_jsonl(
        tmp_path / "claude.jsonl",
        [
            {
                "type": "assistant",
                "message": {
                    "role": "assistant",
                    "usage": {
                        "input_tokens": 1_200,
                        "cache_read_input_tokens": 180_000,
                        "cache_creation_input_tokens": 5_000,
                        "output_tokens": 400,
                    },
                },
            },
        ],
    )
    assert skill_router.estimate_transcript_tokens(tr_claude) == 186_200

    # Claude Code compact_boundary & isCompactSummary stop backward scan before pre-compact usage
    for boundary_entry in (
        {"type": "system", "subtype": "compact_boundary", "content": "Conversation compacted"},
        {"type": "system", "subtype": "microcompact_boundary"},
        {"type": "user", "isCompactSummary": True, "message": {"role": "user", "content": "summary"}},
    ):
        tr_cb = _write_jsonl(
            tmp_path / "claude_cb.jsonl",
            [
                {"type": "assistant", "message": {"usage": {"input_tokens": 410_000, "cache_read_input_tokens": 10_000}}},
                boundary_entry,
                {"type": "user", "message": {"role": "user", "content": "continue"}},
            ],
        )
        assert skill_router.estimate_transcript_tokens(tr_cb) < 1_000

    # Codex: MUST use payload.info.last_token_usage (NEVER cumulative total_token_usage, NEVER double-count cached_input_tokens!)
    tr_codex = _write_jsonl(
        tmp_path / "codex.jsonl",
        [
            {
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "total_token_usage": {"input_tokens": 2_500_000, "cached_input_tokens": 2_000_000, "output_tokens": 40_000},
                        "last_token_usage": {"input_tokens": 95_000, "cached_input_tokens": 80_000, "output_tokens": 350},
                    },
                },
            },
        ],
    )
    assert skill_router.estimate_transcript_tokens(tr_codex) == 95_000

    # Codex negative: event with ONLY total_token_usage (no last_token_usage) must NOT return cumulative total!
    tr_codex_cum_only = _write_jsonl(
        tmp_path / "codex_cum_only.jsonl",
        [
            {"type": "event_msg", "payload": {"type": "token_count", "info": {"last_token_usage": {"input_tokens": 33_000}}}},
            {"type": "event_msg", "payload": {"type": "token_count", "info": {"total_token_usage": {"input_tokens": 9_000_000}}}},
        ],
    )
    assert skill_router.estimate_transcript_tokens(tr_codex_cum_only) == 33_000

    # Gemini usageMetadata.promptTokenCount (do not double-count cachedContentTokenCount)
    tr_gem = _write_jsonl(
        tmp_path / "gemini.jsonl",
        [
            {"type": "model", "usageMetadata": {"promptTokenCount": 42_500, "cachedContentTokenCount": 30_000, "candidatesTokenCount": 300}},
        ],
    )
    assert skill_router.estimate_transcript_tokens(tr_gem) == 42_500

    # OpenAI-style usage.prompt_tokens
    tr_oai = _write_jsonl(
        tmp_path / "openai.jsonl",
        [{"type": "response", "usage": {"prompt_tokens": 71_200, "completion_tokens": 500}}],
    )
    assert skill_router.estimate_transcript_tokens(tr_oai) == 71_200


def test_watermark_plain_text_discussion_false_positives_and_large_tail_escalation(tmp_path: Path) -> None:
    # Missing / empty files
    assert skill_router.estimate_transcript_tokens(None) == 0
    assert skill_router.estimate_transcript_tokens(tmp_path / "nonexistent.jsonl") == 0
    empty = tmp_path / "empty.jsonl"
    empty.write_bytes(b"")
    assert skill_router.estimate_transcript_tokens(empty) == 0

    # Plain non-JSONL text file falls back cleanly to size // 4
    plain = tmp_path / "plain.txt"
    plain.write_text("A" * 16_000, encoding="utf-8")
    assert skill_router.estimate_transcript_tokens(plain) == 4_000

    # Negative: discussion text mentioning "input_tokens", "CHECKPOINT", "compact_boundary", "summary",
    # bool/string input_tokens, and truncated/malformed JSON tail MUST NOT spoof usage or compaction!
    tr_disc = _write_jsonl(
        tmp_path / "discussion.jsonl",
        [
            {"type": "PLANNER_RESPONSE", "status": "DONE", "input_tokens": 111_000, "cache_read_tokens": 9_000},
            {"type": "USER_MESSAGE", "content": 'Please fix "input_tokens": 999999 and "CHECKPOINT" and "compact_boundary" and "summary" bugs.'},
            {"type": "GENERIC", "input_tokens": True, "cache_read_tokens": "500000", "content": "booleans and strings ignored"},
            '{"type": "PLANNER_RESPONSE", "input_tokens": 999999, "truncated_line',
        ],
    )
    assert skill_router.estimate_transcript_tokens(tr_disc) == 120_000

    # Escalation from 512 KB tail cap to 4 MB tail cap when recent tool output exceeds 512 KB
    tr_big_tail = _write_jsonl(
        tmp_path / "big_tail.jsonl",
        [
            {"type": "PLANNER_RESPONSE", "status": "DONE", "input_tokens": 55_000, "cache_read_tokens": 5_000},
            *[{"type": "GENERIC", "content": "z" * 20_000} for _ in range(35)],  # ~700 KB > 512 KB
        ],
    )
    assert tr_big_tail.stat().st_size > 512 * 1024
    assert skill_router.estimate_transcript_tokens(tr_big_tail) == 60_000


def test_watermark_384k_default_threshold_profile_override_and_compact_suppression(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    prof = tmp_path / "profile.json"
    prof.write_text(json.dumps({"title": "[Test]"}), encoding="utf-8")

    # 383,999 tokens (< 384k default): NO banner
    tr_below = _write_jsonl(
        tmp_path / "below.jsonl",
        [{"type": "PLANNER_RESPONSE", "status": "DONE", "input_tokens": 383_999, "cache_read_tokens": 0}],
    )
    _, user_below = skill_router._build_hook_parts("continue work", cwd=proj, profile_path=prof, transcript_path=tr_below)
    assert "Context watermark" not in user_below

    # 384,000 tokens (== 384k default = 512k * 3/4): emits banner
    tr_at = _write_jsonl(
        tmp_path / "at.jsonl",
        [{"type": "PLANNER_RESPONSE", "status": "DONE", "input_tokens": 300_000, "cache_read_tokens": 84_000}],
    )
    _, user_at = skill_router._build_hook_parts("continue work", cwd=proj, profile_path=prof, transcript_path=tr_at)
    assert "~384k / 384k" in user_at and "/compact" in user_at

    # /compact prompt suppresses banner (including uppercase & trailing args), while non-command /compactness still warns
    for cmd in ("/compact", "  /COMPACT  ", "/compact preserve key equations"):
        _, user_cmd = skill_router._build_hook_parts(cmd, cwd=proj, profile_path=prof, transcript_path=tr_at)
        assert "Context watermark" not in user_cmd
    _, user_noncmd = skill_router._build_hook_parts("/compactness analysis", cwd=proj, profile_path=prof, transcript_path=tr_at)
    assert "Context watermark" in user_noncmd

    # End-to-end post-CHECKPOINT on >2 MB file produces ZERO banner
    tr_post_cp = _write_jsonl(
        tmp_path / "post_cp.jsonl",
        [
            *[{"type": "GENERIC", "content": "w" * 20_000} for _ in range(110)],
            {"type": "CHECKPOINT", "status": "DONE", "input_tokens": 448_000, "output_tokens": 4_800},
        ],
    )
    _, user_cp = skill_router._build_hook_parts("continue work", cwd=proj, profile_path=prof, transcript_path=tr_post_cp)
    assert "Context watermark" not in user_cp

    # Explicit compact_warn_tokens=0 disables banner even above 384k
    prof_off = tmp_path / "profile_off.json"
    prof_off.write_text(json.dumps({"compact_warn_tokens": 0}), encoding="utf-8")
    _, user_off = skill_router._build_hook_parts("continue work", cwd=proj, profile_path=prof_off, transcript_path=tr_at)
    assert "Context watermark" not in user_off


def test_watermark_same_prompt_suppression_step_hysteresis_and_post_compact_rearm(tmp_path: Path) -> None:
    proj = tmp_path / "proj_hyst"
    proj.mkdir()
    prof = tmp_path / "profile.json"
    prof.write_text(json.dumps({"title": "[Test]"}), encoding="utf-8")
    tr = tmp_path / "session.jsonl"
    sid = f"wm_hyst_{tmp_path.name}"

    def _set_tokens(toks: int) -> None:
        _write_jsonl(tr, [{"type": "PLANNER_RESPONSE", "status": "DONE", "input_tokens": toks, "cache_read_tokens": 0}])

    # 1. Initial crossing at 386k emits once; repeated invocations with same prompt (same_prompt=True) emit 0 repeats
    _set_tokens(386_000)
    _, u1 = skill_router._build_hook_parts("run step A", cwd=proj, profile_path=prof, session_id=sid, transcript_path=tr)
    assert "~386k / 384k" in u1
    for _ in range(3):
        _, u_rep = skill_router._build_hook_parts("run step A", cwd=proj, profile_path=prof, session_id=sid, transcript_path=tr)
        assert "Context watermark" not in u_rep
    # Empty prompt continuation on an existing session cache is also suppressed
    _, u_empty = skill_router._build_hook_parts("", cwd=proj, profile_path=prof, session_id=sid, transcript_path=tr)
    assert "Context watermark" not in u_empty

    # 2. New user prompts at 405k and 420k (< 386k + 48k = 434k) emit 0 repeat banners
    _set_tokens(405_000)
    _, u2 = skill_router._build_hook_parts("check metric 2", cwd=proj, profile_path=prof, session_id=sid, transcript_path=tr)
    assert "Context watermark" not in u2
    _set_tokens(420_000)
    _, u3 = skill_router._build_hook_parts("check metric 3", cwd=proj, profile_path=prof, session_id=sid, transcript_path=tr)
    assert "Context watermark" not in u3

    # 3. Climbing >= +48k (435k >= 386k + 48k) emits 1 escalated reminder, then stays quiet on same_prompt
    _set_tokens(435_000)
    _, u4 = skill_router._build_hook_parts("check metric 4", cwd=proj, profile_path=prof, session_id=sid, transcript_path=tr)
    assert "~435k / 384k" in u4
    _, u4_same = skill_router._build_hook_parts("check metric 4", cwd=proj, profile_path=prof, session_id=sid, transcript_path=tr)
    assert "Context watermark" not in u4_same

    # 4. Dropping below 384k after /compact clears cached watermark and cleanly re-arms on next crossing
    _, u_cmp = skill_router._build_hook_parts("/compact", cwd=proj, profile_path=prof, session_id=sid, transcript_path=tr)
    assert "Context watermark" not in u_cmp
    _write_jsonl(tr, [{"type": "CHECKPOINT", "status": "DONE", "input_tokens": 435_000, "output_tokens": 4_800}])
    _, u_low = skill_router._build_hook_parts("continue post compact", cwd=proj, profile_path=prof, session_id=sid, transcript_path=tr)
    assert "Context watermark" not in u_low
    _set_tokens(385_000)
    _, u_rearm = skill_router._build_hook_parts("cross threshold again", cwd=proj, profile_path=prof, session_id=sid, transcript_path=tr)
    assert "~385k / 384k" in u_rearm


# ---------------------------------------------------------------------------
# 2. Colab Zombie Session Cleanup Regression Suite (colab_hub*.py)
# ---------------------------------------------------------------------------


def test_session_absent_from_complete_pool_checks_vanished_and_inspection_gates() -> None:
    # Session STILL present in pool["sessions"] MUST still be treated as absent when listed in pool["vanished"]!
    for vanished_payload in (
        ["hub_z_str"],
        [{"name": "hub_z_str", "account": "acct_primary"}],
        [{"session": "hub_z_str", "account": "acct_primary"}],
        {"acct_primary": ["hub_z_str"]},
    ):
        pool = _complete_pool(
            sessions=[{"name": "hub_z_str", "account": "acct_primary"}, {"name": "hub_alive", "account": "acct_primary"}],
            server=[{"session": "hub_alive", "account": "acct_primary"}],
            vanished=vanished_payload,
        )
        assert plan._session_absent_from_complete_pool(pool, "hub_z_str", "acct_primary") is True
        assert plan._session_absent_from_complete_pool(pool, "hub_alive", "acct_primary") is False

    # Negative: incomplete server_inspection or account error MUST return False even if listed in vanished!
    incomplete = _complete_pool(sessions=[{"name": "hub_z_str"}], vanished=["hub_z_str"], complete=False)
    assert plan._session_absent_from_complete_pool(incomplete, "hub_z_str", "acct_primary") is False

    acct_err = _complete_pool(
        sessions=[{"name": "hub_z_str", "account": "acct_primary"}],
        vanished=["hub_z_str"],
        errors={"acct_primary": "503"},
    )
    assert plan._session_absent_from_complete_pool(acct_err, "hub_z_str", "acct_primary") is False
    assert plan._session_absent_from_complete_pool(acct_err, "hub_z_str", "acct_backup") is True


def test_reconcile_stops_nonleased_vanished_and_respects_sibling_safety(tmp_path: Path, monkeypatch, hub) -> None:
    hub_dir, repo, out_dir = tmp_path / "hub", tmp_path / "repo", tmp_path / "out"
    repo.mkdir()
    stopped: list[str] = []
    live_pids = {424242}
    monkeypatch.setitem(hub, "_pid_alive", lambda pid: pid in live_pids)
    monkeypatch.setitem(hub, "probe_session_alive", lambda _s, _r="": None)
    monkeypatch.setitem(hub, "_stop_session", lambda s: stopped.append(s) or True)

    pool = _complete_pool(
        sessions=[
            {"name": "hub_nl_dead", "account": "acct_primary"},
            {"name": "hub_nl_shared", "account": "acct_primary"},
            {"name": "hub_leased_dead", "account": "acct_primary"},
        ],
        vanished=[
            {"name": "hub_nl_dead", "account": "acct_primary"},
            {"name": "hub_nl_shared", "account": "acct_primary"},
            {"name": "hub_leased_dead", "account": "acct_primary"},
        ],
    )

    with hub["_db"](hub_dir) as db:
        # 1. Non-leased vanished job with dead watcher -> failed + _stop_session called
        _insert_job(db, jid="nl_dead", repo=repo, out_dir=out_dir / "nl_dead", session="hub_nl_dead", runner_pid=999999)
        # 2. Non-leased session with one dead sibling + one LIVE sibling -> dead sibling fails, VM NOT stopped (I1)!
        _insert_job(db, jid="nl_sib_dead", repo=repo, out_dir=out_dir / "nl_sd", session="hub_nl_shared", runner_pid=888888)
        _insert_job(db, jid="nl_sib_live", repo=repo, out_dir=out_dir / "nl_sl", session="hub_nl_shared", runner_pid=424242)
        # 3. Leased vanished job -> failed + lease marked RETIRING_LEASE (not directly stopped inside _reconcile)
        _insert_lease(db, session="hub_leased_dead", idle_since=None)
        _insert_job(db, jid="ls_dead", repo=repo, out_dir=out_dir / "ls_dead", session="hub_leased_dead", keep_session=1, runner_pid=777777)
        # 4. Non-leased CANCEL_REQUESTED job -> cancelled + _stop_session called
        _insert_job(
            db, jid="nl_cancel", repo=repo, out_dir=out_dir / "nl_cancel",
            session="hub_nl_cancel", runner_pid=666666, last_note=hub["CANCEL_REQUESTED"],
        )

        stopped_out: set[str] = set()
        hub["_reconcile"](db, hub_dir=hub_dir, spawn_workers=False, pool=pool, stopped_out=stopped_out)
        jobs = {r["id"]: dict(r) for r in db.execute("SELECT * FROM jobs")}
        lease = dict(db.execute("SELECT * FROM leases WHERE session='hub_leased_dead'").fetchone())

    assert jobs["nl_dead"]["status"] == "failed" and "remote session vanished" in jobs["nl_dead"]["last_note"]
    assert jobs["nl_sib_dead"]["status"] == "failed" and jobs["nl_sib_live"]["status"] == "running"
    assert jobs["ls_dead"]["status"] == "failed" and lease["idle_since"] == hub["RETIRING_LEASE"]
    assert jobs["nl_cancel"]["status"] == "cancelled"
    assert stopped == ["hub_nl_dead", "hub_nl_cancel"]
    assert stopped_out == {"hub_nl_dead", "hub_nl_cancel"}
    assert "hub_nl_shared" not in stopped and "hub_leased_dead" not in stopped


def test_maintain_leases_retires_on_dead_heartbeat_and_vanished_pool(tmp_path: Path, monkeypatch, hub) -> None:
    hub_dir = tmp_path / "hub"
    stopped: list[str] = []
    stop_results = {"hub_hb_dead": True, "hub_hb_retry": False, "hub_van_lease": True}
    keepalive_results = {"hub_hb_dead": False, "hub_hb_retry": False, "hub_hb_flaky": None}
    monkeypatch.setitem(hub, "_stop_session", lambda s: stopped.append(s) or stop_results.get(s, True))
    monkeypatch.setitem(hub, "_keepalive_session", lambda s: keepalive_results.get(s, True))

    now_ts = time.time()
    fresh_ts = (datetime.now() - timedelta(seconds=30)).isoformat(sep=" ", timespec="seconds")
    old_hb = now_ts - hub["HEARTBEAT_INTERVAL_SEC"] - 60.0

    with hub["_db"](hub_dir) as db:
        # Heartbeat dead + stop succeeds -> stopped & deleted
        _insert_lease(db, session="hub_hb_dead", idle_since=now_ts - 60, last_heartbeat=old_hb)
        # Heartbeat dead + stop fails transiently -> kept with RETIRING_LEASE (never silently leaked!)
        _insert_lease(db, session="hub_hb_retry", idle_since=now_ts - 60, last_heartbeat=old_hb)
        # Heartbeat transient None -> preserved untouched
        _insert_lease(db, session="hub_hb_flaky", idle_since=now_ts - 60, last_heartbeat=old_hb)
        # Vanished >5m lease -> _retire_lease calls _stop_session & deletes
        _insert_lease(db, session="hub_van_lease", idle_since=now_ts - 60, last_heartbeat=now_ts)
        # Already deregistered absent lease (NOT in pool["vanished"]) -> deleted without calling _stop_session
        _insert_lease(db, session="hub_gone_clean", idle_since=now_ts - 60, last_heartbeat=now_ts)
        # Young <5m lease listed in pool["vanished"] -> protected by ORPHAN_GRACE_SEC
        _insert_lease(db, session="hub_young_lease", created_at=fresh_ts, idle_since=now_ts - 10, last_heartbeat=now_ts)

        pool = _complete_pool(
            sessions=[
                {"name": "hub_hb_dead", "account": "acct_primary"},
                {"name": "hub_hb_retry", "account": "acct_primary"},
                {"name": "hub_hb_flaky", "account": "acct_primary"},
                {"name": "hub_van_lease", "account": "acct_primary"},
                {"name": "hub_young_lease", "account": "acct_primary"},
            ],
            vanished=[
                {"name": "hub_van_lease", "account": "acct_primary"},
                {"name": "hub_young_lease", "account": "acct_primary"},
            ],
        )
        handled: set[str] = set()
        released = hub["_maintain_leases"](db, now_ts=now_ts, pool=pool, handled_out=handled)
        remaining = {r["session"]: dict(r) for r in db.execute("SELECT * FROM leases")}

    assert released is True
    assert set(stopped) == {"hub_hb_dead", "hub_hb_retry", "hub_van_lease"}
    assert "hub_gone_clean" not in stopped and "hub_hb_flaky" not in stopped and "hub_young_lease" not in stopped
    assert "hub_hb_dead" not in remaining and "hub_van_lease" not in remaining and "hub_gone_clean" not in remaining
    assert remaining["hub_hb_retry"]["idle_since"] == hub["RETIRING_LEASE"]
    assert "hub_hb_flaky" in remaining and "hub_young_lease" in remaining
    assert "hub_van_lease" in handled


def test_reap_vanished_hub_sessions_eligibility_and_negative_guards(tmp_path: Path, monkeypatch, hub) -> None:
    hub_dir, repo, out_dir = tmp_path / "hub", tmp_path / "repo", tmp_path / "out"
    repo.mkdir()
    stopped: list[str] = []
    monkeypatch.setitem(hub, "_stop_session", lambda s: stopped.append(s) or True)

    old_ts = "2026-12-01 08:00:00"
    young_ts = (datetime.now() - timedelta(seconds=30)).isoformat(sep=" ", timespec="seconds")

    with hub["_db"](hub_dir) as db:
        # Running job on hub_busy -> MUST NOT be reaped (I1)
        _insert_job(db, jid="j_busy", repo=repo, out_dir=out_dir / "busy", session="hub_busy", status="running", runner_pid=12345)
        # Hub-known custom attached session (done job, not hub_* prefix) -> ELIGIBLE for reaping
        _insert_job(db, jid="j_att", repo=repo, out_dir=out_dir / "att", session="attached_done_vm", status="done")
        # Young idle lease whose vanished entry is a bare string with NO created_at in pool -> MUST NOT be reaped!
        _insert_lease(db, session="hub_young_db_lease", created_at=young_ts, idle_since=time.time() - 10, last_heartbeat=time.time())
        # Known session on an account with an inspection error (bare string in vanished) -> MUST NOT be reaped!
        _insert_lease(db, session="hub_err_acct", account="acct_backup", created_at=old_ts)

        # Negative: incomplete server_inspection -> reaps nothing
        incomplete_pool = _complete_pool(
            vanished=[{"name": "hub_dead_dict", "account": "acct_primary", "created_at": old_ts}],
            complete=False,
        )
        assert hub["_reap_vanished_hub_sessions"](db, incomplete_pool) is False
        assert stopped == []

        # Mixed vanished list with eligible zombies + all protected negative cases
        mixed_pool = _complete_pool(
            sessions=[
                {"name": "hub_dead_str", "account": "acct_primary", "created_at": old_ts},
                {"name": "hub_young_meta", "account": "acct_primary", "created_at": young_ts},
            ],
            vanished=[
                {"name": "hub_dead_dict", "account": "acct_primary", "created_at": old_ts},
                {"session": "hub_dead_sesskey", "account": "acct_primary", "created_at": old_ts},
                "hub_dead_str",
                "attached_done_vm",
                {"name": "c080_unmanaged_vm", "account": "acct_primary", "created_at": old_ts},
                "motip_unmanaged_str",
                "hub_young_meta",
                "hub_young_db_lease",
                {"name": "hub_busy", "account": "acct_primary", "created_at": old_ts},
                "hub_err_acct",
                "hub_skipped_dedup",
            ],
            errors={"acct_backup": "timeout"},
        )
        reaped = hub["_reap_vanished_hub_sessions"](db, mixed_pool, skip_sessions={"hub_skipped_dedup"})
        remaining_leases = {r["session"] for r in db.execute("SELECT session FROM leases")}

    assert reaped is True
    assert stopped == ["hub_dead_dict", "hub_dead_sesskey", "hub_dead_str", "attached_done_vm"]
    for protected in (
        "c080_unmanaged_vm", "motip_unmanaged_str", "hub_young_meta",
        "hub_young_db_lease", "hub_busy", "hub_err_acct", "hub_skipped_dedup",
    ):
        assert protected not in stopped
    assert {"hub_young_db_lease", "hub_err_acct"} <= remaining_leases


def test_dispatch_tick_dedup_reaping_idle_modes_and_readonly_status(tmp_path: Path, monkeypatch, hub) -> None:
    hub_dir, repo, out_dir, vault = tmp_path / "hub", tmp_path / "repo", tmp_path / "out", tmp_path / "vault"
    repo.mkdir()
    vault.mkdir()
    stopped: list[str] = []
    fetch_calls: list[bool] = []
    old_ts = "2026-12-01 08:00:00"

    monkeypatch.setitem(hub, "_pid_alive", lambda _pid: False)
    monkeypatch.setitem(hub, "probe_session_alive", lambda _s, _r="": None)
    monkeypatch.setitem(hub, "_stop_session", lambda s: stopped.append(s) or True)
    monkeypatch.setitem(hub, "_resolve_vault", lambda v: Path(v).resolve() if v else None)

    pool_with_zombies = _complete_pool(
        sessions=[
            {"name": "hub_nl_van", "account": "acct_primary", "created_at": old_ts},
            {"name": "hub_lease_van", "account": "acct_primary", "created_at": old_ts},
            {"name": "hub_orphan_z", "account": "acct_primary", "created_at": old_ts},
            {"name": "c080_keep", "account": "acct_primary", "created_at": old_ts},
        ],
        vanished=[
            {"name": "hub_nl_van", "account": "acct_primary", "created_at": old_ts},
            {"name": "hub_lease_van", "account": "acct_primary", "created_at": old_ts},
            {"name": "hub_orphan_z", "account": "acct_primary", "created_at": old_ts},
            {"name": "c080_keep", "account": "acct_primary", "created_at": old_ts},
        ],
    )

    def fake_fetch(_hd, *, force_live_usage=False):
        fetch_calls.append(bool(force_live_usage))
        if stopped:
            # Post-reap refresh reflects freed sessions
            rem = [s for s in pool_with_zombies["sessions"] if s["name"] not in stopped]
            van = [v for v in pool_with_zombies["vanished"] if v["name"] not in stopped]
            return _complete_pool(sessions=rem, vanished=van)
        return pool_with_zombies

    monkeypatch.setitem(hub, "fetch_pool_state", fake_fetch)

    now_ts = time.time()
    with hub["_db"](hub_dir) as db:
        _insert_job(db, jid="j_nl", repo=repo, out_dir=out_dir / "nl", session="hub_nl_van", runner_pid=111111)
        _insert_lease(db, session="hub_lease_van", created_at=old_ts, idle_since=now_ts - 60.0, last_heartbeat=now_ts)

    # 1. _status MUST stay strictly read-only: zero DB mutations, zero _stop_session calls!
    st = hub["_status"](hub_dir, vault=None)
    assert stopped == []
    assert st["running"] == 1 and len(st["leases"]) == 1

    # 2. dispatch_tick reaps each vanished hub session AT MOST ONCE (no duplicate stops!) and refreshes pool!
    fetch_calls.clear()
    tick_st = hub["dispatch_tick"](hub_dir, vault=None, spawn_workers=False)
    assert stopped == ["hub_nl_van", "hub_lease_van", "hub_orphan_z"]
    assert "c080_keep" not in stopped
    assert fetch_calls == [False, True]
    assert tick_st["running"] == 0 and tick_st["leases"] == []

    # 3. Zero active/queued/leased jobs:
    #    - vault=None, force_refresh=False -> does NOT invoke fetch_pool_state (preserves local-only isolation)
    #    - vault set -> fetches pool and reaps stray hub_* vanished zombies
    #    - vault=None, force_refresh=True -> fetches pool and reaps stray hub_* vanished zombies
    stopped.clear()
    fetch_calls.clear()
    hub["dispatch_tick"](hub_dir, vault=None, spawn_workers=False, force_refresh=False)
    assert fetch_calls == [] and stopped == []

    hub_dir2 = tmp_path / "hub_vault_idle"
    monkeypatch.setitem(hub, "fetch_pool_state", lambda _hd, *, force_live_usage=False: (
        fetch_calls.append(bool(force_live_usage)) or _complete_pool(
            vanished=[
                {"name": "hub_idle_stray", "account": "acct_primary", "created_at": old_ts},
                {"name": "c080_idle_keep", "account": "acct_primary", "created_at": old_ts},
            ]
        )
    ))
    hub["dispatch_tick"](hub_dir2, vault=vault, spawn_workers=False)
    assert stopped == ["hub_idle_stray"]
    assert fetch_calls == [False, True]

    stopped.clear()
    fetch_calls.clear()
    hub["dispatch_tick"](hub_dir2, vault=None, spawn_workers=False, force_refresh=True)
    assert stopped == ["hub_idle_stray"]
    assert fetch_calls == [True, True]


def test_charter_line_budgets_for_owned_modules() -> None:
    budgets = {
        SKILL_ROUTER_PY: 1000,
        COLAB_HUB_PY: 900,
        ROOT / "extras" / "ops" / "colab" / "cli.py": 1000,
        COLAB_HUB_PLANNING_PY: 1000,
    }
    for path, cap in budgets.items():
        line_count = len(path.read_text(encoding="utf-8").splitlines())
        assert line_count <= cap, f"{path.name} exceeded {cap}-line budget: {line_count}L"
