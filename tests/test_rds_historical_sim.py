"""Tests for Longitudinal Historical Replay Simulator (`rds ops sim`) & Wave-2 User-Need Overhaul."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import rds_cli  # noqa: E402
from rds.solve import sim as sim  # noqa: E402
import rds_resources as rres  # noqa: E402
from rds.kernel import state as rsp  # noqa: E402
from rds.solve import supervisor as rsv  # noqa: E402
from rds.kernel import workspace as rtk  # noqa: E402


def test_full_longitudinal_historical_simulation_meets_all_user_need_slos() -> None:
    rep = sim.run_historical_simulation()
    m = rep["metrics"]
    assert rep["ok"] is True, f"Simulation failed: {[e for e in rep['episodes'] if e['status'] != 'PASS']} | {rep['adversarial_mutations']}"
    assert m["episodes_total"] == 20
    assert m["episodes_passed"] == 20
    assert m["unsr_current"] == 1.0
    assert m["classic_false_positives"] == 0
    assert m["fpr_classic"] == 0.0
    assert m["card_max_lines"] <= 22
    assert m["pack_max_lines"] <= 120
    assert m["autonomy_accuracy"] >= 0.95
    assert m["adversarial_mutations_caught"] == "10/10"
    assert m["user_needs_satisfied"] == "10/10"
    assert rep["elapsed_s"] < 5.0


def test_rds_ops_sim_pin_decide_and_gpu_pause_cli_entrypoints(tmp_path: Path, capsys, monkeypatch) -> None:
    rc = rds_cli.main(["ops", "sim", "--strict", "--json"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0 and out["ok"] is True and out["metrics"]["episodes_passed"] == 20

    # `rds pin` + `rds status --recover` work in a project WITHOUT `paper/`
    (tmp_path / "GOAL.md").write_text("# Explore pure Lean 4 functorial reciprocity\n", encoding="utf-8")
    (tmp_path / "lakefile.lean").write_text("-- lean project\n", encoding="utf-8")
    assert rtk.infer_project_profile(tmp_path)["profile"] == "pure_math_lean"

    rc_pin = rds_cli.main(["pin", "--target", str(tmp_path), "add", "Zero sorryAx in kernel", "--token", "sorryAx"])
    capsys.readouterr()
    assert rc_pin == 0

    rc_rec = rds_cli.main(["status", str(tmp_path), "--recover", "--ai"])
    rec_out = json.loads(capsys.readouterr().out)
    assert rc_rec == 0 and "pure_math_lean" in rec_out["recovery_header"]
    assert "Zero sorryAx in kernel" in rec_out["recovery_header"]

    # `rds decide` works at top level without `paper/` and blocks bash double-quoted PS $var
    rc_dec = rds_cli.main([
        "decide", "Run 3-min small-N counterexample check",
        "--target", str(tmp_path), "--chosen", "cpu_probe", "--falsify-line", "no counterexample up to N=12", "--json",
    ])
    dec_out = json.loads(capsys.readouterr().out)
    assert rc_dec == 0 and dec_out["verdict"] == "AUTONOMOUS_EXECUTE"

    bad_sh = rsv.check_shell_command_hygiene('bash -lc "echo $HOME_VAR && python run.py"')
    good_sh = rsv.check_shell_command_hygiene("bash -lc 'echo $HOME_VAR && python run.py'")
    assert bad_sh["ok"] is False and bad_sh["code"] == "SHELL_UNESCAPED_VAR_IN_BASH_QUOTES"
    assert good_sh["ok"] is True

    # `rds resources pause` / `resume` desktop-safe CUDA drain toggle (isolated HOME)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    rc_p = rds_cli.main(["resources", "pause", "--reason", "gaming", "--json"])
    p_out = json.loads(capsys.readouterr().out)
    assert rc_p == 0 and p_out["paused"] is True and p_out["reason"] == "gaming"
    assert rres.get_local_gpu_pause()["paused"] is True
    from rds.compute import fleet as rcf
    fake_fleet = [{"name": "local", "reachable": True, "dedicated": False, "cpu_logical": 16, "ram_total_gb": 64.0, "ram_avail_gb": 48.0, "guard": {"min_free_vram_gb": 4.0, "vram_fraction": 0.75}, "gpus": [{"index": 0, "name": "RTX 5090", "total_vram_gb": 32.0, "free_vram_gb": 30.0, "used_vram_gb": 0.5, "util_pct": 2.0, "active_apps": []}]}]
    pf_paused = rcf.preflight_compute(min_vram_gb=8.0, gpus_needed=1, reserve=False, fleet_override=fake_fleet, lease_path=tmp_path / "leases.json")
    assert pf_paused["ok"] is False and any("paused for desktop/gaming" in c for c in pf_paused["conflicts"])
    rc_r = rds_cli.main(["resources", "resume", "--json"])
    r_out = json.loads(capsys.readouterr().out)
    assert rc_r == 0 and r_out["paused"] is False


def test_causal_prefix_reading_engine_front2_and_all_sections(tmp_path: Path) -> None:
    from rds.doc import audit_prefix as rcp

    jumbo_items = "\n".join(f"\\item Subclaim {i} holds." for i in range(5))
    tex = (
        "\\title{Test}\\begin{abstract}" + ("word " * 270) + "\\end{abstract}\n"
        "\\section{Introduction}\n"
        "Whole-network ERFs on GoPro degrade (Table 4).\n\n"
        "We aggregate summaries in $O(m \\log m)$ time.\n"
        "\\section{Preliminaries and Setup}\n"
        "Let $x \\in \\mathbb{R}^d$.\n"
        "\\begin{table}\\caption{Summary}$u + v + w + z$\\end{table}\n"
        "\\section{Theory}\n"
        f"\\begin{{theorem}}\\begin{{enumerate}}{jumbo_items}\\end{{enumerate}}\\end{{theorem}}\n"
        "\\section{Experiments}\n"
        "Here $m = 16$ regions (`LATER_SECRET`).\n"
    )
    dag = rcp.scan_causal_prefix_dag(tex)
    codes = {f["code"] for f in dag["faults"]}
    assert {
        "PREFIX_ABSTRACT_CALIPER_BREACH",
        "PREFIX_ORPHAN_SYMBOL",
        "PREFIX_FORWARD_EXHIBIT_JUMP",
        "PREFIX_SETUP_SPOILER_TABLE",
        "PREFIX_THEOREM_BEFORE_INTUITION",
        "PREFIX_JUMBO_OMNIBUS_THEOREM",
    } <= codes

    s_front2 = rcp.build_causal_prefix_slices(tex, mode="front2", total_main_pages=9)
    assert len(s_front2) == 2
    assert "LATER_SECRET" not in s_front2[0]["visible_prefix"]
    assert "LATER_SECRET" not in s_front2[1]["visible_prefix"]

    # End-to-end `rds review --mode causal --waves wave1 --dual-family` with physical packet masking
    pdir = tmp_path / "paper"
    pdir.mkdir()
    clean_tex = (
        "\\documentclass{article}\\begin{document}\n"
        "\\begin{abstract}Weight-tied recurrences trade iterations for depth at fixed parameter count.\\end{abstract}\n"
        "\\section{Introduction}\nWe separate temporal contraction from spatial propagation across 20 tokens.\n"
        "\\section{Preliminaries}\n\\begin{definition}Let $x \\in \\mathbb{R}^d$ be the input state.\\end{definition}\n"
        "\\section{Main Results}\nLater theorem with `WAVE2_ONLY_SECRET`.\n"
        "\\end{document}\n"
    )
    (pdir / "main.tex").write_text(clean_tex, encoding="utf-8")
    exemplar_md = tmp_path / "blanchard_colt2026.txt"
    exemplar_md.write_text("Abstract\nShort 160w benchmark abstract.\n1 Introduction\nClean funnel.\n2 Preliminaries\nDefinition 1.\n", encoding="utf-8")

    seen_contexts: list[str] = []

    def _fake_dispatch(*, repo: Path, context_files, model: str, pure_reasoning: bool, strict_context: bool, **kw):
        assert pure_reasoning is True and strict_context is True
        pkt_txt = (repo / context_files[0]).read_text(encoding="utf-8")
        seen_contexts.append(pkt_txt)
        assert "WAVE2_ONLY_SECRET" not in pkt_txt
        return {"ok": True, "reply": f"可读性裁决：8.5/10\nmodel={model} clean atomic flow."}

    from rds.doc import review_prefix as _rprefix
    res = _rprefix.run_causal_masked_audit(
        pdir, out_dir=tmp_path / "out_w1", waves="wave1", exemplar=exemplar_md,
        dual_family=True, dispatch_fn=_fake_dispatch,
    )
    assert res["ok"] is True and len(res["models"]) == 2 and len(res["slices"]) == 3 and len(seen_contexts) == 6
    assert res["mean_score_10"] == 8.5 and (tmp_path / "out_w1" / "causal_report.md").is_file()
    rc_dry = rds_cli.main(["review", str(pdir), "--mode", "causal", "--waves", "wave1", "--dry-run", "--json"])
    assert rc_dry == 0
