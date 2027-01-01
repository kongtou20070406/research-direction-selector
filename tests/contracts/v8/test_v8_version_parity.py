"""Single canonical version parity contract replacing 5 duplicated `9.8.2` regex pins."""

from __future__ import annotations

import importlib
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:[.-][0-9A-Za-z.-]+)?$")


def test_pyproject_and_mcp_server_version_parity() -> None:
    pyproject_ver = str(
        tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    ).strip()
    assert SEMVER_RE.fullmatch(pyproject_ver), f"Invalid pyproject semver: {pyproject_ver!r}"

    swarm_iface = importlib.import_module("rds.compute.swarm_iface")
    mcp_ver = str(swarm_iface.SERVER_INFO["version"]).strip()
    assert SEMVER_RE.fullmatch(mcp_ver), f"Invalid MCP SERVER_INFO semver: {mcp_ver!r}"
    assert pyproject_ver == mcp_ver, f"Version mismatch: pyproject={pyproject_ver} vs mcp={mcp_ver}"
