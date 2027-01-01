"""Tests for v8.28.12 upstream Obelisk CLI memory, --attune, provenance & cognitive-MD sync-plan bridge."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from rds.memory import obelisk as ob  # noqa: E402  # noqa: E402
import rds_cli  # noqa: E402


def test_lock_retry_and_json_error_detection(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(ob, "resolve_obelisk_cmd", lambda: ["fake-obelisk"])
    calls = {"n": 0}

    def flaky_runner(cmd, **kw):
        calls["n"] += 1
        if calls["n"] == 1:
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"error": "database is locked"}), stderr="")
        return subprocess.CompletedProcess(
            cmd, 0,
            stdout=json.dumps({"sessions": [{"id": "s1", "title": "Recovered"}], "memories": []}),
            stderr="",
        )

    res = ob.recall_recent(project_path=str(tmp_path), runner=flaky_runner, retry_backoff_s=0.0)
    assert res["ok"] is True and calls["n"] == 2 and res["sessions"][0]["id"] == "s1"

    # Persistent lock MUST return ok=False, locked=True (never silent empty ok=True)
    def always_locked(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"error": "database is locked"}), stderr="")

    res_lock = ob.recall_recent(project_path=str(tmp_path), runner=always_locked, retry_backoff_s=0.0)
    assert res_lock["ok"] is False and res_lock["locked"] is True and "locked" in (res_lock["error"] or "")

    # Leading stdout `Warning:` noise emitted during incremental indexing must still parse trailing JSON
    def noisy_stdout(cmd, **kw):
        out = (
            "Warning: skipped transcript changed during indexing\n"
            "Warning: incomplete source inventory\n"
            + json.dumps({"project": "p1", "memories": [{"id": "mem-w", "path": str(tmp_path), "summary": "ok", "anchors": None}]})
        )
        return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")

    res_noisy = ob.recall_memories("ok", global_scope=True, runner=noisy_stdout, retry_backoff_s=0.0)
    assert res_noisy["ok"] is True and res_noisy["count"] == 1 and res_noisy["memories"][0]["id"] == "mem-w"


def test_recall_memories_context_and_file_history(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(ob, "resolve_obelisk_cmd", lambda: ["fake-obelisk"])
    live_note = tmp_path / "BELIEFS.md"
    live_note.write_text("# Beliefs\n", encoding="utf-8")
    missing_note = tmp_path / "GONE.md"

    seen_scripts: list[str] = []

    def mock_runner(cmd, **kw):
        script_path = Path(cmd[-1])
        js = script_path.read_text(encoding="utf-8")
        seen_scripts.append(js)
        if "memories(" in js:
            payload = {
                "project": "demo-proj",
                "memories": [
                    {
                        "id": "mem-1",
                        "path": str(live_note),
                        "summary": "Core invariance belief for recurrence",
                        "anchors": json.dumps(["K-012", "recurrence"]),
                        "project": "demo-proj",
                        "session_id": "s-1",
                        "created_at": "2026-12-15T01:00:00Z",
                        "rank": -1.5,
                    },
                    {
                        "id": "mem-2",
                        "path": str(missing_note),
                        "summary": "Old note deleted on disk",
                        "anchors": ["stale"],
                        "project": "demo-proj",
                        "created_at": "2026-12-10T01:00:00Z",
                    },
                ],
            }
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")
        if "context(" in js:
            payload = {
                "found": True,
                "context": {
                    "message": {"uuid": "u-9", "role": "assistant", "text": "Confirmed bound."},
                    "parentChain": [{"uuid": "u-8", "role": "user", "text": "Check bound"}],
                    "session": {"id": "s-1"},
                },
                "raw": {"text": "{\"raw\":1}", "totalLength": 9, "offset": 0, "limit": 1000, "hasMore": False},
            }
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")
        if "fileHistory(" in js:
            payload = {
                "matched_path": str(live_note),
                "events": [{
                    "timestamp": "2026-12-15T02:00:00Z",
                    "toolCall": {"id": "tc1", "message_uuid": "u-9", "name": "Edit", "input_json": "{\"path\":\"BELIEFS.md\"}"},
                    "session": {"id": "s-1", "title": "Update beliefs", "project": "demo-proj"},
                    "visibility": "visible",
                }],
            }
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")
        raise AssertionError(f"Unexpected script: {js}")

    mres = ob.recall_memories("recurrence", project_path=str(tmp_path), runner=mock_runner, retry_backoff_s=0.0)
    assert mres["ok"] is True and mres["count"] == 2 and mres["cjk_query_warning"] is None
    assert mres["memories"][0]["exists"] is True and mres["memories"][0]["anchors"] == ["K-012", "recurrence"]
    assert mres["memories"][1]["exists"] is False

    # CJK query emits explicit non-blocking guidance warning
    mres_zh = ob.recall_memories("循环不变性", project="demo-proj", runner=mock_runner, retry_backoff_s=0.0)
    assert mres_zh["ok"] is True and mres_zh["cjk_query_warning"] is not None

    cres = ob.recall_context("u-9", raw_offset=0, raw_limit=1000, runner=mock_runner, retry_backoff_s=0.0)
    assert cres["ok"] is True and cres["found"] is True and cres["raw"]["totalLength"] == 9

    fres = ob.recall_file_history(live_note, runner=mock_runner, retry_backoff_s=0.0)
    assert fres["ok"] is True and fres["count"] == 1 and fres["events"][0]["tool_name"] == "Edit"


def test_attune_remember_and_forget_guards_dry_run_and_apply(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(ob, "resolve_obelisk_cmd", lambda: ["fake-obelisk"])
    note = tmp_path / "NOTEBOOK.md"
    note.write_text("# Notebook\n", encoding="utf-8")

    # 1. Rejects missing file and CJK summary upfront before touching CLI
    bad_file = ob.attune_remember(tmp_path / "missing.md", summary="Valid English summary", apply=True)
    assert bad_file["ok"] is False and "existing regular file" in (bad_file["error"] or "")

    bad_cjk = ob.attune_remember(note, summary="这是中文摘要会被拒绝", apply=True)
    assert bad_cjk["ok"] is False and "CJK" in (bad_cjk["error"] or "")

    # 2. Dry-run by default NEVER calls runner
    def forbid_runner(*a, **kw):
        raise AssertionError("dry-run must never execute obelisk --attune")

    dry_rem = ob.attune_remember(note, summary="Key invariants for local architecture", anchors=["K-001", "核心不变式"], apply=False, runner=forbid_runner)
    assert dry_rem["ok"] is True and dry_rem["dry_run"] is True and dry_rem["applied"] is False
    assert dry_rem["record"]["anchors"] == ["K-001", "核心不变式"]

    dry_fgt = ob.attune_forget("mem-1", reason="Superseded by v2 note", apply=False, runner=forbid_runner)
    assert dry_fgt["ok"] is True and dry_fgt["dry_run"] is True and dry_fgt["applied"] is False

    # 3. Explicit apply=True invokes `--attune` with remember() / forget()
    seen_flags: list[str] = []

    def attune_runner(cmd, **kw):
        seen_flags.append(cmd[1])
        js = Path(cmd[2]).read_text(encoding="utf-8")
        if "remember(" in js:
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"id": "mem-99", "path": str(note.resolve())}), stderr="")
        if "forget(" in js:
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"id": "mem-99", "deleted_at": "2026-12-15T08:00:00Z"}), stderr="")
        raise AssertionError(js)

    ap_rem = ob.attune_remember(note, summary="Key invariants for local architecture", anchors=["K-001"], session_id="s-1", apply=True, runner=attune_runner)
    assert ap_rem["ok"] is True and ap_rem["applied"] is True and ap_rem["result"]["id"] == "mem-99"

    ap_fgt = ob.attune_forget("mem-99", reason="Superseded by v2 note", apply=True, runner=attune_runner)
    assert ap_fgt["ok"] is True and ap_fgt["applied"] is True and ap_fgt["result"]["id"] == "mem-99"
    assert seen_flags == ["--attune", "--attune"]


def test_memory_sync_plan_read_only_reconciliation_and_cli_dispatch(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "BELIEFS.md").write_text("# Beliefs\n", encoding="utf-8")
    (proj / "NOTEBOOK.md").write_text("# Notebook\n", encoding="utf-8")

    vault = tmp_path / "vault"
    (vault / "01-doctrine").mkdir(parents=True)
    (vault / "知识库" / "_数据").mkdir(parents=True)
    (vault / "00-index.md").write_text("# Index\n", encoding="utf-8")
    (vault / "01-doctrine" / "core.md").write_text("# Core\n", encoding="utf-8")
    (vault / "知识库" / "map.md").write_text("# Map\n", encoding="utf-8")
    # Raw JSONL under _数据 must NOT be listed as Markdown candidates
    (vault / "知识库" / "_数据" / "proj.jsonl").write_text("{}\n", encoding="utf-8")

    monkeypatch.setattr(ob, "resolve_obelisk_cmd", lambda: ["fake-obelisk"])

    def sync_runner(cmd, **kw):
        assert cmd[1] == "--query"
        payload = {
            "project": None,
            "memories": [
                {
                    "id": "mem-beliefs",
                    "path": str((proj / "BELIEFS.md").resolve()),
                    "summary": "Project beliefs note",
                    "anchors": ["proj", "beliefs"],
                    "project": "proj",
                    "created_at": "2026-12-14T00:00:00Z",
                },
                {
                    "id": "mem-stale",
                    "path": str((vault / "01-doctrine" / "deleted_old.md").resolve()),
                    "summary": "Removed legacy note",
                    "anchors": [],
                    "project": "vault",
                    "created_at": "2026-12-01T00:00:00Z",
                },
            ],
        }
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")

    plan = ob.memory_sync_plan(project_root=proj, vault_root=vault, runner=sync_runner, retry_backoff_s=0.0)
    assert plan["ok"] is True and plan["read_only"] is True and plan["obelisk_ok"] is True
    assert plan["counts"]["synced"] == 1
    assert plan["counts"]["unregistered"] == 4  # NOTEBOOK.md + 00-index.md + core.md + map.md
    assert plan["counts"]["stale_memories"] == 1
    assert all(u["path"].endswith(".md") for u in plan["unregistered"])

    # When Obelisk CLI is missing, sync-plan still lists local candidates gracefully
    monkeypatch.setattr(ob, "resolve_obelisk_cmd", lambda: None)
    plan_off = ob.memory_sync_plan(project_root=proj, vault_root=vault)
    assert plan_off["ok"] is True and plan_off["obelisk_available"] is False
    assert plan_off["counts"]["unregistered"] == 5

    # CLI wiring via rds_cli.main(["recall", "remember", ...]) dry-run + budgets
    rc = rds_cli.main(["recall", "remember", str(proj / "NOTEBOOK.md"), "--summary", "Project notebook summary", "--anchor", "proj", "--json"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0 and out["dry_run"] is True and out["applied"] is False

    # Module line caps enforced centrally by test_doc_hygiene.check_python_module_line_budget


def test_cold_review_p1_p2_fixes_json_nonzero_lock_scope_coverage_and_cjk(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(ob, "resolve_obelisk_cmd", lambda: ["fake-obelisk"])

    # P1-1: multiple JSON blobs + trailing log line MUST extract final valid payload (not leading warning)
    assert ob._extract_json('{"warning":"index busy"}\n{"hits":[{"id":"h1"}]}\ntrailing diagnostic line') == {"hits": [{"id": "h1"}]}

    # P1-2: nonzero exit code with JSON payload MUST return ok=False
    def nonzero_runner(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 1, stdout=json.dumps({"hits": []}), stderr="fatal error")

    r_nz = ob.recall_search("x", global_scope=True, runner=nonzero_runner, retry_backoff_s=0.0)
    assert r_nz["ok"] is False

    # P2-5: warning on stderr MUST NOT mask "database is locked" on stdout during retry detection
    seen_calls = {"n": 0}

    def stderr_warn_lock_runner(cmd, **kw):
        seen_calls["n"] += 1
        if seen_calls["n"] == 1:
            return subprocess.CompletedProcess(cmd, 1, stdout='{"error":"database is locked"}', stderr="Warning: transcript changed")
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"hits": [{"session_id": "s2", "snippet": "ok"}]}), stderr="")

    r_lk = ob.recall_search("ok", global_scope=True, runner=stderr_warn_lock_runner, retry_backoff_s=0.0)
    assert r_lk["ok"] is True and seen_calls["n"] == 2

    # P1-3: project-scoped recall_memories NEVER falls back to global scope when no session matches
    captured_js: list[str] = []

    def capture_runner(cmd, **kw):
        captured_js.append(Path(cmd[-1]).read_text(encoding="utf-8"))
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"project": "%proj%", "memories": []}), stderr="")

    ob.recall_memories("test", project_path=str(tmp_path / "proj"), runner=capture_runner, retry_backoff_s=0.0)
    assert "if (spec.scoped && !proj) return { project: null, memories: [] };" in captured_js[-1]
    assert "if (!proj && spec.scoped && spec.basename) proj = '%' + spec.basename + '%';" in captured_js[-1]

    # P1-4: sync-plan exposes memory_coverage_complete=False when total_active exceeds fetched rows
    proj = tmp_path / "cov_proj"
    proj.mkdir()
    (proj / "GOAL.md").write_text("# Goal\n", encoding="utf-8")

    def partial_sync_runner(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"total_active": 6000, "memories": []}), stderr="")

    plan_part = ob.memory_sync_plan(project_root=proj, include_vault=False, runner=partial_sync_runner, retry_backoff_s=0.0)
    assert plan_part["ok"] is True and plan_part["memory_coverage_complete"] is False
    assert plan_part["counts"]["active_obelisk_memories"] == 6000

    # P2-6: `--` escapes literal subcommand word queries (e.g., `rds recall -- context`)
    def lit_search_runner(cmd, **kw):
        assert "--search" in cmd and cmd[cmd.index("--search") + 1] == "context"
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"hits": []}), stderr="")

    from rds.memory import telemetry as _tel
    monkeypatch.setattr(ob, "recall_search", lambda q, **kw: {"ok": True, "count": 0, "hits": [], "query": q, "elapsed_s": 0.0})
    assert _tel.main(["--", "context", "--global"]) == 0

    # P2-9: supplementary-plane CJK (U+20000) rejected by validate_memory_summary
    assert ob.validate_memory_summary("Summary with \U00020000 ext-b ideograph") is not None

