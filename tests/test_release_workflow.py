"""Contract tests for the automated GitHub Release workflow (`.github/workflows/release.yml`)."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_release_workflow_guards_and_version_format() -> None:
    wf_path = ROOT / ".github" / "workflows" / "release.yml"
    test_wf_path = ROOT / ".github" / "workflows" / "test.yml"
    assert wf_path.is_file()
    text = wf_path.read_text(encoding="utf-8")
    test_text = test_wf_path.read_text(encoding="utf-8")

    # Matches test.yml workflow name and gates strictly on push-to-main CI success
    assert re.search(r"(?m)^name:\s*test\s*$", test_text)
    assert 'workflows: ["test"]' in text
    assert "workflow_dispatch:" in text
    assert "github.event.workflow_run.conclusion == 'success'" in text
    assert "github.event.workflow_run.event == 'push'" in text
    assert "github.event.workflow_run.head_branch == 'main'" in text

    # Least-privilege write permission, concurrency serialization, idempotency, and semver check
    assert "contents: write" in text
    assert "concurrency:" in text and "cancel-in-progress: false" in text
    assert "gh release view" in text and "git ls-remote --exit-code --tags origin" in text
    assert "--generate-notes" in text

    # Current pyproject.toml version satisfies the workflow's semver pattern
    ver = str(tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]).strip()
    assert re.fullmatch(r"\d+\.\d+\.\d+(?:[.-][0-9A-Za-z.-]+)?", ver), ver
