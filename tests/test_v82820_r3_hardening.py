"""Round-3 Astra 6.3 + Step-5 hardening regression suite for RDS v8.28.20."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
for sub in (
    ROOT / "scripts",
    ROOT / "skills" / "paper-write" / "scripts",
    ROOT / "skills" / "paper-figure-craft" / "scripts",
):
    if str(sub) not in sys.path:
        sys.path.insert(0, str(sub))

from rds.doc import fig_audit as aft  # noqa: E402
import rds_cli  # noqa: E402


def test_r3_figure_dir_scan_and_audit_json_out_collision_guards(tmp_path: Path, capsys) -> None:
    pytest.importorskip("PIL")
    from PIL import Image, ImageDraw

    fdir = tmp_path / "figures"
    fdir.mkdir()
    fa = fdir / "a.png"
    fb = fdir / "b.png"
    for p, col in ((fa, (40, 90, 150)), (fb, (180, 70, 50))):
        im = Image.new("RGB", (600, 400), (255, 255, 255))
        ImageDraw.Draw(im).rectangle([40, 40, 560, 360], outline=col, width=4)
        im.save(p)
    orig_a_bytes = fa.read_bytes()

    # 1. Astra P1-5: `rds fig set figures --out figures/a.png` MUST reject with exit 2 and NOT clobber figures/a.png!
    with pytest.raises(SystemExit) as exc_dir:
        __import__('rds.doc.cli', fromlist=['main_fig']).main_fig([str(fdir), "--out", str(fa)])
    assert exc_dir.value.code == 2 and fa.read_bytes() == orig_a_bytes

    # Hardlink sheet.png -> figures/a.png MUST also reject with exit 2!
    hl_sheet = tmp_path / "sheet_hl.png"
    try:
        os.link(fa, hl_sheet)
    except OSError:
        hl_sheet = None
    if hl_sheet is not None:
        with pytest.raises(SystemExit) as exc_hl:
            __import__('rds.doc.cli', fromlist=['main_fig']).main_fig([str(fdir), "--out", str(hl_sheet)])
        assert exc_hl.value.code == 2 and fa.read_bytes() == orig_a_bytes

    # Hardlinked figures/contact_sheet.png -> figures/a.png MUST reject with exit 2!
    hl_cs = fdir / "contact_sheet.png"
    try:
        os.link(fa, hl_cs)
    except OSError:
        hl_cs = None
    if hl_cs is not None:
        with pytest.raises(SystemExit) as exc_cs:
            __import__('rds.doc.cli', fromlist=['main_fig']).main_fig([str(fdir), "--out", str(hl_cs)])
        assert exc_cs.value.code == 2 and fa.read_bytes() == orig_a_bytes
        hl_cs.unlink(missing_ok=True)

    # Standalone regenerable figures/contact_sheet.png STILL works cleanly!
    standalone_cs = fdir / "contact_sheet.png"
    Image.new("RGB", (100, 100), (255, 255, 255)).save(standalone_cs)
    assert __import__('rds.doc.cli', fromlist=['main_fig']).main_fig([str(fdir), "--out", str(standalone_cs), "--json"]) == 0
    cs_out = json.loads(capsys.readouterr().out)
    assert cs_out["figure_count"] == 2 and cs_out["status"] == "CREATED" and cs_out["audit_performed"] is False

    # 2. Astra P1-6: ordinary audit `--json-out` MUST reject collisions with image, explicit --source, sibling source, and sibling PDF!
    sib_py = fa.with_suffix(".py")
    sib_py.write_text("# clean figure script\n", encoding="utf-8")
    sib_pdf = fa.with_suffix(".pdf")
    sib_pdf.write_bytes(b"%PDF-1.4\n")
    ext_src = tmp_path / "explicit_src.py"
    ext_src.write_text("# explicit source\n", encoding="utf-8")

    for bad_json_out, extra in (
        (fa, []),
        (sib_py, []),
        (sib_pdf, []),
        (ext_src, ["--source", str(ext_src)]),
    ):
        before = bad_json_out.read_bytes()
        with pytest.raises(SystemExit) as exc_jo:
            __import__('rds.doc.cli', fromlist=['main_fig']).main_fig([str(fa), *extra, "--json-out", str(bad_json_out)])
        assert exc_jo.value.code == 2 and bad_json_out.read_bytes() == before

    # 3. Option A: contact-sheet mode ALSO blocks `--out fig.pdf` and `--json-out fig.py` via shared _protected_paths, plus symlink destination rejection!
    with pytest.raises(SystemExit) as exc_cs_pdf:
        __import__('rds.doc.cli', fromlist=['main_fig']).main_fig([str(fa), "--out", str(sib_pdf)])
    assert exc_cs_pdf.value.code == 2 and sib_pdf.read_bytes() == b"%PDF-1.4\n"
    with pytest.raises(SystemExit) as exc_cs_py:
        __import__('rds.doc.cli', fromlist=['main_fig']).main_fig([str(fa), "--out", str(tmp_path / "safe_cs.png"), "--json-out", str(sib_py)])
    assert exc_cs_py.value.code == 2 and not (tmp_path / "safe_cs.png").exists()

    sym_dst = tmp_path / "sym_sheet.png"
    try:
        os.symlink(tmp_path / "target_any.png", sym_dst)
    except OSError:
        sym_dst = None
    if sym_dst is not None:
        with pytest.raises(ValueError):
            aft.build_contact_sheet([fa], sym_dst)
        with pytest.raises(SystemExit) as exc_sym:
            __import__('rds.doc.cli', fromlist=['main_fig']).main_fig([str(fa), "--out", str(sym_dst)])
        assert exc_sym.value.code == 2
        sym_dst.unlink(missing_ok=True)

    # 4. Round-5 Astra P1-3: pre-dedup sibling protection across hardlinked duplicate inputs (figures/result.png + exports/result.png)
    exp_dir = tmp_path / "exports"
    exp_dir.mkdir()
    exp_png = exp_dir / "result.png"
    exp_pdf = exp_dir / "result.pdf"
    exp_pdf.write_bytes(b"%PDF-1.4\n")
    try:
        os.link(fa, exp_png)
    except OSError:
        exp_png = None
    if exp_png is not None:
        with pytest.raises(SystemExit) as exc_dedup_pdf:
            __import__('rds.doc.cli', fromlist=['main_fig']).main_fig([str(fa), str(exp_png), "--out", str(exp_pdf)])
        assert exc_dedup_pdf.value.code == 2 and exp_pdf.read_bytes() == b"%PDF-1.4\n"
        safe_dedup = tmp_path / "safe_dedup_sheet.png"
        assert __import__('rds.doc.cli', fromlist=['main_fig']).main_fig([str(fa), str(exp_png), "--out", str(safe_dedup), "--json"]) == 0
        dedup_out = json.loads(capsys.readouterr().out)
        assert dedup_out["figure_count"] == 1 and safe_dedup.is_file()
    _ = capsys.readouterr()


def test_r3_latex_macro_input_neutral_and_recursive_single_tex_source(tmp_path: Path) -> None:
    from rds.doc import tex_parse as lt
    from rds.doc import gate as pg

    # Astra P2-5: \newcommand{\t}[1]{\input{sections_zh/#1}} stays neutral (never misclassified as zh!)
    assert lt.classify_tex_role(Path("macros.tex"), "\\newcommand{\\t}[1]{\\input{sections_zh/#1}}\n") == "neutral"

    # Astra P2-6: Nested sections_zh/method/details.tex triggers single_tex_source hard error!
    nested = tmp_path / "nested_dual"
    (nested / "sections_zh" / "method").mkdir(parents=True)
    (nested / "main.tex").write_text("\\section{Introduction}\nThis English manuscript studies drift.\n", encoding="utf-8")
    (nested / "sections_zh" / "method" / "details.tex").write_text("\\section{方法}\n嵌套子目录中的中文重复手稿正文。\n", encoding="utf-8")
    errs, _, _ = pg.run_readonly_checks(nested, no_sorry=True)
    assert any("single_tex_source" in e for e in errs), errs
