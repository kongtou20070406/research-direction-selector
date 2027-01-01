"""Regression tests for RDS v8.5.1: runner=None default in run_agent_exec & Windows sandbox-readable isolated dirs."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
for _p in (str(ROOT / "scripts"), str(ROOT / "skills" / "paper-write" / "scripts")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import dispatch_gpt  # noqa: E402
from rds.compute import exec as rds_exec  # noqa: E402
from rds.kernel import profile as rds_profile  # noqa: E402
from rds.doc import review_panel as review_panel  # noqa: E402


def test_run_agent_exec_accepts_none_runner_and_preserves_openai_http_fallback(tmp_path, monkeypatch):
    seen_cli: list[list[str]] = []

    def fake_subprocess_run(cmd, **kw):
        seen_cli.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, stdout='{"ok": true}', stderr="")

    monkeypatch.setattr(rds_exec.subprocess, "run", fake_subprocess_run)

    # Positive 1: explicit runner=None falls back to subprocess.run (no TypeError)
    proc = rds_exec.run_agent_exec(
        ["codex", "exec", "-"],
        prompt="hello",
        cwd=tmp_path,
        model="m",
        out_file=tmp_path / "out.txt",
        runner=None,
        backend="codex",
    )
    assert proc.returncode == 0
    assert len(seen_cli) == 1

    # Positive 2: explicit runner=None with openai-http backend still routes through _run_openai_http
    seen_http: list[str] = []

    def fake_http(prompt, *, model, sandbox, out_file, timeout):
        seen_http.append(prompt)
        return subprocess.CompletedProcess(["openai-http", model], 0, stdout="http-ok", stderr="")

    monkeypatch.setattr(rds_exec, "run_openai_http", fake_http)
    proc_http = rds_exec.run_agent_exec(
        ["codex", "exec", "-"],
        prompt="via-http",
        cwd=tmp_path,
        model="m",
        out_file=tmp_path / "out2.txt",
        runner=None,
        backend="openai-http",
    )
    assert proc_http.returncode == 0 and proc_http.stdout == "http-ok"
    assert seen_http == ["via-http"]

    # Negative: custom non-None runner MUST override _run_openai_http for test isolation
    custom_called: list[str] = []

    def custom_runner(cmd, **kw):
        custom_called.append(kw.get("input", ""))
        return subprocess.CompletedProcess(cmd, 0, stdout="custom-ok", stderr="")

    proc_custom = rds_exec.run_agent_exec(
        ["codex", "exec", "-"],
        prompt="via-custom",
        cwd=tmp_path,
        model="m",
        out_file=tmp_path / "out3.txt",
        runner=custom_runner,
        backend="openai-http",
    )
    assert proc_custom.stdout == "custom-ok"
    assert custom_called == ["via-custom"]
    assert seen_http == ["via-http"]


def test_review_panel_and_dispatch_gpt_cli_work_with_default_none_runner(tmp_path, monkeypatch):
    code_dir = tmp_path / "src"
    code_dir.mkdir()
    (code_dir / "train.py").write_text("x = 1\n", encoding="utf-8")
    out_dir = tmp_path / "audit_out"

    seen_cwds: list[Path] = []
    audit_payload = json.dumps({
        "soundness_5": 5.0,
        "summary": "Clean.",
        "issues": [],
        "sources_consulted": [],
    })

    def fake_subprocess_run(cmd, **kw):
        cwd = Path(kw["cwd"]).resolve()
        seen_cwds.append(cwd)
        assert (cwd / "code" / "src" / "train.py").is_file()
        return subprocess.CompletedProcess(cmd, 0, stdout=audit_payload, stderr="")

    monkeypatch.setattr(rds_exec.subprocess, "run", fake_subprocess_run)
    monkeypatch.setattr(review_panel.subprocess, "run", fake_subprocess_run) if hasattr(review_panel, "subprocess") else None
    monkeypatch.setattr(dispatch_gpt.subprocess, "run", fake_subprocess_run)

    # review_panel CLI entry (passes runner=None down to run_code_audit -> _call_reviewer -> run_agent_exec)
    rc = review_panel.main(["--mode", "code-audit", "--code", str(code_dir), "--out-dir", str(out_dir), "--model", "m"])
    assert rc == 0
    assert len(seen_cwds) == 1
    assert seen_cwds[0] != code_dir.resolve()
    assert not seen_cwds[0].exists()  # cleaned up after audit

    # dispatch_gpt with default runner=None (no TypeError)
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setattr(
        dispatch_gpt.awd,
        "accept_deliverable",
        lambda *a, **kw: {"ok": True, "errors": []},
    )
    monkeypatch.setattr(dispatch_gpt.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout="DONE", stderr=""))
    monkeypatch.setattr(rds_exec.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout="DONE", stderr=""))
    res = dispatch_gpt.dispatch_worker(repo=repo, task_id="t1", prompt="check", model="m", sandbox="read-only")
    assert res["ok"] is True and res["returncode"] == 0


def _win_acl_principals(path: Path) -> set[str]:
    out = subprocess.run(["icacls", str(path)], capture_output=True, text=True, errors="replace").stdout
    principals: set[str] = set()
    prefix = str(path).lower()
    for line in out.splitlines():
        s = line.strip()
        if not s or s.lower().startswith("successfully processed"):
            continue
        if s.lower().startswith(prefix):
            s = s[len(prefix) :].strip()
        if ":" in s:
            principals.add(s.split(":", 1)[0].strip().lower())
    return principals


def test_isolated_temp_dir_cleanup_and_windows_inherited_acl(tmp_path):
    with rds_profile.isolated_temp_dir("rds_test_iso_", base_dir=tmp_path) as d:
        assert d.is_dir() and d.parent == tmp_path.resolve()
        ro_file = d / "readonly.txt"
        ro_file.write_text("locked\n", encoding="utf-8")
        os.chmod(ro_file, stat.S_IREAD)
        saved_path = d

    assert not saved_path.exists()

    if os.name == "nt":
        # Test under real %TEMP% (not pytest's 0o700 tmp_path) so ACL comparison reflects production behavior
        with rds_profile.isolated_temp_dir("rds_test_acl_") as d_iso:
            d_plain = d_iso.parent / f"rds_test_plain_{d_iso.name[-6:]}"
            os.mkdir(d_plain)
            try:
                iso_p = _win_acl_principals(d_iso)
                plain_p = _win_acl_principals(d_plain)
                assert iso_p == plain_p, f"Expected native mkdir ACL inheritance; iso={iso_p} plain={plain_p}"
                if "owner rights" not in plain_p:
                    assert "owner rights" not in iso_p
            finally:
                shutil.rmtree(d_plain, ignore_errors=True)
        assert not d_iso.exists()


def test_reader_slicing_validation_and_isolated_execution(tmp_path):
    from rds.doc import review_advisor as rpa, review_rubrics as rrl
    tex = (
        "\\documentclass{article}\n\\begin{document}\n"
        "\\title{Test Paper}\n\\begin{abstract}\n" + ("Plain abstract sentence. " * 25) + "\n\\end{abstract}\n"
        "\\section{Introduction}\n" + ("Intro context sentence. " * 25) + "\n"
        "\\section{Method}\n" + ("SECRET_METHOD_DETAIL_XYZ " * 80) + "\n"
        "\\section{Experiments}\n" + ("Main experiment results. " * 80) + "\n"
        "\\appendix\n\\section{Appendix Proofs}\nSECRET_APPENDIX_XYZ\n\\end{document}\n"
    )
    front = rpa.slice_front_door(tex)
    body = rpa.slice_main_body(tex)
    assert "SECRET_METHOD_DETAIL_XYZ" not in front and "Introduction" in front
    assert "SECRET_METHOD_DETAIL_XYZ" in body and "SECRET_APPENDIX_XYZ" not in body
    pf = rpa.build_reader_prompt(front, stage="front")
    pb = rpa.build_reader_prompt(body, stage="body")
    assert "STANDARD-BACKGROUND EXEMPTION" in pf and "NOT a conference reviewer" in pf
    assert "direction_or_scope_confusion" in pb
    ok_bad, _, err_bad = rpa.validate_reader_payload({"stalls": []}, stage="front")
    assert not ok_bad and "front_door_verdict" in err_bad

    pdir = tmp_path / "paper"
    pdir.mkdir()
    main_tex = pdir / "main.tex"
    main_tex.write_text(tex, encoding="utf-8")
    (pdir / "refs.bib").write_text("@article{a,title={A}}\n", encoding="utf-8")
    out_dry = tmp_path / "out_dry"
    dry = review_panel.run_reader(main_tex, out_dir=out_dry, dry_run=True)
    assert dry["ok"] and dry["dry_run"] and dry["zero_lookahead_front"]
    assert dry["front"]["chars"] < dry["body"]["chars"]
    assert (out_dry / "reader_summary.json").is_file()

    seen_cwds: list[dict] = []
    def _mock_runner(cmd, **kw):
        cwd = Path(kw["cwd"])
        prompt_in = kw.get("input", "")
        is_front = "PAGES 1-2 ONLY" in prompt_in
        seen_cwds.append({
            "front": is_front,
            "agents": (cwd / "AGENTS.md").read_text(encoding="utf-8"),
            "has_bib": any(cwd.glob("*.bib")),
            "paper_txt": (cwd / "paper.tex").read_text(encoding="utf-8"),
        })
        payload = (
            {"front_door_verdict": {"one_sentence_takeaway": "ok", "feels_like_lab_report": True, "top_human_friction": "gap"}, "stalls": [{"order": 1, "location": "Abstract", "check": "mental_movie_break", "severity": "blocking", "quote": "foo", "human_question": "what is foo?", "plain_fix": "explain foo"}]}
            if is_front else
            {"body_verdict": {"can_trace_full_method": False, "biggest_body_gap": "missing step"}, "stalls": [{"order": 1, "location": "Table 1", "check": "exhibit_self_containment", "severity": "confusing", "quote": "bar", "human_question": "what unit?", "plain_fix": "add unit"}]}
        )
        out_f = next((Path(cmd[i + 1]) for i, tok in enumerate(cmd) if tok in ("-o", "--output-last-message") and i + 1 < len(cmd)), None)
        if out_f is not None:
            out_f.write_text(json.dumps(payload), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")

    out_run = tmp_path / "out_run"
    res = review_panel.run_reader(main_tex, out_dir=out_run, runner=_mock_runner, granularity="coarse")
    assert res["ok"] and res["stall_count"] == 2 and res["blocking_count"] == 1
    assert len(seen_cwds) == 2 and all((not c["has_bib"]) and ("NOT a conference reviewer" in c["agents"]) for c in seen_cwds)
    front_c = next(c for c in seen_cwds if c["front"])
    body_c = next(c for c in seen_cwds if not c["front"])
    assert "SECRET_METHOD_DETAIL_XYZ" not in front_c["paper_txt"]
    assert "SECRET_APPENDIX_XYZ" not in body_c["paper_txt"]
    digest = rrl.format_review_compact(res, out_dir=out_run)
    assert "READER_DIGEST [PASS]" in digest and "blocking=1" in digest and len(digest.splitlines()) <= 20


def test_v921_paper_workflow_p0_p1_fixes(tmp_path):
    sys.path.insert(0, str(ROOT / "skills" / "latex-typeset" / "scripts"))
    from rds.doc import bilingual as bilingual_html, layout as layout_audit, audit_narrative as pnc, audit_behavior as polish_diff

    # 1. bilingual_html honors \graphicspath within allowed root
    bp = tmp_path / "bp"
    (bp / "custom_figs").mkdir(parents=True)
    main_b = bp / "main.tex"
    main_b.write_text("\\documentclass{article}\\graphicspath{{custom_figs/}}\\begin{document}\\section{S}Hi.\\end{document}\n", encoding="utf-8")
    ctx = bilingual_html._load_project(main_b)
    assert (bp / "custom_figs").resolve() in ctx["search"]

    # 2. polish_diff preserves \makecell{a \\ b} rows and tracks changed_files in snapshots
    tab_tex = "\\begin{tabular}{ll}\\toprule\n\\makecell{A \\\\ B} & 1.23 \\\\\n\\bottomrule\\end{tabular}\n"
    facts = polish_diff.extract_facts(tab_tex)
    assert len(facts["table_rows"]) == 1 and any("\\makecell{A \\\\ B}" in r for r in facts["table_rows"])
    sp_dir = tmp_path / "snap_paper"
    sp_dir.mkdir()
    (sp_dir / "main.tex").write_text("\\documentclass{article}\\begin{document}\\section{Intro}Alpha.\\end{document}\n", encoding="utf-8")
    snap_p = polish_diff.save_polish_snapshot(sp_dir, tmp_path / "snap.json")
    (sp_dir / "main.tex").write_text("\\documentclass{article}\\begin{document}\\section{Intro}Beta.\\end{document}\n", encoding="utf-8")
    chk = polish_diff.check_polish_snapshot(sp_dir, snap_p, stage="language")
    assert chk["metrics"]["changed_files"].get("tex") == ["main.tex"]

    # 3. paper_narrative_checks does not let Appendix \ref hide unreferenced main-body float
    app_tex = (
        "\\documentclass{article}\\begin{document}\n"
        "\\section{Intro}Text.\n"
        "\\begin{figure}[t]\\caption{Hero}\\label{fig:orphan}\\end{figure}\n"
        "\\appendix\n\\section{App}See Figure~\\ref{fig:orphan}.\n\\end{document}\n"
    )
    errs = pnc.check_narrative_texts([("main.tex", app_tex)])["errors"]
    assert any("SPINE-FLOAT-UNREFERENCED" in e and "fig:orphan" in e for e in errs)

    # 4. layout_audit supports icme/emnlp/tacl and aligns cvpr table caption rule
    assert layout_audit.VENUE_LIMITS["icme"] == 6 and layout_audit.VENUE_LIMITS["emnlp"] == 8 and layout_audit.VENUE_LIMITS["tacl"] == 10
    cvpr_tab = tmp_path / "cvpr.tex"
    cvpr_tab.write_text("\\begin{table}[t]\\begin{tabular}{l}a\\end{tabular}\\caption{Below}\\end{table}\n", encoding="utf-8")
    assert not any(f["kind"] == "TABLE_CAPTION_BELOW" for f in layout_audit.scan_tex_sources([cvpr_tab], venue="cvpr"))
    assert any(f["kind"] == "TABLE_CAPTION_BELOW" for f in layout_audit.scan_tex_sources([cvpr_tab], venue="icml"))
