"""Regression and falsification tests for v8.28.2 0-token whole-repository audit (`rds verify --repo`)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import rds_cli  # noqa: E402
import rds_repo_audit  # noqa: E402
import rds_repo_pack  # noqa: E402


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_clean_non_git_repo_passes_and_packs_dossier(tmp_path: Path) -> None:
    _write(tmp_path / "pkg" / "core.py", "def add_numbers(a: int, b: int) -> int:\n    return a + b\n")
    _write(tmp_path / "README.md", "# Demo\nSee [core](pkg/core.py) and `ignored(missing.md)`.\n")
    # Must be pruned/skipped cleanly
    _write(tmp_path / ".venv" / "bad_syntax.py", "def broken(:\n")
    (tmp_path / "blob.bin").write_bytes(b"\x00\x01\x02binary")
    (tmp_path / "huge.txt").write_text("x" * (600 * 1024), encoding="utf-8")

    pack_path = tmp_path / "audit-context.md"
    rep = rds_repo_audit.run_repo_audit(tmp_path, pack_out=pack_path)
    assert rep["ok"] is True
    assert rep["confirmed"] == []
    assert rep["source_mode"] == "filesystem_walk"
    assert rep["checked_summary"]["files_scanned"] == 2
    assert rep["checked_summary"]["skipped_count"] == 2
    assert any("skipped" in u for u in rep["unchecked"])
    assert pack_path.is_file()
    md = pack_path.read_text(encoding="utf-8")
    assert "# Whole-Repository Audit Context Dossier" in md
    assert "rds ask --pure --model codex/gpt-6.3-astra --context audit-context.md" in md

    # Running a second time with pack inside repo must exclude pack_path itself
    rep2 = rds_repo_audit.run_repo_audit(tmp_path, pack_out=pack_path)
    assert rep2["ok"] is True
    assert rep2["checked_summary"]["files_scanned"] == 2


def test_syntax_error_and_line_caps(tmp_path: Path) -> None:
    _write(tmp_path / "bad.py", "def oops(:\n    pass\n")
    _write(tmp_path / "bloat.py", "\n".join(f"x_{i} = {i}" for i in range(65)) + "\n")
    _write(tmp_path / "huge.py", "\n".join(f"y_{i} = {i}" for i in range(110)) + "\n")
    _write(tmp_path / "tests" / "test_big.py", "\n".join(f"z_{i} = {i}" for i in range(130)) + "\n")

    rep = rds_repo_audit.run_repo_audit(tmp_path, soft_lines=50, max_lines=100)
    assert rep["ok"] is False
    c_pairs = {(d["code"], d["path"]) for d in rep["confirmed"]}
    s_pairs = {(s["code"], s["path"]) for s in rep["suspicions"]}
    assert ("PYTHON-SYNTAX-ERROR", "bad.py") in c_pairs
    assert ("FILE-OVER-MAX-LINES", "huge.py") in c_pairs
    assert ("FILE-OVER-MAX-LINES", "tests/test_big.py") not in c_pairs
    assert ("FILE-BLOAT-HOTSPOT", "bloat.py") in s_pairs


def test_unused_argparse_flag_positive_and_negative_controls(tmp_path: Path) -> None:
    _write(
        tmp_path / "cli_bug.py",
        """import argparse
def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--used", default="a")
    ap.add_argument("--owner", default="")
    ap.add_argument("--cascade", action="store_true")
    ap.add_argument("--legacy-opt", default=None, help="Accepted for legacy compatibility.")
    args = ap.parse_args(argv)
    return args.used
""",
    )
    _write(
        tmp_path / "cli_forwarded.py",
        """import argparse
def _run(ns):
    return ns.owner
def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--owner", default="")
    args = ap.parse_args(argv)
    return _run(args)
""",
    )
    _write(
        tmp_path / "cli_returns.py",
        """import argparse
def parse_cli(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--alpha", type=float, default=1.0)
    args = ap.parse_args(argv)
    return args
""",
    )

    rep = rds_repo_audit.run_repo_audit(tmp_path)
    unused = [(d["path"], d["message"]) for d in rep["confirmed"] if d["code"] == "UNUSED-ARGPARSE-FLAG"]
    assert len(unused) == 2
    assert all(p == "cli_bug.py" for p, _ in unused)
    joined = " ".join(m for _, m in unused)
    assert "`owner`" in joined and "`cascade`" in joined
    assert "legacy_opt" not in joined


def test_scientific_gate_antipatterns_positive_and_fixed_negative(tmp_path: Path) -> None:
    _write(
        tmp_path / "buggy_guard.py",
        """def check_causal_blindness(fn, a):
    y = fn(a)
    loss = y[:, :2].sum()
    loss.backward()
    return a.grad

def check_parity(yr, yc):
    if yr.requires_grad and yc.requires_grad:
        return True
    return True
""",
    )
    _write(
        tmp_path / "fixed_guard.py",
        """def check_causal_blindness(fn, a, torch):
    y = fn(a)
    w = torch.randn_like(y)
    (y * w).sum().backward()
    return a.grad

def check_parity(yr, yc):
    if yr.requires_grad != yc.requires_grad:
        raise AssertionError("detached")
    elif yr.requires_grad and yc.requires_grad:
        return True
    return False
""",
    )

    rep = rds_repo_audit.run_repo_audit(tmp_path)
    s_pairs = {(s["code"], s["path"]) for s in rep["suspicions"]}
    assert ("CAUSAL-UNWEIGHTED-SUM", "buggy_guard.py") in s_pairs
    assert ("PARITY-SILENT-DETACH-SKIP", "buggy_guard.py") in s_pairs
    assert ("CAUSAL-UNWEIGHTED-SUM", "fixed_guard.py") not in s_pairs
    assert ("PARITY-SILENT-DETACH-SKIP", "fixed_guard.py") not in s_pairs


def test_swallowed_except_and_structural_duplicate_helper(tmp_path: Path) -> None:
    helper = """def compute_metric_delta(xs, ys):
    total = 0.0
    for x, y in zip(xs, ys):
        diff = float(x) - float(y)
        if diff > 0:
            total += diff * diff
    return total / max(1, len(xs))
"""
    _write(
        tmp_path / "mod_a.py",
        helper
        + """
def build_brief(repo_root):
    items = [str(repo_root), "a", "b"]
    out = []
    for it in items:
        if it:
            out.append(it.upper())
    return "\\n".join(out)

def fragile():
    try:
        return 1 / 0
    except Exception:
        pass
    try:
        return int("x")
    except ValueError:
        pass
""",
    )
    _write(
        tmp_path / "mod_b.py",
        helper
        + """
def build_brief(paper_dir, section, strict=False):
    cfg = {"dir": paper_dir, "sec": section, "strict": strict}
    if strict:
        return sorted(cfg.keys())
    return list(cfg.values())
""",
    )
    # Frozen experiment snapshot copies must not spam DUPLICATE-HELPER
    _write(tmp_path / "experiments" / "run1" / "snap.py", helper)
    _write(tmp_path / "experiments" / "run2" / "snap.py", helper)

    rep = rds_repo_audit.run_repo_audit(tmp_path)
    swallowed = [s for s in rep["suspicions"] if s["code"] == "SWALLOWED-EXCEPT"]
    assert len(swallowed) == 1
    assert swallowed[0]["path"] == "mod_a.py"

    dups = [s for s in rep["suspicions"] if s["code"] == "DUPLICATE-HELPER"]
    assert len(dups) == 1
    assert "compute_metric_delta" in dups[0]["message"]
    assert "build_brief" not in dups[0]["message"]


def test_secret_home_path_strict_public_and_pack_scrubbing(tmp_path: Path) -> None:
    fake_tok = "sk-" + "A1B2C3D4E5F6G7H8I9J0K1L2"
    fake_win = "C:\\U" + "sers\\alice\\proj\\run.py"
    fake_mac = "/U" + "sers/alice/proj/run.py"
    _write(tmp_path / "cfg.py", f'API = "{fake_tok}"\nWIN = r"{fake_win}"\nMAC = "{fake_mac}"\n')

    pack_path = tmp_path / "dossier.md"
    rep_default = rds_repo_audit.run_repo_audit(tmp_path, pack_out=pack_path, strict_public=False)
    assert rep_default["ok"] is False
    assert {d["code"] for d in rep_default["confirmed"]} == {"SECRET-TOKEN-LEAK"}
    assert any(s["code"] == "LOCAL-HOME-PATH" for s in rep_default["suspicions"])

    md = pack_path.read_text(encoding="utf-8")
    assert fake_tok not in md
    assert "alice" not in md
    assert "<REDACTED_SECRET>" in md
    assert "<REDACTED_HOME>/proj" in md
    assert "<REDACTED_HOME>/\\" not in md
    assert rep_default["pack"]["redacted_count"] >= 3

    rep_strict = rds_repo_audit.run_repo_audit(tmp_path, strict_public=True)
    assert {"SECRET-TOKEN-LEAK", "LOCAL-HOME-PATH"} <= {d["code"] for d in rep_strict["confirmed"]}


def test_markdown_links_active_vs_artifacts_and_fences(tmp_path: Path) -> None:
    _write(tmp_path / "real.md", "# ok\n")
    _write(
        tmp_path / "README.md",
        """# Doc
Valid [ok](real.md) and external [web](https://example.com) and anchor [sec](#top).
Broken [spec](missing_spec.md) and artifact [weights](runs/model.pt).
Inline code `[skip](nope1.md)` must be ignored.
```markdown
[fenced](nope2.md)
```
""",
    )
    _write(tmp_path / "backups" / "old.md", "Old [prev](gone.md)\n")
    _write(tmp_path / "NOTICE.md", "Upstream [gov](GOVERNANCE.md)\n")

    rep = rds_repo_audit.run_repo_audit(tmp_path)
    broken = [d for d in rep["confirmed"] if d["code"] == "BROKEN-DOC-LINK"]
    stale = [s for s in rep["suspicions"] if s["code"] == "STALE-ARTIFACT-OR-ARCHIVE-LINK"]
    assert len(broken) == 1
    assert "missing_spec.md" in broken[0]["message"]
    assert len(stale) == 2
    assert any("model.pt" in s["message"] for s in stale)
    assert any("gone.md" in s["message"] for s in stale)


def test_git_untracked_detected_and_gitignored_excluded(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=str(tmp_path), check=True)
    _write(tmp_path / ".gitignore", "ignored_dir/\n")
    _write(tmp_path / "clean.py", "def ok():\n    return 1\n")
    subprocess.run(["git", "add", ".gitignore", "clean.py"], cwd=str(tmp_path), check=True)
    subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=t@example.com", "commit", "-q", "-m", "init"],
        cwd=str(tmp_path),
        check=True,
    )
    _write(tmp_path / "untracked_bad.py", "def broken(:\n")
    _write(tmp_path / "ignored_dir" / "bad.py", "def ignored_broken(:\n")

    rep = rds_repo_audit.run_repo_audit(tmp_path)
    assert rep["source_mode"] == "git_ls_files"
    assert rep["ok"] is False
    bad_paths = {d["path"] for d in rep["confirmed"] if d["code"] == "PYTHON-SYNTAX-ERROR"}
    assert bad_paths == {"untracked_bad.py"}


def test_optin_invariants_execution(tmp_path: Path) -> None:
    _write(tmp_path / "pkg.py", "VAL = 1\n")
    inv_test = _write(tmp_path / "tests" / "test_demo_invariant.py", "def test_inv():\n    assert 1 + 1 == 2\n")

    rep_off = rds_repo_audit.run_repo_audit(tmp_path, run_invariants=False)
    assert rep_off["checked_summary"]["invariants_executed"] == []
    assert any("--run-invariants" in u for u in rep_off["unchecked"])

    rep_pass = rds_repo_audit.run_repo_audit(tmp_path, run_invariants=True)
    assert rep_pass["ok"] is True
    assert len(rep_pass["checked_summary"]["invariants_executed"]) == 1
    assert rep_pass["checked_summary"]["invariants_executed"][0]["rc"] == 0

    inv_test.write_text("def test_inv():\n    assert 1 == 2\n", encoding="utf-8")
    rep_fail = rds_repo_audit.run_repo_audit(tmp_path, run_invariants=True)
    assert rep_fail["ok"] is False
    assert any(d["code"] == "INVARIANT-TEST-FAILED" for d in rep_fail["confirmed"])


def test_rds_cli_verify_repo_contract_and_guards(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _write(tmp_path / "ok.py", "def fn(x):\n    return x + 1\n")
    rc = rds_cli.main(["verify", "--repo", str(tmp_path), "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert "checked_summary" in payload and "unchecked" in payload

    # Guard: --pack without --repo fails with exit 2
    assert rds_cli.main(["verify", "--pack", str(tmp_path / "a.md")]) == 2
    capsys.readouterr()

    # Guard: --repo combined with --stage fails with exit 2
    assert rds_cli.main(["verify", "--repo", str(tmp_path), "--stage", "language"]) == 2
    capsys.readouterr()

    # Missing repo dir fails with exit 1
    assert rds_cli.main(["verify", "--repo", str(tmp_path / "does_not_exist"), "--json"]) == 1
    err_payload = json.loads(capsys.readouterr().out)
    assert err_payload["ok"] is False


def test_charter_line_caps_and_zero_fp_on_fixed_torch_guard() -> None:
    assert len((SCRIPTS_DIR / "rds_repo_audit.py").read_text(encoding="utf-8").splitlines()) <= 450
    assert len((SCRIPTS_DIR / "rds_repo_pack.py").read_text(encoding="utf-8").splitlines()) <= 200
    assert len((SCRIPTS_DIR / "rds_cli.py").read_text(encoding="utf-8").splitlines()) <= 650

    tg_path = REPO_ROOT / "skills" / "research-gate" / "scripts" / "torch_guard.py"
    c, s, _, _ = rds_repo_audit._scan_python_ast(
        "skills/research-gate/scripts/torch_guard.py",
        tg_path.read_text(encoding="utf-8"),
        is_test=False, soft_lines=600, max_lines=1000, repo_stems=set(),
    )
    assert c == []
    assert not any(x["code"] in ("PARITY-SILENT-DETACH-SKIP", "CAUSAL-UNWEIGHTED-SUM") for x in s)
