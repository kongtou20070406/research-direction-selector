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
import rds_repo_scrub  # noqa: E402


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

    # Missing repo dir -> exit 2 (usage error, not repo defect)
    assert rds_cli.main(["verify", "--repo", str(tmp_path / "does_not_exist"), "--json"]) == 2
    err_payload = json.loads(capsys.readouterr().out)
    assert err_payload["ok"] is False and "usage_error" in err_payload

    # Empty --since= must still be rejected as conflicting with --repo
    assert rds_cli.main(["verify", "--repo", str(tmp_path), "--since="]) == 2
    capsys.readouterr()

    # Duplicate --repo or --pack must fail with exit 2
    assert rds_cli.main(["verify", "--repo", str(tmp_path), "--repo", str(tmp_path)]) == 2
    capsys.readouterr()
    assert rds_cli.main(["verify", "--repo", str(tmp_path), "--pack", str(tmp_path / "a.md"), "--pack", str(tmp_path / "b.md")]) == 2
    capsys.readouterr()

    # --pack pointing to an existing directory must fail cleanly with exit 2
    assert rds_cli.main(["verify", "--repo", str(tmp_path), "--pack", str(tmp_path)]) == 2
    capsys.readouterr()


def test_p0_v2_stream_concat_bearer_and_dir_link_dotdot_escape(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # P0-A: separate stdout/stderr scrubbing prevents `ok` + `sk-...` boundary bypass
    tok_stream = "sk-" + "Q" * 25
    repo_inv = tmp_path / "inv_repo"
    _write(repo_inv / "scripts" / "check_routes.py", "raise SystemExit(1)\n")

    def _fake_run(*_a, **_kw):
        return subprocess.CompletedProcess(["py"], 1, stdout="ok", stderr=tok_stream)

    monkeypatch.setattr(subprocess, "run", _fake_run)
    pack_inv = tmp_path / "inv_pack.md"
    rep_inv = rds_repo_audit.run_repo_audit(repo_inv, run_invariants=True, pack_out=pack_inv)
    assert rep_inv["ok"] is False
    assert tok_stream not in json.dumps(rep_inv)
    assert tok_stream not in pack_inv.read_text(encoding="utf-8")
    monkeypatch.undo()

    # P0-B: case-insensitive Bearer + RFC 6750 charset (+ / ~ =) next to syntax error
    bearer_lo = "Q" * 32
    bearer_rfc = "Ab+Cd/Ef~Gh=1234567890123456"
    repo_b = tmp_path / "bearer_repo"
    _write(repo_b / "auth.py", f"# Authorization: bearer {bearer_lo}\n# Bearer {bearer_rfc}\ndef broken(:\n    pass\n")
    pack_b = tmp_path / "bearer_pack.md"
    rep_b = rds_repo_audit.run_repo_audit(repo_b, pack_out=pack_b)
    assert any(d["code"] == "SECRET-TOKEN-LEAK" for d in rep_b["confirmed"])
    md_b = pack_b.read_text(encoding="utf-8")
    assert bearer_lo not in md_b and bearer_rfc not in md_b and "<REDACTED_SECRET>" in md_b

    # P0-C: real directory link/junction + `..` traversal must not overwrite outside sentinel
    r_dir = tmp_path / "R"
    s_dir = tmp_path / "S"
    (s_dir / "sub").mkdir(parents=True)
    sentinel = _write(s_dir / "sentinel.md", "KEEP_INTACT")
    _write(r_dir / "app.py", "X = 1\n")
    link_dir = r_dir / "link_to_sub"
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link_dir), str(s_dir / "sub")], check=True, capture_output=True)
    else:
        os.symlink(s_dir / "sub", link_dir, target_is_directory=True)
    escape_pack = link_dir / ".." / "sentinel.md"
    rep_esc = rds_repo_audit.run_repo_audit(r_dir, pack_out=escape_pack)
    assert rep_esc["ok"] is False and "usage_error" in rep_esc
    assert sentinel.read_text(encoding="utf-8") == "KEEP_INTACT"


def test_p1_v2_pytest_real_fail_idna_codec_multi_token_annassign_and_utf8_escape(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # P1-5: real pytest failure containing "No module named pytest" MUST be Confirmed, never PASS
    repo_p = tmp_path / "pytest_repo"
    _write(repo_p / "tests" / "test_real_invariant.py", 'def test_demo():\n    assert False, "No module named pytest"\n')
    rep_p = rds_repo_audit.run_repo_audit(repo_p, run_invariants=True)
    assert rep_p["ok"] is False
    assert any(d["code"] == "INVARIANT-TEST-FAILED" for d in rep_p["confirmed"])
    assert rep_p["checked_summary"]["invariants_executed"][0]["rc"] == 1

    # P1-1 / P1-2 / P1-3 / P1-4 / CLI scrubbing
    repo_m = tmp_path / "mix_repo"
    real_tok = "sk-" + "Q9" * 15
    _write(repo_m / "tests" / "config.py", f'A = "{"sk-dummy" + "0"*20}"; B = "{real_tok}"\n')
    (repo_m / ("blob_" + real_tok + ".bin")).write_bytes(b"\x00\x01binary")
    _write(repo_m / "idna_file.py", "# coding: idna\nx = 1\n")
    _write(repo_m / "docs" / "idx.md", "[unc](%2f%2fserver/share)\n[nul](foo%00bar.md)\n")
    _write(
        repo_m / "cli_ann.py",
        """import argparse
def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--used", default="a")
    ap.add_argument("--write-only", default="b")
    args = ap.parse_args(argv)
    ns: argparse.Namespace = args
    ns.write_only = "mutated"
    return ns.used
""",
    )
    rep_m = rds_repo_audit.run_repo_audit(repo_m)
    sec_paths = {d["path"] for d in rep_m["confirmed"] if d["code"] == "SECRET-TOKEN-LEAK"}
    assert "tests/config.py" in sec_paths
    assert any(p.startswith("<REDACTED_SECRET_PATH#") for p in sec_paths)
    assert real_tok not in json.dumps(rep_m)
    unused_msgs = [d["message"] for d in rep_m["confirmed"] if d["code"] == "UNUSED-ARGPARSE-FLAG"]
    assert len(unused_msgs) == 1 and "`write_only`" in unused_msgs[0]
    assert len([d for d in rep_m["confirmed"] if d["code"] == "BROKEN-DOC-LINK"]) == 2
    assert real_tok not in rds_repo_audit.format_report_text(rep_m)

    # P1-7: injective collision-free UTF-8 escaping (surrogate vs literal backslash)
    s1 = rds_repo_pack.safe_rel_key("caf\udce9.py")
    s2 = rds_repo_pack.safe_rel_key("caf\udcfa.py")
    s_lit = rds_repo_pack.safe_rel_key(r"caf\xe9.py")
    ext = rds_repo_pack.safe_rel_key(".\udcff")
    assert len({s1, s2, s_lit}) == 3 and s1.encode("utf-8") and ext.encode("utf-8")


def test_v3_repo_alias_escape_md_scrub_before_trunc_json_scrub_bearer15_dict_and_pytest_attrib(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    # P0-1: repo root alias A -> R, R/reports -> S; --repo A --pack A/reports/audit.md must reject with exit 2
    r_dir, s_dir = tmp_path / "R", tmp_path / "S"
    r_dir.mkdir(); s_dir.mkdir()
    _write(r_dir / "ok.py", "X = 1\n")
    sentinel = _write(s_dir / "audit.md", "OUTSIDE_SENTINEL")
    a_alias = tmp_path / "A_alias"
    reports_link = r_dir / "reports"
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(a_alias), str(r_dir)], check=True, capture_output=True)
        subprocess.run(["cmd", "/c", "mklink", "/J", str(reports_link), str(s_dir)], check=True, capture_output=True)
    else:
        os.symlink(r_dir, a_alias, target_is_directory=True)
        os.symlink(s_dir, reports_link, target_is_directory=True)
    assert rds_cli.main(["verify", "--repo", str(a_alias), "--pack", str(a_alias / "reports" / "audit.md")]) == 2
    capsys.readouterr()
    assert sentinel.read_text(encoding="utf-8") == "OUTSIDE_SENTINEL"
    # Valid pack inside aliased repo A itself must still succeed
    ok_pack = a_alias / "clean_audit.md"
    assert rds_cli.main(["verify", "--repo", str(a_alias), "--pack", str(ok_pack)]) == 0
    capsys.readouterr()
    assert ok_pack.is_file()

    # P0-2 + P1-1 + P1-3 + P1-5 + Win drive link:
    repo = tmp_path / "sec_repo"
    tok_md = "sk-" + "Q" * 25
    rfc_bearer = "mF_9.B5f-4.1JqM"
    _write(repo / "README.md", f"[bad](//{'a'*64}/{tok_md})\n[win](C:/Windows/System32/cmd.exe)\nBearer authentication docs.\n")
    _write(repo / "short_b.py", f"# Authorization: Bearer {rfc_bearer}\ndef bad(:\n    pass\n")
    (repo / ("bin_" + tok_md + ".bin")).write_bytes(b"\x00\x01")
    _write(
        repo / "cli_dict.py",
        """import argparse
def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--width", type=int, default=8)
    args = ap.parse_args(argv)
    return args.__dict__["width"]
""",
    )
    pack_p = tmp_path / "sec_dossier.md"
    rc = rds_cli.main(["verify", "--repo", str(repo), "--pack", str(pack_p), "--json"])
    assert rc == 1
    json_out = capsys.readouterr().out
    assert tok_md not in json_out and rfc_bearer not in json_out
    md_text = pack_p.read_text(encoding="utf-8")
    assert tok_md not in md_text and tok_md[:10] not in md_text
    assert rfc_bearer not in md_text
    rep_obj = json.loads(json_out)
    assert not any(d["code"] == "UNUSED-ARGPARSE-FLAG" for d in rep_obj["confirmed"])
    assert any("C:/Windows" in d["message"] for d in rep_obj["confirmed"] if d["code"] == "BROKEN-DOC-LINK")

    # P1-6: pytest failure attribution must pick test_b_invariant.py even when message mentions test_a_invariant.py
    repo_inv = tmp_path / "inv_attrib"
    _write(repo_inv / "tests" / "test_a_invariant.py", "def test_a():\n    assert True\n")
    _write(repo_inv / "tests" / "test_b_invariant.py", 'def test_b():\n    print("FAILED tests/test_a_invariant.py::test_a")\n    assert False, "see test_a_invariant.py"\n')
    rep_attr = rds_repo_audit.run_repo_audit(repo_inv, run_invariants=True)
    inv_hits = [d for d in rep_attr["confirmed"] if d["code"] == "INVARIANT-TEST-FAILED"]
    assert len(inv_hits) == 1 and inv_hits[0]["path"] == "tests/test_b_invariant.py"


def test_v4_cross_alias_pack_url_encoded_snippet_json_collision_auth_header_dynamic_dest_and_surrogates(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    # P0-1: cross-alias (--repo R --pack A/reports/audit.md and --repo A --pack B/reports/audit.md) + ancestor alias
    r_dir, s_dir = tmp_path / "R", tmp_path / "S"
    (r_dir / "project").mkdir(parents=True); s_dir.mkdir()
    _write(r_dir / "ok.py", "X = 1\n")
    _write(r_dir / "project" / "app.py", "Y = 2\n")
    sentinel = _write(s_dir / "audit.md", "KEEP_SENTINEL")
    a_alias, b_alias, reports_link = tmp_path / "A", tmp_path / "B", r_dir / "reports"
    if os.name == "nt":
        for lk, tgt in ((a_alias, r_dir), (b_alias, r_dir), (reports_link, s_dir)):
            subprocess.run(["cmd", "/c", "mklink", "/J", str(lk), str(tgt)], check=True, capture_output=True)
    else:
        for lk, tgt in ((a_alias, r_dir), (b_alias, r_dir), (reports_link, s_dir)):
            os.symlink(tgt, lk, target_is_directory=True)
    assert rds_cli.main(["verify", "--repo", str(r_dir), "--pack", str(a_alias / "reports" / "audit.md")]) == 2
    capsys.readouterr()
    assert rds_cli.main(["verify", "--repo", str(a_alias), "--pack", str(b_alias / "reports" / "audit.md")]) == 2
    capsys.readouterr()
    assert sentinel.read_text(encoding="utf-8") == "KEEP_SENTINEL"
    # Valid pack inside cross-alias, ancestor alias, and explicit outside dir must succeed
    assert rds_cli.main(["verify", "--repo", str(r_dir), "--pack", str(a_alias / "ok_a.md")]) == 0
    capsys.readouterr()
    assert rds_cli.main(["verify", "--repo", str(a_alias / "project"), "--pack", str(a_alias / "project" / "ok_anc.md")]) == 0
    capsys.readouterr()
    assert rds_cli.main(["verify", "--repo", str(r_dir), "--pack", str(s_dir / "explicit_out.md")]) == 0
    capsys.readouterr()

    # P0-2 + P1-2: URL-encoded Bearer%20 and %2Fsk- must never leak in snippet/MD/JSON/text; Authorization header caught; English prose untouched
    repo_e = tmp_path / "enc_repo"
    b_tok = "mF_9.B5f-4.1JqM"
    sk_tok = "sk-" + "Z9" * 13
    alpha_hdr = "AbCdEfGhIjKlMnO"
    _write(repo_e / "README.md", f"[bad1](//docs/Bearer%20{b_tok})\n[bad2](//x%2F{sk_tok})\n")
    _write(repo_e / "hdr.py", f"# Authorization: Bearer {alpha_hdr}\ndef broken(:\n    pass\n")
    pack_e = tmp_path / "enc_dossier.md"
    assert rds_cli.main(["verify", "--repo", str(repo_e), "--pack", str(pack_e), "--json"]) == 1
    out_json = capsys.readouterr().out
    out_md = pack_e.read_text(encoding="utf-8")
    for leak in (b_tok, b_tok[:8], sk_tok, sk_tok[:10], alpha_hdr):
        assert leak not in out_md and leak not in out_json
    prose, n_prose = rds_repo_pack.scrub_text("See Bearer authentication. Also Bearer documentation.")
    assert prose == "See Bearer authentication. Also Bearer documentation." and n_prose == 0

    # P1-1: JSON key scrubbing must preserve colliding secret-named entries
    coll = rds_repo_pack.scrub_json_obj({f"a_{'sk-' + 'A'*24}.py": ["m1"], f"a_{'sk-' + 'B'*24}.py": ["m2"]})
    assert len(coll) == 2 and sorted(coll.values()) == [["m1"], ["m2"]]

    # P1-3: dynamic argparse dest=field must not raise Confirmed UNUSED-ARGPARSE-FLAG
    repo_d = tmp_path / "dyn_dest"
    _write(repo_d / "cli_dyn.py", "import argparse\ndef main(argv=None):\n    ap = argparse.ArgumentParser()\n    field = 'width'\n    ap.add_argument('--cols', dest=field)\n    args = ap.parse_args(argv)\n    return args.width\n")
    rep_d = rds_repo_audit.run_repo_audit(repo_d)
    assert rep_d["ok"] is True and not rep_d["confirmed"]

    # P1-5: local `pytest.py` with `VALUE = 1` cannot spoof rc=0 under `-I` isolated runner
    repo_sh = tmp_path / "shadow_pytest"
    _write(repo_sh / "pytest.py", "VALUE = 1\n")
    _write(repo_sh / "tests" / "test_x_invariant.py", "def test_x():\n    assert False\n")
    rep_sh = rds_repo_audit.run_repo_audit(repo_sh, run_invariants=True)
    assert rep_sh["ok"] is False and any(d["code"] == "INVARIANT-TEST-FAILED" for d in rep_sh["confirmed"])

    # P1-6: full U+D800..U+DFFF surrogate safety + injective safe_rel_key
    for cp in (0xD800, 0xDBFF, 0xDC00, 0xDC80, 0xDFFF):
        assert rds_repo_pack.safe_utf8(chr(cp)).encode("utf-8")
    assert rds_repo_pack.safe_rel_key("a\ud800.py") != rds_repo_pack.safe_rel_key(r"a\ud800.py")


def test_v5_encoded_filename_partial_bearer_dotdot_hardlink_kwargs_error_node_and_probe_classify(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    from urllib.parse import unquote

    # P0-1 & P0-2: URL-encoded filename (`sk%2D...py`) and partial-match encoded Bearer (`AbCd%2F...`) across MD/JSON/text
    tail = "Z9" * 13
    repo = tmp_path / "v5_enc"
    _write(repo / f"sk%2D{tail}.py", "X = 1\n")
    hdr = "Authoriz" + "ation: Bearer "
    _write(repo / "partial.py", f"# {hdr}AbCd%2F{tail}\ndef broken(:\n    pass\n")
    pack_p = repo / "sub dir" / "my audit.md"
    rc = rds_cli.main(["verify", "--repo", str(repo), "--pack", str(pack_p), "--json"])
    assert rc == 1
    out_json = capsys.readouterr().out
    out_md = pack_p.read_text(encoding="utf-8")
    out_txt = rds_repo_audit.format_report_text(rds_repo_audit.run_repo_audit(repo))
    for channel in (out_md, unquote(out_md), out_json, unquote(out_json), out_txt, unquote(out_txt)):
        assert tail not in channel and "sk%2D" not in channel and f"sk-{tail}" not in channel and "AbCd" not in channel
    assert "'sub dir/my audit.md'" in out_md

    # P1-2: nonexistent intermediate + `..` resolving to existing hardlink must be rejected
    repo_hl = tmp_path / "v5_hl"
    readme = _write(repo_hl / "README.md", "KEEP_README")
    hl = repo_hl / "target_hl.md"
    os.link(readme, hl)
    rep_hl = rds_repo_audit.run_repo_audit(repo_hl, pack_out=repo_hl / "ghost_dir" / ".." / "target_hl.md")
    assert rep_hl["ok"] is False and "hardlink" in rep_hl.get("usage_error", "")
    assert readme.read_text(encoding="utf-8") == "KEEP_README"

    # P1-3: argparse `**opts` unpacking must not raise Confirmed UNUSED-ARGPARSE-FLAG
    repo_kw = tmp_path / "v5_kw"
    _write(repo_kw / "cli_kw.py", "import argparse\ndef main(argv=None):\n    ap = argparse.ArgumentParser()\n    opts = {'dest': 'width'}\n    ap.add_argument('--cols', **opts)\n    args = ap.parse_args(argv)\n    return args.width\n")
    assert rds_repo_audit.run_repo_audit(repo_kw)["ok"] is True

    # P1-4: fixture setup ERROR attribution picks exact failing file
    repo_err = tmp_path / "v5_err"
    _write(repo_err / "tests" / "test_a_invariant.py", "def test_a():\n    assert True\n")
    _write(repo_err / "tests" / "test_err_invariant.py", "import pytest\n@pytest.fixture\ndef boom():\n    raise RuntimeError('setup_boom')\ndef test_e(boom):\n    pass\n")
    rep_err = rds_repo_audit.run_repo_audit(repo_err, run_invariants=True)
    hits = [d for d in rep_err["confirmed"] if d["code"] == "INVARIANT-TEST-FAILED"]
    assert len(hits) == 1 and hits[0]["path"] == "tests/test_err_invariant.py"

    # P1-4 / P1-5: broken import probe surfaces import failure (not 'not installed') & rc=4 goes to unchecked
    def _broken_probe(*_a, **_kw):
        return subprocess.CompletedProcess(["py"], 1, stdout="", stderr="Traceback...\nRuntimeError: broken_dep_init")

    monkeypatch.setattr(subprocess, "run", _broken_probe)
    rep_bp = rds_repo_audit.run_repo_audit(repo_err, run_invariants=True)
    assert rep_bp["ok"] is True and any("import failed" in u and "broken_dep_init" in u for u in rep_bp["unchecked"])

    # P2: pack write OSError yields structured JSON usage_error + exit 2
    monkeypatch.undo()
    monkeypatch.setattr(rds_repo_pack, "write_audit_context", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("disk full")))
    assert rds_cli.main(["verify", "--repo", str(repo_kw), "--pack", str(tmp_path / "fail.md"), "--json"]) == 2
    assert "usage_error" in json.loads(capsys.readouterr().out)


def test_v6_dual_mixed_secret_decode_boundary_quoted_auth_junit_skip_local_import_dynamic_pos_and_comma_pack(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    from urllib.parse import unquote

    # P0-1, P0-2, P0-3: mixed encoded+raw secrets in path, %41sk- decode boundary, quoted Authorization dict
    a_tail, b_tail = "Z9" * 13, "K7" * 13
    q_tok = "sk-" + "Q8" * 13
    alpha = "AbCdEfGhIjKlMnO"
    auth_k = "Authoriz" + "ation"
    repo = tmp_path / "v6_sec"
    _write(repo / f"sk%2D{a_tail}" / f"Bearer {b_tail}.py", "X = 1\n")
    _write(repo / "README.md", f"[doc](%41{q_tok}.md)\n")
    _write(repo / "dict_hdr.py", f'headers = {{"{auth_k}": "Bearer {alpha}"}}\ndef broken(:\n    pass\n')
    pack_p = repo / "audit,context.md"
    assert rds_cli.main(["verify", "--repo", str(repo), "--pack", str(pack_p), "--json"]) == 1
    out_json = capsys.readouterr().out
    out_md = pack_p.read_text(encoding="utf-8")
    out_txt = rds_repo_audit.format_report_text(rds_repo_audit.run_repo_audit(repo))
    for ch in (out_md, unquote(out_md), out_json, unquote(out_json), out_txt, unquote(out_txt)):
        for secret_part in (a_tail, b_tail, q_tok, "Q8Q8Q8Q8", alpha):
            assert secret_part not in ch
    # P1-4: comma pack omits copy-paste `--context` command; external path preserves full path
    assert "Copy-paste command omitted" in out_md
    ext_md, _ = rds_repo_pack.build_audit_context_markdown({"checked_summary": {}, "confirmed": [], "suspicions": [], "unchecked": []}, repo, context_name="/tmp/review/audit.md")
    assert "--context /tmp/review/audit.md" in ext_md

    # P1-1 & P1-2: local root import passes under `-I`; all-skipped test goes to unchecked; rc=0 + XML failures=1 fails; rc=4 goes to unchecked
    repo_imp = tmp_path / "v6_imp"
    _write(repo_imp / "local_metric.py", "def score():\n    return 1\n")
    _write(repo_imp / "tests" / "test_metric_invariant.py", "from local_metric import score\ndef test_score():\n    assert score() == 1\n")
    rep_imp = rds_repo_audit.run_repo_audit(repo_imp, run_invariants=True)
    assert rep_imp["ok"] is True and rep_imp["checked_summary"]["invariants_executed"][0]["rc"] == 0

    repo_skip = tmp_path / "v6_skip"
    _write(repo_skip / "tests" / "test_skip_invariant.py", "import pytest\n@pytest.mark.skip(reason='x')\ndef test_s():\n    assert False\n")
    rep_skip = rds_repo_audit.run_repo_audit(repo_skip, run_invariants=True)
    assert rep_skip["ok"] is True and rep_skip["checked_summary"]["invariants_executed"] == []
    assert any("0 executed non-skipped tests" in u for u in rep_skip["unchecked"])

    orig_run = subprocess.run
    def _rc0_xml_fail(cmd, *a, **kw):
        for tok in cmd:
            if isinstance(tok, str) and tok.startswith("--junitxml="):
                Path(tok.split("=", 1)[1]).write_text('<testsuites><testsuite tests="1" failures="1" errors="0" skipped="0"/></testsuites>', encoding="utf-8")
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return orig_run(cmd, *a, **kw)
    monkeypatch.setattr(subprocess, "run", _rc0_xml_fail)
    rep_conf = rds_repo_audit.run_repo_audit(repo_imp, run_invariants=True)
    assert rep_conf["ok"] is False and any(d["code"] == "INVARIANT-TEST-FAILED" for d in rep_conf["confirmed"])

    def _rc4_usage(cmd, *a, **kw):
        if any(isinstance(t, str) and t.startswith("--junitxml=") for t in cmd):
            return subprocess.CompletedProcess(cmd, 4, stdout="", stderr="ERROR: usage error")
        return orig_run(cmd, *a, **kw)
    monkeypatch.setattr(subprocess, "run", _rc4_usage)
    rep_rc4 = rds_repo_audit.run_repo_audit(repo_imp, run_invariants=True)
    assert rep_rc4["ok"] is True and any("rc=4" in u for u in rep_rc4["unchecked"])
    monkeypatch.undo()

    # P1-3: dynamic positional arg & `*aliases` must not raise Confirmed UNUSED-ARGPARSE-FLAG
    repo_pos = tmp_path / "v6_pos"
    _write(repo_pos / "cli_pos.py", "import argparse\ndef main(argv=None):\n    ap = argparse.ArgumentParser()\n    primary = '--width'\n    aliases = ('--height',)\n    ap.add_argument(primary, '--cols')\n    ap.add_argument(*aliases)\n    args = ap.parse_args(argv)\n    return args.width, args.height\n")
    assert rds_repo_audit.run_repo_audit(repo_pos)["ok"] is True

    # P2: JSON structured error on duplicate --repo and missing argparse option value
    assert rds_cli.main(["verify", "--repo", str(repo_pos), "--repo", str(repo_pos), "--json"]) == 2
    assert "usage_error" in json.loads(capsys.readouterr().out)
    assert rds_cli.main(["verify", "--repo", "--json"]) == 2
    assert "usage_error" in json.loads(capsys.readouterr().out)


def test_v7_multiline_auth_ext_tail_surrogate_secret_corrupt_junit_parse_known_md_parens_and_enc_home(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    from urllib.parse import unquote

    # P0-1, P0-2, P0-3, P1-3, P1-4: multi-line Authorization + Bearer extension tail + balanced MD parens + encoded home path
    alpha = "AbCdEfGhIjKlMnO"
    auth_k = "Authoriz" + "ation"
    ext_tail = "k7" * 13
    repo = tmp_path / "v7_sec"
    _write(repo / "multi.py", f'headers = {{"{auth_k}":\n           "Bearer {alpha}"}}\ntry: pass\nexcept Exception: pass\n')
    _write(repo / f"Bearer demo.{ext_tail}", "binary-ish\n")
    _write(repo / "guide(v2).md", "# Guide v2\n")
    _write(repo / "README.md", "[Guide](guide(v2).md)\n# %2Fho" + "me%2Falice%2Fproject%2Ftrain.py\n")
    pack_p = repo / "dossier.md"
    assert rds_cli.main(["verify", "--repo", str(repo), "--pack", str(pack_p), "--strict-public", "--json"]) == 1
    out_json = capsys.readouterr().out
    out_md = pack_p.read_text(encoding="utf-8")
    for ch in (out_md, unquote(out_md), out_json, unquote(out_json)):
        assert alpha not in ch and ext_tail not in ch
    assert "alice" not in out_md and "alice" not in unquote(out_md)
    rep_obj = json.loads(out_json)
    assert any(d["code"] == "SECRET-TOKEN-LEAK" and d["path"] == "multi.py" for d in rep_obj["confirmed"])
    assert any(d["code"] == "LOCAL-HOME-PATH" and d["path"] == "README.md" for d in rep_obj["confirmed"])
    assert not any(d["code"] == "BROKEN-DOC-LINK" for d in rep_obj["confirmed"])
    # P0-3: lone surrogate directly preceding secret prefix must still be detected before safe_rel_key escaping
    assert rds_repo_scrub.has_secret_raw("\udc80" + "sk-" + "R4" * 13 + ".py") is True

    # P1-1: corrupt JUnit XML with rc=1 MUST remain Confirmed; rc=5 + XML failure MUST be Confirmed; rc=0 + XML failure mentions conflict
    repo_j = tmp_path / "v7_junit"
    _write(repo_j / "tests" / "test_j_invariant.py", "def test_ok():\n    assert True\n")
    orig_run = subprocess.run
    def _corrupt_rc1(cmd, *a, **kw):
        for tok in cmd:
            if isinstance(tok, str) and tok.startswith("--junitxml="):
                Path(tok.split("=", 1)[1]).write_text("<not-xml", encoding="utf-8")
                return subprocess.CompletedProcess(cmd, 1, stdout="FAILED tests/test_j_invariant.py::test_ok", stderr="")
        return orig_run(cmd, *a, **kw)
    monkeypatch.setattr(subprocess, "run", _corrupt_rc1)
    r_c1 = rds_repo_audit.run_repo_audit(repo_j, run_invariants=True)
    assert r_c1["ok"] is False and any(d["code"] == "INVARIANT-TEST-FAILED" for d in r_c1["confirmed"])
    assert any("JUnit XML unreadable" in u for u in r_c1["unchecked"])

    def _rc5_xml_bad(cmd, *a, **kw):
        for tok in cmd:
            if isinstance(tok, str) and tok.startswith("--junitxml="):
                Path(tok.split("=", 1)[1]).write_text('<testsuites><testsuite tests="1" failures="1" errors="0" skipped="0"/></testsuites>', encoding="utf-8")
                return subprocess.CompletedProcess(cmd, 5, stdout="1 passed", stderr="")
        return orig_run(cmd, *a, **kw)
    monkeypatch.setattr(subprocess, "run", _rc5_xml_bad)
    r_c5 = rds_repo_audit.run_repo_audit(repo_j, run_invariants=True)
    assert r_c5["ok"] is False and any("despite rc=5" in d["message"] for d in r_c5["confirmed"])
    monkeypatch.undo()

    # Joint control: SAME repo has BOTH local `pytest.py` (VALUE=1) AND local module imported by invariant test
    repo_joint = tmp_path / "v7_joint"
    _write(repo_joint / "pytest.py", "VALUE = 1\n")
    _write(repo_joint / "local_mod.py", "def val():\n    return 7\n")
    _write(repo_joint / "tests" / "test_joint_invariant.py", "from local_mod import val\ndef test_v():\n    assert val() == 7\n")
    r_j = rds_repo_audit.run_repo_audit(repo_joint, run_invariants=True)
    assert r_j["ok"] is True and r_j["checked_summary"]["invariants_executed"][0]["rc"] == 0

    # P1-2: parse_known_args() subscript, dict-wrapped return, and `args.count += 1` AugAssign must have 0 FP
    repo_ap = tmp_path / "v7_ap"
    _write(
        repo_ap / "cli_cases.py",
        """import argparse
def f1(argv=None):
    ap = argparse.ArgumentParser(); ap.add_argument("--width", type=int)
    res = ap.parse_known_args(argv); return res[0].width
def f2(argv=None):
    ap = argparse.ArgumentParser(); ap.add_argument("--height", type=int)
    args = ap.parse_args(argv); return {"cfg": args}
def f3(argv=None):
    ap = argparse.ArgumentParser(); ap.add_argument("--count", type=int, default=0)
    args = ap.parse_args(argv); args.count += 1; return 0
""",
    )
    assert rds_repo_audit.run_repo_audit(repo_ap)["ok"] is True

    # P2: fault injection on initial validate_pack_target raising RuntimeError returns structured exit 2
    monkeypatch.setattr(rds_repo_pack, "validate_pack_target", lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("loop")))
    assert rds_cli.main(["verify", "--repo", str(repo_ap), "--pack", str(tmp_path / "x.md"), "--json"]) == 2
    assert "usage_error" in json.loads(capsys.readouterr().out)


def test_v8_multiline_url_cr_only_surrogate_outputs_junit_perm_container_assign_escaped_md_unreadable_and_cli(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    from urllib.parse import unquote

    alpha = "AbCdEfGhIjKlMnO"
    auth_k = "Authoriz" + "ation"
    # P0-1: multi-line Authorization + URL-encoded `Be%61rer` must be detected & scrubbed
    repo = tmp_path / "v8_sec"
    ml_src = f'headers = {{"{auth_k}":\n           "Be%61rer {alpha}"}}\ntry: pass\nexcept Exception: pass\n'
    assert rds_repo_scrub.has_secret_raw(ml_src) is True
    assert rds_repo_scrub.secret_lines_in_text(ml_src) == {1, 2}
    _write(repo / "auth.py", ml_src)
    # P0-2: CR-only line endings (`\r`) must map line 2 accurately and redact snippet
    (repo / "README.md").write_bytes(f"{auth_k}:\rBearer {alpha}\r[x](missing.md)\r".encode("utf-8"))
    # P1-3: backslash-escaped parens in Markdown link (`guide\(v2\).md`) -> 0 FP
    _write(repo / "guide(v2).md", "# ok\n")
    _write(repo / "docs.md", "[Guide](guide\\(v2\\).md)\n")
    pack_p = repo / "dossier.md"
    assert rds_cli.main(["verify", "--repo", str(repo), "--pack", str(pack_p), "--json"]) == 1
    out_json = capsys.readouterr().out
    out_md = pack_p.read_text(encoding="utf-8")
    for ch in (out_md, unquote(out_md), out_json, unquote(out_json)):
        assert alpha not in ch
    rep_j = json.loads(out_json)
    assert any(d["code"] == "SECRET-TOKEN-LEAK" and d["path"] == "auth.py" for d in rep_j["confirmed"])
    assert not any(d["code"] == "BROKEN-DOC-LINK" and "guide" in d["message"] for d in rep_j["confirmed"])

    # P0-3: surrogate-prefixed secret in repo root name, pack context name, and scrub_json_obj (even with 2nd raw secret)
    sur_sec = "\udc80" + "sk-" + "R4" * 13 + ".md"
    assert rds_repo_scrub.public_path(sur_sec) == "<REDACTED_SECRET>"
    dual_sur = sur_sec + " Bearer " + "K7" * 13
    assert "R4R4" not in rds_repo_scrub.scrub_json_obj(dual_sur) and "K7K7" not in rds_repo_scrub.scrub_json_obj(dual_sur)
    md_sur, _ = rds_repo_pack.build_audit_context_markdown({"checked_summary": {}, "confirmed": [], "suspicions": [], "unchecked": []}, Path(sur_sec), context_name=sur_sec)
    assert "R4R4" not in md_sur and "Copy-paste command omitted" in md_sur

    # P1-1: rc=1 + PermissionError on xml_p.is_file() AND unknown XML encoding (LookupError) stay Confirmed
    repo_j = tmp_path / "v8_junit"
    _write(repo_j / "tests" / "test_j_invariant.py", "def test_ok():\n    assert True\n")
    orig_run, orig_is_file = subprocess.run, Path.is_file
    def _bad_enc_rc1(cmd, *a, **kw):
        for tok in cmd:
            if isinstance(tok, str) and tok.startswith("--junitxml="):
                Path(tok.split("=", 1)[1]).write_text('<?xml version="1.0" encoding="unknown-bogus-enc"?><testsuites/>', encoding="utf-8")
                return subprocess.CompletedProcess(cmd, 1, stdout="FAILED tests/test_j_invariant.py::test_ok", stderr="")
        return orig_run(cmd, *a, **kw)
    monkeypatch.setattr(subprocess, "run", _bad_enc_rc1)
    r_enc = rds_repo_audit.run_repo_audit(repo_j, run_invariants=True)
    assert r_enc["ok"] is False and any(d["code"] == "INVARIANT-TEST-FAILED" for d in r_enc["confirmed"])
    monkeypatch.setattr(Path, "is_file", lambda self: (_ for _ in ()).throw(PermissionError("denied")) if self.name == "junit.xml" else orig_is_file(self))
    r_perm = rds_repo_audit.run_repo_audit(repo_j, run_invariants=True)
    assert r_perm["ok"] is False and any(d["code"] == "INVARIANT-TEST-FAILED" for d in r_perm["confirmed"])
    monkeypatch.undo()

    # P1-2: container/attribute assignment (`state["cfg"] = args`, `self.cfg = args`) -> 0 Confirmed FP
    repo_ct = tmp_path / "v8_ct"
    _write(
        repo_ct / "cli_ct.py",
        """import argparse
class Holder:
    def run(self, argv=None):
        ap = argparse.ArgumentParser(); ap.add_argument("--width", type=int); ap.add_argument("--height", type=int)
        args = ap.parse_args(argv); state = {}; state["cfg"] = args; self.cfg = args
        return state["cfg"].width, self.cfg.height
""",
    )
    assert rds_repo_audit.run_repo_audit(repo_ct)["ok"] is True

    # P1-4: unreadable file with secret filename still produces Confirmed SECRET-TOKEN-LEAK without leaking token in error
    repo_un = tmp_path / "v8_un"
    u_tok = "sk-" + "U8" * 13
    u_file = _write(repo_un / f"{u_tok}.py", "X = 1\n")
    orig_rb = Path.read_bytes
    monkeypatch.setattr(Path, "read_bytes", lambda self: (_ for _ in ()).throw(PermissionError(f"denied: {self}")) if self == u_file.resolve() else orig_rb(self))
    r_un = rds_repo_audit.run_repo_audit(repo_un)
    monkeypatch.undo()
    assert r_un["ok"] is False and any(d["code"] == "SECRET-TOKEN-LEAK" for d in r_un["confirmed"])
    assert u_tok not in json.dumps(rds_repo_scrub.scrub_json_obj(r_un))

    # P2: unknown flag + --json, empty --repo=, and Unicode username home path
    assert rds_cli.main(["verify", "--repo", str(repo_ct), "--json", "--unknown-flag"]) == 2
    assert "usage_error" in json.loads(capsys.readouterr().out)
    assert rds_cli.main(["verify", "--repo=", "--json"]) == 2
    assert "usage_error" in json.loads(capsys.readouterr().out)
    uni_hp = "/ho" + "me/空投/project/run.py"
    assert rds_repo_scrub.has_home_path(uni_hp) is True
    assert "空投" not in rds_repo_scrub.scrub_text(uni_hp)[0]


def test_p0_scrub_before_truncation_ml_tokens_and_cross_platform_paths(tmp_path: Path) -> None:
    tok_sk = "sk-" + "Q9W8E7R6T5Y4U3I2O1P0A9S8"
    tok_hf = "hf_" + "Z1X2C3V4B5N6M7Q8W9E0R1T2Y3U4I5O6P7"
    win_lower = "C:\\u" + "sers\\alice\\proj\\train.py"
    win_space = "C:\\U" + "sers\\Alice Smith\\proj\\train.py"
    posix_bare = "/ho" + "me/alice"
    # P0-1: secret starts at col 120 right next to a syntax error (truncation at 140 must not leak prefix)
    _write(tmp_path / "long_secret.py", "#" + " " * 119 + tok_sk + "\ndef broken(:\n    pass\n")
    # P0-2: secret in filename with leading underscore + HF token + Windows/POSIX path variants
    _write(tmp_path / ("run_" + tok_sk + ".py"), f'HF = "{tok_hf}"\nA = r"{win_lower}"\nB = r"{win_space}"\nC = "{posix_bare}"\n')

    pack_path = tmp_path / "scrubbed.md"
    rep = rds_repo_audit.run_repo_audit(tmp_path, pack_out=pack_path)
    assert rep["ok"] is False
    codes = {d["code"] for d in rep["confirmed"]}
    assert {"PYTHON-SYNTAX-ERROR", "SECRET-TOKEN-LEAK"} <= codes
    assert sum(1 for s in rep["suspicions"] if s["code"] == "LOCAL-HOME-PATH") >= 3

    md = pack_path.read_text(encoding="utf-8")
    for leak in (tok_sk, tok_sk[:10], tok_hf, tok_hf[:10], "alice", "Alice", "Smith"):
        assert leak not in md, f"Leaked {leak!r} into dossier"
    assert "<REDACTED_SECRET>" in md
    assert "<REDACTED_HOME>" in md


def test_p0_pack_refuses_hardlink_and_symlink(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = tmp_path / "repo"
    readme = _write(repo / "README.md", "# Important README\n")
    hardlink_pack = repo / "audit-context.md"
    os.link(readme, hardlink_pack)

    rep_hl = rds_repo_audit.run_repo_audit(repo, pack_out=hardlink_pack)
    assert rep_hl["ok"] is False and "hardlink" in rep_hl.get("usage_error", "")
    assert readme.read_text(encoding="utf-8") == "# Important README\n"

    # Symlink rejection (works on all platforms including non-admin Windows via Path.is_symlink)
    sym_pack = repo / "sym_pack.md"
    orig_is_symlink = Path.is_symlink
    monkeypatch.setattr(Path, "is_symlink", lambda self: True if self == sym_pack else orig_is_symlink(self))
    rep_sym = rds_repo_audit.run_repo_audit(repo, pack_out=sym_pack)
    assert rep_sym["ok"] is False and "symlink" in rep_sym.get("usage_error", "")


def test_p1_github_dir_tests_real_secret_bom_argparse_aliases_and_links(tmp_path: Path) -> None:
    real_tok = "sk-" + "live9X8kP2mQ4vR7wT3yN6bC1"
    # P1-1: .github/workflows, tests/config.py real token, and `# re.compile(` comment bypass must ALL be caught
    _write(tmp_path / ".github" / "workflows" / "train.yml", f"env:\n  KEY: {real_tok}\n")
    _write(tmp_path / "tests" / "config.py", f'KEY = "{real_tok}" # re.compile(bypass)\n')
    # P1-2: argparse first long option + simple alias `ns = args` must have 0 FP
    _write(
        tmp_path / "cli_ok.py",
        """import argparse
def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--lr", "--learning-rate", type=float, default=1e-3)
    args = ap.parse_args(argv)
    ns = args
    return ns.lr
""",
    )
    # P1-3: UTF-8 BOM valid Python file must parse with 0 syntax errors
    (tmp_path / "bom_ok.py").write_bytes(b"\xef\xbb\xbfx = 42\n")
    # P1-4: URL-encoded spaces, doc-relative resolution (no root fallback), and repo escape
    _write(tmp_path / "docs" / "My File.md", "# OK\n")
    _write(tmp_path / "guide.md", "# Root guide\n")
    _write(
        tmp_path / "docs" / "index.md",
        "[spaced](My%20File.md)\n[wrong_rel](guide.md)\n[escape](../../../outside.md)\n",
    )
    # Tuple broad except caught
    _write(tmp_path / "exc.py", "def f():\n    try:\n        return 1\n    except (Exception,):\n        pass\n")

    rep = rds_repo_audit.run_repo_audit(tmp_path)
    sec_paths = {d["path"] for d in rep["confirmed"] if d["code"] == "SECRET-TOKEN-LEAK"}
    assert ".github/workflows/train.yml" in sec_paths
    assert "tests/config.py" in sec_paths
    assert not any(d["code"] == "UNUSED-ARGPARSE-FLAG" for d in rep["confirmed"])
    assert not any(d["code"] == "PYTHON-SYNTAX-ERROR" for d in rep["confirmed"])

    broken = [d["message"] for d in rep["confirmed"] if d["code"] == "BROKEN-DOC-LINK"]
    assert not any("My File.md" in m for m in broken)
    assert any("guide.md" in m for m in broken)
    assert any("escapes repository root" in m for m in broken)
    assert any(s["code"] == "SWALLOWED-EXCEPT" and s["path"] == "exc.py" for s in rep["suspicions"])


def test_p1_invariants_zero_tests_and_timeout_go_to_unchecked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write(tmp_path / "tests" / "test_empty_invariant.py", "VAL = 1\n")
    rep_empty = rds_repo_audit.run_repo_audit(tmp_path, run_invariants=True)
    assert rep_empty["ok"] is True
    assert any("collected 0 tests" in u for u in rep_empty["unchecked"])

    def _boom(*_a, **_kw):
        raise subprocess.TimeoutExpired(cmd=["pytest"], timeout=1)

    monkeypatch.setattr(subprocess, "run", _boom)
    rep_to = rds_repo_audit.run_repo_audit(tmp_path, run_invariants=True)
    assert rep_to["ok"] is True
    assert any("TimeoutExpired" in u for u in rep_to["unchecked"])


def test_charter_line_caps_and_zero_fp_on_fixed_torch_guard() -> None:
    assert len((SCRIPTS_DIR / "rds_repo_audit.py").read_text(encoding="utf-8").splitlines()) <= 450
    assert len((SCRIPTS_DIR / "rds_repo_pack.py").read_text(encoding="utf-8").splitlines()) <= 200
    assert len((SCRIPTS_DIR / "rds_repo_scrub.py").read_text(encoding="utf-8").splitlines()) <= 280
    assert len((SCRIPTS_DIR / "rds_cli.py").read_text(encoding="utf-8").splitlines()) <= 650

    tg_path = REPO_ROOT / "skills" / "research-gate" / "scripts" / "torch_guard.py"
    c, s, _, _, ok, _ = rds_repo_audit._scan_python_ast(
        "skills/research-gate/scripts/torch_guard.py",
        tg_path.read_text(encoding="utf-8"),
        is_test=False, soft_lines=600, max_lines=1000, repo_stems=set(),
    )
    assert ok is True and c == []
    assert not any(x["code"] in ("PARITY-SILENT-DETACH-SKIP", "CAUSAL-UNWEIGHTED-SUM") for x in s)
