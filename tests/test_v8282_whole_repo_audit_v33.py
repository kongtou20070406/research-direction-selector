"""v8.28.2 whole-repo audit v33-v35 regressions closing Astra v32-v34 findings + deterministic linear scaling."""
from __future__ import annotations

import cProfile, json, pstats, subprocess, sys, time  # noqa: E401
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


def _assert_linear_calls(fn, ns: tuple[int, int, int], *, max_c2: float = 2.5, max_c4: float = 5.0, hard_cap: float = 3.0) -> None:
    fn(ns[0])  # warm up one-time imports/caches
    cs, ts = [], []
    for n in ns:
        pr = cProfile.Profile(); t0 = time.perf_counter(); pr.enable(); fn(n); pr.disable(); ts.append(time.perf_counter() - t0)
        cs.append(pstats.Stats(pr).total_calls)
    assert ts[2] < hard_cap and cs[1] <= cs[0] * max_c2 and cs[2] <= cs[0] * max_c4, (ns, cs, ts)


def test_v33_v35_astra_regressions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    assert callable(rds_repo_pysec.py_concat_secret_lines) and callable(rds_repo_pyast._scan_python_ast)
    hdr_k, b_pfx, q24, tok = "Authoriz" + "ation", "Be" + "arer ", "Q" * 24, "AbCd"
    mult_s1, mult_s2 = "key = f\"sk-{'Q' * 24:{'s'}}\"\n", "key = f\"sk-{'Q' * 24:>1s}\"\n"
    assert "'Q' * 24" in mult_s1 and q24 not in mult_s1
    # P0 secret leaks end-to-end across all 4 outputs (v33-v35)
    for idx, (src, marker) in enumerate((
        (mult_s1, "'Q' * 24"),
        (mult_s2, "'Q' * 24"),
        ("key = b'sk-' + b'Q' * 24\n", "b'Q' * 24"),
        ('key = "sk-ABCDE12345" * 2\n', "sk-ABCDE12345"),
        ('key = f"sk-{\'QWERTYUIOPASDFGHJKLZXCVB\':.20s}"\n', "QWERTYUIOPASDFGHJKLZ"),
        ("key = f\"sk-{('QWERTYUIOPASDFGHJKLZXCVB' if flag else ''):.20s}\"\n", "QWERTYUIOPASDFGHJKLZ"),
        (f'xs = ()\n*[{hdr_k.lower()}], = (*xs, "{b_pfx}{tok}", *xs)\n', tok),
        (f'xs = (0,)\na, {hdr_k.lower()}, b = (*xs, "{b_pfx}{tok}", *xs)\n', tok),
        (f'xs = (0,)\na, *[{hdr_k.lower()}], b = (*xs, "{b_pfx}{tok}", *xs)\n', tok),
        ('flag = True\nkey = ("sk-" if flag else "") + (flag := "") + ("" if flag else "QWERTYUIOPASDFGHJKLZ")\n', "QWERTYUIOPASDFGHJKLZ"),
        ('key = "sk-" + (a or "") + (b or "") + (c or "") + (d or "") + (e or "") + (f or "") + "QWERTYUIOPASDFGHJKLZ"\n', "QWERTYUIOPASDFGHJKLZ"),
        ('key = "sk-" + (" " if a else "") + (" " if b else "") + (" " if c else "") + (" " if d else "") + (" " if e else "") + (" " if f else "") + "QWERTYUIOPASDFGHJKLZ"\n', "QWERTYUIOPASDFGHJKLZ"),
        (f't = ""\n{hdr_k.lower()} = "{b_pfx}" + (t or t or t or t or t or t or t or t or "{tok}")\n', tok),
        (f'h = {{("{hdr_k}" if flag else "X"): ("{b_pfx}guide" if flag else "Basic ")}}\n', "guide"),
    )):
        repo = tmp_path / f"v35_p0_{idx}"; _write(repo / "demo.py", src + "try: pass\nexcept Exception: pass\n")
        pack = tmp_path / f"v35_p0_{idx}.md"; rep = rds_repo_audit.run_repo_audit(repo, pack_out=pack)
        assert rep["ok"] is False and any(d["code"] == "SECRET-TOKEN-LEAK" for d in rep["confirmed"]), (idx, src)
        _assert_4out(rep, pack, marker)
    # 0-FP secret guards (padding, short truncation, dead bytes/str Add, correlated IfExp/Dict, unequal star unpack, benign 6-branch)
    for safe_src in (
        'key = f"sk-{\'Q\' * 24:>30s}"\n',
        'key = f"sk-{\'Q\' * 24:.10s}"\n',
        "key = f\"sk-{('QWERTYUIOPASDFGHJKLZXCVB' if flag else ''):.10s}\"\n",
        f'h = {{"{hdr_k}": ("{b_pfx}" + "guide") and "Basic local"}}\n',
        f'{hdr_k.lower()} = (b"{b_pfx}" + b"guide") and b"Basic local"\n',
        f'flag = True\n{hdr_k.lower()} = ("{b_pfx}" if flag else "Basic ") + ("" if flag else "guide")\n',
        f'h = {{("{hdr_k}" if flag else "X"): ("Basic " if flag else "{b_pfx}guide")}}\n',
        f'xs = ()\nys = ("Basic local", 0)\na, *[{hdr_k.lower()}], b = (*xs, "{b_pfx}guide", *ys)\n',
        'msg = ("a" if a else "b") + ("c" if b else "d") + ("e" if c else "f") + ("g" if d else "h") + ("i" if e else "j") + ("k" if f else "l")\n',
    ):
        assert rds_repo_scrub.secret_lines_in_text(safe_src) == set(), safe_src
    # P0-04 pytest comment ')' + single-literal Mult stderr scrubbing + 200-char tail truncation
    msg_p04 = "E       AssertionError: bad value\n" * 12 + f'E       key = ("sk-" +  # )\nE              (saved := "{q24}"))\n' + "x" * 172
    assert msg_p04[-200:].startswith(q24) and rds_repo_scrub.secret_lines_in_text(msg_p04) == {13, 14} and q24 not in rds_repo_scrub.scrub_streams("", msg_p04)
    for idx, (emsg, mark) in enumerate(((msg_p04, q24), ('E       key = "sk-ABCDE12345" * 2\n', "sk-ABCDE12345"))):
        repo_s = tmp_path / f"v35_inv_{idx}"; _write(repo_s / "tests" / "test_inv_invariant.py", "def test_ok():\n    assert True\n")
        _mock_pytest_stderr(monkeypatch, emsg); pack_s = tmp_path / f"v35_inv_{idx}.md"
        rep_s = rds_repo_audit.run_repo_audit(repo_s, run_invariants=True, pack_out=pack_s); monkeypatch.undo()
        assert any(d["code"] == "INVARIANT-TEST-FAILED" for d in rep_s["confirmed"]); _assert_4out(rep_s, pack_s, mark)
    # P0-05 missing target + existing directory target CLI JSON & text redaction
    for argv in (["--json", "sk-" + q24], ["sk-" + q24]):
        rc = rds_cli._cmd_verify(argv); cap = capsys.readouterr()
        assert rc == 2 and q24 not in cap.out and q24 not in cap.err and "<REDACTED_SECRET>" in (cap.out + cap.err)
    sec_dir = tmp_path / ("sk-" + q24); sec_dir.mkdir()
    monkeypatch.setattr(rds_cli, "_resolve_paper_dir", lambda target: (sec_dir, {"project_root": str(sec_dir)}))
    for argv, want_tag in ((["--json", str(sec_dir)], True), ([str(sec_dir)], False)):
        rds_cli._cmd_verify(argv); cap = capsys.readouterr()
        assert q24 not in cap.out and q24 not in cap.err and ((not want_tag) or "<REDACTED_SECRET>" in cap.out)
    monkeypatch.undo()
    # Argparse 0-FP & positive controls (v33-v35: aliases, bare ann, suppress with, loop fixpoint, prefix_chars, PEP 695, local def vars)
    repo_ap = tmp_path / "v35_ap"
    _write(repo_ap / "p102_comp_iter_lam.py", "import argparse\ndef build():\n    p = argparse.ArgumentParser()\n    p.add_argument('--width', default=7)\n    ns = p.parse_args([])\n    class Box:\n        ns = None\n        def get(self, xs=[x for x in (lambda: (ns.width,))()]):\n            return xs[0]\n    return Box().get()\n")
    _write(repo_ap / "p103_fn_two_stage.py", "import argparse\ndef build():\n    from builtins import locals as read\n    here = read\n    p = argparse.ArgumentParser()\n    p.add_argument('--width', default=7)\n    ns = p.parse_args([])\n    return here()['ns'].width\n")
    _write(repo_ap / "p101_v34_bi_clear.py", "import argparse\ndef build():\n    p = argparse.ArgumentParser()\n    p.add_argument('--width', default=7)\n    ns = p.parse_args([])\n    here = locals\n    width = here()['ns'].width\n    here = None\n    return width\n")
    _write(repo_ap / "p102_v34_suppress.py", "import argparse\nfrom contextlib import suppress\ndef build():\n    p = argparse.ArgumentParser()\n    p.add_argument('--width', default=7)\n    ns = p.parse_args([])\n    with suppress(ZeroDivisionError):\n        ns = 1 / 0\n    return ns.width\n")
    _write(repo_ap / "p103_v34_loop_fp.py", "import argparse\ndef build():\n    p = argparse.ArgumentParser()\n    p.add_argument('--width', default=7)\n    ns = p.parse_args([])\n    q = argparse.ArgumentParser()\n    other = q.parse_args([])\n    b = c = other\n    for _ in range(3):\n        a = b\n        b = c\n        c = ns\n    return a.width\n")
    _write(repo_ap / "p104_v34_pfx_ok.py", "import argparse\ndef build():\n    p = argparse.ArgumentParser(prefix_chars='-+')\n    p.add_argument('-w', '++width', default=7)\n    ns = p.parse_args([])\n    return ns.width\n")
    _write(repo_ap / "p104_v34_pfx_dead.py", "import argparse\ndef build():\n    p = argparse.ArgumentParser(prefix_chars='-+')\n    p.add_argument('-w', '++dead', default=7)\n    ns = p.parse_args([])\n    return 0\n")
    _write(repo_ap / "p1c_bare_ann.py", "import argparse\ndef build():\n    p = argparse.ArgumentParser()\n    p.add_argument('--width', default=7)\n    ns = p.parse_args([])\n    ns: object\n    return ns.width\n")
    _write(repo_ap / "p201_if_rebind.py", "import argparse\ndef build():\n    a = argparse.ArgumentParser()\n    b = argparse.ArgumentParser()\n    a.add_argument('--width')\n    b.add_argument('--width')\n    if True:\n        ns = a.parse_args([])\n        ns = b.parse_args([])\n        return ns.width\n")
    _write(repo_ap / "p202_match_map.py", "import argparse\ndef build():\n    p = argparse.ArgumentParser()\n    p.add_argument('--width')\n    ns = p.parse_args([])\n    def inner():\n        match {}:\n            case {**ns}:\n                return ns\n    return inner()\n")
    _write(repo_ap / "p205_local_vars.py", "import argparse\ndef build():\n    def vars():\n        return 0\n    p = argparse.ArgumentParser()\n    p.add_argument('--width')\n    ns = p.parse_args([])\n    return vars()\n")
    exp_ap = [("p104_v34_pfx_dead.py", 4), ("p201_if_rebind.py", 5), ("p202_match_map.py", 4), ("p205_local_vars.py", 6)]
    if sys.version_info >= (3, 12):
        _write(repo_ap / "p202_pep695_fn.py", "import argparse\ndef build():\n    p = argparse.ArgumentParser()\n    p.add_argument('--width')\n    ns = p.parse_args([])\n    def inner[ns](x: ns):\n        return x\n    return inner(1)\n")
        _write(repo_ap / "p202_pep695_cls.py", "import argparse\ndef build():\n    p = argparse.ArgumentParser()\n    p.add_argument('--width')\n    ns = p.parse_args([])\n    class Box[ns](list[ns]):\n        x: ns\n    return Box\n")
        exp_ap.extend([("p202_pep695_cls.py", 4), ("p202_pep695_fn.py", 4)])
    rep_ap = rds_repo_audit.run_repo_audit(repo_ap)
    assert sorted((d["path"], d["line"]) for d in rep_ap["confirmed"] if d["code"] == "UNUSED-ARGPARSE-FLAG") == sorted(exp_ap)
    # Markdown fences (nested blockquote + Tab) & angle-bracket link recovery + P2-03 Unchecked boundary disclosure
    assert rds_repo_scrub.iter_md_links("[A](<a 'b.md>) [B](missing.md)") == ["a 'b.md", "missing.md"]
    assert rds_repo_scrub.iter_md_links("[A](<unclosed) [B](<missing.md>)") == ["missing.md"]
    assert rds_repo_scrub.iter_md_links("[A](<bad> [B](<missing.md>)") == ["missing.md"]
    repo_md = tmp_path / "v35_md"
    _write(repo_md / "README.md", "> ~~~\n> > ~~~\n> [example](missing-example.md)\n> ~~~\n> [real](missing-real.md)\n>\t~~~\n> [tab](missing-tab.md)\n>\t~~~\n")
    rep_md = rds_repo_audit.run_repo_audit(repo_md)
    assert [(d["code"], d["line"]) for d in rep_md["confirmed"] if d["code"] == "BROKEN-DOC-LINK"] == [("BROKEN-DOC-LINK", 5)]
    assert any("single-expression" in u for u in rep_md["unchecked"])
    # Form-feed line alignment, parity == True bypass, and local + relative import_graph visibility
    ff_src = "try: pass\n\f\f\fexcept Exception: pass\n"
    _, ff_susp, *_ = rds_repo_audit._scan_python_ast("demo.py", ff_src, is_test=False, soft_lines=600, max_lines=1000, repo_stems=set())
    assert ff_susp[0]["line"] == 5 and "except Exception" in rds_repo_audit.rds_repo_pack._snippet(tmp_path, "demo.py", 5, text_cache={"demo.py": ff_src})[0]
    _, p2a_susp, *_ = rds_repo_audit._scan_python_ast("parity.py", "def check_parity(a, b):\n    if a.requires_grad == True and b.requires_grad == True:\n        a.backward(); b.backward()\n", is_test=False, soft_lines=600, max_lines=1000, repo_stems=set())
    assert [d["code"] for d in p2a_susp] == ["PARITY-SILENT-DETACH-SKIP"]
    _, _, imp_l, *_ = rds_repo_audit._scan_python_ast("rds_repo_scrub.py", "def load():\n    import rds_repo_pysec\n    return rds_repo_pysec\n", is_test=False, soft_lines=600, max_lines=1000, repo_stems={"rds_repo_scrub", "rds_repo_pysec"})
    _, _, imp_r, *_ = rds_repo_audit._scan_python_ast("pkg/client.py", "def load():\n    from . import helper\n    return helper\n", is_test=False, soft_lines=600, max_lines=1000, repo_stems={"client", "helper"})
    assert imp_l == ["rds_repo_pysec"] and imp_r == ["helper"]


def test_v35_deterministic_linear_scaling() -> None:
    hdr_k, b_pfx, q24, tok = "Authoriz" + "ation", "Be" + "arer ", "Q" * 24, "AbCd"
    # Each path measured independently via deterministic cProfile call counts (rules out O(N^1.5) & O(N^2))
    _assert_linear_calls(lambda n: rds_repo_scrub.py_concat_secret_lines(f"{hdr_k.lower()}, *b = " * n + f'["{b_pfx}{tok}", "' + "\u2028" * n + '"]\n'), (128, 256, 512))
    _assert_linear_calls(lambda n: rds_repo_scrub.py_concat_secret_lines(f"{hdr_k.lower()}, *b = " * n + "['x', 'y'," + "*xs," * n + "]\n"), (128, 256, 512))
    _assert_linear_calls(lambda n: rds_repo_scrub.py_concat_secret_lines("x = " + "'a' if False else " * n + "'b'\n"), (128, 256, 512))
    _assert_linear_calls(lambda n: rds_repo_scrub.py_concat_secret_lines('x = f"' + "".join("{'' if v%d else ''}" % i for i in range(n)) + '"\n'), (128, 256, 512))
    _assert_linear_calls(lambda n: rds_repo_audit._scan_python_ast("ap.py", "import argparse\ndef build():\n    a = argparse.ArgumentParser(conflict_handler='resolve')\n    b = argparse.ArgumentParser()\n    b.add_argument('--w')\n" + "    a.add_argument('--w')\n" * n + "    ns = a.parse_args([])\n" * n + ("    ns = b.parse_args([])\n    value = ns.w\n") * n, is_test=False, soft_lines=9000, max_lines=9000, repo_stems=set()), (64, 128, 256))
    # P1-09: m parsers x m options x m versions => N=Theta(m^2) grows 4x/16x; O(N^1.5)=Theta(m^3) would grow 8x/64x
    _assert_linear_calls(lambda m: rds_repo_audit._scan_python_ast("p109.py", "import argparse\ndef build():\n" + "".join(f"    p{i} = argparse.ArgumentParser()\n" for i in range(m)) + "    q = argparse.ArgumentParser()\n" + "".join(f"    p{i}.add_argument('--f{j}')\n" for i in range(m) for j in range(m)) + "".join(f"    ns = p{i}.parse_args([])\n" for i in range(m) for _ in range(m)) + "".join("    ns = q.parse_args([])\n" + "".join(f"    _ = ns.f{j}\n" for j in range(m)) for _ in range(m)), is_test=False, soft_lines=90000, max_lines=90000, repo_stems=set()), (8, 16, 32), max_c2=4.8, max_c4=19.0)
    if sys.version_info >= (3, 12):
        _assert_linear_calls(lambda n: rds_repo_audit._scan_python_ast("cls.py", "import argparse\ndef build():\n    p = argparse.ArgumentParser()\n    p.add_argument('--w')\n    ns = p.parse_args([])\n    class Box:\n" + "".join(f"        def m{i}[T](self): pass\n" for i in range(n)), is_test=False, soft_lines=9000, max_lines=9000, repo_stems=set()), (128, 256, 512))
    _assert_linear_calls(lambda n: rds_repo_audit._scan_python_ast("elif.py", "import argparse\ndef build(k):\n    p = argparse.ArgumentParser()\n    p.add_argument('--w')\n    ns = p.parse_args([])\n    if k == 0:\n        v0 = 0\n" + "".join(f"    elif k == {i}:\n        v{i} = {i}\n" for i in range(1, n)) + "    return ns.w\n", is_test=False, soft_lines=9000, max_lines=9000, repo_stems=set()), (128, 256, 512))
    _assert_linear_calls(lambda n: rds_repo_scrub.iter_md_links("](" * (n * 4)), (256, 512, 1024))
    _assert_linear_calls(lambda n: rds_repo_scrub.iter_md_links("[A](<bad> " * n), (256, 512, 1024))
    _assert_linear_calls(lambda n: rds_repo_scrub.scrub_json_obj({f"sk-{q24}_{i}": i for i in range(n)}), (128, 256, 512))
    _assert_linear_calls(lambda n: rds_repo_audit._scan_python_ast("parity.py", "def check_parity():\n    # " + "if x.requires_grad and " * (n * 2) + "end\n    pass\n", is_test=False, soft_lines=5000, max_lines=5000, repo_stems=set()), (256, 512, 1024))
