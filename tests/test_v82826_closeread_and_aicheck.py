"""Dual positive & negative regression suite for v8.28.26 /aicheck, --mode closeread, .tex-first CLI & panel resilience."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
for _sub in (ROOT / "scripts", ROOT / "skills" / "paper-write" / "scripts", ROOT / "tests"):
    if str(_sub) not in sys.path:
        sys.path.insert(0, str(_sub))

import check_routes  # noqa: E402
import rds_cli  # noqa: E402
from rds.kernel import commands as rds_commands  # noqa: E402
from rds.doc import review_panel as rp  # noqa: E402
from rds.doc import review_rubrics as rrl  # noqa: E402
import test_doc_hygiene as tdh  # noqa: E402
import test_readme_contract as trc  # noqa: E402


def test_aicheck_command_contract_budgets_and_dispatch() -> None:
    assert rds_commands.validate_commands(ROOT) == []
    cmds = rds_commands.list_commands(ROOT / "commands")
    assert "aicheck" in cmds
    meta = rds_commands.load_command("aicheck", commands_dir=ROOT / "commands")
    assert meta is not None and meta["disable_model_invocation"] is True

    ac_path = ROOT / "commands" / "aicheck.md"
    raw_bytes = ac_path.read_bytes()
    raw = raw_bytes.decode("utf-8")
    lf = raw.replace("\r\n", "\n")
    crlf = lf.replace("\n", "\r\n")
    assert len(lf.splitlines()) <= 28
    assert len(raw_bytes) <= 1_750 and len(lf.encode("utf-8")) <= 1_750 and len(crlf.encode("utf-8")) <= 1_750

    # Canonical round-trip V(R(c)) == c and CLI script/flag verification
    canon = rds_commands.render_canonical_command(meta)
    rt, rt_errs = rds_commands.validate_command_text("aicheck", canon, label="commands/aicheck.md")
    assert rt_errs == [] and rt is not None and rt["body"] == meta["body"]
    assert tdh.check_cli_invocations(ROOT, [ac_path]) == []

    # Required read-only guard, Pass 1 deterministic scripts, 6 structural axes & output contract
    for needle in (
        "strictly read-only",
        "NEVER edit any file",
        "Diagnose only",
        "paper_narrative_checks.py",
        "plain_check.py --mode prose",
        "rds cadence",
        "Rebuttal tone & defensive caveat blocks",
        "Table recitation & number stuffing",
        "Coined jargon & nominalizations",
        "Puffery, `-ing` commentary tails & evasive spin",
        "Metronome antithesis rhythm & blog/lecture register",
        "Patch-graft seams",
        "DET_SIGNALS",
        "Location | Axis | Quote | Why | Action",
        "no 5-item cap",
        "CLEAN",
        "AI_FLAVOR_VERDICT: LOW | MEDIUM | HIGH",
        "/unslop",
    ):
        assert needle in raw, needle

    readme_txt = (ROOT / "commands" / "README.md").read_text(encoding="utf-8")
    assert "| `/aicheck` |" in readme_txt and "read-only" in readme_txt.lower()
    assert "Hostile whole-repo pre-freeze close-read (symbols, grounding, parity, layering)" in readme_txt
    assert "Hostile single-section" not in readme_txt

    # Positive & negative leading-command dispatch
    hit_en = rds_commands.match_leading_command("/aicheck Section 4 Experiments")
    assert hit_en is not None and hit_en[0]["name"] == "aicheck" and hit_en[1] == "Section 4 Experiments"
    hit_zh = rds_commands.match_leading_command("  /AICHECK：诊断方法节 AI 味")
    assert hit_zh is not None and hit_zh[0]["name"] == "aicheck" and "诊断方法节" in hit_zh[1]
    hit_bare = rds_commands.match_leading_command("/aicheck")
    assert hit_bare is not None and hit_bare[0]["name"] == "aicheck" and hit_bare[1] == ""

    for non_cmd in (
        "Run /aicheck on method.tex",
        "/aicheck/sec4.tex",
        "/aicheck.md",
        "/aicheck:/tmp/sec4.tex",
        "/aicheck_v2",
    ):
        assert rds_commands.match_leading_command(non_cmd) is None, non_cmd


def _build_large_tex_manuscript(pdir: Path) -> Path:
    (pdir / "sections").mkdir(parents=True, exist_ok=True)
    main = pdir / "main.tex"
    main.write_text(
        "\\documentclass{article}\n\\newcommand{\\ours}{\\textsc{DemoNet}}\n\\title{Demo Paper}\n"
        "\\begin{document}\n\\maketitle\n\\begin{abstract}Short abstract text.\\end{abstract}\n"
        "\\input{sections/intro}\n\\input{sections/method}\n\\input{sections/experiments}\n"
        "\\appendix\n\\input{sections/appendix}\n\\end{document}\n",
        encoding="utf-8",
    )
    (pdir / "sections" / "intro.tex").write_text(
        "\\section{Introduction}\nWe study sequence length $L$ with step index $t = 1..T$.\n"
        "\\begin{figure}\\caption{Overview of \\ours{} architecture.}\\label{fig:overview}\\end{figure}\n"
        + ("Intro analysis paragraph. " * 400) + "\n",
        encoding="utf-8",
    )
    (pdir / "sections" / "method.tex").write_text(
        "\\section{Method: \\ours{}}\n\\begin{equation}\\label{eq:update}\ns_{t+1} = x_0 + W h_t\n\\end{equation}\n"
        "\\begin{proposition}\\label{prop:bound}\nBoundedness under $s_t = x_0$.\n\\end{proposition}\n"
        + ("Method derivation detail. " * 600) + "\n",
        encoding="utf-8",
    )
    (pdir / "sections" / "experiments.tex").write_text(
        "\\section{Experiments}\nResults appear in Table~\\ref{tab:main_res}.\n"
        "\\begin{table}\\caption{Main benchmark results across suites.}\\label{tab:main_res}\n"
        "\\begin{tabular}{lccc}\\toprule\n"
        "\\multicolumn{1}{l}{Model} & \\multicolumn{2}{c}{Metrics} & Cost \\\\\n"
        "Model & $L_{8192}$ & Acc & VRAM \\\\\\midrule\n"
        "\\ours{} & 2.11 & 84.5 & 12GB \\\\\\bottomrule\\end{tabular}\\end{table}\n"
        + ("Experimental discussion text. " * 900) + "\n",
        encoding="utf-8",
    )
    big_sub_a = "\\subsection{Large Sweep A}\n" + ("Detailed sweep narrative paragraph.\n\n" * 900)
    big_sub_b = "\\subsection{Large Sweep B}\n" + ("Extended table commentary paragraph.\n\n" * 900)
    (pdir / "sections" / "appendix.tex").write_text(
        "\\section{Proof of Proposition~\\ref{prop:bound}}\nProof begins at $t{=}0$ with step checks.\n"
        + ("Proof line detail. " * 400) + "\n"
        "\\section{Extended Tables and Sweeps}\n"
        "\\begin{table}\\caption{Per-task appendix breakdown.}\\label{tab:app_tasks}\n"
        "\\begin{tabular}{lcc}\\toprule Method & TaskA & TaskB \\\\\\midrule \\ours{} & 71.2 & 69.8 \\\\\\bottomrule\\end{tabular}\\end{table}\n"
        "\\begin{figure}\\caption{Appendix diagnostics.}\\label{fig:app_diag}\\end{figure}\n"
        + big_sub_a + "\n" + big_sub_b + "\n",
        encoding="utf-8",
    )
    return main


def test_closeread_section_splitting_manifest_no_truncation_and_no_5_cap(tmp_path: Path) -> None:
    pdir = tmp_path / "big_paper"
    main = _build_large_tex_manuscript(pdir)

    # 1. Positive: --prepare-only / dry_run on >130k manuscript has 0 truncation, covers all sections + appendix + sub-splits
    out_dry = tmp_path / "cr_dry"
    rc_dry = rp.main([str(main), "--mode", "closeread", "--prepare-only", "--venue", "ACL", "--out-dir", str(out_dry)])
    assert rc_dry == 0
    dry_data = json.loads((out_dry / "closeread_summary.json").read_text(encoding="utf-8"))
    assert dry_data["mode"] == "closeread" and dry_data["dry_run"] is True and dry_data["truncated"] is False
    assert dry_data["manuscript_chars"] > 120_000
    assert dry_data["covered_chars"] == dry_data["manuscript_chars"]
    assert dry_data["manifest_chars"] <= 4_000
    assert all(s["char_count"] <= 40_000 for s in dry_data["sections"])
    titles = [s["title"] for s in dry_data["sections"]]
    assert any("Introduction" in t for t in titles)
    assert any("Method:" in t for t in titles)
    assert any("Experiments" in t for t in titles)
    assert any(s["is_appendix"] and "Proof of Proposition" in s["title"] for s in dry_data["sections"])
    assert any(s["is_appendix"] and "Large Sweep A" in s["title"] for s in dry_data["sections"])
    assert any(s["is_appendix"] and "Large Sweep B" in s["title"] for s in dry_data["sections"])

    mf = dry_data["manifest"]
    for tok in ("SECTIONS:", "EQUATIONS & SYMBOLS:", "MAIN TABLES", "APPENDIX TABLES", "FIGURES", "eq:update", "prop:bound", "tab:main_res", "tab:app_tasks", "fig:overview", "fig:app_diag"):
        assert tok in mf, tok

    # 2. Positive: clean / <5 minor defects allows freeze; prompts carry manifest, no 5-item cap & repo-wide sibling sweep
    small_dir = tmp_path / "small_paper"
    small_dir.mkdir()
    small_tex = small_dir / "main.tex"
    small_tex.write_text("\\begin{document}\n\\section{Method}\nA.\n\\section{Experiments}\nB.\n\\end{document}\n", encoding="utf-8")
    seen_prompts: list[str] = []

    def _low_defect_runner(cmd, **kw):
        seen_prompts.append(str(kw.get("input") or ""))
        idx = len(seen_prompts)
        defs = [{"severity": "minor", "defect_class": "symbol_index", "location": f"Sec {idx}", "search_quote": "A", "issue": f"minor {idx}.{j}", "fix": "fix", "sibling_sweep": "grep L_ across tex"} for j in range(2)]
        return subprocess.CompletedProcess(cmd, 0, json.dumps({"section": f"S{idx}", "verdict": "FIX", "summary": "ok", "defects": defs}), "")

    res_low = rp.run_closeread(small_tex, out_dir=tmp_path / "cr_low", history_dir=tmp_path / "h_low", venue="ACL", runner=_low_defect_runner)
    assert res_low["ok"] is True and res_low["total_micro_defects"] == 4 and res_low["freeze_allowed"] is True
    assert res_low["aggregated_blocker"] is None
    assert len(seen_prompts) == 2
    for p in seen_prompts:
        assert "NO 5-item cap" in p and "Repo-wide sibling sweep" in p and "CROSS-SECTION SYMBOL & EXHIBIT MANIFEST" in p

    # 3. Negative: 8 minor defects across sections -> ALL 8 preserved (NO 5-cap!) and >=5 blocks freeze_allowed!
    def _eight_minor_runner(cmd, **kw):
        defs = [
            {"severity": "minor", "defect_class": "parity_confounder", "location": f"S:{i}", "search_quote": f"q{i}", "issue": f"parity defect {i}", "fix": "align table", "sibling_sweep": f"sweep class {i % 2}"}
            for i in range(4)
        ]
        return subprocess.CompletedProcess(cmd, 0, json.dumps({"section": "S", "verdict": "FIX", "summary": "many", "defects": defs}), "")

    res_8 = rp.run_closeread(small_tex, out_dir=tmp_path / "cr_8", history_dir=tmp_path / "h_8", venue="ACL", runner=_eight_minor_runner)
    assert res_8["ok"] is True and len(res_8["defects"]) == 8 and res_8["total_micro_defects"] == 8
    assert res_8["freeze_allowed"] is False
    assert res_8["aggregated_blocker"] is not None and res_8["aggregated_blocker"]["threatens"] == "close-read credibility"
    assert len(res_8["sibling_sweeps"]) == 2
    digest = rrl.format_review_compact(res_8, out_dir=tmp_path / "cr_8")
    assert "mode=closeread" in digest and "micro_defects=8" in digest and "freeze=False" in digest and len(digest.splitlines()) <= 20

    # 4. Negative: single major defect (<5 total) OR malformed section response blocks freeze_allowed
    res_maj = rp.run_closeread(
        small_tex, out_dir=tmp_path / "cr_maj", history_dir=tmp_path / "h_maj", venue="ICML",
        runner=lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, json.dumps({"section": "S", "verdict": "FIX", "defects": [{"severity": "major", "defect_class": "layering", "issue": "premature constant"}]}), ""),
    )
    assert res_maj["ok"] is True and res_maj["total_micro_defects"] == 2 and res_maj["freeze_allowed"] is False

    res_err = rp.run_closeread(
        small_tex, out_dir=tmp_path / "cr_err", history_dir=tmp_path / "h_err", venue="ICML",
        runner=lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, "not valid json at all", ""),
    )
    assert res_err["ok"] is False and res_err["failed_sections"] == 2 and res_err["freeze_allowed"] is False
    assert all("json_parse_failed" in s.get("diagnostic", "") for s in res_err["sections"])


def test_rds_cli_prefers_tex_over_pdf_and_attaches_pdf_flag(tmp_path: Path, monkeypatch) -> None:
    captured: list[list[str]] = []

    class _FakePanel:
        @staticmethod
        def main(argv: list[str]) -> int:
            captured.append(list(argv))
            return 0

    monkeypatch.setattr(
        rds_cli, "_load_domain",
        lambda name: _FakePanel if name == "rds.doc.review_panel" else __import__(name, fromlist=["*"]),
    )

    # 1. Positive: directory with BOTH main.tex and main.pdf picks main.tex as primary and attaches --pdf main.pdf
    p1 = tmp_path / "paper_both"
    p1.mkdir()
    (p1 / "main.tex").write_text("\\section{Intro}\nHello.\n", encoding="utf-8")
    (p1 / "main.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")
    assert rds_cli.main(["review", str(p1), "--mode", "closeread", "--prepare-only"]) == 0
    assert Path(captured[-1][0]).resolve() == (p1 / "main.tex").resolve()
    assert "--pdf" in captured[-1] and Path(captured[-1][captured[-1].index("--pdf") + 1]).resolve() == (p1 / "main.pdf").resolve()
    assert "--mode" in captured[-1] and "closeread" in captured[-1]

    # 2. Positive: paper_gate.json `main` key overrides default main.tex AND attaches matching custom PDF
    p2 = tmp_path / "paper_cfg"
    p2.mkdir()
    (p2 / "main.tex").write_text("\\section{Old}\nOld.\n", encoding="utf-8")
    (p2 / "venue_main.tex").write_text("\\section{New}\nVenue.\n", encoding="utf-8")
    (p2 / "venue_main.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")
    (p2 / "paper_gate.json").write_text(json.dumps({"main": "venue_main.tex"}), encoding="utf-8")
    assert rds_cli.main(["review", str(p2), "--dry-run"]) == 0
    assert Path(captured[-1][0]).resolve() == (p2 / "venue_main.tex").resolve()
    assert Path(captured[-1][captured[-1].index("--pdf") + 1]).resolve() == (p2 / "venue_main.pdf").resolve()

    # 3. Negative: PDF-only directory falls back cleanly without injecting --pdf, and explicit PDF target stays .pdf
    p3 = tmp_path / "pdf_only"
    p3.mkdir()
    (p3 / "draft.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")
    assert rds_cli.main(["review", str(p3), "--dry-run"]) == 0
    assert Path(captured[-1][0]).resolve() in (p3.resolve(), (p3 / "draft.pdf").resolve())
    assert "--pdf" not in captured[-1]
    assert rds_cli.main(["review", str(p3 / "draft.pdf"), "--dry-run"]) == 0
    assert Path(captured[-1][0]).resolve() == (p3 / "draft.pdf").resolve()
    assert "--pdf" not in captured[-1]

    # 4. Negative: explicit --pdf is preserved (never duplicated), duplicate --mode fails rc=2,
    #    and configured main_tex lacking same-stem .pdf MUST NOT attach unrelated stale ws["pdf"]!
    custom_pdf = tmp_path / "custom.pdf"
    custom_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
    assert rds_cli.main(["review", str(p1), "--pdf", str(custom_pdf), "--dry-run"]) == 0
    assert captured[-1].count("--pdf") == 1 and captured[-1][captured[-1].index("--pdf") + 1] == str(custom_pdf)
    assert rds_cli.main(["review", str(p1), "--mode", "review", "--mode", "closeread"]) == 2

    p_stale = tmp_path / "paper_stale_pdf"
    p_stale.mkdir()
    (p_stale / "main.tex").write_text("\\begin{document}\nOld.\n\\end{document}\n", encoding="utf-8")
    (p_stale / "main.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")
    (p_stale / "venue_main.tex").write_text("\\begin{document}\nNew venue.\n\\end{document}\n", encoding="utf-8")
    (p_stale / "paper_gate.json").write_text(json.dumps({"main": "venue_main.tex"}), encoding="utf-8")
    assert rds_cli.main(["review", str(p_stale), "--dry-run"]) == 0
    assert Path(captured[-1][0]).resolve() == (p_stale / "venue_main.tex").resolve()
    assert "--pdf" not in captured[-1]

    # Explicit pdf in paper_gate.json still attaches cleanly when configured
    (p_stale / "compiled_venue.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")
    (p_stale / "paper_gate.json").write_text(json.dumps({"main": "venue_main.tex", "pdf": "compiled_venue.pdf"}), encoding="utf-8")
    assert rds_cli.main(["review", str(p_stale), "--dry-run"]) == 0
    assert "--pdf" in captured[-1] and Path(captured[-1][captured[-1].index("--pdf") + 1]).resolve() == (p_stale / "compiled_venue.pdf").resolve()


def test_review_panel_json_resilience_retry_and_precall_same_family_freeze(tmp_path: Path) -> None:
    # 1. Positive: extract_json_payload recovers fenced JSON + trailing {braces}, unescaped LaTeX backslashes, trailing commas & escaped quotes
    tricky_raw = (
        "Here is my review:\n```json\n"
        '{"score_6": 4.5, "summary": "Fixes \\section{Method} & \\alpha with \\"quoted\\" brace }.", '
        '"blockers": [{"severity": "minor", "issue": "Check \\underline{x} and \\uparrow",}],}\n'
        "```\nNote: also check {Table 1} in prose."
    )
    parsed = rp.extract_json_payload(tricky_raw)
    assert parsed is not None and parsed["score_6"] == 4.5 and "Method" in parsed["summary"] and len(parsed["blockers"]) == 1

    # 2. Positive: 1 structured retry recovers when initial output is unparseable prose
    pdir = tmp_path / "resil_paper"
    pdir.mkdir()
    (pdir / "main.tex").write_text("\\section{Method}\nPlain text.\n", encoding="utf-8")
    valid_reply = json.dumps({
        "score_6": 4.8, "confidence": 4, "summary": "Recovered.",
        "subscores": {"method": 4.8, "novelty": 4.8, "exposition": 4.8, "question_tension": 4.8, "evidence_validity": 4.8},
        "ai_slop_risk": "low", "blockers": [],
    })
    calls = {"n": 0}

    def _retry_ok_runner(cmd, **kw):
        calls["n"] += 1
        return subprocess.CompletedProcess(cmd, 0, "Sorry, here are my notes without JSON" if calls["n"] == 1 else valid_reply, "")

    r_rec = rp.run_panel(pdir, out_dir=tmp_path / "out_rec", model="gpt-5.4", runner=_retry_ok_runner, history_dir=tmp_path / "h_rec")
    assert r_rec["ok"] is True and r_rec["valid_reviewers"] == 1 and calls["n"] == 2
    assert r_rec["reviews"][0].get("diagnostic") == "recovered_on_retry"

    # 3. Negative: persistent non-JSON emits clear diagnostic (never opaque valid_reviewers=0); process crash does NOT retry
    calls_bad = {"n": 0}
    def _always_prose(cmd, **kw):
        calls_bad["n"] += 1
        return subprocess.CompletedProcess(cmd, 0, "Totally unparseable reviewer prose.", "")

    r_fail = rp.run_panel(pdir, out_dir=tmp_path / "out_fail", model="gpt-5.4", runner=_always_prose, history_dir=tmp_path / "h_fail")
    assert r_fail["ok"] is False and r_fail["valid_reviewers"] == 0 and calls_bad["n"] == 2
    assert "json_parse_failed(retried=1)" in r_fail.get("diagnostic", "")

    calls_proc = {"n": 0}
    def _proc_err(cmd, **kw):
        calls_proc["n"] += 1
        return subprocess.CompletedProcess(cmd, 1, "", "backend timeout")

    r_pe = rp.run_panel(pdir, out_dir=tmp_path / "out_pe", model="gpt-5.4", runner=_proc_err, history_dir=tmp_path / "h_pe")
    assert r_pe["ok"] is False and calls_proc["n"] == 1 and "process_failed" in r_pe.get("diagnostic", "")

    # 4. Negative: pre-call distinct-lineage check on --freeze fails fast BEFORE calling reviewers (0 tokens spent!)
    bomb_calls = {"n": 0}
    def _bomb_runner(cmd, **kw):
        bomb_calls["n"] += 1
        raise AssertionError("Reviewer must NOT be called when freeze models share a family")

    for m1, m2 in (("gpt-5.4", "openai/o3-pro"), ("claude-sonnet-4", "claude-opus-4-6"), ("custom/m1", "custom/m1")):
        r_sf = rp.run_panel(pdir, out_dir=tmp_path / f"sf_{m1.replace('/', '_')}", model=m1, cross_model=m2, freeze=True, runner=_bomb_runner, history_dir=tmp_path / "h_sf")
        assert r_sf["ok"] is False and r_sf["hard_stop"] == "SAME_FAMILY_FREEZE" and r_sf["exit_code"] == 2
        assert r_sf["panel_complete"] is False and r_sf["freeze_allowed"] is False
    assert bomb_calls["n"] == 0

    # 5. Positive: distinct families on --freeze proceed normally and allow freeze
    ok_calls = {"n": 0}
    def _ok_freeze(cmd, **kw):
        ok_calls["n"] += 1
        return subprocess.CompletedProcess(cmd, 0, valid_reply, "")

    r_ok_frz = rp.run_panel(pdir, out_dir=tmp_path / "frz_ok", model="gpt-5.4", cross_model="claude-opus-4-6", freeze=True, runner=_ok_freeze, history_dir=tmp_path / "h_frz_ok")
    assert r_ok_frz["ok"] is True and r_ok_frz["freeze_allowed"] is True and ok_calls["n"] == 2


def test_astra_r1_review_panel_hardening_dual_pos_neg(tmp_path: Path) -> None:
    import ast

    # 1. Python 3.11 syntax guard: zero backslashes inside f-string FormattedValue expressions
    for rel_p in ("rds/doc/review_panel.py", "rds/doc/suite.py", "scripts/rds_cli.py"):
        fp = ROOT / rel_p
        src = fp.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(fp))
        if sys.version_info >= (3, 12):
            for node in ast.walk(tree):
                if isinstance(node, ast.FormattedValue):
                    seg = ast.get_source_segment(src, node.value) or ""
                    assert "\\" not in seg, f"Py3.11 backslash in f-string {rel_p}:{node.lineno}: {seg}"

    # 2. String-aware extract_json_payload: preserves valid \\alpha + comma-before-brace inside strings; repairs mixed \sigma + outer trailing comma
    mixed_raw = '{"a": "\\\\alpha and \\sigma and \\u03b1 and \\underline{x}", "b": "keep, } and, ] inside", "c": "end\\\\",}'
    p_mix = rp.extract_json_payload(mixed_raw)
    assert p_mix is not None
    assert p_mix["a"] == "\\alpha and \\sigma and \u03b1 and \\underline{x}"
    assert p_mix["b"] == "keep, } and, ] inside"
    assert p_mix["c"] == "end\\"
    assert rp.extract_json_payload("not json at all { broken") is None

    # 3. Malformed closeread defects & FIX-with-0-defects MUST fail (ok=False, freeze_allowed=False)
    small_dir = tmp_path / "cr_schema"
    small_dir.mkdir()
    small_tex = small_dir / "main.tex"
    small_tex.write_text("\\begin{document}\n\\section{Method}\nBody.\n\\end{document}\n", encoding="utf-8")
    for idx, bad_payload in enumerate((
        {"section": "Method", "verdict": "FIX", "defects": [{"severity": "fatal", "description": "missing issue key"}]},
        {"section": "Method", "verdict": "FIX", "defects": []},
        {"section": "Method", "verdict": "FIX", "defects": [{"severity": "urgent", "issue": "unknown sev"}]},
        {"section": "Method", "verdict": "FIX", "defects": [{"issue": "missing sev"}]},
        {"section": "Method", "verdict": "PASS", "defects": ["not-a-dict"]},
    )):
        r_bad = rp.run_closeread(
            small_tex, out_dir=tmp_path / f"bad_cr_{idx}", venue="ICML",
            runner=lambda cmd, _p=bad_payload, **kw: subprocess.CompletedProcess(cmd, 0, json.dumps(_p), ""),
        )
        assert r_bad["ok"] is False and r_bad["failed_sections"] == 1 and r_bad["freeze_allowed"] is False

    # 4. Classes 1-4 vs paragraph_unity 5-defect scope: 6 minor paragraph_unity defects do NOT block freeze; 5 class 1-4 minor defects DO
    r_pu = rp.run_closeread(
        small_tex, out_dir=tmp_path / "pu_ok", venue="ICML",
        runner=lambda cmd, **kw: subprocess.CompletedProcess(
            cmd, 0, json.dumps({"section": "Method", "verdict": "FIX", "defects": [{"severity": "minor", "defect_class": "paragraph_unity", "issue": f"unity {i}"} for i in range(6)]}), ""
        ),
    )
    assert r_pu["ok"] is True and r_pu["total_micro_defects"] == 6 and r_pu["classes_1_4_defects"] == 0
    assert r_pu["aggregated_blocker"] is None and r_pu["freeze_allowed"] is True

    r_c14 = rp.run_closeread(
        small_tex, out_dir=tmp_path / "c14_blk", venue="ICML",
        runner=lambda cmd, **kw: subprocess.CompletedProcess(
            cmd, 0, json.dumps({"section": "Method", "verdict": "FIX", "defects": [{"severity": "minor", "defect_class": "symbol_index", "issue": f"sym {i}"} for i in range(5)]}), ""
        ),
    )
    assert r_c14["ok"] is True and r_c14["classes_1_4_defects"] == 5
    assert r_c14["aggregated_blocker"] is not None and r_c14["freeze_allowed"] is False

    # 5. split_tex_sections sequential unique indices (no duplicate closeread_sXX.json) + prompt budget + single audit_summary formatting + live metadata
    huge_title = "T" * 180
    big_doc = "\\begin{document}\n\\section{" + huge_title + "}\n" + ("Para one detail.\n\n" * 260) + "\\section{Tail}\n" + ("Tail detail.\n\n" * 260) + "\\end{document}\n"
    chunks = rp.split_tex_sections(big_doc, max_chunk_chars=1_200)
    assert [c["index"] for c in chunks] == list(range(1, len(chunks) + 1))

    bud_dir = tmp_path / "bud_paper"
    bud_dir.mkdir()
    bud_tex = bud_dir / "main.tex"
    bud_tex.write_text(big_doc, encoding="utf-8")
    raw_sum = "PAPER_SUITE [WARN] root=bud venue=acl\nTAIL_MARKER_END"
    seen_p: list[str] = []
    def _cap_pass(cmd, **kw):
        seen_p.append(str(kw.get("input") or ""))
        return subprocess.CompletedProcess(cmd, 0, json.dumps({"section": "S", "verdict": "PASS", "summary": "ok", "defects": []}), "")
    r_bud_dry = rp.run_closeread(bud_tex, out_dir=tmp_path / "bud_dry", max_chunk_chars=8_000, focus="F" * 300, audit_summary=raw_sum, dry_run=True)
    assert r_bud_dry["covered_chars"] == r_bud_dry["manuscript_chars"]
    assert all(s["prompt_chars"] <= 8_000 for s in r_bud_dry["sections"])
    r_bud_live = rp.run_closeread(bud_tex, out_dir=tmp_path / "bud_live", max_chunk_chars=8_000, focus="F" * 300, audit_summary=raw_sum, runner=_cap_pass)
    assert r_bud_live["ok"] is True and r_bud_live["audit_summary_embedded"] is True and r_bud_live["audit_summary_chars"] > 0
    assert all(p.count("DETERMINISTIC FULL-REPO AUDIT SUMMARY") == 1 and "TAIL_MARKER_END" in p for p in seen_p)
    assert all(len(p) <= 8_000 for p in seen_p)

    # 6. run_compare auto-rooting collision (negative) vs --single-file (positive)
    cmp_dir = tmp_path / "cmp_repo"
    (cmp_dir / "sections").mkdir(parents=True)
    (cmp_dir / "main.tex").write_text("\\begin{document}\n\\input{sections/a}\n\\input{sections/b}\n\\end{document}\n", encoding="utf-8")
    sec_a = cmp_dir / "sections" / "a.tex"
    sec_b = cmp_dir / "sections" / "b.tex"
    sec_a.write_text("\\section{A}\nAlpha text.\n", encoding="utf-8")
    sec_b.write_text("\\section{B}\nBeta text.\n", encoding="utf-8")
    r_col = rp.run_compare(sec_a, sec_b, out_dir=tmp_path / "cmp_col", dry_run=True)
    assert r_col["ok"] is False and r_col["verdict"] == "incomplete" and "collision" in r_col.get("error", "")
    assert rp.main([str(sec_a), "--compare", str(sec_b), "--out-dir", str(tmp_path / "cmp_cli_col"), "--dry-run"]) == 1
    r_sf = rp.run_compare(sec_a, sec_b, out_dir=tmp_path / "cmp_sf", dry_run=True, single_file=True)
    assert r_sf["ok"] is True and r_sf["verdict"] == "dry_run" and r_sf["candidate_sha"] != r_sf["baseline_sha"]
    assert rp.main([str(sec_a), "--compare", str(sec_b), "--single-file", "--out-dir", str(tmp_path / "cmp_cli_sf"), "--dry-run"]) == 0

    # 7. _expand_tex_inputs path containment + whitespace \input {foo} + prepare_blank_bundle paper_gate.json honor
    out_secret = tmp_path / "outside_secret.tex"
    out_secret.write_text("TOP_SECRET_LEAK\n", encoding="utf-8")
    sec_dir = tmp_path / "cont_paper"
    (sec_dir / "sections").mkdir(parents=True)
    (sec_dir / "a_defs.tex").write_text("\\newcommand{\\foo}{bar}\n", encoding="utf-8")
    (sec_dir / "notes.txt").write_text("NON_TEX_SECRET\n", encoding="utf-8")
    (sec_dir / "sections" / "ws.tex").write_text("\\section{Whitespace}\nExpanded via space.\n", encoding="utf-8")
    (sec_dir / "custom_root.tex").write_text(
        "\\begin{document}\n\\input {sections/ws}\n\\input{../outside_secret}\n\\input{notes.txt}\n\\end{document}\n",
        encoding="utf-8",
    )
    (sec_dir / "paper_gate.json").write_text(json.dumps({"main_tex": "custom_root.tex"}), encoding="utf-8")
    mb = rp.prepare_blank_bundle(sec_dir, out_dir=tmp_path / "cont_bundle")
    bundled = Path(mb["manuscript_file"]).read_text(encoding="utf-8")
    assert mb["source_files"] == ["custom_root.tex"]
    assert "Expanded via space." in bundled
    assert "TOP_SECRET_LEAK" not in bundled and "NON_TEX_SECRET" not in bundled


def test_astra_r2_closeread_schema_expand_compare_containment_and_json_fixes(tmp_path: Path, monkeypatch) -> None:
    import pytest

    # 1. H-R2-01: explicit valid verdict (PASS|FIX) AND recognized defect_class required; unknown/missing -> ok=False, freeze_allowed=False
    cr_dir = tmp_path / "r2_cr"
    cr_dir.mkdir()
    cr_tex = cr_dir / "main.tex"
    cr_tex.write_text("\\begin{document}\n\\section{Method}\nText.\n\\end{document}\n", encoding="utf-8")
    for idx, bad_obj in enumerate((
        {"section": "Method", "verdict": "FIX", "defects": [{"severity": "minor", "defect_class": "symbol-index", "issue": f"d{i}"} for i in range(5)]},
        {"section": "Method", "verdict": "FIX", "defects": [{"severity": "minor", "issue": "missing defect_class"}]},
        {"section": "Method", "verdict": "FIX", "defects": [{"severity": "minor", "class": "symbol_index", "issue": "legacy class alias rejected"}]},
        {"section": "Method", "verdict": "FIX", "defects": [{"severity": "minor", "defect_class": "other", "issue": "unknown class"}]},
        {"section": "Method", "defects": []},
        {"section": "Method", "verdict": "", "defects": []},
        {"section": "Method", "verdict": "PASS", "defects": [{"severity": "minor", "defect_class": "symbol_index", "issue": "pass with defect"}]},
        {"section": "Method", "verdict": "FIX", "defects": [{"severity": "minor", "defect_class": "symbol_index", "location": 123, "issue": "non-str field"}]},
    )):
        r_bad = rp.run_closeread(
            cr_tex, out_dir=tmp_path / f"r2_bad_{idx}", venue="ICML",
            runner=lambda cmd, _p=bad_obj, **kw: subprocess.CompletedProcess(cmd, 0, json.dumps(_p), ""),
        )
        assert r_bad["ok"] is False and r_bad["failed_sections"] == 1 and r_bad["freeze_allowed"] is False

    r_ok = rp.run_closeread(
        cr_tex, out_dir=tmp_path / "r2_ok", venue="ICML",
        runner=lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, json.dumps({"section": "Method", "verdict": "PASS", "summary": "clean", "defects": []}), ""),
    )
    assert r_ok["ok"] is True and r_ok["failed_sections"] == 0 and r_ok["freeze_allowed"] is True

    # 2. H-R2-04: macro-contained \input masked (real \input preserved) + repeated \input expanded + cycle terminates
    exp_dir = tmp_path / "r2_exp"
    (exp_dir / "extra").mkdir(parents=True)
    (exp_dir / "extra" / "sub.tex").write_text("REAL_SUB_CONTENT 91.5\n", encoding="utf-8")
    (exp_dir / "extra" / "cyc_a.tex").write_text("CYC_A \\input{extra/cyc_b}\n", encoding="utf-8")
    (exp_dir / "extra" / "cyc_b.tex").write_text("CYC_B \\input{extra/cyc_a}\n", encoding="utf-8")
    (exp_dir / "main.tex").write_text(
        "\\newcommand{\\unused}{\\input{extra/sub}}\n\\newcommand{\\ours}{\\textsc{Demo}}\n"
        "\\begin{document}\n\\section{Results}\n\\input{extra/sub}\n\\input{extra/sub}\n\\input{extra/cyc_a}\n\\end{document}\n",
        encoding="utf-8",
    )
    mb_exp = rp.prepare_blank_bundle(exp_dir, out_dir=tmp_path / "r2_exp_b")
    b_txt = Path(mb_exp["manuscript_file"]).read_text(encoding="utf-8")
    assert b_txt.count("REAL_SUB_CONTENT 91.5") == 2
    assert "\\newcommand{\\ours}" in b_txt
    assert "CYC_A" in b_txt and "CYC_B" in b_txt

    # 3. H-R2-05: run_compare(paper_dir, paper_dir / "main.tex") WITHOUT paper_gate.json detects self-comparison
    cmp_a = tmp_path / "cmp_a"
    cmp_b = tmp_path / "cmp_b"
    cmp_a.mkdir(); cmp_b.mkdir()
    (cmp_a / "main.tex").write_text("\\begin{document}\n\\section{Intro}\nDraft A.\n\\end{document}\n", encoding="utf-8")
    (cmp_b / "main.tex").write_text("\\begin{document}\n\\section{Intro}\nDraft B.\n\\end{document}\n", encoding="utf-8")
    r_self1 = rp.run_compare(cmp_a, cmp_a / "main.tex", out_dir=tmp_path / "cmp_s1", dry_run=True)
    assert r_self1["ok"] is False and r_self1["verdict"] == "incomplete" and "collision" in r_self1["error"]
    r_self2 = rp.run_compare(cmp_a, cmp_a, out_dir=tmp_path / "cmp_s2", dry_run=True)
    assert r_self2["ok"] is False and r_self2["verdict"] == "incomplete"
    r_diff = rp.run_compare(cmp_a, cmp_b, out_dir=tmp_path / "cmp_ok", dry_run=True)
    assert r_diff["ok"] is True and r_diff["candidate_sha"] != r_diff["baseline_sha"]

    # 4. H-R2-06 + M-R2-06: config main/main_tex enforces root containment & .tex suffix; explicit gate pdf beats stale main.pdf
    outside_txt = tmp_path / "outside.txt"
    outside_txt.write_text("SECRET_OUTSIDE_TXT\n", encoding="utf-8")
    outside_pdf = tmp_path / "outside.pdf"
    outside_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
    sec_p = tmp_path / "r2_sec"
    (sec_p / "latex").mkdir(parents=True)
    (sec_p / "notes.txt").write_text("NON_TEX_SECRET\n", encoding="utf-8")
    (sec_p / "main.tex").write_text("\\begin{document}\nSafe main.\n\\end{document}\n", encoding="utf-8")
    (sec_p / "latex" / "nested.tex").write_text("\\begin{document}\nNested main.\n\\end{document}\n", encoding="utf-8")

    captured: list[list[str]] = []
    class _FakePanel:
        @staticmethod
        def main(argv: list[str]) -> int:
            captured.append(list(argv)); return 0
    monkeypatch.setattr(
        rds_cli, "_load_domain",
        lambda name: _FakePanel if name == "rds.doc.review_panel" else __import__(name, fromlist=["*"]),
    )

    for bad_cfg in ({"main": "../outside.txt"}, {"main_tex": "../outside.txt"}, {"main": "notes.txt"}, {"main_tex": "notes.txt"}):
        (sec_p / "paper_gate.json").write_text(json.dumps(bad_cfg), encoding="utf-8")
        assert __import__("rds.doc.review_core", fromlist=["cfg_main_tex"]).cfg_main_tex(sec_p) is None
        mb_safe = rp.prepare_blank_bundle(sec_p, out_dir=tmp_path / f"safe_{len(captured)}")
        safe_txt = Path(mb_safe["manuscript_file"]).read_text(encoding="utf-8")
        assert "SECRET_OUTSIDE_TXT" not in safe_txt and "NON_TEX_SECRET" not in safe_txt
        assert rds_cli.main(["review", str(sec_p), "--dry-run"]) == 0
        assert Path(captured[-1][0]).resolve() != outside_txt.resolve()
        assert Path(captured[-1][0]).resolve() != (sec_p / "notes.txt").resolve()

    # Positive: nested in-root .tex accepted, explicit gate "pdf": "final.pdf" beats stale main.pdf, outside pdf rejected
    (sec_p / "main.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")
    (sec_p / "final.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")
    (sec_p / "paper_gate.json").write_text(json.dumps({"main_tex": "latex/nested.tex"}), encoding="utf-8")
    assert __import__("rds.doc.review_core", fromlist=["cfg_main_tex"]).cfg_main_tex(sec_p) == (sec_p / "latex" / "nested.tex").resolve()
    (sec_p / "paper_gate.json").write_text(json.dumps({"main": "main.tex", "pdf": "final.pdf"}), encoding="utf-8")
    assert rds_cli.main(["review", str(sec_p), "--dry-run"]) == 0
    assert Path(captured[-1][captured[-1].index("--pdf") + 1]).resolve() == (sec_p / "final.pdf").resolve()
    (sec_p / "paper_gate.json").write_text(json.dumps({"main": "main.tex", "pdf": "../outside.pdf"}), encoding="utf-8")
    assert rds_cli.main(["review", str(sec_p), "--dry-run"]) == 0
    assert Path(captured[-1][captured[-1].index("--pdf") + 1]).resolve() == (sec_p / "main.pdf").resolve()

    # 5. M-R2-05: reject impossible max_chunk_chars budgets
    with pytest.raises(ValueError):
        rp.split_tex_sections("\\begin{document}\\section{A}hi\\end{document}", max_chunk_chars=100)
    with pytest.raises(ValueError):
        rp.run_closeread(cr_tex, out_dir=tmp_path / "r2_tiny_b", max_chunk_chars=500, dry_run=True)

    # 6. M-R2-01: TeX control-char sequences (\beta, \frac, \theta, \ref) preserved without BS/FF/TAB/CR corruption; valid JSON escapes kept
    tex_ctrl_raw = '{"summary": "Check \\beta_0, \\frac{1}{2}, \\theta_i, \\ref{eq:1}, \\begin{table}, \\\\beta, line1\\nline2, a\\tb"}'
    p_ctrl = rp.extract_json_payload(tex_ctrl_raw)
    assert p_ctrl is not None
    s_out = p_ctrl["summary"]
    assert "\\beta_0" in s_out and "\\frac{1}{2}" in s_out and "\\theta_i" in s_out and "\\ref{eq:1}" in s_out and "\\begin{table}" in s_out
    assert "\x08" not in s_out and "\x0c" not in s_out and "\r" not in s_out
    assert "line1\nline2" in s_out and "a\tb" in s_out
    assert rp.extract_json_payload("not json { broken") is None

    # 7. LOW: live run_panel return dict includes audit_summary_embedded & audit_summary_chars
    valid_p = json.dumps({"score_6": 4.7, "confidence": 4, "summary": "Good.", "subscores": {"method": 4.7, "novelty": 4.7, "exposition": 4.7, "question_tension": 4.7, "evidence_validity": 4.7}, "ai_slop_risk": "low", "blockers": []})
    r_live_aud = rp.run_panel(cr_tex, out_dir=tmp_path / "lp_aud", model="gpt-5.4", audit_summary="PAPER_SUITE [PASS]", runner=lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, valid_p, ""), history_dir=tmp_path / "lh_aud")
    assert r_live_aud["ok"] is True and r_live_aud["audit_summary_embedded"] is True and r_live_aud["audit_summary_chars"] > 0
    r_live_no = rp.run_panel(cr_tex, out_dir=tmp_path / "lp_no", model="gpt-5.4", runner=lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, valid_p, ""), history_dir=tmp_path / "lh_no")
    assert r_live_no["ok"] is True and r_live_no["audit_summary_embedded"] is False and r_live_no["audit_summary_chars"] == 0

    # 8. R3 M-R2-06: direct .tex target inside paper dir with paper_gate.json "pdf" honors configured pdf ahead of same-stem main.pdf
    import fitz  # type: ignore[import-not-found]
    pdf_dir = tmp_path / "r3_direct_tex_pdf"
    pdf_dir.mkdir()
    (pdf_dir / "main.tex").write_text("\\documentclass{article}\\begin{document}\\section{Intro}\nText.\\end{document}\n", encoding="utf-8")
    for fname, n_pg in (("main.pdf", 1), ("final.pdf", 2)):
        d_pdf = fitz.open()
        for idx_p in range(n_pg):
            d_pdf.new_page(width=595, height=842).insert_text((72, 72), f"{fname} page {idx_p + 1}")
        d_pdf.save(pdf_dir / fname); d_pdf.close()
    (pdf_dir / "paper_gate.json").write_text(json.dumps({"pdf": "final.pdf"}), encoding="utf-8")
    mb_direct = rp.prepare_blank_bundle(pdf_dir / "main.tex", out_dir=tmp_path / "r3_b_direct", dpi=72)
    assert mb_direct["rendered_pages"] == 2
    mb_dir = rp.prepare_blank_bundle(pdf_dir, out_dir=tmp_path / "r3_b_dir", dpi=72)
    assert mb_dir["rendered_pages"] == 2
    # Escaping configured pdf is rejected (never reads ../outside.pdf or stale main.pdf)
    (pdf_dir / "paper_gate.json").write_text(json.dumps({"pdf": "../outside.pdf"}), encoding="utf-8")
    mb_esc = rp.prepare_blank_bundle(pdf_dir / "main.tex", out_dir=tmp_path / "r3_b_esc", dpi=72)
    assert mb_esc["rendered_pages"] == 0


def test_v82826_loc_caps_routes_and_zero_private_leaks() -> None:
    rp_loc = len((ROOT / "rds" / "doc" / "review_panel.py").read_text(encoding="utf-8").splitlines())
    rl_loc = len((ROOT / "rds" / "doc" / "review_rubrics.py").read_text(encoding="utf-8").splitlines())
    cli_loc = len((ROOT / "scripts" / "rds_cli.py").read_text(encoding="utf-8").splitlines())
    assert rp_loc <= 1_000, f"review_panel.py={rp_loc} > 1000"
    assert rl_loc <= 1_000, f"review_rubrics.py={rl_loc} > 1000"
    assert (rp_loc + rl_loc) <= 1_900, f"combined={rp_loc + rl_loc} > 1,900 (readable decompressed cap)"
    assert cli_loc <= 650, f"rds_cli.py={cli_loc} > 650"
    assert check_routes.main(["--repo-only"]) == 0

    owned = [
        ROOT / "commands" / "aicheck.md",
        ROOT / "commands" / "README.md",
        ROOT / "rds" / "doc" / "review_panel.py",
        ROOT / "rds" / "doc" / "review_rubrics.py",
        ROOT / "scripts" / "rds_cli.py",
        ROOT / "tests" / "test_v82824_slash_commands.py",
        Path(__file__).resolve(),
    ]
    for p in owned:
        txt = p.read_text(encoding="utf-8")
        assert not trc.LOCAL_PATH_RE.search(txt), f"{p.name} leaks a local path"
        low = txt.lower()
        for tok in set(trc.TOKEN_RE.findall(low)) | set(re.findall(r"[a-z0-9]+", low)):
            dig = trc._sha24(tok)
            assert dig not in trc.FORBIDDEN_TOKEN_SHA24, f"{p.name} leaks private token sha24={dig}"
        for run in trc.CJK_RUN_RE.findall(txt):
            for i in range(len(run) - 1):
                dig = trc._sha24(run[i : i + 2])
                assert dig not in trc.FORBIDDEN_TOKEN_SHA24, f"{p.name} leaks private CJK token sha24={dig}"
