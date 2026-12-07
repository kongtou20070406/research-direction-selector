"""v7.14.0 tests: PreInvocation prompt compression, zero-churn quota bands, coding-turn paper silence & `rds ask`."""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load(rel: str, name: str):
    path = ROOT / rel
    parent = str(path.parent)
    if parent not in sys.path:
        sys.path.insert(0, parent)
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


sr = _load("scripts/skill_router.py", "v714_skill_router")
eb = _load("scripts/experience_brief.py", "v714_experience_brief")
qr = _load("scripts/quota_router.py", "v714_quota_router")
rs = _load("scripts/rds_status.py", "v714_rds_status")
rc = _load("scripts/rds_cli.py", "v714_rds_cli")


def test_parallel_tab_flapping_does_not_renag_while_peers_remain_present(tmp_path, monkeypatch):
    state_file = tmp_path / "router_state.json"
    monkeypatch.setenv("SKILL_ROUTER_STATE", str(state_file))
    ws = tmp_path / "repo"
    ws.mkdir()

    # Session A starts, then Session B enters -> B sees parallel notice once
    sr._turn_context_for_session("work a", str(ws), None, "sess-a", now=1000.0)
    out_b1 = sr._turn_context_for_session("work b1", str(ws), None, "sess-b", now=1020.0)
    assert "Parallel Tab Active" in out_b1 or "并行会话" in out_b1

    # Session C also joins the same workspace -> B already knows workspace is shared, MUST NOT spam again
    sr._turn_context_for_session("work c", str(ws), None, "sess-c", now=1030.0)
    out_b2 = sr._turn_context_for_session("work b2", str(ws), None, "sess-b", now=1040.0)
    assert "Parallel Tab Active" not in out_b2 and "并行会话" not in out_b2


def test_quota_brief_uses_stable_coarse_bands_preventing_delta_churn():
    now1 = dt.datetime(2026, 12, 7, 13, 30, 0, tzinfo=dt.timezone.utc)
    now2 = dt.datetime(2026, 12, 7, 13, 38, 0, tzinfo=dt.timezone.utc)
    prof = {"quota_routing": False, "quota_pools": {"coding": ["cursor/m", "codex/m"]}}
    q1 = [
        {"provider": "cursor", "kind": "subscription", "plan": "Pro", "user": "u1",
         "windows": [{"name": "Weekly", "used": 7.7, "remaining": 92.3, "resetsAt": "2026-12-09T02:55:00Z"}],
         "lastServedAt": "2026-12-07T01:00:00Z"},
        {"provider": "codex", "kind": "subscription", "plan": "prolite", "user": "u1",
         "windows": [{"name": "7 days", "used": 81.0, "remaining": 19.0, "resetsAt": "2026-12-10T07:00:00Z"}],
         "lastServedAt": "2026-12-07T05:00:00Z"},
        {"provider": "codex", "kind": "subscription", "plan": "plus", "user": "u2",
         "windows": [{"name": "7 days", "used": 0.0, "remaining": 100.0, "resetsAt": "2026-12-14T05:00:00Z"}],
         "lastServedAt": "2026-11-13T08:00:00Z"},
    ]
    # Slight drift 8 minutes later (92.3->91.9, 19.0->18.2) must emit the EXACT SAME brief line (0 delta churn!)
    q2 = json.loads(json.dumps(q1))
    q2[0]["windows"][0]["remaining"] = 91.9
    q2[0]["windows"][0]["used"] = 8.1
    q2[1]["windows"][0]["remaining"] = 18.2
    q2[1]["windows"][0]["used"] = 81.8

    l1 = qr.brief_quota_lines(prof, quotas=q1, online_models={"cursor/m", "codex/m"}, cooldowns={}, now=now1, snapshots=[])
    l2 = qr.brief_quota_lines(prof, quotas=q2, online_models={"cursor/m", "codex/m"}, cooldowns={}, now=now2, snapshots=[])
    assert l1 == l2 and len(l1) == 1
    assert len(l1[0]) <= 105


def test_paper_gate_brief_stays_silent_during_coding_when_errors_zero(tmp_path):
    proj = tmp_path / "proj"
    paper = proj / "paper"
    paper.mkdir(parents=True)
    (paper / "main.tex").write_text("\\documentclass{article}\\begin{document}hi\\end{document}\n", encoding="utf-8")
    (paper / "paper_gate.json").write_text('{"main_tex": "main.tex"}\n', encoding="utf-8")
    (paper / "paper_gate_report.md").write_text("# Report\n- Errors: 0\n- Sorry: 0\n- Warnings: 2\n", encoding="utf-8")
    # Non-paper coding prompt with errors==0 and no lock -> silent!
    assert rs.brief_paper_lines(proj, prompt="把 --allow-tf32 默认开启并重跑单测") == []
    # Paper prompt -> emits compact pulse
    paper_lines = rs.brief_paper_lines(proj, prompt="帮我润色一下论文摘要")
    assert len(paper_lines) == 1 and "论文门禁：" in paper_lines[0]


def test_rds_ask_builds_compact_dispatch_argv_and_cleans_temp_file(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()
    captured: dict = {}

    class _FakeDispatch:
        def main(self, argv):
            captured["argv"] = list(argv)
            pf = Path(argv[argv.index("--prompt-file") + 1])
            captured["prompt"] = pf.read_text(encoding="utf-8").strip()
            captured["pf"] = pf
            return 0

    monkeypatch.setattr(rc, "_load_script", lambda name: _FakeDispatch() if name == "dispatch_gpt" else None)
    assert rc.main(["ask", "--repo", str(tmp_path), "--model", "auto:review", "check edge cases"]) == 0
    assert captured["prompt"] == "check edge cases"
    assert "--sandbox" in captured["argv"] and "read-only" in captured["argv"]
    assert "--model" in captured["argv"] and "auto:review" in captured["argv"]
    assert not captured["pf"].exists()

    # With --write -> switches to workspace-write + --allow
    assert rc.main(["ask", "--repo", str(tmp_path), "--write", "a.py,b.py", "fix bug"]) == 0
    assert "workspace-write" in captured["argv"] and "--allow" in captured["argv"]
    assert "a.py" in captured["argv"] and "b.py" in captured["argv"]


def test_obelisk_bridge_search_and_recent_query_and_resume_nudge(tmp_path, monkeypatch):
    import subprocess
    ob = _load("scripts/obelisk_bridge.py", "v714_obelisk_bridge")
    monkeypatch.setattr(ob, "resolve_obelisk_cmd", lambda: ["node", "obelisk.js"])

    def fake_search_runner(cmd, **kwargs):
        assert "--search" in cmd and "--project-path" in cmd and "--nonce" in cmd
        return subprocess.CompletedProcess(
            cmd, 0,
            stdout=json.dumps([
                {
                    "message": {
                        "uuid": "antigravity:s1:L1",
                        "text": "pure IEEE FP32 required for final eval",
                        "timestamp": "2026-12-07T10:00:00Z",
                        "source": "antigravity",
                    },
                    "session": {"id": "antigravity:s1", "title": "TF32 check", "source": "antigravity"},
                    "rank": -12.5,
                    "context": [],
                }
            ]),
            stderr="",
        )

    res = ob.recall_search("FP32", project_path=str(tmp_path), runner=fake_search_runner)
    assert res["ok"] is True and res["count"] == 1
    assert res["hits"][0]["session_id"] == "antigravity:s1"
    assert res["hits"][0]["title"] == "TF32 check"
    assert res["hits"][0]["uuid"] == "antigravity:s1:L1"
    assert "IEEE FP32" in res["hits"][0]["snippet"]

    seen_qfiles = []
    def fake_query_runner(cmd, **kwargs):
        qf = Path(cmd[cmd.index("--query") + 1])
        seen_qfiles.append(qf)
        assert qf.is_file() and "SELECT id, title" in qf.read_text(encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"sessions": [{"id": "s1", "title": "Recent"}], "memories": []}), stderr="")

    rec = ob.recall_recent(project_path=str(tmp_path), runner=fake_query_runner)
    assert rec["ok"] is True and len(rec["sessions"]) == 1
    assert seen_qfiles and not seen_qfiles[0].exists()

    # Post-resume prompt nudges `rds recall` only when obelisk is present
    monkeypatch.setenv("SKILL_ROUTER_STATE", str(tmp_path / "sr_state.json"))
    monkeypatch.setattr(sr.shutil, "which", lambda name: "obelisk" if name == "obelisk" else None)
    nudge = sr._turn_context_for_session("按之前方案继续推进", str(tmp_path), None, "sess-rec", now=500.0)
    assert "rds recall" in nudge


def test_rds_colab_forwards_to_colab_hub_and_runner_overflows_on_503(monkeypatch):
    seen = {}

    class _FakeHub:
        def main(self, argv):
            seen["argv"] = list(argv)
            return 0

    monkeypatch.setattr(rc, "_load_path", lambda name, path: _FakeHub() if name == "rds_colab_hub" else None)
    assert rc.main(["colab"]) == 0
    assert seen["argv"] == ["status"]
    assert rc.main(["colab", "warm", "--gpus", "H100,A100,G4,L4"]) == 0
    assert seen["argv"] == ["warm", "--gpus", "H100,A100,G4,L4"]

    runner_src = (ROOT / "extras" / "ops" / "colab_runner.sh").read_text(encoding="utf-8")
    assert "502|503|504|412|429" in runner_src
    assert '!= 124' in runner_src

