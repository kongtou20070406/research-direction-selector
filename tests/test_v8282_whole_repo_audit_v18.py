"""v8.28.2 whole-repo audit adversarial regressions (v18: overlapping anchors, auth-dict concat, TokenError, fn redaction, O(N))."""

from __future__ import annotations

import json, subprocess, sys, time  # noqa: E401
from pathlib import Path

import pytest

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path: sys.path.insert(0, str(SCRIPTS))
import rds_repo_audit, rds_repo_scrub  # noqa: E401, E402


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_v18_overlap_anchor_auth_dict_concat_tokenerr_fn_redaction_and_linear_perf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # P0-1: Overlapping anchors (`["AKI", "AIza", Q*30]`) + exact 200-char tail truncation across all 4 outputs
    tail30 = "Q" * 30
    assert rds_repo_scrub._buf_has_secret(["AKI", "AIza", tail30], is_test=False)
    assert not rds_repo_scrub._buf_has_secret(["AKI", "AIza", "1234567890" + "Q" * 20], is_test=True)
    assert rds_repo_scrub._buf_has_secret(["%41", "%73%6b%2d", "Q" * 24], is_test=False)
    msg_200 = f"AssertionError: can't\n> TOK = \"AKI\" \"AIza\" '{tail30}'\n" + "x" * 168
    assert msg_200[-200:].startswith(tail30)
    assert tail30 not in rds_repo_scrub.scrub_streams("", msg_200)

    repo_ov = tmp_path / "v18_ov"
    _write(repo_ov / "tests" / "test_ov_invariant.py", "def test_ok():\n    assert True\n")
    orig_run = subprocess.run
    def _ov_run(cmd, *a, **kw):
        if any(isinstance(t, str) and t.startswith("--junitxml=") for t in cmd): return subprocess.CompletedProcess(cmd, 1, stdout="", stderr=msg_200)
        if any("import pytest" in str(t) for t in cmd): return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return orig_run(cmd, *a, **kw)
    monkeypatch.setattr(subprocess, "run", _ov_run)
    pack_ov = tmp_path / "v18_ov.md"
    rep_ov = rds_repo_audit.run_repo_audit(repo_ov, run_invariants=True, pack_out=pack_ov)
    monkeypatch.undo()
    assert any(d["code"] == "INVARIANT-TEST-FAILED" for d in rep_ov["confirmed"])
    for ch in (json.dumps(rep_ov), json.dumps(rds_repo_scrub.scrub_json_obj(rep_ov)), rds_repo_audit.format_report_text(rep_ov), pack_ov.read_text(encoding="utf-8")):
        assert tail30 not in ch

    # P0-2: Authorization dict key / multi-line parenthesized / assignment + implicit string-concat Bearer value + negative controls
    hdr_k, b_pfx = "Authoriz" + "ation", "Be" + "arer "
    tok_a, tok_b = "AbCdEfGhIjKlMnO", "ZyXwVuTsRqPoNmL"
    repo_au = tmp_path / "v18_auth"
    _write(
        repo_au / "auth_concat.py",
        f'headers = {{"{hdr_k}": "{b_pfx}" \'{tok_a}\'}}\ntry: pass\nexcept Exception: pass\n',
    )
    _write(
        repo_au / "auth_ml.py",
        f'headers = {{\n    "{hdr_k}": (\n        "{b_pfx}"\n        \'{tok_b}\'\n    )\n}}\ntry: pass\nexcept Exception: pass\n',
    )
    _write(repo_au / "prose_ok.py", f'msg = "See {b_pfx}authentication. " "Also {b_pfx}documentation."\nheaders = {{"{hdr_k}": "{b_pfx}" + token}}\nother = {{"{hdr_k}": "Basic " "{tok_a}"}}\n')
    pack_au = tmp_path / "v18_auth.md"
    rep_au = rds_repo_audit.run_repo_audit(repo_au, pack_out=pack_au)
    triples_au = {(d["code"], d["path"], d["line"]) for d in rep_au["confirmed"]}
    assert ("SECRET-TOKEN-LEAK", "auth_concat.py", 1) in triples_au
    assert {("SECRET-TOKEN-LEAK", "auth_ml.py", 2), ("SECRET-TOKEN-LEAK", "auth_ml.py", 3), ("SECRET-TOKEN-LEAK", "auth_ml.py", 4)} <= triples_au
    assert not any(d["path"] == "prose_ok.py" for d in rep_au["confirmed"])
    assert rds_repo_scrub.secret_lines_in_text(f'{hdr_k} = "{b_pfx}" \'{tok_a}\'\n') == {1}
    assert rds_repo_scrub.secret_lines_in_text(f'headers = {{"{hdr_k}": "{b_pfx}" "placeholder"}}\n', is_test=True) == set()
    for ch in (json.dumps(rep_au), json.dumps(rds_repo_scrub.scrub_json_obj(rep_au)), rds_repo_audit.format_report_text(rep_au), pack_au.read_text(encoding="utf-8")):
        assert tok_a not in ch and tok_b not in ch

    # Standalone TokenError multi-line recovery
    q24 = "Q" * 24
    bad_tok = f'x = \'unclosed\nap.add_argument("--x" "sk-"\n                "{q24}")\n'
    assert rds_repo_scrub.py_concat_secret_lines(bad_tok, is_test=False) == {2, 3}
    repo_te = tmp_path / "v18_te"
    _write(repo_te / "bad_tok.py", bad_tok)
    pack_te = tmp_path / "v18_te.md"
    rep_te = rds_repo_audit.run_repo_audit(repo_te, pack_out=pack_te)
    triples_te = {(d["code"], d["path"], d["line"]) for d in rep_te["confirmed"]}
    assert {("SECRET-TOKEN-LEAK", "bad_tok.py", 2), ("SECRET-TOKEN-LEAK", "bad_tok.py", 3)} <= triples_te
    for ch in (json.dumps(rep_te), json.dumps(rds_repo_scrub.scrub_json_obj(rep_te)), rds_repo_audit.format_report_text(rep_te), pack_te.read_text(encoding="utf-8")):
        assert q24 not in ch

    # P1-2: Raw report function-name sanitization across PARITY, CAUSAL, DUPLICATE-HELPER, and SyntaxError msg
    r24, s24, t24 = "R" * 24, "S" * 24, "T" * 24
    fn_p, fn_c, fn_d, arg_t = f"check_parity_hf_{q24}", f"check_causal_hf_{r24}", f"dup_helper_hf_{s24}", f"hf_{t24}"
    dup_body = f"def {fn_d}(a, b):\n    x = a + b\n    y = x * 2\n    z = y - 1\n    w = z + a\n    u = w * b\n    return u\n"
    repo_fn = tmp_path / "v18_fn"
    _write(
        repo_fn / "parity_guard.py",
        f"def {fn_p}(yr, yc):\n    if yr.requires_grad and yc.requires_grad:\n        return 0\n    return 1\n\n"
        f"def {fn_c}(y):\n    y.sum().backward()\n    return 0\n\n" + dup_body,
    )
    _write(repo_fn / "parity_guard2.py", dup_body)
    _write(repo_fn / "dup_arg_syn.py", f"# coding: {arg_t}\nx = 1\n")
    pack_fn = tmp_path / "v18_fn.md"
    rep_fn = rds_repo_audit.run_repo_audit(repo_fn, pack_out=pack_fn)
    susp_codes = {s["code"] for s in rep_fn["suspicions"]}
    assert {"PARITY-SILENT-DETACH-SKIP", "CAUSAL-UNWEIGHTED-SUM", "DUPLICATE-HELPER"} <= susp_codes
    assert any(d["code"] == "PYTHON-SYNTAX-ERROR" and "<REDACTED_SECRET>" in d["message"] for d in rep_fn["confirmed"])
    for ch in (json.dumps(rep_fn), json.dumps(rds_repo_scrub.scrub_json_obj(rep_fn)), rds_repo_audit.format_report_text(rep_fn), pack_fn.read_text(encoding="utf-8")):
        for tok in (q24, r24, s24, t24): assert tok not in ch

    # P1-1: O(N) linear-time sanity check on both former quadratic counterexamples
    t0 = time.perf_counter()
    assert not rds_repo_scrub._buf_has_secret(["a", "sk-!"] * 2000, is_test=False)
    assert not rds_repo_scrub._buf_has_secret(["a"] * 2000 + ["%"], is_test=False)
    assert (time.perf_counter() - t0) < 1.5
