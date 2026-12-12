"""v8.28.2 whole-repo audit v33-v34 regressions closing all Astra v32/v33 findings + independent scaling checks."""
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


def _assert_linear(fn, ns: tuple[int, int, int], *, floor: float = 0.08, max_r4: float = 10.0, max_r2: float = 5.0, hard_cap: float = 2.0) -> None:
    fn(ns[0])  # warm up caches / interpreter
    ts = []
    for n in ns:
        t0 = time.perf_counter(); fn(n); ts.append(time.perf_counter() - t0)
    assert ts[2] < hard_cap and ts[2] < max(floor, ts[0] * max_r4) and ts[1] < max(floor, ts[0] * max_r2), (ns, ts)


def test_v33_v34_astra_regressions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    assert callable(rds_repo_pysec.py_concat_secret_lines) and callable(rds_repo_pyast._scan_python_ast)
    hdr_k, b_pfx, q24, tok = "Authoriz" + "ation", "Be" + "arer ", "Q" * 24, "AbCd"
    # P0-01 (real AST Mult str+bytes), P0-01-B (:.20s truncation), P0-02 (same-name *xs), P0-03 (8x t or ... or tok)
    mult_s1, mult_s2 = "key = f\"sk-{'Q' * 24:{'s'}}\"\n", "key = f\"sk-{'Q' * 24:>1s}\"\n"
    assert "'Q' * 24" in mult_s1 and q24 not in mult_s1
    for idx, (src, marker) in enumerate((
        (mult_s1, "'Q' * 24"),
        (mult_s2, "'Q' * 24"),
        ("key = b'sk-' + b'Q' * 24\n", "b'Q' * 24"),
        ('key = f"sk-{\'QWERTYUIOPASDFGHJKLZXCVB\':.20s}"\n', "QWERTYUIOPASDFGHJKLZ"),
        (f'xs = ()\n*[{hdr_k.lower()}], = (*xs, "{b_pfx}{tok}", *xs)\n', tok),
        (f'xs = (0,)\na, {hdr_k.lower()}, b = (*xs, "{b_pfx}{tok}", *xs)\n', tok),
        (f'h = {{"{hdr_k}": "{b_pfx}" + (None or "{tok}")}}\n', tok),
        (f'h = {{"{hdr_k}": ("Basic " if False else "{b_pfx}") + "{tok}"}}\n', tok),
        (f'h = {{"{hdr_k}": ("Basic " if flag else "{b_pfx}") + "{tok}"}}\n', tok),
        (f't = ""\n{hdr_k.lower()} = "{b_pfx}" + (t or t or t or t or t or t or t or t or "{tok}")\n', tok),
    )):
        repo = tmp_path / f"v34_p0_{idx}"; _write(repo / "demo.py", src + "try: pass\nexcept Exception: pass\n")
        pack = tmp_path / f"v34_p0_{idx}.md"; rep = rds_repo_audit.run_repo_audit(repo, pack_out=pack)
        assert rep["ok"] is False and any(d["code"] == "SECRET-TOKEN-LEAK" for d in rep["confirmed"]), (idx, src)
        _assert_4out(rep, pack, marker)
    # P0-01/P1-01/New P1-A/New P1-B 0-FP guards
    for safe_src in (
        'key = f"sk-{\'Q\' * 24:>30s}"\n',
        'key = f"sk-{\'Q\' * 24:.10s}"\n',
        f'h = {{"{hdr_k}": ("{b_pfx}" + "guide") and "Basic local"}}\n',
        f'{hdr_k.lower()} = (b"{b_pfx}" + b"guide") and b"Basic local"\n',
        f'flag = True\n{hdr_k.lower()} = ("{b_pfx}" if flag else "Basic ") + ("" if flag else "guide")\n',
        f'xs = ()\nys = ("Basic local", 0)\na, *[{hdr_k.lower()}], b = (*xs, "{b_pfx}guide", *ys)\n',
    ):
        assert rds_repo_scrub.secret_lines_in_text(safe_src) == set(), safe_src
    # P0-04 budget exhaustion + comment ')' in bracket delta + 200-char tail truncation
    msg_p04 = "E       AssertionError: bad value\n" * 12 + f'E       key = ("sk-" +  # )\nE              (saved := "{q24}"))\n' + "x" * 172
    assert msg_p04[-200:].startswith(q24) and rds_repo_scrub.secret_lines_in_text(msg_p04) == {13, 14} and q24 not in rds_repo_scrub.scrub_streams("", msg_p04)
    repo_04 = tmp_path / "v34_p04"; _write(repo_04 / "tests" / "test_04_invariant.py", "def test_ok():\n    assert True\n")
    _mock_pytest_stderr(monkeypatch, msg_p04)
    pack_04 = tmp_path / "v34_p04.md"; rep_04 = rds_repo_audit.run_repo_audit(repo_04, run_invariants=True, pack_out=pack_04); monkeypatch.undo()
    assert any(d["code"] == "INVARIANT-TEST-FAILED" for d in rep_04["confirmed"]); _assert_4out(rep_04, pack_04, q24)
    # P0-05 missing target + New P0-A existing directory target CLI JSON & text redaction
    for argv in (["--json", "sk-" + q24], ["sk-" + q24]):
        rc = rds_cli._cmd_verify(argv); cap = capsys.readouterr()
        assert rc == 2 and q24 not in cap.out and q24 not in cap.err and "<REDACTED_SECRET>" in (cap.out + cap.err)
    sec_dir = tmp_path / ("sk-" + q24); sec_dir.mkdir()
    monkeypatch.setattr(rds_cli, "_resolve_paper_dir", lambda target: (sec_dir, {"project_root": str(sec_dir)}))
    for argv, want_tag in ((["--json", str(sec_dir)], True), ([str(sec_dir)], False)):
        rds_cli._cmd_verify(argv); cap = capsys.readouterr()
        assert q24 not in cap.out and q24 not in cap.err and ((not want_tag) or "<REDACTED_SECRET>" in cap.out)
    monkeypatch.undo()
    # P1-02/03, New P1-C, P2-01/02/05 argparse scoping, aliases, bare annotation, compound rebind, PEP 695, local def vars
    repo_ap = tmp_path / "v34_ap"
    _write(repo_ap / "p102_comp_iter_lam.py", "import argparse\ndef build():\n    p = argparse.ArgumentParser()\n    p.add_argument('--width', default=7)\n    ns = p.parse_args([])\n    class Box:\n        ns = None\n        def get(self, xs=[x for x in (lambda: (ns.width,))()]):\n            return xs[0]\n    return Box().get()\n")
    _write(repo_ap / "p103_fn_two_stage.py", "import argparse\ndef build():\n    from builtins import locals as read\n    here = read\n    p = argparse.ArgumentParser()\n    p.add_argument('--width', default=7)\n    ns = p.parse_args([])\n    return here()['ns'].width\n")
    _write(repo_ap / "p103_rebind_import.py", "import argparse\ndef build():\n    here = None\n    from builtins import locals as here\n    p = argparse.ArgumentParser()\n    p.add_argument('--width', default=7)\n    ns = p.parse_args([])\n    return here()['ns'].width\n")
    _write(repo_ap / "p1c_bare_ann.py", "import argparse\ndef build():\n    p = argparse.ArgumentParser()\n    p.add_argument('--width', default=7)\n    ns = p.parse_args([])\n    ns: object\n    return ns.width\n")
    _write(repo_ap / "p201_if_rebind.py", "import argparse\ndef build():\n    a = argparse.ArgumentParser()\n    b = argparse.ArgumentParser()\n    a.add_argument('--width')\n    b.add_argument('--width')\n    if True:\n        ns = a.parse_args([])\n        ns = b.parse_args([])\n        return ns.width\n")
    _write(repo_ap / "p202_match_map.py", "import argparse\ndef build():\n    p = argparse.ArgumentParser()\n    p.add_argument('--width')\n    ns = p.parse_args([])\n    def inner():\n        match {}:\n            case {**ns}:\n                return ns\n    return inner()\n")
    _write(repo_ap / "p205_local_vars.py", "import argparse\ndef build():\n    def vars():\n        return 0\n    p = argparse.ArgumentParser()\n    p.add_argument('--width')\n    ns = p.parse_args([])\n    return vars()\n")
    exp_ap = [("p201_if_rebind.py", 5), ("p202_match_map.py", 4), ("p205_local_vars.py", 6)]
    if sys.version_info >= (3, 12):
        _write(repo_ap / "p202_pep695_fn.py", "import argparse\ndef build():\n    p = argparse.ArgumentParser()\n    p.add_argument('--width')\n    ns = p.parse_args([])\n    def inner[ns](x: ns):\n        return x\n    return inner(1)\n")
        _write(repo_ap / "p202_pep695_cls.py", "import argparse\ndef build():\n    p = argparse.ArgumentParser()\n    p.add_argument('--width')\n    ns = p.parse_args([])\n    class Box[ns](list[ns]):\n        x: ns\n    return Box\n")
        exp_ap.extend([("p202_pep695_cls.py", 4), ("p202_pep695_fn.py", 4)])
    rep_ap = rds_repo_audit.run_repo_audit(repo_ap)
    assert sorted((d["path"], d["line"]) for d in rep_ap["confirmed"] if d["code"] == "UNUSED-ARGPARSE-FLAG") == sorted(exp_ap)
    # P1-04 nested blockquote fence & P2-03 malformed angle-bracket link recovery
    assert rds_repo_scrub.iter_md_links("[A](<a 'b.md>) [B](missing.md)") == ["a 'b.md", "missing.md"]
    assert rds_repo_scrub.iter_md_links("[A](<unclosed) [B](<missing.md>)") == ["missing.md"]
    repo_md = tmp_path / "v34_md"
    _write(repo_md / "README.md", "> ~~~\n> > ~~~\n> [example](missing-example.md)\n> ~~~\n> [real](missing-real.md)\n")
    rep_md = rds_repo_audit.run_repo_audit(repo_md)
    assert [(d["code"], d["line"]) for d in rep_md["confirmed"] if d["code"] == "BROKEN-DOC-LINK"] == [("BROKEN-DOC-LINK", 5)]
    # P2-04 form-feeds on same physical line before AST node align with _snippet()
    ff_src = "try: pass\n\f\f\fexcept Exception: pass\n"
    _, ff_susp, *_ = rds_repo_audit._scan_python_ast("demo.py", ff_src, is_test=False, soft_lines=600, max_lines=1000, repo_stems=set())
    assert ff_susp[0]["line"] == 5 and "except Exception" in rds_repo_audit.rds_repo_pack._snippet(tmp_path, "demo.py", 5, text_cache={"demo.py": ff_src})[0]
    # New P2-A parity == True bypass & New P2-B local import_graph visibility
    p2a_src = "def check_parity(a, b):\n    if a.requires_grad == True and b.requires_grad == True:\n        a.backward(); b.backward()\n"
    _, p2a_susp, *_ = rds_repo_audit._scan_python_ast("parity.py", p2a_src, is_test=False, soft_lines=600, max_lines=1000, repo_stems=set())
    assert [d["code"] for d in p2a_susp] == ["PARITY-SILENT-DETACH-SKIP"]
    _, _, p2b_imps, *_ = rds_repo_audit._scan_python_ast("rds_repo_scrub.py", "def load():\n    import rds_repo_pysec\n    return rds_repo_pysec\n", is_test=False, soft_lines=600, max_lines=1000, repo_stems={"rds_repo_scrub", "rds_repo_pysec"})
    assert p2b_imps == ["rds_repo_pysec"]


def test_v34_independent_linear_scaling() -> None:
    hdr_k, b_pfx, q24, tok = "Authoriz" + "ation", "Be" + "arer ", "Q" * 24, "AbCd"
    # P1-05 chained hit + miss with \u2028 on line 1
    _assert_linear(lambda n: (rds_repo_scrub.py_concat_secret_lines(f"{hdr_k.lower()}, *b = " * n + f'["{b_pfx}{tok}", "' + "\u2028" * n + '"]\n'), rds_repo_scrub.py_concat_secret_lines(f"{hdr_k.lower()}, *b = " * n + "['x', 'y'," + "*xs," * n + "]\n")), (256, 512, 1024))
    # New P1-D chained IfExp absorbed
    _assert_linear(lambda n: rds_repo_scrub.py_concat_secret_lines("x = " + "'a' if False else " * n + "'b'\n"), (128, 256, 512))
    # P1-06 repeated large parser_vids/attr_vids intersection
    _assert_linear(lambda n: rds_repo_audit._scan_python_ast("ap.py", "import argparse\ndef build():\n    a = argparse.ArgumentParser(conflict_handler='resolve')\n    b = argparse.ArgumentParser()\n    b.add_argument('--w')\n" + "    a.add_argument('--w')\n" * n + "    ns = a.parse_args([])\n" * n + ("    ns = b.parse_args([])\n    value = ns.w\n") * n, is_test=False, soft_lines=9000, max_lines=9000, repo_stems=set()), (128, 256, 512))
    # New P1-E class scope bindings without per-stmt frozenset copy
    _assert_linear(lambda n: rds_repo_audit._scan_python_ast("cls.py", "import argparse\ndef build():\n    p = argparse.ArgumentParser()\n    p.add_argument('--w')\n    ns = p.parse_args([])\n    class Box:\n" + "".join(f"        f_{i} = 0\n" for i in range(n)), is_test=False, soft_lines=9000, max_lines=9000, repo_stems=set()), (256, 512, 1024))
    # P2-01 deep elif chain with unrelated writes (no RecursionError, O(writes) join)
    _assert_linear(lambda n: rds_repo_audit._scan_python_ast("elif.py", "import argparse\ndef build(k):\n    p = argparse.ArgumentParser()\n    p.add_argument('--w')\n    ns = p.parse_args([])\n    if k == 0:\n        v0 = 0\n" + "".join(f"    elif k == {i}:\n        v{i} = {i}\n" for i in range(1, n)) + "    return ns.w\n", is_test=False, soft_lines=9000, max_lines=9000, repo_stems=set()), (128, 256, 512))
    # P1-07 md links, P1-08 scrub_json_obj collisions, P1-09 parity AST comments
    _assert_linear(lambda n: (rds_repo_scrub.iter_md_links("](" * (n * 4)), rds_repo_scrub.iter_md_links("[a](<" * (n * 4))), (256, 512, 1024))
    _assert_linear(lambda n: rds_repo_scrub.scrub_json_obj({f"sk-{q24}_{i}": i for i in range(n)}), (256, 512, 1024))
    _assert_linear(lambda n: rds_repo_audit._scan_python_ast("parity.py", "def check_parity():\n    # " + "if x.requires_grad and " * (n * 2) + "end\n    pass\n", is_test=False, soft_lines=5000, max_lines=5000, repo_stems=set()), (256, 512, 1024))
