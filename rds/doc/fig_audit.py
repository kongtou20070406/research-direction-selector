"""Deterministic physical, readability & figure-to-paper parity gate (`rds.doc.fig_audit`)."""
from __future__ import annotations
import ast, json, math, operator, re, statistics, xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Sequence
from rds.doc import fig_render, pdf_visual, tex_parse
np: Any = None
Image: Any = None
fitz: Any = None
_UNK = object()
_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}
_TOPO_RES = (
    re.compile(r"^\s*[#%]\s*@topology\s*:\s*([^\r\n]+)", re.I | re.M),
    re.compile(r"<!--\s*@topology\s*:\s*([\s\S]*?)-->", re.I),
)
_ASCII_PATS = (
    (r"\bz_hat\b|\bDelta\s+[A-Za-z]|\bmu\s*\(", "ascii_math_word"),
    (r"(?<!\$)\b[A-Za-z0-9]+\^(?:\{[^}]+\}|-?[A-Za-z0-9]+)", "caret_superscript"),
    (r"(?<![A-Za-z$\\/])[A-Za-z]_(?:\{[^}]+\}|[A-Za-z0-9]+)", "underscore_subscript"),
    (r"->|<-|=>|<=|>=|!=", "ascii_arrow_or_ineq"),
)
_TIKZ_NODE_RE = re.compile(r"\bnode(?:\s*(?:\[[^\]]*\]|\bat\s*\([^()]*(?:\([^()]*\)[^()]*)*\)|\([^()]*\)))*\s*\{")
_TIKZ_AT_RE = re.compile(r"\bat\s*\(\s*([-+]?\d*\.?\d+)\s*,\s*([-+]?\d*\.?\d+)\s*\)")
_TIKZ_FS_RE = re.compile(r"\\fontsize\s*\{\s*([0-9]+(?:\.[0-9]+)?)\s*\}")
_GRAY_NAMES = {
    "lightgray", "lightgrey", "silver", "gray", "grey", "gainsboro", "darkgray", "darkgrey", "whitesmoke",
    "tab:gray", "tab:grey", "slategray", "slategrey", "lightslategray", "lightslategrey", "#64748b", "#5c6573", "#94a3b8", "#cbd5e1",
}
_PY_TEXT_CALLS = {"text", "figtext", "title", "set_title", "suptitle", "annotate", "add_direct_label", "set_xlabel", "set_ylabel", "xlabel", "ylabel"}
_PY_ARG0_LABELS = (_PY_TEXT_CALLS - {"text", "figtext"}) | {"set_xticklabels", "set_yticklabels", "legend"}
_FONT_FAMILY_RC = {"font.family", "font.sans-serif", "font.serif", "font.monospace"}
_INK_COLOR_RC = {"text.color", "axes.labelcolor", "xtick.color", "ytick.color", "axes.edgecolor"}
_HEATMAP_HINTS = ("heat", "matrix", "mat", "corr", "conf", "spec", "spectro", "attn", "attention", "grid", "cov", "sim", "hist", "density", "kernel", "weight")
_IMAGE_HINTS = ("img", "image", "crop", "frame", "photo", "rgb", "patch", "render", "visual", "gt", "pred", "recon")
_GRAY_CMAPS = {"gray", "grey", "gist_gray", "binary", "gray_r", "gist_yarg"}
_BUILDER_PREFIXES = ("make_", "build_", "plot_", "gen_", "draw_")
_HTML_PAGE_W_RE = re.compile(r"(?:@page\s*\{[^}]*size\s*:|body\s*\{[^}]*width\s*:)\s*([0-9]+(?:\.[0-9]+)?)\s*(cm|mm|in|pt|px)", re.I)
_HTML_SVG_BLOCK_RE = re.compile(r"<svg\b[\s\S]*?</svg>", re.I)
_HTML_SHADOW_FILTER_RE = re.compile(
    r"(?<![A-Za-z0-9_-])(?:box-shadow|text-shadow|filter)\s*:\s*(?!none(?:\s*!important)?\s*(?:[;\"'}]|$))[^\s;\"'}][^;\"'}]*", re.I
)
_HTML_OPACITY_RE = re.compile(r"(?<![A-Za-z0-9_-])opacity\s*:\s*([0-9]*\.?[0-9]+(?:[eE][-+]?[0-9]+)?)\s*(%?)", re.I)
_HTML_PAINT_ORDER_RE = re.compile(r"paint-order\s*[:=]\s*[\"']?[^;\"'>]*stroke", re.I)
_CSS_FS_RE = re.compile(r"font-size\s*:\s*([0-9]+(?:\.[0-9]+)?)\s*(pt|px)", re.I)
_SVG_OPEN_TAG_RE = re.compile(r"<svg\b([^>]*)>", re.I)
_SVG_W_ATTR_RE = re.compile(r"""\bwidth\s*=\s*(?:"([^"]+)"|'([^']+)')""", re.I)
_SVG_STYLE_W_RE = re.compile(r"(?<![A-Za-z0-9_-])(?:max-)?width\s*:\s*([0-9]+(?:\.[0-9]+)?)\s*(%|cm|mm|in|pt|px)", re.I)
_GRID_COLS_RE = re.compile(r"grid-template-columns\s*:\s*([^;\}]+)", re.I)
_FLEX_ROW_RE = re.compile(r"display\s*:\s*flex\b(?![^}]*flex-direction\s*:\s*column)", re.I)
_clip = lambda v, n: str(v or "")[0:n]
_is_font_size_rc_key = lambda key: (kl := key.strip().lower()) == "font.size" or kl.endswith(("fontsize", "labelsize", "titlesize"))
_is_num = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)
_has_dejavu = lambda v: (isinstance(v, str) and "dejavu sans" in v.lower()) or (
    isinstance(v, (list, tuple)) and any(isinstance(x, str) and "dejavu sans" in x.lower() for x in v)
)
_len_to_pt = lambda val, unit: val * {"cm": 72.0 / 2.54, "mm": 72.0 / 25.4, "in": 72.0, "px": 0.75}.get(unit.lower(), 1.0)
_valid_area = lambda val: _is_num(val) and math.isfinite(float(val)) and float(val) >= 0.0
_call_name = lambda n: n.func.attr if isinstance(n.func, ast.Attribute) else (n.func.id if isinstance(n.func, ast.Name) else "")
def _ensure_img_deps() -> tuple[Any, Any]:
    global np, Image
    if np is None or Image is None:
        try:
            import numpy as _np
            from PIL import Image as _Image
            np, Image = _np, _Image
        except ImportError:
            return None, None
    return np, Image
def _ensure_fitz() -> Any:
    try:
        return fitz if fitz is not None else pdf_visual._ensure_fitz()
    except ImportError:
        return None
def _drop_stores(node: ast.AST, env: dict[str, Any]) -> None:
    for n in ast.walk(node):
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
            env[n.id] = _UNK
def _apply_assign(st: ast.stmt, env: dict[str, Any]) -> None:
    if isinstance(st, ast.Assign):
        val = _eval_py_val(st.value, env)
        for tgt in st.targets:
            if isinstance(tgt, ast.Name):
                env[tgt.id] = val if val is not None else _UNK
            else:
                _drop_stores(tgt, env)
    elif isinstance(st, ast.AnnAssign) and isinstance(st.target, ast.Name):
        env[st.target.id] = v if (st.value is not None and (v := _eval_py_val(st.value, env)) is not None) else _UNK
def _build_py_const_map(tree: ast.AST) -> dict[str, Any]:
    env: dict[str, Any] = {}
    for st in getattr(tree, "body", []):
        _apply_assign(st, env)
    return {k: v for k, v in env.items() if v is not _UNK}
def _eval_py_val(node: ast.AST | None, env: dict[str, Any]) -> Any:
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        return None if (v := env.get(node.id, _UNK)) is _UNK else v
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        return (-v if isinstance(node.op, ast.USub) else v) if _is_num(v := _eval_py_val(node.operand, env)) else None
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        l, r = _eval_py_val(node.left, env), _eval_py_val(node.right, env)
        return _OPS[type(node.op)](l, r) if _is_num(l) and _is_num(r) and not (isinstance(node.op, ast.Div) and r == 0) else None
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("min", "max") and node.args:
        vals = [_eval_py_val(a, env) for a in node.args]
        return (min(vals) if node.func.id == "min" else max(vals)) if all(_is_num(v) for v in vals) else None
    if isinstance(node, (ast.Tuple, ast.List)):
        vals = [_eval_py_val(el, env) for el in node.elts]
        return (tuple(vals) if isinstance(node, ast.Tuple) else vals) if all(v is not None for v in vals) else None
    return "".join(v.value if isinstance(v, ast.Constant) and isinstance(v.value, str) else "0.0" for v in node.values) if isinstance(node, ast.JoinedStr) else None
def _walk_stmts(stmts: list[ast.stmt], env: dict[str, Any]):
    for st in stmts:
        if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)):
            fe, pos = dict(env), [*st.args.posonlyargs, *st.args.args]
            for a in (*pos, *st.args.kwonlyargs, st.args.vararg, st.args.kwarg):
                if a:
                    fe[a.arg] = _UNK
            for a, d in [*zip(pos[len(pos) - len(st.args.defaults) :], st.args.defaults), *zip(st.args.kwonlyargs, st.args.kw_defaults)]:
                if d is not None:
                    fe[a.arg] = v if (v := _eval_py_val(d, env)) is not None else _UNK
            yield from _walk_stmts(st.body, fe)
        elif isinstance(st, (ast.ClassDef, ast.If, ast.While, ast.For, ast.AsyncFor, ast.With, ast.AsyncWith, ast.Try)):
            for ex in [getattr(st, f) for f in ("test", "iter") if hasattr(st, f)] + [it.context_expr for it in getattr(st, "items", [])]:
                yield from ((n, env) for n in ast.walk(ex))
            be = dict(env)
            for tgt in ([st.target] if hasattr(st, "target") else []) + [it.optional_vars for it in getattr(st, "items", []) if it.optional_vars]:
                _drop_stores(tgt, be)
            blocks = (
                [(st.body, be)]
                + [(getattr(st, f), dict(env)) for f in ("orelse", "finalbody") if getattr(st, f, None)]
                + [(h.body, dict(env, **({h.name: _UNK} if h.name else {}))) for h in getattr(st, "handlers", [])]
            )
            for blk, sub_env in blocks:
                yield from _walk_stmts(blk, sub_env)
                if not isinstance(st, ast.ClassDef):
                    for s in blk:
                        _drop_stores(s, env)
        else:
            yield from ((n, env) for n in ast.walk(st))
            _apply_assign(st, env)
def _is_low_contrast_gray(val: Any) -> bool:
    rgb: tuple[float, float, float] | None = None
    if isinstance(val, str):
        s = val.strip().lower()
        if s in _GRAY_NAMES:
            return True
        if s.startswith("#") and len(s) in (4, 5, 7, 9) and all(c in "0123456789abcdef" for c in s[1:]):
            hx = "".join(c * 2 for c in s[1:4]) if len(s) in (4, 5) else s[1:7]
            rgb = (float(int(hx[0:2], 16)), float(int(hx[2:4], 16)), float(int(hx[4:6], 16)))
        elif re.fullmatch(r"\d*(?:\.\d+)?", s) and s:
            return 0.45 < float(s) <= 1.0
    elif isinstance(val, (tuple, list)) and len(val) in (3, 4) and all(_is_num(x) for x in val[0:3]):
        raw = [float(x) for x in val[0:3]]
        rgb = tuple(c * 255.0 for c in raw) if max(raw) <= 1.0 else tuple(raw)  # type: ignore[assignment]
    return rgb is not None and (max(rgb) - min(rgb)) <= 40.0 and (0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]) / 255.0 > 0.44
def _parse_svg_nodes(text: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    root = None
    for cand in (text, re.sub(r"&(?!amp;|lt;|gt;|quot;|apos;|#)", "&amp;", text)):
        try:
            root = ET.fromstring(cand)
            break
        except ET.ParseError:
            continue
    if root is None:
        return [], {}
    pnum = lambda s, d=0.0: float(m.group(0)) if (m := re.search(r"[-+]?\d*\.?\d+", str(s or ""))) else d
    vb = [float(x) for x in re.findall(r"[-+]?\d*\.?\d+", root.attrib.get("viewBox", ""))]
    stats = dict(
        canvas_x=vb[0] if len(vb) >= 4 else 0.0, canvas_y=vb[1] if len(vb) >= 4 else 0.0,
        canvas_w=vb[2] if len(vb) >= 4 else pnum(root.attrib.get("width")), canvas_h=vb[3] if len(vb) >= 4 else pnum(root.attrib.get("height")),
    )
    css = lambda el, p: el.attrib.get(p, "") or ((m := re.search(rf"{p}\s*:\s*([^;]+)", el.attrib.get("style", ""), re.I)) and m.group(1).strip() or "")
    nodes, stack = [], [(root, 0.0, 0.0, False)]
    while stack:
        el, tx, ty, ctf = stack.pop()
        tf = el.attrib.get("transform", "")
        ctf = ctf or bool(re.search(r"\b(?:matrix|rotate|scale|skew[XY])\s*\(", tf))
        for mt in re.finditer(r"translate\(\s*([-+]?\d*\.?\d+)(?:[\s,]+([-+]?\d*\.?\d+))?\s*\)", tf):
            tx, ty = tx + float(mt.group(1)), ty + float(mt.group(2) or 0.0)
        if el.tag.split("}")[-1].lower() == "text":
            if txt := "".join(el.itertext()).strip():
                fs = pnum(raw_fs, 10.0) if (raw_fs := css(el, "font-size")) else None
                nodes.append({
                    "text": txt, "font_size": fs if fs is not None else 10.0, "explicit_font_size": fs,
                    "font_family": css(el, "font-family"), "x": pnum(el.attrib.get("x")) + tx, "y": pnum(el.attrib.get("y")) + ty,
                    "anchor": el.attrib.get("text-anchor", "start").strip().lower(), "complex_tf": ctf,
                })
            continue
        stack.extend((ch, tx, ty, ctf) for ch in reversed(list(el)))
    return nodes, stats
def _has_raster_css(no_html_cmt: str) -> bool:
    cleaned = re.sub(r"/\*[\s\S]*?\*/", "", no_html_cmt)
    return bool(_HTML_SHADOW_FILTER_RE.search(cleaned)) or any(
        0.0 <= float(rv) / (100.0 if pct else 1.0) < 1.0 - 1e-9 for rv, pct in _HTML_OPACITY_RE.findall(cleaned)
    )
def _html_col_count(no_cmt: str, n_svgs: int) -> int:
    if n_svgs < 2:
        return 1
    best = 1
    for gm in _GRID_COLS_RE.finditer(no_cmt):
        spec = gm.group(1).strip()
        best = max(
            best,
            int(rm.group(1)) if (rm := re.search(r"repeat\(\s*(\d+)\s*,", spec, re.I))
            else len([t for t in re.split(r"\s+", re.sub(r"\([^)]*\)", "X", spec)) if t]),
        )
    return n_svgs if (best == 1 and _FLEX_ROW_RE.search(no_cmt)) else best
def _svg_printed_width_pt(block: str, page_w_pt: float | None, cols: int) -> float | None:
    open_attrs = om.group(1) if (om := _SVG_OPEN_TAG_RE.search(block)) else ""
    if sm := _SVG_STYLE_W_RE.search(open_attrs):
        pair = (float(sm.group(1)), sm.group(2).lower())
    elif (wm := _SVG_W_ATTR_RE.search(open_attrs)) and (
        pm := re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)\s*(%|cm|mm|in|pt|px)?", (wm.group(1) or wm.group(2) or "").strip(), re.I)
    ):
        pair = (float(pm.group(1)), (pm.group(2) or "px").lower())
    else:
        pair = None
    if pair is not None:
        val, unit = pair
        if unit == "%":
            return (page_w_pt * (val / 100.0) / max(1, cols)) if page_w_pt else None
        w_pt = _len_to_pt(val, unit)
        return min(w_pt, page_w_pt) if page_w_pt else w_pt
    return (page_w_pt / max(1, cols)) if page_w_pt else None
def _parse_html_nodes(text: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    no_cmt = re.sub(r"<!--[\s\S]*?-->", "", text)
    page_w_pt = _len_to_pt(float(pm.group(1)), pm.group(2)) if (pm := _HTML_PAGE_W_RE.search(no_cmt)) else None
    svg_blocks = list(_HTML_SVG_BLOCK_RE.finditer(no_cmt))
    cols, nodes, svg_scales, has_pattern, first_svg_stats = _html_col_count(no_cmt, len(svg_blocks)), [], [], False, {}
    for m in svg_blocks:
        block = m.group(0)
        has_pattern = has_pattern or bool(re.search(r"<pattern\b", block, re.I))
        snodes, sstats = _parse_svg_nodes(block)
        first_svg_stats = first_svg_stats or sstats
        cw, eff_w = float(sstats.get("canvas_w") or 0.0), _svg_printed_width_pt(block, page_w_pt, cols)
        scale = (eff_w / cw) if (eff_w and cw > 0.0) else 1.0
        svg_scales.append(scale)
        for n in snodes:
            if _is_num(n.get("explicit_font_size")):
                n["printed_font_pt"] = round(float(n["explicit_font_size"]) * scale, 2)
            nodes.append(n)
    no_script = re.sub(r"<script\b[\s\S]*?</script>", " ", no_cmt, flags=re.I)
    css_pts = [_len_to_pt(float(v), u) for v, u in _CSS_FS_RE.findall(_HTML_SVG_BLOCK_RE.sub(" ", no_script))]
    html_only = _HTML_SVG_BLOCK_RE.sub(" ", re.sub(r"<style\b[\s\S]*?</style>", " ", no_script, flags=re.I))
    nodes.extend({"text": clean, "font_size": 8.0} for ch in re.findall(r">([^<]+)<", html_only) if len(clean := " ".join(ch.split()).strip()) >= 2)
    return nodes, {
        **first_svg_stats, "page_w_pt": page_w_pt, "svg_scales": svg_scales, "css_font_pts": css_pts,
        "has_pattern": has_pattern, "has_paint_order": bool(_HTML_PAINT_ORDER_RE.search(no_cmt)), "has_raster_css": _has_raster_css(no_cmt),
    }
def _extract_source_text_nodes(src_path: Path | None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    if not src_path or not src_path.is_file():
        return [], {}
    text, suffix = src_path.read_text(encoding="utf-8", errors="replace"), src_path.suffix.lower()
    if suffix == ".svg":
        return _parse_svg_nodes(text)
    if suffix in (".html", ".htm"):
        return _parse_html_nodes(text)
    nodes: list[dict[str, Any]] = []
    if suffix == ".tex":
        no_cmt, i = tex_parse.strip_tex_comments(text), 0
        while m := _TIKZ_NODE_RE.search(no_cmt, i):
            hdr, start, depth, j = m.group(0), m.end(), 1, m.end()
            while j < len(no_cmt) and depth > 0:
                if no_cmt[j] in "{}" and (j - len(no_cmt[:j].rstrip("\\"))) % 2 == 0:
                    depth += 1 if no_cmt[j] == "{" else -1
                j += 1
            raw_lbl, i = no_cmt[start : j - 1].strip(), j
            if not raw_lbl:
                continue
            has_tiny = bool(re.search(r"\\tiny\b", hdr + " " + raw_lbl))
            efs = float(fm.group(1)) if (fm := _TIKZ_FS_RE.search(hdr) or _TIKZ_FS_RE.search(raw_lbl)) else (5.5 if has_tiny else None)
            at_m, has_off = _TIKZ_AT_RE.search(hdr), bool(re.search(r"\b(?:above|below|left|right|anchor\s*=|xshift|yshift)\b", hdr))
            fmt_rx = r"\\(?:textbf|textit|textrm|textsf|mathsf|mathrm|small|footnotesize|scriptsize|tiny)"
            if plain := " ".join(re.sub(fmt_rx + r"\b", " ", re.sub(fmt_rx + r"\s*\{([^}]*)\}", r"\1", raw_lbl)).replace("\\\\", " ").split()):
                nodes.append({
                    "text": plain, "raw": raw_lbl, "font_size": efs if efs is not None else 9.5,
                    "tiny": has_tiny or (efs is not None and efs < 7.0),
                    "xy": (float(at_m.group(1)), float(at_m.group(2))) if (at_m and not has_off) else None,
                })
    elif suffix == ".py":
        seen, labels = set(), []
        try:
            tree = ast.parse(text)
        except SyntaxError:
            return nodes, {}
        for node, sc in _walk_stmts(tree.body, {}):
            if not isinstance(node, ast.Call):
                continue
            cn, kws = _call_name(node), {kw.arg: kw.value for kw in node.keywords if kw.arg}
            if "label" in kws:
                labels.append(_eval_py_val(kws["label"], sc))
            if cn in _PY_ARG0_LABELS:
                arg0 = node.args[0] if node.args else next((kws[k] for k in ("label", "labels", "xlabel", "ylabel", "text", "t", "s") if k in kws), None)
                labels.append(_eval_py_val(arg0, sc))
            elif cn in ("text", "figtext"):
                labels.append(_eval_py_val(node.args[2] if len(node.args) >= 3 else (kws.get("s") or kws.get("text")), sc))
        for val in labels:
            for item in (val if isinstance(val, (list, tuple)) else (val,)):
                if isinstance(item, str) and len(s := re.sub(r"\{[^}]+\}", "0.0", item).strip()) >= 2 and s not in seen:
                    seen.add(s)
                    nodes.append({"text": s, "font_size": 9.0})
    return nodes, {}
def _check_boxes(boxes: list[tuple[float, float, float, float, str]], bounds: tuple[float, float, float, float], pad: float, min_ratio: float, tag: str) -> list[str]:
    bx0, by0, bx1, by1 = bounds
    issues = [
        f"clip: {tag}'{_clip(t, 28)}' bbox ({x0:.0f},{y0:.0f})-({x1:.0f},{y1:.0f}) exceeds ({bx0:.0f},{by0:.0f})-({bx1:.0f},{by1:.0f})"
        for x0, y0, x1, y1, t in boxes if x0 < bx0 - pad or x1 > bx1 + pad or y0 < by0 - pad or y1 > by1 + pad
    ]
    for i, (ax0, ay0, ax1, ay1, atxt) in enumerate(boxes):
        aa = max(1.0, (ax1 - ax0) * (ay1 - ay0))
        for cx0, cy0, cx1, cy1, ctxt in boxes[i + 1 :]:
            ix, iy = min(ax1, cx1) - max(ax0, cx0), min(ay1, cy1) - max(ay0, cy0)
            if ix > 3.0 and iy > 3.0 and (min_ratio <= 0.0 or (ix * iy) / min(aa, max(1.0, (cx1 - cx0) * (cy1 - cy0))) > min_ratio):
                mx, my = 0.5 * (max(ax0, cx0) + min(ax1, cx1)), 0.5 * (max(ay0, cy0) + min(ay1, cy1))
                issues.append(f"overlap: {tag}'{_clip(atxt, 24)}' <-> '{_clip(ctxt, 24)}' at ({mx:.0f}, {my:.0f})")
    return issues
def _detect_svg_geometry_issues(nodes: list[dict[str, Any]], stats: dict[str, Any]) -> list[str]:
    cw, ch = stats.get("canvas_w"), stats.get("canvas_h")
    if not cw or not ch or not nodes:
        return []
    cx0, cy0, boxes = float(stats.get("canvas_x", 0.0)), float(stats.get("canvas_y", 0.0)), []
    for n in nodes:
        if n.get("complex_tf") or not _is_num(n.get("x")) or not (txt := str(n.get("text") or "").strip()):
            continue
        fs, cjk = float(n.get("font_size") or 10.0), sum(1 for c in txt if "\u4e00" <= c <= "\u9fff")
        ew, x, y, anc = max(fs * 0.6, (len(txt) - cjk) * fs * 0.52 + cjk * fs * 0.95), float(n["x"]), float(n["y"]), n.get("anchor", "start")
        x0, x1 = (x - 0.5 * ew, x + 0.5 * ew) if anc == "middle" else ((x - ew, x) if anc == "end" else (x, x + ew))
        boxes.append((x0, y - fs * 0.85, x1, y + 0.18 * fs, txt))
    return _check_boxes(boxes, (cx0, cy0, cx0 + float(cw), cy0 + float(ch)), pad=4.0, min_ratio=0.0, tag="")
def _detect_pdf_geometry_issues(pdf_path: Path | None) -> list[str]:
    if (_fitz := _ensure_fitz()) is None or not pdf_path or not pdf_path.is_file():
        return []
    try:
        with _fitz.open(pdf_path) as doc:
            if not len(doc):
                return []
            pr = doc[0].rect
            boxes = [
                (*[float(c) for c in ln["bbox"]], txt)
                for blk in doc[0].get_text("dict").get("blocks", []) if blk.get("type") == 0
                for ln in blk.get("lines", []) if (txt := "".join(sp.get("text", "") for sp in ln.get("spans", [])).strip())
            ]
    except (OSError, RuntimeError, ValueError):
        return []
    return _check_boxes(boxes, (pr.x0, pr.y0, pr.x1, pr.y1), pad=2.0, min_ratio=0.35, tag="PDF ")
def _detect_ascii_math(nodes: list[dict[str, Any]]) -> list[dict[str, str]]:
    hits, seen, ignore = [], set(), {"_self", "__main__", "x_pos", "y_pos"}
    for node in nodes:
        cleaned = re.sub(r"(?<!\\)\$[^$]+(?<!\\)\$|\\\(.*?\\\)|<[A-Za-z/!?][^>]*>", " ", str(node.get("raw", node.get("text", "")))).strip()
        for pat, kind in (_ASCII_PATS if cleaned else ()):
            for m in re.finditer(pat, cleaned):
                tok, ctx = m.group(0), _clip(cleaned, 60)
                if tok not in ignore and (tok, ctx) not in seen:
                    seen.add((tok, ctx))
                    hits.append({"kind": kind, "token": tok, "context": ctx})
    return hits
def _check_rc_pair(key: Any, val: Any, issues: list[str], seen: set[str]) -> None:
    if not isinstance(key, str):
        return
    kl = key.strip().lower()
    checks = (
        ("tiny", _is_font_size_rc_key(key) and _is_num(val) and val < 7.0, f"tiny_font_pt: rcParams[{key!r}]={val} < 7pt print legibility floor"),
        ("dejavu", kl in _FONT_FAMILY_RC and _has_dejavu(val), f"dejavu_font: rcParams[{key!r}] selects DejaVu Sans; use Arial/Helvetica or STIXGeneral"),
        ("gray", kl in _INK_COLOR_RC and _is_low_contrast_gray(val), f"low_contrast_gray_text: rcParams[{key!r}]={val!r}; use #000000 ink"),
    )
    for tag, cond, msg in checks:
        if tag not in seen and cond:
            issues.append(msg)
            seen.add(tag)
def _detect_source_quality_issues(
    src_path: Path | None, nodes: list[dict[str, Any]], topology_stages: list[str] | None = None, src_stats: dict[str, Any] | None = None
) -> list[str]:
    issues, suffix = [], (src_path.suffix.lower() if (src_path and src_path.is_file()) else "")
    if suffix == ".py" and src_path is not None:
        code = src_path.read_text(encoding="utf-8", errors="ignore")
        try:
            tree = ast.parse(code)
        except SyntaxError:
            tree = None
        if tree is None:
            if m := next((m for m in re.finditer(r"\b(?:fontsize|labelsize|titlesize)\s*=\s*([0-9]+(?:\.[0-9]+)?)\b", code) if float(m.group(1)) < 7.0), None):
                issues.append(f"tiny_font_pt: fontsize={m.group(1)} < 7pt print legibility floor")
        else:
            seen, placed = set(), []
            for node, sc in _walk_stmts(tree.body, {}):
                if isinstance(node, ast.Assign):
                    val = _eval_py_val(node.value, sc)
                    for t in node.targets:
                        if isinstance(t, ast.Subscript):
                            _check_rc_pair(_eval_py_val(t.slice, sc), val, issues, seen)
                if not isinstance(node, ast.Call):
                    continue
                cn, kws = _call_name(node), {kw.arg: kw.value for kw in node.keywords if kw.arg}
                if cn == "imshow" and "aspect" not in seen and isinstance(av := _eval_py_val(kws.get("aspect"), sc), str) and av.strip().lower() == "auto":
                    a0, cmap = (ast.unparse(node.args[0]).lower() if node.args else ""), _eval_py_val(kws.get("cmap"), sc)
                    is_heat = any(t in a0 for t in _HEATMAP_HINTS) or (
                        isinstance(cmap, str) and cmap.strip().lower() not in _GRAY_CMAPS and not any(t in a0 for t in _IMAGE_HINTS)
                    )
                    if not is_heat:
                        issues.append("aspect_mismatch: imshow(..., aspect='auto') stretches image panels; use aspect='equal'")
                        seen.add("aspect")
                if cn == "update" and node.args and isinstance(node.args[0], ast.Dict):
                    for dk, dv in zip(node.args[0].keys, node.args[0].values):
                        _check_rc_pair(_eval_py_val(dk, sc), _eval_py_val(dv, sc), issues, seen)
                elif cn == "rc" and node.args and isinstance(grp := _eval_py_val(node.args[0], sc), str):
                    for k, vn in kws.items():
                        _check_rc_pair(f"{grp.strip().lower()}.{k.replace('_', '-')}", _eval_py_val(vn, sc), issues, seen)
                fkeys = ("fontsize", "labelsize", "titlesize", "size") if cn in (_PY_TEXT_CALLS | {"FontProperties"}) else ("fontsize", "labelsize", "titlesize")
                if "tiny" not in seen and (hit := next(((k, fv) for k in fkeys if k in kws and _is_num(fv := _eval_py_val(kws[k], sc)) and fv < 7.0), None)):
                    issues.append(f"tiny_font_pt: {hit[0]}={hit[1]} < 7pt print legibility floor")
                    seen.add("tiny")
                if "dejavu" not in seen and any(fk in kws and _has_dejavu(_eval_py_val(kws[fk], sc)) for fk in ("fontfamily", "fontname", "family")):
                    issues.append("dejavu_font: explicit DejaVu Sans selected; use Arial/Helvetica or STIXGeneral")
                    seen.add("dejavu")
                if cn in ("text", "figtext") and len(node.args) >= 3:
                    xv, yv, tv = _eval_py_val(node.args[0], sc), _eval_py_val(node.args[1], sc), _eval_py_val(node.args[2], sc)
                    if _is_num(xv) and _is_num(yv) and isinstance(tv, str) and tv.strip():
                        placed.append((
                            ast.unparse(node.func.value) if isinstance(node.func, ast.Attribute) else "", float(xv), float(yv),
                            str(_eval_py_val(kws.get("ha") or kws.get("horizontalalignment"), sc) or "left"),
                            str(_eval_py_val(kws.get("va") or kws.get("verticalalignment"), sc) or "baseline"),
                            ast.unparse(kws["transform"]) if "transform" in kws else "", tv.strip(),
                        ))
            for i, (r1, x1, y1, ha1, va1, tf1, t1) in enumerate(placed):
                for r2, x2, y2, ha2, va2, tf2, t2 in placed[i + 1 :]:
                    if (r1, ha1, va1, tf1) == (r2, ha2, va2, tf2) and abs(x1 - x2) < 1e-6 and abs(y1 - y2) < 1e-6:
                        issues.append(f"overlap: coincident text '{_clip(t1, 24)}' <-> '{_clip(t2, 24)}' at ({x1:g}, {y1:g})")
    elif suffix == ".svg":
        if (sizes := [float(n["explicit_font_size"]) for n in nodes if _is_num(n.get("explicit_font_size"))]) and min(sizes) < 7.0:
            issues.append(f"tiny_font_pt: SVG font-size={min(sizes):g} < 7pt print legibility floor")
        if any(_has_dejavu(n.get("font_family", "")) for n in nodes):
            issues.append("dejavu_font: SVG selects DejaVu Sans; use Arial/Helvetica or LaTeX fonts")
        if src_path is not None:
            raw_svg = src_path.read_text(encoding="utf-8", errors="ignore")
            if re.search(r"<pattern\b", raw_svg, re.I):
                issues.append("svg_pattern_raster: SVG uses <pattern> (rasterizes in PDF)")
            if _HTML_PAINT_ORDER_RE.search(raw_svg):
                issues.append("svg_paint_order_type3: SVG text uses paint-order:stroke (Type 3 font)")
    elif suffix in (".html", ".htm"):
        st = src_stats or {}
        if (psizes := [float(n["printed_font_pt"]) for n in nodes if _is_num(n.get("printed_font_pt"))]) and min(psizes) < 5.5:
            issues.append(f"tiny_font_pt: HTML/SVG printed font={min(psizes):.2f}pt < 5.5pt floor")
        if any(_has_dejavu(n.get("font_family", "")) for n in nodes):
            issues.append("dejavu_font: HTML/SVG selects DejaVu Sans; use Arial/Helvetica or STIXGeneral")
        html_checks = (
            ("has_pattern", "svg_pattern_raster: HTML <svg> uses <pattern>"),
            ("has_paint_order", "svg_paint_order_type3: HTML <svg> uses paint-order:stroke"),
            ("has_raster_css", "raster_css: HTML uses box-shadow/text-shadow/filter/opacity<1"),
        )
        issues.extend(msg for flag, msg in html_checks if st.get(flag))
    elif suffix == ".tex" and src_path is not None:
        raw_tex = tex_parse.strip_tex_comments(src_path.read_text(encoding="utf-8", errors="ignore"))
        if any(n.get("tiny") for n in nodes) or re.search(r"\\tiny\b", raw_tex):
            issues.append("tiny_font_pt: TikZ \\tiny or <7pt font size violates print legibility floor")
        elif fs_hit := next((m.group(1) for m in _TIKZ_FS_RE.finditer(raw_tex) if float(m.group(1)) < 7.0), None):
            issues.append(f"tiny_font_pt: LaTeX \\fontsize{{{fs_hit}}} < 7pt print legibility floor")
        xy_nodes = [(n["xy"], n["text"]) for n in nodes if n.get("xy") is not None]
        for i, ((x1, y1), t1) in enumerate(xy_nodes):
            for (x2, y2), t2 in xy_nodes[i + 1 :]:
                if abs(x1 - x2) < 0.15 and abs(y1 - y2) < 0.15:
                    issues.append(f"overlap: TikZ nodes '{_clip(t1, 24)}' <-> '{_clip(t2, 24)}' coincident at ({x1:g},{y1:g})")
    if topology_stages:
        corpus = " ".join(str(n.get("text", "")) for n in nodes).lower()
        issues.extend(f"topology_missing: required model stage '{st}' absent from figure labels" for s in topology_stages if (st := s.strip()) and st.lower() not in corpus)
    return issues
def _inspect_png_pixels(arr: Any) -> tuple[dict[str, Any], list[str], list[str]]:
    _np, _ = _ensure_img_deps()
    if getattr(arr, "ndim", 0) < 3 or arr.shape[0] == 0 or arr.shape[1] == 0:
        return {"width": 0, "height": 0, "aspect": 0.0, "ink_ratio": 0.0, "border_white_ratio": 0.0, "rim_ink_max": 0.0}, ["blank_canvas: empty/degenerate image"], []
    rgb = arr[:, :, 0:3].astype(_np.float32) / 255.0
    h, w, _ = rgb.shape
    cmax = rgb.max(axis=2)
    sat = _np.divide(cmax - rgb.min(axis=2), cmax, out=_np.zeros_like(cmax), where=cmax > 1e-6)
    lum = 0.2126 * rgb[:, :, 0] + 0.7152 * rgb[:, :, 1] + 0.0722 * rgb[:, :, 2]
    is_white = (lum > 0.965) & (sat < 0.05)
    blocking = ["blank_canvas: rendered PNG has near-zero pixel variance"] if float(arr[:, :, 0:3].std()) < 1.0 else []
    warnings = [f"low_resolution: width={w}px (< 600px); render at >= 300 dpi"] if w < 600 else []
    edges = {"top": lum[0, :], "bottom": lum[-1, :], "left": lum[:, 0], "right": lum[:, -1]}
    border_white = float(_np.concatenate([e > 0.95 for e in edges.values()]).mean())
    py, px = max(2, int(0.01 * h)), max(2, int(0.01 * w))
    rim_ink = max(float((~is_white[:py, :]).mean()), float((~is_white[-py:, :]).mean()), float((~is_white[:, :px]).mean()), float((~is_white[:, -px:]).mean()))
    if border_white >= 0.85:
        clipped = []
        for side, line in edges.items():
            dark = line < 0.55
            diffs = _np.flatnonzero(_np.diff(_np.concatenate(([0], dark.view(_np.int8), [0]))))
            if (int((diffs[1::2] - diffs[::2]).max()) if diffs.size else 0) >= 3 or int(dark.sum()) >= max(6, int(0.015 * line.size)):
                clipped.append(f"{side}({int(dark.sum())}px)")
        if clipped:
            blocking.append(f"edge_clip: dark foreground touches PNG border on {', '.join(clipped)}")
        elif rim_ink > 0.25:
            warnings.append(f"tight_margin: rim ink ratio {rim_ink:.2f} within outer 1% border")
    if w > 100 and h > 100 and bool((~is_white).any()):
        ys, xs = _np.nonzero(~is_white)
        for side, frac in (("left", int(xs.min()) / w), ("right", int(w - 1 - xs.max()) / w), ("top", int(ys.min()) / h), ("bottom", int(h - 1 - ys.max()) / h)):
            if frac > 0.28:
                warnings.append(f"excess_margin: {frac:.0%} empty whitespace on {side}; crop canvas tightly")
    metrics = {
        "width": int(w), "height": int(h), "aspect": round(w / max(1, h), 3),
        "ink_ratio": round(float((~is_white).mean()), 4), "border_white_ratio": round(border_white, 4), "rim_ink_max": round(rim_ink, 4),
    }
    return metrics, blocking, warnings
def _discover_source(img_p: Path) -> Path | None:
    if exact := next((c for ext in (".py", ".tex", ".svg", ".html") if (c := img_p.with_suffix(ext)).is_file()), None):
        return exact
    stem = img_p.stem
    dirs = [d for d in (img_p.parent, img_p.parent / "scripts", img_p.parent.parent, img_p.parent.parent / "scripts") if d.is_dir()]
    if direct := next((d / f"{p}{stem}.py" for d in dirs for p in _BUILDER_PREFIXES if (d / f"{p}{stem}.py").is_file()), None):
        return direct
    stem_re = re.compile(rf"(?<![A-Za-z0-9_-]){re.escape(stem)}(?![A-Za-z0-9_-])")
    stem_toks, best = [t for t in re.split(r"[^A-Za-z0-9]+", stem.lower()) if len(t) >= 2], None
    for d in dirs:
        for cand in sorted(d.glob("*.py")):
            if cand.name.lower().startswith(_BUILDER_PREFIXES) and stem_re.search(cand.read_text(encoding="utf-8", errors="ignore")):
                sc = (10 if d == img_p.parent else 0) + sum(1 for tok in stem_toks if tok in set(re.split(r"[^A-Za-z0-9]+", cand.stem.lower())))
                if best is None or sc > best[0]:
                    best = (sc, cand)
    return best[1] if best else None
def _discover_manifest(img_p: Path) -> Path | None:
    for cand in (img_p.with_name(f"{img_p.stem}.manifest.json"), img_p.with_name(f"{img_p.stem}_manifest.json")):
        if cand.is_file():
            return cand
    if (fm := img_p.parent / "figure_manifest.json").is_file():
        try:
            if isinstance(d := json.loads(fm.read_text(encoding="utf-8-sig")), dict) and str(d.get("figure_id") or "").strip() == img_p.stem:
                return fm
        except (OSError, ValueError):
            return None
    return None
def _validate_manifest_layout(manifest: dict[str, Any]) -> list[str]:
    issues, ef, raw = [], str(manifest.get("eye_flow") or "").strip().lower(), manifest.get("panels")
    items = list(raw.items()) if isinstance(raw, dict) else ([(str(p.get("id") or i), p) for i, p in enumerate(raw) if isinstance(p, dict)] if isinstance(raw, list) else [])
    parsed: list[tuple[str, float, float, float, bool]] = []
    for name, s in items:
        if not isinstance(s, dict):
            continue
        hero = bool(s.get("hero")) or str(s.get("role") or "").lower() == "hero"
        ar_key, ar_val = ("area_ratio" if "area_ratio" in s else ("area" if "area" in s else "")), 0.0
        if ar_key:
            if _valid_area(s[ar_key]):
                ar_val = float(s[ar_key])
            else:
                issues.append(f"invalid_manifest_area_ratio: panel {name!r} has non-numeric {ar_key}={s[ar_key]!r}")
        if all(k in s and _is_num(s[k]) for k in ("x", "y", "w", "h")):
            x, y, w, h = float(s["x"]), float(s["y"]), float(s["w"]), float(s["h"])
            parsed.append((name, x + 0.5 * w, y + 0.5 * h, max(0.0, w * h), hero))
        elif isinstance(bb := s.get("bbox"), (list, tuple)) and len(bb) == 4 and all(_is_num(v) for v in bb):
            x0, y0, x1, y1 = [float(v) for v in bb]
            parsed.append((name, 0.5 * (x0 + x1), 0.5 * (y0 + y1), max(0.0, (x1 - x0) * (y1 - y0)), hero))
        elif _is_num(s.get("cx")) and _is_num(s.get("cy")):
            parsed.append((name, float(s["cx"]), float(s["cy"]), ar_val, hero))
    hero_idx = next((i for i, p in enumerate(parsed) if p[4]), 0) if parsed else 0
    if len(parsed) >= 2 and ef:
        tol = 1e-3
        if ef == "ltr":
            for (n1, x1, _, _, _), (n2, x2, _, _, _) in zip(parsed, parsed[1:]):
                if x2 < x1 - tol:
                    issues.append(f"eye_flow_violation: ltr panel {n2!r} (cx={x2:.3f}) precedes {n1!r} (cx={x1:.3f})")
        elif ef == "ttb":
            gap = max(0.12, 0.15 * (max(p[1] for p in parsed) - min(p[1] for p in parsed)))
            for (n1, x1, y1, _, _), (n2, x2, y2, _, _) in zip(parsed, parsed[1:]):
                if x2 < x1 - gap:
                    issues.append(f"eye_flow_violation: ttb panel {n2!r} jumps right-to-left from {n1!r}")
                elif abs(x2 - x1) <= gap and y2 < y1 - tol:
                    issues.append(f"eye_flow_violation: ttb panel {n2!r} (cy={y2:.3f}) sits above {n1!r} (cy={y1:.3f})")
        elif ef == "z_pattern":
            gap = max(0.12, 0.15 * (max(p[2] for p in parsed) - min(p[2] for p in parsed)))
            for (n1, x1, y1, _, _), (n2, x2, y2, _, _) in zip(parsed, parsed[1:]):
                if y2 < y1 - gap:
                    issues.append(f"eye_flow_violation: z_pattern panel {n2!r} jumps upward from {n1!r}")
                elif abs(y2 - y1) <= gap and x2 < x1 - tol:
                    issues.append(f"eye_flow_violation: z_pattern panel {n2!r} (cx={x2:.3f}) precedes {n1!r} (cx={x1:.3f}) on same row")
        elif ef == "hero_left_stack_right":
            hero_p, rest = parsed[hero_idx], [p for i, p in enumerate(parsed) if i != hero_idx]
            for rn, rx, _, _, _ in rest:
                if hero_p[1] >= rx - tol:
                    issues.append(f"eye_flow_violation: hero_left_stack_right hero {hero_p[0]!r} (cx={hero_p[1]:.3f}) is not left of {rn!r} (cx={rx:.3f})")
            for (n1, _, y1, _, _), (n2, _, y2, _, _) in zip(rest, rest[1:]):
                if y2 < y1 - tol:
                    issues.append(f"eye_flow_violation: hero_left_stack_right supporting panel {n2!r} (cy={y2:.3f}) sits above {n1!r} (cy={y1:.3f})")
    if "hero_area_ratio" in manifest and not _valid_area(manifest["hero_area_ratio"]):
        issues.append(f"invalid_manifest_area_ratio: manifest hero_area_ratio={manifest['hero_area_ratio']!r} must be numeric")
    if (tot_area := sum(p[3] for p in parsed)) > 0 and (ef == "hero_left_stack_right" or any(p[4] for p in parsed)):
        hp = parsed[hero_idx]
        if (ratio := hp[3] / tot_area) < 0.45:
            issues.append(f"hero_mass_low: hero panel {hp[0]!r} covers {ratio:.1%} of panel area (< 45% minimum)")
    elif "hero_area_ratio" in manifest and _valid_area(hr := manifest["hero_area_ratio"]) and float(hr) < 0.45:
        issues.append(f"hero_mass_low: declared hero_area_ratio={float(hr):.1%} < 45% minimum")
    return issues
def _same_path(a: Path, b: Path) -> bool:
    if a.resolve() == b.resolve():
        return True
    try:
        return a.exists() and b.exists() and a.samefile(b)
    except OSError:
        return False
def _protected_paths(images: Sequence[str | Path], explicit_source: str | Path | None = None, explicit_manifest: str | Path | None = None) -> list[Path]:
    out = [Path(p) for p in (explicit_source, explicit_manifest) if p]
    for im in images:
        ip = Path(im)
        out.extend([
            ip,
            *(c for ext in (".py", ".tex", ".svg", ".html", ".pdf") if (c := ip.with_suffix(ext)).is_file()),
            *(d for d in (_discover_source(ip), _discover_manifest(ip)) if d),
        ])
    return out
def _check_safe_output(dst: Path, protected: Sequence[Path], label: str) -> None:
    if dst.is_symlink() or any(_same_path(dst, q) for q in protected):
        raise ValueError(f"{label} {dst} must not be a symlink or overwrite an input image, source, manifest, or sibling PDF")
def _to_white_rgb(im: Any) -> Any:
    from PIL import Image as _PILImage
    if im.mode in ("RGBA", "LA") or "transparency" in im.info:
        return _PILImage.alpha_composite(_PILImage.new("RGBA", im.size, (255, 255, 255, 255)), im.convert("RGBA")).convert("RGB")
    return im.convert("RGB")
def build_contact_sheet(images: Sequence[str | Path], out_png: str | Path, *, cols: int = 2, thumb_w: int = 900) -> Path:
    from PIL import Image as _PILImage, ImageDraw
    if type(cols) is not int or cols < 1 or type(thumb_w) is not int or thumb_w < 1 or not (paths := [Path(p) for p in images]):
        raise ValueError("build_contact_sheet requires images and positive int cols/thumb_w")
    out_p = Path(out_png)
    _check_safe_output(out_p, _protected_paths(paths), "contact sheet output")
    loaded: list[tuple[str, Any]] = []
    for idx, p in enumerate(paths, 1):
        with _PILImage.open(p) as im:
            rgb = _to_white_rgb(im)
            loaded.append((f"Fig {idx}: {p.name}", rgb.resize((thumb_w, max(1, int(round(rgb.height * (thumb_w / max(1, rgb.width)))))))))
    eff_cols, pad, hdr = max(1, min(cols, len(loaded))), 28, 30
    rows = math.ceil(len(loaded) / eff_cols)
    row_h = [max(loaded[r * eff_cols + c][1].height for c in range(eff_cols) if r * eff_cols + c < len(loaded)) for r in range(rows)]
    canvas = _PILImage.new("RGB", (eff_cols * thumb_w + (eff_cols + 1) * pad, sum(h + hdr for h in row_h) + (rows + 1) * pad), (255, 255, 255))
    draw, y = ImageDraw.Draw(canvas), pad
    for r in range(rows):
        x = pad
        for c in range(eff_cols):
            if (idx := r * eff_cols + c) >= len(loaded):
                break
            label, thumb = loaded[idx]
            draw.text((x, y), label, fill=(0, 0, 0))
            canvas.paste(thumb, (x, y + hdr))
            draw.rectangle([x - 1, y + hdr - 1, x + thumb.width, y + hdr + thumb.height], outline=(200, 204, 210), width=1)
            x += thumb_w + pad
        y += row_h[r] + hdr + pad
    out_p.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_p, format="PNG")
    return out_p
check_figure_parity = pdf_visual.check_figure_parity
check_pdf_readability = pdf_visual.check_pdf_readability
def _load_manifest(img_p: Path, manifest_path: str | Path | None) -> tuple[Path | None, dict[str, Any] | None]:
    mf_p = Path(manifest_path) if manifest_path is not None else _discover_manifest(img_p)
    if not (mf_p and mf_p.is_file()):
        if manifest_path is not None:
            raise FileNotFoundError(f"--manifest file not found: {mf_p}")
        return mf_p, None
    try:
        raw_m = json.loads(mf_p.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        if manifest_path is not None:
            raise ValueError(f"invalid --manifest JSON in {mf_p}: {exc}") from exc
        return mf_p, None
    if not isinstance(raw_m, dict):
        if manifest_path is not None:
            raise ValueError(f"--manifest JSON must be an object: {mf_p}")
        return mf_p, None
    return mf_p, raw_m
def audit_figure(
    image_path: str | Path, source_path: str | Path | None = None, figure_kind: str = "auto", topology_stages: list[str] | None = None,
    *, allow_cjk: bool = False, manifest_path: str | Path | None = None, tex_root: str | Path | None = None,
) -> dict[str, Any]:
    img_p = Path(image_path)
    if not img_p.is_file():
        raise FileNotFoundError(f"figure image not found: {img_p}")
    src_p = Path(source_path) if source_path else _discover_source(img_p)
    if src_p is not None and not src_p.is_file():
        raise FileNotFoundError(f"--source file not found: {src_p}")
    mf_p, manifest_data = _load_manifest(img_p, manifest_path)
    if topology_stages is None and src_p:
        txt = src_p.read_text(encoding="utf-8", errors="replace")
        topology_stages = next((st for rx in _TOPO_RES if (m := rx.search(txt)) and (st := [s.strip() for s in m.group(1).split(",") if s.strip()])), None)
    arr, sib_pdf, load_warns = pdf_visual.load_figure_pixels(img_p, _ensure_img_deps, _to_white_rgb)
    px_metrics, px_blocking, warnings = _inspect_png_pixels(arr) if arr is not None else (
        {"width": 0, "height": 0, "aspect": 0.0, "ink_ratio": 0.0, "border_white_ratio": 0.0, "rim_ink_max": 0.0},
        ["PIXEL_AUDIT_UNAVAILABLE: unable to load figure pixels"], [],
    )
    warnings = [*load_warns, *warnings]
    nodes, src_stats = _extract_source_text_nodes(src_p)
    ascii_hits = _detect_ascii_math(nodes)
    pdf_byte_issues = (
        fig_render.inspect_vector_pdf_bytes(sib_pdf.read_bytes(), sib_pdf.name, allow_cjk=allow_cjk, allow_raster=True, check_meta=True, allow_zero_pages=True)
        if sib_pdf else []
    )
    geom_issues = (
        (_detect_svg_geometry_issues(nodes, src_stats) if src_p and src_p.suffix.lower() == ".svg" else [])
        + (_detect_pdf_geometry_issues(sib_pdf) if sib_pdf else [])
        + _detect_source_quality_issues(src_p, nodes, topology_stages=topology_stages, src_stats=src_stats)
    )
    layout_issues, parity_errors = (_validate_manifest_layout(manifest_data) if manifest_data else []), []
    if sib_pdf is not None:
        p_res = check_figure_parity(sib_pdf, tex_root=(Path(tex_root) if tex_root else None), fig_stem=img_p.stem, manifest=manifest_data)
        parity_errors.extend(p_res["errors"])
        warnings.extend(p_res["warnings"])
    is_diag = src_p and src_p.suffix.lower() in (".tex", ".svg", ".html", ".htm")
    resolved_kind = figure_kind if figure_kind != "auto" else ("diagram" if is_diag else ("plot" if (src_p and src_p.suffix.lower() == ".py") else "figure"))
    if src_p is None:
        warnings.append("no_source: no --source or sibling .py/.tex/.svg/.html found; ran PNG pixel checks only")
    elif src_p.suffix.lower() == ".py":
        py_txt = src_p.read_text(encoding="utf-8", errors="ignore")
        if "savefig" in py_txt and not re.search(r"font\.(?:sans-serif|serif|family)|apply_nature_rcparams|rcParams|style", py_txt):
            warnings.append("implicit_default_font: standalone script calls savefig without configuring font")
    elif src_p.suffix.lower() in (".html", ".htm"):
        all_pts = [float(n["printed_font_pt"]) for n in nodes if _is_num(n.get("printed_font_pt"))] + list(src_stats.get("css_font_pts") or [])
        if all_pts and (med_pt := statistics.median(all_pts)) < 6.8:
            warnings.append(f"html_font_median_low: median HTML/SVG font size {med_pt:.2f}pt < 6.8pt")
    if resolved_kind == "diagram" and nodes and (wcnt := len(re.findall(r"[A-Za-z]{2,}", " ".join(str(n.get("text", "")) for n in nodes)))) > 90:
        warnings.append(f"diagram_word_budget: Type-I diagram contains {wcnt} words (>90)")
    ascii_msgs = [f"ascii_math: raw {h['kind']} {h['token']!r} outside math mode in '{h['context']}'" for h in ascii_hits]
    blocking, n8 = [*px_blocking, *pdf_byte_issues, *geom_issues, *layout_issues, *parity_errors, *ascii_msgs], 8
    return {
        "image": str(img_p), "source": str(src_p) if src_p else None, "manifest": str(mf_p) if mf_p and mf_p.is_file() else None,
        "kind": resolved_kind, "status": "PASS" if not blocking else "FAIL", "grade": "PASS" if not blocking else "REJECT",
        "blocking_issues": blocking, "warnings": warnings,
        "metrics": {
            **px_metrics, "ascii_math_violations": len(ascii_hits), "ascii_math_samples": ascii_hits[0:n8],
            "geometry_issues": len(geom_issues), "geometry_issue_samples": geom_issues[0:n8],
            "pdf_byte_issues": len(pdf_byte_issues), "parity_issues": len(parity_errors),
        },
    }
_inspect_pdf_bytes = lambda pdf_path, *, allow_cjk=False, allow_raster=False: fig_render.inspect_vector_pdf_bytes(
    pdf_path.read_bytes(), pdf_path.name, allow_cjk=allow_cjk, allow_raster=allow_raster, check_meta=True
)
def main(argv: list[str] | None = None) -> int:
    import sys
    return pdf_visual.main_fig_audit(argv, sys.modules[__name__])
