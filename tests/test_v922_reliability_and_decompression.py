"""Adversarial regression suite for RDS v9.2.2 reliability, UX alignment, and code readability."""

from __future__ import annotations

import builtins
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
SCRIPTS = ROOT / "scripts"
PAPER_SCRIPTS = ROOT / "skills" / "paper-write" / "scripts"
FIG_SCRIPTS = ROOT / "skills" / "paper-figure-craft" / "scripts"
TYPESET_SCRIPTS = ROOT / "skills" / "latex-typeset" / "scripts"
GATE_SCRIPTS = ROOT / "skills" / "research-gate" / "scripts"

for _p in (SCRIPTS, PAPER_SCRIPTS, FIG_SCRIPTS, TYPESET_SCRIPTS, GATE_SCRIPTS):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


def _load(rel: str, name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _py_cmd(script_path: Path) -> str:
    return f'"{sys.executable}" -E -s -X utf8 -B "{script_path}"'


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    assert _git(repo, "init").returncode == 0
    assert _git(repo, "config", "user.email", "test@example.com").returncode == 0
    assert _git(repo, "config", "user.name", "Test").returncode == 0


# ---------------------------------------------------------------------------
# P0-1: Manuscript numeric provenance must verify formatted string vs source
# ---------------------------------------------------------------------------


def test_p0_1_number_provenance_rejects_formatted_mismatch_and_supports_rounding(tmp_path: Path) -> None:
    from rds.doc import audit_claims as manuscript_formal
    import rds_cli

    pdir = tmp_path / "paper"
    (pdir / "results").mkdir(parents=True)
    (pdir / "RESULTS.json").write_text(json.dumps({"acc": 0.823}), encoding="utf-8")

    # Exact audit reproducer: source=0.823, value=0.823, formatted="0.999", tex="0.999" -> MUST FAIL
    (pdir / "results" / "number_provenance.json").write_text(
        json.dumps(
            {
                "entries": [
                    {
                        "key": "main_acc",
                        "source": "RESULTS.json",
                        "json_path": "acc",
                        "value": 0.823,
                        "formatted": "0.999",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    (pdir / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\\section{Results}Our accuracy is 0.999.\\end{document}\n",
        encoding="utf-8",
    )
    errs, _ = manuscript_formal.verify_manuscript(pdir)
    assert any("PROV-FORMAT-MISMATCH" in e for e in errs), errs
    assert rds_cli.main(["verify", str(pdir), "--no-sorry", "--json"]) == 1

    # Subtle 1-ULP fabrication: 0.823 formatted as "0.824" -> MUST FAIL
    (pdir / "results" / "number_provenance.json").write_text(
        json.dumps(
            {
                "entries": [
                    {"key": "main_acc", "source": "RESULTS.json", "json_path": "acc", "value": 0.823, "formatted": "0.824"}
                ]
            }
        ),
        encoding="utf-8",
    )
    (pdir / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\\section{Results}Our accuracy is 0.824.\\end{document}\n",
        encoding="utf-8",
    )
    errs_ulp, _ = manuscript_formal.verify_manuscript(pdir)
    assert any("PROV-FORMAT-MISMATCH" in e for e in errs_ulp), errs_ulp

    # Non-numeric formatted spoof -> MUST FAIL
    (pdir / "results" / "number_provenance.json").write_text(
        json.dumps(
            {
                "entries": [
                    {"key": "main_acc", "source": "RESULTS.json", "json_path": "acc", "value": 0.823, "formatted": "perfect"}
                ]
            }
        ),
        encoding="utf-8",
    )
    (pdir / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\\section{Results}Our accuracy is perfect.\\end{document}\n",
        encoding="utf-8",
    )
    errs_txt, _ = manuscript_formal.verify_manuscript(pdir)
    assert any("PROV-FORMAT-MISMATCH" in e for e in errs_txt), errs_txt

    # Positive: valid rounding ("0.82"), percentage auto-scale ("82.3\\%"), mean +/- SD, and scoped context -> PASS
    (pdir / "results" / "number_provenance.json").write_text(
        json.dumps(
            {
                "entries": [
                    {"key": "acc_2dp", "source": "RESULTS.json", "json_path": "acc", "value": 0.823, "formatted": "0.82"},
                    {"key": "acc_pct", "source": "RESULTS.json", "json_path": "acc", "formatted": r"82.3\%", "tex_file": "main.tex", "context": "Table 1"},
                    {"key": "acc_pm", "source": "RESULTS.json", "json_path": "acc", "formatted": r"0.823 \pm 0.011"},
                ]
            }
        ),
        encoding="utf-8",
    )
    (pdir / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\\section{Results}\n"
        "Summary accuracy is 0.82 (detailed: $0.823 \\pm 0.011$).\n"
        "Table 1 reports 82.3\\% across all runs.\n\\end{document}\n",
        encoding="utf-8",
    )
    errs_ok, stats_ok = manuscript_formal.verify_manuscript(pdir)
    assert errs_ok == [], errs_ok
    assert stats_ok["provenance_bound"] == 3

    # Scoped context negative: right number in wrong context -> MUST FAIL
    (pdir / "results" / "number_provenance.json").write_text(
        json.dumps(
            {
                "entries": [
                    {"key": "acc_wrong_ctx", "source": "RESULTS.json", "json_path": "acc", "formatted": "0.82", "context": "Table 9"}
                ]
            }
        ),
        encoding="utf-8",
    )
    errs_ctx, _ = manuscript_formal.verify_manuscript(pdir)
    assert any("context anchor" in e for e in errs_ctx), errs_ctx


# ---------------------------------------------------------------------------
# P0-2: Experiment FSM leases must not evict sibling jobs or double-book live PIDs
# ---------------------------------------------------------------------------


def test_p0_2_run_fsm_cross_resource_isolation_live_pid_protection_and_heartbeat(tmp_path: Path) -> None:
    from rds.solve import run_fsm as run_fsm

    proj = tmp_path / "proj"
    (proj / ".rds").mkdir(parents=True)
    (proj / "eval").mkdir()
    eval_file = proj / "eval" / "metric.py"
    eval_file.write_text("def score(x): return float(x)\n", encoding="utf-8")
    leases = proj / ".rds" / "run_leases.json"

    def _sk():
        return {
            "proposition": "P1",
            "pass_line": "acc >= 0.9",
            "falsify_line": "acc < 0.8",
            "eval_files": [eval_file],
            "repo_root": proj,
        }

    quick = tmp_path / "quick.py"
    quick.write_text("print('done')\n", encoding="utf-8")

    # Scenario A: Job A finishes cleanly on gpu0; Job B runs on gpu1; Job A finish_run MUST succeed
    r_a = proj / "runs" / "r_a"
    r_b = proj / "runs" / "r_b"
    st_a = run_fsm.start_run(r_a, command=_py_cmd(quick), repo_root=proj, lease_store=leases, resource_key="local:gpu0", seal_kwargs=_sk())
    assert st_a["ok"] is True
    deadline = time.monotonic() + 5.0
    while not (r_a / ".exit_code.json").is_file() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert (r_a / ".exit_code.json").is_file()
    time.sleep(0.1)

    res_b = run_fsm.exec_run(r_b, command=_py_cmd(quick), repo_root=proj, lease_store=leases, resource_key="local:gpu1", seal_kwargs=_sk())
    assert res_b["ok"] is True and res_b["terminal_status"] == "succeeded"

    fin_a = run_fsm.finish_run(r_a, repo_root=proj, lease_store=leases, fencing_token=st_a["fencing_token"])
    assert fin_a["ok"] is True and fin_a["rc"] == 0 and fin_a["terminal_status"] == "succeeded", fin_a
    assert fin_a["lease_released"] is True

    # Scenario A2: Job A2 finishes cleanly on gpu0; Job B2 runs on SAME gpu0 before A2 finishes; BOTH succeed
    r_a2 = proj / "runs" / "r_a2"
    r_b2 = proj / "runs" / "r_b2"
    st_a2 = run_fsm.start_run(r_a2, command=_py_cmd(quick), repo_root=proj, lease_store=leases, resource_key="local:gpu0", seal_kwargs=_sk())
    assert st_a2["ok"] is True
    deadline = time.monotonic() + 5.0
    while not (r_a2 / ".exit_code.json").is_file() and time.monotonic() < deadline:
        time.sleep(0.05)
    time.sleep(0.1)
    res_b2 = run_fsm.exec_run(r_b2, command=_py_cmd(quick), repo_root=proj, lease_store=leases, resource_key="local:gpu0", seal_kwargs=_sk())
    assert res_b2["ok"] is True
    fin_a2 = run_fsm.finish_run(r_a2, repo_root=proj, lease_store=leases, fencing_token=st_a2["fencing_token"])
    assert fin_a2["ok"] is True and fin_a2["terminal_status"] == "succeeded", fin_a2

    # Scenario B: ttl_sec=1 expires while Job C PID is STILL ALIVE -> Job D on same gpu0 MUST get LEASE_CONFLICT
    sleeper = tmp_path / "sleeper.py"
    sleeper.write_text("import time; time.sleep(30)\n", encoding="utf-8")
    r_c = proj / "runs" / "r_c_live"
    r_d = proj / "runs" / "r_d_conflict"
    st_c = run_fsm.start_run(
        r_c, command=_py_cmd(sleeper), repo_root=proj, lease_store=leases, resource_key="local:gpu0", ttl_sec=1, seal_kwargs=_sk()
    )
    assert st_c["ok"] is True
    try:
        time.sleep(1.3)
        dup = run_fsm.exec_run(
            r_d, command=_py_cmd(quick), repo_root=proj, lease_store=leases, resource_key="local:gpu0", seal_kwargs=_sk()
        )
        assert dup["ok"] is False and dup["code"] == "LEASE_CONFLICT", dup
    finally:
        __import__('rds.kernel.fs', fromlist=['kill_pid_tree']).kill_pid_tree(st_c["pid"])
        run_fsm.reap_runs(r_c, lease_store=leases)

    # Heartbeat renewal keeps an active detached run valid past original TTL
    r_hb = proj / "runs" / "r_hb"
    st_hb = run_fsm.start_run(
        r_hb, command=_py_cmd(sleeper), repo_root=proj, lease_store=leases, resource_key="local:gpu0", ttl_sec=2, seal_kwargs=_sk()
    )
    assert st_hb["ok"] is True
    try:
        hb = run_fsm.heartbeat_run(r_hb, repo_root=proj, lease_store=leases, fencing_token=st_hb["fencing_token"], ttl_sec=120)
        assert hb["ok"] is True and hb["ttl_sec"] == 120, hb
        fin_hb = run_fsm.finish_run(r_hb, repo_root=proj, lease_store=leases, fencing_token=st_hb["fencing_token"], force_kill=True)
        assert fin_hb["terminal_status"] == "failed" and fin_hb["rc"] == 137 and fin_hb["lease_released"] is True
    finally:
        __import__('rds.kernel.fs', fromlist=['kill_pid_tree']).kill_pid_tree(st_hb["pid"])


# ---------------------------------------------------------------------------
# P0-3: Swarm workspace backup failure must fail closed and preserve workdir
# ---------------------------------------------------------------------------


def test_p0_3_swarm_workspace_preserves_workdir_when_git_backup_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from rds.compute import swarm_store as ws

    repo = tmp_path / "repo"
    _init_git_repo(repo)
    (repo / "tracked.txt").write_text("base\n", encoding="utf-8")
    assert _git(repo, "add", "tracked.txt").returncode == 0
    assert _git(repo, "commit", "-m", "init").returncode == 0

    ws_root = tmp_path / "ws"
    wd, _, _ = ws.prepare_workspace(
        project_root=repo,
        workspace_root=ws_root,
        swarm_id="sw1",
        worker_name="w1",
        mode="branch",
        base_ref="HEAD",
        parent_rows=[],
    )
    (wd / "tracked.txt").write_text("precious edit\n", encoding="utf-8")
    (wd / "new_untracked.py").write_text("print('keep me')\n", encoding="utf-8")

    real_run_git = ws._run_git

    def _fail_diff(argv: list[str], cwd: Path, **kw):
        if argv and argv[0] == "diff":
            return subprocess.CompletedProcess(["git", *argv], 128, b"", b"fatal: simulated diff failure")
        return real_run_git(argv, cwd, **kw)

    monkeypatch.setattr(ws, "_run_git", _fail_diff)
    with pytest.raises(RuntimeError, match="git diff failed"):
        ws.archive_and_cleanup_workspace(
            worker_name="w1", mode="branch", project_root=repo, workspace_root=ws_root, workdir=wd, finalize=True
        )
    assert wd.is_dir() and (wd / "tracked.txt").read_text(encoding="utf-8") == "precious edit\n"
    assert (wd / "new_untracked.py").is_file()
    assert list((ws_root / "archive").glob("*.zip")) == []

    def _fail_ls_files(argv: list[str], cwd: Path, **kw):
        if argv and argv[0] == "ls-files":
            return subprocess.CompletedProcess(["git", *argv], 128, b"", b"fatal: simulated ls-files failure")
        return real_run_git(argv, cwd, **kw)

    monkeypatch.setattr(ws, "_run_git", _fail_ls_files)
    with pytest.raises(RuntimeError, match="git ls-files failed"):
        ws.archive_and_cleanup_workspace(
            worker_name="w1", mode="branch", project_root=repo, workspace_root=ws_root, workdir=wd, finalize=True
        )
    assert wd.is_dir() and (wd / "new_untracked.py").is_file()
    assert list((ws_root / "archive").glob("*.zip")) == []

    # Positive: restore real git -> archive succeeds, passes CRC testzip, and cleans up workdir
    monkeypatch.setattr(ws, "_run_git", real_run_git)
    arch = ws.archive_and_cleanup_workspace(
        worker_name="w1", mode="branch", project_root=repo, workspace_root=ws_root, workdir=wd, finalize=True
    )
    assert arch is not None and Path(arch).is_file()
    assert not wd.exists()
    with zipfile.ZipFile(arch, "r") as zf:
        assert zf.testzip() is None
        names = set(zf.namelist())
        assert "changes.patch" in names and "untracked/new_untracked.py" in names
        assert b"precious edit" in zf.read("changes.patch")


# ---------------------------------------------------------------------------
# P1-1: `rds bib --offline` must pass `--offline` and never touch the network
# ---------------------------------------------------------------------------


def test_p1_1_rds_bib_offline_makes_zero_network_requests(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import rds_cli

    bib = tmp_path / "refs.bib"
    bib.write_text(
        "@article{smith2024,\n  title={Offline Test Paper},\n  author={Jane Smith},\n  year={2024}\n}\n",
        encoding="utf-8",
    )

    net_calls: list[object] = []

    def _forbid_net(*args, **kwargs):
        net_calls.append(args)
        raise AssertionError("network request attempted under `rds bib --offline`")

    monkeypatch.setattr(urllib.request, "urlopen", _forbid_net)
    rc = rds_cli.main(["bib", str(bib), "--offline"])
    assert net_calls == []
    assert rc == 3  # uncached offline entry -> exit 3, zero network attempts

    bib_hand = tmp_path / "refs_hand.bib"
    bib_hand.write_text(
        "@article{smith2024,\n  title={Offline Test Paper},\n  author={Jane Smith},\n  year={2024},\n  bibcheck={by hand}\n}\n",
        encoding="utf-8",
    )
    assert rds_cli.main(["bib", str(bib_hand), "--offline"]) == 0
    assert net_calls == []


# ---------------------------------------------------------------------------
# P1-2: Missing .bib file must fail citation verification when \cite{} is used
# ---------------------------------------------------------------------------


def test_p1_2_missing_bib_file_fails_citation_gate(tmp_path: Path) -> None:
    from rds.doc import gate as paper_gate
    import rds_cli

    pdir = tmp_path / "paper_nobib"
    pdir.mkdir()
    (pdir / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\\section{Intro}Prior work \\cite{ghost2026} fails.\\end{document}\n",
        encoding="utf-8",
    )
    errs, _, _ = paper_gate.run_readonly_checks(pdir, no_sorry=True)
    assert any("missing-bib" in e for e in errs), errs
    assert rds_cli.main(["verify", str(pdir), "--no-sorry", "--json"]) == 1

    # No citations and no .bib -> clean pass
    pdir_ok = tmp_path / "paper_nocite"
    pdir_ok.mkdir()
    (pdir_ok / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\\section{Intro}Self-contained note.\\end{document}\n",
        encoding="utf-8",
    )
    errs_ok, _, _ = paper_gate.run_readonly_checks(pdir_ok, no_sorry=True)
    assert errs_ok == [], errs_ok


# ---------------------------------------------------------------------------
# P1-3: Missing PyMuPDF or corrupt PDF must never silently pass verification
# ---------------------------------------------------------------------------


def test_p1_3_missing_pymupdf_and_corrupt_pdf_never_pass_silently(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from rds.doc import layout as layout_audit
    from rds.doc import gate as paper_gate
    from rds.doc import pdf_visual as pdf_visual_readability
    import rds_cli

    pdir = tmp_path / "paper_pdf"
    pdir.mkdir()
    (pdir / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\\section{Intro}Clean prose.\\end{document}\n",
        encoding="utf-8",
    )
    corrupt_pdf = pdir / "main.pdf"
    corrupt_pdf.write_bytes(b"NOT-A-VALID-PDF-HEADER")

    # (a) When PyMuPDF is installed, corrupt PDF fails loudly (never crashes unhandled)
    try:
        import fitz  # noqa: F401
        has_fitz = True
    except ImportError:
        has_fitz = False
    if has_fitz:
        pr = pdf_visual_readability.check_pdf_readability(corrupt_pdf)
        assert pr["ok"] is False and any("PDF_CORRUPT" in e for e in pr["errors"])
        la = layout_audit.audit_pdf(corrupt_pdf)
        assert any(it.get("kind") == "PDF_CORRUPT" and it.get("severity") == "error" for it in la)
        assert rds_cli.main(["verify", str(pdir), "--json"]) == 1
        capsys.readouterr()

    # (b) When PyMuPDF is missing, --no-sorry and --milestone fail closed as INCOMPLETE; default verify warns explicitly
    real_import = builtins.__import__

    def _block_fitz(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "fitz" or name.startswith("fitz."):
            raise ImportError("simulated missing PyMuPDF")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", _block_fitz)
    monkeypatch.delitem(sys.modules, "fitz", raising=False)

    rc_strict = rds_cli.main(["verify", str(pdir), "--no-sorry", "--json"])
    out_strict = json.loads(capsys.readouterr().out)
    assert rc_strict == 1 and out_strict["ok"] is False
    assert out_strict["check_statuses"].get("pdf_readability") == "INCOMPLETE"
    assert any("INCOMPLETE" in e for e in out_strict["errors"])

    rc_soft = rds_cli.main(["verify", str(pdir), "--json"])
    out_soft = json.loads(capsys.readouterr().out)
    assert rc_soft == 0
    assert out_soft["check_statuses"].get("pdf_readability") == "INCOMPLETE"
    assert any("INCOMPLETE" in w for w in out_soft["warnings"])

    rc_mile = paper_gate.main([str(pdir), "--milestone", "--no-compile", "--no-verify-bib"])
    assert rc_mile == 1


# ---------------------------------------------------------------------------
# P1-4: Worker auto-protects tests in workspace-write & marks skipped checks
# ---------------------------------------------------------------------------


def test_p1_4_worker_auto_protects_tests_and_reports_skipped_checks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import dispatch_gpt
    import rds_cli

    repo = tmp_path / "repo"
    _init_git_repo(repo)
    (repo / "src" / "tests").mkdir(parents=True)
    (repo / "src" / "app.py").write_text("def f(x): return x + 1\n", encoding="utf-8")
    (repo / "src" / "tests" / "test_metric.py").write_text("def test_f(): assert True\n", encoding="utf-8")
    assert _git(repo, "add", ".").returncode == 0
    assert _git(repo, "commit", "-m", "init").returncode == 0

    # Simulate worker emptying src/tests/test_metric.py while only allowed `src` (no explicit --protect!)
    def _tampering_runner(cmd, **kw):
        (repo / "src" / "tests" / "test_metric.py").write_text("def test_f(): pass\n", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, "done", "")

    res_bad = dispatch_gpt.dispatch_worker(
        repo=repo,
        task_id="t_tamper",
        prompt="update app",
        sandbox="workspace-write",
        allow=["src"],
        runner=_tampering_runner,
    )
    assert res_bad["ok"] is False
    assert any("protected file modified: src/tests/test_metric.py" in e for e in res_bad["gate"]["errors"]), res_bad["gate"]
    assert res_bad["gate"]["pytest_ok"] is None and res_bad["gate"]["pytest_status"] == "skipped"
    assert res_bad["verify_ok"] is None and res_bad["verify_status"] == "skipped"

    # Restore test file; legitimate edit to src/app.py succeeds and still marks skipped pytest/verify honestly
    assert _git(repo, "checkout", "--", "src/tests/test_metric.py").returncode == 0

    def _clean_runner(cmd, **kw):
        (repo / "src" / "app.py").write_text("def f(x): return x + 2\n", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, "done", "")

    res_ok = dispatch_gpt.dispatch_worker(
        repo=repo,
        task_id="t_clean",
        prompt="update app",
        sandbox="workspace-write",
        allow=["src"],
        runner=_clean_runner,
    )
    assert res_ok["ok"] is True
    assert "src/tests/test_metric.py" in res_ok["gate"]["protected_files"]
    assert res_ok["gate"]["pytest_ok"] is None and res_ok["gate"]["pytest_status"] == "skipped"
    assert res_ok["verify_ok"] is None and res_ok["verify_status"] == "skipped"

    # Verify `rds ask --protect` forwards `--protect` to dispatch_gpt.main
    captured: list[list[str]] = []
    monkeypatch.setattr(dispatch_gpt, "main", lambda argv: captured.append(list(argv)) or 0)
    monkeypatch.setattr(rds_cli, "_load_domain", lambda name: dispatch_gpt if name == "rds.compute.dispatch" else __import__(name, fromlist=["*"]))
    rc_ask = rds_cli.main(["ask", "--repo", str(repo), "--write", "src", "--protect", "src/app.py", "refactor"])
    assert rc_ask == 0 and captured
    assert "--protect" in captured[0] and "src/app.py" in captured[0]


# ---------------------------------------------------------------------------
# P1-5 & UX-2: Corrupt Obsidian registry refused; init creates 3 starter files
# ---------------------------------------------------------------------------


def test_p1_5_corrupt_registry_refuses_overwrite_and_init_emits_starter_files(tmp_path: Path) -> None:
    boot = _load("scripts/bootstrap.py", "v922_bootstrap")

    vault = tmp_path / "vault"
    data_dir = vault / "知识库" / "_数据"
    data_dir.mkdir(parents=True)
    reg_path = data_dir / "项目.json"
    corrupt_bytes = "{broken json with years of precious research notes"
    reg_path.write_text(corrupt_bytes, encoding="utf-8")

    proj = tmp_path / "new_proj"
    res_bad = boot.init_project(proj, name="new_proj", mode="program", vault=vault)
    assert res_bad["ok"] is False
    assert any("refused to overwrite" in i for i in res_bad["issues"]), res_bad["issues"]
    assert reg_path.read_text(encoding="utf-8") == corrupt_bytes

    # Starter human-facing files from README exist and never clobber user edits
    for fname in ("GOAL.md", "BELIEFS.md", "RESULTS.json", "NOTEBOOK.md"):
        assert (proj / fname).is_file(), fname
    (proj / "GOAL.md").write_text("# Custom Goal\nKeep me!\n", encoding="utf-8")

    # Valid registry is updated atomically while preserving existing entries and GOAL.md
    reg_path.write_text(json.dumps({"older_proj": {"root": "/old", "mode": "paper"}}, ensure_ascii=False), encoding="utf-8")
    res_ok = boot.init_project(proj, name="new_proj", mode="program", vault=vault)
    assert res_ok["ok"] is True and res_ok["issues"] == []
    merged = json.loads(reg_path.read_text(encoding="utf-8"))
    assert "older_proj" in merged and "new_proj" in merged
    assert (proj / "GOAL.md").read_text(encoding="utf-8") == "# Custom Goal\nKeep me!\n"


# ---------------------------------------------------------------------------
# UX-1: Every `rds <cmd>` example in EN/ZH READMEs resolves to a live command
# ---------------------------------------------------------------------------


def test_ux_1_readme_rds_commands_are_live_and_cost_labeled() -> None:
    import rds_cli

    fig_subs = {"audit", "compose", "set", "readability", "html", "tikz"}
    for fname in ("README.md", "README.zh-CN.md"):
        txt = (ROOT / fname).read_text(encoding="utf-8")
        assert "rds fig joint" not in txt, f"retired `rds fig joint` still appears in {fname}"
        for m in re.finditer(r"(?:`|^|\n)\s*rds\s+([a-z0-9_-]+)(?:\s+([a-z0-9_-]+))?", txt):
            cmd, sub = m.group(1), m.group(2)
            assert cmd in rds_cli._ROUTES, f"{fname} references unknown rds command: `rds {cmd}`"
            if cmd == "fig" and sub and not sub.startswith("-"):
                assert sub in fig_subs, f"{fname} references unknown rds fig subcommand: `rds fig {sub}`"
            if cmd == "ops" and sub and not sub.startswith("-"):
                assert sub in rds_cli.OPS_SUBCOMMANDS, f"{fname} references unknown rds ops subcommand: `rds ops {sub}`"
        assert "--code" in txt and ("model" in txt.lower() or "调模型" in txt)


# ---------------------------------------------------------------------------
# Option C Readability Guard: 0 semicolon-packed lines & <= 180 chars/line
# ---------------------------------------------------------------------------


def test_decompressed_core_modules_have_no_semicolon_packing_or_overlong_lines() -> None:
    import tokenize

    guarded = (
        "rds/solve/run_fsm.py",
        "rds/solve/leases.py",
        "rds/solve/run_fsm.py",
        "scripts/rds_cli.py",
        "rds/kernel/cli_ops.py",
        "rds/doc/review_panel.py",
        "rds/doc/review_modes.py",
        "rds/doc/review_core.py",
        "rds/doc/review_rubrics.py",
    )
    for rel in guarded:
        p = ROOT / rel
        lines = p.read_text(encoding="utf-8-sig").splitlines()
        assert len(lines) <= 1_000, f"{rel} exceeded 1,000L Charter cap: {len(lines)}L"
        overlong = [(i + 1, len(ln)) for i, ln in enumerate(lines) if len(ln) > 180]
        assert overlong == [], f"{rel} has overlong lines (>180 chars): {overlong[:5]}"
        semis: list[int] = []
        with p.open("rb") as fh:
            for tok in tokenize.tokenize(fh.readline):
                if tok.type == tokenize.OP and tok.string == ";":
                    semis.append(tok.start[0])
        assert semis == [], f"{rel} has semicolon-packed statements at lines {semis[:5]}"


def test_load_proofline_rejects_broken_lazy_native_backend(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ops_common = _load("rds/compute/hardware.py", "v922_ops_common")
    fake_root = tmp_path / "broken_proofline"
    (fake_root / "proofline").mkdir(parents=True)
    (fake_root / "proofline" / "__init__.py").write_text(
        "def __getattr__(name):\n"
        "    raise ImportError(\"cannot import name 'hardware' from 'proofline._native'\")\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("RDS_PROOFLINE_ROOT", str(fake_root))
    saved_path = list(sys.path)
    saved_mods = {k: sys.modules.pop(k) for k in list(sys.modules) if k == "proofline" or k.startswith("proofline.")}
    try:
        mod = ops_common.load_proofline()
        assert mod is None
        assert "proofline" not in sys.modules
    finally:
        sys.path[:] = saved_path
        for k in [k for k in sys.modules if k == "proofline" or k.startswith("proofline.")]:
            sys.modules.pop(k, None)
        sys.modules.update(saved_mods)
