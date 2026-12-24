"""Zero-token dual positive + negative mutation tests for RDS v9.1.1 context hygiene and decluttering."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _sub in (ROOT / "scripts",):
    if str(_sub) not in sys.path:
        sys.path.insert(0, str(_sub))

import doctor  # noqa: E402

_EXPECTED_HYGIENE_KEYS = {
    "ok",
    "complete",
    "files_scanned",
    "truncated",
    "total_skipped_files",
    "skipped_files",
    "total_excuse_comments",
    "excuse_comments",
    "bloated_rules",
    "orphan_scripts",
    "orphan_scripts_complete",
    "error",
}


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _make_clean_fixture(root: Path) -> None:
    _write(
        root / "AGENTS.md",
        "\n".join(f"{i}. Rule line {i}" for i in range(1, 13)) + "\n",
    )
    _write(
        root / "CLAUDE.md",
        "\n".join(f"- Guideline {i}" for i in range(1, 21)) + "\n",
    )
    _write(
        root / "skills" / "demo" / "SKILL.md",
        "\n".join(f"- Skill step {i}" for i in range(1, 16)) + "\n",
    )
    _write(
        root / "src" / "model.py",
        "\n".join(
            [
                '"""Docstring mentioning TODO: hack workaround and temporary quick fix."""',
                "import used_helper  # noqa: F401",
                "",
                "# forward + backward pass",
                "# workaround: https://example.org/issues/42",
                "# see arXiv:2612.01234 for temporary schedule justification",
                "# compat: PR #507",
                "# workaround: GH-42",
                "# hack: obelisk:sess-1",
                "# keep for Eq.(3) normalization",
                "# FIXME: ADR-0012 tracks removal",
                "# pylint: disable=fixme",
                "# ruff: noqa: TD002",
                'MSG = "TODO: hack workaround compat keep for now"',
                "def step(x):",
                "    return used_helper.scale(x)",
            ]
        )
        + "\n",
    )
    _write(
        root / "web" / "app.ts",
        "\n".join(
            [
                'const msg = "// TODO: hack workaround";',
                "const tpl = `/* FIXME temporary */`;",
                "// workaround: https://example.org/ts-42",
                "/* compat: PR #507 */",
                "/*",
                " * License: https://example.org/mit",
                " * TODO: remove after migration (https://example.org/block-anchor)",
                " */",
                "export const ok = true;",
            ]
        )
        + "\n",
    )
    _write(
        root / "tools" / "run.sh",
        "\n".join(
            [
                "#!/usr/bin/env bash",
                'echo "# TODO: hack workaround"',
                "echo foo#workaround",
                "# workaround: https://example.org/sh-9",
                "python scripts/sh_called_helper.py",
                "python scripts/mytool.py",
                "exit 0",
            ]
        )
        + "\n",
    )
    _write(root / "scripts" / "used_helper.py", "def scale(x):\n    return x * 2\n")
    _write(root / "scripts" / "sh_called_helper.py", "print('ok')\n")
    _write(root / "scripts" / "MyTool.py", "print('case-variant')\n")
    _write(root / "scripts" / "doctor.py", "# exempt entry script\n")


def test_context_hygiene_positive_clean_fixture(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _make_clean_fixture(tmp_path)
    rep = doctor.scan_context_hygiene(tmp_path)
    assert set(rep.keys()) == _EXPECTED_HYGIENE_KEYS
    assert rep["ok"] is True
    assert rep["complete"] is True
    assert rep["truncated"] is False
    assert rep["error"] is None
    assert rep["files_scanned"] >= 9
    assert rep["total_skipped_files"] == 0
    assert rep["skipped_files"] == []
    assert rep["total_excuse_comments"] == 0
    assert rep["excuse_comments"] == []
    assert rep["bloated_rules"] == []
    assert rep["orphan_scripts"] == []
    assert rep["orphan_scripts_complete"] is True

    rc = doctor.main(["--hygiene", "--project", str(tmp_path), "--strict", "--json"])
    assert rc == 0
    cli_rep = json.loads(capsys.readouterr().out)
    assert set(cli_rep.keys()) == _EXPECTED_HYGIENE_KEYS
    assert cli_rep["ok"] is True
    assert cli_rep["complete"] is True
    assert cli_rep["total_excuse_comments"] == 0
    assert cli_rep["bloated_rules"] == []
    assert cli_rep["orphan_scripts"] == []

    retro_rows = dict((k, (s, d)) for k, s, d in doctor.run_project_retro(tmp_path))
    assert "hygiene" in retro_rows
    assert retro_rows["hygiene"][0] == "OK"


def test_context_hygiene_negative_mutations_and_strict_exit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    _make_clean_fixture(tmp_path)

    # Mutate .py with unanchored excuse comments and delimiter/pragma bypass attempts
    _write(
        tmp_path / "src" / "bad.py",
        "\n".join(
            [
                "x = 1",
                "# workaround for broken caller",
                "y = 2",
                "# TODO fix later",
                "z = 3",
                "# keep for compat",
                "#123 TODO: workaround",
                "# TODO: hack # noqa: E501",
            ]
        )
        + "\n",
    )
    # Mutate .ts with line comment, single-line block, and multi-line block (exact inner line check)
    _write(
        tmp_path / "web" / "bad.ts",
        "\n".join(
            [
                "export const a = 1;",
                "// workaround for broken caller",
                "export const b = 2;",
                "/* TODO fix later */",
                "/*",
                " * License: https://example.org/mit",
                " * FIXME: unanchored inner block line",
                " */",
            ]
        )
        + "\n",
    )
    _write(
        tmp_path / "tools" / "bad.sh",
        "\n".join(
            [
                "#!/usr/bin/env bash",
                "set -euo pipefail",
                "# keep for compat",
                "echo ok",
                "echo done # TODO fix later",
            ]
        )
        + "\n",
    )
    # Ignored tests/ directory must not trigger excuse comments or rescue orphan scripts
    _write(
        tmp_path / "tests" / "test_ignored.py",
        "import dead_helper\n# TODO hack workaround\n",
    )
    # Bloated rule files (>60L AGENTS.md, >60L SKILL.md, >80L CLAUDE.md)
    _write(tmp_path / "AGENTS.md", "\n".join(f"rule {i}" for i in range(65)) + "\n")
    _write(tmp_path / "skills" / "demo" / "SKILL.md", "\n".join(f"line {i}" for i in range(65)) + "\n")
    _write(tmp_path / "CLAUDE.md", "\n".join(f"note {i}" for i in range(85)) + "\n")
    # Zero-caller script under scripts/
    _write(tmp_path / "scripts" / "dead_helper.py", "def unused():\n    return 0\n")

    rep = doctor.scan_context_hygiene(tmp_path)
    assert rep["ok"] is False
    assert rep["complete"] is True
    assert rep["total_excuse_comments"] == 10

    found_locs = {(e["file"], e["line"]) for e in rep["excuse_comments"]}
    expected_locs = {
        ("src/bad.py", 2),
        ("src/bad.py", 4),
        ("src/bad.py", 6),
        ("src/bad.py", 7),
        ("src/bad.py", 8),
        ("web/bad.ts", 2),
        ("web/bad.ts", 4),
        ("web/bad.ts", 7),
        ("tools/bad.sh", 3),
        ("tools/bad.sh", 5),
    }
    assert found_locs == expected_locs

    bloated_by_file = {b["file"]: (b["lines"], b["cap"]) for b in rep["bloated_rules"]}
    assert bloated_by_file == {
        "AGENTS.md": (65, 60),
        "CLAUDE.md": (85, 80),
        "skills/demo/SKILL.md": (65, 60),
    }
    assert rep["orphan_scripts"] == ["scripts/dead_helper.py"]
    assert rep["orphan_scripts_complete"] is True

    # Advisory default exits 0; --strict exits 1
    assert doctor.main(["--hygiene", "--project", str(tmp_path)]) == 0
    advisory_out = capsys.readouterr().out
    assert "HYGIENE [WARN]" in advisory_out
    assert "src/bad.py:2" in advisory_out
    assert "scripts/dead_helper.py" in advisory_out

    assert doctor.main(["--hygiene", "--project", str(tmp_path), "--strict"]) == 1
    capsys.readouterr()

    # Retro row reports WARN with concrete pointers
    retro_rows = dict((k, (s, d)) for k, s, d in doctor.run_project_retro(tmp_path))
    assert retro_rows["hygiene"][0] == "WARN"
    assert "excuse_comments=10" in retro_rows["hygiene"][1]
    assert "bloated_rules=3" in retro_rows["hygiene"][1]
    assert "orphans=1" in retro_rows["hygiene"][1]


def test_context_hygiene_edge_cases_and_incomplete_strict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    missing = tmp_path / "does_not_exist"
    rep = doctor.scan_context_hygiene(missing)
    assert set(rep.keys()) == _EXPECTED_HYGIENE_KEYS
    assert rep["ok"] is False
    assert rep["complete"] is False
    assert isinstance(rep["error"], str) and rep["error"]
    assert doctor.main(["--hygiene", "--project", str(missing)]) == 1
    capsys.readouterr()

    _make_clean_fixture(tmp_path)
    _write(tmp_path / "scripts" / "dead_helper.py", "def unused():\n    return 0\n")

    # Truncated scan suppresses unverified orphan false positives and marks complete=False
    trunc = doctor.scan_context_hygiene(tmp_path, max_files=2)
    assert set(trunc.keys()) == _EXPECTED_HYGIENE_KEYS
    assert trunc["truncated"] is True
    assert trunc["complete"] is False
    assert trunc["files_scanned"] == 2
    assert trunc["orphan_scripts"] == []
    assert trunc["orphan_scripts_complete"] is False

    # Oversize files are recorded in skipped_files (not counted in files_scanned) and fail closed under --strict
    _write(tmp_path / "src" / "huge.py", "x = '" + ("a" * 200) + "'\n")
    monkeypatch.setattr(doctor, "_HYGIENE_MAX_BYTES", 100)
    ov = doctor.scan_context_hygiene(tmp_path)
    assert ov["complete"] is False
    assert ov["total_skipped_files"] >= 1
    assert any(s["file"] == "src/huge.py" and s["reason"] == "oversize" for s in ov["skipped_files"])
    assert doctor.main(["--hygiene", "--project", str(tmp_path), "--strict"]) == 1
    capsys.readouterr()
    retro_rows = dict((k, (s, d)) for k, s, d in doctor.run_project_retro(tmp_path))
    assert retro_rows["hygiene"][0] == "WARN"
    assert "incomplete(" in retro_rows["hygiene"][1]

    # Retro propagates scan_context_hygiene error message when present
    monkeypatch.setattr(
        doctor,
        "scan_context_hygiene",
        lambda _p: doctor._hygiene_result(ok=False, error="simulated io error"),
    )
    err_retro = dict((k, (s, d)) for k, s, d in doctor.run_project_retro(tmp_path))
    assert err_retro["hygiene"][0] == "WARN"
    assert "simulated io error" in err_retro["hygiene"][1]


def test_live_rds_repo_hygiene_and_v911_contracts() -> None:
    rep = doctor.scan_context_hygiene(ROOT)
    assert set(rep.keys()) == _EXPECTED_HYGIENE_KEYS
    assert rep["truncated"] is False
    assert rep["complete"] is True
    assert rep["total_skipped_files"] == 0
    assert rep["bloated_rules"] == []
    assert rep["orphan_scripts"] == []
    assert rep["orphan_scripts_complete"] is True
    assert rep["total_excuse_comments"] == len(rep["excuse_comments"])

    non_frozen_excuses = [
        e for e in rep["excuse_comments"]
        if e["file"].startswith("scripts/") or e["file"].startswith("skills/research-gate/scripts/")
    ]
    assert non_frozen_excuses == [], f"Unexpected unanchored excuse comments in non-frozen scripts: {non_frozen_excuses}"

    # Direct scans on non-frozen script trees guarantee 0 excuse comments independent of any frozen skill
    for sub in ("scripts", "skills/research-gate/scripts"):
        sub_rep = doctor.scan_context_hygiene(ROOT / sub)
        assert sub_rep["ok"] is True, f"Hygiene failure in {sub}: {sub_rep}"
        assert sub_rep["complete"] is True
        assert sub_rep["total_excuse_comments"] == 0

    # Budget & version parity invariants for v9.1.1+
    assert len((ROOT / "scripts" / "doctor.py").read_text(encoding="utf-8-sig").splitlines()) <= 500
    assert len((ROOT / "AGENTS.md").read_text(encoding="utf-8-sig").splitlines()) <= 60

    m_py = re.search(r'^version\s*=\s*"(\d+\.\d+\.\d+)"', (ROOT / "pyproject.toml").read_text(encoding="utf-8"), re.M)
    m_mcp = re.search(
        r'SERVER_INFO\s*=\s*\{[^}]*"version"\s*:\s*"(\d+\.\d+\.\d+)"',
        (ROOT / "scripts" / "rds_swarm_mcp.py").read_text(encoding="utf-8"),
    )
    assert m_py and m_mcp
    assert m_py.group(1) == m_mcp.group(1)
    assert tuple(int(p) for p in m_py.group(1).split(".")) >= (9, 1, 1)

    # Anti-excuse-comment and generational pruning rules wired into governing docs
    for rel in ("AGENTS.md", "CHARTER.md", "skills/research-gate/references/workflow-evolution-rules.md"):
        txt = (ROOT / rel).read_text(encoding="utf-8-sig")
        assert "rds doctor --hygiene" in txt, f"Missing `rds doctor --hygiene` pointer in {rel}"


def test_v920_minimal_substrate_subtraction() -> None:
    deleted_19 = (
        "scripts/rds_peer.py",
        "scripts/rds_peer_store.py",
        "scripts/rds_peer_mcp.py",
        "scripts/rds_peer_worker.py",
        "extras/ops/pi_flow.py",
        "scripts/rds_repo_audit.py",
        "scripts/rds_repo_pack.py",
        "scripts/rds_repo_pyarg.py",
        "scripts/rds_repo_pyast.py",
        "scripts/rds_repo_pysec.py",
        "scripts/rds_repo_pyunp.py",
        "scripts/rds_repo_scrub.py",
        "scripts/rds_cold_read.py",
        "extras/ops/proxy_probe.py",
        "scripts/rds_eta.py",
        "extras/collab/share.py",
        "scripts/rds_migrate.py",
        "skills/research-gate/scripts/colab_hub.py",
        "skills/research-gate/scripts/command_center.py",
    )
    for rel in deleted_19:
        assert not (ROOT / rel).exists(), f"Deleted v9.2.0 module still present: {rel}"

    assert len((ROOT / "scripts" / "rds_cli.py").read_text(encoding="utf-8-sig").splitlines()) <= 560
    assert len((ROOT / "scripts" / "rds_taste.py").read_text(encoding="utf-8-sig").splitlines()) <= 300

    m_py = re.search(r'^version\s*=\s*"(\d+\.\d+\.\d+)"', (ROOT / "pyproject.toml").read_text(encoding="utf-8"), re.M)
    m_mcp = re.search(
        r'SERVER_INFO\s*=\s*\{[^}]*"version"\s*:\s*"(\d+\.\d+\.\d+)"',
        (ROOT / "scripts" / "rds_swarm_mcp.py").read_text(encoding="utf-8"),
    )
    assert m_py and m_mcp
    assert m_py.group(1) == "9.7.0"
    assert m_mcp.group(1) == "9.7.0"
