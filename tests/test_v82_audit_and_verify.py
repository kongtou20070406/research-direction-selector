"""Dual positive & negative mutation tests for RDS v8.2 audit, isolation, ratchet, bench, and `rds verify`."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
for _p in (
    str(ROOT / "skills" / "paper-write" / "scripts"),
    str(ROOT / "skills" / "paper-figure-craft" / "scripts"),
    str(ROOT / "skills" / "research-gate" / "scripts"),
    str(ROOT / "scripts"),
):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from rds.doc import fig_audit as audit_figure_taste  # noqa: E402
from rds.doc import audit_claims as manuscript_formal  # noqa: E402
from rds.doc import gate as paper_gate  # noqa: E402
import rds_cli  # noqa: E402
from rds.compute import hardware as rds_resources  # noqa: E402
from rds.doc import review as review_panel  # noqa: E402


def test_review_code_audit_with_paper(tmp_path):
    pdir = tmp_path / "paper"
    pdir.mkdir()
    (pdir / "main.tex").write_text("\\begin{abstract}Zero-residual gating prevents long-horizon drift.\\end{abstract}\n\\section{Intro}Body.\n", encoding="utf-8")
    code_dir = tmp_path / "src"
    code_dir.mkdir()
    (code_dir / "eval.py").write_text("def score(y, yh): return sum(abs(a-b) for a,b in zip(y,yh))\n", encoding="utf-8")

    def fake_caller(_prompt, *, cwd, **_kw):
        assert Path(cwd).resolve() != code_dir.resolve()
        assert (Path(cwd) / "code" / "eval.py").is_file()
        assert (Path(cwd) / "paper.tex").is_file()
        parsed = {
            "soundness_5": 2.0, "summary": "Found metric axis bug.",
            "issues": [{"severity": "critical", "where": "code/eval.py:1", "summary": "Sum instead of mean"}],
        }
        return True, parsed, json.dumps(parsed), "mock", "ok"

    cres = review_panel.run_code_audit([code_dir], out_dir=tmp_path / "ca_out", paper_target=pdir, llm_caller=fake_caller)
    assert cres["ok"] is True and cres["clean"] is False and cres["blocking_count"] == 1 and cres["with_paper"] is True


def test_manuscript_formal_ci_provenance_and_paper_gate_percent_and_host_leaks(tmp_path):
    pdir = tmp_path / "paper"
    (pdir / "results").mkdir(parents=True)
    (pdir / "main.tex").write_text(
        "\\section{Results}\nWe evaluate using main_exp and report 95\\% accuracy.\n",
        encoding="utf-8",
    )
    (pdir / "results" / "main_exp.json").write_text(json.dumps({"mean": 0.75, "ci95": [0.70, 0.80], "n": 50}), encoding="utf-8")
    (pdir / "results" / "stale_v0.json").write_text(json.dumps({"mean": 0.50, "ci95": [0.40, 0.60], "n": 50}), encoding="utf-8")

    # Positive CI + advisory stale file warning
    errs, stats = manuscript_formal.verify_manuscript(pdir)
    assert errs == [] and stats["ci_intervals_checked"] == 2
    assert any("PROV-UNREFERENCED-RESULT" in w and "stale_v0.json" in w for w in stats["warnings"])

    # Negative mutation: inverted CI and point outside CI fail hard
    (pdir / "results" / "main_exp.json").write_text(json.dumps({"mean": 0.92, "ci95": [0.80, 0.70], "n": 50}), encoding="utf-8")
    errs_bad, _ = manuscript_formal.verify_manuscript(pdir)
    assert any("PROV-CI-INVERTED" in e for e in errs_bad)
    assert any("PROV-POINT-OUTSIDE-CI" in e for e in errs_bad)

    # paper_gate unescaped % & comment host-path leak mutations
    (pdir / "results" / "main_exp.json").write_text(json.dumps({"mean": 0.75, "ci95": [0.70, 0.80], "n": 50}), encoding="utf-8")
    assert paper_gate.main([str(pdir)]) == 0

    (pdir / "main.tex").write_text(
        "% compiled under /" + "home/alice/secret/\n"
        "\\begin{figure}\\caption{Improves by 12% over baseline}\\end{figure}\n",
        encoding="utf-8",
    )
    assert paper_gate.main([str(pdir)]) == 1
    rep_txt = (pdir / "paper_gate_report.md").read_text(encoding="utf-8")
    assert "host-path-leak" in rep_txt and "unescaped-percent" in rep_txt


def test_audit_figure_excess_margin_and_seal_eval_hash_and_stage_timer(tmp_path):
    # 1. Excess margin advisory warning on PNG (non-blocking PASS)
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (800, 400), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle([20, 20, 300, 380], fill=(20, 40, 80))  # leaves >60% right blank margin
    png = tmp_path / "margin_test.png"
    img.save(png)
    fig_res = audit_figure_taste.audit_figure(png)
    assert fig_res["status"] == "PASS"
    assert any("excess_margin" in w for w in fig_res["warnings"])

    # 2. stage_timer & micro bench (`summarize_stage_timings` retired in PR #551)
    tlog = tmp_path / "timing.jsonl"
    with rds_resources.stage_timer("preprocess", work=100, unit="items", resource="cpu", path=tlog):
        _ = sum(range(1000))
    recs = [json.loads(ln) for ln in tlog.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(recs) == 1 and recs[0]["name"] == "preprocess" and recs[0]["ok"] is True
    disk_res = rds_resources.probe_disk_read(tmp_path, read_mb=1)
    assert disk_res["seq_read_mb_s"] > 0 and "measured" in disk_res["seq_read_source"]


def test_rds_verify_one_shot_cli(tmp_path, capsys):
    proj = tmp_path / "proj"
    (proj / "latex" / "results").mkdir(parents=True)
    (proj / "latex" / "main.tex").write_text("\\section{Intro}\nClean 95\\% result using m1.\n", encoding="utf-8")
    (proj / "latex" / "results" / "m1.json").write_text(json.dumps({"mean": 0.8, "ci95": [0.75, 0.85], "n": 20}), encoding="utf-8")

    rc_ok = rds_cli.main(["verify", str(proj / "latex"), "--json"])
    out_ok = json.loads(capsys.readouterr().out)
    assert rc_ok == 0 and out_ok["ok"] is True and "paper_gate" in out_ok["checks_run"]

    # Negative mutation: bare 95% fails `rds verify` with Exit-1
    (proj / "latex" / "main.tex").write_text("\\section{Intro}\nBroken 95% result using m1.\n", encoding="utf-8")
    rc_bad = rds_cli.main(["verify", str(proj / "latex"), "--json"])
    out_bad = json.loads(capsys.readouterr().out)
    assert rc_bad == 1 and out_bad["ok"] is False and any("unescaped-percent" in e for e in out_bad["errors"])
