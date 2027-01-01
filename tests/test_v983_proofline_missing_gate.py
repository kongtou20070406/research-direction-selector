"""Tests for Proofline missing-ratio advisory and strict-mode bypass protection in `run_fsm`."""

from __future__ import annotations

import json
import math
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
RG_SCRIPTS = ROOT / "skills" / "research-gate" / "scripts"
if str(RG_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(RG_SCRIPTS))

from rds.solve import run_fsm as run_fsm  # noqa: E402  # noqa: E402


def _make_project(tmp_path: Path) -> tuple[Path, Path]:
    proj = tmp_path / "proj"
    proj.mkdir(parents=True, exist_ok=True)
    ev = proj / "eval.py"
    ev.write_text("def score():\n    return 1.0\n", encoding="utf-8")
    return proj, ev


def _base_kw(eval_file: Path, proj: Path) -> dict:
    return {
        "proposition": "P-proofline",
        "pass_line": "loss <= 0.5",
        "falsify_line": "loss > 0.5",
        "eval_files": [eval_file],
        "repo_root": proj,
    }


def test_long_run_missing_proofline_ratio_emits_advisory_and_blocks_strict(tmp_path: Path) -> None:
    proj, ev = _make_project(tmp_path)
    cmd = f"{sys.executable} -c \"print('ok')\""

    # 1. Non-strict long run (>=15m) without proofline_ratio succeeds with explicit PROOFLINE_RATIO_MISSING advisory
    r_warn = proj / "runs" / "long_warn"
    res_warn = run_fsm.seal_run(r_warn, command=cmd, est_total_min=25.0, **_base_kw(ev, proj))
    assert res_warn["ok"] is True
    assert [a["code"] for a in res_warn["advisories"]] == ["PROOFLINE_RATIO_MISSING"]
    assert res_warn["advisories"][0]["overridden"] is False
    spec = json.loads((r_warn / "run_spec.sealed.json").read_text(encoding="utf-8"))
    assert spec["est_total_min"] == 25.0

    # 2. Strict long run (>=15m) without proofline_ratio or override is hard-blocked
    r_blk = proj / "runs" / "long_strict_blk"
    res_blk = run_fsm.seal_run(r_blk, command=cmd, est_total_min=25.0, strict=True, **_base_kw(ev, proj))
    assert res_blk["ok"] is False and res_blk["code"] == "STRICT_ADVISORY_BLOCK"
    assert "proofline_ratio is missing" in res_blk["error"]

    # 3. Strict run omitting BOTH proofline_ratio and est_total_min cannot silently bypass the gate
    r_both = proj / "runs" / "strict_both_missing"
    res_both = run_fsm.seal_run(r_both, command=cmd, strict=True, **_base_kw(ev, proj))
    assert res_both["ok"] is False and res_both["code"] == "STRICT_ADVISORY_BLOCK"
    assert "est_total_min=unspecified" in res_both["error"]


def test_short_run_measured_ratio_and_override_pass_strict(tmp_path: Path) -> None:
    proj, ev = _make_project(tmp_path)
    cmd = f"{sys.executable} -c \"print('ok')\""

    # 1. Explicit short run (<15m) passes --strict with zero advisories
    r_short = proj / "runs" / "short_strict_ok"
    res_short = run_fsm.seal_run(r_short, command=cmd, est_total_min=5.0, strict=True, **_base_kw(ev, proj))
    assert res_short["ok"] is True and res_short["advisories"] == []

    # 2. Long run with measured proofline_ratio <= 3.0 passes --strict cleanly
    r_meas = proj / "runs" / "long_measured_ok"
    res_meas = run_fsm.seal_run(
        r_meas, command=cmd, est_total_min=60.0, proofline_ratio=1.75, strict=True, **_base_kw(ev, proj)
    )
    assert res_meas["ok"] is True and res_meas["advisories"] == []

    # 3. Long run missing proofline_ratio passes --strict when explicitly overridden
    r_ov = proj / "runs" / "long_override_ok"
    res_ov = run_fsm.seal_run(
        r_ov,
        command=cmd,
        est_total_min=45.0,
        strict=True,
        overrides=["cpu-only-probe"],
        **_base_kw(ev, proj),
    )
    assert res_ov["ok"] is True
    assert res_ov["advisories"][0]["code"] == "PROOFLINE_RATIO_MISSING"
    assert res_ov["advisories"][0]["overridden"] is True


def test_nan_and_nonpositive_proofline_inputs_rejected(tmp_path: Path) -> None:
    proj, ev = _make_project(tmp_path)
    cmd = f"{sys.executable} -c \"print('ok')\""

    for bad_ratio in (math.nan, math.inf, -1.0, 0.0):
        res = run_fsm.seal_run(
            proj / "runs" / f"bad_r_{abs(hash(str(bad_ratio)))}",
            command=cmd,
            proofline_ratio=bad_ratio,
            strict=True,
            **_base_kw(ev, proj),
        )
        assert res["ok"] is False and res["code"] == "SEAL_INTEGRITY_FAILED"

    for bad_min in (math.nan, math.inf, -5.0):
        res = run_fsm.seal_run(
            proj / "runs" / f"bad_m_{abs(hash(str(bad_min)))}",
            command=cmd,
            est_total_min=bad_min,
            **_base_kw(ev, proj),
        )
        assert res["ok"] is False and res["code"] == "SEAL_INTEGRITY_FAILED"


def test_cli_prints_missing_proofline_advisory_and_blocks_strict(tmp_path: Path) -> None:
    proj, ev = _make_project(tmp_path)
    base_args = [
        sys.executable, "-E", "-s", "-X", "utf8", "-B",
        str(ROOT / "scripts" / "rds_cli.py"), "program", "run",
        "seal",
        str(proj / "runs" / "cli_warn"),
        "--repo-root", str(proj),
        "--proposition", "P-cli",
        "--pass-line", "acc >= 0.9",
        "--falsify-line", "acc < 0.9",
        "--eval-file", str(ev),
        "--command", "echo ok",
        "--est-total-min", "30",
    ]
    r_warn = subprocess.run(base_args, capture_output=True, text=True)
    assert r_warn.returncode == 0, r_warn.stdout + r_warn.stderr
    assert "ADVISORY [PROOFLINE_RATIO_MISSING]" in r_warn.stdout

    strict_args = [*base_args]
    strict_args[10] = str(proj / "runs" / "cli_strict")
    strict_args.append("--strict")
    r_blk = subprocess.run(strict_args, capture_output=True, text=True)
    assert r_blk.returncode != 0
    assert "STRICT_ADVISORY_BLOCK" in r_blk.stdout
