"""Regression locks for PR #557 red-team findings P1-1..P1-7 and P2-1..P2-7 (`#672`)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from rds.compute import quota as qt  # noqa: E402
from rds.doc import hygiene as hyg  # noqa: E402
from rds.doc import paper_basis as pb  # noqa: E402
from rds.doc import review as rev  # noqa: E402
from rds.memory import consolidate as cons  # noqa: E402
from rds.memory import ctx_graph as cg  # noqa: E402

_CLI = [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(ROOT / "scripts" / "rds_cli.py")]
_ENV = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")


def test_p1_1_freeze_rejects_explicit_reject_violated_lock_and_empty_json(tmp_path: Path) -> None:
    tex = tmp_path / "paper" / "main.tex"
    tex.parent.mkdir(parents=True)
    tex.write_text("\\section{Intro}\nShort manuscript.\n", encoding="utf-8")

    for idx, bad_payload in enumerate((
        {"verdict": "reject", "blockers": [], "lock_verdicts": [{"id": "x", "verdict": "violated"}]},
        {},
        {"verdict": "pass", "blockers": [], "ledger_verdicts": [{"id": "ISS-1", "verdict": "still_open"}]},
    )):
        def _mock_bad(*_a, _p=bad_payload, **_kw):
            return True, dict(_p), json.dumps(_p), "mock-rev", "ok"

        res = rev.run_review(tex, mode="freeze", out_dir=tmp_path / f"bad_{idx}", force_extra_round=True, llm_caller=_mock_bad)
        assert res["ok"] is False, (idx, res)

    def _mock_ok(*_a, **_kw):
        p = {
            "verdict": "pass",
            "summary": "All locks and ledger findings hold.",
            "blockers": [],
            "lock_verdicts": [{"id": "L1", "verdict": "holds", "evidence": "verified"}],
            "ledger_verdicts": [{"id": "ISS-1", "verdict": "fixed", "evidence": "verified"}],
        }
        return True, p, json.dumps(p), "mock-rev", "ok"

    ok_res = rev.run_review(tex, mode="freeze", out_dir=tmp_path / "ok", force_extra_round=True, llm_caller=_mock_ok)
    assert ok_res["ok"] is True


def test_p1_2_code_audit_rejects_empty_json_and_oversized_skipped_files(tmp_path: Path) -> None:
    small = tmp_path / "mod.py"
    small.write_text("def f(x):\n    return x + 1\n", encoding="utf-8")

    # Empty JSON response must never report ok/clean=True
    r_empty = rev.run_code_audit([small], out_dir=tmp_path / "out_empty", llm_caller=lambda *_a, **_kw: (True, {}, "{}", "m", "ok"))
    assert r_empty["ok"] is False and r_empty["clean"] is False

    # Oversized (>256 KiB) file skipped -> incomplete bundle, never clean=True
    big = tmp_path / "large.py"
    big.write_text("x = 1\n" * 60_000, encoding="utf-8")
    good_resp = {"summary": "Looks fine", "soundness_5": 5, "issues": []}
    r_skip = rev.run_code_audit(
        [small, big],
        out_dir=tmp_path / "out_skip",
        llm_caller=lambda *_a, **_kw: (True, dict(good_resp), json.dumps(good_resp), "m", "ok"),
    )
    assert r_skip["skipped_too_big"] and r_skip["clean"] is False and r_skip["ok"] is False

    # Complete clean bundle with explicit issues list and numeric soundness_5 passes
    r_ok = rev.run_code_audit(
        [small],
        out_dir=tmp_path / "out_ok",
        llm_caller=lambda *_a, **_kw: (True, dict(good_resp), json.dumps(good_resp), "m", "ok"),
    )
    assert r_ok["ok"] is True and r_ok["clean"] is True


def test_p1_3_blank_bundle_strips_identity_macros_and_single_file_comments(tmp_path: Path) -> None:
    pdir = tmp_path / "paper"
    pdir.mkdir()
    tex = pdir / "main.tex"
    tex.write_text(
        "\\documentclass{article}\n"
        "\\author{Alice {Wonderland}}\n"
        "\\affiliation{Secret Lab}\n"
        "\\icmlconference{ICML 2027}\n"
        "\\begin{document}\n"
        "% PRIVATE_MARKER_DO_NOT_LEAK\n"
        "\\section{Intro}\nClean scientific claim.\n"
        "\\acknowledgements{Funded by SecretGrant.}\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    for label, target, single in (("dir", pdir, False), ("single", tex, True)):
        out = tmp_path / f"bundle_{label}"
        rev.prepare_blank_bundle(target, out_dir=out, single_file=single)
        txt = (out / "manuscript.tex").read_text(encoding="utf-8")
        for leaked in ("Alice", "Secret Lab", "ICML 2027", "PRIVATE_MARKER_DO_NOT_LEAK", "SecretGrant"):
            assert leaked not in txt, (label, leaked, txt)


def test_p1_4_hygiene_scans_fenced_secrets_and_opaque_bytes(tmp_path: Path) -> None:
    fake_tok = "sk-" + "1234567890abcdefghijklmn"
    md = tmp_path / "note.md"
    md.write_text(f"# Note\n\n```python\nAPI_KEY = \"{fake_tok}\"\n```\n", encoding="utf-8")
    rep = hyg.audit_human_doc_path(md, genre="obsidian_note")
    assert rep["ok"] is False and any("SECRET" in str(b) for b in rep["blocking"]), rep

    # Invalid UTF-8 and NUL-prefixed bytes must never leak raw secret token unredacted
    for raw in (b"\xff\xfe" + f"token={fake_tok}".encode("ascii"), b"\x00HDR" + f"Bearer {fake_tok}".encode("ascii")):
        cleaned = hyg.scrub_sensitive_bytes(raw, project_root=tmp_path)
        assert fake_tok.encode("ascii") not in cleaned, cleaned
        cleaned_b, changed = hyg.scrub_bundle_bytes(raw, project_root=tmp_path)
        assert fake_tok.encode("ascii") not in cleaned_b and changed >= 1


def test_p1_5_symlink_blocked_before_resolve_and_zip_paths_normalized(tmp_path: Path) -> None:
    # 1. Explicit symlink input must be refused before .resolve()
    root = tmp_path / "proj"
    paper = root / "paper"
    paper.mkdir(parents=True)
    secret_ext = tmp_path / "outside.py"
    secret_ext.write_text("SECRET = 1\n", encoding="utf-8")
    link = paper / "link.py"
    symlink_created = False
    try:
        link.symlink_to(secret_ext)
        symlink_created = True
    except (OSError, NotImplementedError):
        pass
    if symlink_created:
        man = rev.prepare_code_bundle([link], out_dir=tmp_path / "code_out")
        assert man["file_count"] == 0, man

    # 2. export_cleanroom_handoff_zip normalizes ../paper/good.py (zero ".." segments)
    sub = root / "sub"
    sub.mkdir()
    good = paper / "good.py"
    good.write_text("def g():\n    return 42\n", encoding="utf-8")
    out_zip = tmp_path / "handoff.zip"
    res = pb.export_cleanroom_handoff_zip(sub, out_zip, allowlist=["../paper/good.py"])
    assert res["ok"] is True
    with zipfile.ZipFile(out_zip) as zf:
        for name in (*zf.namelist(), *res["files"]):
            assert ".." not in Path(name).parts, name


def test_p1_6_handoff_verify_respects_explicit_checkpoint_id_and_branch(tmp_path: Path) -> None:
    proj = tmp_path / "ho_branch"
    proj.mkdir()
    subprocess.run(["git", "-C", str(proj), "init", "-q"], check=True)
    g = cg.ContextGraph(proj / ".rds" / "context_graph")
    n1 = g.add_node(logical_id="c:1", payload={"kind": "claim", "text": "Branch main claim", "status": "pass"})

    assert subprocess.run(
        [*_CLI, "handoff", "pack", "--root", str(proj), "--branch", "main", "--goal", "main goal", "--pinned", n1.id, "--json"],
        capture_output=True, text=True, encoding="utf-8", env=_ENV, check=False,
    ).returncode == 0

    pr_bad = subprocess.run(
        [*_CLI, "handoff", "verify", "--root", str(proj), "--branch", "two", "--checkpoint-id", "absent_cp_id", "--json"],
        capture_output=True, text=True, encoding="utf-8", env=_ENV, check=False,
    )
    assert pr_bad.returncode != 0, (pr_bad.stdout, pr_bad.stderr)
    assert json.loads(pr_bad.stdout)["ok"] is False

    pr_two = subprocess.run(
        [*_CLI, "handoff", "pack", "--root", str(proj), "--branch", "two", "--goal", "branch two goal", "--pinned", n1.id, "--json"],
        capture_output=True, text=True, encoding="utf-8", env=_ENV, check=False,
    )
    assert pr_two.returncode == 0
    cp_two = json.loads(pr_two.stdout)["checkpoint_id"]
    pr_ok = subprocess.run(
        [*_CLI, "handoff", "verify", "--root", str(proj), "--branch", "two", "--checkpoint-id", cp_two, "--json"],
        capture_output=True, text=True, encoding="utf-8", env=_ENV, check=False,
    )
    assert pr_ok.returncode == 0 and json.loads(pr_ok.stdout)["checkpoint_id"] == cp_two


def test_p1_7_deep_audit_failure_propagates_and_marks_unverified_dag(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hyg, "run_deep_cold_read", lambda *_a, **_kw: {"ok": False, "error": "reviewer failed", "blockers": []})
    rep = hyg.audit_human_document("# Clean Title\n\nClean body text.\n", name="doc.md", deep=True)
    assert rep["ok"] is False, rep
    assert rep["sequential_dag"]["ok"] is not True, rep
    # Directory-level CLI `audit <dir> --deep` must also forward --deep and exit 1
    doc_dir = tmp_path / "docs"
    doc_dir.mkdir()
    (doc_dir / "README.md").write_text("# Clean Title\n\nClean body text.\n", encoding="utf-8")
    assert hyg.main([str(doc_dir), "--deep", "--json"]) == 1


def test_p2_1_vault_roundtrip_no_double_stash_or_literal_collision(tmp_path: Path) -> None:
    fake_tok = "sk-" + "abcdef0123456789abcdef01"
    raw = f'literal=<HOST_PATH_1>\napi_key="{fake_tok}"\n'
    scrubbed, vault = hyg.sanitize_with_vault(raw, project_root=tmp_path)
    assert fake_tok not in scrubbed
    ok, restored, missing = hyg.restore_from_vault(scrubbed, vault)
    assert ok is True and missing == [] and restored == raw, (ok, missing, restored)


def test_p2_2_tex_ref_cite_and_unescaped_percent(tmp_path: Path) -> None:
    (tmp_path / "refs.bib").write_text("@article{real_key, title={Real Paper}}\n", encoding="utf-8")
    tex = "\\section{Method}\nSee \\ref{tab:ghost} and \\cite{fake_key} for 50% gains.\n"
    codes = {f["code"] for f in hyg.check_mechanical_hygiene(tex, name="sec.tex", root=tmp_path)}
    assert {"BROKEN_REF", "MISSING_CITE", "UNESCAPED_PERCENT"}.issubset(codes), codes
    # Empty or comment-only refs.bib must STILL flag MISSING_CITE
    for bib_body in ("", "% comment only\n"):
        (tmp_path / "refs.bib").write_text(bib_body, encoding="utf-8")
        empty_codes = {f["code"] for f in hyg.check_mechanical_hygiene("\\section{M}\n\\cite{fake_key}\n", name="sec.tex", root=tmp_path)}
        assert "MISSING_CITE" in empty_codes, (bib_body, empty_codes)
    # Comment line containing `%` must NOT trigger UNESCAPED_PERCENT
    comment_codes = {f["code"] for f in hyg.check_mechanical_hygiene("% note with 50% inside comment\nClean text.\n", name="c.tex")}
    assert "UNESCAPED_PERCENT" not in comment_codes, comment_codes


def test_p2_3_review_budget_enforced_without_paper_basis(tmp_path: Path) -> None:
    pdir = tmp_path / "paper_nobasis"
    pdir.mkdir()
    tex = pdir / "main.tex"
    tex.write_text("\\section{Intro}\nText.\n", encoding="utf-8")

    def _mock_rev(*_a, **_kw):
        p = {"verdict": "revise", "summary": "Needs work", "blockers": []}
        return True, p, json.dumps(p), "mock-rev", "ok"

    assert rev.run_review(tex, mode="review", out_dir=tmp_path / "r1", sync_ledger=False, llm_caller=_mock_rev)["ok"] is True
    assert rev.run_review(tex, mode="review", out_dir=tmp_path / "r2", sync_ledger=False, llm_caller=_mock_rev)["ok"] is True
    r3 = rev.run_review(tex, mode="review", out_dir=tmp_path / "r3", sync_ledger=False, llm_caller=_mock_rev)
    assert r3["ok"] is False and r3.get("hard_stop") == "REVIEW_ERROR_BUDGET_EXHAUSTED", r3


def test_p2_4_p2_5_p2_6_p2_7_hygiene_protected_routes_and_quota() -> None:
    # P2-4: no retired `rds program` or `audit_plain.py` refs in governed skill/plugin docs
    for rel in (
        "skills/research-gate/SKILL.md",
        "skills/research-gate/references/handoff-archive.md",
        "skills/research-lead/references/plain-language-and-habits.md",
        "plugins/rds/skills/handoff/SKILL.md",
        "plugins/rds/skills/research-gate/SKILL.md",
    ):
        txt = (ROOT / rel).read_text(encoding="utf-8")
        assert "rds program" not in txt, rel
        assert "audit_plain.py" not in txt, rel

    # P2-5: protected improver replay set references live replay_harness.py, not retired rds/solve/sim.py
    assert "rds/solve/sim.py" not in cons.PROTECTED_CHARTER_PATHS
    assert "tests/sim/replay_harness.py" in cons.PROTECTED_CHARTER_PATHS

    # P2-6: routes_check.py runs cleanly WITHOUT PYTHONPATH=.
    env_clean = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env_clean["PYTHONDONTWRITEBYTECODE"] = "1"
    rc = subprocess.run(
        [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(ROOT / "tests" / "helpers" / "routes_check.py"), "--repo-only"],
        cwd=ROOT,
        env=env_clean,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert rc.returncode == 0, (rc.stdout, rc.stderr)

    # P2-7: non-finite remaining_fraction ("nan"/"inf") must NOT clamp to 100%
    bad_payload = {
        "data": {
            "groups": [{
                "name": "Gemini",
                "buckets": [{"id": "daily", "remaining_fraction": "nan"}, {"id": "wk", "remaining_fraction": "inf"}],
            }]
        }
    }
    assert qt.parse_agy_usage_payload(bad_payload) == []
