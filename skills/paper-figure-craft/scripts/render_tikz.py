"""Compile standalone TikZ/PGFPlots .tex files into vector .svg and HiDPI .png via TeX Live."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import tempfile
from pathlib import Path


def _run(cmd: list[str], cwd: Path | None = None, timeout: int = 45) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd, cwd=str(cwd) if cwd else None, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout
    )


def compile_tikz(tex_path: str | Path, svg_out: str | Path, png_out: str | Path | None = None, dpi: int = 360) -> dict[str, str | None]:
    tex_p, svg_p = Path(tex_path).resolve(), Path(svg_out).resolve()
    svg_p.parent.mkdir(parents=True, exist_ok=True)
    pdflatex = shutil.which("pdflatex") or "pdflatex"
    pdftocairo = shutil.which("pdftocairo") or "pdftocairo"
    pdftoppm = shutil.which("pdftoppm") or "pdftoppm"
    dvisvgm = shutil.which("dvisvgm") or "dvisvgm"

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        shutil.copy2(tex_p, tmp / "diagram.tex")
        res = _run([pdflatex, "-interaction=nonstopmode", "-halt-on-error", "diagram.tex"], cwd=tmp, timeout=60)
        pdf_built = tmp / "diagram.pdf"
        if res.returncode != 0 or not pdf_built.exists():
            raise RuntimeError(f"pdflatex failed:\n{res.stdout[-700:]}\n{res.stderr[-400:]}")

        svg_tmp = tmp / "diagram.svg"
        svg_cmd = [pdftocairo, "-svg", str(pdf_built), str(svg_tmp)] if Path(pdftocairo).exists() else [dvisvgm, "--pdf", "--no-fonts", "-o", str(svg_tmp), str(pdf_built)]
        res_svg = _run(svg_cmd)
        if res_svg.returncode != 0 or not svg_tmp.exists():
            raise RuntimeError(f"{svg_cmd[0]} failed: {res_svg.stderr}")
        shutil.copy2(svg_tmp, svg_p)
        out: dict[str, str | None] = {"svg": str(svg_p), "png": None}

        if png_out is not None:
            png_p = Path(png_out).resolve()
            png_p.parent.mkdir(parents=True, exist_ok=True)
            res_png = _run([pdftoppm, "-png", "-r", str(dpi), "-singlefile", str(pdf_built), str(tmp / "page")])
            built_png = tmp / "page.png"
            if res_png.returncode != 0 or not built_png.exists():
                raise RuntimeError(f"pdftoppm failed: {res_png.stderr}")
            shutil.copy2(built_png, png_p)
            out["png"] = str(png_p)
    return out


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("tex")
    p.add_argument("--svg", required=True)
    p.add_argument("--png", default=None)
    p.add_argument("--dpi", type=int, default=360)
    args = p.parse_args()
    print("COMPILED_TIKZ:", compile_tikz(args.tex, args.svg, args.png, dpi=args.dpi))


if __name__ == "__main__":
    main()
