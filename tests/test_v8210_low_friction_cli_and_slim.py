#!/usr/bin/env python3
"""v8.21.0 Obelisk-Style Global PATH CLI & Subtractive Core Slimming tests."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
for sub in (REPO_ROOT, REPO_ROOT / "scripts", REPO_ROOT / "extras" / "ops"):
    if str(sub) not in sys.path:
        sys.path.insert(0, str(sub))

import bootstrap  # noqa: E402
import doctor  # noqa: E402
import rds_cli  # noqa: E402


def test_install_global_cli_shim_windows_and_posix(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """install_global_cli_shim creates portable Windows .cmd and POSIX sh shims and detects PATH presence."""
    bin_win = tmp_path / "win_bin"
    monkeypatch.setenv("PATH", str(bin_win))
    res_w = bootstrap.install_global_cli_shim(
        repo=REPO_ROOT, bin_dir=bin_win, platform_name="nt", python_exe=sys.executable,
    )
    assert res_w["ok"] is True
    assert res_w["on_path"] is True
    shim_w = Path(res_w["shim_path"])
    assert shim_w.name == "rds.cmd" and shim_w.is_file()
    body_w = shim_w.read_text(encoding="utf-8")
    assert "PYTHONDONTWRITEBYTECODE=1" in body_w and "rds_cli.py" in body_w

    # Negative PATH check: bin_posix not on PATH -> on_path=False with actionable hint
    bin_posix = tmp_path / "posix_bin"
    res_p = bootstrap.install_global_cli_shim(
        repo=REPO_ROOT, bin_dir=bin_posix, platform_name="posix", python_exe=sys.executable,
    )
    assert res_p["ok"] is True
    assert res_p["on_path"] is False
    assert str(bin_posix) in res_p["hint"]
    shim_p = Path(res_p["shim_path"])
    assert shim_p.name == "rds" and shim_p.is_file()
    body_p = shim_p.read_text(encoding="utf-8")
    assert body_p.startswith("#!/bin/sh") and "rds_cli.py" in body_p

    # Live execution smoke on host OS
    if os.name == "nt":
        proc = subprocess.run(["cmd", "/c", str(shim_w), "--help"], capture_output=True, text=True, check=False)
    else:
        proc = subprocess.run([str(shim_p), "--help"], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"shim failed: rc={proc.returncode} stderr={proc.stderr!r}"
    assert "Core 6 Verbs" in proc.stdout


def test_rds_ops_grouped_routing_and_negative(capsys: pytest.CaptureFixture[str]) -> None:
    """`rds ops` routes grouped infra/ops subcommands cleanly and rejects unknown ones with exit 2."""
    assert rds_cli.main(["ops", "--help"]) == 0
    out_h = capsys.readouterr().out
    assert "install-cli" in out_h and "resources" in out_h and "doctor" in out_h

    assert rds_cli.main(["ops", "check", "--repo-only"]) == 0
    capsys.readouterr()

    # Negative: unknown ops subcommand must fail cleanly with rc=2
    assert rds_cli.main(["ops", "__nonexistent_ops_cmd__"]) == 2
    assert "unknown subcommand" in capsys.readouterr().err.lower()


def test_doctor_env_reports_global_rds_cli_status(monkeypatch: pytest.MonkeyPatch) -> None:
    """doctor._check_env surfaces global `rds` binary presence and remediation hint when absent."""
    real_which = doctor.shutil.which
    monkeypatch.setattr(doctor.shutil, "which", lambda cmd: None if cmd == "rds" else real_which(cmd))
    st, msg = doctor._check_env(detailed=False)
    assert st == "OK" and "rds=missing(run `rds ops install-cli`)" in msg

    monkeypatch.setattr(doctor.shutil, "which", lambda cmd: "/mock/rds" if cmd == "rds" else real_which(cmd))
    st2, msg2 = doctor._check_env(detailed=False)
    assert st2 == "OK" and "rds=OK" in msg2


def test_v8210_core_slimming_and_layer_placement() -> None:
    """Verify the 3 former near-1,000L monoliths and rds_cli are slimmed and removed proxy_probe stays absent."""
    assert not (REPO_ROOT / "scripts" / "proxy_probe.py").exists()
    assert not (REPO_ROOT / "extras" / "ops" / "proxy_probe.py").exists()
    budgets = {
        "scripts/rds_cli.py": 650,
        "scripts/rds_profile.py": 780,
        "extras/ops/research_hub.py": 880,
        "extras/ops/colab_hub.py": 900,
    }
    for rel, cap in budgets.items():
        n_lines = len((REPO_ROOT / rel).read_text(encoding="utf-8-sig").splitlines())
        assert n_lines <= cap, f"{rel} has {n_lines} lines > v8.21.0 target cap {cap}"
