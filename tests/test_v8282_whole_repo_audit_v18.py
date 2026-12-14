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


def _assert_4out(rep: dict, pack_p: Path, *toks: str) -> None:
    for ch in (json.dumps(rep), json.dumps(rds_repo_scrub.scrub_json_obj(rep)), rds_repo_audit.format_report_text(rep), pack_p.read_text(encoding="utf-8")):
        for tok in toks: assert tok not in ch


def _mock_pytest_stderr(monkeypatch: pytest.MonkeyPatch, msg: str) -> None:
    orig_run = subprocess.run
    def _run(cmd, *a, **kw):
        for t in cmd:
            if isinstance(t, str) and t.startswith("--junitxml="): (Path(t.split("=", 1)[1]).parent / "inv_ev.json").write_text('{"ran":[],"bad":1}', encoding="utf-8"); return subprocess.CompletedProcess(cmd, 1, stdout="", stderr=msg)
        if any("import pytest" in str(t) for t in cmd): return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return orig_run(cmd, *a, **kw)
    monkeypatch.setattr(subprocess, "run", _run)


def test_v18_overlap_anchor_auth_dict_concat_tokenerr_fn_redaction_and_linear_perf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    tail30 = "Q" * 30
    assert rds_repo_scrub._buf_has_secret(["AKI-", "AIza", tail30], is_test=False)
    assert rds_repo_scrub._buf_has_secret(["sk-1234567890-", "AIza", tail30], is_test=True)
    assert not rds_repo_scrub._buf_has_secret(["AKI-", "AIza", "1234567890" + "Q" * 20], is_test=True)
    assert rds_repo_scrub._buf_has_secret(["%20", "%73%6b%2d", "Q" * 24], is_test=False)
    assert rds_repo_scrub._buf_has_secret(["%41", "sk-", "Q" * 24], is_test=False)
    msg_200 = f"AssertionError: can't\n> TOK = \"AKI-\" \"AIza\" '{tail30}'\n" + "x" * 168
    assert msg_200[-200:].startswith(tail30) and tail30 not in rds_repo_scrub.scrub_streams("", msg_200)
    repo_ov = tmp_path / "v18_ov"; _write(repo_ov / "tests" / "test_ov_invariant.py", "def test_ok():\n    assert True\n")
    _mock_pytest_stderr(monkeypatch, msg_200)
    pack_ov = tmp_path / "v18_ov.md"; rep_ov = rds_repo_audit.run_repo_audit(repo_ov, run_invariants=True, pack_out=pack_ov); monkeypatch.undo()
    assert any(d["code"] == "INVARIANT-TEST-FAILED" for d in rep_ov["confirmed"]); _assert_4out(rep_ov, pack_ov, tail30)

    hdr_k, b_pfx, tok_a, tok_b = "Authoriz" + "ation", "Be" + "arer ", "AbCdEfGhIjKlMnO", "ZyXwVuTsRqPoNmL"
    repo_au = tmp_path / "v18_auth"
    _write(repo_au / "auth_concat.py", f'headers = {{"{hdr_k}": "{b_pfx}" \'{tok_a}\'}}\ntry: pass\nexcept Exception: pass\n')
    _write(repo_au / "auth_ml.py", f'headers = {{\n    "{hdr_k}": (\n        "{b_pfx}"\n        \'{tok_b}\'\n    )\n}}\ntry: pass\nexcept Exception: pass\n')
    _write(repo_au / "prose_ok.py", f'msg = "See {b_pfx}authentication. " "Also {b_pfx}documentation."\nheaders = {{"{hdr_k}": "{b_pfx}" + token}}\nother = {{"{hdr_k}": "Basic " "{tok_a}"}}\n')
    pack_au = tmp_path / "v18_auth.md"; rep_au = rds_repo_audit.run_repo_audit(repo_au, pack_out=pack_au)
    triples_au = {(d["code"], d["path"], d["line"]) for d in rep_au["confirmed"]}
    assert ("SECRET-TOKEN-LEAK", "auth_concat.py", 1) in triples_au
    assert {("SECRET-TOKEN-LEAK", "auth_ml.py", 2), ("SECRET-TOKEN-LEAK", "auth_ml.py", 3), ("SECRET-TOKEN-LEAK", "auth_ml.py", 4)} <= triples_au
    assert not any(d["path"] == "prose_ok.py" for d in rep_au["confirmed"])
    assert rds_repo_scrub.secret_lines_in_text(f'{hdr_k} = "{b_pfx}" \'{tok_a}\'\n') == {1}
    assert rds_repo_scrub.secret_lines_in_text(f'headers = {{"{hdr_k}": "{b_pfx}" "placeholder"}}\n', is_test=True) == set()
    _assert_4out(rep_au, pack_au, tok_a, tok_b)

    q24 = "Q" * 24
    bad_tok = f'x = """unclosed\nap.add_argument("--x-" "sk-"\n                "{q24}")\n'
    _h0, err_r0, is_ind0 = rds_repo_scrub._tok_concat_hits(bad_tok.splitlines(keepends=True), [0, 16, 45], 0, [0, 16, 45], is_test=False)
    assert err_r0 == 1 and is_ind0 is False and rds_repo_scrub.py_concat_secret_lines(bad_tok, is_test=False) == {2, 3}
    repo_te = tmp_path / "v18_te"; _write(repo_te / "bad_tok.py", bad_tok)
    pack_te = tmp_path / "v18_te.md"; rep_te = rds_repo_audit.run_repo_audit(repo_te, pack_out=pack_te)
    assert {(d["code"], d["path"], d["line"]) for d in rep_te["confirmed"] if d["path"] == "bad_tok.py"} == {("PYTHON-SYNTAX-ERROR", "bad_tok.py", 1), ("SECRET-TOKEN-LEAK", "bad_tok.py", 2), ("SECRET-TOKEN-LEAK", "bad_tok.py", 3)}
    _assert_4out(rep_te, pack_te, q24)

    r24, s24, t24, u24 = "R" * 24, "S" * 24, "T" * 24, "U" * 24
    fn_p, fn_c, fn_d, arg_t, fn_u = f"check_parity_hf_{q24}", f"check_causal_hf_{r24}", f"dup_helper_hf_{s24}", f"hf_{t24}", f"parse_hf_{u24}"
    dup_body = f"def {fn_d}(a, b):\n    x = a + b\n    y = x * 2\n    z = y - 1\n    w = z + a\n    u = w * b\n    return u\n"
    repo_fn = tmp_path / "v18_fn"
    _write(repo_fn / "parity_guard.py", f"import argparse\ndef {fn_p}(yr, yc):\n    if yr.requires_grad and yc.requires_grad:\n        return 0\n    return 1\n\ndef {fn_c}(y):\n    y.sum().backward()\n    return 0\n\ndef {fn_u}():\n    ap = argparse.ArgumentParser()\n    ap.add_argument('--unused')\n    args = ap.parse_args()\n    return 0\n\n" + dup_body)
    _write(repo_fn / "parity_guard2.py", dup_body); _write(repo_fn / "dup_arg_syn.py", f"# coding: {arg_t}\nx = 1\n")
    pack_fn = tmp_path / "v18_fn.md"; rep_fn = rds_repo_audit.run_repo_audit(repo_fn, pack_out=pack_fn)
    assert {"PARITY-SILENT-DETACH-SKIP", "CAUSAL-UNWEIGHTED-SUM", "DUPLICATE-HELPER"} <= {s["code"] for s in rep_fn["suspicions"]}
    assert any(d["code"] == "UNUSED-ARGPARSE-FLAG" and "<REDACTED_SECRET>" in d["message"] for d in rep_fn["confirmed"])
    assert any(d["code"] == "PYTHON-SYNTAX-ERROR" and "<REDACTED_SECRET>" in d["message"] for d in rep_fn["confirmed"])
    _assert_4out(rep_fn, pack_fn, q24, r24, s24, t24, u24)

    sub_src = f'headers["{hdr_k}"] = "{b_pfx}" "{tok_a}"\n'
    sub_ann = f'headers["{hdr_k}"]: str = "{b_pfx}" "{tok_a}"\n'
    sub_paren_ann = f'headers["{hdr_k}"]: (str) = "{b_pfx}" "{tok_a}"\n'
    esc_single = f'header = "{hdr_k}: Be\\x61rer {tok_a}"\n'
    assert rds_repo_scrub.secret_lines_in_text(sub_src) == {1} and tok_a not in rds_repo_scrub.scrub_secrets(sub_src)[0]
    assert rds_repo_scrub.secret_lines_in_text(sub_ann) == {1} and tok_a not in rds_repo_scrub.scrub_secrets(sub_ann)[0]
    for case in (sub_paren_ann, esc_single, f'tok = "sk\\x2d{q24}"\n', f'{hdr_k}: str = "{b_pfx}" "{tok_a}"\n', f'{hdr_k}: Optional[str] = "{b_pfx}" "{tok_a}"\n', f'{hdr_k}: Optional["str"] = "{b_pfx}" "{tok_a}"\n', f'{hdr_k}: ("str") = "{b_pfx}" "{tok_a}"\n', f'{hdr_k}: "str" | None = "{b_pfx}" "{tok_a}"\n', f'{hdr_k}: Annotated[str, Field(repr=False)] = "{b_pfx}" "{tok_a}"\n', f'{hdr_k} = ("{b_pfx}{tok_a}")\n', f'{hdr_k} = ("Be\\x61rer {tok_a}")\n', f'headers["{hdr_k}"] = ("{b_pfx}{tok_a}")\n'):
        assert rds_repo_scrub.secret_lines_in_text(case) == {1}, case
    for benign in (f'{hdr_k}: int = 1\nother = "{b_pfx}" "{tok_a}"\n', f'headers = {{"{hdr_k}": get_auth(), "other": "{b_pfx}" "{tok_a}"}}\n', f'headers["{hdr_k}"] = "{b_pfx}" + token\n', f'def f({hdr_k}: str, note="{b_pfx}authentication."):\n    pass\n', f'def f({hdr_k}: (str), note="{b_pfx}authentication."):\n    pass\n', f'def f({hdr_k}: Annotated[str, Field(repr=False)], note="{b_pfx}authentication."):\n    pass\n', f'def f({hdr_k}: Union[str, None], note="{b_pfx}authentication."):\n    pass\n', f'def f({hdr_k}: "str", note="{b_pfx}authentication."):\n    pass\n', 'msg = "See Be\\x61rer authentication."\n'):
        assert rds_repo_scrub.secret_lines_in_text(benign) == set(), benign
    repo_sub = tmp_path / "v19_sub"; _write(repo_sub / "auth.py", f"headers = {{}}\n{sub_src}try: pass\nexcept Exception: pass\n")
    pack_sub = tmp_path / "v19_sub.md"; rep_sub = rds_repo_audit.run_repo_audit(repo_sub, pack_out=pack_sub)
    assert rep_sub["ok"] is False and ("SECRET-TOKEN-LEAK", "auth.py", 2) in {(d["code"], d["path"], d["line"]) for d in rep_sub["confirmed"]}
    _assert_4out(rep_sub, pack_sub, tok_a)
    for idx_m, m_item in enumerate((sub_src, sub_ann, sub_paren_ann, esc_single, f'header = f"{hdr_k}: Be\\x61rer {tok_a}"\n', f'header = f"{{{{}}}} {hdr_k}: Be\\x61rer {tok_a}"\n', f'{hdr_k}: str = "Be%61rer {tok_a}"\n', f'headers["{hdr_k}"] = "{b_pfx}" + "{tok_a}"\n', f'headers["{hdr_k}"] = ("{b_pfx}") + "{tok_a}"\n', f'headers["{hdr_k}"] = saved = ("{b_pfx}") + "{tok_a}"\n', f'headers["{hdr_k}"] = (saved) = ("{b_pfx}") + "{tok_a}"\n', f'headers["{hdr_k}"] = cache[key()] = ("{b_pfx}") + "{tok_a}"\n', (f'headers["{hdr_k}"] = (saved := ("{b_pfx}") + "{tok_a}")\n', 182), (f'headers["{hdr_k}"] = "{b_pfx}" + (saved := "{tok_a}")\n', 182), (f'headers["{hdr_k}"] = ({hdr_k.lower()} := ("{b_pfx}") + "{tok_a}")\n', 182))):
        m_src, m_pad = m_item if isinstance(m_item, tuple) else (m_item, 183)
        msg_sub = m_src + "x" * m_pad
        assert msg_sub[-200:].startswith(tok_a) and tok_a not in rds_repo_scrub.scrub_streams("", msg_sub)[-200:]
        repo_si = tmp_path / f"v22_si_{idx_m}"; _write(repo_si / "tests" / "test_si_invariant.py", "def test_ok():\n    assert True\n")
        _mock_pytest_stderr(monkeypatch, msg_sub)
        pack_si = tmp_path / f"v22_si_{idx_m}.md"; rep_si = rds_repo_audit.run_repo_audit(repo_si, run_invariants=True, pack_out=pack_si); monkeypatch.undo()
        assert any(d["code"] == "INVARIANT-TEST-FAILED" for d in rep_si["confirmed"]); _assert_4out(rep_si, pack_si, tok_a)
    e_brk = f'E       AssertionError: [\nE       match ("sk-") + "{q24}":\n    case _: pass\n]\n'
    e_cmt = f'E       AssertionError: [\nE       match ("sk-") + "{q24}": # c\n    case _: pass\n]\n'
    for k_i, (k_src, pad, exp_ln) in enumerate(((f'def gen(): yield from ("sk-") + "{q24}"\n', 174, 1), (f'match ("sk-") + "{q24}":\n    case _: pass\n', 156, 1), (f'> match ("sk-") + "{q24}":\n    case _: pass\n', 156, 1), (f'E       match ("sk-") + "{q24}":\n    case _: pass\n', 156, 1), (f'key = "sk-" + (saved := "{q24}")\n', 173, 1), (e_brk, 154, 2), (e_cmt, 150, 2))):
        k_msg = k_src + "x" * pad
        assert k_msg[-200:].startswith(q24) and rds_repo_scrub.secret_lines_in_text(k_src) == {exp_ln} and q24 not in rds_repo_scrub.scrub_streams("", k_msg)[-200:]
        repo_k = tmp_path / f"v25_k_{k_i}"; _write(repo_k / "tests" / "test_k_invariant.py", "def test_ok():\n    assert True\n")
        _mock_pytest_stderr(monkeypatch, k_msg)
        pack_k = tmp_path / f"v25_k_{k_i}.md"; rep_k = rds_repo_audit.run_repo_audit(repo_k, run_invariants=True, pack_out=pack_k); monkeypatch.undo()
        assert any(d["code"] == "INVARIANT-TEST-FAILED" for d in rep_k["confirmed"]); _assert_4out(rep_k, pack_k, q24)
    fstr_line = 'key = f"sk-{\'%s\'}"\n' % q24
    unpack_line = f'_, ({hdr_k.lower()},) = 0, ("{b_pfx}" + "{tok_a}",)\n'
    for e_i, (e_src, e_tok, e_ln) in enumerate(((f'headers = {{}}\nheaders["{hdr_k}"] = "{b_pfx}" + (saved := "{tok_b}")\ntry: pass\nexcept Exception: pass\n', tok_b, 2), (fstr_line + "try: pass\nexcept Exception: pass\n", q24, 1), (unpack_line + "try: pass\nexcept Exception: pass\n", tok_a, 1))):
        repo_e2e = tmp_path / f"v30_e2e_{e_i}"; _write(repo_e2e / "auth.py", e_src)
        pack_e2e = tmp_path / f"v30_e2e_{e_i}.md"; rep_e2e = rds_repo_audit.run_repo_audit(repo_e2e, pack_out=pack_e2e)
        assert rep_e2e["ok"] is False and ("SECRET-TOKEN-LEAK", "auth.py", e_ln) in {(d["code"], d["path"], d["line"]) for d in rep_e2e["confirmed"]}; _assert_4out(rep_e2e, pack_e2e, e_tok)
    for ok_v30 in (f'headers["{hdr_k}"] = f"{b_pfx}{{\'{tok_a}\'}}"\n', f'key = f"sk-{{\'{q24}\'!s}}"\n', f'_, *rest, {hdr_k.lower()} = 0, 1, ("{b_pfx}" + "{tok_a}")\n'):
        assert rds_repo_scrub.secret_lines_in_text(ok_v30) == {1}, ok_v30
    for neg_v30 in (f'key = f"sk-{{\'{q24}\'!r}}"\n', f'E       match("sk-") + "{q24}" # :\n'):
        assert rds_repo_scrub.secret_lines_in_text(neg_v30) == set(), neg_v30
    map_src = f'mapping = {{\n    match("sk-") + "{q24}": 0,\n}}\n'
    assert rds_repo_scrub.secret_lines_in_text(map_src) == set() and rds_repo_scrub.secret_lines_in_text(map_src[:-2]) == set()
    snip_m, red_m = rds_repo_audit.rds_repo_pack._snippet(tmp_path, "a.py", 2, text_cache={"a.py": map_src})
    assert red_m == 0 and q24 in snip_m
    repo_map = tmp_path / "v29_map"; _write(repo_map / "m.py", "try: pass\nexcept Exception: pass\n" + map_src)
    pack_map = tmp_path / "v29_map.md"; rep_map = rds_repo_audit.run_repo_audit(repo_map, pack_out=pack_map)
    assert rep_map["ok"] is True and rep_map["pack"]["redacted_count"] == 0 and q24 in pack_map.read_text(encoding="utf-8")
    for ok_s in (f'>>> match ("sk-") + "{q24}":\n', f'E   >   match ("sk-") + "{q24}":\n', f'match("sk-") + "{q24}":\n    case _: pass\n', f'tok = (saved := "sk-") + "{q24}"\n', f'headers["{hdr_k}"] = (saved := "{b_pfx}") + "{tok_a}"\n', f'headers["{hdr_k}"] = (cache[key()]) = ("{b_pfx}") + "{tok_a}"\n', f'headers["{hdr_k}"] = get_h()["x"] = ("{b_pfx}") + "{tok_a}"\n', f'headers["{hdr_k}"] = (a := (b := ("{b_pfx}") + "{tok_a}"))\n', f'h = {{"{hdr_k}": (saved := ("{b_pfx}") + "{tok_a}")}}\n'):
        assert rds_repo_scrub.secret_lines_in_text(ok_s) == {1}, ok_s
    for neg_s in (f'tok = match("sk-") + "{q24}"\n', f'x = {{"v": match("sk-") + "{q24}"}}\n', f'mapping = {{\n    match("sk-") + "{q24}": 0,\n}}\n', f'mapping = {{\n    match("sk-") + "{q24}": 0,\n}}\nx = """unclosed\n', f'match("sk-") + "{q24}"\n', f'> match("sk-") + "{q24}"\n', f'E       match("sk-") + "{q24}"\n', f'E("sk-") + "{q24}"\n', f'E = match("sk-") + "{q24}"\n', f'E + match("sk-") + "{q24}"\n', f'headers["{hdr_k}"] = (saved)\nother = "{b_pfx}" "{tok_a}"\n', f'headers["{hdr_k}"] = (saved) = ("{b_pfx}") + token\n', f'headers["{hdr_k}"] = cache[key()] = ("{b_pfx}") + token\n', f'headers["{hdr_k}"] = cache[key()]\nother = ("{b_pfx}") + "{tok_a}"\n', f'headers["{hdr_k}"] = get_auth(x=("{b_pfx}") + "{tok_a}")\n', f'headers["{hdr_k}"] = (saved := ("{b_pfx}") + token)\n', f'headers["{hdr_k}"] = (saved := get_auth("{b_pfx}" "{tok_a}"))\n', f'headers["{hdr_k}"] = get_auth(x := ("{b_pfx}") + "{tok_a}")\n', f'headers["{hdr_k}"] = (a, b := ("{b_pfx}") + "{tok_a}")\n'):
        assert rds_repo_scrub.secret_lines_in_text(neg_s) == set(), neg_s
    assert rds_repo_scrub._dec_py_str(f'f"{{{{}}}} {hdr_k}: Be\\x61rer {tok_a}"') == f"{{}} {hdr_k}: {b_pfx}{tok_a}"
    assert rds_repo_scrub._dec_py_str(f'f"{b_pfx}{{tok}}"') == f"{b_pfx}{{tok}}"
    assert rds_repo_scrub._dec_py_str(r'"\x"') == r"\x" and rds_repo_scrub.secret_lines_in_text('x = "\\x"\n') == set()
    assert rds_repo_scrub._dec_py_str(r'rf"{{}} Be\x61rer"') == r"{} Be\x61rer"
    assert rds_repo_scrub.secret_lines_in_text(f'tok = ("sk-") + "{q24}"\n') == {1}
    assert rds_repo_scrub.secret_lines_in_text(f'headers["{hdr_k}"] = ("{b_pfx}") + token\n') == set()
    assert rds_repo_scrub.secret_lines_in_text(f'headers["{hdr_k}"] = saved = ("{b_pfx}") + token\n') == set()
    assert rds_repo_scrub.secret_lines_in_text(f'headers["{hdr_k}"] = saved\nother = "{b_pfx}" "{tok_a}"\n') == set()
    assert rds_repo_scrub.secret_lines_in_text(f'headers["{hdr_k}"] = get_auth("{b_pfx}" "{tok_a}")\n') == set()
    assert rds_repo_scrub.secret_lines_in_text(f'tok = f("sk-") + "{q24}"\n') == set()
    repo_plus = tmp_path / "v22_plus"; _write(repo_plus / "auth_plus.py", f'headers = {{}}\nheaders["{hdr_k}"] = ("{b_pfx}") + "{tok_a}"\ntry: pass\nexcept Exception: pass\n')
    pack_plus = tmp_path / "v22_plus.md"; rep_plus = rds_repo_audit.run_repo_audit(repo_plus, pack_out=pack_plus)
    assert rep_plus["ok"] is False and ("SECRET-TOKEN-LEAK", "auth_plus.py", 2) in {(d["code"], d["path"], d["line"]) for d in rep_plus["confirmed"]}; _assert_4out(rep_plus, pack_plus, tok_a)
    assert rds_repo_scrub.secret_lines_in_text(f'headers["{hdr_k}"] = f"{b_pfx}{{tok}}"\n') == set()
    assert rds_repo_scrub.secret_lines_in_text(f'header = rf"{hdr_k}: Be\\x61rer {tok_a}"\n') == set()
    assert rds_repo_scrub.secret_lines_in_text(f'tok = "sk-" + "{q24}"\n') == {1}
    assert rds_repo_scrub.secret_lines_in_text(f'tok = dyn + "sk-" + "{q24}"\n') == {1}
    assert rds_repo_scrub.secret_lines_in_text(f'tok = f"{{dyn}} sk-{{\'{q24}\'}}"\n') == {1}
    assert rds_repo_scrub.secret_lines_in_text(f'headers["{hdr_k}"] = f"{b_pfx}{{\'{tok_a}\'}}{{sfx}}"\n') == {1}
    assert rds_repo_scrub.secret_lines_in_text(f'headers["{hdr_k}"] = "{b_pfx}" + "{tok_a}" + sfx\n') == {1}
    assert rds_repo_scrub.secret_lines_in_text(f'tail = ""\nkey = (saved := f"sk-{{\'{q24}\'}}{{tail}}")\n') == {2}
    assert rds_repo_scrub.secret_lines_in_text(f'base = b""\nkey = f"{{base + (b\'sk-\' + b\'{q24}\')}}"\n') == {2}
    assert rds_repo_scrub.secret_lines_in_text(f'key = f"sk-{{b\'{q24}\'}}"\n') == set()
    for uc in (f'_, {hdr_k.lower()} = (*[0], "{b_pfx}" + "{tok_a}")\n', f'*[{hdr_k.lower()}], = ["{b_pfx}" + "{tok_a}"]\n', f'_, {hdr_k.lower()} = (*[0, "{b_pfx}" + "{tok_a}"],)\n'):
        assert rds_repo_scrub.secret_lines_in_text(uc) == {1} and tok_a not in rds_repo_scrub.scrub_secrets(uc)[0]
    fstr_q = 'f"sk-{\'%s\'}"' % q24
    for dm in (f"E       elif key == {fstr_q}: # c", f"Traceback (most recent call last):\n    key = {fstr_q}", f'E       key = ("sk-"\nE              "{q24}")'):
        assert rds_repo_scrub.secret_lines_in_text(dm) and q24 not in rds_repo_scrub.scrub_streams("", dm)
    assert rds_repo_scrub.secret_lines_in_text(f'x=0\rk="sk\\x2d{q24}"\ny=0\n') == {2}
    assert rds_repo_scrub.secret_lines_in_text(f'x=0\rk="sk-" + "{q24}"\ny=0\n') == {2}
    assert rds_repo_scrub.secret_lines_in_text(f'tok = f"sk\\x2d{q24}"\n') == {1}
    repo_mp = tmp_path / "v22_mp"
    _write(repo_mp / "mp.py", "import argparse\ndef build(argv):\n    pre = argparse.ArgumentParser(add_help=False)\n    pre.add_argument('--config')\n    args, rest = pre.parse_known_args(argv)\n    main = argparse.ArgumentParser()\n    main.add_argument('--width')\n    return args.config, main, rest\n\ndef run(argv):\n    config, parser, rest = build(argv)\n    return config, parser.parse_args(rest).width\n")
    _write(repo_mp / "mp_parent.py", "import argparse\ndef build2(argv):\n    pre = argparse.ArgumentParser(add_help=False)\n    pre.add_argument('--config')\n    pre.add_argument('--verbose', action='store_true')\n    args, rest = pre.parse_known_args(argv)\n    main = argparse.ArgumentParser(parents=[pre])\n    return args.config, main, rest\n")
    _write(repo_mp / "mp_child.py", "import argparse\ndef build():\n    root = argparse.ArgumentParser()\n    subs = root.add_subparsers()\n    a = subs.add_parser('a')\n    b = subs.add_parser('b')\n    b.add_argument('--width')\n    ns = a.parse_args([])\n    return b\n")
    _write(repo_mp / "mp_root_esc.py", "import argparse\ndef build():\n    root = argparse.ArgumentParser()\n    sub = root.add_subparsers().add_parser('run')\n    sub.add_argument('--width', type=int)\n    ns = sub.parse_args([])\n    return root\n")
    _write(repo_mp / "mp_bound_esc.py", "import argparse\ndef build():\n    root = argparse.ArgumentParser()\n    sub = root.add_subparsers().add_parser('run')\n    sub.add_argument('--width', type=int)\n    ns = sub.parse_args([])\n    return root.parse_args\n")
    _write(repo_mp / "mp_subs_esc.py", "import argparse\ndef build():\n    root = argparse.ArgumentParser()\n    subs = root.add_subparsers()\n    sub = subs.add_parser('run')\n    sub.add_argument('--width', type=int)\n    ns = sub.parse_args([])\n    return subs.choices['run'].parse_args\n")
    _write(repo_mp / "mp_grp_esc.py", "import argparse\ndef build():\n    root = argparse.ArgumentParser()\n    g = root.add_argument_group('io')\n    g.add_argument('--width', type=int)\n    ns = root.parse_args([])\n    return g._container.parse_args\n")
    _write(repo_mp / "mp_param_esc.py", "import argparse\ndef reg(root):\n    sub = root.add_subparsers().add_parser('run')\n    sub.add_argument('--width', type=int)\n    ns = sub.parse_args([])\n")
    _write(repo_mp / "mp_alias_esc.py", "import argparse\ndef register(parser):\n    p = parser\n    p.add_argument('--width', type=int)\n    ns = p.parse_args([])\n")
    _write(repo_mp / "mp_global_esc.py", "import argparse\ndef register():\n    global ap\n    ap = argparse.ArgumentParser()\n    ap.add_argument('--width', type=int)\n    ns = ap.parse_args([])\n")
    _write(repo_mp / "mp_nested_shadow.py", "import argparse\ndef build(external):\n    def register(p):\n        p.add_argument('--width')\n    register(external)\n    p = argparse.ArgumentParser()\n    ns = p.parse_args([])\n")
    _write(repo_mp / "mp_global_ns.py", "import argparse\ndef parse(argv):\n    global args\n    ap = argparse.ArgumentParser()\n    ap.add_argument('--width')\n    args = ap.parse_args(argv)\n")
    _write(repo_mp / "mp_closure_ns.py", "import argparse\ndef build():\n    ap = argparse.ArgumentParser()\n    ap.add_argument('--width')\n    ns = ap.parse_args([])\n    return lambda: ns.width\n")
    _write(repo_mp / "mp_defarg_esc.py", "import argparse\ndef build():\n    p = argparse.ArgumentParser()\n    p.add_argument('--width')\n    ns = p.parse_args([])\n    def h(p=p):\n        return p\n    return h\n")
    _write(repo_mp / "mp_comp_lambda.py", "import argparse\ndef build(argv):\n    p = argparse.ArgumentParser()\n    p.add_argument('--width', type=int)\n    ns = p.parse_args(argv)\n    return lambda: [ns.width for ns in (ns,)]\n")
    _write(repo_mp / "mp_comp_multi.py", "import argparse\ndef build(argv):\n    p = argparse.ArgumentParser()\n    p.add_argument('--width', type=int)\n    ns = p.parse_args(argv)\n    return [ns.width for x in (1,) for ns in (ns,)]\n")
    _write(repo_mp / "mp_class_shadow.py", "import argparse\ndef build(argv):\n    p = argparse.ArgumentParser()\n    p.add_argument('--width', type=int)\n    ns = p.parse_args(argv)\n    class Box:\n        ns = None\n        def get(self):\n            return ns.width\n    return Box().get()\n")
    _write(repo_mp / "mp_comp_sub.py", "import argparse\ndef build(argv):\n    p = argparse.ArgumentParser()\n    p.add_argument('--width', type=int)\n    ns = p.parse_args(argv)\n    a = {}\n    return [0 for a[ns] in (1,)]\n")
    _write(repo_mp / "mp_comp_gen_tgt.py", "import argparse\ndef build(argv):\n    p = argparse.ArgumentParser()\n    p.add_argument('--width', type=int)\n    ns = p.parse_args(argv)\n    a = {}\n    return [ns.width for a[tuple(ns for ns in (1,))] in (0,)]\n")
    _write(repo_mp / "mp_defarg_walrus.py", "import argparse\ndef build(argv):\n    def get(_=(ns := None)):\n        return ns.width\n    p = argparse.ArgumentParser()\n    p.add_argument('--width', type=int)\n    ns = p.parse_args(argv)\n    return get()\n")
    _write(repo_mp / "mp_comp_locals.py", "import argparse\ndef build(argv):\n    p = argparse.ArgumentParser()\n    p.add_argument('--width', type=int)\n    ns = p.parse_args(argv)\n    return [x.width for x in (locals()['ns'],)]\n")
    _write(repo_mp / "mp_class_del.py", "import argparse\ndef build(argv, cond):\n    p = argparse.ArgumentParser()\n    p.add_argument('--width', type=int)\n    ns = p.parse_args(argv)\n    class Box:\n        ns = 9\n        if cond:\n            del ns\n        size = ns.width\n    return Box.size\n")
    _write(repo_mp / "mp_class_local_dead.py", "import argparse\ndef build(argv):\n    p = argparse.ArgumentParser()\n    p.add_argument('--width', type=int)\n    ns = p.parse_args(argv)\n    class Box:\n        ns = 9\n        size = ns\n    return Box.size\n")
    _write(repo_mp / "mp_grp.py", "import argparse\ndef main():\n    ap = argparse.ArgumentParser()\n    g = ap.add_argument_group('io')\n    g.add_argument('--dead')\n    args = ap.parse_args()\n    return 0\n")
    _write(repo_mp / "mp_sub_dead.py", "import argparse\ndef main():\n    root = argparse.ArgumentParser()\n    sub = root.add_subparsers().add_parser('run')\n    sub.add_argument('--dead')\n    args = root.parse_args()\n    return 0\n")
    rep_mp = rds_repo_audit.run_repo_audit(repo_mp)
    assert sorted((d["path"], d["code"]) for d in rep_mp["confirmed"] if d["code"] == "UNUSED-ARGPARSE-FLAG") == [("mp_class_local_dead.py", "UNUSED-ARGPARSE-FLAG"), ("mp_grp.py", "UNUSED-ARGPARSE-FLAG"), ("mp_sub_dead.py", "UNUSED-ARGPARSE-FLAG")]
    cli_tok = "".join(("sk-", q24))
    with pytest.raises(SystemExit) as se: rds_repo_audit.main(["--json", "--max-lines", cli_tok])
    assert se.value.code == 2 and q24 not in capsys.readouterr().err

    sec_dir_tok = f"hf_{t24}"
    rep_miss = rds_repo_audit.run_repo_audit(tmp_path / sec_dir_tok)
    assert rep_miss["ok"] is False and t24 not in json.dumps(rep_miss)
    clean_r, bad_pk = tmp_path / "v19_clean", tmp_path / sec_dir_tok; clean_r.mkdir(); bad_pk.mkdir()
    rep_bp = rds_repo_audit.run_repo_audit(clean_r, pack_out=bad_pk)
    assert rep_bp["ok"] is False and t24 not in json.dumps(rep_bp)
    sec_root = tmp_path / f"root_{sec_dir_tok}"; _write(sec_root / "a.py", "x = 1\n")
    orig_rb = Path.read_bytes
    monkeypatch.setattr(Path, "read_bytes", lambda self: (_ for _ in ()).throw(PermissionError(f"denied: {self}")) if (self.name == "a.py" and sec_dir_tok in str(self)) else orig_rb(self))
    rep_unr = rds_repo_audit.run_repo_audit(sec_root); monkeypatch.undo()
    assert rep_unr["unreadable_files"] and t24 not in json.dumps(rep_unr)

    assert rds_repo_scrub.secret_lines_in_text(f"sk-00000000-sk-{q24}", is_test=True) == {1}
    assert rds_repo_scrub.secret_lines_in_text(f"sk-test-sk-{q24}", is_test=True) == {1}
    assert rds_repo_scrub.secret_lines_in_text(f"{hdr_k}={b_pfx.strip()}+1234567890+{hdr_k}={b_pfx.strip()}+ABCD", is_test=True) == {1}
    t0 = time.process_time()
    assert not rds_repo_scrub._buf_has_secret(["a", "sk-!"] * 2000, is_test=False)
    assert not rds_repo_scrub._buf_has_secret(["a"] * 2000 + ["%"], is_test=False)
    assert not rds_repo_scrub._buf_has_secret(["sk-"] * 2000 + ["0" * 20], is_test=True)
    assert rds_repo_scrub.secret_lines_in_text("sk-" * 2000 + "0" * 20, is_test=False) == {1}
    assert not rds_repo_scrub.secret_lines_in_text(f"{hdr_k}={b_pfx.strip()}+" * 1000 + "0" * 20, is_test=True)
    assert rds_repo_scrub.secret_lines_in_text(f"{hdr_k}={b_pfx.strip()}+" * 1000 + "0" * 20, is_test=False) == {1}
    assert rds_repo_scrub.secret_lines_in_text(b_pfx.strip() + "\n" * 4000 + ("AKIA" + "0" * 16 + "/") * 4000) == set(range(1, 4002))
    assert rds_repo_scrub.py_concat_secret_lines('if True:\n    pass\n  pass\n' * 2000 + 'x = "a" "b"\n') == set()
    big_ap = f"# sk-{q24}\ndef f(p):\n" + "".join(f'    p.add_argument("--x{i:05d}")\n' for i in range(2500)) + "    return p.parse_args()\n"
    assert rds_repo_audit._scan_python_ast("big_ap.py", big_ap, is_test=False, soft_lines=5000, max_lines=5000, repo_stems=set())[0] == []
    assert rds_repo_scrub.secret_lines_in_text("xs = [" + "'é'," * 15000 + "]\n") == set()
    assert rds_repo_scrub.secret_lines_in_text('s = f"""é' + "{x:02d}" * 5000 + '"""\n') == set()
    assert rds_repo_scrub.py_concat_secret_lines("a, *b = " * 1024 + "['x', 'y'," + "0," * 1024 + "]\n") == set()
    assert rds_repo_scrub.py_concat_secret_lines(f"{hdr_k.lower()}, *b = " * 1024 + "['x', 'y'," + "0," * 1024 + "]\n") == set()
    assert (time.process_time() - t0) < 10.0


def test_v32_astra_v31_regressions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hdr_k, b_pfx, q24, tok = "Authoriz" + "ation", "Be" + "arer ", "Q" * 24, "AbCd"
    # P0-1..3 end-to-end pack redaction + 0-FP guards
    for idx, (src, marker) in enumerate((
        (f'key = f"sk-{{\'{q24}\':s}}"\n', q24),
        (f'tail = ()\n*[{hdr_k.lower()}, *rest], = ("{b_pfx}" + "{tok}", *tail)\n', tok),
        (f'use_basic = False\nh = {{"{hdr_k}": "Basic local" if use_basic else "{b_pfx}{tok}"}}\n', tok),
    )):
        repo = tmp_path / f"v32_p0_{idx}"; _write(repo / "demo.py", src + "try: pass\nexcept Exception: pass\n")
        pack = tmp_path / f"v32_p0_{idx}.md"; rep = rds_repo_audit.run_repo_audit(repo, pack_out=pack)
        assert rep["ok"] is False and any(d["code"] == "SECRET-TOKEN-LEAK" for d in rep["confirmed"]); _assert_4out(rep, pack, marker)
    assert rds_repo_scrub.secret_lines_in_text(f'key = f"sk-{{\'{q24}\':>30s}}"\n') == set()
    assert rds_repo_scrub.secret_lines_in_text(f'a, *[*init, {hdr_k.lower()}], z = (*xs, "{b_pfx}" + "{tok}", 9)\n') == {1}
    assert rds_repo_scrub.secret_lines_in_text(f'*[*a, {hdr_k.lower()}], z = (*xs, "{b_pfx}{tok}")\n') == set()
    assert rds_repo_scrub.secret_lines_in_text(f'h = {{"{hdr_k}": tok or ("{b_pfx}" + "{tok}")}}\n') == {1}
    assert rds_repo_scrub.secret_lines_in_text(f'h = {{"{hdr_k}": flag and ("{b_pfx}" + token)}}\n') == set()
    # P0-4 multiline E block with AssertionError prefix (+ bracketed variant)
    for m_i, msg in enumerate((
        f'E       AssertionError: bad value\nE       key = ("sk-" +\nE              (saved := "{q24}"))\n',
        f'E       AssertionError: [\nE       key = ("sk-" +\nE              (saved := "{q24}"))\nE       ]\n',
    )):
        assert rds_repo_scrub.secret_lines_in_text(msg) == {2, 3} and q24 not in rds_repo_scrub.scrub_streams("", msg)
        repo_e = tmp_path / f"v32_p04_{m_i}"; _write(repo_e / "tests" / "test_e_invariant.py", "def test_ok():\n    assert True\n")
        _mock_pytest_stderr(monkeypatch, msg)
        pack_e = tmp_path / f"v32_p04_{m_i}.md"; rep_e = rds_repo_audit.run_repo_audit(repo_e, run_invariants=True, pack_out=pack_e); monkeypatch.undo()
        assert any(d["code"] == "INVARIANT-TEST-FAILED" for d in rep_e["confirmed"]); _assert_4out(rep_e, pack_e, q24)
    # P1-1 separate bytes FormattedValues must not merge
    assert rds_repo_scrub.secret_lines_in_text(f'key = f"{{b\'sk-\'}}{{b\'{q24}\'}}"\n') == set()
    # P1-2/3, P2-1/2 argparse scoping & per-parser isolation
    repo_ap = tmp_path / "v32_ap"
    _write(repo_ap / "p12_cls_defarg.py", "import argparse\ndef build():\n    p = argparse.ArgumentParser()\n    p.add_argument('--width', default=7)\n    ns = p.parse_args([])\n    class Box:\n        ns = None\n        def get(self, fn=lambda: ns.width):\n            return fn()\n    return Box().get()\n")
    _write(repo_ap / "p13_builtins_loc.py", "import argparse, builtins\ndef build():\n    p = argparse.ArgumentParser()\n    p.add_argument('--width', default=7)\n    ns = p.parse_args([])\n    return builtins.locals()['ns'].width\n")
    _write(repo_ap / "p13_builtins_vars.py", "import argparse, builtins\ndef build():\n    p = argparse.ArgumentParser()\n    p.add_argument('--width', default=7)\n    ns = p.parse_args([])\n    return builtins.vars()['ns'].width\n")
    _write(repo_ap / "p21_two_parsers.py", "import argparse\ndef build():\n    a = argparse.ArgumentParser()\n    b = argparse.ArgumentParser()\n    a.add_argument('--width')\n    b.add_argument('--width')\n    first = a.parse_args([])\n    second = b.parse_args([])\n    return first.width\n")
    _write(repo_ap / "p22_import_alias.py", "import argparse\ndef build():\n    p = argparse.ArgumentParser()\n    p.add_argument('--width')\n    ns = p.parse_args([])\n    def inner():\n        import math as ns\n        return ns.pi\n    return inner()\n")
    rep_ap = rds_repo_audit.run_repo_audit(repo_ap)
    assert sorted((d["path"], d["code"]) for d in rep_ap["confirmed"] if d["code"] == "UNUSED-ARGPARSE-FLAG") == [("p21_two_parsers.py", "UNUSED-ARGPARSE-FLAG"), ("p22_import_alias.py", "UNUSED-ARGPARSE-FLAG")]
    # P1-5 tilde fenced code blocks & P2-3 apostrophe in Markdown link path
    assert rds_repo_scrub.iter_md_links("[Guide](what's-new.md) [Other](missing.md)") == ["what's-new.md", "missing.md"]
    assert rds_repo_scrub.iter_md_links('[Guide](a.md "title with ) paren")') == ["a.md"]
    repo_md = tmp_path / "v32_md"
    _write(repo_md / "what's-new.md", "# ok\n")
    _write(repo_md / "README.md", "~~~markdown\n[Example](example-only.md)\n~~~\n[Guide](what's-new.md) [Other](missing.md)\n")
    rep_md = rds_repo_audit.run_repo_audit(repo_md)
    assert [(d["code"], d["line"]) for d in rep_md["confirmed"] if d["code"] == "BROKEN-DOC-LINK"] == [("BROKEN-DOC-LINK", 4)]
    # P2-4 U+2028 AST finding line aligns with _snippet()
    u_src = "banner = '''a\u2028b\u2028c\u2028d'''\ntry: pass\nexcept Exception: pass\n"
    _, u_susp, *_ = rds_repo_audit._scan_python_ast("demo.py", u_src, is_test=False, soft_lines=600, max_lines=1000, repo_stems=set())
    assert u_susp[0]["line"] == 6
    u_snip, _ = rds_repo_audit.rds_repo_pack._snippet(tmp_path, "demo.py", u_susp[0]["line"], text_cache={"demo.py": u_src})
    assert "except Exception" in u_snip
