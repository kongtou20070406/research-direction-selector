"""Extended adversarial regression tests (v6-v12) for v8.28.2 whole-repository audit (`rds verify --repo`)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote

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


def test_v6_dual_mixed_secret_decode_boundary_quoted_auth_junit_skip_local_import_dynamic_pos_and_comma_pack(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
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
    assert "Copy-paste command omitted" in out_md
    ext_md, _ = rds_repo_pack.build_audit_context_markdown({"checked_summary": {}, "confirmed": [], "suspicions": [], "unchecked": []}, repo, context_name="/tmp/review/audit.md")
    assert "--context /tmp/review/audit.md" in ext_md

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

    repo_pos = tmp_path / "v6_pos"
    _write(repo_pos / "cli_pos.py", "import argparse\ndef main(argv=None):\n    ap = argparse.ArgumentParser()\n    primary = '--width'\n    aliases = ('--height',)\n    ap.add_argument(primary, '--cols')\n    ap.add_argument(*aliases)\n    args = ap.parse_args(argv)\n    return args.width, args.height\n")
    assert rds_repo_audit.run_repo_audit(repo_pos)["ok"] is True

    assert rds_cli.main(["verify", "--repo", str(repo_pos), "--repo", str(repo_pos), "--json"]) == 2
    assert "usage_error" in json.loads(capsys.readouterr().out)
    assert rds_cli.main(["verify", "--repo", "--json"]) == 2
    assert "usage_error" in json.loads(capsys.readouterr().out)


def test_v7_multiline_auth_ext_tail_surrogate_secret_corrupt_junit_parse_known_md_parens_and_enc_home(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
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
    assert rds_repo_scrub.has_secret_raw("\udc80" + "sk-" + "R4" * 13 + ".py") is True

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

    repo_joint = tmp_path / "v7_joint"
    _write(repo_joint / "pytest.py", "VALUE = 1\n")
    _write(repo_joint / "local_mod.py", "def val():\n    return 7\n")
    _write(repo_joint / "tests" / "test_joint_invariant.py", "from local_mod import val\ndef test_v():\n    assert val() == 7\n")
    r_j = rds_repo_audit.run_repo_audit(repo_joint, run_invariants=True)
    assert r_j["ok"] is True and r_j["checked_summary"]["invariants_executed"][0]["rc"] == 0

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

    monkeypatch.setattr(rds_repo_pack, "validate_pack_target", lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("loop")))
    assert rds_cli.main(["verify", "--repo", str(repo_ap), "--pack", str(tmp_path / "x.md"), "--json"]) == 2
    assert "usage_error" in json.loads(capsys.readouterr().out)


def test_v8_multiline_url_cr_only_surrogate_outputs_junit_perm_container_assign_escaped_md_unreadable_and_cli(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    alpha = "AbCdEfGhIjKlMnO"
    auth_k = "Authoriz" + "ation"
    repo = tmp_path / "v8_sec"
    ml_src = f'headers = {{"{auth_k}":\n           "Be%61rer {alpha}"}}\ntry: pass\nexcept Exception: pass\n'
    assert rds_repo_scrub.has_secret_raw(ml_src) is True
    assert rds_repo_scrub.secret_lines_in_text(ml_src) == {1, 2}
    _write(repo / "auth.py", ml_src)
    (repo / "README.md").write_bytes(f"{auth_k}:\rBearer {alpha}\r[x](missing.md)\r".encode("utf-8"))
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

    sur_sec = "\udc80" + "sk-" + "R4" * 13 + ".md"
    assert rds_repo_scrub.public_path(sur_sec) == "<REDACTED_SECRET>"
    dual_sur = sur_sec + " Bearer " + "K7" * 13
    assert "R4R4" not in rds_repo_scrub.scrub_json_obj(dual_sur) and "K7K7" not in rds_repo_scrub.scrub_json_obj(dual_sur)
    md_sur, _ = rds_repo_pack.build_audit_context_markdown({"checked_summary": {}, "confirmed": [], "suspicions": [], "unchecked": []}, Path(sur_sec), context_name=sur_sec)
    assert "R4R4" not in md_sur and "Copy-paste command omitted" in md_sur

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

    repo_un = tmp_path / "v8_un"
    u_tok = "sk-" + "U8" * 13
    u_file = _write(repo_un / f"{u_tok}.py", "X = 1\n")
    orig_rb = Path.read_bytes
    monkeypatch.setattr(Path, "read_bytes", lambda self: (_ for _ in ()).throw(PermissionError(f"denied: {self}")) if self == u_file.resolve() else orig_rb(self))
    r_un = rds_repo_audit.run_repo_audit(repo_un)
    monkeypatch.undo()
    assert r_un["ok"] is False and any(d["code"] == "SECRET-TOKEN-LEAK" for d in r_un["confirmed"])
    assert u_tok not in json.dumps(rds_repo_scrub.scrub_json_obj(r_un))

    assert rds_cli.main(["verify", "--repo", str(repo_ct), "--json", "--unknown-flag"]) == 2
    assert "usage_error" in json.loads(capsys.readouterr().out)
    assert rds_cli.main(["verify", "--repo=", "--json"]) == 2
    assert "usage_error" in json.loads(capsys.readouterr().out)
    uni_hp = "/ho" + "me/研究者/project/run.py"
    assert rds_repo_scrub.has_home_path(uni_hp) is True
    assert "研究者" not in rds_repo_scrub.scrub_text(uni_hp)[0]


def test_v9_mixed_multiline_scrub_surrogate_inv_path_snippet_boundary_chained_argparse_meta_errors_and_cr_md(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    # P0-1: multi-line Authorization sharing line 2 with independent sk- token across all channels
    alpha, other = "AbCdEfGhIjKlMnO", "sk-" + "Q" * 25
    mixed = f"Authoriz" + f"ation:\nBearer {alpha} | {other}"
    assert rds_repo_scrub.secret_lines_in_text(mixed) == {1, 2}
    clean_s, _ = rds_repo_scrub.scrub_secrets(mixed)
    assert alpha not in clean_s and other not in clean_s and not rds_repo_scrub.has_secret_raw(clean_s)
    j_scrub = json.dumps(rds_repo_scrub.scrub_json_obj({"msg": mixed}))
    assert alpha not in j_scrub and other not in j_scrub
    st_scrub = rds_repo_scrub.scrub_streams(mixed, mixed)
    assert alpha not in st_scrub and other not in st_scrub

    repo_m = tmp_path / "v9_mixed"
    _write(repo_m / "scripts" / "check_routes.py", "raise SystemExit(1)\n")
    orig_run = subprocess.run
    monkeypatch.setattr(subprocess, "run", lambda cmd, *a, **kw: subprocess.CompletedProcess(cmd, 1, stdout=mixed, stderr="") if any("check_routes.py" in str(t) for t in cmd) else orig_run(cmd, *a, **kw))
    pack_m = tmp_path / "v9_mixed.md"
    rep_m = rds_repo_audit.run_repo_audit(repo_m, run_invariants=True, pack_out=pack_m)
    monkeypatch.undo()
    assert any(d["code"] == "INVARIANT-CHECK-FAILED" for d in rep_m["confirmed"])
    for ch in (json.dumps(rep_m), rds_repo_audit.format_report_text(rep_m), pack_m.read_text(encoding="utf-8")):
        assert alpha not in ch and other not in ch

    # P0-2: surrogate-prefixed secret invariant filename with rc=1 must never leak in raw report/JSON/text/MD
    repo_s = tmp_path / "v9_sur_inv"
    (repo_s / "tests").mkdir(parents=True)
    sur_tok = "R4" * 13
    sur_name = "\udc80sk-" + sur_tok + "_invariant.py"
    sur_path = repo_s.resolve() / "tests" / sur_name
    orig_glob, orig_stay = Path.glob, rds_repo_audit._path_stays_inside
    monkeypatch.setattr(Path, "glob", lambda self, pat: [sur_path] if pat == "*invariant*.py" else orig_glob(self, pat))
    monkeypatch.setattr(rds_repo_audit, "_path_stays_inside", lambda p, r: True if p == sur_path else orig_stay(p, r))
    def _sur_run(cmd, *a, **kw):
        if any(isinstance(t, str) and t.startswith("--junitxml=") for t in cmd):
            return subprocess.CompletedProcess(cmd, 1, stdout=f"FAILED tests/{sur_name}::test_x\n", stderr="")
        if any("import pytest" in str(t) for t in cmd):
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return orig_run(cmd, *a, **kw)
    monkeypatch.setattr(subprocess, "run", _sur_run)
    pack_s = tmp_path / "v9_sur.md"
    rep_s = rds_repo_audit.run_repo_audit(repo_s, run_invariants=True, pack_out=pack_s)
    monkeypatch.undo()
    inv_f = [d for d in rep_s["confirmed"] if d["code"] == "INVARIANT-TEST-FAILED"]
    assert len(inv_f) == 1 and inv_f[0]["path"] == "<REDACTED_SECRET>"
    for ch in (json.dumps(rds_repo_scrub.scrub_json_obj(rep_s)), rds_repo_audit.format_report_text(rep_s), pack_s.read_text(encoding="utf-8")):
        assert sur_tok not in ch and "R4R4" not in ch

    # Also check inventory-mapped secret invariant filename shares exact <REDACTED_SECRET_PATH#1> between inventory & invariant finding
    repo_s2 = tmp_path / "v9_inv_map"
    inv_tok = "sk-" + "M5" * 13
    _write(repo_s2 / "tests" / f"test_{inv_tok}_invariant.py", "def test_fail():\n    assert False\n")
    pack_s2 = tmp_path / "v9_inv_map.md"
    rep_s2 = rds_repo_audit.run_repo_audit(repo_s2, run_invariants=True, pack_out=pack_s2)
    sec_p2 = [d["path"] for d in rep_s2["confirmed"] if d["code"] == "SECRET-TOKEN-LEAK"]
    inv_p2 = [d["path"] for d in rep_s2["confirmed"] if d["code"] == "INVARIANT-TEST-FAILED"]
    assert sec_p2 and inv_p2 and sec_p2[0] == inv_p2[0] and inv_p2[0].startswith("<REDACTED_SECRET_PATH#")
    for ch in (json.dumps(rep_s2), rds_repo_audit.format_report_text(rep_s2), pack_s2.read_text(encoding="utf-8")):
        assert inv_tok not in ch and "M5M5" not in ch

    # P1-1: gitignored scripts/check_routes.py & oversized file must NEVER enter dossier via _snippet fallback
    repo_ig = tmp_path / "v9_ig"
    repo_ig.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=str(repo_ig), check=True)
    _write(repo_ig / ".gitignore", "scripts/check_routes.py\n")
    _write(repo_ig / "ok.py", "X = 1\n")
    subprocess.run(["git", "add", ".gitignore", "ok.py"], cwd=str(repo_ig), check=True)
    subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@e.com", "commit", "-q", "-m", "init"], cwd=str(repo_ig), check=True)
    _write(repo_ig / "scripts" / "check_routes.py", "# LOCAL_PRIVATE_ROUTE_BODY\nraise SystemExit(1)\n")
    (repo_ig / "big.txt").write_text("BIG_SECRET_BODY\n" * 40000, encoding="utf-8")
    pack_ig = tmp_path / "v9_ig.md"
    rep_ig = rds_repo_audit.run_repo_audit(repo_ig, run_invariants=True, pack_out=pack_ig)
    assert rep_ig["ok"] is False and "LOCAL_PRIVATE_ROUTE_BODY" not in pack_ig.read_text(encoding="utf-8")
    assert rds_repo_pack._snippet(repo_ig, "big.txt", 1, text_cache={}) == ("", 0)
    assert rds_repo_pack._snippet(repo_ig, "big.txt", 1, text_cache=None) == ("", 0)

    # P1-2: chained argparse assign (`args = state["cfg"] = ap.parse_args()`) & `namespace=` -> 0 FP
    repo_ap = tmp_path / "v9_ap"
    _write(
        repo_ap / "cli_chain.py",
        """import argparse
def f_chain(argv=None):
    ap = argparse.ArgumentParser(); ap.add_argument("--width", type=int)
    state = {}; args = state["cfg"] = ap.parse_args(argv)
    return state["cfg"].width
def f_ns(argv=None):
    ap = argparse.ArgumentParser(); ap.add_argument("--height", type=int)
    ns = argparse.Namespace(); args = ap.parse_args(argv, namespace=ns)
    return ns.height
""",
    )
    assert rds_repo_audit.run_repo_audit(repo_ap)["ok"] is True

    # P1-3: PermissionError on Path.exists()/is_file() + os.walk onerror -> no crash, preserves secret_name & records unchecked
    repo_pe = tmp_path / "v9_pe"
    pe_tok = "sk-" + "P9" * 13
    pe_file = _write(repo_pe / f"{pe_tok}.py", "X = 1\n")
    orig_exists, orig_is_file = Path.exists, Path.is_file
    monkeypatch.setattr(Path, "exists", lambda self: (_ for _ in ()).throw(PermissionError(f"denied {self}")) if self == pe_file.resolve() else orig_exists(self))
    rep_pe1 = rds_repo_audit.run_repo_audit(repo_pe)
    monkeypatch.undo()
    assert rep_pe1["ok"] is False and rep_pe1["checked_summary"]["unreadable_count"] == 1
    assert any(d["code"] == "SECRET-TOKEN-LEAK" for d in rep_pe1["confirmed"])
    assert pe_tok not in json.dumps(rds_repo_scrub.scrub_json_obj(rep_pe1))

    monkeypatch.setattr(Path, "is_file", lambda self: (_ for _ in ()).throw(PermissionError(f"denied {self}")) if self == pe_file.resolve() else orig_is_file(self))
    rep_pe2 = rds_repo_audit.run_repo_audit(repo_pe)
    monkeypatch.undo()
    assert rep_pe2["ok"] is False and rep_pe2["checked_summary"]["unreadable_count"] == 1

    def _fake_walk(root, followlinks=False, onerror=None):
        if onerror is not None:
            onerror(PermissionError(13, "denied", str(Path(root) / f"dir_{pe_tok}")))
        yield str(root), [], []
    monkeypatch.setattr(os, "walk", _fake_walk)
    rep_wk = rds_repo_audit.run_repo_audit(repo_ap)
    monkeypatch.undo()
    assert any("Directory unreadable during filesystem walk" in u for u in rep_wk["unchecked"])
    assert pe_tok not in json.dumps(rep_wk)

    # P2-1, P2-2, P2-3: CR-only line count == 3; Markdown escaped space `[Guide](my\ file.md "title")`; distinct `not xml_ok` message
    repo_p2 = tmp_path / "v9_p2"
    repo_p2.mkdir()
    (repo_p2 / "cr.md").write_bytes(b"line1\rline2\rline3\r")
    _write(repo_p2 / "my file.md", "# OK\n")
    _write(repo_p2 / "index.md", '[Guide](my\\ file.md "title")\n')
    _write(repo_p2 / "tests" / "test_ok_invariant.py", "def test_ok():\n    assert True\n")
    rep_p2 = rds_repo_audit.run_repo_audit(repo_p2)
    assert rep_p2["ok"] is True
    cr_info = [x for x in rep_p2["largest_files"] if x["path"] == "cr.md"]
    assert cr_info and cr_info[0]["lines"] == 3
    assert not any(d["code"] == "BROKEN-DOC-LINK" for d in rep_p2["confirmed"])

    monkeypatch.setattr(subprocess, "run", lambda cmd, *a, **kw: subprocess.CompletedProcess(cmd, 0, stdout="", stderr="") if (any("import pytest" in str(t) for t in cmd) or any(isinstance(t, str) and t.startswith("--junitxml=") for t in cmd)) else orig_run(cmd, *a, **kw))
    rep_noxml = rds_repo_audit.run_repo_audit(repo_p2, run_invariants=True)
    monkeypatch.undo()
    assert any("without readable JUnit XML evidence" in u for u in rep_noxml["unchecked"])
    assert not any("0 executed non-skipped tests" in u for u in rep_noxml["unchecked"])


def test_v10_cross_stream_real_subproc_placeholder_filename_multi_inv_inrepo_symlink_multiparser_meta_and_junit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # P0-1: REAL dual-stream subprocess (`stdout="Authorization:"`, `stderr="Bearer <alpha>\n" + "x"*177`) -> 0 leak across all 4 outputs
    alpha = "AbCdEfGhIjKlMnO"
    hx = alpha.encode("utf-8").hex()
    repo_cs = tmp_path / "v10_cs"
    _write(
        repo_cs / "scripts" / "check_routes.py",
        f'import sys\nt = bytes.fromhex("{hx}").decode()\nsys.stdout.write("Authoriz" + "ation:")\nsys.stderr.write("Bearer " + t + "\\n" + "x" * 177)\nraise SystemExit(1)\n',
    )
    _write(
        repo_cs / "tests" / "test_cs_invariant.py",
        f'import sys\ndef test_cs():\n    t = bytes.fromhex("{hx}").decode()\n    sys.stdout.write("Authoriz" + "ation:")\n    sys.stderr.write("Bearer " + t + "\\n" + "x" * 177)\n    assert False\n',
    )
    pack_cs = tmp_path / "v10_cs.md"
    rep_cs = rds_repo_audit.run_repo_audit(repo_cs, run_invariants=True, pack_out=pack_cs)
    codes_cs = {d["code"] for d in rep_cs["confirmed"]}
    assert rep_cs["ok"] is False and {"INVARIANT-CHECK-FAILED", "INVARIANT-TEST-FAILED"} <= codes_cs
    for ch in (json.dumps(rep_cs), json.dumps(rds_repo_scrub.scrub_json_obj(rep_cs)), rds_repo_audit.format_report_text(rep_cs), pack_cs.read_text(encoding="utf-8")):
        assert alpha not in ch
    # Direct unit verification of exact 200-char tail truncation boundary in scrub_streams
    st_200 = rds_repo_scrub.scrub_streams("Authoriz" + "ation:", f"Bearer {alpha}\n" + "x" * 177)
    assert alpha not in st_200 and alpha not in st_200[-200:]

    # P0-2A: test filename with real token + `_placeholder` suffix MUST still be redacted (`is_test=False` on filenames)
    repo_ph = tmp_path / "v10_ph"
    ph_tok = "sk-" + "R4" * 13
    _write(repo_ph / "tests" / f"test_{ph_tok}_placeholder_invariant.py", "def test_ok():\n    assert True\n")
    pack_ph = tmp_path / "v10_ph.md"
    rep_ph = rds_repo_audit.run_repo_audit(repo_ph, pack_out=pack_ph)
    assert any(d["code"] == "SECRET-TOKEN-LEAK" and d["path"].startswith("<REDACTED_SECRET_PATH#") for d in rep_ph["confirmed"])
    for ch in (json.dumps(rep_ph), rds_repo_audit.format_report_text(rep_ph), pack_ph.read_text(encoding="utf-8")):
        assert ph_tok not in ch and "R4R4" not in ch

    # P0-2B: multi-candidate (2 invariant files) where surrogate-prefixed secret file fails AND pytest prints escaped safe_rel in summary
    repo_mc = tmp_path / "v10_mc"
    pass_f = _write(repo_mc / "tests" / "test_a_invariant.py", "def test_a():\n    assert True\n")
    sur_tok = "R4" * 13
    sur_name = "\udc80sk-" + sur_tok + "_placeholder_invariant.py"
    sur_path = repo_mc.resolve() / "tests" / sur_name
    safe_rel = rds_repo_scrub.safe_rel_key(f"tests/{sur_name}")
    orig_glob, orig_stay, orig_hlb, orig_run = Path.glob, rds_repo_audit._path_stays_inside, rds_repo_audit._has_link_below, subprocess.run
    monkeypatch.setattr(Path, "glob", lambda self, pat: [pass_f.resolve(), sur_path] if pat == "*invariant*.py" else orig_glob(self, pat))
    monkeypatch.setattr(rds_repo_audit, "_path_stays_inside", lambda p, r: True if p == sur_path else orig_stay(p, r))
    monkeypatch.setattr(rds_repo_audit, "_has_link_below", lambda p, r: False if p == sur_path else orig_hlb(p, r))
    def _mc_run(cmd, *a, **kw):
        if any(isinstance(t, str) and t.startswith("--junitxml=") for t in cmd):
            return subprocess.CompletedProcess(cmd, 1, stdout=f"short test summary info\nFAILED {safe_rel}::test_x\n", stderr="")
        if any("import pytest" in str(t) for t in cmd):
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return orig_run(cmd, *a, **kw)
    monkeypatch.setattr(subprocess, "run", _mc_run)
    pack_mc = tmp_path / "v10_mc.md"
    rep_mc = rds_repo_audit.run_repo_audit(repo_mc, run_invariants=True, pack_out=pack_mc)
    monkeypatch.undo()
    inv_mc = [d for d in rep_mc["confirmed"] if d["code"] == "INVARIANT-TEST-FAILED"]
    assert len(inv_mc) == 1 and inv_mc[0]["path"] == "<REDACTED_SECRET>"
    for ch in (json.dumps(rep_mc), json.dumps(rds_repo_scrub.scrub_json_obj(rep_mc)), rds_repo_audit.format_report_text(rep_mc), pack_mc.read_text(encoding="utf-8")):
        assert sur_tok not in ch and "R4R4" not in ch and "\\x80sk-" not in ch

    # P1-1: in-repo symlink pointing to gitignored private/local.py MUST be skipped and NEVER enter dossier
    repo_sl = tmp_path / "v10_sl"
    repo_sl.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=str(repo_sl), check=True)
    _write(repo_sl / ".gitignore", "private/\n")
    _write(repo_sl / "ok.py", "X = 1\n")
    priv_f = _write(repo_sl / "private" / "local.py", "# PRIVATE_GITIGNORED_BODY\ndef broken(:\n")
    vis_f = repo_sl / "visible.py"
    used_real_symlink = False
    try:
        os.symlink(priv_f, vis_f)
        used_real_symlink = True
    except OSError:
        _write(vis_f, "# PRIVATE_GITIGNORED_BODY\ndef broken(:\n")
    subprocess.run(["git", "add", ".gitignore", "ok.py", "visible.py"], cwd=str(repo_sl), check=True)
    subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@e.com", "commit", "-q", "-m", "init"], cwd=str(repo_sl), check=True)
    if not used_real_symlink:
        orig_isl = rds_repo_scrub.is_link_or_junction
        monkeypatch.setattr(rds_repo_scrub, "is_link_or_junction", lambda p, **_kw: True if p.resolve() == vis_f.resolve() else orig_isl(p, **_kw))
    pack_sl = tmp_path / "v10_sl.md"
    rep_sl = rds_repo_audit.run_repo_audit(repo_sl, pack_out=pack_sl)
    monkeypatch.undo()
    assert rep_sl["ok"] is True and any(s["path"] == "visible.py" and s["reason"] == "symlink_skipped" for s in rep_sl["skipped_files"])
    assert "PRIVATE_GITIGNORED_BODY" not in pack_sl.read_text(encoding="utf-8")

    # P1-2: multi-parser with untracked `ap.parse_args(rest).width` -> 0 Confirmed FP; single-parser bug still caught
    repo_mp = tmp_path / "v10_mp"
    _write(
        repo_mp / "multi_cli.py",
        """import argparse
def main(argv=None):
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("--config")
    args, rest = pre.parse_known_args(argv)
    ap = argparse.ArgumentParser()
    ap.add_argument("--width", type=int)
    return args.config, ap.parse_args(rest).width
""",
    )
    assert rds_repo_audit.run_repo_audit(repo_mp)["ok"] is True

    # P1-3: PermissionError on scripts/check_routes.py `is_file()`, tests/ `is_dir()`, and Markdown `cand.exists()` -> 0 crashes, recorded in unchecked
    repo_perm = tmp_path / "v10_perm"
    cr_f = _write(repo_perm / "scripts" / "check_routes.py", "raise SystemExit(0)\n")
    _write(repo_perm / "docs" / "target.md", "# ok\n")
    _write(repo_perm / "README.md", "[T](docs/target.md)\n")
    (repo_perm / "tests").mkdir()
    orig_is_file, orig_is_dir, orig_exists = Path.is_file, Path.is_dir, Path.exists
    monkeypatch.setattr(Path, "is_file", lambda self: (_ for _ in ()).throw(PermissionError("denied")) if self == cr_f.resolve() else orig_is_file(self))
    monkeypatch.setattr(Path, "is_dir", lambda self: (_ for _ in ()).throw(PermissionError("denied")) if self == (repo_perm / "tests").resolve() else orig_is_dir(self))
    monkeypatch.setattr(Path, "exists", lambda self: (_ for _ in ()).throw(PermissionError("denied")) if self == (repo_perm / "docs" / "target.md").resolve() else orig_exists(self))
    rep_perm = rds_repo_audit.run_repo_audit(repo_perm, run_invariants=True)
    monkeypatch.undo()
    assert rep_perm["ok"] is True
    assert any("scripts/check_routes.py unreadable" in u for u in rep_perm["unchecked"])
    assert any("tests/ invariant discovery failed" in u for u in rep_perm["unchecked"])
    assert any("Markdown link target unreadable" in u for u in rep_perm["unchecked"])

    # P1-4: non-JUnit XML `<diagnostic tests="1"/>` with rc=0 MUST NOT be certified in `invariants_executed`
    repo_nj = tmp_path / "v10_nj"
    _write(repo_nj / "tests" / "test_nj_invariant.py", "def test_ok():\n    assert True\n")
    def _non_junit(cmd, *a, **kw):
        for tok in cmd:
            if isinstance(tok, str) and tok.startswith("--junitxml="):
                Path(tok.split("=", 1)[1]).write_text('<diagnostic tests="1"/>', encoding="utf-8")
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        if any("import pytest" in str(t) for t in cmd):
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return orig_run(cmd, *a, **kw)
    monkeypatch.setattr(subprocess, "run", _non_junit)
    rep_nj = rds_repo_audit.run_repo_audit(repo_nj, run_invariants=True)
    monkeypatch.undo()
    assert rep_nj["checked_summary"]["invariants_executed"] == []
    assert any("JUnit XML unreadable" in u for u in rep_nj["unchecked"])
    assert any("without readable JUnit XML evidence" in u for u in rep_nj["unchecked"])


def test_v11_overlapping_streams_posix_match_check_routes_sec_git_enum_fail_intermixed_resolve_perm_and_junit_neg(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # P0-1: overlapping multi-line Authorization in stdout + Bearer <alpha> in stderr (exact 236-char boundary)
    alpha = "AbCdEfGhIjKlMnO"
    ov_out = "Authoriz" + "ation:\nBearer Aaaa | Authoriz" + "ation:"
    ov_err = f"Bearer {alpha}\n" + "x" * 177
    ov_res = rds_repo_scrub.scrub_streams(ov_out, ov_err)
    assert alpha not in ov_res and "Aaaa" not in ov_res and alpha not in ov_res[:240] and alpha not in ov_res[-200:]
    hx, hx_a = alpha.encode("utf-8").hex(), b"Aaaa".hex()
    repo_ov = tmp_path / "v11_ov"
    _write(
        repo_ov / "scripts" / "check_routes.py",
        f'import sys\nt, a = bytes.fromhex("{hx}").decode(), bytes.fromhex("{hx_a}").decode()\nsys.stdout.write("Authoriz" + "ation:\\nBearer " + a + " | Authoriz" + "ation:")\nsys.stderr.write("Bearer " + t + "\\n" + "x" * 177)\nraise SystemExit(1)\n',
    )
    pack_ov = tmp_path / "v11_ov.md"
    rep_ov = rds_repo_audit.run_repo_audit(repo_ov, run_invariants=True, pack_out=pack_ov)
    for ch in (json.dumps(rep_ov), json.dumps(rds_repo_scrub.scrub_json_obj(rep_ov)), rds_repo_audit.format_report_text(rep_ov), pack_ov.read_text(encoding="utf-8")):
        assert alpha not in ch and "Aaaa" not in ch

    # P0-2B: POSIX-safe node matching on escaped `\x80sk-...` AND check_routes output suppression when repo has secret filename
    sur_tok = "R4" * 13
    raw_r = f"tests/\udc80sk-{sur_tok}_placeholder_invariant.py"
    safe_r = rds_repo_scrub.safe_rel_key(raw_r)
    assert rds_repo_audit._match_inv_node(safe_r, raw_r, safe_r) is True
    assert rds_repo_audit._match_inv_node(safe_r.replace("/", "\\"), raw_r, safe_r) is True

    repo_cr = tmp_path / "v11_cr_sec"
    _write(repo_cr / "tests" / f"test_sk-{sur_tok}_placeholder_invariant.py", "def test_ok():\n    assert True\n")
    _write(repo_cr / "scripts" / "check_routes.py", "raise SystemExit(1)\n")
    orig_run = subprocess.run
    def _cr_escaped(cmd, *a, **kw):
        if any("check_routes.py" in str(t) for t in cmd):
            return subprocess.CompletedProcess(cmd, 1, stdout=f"broken ref in {safe_r}", stderr="")
        if any(isinstance(t, str) and t.startswith("--junitxml=") for t in cmd):
            return subprocess.CompletedProcess(cmd, 2, stdout=f"ERROR collecting {safe_r}", stderr="")
        return orig_run(cmd, *a, **kw)
    monkeypatch.setattr(subprocess, "run", _cr_escaped)
    pack_cr = tmp_path / "v11_cr_sec.md"
    rep_cr = rds_repo_audit.run_repo_audit(repo_cr, run_invariants=True, pack_out=pack_cr)
    monkeypatch.undo()
    for ch in (json.dumps(rep_cr), rds_repo_audit.format_report_text(rep_cr), pack_cr.read_text(encoding="utf-8")):
        assert sur_tok not in ch and "R4R4" not in ch and "\\x80sk-" not in ch

    # P0-3 & P1-1 uncached _snippet: git ls-files failure in confirmed git repo MUST NOT walk private/ into dossier
    repo_gf = tmp_path / "v11_gitfail"
    repo_gf.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=str(repo_gf), check=True)
    _write(repo_gf / ".gitignore", "private/\n")
    _write(repo_gf / "ok.py", "X = 1\n")
    priv_f = _write(repo_gf / "private" / "local.py", "# PRIVATE_GITIGNORED_BODY\ndef broken(:\n")
    subprocess.run(["git", "add", ".gitignore", "ok.py"], cwd=str(repo_gf), check=True)
    subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@e.com", "commit", "-q", "-m", "init"], cwd=str(repo_gf), check=True)
    orig_co = subprocess.check_output
    monkeypatch.setattr(subprocess, "check_output", lambda cmd, *a, **kw: (_ for _ in ()).throw(subprocess.TimeoutExpired(cmd, 15)) if "ls-files" in cmd else orig_co(cmd, *a, **kw))
    pack_gf = tmp_path / "v11_gitfail.md"
    rep_gf = rds_repo_audit.run_repo_audit(repo_gf, pack_out=pack_gf)
    monkeypatch.undo()
    assert rep_gf["ok"] is False and rep_gf.get("source_mode") == "git_ls_files_failed" and "usage_error" in rep_gf
    assert not pack_gf.exists()
    # Direct uncached _snippet rejection on in-repo symlink
    vis_f = repo_gf / "visible.py"
    try:
        os.symlink(priv_f, vis_f)
    except OSError:
        _write(vis_f, "# PRIVATE_GITIGNORED_BODY\n")
        orig_isl = rds_repo_scrub.is_link_or_junction
        monkeypatch.setattr(rds_repo_scrub, "is_link_or_junction", lambda p, **_kw: True if p.resolve() == vis_f.resolve() else orig_isl(p, **_kw))
    assert rds_repo_pack._snippet(repo_gf, "visible.py", 1, text_cache=None) == ("", 0)
    monkeypatch.undo()

    # P1-2: parse_intermixed_args() multi-parser -> 0 Confirmed FP
    repo_im = tmp_path / "v11_im"
    _write(
        repo_im / "cli_im.py",
        """import argparse
def main(argv=None):
    pre = argparse.ArgumentParser(add_help=False); pre.add_argument("--config")
    args, rest = pre.parse_known_intermixed_args(argv)
    ap = argparse.ArgumentParser(); ap.add_argument("--width", type=int)
    return args.config, ap.parse_intermixed_args(rest).width
""",
    )
    assert rds_repo_audit.run_repo_audit(repo_im)["ok"] is True

    # P1-3: PermissionError during Path.resolve() inside path_stays_inside -> Unchecked, NOT Confirmed BROKEN-DOC-LINK
    repo_rp = tmp_path / "v11_rp"
    tgt = _write(repo_rp / "docs" / "target.md", "# ok\n")
    _write(repo_rp / "README.md", "[T](docs/target.md)\n")
    orig_res = Path.resolve
    monkeypatch.setattr(Path, "resolve", lambda self, *a, **kw: (_ for _ in ()).throw(PermissionError("denied")) if str(self).endswith("target.md") else orig_res(self, *a, **kw))
    rep_rp = rds_repo_audit.run_repo_audit(repo_rp)
    monkeypatch.undo()
    assert not any(d["code"] == "BROKEN-DOC-LINK" for d in rep_rp["confirmed"])
    assert any("Markdown link target unreadable" in u for u in rep_rp["unchecked"])

    # P1-4: negative JUnit counts canceling across suites/attrs and nested <testsuite> MUST be rejected
    for bad_xml in (
        '<testsuites><testsuite tests="-1"/><testsuite tests="2"/></testsuites>',
        '<testsuite tests="1" failures="1" errors="-1"/>',
        '<testsuites><testsuite tests="1"><testsuite tests="1"/></testsuite></testsuites>',
    ):
        xp = tmp_path / "bad_junit.xml"
        xp.write_text(bad_xml, encoding="utf-8")
        with pytest.raises(ValueError):
            rds_repo_audit._junit_counts(xp)


def test_v12_slash_overlap_gitignored_inv_probe_subdir_revparse_intermixed_controls_lstat_and_junit_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # P0-1: slash-overlapping auth header both same-line and cross-stream (236 chars)
    alpha, hdr_k, b_kw = "AbCdEfGhIjKlMnO", "Authoriz" + "ation", "Be" + "arer"
    same_ln = f"{hdr_k}: {b_kw} Aaaa/{hdr_k}: {b_kw} {alpha}"
    assert alpha not in rds_repo_scrub.scrub_secrets(same_ln)[0]
    a_ov, b_ov = f"{hdr_k}:\n{b_kw} Aaaa/{hdr_k}:", f"{b_kw} {alpha}\n" + "x" * 177
    res_ov = rds_repo_scrub.scrub_streams(a_ov, b_ov)
    assert alpha not in res_ov and "Aaaa" not in res_ov and alpha not in res_ov[:240] and alpha not in res_ov[-200:]
    hx, hx_a = alpha.encode("utf-8").hex(), b"Aaaa".hex()
    repo_sl = tmp_path / "v12_slash"
    _write(
        repo_sl / "scripts" / "check_routes.py",
        f'import sys\nt, a = bytes.fromhex("{hx}").decode(), bytes.fromhex("{hx_a}").decode()\nsys.stdout.write("Authoriz" + "ation:\\nBearer " + a + "/Authoriz" + "ation:")\nsys.stderr.write("Bearer " + t + "\\n" + "x" * 177)\nraise SystemExit(1)\n',
    )
    pack_sl = tmp_path / "v12_slash.md"
    rep_sl = rds_repo_audit.run_repo_audit(repo_sl, run_invariants=True, pack_out=pack_sl)
    for ch in (json.dumps(rep_sl), json.dumps(rds_repo_scrub.scrub_json_obj(rep_sl)), rds_repo_audit.format_report_text(rep_sl), pack_sl.read_text(encoding="utf-8")):
        assert alpha not in ch and "Aaaa" not in ch

    # P0-2B: gitignored secret invariant file triggers check_routes AND pytest probe suppression + `\x80sk-` lexical scrub
    sur_tok = "R4" * 13
    safe_r = rds_repo_scrub.safe_rel_key(f"tests/\udc80sk-{sur_tok}_invariant.py")
    assert sur_tok not in rds_repo_scrub.scrub_secrets(f"err in {safe_r}")[0]
    repo_gi = tmp_path / "v12_gi"
    repo_gi.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=str(repo_gi), check=True)
    _write(repo_gi / ".gitignore", "tests/\n")
    _write(repo_gi / "scripts" / "check_routes.py", "raise SystemExit(1)\n")
    subprocess.run(["git", "add", ".gitignore", "scripts/check_routes.py"], cwd=str(repo_gi), check=True)
    subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@e.com", "commit", "-q", "-m", "init"], cwd=str(repo_gi), check=True)
    _write(repo_gi / "tests" / f"test_sk-{sur_tok}_invariant.py", "def test_x():\n    assert True\n")
    orig_run = subprocess.run
    def _gi_run(cmd, *a, **kw):
        if any("check_routes.py" in str(t) for t in cmd): return subprocess.CompletedProcess(cmd, 1, stdout=f"PLAIN_CR_DIAG {safe_r}", stderr="")
        if any("import pytest" in str(t) for t in cmd): return subprocess.CompletedProcess(cmd, 1, stdout="", stderr=f"PLAIN_PROBE_DIAG {safe_r}")
        return orig_run(cmd, *a, **kw)
    monkeypatch.setattr(subprocess, "run", _gi_run)
    pack_gi = tmp_path / "v12_gi.md"
    rep_gi = rds_repo_audit.run_repo_audit(repo_gi, run_invariants=True, pack_out=pack_gi)
    monkeypatch.undo()
    for ch in (json.dumps(rep_gi), rds_repo_audit.format_report_text(rep_gi), pack_gi.read_text(encoding="utf-8")):
        assert sur_tok not in ch and "R4R4" not in ch and "\\x80sk-" not in ch and "PLAIN_CR_DIAG" not in ch and "PLAIN_PROBE_DIAG" not in ch
    assert sur_tok not in rds_repo_scrub.scrub_secrets(f"path=\\udc80sk-{sur_tok}")[0]

    # P0-3: Git SUBDIRECTORY (`R/pkg`) with rev-parse timeout (and full git failure) MUST NOT walk gitignored `private/local.py`
    repo_top = tmp_path / "v12_sub"
    repo_top.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=str(repo_top), check=True)
    _write(repo_top / ".gitignore", "pkg/private/\n")
    _write(repo_top / "pkg" / "ok.py", "X = 1\n")
    _write(repo_top / "pkg" / "private" / "local.py", "# PRIVATE_SUBDIR_BODY\ndef broken(:\n")
    subprocess.run(["git", "add", ".gitignore", "pkg/ok.py"], cwd=str(repo_top), check=True)
    subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@e.com", "commit", "-q", "-m", "init"], cwd=str(repo_top), check=True)
    orig_co = subprocess.check_output
    monkeypatch.setattr(subprocess, "check_output", lambda cmd, *a, **kw: (_ for _ in ()).throw(subprocess.TimeoutExpired(cmd, 10)) if "rev-parse" in cmd else orig_co(cmd, *a, **kw))
    pack_sub1 = tmp_path / "v12_sub1.md"
    rep_sub1 = rds_repo_audit.run_repo_audit(repo_top / "pkg", pack_out=pack_sub1)
    assert rep_sub1["ok"] is True and rep_sub1["source_mode"] == "git_ls_files" and "PRIVATE_SUBDIR_BODY" not in pack_sub1.read_text(encoding="utf-8")
    monkeypatch.setattr(subprocess, "check_output", lambda cmd, *a, **kw: (_ for _ in ()).throw(subprocess.TimeoutExpired(cmd, 10)))
    pack_sub2 = tmp_path / "v12_sub2.md"
    rep_sub2 = rds_repo_audit.run_repo_audit(repo_top / "pkg", pack_out=pack_sub2)
    monkeypatch.undo()
    assert rep_sub2["ok"] is False and rep_sub2.get("source_mode") == "git_ls_files_failed" and not pack_sub2.exists()

    # P1-2: discriminating intermixed controls (parse_known_args + inline parse_intermixed_args -> 0 FP; unused parse_intermixed_args -> 1 Confirmed)
    repo_ic = tmp_path / "v12_ic"
    _write(repo_ic / "ok_mix.py", "import argparse\ndef f(argv=None):\n    p1 = argparse.ArgumentParser(add_help=False); p1.add_argument('--cfg')\n    a, rest = p1.parse_known_args(argv)\n    p2 = argparse.ArgumentParser(); p2.add_argument('--width', type=int)\n    return a.cfg, p2.parse_intermixed_args(rest).width\n")
    _write(repo_ic / "bad_mix.py", "import argparse\ndef f(argv=None):\n    ap = argparse.ArgumentParser(); ap.add_argument('--used'); ap.add_argument('--width', type=int)\n    args = ap.parse_intermixed_args(argv); return args.used\n")
    rep_ic = rds_repo_audit.run_repo_audit(repo_ic)
    unused_ic = [(d["path"], d["message"]) for d in rep_ic["confirmed"] if d["code"] == "UNUSED-ARGPARSE-FLAG"]
    assert len(unused_ic) == 1 and unused_ic[0][0] == "bad_mix.py" and "`width`" in unused_ic[0][1]

    # P1-3 symmetry: lstat PermissionError on Markdown link target -> Unchecked, NOT Confirmed BROKEN-DOC-LINK
    repo_ls = tmp_path / "v12_lstat"
    _write(repo_ls / "docs" / "target.md", "# ok\n")
    _write(repo_ls / "README.md", "[T](docs/target.md)\n")
    orig_lstat = os.lstat
    monkeypatch.setattr(os, "lstat", lambda p, *a, **kw: (_ for _ in ()).throw(PermissionError("denied")) if str(p).endswith("target.md") else orig_lstat(p, *a, **kw))
    rep_ls = rds_repo_audit.run_repo_audit(repo_ls)
    monkeypatch.undo()
    assert not any(d["code"] == "BROKEN-DOC-LINK" for d in rep_ls["confirmed"])
    assert any("Markdown link target unreadable" in u for u in rep_ls["unchecked"])

    # P1-4: contradictory JUnit XML (`failures="0"` with `<testcase><failure/></testcase>`, and `skipped > tests`) MUST raise ValueError
    for bad_xml in (
        '<testsuite tests="1" skipped="0" failures="0" errors="0"><testcase name="t"><failure message="x"/></testcase></testsuite>',
        '<testsuite tests="1" skipped="2" failures="0" errors="0"/>',
    ):
        xp = tmp_path / "contra_junit.xml"
        xp.write_text(bad_xml, encoding="utf-8")
        with pytest.raises(ValueError):
            rds_repo_audit._junit_counts(xp)


def test_v13_bearer_overlap_lstat_ancestor_git_failclosed_and_junit_root_and_kind_consistency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # P0-1: overlapping standalone bearer token across direct + 4 real-subproc outputs
    b_tok, hdr_k, b_kw = "Q" * 24, "Authoriz" + "ation", "Be" + "arer"
    a_ov = f"{hdr_k}: {b_kw} Aaaa/{b_kw}"
    assert rds_repo_scrub.secret_lines_in_text(f"{a_ov}\n{b_tok}") == {1, 2}
    assert b_tok not in rds_repo_scrub.scrub_streams(a_ov, b_tok)
    hx_b, hx_a = b_tok.encode("utf-8").hex(), b"Aaaa".hex()
    repo_bo = tmp_path / "v13_bo"
    _write(
        repo_bo / "scripts" / "check_routes.py",
        f'import sys\nb, a = bytes.fromhex("{hx_b}").decode(), bytes.fromhex("{hx_a}").decode()\nsys.stdout.write("Authoriz" + "ation: Be" + "arer " + a + "/Be" + "arer")\nsys.stderr.write(b)\nraise SystemExit(1)\n',
    )
    pack_bo = tmp_path / "v13_bo.md"
    rep_bo = rds_repo_audit.run_repo_audit(repo_bo, run_invariants=True, pack_out=pack_bo)
    for ch in (json.dumps(rep_bo), json.dumps(rds_repo_scrub.scrub_json_obj(rep_bo)), rds_repo_audit.format_report_text(rep_bo), pack_bo.read_text(encoding="utf-8")):
        assert b_tok not in ch and "Aaaa" not in ch

    # P0-3: os.lstat PermissionError on ancestor `.git` MUST fail-closed (never invoke _walk_pruned, no dossier)
    repo_lg = tmp_path / "v13_lgit"
    _write(repo_lg / "ok.py", "X = 1\n")
    walk_called = []
    orig_lstat, orig_walk = os.lstat, rds_repo_audit._walk_pruned
    monkeypatch.setattr(rds_repo_audit, "_walk_pruned", lambda r: (walk_called.append(r), orig_walk(r))[1])
    monkeypatch.setattr(os, "lstat", lambda p, *a, **kw: (_ for _ in ()).throw(PermissionError("denied")) if str(p).endswith(".git") else orig_lstat(p, *a, **kw))
    monkeypatch.setattr(subprocess, "check_output", lambda cmd, *a, **kw: (_ for _ in ()).throw(subprocess.TimeoutExpired(cmd, 10)))
    pack_lg = tmp_path / "v13_lgit.md"
    rep_lg = rds_repo_audit.run_repo_audit(repo_lg, pack_out=pack_lg)
    monkeypatch.undo()
    assert not walk_called and rep_lg["ok"] is False and rep_lg.get("source_mode") == "git_ls_files_failed" and not pack_lg.exists()

    # P1-4: <testsuites> root count contradiction & failure/error swap MUST raise ValueError
    for bad_xml in (
        '<testsuites tests="1" failures="1" errors="0"><testsuite tests="1" failures="0" errors="0"><testcase name="demo"/></testsuite></testsuites>',
        '<testsuite tests="1" skipped="0" failures="1" errors="0"><testcase name="x"><error message="e"/></testcase></testsuite>',
    ):
        xp = tmp_path / "bad_v13.xml"
        xp.write_text(bad_xml, encoding="utf-8")
        with pytest.raises(ValueError):
            rds_repo_audit._junit_counts(xp)
