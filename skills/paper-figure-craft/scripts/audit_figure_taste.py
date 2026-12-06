"""Publication Figure Layout and Styling Check (0-100 composite score).

Evaluates ANY figure (PNG/JPG + optional TeX/SVG/HTML/Python source) across 9
computable visual design, typography, and human-editorial craft dimensions
calibrated against published Nature / ICLR / Mila / arXiv figures:

  1. prose_box_score      (12 pts) : Diagram vs. prose discipline (word count, primitives vs boxes)
  2. math_typo_score      (15 pts) : Zero ASCII-math violations (no raw `R^2`, `z_hat`, `->`, `<=`)
  3. whitespace_score     (12 pts) : Ink density [0.08..0.36], breathing whitespace, margin balance
  4. color_harmony_score  (12 pts) : Pastel fill saturation cap (<= 0.28), hue restraint (<= 5)
  5. editorial_craft_score(15 pts) : Clean canvas and vector styling (open #FFFFFF paper >= 65-75%, flat matte fills,
                                     NO drop shadows, NO glossy gradients, NO SaaS gray dashboard cards,
                                     NO Tailwind neon-mint defaults)
  6. accessibility_score  ( 9 pts) : Local WCAG contrast & Deuteranopia + Grayscale separation
  7. typography_score     ( 9 pts) : Font hierarchy & print legibility (>= 7 pt at 6.75 in width)
  8. alignment_score      ( 8 pts) : Zero text-box / label collisions & framing
  9. focal_score          ( 8 pts) : Focal salience & data-ink integrity
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

try:
    import numpy as np
    from PIL import Image
except ImportError:  # allow stdlib-only source/geometry AST checks when Pillow/numpy are absent
    np = None  # type: ignore[assignment]
    Image = None  # type: ignore[assignment]


_RAW_ASCII_PATTERNS = [
    (r"(?<!\$)\b[A-Za-z][A-Za-z0-9]*\^[A-Za-z0-9{}\-]+\b(?![^<]*>)", "caret_superscript"),
    (r"(?<![A-Za-z$\\/])[A-Za-z]_[A-Za-z0-9{}]+(?![^<]*>)", "underscore_subscript"),
    (r"->|<-|=>|<=", "ascii_arrow_or_ineq"),
    (r"\bz_hat\b|\bDelta\s+[A-Za-z]|\bmu\s*\(", "ascii_math_word"),
]

_TAILWIND_SAAS_TOKENS = ("#f8fafc", "#0f766e", "#ccfbf1", "#1d4ed8", "#c2410c", "#ffedd5")
_SIBLING_SOURCE_EXTS = (".py", ".tex", ".svg", ".html", ".htm")
_INLINE_TOPOLOGY_RES = (
    re.compile(r"^\s*#\s*@topology\s*:\s*([^\r\n]+)", re.I | re.M),
    re.compile(r"^\s*%\s*@topology\s*:\s*([^\r\n]+)", re.I | re.M),
    re.compile(r"<!--\s*@topology\s*:\s*([\s\S]*?)-->", re.I),
)
_TIKZ_NODE_RE = re.compile(
    r"\bnode(?:\s*(?:\[[^\]]*\]|\bat\s*\([^()]*(?:\([^()]*\)[^()]*)*\)|\([^()]*\)))*\s*\{"
)
_LOW_CONTRAST_GRAY_NAMES = {
    "lightgray", "lightgrey", "silver", "gray", "grey", "gainsboro",
    "darkgray", "darkgrey", "whitesmoke", "tab:gray", "tab:grey",
}
_PY_TEXT_CALLS = {
    "text", "figtext", "title", "set_title", "suptitle",
    "annotate", "add_direct_label", "set_xlabel", "set_ylabel", "xlabel", "ylabel",
}
_HEATMAP_ARG_HINTS = (
    "heat", "matrix", "mat", "corr", "conf", "spec", "spectro", "attn",
    "attention", "grid", "cov", "sim", "hist", "density", "kernel", "weight",
)
_IMAGE_ARG_HINTS = (
    "img", "image", "crop", "frame", "photo", "rgb", "patch", "render", "visual", "gt", "pred", "recon",
)
_GRAY_CMAPS = {"gray", "grey", "gist_gray", "binary", "gray_r", "gist_yarg"}


def _discover_sibling_source(img_path: Path) -> Path | None:
    for ext in _SIBLING_SOURCE_EXTS:
        cand = img_path.with_suffix(ext)
        if cand.is_file():
            return cand
    return None


def _extract_inline_topology(src_path: Path | None) -> list[str] | None:
    if src_path is None or not src_path.is_file():
        return None
    text = src_path.read_text(encoding="utf-8", errors="replace")
    for rx in _INLINE_TOPOLOGY_RES:
        m = rx.search(text)
        if m:
            stages = [s.strip() for s in m.group(1).split(",") if s.strip()]
            if stages:
                return stages
    return None


def _call_name(call: ast.Call) -> str:
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    if isinstance(call.func, ast.Name):
        return call.func.id
    return ""


def _eval_py_val(node: ast.AST | None, consts: dict[str, Any]) -> Any:
    if node is None:
        return None
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name) and node.id in consts:
        return consts[node.id]
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        inner = _eval_py_val(node.operand, consts)
        if isinstance(inner, (int, float)) and not isinstance(inner, bool):
            return -inner if isinstance(node.op, ast.USub) else inner
    if isinstance(node, (ast.Tuple, ast.List)):
        vals = [_eval_py_val(el, consts) for el in node.elts]
        if all(v is not None for v in vals):
            return tuple(vals) if isinstance(node, ast.Tuple) else vals
    if isinstance(node, ast.JoinedStr):
        parts: list[str] = []
        for v in node.values:
            if isinstance(v, ast.Constant) and isinstance(v.value, str):
                parts.append(v.value)
            else:
                parts.append("0.0")
        return "".join(parts)
    return None


def _build_py_const_map(tree: ast.AST) -> dict[str, Any]:
    consts: dict[str, Any] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            val = _eval_py_val(node.value, consts)
            if val is not None:
                consts[node.targets[0].id] = val
    return consts


def _is_low_contrast_gray(val: Any) -> bool:
    """Return True for light/mid neutral gray text (chroma < 25 and luminance > 0.55) without flagging vivid accents."""
    if isinstance(val, str):
        s = val.strip().lower()
        if not s:
            return False
        if s in _LOW_CONTRAST_GRAY_NAMES:
            return True
        if s.startswith("#"):
            hx = s[1:]
            if len(hx) in (3, 4) and all(c in "0123456789abcdef" for c in hx):
                r, g, b = (int(hx[i] * 2, 16) for i in range(3))
            elif len(hx) in (6, 8) and all(c in "0123456789abcdef" for c in hx):
                r, g, b = int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16)
            else:
                return False
            chroma = max(r, g, b) - min(r, g, b)
            lum = (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255.0
            return chroma < 25 and lum > 0.55
        try:
            f = float(s)
        except ValueError:
            return False
        return 0.55 < f <= 1.0
    if isinstance(val, (tuple, list)) and len(val) in (3, 4) and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in val[:3]):
        rgb = [float(x) for x in val[:3]]
        if max(rgb) <= 1.0:
            rgb = [c * 255.0 for c in rgb]
        chroma = max(rgb) - min(rgb)
        lum = (0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]) / 255.0
        return chroma < 25.0 and lum > 0.55
    return False


def _parse_float_attr(val: str | None, default: float = 0.0) -> float:
    if not val:
        return default
    m = re.search(r"[-+]?\d*\.?\d+", str(val))
    return float(m.group(0)) if m else default


def _extract_source_text_nodes(src_path: Path | None) -> tuple[list[dict[str, Any]], dict[str, int]]:
    if src_path is None or not src_path.exists():
        return [], {}
    text = src_path.read_text(encoding="utf-8", errors="replace")
    text_lower = text.lower()
    suffix = src_path.suffix.lower()
    nodes: list[dict[str, Any]] = []
    stats = {
        "boxes": 0,
        "visual_primitives": 0,
        "arrows": 0,
        "large_card_rects": 0,
        "heavy_border_rects": 0,
        "medium_boxes": 0,
        "shadow_filters": 0,
        "gradients": 0,
        "bezier_curves": 0,
        "ortho_pipes": 0,
        "polygons": 0,
        "tailwind_saas_hits": sum(1 for tok in _TAILWIND_SAAS_TOKENS if tok in text_lower),
    }

    if suffix in (".svg", ".html", ".htm"):
        svg_chunks = re.findall(r"<svg[\s\S]*?</svg>", text, flags=re.IGNORECASE)
        if not svg_chunks and suffix == ".svg":
            svg_chunks = [text]
        for chunk in svg_chunks:
            try:
                root = ET.fromstring(chunk)
            except ET.ParseError:
                clean = re.sub(r"&(?!amp;|lt;|gt;|quot;|apos;|#)", "&amp;", chunk)
                try:
                    root = ET.fromstring(clean)
                except ET.ParseError:
                    root = None
            if root is not None:
                vb = root.attrib.get("viewBox", "")
                vb_nums = [float(x) for x in re.findall(r"[-+]?\d*\.?\d+", vb)]
                vb_x = vb_nums[0] if len(vb_nums) >= 4 else 0.0
                vb_y = vb_nums[1] if len(vb_nums) >= 4 else 0.0
                canvas_w = vb_nums[2] if len(vb_nums) >= 4 else _parse_float_attr(root.attrib.get("width"), 1350.0)
                canvas_h = vb_nums[3] if len(vb_nums) >= 4 else _parse_float_attr(root.attrib.get("height"), 450.0)
                canvas_area = max(1.0, canvas_w * canvas_h)
                stats["canvas_x"] = vb_x
                stats["canvas_y"] = vb_y
                stats["canvas_w"] = canvas_w
                stats["canvas_h"] = canvas_h

                def _walk_svg(el, tx: float = 0.0, ty: float = 0.0, complex_tf: bool = False) -> None:
                    tf = el.attrib.get("transform", "")
                    cur_complex = complex_tf or bool(re.search(r"\b(?:matrix|rotate|scale|skew[XY])\s*\(", tf))
                    for m_tr in re.finditer(r"translate\(\s*([-+]?\d*\.?\d+)(?:[\s,]+([-+]?\d*\.?\d+))?\s*\)", tf):
                        tx += float(m_tr.group(1))
                        ty += float(m_tr.group(2) or 0.0)
                    tag = el.tag.split("}")[-1].lower()
                    if tag in ("filter", "fedropshadow"):
                        stats["shadow_filters"] += 1
                    elif tag in ("lineargradient", "radialgradient"):
                        stats["gradients"] += 1
                    elif tag == "rect":
                        stats["boxes"] += 1
                        rw = _parse_float_attr(el.attrib.get("width"))
                        rh = _parse_float_attr(el.attrib.get("height"))
                        area = rw * rh
                        fill = el.attrib.get("fill", "").strip().lower()
                        sw = _parse_float_attr(el.attrib.get("stroke-width"), 0.0)
                        stroke = el.attrib.get("stroke", "none").strip().lower()
                        is_bg_canvas = area >= 0.85 * canvas_area and fill in ("#ffffff", "#fff", "white")
                        if not is_bg_canvas:
                            if area >= 0.10 * canvas_area:
                                stats["large_card_rects"] += 1
                            if rw > 24 and rh > 18:
                                stats["medium_boxes"] += 1
                            if stroke not in ("", "none") and sw >= 1.55 and fill not in ("", "none"):
                                stats["heavy_border_rects"] += 1
                    elif tag in ("circle", "ellipse", "polygon", "polyline"):
                        stats["visual_primitives"] += 1
                        if tag == "polygon":
                            stats["polygons"] += 1
                    elif tag == "path":
                        d = el.attrib.get("d", "")
                        has_curve = bool(re.search(r"[CcSsQqTtAa]", d))
                        l_count = len(re.findall(r"\bL\b|\sL\s", " " + d + " "))
                        if has_curve:
                            stats["bezier_curves"] += 1
                        elif l_count >= 3 and "z" not in d.lower():
                            stats["ortho_pipes"] += 1
                        if len(d) > 25:
                            stats["visual_primitives"] += 1
                        else:
                            stats["arrows"] += 1
                    elif tag == "line":
                        stats["arrows"] += 1
                    elif tag == "text":
                        txt = "".join(el.itertext()).strip()
                        if txt:
                            fs_raw = el.attrib.get("font-size", "")
                            if not fs_raw:
                                st_m = re.search(r"font-size\s*:\s*([0-9.]+)", el.attrib.get("style", ""), re.I)
                                fs_raw = st_m.group(1) if st_m else "10"
                            m_fs = re.search(r"[\d.]+", fs_raw)
                            fs = float(m_fs.group(0)) if m_fs else 10.0
                            lx = _parse_float_attr(el.attrib.get("x"), 0.0) + tx
                            ly = _parse_float_attr(el.attrib.get("y"), 0.0) + ty
                            nodes.append({
                                "text": txt,
                                "font_size": fs,
                                "font_family": el.attrib.get("font-family", ""),
                                "x": lx,
                                "y": ly,
                                "anchor": el.attrib.get("text-anchor", "start").strip().lower(),
                                "complex_tf": cur_complex,
                                "words": len(txt.split()),
                            })
                        return  # avoid double-counting child <tspan>
                    for child in el:
                        _walk_svg(child, tx, ty, cur_complex)

                _walk_svg(root)
        if not nodes:
            for m in re.finditer(r"<text[^>]*>([\s\S]*?)</text>", text):
                plain = re.sub(r"<[^>]+>", "", m.group(1)).strip()
                if plain:
                    nodes.append({"text": plain, "font_size": 10.0, "words": len(plain.split())})
        return nodes, stats

    if suffix == ".tex":
        # Strip comments first
        no_cmt = re.sub(r"(?<!\\)%[^\n]*", "", text)
        stats["visual_primitives"] += len(re.findall(r"\b(?:ellipse|circle|trapezium|arc|controls|bend\s+left|bend\s+right|plot|polygon)\b", no_cmt))
        stats["visual_primitives"] += len(re.findall(r"\\(?:fill|draw)\b", no_cmt))
        stats["bezier_curves"] += len(re.findall(r"\b(?:controls|bend\s+left|bend\s+right|out=|in=)\b", no_cmt))
        stats["shadow_filters"] += len(re.findall(r"\b(?:drop\s+shadow|circular\s+drop\s+shadow)\b", no_cmt))
        stats["gradients"] += len(re.findall(r"\\shade\b|\bshading=", no_cmt))
        stats["boxes"] += len(re.findall(r"\brectangle\b|\bdraw[^;\n]*\bnode\[[^\]]*(?:draw|rectangle)", no_cmt))

        # Parse node labels with balanced braces after `node ... {` (supports `[opts]`, `(name)`, `at (x,y)` in any order)
        i = 0
        n_len = len(no_cmt)
        while i < n_len:
            m = _TIKZ_NODE_RE.search(no_cmt, i)
            if not m:
                break
            header_txt = m.group(0)
            start = m.end()
            depth = 1
            j = start
            while j < n_len and depth > 0:
                ch = no_cmt[j]
                if ch == "{" and (j == 0 or no_cmt[j - 1] != "\\"):
                    depth += 1
                elif ch == "}" and (j == 0 or no_cmt[j - 1] != "\\"):
                    depth -= 1
                j += 1
            raw_lbl = no_cmt[start:j - 1].strip()
            i = j
            if not raw_lbl:
                continue
            has_tiny = bool(re.search(r"\\tiny\b", header_txt) or re.search(r"\\tiny\b", raw_lbl))
            plain = re.sub(r"\\(?:textbf|textit|textrm|textsf|mathsf|mathrm|small|footnotesize|scriptsize|tiny)\s*\{([^}]*)\}", r"\1", raw_lbl)
            plain = re.sub(r"\\(?:textbf|textit|textrm|textsf|mathsf|mathrm|small|footnotesize|scriptsize|tiny)\b", " ", plain)
            plain = plain.replace("\\\\", " ").strip()
            plain = " ".join(plain.split())
            if plain:
                nodes.append({"text": plain, "font_size": 5.5 if has_tiny else 9.5, "raw": raw_lbl, "words": len(plain.split()), "tiny": has_tiny})
        return nodes, stats

    # Python AST extraction: inspect visible rendered label arguments (handles multiline calls, kwargs, and label lists)
    if suffix == ".py":
        seen: set[str] = set()

        def _add_label(val: Any) -> None:
            if isinstance(val, str):
                s = re.sub(r"\{[^}]+\}", "0.0", val).strip()
                if s and len(s) >= 2 and s not in seen and s not in ("<->", "->"):
                    seen.add(s)
                    nodes.append({"text": s, "font_size": 9.2, "words": len(s.split())})
            elif isinstance(val, (list, tuple)):
                for item in val:
                    if isinstance(item, str):
                        _add_label(item)

        try:
            tree = ast.parse(text)
        except SyntaxError:
            tree = None
        if tree is not None:
            consts = _build_py_const_map(tree)
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                cname = _call_name(node)
                kws = {kw.arg: kw.value for kw in node.keywords if kw.arg}
                if "label" in kws:
                    _add_label(_eval_py_val(kws["label"], consts))
                if cname in ("set_xlabel", "set_ylabel", "xlabel", "ylabel", "set_title", "title", "suptitle"):
                    target_arg = node.args[0] if node.args else (kws.get("label") or kws.get("xlabel") or kws.get("ylabel") or kws.get("t") or kws.get("s"))
                    _add_label(_eval_py_val(target_arg, consts))
                elif cname in ("annotate", "add_direct_label"):
                    target_arg = node.args[0] if node.args else (kws.get("text") or kws.get("s"))
                    _add_label(_eval_py_val(target_arg, consts))
                elif cname in ("text", "figtext"):
                    target_arg = node.args[2] if len(node.args) >= 3 else (kws.get("s") or kws.get("text"))
                    _add_label(_eval_py_val(target_arg, consts))
                elif cname in ("set_xticklabels", "set_yticklabels", "legend"):
                    target_arg = node.args[0] if node.args else kws.get("labels")
                    _add_label(_eval_py_val(target_arg, consts))
            return nodes, stats

        label_pats = [
            r'(?:label|set_xlabel|set_ylabel|set_title|title|suptitle)\(\s*r?f?["\']([^"\'\n]{2,120})["\']',
            r'\blabel\s*=\s*r?f?["\']([^"\'\n]{2,120})["\']',
            r'\b(?:annotate|add_direct_label)\([^\n]*?r?f?["\']([^"\'\n]{2,120})["\']',
            r'\b(?:text|figtext)\([^\n]*?,\s*r?f?["\']([^"\'\n]{2,120})["\']',
        ]
        for pat in label_pats:
            for m in re.finditer(pat, text):
                _add_label(m.group(1))
        return nodes, stats

    for m in re.finditer(r'["\']([^"\'\n]{2,120})["\']', text):
        s = m.group(1).strip()
        if s.startswith("#") or "/" in s or s.endswith((".png", ".svg", ".json", ".py")):
            continue
        nodes.append({"text": s, "font_size": 9.5, "words": len(s.split())})
    return nodes, stats


def _detect_svg_geometry_issues(nodes: list[dict[str, Any]], stats: dict[str, Any]) -> list[str]:
    """Detect SVG <text> label overlaps and out-of-viewBox clipping deterministically (0 LLM tokens)."""
    cw = stats.get("canvas_w")
    ch = stats.get("canvas_h")
    if not cw or not ch or not nodes:
        return []
    cx0 = float(stats.get("canvas_x", 0.0))
    cy0 = float(stats.get("canvas_y", 0.0))
    cx1 = cx0 + float(cw)
    cy1 = cy0 + float(ch)
    issues: list[str] = []
    boxes: list[tuple[float, float, float, float, str]] = []
    for n in nodes:
        if n.get("complex_tf") or not isinstance(n.get("x"), (int, float)):
            continue
        txt = str(n.get("text") or "").strip()
        if not txt:
            continue
        fs = float(n.get("font_size") or 10.0)
        cjk = sum(1 for c in txt if "\u4e00" <= c <= "\u9fff")
        est_w = max(fs * 0.6, (len(txt) - cjk) * fs * 0.52 + cjk * fs * 0.95)
        est_h = fs * 0.85
        x = float(n["x"])
        y = float(n["y"])
        anchor = n.get("anchor", "start")
        if anchor == "middle":
            x0, x1 = x - 0.5 * est_w, x + 0.5 * est_w
        elif anchor == "end":
            x0, x1 = x - est_w, x
        else:
            x0, x1 = x, x + est_w
        y0, y1 = y - est_h, y + 0.18 * fs
        if x0 < cx0 - 4.0 or x1 > cx1 + 4.0 or y0 < cy0 - 4.0 or y1 > cy1 + 4.0:
            issues.append(f"clip: '{txt[:28]}' bbox ({x0:.0f},{y0:.0f})-({x1:.0f},{y1:.0f}) exceeds viewBox ({cx0:.0f},{cy0:.0f})-({cx1:.0f},{cy1:.0f})")
        boxes.append((x0, y0, x1, y1, txt))

    for i in range(len(boxes)):
        ax0, ay0, ax1, ay1, atxt = boxes[i]
        for j in range(i + 1, len(boxes)):
            bx0, by0, bx1, by1, btxt = boxes[j]
            ix = min(ax1, bx1) - max(ax0, bx0)
            iy = min(ay1, by1) - max(ay0, by0)
            if ix > 3.0 and iy > 3.0:
                issues.append(f"overlap: '{atxt[:24]}' <-> '{btxt[:24]}' at ({0.5*(max(ax0,bx0)+min(ax1,bx1)):.0f}, {0.5*(max(ay0,by0)+min(ay1,by1)):.0f})")
    return issues


def _detect_ascii_math(nodes: list[dict[str, Any]], src_path: Path | None) -> list[dict[str, str]]:
    """Detect ugly raw ASCII math outside LaTeX `$...$` or rich SVG tspans/HTML sub/sup."""
    if src_path is not None and src_path.suffix.lower() in (".html", ".htm"):
        raw = src_path.read_text(encoding="utf-8", errors="replace")
        raw = re.sub(r"<script[\s\S]*?</script>", " ", raw, flags=re.I)
        raw = re.sub(r"<style[\s\S]*?</style>", " ", raw, flags=re.I)
        candidates = re.findall(r"<text[^>]*>([\s\S]*?)</text>", raw, flags=re.I)
    else:
        candidates = [n.get("raw", n["text"]) for n in nodes]

    hits: list[dict[str, str]] = []
    for raw_txt in candidates:
        cleaned = re.sub(r"\$[^$]+\$", " MATH ", raw_txt)
        cleaned = re.sub(r"<[^>]+>", "", cleaned).strip()
        if not cleaned:
            continue
        for pat, kind in _RAW_ASCII_PATTERNS:
            m = re.search(pat, cleaned)
            if m:
                tok = m.group(0)
                if tok in ("_self", "__main__", "x_pos", "y_pos"):
                    continue
                hits.append({"kind": kind, "token": tok, "context": cleaned[:60]})
    return hits


def _rgb_to_hsv_stats(arr: np.ndarray) -> dict[str, Any]:
    """Compute ink ratio, pure-white continuity, saturation discipline, hue clusters, and congestion."""
    rgb = arr[:, :, :3].astype(np.float32) / 255.0
    h, w, _ = rgb.shape
    cmax = rgb.max(axis=2)
    cmin = rgb.min(axis=2)
    delta = cmax - cmin

    sat = np.zeros_like(cmax)
    nz = cmax > 1e-6
    sat[nz] = delta[nz] / cmax[nz]
    val = cmax

    lum = 0.2126 * rgb[:, :, 0] + 0.7152 * rgb[:, :, 1] + 0.0722 * rgb[:, :, 2]

    is_white = (lum > 0.965) & (sat < 0.05)
    pure_white_ratio = float(((lum > 0.985) & (sat < 0.02)).mean())
    ink_ratio = float((~is_white).mean())
    whitespace_ratio = float(is_white.mean())

    pad_y, pad_x = max(2, int(0.02 * h)), max(2, int(0.02 * w))
    rim_ink = max(
        float((~is_white[:pad_y, :]).mean()),
        float((~is_white[-pad_y:, :]).mean()),
        float((~is_white[:, :pad_x]).mean()),
        float((~is_white[:, -pad_x:]).mean()),
    )

    gh, gw = max(1, h // 10), max(1, w // 10)
    block_inks = []
    for r in range(10):
        for c in range(10):
            patch = ~is_white[r * gh:(r + 1) * gh, c * gw:(c + 1) * gw]
            if patch.size:
                block_inks.append(float(patch.mean()))
    p95_congestion = float(np.percentile(block_inks, 95)) if block_inks else ink_ratio

    chroma_mask = (sat > 0.10) & (val > 0.15)
    if chroma_mask.any():
        r_c, g_c, b_c = rgb[:, :, 0], rgb[:, :, 1], rgb[:, :, 2]
        hue = np.zeros_like(cmax)
        mask_r = chroma_mask & (cmax == r_c) & (delta > 1e-6)
        mask_g = chroma_mask & (cmax == g_c) & (delta > 1e-6)
        mask_b = chroma_mask & (cmax == b_c) & (delta > 1e-6)
        hue[mask_r] = 60.0 * (((g_c[mask_r] - b_c[mask_r]) / delta[mask_r]) % 6.0)
        hue[mask_g] = 60.0 * (((b_c[mask_g] - r_c[mask_g]) / delta[mask_g]) + 2.0)
        hue[mask_b] = 60.0 * (((r_c[mask_b] - g_c[mask_b]) / delta[mask_b]) + 4.0)
        vals_h = hue[chroma_mask]
        hist, _ = np.histogram(vals_h, bins=18, range=(0, 360))
        sig_bins = int((hist > max(50, vals_h.size * 0.025)).sum())
    else:
        sig_bins = 0

    fill_mask = (~is_white) & (lum > 0.65)
    fill_s95 = float(np.percentile(sat[fill_mask], 95)) if fill_mask.sum() > 100 else 0.0

    dark_mask = lum < 0.45
    high_sat_accent = float(((sat > 0.35) & (val > 0.25) & (lum < 0.80)).mean())
    lum_fg_std = float(lum[~is_white].std()) if (~is_white).sum() > 100 else 0.0
    contrast_proxy = float((np.percentile(lum[is_white], 50) + 0.05) / (np.percentile(lum[dark_mask], 25) + 0.05)) if (is_white.any() and dark_mask.any()) else 4.5

    return {
        "width": int(w),
        "height": int(h),
        "aspect": round(w / max(1, h), 3),
        "ink_ratio": round(ink_ratio, 4),
        "whitespace_ratio": round(whitespace_ratio, 4),
        "pure_white_ratio": round(pure_white_ratio, 4),
        "rim_ink_max": round(rim_ink, 4),
        "p95_local_congestion": round(p95_congestion, 4),
        "chromatic_hue_clusters": sig_bins,
        "surface_fill_sat_p95": round(fill_s95, 4),
        "focal_accent_ratio": round(high_sat_accent, 4),
        "grayscale_lum_std": round(lum_fg_std, 4),
        "contrast_ratio_proxy": round(contrast_proxy, 2),
    }


def _is_font_size_rc_key(key: str) -> bool:
    """Return True only for Matplotlib font-size rcParams keys, excluding tick/marker geometry sizes."""
    kl = key.strip().lower()
    return kl == "font.size" or kl.endswith(("fontsize", "labelsize", "titlesize"))


def _detect_source_quality_issues(
    src_path: Path | None,
    nodes: list[dict[str, Any]],
    topology_stages: list[str] | None = None,
) -> list[str]:
    """Deterministic source checks for Matplotlib aspect distortion, tiny fonts, gray text, and code topology."""
    issues: list[str] = []
    suffix = src_path.suffix.lower() if (src_path is not None and src_path.is_file()) else ""
    if suffix == ".py" and src_path is not None:
        code = src_path.read_text(encoding="utf-8", errors="ignore")
        try:
            tree = ast.parse(code)
        except SyntaxError:
            tree = None
        if tree is not None:
            consts = _build_py_const_map(tree)
            found_aspect = False
            found_tiny = False
            found_gray = False
            for node in ast.walk(tree):
                if isinstance(node, ast.Assign) and not found_tiny:
                    val = _eval_py_val(node.value, consts)
                    if isinstance(val, (int, float)) and not isinstance(val, bool) and val < 7.0:
                        for tgt in node.targets:
                            if isinstance(tgt, ast.Subscript):
                                sl = _eval_py_val(tgt.slice, consts)
                                if isinstance(sl, str) and _is_font_size_rc_key(sl):
                                    issues.append(f"tiny_font_pt: rcParams[{sl!r}]={val} < 7pt print legibility floor")
                                    found_tiny = True
                                    break
                if not isinstance(node, ast.Call):
                    continue
                cname = _call_name(node)
                kws = {kw.arg: kw.value for kw in node.keywords if kw.arg}
                if cname == "imshow" and not found_aspect:
                    aspect_val = _eval_py_val(kws.get("aspect"), consts)
                    if isinstance(aspect_val, str) and aspect_val.strip().lower() == "auto":
                        arg0_src = ast.unparse(node.args[0]).lower() if node.args else ""
                        is_matrix = any(tok in arg0_src for tok in _HEATMAP_ARG_HINTS)
                        is_image = any(tok in arg0_src for tok in _IMAGE_ARG_HINTS)
                        cmap_val = _eval_py_val(kws.get("cmap"), consts)
                        has_heatmap_cmap = isinstance(cmap_val, str) and cmap_val.strip().lower() not in _GRAY_CMAPS
                        if not is_matrix and not (has_heatmap_cmap and not is_image):
                            issues.append(
                                "aspect_mismatch: imshow(..., aspect='auto') risks stretching image panels; "
                                "omit aspect or use aspect='equal'"
                            )
                            found_aspect = True
                if not found_tiny:
                    rc_group = _eval_py_val(node.args[0], consts) if (cname == "rc" and node.args) else ""
                    if cname in (_PY_TEXT_CALLS | {"FontProperties"}) or (
                        cname == "rc" and isinstance(rc_group, str) and rc_group.strip().lower() == "font"
                    ):
                        font_keys = ("fontsize", "labelsize", "titlesize", "size")
                    else:
                        font_keys = ("fontsize", "labelsize", "titlesize")
                    for key in font_keys:
                        if key in kws:
                            fval = _eval_py_val(kws[key], consts)
                            if isinstance(fval, (int, float)) and not isinstance(fval, bool) and fval < 7.0:
                                issues.append(f"tiny_font_pt: {key}={fval} < 7pt print legibility floor")
                                found_tiny = True
                                break
                if not found_tiny and cname == "update" and node.args and isinstance(node.args[0], ast.Dict):
                    for dk, dv in zip(node.args[0].keys, node.args[0].values):
                        kval = _eval_py_val(dk, consts)
                        vval = _eval_py_val(dv, consts)
                        if (
                            isinstance(kval, str)
                            and _is_font_size_rc_key(kval)
                            and isinstance(vval, (int, float))
                            and not isinstance(vval, bool)
                            and vval < 7.0
                        ):
                            issues.append(f"tiny_font_pt: rcParams[{kval!r}]={vval} < 7pt print legibility floor")
                            found_tiny = True
                            break
                if cname in _PY_TEXT_CALLS and not found_gray:
                    for ckey in ("color", "c"):
                        if ckey in kws:
                            cval = _eval_py_val(kws[ckey], consts)
                            if _is_low_contrast_gray(cval):
                                issues.append(
                                    f"low_contrast_gray_text: avoid light/mid-gray text ({cval!r}); use #000000/#222222"
                                )
                                found_gray = True
                                break
        else:
            for m in re.finditer(r"\b(?:fontsize|labelsize|titlesize)\s*=\s*([0-9]+(?:\.[0-9]+)?)\b", code):
                if float(m.group(1)) < 7.0:
                    issues.append(f"tiny_font_pt: fontsize={m.group(1)} < 7pt print legibility floor")
                    break
    elif suffix in (".svg", ".html", ".htm"):
        sizes = [float(n["font_size"]) for n in nodes if isinstance(n.get("font_size"), (int, float))]
        if sizes and min(sizes) < 7.0:
            issues.append(f"tiny_font_pt: SVG/HTML font-size={min(sizes):g} < 7pt print legibility floor")
    elif suffix == ".tex":
        if any(n.get("tiny") for n in nodes):
            issues.append("tiny_font_pt: TikZ \\tiny (<7pt print legibility floor)")
    if topology_stages:
        corpus = " ".join(str(n.get("text", "")) for n in nodes).lower()
        for stage in topology_stages:
            st = stage.strip()
            if st and st.lower() not in corpus:
                issues.append(f"topology_missing: required model stage '{st}' absent from figure labels")
    return issues


def audit_figure(
    image_path: str | Path,
    source_path: str | Path | None = None,
    figure_kind: str = "auto",
    topology_stages: list[str] | None = None,
) -> dict[str, Any]:
    """Score a figure (PNG/JPG + optional TeX/SVG/HTML/Py source) from 0 to 100 across 9 dimensions."""
    img_p = Path(image_path)
    src_p = Path(source_path) if source_path else _discover_sibling_source(img_p)
    if src_p is not None and not src_p.is_file():
        raise FileNotFoundError(f"--source file not found: {src_p}")
    effective_topology = topology_stages if topology_stages is not None else _extract_inline_topology(src_p)
    if Image is None or np is None:
        raise RuntimeError(
            "audit_figure requires Pillow and NumPy (`pip install pillow numpy`) to inspect raster images."
        )
    with Image.open(img_p) as raw_im:
        if raw_im.mode in ("RGBA", "LA") or "transparency" in raw_im.info:
            rgba = raw_im.convert("RGBA")
            bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
            im_rgb = Image.alpha_composite(bg, rgba).convert("RGB")
        else:
            im_rgb = raw_im.convert("RGB")
        arr = np.array(im_rgb)
    px = _rgb_to_hsv_stats(arr)

    nodes, svg_stats = _extract_source_text_nodes(src_p)
    ascii_hits = _detect_ascii_math(nodes, src_p)
    geom_issues = _detect_svg_geometry_issues(nodes, svg_stats) if src_p and src_p.suffix.lower() in (".svg", ".html", ".htm") else []
    geom_issues.extend(_detect_source_quality_issues(src_p, nodes, topology_stages=effective_topology))

    if figure_kind == "auto":
        name_l = img_p.name.lower()
        if "fig1" in name_l or "method" in name_l or "arch" in name_l:
            figure_kind = "diagram"
        elif any(k in name_l for k in ("fig2", "fig3", "curve", "roofline", "plot", "panel")):
            figure_kind = "plot"
        else:
            figure_kind = "reference"

    # 1. Visual-vs-Prose Discipline (12 pts)
    if nodes and src_p and src_p.suffix.lower() in (".svg", ".html", ".htm", ".tex"):
        total_words = sum(n["words"] for n in nodes)
        prose_boxes = sum(1 for n in nodes if n["words"] >= 10)
        prose_score = 12.0
        if total_words > 95:
            prose_score -= min(5.0, (total_words - 95) * 0.12)
        prose_score -= min(5.0, prose_boxes * 2.5)
        if figure_kind == "diagram" and svg_stats.get("visual_primitives", 0) < 6:
            prose_score -= 4.0
        prose_score = max(0.0, round(prose_score, 2))
    else:
        total_words = len(nodes) * 4 if nodes else -1
        prose_boxes = sum(1 for n in nodes if n["words"] >= 11)
        prose_score = 10.5 if px["p95_local_congestion"] <= 0.42 else max(5.0, 10.5 - (px["p95_local_congestion"] - 0.42) * 18.0)
        prose_score = round(prose_score, 2)

    # 2. Zero ASCII-Math Typography Gate (15 pts)
    if src_p is not None:
        math_score = max(0.0, 15.0 - 3.5 * len(ascii_hits))
    else:
        math_score = 13.5

    # 3. Ink Density & Whitespace Breathing (12 pts)
    ink = px["ink_ratio"]
    ws_score = 12.0
    if ink > 0.38:
        ws_score -= min(5.0, (ink - 0.38) * 30.0)
    elif ink < 0.06:
        ws_score -= min(4.0, (0.06 - ink) * 65.0)
    if px["rim_ink_max"] > 0.15:
        ws_score -= min(3.5, (px["rim_ink_max"] - 0.15) * 14.0)
    if px["p95_local_congestion"] > 0.55:
        ws_score -= min(4.0, (px["p95_local_congestion"] - 0.55) * 16.0)
    ws_score = max(0.0, round(ws_score, 2))

    # 4. Chromatic Discipline & Pastel Surface Cap (12 pts)
    sat95 = px["surface_fill_sat_p95"]
    hues = px["chromatic_hue_clusters"]
    color_score = 12.0
    if sat95 > 0.25:
        color_score -= min(5.0, (sat95 - 0.25) * 18.0)
    if hues > 5:
        color_score -= min(4.0, (hues - 5) * 1.3)
    elif hues == 0:
        color_score -= 1.5
    color_score = max(0.0, round(color_score, 2))

    # 5. Clean Canvas and Vector Styling (15 pts)
    # Real papers use flat matte pastel vector fills on open white paper (#FFFFFF >= 65-75%),
    # ZERO drop shadows, ZERO glossy gradients, ZERO SaaS gray cards, ZERO Tailwind defaults.
    editorial_score = 15.0
    if src_p and src_p.suffix.lower() in (".svg", ".html", ".htm", ".tex"):
        if svg_stats.get("shadow_filters", 0) >= 1:
            editorial_score -= min(3.0, svg_stats["shadow_filters"] * 1.5)
        if svg_stats.get("gradients", 0) >= 3:
            editorial_score -= 1.5
        if svg_stats.get("large_card_rects", 0) >= 2:
            editorial_score -= min(4.5, (svg_stats["large_card_rects"] - 1) * 1.4)
        if svg_stats.get("heavy_border_rects", 0) >= 2:
            editorial_score -= min(2.5, svg_stats["heavy_border_rects"] * 0.7)
        if svg_stats.get("medium_boxes", 0) > 12:
            editorial_score -= min(2.5, (svg_stats["medium_boxes"] - 12) * 0.35)
        if svg_stats.get("tailwind_saas_hits", 0) >= 3:
            editorial_score -= 2.5
        if svg_stats.get("ortho_pipes", 0) >= 1:
            editorial_score -= min(2.0, svg_stats["ortho_pipes"] * 1.5)
        if figure_kind == "diagram":
            if px["pure_white_ratio"] < 0.65:
                editorial_score -= min(4.0, (0.65 - px["pure_white_ratio"]) * 18.0)
    else:
        if px["pure_white_ratio"] < 0.50:
            editorial_score -= min(3.5, (0.50 - px["pure_white_ratio"]) * 12.0)
        if sat95 > 0.38:
            editorial_score -= min(2.0, (sat95 - 0.38) * 6.0)
    editorial_score = max(0.0, round(editorial_score, 2))

    # 6. Perceptual Contrast & Grayscale Separability (9 pts)
    acc_score = 9.0
    if px["contrast_ratio_proxy"] < 4.5:
        acc_score -= min(4.5, (4.5 - px["contrast_ratio_proxy"]) * 1.8)
    if px["grayscale_lum_std"] < 0.12:
        acc_score -= 2.0
    acc_score = max(0.0, round(acc_score, 2))

    # 7. Typographic Hierarchy & Print Legibility (9 pts)
    if nodes and src_p and src_p.suffix.lower() in (".svg", ".html", ".htm"):
        sizes = [n.get("font_size", 9.5) for n in nodes]
        min_fs = min(sizes)
        max_fs = max(sizes)
        typo_score = 9.0
        if min_fs < 7.0:
            typo_score -= min(3.5, (7.0 - min_fs) * 1.4)
        if max_fs - min_fs < 1.5:
            typo_score -= 1.5
    elif src_p and src_p.suffix.lower() == ".tex":
        typo_score = 9.0  # native LaTeX/TiKZ font hierarchy
    else:
        typo_score = 8.2 if px["width"] >= 1000 else 6.8
    typo_score = round(typo_score, 2)

    # 8. Geometric Alignment & Clean Framing (8 pts)
    align_score = 8.0
    if px["aspect"] < 1.1 and figure_kind == "diagram":
        align_score -= 1.0
    if px["rim_ink_max"] > 0.08:
        align_score -= 1.2
    if geom_issues:
        align_score -= min(4.5, len(geom_issues) * 1.5)
    align_score = max(0.0, round(align_score, 2))

    # 9. Focal Anchor & Data-Ink Integrity (8 pts)
    focal_score = 8.0
    if px["focal_accent_ratio"] < 0.004:
        focal_score -= 2.0
    elif px["focal_accent_ratio"] > 0.25:
        focal_score -= 3.0
    focal_score = max(0.0, round(focal_score, 2))

    total = round(
        prose_score + math_score + ws_score + color_score + editorial_score + acc_score + typo_score + align_score + focal_score,
        2,
    )

    if px["pure_white_ratio"] >= 0.98 or px["ink_ratio"] <= 0.005:
        total = min(total, 40.0)
    blocking_issues = [
        gi for gi in geom_issues
        if gi.startswith(("topology_missing:", "tiny_font_pt:"))
    ]
    grade = "ORAL" if total >= 90 else ("ACCEPT" if total >= 82 else ("BORDERLINE" if total >= 72 else "REJECT"))
    if blocking_issues:
        grade = "REJECT"
    return {
        "image": str(img_p),
        "source": str(src_p) if src_p else None,
        "kind": figure_kind,
        "total_score": total,
        "grade": grade,
        "blocking_issues": blocking_issues,
        "dimensions": {
            "prose_box_12": prose_score,
            "math_typo_15": math_score,
            "whitespace_12": ws_score,
            "color_harmony_12": color_score,
            "editorial_craft_15": editorial_score,
            "accessibility_9": acc_score,
            "typography_9": typo_score,
            "alignment_8": align_score,
            "focal_anchor_8": focal_score,
        },
        "metrics": {
            **px,
            "word_count": total_words,
            "prose_boxes_ge10w": prose_boxes,
            "svg_boxes": svg_stats.get("boxes", -1),
            "svg_large_cards": svg_stats.get("large_card_rects", -1),
            "svg_heavy_borders": svg_stats.get("heavy_border_rects", -1),
            "svg_shadow_filters": svg_stats.get("shadow_filters", -1),
            "svg_gradients": svg_stats.get("gradients", -1),
            "svg_bezier_curves": svg_stats.get("bezier_curves", -1),
            "svg_ortho_pipes": svg_stats.get("ortho_pipes", -1),
            "tailwind_saas_hits": svg_stats.get("tailwind_saas_hits", -1),
            "svg_visual_primitives": svg_stats.get("visual_primitives", -1),
            "ascii_math_violations": len(ascii_hits),
            "ascii_math_samples": ascii_hits[:8],
            "geometry_issues": len(geom_issues),
            "geometry_issue_samples": geom_issues[:8],
        },
    }


def main() -> None:
    p = argparse.ArgumentParser(description="Score publication figure layout, typography, and styling.")
    p.add_argument("images", nargs="+", help="PNG/JPG image path(s)")
    p.add_argument("--source", default=None, help="Optional TeX/SVG/HTML/Py source for text, math & craft AST audit")
    p.add_argument("--kind", choices=("auto", "diagram", "plot", "reference"), default="auto")
    p.add_argument("--topology-spec", default="", help="comma-separated required model stage labels to verify against figure text")
    p.add_argument("--json-out", default=None)
    args = p.parse_args()

    stages = [s.strip() for s in args.topology_spec.split(",") if s.strip()] if args.topology_spec else None
    results = [audit_figure(im, source_path=args.source, figure_kind=args.kind, topology_stages=stages) for im in args.images]
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(results, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    for r in results:
        d = r["dimensions"]
        m = r["metrics"]
        print(
            f"[{r['grade']:10s} {r['total_score']:5.1f}/100] {Path(r['image']).name:32s} | "
            f"prose={d['prose_box_12']:.1f} math={d['math_typo_15']:.1f} ws={d['whitespace_12']:.1f} "
            f"col={d['color_harmony_12']:.1f} edit={d['editorial_craft_15']:.1f} | "
            f"white={m['pure_white_ratio']:.2f} sat95={m['surface_fill_sat_p95']:.2f} ascii={m['ascii_math_violations']} geom={m['geometry_issues']}"
        )
        for gi in m.get("geometry_issue_samples", []):
            print(f"  - [GEOM] {gi}")
    if any(r["grade"] == "REJECT" or r.get("blocking_issues") for r in results):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
