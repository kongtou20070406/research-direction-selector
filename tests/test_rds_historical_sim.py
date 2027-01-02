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

import importlib.util  # noqa: E402
import rds_cli  # noqa: E402
_sim_spec = importlib.util.spec_from_file_location("replay_harness", ROOT / "tests" / "sim" / "replay_harness.py")
assert _sim_spec is not None and _sim_spec.loader is not None
sim = importlib.util.module_from_spec(_sim_spec)
_sim_spec.loader.exec_module(sim)
from rds.compute import hardware as rhw  # noqa: E402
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
    rc = sim.main(["--strict", "--json"])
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

    # Shell hygiene blocks bash double-quoted PS $var (standalone `rds decide` CLI retired in PR #551)
    bad_sh = rsv.check_shell_command_hygiene('bash -lc "echo $HOME_VAR && python run.py"')
    good_sh = rsv.check_shell_command_hygiene("bash -lc 'echo $HOME_VAR && python run.py'")
    assert bad_sh["ok"] is False and bad_sh["code"] == "SHELL_UNESCAPED_VAR_IN_BASH_QUOTES"
    assert good_sh["ok"] is True

    # Local desktop-safe GPU pause toggle via `rds.compute.hardware.cli_resources_local` (isolated HOME)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    rc_p = rhw.cli_resources_local(["pause", "--reason", "gaming", "--json"])
    p_out = json.loads(capsys.readouterr().out)
    assert rc_p == 0 and p_out["paused"] is True and p_out["reason"] == "gaming"
    assert rhw.get_local_gpu_pause()["paused"] is True
    rc_r = rhw.cli_resources_local(["resume", "--json"])
    r_out = json.loads(capsys.readouterr().out)
    assert rc_r == 0 and r_out["paused"] is False
