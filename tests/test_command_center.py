import importlib.util
import json
import os
import sys
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "skills/research-gate/scripts/command_center.py"
SPEC = importlib.util.spec_from_file_location("command_center", SCRIPT)
center = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(center)


def put(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_command_center_reads_producer_formats(tmp_path):
    vault = tmp_path / "vault"
    repo = tmp_path / "project"
    data = vault / "知识库/_数据"
    put(data / "项目.json", json.dumps({
        "proj-alpha": {"root": str(repo), "library": "proj-alpha成果库"},
        "proj-beta": {"root": "../proj-beta", "library": "proj-beta成果库"},
        "proj-gamma": {"library": "proj-gamma成果库"},
    }))
    put(data / "proj-alpha.jsonl", '{"status":"active"}\n{"status":"superseded"}\n{"status":"retracted"}\n')
    put(data / "跨项目.jsonl", '{"status":"active"}\n')
    put(data / "总览刷新记录.jsonl", '{"status":"active"}\n')
    put(repo / "STATUS.md", """- 进行中：手写旧状态
<!-- AUTO:STATUS START（自动生成） -->
| 卡片 | 日期 | 裁定 | 改动类型 |
|---|---|---|---|
| 052 | 2026-11-25 | PARTIAL | 新方法 |
| 054 | 2026-11-26 | FAIL | 新方法 |
- 进行中：056 进行中
- 主线连续未过线：3 张；下一张卡必须写“跳出复盘”
<!-- AUTO:STATUS END -->
""")
    put(repo / "ledger/COLAB_LIVE_BOARD.md", "Updated: `2026-11-26 10:52:37` | Active: `2`\n"
        "Colab 额度: 剩余 `794.14 CU` | 消耗速率 `3.57/hr` | 活跃实例 `2`\n")
    put(tmp_path / "proj-beta/ledger/COLAB_LIVE_BOARD.md", "Updated: `2026-11-25 10:52` | Active: `1`\n"
        "Colab 额度: 剩余 `123.45 CU` | 活跃实例 `1`\n")
    put(vault / "proj-alpha成果库/90-自动生成/夜间任务状态.md", """**结果：有失败，见下表**

| 步骤 | 状态 | 说明 |
|---|---|---|
| 知识库与 STATUS 同步 | ok | 已刷新 |
| 卫生检查 | failed | 检查失败 |
| 计划任务自动清理 | warning | 保留 |
""")
    put(vault / "proj-alpha成果库/90-自动生成/外部投稿合并建议.md",
        "共 2 份待处理。并入方法：检查证据。\n")
    doctor = put(tmp_path / "doctor.json", json.dumps({
        "ok": False, "checks": {"routes": {"status": "FAIL"}, "knowledge": {"status": "OK"}},
    }))
    for idx, (library, name) in enumerate((
        ("proj-alpha成果库", "Early_EN.pdf"), ("proj-alpha成果库", "MainPaper/MainPaper_EN.pdf"),
        ("proj-alpha成果库", "MainPaper/MainPaper_ZH.pdf"), ("proj-beta成果库", "Beta_Conf.pdf"),
        ("proj-alpha成果库", "_已并入大稿/Archived_EN.pdf"),
    )):
        pdf = put(vault / library / "论文草稿" / name, "%PDF")
        os.utime(pdf, (1_700_000_000 + idx, 1_700_000_000 + idx))
    put(vault / "proj-gamma成果库/00-总览（先看这页）.md", "# Home")

    assert center.main(["--vault", str(vault), "--today", "2026-11-26", "--doctor-json", str(doctor)]) == 0
    text = (vault / center.PAGE).read_text(encoding="utf-8")
    assert len(text.splitlines()) < 45
    assert "更新 2026-11-26 · 同步 有失败" in text
    assert "知识库 2 条有效记录" in text and "总览刷新记录" not in text
    assert "794.14 CU · 活跃实例 2" in text and "123.45" not in text
    assert "| proj-alpha | 054 FAIL · 056 进行中 |" in text
    assert "手写旧状态" not in text
    assert r"[[proj-alpha成果库/论文草稿/MainPaper/MainPaper_EN.pdf\|MainPaper_EN]]" in text
    assert "MainPaper_ZH.pdf" in text and "Beta_Conf.pdf" in text and "Early_EN.pdf" not in text
    assert "Archived_EN.pdf" not in text
    assert r"[[proj-gamma成果库/00-总览（先看这页）\|proj-gamma成果库]]" in text
    actions = text.split("## 今日待拍板")[1]
    assert actions.count("\n- ") == 3
    assert "2 份待处理协作投稿（PR）" in actions and "跳出复盘" in actions
    assert "卫生检查" in actions and "doctor/routes" in actions and "计划任务自动清理" not in actions


def test_optional_inputs_can_be_missing(tmp_path):
    vault = tmp_path / "vault"
    out = tmp_path / "elsewhere.md"
    assert center.main(["--vault", str(vault), "--out", str(out),
                        "--doctor-json", str(tmp_path / "missing.json")]) == 0
    text = out.read_text(encoding="utf-8")
    assert "同步 未记录" in text and "知识库 0 条有效记录" in text
    assert "| proj-beta | — | — | — |" in text
    assert "暂无已记录的待拍板事项" in text


def test_paper_debt_local_gpu_and_north_star_radar(tmp_path):
    vault = tmp_path / "vault"
    data = vault / "知识库/_数据"
    paper_dir = tmp_path / "extra_paper"
    put(paper_dir / "paper_gate_report.md",
        "# paper_gate  extra  2026-11-26 13:00\nerrors 1 | sorry 2 | warnings 0\n\n- placeholder  5 allowed placeholder(s) (TBD)\n")
    proj_dir = vault / "extra"
    put(proj_dir / "program.json", json.dumps({
        "schema": "research-program/v1",
        "program": "extra",
        "north_star": {"current": "N@1", "versions": [{"id": "N@1", "date": "2026-11-26", "source": "GOAL", "statement": "test"}]},
        "propositions": [
            {"id": "P1", "statement": "parent", "anchored_to": "N@1", "status": "open", "claims": ["C1"]},
            {"id": "P1.1", "statement": "leaf", "parent": "P1", "route": "R1", "anchored_to": "N@1", "status": "supported", "claims": ["C1"], "tractable": True},
        ],
        "claims": [{"id": "C1", "statement": "c1", "propositions": ["P1.1"], "route": "R1", "status": "supported", "strength": "observed", "evidence": ["x.md"]}],
        "routes": [{"id": "R1", "question": "q", "targets": ["P1"], "status": "active", "kill": {"falsifier": "f"}}],
        "papers": [],
        "contributors": [],
    }, ensure_ascii=False))
    put(proj_dir / "x.md", "ok\n")
    put(data / "项目.json", json.dumps({"extra": {"root": "extra", "library": "extra成果库", "paper_dirs": [str(paper_dir)]}}, ensure_ascii=False))

    rc = center.main(["--vault", str(vault), "--today", "2026-11-26", "--no-toast", "--wrap", "train_extra", "--",
                      sys.executable, "-c", "print('done')"])
    assert rc == 0
    text = (vault / center.PAGE).read_text(encoding="utf-8")
    assert "本地 GPU train_extra ok" in text
    assert "| extra | err 1 · sorry 2 · TBD 5 |" in text
    assert "北极星可往回合（extra）：P1" in text
    assert "北极星可切新论文/并入大稿（extra）：P1" in text


def test_wrap_streams_log_file_and_guards_recurring_task_cleanup(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    log_file = tmp_path / "exp" / "task_run.log"
    rc = center.main([
        "--vault", str(vault), "--today", "2026-11-30", "--no-toast",
        "--log-file", str(log_file), "--wrap", "card070_local", "--",
        sys.executable, "-c", "import sys; print('epoch1 loss=0.12'); sys.exit(2)",
    ])
    assert rc == 2
    assert "epoch1 loss=0.12" in log_file.read_text(encoding="utf-8")
    text = (vault / center.PAGE).read_text(encoding="utf-8")
    assert "本地 GPU card070_local fail" in text and "exit 2" in text

    monkeypatch.setattr(center.sys, "platform", "win32")
    calls = []

    def fake_runner(cmd, **kwargs):
        calls.append(cmd)
        if "/Query" in cmd:
            name = cmd[cmd.index("/TN") + 1]
            if "Daemon" in name:
                xml = '<?xml version="1.0" encoding="UTF-16"?><Task><Triggers><LogonTrigger/></Triggers></Task>'
            elif "Every5Min" in name:
                xml = '<?xml version="1.0" encoding="UTF-16"?><Task><Triggers><TimeTrigger><Repetition><Interval>PT5M</Interval></Repetition></TimeTrigger></Triggers></Task>'
            else:
                xml = '<?xml version="1.0" encoding="UTF-16"?><Task><Triggers><TimeTrigger/></Triggers></Task>'
            return center.subprocess.CompletedProcess(cmd, 0, stdout=xml, stderr="")
        return center.subprocess.CompletedProcess(cmd, 0, stdout="SUCCESS", stderr="")

    backup_dir = tmp_path / "backups"
    assert center.cleanup_oneoff_task("PaperGate_Daemon", backup_dir, runner=fake_runner) == "kept_recurring"
    assert center.cleanup_oneoff_task("Monitor_Every5Min", backup_dir, runner=fake_runner) == "kept_recurring"
    assert not any("/Delete" in c for c in calls)

    assert center.cleanup_oneoff_task("LoopArc_Card070_Once", backup_dir, runner=fake_runner) == "deleted"
    assert center.cleanup_oneoff_task("LoopArc/Card070/Once", backup_dir, runner=fake_runner) == "deleted"
    assert (backup_dir / "LoopArc_Card070_Once.xml").is_file()
    assert (backup_dir / "LoopArc_Card070_Once_1.xml").is_file()
    assert any("/Delete" in c for c in calls)


def test_html_command_center_roles_focus_filter_and_colab_state(tmp_path):
    vault = tmp_path / "vault"
    (vault / ".obsidian").mkdir(parents=True)
    data = vault / "知识库/_数据"
    repo_active = tmp_path / "active_proj"
    repo_tool = tmp_path / "tool_proj"
    repo_tool.mkdir()
    put(repo_active / "program.json", json.dumps({
        "schema": "research-program/v1",
        "program": "active_proj",
        "focus": {"active": ["L1"]},
        "north_star": {"current": "N@1", "versions": [{"id": "N@1", "date": "2026-12-01", "source": "GOAL", "statement": "s"}]},
        "propositions": [
            {"id": "W1", "statement": "shelved", "anchored_to": "N@1", "status": "open", "claims": ["C1"]},
            {"id": "W1.1", "statement": "shelved leaf", "parent": "W1", "route": "R1", "anchored_to": "N@1", "status": "supported", "claims": ["C1"], "tractable": True},
            {"id": "L1", "statement": "active focus", "anchored_to": "N@1", "status": "open", "claims": ["C2"]},
            {"id": "L1.1", "statement": "active leaf", "parent": "L1", "route": "R1", "anchored_to": "N@1", "status": "supported", "claims": ["C2"], "tractable": True},
        ],
        "claims": [
            {"id": "C1", "statement": "c1", "propositions": ["W1.1"], "route": "R1", "status": "supported", "strength": "observed", "evidence": ["x.md"]},
            {"id": "C2", "statement": "c2", "propositions": ["L1.1"], "route": "R1", "status": "supported", "strength": "observed", "evidence": ["x.md"]},
        ],
        "routes": [{"id": "R1", "question": "q", "targets": ["L1"], "status": "active", "kill": {"falsifier": "f"}}],
        "papers": [],
        "contributors": [],
    }, ensure_ascii=False))
    put(repo_active / "x.md", "ok\n")
    put(data / "项目.json", json.dumps({
        "active_proj": {"role": "research", "status": "active", "mode": "program", "root": str(repo_active), "library": "active成果库"},
        "my_tool": {"role": "tool", "status": "active", "mode": "tool", "root": str(repo_tool), "description": "profiler"},
        "ext_ref": {"role": "reference", "status": "archived", "library": "02-外部参考/ext_ref", "description": "partner notes"},
    }, ensure_ascii=False))
    put(data / "colab_hub_state.json", json.dumps({
        "updated": "2026-12-02 21:00", "total_cu": 4686.5, "active_vms": 8, "queued": 1, "cap": 5,
        "accounts": [{"name": "acc1", "primary": True, "vms": 3, "balance": 2200.0, "rate": 11.5, "hours": "191.3h"}],
        "cooldowns": [{"account": "acc1", "gpu": "L4", "remaining_sec": 480, "reason": "http_503"}],
        "leases": [], "jobs": [],
    }, ensure_ascii=False))

    assert center.main(["--vault", str(vault), "--today", "2026-12-02", "--html-only"]) == 0
    html_file = vault / center.PAGE_HTML
    assert html_file.is_file()
    assert not (vault / center.PAGE).exists()
    html_text = html_file.read_text(encoding="utf-8")
    assert "4686.5" in html_text and "my_tool" in html_text and "ext_ref" in html_text
    assert "openTarget" in html_text and "getAbstractFileByPath" in html_text
    assert "http_503" in html_text and "档位熔断冷却" in html_text
    # Shelved W1 must be filtered out by focus.active=["L1"], while active L1 stays surfaced.
    assert "北极星可切新论文/并入大稿（active_proj）：L1" in html_text
    assert "W1" not in html_text.split('"actions":')[1].split('"research_projects":')[0]


def test_local_vs_colab_gpu_status_isolation_and_live_busy_merge(tmp_path):
    vault = tmp_path / "vault"
    (vault / ".obsidian").mkdir(parents=True)
    data = vault / "知识库/_数据"
    data.mkdir(parents=True)

    # 1. Record a real local wrapped job first -> writes local_gpu_status.json.
    rc = center.main([
        "--vault", str(vault), "--today", "2026-12-06", "--no-toast",
        "--wrap", "train_local_ok", "--", sys.executable, "-c", "print('rmse=0.08')",
    ])
    assert rc == 0
    saved_local = json.loads((data / center.LOCAL_GPU_FILE).read_text(encoding="utf-8"))
    assert saved_local["name"] == "train_local_ok" and saved_local["status"] == "ok"

    # 2. Colab notifications (via --run-source colab, colab_* name, or colab_runner summary) must NEVER overwrite local_gpu_status.json!
    assert center.main([
        "--vault", str(vault), "--today", "2026-12-06", "--no-toast",
        "--notify-run", "c079_reacher_s42", "--run-source", "colab",
        "--run-status", "fail", "--run-summary", "colab_runner exit 1 (/mnt/d/out)",
    ]) == 0
    assert center.main([
        "--vault", str(vault), "--today", "2026-12-06", "--no-toast",
        "--notify-run", "colab_s4_v52_abl_s42",
        "--run-status", "fail", "--run-summary", "Colab异常退出(rc=1)，产物已下载",
    ]) == 0
    still_local = json.loads((data / center.LOCAL_GPU_FILE).read_text(encoding="utf-8"))
    assert still_local["name"] == "train_local_ok" and still_local["status"] == "ok"

    # 3. Live RTX 5090 'busy' telemetry in colab_hub_state.json must NOT clobber historical local job 'ok' status!
    put(data / "colab_hub_state.json", json.dumps({
        "updated": "2026-12-06 11:00:00", "total_cu": 3441.9, "active_vms": 4, "queued": 0,
        "running_total": 0, "queued_total": 0, "jobs_total": 2, "jobs_truncated": False, "cap": 5,
        "local_gpu": {
            "name": "NVIDIA GeForce RTX 5090", "status": "busy", "util_pct": 97.0,
            "mem_used_mib": 31522.0, "mem_total_mib": 32607.0, "temp_c": 50.0,
            "active_job": "", "queued": 0, "telemetry_ok": True,
        },
        "accounts": [], "leases": [], "unmanaged_vms": [],
        "orphans": [{"endpoint": "gpu-a100-orph", "account": "acc1", "hardware": "a100"}],
        "jobs": [],
    }, ensure_ascii=False))
    snap = center._collect_dashboard(vault, today=center.date(2026, 12, 6))["html_snapshot"]
    assert snap["gpu"]["status"] == "busy"
    assert snap["gpu"]["last_job_name"] == "train_local_ok"
    assert snap["gpu"]["last_job_status"] == "ok"
    html_text = center.render_html(vault, today=center.date(2026, 12, 6))
    assert "train_local_ok" in html_text
    assert "colab_s4_v52_abl_s42" not in html_text and "colab_runner" not in html_text
    assert '"bad"' not in html_text  # orphan alert uses valid "err" tone

    # 4. Legacy polluted local_gpu_status.json on disk is sanitized in BOTH Markdown and HTML (with or without colab_hub_state).
    for polluted in (
        {"name": "colab_s4_v52_abl_s42", "status": "fail", "summary": "Colab异常退出(rc=1)", "gpu": "RTX 5090", "updated": "2026-12-05 20:50:48"},
        {"name": "c079_reacher", "status": "ok", "summary": "colab_runner exit 0 (/content/c079)", "gpu": "RTX 5090", "updated": "2026-12-05 21:00:00"},
    ):
        put(data / center.LOCAL_GPU_FILE, json.dumps(polluted, ensure_ascii=False))
        md_text = center.render(vault, today=center.date(2026, 12, 6))
        assert "本地 GPU" not in md_text
        assert polluted["name"] not in md_text and "Colab异常退出" not in md_text and "colab_runner" not in md_text
        snap_p = center._collect_dashboard(vault, today=center.date(2026, 12, 6))["html_snapshot"]
        assert snap_p["gpu"].get("last_job_name", "") == ""
        assert snap_p["gpu"].get("name") is None
        assert snap_p["gpu"]["device_name"] == "NVIDIA GeForce RTX 5090"

    # Without colab_hub_state.json at all, polluted local_gpu_status.json still yields empty gpu snapshot.
    (data / "colab_hub_state.json").unlink()
    snap_no_hub = center._collect_dashboard(vault, today=center.date(2026, 12, 6))["html_snapshot"]
    assert snap_no_hub["gpu"] == {}

    # 5. Active local --wrap run ("status": "running") while live GPU is "busy" surfaces as active_local_job.
    put(data / center.LOCAL_GPU_FILE, json.dumps({
        "name": "card081_fp32", "status": "running", "summary": "log: task_run.log", "updated": "2026-12-06 11:05:00",
    }, ensure_ascii=False))
    put(data / "colab_hub_state.json", json.dumps({
        "updated": "2026-12-06 11:05:30", "total_cu": 3400.0, "active_vms": 0, "queued": 0,
        "running_total": 0, "queued_total": 0, "jobs_total": 0, "jobs_truncated": False, "cap": 5,
        "local_gpu": {
            "name": "NVIDIA GeForce RTX 5090", "status": "busy", "util_pct": 95.0,
            "mem_used_mib": 24000.0, "mem_total_mib": 32607.0, "temp_c": 58.0,
            "active_job": "", "queued": 0, "telemetry_ok": True,
        },
        "accounts": [], "leases": [], "jobs": [],
    }, ensure_ascii=False))
    snap_wrap = center._collect_dashboard(vault, today=center.date(2026, 12, 6))["html_snapshot"]
    assert snap_wrap["gpu"]["active_local_job"] == "card081_fp32"

