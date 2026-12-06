"""paper_gate sorry: a marked, reasoned gap becomes a counted sorry; stale or unreasoned markers fail."""

import importlib.util
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("paper_gate", ROOT / "skills/paper-write/scripts/paper_gate.py")
pg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pg)


def _src(text):
    return types.SimpleNamespace(path=Path("sections/conclusion.tex"), text=text)


ERR = "scope  conclusion.tex:2: 'color Gaussian denoising' appears here but no experimental section introduces it"


def test_marker_on_line_above_turns_error_into_sorry():
    rep = pg.Report(errors=[ERR])
    pg.apply_sorries([_src("% gate-sorry: scope — listed as future work\nWe leave color Gaussian denoising.\n")], rep)
    assert rep.errors == [] and len(rep.sorries) == 1 and "future work" in rep.sorries[0]


def test_trailing_marker_and_no_sorry_mode():
    text = "x\nWe leave color Gaussian denoising. % gate-sorry: scope — future work\n"
    rep = pg.Report(errors=[ERR])
    pg.apply_sorries([_src(text)], rep, allow=False)
    assert rep.sorries == [] and "not allowed" in rep.errors[0]


def test_wrong_check_stale_and_unreasoned_markers_fail():
    rep = pg.Report(errors=[ERR])
    pg.apply_sorries([_src("% gate-sorry: number — other check\nWe leave color Gaussian denoising.\n")], rep)
    assert ERR in rep.errors and any("matches no error" in e for e in rep.errors)
    rep = pg.Report(errors=[])
    pg.apply_sorries([_src("ok % gate-sorry: scope\n")], rep)
    assert any("write '% gate-sorry" in e for e in rep.errors)


def test_underscored_check_names_work_without_theory_gate(tmp_path):
    # Direct apply_sorries (relative_paths=False) accepts underscored check names like single_tex_source.
    err = "single_tex_source  main.tex:1: competing LaTeX source trees: alt, latex"
    rep = pg.Report(errors=[err])
    pg.apply_sorries(
        [types.SimpleNamespace(path=Path("main.tex"), text="\\documentclass{article} % gate-sorry: single_tex_source — legacy mirror kept temporarily\n")],
        rep,
    )
    assert rep.errors == [] and len(rep.sorries) == 1 and "legacy mirror" in rep.sorries[0]

    # End-to-end paper_gate.py WITHOUT theory_gate config accepts % gate-sorry: single_tex_source on line 1 of main.tex.
    import json
    import os
    import subprocess
    import sys

    latex = tmp_path / "latex"
    alt = tmp_path / "alt"
    latex.mkdir()
    alt.mkdir()
    (alt / "main.tex").write_text("\\documentclass{article}\n", encoding="utf-8")
    (latex / "body.tex").write_text("\\section{Intro}\nClean text.\n", encoding="utf-8")
    (latex / "main.tex").write_text(
        "\\documentclass{article} % gate-sorry: single_tex_source — archive pending cleanup\n"
        "\\begin{document}\n\\input{body}\n\\end{document}\n",
        encoding="utf-8",
    )
    (latex / "paper_gate.json").write_text(json.dumps({"main_tex": "main.tex"}), encoding="utf-8")
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    cmd = [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(ROOT / "skills/paper-write/scripts/paper_gate.py"), str(latex)]
    ok = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", env=env)
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert "errors 0 | sorry 1" in ok.stdout and "archive pending cleanup" in ok.stdout

    strict = subprocess.run([*cmd, "--no-sorry"], capture_output=True, text=True, encoding="utf-8", env=env)
    assert strict.returncode == 1 and "single_tex_source" in strict.stdout and "sorry not allowed" in strict.stdout
