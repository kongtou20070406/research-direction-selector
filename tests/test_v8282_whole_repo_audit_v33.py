"""v8.28.2 audit v33-v36 regressions + linear scaling."""
from __future__ import annotations
import builtins, json, subprocess, sys, time  # noqa: E401
from pathlib import Path
import pytest

sys.dont_write_bytecode = True
SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path: sys.path.insert(0, str(SCRIPTS))
import rds_cli, rds_repo_audit as au, rds_repo_pyast as pa, rds_repo_pysec as ps, rds_repo_scrub as sc  # noqa: E401, E402

_P, _AA, _PA, _SW = "ArgumentParser", "add_argument", "parse_args", "try: pass\nexcept Exception: pass\n"
_AP0 = f"from argparse import {_P}\ndef build():\n"
_AP = f"from argparse import {_P}\nfrom contextlib import suppress\ndef build():\n    p = {_P}(); p.{_AA}('--width', default=7); ns = p.{_PA}([])\n"
_wr = lambda p, t: (p.parent.mkdir(parents=True, exist_ok=True), p.write_text(t, encoding="utf-8"))
_ast = lambda fn, s, st=None: au._scan_python_ast(fn, s, is_test=False, soft_lines=90000, max_lines=90000, repo_stems=st or set())
_a4 = lambda r, pk, *ts: [None for ch in (json.dumps(r), json.dumps(sc.scrub_json_obj(r)), au.format_report_text(r), pk.read_text(encoding="utf-8")) for t in ts if t in ch and (_ for _ in ()).throw(AssertionError(t))]


def _mock_err(mp, msg: str) -> None:
    o = subprocess.run
    mp.setattr(subprocess, "run", lambda c, *a, **kw: subprocess.CompletedProcess(c, 1, "", msg) if any(isinstance(t, str) and t.startswith("--junitxml=") for t in c) else (subprocess.CompletedProcess(c, 0, "", "") if any("import pytest" in str(t) for t in c) else o(c, *a, **kw)))


def _lin(mp, fn, ns, *, ms_=2.35, r4=6.0):
    ol, os_, w = builtins.list, builtins.set, [0, 0, 0]
    def _cl(it=()): o = ol(it); w[1] += len(o); return o
    class _CS(os_):
        def __init__(self, it=()): super().__init__(it); w[2] += len(self)
        def __sub__(self, o): r = super().__sub__(o); w[2] += len(self) + len(r); return _CS(r)
        def __or__(self, o): r = super().__or__(o); w[2] += len(r); return _CS(r)
        def copy(self): w[2] += len(self); return _CS(self)
        def update(self, *xs): [w.__setitem__(2, w[2] + len(b)) or super().update(b) for it in xs for b in (ol(it),)]
    fn(ns[0]); t0 = time.perf_counter(); fn(ns[2]); dt = time.perf_counter() - t0
    mp.setattr(ps, "list", _cl, raising=False); mp.setattr(pa, "set", _CS, raising=False); res = []
    def _tr(f, ev, a):
        if ev == "line": w[0] += 1
        return _tr
    for n in ns:
        w[:] = [0, 0, 0]; sys.settrace(_tr)
        try: fn(n)
        finally: sys.settrace(None)
        res.append(tuple(w))
    mp.undo(); assert dt < 3.0 and res[0][0] > 0, (ns, res, dt)
    for k in range(3):
        if res[2][k] >= 64:
            d1, d2 = res[1][k] - res[0][k], res[2][k] - res[1][k]
            assert (d2 <= max(d1, 1) * ms_ if d1 > 0 else res[2][k] <= max(res[0][k], 1) * ms_) and res[2][k] <= max(res[0][k], 1) * r4, (ns, k, res, dt)


def test_v33_v36_regressions(tmp_path, monkeypatch, capsys):
    assert callable(ps.py_concat_secret_lines) and callable(pa._scan_python_ast)
    mp, tp, hk, bp, q24, tok, q20, rd, b, g, e7 = monkeypatch, tmp_path, "Authoriz" + "ation", "Be" + "arer ", "Q" * 24, "AbCd", "QWERTYUIOPASDFGHJKLZ", "<REDACTED_SECRET>", "Basic ", "guide", "E       "
    hl, q24s, j6 = hk.lower(), q20 + "XCVB", lambda pat: " + ".join(pat % v for v in "abcdef")
    sp6, or6, ab6, bc6, bb6 = j6('(" " if %s else "")'), j6('(%s or "")'), j6('("a" if %s else "b")'), j6('("a" if %s else "bc")'), j6('("a" if %s else "bbbb")')
    ne, hd, unp, kf = (lambda m: f'flag = True\nkey = ("sk-" if flag else "") + {m} + ("" if flag else "{q20}")\n'), (lambda v, k='"X"': f'h = {{("{hk}" if flag else {k}): {v}}}\n'), (lambda xs, l: f'xs = {xs}\n{l} = (*xs, "{bp}{tok}", *xs)\n'), (lambda e, sp: 'key = f"sk-{' + e + ':' + sp + '}"\n')
    for i, (src, mk) in enumerate((
        (kf("'Q' * 24", "{'s'}"), "'Q' * 24"), (kf("'Q' * 24", ">1s"), "'Q' * 24"), ("key = b'sk-' + b'Q' * 24\n", "b'Q' * 24"), ('key = "sk-ABCDE12345" * 2\n', "sk-ABCDE12345"),
        (kf(repr(q24s), ".20s"), q20), (kf(f"({repr(q24s)} if flag else '')", ".20s"), q20), ('key = "sk-" + ("QWERTYUIOP" if flag else "ZXCVBNMASD") * 2\n', "QWERTYUIOP"),
        (kf(repr(q20), "{'.20s' if flag else '.10s'}"), q20), (ne('f"{(flag := \'\')}"'), q20), (ne('((flag := "") * 1)'), q20), (ne('((flag := "") or "")'), q20), (ne('(flag := "")'), q20),
        (hd(f'"{bp}{tok}"', "None"), tok), (hd(f'("{bp}{g}" if flag else "{b}")'), g), (f'h = {{}}\nflag = False\nh["{hk}" if flag else "X"] = ("{b}" if flag else "{bp}") + (flag := "{tok}")\n', tok),
        (f'key = "sk-" + {sp6} + "Q7xRZ" * 4\n', "Q7xRZ"), (unp("()", f"*[{hl}],"), tok), (unp("(0,)", f"a, {hl}, b"), tok), (unp("(0,)", f"a, *[{hl}], b"), tok),
        (f'key = "sk-" + {or6} + "{q20}"\n', q20), (f't = ""\n{hl} = "{bp}" + (t or t or t or t or t or t or t or t or "{tok}")\n', tok),
    )):
        rp, pk = tp / f"p{i}", tp / f"p{i}.md"; _wr(rp / "d.py", src + _SW); rep = au.run_repo_audit(rp, pack_out=pk)
        assert not rep["ok"] and any(d["code"] == "SECRET-TOKEN-LEAK" for d in rep["confirmed"]), (i, src); _a4(rep, pk, mk)
    for safe in (
        kf("'Q' * 24", ">30s"), kf("'Q' * 24", ".10s"), kf(f"({repr(q24s)} if flag else '')", ".10s"), kf(repr(q20), "{'.10s' if flag else '.5s'}"),
        f'h = {{"{hk}": ("{bp}" + "{g}") and "{b}local"}}\n', f'{hl} = (b"{bp}" + b"{g}") and b"{b}local"\n',
        f'flag = True\n{hl} = ("{bp}" if flag else "{b}") + ("" if flag else "{g}")\n', hd(f'("{b}" if flag else "{bp}{g}")'), hd(f'(flag and "{b}" or "{bp}{g}")'),
        hd(f'("" if (flag := False) else "") + ("{bp}{g}" if flag else "{b}")'), f'{hl} = (flag and "{bp}" or "{b}") + ("" if flag else "{g}")\n',
        f'h = {{}}\nh["{hk}" if flag else "X"] = ("{bp}" if flag else "{b}") + (flag := "")\n', f'xs = ()\nys = ("{b}local", 0)\na, *[{hl}], b = (*xs, "{bp}{g}", *ys)\n', f'msg = {ab6}\n', f'x = "sk-" + {bc6}\n',
    ): assert sc.secret_lines_in_text(safe) == set(), safe
    rt, pt = tp / "tr", tp / "tr.md"; _wr(rt / "t.py", f'x = "sk-" + {bb6}\n' + _SW); rep_t = au.run_repo_audit(rt, pack_out=pt)
    assert rep_t["ok"] and not rep_t["confirmed"] and any(s["code"] == "TRUNCATED-SECRET-EXPRESSION" for s in rep_t["suspicions"]) and "bbbb" not in pt.read_text(encoding="utf-8")
    m04 = f"{e7}err\n" * 12 + f'{e7}key = ("sk-" +  # )\n{e7}       (saved := "{q24}"))\n' + "x" * 172
    assert m04[-200:].startswith(q24) and sc.secret_lines_in_text(m04) == {13, 14} and q24 not in sc.scrub_streams("", m04)
    for i, (em, mk) in enumerate(((m04, q24), (f'{e7}key = "sk-ABCDE12345" * 2\n', "sk-ABCDE12345"), (e7 + hd(f'"{bp}{tok}"', "None"), tok))):
        rs, psp = tp / f"i{i}", tp / f"i{i}.md"; _wr(rs / "tests" / "test_inv_invariant.py", "def test_ok(): assert True\n")
        _mock_err(mp, em); rep_s = au.run_repo_audit(rs, run_invariants=True, pack_out=psp); mp.undo()
        assert any(d["code"] == "INVARIANT-TEST-FAILED" for d in rep_s["confirmed"]); _a4(rep_s, psp, mk)
    for av in (["--json", "sk-" + q24], ["sk-" + q24]):
        rc, cap = rds_cli._cmd_verify(av), capsys.readouterr(); assert rc == 2 and q24 not in cap.out + cap.err and rd in cap.out + cap.err
    sd = tp / ("sk-" + q24); sd.mkdir(); mp.setattr(rds_cli, "_resolve_paper_dir", lambda t: (sd, {"project_root": str(sd)}))
    for av, wt in ((["--json", str(sd)], True), ([str(sd)], False)):
        rds_cli._cmd_verify(av); cap = capsys.readouterr(); assert q24 not in cap.out + cap.err and ((not wt) or rd in cap.out)
    mp.undo()
    rap, pfx, rw, sp = tp / "ap", f"{_AP0}    p = {_P}(prefix_chars='-+')\n", "return here()['ns'].width\n", "    with suppress(ZeroDivisionError):"
    for fn, s in (
        ("c.py", _AP + "    class B:\n        ns = None\n        def g(self, xs=[x for x in (lambda: (ns.width,))()]): return xs[0]\n    return B().g()\n"),
        ("t.py", _AP + "    from builtins import locals as r; here = r; " + rw), ("cl.py", _AP + "    here = locals; w = here()['ns'].width; here = None; return w\n"),
        ("a.py", _AP + "    here = other = locals; " + rw), ("s.py", _AP + sp + " ns = 1 / 0\n    return ns.width\n"), ("b.py", _AP + sp + "\n        tmp = ns; tmp = 1 / 0\n    return tmp.width\n"),
        ("l.py", _AP + f"    b = c = {_P}().{_PA}([])\n    for _ in range(3): a = b; b = c; c = ns\n    return a.width\n"), ("n.py", _AP + "    ns: object; return ns.width\n"),
        ("po.py", pfx + f"    p.{_AA}('-w', '++width'); return p.{_PA}([]).width\n"), ("ps.py", pfx + f"    c = p.add_subparsers().add_parser('go'); c.{_AA}('-w', '-+width'); return p.{_PA}(['go']).w\n"),
        ("gp.py", _AP0 + f"    p = {_P}(); g = p.add_argument_group('g', prefix_chars='-+'); g.{_AA}('-w', '++width'); return p.{_PA}([]).width\n"),
        ("pd.py", pfx + f"    p.{_AA}('-w', '++dead'); ns = p.{_PA}([]); return 0\n"), ("ir.py", _AP0 + f"    a = {_P}(); b = {_P}(); a.{_AA}('--w'); b.{_AA}('--w')\n    if True: ns = a.{_PA}([]); ns = b.{_PA}([]); return ns.w\n"),
        ("mm.py", _AP + "    def f():\n        match {}:\n            case {**ns}: return ns\n    return f()\n"), ("lv.py", _AP0 + f"    def vars(): return 0\n    p = {_P}(); p.{_AA}('--w'); ns = p.{_PA}([]); return vars()\n"),
    ): _wr(rap / fn, s)
    exp = [("ir.py", 3), ("lv.py", 4), ("mm.py", 4), ("pd.py", 4)]
    if sys.version_info >= (3, 12):
        _wr(rap / "pf.py", _AP + "    def f[ns](x: ns): return x\n    return f(1)\n"); _wr(rap / "pc.py", _AP + "    class B[ns](list[ns]): x: ns\n    return B\n"); exp.extend([("pc.py", 4), ("pf.py", 4)])
    assert sorted((d["path"], d["line"]) for d in au.run_repo_audit(rap)["confirmed"] if d["code"] == "UNUSED-ARGPARSE-FLAG") == sorted(exp)
    for raw, w in (("[A](<a 'b.md>) [B](m.md)", ["a 'b.md", "m.md"]), ("[A](<u) [B](<m.md>)", ["m.md"]), ("[A](<b > [B](<m.md>)", ["m.md"]), ('[A](<b> "[B](<m.md>)', ["m.md"]), ('[A](<m.md>"t")', [])): assert sc.iter_md_links(raw) == w
    rmd = tp / "md"; _wr(rmd / "README.md", "> ~~~\n> > ~~~\n> [x](a.md)\n> ~~~\n> [r](b.md)\n>\t~~~\n> [t](c.md)\n>\t~~~\n> - ~~~\n>   [l](d.md)\n>   ~~~\n> - ~~~\n>   [i](e.md)\n> [o](f.md)\n")
    rm = au.run_repo_audit(rmd); assert [(d["code"], d["line"]) for d in rm["confirmed"] if d["code"] == "BROKEN-DOC-LINK"] == [("BROKEN-DOC-LINK", 5), ("BROKEN-DOC-LINK", 14)] and any("single-expression" in u for u in rm["unchecked"])
    ff = "try: pass\n\f\f\fexcept Exception: pass\n"; assert _ast("d.py", ff)[1][0]["line"] == 5 and "except Exception" in au.rds_repo_pack._snippet(tp, "d.py", 5, text_cache={"d.py": ff})[0]
    assert [d["code"] for d in _ast("parity.py", "def check_parity(a, b):\n    if a.requires_grad == True and b.requires_grad == True: a.backward(); b.backward()\n")[1]] == ["PARITY-SILENT-DETACH-SKIP"]
    for p_, s_, st_, w_ in (("s.py", "def f():\n    import p\n    return p\n", {"s", "p"}, ["p"]), ("k/c.py", "def f():\n    from . import h\n    return h\n", {"c", "h"}, ["h"]), ("k/c.py", "from .m import h\n", {"c", "m", "h"}, ["m"])): assert _ast(p_, s_, st_)[2] == w_


def test_v36_linear_scaling(monkeypatch):
    hl, bp, q24, tok, pcs, iml, n1, n2, jn = ("Authoriz" + "ation").lower(), "Be" + "arer ", "Q" * 24, "AbCd", sc.py_concat_secret_lines, sc.iter_md_links, (32, 64, 128), (64, 128, 256), lambda t, k: "".join(t % i for i in range(k))
    for fn, ns, kw in (
        (lambda n: pcs('x = f"' + '{("a" if flag else "b"):.1s}' * n + '"\n'), n1, {}), (lambda n: _ast("h.py", _AP + jn("    v%d = ns\n", n) + "    for _ in (): pass\n" * n + "    return ns.width\n"), n1, {}),
        (lambda n: _ast("i.py", jn("import builtins as b%d\n", n) + jn("def f%d(): pass\n", n)), n1, {}), (lambda n: iml('[A](<b> "' * n), n2, {}), (lambda n: iml("](" * (n * 4)), n2, {}), (lambda n: iml("[A](<b> " * n), n2, {}),
        (lambda n: pcs(f"{hl}, *b = " * n + f'["{bp}{tok}", "' + "\u2028" * n + '"]\n'), n1, {}), (lambda n: pcs(f"{hl}, *b = " * n + "['x', 'y'," + "*xs," * n + "]\n"), n1, {}),
        (lambda n: pcs("x = " + "'a' if False else " * n + "'b'\n"), n1, {}), (lambda n: pcs('x = f"' + jn("{'' if v%d else ''}", n) + '"\n'), n1, {}),
        (lambda n: _ast("ap.py", _AP0 + f"    a = {_P}(conflict_handler='resolve'); b = {_P}(); b.{_AA}('--w')\n" + f"    a.{_AA}('--w')\n" * n + f"    ns = a.{_PA}([])\n" * n + f"    ns = b.{_PA}([]); _ = ns.w\n" * n), (16, 32, 64), {}),
        (lambda m: _ast("p9.py", _AP0 + jn(f"    p%d = {_P}()\n", m) + f"    q = {_P}()\n" + "".join(f"    p{i}.{_AA}('--f{j}')\n" for i in range(m) for j in range(m)) + "".join(f"    ns = p{i}.{_PA}([])\n" for i in range(m) for _ in range(m)) + "".join(f"    ns = q.{_PA}([])\n" + jn("    _ = ns.f%d\n", m) for _ in range(m))), (4, 8, 16), {"ms_": 4.6, "r4": 19.0}),
        (lambda n: _ast("ef.py", f"from argparse import {_P}\ndef f(k):\n    p = {_P}(); p.{_AA}('--w'); ns = p.{_PA}([])\n    if k == 0: v0 = 0\n" + "".join(f"    elif k == {i}: v{i} = {i}\n" for i in range(1, n)) + "    return ns.w\n"), n1, {}),
        (lambda n: sc.scrub_json_obj({f"sk-{q24}_{i}": i for i in range(n)}), n1, {}), (lambda n: _ast("pa.py", "def check_parity():\n    # " + "if x.requires_grad and " * (n * 2) + "end\n    pass\n"), n2, {}),
    ): _lin(monkeypatch, fn, ns, **kw)
    if sys.version_info >= (3, 12): _lin(monkeypatch, lambda n: _ast("cl.py", _AP + "    class B:\n" + jn("        def m%d[T](self): pass\n", n)), n1)
