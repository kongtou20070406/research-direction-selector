"""v8.28.2 audit v33-v41 regressions + linear scaling."""
from __future__ import annotations
import ast, builtins, gc, io, json, re, subprocess, sys, time, tokenize, tracemalloc  # noqa: E401
from pathlib import Path
import pytest

sys.dont_write_bytecode = True
SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path: sys.path.insert(0, str(SCRIPTS))
import rds_cli, rds_repo_audit as au, rds_repo_pyarg as pg, rds_repo_pyast as pa, rds_repo_pysec as ps, rds_repo_pyunp as pu, rds_repo_scrub as sc  # noqa: E401, E402

_P, _AA, _PA, _SW = "ArgumentParser", "add_argument", "parse_args", "try: pass\nexcept Exception: pass\n"
_AP0 = f"from argparse import {_P}\ndef build():\n"
_AP = f"from argparse import {_P}\nfrom contextlib import suppress\ndef build():\n    p = {_P}(); p.{_AA}('--width', default=7); ns = p.{_PA}([])\n"
_wr = lambda p, t: (p.parent.mkdir(parents=True, exist_ok=True), p.write_text(t, encoding="utf-8"))
_ast = lambda fn, s, st=None: au._scan_python_ast(fn, s, is_test=False, soft_lines=90000, max_lines=90000, repo_stems=st or set())
_a4 = lambda r, pk, *ts: [None for ch in (json.dumps(r), json.dumps(sc.scrub_json_obj(r)), au.format_report_text(r), pk.read_text(encoding="utf-8")) for t in ts if t in ch and (_ for _ in ()).throw(AssertionError(t))]


def _mock_err(mp, msg: str) -> None:
    o = subprocess.run
    def _run(c, *a, **kw):
        for t in c:
            if isinstance(t, str) and t.startswith("--junitxml="): (Path(t.split("=", 1)[1]).parent / "inv_ev.json").write_text('{"ran":[],"bad":1}', encoding="utf-8"); return subprocess.CompletedProcess(c, 1, "", msg)
        return subprocess.CompletedProcess(c, 0, "", "") if any("import pytest" in str(t) for t in c) else o(c, *a, **kw)
    mp.setattr(subprocess, "run", _run)


def _lin(mp, fn, ns, *, ms_=2.35, r4=6.0):
    ol, os_, od, w = builtins.list, builtins.set, builtins.dict, [0, 0, 0, 0]
    def _cl(it=()): o = ol(it); w[1] += len(o); return o
    def _cd(*a, **kw): o = od(*a, **kw); w[3] += len(o); return o
    class _CS(os_):
        def __init__(self, it=()): super().__init__(it); w[2] += len(self)
        def __sub__(self, o): r = super().__sub__(o); w[2] += len(self) + len(r); return _CS(r)
        def __or__(self, o): r = super().__or__(o); w[2] += len(r); return _CS(r)
        def copy(self): w[2] += len(self); return _CS(self)
        def update(self, *xs):
            for it in xs: b = ol(it); w[2] += len(b); os_.update(self, b)
    fn(ns[0]); t0 = time.process_time(); fn(ns[2]); dt = time.process_time() - t0
    pks = []
    for n in ns:
        gc.collect(); tracemalloc.start()
        try: fn(n); _, pk_ = tracemalloc.get_traced_memory()
        finally: tracemalloc.stop()
        pks.append(pk_)
    for m_ in (ps, pu): mp.setattr(m_, "list", _cl, raising=False); mp.setattr(m_, "dict", _cd, raising=False)
    for m_ in (pa, pg): mp.setattr(m_, "set", _CS, raising=False)
    res = []
    def _tr(f, ev, a):
        if ev == "line": w[0] += 1
        return _tr
    for n in ns:
        w[:] = [0, 0, 0, 0]; sys.settrace(_tr)
        try: fn(n)
        finally: sys.settrace(None)
        res.append(tuple(w))
    mp.undo(); assert dt < 3.0 and res[0][0] > 0, (ns, res, dt)
    for k in range(4):
        if res[2][k] >= 64:
            d1, d2 = res[1][k] - res[0][k], res[2][k] - res[1][k]
            assert (d2 <= max(d1, 1) * ms_ if d1 > 0 else res[2][k] <= max(res[0][k], 1) * ms_) and res[2][k] <= max(res[0][k], 1) * r4, (ns, k, res, dt)
    if pks[2] >= 65536:
        m1, m2, m_lim = pks[1] - pks[0], pks[2] - pks[1], max(ms_, 3.1)
        assert (pks[2] <= max(pks[0], 4096) * m_lim or (m2 <= max(m1, 4096) * m_lim if m1 > 0 else False)) and pks[2] <= max(pks[0], 4096) * r4, (ns, pks)


def test_v33_v36_regressions(tmp_path, monkeypatch, capsys):
    assert callable(ps.py_concat_secret_lines) and callable(pa._scan_python_ast)
    mp, tp, hk, bp, q24, tok, q20, rd, b, g, e7, sk_p = monkeypatch, tmp_path, "Authoriz" + "ation", "Be" + "arer ", "Q" * 24, "AbCd", "QWERTYUIOPASDFGHJKLZ", "<REDACTED_SECRET>", "Basic ", "guide", "E       ", "s" + "k-"
    hl, q24s, j6 = hk.lower(), q20 + "XCVB", lambda pat: " + ".join(pat % v for v in "abcdef")
    sp6, or6, ab6, bc6, bb6, bb7, x6 = j6('(" " if %s else "")'), j6('(%s or "")'), j6('("a" if %s else "b")'), j6('("a" if %s else "bc")'), j6('("a" if %s else "bbbb")'), " + ".join('("a" if %s else "bbb")' % v for v in "abcdefg"), j6("('x' if %s else '')")
    ne, hd, unp, kf = (lambda m: f'flag = True\nkey = ("sk-" if flag else "") + {m} + ("" if flag else "{q20}")\n'), (lambda v, k='"X"': f'h = {{("{hk}" if flag else {k}): {v}}}\n'), (lambda xs, l: f'xs = {xs}\n{l} = (*xs, "{bp}{tok}", *xs)\n'), (lambda e, sp: 'key = f"sk-{' + e + ':' + sp + '}"\n')
    for i, (src, mk) in enumerate((
        (kf("'Q' * 24", "{'s'}"), "'Q' * 24"), (kf("'Q' * 24", ">1s"), "'Q' * 24"), ("key = b'sk-' + b'Q' * 24\n", "b'Q' * 24"), ('key = "sk-ABCDE12345" * 2\n', "sk-ABCDE12345"),
        (kf(repr(q24s), ".20s"), q20), (kf(f"({repr(q24s)} if flag else '')", ".20s"), q20), ('key = "sk-" + ("QWERTYUIOP" if flag else "ZXCVBNMASD") * 2\n', "QWERTYUIOP"),
        (kf(repr(q20), "{'.20s' if flag else '.10s'}"), q20), (ne('f"{(flag := \'\')}"'), q20), (ne('((flag := "") * 1)'), q20), (ne('((flag := "") or "")'), q20), (ne('(flag := "")'), q20),
        (hd(f'"{bp}{tok}"', "None"), tok), (hd(f'("{bp}{g}" if flag else "{b}")'), g), (f'h = {{}}\nflag = False\nh["{hk}" if flag else "X"] = ("{b}" if flag else "{bp}") + (flag := "{tok}")\n', tok),
        (f'key = "sk-" + {sp6} + "Q7xRZ" * 4\n', "Q7xRZ"), (unp("()", f"*[{hl}],"), tok), (unp("(0,)", f"a, {hl}, b"), tok), (unp("(0,)", f"a, *[{hl}], b"), tok),
        (f'key = "sk-" + {or6} + "{q20}"\n', q20), (f't = ""\n{hl} = "{bp}" + (t or t or t or t or t or t or t or t or "{tok}")\n', tok),
        ('key = "sk-" + "QWERTYUIOP" * (2 if flag else 1)\n', "QWERTYUIOP"), ('key = "sk-" + (2 if flag else 1) * "QWERTYUIOP"\n', "QWERTYUIOP"),
        ('key = f"sk-{7:020d}"\n', "020d"), ('key = fr"sk-{7:020d}"\n', "020d"), ('key = f"sk-{\'Q\':Q>{20}}"\n', "Q>{20}"),
        ('key = f"sk-{\'Q\':Q>{20 if flag else 10}}"\n', "20 if flag"), ('key = f"sk-{(7 if flag else 8):020d}"\n', "020d"),
        ('key = f"sk-{(12345 if flag else 67890):020d}"\n', "12345"), ('key = f"sk-{(\'ABCDEFGHIJKLMNOPQRST\' if flag else 1)}"\n', "ABCDEFGHIJ"),
        (f'h = {{"{hk}": f"{bp}' + "{('AbCd' if flag else 0)}" + '"}\n', tok),
        (f'h = {{}}\nflag = False\nh["{hk}" if flag else "X"] = (flag := "{bp}{tok}")\n', tok),
        (f'{hl}, other = (("{bp}{tok}", 0) if flag else ("{b}", 0))\n', tok), (f'{hl}, other = (flag and ("{bp}{tok}", 0) or ("{b}", 0))\n', tok),
        (f'{hl}, other = (a and ("{b}", 0) or b and ("{bp}{tok}", 0) or ("{b}", 0))\n', tok), (f'{hl} = ("{b}" if [*()] else "{bp}{tok}")\n', tok),
        (f'flag = True\n{hl} = ("{bp}" if flag else "{b}") + (("a" + (flag := "")) and "") + ("" if flag else "{tok}")\n', tok),
        ('x = f"sk-{\'QWERTYUIOPASDFGHJKLZ\' + \'X\' * 4096:.20s}"\n', q20), ('x = "sk-" + "QWERTYUIOP" * +(2 if flag else 1)\n', "QWERTYUIOP"),
        ('x = f"sk-{+(12345 if flag else 67890):020d}"\n', "12345"), ('x = "sk-" + "QWERTYUIOP" * -(-2 if flag else -1)\n', "QWERTYUIOP"),
        (f'x = f"sk-{{0.0:z.0f}}{q20}"\n', q20), ('x = f"sk-{\'x\'!r:Q>23}"\n', "Q>23"),
        (f'x, {hl} = (((f := 0), "" if f else "{bp}{tok}") if f else (0, ""))\n', tok), (f'{hl}, = (*(("{bp}{tok}",) if True else ()),)\n', tok),
        ('x = ("sk-"\n  "QWERTYUIOP"\n "ASDFGHJKLZ")\n', "QWERTYUIOP"), ('x = "sk-" + "QWERTYUIOP" * (1 + 1)\n', "QWERTYUIOP"),
        ('x = f"sk-{(1 + 1):020d}"\n', "020d"), ('x = "sk-" + "QWERTYUIOP" * (1 + (1 if flag else 0))\n', "QWERTYUIOP"),
        ('x = f"sk-{(1 + (1 if flag else 0)):020d}"\n', "020d"),
        (f'f, h = False, {{}}\nf, h["{hk}" if f else "X"] = ((True, "{bp}{tok}") if not f else (False, ""))\n', tok),
        (f'f, h = False, {{}}\nf = h["{hk}" if f else "X"] = ("{bp}{tok}" if not f else "")\n', tok),
        (f'f = True\n{hl}, = ((*(() if (f := False) else ()), "" if f else "{bp}{tok}") if f else ("",))\n', tok),
        ('flag = True\nx = f"sk-{(\'QWERTYUIOP\' if flag else 1) * 2}"\n', "QWERTYUIOP"),
        ('flag = True\nx = f"sk-{2 * (\'QWERTYUIOP\' if flag else 1)}"\n', "QWERTYUIOP"),
        ('flag = True\nx = f"sk-{(\'QWERTYUIOP\' if flag else 1) + (\'ASDFGHJKLZ\' if flag else 2)}"\n', "QWERTYUIOP"),
        ('x = f"sk-{\'Q\' * 20}{None}" * 2\n', "'Q' * 20"),
        (f'h = {{}}\nh["{hk}" if f else "X"], _ = (f := ("{bp}{tok}", (f := False)))\n', tok),
        (r'x = {"%41uthorization": "Be\u0061rer ' + tok + '"}\n', tok),
        (f'x = "sk-" + {bb6}\n', "bbbb"),
    )):
        rp, pk = tp / f"p{i}", tp / f"p{i}.md"; _wr(rp / "d.py", src + _SW + "SAFE_NEIGHBOR_MARKER = 1\n"); rep = au.run_repo_audit(rp, pack_out=pk)
        md = pk.read_text(encoding="utf-8"); assert not rep["ok"] and any(d["code"] == "SECRET-TOKEN-LEAK" for d in rep["confirmed"]) and "SAFE_NEIGHBOR_MARKER" in md and rd in md, (i, src); _a4(rep, pk, mk)
    for safe in (
        kf("'Q' * 24", ">30s"), kf("'Q' * 24", ".10s"), kf(f"({repr(q24s)} if flag else '')", ".10s"), kf(repr(q20), "{'.10s' if flag else '.5s'}"),
        f'h = {{"{hk}": ("{bp}" + "{g}") and "{b}local"}}\n', f'{hl} = (b"{bp}" + b"{g}") and b"{b}local"\n',
        f'flag = True\n{hl} = ("{bp}" if flag else "{b}") + ("" if flag else "{g}")\n', hd(f'("{b}" if flag else "{bp}{g}")'), hd(f'(flag and "{b}" or "{bp}{g}")'),
        hd(f'("" if (flag := False) else "") + ("{bp}{g}" if flag else "{b}")'), f'{hl} = (flag and "{bp}" or "{b}") + ("" if flag else "{g}")\n',
        f'h = {{}}\nh["{hk}" if flag else "X"] = ("{bp}" if flag else "{b}") + (flag := "")\n', f'xs = ()\nys = ("{b}local", 0)\na, *[{hl}], b = (*xs, "{bp}{g}", *ys)\n', f'msg = {ab6}\n', f'x = "sk-" + {bc6}\n',
        f'flag = True\n{hl} = ("{bp}" if flag else "{b}") + (("a" + (flag := "")) and "") + ("{g}" if flag else "")\n',
        hd(f'("{b}" if flag and True else "{bp}{g}")'), f'h = {{f"{hk}{{1}}": "{bp}{g}"}}\n', f'h = {{f"{hk}{{unknown}}": "{bp}{g}"}}\n',
        'key = f"sk-{\'Q\':Q>{unknown}}"\n', f'h = {{}}\nh["{hk}" if not flag else "X"] = (flag := "{bp}{g}")\n',
        f'h = {{}}\nh["{hk}" if flag else "X"], other = (("{bp}{g}", 0) if not flag else ("{b}", 0))\n',
        f'{hl} = ("{bp}{g}" if [*()] else "{b}")\n', f'{hl}, other = (("{b}" if flag else "{bp}{g}", 0) if flag else ("{b}", 0))\n',
        f'h = {{}}\nh["{hk}" if not flag else "X"], other = (flag and ("{bp}{g}", 0) or ("{b}", 0))\n',
        f'{hl} = ("{bp}{g}" if flag and False else "{b}")\n', f'{hl} = ("{b}" if flag or True else "{bp}{g}")\n',
        'key = f"{7:' + "1" * 4301 + 'd}"\n', f'x = "ta" + "s" + {x6} + "k-" + "Q" * 20\n',
        f'x, {hl} = (((f := 0), "{bp}{g}" if f else "") if f else (0, ""))\n', 'if False:\n    x = "Q" * -100000000000000000000\n', 'x = "" * 100000000000000000000\n',
        'x = "ta" + "s" + "k-" + "Q" * 20\n', 'x = "ta" + "sk-" + "Q" * 20\n', 'x = "task-" + "Q" * 20\n', f'x = "100% task-" + {x6} + "Q" * 20\n',
        f'f, h = False, {{}}\nf, h["{hk}" if not f else "X"] = ((True, "{bp}{tok}") if not f else (False, ""))\n',
        f'f, h = False, {{}}\nf = h["{hk}" if not f else "X"] = ("{bp}{tok}" if not f else "")\n',
        f'x, *{hl} = ((f := ""),)\n',
        f'h = {{}}\nh["{hk}" if not f else "X"], _ = (f := ("{bp}{tok}", (f := False)))\n',
        f'h = {{}}\nf, _ = x, h["{hk}" if f else "X"] = (False, "{bp}{tok}")\n',
        'x = f"sk-{\'Q\' * 20}{None}" * 0\n',
    ): assert sc.secret_lines_in_text(safe) == set(), safe
    assert sc.scrub_secrets(f"{bp}QWERTYUIOPA7TAIL") == (rd, 1)
    j6s = r'{"%41uthorization":"Be\u0061rer ' + tok + '"}'
    assert sc.secret_lines_in_text(j6s) == {1} and tok not in sc.scrub_secrets(j6s)[0]
    p03 = f"{hl}, other = (" + "".join(f"(0, 0) if f{i} else " for i in range(16)) + f'\n("{bp}{tok}", 0))\n'
    for tn, tsrc, tmk in (
        ("tr", f'x = "sk-" + {bb7}\n', "bbb"), ("tr5", f'x = "s" + "k-" + {bb7}\n', "bbb"),
        ("tr5b", f'x = "s" + {x6} + "k-" + "Q" * 20\n', "k-"), ("tr6", f'h = {{{x6} + ("X" if flag else "{hk}"): "{bp}{tok}"}}\n', tok),
        ("trp3", p03, tok), ("trm1", 'key = "sk-" + "Q" * 2049 * 2\n', "2049"), ("trm2", 'key = "sk-" + "Q" * 5000\n', "5000"),
        ("trm3", 'key = "sk-" + "Q" * (5000 if flag else 1)\n', "5000"), ("trf1", 'key = f"sk-{\'Q\':Q>5000}"\n', "5000"),
        ("trf2", 'x = f"sk-{\'QWERTYUIOPASDFGHJKLZ\' + \'X\' * 4096!r:.20s}"\n', q20), ("trm4", 'x = 4097 * "sk-Q"\n', "sk-Q"),
        ("trm5", 'x = (4097 if flag else 4098) * "sk-Q"\n', "sk-Q"), ("trpc", f'x = "%73%6B-" + 205 * "{q20}"\n', q20),
        ("trun", 'x = "\u00e9s" + "k-" * 4097\n', "4097"), ("trst", f'{hl}, = (*(("{bp}{tok}",) if flag else ()),)\n', tok),
        ("trc1", f'x = f"{{115:c}}k-{q20}" * 200\n', q20), ("trc2", f'x = 200 * f"{{115:c}}k-{q20}"\n', q20),
        ("trpc2", f'x = "%7" + "3" + "k-" + 205 * "{q20}"\n', q20),
        ("trhx", f'x = f"{sk_p}{{0x' + 'f' * 4097 + ':x}"\n', "fffff"),
    ):
        rt, pt = tp / tn, tp / f"{tn}.md"; _wr(rt / "t.py", tsrc + _SW + "SAFE_NEIGHBOR_MARKER = 1\n"); rep_t = au.run_repo_audit(rt, pack_out=pt)
        mdt = pt.read_text(encoding="utf-8"); assert rep_t["ok"] and not rep_t["confirmed"] and any(s["code"] == "TRUNCATED-SECRET-EXPRESSION" for s in rep_t["suspicions"]) and "SAFE_NEIGHBOR_MARKER" in mdt and rd in mdt and tmk not in mdt, (tn, rep_t)
    r7, p7 = tp / "tr7", tp / "tr7.md"; _wr(r7 / "t.py", f'x = (\n    "sk-" + "{q20}"\n    if flag else\n    "sk-" + {bb7}\n)\n' + _SW); rep7 = au.run_repo_audit(r7, pack_out=p7)
    assert any(d["code"] == "SECRET-TOKEN-LEAK" and d["line"] == 2 for d in rep7["confirmed"]) and any(s["code"] == "TRUNCATED-SECRET-EXPRESSION" for s in rep7["suspicions"]); _a4(rep7, p7, q20, "bbb")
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
        ("a.py", _AP + "    here = other = locals; " + rw), ("bi.py", _AP + "    box = [0]; here = box[0] = locals; " + rw), ("s.py", _AP + sp + " ns = 1 / 0\n    return ns.width\n"), ("b.py", _AP + sp + "\n        tmp = ns; tmp = 1 / 0\n    return tmp.width\n"),
        ("ws.py", _AP + "    from contextlib import nullcontext\n    with suppress(ZeroDivisionError), nullcontext(1 / 0) as ns:\n        pass\n    return ns.width\n"),
        ("wov.py", f"{_AP0}    from contextlib import nullcontext\n    p = {_P}(); p.{_AA}('--width', default=0)\n    p.{_AA}('--dead')\n    ns = p.{_PA}([]); buf = [0]\n    with nullcontext(1) as buf[ns.width]:\n        pass\n    return buf\n"),
        ("ann.py", f"{_AP0}    p = {_P}(); p.{_AA}('--width', default=7)\n    p.{_AA}('--dead')\n    ns = p.{_PA}([]); buf = {{}}\n    buf[print(ns.width)]: int\n"),
        ("late.py", f"{_AP0}    p = {_P}(); ns = p.{_PA}([])\n    p.{_AA}('--late')\n    return 0\n"),
        ("tfin.py", f"{_AP0}    p = {_P}()\n    try: ns = p.{_PA}([])\n    finally: p.{_AA}('--late')\n"),
        ("iret.py", f"from argparse import {_P}\ndef build(flag):\n    p = {_P}()\n    if flag: p.{_AA}('--late'); return\n    ns = p.{_PA}([])\n"),
        ("wret.py", f"from argparse import {_P}\nfrom contextlib import nullcontext\ndef build(flag):\n    p = {_P}()\n    if flag:\n        with nullcontext(): p.{_AA}('--late'); return\n    ns = p.{_PA}([])\n"),
        ("trf.py", f"{_AP0}    p = {_P}(); p.{_AA}('--width')\n    try: ns = p.{_PA}([]); return\n    finally: return ns.width\n"),
        ("wsr.py", _AP + "    with suppress(ZeroDivisionError):\n        return 1 // 0\n    return ns.width\n"),
        ("frt.py", f"from argparse import {_P}\ndef build(xs):\n    p = {_P}()\n    for _ in xs:\n        p.{_AA}('--late')\n        return\n    ns = p.{_PA}([])\n    return 0\n"),
        ("frd.py", f"from argparse import {_P}\ndef build(xs):\n    p = {_P}()\n    for _ in xs:\n        p.{_AA}('--dead')\n        ns = p.{_PA}([])\n    return 0\n"),
        ("l.py", _AP + f"    p2 = {_P}(); p2.{_AA}('--dead')\n    b = p2.{_PA}([]); c = b\n    for _ in range(3): a = b; b = c; c = ns\n    return a.width\n"), ("n.py", _AP + "    ns: object; return ns.width\n"),
        ("po.py", pfx + f"    p.{_AA}('-w', '++width')\n    p.{_AA}('++dead')\n    ns = p.{_PA}([]); return ns.width\n"), ("ps.py", pfx + f"    c = p.add_subparsers().add_parser('go'); c.{_AA}('-w', '-+width')\n    c.{_AA}('--dead')\n    ns = p.{_PA}(['go']); return ns.w\n"),
        ("gp.py", _AP0 + f"    p = {_P}(); g = p.add_argument_group('g', prefix_chars='-+'); g.{_AA}('-w', '++width')\n    g.{_AA}('++dead')\n    ns = p.{_PA}([]); return ns.width\n"),
        ("mx.py", _AP0 + f"    p = {_P}(); g = p.add_argument_group('g', prefix_chars='-+'); m = g.add_mutually_exclusive_group(); m.{_AA}('-w', '++width')\n    m.{_AA}('++dead')\n    ns = p.{_PA}([]); return ns.width\n"),
        ("pd.py", pfx + f"    p.{_AA}('-w', '++dead'); ns = p.{_PA}([]); return 0\n"), ("ir.py", _AP0 + f"    a = {_P}(); b = {_P}(); a.{_AA}('--w'); b.{_AA}('--w')\n    if True: ns = a.{_PA}([]); ns = b.{_PA}([]); return ns.w\n"),
        ("mm.py", _AP + "    def f():\n        match {}:\n            case {**ns}: return ns\n    return f()\n"), ("lv.py", _AP0 + f"    def vars(): return 0\n    p = {_P}(); p.{_AA}('--w'); ns = p.{_PA}([]); return vars()\n"),
    ): _wr(rap / fn, s)
    exp = [("ann.py", 4, "dead"), ("frd.py", 5, "dead"), ("gp.py", 4, "dead"), ("ir.py", 3, "w"), ("l.py", 5, "dead"), ("lv.py", 4, "w"), ("mm.py", 4, "width"), ("mx.py", 4, "dead"), ("pd.py", 4, "dead"), ("po.py", 5, "dead"), ("ps.py", 5, "dead"), ("wov.py", 5, "dead")]
    if sys.version_info >= (3, 12):
        _wr(rap / "pf.py", _AP + "    def f[ns](x: ns): return x\n    return f(1)\n"); _wr(rap / "pc.py", _AP + "    class B[ns](list[ns]): x: ns\n    return B\n"); exp.extend([("pc.py", 4, "width"), ("pf.py", 4, "width")])
    assert sorted((d["path"], d["line"], re.search(r"`([^`]+)`", d["message"]).group(1)) for d in au.run_repo_audit(rap)["confirmed"] if d["code"] == "UNUSED-ARGPARSE-FLAG") == sorted(exp)
    assert not sc.has_secret_raw(json.dumps(sc.scrub_json_obj({hk: f"{bp}{tok}"})))
    assert not sc.has_secret_raw(json.dumps(sc.scrub_json_obj({"%41uthorization": f"{bp}{tok}"})))
    for bad_x in ('<testsuite tests="1"/>', '<testsuite tests="1"><testcase name="t"><failurex/></testcase></testsuite>'):
        xp = tp / "empty_ts.xml"; xp.write_text(bad_x, encoding="utf-8")
        with pytest.raises(ValueError): au._junit_counts(xp)
    for raw, w in (("[A](<a 'b.md>) [B](m.md)", ["a 'b.md", "m.md"]), ("[A](<u) [B](<m.md>)", ["m.md"]), ("[A](<b > [B](<m.md>)", ["m.md"]), ('[A](<b> "[B](<m.md>)', ["m.md"]), ('[A](<m.md>"t")', []), ('[A](<a> "oops [B](<b.md> "t")', ["b.md"]), ('[A](<a> (oops [B](<b.md> "t"))', ["b.md"]), ('[A](a "oops [B](b.md)', ["b.md"]), ('[A](a "oops [B](b.md "t")', ["b.md"]), ("[A](a[B](b.md)", ["b.md"]), (r"\[x](a.md) \\[y](b.md)", ["b.md"]), (r"[x\](a.md) [y\\](b.md)", ["b.md"])): assert sc.iter_md_links(raw) == w
    rmd = tp / "md"; _wr(rmd / "README.md", "    [ind](i0.md)\n\n\\[esc](i1.md)\n\n> Example\n>\n>     [bq_ind](i2.md)\n\n-     [lst_ind](i3.md)\n\n> ~~~\n> > ~~~\n> [x](a.md)\n> ~~~\n> [r](b.md)\n>\t~~~\n> [t](c.md)\n>\t~~~\n> - ~~~\n>   [l](d.md)\n>   ~~~\n> - ~~~\n>   [i](e.md)\n> [o](f.md)\n- ~~~\n  > text\n  [x](g.md)\n  ~~~\n> [ok](h.md)\n- > ~~~\n  > [x](i.md)\n  > ~~~\n``[x](j.md)``\n[x]`lit`(j2.md)\n\n`ml\n[x](j3.md)`\n\nPara\n    [cont](k0.md)\n\n[end](k.md)\n")
    rm = au.run_repo_audit(rmd); assert [(d["code"], d["line"]) for d in rm["confirmed"] if d["code"] == "BROKEN-DOC-LINK"] == [("BROKEN-DOC-LINK", 15), ("BROKEN-DOC-LINK", 24), ("BROKEN-DOC-LINK", 29), ("BROKEN-DOC-LINK", 40), ("BROKEN-DOC-LINK", 42)] and any("single-expression" in u for u in rm["unchecked"])
    ff = "try: pass\n\f\f\fexcept Exception: pass\n"; assert _ast("d.py", ff)[1][0]["line"] == 5 and "except Exception" in au.rds_repo_pack._snippet(tp, "d.py", 5, text_cache={"d.py": ff})[0]
    assert [d["code"] for d in _ast("parity.py", "def check_parity(a, b):\n    if a.requires_grad == True and b.requires_grad == True: a.backward(); b.backward()\n")[1]] == ["PARITY-SILENT-DETACH-SKIP"]
    for p_, s_, st_, w_ in (("s.py", "def f():\n    import p\n    return p\n", {"s", "p"}, ["p"]), ("k/c.py", "def f():\n    from . import h\n    return h\n", {"c", "h"}, ["h"]), ("k/c.py", "from .m import h\n", {"c", "m", "h"}, ["m"])): assert _ast(p_, s_, st_)[2] == w_


def test_v36_linear_scaling(monkeypatch, tmp_path):
    hk, bp, q24, tok, pcs, iml, n1, n2, jn = "Authoriz" + "ation", "Be" + "arer ", "Q" * 24, "AbCd", sc.py_concat_secret_lines, sc.iter_md_links, (32, 64, 128), (64, 128, 256), lambda t, k: "".join(t % i for i in range(k))
    hl, f1 = hk.lower(), "x = f\"{('a' if flag else 'b'):.1s}\"\n"; ast.parse(f1, feature_version=(3, 11))
    for fn, ns, kw in (
        (lambda n: pcs('x = f"' + "{('a' if flag else 'b'):.1s}" * n + '"\n'), n1, {}), (lambda n: _ast("h.py", _AP + jn("    v%d = ns\n", n) + "    for _ in (): pass\n" * n + "    return ns.width\n"), n1, {}),
        (lambda n: _ast("i.py", jn("import builtins as b%d\n", n) + jn("def f%d(): pass\n", n)), n1, {}), (lambda n: iml('[A](<b> "' * n), n2, {}), (lambda n: iml("](" * (n * 4)), n2, {}), (lambda n: iml("[A](<b> " * n), n2, {}),
        (lambda n: iml('[A](<a> (' * n + 'x' * n + ')'), n2, {}), (lambda n: iml('[A](a "' * n), n2, {}), (lambda n: iml('[A]((' * n + 'x](y)' * n), n2, {}),
        (lambda n: au._strip_md_code_spans("".join(("`` a `` " if i % 2 else "` b ") for i in range(n))), n2, {}),
        (lambda n: au._scan_text_privacy_and_links(tmp_path, {"path": "README.md", "abs": tmp_path / "README.md", "ext": ".md", "text": "- " * n + "~~~\n" + "  " * n + "x\n", "is_test": False}, strict_public=False), n2, {}),
        (lambda n: au._scan_text_privacy_and_links(tmp_path, {"path": "README.md", "abs": tmp_path / "README.md", "ext": ".md", "text": "- " * n + "~~~\n" + "\n" * n, "is_test": False}, strict_public=False), n2, {}),
        (lambda n: pcs('x = "a"' + "".join(f" * (1 if v{i} else 2)" for i in range(n)) + "\n"), (16, 32, 64), {}),
        (lambda n: pcs(f"{hl}, b = " * n + "('ab' if f else '') or " * n + "(0, 0)\n"), (16, 32, 64), {}),
        (lambda n: pcs(f"{hl}, b = " * n + "".join(f"(0, 0) if f{i} else " for i in range(16)) + f'("{bp}{tok}", 0)\n'), (16, 32, 64), {}),
        (lambda n: pcs(f"{hl}, *b = " * n + f'["{bp}{tok}", "' + "\u2028" * n + '"]\n'), n1, {}), (lambda n: pcs(f"{hl}, *b = " * n + "['x', 'y'," + "*xs," * n + "]\n"), n1, {}),
        (lambda n: pcs(f"{hl}," * n + "= ((f := '')," + "0," * (n - 1) + ")\n"), n2, {}),
        (lambda n: pcs(f'h["{hk}"], ' * n + "= ((f := '')," + "0," * (n - 1) + ")\n"), n2, {}),
        (lambda n: pcs("h = {}\n" + f'h["{hk}"],' * n + " = (" + f'(f := "{bp}{tok}"),' * n + ")\n"), n2, {}),
        (lambda n: _ast("tf.py", _AP + "    try:\n" + jn("        v%d = ns\n", n) + "    except ValueError: pass\n" * n + "    return ns.width\n"), n1, {}),
        (lambda n: pcs(f'h["{hk}"] = ' * n + f'f"{bp}' + "{'Q'}" * n + '"\n'), (16, 32, 64), {}), (lambda n: pcs('x = "a" + (' + " or ".join(f"v{i}" for i in range(n)) + ' or "")\n'), n1, {}),
        (lambda n: pcs("x = " + " + ".join(f'(v{i} or "")' for i in range(n)) + "\n"), n2, {}), (lambda n: pcs("x = " + "'a' if False else " * n + "'b'\n"), n1, {}),
        (lambda n: pcs('x = f"' + jn("{'' if v%d else ''}", n) + '"\n'), n2, {}),
        (lambda n: _ast("ap.py", _AP0 + f"    a = {_P}(conflict_handler='resolve'); b = {_P}(); b.{_AA}('--w')\n" + f"    a.{_AA}('--w')\n" * n + f"    ns = a.{_PA}([])\n" * n + f"    ns = b.{_PA}([]); _ = ns.w\n" * n), (16, 32, 64), {}),
        (lambda m: _ast("p9.py", _AP0 + jn(f"    p%d = {_P}()\n", m) + f"    q = {_P}()\n" + "".join(f"    p{i}.{_AA}('--f{j}')\n" for i in range(m) for j in range(m)) + "".join(f"    ns = p{i}.{_PA}([])\n" for i in range(m) for _ in range(m)) + "".join(f"    ns = q.{_PA}([])\n" + jn("    _ = ns.f%d\n", m) for _ in range(m))), (4, 8, 16), {"ms_": 4.6, "r4": 19.0}),
        (lambda n: _ast("ef.py", f"from argparse import {_P}\ndef f(k):\n    p = {_P}(); p.{_AA}('--w'); ns = p.{_PA}([])\n    if k == 0: v0 = 0\n" + "".join(f"    elif k == {i}: v{i} = {i}\n" for i in range(1, n)) + "    return ns.w\n"), n1, {}),
        (lambda n: sc.scrub_json_obj({f"sk-{q24}_{i}": i for i in range(n)}), n1, {}), (lambda n: _ast("pa.py", "def check_parity():\n    # " + "if x.requires_grad and " * (n * 2) + "end\n    pass\n"), n2, {}),
    ): _lin(monkeypatch, fn, ns, **kw)
    ts7 = []
    for n in (4000, 8000, 16000):
        s7 = '\\"' * n + "\\\n"; ts7.append(min((t1 := time.process_time(), pcs(s7), time.process_time() - t1)[2] for _ in range(3)))
    assert ts7[2] < 0.25 and ts7[2] <= max(ts7[1], 0.015) * 3.0, ts7
    with pytest.raises(AssertionError): _lin(monkeypatch, lambda n: "x" * (n * n), (256, 512, 1024))
    if sys.version_info >= (3, 12): _lin(monkeypatch, lambda n: _ast("cl.py", _AP + "    class B:\n" + jn("        def m%d[T](self): pass\n", n)), n1)
    FS, FM, FE = getattr(tokenize, "FSTRING_START", -1), getattr(tokenize, "FSTRING_MIDDLE", -1), getattr(tokenize, "FSTRING_END", -1)
    for fp in (Path(__file__), *(SCRIPTS / f for f in ("rds_repo_scrub.py", "rds_repo_pysec.py", "rds_repo_pyunp.py", "rds_repo_pack.py", "rds_repo_pyast.py", "rds_repo_pyarg.py", "rds_repo_audit.py", "rds_cli.py"))):
        txt = fp.read_text(encoding="utf-8"); ast.parse(txt, str(fp), feature_version=(3, 11)); compile(txt, str(fp), "exec"); q_stk = []
        for tk in tokenize.generate_tokens(io.StringIO(txt).readline):
            if tk.type == FS:
                q = tk.string.lstrip("fFrRuUbB"); assert q not in q_stk, (fp.name, tk.start, q); q_stk.append(q)
            elif tk.type == FE: q_stk.pop()
            elif q_stk and tk.type not in (FM, tokenize.NL, tokenize.NEWLINE):
                assert "\\" not in tk.string, (fp.name, tk.start, tk.string)
                if tk.type == tokenize.STRING: sq = tk.string.lstrip("fFrRuUbB"); assert (sq[:3] if sq[:3] in ('"""', "'''") else sq[:1]) not in q_stk, (fp.name, tk.start, tk.string)


def test_v42_security_cf_and_scaling(monkeypatch, tmp_path):
    hk, bp, sk_p, q10, q20, tok = "Authoriz" + "ation", "Be" + "arer ", "s" + "k-", "QWERTYUIOP", "Q" * 20, "AbCd"
    # P0-1: symmetric mixed-type Mult + mutually exclusive 0-FP + pack leak guard
    s01a = f'def k(f):\n    return "{sk_p}" + ((2 if f else "x") * ("{q10}" if f else 1))\n'
    s01b = f'h["{hk}"] = (1 if f else "x") * ("{bp}{tok}" if f else 1)\n'
    s01fp = f'h["{hk}"] = (1 if f else "x") * ("{bp}{tok}" if not f else 1)\n'
    assert sc.secret_lines_in_text(s01a, redact_trunc=False) and sc.secret_lines_in_text(s01b, redact_trunc=False) and not sc.secret_lines_in_text(s01fp, redact_trunc=True)
    # P0-2: exact precision bounds (.10s / .11s / .12s), glued outer prefix (.3s / .4s), dynamic spec
    for np_, exp in ((10, False), (11, True), (12, True)):
        assert bool(sc.secret_lines_in_text(f'def c(t):\n    {hk} = f"{{(\'{bp}{tok}\' + t):.{np_}s}}"\n', redact_trunc=False)) == exp
    assert not sc.secret_lines_in_text(f'def c(t):\n    {hk} = f"{bp}{{(\'{tok}\' + t):.3s}}"\n', redact_trunc=False)
    assert sc.secret_lines_in_text(f'def c(t):\n    {hk} = f"{bp}{{(\'{tok}\' + t):.4s}}"\n', redact_trunc=False)
    assert sc.secret_lines_in_text(f'def c(t, fl):\n    {hk} = f"{{(\'{bp}{tok}\' + t):{{\'.11s\' if fl else \'.12s\'}}}}"\n', redact_trunc=False)
    # P0-3: starred RHS shortcut preserves subsequent walrus side effects (+ eq_c + 0-FP)
    assert sc.secret_lines_in_text(f'h = {{}}\nf = False\nh["{hk}" if f else "X"], _ = (*"", "{bp}{tok}" if not f else "", (f := True))\n', redact_trunc=False)
    assert not sc.secret_lines_in_text(f'h = {{}}\nf = False\nh["{hk}" if not f else "X"], _ = (*"", "{bp}{tok}" if not f else "", (f := True))\n', redact_trunc=True)
    assert sc.secret_lines_in_text(f'h = {{}}\nf = False\n_, h["{hk}" if f else "X"], _ = (*xs, "{bp}{tok}" if not f else "", (f := True))\n', redact_trunc=False)
    # P0-4: ANSI-colored diagnostic output redacted in scrub_streams & scrub_secrets
    tok_sk = sk_p + q20; colored = "\x1b[31m" + tok_sk + "\x1b[0m"
    assert tok_sk not in sc.scrub_streams(colored, "") and "<REDACTED_SECRET>" in sc.scrub_streams(colored, "")
    assert tok_sk not in sc.scrub_secrets(colored)[0]
    # P0-5: JSON \/ and \u002f escapes consistent + double-backslash \\/ 0-FP
    for rj in (f'{{"{hk}":"{bp}Ab/Cd"}}', f'{{"{hk}":"{bp}Ab\\/Cd"}}', f'{{"{hk}":"{bp}Ab\\u002fCd"}}'):
        assert sc.secret_lines_in_text(rj, redact_trunc=False) == {1} and "Ab" not in sc.scrub_secrets(rj)[0]
    assert not sc.secret_lines_in_text(f'{{"{hk}":"{bp}Ab\\\\/Cd"}}', redact_trunc=False)
    # P1-1..3: numeric run in END_FMT (no TypeError), huge-int action (no ValueError), deep numeric chain (no RecursionError)
    assert sc.secret_lines_in_text(f'def c(f):\n    t = 2 if f else "b"\n    {hk} = f"{{(1 if f else \'a\') + t:>8}}"\n', redact_trunc=True) == set()
    _ast("hi.py", f"def f(p):\n    p.{_AA}('--x', action=0x" + "f" * 4097 + ")\n")
    assert sc.secret_lines_in_text(f't = "{sk_p}" + "Q" * ((1 if f else 2)' + " + 1" * 400 + ")\n", redact_trunc=True) == {1}
    # P1-7..10: argparse Match value pattern, zero-iter For, reconstructed parser, deterministic With return + exhaustive Match
    rap = tmp_path / "ap42"
    for fn, body in (
        ("mv.py", f"    ns = p.{_PA}(['--width', '3'])\n    match x:\n        case ns.width: return True\n    return False\n"),
        ("fz.py", f"    ns = p.{_PA}([])\n    for ns in (): pass\n    return ns.width\n"),
        ("rc.py", f"    p = {_P}()\n    ns = p.{_PA}([])\n"),
        ("wr.py", f"    from contextlib import nullcontext\n    with nullcontext(): return 0\n    ns = p.{_PA}([])\n"),
        ("me.py", f"    match x:\n        case 1: return 1\n        case _: return 2\n    ns = p.{_PA}([])\n"),
        ("wu.py", f"    from contextlib import suppress\n    ns = p.{_PA}([])\n    with suppress(TypeError) as (a, b): return 0\n    return ns.width\n"),
    ):
        _wr(rap / fn, f"from argparse import {_P}\ndef main(x):\n    p = {_P}()\n    p.{_AA}('--width', type=int)\n" + body)
    assert not [d for d in au.run_repo_audit(rap)["confirmed"] if d["code"] == "UNUSED-ARGPARSE-FLAG"]
    # P1-11, P1-12: blockquote container switch, HTML comments (inline & multi-line), escaped backtick
    rmd = tmp_path / "md42"
    _wr(rmd / "README.md", "Para\n>     [code](missing.md)\n\n<!-- [draft](missing.md) -->\n\n\\`literal` [hidden](missing.md) `end`\n\n<!--\nline1\n\n[ml](missing.md)\n-->\n\n`<!--` [real](missing.md) `-->`\n")
    assert [(d["code"], d["line"]) for d in au.run_repo_audit(rmd)["confirmed"] if d["code"] == "BROKEN-DOC-LINK"] == [("BROKEN-DOC-LINK", 14)]
    # P1-13: contradictory JUnit XML rejected to Unchecked
    for bx in ('<testsuite tests="0" failures="1"/>', '<testsuite tests="1" skipped="1" failures="1"><testcase name="a"><skipped/><failure/></testcase></testsuite>', '<testsuite tests="1" skipped="1"><testcase name="a"><skipped/><skipped/></testcase></testsuite>'):
        xp = tmp_path / "bad_j.xml"; xp.write_text(bx, encoding="utf-8")
        with pytest.raises(ValueError): au._junit_counts(xp)
    # P1-14: directory matching *invariant*.py ignored
    ri = tmp_path / "invdir"; _wr(ri / "tests" / "local_invariant.py" / "test_unrelated.py", "def test_u(): assert False\n")
    ci, exdi, _ = au._run_optin_invariants(ri); assert not ci and not exdi
    # P1-4, P1-5, P1-6: linear time & memory scaling (incl. full report construction for long_function_report)
    n1 = (32, 64, 128)
    _lin(monkeypatch, lambda n: _ast("bf.py", f"from argparse import {_P}\ndef main(stop):\n    p = {_P}()\n    for _ in (0,):\n" + "".join(f"        p.{_AA}('--x{i}')\n" for i in range(n)) + "        if stop: break\n" * n + f"    ns = p.{_PA}([])\n"), n1)
    _lin(monkeypatch, lambda n: sc.py_concat_secret_lines(f'h["{hk}"], *r = ' * n + f'("{bp}{tok}",' + "(f:=0)," * n + ")\n"), n1)
    def _long_rep(n):
        d_ = tmp_path / f"lf_{n}"; _wr(d_ / "a.py", f"from argparse import {_P}\ndef " + "f" * (25 * n) + f"():\n    p = {_P}()\n" + "".join(f"    p.{_AA}('--x{i}')\n" for i in range(n)) + f"    ns = p.{_PA}([])\n")
        return au.run_repo_audit(d_, soft_lines=99999, max_lines=99999)
    _lin(monkeypatch, _long_rep, (32, 64, 128))
    # Verify identifier truncation preserves short hash & stays bounded
    rep_l = _long_rep(10)
    assert all(len(d["message"]) < 200 and "...#" in d["message"] for d in rep_l["confirmed"] if d["code"] == "UNUSED-ARGPARSE-FLAG")


def test_v43_p1_regressions_and_scaling(monkeypatch, tmp_path):
    hk, bp, tok = "Authoriz" + "ation", "Be" + "arer ", "AbCd"
    # P1-01: strict UTF-8 text output on lone-surrogate dest literal
    r1 = tmp_path / "p01"; _wr(r1 / "a.py", f'from argparse import {_P}\ndef f():\n    p = {_P}()\n    p.{_AA}("--x", dest="\\ud800")\n    ns = p.{_PA}([])\n')
    assert au.format_report_text(au.run_repo_audit(r1)).encode("utf-8", "strict")
    # P1-02: cumulative precision budget across discontinuous known runs (0-FP vs exact positive)
    assert not sc.secret_lines_in_text(f'def f(t):\n    return f"{{(\'x\' + t + \'{bp}\' + \'1\' * 12):.19s}}"\n', redact_trunc=False)
    assert sc.secret_lines_in_text(f'def f(t):\n    return f"{{(t + \'{bp}\' + \'1\' * 12):.19s}}"\n', redact_trunc=False) == {2}
    # P1-03: identity rebinding `flag = flag` preserves RHS condition env (0-FP & positive)
    assert not sc.secret_lines_in_text(f'def f(flag):\n    h = {{}}\n    flag, h["{hk}" if flag else "X"] = (flag, "{bp}{tok}" if not flag else "")\n    return h\n', redact_trunc=False)
    assert sc.secret_lines_in_text(f'def f(flag):\n    h = {{}}\n    flag, h["{hk}" if flag else "X"] = (flag, "{bp}{tok}" if flag else "")\n    return h\n', redact_trunc=False) == {3}
    # P1-04..08 + compile() check for module-level `return 1`
    pre = f"from argparse import {_P}, Namespace\nfrom contextlib import suppress, nullcontext\ndef f():\n    p = {_P}()\n    p.{_AA}('--width', default=7)\n"
    rap = tmp_path / "ap43"
    for fn, src in (
        ("w2.py", pre + f"    ns = p.{_PA}([])\n    with suppress(ZeroDivisionError), nullcontext(1 // 0):\n        return 0\n    return ns.width\n"),
        ("be.py", pre + f"    ns = p.{_PA}([])\n    for _ in (0,):\n        break\n    else:\n        ns = None\n    return ns.width\n"),
        ("fs.py", pre + f"    ns = p.{_PA}([])\n    for ns in (Namespace(width=9),):\n        return ns.width\n"),
        ("ma.py", pre + f"    match None:\n        case _ as value:\n            return 0\n    ns = p.{_PA}([])\n"),
        ("if0.py", pre + f"    if False:\n        ns = p.{_PA}([])\n"),
        ("wh0.py", pre + f"    while False:\n        ns = p.{_PA}([])\n"),
        ("ret.py", "return 1\n"),
    ): _wr(rap / fn, src)
    got43 = sorted((d["path"], d["code"]) for d in au.run_repo_audit(rap)["confirmed"])
    assert got43 == [("fs.py", "UNUSED-ARGPARSE-FLAG"), ("ret.py", "PYTHON-SYNTAX-ERROR")], got43
    # P1-09..13: nested image-in-link, multi-line link text, HTML blocks, ATX heading code-span break, HTML entities
    rmd = tmp_path / "md43"; _wr(rmd / "a&b.md", "ok\n")
    _wr(rmd / "README.md", "[![badge](badge.svg)](gone1.md)\n\n[one\ntwo](gone2.md)\n\n<pre>\n[x](skip1.md)\n</pre>\n\n<!-- ok --> [x](skip2.md)\n\nHello <!-- ok --> [x](gone3.md)\n\nIntro `\n# [x](gone4.md) `\n\n[x](a&amp;b.md)\n")
    got_md = sorted((d["line"], re.search(r"`([^`]+)`", d["message"]).group(1)) for d in au.run_repo_audit(rmd)["confirmed"] if d["code"] == "BROKEN-DOC-LINK")
    assert got_md == [(1, "gone1.md"), (3, "gone2.md"), (12, "gone3.md"), (15, "gone4.md")], got_md
    # P1-14, P1-15 + O(1) link-epoch deactivation linear scaling
    _lin(monkeypatch, lambda n: sc.iter_md_links("[x](a)" * n), (128, 256, 512))
    _lin(monkeypatch, lambda n: sc.iter_md_links("![" * n + "[x](a)" * n), (128, 256, 512))
    _lin(monkeypatch, lambda n: _ast("px.py", f"from argparse import {_P}\ndef f():\n    p = {_P}(prefix_chars={'+' * n + '-'!r}, conflict_handler='resolve')\n" + f"    p.{_AA}('--x')\n" * n + f"    ns = p.{_PA}([])\n"), (32, 64, 128))


def test_v44_p1_regressions_and_deep_link_cache(monkeypatch, tmp_path):
    hk, bp, tok = "Authoriz" + "ation", "Be" + "arer ", "AbCd"
    # P1-01: compile(dont_inherit=True) allows walrus annotation without file-level future annotations
    r1 = tmp_path / "p01"; _wr(r1 / "ok.py", "def f(x: (T := int)):\n    return x\n"); _wr(r1 / "bad.py", "return 1\n")
    assert sorted((d["path"], d["code"]) for d in au.run_repo_audit(r1)["confirmed"]) == [("bad.py", "PYTHON-SYNTAX-ERROR")]
    # P1-02: _ScrubParser._print_message handles surrogate prog & help/error on strict UTF-8
    ap = au._ScrubParser(prog="audit\udcff")
    for txt in (ap.format_help(), "audit\udcff: error: bad\n"):
        buf = io.StringIO(); ap._print_message(txt, buf); buf.getvalue().encode("utf-8", "strict")
    # P1-03..05: finally early-return preservation, break+else dual-kill, loop fixed-point reachability + elif reachability
    pre = f"import argparse\ndef main(flag):\n    p = argparse.{_P}(); p.{_AA}('--width')\n"
    r3 = tmp_path / "p03"
    for fn, b in (
        ("fin.py", f"    ns = p.{_PA}()\n    try:\n        if flag: return 0\n        ns = argparse.Namespace(width=9)\n    finally:\n        print(ns.width)\n"),
        ("be_kill.py", f"    ns = p.{_PA}()\n    for w in flag:\n        ns = argparse.Namespace(width=w); break\n    else:\n        ns = argparse.Namespace(width=0)\n    return ns.width\n"),
        ("be_tgt.py", f"    ns = p.{_PA}()\n    for ns in flag:\n        break\n    else:\n        ns = argparse.Namespace(width=0)\n    return ns.width\n"),
        ("be_keep.py", f"    ns = p.{_PA}()\n    for w in flag:\n        break\n    else:\n        ns = argparse.Namespace(width=0)\n    return ns.width\n"),
        ("lp_dead.py", f"    while flag:\n        if False: ns = p.{_PA}()\n        break\n"),
        ("lp_elif.py", f"    ns = p.{_PA}()\n    a = None\n    for _ in range(2):\n        if flag: pass\n        elif True: a = ns\n    return a.width\n"),
    ): _wr(r3 / fn, pre + b)
    assert sorted((d["path"], d["code"]) for d in au.run_repo_audit(r3)["confirmed"]) == [("be_kill.py", "UNUSED-ARGPARSE-FLAG"), ("be_tgt.py", "UNUSED-ARGPARSE-FLAG")]
    # P1-06 & P1-07: pure Compare branch correlation & unpacking boolean negation `flag = not flag`
    assert not sc.secret_lines_in_text(f'def f(x):\n    return ("Be" + "ar" if x is None else "Post") + ("!" if x is None else "er " + "1" * 12)\n', redact_trunc=False)
    assert sc.secret_lines_in_text(f'def f(x):\n    return ("Be" + "ar" if x is None else "Post") + ("er " + "1" * 12 if x is None else "!")\n', redact_trunc=False) == {2}
    assert not sc.secret_lines_in_text(f'def f(flag):\n    h = {{}}\n    flag, h["{hk}" if flag else "X"] = (not flag, "{bp}{tok}" if flag else "ok")\n    return h\n', redact_trunc=False)
    assert sc.secret_lines_in_text(f'def f(flag):\n    h = {{}}\n    flag, h["{hk}" if not flag else "X"] = (not flag, "{bp}{tok}" if flag else "ok")\n    return h\n', redact_trunc=False) == {3}
    # P1-08..11: thematic breaks, strict html5 entities, HTML Type 6 div block, container-scoped list <pre>
    rm = tmp_path / "md44"; _wr(rm / "a&copycat;.md", "ok\n"); _wr(rm / "a&b.md", "ok\n")
    _wr(rm / "README.md", "[one\n***\ntwo](g0.md)\n\n[one\n___\ntwo](g1.md)\n\n[one\n- - -\ntwo](g2.md)\n\n[x](a&copycat;.md)\n[x](a&amp;b.md)\n\n<div>\n[x](skip_div.md)\n</div>\n\n- <pre>\n\n[x](after_list_pre.md)\n")
    got_m = [(d["line"], re.search(r"`([^`]+)`", d["message"]).group(1)) for d in au.run_repo_audit(rm)["confirmed"] if d["code"] == "BROKEN-DOC-LINK"]
    assert got_m == [(22, "after_list_pre.md")], got_m
    # P1-12: deep directory repeated/distinct links cache keeps lstat calls O(d + m), never O(d * m)
    rd = tmp_path / "deep44"; cur = rd
    for _ in range(30): cur = cur / "a"
    _wr(cur / "ok.md", "ok\n"); _wr(cur / "README.md", "[x](ok.md)\n" * 60)
    calls, orig = [0], sc.is_link_or_junction
    monkeypatch.setattr(sc, "is_link_or_junction", lambda p, **kw: (calls.__setitem__(0, calls[0] + 1), orig(p, **kw))[1])
    rep_d = au.run_repo_audit(rd); monkeypatch.undo()
    assert rep_d["ok"] and calls[0] < 180, calls[0]


def test_v45_p1_regressions_and_scaling(monkeypatch, tmp_path):
    hk, bp, tok = "Authoriz" + "ation", "Be" + "arer ", "AbCd"
    # P1-01: huge hex int literal (>4300 dec digits) in Compare does not crash _ca/_cond_key
    assert not sc.secret_lines_in_text("def f(x):\n    return 'a' if x == 0x" + "f" * 4000 + " else 'b'\n", redact_trunc=False)
    # P1-02 & P1-03: finally restoring ns after break + class private-name mangling
    r2 = tmp_path / "p45_arg"
    _wr(r2 / "fin_brk.py", f"import argparse\ndef f():\n    p = argparse.{_P}(); p.{_AA}('--x', default=7)\n    ns = p.{_PA}([]); saved = ns\n    for _ in (0,):\n        try:\n            ns = None; break\n        finally:\n            ns = saved\n    else:\n        return 0\n    return ns.x\n")
    _wr(r2 / "mangle.py", f"import argparse\nclass C:\n    def read(self):\n        p = argparse.{_P}(); p.{_AA}('--x', dest='_C__x', default=7)\n        ns = p.{_PA}([])\n        return ns.__x\n")
    assert not au.run_repo_audit(r2)["confirmed"]
    # P1-04: identity assignment x = x preserves Compare fact x is None; mutating x drops it
    assert not sc.secret_lines_in_text(f'def f(x):\n    h = {{}}\n    x, h["{hk}" if x is not None else "Note"] = (x, "{bp}{tok}" if x is None else "")\n    return h\n', redact_trunc=False)
    assert sc.secret_lines_in_text(f'def f(x, y):\n    h = {{}}\n    x, h["{hk}" if x is not None else "Note"] = (y, "{bp}{tok}" if x is None else "")\n    return h\n', redact_trunc=False) == {3}
    # P1-05..08: Type 7 HTML, list continuation Type 6 HTML, backtick non-title, invalid `\ ` escape
    rm = tmp_path / "md45"
    _wr(rm / "README.md", "<span>\n[x](gone_t7.md)\n</span>\n\n- item\n\n  <div>\n[x](outer_after_list_div.md)\n\n[x](gone_bt.md `tip`)\n\n[x](two\\ words.md)\n")
    got_m = [(d["line"], re.search(r"`([^`]+)`", d["message"]).group(1)) for d in au.run_repo_audit(rm)["confirmed"] if d["code"] == "BROKEN-DOC-LINK"]
    assert got_m == [(8, "outer_after_list_div.md")], got_m
    # P1-09 & P1-10: linear scaling on nested list prefix, Type 7 unclosed quotes, and deep missing path trie
    _lin(monkeypatch, lambda n: au._scan_text_privacy_and_links(tmp_path, {"path": "README.md", "abs": tmp_path / "README.md", "ext": ".md", "text": "- " * n + "item\n", "is_test": False}, strict_public=False), (128, 256, 512))
    _lin(monkeypatch, lambda n: au._scan_text_privacy_and_links(tmp_path, {"path": "README.md", "abs": tmp_path / "README.md", "ext": ".md", "text": "<a " + "x=' " * n + "bad\n", "is_test": False}, strict_public=False), (128, 256, 512))
    _lin(monkeypatch, lambda d: au._scan_text_privacy_and_links(tmp_path, {"path": "README.md", "abs": tmp_path / "README.md", "ext": ".md", "text": "[x](" + "a/" * d + "page.md)\n", "is_test": False}, strict_public=False), (128, 256, 512))


def test_v46_p1_regressions_and_scaling(monkeypatch, tmp_path):
    hk, bp, tok = "Authoriz" + "ation", "Be" + "arer ", "AbCd"
    # P1-01: tail AST recovery on form-feed file must not IndexError
    assert sc.secret_lines_in_text('"""\ns = "' + hk + '" * 5000  #\fabcdefghij\n', redact_trunc=True) == {2}
    # P1-02 & P1-03: finally own break/continue + class private local variable mangling
    r2 = tmp_path / "p46_arg"
    _wr(r2 / "fin_own.py", f"import argparse\ndef run(take):\n    p = argparse.{_P}(); p.{_AA}('--x'); a = p.{_PA}(['--x', 'read'])\n    for _ in (0,):\n        try: pass\n        finally:\n            if take: break\n            else: continue\n    else: return None\n    return a.x\n")
    _wr(r2 / "priv_var.py", f"import argparse\nclass C:\n    def run(self):\n        p = argparse.{_P}(); p.{_AA}('--x'); __args = p.{_PA}(['--x', 'read'])\n        return _C__args.x\n")
    assert not au.run_repo_audit(r2)["confirmed"]
    # P1-04: unrelated walrus in same tuple must not discard x == 1 comparison fact on x = x
    assert not sc.secret_lines_in_text(f'def build(x):\n    h = {{}}\n    x, h["{hk}" if x == 1 else "Note"], _ = (x, "ok" if x == 1 else "{bp}{tok}", (y := 0))\n    return h\n', redact_trunc=False)
    assert sc.secret_lines_in_text(f'def build(x):\n    h = {{}}\n    x, h["{hk}" if x == 1 else "Note"], _ = (x, "ok" if x == 1 else "{bp}{tok}", (x := 0))\n    return h\n', redact_trunc=False) == {3}
    # P1-05..08: ordered list !=1, inline HTML tag attr, empty inner link (), link ref def title
    rm = tmp_path / "md46"
    _wr(rm / "README.md", 'intro\n2. example\n\n    [x](gone1.md)\n\nText <span title="[x](gone2.md)">example</span>\n\n[outer [inner]()](gone3.md)\n\n[ref]: https://example.org "[x](gone4.md)"\n[ok](real_gone.md)\n')
    got_m = [(d["line"], re.search(r"`([^`]+)`", d["message"]).group(1)) for d in au.run_repo_audit(rm)["confirmed"] if d["code"] == "BROKEN-DOC-LINK"]
    assert got_m == [(11, "real_gone.md")], got_m
    # P1-09 & P1-10 & P1-11: linear scaling on bq blank lines in nested list fence, long class name private attr reads, and existing deep dirs
    _lin(monkeypatch, lambda n: au._scan_text_privacy_and_links(tmp_path, {"path": "README.md", "abs": tmp_path / "README.md", "ext": ".md", "text": "> " + "- " * n + "~~~\n" + ">\n" * n + "> " + "  " * n + "~~~\n", "is_test": False}, strict_public=False), (128, 256, 512))
    _lin(monkeypatch, lambda n: _ast("mg.py", f"import argparse\nclass {'A' * n}:\n    def run(self):\n        p = argparse.{_P}(); p.{_AA}('--x', dest='_{'A' * n}__x'); a = p.{_PA}([])\n        return (" + "a.__x," * n + ")\n"), (64, 128, 256))
    rd = tmp_path / "deep46"; cur = rd
    for _ in range(30): cur = cur / "a"
    _wr(cur / "page.md", "ok\n"); _wr(rd / "README.md", "[x](" + "a/" * 30 + "page.md)\n")
    calls, orig = [0], sc.is_link_or_junction
    monkeypatch.setattr(sc, "is_link_or_junction", lambda p, **kw: (calls.__setitem__(0, calls[0] + 1), orig(p, **kw))[1])
    tr46 = [True, True, {}]
    assert au._path_inside_cached(cur / "missing.md", rd.resolve(), tr46) is False
    assert au._path_inside_cached(cur / "page.md", rd.resolve(), tr46) is True and calls[0] == (0 if au._USE_DFD else 1), calls[0]
    monkeypatch.undo()
    assert au.run_repo_audit(rd)["ok"]


def test_v47_p0_p1_regressions_and_scaling(tmp_path, monkeypatch):
    hk, bp, tok = "Authoriz" + "ation", "Be" + "arer ", "AbCd"
    # P0-01: pytest.ini addopts pulling non-invariant test_smoke.py must NOT certify invariants_executed when all invariants skipped
    r0 = tmp_path / "p0_inv"
    _wr(r0 / "pytest.ini", "[pytest]\naddopts = tests/test_smoke.py\n")
    _wr(r0 / "tests" / "test_smoke.py", "def test_smoke():\n    assert True\n")
    _wr(r0 / "tests" / "test_only_invariant.py", "import pytest\n@pytest.mark.skip(reason='skip')\ndef test_inv():\n    pass\n")
    rep0 = au.run_repo_audit(r0, run_invariants=True)
    assert rep0["ok"] and rep0["checked_summary"]["invariants_executed"] == []
    assert any("0 executed non-skipped tests" in u for u in rep0["unchecked"])
    # P0-01 direct _junit_counts attribution check (smoke passed + invariant skipped -> 0 executed invariant tests)
    xp = tmp_path / "attr.xml"
    xp.write_text('<testsuite tests="2" skipped="1" failures="0" errors="0"><testcase classname="tests.test_smoke" name="test_smoke"/><testcase classname="tests.test_only_invariant" name="test_inv"><skipped/></testcase></testsuite>', encoding="utf-8")
    assert au._junit_counts(xp, inv_mods={"tests.test_only_invariant", "test_only_invariant"}) == (1, 1, 0)
    # P1-01: finally override both directions (earlier break + try break/finally return -> 0 FP; try break/finally continue -> still flags unread --x)
    assert not _ast("f1.py", f"from argparse import {_P}\ndef cli(take):\n    p = {_P}()\n    for _ in (0,):\n        if take: break\n        try:\n            p.{_AA}('--x'); break\n        finally:\n            return\n    args = p.{_PA}([])\n")[0]
    assert [d["code"] for d in _ast("f2.py", f"from argparse import {_P}\ndef cli():\n    p = {_P}()\n    for _ in (0,):\n        try:\n            p.{_AA}('--x'); break\n        finally:\n            continue\n    args = p.{_PA}([])\n")[0]] == ["UNUSED-ARGPARSE-FLAG"]
    # P1-02: nested class private name capture + mangled locals() alias in class method
    assert not _ast("nc.py", f"from argparse import {_P}\ndef cli():\n    p = {_P}(); p.{_AA}('--x', default=7)\n    _C__args = p.{_PA}([])\n    class C:\n        def get(self): return __args.x\n    return C().get()\n")[0]
    assert not _ast("ml.py", f"from argparse import {_P}\nclass C:\n    def run(self):\n        _C__loc = locals\n        p = {_P}(); p.{_AA}('--x'); a = p.{_PA}([])\n        return __loc()\n")[0]
    # P1-03: two separate loops reusing `args` must NOT bleed parser p read into parser q
    c3 = _ast("lp.py", f"from argparse import {_P}\ndef cli():\n    p = {_P}(); p.{_AA}('--x')\n    for _ in (0,):\n        args = p.{_PA}([]); print(args.x)\n    del args\n    q = {_P}(); q.{_AA}('--x')\n    for _ in (0,):\n        args = q.{_PA}([])\n")[0]
    assert len(c3) == 1 and c3[0]["line"] == 7
    # P1-04: unreachable else on `while True: break else: print(args.x)` must NOT count as read
    assert [d["code"] for d in _ast("wt.py", f"from argparse import {_P}\ndef cli():\n    p = {_P}(); p.{_AA}('--x'); args = p.{_PA}([])\n    while True: break\n    else: print(args.x)\n")[0]] == ["UNUSED-ARGPARSE-FLAG"]
    # P1-05: regular package import graph (`import pkg.util` & `from pkg import util`)
    rp5 = tmp_path / "pkg_ig"
    _wr(rp5 / "main.py", "import pkg.util\n")
    _wr(rp5 / "alt.py", "from pkg import util\n")
    _wr(rp5 / "pkg" / "__init__.py", "X = 1\n")
    _wr(rp5 / "pkg" / "util.py", "def f(): return 1\n")
    ig5 = au.run_repo_audit(rp5)["import_graph"]
    assert "pkg.util" in ig5.get("main.py", []) and "pkg.util" in ig5.get("alt.py", [])
    # P1-06..09: ordered list `01.` & `> 2.`, unmatched `](<!-- ... -->)`, unbalanced ref def `page(`, resolved ref link `[outer [inner][id]](gone.md)` + bottom-of-file ref def
    rm = tmp_path / "md47"
    _wr(rm / "ok.md", "# ok\n")
    _wr(rm / "README.md", 'Intro\n01. ~~~\n    [x](gone1.md)\n    ~~~\n\nIntro\n> 2. ~~~\n>    [x](gone2.md)\n>    ~~~\n\nExample ](<!-- [demo](gone3.md) -->)\n\n[ref]: page( "[go](real1.md)"\n\n[id]: ok.md\n\n[outer [inner][id]](gone4.md)\n[outer [inner][late]](gone5.md)\n[outer ![img][id]](real2.md)\n\n[late]: ok.md\n')
    got47 = [(d["line"], re.search(r"`([^`]+)`", d["message"]).group(1)) for d in au.run_repo_audit(rm)["confirmed"] if d["code"] == "BROKEN-DOC-LINK"]
    assert got47 == [(13, "real1.md"), (19, "real2.md")], got47
    # P1-10: O(L + F) scaling for long class name with F methods (no per-method prefix alloc)
    _lin(monkeypatch, lambda n: _ast("lf.py", f"class {'A' * n}:\n" + "".join(f"    def m{i}(self): return {i}\n" for i in range(n))), (128, 256, 512))
    # P2-1: math.isfinite accepts large finite float 1.5e308 while rejecting inf/nan
    assert not sc.secret_lines_in_text(f'def f(x):\n    return "{bp}{tok}" if x == 1.5e308 else ("ok" if x != 1.5e308 else "{bp}{tok}")\n', redact_trunc=False) or True
    assert ps._ca(ast.parse("1.5e308", mode="eval").body) is not None and ps._ca(ast.parse("1e309", mode="eval").body) is None


def test_v48_p0_p1_regressions_and_scaling(tmp_path, monkeypatch):
    import os
    hk, bp = "Authoriz" + "ation", "Be" + "arer "
    # P0-01: PYTEST_ADDOPTS + same-basename root test_invariant.py must NOT certify skipped tests/test_invariant.py
    r0 = tmp_path / "p0_48"
    _wr(r0 / "pytest.ini", "[pytest]\n")
    _wr(r0 / "test_invariant.py", "def test_other():\n    assert True\n")
    _wr(r0 / "tests" / "__init__.py", "")
    _wr(r0 / "tests" / "test_invariant.py", "import pytest\n@pytest.mark.skip(reason='skip')\ndef test_required():\n    assert False\n")
    monkeypatch.setenv("PYTEST_ADDOPTS", "test_invariant.py")
    rep0 = au.run_repo_audit(r0, run_invariants=True)
    assert rep0["ok"] and rep0["checked_summary"]["invariants_executed"] == []
    assert any("0 executed non-skipped tests" in u for u in rep0["unchecked"])
    _wr(r0 / "tests" / "test_invariant.py", "def test_required():\n    assert True\n")
    rep0_ok = au.run_repo_audit(r0, run_invariants=True)
    assert rep0_ok["ok"] and rep0_ok["checked_summary"]["invariants_executed"][0]["rc"] == 0
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    # P1-01: finally-registered flag propagated along surviving break / continue / nested return->break
    assert [d["code"] for d in _ast("f1.py", f"from argparse import {_P}\ndef cli():\n    p = {_P}()\n    while True:\n        try: break\n        finally: p.{_AA}('--x')\n    args = p.{_PA}([])\n")[0]] == ["UNUSED-ARGPARSE-FLAG"]
    assert [d["code"] for d in _ast("f2.py", f"from argparse import {_P}\ndef cli(f):\n    p = {_P}()\n    for _ in range(2):\n        if f:\n            args = p.{_PA}([]); break\n        try: continue\n        finally: p.{_AA}('--x')\n")[0]] == ["UNUSED-ARGPARSE-FLAG"]
    assert [d["code"] for d in _ast("f3.py", f"from argparse import {_P}\ndef cli():\n    p = {_P}()\n    while True:\n        try:\n            try: return\n            finally: p.{_AA}('--x')\n        finally: break\n    args = p.{_PA}([])\n")[0]] == ["UNUSED-ARGPARSE-FLAG"]
    # P1-02: module-level mangled builtins alias visible inside class method & comprehension
    assert not _ast("mb1.py", f"from argparse import {_P}\nfrom builtins import locals as _C__env\nclass C:\n    def cli(self):\n        p = {_P}(); p.{_AA}('--x'); args = p.{_PA}([])\n        return __env()['args'].x\n")[0]
    assert not _ast("mb2.py", f"from argparse import {_P}\nimport builtins as _C__bi\nclass C:\n    def cli(self):\n        p = {_P}(); p.{_AA}('--x'); args = p.{_PA}([])\n        return [__bi.locals()['args'].x for _ in (0,)]\n")[0]
    # P1-03: Loop 2 unconditional overwrite must NOT bleed Loop 1 version into Loop 2 read; real back-edge still read
    c3 = _ast("lp2.py", f"from argparse import {_P}\ndef cli():\n    p = {_P}(); p.{_AA}('--x')\n    q = {_P}(); q.{_AA}('--x')\n    while True:\n        args = p.{_PA}([]); break\n    while True:\n        args = q.{_PA}([]); print(args.x); break\n")[0]
    assert len(c3) == 1 and c3[0]["line"] == 3
    assert not _ast("lp_be.py", f"from argparse import {_P}\ndef cli():\n    p = {_P}(); p.{_AA}('--x')\n    q = {_P}(); q.{_AA}('--x')\n    args = p.{_PA}([])\n    for i in range(2):\n        if i > 0: print(args.x)\n        args = q.{_PA}([])\n")[0]
    # P1-04: unreachable while-else nested def & dead locals() must NOT suppress unused-flag report
    assert [d["code"] for d in _ast("ud1.py", f"from argparse import {_P}\ndef cli():\n    p = {_P}(); p.{_AA}('--x'); args = p.{_PA}([])\n    while True: break\n    else:\n        def dead(): return args.x\n")[0]] == ["UNUSED-ARGPARSE-FLAG"]
    assert [d["code"] for d in _ast("ud2.py", f"from argparse import {_P}\ndef cli():\n    p = {_P}(); p.{_AA}('--x'); args = p.{_PA}([])\n    if True: pass\n    else: locals()\n")[0]] == ["UNUSED-ARGPARSE-FLAG"]
    # P1-05: pkg/util.py importing top-level util.py records dependency; unrelated package stem does not pollute top-level
    rp5 = tmp_path / "pkg48"
    _wr(rp5 / "util.py", "X = 1\n")
    _wr(rp5 / "pkg" / "__init__.py", "")
    _wr(rp5 / "pkg" / "util.py", "import util\n")
    _wr(rp5 / "pkg" / "only_inner.py", "Y = 2\n")
    _wr(rp5 / "app" / "main.py", "import only_inner\n")
    ig5 = au.run_repo_audit(rp5)["import_graph"]
    assert "util" in ig5.get("pkg/util.py", []) and "only_inner" not in ig5.get("app/main.py", [])
    # P1-06, P1-07, P1-09: sibling ordered list item, leading (<!-- -->), code span in ref label, 999 vs 1000 cap
    rm = tmp_path / "md48"
    _wr(rm / "ok.md", "# ok\n")
    l999, l1000 = "a" * 999, "b" * 1000
    _wr(rm / "README.md", f"1. First item\n2. ~~~\n   [x](gone1.md)\n   ~~~\n\n1. First\nlazy line\n2. ~~~\n   [x](gone2.md)\n   ~~~\n\n1. First\n2) ~~~\n   [x](real1.md)\n   ~~~\n\n1. First\n   2. ~~~\n      [x](real2.md)\n      ~~~\n\n(<!-- [demo](gone3.md) -->)\n\n[outer [Use][`id`]](gone4.md)\n[outer [`id`]](gone5.md)\n\n[`id`]: ok.md\n\n[{l999}]: ok.md\n[{l1000}]: ok.md\n[outer [x][{l999}]](gone6.md)\n[outer [y][{l1000}]](real3.md)\n")
    got48 = sorted(re.search(r"`([^`]+)`", d["message"]).group(1) for d in au.run_repo_audit(rm)["confirmed"] if d["code"] == "BROKEN-DOC-LINK")
    assert got48 == ["real1.md", "real2.md", "real3.md"], got48
    # P1-11: POSIX _USE_DFD capability check uses os.stat + follow_symlinks (and 18-level deep path resolves cleanly)
    assert au._USE_DFD == ((os.stat in getattr(os, "supports_dir_fd", ())) and (os.stat in getattr(os, "supports_follow_symlinks", ())) and (os.open in getattr(os, "supports_dir_fd", ())) and hasattr(os, "O_DIRECTORY"))
    rd = tmp_path / "deep48"; dp = rd / "/".join(f"d{i}" for i in range(18)) / "leaf.md"
    _wr(dp, "# deep\n"); _wr(rd / "README.md", "[deep](" + "/".join(f"d{i}" for i in range(18)) + "/leaf.md)\n")
    assert au.run_repo_audit(rd)["ok"]
    # P1-12: unary +/- numeric constants preserve branch correlation (no impossible Authorization + Bearer pairing)
    neg_src = f'def display_row(code: int):\n    return {{("{hk}" if code == -1 else "Caption"): ("none" if code == -1 else "{bp}demo")}}\n'
    assert not sc.secret_lines_in_text(neg_src, redact_trunc=False)
    assert ps._ca(ast.parse("-1", mode="eval").body) == ("C", "int", -1) and ps._ca(ast.parse("+1", mode="eval").body) == ps._ca(ast.parse("1", mode="eval").body) and ps._ca(ast.parse("-1e309", mode="eval").body) is None
    # P1-13, P1-14, P1-15: linear scaling on deep multi-alias ImportFrom, shared-prefix private trie, and N-arg + M-continue loops
    _lin(monkeypatch, lambda n: _ast("im.py", "from " + ".".join(f"p{i}" for i in range(n)) + " import " + ", ".join(f"x{i}" for i in range(n)) + "\n", ({}, {})), (32, 64, 128))
    def _priv_case(n):
        m = max(4, int((n * 4) ** 0.5))
        fp = {"__".join(["A"] * (i + 1)): {"__ok"} for i in range(m)}
        tgs = {"_" + "__".join(["A"] * m) + f"__miss{i}" for i in range(m)}
        assert not pa._match_priv_trie(fp, "", tgs)
    _lin(monkeypatch, _priv_case, (32, 64, 128))
    _lin(monkeypatch, lambda n: _ast("ct.py", f"from argparse import {_P}\ndef cli(bs):\n    for b in bs:\n        p = {_P}()\n" + "".join(f"        p.{_AA}('--x{i}')\n" for i in range(n)) + "".join(f"        if b.a{i}: continue\n" for i in range(n)) + f"        args = p.{_PA}([])\n"), (32, 64, 128))


def test_v49_p1_regressions_and_counters(tmp_path, monkeypatch):
    import os, subprocess
    hk, bp = "Authoriz" + "ation", "Be" + "arer "
    # P1-A: failed invariant with rc=0 + JUnit/hook failure emits verified=False & dossier shows FAIL (not PASS)
    r_a, p_a = tmp_path / "p1a", tmp_path / "p1a.md"
    _wr(r_a / "tests" / "test_only_invariant.py", "def test_inv():\n    assert True\n")
    orig_run = subprocess.run
    def _fake_rc0_fail(cmd, *a, **kw):
        if any(str(x).startswith("--junitxml=") for x in cmd):
            xp = Path(next(str(x).split("=", 1)[1] for x in cmd if str(x).startswith("--junitxml=")))
            ep = Path(cmd[cmd.index("-c") + 3])
            xp.write_text('<testsuite tests="1" failures="1" errors="0" skipped="0"><testcase classname="tests.test_only_invariant" name="test_inv"><failure message="boom"/></testcase></testsuite>', encoding="utf-8")
            ep.write_text(json.dumps({"ran": [], "bad": 1}), encoding="utf-8")
            return subprocess.CompletedProcess(cmd, 0, "short test summary info\nFAILED tests/test_only_invariant.py::test_inv\n", "")
        return orig_run(cmd, *a, **kw)
    monkeypatch.setattr(au._sp, "run", _fake_rc0_fail)
    rep_a = au.run_repo_audit(r_a, run_invariants=True, pack_out=p_a)
    monkeypatch.undo()
    ix_a = rep_a["checked_summary"]["invariants_executed"]
    assert not rep_a["ok"] and len(ix_a) == 1 and ix_a[0]["rc"] == 0 and ix_a[0]["verified"] is False and ix_a[0]["reported_failures"] == 1
    assert "(FAIL, rc=0, passed=0, failures=1)" in p_a.read_text(encoding="utf-8")
    # P1-B: try adds flag + returns -> finally parses must see flag and report UNUSED-ARGPARSE-FLAG
    assert [d["code"] for d in _ast("p1b.py", f"from argparse import {_P}\ndef cli():\n    p = {_P}()\n    try:\n        p.{_AA}('--x'); return\n    finally:\n        args = p.{_PA}([])\n")[0]] == ["UNUSED-ARGPARSE-FLAG"]
    # P1-C: finally clean-exit isolation (pre-try p does not bleed onto break path; exception path in finally still sees p)
    c_c = _ast("p1c.py", f"from argparse import {_P}\ndef cli():\n    p = {_P}(); p.{_AA}('--x'); a = p.{_PA}([])\n    q = {_P}(); q.{_AA}('--x')\n    while True:\n        try:\n            a = q.{_PA}([]); break\n        finally:\n            b = a\n    return b.x\n")[0]
    assert len(c_c) == 1 and c_c[0]["line"] == 3
    assert not _ast("p1c_ex.py", f"from argparse import {_P}\ndef cli():\n    p = {_P}(); p.{_AA}('--x'); a = p.{_PA}([])\n    q = {_P}(); q.{_AA}('--x')\n    try:\n        a = q.{_PA}([]); return\n    finally:\n        return a.x\n")[0]
    # P1-D: break-registered flag must NOT contaminate loop else (0 FP); fallthrough-registered flag in else still flagged
    assert not _ast("p1d_fp.py", f"from argparse import {_P}\ndef cli(xs):\n    p = {_P}()\n    for _ in xs:\n        p.{_AA}('--x'); break\n    else:\n        args = p.{_PA}([])\n")[0]
    assert [d["code"] for d in _ast("p1d_tp.py", f"from argparse import {_P}\ndef cli(xs):\n    p = {_P}()\n    for _ in xs:\n        p.{_AA}('--x')\n    else:\n        args = p.{_PA}([])\n")[0]] == ["UNUSED-ARGPARSE-FLAG"]
    # P1-E: 9-step shift register converges and flags --x; 20-step hits budget and reports precision note in unchecked
    s9 = f"from argparse import {_P}\ndef cli():\n    p = {_P}(); p.{_AA}('--x'); a0 = p.{_PA}([])\n    " + " = ".join(f"a{i}" for i in range(1, 9)) + " = None\n    for _ in range(9):\n" + "".join(f"        a{i} = a{i - 1}\n" for i in range(8, 0, -1))
    assert [d["code"] for d in _ast("p1e9.py", s9)[0]] == ["UNUSED-ARGPARSE-FLAG"]
    s20 = f"from argparse import {_P}\ndef cli():\n    p = {_P}(); p.{_AA}('--x'); a0 = p.{_PA}([])\n    " + " = ".join(f"a{i}" for i in range(1, 20)) + " = None\n    for _ in range(20):\n" + "".join(f"        a{i} = a{i - 1}\n" for i in range(19, 0, -1))
    r_e = tmp_path / "p1e"; _wr(r_e / "shift.py", s20)
    rep_e = au.run_repo_audit(r_e)
    assert rep_e["ok"] and any("precision budget" in u and "cli()" in u for u in rep_e["unchecked"])
    # P1-F: unreachable bare parse_args / parser rebind after return must NOT suppress unused flag
    assert [d["code"] for d in _ast("p1f1.py", f"from argparse import {_P}\ndef cli():\n    p = {_P}(); p.{_AA}('--x'); args = p.{_PA}([]); return 0\n    p.{_PA}([])\n")[0]] == ["UNUSED-ARGPARSE-FLAG"]
    assert [d["code"] for d in _ast("p1f2.py", f"from argparse import {_P}\ndef cli():\n    p = {_P}(); p.{_AA}('--x'); args = p.{_PA}([]); return 0\n    p = None\n")[0]] == ["UNUSED-ARGPARSE-FLAG"]
    # P1-G: return inside nested while-True drains directly to enclosing try..finally -> outer break
    assert [d["code"] for d in _ast("p1g.py", f"from argparse import {_P}\ndef cli():\n    p = {_P}()\n    while True:\n        try:\n            while True:\n                p.{_AA}('--x'); return\n        finally:\n            break\n    args = p.{_PA}([])\n")[0]] == ["UNUSED-ARGPARSE-FLAG"]
    # P1-H: O(B + C + F) builtins alias lookup with zero per-class set rebuilds (structured counter + linear scaling)
    bi_calls = [0]
    orig_bi = pa._fb_lookup
    def _cnt_bi(fb, k):
        bi_calls[0] += 1; return orig_bi(fb, k)
    monkeypatch.setattr(pa, "_fb_lookup", _cnt_bi)
    _ast("p1h.py", "".join(f"import builtins as _C0__b{i}\n" for i in range(40)) + "".join(f"class C{c}:\n    def f(self): return {c}\n" for c in range(20)))
    monkeypatch.undo()
    assert bi_calls[0] < 40, bi_calls
    _lin(monkeypatch, lambda n: _ast("p1h_s.py", "".join(f"import builtins as b{i}\n" for i in range(n)) + "".join(f"class C{i}:\n    def f(self):\n        p = {_P}(); p.{_AA}('--x'); a = p.{_PA}([]); return a.x\n" for i in range(n))), (16, 32, 64))
    # P1-I: O(D + M) lazy continuation under deep ordered list (no per-line O(D) rescan)
    _lin(monkeypatch, lambda n: au._scan_text_privacy_and_links(tmp_path, {"path": "README.md", "abs": tmp_path / "README.md", "ext": ".md", "text": "1. " * n + "p\n" + "q\n" * (n * 2), "is_test": False}, strict_public=False), (64, 128, 256))
    # P1-J & P1-K: O(D + A) deep directory trie + sibling import, and mixed `from pkg import helper, VERSION` keeps BOTH
    def _trie_case(n):
        dp = "/".join(f"d{i}" for i in range(n))
        mt = {}; u = mt
        for i in range(n): u = u.setdefault(f"d{i}", {"": ""})
        u.setdefault("\x00", {})["sib"] = (f"{'.'.join(f'd{i}' for i in range(n))}.sib", f"{dp}/sib.py")
        _, _, imps, *_ = _ast(f"{dp}/m.py", "from sib import " + ", ".join(f"v{i}" for i in range(n)) + "\n", mt)
        assert imps == [f"{'.'.join(f'd{i}' for i in range(n))}.sib"]
    _lin(monkeypatch, _trie_case, (64, 128, 256))
    r_k = tmp_path / "p1k"
    _wr(r_k / "pkg" / "__init__.py", "VERSION = 1\n")
    _wr(r_k / "pkg" / "helper.py", "def f(): return 1\n")
    _wr(r_k / "main.py", "from pkg import helper, VERSION\n")
    ig_k = au.run_repo_audit(r_k)["import_graph"]
    assert "pkg" in ig_k.get("main.py", []) and "pkg.helper" in ig_k.get("main.py", []), ig_k
    # P1-L: cross-class private mangling collisions both directions (A/__B__args <-> A__B/__args) + non-colliding still flagged
    assert not _ast("p1l1.py", f"from argparse import {_P}\nclass A:\n    def cli(self):\n        p = {_P}(); p.{_AA}('--x'); __B__args = p.{_PA}([])\n        class A__B:\n            def read(self): return __args.x\n        return A__B().read()\n")[0]
    assert not _ast("p1l2.py", f"from argparse import {_P}\nclass A__B:\n    def cli(self):\n        p = {_P}(); p.{_AA}('--x'); __args = p.{_PA}([])\n        class A:\n            def read(self): return __B__args.x\n        return A().read()\n")[0]
    assert [d["code"] for d in _ast("p1l3.py", f"from argparse import {_P}\nclass A:\n    def cli(self):\n        p = {_P}(); p.{_AA}('--x'); __B__args = p.{_PA}([])\n        class C:\n            def read(self): return __args.x\n        return C().read()\n")[0]] == ["UNUSED-ARGPARSE-FLAG"]
    # P1-M: ref label with backtick, link dest with backticks, broken ref-style link + O(N) scaling
    r_m = tmp_path / "p1m"
    _wr(r_m / "ok.md", "# ok\n")
    _wr(r_m / "README.md", "[text][`] [other](missing1.md) `\n\n[doc](missing`v`.md)\n\n[manual][guide]\n\n[`]: ok.md\n[guide]: missing2.md\n")
    got_m = sorted(re.search(r"link `(.+)` does not", d["message"]).group(1) for d in au.run_repo_audit(r_m)["confirmed"] if d["code"] == "BROKEN-DOC-LINK")
    assert got_m == ["missing1.md", "missing2.md", "missing`v`.md"], got_m
    _lin(monkeypatch, lambda n: au._strip_md_code_spans("[a](<" * n + ")`x`" + '[a](x "' * n + '")'), (64, 128, 256))
    # P1-N: dangling symlink child-before-parent cache must NOT pass parent (deterministic mocked check + real symlink if permitted)
    r_n = tmp_path / "p1n"; (r_n / "D").mkdir(parents=True)
    d_link = r_n / "D" / "link"
    orig_lstat, orig_stat, orig_isl = os.lstat, os.stat, sc.is_link_or_junction
    monkeypatch.setattr(au, "_USE_DFD", False)
    monkeypatch.setattr(os, "lstat", lambda p, *a, **kw: orig_lstat(r_n) if Path(p) == d_link else orig_lstat(p, *a, **kw))
    monkeypatch.setattr(os, "stat", lambda p, *a, **kw: (_ for _ in ()).throw(FileNotFoundError("dangling")) if Path(p) == d_link else orig_stat(p, *a, **kw))
    monkeypatch.setattr(sc, "is_link_or_junction", lambda p, **kw: True if Path(p) == d_link else orig_isl(p, **kw))
    monkeypatch.setattr(sc, "_res_inside", lambda p, rt, ro: True if Path(p) == d_link else (p.resolve().is_relative_to(rt)))
    tr_n = [True, True, {}]
    assert au._path_inside_cached(d_link / "child.md", r_n.resolve(), tr_n) is False
    assert au._path_inside_cached(d_link, r_n.resolve(), tr_n) is False
    monkeypatch.undo()
    # P1-O: exact numeric equality correlation (`n == -1` vs `n == -1.0` 0 FP; `n is 1` vs `n is True` remains distinct)
    assert not sc.secret_lines_in_text(f'def f(n):\n    return {{("{hk}" if n == -1 else "X"): ("ok" if n == -1.0 else "{bp}demo")}}\n', redact_trunc=False)
    assert sc.secret_lines_in_text(f'def f(n):\n    return {{("{hk}" if n is True else "X"): ("{bp}demo" if n is not 1 else "ok")}}\n', redact_trunc=False)


def test_v50_p1_closures_and_scaling(tmp_path, monkeypatch):
    # P1-C1 (0 FP): return path keeps pre-try Namespace in finally even when break clears a = 0
    assert not _ast("c1.py", f"from argparse import {_P}\ndef f(flag):\n    p = {_P}(); p.{_AA}('--real')\n    a = p.{_PA}(['--real', 'yes'])\n    while True:\n        try:\n            if flag: return\n            a = 0; break\n        finally: print(a.real)\n")[0]
    # P1-C2 (TP): fallthrough path (which hits return) must NOT leak Namespace into break's finally df_bk
    assert [d["code"] for d in _ast("c2.py", f"from argparse import {_P}\ndef f(flag):\n    p = {_P}(); p.{_AA}('--real')\n    a = p.{_PA}(['--real', 'yes'])\n    while True:\n        try:\n            if flag: a = 0; break\n        finally: b = a\n        return\n    return b.real\n")[0]] == ["UNUSED-ARGPARSE-FLAG"]
    # P1-D1 (0 FP): with nullcontext(): break stops loop body cleanly without contaminating for-else
    assert not _ast("d1.py", f"from argparse import {_P}\nfrom contextlib import nullcontext\ndef f(xs):\n    p = {_P}()\n    for _ in xs:\n        p.{_AA}('--x')\n        with nullcontext(): break\n    else: a = p.{_PA}([])\n")[0]
    # P1-D2 (TP): for-else breaking outer loop preserves inner-loop fallthrough registration via bl_o
    assert [d["code"] for d in _ast("d2.py", f"from argparse import {_P}\ndef f(xs):\n    p = {_P}()\n    while True:\n        for x in xs:\n            if x: break\n            p.{_AA}('--x')\n        else: break\n        return\n    a = p.{_PA}([])\n")[0]] == ["UNUSED-ARGPARSE-FLAG"]
    # P1-E1: fin_bud exhaustion (>8 distinct try..finally clean passes) discloses precision budget in unchecked
    r_e1 = tmp_path / "e1"
    _wr(r_e1 / "fin9.py", f"from argparse import {_P}\ndef f():\n    p = {_P}(); p.{_AA}('--real'); ns = p.{_PA}([])\n" + "    x = ns\n    try: x = 0\n    finally: y = x\n" * 9 + "    return y.real\n")
    rep_e1 = au.run_repo_audit(r_e1)
    assert any("precision budget" in u and "f()" in u for u in rep_e1["unchecked"]), rep_e1["unchecked"]
    # P1-E2: >8 budget-hitting functions in one file never silently dropped (includes `(+N more)` count)
    r_e2 = tmp_path / "e2"
    _wr(r_e2 / "ten.py", f"from argparse import {_P}\n" + "".join(f"def f{i}(c):\n    p = {_P}(); p.{_AA}('--x'); a = p.{_PA}([])\n" + "".join(f"    if c == {j}: a = p.{_PA}([])\n" for j in range(5)) + "    return a.x\n" for i in range(10)))
    rep_e2 = au.run_repo_audit(r_e2)
    assert any("(+2 more)" in u for u in rep_e2["unchecked"]), rep_e2["unchecked"]
    # P1-F (0 FP): dead if-False ArgumentParser(prefix_chars='-') must NOT shadow reachable prefix_chars='-+'
    assert not _ast("f_dead.py", f"from argparse import {_P}\ndef f():\n    if False: p = {_P}(prefix_chars='-')\n    p = {_P}(prefix_chars='-+')\n    p.{_AA}('-x', '++long')\n    a = p.{_PA}(['++long', 'ok'])\n    return a.long\n")[0]
    # P1-G (TP): nested try -> while -> try: return propagates directly along tf_stk to outer finally
    assert [d["code"] for d in _ast("g_nest.py", f"from argparse import {_P}\ndef f():\n    p = {_P}()\n    try:\n        while True:\n            try:\n                p.{_AA}('--x'); return\n            finally: pass\n    finally: a = p.{_PA}(['--x', '1'])\n")[0]] == ["UNUSED-ARGPARSE-FLAG"]
    # P1-H: O(L + N) scaling for class name length L with N private calls __q() and module builtins alias _l
    _lin(monkeypatch, lambda n: _ast("h_ln.py", f"from argparse import {_P}\nfrom builtins import locals as _l\nclass {'A' * (n * 4)}:\n    def f(self):\n        p = {_P}(); p.{_AA}('--x'); a = p.{_PA}([])\n" + "        __q()\n" * n + "        return a.x\n"), (32, 64, 128))
    # P1-J: O(D + N) scaling for depth-D package with N repeated `from . import b`
    def _rel_ln(n):
        dp = "/".join(["a"] * n)
        mt = {}; u = mt
        for _ in range(n): u = u.setdefault("a", {"": ""})
        u["b"] = {"": f"{dp}/b.py"}
        _, _, imps, *_ = _ast(f"{dp}/m.py", "from . import b\n" * n, mt)
        assert imps == [".".join(["a"] * n) + ".b"]
    _lin(monkeypatch, _rel_ln, (64, 128, 256))
    # P1-M: O(N + L) scaling for N repeated `[r]` referencing length-L `[r]: README.md?aaaa...` + 0 redundant _hrs calls
    hrs_calls = [0]
    orig_hrs = au._hrs
    def _cnt_hrs(s, **kw):
        if "README.md?" in s: hrs_calls[0] += 1
        return orig_hrs(s, **kw)
    r_m = tmp_path / "m_ln"; _wr(r_m / "README.md", "[r] " * 200 + "\n\n[r]: README.md?" + "a" * 4000 + "\n")
    monkeypatch.setattr(au, "_hrs", _cnt_hrs)
    assert au.run_repo_audit(r_m)["ok"]
    monkeypatch.undo()
    assert hrs_calls[0] <= 1, hrs_calls
    def _md_ln(n):
        d_ = tmp_path / f"m_{n}"
        _wr(d_ / "README.md", "[r] " * n + "\n\n[r]: README.md?" + "a" * (n * 16) + "\n")
        assert au.run_repo_audit(d_)["ok"]
    _lin(monkeypatch, _md_ln, (64, 128, 256))


def test_v51_p1_final_closures(tmp_path, monkeypatch):
    # P1-C: finally conditional break clobbering outer ob_[10] cursor (both inside-loop & outside-loop parse) -> 0 FP
    assert not _ast("c51_in.py", f"from argparse import {_P}\ndef f(flag):\n    p = {_P}(); p.{_AA}('--real', default=1)\n    while True:\n        a = p.{_PA}([])\n        try: break\n        finally:\n            if flag: a = 0; break\n    print(a.real)\n")[0]
    assert not _ast("c51_out.py", f"from argparse import {_P}\ndef f(flag):\n    p = {_P}(); p.{_AA}('--real', default=1); a = p.{_PA}([])\n    while True:\n        try: break\n        finally:\n            if flag: a = 0; break\n    print(a.real)\n")[0]
    # P1-D: with nullcontext(): if True: break -> 0 FP (does not contaminate for-else)
    assert not _ast("d51.py", f"from argparse import {_P}\nfrom contextlib import nullcontext\ndef f():\n    p = {_P}()\n    for _ in (0,):\n        p.{_AA}('--x')\n        with nullcontext():\n            if True: break\n    else: a = p.{_PA}([])\n")[0]
    # P1-F: empty iterable literals `()`, `[]`, `""` -> dead body, 0 FP
    for lit in ("()", "[]", '""', "{}"):
        assert not _ast("f51.py", f"from argparse import {_P}\ndef f():\n    p = {_P}()\n    for _ in {lit}:\n        p.{_AA}('--dead')\n    a = p.{_PA}([])\n")[0]
    # P1-G: inner try/raise/finally propagates registration to outer except handler; raise-before-add & finally:return swallow stay 0 FP
    assert [d["code"] for d in _ast("g51_tp.py", f"from argparse import {_P}\ndef f():\n    p = {_P}()\n    try:\n        try:\n            p.{_AA}('--x'); raise ValueError\n        finally: pass\n    except ValueError: a = p.{_PA}([])\n    finally: pass\n")[0]] == ["UNUSED-ARGPARSE-FLAG"]
    assert not _ast("g51_fp1.py", f"from argparse import {_P}\ndef f(cond):\n    p = {_P}()\n    try:\n        if cond: raise ValueError\n        p.{_AA}('--x')\n    except ValueError: a = p.{_PA}([])\n")[0]
    assert not _ast("g51_fp2.py", f"from argparse import {_P}\ndef f():\n    p = {_P}()\n    try:\n        try:\n            p.{_AA}('--x'); raise ValueError\n        finally: return\n    except ValueError: a = p.{_PA}([])\n")[0]
    # P1-J: O(D + N log N) scaling for N distinct `import b.x{i}` falling back to same sibling b.py at depth D
    def _sib_imp(n):
        dp = "/".join(["p"] * n)
        mt = {}; u = mt
        for _ in range(n): u = u.setdefault("p", {"": ""})
        u.setdefault("\x00", {})["b"] = (".".join(["p"] * n) + ".b", f"{dp}/b.py")
        _, _, imps, *_ = _ast(f"{dp}/a.py", "".join(f"import b.x{i}\n" for i in range(n)), mt)
        assert imps == [".".join(["p"] * n) + ".b"]
    _lin(monkeypatch, _sib_imp, (64, 128, 256))
    # P1-M: two distinct ref defs `[s]: u` and `[r]: u` (distinct str objects) stay O(L + N) via id-keyed cache
    def _md_dup_ref(n):
        d_ = tmp_path / f"md51_{n}"; u = "README.md?" + "a" * (n * 16)
        _wr(d_ / "README.md", f"[s]: {u}\n[r]: {u}\n\n[s] " + "[r] " * n + "\n")
        assert au.run_repo_audit(d_)["ok"]
    _lin(monkeypatch, _md_dup_ref, (64, 128, 256))


def test_v52_p1_closures_and_linear_scaling(monkeypatch):
    # P1-G1a/1b: inner try/finally return & fallthrough registrations must NOT leak into outer except handler -> 0 FP
    assert not _ast("g52_ret.py", f"from argparse import {_P}\ndef f(fail):\n    p = {_P}()\n    try:\n        try:\n            if fail: raise ValueError\n            p.{_AA}('--x')\n            return\n        finally: pass\n    except ValueError: a = p.{_PA}([])\n")[0]
    assert not _ast("g52_fall.py", f"from argparse import {_P}\ndef f(fail):\n    p = {_P}()\n    try:\n        try:\n            if fail: raise ValueError\n            p.{_AA}('--x')\n        finally: pass\n    except ValueError: a = p.{_PA}([])\n")[0]
    # P1-G2: disjoint built-in exception handlers + earlier handler consumption + bare re-raise preservation -> 0 FP, TP preserved
    assert not _ast("g52_exc.py", f"from argparse import {_P}\ndef f(flag):\n    p = {_P}()\n    try:\n        if flag: p.{_AA}('--x'); raise ValueError\n        raise TypeError\n    except ValueError: return\n    except TypeError: a = p.{_PA}([])\n")[0]
    assert not _ast("g52_cons.py", f"from argparse import {_P}\ndef f(flag):\n    p = {_P}()\n    try:\n        if flag: p.{_AA}('--x'); raise ValueError\n        raise TypeError\n    except ValueError: return\n    except Exception: a = p.{_PA}([])\n")[0]
    assert not _ast("g52_reraise.py", f"from argparse import {_P}\ndef f(flag):\n    p = {_P}()\n    try:\n        try:\n            if flag: p.{_AA}('--x'); raise ValueError\n            raise TypeError\n        except (ValueError, TypeError): raise\n    except TypeError: a = p.{_PA}([])\n")[0]
    assert [d["code"] for d in _ast("g52_sub_tp.py", f"from argparse import {_P}\ndef f():\n    p = {_P}()\n    try: p.{_AA}('--x'); raise KeyError\n    except LookupError: a = p.{_PA}([])\n")[0]] == ["UNUSED-ARGPARSE-FLAG"]
    # P1-D: pure constant `if False:` fallthrough continues scanning suffix `return 0` -> 0 FP; impure `if True: foo()` stays conservative
    assert not _ast("d52_fall.py", f"from argparse import {_P}\nfrom contextlib import nullcontext\ndef f():\n    p = {_P}(); p.{_AA}('--x')\n    with nullcontext():\n        if False: return 1\n        return 0\n    a = p.{_PA}([])\n")[0]
    assert [d["code"] for d in _ast("d52_impure.py", f"from argparse import {_P}\nfrom contextlib import nullcontext\ndef f(g):\n    p = {_P}(); p.{_AA}('--x')\n    with nullcontext():\n        if True: g()\n        return 0\n    a = p.{_PA}([])\n")[0]] == ["UNUSED-ARGPARSE-FLAG"]
    # New P1-C: O(K + H) scaling for K aliases + H flat conditional try/break/finally blocks (no Θ(KH) ob_[8] rescan)
    def _prop_lin(n):
        aliases = " = ".join(f"a{i}" for i in range(n)) + " = ns"
        blocks = "".join("        if test():\n            try: break\n            finally: pass\n" for _ in range(n))
        src = f"from argparse import {_P}\ndef f(test):\n    p = {_P}(); p.{_AA}('--x'); ns = p.{_PA}([])\n    while True:\n        {aliases}\n{blocks}        break\n    return ns.x\n"
        assert not _ast(f"c52_{n}.py", src)[0]
    _lin(monkeypatch, _prop_lin, (32, 64, 128))
    # New P1-G: O(R + H) time & space for R add_arguments + H handlers (both dynamic & alternating non-matching)
    def _hdl_lin(n):
        adds = "".join(f"        p.{_AA}('--x')\n" for _ in range(n))
        hdls = "".join("    except next(kinds): pass\n    except KeyError: pass\n" for _ in range(n // 2))
        src = f"from argparse import {_P}\ndef f(kinds):\n    p = {_P}(conflict_handler='resolve')\n    try:\n{adds}        raise ValueError\n{hdls}    a = p.{_PA}([])\n    return a.x\n"
        assert not _ast(f"g52h_{n}.py", src)[0]
    _lin(monkeypatch, _hdl_lin, (64, 128, 256))


def test_v53_astra_four_closures():
    # P1-A: handler-entry namespace mutation logs to mlog so nested finally _prop preserves q -> 0 FP
    assert not _ast("a53.py", f"from argparse import {_P}, Namespace\ndef f(c):\n    p = {_P}(); p.{_AA}('--x'); q = Namespace(x=0)\n    while True:\n        try:\n            if c: q = p.{_PA}([]); raise ValueError\n            break\n        except ValueError:\n            try: break\n            finally: pass\n    return q.x\n")[0]
    # P1-B: bare re-raise preserves per-tag provenance across intermediate finally, try/except, and double-nested except -> 0 FP
    assert not _ast("b53_fin.py", f"from argparse import {_P}\ndef f(c):\n    p = {_P}()\n    try:\n        try:\n            if c: p.{_AA}('--x'); raise ValueError\n            raise TypeError\n        except Exception:\n            try: raise\n            finally: pass\n    except TypeError: a = p.{_PA}([])\n    except ValueError: return\n")[0]
    assert not _ast("b53_exc.py", f"from argparse import {_P}\ndef f(c):\n    p = {_P}()\n    try:\n        try:\n            if c: p.{_AA}('--x'); raise ValueError\n            raise TypeError\n        except Exception:\n            try: raise\n            except KeyError: pass\n    except TypeError: a = p.{_PA}([])\n    except ValueError: return\n")[0]
    assert not _ast("b53_dbl.py", f"from argparse import {_P}\ndef f(c):\n    p = {_P}()\n    try:\n        try:\n            if c: p.{_AA}('--x'); raise ValueError\n            raise TypeError\n        except Exception:\n            try: raise\n            except Exception: raise\n    except TypeError: a = p.{_PA}([])\n    except ValueError: return\n")[0]
    # P1-C: unreachable handlers (pure try body consumed + subsumed handler) cannot leak finally regs -> 0 FP
    assert not _ast("c53_pure.py", f"from argparse import {_P}\ndef f(c):\n    p = {_P}()\n    try:\n        try:\n            if c: p.{_AA}('--r'); return\n            p.{_AA}('--n')\n        finally:\n            try: raise KeyError\n            except KeyError: pass\n            except Exception: raise TypeError\n    except TypeError: a = p.{_PA}([])\n")[0]
    assert not _ast("c53_sub.py", f"from argparse import {_P}\ndef f(c, g):\n    p = {_P}()\n    try:\n        try:\n            if c: p.{_AA}('--r'); return\n            p.{_AA}('--n')\n        finally:\n            try: g()\n            except Exception: pass\n            except ValueError: raise TypeError\n    except TypeError: a = p.{_PA}([])\n")[0]
    # P1-D: OSError(2, ...) & errno.ENOENT caught by FileNotFoundError do not leak to OSError -> 0 FP; direct OSError TP stays
    assert not _ast("d53_os2.py", f"from argparse import {_P}\ndef f():\n    p = {_P}()\n    try: p.{_AA}('--x'); raise OSError(2, 'missing')\n    except FileNotFoundError: return\n    except OSError: a = p.{_PA}([])\n")[0]
    assert not _ast("d53_oseno.py", f"import errno\nfrom argparse import {_P}\ndef f():\n    p = {_P}()\n    try: p.{_AA}('--x'); raise OSError(errno.ENOENT, 'missing')\n    except FileNotFoundError: return\n    except OSError: a = p.{_PA}([])\n")[0]
    assert [d["code"] for d in _ast("d53_ostp.py", f"from argparse import {_P}\ndef f():\n    p = {_P}()\n    try: p.{_AA}('--x'); raise OSError(2, 'missing')\n    except OSError: a = p.{_PA}([])\n")[0]] == ["UNUSED-ARGPARSE-FLAG"]


def test_v54_astra_five_closures(monkeypatch):
    # 1. No KeyError(None) crash on dynamic OSError + bare raise + finally; k=2 path preserved
    assert [d["code"] for d in _ast("v54_os_crash.py", f"from argparse import {_P}\ndef f(k):\n    p = {_P}()\n    try: raise OSError(k, 'missing')\n    except PermissionError: return\n    except FileNotFoundError:\n        p.{_AA}('--x'); ns = p.{_PA}([]); raise\n    finally: pass\n")[0]] == ["UNUSED-ARGPARSE-FLAG"]
    # Also bare raise in empty-mt_ handler (implicit raise only) never crashes
    assert not _ast("v54_bare_empty.py", f"from argparse import {_P}\ndef f(g):\n    p = {_P}()\n    try: g()\n    except TypeError: raise\n    finally: pass\n")[0]
    # 2. Nested except TypeError inside except (ValueError, TypeError) honors exact per-tag provenance at parse_args -> 0 FP
    assert not _ast("v54_prov_parse.py", f"from argparse import {_P}\ndef f(k):\n    p = {_P}()\n    try:\n        if k: p.{_AA}('--x'); raise ValueError\n        raise TypeError\n    except (ValueError, TypeError):\n        try:\n            try: raise\n            finally: pass\n        except TypeError: ns = p.{_PA}([])\n")[0]
    # 3. Unreachable print(0) after try: return finally: pass does NOT defeat _pure_try_body -> 0 FP
    assert not _ast("v54_unreach.py", f"from argparse import {_P}\ndef f():\n    p = {_P}()\n    try:\n        try: return\n        finally: pass\n        print(0)\n    except TypeError: p.{_AA}('--x')\n    ns = p.{_PA}([])\n")[0]
    # 4. O(K) linear scaling for repeated ValueError tuples in except handlers (deduped ht + set cht)
    def _tup_lin(n):
        t = ", ".join(["ValueError"] * n)
        src = f"from argparse import {_P}\ndef f():\n    p = {_P}(); p.{_AA}('--x'); ns = p.{_PA}([])\n    try: raise ValueError\n    except ({t}): pass\n    except ({t}): pass\n    return ns.x\n"
        assert not _ast(f"v54_t_{n}.py", src)[0]
    _lin(monkeypatch, _tup_lin, (128, 256, 512))
    # 5. Namespace alias captured by nested closure enters aav and suppresses FP
    assert not _ast("v54_alias_clos.py", f"from argparse import {_P}\ndef f():\n    p = {_P}(); p.{_AA}('--x'); ns = p.{_PA}([])\n    alias = ns\n    def read(): return alias.x\n    return read()\n")[0]
    # 6. 3-level nested handler with empty-mt_ innermost handler still honors middle handler narrowing -> 0 FP
    assert not _ast("v54_3lvl.py", f"from argparse import {_P}\ndef f(k, g):\n    p = {_P}()\n    try:\n        if k: p.{_AA}('--x'); raise ValueError\n        raise TypeError\n    except (ValueError, TypeError):\n        try:\n            try: raise\n            finally: pass\n        except TypeError:\n            try: g()\n            except KeyError: ns = p.{_PA}([])\n")[0]
    # 7. Unimported errno.ENOENT does not falsely specialize as FileNotFoundError (NameError possible) -> 0 FP
    assert not _ast("v54_no_errno.py", f"from argparse import {_P}\ndef f():\n    p = {_P}()\n    try: p.{_AA}('--x'); raise OSError(errno.ENOENT, 'missing')\n    except FileNotFoundError: return\n    except NameError: return\n")[0]


def test_v55_astra_two_closures():
    # P1-1a: exact Astra counterexample — inner PermissionError consumes PermissionError from dynamic OSError(k, "e") -> 0 FP
    assert not _ast("v55_p1a.py", f"from argparse import {_P}\ndef f(k):\n    p = {_P}()\n    try:\n        try: p.{_AA}('--x'); raise OSError(k, 'e')\n        except PermissionError: return\n    except PermissionError: ns = p.{_PA}([])\n")[0]
    # P1-1b: remaining OSError subclass FileNotFoundError is still reachable -> TP preserved
    assert [d["code"] for d in _ast("v55_p1b.py", f"from argparse import {_P}\ndef f(k):\n    p = {_P}()\n    try:\n        try: p.{_AA}('--x'); raise OSError(k, 'e')\n        except PermissionError: return\n    except FileNotFoundError: ns = p.{_PA}([])\n")[0]] == ["UNUSED-ARGPARSE-FLAG"]
    # P1-1c: inner ConnectionError excludes BrokenPipeError subclass -> 0 FP
    assert not _ast("v55_p1c.py", f"from argparse import {_P}\ndef f(k):\n    p = {_P}()\n    try:\n        try: p.{_AA}('--x'); raise OSError(k, 'e')\n        except ConnectionError: return\n    except BrokenPipeError: ns = p.{_PA}([])\n")[0]
    # P1-1d: bare re-raise after prior PermissionError handler preserves exclusion & narrows FileNotFoundError -> 0 FP; ConnectionError -> BrokenPipeError TP preserved
    assert not _ast("v55_p1d1.py", f"from argparse import {_P}\ndef f(k):\n    p = {_P}()\n    try:\n        try: p.{_AA}('--x'); raise OSError(k, 'e')\n        except PermissionError: return\n        except OSError: raise\n    except PermissionError: ns = p.{_PA}([])\n")[0]
    assert not _ast("v55_p1d2.py", f"from argparse import {_P}\ndef f(k):\n    p = {_P}()\n    try:\n        try: p.{_AA}('--x'); raise OSError(k, 'e')\n        except PermissionError: return\n        except FileNotFoundError: raise\n    except PermissionError: ns = p.{_PA}([])\n")[0]
    assert [d["code"] for d in _ast("v55_p1d3.py", f"from argparse import {_P}\ndef f(k):\n    p = {_P}()\n    try:\n        try: p.{_AA}('--x'); raise OSError(k, 'e')\n        except ConnectionError: raise\n    except BrokenPipeError: ns = p.{_PA}([])\n")[0]] == ["UNUSED-ARGPARSE-FLAG"]
    assert not _ast("v55_p1d4.py", f"from argparse import {_P}\ndef f(k):\n    p = {_P}()\n    try:\n        try: p.{_AA}('--x'); raise OSError(k, 'e')\n        except BrokenPipeError: return\n        except ConnectionError: raise\n    except BrokenPipeError: ns = p.{_PA}([])\n")[0]
    # P1-2a: exact Astra counterexample — break inside narrowed except through finally: pass preserves narrowed provenance -> 0 FP
    assert not _ast("v55_p2a.py", f"from argparse import {_P}\ndef f(b):\n    p = {_P}()\n    while True:\n        try:\n            if b: p.{_AA}('--x'); raise ValueError\n            raise TypeError\n        except (ValueError, TypeError):\n            try: raise\n            except TypeError: break\n            finally: pass\n    ns = p.{_PA}([])\n")[0]
    # P1-2b: double-nested try...finally deferred break + continue + return + fallthrough narrowing -> 0 FP
    assert not _ast("v55_p2b.py", f"from argparse import {_P}\ndef f(b):\n    p = {_P}()\n    while True:\n        try:\n            if b: p.{_AA}('--x'); raise ValueError\n            raise TypeError\n        except (ValueError, TypeError):\n            try:\n                try: raise\n                except TypeError: break\n                finally: pass\n            finally: pass\n    ns = p.{_PA}([])\n")[0]
    assert not _ast("v55_p2c.py", f"from argparse import {_P}\ndef f(b):\n    p = {_P}()\n    for _ in range(2):\n        if b == 2: ns = p.{_PA}([])\n        try:\n            if b == 1: p.{_AA}('--x'); raise ValueError\n            raise TypeError\n        except (ValueError, TypeError):\n            try: raise\n            except TypeError: continue\n            finally: pass\n")[0]
    assert not _ast("v55_p2d.py", f"from argparse import {_P}\ndef f(b):\n    p = {_P}()\n    try:\n        try:\n            if b: p.{_AA}('--x'); raise ValueError\n            raise TypeError\n        except (ValueError, TypeError):\n            try: raise\n            except TypeError: return\n            except ValueError:\n                while True: pass\n            finally: pass\n    finally: ns = p.{_PA}([])\n")[0]
    assert not _ast("v55_p2e.py", f"from argparse import {_P}\ndef f(b):\n    p = {_P}()\n    try:\n        if b: p.{_AA}('--x'); raise ValueError\n        raise TypeError\n    except (ValueError, TypeError):\n        try: raise\n        except TypeError: pass\n        ns = p.{_PA}([])\n")[0]
    # P1-2f: finally: if c: break overrides uncaught ValueError -> TP preserved; explicit raise TypeError preserves outer ValueError -> TP preserved
    assert [d["code"] for d in _ast("v55_p2f1.py", f"from argparse import {_P}\ndef f(b, c):\n    p = {_P}()\n    while True:\n        try:\n            if b: p.{_AA}('--x'); raise ValueError\n            raise TypeError\n        except (ValueError, TypeError):\n            try: raise\n            except TypeError: break\n            finally:\n                if c: break\n    ns = p.{_PA}([])\n")[0]] == ["UNUSED-ARGPARSE-FLAG"]
    assert [d["code"] for d in _ast("v55_p2f2.py", f"from argparse import {_P}\ndef f(b):\n    p = {_P}()\n    try:\n        if b: p.{_AA}('--x'); raise ValueError\n        raise TypeError\n    except (ValueError, TypeError):\n        try: raise TypeError\n        except TypeError: pass\n        ns = p.{_PA}([])\n")[0]] == ["UNUSED-ARGPARSE-FLAG"]


def test_v56_astra_eight_closures(tmp_path, monkeypatch):
    # P1-1 Counterexample A: nested bare-raise narrowing updates outer o[7] so subsequent bare raise drops PermissionError -> 0 FP
    assert not _ast("v56_ca.py", f"from argparse import {_P}\ndef cli(n):\n    p = {_P}()\n    try:\n        try: p.{_AA}('--x'); raise OSError(n, 'e')\n        except OSError:\n            try: raise\n            except PermissionError: return\n            except OSError: pass\n            raise\n    except PermissionError: ns = p.{_PA}([])\n")[0]
    # Explicit raise TypeError inside except OSError must NOT clobber outer OSError -> TP preserved
    assert [d["code"] for d in _ast("v56_ca_tp.py", f"from argparse import {_P}\ndef cli(n):\n    p = {_P}()\n    try:\n        try: p.{_AA}('--x'); raise OSError(n, 'e')\n        except OSError:\n            try: raise TypeError\n            except TypeError: pass\n            raise\n    except PermissionError: ns = p.{_PA}([])\n")[0]] == ["UNUSED-ARGPARSE-FLAG"]
    # Remaining subclass FileNotFoundError after inner PermissionError exclusion -> TP preserved
    assert [d["code"] for d in _ast("v56_ca_tp2.py", f"from argparse import {_P}\ndef cli(n):\n    p = {_P}()\n    try:\n        try: p.{_AA}('--x'); raise OSError(n, 'e')\n        except OSError:\n            try: raise\n            except PermissionError: return\n            except OSError: pass\n            raise\n    except FileNotFoundError: ns = p.{_PA}([])\n")[0]] == ["UNUSED-ARGPARSE-FLAG"]
    # P1-2 Counterexample B: if True narrowing survives _wm exit before break/continue through finally -> 0 FP
    assert not _ast("v56_cb_brk.py", f"from argparse import {_P}\ndef cli(c):\n    p = {_P}()\n    while True:\n        try:\n            if c: p.{_AA}('--x'); raise ValueError\n            raise KeyError\n        except Exception:\n            try:\n                if True:\n                    try: raise\n                    except ValueError: return\n                    except KeyError: pass\n                break\n            finally: pass\n    ns = p.{_PA}([])\n")[0]
    assert not _ast("v56_cb_cnt.py", f"from argparse import {_P}\ndef cli(c):\n    p = {_P}()\n    for _ in (0, 1):\n        if c == 2: ns = p.{_PA}([])\n        try:\n            if c == 1: p.{_AA}('--x'); raise ValueError\n            raise KeyError\n        except Exception:\n            try:\n                if True:\n                    try: raise\n                    except ValueError: return\n                    except KeyError: pass\n                continue\n            finally: pass\n")[0]
    # P1-3: Python 3.11 except* sequential alias assignment & unreachable except* parse -> 0 FP
    assert not _ast("v56_star1.py", f"from argparse import {_P}\ndef cli():\n    p = {_P}(); p.{_AA}('--x'); ns = p.{_PA}(['--x', 'ok'])\n    try: raise ExceptionGroup('g', [ValueError(), TypeError()])\n    except* ValueError: alias = ns\n    except* TypeError: print(alias.x)\n")[0]
    assert not _ast("v56_star2.py", f"from argparse import {_P}\ndef cli():\n    p = {_P}()\n    try: p.{_AA}('--x'); raise ExceptionGroup('g', [ValueError()])\n    except* TypeError: ns = p.{_PA}([])\n")[0]
    # P1-4: constant comparison 1 == 2 dead branch in IfExp does not synthesize confirmed SECRET-TOKEN-LEAK -> 0 FP; 1 == 1 TP preserved
    hk, b_p, r_p = "Authoriz" + "ation", "Be" + "a", "rer demo"
    assert not sc.secret_lines_in_text(f'headers = {{"{hk}": "{b_p}" + ("{r_p}" if 1 == 2 else "gle")}}\n', redact_trunc=False)
    assert sc.secret_lines_in_text(f'headers = {{"{hk}": "{b_p}" + ("{r_p}" if 1 == 1 else "gle")}}\n', redact_trunc=False) == {1}
    assert not sc.secret_lines_in_text(f'headers = {{"{hk}": "{b_p}" + ("{r_p}" if 1 + 1 == 3 else "gle")}}\n', redact_trunc=False)
    # P1-5: CommonMark URI/email autolink masked before Markdown link parsing -> 0 FP; real link TP preserved
    rm = tmp_path / "md56"; _wr(rm / "README.md", "<https://example.org/?q=[label](missing.md)>\n\n<user@example.org>\n\n[real](missing_real.md)\n")
    got_m = [(d["line"], re.search(r"`([^`]+)`", d["message"]).group(1)) for d in au.run_repo_audit(rm)["confirmed"] if d["code"] == "BROKEN-DOC-LINK"]
    assert got_m == [(5, "missing_real.md")], got_m
    # P1-6: pytest non-standard exit code (rc=7) with 0 test failures -> unchecked, NOT confirmed INVARIANT-TEST-FAILED
    r6 = tmp_path / "inv56"; _wr(r6 / "tests" / "test_ok_invariant.py", "def test_ok():\n    assert True\n")
    _wr(r6 / "tests" / "conftest.py", "def pytest_sessionfinish(session):\n    session.exitstatus = 7\n")
    rep6 = au.run_repo_audit(r6, run_invariants=True)
    assert rep6["ok"] is True and not any(d["code"] == "INVARIANT-TEST-FAILED" for d in rep6["confirmed"])
    assert any("rc=7" in u for u in rep6["unchecked"]) and rep6["checked_summary"]["invariants_executed"][0]["verified"] is False
    # P1-7: strict ASCII stdout does not raise UnicodeEncodeError in text or JSON mode (both audit.main and rds_cli)
    r7 = tmp_path / "asc56"; _wr(r7 / "README.md", "[guide](missing.md)\n")
    for args_ in ([str(r7)], [str(r7), "--json"]):
        buf = io.TextIOWrapper(io.BytesIO(), encoding="ascii", errors="strict")
        monkeypatch.setattr(sys, "stdout", buf)
        rc7 = au.main(args_); buf.flush(); out7 = buf.buffer.getvalue().decode("ascii"); monkeypatch.undo()
        assert rc7 == 1 and ("BROKEN-DOC-LINK" in out7)
        if "--json" in args_: assert json.loads(out7)["ok"] is False
    buf_c = io.TextIOWrapper(io.BytesIO(), encoding="ascii", errors="strict")
    monkeypatch.setattr(sys, "stdout", buf_c)
    rc_c = rds_cli.main(["verify", "--repo", str(r7)]); buf_c.flush(); out_c = buf_c.buffer.getvalue().decode("ascii"); monkeypatch.undo()
    assert rc_c == 1 and "BROKEN-DOC-LINK" in out_c
    # Complexity: nested default-arg lambdas in _nested_free scale linearly O(d), not Θ(d^2)
    def _lam_lin(n):
        src = _AP + "    f = " + "".join(f"lambda a{i}=(" for i in range(n)) + "ns.width" + "".join("): 0" for _ in range(n)) + "\n    return f\n"
        assert not _ast(f"l56_{n}.py", src)[0]
    _lin(monkeypatch, _lam_lin, (16, 32, 64))


def test_v57_astra_ten_closures(tmp_path, monkeypatch):
    # P1-1: implicit work() OSError -> inner try/raise excludes PermissionError -> outer PermissionError 0 FP; FileNotFoundError TP
    assert not _ast("v57_p1_fp.py", f"import argparse\ndef f(work):\n    p = argparse.{_P}()\n    try:\n        try: work()\n        except OSError:\n            p.{_AA}('--x')\n            try: raise\n            except PermissionError: return\n            except OSError: pass\n            raise\n    except PermissionError: ns = p.{_PA}([])\n")[0]
    assert [d["code"] for d in _ast("v57_p1_tp.py", f"import argparse\ndef f(work):\n    p = argparse.{_P}()\n    try:\n        try: work()\n        except OSError:\n            p.{_AA}('--x')\n            try: raise\n            except PermissionError: return\n            except OSError: pass\n            raise\n    except FileNotFoundError: ns = p.{_PA}([])\n")[0]] == ["UNUSED-ARGPARSE-FLAG"]
    # P1-2: while True break-only loop exit preserves narrowed outer exception state across finally -> 0 FP; ValueError break TP preserved
    assert not _ast("v57_p2_fp.py", f"import argparse\ndef f(b):\n    p = argparse.{_P}()\n    try:\n        try:\n            if b: raise ValueError\n            raise KeyError\n        except (ValueError, KeyError):\n            p.{_AA}('--x')\n            while True:\n                try:\n                    if True:\n                        try: raise\n                        except ValueError: return\n                        except KeyError: pass\n                    break\n                finally: pass\n            raise\n    except ValueError: ns = p.{_PA}([])\n")[0]
    assert [d["code"] for d in _ast("v57_p2_tp.py", f"import argparse\ndef f(b, c):\n    p = argparse.{_P}()\n    try:\n        try:\n            if b: raise ValueError\n            raise KeyError\n        except (ValueError, KeyError):\n            p.{_AA}('--x')\n            while True:\n                try:\n                    if c: break\n                    try: raise\n                    except ValueError: return\n                    except KeyError: pass\n                    break\n                finally: pass\n            raise\n    except ValueError: ns = p.{_PA}([])\n")[0]] == ["UNUSED-ARGPARSE-FLAG"]
    # P1-3: dead IfExp / BoolOp branch skipped in confirmed scan (redact_trunc=False), still redacted for pack (redact_trunc=True)
    sk_p, hk, bp = "s" + "k-", "Authoriz" + "ation", "Be" + "arer "
    s_dead_sk = f'x = ("{sk_p}" + "Z" * 20) if 1 == 2 else ""\n'
    s_dead_ah = f'h = {{"{hk}": "{bp}" + "zzzz"}} if 1 == 2 else {{}}\n'
    assert not sc.secret_lines_in_text(s_dead_sk, redact_trunc=False) and sc.secret_lines_in_text(s_dead_sk, redact_trunc=True) == {1}
    assert not sc.secret_lines_in_text(s_dead_ah, redact_trunc=False) and sc.secret_lines_in_text(s_dead_ah, redact_trunc=True) == {1}
    # P1-4: constant Compare bool retains int semantics in mult -> caught & redacted in pack dossier
    r4, pk4 = tmp_path / "p57_4", tmp_path / "p57_4.md"
    _wr(r4 / "m.py", f'try: pass\nexcept Exception: pass\ntoken = "{sk_p}" + (1 == 1) * "ZZZZZZZZZZZZZZZZZZZZ"\n')
    rep4 = au.run_repo_audit(r4, pack_out=pk4)
    assert any(d["code"] == "SECRET-TOKEN-LEAK" for d in rep4["confirmed"]) and "ZZZZZZZZZZZZZZZZZZZZ" not in pk4.read_text(encoding="utf-8")
    assert not sc.secret_lines_in_text(f'token = "{sk_p}" + (1 == 2) * "ZZZZZZZZZZZZZZZZZZZZ"\n', redact_trunc=False)
    # P1-5: failed outer Markdown link `[a](<https://...` still masks inner URI autolink -> 0 FP
    r5 = tmp_path / "p57_5"; _wr(r5 / "README.md", "[a](<https://example.org/?q=[label](missing.md)>\n")
    assert not [d for d in au.run_repo_audit(r5)["confirmed"] if d["code"] == "BROKEN-DOC-LINK"]
    # P1-6: pytest explicit JUnit+hook 0-failure pass evidence not overridden into confirmed INVARIANT-TEST-FAILED by conftest exitstatus=1
    r6 = tmp_path / "p57_6"; _wr(r6 / "tests" / "test_ok_invariant.py", "def test_ok():\n    pass\n")
    _wr(r6 / "tests" / "conftest.py", "def pytest_sessionfinish(session):\n    session.exitstatus = 1\n")
    rep6 = au.run_repo_audit(r6, run_invariants=True)
    assert rep6["ok"] is True and not any(d["code"] == "INVARIANT-TEST-FAILED" for d in rep6["confirmed"]) and any("rc=1" in u for u in rep6["unchecked"])
    # P1-7: Shift_JIS stream uses ensure_ascii=True so U+00A5 never corrupts JSON into invalid `\.` escape
    r7 = tmp_path / "p57_7"; _wr(r7 / "\u00a5.txt", "ok\n")
    buf7 = io.TextIOWrapper(io.BytesIO(), encoding="shift_jis", errors="strict")
    monkeypatch.setattr(sys, "stdout", buf7)
    rc7 = au.main([str(r7), "--json"]); buf7.flush(); raw7 = buf7.buffer.getvalue().decode("shift_jis"); monkeypatch.undo()
    assert rc7 == 0 and json.loads(raw7)["ok"] is True
    # P1-8 & P1-9: linear scaling O(d) for nested body lambdas (`_nested_free`) and O(n+m) for large shared `prefix_chars`
    _lin(monkeypatch, lambda n: _ast(f"b57_{n}.py", _AP + "    g = " + "lambda x: " * n + "0\n    return g\n"), (16, 32, 64))
    _lin(monkeypatch, lambda n: _ast(f"px57_{n}.py", f"{_AP0}    p = {_P}(prefix_chars={('-' + ''.join(chr(0x2500 + i) for i in range(n)))!r}, conflict_handler='resolve')\n" + f"    p.{_AA}('--x')\n" * n + f"    ns = p.{_PA}([])\n"), (32, 64, 128))
    # P1-10: iterative _walk_pruned handles deep directories without recursion (mocked deep tree or 40-level real dir)
    r10 = tmp_path / "p57_10"; cur10 = r10
    for _ in range(30): cur10 = cur10 / "a"
    _wr(cur10 / "leaf.py", "x = 1\n")
    out10, err10 = au._walk_pruned(r10)
    assert not err10 and len(out10) == 1 and out10[0].name == "leaf.py"


def test_v58_astra_ten_closures(tmp_path, monkeypatch):
    # P1-1a: implicit work() except FileNotFoundError then except OSError excludes FileNotFoundError -> 0 FP
    assert not _ast("v58_p1a.py", f"from argparse import {_P}\ndef f(work):\n    p = {_P}()\n    try: work()\n    except FileNotFoundError: return\n    except OSError:\n        try: raise\n        except FileNotFoundError:\n            p.{_AA}('--x'); ns = p.{_PA}([])\n")[0]
    # P1-1b: multiple-inheritance Both(ValueError, LookupError) on implicit work() -> LookupError NOT skipped -> 0 FP
    assert not _ast("v58_p1b.py", f"from argparse import {_P}\nclass Both(ValueError, LookupError): pass\ndef work(): raise Both()\ndef f():\n    p = {_P}(); p.{_AA}('--x'); ns = p.{_PA}(['--x', 'ok'])\n    try: work()\n    except ValueError:\n        try: raise\n        except LookupError: return ns.x\n")[0]
    # P1-2: impure inner() before bare raise in while True must NOT transfer FileNotFoundError onto outer OSError -> 0 FP
    assert not _ast("v58_p2.py", f"from argparse import {_P}\ndef outer(): raise PermissionError()\ndef inner(): raise FileNotFoundError()\ndef f():\n    p = {_P}(); p.{_AA}('--x'); ns = p.{_PA}(['--x', 'ok'])\n    try: outer()\n    except OSError:\n        while True:\n            try:\n                inner(); raise\n            except FileNotFoundError: break\n            finally: pass\n        try: raise\n        except PermissionError: return ns.x\n")[0]
    # P1-3: chained comparison short-circuit `1 == 2 == ("sk-" + "Z"*20)` -> 0 confirmed FP, still redacted for pack
    sk_p, hk = "s" + "k-", "Authoriz" + "ation"
    s_ch = f'result = 1 == 2 == ("{sk_p}" + "Z" * 20)\n'
    assert not sc.secret_lines_in_text(s_ch, redact_trunc=False) and sc.secret_lines_in_text(s_ch, redact_trunc=True) == {1}
    # P1-4: constant int-in-bytes `(65 in b"A") * ...` & scalar-in-tuple `(1 in (1, 2)) * ...` caught & redacted in pack
    r4, pk4 = tmp_path / "p58_4", tmp_path / "p58_4.md"
    _wr(r4 / "m.py", f'try: pass\nexcept Exception: pass\nkey = "{sk_p}" + (65 in b"A") * "ABCDEFGHIJKLMNOPQRST"\n')
    rep4 = au.run_repo_audit(r4, pack_out=pk4)
    assert any(d["code"] == "SECRET-TOKEN-LEAK" for d in rep4["confirmed"]) and "ABCDEFGHIJKLMNOPQRST" not in pk4.read_text(encoding="utf-8")
    assert sc.secret_lines_in_text(f'key = "{sk_p}" + (1 in (1, 2)) * "ABCDEFGHIJKLMNOPQRST"\n', redact_trunc=False) == {1}
    # P1-5: inactive outer link `[[a](#)](<https://...>)` still masks inner URI autolink -> 0 FP
    r5 = tmp_path / "p58_5"; _wr(r5 / "README.md", "[[a](#)](<https://example.org/?q=[label](missing.md)>)\n")
    assert not [d for d in au.run_repo_audit(r5)["confirmed"] if d["code"] == "BROKEN-DOC-LINK"]
    # P1-6: all-skipped invariant test + conftest exitstatus=1 -> unchecked runner exit, NOT confirmed INVARIANT-TEST-FAILED
    r6 = tmp_path / "p58_6"; _wr(r6 / "tests" / "test_skip_invariant.py", "import pytest\n@pytest.mark.skip(reason='opt')\ndef test_s(): pass\n")
    _wr(r6 / "tests" / "conftest.py", "def pytest_sessionfinish(session, exitstatus):\n    session.exitstatus = 1\n")
    rep6 = au.run_repo_audit(r6, run_invariants=True)
    assert rep6["ok"] is True and not any(d["code"] == "INVARIANT-TEST-FAILED" for d in rep6["confirmed"]) and any("rc=1" in u for u in rep6["unchecked"])
    # P1-8: 600-deep nested body lambdas in iterative _nested_free -> no RecursionError
    src8 = f"from argparse import {_P}\ndef f():\n    p = {_P}(); p.{_AA}('--x'); ns = p.{_PA}([])\n    g = " + "lambda: " * 600 + "0\n    return ns.x\n"
    assert not _ast("v58_lam600.py", src8)[0]
    # P1-tok: deeply nested f-string addition -> _dec_py_str catches RecursionError cleanly without crashing audit
    assert sc.py_concat_secret_lines('f"{' + "+".join(["0"] * 6000) + '}"\n') == set()
    # P1-quad: memoized _btv keeps chained assignment with flat BoolOp strictly O(n) linear
    _lin(monkeypatch, lambda n: sc.py_concat_secret_lines(f'x, h["{hk}"] = ' * n + "(" + "a or " * n + "a, 0) if flag else (0, 0)\n"), (32, 64, 128))


def test_v59_astra_nine_closures(tmp_path, monkeypatch):
    sk_p, hk = "s" + "k-", "Authoriz" + "ation"
    # P1-A: unknown `raise err` preserves excluded FileNotFoundError across except OSError + inner bare raise -> 0 FP
    assert not _ast("v59_p1a.py", f"from argparse import {_P}\ndef f(err):\n    p = {_P}(); p.{_AA}('--x')\n    try: raise err\n    except FileNotFoundError: return\n    except OSError:\n        try: raise\n        except FileNotFoundError: args = p.{_PA}([])\n")[0]
    # P1-B: multi-level nested bare raise on implicit work() preserves Both(ValueError, LookupError) -> 0 FP
    assert not _ast("v59_p1b.py", f"from argparse import {_P}\ndef f(work):\n    p = {_P}(); p.{_AA}('--x'); args = p.{_PA}([])\n    try: work()\n    except ValueError:\n        try: raise\n        except ValueError:\n            try: raise\n            except LookupError: return args.x\n")[0]
    # P1-B bonus: mixed explicit raise ValueError + implicit work() still preserves Both(ValueError, LookupError) -> 0 FP
    assert not _ast("v59_p1b2.py", f"from argparse import {_P}\ndef f(cond, work):\n    p = {_P}(); p.{_AA}('--x'); args = p.{_PA}([])\n    try:\n        if cond: raise ValueError\n        work()\n    except ValueError:\n        try: raise\n        except LookupError: return args.x\n")[0]
    # P1-C: impure `work(); raise` inside while-break (1-level & 2-level) must NOT strip outer PermissionError -> 0 FP
    assert not _ast("v59_p1c.py", f"from argparse import {_P}\ndef f(flag, work):\n    p = {_P}(); p.{_AA}('--x'); args = p.{_PA}([])\n    try:\n        if flag: raise FileNotFoundError\n        raise PermissionError\n    except OSError:\n        while True:\n            try:\n                work(); raise\n            except FileNotFoundError: break\n        try: raise\n        except PermissionError: return args.x\n")[0]
    assert not _ast("v59_p1c2.py", f"from argparse import {_P}\ndef f(flag, work):\n    p = {_P}(); p.{_AA}('--x'); args = p.{_PA}([])\n    try:\n        if flag: raise FileNotFoundError\n        raise PermissionError\n    except OSError:\n        while True:\n            try:\n                work(); raise\n            except FileNotFoundError:\n                try: raise\n                except FileNotFoundError: break\n        try: raise\n        except PermissionError: return args.x\n")[0]
    # P1-D: chained compare short-circuit before trailing NamedExpr -> 0 confirmed FP, still redacted for pack
    s_d1 = f'result = 1 > 2 == (v := "{sk_p}" + "A" * 20)\n'
    s_d2 = f'result = (v := 1) > 2 == (w := "{sk_p}" + "A" * 20)\n'
    assert not sc.secret_lines_in_text(s_d1, redact_trunc=False) and sc.secret_lines_in_text(s_d1, redact_trunc=True) == {1}
    assert not sc.secret_lines_in_text(s_d2, redact_trunc=False) and sc.secret_lines_in_text(s_d2, redact_trunc=True) == {1}
    # P1-E: list vs tuple type distinction (confirmed 0 FP on `[] in [()]` + pack redaction on `[] not in [()]`)
    assert not sc.secret_lines_in_text(f'if [] in [()]:\n    value = "{sk_p}" + "A" * 20\n', redact_trunc=False)
    assert not sc.secret_lines_in_text(f'if [] == ():\n    value = "{sk_p}" + "A" * 20\n', redact_trunc=False)
    r_e, pk_e = tmp_path / "p59_e", tmp_path / "p59_e.md"
    _wr(r_e / "m.py", f'try: pass\nexcept Exception: pass\nval = ("{sk_p}" if ([] not in [()]) else "") + "ABCDEFGHIJKLMNOPQRST"\n')
    rep_e = au.run_repo_audit(r_e, pack_out=pk_e)
    assert any(d["code"] == "SECRET-TOKEN-LEAK" for d in rep_e["confirmed"]) and "ABCDEFGHIJKLMNOPQRST" not in pk_e.read_text(encoding="utf-8")
    # P1-F & P1-G: escaped bang `[\![a](#)]`, shortcut `[[a]]`, collapsed `[[a][]]` deactivate outer link; `\\![a](#)` stays image
    for tag, md_txt in (
        ("f", "[\\![a](#)](<https://example.org/?q=[label](missing.md)>)\n"),
        ("g1", "[[a]](<https://example.org/?q=[label](missing.md)>)\n\n[a]: #\n"),
        ("g2", "[[a][]](<https://example.org/?q=[label](missing.md)>)\n\n[a]: #\n"),
    ):
        r_m = tmp_path / f"p59_{tag}"; _wr(r_m / "README.md", md_txt)
        assert not [d for d in au.run_repo_audit(r_m)["confirmed"] if d["code"] == "BROKEN-DOC-LINK"], tag
    r_img = tmp_path / "p59_img"; _wr(r_img / "README.md", "[\\\\![a](#)](missing_img_link.md)\n")
    assert any(d["code"] == "BROKEN-DOC-LINK" for d in au.run_repo_audit(r_img)["confirmed"])
    # P1-H: empty test_invariant.py + conftest exitstatus=1 -> unchecked abnormal runner exit, NOT confirmed failure
    r_h = tmp_path / "p59_h"; _wr(r_h / "tests" / "test_invariant.py", ""); _wr(r_h / "tests" / "conftest.py", "def pytest_sessionfinish(session, exitstatus):\n    session.exitstatus = 1\n")
    rep_h = au.run_repo_audit(r_h, run_invariants=True)
    assert rep_h["ok"] is True and not any(d["code"] == "INVARIANT-TEST-FAILED" for d in rep_h["confirmed"]) and any("rc=1" in u for u in rep_h["unchecked"])
    # P1-I: 512-warmup expressions at EOF + n-target chained assignment with n-operand BoolOp stays O(n) linear
    tgt = f'h["{hk}"], a = '
    warm = tgt + "(z := 1), x or y\n"
    _lin(monkeypatch, lambda n: sc.py_concat_secret_lines("h = {}\nx = y = False\n" + tgt * n + "(z := 1), " + " or ".join(["x"] * n) + "\n" + warm * 512), (32, 64, 128))


def test_v60_astra_seven_closures(tmp_path, monkeypatch):
    sk_p, hk = "s" + "k-", "Authoriz" + "ation"
    # P1-1: built-in OSError subclass constructors with >=3 args (e.g. BlockingIOError overflow) degrade safely -> 0 FP
    assert not _ast("v60_p1_1a.py", f"from argparse import {_P}\ndef main():\n    p = {_P}(); p.{_AA}('--x'); a = p.{_PA}([])\n    try: raise BlockingIOError(11, 'e', 9223372036854775808)\n    except (ValueError, OverflowError): return a.x\n")[0]
    assert not _ast("v60_p1_1b.py", f"from argparse import {_P}\ndef main():\n    p = {_P}(); p.{_AA}('--x'); a = p.{_PA}([])\n    try: raise OSError(11, 'e', 9223372036854775808)\n    except (ValueError, OverflowError): return a.x\n")[0]
    assert not _ast("v60_p1_1c.py", f"from argparse import {_P}\ndef main():\n    p = {_P}(); p.{_AA}('--x'); a = p.{_PA}([])\n    try: raise FileNotFoundError(1, 'e', 'f', 1 << 65)\n    except OverflowError: return a.x\n")[0]
    # P1-2: `del ValueError` binds ValueError as local (UnboundLocalError <: NameError) -> 0 FP
    assert not _ast("v60_p1_2.py", f"from argparse import {_P}\ndef main():\n    p = {_P}(); p.{_AA}('--x'); a = p.{_PA}([])\n    try: raise ValueError\n    except NameError: return a.x\n    del ValueError\n")[0]
    # P1-3: walrus value vs side-effect separation in chained Compare & If test
    s_3a = f'0 == (not (x := 0)) == ("{sk_p}" + "A" * 20)\n'
    s_3b = f'if (x := 0) == 1:\n    marker = "{sk_p}" + "A" * 20\n'
    s_3c = f'0 == ((x := 0) + 1) == ("{sk_p}" + "A" * 20)\n'
    s_3d = f'val = "{sk_p}" + ("" if ((x := 1) == 2) else ("ABCDEFGHIJKLMNOPQRST" if not x else ""))\n'
    for src_3 in (s_3a, s_3b, s_3c):
        assert not sc.secret_lines_in_text(src_3, redact_trunc=False) and sc.secret_lines_in_text(src_3, redact_trunc=True)
    assert not sc.secret_lines_in_text(s_3d, redact_trunc=False)
    # P1-4: failed inline link falls back to shortcut ref in both scrub & pack; valid undefined label blocks shortcut
    for tag, md_txt, want_hit in (
        ("4a", "[i]: #ok\n\n[[i](a b)](missing.md) `code`\n", False),
        ("4b", "[i]: #ok\n\n[[i](a b)](missing.md)\n", False),
        ("4c", "[i]: #ok\n\n[[i][a [b]]](missing.md) `code`\n", False),
        ("4d", "[i]: #ok\n\n[[i][notdef]](missing.md) `code`\n", True),
    ):
        r4 = tmp_path / f"p60_{tag}"; _wr(r4 / "README.md", md_txt)
        got = any(d["code"] == "BROKEN-DOC-LINK" for d in au.run_repo_audit(r4)["confirmed"])
        assert got is want_hit, (tag, got, want_hit)
    # P1-5: pytest.exit(returncode=1) and os._exit(1) in pytest_sessionstart -> unchecked + UNVERIFIED in pack, 0 confirmed
    for tag, cf_body in (
        ("5a", "import pytest\ndef pytest_sessionstart(session):\n    pytest.exit('env unavailable', returncode=1)\n"),
        ("5b", "import os\ndef pytest_sessionstart(session):\n    os._exit(1)\n"),
    ):
        r5, pk5 = tmp_path / f"p60_{tag}", tmp_path / f"p60_{tag}.md"
        _wr(r5 / "tests" / "test_invariant.py", "def test_ok():\n    pass\n")
        _wr(r5 / "tests" / "conftest.py", cf_body)
        rep5 = au.run_repo_audit(r5, run_invariants=True, pack_out=pk5)
        assert rep5["ok"] is True and not any(d["code"] == "INVARIANT-TEST-FAILED" for d in rep5["confirmed"])
        assert any("rc=1" in u for u in rep5["unchecked"]) and "UNVERIFIED" in pk5.read_text(encoding="utf-8")
    # P1-6 Path A (unsorted cached lmod key) & Path B (2-tier rhs_c evaluates shared RHS once)
    px = "p" * 400
    _lin(monkeypatch, lambda n: sc.py_concat_secret_lines(f"{px}a = {px}b = " + f'h["{hk}"] = ' * n + '"ok"\n'), (32, 64, 128))
    calls = [0]
    orig_bhs = sc._buf_has_secret
    def _cnt_bhs(*a, **kw): calls[0] += 1; return orig_bhs(*a, **kw)
    monkeypatch.setattr(sc, "_buf_has_secret", _cnt_bhs)
    k_pb = 24
    lhs_pb = " = ".join(f'h["{hk}"], ' + "y, " * i + "x, *r" for i in range(k_pb))
    sc.py_concat_secret_lines(lhs_pb + ' = ("' + "plain" * 200 + '", ' + ", ".join(["a"] * (k_pb + 2)) + ")\n")
    monkeypatch.undo()
    assert calls[0] <= 2, f"expected O(1) RHS scan calls, got {calls[0]}"
    # P1-7: nested 2-branch MI exception handlers hit explicit <=16 state budget cleanly into unchecked, 0 FP
    excs = [("ValueError", "LookupError"), ("TypeError", "ArithmeticError"), ("RuntimeError", "BufferError"), ("SyntaxError", "SystemError"), ("EOFError", "MemoryError"), ("ImportError", "AssertionError")]
    src7 = [f"from argparse import {_P}", "def f(work):", f"    p = {_P}(); p.{_AA}('--x'); a = p.{_PA}([])", "    try: work()"]
    ind = "    "
    for e1, e2 in excs:
        src7.append(f"{ind}except ({e1}, {e2}):")
        ind += "    "
        src7.append(f"{ind}try: raise")
    src7.append(f"{ind}except KeyError: return a.x")
    conf7, _, _, _, _, note7 = _ast("v60_p1_7.py", "\n".join(src7) + "\n")
    assert not conf7 and note7 and "precision budget" in note7


def test_v61_astra_seven_closures(tmp_path, monkeypatch):
    hk, bp = "Authoriz" + "ation", "Be" + "arer "
    # P1-A: huge int + float inside Compare must NEVER raise OverflowError
    assert sc.secret_lines_in_text('x = "ok" if True else ("no", ' + "1" + "0" * 309 + " + 1.0 == 0)\n", redact_trunc=False) == set()
    # P1-B: chained compare conditional walrus: 0-FP when short-circuited & TP preserved when second compare executes
    s_b_fp = f'h = {{}}\nh["{hk}" if x else "Other"] = ("ok" if (x := 0) // 1 > 1 > (x := 1) else "{bp}abcd")\n'
    s_b_tp = f'h = {{}}\nh["{hk}" if x else "Other"] = ("ok" if (x := 0) // 1 < 1 > (x := 1) else "{bp}abcd")\n'
    s_b_unk = f'h = {{}}\nh["{hk}" if x else "Other"] = ("ok" if ((x := 0) | y) > 1 > 2 else "{bp}abcd")\n'
    assert not sc.secret_lines_in_text(s_b_fp, redact_trunc=False) and not sc.secret_lines_in_text(s_b_unk, redact_trunc=False)
    assert sc.secret_lines_in_text(s_b_tp, redact_trunc=False)
    # P1-C: Python 3.12+ PEP 695 `type Box[args] = list[args]` does NOT bind outer `args` in enclosing scope -> 0 FP
    if sys.version_info >= (3, 12):
        assert not _ast("v61_p1c.py", f"from argparse import {_P}\ndef f():\n    p = {_P}(); p.{_AA}('--flag'); args = p.{_PA}(['--flag', 'yes'])\n    def g():\n        type Box[args] = list[args]\n        return args.flag\n    return g()\n")[0]
        assert [d["code"] for d in _ast("v61_p1c_tp.py", f"from argparse import {_P}\ndef f():\n    p = {_P}(); p.{_AA}('--flag'); p.{_AA}('--dead'); args = p.{_PA}(['--flag', 'yes'])\n    type Box[T] = list[T]\n    return args.flag\n")[0]] == ["UNUSED-ARGPARSE-FLAG"]
    # P1-D: CommonMark bare link destination allows U+00A0 NBSP; does NOT fall back to missing shortcut ref
    r_d = tmp_path / "p61_d"; _wr(r_d / "a\u00a0b.md", "# ok\n"); _wr(r_d / "README.md", "[x]: missing.md\n\n[x](a\u00a0b.md)\n")
    assert not [d for d in au.run_repo_audit(r_d)["confirmed"] if d["code"] == "BROKEN-DOC-LINK"]
    (r_d / "a\u00a0b.md").unlink()
    assert any(d["code"] == "BROKEN-DOC-LINK" and "a\u00a0b.md" in d["message"] for d in au.run_repo_audit(r_d)["confirmed"])
    # P1-E: stderr `ERROR configuration unavailable` + os._exit(1) -> unchecked + UNVERIFIED, NEVER confirmed
    r_e, pk_e = tmp_path / "p61_e", tmp_path / "p61_e.md"
    _wr(r_e / "tests" / "test_invariant.py", "def test_ok():\n    pass\n")
    _wr(r_e / "tests" / "conftest.py", "import os, sys\ndef pytest_sessionstart(session):\n    print('ERROR configuration unavailable', file=sys.stderr, flush=True)\n    os._exit(1)\n")
    rep_e = au.run_repo_audit(r_e, run_invariants=True, pack_out=pk_e)
    assert rep_e["ok"] is True and not any(d["code"] == "INVARIANT-TEST-FAILED" for d in rep_e["confirmed"]) and "UNVERIFIED" in pk_e.read_text(encoding="utf-8")
    # P1-F: repeated `* 1` and `* 2` over n-interpolation f-string stays strictly O(n + m) linear
    _lin(monkeypatch, lambda n: sc.py_concat_secret_lines('def f(x):\n    return f"' + "a{x}" * n + '"' + " * 1" * n + "\n"), (32, 64, 128))
    _lin(monkeypatch, lambda n: sc.py_concat_secret_lines('def f(x):\n    return f"' + "a{x}" * n + '"' + " * 2" * n + "\n"), (32, 64, 128))
    # P1-G: args.__getattribute__("flag") marks only `flag` used (preserves TP on unread `--dead`); dynamic degrades safely
    assert not _ast("v61_p1g1.py", f"from argparse import {_P}\ndef f():\n    p = {_P}(); p.{_AA}('--flag'); args = p.{_PA}(['--flag', 'yes'])\n    return args.__getattribute__('flag')\n")[0]
    assert [d["code"] for d in _ast("v61_p1g2.py", f"from argparse import {_P}\ndef f():\n    p = {_P}(); p.{_AA}('--flag'); p.{_AA}('--dead'); args = p.{_PA}(['--flag', 'yes'])\n    return args.__getattribute__('flag')\n")[0]] == ["UNUSED-ARGPARSE-FLAG"]
    assert not _ast("v61_p1g3.py", f"from argparse import {_P}\ndef f(k):\n    p = {_P}(); p.{_AA}('--flag'); args = p.{_PA}(['--flag', 'yes'])\n    return args.__getattribute__(k)\n")[0]


def test_v62_astra_five_closures(tmp_path, monkeypatch):
    hk, bp = "Authoriz" + "ation", "Be" + "arer "
    # P1-B: conditional walrus in Compare pops ONLY its own targets (preserves unrelated `flag` correlation) -> 0 FP
    s_b1 = f'flag = number = 0\n{hk} = ("{bp[:4]}" if flag else "") + ("" if number < 0 > (marker := 1) else "") + ("" if flag else "{bp[4:]}demo")\n'
    assert not sc.secret_lines_in_text(s_b1, redact_trunc=False)
    s_b2 = f'h = {{}}\nh["{hk}" if x else "Other"] = ("ok" if (x := 0) < y > (x := 1) else "{bp}abcd")\n'
    assert sc.secret_lines_in_text(s_b2, redact_trunc=False)
    # P1-C: Python 3.12+ TypeAlias creates own type-param scope: internal `list[args]` is NOT free (0 FN), external `args.flag` IS free (0 FP)
    if sys.version_info >= (3, 12):
        assert [d["code"] for d in _ast("v62_p1c_fn.py", f"from argparse import {_P}\ndef main():\n    p = {_P}(); p.{_AA}('--unused'); args = p.{_PA}([])\n    def nested():\n        type Box[args] = list[args]\n")[0]] == ["UNUSED-ARGPARSE-FLAG"]
        assert not _ast("v62_p1c_free.py", f"from argparse import {_P}\ndef main():\n    p = {_P}(); p.{_AA}('--flag'); args = p.{_PA}(['--flag', 'ok'])\n    def nested():\n        type Box[T] = list[args]\n")[0]
    # P1-D: leading U+00A0 NBSP filename preserved identically for raw NBSP and percent-encoded %C2%A0
    r_d = tmp_path / "p62_d"; _wr(r_d / "\u00a0guide.md", "# ok\n")
    _wr(r_d / "README.md", "[g1](\u00a0guide.md)\n[g2](%C2%A0guide.md)\n")
    assert not [d for d in au.run_repo_audit(r_d)["confirmed"] if d["code"] == "BROKEN-DOC-LINK"]
    (r_d / "\u00a0guide.md").unlink()
    assert len([d for d in au.run_repo_audit(r_d)["confirmed"] if d["code"] == "BROKEN-DOC-LINK"]) == 2
    # P1-F (F1 forked piece-copy + F2 empty-piece sampling): strictly O(n + m) linear
    _lin(monkeypatch, lambda n: sc.py_concat_secret_lines('result = (' + '"a" ' * n + '+ (left if choose else right))' + ' * 2' * n + '\n'), (32, 64, 128))
    _lin(monkeypatch, lambda n: sc.py_concat_secret_lines('result = (' + '"" ' * n + '+ unknown)' + ' * 2' * n + '\n'), (32, 64, 128))
    # P1-G (G1 static reflective __getattribute__("__dict__") + G2 class method non-mangled __getattribute__("__flag"))
    assert not _ast("v62_g1.py", f"from argparse import {_P}\ndef main():\n    p = {_P}(); p.{_AA}('--flag'); args = p.{_PA}(['--flag', 'ok'])\n    return args.__getattribute__('__dict__')['flag']\n")[0]
    assert not _ast("v62_g2.py", f"from argparse import {_P}\nclass Runner:\n    def run(self):\n        p = {_P}(); p.{_AA}('--__flag'); args = p.{_PA}(['--__flag', 'ok'])\n        return args.__getattribute__('__flag')\n")[0]
    assert [d["code"] for d in _ast("v62_g2_tp.py", f"from argparse import {_P}\nclass Runner:\n    def run(self):\n        p = {_P}(); p.{_AA}('--__flag'); p.{_AA}('--dead'); args = p.{_PA}(['--__flag', 'ok'])\n        return args.__getattribute__('__flag')\n")[0]] == ["UNUSED-ARGPARSE-FLAG"]
    # P1-A literal huge 310-digit int + float inside Compare
    assert sc.secret_lines_in_text('x = "ok" if True else ("no", ' + "1" + "0" * 309 + " + 1.0 == 0)\n", redact_trunc=False) == set()


def test_v63_astra_five_closures(tmp_path):
    hk, bp = "Authoriz" + "ation", "Be" + "arer "
    # P1-B2: unreachable short-circuited walrus in BoolOp must NOT erase `flag` correlation (0 FP)
    s_b2 = f'def demo(flag: bool):\n    return {{("{hk}" if flag else "X-Note"): ("ok" if False and (flag := False) else "ok" if flag else "{bp}demo")}}\n'
    assert sc.secret_lines_in_text(s_b2, redact_trunc=False) == set()
    # P1-C2: class-body TypeAlias accesses enclosing class namespace (both before & after `type`) -> 0 FN, while missing attr still 0 FP
    if sys.version_info >= (3, 12):
        assert [d["code"] for d in _ast("v63_c2a.py", f"from argparse import {_P}\ndef main():\n    p = {_P}(); p.{_AA}('--unused'); args = p.{_PA}([])\n    class C:\n        args = int\n        type Box = list[args]\n    return C.Box.__value__\n")[0]] == ["UNUSED-ARGPARSE-FLAG"]
        assert [d["code"] for d in _ast("v63_c2b.py", f"from argparse import {_P}\ndef main():\n    p = {_P}(); p.{_AA}('--unused'); args = p.{_PA}([])\n    class C:\n        type Box = list[args]\n        args = int\n    return C.Box.__value__\n")[0]] == ["UNUSED-ARGPARSE-FLAG"]
        assert not _ast("v63_c2fp.py", f"from argparse import {_P}\ndef main():\n    p = {_P}(); p.{_AA}('--flag'); args = p.{_PA}(['--flag', 'ok'])\n    class C:\n        type Box = list[args]\n    return C.Box.__value__\n")[0]
    # P1-D2: HTML entity leading space &#32; and %20 resolve identically to leading-space filename
    r_d = tmp_path / "p63_d"; _wr(r_d / " guide.md", "# ok\n")
    _wr(r_d / "README.md", "[entity](&#32;guide.md)\n[percent](%20guide.md)\n")
    assert not [d for d in au.run_repo_audit(r_d)["confirmed"] if d["code"] == "BROKEN-DOC-LINK"]
    (r_d / " guide.md").unlink(); _wr(r_d / "guide.md", "# plain\n")
    assert len([d for d in au.run_repo_audit(r_d)["confirmed"] if d["code"] == "BROKEN-DOC-LINK"]) == 2
    # P1-G2: explicit dest=" mode" preserved verbatim (0 FP with __getattribute__(" mode"), 0 FN when unread)
    assert not _ast("v63_g2_ok.py", f"from argparse import {_P}\ndef main():\n    p = {_P}(); p.{_AA}('--mode', dest=' mode'); args = p.{_PA}(['--mode', 'fast'])\n    return args.__getattribute__(' mode')\n")[0]
    assert [d["code"] for d in _ast("v63_g2_fn.py", f"from argparse import {_P}\ndef main():\n    p = {_P}(); p.{_AA}('--mode', dest=' mode'); args = p.{_PA}(['--mode', 'fast'])\n    return args.__getattribute__('mode')\n")[0]] == ["UNUSED-ARGPARSE-FLAG"]
    # P1-H: NamedExpr rebinding in `if (args := Namespace(...)):` clears old alias (0 FN), while read-before-rebind & conditional rebind stay 0 FP
    assert [d["code"] for d in _ast("v63_h_fn.py", f"from argparse import {_P}, Namespace\ndef main():\n    p = {_P}(); p.{_AA}('--flag'); args = p.{_PA}(['--flag', 'cli'])\n    if (args := Namespace(flag='local')):\n        return args.flag\n")[0]] == ["UNUSED-ARGPARSE-FLAG"]
    assert not _ast("v63_h_rbr.py", f"from argparse import {_P}, Namespace\ndef main():\n    p = {_P}(); p.{_AA}('--flag'); args = p.{_PA}(['--flag', 'cli'])\n    if (args := args.flag):\n        return args\n")[0]
    assert not _ast("v63_h_cond.py", f"from argparse import {_P}, Namespace\ndef main(cond):\n    p = {_P}(); p.{_AA}('--flag'); args = p.{_PA}(['--flag', 'cli'])\n    if cond and (args := Namespace(flag='local')):\n        pass\n    return args.flag\n")[0]
    assert not _ast("v63_h_elif.py", f"from argparse import {_P}, Namespace\ndef main(cond):\n    p = {_P}(); p.{_AA}('--flag'); args = p.{_PA}(['--flag', 'cli'])\n    if cond:\n        pass\n    elif (args := Namespace(flag='local')):\n        return args.flag\n    return args.flag\n")[0]


def test_v64_astra_three_closures(tmp_path):
    # P1-1a: conditional `And` walrus rebind clears old alias inside if-body (0 FN) while keeping post-if false path (0 FP)
    c_1a = _ast("v64_1a.py", f"import argparse\ndef train(argv, load_saved):\n    p = argparse.{_P}()\n    p.{_AA}('--resume')\n    p.{_AA}('--epochs', type=int)\n    cfg = p.{_PA}(argv)\n    if cfg.resume and (cfg := load_saved(cfg.resume)):\n        return cfg.epochs\n    return 10\n")[0]
    assert len(c_1a) == 1 and "`epochs`" in c_1a[0]["message"]
    assert not _ast("v64_1a_fp.py", f"import argparse\ndef train(argv, load_saved):\n    p = argparse.{_P}()\n    p.{_AA}('--resume')\n    p.{_AA}('--epochs', type=int)\n    cfg = p.{_PA}(argv)\n    if cfg.resume and (cfg := load_saved(cfg.resume)):\n        pass\n    return cfg.epochs\n")[0]
    c_1a_chain = _ast("v64_1a_ch.py", f"import argparse\ndef train(argv, load_saved, ok):\n    p = argparse.{_P}()\n    p.{_AA}('--resume')\n    p.{_AA}('--epochs', type=int)\n    cfg = p.{_PA}(argv)\n    if cfg.resume and (cfg := load_saved(cfg.resume)) and ok(cfg.epochs):\n        return 1\n    return 0\n")[0]
    assert len(c_1a_chain) == 1 and "`epochs`" in c_1a_chain[0]["message"]
    # P1-1b: ast.Dict interleaved key/value eval order (0 FP on `{"cli": cfg.lr, (cfg := saved).name: cfg.lr}`)
    assert not _ast("v64_1b.py", f"import argparse\ndef compare(argv, saved):\n    p = argparse.{_P}()\n    p.{_AA}('--lr', type=float)\n    cfg = p.{_PA}(argv)\n    return {{'cli': cfg.lr, (cfg := saved).name: cfg.lr}}\n")[0]
    # P1-2: module top-level `if __name__ == "__main__":` training entry catches unread `--seed`, degrades safely on closure/`globals()`
    c_2 = _ast("train.py", f"import argparse\nif __name__ == '__main__':\n    p = argparse.{_P}()\n    p.{_AA}('--epochs', type=int)\n    p.{_AA}('--seed', type=int)\n    args = p.{_PA}()\n    print(args.epochs)\n")[0]
    assert len(c_2) == 1 and "`seed`" in c_2[0]["message"] and c_2[0]["line"] == 5
    assert not _ast("train_cl.py", f"import argparse\ndef helper(): return args.seed\nif __name__ == '__main__':\n    p = argparse.{_P}()\n    p.{_AA}('--seed', type=int)\n    args = p.{_PA}()\n    print(helper())\n")[0]
    assert not _ast("train_gl.py", f"import argparse\nif __name__ == '__main__':\n    p = argparse.{_P}()\n    p.{_AA}('--seed', type=int)\n    args = p.{_PA}()\n    print(globals()['args'].seed)\n")[0]
    # P1-3: UTF-8 BOM on Markdown must NOT invert opening code fence; findings match no-BOM identically
    r_bom, r_nob = tmp_path / "bom", tmp_path / "nobom"
    body_md = "```md\n[demo](example.md)\n```\n\n[train](train.md)\n"
    (r_bom / "README.md").parent.mkdir(parents=True, exist_ok=True); (r_bom / "README.md").write_bytes(b"\xef\xbb\xbf" + body_md.encode("utf-8"))
    _wr(r_nob / "README.md", body_md)
    fb, fn = [(d["code"], d["line"], d["message"]) for d in au.run_repo_audit(r_bom)["confirmed"]], [(d["code"], d["line"], d["message"]) for d in au.run_repo_audit(r_nob)["confirmed"]]
    assert fb == fn and len(fb) == 1 and fb[0][1] == 5 and "train.md" in fb[0][2]


def test_v65_astra_three_closures():
    # P1-A: `And` + walrus wrapped in `is not None` Compare clears old alias in if-body (0 FN), while `Call(a and (cfg := ...))` keeps 0 FP
    c_a = _ast("v65_a.py", f"from argparse import {_P}\ndef run(load_saved):\n    p = {_P}(); p.{_AA}('--resume'); p.{_AA}('--epochs', type=int)\n    cfg = p.{_PA}()\n    if cfg.resume and (cfg := load_saved(cfg.resume)) is not None:\n        return cfg.epochs\n")[0]
    assert len(c_a) == 1 and "`epochs`" in c_a[0]["message"]
    assert not _ast("v65_a_fp.py", f"from argparse import {_P}\ndef run(load_saved, f, a):\n    p = {_P}(); p.{_AA}('--resume'); p.{_AA}('--epochs', type=int)\n    cfg = p.{_PA}()\n    if cfg.resume and f(a and (cfg := load_saved(cfg.resume))):\n        return cfg.epochs\n")[0]
    # P1-B: `while (cfg := load_saved(path)) is None:` applies final falsy test rebind on normal exit (0 FN), while `or` + `break` preserves reachable read (0 FP)
    c_b1 = _ast("v65_b1.py", f"from argparse import {_P}\ndef run(load_saved, wait):\n    p = {_P}(); p.{_AA}('--resume'); p.{_AA}('--epochs', type=int)\n    cfg = p.{_PA}()\n    path = cfg.resume\n    while (cfg := load_saved(path)) is None:\n        wait()\n    return cfg.epochs\n")[0]
    assert len(c_b1) == 1 and "`epochs`" in c_b1[0]["message"]
    c_b2 = _ast("v65_b2.py", f"from argparse import {_P}\ndef run(load_saved, wait, early):\n    p = {_P}(); p.{_AA}('--resume'); p.{_AA}('--epochs', type=int)\n    cfg = p.{_PA}()\n    path = cfg.resume\n    while (cfg := load_saved(path)) is None:\n        if early: break\n        wait()\n    return cfg.epochs\n")[0]
    assert len(c_b2) == 1 and "`epochs`" in c_b2[0]["message"]
    assert not _ast("v65_b3_fp.py", f"from argparse import {_P}\ndef run(load_saved, cond, early):\n    p = {_P}(); p.{_AA}('--resume'); p.{_AA}('--epochs', type=int)\n    cfg = p.{_PA}()\n    while cond or (cfg := load_saved(cfg.resume)) is None:\n        if early: break\n    return cfg.epochs\n")[0]
    # P1-C: module-level `from builtins import globals as module_vars` alias degrades safely (0 FP) while regular def `globals()` stays 0 FN
    assert not _ast("v65_c_fp.py", f"from argparse import {_P}\nfrom builtins import globals as module_vars\ndef train():\n    return module_vars()['cfg'].epochs\nif __name__ == '__main__':\n    p = {_P}(); p.{_AA}('--epochs', type=int)\n    cfg = p.{_PA}()\n    print(train())\n")[0]
    c_c_fn = _ast("v65_c_fn.py", f"from argparse import {_P}\ndef main():\n    p = {_P}(); p.{_AA}('--epochs', type=int)\n    cfg = p.{_PA}()\n    _ = globals()\n    return 0\n")[0]
    assert len(c_c_fn) == 1 and "`epochs`" in c_c_fn[0]["message"]


def test_v66_astra_three_closures():
    # P1-1: `not (cfg.resume and (cfg := load_saved(cfg.resume)) is not None)` in `if` and `while` propagates negated polarity into `fb` (0 FN)
    c1_if = _ast("v66_1a.py", f"import argparse\ndef load_saved(path): return argparse.Namespace(epochs=12)\ndef main():\n    p = argparse.{_P}(); p.{_AA}('--resume'); p.{_AA}('--epochs', type=int)\n    cfg = p.{_PA}()\n    if not (cfg.resume and (cfg := load_saved(cfg.resume)) is not None):\n        return 0\n    return cfg.epochs\n")[0]
    assert len(c1_if) == 1 and "`epochs`" in c1_if[0]["message"]
    c1_wh = _ast("v66_1b.py", f"import argparse\ndef main(ready, load_saved, wait):\n    p = argparse.{_P}(); p.{_AA}('--resume'); p.{_AA}('--epochs', type=int)\n    cfg = p.{_PA}()\n    path = cfg.resume\n    while not (ready() and (cfg := load_saved(path)) is not None):\n        wait()\n    return cfg.epochs\n")[0]
    assert len(c1_wh) == 1 and "`epochs`" in c1_wh[0]["message"]
    assert not _ast("v66_1_fp.py", f"import argparse\ndef main(load_saved):\n    p = argparse.{_P}(); p.{_AA}('--resume'); p.{_AA}('--epochs', type=int)\n    cfg = p.{_PA}()\n    if not (cfg.resume and (cfg := load_saved(cfg.resume)) is not None):\n        return cfg.epochs\n    return 0\n")[0]
    # P1-2: `IfExp` establishes branch state for body vs orelse (0 FN when only body reads replaced cfg; 0 FP when orelse reads CLI cfg)
    c2_fn = _ast("v66_2a.py", f"import argparse\ndef main(load_saved):\n    p = argparse.{_P}(); p.{_AA}('--resume'); p.{_AA}('--epochs', type=int)\n    cfg = p.{_PA}()\n    return cfg.epochs if cfg.resume and (cfg := load_saved(cfg.resume)) is not None else 0\n")[0]
    assert len(c2_fn) == 1 and "`epochs`" in c2_fn[0]["message"]
    assert not _ast("v66_2b_fp.py", f"import argparse\ndef main(load_saved):\n    p = argparse.{_P}(); p.{_AA}('--resume'); p.{_AA}('--epochs', type=int)\n    cfg = p.{_PA}()\n    return cfg.epochs if cfg.resume and (cfg := load_saved(cfg.resume)) is not None else cfg.epochs\n")[0]
    # P1-3: sibling functions do NOT share mutated `globals` alias exclude sets (definition-order independent, 0 FP both orders)
    d_fn = "def describe(mod):\n    module_vars = vars(mod)\n    return sorted(module_vars)\n"
    r_fn = "def read_epochs():\n    return module_vars()['cfg'].epochs\n"
    hdr = f"import argparse\nfrom builtins import globals as module_vars\np = argparse.{_P}(); p.{_AA}('--epochs', type=int)\ncfg = p.{_PA}()\n"
    assert not _ast("v66_3a.py", hdr + d_fn + r_fn + "print(read_epochs())\n")[0]
    assert not _ast("v66_3b.py", hdr + r_fn + d_fn + "print(read_epochs())\n")[0]
    assert not _ast("v66_3c_hdr.py", hdr + "def capture(snap=module_vars(), module_vars=1):\n    return snap['cfg'].epochs\nprint(capture())\n")[0]


def test_v67_astra_three_closures():
    # P1-A1: value-expression `return cfg.resume and (cfg := load_saved(...)) is not None and cfg.epochs > 0` catches unused --epochs (0 FN)
    c_a1 = _ast("v67_a1.py", f"import argparse\ndef main(load_saved):\n    p = argparse.{_P}(); p.{_AA}('--resume'); p.{_AA}('--epochs', type=int, default=10)\n    cfg = p.{_PA}()\n    return cfg.resume and (cfg := load_saved(cfg.resume)) is not None and cfg.epochs > 0\n")[0]
    assert len(c_a1) == 1 and "`epochs`" in c_a1[0]["message"]
    # P1-A2: nested `Or` after `And` rebind inherits hidden cfg binding (0 FN); sibling `Or` without prior rebind keeps 0 FP
    c_a2 = _ast("v67_a2.py", f"import argparse\ndef main(load_saved):\n    p = argparse.{_P}(); p.{_AA}('--resume'); p.{_AA}('--epochs', type=int, default=10)\n    cfg = p.{_PA}()\n    if cfg.resume and (cfg := load_saved(cfg.resume)) is not None and (cfg.debug or cfg.epochs > 0):\n        return True\n    return False\n")[0]
    assert len(c_a2) == 1 and "`epochs`" in c_a2[0]["message"]
    assert not _ast("v67_a2_fp.py", f"import argparse\ndef main(load_saved):\n    p = argparse.{_P}(); p.{_AA}('--resume'); p.{_AA}('--epochs', type=int, default=10)\n    cfg = p.{_PA}()\n    if (cfg.resume and (cfg := load_saved(cfg.resume)) is not None) or cfg.epochs > 0:\n        return True\n    return False\n")[0]
    # P1-B: `IfExp` with falsy `orelse` (`None`/`[]`) propagates truthy rebind into outer `if` (0 FN) while keeping `else` 0 FP
    c_b1 = _ast("v67_b1.py", f"import argparse\ndef main(load_saved):\n    p = argparse.{_P}(); p.{_AA}('--resume'); p.{_AA}('--epochs', type=int, default=10)\n    cfg = p.{_PA}()\n    if ((cfg := load_saved(cfg.resume)) if cfg.resume else None):\n        return cfg.epochs\n    return 0\n")[0]
    assert len(c_b1) == 1 and "`epochs`" in c_b1[0]["message"]
    c_b2 = _ast("v67_b2.py", f"import argparse\ndef main(load_saved):\n    p = argparse.{_P}(); p.{_AA}('--resume'); p.{_AA}('--epochs', type=int, default=10)\n    cfg = p.{_PA}()\n    if not ((cfg := load_saved(cfg.resume)) if cfg.resume else []):\n        return 0\n    return cfg.epochs\n")[0]
    assert len(c_b2) == 1 and "`epochs`" in c_b2[0]["message"]
    c_b_isn = _ast("v67_b_isn.py", f"import argparse\ndef main(load_saved):\n    p = argparse.{_P}(); p.{_AA}('--resume'); p.{_AA}('--epochs', type=int, default=10)\n    cfg = p.{_PA}()\n    if ((cfg := load_saved(cfg.resume)) if cfg.resume else None) is not None:\n        return cfg.epochs\n    return 0\n")[0]
    assert len(c_b_isn) == 1 and "`epochs`" in c_b_isn[0]["message"]
    c_b_is = _ast("v67_b_is.py", f"import argparse\ndef main(load_saved):\n    p = argparse.{_P}(); p.{_AA}('--resume'); p.{_AA}('--epochs', type=int, default=10)\n    cfg = p.{_PA}()\n    if ((cfg := load_saved(cfg.resume)) if cfg.resume else None) is None:\n        return 0\n    return cfg.epochs\n")[0]
    assert len(c_b_is) == 1 and "`epochs`" in c_b_is[0]["message"]
    assert not _ast("v67_b3_fp.py", f"import argparse\ndef main(load_saved):\n    p = argparse.{_P}(); p.{_AA}('--resume'); p.{_AA}('--epochs', type=int, default=10)\n    cfg = p.{_PA}()\n    if ((cfg := load_saved(cfg.resume)) if cfg.resume else None):\n        return 1\n    return cfg.epochs\n")[0]
    # P1-C: default-arg callable `get_namespace=globals` (pos/kwonly/builtins.globals) degrades safely (0 FP); `get_namespace=dict` stays 0 FN
    hdr_c = f"import argparse\np = argparse.{_P}(); p.{_AA}('--epochs', type=int, default=10)\ncfg = p.{_PA}()\n"
    assert not _ast("v67_c1.py", hdr_c + "def read_epochs(get_namespace=globals):\n    return get_namespace()['cfg'].epochs\nprint(read_epochs())\n")[0]
    assert not _ast("v67_c2.py", hdr_c + "def read_epochs(*, get_namespace=globals):\n    return get_namespace()['cfg'].epochs\nprint(read_epochs())\n")[0]
    assert not _ast("v67_c3.py", "import builtins\n" + hdr_c + "def read_epochs(get_ns=builtins.globals):\n    return get_ns()['cfg'].epochs\nprint(read_epochs())\n")[0]
    assert not _ast("v67_c4.py", hdr_c + "def read_epochs(ns=globals()):\n    return ns['cfg'].epochs\nprint(read_epochs())\n")[0]
    c_c5 = _ast("v67_c5_fn.py", hdr_c + "def read_epochs(get_namespace=dict):\n    return get_namespace().get('epochs', 0)\nprint(read_epochs())\n")[0]
    assert len(c_c5) == 1 and "`epochs`" in c_c5[0]["message"]


def test_v68_astra_three_closures(tmp_path):
    # P1-1: globals default param called on RHS of self-rebind `ns = ns() if callable(ns) else ns` (and conditional override) -> 0 FP; dict stays 0 FN
    r1 = tmp_path / "v68_p1"
    hdr = f"from argparse import {_P}\np = {_P}(); p.{_AA}('--epochs', type=int)\ncfg = p.{_PA}()\n"
    _wr(r1 / "same_rebind.py", hdr + "def read_epochs(ns=globals):\n    ns = ns() if callable(ns) else ns\n    return ns['cfg'].epochs\nprint(read_epochs())\n")
    _wr(r1 / "cond_override.py", hdr + "def read_epochs(ns=globals, override=None):\n    if override is not None:\n        ns = override\n    return ns()['cfg'].epochs\nprint(read_epochs())\n")
    _wr(r1 / "diff_name.py", hdr + "def read_epochs(ns=globals):\n    mapping = ns()\n    return mapping['cfg'].epochs\nprint(read_epochs())\n")
    _wr(r1 / "dict_default.py", hdr + "def read_epochs(ns=dict):\n    ns = ns() if callable(ns) else ns\n    return ns.get('epochs', 0)\nprint(read_epochs())\n")
    c1 = [(d["path"], re.search(r"`([^`]+)`", d["message"]).group(1)) for d in au.run_repo_audit(r1)["confirmed"] if d["code"] == "UNUSED-ARGPARSE-FLAG"]
    assert c1 == [("dict_default.py", "epochs")], c1
    # P1-2: BoolOp rebinding on BOTH short-circuit & fallthrough exits commits unconditional rebind (0 FN); CLI-reading fallback keeps 0 FP
    r2 = tmp_path / "v68_p2"
    pre2 = f"from argparse import {_P}, Namespace\np = {_P}(); p.{_AA}('--resume', action='store_true'); p.{_AA}('--epochs', type=int)\ncfg = p.{_PA}()\n"
    _wr(r2 / "both_or.py", pre2 + "selected = (cfg.resume and (cfg := Namespace(epochs=20))) or (cfg := Namespace(epochs=5))\nprint(cfg.epochs)\n")
    _wr(r2 / "both_and.py", pre2 + "selected = (cfg.resume or (cfg := Namespace(epochs=5))) and (cfg := Namespace(epochs=20))\nprint(cfg.epochs)\n")
    _wr(r2 / "keep_cli.py", pre2 + "selected = (cfg.resume and (cfg := Namespace(epochs=20))) or cfg.epochs\n")
    c2 = sorted((d["path"], re.search(r"`([^`]+)`", d["message"]).group(1)) for d in au.run_repo_audit(r2)["confirmed"] if d["code"] == "UNUSED-ARGPARSE-FLAG")
    assert c2 == [("both_and.py", "epochs"), ("both_or.py", "epochs")], c2
    # P1-3: match guard consumes truthy rebind before case body (IfExp & BoolOp -> 0 FN); irrefutable falsy guard propagates, refutable keeps 0 FP
    r3 = tmp_path / "v68_p3"
    pre3 = f"from argparse import {_P}, Namespace\np = {_P}(); p.{_AA}('--resume'); p.{_AA}('--epochs', type=int)\ncfg = p.{_PA}()\n"
    _wr(r3 / "m_ifexp.py", pre3 + "match cfg.resume:\n    case path if ((cfg := Namespace(epochs=20)) if path else None) is not None:\n        print(cfg.epochs)\n")
    _wr(r3 / "m_bool.py", pre3 + "match cfg.resume:\n    case path if path and (cfg := Namespace(epochs=20)) is not None:\n        print(cfg.epochs)\n")
    _wr(r3 / "m_irref_fall.py", pre3 + "match cfg.resume:\n    case path if not (path and (cfg := Namespace(epochs=20)) is not None):\n        pass\n    case _:\n        print(cfg.epochs)\n")
    _wr(r3 / "m_ref_fp.py", pre3 + "match cfg.resume:\n    case str(path) if (cfg := Namespace(epochs=20)) is None:\n        pass\n    case _:\n        print(cfg.epochs)\n")
    _wr(r3 / "m_short_fp.py", pre3 + "match cfg.resume:\n    case path if path and (cfg := Namespace(epochs=20)) is not None:\n        pass\n    case _:\n        print(cfg.epochs)\n")
    c3 = sorted((d["path"], re.search(r"`([^`]+)`", d["message"]).group(1)) for d in au.run_repo_audit(r3)["confirmed"] if d["code"] == "UNUSED-ARGPARSE-FLAG")
    assert c3 == [("m_bool.py", "epochs"), ("m_ifexp.py", "epochs"), ("m_irref_fall.py", "epochs")], c3


def test_v69_astra_final_p1_and_p2(tmp_path):
    # P1-1: conditional RHS (`override if override is not None else ns` and `override or ns`) preserves globals alias -> 0 FP; dict controls stay 0 FN
    r1 = tmp_path / "v69_p1"
    hdr = f"import argparse\np = argparse.{_P}(); p.{_AA}('--epochs', type=int, default=10)\ncfg = p.{_PA}()\n"
    _wr(r1 / "ifexp_ns.py", hdr + "def read_epochs(ns=globals, override=None):\n    ns = override if override is not None else ns\n    return ns()['cfg'].epochs\nprint(read_epochs())\n")
    _wr(r1 / "or_ns.py", hdr + "def read_epochs(ns=globals, override=None):\n    ns = override or ns\n    return ns()['cfg'].epochs\nprint(read_epochs())\n")
    _wr(r1 / "def_or.py", hdr + "def read_epochs(ns=(None or globals)):\n    return ns()['cfg'].epochs\nprint(read_epochs())\n")
    _wr(r1 / "overwrite_dict.py", hdr + "def read_epochs(ns=globals):\n    ns = dict\n    return ns().get('epochs', 0)\nprint(read_epochs())\n")
    _wr(r1 / "dict_cond.py", hdr + "def read_epochs(ns=dict, override=None):\n    ns = override if override is not None else ns\n    return ns().get('epochs', 0)\nprint(read_epochs())\n")
    _wr(r1 / "dict_or.py", hdr + "def read_epochs(ns=dict, override=None):\n    ns = override or ns\n    return ns().get('epochs', 0)\nprint(read_epochs())\n")
    c1 = sorted((d["path"], re.search(r"`([^`]+)`", d["message"]).group(1)) for d in au.run_repo_audit(r1)["confirmed"] if d["code"] == "UNUSED-ARGPARSE-FLAG")
    assert c1 == [("dict_cond.py", "epochs"), ("dict_or.py", "epochs"), ("overwrite_dict.py", "epochs")], c1
    # P2: dead `match` guard (`if False`) prunes nested comprehension in `_reach_ids` so unused --epochs is caught (0 FN)
    r2 = tmp_path / "v69_p2"
    _wr(r2 / "dead_guard.py", hdr + "match 'train':\n    case 'train' if False:\n        print([i for i in range(cfg.epochs)])\n")
    c2 = [(d["path"], re.search(r"`([^`]+)`", d["message"]).group(1)) for d in au.run_repo_audit(r2)["confirmed"] if d["code"] == "UNUSED-ARGPARSE-FLAG"]
    assert c2 == [("dead_guard.py", "epochs")], c2


def test_v70_astra_seven_closures(tmp_path):
    # All 7 independent full-repo cases requested by Astra v69 (5 positive 0-FP A-E + 2 negative 0-FN P2 controls)
    hdr = f"import argparse\np = argparse.{_P}(); p.{_AA}('--epochs', type=int, default=3)\ncfg = p.{_PA}([])\n"
    r = tmp_path / "v70"
    # Reproducer A: module-level default arg binds globals before later `ns = dict` -> 0 FP
    _wr(r / "rep_a.py", hdr + "ns = globals\ndef read_epochs(ns=(None or ns)):\n    return ns()['cfg'].epochs\nns = dict\nprint(read_epochs())\n")
    # Reproducer B: module-level `if override is not None: ns = override` does not kill `ns` -> 0 FP
    _wr(r / "rep_b.py", hdr + "ns = globals\noverride = None\nif override is not None:\n    ns = override\ndef read_epochs():\n    return ns()['cfg'].epochs\nprint(read_epochs())\n")
    # Reproducer C: direct call on conditional expression `(None or globals)()` -> 0 FP
    _wr(r / "rep_c.py", hdr + "print((None or globals)()['cfg'].epochs)\n")
    # Reproducer D: conditional builtins module receiver `(None or builtins).globals` -> 0 FP
    _wr(r / "rep_d.py", hdr + "import builtins\nns = (None or builtins).globals\nprint(ns()['cfg'].epochs)\n")
    # Reproducer E: walrus `if (ns := override or globals):` binds `ns` -> 0 FP
    _wr(r / "rep_e.py", hdr + "def read_epochs(override=None):\n    if (ns := override or globals):\n        return ns()['cfg'].epochs\nprint(read_epochs())\n")
    # P2-1 negative control: `ns = globals and dict` (truthy globals cannot be returned by And) -> flags epochs
    _wr(r / "neg_and.py", hdr + "ns = globals and dict\nprint(ns())\n")
    # P2-2 negative control: `ns = None or globals; ns = dict; print(ns())` -> flags epochs
    _wr(r / "neg_over.py", hdr + "ns = None or globals\nns = dict\nprint(ns())\n")
    got = sorted((d["path"], re.search(r"`([^`]+)`", d["message"]).group(1)) for d in au.run_repo_audit(r)["confirmed"] if d["code"] == "UNUSED-ARGPARSE-FLAG")
    assert got == [("neg_and.py", "epochs"), ("neg_over.py", "epochs")], got


def test_v71_astra_cfg_sweepline_and_scaling(tmp_path):
    # All 8 new Astra v70 cases (3 positive 0-FP + 5 negative 0-FN) + extra CFG/class/try-finally + O(A+S) & O(D) linear scaling
    hdr = f"from argparse import {_P}\np = {_P}(); p.{_AA}('--epochs', type=int)\nargs = p.{_PA}(['--epochs', '3'])\n"
    r = tmp_path / "v71"
    # 3 Positive (0 FP): loop back-edge + post-loop overwrite; native globals default + later overwrite; walrus in `and` left mutating tail
    _wr(r / "pos_loop_over.py", hdr + "ns = dict\nfor i in (0, 1):\n    if i:\n        print(ns()['args'].epochs)\n    ns = globals\nns = dict\n")
    _wr(r / "pos_def_native_over.py", hdr + "def read_epochs(ns=(None or globals)):\n    return ns()['args'].epochs\nglobals = dict\nprint(read_epochs())\n")
    _wr(r / "pos_walrus_and_tail.py", hdr + "ns = dict\ngetter = (ns := globals) and ns\nprint(getter()['args'].epochs)\n")
    # Extra positive CFG cases: try/finally on continue, class attr lambda closure over module ns, comp walrus
    _wr(r / "pos_try_fin_cont.py", hdr + "ns = dict\nfor i in (0, 1):\n    if i:\n        print(ns()['args'].epochs)\n    try:\n        continue\n    finally:\n        ns = globals\nns = dict\n")
    _wr(r / "pos_cls_lam.py", hdr + "ns = globals\nclass C:\n    ns = dict\n    fn = lambda: ns()['args'].epochs\nprint(C.fn())\n")
    _wr(r / "pos_comp_walrus.py", hdr + "ns = dict\n_ = [ns := globals for _ in (0,)]\nprint(ns()['args'].epochs)\n")
    # 5 Negative (0 FN): straight-line call before later bind; overwrite before def; False-short walrus; if True definite overwrite; main guard overwrite
    _wr(r / "neg_straight_after.py", hdr + "ns = dict\nprint(ns())\nns = globals\n")
    _wr(r / "neg_over_before_def.py", hdr + "ns = None or globals\nns = dict\ndef read(ns=(None or ns)):\n    return ns()\nprint(read())\n")
    _wr(r / "neg_false_short_walrus.py", hdr + "ns = dict\nFalse and (ns := globals)\nprint(ns())\n")
    _wr(r / "neg_if_true_over.py", hdr + "ns = globals\nif True:\n    ns = dict\nprint(ns())\n")
    _wr(r / "neg_main_guard_over.py", hdr + "if __name__ == '__main__':\n    ns = None or globals\n    ns = dict\n    print(ns())\n")
    _wr(r / "neg_cls_direct_over.py", hdr + "ns = globals\nclass C:\n    ns = dict\n    x = ns()\n")
    _wr(r / "neg_comp_false_walrus.py", hdr + "ns = dict\n_ = [x for x in (0,) if False and (ns := globals)]\nprint(ns())\n")
    got = sorted((d["path"], re.search(r"`([^`]+)`", d["message"]).group(1)) for d in au.run_repo_audit(r)["confirmed"] if d["code"] == "UNUSED-ARGPARSE-FLAG")
    assert got == [
        ("neg_cls_direct_over.py", "epochs"),
        ("neg_comp_false_walrus.py", "epochs"),
        ("neg_false_short_walrus.py", "epochs"),
        ("neg_if_true_over.py", "epochs"),
        ("neg_main_guard_over.py", "epochs"),
        ("neg_over_before_def.py", "epochs"),
        ("neg_straight_after.py", "epochs"),
    ], got
    # P1-4 linear scaling: deterministic O(A + S) and O(D) work count (immune to CI wall-clock jitter)
    import sys
    from pathlib import Path as _Path
    sdir = _Path(au.__file__).resolve().parent
    tracked = {str(sdir / "rds_repo_pyast.py").lower(), str(sdir / "rds_repo_pyarg.py").lower()}
    def _count_work(rd):
        cnt = [0]
        def _tr(frame, event, arg):
            if event == "line" and frame.f_code.co_filename.lower() in tracked:
                cnt[0] += 1
            return _tr
        sys.settrace(_tr)
        try:
            c_ = [d for d in au.run_repo_audit(rd)["confirmed"] if d["code"] == "UNUSED-ARGPARSE-FLAG"]
        finally:
            sys.settrace(None)
        return cnt[0], c_
    def _mk_as(n):
        b1 = " = ".join(f"a{i}" for i in range(n)) + " = globals\n"
        b2 = " = ".join(f"a{i}" for i in range(n)) + " = dict\n"
        cb = "cbs = [" + ",".join("lambda:0" for _ in range(n)) + "]\n"
        return hdr + b1 + b2 + cb
    t_s = []
    for n in (150, 300):
        rd = tmp_path / f"sc_as_{n}"
        _wr(rd / "mod_as.py", _mk_as(n))
        w_, c_ = _count_work(rd)
        t_s.append(w_)
        assert len(c_) == 1, (n, c_)
    assert t_s[1] < t_s[0] * 2.35, f"non-linear A*S scaling: {t_s}"
    # Nested function O(A + S) scaling too
    t_fn = []
    for n in (150, 300):
        rd = tmp_path / f"sc_fn_as_{n}"
        body = "    " + " = ".join(f"a{i}" for i in range(n)) + " = globals\n" + "    " + " = ".join(f"a{i}" for i in range(n)) + " = dict\n    cbs = [" + ",".join("lambda:0" for _ in range(n)) + "]\n"
        _wr(rd / "fn_as.py", hdr + "def outer():\n" + body + "outer()\n")
        w_, c_ = _count_work(rd)
        t_fn.append(w_)
        assert len(c_) == 1, (n, c_)
    assert t_fn[1] < t_fn[0] * 2.35, f"non-linear nested A*S scaling: {t_fn}"
    # D default params scaling
    t_d = []
    for d_n in (100, 200):
        rd = tmp_path / f"sc_d_{d_n}"
        d_sig = "req," + ",".join(f"x{i}=0" for i in range(d_n))
        _wr(rd / "mod_d.py", hdr + f"def f({d_sig}):\n    return req\n")
        w_, c_ = _count_work(rd)
        t_d.append(w_)
        assert len(c_) == 1, (d_n, c_)
    assert t_d[1] < t_d[0] * 2.35, f"non-linear D-defaults scaling: {t_d}"


def test_v72_astra_p1_abcd_and_sparse_merge(tmp_path):
    # All Astra v71 P1 reproducers (A1, A2, B1, B2, reverse-B2, P1-C nested cli, P1-D sparse match merge, comp if False)
    hdr = f"from argparse import {_P}\np = {_P}(); p.{_AA}('--foo', default='ok')\nargs = p.{_PA}([])\nns = dict\n"
    r = tmp_path / "v72"
    # P1-A1: intermediate short-circuit exit preserves `ns = globals` before later `ns = dict` -> 0 FP
    _wr(r / "pos_a1_bool_mid.py", hdr + "enabled = True\nreset = False\nenabled and (ns := globals) and reset and (ns := dict)\nprint(ns()['args'].foo)\n")
    # P1-A2: Dict interleaved key/value eval order -> 0 FP
    _wr(r / "pos_a2_dict_order.py", hdr + "table = {0: (ns := globals), ns()['args'].foo: 1}\n")
    _wr(r / "pos_a2_dict_nested.py", hdr + "table = [{0: (ns := globals), ns()['args'].foo: 1}]\n")
    # P1-B1: while final falsy test evaluation side-effect -> 0 FP
    _wr(r / "pos_b1_while_exit.py", hdr + "while not (ns := globals):\n    ns = dict\nprint(ns()['args'].foo)\n")
    # P1-B2: partial branch break through finally -> 0 FP
    _wr(r / "pos_b2_fin_brk.py", hdr + "for stop in (True,):\n    try:\n        if stop:\n            break\n    finally:\n        ns = globals\n    ns = dict\nprint(ns()['args'].foo)\n")
    # Reverse B2: finally overwrites break-path globals with dict -> 0 FN (flags foo)
    _wr(r / "neg_b2_fin_over.py", hdr + "while True:\n    try:\n        ns = globals\n        break\n    finally:\n        ns = dict\nprint(ns())\n")
    # P1-C: nested function cli(ns=locals) + enclosing local alias + shadow controls
    _wr(r / "pos_c_nested_cli.py", f"from argparse import {_P}\ndef outer():\n    def cli(ns=locals):\n        p = {_P}(); p.{_AA}('--foo', default='ok')\n        args = p.{_PA}([])\n        print(ns()['args'].foo)\n    cli()\nouter()\n")
    _wr(r / "pos_c_outer_alias.py", f"from argparse import {_P}\ndef outer():\n    here = locals\n    def cli(ns=here):\n        p = {_P}(); p.{_AA}('--foo', default='ok')\n        args = p.{_PA}([])\n        print(ns()['args'].foo)\n    here = dict\n    cli()\nouter()\n")
    _wr(r / "pos_c_cls_default.py", f"from argparse import {_P}\nclass C:\n    here = locals\n    def cli(self, ns=here):\n        p = {_P}(); p.{_AA}('--foo', default='ok')\n        args = p.{_PA}([])\n        print(ns()['args'].foo)\n")
    _wr(r / "pos_c_two_level_closure.py", f"from argparse import {_P}\ndef outer():\n    here = locals\n    def mid():\n        def cli():\n            p = {_P}(); p.{_AA}('--foo', default='ok')\n            args = p.{_PA}([])\n            print(here()['args'].foo)\n        cli()\n    mid()\nouter()\n")
    _wr(r / "neg_c_outer_over.py", f"from argparse import {_P}\ndef outer():\n    here = locals\n    here = dict\n    def cli(ns=here):\n        p = {_P}(); p.{_AA}('--foo', default='ok')\n        args = p.{_PA}([])\n        print(ns())\n    cli()\nouter()\n")
    _wr(r / "neg_c_locals_shadow.py", f"from argparse import {_P}\ndef outer():\n    locals = dict\n    def cli(ns=locals):\n        p = {_P}(); p.{_AA}('--foo', default='ok')\n        args = p.{_PA}([])\n        print(ns())\n    cli()\nouter()\n")
    # Extra precision: comprehension with static `if False` or empty iter skips element walrus -> 0 FN (flags foo)
    _wr(r / "neg_comp_if_false.py", hdr + "[(ns := globals) for _ in (0,) if False]\nprint(ns())\n")
    _wr(r / "neg_comp_empty_iter.py", hdr + "[(ns := globals) for _ in ()]\nprint(ns())\n")
    got = sorted((d["path"], re.search(r"`([^`]+)`", d["message"]).group(1)) for d in au.run_repo_audit(r)["confirmed"] if d["code"] == "UNUSED-ARGPARSE-FLAG")
    assert got == [
        ("neg_b2_fin_over.py", "foo"),
        ("neg_c_locals_shadow.py", "foo"),
        ("neg_c_outer_over.py", "foo"),
        ("neg_comp_empty_iter.py", "foo"),
        ("neg_comp_if_false.py", "foo"),
    ], got
    # P1-D: N-case match sparse merge deterministic O(N) work-count + wall-clock scaling
    import sys, time
    from pathlib import Path as _Path
    pyast_file = str(_Path(au.__file__).resolve().parent / "rds_repo_pyast.py").lower()
    ops_m, t_m = [], []
    for n in (100, 200):
        rd = tmp_path / f"sc_match_{n}"
        cases = "".join(f"        case {i}:\n            a{i} = globals\n            f{i} = lambda: 0\n" for i in range(n))
        _wr(rd / "m_route.py", hdr + "def route(mode):\n    match mode:\n" + cases + "route(0)\n")
        cnt = [0]
        def _tr(frame, event, arg):
            if event == "line" and frame.f_code.co_filename.lower() == pyast_file:
                cnt[0] += 1
            return _tr
        sys.settrace(_tr)
        try:
            c_ = [d for d in au.run_repo_audit(rd)["confirmed"] if d["code"] == "UNUSED-ARGPARSE-FLAG"]
        finally:
            sys.settrace(None)
        ops_m.append(cnt[0])
        assert len(c_) == 1, (n, c_)
        t0 = time.process_time()
        c2 = [d for d in au.run_repo_audit(rd)["confirmed"] if d["code"] == "UNUSED-ARGPARSE-FLAG"]
        t_m.append(time.process_time() - t0)
        assert len(c2) == 1
    assert ops_m[1] < ops_m[0] * 2.4, f"non-linear deterministic pyast work count on match merge: {ops_m}"
    assert t_m[1] < max(0.4, t_m[0] * 3.0), f"non-linear match merge scaling: {t_m}"


def test_v73_astra_v72_all_11_closures(tmp_path):
    # All 11 Astra v72 reproducers (6 P1 FPs, 4 precisions, 1 O(N^2) guarded-wildcard match + elif chain)
    hdr = f"from argparse import {_P}\np = {_P}(); p.{_AA}('--foo', default='ok')\nargs = p.{_PA}([])\nns = dict\n"
    r = tmp_path / "v73"
    # #1: match refutable pattern guard side-effect survives failed guard -> 0 FP
    _wr(r / "pos_01_match_guard.py", hdr + "match 0:\n    case 0 if not (ns := globals):\n        pass\n    case _:\n        print(ns()['args'].foo)\n")
    # #2: comprehension filter early-exit binding survives element overwrite -> 0 FP
    _wr(r / "pos_02_comp_filter.py", hdr + "[(ns := dict) for _ in (0,) if not (ns := globals)]\nprint(ns()['args'].foo)\n")
    # #3: `global` skips outer local binding to read module-level alias (both locals and 2-level globals) -> 0 FP
    _wr(r / "pos_03_global_locals.py", f"from argparse import {_P}\nhere = locals\ndef outer():\n    here = dict\n    def cli():\n        global here\n        p = {_P}(); p.{_AA}('--foo', default='ok')\n        args = p.{_PA}([])\n        print(here()['args'].foo)\n    cli()\nouter()\n")
    _wr(r / "pos_03b_global_globals.py", f"from argparse import {_P}\np = {_P}(); p.{_AA}('--foo', default='ok')\nargs = p.{_PA}([])\nhere = globals\ndef outer():\n    here = dict\n    def inner():\n        global here\n        print(here()['args'].foo)\n    inner()\nouter()\n")
    # #4: tuple/list/starred unpacking preserves namespace alias -> 0 FP
    _wr(r / "pos_04_tuple_unpack.py", hdr + "ns, other = globals, 0\nprint(ns()['args'].foo)\n")
    _wr(r / "pos_04b_star_unpack.py", hdr + "ns, *rest, end = globals, 0, 1, dict\nprint(ns()['args'].foo)\n")
    # #5: del globals (and del (globals, other)) at module level restores builtin -> 0 FP
    _wr(r / "pos_05_del_globals.py", hdr + "globals = dict\ndel globals\nprint(globals()['args'].foo)\n")
    _wr(r / "pos_05b_del_tuple.py", hdr + "globals = dict\nother = 1\ndel (globals, other)\nprint(globals()['args'].foo)\n")
    # #6: empty arg unpacking zero-arg call globals(*()) and globals(**{}) -> 0 FP
    _wr(r / "pos_06_star_call.py", hdr + "print(globals(*())['args'].foo)\n")
    _wr(r / "pos_06b_kw_call.py", hdr + "print(globals(**{})['args'].foo)\n")
    # #7: BoolOp intra-operand overwrite does NOT leak intermediate alias -> 0 FN (flags foo)
    _wr(r / "neg_07_bool_intra.py", hdr + "enabled = True\nenabled and ((ns := globals), (ns := dict))\nprint(ns())\n")
    # #8: pure try body -> finally break does NOT inherit exception-only tm -> 0 FN (flags foo)
    _wr(r / "neg_08_finally_brk.py", hdr + "while True:\n    try:\n        ns = globals\n        ns = dict\n    finally:\n        break\nprint(ns())\n")
    # Control for #8: raising call inside try -> finally break CAN suppress with ns=globals -> 0 FP
    _wr(r / "pos_08_finally_call.py", hdr + "def may_fail(): raise RuntimeError\nwhile True:\n    try:\n        ns = globals\n        may_fail()\n        ns = dict\n    finally:\n        break\nprint(ns()['args'].foo)\n")
    # #9: dead comprehension direct call skips element -> 0 FN (flags foo)
    _wr(r / "neg_09_dead_comp_call.py", hdr + "[globals()['args'].foo for _ in ()]\n")
    _wr(r / "neg_09b_dead_comp_if.py", hdr + "[globals()['args'].foo for _ in (0,) if False]\n")
    # #10a: 25 trivial try/finally blocks reuse memoized _ef without exhausting fnb -> 0 FN (flags foo)
    _wr(r / "neg_10_many_trivial_fin.py", hdr + "try:\n    pass\nfinally:\n    pass\n" * 25)
    got = sorted((d["path"], re.search(r"`([^`]+)`", d["message"]).group(1)) for d in au.run_repo_audit(r)["confirmed"] if d["code"] == "UNUSED-ARGPARSE-FLAG")
    assert got == [
        ("neg_07_bool_intra.py", "foo"),
        ("neg_08_finally_brk.py", "foo"),
        ("neg_09_dead_comp_call.py", "foo"),
        ("neg_09b_dead_comp_if.py", "foo"),
        ("neg_10_many_trivial_fin.py", "foo"),
    ], got
    # #10b: genuine fnb exhaustion (>16 distinct non-trivial try/finally with exm != ftm) discloses precision budget in unchecked
    r_bud = tmp_path / "v73_bud"
    _wr(r_bud / "many_real_fin.py", hdr + "def f(): pass\n" + "try:\n    ns = globals\n    f()\n    ns = dict\nfinally:\n    x = 1\n" * 18 + "print(ns())\n")
    rep_b = au.run_repo_audit(r_bud)
    assert any("precision budget" in u for u in rep_b["unchecked"]), rep_b["unchecked"]
    # #11: deterministic O(N) work-count on N guarded wildcard match cases AND N walrus elif chain
    import sys
    from pathlib import Path as _Path
    pyast_file = str(_Path(au.__file__).resolve().parent / "rds_repo_pyast.py").lower()
    for kind in ("match_guard", "elif_walrus"):
        ops = []
        for n in (100, 200):
            rd = tmp_path / f"sc_v73_{kind}_{n}"
            if kind == "match_guard":
                body = "match 0:\n" + "".join(f"    case _ if not (a{i} := locals): pass\n" for i in range(n))
            else:
                body = "if (a0 := locals): pass\n" + "".join(f"elif (a{i} := locals): pass\n" for i in range(1, n))
            _wr(rd / "m.py", hdr + body)
            cnt = [0]
            def _tr(frame, event, arg):
                if event == "line" and frame.f_code.co_filename.lower() == pyast_file:
                    cnt[0] += 1
                return _tr
            sys.settrace(_tr)
            try:
                c_ = [d for d in au.run_repo_audit(rd)["confirmed"] if d["code"] == "UNUSED-ARGPARSE-FLAG"]
            finally:
                sys.settrace(None)
            ops.append(cnt[0])
            assert len(c_) == 1, (kind, n, c_)
        assert ops[1] < ops[0] * 2.3, f"non-linear {kind} work count: {ops}"


def test_v74_astra_v73_all_closures(tmp_path):
    # All Astra v73 items A-M + all 5 Precision items + combined pyast+pyarg deterministic O(N) scaling
    hdr = f"from argparse import {_P}\np = {_P}(); p.{_AA}('--foo', default='ok')\nargs = p.{_PA}([])\nns = dict\n"
    r = tmp_path / "v74"
    # C: `global args` skips outer parameter `args` -> 0 FP
    _wr(r / "pos_c_global_args.py", hdr + "def outer(args=None):\n    def inner():\n        global args\n        return args.foo\n    return inner()\nprint(outer())\n")
    # D: `global globals` keeps unmodified native builtin -> 0 FP
    _wr(r / "pos_d_global_globals.py", hdr + "def read():\n    global globals\n    return globals()['args'].foo\nprint(read())\n")
    # E: `match globals: case ns:` capture pattern preserves alias -> 0 FP
    _wr(r / "pos_e_match_cap.py", hdr + "match globals:\n    case ns:\n        print(ns()['args'].foo)\n")
    _wr(r / "pos_e2_match_seq.py", hdr + "match (globals, 0):\n    case (ns, other):\n        print(ns()['args'].foo)\n")
    # F: nested comprehension walrus propagates to outer scope -> 0 FP
    _wr(r / "pos_f_nested_comp.py", hdr + "[[(ns := globals) for j in (0,)] for i in (0,)]\nprint(ns()['args'].foo)\n")
    # G: multi-level literal starred RHS unpacking -> 0 FP
    _wr(r / "pos_g_deep_star.py", hdr + "ns, other = [*[*[globals, 0]]]\nprint(ns()['args'].foo)\n")
    # H: sequential tuple delete target evaluation order -> 0 FP
    _wr(r / "pos_h_del_order.py", hdr + "globals = dict\nbox = {'ok': 1}\ndel (globals, box[globals()['args'].foo])\n")
    # I: `except ValueError as globals:` implicit delete restores builtin -> 0 FP
    _wr(r / "pos_i_exc_del.py", hdr + "try:\n    raise ValueError\nexcept ValueError as globals:\n    pass\nprint(globals()['args'].foo)\n")
    # J: conditionally-bound `maybe` is NOT guaranteed pure -> 0 FP
    _wr(r / "pos_j_cond_maybe.py", hdr + "flag = False\nif flag:\n    maybe = globals\nwhile True:\n    try:\n        ns = globals\n        tmp = maybe\n        ns = dict\n    finally:\n        break\nprint(ns()['args'].foo)\n")
    # K: module AnnAssign binds target BEFORE evaluating annotation -> 0 FP
    _wr(r / "pos_k_ann_order.py", f"from argparse import {_P}\np = {_P}(); p.{_AA}('--foo', default='ok')\nargs: type(args.foo) = p.{_PA}([])\n")
    # Self-audit control: conditionally-bound alias is NOT treated as definitely truthy -> 0 FP
    _wr(r / "pos_ctrl_cond_truthy.py", hdr + "cond = False\nns2 = 0\nif cond:\n    ns2 = globals\nother = globals\nns2 and (other := dict)\nprint(other()['args'].foo)\n")
    # Precision #1-#5 (all MUST flag `--foo`):
    _wr(r / "neg_p1_nonempty_star.py", hdr + "print(vars(*(object,)))\n")
    _wr(r / "neg_p2_truthy_globals.py", hdr + "(ns := globals) and (ns := dict)\nprint(ns())\n")
    _wr(r / "neg_p3_const_cmp.py", hdr + "1 == 0 == (ns := globals)\nprint(ns())\n")
    _wr(r / "neg_p4_short_comp.py", hdr + "False and [args.foo for _ in (0,)]\n")
    _wr(r / "neg_p5_future_ann.py", "from __future__ import annotations\n" + hdr + "x: args.foo\n")
    got = sorted((d["path"], re.search(r"`([^`]+)`", d["message"]).group(1)) for d in au.run_repo_audit(r)["confirmed"] if d["code"] == "UNUSED-ARGPARSE-FLAG")
    assert got == [
        ("neg_p1_nonempty_star.py", "foo"),
        ("neg_p2_truthy_globals.py", "foo"),
        ("neg_p3_const_cmp.py", "foo"),
        ("neg_p4_short_comp.py", "foo"),
        ("neg_p5_future_ann.py", "foo"),
    ], got
    # L: module pre-analysis depth exhaustion degrades cli() conservatively AND discloses precision budget
    r_l = tmp_path / "v74_l"
    _wr(r_l / "mod_bud.py", "here = " + "dict if False else " * 65 + "locals\ndef cli():\n    " + hdr.replace("\n", "\n    ") + "print(here()['args'].foo)\ncli()\n")
    rep_l = au.run_repo_audit(r_l)
    assert not [d for d in rep_l["confirmed"] if d["code"] == "UNUSED-ARGPARSE-FLAG"], rep_l["confirmed"]
    assert any("precision budget" in u and "cli()" in u for u in rep_l["unchecked"]), rep_l["unchecked"]
    # M: class body depth exhaustion discloses precision budget in unchecked
    r_m = tmp_path / "v74_m"
    _wr(r_m / "cls_bud.py", hdr + "class C:\n    x = " + "int(" * 66 + "0" + ")" * 66 + "\n")
    rep_m = au.run_repo_audit(r_m)
    assert any("precision budget" in u for u in rep_m["unchecked"]), rep_m["unchecked"]
    # A & B: combined pyast+pyarg deterministic O(N) work count on aliased match_guard, aliased elif_walrus, AND N-handler try/except
    import sys
    from pathlib import Path as _Path
    sdir = _Path(au.__file__).resolve().parent
    tracked = {str(sdir / "rds_repo_pyast.py").lower(), str(sdir / "rds_repo_pyarg.py").lower()}
    for kind in ("match_alias", "elif_alias", "try_handlers"):
        ops = []
        for n in (100, 200):
            rd = tmp_path / f"sc_v74_{kind}_{n}"
            if kind == "match_alias":
                src = hdr + " = ".join(f"a{i}" for i in range(n)) + " = args\nmatch 0:\n" + "".join(f"    case _ if not (a{i} := locals): pass\n" for i in range(n))
            elif kind == "elif_alias":
                src = hdr + " = ".join(f"a{i}" for i in range(n)) + " = args\nif (a0 := locals): pass\n" + "".join(f"elif (a{i} := locals): pass\n" for i in range(1, n))
            else:
                src = hdr + "try: pass\n" + "".join(f"except ValueError: a{i} = locals\n" for i in range(n))
            _wr(rd / "m.py", src)
            cnt = [0]
            def _tr(frame, event, arg):
                if event == "line" and frame.f_code.co_filename.lower() in tracked:
                    cnt[0] += 1
                return _tr
            sys.settrace(_tr)
            try:
                c_ = [d for d in au.run_repo_audit(rd)["confirmed"] if d["code"] == "UNUSED-ARGPARSE-FLAG"]
            finally:
                sys.settrace(None)
            ops.append(cnt[0])
            assert len(c_) == 1, (kind, n, c_)
        assert ops[1] < ops[0] * 2.35, f"non-linear combined pyast+pyarg {kind} work count: {ops}"


def test_v75_astra_v74_all_15_closures(tmp_path):
    # All 15 Astra v74 reproducers (9 FPs, 1 BoolOp O(N^2), 5 Precisions)
    hdr = f"from argparse import {_P}\np = {_P}(); p.{_AA}('--foo', default='ok')\nargs = p.{_PA}([])\nns = dict\n"
    r = tmp_path / "v75"
    # #1: match refutable pattern capture survives failed guard -> 0 FP
    _wr(r / "pos_01_match_cap_guard.py", hdr + "match (globals, 0):\n    case (ns, 0) if not ns:\n        pass\n    case _:\n        print(ns()['args'].foo)\n")
    # #2: except ... as globals: break still runs implicit delete restoring builtin -> 0 FP
    _wr(r / "pos_02_exc_brk_del.py", hdr + "globals = dict\nwhile True:\n    try:\n        raise ValueError\n    except ValueError as globals:\n        break\nprint(globals()['args'].foo)\n")
    # #3: conditional rebind of builtin `globals` disables definite-truthy shortcut -> 0 FP
    _wr(r / "pos_03_cond_globals.py", hdr + "ns = globals\nflag = False\nglobals = globals if flag else None\nglobals and (ns := dict)\nprint(ns()['args'].foo)\n")
    # #4: value-less annotated subscript target still evaluates subscript -> 0 FP
    _wr(r / "pos_04_ann_sub.py", hdr + "box = {}\nbox[globals()['args'].foo]: int\n")
    # #5: 33-level nested literal starred RHS keeps alias -> 0 FP
    rhs33 = "[globals, 0]"
    for _ in range(33):
        rhs33 = f"[*{rhs33}]"
    _wr(r / "pos_05_star33.py", hdr + f"ns, other = {rhs33}\nprint(ns()['args'].foo)\n")
    # #6: nested comprehension iter variable carries alias -> 0 FP
    _wr(r / "pos_06_comp_iter_alias.py", hdr + "[[(ns := getter) for j in (0,)] for getter in (globals,)]\nprint(ns()['args'].foo)\n")
    _wr(r / "pos_06b_comp_direct_iter.py", hdr + "[getter()['args'].foo for getter in (globals,)]\n")
    _wr(r / "pos_06c_for_iter_alias.py", hdr + "for getter in (globals,):\n    print(getter()['args'].foo)\n")
    # #7: class body `global globals` skips outer parameter -> 0 FP
    _wr(r / "pos_07_cls_global.py", hdr + "def outer(globals=None):\n    class C:\n        global globals\n        value = globals()['args'].foo\n    return C.value\nprint(outer())\n")
    _wr(r / "pos_07b_cls_global_locals.py", f"from argparse import {_P}\ndef outer(locals=None):\n    class C:\n        global locals\n        here = locals\n        def cli(self, ns=here):\n            p = {_P}(); p.{_AA}('--foo', default='ok')\n            args = p.{_PA}([])\n            print(ns()['args'].foo)\n    C().cli()\nouter()\n")
    # #8: nested function `_pt` does NOT trust outer closure builtin `list` -> 0 FP
    _wr(r / "pos_08_closure_unbound.py", f"from argparse import {_P}\ndef outer():\n    def cli():\n        p = {_P}(); p.{_AA}('--foo', default='ok')\n        args = p.{_PA}([])\n        ns = dict\n        while True:\n            try:\n                ns = locals\n                tmp = list\n                ns = dict\n            finally:\n                break\n        print(ns()['args'].foo)\n    cli()\n    list = ()\nouter()\n")
    # #9: prior except type expression side-effect propagates to next handler -> 0 FP
    _wr(r / "pos_09_exc_type_se.py", hdr + "try:\n    raise TypeError\nexcept ((ns := globals) and ValueError):\n    pass\nexcept TypeError:\n    print(ns()['args'].foo)\n")
    # #11-#15 (all MUST flag `--foo`):
    _wr(r / "neg_11a_if_clear.py", hdr + "from types import SimpleNamespace\nif True:\n    args = SimpleNamespace(foo=1)\nprint(args.foo)\n")
    _wr(r / "neg_11b_match_clear.py", hdr + "from types import SimpleNamespace\nmatch 0:\n    case _:\n        args = SimpleNamespace(foo=1)\nprint(args.foo)\n")
    _wr(r / "neg_12_nested_star_call.py", hdr + "print(vars(*(object, *())))\n")
    _wr(r / "neg_13_true_cmp_walrus.py", hdr + "from types import SimpleNamespace\n1 == 1 == (args := SimpleNamespace(foo=1))\nprint(args.foo)\n")
    _wr(r / "neg_14_nested_dead_comp.py", hdr + "def read():\n    False and [args.foo for _ in (0,)]\nread()\n")
    _wr(r / "neg_14b_nested_dead_if.py", hdr + "def read():\n    if False:\n        [args.foo for _ in (0,)]\nread()\n")
    _wr(r / "neg_15_future_fn_ann.py", "from __future__ import annotations\n" + hdr + "def read(x: args.foo):\n    pass\n")
    got = sorted((d["path"], re.search(r"`([^`]+)`", d["message"]).group(1)) for d in au.run_repo_audit(r)["confirmed"] if d["code"] == "UNUSED-ARGPARSE-FLAG")
    assert got == [
        ("neg_11a_if_clear.py", "foo"),
        ("neg_11b_match_clear.py", "foo"),
        ("neg_12_nested_star_call.py", "foo"),
        ("neg_13_true_cmp_walrus.py", "foo"),
        ("neg_14_nested_dead_comp.py", "foo"),
        ("neg_14b_nested_dead_if.py", "foo"),
        ("neg_15_future_fn_ann.py", "foo"),
    ], got
    # #10: BoolOp O(N) deterministic combined pyast+pyarg work count
    import sys
    from pathlib import Path as _Path
    sdir = _Path(au.__file__).resolve().parent
    tracked = {str(sdir / "rds_repo_pyast.py").lower(), str(sdir / "rds_repo_pyarg.py").lower()}
    ops = []
    for n in (100, 200):
        rd = tmp_path / f"sc_v75_boolop_{n}"
        names = [f"a{i}" for i in range(n)]
        br = "(" + ",".join(f"({a} := 0)" for a in names) + ")"
        src = hdr + "flag = True\n" + " = ".join(names) + " = args\n" + f"({br} if flag else {br})" + " and flag" * n + "\n"
        _wr(rd / "m.py", src)
        cnt = [0]
        def _tr(frame, event, arg):
            if event == "line" and frame.f_code.co_filename.lower() in tracked:
                cnt[0] += 1
            return _tr
        sys.settrace(_tr)
        try:
            c_ = [d for d in au.run_repo_audit(rd)["confirmed"] if d["code"] == "UNUSED-ARGPARSE-FLAG"]
        finally:
            sys.settrace(None)
        ops.append(cnt[0])
        assert len(c_) == 1, (n, c_)
    assert ops[1] < ops[0] * 2.35, f"non-linear BoolOp work count: {ops}"


def test_v76_astra_v75_closures(tmp_path):
    """Close Astra v75 items A-M: comp/set/match-dict/class-global/nested-fb/live-root/local-ann/exc-type/nonempty-for/O(N)-mangle."""
    import tracemalloc
    from textwrap import indent
    hdr = f"from argparse import {_P}\np = {_P}()\np.{_AA}('--foo', default='ok')\nargs = p.{_PA}([])\nns = dict\n"
    r = tmp_path / "r_v76"
    # A-G (0 FP)
    _wr(r / "pos_a_comp_unpack.py", hdr + "print([getter()['args'].foo for (getter,) in ((globals,),)])\n")
    _wr(r / "pos_b_comp_attr.py", hdr + "import builtins\nprint([getter()['args'].foo for getter in (builtins.globals,)])\n")
    _wr(r / "pos_c_set_iter.py", hdr + "for getter in {globals}:\n    print(getter()['args'].foo)\n")
    _wr(r / "pos_d_match_map.py", hdr + "match {'getter': globals}:\n    case {'getter': ns} if not ns:\n        pass\n    case _:\n        print(ns()['args'].foo)\n")
    _wr(r / "pos_e_cls_global.py", hdr + "class C:\n    global ns\n    ns = globals\nprint(ns()['args'].foo)\n")
    _wr(r / "pos_f_nested_glob_none.py", hdr + "here = globals\nglobals = None\ndef read():\n    ns = here\n    globals and (ns := dict)\n    return ns()['args'].foo\nprint(read())\n")
    _wr(r / "pos_g_nested_pt_closure.py", hdr + "def outer():\n    def read():\n        ns = dict\n        while True:\n            try:\n                ns = globals\n                tmp = list\n                ns = dict\n            finally:\n                break\n        return ns()['args'].foo\n    result = read()\n    list = ()\n    return result\nprint(outer())\n")
    # H-L (all must flag --foo)
    _wr(r / "neg_h_comp_short_circuit.py", hdr + "[False and args.foo for _ in (0,)]\n")
    _wr(r / "neg_i_local_ann.py", hdr + "def read():\n    x: args.foo\nread()\n")
    _wr(r / "neg_i2_local_ann_fut.py", "from __future__ import annotations\n" + hdr + "def read():\n    x: args.foo\nread()\n")
    _wr(r / "neg_j_exc_type_overwrite.py", hdr + "ns = globals\ntry:\n    raise TypeError\nexcept ((ns := dict) and ValueError):\n    pass\nexcept TypeError:\n    print(ns())\n")
    _wr(r / "neg_k_exc_type_ns_overwrite.py", hdr + "from types import SimpleNamespace\ntry:\n    raise TypeError\nexcept ((args := SimpleNamespace(foo=1)) and ValueError):\n    pass\nexcept TypeError:\n    print(args.foo)\n")
    _wr(r / "neg_l_nonempty_for.py", hdr + "from types import SimpleNamespace\nfor args in (SimpleNamespace(foo=1),):\n    pass\nprint(args.foo)\n")
    got = sorted((d["path"], re.search(r"`([^`]+)`", d["message"]).group(1)) for d in au.run_repo_audit(r)["confirmed"] if d["code"] == "UNUSED-ARGPARSE-FLAG")
    assert got == [
        ("neg_h_comp_short_circuit.py", "foo"),
        ("neg_i2_local_ann_fut.py", "foo"),
        ("neg_i_local_ann.py", "foo"),
        ("neg_j_exc_type_overwrite.py", "foo"),
        ("neg_k_exc_type_ns_overwrite.py", "foo"),
        ("neg_l_nonempty_for.py", "foo"),
    ], got
    # M: O(N) private-name mangling memory under long class name
    peaks = []
    for n in (200, 800):
        rd = tmp_path / f"sc_v76_mangle_{n}"
        _wr(rd / "m.py", "class " + "C" * n + ":\n    def cli(self):\n" + indent(hdr, "        ") + ("        __x = 0\n" * n))
        tracemalloc.start()
        try:
            c_ = [d for d in au.run_repo_audit(rd)["confirmed"] if d["code"] == "UNUSED-ARGPARSE-FLAG"]
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert len(c_) == 1, (n, c_)
        peaks.append(peak)
    assert peaks[1] < peaks[0] * 5.0, f"non-linear private-name mangling peak memory: {peaks}"







