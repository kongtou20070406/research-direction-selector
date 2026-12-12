"""v8.28.2 whole-repo audit v33 regressions closing all 19 Astra v32 findings + N/2N/4N scaling checks."""
from __future__ import annotations

import json, subprocess, sys, time  # noqa: E401
from pathlib import Path

import pytest

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path: sys.path.insert(0, str(SCRIPTS))
import rds_cli, rds_repo_audit, rds_repo_pyast, rds_repo_pysec, rds_repo_scrub  # noqa: E401, E402


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _assert_4out(rep: dict, pack_p: Path, *toks: str) -> None:
    for ch in (json.dumps(rep), json.dumps(rds_repo_scrub.scrub_json_obj(rep)), rds_repo_audit.format_report_text(rep), pack_p.read_text(encoding="utf-8")):
        for tok in toks: assert tok not in ch


def _mock_pytest_stderr(monkeypatch: pytest.MonkeyPatch, msg: str) -> None:
    orig_run = subprocess.run
    def _run(cmd, *a, **kw):
        if any(isinstance(t, str) and t.startswith("--junitxml=") for t in cmd): return subprocess.CompletedProcess(cmd, 1, stdout="", stderr=msg)
        if any("import pytest" in str(t) for t in cmd): return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return orig_run(cmd, *a, **kw)
    monkeypatch.setattr(subprocess, "run", _run)


def test_v33_astra_v32_regressions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    assert callable(rds_repo_pysec.py_concat_secret_lines) and callable(rds_repo_pyast._scan_python_ast)
    hdr_k, b_pfx, q24, tok = "Authoriz" + "ation", "Be" + "arer ", "Q" * 24, "AbCd"
    # P0-01..03 end-to-end pack redaction + 0-FP guards
    for idx, (src, marker) in enumerate((
        (f'key = f"sk-{{\'{q24}\':{{\'s\'}}}}"\n', q24),
        (f'key = f"sk-{{\'{q24}\':>1s}}"\n', q24),
        (f'xs = ()\n*[{hdr_k.lower()}], = (*xs, "{b_pfx}{tok}", *xs)\n', tok),
        (f'h = {{"{hdr_k}": "{b_pfx}" + (None or "{tok}")}}\n', tok),
        (f'h = {{"{hdr_k}": ("Basic " if False else "{b_pfx}") + "{tok}"}}\n', tok),
        (f'h = {{"{hdr_k}": ("Basic " if flag else "{b_pfx}") + "{tok}"}}\n', tok),
        (f'h = {{"{hdr_k}": "{b_pfx}" + (tok_v or "{tok}")}}\n', tok),
    )):
        repo = tmp_path / f"v33_p0_{idx}"; _write(repo / "demo.py", src + "try: pass\nexcept Exception: pass\n")
        pack = tmp_path / f"v33_p0_{idx}.md"; rep = rds_repo_audit.run_repo_audit(repo, pack_out=pack)
        assert rep["ok"] is False and any(d["code"] == "SECRET-TOKEN-LEAK" for d in rep["confirmed"]); _assert_4out(rep, pack, marker)
    # P0-01 padding/truncation & P1-01 truthy-and dead operand 0-FP
    assert rds_repo_scrub.secret_lines_in_text(f'key = f"sk-{{\'{q24}\':>30s}}"\n') == set()
    assert rds_repo_scrub.secret_lines_in_text(f'key = f"sk-{{\'{q24}\':.10s}}"\n') == set()
    assert rds_repo_scrub.secret_lines_in_text(f'h = {{"{hdr_k}": ("{b_pfx}" + "guide") and "Basic local"}}\n') == set()
    # P0-04 budget exhaustion + 200-char tail truncation
    msg_p04 = "E       AssertionError: bad value\n" * 12 + f'E       key = ("sk-" +\nE              (saved := "{q24}"))\n' + "x" * 172
    assert msg_p04[-200:].startswith(q24) and rds_repo_scrub.secret_lines_in_text(msg_p04) == {13, 14} and q24 not in rds_repo_scrub.scrub_streams("", msg_p04)
    repo_04 = tmp_path / "v33_p04"; _write(repo_04 / "tests" / "test_04_invariant.py", "def test_ok():\n    assert True\n")
    _mock_pytest_stderr(monkeypatch, msg_p04)
    pack_04 = tmp_path / "v33_p04.md"; rep_04 = rds_repo_audit.run_repo_audit(repo_04, run_invariants=True, pack_out=pack_04); monkeypatch.undo()
    assert any(d["code"] == "INVARIANT-TEST-FAILED" for d in rep_04["confirmed"]); _assert_4out(rep_04, pack_04, q24)
    # P0-05 rds_cli._cmd_verify missing target redacts secret in JSON & text
    rc_j = rds_cli._cmd_verify(["--json", "sk-" + q24]); out_j = capsys.readouterr()
    assert rc_j == 2 and q24 not in out_j.out and q24 not in out_j.err and "<REDACTED_SECRET>" in out_j.out
    rc_t = rds_cli._cmd_verify(["sk-" + q24]); out_t = capsys.readouterr()
    assert rc_t == 2 and q24 not in out_t.out and q24 not in out_t.err and "<REDACTED_SECRET>" in out_t.err
    # P1-02/03 & P2-01/02/05 argparse scoping, aliases, rebinding, MatchMapping.rest
    repo_ap = tmp_path / "v33_ap"
    _write(repo_ap / "p102_comp_iter_lam.py", "import argparse\ndef build():\n    p = argparse.ArgumentParser()\n    p.add_argument('--width', default=7)\n    ns = p.parse_args([])\n    class Box:\n        ns = None\n        def get(self, xs=[x for x in (lambda: (ns.width,))()]):\n            return xs[0]\n    return Box().get()\n")
    _write(repo_ap / "p103_bi_locals.py", "import argparse\nfrom builtins import locals as here\ndef build():\n    p = argparse.ArgumentParser()\n    p.add_argument('--width', default=7)\n    ns = p.parse_args([])\n    return here()['ns'].width\n")
    _write(repo_ap / "p103_bi_vars.py", "import argparse\nfrom builtins import vars as here\ndef build():\n    p = argparse.ArgumentParser()\n    p.add_argument('--width', default=7)\n    ns = p.parse_args([])\n    return here()['ns'].width\n")
    _write(repo_ap / "p201_rebind_ns.py", "import argparse\ndef build():\n    a = argparse.ArgumentParser()\n    b = argparse.ArgumentParser()\n    a.add_argument('--width')\n    b.add_argument('--width')\n    ns = a.parse_args([])\n    ns = b.parse_args([])\n    return ns.width\n")
    _write(repo_ap / "p202_match_map.py", "import argparse\ndef build():\n    p = argparse.ArgumentParser()\n    p.add_argument('--width')\n    ns = p.parse_args([])\n    def inner():\n        match {}:\n            case {**ns}:\n                return ns\n    return inner()\n")
    _write(repo_ap / "p205_method_vars.py", "import argparse\nclass Metrics:\n    def vars(self):\n        return 0\ndef build():\n    p = argparse.ArgumentParser()\n    p.add_argument('--width')\n    ns = p.parse_args([])\n    return Metrics().vars()\n")
    rep_ap = rds_repo_audit.run_repo_audit(repo_ap)
    assert sorted((d["path"], d["line"]) for d in rep_ap["confirmed"] if d["code"] == "UNUSED-ARGPARSE-FLAG") == [("p201_rebind_ns.py", 5), ("p202_match_map.py", 4), ("p205_method_vars.py", 7)]
    # P1-04 blockquote container fence & P2-03 angle-bracket link with space+apostrophe
    assert rds_repo_scrub.iter_md_links("[A](<a 'b.md>) [B](missing.md)") == ["a 'b.md", "missing.md"]
    assert rds_repo_scrub.iter_md_links("[A](<unclosed) [B](missing.md)") == ["missing.md"]
    repo_md = tmp_path / "v33_md"; _write(repo_md / "a 'b.md", "# ok\n")
    _write(repo_md / "README.md", "> ~~~markdown\n> [Example](missing-example.md)\n> ~~~\n[A](<a 'b.md>) [B](missing.md)\n")
    rep_md = rds_repo_audit.run_repo_audit(repo_md)
    assert [(d["code"], d["line"]) for d in rep_md["confirmed"] if d["code"] == "BROKEN-DOC-LINK"] == [("BROKEN-DOC-LINK", 4)]
    # P2-04 form-feeds on same physical line before AST node align with _snippet()
    ff_src = "try: pass\n\f\f\fexcept Exception: pass\n"
    _, ff_susp, *_ = rds_repo_audit._scan_python_ast("demo.py", ff_src, is_test=False, soft_lines=600, max_lines=1000, repo_stems=set())
    assert ff_susp[0]["line"] == 5 and "except Exception" in rds_repo_audit.rds_repo_pack._snippet(tmp_path, "demo.py", 5, text_cache={"demo.py": ff_src})[0]
    # P1-05..09 asymptotic N, 2N, 4N linear scaling checks (chained hit+miss, arg_src, md links, json, parity AST)
    def _bench(n: int) -> float:
        t1 = time.perf_counter()
        assert rds_repo_scrub.py_concat_secret_lines(f"{hdr_k.lower()}, *b = " * n + f'["{b_pfx}{tok}", "' + "\u2028" * n + '"]\n') == {1}
        assert rds_repo_scrub.py_concat_secret_lines(f"{hdr_k.lower()}, *b = " * n + "['x', 'y'," + "*xs," * n + "]\n") == set()
        ap_s = "import argparse\ndef build():\n" + "".join(f"    p{i} = argparse.ArgumentParser()\n    p{i}.add_argument('--w')\n    ns = p{i}.parse_args([])\n" for i in range(n // 2)) + "    return [" + "ns.w," * (n // 2) + "]\n"
        rds_repo_audit._scan_python_ast("ap.py", ap_s, is_test=False, soft_lines=5000, max_lines=5000, repo_stems=set())
        assert rds_repo_scrub.iter_md_links("](" * (n * 4)) == [] and rds_repo_scrub.iter_md_links("[a](<" * (n * 4)) == []
        rds_repo_scrub.scrub_json_obj({f"m_{i}.py": ["base"] for i in range(n * 2)})
        rds_repo_scrub.scrub_json_obj({f"sk-{q24}_{i}": i for i in range(n)})
        par_s = "def check_parity():\n    # " + "if x.requires_grad and " * (n * 2) + "end\n    pass\n"
        assert rds_repo_audit._scan_python_ast("parity.py", par_s, is_test=False, soft_lines=5000, max_lines=5000, repo_stems=set())[1] == []
        return time.perf_counter() - t1
    t_s, t_m, t_l = _bench(256), _bench(512), _bench(1024)
    assert t_l < 3.5 and t_l < max(0.35, t_s * 10.0) and t_m < max(0.25, t_s * 5.0), (t_s, t_m, t_l)
