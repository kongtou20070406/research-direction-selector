"""Diagnostic figure views & colour-cleanliness metrics for v2 -> v3 visual sign-off.

Provides:
- `colour_stats(rgb_or_path)`: white_share (>=0.72), earthy_share (<=0.05), mean_sat, hue_families (<=3).
- `squint(png, out, blur_mm=1.2)`: print-scaled Gaussian blur testing visual hierarchy ("what pops first").
- `panel_boxes(png)` / `panel_crops(png, out_dir)`: recursive XY-cut along white gutters preserving labels.
- `contact_sheet(items, out)`: multi-figure thumbnail grid in reading order for cross-figure consistency.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True
DEFAULT_DPI = 300.0


def _deps():
    try:
        import numpy as np
        from PIL import Image, ImageDraw, ImageFilter

        return np, Image, ImageDraw, ImageFilter
    except ImportError:
        return None, None, None, None


def _load_rgb_image(png: str | Path):
    _, Image, _, _ = _deps()
    if Image is None:
        return None
    try:
        with Image.open(png) as raw:
            if raw.mode in ("RGBA", "LA") or "transparency" in raw.info:
                bg = Image.new("RGBA", raw.size, (255, 255, 255, 255))
                return Image.alpha_composite(bg, raw.convert("RGBA")).convert("RGB")
            return raw.convert("RGB")
    except OSError:
        return None


def px_per_mm(png: str | Path) -> float:
    """Pixels per printed millimetre from PNG DPI metadata (fallback 300 DPI)."""
    _, Image, _, _ = _deps()
    dpi: float | None = None
    if Image is not None:
        try:
            with Image.open(png) as im:
                raw_dpi = im.info.get("dpi")
                if raw_dpi and float(raw_dpi[0]) >= 30.0:
                    dpi = float(raw_dpi[0])
        except (OSError, TypeError, ValueError):
            dpi = None
    return (dpi or DEFAULT_DPI) / 25.4


def colour_stats(rgb_or_path: Any) -> dict[str, Any]:
    """Compute white_share, earthy_share, mean_sat, and hue_families on an RGB array or PNG path."""
    np, _, _, _ = _deps()
    if np is None:
        return {}
    if isinstance(rgb_or_path, (str, Path)):
        im = _load_rgb_image(rgb_or_path)
        if im is None:
            return {}
        arr = np.asarray(im, dtype=np.float32) / 255.0
    else:
        arr = np.asarray(rgb_or_path, dtype=np.float32)
        if arr.size == 0:
            return {}
        if arr.max() > 1.0:
            arr = arr / 255.0
    px = arr[:, :, :3].reshape(-1, 3)[::5]
    r, g, b = px[:, 0], px[:, 1], px[:, 2]
    v = px.max(axis=1)
    c = v - px.min(axis=1)
    s = np.where(v > 0, c / np.maximum(v, 1e-12), 0.0)
    safe = np.maximum(c, 1e-12)
    h_raw = np.where(v == r, ((g - b) / safe) % 6.0, np.where(v == g, (b - r) / safe + 2.0, (r - g) / safe + 4.0))
    h = np.where(c > 0, h_raw * 60.0, 0.0)
    white = (s < 0.06) & (v > 0.95)
    ink = v < 0.35
    gray = (s < 0.10) & ~white & ~ink
    col = ~white & ~ink & ~gray
    earthy = col & (h >= 15.0) & (h <= 55.0) & (s < 0.55) & (v < 0.93)
    hist = np.histogram(h[col & (s > 0.15)], bins=12, range=(0.0, 360.0))[0]
    nh = int((hist > 0.06 * hist.sum()).sum()) if hist.sum() else 0
    return {
        "white_share": round(float(white.mean()), 4),
        "earthy_share": round(float(earthy.sum() / max(1, int(col.sum()))), 4),
        "mean_sat": round(float(s[col].mean()) if col.any() else 0.0, 4),
        "hue_families": nh,
    }


def _runs(blank, min_len: int) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    start: int | None = None
    end = 0
    gap = 0
    for i, is_b in enumerate(blank):
        if not is_b:
            if start is None:
                start = i
            gap = 0
            end = i + 1
        else:
            gap += 1
            if start is not None and gap >= min_len:
                spans.append((start, end))
                start = None
    if start is not None:
        spans.append((start, end))
    return spans


def _merge_small(spans: list[tuple[int, int]], min_size: int) -> list[tuple[int, int]]:
    """Attach narrow strips (panel letters, titles, axis labels) to the nearest panel-sized span."""
    if not spans:
        return []
    big = [i for i, (a, b) in enumerate(spans) if b - a >= min_size]
    if len(big) < 2:
        return [(spans[0][0], spans[-1][1])]
    groups = {i: [spans[i][0], spans[i][1]] for i in big}
    for i, (a, b) in enumerate(spans):
        if i in groups:
            continue
        nearest = min(big, key=lambda k: spans[k][0] - b if spans[k][0] >= b else a - spans[k][1])
        groups[nearest][0] = min(groups[nearest][0], a)
        groups[nearest][1] = max(groups[nearest][1], b)
    return [(groups[i][0], groups[i][1]) for i in big]


def _xy_cut(arr, x0: int, y0: int, min_gap: int, min_size: int, depth: int, axis: int) -> list[tuple[int, int, int, int]]:
    np, _, _, _ = _deps()
    h, w = arr.shape
    if h < min_size or w < min_size:
        return []
    if depth <= 0:
        return [(x0, y0, x0 + w, y0 + h)]
    for ax in (axis, 1 - axis):
        blank = np.all(arr, axis=1) if ax == 0 else np.all(arr, axis=0)
        spans = _merge_small(_runs(blank, min_gap), min_size)
        if len(spans) > 1:
            out: list[tuple[int, int, int, int]] = []
            for a, b in spans:
                sub = arr[a:b, :] if ax == 0 else arr[:, a:b]
                out.extend(_xy_cut(sub, x0 + (0 if ax == 0 else a), y0 + (a if ax == 0 else 0), min_gap, min_size, depth - 1, 1 - ax))
            return out
    return [(x0, y0, x0 + w, y0 + h)]


def panel_boxes(png: str | Path, *, min_gap_mm: float = 1.0, min_size_mm: float = 4.0) -> list[tuple[int, int, int, int]]:
    """Detect panel bounding boxes along white gutters; returns >=2 boxes for multi-panel figures."""
    np, _, _, _ = _deps()
    im = _load_rgb_image(png)
    if np is None or im is None:
        return []
    blank = np.asarray(im.convert("L")) > 245
    rows, cols = np.where(~blank)
    if rows.size == 0:
        return []
    t, b, l, r = int(rows.min()), int(rows.max()) + 1, int(cols.min()), int(cols.max()) + 1
    ppm = px_per_mm(png)
    return _xy_cut(blank[t:b, l:r], l, t, max(2, round(min_gap_mm * ppm)), max(8, round(min_size_mm * ppm)), 4, 1)


def panel_crops(png: str | Path, out_dir: str | Path, *, prefix: str = "panel_", pad_px: int = 6) -> list[Path]:
    """Write high-resolution per-panel crops when >=2 panels are detected."""
    boxes = panel_boxes(png)
    if len(boxes) < 2:
        return []
    im = _load_rgb_image(png)
    if im is None:
        return []
    od = Path(out_dir)
    od.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for idx, (l, t, r, b) in enumerate(boxes, 1):
        box = (max(0, l - pad_px), max(0, t - pad_px), min(im.width, r + pad_px), min(im.height, b + pad_px))
        dst = od / f"{prefix}{idx}.png"
        im.crop(box).save(dst)
        written.append(dst)
    return written


def squint(png: str | Path, out: str | Path, *, blur_mm: float = 1.2) -> Path | None:
    """Render a print-scaled Gaussian blur so only primary visual hierarchy survives."""
    _, _, _, ImageFilter = _deps()
    im = _load_rgb_image(png)
    if im is None or ImageFilter is None:
        return None
    out_p = Path(out)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    im.filter(ImageFilter.GaussianBlur(radius=max(2.0, blur_mm * px_per_mm(png)))).save(out_p)
    return out_p


def contact_sheet(items: list[tuple[str, Path]], out: str | Path, *, thumb_h: int = 240, max_w: int = 2400, gap: int = 20) -> Path | None:
    """Build a labelled thumbnail grid of multiple figures in reading order."""
    _, Image, ImageDraw, _ = _deps()
    if Image is None or not items:
        return None
    thumbs = []
    for label, p in items:
        im = _load_rgb_image(p)
        if im is None:
            continue
        w = max(1, round(im.width * thumb_h / max(1, im.height)))
        thumbs.append((label, im.resize((min(w, max_w), thumb_h))))
    if not thumbs:
        return None
    rows: list[list[tuple[str, Any]]] = [[]]
    x = gap
    for label, t in thumbs:
        if rows[-1] and x + t.width + gap > max_w:
            rows.append([])
            x = gap
        rows[-1].append((label, t))
        x += t.width + gap
    label_h = 26
    width = max(sum(t.width + gap for _, t in row) + gap for row in rows)
    height = len(rows) * (thumb_h + label_h + gap) + gap
    sheet = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(sheet)
    y = gap
    for row in rows:
        x = gap
        for label, t in row:
            draw.text((x, y), label, fill=(40, 40, 40))
            sheet.paste(t, (x, y + label_h))
            draw.rectangle([x - 1, y + label_h - 1, x + t.width, y + label_h + thumb_h], outline=(200, 200, 200))
            x += t.width + gap
        y += thumb_h + label_h + gap
    out_p = Path(out)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_p)
    return out_p


def emit_diagnostic_views(png: str | Path, out_dir: str | Path) -> dict[str, Any]:
    """Generate squint blur + per-panel crops + colour cleanliness metrics for one figure PNG."""
    img_p = Path(png)
    od = Path(out_dir)
    od.mkdir(parents=True, exist_ok=True)
    sq = squint(img_p, od / f"{img_p.stem}_squint.png")
    crops = panel_crops(img_p, od, prefix=f"{img_p.stem}_panel_")
    return {
        "image": str(img_p),
        "squint": str(sq) if sq else None,
        "panel_crops": [str(p) for p in crops],
        "colour": colour_stats(img_p),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Generate squint blur, XY-cut panel crops, contact sheet, and colour stats.")
    ap.add_argument("images", nargs="+", type=Path, help="Figure PNG path(s)")
    ap.add_argument("--out-dir", type=Path, default=None, help="Directory for squint/crop/contact-sheet outputs")
    ap.add_argument("--contact-sheet", action="store_true", help="Also write contact_sheet.png when multiple PNGs given")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    out_dir = args.out_dir or (args.images[0].parent / "figure_views")
    items = [emit_diagnostic_views(p, out_dir) for p in args.images]
    sheet = contact_sheet([(p.name, p) for p in args.images], out_dir / "contact_sheet.png") if (args.contact_sheet or len(args.images) > 1) else None
    payload = {"out_dir": str(out_dir), "contact_sheet": str(sheet) if sheet else None, "figures": items}
    if args.json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        for it in items:
            c = it["colour"]
            print(f"{Path(it['image']).name}: white={c.get('white_share')} earthy={c.get('earthy_share')} hues={c.get('hue_families')} crops={len(it['panel_crops'])} squint={it['squint']}")
        if sheet:
            print(f"contact_sheet -> {sheet}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
